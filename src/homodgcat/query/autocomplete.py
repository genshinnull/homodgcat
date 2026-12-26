from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence

import msgspec

from homodgcat.bundle.connection import SqliteConnectionPool
from homodgcat.core import types as ct
from homodgcat.core.tokenize import normalize_for_search
from homodgcat.core.types import Channel, CollectionKind, Locale, QuestFamily
from homodgcat.query import _series
from homodgcat.query import _sql as sq
from homodgcat.query import models as m
from homodgcat.query._sql import as_int, conv, opt_int, query_dicts, slice_page

MAX_AUTOCOMPLETE_QUERY_CHARS = 128
_STR_LIST_DEC = msgspec.json.Decoder(list[str])
_PFX_KINDS: frozenset[str] = frozenset(ct.BOUNDED_COLLECTION_KINDS)
_K1 = ("anecdote", "quest", "activity_talk", "homeworld", "gcg")
_K2 = ("role_combat", "npc", "talk_type", "global_dialog", "reminder")
_KIND_PRIO = {k: i for i, k in enumerate((*_K1, *_K2))}

type _Pool = SqliteConnectionPool
type _ScoredHit = tuple[tuple[int, int, int, str], m.CollectionSearchHit]


def _pint(s: str) -> int | None:
    return v if ct.is_ascii_int(s, allow_negative=True) and str(v := int(s)) == s else None


def _pfx(s: str) -> tuple[str, str] | None:
    p, sep, b = s.partition(":")
    p, b = p.strip().lower(), b.strip()
    return (
        (p, b)
        if sep and b and (p in _PFX_KINDS or p in {"chapter", "activity", "series"})
        else None
    )


def _sid(pfx: tuple[str, str] | None, tag: str, plain: int | None) -> int | None:
    return _pint(pfx[1]) if pfx is not None and pfx[0] == tag else plain


def _match_sql(
    norm: str, cols: Sequence[str], ids: Sequence[tuple[str, object | None]] = ()
) -> tuple[str, list[object]]:
    ps_c = [(c, v) for c, v in ids if v is not None] + [(f"INSTR({c}, ?) > 0", norm) for c in cols]
    return f"({' OR '.join(c for c, _ in ps_c)})", [v for _, v in ps_c]


def _tier(norm: str, val: object) -> int | None:
    if not (v := str(val)):
        return None
    return 1 if v == norm else 2 if v.startswith(norm) else 3 if norm in v else None


def _val_q(query: str, limit: int | None, max_lim: int | None) -> None:
    sq.validate_bound(limit, max_lim)
    if not query.strip():
        raise ValueError("query must not be empty")
    if len(query) > MAX_AUTOCOMPLETE_QUERY_CHARS:
        raise ValueError(f"query cannot exceed {MAX_AUTOCOMPLETE_QUERY_CHARS} characters")


def _prep(
    query: str, lim: int | None, loc: Locale, limits: m.QueryLimits
) -> tuple[str, str] | None:
    sq.validate_locale(loc)
    _val_q(query, lim, limits.max_autocomplete_limit)
    s = query.strip()
    norm = normalize_for_search(s).strip() if lim != 0 and s else ""
    return (s.lower(), norm) if norm else None


def autocomplete_speakers(
    db: _Pool, limits: m.QueryLimits, query: str, ch: Channel, loc: Locale, limit: int | None
) -> list[m.SpeakerSummary]:
    if (nq := _prep(query, limit, loc, limits)) is None:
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
            t = 0 if hit else _tier(norm, r["norm"])
            if t is not None and (nm := str(r["name"])):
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
    return [
        m.SpeakerSummary(
            name=n,
            talk_role_types=sorted(types[n]),
            talk_role_ids=sorted(ids[n]),
            line_count=c[0],
            override_line_count=c[1],
            title_line_count=c[2],
        )
        for n, c in slice_page(ordered, 0, limit)
    ]


def autocomplete_collections(
    db: _Pool,
    limits: m.QueryLimits,
    query: str,
    ch: Channel,
    loc: Locale,
    kind: CollectionKind | None,
    fam: QuestFamily | None,
    limit: int | None,
    include_series: bool,
) -> list[m.CollectionSearchHit]:
    fc, fp = sq.collection_filter_sql(kind, fam, "dc.")
    if (nq := _prep(query, limit, loc, limits)) is None:
        return []
    lo, norm = nq
    ls, scored = loc.lower(), list[_ScoredHit]()

    def _add(t: int | None, prio: int, so: int, tie: str, row: Mapping[str, object]) -> None:
        if t is not None:
            scored.append(((t, prio, so, tie), conv(m.CollectionSearchHit, row)))

    with db.acquire() as conn:
        pf = _pfx(lo)
        pk, pb = (pf[0] if pf and pf[0] in _PFX_KINDS else None), (pf[1] if pf else None)
        canon = f"{pk}:{pb}" if pk and pb else lo
        psrc, plain = (_pint(pb) if pk and pb else None), _pint(lo)
        wh, ps = ["dc.channel = ?", *fc], list[object]([ch, *fp])
        if kind is None:
            wh.append("(dc.kind != 'activity_talk' OR LOWER(dc.collection_id) = ?)")
            ps.append(canon)
        ids_ = (("LOWER(dc.collection_id) = ?", canon), ("dc.source_id = ?", plain))
        mw, mp = _match_sql(norm, (f"dc.title_{ls}_norm",), ids_)
        if pk is not None:
            ex = (
                "(dc.kind = ? AND dc.source_id = ?)"
                if psrc is not None
                else "INSTR(LOWER(dc.collection_id), ?) = 1"
            )
            mw, mp = f"({mw[1:-1]} OR {ex})", [*mp, *((pk, psrc) if psrc is not None else (canon,))]
        sql = (
            f"SELECT dc.collection_id, dc.kind AS collection_kind, dc.quest_family, dc.sort_order, "
            f"dc.source_id, dc.title_{ls} AS title, dc.title_{ls}_norm AS norm, q.chapter_id, "
            f"COALESCE(ch.title_{ls}, '') AS parent_title "
            f"FROM dialogue_collections dc {sq.J_QC.format(a='dc')} "
            f"WHERE {' AND '.join((*wh, mw))}"
        )
        for r in query_dicts(conn, sql, [*ps, *mp]):
            cid, ck = str(r["collection_id"]), str(r["collection_kind"])
            src, lcid = opt_int(r["source_id"]), cid.lower()
            hit = canon == lcid or (
                src is not None and (plain == src or (pk == ck and psrc == src))
            )
            fb = 2 if pk and psrc is None and lcid.startswith(canon) else _tier(norm, r["norm"])
            r["match_kind"] = "collection"
            _add(
                0 if hit else fb,
                _KIND_PRIO.get(ck, len(_KIND_PRIO)),
                as_int(r["sort_order"]),
                cid,
                r,
            )
        if kind is None:
            ch_q = _sid(pf, "chapter", plain)
            ch_cs = (f"title_{ls}_norm", f"num_{ls}_norm", f"image_title_{ls}_norm")
            cmw, cmp = _match_sql(norm, ch_cs, (("chapter_id = ?", ch_q),))
            cw = ["channel = ?", *(() if fam is None else ("quest_family = ?",)), cmw]
            cp: list[object] = [ch, *(() if fam is None else (fam,)), *cmp]
            csql = (
                f"SELECT chapter_id, quest_family, num_{ls} AS num, num_{ls}_norm AS nn, "
                f"title_{ls} AS title, title_{ls}_norm AS n, image_title_{ls}_norm AS im "
                f"FROM chapters WHERE {' AND '.join(cw)}"
            )
            for r in query_dicts(conn, csql, cp):
                ci = as_int(r["chapter_id"])
                ts = [x for c in ("n", "nn", "im") if (x := _tier(norm, r[c])) is not None]
                r["match_kind"], r["sort_order"] = "chapter", ci
                _add(0 if ch_q == ci else min(ts, default=None), 0, ci, f"chapter:{ci}", r)
            if include_series and (pf is None or pf[0] == "series"):
                sq_ = _sid(pf, "series", plain)
                _, qa = db.primary_activity_maps_by_channel[ch]
                s_id = sq_ if pf and pf[0] == "series" else None
                for e in _series.load_series_catalog(conn, ch, ls, s_id, q_acts=qa):
                    if fam is not None and fam not in e.quest_families:
                        continue
                    tn = normalize_for_search(e.title).strip() if e.title else ""
                    qh = any(
                        norm in str(q["_tnorm"])
                        for q in e.quests
                        if fam is None or q["quest_family"] == fam
                    )
                    t = 0 if sq_ == e.series_id else (_tier(norm, tn) or (3 if qh else None))
                    pfam = fam or (e.quest_families[0] if e.quest_families else None)
                    row: dict[str, object] = {"match_kind": "series", "series_id": e.series_id}
                    row["quest_family"], row["title"], row["sort_order"] = (
                        pfam,
                        e.title,
                        e.series_id,
                    )
                    _add(t, 1, e.series_id, f"series:{e.series_id}", row)
        if kind is None and fam is None:
            aq = _sid(pf, "activity", plain)
            aw, ap = _match_sql(norm, (f"a.name_{ls}_norm",), (("a.activity_id = ?", aq),))
            asql = (
                f"SELECT a.activity_id, a.name_{ls} AS title, a.name_{ls}_norm AS norm, "
                "EXISTS (SELECT 1 FROM dialogue_collections dc WHERE dc.channel = a.channel "
                "AND dc.collection_id = 'activity_talk:' || a.activity_id "
                "AND dc.kind = 'activity_talk') AS hd "
                f"FROM activities a WHERE a.channel = ? AND {aw}"
            )
            for r in query_dicts(conn, asql, [ch, *ap]):
                ai = as_int(r["activity_id"])
                r["match_kind"], r["sort_order"] = "activity", ai
                r["direct_collection_id"] = f"activity_talk:{ai}" if r["hd"] else None
                _add(0 if aq == ai else _tier(norm, r["norm"]), 2, ai, f"activity:{ai}", r)
    scored.sort(key=lambda x: x[0])
    return [x[1] for x in slice_page(scored, 0, limit)]


def autocomplete_excel_files(
    db: _Pool, limits: m.QueryLimits, query: str, ch: Channel, limit: int | None
) -> list[str]:
    _val_q(query, limit, limits.max_autocomplete_limit)
    needle = query.strip().casefold().removesuffix(".json")
    if limit == 0 or not needle:
        return []
    sql = (
        "SELECT filename, filename_lower FROM excel_files "
        f"WHERE in_{ch.lower()} = 1 AND INSTR(filename_lower, ?) > 0"
    )
    with db.acquire() as conn:
        rows = [(str(rf), str(rl)) for rf, rl in conn.execute(sql, (needle,))]
    scored = sorted(
        (0 if lo == needle else 1 if lo.startswith(needle) else 2, fn)
        for fn, lo in rows
        if needle in lo
    )
    return [fn for _, fn in slice_page(scored, 0, limit)]
