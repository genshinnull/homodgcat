from __future__ import annotations

import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from typing import NamedTuple, cast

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
from homodgcat.query._sql import as_int, conv, convert_rows, iter_chunked, j_ch, opt_int, pack
from homodgcat.query.autocomplete import autocomplete_collections, autocomplete_speakers

_MAX_I64 = (1 << 63) - 1
_SPK_COLS = ("speaker_id", "override_speaker_id", "title_speaker_id")
_BOUNDED = ", ".join(f"'{k}'" for k in sorted(ct.BOUNDED_COLLECTION_KINDS))
_DC, _DCC = "dialogue_collections", "dialogue_changelog_collections"
_CHG_SQL = {
    "changed": "dcc.collection_id IS NOT NULL",
    "new": "dcc.collection_id IS NOT NULL AND dcc.is_new_collection = 1",
}
_CL_TAIL = "redacted_line_count DESC, is_bounded DESC, dc.sort_order, dc.collection_id"
_SER_SUB = "(SELECT COUNT(*) FROM quests q2 WHERE q2.channel = q.channel AND q2.series = q.series)"
_SERIES_CNT = f"CASE WHEN q.series > 0 THEN {_SER_SUB} ELSE 0 END AS series_quest_count"
_NON_EMPTY_Q = """(dc.line_count > 0 OR dc.redacted_line_count > 0 OR EXISTS (
SELECT 1 FROM quest_subtitles qs WHERE qs.channel = dc.channel AND qs.quest_id = q.quest_id))"""
_CONV_C = """{p}conversation_id, {p}conv_key AS conversation_key, {p}collection_id, {p}subquest_id,
{p}source_kind, {p}talk_id, {p}talk_type, {p}seq_idx, {p}line_count, {p}origin_kind,
{p}origin_label_chs, {p}origin_label_en, {p}has_dialog_chains, {p}conds_json"""
_CH_C = """{p}chapter_id, {p}quest_family, {p}chapter_style, {p}group_id,
{p}image_title_{l} AS image_title, {p}num_{l} AS num, {p}title_{l} AS title,
{p}quest_count, {p}conversation_count, {p}line_count, {p}redacted_line_count"""
_REF_C = """dc.kind AS collection_kind, dc.source_id, dc.quest_family,
dc.title_{l} AS collection_title, q.chapter_id, ch.num_{l} AS chapter_num,
ch.title_{l} AS chapter_title, q.activity_id AS quest_activity_id"""
_CL_LINE_SQL = """SELECT line_id, change_kind_chs, change_kind_en, old_doc_id_chs, old_doc_id_en
FROM dialogue_changelog_lines WHERE channel = ? AND line_id IN ({ph})"""
_VOICE_SQL = """SELECT dialog_node_id, source_file, gender FROM dialogue_voice_refs
WHERE source_ns = ? AND in_{ch} = 1 AND dialog_node_id IN ({{ph}})
ORDER BY dialog_node_id, take_idx"""
_RED_CUE_SQL = """SELECT collection_id, voice_dir, voice_token, voiced_line_count, sample_file
FROM redacted_collection_voice_cues WHERE channel = ? AND collection_id IN ({ph})
ORDER BY collection_id, seq_idx"""
_RED_VCNT_SQL = """SELECT sub.collection_id, COUNT(*) FROM (SELECT DISTINCT rt.collection_id,
rl.source_ns, rl.dialog_node_id FROM redacted_talks rt
JOIN redacted_lines rl ON rl.redacted_talk_id = rt.redacted_talk_id
JOIN dialogue_voice_refs vr ON vr.source_ns = rl.source_ns AND vr.dialog_node_id = rl.dialog_node_id
AND vr.in_{ch} = 1 WHERE rt.channel = ? AND rt.collection_id IN ({{ph}})) sub
GROUP BY sub.collection_id"""
_RED_TALK_CNT = "SELECT COUNT(*) FROM redacted_talks WHERE channel = ? AND collection_id = ?"
_CH_Q_SQL = f"""SELECT q.chapter_id, q.collection_id, dc.title_{{s}},
CASE WHEN q.series > 0 AND {_SER_SUB} >= 2 THEN q.series END, dc.redacted_line_count
FROM quests q {j_ch(_DC, "dc", "q")} WHERE q.channel = ? AND q.chapter_id IN ({{{{ph}}}})
ORDER BY q.chapter_id, q.chapter_seq_idx, q.quest_id"""
_RTALK_SQL = """SELECT redacted_talk_id, collection_id, seq_idx, subquest_id, source_kind, talk_id,
line_count, voiced_line_count, has_unredacted_speakers, metadata_speakers_{s}_json AS msj
FROM redacted_talks WHERE channel = ? AND collection_id = ?
ORDER BY seq_idx, redacted_talk_id{lsql}"""
_RLINE_SQL = """SELECT redacted_talk_id, seq_idx, source_ns, dialog_node_id, text_key,
next_dialog_ids_json, speaker_{s} AS speaker_name{sc} FROM redacted_lines
WHERE redacted_talk_id IN ({{ph}}) ORDER BY redacted_talk_id, seq_idx"""
_DLINE_SQL = """SELECT dl.line_id, dl.conversation_id, dl.collection_id, dl.seq_idx,
dl.dialog_node_id, dl.text_key, {tc}, dl.speaker_id, dl.override_speaker_id, dl.title_speaker_id,
dl.talk_role_type_id, dl.talk_role_id, dl.is_choice, dl.next_dialog_ids_json
FROM dialogue_lines dl {tj} WHERE dl.conversation_id IN ({{ph}}) AND dl.in_{ch} = 1
ORDER BY dl.conversation_id, dl.seq_idx, dl.line_id"""
_SPK_CNT_SQL = """SELECT collection_id, speaker_id, line_count, voiced_line_count,
is_metadata_fallback, override_variants_json, title_variants_json FROM collection_speaker_counts
WHERE channel = ? AND collection_id IN ({ph}) ORDER BY collection_id, line_count DESC, speaker_id"""
_BROWSE_SQL = f"""SELECT (SELECT COUNT(*) FROM chapters WHERE channel = ?) AS chapters,
(SELECT COUNT(*) FROM {_DC} dc {j_ch("quests", "q", "dc", left=True)}
WHERE dc.channel = ? AND dc.kind = 'quest' AND {_NON_EMPTY_Q}) AS non_empty_quests,
(SELECT COUNT(DISTINCT quest_tag) FROM quests WHERE channel = ? AND quest_tag IS NOT NULL)
AS quest_tags, (SELECT COUNT(*) FROM (SELECT series FROM quests WHERE channel = ?
AND series > 0 GROUP BY series HAVING COUNT(*) >= 2)) AS quest_series,
(SELECT COUNT(*) FROM activities WHERE channel = ?) AS activities"""
_POOL_TGT_SQL = f"""SELECT dl.dialog_node_id, c.conv_key, c.seq_idx
FROM dialogue_lines dl INDEXED BY idx_dialogue_lines_pool_node
JOIN conversations c ON c.conversation_id = dl.conversation_id AND c.{{fl}} = 1
WHERE dl.collection_id = ? AND dl.dialog_node_id = ? AND dl.{{fl}} = 1
AND {bm.unbounded_pool_collection_sql("dl.collection_id")} ORDER BY dl.line_id LIMIT 1"""
_SUB_REF_SQL = f"""SELECT qs.subtitle_key AS text_key, qs.quest_id, qs.subquest_id, qs.cutscene_id,
qs.doc_id_{{l}} AS doc_id, dc.collection_id, {{rc}} FROM quest_subtitles qs
INDEXED BY idx_quest_subtitles_key {j_ch("quests", "q", "qs", "quest_id")} {j_ch(_DC, "dc", "q")}
{j_ch("chapters", "ch", "q", "chapter_id", True)} WHERE qs.channel = ?
AND qs.subtitle_key IN ({{{{ph}}}}) AND qs.doc_id_{{l}} IS NOT NULL{{ex}}
ORDER BY qs.subtitle_key, {{of}}, dc.sort_order, qs.seq_idx, qs.cutscene_id"""
_DL_REF_SQL = f"""SELECT dl.text_key, dl.collection_id, dl.dialog_node_id, dl.speaker_id,
dl.override_speaker_id, dl.title_speaker_id, dl.talk_role_type_id, dl.talk_role_id,
dl.doc_id_{{l}} AS doc_id, c.conv_key AS conversation_key, c.subquest_id, c.source_kind, c.talk_id,
c.talk_type, {{rc}} FROM dialogue_lines dl INDEXED BY idx_dialogue_lines_text_key
JOIN conversations c ON c.conversation_id = dl.conversation_id AND c.{{fl}} = 1
JOIN {_DC} dc ON dc.channel = ? AND dc.collection_id = dl.collection_id {sq.j_qc("dc")}
WHERE dl.text_key IN ({{{{ph}}}}) AND dl.{{fl}} = 1 AND dl.doc_id_{{l}} IS NOT NULL{{ex}}
ORDER BY dl.text_key, {{ok}}, {{of}}, dc.sort_order, dc.collection_id, c.seq_idx,
dl.seq_idx, dl.line_id"""
_LIST_ACT_SQL = f"""WITH ac AS (SELECT DISTINCT al.activity_id FROM activity_links al
JOIN {_DCC} dcc ON dcc.channel = al.channel
AND ((al.target_kind = 'activity_talk' AND dcc.collection_id = al.target_id)
OR (al.target_kind = 'quest' AND dcc.collection_id = ('quest:' || al.target_id)))
WHERE al.channel = ? AND {{acl}} UNION SELECT DISTINCT al.activity_id FROM activity_links al
JOIN quests q ON q.channel = al.channel AND CAST(q.chapter_id AS TEXT) = al.target_id
{j_ch(_DCC, "dcc", "q")} WHERE al.channel = ? AND al.target_kind = 'chapter' AND {{acl}})
SELECT a.activity_id, a.name_{{s}} AS title, COUNT(al.target_id) AS link_count,
CASE WHEN ac.activity_id IS NULL THEN NULL WHEN a.is_new = 1 THEN 'new' ELSE 'changed' END
AS changelog_status FROM activities a {j_ch("activity_links", "al", "a", "activity_id", True)}
LEFT JOIN ac ON ac.activity_id = a.activity_id WHERE a.channel = ?{{wx}}
GROUP BY a.activity_id, a.name_{{s}}, a.is_new, ac.activity_id ORDER BY a.activity_id"""
_CL_RED_CUE_SQL = f"""SELECT rvc.voice_dir, rvc.voice_token, SUM(rvc.voiced_line_count)
AS voiced_line_count, COUNT(DISTINCT rvc.collection_id) AS collection_count, MIN(rvc.sample_file)
AS sample_file FROM redacted_collection_voice_cues rvc {j_ch(_DCC, "dcc", "rvc")} {{js}}
WHERE {{wh}} GROUP BY rvc.voice_dir, rvc.voice_token
ORDER BY voiced_line_count DESC, collection_count DESC, rvc.voice_dir, rvc.voice_token"""
_Q_CTE = f"""WITH ch_min AS (SELECT q2.chapter_id, dc2.quest_family, MIN(dc2.sort_order) AS ms
FROM quests q2 {j_ch(_DC, "dc2", "q2")} WHERE q2.channel = ? AND q2.chapter_id IS NOT NULL
GROUP BY q2.chapter_id, dc2.quest_family) """
_Q_JOIN = """ LEFT JOIN ch_min ON ch_min.chapter_id = q.chapter_id
AND ch_min.quest_family IS dc.quest_family"""
_CH_IS_N = "(c.is_new = 1 OR (c.quest_count > 0 AND COALESCE(ch_cl.new_q, 0) = c.quest_count))"
_CH_CL_SEL = f"""WITH ch_cl AS (SELECT q.chapter_id, COUNT(*) AS changed_q,
SUM(dcc.is_new_collection = 1) AS new_q FROM quests q {j_ch(_DCC, "dcc", "q")}
WHERE q.channel = ? AND q.chapter_id IS NOT NULL AND {{acl}} GROUP BY q.chapter_id)
SELECT {{chc}}, c.num_chs AS _num_chs, CASE WHEN COALESCE(ch_cl.changed_q, 0) = 0 THEN NULL
WHEN {_CH_IS_N} THEN 'new' ELSE 'changed' END AS changelog_status FROM chapters c
LEFT JOIN ch_cl ON ch_cl.chapter_id = c.chapter_id"""
_OTHER_CL_SQL = f"""SELECT 1 FROM {_DCC} WHERE channel = ? AND collection_id = ?
AND is_new_collection = 0 AND (new_line_count_chs + new_line_count_en
+ modified_line_count_chs + modified_line_count_en) > 0 LIMIT 1"""
_CL_SPK_SQL = """SELECT dcs.collection_id, s.name_{s}, SUM({nc}), SUM({mc}),
MAX(dcs.is_metadata_fallback) FROM dialogue_changelog_speakers dcs
JOIN speakers s ON s.speaker_id = dcs.speaker_id
WHERE dcs.channel = ? AND dcs.collection_id IN ({{ph}}) AND s.name_{s} != ''
GROUP BY dcs.collection_id, s.name_{s}
HAVING SUM({nc}) > 0 OR SUM({mc}) > 0 OR MAX(dcs.is_metadata_fallback) = 1"""

type _Conn = sqlite3.Connection
type _Pool = SqliteConnectionPool
type _RF = sq.ResolvedTextFilter
type _Row = dict[str, object]
type _Rows = Sequence[_Row]
type _Strs = Sequence[str]
type _Ints = Sequence[int]
type _ObjSeq = Sequence[object]
type _OptKind = ct.CollectionKind | None
type _OptFam = ct.QuestFamily | None
type _OptStr = str | None
type _ChgF = ct.DialogueChangeFilter
type _OptInt = int | None
type _OptLoc = Locale | None
type _OptDids = Mapping[str, int] | None
type _Vars = tuple[bm.SpeakerVariantCount, ...]
type _BdRow = tuple[int, int, int, bool, _Vars, _Vars]
type _QSpec = tuple[str, list[str], list[object], str]
type _QEx = tuple[str, str, _ObjSeq]
type _Acts = list[m.ActivitySummary]
type _Spks = list[m.CollectionSpeakerBreakdown]
type _Cues = list[m.RedactedVoiceCueView]
type _QGrp = tuple[_Acts, _Spks, dict[str, int], _Cues]


class _Ctx(NamedTuple):
    ch: Channel
    loc: Locale
    sec: Locale | None
    sfx: str
    sec_sfx: str | None

    def dr[T: msgspec.Struct](self, t: type[T], *vals: object) -> T:
        return pack(t, self.ch, self.loc, *vals)

    def cv[T: msgspec.Struct](self, t: type[T], cid: str, *vals: object) -> T:
        return pack(t, self.ch, self.loc, self.sec, cid, *vals)


def _case_ord[K: str](col: str, order: Mapping[K, int]) -> str:
    ws = " ".join(f"WHEN {k!r} THEN {r}" for k, r in order.items())
    return f"CASE {col} {ws} ELSE {len(order)} END"


_ORD_KIND = _case_ord("dc.kind", ct.COLLECTION_KIND_ORDER)
_ORD_FAM = _case_ord("dc.quest_family", ct.QUEST_FAMILY_PRIORITY)


def _sec_obj[T: msgspec.Struct](r: _Row, cls: type[T]) -> T:
    return conv(cls, {k[10:]: v for k, v in r.items() if k.startswith("secondary_")})


def _dt_join(a: str, ctx: _Ctx, ruby: bool = False) -> tuple[str, str]:
    rb = ", d.ruby_json" if ruby else ""
    sc = f"{a}.doc_id_{ctx.sfx} AS doc_id, COALESCE(d.text, '') AS text{rb}"
    jn = f"LEFT JOIN distinct_texts d ON d.doc_id = {a}.doc_id_{ctx.sfx}"
    if ss := ctx.sec_sfx:
        srb = ", d2.ruby_json AS _srub" if ruby else ""
        sc += f", {a}.doc_id_{ss} AS secondary_doc_id, COALESCE(d2.text, '') AS secondary_text{srb}"
        jn += f" LEFT JOIN distinct_texts d2 ON d2.doc_id = {a}.doc_id_{ss}"
    return sc, jn


def _ch_cl_sel(loc: str) -> str:
    return _CH_CL_SEL.format(acl=sq.active_cl_sql("dcc", loc), chc=_CH_C.format(p="c.", l=loc))


def _coll_from(
    loc: str, with_cl: bool = False, extra: str = "", from_cl: bool = False, raw_cl: bool = False
) -> str:
    cl_c, acl = "", sq.active_cl_sql("dcc", loc)
    if with_cl:
        cond = f"dcc.collection_id IS NULL OR NOT {acl}" if raw_cl else "dcc.collection_id IS NULL"
        cl_c = (
            f", CASE WHEN {cond} THEN NULL WHEN dcc.is_new_collection = 1 "
            "THEN 'new' ELSE 'changed' END AS changelog_status"
        )
    if from_cl:
        frm, sa = f"FROM {_DCC} dcc {j_ch(_DC, 'dc', 'dcc')} {sq.j_qc('dcc')}", "dcc"
    else:
        cj = f" {j_ch(_DCC, 'dcc', 'dc', left=True)}{'' if raw_cl else f' AND {acl}'}"
        frm, sa = f"FROM {_DC} dc {sq.j_qc('dc')}{cj if with_cl else ''}", "dc"
    return f"""SELECT dc.collection_id, dc.kind, dc.quest_family, dc.sort_order, dc.source_id,
dc.title_{loc} AS title, dc.desc_{loc} AS desc, q.chapter_id, ch.num_{loc} AS chapter_num,
ch.title_{loc} AS chapter_title, q.quest_tag, q.series, {_SERIES_CNT}, dc.line_count,
dc.conversation_count, dc.redacted_line_count, {sq.SUB_CNT.format(a=sa)}{cl_c}{extra} {frm}"""


def _cl_filter(
    kind: _OptKind, fam: _OptFam, tag: _OptStr, base: str, joins: bool = False
) -> tuple[list[str], list[str], list[object], _OptStr]:
    ctag = sq.clean_str(tag)
    cls, ps = sq.collection_filter_sql(kind, fam, "dc.")
    js, out_p = ([j_ch(_DC, "dc", base)] if joins and cls else []), list[object](ps)
    if ctag is not None:
        if joins:
            js.append(j_ch("quests", "q", base))
        cls.append("q.quest_tag = ?")
        out_p.append(ctag)
    return js, cls, out_p, ctag


def _cl_coll_sql(loc: str, extra: str, tbl: str, base: str, cl_left: bool) -> str:
    return f"""SELECT dc.collection_id, dc.kind, CASE WHEN dc.kind IN ({_BOUNDED}) THEN 1 ELSE 0 END
AS is_bounded, dc.quest_family, dc.title_{loc} AS title, q.chapter_id, ch.num_{loc} AS chapter_num,
ch.title_{loc} AS chapter_title, COALESCE(dcc.is_new_collection, 0) AS is_new_collection, {extra}
FROM {tbl} {base} {j_ch(_DC, "dc", base)} {j_ch(_DCC, "dcc", base, left=cl_left)} {sq.j_qc("dc")}"""


def _add_search(
    raw_q: _OptStr, cls: list[str], ps: list[object], cols: _Strs, id_c: str, pfx: str
) -> None:
    if raw_q is None or not (rq := raw_q.strip()):
        return
    cid = id_c == "dc.source_id"
    subs = ["LOWER(dc.collection_id) = ?"] if cid else list[str]()
    out_p: list[object] = [rq.lower()] if cid else []
    if nq := normalize_for_search(rq).strip():
        pat = "%" + nq.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        subs.extend(f"{c} LIKE ? ESCAPE '\\'" for c in cols)
        out_p.extend((pat,) * len(cols))
    rid = rq[len(pfx) :].strip() if rq.lower().startswith(pfx) else rq
    if ct.is_ascii_int(rid) and (iv := int(rid)) <= _MAX_I64:
        subs.append(f"{id_c} = ?")
        out_p.append(iv)
    if subs:
        cls.append(f"({' OR '.join(subs)})")
        ps.extend(out_p)


def _attach_dag[L: msgspec.Struct, P: msgspec.Struct](
    prows: _Rows, pid_k: str, lrows: _Rows, lcls: type[L], pcls: type[P], with_ch: bool
) -> list[P]:
    by_p: dict[int, list[_Row]] = defaultdict(list)
    for r in lrows:
        by_p[as_int(r[pid_k])].append(r)
    for rs in by_p.values():
        n, nids = len(rs), [as_int(r["dialog_node_id"]) for r in rs]
        nls = [
            [nid + 1] if (raw := str(r["next_dialog_ids_json"])) == "+" else sq.decode_int_list(raw)
            for nid, r in zip(nids, rs, strict=True)
        ]
        iof = {nid: i for i, nid in reversed(list(enumerate(nids)))}
        fch, fpar, bks = ([list[int]() for _ in range(n)] for _ in range(3))
        for i, ns in enumerate(nls):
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
        sinks = [with_ch and bool(rs[i]["is_choice"]) and not (fch[i] or bks[i]) for i in range(n)]
        spine = {
            i: ns[0]
            for i, ch in enumerate(fch)
            if len(ch) > 1 and len(ns := [c for c in ch if not sinks[c]]) == 1
        }
        idom, idd, brd = dict[int, int](), [0] * n, [0] * n
        for i, ps in enumerate(fpar):
            if not ps:
                continue
            dom: _OptInt = ps[0]
            for p in ps[1:]:
                x, y = dom, cast("_OptInt", p)
                while x != y and x is not None and y is not None:
                    dx, dy = idd[x], idd[y]
                    x, y = (idom.get(x) if dx >= dy else x), (idom.get(y) if dy >= dx else y)
                if (dom := x if x == y else None) is None:
                    break
            if dom is not None:
                idom[i], idd[i] = dom, idd[dom] + 1
                brd[i] = brd[dom] + (len(ps) == 1 and len(fch[dom]) > 1 and spine.get(dom) != i)
        for r, nl, d, bk in zip(rs, nls, brd, bks, strict=True):
            r["next_dialog_ids"], r["branch_depth"], r["back_edge_ids"] = nl, d, bk
    for pr in prows:
        pr["lines"] = convert_rows(lcls, by_p.get(as_int(pr[pid_k]), ()))
    return convert_rows(pcls, prows)


def _fill_spks(conn: _Conn, rows: _Rows, loc: str, sec: _OptStr = None) -> None:
    sids = {as_int(r[k]) for r in rows for k in _SPK_COLS if r[k] is not None}
    names = sq.fetch_names(conn, "speakers", "speaker_id", sids, loc, sec)
    passes = ((0, ""), (1, "secondary_")) if sec else ((0, ""),)
    for r in rows:
        ps = [names.get(sid) if (sid := opt_int(r.get(k))) is not None else None for k in _SPK_COLS]
        for idx, pfx in passes:
            p, o, t = ((x[idx] or None) if x else None for x in ps)
            o = None if o == p else o
            r[f"{pfx}speaker_name"], r[f"{pfx}override_speaker_name"] = p, o
            r[f"{pfx}title_speaker_name"] = None if t in (p, o) else t


def _part[T: (m.ConversationView, m.SubtitleView, m.RedactedTalkView)](
    xs: Sequence[T], valid: set[int]
) -> tuple[dict[int, list[T]], list[T]]:
    g, un = defaultdict[int, list[T]](list), list[T]()
    for x in xs:
        (g[k] if (k := x.subquest_id) is not None and k in valid else un).append(x)
    return g, un


def _sort_spk(
    cnts: Mapping[str, int], fbs: Mapping[str, bool] | None = None
) -> list[tuple[str, int, bool]]:
    fb = fbs or {}
    its = ((n, c, c == 0 and fb.get(n, False)) for n, c in cnts.items())
    return sorted(its, key=lambda x: (x[2], -x[1], x[0]))


def _resolve_bds[T: (m.CollectionSpeakerBreakdown, m.ChangelogSpeakerBreakdown)](
    conn: _Conn, rows: Iterable[tuple[object, ...]], loc: str, cls: type[T], merge: bool = False
) -> dict[str, list[T]]:
    dv, dec, needed = bm.decode_speaker_variants, defaultdict[str, list[_BdRow]](list), set[int]()
    for r in rows:
        k, s = ("" if merge else str(r[0])), as_int(r[1])
        ovs, tvs = dv(str(r[5])), dv(str(r[6]))
        dec[k].append((s, as_int(r[2]), as_int(r[3]), bool(r[4]), ovs, tvs))
        needed.update((s, *(v.speaker_id for v in (*ovs, *tvs))))
    if not dec:
        return {}
    names = sq.fetch_names(conn, "speakers", "speaker_id", needed, loc)
    rsv, out = m.ResolvedSpeakerVariant, dict[str, list[T]]()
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
            items.append(pack(cls, pn, tc, mv.get(pn, 0), fb, ovl, tvl))
        out[k] = items
    return out


def _hyd_changes(conn: _Conn, rows: _Rows, ctx: _Ctx, src_c: _OptInt = None) -> None:
    if not rows:
        return
    slots = [(ctx.loc, ctx.sfx, "doc_id", "text", "change")]
    if ctx.sec is not None and ctx.sec_sfx is not None:
        s2 = (ctx.sec, ctx.sec_sfx, "secondary_doc_id", "secondary_text", "secondary_change")
        slots.append(s2)
    oids, ents = set[int](), list[tuple[int, int, object, _OptInt, str]]()
    if src_c is not None:
        by_k: dict[str, list[int]] = defaultdict(list)
        for ri, r in enumerate(rows):
            by_k[str(r["text_key"])].append(ri)
        for si, (tloc, _, dcol, _, _) in enumerate(slots):
            if ks := [str(r["text_key"]) for r in rows if r.get(dcol) is not None]:
                for tk, ck, oid, nid, dj in sq.fetch_cl_entries(conn, ctx.ch, tloc, src_c, ks):
                    oi, ni = opt_int(oid), as_int(nid)
                    if ck == "modified" and oi is not None:
                        oids.add(oi)
                    for ri in by_k.get(str(tk), ()):
                        if opt_int(rows[ri].get(dcol)) == ni:
                            ents.append((ri, si, ck, oi, str(dj)))
    else:
        by_lid = {as_int(r["line_id"]): ri for ri, r in enumerate(rows)}
        mks: dict[Locale, set[str]] = defaultdict(set)
        pend: list[tuple[int, int, str, object, _OptInt, int]] = []
        for lid, kc, ke, oc, oe in iter_chunked(conn, _CL_LINE_SQL, list(by_lid), (ctx.ch,)):
            ri = by_lid[as_int(lid)]
            r, tk = rows[ri], str(rows[ri]["text_key"])
            for si, (tloc, sfx, dcol, _, _) in enumerate(slots):
                k, oi = (kc, opt_int(oc)) if sfx == "chs" else (ke, opt_int(oe))
                if k is not None and (nid := opt_int(r.get(dcol))) is not None:
                    pend.append((ri, si, tk, k, oi, nid))
                    if k == "modified":
                        mks[tloc].add(tk)
                        if oi is not None:
                            oids.add(oi)
        cdiffs: dict[tuple[Locale, str, int, int], str] = {}
        ex = " AND change_kind = 'modified' AND diff_json != ''"
        for tloc, ks in mks.items():
            it = sq.fetch_cl_entries(conn, ctx.ch, tloc, bm.TEXT_SOURCE_TEXTMAP, sorted(ks), ex)
            for tk, _, oid, nid, dj in it:
                if oid is not None and nid is not None and dj:
                    cdiffs[(tloc, str(tk), as_int(oid), as_int(nid))] = str(dj)
        for ri, si, tk, k, oi, nid in pend:
            dj = cdiffs.get((slots[si][0], tk, oi, nid), "") if oi is not None else ""
            ents.append((ri, si, k, oi, dj))
    if not ents:
        return
    ots = sq.fetch_old_texts(conn, sorted(oids))
    for ri, si, ck, oi, dj in ents:
        tloc, _, _, tcol, ocol = slots[si]
        old_p = ots.get(oi) if oi is not None else None
        rows[ri][ocol] = sq.build_hit_change(ck, oi, str(rows[ri].get(tcol, "")), tloc, old_p, dj)


def _voices(
    conn: _Conn, nks: Sequence[tuple[int, int]], ch: Channel
) -> dict[tuple[int, int], list[m.DialogueVoiceRefView]]:
    if not nks:
        return {}
    by_ns: dict[int, set[int]] = defaultdict(set)
    for ns, nid in nks:
        by_ns[ns].add(nid)
    sql, vr = _VOICE_SQL.format(ch=ch.lower()), m.DialogueVoiceRefView
    out: dict[tuple[int, int], list[m.DialogueVoiceRefView]] = defaultdict(list)
    for ns, nids in by_ns.items():
        for nid, sf, g in iter_chunked(conn, sql, sorted(nids), (ns,)):
            out[(ns, as_int(nid))].append(vr(source_file=str(sf), gender=as_int(g)))
    return out


def _red_cues(conn: _Conn, cids: _Strs, ch: Channel) -> dict[str, _Cues]:
    out: dict[str, _Cues] = defaultdict(list)
    for r in sq.chunked_dicts(conn, _RED_CUE_SQL, cids, (ch,)) if cids else ():
        out[str(r["collection_id"])].append(conv(m.RedactedVoiceCueView, r))
    return out


def _red_vcnts(conn: _Conn, cids: _Strs, ch: Channel) -> dict[str, int]:
    rows = iter_chunked(conn, _RED_VCNT_SQL.format(ch=ch.lower()), cids, (ch,)) if cids else ()
    return {str(c): as_int(n) for c, n in rows}


def _attach_red(
    conn: _Conn, rows: _Rows, ch: Channel, rcol: str = "redacted_line_count"
) -> tuple[dict[str, int], dict[str, _Cues]]:
    rcids = [str(r["collection_id"]) for r in rows if as_int(r[rcol]) > 0]
    vm, cm = _red_vcnts(conn, rcids, ch), _red_cues(conn, rcids, ch)
    for r in rows:
        cid = str(r["collection_id"])
        r["redacted_voiced_line_count"], r["redacted_voice_cues"] = vm.get(cid, 0), cm.get(cid, [])
    return vm, cm


def _enrich_chaps(conn: _Conn, rows: _Rows, ctx: _Ctx, order: bool = False) -> list[_Row]:
    if not (out := _series.order_chapter_rows(rows) if order else list(rows)):
        return out
    tits, rser = defaultdict[int, list[str]](list), defaultdict[int, set[int]](set)
    rcids, all_r = defaultdict[int, list[str]](list), list[str]()
    cids = [as_int(r["chapter_id"]) for r in out]
    for chid, cid, rt, rs, rl in iter_chunked(conn, _CH_Q_SQL.format(s=ctx.sfx), cids, (ctx.ch,)):
        ci = as_int(chid)
        if t := str(rt).strip():
            tits[ci].append(t)
        if (sv := opt_int(rs)) is not None:
            rser[ci].add(sv)
        if as_int(rl) > 0:
            rcids[ci].append(s := str(cid))
            all_r.append(s)
    voiced = _red_vcnts(conn, all_r, ctx.ch)
    for r in out:
        ci = as_int(r["chapter_id"])
        r["quest_titles"] = list(dict.fromkeys(tits.get(ci, ())))
        r["series_ids"] = sorted(rser.get(ci, ()))
        r["redacted_voiced_line_count"] = sum(voiced.get(c, 0) for c in rcids.get(ci, ()))
    return out


def _hyd_red_talks(
    conn: _Conn, ctx: _Ctx, cid: str, limit: _OptInt = None, offset: int = 0
) -> list[m.RedactedTalkView]:
    if limit == 0:
        return []
    lsql = " LIMIT ? OFFSET ?" if (limit is not None or offset > 0) else ""
    ps: list[object] = [ctx.ch, cid, *((-1 if limit is None else limit, offset) if lsql else ())]
    if not (trows := sq.query_dicts(conn, _RTALK_SQL.format(s=ctx.sfx, lsql=lsql), ps)):
        return []
    sc = f", speaker_{ctx.sec_sfx} AS secondary_speaker_name" if ctx.sec_sfx else ""
    tids = [as_int(r["redacted_talk_id"]) for r in trows]
    lr = sq.chunked_dicts(conn, _RLINE_SQL.format(s=ctx.sfx, sc=sc), tids)
    vmap = _voices(
        conn, [(as_int(r["source_ns"]), as_int(r["dialog_node_id"])) for r in lr], ctx.ch
    )
    for r in lr:
        r["speaker_name"] = str(r["speaker_name"]) or None
        if ctx.sec_sfx:
            r["secondary_speaker_name"] = str(r["secondary_speaker_name"]) or None
        r["voices"] = vmap.get((as_int(r["source_ns"]), as_int(r["dialog_node_id"])), [])
    for tr in trows:
        hu, rm = bool(tr["has_unredacted_speakers"]), str(tr.get("msj") or "")
        tr["has_unredacted_speakers"] = hu
        tr["metadata_speakers"] = [] if hu or not rm else bm.decode_str_list(rm)
    return _attach_dag(trows, "redacted_talk_id", lr, m.RedactedLineView, m.RedactedTalkView, False)


def _hyd_convs(
    conn: _Conn, crows: list[_Row], ctx: _Ctx, rts: Mapping[int, str], inc_chg: bool = False
) -> list[m.ConversationView]:
    if not crows:
        return []
    nr, nd, meta = bm.VOICE_NS_REMINDER, bm.VOICE_NS_DIALOG, dict[int, tuple[str, int]]()
    for r in crows:
        ns = nr if r["source_kind"] == "reminder" else nd
        meta[as_int(r["conversation_id"])] = (str(r["conversation_key"]), ns)
    tc, tj = _dt_join("dl", ctx, ruby=True)
    lr = sq.chunked_dicts(conn, _DLINE_SQL.format(tc=tc, tj=tj, ch=ctx.ch.lower()), list(meta))
    _fill_spks(conn, lr, ctx.sfx, ctx.sec_sfx)
    if inc_chg:
        _hyd_changes(conn, lr, ctx)
    vkeys = [(meta[as_int(r["conversation_id"])][1], as_int(r["dialog_node_id"])) for r in lr]
    vmap = _voices(conn, vkeys, ctx.ch)
    for r in lr:
        ck, ns = meta[as_int(r["conversation_id"])]
        rtid = opt_int(r["talk_role_type_id"])
        r["conversation_key"] = ck
        r["talk_role_type"] = rts.get(rtid) if rtid is not None else None
        r["voices"] = vmap.get((ns, as_int(r["dialog_node_id"])), [])
        r["rubies"] = decode_ruby_annotations(str(r["ruby_json"])) if r["ruby_json"] else []
        if ctx.sec_sfx:
            r["secondary_rubies"] = decode_ruby_annotations(str(r["_srub"])) if r["_srub"] else []
            r["secondary"] = _sec_obj(r, m.DialogueLineSecondary)
    dec, qids = dict[int, tuple[bm.StoredConditionBadge, ...]](), set[int]()
    for r in crows:
        if (raw := str(r.get("conds_json") or "")) and (bs := bm.decode_condition_badges(raw)):
            dec[as_int(r["conversation_id"])] = bs
            qids.update(b.quest_id for b in bs if b.quest_id is not None)
    qtits: dict[int, str] = {}
    if qids:
        qsql = f"""SELECT collection_id, title_{ctx.sfx} FROM {_DC}
WHERE channel = ? AND collection_id IN ({{ph}})"""
        for cid, t in iter_chunked(conn, qsql, [f"quest:{q}" for q in sorted(qids)], (ctx.ch,)):
            if (ts := str(t)) and ct.is_ascii_int(rid := str(cid).removeprefix("quest:")):
                qtits[int(rid)] = ts
    ocol, is_chs = f"origin_label_{ctx.sfx}", ctx.sfx == "chs"

    def _cb(b: bm.StoredConditionBadge) -> m.ConditionBadgeView:
        qt = qtits.get(b.quest_id) if b.quest_id is not None else None
        lbl = (b.label_chs if is_chs else b.label_en) or None
        return pack(m.ConditionBadgeView, b.kind, b.quest_id, qt, b.level, lbl)

    for r in crows:
        r["conditions"] = [_cb(b) for b in dec.get(as_int(r["conversation_id"]), ())]
        r["origin_label"] = str(r.get(ocol) or "") or None
        r["has_dialog_chains"] = bool(r.get("has_dialog_chains"))
    return _attach_dag(crows, "conversation_id", lr, m.DialogueLineView, m.ConversationView, True)


def _fill_acts(conn: _Conn, db: _Pool, rows: _Rows, ctx: _Ctx, with_sec: bool = False) -> None:
    ca, qa = db.primary_activity_maps_by_channel[ctx.ch]
    aids: set[int] = set()
    for r in rows:
        cid = str(r["collection_id"])
        qid = opt_int(r.get("source_id" if r.get("collection_kind") == "quest" else "quest_id"))
        if (aid := opt_int(r.get("quest_activity_id"))) is None:
            lk = qa.get(qid) if qid is not None else None
            aid = lk[0] if lk else (ca[cid][0] if cid in ca else None)
        r["activity_id"] = aid
        if aid is not None:
            aids.add(aid)
    sec = ctx.sec_sfx if with_sec else None
    names = sq.fetch_names(conn, "activities", "activity_id", aids, ctx.sfx, sec, ctx.ch)
    for r in rows:
        pr = names.get(aid) if (aid := opt_int(r.get("activity_id"))) is not None else None
        r["activity_title"] = pr[0] if pr else None
        if sec:
            r["secondary_activity_title"] = pr[1] if pr else None


def fetch_refs_for_keys(
    conn: _Conn, db: _Pool, is_sub: bool, ks: _Strs, rf: _RF, loc: Locale, dids: _OptDids = None
) -> dict[str, list[m.DialogueLineRef]]:
    if not ks:
        return {}
    ch, lsfx = rf.channel, loc.lower()
    fcl, fp = sq.ref_filter_sql(rf, ch, is_sub=is_sub)
    ex, rc = ((" AND " + " AND ".join(fcl)) if fcl else ""), _REF_C.format(l=lsfx)
    if is_sub:
        sql = _SUB_REF_SQL.format(l=lsfx, rc=rc, ex=ex, of=_ORD_FAM)
    else:
        fl = f"in_{ch.lower()}"
        sql = _DL_REF_SQL.format(l=lsfx, rc=rc, fl=fl, ex=ex, ok=_ORD_KIND, of=_ORD_FAM)
    rts, by_k, kept = db.talk_role_types, defaultdict[str, list[_Row]](list), list[_Row]()
    for r in sq.chunked_dicts(conn, sql, ks, (ch,), fp):
        tk = str(r["text_key"])
        if dids is not None and as_int(r["doc_id"]) != dids.get(tk):
            continue
        if is_sub:
            r["jump_kind"], r["source_kind"] = "collection", "subtitle"
        else:
            k, rt = r["collection_kind"], opt_int(r["talk_role_type_id"])
            r["talk_role_type"] = rts.get(rt) if rt is not None else None
            jk = "conversation" if k == "talk_type" else "window"
            r["jump_kind"] = "collection" if k in ct.BOUNDED_COLLECTION_KINDS else jk
        by_k[tk].append(r)
        kept.append(r)
    if not kept:
        return {}
    if not is_sub:
        _fill_spks(conn, kept, lsfx)
    _fill_acts(conn, db, kept, _Ctx(ch, loc, None, lsfx, None))
    return {tk: convert_rows(m.DialogueLineRef, rs) for tk, rs in by_k.items()}


class DialogueService(sq.ServiceBase):
    def __init__(
        self,
        db_conn: _Pool,
        manifest: bm.Manifest,
        limits: m.QueryLimits = sq.DEFAULT_QUERY_LIMITS,
    ) -> None:
        self._db_conn, self._manifest, self._limits = db_conn, manifest, limits
        self._has_beta = manifest.latest_beta is not None

    def has_dialogue(self, channel: Channel = "REL") -> bool:
        return self._db_conn.has_dialogue(sq.validate_channel(channel))

    def _ctx(self, ch: Channel, loc: Locale, sec: _OptLoc = None) -> _Ctx:
        rsec = self._val_cl(ch, loc, sec)
        return _Ctx(ch, loc, rsec, loc.lower(), rsec.lower() if rsec else None)

    def _cf(self, cf: _ChgF) -> _ChgF:
        return sq.check_enum(cf, ("all", "changed", "new"), "change_filter")

    def _val_page(self, lim: _OptInt, off: int) -> None:
        sq.validate_bound(off, None, "offset")
        sq.validate_bound(lim, self._limits.max_collection_limit)

    def _load_convs(
        self, conn: _Conn, wh: str, ps: _ObjSeq, ctx: _Ctx, chg: bool = False, lim: bool = False
    ) -> list[m.ConversationView]:
        lsql = " LIMIT ? OFFSET ?" if lim else ""
        sql = (
            f"SELECT {_CONV_C.format(p='')} FROM conversations "
            f"WHERE {wh} ORDER BY seq_idx, conversation_id{lsql}"
        )
        rows = sq.query_dicts(conn, sql, ps)
        return _hyd_convs(conn, rows, ctx, self._db_conn.talk_role_types, chg)

    def _req_coll(
        self, conn: _Conn, ch: Channel, cid: str, cols: str, bnd: bool | None = None, op: str = ""
    ) -> tuple[object, ...]:
        sql = f"SELECT {cols} FROM {_DC} WHERE channel = ? AND collection_id = ?"
        if (row := conn.execute(sql, (ch, cid)).fetchone()) is None:
            raise KeyError(f"Dialogue collection not found: {cid!r}")
        if bnd is not None:
            is_b = str(row[0]) in ct.BOUNDED_COLLECTION_KINDS
            if bnd and not is_b:
                msg = "get_collection_content is only supported for bounded collections; "
                raise ValueError(f"{msg}use get_pool_page or get_pool_window for {cid!r}")
            if not bnd and is_b:
                raise ValueError(f"{op} is only supported for unbounded pool collections: {cid!r}")
        return cast("tuple[object, ...]", row)

    def _speakers(
        self, conn: _Conn, cids: _Strs, ctx: _Ctx, merge: bool = False
    ) -> dict[str, _Spks]:
        if not cids:
            return {}
        rows = iter_chunked(conn, _SPK_CNT_SQL, cids, (ctx.ch,))
        return _resolve_bds(conn, rows, ctx.sfx, m.CollectionSpeakerBreakdown, merge)

    def _acts(self, conn: _Conn, aids: _Ints, ctx: _Ctx) -> _Acts:
        if not aids:
            return []
        sql = _LIST_ACT_SQL.format(
            acl=sq.active_cl_sql("dcc", ctx.sfx),
            s=ctx.sfx,
            wx=" AND a.activity_id IN ({ph})",
        )
        rows = sq.chunked_dicts(conn, sql, sorted(set(aids)), (ctx.ch, ctx.ch, ctx.ch))
        return convert_rows(m.ActivitySummary, rows)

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
        acts = self._acts(conn, sorted(aids), ctx)
        atits = {a.activity_id: a.title for a in acts}
        cids = [str(qr["collection_id"]) for qr in qrs]
        vm, cm = _attach_red(conn, qrs, ctx.ch)
        for qr in qrs:
            aid = opt_int(qr["activity_id"])
            qr["activity_title"] = atits.get(aid) if aid is not None else None
        tots, smps = dict[tuple[str, str], int](), dict[tuple[str, str], str]()
        for cid in dict.fromkeys(cids):
            for c in cm.get(cid, ()):
                k = (c.voice_dir, c.voice_token)
                tots[k] = tots.get(k, 0) + c.voiced_line_count
                if k not in smps or c.sample_file < smps[k]:
                    smps[k] = c.sample_file
        it = sorted(tots.items(), key=lambda x: (-x[1], x[0]))
        cues = [pack(m.RedactedVoiceCueView, vd, vt, c, smps[(vd, vt)]) for (vd, vt), c in it]
        return acts, self._speakers(conn, cids, ctx, True).get("", []), vm, cues

    def browse_counts(self, *, channel: Channel = "REL") -> m.DialogueBrowseCounts:
        ch = self._ch(channel)
        ksql = f"SELECT kind, COUNT(*) FROM {_DC} WHERE channel = ? GROUP BY kind"
        with self._db_conn.acquire() as conn:
            r = sq.query_dicts(conn, _BROWSE_SQL, (ch,) * 5)[0]
            bk = {str(k): as_int(c) for k, c in conn.execute(ksql, (ch,))}
        for k in ("homeworld", "gcg", "role_combat", "npc"):
            r[k] = bk.get(k, 0)
        r["quests"], r["anecdotes"] = bk.get("quest", 0), bk.get("anecdote", 0)
        r["pools"] = bk.get("talk_type", 0) + bk.get("global_dialog", 0) + bk.get("reminder", 0)
        return conv(m.DialogueBrowseCounts, r)

    def _paged_colls(
        self, ctx: _Ctx, cf: _ChgF, qspec: _QSpec, pg: tuple[_OptInt, int], ex: _QEx = ("", "", ())
    ) -> tuple[m.DialogueChangeFilterCounts, int, list[m.CollectionSummary]]:
        (cfrm, cls, ps, ord_s), (lim, off), (cte, j_ex, c_ps) = qspec, pg, ex
        csql = f"""SELECT COUNT(*), COALESCE(SUM(dcc.collection_id IS NOT NULL), 0),
COALESCE(SUM(dcc.collection_id IS NOT NULL AND dcc.is_new_collection = 1), 0) {cfrm}
{j_ch(_DCC, "dcc", "dc", left=True)} AND {sq.active_cl_sql("dcc", ctx.sfx)}
WHERE {" AND ".join(cls)}"""
        icls = [*cls, *([c] if (c := _CHG_SQL.get(cf)) else [])]
        isql = f"""{cte}{_coll_from(ctx.sfx, True)}{j_ex} WHERE {" AND ".join(icls)}
ORDER BY {ord_s} LIMIT ? OFFSET ?"""
        with self._db_conn.acquire() as conn:
            r = conn.execute(csql, ps).fetchone()
            a, c_, n = (as_int(r[0]), as_int(r[1]), as_int(r[2])) if r else (0, 0, 0)
            tot = c_ if cf == "changed" else (n if cf == "new" else a)
            ips, skip = [*c_ps, *ps, -1 if lim is None else lim, off], lim == 0 or off > _MAX_I64
            its = [] if skip else sq.query_structs(conn, m.CollectionSummary, isql, ips)
        return m.DialogueChangeFilterCounts(all=a, changed=c_, new=n), tot, its

    def list_quests(
        self,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        quest_family: _OptFam = None,
        quest_tag: _OptStr = None,
        query: _OptStr = None,
        include_empty: bool = True,
        change_filter: _ChgF = "all",
        limit: _OptInt = 50,
        offset: int = 0,
    ) -> m.QuestListPage:
        ctx, cf = self._ctx(channel, locale), self._cf(change_filter)
        self._val_page(limit, offset)
        cls, ps = ["dc.channel = ?", "dc.kind = 'quest'"], list[object]([ctx.ch])
        if quest_family is not None:
            cls.append("dc.quest_family = ?")
            ps.append(sq.check_enum(quest_family, ct.QUEST_FAMILIES, "quest_family"))
        if tg := sq.clean_str(quest_tag):
            cls.append("q.quest_tag = ?")
            ps.append(tg)
        if not include_empty:
            cls.append(_NON_EMPTY_Q)
        qcs = (f"dc.title_{ctx.sfx}_norm", f"ch.title_{ctx.sfx}_norm", f"ch.num_{ctx.sfx}_norm")
        _add_search(query, cls, ps, qcs, "q.quest_id", "quest:")
        ord_s = (
            f"{_ORD_FAM}, COALESCE(ch_min.ms, dc.sort_order), (q.chapter_id IS NULL), "
            "q.chapter_id, q.chapter_seq_idx, dc.sort_order, dc.collection_id"
        )
        qsp = (f"FROM {_DC} dc {sq.j_qc('dc')}", cls, ps, ord_s)
        ex: _QEx = (_Q_CTE, _Q_JOIN, (ctx.ch,))
        cnts, tot, its = self._paged_colls(ctx, cf, qsp, (limit, offset), ex)
        return ctx.dr(m.QuestListPage, tot, limit, offset, its, cnts)

    def list_collections_page(
        self,
        kind: ct.CollectionKind,
        *,
        locale: Locale = "CHS",
        channel: Channel = "REL",
        query: _OptStr = None,
        change: _ChgF = "all",
        page: int = 1,
        limit: int = 50,
    ) -> m.CollectionListPage:
        ctx, cf = self._ctx(channel, locale), self._cf(change)
        sq.check_enum(kind, ct.COLLECTION_KIND_ORDER, "kind")
        sq.reject(page < 1, "page must be >= 1")
        sq.validate_bound(limit, self._limits.max_collection_limit)
        off, cls = (page - 1) * limit, ["dc.channel = ?", "dc.kind = ?"]
        ps: list[object] = [ctx.ch, kind]
        _add_search(query, cls, ps, (f"dc.title_{ctx.sfx}_norm",), "dc.source_id", f"{kind}:")
        qsp = (f"FROM {_DC} dc", cls, ps, "dc.sort_order, dc.collection_id")
        cnts, tot, its = self._paged_colls(ctx, cf, qsp, (limit, off))
        return pack(m.CollectionListPage, kind, its, tot, page, limit, cnts)

    def list_collections(
        self,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        kind: _OptKind = None,
        quest_family: _OptFam = None,
        change_filter: _ChgF = "all",
    ) -> list[m.CollectionSummary]:
        ctx, cf = self._ctx(channel, locale), self._cf(change_filter)
        fc, fp = sq.collection_filter_sql(kind, quest_family, "dc.")
        cls = ["dc.channel = ?", *fc, *([c] if (c := _CHG_SQL.get(cf)) else [])]
        sql = (
            f"{_coll_from(ctx.sfx, True)} WHERE {' AND '.join(cls)} "
            f"ORDER BY {_ORD_KIND}, {_ORD_FAM}, dc.sort_order, dc.collection_id"
        )
        return self._qs(m.CollectionSummary, sql, [ctx.ch, *fp])

    def get_collection_speakers(
        self, collection_id: str, *, channel: Channel = "REL", locale: Locale = "CHS"
    ) -> _Spks:
        ctx = self._ctx(channel, locale)
        with self._db_conn.acquire() as conn:
            self._req_coll(conn, ctx.ch, collection_id, "1")
            return self._speakers(conn, [collection_id], ctx).get(collection_id, [])

    def get_collection(
        self,
        collection_id: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        secondary_locale: _OptLoc = None,
        include_speakers: bool = True,
    ) -> m.CollectionDetail:
        ctx = self._ctx(channel, locale, secondary_locale)
        oloc: Locale = "EN" if locale == "CHS" else "CHS"
        osfx, ss = oloc.lower(), ctx.sec_sfx
        sec_c = (
            f", dc.title_{ss} AS secondary_title, dc.desc_{ss} AS secondary_desc, "
            f"ch.num_{ss} AS secondary_chapter_num, ch.title_{ss} AS secondary_chapter_title"
            if ss
            else ""
        )
        cl_c = ", ".join(
            f"COALESCE(dcc.{k}_line_count_{s}, 0) AS {p}changelog_{k}_line_count"
            for s, p in ((ctx.sfx, ""), (osfx, "counterpart_"))
            for k in ("new", "modified")
        )
        extra = f""", CASE WHEN dc.kind IN ({_BOUNDED}) THEN 1 ELSE 0 END AS is_bounded,
dc.voiced_line_count, q.chapter_seq_idx AS _cseq, COALESCE(dcc.is_new_collection, 0)
AS is_new_in_changelog, {cl_c}, COALESCE(dcc.redacted_line_count, 0)
AS changelog_redacted_line_count{sec_c}"""
        sql = f"""{_coll_from(ctx.sfx, True, extra, raw_cl=True)}
WHERE dc.channel = ? AND dc.collection_id = ?"""
        with self._db_conn.acquire() as conn:
            if not (rows := sq.query_dicts(conn, sql, (ctx.ch, collection_id))):
                raise KeyError(f"Dialogue collection not found: {collection_id!r}")
            r = rows[0]
            coll = conv(m.CollectionSummary, r)
            sref, cref, acts = None, None, list[m.ActivitySummary]()
            if coll.kind == "quest" and coll.source_id is not None:
                qid, chid, sidx = coll.source_id, coll.chapter_id, as_int(r["_cseq"] or 0)
                _, qa = self._db_conn.primary_activity_maps_by_channel[ctx.ch]
                if coll.series and coll.series > 0:
                    sc = _series.load_series_catalog(conn, ctx.ch, ctx.sfx, coll.series, q_acts=qa)
                    qs_ = cast("list[_Row]", sc[0]["quests"]) if sc else []
                    if sc and qid in (qids := [as_int(q["quest_id"]) for q in qs_]):
                        i = qids.index(qid)
                        pq, nq = (
                            (qids[i - 1] if i else None),
                            (qids[i + 1] if i + 1 < len(qids) else None),
                        )
                        sref = pack(
                            m.SeriesRef, coll.series, str(sc[0]["title"]), len(qids), i, pq, nq
                        )
                if chid is not None:
                    nq_s = """(SELECT quest_id FROM quests WHERE channel = c.channel
AND chapter_id = c.chapter_id AND chapter_seq_idx = ?)"""
                    chsql = f"""SELECT {_CH_C.format(p="c.", l=ctx.sfx)}, {nq_s} AS prev_quest_id,
{nq_s} AS next_quest_id FROM chapters c WHERE c.channel = ? AND c.chapter_id = ?"""
                    if ch_rs := sq.query_dicts(conn, chsql, (sidx - 1, sidx + 1, ctx.ch, chid)):
                        ch_rs[0]["seq_idx"] = sidx
                        cref = conv(m.ChapterRef, ch_rs[0])
                acts = self._acts(conn, qa.get(qid, ()), ctx)
            elif coll.kind == "activity_talk" and coll.source_id is not None:
                acts = self._acts(conn, [coll.source_id], ctx)
            och = "REL" if ctx.ch == "BETA" else ("BETA" if self._has_beta else None)
            o_cl = bool(och and conn.execute(_OTHER_CL_SQL, (och, collection_id)).fetchone())
            rt_p = (ctx.ch, collection_id)
            rtalks = sq.scalar_int(conn, _RED_TALK_CNT, rt_p) if coll.redacted_line_count else 0
            _attach_red(conn, [r], ctx.ch)
            spks = []
            if include_speakers:
                spks = self._speakers(conn, [collection_id], ctx).get(collection_id, [])
            sc_sql = f"""SELECT COUNT(DISTINCT s.name_{ctx.sfx}) FROM collection_speaker_counts csc
JOIN speakers s ON s.speaker_id = csc.speaker_id
WHERE csc.channel = ? AND csc.collection_id = ? AND s.name_{ctx.sfx} != ''"""
            scnt = len(spks) if include_speakers else sq.scalar_int(conn, sc_sql, rt_p)
        for k in ("new", "modified"):
            v = r[f"counterpart_changelog_{k}_line_count"]
            r[f"secondary_changelog_{k}_line_count"] = v if ctx.sec == oloc else 0
        r["channel"], r["locale"], r["collection"] = ctx.ch, locale, coll
        r["series_ref"], r["chapter"], r["activities"] = sref, cref, acts
        r["speaker_count"], r["redacted_talk_count"], r["counterpart_locale"] = scnt, rtalks, oloc
        r["other_channel_has_changelog"], r["speakers"] = o_cl, spks
        return conv(m.CollectionDetail, r)

    def get_collection_content(
        self,
        collection_id: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        secondary_locale: _OptLoc = None,
        include_changes: bool = False,
    ) -> m.BoundedCollectionContent:
        ctx, flag = self._ctx(channel, locale, secondary_locale), f"in_{channel.lower()}"
        with self._db_conn.acquire() as conn:
            cols = "kind, source_id, redacted_line_count"
            row = self._req_coll(conn, ctx.ch, collection_id, cols, True)
            kind, sid, rl = str(row[0]), opt_int(row[1]), as_int(row[2])
            wh = f"collection_id = ? AND {flag} = 1"
            convs = self._load_convs(conn, wh, (collection_id,), ctx, include_changes)
            rcues = _red_cues(conn, [collection_id], ctx.ch).get(collection_id, []) if rl else []
            rtalks = _hyd_red_talks(conn, ctx, collection_id) if rl else []
            if kind != "quest" or sid is None:
                return ctx.cv(m.FlatCollectionContent, collection_id, kind, convs, rtalks, rcues)
            ss, ssq = ctx.sec_sfx, ""
            if ss:
                ssq = f", desc_{ss} AS secondary_desc, step_desc_{ss} AS secondary_step_desc"
            sqsql = f"""SELECT subquest_id, quest_id, sub_order, desc_{ctx.sfx} AS desc,
step_desc_{ctx.sfx} AS step_desc{ssq} FROM subquests WHERE channel = ? AND quest_id = ?
ORDER BY sub_order, subquest_id"""
            sqrs = sq.query_dicts(conn, sqsql, (ctx.ch, sid))
            tc, tj = _dt_join("qs", ctx)
            sub_sql = f"""SELECT qs.cutscene_id, qs.subquest_id, qs.subtitle_key AS text_key, {tc},
qs.after_conv_seq_idx FROM quest_subtitles qs {tj} WHERE qs.channel = ? AND qs.quest_id = ?
ORDER BY qs.seq_idx, qs.cutscene_id, qs.subtitle_key"""
            srows = sq.query_dicts(conn, sub_sql, (ctx.ch, sid))
            if include_changes:
                _hyd_changes(conn, srows, ctx, bm.TEXT_SOURCE_SUBTITLE)
            if ss:
                for sr in srows:
                    sr["secondary"] = _sec_obj(sr, m.SubtitleSecondary)
            subs = convert_rows(m.SubtitleView, srows)
        sqids = {as_int(s["subquest_id"]) for s in sqrs}
        cby, uc = _part(convs, sqids)
        sby, us = _part(subs, sqids)
        rby, ur = _part(rtalks, sqids)
        for s in sqrs:
            i = as_int(s["subquest_id"])
            s["conversations"], s["subtitles"], s["redacted_talks"] = cby[i], sby[i], rby[i]
            if ss:
                s["secondary"] = _sec_obj(s, m.SubquestSecondary)
        sqs = convert_rows(m.SubquestView, sqrs)
        return ctx.cv(m.QuestCollectionContent, collection_id, sid, sqs, uc, us, ur, rcues)

    def get_pool_page(
        self,
        collection_id: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        limit: _OptInt = 50,
        offset: int = 0,
        secondary_locale: _OptLoc = None,
        changes_only: bool = False,
        speaker_name: _OptStr = None,
    ) -> m.PoolPageResponse:
        ctx, flag = self._ctx(channel, locale, secondary_locale), f"in_{channel.lower()}"
        self._val_page(limit, offset)
        speaker = speaker_name.strip() if speaker_name and speaker_name.strip() else None
        with self._db_conn.acquire() as conn:
            cols = "kind, conversation_count, redacted_line_count"
            row = self._req_coll(conn, ctx.ch, collection_id, cols, False, "get_pool_page")
            rl, slim = as_int(row[2]), -1 if limit is None else limit
            sids: list[int] | None = None
            if speaker is not None:
                s_sql = f"SELECT speaker_id FROM speakers WHERE {flag} = 1 AND name_{ctx.sfx} = ?"
                sids = [as_int(r[0]) for r in conn.execute(s_sql, (speaker,))]
            if sids == []:
                tot, convs = 0, []
            else:
                cls, ps = ["collection_id = ?", f"{flag} = 1"], list[object]([collection_id])
                if changes_only:
                    p_loc = f"dcl.change_kind_{ctx.sfx} IS NOT NULL"
                    s_loc = f"dcl.change_kind_{ctx.sec_sfx} IS NOT NULL"
                    pred = f"({p_loc} OR {s_loc})" if ctx.sec_sfx else p_loc
                    subq = f"""SELECT DISTINCT dl.conversation_id FROM dialogue_changelog_lines dcl
JOIN dialogue_lines dl ON dl.line_id = dcl.line_id WHERE dcl.channel = ?
AND dl.collection_id = ? AND dl.{flag} = 1 AND {pred}"""
                    cls.append(f"conversation_id IN ({subq})")
                    ps.extend((ctx.ch, collection_id))
                if sids:
                    ph = ", ".join("?" * len(sids))
                    cls.append(
                        f"EXISTS (SELECT 1 FROM dialogue_lines dl "
                        f"WHERE dl.conversation_id = conversations.conversation_id "
                        f"AND dl.{flag} = 1 AND dl.speaker_id IN ({ph}))"
                    )
                    ps.extend(sids)
                wh = " AND ".join(cls)
                if changes_only or sids:
                    tot = sq.scalar_int(conn, f"SELECT COUNT(*) FROM conversations WHERE {wh}", ps)
                else:
                    tot = as_int(row[1])
                skip = limit == 0 or tot == 0
                convs = (
                    []
                    if skip
                    else self._load_convs(conn, wh, (*ps, slim, offset), ctx, changes_only, True)
                )
            rcues = _red_cues(conn, [collection_id], ctx.ch).get(collection_id, []) if rl else []
        v = (tot, limit, offset, changes_only, speaker, convs, [], rcues)
        return ctx.cv(m.PoolPageResponse, collection_id, *v)

    def get_redacted_talks_page(
        self,
        collection_id: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        limit: _OptInt = 50,
        offset: int = 0,
        secondary_locale: _OptLoc = None,
    ) -> m.RedactedTalksPageResponse:
        ctx = self._ctx(channel, locale, secondary_locale)
        self._val_page(limit, offset)
        with self._db_conn.acquire() as conn:
            rl = as_int(self._req_coll(conn, ctx.ch, collection_id, "redacted_line_count")[0])
            tot = sq.scalar_int(conn, _RED_TALK_CNT, (ctx.ch, collection_id)) if rl else 0
            need = rl and limit != 0 and tot
            talks = _hyd_red_talks(conn, ctx, collection_id, limit, offset) if need else []
        return ctx.cv(m.RedactedTalksPageResponse, collection_id, tot, limit, offset, talks)

    def get_pool_window(
        self,
        collection_id: str,
        dialog_node_id: int,
        *,
        channel: Channel = "REL",
        radius: int = 25,
        locale: Locale = "CHS",
        secondary_locale: _OptLoc = None,
        include_changes: bool = False,
    ) -> m.PoolWindowResponse:
        ctx, flag = self._ctx(channel, locale, secondary_locale), f"in_{channel.lower()}"
        sq.validate_bound(radius, self._limits.max_pool_radius, "radius")
        with self._db_conn.acquire() as conn:
            cols = "kind, conversation_count"
            row = self._req_coll(conn, ctx.ch, collection_id, cols, False, "get_pool_window")
            tot = as_int(row[1])
            q = _POOL_TGT_SQL.format(fl=flag)
            if (tgt := conn.execute(q, (collection_id, dialog_node_id)).fetchone()) is None:
                msg = f"Dialog node {dialog_node_id} not found in collection {collection_id!r}"
                raise KeyError(msg)
            tnode, tkey, cen = as_int(tgt[0]), str(tgt[1]), as_int(tgt[2])
            wh = f"collection_id = ? AND {flag} = 1 AND seq_idx >= ? AND seq_idx <= ?"
            ps = (collection_id, cen - radius, cen + radius)
            convs = self._load_convs(conn, wh, ps, ctx, include_changes)
        s0, s1 = (convs[0].seq_idx, convs[-1].seq_idx) if convs else (cen, cen)
        v1 = (ctx.ch, collection_id, ctx.loc, ctx.sec, tnode, tkey)
        return pack(m.PoolWindowResponse, *v1, radius, s0, s1, tot, convs)

    def get_conversation(
        self,
        conversation_key: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        secondary_locale: _OptLoc = None,
    ) -> m.ConversationResponse:
        ctx = self._ctx(channel, locale, secondary_locale)
        ss = ctx.sec_sfx

        def _sqc(s: str, p: str = "") -> str:
            pre = "CASE WHEN c.subquest_id IS NOT NULL THEN"
            return ", ".join(
                f"{pre} COALESCE(sq.{k}_{s}, '') END AS {p}subquest_{k}"
                for k in ("desc", "step_desc")
            )

        sc = ""
        if ss:
            sc = f""", dc.title_{ss} AS secondary_collection_title,
ch.num_{ss} AS secondary_chapter_num, ch.title_{ss} AS secondary_chapter_title,
{_sqc(ss, "secondary_")}"""
        sql = f"""SELECT {_CONV_C.format(p="c.")}, {_REF_C.format(l=ctx.sfx)}, q.quest_id,
{_sqc(ctx.sfx)}{sc} FROM conversations c JOIN {_DC} dc ON dc.channel = ?
AND dc.collection_id = c.collection_id {sq.j_qc("dc")} LEFT JOIN subquests sq
ON sq.channel = dc.channel AND sq.subquest_id = c.subquest_id
WHERE c.conv_key = ? AND c.in_{ctx.ch.lower()} = 1"""
        with self._db_conn.acquire() as conn:
            if not (rows := sq.query_dicts(conn, sql, (ctx.ch, conversation_key))):
                raise KeyError(f"Conversation not found: {conversation_key!r}")
            r = rows[0]
            _fill_acts(conn, self._db_conn, [r], ctx, True)
            r["conversation"] = _hyd_convs(conn, [r], ctx, self._db_conn.talk_role_types)[0]
            r["channel"], r["locale"], r["secondary_locale"] = ctx.ch, locale, ctx.sec
            if ss:
                r["secondary"] = _sec_obj(r, m.ConversationContextSecondary)
        return conv(m.ConversationResponse, r)

    def list_chapters(
        self,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        quest_family: _OptFam = None,
        chapter_style: _OptStr = None,
        change_filter: _ChgF = "all",
    ) -> list[m.ChapterSummary]:
        ctx, cf = self._ctx(channel, locale), self._cf(change_filter)
        cls, ps = ["c.channel = ?"], list[object]([ctx.ch, ctx.ch])
        if quest_family is not None:
            cls.append("c.quest_family = ?")
            ps.append(sq.check_enum(quest_family, ct.QUEST_FAMILIES, "quest_family"))
        if chapter_style is not None:
            cls.append("c.chapter_style = ?")
            ps.append(chapter_style)
        if cf != "all":
            cls.append(
                f"COALESCE(ch_cl.changed_q, 0) > 0{f' AND {_CH_IS_N}' if cf == 'new' else ''}"
            )
        cf_ord = _case_ord("c.quest_family", ct.QUEST_FAMILY_PRIORITY)
        sql = f"{_ch_cl_sel(ctx.sfx)} WHERE {' AND '.join(cls)} ORDER BY {cf_ord}, c.chapter_id"
        with self._db_conn.acquire() as conn:
            ord_ = _enrich_chaps(conn, sq.query_dicts(conn, sql, ps), ctx, True)
        return convert_rows(m.ChapterSummary, ord_)

    def get_chapter(
        self, chapter_id: int, *, channel: Channel = "REL", locale: Locale = "CHS"
    ) -> m.ChapterResponse:
        ctx = self._ctx(channel, locale)
        base = f"{_ch_cl_sel(ctx.sfx)} WHERE c.channel = ? "
        q_ex = ", q.quest_id, q.chapter_seq_idx AS seq_idx, q.activity_id"
        qsql = (
            f"{_coll_from(ctx.sfx, True, extra=q_ex)} WHERE dc.channel = ? AND q.chapter_id = ? "
            "ORDER BY q.chapter_seq_idx, q.quest_id"
        )
        asql = (
            "SELECT activity_id FROM activity_links WHERE channel = ? "
            "AND target_kind = 'chapter' AND target_id = ?"
        )
        with self._db_conn.acquire() as conn:
            if not (
                chrs := sq.query_dicts(
                    conn, f"{base}AND c.chapter_id = ?", (ctx.ch, ctx.ch, chapter_id)
                )
            ):
                raise KeyError(f"Chapter not found: {chapter_id}")
            chap = conv(m.ChapterSummary, _enrich_chaps(conn, chrs, ctx)[0])
            qrs = sq.query_dicts(conn, qsql, (ctx.ch, chapter_id))
            ch_a = [as_int(r[0]) for r in conn.execute(asql, (ctx.ch, str(chapter_id)))]
            acts, spks, _, cues = self._hyd_qgrp(conn, qrs, ctx, ch_a)
            sibs, rel, gid, gids = list[_Row](), None, None, set[int]()
            if chap.group_id is not None:
                gsql = f"{base}AND c.group_id = ? ORDER BY c.chapter_id"
                if len(cs := sq.query_dicts(conn, gsql, (ctx.ch, ctx.ch, chap.group_id))) >= 2:
                    sibs, rel, gid = cs, "group", chap.group_id
                    gids = {as_int(r["chapter_id"]) for r in cs}
            ssql = (
                "SELECT DISTINCT chapter_id FROM quests WHERE channel = ? AND series = ? "
                "AND chapter_id IS NOT NULL ORDER BY chapter_id"
            )
            in_sql = f"{base}AND c.chapter_id IN ({{ph}}) ORDER BY c.chapter_id"
            for sid in chap.series_ids:
                cids = [as_int(r[0]) for r in conn.execute(ssql, (ctx.ch, sid))]
                if len(cids) < 2 or (sibs and not (set(cids) > gids)):
                    continue
                cs = sq.chunked_dicts(conn, in_sql, cids, (ctx.ch, ctx.ch))
                if len(cs) >= 2 and (not sibs or len(cs) > len(sibs)):
                    sibs, rel, gid = cs, "series", None
                    break
            ord_ = _enrich_chaps(conn, sibs, ctx, True) if sibs else []
            for r in ord_:
                qts = cast("list[str]", r["quest_titles"])
                r["primary_quest_title"] = _series.select_primary_quest_title(qts)
            s_out = convert_rows(m.ChapterSiblingRef, ord_)
        qs = convert_rows(m.ChapterQuestSummary, qrs)
        v1 = (chap, qs, spks, acts, chap.redacted_voiced_line_count)
        return ctx.dr(m.ChapterResponse, *v1, cues, s_out, rel, gid, chap.series_ids)

    def list_quest_series(
        self,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        quest_family: _OptFam = None,
        change_filter: _ChgF = "all",
    ) -> list[m.QuestSeriesSummary]:
        ctx, cf = self._ctx(channel, locale), self._cf(change_filter)
        if quest_family is not None:
            sq.check_enum(quest_family, ct.QUEST_FAMILIES, "quest_family")
        with self._db_conn.acquire() as conn:
            _, qa = self._db_conn.primary_activity_maps_by_channel[ctx.ch]
            cat = _series.load_series_catalog(conn, ctx.ch, ctx.sfx, inc_cl=True, q_acts=qa)
            filt, rcids = list[_Row](), list[str]()
            for e in cat:
                fams = cast("list[ct.QuestFamily]", e["quest_families"])
                if quest_family is not None and quest_family not in fams:
                    continue
                st = e["changelog_status"]
                if (cf == "changed" and not st) or (cf == "new" and st != "new"):
                    continue
                filt.append(e)
                if as_int(e["redacted_line_count"]) > 0:
                    qs_ = cast("list[_Row]", e["quests"])
                    rcids.extend(
                        str(q["collection_id"]) for q in qs_ if as_int(q["redacted_line_count"]) > 0
                    )
            voiced = _red_vcnts(conn, rcids, ctx.ch)
        for e in filt:
            qs = cast("list[_Row]", e["quests"])
            e["redacted_voiced_line_count"] = sum(
                voiced.get(str(q["collection_id"]), 0) for q in qs
            )
        return convert_rows(m.QuestSeriesSummary, filt)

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
            qrs = cast("list[_Row]", e["quests"])
            for idx, q in enumerate(qrs):
                q["seq_idx"] = idx
            aids = cast("list[int]", e["activity_ids"])
            acts, spks, vm, cues = self._hyd_qgrp(conn, qrs, ctx, aids)
        e["redacted_voiced_line_count"] = sum(vm.get(str(q["collection_id"]), 0) for q in qrs)
        qs = convert_rows(m.QuestSeriesQuest, qrs)
        return ctx.dr(m.QuestSeriesResponse, conv(m.QuestSeriesSummary, e), qs, spks, cues, acts)

    def list_activities(
        self, *, channel: Channel = "REL", locale: Locale = "CHS", change_filter: _ChgF = "all"
    ) -> _Acts:
        ctx, cf = self._ctx(channel, locale), self._cf(change_filter)
        w1 = " AND ac.activity_id IS NOT NULL" if cf != "all" else ""
        w2 = " AND a.is_new = 1" if cf == "new" else ""
        sql = _LIST_ACT_SQL.format(acl=sq.active_cl_sql("dcc", ctx.sfx), s=ctx.sfx, wx=w1 + w2)
        return self._qs(m.ActivitySummary, sql, (ctx.ch, ctx.ch, ctx.ch))

    def get_activity(
        self, activity_id: int, *, channel: Channel = "REL", locale: Locale = "CHS"
    ) -> m.ActivityResponse:
        ctx = self._ctx(channel, locale)
        ch_ord = _case_ord("c.quest_family", ct.QUEST_FAMILY_PRIORITY)
        chsql = f"""{_ch_cl_sel(ctx.sfx)} JOIN activity_links al ON al.channel = c.channel
AND CAST(c.chapter_id AS TEXT) = al.target_id WHERE al.channel = ? AND al.activity_id = ?
AND al.target_kind = 'chapter' ORDER BY {ch_ord}, c.chapter_id"""
        qsql = f"""{_coll_from(ctx.sfx, True)} JOIN activity_links al ON al.channel = dc.channel
AND al.target_kind = 'quest' AND al.target_id = CAST(q.quest_id AS TEXT)
WHERE dc.channel = ? AND al.activity_id = ? ORDER BY {_ORD_FAM}, dc.sort_order, dc.collection_id"""
        dsql = f"{_coll_from(ctx.sfx, True)} WHERE dc.channel = ? AND dc.collection_id = ?"
        with self._db_conn.acquire() as conn:
            if not (ar := self._acts(conn, [activity_id], ctx)):
                raise KeyError(f"Activity not found: {activity_id}")
            act = ar[0]
            ch_rs = sq.query_dicts(conn, chsql, (ctx.ch, ctx.ch, activity_id))
            chrs = _enrich_chaps(conn, ch_rs, ctx, True)
            qs = sq.query_structs(conn, m.CollectionSummary, qsql, (ctx.ch, activity_id))
            ap = (ctx.ch, f"activity_talk:{activity_id}")
            dir_ = sq.query_structs(conn, m.CollectionSummary, dsql, ap)
        cs, dt = convert_rows(m.ChapterSummary, chrs), (dir_[0] if dir_ else None)
        return pack(
            m.ActivityResponse,
            ctx.ch,
            act.activity_id,
            ctx.loc,
            act.title,
            cs,
            qs,
            dt,
            act.changelog_status,
        )

    def _qtags(
        self, ctx: _Ctx, cf: _ChgF = "all", cl_only: bool = False, fam: _OptFam = None
    ) -> list[m.QuestTagSummary]:
        acl = sq.active_cl_sql("dcc", ctx.sfx)
        cls, ps = ["q.channel = ?", "q.quest_tag IS NOT NULL"], list[object]([ctx.ch])
        if cl_only:
            cls.append(acl)
            if fam is not None:
                cls.append("dc.quest_family = ?")
                ps.append(sq.check_enum(fam, ct.QUEST_FAMILIES, "quest_family"))
            frm = f"FROM quests q {j_ch(_DC, 'dc', 'q')} {j_ch(_DCC, 'dcc', 'q')}"
            ex = ", 0 AS changed_quest_count, 0 AS new_quest_count"
        else:
            jd = f"{j_ch(_DC, 'dc', 'q')} {j_ch(_DCC, 'dcc', 'q', left=True)} AND {acl}"
            frm = f"FROM quests q {jd}"
            ex = """, COALESCE(SUM(dcc.collection_id IS NOT NULL), 0) AS changed_quest_count,
COALESCE(SUM(dcc.collection_id IS NOT NULL AND dcc.is_new_collection = 1), 0) AS new_quest_count"""
        sql = f"""SELECT q.quest_tag AS tag, COUNT(*) AS quest_count,
COALESCE(SUM(dc.line_count), 0) AS line_count, GROUP_CONCAT(DISTINCT dc.quest_family) AS fams{ex}
{frm} WHERE {" AND ".join(cls)} GROUP BY q.quest_tag ORDER BY quest_count DESC, q.quest_tag"""
        fp, kept = ct.QUEST_FAMILY_PRIORITY, list[_Row]()
        for r in self._qd(sql, ps):
            qc, cc = as_int(r["quest_count"]), as_int(r["changed_quest_count"])
            nc = as_int(r["new_quest_count"])
            if not cl_only:
                st = "new" if nc > 0 and nc == qc else ("changed" if cc > 0 else None)
                if (cf == "changed" and st is None) or (cf == "new" and st != "new"):
                    continue
                r["changelog_status"] = st
            raw_f = {t.strip() for t in str(r["fams"] or "").split(",") if t.strip()}
            r["quest_families"] = sorted(raw_f, key=lambda x: fp.get(x, len(fp)))
            kept.append(r)
        return convert_rows(m.QuestTagSummary, kept)

    def list_quest_tags(
        self, *, channel: Channel = "REL", locale: Locale = "CHS", change_filter: _ChgF = "all"
    ) -> list[m.QuestTagSummary]:
        return self._qtags(self._ctx(channel, locale), self._cf(change_filter))

    def changelog_quest_tags(
        self, *, channel: Channel = "REL", locale: Locale = "CHS", quest_family: _OptFam = None
    ) -> list[m.QuestTagSummary]:
        return self._qtags(self._ctx(channel, locale), cl_only=True, fam=quest_family)

    def changelog_summary_counts(
        self, *, channel: Channel = "REL"
    ) -> m.DialogueChangelogSummaryCounts:
        ch = self._ch(channel)
        cs = ", ".join(
            f"(SELECT COUNT(*) FROM {_DCC} dcc WHERE dcc.channel = ? "
            f"AND {sq.active_cl_sql('dcc', lc)}) AS collections_{lc}"
            for lc in ("chs", "en")
        )
        ss = ", ".join(
            f"COUNT(DISTINCT CASE WHEN s.name_{lc} != '' AND (dcs.new_line_count_{lc} > 0 "
            f"OR dcs.is_metadata_fallback = 1) THEN s.name_{lc} END) AS added_speakers_{lc}"
            for lc in ("chs", "en")
        )
        sql = f"""SELECT {cs}, {ss} FROM dialogue_changelog_speakers dcs
JOIN speakers s ON s.speaker_id = dcs.speaker_id WHERE dcs.channel = ?
AND (dcs.new_line_count_chs + dcs.new_line_count_en + dcs.is_metadata_fallback) > 0"""
        return self._qs(m.DialogueChangelogSummaryCounts, sql, (ch, ch, ch))[0]

    def get_quest_tag(
        self, tag: str, *, channel: Channel = "REL", locale: Locale = "CHS"
    ) -> m.QuestTagResponse:
        ctx = self._ctx(channel, locale)
        sql = f"""{_coll_from(ctx.sfx, True, extra=", q.quest_id")} WHERE dc.channel = ?
AND q.quest_tag IS NOT NULL AND q.quest_tag = ?
ORDER BY q.chapter_id IS NULL, q.chapter_id, q.chapter_seq_idx, q.quest_id"""
        if not (qs := self._qs(m.QuestTagQuest, sql, (ctx.ch, tag))):
            raise KeyError(f"Quest tag not found: {tag!r}")
        st: ct.DialogueChangelogStatus | None = (
            "new"
            if all(q.changelog_status == "new" for q in qs)
            else ("changed" if any(q.changelog_status is not None for q in qs) else None)
        )
        return m.QuestTagResponse(
            channel=ctx.ch, tag=tag, locale=locale, quests=qs, changelog_status=st
        )

    def changelog(
        self,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        kind: _OptKind = None,
        quest_family: _OptFam = None,
        quest_tag: _OptStr = None,
        change_kind: ct.ChangeKind | None = None,
    ) -> m.DialogueChangelogResponse:
        ctx = self._ctx(channel, locale)
        if change_kind is not None:
            sq.check_enum(change_kind, sq.CHANGE_KINDS, "change_kind")
        _, fc, fp, ctag = _cl_filter(kind, quest_family, quest_tag, "dcc")
        nc, mc = f"dcc.new_line_count_{ctx.sfx}", f"dcc.modified_line_count_{ctx.sfx}"
        kp = f"{mc} > 0" if change_kind == "modified" else sq.active_cl_sql("dcc", ctx.sfx)
        if change_kind == "added":
            kp = f"({nc} > 0 OR dcc.redacted_line_count > 0)"
        mord = f"CASE WHEN {mc} > 0 THEN 0 ELSE 1 END, " if change_kind is None else ""
        extra = f""", q.quest_id, q.activity_id AS quest_activity_id, dcc.is_new_collection,
{nc} AS new_line_count, {mc} AS modified_line_count, dcc.redacted_line_count AS cl_red"""
        sql = f"""{_coll_from(ctx.sfx, extra=extra, from_cl=True)}
WHERE {" AND ".join(("dcc.channel = ?", *fc, kp))}
ORDER BY CASE WHEN dc.kind IN ({_BOUNDED}) THEN 0 ELSE 1 END, dcc.is_new_collection,
{mord}{_ORD_KIND}, {_ORD_FAM}, dc.sort_order, dc.collection_id"""
        with self._db_conn.acquire() as conn:
            rows = sq.query_dicts(conn, sql, [ctx.ch, *fp])
            _fill_acts(conn, self._db_conn, rows, ctx)
            _attach_red(conn, rows, ctx.ch, "cl_red")
            cids = [str(r["collection_id"]) for r in rows]
            n_c, m_c = f"dcs.new_line_count_{ctx.sfx}", f"dcs.modified_line_count_{ctx.sfx}"
            sp_sql = _CL_SPK_SQL.format(s=ctx.sfx, nc=n_c, mc=m_c)
            sraw = list(iter_chunked(conn, sp_sql, cids, (ctx.ch,))) if cids else []
        slc = m.SpeakerLineCount
        asp: dict[str, list[m.SpeakerLineCount]] = defaultdict(list)
        msp: dict[str, list[m.SpeakerLineCount]] = defaultdict(list)
        for rc, rpn, rn, rm, rfb in sraw:
            cid, pn, n, m_, fb = str(rc), str(rpn), as_int(rn), as_int(rm), bool(rfb)
            if n > 0 or fb:
                asp[cid].append(pack(slc, pn, n, n == 0 and fb))
            if m_ > 0:
                msp[cid].append(pack(slc, pn, m_, False))
        for vs in (*asp.values(), *msp.values()):
            vs.sort(key=lambda x: (x.is_metadata_fallback, -x.line_count, x.name))
        for r in rows:
            cid, coll = str(r["collection_id"]), conv(m.CollectionSummary, r)
            r["collection"], r["is_bounded"] = coll, coll.kind in ct.BOUNDED_COLLECTION_KINDS
            r["redacted_line_count"] = as_int(r["cl_red"])
            r["added_speakers"], r["modified_speakers"] = asp.get(cid, []), msp.get(cid, [])
        fver, tver = sq.manifest_versions(self._manifest, ctx.ch)
        ents = convert_rows(m.DialogueChangelogEntry, rows)
        v = (fver, tver, kind, quest_family, ctag, change_kind, ents)
        return ctx.dr(m.DialogueChangelogResponse, *v)

    def changelog_added_speakers(
        self,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        kind: _OptKind = None,
        quest_family: _OptFam = None,
        quest_tag: _OptStr = None,
    ) -> list[m.ChangelogSpeakerBreakdown]:
        ctx = self._ctx(channel, locale)
        js, fc, fp, _ = _cl_filter(kind, quest_family, quest_tag, "dcs", True)
        nc, vc = f"dcs.new_line_count_{ctx.sfx}", f"dcs.new_voiced_line_count_{ctx.sfx}"
        wh = " AND ".join(("dcs.channel = ?", *fc, f"({nc} > 0 OR dcs.is_metadata_fallback = 1)"))
        sql = f"""SELECT '', dcs.speaker_id, {nc}, {vc}, dcs.is_metadata_fallback,
dcs.override_variants_json, dcs.title_variants_json
FROM dialogue_changelog_speakers dcs {" ".join(js)} WHERE {wh}"""
        with self._db_conn.acquire() as conn:
            rows = cast("sq.RowIter", conn.execute(sql, [ctx.ch, *fp]))
            return _resolve_bds(conn, rows, ctx.sfx, m.ChangelogSpeakerBreakdown, True).get("", [])

    def changelog_speaker_collections(
        self,
        speaker_name: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        kind: _OptKind = None,
        quest_family: _OptFam = None,
        quest_tag: _OptStr = None,
    ) -> list[m.ChangelogSpeakerCollection]:
        ctx = self._ctx(channel, locale)
        if not (cleaned := speaker_name.strip()):
            return []
        _, fc, fp, _ = _cl_filter(kind, quest_family, quest_tag, "dcs")
        nc, vc = f"dcs.new_line_count_{ctx.sfx}", f"dcs.new_voiced_line_count_{ctx.sfx}"
        mc = f"dcs.modified_line_count_{ctx.sfx}"
        extra = f"""SUM({nc}) AS new_line_count, SUM({vc}) AS new_voiced_line_count,
SUM({mc}) AS modified_line_count, COALESCE(dcc.redacted_line_count, 0) AS redacted_line_count"""
        cls = ["dcs.channel = ?", f"s.name_{ctx.sfx} = ?", *fc]
        sql = f"""{_cl_coll_sql(ctx.sfx, extra, "dialogue_changelog_speakers", "dcs", True)}
JOIN speakers s ON s.speaker_id = dcs.speaker_id WHERE {" AND ".join(cls)} GROUP BY dc.collection_id
HAVING SUM({nc}) > 0 OR SUM({mc}) > 0 OR MAX(dcs.is_metadata_fallback) = 1
ORDER BY new_line_count DESC, modified_line_count DESC, {_CL_TAIL}"""
        return self._qs(m.ChangelogSpeakerCollection, sql, [ctx.ch, cleaned, *fp])

    def has_changelog_redacted_voice_cues(self, *, channel: Channel = "REL") -> bool:
        sql = (
            f"SELECT 1 FROM redacted_collection_voice_cues rvc {j_ch(_DCC, 'dcc', 'rvc')} "
            "WHERE rvc.channel = ? AND dcc.redacted_line_count > 0 LIMIT 1"
        )
        return bool(self._qd(sql, (self._ch(channel),)))

    def changelog_redacted_voice_cues(
        self,
        *,
        channel: Channel = "REL",
        kind: _OptKind = None,
        quest_family: _OptFam = None,
        quest_tag: _OptStr = None,
    ) -> list[m.ChangelogRedactedVoiceCue]:
        ch = self._ch(channel)
        js, fc, fp, _ = _cl_filter(kind, quest_family, quest_tag, "rvc", True)
        wh = " AND ".join(("rvc.channel = ?", "dcc.redacted_line_count > 0", *fc))
        sql = _CL_RED_CUE_SQL.format(js=" ".join(js), wh=wh)
        return self._qs(m.ChangelogRedactedVoiceCue, sql, [ch, *fp])

    def changelog_redacted_voice_collections(
        self,
        voice_dir: str,
        voice_token: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        kind: _OptKind = None,
        quest_family: _OptFam = None,
        quest_tag: _OptStr = None,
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
            f"WHERE {wh} ORDER BY rvc.voiced_line_count DESC, {_CL_TAIL}"
        )
        return self._qs(m.ChangelogRedactedVoiceCollection, sql, [ctx.ch, cdir, ctok, *fp])

    def autocomplete_speakers(
        self, query: str, *, channel: Channel = "REL", locale: Locale = "CHS", limit: _OptInt = 20
    ) -> list[m.SpeakerSummary]:
        ch = self._ch(channel)
        return autocomplete_speakers(self._db_conn, self._limits, query, ch, locale, limit)

    def autocomplete_collections(
        self,
        query: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        kind: _OptKind = None,
        quest_family: _OptFam = None,
        limit: _OptInt = 20,
        include_series: bool = True,
    ) -> list[m.CollectionSearchHit]:
        args = (self._db_conn, self._limits, query, self._ch(channel), locale, kind, quest_family)
        return autocomplete_collections(*args, limit, include_series)
