from __future__ import annotations

import contextlib
import itertools
import sqlite3
from array import array
from collections import defaultdict
from collections.abc import Generator, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from operator import attrgetter
from pathlib import Path
from typing import Final, cast

import msgspec

from homodgcat.bundle import models as bm
from homodgcat.core.codec import encode_msgpack, staging_path
from homodgcat.core.diff import compute_diff_blocks, encode_diff_json
from homodgcat.core.resources import detect_memory_bytes, resolve_build_concurrency
from homodgcat.core.tokenize import normalize_for_search
from homodgcat.core.types import CHANNELS, Channel, Locale
from homodgcat.dialogue.models import (
    DialogueBuildResult,
    DialogueChangelogLineRecord,
    DialogueLineRecord,
    DialogueVoiceEntry,
    SpeakerRecord,
)
from homodgcat.pipeline.schema_sql import INDEXES_DDL, TABLES_DDL

type _SqlValue = int | str | bytes | None
type _SqlRow = tuple[_SqlValue, ...]
type _DialogueLookup = tuple[
    dict[str, int], set[tuple[str, int]], dict[str, int], set[tuple[str, int]]
]
type _DialogueInput = Mapping[Channel, DialogueBuildResult] | DialogueBuildResult | None
type _ConvHeader = tuple[
    str,
    str,
    int | None,
    str,
    int | None,
    str | None,
    int,
    int,
    str | None,
    str,
    str,
    int,
    str,
]
type _LinePayload = tuple[
    str,
    int,
    int,
    str,
    int | None,
    int | None,
    int | None,
    int | None,
    int | None,
    str | None,
    str | None,
    int,
    str,
]

_MAX_MULTI_INSERT_ROWS: Final = 2_000
_SQLITE_MAX_VARS: Final = 30_000
_SQLITE_STAGING_CACHE_KB: Final = -1_048_576
_SQLITE_INDEX_CACHE_KB: Final = -8_192
_SQLITE_VACUUM_MEM_CACHE_KB: Final = -524_288
_SQLITE_VACUUM_MEM_THRESHOLD_BYTES: Final = 16 * 1024 * 1024 * 1024
_SQLITE_MMAP_BYTES: Final = 1_073_741_824
_JSON_ENCODER: Final = msgspec.json.Encoder()
_EMPTY_LOOKUP: Final[_DialogueLookup] = ({}, set(), {}, set())
_EMPTY_REC_SHARD: Final = encode_msgpack((b"", []))


@dataclass(slots=True)
class PreparedTextWriteData:
    excel_file_tuples: list[_SqlRow]
    ref_tuples: list[tuple[str, int, int, int, int, int, int, int]]
    content_tuples: list[_SqlRow]
    diff_tuples: list[_SqlRow]
    ordered_records: list[bm.TextRecordRow]
    ordered_spans: list[tuple[str, str, int]]
    span_nested_ids: dict[str, dict[str, int]]
    ref_kinds: bytearray | None


@dataclass(slots=True)
class PreparedDialogueWriteData:
    by_channel: dict[Channel, DialogueBuildResult]
    speaker_rows: list[_SqlRow]
    speaker_maps: dict[Channel, dict[int, int]]
    unified_convs: list[tuple[int, _ConvHeader, int]]
    conv_in_beta: bytearray
    unified_lines: list[tuple[int, int, _LinePayload, int]]
    line_in_beta: bytearray
    remapped_changelog_lines: dict[Channel, list[DialogueChangelogLineRecord]]
    ordered_role_types: list[tuple[str, int]]
    role_type_ids: dict[str, int]


def _normalize_dialogue_input(dialogue: _DialogueInput) -> dict[Channel, DialogueBuildResult]:
    if dialogue is None:
        return {}
    if isinstance(dialogue, DialogueBuildResult):
        return {"REL": dialogue}
    return {ch: dialogue[ch] for ch in CHANNELS if ch in dialogue}


def _norm_pair(chs: str, en: str) -> tuple[str, str, str, str]:
    return (
        chs,
        en,
        normalize_for_search(chs) if chs else "",
        normalize_for_search(en) if en else "",
    )


def _variant_cols(
    override_variants: Sequence[bm.SpeakerVariantCount],
    title_variants: Sequence[bm.SpeakerVariantCount],
) -> tuple[str, str]:
    return (
        bm.encode_speaker_variants(override_variants),
        bm.encode_speaker_variants(title_variants),
    )


def _remap_variants(
    variants: Sequence[bm.SpeakerVariantCount],
    speaker_map: Mapping[int, int],
) -> tuple[bm.SpeakerVariantCount, ...]:
    if not variants:
        return ()
    remapped = [
        bm.SpeakerVariantCount(
            speaker_id=speaker_map[item.speaker_id],
            line_count=item.line_count,
        )
        for item in variants
    ]
    remapped.sort(key=lambda item: (-item.line_count, item.speaker_id))
    return tuple(remapped)


def _as_sql_rows(structs: Iterable[msgspec.Struct]) -> Iterator[_SqlRow]:
    return cast("Iterator[_SqlRow]", map(msgspec.structs.astuple, structs))


def _set_pragmas(conn: sqlite3.Connection, *pragmas: str) -> None:
    for pragma in pragmas:
        conn.execute(f"PRAGMA {pragma}")


@contextlib.contextmanager
def _transaction(conn: sqlite3.Connection) -> Generator[None]:
    conn.execute("BEGIN")
    try:
        yield
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def _bulk_batch_rows(cols: int) -> int:
    return max(1, min(_MAX_MULTI_INSERT_ROWS, _SQLITE_MAX_VARS // cols))


def _insert_flat_chunks(
    conn: sqlite3.Connection,
    table: str,
    cols: int,
    chunks: Iterator[list[_SqlValue]],
    *,
    batch_rows: int | None = None,
) -> None:
    rows_per_batch = _bulk_batch_rows(cols) if batch_rows is None else batch_rows
    placeholder = f"({','.join('?' * cols)})"
    prefix = f"INSERT INTO {table} VALUES "
    full_len = rows_per_batch * cols
    remainder: list[_SqlValue] = []

    def _full() -> Iterator[list[_SqlValue]]:
        for chunk in chunks:
            if len(chunk) == full_len:
                yield chunk
            else:
                remainder.extend(chunk)

    conn.executemany(prefix + ",".join([placeholder] * rows_per_batch), _full())
    if remainder:
        conn.execute(prefix + ",".join([placeholder] * (len(remainder) // cols)), remainder)


def _insert_rows(
    conn: sqlite3.Connection, table: str, rows: Iterable[_SqlRow], *, bulk: bool = False
) -> None:
    row_iter = iter(rows)
    if (first := next(row_iter, None)) is None:
        return
    cols = len(first)
    all_rows = itertools.chain((first,), row_iter)
    if not bulk:
        conn.executemany(f"INSERT INTO {table} VALUES ({','.join('?' * cols)})", all_rows)
        return
    batch_rows = _bulk_batch_rows(cols)
    batches = itertools.batched(all_rows, batch_rows, strict=False)
    _insert_flat_chunks(
        conn,
        table,
        cols,
        (list(itertools.chain.from_iterable(batch)) for batch in batches),
        batch_rows=batch_rows,
    )


def open_sqlite_staging(target_path: Path) -> tuple[sqlite3.Connection, Path]:
    target_path = Path(target_path)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = staging_path(target_path)
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(str(tmp_path), isolation_level=None)
        _set_pragmas(
            conn,
            "page_size = 8192",
            "synchronous = OFF",
            "journal_mode = OFF",
            "temp_store = MEMORY",
            f"cache_size = {_SQLITE_STAGING_CACHE_KB}",
            "locking_mode = EXCLUSIVE",
            "foreign_keys = OFF",
        )
        for ddl in TABLES_DDL:
            conn.execute(ddl)
        return conn, tmp_path
    except BaseException:
        if conn is not None:
            conn.close()
        tmp_path.unlink(missing_ok=True)
        raise


def _prepare_excel_data(
    excel_files: Iterable[bm.ExcelFileRow],
    excel_refs: Iterable[bm.ExcelRefRow],
    excel_file_contents: Iterable[bm.ExcelFileContentRow],
    excel_diffs: Iterable[bm.ExcelDiffRow],
    dialogue_text_keys_by_channel: Mapping[Channel, set[str]],
    *,
    collect_excel_keys: bool = False,
) -> tuple[
    list[_SqlRow],
    list[tuple[str, int, int, int, int, int, int, int]],
    list[_SqlRow],
    list[_SqlRow],
    set[str],
    set[str],
]:
    excel_file_list = list(excel_files)
    raw_refs = list(excel_refs)
    file_id_map = {excel_file.filename: excel_file.file_id for excel_file in excel_file_list}
    rel_dlg_keys = dialogue_text_keys_by_channel.get("REL", set())
    beta_dlg_keys = dialogue_text_keys_by_channel.get("BETA", set())
    pruned_rel = bool(rel_dlg_keys) and any(
        ref.in_rel and ref.text_key in rel_dlg_keys for ref in raw_refs
    )
    pruned_beta = bool(beta_dlg_keys) and any(
        ref.in_beta and ref.text_key in beta_dlg_keys for ref in raw_refs
    )
    pruned_any = pruned_rel or pruned_beta

    rel_counts: dict[int, int] = {}
    beta_counts: dict[int, int] = {}
    excel_rel_keys: set[str] = set()
    excel_beta_keys: set[str] = set()
    add_rel_key = excel_rel_keys.add
    add_beta_key = excel_beta_keys.add
    file_id_get = file_id_map.__getitem__
    rel_dlg_has = rel_dlg_keys.__contains__
    beta_dlg_has = beta_dlg_keys.__contains__
    ref_tuples: list[tuple[str, int, int, int, int, int, int, int]] = []
    append_ref = ref_tuples.append
    for ref in raw_refs:
        text_key = ref.text_key
        file_id = file_id_get(ref.filename)
        in_rel = ref.in_rel and (not pruned_rel or not rel_dlg_has(text_key))
        in_beta = ref.in_beta and (not pruned_beta or not beta_dlg_has(text_key))
        if pruned_any and not in_rel and not in_beta:
            continue
        if in_rel:
            rel_counts[file_id] = rel_counts.get(file_id, 0) + 1
            if collect_excel_keys:
                add_rel_key(text_key)
        if in_beta:
            beta_counts[file_id] = beta_counts.get(file_id, 0) + 1
            if collect_excel_keys:
                add_beta_key(text_key)
        first_line_rel, match_count_rel = (
            (ref.first_line_rel, ref.match_count_rel) if (in_rel or not pruned_rel) else (0, 0)
        )
        first_line_beta, match_count_beta = (
            (ref.first_line_beta, ref.match_count_beta) if (in_beta or not pruned_beta) else (0, 0)
        )
        append_ref(
            (
                text_key,
                file_id,
                int(in_rel),
                int(in_beta),
                first_line_rel,
                match_count_rel,
                first_line_beta,
                match_count_beta,
            )
        )
    ref_tuples.sort()

    rel_ids = set(rel_counts)
    beta_ids = set(beta_counts)
    pruned_rel_names = (
        {
            excel_file.filename
            for excel_file in excel_file_list
            if excel_file.in_rel and excel_file.file_id not in rel_ids
        }
        if pruned_rel
        else set()
    )
    pruned_beta_names = (
        {
            excel_file.filename
            for excel_file in excel_file_list
            if excel_file.in_beta and excel_file.file_id not in beta_ids
        }
        if pruned_beta
        else set()
    )
    excel_file_tuples: list[_SqlRow] = []
    for excel_file in excel_file_list:
        in_rel = (excel_file.file_id in rel_ids) if pruned_any else excel_file.in_rel
        in_beta = (excel_file.file_id in beta_ids) if pruned_any else excel_file.in_beta
        if pruned_any and not in_rel and not in_beta:
            continue
        line_count_rel = (
            (excel_file.line_count_rel if in_rel else 0)
            if pruned_any
            else excel_file.line_count_rel
        )
        line_count_beta = (
            (excel_file.line_count_beta if in_beta else 0)
            if pruned_any
            else excel_file.line_count_beta
        )
        hash_count_rel = (
            rel_counts.get(excel_file.file_id, 0) if pruned_any else excel_file.hash_count_rel
        )
        hash_count_beta = (
            beta_counts.get(excel_file.file_id, 0) if pruned_any else excel_file.hash_count_beta
        )
        record_count_rel = (
            (excel_file.record_count_rel if in_rel else 0)
            if pruned_any
            else excel_file.record_count_rel
        )
        record_count_beta = (
            (excel_file.record_count_beta if in_beta else 0)
            if pruned_any
            else excel_file.record_count_beta
        )
        byte_size_rel = (
            (excel_file.byte_size_rel if in_rel else 0) if pruned_any else excel_file.byte_size_rel
        )
        byte_size_beta = (
            (excel_file.byte_size_beta if in_beta else 0)
            if pruned_any
            else excel_file.byte_size_beta
        )
        excel_file_tuples.append(
            (
                excel_file.file_id,
                excel_file.filename,
                excel_file.filename.casefold(),
                excel_file.first_seen_code,
                int(in_rel),
                int(in_beta),
                line_count_rel,
                line_count_beta,
                hash_count_rel,
                hash_count_beta,
                record_count_rel,
                record_count_beta,
                byte_size_rel,
                byte_size_beta,
            )
        )
    content_tuples: list[_SqlRow] = [
        (
            file_id,
            str(content.channel),
            content.content_zstd,
            content.line_hashes_zstd,
        )
        for content in excel_file_contents
        if (file_id := file_id_map.get(content.filename)) is not None
        and (not pruned_any or file_id in (rel_ids if content.channel == "REL" else beta_ids))
    ]
    locale_to_code = bm.LOCALE_TO_CODE
    diff_tuples: list[_SqlRow] = [
        (
            diff.channel,
            locale_to_code[diff.locale],
            diff.filename,
            diff.change_kind,
            diff.added_records,
            diff.removed_records,
            diff.modified_records,
            diff.diff_zstd,
        )
        for diff in excel_diffs
        if not (
            (diff.channel == "REL" and diff.filename in pruned_rel_names)
            or (diff.channel == "BETA" and diff.filename in pruned_beta_names)
        )
    ]
    return (
        excel_file_tuples,
        ref_tuples,
        content_tuples,
        diff_tuples,
        excel_rel_keys,
        excel_beta_keys,
    )


def _build_channel_dialogue_lookup(
    dialogue_result: DialogueBuildResult | None, *, need_pairs: bool
) -> tuple[set[str], _DialogueLookup]:
    keys: set[str] = set()
    chs_primary: dict[str, int] = {}
    en_primary: dict[str, int] = {}
    chs_extra: set[tuple[str, int]] = set()
    en_extra: set[tuple[str, int]] = set()
    if dialogue_result is not None:
        add_key = keys.add
        chs_setdefault = chs_primary.setdefault
        en_setdefault = en_primary.setdefault
        for line in dialogue_result.dialogue_lines:
            text_key = line.text_key
            add_key(text_key)
            if need_pairs:
                if (doc_id_chs := line.doc_id_chs) is not None and chs_setdefault(
                    text_key, doc_id_chs
                ) != doc_id_chs:
                    chs_extra.add((text_key, doc_id_chs))
                if (doc_id_en := line.doc_id_en) is not None and en_setdefault(
                    text_key, doc_id_en
                ) != doc_id_en:
                    en_extra.add((text_key, doc_id_en))
    return keys, (chs_primary, chs_extra, en_primary, en_extra)


def _insert_distinct_texts(
    conn: sqlite3.Connection,
    distinct_texts: Iterable[bm.DistinctTextRow],
) -> None:
    locale_map = bm.LOCALE_TO_CODE
    source_map = bm.TEXT_SOURCE_TO_CODE
    batch_rows = _bulk_batch_rows(9)
    limit = batch_rows * 9

    def _chunks() -> Iterator[list[_SqlValue]]:
        buf: list[_SqlValue] = []
        extend = buf.extend
        for row in distinct_texts:
            try:
                locale_code = locale_map[row.locale]
                source_code = source_map[row.text_source]
            except KeyError:
                raise sqlite3.IntegrityError(
                    f"CHECK constraint failed for distinct_texts: "
                    f"locale={row.locale!r}, source={row.text_source!r}"
                ) from None
            extend(
                (
                    row.doc_id,
                    locale_code,
                    source_code,
                    row.text,
                    row.ruby_json,
                    row.value_first_seen_code,
                    row.in_latest_rel,
                    row.in_latest_beta,
                    row.has_rel,
                )
            )
            if len(buf) == limit:
                yield buf
                buf = []
                extend = buf.extend
        if buf:
            yield buf

    _insert_flat_chunks(conn, "distinct_texts", 9, _chunks(), batch_rows=batch_rows)


def _build_dialogue_lookups_from_prepared(
    prepared_dialogue: PreparedDialogueWriteData, *, need_pairs: bool
) -> tuple[dict[Channel, set[str]], dict[Channel, _DialogueLookup]]:
    rel_keys: set[str] = set()
    beta_keys: set[str] = set()
    rel_chs_p: dict[str, int] = {}
    rel_en_p: dict[str, int] = {}
    rel_chs_e: set[tuple[str, int]] = set()
    rel_en_e: set[tuple[str, int]] = set()
    beta_chs_p: dict[str, int] = {}
    beta_en_p: dict[str, int] = {}
    beta_chs_e: set[tuple[str, int]] = set()
    beta_en_e: set[tuple[str, int]] = set()

    rel_add = rel_keys.add
    beta_add = beta_keys.add
    rc_sd = rel_chs_p.setdefault
    re_sd = rel_en_p.setdefault
    bc_sd = beta_chs_p.setdefault
    be_sd = beta_en_p.setdefault

    for (_, _, payload, in_rel), in_beta in zip(
        prepared_dialogue.unified_lines, prepared_dialogue.line_in_beta, strict=True
    ):
        text_key = payload[3]
        d_chs = payload[4]
        d_en = payload[5]
        if in_rel:
            rel_add(text_key)
            if need_pairs:
                if d_chs is not None and rc_sd(text_key, d_chs) != d_chs:
                    rel_chs_e.add((text_key, d_chs))
                if d_en is not None and re_sd(text_key, d_en) != d_en:
                    rel_en_e.add((text_key, d_en))
        if in_beta:
            beta_add(text_key)
            if need_pairs:
                if d_chs is not None and bc_sd(text_key, d_chs) != d_chs:
                    beta_chs_e.add((text_key, d_chs))
                if d_en is not None and be_sd(text_key, d_en) != d_en:
                    beta_en_e.add((text_key, d_en))
    return (
        {"REL": rel_keys, "BETA": beta_keys},
        {
            "REL": (rel_chs_p, rel_chs_e, rel_en_p, rel_en_e),
            "BETA": (beta_chs_p, beta_chs_e, beta_en_p, beta_en_e),
        },
    )


def _flush_rec_shard(path: Path, u64_buf: array[int], ex_buf: list[tuple[int, str]]) -> None:
    if u64_buf:
        path.write_bytes(encode_msgpack((u64_buf.tobytes(), ex_buf)))
        del u64_buf[:]
        ex_buf.clear()
    else:
        path.write_bytes(_EMPTY_REC_SHARD)


def _prepare_records_and_ref_kinds(
    records: Iterable[bm.TextRecordRow],
    populate: bool,
    dialogue_lookups: Mapping[Channel, _DialogueLookup],
    excel_keys: tuple[set[str], set[str]],
    rec_shard_targets: Mapping[Locale, Sequence[tuple[int, int, Path]]] | None = None,
) -> tuple[
    list[bm.TextRecordRow],
    list[tuple[str, str, int]],
    dict[str, dict[str, int]],
    bytearray | None,
]:
    ordered_records = sorted(records, key=attrgetter("doc_id"))
    span_nested_counts: dict[str, dict[str, int]] = {}
    nested_get = span_nested_counts.get
    locale_map = bm.LOCALE_TO_CODE
    source_map = bm.TEXT_SOURCE_TO_CODE
    loc_chs = bm.LOCALE_CHS
    src_textmap = bm.TEXT_SOURCE_TEXTMAP
    ref_other = bm.REF_KIND_OTHER
    ref_none = bm.REF_KIND_NONE
    ref_excel = bm.REF_KIND_EXCEL
    ref_dialogue = bm.REF_KIND_DIALOGUE

    ref_kinds = bytearray(len(ordered_records)) if populate else None
    dump_shards = rec_shard_targets is not None
    chs_targets = list(rec_shard_targets.get("CHS", ())) if rec_shard_targets is not None else []
    en_targets = list(rec_shard_targets.get("EN", ())) if rec_shard_targets is not None else []
    n_chs = len(chs_targets)
    n_en = len(en_targets)
    chs_idx = 0
    en_idx = 0
    chs_lo, chs_hi = (chs_targets[0][0], chs_targets[0][1]) if n_chs else (0, 0)
    en_lo, en_hi = (en_targets[0][0], en_targets[0][1]) if n_en else (0, 0)
    chs_u64: array[int] = array("Q")
    en_u64: array[int] = array("Q")
    chs_u64_append = chs_u64.append
    en_u64_append = en_u64.append
    chs_ex: list[tuple[int, str]] = []
    en_ex: list[tuple[int, str]] = []
    chs_ex_append = chs_ex.append
    en_ex_append = en_ex.append

    if populate:
        assert ref_kinds is not None
        rel_chs_p, rel_chs_e, rel_en_p, rel_en_e = dialogue_lookups.get("REL", _EMPTY_LOOKUP)
        beta_chs_p, beta_chs_e, beta_en_p, beta_en_e = dialogue_lookups.get("BETA", _EMPTY_LOOKUP)
        rc_get = rel_chs_p.get
        re_get = rel_en_p.get
        bc_get = beta_chs_p.get
        be_get = beta_en_p.get
        has_rc_e = bool(rel_chs_e)
        has_re_e = bool(rel_en_e)
        has_bc_e = bool(beta_chs_e)
        has_be_e = bool(beta_en_e)
        in_rel_excel = excel_keys[0].__contains__
        in_beta_excel = excel_keys[1].__contains__

        for idx, record in enumerate(ordered_records):
            sr = record.spans_rel
            sa = record.spans_all
            if (inner := nested_get(sr)) is None:
                span_nested_counts[sr] = {sa: 1}
            else:
                inner[sa] = inner.get(sa, 0) + 1
            loc_str = record.locale
            if loc_str == "CHS":
                locale_code = 0
            elif loc_str == "EN":
                locale_code = 1
            else:
                raise sqlite3.IntegrityError(
                    f"CHECK constraint failed for text_records: "
                    f"locale={record.locale!r}, source={record.text_source!r}"
                )
            src_str = record.text_source
            if src_str == "TextMap":
                source_code = 0
            else:
                try:
                    source_code = source_map[src_str]
                except KeyError:
                    raise sqlite3.IntegrityError(
                        f"CHECK constraint failed for text_records: "
                        f"locale={record.locale!r}, source={record.text_source!r}"
                    ) from None
            doc_id = record.doc_id
            in_rel = record.in_latest_rel
            in_beta = record.in_latest_beta
            ref_kind_rel = ref_other
            ref_kind_beta = ref_other
            excel_key: str | None = None
            if source_code == src_textmap and (in_rel or in_beta):
                text_key = record.text_key
                if locale_code == loc_chs:
                    if in_rel:
                        if rc_get(text_key) == doc_id or (
                            has_rc_e and (text_key, doc_id) in rel_chs_e
                        ):
                            ref_kind_rel = ref_dialogue
                        elif in_rel_excel(text_key):
                            ref_kind_rel = ref_excel
                            excel_key = text_key
                        else:
                            ref_kind_rel = ref_none
                    if in_beta:
                        if bc_get(text_key) == doc_id or (
                            has_bc_e and (text_key, doc_id) in beta_chs_e
                        ):
                            ref_kind_beta = ref_dialogue
                        elif in_beta_excel(text_key):
                            ref_kind_beta = ref_excel
                            excel_key = text_key
                        else:
                            ref_kind_beta = ref_none
                else:
                    if in_rel:
                        if re_get(text_key) == doc_id or (
                            has_re_e and (text_key, doc_id) in rel_en_e
                        ):
                            ref_kind_rel = ref_dialogue
                        elif in_rel_excel(text_key):
                            ref_kind_rel = ref_excel
                            excel_key = text_key
                        else:
                            ref_kind_rel = ref_none
                    if in_beta:
                        if be_get(text_key) == doc_id or (
                            has_be_e and (text_key, doc_id) in beta_en_e
                        ):
                            ref_kind_beta = ref_dialogue
                        elif in_beta_excel(text_key):
                            ref_kind_beta = ref_excel
                            excel_key = text_key
                        else:
                            ref_kind_beta = ref_none
            rk_byte = ref_kind_rel | (ref_kind_beta << 3)
            ref_kinds[idx] = rk_byte
            if dump_shards:
                if locale_code == loc_chs:
                    while chs_idx < n_chs and doc_id >= chs_hi:
                        _flush_rec_shard(chs_targets[chs_idx][2], chs_u64, chs_ex)
                        chs_idx += 1
                        if chs_idx < n_chs:
                            chs_lo, chs_hi = chs_targets[chs_idx][0], chs_targets[chs_idx][1]
                    if chs_idx < n_chs and doc_id >= chs_lo:
                        if excel_key is not None:
                            chs_ex_append((len(chs_u64) >> 1, excel_key))
                        chs_u64_append(doc_id)
                        chs_u64_append(
                            (record.pair_first_seen_code << 9)
                            | (1 if in_rel else 0)
                            | (2 if in_beta else 0)
                            | (4 if record.has_rel else 0)
                            | (rk_byte << 3)
                        )
                else:
                    while en_idx < n_en and doc_id >= en_hi:
                        _flush_rec_shard(en_targets[en_idx][2], en_u64, en_ex)
                        en_idx += 1
                        if en_idx < n_en:
                            en_lo, en_hi = en_targets[en_idx][0], en_targets[en_idx][1]
                    if en_idx < n_en and doc_id >= en_lo:
                        if excel_key is not None:
                            en_ex_append((len(en_u64) >> 1, excel_key))
                        en_u64_append(doc_id)
                        en_u64_append(
                            (record.pair_first_seen_code << 9)
                            | (1 if in_rel else 0)
                            | (2 if in_beta else 0)
                            | (4 if record.has_rel else 0)
                            | (rk_byte << 3)
                        )
    else:
        for record in ordered_records:
            sr = record.spans_rel
            sa = record.spans_all
            if (inner := nested_get(sr)) is None:
                span_nested_counts[sr] = {sa: 1}
            else:
                inner[sa] = inner.get(sa, 0) + 1
            try:
                locale_code = locale_map[record.locale]
                _ = source_map[record.text_source]
            except KeyError:
                raise sqlite3.IntegrityError(
                    f"CHECK constraint failed for text_records: "
                    f"locale={record.locale!r}, source={record.text_source!r}"
                ) from None
            if dump_shards:
                doc_id = record.doc_id
                in_rel = record.in_latest_rel
                in_beta = record.in_latest_beta
                packed_rec = (
                    (record.pair_first_seen_code << 9)
                    | (1 if in_rel else 0)
                    | (2 if in_beta else 0)
                    | (4 if record.has_rel else 0)
                    | (ref_other << 3)
                    | (ref_other << 6)
                )
                if locale_code == loc_chs:
                    while chs_idx < n_chs and doc_id >= chs_hi:
                        _flush_rec_shard(chs_targets[chs_idx][2], chs_u64, chs_ex)
                        chs_idx += 1
                        if chs_idx < n_chs:
                            chs_lo, chs_hi = chs_targets[chs_idx][0], chs_targets[chs_idx][1]
                    if chs_idx < n_chs and doc_id >= chs_lo:
                        chs_u64_append(doc_id)
                        chs_u64_append(packed_rec)
                else:
                    while en_idx < n_en and doc_id >= en_hi:
                        _flush_rec_shard(en_targets[en_idx][2], en_u64, en_ex)
                        en_idx += 1
                        if en_idx < n_en:
                            en_lo, en_hi = en_targets[en_idx][0], en_targets[en_idx][1]
                    if en_idx < n_en and doc_id >= en_lo:
                        en_u64_append(doc_id)
                        en_u64_append(packed_rec)

    if dump_shards:
        while chs_idx < n_chs:
            _flush_rec_shard(chs_targets[chs_idx][2], chs_u64, chs_ex)
            chs_idx += 1
        while en_idx < n_en:
            _flush_rec_shard(en_targets[en_idx][2], en_u64, en_ex)
            en_idx += 1

    ordered_spans = sorted(
        (
            (spans_rel, spans_all, count)
            for spans_rel, inner in span_nested_counts.items()
            for spans_all, count in inner.items()
        ),
        key=lambda item: (-item[2], item[0], item[1]),
    )
    span_nested_ids: dict[str, dict[str, int]] = {}
    for idx, (spans_rel, spans_all, _) in enumerate(ordered_spans, start=1):
        if (id_inner := span_nested_ids.get(spans_rel)) is None:
            span_nested_ids[spans_rel] = {spans_all: idx}
        else:
            id_inner[spans_all] = idx
    return ordered_records, ordered_spans, span_nested_ids, ref_kinds


def prepare_text_write_data(
    *,
    text_records: Iterable[bm.TextRecordRow],
    excel_files: Iterable[bm.ExcelFileRow],
    excel_refs: Iterable[bm.ExcelRefRow],
    excel_file_contents: Iterable[bm.ExcelFileContentRow] = (),
    excel_diffs: Iterable[bm.ExcelDiffRow] = (),
    dialogue_result: _DialogueInput = None,
    populate_ref_kinds: bool | None = None,
    prepared_dialogue: PreparedDialogueWriteData | None = None,
    rec_shard_targets: Mapping[Locale, Sequence[tuple[int, int, Path]]] | None = None,
) -> PreparedTextWriteData:
    if prepared_dialogue is not None:
        should_populate = True if populate_ref_kinds is None else populate_ref_kinds
        dialogue_keys_by_channel, dialogue_lookups = _build_dialogue_lookups_from_prepared(
            prepared_dialogue, need_pairs=should_populate
        )
    else:
        by_channel = _normalize_dialogue_input(dialogue_result)
        should_populate = bool(by_channel) if populate_ref_kinds is None else populate_ref_kinds
        dialogue_keys_by_channel = {}
        dialogue_lookups = {}
        for channel in CHANNELS:
            keys, lookup = _build_channel_dialogue_lookup(
                by_channel.get(channel), need_pairs=should_populate
            )
            dialogue_keys_by_channel[channel] = keys
            dialogue_lookups[channel] = lookup
    (
        excel_file_tuples,
        ref_tuples,
        content_tuples,
        diff_tuples,
        excel_rel_keys,
        excel_beta_keys,
    ) = _prepare_excel_data(
        excel_files,
        excel_refs,
        excel_file_contents,
        excel_diffs,
        dialogue_keys_by_channel,
        collect_excel_keys=should_populate,
    )
    for keys in dialogue_keys_by_channel.values():
        keys.clear()
    ordered_records, ordered_spans, span_nested_ids, ref_kinds = _prepare_records_and_ref_kinds(
        text_records,
        should_populate,
        dialogue_lookups,
        (excel_rel_keys, excel_beta_keys),
        rec_shard_targets=rec_shard_targets,
    )
    for lookup in dialogue_lookups.values():
        for bucket in lookup:
            bucket.clear()
    excel_rel_keys.clear()
    excel_beta_keys.clear()
    return PreparedTextWriteData(
        excel_file_tuples=excel_file_tuples,
        ref_tuples=ref_tuples,
        content_tuples=content_tuples,
        diff_tuples=diff_tuples,
        ordered_records=ordered_records,
        ordered_spans=ordered_spans,
        span_nested_ids=span_nested_ids,
        ref_kinds=ref_kinds,
    )


def _insert_prepared_text_records(
    conn: sqlite3.Connection,
    prepared: PreparedTextWriteData,
) -> None:
    ordered_records = prepared.ordered_records
    ordered_spans = prepared.ordered_spans
    span_nested_ids = prepared.span_nested_ids
    ref_kinds = prepared.ref_kinds
    _insert_rows(
        conn,
        "version_spans",
        (
            (idx, spans_rel, spans_all)
            for idx, (spans_rel, spans_all, _) in enumerate(ordered_spans, start=1)
        ),
        bulk=True,
    )

    loc_get = bm.LOCALE_TO_CODE.__getitem__
    src_get = bm.TEXT_SOURCE_TO_CODE.__getitem__
    span_get = span_nested_ids.__getitem__
    ref_other = bm.REF_KIND_OTHER
    batch_rows = _bulk_batch_rows(11)
    limit = batch_rows * 11

    if ref_kinds is None:

        def _chunks_unpopulated() -> Iterator[list[_SqlValue]]:
            buf: list[_SqlValue] = []
            extend = buf.extend
            for record in ordered_records:
                extend(
                    (
                        record.doc_id,
                        loc_get(record.locale),
                        src_get(record.text_source),
                        record.text_key,
                        record.pair_first_seen_code,
                        span_get(record.spans_rel)[record.spans_all],
                        record.in_latest_rel,
                        record.in_latest_beta,
                        record.has_rel,
                        ref_other,
                        ref_other,
                    )
                )
                if len(buf) == limit:
                    yield buf
                    buf = []
                    extend = buf.extend
            if buf:
                yield buf

        _insert_flat_chunks(conn, "text_records", 11, _chunks_unpopulated(), batch_rows=batch_rows)
        return

    def _chunks_populated() -> Iterator[list[_SqlValue]]:
        buf: list[_SqlValue] = []
        extend = buf.extend
        for record, rk_byte in zip(ordered_records, ref_kinds, strict=True):
            extend(
                (
                    record.doc_id,
                    loc_get(record.locale),
                    src_get(record.text_source),
                    record.text_key,
                    record.pair_first_seen_code,
                    span_get(record.spans_rel)[record.spans_all],
                    record.in_latest_rel,
                    record.in_latest_beta,
                    record.has_rel,
                    rk_byte & 7,
                    rk_byte >> 3,
                )
            )
            if len(buf) == limit:
                yield buf
                buf = []
                extend = buf.extend
        if buf:
            yield buf

    _insert_flat_chunks(conn, "text_records", 11, _chunks_populated(), batch_rows=batch_rows)


def _backfill_changelog_diffs(conn: sqlite3.Connection) -> None:
    diff_rows = conn.execute(
        """SELECT c.channel, c.locale, c.text_source, c.text_key,
                  c.old_doc_id, c.new_doc_id, od.text, nd.text
           FROM changelog_entries c
           JOIN distinct_texts od ON od.doc_id = c.old_doc_id
           JOIN distinct_texts nd ON nd.doc_id = c.new_doc_id
           WHERE c.change_kind = 'modified' AND c.diff_json = ''"""
    ).fetchall()
    diff_cache: dict[tuple[int, int, int], str] = {}
    updates: list[tuple[str, str, int, int, str]] = []
    for channel, locale, text_source, text_key, old_id, new_id, old_text, new_text in diff_rows:
        locale_code, source_code = int(locale), int(text_source)
        locale_str = bm.CODE_TO_LOCALE[locale_code]
        cache_key = (locale_code, int(old_id), int(new_id))
        if (encoded := diff_cache.get(cache_key)) is None:
            encoded = diff_cache[cache_key] = encode_diff_json(
                compute_diff_blocks(str(old_text), str(new_text), locale=locale_str)
            )
        updates.append((encoded, str(channel), locale_code, source_code, str(text_key)))
    if updates:
        conn.executemany(
            """UPDATE changelog_entries SET diff_json = ?
               WHERE channel = ? AND locale = ? AND text_source = ? AND text_key = ?""",
            updates,
        )


def write_text_tables(
    conn: sqlite3.Connection,
    *,
    versions: Iterable[bm.VersionRow],
    distinct_texts: Iterable[bm.DistinctTextRow],
    text_records: Iterable[bm.TextRecordRow],
    readable_titles: Iterable[bm.ReadableTitleRow],
    excel_files: Iterable[bm.ExcelFileRow],
    excel_refs: Iterable[bm.ExcelRefRow],
    changelog_entries: Iterable[bm.ChangelogEntryRow],
    excel_file_contents: Iterable[bm.ExcelFileContentRow] = (),
    excel_diffs: Iterable[bm.ExcelDiffRow] = (),
    dialogue_result: _DialogueInput = None,
    populate_ref_kinds: bool | None = None,
    prepared: PreparedTextWriteData | None = None,
) -> None:
    prep = (
        prepared
        if prepared is not None
        else prepare_text_write_data(
            text_records=text_records,
            excel_files=excel_files,
            excel_refs=excel_refs,
            excel_file_contents=excel_file_contents,
            excel_diffs=excel_diffs,
            dialogue_result=dialogue_result,
            populate_ref_kinds=populate_ref_kinds,
        )
    )

    with _transaction(conn):
        _insert_rows(conn, "versions", _as_sql_rows(versions))
        conn.execute("PRAGMA ignore_check_constraints = ON")
        try:
            _insert_distinct_texts(conn, distinct_texts)
            _insert_prepared_text_records(conn, prep)
        finally:
            conn.execute("PRAGMA ignore_check_constraints = OFF")
        prep.ordered_records.clear()
        prep.ordered_spans.clear()
        prep.span_nested_ids.clear()
        if prep.ref_kinds is not None:
            prep.ref_kinds.clear()
        for table, rows, bulk in (
            ("excel_files", prep.excel_file_tuples, False),
            ("text_excel_refs", prep.ref_tuples, True),
            ("excel_file_contents", prep.content_tuples, False),
            ("excel_changelogs", prep.diff_tuples, False),
        ):
            _insert_rows(conn, table, rows, bulk=bulk)
            rows.clear()
        locale_to_code, source_to_code = bm.LOCALE_TO_CODE, bm.TEXT_SOURCE_TO_CODE
        _insert_rows(
            conn,
            "readable_titles",
            (
                (
                    row.text_key,
                    locale_to_code[row.locale],
                    row.title_rel,
                    row.title_beta,
                    row.in_rel,
                    row.in_beta,
                )
                for row in sorted(
                    readable_titles, key=lambda item: (item.text_key, locale_to_code[item.locale])
                )
            ),
        )
        ordered_changelog = sorted(
            changelog_entries,
            key=lambda item: (
                item.channel,
                locale_to_code[item.locale],
                source_to_code[item.text_source],
                item.text_key,
            ),
        )
        _insert_rows(
            conn,
            "changelog_entries",
            (
                (
                    entry.channel,
                    locale_to_code[entry.locale],
                    source_to_code[entry.text_source],
                    entry.text_key,
                    entry.change_kind,
                    entry.old_doc_id,
                    entry.new_doc_id,
                    entry.diff_json,
                )
                for entry in ordered_changelog
            ),
            bulk=True,
        )
        if any(
            entry.change_kind == "modified" and not entry.diff_json and entry.old_doc_id is not None
            for entry in ordered_changelog
        ):
            _backfill_changelog_diffs(conn)


def _speaker_is_active(speaker: SpeakerRecord | None) -> int:
    if speaker is None:
        return 0
    return int(
        speaker.line_count > 0 or speaker.override_line_count > 0 or speaker.title_line_count > 0
    )


def _merge_speakers(
    by_channel: Mapping[Channel, DialogueBuildResult],
) -> tuple[list[_SqlRow], dict[Channel, dict[int, int]]]:
    encode = _JSON_ENCODER.encode
    ordered_keys: list[tuple[str, str]] = []
    seen_keys: set[tuple[str, str]] = set()
    per_key: dict[tuple[str, str], dict[Channel, SpeakerRecord]] = {}
    for channel in CHANNELS:
        if (result := by_channel.get(channel)) is None:
            continue
        sorted_speakers = sorted(
            result.speakers,
            key=lambda item: (item.speaker_id, item.name_chs, item.name_en),
        )
        for speaker in sorted_speakers:
            key = (speaker.name_chs, speaker.name_en)
            if key not in seen_keys:
                seen_keys.add(key)
                ordered_keys.append(key)
            per_key.setdefault(key, {})[channel] = speaker

    speaker_rows: list[_SqlRow] = []
    speaker_maps: dict[Channel, dict[int, int]] = {ch: {} for ch in by_channel}
    for unified_id, key in enumerate(ordered_keys, start=1):
        entry = per_key[key]
        rel_spk = entry.get("REL")
        beta_spk = entry.get("BETA")
        if rel_spk is not None:
            speaker_maps["REL"][rel_spk.speaker_id] = unified_id
        if beta_spk is not None:
            speaker_maps["BETA"][beta_spk.speaker_id] = unified_id
        speaker_rows.append(
            (
                unified_id,
                *_norm_pair(key[0], key[1]),
                _speaker_is_active(rel_spk),
                _speaker_is_active(beta_spk),
                encode(rel_spk.talk_role_types).decode() if rel_spk is not None else "[]",
                encode(beta_spk.talk_role_types).decode() if beta_spk is not None else "[]",
                encode(rel_spk.talk_role_ids).decode() if rel_spk is not None else "[]",
                encode(beta_spk.talk_role_ids).decode() if beta_spk is not None else "[]",
                rel_spk.line_count if rel_spk is not None else 0,
                beta_spk.line_count if beta_spk is not None else 0,
                rel_spk.override_line_count if rel_spk is not None else 0,
                beta_spk.override_line_count if beta_spk is not None else 0,
                rel_spk.title_line_count if rel_spk is not None else 0,
                beta_spk.title_line_count if beta_spk is not None else 0,
            )
        )
    return speaker_rows, speaker_maps


def _line_payload(
    line: DialogueLineRecord,
    speaker_map: Mapping[int, int],
) -> _LinePayload:
    next_json = line.next_dialog_ids_json
    if len(next_json) > 2 and "," not in next_json and next_json == f"[{line.dialog_node_id + 1}]":
        next_json = "+"
    return (
        line.collection_id,
        line.seq_idx,
        line.dialog_node_id,
        line.text_key,
        line.doc_id_chs,
        line.doc_id_en,
        speaker_map[line.speaker_id] if line.speaker_id is not None else None,
        speaker_map[line.override_speaker_id] if line.override_speaker_id is not None else None,
        speaker_map[line.title_speaker_id] if line.title_speaker_id is not None else None,
        line.talk_role_type,
        line.talk_role_id,
        int(line.is_choice),
        next_json,
    )


def _sorted_unique_voice_entries(
    entries: Sequence[DialogueVoiceEntry],
) -> list[DialogueVoiceEntry]:
    if len(entries) <= 1:
        return list(entries)
    ordered = True
    prev_ns = entries[0].source_ns
    prev_id = entries[0].dialog_node_id
    for entry in entries[1:]:
        ns = entry.source_ns
        nid = entry.dialog_node_id
        if ns < prev_ns or (ns == prev_ns and nid <= prev_id):
            ordered = False
            break
        prev_ns, prev_id = ns, nid
    if ordered:
        return list(entries)
    dedup: dict[tuple[int, int], DialogueVoiceEntry] = {
        (entry.source_ns, entry.dialog_node_id): entry for entry in entries
    }
    return [dedup[key] for key in sorted(dedup)]


def _insert_voice_ref_rows(
    conn: sqlite3.Connection,
    rel_entries: Sequence[DialogueVoiceEntry],
    beta_entries: Sequence[DialogueVoiceEntry] | None,
) -> None:
    if not rel_entries and not beta_entries:
        return
    rel_list = _sorted_unique_voice_entries(rel_entries)
    batch_rows = _bulk_batch_rows(7)
    limit = batch_rows * 7

    if beta_entries is None:

        def _rel_only_chunks() -> Iterator[list[_SqlValue]]:
            buf: list[_SqlValue] = []
            extend = buf.extend
            for entry in rel_list:
                ns = entry.source_ns
                nid = entry.dialog_node_id
                for take_idx, ref in enumerate(entry.refs):
                    extend((ns, nid, take_idx, ref.source_file, ref.gender, 1, 0))
                    if len(buf) == limit:
                        yield buf
                        buf = []
                        extend = buf.extend
            if buf:
                yield buf

        _insert_flat_chunks(
            conn, "dialogue_voice_refs", 7, _rel_only_chunks(), batch_rows=batch_rows
        )
        return

    beta_list = _sorted_unique_voice_entries(beta_entries)

    def _merged_chunks() -> Iterator[list[_SqlValue]]:
        buf: list[_SqlValue] = []
        extend = buf.extend
        i = 0
        j = 0
        n_rel = len(rel_list)
        n_beta = len(beta_list)
        while i < n_rel or j < n_beta:
            if j == n_beta:
                take_rel = True
                take_beta = False
            elif i == n_rel:
                take_rel = False
                take_beta = True
            else:
                re_entry = rel_list[i]
                be_entry = beta_list[j]
                r_key = (re_entry.source_ns, re_entry.dialog_node_id)
                b_key = (be_entry.source_ns, be_entry.dialog_node_id)
                if r_key < b_key:
                    take_rel = True
                    take_beta = False
                elif b_key < r_key:
                    take_rel = False
                    take_beta = True
                else:
                    take_rel = True
                    take_beta = True

            if take_rel and not take_beta:
                entry = rel_list[i]
                i += 1
                ns = entry.source_ns
                nid = entry.dialog_node_id
                for take_idx, ref in enumerate(entry.refs):
                    extend((ns, nid, take_idx, ref.source_file, ref.gender, 1, 1))
                    if len(buf) == limit:
                        yield buf
                        buf = []
                        extend = buf.extend
            elif take_beta and not take_rel:
                entry = beta_list[j]
                j += 1
                ns = entry.source_ns
                nid = entry.dialog_node_id
                for take_idx, ref in enumerate(entry.refs):
                    extend((ns, nid, take_idx, ref.source_file, ref.gender, 0, 1))
                    if len(buf) == limit:
                        yield buf
                        buf = []
                        extend = buf.extend
            else:
                rel_entry = rel_list[i]
                beta_entry = beta_list[j]
                i += 1
                j += 1
                ns = rel_entry.source_ns
                nid = rel_entry.dialog_node_id
                rel_refs = rel_entry.refs
                beta_refs = beta_entry.refs
                if rel_refs == beta_refs:
                    for take_idx, ref in enumerate(rel_refs):
                        extend((ns, nid, take_idx, ref.source_file, ref.gender, 1, 1))
                        if len(buf) == limit:
                            yield buf
                            buf = []
                            extend = buf.extend
                else:
                    rel_set = set(rel_refs)
                    beta_set = set(beta_refs)
                    ordered_refs = dict.fromkeys((*beta_refs, *rel_refs))
                    for take_idx, ref in enumerate(ordered_refs):
                        extend(
                            (
                                ns,
                                nid,
                                take_idx,
                                ref.source_file,
                                ref.gender,
                                int(ref in rel_set),
                                int(ref in beta_set),
                            )
                        )
                        if len(buf) == limit:
                            yield buf
                            buf = []
                            extend = buf.extend
        if buf:
            yield buf

    _insert_flat_chunks(conn, "dialogue_voice_refs", 7, _merged_chunks(), batch_rows=batch_rows)


def _dedup_conversations_and_lines(
    by_channel: Mapping[Channel, DialogueBuildResult],
    speaker_maps: Mapping[Channel, Mapping[int, int]],
) -> tuple[
    list[tuple[int, _ConvHeader, int]],
    bytearray,
    list[tuple[int, int, _LinePayload, int]],
    bytearray,
    dict[Channel, list[DialogueChangelogLineRecord]],
]:
    unified_convs: list[tuple[int, _ConvHeader, int]] = []
    conv_in_beta = bytearray()
    unified_lines: list[tuple[int, int, _LinePayload, int]] = []
    line_in_beta = bytearray()
    rel_conv_index: dict[str, tuple[int, _ConvHeader, int, int]] = {}
    remapped_changelog_lines: dict[Channel, list[DialogueChangelogLineRecord]] = {}

    if (rel_result := by_channel.get("REL")) is not None:
        rel_speaker_map = speaker_maps["REL"]
        rel_cl_by_line = {entry.line_id: entry for entry in rel_result.changelog_lines}
        has_rel_cl = bool(rel_cl_by_line)
        rel_cl_remapped: list[DialogueChangelogLineRecord] = []
        rel_lines_by_conv: dict[int, list[DialogueLineRecord]] = defaultdict(list)
        for line in rel_result.dialogue_lines:
            rel_lines_by_conv[line.conversation_id].append(line)
        append_conv = unified_convs.append
        append_conv_beta = conv_in_beta.append
        append_line = unified_lines.append
        append_line_beta = line_in_beta.append
        for conv in rel_result.conversations:
            conv_idx = len(unified_convs)
            conv_id = conv_idx + 1
            header: _ConvHeader = (
                conv.conv_key,
                conv.collection_id,
                conv.subquest_id,
                conv.source_kind,
                conv.talk_id,
                conv.talk_type,
                conv.seq_idx,
                conv.line_count,
                conv.origin_kind,
                conv.origin_label_chs,
                conv.origin_label_en,
                int(conv.has_dialog_chains),
                conv.conds_json,
            )
            append_conv((conv_id, header, 1))
            append_conv_beta(0)
            line_start = len(unified_lines)
            for line in rel_lines_by_conv.get(conv.conversation_id, ()):
                line_id = len(unified_lines) + 1
                append_line((line_id, conv_id, _line_payload(line, rel_speaker_map), 1))
                append_line_beta(0)
                if has_rel_cl and (cl_entry := rel_cl_by_line.get(line.line_id)) is not None:
                    rel_cl_remapped.append(msgspec.structs.replace(cl_entry, line_id=line_id))
            line_end = len(unified_lines)
            rel_conv_index[conv.conv_key] = (conv_idx, header, line_start, line_end)
        rel_cl_remapped.sort(key=attrgetter("line_id"))
        remapped_changelog_lines["REL"] = rel_cl_remapped

    if (beta_result := by_channel.get("BETA")) is not None:
        beta_speaker_map = speaker_maps["BETA"]
        beta_spk_get = beta_speaker_map.__getitem__
        beta_cl_by_line = {entry.line_id: entry for entry in beta_result.changelog_lines}
        has_beta_cl = bool(beta_cl_by_line)
        beta_cl_remapped: list[DialogueChangelogLineRecord] = []
        beta_lines_by_conv: dict[int, list[DialogueLineRecord]] = defaultdict(list)
        for line in beta_result.dialogue_lines:
            beta_lines_by_conv[line.conversation_id].append(line)
        append_conv = unified_convs.append
        append_conv_beta = conv_in_beta.append
        append_line = unified_lines.append
        append_line_beta = line_in_beta.append
        rel_index_get = rel_conv_index.get
        for conv in beta_result.conversations:
            header = (
                conv.conv_key,
                conv.collection_id,
                conv.subquest_id,
                conv.source_kind,
                conv.talk_id,
                conv.talk_type,
                conv.seq_idx,
                conv.line_count,
                conv.origin_kind,
                conv.origin_label_chs,
                conv.origin_label_en,
                int(conv.has_dialog_chains),
                conv.conds_json,
            )
            local_lines = beta_lines_by_conv.get(conv.conversation_id, ())
            rel_match = rel_index_get(conv.conv_key)
            matched = False
            if (
                rel_match is not None
                and rel_match[1] == header
                and (rel_match[3] - rel_match[2]) == len(local_lines)
            ):
                rel_conv_idx, _, line_start, line_end = rel_match
                matched = True
                for idx, line in enumerate(local_lines):
                    existing = unified_lines[line_start + idx][2]
                    if (
                        existing[0] != line.collection_id
                        or existing[1] != line.seq_idx
                        or existing[2] != line.dialog_node_id
                        or existing[3] != line.text_key
                        or existing[4] != line.doc_id_chs
                        or existing[5] != line.doc_id_en
                        or existing[6]
                        != (beta_spk_get(line.speaker_id) if line.speaker_id is not None else None)
                        or existing[7]
                        != (
                            beta_spk_get(line.override_speaker_id)
                            if line.override_speaker_id is not None
                            else None
                        )
                        or existing[8]
                        != (
                            beta_spk_get(line.title_speaker_id)
                            if line.title_speaker_id is not None
                            else None
                        )
                        or existing[9] != line.talk_role_type
                        or existing[10] != line.talk_role_id
                        or existing[11] != int(line.is_choice)
                    ):
                        matched = False
                        break
                    next_json = line.next_dialog_ids_json
                    if (
                        len(next_json) > 2
                        and "," not in next_json
                        and next_json == f"[{line.dialog_node_id + 1}]"
                    ):
                        next_json = "+"
                    if existing[12] != next_json:
                        matched = False
                        break
                if matched:
                    conv_in_beta[rel_conv_idx] = 1
                    if line_end > line_start:
                        line_in_beta[line_start:line_end] = b"\x01" * (line_end - line_start)
                    if has_beta_cl:
                        for idx, line in enumerate(local_lines):
                            if (cl_entry := beta_cl_by_line.get(line.line_id)) is not None:
                                beta_cl_remapped.append(
                                    msgspec.structs.replace(
                                        cl_entry, line_id=unified_lines[line_start + idx][0]
                                    )
                                )
            if not matched:
                conv_id = len(unified_convs) + 1
                append_conv((conv_id, header, 0))
                append_conv_beta(1)
                for line in local_lines:
                    line_id = len(unified_lines) + 1
                    append_line((line_id, conv_id, _line_payload(line, beta_speaker_map), 0))
                    append_line_beta(1)
                    if has_beta_cl and (cl_entry := beta_cl_by_line.get(line.line_id)) is not None:
                        beta_cl_remapped.append(msgspec.structs.replace(cl_entry, line_id=line_id))
        beta_cl_remapped.sort(key=attrgetter("line_id"))
        remapped_changelog_lines["BETA"] = beta_cl_remapped

    return unified_convs, conv_in_beta, unified_lines, line_in_beta, remapped_changelog_lines


def _insert_conversations(
    conn: sqlite3.Connection,
    unified_convs: Sequence[tuple[int, _ConvHeader, int]],
    conv_in_beta: bytearray,
) -> None:
    if not unified_convs:
        return
    batch_rows = _bulk_batch_rows(16)
    limit = batch_rows * 16

    def _chunks() -> Iterator[list[_SqlValue]]:
        buf: list[_SqlValue] = []
        extend = buf.extend
        for (conv_id, header, in_rel), in_beta in zip(unified_convs, conv_in_beta, strict=True):
            extend((conv_id, *header[:8], in_rel, in_beta, *header[8:]))
            if len(buf) == limit:
                yield buf
                buf = []
                extend = buf.extend
        if buf:
            yield buf

    _insert_flat_chunks(conn, "conversations", 16, _chunks(), batch_rows=batch_rows)


def _insert_dialogue_lines(
    conn: sqlite3.Connection,
    unified_lines: Sequence[tuple[int, int, _LinePayload, int]],
    line_in_beta: bytearray,
    role_type_ids: Mapping[str, int],
) -> None:
    if not unified_lines:
        return
    batch_rows = _bulk_batch_rows(17)
    limit = batch_rows * 17
    role_get = role_type_ids.__getitem__

    def _chunks() -> Iterator[list[_SqlValue]]:
        buf: list[_SqlValue] = []
        extend = buf.extend
        for (line_id, conv_id, payload, in_rel), in_beta in zip(
            unified_lines, line_in_beta, strict=True
        ):
            role_type = payload[9]
            extend(
                (
                    line_id,
                    conv_id,
                    payload[0],
                    payload[1],
                    payload[2],
                    payload[3],
                    payload[4],
                    payload[5],
                    payload[6],
                    payload[7],
                    payload[8],
                    role_get(role_type) if role_type is not None else None,
                    payload[10],
                    payload[11],
                    payload[12],
                    in_rel,
                    in_beta,
                )
            )
            if len(buf) == limit:
                yield buf
                buf = []
                extend = buf.extend
        if buf:
            yield buf

    _insert_flat_chunks(conn, "dialogue_lines", 17, _chunks(), batch_rows=batch_rows)


def prepare_dialogue_write_data(
    dialogue: _DialogueInput,
) -> PreparedDialogueWriteData | None:
    by_channel = _normalize_dialogue_input(dialogue)
    if not by_channel:
        return None
    speaker_rows, speaker_maps = _merge_speakers(by_channel)
    unified_convs, conv_in_beta, unified_lines, line_in_beta, remapped_changelog_lines = (
        _dedup_conversations_and_lines(by_channel, speaker_maps)
    )
    role_type_counts: dict[str, int] = {}
    for _, _, payload, _ in unified_lines:
        if (role_type := payload[9]) is not None:
            role_type_counts[role_type] = role_type_counts.get(role_type, 0) + 1
    ordered_role_types = sorted(role_type_counts.items(), key=lambda item: (-item[1], item[0]))
    role_type_ids = {name: idx for idx, (name, _) in enumerate(ordered_role_types)}
    return PreparedDialogueWriteData(
        by_channel=by_channel,
        speaker_rows=speaker_rows,
        speaker_maps=speaker_maps,
        unified_convs=unified_convs,
        conv_in_beta=conv_in_beta,
        unified_lines=unified_lines,
        line_in_beta=line_in_beta,
        remapped_changelog_lines=remapped_changelog_lines,
        ordered_role_types=ordered_role_types,
        role_type_ids=role_type_ids,
    )


def write_dialogue_tables(
    conn: sqlite3.Connection,
    dialogue: Mapping[Channel, DialogueBuildResult] | DialogueBuildResult,
    *,
    prepared: PreparedDialogueWriteData | None = None,
) -> None:
    prep = prepared if prepared is not None else prepare_dialogue_write_data(dialogue)
    if prep is None:
        return
    by_channel = prep.by_channel
    speaker_rows = prep.speaker_rows
    speaker_maps = prep.speaker_maps
    unified_convs = prep.unified_convs
    conv_in_beta = prep.conv_in_beta
    unified_lines = prep.unified_lines
    line_in_beta = prep.line_in_beta
    remapped_changelog_lines = prep.remapped_changelog_lines
    ordered_role_types = prep.ordered_role_types
    role_type_ids = prep.role_type_ids

    ordered_channels: tuple[Channel, ...] = tuple(ch for ch in ("BETA", "REL") if ch in by_channel)

    rel_voice_entries = by_channel["REL"].voice_entries if "REL" in by_channel else ()
    beta_voice_entries = by_channel["BETA"].voice_entries if "BETA" in by_channel else None

    redacted_talk_rows: list[_SqlRow] = []
    redacted_line_rows: list[_SqlRow] = []
    next_redacted_talk_id = 1
    for channel in ordered_channels:
        res = by_channel[channel]
        if not res.redacted_talks:
            continue
        talk_id_map: dict[int, int] = {}
        for talk in sorted(res.redacted_talks, key=attrgetter("collection_id", "seq_idx")):
            global_id = next_redacted_talk_id
            next_redacted_talk_id += 1
            talk_id_map[talk.redacted_talk_id] = global_id
            redacted_talk_rows.append(
                (
                    global_id,
                    channel,
                    talk.collection_id,
                    talk.seq_idx,
                    talk.subquest_id,
                    talk.source_kind,
                    talk.talk_id,
                    talk.line_count,
                    talk.voiced_line_count,
                    int(talk.has_unredacted_speakers),
                    talk.metadata_speakers_chs_json,
                    talk.metadata_speakers_en_json,
                )
            )
        for line in sorted(
            res.redacted_lines,
            key=lambda item: (talk_id_map[item.redacted_talk_id], item.seq_idx),
        ):
            next_json = line.next_dialog_ids_json
            if (
                len(next_json) > 2
                and "," not in next_json
                and next_json == f"[{line.dialog_node_id + 1}]"
            ):
                next_json = "+"
            redacted_line_rows.append(
                (
                    talk_id_map[line.redacted_talk_id],
                    line.seq_idx,
                    line.source_ns,
                    line.dialog_node_id,
                    line.text_key,
                    next_json,
                    line.speaker_chs,
                    line.speaker_en,
                )
            )

    with _transaction(conn):
        _insert_rows(conn, "speakers", speaker_rows)
        _insert_rows(
            conn,
            "activities",
            (
                (
                    channel,
                    activity.activity_id,
                    *_norm_pair(activity.name_chs, activity.name_en),
                    int(activity.is_new),
                )
                for channel in ordered_channels
                for activity in sorted(
                    by_channel[channel].activities, key=attrgetter("activity_id")
                )
            ),
        )
        _insert_rows(
            conn,
            "chapters",
            (
                (
                    channel,
                    chapter.chapter_id,
                    chapter.quest_family,
                    chapter.chapter_style,
                    chapter.group_id,
                    *_norm_pair(chapter.image_title_chs, chapter.image_title_en),
                    *_norm_pair(chapter.num_chs, chapter.num_en),
                    *_norm_pair(chapter.title_chs, chapter.title_en),
                    chapter.quest_count,
                    chapter.conversation_count,
                    chapter.line_count,
                    chapter.redacted_line_count,
                    int(chapter.is_new),
                )
                for channel in ordered_channels
                for chapter in sorted(by_channel[channel].chapters, key=attrgetter("chapter_id"))
            ),
        )
        _insert_rows(
            conn,
            "dialogue_collections",
            (
                (
                    channel,
                    coll.collection_id,
                    coll.kind,
                    coll.quest_family,
                    coll.sort_order,
                    coll.source_id,
                    *_norm_pair(coll.title_chs, coll.title_en),
                    coll.desc_chs,
                    coll.desc_en,
                    coll.line_count,
                    coll.conversation_count,
                    coll.redacted_line_count,
                    coll.voiced_line_count,
                )
                for channel in ordered_channels
                for coll in sorted(by_channel[channel].collections, key=attrgetter("collection_id"))
            ),
        )
        _insert_rows(
            conn,
            "activity_links",
            (
                (channel, link.activity_id, link.target_kind, link.target_id)
                for channel in ordered_channels
                for link in sorted(
                    by_channel[channel].activity_links,
                    key=attrgetter("activity_id", "target_kind", "target_id"),
                )
            ),
        )
        _insert_rows(
            conn,
            "quests",
            (
                (
                    channel,
                    quest.quest_id,
                    quest.collection_id,
                    quest.chapter_id,
                    quest.chapter_seq_idx,
                    quest.series,
                    quest.quest_tag,
                    quest.activity_id,
                )
                for channel in ordered_channels
                for quest in sorted(by_channel[channel].quests, key=attrgetter("quest_id"))
            ),
        )
        _insert_rows(
            conn,
            "subquests",
            (
                (
                    channel,
                    sq.subquest_id,
                    sq.quest_id,
                    sq.sub_order,
                    sq.desc_chs,
                    sq.desc_en,
                    sq.step_desc_chs,
                    sq.step_desc_en,
                )
                for channel in ordered_channels
                for sq in sorted(by_channel[channel].subquests, key=attrgetter("subquest_id"))
            ),
            bulk=True,
        )
        _insert_rows(
            conn,
            "quest_subtitles",
            (
                (
                    channel,
                    qs.quest_id,
                    qs.subquest_id,
                    qs.cutscene_id,
                    qs.subtitle_key,
                    qs.seq_idx,
                    qs.doc_id_chs,
                    qs.doc_id_en,
                    qs.after_conv_seq_idx,
                )
                for channel in ordered_channels
                for qs in sorted(
                    by_channel[channel].quest_subtitles,
                    key=attrgetter("quest_id", "cutscene_id", "subtitle_key"),
                )
            ),
        )
        _insert_rows(
            conn,
            "dialogue_changelog_collections",
            (
                (
                    channel,
                    entry.collection_id,
                    int(entry.is_new_collection),
                    entry.new_line_count_chs,
                    entry.new_line_count_en,
                    entry.modified_line_count_chs,
                    entry.modified_line_count_en,
                    entry.redacted_line_count,
                )
                for channel in ordered_channels
                for entry in sorted(
                    by_channel[channel].changelog_collections, key=attrgetter("collection_id")
                )
            ),
        )
        _insert_conversations(conn, unified_convs, conv_in_beta)
        _insert_rows(
            conn,
            "talk_role_types",
            ((idx, name) for idx, (name, _) in enumerate(ordered_role_types)),
        )
        _insert_dialogue_lines(conn, unified_lines, line_in_beta, role_type_ids)
        _insert_rows(
            conn,
            "dialogue_changelog_lines",
            (
                (
                    channel,
                    entry.line_id,
                    entry.change_kind_chs,
                    entry.change_kind_en,
                    entry.old_doc_id_chs,
                    entry.old_doc_id_en,
                )
                for channel in ordered_channels
                for entry in remapped_changelog_lines.get(channel, ())
            ),
            bulk=True,
        )
        _insert_rows(
            conn,
            "collection_speaker_counts",
            (
                (
                    channel,
                    collection_id,
                    remapped_speaker_id,
                    line_count,
                    voiced_line_count,
                    is_metadata_fallback,
                    override_json,
                    title_json,
                )
                for channel in ordered_channels
                for (
                    collection_id,
                    remapped_speaker_id,
                    line_count,
                    voiced_line_count,
                    is_metadata_fallback,
                    override_json,
                    title_json,
                ) in sorted(
                    (
                        (
                            item.collection_id,
                            speaker_maps[channel][item.speaker_id],
                            item.line_count,
                            item.voiced_line_count,
                            int(item.is_metadata_fallback),
                            *_variant_cols(
                                _remap_variants(item.override_variants, speaker_maps[channel]),
                                _remap_variants(item.title_variants, speaker_maps[channel]),
                            ),
                        )
                        for item in by_channel[channel].collection_speaker_counts
                    ),
                    key=lambda row: (row[0], row[1]),
                )
            ),
            bulk=True,
        )
        _insert_rows(
            conn,
            "dialogue_changelog_speakers",
            (
                (
                    channel,
                    collection_id,
                    remapped_speaker_id,
                    new_chs,
                    new_en,
                    new_voiced_chs,
                    new_voiced_en,
                    modified_chs,
                    modified_en,
                    is_metadata_fallback,
                    override_json,
                    title_json,
                )
                for channel in ordered_channels
                for (
                    collection_id,
                    remapped_speaker_id,
                    new_chs,
                    new_en,
                    new_voiced_chs,
                    new_voiced_en,
                    modified_chs,
                    modified_en,
                    is_metadata_fallback,
                    override_json,
                    title_json,
                ) in sorted(
                    (
                        (
                            item.collection_id,
                            speaker_maps[channel][item.speaker_id],
                            item.new_line_count_chs,
                            item.new_line_count_en,
                            item.new_voiced_line_count_chs,
                            item.new_voiced_line_count_en,
                            item.modified_line_count_chs,
                            item.modified_line_count_en,
                            int(item.is_metadata_fallback),
                            *_variant_cols(
                                _remap_variants(item.override_variants, speaker_maps[channel]),
                                _remap_variants(item.title_variants, speaker_maps[channel]),
                            ),
                        )
                        for item in by_channel[channel].changelog_speakers
                    ),
                    key=lambda row: (row[0], row[1]),
                )
            ),
        )
        _insert_voice_ref_rows(conn, rel_voice_entries, beta_voice_entries)
        _insert_rows(
            conn,
            "redacted_collection_voice_cues",
            (
                (
                    channel,
                    cue.collection_id,
                    cue.seq_idx,
                    cue.voice_dir,
                    cue.voice_token,
                    cue.voiced_line_count,
                    cue.sample_file,
                )
                for channel in ordered_channels
                for cue in sorted(
                    by_channel[channel].redacted_voice_cues,
                    key=attrgetter("collection_id", "seq_idx"),
                )
            ),
        )
        if redacted_talk_rows:
            _insert_rows(conn, "redacted_talks", redacted_talk_rows)
            _insert_rows(conn, "redacted_lines", redacted_line_rows, bulk=True)


_PRUNE_SQL: tuple[str, ...] = (
    "DELETE FROM text_excel_refs WHERE in_rel = 0 AND in_beta = 0",
    "DROP TABLE IF EXISTS temp._prune_file_stats",
    """CREATE TEMP TABLE _prune_file_stats (
    file_id INTEGER PRIMARY KEY, in_rel INTEGER NOT NULL,
    in_beta INTEGER NOT NULL, hash_count_rel INTEGER NOT NULL,
    hash_count_beta INTEGER NOT NULL)""",
    """INSERT INTO temp._prune_file_stats (
    file_id, in_rel, in_beta, hash_count_rel, hash_count_beta)
    SELECT file_id, MAX(in_rel), MAX(in_beta), SUM(in_rel), SUM(in_beta)
    FROM text_excel_refs GROUP BY file_id""",
    """DELETE FROM excel_changelogs
    WHERE (channel = 'REL' AND filename IN (
        SELECT ef.filename FROM excel_files ef LEFT JOIN temp._prune_file_stats s
        ON s.file_id = ef.file_id
        WHERE ef.in_rel = 1 AND (s.file_id IS NULL OR s.in_rel = 0)))
    OR (channel = 'BETA' AND filename IN (
        SELECT ef.filename FROM excel_files ef LEFT JOIN temp._prune_file_stats s
        ON s.file_id = ef.file_id
        WHERE ef.in_beta = 1 AND (s.file_id IS NULL OR s.in_beta = 0)))""",
    """DELETE FROM excel_file_contents WHERE NOT EXISTS (
    SELECT 1 FROM temp._prune_file_stats s WHERE s.file_id = excel_file_contents.file_id AND (
    (excel_file_contents.channel = 'REL' AND s.in_rel = 1)
    OR (excel_file_contents.channel = 'BETA' AND s.in_beta = 1)))""",
    """DELETE FROM excel_files WHERE NOT EXISTS (
    SELECT 1 FROM temp._prune_file_stats s WHERE s.file_id = excel_files.file_id)""",
    """UPDATE excel_files SET in_rel = s.in_rel, in_beta = s.in_beta,
    line_count_rel = CASE WHEN s.in_rel = 1 THEN excel_files.line_count_rel ELSE 0 END,
    line_count_beta = CASE WHEN s.in_beta = 1 THEN excel_files.line_count_beta ELSE 0 END,
    hash_count_rel = s.hash_count_rel,
    hash_count_beta = s.hash_count_beta,
    record_count_rel = CASE WHEN s.in_rel = 1 THEN excel_files.record_count_rel ELSE 0 END,
    record_count_beta = CASE WHEN s.in_beta = 1 THEN excel_files.record_count_beta ELSE 0 END,
    byte_size_rel = CASE WHEN s.in_rel = 1 THEN excel_files.byte_size_rel ELSE 0 END,
    byte_size_beta = CASE WHEN s.in_beta = 1 THEN excel_files.byte_size_beta ELSE 0 END
    FROM temp._prune_file_stats AS s
    WHERE excel_files.file_id = s.file_id AND (excel_files.in_rel != s.in_rel
    OR excel_files.in_beta != s.in_beta OR excel_files.hash_count_rel != s.hash_count_rel
    OR excel_files.hash_count_beta != s.hash_count_beta
    OR (s.in_rel = 0 AND (excel_files.line_count_rel != 0
    OR excel_files.record_count_rel != 0 OR excel_files.byte_size_rel != 0))
    OR (s.in_beta = 0 AND (excel_files.line_count_beta != 0
    OR excel_files.record_count_beta != 0 OR excel_files.byte_size_beta != 0)))""",
    "DROP TABLE temp._prune_file_stats",
)


def _ref_kind_case_sql(channel: Channel) -> str:
    latest_col = "in_latest_beta" if channel == "BETA" else "in_latest_rel"
    flag_col = "in_beta" if channel == "BETA" else "in_rel"
    return (
        f"CASE WHEN text_source = {bm.TEXT_SOURCE_TEXTMAP} AND {latest_col} = 1 THEN CASE\n"
        f"  WHEN EXISTS (SELECT 1 FROM dialogue_lines dl "
        f"WHERE dl.text_key = text_records.text_key AND dl.{flag_col} = 1 AND (\n"
        f"    (text_records.locale = {bm.LOCALE_CHS} AND dl.doc_id_chs = text_records.doc_id)\n"
        f"    OR (text_records.locale = {bm.LOCALE_EN} AND dl.doc_id_en = text_records.doc_id)))\n"
        f"    THEN {bm.REF_KIND_DIALOGUE}\n"
        f"  WHEN EXISTS (SELECT 1 FROM text_excel_refs er\n"
        f"    WHERE er.text_key = text_records.text_key AND er.{flag_col} = 1) "
        f"THEN {bm.REF_KIND_EXCEL}\n"
        f"  ELSE {bm.REF_KIND_NONE} END ELSE {bm.REF_KIND_OTHER} END"
    )


_BACKFILL_REF_KINDS_SQL = (
    "UPDATE text_records SET\n"
    f"ref_kind_rel = {_ref_kind_case_sql('REL')},\n"
    f"ref_kind_beta = {_ref_kind_case_sql('BETA')}\n"
    f"WHERE text_source = {bm.TEXT_SOURCE_TEXTMAP} AND (in_latest_rel = 1 OR in_latest_beta = 1)"
)


def prune_dialogue_excel_overlap(conn: sqlite3.Connection) -> tuple[int, int]:
    if conn.execute("SELECT 1 FROM dialogue_lines LIMIT 1").fetchone() is not None:
        with _transaction(conn):
            updated = 0
            for flag_col, first_col, match_col in (
                ("in_rel", "first_line_rel", "match_count_rel"),
                ("in_beta", "first_line_beta", "match_count_beta"),
            ):
                cursor = conn.execute(
                    f"UPDATE text_excel_refs SET {flag_col} = 0, {first_col} = 0, {match_col} = 0 "
                    f"WHERE {flag_col} = 1 AND text_key IN ("
                    f"SELECT DISTINCT text_key FROM dialogue_lines WHERE {flag_col} = 1)"
                )
                updated += cursor.rowcount
            if updated:
                for sql in _PRUNE_SQL:
                    conn.execute(sql)
    excel_file_row = conn.execute("SELECT COUNT(*) FROM excel_files").fetchone()
    excel_ref_row = conn.execute("SELECT COUNT(*) FROM text_excel_refs").fetchone()
    return (
        int(excel_file_row[0]) if excel_file_row else 0,
        int(excel_ref_row[0]) if excel_ref_row else 0,
    )


def finalize_sqlite(
    conn: sqlite3.Connection,
    tmp_path: Path,
    target_path: Path,
    *,
    prune_overlap: bool = True,
    ref_kinds_populated: bool = False,
    threads: int | None = None,
) -> Path:
    if threads is not None and threads < 0:
        raise ValueError("threads must be >= 0")
    try:
        sqlite_threads = (
            resolve_build_concurrency().sqlite_threads if threads is None else min(8, threads)
        )
        mem_bytes = detect_memory_bytes()
        high_mem = mem_bytes is not None and mem_bytes >= _SQLITE_VACUUM_MEM_THRESHOLD_BYTES
        _set_pragmas(
            conn,
            f"mmap_size = {_SQLITE_MMAP_BYTES}",
            "temp_store = MEMORY" if high_mem else "temp_store = FILE",
            f"cache_size = {_SQLITE_STAGING_CACHE_KB if high_mem else _SQLITE_INDEX_CACHE_KB}",
            f"threads = {sqlite_threads}",
        )
        conn.execute(INDEXES_DDL[0])
        if not high_mem:
            _set_pragmas(conn, "temp_store = MEMORY", f"cache_size = {_SQLITE_STAGING_CACHE_KB}")
        for index_ddl in INDEXES_DDL[1:]:
            conn.execute(index_ddl)

        if prune_overlap:
            prune_dialogue_excel_overlap(conn)
        if not ref_kinds_populated:
            with _transaction(conn):
                conn.execute(_BACKFILL_REF_KINDS_SQL)
        if fk_violations := conn.execute("PRAGMA foreign_key_check").fetchall():
            raise ValueError(f"SQLite foreign key integrity check failed: {fk_violations[:5]}")

        if high_mem:
            _set_pragmas(
                conn,
                "journal_mode = OFF",
                "temp_store = MEMORY",
                f"cache_size = {_SQLITE_VACUUM_MEM_CACHE_KB}",
                "mmap_size = 0",
            )
        else:
            _set_pragmas(
                conn,
                "journal_mode = OFF",
                "temp_store = FILE",
                f"cache_size = {_SQLITE_INDEX_CACHE_KB}",
                "mmap_size = 0",
            )
            conn.execute("PRAGMA shrink_memory")
        conn.execute("VACUUM")
        conn.execute(f"PRAGMA mmap_size = {_SQLITE_MMAP_BYTES}")
        conn.execute("ANALYZE")
        conn.close()
        tmp_path.replace(target_path)
        return target_path
    except BaseException:
        conn.close()
        tmp_path.unlink(missing_ok=True)
        raise
