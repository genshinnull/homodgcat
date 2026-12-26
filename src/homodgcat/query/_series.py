from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import NamedTuple

from homodgcat.core import types as ct
from homodgcat.query import _sql as sq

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

type _Row = dict[str, object]
type _QActs = Mapping[int, tuple[int, ...]]


class SeriesCatalogEntry(NamedTuple):
    series_id: int
    title: str
    quest_families: list[ct.QuestFamily]
    quests: list[_Row]
    chapter_ids: list[int]
    activity_ids: list[int]
    line_count: int
    conversation_count: int
    redacted_line_count: int
    quest_titles: list[str]
    changelog_status: ct.DialogueChangelogStatus | None
    min_sort_order: int


def _split_ch(num_chs: str) -> tuple[str, str]:
    s = num_chs.strip()
    for sep in (" ", "·"):
        if sep in s:
            p, t = s.rsplit(sep, 1)
            return p.strip(), t.strip()
    return "", s


def _act_rank(sfx: str) -> tuple[int, int]:
    if sfx in _ACT_RANK:
        return _ACT_RANK[sfx]
    if (m := _ACT_RE.match(sfx)) is not None:
        tok = m.group(1) or m.group(2)
        if tok in _CN:
            return (1, _CN[tok])
        if len(tok) == 2 and tok[0] == "十" and tok[1] in _CN:
            return (1, 10 + _CN[tok[1]])
    return (1, 999)


def order_chapter_rows(rows: Sequence[_Row]) -> list[_Row]:
    by_fam: dict[str, list[_Row]] = defaultdict(list)
    for r in rows:
        by_fam[str(r["quest_family"])].append(r)
    out: list[_Row] = []
    for fam in sorted(by_fam, key=lambda f: _FP.get(f, _NFP)):
        frows, pfx_g = by_fam[fam], defaultdict[str, set[int]](set)
        for r in frows:
            pfx, _ = _split_ch(str(r.get("_num_chs", "")))
            if pfx and (gid := sq.opt_int(r.get("group_id"))) is not None:
                pfx_g[pfx].add(gid)
        grps: dict[tuple[str, int | str], list[tuple[_Row, str]]] = defaultdict(list)
        for r in frows:
            cid, gid = sq.as_int(r["chapter_id"]), sq.opt_int(r.get("group_id"))
            pfx, sfx = _split_ch(str(r.get("_num_chs", "")))
            gs = pfx_g.get(pfx) if pfx else None
            if gid is not None:
                k: tuple[str, int | str] = ("gid", gid)
            elif pfx and gs and len(gs) == 1:
                k = ("gid", next(iter(gs)))
            else:
                k = ("pfx", pfx) if pfx and not gs else ("ch", cid)
            grps[k].append((r, sfx))
        ranked = []
        for gk, ms in grps.items():
            mc = min(sq.as_int(r["chapter_id"]) for r, _ in ms)
            rk = gk[1] if gk[0] == "gid" and isinstance(gk[1], int) else mc
            ranked.append((rk, mc, ms))
        for _, _, ms in sorted(ranked, key=lambda x: (x[0], x[1])):
            ms.sort(key=lambda p: (_act_rank(p[1]), sq.as_int(p[0]["chapter_id"])))
            out.extend(r for r, _ in ms)
    return out


def select_primary_quest_title(quest_titles: Sequence[str]) -> str:
    cs = [t.strip() for t in quest_titles if t.strip()]
    return next(
        (t for t in cs if "$HIDDEN" not in t and "$UNRELEASED" not in t), cs[0] if cs else ""
    )


def load_series_catalog(
    conn: sqlite3.Connection,
    ch: ct.Channel,
    loc: str,
    series_id: int | None = None,
    include_cl: bool = False,
    include_sub: bool = False,
    q_acts: _QActs | None = None,
) -> list[SeriesCatalogEntry]:
    cl_c, cl_j = ", 0 AS _cl_a, 0 AS _cl_n ", ""
    if include_cl:
        cl_c = (
            f", (dcc.collection_id IS NOT NULL AND {sq.active_cl_sql('dcc', loc)}) AS _cl_a, "
            "COALESCE(dcc.is_new_collection, 0) AS _cl_n "
        )
        cl_j = f" LEFT {sq.J_DCC.format(a='dc')}"
    sub_c = sq.SUB_CNT.format(a="q") if include_sub else "0 AS subtitle_count"
    ex = " AND q.series = ?" if series_id is not None else ""
    sql = (
        f"SELECT q.series AS _sid, q.quest_id, q.collection_id, dc.quest_family, dc.sort_order, "
        f"dc.title_{loc} AS title, dc.title_{loc}_norm AS _tnorm, dc.desc_{loc} AS desc, "
        f"q.chapter_id, NULLIF(ch.quest_family, '') AS _ch_fam, q.chapter_seq_idx AS _cseq, "
        f"NULLIF(ch.num_{loc}, '') AS chapter_num, COALESCE(ch.num_chs, '') AS _num_chs, "
        f"NULLIF(ch.title_{loc}, '') AS chapter_title, "
        f"NULLIF(ch.image_title_{loc}, '') AS _ch_img, ch.group_id AS _ch_gid, "
        f"NULLIF(q.quest_tag, '') AS quest_tag, q.activity_id, dc.line_count, "
        f"dc.conversation_count, dc.redacted_line_count, {sub_c}{cl_c}"
        f"FROM quests q {sq.J_DC.format(a='q')} "
        f"LEFT JOIN chapters ch ON ch.channel = q.channel AND ch.chapter_id = q.chapter_id{cl_j} "
        f"WHERE q.channel = ? AND q.series IS NOT NULL AND q.series > 0{ex} "
        "ORDER BY q.series ASC, q.chapter_id IS NULL ASC, q.chapter_id ASC, _cseq ASC, q.quest_id"
    )
    ai, oi = sq.as_int, sq.opt_int
    by_s: dict[int, list[_Row]] = defaultdict(list)
    for r in sq.query_dicts(conn, sql, [ch] if series_id is None else [ch, series_id]):
        by_s[ai(r["_sid"])].append(r)
    multi = {s: qs for s, qs in by_s.items() if len(qs) >= 2}
    if not multi:
        return []
    qa: _QActs = q_acts if q_acts is not None else dict[int, tuple[int, ...]]()
    all_a = {a for qs in multi.values() for q in qs for a in qa.get(ai(q["quest_id"]), ())}
    anames = sq.fetch_names(conn, "activities", "activity_id", all_a, loc, ch=ch)
    entries: list[SeriesCatalogEntry] = []
    for sid, rq in multi.items():
        cm: dict[int, _Row] = {}
        for q in rq:
            if (cid := oi(q["chapter_id"])) is not None and cid not in cm:
                d: _Row = {"chapter_id": cid, "quest_family": q["_ch_fam"] or q["quest_family"]}
                d["group_id"], d["_num_chs"] = q["_ch_gid"], q["_num_chs"]
                d["title"], d["image_title"] = q["chapter_title"] or "", q["_ch_img"] or ""
                cm[cid] = d
        och = order_chapter_rows(list(cm.values()))
        cids = [ai(r["chapter_id"]) for r in och]
        crk = {c: i for i, c in enumerate(cids)}

        def _qk(q: _Row, _crk: dict[int, int] = crk) -> tuple[bool, int, int, int]:
            c = q["chapter_id"]
            return (
                c is None,
                _crk.get(ai(c), 0) if c is not None else 0,
                ai(q["_cseq"]),
                ai(q["quest_id"]),
            )

        oq = sorted(rq, key=_qk)
        aids = sorted({a for q in oq for a in qa.get(ai(q["quest_id"]), ())})
        g1, g2 = [str(r["title"]) for r in och], [anames.get(a, ("", None))[0] for a in aids]
        g3 = [str(r["image_title"]) for r in och]
        tit = next(
            (
                next(iter(u))
                for g in (g1, g2, g3)
                if len(u := {t.strip() for t in g if t.strip()}) == 1
            ),
            select_primary_quest_title([str(q["title"]) for q in oq]),
        )
        fset = {f for q in oq for f in ct.QUEST_FAMILIES if q["quest_family"] == f}
        fams = sorted(fset, key=lambda f: _FP.get(f, _NFP))
        st: ct.DialogueChangelogStatus | None = None
        if any(q["_cl_a"] for q in oq):
            cq = [q for q in oq if ai(q["line_count"]) > 0 or ai(q["redacted_line_count"]) > 0]
            st = "new" if cq and all(q["_cl_n"] for q in cq) else "changed"
        lc, cc = sum(ai(q["line_count"]) for q in oq), sum(ai(q["conversation_count"]) for q in oq)
        rc, mso = (
            sum(ai(q["redacted_line_count"]) for q in oq),
            min(ai(q["sort_order"]) for q in oq),
        )
        qts = list(dict.fromkeys(t for q in oq if (t := str(q["title"]).strip())))
        entries.append(SeriesCatalogEntry(sid, tit, fams, oq, cids, aids, lc, cc, rc, qts, st, mso))
    entries.sort(
        key=lambda e: (
            _FP.get(e.quest_families[0], _NFP) if e.quest_families else _NFP,
            e.min_sort_order,
            e.series_id,
        )
    )
    return entries
