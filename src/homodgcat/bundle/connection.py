from __future__ import annotations

import sqlite3
import threading
import weakref
from collections import defaultdict
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from pathlib import Path
from types import MappingProxyType
from typing import override

from homodgcat.core.types import CHANNELS, Channel, CloseableMixin


def open_readonly_sqlite(
    sqlite_path: str | Path,
    *,
    check_same_thread: bool = True,
    cache_size: int = -16000,
    mmap_size: int = 268_435_456,
) -> sqlite3.Connection:
    db_path = Path(sqlite_path).resolve()
    if not db_path.is_file():
        raise FileNotFoundError(f"SQLite database not found: {db_path}")
    conn = sqlite3.connect(
        f"{db_path.as_uri()}?mode=ro&immutable=1", uri=True, check_same_thread=check_same_thread
    )
    try:
        for pragma in (
            "PRAGMA query_only = ON",
            "PRAGMA temp_store = MEMORY",
            f"PRAGMA cache_size = {cache_size}",
            f"PRAGMA mmap_size = {mmap_size}",
        ):
            conn.execute(pragma)
    except Exception:
        conn.close()
        raise
    return conn


def load_primary_activity_maps(
    conn: sqlite3.Connection, channel: Channel
) -> tuple[dict[str, set[int]], dict[int, set[int]]]:
    collection_activities: dict[str, set[int]] = defaultdict(set)
    quest_activities: dict[int, set[int]] = defaultdict(set)
    chapter_quests: dict[int, list[int]] = defaultdict(list)
    for quest_id, chapter_id, activity_id in conn.execute(
        "SELECT quest_id, chapter_id, activity_id FROM quests WHERE channel = ?", (channel,)
    ):
        qid = int(quest_id)
        if chapter_id is not None:
            chapter_quests[int(chapter_id)].append(qid)
        if activity_id is not None:
            aid = int(activity_id)
            quest_activities[qid].add(aid)
            collection_activities[f"quest:{qid}"].add(aid)
    for activity_id, target_kind, target_id in conn.execute(
        "SELECT activity_id, target_kind, target_id FROM activity_links WHERE channel = ?",
        (channel,),
    ):
        aid, kind_str, target_id_str = int(activity_id), str(target_kind), str(target_id)
        if kind_str == "activity_talk":
            collection_activities[target_id_str].add(aid)
        elif kind_str == "quest" and target_id_str.isascii() and target_id_str.isdigit():
            qid = int(target_id_str)
            quest_activities[qid].add(aid)
            collection_activities[f"quest:{qid}"].add(aid)
        elif kind_str == "chapter" and target_id_str.isascii() and target_id_str.isdigit():
            for qid in chapter_quests.get(int(target_id_str), ()):
                quest_activities[qid].add(aid)
                collection_activities[f"quest:{qid}"].add(aid)
    return dict(collection_activities), dict(quest_activities)


def _detect_dialogue_channels(conn: sqlite3.Connection) -> frozenset[Channel]:
    present: set[Channel] = set()
    for channel in CHANNELS:
        flag_col = "in_beta" if channel == "BETA" else "in_rel"
        row = conn.execute(
            f"SELECT EXISTS(SELECT 1 FROM dialogue_collections WHERE channel = :channel) "
            f"OR EXISTS(SELECT 1 FROM chapters WHERE channel = :channel) "
            f"OR EXISTS(SELECT 1 FROM quests WHERE channel = :channel) "
            f"OR EXISTS(SELECT 1 FROM activities WHERE channel = :channel) "
            f"OR EXISTS(SELECT 1 FROM quest_subtitles WHERE channel = :channel) "
            f"OR EXISTS(SELECT 1 FROM conversations WHERE {flag_col} = 1) "
            f"OR EXISTS(SELECT 1 FROM dialogue_lines WHERE {flag_col} = 1) "
            f"OR EXISTS(SELECT 1 FROM speakers WHERE {flag_col} = 1)",
            {"channel": channel},
        ).fetchone()
        if row is not None and bool(row[0]):
            present.add(channel)
    return frozenset(present)


class _ConnLocal(threading.local):
    holder: _ThreadConn | None = None


class _ThreadConn:
    __slots__ = ("__weakref__", "closed", "conn", "lock")

    def __init__(self, conn: sqlite3.Connection, lock: threading.Lock) -> None:
        self.conn, self.lock, self.closed = conn, lock, False


def _close_conn(conn: sqlite3.Connection, lock: threading.Lock) -> None:
    with lock:
        conn.close()


class SqliteConnectionPool(CloseableMixin):
    def __init__(self, sqlite_path: str | Path) -> None:
        self.path = Path(sqlite_path).resolve()
        if not self.path.is_file():
            raise FileNotFoundError(f"SQLite database not found: {self.path}")
        self._local, self._lock, self._closed = _ConnLocal(), threading.Lock(), False
        self._entries: weakref.WeakSet[_ThreadConn] = weakref.WeakSet()
        try:
            with self.acquire() as conn:
                self.version_labels: Mapping[int, str] = MappingProxyType(
                    {
                        int(code): str(label)
                        for code, label in conn.execute("SELECT code, label FROM versions")
                    }
                )
                self.version_spans: Mapping[int, tuple[str, str]] = MappingProxyType(
                    {
                        int(span_id): (str(spans_rel), str(spans_all))
                        for span_id, spans_rel, spans_all in conn.execute(
                            "SELECT span_id, spans_rel, spans_all FROM version_spans"
                        )
                    }
                )
                self.talk_role_types: Mapping[int, str] = MappingProxyType(
                    {
                        int(role_type_id): str(name)
                        for role_type_id, name in conn.execute(
                            "SELECT talk_role_type_id, name FROM talk_role_types"
                        )
                    }
                )
                self._dialogue_channels: frozenset[Channel] = _detect_dialogue_channels(conn)
                self.primary_activity_maps_by_channel: dict[
                    Channel, tuple[Mapping[str, tuple[int, ...]], Mapping[int, tuple[int, ...]]]
                ] = {}
                for channel in CHANNELS:
                    collection_activities, quest_activities = load_primary_activity_maps(
                        conn, channel
                    )
                    self.primary_activity_maps_by_channel[channel] = (
                        MappingProxyType(
                            {
                                key: tuple(sorted(values))
                                for key, values in collection_activities.items()
                            }
                        ),
                        MappingProxyType(
                            {key: tuple(sorted(values)) for key, values in quest_activities.items()}
                        ),
                    )
        except Exception:
            self.close()
            raise

    def has_dialogue(self, channel: Channel) -> bool:
        return channel in self._dialogue_channels

    @contextmanager
    def acquire(self) -> Generator[sqlite3.Connection]:
        holder = self._local.holder
        if holder is None:
            if self._closed:
                raise sqlite3.ProgrammingError("Cannot operate on a closed SqliteConnectionPool")
            conn, lock = open_readonly_sqlite(self.path, check_same_thread=False), threading.Lock()
            holder = _ThreadConn(conn, lock)
            weakref.finalize(holder, _close_conn, conn, lock)
            with self._lock:
                if self._closed:
                    with lock:
                        holder.closed = True
                        conn.close()
                    raise sqlite3.ProgrammingError(
                        "Cannot operate on a closed SqliteConnectionPool"
                    )
                self._entries.add(holder)
            self._local.holder = holder
        with holder.lock:
            if self._closed or holder.closed:
                raise sqlite3.ProgrammingError("Cannot operate on a closed SqliteConnectionPool")
            yield holder.conn

    @override
    def close(self) -> None:
        with self._lock:
            self._closed = True
            holders = list(self._entries)
        self._local.holder = None
        for holder in holders:
            with holder.lock:
                if not holder.closed:
                    holder.closed = True
                    holder.conn.close()
