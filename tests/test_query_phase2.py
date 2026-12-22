from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from homodgcat.bundle import models as bm
from homodgcat.bundle.manifest import build_manifest, compute_file_sha256, write_manifest
from homodgcat.core.tokenize import normalize_for_search
from homodgcat.core.version import encode_version
from homodgcat.pipeline.schema_sql import INDEXES_DDL, TABLES_DDL
from homodgcat.pipeline.tantivy_writer import build_tantivy_indexes
from homodgcat.query import (
    BundleSearcher,
    ConditionBadgeView,
    ConversationJumpTarget,
    FlatCollectionContent,
    QuestCollectionContent,
)


def build_phase2_query_bundle(bundle_dir: Path) -> tuple[Path, str]:
    bundle_dir.mkdir(parents=True, exist_ok=True)
    sqlite_path = bundle_dir / bm.SQLITE_FILENAME
    conn = sqlite3.connect(sqlite_path)
    try:
        for ddl in (*TABLES_DDL, *INDEXES_DDL):
            conn.execute(ddl)

        v72 = encode_version("7.2")
        v73 = encode_version("7.3")
        v7350 = encode_version("7.3.50")
        conn.executemany(
            "INSERT INTO versions VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (v72, "7.2", "REL", 0, 1, 0, 0),
                (v73, "7.3", "REL", 1, 1, 0, 0),
                (v7350, "7.3.50", "BETA", 2, 1, 0, 0),
            ],
        )

        long_chs = (
            "这是一段非常长的中文对话开场白，用来测试在三十六个字符之后是否会被正确截断并添加省略号"
        )
        long_en = (
            "This is a deliberately verbose English opening line used to verify truncation "
            "beyond forty-eight characters"
        )
        distinct_rows = [
            (1, 0, 0, "你好，旅行者。", "", v72, 1, 1, 1),
            (2, 1, 0, "Hello, Traveler.", "", v72, 1, 1, 1),
            (3, 0, 0, "关于锻造", "", v72, 1, 1, 1),
            (4, 1, 0, "About forging", "", v72, 1, 1, 1),
            (5, 0, 0, "你想打造什么武器？", "", v72, 1, 1, 1),
            (6, 1, 0, "What weapon would you like?", "", v72, 1, 1, 1),
            (7, 0, 0, f"换行\n   {long_chs}", "", v72, 1, 1, 1),
            (8, 1, 0, f"Line\n   {long_en}", "", v72, 1, 1, 1),
            (9, 0, 0, "旁白第一句", "", v73, 1, 1, 1),
            (10, 1, 0, "Narrator line one", "", v73, 1, 1, 1),
            (11, 0, 0, "旁白第二句", "", v73, 1, 1, 1),
            (12, 1, 0, "Narrator line two", "", v73, 1, 1, 1),
            (13, 0, 0, "欢迎来到尘歌壶！", "", v73, 1, 1, 1),
            (14, 1, 0, "Welcome to the Serenitea Pot!", "", v73, 1, 1, 1),
            (15, 0, 0, "七天神像散发出温和的光芒。", "", v72, 1, 1, 1),
            (16, 1, 0, "The Statue of The Seven emits a gentle glow.", "", v72, 1, 1, 1),
            (17, 0, 0, "   ", "", v72, 1, 1, 1),
            (18, 1, 0, "   ", "", v72, 1, 1, 1),
        ]
        conn.executemany(
            "INSERT INTO distinct_texts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            distinct_rows,
        )

        conn.execute("INSERT INTO talk_role_types VALUES (1, 'TALK_ROLE_NPC')")
        conn.execute("INSERT INTO talk_role_types VALUES (2, 'TALK_ROLE_PLAYER')")

        speakers = [
            (1, "瓦格纳", "Wagner"),
            (2, "阿圆", "Tubby"),
            (3, "迪奥娜", "Diona"),
        ]
        for sid, chs, en in speakers:
            conn.execute(
                "INSERT INTO speakers "
                "(speaker_id, name_chs, name_en, name_chs_norm, name_en_norm, "
                "in_rel, in_beta, line_count_rel, line_count_beta) "
                "VALUES (?, ?, ?, ?, ?, 1, 1, 5, 5)",
                (sid, chs, en, normalize_for_search(chs), normalize_for_search(en)),
            )

        conn.execute(
            "INSERT INTO activities VALUES ('REL', 5365, '风花节', 'Windblume', ?, ?, 0)",
            (normalize_for_search("风花节"), normalize_for_search("Windblume")),
        )
        conn.execute(
            "INSERT INTO activities VALUES ('BETA', 5365, '风花节', 'Windblume', ?, ?, 1)",
            (normalize_for_search("风花节"), normalize_for_search("Windblume")),
        )

        collections = [
            (
                "REL",
                "quest:101",
                "quest",
                "AQ",
                101,
                101,
                "蒙德之风",
                "Winds of Mondstadt",
                2,
                1,
                0,
            ),
            (
                "REL",
                "quest:200",
                "quest",
                "WQ",
                200,
                200,
                "序幕之后",
                "After the Prologue",
                0,
                0,
                0,
            ),
            ("REL", "anecdote:10", "anecdote", None, 10, 10, "蒙德逸闻", "Mondstadt Tale", 0, 0, 0),
            (
                "REL",
                "activity_talk:5365",
                "activity_talk",
                None,
                5365,
                5365,
                "风花节对话",
                "Windblume Talks",
                0,
                0,
                0,
            ),
            ("REL", "homeworld:spirit:tubby", "homeworld", None, 1, 1001, "阿圆", "Tubby", 1, 1, 0),
            ("REL", "homeworld:9047", "homeworld", None, 9147, 9047, "枫原万叶", "Kazuha", 1, 1, 0),
            (
                "REL",
                "homeworld:furniture:373175",
                "homeworld",
                None,
                1373175,
                373175,
                "奇妙摆设",
                "Curious Furnishing",
                0,
                0,
                0,
            ),
            ("REL", "gcg:9501", "gcg", None, 9501, 9501, "小王子", "Prince", 0, 0, 0),
            ("REL", "role_combat:9500", "role_combat", None, 0, 9500, "小狼", "Wolfy", 0, 0, 0),
            ("REL", "npc:1417", "npc", None, 1417, 1417, "瓦格纳", "Wagner", 5, 5, 0),
            ("REL", "npc:1567", "npc", None, 1567, 1567, "提米", "Timmie", 0, 0, 0),
            ("REL", "npc:3159", "npc", None, 3159, 3159, "五百藏", "Ioroi", 0, 0, 0),
            ("REL", "npc:4001", "npc", None, 4001, 4001, "蒙德卫兵", "Mondstadt Guard", 0, 0, 0),
            ("REL", "npc:4002", "npc", None, 4002, 4002, "凯瑟琳", "Katheryne", 0, 0, 0),
            (
                "REL",
                "interactable:gadget_mondstadt",
                "interactable",
                None,
                0,
                None,
                "蒙德物件与公告板",
                "Mondstadt Objects & Boards",
                0,
                0,
                0,
            ),
            (
                "REL",
                "interactable:world_shrines_props",
                "interactable",
                None,
                11,
                None,
                "七天神像与世界交互点",
                "Statues & World Interaction Points",
                1,
                1,
                0,
            ),
            ("REL", "talk_type:NARRATOR", "talk_type", None, 0, None, "", "", 0, 0, 0),
            ("REL", "talk_type:OTHER", "talk_type", None, 1, None, "", "", 0, 0, 0),
            ("REL", "global_dialog", "global_dialog", None, 0, None, "", "", 0, 0, 0),
            ("REL", "reminder", "reminder", None, 0, None, "", "", 0, 0, 0),
            (
                "BETA",
                "activity_talk:5365",
                "activity_talk",
                None,
                5365,
                5365,
                "风花节对话",
                "Windblume Talks",
                0,
                0,
                4,
            ),
        ]
        for (
            channel,
            cid,
            kind,
            qfam,
            sort_order,
            source_id,
            t_chs,
            t_en,
            line_cnt,
            conv_cnt,
            red_cnt,
        ) in collections:
            conn.execute(
                "INSERT INTO dialogue_collections VALUES "
                "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', ?, ?, ?, 0)",
                (
                    channel,
                    cid,
                    kind,
                    qfam,
                    sort_order,
                    source_id,
                    t_chs,
                    t_en,
                    normalize_for_search(t_chs),
                    normalize_for_search(t_en),
                    line_cnt,
                    conv_cnt,
                    red_cnt,
                ),
            )

        conn.execute(
            "INSERT INTO quests VALUES ('REL', 101, 'quest:101', NULL, 0, NULL, NULL, NULL)"
        )
        conn.execute(
            "INSERT INTO quests VALUES ('REL', 200, 'quest:200', NULL, 0, NULL, NULL, NULL)"
        )
        conn.execute(
            "INSERT INTO subquests VALUES ('REL', 10101, 101, 0, '第一步', 'Step 1', '', '')"
        )

        conn.executemany(
            "INSERT INTO dialogue_changelog_collections VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                ("REL", "npc:1417", 0, 1, 1, 0, 0, 0),
                ("REL", "npc:3159", 1, 2, 2, 0, 0, 0),
                ("REL", "homeworld:9047", 1, 1, 1, 0, 0, 0),
            ],
        )

        conn.execute(
            "INSERT INTO collection_speaker_counts VALUES ('REL', 'npc:1417', 1, 5, 0, 0, '', '')"
        )
        conn.execute(
            "INSERT INTO collection_speaker_counts "
            "VALUES ('REL', 'homeworld:spirit:tubby', 2, 1, 0, 0, '', '')"
        )

        conds_npc_main = bm.encode_condition_badges(
            [
                bm.StoredConditionBadge(kind="quest_complete", quest_id=101),
                bm.StoredConditionBadge(kind="quest_active", quest_id=200),
                bm.StoredConditionBadge(kind="time_day"),
                bm.StoredConditionBadge(kind="fetter_level", level=4),
                bm.StoredConditionBadge(kind="active_avatar", label_chs="琴", label_en="Jean"),
                bm.StoredConditionBadge(kind="active_avatar"),
            ]
        )

        conversations = [
            (
                1,
                "talk:npc:1417:1001",
                "npc:1417",
                None,
                "talk",
                1001,
                "FREE",
                0,
                1,
                1,
                0,
                None,
                "",
                "",
                0,
                conds_npc_main,
                bm.encode_int_list([1002]),
            ),
            (
                2,
                "talk:npc:1417:1002",
                "npc:1417",
                None,
                "talk",
                1002,
                "FREE",
                1,
                2,
                1,
                0,
                "blossom",
                "",
                "",
                0,
                "",
                bm.encode_int_list([1003, 1004, 99999, 1002]),
            ),
            (
                3,
                "talk:npc:1417:1003",
                "npc:1417",
                None,
                "talk",
                1003,
                "FREE",
                2,
                2,
                1,
                0,
                None,
                "",
                "",
                0,
                "",
                bm.encode_int_list([1005]),
            ),
            (
                4,
                "talk:npc:1417:1004",
                "npc:1417",
                None,
                "talk",
                1004,
                "FREE",
                3,
                1,
                1,
                0,
                None,
                "",
                "",
                0,
                "",
                "",
            ),
            (
                5,
                "talk:npc:1417:1005",
                "npc:1417",
                None,
                "talk",
                1005,
                "FREE",
                4,
                1,
                1,
                0,
                "npc_other",
                "",
                "",
                0,
                "",
                "",
            ),
            (
                6,
                "talk:quest:101:narrator",
                "quest:101",
                10101,
                "talk",
                10101,
                "NARRATOR",
                0,
                2,
                1,
                0,
                "narrator",
                "",
                "",
                1,
                "",
                "",
            ),
            (
                7,
                "talk:homeworld:9047:gift",
                "homeworld:9047",
                None,
                "talk",
                904701,
                "FREE",
                0,
                1,
                1,
                0,
                "gift_set",
                "花鸟喷泉",
                "Bird and Blossom Park",
                0,
                bm.encode_condition_badges([bm.StoredConditionBadge(kind="time_night")]),
                "",
            ),
            (
                8,
                "talk:interactable:statue",
                "interactable:world_shrines_props",
                None,
                "talk",
                30306,
                "FREE",
                0,
                1,
                1,
                0,
                None,
                "七天神像",
                "Statue of The Seven",
                0,
                "",
                "",
            ),
        ]
        conn.executemany(
            "INSERT INTO conversations VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            conversations,
        )

        dialogue_lines = [
            (1, 1, "npc:1417", 0, 100101, "100101", 1, 2, 1, None, None, 1, "1417", 0, "", 1, 0),
            (2, 2, "npc:1417", 0, 100201, "100201", 5, 6, 1, None, None, 1, "1417", 0, "", 1, 0),
            (3, 2, "npc:1417", 1, 100202, "100202", 3, 4, None, None, None, 2, None, 1, "", 1, 0),
            (4, 3, "npc:1417", 0, 100301, "100301", 5, 6, 1, None, None, 1, "1417", 0, "", 1, 0),
            (5, 3, "npc:1417", 1, 100302, "100302", 3, 4, None, None, None, 2, None, 1, "", 1, 0),
            (6, 4, "npc:1417", 0, 100401, "100401", 7, 8, 1, None, None, 1, "1417", 0, "", 1, 0),
            (7, 5, "npc:1417", 0, 100501, "100501", 17, 18, 1, None, None, 1, "1417", 0, "", 1, 0),
            (
                8,
                6,
                "quest:101",
                0,
                1010101,
                "1010101",
                9,
                10,
                None,
                None,
                None,
                None,
                None,
                0,
                "[1010102]",
                1,
                0,
            ),
            (
                9,
                6,
                "quest:101",
                1,
                1010102,
                "1010102",
                11,
                12,
                None,
                None,
                None,
                None,
                None,
                0,
                "",
                1,
                0,
            ),
            (
                10,
                7,
                "homeworld:9047",
                0,
                90470101,
                "90470101",
                13,
                14,
                2,
                None,
                None,
                1,
                "9047",
                0,
                "",
                1,
                0,
            ),
            (
                11,
                8,
                "interactable:world_shrines_props",
                0,
                3030601,
                "3030601",
                15,
                16,
                None,
                None,
                None,
                1,
                "30306",
                0,
                "",
                1,
                0,
            ),
        ]
        conn.executemany(
            "INSERT INTO dialogue_lines VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            dialogue_lines,
        )

        conn.executemany(
            "INSERT INTO redacted_talks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    1,
                    "BETA",
                    "activity_talk:5365",
                    0,
                    None,
                    "talk",
                    536501,
                    2,
                    0,
                    0,
                    bm.encode_str_list(["班尼特", "迪奥娜"]),
                    bm.encode_str_list(["Bennett", "Diona"]),
                ),
                (
                    2,
                    "BETA",
                    "activity_talk:5365",
                    1,
                    None,
                    "talk",
                    536502,
                    2,
                    0,
                    1,
                    bm.encode_str_list(["迪奥娜"]),
                    bm.encode_str_list(["Diona"]),
                ),
            ],
        )
        conn.executemany(
            "INSERT INTO redacted_lines VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (1, 0, 0, 800001, "800001", "", "", ""),
                (1, 1, 0, 800002, "800002", "", "", ""),
                (2, 0, 0, 800003, "800003", "", "迪奥娜", "Diona"),
                (2, 1, 0, 800004, "800004", "", "迪奥娜", "Diona"),
            ],
        )
        conn.commit()
    finally:
        conn.close()

    build_tantivy_indexes(bundle_dir, sqlite_path, heap_size=15_000_000, num_threads=1)
    manifest = build_manifest(
        bundle_dir=bundle_dir,
        latest_rel="7.3",
        previous_rel="7.2",
        latest_beta="7.3.50",
        previous_beta_base="7.3",
        effective_latest=bm.EffectiveLatest(
            rel=bm.EffectiveLatestChannel(textmap="7.3", dialogue="7.3"),
            beta=bm.EffectiveLatestChannel(textmap="7.3.50", dialogue="7.3.50"),
        ),
    )
    write_manifest(bundle_dir, manifest)
    assert manifest.latest_rel == "7.3"
    pin = compute_file_sha256(bundle_dir / bm.MANIFEST_FILENAME)
    return bundle_dir, pin


def test_browse_counts_and_list_collections_page(tmp_path: Path) -> None:
    bundle_dir, pin = build_phase2_query_bundle(tmp_path / "bundle")
    with BundleSearcher(bundle_dir, manifest_sha256=pin) as searcher:
        counts = searcher.dialogue.browse_counts()
        assert counts.quests == 2
        assert counts.anecdotes == 1
        assert counts.homeworld == 3
        assert counts.gcg == 1
        assert counts.role_combat == 1
        assert counts.npc == 5
        assert counts.interactable == 2
        assert counts.pools == 4

        page1 = searcher.dialogue.list_collections_page("npc", locale="CHS", page=1, limit=2)
        assert page1.kind == "npc"
        assert page1.total == 5
        assert page1.page == 1
        assert page1.limit == 2
        assert [c.collection_id for c in page1.items] == ["npc:1417", "npc:1567"]
        assert page1.change_counts is not None
        assert page1.change_counts.all == 5
        assert page1.change_counts.changed == 2
        assert page1.change_counts.new == 1

        page2 = searcher.dialogue.list_collections_page("npc", locale="CHS", page=2, limit=2)
        assert [c.collection_id for c in page2.items] == ["npc:3159", "npc:4001"]

        page3 = searcher.dialogue.list_collections_page("npc", locale="CHS", page=3, limit=2)
        assert [c.collection_id for c in page3.items] == ["npc:4002"]

        by_name = searcher.dialogue.list_collections_page("npc", locale="EN", query="wagn")
        assert [c.collection_id for c in by_name.items] == ["npc:1417"]
        assert by_name.total == 1

        by_prefixed = searcher.dialogue.list_collections_page("npc", locale="CHS", query="NPC:3159")
        assert [c.collection_id for c in by_prefixed.items] == ["npc:3159"]

        by_numeric = searcher.dialogue.list_collections_page("npc", locale="CHS", query="1567")
        assert [c.collection_id for c in by_numeric.items] == ["npc:1567"]

        changed_only = searcher.dialogue.list_collections_page(
            "npc", locale="CHS", change="changed"
        )
        assert changed_only.total == 2
        assert [c.collection_id for c in changed_only.items] == ["npc:1417", "npc:3159"]
        assert changed_only.change_counts is not None
        assert changed_only.change_counts.all == 5

        new_only = searcher.dialogue.list_collections_page("npc", locale="CHS", change="new")
        assert new_only.total == 1
        assert [c.collection_id for c in new_only.items] == ["npc:3159"]
        assert new_only.items[0].changelog_status == "new"

        with pytest.raises(ValueError, match="page"):
            searcher.dialogue.list_collections_page("npc", page=0)


def test_conversation_metadata_conditions_and_next_talks_hydration(tmp_path: Path) -> None:
    bundle_dir, pin = build_phase2_query_bundle(tmp_path / "bundle")
    with BundleSearcher(bundle_dir, manifest_sha256=pin) as searcher:
        npc_chs = searcher.dialogue.get_collection_content("npc:1417", locale="CHS")
        assert isinstance(npc_chs, FlatCollectionContent)
        assert len(npc_chs.conversations) == 5

        c0, c1, c2, c3, c4 = npc_chs.conversations
        assert c0.origin_kind is None
        assert c0.origin_label is None
        assert c0.has_dialog_chains is False
        assert c0.conditions == [
            ConditionBadgeView(kind="quest_complete", quest_id=101, quest_title="蒙德之风"),
            ConditionBadgeView(kind="quest_active", quest_id=200, quest_title="序幕之后"),
            ConditionBadgeView(kind="time_day"),
            ConditionBadgeView(kind="fetter_level", level=4),
            ConditionBadgeView(kind="active_avatar", label="琴"),
            ConditionBadgeView(kind="active_avatar", label=None),
        ]
        assert c0.next_talks == []

        assert c1.origin_kind == "blossom"
        assert len(c1.next_talks) == 2
        assert c1.next_talks[0] == ConversationJumpTarget(
            conv_key="talk:npc:1417:1003",
            talk_id=1003,
            label="关于锻造",
        )
        assert c1.next_talks[1].conv_key == "talk:npc:1417:1004"
        assert c1.next_talks[1].talk_id == 1004
        assert c1.next_talks[1].label.endswith("…")
        assert "\n" not in c1.next_talks[1].label
        assert len(c1.next_talks[1].label) <= 37

        assert c2.next_talks == [
            ConversationJumpTarget(
                conv_key="talk:npc:1417:1005",
                talk_id=1005,
                label="#1005",
            )
        ]
        assert c3.next_talks == []
        assert c4.origin_kind == "npc_other"

        npc_en = searcher.dialogue.get_collection_content("npc:1417", locale="EN")
        assert isinstance(npc_en, FlatCollectionContent)
        assert npc_en.conversations[0].conditions[0].quest_title == "Winds of Mondstadt"
        assert npc_en.conversations[0].conditions[1].quest_title == "After the Prologue"
        assert npc_en.conversations[0].conditions[4].label == "Jean"
        assert npc_en.conversations[1].next_talks[0].label == "About forging"
        en_long_label = npc_en.conversations[1].next_talks[1].label
        assert en_long_label.endswith("…")
        assert len(en_long_label) <= 49

        single_c0 = searcher.dialogue.get_conversation("talk:npc:1417:1001", locale="EN")
        assert single_c0.conversation.conditions == npc_en.conversations[0].conditions
        assert single_c0.conversation.next_talks == []

        single_c1 = searcher.dialogue.get_conversation("talk:npc:1417:1002", locale="EN")
        assert single_c1.conversation.origin_kind == "blossom"
        assert single_c1.conversation.next_talks == npc_en.conversations[1].next_talks

        single_c2 = searcher.dialogue.get_conversation("talk:npc:1417:1003", locale="CHS")
        assert single_c2.conversation.next_talks == c2.next_talks

        quest_content = searcher.dialogue.get_collection_content("quest:101", locale="CHS")
        assert isinstance(quest_content, QuestCollectionContent)
        narrator_conv = quest_content.subquests[0].conversations[0]
        assert narrator_conv.origin_kind == "narrator"
        assert narrator_conv.has_dialog_chains is True

        hw_chs = searcher.dialogue.get_collection_content("homeworld:9047", locale="CHS")
        hw_en = searcher.dialogue.get_collection_content("homeworld:9047", locale="EN")
        assert isinstance(hw_chs, FlatCollectionContent)
        assert isinstance(hw_en, FlatCollectionContent)
        assert hw_chs.conversations[0].origin_kind == "gift_set"
        assert hw_chs.conversations[0].origin_label == "花鸟喷泉"
        assert hw_en.conversations[0].origin_label == "Bird and Blossom Park"
        assert hw_chs.conversations[0].conditions == [ConditionBadgeView(kind="time_night")]

        statue_chs = searcher.dialogue.get_collection_content(
            "interactable:world_shrines_props", locale="CHS"
        )
        statue_en = searcher.dialogue.get_collection_content(
            "interactable:world_shrines_props", locale="EN"
        )
        assert isinstance(statue_chs, FlatCollectionContent)
        assert isinstance(statue_en, FlatCollectionContent)
        assert statue_chs.conversations[0].origin_kind is None
        assert statue_chs.conversations[0].origin_label == "七天神像"
        assert statue_en.conversations[0].origin_label == "Statue of The Seven"


def test_redacted_talk_metadata_speakers_gating(tmp_path: Path) -> None:
    bundle_dir, pin = build_phase2_query_bundle(tmp_path / "bundle")
    with BundleSearcher(bundle_dir, manifest_sha256=pin) as searcher:
        content_chs = searcher.dialogue.get_collection_content(
            "activity_talk:5365", channel="BETA", locale="CHS"
        )
        assert isinstance(content_chs, FlatCollectionContent)
        assert len(content_chs.redacted_talks) == 2
        assert content_chs.redacted_talks[0].has_unredacted_speakers is False
        assert content_chs.redacted_talks[0].metadata_speakers == ["班尼特", "迪奥娜"]
        assert content_chs.redacted_talks[1].has_unredacted_speakers is True
        assert content_chs.redacted_talks[1].metadata_speakers == []

        page_en = searcher.dialogue.get_redacted_talks_page(
            "activity_talk:5365", channel="BETA", locale="EN"
        )
        assert len(page_en.talks) == 2
        assert page_en.talks[0].has_unredacted_speakers is False
        assert page_en.talks[0].metadata_speakers == ["Bennett", "Diona"]
        assert page_en.talks[1].has_unredacted_speakers is True
        assert page_en.talks[1].metadata_speakers == []


def test_autocomplete_recognizes_phase2_prefixes_and_ranks_above_npc(tmp_path: Path) -> None:
    bundle_dir, pin = build_phase2_query_bundle(tmp_path / "bundle")
    with BundleSearcher(bundle_dir, manifest_sha256=pin) as searcher:
        ac = searcher.dialogue.autocomplete_collections
        for raw_query, expected_cid in (
            ("npc:1417", "npc:1417"),
            ("npc: 1417", "npc:1417"),
            ("homeworld:9047", "homeworld:9047"),
            ("homeworld:spirit:tubby", "homeworld:spirit:tubby"),
            ("homeworld:furniture:373175", "homeworld:furniture:373175"),
            ("homeworld:373175", "homeworld:furniture:373175"),
            ("gcg:9501", "gcg:9501"),
            ("role_combat:9500", "role_combat:9500"),
            ("interactable:gadget_mondstadt", "interactable:gadget_mondstadt"),
        ):
            hits = ac(raw_query, locale="CHS")
            assert hits, raw_query
            assert hits[0].collection_id == expected_cid, raw_query

        prefix_hits = ac("interactable:gadget", locale="CHS")
        assert [h.collection_id for h in prefix_hits] == ["interactable:gadget_mondstadt"]

        ranked = ac("蒙德", locale="CHS")
        ranked_ids = [h.collection_id for h in ranked]
        assert "quest:101" in ranked_ids
        assert "anecdote:10" in ranked_ids
        assert "npc:4001" in ranked_ids
        assert ranked_ids.index("quest:101") < ranked_ids.index("npc:4001")
        assert ranked_ids.index("anecdote:10") < ranked_ids.index("npc:4001")
