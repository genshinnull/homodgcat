from __future__ import annotations

import sqlite3
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from typing import Literal, NamedTuple, cast

import msgspec

from homodgcat.bundle import models as bm
from homodgcat.bundle.connection import SqliteConnectionPool
from homodgcat.core import types as ct
from homodgcat.core.ruby import decode_ruby_annotations
from homodgcat.core.tokenize import normalize_for_search
from homodgcat.core.types import Channel, Locale
from homodgcat.query import _series
from homodgcat.query import _sql as sq
from homodgcat.query import models as m
from homodgcat.query._sql import (
    J_DC,
    J_DCC,
    J_QC,
    SUB_CNT,
    ResolvedTextFilter,
    as_int,
    chunked_dicts,
    conv,
    convert_rows,
    fetch_names,
    iter_chunked,
    opt_int,
    query_dicts,
    query_structs,
    scalar_int,
)
from homodgcat.query.autocomplete import autocomplete_collections, autocomplete_speakers

_MAX_I64 = (1 << 63) - 1
_SPK_COLS = ("speaker_id", "override_speaker_id", "title_speaker_id")
_BOUNDED = ", ".join(f"'{k}'" for k in sorted(ct.BOUNDED_COLLECTION_KINDS))
_SERIES_CNT = (
    "CASE WHEN q.series IS NOT NULL AND q.series > 0 THEN "
    "(SELECT COUNT(*) FROM quests q2 WHERE q2.channel = q.channel AND q2.series = q.series) "
    "ELSE 0 END AS series_quest_count"
)
_NON_EMPTY_Q = (
    "(dc.line_count > 0 OR dc.redacted_line_count > 0 OR EXISTS ("
    "SELECT 1 FROM quest_subtitles qs WHERE qs.channel = dc.channel AND qs.quest_id = q.quest_id))"
)
_RED_TALK_CNT = "SELECT COUNT(*) FROM redacted_talks WHERE channel = ? AND collection_id = ?"
_CHG_SQL = {
    "changed": "dcc.collection_id IS NOT NULL",
    "new": "dcc.collection_id IS NOT NULL AND dcc.is_new_collection = 1",
}
_CL_ORD_TAIL = "redacted_line_count DESC, is_bounded DESC, dc.sort_order ASC, dc.collection_id ASC"

type _Conn = sqlite3.Connection
type _Row = dict[str, object]
type _Rows = Sequence[_Row]
type _Strs = Sequence[str]
type _Ints = Sequence[int]
type _RawSpk = tuple[int, int, int, bool, str, str]
type _SpkMap = dict[str, list[m.CollectionSpeakerBreakdown]]
type _CueMap = dict[str, list[m.RedactedVoiceCueView]]
type _VoiceMap = dict[tuple[int, int], list[m.DialogueVoiceRefView]]
type _BadgeMap = dict[int, list[m.ConditionBadgeView]]
type _SlcMap = dict[str, list[m.SpeakerLineCount]]
type _SibRes = tuple[list[m.ChapterSiblingRef], Literal["group", "series"] | None, int | None]
type _QGrp = tuple[
    list[m.ActivitySummary],
    list[m.CollectionSpeakerBreakdown],
    dict[str, int],
    list[m.RedactedVoiceCueView],
]


class _Ctx(NamedTuple):
    ch: Channel
    loc: Locale
    sfx: str
    sec: Locale | None
    sec_sfx: str | None


def _case_ord[K: str](col: str, order: Mapping[K, int]) -> str:
    ws = " ".join(f"WHEN {k!r} THEN {r}" for k, r in order.items())
    return f"CASE {col} {ws} ELSE {len(order)} END"


_ORD_KIND = _case_ord("dc.kind", ct.COLLECTION_KIND_ORDER)
_ORD_FAM = _case_ord("dc.quest_family", ct.QUEST_FAMILY_PRIORITY)


def _conv_cols(p: str = "") -> str:
    return (
        f"{p}conversation_id, {p}conv_key AS conversation_key, {p}collection_id, {p}subquest_id, "
        f"{p}source_kind, {p}talk_id, {p}talk_type, {p}seq_idx, {p}line_count, {p}origin_kind, "
        f"{p}origin_label_chs, {p}origin_label_en, {p}has_dialog_chains, {p}conds_json"
    )


def _ch_cols(loc: str, p: str = "") -> str:
    return (
        f"{p}chapter_id, {p}quest_family, {p}chapter_style, {p}group_id, "
        f"{p}image_title_{loc} AS image_title, {p}num_{loc} AS num, {p}title_{loc} AS title, "
        f"{p}quest_count, {p}conversation_count, {p}line_count, {p}redacted_line_count"
    )


def _dt_join(a: str, ctx: _Ctx, ruby: bool = False) -> tuple[str, str]:
    rb = ", d.ruby_json" if ruby else ""
    sc = f"{a}.doc_id_{ctx.sfx} AS doc_id, COALESCE(d.text, '') AS text{rb}"
    jn = f"LEFT JOIN distinct_texts d ON d.doc_id = {a}.doc_id_{ctx.sfx}"
    if ss := ctx.sec_sfx:
        srb = ", d2.ruby_json AS _srub" if ruby else ""
        sc += f", {a}.doc_id_{ss} AS secondary_doc_id, COALESCE(d2.text, '') AS secondary_text{srb}"
        jn += f" LEFT JOIN distinct_texts d2 ON d2.doc_id = {a}.doc_id_{ss}"
    return sc, jn


def _sec_obj[T: msgspec.Struct](r: _Row, cls: type[T]) -> T:
    return conv(cls, {k[10:]: v for k, v in r.items() if k.startswith("secondary_")})


def _sq_case(col: str, alias: str) -> str:
    return f"CASE WHEN c.subquest_id IS NOT NULL THEN COALESCE(sq.{col}, '') END AS {alias}"


def _coll_from(
    loc: str, with_cl: bool = False, extra: str = "", from_cl: bool = False, raw_cl: bool = False
) -> str:
    cl_c = ""
    if with_cl:
        cond = (
            f"dcc.collection_id IS NULL OR NOT {sq.active_cl_sql('dcc', loc)}"
            if raw_cl
            else "dcc.collection_id IS NULL"
        )
        cl_c = (
            f", CASE WHEN {cond} THEN NULL WHEN dcc.is_new_collection = 1 "
            "THEN 'new' ELSE 'changed' END AS changelog_status"
        )
    if from_cl:
        frm = (
            f"FROM dialogue_changelog_collections dcc {J_DC.format(a='dcc')} {J_QC.format(a='dcc')}"
        )
        sa = "dcc"
    else:
        act = "" if raw_cl else f" AND {sq.active_cl_sql('dcc', loc)}"
        cj = f" LEFT {J_DCC.format(a='dc')}{act}" if with_cl else ""
        frm, sa = f"FROM dialogue_collections dc {J_QC.format(a='dc')}{cj}", "dc"
    return (
        "SELECT dc.collection_id, dc.kind, dc.quest_family, dc.sort_order, dc.source_id, "
        f"dc.title_{loc} AS title, dc.desc_{loc} AS desc, q.chapter_id, "
        f"ch.num_{loc} AS chapter_num, ch.title_{loc} AS chapter_title, q.quest_tag, q.series, "
        f"{_SERIES_CNT}, dc.line_count, dc.conversation_count, dc.redacted_line_count, "
        f"{SUB_CNT.format(a=sa)}{cl_c}{extra} {frm}"
    )


def _cl_filter(
    kind: ct.CollectionKind | None,
    fam: ct.QuestFamily | None,
    tag: str | None,
    base: str,
    j_dc: bool = False,
    j_q: bool = False,
) -> tuple[list[str], list[str], list[object], str | None]:
    ctag = tag.strip() if tag is not None and tag.strip() else None
    cls, ps = sq.collection_filter_sql(kind, fam, "dc.")
    js = [J_DC.format(a=base)] if j_dc and cls else []
    out_p: list[object] = list(ps)
    if ctag is not None:
        if j_q:
            js.append(
                f"JOIN quests q ON q.channel = {base}.channel "
                f"AND q.collection_id = {base}.collection_id"
            )
        cls.append("q.quest_tag = ?")
        out_p.append(ctag)
    return js, cls, out_p, ctag


def _cl_coll_sql(loc: str, extra: str, base_tbl: str, base: str, cl_left: bool) -> str:
    lj = "LEFT " if cl_left else ""
    return (
        "SELECT dc.collection_id, dc.kind, "
        f"CASE WHEN dc.kind IN ({_BOUNDED}) THEN 1 ELSE 0 END AS is_bounded, "
        f"dc.quest_family, dc.title_{loc} AS title, q.chapter_id, ch.num_{loc} AS chapter_num, "
        f"ch.title_{loc} AS chapter_title, "
        f"COALESCE(dcc.is_new_collection, 0) AS is_new_collection, {extra} "
        f"FROM {base_tbl} {base} {J_DC.format(a=base)} "
        f"{lj}{J_DCC.format(a=base)} {J_QC.format(a='dc')}"
    )


def _search_pred(
    raw_q: str, like_cols: _Strs, id_col: str, id_pfx: str, cid_eq: bool = False
) -> tuple[str | None, list[object]]:
    if not (rq := raw_q.strip()):
        return None, []
    subs, ps = list[str](), list[object]()
    if cid_eq:
        subs.append("LOWER(dc.collection_id) = ?")
        ps.append(rq.lower())
    if nq := normalize_for_search(rq).strip():
        pat = "%" + nq.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        subs.extend(f"{c} LIKE ? ESCAPE '\\'" for c in like_cols)
        ps.extend((pat,) * len(like_cols))
    rid = rq[len(id_pfx) :].strip() if rq.lower().startswith(id_pfx) else rq
    if ct.is_ascii_int(rid) and (iv := int(rid)) <= _MAX_I64:
        subs.append(f"{id_col} = ?")
        ps.append(iv)
    return (f"({' OR '.join(subs)})", ps) if subs else (None, [])


def _annotate_dag(rows: _Rows, with_ch: bool) -> None:
    if not (n := len(rows)):
        return
    nids = [as_int(r["dialog_node_id"]) for r in rows]
    nlists = [
        [nid + 1] if (raw := str(r["next_dialog_ids_json"])) == "+" else sq.decode_int_list(raw)
        for nid, r in zip(nids, rows, strict=True)
    ]
    iof: dict[int, int] = {}
    for i, nid in enumerate(nids):
        iof.setdefault(nid, i)
    fch, fpar, bks = ([list[int]() for _ in range(n)] for _ in range(3))
    for i, ns in enumerate(nlists):
        seen: set[int] = set()
        for tid in ns:
            if (ti := iof.get(tid)) is None:
                continue
            if ti <= i:
                bks[i].append(tid)
            elif ti not in seen:
                seen.add(ti)
                fch[i].append(ti)
                fpar[ti].append(i)
    sinks = [with_ch and bool(rows[i]["is_choice"]) and not fch[i] and not bks[i] for i in range(n)]
    spine = {
        i: ns[0]
        for i, ch in enumerate(fch)
        if len(ch) > 1 and len(ns := [c for c in ch if not sinks[c]]) == 1
    }
    idom, idd, brd = dict[int, int](), [0] * n, [0] * n
    for i, ps in enumerate(fpar):
        if not ps:
            continue
        dom: int | None = ps[0]
        for p in ps[1:]:
            x, y = dom, cast("int | None", p)
            while x != y and x is not None and y is not None:
                if idd[x] > idd[y]:
                    x = idom.get(x)
                elif idd[y] > idd[x]:
                    y = idom.get(y)
                else:
                    x, y = idom.get(x), idom.get(y)
            if (dom := x if x == y else None) is None:
                break
        if dom is not None:
            idom[i], idd[i] = dom, idd[dom] + 1
            brd[i] = brd[dom] + (len(ps) == 1 and len(fch[dom]) > 1 and spine.get(dom) != i)
    for r, nl, d, bk in zip(rows, nlists, brd, bks, strict=True):
        r["next_dialog_ids"], r["branch_depth"], r["back_edge_ids"] = nl, d, bk


def _fill_spks(conn: _Conn, rows: _Rows, loc: str, sec: str | None = None) -> None:
    sids = {as_int(r[k]) for r in rows for k in _SPK_COLS if r[k] is not None}
    names = fetch_names(conn, "speakers", "speaker_id", sids, loc, sec)
    passes = ((0, ""), (1, "secondary_")) if sec else ((0, ""),)
    for r in rows:
        ps = [names.get(sid) if (sid := opt_int(r.get(k))) is not None else None for k in _SPK_COLS]
        for idx, pfx in passes:
            p, o, t = ((x[idx] or None) if x else None for x in ps)
            o = None if o == p else o
            r[f"{pfx}speaker_name"], r[f"{pfx}override_speaker_name"] = p, o
            r[f"{pfx}title_speaker_name"] = None if t in (p, o) else t


def _partition[T](
    items: Sequence[T], key_fn: Callable[[T], int | None], valid: set[int]
) -> tuple[dict[int, list[T]], list[T]]:
    g, un = defaultdict[int, list[T]](list), list[T]()
    for it in items:
        (g[k] if (k := key_fn(it)) is not None and k in valid else un).append(it)
    return g, un


def _sort_spk(
    cnts: Mapping[str, int], fbs: Mapping[str, bool] | None = None
) -> list[tuple[str, int, bool]]:
    fb = fbs or {}
    return sorted(
        ((n, c, c == 0 and fb.get(n, False)) for n, c in cnts.items()),
        key=lambda x: (x[2], -x[1], x[0]),
    )


def _resolve_bds[K, T: (m.CollectionSpeakerBreakdown, m.ChangelogSpeakerBreakdown)](
    conn: _Conn, raw_by: Mapping[K, list[_RawSpk]], loc: str, cls: type[T]
) -> dict[K, list[T]]:
    if not raw_by:
        return {}
    dec = {
        k: [
            (s, c, v, fb, bm.decode_speaker_variants(ov), bm.decode_speaker_variants(tv))
            for s, c, v, fb, ov, tv in rs
        ]
        for k, rs in raw_by.items()
    }
    needed = {
        vid
        for its in dec.values()
        for s, _, _, _, ovs, tvs in its
        for vid in (s, *(v.speaker_id for v in (*ovs, *tvs)))
    }
    names = fetch_names(conn, "speakers", "speaker_id", needed, loc)
    is_cl = cls is m.ChangelogSpeakerBreakdown
    lc_k = "new_line_count" if is_cl else "line_count"
    vc_k = "new_voiced_line_count" if is_cl else "voiced_line_count"
    rsv, out = m.ResolvedSpeakerVariant, dict[K, list[T]]()
    for k, its in dec.items():
        mc, mv, mfb = dict[str, int](), dict[str, int](), dict[str, bool]()
        mov, mtv = defaultdict[str, dict[str, int]](dict), defaultdict[str, dict[str, int]](dict)
        for s, c, v, fb, ovs, tvs in its:
            if not (pn := names.get(s, ("", None))[0]):
                continue
            mc[pn], mv[pn], mfb[pn] = mc.get(pn, 0) + c, mv.get(pn, 0) + v, mfb.get(pn, False) or fb
            for acc, vs in ((mov[pn], ovs), (mtv[pn], tvs)):
                for va in vs:
                    if (vn := names.get(va.speaker_id, ("", None))[0]) and vn != pn:
                        acc[vn] = acc.get(vn, 0) + va.line_count
        items: list[T] = []
        for pn, tc, fb in _sort_spk(mc, mfb):
            ovl = [rsv(name=n, line_count=c) for n, c, _ in _sort_spk(mov.get(pn, {}))]
            tvl = [rsv(name=n, line_count=c) for n, c, _ in _sort_spk(mtv.get(pn, {}))]
            d: _Row = {"name": pn, lc_k: tc, vc_k: mv.get(pn, 0), "is_metadata_fallback": fb}
            d["override_variants"], d["title_variants"] = ovl, tvl
            items.append(msgspec.convert(d, cls))
        out[k] = items
    return out


def _hyd_changes(conn: _Conn, rows: _Rows, ctx: _Ctx, src_c: int | None = None) -> None:
    if not rows:
        return
    slots = [(ctx.loc, ctx.sfx, "doc_id", "text", "change")]
    if ctx.sec is not None and ctx.sec_sfx is not None:
        slots.append(
            (ctx.sec, ctx.sec_sfx, "secondary_doc_id", "secondary_text", "secondary_change")
        )
    oids, ents = set[int](), dict[tuple[int, int], tuple[object, int | None, str]]()
    if src_c is not None:
        sql = (
            "SELECT text_key, change_kind, old_doc_id, new_doc_id, diff_json "
            "FROM changelog_entries WHERE channel = ? AND locale = ? "
            "AND text_source = ? AND text_key IN ({ph})"
        )
        tmap: dict[tuple[Locale, str], tuple[object, int | None, int, str]] = {}
        for tloc, _, dcol, _, _ in slots:
            if ks := [str(r["text_key"]) for r in rows if r.get(dcol) is not None]:
                pfx = (ctx.ch, bm.LOCALE_TO_CODE[tloc], src_c)
                for tk, ck, oid, nid, dj in iter_chunked(conn, sql, ks, pfx):
                    oi = opt_int(oid)
                    tmap[(tloc, str(tk))] = (ck, oi, as_int(nid), str(dj))
                    if ck == "modified" and oi is not None:
                        oids.add(oi)
        for ri, r in enumerate(rows):
            tk = str(r["text_key"])
            for si, (tloc, _, dcol, _, _) in enumerate(slots):
                if (ent := tmap.get((tloc, tk))) and opt_int(r.get(dcol)) == ent[2]:
                    ents[(ri, si)] = (ent[0], ent[1], ent[3])
    else:
        lsql = (
            "SELECT line_id, change_kind_chs, change_kind_en, old_doc_id_chs, old_doc_id_en "
            "FROM dialogue_changelog_lines WHERE channel = ? AND line_id IN ({ph})"
        )
        lids = [as_int(r["line_id"]) for r in rows]
        cl_l = {
            as_int(lid): (kc, ke, opt_int(oc), opt_int(oe))
            for lid, kc, ke, oc, oe in iter_chunked(conn, lsql, lids, (ctx.ch,))
        }
        if not cl_l:
            return
        mks: dict[Locale, set[str]] = defaultdict(set)
        pend: list[tuple[int, int, Locale, str, object, int | None, int]] = []
        for ri, r in enumerate(rows):
            if (ent := cl_l.get(as_int(r["line_id"]))) is None:
                continue
            tk = str(r["text_key"])
            for si, (tloc, sfx, dcol, _, _) in enumerate(slots):
                k, oi = (ent[0], ent[2]) if sfx == "chs" else (ent[1], ent[3])
                if k is not None and (nid := opt_int(r.get(dcol))) is not None:
                    pend.append((ri, si, tloc, tk, k, oi, nid))
                    if k == "modified":
                        mks[tloc].add(tk)
                        if oi is not None:
                            oids.add(oi)
        cdiffs: dict[tuple[Locale, str, int, int], str] = {}
        if mks:
            dsql = (
                "SELECT text_key, old_doc_id, new_doc_id, diff_json FROM changelog_entries "
                "WHERE channel = ? AND locale = ? AND text_source = ? AND change_kind = 'modified' "
                "AND diff_json != '' AND text_key IN ({ph})"
            )
            for tloc, ks in mks.items():
                pfx = (ctx.ch, bm.LOCALE_TO_CODE[tloc], bm.TEXT_SOURCE_TEXTMAP)
                for tk, oid, nid, dj in iter_chunked(conn, dsql, sorted(ks), pfx):
                    if oid is not None and nid is not None and dj:
                        cdiffs[(tloc, str(tk), as_int(oid), as_int(nid))] = str(dj)
        for ri, si, tloc, tk, k, oi, nid in pend:
            dj = cdiffs.get((tloc, tk, oi, nid), "") if oi is not None else ""
            ents[(ri, si)] = (k, oi, dj)
    ots = sq.fetch_old_texts(conn, sorted(oids))
    for (ri, si), (ck, oi, dj) in ents.items():
        tloc, _, _, tcol, ocol = slots[si]
        old_p = ots.get(oi) if oi is not None else None
        rows[ri][ocol] = sq.build_hit_change(ck, oi, str(rows[ri].get(tcol, "")), tloc, old_p, dj)


def _voices(conn: _Conn, nks: Sequence[tuple[int, int]], ch: Channel) -> _VoiceMap:
    if not nks:
        return {}
    by_ns: dict[int, set[int]] = defaultdict(set)
    for ns, nid in nks:
        by_ns[ns].add(nid)
    sql = (
        "SELECT dialog_node_id, source_file, gender FROM dialogue_voice_refs "
        f"WHERE source_ns = ? AND in_{ch.lower()} = 1 AND dialog_node_id IN ({{ph}}) "
        "ORDER BY dialog_node_id ASC, take_idx ASC"
    )
    out: _VoiceMap = defaultdict(list)
    vr = m.DialogueVoiceRefView
    for ns, nids in by_ns.items():
        for nid, sf, g in iter_chunked(conn, sql, sorted(nids), (ns,)):
            out[(ns, as_int(nid))].append(vr(source_file=str(sf), gender=as_int(g)))
    return out


def _red_cues(conn: _Conn, cids: _Strs, ch: Channel) -> _CueMap:
    if not cids:
        return {}
    sql = (
        "SELECT collection_id, voice_dir, voice_token, voiced_line_count, sample_file "
        "FROM redacted_collection_voice_cues WHERE channel = ? AND collection_id IN ({ph}) "
        "ORDER BY collection_id ASC, seq_idx ASC"
    )
    out: _CueMap = defaultdict(list)
    for r in chunked_dicts(conn, sql, cids, (ch,)):
        out[str(r["collection_id"])].append(conv(m.RedactedVoiceCueView, r))
    return out


def _agg_cues(
    cm: Mapping[str, Sequence[m.RedactedVoiceCueView]], cids: _Strs
) -> list[m.RedactedVoiceCueView]:
    tots, smps = dict[tuple[str, str], int](), dict[tuple[str, str], str]()
    for cid in dict.fromkeys(cids):
        for c in cm.get(cid, ()):
            k = (c.voice_dir, c.voice_token)
            tots[k] = tots.get(k, 0) + c.voiced_line_count
            if k not in smps or c.sample_file < smps[k]:
                smps[k] = c.sample_file
    rvc = m.RedactedVoiceCueView
    return [
        rvc(voice_dir=vd, voice_token=vt, voiced_line_count=c, sample_file=smps[(vd, vt)])
        for (vd, vt), c in sorted(tots.items(), key=lambda x: (-x[1], x[0]))
    ]


def _red_vcnts(conn: _Conn, cids: _Strs, ch: Channel) -> dict[str, int]:
    if not cids:
        return {}
    sql = (
        "SELECT sub.collection_id, COUNT(*) FROM (SELECT DISTINCT rt.collection_id, "
        "rl.source_ns, rl.dialog_node_id FROM redacted_talks rt "
        "JOIN redacted_lines rl ON rl.redacted_talk_id = rt.redacted_talk_id "
        "JOIN dialogue_voice_refs vr ON vr.source_ns = rl.source_ns "
        f"AND vr.dialog_node_id = rl.dialog_node_id AND vr.in_{ch.lower()} = 1 "
        "WHERE rt.channel = ? AND rt.collection_id IN ({ph})) sub GROUP BY sub.collection_id"
    )
    return {str(c): as_int(n) for c, n in iter_chunked(conn, sql, cids, (ch,))}


def _enrich_chaps(conn: _Conn, rows: _Rows, loc: str, ch: Channel) -> None:
    if not rows:
        return
    sql = (
        f"SELECT q.chapter_id, q.collection_id, dc.title_{loc}, q.series, dc.redacted_line_count "
        f"FROM quests q {J_DC.format(a='q')} WHERE q.channel = ? AND q.chapter_id IN ({{ph}}) "
        "ORDER BY q.chapter_id ASC, q.chapter_seq_idx ASC, q.quest_id ASC"
    )
    tits, rser = defaultdict[int, list[str]](list), defaultdict[int, set[int]](set)
    rcids, cser, all_r = defaultdict[int, list[str]](list), set[int](), list[str]()
    cids = [as_int(r["chapter_id"]) for r in rows]
    for chid, cid, rt, rs, rl in iter_chunked(conn, sql, cids, (ch,)):
        ci = as_int(chid)
        if t := str(rt).strip():
            tits[ci].append(t)
        if (sv := opt_int(rs)) is not None and sv > 0:
            rser[ci].add(sv)
            cser.add(sv)
        if as_int(rl) > 0:
            rcids[ci].append(s := str(cid))
            all_r.append(s)
    msql = (
        "SELECT series FROM quests WHERE channel = ? AND series IN ({ph}) "
        "GROUP BY series HAVING COUNT(*) >= 2"
    )
    multi = {as_int(r[0]) for r in iter_chunked(conn, msql, sorted(cser), (ch,))} if cser else set()
    voiced = _red_vcnts(conn, all_r, ch)
    for r in rows:
        ci = as_int(r["chapter_id"])
        r["quest_titles"] = list(dict.fromkeys(tits.get(ci, ())))
        r["series_ids"] = sorted(rser.get(ci, set()) & multi)
        r["redacted_voiced_line_count"] = sum(voiced.get(c, 0) for c in rcids.get(ci, ()))


def _sib_chaps(conn: _Conn, chap: m.ChapterSummary, sids: _Ints, loc: str, ch: Channel) -> _SibRes:
    sibs, rel, gid, gids = list[_Row](), None, None, set[int]()
    base = f"SELECT {_ch_cols(loc)}, num_chs AS _num_chs FROM chapters WHERE channel = ? "
    if chap.group_id is not None:
        q = f"{base}AND group_id = ? ORDER BY chapter_id ASC"
        if len(cs := query_dicts(conn, q, (ch, chap.group_id))) >= 2:
            sibs, rel, gid, gids = cs, "group", chap.group_id, {as_int(r["chapter_id"]) for r in cs}
    ssql = (
        "SELECT DISTINCT chapter_id FROM quests WHERE channel = ? AND series = ? "
        "AND chapter_id IS NOT NULL ORDER BY chapter_id ASC"
    )
    for sid in sids:
        cids = [as_int(r[0]) for r in conn.execute(ssql, (ch, sid))]
        if len(cids) < 2 or (sibs and not (set(cids) > gids)):
            continue
        q = f"{base}AND chapter_id IN ({{ph}}) ORDER BY chapter_id ASC"
        if len(cs := chunked_dicts(conn, q, cids, (ch,))) >= 2 and (
            not sibs or len(cs) > len(sibs)
        ):
            sibs, rel, gid = cs, "series", None
            break
    if len(sibs) < 2 or rel is None:
        return [], None, None
    ord_ = _series.order_chapter_rows(sibs)
    _enrich_chaps(conn, ord_, loc, ch)
    for r in ord_:
        qts = r.get("quest_titles")
        ts = [str(x) for x in qts] if isinstance(qts, list) else []
        r["primary_quest_title"] = _series.select_primary_quest_title(ts) if ts else ""
    return convert_rows(m.ChapterSiblingRef, ord_), rel, gid


def _attach_dag[L: msgspec.Struct, P: msgspec.Struct](
    prows: _Rows, pid_k: str, lrows: _Rows, lcls: type[L], pcls: type[P], with_ch: bool
) -> list[P]:
    by_p: dict[int, list[_Row]] = defaultdict(list)
    for r in lrows:
        by_p[as_int(r[pid_k])].append(r)
    lmap: dict[int, list[L]] = {}
    for pid, rs in by_p.items():
        _annotate_dag(rs, with_ch)
        lmap[pid] = convert_rows(lcls, rs)
    for pr in prows:
        pr["lines"] = lmap.get(as_int(pr[pid_k]), [])
    return convert_rows(pcls, prows)


def _hyd_red_talks(
    conn: _Conn, ctx: _Ctx, cid: str, limit: int | None = None, offset: int = 0
) -> list[m.RedactedTalkView]:
    if limit == 0:
        return []
    lsql = " LIMIT ? OFFSET ?" if (limit is not None or offset > 0) else ""
    ps: list[object] = [ctx.ch, cid, *((-1 if limit is None else limit, offset) if lsql else ())]
    tsql = (
        "SELECT redacted_talk_id, collection_id, seq_idx, subquest_id, source_kind, talk_id, "
        "line_count, voiced_line_count, has_unredacted_speakers, "
        f"metadata_speakers_{ctx.sfx}_json AS msj FROM redacted_talks "
        f"WHERE channel = ? AND collection_id = ? ORDER BY seq_idx ASC, redacted_talk_id ASC{lsql}"
    )
    if not (trows := query_dicts(conn, tsql, ps)):
        return []
    sc = f", speaker_{ctx.sec_sfx} AS secondary_speaker_name" if ctx.sec_sfx else ""
    ls_sql = (
        "SELECT redacted_talk_id, seq_idx, source_ns, dialog_node_id, text_key, "
        f"next_dialog_ids_json, speaker_{ctx.sfx} AS speaker_name{sc} FROM redacted_lines "
        "WHERE redacted_talk_id IN ({ph}) ORDER BY redacted_talk_id ASC, seq_idx ASC"
    )
    lrows = chunked_dicts(conn, ls_sql, [as_int(r["redacted_talk_id"]) for r in trows])
    vkeys = [(as_int(r["source_ns"]), as_int(r["dialog_node_id"])) for r in lrows]
    vmap = _voices(conn, vkeys, ctx.ch)
    for r in lrows:
        r["speaker_name"] = str(r["speaker_name"]) or None
        if ctx.sec_sfx:
            r["secondary_speaker_name"] = str(r["secondary_speaker_name"]) or None
        r["voices"] = vmap.get((as_int(r["source_ns"]), as_int(r["dialog_node_id"])), [])
    for tr in trows:
        hu, rm = bool(tr["has_unredacted_speakers"]), str(tr.get("msj") or "")
        tr["has_unredacted_speakers"] = hu
        tr["metadata_speakers"] = [] if hu or not rm else bm.decode_str_list(rm)
    return _attach_dag(
        trows, "redacted_talk_id", lrows, m.RedactedLineView, m.RedactedTalkView, False
    )


def _hyd_badges(conn: _Conn, crows: _Rows, loc: str, ch: Channel) -> _BadgeMap:
    dec, qids = dict[int, tuple[bm.StoredConditionBadge, ...]](), set[int]()
    for r in crows:
        if (raw := str(r.get("conds_json") or "")) and (bs := bm.decode_condition_badges(raw)):
            dec[as_int(r["conversation_id"])] = bs
            qids.update(b.quest_id for b in bs if b.quest_id is not None)
    if not dec:
        return {}
    qtits: dict[int, str] = {}
    if qids:
        sql = (
            f"SELECT collection_id, title_{loc} FROM dialogue_collections "
            "WHERE channel = ? AND collection_id IN ({ph})"
        )
        for cid, t in iter_chunked(conn, sql, [f"quest:{q}" for q in sorted(qids)], (ch,)):
            if (ts := str(t)) and ct.is_ascii_int(rid := str(cid).removeprefix("quest:")):
                qtits[int(rid)] = ts
    out, cb = dict[int, list[m.ConditionBadgeView]](), m.ConditionBadgeView
    for cid, bs in dec.items():
        out[cid] = [
            cb(
                kind=b.kind,
                quest_id=b.quest_id,
                level=b.level,
                quest_title=qtits.get(b.quest_id) if b.quest_id is not None else None,
                label=(b.label_chs if loc == "chs" else b.label_en) or None,
            )
            for b in bs
        ]
    return out


def _hyd_convs(
    conn: _Conn, crows: list[_Row], ctx: _Ctx, rts: Mapping[int, str], inc_chg: bool = False
) -> list[m.ConversationView]:
    if not crows:
        return []
    meta = {
        as_int(r["conversation_id"]): (
            str(r["conversation_key"]),
            bm.VOICE_NS_REMINDER if r["source_kind"] == "reminder" else bm.VOICE_NS_DIALOG,
        )
        for r in crows
    }
    tc, tj = _dt_join("dl", ctx, ruby=True)
    sql = (
        "SELECT dl.line_id, dl.conversation_id, dl.collection_id, dl.seq_idx, dl.dialog_node_id, "
        f"dl.text_key, {tc}, dl.speaker_id, dl.override_speaker_id, dl.title_speaker_id, "
        "dl.talk_role_type_id, dl.talk_role_id, dl.is_choice, dl.next_dialog_ids_json "
        f"FROM dialogue_lines dl {tj} WHERE dl.conversation_id IN ({{ph}}) "
        f"AND dl.in_{ctx.ch.lower()} = 1 "
        "ORDER BY dl.conversation_id ASC, dl.seq_idx ASC, dl.line_id ASC"
    )
    lrows = chunked_dicts(conn, sql, list(meta))
    _fill_spks(conn, lrows, ctx.sfx, ctx.sec_sfx)
    if inc_chg:
        _hyd_changes(conn, lrows, ctx)
    vkeys = [(meta[as_int(r["conversation_id"])][1], as_int(r["dialog_node_id"])) for r in lrows]
    vmap = _voices(conn, vkeys, ctx.ch)
    for r in lrows:
        ck, ns = meta[as_int(r["conversation_id"])]
        rtid = opt_int(r["talk_role_type_id"])
        r["conversation_key"], r["talk_role_type"] = (
            ck,
            (rts.get(rtid) if rtid is not None else None),
        )
        r["voices"] = vmap.get((ns, as_int(r["dialog_node_id"])), [])
        r["rubies"] = decode_ruby_annotations(str(r["ruby_json"])) if r["ruby_json"] else []
        if ctx.sec_sfx:
            r["secondary_rubies"] = decode_ruby_annotations(str(r["_srub"])) if r["_srub"] else []
            r["secondary"] = _sec_obj(r, m.DialogueLineSecondary)
    cmap, ocol = _hyd_badges(conn, crows, ctx.sfx, ctx.ch), f"origin_label_{ctx.sfx}"
    for r in crows:
        r["conditions"] = cmap.get(as_int(r["conversation_id"]), [])
        r["origin_label"] = str(r.get(ocol) or "") or None
        r["has_dialog_chains"] = bool(r.get("has_dialog_chains"))
    return _attach_dag(
        crows, "conversation_id", lrows, m.DialogueLineView, m.ConversationView, True
    )


def _hyd_subtitles(conn: _Conn, ctx: _Ctx, qid: int, inc_chg: bool = False) -> list[m.SubtitleView]:
    tc, tj = _dt_join("qs", ctx)
    sql = (
        f"SELECT qs.cutscene_id, qs.subquest_id, qs.subtitle_key AS text_key, {tc}, "
        f"qs.after_conv_seq_idx FROM quest_subtitles qs {tj} "
        "WHERE qs.channel = ? AND qs.quest_id = ? "
        "ORDER BY qs.seq_idx ASC, qs.cutscene_id ASC, qs.subtitle_key ASC"
    )
    rows = query_dicts(conn, sql, (ctx.ch, qid))
    if inc_chg:
        _hyd_changes(conn, rows, ctx, bm.TEXT_SOURCE_SUBTITLE)
    if ctx.sec_sfx:
        for r in rows:
            r["secondary"] = _sec_obj(r, m.SubtitleSecondary)
    return convert_rows(m.SubtitleView, rows)


def _fill_acts(
    conn: _Conn,
    db: SqliteConnectionPool,
    rows: _Rows,
    loc: str,
    ch: Channel,
    sec: str | None = None,
) -> None:
    ca, qa = db.primary_activity_maps_by_channel[ch]
    aids: set[int] = set()
    for r in rows:
        cid = str(r["collection_id"])
        qid = opt_int(r.get("source_id" if r.get("collection_kind") == "quest" else "quest_id"))
        aid = opt_int(r.get("quest_activity_id"))
        if aid is None:
            lk = qa.get(qid) if qid is not None else None
            aid = lk[0] if lk else (ca[cid][0] if cid in ca else None)
        r["activity_id"] = aid
        if aid is not None:
            aids.add(aid)
    names = fetch_names(conn, "activities", "activity_id", aids, loc, sec, ch)
    for r in rows:
        pr = names.get(aid) if (aid := opt_int(r.get("activity_id"))) is not None else None
        r["activity_title"] = pr[0] if pr else None
        if sec:
            r["secondary_activity_title"] = pr[1] if pr else None


def _ref_cols(loc: str) -> str:
    return (
        f"dc.kind AS collection_kind, dc.source_id, dc.quest_family, "
        f"dc.title_{loc} AS collection_title, q.chapter_id, ch.num_{loc} AS chapter_num, "
        f"ch.title_{loc} AS chapter_title, q.activity_id AS quest_activity_id"
    )


def fetch_refs_for_keys(
    conn: _Conn,
    db_conn: SqliteConnectionPool,
    is_sub: bool,
    keys: _Strs,
    rf: ResolvedTextFilter,
    loc: Locale,
    dids: Mapping[str, int] | None = None,
) -> dict[str, list[m.DialogueLineRef]]:
    if not keys:
        return {}
    ch, lsfx = rf.channel, loc.lower()
    fcl, fp = sq.ref_filter_sql(rf, ch, is_sub=is_sub)
    extra = (" AND " + " AND ".join(fcl)) if fcl else ""
    if is_sub:
        sql = (
            "SELECT qs.subtitle_key AS text_key, qs.quest_id, qs.subquest_id, qs.cutscene_id, "
            f"qs.doc_id_{lsfx} AS doc_id, dc.collection_id, {_ref_cols(lsfx)} "
            "FROM quest_subtitles qs INDEXED BY idx_quest_subtitles_key "
            f"JOIN quests q ON q.channel = qs.channel AND q.quest_id = qs.quest_id "
            f"{J_DC.format(a='q')} LEFT JOIN chapters ch ON ch.channel = q.channel "
            "AND ch.chapter_id = q.chapter_id WHERE qs.channel = ? "
            f"AND qs.subtitle_key IN ({{ph}}) AND qs.doc_id_{lsfx} IS NOT NULL{extra} "
            f"ORDER BY qs.subtitle_key ASC, {_ORD_FAM} ASC, dc.sort_order ASC, "
            "qs.seq_idx ASC, qs.cutscene_id ASC"
        )
    else:
        flag = f"in_{ch.lower()}"
        sql = (
            "SELECT dl.text_key, dl.collection_id, dl.dialog_node_id, dl.speaker_id, "
            "dl.override_speaker_id, dl.title_speaker_id, dl.talk_role_type_id, dl.talk_role_id, "
            f"dl.doc_id_{lsfx} AS doc_id, c.conv_key AS conversation_key, c.subquest_id, "
            f"c.source_kind, c.talk_id, c.talk_type, {_ref_cols(lsfx)} "
            "FROM dialogue_lines dl INDEXED BY idx_dialogue_lines_text_key "
            f"JOIN conversations c ON c.conversation_id = dl.conversation_id AND c.{flag} = 1 "
            "JOIN dialogue_collections dc ON dc.channel = ? "
            f"AND dc.collection_id = dl.collection_id {J_QC.format(a='dc')} "
            f"WHERE dl.text_key IN ({{ph}}) AND dl.{flag} = 1 "
            f"AND dl.doc_id_{lsfx} IS NOT NULL{extra} "
            f"ORDER BY dl.text_key ASC, {_ORD_KIND} ASC, {_ORD_FAM} ASC, dc.sort_order ASC, "
            "dc.collection_id ASC, c.seq_idx ASC, dl.seq_idx ASC, dl.line_id ASC"
        )
    rts, by_k, kept = db_conn.talk_role_types, defaultdict[str, list[_Row]](list), list[_Row]()
    for r in chunked_dicts(conn, sql, keys, (ch,), fp):
        tk = str(r["text_key"])
        if dids is not None and as_int(r["doc_id"]) != dids.get(tk):
            continue
        if is_sub:
            r["jump_kind"], r["source_kind"] = "collection", "subtitle"
        else:
            k, rt = r["collection_kind"], opt_int(r["talk_role_type_id"])
            r["talk_role_type"] = rts.get(rt) if rt is not None else None
            r["jump_kind"] = (
                "collection"
                if k in ct.BOUNDED_COLLECTION_KINDS
                else ("conversation" if k == "talk_type" else "window")
            )
        by_k[tk].append(r)
        kept.append(r)
    if not kept:
        return {}
    if not is_sub:
        _fill_spks(conn, kept, lsfx)
    _fill_acts(conn, db_conn, kept, lsfx, ch)
    return {tk: convert_rows(m.DialogueLineRef, rs) for tk, rs in by_k.items()}


def _ser_sum(e: _series.SeriesCatalogEntry, voiced: Mapping[str, int]) -> m.QuestSeriesSummary:
    d: _Row = dict(zip(e._fields, e, strict=True))
    d["quest_count"], d["chapter_count"] = len(e.quests), len(e.chapter_ids)
    d["redacted_voiced_line_count"] = sum(voiced.get(str(q["collection_id"]), 0) for q in e.quests)
    return conv(m.QuestSeriesSummary, d)


class DialogueService:
    def __init__(
        self,
        db_conn: SqliteConnectionPool,
        manifest: bm.Manifest,
        limits: m.QueryLimits = sq.DEFAULT_QUERY_LIMITS,
    ) -> None:
        self._db_conn, self._manifest, self._limits = db_conn, manifest, limits
        self._has_beta = manifest.latest_beta is not None

    def has_dialogue(self, channel: Channel = "REL") -> bool:
        return self._db_conn.has_dialogue(sq.validate_channel(channel))

    def _ch(self, ch: Channel) -> Channel:
        return sq.validate_channel(ch, has_beta=self._has_beta)

    def _ctx(self, ch: Channel, loc: Locale, sec: Locale | None = None) -> _Ctx:
        rch, rloc = self._ch(ch), sq.validate_locale(loc)
        rsec = sq.validate_secondary_locale(sec, rloc)
        return _Ctx(rch, rloc, rloc.lower(), rsec, rsec.lower() if rsec else None)

    def _val_page(self, lim: int | None, off: int) -> None:
        sq.validate_bound(off, None, "offset")
        sq.validate_bound(lim, self._limits.max_collection_limit)

    def _qs[T: msgspec.Struct](self, cls: type[T], sql: str, ps: Sequence[object]) -> list[T]:
        with self._db_conn.acquire() as conn:
            return query_structs(conn, cls, sql, ps)

    def _mk[T: msgspec.Struct](self, cls: type[T], ctx: _Ctx, /, **kw: object) -> T:
        d: _Row = {"channel": ctx.ch, "locale": ctx.loc, "secondary_locale": ctx.sec, **kw}
        return conv(cls, d)

    def _load_convs(
        self,
        conn: _Conn,
        where: str,
        ps: Sequence[object],
        ctx: _Ctx,
        inc_chg: bool = False,
        lim: bool = False,
    ) -> list[m.ConversationView]:
        lsql = " LIMIT ? OFFSET ?" if lim else ""
        sql = (
            f"SELECT {_conv_cols()} FROM conversations WHERE {where} "
            f"ORDER BY seq_idx ASC, conversation_id ASC{lsql}"
        )
        return _hyd_convs(
            conn, query_dicts(conn, sql, ps), ctx, self._db_conn.talk_role_types, inc_chg
        )

    def _req_coll(
        self,
        conn: _Conn,
        ch: Channel,
        cid: str,
        cols: str,
        bounded: bool | None = None,
        caller: str = "",
    ) -> tuple[object, ...]:
        sql = f"SELECT {cols} FROM dialogue_collections WHERE channel = ? AND collection_id = ?"
        if (row := conn.execute(sql, (ch, cid)).fetchone()) is None:
            raise KeyError(f"Dialogue collection not found: {cid!r}")
        if bounded is not None:
            bnd = str(row[0]) in ct.BOUNDED_COLLECTION_KINDS
            if bounded and not bnd:
                raise ValueError(
                    "get_collection_content is only supported for bounded collections; "
                    f"use get_pool_page or get_pool_window for {cid!r}"
                )
            if not bounded and bnd:
                raise ValueError(
                    f"{caller} is only supported for unbounded pool collections: {cid!r}"
                )
        return cast("tuple[object, ...]", row)

    def _speakers(
        self, conn: _Conn, cids: _Strs, loc: str, ch: Channel, merge: bool = False
    ) -> _SpkMap:
        if not cids:
            return {}
        raw: dict[str, list[_RawSpk]] = defaultdict(list)
        sql = (
            "SELECT collection_id, speaker_id, line_count, voiced_line_count, "
            "is_metadata_fallback, override_variants_json, title_variants_json "
            "FROM collection_speaker_counts WHERE channel = ? AND collection_id IN ({ph}) "
            "ORDER BY collection_id ASC, line_count DESC, speaker_id ASC"
        )
        for cid, sid, lc, vc, fb, ov, tv in iter_chunked(conn, sql, cids, (ch,)):
            raw["" if merge else str(cid)].append(
                (as_int(sid), as_int(lc), as_int(vc), bool(fb), str(ov), str(tv))
            )
        return _resolve_bds(conn, raw, loc, m.CollectionSpeakerBreakdown)

    def _acts(self, conn: _Conn, aids: _Ints, loc: str, ch: Channel) -> list[m.ActivitySummary]:
        if not aids:
            return []
        sql = (
            f"SELECT a.activity_id, a.name_{loc} AS title, (SELECT COUNT(*) FROM activity_links al "
            "WHERE al.channel = a.channel AND al.activity_id = a.activity_id) AS link_count "
            "FROM activities a WHERE a.channel = ? AND a.activity_id IN ({ph}) "
            "ORDER BY a.activity_id ASC"
        )
        return convert_rows(m.ActivitySummary, chunked_dicts(conn, sql, sorted(set(aids)), (ch,)))

    def _hyd_qgrp(self, conn: _Conn, qrs: _Rows, ctx: _Ctx, extra_aids: _Ints = ()) -> _QGrp:
        _, qa = self._db_conn.primary_activity_maps_by_channel[ctx.ch]
        aids = set(extra_aids)
        for qr in qrs:
            qid, aid = as_int(qr["quest_id"]), opt_int(qr.get("activity_id"))
            if aid is None and (lk := qa.get(qid)):
                aid = lk[0]
            qr["activity_id"] = aid
            if aid is not None:
                aids.add(aid)
            aids.update(qa.get(qid, ()))
        acts = self._acts(conn, sorted(aids), ctx.sfx, ctx.ch)
        atits = {a.activity_id: a.title for a in acts}
        cids = [str(qr["collection_id"]) for qr in qrs]
        rcids = [str(qr["collection_id"]) for qr in qrs if as_int(qr["redacted_line_count"]) > 0]
        vm, cm = _red_vcnts(conn, rcids, ctx.ch), _red_cues(conn, rcids, ctx.ch)
        for qr in qrs:
            cid, aid = str(qr["collection_id"]), opt_int(qr["activity_id"])
            qr["activity_title"] = atits.get(aid) if aid is not None else None
            qr["redacted_voiced_line_count"], qr["redacted_voice_cues"] = (
                vm.get(cid, 0),
                cm.get(cid, []),
            )
        spks = self._speakers(conn, cids, ctx.sfx, ctx.ch, True).get("", [])
        return acts, spks, vm, _agg_cues(cm, cids)

    def browse_counts(self, *, channel: Channel = "REL") -> m.DialogueBrowseCounts:
        ch = self._ch(channel)
        sql = (
            "SELECT (SELECT COUNT(*) FROM chapters WHERE channel = ?) AS chapters, "
            "(SELECT COUNT(*) FROM dialogue_collections dc LEFT JOIN quests q "
            "ON q.channel = dc.channel AND q.collection_id = dc.collection_id "
            f"WHERE dc.channel = ? AND dc.kind = 'quest' AND {_NON_EMPTY_Q}) AS non_empty_quests, "
            "(SELECT COUNT(DISTINCT quest_tag) FROM quests "
            "WHERE channel = ? AND quest_tag IS NOT NULL) AS quest_tags, "
            "(SELECT COUNT(*) FROM (SELECT series FROM quests WHERE channel = ? "
            "AND series IS NOT NULL AND series > 0 GROUP BY series HAVING COUNT(*) >= 2)) "
            "AS quest_series, (SELECT COUNT(*) FROM activities WHERE channel = ?) AS activities"
        )
        ksql = "SELECT kind, COUNT(*) FROM dialogue_collections WHERE channel = ? GROUP BY kind"
        with self._db_conn.acquire() as conn:
            r = query_dicts(conn, sql, (ch,) * 5)[0]
            bk = {str(k): as_int(c) for k, c in conn.execute(ksql, (ch,))}
        for k in ("homeworld", "gcg", "role_combat", "npc"):
            r[k] = bk.get(k, 0)
        r["quests"], r["anecdotes"] = bk.get("quest", 0), bk.get("anecdote", 0)
        r["pools"] = bk.get("talk_type", 0) + bk.get("global_dialog", 0) + bk.get("reminder", 0)
        return conv(m.DialogueBrowseCounts, r)

    def _paged_colls(
        self,
        ctx: _Ctx,
        cf: ct.DialogueChangeFilter,
        cfrm: str,
        cls: list[str],
        ps: list[object],
        ord_s: str,
        lim: int | None,
        off: int,
        cte: str = "",
        j_ex: str = "",
        c_ps: Sequence[object] = (),
    ) -> tuple[m.DialogueChangeFilterCounts, int, list[m.CollectionSummary]]:
        csql = (
            "SELECT COUNT(*), COALESCE(SUM(dcc.collection_id IS NOT NULL), 0), "
            f"COALESCE(SUM(dcc.collection_id IS NOT NULL AND dcc.is_new_collection = 1), 0) {cfrm} "
            f"LEFT {J_DCC.format(a='dc')} AND {sq.active_cl_sql('dcc', ctx.sfx)} "
            f"WHERE {' AND '.join(cls)}"
        )
        icls = [*cls, *([c] if (c := _CHG_SQL.get(cf)) else [])]
        isql = (
            f"{cte}{_coll_from(ctx.sfx, True)}{j_ex} WHERE {' AND '.join(icls)} "
            f"ORDER BY {ord_s} LIMIT ? OFFSET ?"
        )
        slim = -1 if lim is None else lim
        with self._db_conn.acquire() as conn:
            r = conn.execute(csql, ps).fetchone()
            a, c_, n = (as_int(r[0]), as_int(r[1]), as_int(r[2])) if r else (0, 0, 0)
            tot = c_ if cf == "changed" else (n if cf == "new" else a)
            ips = [*c_ps, *ps, slim, off]
            its = (
                []
                if lim == 0 or off > _MAX_I64
                else query_structs(conn, m.CollectionSummary, isql, ips)
            )
        return m.DialogueChangeFilterCounts(all=a, changed=c_, new=n), tot, its

    def list_quests(
        self,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        quest_family: ct.QuestFamily | None = None,
        quest_tag: str | None = None,
        query: str | None = None,
        include_empty: bool = True,
        change_filter: ct.DialogueChangeFilter = "all",
        limit: int | None = 50,
        offset: int = 0,
    ) -> m.QuestListPage:
        ctx = self._ctx(channel, locale)
        cf = sq.check_enum(change_filter, sq.DIALOGUE_CHANGE_FILTERS, "change_filter")
        self._val_page(limit, offset)
        cls, ps = ["dc.channel = ?", "dc.kind = 'quest'"], list[object]([ctx.ch])
        if quest_family is not None:
            cls.append("dc.quest_family = ?")
            ps.append(sq.check_enum(quest_family, ct.QUEST_FAMILIES, "quest_family"))
        if quest_tag is not None and (tg := quest_tag.strip()):
            cls.append("q.quest_tag = ?")
            ps.append(tg)
        if not include_empty:
            cls.append(_NON_EMPTY_Q)
        if query is not None:
            qcs = (f"dc.title_{ctx.sfx}_norm", f"ch.title_{ctx.sfx}_norm", f"ch.num_{ctx.sfx}_norm")
            sp, sps = _search_pred(query, qcs, "q.quest_id", "quest:")
            if sp:
                cls.append(sp)
                ps.extend(sps)
        cte = (
            "WITH ch_min AS (SELECT q2.chapter_id, dc2.quest_family, MIN(dc2.sort_order) AS ms "
            "FROM quests q2 JOIN dialogue_collections dc2 ON dc2.channel = q2.channel "
            "AND dc2.collection_id = q2.collection_id WHERE q2.channel = ? "
            "AND q2.chapter_id IS NOT NULL GROUP BY q2.chapter_id, dc2.quest_family) "
        )
        j_ex = (
            " LEFT JOIN ch_min ON ch_min.chapter_id = q.chapter_id "
            "AND ch_min.quest_family IS dc.quest_family"
        )
        ord_s = (
            f"{_ORD_FAM} ASC, COALESCE(ch_min.ms, dc.sort_order) ASC, (q.chapter_id IS NULL) ASC, "
            "q.chapter_id ASC, q.chapter_seq_idx ASC, dc.sort_order ASC, dc.collection_id ASC"
        )
        cfrm = f"FROM dialogue_collections dc {J_QC.format(a='dc')}"
        cnts, tot, its = self._paged_colls(
            ctx, cf, cfrm, cls, ps, ord_s, limit, offset, cte, j_ex, (ctx.ch,)
        )
        return self._mk(
            m.QuestListPage,
            ctx,
            total=tot,
            limit=limit,
            offset=offset,
            quests=its,
            filter_counts=cnts,
        )

    def list_collections_page(
        self,
        kind: ct.CollectionKind,
        *,
        locale: Locale = "CHS",
        channel: Channel = "REL",
        query: str | None = None,
        change: ct.DialogueChangeFilter = "all",
        page: int = 1,
        limit: int = 50,
    ) -> m.CollectionListPage:
        ctx = self._ctx(channel, locale)
        sq.check_enum(kind, ct.COLLECTION_KIND_ORDER, "kind")
        cf = sq.check_enum(change, sq.DIALOGUE_CHANGE_FILTERS, "change_filter")
        if page < 1:
            raise ValueError("page must be >= 1")
        sq.validate_bound(limit, self._limits.max_collection_limit)
        off, cls, ps = (
            (page - 1) * limit,
            ["dc.channel = ?", "dc.kind = ?"],
            list[object]([ctx.ch, kind]),
        )
        if query is not None:
            sp, sps = _search_pred(
                query, (f"dc.title_{ctx.sfx}_norm",), "dc.source_id", f"{kind}:", True
            )
            if sp:
                cls.append(sp)
                ps.extend(sps)
        ord_s = "dc.sort_order ASC, dc.collection_id ASC"
        cnts, tot, its = self._paged_colls(
            ctx, cf, "FROM dialogue_collections dc", cls, ps, ord_s, limit, off
        )
        return m.CollectionListPage(
            kind=kind, items=its, total=tot, page=page, limit=limit, change_counts=cnts
        )

    def list_collections(
        self,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        kind: ct.CollectionKind | None = None,
        quest_family: ct.QuestFamily | None = None,
        change_filter: ct.DialogueChangeFilter = "all",
    ) -> list[m.CollectionSummary]:
        ctx = self._ctx(channel, locale)
        cf = sq.check_enum(change_filter, sq.DIALOGUE_CHANGE_FILTERS, "change_filter")
        fc, fp = sq.collection_filter_sql(kind, quest_family, "dc.")
        cls = ["dc.channel = ?", *fc, *([c] if (c := _CHG_SQL.get(cf)) else [])]
        sql = (
            f"{_coll_from(ctx.sfx, True)} WHERE {' AND '.join(cls)} "
            f"ORDER BY {_ORD_KIND} ASC, {_ORD_FAM} ASC, dc.sort_order ASC, dc.collection_id ASC"
        )
        return self._qs(m.CollectionSummary, sql, [ctx.ch, *fp])

    def get_collection_speakers(
        self, collection_id: str, *, channel: Channel = "REL", locale: Locale = "CHS"
    ) -> list[m.CollectionSpeakerBreakdown]:
        ctx = self._ctx(channel, locale)
        with self._db_conn.acquire() as conn:
            self._req_coll(conn, ctx.ch, collection_id, "1")
            return self._speakers(conn, [collection_id], ctx.sfx, ctx.ch).get(collection_id, [])

    def get_collection(
        self,
        collection_id: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        secondary_locale: Locale | None = None,
        include_speakers: bool = True,
    ) -> m.CollectionDetail:
        ctx = self._ctx(channel, locale, secondary_locale)
        oloc: Locale = "EN" if locale == "CHS" else "CHS"
        osfx, ssfx = oloc.lower(), ctx.sec_sfx
        sec_c = (
            f", dc.title_{ssfx} AS secondary_title, dc.desc_{ssfx} AS secondary_desc, "
            f"ch.num_{ssfx} AS secondary_chapter_num, ch.title_{ssfx} AS secondary_chapter_title"
            if ssfx
            else ""
        )
        extra = (
            f", CASE WHEN dc.kind IN ({_BOUNDED}) THEN 1 ELSE 0 END AS is_bounded, "
            "dc.voiced_line_count, q.chapter_seq_idx AS _cseq, "
            "COALESCE(dcc.is_new_collection, 0) AS is_new_in_changelog, "
            f"COALESCE(dcc.new_line_count_{ctx.sfx}, 0) AS changelog_new_line_count, "
            f"COALESCE(dcc.modified_line_count_{ctx.sfx}, 0) AS changelog_modified_line_count, "
            f"COALESCE(dcc.new_line_count_{osfx}, 0) AS counterpart_changelog_new_line_count, "
            f"COALESCE(dcc.modified_line_count_{osfx}, 0) "
            "AS counterpart_changelog_modified_line_count, "
            f"COALESCE(dcc.redacted_line_count, 0) AS changelog_redacted_line_count{sec_c}"
        )
        sql = (
            f"{_coll_from(ctx.sfx, True, extra, raw_cl=True)} "
            "WHERE dc.channel = ? AND dc.collection_id = ?"
        )
        with self._db_conn.acquire() as conn:
            if not (rows := query_dicts(conn, sql, (ctx.ch, collection_id))):
                raise KeyError(f"Dialogue collection not found: {collection_id!r}")
            r = rows[0]
            coll = conv(m.CollectionSummary, r)
            sref, cref, acts = None, None, list[m.ActivitySummary]()
            if coll.kind == "quest" and coll.source_id is not None:
                qid, chid, sidx = coll.source_id, coll.chapter_id, as_int(r["_cseq"] or 0)
                _, qa = self._db_conn.primary_activity_maps_by_channel[ctx.ch]
                if coll.series is not None and coll.series > 0:
                    s_es = _series.load_series_catalog(
                        conn, ctx.ch, ctx.sfx, coll.series, q_acts=qa
                    )
                    if s_es and qid in (qids := [as_int(q["quest_id"]) for q in s_es[0].quests]):
                        i = qids.index(qid)
                        p_q, n_q = (
                            (qids[i - 1] if i > 0 else None),
                            (qids[i + 1] if i + 1 < len(qids) else None),
                        )
                        sref = m.SeriesRef(
                            series_id=coll.series,
                            title=s_es[0].title,
                            quest_count=len(qids),
                            seq_idx=i,
                            prev_quest_id=p_q,
                            next_quest_id=n_q,
                        )
                if chid is not None:
                    nq = (
                        "(SELECT quest_id FROM quests WHERE channel = c.channel "
                        "AND chapter_id = c.chapter_id AND chapter_seq_idx = ?)"
                    )
                    chsql = (
                        f"SELECT {_ch_cols(ctx.sfx, 'c.')}, {nq} AS prev_quest_id, "
                        f"{nq} AS next_quest_id FROM chapters c "
                        "WHERE c.channel = ? AND c.chapter_id = ?"
                    )
                    if ch_rs := query_dicts(conn, chsql, (sidx - 1, sidx + 1, ctx.ch, chid)):
                        ch_rs[0]["seq_idx"] = sidx
                        cref = conv(m.ChapterRef, ch_rs[0])
                acts = self._acts(conn, qa.get(qid, ()), ctx.sfx, ctx.ch)
            elif coll.kind == "activity_talk" and coll.source_id is not None:
                acts = self._acts(conn, [coll.source_id], ctx.sfx, ctx.ch)
            och: Channel | None = (
                "REL" if ctx.ch == "BETA" else ("BETA" if self._has_beta else None)
            )
            o_cl = False
            if och is not None:
                osql = (
                    "SELECT 1 FROM dialogue_changelog_collections WHERE channel = ? "
                    "AND collection_id = ? AND is_new_collection = 0 "
                    "AND (new_line_count_chs > 0 OR new_line_count_en > 0 "
                    "OR modified_line_count_chs > 0 OR modified_line_count_en > 0) LIMIT 1"
                )
                o_cl = conn.execute(osql, (och, collection_id)).fetchone() is not None
            rtalks, rv, rcues = 0, 0, list[m.RedactedVoiceCueView]()
            if coll.redacted_line_count > 0:
                rtalks = scalar_int(conn, _RED_TALK_CNT, (ctx.ch, collection_id))
                rv = _red_vcnts(conn, [collection_id], ctx.ch).get(collection_id, 0)
                rcues = _red_cues(conn, [collection_id], ctx.ch).get(collection_id, [])
            if include_speakers:
                spks = self._speakers(conn, [collection_id], ctx.sfx, ctx.ch).get(collection_id, [])
                scnt = len(spks)
            else:
                spks = []
                sc_sql = (
                    f"SELECT COUNT(DISTINCT s.name_{ctx.sfx}) FROM collection_speaker_counts csc "
                    "JOIN speakers s ON s.speaker_id = csc.speaker_id "
                    f"WHERE csc.channel = ? AND csc.collection_id = ? AND s.name_{ctx.sfx} != ''"
                )
                scnt = scalar_int(conn, sc_sql, (ctx.ch, collection_id))
        cp_n = r["counterpart_changelog_new_line_count"] if ctx.sec == oloc else 0
        cp_m = r["counterpart_changelog_modified_line_count"] if ctx.sec == oloc else 0
        r["channel"], r["locale"], r["collection"] = ctx.ch, locale, coll
        r["series_ref"], r["chapter"], r["activities"] = sref, cref, acts
        r["speaker_count"], r["redacted_talk_count"] = scnt, rtalks
        r["redacted_voiced_line_count"], r["counterpart_locale"] = rv, oloc
        r["other_channel_has_changelog"], r["speakers"], r["redacted_voice_cues"] = (
            o_cl,
            spks,
            rcues,
        )
        r["secondary_changelog_new_line_count"], r["secondary_changelog_modified_line_count"] = (
            cp_n,
            cp_m,
        )
        return conv(m.CollectionDetail, r)

    def get_collection_content(
        self,
        collection_id: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        secondary_locale: Locale | None = None,
        include_changes: bool = False,
    ) -> m.BoundedCollectionContent:
        ctx = self._ctx(channel, locale, secondary_locale)
        flag = f"in_{ctx.ch.lower()}"
        with self._db_conn.acquire() as conn:
            row = self._req_coll(
                conn, ctx.ch, collection_id, "kind, source_id, redacted_line_count", True
            )
            kind, sid, rl = str(row[0]), opt_int(row[1]), as_int(row[2])
            convs = self._load_convs(
                conn, f"collection_id = ? AND {flag} = 1", (collection_id,), ctx, include_changes
            )
            rcues = (
                _red_cues(conn, [collection_id], ctx.ch).get(collection_id, []) if rl > 0 else []
            )
            rtalks = _hyd_red_talks(conn, ctx, collection_id) if rl > 0 else []
            if kind != "quest" or sid is None:
                return self._mk(
                    m.FlatCollectionContent,
                    ctx,
                    collection_id=collection_id,
                    kind=kind,
                    conversations=convs,
                    redacted_talks=rtalks,
                    redacted_voice_cues=rcues,
                )
            ssq = (
                f", desc_{ctx.sec_sfx} AS secondary_desc, "
                f"step_desc_{ctx.sec_sfx} AS secondary_step_desc"
                if ctx.sec_sfx
                else ""
            )
            sqsql = (
                f"SELECT subquest_id, quest_id, sub_order, desc_{ctx.sfx} AS desc, "
                f"step_desc_{ctx.sfx} AS step_desc{ssq} FROM subquests "
                "WHERE channel = ? AND quest_id = ? ORDER BY sub_order ASC, subquest_id ASC"
            )
            sqrs = query_dicts(conn, sqsql, (ctx.ch, sid))
            subs = _hyd_subtitles(conn, ctx, sid, include_changes)
        sqids = {as_int(s["subquest_id"]) for s in sqrs}
        cby, uc = _partition(convs, lambda x: x.subquest_id, sqids)
        sby, us = _partition(subs, lambda x: x.subquest_id, sqids)
        rby, ur = _partition(rtalks, lambda x: x.subquest_id, sqids)
        for s in sqrs:
            i = as_int(s["subquest_id"])
            s["conversations"], s["subtitles"], s["redacted_talks"] = (
                cby.get(i, []),
                sby.get(i, []),
                rby.get(i, []),
            )
            if ctx.sec_sfx:
                s["secondary"] = _sec_obj(s, m.SubquestSecondary)
        return self._mk(
            m.QuestCollectionContent,
            ctx,
            collection_id=collection_id,
            quest_id=sid,
            subquests=convert_rows(m.SubquestView, sqrs),
            unattached_conversations=uc,
            unattached_subtitles=us,
            unattached_redacted_talks=ur,
            redacted_voice_cues=rcues,
        )

    def get_pool_page(
        self,
        collection_id: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        limit: int | None = 50,
        offset: int = 0,
        secondary_locale: Locale | None = None,
        changes_only: bool = False,
    ) -> m.PoolPageResponse:
        ctx = self._ctx(channel, locale, secondary_locale)
        flag = f"in_{ctx.ch.lower()}"
        self._val_page(limit, offset)
        with self._db_conn.acquire() as conn:
            cols = "kind, conversation_count, redacted_line_count"
            row = self._req_coll(conn, ctx.ch, collection_id, cols, False, "get_pool_page")
            rl, slim = as_int(row[2]), -1 if limit is None else limit
            if changes_only:
                p_loc = f"dcl.change_kind_{ctx.sfx} IS NOT NULL"
                pred = (
                    f"({p_loc} OR dcl.change_kind_{ctx.sec_sfx} IS NOT NULL)"
                    if ctx.sec_sfx
                    else p_loc
                )
                subq = (
                    "SELECT DISTINCT dl.conversation_id FROM dialogue_changelog_lines dcl "
                    f"JOIN dialogue_lines dl ON dl.line_id = dcl.line_id WHERE dcl.channel = ? "
                    f"AND dl.collection_id = ? AND dl.{flag} = 1 AND {pred}"
                )
                tot = scalar_int(conn, f"SELECT COUNT(*) FROM ({subq})", (ctx.ch, collection_id))
                wh = f"conversation_id IN ({subq}) AND {flag} = 1"
                cp: tuple[object, ...] = (ctx.ch, collection_id, slim, offset)
            else:
                tot, wh = as_int(row[1]), f"collection_id = ? AND {flag} = 1"
                cp = (collection_id, slim, offset)
            skip = limit == 0 or (changes_only and tot == 0)
            convs = [] if skip else self._load_convs(conn, wh, cp, ctx, changes_only, True)
            rcues = (
                _red_cues(conn, [collection_id], ctx.ch).get(collection_id, []) if rl > 0 else []
            )
        return self._mk(
            m.PoolPageResponse,
            ctx,
            collection_id=collection_id,
            total_conversations=tot,
            limit=limit,
            offset=offset,
            changes_only=changes_only,
            conversations=convs,
            redacted_voice_cues=rcues,
        )

    def get_redacted_talks_page(
        self,
        collection_id: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        limit: int | None = 50,
        offset: int = 0,
        secondary_locale: Locale | None = None,
    ) -> m.RedactedTalksPageResponse:
        ctx = self._ctx(channel, locale, secondary_locale)
        self._val_page(limit, offset)
        with self._db_conn.acquire() as conn:
            rl = as_int(self._req_coll(conn, ctx.ch, collection_id, "redacted_line_count")[0])
            tot = scalar_int(conn, _RED_TALK_CNT, (ctx.ch, collection_id)) if rl else 0
            talks = (
                _hyd_red_talks(conn, ctx, collection_id, limit, offset)
                if rl and limit != 0 and tot
                else []
            )
        return self._mk(
            m.RedactedTalksPageResponse,
            ctx,
            collection_id=collection_id,
            total_talks=tot,
            limit=limit,
            offset=offset,
            talks=talks,
        )

    def get_pool_window(
        self,
        collection_id: str,
        dialog_node_id: int,
        *,
        channel: Channel = "REL",
        radius: int = 25,
        locale: Locale = "CHS",
        secondary_locale: Locale | None = None,
        include_changes: bool = False,
    ) -> m.PoolWindowResponse:
        ctx = self._ctx(channel, locale, secondary_locale)
        flag = f"in_{ctx.ch.lower()}"
        sq.validate_bound(radius, self._limits.max_pool_radius, "radius")
        with self._db_conn.acquire() as conn:
            cols = "kind, conversation_count"
            tot = as_int(
                self._req_coll(conn, ctx.ch, collection_id, cols, False, "get_pool_window")[1]
            )
            tsql = (
                "SELECT dl.dialog_node_id, c.conv_key, c.seq_idx FROM dialogue_lines dl "
                "INDEXED BY idx_dialogue_lines_pool_node "
                f"JOIN conversations c ON c.conversation_id = dl.conversation_id AND c.{flag} = 1 "
                f"WHERE dl.collection_id = ? AND dl.dialog_node_id = ? AND dl.{flag} = 1 "
                f"AND {bm.unbounded_pool_collection_sql('dl.collection_id')} "
                "ORDER BY dl.line_id ASC LIMIT 1"
            )
            if (tgt := conn.execute(tsql, (collection_id, dialog_node_id)).fetchone()) is None:
                raise KeyError(
                    f"Dialog node {dialog_node_id} not found in collection {collection_id!r}"
                )
            tnode, tkey, cen = as_int(tgt[0]), str(tgt[1]), as_int(tgt[2])
            wh = f"collection_id = ? AND {flag} = 1 AND seq_idx >= ? AND seq_idx <= ?"
            convs = self._load_convs(
                conn, wh, (collection_id, cen - radius, cen + radius), ctx, include_changes
            )
        return self._mk(
            m.PoolWindowResponse,
            ctx,
            collection_id=collection_id,
            target_dialog_node_id=tnode,
            target_conversation_key=tkey,
            radius=radius,
            start_seq_idx=convs[0].seq_idx if convs else cen,
            end_seq_idx=convs[-1].seq_idx if convs else cen,
            total_conversations=tot,
            conversations=convs,
        )

    def get_conversation(
        self,
        conversation_key: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        secondary_locale: Locale | None = None,
    ) -> m.ConversationResponse:
        ctx = self._ctx(channel, locale, secondary_locale)
        ssfx = ctx.sec_sfx
        sc = (
            f", dc.title_{ssfx} AS secondary_collection_title, "
            f"ch.num_{ssfx} AS secondary_chapter_num, ch.title_{ssfx} AS secondary_chapter_title, "
            f"{_sq_case(f'desc_{ssfx}', 'secondary_subquest_desc')}, "
            f"{_sq_case(f'step_desc_{ssfx}', 'secondary_subquest_step_desc')}"
            if ssfx
            else ""
        )
        sql = (
            f"SELECT {_conv_cols('c.')}, {_ref_cols(ctx.sfx)}, q.quest_id, "
            f"{_sq_case(f'desc_{ctx.sfx}', 'subquest_desc')}, "
            f"{_sq_case(f'step_desc_{ctx.sfx}', 'subquest_step_desc')}{sc} "
            "FROM conversations c JOIN dialogue_collections dc ON dc.channel = ? "
            f"AND dc.collection_id = c.collection_id {J_QC.format(a='dc')} "
            "LEFT JOIN subquests sq ON sq.channel = dc.channel AND sq.subquest_id = c.subquest_id "
            f"WHERE c.conv_key = ? AND c.in_{ctx.ch.lower()} = 1"
        )
        with self._db_conn.acquire() as conn:
            if not (rows := query_dicts(conn, sql, (ctx.ch, conversation_key))):
                raise KeyError(f"Conversation not found: {conversation_key!r}")
            r = rows[0]
            _fill_acts(conn, self._db_conn, [r], ctx.sfx, ctx.ch, ssfx)
            r["conversation"] = _hyd_convs(conn, [r], ctx, self._db_conn.talk_role_types)[0]
            r["channel"], r["locale"], r["secondary_locale"] = ctx.ch, locale, ctx.sec
            if ssfx:
                r["secondary"] = _sec_obj(r, m.ConversationContextSecondary)
        return conv(m.ConversationResponse, r)

    def list_chapters(
        self,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        quest_family: ct.QuestFamily | None = None,
        chapter_style: str | None = None,
        change_filter: ct.DialogueChangeFilter = "all",
    ) -> list[m.ChapterSummary]:
        ctx = self._ctx(channel, locale)
        cf = sq.check_enum(change_filter, sq.DIALOGUE_CHANGE_FILTERS, "change_filter")
        cls, ps = ["c.channel = ?"], list[object]([ctx.ch, ctx.ch])
        if quest_family is not None:
            cls.append("c.quest_family = ?")
            ps.append(sq.check_enum(quest_family, ct.QUEST_FAMILIES, "quest_family"))
        if chapter_style is not None:
            cls.append("c.chapter_style = ?")
            ps.append(chapter_style)
        is_n = "(c.is_new = 1 OR (c.quest_count > 0 AND COALESCE(ch_cl.new_q, 0) = c.quest_count))"
        if cf != "all":
            cls.append(f"COALESCE(ch_cl.changed_q, 0) > 0{f' AND {is_n}' if cf == 'new' else ''}")
        cf_ord = _case_ord("c.quest_family", ct.QUEST_FAMILY_PRIORITY)
        sql = (
            "WITH ch_cl AS (SELECT q.chapter_id, COUNT(*) AS changed_q, "
            f"SUM(dcc.is_new_collection = 1) AS new_q FROM quests q {J_DCC.format(a='q')} "
            f"WHERE q.channel = ? AND q.chapter_id IS NOT NULL "
            f"AND {sq.active_cl_sql('dcc', ctx.sfx)} GROUP BY q.chapter_id) "
            f"SELECT {_ch_cols(ctx.sfx, 'c.')}, c.num_chs AS _num_chs, "
            f"CASE WHEN COALESCE(ch_cl.changed_q, 0) = 0 THEN NULL WHEN {is_n} "
            "THEN 'new' ELSE 'changed' END AS changelog_status FROM chapters c "
            f"LEFT JOIN ch_cl ON ch_cl.chapter_id = c.chapter_id WHERE {' AND '.join(cls)} "
            f"ORDER BY {cf_ord} ASC, c.chapter_id ASC"
        )
        with self._db_conn.acquire() as conn:
            ord_ = _series.order_chapter_rows(query_dicts(conn, sql, ps))
            _enrich_chaps(conn, ord_, ctx.sfx, ctx.ch)
        return convert_rows(m.ChapterSummary, ord_)

    def get_chapter(
        self, chapter_id: int, *, channel: Channel = "REL", locale: Locale = "CHS"
    ) -> m.ChapterResponse:
        ctx = self._ctx(channel, locale)
        csql = f"SELECT {_ch_cols(ctx.sfx)} FROM chapters WHERE channel = ? AND chapter_id = ?"
        q_ex = ", q.quest_id, q.chapter_seq_idx AS seq_idx, q.activity_id"
        qsql = (
            f"{_coll_from(ctx.sfx, extra=q_ex)} WHERE dc.channel = ? AND q.chapter_id = ? "
            "ORDER BY q.chapter_seq_idx ASC, q.quest_id ASC"
        )
        asql = (
            "SELECT activity_id FROM activity_links WHERE channel = ? "
            "AND target_kind = 'chapter' AND target_id = ?"
        )
        with self._db_conn.acquire() as conn:
            if not (chrs := query_dicts(conn, csql, (ctx.ch, chapter_id))):
                raise KeyError(f"Chapter not found: {chapter_id}")
            _enrich_chaps(conn, chrs, ctx.sfx, ctx.ch)
            chap = conv(m.ChapterSummary, chrs[0])
            qrs = query_dicts(conn, qsql, (ctx.ch, chapter_id))
            ch_a = [as_int(r[0]) for r in conn.execute(asql, (ctx.ch, str(chapter_id)))]
            acts, spks, _, cues = self._hyd_qgrp(conn, qrs, ctx, ch_a)
            sibs, srel, sgid = _sib_chaps(conn, chap, chap.series_ids, ctx.sfx, ctx.ch)
        return self._mk(
            m.ChapterResponse,
            ctx,
            chapter=chap,
            quests=convert_rows(m.ChapterQuestSummary, qrs),
            speakers=spks,
            activities=acts,
            redacted_voiced_line_count=chap.redacted_voiced_line_count,
            redacted_voice_cues=cues,
            sibling_chapters=sibs,
            sibling_relation=srel,
            sibling_group_id=sgid,
            series_ids=chap.series_ids,
        )

    def list_quest_series(
        self,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        quest_family: ct.QuestFamily | None = None,
        change_filter: ct.DialogueChangeFilter = "all",
    ) -> list[m.QuestSeriesSummary]:
        ctx = self._ctx(channel, locale)
        cf = sq.check_enum(change_filter, sq.DIALOGUE_CHANGE_FILTERS, "change_filter")
        if quest_family is not None:
            sq.check_enum(quest_family, ct.QUEST_FAMILIES, "quest_family")
        with self._db_conn.acquire() as conn:
            _, qa = self._db_conn.primary_activity_maps_by_channel[ctx.ch]
            cat = _series.load_series_catalog(conn, ctx.ch, ctx.sfx, include_cl=True, q_acts=qa)
            filt, rcids = list[_series.SeriesCatalogEntry](), list[str]()
            for e in cat:
                if quest_family is not None and quest_family not in e.quest_families:
                    continue
                if (cf == "changed" and e.changelog_status is None) or (
                    cf == "new" and e.changelog_status != "new"
                ):
                    continue
                filt.append(e)
                if e.redacted_line_count > 0:
                    rcids.extend(
                        str(q["collection_id"])
                        for q in e.quests
                        if as_int(q["redacted_line_count"]) > 0
                    )
            voiced = _red_vcnts(conn, rcids, ctx.ch)
        return [_ser_sum(e, voiced) for e in filt]

    def get_quest_series(
        self, series_id: int, *, channel: Channel = "REL", locale: Locale = "CHS"
    ) -> m.QuestSeriesResponse:
        ctx = self._ctx(channel, locale)
        with self._db_conn.acquire() as conn:
            _, qa = self._db_conn.primary_activity_maps_by_channel[ctx.ch]
            cat = _series.load_series_catalog(conn, ctx.ch, ctx.sfx, series_id, True, True, qa)
            if not cat:
                raise KeyError(f"Quest series not found: {series_id}")
            e = cat[0]
            for idx, q in enumerate(e.quests):
                q["seq_idx"] = idx
            acts, spks, vm, cues = self._hyd_qgrp(conn, e.quests, ctx, e.activity_ids)
        return self._mk(
            m.QuestSeriesResponse,
            ctx,
            series=_ser_sum(e, vm),
            quests=convert_rows(m.QuestSeriesQuest, e.quests),
            speakers=spks,
            redacted_voice_cues=cues,
            activities=acts,
        )

    def list_activities(
        self,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        change_filter: ct.DialogueChangeFilter = "all",
    ) -> list[m.ActivitySummary]:
        ctx = self._ctx(channel, locale)
        cf = sq.check_enum(change_filter, sq.DIALOGUE_CHANGE_FILTERS, "change_filter")
        acl = sq.active_cl_sql("dcc", ctx.sfx)
        w_ex = (" AND ac.activity_id IS NOT NULL" if cf != "all" else "") + (
            " AND a.is_new = 1" if cf == "new" else ""
        )
        sql = (
            "WITH ac AS (SELECT DISTINCT al.activity_id FROM activity_links al "
            "JOIN dialogue_changelog_collections dcc ON dcc.channel = al.channel AND ("
            "(al.target_kind = 'activity_talk' AND dcc.collection_id = al.target_id) OR "
            "(al.target_kind = 'quest' AND dcc.collection_id = ('quest:' || al.target_id))) "
            f"WHERE al.channel = ? AND {acl} UNION SELECT DISTINCT al.activity_id "
            "FROM activity_links al JOIN quests q ON q.channel = al.channel "
            f"AND CAST(q.chapter_id AS TEXT) = al.target_id {J_DCC.format(a='q')} "
            f"WHERE al.channel = ? AND al.target_kind = 'chapter' AND {acl}) "
            f"SELECT a.activity_id, a.name_{ctx.sfx} AS title, COUNT(al.target_id) AS link_count, "
            "CASE WHEN ac.activity_id IS NULL THEN NULL WHEN a.is_new = 1 THEN 'new' "
            "ELSE 'changed' END AS changelog_status FROM activities a "
            "LEFT JOIN activity_links al ON al.channel = a.channel "
            "AND al.activity_id = a.activity_id "
            f"LEFT JOIN ac ON ac.activity_id = a.activity_id WHERE a.channel = ?{w_ex} "
            f"GROUP BY a.activity_id, a.name_{ctx.sfx}, a.is_new, ac.activity_id "
            "ORDER BY a.activity_id ASC"
        )
        return self._qs(m.ActivitySummary, sql, (ctx.ch, ctx.ch, ctx.ch))

    def get_activity(
        self, activity_id: int, *, channel: Channel = "REL", locale: Locale = "CHS"
    ) -> m.ActivityResponse:
        ctx = self._ctx(channel, locale)
        asql = (
            f"SELECT activity_id, name_{ctx.sfx} FROM activities "
            "WHERE channel = ? AND activity_id = ?"
        )
        ch_ord = _case_ord("ch.quest_family", ct.QUEST_FAMILY_PRIORITY)
        chsql = (
            f"SELECT {_ch_cols(ctx.sfx, 'ch.')}, ch.num_chs AS _num_chs FROM activity_links al "
            "JOIN chapters ch ON ch.channel = al.channel "
            "AND CAST(ch.chapter_id AS TEXT) = al.target_id "
            "WHERE al.channel = ? AND al.activity_id = ? AND al.target_kind = 'chapter' "
            f"ORDER BY {ch_ord} ASC, ch.chapter_id ASC"
        )
        qsql = (
            f"{_coll_from(ctx.sfx)} JOIN activity_links al ON al.channel = dc.channel "
            "AND al.target_kind = 'quest' AND al.target_id = CAST(q.quest_id AS TEXT) "
            "WHERE dc.channel = ? AND al.activity_id = ? "
            f"ORDER BY {_ORD_FAM} ASC, dc.sort_order ASC, dc.collection_id ASC"
        )
        dsql = f"{_coll_from(ctx.sfx)} WHERE dc.channel = ? AND dc.collection_id = ?"
        with self._db_conn.acquire() as conn:
            if (row := conn.execute(asql, (ctx.ch, activity_id)).fetchone()) is None:
                raise KeyError(f"Activity not found: {activity_id}")
            chrs = _series.order_chapter_rows(query_dicts(conn, chsql, (ctx.ch, activity_id)))
            _enrich_chaps(conn, chrs, ctx.sfx, ctx.ch)
            qs = query_structs(conn, m.CollectionSummary, qsql, (ctx.ch, activity_id))
            dir_ = query_structs(
                conn, m.CollectionSummary, dsql, (ctx.ch, f"activity_talk:{activity_id}")
            )
        return self._mk(
            m.ActivityResponse,
            ctx,
            activity_id=as_int(row[0]),
            title=str(row[1]),
            chapters=convert_rows(m.ChapterSummary, chrs),
            quests=qs,
            direct_talks=dir_[0] if dir_ else None,
        )

    def _qtags(
        self,
        ctx: _Ctx,
        cf: ct.DialogueChangeFilter = "all",
        cl_only: bool = False,
        fam: ct.QuestFamily | None = None,
    ) -> list[m.QuestTagSummary]:
        acl = sq.active_cl_sql("dcc", ctx.sfx)
        cls, ps = ["q.channel = ?", "q.quest_tag IS NOT NULL"], list[object]([ctx.ch])
        if cl_only:
            cls.append(acl)
            if fam is not None:
                cls.append("dc.quest_family = ?")
                ps.append(sq.check_enum(fam, ct.QUEST_FAMILIES, "quest_family"))
            frm = f"FROM quests q {J_DC.format(a='q')} {J_DCC.format(a='q')}"
            extra = ", 0 AS changed_quest_count, 0 AS new_quest_count"
        else:
            frm = f"FROM quests q {J_DC.format(a='q')} LEFT {J_DCC.format(a='q')} AND {acl}"
            extra = (
                ", COALESCE(SUM(dcc.collection_id IS NOT NULL), 0) AS changed_quest_count, "
                "COALESCE(SUM(dcc.collection_id IS NOT NULL AND dcc.is_new_collection = 1), 0) "
                "AS new_quest_count"
            )
        sql = (
            "SELECT q.quest_tag AS tag, COUNT(*) AS quest_count, "
            "COALESCE(SUM(dc.line_count), 0) AS line_count, "
            f"GROUP_CONCAT(DISTINCT dc.quest_family) AS fams{extra} {frm} "
            f"WHERE {' AND '.join(cls)} GROUP BY q.quest_tag "
            "ORDER BY quest_count DESC, q.quest_tag ASC"
        )
        with self._db_conn.acquire() as conn:
            rows = query_dicts(conn, sql, ps)
        fp, kept = ct.QUEST_FAMILY_PRIORITY, list[_Row]()
        for r in rows:
            qc, cc, nc = (
                as_int(r["quest_count"]),
                as_int(r["changed_quest_count"]),
                as_int(r["new_quest_count"]),
            )
            if not cl_only:
                st: ct.DialogueChangelogStatus | None = (
                    "new" if nc > 0 and nc == qc else ("changed" if cc > 0 else None)
                )
                if (cf == "changed" and st is None) or (cf == "new" and st != "new"):
                    continue
                r["changelog_status"] = st
            rf_ = str(r["fams"] or "")
            raw_f = {t.strip() for t in rf_.split(",") if t.strip()} if rf_ else set[str]()
            r["quest_families"] = [
                msgspec.convert(f, ct.QuestFamily)
                for f in sorted(raw_f, key=lambda x: fp.get(x, len(fp)))
            ]
            kept.append(r)
        return convert_rows(m.QuestTagSummary, kept)

    def list_quest_tags(
        self,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        change_filter: ct.DialogueChangeFilter = "all",
    ) -> list[m.QuestTagSummary]:
        cf = sq.check_enum(change_filter, sq.DIALOGUE_CHANGE_FILTERS, "change_filter")
        return self._qtags(self._ctx(channel, locale), cf)

    def changelog_quest_tags(
        self,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        quest_family: ct.QuestFamily | None = None,
    ) -> list[m.QuestTagSummary]:
        return self._qtags(self._ctx(channel, locale), cl_only=True, fam=quest_family)

    def changelog_summary_counts(
        self, *, channel: Channel = "REL"
    ) -> m.DialogueChangelogSummaryCounts:
        ch = self._ch(channel)
        sql = (
            f"SELECT (SELECT COALESCE(SUM({sq.active_cl_sql('dcc', 'chs')}), 0) FROM "
            "dialogue_changelog_collections dcc WHERE dcc.channel = ?) AS collections_chs, "
            f"(SELECT COALESCE(SUM({sq.active_cl_sql('dcc', 'en')}), 0) FROM "
            "dialogue_changelog_collections dcc WHERE dcc.channel = ?) AS collections_en, "
            "COUNT(DISTINCT CASE WHEN s.name_chs != '' AND (dcs.new_line_count_chs > 0 "
            "OR dcs.is_metadata_fallback = 1) THEN s.name_chs END) AS added_speakers_chs, "
            "COUNT(DISTINCT CASE WHEN s.name_en != '' AND (dcs.new_line_count_en > 0 "
            "OR dcs.is_metadata_fallback = 1) THEN s.name_en END) AS added_speakers_en "
            "FROM dialogue_changelog_speakers dcs JOIN speakers s ON s.speaker_id = dcs.speaker_id "
            "WHERE dcs.channel = ? AND (dcs.new_line_count_chs > 0 OR dcs.new_line_count_en > 0 "
            "OR dcs.is_metadata_fallback = 1)"
        )
        return self._qs(m.DialogueChangelogSummaryCounts, sql, (ch, ch, ch))[0]

    def get_quest_tag(
        self, tag: str, *, channel: Channel = "REL", locale: Locale = "CHS"
    ) -> m.QuestTagResponse:
        ctx = self._ctx(channel, locale)
        sql = (
            f"{_coll_from(ctx.sfx, extra=', q.quest_id')} "
            "WHERE dc.channel = ? AND q.quest_tag IS NOT NULL AND q.quest_tag = ? "
            "ORDER BY q.chapter_id IS NULL ASC, q.chapter_id ASC, "
            "q.chapter_seq_idx ASC, q.quest_id ASC"
        )
        if not (qs := self._qs(m.QuestTagQuest, sql, (ctx.ch, tag))):
            raise KeyError(f"Quest tag not found: {tag!r}")
        return m.QuestTagResponse(channel=ctx.ch, tag=tag, locale=locale, quests=qs)

    def _cl_spks(self, conn: _Conn, cids: _Strs, loc: str, ch: Channel) -> tuple[_SlcMap, _SlcMap]:
        if not cids:
            return {}, {}
        nc, mc = f"new_line_count_{loc}", f"modified_line_count_{loc}"
        sql = (
            f"SELECT collection_id, speaker_id, {nc}, {mc}, is_metadata_fallback "
            "FROM dialogue_changelog_speakers WHERE channel = ? AND collection_id IN ({ph}) "
            f"AND ({nc} > 0 OR {mc} > 0 OR is_metadata_fallback = 1)"
        )
        raw = [
            (str(c), as_int(s), as_int(n), as_int(m_), bool(fb))
            for c, s, n, m_, fb in iter_chunked(conn, sql, cids, (ch,))
        ]
        if not raw:
            return {}, {}
        names = fetch_names(conn, "speakers", "speaker_id", {r[1] for r in raw}, loc)
        ac, afb = defaultdict[str, dict[str, int]](dict), defaultdict[str, dict[str, bool]](dict)
        mcm: dict[str, dict[str, int]] = defaultdict(dict)
        for cid, sid, n, m_, fb in raw:
            if not (pn := names.get(sid, ("", None))[0]):
                continue
            if n > 0 or fb:
                ac[cid][pn], afb[cid][pn] = ac[cid].get(pn, 0) + n, afb[cid].get(pn, False) or fb
            if m_ > 0:
                mcm[cid][pn] = mcm[cid].get(pn, 0) + m_
        slc = m.SpeakerLineCount
        ao = {
            k: [
                slc(name=n, line_count=c, is_metadata_fallback=fb)
                for n, c, fb in _sort_spk(v, afb[k])
            ]
            for k, v in ac.items()
        }
        mo = {k: [slc(name=n, line_count=c) for n, c, _ in _sort_spk(v)] for k, v in mcm.items()}
        return ao, mo

    def changelog(
        self,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        kind: ct.CollectionKind | None = None,
        quest_family: ct.QuestFamily | None = None,
        quest_tag: str | None = None,
        change_kind: ct.ChangeKind | None = None,
    ) -> m.DialogueChangelogResponse:
        ctx = self._ctx(channel, locale)
        if change_kind is not None:
            sq.check_enum(change_kind, sq.CHANGE_KINDS, "change_kind")
        _, fc, fp, ctag = _cl_filter(kind, quest_family, quest_tag, "dcc")
        nc, mc = f"dcc.new_line_count_{ctx.sfx}", f"dcc.modified_line_count_{ctx.sfx}"
        kp = (
            f"({nc} > 0 OR dcc.redacted_line_count > 0)"
            if change_kind == "added"
            else (f"{mc} > 0" if change_kind == "modified" else sq.active_cl_sql("dcc", ctx.sfx))
        )
        mord = f"CASE WHEN {mc} > 0 THEN 0 ELSE 1 END ASC, " if change_kind is None else ""
        extra = (
            ", q.quest_id, q.activity_id AS quest_activity_id, dcc.is_new_collection, "
            f"{nc} AS new_line_count, {mc} AS modified_line_count, "
            "dcc.redacted_line_count AS cl_red"
        )
        sql = (
            f"{_coll_from(ctx.sfx, extra=extra, from_cl=True)} "
            f"WHERE {' AND '.join(('dcc.channel = ?', *fc, kp))} "
            f"ORDER BY CASE WHEN dc.kind IN ({_BOUNDED}) THEN 0 ELSE 1 END ASC, "
            f"dcc.is_new_collection ASC, {mord}{_ORD_KIND} ASC, {_ORD_FAM} ASC, "
            "dc.sort_order ASC, dc.collection_id ASC"
        )
        with self._db_conn.acquire() as conn:
            rows = query_dicts(conn, sql, [ctx.ch, *fp])
            _fill_acts(conn, self._db_conn, rows, ctx.sfx, ctx.ch)
            cids = [str(r["collection_id"]) for r in rows]
            rcids = [str(r["collection_id"]) for r in rows if as_int(r["cl_red"]) > 0]
            vm, cm = _red_vcnts(conn, rcids, ctx.ch), _red_cues(conn, rcids, ctx.ch)
            asp, msp = self._cl_spks(conn, cids, ctx.sfx, ctx.ch)
        for r in rows:
            cid = str(r["collection_id"])
            coll = conv(m.CollectionSummary, r)
            r["collection"], r["is_bounded"] = coll, coll.kind in ct.BOUNDED_COLLECTION_KINDS
            r["redacted_line_count"] = as_int(r["cl_red"])
            r["redacted_voiced_line_count"], r["redacted_voice_cues"] = (
                vm.get(cid, 0),
                cm.get(cid, []),
            )
            r["added_speakers"], r["modified_speakers"] = asp.get(cid, []), msp.get(cid, [])
        fver, tver = sq.manifest_versions(self._manifest, ctx.ch)
        return self._mk(
            m.DialogueChangelogResponse,
            ctx,
            from_version=fver,
            to_version=tver,
            kind=kind,
            quest_family=quest_family,
            quest_tag=ctag,
            change_kind=change_kind,
            entries=convert_rows(m.DialogueChangelogEntry, rows),
        )

    def changelog_added_speakers(
        self,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        kind: ct.CollectionKind | None = None,
        quest_family: ct.QuestFamily | None = None,
        quest_tag: str | None = None,
    ) -> list[m.ChangelogSpeakerBreakdown]:
        ctx = self._ctx(channel, locale)
        js, fc, fp, _ = _cl_filter(kind, quest_family, quest_tag, "dcs", True, True)
        nc, vc = f"dcs.new_line_count_{ctx.sfx}", f"dcs.new_voiced_line_count_{ctx.sfx}"
        wh = " AND ".join(("dcs.channel = ?", *fc, f"({nc} > 0 OR dcs.is_metadata_fallback = 1)"))
        sql = (
            f"SELECT dcs.speaker_id, {nc}, {vc}, dcs.is_metadata_fallback, "
            "dcs.override_variants_json, dcs.title_variants_json "
            f"FROM dialogue_changelog_speakers dcs {' '.join(js)} WHERE {wh}"
        )
        with self._db_conn.acquire() as conn:
            raw: list[_RawSpk] = [
                (as_int(r[0]), as_int(r[1]), as_int(r[2]), bool(r[3]), str(r[4]), str(r[5]))
                for r in conn.execute(sql, [ctx.ch, *fp])
            ]
            return _resolve_bds(conn, {0: raw}, ctx.sfx, m.ChangelogSpeakerBreakdown).get(0, [])

    def changelog_speaker_collections(
        self,
        speaker_name: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        kind: ct.CollectionKind | None = None,
        quest_family: ct.QuestFamily | None = None,
        quest_tag: str | None = None,
    ) -> list[m.ChangelogSpeakerCollection]:
        ctx = self._ctx(channel, locale)
        if not (cleaned := speaker_name.strip()):
            return []
        _, fc, fp, _ = _cl_filter(kind, quest_family, quest_tag, "dcs")
        nc, vc = f"dcs.new_line_count_{ctx.sfx}", f"dcs.new_voiced_line_count_{ctx.sfx}"
        mc = f"dcs.modified_line_count_{ctx.sfx}"
        ssql = f"SELECT speaker_id FROM speakers WHERE name_{ctx.sfx} = ?"
        with self._db_conn.acquire() as conn:
            if not (sids := [as_int(r[0]) for r in conn.execute(ssql, (cleaned,))]):
                return []
            extra = (
                f"SUM({nc}) AS new_line_count, SUM({vc}) AS new_voiced_line_count, "
                f"SUM({mc}) AS modified_line_count, "
                "COALESCE(dcc.redacted_line_count, 0) AS redacted_line_count"
            )
            cls = ["dcs.channel = ?", sq.sql_in("dcs.speaker_id", len(sids)), *fc]
            sql = (
                f"{_cl_coll_sql(ctx.sfx, extra, 'dialogue_changelog_speakers', 'dcs', True)} "
                f"WHERE {' AND '.join(cls)} GROUP BY dc.collection_id "
                f"HAVING SUM({nc}) > 0 OR SUM({mc}) > 0 OR MAX(dcs.is_metadata_fallback) = 1 "
                f"ORDER BY new_line_count DESC, modified_line_count DESC, {_CL_ORD_TAIL}"
            )
            return query_structs(conn, m.ChangelogSpeakerCollection, sql, [ctx.ch, *sids, *fp])

    def has_changelog_redacted_voice_cues(self, *, channel: Channel = "REL") -> bool:
        ch = self._ch(channel)
        sql = (
            f"SELECT 1 FROM redacted_collection_voice_cues rvc {J_DCC.format(a='rvc')} "
            "WHERE rvc.channel = ? AND dcc.redacted_line_count > 0 LIMIT 1"
        )
        with self._db_conn.acquire() as conn:
            return conn.execute(sql, (ch,)).fetchone() is not None

    def changelog_redacted_voice_cues(
        self,
        *,
        channel: Channel = "REL",
        kind: ct.CollectionKind | None = None,
        quest_family: ct.QuestFamily | None = None,
        quest_tag: str | None = None,
    ) -> list[m.ChangelogRedactedVoiceCue]:
        ch = self._ch(channel)
        js, fc, fp, _ = _cl_filter(kind, quest_family, quest_tag, "rvc", True, True)
        wh = " AND ".join(("rvc.channel = ?", "dcc.redacted_line_count > 0", *fc))
        sql = (
            "SELECT rvc.voice_dir, rvc.voice_token, "
            "SUM(rvc.voiced_line_count) AS voiced_line_count, "
            "COUNT(DISTINCT rvc.collection_id) AS collection_count, "
            "MIN(rvc.sample_file) AS sample_file "
            f"FROM redacted_collection_voice_cues rvc {J_DCC.format(a='rvc')} {' '.join(js)} "
            f"WHERE {wh} GROUP BY rvc.voice_dir, rvc.voice_token "
            "ORDER BY voiced_line_count DESC, collection_count DESC, "
            "rvc.voice_dir ASC, rvc.voice_token ASC"
        )
        return self._qs(m.ChangelogRedactedVoiceCue, sql, [ch, *fp])

    def changelog_redacted_voice_collections(
        self,
        voice_dir: str,
        voice_token: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        kind: ct.CollectionKind | None = None,
        quest_family: ct.QuestFamily | None = None,
        quest_tag: str | None = None,
    ) -> list[m.ChangelogRedactedVoiceCollection]:
        ctx = self._ctx(channel, locale)
        cdir, ctok = voice_dir.strip(), voice_token.strip()
        if not cdir and not ctok:
            return []
        _, fc, fp, _ = _cl_filter(kind, quest_family, quest_tag, "rvc")
        base_c = (
            "rvc.channel = ? AND rvc.voice_dir = ? AND rvc.voice_token = ? "
            "AND dcc.redacted_line_count > 0"
        )
        extra = "rvc.voiced_line_count, COALESCE(dcc.redacted_line_count, 0) AS redacted_line_count"
        wh = " AND ".join((base_c, *fc))
        sql = (
            f"{_cl_coll_sql(ctx.sfx, extra, 'redacted_collection_voice_cues', 'rvc', False)} "
            f"WHERE {wh} ORDER BY rvc.voiced_line_count DESC, {_CL_ORD_TAIL}"
        )
        return self._qs(m.ChangelogRedactedVoiceCollection, sql, [ctx.ch, cdir, ctok, *fp])

    def autocomplete_speakers(
        self,
        query: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        limit: int | None = 20,
    ) -> list[m.SpeakerSummary]:
        ch = self._ch(channel)
        return autocomplete_speakers(self._db_conn, self._limits, query, ch, locale, limit)

    def autocomplete_collections(
        self,
        query: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        kind: ct.CollectionKind | None = None,
        quest_family: ct.QuestFamily | None = None,
        limit: int | None = 20,
        include_series: bool = True,
    ) -> list[m.CollectionSearchHit]:
        db, lims, ch = self._db_conn, self._limits, self._ch(channel)
        return autocomplete_collections(
            db, lims, query, ch, locale, kind, quest_family, limit, include_series
        )
