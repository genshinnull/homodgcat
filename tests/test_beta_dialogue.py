from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence
from contextlib import closing
from pathlib import Path

from homodgcat.bundle import models as bm
from homodgcat.config import models as cm
from homodgcat.core.codec import decode_msgpack, encode_msgpack
from homodgcat.core.logging import spawn_executor
from homodgcat.core.types import CHANNELS, Channel, Locale
from homodgcat.core.version import parse_version
from homodgcat.dialogue import assembler as asm
from homodgcat.dialogue import dedup_link as dl
from homodgcat.dialogue import extractors as ex
from homodgcat.dialogue import models as dm
from homodgcat.dialogue import pipeline as dp
from homodgcat.dialogue import speakers as spk
from homodgcat.pipeline.schema_sql import TEXT_TABLES_DDL
from homodgcat.schemas import models as sm
from homodgcat.schemas import resolver as schema_resolver
from homodgcat.sources.timeline import Snapshot, build_timeline

from . import _fixtures as fx

_LOW_CFG = sm.ResolverConfig(
    min_readable_rows=1, min_doc_join_matches=1, min_textmap_matches=1, min_talk_title_hits=1
)


def _j(payload: object) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _node(
    node_id: int,
    content_hash: int | None,
    *,
    role_type: str | None = spk.TALK_ROLE_NPC,
    role_id: str | None = "1001",
    next_dialogs: tuple[int, ...] = (),
) -> dm.RawDialogNode:
    return dm.RawDialogNode(
        id=node_id,
        next_dialogs=next_dialogs,
        talk_role_type=role_type,
        talk_role_id=role_id,
        content_hash=content_hash,
    )


def _talk(
    talk_id: int,
    rel_path: str,
    nodes: Sequence[dm.RawDialogNode],
    *,
    talk_type: str | None = None,
    coop_sub_id: int | None = None,
) -> dm.RawTalk:
    return dm.RawTalk(
        talk_id=talk_id,
        source_path=f"BinOutput/Talk/{rel_path}",
        talk_type=talk_type,
        coop_sub_id=coop_sub_id,
        dialog_list=tuple(nodes),
    )


def _assemble(
    raw: dm.RawDialogueSnapshot,
    *,
    tm_chs: Mapping[str, str],
    tm_en: Mapping[str, str],
    doc_keys_chs: Sequence[int] | None = None,
    doc_keys_en: Sequence[int] | None = None,
    previous_baseline: dm.DialogueBaselineSnapshot | None = None,
    beta_provenance: dm.BetaProvenance | None = None,
    substitutions: cm.SubstitutionTable | None = None,
) -> dm.DialogueBuildResult:
    keys_chs = (
        {str(k): idx for idx, k in enumerate(doc_keys_chs, start=1)}
        if doc_keys_chs is not None
        else {k: idx for idx, k in enumerate(sorted(tm_chs), start=1)}
    )
    keys_en = (
        {str(k): idx for idx, k in enumerate(doc_keys_en, start=1001)}
        if doc_keys_en is not None
        else {k: idx for idx, k in enumerate(sorted(tm_en), start=1001)}
    )
    return asm.build_dialogue_snapshot(
        raw,
        doc_id_by_key_chs=keys_chs,
        doc_id_by_key_en=keys_en,
        raw_textmap_chs=tm_chs,
        raw_textmap_en=tm_en,
        substitutions=substitutions,
        previous_baseline=previous_baseline,
        beta_provenance=beta_provenance,
    )


def test_extractor_mixed_talk_id_fallback_and_optional_groups_omitted() -> None:
    files: dict[str, str] = {
        sm.NPC_TABLE: _j([{"id": 1001, "nameTextMapHash": 9001}]),
        sm.MAIN_QUEST_TABLE: _j(
            [
                {
                    "id": 100,
                    "chapterId": 0,
                    "series": 0,
                    "type": "WQ",
                    "mainQuestTag": "",
                    "activityId": 0,
                    "suggestTrackMainQuestList": [],
                    "titleTextMapHash": 9010,
                    "descTextMapHash": 9011,
                }
            ]
        ),
        "ExcelBinOutput/TalkExcelConfigData.json": _j(
            [
                {
                    "id": 10001,
                    "questId": 100,
                    "initDialog": 50001,
                    "loadType": "TALK_NORMAL_QUEST",
                }
            ]
        ),
        "BinOutput/Quest/100.json": _j(
            {
                "id": 100,
                "subQuests": [],
                "talks": [{"id": 10001, "initDialog": 50001, "nextTalks": [], "beginCond": []}],
                "dialogList": [],
            }
        ),
        "BinOutput/Talk/Quest/10001.json": _j(
            {
                "OBF_TID": 10001,
                "OBF_TYPE": "QUEST",
                "OBF_DL": [
                    {
                        "id": 50001,
                        "nextDialogs": [],
                        "talkRole": {"type": "TALK_ROLE_NPC", "id": "1001"},
                        "talkContentTextMapHash": 8001,
                        "talkRoleNameTextMapHash": 0,
                        "talkShowType": "TALK_SHOW_DEFAULT",
                    }
                ],
            }
        ),
        "BinOutput/Talk/Quest/10002.json": _j(
            {
                "talkId": 10002,
                "OBF_TYPE": "FREE",
                "OBF_DL": [
                    {
                        "id": 50002,
                        "nextDialogs": [],
                        "talkRole": {"type": "TALK_ROLE_NPC", "id": "1001"},
                        "talkContentTextMapHash": 8002,
                        "talkRoleNameTextMapHash": 0,
                        "talkShowType": "TALK_SHOW_DEFAULT",
                    }
                ],
            }
        ),
        "BinOutput/Talk/Quest/10003.json": _j(
            {
                "talkId": 10003,
                "OBF_TYPE": 999,
                "OBF_DL": [
                    {
                        "id": 50003,
                        "nextDialogs": [],
                        "talkRole": {"type": "TALK_ROLE_NPC", "id": "1001"},
                        "talkContentTextMapHash": 8003,
                        "talkRoleNameTextMapHash": 0,
                        "talkShowType": "TALK_SHOW_DEFAULT",
                    }
                ],
            }
        ),
    }
    mapping = sm.FieldMapping(
        version="7.3.5x",
        sources={
            sm.LOCALIZATION_TABLE: sm.SourceFieldMapping(
                fields={"id": "id", "scPath": "scPath", "enPath": "enPath"}
            ),
            sm.NPC_TABLE: sm.SourceFieldMapping(
                fields={"id": "id", "nameTextMapHash": "nameTextMapHash"}
            ),
            sm.MAIN_QUEST_TABLE: sm.SourceFieldMapping(
                fields={
                    "id": "id",
                    "chapterId": "chapterId",
                    "series": "series",
                    "type": "type",
                    "mainQuestTag": "mainQuestTag",
                    "activityId": "activityId",
                    "suggestTrackMainQuestList": "suggestTrackMainQuestList",
                    "titleTextMapHash": "titleTextMapHash",
                    "descTextMapHash": "descTextMapHash",
                }
            ),
            sm.TALK_EXCEL_TABLE: sm.SourceFieldMapping(
                fields={
                    "id": "id",
                    "questId": "questId",
                    "initDialog": "initDialog",
                    "loadType": "loadType",
                }
            ),
            sm.BINOUTPUT_TALK_GROUP: sm.SourceFieldMapping(
                fields={
                    "talkId": "OBF_TID",
                    "type": "OBF_TYPE",
                    "dialogList": "OBF_DL",
                    "dialogList.id": "id",
                    "dialogList.nextDialogs": "nextDialogs",
                    "dialogList.talkRole": "talkRole",
                    "dialogList.talkRole.type": "type",
                    "dialogList.talkRole.id": "id",
                    "dialogList.talkContentTextMapHash": "talkContentTextMapHash",
                    "dialogList.talkRoleNameTextMapHash": "talkRoleNameTextMapHash",
                    "dialogList.talkShowType": "talkShowType",
                }
            ),
            sm.BINOUTPUT_QUEST_GROUP: sm.SourceFieldMapping(
                fields={
                    "id": "id",
                    "subQuests": "subQuests",
                    "subQuests.subId": "subId",
                    "subQuests.order": "order",
                    "subQuests.descTextMapHash": "descTextMapHash",
                    "subQuests.stepDescTextMapHash": "stepDescTextMapHash",
                    "subQuests.finishCond": "finishCond",
                    "subQuests.finishCond.type": "type",
                    "subQuests.finishCond.param": "param",
                    "talks": "talks",
                    "talks.id": "id",
                    "talks.initDialog": "initDialog",
                    "talks.nextTalks": "nextTalks",
                    "talks.beginCond": "beginCond",
                    "talks.beginCondComb": "beginCondComb",
                    "talks.beginCond.type": "type",
                    "talks.beginCond.param": "param",
                    "dialogList": "dialogList",
                    "dialogList.id": "id",
                    "dialogList.nextDialogs": "nextDialogs",
                    "dialogList.talkRole": "talkRole",
                    "dialogList.talkRole.type": "type",
                    "dialogList.talkRole.id": "id",
                    "dialogList.talkContentTextMapHash": "talkContentTextMapHash",
                    "dialogList.talkRoleNameTextMapHash": "talkRoleNameTextMapHash",
                    "dialogList.talkShowType": "talkShowType",
                }
            ),
        },
    )
    reader = fx.MemoryReader(files)
    raw = ex.extract_raw_dialogue_snapshot(reader, reader, mapping, version_label="7.3.50")
    talks_by_id = {talk.talk_id: talk for talk in raw.ordinary_talks}
    assert set(talks_by_id) == {10001, 10002, 10003}
    assert talks_by_id[10001].talk_type == "QUEST"
    assert talks_by_id[10002].talk_type == "FREE"
    assert talks_by_id[10003].talk_type is None
    assert talks_by_id[10002].dialog_list[0].id == 50002
    assert talks_by_id[10003].dialog_list[0].id == 50003
    assert raw.coop_talks == ()
    assert raw.cutscene_subtitles == {}
    assert raw.codex_quests == {}
    assert raw.storyboard_group_links == ()
    assert raw.chapters == {}


def test_extractor_optional_metadata_fields_and_freestyle_keys() -> None:
    files = fx.build_snapshot_files("7.2", include_dialogue=True)
    talk_rows = json.loads(files.pop("ExcelBinOutput/TalkExcelConfigData_Main.json"))
    talk_rows.extend(
        [
            {
                "id": 91001,
                "questId": 0,
                "initDialog": 95001,
                "loadType": "TALK_STORYBOARD",
                "OBF_NPC_ID": [fx.NPC_AMBER, 0, fx.NPC_AMBER, fx.NPC_KAEYA],
                "OBF_BC": [
                    {"OBF_T": "QUEST_COND_OTHER", "OBF_P": ["999", "1"]},
                    {"OBF_T": "QUEST_COND_ANECDOTE_STATE_EQUALS", "OBF_P": ["7701", "1"]},
                    {"OBF_T": "QUEST_COND_ANECDOTE_STATE_EQUALS", "OBF_P": ["bad", "1"]},
                    {"OBF_T": "QUEST_COND_ANECDOTE_STATE_EQUALS", "OBF_P": ["7701", "2"]},
                ],
            },
            {
                "id": 91002,
                "questId": 0,
                "initDialog": 0,
                "loadType": "TALK_NORMAL_QUEST",
                "OBF_NPC_ID": [fx.NPC_PAIMON],
                "OBF_BC": [],
            },
        ]
    )
    files["ExcelBinOutput/TalkExcelConfigData.json"] = _j(talk_rows)

    q_path = f"BinOutput/Quest/{fx.MQ_AQ_START}.json"
    q_doc = json.loads(files[q_path])
    q_doc["OBF_FREESTYLE"] = {
        str(fx.NPC_AMBER): [88001, 88002],
        str(fx.NPC_KAEYA): [],
        str(fx.NPC_PAIMON): [88003],
        "0": [88004],
        "non_numeric": [88005],
    }
    q_doc["subQuests"][0]["OBF_EXCL"] = [fx.NPC_KAEYA, 0, fx.NPC_KAEYA]
    q_doc["talks"][0]["OBF_TALK_NPC"] = [fx.NPC_AMBER, fx.NPC_PAIMON]
    files[q_path] = _j(q_doc)
    q_end_path = f"BinOutput/Quest/{fx.MQ_AQ_END}.json"
    q_end_doc = json.loads(files[q_end_path])
    q_end_doc["OBF_FREESTYLE"] = {
        str(fx.NPC_AMBER): [88006],
        str(fx.NPC_KAEYA): [88007],
        str(fx.NPC_PAIMON): [],
    }
    files[q_end_path] = _j(q_end_doc)

    cx_path = f"BinOutput/CodexQuest/{fx.MQ_AQ_START}.json"
    cx_doc = json.loads(files[cx_path])
    items = cx_doc["subQuests"][0]["items"]
    items[0]["OBF_IT"] = "SingleDialogGender"
    items[0]["OBF_ST"] = {"OBF_TT": 0}
    items[1]["OBF_IT"] = "SingleDialog"
    items[1]["OBF_ST"] = {"OBF_TT": "SpeakerPlayer"}
    files[cx_path] = _j(cx_doc)

    cx_plain_doc = {
        "mainQuestId": fx.MQ_AQ_END,
        "subQuests": [
            {
                "subQuestTitle": {"textId": fx.TM_SQ_DESC},
                "items": [
                    {
                        "itemId": 1,
                        "nextItemId": 0,
                        "OBF_IT": "SingleDialog",
                        "OBF_ST": {"OBF_TT": 0},
                        "dialogs": [{"soundId": 50021}],
                    }
                ],
            }
        ],
    }
    files[f"BinOutput/CodexQuest/{fx.MQ_AQ_END}.json"] = _j(cx_plain_doc)

    reader = fx.MemoryReader(files)
    ver = parse_version("7.3.50")
    snap = Snapshot(ver, 0, reader, reader, False, ver)
    mapping, _ = schema_resolver.resolve_snapshot_schema(snap, config=_LOW_CFG)
    raw = ex.extract_raw_dialogue_snapshot(reader, reader, mapping, version_label="7.3.50")

    qbin = raw.quest_binoutputs[fx.MQ_AQ_START]
    assert qbin.freestyle_npc_ids == (fx.NPC_AMBER, fx.NPC_KAEYA, fx.NPC_PAIMON)
    assert qbin.subquests[0].exclusive_npc_ids == (fx.NPC_KAEYA,)
    assert qbin.talks[0].npc_ids == (fx.NPC_AMBER, fx.NPC_PAIMON)

    te_by_id = {link.talk_id: link for link in raw.talk_excel_links}
    assert te_by_id[91001].target_id is None
    assert te_by_id[91001].npc_ids == (fx.NPC_AMBER, fx.NPC_KAEYA)
    assert te_by_id[91001].anecdote_cond_ids == (7701,)
    assert te_by_id[91002].npc_ids == (fx.NPC_PAIMON,)
    assert te_by_id[91002].anecdote_cond_ids == ()

    assert raw.codex_quests[fx.MQ_AQ_START].has_player is True
    assert raw.codex_quests[fx.MQ_AQ_START].has_mate is True
    assert raw.codex_quests[fx.MQ_AQ_END].has_player is False
    assert raw.codex_quests[fx.MQ_AQ_END].has_mate is False


def test_merge_rel_authoritative_same_path_node_level_and_textmap_changes() -> None:
    rel_npcs = {
        1001: dm.RawNpc(id=1001, name_hash=10),
        1002: dm.RawNpc(id=1002, name_hash=20),
        1005: dm.RawNpc(id=1005, name_hash=50),
    }
    rel_raw = dm.RawDialogueSnapshot(
        version="7.3",
        npcs=rel_npcs,
        chapters={1: dm.RawChapter(id=1, style="CHAPTER_STYLE_TYPE_AQ", title_hash=100)},
        quests={
            7017: dm.RawQuest(id=7017, chapter_id=1, quest_type="AQ", title_hash=101),
            77666: dm.RawQuest(id=77666, chapter_id=1, quest_type="WQ", title_hash=102),
        },
        quest_binoutputs={
            7017: dm.RawQuestBinOutput(
                id=7017,
                subquests=(dm.RawSubquest(sub_id=701701, order=1),),
                talks=(dm.RawQuestTalkLink(talk_id=701701, init_dialog=1001),),
            ),
            77666: dm.RawQuestBinOutput(
                id=77666,
                subquests=(dm.RawSubquest(sub_id=7766601, order=1),),
                talks=(dm.RawQuestTalkLink(talk_id=7766604, init_dialog=2001),),
            ),
        },
        ordinary_talks=(
            _talk(
                701701,
                "Quest/701701.json",
                [
                    _node(1001, 5001, role_id="1001", next_dialogs=(1002,)),
                    _node(1002, 5002, role_id="1002"),
                ],
                talk_type="QUEST",
            ),
            _talk(
                7766604,
                "Quest/7766604.json",
                [
                    _node(2001, 5003, role_id="1001", next_dialogs=(2002,)),
                    _node(2002, 5004, role_id="1002"),
                ],
                talk_type="QUEST",
            ),
            _talk(
                88888,
                "FreeGroup/88888.json",
                [_node(8001, 5005, role_id="1001")],
                talk_type="FREE",
            ),
        ),
        global_dialog_nodes=(_node(9001, 5006, role_id="1001"),),
        reminders=(dm.RawReminder(id=6001, speaker_hash=10, content_hash=5007),),
    )

    beta_raw = dm.RawDialogueSnapshot(
        version="7.3.50",
        npcs={1003: dm.RawNpc(id=1003, name_hash=30)},
        chapters={99: dm.RawChapter(id=99, style="CHAPTER_STYLE_TYPE_AQ", title_hash=199)},
        quests={
            7017: dm.RawQuest(id=7017, chapter_id=99, quest_type="AQ", title_hash=101),
            77666: dm.RawQuest(id=77666, chapter_id=1, quest_type="WQ", title_hash=102),
            79000: dm.RawQuest(id=79000, chapter_id=99, quest_type="WQ", title_hash=103),
        },
        quest_binoutputs={
            77666: dm.RawQuestBinOutput(
                id=77666,
                subquests=(
                    dm.RawSubquest(sub_id=7766601, order=99),
                    dm.RawSubquest(sub_id=7766602, order=2),
                ),
                talks=(
                    dm.RawQuestTalkLink(talk_id=7766604, init_dialog=2001),
                    dm.RawQuestTalkLink(talk_id=7766605, init_dialog=2010),
                ),
            ),
            79000: dm.RawQuestBinOutput(
                id=79000,
                talks=(dm.RawQuestTalkLink(talk_id=7900001, init_dialog=3001),),
            ),
        },
        ordinary_talks=(
            _talk(
                701701,
                "Quest/701701.json",
                [
                    _node(1001, 5001, role_id="1005", next_dialogs=(1002,)),
                    _node(1002, 5002, role_id="1005"),
                ],
                talk_type="QUEST",
            ),
            _talk(
                701701,
                "FreeGroup/701701.json",
                [
                    _node(1001, 5001, role_id="1005"),
                    _node(1099, 5099, role_id="1005"),
                ],
                talk_type="FREE",
            ),
            _talk(
                7766604,
                "Quest/7766604.json",
                [
                    _node(2001, 5003, role_id="1005", next_dialogs=(2002,)),
                    _node(2002, 5004, role_id="1005", next_dialogs=(2003,)),
                    _node(2003, 5008, role_id="1003"),
                ],
                talk_type="QUEST",
            ),
            _talk(
                7900001,
                "Quest/7900001.json",
                [_node(3001, 5009, role_id="1003")],
                talk_type="QUEST",
            ),
        ),
        global_dialog_nodes=(_node(9002, 5010, role_id="1003"),),
    )

    merged = dl.merge_rel_and_beta_raw_dialogue(rel_raw, beta_raw)
    prov = merged.provenance
    assert prov.beta_only_quest_ids == frozenset({79000})
    assert prov.beta_only_talk_ids == frozenset({7766605, 7900001})
    assert prov.beta_only_node_ids == frozenset({2003, 3001, 9002})
    assert merged.raw.quests[7017].chapter_id == 1

    talks_by_id = {talk.talk_id: talk for talk in merged.raw.ordinary_talks}
    assert 88888 in talks_by_id
    assert [n.id for n in talks_by_id[701701].dialog_list] == [1001, 1002]
    assert [n.talk_role_id for n in talks_by_id[701701].dialog_list] == ["1001", "1002"]
    assert len([t for t in merged.raw.ordinary_talks if t.talk_id == 701701]) == 1
    assert [n.id for n in talks_by_id[7766604].dialog_list] == [2001, 2002, 2003]
    assert [n.talk_role_id for n in talks_by_id[7766604].dialog_list] == ["1001", "1002", "1003"]
    assert [s.sub_id for s in merged.raw.quest_binoutputs[77666].subquests] == [7766601, 7766602]
    assert merged.raw.quest_binoutputs[77666].subquests[0].order == 1

    beta_tm_chs = {
        "10": "安柏",
        "20": "凯亚",
        "30": "迪卢克",
        "50": "派蒙",
        "100": "第一章",
        "101": "旧任务",
        "102": "原地追加任务",
        "103": "新任务",
        "199": "新章",
        "5001": "修改后的文本",
        "5003": "旧行A",
        "5004": "旧行B",
        "5005": "保留的自由对话池",
        "5006": "保留的全局对话",
        "5007": "保留的提示",
        "5008": "原地追加的新行",
        "5009": "新任务对白",
        "5010": "新增全局对白",
    }
    beta_tm_en = {
        "10": "Amber",
        "20": "Kaeya",
        "30": "Diluc",
        "50": "Paimon",
        "100": "Chapter I",
        "101": "Old Quest",
        "102": "In-Place Append Quest",
        "103": "New Quest",
        "199": "New Chapter",
        "5001": "Modified Text",
        "5003": "Old Line A",
        "5004": "Old Line B",
        "5005": "Preserved Free Pool",
        "5006": "Preserved Global",
        "5007": "Preserved Reminder",
        "5008": "Appended In-Place Line",
        "5009": "New Quest Line",
        "5010": "New Global Line",
    }
    doc_chs = {k: int(k) + 100_000 for k in beta_tm_chs}
    doc_en = {k: int(k) + 200_000 for k in beta_tm_en}
    built = asm.build_dialogue_snapshot(
        merged.raw,
        doc_id_by_key_chs=doc_chs,
        doc_id_by_key_en=doc_en,
        raw_textmap_chs=beta_tm_chs,
        raw_textmap_en=beta_tm_en,
        beta_provenance=prov,
    )
    speaker_by_id = {s.speaker_id: s for s in built.speakers}
    lines_by_node = {line.dialog_node_id: line for line in built.dialogue_lines}
    assert 1001 in lines_by_node
    assert lines_by_node[1001].doc_id_chs == 105_001
    assert speaker_by_id[lines_by_node[1001].speaker_id or 0].name_en == "Amber"
    assert 1002 not in lines_by_node
    assert 1099 not in lines_by_node
    assert 2003 in lines_by_node
    assert speaker_by_id[lines_by_node[2003].speaker_id or 0].name_en == "Diluc"
    assert 8001 in lines_by_node
    assert 9001 in lines_by_node and 9002 in lines_by_node
    colls = {c.collection_id: c for c in built.collections}
    assert colls["quest:7017"].redacted_line_count == 0
    assert colls["quest:77666"].line_count == 3
    assert colls["talk_type:NARRATOR"].line_count == 1


def test_merge_standalone_beta_when_rel_raw_is_none() -> None:
    beta_raw = dm.RawDialogueSnapshot(
        version="7.3.50",
        npcs={1001: dm.RawNpc(id=1001, name_hash=10)},
        quests={500: dm.RawQuest(id=500, quest_type="WQ", title_hash=11)},
        anecdotes={700: dm.RawAnecdote(id=700, storyboard_ids=(7001,))},
        quest_binoutputs={
            500: dm.RawQuestBinOutput(
                id=500,
                talks=(dm.RawQuestTalkLink(talk_id=50001, npc_ids=(1001,)),),
            )
        },
        ordinary_talks=(_talk(50001, "Quest/50001.json", [_node(500010, 999999, role_id="1005")]),),
    )
    merged = dl.merge_rel_and_beta_raw_dialogue(None, beta_raw)
    assert merged.raw == beta_raw
    assert merged.provenance == dm.BetaProvenance(
        beta_only_quest_ids=frozenset({500}),
        beta_only_talk_ids=frozenset({50001}),
        beta_only_node_ids=frozenset({500010}),
        beta_only_anecdote_ids=frozenset({700}),
    )
    built = _assemble(
        merged.raw,
        tm_chs={"10": "安柏", "11": "独立测试服任务"},
        tm_en={"10": "Amber", "11": "Standalone Beta Quest"},
        beta_provenance=merged.provenance,
    )
    colls = {c.collection_id: c for c in built.collections}
    assert colls["quest:500"].line_count == 0
    assert colls["quest:500"].redacted_line_count == 1
    assert built.dialogue_lines == []
    assert len(built.speakers) == 1
    assert built.speakers[0].name_en == "Amber"
    assert built.speakers[0].line_count == 0


def test_redacted_full_beta_quest_all_five_metadata_sources_and_zero_count_speakers() -> None:
    npcs = {
        1001: dm.RawNpc(id=1001, name_hash=11),
        1002: dm.RawNpc(id=1002, name_hash=12),
        1003: dm.RawNpc(id=1003, name_hash=13),
        1004: dm.RawNpc(id=1004, name_hash=14),
        1005: dm.RawNpc(id=1005, name_hash=15),
    }
    raw = dm.RawDialogueSnapshot(
        version="7.3.50",
        npcs=npcs,
        chapters={500: dm.RawChapter(id=500, style="CHAPTER_STYLE_TYPE_AQ", title_hash=20)},
        quests={
            100: dm.RawQuest(id=100, chapter_id=500, quest_type="AQ", title_hash=21),
            9001: dm.RawQuest(id=9001, chapter_id=500, quest_type="AQ", title_hash=22),
        },
        quest_binoutputs={
            100: dm.RawQuestBinOutput(
                id=100,
                talks=(dm.RawQuestTalkLink(talk_id=10001, init_dialog=1001),),
            ),
            9001: dm.RawQuestBinOutput(
                id=9001,
                subquests=(dm.RawSubquest(sub_id=900101, order=1, exclusive_npc_ids=(1004,)),),
                talks=(dm.RawQuestTalkLink(talk_id=900101, init_dialog=90011, npc_ids=(1001,)),),
                freestyle_npc_ids=(1003,),
                dialog_list=(_node(90019, 777003, role_id="1005"),),
            ),
        },
        ordinary_talks=(
            _talk(10001, "Quest/10001.json", [_node(1001, 5001, role_id="1001")]),
            _talk(
                900101,
                "Quest/900101.json",
                [
                    _node(90011, 777001, role_id="1005", next_dialogs=(90012,)),
                    _node(90012, None, role_id="1005", next_dialogs=(90013,)),
                    _node(90013, 777002, role_id="1005"),
                ],
            ),
        ),
        talk_excel_links=(
            dm.RawTalkLink(
                talk_id=900101,
                target_id=9001,
                load_type="TALK_NORMAL_QUEST",
                npc_ids=(1002,),
            ),
        ),
        codex_quests={
            9001: dm.RawCodexQuest(quest_id=9001, has_player=True, has_mate=True),
        },
    )
    tm_chs = {
        "11": "安柏",
        "12": "凯亚",
        "13": "迪卢克",
        "14": "琴",
        "15": "派蒙",
        "20": "测试章",
        "21": "已发布任务",
        "22": "被隐藏的新任务",
        "5001": "正常对白",
    }
    tm_en = {
        "11": "Amber",
        "12": "Kaeya",
        "13": "Diluc",
        "14": "Jean",
        "15": "Paimon",
        "20": "Test Chapter",
        "21": "Released Quest",
        "22": "Redacted Quest",
        "5001": "Normal line",
    }
    prov = dm.BetaProvenance(
        beta_only_quest_ids=frozenset({9001}),
        beta_only_talk_ids=frozenset({900101}),
        beta_only_node_ids=frozenset({90011, 90012, 90013, 90019}),
    )
    subs = fx.default_substitutions()
    built = _assemble(
        raw,
        tm_chs=tm_chs,
        tm_en=tm_en,
        doc_keys_chs=[5001],
        doc_keys_en=[5001],
        beta_provenance=prov,
        substitutions=subs,
    )

    colls = {c.collection_id: c for c in built.collections}
    assert colls["quest:9001"].line_count == 0
    assert colls["quest:9001"].conversation_count == 0
    assert colls["quest:9001"].redacted_line_count == 3
    assert colls["quest:100"].line_count == 1
    assert colls["quest:100"].redacted_line_count == 0
    assert built.chapters[0].redacted_line_count == 3
    assert [c.collection_id for c in built.conversations] == ["quest:100"]
    assert [line.collection_id for line in built.dialogue_lines] == ["quest:100"]

    speaker_by_id = {s.speaker_id: s for s in built.speakers}
    speaker_by_en = {s.name_en: s for s in built.speakers}
    q9001_csc = [c for c in built.collection_speaker_counts if c.collection_id == "quest:9001"]
    assert {speaker_by_id[c.speaker_id].name_en for c in q9001_csc} == {
        "Amber",
        "Kaeya",
        "Diluc",
        "Jean",
        "Traveler",
        "Twin",
    }
    assert all(c.line_count == 0 and c.is_metadata_fallback is True for c in q9001_csc)
    assert "Paimon" not in speaker_by_en
    assert speaker_by_en["Amber"].line_count == 1
    for meta_only in ("Kaeya", "Diluc", "Jean", "Traveler", "Twin"):
        rec = speaker_by_en[meta_only]
        assert (rec.line_count, rec.override_line_count, rec.title_line_count) == (0, 0, 0)

    rel_built = _assemble(
        raw,
        tm_chs=tm_chs,
        tm_en=tm_en,
        doc_keys_chs=[5001],
        doc_keys_en=[5001],
        beta_provenance=None,
        substitutions=subs,
    )
    assert all(c.redacted_line_count == 0 for c in rel_built.collections)
    assert all(ch.redacted_line_count == 0 for ch in rel_built.chapters)
    assert all(not c.is_metadata_fallback for c in rel_built.collection_speaker_counts)


def test_redacted_mixed_beta_quest_ignores_legacy_rel_gaps_and_uses_strict_dropped_talk_cast() -> (
    None
):
    npcs = {
        1001: dm.RawNpc(id=1001, name_hash=11),
        1002: dm.RawNpc(id=1002, name_hash=12),
        1003: dm.RawNpc(id=1003, name_hash=13),
        1004: dm.RawNpc(id=1004, name_hash=14),
        1006: dm.RawNpc(id=1006, name_hash=16),
    }
    raw = dm.RawDialogueSnapshot(
        version="7.3.50",
        npcs=npcs,
        quests={
            76000: dm.RawQuest(id=76000, quest_type="WQ", title_hash=20),
            76142: dm.RawQuest(id=76142, quest_type="WQ", title_hash=21),
        },
        quest_binoutputs={
            76000: dm.RawQuestBinOutput(
                id=76000,
                talks=(dm.RawQuestTalkLink(talk_id=7600001, init_dialog=7001, npc_ids=(1004,)),),
            ),
            76142: dm.RawQuestBinOutput(
                id=76142,
                subquests=(dm.RawSubquest(sub_id=7614201, order=1, exclusive_npc_ids=(1006,)),),
                talks=(
                    dm.RawQuestTalkLink(talk_id=7614201, init_dialog=8001, npc_ids=(1004,)),
                    dm.RawQuestTalkLink(talk_id=7614202, init_dialog=9001, npc_ids=(1001, 1002)),
                ),
                freestyle_npc_ids=(1004,),
            ),
        },
        ordinary_talks=(
            _talk(
                7600001,
                "Quest/7600001.json",
                [
                    _node(7001, 5001, role_id="1001"),
                    _node(7002, 999001, role_id="1001"),
                ],
            ),
            _talk(
                7614201,
                "Quest/7614201.json",
                [
                    _node(8001, 5002, role_id="1001", next_dialogs=(8002,)),
                    _node(8002, 5003, role_id="1001"),
                    _node(8003, 999002, role_id="1001"),
                ],
            ),
            _talk(
                7614202,
                "Quest/7614202.json",
                [
                    _node(9001, 999003, role_id="1005"),
                    _node(9002, 999004, role_id="1005"),
                    _node(9003, 999005, role_id="1005"),
                ],
            ),
        ),
        talk_excel_links=(
            dm.RawTalkLink(
                talk_id=7614202,
                target_id=76142,
                load_type="TALK_NORMAL_QUEST",
                npc_ids=(1003,),
            ),
        ),
        codex_quests={76142: dm.RawCodexQuest(quest_id=76142, has_player=True, has_mate=True)},
    )
    tm_chs = {
        "11": "安柏",
        "12": "凯亚",
        "13": "迪卢克",
        "14": "琴",
        "16": "丽莎",
        "20": "纯旧任务",
        "21": "混合任务",
        "5001": "旧行1",
        "5002": "旧行2",
        "5003": "旧行3",
    }
    tm_en = {
        "11": "Amber",
        "12": "Kaeya",
        "13": "Diluc",
        "14": "Jean",
        "16": "Lisa",
        "20": "Legacy Quest",
        "21": "Mixed Quest",
        "5001": "Legacy 1",
        "5002": "Legacy 2",
        "5003": "Legacy 3",
    }
    prov = dm.BetaProvenance(
        beta_only_talk_ids=frozenset({7614202}),
        beta_only_node_ids=frozenset({9001, 9002, 9003}),
    )
    built = _assemble(
        raw,
        tm_chs=tm_chs,
        tm_en=tm_en,
        doc_keys_chs=[5001, 5002, 5003],
        doc_keys_en=[5001, 5002, 5003],
        beta_provenance=prov,
        substitutions=fx.default_substitutions(),
    )
    colls = {c.collection_id: c for c in built.collections}
    assert colls["quest:76000"].redacted_line_count == 0
    assert colls["quest:76142"].line_count == 2
    assert colls["quest:76142"].redacted_line_count == 3

    speaker_by_id = {s.speaker_id: s for s in built.speakers}
    q_csc = [c for c in built.collection_speaker_counts if c.collection_id == "quest:76142"]
    real_csc = {
        speaker_by_id[c.speaker_id].name_en: c.line_count
        for c in q_csc
        if not c.is_metadata_fallback
    }
    fallback_csc = {
        speaker_by_id[c.speaker_id].name_en: c.line_count for c in q_csc if c.is_metadata_fallback
    }
    assert real_csc == {"Amber": 2}
    assert fallback_csc == {"Kaeya": 0, "Diluc": 0}


def test_redacted_withheld_anecdote_unlinked_talks_activity_and_global_dialog() -> None:
    npcs = {
        1001: dm.RawNpc(id=1001, name_hash=11),
        1002: dm.RawNpc(id=1002, name_hash=12),
    }
    raw = dm.RawDialogueSnapshot(
        version="7.3.50",
        npcs=npcs,
        activities={501: dm.RawActivity(activity_id=501, name_hash=20)},
        ordinary_talks=(
            _talk(
                880101,
                "Storyboard/880101.json",
                [_node(88011, 990001, role_id="1005"), _node(88012, 990002, role_id="1005")],
                talk_type="STORYBOARD",
            ),
            _talk(
                880201,
                "Storyboard/880201.json",
                [_node(88021, 5001, role_id="1001"), _node(88022, 990003, role_id="1005")],
                talk_type="STORYBOARD",
            ),
            _talk(
                50101,
                "Activity/50101.json",
                [_node(50111, 990004, role_id="1005"), _node(50112, 990005, role_id="1005")],
                talk_type="ACTIVITY",
            ),
            _talk(
                99001,
                "FreeGroup/99001.json",
                [_node(99101, 990006, role_id="1005"), _node(99102, 990007, role_id="1005")],
                talk_type="FREE",
            ),
        ),
        talk_excel_links=(
            dm.RawTalkLink(
                talk_id=880101,
                load_type="TALK_STORYBOARD",
                npc_ids=(1002,),
                anecdote_cond_ids=(8801,),
            ),
            dm.RawTalkLink(
                talk_id=880201,
                load_type="TALK_STORYBOARD",
                npc_ids=(1002,),
                anecdote_cond_ids=(8802,),
            ),
            dm.RawTalkLink(
                talk_id=50101,
                target_id=501,
                load_type="TALK_ACTIVITY",
                npc_ids=(1001,),
            ),
        ),
        global_dialog_nodes=(
            _node(70001, 990008, role_id="1005"),
            _node(70002, 990009, role_id="1005"),
            _node(70003, 990010, role_id="1005"),
        ),
    )
    tm_chs = {"11": "安柏", "12": "凯亚", "20": "活动名称", "5001": "非隐藏对白"}
    tm_en = {"11": "Amber", "12": "Kaeya", "20": "Event Name", "5001": "Visible line"}
    prov = dm.BetaProvenance(
        beta_only_talk_ids=frozenset({880101, 880201, 50101, 99001}),
        beta_only_node_ids=frozenset(
            {88011, 88012, 88021, 88022, 50111, 50112, 99101, 99102, 70002, 70003}
        ),
    )
    built = _assemble(
        raw,
        tm_chs=tm_chs,
        tm_en=tm_en,
        doc_keys_chs=[5001],
        doc_keys_en=[5001],
        beta_provenance=prov,
    )
    colls = {c.collection_id: c for c in built.collections}
    assert "anecdote:8801" in colls
    assert "anecdote:8802" not in colls
    anec = colls["anecdote:8801"]
    assert (anec.kind, anec.source_id, anec.title_chs, anec.title_en) == ("anecdote", 8801, "", "")
    assert (anec.line_count, anec.redacted_line_count) == (0, 2)

    speaker_by_id = {s.speaker_id: s for s in built.speakers}
    anec_speakers = [
        c for c in built.collection_speaker_counts if c.collection_id == "anecdote:8801"
    ]
    assert [
        (speaker_by_id[c.speaker_id].name_en, c.is_metadata_fallback) for c in anec_speakers
    ] == [("Kaeya", True)]

    assert colls["activity_talk:501"].redacted_line_count == 2
    assert colls["activity_talk:501"].line_count == 0
    assert (
        dm.ActivityLinkRecord(
            activity_id=501, target_kind="activity_talk", target_id="activity_talk:501"
        )
        in built.activity_links
    )
    assert colls["talk_type:NARRATOR"].redacted_line_count == 2
    assert colls["global_dialog"].redacted_line_count == 2
    act_speakers = [
        (speaker_by_id[c.speaker_id].name_en, c.is_metadata_fallback)
        for c in built.collection_speaker_counts
        if c.collection_id == "activity_talk:501"
    ]
    assert act_speakers == [("Amber", True)]
    assert not any(
        c.collection_id in ("talk_type:NARRATOR", "global_dialog") and c.is_metadata_fallback
        for c in built.collection_speaker_counts
    )


def test_multi_beta_changelog_diff_unchanged_expanded_and_unredacted() -> None:
    npcs = {
        1001: dm.RawNpc(id=1001, name_hash=11),
        1002: dm.RawNpc(id=1002, name_hash=12),
        1003: dm.RawNpc(id=1003, name_hash=13),
    }
    tm_chs = {
        "11": "安柏",
        "12": "凯亚",
        "13": "迪卢克",
        "21": "未变隐藏任务",
        "22": "新增隐藏行任务",
        "23": "解禁任务",
        "24": "全新隐藏任务",
    }
    tm_en = {
        "11": "Amber",
        "12": "Kaeya",
        "13": "Diluc",
        "21": "Unchanged Redacted",
        "22": "Expanded Redacted",
        "23": "Unredacted Quest",
        "24": "Brand New Redacted",
    }
    rel_raw = dm.RawDialogueSnapshot(
        version="7.3",
        npcs=npcs,
        quests={
            9000: dm.RawQuest(id=9000, quest_type="WQ", title_hash=21),
        },
        quest_binoutputs={
            9000: dm.RawQuestBinOutput(
                id=9000, talks=(dm.RawQuestTalkLink(talk_id=90001, npc_ids=(1001,)),)
            ),
        },
        ordinary_talks=(_talk(90001, "Quest/90001.json", [_node(9001, 70001, role_id="1001")]),),
    )
    baseline = dl.build_dialogue_baseline(
        rel_raw,
        valid_text_hashes=frozenset({70001}),
    )
    assert baseline.bounded_collection_ids == frozenset({"quest:9000"})
    assert baseline.dialog_text_keys == {9001: "70001"}

    curr_raw = dm.RawDialogueSnapshot(
        version="7.3.51",
        npcs=npcs,
        quests={
            **rel_raw.quests,
            9100: dm.RawQuest(id=9100, quest_type="WQ", title_hash=21),
            9200: dm.RawQuest(id=9200, quest_type="WQ", title_hash=22),
            9300: dm.RawQuest(id=9300, quest_type="WQ", title_hash=23),
            9400: dm.RawQuest(id=9400, quest_type="WQ", title_hash=24),
        },
        quest_binoutputs={
            **rel_raw.quest_binoutputs,
            9100: dm.RawQuestBinOutput(
                id=9100, talks=(dm.RawQuestTalkLink(talk_id=91001, npc_ids=(1002,)),)
            ),
            9200: dm.RawQuestBinOutput(
                id=9200,
                talks=(dm.RawQuestTalkLink(talk_id=92001, npc_ids=(1002, 1001)),),
            ),
            9300: dm.RawQuestBinOutput(
                id=9300, talks=(dm.RawQuestTalkLink(talk_id=93001, npc_ids=(1003,)),)
            ),
            9400: dm.RawQuestBinOutput(
                id=9400, talks=(dm.RawQuestTalkLink(talk_id=94001, npc_ids=(1002,)),)
            ),
        },
        ordinary_talks=(
            _talk(90001, "Quest/90001.json", [_node(9001, 70001, role_id="1001")]),
            _talk(91001, "Quest/91001.json", [_node(9101, 80001), _node(9102, 80002)]),
            _talk(
                92001,
                "Quest/92001.json",
                [_node(9201, 80003), _node(9202, 80004), _node(9203, 80009)],
            ),
            _talk(
                93001,
                "Quest/93001.json",
                [
                    _node(9301, 80005, role_id="1003", next_dialogs=(9302,)),
                    _node(9302, 80006, role_id="1003"),
                ],
            ),
            _talk(94001, "Quest/94001.json", [_node(9401, 80010), _node(9402, 80011)]),
        ),
    )
    curr_merged = dl.merge_rel_and_beta_raw_dialogue(rel_raw, curr_raw)
    curr_tm_chs = {**tm_chs, "70001": "已有台词", "80005": "解禁第一句", "80006": "解禁第二句"}
    curr_tm_en = {
        **tm_en,
        "70001": "Existing line",
        "80005": "Unredacted line 1",
        "80006": "Unredacted line 2",
    }
    built = _assemble(
        curr_merged.raw,
        tm_chs=curr_tm_chs,
        tm_en=curr_tm_en,
        doc_keys_chs=[70001, 80005, 80006],
        doc_keys_en=[70001, 80005, 80006],
        previous_baseline=baseline,
        beta_provenance=curr_merged.provenance,
    )

    cl_colls = {c.collection_id: c for c in built.changelog_collections}
    assert "quest:9000" not in cl_colls
    assert cl_colls["quest:9100"] == dm.DialogueChangelogCollectionRecord(
        collection_id="quest:9100",
        is_new_collection=True,
        new_line_count_chs=0,
        new_line_count_en=0,
        redacted_line_count=2,
    )
    assert cl_colls["quest:9200"] == dm.DialogueChangelogCollectionRecord(
        collection_id="quest:9200",
        is_new_collection=True,
        new_line_count_chs=0,
        new_line_count_en=0,
        redacted_line_count=3,
    )
    assert cl_colls["quest:9300"] == dm.DialogueChangelogCollectionRecord(
        collection_id="quest:9300",
        is_new_collection=True,
        new_line_count_chs=2,
        new_line_count_en=2,
        redacted_line_count=0,
    )
    assert cl_colls["quest:9400"] == dm.DialogueChangelogCollectionRecord(
        collection_id="quest:9400",
        is_new_collection=True,
        new_line_count_chs=0,
        new_line_count_en=0,
        redacted_line_count=2,
    )

    speaker_by_id = {s.speaker_id: s for s in built.speakers}
    cl_spks_by_coll: dict[str, list[tuple[str, int, bool]]] = {}
    for row in built.changelog_speakers:
        cl_spks_by_coll.setdefault(row.collection_id, []).append(
            (speaker_by_id[row.speaker_id].name_en, row.new_line_count_en, row.is_metadata_fallback)
        )
    assert "quest:9000" not in cl_spks_by_coll
    assert sorted(cl_spks_by_coll["quest:9200"]) == [("Amber", 0, True), ("Kaeya", 0, True)]
    assert cl_spks_by_coll["quest:9300"] == [("Diluc", 2, False)]
    assert cl_spks_by_coll["quest:9400"] == [("Kaeya", 0, True)]

    rt_baseline = decode_msgpack(encode_msgpack(baseline), dm.DialogueBaselineSnapshot)
    assert rt_baseline == baseline
    rt_result = decode_msgpack(encode_msgpack(built), dm.DialogueBuildResult)
    assert rt_result == built


def test_read_channel_doc_ids_filters_by_channel_and_text_source() -> None:
    with closing(sqlite3.connect(":memory:")) as conn:
        for ddl in TEXT_TABLES_DDL:
            conn.execute(ddl)
        conn.execute(
            "INSERT INTO version_spans (span_id, spans_rel, spans_all) VALUES (1, '7.2', '7.2')"
        )
        distinct_rows = [
            (10, bm.LOCALE_CHS, bm.TEXT_SOURCE_TEXTMAP, "a", "", 720, 1, 0, 1),
            (11, bm.LOCALE_CHS, bm.TEXT_SOURCE_TEXTMAP, "b", "", 725, 0, 1, 0),
            (12, bm.LOCALE_EN, bm.TEXT_SOURCE_TEXTMAP, "c", "", 720, 1, 1, 1),
            (20, bm.LOCALE_CHS, bm.TEXT_SOURCE_SUBTITLE, "s1", "", 720, 1, 1, 1),
            (21, bm.LOCALE_EN, bm.TEXT_SOURCE_SUBTITLE, "s2", "", 725, 0, 1, 0),
        ]
        conn.executemany(
            "INSERT INTO distinct_texts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", distinct_rows
        )
        record_rows = [
            (10, bm.LOCALE_CHS, bm.TEXT_SOURCE_TEXTMAP, "100", 720, 1, 1, 0, 1, 0, 0),
            (11, bm.LOCALE_CHS, bm.TEXT_SOURCE_TEXTMAP, "100", 725, 1, 0, 1, 0, 0, 0),
            (12, bm.LOCALE_EN, bm.TEXT_SOURCE_TEXTMAP, "100", 720, 1, 1, 1, 1, 0, 0),
            (20, bm.LOCALE_CHS, bm.TEXT_SOURCE_SUBTITLE, "Intro", 720, 1, 1, 1, 1, 0, 0),
            (21, bm.LOCALE_EN, bm.TEXT_SOURCE_SUBTITLE, "BetaSub", 725, 1, 0, 1, 0, 0, 0),
        ]
        conn.executemany(
            "INSERT INTO text_records VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", record_rows
        )
        assert dp.read_channel_doc_ids(conn, "REL", bm.TEXT_SOURCE_TEXTMAP) == {
            "CHS": {"100": 10},
            "EN": {"100": 12},
        }
        assert dp.read_channel_doc_ids(conn, "BETA", bm.TEXT_SOURCE_TEXTMAP) == {
            "CHS": {"100": 11},
            "EN": {"100": 12},
        }
        assert dp.read_channel_doc_ids(conn, "REL", bm.TEXT_SOURCE_SUBTITLE) == {
            "CHS": {"Intro": 20},
            "EN": {},
        }
        assert dp.read_channel_doc_ids(conn, "BETA", bm.TEXT_SOURCE_SUBTITLE) == {
            "CHS": {"Intro": 20},
            "EN": {"BetaSub": 21},
        }


def _make_beta_snapshot_files(
    *,
    redacted_q9001: bool,
    extra_redacted_q9002: bool = False,
) -> dict[str, str]:
    files = fx.build_snapshot_files("7.2", include_dialogue=True)
    talk_rows = json.loads(files.pop("ExcelBinOutput/TalkExcelConfigData_Main.json"))
    talk_rows.append(
        {
            "id": 900101,
            "questId": 9001,
            "initDialog": 90011,
            "loadType": "TALK_NORMAL_QUEST",
            "npcId": [fx.NPC_KAEYA],
        }
    )
    if extra_redacted_q9002:
        talk_rows.append(
            {
                "id": 900201,
                "questId": 9002,
                "initDialog": 90021,
                "loadType": "TALK_NORMAL_QUEST",
                "npcId": [fx.NPC_AMBER],
            }
        )
    files["ExcelBinOutput/TalkExcelConfigData.json"] = _j(talk_rows)

    mq_rows = json.loads(files[sm.MAIN_QUEST_TABLE])
    mq_rows.append(
        {
            "id": 9001,
            "chapterId": fx.CHAPTER_ID,
            "series": 0,
            "type": "AQ",
            "mainQuestTag": "",
            "activityId": 0,
            "suggestTrackMainQuestList": [],
            "titleTextMapHash": fx.TM_MQ_AQ_START_TITLE,
            "descTextMapHash": fx.TM_MQ_AQ_START_DESC,
        }
    )
    if extra_redacted_q9002:
        mq_rows.append(
            {
                "id": 9002,
                "chapterId": fx.CHAPTER_ID,
                "series": 0,
                "type": "AQ",
                "mainQuestTag": "",
                "activityId": 0,
                "suggestTrackMainQuestList": [],
                "titleTextMapHash": fx.TM_MQ_AQ_END_TITLE,
                "descTextMapHash": fx.TM_MQ_AQ_END_DESC,
            }
        )
    files[sm.MAIN_QUEST_TABLE] = _j(mq_rows)

    files["BinOutput/Quest/9001.json"] = _j(
        {
            "id": 9001,
            "subQuests": [],
            "talks": [
                {
                    "id": 900101,
                    "initDialog": 90011,
                    "nextTalks": [],
                    "beginCond": [],
                    "npcId": [fx.NPC_KAEYA],
                }
            ],
            "dialogList": [],
        }
    )
    files["BinOutput/Talk/Quest/900101.json"] = _j(
        {
            "talkId": 900101,
            "type": "QUEST",
            "dialogList": [
                {
                    "id": 90011,
                    "nextDialogs": [],
                    "talkRole": {
                        "type": "TALK_ROLE_NPC",
                        "id": str(fx.NPC_PAIMON if redacted_q9001 else fx.NPC_KAEYA),
                    },
                    "talkContentTextMapHash": 990011,
                    "talkRoleNameTextMapHash": 0,
                    "talkShowType": "TALK_SHOW_DEFAULT",
                }
            ],
        }
    )
    if extra_redacted_q9002:
        files["BinOutput/Quest/9002.json"] = _j(
            {
                "id": 9002,
                "subQuests": [],
                "talks": [
                    {
                        "id": 900201,
                        "initDialog": 90021,
                        "nextTalks": [],
                        "beginCond": [],
                        "npcId": [fx.NPC_AMBER],
                    }
                ],
                "dialogList": [],
            }
        )
        files["BinOutput/Talk/Quest/900201.json"] = _j(
            {
                "talkId": 900201,
                "type": "QUEST",
                "dialogList": [
                    {
                        "id": 90021,
                        "nextDialogs": [],
                        "talkRole": {"type": "TALK_ROLE_NPC", "id": str(fx.NPC_PAIMON)},
                        "talkContentTextMapHash": 990021,
                        "talkRoleNameTextMapHash": 0,
                        "talkShowType": "TALK_SHOW_DEFAULT",
                    }
                ],
            }
        )
    if not redacted_q9001:
        tm_chs = json.loads(files["TextMap/TextMapCHS.json"])
        tm_en = json.loads(files["TextMap/TextMapEN.json"])
        tm_chs["990011"] = "解禁后的测试服对白"
        tm_en["990011"] = "Unredacted beta dialogue"
        files["TextMap/TextMapCHS.json"] = _j(tm_chs)
        files["TextMap/TextMapEN.json"] = _j(tm_en)
    return files


def _doc_id_maps_from_files(files: Mapping[str, str]) -> dict[Locale, dict[str, int]]:
    chs = json.loads(files["TextMap/TextMapCHS.json"])
    en = json.loads(files["TextMap/TextMapEN.json"])
    return {
        "CHS": {key: idx for idx, key in enumerate(sorted(chs), start=1)},
        "EN": {key: idx for idx, key in enumerate(sorted(en), start=10_001)},
    }


def test_multi_channel_pipeline_walkback_reuse_and_preassembly_parity(tmp_path: Path) -> None:
    rel_repo = tmp_path / "rel"
    beta_repo = tmp_path / "beta"
    rel_71 = fx.build_snapshot_files("7.1", include_dialogue=True)
    rel_72 = fx.build_snapshot_files("7.2", include_dialogue=True)
    beta_7250 = _make_beta_snapshot_files(redacted_q9001=True)
    beta_7251_no_dlg = fx.build_snapshot_files("7.2.50", include_dialogue=False)
    beta_7252 = _make_beta_snapshot_files(redacted_q9001=False, extra_redacted_q9002=True)

    rel_shas = fx.make_git_repo(rel_repo, [("REL 7.1", rel_71), ("REL 7.2", rel_72)])
    beta_shas = fx.make_git_repo(
        beta_repo,
        [
            ("BETA 7.2.50", beta_7250),
            ("BETA 7.2.51", beta_7251_no_dlg),
            ("BETA 7.2.52", beta_7252),
        ],
    )
    subs = fx.default_substitutions()

    rel_cfg = cm.ResolvedSourceConfig(
        id="rel-current",
        kind="git",
        channel="REL",
        path=rel_repo,
        commits={parse_version("7.1"): rel_shas[0], parse_version("7.2"): rel_shas[1]},
    )
    single_beta_cfg = cm.ResolvedSourceConfig(
        id="beta-primary",
        kind="git",
        channel="BETA",
        path=beta_repo,
        commits={parse_version("7.2.50"): beta_shas[0]},
    )
    with build_timeline((rel_cfg, single_beta_cfg)) as tl_single:
        schemas_dir = tmp_path / "schemas_single"
        schema_resolver.resolve_active_schemas(
            tl_single, out_dir=schemas_dir, config=_LOW_CFG, max_workers=1
        )
        specs = dp.resolve_dialogue_channel_specs(tl_single)
        assert specs.rel_latest is not None and specs.rel_previous is not None
        assert specs.beta_latest is not None
        assert decode_msgpack(encode_msgpack(specs), dm.MultiChannelDialogueSpecs) == specs

        stages_direct = dp.extract_all_dialogue_stages(
            tl_single, schemas=schemas_dir, substitutions=subs, preassemble=False, max_workers=1
        )
        stages_pre = dp.extract_all_dialogue_stages_from_specs(
            specs, schemas=schemas_dir, substitutions=subs, preassemble=True, max_workers=1
        )
        assert set(stages_direct) == {"REL", "BETA"}
        assert stages_direct["BETA"].previous_baseline is not None
        assert stages_direct["BETA"].previous_baseline.version == "7.2"
        assert stages_pre["BETA"].prebuilt_result is not None

        doc_ids_by_channel: dict[Channel, dict[Locale, dict[str, int]]] = {
            "REL": _doc_id_maps_from_files(rel_72),
            "BETA": _doc_id_maps_from_files(beta_7250),
        }
        direct_results = dp.run_all_dialogue_pipelines(
            tl_single,
            schemas=schemas_dir,
            substitutions=subs,
            textmap_doc_ids_by_channel=doc_ids_by_channel,
            max_workers=1,
        )
        for ch in CHANNELS:
            patched = dp.assemble_dialogue_stage(
                stages_pre[ch],
                substitutions=subs,
                textmap_doc_ids=doc_ids_by_channel[ch],
                baseline_textmap_doc_ids=(doc_ids_by_channel.get("REL") if ch == "BETA" else None),
            )
            assert patched == direct_results[ch]
        beta_cl = {c.collection_id: c for c in direct_results["BETA"].changelog_collections}
        assert beta_cl["quest:9001"] == dm.DialogueChangelogCollectionRecord(
            collection_id="quest:9001",
            is_new_collection=True,
            new_line_count_chs=0,
            new_line_count_en=0,
            redacted_line_count=1,
        )

    multi_beta_cfg = cm.ResolvedSourceConfig(
        id="beta-primary",
        kind="git",
        channel="BETA",
        path=beta_repo,
        commits={
            parse_version("7.2.50"): beta_shas[0],
            parse_version("7.2.51"): beta_shas[1],
            parse_version("7.2.52"): beta_shas[2],
        },
    )
    with build_timeline((rel_cfg, multi_beta_cfg)) as tl_multi:
        schemas_multi = tmp_path / "schemas_multi"
        schema_resolver.resolve_active_schemas(
            tl_multi, out_dir=schemas_multi, config=_LOW_CFG, max_workers=1
        )
        specs_multi = dp.resolve_dialogue_channel_specs(tl_multi)
        assert specs_multi.rel_latest is not None
        assert specs_multi.beta_latest is not None
        assert specs_multi.beta_latest.version_label == "7.2.52"

        stages_multi = dp.extract_all_dialogue_stages_from_specs(
            specs_multi, schemas=schemas_multi, substitutions=subs, preassemble=True, max_workers=1
        )
        beta_res = dp.assemble_dialogue_stage(
            stages_multi["BETA"],
            substitutions=subs,
            textmap_doc_ids=_doc_id_maps_from_files(beta_7252),
            baseline_textmap_doc_ids=_doc_id_maps_from_files(rel_72),
        )
        assert beta_res.previous_version == "7.2"
        cl_map = {c.collection_id: c for c in beta_res.changelog_collections}
        assert cl_map["quest:9001"] == dm.DialogueChangelogCollectionRecord(
            collection_id="quest:9001",
            is_new_collection=True,
            new_line_count_chs=1,
            new_line_count_en=1,
            redacted_line_count=0,
        )
        assert cl_map["quest:9002"] == dm.DialogueChangelogCollectionRecord(
            collection_id="quest:9002",
            is_new_collection=True,
            new_line_count_chs=0,
            new_line_count_en=0,
            redacted_line_count=1,
        )

    rel_no_dlg_repo = tmp_path / "rel_no_dlg"
    rel_no_dlg_sha = fx.make_git_repo(
        rel_no_dlg_repo,
        [("REL 7.2 no dlg", fx.build_snapshot_files("7.2", include_dialogue=False))],
    )
    rel_no_dlg_cfg = cm.ResolvedSourceConfig(
        id="rel-current",
        kind="git",
        channel="REL",
        path=rel_no_dlg_repo,
        commits={parse_version("7.2"): rel_no_dlg_sha[0]},
    )
    with build_timeline((rel_no_dlg_cfg, single_beta_cfg)) as tl_beta_only:
        schemas_beta_only = tmp_path / "schemas_beta_only"
        schema_resolver.resolve_active_schemas(
            tl_beta_only, out_dir=schemas_beta_only, config=_LOW_CFG, max_workers=1
        )
        specs_bo = dp.resolve_dialogue_channel_specs(tl_beta_only)
        assert specs_bo.rel_latest is None
        assert specs_bo.beta_latest is not None
        stages_bo = dp.extract_all_dialogue_stages(
            tl_beta_only, schemas=schemas_beta_only, substitutions=subs, preassemble=True
        )
        assert set(stages_bo) == {"BETA"}
        assert stages_bo["BETA"].previous_baseline is None
        assert stages_bo["BETA"].beta_provenance is not None
        res_bo = dp.assemble_dialogue_stage(
            stages_bo["BETA"],
            substitutions=subs,
            textmap_doc_ids=_doc_id_maps_from_files(beta_7250),
        )
        colls_bo = {c.collection_id: c for c in res_bo.collections}
        assert colls_bo["quest:9001"].redacted_line_count == 1
        assert colls_bo["quest:9001"].line_count == 0
        assert res_bo.changelog_collections == []


def test_baseline_captures_quest_dialog_text_keys_and_canonicalizes_monolingual_fallback() -> None:
    npcs = {
        1001: dm.RawNpc(id=1001, name_hash=11),
        1002: dm.RawNpc(id=1002, name_hash=12),
        1003: dm.RawNpc(id=1003, name_hash=13),
    }
    tm_chs = {
        "11": "安柏",
        "12": "凯亚",
        "13": "凯亚",
        "20": "辅助任务",
        "21": "内嵌任务",
        "5001": "凯亚双语对白",
        "5002": "安柏内嵌对白",
    }
    tm_en = {
        "11": "Amber",
        "12": "Kaeya",
        "20": "Helper Quest",
        "21": "Embedded Quest",
        "5001": "Kaeya bilingual line",
        "5002": "Amber embedded line",
    }
    raw_rel = dm.RawDialogueSnapshot(
        version="7.3",
        npcs=npcs,
        quests={
            100: dm.RawQuest(id=100, quest_type="WQ", title_hash=20),
            200: dm.RawQuest(id=200, quest_type="WQ", title_hash=21),
        },
        quest_binoutputs={
            100: dm.RawQuestBinOutput(
                id=100,
                talks=(dm.RawQuestTalkLink(talk_id=10001, init_dialog=1001),),
            ),
            200: dm.RawQuestBinOutput(
                id=200,
                dialog_list=(_node(2001, 5002, role_id="1001"),),
            ),
        },
        ordinary_talks=(_talk(10001, "Quest/10001.json", [_node(1001, 5001, role_id="1002")]),),
    )
    baseline = dl.build_dialogue_baseline(
        raw_rel,
        valid_text_hashes=frozenset({5001, 5002}),
    )
    assert baseline.dialog_text_keys == {1001: "5001", 2001: "5002"}

    raw_curr = dm.RawDialogueSnapshot(
        version="7.3.51",
        npcs=npcs,
        quests=raw_rel.quests,
        quest_binoutputs={
            100: raw_rel.quest_binoutputs[100],
            200: dm.RawQuestBinOutput(
                id=200,
                talks=(dm.RawQuestTalkLink(talk_id=20001, npc_ids=(1001, 1003)),),
                dialog_list=(_node(2001, 5002, role_id="1001"),),
            ),
        },
        ordinary_talks=(
            raw_rel.ordinary_talks[0],
            _talk(
                20001,
                "Quest/20001.json",
                [_node(20091, 999001, role_id="1005"), _node(20092, 999002, role_id="1005")],
            ),
        ),
    )
    prov_curr = dm.BetaProvenance(
        beta_only_talk_ids=frozenset({20001}),
        beta_only_node_ids=frozenset({20091, 20092}),
    )
    built = _assemble(
        raw_curr,
        tm_chs=tm_chs,
        tm_en=tm_en,
        doc_keys_chs=[5001, 5002],
        doc_keys_en=[5001, 5002],
        previous_baseline=baseline,
        beta_provenance=prov_curr,
    )
    cl_colls = {c.collection_id: c for c in built.changelog_collections}
    assert cl_colls["quest:200"].redacted_line_count == 2
    speaker_by_id = {s.speaker_id: s for s in built.speakers}
    q200_cl_spks = [
        (speaker_by_id[row.speaker_id].name_chs, speaker_by_id[row.speaker_id].name_en)
        for row in built.changelog_speakers
        if row.collection_id == "quest:200" and row.is_metadata_fallback
    ]
    assert q200_cl_spks == [("凯亚", "Kaeya")]


def test_patch_preassembled_computes_changelog_on_late_baseline_with_redacted_collections() -> None:
    raw = dm.RawDialogueSnapshot(
        version="7.3.50",
        npcs={1001: dm.RawNpc(id=1001, name_hash=11)},
        quests={9001: dm.RawQuest(id=9001, quest_type="WQ", title_hash=21)},
        quest_binoutputs={
            9001: dm.RawQuestBinOutput(
                id=9001,
                talks=(dm.RawQuestTalkLink(talk_id=900101, npc_ids=(1001,)),),
            )
        },
        ordinary_talks=(
            _talk(900101, "Quest/900101.json", [_node(90011, 888001, role_id="1005")]),
        ),
    )
    tm_chs = {"11": "安柏", "21": "隐藏任务"}
    tm_en = {"11": "Amber", "21": "Redacted Quest"}
    prov = dm.BetaProvenance(
        beta_only_quest_ids=frozenset({9001}),
        beta_only_talk_ids=frozenset({900101}),
        beta_only_node_ids=frozenset({90011}),
    )
    prebuilt = asm.build_preassembled_dialogue_snapshot(
        raw,
        valid_text_hashes=frozenset(),
        raw_textmap_chs=tm_chs,
        raw_textmap_en=tm_en,
        previous_baseline=None,
        beta_provenance=prov,
    )
    late_baseline = dm.DialogueBaselineSnapshot(
        version="7.3",
        bounded_collection_ids=frozenset(),
        line_keys=frozenset(),
    )
    patched = asm.patch_preassembled_dialogue_result(
        prebuilt,
        missing_keys=("888001",),
        doc_id_by_key_chs={},
        doc_id_by_key_en={},
        previous_baseline=late_baseline,
    )
    assert patched is not None
    state = dm.DialogueExtractionState(
        raw_latest=raw,
        raw_textmap_chs=tm_chs,
        raw_textmap_en=tm_en,
        manual_textmap_chs={},
        manual_textmap_en={},
        previous_baseline=late_baseline,
        beta_provenance=prov,
        prebuilt_result=prebuilt,
        preassembled_missing_keys=("888001",),
    )
    assembled = dp.assemble_dialogue_stage(
        state,
        substitutions=fx.default_substitutions(),
        textmap_doc_ids={"CHS": {}, "EN": {}},
    )
    assert assembled == patched
    assert assembled.previous_version == "7.3"
    assert assembled.changelog_collections == [
        dm.DialogueChangelogCollectionRecord(
            collection_id="quest:9001",
            is_new_collection=True,
            new_line_count_chs=0,
            new_line_count_en=0,
            redacted_line_count=1,
        )
    ]
    assert len(assembled.changelog_speakers) == 1
    assert assembled.changelog_speakers[0].is_metadata_fallback is True


def test_mixed_beta_only_quest_counts_only_beta_only_nodes_and_codex_dedups_linked_talk() -> None:
    raw = dm.RawDialogueSnapshot(
        version="7.3.50",
        npcs={1001: dm.RawNpc(id=1001, name_hash=11)},
        quests={
            9500: dm.RawQuest(id=9500, quest_type="WQ", title_hash=21),
            9600: dm.RawQuest(id=9600, quest_type="WQ", title_hash=22),
        },
        quest_binoutputs={
            9500: dm.RawQuestBinOutput(
                id=9500,
                talks=(dm.RawQuestTalkLink(talk_id=95001, init_dialog=9501),),
                dialog_list=(
                    _node(9511, 770001, role_id="1005"),
                    _node(9512, 770002, role_id="1005"),
                ),
            ),
            9600: dm.RawQuestBinOutput(
                id=9600,
                talks=(dm.RawQuestTalkLink(talk_id=96001),),
            ),
        },
        ordinary_talks=(
            _talk(
                95001,
                "Quest/95001.json",
                [
                    _node(9501, 5001, role_id="1001"),
                    _node(9502, 770003, role_id="1005"),
                    _node(9503, 770004, role_id="1005"),
                ],
            ),
            _talk(96001, "Quest/96001.json", [_node(9601, 770005, role_id="1005")]),
            _talk(
                96002,
                "Npc/96002.json",
                [_node(9601, 770005, role_id="1005"), _node(9602, 770006, role_id="1005")],
                talk_type="FREE",
            ),
        ),
        codex_quests={
            9600: dm.RawCodexQuest(
                quest_id=9600,
                subquests=(
                    dm.RawCodexSubquest(
                        items=(
                            dm.RawCodexItem(item_id=1, dialogs=(dm.RawCodexDialog(sound_id=9601),)),
                        )
                    ),
                ),
            )
        },
    )
    tm_chs = {"11": "安柏", "21": "混合新任务", "22": "图鉴去重任务", "5001": "有效行"}
    tm_en = {"11": "Amber", "21": "Mixed New Quest", "22": "Codex Dedup Quest", "5001": "Valid"}
    prov = dm.BetaProvenance(
        beta_only_quest_ids=frozenset({9500, 9600}),
        beta_only_talk_ids=frozenset({95001, 96001, 96002}),
        beta_only_node_ids=frozenset({9501, 9503, 9512, 9601, 9602}),
    )
    built = _assemble(
        raw,
        tm_chs=tm_chs,
        tm_en=tm_en,
        doc_keys_chs=[5001],
        doc_keys_en=[5001],
        beta_provenance=prov,
    )
    colls = {c.collection_id: c for c in built.collections}
    assert colls["quest:9500"].line_count == 1
    assert colls["quest:9500"].redacted_line_count == 2
    assert colls["quest:9600"].redacted_line_count == 1
    assert colls["talk_type:OTHER"].redacted_line_count == 2


def test_redacted_talks_dedup_exact_subset_and_interaction_ordering() -> None:
    raw = dm.RawDialogueSnapshot(
        version="7.3.51",
        npcs={1001: dm.RawNpc(id=1001, name_hash=11)},
        quests={9700: dm.RawQuest(id=9700, quest_type="AQ", title_hash=21)},
        quest_binoutputs={
            9700: dm.RawQuestBinOutput(
                id=9700,
                subquests=(
                    dm.RawSubquest(
                        sub_id=970001,
                        order=1,
                        desc_hash=31,
                        finish_conds=(
                            dm.RawFinishCond(type="QUEST_CONTENT_COMPLETE_TALK", param=(970010, 0)),
                        ),
                    ),
                    dm.RawSubquest(
                        sub_id=970002,
                        order=2,
                        desc_hash=32,
                        show_type="QUEST_HIDDEN",
                        finish_conds=(
                            dm.RawFinishCond(type="QUEST_CONTENT_COMPLETE_TALK", param=(970002, 0)),
                        ),
                    ),
                    dm.RawSubquest(sub_id=970003, order=3, desc_hash=33),
                ),
                talks=(
                    dm.RawQuestTalkLink(
                        talk_id=970001,
                        init_dialog=970101,
                        begin_conds=(
                            dm.RawBeginCond(type="QUEST_COND_STATE_EQUAL", param=("970001", "2")),
                        ),
                    ),
                    dm.RawQuestTalkLink(
                        talk_id=97000101,
                        init_dialog=970121,
                        perform_cfg="QuestDialogue/AQ/Test_9700/Q97000101",
                        begin_conds=(
                            dm.RawBeginCond(type="QUEST_COND_STATE_EQUAL", param=("970001", "2")),
                        ),
                    ),
                    dm.RawQuestTalkLink(
                        talk_id=970002,
                        init_dialog=970201,
                        begin_conds=(
                            dm.RawBeginCond(type="QUEST_COND_STATE_EQUAL", param=("970002", "2")),
                        ),
                    ),
                    dm.RawQuestTalkLink(
                        talk_id=970003,
                        init_dialog=970201,
                        begin_conds=(
                            dm.RawBeginCond(type="QUEST_COND_STATE_EQUAL", param=("970003", "2")),
                        ),
                    ),
                    dm.RawQuestTalkLink(talk_id=970010, init_dialog=970301),
                ),
            )
        },
        talk_excel_links=(dm.RawTalkLink(talk_id=970011, target_id=9700, init_dialog=970301),),
        ordinary_talks=(
            _talk(
                970001,
                "Quest/970001.json",
                [_node(970101, 880101, next_dialogs=(970102,)), _node(970102, 880102)],
            ),
            _talk(
                97000101,
                "Quest/97000101.json",
                [
                    _node(970121, 880121),
                    _node(970101, 880101, next_dialogs=(970102,)),
                    _node(970102, 880102),
                ],
            ),
            _talk(970002, "Quest/970002.json", [_node(970201, 880201)]),
            _talk(970003, "Quest/970003.json", [_node(970201, 880201)]),
            _talk(970010, "Quest/970010.json", [_node(970301, 34)]),
            _talk(970011, "Quest/970011.json", [_node(970301, 34), _node(970302, 880302)]),
        ),
        interaction_infos={
            "QuestDialogue/AQ/Test_9700/Q97000101": dm.RawInterActionInfo(
                groups=(((970101, False), (970102, False), (970121, False)),),
            ),
        },
    )
    tm_chs = {
        "11": "安柏",
        "21": "测试",
        "31": "步骤一",
        "32": "隐藏",
        "33": "步骤三",
        "34": "可见台词",
    }
    tm_en = {
        "11": "Amber",
        "21": "Test",
        "31": "Step 1",
        "32": "Hidden",
        "33": "Step 3",
        "34": "Visible line",
    }
    prov = dm.BetaProvenance(
        beta_only_quest_ids=frozenset({9700}),
        beta_only_talk_ids=frozenset({970001, 97000101, 970002, 970003}),
        beta_only_node_ids=frozenset({970101, 970102, 970121, 970201, 970302}),
    )
    built = _assemble(
        raw,
        tm_chs=tm_chs,
        tm_en=tm_en,
        doc_keys_chs=[34],
        doc_keys_en=[34],
        beta_provenance=prov,
    )
    q_rtalks = [t for t in built.redacted_talks if t.collection_id == "quest:9700"]
    assert [(t.talk_id, t.subquest_id, t.line_count) for t in q_rtalks] == [
        (97000101, 970001, 3),
        (970003, 970003, 1),
        (970011, 970001, 1),
    ]
    sup_lines = [
        line.dialog_node_id
        for line in built.redacted_lines
        if line.redacted_talk_id == q_rtalks[0].redacted_talk_id
    ]
    assert sup_lines == [970101, 970102, 970121]


def test_shared_executor_preloaded_boot_and_in_place_patch_parity(tmp_path: Path) -> None:
    rel_repo = tmp_path / "rel"
    beta_repo = tmp_path / "beta"
    rel_71 = fx.build_snapshot_files("7.1", include_dialogue=True)
    rel_72 = fx.build_snapshot_files("7.2", include_dialogue=True)
    beta_7250 = _make_beta_snapshot_files(redacted_q9001=True)
    rel_shas = fx.make_git_repo(rel_repo, [("REL 7.1", rel_71), ("REL 7.2", rel_72)])
    beta_shas = fx.make_git_repo(beta_repo, [("BETA 7.2.50", beta_7250)])
    subs = fx.default_substitutions()
    rel_cfg = cm.ResolvedSourceConfig(
        id="rel-current",
        kind="git",
        channel="REL",
        path=rel_repo,
        commits={parse_version("7.1"): rel_shas[0], parse_version("7.2"): rel_shas[1]},
    )
    beta_cfg = cm.ResolvedSourceConfig(
        id="beta-primary",
        kind="git",
        channel="BETA",
        path=beta_repo,
        commits={parse_version("7.2.50"): beta_shas[0]},
    )
    doc_ids_by_channel: dict[Channel, dict[Locale, dict[str, int]]] = {
        "REL": _doc_id_maps_from_files(rel_72),
        "BETA": _doc_id_maps_from_files(beta_7250),
    }
    prev_rel_doc_ids = _doc_id_maps_from_files(rel_71)
    with build_timeline((rel_cfg, beta_cfg)) as tl_both:
        subset = tuple(s for s in (tl_both.latest_rel, tl_both.latest_beta) if s is not None)
        boot = schema_resolver.resolve_core_active_schemas_with_boot(
            tl_both, out_dir=tmp_path / "boot", config=_LOW_CFG, snapshots=subset
        )
        specs = dp.resolve_dialogue_channel_specs(tl_both)
        default_dir = tmp_path / "schemas_default"
        shared_dir = tmp_path / "schemas_shared"
        default_resolved = schema_resolver.resolve_active_schemas(
            tl_both, out_dir=default_dir, config=_LOW_CFG, max_workers=1
        )
        default_mappings = {k: v[0] for k, v in default_resolved.items()}
        default_stages = dp.extract_all_dialogue_stages_from_specs(
            specs, schemas=default_mappings, substitutions=subs, preassemble=True, max_workers=2
        )
        with spawn_executor(2) as pool:
            shared_resolved = schema_resolver.resolve_active_schemas(
                tl_both,
                out_dir=shared_dir,
                config=_LOW_CFG,
                core_boot=boot,
                executor=pool,
            )
            shared_mappings = {k: v[0] for k, v in shared_resolved.items()}
            shared_stages = dp.extract_all_dialogue_stages_from_specs(
                specs,
                schemas=shared_mappings,
                substitutions=subs,
                preassemble=True,
                executor=pool,
                preloaded_boot=boot,
            )
            assert pool.submit(int, "7").result() == 7

        for fname in sorted(p.name for p in default_dir.glob("*.json")):
            assert (shared_dir / fname).read_bytes() == (default_dir / fname).read_bytes()

        for ch in CHANNELS:
            baseline_tm = prev_rel_doc_ids if ch == "REL" else doc_ids_by_channel["REL"]
            default_res = dp.assemble_dialogue_stage(
                default_stages[ch],
                substitutions=subs,
                textmap_doc_ids=doc_ids_by_channel[ch],
                baseline_textmap_doc_ids=baseline_tm,
            )
            prebuilt = shared_stages[ch].prebuilt_result
            assert prebuilt is not None
            copy_res = asm.patch_preassembled_dialogue_result(
                prebuilt,
                missing_keys=shared_stages[ch].preassembled_missing_keys,
                doc_id_by_key_chs=doc_ids_by_channel[ch]["CHS"],
                doc_id_by_key_en=doc_ids_by_channel[ch]["EN"],
                previous_baseline=shared_stages[ch].previous_baseline,
                baseline_doc_id_by_key_chs=baseline_tm["CHS"],
                baseline_doc_id_by_key_en=baseline_tm["EN"],
                in_place=False,
            )
            assert copy_res == default_res
            orig_lines = prebuilt.dialogue_lines
            assert (
                asm.patch_preassembled_dialogue_result(
                    prebuilt,
                    missing_keys=shared_stages[ch].preassembled_missing_keys,
                    doc_id_by_key_chs={},
                    doc_id_by_key_en={},
                    previous_baseline=shared_stages[ch].previous_baseline,
                    in_place=True,
                )
                is None
            )
            assert all(line.doc_id_chs is None and line.doc_id_en is None for line in orig_lines)
            inplace_res = asm.patch_preassembled_dialogue_result(
                prebuilt,
                missing_keys=shared_stages[ch].preassembled_missing_keys,
                doc_id_by_key_chs=doc_ids_by_channel[ch]["CHS"],
                doc_id_by_key_en=doc_ids_by_channel[ch]["EN"],
                previous_baseline=shared_stages[ch].previous_baseline,
                baseline_doc_id_by_key_chs=baseline_tm["CHS"],
                baseline_doc_id_by_key_en=baseline_tm["EN"],
                in_place=True,
            )
            assert inplace_res == default_res
            assert inplace_res is not None and inplace_res.dialogue_lines is orig_lines
