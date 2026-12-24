from __future__ import annotations

import json
from collections.abc import Mapping

import pytest

from homodgcat.core.version import parse_version
from homodgcat.schemas import helpers as schema_helpers
from homodgcat.schemas import models as schema_models
from homodgcat.schemas import resolver as schema_resolver
from homodgcat.schemas import validator as schema_validator
from homodgcat.sources.timeline import Snapshot

from . import _fixtures as fx

_LOW_CFG = schema_models.ResolverConfig(
    min_readable_rows=1,
    min_doc_join_matches=1,
    min_textmap_matches=1,
    min_talk_title_hits=1,
)


def _j(payload: object) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _make_snapshot(files: Mapping[str, object], version: str = "7.3") -> Snapshot:
    ver, rdr = parse_version(version), fx.MemoryReader(files)
    return Snapshot(ver, 0, rdr, rdr, False, ver)


def _build_phase2_snapshot_files(
    *,
    beta_is_daily_shift: bool = False,
    obfuscate_scenery: bool = False,
    empty_furniture_stubs: bool = False,
    omit_scenery_group: bool = False,
    include_activity_daily_npc: bool = False,
) -> dict[str, str]:
    files = fx.build_snapshot_files("7.2", include_dialogue=True)
    tm_chs = json.loads(files["TextMap/TextMapCHS.json"])
    tm_en = json.loads(files["TextMap/TextMapEN.json"])
    extra_tm = {
        "910001": ("阿圆", "Tubby"),
        "910002": ("万叶", "Kaedehara Kazuha"),
        "910003": ("常驻铁匠", "Daily Blacksmith"),
        "910004": ("七天神像", "Statue of The Seven"),
        "910005": ("尘歌壶花瓶", "Teapot Vase"),
        "910006": ("花瓶描述", "Vase Description"),
        "910007": ("赠礼套装甲", "Gift Suite Alpha"),
        "910008": ("套装描述", "Suite Description"),
        "910009": ("魔晶矿对话", "Crystal Outcrop line"),
        "910010": ("家具对话", "Furniture line"),
        "910011": ("场景对话", "Scenery line"),
        "910012": ("心声闲聊", "Ambient line"),
        "910013": ("常驻对话", "Daily NPC line"),
    }
    for k, (chs, en) in extra_tm.items():
        tm_chs[k] = chs
        tm_en[k] = en
    files["TextMap/TextMapCHS.json"] = _j(tm_chs)
    files["TextMap/TextMapEN.json"] = _j(tm_en)

    npcs = json.loads(files["ExcelBinOutput/NpcExcelConfigData.json"])
    for row in npcs:
        row["jsonName"] = "Npc_Normal"
        row["invisiable"] = False
        if include_activity_daily_npc:
            row["isActivityDailyNpc"] = False
        if beta_is_daily_shift:
            row["isDaily"] = True
            row["HJACCMNLGNF"] = False
        else:
            row["isDaily"] = False

    def _npc_row(
        nid: int,
        name_hash: int,
        json_name: str,
        invisiable: bool,
        is_daily: bool,
        has_move: bool,
        is_activity_daily: bool = False,
    ) -> dict[str, object]:
        row: dict[str, object] = {
            "id": nid,
            "nameTextMapHash": name_hash,
            "jsonName": json_name,
            "invisiable": invisiable,
        }
        if include_activity_daily_npc:
            row["isActivityDailyNpc"] = is_activity_daily
        if beta_is_daily_shift:
            row["isDaily"] = has_move
            row["HJACCMNLGNF"] = is_daily
        else:
            row["isDaily"] = is_daily
            row["hasMove"] = has_move
        return row

    npcs.extend(
        [
            _npc_row(9001, 910002, "Npc_Avatar_Kazuha", False, False, True),
            _npc_row(9002, 910001, "Npc_Homeworld_Tubby", False, False, True),
            _npc_row(9010, 910003, "Npc_Daily_Blacksmith", False, True, True),
            _npc_row(9012, 910003, "Npc_Daily_Merchant", False, True, True),
            _npc_row(9013, 910003, "Npc_Daily_Guard", False, True, True),
            _npc_row(9011, 910004, "ReadableNPC", True, True, False),
            _npc_row(9014, 910003, "Npc_Activity_Daily", False, True, False, True),
        ]
    )
    files["ExcelBinOutput/NpcExcelConfigData.json"] = _j(npcs)

    files["ExcelBinOutput/AvatarExcelConfigData.json"] = _j(
        [
            {"id": 10000047, "nameTextMapHash": 910002, "descTextMapHash": 910006},
            {"id": 10000002, "nameTextMapHash": 910001, "descTextMapHash": 910008},
        ]
    )
    files["ExcelBinOutput/HomeWorldNPCExcelConfigData.json"] = _j(
        [
            {"npcID": 9001, "avatarID": 10000047, "furnitureID": 373175, "talkIDs": [81001]},
            {"npcID": 9002, "avatarID": 10000002, "furnitureID": 373183, "talkIDs": []},
        ]
    )
    files["ExcelBinOutput/HomeWorldFurnitureExcelConfigData.json"] = _j(
        [
            {"id": 373175, "nameTextMapHash": 910005, "descTextMapHash": 910006},
            {"id": 373183, "nameTextMapHash": 910005, "descTextMapHash": 910006},
        ]
    )
    files["ExcelBinOutput/FurnitureSuiteExcelConfigData.json"] = _j(
        [
            {
                "suiteID": 5001,
                "suiteNameTextMapHash": 910007,
                "suiteDescTextMapHash": 910008,
            }
        ]
    )
    files["ExcelBinOutput/HomeWorldEventExcelConfigData.json"] = _j(
        [
            {
                "eventID": 7001,
                "eventType": "HOME_AVATAR_REWARD_EVENT",
                "avatarID": 10000047,
                "furnitureSuitID": 5001,
                "talkID": 81001,
            }
        ]
    )
    if obfuscate_scenery:
        files["ExcelBinOutput/QuestPrimarySceneryExcelConfigData.json"] = _j(
            [
                {
                    "DEKGLAEEENI": 101001,
                    "SUBSCENERY": 10100101,
                    "BLPFIAOHDPK": fx.ACTIVITY_ID * 1000 + 1,
                    "NHMIMCFHEPP": [fx.MQ_AQ_START],
                }
            ]
        )
    else:
        files["ExcelBinOutput/QuestPrimarySceneryExcelConfigData.json"] = _j(
            [
                {
                    "sceneryId": 101001,
                    "subSceneryId": 10100101,
                    "activityCondId": fx.ACTIVITY_ID * 1000 + 1,
                    "questIdList": [fx.MQ_AQ_START],
                }
            ]
        )

    files["BinOutput/Talk/Npc/81001.json"] = _j(
        {
            "talkId": 81001,
            "type": "FREE",
            "dialogList": [
                {
                    "id": 8100101,
                    "talkRole": {"type": "TALK_ROLE_NPC", "id": "9001"},
                    "talkContentTextMapHash": 910013,
                    "talkRoleNameTextMapHash": 910002,
                }
            ],
        }
    )
    for other_nid in (9010, 9012, 9013):
        files[f"BinOutput/Talk/NpcOther/{other_nid}.json"] = _j(
            {
                "talkId": other_nid,
                "type": "FREE",
                "dialogList": [
                    {
                        "id": other_nid * 100 + 1,
                        "talkRole": {"type": "TALK_ROLE_NPC", "id": str(other_nid)},
                        "talkContentTextMapHash": 910012,
                        "talkRoleNameTextMapHash": 910003,
                    }
                ],
            }
        )
    files["BinOutput/Talk/Blossom/82001.json"] = _j(
        {
            "talkId": 82001,
            "type": "BLOSSOM",
            "dialogList": [
                {
                    "id": 8200101,
                    "talkRole": {"type": "TALK_ROLE_NPC", "id": "9010"},
                    "talkContentTextMapHash": 910009,
                    "talkRoleNameTextMapHash": 910003,
                }
            ],
        }
    )
    files["BinOutput/Talk/83001.json"] = _j(
        {
            "talkId": 83001,
            "type": "FURNITURE",
            "dialogList": [
                {
                    "id": 8300101,
                    "talkRole": {"type": "TALK_ROLE_NPC", "id": "9001"},
                    "talkContentTextMapHash": 910010,
                    "talkRoleNameTextMapHash": 910005,
                }
            ],
        }
    )
    files["BinOutput/Talk/Scenery/84001.json"] = _j(
        {
            "talkId": 84001,
            "type": "SCENERY",
            "dialogList": [
                {
                    "id": 8400101,
                    "talkRole": {"type": "TALK_ROLE_NPC", "id": "9010"},
                    "talkContentTextMapHash": 910011,
                    "talkRoleNameTextMapHash": 910003,
                }
            ],
        }
    )

    files["BinOutput/Talk/NpcGroup/9001.json"] = _j(
        {
            "npcId": 9001,
            "talks": [
                {
                    "id": 81001,
                    "initDialog": 8100101,
                    "npcId": [9001],
                    "nextTalks": [],
                    "beginCond": [
                        {"type": "QUEST_COND_AVATAR_FETTER_GT", "param": ["10000047", "3"]}
                    ],
                    "beginCondComb": "LOGIC_AND",
                    "performCfg": "QuestDialogue/HomeWorld/HW_9001",
                }
            ],
        }
    )
    files["BinOutput/Talk/BlossomGroup/82001.json"] = _j(
        {
            "id": 82001,
            "initDialog": 8200101,
            "npcId": [9010],
            "loadType": "TALK_BLOSSOM",
            "beginCond": [{"type": "QUEST_COND_IS_DAYTIME", "param": ["1"]}],
            "beginCondComb": "LOGIC_NONE",
        }
    )
    talk_excel_path = "ExcelBinOutput/TalkExcelConfigData_Main.json"
    talk_excel_rows = json.loads(files[talk_excel_path])
    talk_excel_rows.extend(
        [
            {"id": 81001, "questId": 0, "initDialog": 8100101, "loadType": "TALK_DEFAULT"},
            {"id": 82001, "questId": 0, "initDialog": 8200101, "loadType": "TALK_BLOSSOM"},
            {"id": 83001, "questId": 373175, "initDialog": 8300101, "loadType": "TALK_FURNITURE"},
            {"id": 84001, "questId": 101001, "initDialog": 8400101, "loadType": "TALK_SCENERY"},
        ]
    )
    files[talk_excel_path] = _j(talk_excel_rows)
    if empty_furniture_stubs:
        files["BinOutput/Talk/FurnitureGroup/373175.json"] = _j(
            {"furnitureId": 373175, "talks": []}
        )
    else:
        files["BinOutput/Talk/FurnitureGroup/373175.json"] = _j(
            {
                "HOOFBFJKDMA": 373175,
                "talks": [{"id": 83001, "initDialog": 8300101, "questId": 373175}],
            }
        )
    if not omit_scenery_group:
        files["BinOutput/Talk/SceneryGroup/101001.json"] = _j(
            {
                "PHBCHAPNGHJ": 101001,
                "talks": [
                    {
                        "id": 84001,
                        "initDialog": 8400101,
                        "questId": 101001,
                        "npcId": [9010],
                    }
                ],
            }
        )

    act_path = f"BinOutput/Talk/ActivityGroup/{fx.ACTIVITY_ID}.json"
    act_doc = json.loads(files[act_path])
    for t in act_doc["talks"]:
        t["npcId"] = [9010]
    files[act_path] = _j(act_doc)

    for gad_path in list(files):
        if gad_path.startswith("BinOutput/Talk/GadgetGroup/"):
            gad_doc = json.loads(files[gad_path])
            gad_doc["groupId"] = 133001001
            gad_doc["configId"] = 1001
            files[gad_path] = _j(gad_doc)
    return files


def test_bool_field_kind_is_strictly_disjoint_from_int() -> None:
    rows: list[dict[str, object]] = [
        {"flag": True, "zero_one": 1, "num": 42},
        {"flag": False, "zero_one": 0, "num": 43},
    ]
    prof = schema_helpers.SourceProfile(rows)
    assert prof.keys_of_kind("bool") == ("flag",)
    assert sorted(prof.keys_of_kind("int")) == ["num", "zero_one"]

    assert schema_helpers.field_matches_kind(rows, "flag", "bool") is True
    assert schema_helpers.field_matches_kind(rows, "zero_one", "bool") is False
    assert schema_helpers.field_matches_kind(rows, "flag", "int") is False
    assert schema_helpers.field_matches_kind(rows, "zero_one", "int") is True

    _, ok_errors = schema_validator.validate_source_fields(
        "test.json",
        rows,
        {"flag": "flag", "zero_one": "zero_one"},
        required_fields=("flag", "zero_one"),
        field_kinds={("test.json", "flag"): "bool", ("test.json", "zero_one"): "int"},
    )
    assert ok_errors == []
    _, bad_bool_as_int = schema_validator.validate_source_fields(
        "test.json",
        rows,
        {"flag": "flag"},
        required_fields=("flag",),
        field_kinds={("test.json", "flag"): "int"},
    )
    _, bad_int_as_bool = schema_validator.validate_source_fields(
        "test.json",
        rows,
        {"zero_one": "zero_one"},
        required_fields=("zero_one",),
        field_kinds={("test.json", "zero_one"): "bool"},
    )
    assert len(bad_bool_as_int) == 1
    assert len(bad_int_as_bool) == 1


def test_npc_is_daily_tier1_disambiguation_on_beta_shifted_fixture() -> None:
    files = _build_phase2_snapshot_files(beta_is_daily_shift=True, obfuscate_scenery=True)
    snap = _make_snapshot(files, version="7.3.50")
    mapping, report = schema_resolver.resolve_snapshot_schema(
        snap, include_dialogue=True, config=_LOW_CFG
    )
    npc_fields = mapping.sources[schema_models.NPC_TABLE].fields
    assert npc_fields["isDaily"] == "HJACCMNLGNF"
    assert npc_fields["invisiable"] == "invisiable"
    assert npc_fields["jsonName"] == "jsonName"
    is_daily_diag = next(
        d
        for d in report.diagnostics
        if d.source == schema_models.NPC_TABLE and d.canonical_field == "isDaily"
    )
    assert is_daily_diag.tier == "tier1" and is_daily_diag.raw_key == "HJACCMNLGNF"

    val_ok = schema_validator.validate_snapshot_schema(snap, mapping, config=_LOW_CFG)
    assert val_ok.ok is True

    corrupted_sources = dict(mapping.sources)
    corrupted_sources[schema_models.NPC_TABLE] = schema_models.SourceFieldMapping(
        fields={**npc_fields, "isDaily": "isDaily"}
    )
    corrupted_mapping = schema_models.FieldMapping(
        version=mapping.version, sources=corrupted_sources
    )
    with pytest.raises(schema_models.SchemaValidationError, match="isDaily"):
        schema_validator.validate_snapshot_schema(snap, corrupted_mapping, config=_LOW_CFG)


def test_npc_is_activity_daily_npc_optional_resolution_and_validation() -> None:
    absent_snap = _make_snapshot(_build_phase2_snapshot_files(), version="7.3")
    absent_map, _ = schema_resolver.resolve_snapshot_schema(
        absent_snap, include_dialogue=True, config=_LOW_CFG
    )
    assert "isActivityDailyNpc" not in absent_map.sources[schema_models.NPC_TABLE].fields
    assert schema_validator.validate_snapshot_schema(absent_snap, absent_map, config=_LOW_CFG).ok

    present_snap = _make_snapshot(
        _build_phase2_snapshot_files(include_activity_daily_npc=True), version="7.3"
    )
    present_map, _ = schema_resolver.resolve_snapshot_schema(
        present_snap, include_dialogue=True, config=_LOW_CFG
    )
    npc_fields = present_map.sources[schema_models.NPC_TABLE].fields
    assert npc_fields["isActivityDailyNpc"] == "isActivityDailyNpc"
    assert schema_validator.validate_snapshot_schema(present_snap, present_map, config=_LOW_CFG).ok

    corrupted_sources = dict(present_map.sources)
    corrupted_sources[schema_models.NPC_TABLE] = schema_models.SourceFieldMapping(
        fields={**npc_fields, "isActivityDailyNpc": "hasMove"}
    )
    corrupted_map = schema_models.FieldMapping(
        version=present_map.version, sources=corrupted_sources
    )
    with pytest.raises(schema_models.SchemaValidationError, match="isActivityDailyNpc"):
        schema_validator.validate_snapshot_schema(present_snap, corrupted_map, config=_LOW_CFG)


def test_phase2_optional_sources_obfuscated_scenery_blossom_and_72_empty_skips() -> None:
    full_files = _build_phase2_snapshot_files(obfuscate_scenery=True)
    full_snap = _make_snapshot(full_files, version="7.3")
    full_map, _ = schema_resolver.resolve_snapshot_schema(
        full_snap, include_dialogue=True, config=_LOW_CFG
    )
    assert (
        schema_validator.validate_snapshot_schema(full_snap, full_map, config=_LOW_CFG).ok is True
    )

    qps_fields = full_map.sources[schema_models.QUEST_PRIMARY_SCENERY_TABLE].fields
    assert qps_fields == {
        "sceneryId": "DEKGLAEEENI",
        "activityCondId": "BLPFIAOHDPK",
        "questIdList": "NHMIMCFHEPP",
    }
    assert (
        full_map.sources[schema_models.BINOUTPUT_FURNITURE_GROUP].fields["furnitureId"]
        == "HOOFBFJKDMA"
    )
    assert (
        full_map.sources[schema_models.BINOUTPUT_SCENERY_GROUP].fields["sceneryId"] == "PHBCHAPNGHJ"
    )
    assert schema_models.BINOUTPUT_BLOSSOM_GROUP in full_map.sources
    assert schema_models.BINOUTPUT_NPC_GROUP in full_map.sources
    assert full_map.sources[schema_models.BINOUTPUT_GADGET_GROUP].fields["groupId"] == "groupId"
    assert full_map.sources[schema_models.BINOUTPUT_ACTIVITY_GROUP].fields["talks.npcId"] == "npcId"

    rel72_files = _build_phase2_snapshot_files(empty_furniture_stubs=True, omit_scenery_group=True)
    rel72_snap = _make_snapshot(rel72_files, version="7.2")
    rel72_map, _ = schema_resolver.resolve_snapshot_schema(
        rel72_snap, include_dialogue=True, config=_LOW_CFG
    )
    assert schema_models.BINOUTPUT_FURNITURE_GROUP not in rel72_map.sources
    assert schema_models.BINOUTPUT_SCENERY_GROUP not in rel72_map.sources
    assert (
        schema_validator.validate_snapshot_schema(rel72_snap, rel72_map, config=_LOW_CFG).ok is True
    )


def test_interaction_and_quest_perform_cfg_schema_resolution_canonical_and_obfuscated() -> None:
    quest_path = f"BinOutput/Quest/{fx.MQ_AQ_START}.json"
    sb_path = f"BinOutput/Talk/StoryboardGroup/{fx.STORYBOARD_EXISTING_ID}.json"
    files = _build_phase2_snapshot_files()
    quest_doc = json.loads(files[quest_path])
    quest_doc["talks"][0]["performCfg"] = "QuestDialogue/AQ/Test_1001/Q100101"
    files[quest_path] = json.dumps(quest_doc)
    sb_doc = json.loads(files[sb_path])
    sb_doc["talks"][0]["performCfg"] = "QuestDialogue/Anecdote/Test_1/Q1"
    files[sb_path] = json.dumps(sb_doc)
    files["BinOutput/InterAction/QuestDialogue/AQ/Test_1001/Q100101.json"] = json.dumps(
        {
            "group": [
                [{"type": "LOOK_AT", "actionId": 1}],
                [{"type": "BLACK_SCREEN", "dialogID": 50001, "actionId": 2}],
                [{"type": "DIALOG", "dialogID": 50001, "actionId": 3}],
                [{"type": "DIALOG", "dialogID": 50002, "actionId": 4}],
                [{"type": "DIALOG_SELECT", "dialogIDList": [50003, 50004], "actionId": 5}],
            ]
        }
    )
    snap = _make_snapshot(files, version="7.3")
    mapping, _ = schema_resolver.resolve_snapshot_schema(
        snap, include_dialogue=True, config=_LOW_CFG
    )
    assert (
        mapping.sources[schema_models.BINOUTPUT_QUEST_GROUP].fields["talks.performCfg"]
        == "performCfg"
    )
    assert (
        mapping.sources[schema_models.BINOUTPUT_STORYBOARD_GROUP].fields["talks.performCfg"]
        == "performCfg"
    )
    assert mapping.sources[schema_models.BINOUTPUT_INTERACTION_GROUP].fields == {
        "group": "group",
        "group.type": "type",
        "group.dialogID": "dialogID",
        "group.dialogIDList": "dialogIDList",
    }
    assert schema_validator.validate_snapshot_schema(snap, mapping, config=_LOW_CFG).ok is True

    bad_sources = dict(mapping.sources)
    bad_ia_fields = dict(mapping.sources[schema_models.BINOUTPUT_INTERACTION_GROUP].fields)
    bad_ia_fields["group.dialogID"] = "actionId"
    bad_sources[schema_models.BINOUTPUT_INTERACTION_GROUP] = schema_models.SourceFieldMapping(
        fields=bad_ia_fields
    )
    bad_mapping = schema_models.FieldMapping(version="7.3", sources=bad_sources)
    with pytest.raises(schema_models.SchemaError, match=r"group\.dialogID"):
        schema_validator.validate_snapshot_schema(snap, bad_mapping, config=_LOW_CFG)

    obf_files = _build_phase2_snapshot_files()
    obf_quest_doc = json.loads(obf_files[quest_path])
    obf_quest_doc["talks"][0]["OBFPERFCFG"] = "QuestDialogue/AQ/Test_1001/Q100101"
    obf_files[quest_path] = json.dumps(obf_quest_doc)
    obf_files["BinOutput/InterAction/QuestDialogue/AQ/Test_1001/Q100101.json"] = json.dumps(
        {
            "ADCKLPGDOLL": [
                [{"_type": "LOOK_AT"}],
                [{"_type": "BLACK_SCREEN", "_dialogID": 50001, "_actionId": 2}],
                [{"_type": "DIALOG", "NIGBIEFELOF": 50001, "_actionId": 3}],
                [{"_type": "DIALOG", "NIGBIEFELOF": 50002, "_actionId": 4}],
                [
                    {
                        "_type": "DIALOG_SELECT",
                        "CMMMHHMOKMC": [50003, 50004],
                        "MLMECEBNGEE": [999999991, 999999992],
                        "_actionId": 5,
                    }
                ],
            ]
        }
    )
    obf_snap = _make_snapshot(obf_files, version="7.3.51")
    obf_map, _ = schema_resolver.resolve_snapshot_schema(
        obf_snap, include_dialogue=True, config=_LOW_CFG
    )
    assert (
        obf_map.sources[schema_models.BINOUTPUT_QUEST_GROUP].fields["talks.performCfg"]
        == "OBFPERFCFG"
    )
    assert obf_map.sources[schema_models.BINOUTPUT_INTERACTION_GROUP].fields == {
        "group": "ADCKLPGDOLL",
        "group.type": "_type",
        "group.dialogID": "NIGBIEFELOF",
        "group.dialogIDOther": "_dialogID",
        "group.dialogIDList": "CMMMHHMOKMC",
    }
    assert schema_validator.validate_snapshot_schema(obf_snap, obf_map, config=_LOW_CFG).ok is True
