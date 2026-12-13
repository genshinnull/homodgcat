from __future__ import annotations

from homodgcat.schemas import helpers
from homodgcat.schemas import models as schema_models
from homodgcat.schemas.solver import ResolverEnv, tier3_disambiguate


def resolve_core_text_schemas(env: ResolverEnv) -> None:
    cfg = env.cfg
    env.cache.preload_excel_tables(tuple(schema_models.CORE_TEXT_TABLES))

    manual_textmap = env.excel(schema_models.MANUAL_TEXTMAP_TABLE)
    manual_textmap.resolve(
        "textMapContentTextMapHash", manual_textmap.tm_cands(), "TextMap hash lookup"
    )
    manual_id_cands = [
        key
        for key in manual_textmap.profile.keys_of_kind("str")
        if (
            non_empty := [
                val for row in manual_textmap.rows if isinstance(val := row.get(key), str) and val
            ]
        )
        and len(non_empty) / len(manual_textmap.rows) >= cfg.min_str_id_coverage
        and len(set(non_empty)) / len(non_empty) >= cfg.min_str_id_uniqueness
    ]
    manual_textmap.resolve("textMapId", manual_id_cands, "unique string identifier")
    env.finish(manual_textmap, schema_models.CORE_TEXT_TABLES[schema_models.MANUAL_TEXTMAP_TABLE])

    localization = env.excel(schema_models.LOCALIZATION_TABLE)
    raw_loc_id = localization.unique_id(exclude=set(localization.tm_cands()))
    sc_cands, en_cands = list[str](), list[str]()
    sc_en_markers, en_chs_counts = dict[str, int](), dict[str, int]()
    for key in localization.profile.keys_of_kind("str"):
        chs_count = en_count = en_marker_count = 0
        for row in localization.rows:
            if not isinstance(val := row.get(key), str):
                continue
            chs_count += helpers.is_readable_chs_path(val)
            en_hit = helpers.is_readable_en_path(val)
            en_count += en_hit
            en_marker_count += en_hit or ("_EN_" in val)
        if chs_count >= cfg.min_readable_rows:
            sc_cands.append(key)
            sc_en_markers[key] = en_marker_count
        if en_count >= cfg.min_readable_rows:
            en_cands.append(key)
            en_chs_counts[key] = chs_count
    if len(sc_cands) > 1:
        sc_cands = [key for key in sc_cands if sc_en_markers[key] == 0] or sc_cands
    if len(en_cands) > 1:
        en_cands = [key for key in en_cands if en_chs_counts[key] == 0] or en_cands
    raw_sc = localization.resolve("scPath", sc_cands, "CHS readable paths")
    raw_en = localization.resolve("enPath", en_cands, "EN readable paths")
    env.finish(localization, schema_models.CORE_TEXT_TABLES[schema_models.LOCALIZATION_TABLE])
    readable_lids = helpers.readable_loc_ids(
        localization.rows, id_key=raw_loc_id, sc_key=raw_sc, en_key=raw_en
    )

    document = env.excel(schema_models.DOCUMENT_TABLE)
    doc_textmap = document.tm_cands()
    raw_doc_id = document.unique_id(exclude=set(doc_textmap))
    document.fk(
        "contentLocalizedIds",
        readable_lids,
        is_list=True,
        min_rate=0.50,
        min_matches=cfg.min_readable_rows,
    )
    document.resolve("titleTextMapHash", doc_textmap, "TextMap hash lookup")
    env.finish(document, schema_models.CORE_TEXT_TABLES[schema_models.DOCUMENT_TABLE])
    doc_ids = helpers.collect_int_ids(document.rows, raw_doc_id)

    for table_path, id_field, fk_field in (
        (schema_models.WEAPON_TABLE, "id", "storyId"),
        (schema_models.RELIQUARY_TABLE, "id", "storyId"),
        (schema_models.AVATAR_COSTUME_TABLE, "skinId", "itemId"),
    ):
        table_scope = env.excel(table_path)
        raw_fk = table_scope.fk(
            fk_field, doc_ids, min_rate=cfg.min_doc_join_rate, min_matches=cfg.min_doc_join_matches
        )
        textmap_cands = table_scope.tm_cands()
        table_scope.unique_id(id_field, exclude=set(textmap_cands) | {raw_fk})
        table_scope.resolve("nameTextMapHash", textmap_cands, "TextMap hash lookup")
        env.finish(table_scope, schema_models.CORE_TEXT_TABLES[table_path])

    flycloak = env.excel(schema_models.AVATAR_FLYCLOAK_TABLE)
    flycloak_textmap = flycloak.tm_cands()
    flycloak.resolve("nameTextMapHash", flycloak_textmap, "TextMap hash lookup")
    flycloak_fk = flycloak.fk_cands(
        doc_ids, min_rate=cfg.min_doc_join_rate, min_matches=cfg.min_doc_join_matches
    )
    flycloak_ids = flycloak.unique_id_cands(exclude=set(flycloak_textmap))
    twins = [col for col in flycloak_ids if col in flycloak_fk]
    has_named = any(
        flycloak.has_override(field_name)
        or tier3_disambiguate(canonical_field=field_name, candidates=cands, channel=env.channel)[0]
        is not None
        for field_name, cands in (("flycloakId", flycloak_ids), ("materialId", flycloak_fk))
    )
    if (
        not has_named
        and len(flycloak_ids) == 2
        and len(flycloak_fk) == 2
        and len(twins) == 2
        and all(row.get(twins[0]) == row.get(twins[1]) for row in flycloak.rows)
    ):
        first_col, second_col = twins
        detail = f"element-wise identical pair ({first_col}, {second_col}) -> Document.id"
        for field_name, raw_key in (("flycloakId", first_col), ("materialId", second_col)):
            flycloak.resolved[field_name] = raw_key
            env.diagnostics.append(
                schema_models.FieldDiagnostic(
                    source=schema_models.AVATAR_FLYCLOAK_TABLE,
                    canonical_field=field_name,
                    raw_key=raw_key,
                    tier="tier1+identical_twin",
                    detail=detail,
                )
            )
    else:
        flycloak.resolve("flycloakId", flycloak_ids, "unique positive int primary key")
        flycloak.resolve("materialId", flycloak_fk, "Document.id FK")
    env.finish(flycloak, schema_models.CORE_TEXT_TABLES[schema_models.AVATAR_FLYCLOAK_TABLE])
