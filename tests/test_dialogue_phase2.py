from __future__ import annotations

import sqlite3
from pathlib import Path

from homodgcat.bundle import models as bm
from homodgcat.core.version import encode_version
from homodgcat.dialogue import assembler as asm
from homodgcat.dialogue import models as dm
from homodgcat.dialogue import ordering
from homodgcat.dialogue.speakers import TALK_ROLE_NPC
from homodgcat.pipeline.builder import build_bundle_from_pipeline_result

from . import _fixtures as fx


def _node(
    nid: int,
    chash: int,
    *,
    role_id: str = "1001",
    role_type: str = TALK_ROLE_NPC,
    next_dialogs: tuple[int, ...] = (),
    role_name_hash: int | None = None,
) -> dm.RawDialogNode:
    return dm.RawDialogNode(
        id=nid,
        content_hash=chash,
        talk_role_type=role_type,
        talk_role_id=role_id,
        next_dialogs=next_dialogs,
        role_name_hash=role_name_hash,
    )


def _talk(
    tid: int,
    rel_path: str,
    nodes: list[dm.RawDialogNode],
    *,
    talk_type: str | None = None,
) -> dm.RawTalk:
    return dm.RawTalk(
        talk_id=tid,
        source_path=f"BinOutput/Talk/{rel_path}",
        talk_type=talk_type,
        dialog_list=tuple(nodes),
    )


def _build(
    raw: dm.RawDialogueSnapshot,
    tm_chs: dict[str, str],
    tm_en: dict[str, str],
    *,
    doc_keys: list[int] | None = None,
    beta_provenance: dm.BetaProvenance | None = None,
) -> dm.DialogueBuildResult:
    keys = (
        [str(k) for k in doc_keys] if doc_keys is not None else sorted(tm_chs.keys() | tm_en.keys())
    )
    doc_chs = {k: idx for idx, k in enumerate(keys, start=1) if k in tm_chs}
    doc_en = {k: idx + 100_000 for idx, k in enumerate(keys, start=1) if k in tm_en}
    return asm.build_dialogue_snapshot(
        raw,
        doc_id_by_key_chs=doc_chs,
        doc_id_by_key_en=doc_en,
        raw_textmap_chs=tm_chs,
        raw_textmap_en=tm_en,
        beta_provenance=beta_provenance,
    )


def test_phase2_3a_redacted_activity_talk_and_talk_level_metadata_speakers() -> None:
    npcs = {
        1001: dm.RawNpc(id=1001, name_hash=11),
        1002: dm.RawNpc(id=1002, name_hash=12),
        1003: dm.RawNpc(id=1003, name_hash=13),
        1005: dm.RawNpc(id=1005, name_hash=15),
    }
    raw = dm.RawDialogueSnapshot(
        version="7.3.50",
        npcs=npcs,
        activities={5365: dm.RawActivity(activity_id=5365, name_hash=20)},
        quest_primary_scenery={
            101001: dm.RawQuestPrimaryScenery(scenery_id=101001, activity_cond_id=5365001)
        },
        ordinary_talks=(
            _talk(
                536501,
                "Activity/536501.json",
                [_node(5365011, 990001, role_id="1005")],
                talk_type="ACTIVITY",
            ),
            _talk(
                536502,
                "Scenery/536502.json",
                [_node(5365021, 990002, role_id="1002")],
                talk_type="SCENERY",
            ),
            _talk(
                536503,
                "FreeGroup/536503.json",
                [_node(5365031, 990003, role_id="1005")],
                talk_type="FREE",
            ),
        ),
        activity_group_links=(dm.RawTalkLink(talk_id=536501, target_id=5365, npc_ids=(1001,)),),
        scenery_group_links=(dm.RawTalkLink(talk_id=536502, target_id=101001, npc_ids=(1002,)),),
        talk_excel_links=(
            dm.RawTalkLink(
                talk_id=536501, target_id=5365, load_type="TALK_ACTIVITY", npc_ids=(1003,)
            ),
            dm.RawTalkLink(
                talk_id=536503, target_id=5365, load_type="TALK_ACTIVITY", npc_ids=(1003,)
            ),
        ),
    )
    tm_chs = {"11": "迪奥娜", "12": "班尼特", "13": "菲谢尔", "15": "派蒙", "20": "活动五三六五"}
    tm_en = {"11": "Diona", "12": "Bennett", "13": "Fischl", "15": "Paimon", "20": "Event 5365"}
    prov = dm.BetaProvenance(
        beta_only_talk_ids=frozenset({536501, 536502, 536503}),
        beta_only_node_ids=frozenset({5365011, 5365021, 5365031}),
    )
    built = _build(raw, tm_chs, tm_en, doc_keys=[], beta_provenance=prov)

    spk_by_id = {s.speaker_id: s for s in built.speakers}
    act_spks = sorted(
        (spk_by_id[c.speaker_id].name_en, c.is_metadata_fallback)
        for c in built.collection_speaker_counts
        if c.collection_id == "activity_talk:5365"
    )
    assert act_spks == [("Bennett", True), ("Diona", True), ("Fischl", True)]

    rt_by_tid = {rt.talk_id: rt for rt in built.redacted_talks}
    assert rt_by_tid[536501].collection_id == "activity_talk:5365"
    assert rt_by_tid[536501].has_unredacted_speakers is False
    assert bm.decode_str_list(rt_by_tid[536501].metadata_speakers_en_json) == ["Diona", "Fischl"]
    assert bm.decode_str_list(rt_by_tid[536501].metadata_speakers_chs_json) == ["菲谢尔", "迪奥娜"]

    assert rt_by_tid[536502].collection_id == "activity_talk:5365"
    assert rt_by_tid[536502].has_unredacted_speakers is True
    assert rt_by_tid[536502].metadata_speakers_chs_json == ""
    assert rt_by_tid[536502].metadata_speakers_en_json == ""

    assert rt_by_tid[536503].collection_id == "talk_type:NARRATOR"
    assert rt_by_tid[536503].metadata_speakers_chs_json == ""
    assert rt_by_tid[536503].metadata_speakers_en_json == ""


def test_phase2_3b_free_group_subquest_linking_isolation_dedup_and_chains() -> None:
    npcs = {101: dm.RawNpc(id=101, name_hash=10)}
    quests = {
        11022: dm.RawQuest(id=11022, quest_type="WQ", title_hash=20),
        999: dm.RawQuest(id=999, quest_type="WQ", title_hash=21),
    }
    quest_bins = {
        11022: dm.RawQuestBinOutput(
            id=11022,
            subquests=(
                dm.RawSubquest(sub_id=500, order=1),
                dm.RawSubquest(sub_id=1102204, order=2),
                dm.RawSubquest(sub_id=1102205, order=3),
                dm.RawSubquest(sub_id=1102206, order=4),
            ),
            talks=(
                dm.RawQuestTalkLink(talk_id=1102204, init_dialog=4001),
                dm.RawQuestTalkLink(talk_id=1102206, init_dialog=6001),
            ),
        ),
        999: dm.RawQuestBinOutput(
            id=999,
            subquests=(
                dm.RawSubquest(
                    sub_id=99901,
                    order=1,
                    finish_conds=(
                        dm.RawFinishCond(type="QUEST_CONTENT_COMPLETE_TALK", param=(1102204,)),
                    ),
                ),
            ),
            talks=(dm.RawQuestTalkLink(talk_id=1102205),),
        ),
    }
    ordinary_talks = (
        _talk(
            1102204,
            "Quest/1102204.json",
            [_node(4001, 1001, role_id="101")],
            talk_type="QUEST",
        ),
        _talk(
            1102204,
            "FreeGroup/1102204.json",
            [_node(4101, 1002, role_id="101"), _node(4102, 1003, role_id="101")],
            talk_type="FREE",
        ),
        _talk(
            1102205,
            "FreeGroup/1102205.json",
            [
                _node(5101, 1004, role_id="101", next_dialogs=(5102,)),
                _node(5102, 1005, role_id="101"),
            ],
            talk_type="FREE",
        ),
        _talk(
            1102206,
            "Quest/1102206.json",
            [_node(6001, 1006, role_id="101"), _node(6002, 1007, role_id="101")],
            talk_type="QUEST",
        ),
        _talk(
            1102206,
            "FreeGroup/1102206.json",
            [_node(6001, 1006, role_id="101")],
            talk_type="FREE",
        ),
        _talk(
            500,
            "FreeGroup/500.json",
            [_node(5001, 1008, role_id="101")],
            talk_type="FREE",
        ),
    )
    raw = dm.RawDialogueSnapshot(
        version="7.3",
        npcs=npcs,
        quests=quests,
        activities={90: dm.RawActivity(activity_id=90, name_hash=22)},
        quest_binoutputs=quest_bins,
        ordinary_talks=ordinary_talks,
        codex_quests={
            999: dm.RawCodexQuest(
                quest_id=999,
                subquests=(
                    dm.RawCodexSubquest(
                        items=(
                            dm.RawCodexItem(item_id=1, dialogs=(dm.RawCodexDialog(sound_id=5001),)),
                        )
                    ),
                ),
            )
        },
        activity_group_links=(dm.RawTalkLink(talk_id=1102205, target_id=90),),
        gadget_group_links=(dm.RawTalkLink(talk_id=1102205, target_id=999),),
        npc_group_links=(dm.RawTalkLink(talk_id=1102205, target_id=101),),
        talk_excel_links=(
            dm.RawTalkLink(talk_id=500, target_id=999, load_type="TALK_NORMAL_QUEST"),
        ),
    )
    tm_chs = {
        "10": "旁白角色",
        "20": "主任务",
        "21": "干扰任务",
        "22": "干扰活动",
        **{str(k): f"台词{k}" for k in range(1001, 1009)},
    }
    tm_en = {
        "10": "Speaker",
        "20": "Main Quest",
        "21": "Decoy Quest",
        "22": "Decoy Activity",
        **{str(k): f"Line {k}" for k in range(1001, 1009)},
    }
    built = _build(raw, tm_chs, tm_en, doc_keys=list(range(1001, 1009)))

    q11022_convs = [c for c in built.conversations if c.collection_id == "quest:11022"]
    fg_1102204 = [c for c in q11022_convs if c.talk_id == 1102204 and c.origin_kind == "narrator"]
    assert len(fg_1102204) == 1
    assert fg_1102204[0].subquest_id == 1102204
    assert fg_1102204[0].has_dialog_chains is False
    assert fg_1102204[0].link_source == "free_group"

    std_1102204 = [c for c in q11022_convs if c.talk_id == 1102204 and c.origin_kind is None]
    assert len(std_1102204) == 1

    fg_1102205 = [c for c in q11022_convs if c.talk_id == 1102205]
    assert len(fg_1102205) == 1
    assert fg_1102205[0].subquest_id == 1102205
    assert fg_1102205[0].origin_kind == "narrator"
    assert fg_1102205[0].has_dialog_chains is True

    convs_1102206 = [c for c in built.conversations if c.talk_id == 1102206]
    assert len(convs_1102206) == 1 and convs_1102206[0].origin_kind is None

    narrator_pool = [c for c in built.conversations if c.collection_id == "talk_type:NARRATOR"]
    assert [c.talk_id for c in narrator_pool] == [500]
    assert [c for c in built.conversations if c.collection_id == "quest:999"] == []


def test_phase2_3c_single_owner_scenery_furniture_and_teapot_gadgets() -> None:
    npcs = {
        10212: dm.RawNpc(id=10212, name_hash=10),
        1001: dm.RawNpc(id=1001, name_hash=11),
    }
    raw = dm.RawDialogueSnapshot(
        version="7.3",
        npcs=npcs,
        quests={10: dm.RawQuest(id=10, quest_type="WQ", title_hash=20)},
        activities={
            2045: dm.RawActivity(activity_id=2045, name_hash=21),
            2049: dm.RawActivity(activity_id=2049, name_hash=22),
        },
        anecdotes={70: dm.RawAnecdote(id=70, storyboard_ids=(700,), title_hash=23)},
        homeworld_furniture={
            373175: dm.RawHomeWorldFurniture(id=373175, name_hash=24, desc_hash=25)
        },
        quest_primary_scenery={
            101001: dm.RawQuestPrimaryScenery(scenery_id=101001, activity_cond_id=2045001),
            101002: dm.RawQuestPrimaryScenery(
                scenery_id=101002, activity_cond_id=9999001, quest_ids=(10,)
            ),
        },
        quest_binoutputs={
            10: dm.RawQuestBinOutput(id=10, talks=(dm.RawQuestTalkLink(talk_id=100),))
        },
        ordinary_talks=(
            _talk(100, "Storyboard/100.json", [_node(1001, 1001, role_id="1001")]),
            _talk(
                200, "Scenery/200.json", [_node(2001, 1002, role_id="1001")], talk_type="SCENERY"
            ),
            _talk(300, "300.json", [_node(3001, 1003, role_id="1001")], talk_type="FURNITURE"),
            _talk(
                70001,
                "Gadget/70001.json",
                [_node(700011, 1004, role_id="10212", role_name_hash=10)],
                talk_type="GADGET",
            ),
            _talk(
                70002,
                "Gadget/70002.json",
                [_node(700021, 1004, role_id="10212", role_name_hash=10)],
                talk_type="GADGET",
            ),
            _talk(
                70003,
                "Gadget/70003.json",
                [_node(700031, 1005, role_id="10212", role_name_hash=10)],
                talk_type="GADGET",
            ),
            _talk(
                70004,
                "Gadget/70004.json",
                [_node(700041, 1005, role_id="10212", role_name_hash=10)],
                talk_type="GADGET",
            ),
            _talk(
                71001,
                "Gadget/71001.json",
                [_node(710011, 1006, role_id="1001", role_name_hash=12)],
                talk_type="GADGET",
            ),
        ),
        storyboard_group_links=(dm.RawTalkLink(talk_id=100, target_id=700),),
        activity_group_links=(dm.RawTalkLink(talk_id=100, target_id=2045),),
        npc_group_links=(dm.RawTalkLink(talk_id=100, target_id=1001),),
        scenery_group_links=(dm.RawTalkLink(talk_id=200, target_id=101001),),
        furniture_group_links=(dm.RawTalkLink(talk_id=300, target_id=373175),),
        gadget_group_links=(
            dm.RawTalkLink(talk_id=70001, group_id=200100001, config_id=1001, next_talks=(70004,)),
            dm.RawTalkLink(talk_id=70002, group_id=200100001, config_id=1002, next_talks=(70004,)),
            dm.RawTalkLink(talk_id=70003, group_id=200100001, config_id=1001),
            dm.RawTalkLink(talk_id=70004, group_id=200100001, config_id=1002),
            dm.RawTalkLink(talk_id=71001, group_id=200100001, config_id=2000),
        ),
    )
    tm_chs = {
        "10": "阿圆",
        "11": "角色甲",
        "12": "阿嘟",
        "20": "任务十",
        "21": "活动二〇四五",
        "22": "活动二〇四九",
        "23": "逸闻七十",
        "24": "花瓶摆设",
        "25": "花瓶说明",
        **{str(k): f"台词{k}" for k in range(1001, 1007)},
    }
    tm_en = {
        "10": "Tubby",
        "11": "Npc Alpha",
        "12": "Chubby",
        "20": "Quest 10",
        "21": "Event 2045",
        "22": "Event 2049",
        "23": "Anecdote 70",
        "24": "Vase Furnishing",
        "25": "Vase Desc",
        **{str(k): f"Line {k}" for k in range(1001, 1007)},
    }
    built = _build(raw, tm_chs, tm_en, doc_keys=list(range(1001, 1007)))
    colls = {c.collection_id: c for c in built.collections}

    assert [c.collection_id for c in built.conversations if c.talk_id == 100] == ["anecdote:70"]
    assert len({c.conv_key for c in built.conversations}) == len(built.conversations)

    assert [c.collection_id for c in built.conversations if c.talk_id == 200] == [
        "activity_talk:2045"
    ]
    assert [c.collection_id for c in built.conversations if c.talk_id == 300] == [
        "homeworld:furniture:373175"
    ]
    furn_coll = colls["homeworld:furniture:373175"]
    assert (furn_coll.sort_order, furn_coll.source_id, furn_coll.title_en, furn_coll.desc_en) == (
        1_373_175,
        373175,
        "Vase Furnishing",
        "Vase Desc",
    )

    assert all(not cid.startswith("homeworld:spirit:") for cid in colls)
    gadget_convs = [c for c in built.conversations if c.collection_id == "talk_type:GADGET"]
    assert {c.talk_id for c in gadget_convs} == {70001, 70002, 70003, 70004, 71001}
    gadget_by_tid = {c.talk_id: c for c in gadget_convs}
    assert gadget_by_tid[70001].origin_label_en == "Tubby"
    assert gadget_by_tid[71001].origin_label_en == "Chubby"


def test_phase2_3d_modes_quest_reactive_blossom_npc_other_and_pools() -> None:
    npcs = {
        9047: dm.RawNpc(id=9047, name_hash=10, is_daily=False),
        9500: dm.RawNpc(id=9500, name_hash=11, is_daily=False),
        1417: dm.RawNpc(id=1417, name_hash=12, is_daily=True),
        2001: dm.RawNpc(id=2001, name_hash=13, is_daily=False),
        3159: dm.RawNpc(
            id=3159, name_hash=14, json_name="ReadableNPC_Ioroi", invisiable=False, is_daily=True
        ),
        4001: dm.RawNpc(
            id=4001, name_hash=15, json_name="Npc_Statue", invisiable=True, is_daily=True
        ),
        4002: dm.RawNpc(
            id=4002, name_hash=16, json_name="ReadableNPC_Board", invisiable=True, is_daily=True
        ),
        4003: dm.RawNpc(
            id=4003, name_hash=17, json_name="ReadableNPC_Note", invisiable=True, is_daily=False
        ),
    }
    quests = {
        100: dm.RawQuest(id=100, quest_type="WQ", title_hash=30),
        200: dm.RawQuest(id=200, quest_type="WQ", title_hash=31),
        300: dm.RawQuest(id=300, quest_type="WQ", title_hash=32),
    }
    quest_bins = {
        100: dm.RawQuestBinOutput(id=100, subquests=(dm.RawSubquest(sub_id=10001, order=1),)),
        200: dm.RawQuestBinOutput(id=200),
        300: dm.RawQuestBinOutput(id=300),
    }
    raw = dm.RawDialogueSnapshot(
        version="7.3",
        npcs=npcs,
        gadgets={88001: dm.RawGadget(id=88001, name_hash=40)},
        quests=quests,
        quest_binoutputs=quest_bins,
        homeworld_npcs={9047: dm.RawHomeWorldNpc(npc_id=9047, avatar_id=10000047)},
        homeworld_events=(
            dm.RawHomeWorldEvent(
                event_id=1,
                event_type="HOME_AVATAR_REWARD_EVENT",
                avatar_id=10000047,
                furniture_suit_id=501,
                talk_id=904701,
            ),
        ),
        furniture_suites={501: dm.RawFurnitureSuite(suite_id=501, name_hash=35)},
        ordinary_talks=(
            _talk(904701, "Npc/904701.json", [_node(1001, 1001, role_id="9047")]),
            _talk(950001, "Npc/950001.json", [_node(1002, 1002, role_id="9500")]),
            _talk(950002, "Npc/950002.json", [_node(1003, 1003, role_id="9500")]),
            _talk(950003, "Npc/950003.json", [_node(1004, 1004, role_id="9500")]),
            _talk(141701, "Npc/141701.json", [_node(1005, 1005, role_id="1417")]),
            _talk(141702, "Npc/141702.json", [_node(1006, 1006, role_id="1417")]),
            _talk(141703, "Npc/141703.json", [_node(1007, 1007, role_id="1417")]),
            _talk(141704, "Npc/141704.json", [_node(1008, 1008, role_id="1417")]),
            _talk(
                141705,
                "Blossom/141705.json",
                [_node(1009, 1009, role_id="1417")],
                talk_type="BLOSSOM",
            ),
            _talk(1417, "NpcOther/1417.json", [_node(1010, 1010, role_id="1417")]),
            _talk(200101, "Npc/200101.json", [_node(1011, 1011, role_id="2001")]),
            _talk(200102, "Npc/200102.json", [_node(1012, 1012, role_id="2001")]),
            _talk(200103, "Npc/200103.json", [_node(1013, 1013, role_id="2001")]),
            _talk(315901, "Npc/315901.json", [_node(1014, 1014, role_id="3159")]),
            _talk(400101, "Npc/400101.json", [_node(1015, 1015, role_id="4001")]),
            _talk(400201, "Npc/400201.json", [_node(1016, 1016, role_id="4002")]),
            _talk(400301, "Npc/400301.json", [_node(1017, 1017, role_id="4003")]),
            _talk(
                500101,
                "Gadget/500101.json",
                [_node(1018, 1018, role_id="88001", role_type="TALK_ROLE_GADGET")],
                talk_type="GADGET",
            ),
            _talk(
                500201,
                "Gadget/500201.json",
                [
                    _node(
                        1019, 1019, role_id="88001", role_type="TALK_ROLE_GADGET", role_name_hash=41
                    )
                ],
                talk_type="GADGET",
            ),
        ),
        npc_group_links=(
            dm.RawTalkLink(talk_id=904701, target_id=9047),
            dm.RawTalkLink(talk_id=950001, target_id=9500, next_talks=(950002, 950003)),
            dm.RawTalkLink(
                talk_id=950002,
                target_id=9500,
                begin_conds=(dm.RawBeginCond(type="QUEST_COND_ROLE_COMBAT_OPEN"),),
            ),
            dm.RawTalkLink(talk_id=950003, target_id=9500),
            dm.RawTalkLink(talk_id=141701, target_id=1417, next_talks=(141702, 141704)),
            dm.RawTalkLink(
                talk_id=141702,
                target_id=1417,
                perform_cfg="QuestDialogue/GCG/GCG_Wagner",
                next_talks=(141703,),
            ),
            dm.RawTalkLink(talk_id=141703, target_id=1417),
            dm.RawTalkLink(
                talk_id=141704,
                target_id=1417,
                begin_conds=(dm.RawBeginCond(type="QUEST_COND_STATE_EQUAL", param=("300", "3")),),
            ),
            dm.RawTalkLink(
                talk_id=200101,
                target_id=2001,
                perform_cfg="QuestDialogue/WQ/Test_200/Q200",
                begin_conds=(
                    dm.RawBeginCond(type="QUEST_COND_STATE_EQUAL", param=("10001", "2")),
                    dm.RawBeginCond(type="QUEST_COND_STATE_EQUAL", param=("300", "3")),
                ),
            ),
            dm.RawTalkLink(
                talk_id=200102,
                target_id=2001,
                perform_cfg="QuestDialogue/WQ/Test_200/Q200",
                begin_conds=(dm.RawBeginCond(type="QUEST_COND_STATE_EQUAL", param=("300", "3")),),
            ),
            dm.RawTalkLink(
                talk_id=200103,
                target_id=2001,
                begin_conds=(
                    dm.RawBeginCond(type="QUEST_COND_STATE_EQUAL", param=("100", "3")),
                    dm.RawBeginCond(type="QUEST_COND_STATE_EQUAL", param=("300", "3")),
                ),
            ),
            dm.RawTalkLink(talk_id=315901, target_id=3159),
            dm.RawTalkLink(talk_id=400101, target_id=4001),
            dm.RawTalkLink(talk_id=400201, target_id=4002),
            dm.RawTalkLink(talk_id=400301, target_id=4003),
        ),
        blossom_group_links=(dm.RawTalkLink(talk_id=141705, npc_ids=(1005, 1417)),),
        gadget_group_links=(
            dm.RawTalkLink(talk_id=500101, group_id=133000123, config_id=1),
            dm.RawTalkLink(talk_id=500201, group_id=133800456, config_id=2),
        ),
    )
    tm_chs = {
        "10": "枫原万叶",
        "11": "小狼",
        "12": "瓦格纳",
        "13": "任务专属角色",
        "14": "五百藏",
        "15": "七天神像",
        "16": "城门告示牌",
        "17": "残破笔记",
        "30": "任务百",
        "31": "任务二百",
        "32": "任务三百",
        "35": "樱花庭院",
        "40": "蒙德机关物件",
        "41": "至冬石碑",
        **{str(k): f"台词{k}" for k in range(1001, 1020)},
    }
    tm_en = {
        "10": "Kaedehara Kazuha",
        "11": "Wolfy",
        "12": "Wagner",
        "13": "Quest-Only NPC",
        "14": "Ioroi",
        "15": "Statue of The Seven",
        "16": "Gate Bulletin Board",
        "17": "Torn Note",
        "30": "Quest 100",
        "31": "Quest 200",
        "32": "Quest 300",
        "35": "Sakura Courtyard",
        "40": "Mondstadt Gadget",
        "41": "Snezhnaya Stele",
        **{str(k): f"Line {k}" for k in range(1001, 1020)},
    }
    built = _build(raw, tm_chs, tm_en, doc_keys=list(range(1001, 1020)))
    by_tid = {c.talk_id: c for c in built.conversations if c.talk_id is not None}
    colls = {c.collection_id: c for c in built.collections}

    assert by_tid[904701].collection_id == "homeworld:9047"
    assert by_tid[904701].origin_kind == "gift_set"
    assert (by_tid[904701].origin_label_chs, by_tid[904701].origin_label_en) == (
        "樱花庭院",
        "Sakura Courtyard",
    )

    assert colls["role_combat:9500"].sort_order == 0
    assert {by_tid[t].collection_id for t in (950001, 950002, 950003)} == {"role_combat:9500"}

    assert {by_tid[t].collection_id for t in (141702, 141703)} == {"gcg:1417"}
    assert {by_tid[t].collection_id for t in (141701, 141704, 141705, 1417)} == {"npc:1417"}
    assert not hasattr(by_tid[141701], "next_talk_ids_json")
    assert by_tid[141705].origin_kind == "blossom"
    assert by_tid[1417].origin_kind == "npc_other"
    assert [b.kind for b in bm.decode_condition_badges(by_tid[141704].conds_json)] == [
        "quest_complete"
    ]

    assert (
        by_tid[200101].collection_id,
        by_tid[200101].subquest_id,
        by_tid[200101].origin_kind,
    ) == ("quest:100", 10001, "quest_optional")
    assert (
        by_tid[200102].collection_id,
        by_tid[200102].subquest_id,
        by_tid[200102].origin_kind,
    ) == ("quest:200", None, "quest_optional")
    assert (
        by_tid[200103].collection_id,
        by_tid[200103].subquest_id,
        by_tid[200103].origin_kind,
    ) == ("quest:300", None, "quest_followup")

    assert by_tid[315901].collection_id == "npc:3159"
    assert by_tid[400101].collection_id == "talk_type:FREE"
    assert by_tid[400101].origin_label_en == "Statue of The Seven"
    assert by_tid[400201].collection_id == "talk_type:FREE"
    assert by_tid[400201].origin_label_en == "Gate Bulletin Board"
    assert by_tid[400301].collection_id == "talk_type:FREE"
    assert by_tid[400301].origin_label_en == "Torn Note"

    assert by_tid[500101].collection_id == "talk_type:GADGET"
    assert by_tid[500101].origin_label_en == "Mondstadt Gadget"
    assert by_tid[500201].collection_id == "talk_type:GADGET"
    assert by_tid[500201].origin_label_en == "Snezhnaya Stele"

    assert all(not cid.startswith("interactable:") for cid in colls)
    for retired in ("talk_type:BLOSSOM", "talk_type:SCENERY"):
        assert retired not in colls


def test_phase2_3e_condition_badges_and_group_ordering() -> None:
    npcs = {1001: dm.RawNpc(id=1001, name_hash=10, is_daily=True)}
    avatars = {10000047: dm.RawAvatar(id=10000047, name_hash=11)}
    quests = {
        10: dm.RawQuest(id=10, quest_type="WQ", title_hash=20),
        20: dm.RawQuest(id=20, quest_type="WQ", title_hash=21),
        30: dm.RawQuest(id=30, quest_type="WQ", title_hash=None),
    }
    raw = dm.RawDialogueSnapshot(
        version="7.3",
        npcs=npcs,
        avatars=avatars,
        quests=quests,
        ordinary_talks=(
            _talk(100, "Npc/100.json", [_node(1001, 1001)]),
            _talk(101, "Npc/101.json", [_node(1002, 1002)]),
            _talk(102, "Npc/102.json", [_node(1003, 1003)]),
            _talk(103, "Npc/103.json", [_node(1004, 1004)]),
            _talk(1001, "NpcOther/1001.json", [_node(1005, 1005)]),
        ),
        npc_group_links=(
            dm.RawTalkLink(
                talk_id=100,
                target_id=1001,
                next_talks=(102,),
                begin_conds=(
                    dm.RawBeginCond(type="QUEST_COND_AVATAR_FETTER_GT", param=("10000047", "3")),
                    dm.RawBeginCond(type="QUEST_COND_AVATAR_FETTER_GT", param=("10000047", "6")),
                    dm.RawBeginCond(type="QUEST_COND_AVATAR_FETTER_EQ", param=("10000047", "5")),
                    dm.RawBeginCond(type="QUEST_COND_IS_DAYTIME", param=("1",)),
                    dm.RawBeginCond(type="QUEST_COND_IS_DAYTIME", param=("0",)),
                    dm.RawBeginCond(type="QUEST_COND_STATE_EQUAL", param=("10", "3")),
                    dm.RawBeginCond(type="QUEST_COND_STATE_EQUAL", param=("20", "2")),
                    dm.RawBeginCond(type="QUEST_COND_STATE_EQUAL", param=("30", "3")),
                    dm.RawBeginCond(type="QUEST_COND_PLAYER_CURRENT_AVATAR", param=("10000047",)),
                    dm.RawBeginCond(
                        type="QUEST_COND_PLAYER_TEAM_CONTAINS_AVATAR", param=("0", "2201")
                    ),
                    dm.RawBeginCond(type="QUEST_COND_QUEST_GLOBAL_VAR_EQUAL", param=("1", "2")),
                ),
            ),
            dm.RawTalkLink(talk_id=101, target_id=1001),
            dm.RawTalkLink(talk_id=102, target_id=1001, next_talks=(100,)),
            dm.RawTalkLink(
                talk_id=103,
                target_id=1001,
                begin_cond_comb="LOGIC_NOT",
                begin_conds=(dm.RawBeginCond(type="QUEST_COND_STATE_EQUAL", param=("10", "3")),),
            ),
        ),
    )
    tm_chs = {
        "10": "测试NPC",
        "11": "枫原万叶",
        "20": "前置任务",
        "21": "进行任务",
        **{str(k): f"句{k}" for k in range(1001, 1006)},
    }
    tm_en = {
        "10": "Test NPC",
        "11": "Kaedehara Kazuha",
        "20": "Prereq Quest",
        "21": "Active Quest",
        **{str(k): f"Line {k}" for k in range(1001, 1006)},
    }
    built = _build(raw, tm_chs, tm_en, doc_keys=list(range(1001, 1006)))
    npc_convs = [c for c in built.conversations if c.collection_id == "npc:1001"]
    assert [c.talk_id for c in npc_convs] == [101, 103, 100, 102, 1001]

    by_tid = {c.talk_id: c for c in npc_convs}
    badges = bm.decode_condition_badges(by_tid[100].conds_json)
    assert badges == (
        bm.StoredConditionBadge(kind="quest_complete", quest_id=10),
        bm.StoredConditionBadge(kind="quest_active", quest_id=20),
        bm.StoredConditionBadge(kind="fetter_level", level=4),
        bm.StoredConditionBadge(kind="fetter_level", level=5),
        bm.StoredConditionBadge(kind="fetter_level", level=7),
        bm.StoredConditionBadge(kind="active_avatar"),
        bm.StoredConditionBadge(
            kind="active_avatar", label_chs="枫原万叶", label_en="Kaedehara Kazuha"
        ),
        bm.StoredConditionBadge(kind="time_day"),
        bm.StoredConditionBadge(kind="time_night"),
    )
    assert by_tid[103].conds_json == ""

    ordered_keys = ordering.order_group_conversations(
        [
            ordering.GroupConversationInput(conv_key="c_other", talk_id=1, origin_kind="npc_other"),
            ordering.GroupConversationInput(conv_key="c_root", talk_id=10, next_talk_ids=(30,)),
            ordering.GroupConversationInput(conv_key="c_mid", talk_id=20),
            ordering.GroupConversationInput(conv_key="c_child", talk_id=30),
            ordering.GroupConversationInput(conv_key="c_gift", talk_id=2, origin_kind="gift_set"),
            ordering.GroupConversationInput(conv_key="c_blos", talk_id=3, origin_kind="blossom"),
        ]
    )
    assert ordered_keys == ["c_root", "c_child", "c_mid", "c_gift", "c_blos", "c_other"]


def test_phase2_sqlite_writer_cross_channel_metadata_and_redacted_speakers(tmp_path: Path) -> None:
    v73, v7350 = encode_version("7.3"), encode_version("7.3.50")
    versions = [
        bm.VersionRow(
            code=v73,
            label="7.3",
            channel="REL",
            seq_idx=0,
            has_textmap=True,
            has_readable=False,
            has_subtitle=False,
        ),
        bm.VersionRow(
            code=v7350,
            label="7.3.50",
            channel="BETA",
            seq_idx=1,
            has_textmap=True,
            has_readable=False,
            has_subtitle=False,
        ),
    ]
    dtexts = [
        bm.DistinctTextRow(
            doc_id=1,
            locale="CHS",
            text_source="TextMap",
            text="测试台词一",
            value_first_seen_code=v73,
            in_latest_rel=True,
            in_latest_beta=True,
            has_rel=True,
        ),
        bm.DistinctTextRow(
            doc_id=2,
            locale="EN",
            text_source="TextMap",
            text="Test line one",
            value_first_seen_code=v73,
            in_latest_rel=True,
            in_latest_beta=True,
            has_rel=True,
        ),
        bm.DistinctTextRow(
            doc_id=3,
            locale="CHS",
            text_source="TextMap",
            text="测试台词二",
            value_first_seen_code=v73,
            in_latest_rel=True,
            in_latest_beta=True,
            has_rel=True,
        ),
        bm.DistinctTextRow(
            doc_id=4,
            locale="EN",
            text_source="TextMap",
            text="Test line two",
            value_first_seen_code=v73,
            in_latest_rel=True,
            in_latest_beta=True,
            has_rel=True,
        ),
    ]
    trecords = [
        bm.TextRecordRow(
            doc_id=1,
            locale="CHS",
            text_source="TextMap",
            text_key="1001",
            pair_first_seen_code=v73,
            spans_rel="7.3",
            spans_all="7.3–7.3.50",
            in_latest_rel=True,
            in_latest_beta=True,
            has_rel=True,
        ),
        bm.TextRecordRow(
            doc_id=2,
            locale="EN",
            text_source="TextMap",
            text_key="1001",
            pair_first_seen_code=v73,
            spans_rel="7.3",
            spans_all="7.3–7.3.50",
            in_latest_rel=True,
            in_latest_beta=True,
            has_rel=True,
        ),
        bm.TextRecordRow(
            doc_id=3,
            locale="CHS",
            text_source="TextMap",
            text_key="1002",
            pair_first_seen_code=v73,
            spans_rel="7.3",
            spans_all="7.3–7.3.50",
            in_latest_rel=True,
            in_latest_beta=True,
            has_rel=True,
        ),
        bm.TextRecordRow(
            doc_id=4,
            locale="EN",
            text_source="TextMap",
            text_key="1002",
            pair_first_seen_code=v73,
            spans_rel="7.3",
            spans_all="7.3–7.3.50",
            in_latest_rel=True,
            in_latest_beta=True,
            has_rel=True,
        ),
    ]
    text_res = fx.make_text_pipeline_result(
        versions=versions,
        distinct_texts=dtexts,
        text_records=trecords,
        latest_rel_code=v73,
        latest_beta_code=v7350,
        previous_beta_base_code=v73,
    )
    tm_chs = {
        "10": "瓦格纳",
        "15": "派蒙",
        "20": "活动",
        "1001": "测试台词一",
        "1002": "测试台词二",
    }
    tm_en = {
        "10": "Wagner",
        "15": "Paimon",
        "20": "Event",
        "1001": "Test line one",
        "1002": "Test line two",
    }
    npcs = {
        1417: dm.RawNpc(id=1417, name_hash=10, is_daily=True),
        1005: dm.RawNpc(id=1005, name_hash=15),
    }
    rel_raw = dm.RawDialogueSnapshot(
        version="7.3",
        npcs=npcs,
        ordinary_talks=(
            _talk(100, "Npc/100.json", [_node(10001, 1001, role_id="1417")]),
            _talk(101, "Npc/101.json", [_node(10101, 1002, role_id="1417")]),
        ),
        npc_group_links=(
            dm.RawTalkLink(
                talk_id=100,
                target_id=1417,
                begin_conds=(dm.RawBeginCond(type="QUEST_COND_IS_DAYTIME", param=("1",)),),
            ),
            dm.RawTalkLink(talk_id=101, target_id=1417),
        ),
    )
    beta_raw = dm.RawDialogueSnapshot(
        version="7.3.50",
        npcs=npcs,
        activities={5365: dm.RawActivity(activity_id=5365, name_hash=20)},
        ordinary_talks=(
            _talk(100, "Npc/100.json", [_node(10001, 1001, role_id="1417")]),
            _talk(101, "Npc/101.json", [_node(10101, 1002, role_id="1417")]),
            _talk(
                536501,
                "Activity/536501.json",
                [_node(5365011, 999999, role_id="1005")],
                talk_type="ACTIVITY",
            ),
        ),
        npc_group_links=(
            dm.RawTalkLink(
                talk_id=100,
                target_id=1417,
                begin_conds=(dm.RawBeginCond(type="QUEST_COND_IS_DAYTIME", param=("0",)),),
            ),
            dm.RawTalkLink(talk_id=101, target_id=1417),
        ),
        activity_group_links=(dm.RawTalkLink(talk_id=536501, target_id=5365, npc_ids=(1417,)),),
    )
    doc_chs = {"1001": 1, "1002": 3}
    doc_en = {"1001": 2, "1002": 4}
    rel_built = asm.build_dialogue_snapshot(
        rel_raw,
        doc_id_by_key_chs=doc_chs,
        doc_id_by_key_en=doc_en,
        raw_textmap_chs=tm_chs,
        raw_textmap_en=tm_en,
    )
    beta_prov = dm.BetaProvenance(
        beta_only_talk_ids=frozenset({536501}),
        beta_only_node_ids=frozenset({5365011}),
    )
    beta_built = asm.build_dialogue_snapshot(
        beta_raw,
        doc_id_by_key_chs=doc_chs,
        doc_id_by_key_en=doc_en,
        raw_textmap_chs=tm_chs,
        raw_textmap_en=tm_en,
        beta_provenance=beta_prov,
    )

    out_dir = tmp_path / "phase2_sqlite_bundle"
    build_bundle_from_pipeline_result(
        text_res,
        out_dir,
        dialogue={"REL": rel_built, "BETA": beta_built},
        heap_size=15_000_000,
        num_threads=1,
    )
    conn = sqlite3.connect(out_dir / bm.SQLITE_FILENAME)
    try:
        rows_100 = conn.execute(
            "SELECT in_rel, in_beta, conds_json FROM conversations "
            "WHERE talk_id = 100 ORDER BY in_rel DESC"
        ).fetchall()
        assert len(rows_100) == 2
        assert (rows_100[0][0], rows_100[0][1]) == (1, 0)
        assert (rows_100[1][0], rows_100[1][1]) == (0, 1)
        assert bm.decode_condition_badges(rows_100[0][2])[0].kind == "time_day"
        assert bm.decode_condition_badges(rows_100[1][2])[0].kind == "time_night"

        rows_101 = conn.execute(
            "SELECT in_rel, in_beta FROM conversations WHERE talk_id = 101"
        ).fetchall()
        assert rows_101 == [(1, 1)]

        rt_rows = conn.execute(
            "SELECT talk_id, has_unredacted_speakers, metadata_speakers_chs_json, "
            "metadata_speakers_en_json FROM redacted_talks "
            "WHERE collection_id = 'activity_talk:5365'"
        ).fetchall()
        assert rt_rows == [(536501, 0, '["瓦格纳"]', '["Wagner"]')]
    finally:
        conn.close()


def test_phase2b_activity_daily_npc_and_gadget_signal_routing() -> None:
    npcs = {
        30930: dm.RawNpc(id=30930, name_hash=10, is_daily=True, is_activity_daily_npc=True),
        1417: dm.RawNpc(id=1417, name_hash=11, is_daily=True, is_activity_daily_npc=False),
        4001: dm.RawNpc(
            id=4001, name_hash=12, invisiable=True, is_daily=True, is_activity_daily_npc=False
        ),
    }
    quests = {
        40231: dm.RawQuest(id=40231, quest_type="EQ", title_hash=20, activity_id=2046),
        40232: dm.RawQuest(id=40232, quest_type="WQ", title_hash=21),
        40233: dm.RawQuest(id=40233, quest_type="IQ", title_hash=22),
    }
    quest_bins = {
        40231: dm.RawQuestBinOutput(id=40231, subquests=(dm.RawSubquest(sub_id=4023101, order=1),)),
        40232: dm.RawQuestBinOutput(id=40232, subquests=(dm.RawSubquest(sub_id=4023201, order=1),)),
        40233: dm.RawQuestBinOutput(id=40233),
    }
    raw = dm.RawDialogueSnapshot(
        version="7.3",
        npcs=npcs,
        gadgets={7001: dm.RawGadget(id=7001, name_hash=13)},
        quests=quests,
        activities={2046: dm.RawActivity(activity_id=2046, name_hash=25)},
        quest_binoutputs=quest_bins,
        ordinary_talks=(
            _talk(4023151, "Npc/4023151.json", [_node(1001, 1001, role_id="30930")]),
            _talk(4023152, "Npc/4023152.json", [_node(1002, 1002, role_id="30930")]),
            _talk(4023153, "Npc/4023153.json", [_node(1003, 1003, role_id="30930")]),
            _talk(4023154, "Npc/4023154.json", [_node(1004, 1004, role_id="30930")]),
            _talk(141711, "Npc/141711.json", [_node(1005, 1005, role_id="1417")]),
            _talk(141712, "Npc/141712.json", [_node(1006, 1006, role_id="1417")]),
            _talk(141713, "Npc/141713.json", [_node(1007, 1007, role_id="1417")]),
            _talk(400111, "Npc/400111.json", [_node(1008, 1008, role_id="4001")]),
            _talk(400112, "Npc/400112.json", [_node(1009, 1009, role_id="4001")]),
            _talk(400113, "Npc/400113.json", [_node(1010, 1010, role_id="4001")]),
            _talk(
                600101,
                "Gadget/600101.json",
                [_node(1011, 1011, role_id="7001", role_type="TALK_ROLE_GADGET")],
                talk_type="GADGET",
            ),
            _talk(
                600102,
                "Gadget/600102.json",
                [_node(1012, 1012, role_id="7001", role_type="TALK_ROLE_GADGET")],
                talk_type="GADGET",
            ),
            _talk(
                600103,
                "Gadget/600103.json",
                [_node(1013, 1013, role_id="7001", role_type="TALK_ROLE_GADGET")],
                talk_type="GADGET",
            ),
            _talk(
                600104,
                "Gadget/600104.json",
                [_node(1014, 1014, role_id="7001", role_type="TALK_ROLE_GADGET")],
                talk_type="GADGET",
            ),
            _talk(
                6863205,
                "Gadget/6863205.json",
                [_node(1015, 1015, role_id="7001", role_type="TALK_ROLE_GADGET")],
                talk_type="OTHER",
            ),
        ),
        npc_group_links=(
            dm.RawTalkLink(
                talk_id=4023151,
                target_id=30930,
                perform_cfg="QuestDialogue/EQ/V6.4Bubble_40231/Q4023151",
            ),
            dm.RawTalkLink(
                talk_id=4023152,
                target_id=30930,
                begin_conds=(
                    dm.RawBeginCond(type="QUEST_COND_ACTIVITY_CLIENT_COND", param=("2046",)),
                ),
            ),
            dm.RawTalkLink(
                talk_id=4023153,
                target_id=30930,
                begin_conds=(
                    dm.RawBeginCond(type="QUEST_COND_STATE_EQUAL", param=("4023101", "2")),
                ),
            ),
            dm.RawTalkLink(
                talk_id=4023154,
                target_id=30930,
                begin_conds=(dm.RawBeginCond(type="QUEST_COND_STATE_EQUAL", param=("40232", "3")),),
            ),
            dm.RawTalkLink(
                talk_id=141711,
                target_id=1417,
                perform_cfg="QuestDialogue/EQ/Ev_40231/Q141711",
            ),
            dm.RawTalkLink(
                talk_id=141712,
                target_id=1417,
                perform_cfg="QuestDialogue/IQ/Daily_40233/Q141712",
            ),
            dm.RawTalkLink(talk_id=141713, target_id=1417),
            dm.RawTalkLink(
                talk_id=400111,
                target_id=4001,
                begin_conds=(
                    dm.RawBeginCond(type="QUEST_COND_ACTIVITY_CLIENT_COND", param=("2046",)),
                ),
            ),
            dm.RawTalkLink(
                talk_id=400112,
                target_id=4001,
                begin_conds=(
                    dm.RawBeginCond(type="QUEST_COND_STATE_EQUAL", param=("4023201", "2")),
                ),
            ),
            dm.RawTalkLink(talk_id=400113, target_id=4001),
        ),
        gadget_group_links=(
            dm.RawTalkLink(
                talk_id=600101,
                group_id=133000100,
                config_id=1,
                begin_conds=(
                    dm.RawBeginCond(type="QUEST_COND_ACTIVITY_CLIENT_COND", param=("2046",)),
                ),
            ),
            dm.RawTalkLink(
                talk_id=600102,
                group_id=133000100,
                config_id=2,
                perform_cfg="QuestDialogue/WQ/Test_40232/Q600102",
            ),
            dm.RawTalkLink(
                talk_id=600103,
                group_id=133000100,
                config_id=3,
                begin_conds=(
                    dm.RawBeginCond(type="QUEST_COND_STATE_EQUAL", param=("4023201", "2")),
                ),
            ),
            dm.RawTalkLink(talk_id=600104, group_id=133000100, config_id=4),
        ),
    )
    tm_chs = {
        "10": "雷泽",
        "11": "瓦格纳",
        "12": "告示牌",
        "13": "机关物件",
        "20": "活动任务",
        "21": "世界任务",
        "22": "委托任务",
        "25": "风花节",
        **{str(k): f"台词{k}" for k in range(1001, 1016)},
    }
    tm_en = {
        "10": "Razor",
        "11": "Wagner",
        "12": "Bulletin Board",
        "13": "Mechanism",
        "20": "Event Quest",
        "21": "World Quest",
        "22": "Commission",
        "25": "Windblume",
        **{str(k): f"Line {k}" for k in range(1001, 1016)},
    }
    built = _build(raw, tm_chs, tm_en, doc_keys=list(range(1001, 1016)))
    by_tid = {c.talk_id: c for c in built.conversations if c.talk_id is not None}
    colls = {c.collection_id: c for c in built.collections}

    assert "npc:30930" not in colls
    assert by_tid[4023151].collection_id == "activity_talk:2046"
    assert by_tid[4023152].collection_id == "activity_talk:2046"
    assert by_tid[4023153].collection_id == "activity_talk:2046"
    assert by_tid[4023154].collection_id == "quest:40232"
    assert by_tid[4023154].origin_kind == "quest_optional"

    assert by_tid[141711].collection_id == "activity_talk:2046"
    assert by_tid[141712].collection_id == "quest:40233"
    assert by_tid[141712].origin_kind == "quest_optional"
    assert by_tid[141713].collection_id == "npc:1417"

    assert by_tid[400111].collection_id == "activity_talk:2046"
    assert (by_tid[400112].collection_id, by_tid[400112].subquest_id) == ("quest:40232", 4023201)
    assert by_tid[400113].collection_id == "talk_type:FREE"
    assert by_tid[400113].origin_label_en == "Bulletin Board"

    assert by_tid[600101].collection_id == "activity_talk:2046"
    assert by_tid[600102].collection_id == "quest:40232"
    assert (by_tid[600103].collection_id, by_tid[600103].subquest_id) == ("quest:40232", 4023201)
    assert by_tid[600104].collection_id == "talk_type:GADGET"
    assert by_tid[600104].origin_label_en == "Mechanism"
    assert by_tid[6863205].collection_id == "talk_type:GADGET"
    assert "talk_type:OTHER" not in colls


def test_phase2b_cutscene_recovery_and_subset_dedup() -> None:
    npcs = {101: dm.RawNpc(id=101, name_hash=10)}
    quests = {
        3000: dm.RawQuest(id=3000, quest_type="AQ", title_hash=20),
        4022: dm.RawQuest(id=4022, quest_type="LQ", title_hash=21),
        8012: dm.RawQuest(id=8012, quest_type="WQ", title_hash=22),
        8021: dm.RawQuest(id=8021, quest_type="WQ", title_hash=23),
    }
    quest_bins = {
        3000: dm.RawQuestBinOutput(
            id=3000,
            subquests=(dm.RawSubquest(sub_id=300008, order=1),),
            talks=(dm.RawQuestTalkLink(talk_id=300001),),
        ),
        4022: dm.RawQuestBinOutput(
            id=4022,
            subquests=(dm.RawSubquest(sub_id=40220201, order=1),),
            talks=(dm.RawQuestTalkLink(talk_id=402201),),
        ),
        8012: dm.RawQuestBinOutput(
            id=8012,
            subquests=(dm.RawSubquest(sub_id=801201, order=1),),
            talks=(dm.RawQuestTalkLink(talk_id=801201),),
        ),
        8021: dm.RawQuestBinOutput(id=8021, subquests=(dm.RawSubquest(sub_id=802109, order=1),)),
    }
    raw = dm.RawDialogueSnapshot(
        version="7.3",
        npcs=npcs,
        quests=quests,
        quest_binoutputs=quest_bins,
        codex_quests={
            8012: dm.RawCodexQuest(
                quest_id=8012,
                subquests=(
                    dm.RawCodexSubquest(
                        items=(
                            dm.RawCodexItem(
                                item_id=1, dialogs=(dm.RawCodexDialog(sound_id=80121001),)
                            ),
                        )
                    ),
                ),
            )
        },
        ordinary_talks=(
            _talk(300001, "Quest/300001.json", [_node(30000101, 1001, role_id="101")]),
            _talk(402201, "Quest/402201.json", [_node(40220101, 1002, role_id="101")]),
            _talk(
                801201,
                "Quest/801201.json",
                [_node(80120101, 1003, role_id="101"), _node(80120102, 1004, role_id="101")],
            ),
            _talk(
                801210,
                "Cutscene/801210.json",
                [_node(80121001, 1005, role_id="101")],
            ),
            _talk(
                801299,
                "Cutscene/801299.json",
                [_node(80120101, 1003, role_id="101")],
            ),
            _talk(
                40220201,
                "Cutscene/40220201.json",
                [_node(4022020101, 1006, role_id="101")],
            ),
            _talk(
                30000801,
                "Cutscene/30000801.json",
                [_node(3000080101, 1007, role_id="101")],
            ),
            _talk(
                80210901,
                "Cutscene/80210901.json",
                [_node(8021090101, 1008, role_id="101")],
            ),
            _talk(
                402299,
                "Cutscene/402299.json",
                [_node(40220101, 1002, role_id="101"), _node(40229901, 1009, role_id="101")],
            ),
        ),
    )
    tm_chs = {
        "10": "角色",
        "20": "主线三千",
        "21": "传说四零二二",
        "22": "世界八零一二",
        "23": "世界八零二一",
        **{str(k): f"台词{k}" for k in range(1001, 1010)},
    }
    tm_en = {
        "10": "Speaker",
        "20": "Quest 3000",
        "21": "Quest 4022",
        "22": "Quest 8012",
        "23": "Quest 8021",
        **{str(k): f"Line {k}" for k in range(1001, 1010)},
    }
    built = _build(raw, tm_chs, tm_en, doc_keys=list(range(1001, 1010)))
    by_tid = {c.talk_id: c for c in built.conversations if c.talk_id is not None}
    colls = {c.collection_id: c for c in built.collections}

    assert "talk_type:OTHER" not in colls
    assert 801299 not in by_tid
    assert by_tid[801210].collection_id == "quest:8012"
    assert (by_tid[40220201].collection_id, by_tid[40220201].subquest_id) == (
        "quest:4022",
        40220201,
    )
    assert (by_tid[30000801].collection_id, by_tid[30000801].subquest_id) == ("quest:3000", 300008)
    assert (by_tid[80210901].collection_id, by_tid[80210901].subquest_id) == ("quest:8021", 802109)
    assert by_tid[402299].collection_id == "quest:4022"


def test_phase2b_free_group_recovery_subset_dedup_and_beta_parity() -> None:
    npcs = {
        7135: dm.RawNpc(id=7135, name_hash=10, is_daily=True),
        1005: dm.RawNpc(id=1005, name_hash=11),
    }
    quests = {
        600: dm.RawQuest(id=600, quest_type="WQ", title_hash=20),
        7033: dm.RawQuest(id=7033, quest_type="WQ", title_hash=21),
        19104: dm.RawQuest(id=19104, quest_type="LQ", title_hash=22),
        2012: dm.RawQuest(id=2012, quest_type="WQ", title_hash=23),
    }
    quest_bins = {
        600: dm.RawQuestBinOutput(
            id=600,
            subquests=(dm.RawSubquest(sub_id=60001, order=1),),
            talks=(dm.RawQuestTalkLink(talk_id=60005),),
        ),
        7033: dm.RawQuestBinOutput(
            id=7033,
            subquests=(dm.RawSubquest(sub_id=703301, order=1),),
        ),
        19104: dm.RawQuestBinOutput(
            id=19104,
            subquests=(dm.RawSubquest(sub_id=1910401, order=1),),
            talks=(
                dm.RawQuestTalkLink(talk_id=1910401),
                dm.RawQuestTalkLink(talk_id=1910402),
            ),
        ),
        2012: dm.RawQuestBinOutput(
            id=2012,
            subquests=(dm.RawSubquest(sub_id=201201, order=1),),
        ),
    }
    raw = dm.RawDialogueSnapshot(
        version="7.3.50",
        npcs=npcs,
        quests=quests,
        activities={5365: dm.RawActivity(activity_id=5365, name_hash=25)},
        quest_binoutputs=quest_bins,
        codex_quests={
            7033: dm.RawCodexQuest(
                quest_id=7033,
                subquests=(
                    dm.RawCodexSubquest(
                        items=(
                            dm.RawCodexItem(
                                item_id=1, dialogs=(dm.RawCodexDialog(sound_id=70330101),)
                            ),
                        )
                    ),
                ),
            )
        },
        ordinary_talks=(
            _talk(1910401, "Quest/1910401.json", [_node(191040101, 1001, role_id="1005")]),
            _talk(1910402, "Quest/1910402.json", [_node(191040201, 1002, role_id="1005")]),
            _talk(
                1910412,
                "FreeGroup/1910412.json",
                [
                    _node(191040101, 1001, role_id="1005"),
                    _node(191040201, 1002, role_id="1005"),
                ],
                talk_type="FREE",
            ),
            _talk(
                703399,
                "FreeGroup/703399.json",
                [_node(70330101, 1003, role_id="1005")],
                talk_type="FREE",
            ),
            _talk(
                60005,
                "FreeGroup/60005.json",
                [
                    _node(6000101, 1004, role_id="1005", next_dialogs=(6000102,)),
                    _node(6000102, 1005, role_id="1005"),
                ],
                talk_type="FREE",
            ),
            _talk(
                536599,
                "FreeGroup/536599.json",
                [_node(53659901, 1006, role_id="1005")],
                talk_type="FREE",
            ),
            _talk(
                6713501,
                "FreeGroup/6713501.json",
                [_node(671350101, 1007, role_id="7135")],
                talk_type="FREE",
            ),
            _talk(
                201291,
                "FreeGroup/201291.json",
                [_node(20120101, 1008, role_id="1005")],
                talk_type="FREE",
            ),
            _talk(
                99,
                "FreeGroup/99.json",
                [_node(70330101, 1003, role_id="1005")],
                talk_type="FREE",
            ),
            _talk(
                703398,
                "FreeGroup/703398.json",
                [_node(70330199, 999901, role_id="1005")],
                talk_type="FREE",
            ),
            _talk(
                70330101,
                "Cutscene/70330101.json",
                [_node(7033010199, 999902, role_id="1005")],
            ),
        ),
        activity_group_links=(dm.RawTalkLink(talk_id=536599, target_id=5365, npc_ids=(7135,)),),
        npc_group_links=(dm.RawTalkLink(talk_id=6713501, target_id=7135),),
        talk_excel_links=(
            dm.RawTalkLink(
                talk_id=201291, target_id=2012, load_type="TALK_NORMAL_QUEST", npc_ids=(7135,)
            ),
            dm.RawTalkLink(
                talk_id=703398, target_id=5365, load_type="TALK_ACTIVITY", npc_ids=(7135,)
            ),
        ),
    )
    tm_chs = {
        "10": "常驻角色",
        "11": "派蒙",
        "20": "任务六百",
        "21": "任务七零三三",
        "22": "任务一九一零四",
        "23": "任务二零一二",
        "25": "风花节",
        **{str(k): f"台词{k}" for k in range(1001, 1009)},
    }
    tm_en = {
        "10": "Daily NPC",
        "11": "Paimon",
        "20": "Quest 600",
        "21": "Quest 7033",
        "22": "Quest 19104",
        "23": "Quest 2012",
        "25": "Windblume",
        **{str(k): f"Line {k}" for k in range(1001, 1009)},
    }
    prov = dm.BetaProvenance(
        beta_only_talk_ids=frozenset({703398, 70330101}),
        beta_only_node_ids=frozenset({70330199, 7033010199}),
    )
    built = _build(raw, tm_chs, tm_en, doc_keys=list(range(1001, 1009)), beta_provenance=prov)
    by_tid = {c.talk_id: c for c in built.conversations if c.talk_id is not None}
    rt_by_tid = {rt.talk_id: rt for rt in built.redacted_talks if rt.talk_id is not None}
    colls = {c.collection_id: c for c in built.collections}

    assert "talk_type:OTHER" not in colls
    assert 1910412 not in by_tid
    assert (by_tid[703399].collection_id, by_tid[703399].subquest_id) == ("quest:7033", 703301)
    assert (
        by_tid[60005].collection_id,
        by_tid[60005].subquest_id,
        by_tid[60005].has_dialog_chains,
    ) == ("quest:600", 60001, True)
    assert by_tid[536599].collection_id == "activity_talk:5365"
    assert by_tid[6713501].collection_id == "npc:7135"
    assert (by_tid[201291].collection_id, by_tid[201291].subquest_id) == ("quest:2012", 201201)
    assert by_tid[99].collection_id == "talk_type:NARRATOR"

    assert (rt_by_tid[703398].collection_id, rt_by_tid[703398].subquest_id) == (
        "quest:7033",
        703301,
    )
    assert rt_by_tid[703398].metadata_speakers_chs_json == ""
    assert rt_by_tid[703398].metadata_speakers_en_json == ""
    assert (rt_by_tid[70330101].collection_id, rt_by_tid[70330101].subquest_id) == (
        "quest:7033",
        703301,
    )
