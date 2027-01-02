from __future__ import annotations

import re
import sqlite3
import threading
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from itertools import accumulate

import msgspec
from msgspec.structs import replace

from homodgcat.bundle import models as bm
from homodgcat.bundle.connection import SqliteConnectionPool
from homodgcat.core import excel_localize as exl
from homodgcat.core import types as ct
from homodgcat.core.diff import DiffDeleteBlock, DiffEqualBlock, DiffInsertBlock, DiffReplaceBlock
from homodgcat.core.tokenize import MAX_SEARCH_QUERY_CHARS
from homodgcat.core.types import ChangeKind, Channel, ExcelChangeKind, ExcelSearchScope, Locale
from homodgcat.query import _sql as sq
from homodgcat.query import models as m
from homodgcat.query._sql import as_int, conv, convert_rows, iter_chunked, pack, query_dicts, reject
from homodgcat.query.autocomplete import autocomplete_excel_files
from homodgcat.query.text import TextService

_MAX_RECORDS_LIMIT, _MIN_RAW_CHARS, _DEF_MAX_RAW = 100, 2, 1_000
_IDX_SEG_RE = re.compile(r"\[\d+\]")
_CACHE_ENTRIES, _CACHE_BYTES = 32, 64 * 1024 * 1024
_J_EC = (
    "LEFT JOIN excel_changelogs ec "
    "ON ec.filename = ef.filename AND ec.channel = ? AND ec.locale = ?"
)
_EC_COLS = "ec.change_kind, ec.added_records, ec.removed_records, ec.modified_records"
_TXT_BLKS = (DiffEqualBlock, DiffInsertBlock, DiffDeleteBlock)
_CL_SUM_SQL = """SELECT COALESCE(SUM(change_kind = 'added'), 0) AS added_files,
COALESCE(SUM(change_kind = 'modified'), 0) AS modified_files,
COALESCE(SUM(added_records), 0) AS added_records,
COALESCE(SUM(modified_records), 0) AS modified_records,
COALESCE(SUM(removed_records), 0) AS removed_records
FROM excel_changelogs WHERE channel = ? AND locale = ?"""

type _Conn = sqlite3.Connection
type _Row = dict[str, object]
type _TM = dict[str, tuple[int, str, int]]
type _LH = list[tuple[int, str]]
type _DFSec = exl.ExcelDiffFieldSecondary
type _DFRecs = list[exl.ExcelDiffRecord]
type _OptBlob = exl.ExcelDiffBlob | None
type _Spec = tuple[int, str | None, int, int, list[str], int, list[m.ExcelRecordMatchedLine]]
type _OptLoc = Locale | None
type _OptStr = str | None
type _OptInt = int | None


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


def _ef_cols(cs: str, ln_al: str) -> str:
    return (
        f"ef.span_id, ef.line_count_{cs} AS {ln_al}, ef.hash_count_{cs} AS hash_count, "
        f"ef.record_count_{cs} AS record_count, ef.byte_size_{cs} AS byte_size"
    )


def _rec_at(spans: list[tuple[int, int]], starts: list[int], ln: int) -> _OptInt:
    ri = bisect_right(starts, ln) - 1
    return ri if 0 <= ri < len(spans) and spans[ri][0] <= ln <= spans[ri][1] else None


def _as_bytes(v: object) -> bytes:
    return bytes(v) if isinstance(v, (bytes, bytearray)) else b""


def _diff_counts(r: Mapping[str, object]) -> m.ExcelDiffCounts | None:
    return None if r["change_kind"] is None else conv(m.ExcelDiffCounts, r)


def _slice_lhs(lhs: Sequence[tuple[int, str]], s: int, e: int) -> _LH:
    if not lhs or s > e:
        return []
    return list(lhs[bisect_left(lhs, (s, "")) : bisect_left(lhs, (e + 1, ""))])


def _lookup_tm(
    conn: _Conn, keys: Sequence[str], ch: Channel, loc: Locale, sec: _OptLoc = None
) -> tuple[_TM, _TM]:
    if not keys:
        return {}, {}
    lc, lcond = bm.LOCALE_TO_CODE[loc], ("AND r.locale IN (?, ?) " if sec else "AND r.locale = ? ")
    lbit = bm.record_meta_in_latest_bit(ch)
    sql = (
        "SELECT r.locale, r.text_key, d.doc_id, d.text, d.span_id FROM text_records r "
        "JOIN distinct_texts d ON d.doc_id = r.doc_id "
        f"WHERE r.text_source = {bm.TEXT_SOURCE_TEXTMAP} AND r.text_key IN ({{ph}}) "
        f"{lcond}AND (r.meta & {lbit}) != 0"
    )
    sfx: tuple[object, ...] = (lc, bm.LOCALE_TO_CODE[sec]) if sec else (lc,)
    pri, secm = dict[str, tuple[int, str, int]](), dict[str, tuple[int, str, int]]()
    for rl, k, did, txt, sid in iter_chunked(conn, sql, list(keys), sfx=sfx):
        (pri if as_int(rl) == lc else secm)[str(k)] = (as_int(did), str(txt), as_int(sid))
    return pri, secm


def _tm_dict(ln: int, tk: str, pm: _TM, sm: _TM, fld: _OptStr = None) -> _Row:
    p, s = pm.get(tk), sm.get(tk)
    d: _Row = {
        "line": ln,
        "text_key": tk,
        "doc_id": p[0] if p else None,
        "text": p[1] if p else None,
        "secondary_doc_id": s[0] if s else None,
        "secondary_text": s[1] if s else None,
    }
    return d if fld is None else (d | {"field": fld})


def _norm_rid(rid: _OptStr) -> _OptStr:
    return sq.clean_str(rid.strip().removeprefix("#")) if rid is not None else None


def _val_pos(val: _OptInt, name: str) -> None:
    reject(val is not None and val < 1, f"{name} must be >= 1")


def _clean_q(query: _OptStr, min_len: int = 0) -> _OptStr:
    if (cq := sq.clean_str(query)) is not None:
        if len(cq) > MAX_SEARCH_QUERY_CHARS:
            raise ValueError(f"query cannot exceed {MAX_SEARCH_QUERY_CHARS} characters")
        if min_len and len(cq) < min_len:
            raise ValueError(f"Raw JSON search requires at least {min_len} characters")
    return cq


def _win(tot: int, sl: _OptInt, al: _OptInt, lim: _OptInt) -> tuple[int, int, bool, _OptInt]:
    if tot == 0:
        return 1, 0, False, None
    if lim == 0:
        s = 1 if (a := sl if sl is not None else al) is None else min(a, tot)
        return s, s - 1, True, None
    cl = min(al, tot) if al is not None else None
    if sl is not None:
        s, e = min(sl, tot), (tot if lim is None else min(tot, min(sl, tot) + lim - 1))
        hl = cl if cl is not None and s <= cl <= e else None
    elif lim is None:
        s, e, hl = 1, tot, cl
    elif cl is not None:
        e = min(tot, max(1, cl - lim // 2) + lim - 1)
        s, hl = max(1, e - lim + 1), cl
    else:
        s, e, hl = 1, min(tot, lim), None
    return s, e, s > 1 or e < tot, hl


def _rec_has_q(rec: exl.ExcelDiffRecord, ndl: str) -> bool:
    def _bt(b: object) -> str:
        if isinstance(b, _TXT_BLKS):
            return b.text
        return "".join(s.text for s in b.segments) if isinstance(b, DiffReplaceBlock) else ""

    def _in_d(bs: Sequence[object]) -> bool:
        return any(ndl in _bt(b).casefold() for b in bs)

    if rec.record_id is not None and ndl.removeprefix("#") in rec.record_id.casefold():
        return True
    for f in rec.fields:
        if ndl in f.field.casefold():
            return True
        if isinstance(f, exl.ModifiedExcelField):
            if (
                ndl in f.old_text_key.casefold()
                or ndl in f.new_text_key.casefold()
                or _in_d(f.diff)
            ):
                return True
        elif ndl in f.text_key.casefold() or ndl in f.text.casefold():
            return True
        if (s := f.secondary) is not None and (
            _in_d(s.diff)
            if isinstance(s, exl.ModifiedExcelFieldSecondary)
            else ndl in s.text.casefold()
        ):
            return True
    return False


def _raw_specs(
    raw: bytes, lhs: _LH, cq: str, cached: _ExcelIdx | None, id_f: _OptStr, pg: tuple[int, int, int]
) -> tuple[list[_Spec], int, bool, _OptStr, int]:
    page, limit, max_raw = pg
    nl = raw.find(b"\n", 2) if raw.startswith(b"{\n") else -1
    fln = raw[2:nl] if nl != -1 else b""
    dod = fln.startswith(b'  "') and fln.endswith((b": {", b": {}", b": {},"))
    is_l = raw.startswith(b"[")
    if id_f is None and not dod:
        if cached:
            id_f = cached.id_field
        elif is_l:
            smp = raw
            if len(raw) > 1_048_576:
                pos, cut = 0, -1
                for _ in range(256):
                    if (f := raw.find(b"\n  },", pos)) == -1:
                        break
                    cut, pos = f + 4, f + 5
                smp = raw[:cut] + b"\n]" if cut > 0 else raw
            try:
                pay = msgspec.json.decode(smp)
                roots = exl.extract_hash_root_fields(smp.decode("utf-8").splitlines(), lhs)
                id_f = exl.resolve_record_ids(pay, hash_roots=roots)[0]
            except msgspec.DecodeError:
                pass
    ms, mcap = exl.search_raw_excel_records(raw, cq, is_dict_of_dicts=dod, max_matches=max_raw)
    off, po, pl, pe, pc, rlen = (page - 1) * limit, 0, 1, 0, 0, len(raw)
    id_cs, specs = (id_f.split(", ") if id_f else ()), list[_Spec]()
    for rs, re_, snips in ms[off : off + limit]:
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
        if dod and rlns and (s := rlns[0].strip()).startswith('"') and '": ' in s[1:]:
            rid = s[1 : s.find('": ', 1)]
        if (bp := robj.find(b"{") if dod else 0) != -1:
            try:
                if isinstance(p := msgspec.json.decode(robj[bp:]), dict):
                    nf = len(p)
                    if not dod and id_cs:
                        vs = [p.get(c) for c in id_cs]
                        if all(type(v) is int or (isinstance(v, str) and v) for v in vs):
                            rid = ", ".join(str(v) for v in vs)
            except msgspec.DecodeError:
                pass
        rc = raw.count
        mlns = [pack(m.ExcelRecordMatchedLine, sln + rc(b"\n", rs, o), t.strip()) for o, t in snips]
        specs.append((ridx, rid, sln, eln, rlns, nf, mlns))
    lns = () if is_l else raw.decode("utf-8").splitlines()
    tot_r = (
        raw.count(b"\n  {")
        if is_l
        else len(exl.find_top_level_record_spans(lns, is_dict_of_dicts=dod))
    )
    return specs, len(ms), mcap, id_f, tot_r


def _hyd_diff_sec(
    conn: _Conn, rs: _DFRecs, ch: Channel, sec: _OptLoc, sblob: _OptBlob, id_f: _OptStr
) -> _DFRecs:
    if not rs or sec is None:
        return rs

    def _fk(f: exl.ExcelDiffField) -> str:
        return f.new_text_key if isinstance(f, exl.ModifiedExcelField) else f.text_key

    aligned, us = (sblob is not None and sblob.id_field == id_f), exl.UnchangedExcelFieldSecondary
    srids, by_slot = set[str](), dict[tuple[str, str], _DFSec]()
    idx: dict[tuple[str, object], _DFSec] = {}
    for rec in sblob.records if sblob else ():
        if aligned and rec.record_id is not None:
            srids.add(rec.record_id)
        for f in rec.fields:
            sv: _DFSec
            key: object
            if isinstance(f, exl.ModifiedExcelField):
                tag, key = "m", (f.old_text_key, f.new_text_key)
                sv = exl.ModifiedExcelFieldSecondary(diff=f.diff)
            elif isinstance(f, exl.AddedExcelField):
                tag, key, sv = "a", f.text_key, exl.AddedExcelFieldSecondary(text=f.text)
            elif isinstance(f, exl.RemovedExcelField):
                tag, key, sv = "r", f.text_key, exl.RemovedExcelFieldSecondary(text=f.text)
            else:
                tag, key, sv = "u", f.text_key, us(text=f.text)
            idx.setdefault((tag, key), sv)
            if aligned and rec.record_id is not None:
                by_slot.setdefault((rec.record_id, f.field), sv)

    def _match(aid: _OptStr, f: exl.ExcelDiffField) -> _DFSec | None:
        if aid is not None:
            return by_slot.get((aid, f.field))
        k = _fk(f)
        if isinstance(f, exl.ModifiedExcelField):
            if (h := idx.get(("m", (f.old_text_key, k)))) is not None or f.old_text_key != k:
                return h
            ks: tuple[tuple[str, object], ...] = (("u", k), ("a", k), ("r", k))
        elif isinstance(f, exl.RemovedExcelField):
            ks = (("r", k),)
        elif isinstance(f, exl.AddedExcelField):
            ks = (("a", k), ("u", k))
        else:
            ks = (("u", k), ("a", k), ("m", (k, k)))
        return next((v for mk in ks if (v := idx.get(mk)) is not None), None)

    staged, fb_ks = list[tuple[exl.ExcelDiffRecord, bool, list[_DFSec | None]]](), list[str]()
    for rec in rs:
        aid = rec.record_id if aligned else None
        no_fb = (aid is not None and aid in srids) or rec.change_kind == "removed"
        ms = [_match(aid, f) for f in rec.fields]
        if not no_fb:
            fb_ks.extend(_fk(f) for f, sv in zip(rec.fields, ms, strict=True) if sv is None)
        staged.append((rec, no_fb, ms))
    fb_m, _ = _lookup_tm(conn, fb_ks, ch, sec)
    out: _DFRecs = []
    for rec, no_fb, ms in staged:
        flds: list[exl.ExcelDiffField] = []
        for f, cur in zip(rec.fields, ms, strict=True):
            sv_o = cur
            if sv_o is None and not no_fb and (fe := fb_m.get(_fk(f))) is not None:
                sv_o = us(text=fe[1])
            flds.append(replace(f, secondary=sv_o) if sv_o is not None else f)
        out.append(replace(rec, fields=flds))
    return out


class ExcelService(sq.ServiceBase):
    def __init__(
        self,
        db_conn: SqliteConnectionPool,
        manifest: bm.Manifest,
        text_service: TextService | None = None,
        limits: m.QueryLimits = sq.DEFAULT_QUERY_LIMITS,
    ) -> None:
        self._db_conn, self._manifest, self._limits = db_conn, manifest, limits
        self._has_beta = manifest.latest_beta is not None
        self._text_service = text_service
        self._cd: OrderedDict[tuple[Channel, str], _ExcelIdx] = OrderedDict()
        self._clock, self._ctot = threading.Lock(), 0

    def clear_cache(self) -> None:
        with self._clock:
            self._cd.clear()
            self._ctot = 0

    def _c_get(self, k: tuple[Channel, str]) -> _ExcelIdx | None:
        with self._clock:
            if (e := self._cd.get(k)) is not None:
                self._cd.move_to_end(k)
            return e

    def _get_idx(self, ch: Channel, norm: str, raw: bytes, lhs: _LH) -> _ExcelIdx:
        k = (ch, norm)
        if (hit := self._c_get(k)) is not None:
            return hit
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
        imap = {r: i for i, r in reversed(list(enumerate(rids[:n]))) if r is not None}
        src = lhs if spans else ()
        sl = sorted({ri for ln, _ in src if (ri := _rec_at(spans, starts, ln)) is not None})
        est = len(raw) + n * 384 + len(lhs) * 128
        v1 = (raw, est, lhs, len(lines), n, spans, starts)
        idx = _ExcelIdx(*v1, bspans, id_f, rids, imap, fcnts, sl)
        if est <= _CACHE_BYTES:
            with self._clock:
                if (old := self._cd.pop(k, None)) is not None:
                    self._ctot -= old.est_bytes
                self._cd[k] = idx
                self._ctot += est
                while self._cd and (len(self._cd) > _CACHE_ENTRIES or self._ctot > _CACHE_BYTES):
                    self._ctot -= self._cd.popitem(last=False)[1].est_bytes
        return idx

    def _set_span_meta(self, r: _Row, ch: Channel) -> None:
        sid = sq.opt_int(r.get("span_id"))
        if sid is None or sid <= 0:
            r["first_seen"] = None
            r["first_seen_seq"] = None
            r["version_spans"] = ""
            r["span_ranges"] = []
            return
        raw_ranges, label = self._db_conn.format_span(sid, ch, None)
        fs_seq = raw_ranges[0][0] if raw_ranges else None
        r["first_seen"] = self._db_conn.seq_to_label.get(fs_seq) if fs_seq is not None else None
        r["first_seen_seq"] = fs_seq
        r["version_spans"] = label
        r["span_ranges"] = sq.to_span_ranges(raw_ranges)

    def _val(
        self, ch: Channel, loc: Locale, sec: _OptLoc = None
    ) -> tuple[_OptLoc, _OptStr, _OptStr]:
        return self._val_cl(ch, loc, sec), *sq.manifest_versions(self._manifest, ch)

    def _fetch_row(
        self, conn: _Conn, norm: str, ch: Channel, cols: str, loc: _OptLoc = None
    ) -> _Row:
        cj = f" {_J_EC}" if loc else ""
        p: tuple[object, ...] = (ch, bm.LOCALE_TO_CODE[loc], norm, ch) if loc else (norm, ch)
        sql = (
            f"SELECT {cols} FROM excel_files ef JOIN excel_file_contents efc "
            f"ON efc.file_id = ef.file_id{cj} WHERE ef.filename = ? AND efc.channel = ?"
        )
        if not (rows := query_dicts(conn, sql, p)):
            raise KeyError(f"Excel file not found: {norm!r} (channel={ch})")
        return rows[0]

    def _load_meta(
        self, conn: _Conn, norm: str, ch: Channel, loc: Locale, blob: bool = True, extra: str = ""
    ) -> tuple[_Row, _ExcelIdx | None, bytes, _LH]:
        cached = self._c_get((ch, norm)) if blob else None
        bc = "" if not blob or cached else "efc.content_zstd, efc.line_hashes_zstd, "
        cols = f"{_ef_cols(ch.lower(), 'total_lines')}, {bc}{_EC_COLS}{extra}"
        r = self._fetch_row(conn, norm, ch, cols, loc)
        r["filename"], r["channel"], r["locale"] = norm, ch, loc
        self._set_span_meta(r, ch)
        r["diff"] = _diff_counts(r)
        if not blob:
            return r, None, b"", []
        if cached:
            return r, cached, cached.raw_bytes, cached.line_hashes
        raw = exl.decompress_excel_bytes(_as_bytes(r["content_zstd"]))
        return r, None, raw, exl.decode_line_hashes(_as_bytes(r["line_hashes_zstd"]))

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
            f"SELECT ef.filename, ef.in_rel, ef.in_beta, {_ef_cols(cs, 'line_count')}, {_EC_COLS} "
            f"FROM excel_files ef {_J_EC} WHERE ef.in_{cs} = 1 ORDER BY ef.filename"
        )
        rows = self._qd(sql, (channel, bm.LOCALE_TO_CODE[locale]))
        for r in rows:
            self._set_span_meta(r, channel)
            r["diff"] = _diff_counts(r)
        fs = convert_rows(m.ExcelFileSummary, rows)
        return pack(m.ExcelFileListResponse, channel, locale, fs)

    def get_file(
        self,
        filename: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        around_line: _OptInt = None,
        start_line: _OptInt = None,
        limit: int | msgspec.UnsetType | None = msgspec.UNSET,
        secondary_locale: _OptLoc = None,
        align_records: bool = False,
        record_id: _OptStr = None,
    ) -> m.ExcelFileResponse:
        sec, _, _ = self._val(channel, locale, secondary_locale)
        _val_pos(around_line, "around_line")
        _val_pos(start_line, "start_line")
        rid, ml = _norm_rid(record_id), self._limits.max_excel_limit
        dwin = 500 if ml is None else min(500, ml)
        auto = limit is msgspec.UNSET and start_line is None
        elim: _OptInt = None if auto else (dwin if limit is msgspec.UNSET else limit)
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
                    wlim: _OptInt = ml if align_records and ml is not None else dwin
                else:
                    wlim = None if auto else elim
                sln, eln, isw, hln = _win(tot, start_line, eff, wlim)
                do_align = align_records and isw and sln <= eln
                if do_align or rcnt == 0:
                    if spans is None:
                        dod = exl.is_canonical_dict_of_dicts(alns)
                        spans = exl.find_top_level_record_spans(alns, is_dict_of_dicts=dod)
                    if do_align:
                        alw = exl.align_line_window_to_records
                        sln, eln = alw(spans, sln, eln, total_lines=tot)
                        isw = sln > 1 or eln < tot
                        if eff is not None and sln <= (c := min(eff, tot)) <= eln:
                            hln = c
                    rcnt = rcnt or len(spans)
                wlns = alns[sln - 1 : eln] if sln <= eln else []
                if wlns and (wh := _slice_lhs(lhs, sln, eln)):
                    pm, sm = _lookup_tm(conn, [k for _, k in wh], channel, locale, sec)
                    anns = convert_rows(
                        m.ExcelLineAnnotation, [_tm_dict(ln, tk, pm, sm) for ln, tk in wh]
                    )
        row["secondary_locale"], row["total_lines"], row["start_line"] = sec, tot, sln
        row["end_line"], row["is_windowed"], row["highlight_line"] = eln, isw, hln
        row["record_count"], row["byte_size"], row["id_field"] = rcnt, bsz, id_f
        row["content"], row["annotations"] = "\n".join(wlns), anns
        return conv(m.ExcelFileResponse, row)

    def get_records(
        self,
        filename: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        secondary_locale: _OptLoc = None,
        query: _OptStr = None,
        scope: ExcelSearchScope = "text",
        around_line: _OptInt = None,
        record_id: _OptStr = None,
        page: int = 1,
        limit: int = 25,
        max_raw_matches: int = _DEF_MAX_RAW,
    ) -> m.ExcelRecordsResponse:
        sec, _, _ = self._val(channel, locale, secondary_locale)
        reject(scope not in ("text", "raw"), f"Invalid Excel search scope: {scope!r}")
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
            fmk = ts.find_excel_matching_keys
            tsc, tcap = fmk(
                norm,
                cq,
                channel=channel,
                locale=locale,
                secondary_locale=sec,
                max_docs=max_raw_matches,
            )
        tot_l, tot_r = as_int(row["total_lines"]), as_int(row["record_count"])
        dblob = exl.decode_excel_diff_blob(rd) if (rd := _as_bytes(row["diff_zstd"])) else None
        drecs = dblob.records if dblob else ()
        ch_ln = {
            r.new_line: r.change_kind for r in drecs if r.new_line and r.change_kind != "removed"
        }
        fch_fld: dict[tuple[int, str], ChangeKind] = {}
        fch_ln: dict[tuple[int, int], ChangeKind] = {}
        for r in drecs:
            if r.change_kind != "modified" or not r.new_line:
                continue
            for f in r.fields:
                if isinstance(f, exl.AddedExcelField):
                    fk: ChangeKind = "added"
                elif isinstance(f, exl.ModifiedExcelField):
                    fk = "modified"
                else:
                    continue
                fch_fld[(r.new_line, f.field)] = fk
                if f.new_line:
                    fch_ln[(r.new_line, f.new_line)] = fk
        id_f, rpage, hri, hln = (dblob.id_field if dblob else None), page, None, None
        if cq is not None and scope == "raw":
            pg = (rpage, limit, max_raw_matches)
            specs, mtot, mcap, id_f, rt_r = _raw_specs(raw, lhs, cq, cached, id_f, pg)
            tot_l, tot_r = tot_l or (raw.count(b"\n") + 1), tot_r or rt_r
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
                    if (sc is None and not ek) or (ri_ := _rec_at(spans, starts, ln)) is None:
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
                pos = bisect_left(li, tgt) if tgt is not None else -1
                if tgt is not None and not (pos < len(li) and li[pos] == tgt):
                    mtot, rpage, chosen = 1, 1, [tgt]
                else:
                    rpage = (pos // limit + 1) if tgt is not None else rpage
                    mtot, chosen = len(li), li[(rpage - 1) * limit : rpage * limit]
            specs = []
            for i in chosen:
                rlns = raw[slice(*ri.byte_spans[i])].decode("utf-8").splitlines()
                specs.append((i + 1, rids[i], *spans[i], rlns, ri.field_counts[i], []))
        per_lh = [_slice_lhs(lhs, sp[2], sp[3]) for sp in specs]
        all_k = list(dict.fromkeys(tk for rh in per_lh for _, tk in rh))
        pm, sm = dict[str, tuple[int, str, int]](), dict[str, tuple[int, str, int]]()
        if all_k:
            with self._db_conn.acquire() as conn:
                pm, sm = _lookup_tm(conn, all_k, channel, locale, sec)
        recs_out: list[m.ExcelRecordView] = []
        for (ridx, rid, sln, eln, rlns, nf, mlns), rh in zip(specs, per_lh, strict=True):
            lp = exl.index_record_line_paths(
                rlns, start_line=sln, target_lines={ln for ln, _ in rh}
            )
            rck = ch_ln.get(sln)
            tfs: list[_Row] = []
            for ln, tk in rh:
                fld = lp.get(ln, f"L{ln}")
                td = _tm_dict(ln, tk, pm, sm, fld)
                if rck == "modified":
                    td["change_kind"] = fch_ln.get((sln, ln)) or fch_fld.get((sln, fld))
                tfs.append(td)
            rts = {rt for tf in tfs if (rt := str(tf["field"]).split(".", 1)[0].split("[", 1)[0])}
            tfv, oc = convert_rows(m.ExcelRecordTextField, tfs), max(0, nf - len(rts))
            rv = (ridx, rid, sln, eln, oc, rck, tfv, mlns, "\n".join(rlns))
            recs_out.append(pack(m.ExcelRecordView, *rv))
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
        _, fver, tver = self._val(channel, locale)
        if change_kind is not None:
            sq.check_enum(change_kind, sq.CHANGE_KINDS, "change_kind")
        lc, kc = bm.LOCALE_TO_CODE[locale], (" AND change_kind = ?" if change_kind else "")
        esql = f"""SELECT filename, change_kind, added_records, removed_records, modified_records
FROM excel_changelogs WHERE channel = ? AND locale = ?{kc}
ORDER BY CASE change_kind WHEN 'modified' THEN 0 ELSE 1 END, filename"""
        ps: list[object] = [channel, lc] if change_kind is None else [channel, lc, change_kind]
        with self._db_conn.acquire() as conn:
            summ = sq.query_structs(conn, m.ExcelChangelogSummary, _CL_SUM_SQL, (channel, lc))
            ents = sq.query_structs(conn, m.ExcelChangelogEntry, esql, ps)
        sm = summ[0] if summ else m.ExcelChangelogSummary()
        return pack(m.ExcelChangelogResponse, channel, locale, fver, tver, sm, ents)

    def get_diff(
        self,
        filename: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        change_kind: ExcelChangeKind | None = None,
        secondary_locale: _OptLoc = None,
        field: _OptStr = None,
        query: _OptStr = None,
        limit: _OptInt = None,
        offset: int = 0,
    ) -> m.ExcelDiffResponse:
        sec, fver, tver = self._val(channel, locale, secondary_locale)
        if change_kind is not None:
            sq.check_enum(change_kind, ("added", "modified", "removed"), "change_kind")
        sq.validate_bound(limit, None)
        sq.validate_bound(offset, None, "offset")
        cf, cq, norm = sq.clean_str(field), _clean_q(query), ct.normalize_excel_name(filename)
        lc, lcond = bm.LOCALE_TO_CODE[locale], ("ec.locale IN (?, ?)" if sec else "ec.locale = ?")
        sql = f"""SELECT ec.locale, {_EC_COLS}, ec.diff_zstd, ef.span_id
FROM excel_changelogs ec LEFT JOIN excel_files ef ON ef.filename = ec.filename
WHERE ec.channel = ? AND ec.filename = ? AND {lcond}"""
        p: tuple[object, ...] = (channel, norm, lc, *((bm.LOCALE_TO_CODE[sec],) if sec else ()))
        with self._db_conn.acquire() as conn:
            by_l = {as_int(r["locale"]): r for r in query_dicts(conn, sql, p)}
            if (row := by_l.get(lc)) is None:
                msg = f"Excel diff not found: {norm!r} (channel={channel}, locale={locale})"
                raise KeyError(msg)
            blob = exl.decode_excel_diff_blob(rb) if (rb := _as_bytes(row["diff_zstd"])) else None
            src = blob.records if blob else ()
            recs = [r for r in src if change_kind in (None, r.change_kind)]
            if cf is not None:
                sub = _IDX_SEG_RE.sub

                def _fm(f: exl.ExcelDiffField) -> bool:
                    return not isinstance(f, exl.UnchangedExcelField) and (
                        f.field == cf or sub("", f.field) == cf
                    )

                recs = [r for r in recs if any(_fm(f) for f in r.fields)]
            sr = by_l.get(bm.LOCALE_TO_CODE[sec]) if sec and recs else None
            sb = _as_bytes(sr["diff_zstd"]) if sr else b""
            sblob = exl.decode_excel_diff_blob(sb) if sb else None
            id_f = blob.id_field if blob else None
            if cq is not None:
                ndl = cq.casefold()
                hyd = _hyd_diff_sec(conn, recs, channel, sec, sblob, id_f)
                recs = [r for r in hyd if _rec_has_q(r, ndl)]
            tot, recs = len(recs), sq.slice_page(recs, offset, limit)
            if cq is None:
                recs = _hyd_diff_sec(conn, recs, channel, sec, sblob, id_f)
        cnts = _diff_counts(row)
        self._set_span_meta(row, channel)
        row["filename"], row["channel"], row["locale"] = norm, channel, locale
        row["secondary_locale"], row["from_version"], row["to_version"] = sec, fver, tver
        row["counts"], row["id_field"] = cnts, id_f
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
    ) -> tuple[str, list[int], list[str], dict[str, str], dict[str, int]]:
        self._val(channel, locale)
        norm = ct.normalize_excel_name(filename)
        with self._db_conn.acquire() as conn:
            r = self._fetch_row(conn, norm, channel, "efc.line_hashes_zstd")
            if not (lhs := exl.decode_line_hashes(_as_bytes(r["line_hashes_zstd"]))):
                return norm, [], [], {}, {}
            lns, ks = [ln for ln, _ in lhs], [tk for _, tk in lhs]
            pm, _ = _lookup_tm(conn, ks, channel, locale)
            spans = self._db_conn.span_entries
            texts = {k: v[1] for k, v in pm.items()}
            fs_seqs = {
                k: sp.first_seen_seq for k, v in pm.items() if (sp := spans.get(v[2])) is not None
            }
            return norm, lns, ks, texts, fs_seqs

    def autocomplete_files(
        self, query: str, *, channel: Channel = "REL", limit: _OptInt = 20
    ) -> list[str]:
        sq.validate_channel(channel, has_beta=self._has_beta)
        return autocomplete_excel_files(self._db_conn, self._limits, query, channel, limit)
