from __future__ import annotations

import contextlib
import itertools
import shutil
import tempfile
import time
from array import array
from collections import defaultdict, deque
from collections.abc import Generator, Mapping, Sequence
from concurrent.futures import Future
from pathlib import Path
from typing import Final, Self

import msgspec
import tantivy

from homodgcat.bundle import models as bm
from homodgcat.bundle.archive import replace_dir
from homodgcat.core import tokenize as tok
from homodgcat.core.codec import staging_path
from homodgcat.core.logging import spawn_executor
from homodgcat.core.resources import BuildConcurrency, resolve_build_concurrency
from homodgcat.core.ruby import decode_ruby_annotations
from homodgcat.core.types import LOCALES, Locale
from homodgcat.pipeline import index_stream
from homodgcat.pipeline import sqlite_writer as sw

_RUBY_GAP: Final = "\x1f \x1f \x1f"
_DEFAULT_HEAP_SIZE: Final = 512_000_000
_ALPHA_DECODER: Final = msgspec.msgpack.Decoder(list[tuple[str, str, int]])
_EN_TEXT_KEYS: Final = ("lit_bi", "lit_uni", "lit_bi_cs", "lit_uni_cs", "value_stem")
_EN_RUBY_DEFS: Final = tuple((f"ruby_{k.removeprefix('value_')}", "bi" in k) for k in _EN_TEXT_KEYS)
_RAW_FIELDS: Final = (
    "text_source scopes ref_scopes excel_scopes changelog_scopes "
    "speaker_scopes talk_role_scopes collection_scopes chapter_scopes activity_scopes"
)
_U64_FAST: Final = "doc_id browse_newest_key browse_oldest_key alpha_rank length_sort_key"
_U64_IDX: Final = "span_id record_span_ids"

type _AlphaSource = tuple[Path | None, int, Mapping[int, int] | None]
type _MemShard = tuple[int, int, Path, Path, Path]


class _StreamAbortedError(Exception):
    pass


def _resolve_threads(num_threads: int, resolved: BuildConcurrency) -> dict[Locale, int]:
    en_t = num_threads if num_threads > 0 else resolved.tantivy_threads
    return {"EN": en_t, "CHS": en_t if num_threads > 0 else min(en_t, 2)}


def create_schema(locale: Locale) -> tantivy.Schema:
    b = tantivy.SchemaBuilder()
    for names, indexed, fast in ((_U64_FAST, False, True), (_U64_IDX, True, False)):
        for n in names.split():
            b.add_unsigned_field(n, stored=False, indexed=indexed, fast=fast)
    specs: tuple[tuple[str, str, str], ...] = (
        (("lit_uni ruby_lit_uni", "whitespace", "position"),)
        if locale == "CHS"
        else (
            ("lit_bi lit_bi_cs ruby_lit_bi ruby_lit_bi_cs", "whitespace", "position"),
            ("lit_uni lit_uni_cs ruby_lit_uni ruby_lit_uni_cs", "whitespace", "basic"),
            ("value_stem ruby_stem", "en_stem", "freq"),
        )
    )
    for names, tok_name, opt in ((_RAW_FIELDS, "raw", "basic"), *specs):
        for n in names.split():
            b.add_text_field(n, stored=False, fast=False, tokenizer_name=tok_name, index_option=opt)
    return b.build()


def _populate_text_tokens(
    doc: dict[str, object], text: str, ruby_json: str, *, is_chs: bool
) -> dict[str, object]:
    if is_chs:
        if uni := tok.tokenize_literal_unigrams(text):
            doc["lit_uni"] = uni
    else:
        vals = (*tok.tokenize_literal_pair(text), tok.tokenize_stem_input(text))
        doc.update((k, v) for k, v in zip(_EN_TEXT_KEYS, vals, strict=True) if v)
    if ruby_json and (rubies := decode_ruby_annotations(ruby_json)):
        ruby_strs: dict[str, list[str]] = defaultdict(list)
        for ann in rubies:
            if not (t := ann.text).strip():
                continue
            pairs = (
                ((("ruby_lit_uni", True), tok.tokenize_literal_unigrams(t)),)
                if is_chs
                else zip(
                    _EN_RUBY_DEFS,
                    (*tok.tokenize_literal_pair(t), tok.tokenize_stem_input(t)),
                    strict=True,
                )
            )
            for (key, gap), v in pairs:
                if v:
                    bkt = ruby_strs[key]
                    if gap and bkt:
                        bkt.append(_RUBY_GAP)
                    bkt.append(v)
        doc.update(ruby_strs)
    return doc


@contextlib.contextmanager
def _staged_writer(
    index_dir: Path, locale: Locale, *, heap_size: int, threads: int
) -> Generator[tuple[tantivy.Schema, tantivy.IndexWriter]]:
    target = Path(index_dir).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = staging_path(target)
    staging.mkdir(parents=True, exist_ok=False)
    schema = create_schema(locale)
    index: tantivy.Index | None = None
    writer: tantivy.IndexWriter | None = None
    try:
        index = tantivy.Index(schema, path=str(staging))
        writer = index.writer(heap_size=heap_size, num_threads=threads)
        yield schema, writer
        writer.commit()
        writer.wait_merging_threads()
        writer = index = None
        replace_dir(staging, target)
    except BaseException:
        writer = index = None
        shutil.rmtree(staging, ignore_errors=True)
        raise


def _tokenize_mem_shard(
    shard: _MemShard, locale: Locale, alpha: _AlphaSource, meta_path: Path, bkt: Path | None
) -> Path:
    _, _, dp, rp, out_path = shard
    payloads = index_stream.iter_mem_shard_payloads(
        dp, rp, locale, alpha_source=alpha, shared_meta_path=meta_path, dialogue_bucket_path=bkt
    )
    is_chs, encode_into = locale == "CHS", msgspec.json.Encoder().encode_into
    buf, tmp_out = bytearray(), out_path.with_suffix(".jsonl.tmp")
    append_byte = buf.append
    with tmp_out.open("wb", buffering=0) as fh:
        write = fh.write
        for text, ruby_json, doc in payloads:
            encode_into(_populate_text_tokens(doc, text, ruby_json, is_chs=is_chs), buf, -1)
            append_byte(10)
            if len(buf) >= (1 << 20):
                write(buf)
                buf.clear()
        if buf:
            write(buf)
    tmp_out.replace(out_path)
    return out_path


def _write_locale_index_streaming(
    out_dir: Path, loc: Locale, paths: list[Path], abort_marker: Path, heap_size: int, threads: int
) -> int:
    if abort_marker.exists():
        return 0
    try:
        with _staged_writer(out_dir, loc, heap_size=heap_size, threads=threads) as (_, writer):
            add_json, count, remaining = writer.add_json, 0, list(paths)
            while remaining:
                if abort_marker.exists():
                    raise _StreamAbortedError
                pending: list[Path] = []
                for p in remaining:
                    if not p.exists():
                        pending.append(p)
                        continue
                    try:
                        with p.open("r", encoding="utf-8", buffering=1 << 20) as fh:
                            while lines := fh.readlines(4 << 20):
                                deque(map(add_json, lines), maxlen=0)
                                count += len(lines)
                    finally:
                        p.unlink(missing_ok=True)
                if len(pending) == len(remaining):
                    time.sleep(0.002)
                remaining = pending
            return count
    except _StreamAbortedError:
        return 0


def _build_alpha_ranks_from_parts(
    part_paths: Sequence[Path], loc_range: tuple[int, int, int] | None, out_file: Path
) -> _AlphaSource:
    items: list[tuple[str, str, int]] = []
    for p in part_paths:
        try:
            if raw := p.read_bytes():
                items.extend(_ALPHA_DECODER.decode(raw))
        finally:
            p.unlink(missing_ok=True)
    items.sort()
    if loc_range is None:
        return None, 0, None
    min_id, max_id, count = loc_range
    span = max_id - min_id + 1
    if span <= max(4 * max(count, 1), 1_000_000):
        ranks = array("I", [0]) * span
        for rank, (_, _, doc_id) in enumerate(items, start=1):
            ranks[doc_id - min_id] = rank
        out_file.write_bytes(ranks.tobytes())
        return out_file, min_id, None
    return None, 0, {doc_id: rank for rank, (_, _, doc_id) in enumerate(items, start=1)}


def _build_locale_from_sqlite(
    index_dir: Path, sqlite_path: Path, locale: Locale, heap_size: int, threads: int
) -> int:
    is_chs, count, from_dict = locale == "CHS", 0, tantivy.Document.from_dict
    with _staged_writer(index_dir, locale, heap_size=heap_size, threads=threads) as (schema, w):
        for text, ruby_json, doc in index_stream.iter_doc_payloads(sqlite_path, locale):
            w.add_document(
                from_dict(_populate_text_tokens(doc, text, ruby_json, is_chs=is_chs), schema)
            )
            count += 1
    return count


class OverlappedTantivySession:
    def __init__(
        self,
        bundle_dir: Path,
        distinct_texts: Sequence[bm.DistinctTextRow],
        version_spans: sw.PreparedVersionSpans,
        *,
        heap_size: int = _DEFAULT_HEAP_SIZE,
        num_threads: int = 0,
        max_workers: int | None = None,
        concurrency: BuildConcurrency | None = None,
    ) -> None:
        if max_workers is not None and max_workers < 1:
            raise ValueError("max_workers must be >= 1")
        base = Path(bundle_dir) / bm.TANTIVY_DIRNAME
        resolved = concurrency or resolve_build_concurrency(max_workers)
        threads = _resolve_threads(num_threads, resolved)
        self._tok_workers = max(2, min(4, resolved.tantivy_workers, max(2, resolved.workers - 2)))
        self._tmp_obj = tempfile.TemporaryDirectory(
            prefix="homodgcat_tantivy_", ignore_cleanup_errors=True
        )
        td = self.tmp_dir = Path(self._tmp_obj.name)
        self._abort_marker = td / ".abort"
        self._pool = spawn_executor(self._tok_workers + 2)
        sub = self._pool.submit
        self._alpha_merge: dict[Locale, Future[_AlphaSource]] = {}
        self._writers: dict[Locale, Future[int]] = {}
        self._shard_futs: list[Future[Path]] = []
        self._shards: dict[Locale, list[_MemShard]] = {"CHS": [], "EN": []}
        self._loc_ranges: dict[Locale, tuple[int, int, int] | None] = {"CHS": None, "EN": None}
        self._alpha_parts: dict[Locale, list[Future[Path]]] = {"CHS": [], "EN": []}
        self._finished = self._closed = False
        try:
            docs_by_loc = index_stream.split_distinct_texts_by_locale(distinct_texts)
            for loc in ("EN", "CHS"):
                loc_docs, pfx, is_en = docs_by_loc[loc], loc.lower(), loc == "EN"
                if loc_docs:
                    self._loc_ranges[loc] = (loc_docs[0].doc_id, loc_docs[-1].doc_id, len(loc_docs))
                    n_s = max(self._tok_workers + (8 if is_en else 4), 16 if is_en else 12)
                    bounds = index_stream.split_slice_bounds(len(loc_docs), n_s, starters=True)
                    for i, (s_lo, s_hi) in enumerate(bounds):
                        dp, rp = td / f"mem_docs_{pfx}_{i}.bin", td / f"mem_recs_{pfx}_{i}.bin"
                        jp, ap = td / f"{pfx}_{i}.jsonl", td / f"alpha_part_{pfx}_{i}.bin"
                        d_lo, d_hi = index_stream.write_locale_doc_shard(
                            loc_docs[s_lo:s_hi],
                            dp,
                            span_id_by_mask=version_spans.span_id_by_mask,
                            span_meta_by_id=version_spans.span_meta_by_id,
                        )
                        self._shards[loc].append((d_lo, d_hi, dp, rp, jp))
                        self._alpha_parts[loc].append(
                            sub(index_stream.write_alpha_key_part_from_mem_shard, dp, loc, ap)
                        )
                    loc_docs.clear()
            for loc in ("EN", "CHS"):
                wf = sub(
                    _write_locale_index_streaming,
                    base / loc.lower(),
                    loc,
                    [s[4] for s in self._shards[loc]],
                    self._abort_marker,
                    heap_size,
                    threads[loc],
                )
                wf.add_done_callback(self._on_err)
                self._writers[loc] = wf
        except BaseException:
            self.close(cancel=True)
            raise

    @property
    def rec_shard_targets(self) -> dict[Locale, list[tuple[int, int, Path]]]:
        return {loc: [(s[0], s[1], s[3]) for s in self._shards[loc]] for loc in LOCALES}

    @property
    def shard_ranges_by_locale(self) -> dict[Locale, list[tuple[int, int]]]:
        return {loc: [(s[0], s[1]) for s in self._shards[loc]] for loc in LOCALES}

    def _on_err(self, fut: Future[int] | Future[Path]) -> None:
        if fut.cancelled() or fut.exception() is not None:
            self.abort()

    def abort(self) -> None:
        with contextlib.suppress(OSError):
            self._abort_marker.write_bytes(b"1")

    def start_alpha_merge(self) -> None:
        if self._alpha_merge:
            return
        try:
            for loc in ("EN", "CHS"):
                parts = [f.result() for f in self._alpha_parts[loc]]
                self._alpha_parts[loc].clear()
                out_f = self.tmp_dir / f"alpha_{loc.lower()}.bin"
                self._alpha_merge[loc] = self._pool.submit(
                    _build_alpha_ranks_from_parts, parts, self._loc_ranges[loc], out_f
                )
        except BaseException:
            self.abort()
            raise

    def dispatch_tokenizers(
        self,
        shared_meta_path: Path,
        dlg_buckets_by_locale: Mapping[Locale, Sequence[Path | None]] | None,
    ) -> None:
        if not self._alpha_merge:
            self.start_alpha_merge()
        alphas: dict[Locale, _AlphaSource] = {}

        def _submit(loc: Locale, i: int, s: _MemShard) -> None:
            bkt = dlg_buckets_by_locale[loc][i] if dlg_buckets_by_locale is not None else None
            fut = self._pool.submit(_tokenize_mem_shard, s, loc, alphas[loc], shared_meta_path, bkt)
            fut.add_done_callback(self._on_err)
            self._shard_futs.append(fut)

        try:
            en_s = self._shards["EN"]
            alphas["EN"] = self._alpha_merge["EN"].result()
            lead = min(max(1, self._tok_workers // 2), len(en_s))
            for i in range(lead):
                _submit("EN", i, en_s[i])
            alphas["CHS"] = self._alpha_merge["CHS"].result()
            pairs = itertools.zip_longest(
                enumerate(en_s[lead:], lead), enumerate(self._shards["CHS"])
            )
            for en_e, chs_e in pairs:
                for loc, e in (("EN", en_e), ("CHS", chs_e)):
                    if e is not None:
                        _submit(loc, *e)
        except BaseException:
            self.abort()
            raise

    def finish(self) -> dict[Locale, int]:
        try:
            for fut in self._shard_futs:
                fut.result()
            counts: dict[Locale, int] = {loc: self._writers[loc].result() for loc in ("EN", "CHS")}
            self._finished = True
            return counts
        except BaseException:
            self.abort()
            raise

    def close(self, *, cancel: bool = False) -> None:
        if self._closed:
            return
        self._closed = True
        should_cancel = cancel or not self._finished
        if should_cancel:
            self.abort()
        try:
            self._pool.shutdown(wait=True, cancel_futures=should_cancel)
        finally:
            self._tmp_obj.cleanup()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type: type[BaseException] | None, *_: object) -> None:
        self.close(cancel=exc_type is not None)


start_overlapped_tantivy = OverlappedTantivySession


def build_tantivy_indexes(
    bundle_dir: Path,
    sqlite_path: Path,
    *,
    heap_size: int = _DEFAULT_HEAP_SIZE,
    num_threads: int = 0,
    max_workers: int | None = None,
) -> dict[Locale, int]:
    if max_workers is not None and max_workers < 1:
        raise ValueError("max_workers must be >= 1")
    sq, base = Path(sqlite_path), Path(bundle_dir) / bm.TANTIVY_DIRNAME
    resolved = resolve_build_concurrency(max_workers)
    threads = _resolve_threads(num_threads, resolved)
    if resolved.tantivy_workers <= 1:
        return {
            loc: _build_locale_from_sqlite(base / loc.lower(), sq, loc, heap_size, threads["EN"])
            for loc in LOCALES
        }
    with spawn_executor(2) as pool:
        futs = {
            loc: pool.submit(
                _build_locale_from_sqlite, base / loc.lower(), sq, loc, heap_size, threads[loc]
            )
            for loc in ("EN", "CHS")
        }
        return {loc: futs[loc].result() for loc in LOCALES}
