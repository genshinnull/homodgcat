from __future__ import annotations

import re
import sqlite3
import threading
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from itertools import accumulate

import msgspec

from homodgcat.bundle import models as bm
from homodgcat.bundle.connection import SqliteConnectionPool
from homodgcat.core import excel_localize as exl
from homodgcat.core import types as ct
from homodgcat.core.diff import DiffDeleteBlock, DiffEqualBlock, DiffInsertBlock, DiffReplaceBlock
from homodgcat.core.tokenize import MAX_SEARCH_QUERY_CHARS
from homodgcat.core.types import ChangeKind, Channel, ExcelChangeKind, ExcelSearchScope, Locale
from homodgcat.core.version import format_version
from homodgcat.query import _sql as sq
from homodgcat.query import models as m
from homodgcat.query._sql import (
    as_int,
    conv,
    convert_rows,
    iter_chunked,
    query_dicts,
    query_structs,
)
from homodgcat.query.autocomplete import autocomplete_excel_files
from homodgcat.query.text import TextService

_MAX_RECORDS_LIMIT, _MIN_RAW_CHARS, _DEF_MAX_RAW = 100, 2, 1_000
_IDX_SEG_RE = re.compile(r"\[\d+\]")
_CACHE_ENTRIES, _CACHE_BYTES = 32, 64 * 1024 * 1024

type _Conn = sqlite3.Connection
type _Row = dict[str, object]
type _TM = dict[str, tuple[int, str]]
type _LH = list[tuple[int, str]]
type _DFSec = exl.ExcelDiffFieldSecondary
type _Spec = tuple[int, str | None, int, int, list[str], int, list[m.ExcelRecordMatchedLine]]


class _ExcelIdx(msgspec.Struct, frozen=True):
    raw_bytes: bytes
    est_bytes: int
    line_hashes: _LH
    total_lines: int
    total_records: int
    spans: list[tuple[int, int]]
    span_starts: list[int]
    byte_spans: list[tuple[int, int]]
    id_field: str | None
    record_ids: list[str | None]
    rid_to_idx: dict[str, int]
    field_counts: list[int]
    loc_indices: list[int]


class _IdxCache:
    __slots__ = ("_d", "_lock", "_tot")

    def __init__(self) -> None:
        self._d: OrderedDict[tuple[Channel, str], _ExcelIdx] = OrderedDict()
        self._lock, self._tot = threading.Lock(), 0

    def get(self, k: tuple[Channel, str]) -> _ExcelIdx | None:
        with self._lock:
            if (e := self._d.get(k)) is not None:
                self._d.move_to_end(k)
            return e

    def put(self, k: tuple[Channel, str], e: _ExcelIdx) -> None:
        if e.est_bytes > _CACHE_BYTES:
            return
        with self._lock:
            if (old := self._d.pop(k, None)) is not None:
                self._tot -= old.est_bytes
            self._d[k] = e
            self._tot += e.est_bytes
            while self._d and (len(self._d) > _CACHE_ENTRIES or self._tot > _CACHE_BYTES):
                self._tot -= self._d.popitem(last=False)[1].est_bytes

    def clear(self) -> None:
        with self._lock:
            self._d.clear()
            self._tot = 0


def _build_idx(raw: bytes, lhs: _LH) -> _ExcelIdx:
    lns_e = raw.decode("utf-8").splitlines(keepends=True)
    offs = [0, *accumulate(len(ln.encode("utf-8")) for ln in lns_e)]
    lines = [ln.rstrip("\r\n") for ln in lns_e]
    dod = exl.is_canonical_dict_of_dicts(lines)
    spans = exl.find_top_level_record_spans(lines, is_dict_of_dicts=dod)
    n, starts = len(spans), [s[0] for s in spans]
    bspans = [(offs[s - 1], offs[e]) for s, e in spans]
    roots = exl.extract_hash_root_fields(lines, lhs)
    id_f, rids, fcnts = exl.resolve_record_ids(msgspec.json.decode(raw), hash_roots=roots)
    rids.extend([None] * max(0, n - len(rids)))
    fcnts.extend([0] * max(0, n - len(fcnts)))
    imap: dict[str, int] = {}
    for i, r in enumerate(rids[:n]):
        if r is not None:
            imap.setdefault(r, i)
    lset: set[int] = set()
    for ln, _ in lhs if spans else ():
        ri = bisect_right(starts, ln) - 1
        if 0 <= ri < n and spans[ri][0] <= ln <= spans[ri][1]:
            lset.add(ri)
    est, sl = len(raw) + n * 384 + len(lhs) * 128, sorted(lset)
    return _ExcelIdx(
        raw, est, lhs, len(lines), n, spans, starts, bspans, id_f, rids, imap, fcnts, sl
    )


def _as_bytes(v: object) -> bytes:
    return bytes(v) if isinstance(v, (bytes, bytearray)) else b""


def _diff_counts(r: Mapping[str, object]) -> m.ExcelDiffCounts | None:
    return None if r["change_kind"] is None else conv(m.ExcelDiffCounts, r)


def _slice_lhs(lhs: Sequence[tuple[int, str]], s: int, e: int) -> _LH:
    if not lhs or s > e:
        return []
    return list(lhs[bisect_left(lhs, (s, "")) : bisect_left(lhs, (e + 1, ""))])


def _lookup_tm(
    conn: _Conn, keys: Sequence[str], ch: Channel, loc: Locale, sec: Locale | None = None
) -> tuple[_TM, _TM]:
    if not keys:
        return {}, {}
    lc, lcond = bm.LOCALE_TO_CODE[loc], "AND r.locale IN (?, ?) " if sec else "AND r.locale = ? "
    sql = (
        "SELECT r.locale, r.text_key, d.doc_id, d.text FROM text_records r "
        "JOIN distinct_texts d ON d.doc_id = r.doc_id "
        f"WHERE r.text_source = {bm.TEXT_SOURCE_TEXTMAP} AND r.text_key IN ({{ph}}) "
        f"{lcond}AND r.in_latest_{ch.lower()} = 1"
    )
    sfx: tuple[object, ...] = (lc, bm.LOCALE_TO_CODE[sec]) if sec else (lc,)
    pri, secm = dict[str, tuple[int, str]](), dict[str, tuple[int, str]]()
    for rl, k, did, txt in iter_chunked(conn, sql, list(keys), sfx=sfx):
        (pri if as_int(rl) == lc else secm)[str(k)] = (as_int(did), str(txt))
    return pri, secm


def _tm_dict(ln: int, tk: str, pm: _TM, sm: _TM, fld: str | None = None) -> _Row:
    p, s = pm.get(tk), sm.get(tk)
    d: _Row = {"line": ln, "text_key": tk}
    d["doc_id"], d["text"] = (p[0] if p else None), (p[1] if p else None)
    d["secondary_doc_id"], d["secondary_text"] = (s[0] if s else None), (s[1] if s else None)
    if fld is not None:
        d["field"] = fld
    return d


def _fkey(f: exl.ExcelDiffField) -> str:
    return f.new_text_key if isinstance(f, exl.ModifiedExcelField) else f.text_key


def _sec_entry(f: exl.ExcelDiffField) -> tuple[str, object, _DFSec]:
    if isinstance(f, exl.ModifiedExcelField):
        return "m", (f.old_text_key, f.new_text_key), exl.ModifiedExcelFieldSecondary(diff=f.diff)
    if isinstance(f, exl.AddedExcelField):
        return "a", f.text_key, exl.AddedExcelFieldSecondary(text=f.text)
    if isinstance(f, exl.RemovedExcelField):
        return "r", f.text_key, exl.RemovedExcelFieldSecondary(text=f.text)
    return "u", f.text_key, exl.UnchangedExcelFieldSecondary(text=f.text)


def _hyd_diff_sec(
    conn: _Conn,
    ch: Channel,
    sec: Locale,
    id_f: str | None,
    sblob: exl.ExcelDiffBlob | None,
    recs: list[exl.ExcelDiffRecord],
) -> list[exl.ExcelDiffRecord]:
    if not recs:
        return recs
    aligned = sblob is not None and sblob.id_field == id_f
    srids, by_slot = set[str](), dict[tuple[str, str], _DFSec]()
    idx: dict[tuple[str, object], _DFSec] = {}
    for rec in sblob.records if sblob else ():
        if aligned and rec.record_id is not None:
            srids.add(rec.record_id)
        for f in rec.fields:
            tag, key, sv = _sec_entry(f)
            idx.setdefault((tag, key), sv)
            if aligned and rec.record_id is not None:
                by_slot.setdefault((rec.record_id, f.field), sv)

    def _match(aid: str | None, f: exl.ExcelDiffField) -> _DFSec | None:
        if aid is not None:
            return by_slot.get((aid, f.field))
        k = _fkey(f)
        if isinstance(f, exl.ModifiedExcelField):
            if (h := idx.get(("m", (f.old_text_key, k)))) is not None:
                return h
            return (
                None
                if f.old_text_key != k
                else (idx.get(("u", k)) or idx.get(("a", k)) or idx.get(("r", k)))
            )
        if isinstance(f, exl.RemovedExcelField):
            return idx.get(("r", k))
        if isinstance(f, exl.AddedExcelField):
            return idx.get(("a", k)) or idx.get(("u", k))
        return idx.get(("u", k)) or idx.get(("a", k)) or idx.get(("m", (k, k)))

    staged: list[tuple[exl.ExcelDiffRecord, bool, list[_DFSec | None]]] = []
    fb_ks: list[str] = []
    for rec in recs:
        aid = rec.record_id if aligned else None
        no_fb = (aid is not None and aid in srids) or rec.change_kind == "removed"
        ms: list[_DFSec | None] = []
        for f in rec.fields:
            if (sv := _match(aid, f)) is None and not no_fb:
                fb_ks.append(_fkey(f))
            ms.append(sv)
        staged.append((rec, no_fb, ms))
    fb_m, _ = _lookup_tm(conn, fb_ks, ch, sec)
    out: list[exl.ExcelDiffRecord] = []
    for rec, no_fb, ms in staged:
        flds: list[exl.ExcelDiffField] = []
        for f, cur in zip(rec.fields, ms, strict=True):
            sv_out = cur
            if sv_out is None and not no_fb and (fe := fb_m.get(_fkey(f))) is not None:
                sv_out = exl.UnchangedExcelFieldSecondary(text=fe[1])
            flds.append(msgspec.structs.replace(f, secondary=sv_out) if sv_out is not None else f)
        out.append(msgspec.structs.replace(rec, fields=flds))
    return out


def _norm_rid(rid: str | None) -> str | None:
    return (c or None) if rid is not None and (c := rid.strip().removeprefix("#").strip()) else None


def _val_pos(val: int | None, name: str) -> None:
    if val is not None and val < 1:
        raise ValueError(f"{name} must be >= 1")


def _clean_q(query: str | None, min_len: int = 0) -> str | None:
    cq = query.strip() if query is not None and query.strip() else None
    if cq is not None:
        if len(cq) > MAX_SEARCH_QUERY_CHARS:
            raise ValueError(f"query cannot exceed {MAX_SEARCH_QUERY_CHARS} characters")
        if min_len and len(cq) < min_len:
            raise ValueError(f"Raw JSON search requires at least {min_len} characters")
    return cq


def _win(
    tot: int, sl: int | None, al: int | None, lim: int | None
) -> tuple[int, int, bool, int | None]:
    if tot == 0:
        return 1, 0, False, None
    if lim == 0:
        a = sl if sl is not None else al
        s = 1 if a is None else min(a, tot)
        return s, s - 1, True, None
    cl = min(al, tot) if al is not None else None
    if sl is not None:
        s = min(sl, tot)
        e = tot if lim is None else min(tot, s + lim - 1)
        hl = cl if cl is not None and s <= cl <= e else None
    elif lim is None:
        s, e, hl = 1, tot, cl
    elif cl is not None:
        e = min(tot, max(1, cl - lim // 2) + lim - 1)
        s, hl = max(1, e - lim + 1), cl
    else:
        s, e, hl = 1, min(tot, lim), None
    return s, e, s > 1 or e < tot, hl


def _blk_has(bs: Sequence[object], ndl: str) -> bool:
    for b in bs:
        if isinstance(b, (DiffEqualBlock, DiffInsertBlock, DiffDeleteBlock)):
            txt = b.text
        elif isinstance(b, DiffReplaceBlock):
            txt = "".join(s.text for s in b.segments)
        else:
            continue
        if ndl in txt.casefold():
            return True
    return False


def _rec_has_q(rec: exl.ExcelDiffRecord, ndl: str) -> bool:
    if rec.record_id is not None and ndl.removeprefix("#") in rec.record_id.casefold():
        return True
    for f in rec.fields:
        if ndl in f.field.casefold():
            return True
        if isinstance(f, exl.ModifiedExcelField):
            if (
                ndl in f.old_text_key.casefold()
                or ndl in f.new_text_key.casefold()
                or _blk_has(f.diff, ndl)
            ):
                return True
        elif ndl in f.text_key.casefold() or ndl in f.text.casefold():
            return True
        if (s := f.secondary) is not None:
            is_m = isinstance(s, exl.ModifiedExcelFieldSecondary)
            if _blk_has(s.diff, ndl) if is_m else ndl in s.text.casefold():
                return True
    return False


def _has_fld(rec: exl.ExcelDiffRecord, cf: str) -> bool:
    return any(
        not isinstance(f, exl.UnchangedExcelField)
        and (f.field == cf or _IDX_SEG_RE.sub("", f.field) == cf)
        for f in rec.fields
    )


def _rid_from_obj(obj: object, id_f: str | None) -> str | None:
    if id_f is None or not isinstance(obj, dict):
        return None
    ps: list[str] = []
    for c in id_f.split(", "):
        v = obj.get(c)
        if type(v) is int or (isinstance(v, str) and v):
            ps.append(str(v))
        else:
            return None
    return ", ".join(ps)


def _sample_id_f(raw: bytes, lhs: _LH, is_dod: bool) -> str | None:
    if is_dod or not raw.startswith(b"["):
        return None
    smp = raw
    if len(raw) > 1_048_576:
        pos, cut = 0, -1
        for _ in range(256):
            if (f := raw.find(b"\n  },", pos)) == -1:
                break
            cut, pos = f + 4, f + 5
        if cut > 0:
            smp = raw[:cut] + b"\n]"
    try:
        pay = msgspec.json.decode(smp)
    except msgspec.DecodeError:
        return None
    roots = exl.extract_hash_root_fields(smp.decode("utf-8").splitlines(), lhs)
    return exl.resolve_record_ids(pay, hash_roots=roots)[0]


def _is_raw_dod(raw: bytes) -> bool:
    if not raw.startswith(b"{\n") or (nl := raw.find(b"\n", 2)) == -1:
        return False
    ln2 = raw[2:nl]
    return ln2.startswith(b'  "') and ln2.endswith((b": {", b": {}", b": {},"))


class ExcelService:
    def __init__(
        self,
        db_conn: SqliteConnectionPool,
        manifest: bm.Manifest,
        text_service: TextService | None = None,
        limits: m.QueryLimits = sq.DEFAULT_QUERY_LIMITS,
    ) -> None:
        self._db_conn, self._manifest, self._limits = db_conn, manifest, limits
        self._has_beta, self._vlabels = manifest.latest_beta is not None, db_conn.version_labels
        self._text_service, self._cache = text_service, _IdxCache()

    def clear_cache(self) -> None:
        self._cache.clear()

    def _ver_opt(self, raw: object) -> str | None:
        if raw is None or (c := as_int(raw)) <= 0:
            return None
        return self._vlabels.get(c) or format_version(c)

    def _val(self, ch: Channel, loc: Locale) -> tuple[str | None, str | None]:
        sq.validate_channel(ch, has_beta=self._has_beta)
        sq.validate_locale(loc)
        return sq.manifest_versions(self._manifest, ch)

    def _fetch_row(
        self, conn: _Conn, norm: str, ch: Channel, cols: str, loc: Locale | None = None
    ) -> _Row:
        cj = (
            " LEFT JOIN excel_changelogs ec ON ec.filename = ef.filename "
            "AND ec.channel = ? AND ec.locale = ?"
            if loc
            else ""
        )
        p: tuple[object, ...] = (ch, bm.LOCALE_TO_CODE[loc], norm, ch) if loc else (norm, ch)
        sql = (
            f"SELECT {cols} FROM excel_files ef "
            f"JOIN excel_file_contents efc ON efc.file_id = ef.file_id{cj} "
            "WHERE ef.filename = ? AND efc.channel = ?"
        )
        if not (rows := query_dicts(conn, sql, p)):
            raise KeyError(f"Excel file not found: {norm!r} (channel={ch})")
        return rows[0]

    def _load_meta(
        self, conn: _Conn, norm: str, ch: Channel, loc: Locale, blob: bool = True, extra: str = ""
    ) -> tuple[_Row, _ExcelIdx | None, bytes, _LH]:
        cs, cached = ch.lower(), (self._cache.get((ch, norm)) if blob else None)
        bc = "" if not blob or cached else "efc.content_zstd, efc.line_hashes_zstd, "
        cols = (
            f"ef.first_seen_code, ef.line_count_{cs} AS total_lines, "
            f"ef.hash_count_{cs} AS hash_count, ef.record_count_{cs} AS record_count, "
            f"ef.byte_size_{cs} AS byte_size, {bc}ec.change_kind, "
            f"ec.added_records, ec.removed_records, ec.modified_records{extra}"
        )
        r = self._fetch_row(conn, norm, ch, cols, loc)
        r["filename"], r["channel"], r["locale"] = norm, ch, loc
        r["first_seen"], r["diff"] = self._ver_opt(r["first_seen_code"]), _diff_counts(r)
        if not blob:
            return r, None, b"", []
        if cached:
            return r, cached, cached.raw_bytes, cached.line_hashes
        raw = exl.decompress_excel_bytes(_as_bytes(r["content_zstd"]))
        return r, None, raw, exl.decode_line_hashes(_as_bytes(r["line_hashes_zstd"]))

    def _get_idx(self, ch: Channel, norm: str, raw: bytes, lhs: _LH) -> _ExcelIdx:
        if (hit := self._cache.get((ch, norm))) is not None:
            return hit
        idx = _build_idx(raw, lhs)
        self._cache.put((ch, norm), idx)
        return idx

    def _find_rid(self, ri: _ExcelIdx, rid: str, norm: str, ch: Channel) -> int:
        if (ti := ri.rid_to_idx.get(rid)) is None:
            raise KeyError(f"Record {rid!r} not found in {norm!r} (channel={ch})")
        return ti

    def list_files(
        self, *, channel: Channel = "REL", locale: Locale = "CHS"
    ) -> m.ExcelFileListResponse:
        self._val(channel, locale)
        cs = channel.lower()
        sql = (
            f"SELECT ef.filename, ef.in_rel, ef.in_beta, ef.first_seen_code, "
            f"ef.line_count_{cs} AS line_count, ef.hash_count_{cs} AS hash_count, "
            f"ef.record_count_{cs} AS record_count, ef.byte_size_{cs} AS byte_size, "
            "ec.change_kind, ec.added_records, ec.removed_records, ec.modified_records "
            "FROM excel_files ef LEFT JOIN excel_changelogs ec ON ec.filename = ef.filename "
            f"AND ec.channel = ? AND ec.locale = ? WHERE ef.in_{cs} = 1 ORDER BY ef.filename ASC"
        )
        with self._db_conn.acquire() as conn:
            rows = query_dicts(conn, sql, (channel, bm.LOCALE_TO_CODE[locale]))
        for r in rows:
            r["first_seen"], r["diff"] = self._ver_opt(r["first_seen_code"]), _diff_counts(r)
        files = convert_rows(m.ExcelFileSummary, rows)
        return m.ExcelFileListResponse(channel=channel, locale=locale, files=files)

    def get_file(
        self,
        filename: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        around_line: int | None = None,
        start_line: int | None = None,
        limit: int | msgspec.UnsetType | None = msgspec.UNSET,
        secondary_locale: Locale | None = None,
        align_records: bool = False,
        record_id: str | None = None,
    ) -> m.ExcelFileResponse:
        self._val(channel, locale)
        sec = sq.validate_secondary_locale(secondary_locale, locale)
        _val_pos(around_line, "around_line")
        _val_pos(start_line, "start_line")
        rid, ml = _norm_rid(record_id), self._limits.max_excel_limit
        dwin = 500 if ml is None else min(500, ml)
        auto = limit is msgspec.UNSET and start_line is None
        elim: int | None = None if auto else (dwin if limit is msgspec.UNSET else limit)
        if not auto:
            sq.validate_bound(elim, ml)
        norm, meta_only = ct.normalize_excel_name(filename), not auto and elim == 0
        with self._db_conn.acquire() as conn:
            row, cached, raw, lhs = self._load_meta(conn, norm, channel, locale, not meta_only)
            rcnt, bsz = as_int(row["record_count"]), as_int(row["byte_size"])
            id_f, wlns, anns = None, list[str](), list[m.ExcelLineAnnotation]()
            if meta_only:
                tot = as_int(row["total_lines"])
                sln, eln, isw, hln = _win(tot, start_line, around_line, 0)
            else:
                bsz, alns = bsz or len(raw), raw.decode("utf-8").splitlines()
                tot, spans, eff = len(alns), (cached.spans if cached else None), around_line
                if rid is not None:
                    ri = self._get_idx(channel, norm, raw, lhs)
                    id_f, spans = ri.id_field, ri.spans
                    eff = spans[self._find_rid(ri, rid, norm, channel)][0]
                if auto and tot > self._limits.excel_full_threshold:
                    wlim: int | None = ml if align_records and ml is not None else dwin
                else:
                    wlim = None if auto else elim
                sln, eln, isw, hln = _win(tot, start_line, eff, wlim)
                do_align = align_records and isw and sln <= eln
                if do_align or rcnt == 0:
                    if spans is None:
                        dod = exl.is_canonical_dict_of_dicts(alns)
                        spans = exl.find_top_level_record_spans(alns, is_dict_of_dicts=dod)
                    if do_align:
                        sln, eln = exl.align_line_window_to_records(
                            spans, sln, eln, total_lines=tot
                        )
                        isw = sln > 1 or eln < tot
                        if eff is not None and sln <= (c := min(eff, tot)) <= eln:
                            hln = c
                    rcnt = rcnt or len(spans)
                wlns = alns[sln - 1 : eln] if sln <= eln else []
                if wlns and (wh := _slice_lhs(lhs, sln, eln)):
                    pm, sm = _lookup_tm(conn, [k for _, k in wh], channel, locale, sec)
                    rows_a = [_tm_dict(ln, tk, pm, sm) for ln, tk in wh]
                    anns = convert_rows(m.ExcelLineAnnotation, rows_a)
        row["secondary_locale"], row["total_lines"], row["start_line"] = sec, tot, sln
        row["end_line"], row["is_windowed"], row["highlight_line"] = eln, isw, hln
        row["record_count"], row["byte_size"], row["id_field"] = rcnt, bsz, id_f
        row["content"], row["annotations"] = "\n".join(wlns), anns
        return conv(m.ExcelFileResponse, row)

    def _raw_specs(
        self,
        raw: bytes,
        lhs: _LH,
        cached: _ExcelIdx | None,
        q: str,
        pg: tuple[int, int, int],
        id_f: str | None,
        tot_l: int,
        tot_r: int,
    ) -> tuple[list[_Spec], str | None, int, bool, int, int]:
        page, lim, max_m = pg
        dod, is_l = _is_raw_dod(raw), raw.startswith(b"[")
        if id_f is None and not dod:
            id_f = cached.id_field if cached else _sample_id_f(raw, lhs, dod)
        ms, cap = exl.search_raw_excel_records(raw, q, is_dict_of_dicts=dod, max_matches=max_m)
        off, specs, po, pl, pe, pc, rlen = (page - 1) * lim, list[_Spec](), 0, 1, 0, 0, len(raw)
        for rs, re_, snips in ms[off : off + lim]:
            sln = pl + raw.count(b"\n", po, rs)
            if is_l:
                ce = min(rlen, rs + 3)
                ridx = max(1, pc + raw.count(b"\n  {", pe, ce))
                pc, pe = ridx, ce
            else:
                ridx = off + len(specs) + 1
            po, pl, sl = rs, sln, raw[rs:re_]
            rlns = sl.decode("utf-8").splitlines()
            eln, robj, rid, nf = sln + max(0, len(rlns) - 1), sl.rstrip(b","), None, 0
            if (
                dod
                and rlns
                and (s := rlns[0].strip()).startswith('"')
                and (sep := s.find('": ', 1)) != -1
            ):
                rid = s[1:sep]
            dsrc = robj[bp:] if dod and (bp := robj.find(b"{")) != -1 else (None if dod else robj)
            if dsrc is not None:
                try:
                    if isinstance(p := msgspec.json.decode(dsrc), dict):
                        nf, rid = len(p), (rid if dod else _rid_from_obj(p, id_f))
                except msgspec.DecodeError:
                    pass
            mlns = [
                m.ExcelRecordMatchedLine(line=sln + raw.count(b"\n", rs, so), content=st.strip())
                for so, st in snips
            ]
            specs.append((ridx, rid, sln, eln, rlns, nf, mlns))
        tot_l = tot_l or (raw.count(b"\n") + 1)
        if tot_r == 0:
            alns = [] if is_l else raw.decode("utf-8").splitlines()
            tot_r = (
                raw.count(b"\n  {")
                if is_l
                else len(exl.find_top_level_record_spans(alns, is_dict_of_dicts=dod))
            )
        return specs, id_f, len(ms), cap, tot_l, tot_r

    def get_records(
        self,
        filename: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        secondary_locale: Locale | None = None,
        query: str | None = None,
        scope: ExcelSearchScope = "text",
        around_line: int | None = None,
        record_id: str | None = None,
        page: int = 1,
        limit: int = 25,
        max_raw_matches: int = _DEF_MAX_RAW,
    ) -> m.ExcelRecordsResponse:
        self._val(channel, locale)
        sec = sq.validate_secondary_locale(secondary_locale, locale)
        if scope not in ("text", "raw"):
            raise ValueError(f"Invalid Excel search scope: {scope!r}")
        _val_pos(page, "page")
        _val_pos(around_line, "around_line")
        if not 1 <= limit <= _MAX_RECORDS_LIMIT:
            raise ValueError(f"limit must be between 1 and {_MAX_RECORDS_LIMIT}")
        cq = _clean_q(query, _MIN_RAW_CHARS if scope == "raw" else 0)
        crid, norm = _norm_rid(record_id), ct.normalize_excel_name(filename)
        with self._db_conn.acquire() as conn:
            row, cached, raw, lhs = self._load_meta(
                conn, norm, channel, locale, True, ", ec.diff_zstd"
            )
        tsc, tcap = dict[str, float](), False
        if cq is not None and scope == "text" and (ts := self._text_service) is not None:
            tsc, tcap = ts.find_excel_matching_keys(
                norm,
                cq,
                channel=channel,
                locale=locale,
                secondary_locale=sec,
                max_docs=max_raw_matches,
            )
        tot_l, tot_r = as_int(row["total_lines"]), as_int(row["record_count"])
        dblob = exl.decode_excel_diff_blob(rd) if (rd := _as_bytes(row["diff_zstd"])) else None
        ch_ln: dict[int, ChangeKind] = {
            r.new_line: r.change_kind
            for r in (dblob.records if dblob else ())
            if r.new_line is not None and r.change_kind != "removed"
        }
        id_f, rpage, hri, hln = (dblob.id_field if dblob else None), page, None, None
        if cq is not None and scope == "raw":
            pg = (rpage, limit, max_raw_matches)
            specs, id_f, mtot, mcap, tot_l, tot_r = self._raw_specs(
                raw, lhs, cached, cq, pg, id_f, tot_l, tot_r
            )
        else:
            ri = cached or self._get_idx(channel, norm, raw, lhs)
            tot_l, tot_r, id_f, mcap = ri.total_lines, ri.total_records, ri.id_field or id_f, False
            spans, starts, rids = ri.spans, ri.span_starts, ri.record_ids
            if cq is not None:
                cid = cq.removeprefix("#")
                ex = [i for i, r in enumerate(rids[:tot_r]) if r == cid]
                seen, scs, mcap = set(ex), dict[int, float](), tcap
                isd = ct.is_ascii_int(cid, allow_negative=True)
                for ln, tk in lhs if spans and (tsc or isd) else ():
                    sc, ek = tsc.get(tk), isd and tk == cid
                    if sc is None and not ek:
                        continue
                    ri_ = bisect_right(starts, ln) - 1
                    if not (0 <= ri_ < tot_r and spans[ri_][0] <= ln <= spans[ri_][1]):
                        continue
                    if ek and ri_ not in seen:
                        seen.add(ri_)
                        ex.append(ri_)
                    elif sc is not None and ri_ not in seen and sc > scs.get(ri_, float("-inf")):
                        scs[ri_] = sc
                mt = ex + [i for i, _ in sorted(scs.items(), key=lambda x: (-x[1], x[0]))]
                mtot, chosen = len(mt), mt[(rpage - 1) * limit : rpage * limit]
            else:
                li, tgt = ri.loc_indices, None
                if crid is not None:
                    tgt = self._find_rid(ri, crid, norm, channel)
                    hri, hln = tgt + 1, spans[tgt][0]
                elif around_line is not None and spans:
                    cl = min(around_line, tot_l)
                    tgt = max(0, min(bisect_right(starts, cl) - 1, tot_r - 1))
                    hri, hln = tgt + 1, cl
                if tgt is not None and not (
                    (pos := bisect_left(li, tgt)) < len(li) and li[pos] == tgt
                ):
                    mtot, rpage, chosen = 1, 1, [tgt]
                else:
                    if tgt is not None:
                        rpage = bisect_left(li, tgt) // limit + 1
                    mtot, chosen = len(li), li[(rpage - 1) * limit : rpage * limit]
            specs = []
            for i in chosen:
                bs, be = ri.byte_spans[i]
                rlns = raw[bs:be].decode("utf-8").splitlines()
                specs.append(
                    (i + 1, rids[i], spans[i][0], spans[i][1], rlns, ri.field_counts[i], [])
                )
        per_lh = [_slice_lhs(lhs, sp[2], sp[3]) for sp in specs]
        all_k = list(dict.fromkeys(tk for rh in per_lh for _, tk in rh))
        pm, sm = dict[str, tuple[int, str]](), dict[str, tuple[int, str]]()
        if all_k:
            with self._db_conn.acquire() as conn:
                pm, sm = _lookup_tm(conn, all_k, channel, locale, sec)
        recs_out: list[m.ExcelRecordView] = []
        for (ridx, rid, sln, eln, rlns, nf, mlns), rh in zip(specs, per_lh, strict=True):
            lp = exl.index_record_line_paths(
                rlns, start_line=sln, target_lines={ln for ln, _ in rh}
            )
            tfs, rts = list[_Row](), set[str]()
            for ln, tk in rh:
                fp = lp.get(ln, f"L{ln}")
                if rt := fp.split(".", 1)[0].split("[", 1)[0]:
                    rts.add(rt)
                tfs.append(_tm_dict(ln, tk, pm, sm, fp))
            tfv = convert_rows(m.ExcelRecordTextField, tfs)
            recs_out.append(
                m.ExcelRecordView(
                    record_index=ridx,
                    record_id=rid,
                    start_line=sln,
                    end_line=eln,
                    other_field_count=max(0, nf - len(rts)),
                    change_kind=ch_ln.get(sln),
                    text_fields=tfv,
                    matched_raw_lines=mlns,
                    raw_json="\n".join(rlns),
                )
            )
        bsz = as_int(row["byte_size"]) or len(raw)
        row["secondary_locale"], row["total_lines"], row["total_records"] = sec, tot_l, tot_r
        row["byte_size"], row["id_field"], row["query"] = bsz, id_f, cq
        row["scope"], row["matched_total"], row["matched_capped"] = scope, mtot, mcap
        row["page"], row["limit"], row["highlight_record_index"] = rpage, limit, hri
        row["highlight_line"], row["records"] = hln, recs_out
        return conv(m.ExcelRecordsResponse, row)

    def changelog(
        self,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        change_kind: ChangeKind | None = None,
    ) -> m.ExcelChangelogResponse:
        fver, tver = self._val(channel, locale)
        if change_kind is not None:
            sq.check_enum(change_kind, sq.CHANGE_KINDS, "change_kind")
        lc = bm.LOCALE_TO_CODE[locale]
        ssql = (
            "SELECT COALESCE(SUM(change_kind = 'added'), 0) AS added_files, "
            "COALESCE(SUM(change_kind = 'modified'), 0) AS modified_files, "
            "COALESCE(SUM(added_records), 0) AS added_records, "
            "COALESCE(SUM(modified_records), 0) AS modified_records, "
            "COALESCE(SUM(removed_records), 0) AS removed_records "
            "FROM excel_changelogs WHERE channel = ? AND locale = ?"
        )
        kc = " AND change_kind = ?" if change_kind else ""
        esql = (
            "SELECT filename, change_kind, added_records, removed_records, modified_records "
            f"FROM excel_changelogs WHERE channel = ? AND locale = ?{kc} "
            "ORDER BY CASE change_kind WHEN 'modified' THEN 0 ELSE 1 END, filename ASC"
        )
        ps: list[object] = [channel, lc] if change_kind is None else [channel, lc, change_kind]
        with self._db_conn.acquire() as conn:
            summ = query_structs(conn, m.ExcelChangelogSummary, ssql, (channel, lc))
            ents = query_structs(conn, m.ExcelChangelogEntry, esql, ps)
        sm = summ[0] if summ else m.ExcelChangelogSummary()
        return m.ExcelChangelogResponse(
            channel=channel,
            locale=locale,
            from_version=fver,
            to_version=tver,
            summary=sm,
            entries=ents,
        )

    def get_diff(
        self,
        filename: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        change_kind: ExcelChangeKind | None = None,
        secondary_locale: Locale | None = None,
        field: str | None = None,
        query: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> m.ExcelDiffResponse:
        fver, tver = self._val(channel, locale)
        sec = sq.validate_secondary_locale(secondary_locale, locale)
        if change_kind is not None:
            sq.check_enum(change_kind, sq.EXCEL_CHANGE_KINDS, "change_kind")
        sq.validate_bound(limit, None)
        sq.validate_bound(offset, None, "offset")
        cf = field.strip() if field is not None and field.strip() else None
        cq, norm, lc = _clean_q(query), ct.normalize_excel_name(filename), bm.LOCALE_TO_CODE[locale]
        lcond = "ec.locale IN (?, ?)" if sec else "ec.locale = ?"
        sql = (
            "SELECT ec.locale, ec.change_kind, ec.added_records, ec.removed_records, "
            "ec.modified_records, ec.diff_zstd, ef.first_seen_code FROM excel_changelogs ec "
            "LEFT JOIN excel_files ef ON ef.filename = ec.filename "
            f"WHERE ec.channel = ? AND ec.filename = ? AND {lcond}"
        )
        p: tuple[object, ...] = (
            (channel, norm, lc, bm.LOCALE_TO_CODE[sec]) if sec else (channel, norm, lc)
        )
        with self._db_conn.acquire() as conn:
            by_l = {as_int(r["locale"]): r for r in query_dicts(conn, sql, p)}
            if (row := by_l.get(lc)) is None:
                raise KeyError(
                    f"Excel diff not found: {norm!r} (channel={channel}, locale={locale})"
                )
            blob = exl.decode_excel_diff_blob(rb) if (rb := _as_bytes(row["diff_zstd"])) else None
            src = blob.records if blob else ()
            recs = [r for r in src if change_kind is None or r.change_kind == change_kind]
            if cf is not None:
                recs = [r for r in recs if _has_fld(r, cf)]
            sr = by_l.get(bm.LOCALE_TO_CODE[sec]) if sec and recs else None
            sblob = (
                exl.decode_excel_diff_blob(sb)
                if sr and (sb := _as_bytes(sr["diff_zstd"]))
                else None
            )
            id_f = blob.id_field if blob else None
            if cq is not None:
                if sec and recs:
                    recs = _hyd_diff_sec(conn, channel, sec, id_f, sblob, recs)
                recs = [r for r in recs if _rec_has_q(r, cq.casefold())]
            tot, recs = len(recs), sq.slice_page(recs, offset, limit)
            if cq is None and sec and recs:
                recs = _hyd_diff_sec(conn, channel, sec, id_f, sblob, recs)
        fs, cnts = self._ver_opt(row["first_seen_code"]), _diff_counts(row)
        row["filename"], row["channel"], row["locale"] = norm, channel, locale
        row["secondary_locale"], row["from_version"], row["to_version"] = sec, fver, tver
        row["first_seen"], row["counts"], row["id_field"] = fs, cnts, id_f
        row["total_records"], row["limit"], row["offset"] = tot, limit, offset
        row["field_summaries"], row["records"] = (blob.field_summaries if blob else []), recs
        return conv(m.ExcelDiffResponse, row)

    def get_raw_content(self, filename: str, *, channel: Channel = "REL") -> tuple[str, bytes]:
        sq.validate_channel(channel, has_beta=self._has_beta)
        norm = ct.normalize_excel_name(filename)
        with self._db_conn.acquire() as conn:
            row = self._fetch_row(conn, norm, channel, "efc.content_zstd")
        return norm, exl.decompress_excel_bytes(_as_bytes(row["content_zstd"]))

    def get_file_annotations(
        self, filename: str, *, channel: Channel = "REL", locale: Locale = "CHS"
    ) -> tuple[str, list[int], list[str], dict[str, str]]:
        self._val(channel, locale)
        norm = ct.normalize_excel_name(filename)
        with self._db_conn.acquire() as conn:
            r = self._fetch_row(conn, norm, channel, "efc.line_hashes_zstd")
            if not (lhs := exl.decode_line_hashes(_as_bytes(r["line_hashes_zstd"]))):
                return norm, [], [], {}
            lns, ks = [ln for ln, _ in lhs], [tk for _, tk in lhs]
            pm, _ = _lookup_tm(conn, ks, channel, locale)
            return norm, lns, ks, {k: v[1] for k, v in pm.items()}

    def autocomplete_files(
        self, query: str, *, channel: Channel = "REL", limit: int | None = 20
    ) -> list[str]:
        ch = sq.validate_channel(channel, has_beta=self._has_beta)
        return autocomplete_excel_files(self._db_conn, self._limits, query, ch, limit)
