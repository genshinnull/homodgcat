from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from collections.abc import Mapping, Sequence

from homodgcat.core import types as ct
from homodgcat.query import _sql as sq
from homodgcat.query._sql import as_int, opt_int

_CN = dict(zip("一二三四五六七八九十", range(1, 11), strict=True))
_ACT_RANK = {
    **{k: (0, i) for i, k in enumerate(("序章", "序曲", "序幕", "序奏", "报幕"))},
    **{k: (1, i) for i, k in enumerate(("始夜", "继夜", "终夜", "后夜"), 1)},
    **{k: (1, i) for i, k in enumerate(("上", "中", "下"), 1)},
    "幕间": (2, 0),
    **{k: (3, i) for i, k in enumerate(("终章", "终局", "尾声", "后日谈"))},
}
_ACT_RE = re.compile(r"^(?:第([一二三四五六七八九十]+)|其([一二三四五六七八九十]+)$)")
_FP, _NFP = ct.QUEST_FAMILY_PRIORITY, len(ct.QUEST_FAMILY_PRIORITY)
_SER_SQL = f"""SELECT q.series AS _sid, q.quest_id, q.collection_id, dc.quest_family, dc.sort_order,
dc.title_{{l}} AS title, dc.title_{{l}}_norm AS _tnorm, dc.desc_{{l}} AS desc, q.chapter_id,
NULLIF(ch.quest_family, '') AS _ch_fam, q.chapter_seq_idx AS _cseq, NULLIF(ch.num_{{l}}, '')
AS chapter_num, COALESCE(ch.num_chs, '') AS _num_chs, NULLIF(ch.title_{{l}}, '') AS chapter_title,
NULLIF(ch.image_title_{{l}}, '') AS _ch_img, ch.group_id AS _ch_gid, NULLIF(q.quest_tag, '')
AS quest_tag, q.activity_id, dc.line_count, dc.conversation_count, dc.redacted_line_count,
{{sub_c}}{{cl_c}}FROM quests q {sq.j_ch("dialogue_collections", "dc", "q")}
{sq.j_ch("chapters", "ch", "q", "chapter_id", True)}{{cl_j}}
WHERE q.channel = ? AND q.series IS NOT NULL AND q.series > 0{{ex}}
ORDER BY q.series, q.chapter_id IS NULL, q.chapter_id, _cseq, q.quest_id"""

type _Conn = sqlite3.Connection
type _Row = dict[str, object]
type _QActs = Mapping[int, tuple[int, ...]]


def order_chapter_rows(rows: Sequence[_Row]) -> list[_Row]:
    def _rank(sfx: str) -> tuple[int, int]:
        if sfx in _ACT_RANK:
            return _ACT_RANK[sfx]
        if (m := _ACT_RE.match(sfx)) and (tok := m.group(1) or m.group(2)):
            if tok in _CN:
                return (1, _CN[tok])
            if len(tok) == 2 and tok[0] == "十" and tok[1] in _CN:
                return (1, 10 + _CN[tok[1]])
        return (1, 999)

    by_fam: dict[str, list[_Row]] = defaultdict(list)
    for r in rows:
        by_fam[str(r["quest_family"])].append(r)
    out: list[_Row] = []
    for fam in sorted(by_fam, key=lambda f: _FP.get(f, _NFP)):
        parsed, pfx_g = list[tuple[_Row, str, str, int | None]](), defaultdict[str, set[int]](set)
        for r in by_fam[fam]:
            s = str(r.get("_num_chs", "")).strip()
            sep = " " if " " in s else ("·" if "·" in s else "")
            p, t = (x.strip() for x in s.rsplit(sep, 1)) if sep else ("", s)
            if (gid := opt_int(r.get("group_id"))) is not None and p:
                pfx_g[p].add(gid)
            parsed.append((r, p, t, gid))
        grps: dict[tuple[str, int | str], list[tuple[_Row, str]]] = defaultdict(list)
        for r, pfx, sfx, gid in parsed:
            gs = pfx_g.get(pfx) if pfx else None
            g = gid if gid is not None else (next(iter(gs)) if gs and len(gs) == 1 else None)
            fb = ("pfx", pfx) if pfx and not gs else ("ch", as_int(r["chapter_id"]))
            grps[("gid", g) if g is not None else fb].append((r, sfx))
        ranked = [
            (gk[1] if gk[0] == "gid" and isinstance(gk[1], int) else mc, mc, ms)
            for gk, ms in grps.items()
            for mc in (min(as_int(r["chapter_id"]) for r, _ in ms),)
        ]
        for _, _, ms in sorted(ranked, key=lambda x: (x[0], x[1])):
            ms.sort(key=lambda p: (_rank(p[1]), as_int(p[0]["chapter_id"])))
            out.extend(r for r, _ in ms)
    return out


def select_primary_quest_title(quest_titles: Sequence[str]) -> str:
    cs = [t.strip() for t in quest_titles if t.strip()]
    fb = cs[0] if cs else ""
    return next((t for t in cs if "$HIDDEN" not in t and "$UNRELEASED" not in t), fb)


def load_series_catalog(
    conn: _Conn,
    ch: ct.Channel,
    loc: str,
    sid: int | None = None,
    inc_cl: bool = False,
    inc_sub: bool = False,
    q_acts: _QActs | None = None,
) -> list[_Row]:
    cl_c, cl_j = ", 0 AS _cl_a, 0 AS _cl_n ", ""
    if inc_cl:
        acl = sq.active_cl_sql("dcc", loc)
        cl_c = (
            f", (dcc.collection_id IS NOT NULL AND {acl}) AS _cl_a, "
            "COALESCE(dcc.is_new_collection, 0) AS _cl_n "
        )
        cl_j = f" {sq.j_ch('dialogue_changelog_collections', 'dcc', 'dc', left=True)}"
    sub_c = sq.SUB_CNT.format(a="q") if inc_sub else "0 AS subtitle_count"
    ex = " AND q.series = ?" if sid is not None else ""
    sql = _SER_SQL.format(l=loc, sub_c=sub_c, cl_c=cl_c, cl_j=cl_j, ex=ex)
    by_s: dict[int, list[_Row]] = defaultdict(list)
    for r in sq.query_dicts(conn, sql, [ch] if sid is None else [ch, sid]):
        by_s[as_int(r["_sid"])].append(r)
    if not (multi := {s: qs for s, qs in by_s.items() if len(qs) >= 2}):
        return []
    qa: _QActs = q_acts if q_acts is not None else dict[int, tuple[int, ...]]()
    all_a = {a for qs in multi.values() for q in qs for a in qa.get(as_int(q["quest_id"]), ())}
    anames = sq.fetch_names(conn, "activities", "activity_id", all_a, loc, ch=ch)
    entries: list[tuple[tuple[int, int, int], _Row]] = []
    cnt_k = ("line_count", "conversation_count", "redacted_line_count")
    for s_id, rq in multi.items():
        cm: dict[int, _Row] = {}
        for q in rq:
            if (cid := opt_int(q["chapter_id"])) is not None and cid not in cm:
                d: _Row = {"chapter_id": cid, "quest_family": q["_ch_fam"] or q["quest_family"]}
                d["group_id"], d["_num_chs"] = q["_ch_gid"], q["_num_chs"]
                d["title"], d["image_title"] = q["chapter_title"] or "", q["_ch_img"] or ""
                cm[cid] = d
        och = order_chapter_rows(list(cm.values()))
        cids = [as_int(r["chapter_id"]) for r in och]
        crk: dict[object, int] = {c: i for i, c in enumerate(cids)}

        def _qk(q: _Row, c: Mapping[object, int] = crk) -> tuple[bool, int, int, int]:
            return (
                q["chapter_id"] is None,
                c.get(q["chapter_id"], 0),
                as_int(q["_cseq"]),
                as_int(q["quest_id"]),
            )

        oq = sorted(rq, key=_qk)
        aids = sorted({a for q in oq for a in qa.get(as_int(q["quest_id"]), ())})
        g1, g2 = [str(r["title"]) for r in och], [anames.get(a, ("", None))[0] for a in aids]
        gs = (g1, g2, [str(r["image_title"]) for r in och])
        ut = (next(iter(u)) for g in gs if len(u := {t.strip() for t in g if t.strip()}) == 1)
        tit = next(ut, "") or select_primary_quest_title([str(q["title"]) for q in oq])
        fset = {f for q in oq for f in ct.QUEST_FAMILIES if q["quest_family"] == f}
        fams = sorted(fset, key=lambda f: _FP.get(f, _NFP))
        if inc_cl:
            for q in oq:
                q["changelog_status"] = ("new" if q["_cl_n"] else "changed") if q["_cl_a"] else None
        st: ct.DialogueChangelogStatus | None = None
        if any(q["_cl_a"] for q in oq):
            cq = [q for q in oq if as_int(q["line_count"]) + as_int(q["redacted_line_count"]) > 0]
            st = "new" if cq and all(q["_cl_n"] for q in cq) else "changed"
        mso = min(as_int(q["sort_order"]) for q in oq)
        lc, cc, rc = (sum(as_int(q[k]) for q in oq) for k in cnt_k)
        qts = list(dict.fromkeys(t for q in oq if (t := str(q["title"]).strip())))
        row: _Row = {"series_id": s_id, "title": tit, "quest_families": fams, "quests": oq}
        row["quest_count"], row["chapter_count"], row["chapter_ids"] = len(oq), len(cids), cids
        row["activity_ids"], row["line_count"], row["conversation_count"] = aids, lc, cc
        row["redacted_line_count"], row["quest_titles"], row["changelog_status"] = rc, qts, st
        entries.append(((_FP.get(fams[0], _NFP) if fams else _NFP, mso, s_id), row))
    entries.sort(key=lambda x: x[0])
    return [r for _, r in entries]
