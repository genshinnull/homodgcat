from __future__ import annotations

import contextlib
import itertools
import shutil
import tempfile
import time
from array import array
from collections import defaultdict, deque
from collections.abc import Generator, Mapping, Sequence
from concurrent.futures import Future, ProcessPoolExecutor, as_completed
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
type _AlphaSource = tuple[Path | None, int, Mapping[int, int] | None]
type _MemShardSpec = tuple[int, int, Path, Path, Path]
_OVERLAP_MAX_TOK_WORKERS: Final = 4


class _StreamAbortedError(Exception):
    pass


def _add_u64_field(
    builder: tantivy.SchemaBuilder, names: str, *, indexed: bool, fast: bool
) -> None:
    for name in names.split():
        builder.add_unsigned_field(name, stored=False, indexed=indexed, fast=fast)


def _add_text_field(
    builder: tantivy.SchemaBuilder, names: str, *, tokenizer_name: str, index_option: str
) -> None:
    for name in names.split():
        builder.add_text_field(
            name,
            stored=False,
            fast=False,
            tokenizer_name=tokenizer_name,
            index_option=index_option,
        )


def create_schema(locale: Locale) -> tantivy.Schema:
    builder = tantivy.SchemaBuilder()
    _add_u64_field(
        builder,
        "doc_id browse_newest_key browse_oldest_key alpha_rank "
        "length_sort_key value_first_seen_code",
        indexed=False,
        fast=True,
    )
    _add_u64_field(
        builder,
        "pair_first_seen_codes_latest_rel pair_first_seen_codes_latest_beta "
        "pair_first_seen_codes_rel pair_first_seen_codes_all",
        indexed=True,
        fast=False,
    )
    _add_text_field(
        builder,
        "text_source scopes ref_scopes excel_scopes changelog_scopes "
        "speaker_scopes talk_role_scopes collection_scopes chapter_scopes activity_scopes",
        tokenizer_name="raw",
        index_option="basic",
    )
    if locale == "CHS":
        _add_text_field(
            builder,
            "lit_uni ruby_lit_uni",
            tokenizer_name="whitespace",
            index_option="position",
        )
    else:
        _add_text_field(
            builder,
            "lit_bi lit_bi_cs ruby_lit_bi ruby_lit_bi_cs",
            tokenizer_name="whitespace",
            index_option="position",
        )
        _add_text_field(
            builder,
            "lit_uni lit_uni_cs ruby_lit_uni ruby_lit_uni_cs",
            tokenizer_name="whitespace",
            index_option="basic",
        )
        _add_text_field(
            builder, "value_stem ruby_stem", tokenizer_name="en_stem", index_option="freq"
        )
    return builder.build()


def _populate_ruby_tokens(doc: dict[str, object], ruby_json: str, *, is_chs: bool) -> None:
    if not (rubies := decode_ruby_annotations(ruby_json)):
        return
    if is_chs:
        uni_parts: list[str] = []
        for annotation in rubies:
            if not annotation.text.strip():
                continue
            if uni := tok.tokenize_literal_unigrams(annotation.text):
                if uni_parts:
                    uni_parts.append(_RUBY_GAP_SENTINEL)
                uni_parts.append(uni)
        if uni_parts:
            doc["ruby_lit_uni"] = uni_parts
        return
    ruby_strs: dict[str, list[str]] = defaultdict(list)
    for annotation in rubies:
        if not annotation.text.strip():
            continue
        t_bi, t_uni, t_bi_cs, t_uni_cs = tok.tokenize_literal_pair(annotation.text)
        t_stem = tok.tokenize_stem_input(annotation.text)
        for key, value, needs_gap in (
            ("ruby_lit_bi", t_bi, True),
            ("ruby_lit_uni", t_uni, False),
            ("ruby_lit_bi_cs", t_bi_cs, True),
            ("ruby_lit_uni_cs", t_uni_cs, False),
            ("ruby_stem", t_stem, False),
        ):
            if value:
                bucket = ruby_strs[key]
                if needs_gap and bucket:
                    bucket.append(_RUBY_GAP_SENTINEL)
                bucket.append(value)
    if ruby_strs:
        doc.update(ruby_strs)


def _populate_text_tokens(
    doc: dict[str, object], text: str, ruby_json: str, *, is_chs: bool
) -> dict[str, object]:
    if is_chs:
        if unigrams := tok.tokenize_literal_unigrams(text):
            doc["lit_uni"] = unigrams
    else:
        bigrams, unigrams, bigrams_cs, unigrams_cs = tok.tokenize_literal_pair(text)
        if bigrams:
            doc["lit_bi"] = bigrams
        if unigrams:
            doc["lit_uni"] = unigrams
        if bigrams_cs:
            doc["lit_bi_cs"] = bigrams_cs
        if unigrams_cs:
            doc["lit_uni_cs"] = unigrams_cs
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


def _tokenize_shard_to_jsonl(
    sqlite_path: Path,
    locale: Locale,
    doc_range: tuple[int, int],
    out_path: Path,
    alpha: _AlphaSource,
    atomic: bool = False,
    shared_meta_path: Path | None = None,
    dialogue_bucket_path: Path | None = None,
) -> Path:
    is_chs = locale == "CHS"
    encode_into = msgspec.json.Encoder().encode_into
    buf = bytearray()
    append_byte = buf.append
    flush_threshold = _JSONL_FLUSH_BYTES
    write_path = out_path.with_suffix(".jsonl.tmp") if atomic else out_path
    with write_path.open("wb", buffering=0) as fh:
        write = fh.write
        for text, ruby_json, doc in index_stream.iter_doc_payloads(
            sqlite_path,
            locale,
            doc_id_range=doc_range,
            alpha_source=alpha,
            shared_meta_path=shared_meta_path,
            dialogue_bucket_path=dialogue_bucket_path,
            dialogue_preloaded=shared_meta_path is not None,
        ):
            encode_into(_populate_text_tokens(doc, text, ruby_json, is_chs=is_chs), buf, -1)
            append_byte(10)
            if len(buf) >= flush_threshold:
                write(buf)
                buf.clear()
        if buf:
            write(buf)
    if atomic:
        write_path.replace(out_path)
    return out_path


def _tokenize_mem_shard_to_jsonl(
    docs_path: Path,
    recs_path: Path,
    locale: Locale,
    out_path: Path,
    alpha: _AlphaSource,
    shared_meta_path: Path,
    dialogue_bucket_path: Path | None = None,
    atomic: bool = True,
) -> Path:
    is_chs = locale == "CHS"
    encode_into = msgspec.json.Encoder().encode_into
    buf = bytearray()
    append_byte = buf.append
    flush_threshold = _JSONL_FLUSH_BYTES
    write_path = out_path.with_suffix(".jsonl.tmp") if atomic else out_path
    with write_path.open("wb", buffering=0) as fh:
        write = fh.write
        for text, ruby_json, doc in index_stream.iter_mem_shard_payloads(
            docs_path,
            recs_path,
            locale,
            alpha_source=alpha,
            shared_meta_path=shared_meta_path,
            dialogue_bucket_path=dialogue_bucket_path,
            unlink_inputs=True,
        ):
            encode_into(_populate_text_tokens(doc, text, ruby_json, is_chs=is_chs), buf, -1)
            append_byte(10)
            if len(buf) >= flush_threshold:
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
            readlines = fh.readlines
            chunk_bytes = _JSONL_READ_CHUNK_BYTES
            while lines := readlines(chunk_bytes):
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
                for shard_path in remaining:
                    if shard_path.exists():
                        count += _feed_jsonl_file(writer, shard_path)
                    else:
                        pending.append(shard_path)
                if len(pending) == len(remaining):
                    time.sleep(_STREAM_POLL_SECONDS)
                remaining = pending
            return count
    except _StreamAbortedError:
        return 0


def _split_ranges(
    min_id: int, max_id: int, num_shards: int, *, starters: bool = False
) -> list[tuple[int, int]]:
    total = max_id - min_id + 1
    if total <= 0:
        return []
    if starters and total > 80_000 and num_shards > 5:
        cuts = (min_id, min_id + 6_000, min_id + 18_000, min_id + 38_000, min_id + 68_000)
        return [*itertools.pairwise(cuts), *_split_ranges(cuts[-1], max_id, num_shards - 4)]
    shards = max(1, min(num_shards, total))
    step = (total + shards - 1) // shards
    end = max_id + 1
    return [(cur, min(end, cur + step)) for cur in range(min_id, end, step)]


def _merge_range(
    current: tuple[int, int, int] | None, part: tuple[int, int, int] | None
) -> tuple[int, int, int] | None:
    if current is None or part is None:
        return current or part
    return (min(current[0], part[0]), max(current[1], part[1]), current[2] + part[2])


def _prepare_alpha_ranks(
    items: list[tuple[str, str, int]],
    loc_range: tuple[int, int, int] | None,
    out_file: Path,
) -> tuple[Path | None, int, dict[int, int] | None]:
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


def _build_tantivy_indexes_parallel(
    chs_dir: Path,
    en_dir: Path,
    sqlite_path: Path,
    bounds: tuple[int, int],
    *,
    heap_size: int,
    workers: int,
    en_threads: int,
    chs_threads: int,
) -> dict[Locale, int]:
    decode_alpha = msgspec.msgpack.Decoder(list[tuple[str, str, int]]).decode
    with (
        tempfile.TemporaryDirectory(
            prefix="homodgcat_tantivy_", ignore_cleanup_errors=True
        ) as tmp_str,
        spawn_executor(workers + 1) as pool,
    ):
        tmp_dir = Path(tmp_str)
        abort_marker = tmp_dir / ".abort"
        alpha_futures = [
            pool.submit(index_stream.compute_alpha_key_shard, sqlite_path, lo, hi)
            for lo, hi in _split_ranges(bounds[0], bounds[1], max(workers * 3, 24))
        ]
        shared_meta_path, dlg_rows_by_locale = index_stream.prepare_parallel_stream_data(
            sqlite_path, tmp_dir
        )
        items: dict[Locale, list[tuple[str, str, int]]] = {locale: [] for locale in LOCALES}
        ranges: dict[Locale, tuple[int, int, int] | None] = {"CHS": None, "EN": None}
        for future in alpha_futures:
            chs_bytes, en_bytes, chs_part, en_part = future.result()
            for locale, raw, part in zip(
                LOCALES, (chs_bytes, en_bytes), (chs_part, en_part), strict=True
            ):
                ranges[locale] = _merge_range(ranges[locale], part)
                if raw:
                    items[locale].extend(decode_alpha(raw))

        alphas: dict[Locale, _AlphaSource] = {}
        dlg_buckets: dict[Locale, list[Path | None]] = {"CHS": [], "EN": []}

        def _prepare_shards(
            locale: Locale, shards: int, *, starters: bool = False
        ) -> list[tuple[int, int]]:
            loc_range = ranges[locale]
            alphas[locale] = _prepare_alpha_ranks(
                items[locale], loc_range, tmp_dir / f"alpha_{locale.lower()}.bin"
            )
            items[locale].clear()
            shard_ranges = (
                _split_ranges(loc_range[0], loc_range[1], shards, starters=starters)
                if loc_range is not None
                else []
            )
            if dlg_rows_by_locale is not None:
                loc_dlg_rows = dlg_rows_by_locale[locale]
                dlg_buckets[locale] = index_stream.write_dialogue_buckets(
                    loc_dlg_rows, shard_ranges, tmp_dir, locale
                )
                loc_dlg_rows.clear()
            else:
                dlg_buckets[locale] = [None] * len(shard_ranges)
            return shard_ranges

        def _submit_shard(
            locale: Locale, shard_idx: int, doc_range: tuple[int, int], atomic: bool = False
        ) -> Future[Path]:
            out_path = tmp_dir / f"{locale.lower()}_{shard_idx}.jsonl"
            return pool.submit(
                _tokenize_shard_to_jsonl,
                sqlite_path,
                locale,
                doc_range,
                out_path,
                alphas[locale],
                atomic,
                shared_meta_path,
                dlg_buckets[locale][shard_idx],
            )

        en_ranges = _prepare_shards("EN", max(workers + 8, 16), starters=True)
        lead = min(max(1, workers // 2), len(en_ranges))
        en_futures = [_submit_shard("EN", idx, en_ranges[idx]) for idx in range(lead)]

        chs_ranges = _prepare_shards("CHS", max(workers + 4, 12), starters=True)
        chs_paths = [tmp_dir / f"chs_{idx}.jsonl" for idx in range(len(chs_ranges))]
        chs_writer_future = pool.submit(
            _write_locale_index_streaming,
            chs_dir,
            "CHS",
            chs_paths,
            abort_marker,
            heap_size,
            chs_threads,
        )

        def _abort_on_error(future: Future[Path] | None = None) -> None:
            if future is None or future.cancelled() or future.exception() is not None:
                with contextlib.suppress(OSError):
                    abort_marker.write_bytes(b"1")

        chs_futures: list[Future[Path]] = []
        try:
            for en_entry, chs_entry in itertools.zip_longest(
                enumerate(en_ranges[lead:], lead), enumerate(chs_ranges)
            ):
                if en_entry is not None:
                    en_futures.append(_submit_shard("EN", *en_entry))
                if chs_entry is not None:
                    chs_future = _submit_shard("CHS", *chs_entry, atomic=True)
                    chs_future.add_done_callback(_abort_on_error)
                    chs_futures.append(chs_future)

            en_count = 0
            with _staged_writer(en_dir, "EN", heap_size=heap_size, threads=en_threads) as (
                _,
                en_writer,
            ):
                for future in as_completed(en_futures):
                    en_count += _feed_jsonl_file(en_writer, future.result())
        except BaseException:
            _abort_on_error()
            raise

        for chs_future in chs_futures:
            chs_future.result()
        return {"CHS": chs_writer_future.result(), "EN": en_count}


def _build_alpha_ranks_from_parts(
    part_paths: Sequence[Path],
    loc_range: tuple[int, int, int] | None,
    out_file: Path,
) -> _AlphaSource:
    decode_alpha = msgspec.msgpack.Decoder(list[tuple[str, str, int]]).decode
    items: list[tuple[str, str, int]] = []
    for part_path in part_paths:
        try:
            if raw := part_path.read_bytes():
                items.extend(decode_alpha(raw))
        finally:
            part_path.unlink(missing_ok=True)
    return _prepare_alpha_ranks(items, loc_range, out_file)


class OverlappedTantivySession:
    def __init__(
        self,
        tmp_dir_obj: tempfile.TemporaryDirectory[str],
        pool: ProcessPoolExecutor,
        tok_workers: int,
        abort_marker: Path,
        shards_by_locale: dict[Locale, list[_MemShardSpec]],
        loc_ranges: dict[Locale, tuple[int, int, int] | None],
        alpha_part_futures: dict[Locale, list[Future[Path]]],
        en_writer_future: Future[int],
        chs_writer_future: Future[int],
    ) -> None:
        self._tmp_dir_obj = tmp_dir_obj
        self.tmp_dir = Path(tmp_dir_obj.name)
        self._pool = pool
        self._tok_workers = tok_workers
        self._abort_marker = abort_marker
        self._shards_by_locale = shards_by_locale
        self._loc_ranges = loc_ranges
        self._alpha_part_futures = alpha_part_futures
        self._alpha_merge_futures: dict[Locale, Future[_AlphaSource]] = {}
        self._en_writer_future = en_writer_future
        self._chs_writer_future = chs_writer_future
        self._shard_futures: list[Future[Path]] = []
        self._finished = False
        self._closed = False
        self.rec_shard_targets: dict[Locale, list[tuple[int, int, Path]]] = {
            locale: [(lo, hi, recs_path) for lo, hi, _, recs_path, _ in shards_by_locale[locale]]
            for locale in LOCALES
        }
        self.shard_ranges_by_locale: dict[Locale, list[tuple[int, int]]] = {
            locale: [(lo, hi) for lo, hi, _, _, _ in shards_by_locale[locale]] for locale in LOCALES
        }
        en_writer_future.add_done_callback(self._on_writer_done)
        chs_writer_future.add_done_callback(self._on_writer_done)

    def _on_writer_done(self, future: Future[int]) -> None:
        if future.cancelled() or future.exception() is not None:
            self.abort()

    def _on_shard_done(self, future: Future[Path]) -> None:
        if future.cancelled() or future.exception() is not None:
            self.abort()

    def abort(self) -> None:
        with contextlib.suppress(OSError):
            self._abort_marker.write_bytes(b"1")

    def start_alpha_merge(self) -> None:
        if self._alpha_merge_futures:
            return
        try:
            for locale in ("EN", "CHS"):
                part_paths = [future.result() for future in self._alpha_part_futures[locale]]
                self._alpha_part_futures[locale].clear()
                self._alpha_merge_futures[locale] = self._pool.submit(
                    _build_alpha_ranks_from_parts,
                    part_paths,
                    self._loc_ranges[locale],
                    self.tmp_dir / f"alpha_{locale.lower()}.bin",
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

        def _submit_mem_shard(locale: Locale, idx: int, spec: _MemShardSpec) -> Future[Path]:
            _, _, docs_path, recs_path, jsonl_path = spec
            bucket = (
                dlg_buckets_by_locale[locale][idx] if dlg_buckets_by_locale is not None else None
            )
            future = self._pool.submit(
                _tokenize_mem_shard_to_jsonl,
                docs_path,
                recs_path,
                locale,
                jsonl_path,
                alphas[locale],
                shared_meta_path,
                bucket,
                True,
            )
            future.add_done_callback(self._on_shard_done)
            return future

        try:
            alphas["EN"] = self._alpha_merge_futures["EN"].result()
            en_shards = self._shards_by_locale["EN"]
            lead = min(max(1, self._tok_workers // 2), len(en_shards))
            for idx in range(lead):
                self._shard_futures.append(_submit_mem_shard("EN", idx, en_shards[idx]))

            alphas["CHS"] = self._alpha_merge_futures["CHS"].result()
            chs_shards = self._shards_by_locale["CHS"]
            for en_entry, chs_entry in itertools.zip_longest(
                enumerate(en_shards[lead:], lead), enumerate(chs_shards)
            ):
                if en_entry is not None:
                    self._shard_futures.append(_submit_mem_shard("EN", *en_entry))
                if chs_entry is not None:
                    self._shard_futures.append(_submit_mem_shard("CHS", *chs_entry))
        except BaseException:
            self.abort()
            raise

    def finish(self) -> dict[Locale, int]:
        try:
            for future in self._shard_futures:
                future.result()
            en_count = self._en_writer_future.result()
            chs_count = self._chs_writer_future.result()
            self._finished = True
            return {"CHS": chs_count, "EN": en_count}
        except BaseException:
            self.abort()
            raise

    def close(self, *, cancel: bool = False) -> None:
        if self._closed:
            return
        self._closed = True
        if cancel or not self._finished:
            self.abort()
        try:
            self._pool.shutdown(wait=True, cancel_futures=cancel or not self._finished)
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


def start_overlapped_tantivy(
    bundle_dir: Path,
    distinct_texts: Sequence[bm.DistinctTextRow],
    *,
    heap_size: int = _DEFAULT_HEAP_SIZE,
    num_threads: int = 0,
    max_workers: int | None = None,
    concurrency: BuildConcurrency | None = None,
) -> OverlappedTantivySession:
    if max_workers is not None and max_workers < 1:
        raise ValueError("max_workers must be >= 1")
    bundle_dir = Path(bundle_dir)
    chs_dir = bundle_dir / TANTIVY_DIRNAME / "chs"
    en_dir = bundle_dir / TANTIVY_DIRNAME / "en"
    resolved = concurrency if concurrency is not None else resolve_build_concurrency(max_workers)
    en_threads = num_threads if num_threads > 0 else resolved.tantivy_threads
    chs_threads = num_threads if num_threads > 0 else min(en_threads, 2)
    tok_workers = max(
        2, min(_OVERLAP_MAX_TOK_WORKERS, resolved.tantivy_workers, max(2, resolved.workers - 2))
    )

    tmp_dir_obj = tempfile.TemporaryDirectory(
        prefix="homodgcat_tantivy_", ignore_cleanup_errors=True
    )
    tmp_dir = Path(tmp_dir_obj.name)
    abort_marker = tmp_dir / ".abort"
    pool = spawn_executor(tok_workers + 2)
    try:
        docs_by_locale = index_stream.split_distinct_texts_by_locale(distinct_texts)
        shards_by_locale: dict[Locale, list[_MemShardSpec]] = {"CHS": [], "EN": []}
        loc_ranges: dict[Locale, tuple[int, int, int] | None] = {"CHS": None, "EN": None}
        alpha_part_futures: dict[Locale, list[Future[Path]]] = {"CHS": [], "EN": []}
        shard_targets: tuple[tuple[Locale, int], ...] = (
            ("EN", max(tok_workers + 8, 16)),
            ("CHS", max(tok_workers + 4, 12)),
        )
        for locale, num_shards in shard_targets:
            loc_docs = docs_by_locale[locale]
            if not loc_docs:
                continue
            loc_ranges[locale] = (loc_docs[0].doc_id, loc_docs[-1].doc_id, len(loc_docs))
            slices = index_stream.split_slice_bounds(len(loc_docs), num_shards, starters=True)
            prefix = locale.lower()
            loc_shards = shards_by_locale[locale]
            loc_alphas = alpha_part_futures[locale]
            for idx, (s_lo, s_hi) in enumerate(slices):
                docs_path = tmp_dir / f"mem_docs_{prefix}_{idx}.bin"
                doc_lo, doc_hi = index_stream.write_locale_doc_shard(loc_docs[s_lo:s_hi], docs_path)
                recs_path = tmp_dir / f"mem_recs_{prefix}_{idx}.bin"
                jsonl_path = tmp_dir / f"{prefix}_{idx}.jsonl"
                part_path = tmp_dir / f"alpha_part_{prefix}_{idx}.bin"
                loc_shards.append((doc_lo, doc_hi, docs_path, recs_path, jsonl_path))
                loc_alphas.append(
                    pool.submit(
                        index_stream.write_alpha_key_part_from_mem_shard,
                        docs_path,
                        locale,
                        part_path,
                    )
                )
            loc_docs.clear()

        en_jsonl_paths = [spec[4] for spec in shards_by_locale["EN"]]
        chs_jsonl_paths = [spec[4] for spec in shards_by_locale["CHS"]]
        en_writer_future = pool.submit(
            _write_locale_index_streaming,
            en_dir,
            "EN",
            en_jsonl_paths,
            abort_marker,
            heap_size,
            en_threads,
        )
        chs_writer_future = pool.submit(
            _write_locale_index_streaming,
            chs_dir,
            "CHS",
            chs_jsonl_paths,
            abort_marker,
            heap_size,
            chs_threads,
        )
        return OverlappedTantivySession(
            tmp_dir_obj=tmp_dir_obj,
            pool=pool,
            tok_workers=tok_workers,
            abort_marker=abort_marker,
            shards_by_locale=shards_by_locale,
            loc_ranges=loc_ranges,
            alpha_part_futures=alpha_part_futures,
            en_writer_future=en_writer_future,
            chs_writer_future=chs_writer_future,
        )
    except BaseException:
        with contextlib.suppress(OSError):
            abort_marker.write_bytes(b"1")
        pool.shutdown(wait=True, cancel_futures=True)
        tmp_dir_obj.cleanup()
        raise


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
    bundle_dir, sqlite_path = Path(bundle_dir), Path(sqlite_path)
    chs_dir, en_dir = bundle_dir / TANTIVY_DIRNAME / "chs", bundle_dir / TANTIVY_DIRNAME / "en"
    resolved = resolve_build_concurrency(max_workers)
    threads = num_threads if num_threads > 0 else resolved.tantivy_threads
    chs_threads = threads if num_threads > 0 else min(threads, 2)
    if (
        resolved.tantivy_workers > 1
        and sqlite_path.stat().st_size >= _PARALLEL_SQLITE_MIN_BYTES
        and (bounds := index_stream.read_global_doc_id_bounds(sqlite_path)) is not None
    ):
        return _build_tantivy_indexes_parallel(
            chs_dir,
            en_dir,
            sqlite_path,
            bounds,
            heap_size=heap_size,
            workers=resolved.tantivy_workers,
            en_threads=threads,
            chs_threads=chs_threads,
        )
    from_dict = tantivy.Document.from_dict
    counts: dict[Locale, int] = {}
    targets: tuple[tuple[Locale, Path], ...] = (("CHS", chs_dir), ("EN", en_dir))
    for locale, target in targets:
        is_chs, count = locale == "CHS", 0
        with _staged_writer(target, locale, heap_size=heap_size, threads=threads) as (
            schema,
            writer,
        ):
            for text, ruby_json, doc in index_stream.iter_doc_payloads(sqlite_path, locale):
                writer.add_document(
                    from_dict(_populate_text_tokens(doc, text, ruby_json, is_chs=is_chs), schema)
                )
                count += 1
        counts[locale] = count
    return counts
