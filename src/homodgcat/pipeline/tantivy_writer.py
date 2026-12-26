from __future__ import annotations

import contextlib
import itertools
import shutil
import tempfile
import time
from array import array
from collections import defaultdict
from collections.abc import Generator, Mapping
from concurrent.futures import Future, as_completed
from pathlib import Path
from typing import Final

import msgspec
import tantivy

from homodgcat.bundle.archive import replace_dir
from homodgcat.bundle.models import TANTIVY_DIRNAME
from homodgcat.core import tokenize as tok
from homodgcat.core.codec import staging_path
from homodgcat.core.logging import spawn_executor
from homodgcat.core.resources import resolve_build_concurrency
from homodgcat.core.ruby import decode_ruby_annotations
from homodgcat.core.types import LOCALES, Locale
from homodgcat.pipeline import index_stream

_RUBY_GAP_SENTINEL: Final = "\x1f \x1f \x1f"
_PARALLEL_SQLITE_MIN_BYTES: Final = 1_000_000
_DEFAULT_HEAP_SIZE: Final = 512_000_000
_DENSE_ALPHA_MAX_SPAN_RATIO: Final = 4
_DENSE_ALPHA_MIN_SPAN_LIMIT: Final = 1_000_000
_JSONL_FLUSH_BYTES: Final = 262_144
_STREAM_POLL_SECONDS: Final = 0.002
type _AlphaSource = tuple[Path | None, int, Mapping[int, int] | None]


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
    with write_path.open("wb", buffering=1 << 20) as fh:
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


def _feed_jsonl_file(writer: tantivy.IndexWriter, shard_path: Path) -> int:
    add_json, count = writer.add_json, 0
    try:
        with shard_path.open("r", encoding="utf-8", buffering=1 << 20) as fh:
            for line in fh:
                add_json(line)
                count += 1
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
