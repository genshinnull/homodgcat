from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from typing import cast

import msgspec

from homodgcat.bundle.connection import SqliteConnectionPool
from homodgcat.core import types as ct
from homodgcat.core.tokenize import normalize_for_search
from homodgcat.core.types import Channel, CollectionKind, Locale, QuestFamily
from homodgcat.query import _series
from homodgcat.query import _sql as sq
from homodgcat.query import models as m
from homodgcat.query._sql import as_int, conv, opt_int, pack, query_dicts, slice_page

MAX_AUTOCOMPLETE_QUERY_CHARS = 128
_STR_LIST_DEC = msgspec.json.Decoder(list[str])
_PFX_KINDS: frozenset[str] = frozenset(ct.BOUNDED_COLLECTION_KINDS)
_KS = "anecdote quest activity_talk homeworld gcg role_combat npc talk_type global_dialog reminder"
_KIND_PRIO = {k: i for i, k in enumerate(_KS.split())}
_COLL_SQL = f"""SELECT dc.collection_id, dc.kind AS collection_kind, dc.quest_family, dc.sort_order,
dc.source_id, dc.title_{{l}} AS title, dc.title_{{l}}_norm AS norm, q.chapter_id,
COALESCE(ch.title_{{l}}, '') AS parent_title
FROM dialogue_collections dc {sq.j_qc("dc")} WHERE {{w}}"""
_ACT_SQL = """SELECT a.activity_id, a.name_{l} AS title, a.name_{l}_norm AS norm,
EXISTS (SELECT 1 FROM dialogue_collections dc WHERE dc.channel = a.channel
AND dc.collection_id = 'activity_talk:' || a.activity_id AND dc.kind = 'activity_talk') AS hd
FROM activities a WHERE a.channel = ? AND {w}"""

type _Pool = SqliteConnectionPool
type _Row = dict[str, object]
type _ScoredHit = tuple[tuple[int, int, int, str], m.CollectionSearchHit]
type _OptK = CollectionKind | None
type _OptF = QuestFamily | None
type _OptI = int | None


def _pint(s: str) -> _OptI:
    return v if ct.is_ascii_int(s, allow_negative=True) and str(v := int(s)) == s else None


def _match_sql(
    norm: str, cols: Sequence[str], ids: Sequence[tuple[str, object | None]] = ()
) -> tuple[str, list[object]]:
    ps_c = [(c, v) for c, v in ids if v is not None] + [(f"INSTR({c}, ?) > 0", norm) for c in cols]
    return f"({' OR '.join(c for c, _ in ps_c)})", [v for _, v in ps_c]


def _tier(norm: str, val: object) -> _OptI:
    if not (v := str(val)):
        return None
    return 1 if v == norm else 2 if v.startswith(norm) else 3 if norm in v else None


def _prep(
    query: str, lim: _OptI, limits: m.QueryLimits, loc: Locale | None = None
) -> tuple[str, str] | None:
    if loc is not None:
        sq.validate_locale(loc)
    sq.validate_bound(lim, limits.max_autocomplete_limit)
    sq.reject(not (s := query.strip()), "query must not be empty")
    mx = MAX_AUTOCOMPLETE_QUERY_CHARS
    sq.reject(len(query) > mx, f"query cannot exceed {mx} characters")
    if lim == 0:
        return None
    if loc is None:
        return (s, n) if (n := s.casefold().removesuffix(".json")) else None
    return (s.lower(), n) if (n := normalize_for_search(s).strip()) else None


def autocomplete_speakers(
    db: _Pool, limits: m.QueryLimits, query: str, ch: Channel, loc: Locale, limit: _OptI
) -> list[m.SpeakerSummary]:
    if (nq := _prep(query, limit, limits, loc)) is None:
        return []
    lo, norm = nq
    ls, cs, id_i = loc.lower(), ch.lower(), _pint(lo)
    id_c = ((f"INSTR(talk_role_ids_{cs}_json, ?) > 0", lo if id_i is not None else None),)
    w_sql, ps = _match_sql(norm, (f"name_{ls}_norm",), id_c)
    cols = (
        f"name_{ls} AS name, talk_role_types_{cs}_json AS tj, talk_role_ids_{cs}_json AS ij, "
        f"line_count_{cs} AS lc, override_line_count_{cs} AS oc, title_line_count_{cs} AS tc"
    )
    qsql = f"SELECT {cols}, name_{ls}_norm AS norm FROM speakers WHERE in_{cs} = 1 AND {w_sql}"
    with db.acquire() as conn:
        rows = query_dicts(conn, qsql, ps)
        best: dict[str, int] = {}
        for r in rows:
            hit = id_i is not None and id_i in sq.decode_int_list(str(r["ij"]))
            if (t := 0 if hit else _tier(norm, r["norm"])) is not None and (nm := str(r["name"])):
                best[nm] = min(best.get(nm, t), t)
        if not best:
            return []
        sib = f"SELECT {cols} FROM speakers WHERE in_{cs} = 1 AND name_{ls} IN ({{ph}})"
        agg = sq.chunked_dicts(conn, sib, sorted(best)) if id_i is not None else rows
    cnts: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
    types, ids = defaultdict[str, set[str]](set), defaultdict[str, set[int]](set)
    for r in agg:
        if (nm := str(r["name"])) not in best:
            continue
        c = cnts[nm]
        c[0], c[1], c[2] = c[0] + as_int(r["lc"]), c[1] + as_int(r["oc"]), c[2] + as_int(r["tc"])
        if rt := str(r["tj"]):
            types[nm].update(_STR_LIST_DEC.decode(rt))
        ids[nm].update(sq.decode_int_list(str(r["ij"])))
    ordered = sorted(cnts.items(), key=lambda x: (best[x[0]], -sum(x[1]), -x[1][0], x[0]))
    pg = slice_page(ordered, 0, limit)
    return [pack(m.SpeakerSummary, n, sorted(types[n]), sorted(ids[n]), *c) for n, c in pg]


def autocomplete_collections(
    db: _Pool,
    limits: m.QueryLimits,
    query: str,
    ch: Channel,
    loc: Locale,
    kind: _OptK,
    fam: _OptF,
    limit: _OptI,
    inc_ser: bool,
) -> list[m.CollectionSearchHit]:
    fc, fp = sq.collection_filter_sql(kind, fam, "dc.")
    if (nq := _prep(query, limit, limits, loc)) is None:
        return []
    lo, norm = nq
    ls, scored, plain = loc.lower(), list[_ScoredHit](), _pint(lo)
    p0, sep, b0 = lo.partition(":")
    p0, b0 = p0.strip(), b0.strip()
    ok_p = p0 in _PFX_KINDS or p0 in {"chapter", "activity", "series"}
    pf = (p0, b0) if sep and b0 and ok_p else None

    def _sid(tag: str) -> _OptI:
        return _pint(pf[1]) if pf is not None and pf[0] == tag else plain

    def _add(t: _OptI, pr: int, mk: str, so: int, r: _Row, tie: str = "") -> None:
        if t is not None:
            r["match_kind"] = mk
            r.setdefault("sort_order", so)
            scored.append(((t, pr, so, tie or f"{mk}:{so}"), conv(m.CollectionSearchHit, r)))

    with db.acquire() as conn:
        pk, pb = (pf[0] if pf and pf[0] in _PFX_KINDS else None), (pf[1] if pf else None)
        canon, psrc = (f"{pk}:{pb}" if pk and pb else lo), (_pint(pb) if pk and pb else None)
        wh, ps = ["dc.channel = ?", *fc], list[object]([ch, *fp])
        if kind is None:
            wh.append("(dc.kind != 'activity_talk' OR LOWER(dc.collection_id) = ?)")
            ps.append(canon)
        ids_ = (("LOWER(dc.collection_id) = ?", canon), ("dc.source_id = ?", plain))
        mw, mp = _match_sql(norm, (f"dc.title_{ls}_norm",), ids_)
        if pk is not None:
            ex = "(dc.kind = ? AND dc.source_id = ?)"
            if psrc is None:
                ex = "INSTR(LOWER(dc.collection_id), ?) = 1"
            mw, mp = f"({mw[1:-1]} OR {ex})", [*mp, *((pk, psrc) if psrc is not None else (canon,))]
        sql = _COLL_SQL.format(l=ls, w=" AND ".join((*wh, mw)))
        for r in query_dicts(conn, sql, [*ps, *mp]):
            cid, ck = str(r["collection_id"]), str(r["collection_kind"])
            src, lcid = opt_int(r["source_id"]), cid.lower()
            s_hit = src is not None and (src == plain or (pk == ck and src == psrc))
            hit = canon == lcid or s_hit
            fb = 2 if pk and psrc is None and lcid.startswith(canon) else _tier(norm, r["norm"])
            pr, so = _KIND_PRIO.get(ck, len(_KIND_PRIO)), as_int(r["sort_order"])
            _add(0 if hit else fb, pr, "collection", so, r, cid)
        if kind is None:
            ch_q = _sid("chapter")
            ch_cs = (f"title_{ls}_norm", f"num_{ls}_norm", f"image_title_{ls}_norm")
            cmw, cmp = _match_sql(norm, ch_cs, (("chapter_id = ?", ch_q),))
            cw = ["channel = ?", *(() if fam is None else ("quest_family = ?",)), cmw]
            cp: list[object] = [ch, *(() if fam is None else (fam,)), *cmp]
            csql = f"""SELECT chapter_id, quest_family, num_{ls} AS num, num_{ls}_norm AS nn,
title_{ls} AS title, title_{ls}_norm AS n, image_title_{ls}_norm AS im
FROM chapters WHERE {" AND ".join(cw)}"""
            for r in query_dicts(conn, csql, cp):
                ci = as_int(r["chapter_id"])
                ts = [x for c in ("n", "nn", "im") if (x := _tier(norm, r[c])) is not None]
                _add(0 if ch_q == ci else min(ts, default=None), 0, "chapter", ci, r)
            if inc_ser and (pf is None or pf[0] == "series"):
                sq_, (_, qa) = _sid("series"), db.primary_activity_maps_by_channel[ch]
                s_id = sq_ if pf and pf[0] == "series" else None
                for e in _series.load_series_catalog(conn, ch, ls, s_id, q_acts=qa):
                    fams = cast("list[QuestFamily]", e["quest_families"])
                    if fam is not None and fam not in fams:
                        continue
                    sid, tit = as_int(e["series_id"]), str(e["title"])
                    tn = normalize_for_search(tit).strip() if tit else ""
                    qs = cast("list[_Row]", e["quests"])
                    qf = (q for q in qs if fam in (None, q["quest_family"]))
                    qh = any(norm in str(q["_tnorm"]) for q in qf)
                    t = 0 if sq_ == sid else (_tier(norm, tn) or (3 if qh else None))
                    pfam = fam or (fams[0] if fams else None)
                    r_: _Row = {"series_id": sid, "quest_family": pfam, "title": tit}
                    _add(t, 1, "series", sid, r_)
        if kind is None and fam is None:
            aq = _sid("activity")
            aw, ap = _match_sql(norm, (f"a.name_{ls}_norm",), (("a.activity_id = ?", aq),))
            for r in query_dicts(conn, _ACT_SQL.format(l=ls, w=aw), [ch, *ap]):
                ai = as_int(r["activity_id"])
                r["direct_collection_id"] = f"activity_talk:{ai}" if r["hd"] else None
                _add(0 if aq == ai else _tier(norm, r["norm"]), 2, "activity", ai, r)
    scored.sort(key=lambda x: x[0])
    return [x[1] for x in slice_page(scored, 0, limit)]


def autocomplete_excel_files(
    db: _Pool, limits: m.QueryLimits, query: str, ch: Channel, limit: _OptI
) -> list[str]:
    if (nq := _prep(query, limit, limits)) is None:
        return []
    needle = nq[1]
    sql = f"""SELECT filename, filename_lower FROM excel_files
WHERE in_{ch.lower()} = 1 AND INSTR(filename_lower, ?) > 0"""
    with db.acquire() as conn:
        rows = [(str(rf), str(rl)) for rf, rl in conn.execute(sql, (needle,))]
    sc = sorted((0 if lo == needle else 1 if lo.startswith(needle) else 2, f) for f, lo in rows)
    return [fn for _, fn in slice_page(sc, 0, limit)]
