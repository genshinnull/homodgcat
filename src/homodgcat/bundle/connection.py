from __future__ import annotations

import sqlite3
import threading
import weakref
from collections import defaultdict
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from types import MappingProxyType
from typing import cast, override

from homodgcat.bundle import models as bm
from homodgcat.core.types import (
    CHANNELS,
    TEXT_SOURCES,
    Channel,
    CloseableMixin,
    TextSource,
    is_ascii_int,
)

_CLOSED_MSG = "Cannot operate on a closed SqliteConnectionPool"
_CH_TABLES = ("dialogue_collections", "chapters", "quests", "activities", "quest_subtitles")
_FLAG_TABLES = ("conversations", "dialogue_lines", "speakers")
_SOURCE_HAS_ATTRS = ("has_textmap", "has_readable", "has_subtitle")
type _SpanFmt = tuple[tuple[tuple[int, int], ...], str]
_EMPTY_SPAN_FMT: _SpanFmt = ((), "")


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


def _src_code(text_source: TextSource | int | None) -> int | None:
    if text_source is None:
        return None
    if isinstance(text_source, int):
        return text_source
    return bm.TEXT_SOURCE_TO_CODE[text_source]


def _format_masked_contiguous(mask: int, seq_to_label: Mapping[int, str]) -> _SpanFmt:
    ranges: list[tuple[int, int]] = []
    parts: list[str] = []
    cur = mask
    while cur:
        lsb = cur & -cur
        start = lsb.bit_length() - 1
        end_bit = (cur + lsb) & ~cur
        end = end_bit.bit_length() - 2
        ranges.append((start, end))
        parts.append(
            seq_to_label[start] if start == end else f"{seq_to_label[start]}-{seq_to_label[end]}"
        )
        cur &= ~(end_bit - 1)
    return tuple(ranges), ", ".join(parts)


def _format_masked_slots(
    mask: int, present_seqs: tuple[int, ...], seq_to_label: Mapping[int, str]
) -> _SpanFmt:
    ranges: list[tuple[int, int]] = []
    parts: list[str] = []
    start = end = -1
    for slot in (*present_seqs, -1):
        if slot >= 0 and (mask >> slot) & 1:
            if start == -1:
                start = slot
            end = slot
        elif start != -1:
            ranges.append((start, end))
            parts.append(
                seq_to_label[start]
                if start == end
                else f"{seq_to_label[start]}-{seq_to_label[end]}"
            )
            start = -1
    return tuple(ranges), ", ".join(parts)


def _build_span_formats(
    spans: Sequence[bm.SpanInfo],
    versions: tuple[bm.VersionRow, ...],
    seq_to_label: Mapping[int, str],
) -> Mapping[tuple[Channel, int | None], Mapping[int, _SpanFmt]]:
    rel_all = tuple(v.seq_idx for v in versions if v.channel == "REL")
    beta_all = tuple(v.seq_idx for v in versions)
    slots_by_key: dict[tuple[Channel, int | None], tuple[int, ...]] = {
        ("REL", None): rel_all,
        ("BETA", None): beta_all,
    }
    for sc, attr in enumerate(_SOURCE_HAS_ATTRS):
        slots_by_key[("REL", sc)] = tuple(
            v.seq_idx for v in versions if v.channel == "REL" and getattr(v, attr)
        )
        slots_by_key[("BETA", sc)] = tuple(v.seq_idx for v in versions if getattr(v, attr))

    empty_table: Mapping[int, _SpanFmt] = MappingProxyType({})
    by_slots: dict[tuple[int, ...], Mapping[int, _SpanFmt]] = {}
    for present_seqs in set(slots_by_key.values()):
        if not present_seqs:
            by_slots[present_seqs] = empty_table
            continue
        is_contig = present_seqs == tuple(range(len(present_seqs)))
        pmask = (1 << len(present_seqs)) - 1 if is_contig else sum(1 << s for s in present_seqs)
        by_masked: dict[int, _SpanFmt] = {0: _EMPTY_SPAN_FMT}
        table: dict[int, _SpanFmt] = {}
        for sp in spans:
            m = sp.mask & pmask
            if (fmt := by_masked.get(m)) is None:
                fmt = by_masked[m] = (
                    _format_masked_contiguous(m, seq_to_label)
                    if is_contig
                    else _format_masked_slots(m, present_seqs, seq_to_label)
                )
            table[sp.span_id] = fmt
        by_slots[present_seqs] = MappingProxyType(table)

    return MappingProxyType({k: by_slots[slots] for k, slots in slots_by_key.items()})


class SqliteConnectionPool(CloseableMixin):
    def __init__(self, sqlite_path: str | Path) -> None:
        self.path = Path(sqlite_path).resolve()
        self._local, self._lock, self._closed = _ConnLocal(), threading.Lock(), False
        self._entries: weakref.WeakSet[_ThreadConn] = weakref.WeakSet()
        mp = MappingProxyType
        try:
            with self.acquire() as c:
                q_ver = (
                    "SELECT seq_idx, code, label, channel, has_textmap, has_readable, has_subtitle "
                    "FROM versions ORDER BY seq_idx"
                )
                vers = tuple(
                    bm.VersionRow(
                        seq_idx=int(si),
                        code=int(cd),
                        label=str(lb),
                        channel=cast("Channel", str(ch)),
                        has_textmap=bool(tm),
                        has_readable=bool(rd),
                        has_subtitle=bool(sb),
                    )
                    for si, cd, lb, ch, tm, rd, sb in c.execute(q_ver)
                )
                self.versions = vers
                self.seq_to_label: Mapping[int, str] = mp({v.seq_idx: v.label for v in vers})
                self.label_to_seq: Mapping[str, int] = mp({v.label: v.seq_idx for v in vers})
                self.code_to_seq: Mapping[int, int] = mp({v.code: v.seq_idx for v in vers})
                self.version_labels: Mapping[int, str] = mp({v.code: v.label for v in vers})
                has_beta_ver = any(v.channel == "BETA" for v in vers)
                eff_rel: list[int | None] = []
                eff_beta: list[int | None] = []
                for attr in _SOURCE_HAS_ATTRS:
                    r_seq = next(
                        (
                            v.seq_idx
                            for v in reversed(vers)
                            if v.channel == "REL" and getattr(v, attr)
                        ),
                        None,
                    )
                    b_seq = (
                        next(
                            (
                                v.seq_idx
                                for v in reversed(vers)
                                if v.channel == "BETA" and getattr(v, attr)
                            ),
                            r_seq,
                        )
                        if has_beta_ver
                        else None
                    )
                    eff_rel.append(r_seq)
                    eff_beta.append(b_seq)
                self.effective_latest_rel_seq: tuple[int | None, int | None, int | None] = (
                    eff_rel[0],
                    eff_rel[1],
                    eff_rel[2],
                )
                self.effective_latest_beta_seq: tuple[int | None, int | None, int | None] = (
                    eff_beta[0],
                    eff_beta[1],
                    eff_beta[2],
                )
                q_rt = "SELECT talk_role_type_id, name FROM talk_role_types"
                self.talk_role_types: Mapping[int, str] = mp(
                    {int(k): str(v) for k, v in c.execute(q_rt)}
                )
                q_sp = (
                    "SELECT span_id, first_seen_seq, last_seen_seq, last_seen_rel_seq, "
                    "has_rel, in_latest_rel_mask, in_latest_beta_mask, mask_blob "
                    "FROM version_spans ORDER BY span_id"
                )
                span_list = tuple(
                    bm.SpanInfo(
                        span_id=int(sid),
                        mask=bm.decode_version_mask(bytes(blob)),
                        first_seen_seq=int(fs),
                        last_seen_seq=int(ls),
                        last_seen_rel_seq=int(lsr),
                        has_rel=bool(hr),
                        in_latest_rel_mask=int(irm),
                        in_latest_beta_mask=int(ibm),
                    )
                    for sid, fs, ls, lsr, hr, irm, ibm, blob in c.execute(q_sp)
                )
                self._span_list = span_list
                self.span_entries: Mapping[int, bm.SpanInfo] = mp(
                    {sp.span_id: sp for sp in span_list}
                )
                self._span_formats = _build_span_formats(span_list, vers, self.seq_to_label)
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

    def effective_latest_seq(self, channel: Channel, text_source: TextSource | int) -> int | None:
        sc = text_source if isinstance(text_source, int) else bm.TEXT_SOURCE_TO_CODE[text_source]
        return (
            self.effective_latest_beta_seq[sc]
            if channel == "BETA"
            else self.effective_latest_rel_seq[sc]
        )

    def source_latest_groups(
        self, channel: Channel, text_sources: Sequence[TextSource] = ()
    ) -> tuple[tuple[int | None, tuple[TextSource, ...]], ...]:
        srcs = tuple(dict.fromkeys(text_sources)) if text_sources else TEXT_SOURCES
        eff = self.effective_latest_beta_seq if channel == "BETA" else self.effective_latest_rel_seq
        grouped: dict[int | None, list[TextSource]] = {}
        for src in srcs:
            grouped.setdefault(eff[bm.TEXT_SOURCE_TO_CODE[src]], []).append(src)
        return tuple((seq, tuple(items)) for seq, items in grouped.items())

    def format_span(
        self,
        span_id: int,
        channel: Channel,
        text_source: TextSource | int | None = None,
    ) -> _SpanFmt:
        return self._span_formats[(channel, _src_code(text_source))].get(span_id, _EMPTY_SPAN_FMT)

    def span_ranges(
        self,
        span_id: int,
        channel: Channel,
        text_source: TextSource | int | None = None,
    ) -> tuple[tuple[int, int], ...]:
        return self.format_span(span_id, channel, text_source)[0]

    def span_label(
        self,
        span_id: int,
        channel: Channel,
        text_source: TextSource | int | None = None,
    ) -> str:
        return self.format_span(span_id, channel, text_source)[1]

    def span_ids_matching(
        self,
        *,
        channel: Channel,
        text_source: TextSource | int | None = None,
        require_in_latest: bool = False,
        exclude_in_latest: bool = False,
        as_of_seq: int | None = None,
        first_seen_min_seq: int | None = None,
        first_seen_max_seq: int | None = None,
        last_seen_min_seq: int | None = None,
        last_seen_max_seq: int | None = None,
    ) -> tuple[int, ...]:
        if require_in_latest and exclude_in_latest:
            return ()
        if (
            first_seen_min_seq is not None
            and first_seen_max_seq is not None
            and first_seen_min_seq > first_seen_max_seq
        ):
            return ()
        if (
            last_seen_min_seq is not None
            and last_seen_max_seq is not None
            and last_seen_min_seq > last_seen_max_seq
        ):
            return ()
        as_of_bit = 0
        if as_of_seq is not None:
            if as_of_seq < 0:
                return ()
            as_of_bit = 1 << as_of_seq
        is_rel = channel == "REL"
        sc = _src_code(text_source)
        src_bit = (1 << sc) if sc is not None else 0
        out: list[int] = []
        append = out.append
        for sp in self._span_list:
            if is_rel and not sp.has_rel:
                continue
            if as_of_bit and not (sp.mask & as_of_bit):
                continue
            if require_in_latest or exclude_in_latest:
                lm = sp.in_latest_rel_mask if is_rel else sp.in_latest_beta_mask
                in_lat = bool(lm & src_bit) if src_bit else bool(lm)
                if require_in_latest and not in_lat:
                    continue
                if exclude_in_latest and in_lat:
                    continue
            if first_seen_min_seq is not None and sp.first_seen_seq < first_seen_min_seq:
                continue
            if first_seen_max_seq is not None and sp.first_seen_seq > first_seen_max_seq:
                continue
            if last_seen_min_seq is not None or last_seen_max_seq is not None:
                ls = sp.last_seen_rel_seq if is_rel else sp.last_seen_seq
                if last_seen_min_seq is not None and ls < last_seen_min_seq:
                    continue
                if last_seen_max_seq is not None and ls > last_seen_max_seq:
                    continue
            append(sp.span_id)
        return tuple(out)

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
