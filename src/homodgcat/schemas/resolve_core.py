from __future__ import annotations

from homodgcat.schemas import helpers as hp
from homodgcat.schemas import models as sm
from homodgcat.schemas.solver import ResolverEnv, tier3_disambiguate


def resolve_core_text_schemas(env: ResolverEnv) -> None:
    cfg = env.cfg
    env.cache.preload_excel_tables(tuple(sm.CORE_TEXT_TABLES))

    mtm = env.excel(sm.MANUAL_TEXTMAP_TABLE)
    mtm.resolve("textMapContentTextMapHash", mtm.tm_cands())
    id_c = [
        k
        for k in mtm.keys("str")
        if (ne := list(hp.str_vals(mtm.rows, k)))
        and len(ne) / len(mtm.rows) >= cfg.min_str_id_coverage
        and len(set(ne)) / len(ne) >= cfg.min_str_id_uniqueness
    ]
    mtm.resolve("textMapId", id_c)
    env.finish(mtm, ordered=True)

    loc = env.excel(sm.LOCALIZATION_TABLE)
    raw_loc_id = loc.unique_id(ex=set(loc.tm_cands()))
    sc_c, en_c, sc_en_m, en_chs = list[str](), list[str](), dict[str, int](), dict[str, int]()
    for k in loc.keys("str"):
        chs = en = en_m = 0
        for v in hp.str_vals(loc.rows, k):
            chs += hp.is_readable_path(v, "CHS")
            en_hit = hp.is_readable_path(v, "EN")
            en += en_hit
            en_m += en_hit or ("_EN_" in v)
        if chs >= cfg.min_readable_rows:
            sc_c.append(k)
            sc_en_m[k] = en_m
        if en >= cfg.min_readable_rows:
            en_c.append(k)
            en_chs[k] = chs
    sc_c = [k for k in sc_c if sc_en_m[k] == 0] or sc_c if len(sc_c) > 1 else sc_c
    en_c = [k for k in en_c if en_chs[k] == 0] or en_c if len(en_c) > 1 else en_c
    raw_sc, raw_en = loc.resolve("scPath", sc_c), loc.resolve("enPath", en_c)
    env.finish(loc, ordered=True)
    lids = hp.readable_loc_ids(loc.rows, id_key=raw_loc_id, sc_key=raw_sc, en_key=raw_en)

    doc = env.excel(sm.DOCUMENT_TABLE)
    doc_tm = doc.tm_cands()
    raw_doc_id = doc.unique_id(ex=set(doc_tm))
    doc.fk("contentLocalizedIds", lids, lst=True, rate=0.50, n=cfg.min_readable_rows)
    doc.resolve("titleTextMapHash", doc_tm)
    env.finish(doc, ordered=True)
    doc_ids = doc.ids(raw_doc_id)

    for tbl, fk_field in hp.EQUIP_TITLE_TABLES[:3]:
        s = env.excel(tbl)
        s.fk(fk_field, doc_ids, rate=cfg.min_doc_join_rate, n=cfg.min_doc_join_matches)
        s.resolve("nameTextMapHash", s.tm_cands())
        env.finish(s, ordered=True)

    fly = env.excel(sm.AVATAR_FLYCLOAK_TABLE)
    fly.resolve("nameTextMapHash", fly.tm_cands())
    fk = fly.fk_cands(doc_ids, rate=cfg.min_doc_join_rate, n=cfg.min_doc_join_matches)
    t3 = tier3_disambiguate(canonical_field="materialId", candidates=fk, channel=env.channel)[0]
    if t3 is None and len(fk) == 2 and all(r.get(fk[0]) == r.get(fk[1]) for r in fly.rows):
        fly.resolved["materialId"] = fk[0]
        detail = f"element-wise identical pair ({fk[0]}, {fk[1]}) -> Document.id"
        env.diagnostics.append(
            sm.FieldDiagnostic(
                source=sm.AVATAR_FLYCLOAK_TABLE,
                canonical_field="materialId",
                raw_key=fk[0],
                tier="tier1+identical_twin",
                detail=detail,
            )
        )
    else:
        fly.resolve("materialId", fk)
    env.finish(fly, ordered=True)
