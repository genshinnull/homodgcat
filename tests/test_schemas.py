from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path

import pytest

from homodgcat.core.types import Channel
from homodgcat.core.version import beta_series_label, parse_version
from homodgcat.dialogue import extractors as dialogue_extractors
from homodgcat.schemas import helpers as schema_helpers
from homodgcat.schemas import loader as schema_loader
from homodgcat.schemas import models as schema_models
from homodgcat.schemas import resolver as schema_resolver
from homodgcat.schemas import solver as schema_solver
from homodgcat.schemas import validator as schema_validator
from homodgcat.sources.timeline import Snapshot, load_timeline

from . import _fixtures as fx

_LOW_CFG = schema_models.ResolverConfig(
    min_readable_rows=1, min_doc_join_matches=1, min_textmap_matches=1, min_talk_title_hits=1
)
_TG, _CG, _QG = (
    schema_models.BINOUTPUT_TALK_GROUP,
    schema_models.BINOUTPUT_TALK_COOP_GROUP,
    schema_models.BINOUTPUT_QUEST_GROUP,
)
_AG, _GG, _SG = (
    schema_models.BINOUTPUT_ACTIVITY_GROUP,
    schema_models.BINOUTPUT_GADGET_GROUP,
    schema_models.BINOUTPUT_STORYBOARD_GROUP,
)


def _make_snapshot(files: Mapping[str, object], version: str = "7.2") -> Snapshot:
    ver, rdr = parse_version(version), fx.MemoryReader(files)
    return Snapshot(ver, 0, rdr, rdr, False, ver)


def _j(payload: object) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _fin(
    tbl: str,
    field: str,
    cands: list[str],
    ch: Channel = "REL",
) -> tuple[str, schema_models.FieldDiagnostic]:
    return schema_solver.finalize_field(
        table_path=tbl,
        canonical_field=field,
        tier1_candidates=cands,
        resolved_so_far={},
        channel=ch,
    )


def _canonical_for_files(
    files: Mapping[str, object], version: str = "7.2"
) -> schema_models.FieldMapping:
    bmap = fx.canonical_field_mapping(version, include_dialogue=True)
    file_keys = set(files)
    sources = {}
    for src_key, src_map in bmap.sources.items():
        if src_key in schema_models.OPTIONAL_DIALOGUE_SOURCES:
            if src_key.startswith("ExcelBinOutput/"):
                if src_key not in file_keys:
                    continue
            else:
                prefix = src_key.split("*", 1)[0]
                if not any(path.startswith(prefix) for path in file_keys):
                    continue
        sources[src_key] = src_map
    return schema_models.FieldMapping(version=bmap.version, sources=sources)


def _bad(files: Mapping[str, object], fmap: schema_models.FieldMapping, pat: str) -> BaseException:
    fn = schema_validator.validate_snapshot_schema
    return fx.assert_raises(
        schema_models.SchemaValidationError,
        fn,
        _make_snapshot(files),
        fmap,
        config=_LOW_CFG,
        match=pat,
    )


_TD, _QD = ("talkId", "dialogList"), ("id", "subQuests")
_ACTIVE_CASES: list[tuple[str, tuple[str, ...], dict[str, object], bool]] = [
    (_TG, _TD, {"talkId": 1, "dialogList": [{"id": 10}]}, True),
    (_TG, _TD, {"talkId": 1, "dialogList": []}, False),
    (_CG, _TD, {"talkId": True, "dialogList": [{"id": 10}]}, False),
    (_QG, _QD, {"id": 101, "subQuests": []}, True),
    (_QG, _QD, {"id": 101, "subQuests": ["not_a_dict"]}, False),
    (_QG, _QD, {"STALE_ID": 101, "STALE_SQ": []}, False),
    (_AG, ("activityId", "talks"), {"activityId": 5001, "talks": []}, False),
    (_GG, ("talks",), {"talks": [{"id": 1}]}, True),
    (_SG, ("talks",), {"talks": [{"id": 1}]}, True),
]
_EXCL = (
    *("ActivityGroup", "BlossomGroup", "Coop", "FurnitureGroup"),
    *("GadgetGroup", "NpcGroup", "SceneryGroup", "StoryboardGroup"),
)
_T_PATHS = (
    *("BinOutput/Talk/FreeGroup/1001.json", "BinOutput/Talk/12345.json"),
    *("BinOutput/Talk/Quest/3001.json", "BinOutput/Talk/CustomFutureDir/999.json"),
)
_F_PATHS = (
    *("BinOutput/Talk/Quest/GlobalDialog.json", "BinOutput/Talk/FreeGroup/1001.txt"),
    "BinOutput/Quest/1001.json",
    *(f"BinOutput/Talk/{g}/sample.json" for g in _EXCL),
)
_ORD_CASES = [(p, True) for p in _T_PATHS] + [(p, False) for p in _F_PATHS]


class TestSchemas:
    def test_detect_and_filter_required_element_keys_for_stale_talks(self) -> None:
        active_node = {"id": 1, "talkContentTextMapHash": 100, "DNMLOKMIDIO": "", "IFIIEEEOPGL": ""}
        stale_node = {"id": 2, "talkContentTextMapHash": 200, "talkAudioName": ""}
        docs: list[dict[str, object]] = [
            {"talkId": 10, "dialogList": [{**active_node, "nextDialogs": [2]}]},
            {"talkId": 11, "dialogList": [active_node]},
            {"talkId": 12, "dialogList": [active_node]},
            {"talkId": 13, "dialogList": [active_node]},
            {"talkId": 99, "dialogList": [stale_node]},
        ]
        req_keys = schema_helpers.detect_required_element_keys(docs, "dialogList")
        assert req_keys == ("DNMLOKMIDIO", "IFIIEEEOPGL")
        assert schema_helpers.is_active_binoutput_doc(
            docs[0], _CG, {"talkId": "talkId", "dialogList": "dialogList"}, req_keys
        )
        assert not schema_helpers.is_active_binoutput_doc(
            docs[-1], _CG, {"talkId": "talkId", "dialogList": "dialogList"}, req_keys
        )

        files = fx.build_snapshot_files("7.2", include_dialogue=True)
        for path, raw_text in list(files.items()):
            if path.startswith("BinOutput/Talk/Coop/") or schema_helpers.is_ordinary_talk_path(
                path
            ):
                doc = json.loads(raw_text)
                for node in doc.get("dialogList", []):
                    node["DNMLOKMIDIO"] = ""
                    node["IFIIEEEOPGL"] = ""
                files[path] = _j(doc)
        first_coop_path = min(p for p in files if p.startswith("BinOutput/Talk/Coop/"))
        coop_prefix = first_coop_path.rsplit("/", 1)[-1].split("_", 1)[0]
        extra_coop_base = json.loads(files[first_coop_path])
        for suffix in (1, 2, 3):
            copy_doc = json.loads(_j(extra_coop_base))
            copy_doc["talkId"] = 5010 + suffix
            files[f"BinOutput/Talk/Coop/{coop_prefix}_{5010 + suffix}.json"] = _j(copy_doc)
        stale_coop = {
            "talkId": 5999,
            "type": "COOP",
            "dialogList": [
                {
                    "id": 99599901,
                    "nextDialogs": [],
                    "talkRole": {"type": "TALK_ROLE_PLAYER", "id": ""},
                    "talkContentTextMapHash": fx.TM_DL_AQ_1,
                    "talkRoleNameTextMapHash": 0,
                    "talkShowType": "TALK_SHOW_DEFAULT",
                    "talkAudioName": "",
                }
            ],
        }
        files[f"BinOutput/Talk/Coop/{coop_prefix}_5999.json"] = _j(stale_coop)
        files["BinOutput/Talk/Quest/995999.json"] = _j(stale_coop)
        snap = _make_snapshot(files, version="7.3")
        mapping, _ = schema_resolver.resolve_snapshot_schema(snap, config=_LOW_CFG)
        assert {"DNMLOKMIDIO", "IFIIEEEOPGL"} <= set(mapping.sources[_CG].required_element_keys)
        assert {"DNMLOKMIDIO", "IFIIEEEOPGL"} <= set(mapping.sources[_TG].required_element_keys)
        assert schema_validator.validate_snapshot_schema(snap, mapping, config=_LOW_CFG).ok is True

        raw_non_ord = dialogue_extractors.extract_non_ordinary_binoutput(
            snap.open_dialogue_reader(), mapping, version_label="7.3"
        )
        assert 5999 not in {t.talk_id for t in raw_non_ord.coop_talks}
        raw_ord = dialogue_extractors.extract_ordinary_talks_subset(
            snap.open_dialogue_reader(),
            mapping,
            schema_helpers.list_binoutput_group_files(snap.open_dialogue_reader(), _TG),
            version_label="7.3",
        )
        assert 5999 not in {t.talk_id for t in raw_ord}

    def test_finalize_field_tier3_exact_canonical_beta_snake_case_and_ambiguity(self) -> None:
        cands, ft = ["OBF_OTHER", "material_id"], schema_models.AVATAR_FLYCLOAK_TABLE
        err = schema_models.SchemaResolutionError
        w1, d1 = _fin(_TG, "dialogList.id", ["OBF_X", "id"])
        assert (w1, d1.tier) == ("id", "tier3")
        w2, d2 = _fin(ft, "materialId", cands, "BETA")
        assert (w2, d2.tier) == ("material_id", "tier3") and "snake_case" in d2.detail
        fx.assert_raises(err, _fin, ft, "materialId", cands, "REL")
        fx.assert_raises(err, _fin, schema_models.WEAPON_TABLE, "storyId", [], "REL")

    def test_tier1_flycloak_identical_twin_and_gadget_low_hit_rate(self) -> None:
        files, ft = (
            fx.build_snapshot_files("7.2", include_dialogue=True),
            schema_models.AVATAR_FLYCLOAK_TABLE,
        )
        tw = [
            {"OBF_TWIN_A": 60001 + i, "OBF_TWIN_B": 60001 + i, "nameTextMapHash": 101_115}
            for i in range(2)
        ]
        files[ft] = _j(tw)
        g_pad = [
            {"id": 3002 + i, "nameTextMapHash": 999_999_002 + i, "OBF_INTERACT": 999_888_000 + i}
            for i in range(24)
        ]
        g0 = {"id": 3001, "nameTextMapHash": 999_999_001, "OBF_INTERACT": fx.TM_GADGET_SIGN}
        files[schema_models.GADGET_TABLE] = _j([g0, *g_pad])
        mapping, rep = schema_resolver.resolve_snapshot_schema(
            _make_snapshot(files), config=_LOW_CFG
        )
        fly = mapping.get_fields(ft)
        assert "flycloakId" not in fly and fly["materialId"] == "OBF_TWIN_A"
        tiers = {d.canonical_field: d.tier for d in rep.diagnostics if d.source == ft}
        assert tiers["materialId"] == "tier1+identical_twin"
        assert mapping.raw_key(schema_models.GADGET_TABLE, "nameTextMapHash") == "OBF_INTERACT"

    @pytest.mark.parametrize(("grp", "keys", "doc", "expected"), _ACTIVE_CASES)
    def test_is_active_binoutput_doc_rules(
        self, grp: str, keys: tuple[str, ...], doc: dict[str, object], expected: bool
    ) -> None:
        assert schema_helpers.is_active_binoutput_doc(doc, grp, {k: k for k in keys}) is expected

    def test_select_dominant_binoutput_docs_majority_and_tiebreak(self) -> None:
        docs: list[dict[str, object]] = [
            {"NEW_LIST": [{"a": 1}]},
            {"NEW_LIST": [{"a": 2}]},
            {"STALE_LIST": [{"a": 3}]},
        ]
        sel, key = schema_helpers.select_dominant_binoutput_docs(docs)
        assert (key, len(sel)) == ("NEW_LIST", 2)
        tied: list[dict[str, object]] = [{"Z_KEY": [{"a": 1}]}, {"A_KEY": [{"a": 2}]}]
        assert schema_helpers.select_dominant_binoutput_docs(tied)[1] == "A_KEY"
        fx.assert_raises(
            schema_models.SchemaError,
            schema_helpers.select_dominant_binoutput_docs,
            [{"empty": []}],
        )

    def test_stale_binoutput_file_isolated_during_full_resolution(self) -> None:
        files = fx.build_snapshot_files("7.2", include_dialogue=True)
        stale_t = {"OLD_TALK_ID": 99999, "OLD_TYPE": "QUEST", "OLD_DIALOG_LIST": [{"OLD_ID": 1}]}
        files["BinOutput/Talk/Quest/99999.json"] = _j(stale_t)
        q201 = {"id": 201, "subQuests": [], "talks": [], "dialogList": []}
        files["BinOutput/Quest/201.json"] = _j(q201)
        m, _ = schema_resolver.resolve_snapshot_schema(_make_snapshot(files), config=_LOW_CFG)
        assert m.raw_key(_TG, "dialogList") == "dialogList"
        assert m.raw_key(_QG, "subQuests") == "subQuests"

    def test_validate_source_fields_structural_rules(self) -> None:
        nd = {"id": 500, "nullCol": None, "boolCol": True}
        rows: list[dict[str, object]] = [{"id": 100, "dialogList": [nd]}]
        req = ("id", "dialogList", "dialogList.id")
        opt = ("dialogList.talkTitleTextMapHash", "dialogList.optionIcon")
        ks = {(_QG, f): schema_models.ALL_FIELD_KINDS[(_QG, f)] for f in (*req, *opt)}
        ok_m = {"id": "id", "dialogList": "dialogList", "dialogList.id": "id"}
        diags, errs = schema_validator.validate_source_fields(
            _QG, rows, ok_m, required_fields=req, optional_fields=opt, field_kinds=ks
        )
        assert not errs and len(diags) == 3
        bad_m = {"dialogList": "dialogList", "dialogList.id": "nullCol"}
        bad_m.update({"dialogList.talkTitleTextMapHash": "nullCol", "dialogList.optionIcon": ""})
        _, bad_e = schema_validator.validate_source_fields(
            _QG, rows, bad_m, required_fields=req, optional_fields=opt, field_kinds=ks
        )
        joined = "\n".join(bad_e)
        msgs = (
            *("Missing mapping", "Empty raw key mapping for optional"),
            *("Duplicate raw key 'nullCol'", "column missing or fails expected JSON type"),
        )
        assert all(msg in joined for msg in msgs)

    def test_validate_snapshot_schema_phase1_and_phase2_semantic_failures(self) -> None:
        base = fx.build_snapshot_files("7.2", include_dialogue=True)
        bmap = _canonical_for_files(base)
        assert (
            schema_validator.validate_snapshot_schema(
                _make_snapshot(base), bmap, config=_LOW_CFG
            ).ok
            is True
        )
        no_d = {k: v for k, v in bmap.sources.items() if k != schema_models.DOCUMENT_TABLE}
        _bad(
            base,
            schema_models.FieldMapping(version="7.2", sources=no_d),
            re.escape(schema_models.DOCUMENT_TABLE),
        )
        mq_r = [
            {**r, "mainQuestTag": "BAD_TAG"}
            for r in json.loads(base[schema_models.MAIN_QUEST_TABLE])
        ]
        tk, dk = "titleTextMapHash", "descTextMapHash"
        anec_r = [
            {**r, tk: r[dk], dk: r[tk]} for r in json.loads(base[schema_models.ANECDOTE_TABLE])
        ]
        assert fx.TM_ANEC_OLD_TITLE != fx.TM_ANEC_OLD_DESC
        assert fx.TM_ANEC_NEW_TITLE != fx.TM_ANEC_NEW_DESC
        bad_wpn = _j([{"id": 11401, "nameTextMapHash": 101_112, "storyId": 999_999}])
        bad_mtm = _j([{"textMapId": "HERO_M", "textMapContentTextMapHash": 888_888_888}])
        w, mt = schema_models.WEAPON_TABLE, schema_models.MANUAL_TEXTMAP_TABLE
        mq, an = schema_models.MAIN_QUEST_TABLE, schema_models.ANECDOTE_TABLE
        for tbl, body, pat in (
            (w, bad_wpn, re.escape(f"{w}.storyId")),
            (mt, bad_mtm, re.escape(f"{mt}.textMapContentTextMapHash")),
            (mq, _j(mq_r), re.escape(f"{mq}.mainQuestTag")),
            (an, _j(anec_r), f"{re.escape(an)}.*{tk}.*{dk}"),
        ):
            _bad({**base, tbl: body}, bmap, pat)
        q_f = {**bmap.sources[_QG].fields, "dialogList.optionIcon": ""}
        q_s = {**bmap.sources, _QG: schema_models.SourceFieldMapping(fields=q_f)}
        _bad(
            base,
            schema_models.FieldMapping(version=bmap.version, sources=q_s),
            re.escape(f"{_QG}.dialogList.optionIcon"),
        )

    def test_resolve_field_mapping_dict_lookup_variants(self) -> None:
        bmap = fx.canonical_field_mapping("7.2", include_dialogue=False)
        rel_v, beta_v = parse_version("7.2"), parse_version("7.2.54")
        beta_m = schema_models.FieldMapping(version="7.2.5x", sources={})
        assert (
            schema_loader.resolve_field_mapping({"7.2": bmap, "7.2.5x": beta_m}, beta_v) is beta_m
        )
        assert (
            schema_loader.resolve_field_mapping({rel_v.code: bmap, beta_v.code: beta_m}, beta_v)
            is beta_m
        )
        fx.assert_raises(KeyError, schema_loader.resolve_field_mapping, {"7.2": bmap}, beta_v)

    def test_en_path_untranslated_chs_soft_purity_fallback(self) -> None:
        files = fx.build_snapshot_files("7.2", include_dialogue=False)
        rows = json.loads(files[schema_models.LOCALIZATION_TABLE])
        rows[0]["enPath"] = "ART/UI/Readable/CHS/BookExclusive_CHS"
        files[schema_models.LOCALIZATION_TABLE] = _j(rows)
        sn = _make_snapshot(files, "7.2.54")
        fm, _ = schema_resolver.resolve_snapshot_schema(sn, config=_LOW_CFG, include_dialogue=False)
        lt = schema_models.LOCALIZATION_TABLE
        assert (fm.raw_key(lt, "enPath"), fm.raw_key(lt, "scPath")) == ("enPath", "scPath")

    def test_quest_resolver_falls_back_when_stale_majority_lacks_subquests(self) -> None:
        files = fx.build_snapshot_files("7.2", include_dialogue=True)
        for i in range(12):
            files[f"BinOutput/Quest/stale_{i}.json"] = _j({"bogusList": [{"unrelated": i}]})
        q_map, _ = schema_resolver.resolve_snapshot_schema(_make_snapshot(files), config=_LOW_CFG)
        assert q_map.raw_key(_QG, "subQuests") == "subQuests"

    def test_quest_resolver_resolves_optional_subquest_show_type(self) -> None:
        base = fx.build_snapshot_files("7.2", include_dialogue=True)
        base_map, _ = schema_resolver.resolve_snapshot_schema(_make_snapshot(base), config=_LOW_CFG)
        assert "subQuests.showType" not in base_map.sources[_QG].fields

        files = dict(base)
        quest_paths = sorted(p for p in files if p.startswith("BinOutput/Quest/"))
        for idx, path in enumerate(quest_paths):
            doc = json.loads(files[path])
            for sub in doc.get("subQuests", []):
                sub["OBF_SHOW"] = "QUEST_HIDDEN"
                sub["showGuide"] = "QUEST_GUIDE_ITEM_DISABLE"
                if idx == 0:
                    sub["OBF_FAIL"] = "QUEST_HIDDEN"
            files[path] = _j(doc)
        snap = _make_snapshot(files)
        q_map, report = schema_resolver.resolve_snapshot_schema(snap, config=_LOW_CFG)
        assert q_map.raw_key(_QG, "subQuests.showType") == "OBF_SHOW"
        show_diag = next(
            d
            for d in report.diagnostics
            if d.source == _QG and d.canonical_field == "subQuests.showType"
        )
        assert show_diag.tier == "tier1"
        assert schema_validator.validate_snapshot_schema(snap, q_map, config=_LOW_CFG).ok is True

        for bad_val in ("", "showGuide"):
            bad_fields = {**q_map.sources[_QG].fields, "subQuests.showType": bad_val}
            bad_sources = {
                **q_map.sources,
                _QG: schema_models.SourceFieldMapping(fields=bad_fields),
            }
            _bad(
                files,
                schema_models.FieldMapping(version=q_map.version, sources=bad_sources),
                re.escape(f"{_QG}.subQuests.showType"),
            )

        tied_files = dict(base)
        for path in quest_paths:
            doc = json.loads(tied_files[path])
            for sub in doc.get("subQuests", []):
                sub["OBF_SHOW"] = "QUEST_HIDDEN"
                sub["OBF_FAIL"] = "QUEST_HIDDEN"
            tied_files[path] = _j(doc)
        exc = fx.assert_raises(
            schema_models.SchemaResolutionError,
            schema_resolver.resolve_snapshot_schema,
            _make_snapshot(tied_files),
            config=_LOW_CFG,
        )
        assert "['OBF_FAIL', 'OBF_SHOW']" in str(exc)

    def test_validate_snapshot_schema_rejects_zero_role_names_stale_coop_and_multi_errors(
        self,
    ) -> None:
        base = fx.build_snapshot_files("7.2", include_dialogue=True)
        bmap = _canonical_for_files(base)
        zero_rn = dict(base)
        for path, content in list(zero_rn.items()):
            if schema_helpers.is_ordinary_talk_path(path):
                doc = json.loads(content)
                for node in doc.get("dialogList", []):
                    node["talkRoleNameTextMapHash"] = 0
                zero_rn[path] = _j(doc)
        _bad(zero_rn, bmap, "talkRoleNameTextMapHash")
        st_j = _j({"staleKey": []})
        stale = {k: (st_j if k.startswith("BinOutput/Talk/Coop/") else v) for k, v in base.items()}
        _bad(stale, bmap, re.escape(_CG))
        ch_rows = [
            {**r, "beginQuestId": 999_999_900}
            for r in json.loads(base[schema_models.CHAPTER_TABLE])
        ]
        bad_mtm = _j([{"textMapId": "HERO_M", "textMapContentTextMapHash": 999_999_999}])
        both = {
            **base,
            schema_models.MANUAL_TEXTMAP_TABLE: bad_mtm,
            schema_models.CHAPTER_TABLE: _j(ch_rows),
        }
        fn = schema_validator.validate_snapshot_schema
        exc = fx.assert_raises(
            schema_models.SchemaValidationError, fn, _make_snapshot(both), bmap, config=_LOW_CFG
        )
        assert schema_models.MANUAL_TEXTMAP_TABLE in str(exc) and "beginQuestId" in str(exc)

    @pytest.mark.parametrize(("path", "expected"), _ORD_CASES)
    def test_is_ordinary_talk_path_inclusion_and_exclusion_rules(
        self, path: str, expected: bool
    ) -> None:
        assert schema_helpers.is_ordinary_talk_path(path) is expected

    def test_resolve_and_check_active_schemas_artifact_invariants(
        self, schema_cli_workspace: fx.SyntheticWorkspace, tmp_path: Path
    ) -> None:
        out_dir, ws = tmp_path / "resolved_schemas", schema_cli_workspace
        with load_timeline(ws.sources_path, registry_path=ws.registry_path) as tl:
            resolved = schema_resolver.resolve_active_schemas(tl, out_dir=out_dir)
            compact = schema_resolver.check_active_schemas(tl, include_diagnostics=False)
            verbose = schema_resolver.check_active_schemas(tl, include_diagnostics=True)
        assert set(resolved) == {"7.1", "7.2", "7.2.5x"}
        assert compact.ok is True and all(i.diagnostics == () for i in compact.snapshots)
        assert verbose.ok is True
        assert all(len(i.diagnostics) == i.fields > 0 for i in verbose.snapshots)
        written = sorted(out_dir.glob("field_mappings_*.json"))
        exp_n = [f"field_mappings_{v}.json" for v in ("7.1", "7.2.5x", "7.2")]
        assert [p.name for p in written] == exp_n
        for path in written:
            m = schema_loader.load_field_mapping(path)
            is_beta = m.version.endswith(".5x")
            assert path.name == f"field_mappings_{m.version}.json"
            if is_beta:
                assert beta_series_label(m.version.replace(".5x", ".50")) == m.version
            exp = dict(schema_models.CORE_TEXT_TABLES)
            if not is_beta:
                exp.update(
                    {
                        src: fields
                        for src, fields in schema_models.DIALOGUE_SOURCES.items()
                        if src not in schema_models.OPTIONAL_DIALOGUE_SOURCES
                    }
                )
            for src_path, req_fields in exp.items():
                fmap = m.sources[src_path].fields
                opt = set(schema_models.DIALOGUE_OPTIONAL_FIELDS.get(src_path, ()))
                assert not (set(fmap) - (set(req_fields) | opt))
                dedups = [(c.rpartition(".")[0], fmap[c]) for c in req_fields]
                assert all(k.strip() for _, k in dedups) and len(dedups) == len(set(dedups))
            if not is_beta:
                assert schema_models.QUEST_CODEX_TABLE in m.sources
                assert schema_models.BINOUTPUT_CODEX_QUEST_GROUP in m.sources
                assert schema_models.BINOUTPUT_CUTSCENE_GROUP in m.sources
                assert (
                    "suggestTrackMainQuestList" in m.sources[schema_models.MAIN_QUEST_TABLE].fields
                )
                assert "groupId" in m.sources[schema_models.CHAPTER_TABLE].fields

    def test_storyboard_optional_group_id_and_reminder_next_id_disambiguation(self) -> None:
        files = fx.build_snapshot_files("7.2", include_dialogue=True)
        expected_links: list[tuple[int, int]] = []
        for path, raw_text in list(files.items()):
            if path.startswith("BinOutput/Talk/StoryboardGroup/"):
                sb_doc = json.loads(raw_text)
                gid = sb_doc.pop("groupId")
                sb_doc["PHBCHAPNGHJ"] = 3_121_699_040 + gid
                files[path] = _j(sb_doc)
                for talk in sb_doc["talks"]:
                    expected_links.append((talk["id"], gid))

        rem_rows = json.loads(files[schema_models.REMINDER_TABLE])
        sample_spk = rem_rows[0]["speakerTextMapHash"]
        sample_cnt = rem_rows[0]["contentTextMapHash"]
        chs_tm = json.loads(files["TextMap/TextMapCHS.json"])
        chs_tm[str(sample_spk)] = "派蒙"
        chs_tm[str(sample_cnt)] = "这是一段明显比说话人名字长很多的提示内容文本。"
        files["TextMap/TextMapCHS.json"] = _j(chs_tm)
        for extra_id in range(9010, 9020):
            rem_rows.append(
                {
                    "id": extra_id,
                    "nextReminderId": extra_id + 1 if extra_id < 9019 else 0,
                    "speakerTextMapHash": sample_spk,
                    "contentTextMapHash": sample_cnt,
                }
            )
        obf_rem = [
            {
                "LAJGDDBHHPP": row["id"],
                "NPKOHNMICFD": row["nextReminderId"],
                "OBF_SPEAKER": row["speakerTextMapHash"],
                "OBF_CONTENT": row["contentTextMapHash"],
                **(
                    {"GJFOPPCMKFK": row["nextReminderId"]}
                    if idx == 0 and row["nextReminderId"]
                    else {}
                ),
            }
            for idx, row in enumerate(rem_rows)
        ]
        files[schema_models.REMINDER_TABLE] = _j(obf_rem)

        quest_paths = sorted(p for p in files if p.startswith("BinOutput/Quest/"))
        sub_idx = 0
        for path in quest_paths:
            q_doc = json.loads(files[path])
            subs = q_doc.get("subQuests", [])
            if sub_idx == 0 and subs:
                tpl = subs[0]
                for extra in range(1, 5):
                    subs.append(
                        {
                            **tpl,
                            "subId": tpl["subId"] + extra * 10,
                            "order": tpl["order"] + extra,
                        }
                    )
            for sub in subs:
                sub["OBF_DESC"] = sub.pop("descTextMapHash")
                step_val = sub.pop("stepDescTextMapHash")
                sub["OBF_STEP"] = step_val if sub_idx < 2 else 0
                sub["OBF_NOISE_A"] = fx.TM_DL_AQ_1 if sub_idx == 0 else 0
                sub["OBF_NOISE_B"] = fx.TM_DL_AQ_1 if sub_idx == 0 else 0
                sub_idx += 1
            files[path] = _j(q_doc)
        assert sub_idx >= 6

        snap = _make_snapshot(files, version="7.3")
        mapping, report = schema_resolver.resolve_snapshot_schema(snap, config=_LOW_CFG)
        schema_validator.validate_snapshot_schema(
            snap, mapping, config=_LOW_CFG, include_dialogue=True
        )
        sb_fields = mapping.get_fields(_SG)
        assert "groupId" not in sb_fields
        assert mapping.raw_key(schema_models.REMINDER_TABLE, "nextReminderId") == "NPKOHNMICFD"
        assert mapping.raw_key(schema_models.REMINDER_TABLE, "speakerTextMapHash") == "OBF_SPEAKER"
        assert mapping.raw_key(schema_models.REMINDER_TABLE, "contentTextMapHash") == "OBF_CONTENT"
        assert mapping.raw_key(_QG, "subQuests.descTextMapHash") == "OBF_DESC"
        assert mapping.raw_key(_QG, "subQuests.stepDescTextMapHash") == "OBF_STEP"
        tiers = {(d.source, d.canonical_field): d.tier for d in report.diagnostics}
        assert tiers[(schema_models.REMINDER_TABLE, "contentTextMapHash")] == "tier1"
        assert tiers[(schema_models.REMINDER_TABLE, "speakerTextMapHash")] == "tier1"
        assert tiers[(_QG, "subQuests.descTextMapHash")] == "tier1"
        assert tiers[(_QG, "subQuests.stepDescTextMapHash")] == "tier1"

        raw_non_ord = dialogue_extractors.extract_non_ordinary_binoutput(
            snap.open_dialogue_reader(), mapping, version_label="7.3"
        )
        got_links = sorted(
            (lnk.talk_id, lnk.target_id) for lnk in raw_non_ord.storyboard_group_links
        )
        assert got_links == sorted(expected_links)
