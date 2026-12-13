from __future__ import annotations

import contextlib
import itertools
import sqlite3
from collections.abc import Generator, Iterable, Iterator, Sequence
from operator import attrgetter
from pathlib import Path
from typing import cast

import msgspec

from homodgcat.bundle import models as bm
from homodgcat.core.codec import staging_path
from homodgcat.core.diff import compute_diff_blocks, encode_diff_json
from homodgcat.core.resources import resolve_build_concurrency
from homodgcat.core.tokenize import normalize_for_search
from homodgcat.dialogue.models import DialogueBuildResult
from homodgcat.pipeline.schema_sql import INDEXES_DDL, TABLES_DDL

type _SqlValue = int | str | bytes | None
type _SqlRow = tuple[_SqlValue, ...]
type _DialogueLookup = tuple[
    dict[str, int], set[tuple[str, int]], dict[str, int], set[tuple[str, int]]
]

_MULTI_INSERT_ROWS = 500
_SQLITE_STAGING_CACHE_KB = -1_048_576
_SQLITE_INDEX_CACHE_KB = -8_192
_SQLITE_MMAP_BYTES = 1_073_741_824
_JSON_ENCODER = msgspec.json.Encoder()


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


def _insert_flat_chunks(
    conn: sqlite3.Connection, table: str, cols: int, chunks: Iterator[list[_SqlValue]]
) -> None:
    placeholder = f"({','.join('?' * cols)})"
    prefix = f"INSERT INTO {table} VALUES "
    full_len = _MULTI_INSERT_ROWS * cols
    remainder: list[_SqlValue] = []

    def _full() -> Iterator[list[_SqlValue]]:
        for chunk in chunks:
            if len(chunk) == full_len:
                yield chunk
            else:
                remainder.extend(chunk)

    conn.executemany(prefix + ",".join([placeholder] * _MULTI_INSERT_ROWS), _full())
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
    batches = itertools.batched(all_rows, _MULTI_INSERT_ROWS, strict=False)
    _insert_flat_chunks(
        conn, table, cols, (list(itertools.chain.from_iterable(batch)) for batch in batches)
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
    dialogue_text_keys: set[str],
) -> tuple[
    list[_SqlRow], list[tuple[str, int, int, int, int, int, int, int]], list[_SqlRow], list[_SqlRow]
]:
    excel_file_list = list(excel_files)
    raw_refs = list(excel_refs)
    file_id_map = {excel_file.filename: excel_file.file_id for excel_file in excel_file_list}
    pruned = bool(dialogue_text_keys) and any(
        ref.in_rel and ref.text_key in dialogue_text_keys for ref in raw_refs
    )

    rel_counts: dict[int, int] = {}
    beta_ids: set[int] = set()
    ref_tuples: list[tuple[str, int, int, int, int, int, int, int]] = []
    for ref in raw_refs:
        file_id = file_id_map[ref.filename]
        in_rel = ref.in_rel and (not pruned or ref.text_key not in dialogue_text_keys)
        if pruned and not in_rel and not ref.in_beta:
            continue
        if in_rel:
            rel_counts[file_id] = rel_counts.get(file_id, 0) + 1
        if ref.in_beta:
            beta_ids.add(file_id)
        first_line_rel, match_count_rel = (
            (ref.first_line_rel, ref.match_count_rel) if (in_rel or not pruned) else (0, 0)
        )
        ref_tuples.append(
            (
                ref.text_key,
                file_id,
                int(in_rel),
                int(ref.in_beta),
                first_line_rel,
                match_count_rel,
                ref.first_line_beta,
                ref.match_count_beta,
            )
        )
    ref_tuples.sort()

    rel_ids = set(rel_counts)
    pruned_rel = (
        {
            excel_file.filename
            for excel_file in excel_file_list
            if excel_file.in_rel and excel_file.file_id not in rel_ids
        }
        if pruned
        else set()
    )
    excel_file_tuples: list[_SqlRow] = []
    for excel_file in excel_file_list:
        in_rel, in_beta = (
            (excel_file.file_id in rel_ids, excel_file.file_id in beta_ids)
            if pruned
            else (excel_file.in_rel, excel_file.in_beta)
        )
        if pruned and not in_rel and not in_beta:
            continue
        line_count_rel = (
            (excel_file.line_count_rel if in_rel else 0) if pruned else excel_file.line_count_rel
        )
        hash_count_rel = (
            rel_counts.get(excel_file.file_id, 0) if pruned else excel_file.hash_count_rel
        )
        record_count_rel = (
            (excel_file.record_count_rel if in_rel else 0)
            if pruned
            else excel_file.record_count_rel
        )
        byte_size_rel = (
            (excel_file.byte_size_rel if in_rel else 0) if pruned else excel_file.byte_size_rel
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
                excel_file.line_count_beta,
                hash_count_rel,
                excel_file.hash_count_beta,
                record_count_rel,
                excel_file.record_count_beta,
                byte_size_rel,
                excel_file.byte_size_beta,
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
        and (not pruned or file_id in (rel_ids if content.channel == "REL" else beta_ids))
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
            diff.channel == "REL" and diff.change_kind != "removed" and diff.filename in pruned_rel
        )
    ]
    return excel_file_tuples, ref_tuples, content_tuples, diff_tuples


def _build_dialogue_lookup(
    dialogue_result: DialogueBuildResult | None, *, need_pairs: bool
) -> tuple[set[str], _DialogueLookup]:
    keys: set[str] = set()
    chs_primary: dict[str, int] = {}
    en_primary: dict[str, int] = {}
    chs_extra: set[tuple[str, int]] = set()
    en_extra: set[tuple[str, int]] = set()
    if dialogue_result is not None:
        add_key = keys.add
        for line in dialogue_result.dialogue_lines:
            text_key = line.text_key
            add_key(text_key)
            if need_pairs:
                if (doc_id_chs := line.doc_id_chs) is not None and chs_primary.setdefault(
                    text_key, doc_id_chs
                ) != doc_id_chs:
                    chs_extra.add((text_key, doc_id_chs))
                if (doc_id_en := line.doc_id_en) is not None and en_primary.setdefault(
                    text_key, doc_id_en
                ) != doc_id_en:
                    en_extra.add((text_key, doc_id_en))
    return keys, (chs_primary, chs_extra, en_primary, en_extra)


def _insert_text_records(
    conn: sqlite3.Connection,
    records: Iterable[bm.TextRecordRow],
    populate: bool,
    dialogue_lookup: _DialogueLookup,
    excel_keys: tuple[set[str], set[str]],
) -> None:
    ordered_records = sorted(records, key=attrgetter("doc_id"))
    span_counts: dict[tuple[str, str], int] = {}
    for record in ordered_records:
        pair = (record.spans_rel, record.spans_all)
        span_counts[pair] = span_counts.get(pair, 0) + 1
    ordered_spans = sorted(span_counts.items(), key=lambda item: (-item[1], item[0][0], item[0][1]))
    span_ids = {pair: idx for idx, (pair, _) in enumerate(ordered_spans, start=1)}
    _insert_rows(
        conn,
        "version_spans",
        (
            (idx, spans_rel, spans_all)
            for idx, ((spans_rel, spans_all), _) in enumerate(ordered_spans, start=1)
        ),
        bulk=True,
    )

    chs_primary, chs_extra, en_primary, en_extra = dialogue_lookup
    locale_get, source_get = bm.LOCALE_TO_CODE.get, bm.TEXT_SOURCE_TO_CODE.get
    chs_get, en_get, span_get = chs_primary.get, en_primary.get, span_ids.__getitem__
    in_rel_excel, in_beta_excel = excel_keys[0].__contains__, excel_keys[1].__contains__
    ref_other, ref_none = bm.REF_KIND_OTHER, bm.REF_KIND_NONE
    ref_excel, ref_dialogue = bm.REF_KIND_EXCEL, bm.REF_KIND_DIALOGUE
    limit = _MULTI_INSERT_ROWS * 11

    def _chunks() -> Iterator[list[_SqlValue]]:
        buf: list[_SqlValue] = []
        extend = buf.extend
        for record in ordered_records:
            locale, text_source = record.locale, record.text_source
            locale_code, source_code = locale_get(locale), source_get(text_source)
            if locale_code is None or source_code is None:
                raise sqlite3.IntegrityError(
                    f"CHECK constraint failed for text_records: "
                    f"locale={locale!r}, source={text_source!r}"
                )
            ref_kind_rel = ref_kind_beta = ref_other
            if (
                populate
                and source_code == bm.TEXT_SOURCE_TEXTMAP
                and (record.in_latest_rel or record.in_latest_beta)
            ):
                text_key, doc_id = record.text_key, record.doc_id
                if record.in_latest_rel:
                    first_get, extra = (
                        (chs_get, chs_extra) if locale_code == bm.LOCALE_CHS else (en_get, en_extra)
                    )
                    is_dialogue = first_get(text_key) == doc_id or (
                        bool(extra) and (text_key, doc_id) in extra
                    )
                    ref_kind_rel = (
                        ref_dialogue
                        if is_dialogue
                        else ref_excel
                        if in_rel_excel(text_key)
                        else ref_none
                    )
                if record.in_latest_beta:
                    ref_kind_beta = ref_excel if in_beta_excel(text_key) else ref_none
            extend(
                (
                    record.doc_id,
                    locale_code,
                    source_code,
                    record.text_key,
                    record.pair_first_seen_code,
                    span_get((record.spans_rel, record.spans_all)),
                    record.in_latest_rel,
                    record.in_latest_beta,
                    record.has_rel,
                    ref_kind_rel,
                    ref_kind_beta,
                )
            )
            if len(buf) == limit:
                yield buf
                buf = []
                extend = buf.extend
        if buf:
            yield buf

    _insert_flat_chunks(conn, "text_records", 11, _chunks())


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
    dialogue_result: DialogueBuildResult | None = None,
    populate_ref_kinds: bool | None = None,
) -> None:
    should_populate = (
        dialogue_result is not None if populate_ref_kinds is None else populate_ref_kinds
    )
    dialogue_keys, dialogue_lookup = _build_dialogue_lookup(
        dialogue_result, need_pairs=should_populate
    )
    excel_file_tuples, ref_tuples, content_tuples, diff_tuples = _prepare_excel_data(
        excel_files, excel_refs, excel_file_contents, excel_diffs, dialogue_keys
    )
    dialogue_keys.clear()
    excel_rel_keys = {row[0] for row in ref_tuples if row[2]} if should_populate else set()
    excel_beta_keys = {row[0] for row in ref_tuples if row[3]} if should_populate else set()

    def _distinct_text_rows() -> Iterator[_SqlRow]:
        locale_get, source_get = bm.LOCALE_TO_CODE.get, bm.TEXT_SOURCE_TO_CODE.get
        for distinct_text in distinct_texts:
            locale_code = locale_get(distinct_text.locale)
            source_code = source_get(distinct_text.text_source)
            if locale_code is None or source_code is None:
                raise sqlite3.IntegrityError(
                    f"CHECK constraint failed for distinct_texts: "
                    f"locale={distinct_text.locale!r}, source={distinct_text.text_source!r}"
                )
            yield (
                distinct_text.doc_id,
                locale_code,
                source_code,
                distinct_text.text,
                distinct_text.ruby_json,
                distinct_text.value_first_seen_code,
                distinct_text.in_latest_rel,
                distinct_text.in_latest_beta,
                distinct_text.has_rel,
            )

    with _transaction(conn):
        _insert_rows(conn, "versions", _as_sql_rows(versions))
        conn.execute("PRAGMA ignore_check_constraints = ON")
        try:
            _insert_rows(conn, "distinct_texts", _distinct_text_rows(), bulk=True)
            _insert_text_records(
                conn,
                text_records,
                should_populate,
                dialogue_lookup,
                (excel_rel_keys, excel_beta_keys),
            )
        finally:
            conn.execute("PRAGMA ignore_check_constraints = OFF")
        for lookup in (*dialogue_lookup, excel_rel_keys, excel_beta_keys):
            lookup.clear()
        for table, rows, bulk in (
            ("excel_files", excel_file_tuples, False),
            ("text_excel_refs", ref_tuples, True),
            ("excel_file_contents", content_tuples, False),
            ("excel_changelogs", diff_tuples, False),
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


def write_dialogue_tables(conn: sqlite3.Connection, dialogue: DialogueBuildResult) -> None:
    encode = _JSON_ENCODER.encode
    with _transaction(conn):
        _insert_rows(
            conn,
            "speakers",
            (
                (
                    speaker.speaker_id,
                    *_norm_pair(speaker.name_chs, speaker.name_en),
                    encode(speaker.talk_role_types).decode(),
                    encode(speaker.talk_role_ids).decode(),
                    speaker.line_count,
                    speaker.override_line_count,
                    speaker.title_line_count,
                )
                for speaker in dialogue.speakers
            ),
        )
        _insert_rows(
            conn,
            "activities",
            (
                (activity.activity_id, *_norm_pair(activity.name_chs, activity.name_en))
                for activity in dialogue.activities
            ),
        )
        _insert_rows(
            conn,
            "chapters",
            (
                (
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
                )
                for chapter in sorted(dialogue.chapters, key=attrgetter("chapter_id"))
            ),
        )
        _insert_rows(
            conn,
            "dialogue_collections",
            (
                (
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
                )
                for coll in sorted(dialogue.collections, key=attrgetter("collection_id"))
            ),
        )
        sorted_links = sorted(
            dialogue.activity_links, key=attrgetter("activity_id", "target_kind", "target_id")
        )
        sorted_subtitles = sorted(
            dialogue.quest_subtitles, key=attrgetter("quest_id", "cutscene_id", "subtitle_key")
        )
        sorted_changelog_collections = sorted(
            dialogue.changelog_collections, key=attrgetter("collection_id")
        )
        for table, structs, bulk in (
            ("activity_links", sorted_links, False),
            ("quests", dialogue.quests, False),
            ("subquests", dialogue.subquests, True),
            ("quest_subtitles", sorted_subtitles, False),
            ("dialogue_changelog_collections", sorted_changelog_collections, False),
        ):
            _insert_rows(conn, table, _as_sql_rows(structs), bulk=bulk)
        _insert_rows(
            conn,
            "conversations",
            (
                (
                    conv.conversation_id,
                    conv.conv_key,
                    conv.collection_id,
                    conv.subquest_id,
                    conv.source_kind,
                    conv.talk_id,
                    conv.talk_type,
                    conv.seq_idx,
                    conv.line_count,
                )
                for conv in dialogue.conversations
            ),
            bulk=True,
        )
        role_type_counts: dict[str, int] = {}
        for line in dialogue.dialogue_lines:
            if (role_type := line.talk_role_type) is not None:
                role_type_counts[role_type] = role_type_counts.get(role_type, 0) + 1
        ordered_role_types = sorted(role_type_counts.items(), key=lambda item: (-item[1], item[0]))
        role_type_ids = {name: idx for idx, (name, _) in enumerate(ordered_role_types)}
        _insert_rows(
            conn,
            "talk_role_types",
            ((idx, name) for idx, (name, _) in enumerate(ordered_role_types)),
        )
        _insert_rows(
            conn,
            "dialogue_lines",
            (
                (
                    line.line_id,
                    line.conversation_id,
                    line.collection_id,
                    line.seq_idx,
                    line.dialog_node_id,
                    line.text_key,
                    line.doc_id_chs,
                    line.doc_id_en,
                    line.speaker_id,
                    line.override_speaker_id,
                    line.title_speaker_id,
                    role_type_ids[line.talk_role_type] if line.talk_role_type is not None else None,
                    line.talk_role_id,
                    int(line.is_choice),
                    "+"
                    if line.next_dialog_ids_json == f"[{line.dialog_node_id + 1}]"
                    else line.next_dialog_ids_json,
                )
                for line in dialogue.dialogue_lines
            ),
            bulk=True,
        )
        sorted_speaker_counts = sorted(
            dialogue.collection_speaker_counts, key=attrgetter("collection_id", "speaker_id")
        )
        _insert_rows(
            conn,
            "collection_speaker_counts",
            (
                (
                    item.collection_id,
                    item.speaker_id,
                    item.line_count,
                    *_variant_cols(item.override_variants, item.title_variants),
                )
                for item in sorted_speaker_counts
            ),
            bulk=True,
        )
        sorted_changelog_speakers = sorted(
            dialogue.changelog_speakers, key=attrgetter("collection_id", "speaker_id")
        )
        _insert_rows(
            conn,
            "dialogue_changelog_speakers",
            (
                (
                    item.collection_id,
                    item.speaker_id,
                    item.new_line_count,
                    item.modified_line_count_chs,
                    item.modified_line_count_en,
                    *_variant_cols(item.override_variants, item.title_variants),
                )
                for item in sorted_changelog_speakers
            ),
        )


_PRUNE_SQL: tuple[str, ...] = (
    "DELETE FROM text_excel_refs WHERE in_rel = 0 AND in_beta = 0",
    "DROP TABLE IF EXISTS temp._prune_file_stats",
    """CREATE TEMP TABLE _prune_file_stats (
    file_id INTEGER PRIMARY KEY, in_rel INTEGER NOT NULL,
    in_beta INTEGER NOT NULL, hash_count_rel INTEGER NOT NULL)""",
    """INSERT INTO temp._prune_file_stats (file_id, in_rel, in_beta, hash_count_rel)
    SELECT file_id, MAX(in_rel), MAX(in_beta), SUM(in_rel) FROM text_excel_refs GROUP BY file_id""",
    """DELETE FROM excel_changelogs
    WHERE channel = 'REL' AND change_kind != 'removed' AND filename IN (
    SELECT ef.filename FROM excel_files ef LEFT JOIN temp._prune_file_stats s
    ON s.file_id = ef.file_id WHERE ef.in_rel = 1 AND (s.file_id IS NULL OR s.in_rel = 0))""",
    """DELETE FROM excel_file_contents WHERE NOT EXISTS (
    SELECT 1 FROM temp._prune_file_stats s WHERE s.file_id = excel_file_contents.file_id AND (
    (excel_file_contents.channel = 'REL' AND s.in_rel = 1)
    OR (excel_file_contents.channel = 'BETA' AND s.in_beta = 1)))""",
    """DELETE FROM excel_files WHERE NOT EXISTS (
    SELECT 1 FROM temp._prune_file_stats s WHERE s.file_id = excel_files.file_id)""",
    """UPDATE excel_files SET in_rel = s.in_rel, in_beta = s.in_beta,
    line_count_rel = CASE WHEN s.in_rel = 1 THEN excel_files.line_count_rel ELSE 0 END,
    hash_count_rel = s.hash_count_rel,
    record_count_rel = CASE WHEN s.in_rel = 1 THEN excel_files.record_count_rel ELSE 0 END,
    byte_size_rel = CASE WHEN s.in_rel = 1 THEN excel_files.byte_size_rel ELSE 0 END
    FROM temp._prune_file_stats AS s
    WHERE excel_files.file_id = s.file_id AND (excel_files.in_rel != s.in_rel
    OR excel_files.in_beta != s.in_beta OR excel_files.hash_count_rel != s.hash_count_rel
    OR (s.in_rel = 0 AND (excel_files.line_count_rel != 0
    OR excel_files.record_count_rel != 0 OR excel_files.byte_size_rel != 0)))""",
    "DROP TABLE temp._prune_file_stats",
)
_BACKFILL_REF_KINDS_SQL = f"""UPDATE text_records SET
ref_kind_rel = CASE WHEN text_source = {bm.TEXT_SOURCE_TEXTMAP} AND in_latest_rel = 1 THEN CASE
  WHEN EXISTS (SELECT 1 FROM dialogue_lines dl WHERE dl.text_key = text_records.text_key AND (
    (text_records.locale = {bm.LOCALE_CHS} AND dl.doc_id_chs = text_records.doc_id)
    OR (text_records.locale = {bm.LOCALE_EN} AND dl.doc_id_en = text_records.doc_id)))
    THEN {bm.REF_KIND_DIALOGUE}
  WHEN EXISTS (SELECT 1 FROM text_excel_refs er
    WHERE er.text_key = text_records.text_key AND er.in_rel = 1) THEN {bm.REF_KIND_EXCEL}
  ELSE {bm.REF_KIND_NONE} END ELSE {bm.REF_KIND_OTHER} END,
ref_kind_beta = CASE WHEN text_source = {bm.TEXT_SOURCE_TEXTMAP} AND in_latest_beta = 1 THEN CASE
  WHEN EXISTS (SELECT 1 FROM text_excel_refs er
    WHERE er.text_key = text_records.text_key AND er.in_beta = 1) THEN {bm.REF_KIND_EXCEL}
  ELSE {bm.REF_KIND_NONE} END ELSE {bm.REF_KIND_OTHER} END
WHERE text_source = {bm.TEXT_SOURCE_TEXTMAP} AND (in_latest_rel = 1 OR in_latest_beta = 1)"""


_BACKFILL_DIALOGUE_MOD_COLLECTIONS_SQL = f"""INSERT INTO dialogue_changelog_collections (
    collection_id, is_new_collection, new_line_count,
    modified_line_count_chs, modified_line_count_en)
SELECT dl.collection_id, 0, 0,
    SUM(CASE WHEN cl.locale = {bm.LOCALE_CHS} THEN 1 ELSE 0 END),
    SUM(CASE WHEN cl.locale = {bm.LOCALE_EN} THEN 1 ELSE 0 END)
FROM changelog_entries cl
JOIN dialogue_lines dl ON dl.text_key = cl.text_key AND (
    (cl.locale = {bm.LOCALE_CHS} AND dl.doc_id_chs = cl.new_doc_id)
    OR (cl.locale = {bm.LOCALE_EN} AND dl.doc_id_en = cl.new_doc_id))
WHERE cl.channel = 'REL' AND cl.locale IN ({bm.LOCALE_CHS}, {bm.LOCALE_EN})
    AND cl.text_source = {bm.TEXT_SOURCE_TEXTMAP} AND cl.change_kind = 'modified'
    AND dl.line_id NOT IN (SELECT line_id FROM temp._dialogue_changelog_new_lines)
    AND NOT EXISTS (
        SELECT 1 FROM dialogue_changelog_collections dcc
        WHERE dcc.collection_id = dl.collection_id AND dcc.is_new_collection = 1)
GROUP BY dl.collection_id
ON CONFLICT(collection_id) DO UPDATE SET
    modified_line_count_chs = excluded.modified_line_count_chs,
    modified_line_count_en = excluded.modified_line_count_en"""
_BACKFILL_DIALOGUE_MOD_SPEAKERS_SQL = f"""INSERT INTO dialogue_changelog_speakers (
    collection_id, speaker_id, new_line_count,
    modified_line_count_chs, modified_line_count_en,
    override_variants_json, title_variants_json)
SELECT dl.collection_id, dl.speaker_id, 0,
    SUM(CASE WHEN cl.locale = {bm.LOCALE_CHS} THEN 1 ELSE 0 END),
    SUM(CASE WHEN cl.locale = {bm.LOCALE_EN} THEN 1 ELSE 0 END),
    '', ''
FROM changelog_entries cl
JOIN dialogue_lines dl ON dl.text_key = cl.text_key AND (
    (cl.locale = {bm.LOCALE_CHS} AND dl.doc_id_chs = cl.new_doc_id)
    OR (cl.locale = {bm.LOCALE_EN} AND dl.doc_id_en = cl.new_doc_id))
WHERE cl.channel = 'REL' AND cl.locale IN ({bm.LOCALE_CHS}, {bm.LOCALE_EN})
    AND cl.text_source = {bm.TEXT_SOURCE_TEXTMAP} AND cl.change_kind = 'modified'
    AND dl.speaker_id IS NOT NULL
    AND dl.line_id NOT IN (SELECT line_id FROM temp._dialogue_changelog_new_lines)
    AND NOT EXISTS (
        SELECT 1 FROM dialogue_changelog_collections dcc
        WHERE dcc.collection_id = dl.collection_id AND dcc.is_new_collection = 1)
GROUP BY dl.collection_id, dl.speaker_id
ON CONFLICT(collection_id, speaker_id) DO UPDATE SET
    modified_line_count_chs = excluded.modified_line_count_chs,
    modified_line_count_en = excluded.modified_line_count_en"""


def prune_dialogue_excel_overlap(conn: sqlite3.Connection) -> tuple[int, int]:
    if conn.execute("SELECT 1 FROM dialogue_lines LIMIT 1").fetchone() is not None:
        with _transaction(conn):
            cursor = conn.execute(
                """UPDATE text_excel_refs SET in_rel = 0, first_line_rel = 0, match_count_rel = 0
                WHERE in_rel = 1 AND text_key IN (SELECT DISTINCT text_key FROM dialogue_lines)"""
            )
            if cursor.rowcount:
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
    changelog_new_line_ids: Sequence[int] = (),
    threads: int | None = None,
) -> Path:
    if threads is not None and threads < 0:
        raise ValueError("threads must be >= 0")
    try:
        sqlite_threads = (
            resolve_build_concurrency().sqlite_threads if threads is None else min(8, threads)
        )
        _set_pragmas(
            conn,
            f"mmap_size = {_SQLITE_MMAP_BYTES}",
            "temp_store = FILE",
            f"cache_size = {_SQLITE_INDEX_CACHE_KB}",
            f"threads = {sqlite_threads}",
        )
        conn.execute(INDEXES_DDL[0])
        _set_pragmas(conn, "temp_store = MEMORY", f"cache_size = {_SQLITE_STAGING_CACHE_KB}")
        for index_ddl in INDEXES_DDL[1:]:
            conn.execute(index_ddl)

        if prune_overlap:
            prune_dialogue_excel_overlap(conn)
        with _transaction(conn):
            if not ref_kinds_populated:
                conn.execute(_BACKFILL_REF_KINDS_SQL)
            conn.execute("DROP TABLE IF EXISTS temp._dialogue_changelog_new_lines")
            conn.execute(
                "CREATE TEMP TABLE _dialogue_changelog_new_lines (line_id INTEGER PRIMARY KEY)"
            )
            if changelog_new_line_ids:
                conn.executemany(
                    "INSERT INTO temp._dialogue_changelog_new_lines (line_id) VALUES (?)",
                    ((line_id,) for line_id in changelog_new_line_ids),
                )
            conn.execute(_BACKFILL_DIALOGUE_MOD_COLLECTIONS_SQL)
            conn.execute(_BACKFILL_DIALOGUE_MOD_SPEAKERS_SQL)
            conn.execute("DROP TABLE IF EXISTS temp._dialogue_changelog_new_lines")
        if fk_violations := conn.execute("PRAGMA foreign_key_check").fetchall():
            raise ValueError(f"SQLite foreign key integrity check failed: {fk_violations[:5]}")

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
