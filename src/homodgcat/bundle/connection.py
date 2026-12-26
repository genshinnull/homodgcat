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

from homodgcat.core.types import CHANNELS, Channel, CloseableMixin, is_ascii_int

_CLOSED_MSG = "Cannot operate on a closed SqliteConnectionPool"
_CH_TABLES = ("dialogue_collections", "chapters", "quests", "activities", "quest_subtitles")
_FLAG_TABLES = ("conversations", "dialogue_lines", "speakers")


def open_readonly_sqlite(
    sqlite_path: str | Path,
    *,
    check_same_thread: bool = True,
    cache_size: int = -16000,
    mmap_size: int = 268_435_456,
) -> sqlite3.Connection:
    if not (db := Path(sqlite_path).resolve()).is_file():
        raise FileNotFoundError(f"SQLite database not found: {db}")
    uri = f"{db.as_uri()}?mode=ro&immutable=1"
    conn = sqlite3.connect(uri, uri=True, check_same_thread=check_same_thread)
    try:
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA temp_store = MEMORY")
        conn.execute(f"PRAGMA cache_size = {cache_size}")
        conn.execute(f"PRAGMA mmap_size = {mmap_size}")
    except Exception:
        conn.close()
        raise
    return conn


def load_primary_activity_maps(
    conn: sqlite3.Connection, channel: Channel
) -> tuple[dict[str, set[int]], dict[int, set[int]]]:
    col_acts, quest_acts = defaultdict[str, set[int]](set), defaultdict[int, set[int]](set)
    ch_quests: dict[int, list[int]] = defaultdict(list)
    q1 = "SELECT quest_id, chapter_id, activity_id FROM quests WHERE channel=?"
    for qr, cr, ar in conn.execute(q1, (channel,)):
        if cr is not None:
            ch_quests[int(cr)].append(int(qr))
        if ar is not None:
            quest_acts[int(qr)].add(int(ar))
    q2 = "SELECT activity_id, target_kind, target_id FROM activity_links WHERE channel=?"
    for ar, kind, tgt in conn.execute(q2, (channel,)):
        aid, ks, ts = int(ar), str(kind), str(tgt)
        if ks == "activity_talk":
            col_acts[ts].add(aid)
        elif ks == "quest" and is_ascii_int(ts):
            quest_acts[int(ts)].add(aid)
        elif ks == "chapter" and is_ascii_int(ts):
            for qid in ch_quests.get(int(ts), ()):
                quest_acts[qid].add(aid)
    for qid, aids in quest_acts.items():
        col_acts[f"quest:{qid}"].update(aids)
    return dict(col_acts), dict(quest_acts)


class _ConnLocal(threading.local):
    holder: _ThreadConn | None = None


class _ThreadConn:
    __slots__ = ("__weakref__", "conn", "lock")

    def __init__(self, conn: sqlite3.Connection, lock: threading.Lock) -> None:
        self.conn, self.lock = conn, lock


def _close_conn(conn: sqlite3.Connection, lock: threading.Lock) -> None:
    with lock:
        conn.close()


def _dlg_sql(ch: Channel) -> str:
    q1 = (f"EXISTS(SELECT 1 FROM {t} WHERE channel=:ch)" for t in _CH_TABLES)
    q2 = (f"EXISTS(SELECT 1 FROM {t} WHERE in_{ch.lower()}=1)" for t in _FLAG_TABLES)
    return f"SELECT {' OR '.join((*q1, *q2))}"


def _freeze_map[K](m: dict[K, set[int]]) -> Mapping[K, tuple[int, ...]]:
    return MappingProxyType({k: tuple(sorted(v)) for k, v in m.items()})


class SqliteConnectionPool(CloseableMixin):
    def __init__(self, sqlite_path: str | Path) -> None:
        self.path = Path(sqlite_path).resolve()
        self._local, self._lock, self._closed = _ConnLocal(), threading.Lock(), False
        self._entries: weakref.WeakSet[_ThreadConn] = weakref.WeakSet()
        mp = MappingProxyType
        try:
            with self.acquire() as c:
                qs = ("code, label FROM versions", "talk_role_type_id, name FROM talk_role_types")
                self.version_labels, self.talk_role_types = (
                    mp({int(k): str(v) for k, v in c.execute(f"SELECT {q}")}) for q in qs
                )
                q_sp = "SELECT span_id, spans_rel, spans_all FROM version_spans"
                self.version_spans = mp({int(s): (str(r), str(a)) for s, r, a in c.execute(q_sp)})
                self._dialogue_channels = frozenset(
                    ch for ch in CHANNELS if next(c.execute(_dlg_sql(ch), {"ch": ch}))[0]
                )
                self.primary_activity_maps_by_channel = {
                    ch: (_freeze_map(cm), _freeze_map(qm))
                    for ch in CHANNELS
                    for cm, qm in (load_primary_activity_maps(c, ch),)
                }
        except Exception:
            self.close()
            raise

    def has_dialogue(self, channel: Channel) -> bool:
        return channel in self._dialogue_channels

    @contextmanager
    def acquire(self) -> Generator[sqlite3.Connection]:
        if (h := self._local.holder) is None:
            if self._closed:
                raise sqlite3.ProgrammingError(_CLOSED_MSG)
            conn, lock = open_readonly_sqlite(self.path, check_same_thread=False), threading.Lock()
            h = _ThreadConn(conn, lock)
            weakref.finalize(h, _close_conn, conn, lock)
            with self._lock:
                if self._closed:
                    _close_conn(conn, lock)
                    raise sqlite3.ProgrammingError(_CLOSED_MSG)
                self._entries.add(h)
            self._local.holder = h
        with h.lock:
            if self._closed:
                raise sqlite3.ProgrammingError(_CLOSED_MSG)
            yield h.conn

    @override
    def close(self) -> None:
        with self._lock:
            self._closed = True
            holders = list(self._entries)
        self._local.holder = None
        for h in holders:
            _close_conn(h.conn, h.lock)
