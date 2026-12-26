from __future__ import annotations

import contextlib
import itertools
import shutil
import tempfile
import time
from array import array
from collections import defaultdict, deque
from collections.abc import Callable, Generator, Mapping, Sequence
from concurrent.futures import Future, as_completed
from pathlib import Path
from types import TracebackType
from typing import Final, Self

import msgspec
import tantivy

from homodgcat.bundle import models as bm
from homodgcat.bundle.archive import replace_dir
from homodgcat.bundle.models import TANTIVY_DIRNAME
from homodgcat.core import tokenize as tok
from homodgcat.core.codec import staging_path
from homodgcat.core.logging import spawn_executor
from homodgcat.core.resources import BuildConcurrency, resolve_build_concurrency
from homodgcat.core.ruby import decode_ruby_annotations
from homodgcat.core.types import LOCALES, Locale
from homodgcat.pipeline import index_stream

_RUBY_GAP_SENTINEL: Final = "\x1f \x1f \x1f"
_PARALLEL_SQLITE_MIN_BYTES: Final = 1_000_000
_DEFAULT_HEAP_SIZE: Final = 512_000_000
_DENSE_ALPHA_MAX_SPAN_RATIO: Final = 4
_DENSE_ALPHA_MIN_SPAN_LIMIT: Final = 1_000_000
_JSONL_FLUSH_BYTES: Final = 1 << 20
_JSONL_READ_CHUNK_BYTES: Final = 4 << 20
_STREAM_POLL_SECONDS: Final = 0.002
_OVERLAP_MAX_TOK_WORKERS: Final = 4
_ALPHA_DECODER: Final = msgspec.msgpack.Decoder(list[tuple[str, str, int]])

type _AlphaSource = tuple[Path | None, int, Mapping[int, int] | None]
type _MemShardSpec = tuple[int, int, Path, Path, Path]
type _ShardSource = tuple[Path, tuple[int, int]] | tuple[Path, Path]


class _StreamAbortedError(Exception):
    pass


def _touch_abort(marker: Path) -> None:
    with contextlib.suppress(OSError):
        marker.write_bytes(b"1")


def _abort_cb(marker: Path) -> Callable[[Future[int] | Future[Path]], None]:
    def _cb(fut: Future[int] | Future[Path]) -> None:
        if fut.cancelled() or fut.exception() is not None:
            _touch_abort(marker)

    return _cb


def _resolve_threads(num_threads: int, resolved: BuildConcurrency) -> dict[Locale, int]:
    en_t = num_threads if num_threads > 0 else resolved.tantivy_threads
    return {"EN": en_t, "CHS": en_t if num_threads > 0 else min(en_t, 2)}


def create_schema(locale: Locale) -> tantivy.Schema:
    builder = tantivy.SchemaBuilder()
    u64_fast = (
        "doc_id browse_newest_key browse_oldest_key alpha_rank "
        "length_sort_key value_first_seen_code"
    )
    u64_idx = (
        "pair_first_seen_codes_latest_rel pair_first_seen_codes_latest_beta "
        "pair_first_seen_codes_rel pair_first_seen_codes_all"
    )
    for names, indexed, fast in ((u64_fast, False, True), (u64_idx, True, False)):
        for name in names.split():
            builder.add_unsigned_field(name, stored=False, indexed=indexed, fast=fast)
    raw = (
        "text_source scopes ref_scopes excel_scopes changelog_scopes "
        "speaker_scopes talk_role_scopes collection_scopes chapter_scopes activity_scopes"
    )
    specs: list[tuple[str, str, str]] = [(raw, "raw", "basic")]
    if locale == "CHS":
        specs.append(("lit_uni ruby_lit_uni", "whitespace", "position"))
    else:
        specs.extend(
            (
                ("lit_bi lit_bi_cs ruby_lit_bi ruby_lit_bi_cs", "whitespace", "position"),
                ("lit_uni lit_uni_cs ruby_lit_uni ruby_lit_uni_cs", "whitespace", "basic"),
                ("value_stem ruby_stem", "en_stem", "freq"),
            )
        )
    for names, tok_name, opt in specs:
        for name in names.split():
            builder.add_text_field(
                name, stored=False, fast=False, tokenizer_name=tok_name, index_option=opt
            )
    return builder.build()


def _populate_ruby_tokens(doc: dict[str, object], ruby_json: str, *, is_chs: bool) -> None:
    if not (rubies := decode_ruby_annotations(ruby_json)):
        return
    if is_chs:
        parts: list[str] = []
        for ann in rubies:
            if ann.text.strip() and (uni := tok.tokenize_literal_unigrams(ann.text)):
                if parts:
                    parts.append(_RUBY_GAP_SENTINEL)
                parts.append(uni)
        if parts:
            doc["ruby_lit_uni"] = parts
        return
    ruby_strs: dict[str, list[str]] = defaultdict(list)
    for ann in rubies:
        if not ann.text.strip():
            continue
        t_bi, t_uni, t_bi_cs, t_uni_cs = tok.tokenize_literal_pair(ann.text)
        for key, val, gap in (
            ("ruby_lit_bi", t_bi, True),
            ("ruby_lit_uni", t_uni, False),
            ("ruby_lit_bi_cs", t_bi_cs, True),
            ("ruby_lit_uni_cs", t_uni_cs, False),
            ("ruby_stem", tok.tokenize_stem_input(ann.text), False),
        ):
            if val:
                b = ruby_strs[key]
                if gap and b:
                    b.append(_RUBY_GAP_SENTINEL)
                b.append(val)
    if ruby_strs:
        doc.update(ruby_strs)


def _populate_text_tokens(
    doc: dict[str, object], text: str, ruby_json: str, *, is_chs: bool
) -> dict[str, object]:
    if is_chs:
        if unigrams := tok.tokenize_literal_unigrams(text):
            doc["lit_uni"] = unigrams
    else:
        bi, uni, bi_cs, uni_cs = tok.tokenize_literal_pair(text)
        if bi:
            doc["lit_bi"] = bi
        if uni:
            doc["lit_uni"] = uni
        if bi_cs:
            doc["lit_bi_cs"] = bi_cs
        if uni_cs:
            doc["lit_uni_cs"] = uni_cs
        if stem := tok.tokenize_stem_input(text):
            doc["value_stem"] = stem
    if ruby_json:
        _populate_ruby_tokens(doc, ruby_json, is_chs=is_chs)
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


def _tokenize_to_jsonl(
    source: _ShardSource,
    locale: Locale,
    out_path: Path,
    alpha: _AlphaSource,
    shared_meta_path: Path | None,
    dialogue_bucket_path: Path | None,
    atomic: bool,
) -> Path:
    src0, src1 = source
    if isinstance(src1, Path):
        assert shared_meta_path is not None
        payloads = index_stream.iter_mem_shard_payloads(
            src0,
            src1,
            locale,
            alpha_source=alpha,
            shared_meta_path=shared_meta_path,
            dialogue_bucket_path=dialogue_bucket_path,
            unlink_inputs=True,
        )
    else:
        payloads = index_stream.iter_doc_payloads(
            src0,
            locale,
            doc_id_range=src1,
            alpha_source=alpha,
            shared_meta_path=shared_meta_path,
            dialogue_bucket_path=dialogue_bucket_path,
            dialogue_preloaded=shared_meta_path is not None,
        )
    is_chs = locale == "CHS"
    encode_into = msgspec.json.Encoder().encode_into
    buf = bytearray()
    append_byte = buf.append
    write_path = out_path.with_suffix(".jsonl.tmp") if atomic else out_path
    with write_path.open("wb", buffering=0) as fh:
        write = fh.write
        for text, ruby_json, doc in payloads:
            encode_into(_populate_text_tokens(doc, text, ruby_json, is_chs=is_chs), buf, -1)
            append_byte(10)
            if len(buf) >= _JSONL_FLUSH_BYTES:
                write(buf)
                buf.clear()
        if buf:
            write(buf)
    if atomic:
        write_path.replace(out_path)
    return out_path


def _feed_jsonl_file(writer: tantivy.IndexWriter, shard_path: Path) -> int:
    add_json, count = writer.add_json, 0
    try:
        with shard_path.open("r", encoding="utf-8", buffering=1 << 20) as fh:
            while lines := fh.readlines(_JSONL_READ_CHUNK_BYTES):
                deque(map(add_json, lines), maxlen=0)
                count += len(lines)
    finally:
        shard_path.unlink(missing_ok=True)
    return count


def _write_locale_index_streaming(
    out_dir: Path,
    locale: Locale,
    paths: list[Path],
    abort_marker: Path,
    heap_size: int,
    threads: int,
) -> int:
    if abort_marker.exists():
        return 0
    try:
        with _staged_writer(out_dir, locale, heap_size=heap_size, threads=threads) as (_, writer):
            count, remaining = 0, list(paths)
            while remaining:
                if abort_marker.exists():
                    raise _StreamAbortedError
                pending: list[Path] = []
                for p in remaining:
                    if p.exists():
                        count += _feed_jsonl_file(writer, p)
                    else:
                        pending.append(p)
                if len(pending) == len(remaining):
                    time.sleep(_STREAM_POLL_SECONDS)
                remaining = pending
            return count
    except _StreamAbortedError:
        return 0


def _prepare_alpha_ranks(
    items: list[tuple[str, str, int]], loc_range: tuple[int, int, int] | None, out_file: Path
) -> _AlphaSource:
    items.sort()
    if loc_range is None:
        return None, 0, None
    min_id, max_id, count = loc_range
    span = max_id - min_id + 1
    if span <= max(_DENSE_ALPHA_MAX_SPAN_RATIO * max(count, 1), _DENSE_ALPHA_MIN_SPAN_LIMIT):
        ranks = array("I", [0]) * span
        for rank, (_, _, doc_id) in enumerate(items, start=1):
            ranks[doc_id - min_id] = rank
        out_file.write_bytes(ranks.tobytes())
        return out_file, min_id, None
    return None, 0, {doc_id: rank for rank, (_, _, doc_id) in enumerate(items, start=1)}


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
    return _prepare_alpha_ranks(items, loc_range, out_file)


def _dispatch_interleaved[T](
    en_items: Sequence[T],
    tok_workers: int,
    submit: Callable[[Locale, int, T], Future[Path]],
    prepare_chs: Callable[[], Sequence[T]],
) -> tuple[list[Future[Path]], list[Future[Path]]]:
    lead = min(max(1, tok_workers // 2), len(en_items))
    en_futs = [submit("EN", i, en_items[i]) for i in range(lead)]
    chs_items = prepare_chs()
    chs_futs: list[Future[Path]] = []
    for en_e, chs_e in itertools.zip_longest(
        enumerate(en_items[lead:], lead), enumerate(chs_items)
    ):
        if en_e is not None:
            en_futs.append(submit("EN", *en_e))
        if chs_e is not None:
            chs_futs.append(submit("CHS", *chs_e))
    return en_futs, chs_futs


def _split_id_ranges(lo: int, hi: int, n: int, *, starters: bool = False) -> list[tuple[int, int]]:
    return [
        (lo + a, lo + b)
        for a, b in index_stream.split_slice_bounds(hi - lo + 1, n, starters=starters)
    ]


def _build_tantivy_indexes_parallel(
    dirs: Mapping[Locale, Path],
    sqlite_path: Path,
    bounds: tuple[int, int],
    *,
    heap_size: int,
    workers: int,
    threads: Mapping[Locale, int],
) -> dict[Locale, int]:
    with (
        tempfile.TemporaryDirectory(prefix="homodgcat_tantivy_", ignore_cleanup_errors=True) as tmp,
        spawn_executor(workers + 1) as pool,
    ):
        tmp_dir, abort_marker = Path(tmp), Path(tmp) / ".abort"
        alpha_futs = [
            pool.submit(index_stream.compute_alpha_key_shard, sqlite_path, lo, hi)
            for lo, hi in _split_id_ranges(bounds[0], bounds[1], max(workers * 3, 24))
        ]
        meta_path, dlg_rows = index_stream.prepare_parallel_stream_data(sqlite_path, tmp_dir)
        items: dict[Locale, list[tuple[str, str, int]]] = {"CHS": [], "EN": []}
        ranges: dict[Locale, tuple[int, int, int] | None] = {"CHS": None, "EN": None}
        for fut in alpha_futs:
            cb, eb, cp, ep = fut.result()
            for loc, raw, part in zip(LOCALES, (cb, eb), (cp, ep), strict=True):
                if part is not None:
                    cur = ranges[loc]
                    ranges[loc] = (
                        part
                        if cur is None
                        else (min(cur[0], part[0]), max(cur[1], part[1]), cur[2] + part[2])
                    )
                if raw:
                    items[loc].extend(_ALPHA_DECODER.decode(raw))

        alphas: dict[Locale, _AlphaSource] = {}
        buckets: dict[Locale, list[Path | None]] = {"CHS": [], "EN": []}
        s_counts: dict[Locale, int] = {"EN": max(workers + 8, 16), "CHS": max(workers + 4, 12)}
        on_err = _abort_cb(abort_marker)
        chs_writer: Future[int] | None = None

        def _prep(loc: Locale) -> list[tuple[int, int]]:
            lr = ranges[loc]
            alphas[loc] = _prepare_alpha_ranks(items[loc], lr, tmp_dir / f"alpha_{loc.lower()}.bin")
            items[loc].clear()
            sr = _split_id_ranges(lr[0], lr[1], s_counts[loc], starters=True) if lr else []
            if dlg_rows is not None:
                buckets[loc] = index_stream.write_dialogue_buckets(dlg_rows[loc], sr, tmp_dir, loc)
                dlg_rows[loc].clear()
            else:
                buckets[loc] = [None] * len(sr)
            return sr

        def _submit(loc: Locale, i: int, dr: tuple[int, int]) -> Future[Path]:
            is_chs = loc == "CHS"
            fut = pool.submit(
                _tokenize_to_jsonl,
                (sqlite_path, dr),
                loc,
                tmp_dir / f"{loc.lower()}_{i}.jsonl",
                alphas[loc],
                meta_path,
                buckets[loc][i],
                is_chs,
            )
            if is_chs:
                fut.add_done_callback(on_err)
            return fut

        def _prep_chs() -> list[tuple[int, int]]:
            nonlocal chs_writer
            sr = _prep("CHS")
            chs_writer = pool.submit(
                _write_locale_index_streaming,
                dirs["CHS"],
                "CHS",
                [tmp_dir / f"chs_{i}.jsonl" for i in range(len(sr))],
                abort_marker,
                heap_size,
                threads["CHS"],
            )
            return sr

        try:
            en_futs, chs_futs = _dispatch_interleaved(_prep("EN"), workers, _submit, _prep_chs)
            en_count = 0
            with _staged_writer(dirs["EN"], "EN", heap_size=heap_size, threads=threads["EN"]) as (
                _,
                w,
            ):
                for fut in as_completed(en_futs):
                    en_count += _feed_jsonl_file(w, fut.result())
        except BaseException:
            _touch_abort(abort_marker)
            raise
        for fut in chs_futs:
            fut.result()
        assert chs_writer is not None
        return {"CHS": chs_writer.result(), "EN": en_count}


class OverlappedTantivySession:
    def __init__(
        self,
        bundle_dir: Path,
        distinct_texts: Sequence[bm.DistinctTextRow],
        *,
        heap_size: int = _DEFAULT_HEAP_SIZE,
        num_threads: int = 0,
        max_workers: int | None = None,
        concurrency: BuildConcurrency | None = None,
    ) -> None:
        if max_workers is not None and max_workers < 1:
            raise ValueError("max_workers must be >= 1")
        base = Path(bundle_dir) / TANTIVY_DIRNAME
        dirs: dict[Locale, Path] = {"CHS": base / "chs", "EN": base / "en"}
        resolved = (
            concurrency if concurrency is not None else resolve_build_concurrency(max_workers)
        )
        threads = _resolve_threads(num_threads, resolved)
        self._tok_workers = max(
            2, min(_OVERLAP_MAX_TOK_WORKERS, resolved.tantivy_workers, max(2, resolved.workers - 2))
        )
        self._tmp_dir_obj = tempfile.TemporaryDirectory(
            prefix="homodgcat_tantivy_", ignore_cleanup_errors=True
        )
        self.tmp_dir = Path(self._tmp_dir_obj.name)
        self._abort_marker = self.tmp_dir / ".abort"
        self._on_err = _abort_cb(self._abort_marker)
        self._pool = spawn_executor(self._tok_workers + 2)
        self._alpha_merge_futures: dict[Locale, Future[_AlphaSource]] = {}
        self._shard_futures: list[Future[Path]] = []
        self._finished = self._closed = False
        self._shards: dict[Locale, list[_MemShardSpec]] = {"CHS": [], "EN": []}
        self._loc_ranges: dict[Locale, tuple[int, int, int] | None] = {"CHS": None, "EN": None}
        self._alpha_parts: dict[Locale, list[Future[Path]]] = {"CHS": [], "EN": []}
        self.rec_shard_targets: dict[Locale, list[tuple[int, int, Path]]] = {"CHS": [], "EN": []}
        self.shard_ranges_by_locale: dict[Locale, list[tuple[int, int]]] = {"CHS": [], "EN": []}
        try:
            docs_by_loc = index_stream.split_distinct_texts_by_locale(distinct_texts)
            shard_targets: tuple[tuple[Locale, int], ...] = (
                ("EN", max(self._tok_workers + 8, 16)),
                ("CHS", max(self._tok_workers + 4, 12)),
            )
            for loc, n_shards in shard_targets:
                loc_docs = docs_by_loc[loc]
                if not loc_docs:
                    continue
                self._loc_ranges[loc] = (loc_docs[0].doc_id, loc_docs[-1].doc_id, len(loc_docs))
                pfx = loc.lower()
                for i, (s_lo, s_hi) in enumerate(
                    index_stream.split_slice_bounds(len(loc_docs), n_shards, starters=True)
                ):
                    dp = self.tmp_dir / f"mem_docs_{pfx}_{i}.bin"
                    d_lo, d_hi = index_stream.write_locale_doc_shard(loc_docs[s_lo:s_hi], dp)
                    rp, jp = (
                        self.tmp_dir / f"mem_recs_{pfx}_{i}.bin",
                        self.tmp_dir / f"{pfx}_{i}.jsonl",
                    )
                    self._shards[loc].append((d_lo, d_hi, dp, rp, jp))
                    self.rec_shard_targets[loc].append((d_lo, d_hi, rp))
                    self.shard_ranges_by_locale[loc].append((d_lo, d_hi))
                    self._alpha_parts[loc].append(
                        self._pool.submit(
                            index_stream.write_alpha_key_part_from_mem_shard,
                            dp,
                            loc,
                            self.tmp_dir / f"alpha_part_{pfx}_{i}.bin",
                        )
                    )
                loc_docs.clear()
            self._writer_futures: dict[Locale, Future[int]] = {}
            for loc in ("EN", "CHS"):
                fut = self._pool.submit(
                    _write_locale_index_streaming,
                    dirs[loc],
                    loc,
                    [s[4] for s in self._shards[loc]],
                    self._abort_marker,
                    heap_size,
                    threads[loc],
                )
                fut.add_done_callback(self._on_err)
                self._writer_futures[loc] = fut
        except BaseException:
            self.close(cancel=True)
            raise

    def abort(self) -> None:
        _touch_abort(self._abort_marker)

    def start_alpha_merge(self) -> None:
        if self._alpha_merge_futures:
            return
        try:
            for loc in ("EN", "CHS"):
                parts = [fut.result() for fut in self._alpha_parts[loc]]
                self._alpha_parts[loc].clear()
                self._alpha_merge_futures[loc] = self._pool.submit(
                    _build_alpha_ranks_from_parts,
                    parts,
                    self._loc_ranges[loc],
                    self.tmp_dir / f"alpha_{loc.lower()}.bin",
                )
        except BaseException:
            self.abort()
            raise

    def dispatch_tokenizers(
        self,
        shared_meta_path: Path,
        dlg_buckets_by_locale: Mapping[Locale, Sequence[Path | None]] | None,
    ) -> None:
        if not self._alpha_merge_futures:
            self.start_alpha_merge()
        alphas: dict[Locale, _AlphaSource] = {}

        def _submit(loc: Locale, i: int, spec: _MemShardSpec) -> Future[Path]:
            _, _, dp, rp, jp = spec
            bkt = dlg_buckets_by_locale[loc][i] if dlg_buckets_by_locale is not None else None
            fut = self._pool.submit(
                _tokenize_to_jsonl, (dp, rp), loc, jp, alphas[loc], shared_meta_path, bkt, True
            )
            fut.add_done_callback(self._on_err)
            return fut

        def _prep_chs() -> list[_MemShardSpec]:
            alphas["CHS"] = self._alpha_merge_futures["CHS"].result()
            return self._shards["CHS"]

        try:
            alphas["EN"] = self._alpha_merge_futures["EN"].result()
            en_f, chs_f = _dispatch_interleaved(
                self._shards["EN"], self._tok_workers, _submit, _prep_chs
            )
            self._shard_futures.extend((*en_f, *chs_f))
        except BaseException:
            self.abort()
            raise

    def finish(self) -> dict[Locale, int]:
        try:
            for fut in self._shard_futures:
                fut.result()
            en_n, chs_n = self._writer_futures["EN"].result(), self._writer_futures["CHS"].result()
            self._finished = True
            return {"CHS": chs_n, "EN": en_n}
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
            self._tmp_dir_obj.cleanup()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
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
    sqlite_path = Path(sqlite_path)
    base = Path(bundle_dir) / TANTIVY_DIRNAME
    dirs: dict[Locale, Path] = {"CHS": base / "chs", "EN": base / "en"}
    resolved = resolve_build_concurrency(max_workers)
    threads = _resolve_threads(num_threads, resolved)
    if (
        resolved.tantivy_workers > 1
        and sqlite_path.stat().st_size >= _PARALLEL_SQLITE_MIN_BYTES
        and (bounds := index_stream.read_global_doc_id_bounds(sqlite_path)) is not None
    ):
        return _build_tantivy_indexes_parallel(
            dirs,
            sqlite_path,
            bounds,
            heap_size=heap_size,
            workers=resolved.tantivy_workers,
            threads=threads,
        )
    from_dict = tantivy.Document.from_dict
    counts: dict[Locale, int] = {}
    for loc in LOCALES:
        is_chs, count = loc == "CHS", 0
        with _staged_writer(dirs[loc], loc, heap_size=heap_size, threads=threads["EN"]) as (
            schema,
            w,
        ):
            for text, ruby_json, doc in index_stream.iter_doc_payloads(sqlite_path, loc):
                w.add_document(
                    from_dict(_populate_text_tokens(doc, text, ruby_json, is_chs=is_chs), schema)
                )
                count += 1
        counts[loc] = count
    return counts
