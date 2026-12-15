from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import pytest

from homodgcat.config import models as cm
from homodgcat.core.version import parse_version
from homodgcat.schemas import helpers as schema_helpers
from homodgcat.schemas import models as schema_models
from homodgcat.schemas import resolver as schema_resolver
from homodgcat.schemas import validator as schema_validator
from homodgcat.sources.timeline import Snapshot, build_timeline

from . import _fixtures as fx

_LOW_CFG = schema_models.ResolverConfig(
    min_readable_rows=1, min_doc_join_matches=1, min_textmap_matches=1, min_talk_title_hits=1
)
_QG = schema_models.BINOUTPUT_QUEST_GROUP
_CG = schema_models.BINOUTPUT_TALK_COOP_GROUP
_SG = schema_models.BINOUTPUT_STORYBOARD_GROUP
_CX = schema_models.BINOUTPUT_CODEX_QUEST_GROUP
_CS = schema_models.BINOUTPUT_CUTSCENE_GROUP
_TE = schema_models.TALK_EXCEL_TABLE


def _j(payload: object) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _snap(files: Mapping[str, object], version: str = "7.2.54") -> Snapshot:
    ver, rdr = parse_version(version), fx.MemoryReader(files)
    return Snapshot(ver, 0, rdr, rdr, False, ver)


def _beta_dialogue_files() -> dict[str, str]:
    files = fx.build_snapshot_files("7.2", include_dialogue=True)
    talk_rows = json.loads(files.pop("ExcelBinOutput/TalkExcelConfigData_Main.json"))
    talk_rows.append(
        {
            "id": 40007,
            "questId": fx.STORYBOARD_EXISTING_ID,
            "initDialog": 50071,
            "loadType": "TALK_STORYBOARD",
        }
    )
    talk_rows.append(
        {
            "id": 40008,
            "questId": fx.STORYBOARD_NEW_ID,
            "initDialog": 50081,
            "loadType": "TALK_STORYBOARD",
        }
    )
    files["ExcelBinOutput/TalkExcelConfigData.json"] = _j(talk_rows)
    return files


class TestBetaDialogueSchemas:
    @pytest.mark.parametrize("version", ["7.2", "7.3.50"])
    def test_snapshot_has_dialogue_sources_and_gating(self, version: str) -> None:
        base = _beta_dialogue_files()
        assert schema_helpers.snapshot_has_dialogue_sources(_snap(base, version)) is True

        sharded = dict(base)
        sharded["ExcelBinOutput/TalkExcelConfigData_0.json"] = sharded.pop(
            "ExcelBinOutput/TalkExcelConfigData.json"
        )
        assert schema_helpers.snapshot_has_dialogue_sources(_snap(sharded, version)) is True

        missing_cases = (
            lambda d: d.pop(schema_models.NPC_TABLE),
            lambda d: d.pop(schema_models.MAIN_QUEST_TABLE),
            lambda d: d.pop("ExcelBinOutput/TalkExcelConfigData.json"),
            lambda d: [
                d.pop(path) for path in list(d) if schema_helpers.is_ordinary_talk_path(path)
            ],
            lambda d: [d.pop(path) for path in list(d) if path.startswith("BinOutput/Quest/")],
        )
        for drop_required in missing_cases:
            partial = dict(base)
            drop_required(partial)
            assert schema_helpers.snapshot_has_dialogue_sources(_snap(partial, version)) is False

        only_required = {
            path: content
            for path, content in base.items()
            if path
            in {
                schema_models.NPC_TABLE,
                schema_models.MAIN_QUEST_TABLE,
                "ExcelBinOutput/TalkExcelConfigData.json",
            }
            or schema_helpers.is_ordinary_talk_path(path)
            or path.startswith("BinOutput/Quest/")
        }
        assert schema_helpers.snapshot_has_dialogue_sources(_snap(only_required, version)) is True

    def test_optional_binoutput_dirs_omitted_on_beta_snapshot(self) -> None:
        files = {
            path: content
            for path, content in _beta_dialogue_files().items()
            if not path.startswith(
                ("BinOutput/Cutscene/", "BinOutput/Talk/Coop/", "BinOutput/Talk/StoryboardGroup/")
            )
        }
        snap = _snap(files, "7.2.54")
        assert schema_helpers.snapshot_has_dialogue_sources(snap) is True
        mapping, _ = schema_resolver.resolve_snapshot_schema(snap, config=_LOW_CFG)
        assert _CS not in mapping.sources
        assert _CG not in mapping.sources
        assert _SG not in mapping.sources
        assert _CX in mapping.sources
        assert "subQuests.items.cutsceneIndex" not in mapping.get_fields(_CX)
        assert schema_models.ANECDOTE_TABLE in mapping.sources
        assert mapping.raw_key(schema_models.ANECDOTE_TABLE, "storyboardIds") == "storyboardIds"
        assert schema_validator.validate_snapshot_schema(snap, mapping, config=_LOW_CFG).ok is True

        no_sb_talk_rows = [
            row
            for row in json.loads(files["ExcelBinOutput/TalkExcelConfigData.json"])
            if row["loadType"] != "TALK_STORYBOARD"
        ]
        files_no_sb_talk = {
            **files,
            "ExcelBinOutput/TalkExcelConfigData.json": _j(no_sb_talk_rows),
        }
        snap_no_sb = _snap(files_no_sb_talk, "7.2.54")
        mapping_no_sb, _ = schema_resolver.resolve_snapshot_schema(snap_no_sb, config=_LOW_CFG)
        assert mapping_no_sb.raw_key(schema_models.ANECDOTE_TABLE, "storyboardIds") == (
            "storyboardIds"
        )
        assert (
            schema_validator.validate_snapshot_schema(snap_no_sb, mapping_no_sb, config=_LOW_CFG).ok
            is True
        )

        missing_req_sources = {k: v for k, v in mapping.sources.items() if k != _QG}
        fx.assert_raises(
            schema_models.SchemaValidationError,
            schema_validator.validate_snapshot_schema,
            snap,
            schema_models.FieldMapping(version=mapping.version, sources=missing_req_sources),
            config=_LOW_CFG,
            match="BinOutput/Quest",
        )

    def test_optional_excel_and_binoutput_sources_can_all_be_omitted(self) -> None:
        files = _beta_dialogue_files()
        optional_prefixes = (
            "BinOutput/Cutscene/",
            "BinOutput/Talk/Coop/",
            "BinOutput/Talk/StoryboardGroup/",
            "BinOutput/Talk/ActivityGroup/",
            "BinOutput/Talk/GadgetGroup/",
            "BinOutput/CodexQuest/",
        )
        optional_excels = {
            schema_models.GADGET_TABLE,
            schema_models.CHAPTER_TABLE,
            schema_models.NEW_ACTIVITY_TABLE,
            schema_models.NEW_ACTIVITY_MAIN_QUEST_TABLE,
            schema_models.ANECDOTE_TABLE,
            schema_models.REMINDER_TABLE,
            schema_models.QUEST_CODEX_TABLE,
        }
        minimal = {
            path: content
            for path, content in files.items()
            if path not in optional_excels and not path.startswith(optional_prefixes)
        }
        snap = _snap(minimal, "7.3.50")
        mapping, _ = schema_resolver.resolve_snapshot_schema(snap, config=_LOW_CFG)
        assert set(mapping.sources) >= schema_models.REQUIRED_DIALOGUE_SOURCES
        assert not (schema_models.OPTIONAL_DIALOGUE_SOURCES & set(mapping.sources))
        assert schema_validator.validate_snapshot_schema(snap, mapping, config=_LOW_CFG).ok is True

    def test_obfuscated_quest_four_disambiguations_and_tie_rejection(self) -> None:
        files = _beta_dialogue_files()
        q101_talk_a = fx.MQ_AQ_START * 100 + 11
        q101_talk_b = fx.MQ_AQ_START * 100 + 12
        q101_talk_c = fx.MQ_AQ_START * 100 + 13
        q102_talk_a = fx.MQ_AQ_END * 100 + 11
        q102_talk_b = fx.MQ_AQ_END * 100 + 12

        def _obf_sub(
            main_id: int,
            sub_id: int,
            order: int,
            *,
            extra_finish: bool,
            include_fail: bool,
            sparse_flag: int | None = None,
        ) -> dict[str, object]:
            finish_rows: list[dict[str, object]] = [
                {"OBF_FC_TYPE": "QUEST_CONTENT_COMPLETE_TALK", "OBF_FC_PARAM": [q101_talk_a, 0]}
            ]
            if extra_finish:
                finish_rows.append(
                    {
                        "OBF_FC_TYPE": "QUEST_CONTENT_TRIGGER_FIRE",
                        "OBF_FC_PARAM": [sub_id, 1],
                    }
                )
            fail_rows: list[dict[str, object]] = (
                [{"OBF_FC_TYPE": "QUEST_CONTENT_FAIL_TALK", "OBF_FC_PARAM": [q101_talk_b, 0]}]
                if include_fail
                else []
            )
            sub: dict[str, object] = {
                "OBF_SUB_ID": sub_id,
                "OBF_MAIN_ID": main_id * 1000,
                "OBF_ORDER": order,
                "OBF_DESC": fx.TM_SQ_DESC,
                "OBF_STEP": fx.TM_SQ_STEP if order == 1 else 0,
                "OBF_FINISH_COND": finish_rows,
                "OBF_FAIL_COND": fail_rows,
            }
            if sparse_flag is not None:
                sub["OBF_SPARSE_SMALL"] = sparse_flag
            return sub

        def _obf_talk(
            tid: int,
            init_d: int,
            nxt: list[int],
            rnd: list[int],
            sub_id: int,
        ) -> dict[str, object]:
            return {
                "OBF_TALK_ID": tid,
                "OBF_INIT_DIALOG": init_d,
                "OBF_NEXT_TALKS": nxt,
                "OBF_NEXT_RANDOM": rnd,
                "OBF_COND_COMB": "LOGIC_AND",
                "OBF_BEGIN_COND": [
                    {"OBF_BC_TYPE": "QUEST_COND_STATE_EQUAL", "OBF_BC_PARAM": [str(sub_id), "2"]}
                ],
            }

        embed_nodes = [
            {
                "id": 51001,
                "nextDialogs": [51002],
                "talkRole": {"type": "TALK_ROLE_NPC", "id": str(fx.NPC_PAIMON)},
                "talkContentTextMapHash": fx.TM_DL_QUEST_EMBED,
                "talkRoleNameTextMapHash": fx.TM_NPC_PAIMON,
                "talkTitleTextMapHash": fx.TM_TITLE_KNIGHT,
                "talkShowType": "TALK_SHOW_DEFAULT",
                "optionIcon": "UI_Icon_Intee_Talk",
            },
            {
                "id": 51002,
                "nextDialogs": [],
                "talkRole": {"type": "TALK_ROLE_NPC", "id": str(fx.NPC_AMBER)},
                "talkContentTextMapHash": fx.TM_DL_AQ_2,
                "talkRoleNameTextMapHash": 0,
                "talkShowType": "TALK_SHOW_DEFAULT",
            },
        ]

        q101 = {
            "OBF_QUEST_ID": fx.MQ_AQ_START,
            "OBF_SUBQUESTS": [
                _obf_sub(
                    fx.MQ_AQ_START,
                    fx.MQ_AQ_START * 100 + 1,
                    1,
                    extra_finish=True,
                    include_fail=True,
                    sparse_flag=3,
                ),
                _obf_sub(
                    fx.MQ_AQ_START,
                    fx.MQ_AQ_START * 100 + 2,
                    2,
                    extra_finish=True,
                    include_fail=False,
                ),
            ],
            "OBF_TALKS": [
                _obf_talk(
                    q101_talk_a, 50001, [q101_talk_b], [q101_talk_c], fx.MQ_AQ_START * 100 + 1
                ),
                _obf_talk(q101_talk_b, 50031, [q101_talk_c], [], fx.MQ_AQ_START * 100 + 1),
                _obf_talk(q101_talk_c, 50041, [], [], fx.MQ_AQ_START * 100 + 2),
            ],
            "OBF_DIALOGS": embed_nodes,
        }
        q102 = {
            "OBF_QUEST_ID": fx.MQ_AQ_END,
            "OBF_SUBQUESTS": [
                _obf_sub(
                    fx.MQ_AQ_END,
                    fx.MQ_AQ_END * 100 + 1,
                    1,
                    extra_finish=True,
                    include_fail=True,
                ),
                _obf_sub(
                    fx.MQ_AQ_END,
                    fx.MQ_AQ_END * 100 + 2,
                    2,
                    extra_finish=False,
                    include_fail=False,
                ),
            ],
            "OBF_TALKS": [
                _obf_talk(q102_talk_a, 50021, [q102_talk_b], [], fx.MQ_AQ_END * 100 + 1),
                _obf_talk(q102_talk_b, 50022, [], [], fx.MQ_AQ_END * 100 + 2),
            ],
            "OBF_DIALOGS": [],
        }
        files[f"BinOutput/Quest/{fx.MQ_AQ_START}.json"] = _j(q101)
        files[f"BinOutput/Quest/{fx.MQ_AQ_END}.json"] = _j(q102)

        snap = _snap(files, "7.2.54")
        mapping, report = schema_resolver.resolve_snapshot_schema(snap, config=_LOW_CFG)
        q_fields = mapping.get_fields(_QG)
        assert q_fields["subQuests"] == "OBF_SUBQUESTS"
        assert q_fields["talks"] == "OBF_TALKS"
        assert q_fields["subQuests.order"] == "OBF_ORDER"
        assert q_fields["subQuests.finishCond"] == "OBF_FINISH_COND"
        assert q_fields["talks.nextTalks"] == "OBF_NEXT_TALKS"

        tiers = {(d.source, d.canonical_field): d.tier for d in report.diagnostics}
        for field_name in (
            "subQuests",
            "talks",
            "subQuests.order",
            "subQuests.finishCond",
            "talks.nextTalks",
        ):
            assert tiers[(_QG, field_name)] == "tier1"
        assert schema_validator.validate_snapshot_schema(snap, mapping, config=_LOW_CFG).ok is True

        tied_cond_files = dict(files)
        q101_tied = json.loads(tied_cond_files[f"BinOutput/Quest/{fx.MQ_AQ_START}.json"])
        q102_tied = json.loads(tied_cond_files[f"BinOutput/Quest/{fx.MQ_AQ_END}.json"])
        for qdoc in (q101_tied, q102_tied):
            for sub in qdoc["OBF_SUBQUESTS"]:
                sub["OBF_FAIL_COND"] = list(sub["OBF_FINISH_COND"])
        tied_cond_files[f"BinOutput/Quest/{fx.MQ_AQ_START}.json"] = _j(q101_tied)
        tied_cond_files[f"BinOutput/Quest/{fx.MQ_AQ_END}.json"] = _j(q102_tied)
        fx.assert_raises(
            schema_models.SchemaResolutionError,
            schema_resolver.resolve_snapshot_schema,
            _snap(tied_cond_files, "7.2.54"),
            config=_LOW_CFG,
            match="subQuests.finishCond",
        )

        tied_next_files = dict(files)
        q101_next = json.loads(tied_next_files[f"BinOutput/Quest/{fx.MQ_AQ_START}.json"])
        q102_next = json.loads(tied_next_files[f"BinOutput/Quest/{fx.MQ_AQ_END}.json"])
        for qdoc in (q101_next, q102_next):
            for talk in qdoc["OBF_TALKS"]:
                talk["OBF_NEXT_RANDOM"] = list(talk["OBF_NEXT_TALKS"])
        tied_next_files[f"BinOutput/Quest/{fx.MQ_AQ_START}.json"] = _j(q101_next)
        tied_next_files[f"BinOutput/Quest/{fx.MQ_AQ_END}.json"] = _j(q102_next)
        fx.assert_raises(
            schema_models.SchemaResolutionError,
            schema_resolver.resolve_snapshot_schema,
            _snap(tied_next_files, "7.2.54"),
            config=_LOW_CFG,
            match="talks.nextTalks",
        )

    def test_optional_recovery_and_anecdote_fields_resolve_validate_and_omit(self) -> None:
        base_files = _beta_dialogue_files()
        base_snap = _snap(base_files, "7.3.50")
        base_map, _ = schema_resolver.resolve_snapshot_schema(base_snap, config=_LOW_CFG)
        assert "subQuests.exclusiveNpcList" not in base_map.get_fields(_QG)
        assert "talks.npcId" not in base_map.get_fields(_QG)
        assert "freeStyleDic" not in base_map.get_fields(_QG)
        assert "npcId" not in base_map.get_fields(_TE)
        assert "beginCond" not in base_map.get_fields(_TE)
        assert "subQuests.items.itemType" not in base_map.get_fields(_CX)
        assert "subQuests.items.speakerText" not in base_map.get_fields(_CX)

        files = dict(base_files)
        te_rows = json.loads(files["ExcelBinOutput/TalkExcelConfigData.json"])
        for idx, row in enumerate(te_rows):
            row["OBF_TE_NPC"] = [fx.NPC_AMBER, fx.NPC_KAEYA]
            if idx == 0:
                row["OBF_TE_CROWD"] = [fx.NPC_PAIMON]
            row["OBF_FINISH_EXEC"] = [
                {"OBF_EXEC_TYPE": "QUEST_EXEC_NOTIFY", "OBF_EXEC_PARAM": ["1"]}
            ]
            row["OBF_BEGIN_COND"] = (
                [
                    {
                        "OBF_BC_TYPE": "QUEST_COND_ANECDOTE_STATE_EQUALS",
                        "OBF_BC_PARAM": [str(fx.ANECDOTE_NEW_ID), "1"],
                    }
                ]
                if row["loadType"] == "TALK_STORYBOARD"
                else [{"OBF_BC_TYPE": "QUEST_COND_STATE_EQUAL", "OBF_BC_PARAM": ["10101", "2"]}]
            )
        files["ExcelBinOutput/TalkExcelConfigData.json"] = _j(te_rows)

        for q_idx, qid in enumerate((fx.MQ_AQ_START, fx.MQ_AQ_END)):
            q_path = f"BinOutput/Quest/{qid}.json"
            q_doc = json.loads(files[q_path])
            q_doc["OBF_FREESTYLE"] = {str(fx.NPC_AMBER): [1120], str(fx.NPC_KAEYA): []}
            q_doc["OBF_OTHER_DIC"] = {"nested": {"flag": True}}
            subs = q_doc["subQuests"]
            if q_idx == 0:
                tpl = subs[0]
                subs.append({**tpl, "subId": tpl["subId"] + 1, "order": 2})
                subs.append({**tpl, "subId": tpl["subId"] + 2, "order": 3})
            for sub_idx, sub in enumerate(subs):
                sub["OBF_EXCL_NPC"] = [fx.NPC_AMBER, fx.NPC_PAIMON]
                if q_idx == 0 and sub_idx == 0:
                    sub["OBF_MINOR_NPC"] = [fx.NPC_KAEYA]
            for talk_idx, talk in enumerate(q_doc["talks"]):
                talk["OBF_TALK_NPC"] = [fx.NPC_AMBER]
                if q_idx == 0 and talk_idx == 0:
                    talk["OBF_CROWD_NPC"] = [fx.NPC_KAEYA]
            files[q_path] = _j(q_doc)

        cx_path = f"BinOutput/CodexQuest/{fx.MQ_AQ_START}.json"
        cx_doc = json.loads(files[cx_path])
        items = cx_doc["subQuests"][0]["items"]
        items[0]["OBF_ITEM_TYPE"] = "SingleDialogGender"
        items[0]["OBF_SPK"] = {"OBF_TEXT_ID": fx.TM_NPC_AMBER, "OBF_TT": "SpeakerKnown"}
        items[0]["OBF_SPK2"] = {"OBF_TEXT_ID": fx.TM_NPC_KAEYA, "OBF_TT": "SpeakerKnown"}
        items[1]["OBF_ITEM_TYPE"] = "SingleDialog"
        items[1]["OBF_SPK"] = {"OBF_TEXT_ID": fx.TM_NPC_PAIMON, "OBF_TT": "SpeakerPlayer"}
        items[1]["OBF_SPK2"] = {"OBF_TEXT_ID": 0, "OBF_TT": 0}
        items[2]["OBF_ITEM_TYPE"] = "Video"
        items[2]["OBF_SPK"] = {"OBF_TEXT_ID": 0, "OBF_TT": 0}
        items[2]["OBF_SPK2"] = {"OBF_TEXT_ID": 0, "OBF_TT": 0}
        for item in items:
            item.pop("itemType", None)
        files[cx_path] = _j(cx_doc)

        snap = _snap(files, "7.3.50")
        mapping, report = schema_resolver.resolve_snapshot_schema(snap, config=_LOW_CFG)
        assert mapping.raw_key(_TE, "npcId") == "OBF_TE_NPC"
        assert mapping.raw_key(_TE, "beginCond") == "OBF_BEGIN_COND"
        assert mapping.raw_key(_TE, "beginCond.type") == "OBF_BC_TYPE"
        assert mapping.raw_key(_TE, "beginCond.param") == "OBF_BC_PARAM"
        assert mapping.raw_key(_QG, "subQuests.exclusiveNpcList") == "OBF_EXCL_NPC"
        assert mapping.raw_key(_QG, "talks.npcId") == "OBF_TALK_NPC"
        assert mapping.raw_key(_QG, "freeStyleDic") == "OBF_FREESTYLE"
        assert mapping.raw_key(_CX, "subQuests.items.itemType") == "OBF_ITEM_TYPE"
        assert mapping.raw_key(_CX, "subQuests.items.speakerText") == "OBF_SPK"
        assert mapping.raw_key(_CX, "subQuests.items.speakerText.textType") == "OBF_TT"

        tiers = {(d.source, d.canonical_field): d.tier for d in report.diagnostics}
        for key_pair in (
            (_TE, "npcId"),
            (_TE, "beginCond"),
            (_TE, "beginCond.type"),
            (_TE, "beginCond.param"),
            (_QG, "subQuests.exclusiveNpcList"),
            (_QG, "talks.npcId"),
            (_QG, "freeStyleDic"),
            (_CX, "subQuests.items.itemType"),
            (_CX, "subQuests.items.speakerText"),
            (_CX, "subQuests.items.speakerText.textType"),
        ):
            assert tiers[key_pair] == "tier1"
        assert schema_validator.validate_snapshot_schema(snap, mapping, config=_LOW_CFG).ok is True

        bad_q_fields = {**mapping.get_fields(_QG), "freeStyleDic": "OBF_OTHER_DIC"}
        bad_q_map = schema_models.FieldMapping(
            version=mapping.version,
            sources={
                **mapping.sources,
                _QG: schema_models.SourceFieldMapping(
                    fields=bad_q_fields,
                    required_element_keys=mapping.sources[_QG].required_element_keys,
                ),
            },
        )
        fx.assert_raises(
            schema_models.SchemaValidationError,
            schema_validator.validate_snapshot_schema,
            snap,
            bad_q_map,
            config=_LOW_CFG,
            match="freeStyleDic",
        )

        bad_te_fields = {
            **mapping.get_fields(_TE),
            "beginCond": "OBF_FINISH_EXEC",
            "beginCond.type": "OBF_EXEC_TYPE",
            "beginCond.param": "OBF_EXEC_PARAM",
        }
        bad_te_map = schema_models.FieldMapping(
            version=mapping.version,
            sources={
                **mapping.sources,
                _TE: schema_models.SourceFieldMapping(fields=bad_te_fields),
            },
        )
        fx.assert_raises(
            schema_models.SchemaValidationError,
            schema_validator.validate_snapshot_schema,
            snap,
            bad_te_map,
            config=_LOW_CFG,
            match="beginCond.type",
        )

        bad_cx_files = dict(files)
        bad_cx_doc = json.loads(bad_cx_files[cx_path])
        for item in bad_cx_doc["subQuests"][0]["items"]:
            item["OBF_ITEM_TYPE"] = "SingleDialog"
            item["OBF_SPK"] = {"OBF_TEXT_ID": fx.TM_NPC_AMBER, "OBF_TT": "Aside"}
        bad_cx_files[cx_path] = _j(bad_cx_doc)
        bad_cx_exc = fx.assert_raises(
            schema_models.SchemaValidationError,
            schema_validator.validate_snapshot_schema,
            _snap(bad_cx_files, "7.3.50"),
            mapping,
            config=_LOW_CFG,
        )
        assert "subQuests.items.itemType" in str(bad_cx_exc)
        assert "subQuests.items.speakerText.textType" in str(bad_cx_exc)

    def test_active_schema_snapshots_and_uniform_beta_resolution(self, tmp_path: Path) -> None:
        rel_repo = tmp_path / "rel"
        beta_repo = tmp_path / "beta"
        rel_files_71 = fx.build_snapshot_files("7.1", include_dialogue=True)
        rel_files_72 = fx.build_snapshot_files("7.2", include_dialogue=True)
        beta_7254_dlg = _beta_dialogue_files()
        beta_7350_no_dlg = fx.build_snapshot_files("7.2.50", include_dialogue=False)
        beta_7351_dlg = _beta_dialogue_files()

        rel_shas = fx.make_git_repo(
            rel_repo, [("REL 7.1", rel_files_71), ("REL 7.2", rel_files_72)]
        )
        beta_shas = fx.make_git_repo(
            beta_repo,
            [
                ("BETA 7.2.54", beta_7254_dlg),
                ("BETA 7.3.50", beta_7350_no_dlg),
                ("BETA 7.3.51", beta_7351_dlg),
            ],
        )
        configs = (
            cm.ResolvedSourceConfig(
                id="rel-current",
                kind="git",
                channel="REL",
                path=rel_repo,
                commits={
                    parse_version("7.1"): rel_shas[0],
                    parse_version("7.2"): rel_shas[1],
                },
            ),
            cm.ResolvedSourceConfig(
                id="beta-primary",
                kind="git",
                channel="BETA",
                path=beta_repo,
                commits={
                    parse_version("7.2.54"): beta_shas[0],
                    parse_version("7.3.50"): beta_shas[1],
                    parse_version("7.3.51"): beta_shas[2],
                },
            ),
        )
        with build_timeline(configs) as tl:
            selected = schema_resolver.active_schema_snapshots(tl)
            assert [s.version.label for s in selected] == ["7.1", "7.2", "7.2.54", "7.3.51"]
            resolved = schema_resolver.resolve_active_schemas(
                tl, out_dir=tmp_path / "schemas", config=_LOW_CFG, max_workers=2
            )
            assert set(resolved) == {"7.1", "7.2", "7.2.5x", "7.3.5x"}
            for label in ("7.1", "7.2", "7.2.5x", "7.3.5x"):
                assert schema_models.BINOUTPUT_QUEST_GROUP in resolved[label][0].sources
                assert schema_models.BINOUTPUT_TALK_GROUP in resolved[label][0].sources

        no_dlg_beta_configs = (
            configs[0],
            cm.ResolvedSourceConfig(
                id="beta-primary",
                kind="git",
                channel="BETA",
                path=beta_repo,
                commits={parse_version("7.3.50"): beta_shas[1]},
            ),
        )
        with build_timeline(no_dlg_beta_configs) as tl_no_dlg:
            resolved_no_dlg = schema_resolver.resolve_active_schemas(
                tl_no_dlg, config=_LOW_CFG, max_workers=1
            )
            assert set(resolved_no_dlg) == {"7.1", "7.2", "7.3.5x"}
            assert schema_models.BINOUTPUT_QUEST_GROUP not in resolved_no_dlg["7.3.5x"][0].sources
            assert set(resolved_no_dlg["7.3.5x"][0].sources) == set(schema_models.CORE_TEXT_TABLES)
