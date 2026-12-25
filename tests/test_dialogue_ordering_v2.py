from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import msgspec

from homodgcat.bundle import models as bm
from homodgcat.bundle.models import VOICE_NS_DIALOG
from homodgcat.core.version import encode_version, parse_version
from homodgcat.dialogue import assembler as asm
from homodgcat.dialogue import dedup_link as dl
from homodgcat.dialogue import extractors as ex
from homodgcat.dialogue import models as dm
from homodgcat.dialogue import ordering as do
from homodgcat.pipeline.builder import build_bundle_from_pipeline_result
from homodgcat.query import BundleSearcher
from homodgcat.query import models as qm
from homodgcat.schemas import models as sm
from homodgcat.schemas import resolver as sr
from homodgcat.schemas import validator as sv
from homodgcat.sources.base import DIALOGUE_TREE_PATHS
from homodgcat.sources.dir_reader import DirectorySnapshotReader
from homodgcat.sources.timeline import Snapshot

from . import _fixtures as fx

_LOW_CFG = sm.ResolverConfig(
    min_readable_rows=1, min_doc_join_matches=1, min_textmap_matches=1, min_talk_title_hits=1
)


def _node(
    nid: int,
    content_hash: int | None = None,
    next_dialogs: tuple[int, ...] = (),
    *,
    role_type: str = "TALK_ROLE_NPC",
    role_id: str | None = "101",
    show_type: str | None = None,
) -> dm.RawDialogNode:
    return dm.RawDialogNode(
        id=nid,
        content_hash=nid if content_hash is None else content_hash,
        next_dialogs=next_dialogs,
        talk_role_type=role_type,
        talk_role_id=role_id,
        talk_show_type=show_type,
    )


def _talk(
    talk_id: int,
    rel_path: str,
    nodes: list[dm.RawDialogNode],
    *,
    talk_type: str | None = None,
) -> dm.RawTalk:
    return dm.RawTalk(
        talk_id=talk_id,
        source_path=f"BinOutput/Talk/{rel_path}",
        dialog_list=tuple(nodes),
        talk_type=talk_type,
    )


def _sub(
    sub_id: int,
    order: int,
    *,
    desc_hash: int | None = None,
    show_type: str | None = None,
    finish_talks: tuple[int, ...] = (),
    finish_sub_states: tuple[tuple[int, int], ...] = (),
    finish_plots: tuple[int, ...] = (),
) -> dm.RawSubquest:
    fcs: list[dm.RawFinishCond] = [
        dm.RawFinishCond(type=do.QUEST_CONTENT_COMPLETE_TALK, param=(tid,)) for tid in finish_talks
    ]
    fcs.extend(
        dm.RawFinishCond(type=do.QUEST_CONTENT_QUEST_STATE_EQUAL, param=(sid, st))
        for sid, st in finish_sub_states
    )
    fcs.extend(
        dm.RawFinishCond(type="QUEST_CONTENT_FINISH_PLOT", param=(cs_id,)) for cs_id in finish_plots
    )
    return dm.RawSubquest(
        sub_id=sub_id,
        order=order,
        desc_hash=desc_hash,
        show_type=show_type,
        finish_conds=tuple(fcs),
    )


def _bc(sub_id: int, state: str = "2") -> dm.RawBeginCond:
    return dm.RawBeginCond(type=do.QUEST_COND_STATE_EQUAL, param=(str(sub_id), state))


def _voice_entry(
    node_id: int, source_file: str, *, ns: int = VOICE_NS_DIALOG
) -> dm.DialogueVoiceEntry:
    return dm.DialogueVoiceEntry(
        source_ns=ns,
        dialog_node_id=node_id,
        refs=(dm.DialogueVoiceRefRecord(source_file=source_file, gender=0),),
    )


def _make_snapshot(files: Mapping[str, object], version: str = "7.3") -> Snapshot:
    ver = parse_version(version)
    rdr = fx.MemoryReader(files)
    return Snapshot(ver, 0, rdr, rdr, False, ver)


def test_schema_resolution_and_validation_for_new_ordering_sources_and_fields() -> None:
    files = dict(fx.build_snapshot_files(version="7.3", include_dialogue=True))
    mq_rows = json.loads(str(files[sm.MAIN_QUEST_TABLE]))
    mq_rows[0]["showType"] = "QUEST_HIDDEN"
    files[sm.MAIN_QUEST_TABLE] = json.dumps(mq_rows, ensure_ascii=False)

    qc_rows = json.loads(str(files[sm.QUEST_CODEX_TABLE]))
    qc_rows[0]["isDisuse"] = False
    qc_rows[-1]["isDisuse"] = True
    files[sm.QUEST_CODEX_TABLE] = json.dumps(qc_rows, ensure_ascii=False)

    files[sm.MAIN_QUEST_FMT_RELATE_TABLE] = json.dumps(
        [{"mainQuestID": fx.MQ_AQ_END, "preMainQuestIds": [fx.MQ_AQ_START]}]
    )
    tk_path = "ExcelBinOutput/TalkExcelConfigData_Main.json"
    tk_rows = json.loads(str(files[tk_path]))
    tk_rows[0]["nextTalks"] = [40004]
    tk_rows[0]["performCfg"] = "QuestDialogue/AQ/Test/Q40001"
    files[tk_path] = json.dumps(tk_rows, ensure_ascii=False)
    files["BinOutput/Cutscene/4000101.json"] = json.dumps({"id": 4000101})

    files["BinOutput/Talk/FreeGroup/4000199.json"] = json.dumps(
        {
            "talkId": 4000199,
            "type": "FREE",
            "dialogList": [{"id": 400019901, "talkContentTextMapHash": fx.TM_DL_AQ_1}],
        }
    )
    files["BinOutput/Talk/FreeGroup/4000198.json"] = json.dumps(
        {
            "talkId": 4000198,
            "type": "FREE",
            "dialogList": [{"id": 400019801, "talkContentTextMapHash": fx.TM_DL_AQ_2}],
        }
    )
    files["BinOutput/Story/11040001.json"] = json.dumps(
        {
            "OBF_MQ": {"mainQuestId": fx.MQ_AQ_START},
            "OBF_GC": {
                "OBF_GRAPHS": [
                    {
                        "OBF_ITEMS": [
                            {
                                "id": 1,
                                "OBF_PAYLOAD": {
                                    "priority": 1,
                                    "OBF_NTID": 4000199,
                                    "OBF_NTYPE": "STORY_NARRATOR_TYPE_QUEST",
                                },
                            },
                            {
                                "id": 2,
                                "OBF_ITEMS": [
                                    {
                                        "id": 3,
                                        "OBF_PAYLOAD": {
                                            "priority": 2,
                                            "OBF_NTID": 4000198,
                                            "OBF_NTYPE": "STORY_NARRATOR_TYPE_NPC",
                                        },
                                    }
                                ],
                            },
                        ]
                    }
                ]
            },
        }
    )
    files["BinOutput/InterAction/QuestDialogue/AQ/Test/Q40001.json"] = json.dumps(
        {
            "groupId": [{"grpId": 100, "nextGrpId": 101}, {"grpId": 101}],
            "group": [
                [{"type": "DIALOG", "dialogID": 50001, "_actionId": 101}],
                [
                    {
                        "type": "BLACK_SCREEN",
                        "dialogID": 50001,
                        "audioDialogID": 50002,
                        "_actionId": 102,
                    },
                    {"type": "BLACK_SCREEN", "dialogID": 50003, "_actionId": 103},
                    {"type": "SIMPLE_BLACK_SCREEN", "dialogID": 50004, "_actionId": 104},
                ],
                [
                    {
                        "type": "DIALOG_SELECT",
                        "dialogIDList": [50003, 50004],
                        "grpIDList": [101],
                        "_actionId": 105,
                    },
                    {"type": "CUTSCENE", "cutsceneIndex": 4000101, "_actionId": 106},
                ],
            ],
        }
    )

    rel_snap = _make_snapshot(files, version="7.3")
    fm, report = sr.resolve_snapshot_schema(rel_snap, config=_LOW_CFG)
    assert report.diagnostics

    assert fm.sources[sm.MAIN_QUEST_TABLE].fields["showType"] == "showType"
    assert fm.sources[sm.QUEST_CODEX_TABLE].fields["isDisuse"] == "isDisuse"
    assert fm.sources[sm.MAIN_QUEST_FMT_RELATE_TABLE].fields["mainQuestID"] == "mainQuestID"
    assert fm.sources[sm.MAIN_QUEST_FMT_RELATE_TABLE].fields["preMainQuestIds"] == "preMainQuestIds"
    assert fm.sources[sm.TALK_EXCEL_TABLE].fields["nextTalks"] == "nextTalks"
    assert fm.sources[sm.TALK_EXCEL_TABLE].fields["performCfg"] == "performCfg"

    ia_fields = fm.sources[sm.BINOUTPUT_INTERACTION_GROUP].fields
    assert ia_fields["groupId"] == "groupId"
    assert ia_fields["groupId.grpId"] == "grpId"
    assert ia_fields["group.grpIDList"] == "grpIDList"
    assert ia_fields["group.audioDialogID"] == "audioDialogID"
    assert ia_fields["group.cutsceneIndex"] == "cutsceneIndex"

    story_fields = fm.sources[sm.BINOUTPUT_STORY_GROUP].fields
    assert story_fields["mainQuestContainer"] == "OBF_MQ"
    assert story_fields["mainQuestContainer.mainQuestId"] == "mainQuestId"
    assert story_fields["graphContainer"] == "OBF_GC"
    assert story_fields["graphContainer.graphs"] == "OBF_GRAPHS"
    assert story_fields["graphContainer.graphs.items"] == "OBF_ITEMS"
    assert story_fields["graphContainer.graphs.items.payload"] == "OBF_PAYLOAD"
    assert story_fields["graphContainer.graphs.items.payload.narratorTalkId"] == "OBF_NTID"
    assert story_fields["graphContainer.graphs.items.payload.narratorType"] == "OBF_NTYPE"

    sv.validate_snapshot_schema(rel_snap, fm, config=_LOW_CFG)

    beta_files = dict(files)
    beta_tk_rows = json.loads(str(beta_files[tk_path]))
    beta_tk_rows.append(
        {"id": 1, "questId": fx.MQ_AQ_START, "initDialog": 50001, "loadType": "TALK_NORMAL_QUEST"}
    )
    beta_files[tk_path] = json.dumps(beta_tk_rows, ensure_ascii=False)
    beta_files["BinOutput/InterAction/QuestDialogue/AQ/Test/Q40001.json"] = json.dumps(
        {
            "groupId": [{"grpId": 100, "nextGrpId": 101}, {"grpId": 101}],
            "group": [
                [{"type": "DIALOG", "dialogID": 50001, "_actionId": 101}],
                [
                    {
                        "type": "BLACK_SCREEN",
                        "dialogID": 50001,
                        "_audioDialogID": 4000101,
                        "_actionId": 102,
                    },
                    {"type": "BLACK_SCREEN", "dialogID": 50003, "_actionId": 103},
                    {"type": "SIMPLE_BLACK_SCREEN", "dialogID": 50004, "_actionId": 104},
                ],
                [
                    {
                        "type": "DIALOG_SELECT",
                        "dialogIDList": [50003, 50004],
                        "grpIDList": [101],
                        "_actionId": 105,
                    },
                    {"type": "CUTSCENE", "cutsceneIndex": 4000101, "_actionId": 106},
                ],
            ],
        }
    )
    beta_files["BinOutput/Story/11040001.json"] = json.dumps(
        {
            "OBF_MQ": {"mainQuestId": fx.MQ_AQ_START},
            "OBF_GC": {
                "OBF_GRAPHS": [
                    {
                        "OBF_ITEMS": [
                            {
                                "id": 1,
                                "OBF_PAYLOAD": {
                                    "priority": 1,
                                    "OBF_NTID": 4000199,
                                },
                            },
                            {
                                "id": 2,
                                "OBF_PAYLOAD": {
                                    "priority": 2,
                                    "OBF_NTID": 4000198,
                                    "OBF_NTYPE": "STORY_NARRATOR_TYPE_NPC",
                                },
                            },
                        ]
                    }
                ]
            },
        }
    )
    beta_snap = _make_snapshot(beta_files, version="7.3.51")
    beta_fm, beta_report = sr.resolve_snapshot_schema(beta_snap, config=_LOW_CFG)
    assert beta_report.diagnostics
    beta_ia = beta_fm.sources[sm.BINOUTPUT_INTERACTION_GROUP].fields
    assert beta_ia["group.audioDialogID"] == "_audioDialogID"
    beta_story = beta_fm.sources[sm.BINOUTPUT_STORY_GROUP].fields
    assert beta_story["graphContainer.graphs.items.payload.narratorTalkId"] == "OBF_NTID"
    assert beta_story["graphContainer.graphs.items.payload.narratorType"] == "OBF_NTYPE"
    sv.validate_snapshot_schema(beta_snap, beta_fm, config=_LOW_CFG)

    bad_ia_fields = dict(beta_ia)
    bad_ia_fields["group.audioDialogID"] = "_actionId"
    bad_sources = dict(beta_fm.sources)
    bad_sources[sm.BINOUTPUT_INTERACTION_GROUP] = msgspec.structs.replace(
        beta_fm.sources[sm.BINOUTPUT_INTERACTION_GROUP],
        fields=bad_ia_fields,
    )
    bad_fm = sm.FieldMapping(version=beta_fm.version, sources=bad_sources)
    fx.assert_raises(
        sm.SchemaValidationError,
        sv.validate_snapshot_schema,
        beta_snap,
        bad_fm,
        config=_LOW_CFG,
        match="unexpectedly present on DIALOG actions",
    )


def test_extractors_story_nested_codex_disuse_fmt_relate_and_interaction_v23(
    tmp_path: Path,
) -> None:
    for rel_dir in (
        "ExcelBinOutput",
        "BinOutput/Quest",
        "BinOutput/CodexQuest",
        "BinOutput/Story",
        "BinOutput/Talk/Quest",
        "BinOutput/Talk/FreeGroup",
        "BinOutput/InterAction/QuestDialogue/AQ/Test_50",
    ):
        (tmp_path / rel_dir).mkdir(parents=True)

    (tmp_path / "ExcelBinOutput/MainQuestExcelConfigData.json").write_text(
        json.dumps(
            [
                {"id": 50, "type": "AQ", "titleTextMapHash": 100, "descTextMapHash": 0},
                {
                    "id": 51,
                    "type": "AQ",
                    "titleTextMapHash": 101,
                    "descTextMapHash": 0,
                    "showType": "QUEST_HIDDEN",
                },
            ]
        ),
        encoding="utf-8",
    )
    (tmp_path / "ExcelBinOutput/QuestCodexExcelConfigData.json").write_text(
        json.dumps(
            [
                {"Id": 1, "parentQuestId": 50, "chapterId": 10, "sortOrder": 1},
                {
                    "Id": 2,
                    "parentQuestId": 51,
                    "chapterId": 10,
                    "sortOrder": 2,
                    "isDisuse": True,
                },
            ]
        ),
        encoding="utf-8",
    )
    (tmp_path / "ExcelBinOutput/MainQuestFmtQuestRelateExcelConfigData.json").write_text(
        json.dumps([{"mainQuestID": 51, "preMainQuestIds": [50, 50]}]),
        encoding="utf-8",
    )
    (tmp_path / "ExcelBinOutput/TalkExcelConfigData.json").write_text(
        json.dumps(
            [
                {
                    "id": 5001,
                    "questId": 50,
                    "loadType": "TALK_NORMAL_QUEST",
                    "initDialog": 500101,
                    "nextTalks": [5002],
                    "performCfg": "QuestDialogue/AQ/Test_50/Q5001",
                }
            ]
        ),
        encoding="utf-8",
    )
    (tmp_path / "BinOutput/Quest/50.json").write_text(
        json.dumps(
            {
                "id": 50,
                "subQuests": [
                    {"subId": 5001, "order": 1},
                    {"subId": 5002, "order": 2},
                    {"subId": 5003, "order": 3},
                ],
                "talks": [{"id": 5001, "initDialog": 500101}],
                "dialogList": [],
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "BinOutput/CodexQuest/50.json").write_text(
        json.dumps(
            {
                "mainQuestId": 50,
                "subQuests": [
                    {
                        "subQuestTitle": {"textId": 1},
                        "items": [
                            {"itemId": 1, "itemType": "Video", "cutsceneIndex": 500101},
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "BinOutput/Talk/Quest/5001.json").write_text(
        json.dumps(
            {
                "talkId": 5001,
                "dialogList": [{"id": 500101, "talkContentTextMapHash": 1001}],
            }
        ),
        encoding="utf-8",
    )
    for fg_id in (509901, 509902, 509903, 509904):
        (tmp_path / f"BinOutput/Talk/FreeGroup/{fg_id}.json").write_text(
            json.dumps(
                {
                    "talkId": fg_id,
                    "type": "FREE",
                    "dialogList": [{"id": fg_id * 10 + 1, "talkContentTextMapHash": fg_id}],
                }
            ),
            encoding="utf-8",
        )
    (tmp_path / "BinOutput/Story/999999.json").write_text(
        json.dumps(
            {
                "mainQuestContainer": {"mainQuestId": 50},
                "graphContainer": {
                    "graphs": [
                        {
                            "items": [
                                {
                                    "id": 1,
                                    "source": 10,
                                    "target": 2,
                                    "condition": {"questId": 5001, "state": 2},
                                },
                                {
                                    "id": 2,
                                    "payload": {
                                        "priority": 1,
                                        "narratorTalkId": 509901,
                                        "narratorType": "STORY_NARRATOR_TYPE_QUEST",
                                    },
                                },
                                {"id": 3, "source": 2, "target": 4},
                                {
                                    "id": 4,
                                    "payload": {
                                        "narratorTalkId": 509905,
                                    },
                                },
                                {
                                    "id": 5,
                                    "source": 20,
                                    "target": 6,
                                    "condition": {
                                        "actionType": "ACT_NOT_EQUAL",
                                        "questId": 5002,
                                        "state": 2,
                                    },
                                },
                                {
                                    "id": 6,
                                    "payload": {
                                        "priority": 1,
                                        "narratorTalkId": 509903,
                                        "narratorType": "STORY_NARRATOR_TYPE_NPC",
                                    },
                                },
                                {
                                    "id": 68,
                                    "items": [
                                        {
                                            "id": 70,
                                            "payload": {
                                                "priority": 1,
                                                "narratorTalkId": 509904,
                                                "narratorType": "STORY_NARRATOR_TYPE_QUEST",
                                            },
                                        }
                                    ],
                                },
                                {
                                    "id": 93,
                                    "kind": "ACT_BOUNDARY_EFFECTOR_CANCEL",
                                    "targetGraph": 68,
                                    "cond": {"sub": 5003},
                                },
                            ]
                        }
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "BinOutput/InterAction/QuestDialogue/AQ/Test_50/Q5001.json").write_text(
        json.dumps(
            {
                "groupId": [{"grpId": 10}, {"grpId": 20}],
                "group": [
                    [
                        {
                            "type": "DIALOG",
                            "dialogID": 500100,
                            "audioDialogID": 999999,
                        }
                    ],
                    [
                        {
                            "type": "BLACK_SCREEN",
                            "dialogID": 500101,
                            "audioDialogID": 500102,
                        }
                    ],
                    [
                        {
                            "type": "DIALOG_SELECT",
                            "dialogIDList": [500103, 500104],
                            "grpIDList": [10, 20],
                        },
                        {"type": "CUTSCENE", "cutsceneIndex": 500199},
                    ],
                ],
            }
        ),
        encoding="utf-8",
    )

    fm = fx.canonical_field_mapping(
        "7.3",
        include_dialogue=True,
        overrides={
            sm.MAIN_QUEST_TABLE: {"showType": "showType"},
            sm.QUEST_CODEX_TABLE: {"isDisuse": "isDisuse"},
            sm.MAIN_QUEST_FMT_RELATE_TABLE: {
                "mainQuestID": "mainQuestID",
                "preMainQuestIds": "preMainQuestIds",
            },
            sm.TALK_EXCEL_TABLE: {"nextTalks": "nextTalks", "performCfg": "performCfg"},
            sm.BINOUTPUT_CODEX_QUEST_GROUP: {
                "subQuests.items.cutsceneIndex": "cutsceneIndex",
            },
            sm.BINOUTPUT_INTERACTION_GROUP: {
                "groupId": "groupId",
                "groupId.grpId": "grpId",
                "group.dialogIDList": "dialogIDList",
                "group.grpIDList": "grpIDList",
                "group.audioDialogID": "audioDialogID",
                "group.cutsceneIndex": "cutsceneIndex",
            },
            sm.BINOUTPUT_STORY_GROUP: {
                "mainQuestContainer": "mainQuestContainer",
                "mainQuestContainer.mainQuestId": "mainQuestId",
                "graphContainer": "graphContainer",
                "graphContainer.graphs": "graphs",
                "graphContainer.graphs.items": "items",
                "graphContainer.graphs.items.payload": "payload",
                "graphContainer.graphs.items.payload.narratorTalkId": "narratorTalkId",
                "graphContainer.graphs.items.payload.narratorType": "narratorType",
            },
        },
    )
    primary = DirectorySnapshotReader(tmp_path)
    dialogue = DirectorySnapshotReader(tmp_path, tree_paths=DIALOGUE_TREE_PATHS)
    raw = ex.extract_raw_dialogue_snapshot(
        primary, dialogue, fm, version_label="7.3", include_speaker_tables=False
    )

    assert [entry.quest_id for entry in raw.quest_codex] == [50]
    assert raw.quests[51].show_type == "QUEST_HIDDEN"
    assert raw.quest_pre_quests == {51: (50,)}
    assert raw.talk_excel_links[0].next_talks == (5002,)
    assert raw.talk_excel_links[0].perform_cfg == "QuestDialogue/AQ/Test_50/Q5001"
    assert raw.codex_quests[50].subquests[0].items[0].cutscene_index == 500101

    story = raw.story_quest_data[50]
    assert 509901 in story.fg_sub_orders
    assert story.fg_sub_orders[509901][0][0] == 5001
    assert 509905 in story.fg_sub_orders
    assert story.fg_sub_orders[509905][0][0] == 5001
    assert 509903 not in story.fg_sub_orders
    assert story.fg_sub_orders[509904] == ((5003, 0),)
    assert (509901, 509905) in story.fg_pair_edges

    ia = raw.interaction_infos["QuestDialogue/AQ/Test_50/Q5001"]
    assert ia.groups == (
        ((500100, False),),
        ((500101, False), (500102, False)),
        ((500103, True), (500104, True)),
    )
    assert ia.has_branch is True
    assert ia.qbin_dialog_ids == frozenset({500100, 500101, 500102, 500103, 500104})
    assert ia.cutscene_ids == (500199,)


def test_scc_kahn_order_effective_sub_orders_and_vo_helpers() -> None:
    ordered = do.scc_kahn_order(
        ["a", "b", "c"],
        {"a": {"b"}, "b": {"a"}, "c": set()},
        {"a": 1, "b": 2, "c": 5},
    )
    assert ordered == ["a", "b", "c"]

    subs = [
        _sub(1001, 1, desc_hash=1),
        _sub(1002, 2, desc_hash=2, show_type=do.QUEST_SHOW_HIDDEN),
        _sub(1003, 3, desc_hash=3, finish_sub_states=((1005, 3),)),
        _sub(1004, 10, desc_hash=4),
        _sub(1005, 20, show_type=do.QUEST_SHOW_HIDDEN),
    ]
    eff = do.compute_effective_subquest_orders(subs, codex_sub_seq=(1001, 1002, 1003))
    assert eff[1001] < eff[1002] < eff[1005] < eff[1003] < eff[1004]

    assert do.parse_vo_source_file("VO_LQ/VO_lisa/vo_LSLQ001_7_lisa_02c") == (
        "LSLQ001",
        7,
        "lisa",
        2,
    )
    assert do.parse_vo_source_file("VO_WQ/VO_kirara/vo_KWQ001_1_kirara_03a_1") == (
        "KWQ001",
        1,
        "kirara",
        3,
    )
    assert do.parse_vo_source_file("VO_freetalk/VO_NPC/vo_dialog_NTAQ302_atea_01") is None
    assert do.is_coop_vo("BBLCOP001", 1900101) is True
    assert do.is_coop_vo("NTAQ302", 16) is False

    sentinel_sigs = [
        do.VoiceSignature(code="NKEQ101", dom_scene=1, speaker_min_lines={"a": 1}),
        do.VoiceSignature(code="NKEQ101", dom_scene=5, speaker_min_lines={"a": 1}),
        do.VoiceSignature(code="NKEQ101", dom_scene=99, speaker_min_lines={"a": 1}),
        do.VoiceSignature(code="WSNWQ001", dom_scene=85, speaker_min_lines={"a": 1}),
        do.VoiceSignature(code="WSNWQ001", dom_scene=92, speaker_min_lines={"a": 1}),
        do.VoiceSignature(code="WSNWQ001", dom_scene=98, speaker_min_lines={"a": 1}),
    ]
    sentinels = do.detect_sentinel_vo_scenes(sentinel_sigs)
    assert ("NKEQ101", 99) in sentinels
    assert ("WSNWQ001", 92) not in sentinels
    assert ("WSNWQ001", 98) not in sentinels


def test_six_tier_attribution_rules_a1_a2_story_coop_sentinel_and_tier6_guards() -> None:
    subs = [
        _sub(5001, 1, desc_hash=1, finish_talks=(101,)),
        _sub(5002, 2, desc_hash=2, finish_talks=(102, 103)),
        _sub(5003, 3, desc_hash=3, finish_talks=(103,)),
        _sub(5004, 10, show_type=do.QUEST_SHOW_HIDDEN, finish_talks=(104,)),
    ]
    convs = [
        do.QuestConversationInput(
            conv_key="t_main1",
            talk_id=101,
            node_ids=(10101,),
            voice_sig=do.VoiceSignature(code="TESTQ", dom_scene=1, speaker_min_lines={"p": 1}),
        ),
        do.QuestConversationInput(
            conv_key="t_opt_or",
            talk_id=105,
            quest_links=(
                dm.RawQuestTalkLink(
                    talk_id=105,
                    begin_cond_comb="LOGIC_A_AND_ETCOR",
                    begin_conds=(
                        dm.RawBeginCond(type="QUEST_COND_QUEST_GLOBAL_VAR_EQUAL", param=("1", "1")),
                        _bc(5001, "2"),
                        _bc(5002, "2"),
                    ),
                ),
            ),
            node_ids=(10501,),
        ),
        do.QuestConversationInput(
            conv_key="t_a2",
            talk_id=103,
            quest_links=(
                dm.RawQuestTalkLink(
                    talk_id=103, begin_cond_comb="LOGIC_AND", begin_conds=(_bc(5003, "2"),)
                ),
            ),
            node_ids=(10301,),
            voice_sig=do.VoiceSignature(code="TESTQ", dom_scene=3, speaker_min_lines={"p": 1}),
        ),
        do.QuestConversationInput(
            conv_key="t_a1",
            talk_id=104,
            quest_links=(
                dm.RawQuestTalkLink(
                    talk_id=104, begin_cond_comb="LOGIC_AND", begin_conds=(_bc(5002, "2"),)
                ),
            ),
            node_ids=(10401,),
            voice_sig=do.VoiceSignature(code="TESTQ", dom_scene=2, speaker_min_lines={"p": 1}),
        ),
        do.QuestConversationInput(
            conv_key="fg_story_b",
            is_narrator=True,
            talk_id=9902,
            weak_sub_id=5001,
            node_ids=(990201,),
        ),
        do.QuestConversationInput(
            conv_key="fg_story_a",
            is_narrator=True,
            talk_id=9901,
            weak_sub_id=5001,
            node_ids=(990101,),
        ),
        do.QuestConversationInput(
            conv_key="fg_vo_anchored",
            is_narrator=True,
            talk_id=9903,
            node_ids=(990301,),
            voice_sig=do.VoiceSignature(code="TESTQ", dom_scene=3, speaker_min_lines={"p": 2}),
        ),
        do.QuestConversationInput(
            conv_key="fg_unvoiced_interp",
            is_narrator=True,
            talk_id=9904,
            node_ids=(990350,),
        ),
        do.QuestConversationInput(
            conv_key="fg_sentinel_fallback",
            is_narrator=True,
            talk_id=5002,
            node_ids=(990050,),
            voice_sig=do.VoiceSignature(code="TESTQ", dom_scene=99, speaker_min_lines={"p": 1}),
        ),
        do.QuestConversationInput(
            conv_key="qd_ia",
            source_kind="quest_dialog",
            node_ids=(880001,),
        ),
        do.QuestConversationInput(
            conv_key="t_main2",
            talk_id=102,
            node_ids=(10201,),
            ia_qbin_dialog_ids=frozenset({880001}),
            voice_sig=do.VoiceSignature(code="TESTQ", dom_scene=2, speaker_min_lines={"p": 2}),
        ),
    ]
    story_data = dm.RawStoryQuestData(
        fg_sub_orders={9901: ((5002, 0),), 9902: ((5002, 1),)},
        fg_pair_edges=((9901, 9902),),
    )
    attributed = do.attribute_and_order_quest_conversations(
        subs,
        convs,
        story_data=story_data,
    )
    sub_by_ck = {item.conv_key: item.subquest_id for item in attributed}
    pos_by_ck = {item.conv_key: idx for idx, item in enumerate(attributed)}

    assert sub_by_ck["t_a2"] == 5003
    assert sub_by_ck["t_a1"] == 5002
    assert sub_by_ck["fg_story_a"] == 5002
    assert sub_by_ck["fg_story_b"] == 5002
    assert pos_by_ck["fg_story_a"] < pos_by_ck["fg_story_b"]
    assert sub_by_ck["fg_vo_anchored"] == 5003
    assert sub_by_ck["fg_unvoiced_interp"] == 5003
    assert sub_by_ck["qd_ia"] == 5002
    assert pos_by_ck["qd_ia"] < pos_by_ck["t_main2"]
    assert pos_by_ck["t_opt_or"] < pos_by_ck["t_main1"]

    coop_subs = [_sub(1900101, 1, desc_hash=1), _sub(1900102, 2, desc_hash=2)]
    coop_convs = [
        do.QuestConversationInput(
            conv_key="fg_coop_exact",
            is_narrator=True,
            talk_id=1900199,
            node_ids=(190019901,),
            voice_sig=do.VoiceSignature(
                code="BBLCOP001", dom_scene=1900102, speaker_min_lines={"b": 1}
            ),
        ),
        do.QuestConversationInput(
            conv_key="fg_coop_cross",
            is_narrator=True,
            talk_id=1900198,
            node_ids=(190019801,),
            voice_sig=do.VoiceSignature(
                code="BBLCOP001", dom_scene=1900501, speaker_min_lines={"b": 1}
            ),
        ),
    ]
    coop_attr = {
        item.conv_key: item.subquest_id
        for item in do.attribute_and_order_quest_conversations(coop_subs, coop_convs)
    }
    assert coop_attr["fg_coop_exact"] == 1900102
    assert coop_attr["fg_coop_cross"] is None

    single_anch_subs = [_sub(1502401, 1, desc_hash=1), _sub(1502402, 2, desc_hash=2)]
    single_anch_convs = [
        do.QuestConversationInput(
            conv_key="fg_anch_only",
            is_narrator=True,
            talk_id=1502401,
            codex_sub_id=1502401,
            codex_order=(0, 0),
            node_ids=(150249901,),
        ),
        do.QuestConversationInput(
            conv_key="fg_unvoiced_tid_sub",
            is_narrator=True,
            talk_id=1502402,
            node_ids=(150249903,),
        ),
    ]
    single_attr = {
        item.conv_key: item.subquest_id
        for item in do.attribute_and_order_quest_conversations(single_anch_subs, single_anch_convs)
    }
    assert single_attr["fg_unvoiced_tid_sub"] == 1502402


def test_order_dialog_nodes_interaction_v23_mode_a_and_mode_b() -> None:
    nodes = (
        _node(101, 101, next_dialogs=(102,)),
        _node(102, 102, next_dialogs=(103,)),
        _node(103, 103),
    )
    ia_linear = dm.RawInterActionInfo(
        groups=(((103, False),), ((101, False), (102, False))),
        has_branch=False,
    )
    mode_a = do.order_dialog_nodes(nodes, {101, 102, 103}, interaction_info=ia_linear)
    assert [line.node.id for line in mode_a] == [103, 101, 102]

    ia_branched = dm.RawInterActionInfo(
        groups=(((103, False),), ((101, False), (102, False))),
        has_branch=True,
    )
    mode_b_branch = do.order_dialog_nodes(nodes, {101, 102, 103}, interaction_info=ia_branched)
    assert [line.node.id for line in mode_b_branch] == [101, 102, 103]

    merged_nodes = (
        _node(701, 701, next_dialogs=(702,)),
        _node(702, 702, next_dialogs=(704,)),
        _node(704, 704),
        _node(747, 747, next_dialogs=(748,)),
        _node(748, 748),
    )
    ia_shadow = dm.RawInterActionInfo(
        groups=(((747, False),), ((704, False),)),
        has_branch=False,
    )
    mode_b_init = do.order_dialog_nodes(
        merged_nodes,
        {701, 702, 704, 747, 748},
        init_dialog_id=701,
        interaction_info=ia_shadow,
    )
    assert [line.node.id for line in mode_b_init] == [701, 702, 704, 747, 748]


def test_order_chapter_quests_pre_quests_hidden_tiebreak_and_cycles() -> None:
    ch = dm.RawChapter(id=1205, title_hash=1)
    ordered = do.order_chapter_quests(
        ch,
        [11009, 11013, 11016, 11017],
        pre_quests={11013: (11009,)},
        suggest_track={11013: (11009,)},
        hidden_quests={11016, 11017},
    )
    assert ordered == [11009, 11013, 11016, 11017]

    cyc_ordered = do.order_chapter_quests(
        ch,
        [200, 201, 205],
        pre_quests={200: (201,), 201: (200,)},
    )
    assert cyc_ordered == [200, 201, 205]


def test_end_to_end_quest_dialog_merge_codex_freegroup_cutscenes_nonquest_and_beta(
    tmp_path: Path,
) -> None:
    raw_rel = dm.RawDialogueSnapshot(
        version="7.3",
        npcs={101: dm.RawNpc(id=101, name_hash=10)},
        quests={
            71: dm.RawQuest(id=71, quest_type="AQ", title_hash=20),
        },
        activities={2045: dm.RawActivity(activity_id=2045, name_hash=21)},
        anecdotes={301: dm.RawAnecdote(id=301, title_hash=22, storyboard_ids=(901,))},
        quest_binoutputs={
            71: dm.RawQuestBinOutput(
                id=71,
                subquests=(
                    _sub(7101, 1, desc_hash=31, finish_talks=(710101,)),
                    _sub(7102, 2, desc_hash=32, finish_talks=(710201,), finish_plots=(710299,)),
                ),
                talks=(
                    dm.RawQuestTalkLink(
                        talk_id=710101,
                        init_dialog=7101001,
                        perform_cfg="QuestDialogue/AQ/Test_71/Q710101",
                    ),
                    dm.RawQuestTalkLink(
                        talk_id=710201,
                        init_dialog=7102011,
                        perform_cfg="QuestDialogue/AQ/Test_71/Q710201",
                    ),
                ),
                dialog_list=(
                    _node(7101001, 1001, next_dialogs=(7101002,)),
                    _node(7101002, 1002, next_dialogs=(7101003,)),
                ),
            )
        },
        codex_quests={
            71: dm.RawCodexQuest(
                quest_id=71,
                subquests=(
                    dm.RawCodexSubquest(
                        title_hash=31,
                        items=(
                            dm.RawCodexItem(item_id=1, cutscene_index=710199),
                            dm.RawCodexItem(
                                item_id=2,
                                dialogs=(dm.RawCodexDialog(sound_id=7101001),),
                            ),
                            dm.RawCodexItem(
                                item_id=3,
                                dialogs=(dm.RawCodexDialog(sound_id=719901),),
                            ),
                        ),
                    ),
                    dm.RawCodexSubquest(
                        title_hash=999999,
                        items=(
                            dm.RawCodexItem(
                                item_id=4,
                                dialogs=(dm.RawCodexDialog(sound_id=7102011),),
                            ),
                            dm.RawCodexItem(item_id=5, cutscene_index=710299),
                        ),
                    ),
                ),
            )
        },
        cutscene_subtitles={
            710199: dm.RawCutsceneSubtitle(cutscene_id=710199, subtitle_keys=("cs_open",)),
            710299: dm.RawCutsceneSubtitle(cutscene_id=710299, subtitle_keys=("cs_end",)),
        },
        ordinary_talks=(
            _talk(710101, "Quest/710101.json", [_node(7101003, 1003)]),
            _talk(
                7102,
                "FreeGroup/7102.json",
                [_node(719901, 1004)],
                talk_type="FREE",
            ),
            _talk(710201, "Quest/710201.json", [_node(7102011, 1005)]),
            _talk(8001, "Activity/8001.json", [_node(800101, 1006)]),
            _talk(8002, "Activity/8002.json", [_node(800201, 1007)]),
            _talk(9001, "Storyboard/9001.json", [_node(900101, 1008)]),
            _talk(9002, "Storyboard/9002.json", [_node(900201, 1009)]),
        ),
        activity_group_links=(
            dm.RawTalkLink(talk_id=8001, target_id=2045, init_dialog=800101),
            dm.RawTalkLink(talk_id=8002, target_id=2045, init_dialog=800201),
        ),
        storyboard_group_links=(
            dm.RawTalkLink(talk_id=9002, target_id=901, init_dialog=900201, next_talks=(9001,)),
            dm.RawTalkLink(talk_id=9001, target_id=901, init_dialog=900101),
        ),
        interaction_infos={
            "QuestDialogue/AQ/Test_71/Q710101": dm.RawInterActionInfo(
                groups=(((7101003, False),),),
                cutscene_ids=(710199,),
            ),
            "QuestDialogue/AQ/Test_71/Q710201": dm.RawInterActionInfo(
                groups=(((7102011, False),),),
                cutscene_ids=(710299,),
            ),
        },
    )
    tm_chs = {
        "10": "角色",
        "20": "主线测试",
        "21": "活动测试",
        "22": "逸闻测试",
        "31": "第一步",
        "32": "第二步",
        **{str(k): f"台词{k}" for k in range(1001, 1010)},
    }
    tm_en = {
        "10": "Speaker",
        "20": "Main Test",
        "21": "Activity Test",
        "22": "Anecdote Test",
        "31": "Step 1",
        "32": "Step 2",
        **{str(k): f"Line {k}" for k in range(1001, 1010)},
    }
    doc_ids = {str(k): k for k in range(1001, 1010)}
    sub_doc_ids = {"cs_open": 5001, "cs_end": 5002}
    voice_entries = (
        _voice_entry(800101, "VO_EQ/VO_paimon/vo_ACTEQ01_5_paimon_01"),
        _voice_entry(800201, "VO_EQ/VO_paimon/vo_ACTEQ01_2_paimon_01"),
    )

    built = asm.build_dialogue_snapshot(
        raw_rel,
        doc_id_by_key_chs=doc_ids,
        doc_id_by_key_en=doc_ids,
        subtitle_doc_id_by_key_chs=sub_doc_ids,
        subtitle_doc_id_by_key_en=sub_doc_ids,
        raw_textmap_chs=tm_chs,
        raw_textmap_en=tm_en,
        voice_entries=voice_entries,
    )

    q71_convs = [c for c in built.conversations if c.collection_id == "quest:71"]
    assert [(c.source_kind, c.talk_id, c.subquest_id) for c in q71_convs] == [
        ("talk", 710101, 7101),
        ("talk", 7102, 7101),
        ("talk", 710201, 7102),
    ]
    merged_nodes = [
        ln.dialog_node_id
        for ln in built.dialogue_lines
        if ln.conversation_id == q71_convs[0].conversation_id
    ]
    assert merged_nodes == [7101001, 7101002, 7101003]

    subs_by_cs = {qs.cutscene_id: qs for qs in built.quest_subtitles}
    assert subs_by_cs[710199].subquest_id == 7101
    assert subs_by_cs[710199].after_conv_seq_idx == -1
    assert subs_by_cs[710299].subquest_id == 7102
    assert subs_by_cs[710299].after_conv_seq_idx is None

    act_convs = [c for c in built.conversations if c.collection_id == "activity_talk:2045"]
    assert [c.talk_id for c in act_convs] == [8002, 8001]

    anec_convs = [c for c in built.conversations if c.collection_id == "anecdote:301"]
    assert [c.talk_id for c in anec_convs] == [9002, 9001]

    v73 = encode_version("7.3")
    dtexts: list[bm.DistinctTextRow] = []
    trecords: list[bm.TextRecordRow] = []
    for k in range(1001, 1010):
        dtexts.append(
            bm.DistinctTextRow(
                doc_id=k,
                locale="CHS",
                text_source="TextMap",
                text=f"台词{k}",
                value_first_seen_code=v73,
                in_latest_rel=True,
                in_latest_beta=False,
                has_rel=True,
            )
        )
        trecords.append(
            bm.TextRecordRow(
                doc_id=k,
                locale="CHS",
                text_source="TextMap",
                text_key=str(k),
                pair_first_seen_code=v73,
                spans_rel="7.3",
                spans_all="7.3",
                in_latest_rel=True,
                in_latest_beta=False,
                has_rel=True,
            )
        )
    for sk, sid in sub_doc_ids.items():
        dtexts.append(
            bm.DistinctTextRow(
                doc_id=sid,
                locale="CHS",
                text_source="Subtitle",
                text=f"字幕{sk}",
                value_first_seen_code=v73,
                in_latest_rel=True,
                in_latest_beta=False,
                has_rel=True,
            )
        )
        trecords.append(
            bm.TextRecordRow(
                doc_id=sid,
                locale="CHS",
                text_source="Subtitle",
                text_key=sk,
                pair_first_seen_code=v73,
                spans_rel="7.3",
                spans_all="7.3",
                in_latest_rel=True,
                in_latest_beta=False,
                has_rel=True,
            )
        )
    ver = bm.VersionRow(
        code=v73,
        label="7.3",
        channel="REL",
        seq_idx=0,
        has_textmap=True,
        has_readable=False,
        has_subtitle=True,
    )
    text_res = fx.make_text_pipeline_result(
        versions=[ver], distinct_texts=dtexts, text_records=trecords, latest_rel_code=v73
    )
    out_dir = tmp_path / "ordering_v2_bundle"
    build_bundle_from_pipeline_result(
        text_res, out_dir, dialogue=built, heap_size=15_000_000, num_threads=1
    )
    with BundleSearcher(out_dir, manifest_sha256=None) as searcher:
        content = searcher.dialogue.get_collection_content("quest:71", locale="CHS")
        assert isinstance(content, qm.QuestCollectionContent)
        sub_after_map = {
            sub.cutscene_id: sub.after_conv_seq_idx
            for sq in content.subquests
            for sub in sq.subtitles
        }
        assert sub_after_map == {710199: -1, 710299: None}

    beta_raw = dm.RawDialogueSnapshot(
        version="7.3.51",
        npcs=raw_rel.npcs,
        quests={
            95: dm.RawQuest(id=95, quest_type="AQ", title_hash=20),
        },
        quest_binoutputs={
            95: dm.RawQuestBinOutput(
                id=95,
                subquests=(
                    _sub(9501, 1, desc_hash=31, finish_talks=(950101,)),
                    _sub(9502, 2, desc_hash=32, finish_talks=(950201,)),
                ),
                talks=(
                    dm.RawQuestTalkLink(talk_id=950101, init_dialog=9501001),
                    dm.RawQuestTalkLink(talk_id=950201, init_dialog=9502011),
                ),
                dialog_list=(_node(9501001, 95001, next_dialogs=(9501002,)),),
            )
        },
        codex_quests={
            95: dm.RawCodexQuest(
                quest_id=95,
                subquests=(
                    dm.RawCodexSubquest(
                        title_hash=31,
                        items=(
                            dm.RawCodexItem(
                                item_id=1, dialogs=(dm.RawCodexDialog(sound_id=959901),)
                            ),
                            dm.RawCodexItem(
                                item_id=2, dialogs=(dm.RawCodexDialog(sound_id=9501001),)
                            ),
                        ),
                    ),
                    dm.RawCodexSubquest(
                        title_hash=32,
                        items=(
                            dm.RawCodexItem(
                                item_id=3, dialogs=(dm.RawCodexDialog(sound_id=9502011),)
                            ),
                        ),
                    ),
                ),
            )
        },
        ordinary_talks=(
            _talk(950101, "Quest/950101.json", [_node(9501002, 95002)]),
            _talk(9502, "FreeGroup/9502.json", [_node(959901, 95003)], talk_type="FREE"),
            _talk(950201, "Quest/950201.json", [_node(9502011, 95004)]),
        ),
        quest_pre_quests={95: (71,)},
        story_quest_data={
            95: dm.RawStoryQuestData(fg_sub_orders={9502: ((9501, 0),)}, fg_pair_edges=())
        },
    )
    merged = dl.merge_rel_and_beta_raw_dialogue(raw_rel, beta_raw)
    assert merged.raw.quest_pre_quests == {95: (71,)}
    assert 95 in merged.raw.story_quest_data

    beta_built = asm.build_dialogue_snapshot(
        merged.raw,
        doc_id_by_key_chs=doc_ids,
        doc_id_by_key_en=doc_ids,
        raw_textmap_chs=tm_chs,
        raw_textmap_en=tm_en,
        beta_provenance=merged.provenance,
    )
    q95_rts = [rt for rt in beta_built.redacted_talks if rt.collection_id == "quest:95"]
    assert [(rt.source_kind, rt.talk_id, rt.subquest_id, rt.line_count) for rt in q95_rts] == [
        ("talk", 9502, 9501, 1),
        ("talk", 950101, 9501, 2),
        ("talk", 950201, 9502, 1),
    ]


def test_order_dialog_nodes_prunes_backward_stale_edge_into_init_dialog() -> None:
    nodes = (
        _node(201, 201, next_dialogs=(202, 203)),
        _node(202, 202, next_dialogs=(204,), role_type="TALK_ROLE_PLAYER", role_id=None),
        _node(203, 203, next_dialogs=(204,), role_type="TALK_ROLE_PLAYER", role_id=None),
        _node(204, 204, next_dialogs=(205,)),
        _node(205, 205, next_dialogs=(201,)),
    )
    ia_info = dm.RawInterActionInfo(
        groups=(
            ((201, False), (202, True), (203, True)),
            ((204, False),),
            ((205, False),),
        ),
        has_branch=True,
    )
    ordered = do.order_dialog_nodes(
        nodes,
        {201, 202, 203, 204, 205},
        init_dialog_id=201,
        interaction_info=ia_info,
    )
    assert [line.node.id for line in ordered] == [201, 202, 203, 204, 205]
    by_id = {line.node.id: line for line in ordered}
    assert by_id[205].next_dialog_ids == (201,)

    forward_nodes = (
        _node(301, 301, next_dialogs=(302,)),
        _node(302, 302, next_dialogs=(303, 304)),
        _node(303, 303, role_type="TALK_ROLE_PLAYER", role_id=None),
        _node(304, 304, role_type="TALK_ROLE_PLAYER", role_id=None),
    )
    ia_forward = dm.RawInterActionInfo(
        groups=(((301, False),), ((302, False), (303, True), (304, True))),
        has_branch=True,
    )
    forward_ordered = do.order_dialog_nodes(
        forward_nodes,
        {301, 302, 303, 304},
        init_dialog_id=302,
        interaction_info=ia_forward,
    )
    assert [line.node.id for line in forward_ordered] == [301, 302, 303, 304]


def test_tier6_unattached_standard_talk_matching_subquest_id_and_node_prefix() -> None:
    subs = [
        _sub(4016401, 1, desc_hash=1, finish_talks=(4016401,)),
        _sub(4016429, 42, desc_hash=2),
        _sub(4016430, 43, desc_hash=3, finish_talks=(4016430,)),
    ]
    convs = [
        do.QuestConversationInput(
            conv_key="t_start",
            talk_id=4016401,
            node_ids=(401640101,),
        ),
        do.QuestConversationInput(
            conv_key="t_cutscene_unattached",
            talk_id=4016429,
            node_ids=(401642901, 401642902),
        ),
        do.QuestConversationInput(
            conv_key="t_mismatch_prefix",
            talk_id=4016429,
            node_ids=(401649901, 401649902),
        ),
        do.QuestConversationInput(
            conv_key="t_with_begin_cond",
            talk_id=4016429,
            node_ids=(401642910,),
            quest_links=(
                dm.RawQuestTalkLink(
                    talk_id=4016429,
                    begin_conds=(
                        dm.RawBeginCond(type="QUEST_COND_TIME_VAR_PASS_DAY", param=("1",)),
                    ),
                ),
            ),
        ),
        do.QuestConversationInput(
            conv_key="t_end",
            talk_id=4016430,
            node_ids=(401643001,),
        ),
    ]
    ordered = do.attribute_and_order_quest_conversations(subs, convs)
    attr = {item.conv_key: item.subquest_id for item in ordered}
    assert attr["t_cutscene_unattached"] == 4016429
    assert attr["t_mismatch_prefix"] is None
    assert attr["t_with_begin_cond"] is None
    attached_keys = [item.conv_key for item in ordered if item.subquest_id is not None]
    assert attached_keys == ["t_start", "t_cutscene_unattached", "t_end"]


def test_tier5_same_scene_vo_shared_speaker_subquest_disambiguation() -> None:
    subs = [
        _sub(700908, 10, desc_hash=1, finish_talks=(700908,)),
        _sub(700921, 11, desc_hash=2, finish_talks=(700921,)),
        _sub(700910, 14, desc_hash=3, finish_talks=(700910,)),
        _sub(700923, 15, desc_hash=4, finish_talks=(700923,)),
    ]
    convs = [
        do.QuestConversationInput(
            conv_key="anch_08",
            talk_id=700908,
            node_ids=(70090801,),
            voice_sig=do.VoiceSignature(code="ZDAQ009", dom_scene=5, speaker_min_lines={"hero": 1}),
        ),
        do.QuestConversationInput(
            conv_key="anch_21",
            talk_id=700921,
            node_ids=(70092101,),
            voice_sig=do.VoiceSignature(code="ZDAQ009", dom_scene=5, speaker_min_lines={"hero": 7}),
        ),
        do.QuestConversationInput(
            conv_key="anch_10",
            talk_id=700910,
            node_ids=(70091001,),
            voice_sig=do.VoiceSignature(code="ZDAQ009", dom_scene=5, speaker_min_lines={"hero": 9}),
        ),
        do.QuestConversationInput(
            conv_key="anch_23",
            talk_id=700923,
            node_ids=(70092301,),
            voice_sig=do.VoiceSignature(
                code="ZDAQ009", dom_scene=5, speaker_min_lines={"hero": 15}
            ),
        ),
        do.QuestConversationInput(
            conv_key="fg_mid",
            is_narrator=True,
            talk_id=700903,
            node_ids=(70099904,),
            voice_sig=do.VoiceSignature(
                code="ZDAQ009", dom_scene=5, speaker_min_lines={"hero": 14}
            ),
        ),
        do.QuestConversationInput(
            conv_key="fg_tail",
            is_narrator=True,
            talk_id=700905,
            node_ids=(70099909,),
            voice_sig=do.VoiceSignature(
                code="ZDAQ009", dom_scene=5, speaker_min_lines={"hero": 19}
            ),
        ),
        do.QuestConversationInput(
            conv_key="fg_before_all",
            is_narrator=True,
            talk_id=700901,
            node_ids=(70099901,),
            voice_sig=do.VoiceSignature(code="ZDAQ009", dom_scene=5, speaker_min_lines={"hero": 0}),
        ),
        do.QuestConversationInput(
            conv_key="fg_disjoint_spk",
            is_narrator=True,
            talk_id=700902,
            node_ids=(70099902,),
            voice_sig=do.VoiceSignature(
                code="ZDAQ009", dom_scene=5, speaker_min_lines={"paimon": 99}
            ),
        ),
    ]
    ordered = do.attribute_and_order_quest_conversations(subs, convs)
    attr = {item.conv_key: item.subquest_id for item in ordered}
    assert attr["fg_mid"] == 700910
    assert attr["fg_tail"] == 700923
    assert attr["fg_before_all"] == 700908
    assert attr["fg_disjoint_spk"] == 700908
    seq = [item.conv_key for item in ordered]
    assert seq.index("anch_10") < seq.index("fg_mid") < seq.index("anch_23") < seq.index("fg_tail")
