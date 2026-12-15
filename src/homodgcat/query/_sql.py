from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from typing import cast

import msgspec

from homodgcat.core import types as ct
from homodgcat.query._validation import (
    _ResolvedTextFilter,
    as_int,
    validate_collection_kind,
    validate_quest_family,
)

IN_CHUNK_SIZE = 500


def scalar_int(conn: sqlite3.Connection, sql: str, params: Sequence[object] = ()) -> int:
    row = conn.execute(sql, params).fetchone()
    return as_int(row[0]) if row is not None else 0


def _chunk_queries[T: (int, str)](
    sql: str,
    values: Sequence[T],
    prefix: Sequence[object],
    suffix: Sequence[object],
) -> Iterator[tuple[str, list[object]]]:
    items = list(dict.fromkeys(values))
    for start in range(0, len(items), IN_CHUNK_SIZE):
        chunk = items[start : start + IN_CHUNK_SIZE]
        yield sql.replace("{ph}", ",".join("?" * len(chunk))), [*prefix, *chunk, *suffix]


def iter_chunked[T: (int, str)](
    conn: sqlite3.Connection,
    sql: str,
    values: Sequence[T],
    *,
    prefix: Sequence[object] = (),
    suffix: Sequence[object] = (),
) -> Iterator[tuple[object, ...]]:
    for chunk_sql, params in _chunk_queries(sql, values, prefix, suffix):
        yield from cast("Iterator[tuple[object, ...]]", conn.execute(chunk_sql, params))


def query_dicts(
    conn: sqlite3.Connection, sql: str, params: Sequence[object] = ()
) -> list[dict[str, object]]:
    cursor = conn.execute(sql, params)
    columns = [desc[0] for desc in cursor.description]
    return [dict(zip(columns, row, strict=True)) for row in cursor]


def chunked_dicts[T: (int, str)](
    conn: sqlite3.Connection,
    sql: str,
    values: Sequence[T],
    *,
    prefix: Sequence[object] = (),
    suffix: Sequence[object] = (),
) -> list[dict[str, object]]:
    return [
        row
        for chunk_sql, params in _chunk_queries(sql, values, prefix, suffix)
        for row in query_dicts(conn, chunk_sql, params)
    ]


def convert_rows[T: msgspec.Struct](cls: type[T], rows: Sequence[Mapping[str, object]]) -> list[T]:
    return [msgspec.convert(row, cls, strict=False) for row in rows]


def query_structs[T: msgspec.Struct](
    conn: sqlite3.Connection, cls: type[T], sql: str, params: Sequence[object] = ()
) -> list[T]:
    return convert_rows(cls, query_dicts(conn, sql, params))


def channel_flag_col(channel: ct.Channel) -> str:
    return "in_beta" if channel == "BETA" else "in_rel"


def channel_suffix(channel: ct.Channel) -> str:
    return "beta" if channel == "BETA" else "rel"


def collection_filter_sql(
    kind: ct.CollectionKind | None,
    quest_family: ct.QuestFamily | None,
    *,
    prefix: str = "",
) -> tuple[list[str], list[str]]:
    clauses, params = list[str](), list[str]()
    if kind is not None:
        validate_collection_kind(kind)
        clauses.append(f"{prefix}kind = ?")
        params.append(kind)
    if quest_family is not None:
        validate_quest_family(quest_family)
        clauses.append(f"{prefix}quest_family = ?")
        params.append(quest_family)
    return clauses, params


def dialogue_line_filter_sql(
    resolved_filter: _ResolvedTextFilter,
    channel: ct.Channel | None = None,
) -> tuple[list[str], list[int | str]]:
    active_channel = resolved_filter.channel if channel is None else channel
    clauses, params = list[str](), list[int | str]()
    if resolved_filter.speaker_ids is not None:
        if not resolved_filter.speaker_ids:
            clauses.append("0 = 1")
        elif len(resolved_filter.speaker_ids) == 1:
            clauses.append(
                "(dl.speaker_id = ? OR dl.override_speaker_id = ? OR dl.title_speaker_id = ?)"
            )
            params.extend((resolved_filter.speaker_ids[0],) * 3)
        else:
            ph = ",".join("?" for _ in resolved_filter.speaker_ids)
            clauses.append(
                f"(dl.speaker_id IN ({ph}) OR dl.override_speaker_id IN ({ph}) "
                f"OR dl.title_speaker_id IN ({ph}))"
            )
            params.extend((*resolved_filter.speaker_ids,) * 3)
    for column, value in (
        ("talk_role_id", resolved_filter.talk_role_id),
        ("collection_id", resolved_filter.collection_id),
    ):
        if value is not None:
            clauses.append(f"dl.{column} = ?")
            params.append(value)
    if resolved_filter.chapter_id is not None:
        clauses.append(
            "EXISTS (SELECT 1 FROM quests q WHERE q.channel = ? "
            "AND q.collection_id = dl.collection_id AND q.chapter_id = ?)"
        )
        params.extend((active_channel, resolved_filter.chapter_id))
    if resolved_filter.activity_id is not None:
        clauses.append(
            "(dl.collection_id = 'activity_talk:' || ? "
            "OR EXISTS (SELECT 1 FROM quests q WHERE q.channel = ? "
            "AND q.collection_id = dl.collection_id AND ("
            "q.activity_id = ? "
            "OR EXISTS (SELECT 1 FROM activity_links al WHERE al.channel = ? "
            "AND al.activity_id = ? AND al.target_kind = 'quest' "
            "AND al.target_id = CAST(q.quest_id AS TEXT)) "
            "OR (q.chapter_id IS NOT NULL AND EXISTS (SELECT 1 FROM activity_links al "
            "WHERE al.channel = ? AND al.activity_id = ? AND al.target_kind = 'chapter' "
            "AND al.target_id = CAST(q.chapter_id AS TEXT))))))"
        )
        params.extend(
            (
                resolved_filter.activity_id,
                active_channel,
                resolved_filter.activity_id,
                active_channel,
                resolved_filter.activity_id,
                active_channel,
                resolved_filter.activity_id,
            )
        )
    if clauses:
        clauses.insert(0, f"dl.{channel_flag_col(active_channel)} = 1")
    return clauses, params


def subtitle_ref_filter_sql(
    resolved_filter: _ResolvedTextFilter,
    channel: ct.Channel | None = None,
) -> tuple[list[str], list[int | str]]:
    if resolved_filter.speaker_ids is not None or resolved_filter.talk_role_id is not None:
        return ["0 = 1"], []
    active_channel = resolved_filter.channel if channel is None else channel
    clauses, params = list[str](), list[int | str]()
    if resolved_filter.collection_id is not None:
        clauses.append("q.collection_id = ?")
        params.append(resolved_filter.collection_id)
    if resolved_filter.chapter_id is not None:
        clauses.append("q.chapter_id = ?")
        params.append(resolved_filter.chapter_id)
    if resolved_filter.activity_id is not None:
        clauses.append(
            "(q.activity_id = ? "
            "OR EXISTS (SELECT 1 FROM activity_links al WHERE al.channel = ? "
            "AND al.activity_id = ? AND al.target_kind = 'quest' "
            "AND al.target_id = CAST(q.quest_id AS TEXT)) "
            "OR (q.chapter_id IS NOT NULL AND EXISTS (SELECT 1 FROM activity_links al "
            "WHERE al.channel = ? AND al.activity_id = ? AND al.target_kind = 'chapter' "
            "AND al.target_id = CAST(q.chapter_id AS TEXT))))"
        )
        params.extend(
            (
                resolved_filter.activity_id,
                active_channel,
                resolved_filter.activity_id,
                active_channel,
                resolved_filter.activity_id,
            )
        )
    if clauses:
        clauses.insert(0, "q.channel = ?")
        params.insert(0, active_channel)
    return clauses, params
