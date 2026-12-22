from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from litestar import Litestar
from litestar.testing import AsyncTestClient

from homodgcat.bundle.manifest import build_manifest, write_manifest
from homodgcat.bundle.models import (
    LOCALE_CHS,
    LOCALE_EN,
    SQLITE_FILENAME,
    TEXT_SOURCE_TEXTMAP,
    EffectiveLatest,
    EffectiveLatestChannel,
)
from homodgcat.core.tokenize import normalize_for_search
from homodgcat.core.version import encode_version
from homodgcat.dialogue.voice import (
    HERO_MERGED_VOICE_DIR,
    HERO_MERGED_VOICE_TOKEN,
    extract_node_voice_cues,
)
from homodgcat.pipeline.schema_sql import INDEXES_DDL, TABLES_DDL
from homodgcat.pipeline.tantivy_writer import build_tantivy_indexes
from homodgcat.query import (
    BundleSearcher,
    ChangelogRedactedVoiceCue,
    QueryLimits,
    RedactedVoiceCueView,
)
from homodgcat.web.app import create_app
from homodgcat.web.codec import (
    decode_dialogue_changelog,
    decode_dialogue_collection,
    decode_dialogue_index,
)
from homodgcat.web.settings import WebSettings

REPO_ROOT = Path(__file__).resolve().parent.parent
WEB_ROOT = REPO_ROOT / "web"


def _make_stub_web_env(tmp_path: Path) -> tuple[Path, Path]:
    web_root = tmp_path / "web"
    templates_dir = web_root / "templates"
    templates_dir.mkdir(parents=True)
    (templates_dir / "base.html.j2").write_text(
        (WEB_ROOT / "templates" / "base.html.j2").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    public_dir = web_root / "public"
    public_dir.mkdir()
    assets_dir = web_root / "dist"
    (assets_dir / "assets").mkdir(parents=True)
    for name, payload in (
        ("favicon.ico", b"\x00\x00\x01\x00ico-stub"),
        ("favicon.png", b"\x89PNG\r\n\x1a\npng-stub"),
        ("apple-touch-icon.png", b"\x89PNG\r\n\x1a\napple-stub"),
    ):
        (public_dir / name).write_bytes(payload)
        (assets_dir / name).write_bytes(payload)
    (assets_dir / "assets" / "main-test1234.js").write_text("console.log('ok');", encoding="utf-8")
    (assets_dir / "assets" / "main-test1234.css").write_text("body {}", encoding="utf-8")
    manifest = {
        "src/main.ts": {
            "file": "assets/main-test1234.js",
            "css": ["assets/main-test1234.css"],
            "isEntry": True,
            "src": "src/main.ts",
        }
    }
    (assets_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return web_root, assets_dir


def _build_fixture_bundle(tmp_path: Path) -> Path:
    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    db_path = bundle_dir / SQLITE_FILENAME
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON")
    for ddl in (*TABLES_DDL, *INDEXES_DDL):
        conn.execute(ddl)

    v_rel_prev = encode_version("7.2")
    v_rel = encode_version("7.3")
    v_beta = encode_version("7.3.50")
    conn.executemany(
        "INSERT INTO versions VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (v_rel_prev, "7.2", "REL", 0, 1, 0, 0),
            (v_rel, "7.3", "REL", 1, 1, 0, 0),
            (v_beta, "7.3.50", "BETA", 2, 1, 0, 0),
        ],
    )
    conn.execute("INSERT INTO version_spans VALUES (1, '7.3', '7.3-7.3.50')")
    conn.executemany(
        "INSERT INTO distinct_texts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (1, LOCALE_CHS, TEXT_SOURCE_TEXTMAP, "女仆训练第一句", "", v_rel, 1, 1, 1),
            (2, LOCALE_EN, TEXT_SOURCE_TEXTMAP, "Maid training line one", "", v_rel, 1, 1, 1),
            (3, LOCALE_CHS, TEXT_SOURCE_TEXTMAP, "女仆训练第二句", "", v_rel, 1, 1, 1),
            (4, LOCALE_EN, TEXT_SOURCE_TEXTMAP, "Maid training line two", "", v_rel, 1, 1, 1),
        ],
    )
    conn.executemany(
        "INSERT INTO text_records VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (1, LOCALE_CHS, TEXT_SOURCE_TEXTMAP, "tk1", v_rel, 1, 1, 1, 1, 1, 1),
            (2, LOCALE_EN, TEXT_SOURCE_TEXTMAP, "tk1", v_rel, 1, 1, 1, 1, 1, 1),
            (3, LOCALE_CHS, TEXT_SOURCE_TEXTMAP, "tk2", v_rel, 1, 1, 1, 1, 1, 1),
            (4, LOCALE_EN, TEXT_SOURCE_TEXTMAP, "tk2", v_rel, 1, 1, 1, 1, 1, 1),
        ],
    )
    conn.execute("INSERT INTO talk_role_types VALUES (1, 'TALK_ROLE_NPC')")
    conn.executemany(
        "INSERT INTO speakers VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                1,
                "派蒙",
                "Paimon",
                normalize_for_search("派蒙"),
                normalize_for_search("Paimon"),
                1,
                1,
                '["TALK_ROLE_NPC"]',
                '["TALK_ROLE_NPC"]',
                "[1005]",
                "[1005]",
                2,
                0,
                0,
                0,
                0,
                0,
            ),
            (
                2,
                "诺艾尔",
                "Noelle",
                normalize_for_search("诺艾尔"),
                normalize_for_search("Noelle"),
                1,
                0,
                '["TALK_ROLE_NPC"]',
                "[]",
                "[1034]",
                "[]",
                2,
                0,
                0,
                0,
                0,
                0,
            ),
        ],
    )

    conn.executemany(
        "INSERT INTO activities VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (
                "REL",
                2036,
                "春曦画桃符",
                "Springtime Charms",
                normalize_for_search("春曦画桃符"),
                normalize_for_search("Springtime Charms"),
                0,
            ),
            (
                "BETA",
                2054,
                "测试大活动",
                "Beta Flagship",
                normalize_for_search("测试大活动"),
                normalize_for_search("Beta Flagship"),
                1,
            ),
        ],
    )

    conn.executemany(
        "INSERT INTO chapters VALUES "
        "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                "REL",
                10305,
                "WQ",
                None,
                None,
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                "宫廷女仆的自我修养",
                "The Royal Maid's Training",
                normalize_for_search("宫廷女仆的自我修养"),
                normalize_for_search("The Royal Maid's Training"),
                1,
                1,
                1,
                0,
                0,
            ),
            (
                "REL",
                10312,
                "WQ",
                None,
                None,
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                "宫廷女仆的自我修养",
                "The Royal Maid's Training",
                normalize_for_search("宫廷女仆的自我修养"),
                normalize_for_search("The Royal Maid's Training"),
                1,
                1,
                1,
                0,
                0,
            ),
            (
                "REL",
                10218,
                "EQ",
                None,
                10218,
                "",
                "",
                "",
                "",
                "春曦画桃符·第一回",
                "Part I",
                normalize_for_search("春曦画桃符·第一回"),
                normalize_for_search("Part I"),
                "璃月港佳节兴",
                "Festivities Begin",
                normalize_for_search("璃月港佳节兴"),
                normalize_for_search("Festivities Begin"),
                1,
                0,
                0,
                0,
                0,
            ),
            (
                "REL",
                10219,
                "EQ",
                None,
                10218,
                "",
                "",
                "",
                "",
                "春曦画桃符·第二回",
                "Part II",
                normalize_for_search("春曦画桃符·第二回"),
                normalize_for_search("Part II"),
                "往生堂三日无主",
                "Three Days Without a Director",
                normalize_for_search("往生堂三日无主"),
                normalize_for_search("Three Days Without a Director"),
                1,
                0,
                0,
                0,
                0,
            ),
            (
                "BETA",
                10301,
                "EQ",
                None,
                10301,
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                1,
                0,
                0,
                3,
                1,
            ),
            (
                "BETA",
                10302,
                "EQ",
                None,
                10301,
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                1,
                0,
                0,
                2,
                1,
            ),
        ],
    )

    conn.executemany(
        "INSERT INTO dialogue_collections VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                "REL",
                "quest:77259",
                "quest",
                "WQ",
                1,
                77259,
                "《宫廷女仆特训计划》",
                "Royal Maid Training Plan",
                normalize_for_search("《宫廷女仆特训计划》"),
                normalize_for_search("Royal Maid Training Plan"),
                "",
                "",
                1,
                1,
                0,
                0,
            ),
            (
                "REL",
                "quest:77260",
                "quest",
                "WQ",
                2,
                77260,
                "杯盏之间，答案之外",
                "Between Cups and Answers",
                normalize_for_search("杯盏之间，答案之外"),
                normalize_for_search("Between Cups and Answers"),
                "",
                "",
                1,
                1,
                0,
                0,
            ),
            (
                "REL",
                "quest:77119",
                "quest",
                "WQ",
                3,
                77119,
                "(test)隐藏$HIDDEN",
                "(test)Hidden$HIDDEN",
                normalize_for_search("(test)隐藏$HIDDEN"),
                normalize_for_search("(test)Hidden$HIDDEN"),
                "",
                "",
                0,
                0,
                0,
                0,
            ),
            (
                "REL",
                "quest:40184",
                "quest",
                "EQ",
                4,
                40184,
                "璃月港佳节兴",
                "Festivities Begin",
                normalize_for_search("璃月港佳节兴"),
                normalize_for_search("Festivities Begin"),
                "",
                "",
                0,
                0,
                0,
                0,
            ),
            (
                "REL",
                "quest:40185",
                "quest",
                "EQ",
                5,
                40185,
                "往生堂三日无主",
                "Three Days Without a Director",
                normalize_for_search("往生堂三日无主"),
                normalize_for_search("Three Days Without a Director"),
                "",
                "",
                0,
                0,
                0,
                0,
            ),
            (
                "REL",
                "quest:71107",
                "quest",
                "WQ",
                6,
                71107,
                "哐哐锵锵王山行",
                "Wangshan Hall",
                normalize_for_search("哐哐锵锵王山行"),
                normalize_for_search("Wangshan Hall"),
                "",
                "",
                0,
                0,
                0,
                0,
            ),
            (
                "REL",
                "quest:71108",
                "quest",
                "WQ",
                7,
                71108,
                "古华书剑谱",
                "Guhua Manual",
                normalize_for_search("古华书剑谱"),
                normalize_for_search("Guhua Manual"),
                "",
                "",
                0,
                0,
                0,
                0,
            ),
            (
                "REL",
                "quest:99901",
                "quest",
                "WQ",
                8,
                99901,
                "单任务系列",
                "Solo Series Quest",
                normalize_for_search("单任务系列"),
                normalize_for_search("Solo Series Quest"),
                "",
                "",
                0,
                0,
                0,
                0,
            ),
            (
                "BETA",
                "quest:40258",
                "quest",
                "EQ",
                1,
                40258,
                "",
                "",
                "",
                "",
                "",
                "",
                0,
                0,
                3,
                0,
            ),
            (
                "BETA",
                "quest:40259",
                "quest",
                "EQ",
                2,
                40259,
                "",
                "",
                "",
                "",
                "",
                "",
                0,
                0,
                2,
                0,
            ),
        ],
    )

    conn.executemany(
        "INSERT INTO quests VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("REL", 77259, "quest:77259", 10305, 0, 77259, "QT_MAID", None),
            ("REL", 77260, "quest:77260", 10312, 0, 77259, "QT_MAID", None),
            ("REL", 77119, "quest:77119", None, 0, 77259, None, None),
            ("REL", 40184, "quest:40184", 10218, 0, 40184, None, 2036),
            ("REL", 40185, "quest:40185", 10219, 0, 40184, None, 2036),
            ("REL", 71107, "quest:71107", None, 0, 71107, None, None),
            ("REL", 71108, "quest:71108", None, 0, 71107, None, None),
            ("REL", 99901, "quest:99901", None, 0, 99901, None, None),
            ("BETA", 40258, "quest:40258", 10301, 0, 40258, "QT_BETA", 2054),
            ("BETA", 40259, "quest:40259", 10302, 0, 40258, "QT_BETA", 2054),
        ],
    )

    conn.executemany(
        "INSERT INTO conversations VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                1,
                "quest:77259/talk:1",
                "quest:77259",
                None,
                "talk",
                1,
                "QUEST",
                0,
                1,
                1,
                0,
                None,
                "",
                "",
                0,
                "",
            ),
            (
                2,
                "quest:77260/talk:2",
                "quest:77260",
                None,
                "talk",
                2,
                "QUEST",
                0,
                1,
                1,
                0,
                None,
                "",
                "",
                0,
                "",
            ),
        ],
    )
    conn.executemany(
        "INSERT INTO dialogue_lines VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (1, 1, "quest:77259", 0, 1001, "tk1", 1, 2, 1, None, None, 1, "1005", 0, "", 1, 0),
            (2, 2, "quest:77260", 0, 1002, "tk2", 3, 4, 2, None, None, 1, "1034", 0, "", 1, 0),
        ],
    )
    conn.executemany(
        "INSERT INTO collection_speaker_counts VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("REL", "quest:77259", 1, 1, 0, 0, "", ""),
            ("REL", "quest:77260", 2, 1, 0, 0, "", ""),
        ],
    )

    conn.executemany(
        "INSERT INTO dialogue_changelog_collections VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("REL", "quest:77259", 1, 1, 1, 0, 0, 0),
            ("REL", "quest:77260", 1, 1, 0, 0, 0, 0),
            ("BETA", "quest:40258", 1, 0, 0, 0, 0, 3),
            ("BETA", "quest:40259", 1, 0, 0, 0, 0, 2),
        ],
    )
    conn.executemany(
        "INSERT INTO dialogue_voice_refs VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (0, 50001, 0, r"VO_EQ\VO_pingmo\vo_EQ258_1_pingmo_01.wem", 0, 0, 1),
            (0, 50002, 0, r"VO_EQ\VO_hero\vo_EQ258_2_hero_01.wem", 2, 0, 1),
            (0, 50002, 1, r"VO_EQ\VO_heroine\vo_EQ258_2_heroine_01.wem", 1, 0, 1),
            (0, 50004, 0, r"VO_EQ\VO_pingmo\vo_EQ259_1_pingmo_01.wem", 0, 0, 1),
        ],
    )
    conn.executemany(
        "INSERT INTO redacted_collection_voice_cues VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (
                "BETA",
                "quest:40258",
                0,
                HERO_MERGED_VOICE_DIR,
                HERO_MERGED_VOICE_TOKEN,
                1,
                r"VO_EQ\VO_hero\vo_EQ258_2_hero_01.wem",
            ),
            (
                "BETA",
                "quest:40258",
                1,
                "VO_pingmo",
                "pingmo",
                1,
                r"VO_EQ\VO_pingmo\vo_EQ258_1_pingmo_01.wem",
            ),
            (
                "BETA",
                "quest:40259",
                0,
                "VO_pingmo",
                "pingmo",
                1,
                r"VO_EQ\VO_pingmo\vo_EQ259_1_pingmo_01.wem",
            ),
        ],
    )
    conn.executemany(
        "INSERT INTO redacted_talks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (1, "BETA", "quest:40258", 0, None, "talk", 4025801, 3, 2, 0, "", ""),
            (2, "BETA", "quest:40259", 0, None, "talk", 4025901, 2, 1, 0, "", ""),
        ],
    )
    conn.executemany(
        "INSERT INTO redacted_lines VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (1, 0, 0, 50001, "rtk1", "+", "", ""),
            (1, 1, 0, 50002, "rtk2", "+", "", ""),
            (1, 2, 0, 50003, "rtk3", "", "", ""),
            (2, 0, 0, 50004, "rtk4", "+", "", ""),
            (2, 1, 0, 50005, "rtk5", "", "", ""),
        ],
    )

    conn.commit()
    conn.close()
    build_tantivy_indexes(bundle_dir, db_path)
    manifest = build_manifest(
        bundle_dir=bundle_dir,
        built_at_utc="2026-01-01T00:00:00Z",
        latest_rel="7.3",
        previous_rel="7.2",
        latest_beta="7.3.50",
        previous_beta_base="7.3",
        effective_latest=EffectiveLatest(
            rel=EffectiveLatestChannel(textmap="7.3", readable=None, subtitle=None),
            beta=EffectiveLatestChannel(textmap="7.3.50", readable=None, subtitle=None),
        ),
    )
    write_manifest(bundle_dir, manifest)
    return bundle_dir


def _build_test_app(bundle_dir: Path, tmp_path: Path) -> Litestar:
    web_root, assets_dir = _make_stub_web_env(tmp_path)
    settings = WebSettings(
        bundle_dir=bundle_dir,
        web_root=web_root,
        bundle_output_dir=assets_dir,
        asset_url="/static/",
        dev_mode=False,
        debug=False,
        log_json=False,
        cache_max_entries=64,
    )
    return create_app(settings=settings, enable_vite=True)


def test_extract_node_voice_cues_merges_hero_heroine_pairs_only() -> None:
    paired = extract_node_voice_cues(
        [
            r"VO_EQ\VO_heroine\vo_EQ1_heroine_01.wem",
            r"VO_EQ\VO_hero\vo_EQ1_hero_01.wem",
            r"VO_EQ\VO_paimon\vo_EQ1_paimon_01.wem",
        ]
    )
    assert paired == {
        (HERO_MERGED_VOICE_DIR, HERO_MERGED_VOICE_TOKEN): r"VO_EQ\VO_hero\vo_EQ1_hero_01.wem",
        ("VO_paimon", "paimon"): r"VO_EQ\VO_paimon\vo_EQ1_paimon_01.wem",
    }

    solo_hero = extract_node_voice_cues([r"VO_EQ\VO_hero\vo_EQ1_hero_01.wem"])
    assert solo_hero == {("VO_hero", "hero"): r"VO_EQ\VO_hero\vo_EQ1_hero_01.wem"}

    solo_heroine = extract_node_voice_cues([r"VO_EQ\VO_heroine\vo_EQ1_heroine_01.wem"])
    assert solo_heroine == {("VO_heroine", "heroine"): r"VO_EQ\VO_heroine\vo_EQ1_heroine_01.wem"}

    cs_paired = extract_node_voice_cues(
        [
            r"VO_AQ\VO_CS\vo_AQ1_heroine_modal_01.wem",
            r"VO_AQ\VO_CS\vo_AQ1_hero_modal_01.wem",
        ]
    )
    assert cs_paired == {
        ("VO_CS", HERO_MERGED_VOICE_TOKEN): r"VO_AQ\VO_CS\vo_AQ1_hero_modal_01.wem",
    }

    npc_paired = extract_node_voice_cues(
        [
            r"VO_WQ\VO_NPC\vo_WQ1_hero_01.wem",
            r"VO_WQ\VO_NPC\vo_WQ1_heroine_01.wem",
        ]
    )
    assert npc_paired == {
        ("VO_NPC", HERO_MERGED_VOICE_TOKEN): r"VO_WQ\VO_NPC\vo_WQ1_hero_01.wem",
    }

    solo_cs_hero = extract_node_voice_cues([r"VO_AQ\VO_CS\vo_AQ1_hero_modal_01.wem"])
    assert solo_cs_hero == {("VO_CS", "hero"): r"VO_AQ\VO_CS\vo_AQ1_hero_modal_01.wem"}


def test_query_series_siblings_and_redacted_voice_leaderboard(tmp_path: Path) -> None:
    bundle_dir = _build_fixture_bundle(tmp_path)
    with BundleSearcher(bundle_dir, manifest_sha256=None) as searcher:
        dlg = searcher.dialogue

        rel_counts = dlg.browse_counts(channel="REL")
        assert rel_counts.quest_series == 3

        rel_series = dlg.list_quest_series(channel="REL", locale="CHS")
        by_id = {s.series_id: s for s in rel_series}
        assert set(by_id) == {77259, 40184, 71107}
        assert 99901 not in by_id
        assert by_id[77259].title == "宫廷女仆的自我修养"
        assert by_id[77259].quest_count == 3
        assert by_id[77259].chapter_count == 2
        assert by_id[77259].changelog_status == "new"
        assert by_id[40184].title == "春曦画桃符"
        assert by_id[40184].changelog_status is None
        assert by_id[71107].title == "哐哐锵锵王山行"

        rel_series_en = dlg.list_quest_series(channel="REL", locale="EN", change_filter="new")
        assert [s.series_id for s in rel_series_en] == [77259]
        assert rel_series_en[0].changelog_status == "new"
        rel_series_wq = dlg.list_quest_series(channel="REL", locale="CHS", quest_family="WQ")
        assert {s.series_id for s in rel_series_wq} == {77259, 71107}

        detail_77259 = dlg.get_quest_series(77259, channel="REL", locale="CHS")
        assert [q.quest_id for q in detail_77259.quests] == [77259, 77260, 77119]
        assert [s.name for s in detail_77259.speakers] == ["派蒙", "诺艾尔"]

        with pytest.raises(KeyError):
            dlg.get_quest_series(99901, channel="REL", locale="CHS")

        coll_77259 = dlg.get_collection("quest:77259", channel="REL", locale="CHS")
        assert coll_77259.collection.series == 77259
        assert coll_77259.collection.series_quest_count == 3
        assert coll_77259.series_ref is not None
        assert coll_77259.series_ref.series_id == 77259
        assert coll_77259.series_ref.title == "宫廷女仆的自我修养"
        assert coll_77259.series_ref.prev_quest_id is None
        assert coll_77259.series_ref.next_quest_id == 77260

        coll_77260 = dlg.get_collection("quest:77260", channel="REL", locale="CHS")
        assert coll_77260.series_ref is not None
        assert coll_77260.series_ref.prev_quest_id == 77259
        assert coll_77260.series_ref.next_quest_id == 77119

        coll_77119 = dlg.get_collection("quest:77119", channel="REL", locale="CHS")
        assert coll_77119.series_ref is not None
        assert coll_77119.series_ref.prev_quest_id == 77260
        assert coll_77119.series_ref.next_quest_id is None

        coll_solo = dlg.get_collection("quest:99901", channel="REL", locale="CHS")
        assert coll_solo.series == 99901
        assert coll_solo.series_ref is None
        assert coll_solo.collection.series_quest_count == 1

        rel_chapters = dlg.list_chapters(channel="REL", locale="CHS")
        ch_10305_summary = next(ch for ch in rel_chapters if ch.chapter_id == 10305)
        assert ch_10305_summary.quest_titles == ["《宫廷女仆特训计划》"]
        assert ch_10305_summary.series_ids == [77259]

        ch_10305 = dlg.get_chapter(10305, channel="REL", locale="CHS")
        assert ch_10305.sibling_relation == "series"
        assert ch_10305.sibling_group_id is None
        assert [s.chapter_id for s in ch_10305.sibling_chapters] == [10305, 10312]
        assert [s.primary_quest_title for s in ch_10305.sibling_chapters] == [
            "《宫廷女仆特训计划》",
            "杯盏之间，答案之外",
        ]

        ch_10218 = dlg.get_chapter(10218, channel="REL", locale="CHS")
        assert ch_10218.sibling_relation == "group"
        assert ch_10218.sibling_group_id == 10218
        assert [s.chapter_id for s in ch_10218.sibling_chapters] == [10218, 10219]

        series_hits = dlg.autocomplete_collections("series:77259", channel="REL", locale="CHS")
        assert any(h.match_kind == "series" and h.series_id == 77259 for h in series_hits)
        no_series_hits = dlg.autocomplete_collections(
            "宫廷女仆", channel="REL", locale="CHS", include_series=False
        )
        assert all(h.match_kind != "series" for h in no_series_hits)
        title_hits = dlg.autocomplete_collections("宫廷女仆", channel="REL", locale="CHS")
        assert any(h.match_kind == "series" and h.series_id == 77259 for h in title_hits)

        assert dlg.has_changelog_redacted_voice_cues(channel="REL") is False
        assert dlg.has_changelog_redacted_voice_cues(channel="BETA") is True
        beta_cues = dlg.changelog_redacted_voice_cues(channel="BETA")
        assert beta_cues == [
            ChangelogRedactedVoiceCue(
                voice_dir="VO_pingmo",
                voice_token="pingmo",
                voiced_line_count=2,
                collection_count=2,
                sample_file=r"VO_EQ\VO_pingmo\vo_EQ258_1_pingmo_01.wem",
            ),
            ChangelogRedactedVoiceCue(
                voice_dir=HERO_MERGED_VOICE_DIR,
                voice_token=HERO_MERGED_VOICE_TOKEN,
                voiced_line_count=1,
                collection_count=1,
                sample_file=r"VO_EQ\VO_hero\vo_EQ258_2_hero_01.wem",
            ),
        ]
        assert (
            dlg.changelog_redacted_voice_cues(
                channel="BETA", kind="quest", quest_family="EQ", quest_tag="QT_BETA"
            )
            == beta_cues
        )
        assert (
            dlg.changelog_redacted_voice_cues(channel="BETA", kind="quest", quest_family="WQ") == []
        )
        assert dlg.changelog_redacted_voice_cues(channel="BETA", quest_tag="QT_OTHER") == []
        pingmo_colls = dlg.changelog_redacted_voice_collections(
            "VO_pingmo", "pingmo", channel="BETA", locale="CHS"
        )
        assert [c.collection_id for c in pingmo_colls] == ["quest:40258", "quest:40259"]
        assert (
            dlg.changelog_redacted_voice_collections(
                "VO_pingmo",
                "pingmo",
                channel="BETA",
                locale="CHS",
                kind="quest",
                quest_family="WQ",
            )
            == []
        )

        beta_cl = dlg.changelog(channel="BETA", locale="CHS")
        entry_40258 = next(
            e for e in beta_cl.entries if e.collection.collection_id == "quest:40258"
        )
        assert entry_40258.redacted_voiced_line_count == 2
        assert entry_40258.redacted_voice_cues == [
            RedactedVoiceCueView(
                voice_dir=HERO_MERGED_VOICE_DIR,
                voice_token=HERO_MERGED_VOICE_TOKEN,
                voiced_line_count=1,
                sample_file=r"VO_EQ\VO_hero\vo_EQ258_2_hero_01.wem",
            ),
            RedactedVoiceCueView(
                voice_dir="VO_pingmo",
                voice_token="pingmo",
                voiced_line_count=1,
                sample_file=r"VO_EQ\VO_pingmo\vo_EQ258_1_pingmo_01.wem",
            ),
        ]

        ch_10301 = dlg.get_chapter(10301, channel="BETA", locale="CHS")
        assert ch_10301.redacted_voiced_line_count == 2
        assert len(ch_10301.redacted_voice_cues) == 2
        assert ch_10301.quests[0].redacted_voiced_line_count == 2

        beta_series = dlg.get_quest_series(40258, channel="BETA", locale="CHS")
        assert beta_series.series.title == "测试大活动"
        assert beta_series.series.redacted_voiced_line_count == 3
        assert beta_series.redacted_voice_cues[0].voice_dir == "VO_pingmo"
        assert beta_series.redacted_voice_cues[0].voiced_line_count == 2


def test_web_codecs_new_params() -> None:
    limits = QueryLimits()
    idx_series = decode_dialogue_index(
        {"tab": "quests", "view": "series"}, limits=limits, has_beta=True
    )
    assert idx_series.quests_view == "series"
    idx_chapters = decode_dialogue_index(
        {"tab": "chapters", "view": "series"}, limits=limits, has_beta=True
    )
    assert idx_chapters.quests_view == "quests"

    coll_state, coll_err = decode_dialogue_collection(
        {"cue": "VO_pingmo"}, limits=limits, has_beta=True
    )
    assert coll_err is None
    assert coll_state.cue == "VO_pingmo"

    cl_state = decode_dialogue_changelog(
        {"channel": "BETA", "view": "redacted_voice"}, has_beta=True
    )
    assert cl_state.view == "redacted_voice"


@pytest.mark.anyio
async def test_web_routes_series_and_redacted_voice(tmp_path: Path) -> None:
    bundle_dir = _build_fixture_bundle(tmp_path)
    app = _build_test_app(bundle_dir, tmp_path)
    headers = {"X-Inertia": "true"}
    async with AsyncTestClient(app=app) as client:
        r_idx = await client.get("/dialogue?tab=quests&view=series", headers=headers)
        assert r_idx.status_code == 200
        idx_props = r_idx.json()["props"]
        assert idx_props["state"]["quests_view"] == "series"
        assert idx_props["quests_page"] is None
        assert {s["series_id"] for s in idx_props["quest_series"]} == {77259, 40184, 71107}

        r_ser = await client.get("/dialogue/series/77259", headers=headers)
        assert r_ser.status_code == 200
        assert r_ser.json()["component"] == "DialogueSeries"
        assert r_ser.json()["props"]["series"]["series"]["title"] == "宫廷女仆的自我修养"

        r_ser_404 = await client.get("/dialogue/series/40258", headers=headers)
        assert r_ser_404.status_code == 404
        nf_props = r_ser_404.json()["props"]
        assert nf_props["reason"] == "dialogue_series"
        assert nf_props["other_channel_match"]["channel"] == "BETA"
        assert nf_props["other_channel_match"]["url"] == "/dialogue/series/40258?channel=BETA"

        r_cl_rel = await client.get("/changelog/dialogue?view=redacted_voice", headers=headers)
        assert r_cl_rel.status_code == 200
        cl_rel_props = r_cl_rel.json()["props"]
        assert cl_rel_props["dialogue_has_redacted_voice_cues"] is False
        assert cl_rel_props["dialogue_state"]["view"] == "collections"

        r_cl_beta = await client.get(
            "/changelog/dialogue?channel=BETA&view=redacted_voice", headers=headers
        )
        assert r_cl_beta.status_code == 200
        cl_beta_props = r_cl_beta.json()["props"]
        assert cl_beta_props["dialogue_has_redacted_voice_cues"] is True
        assert cl_beta_props["dialogue_state"]["view"] == "redacted_voice"
        assert len(cl_beta_props["dialogue_redacted_voice_cues"]) == 2

        r_helper = await client.get(
            "/_internal/dialogue/changelog-redacted-voice-collections",
            params={"channel": "BETA", "voice_dir": "VO_pingmo", "voice_token": "pingmo"},
        )
        assert r_helper.status_code == 200
        helper_data = r_helper.json()
        assert [item["collection_id"] for item in helper_data["items"]] == [
            "quest:40258",
            "quest:40259",
        ]

        r_helper_filtered = await client.get(
            "/_internal/dialogue/changelog-redacted-voice-collections",
            params={
                "channel": "BETA",
                "voice_dir": "VO_pingmo",
                "voice_token": "pingmo",
                "kind": "quest",
                "family": "EQ",
                "tag": "QT_BETA",
            },
        )
        assert r_helper_filtered.status_code == 200
        assert len(r_helper_filtered.json()["items"]) == 2

        r_helper_bad = await client.get(
            "/_internal/dialogue/changelog-redacted-voice-collections",
            params={"channel": "BETA"},
        )
        assert r_helper_bad.status_code == 400

        r_ac_no_series = await client.get(
            "/_internal/autocomplete/collections",
            params={"q": "宫廷女仆", "include_series": "0"},
        )
        assert r_ac_no_series.status_code == 200
        assert all(item["match_kind"] != "series" for item in r_ac_no_series.json()["items"])

        r_ac_bad = await client.get(
            "/_internal/autocomplete/collections",
            params={"q": "宫廷女仆", "include_series": "maybe"},
        )
        assert r_ac_bad.status_code == 400


def test_sibling_symmetry_hidden_title_act_order_and_multifamily_autocomplete(
    tmp_path: Path,
) -> None:
    bundle_dir = _build_fixture_bundle(tmp_path)
    db_path = bundle_dir / SQLITE_FILENAME
    conn = sqlite3.connect(db_path)
    conn.executemany(
        "INSERT INTO chapters VALUES "
        "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                "REL",
                10501,
                "EQ",
                None,
                10501,
                "",
                "",
                "",
                "",
                "活动·终局",
                "Finale",
                normalize_for_search("活动·终局"),
                normalize_for_search("Finale"),
                "终局章",
                "Finale Chapter",
                normalize_for_search("终局章"),
                normalize_for_search("Finale Chapter"),
                2,
                0,
                0,
                0,
                0,
            ),
            (
                "REL",
                10502,
                "EQ",
                None,
                10501,
                "",
                "",
                "",
                "",
                "活动·尾声",
                "Epilogue",
                normalize_for_search("活动·尾声"),
                normalize_for_search("Epilogue"),
                "尾声章",
                "Epilogue Chapter",
                normalize_for_search("尾声章"),
                normalize_for_search("Epilogue Chapter"),
                1,
                0,
                0,
                0,
                0,
            ),
            (
                "REL",
                10509,
                "EQ",
                None,
                None,
                "",
                "",
                "",
                "",
                "活动·后日谈",
                "Afterword",
                normalize_for_search("活动·后日谈"),
                normalize_for_search("Afterword"),
                "后日谈章",
                "Afterword Chapter",
                normalize_for_search("后日谈章"),
                normalize_for_search("Afterword Chapter"),
                1,
                0,
                0,
                0,
                0,
            ),
        ],
    )
    conn.executemany(
        "INSERT INTO dialogue_collections VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                "REL",
                "quest:80500",
                "quest",
                "EQ",
                10,
                80500,
                "(test)控制隐藏$HIDDEN",
                "(test)Hidden$HIDDEN",
                normalize_for_search("(test)控制隐藏$HIDDEN"),
                normalize_for_search("(test)Hidden$HIDDEN"),
                "",
                "",
                0,
                0,
                0,
                0,
            ),
            (
                "REL",
                "quest:80501",
                "quest",
                "EQ",
                11,
                80501,
                "真正的终局任务",
                "Real Finale Quest",
                normalize_for_search("真正的终局任务"),
                normalize_for_search("Real Finale Quest"),
                "",
                "",
                0,
                0,
                0,
                0,
            ),
            (
                "REL",
                "quest:80502",
                "quest",
                "EQ",
                12,
                80502,
                "尾声任务",
                "Epilogue Quest",
                normalize_for_search("尾声任务"),
                normalize_for_search("Epilogue Quest"),
                "",
                "",
                0,
                0,
                0,
                0,
            ),
            (
                "REL",
                "quest:80509",
                "quest",
                "EQ",
                13,
                80509,
                "后日谈任务",
                "Afterword Quest",
                normalize_for_search("后日谈任务"),
                normalize_for_search("Afterword Quest"),
                "",
                "",
                0,
                0,
                0,
                0,
            ),
            (
                "REL",
                "quest:80601",
                "quest",
                "AQ",
                14,
                80601,
                "魔神抉择任务",
                "Archon Choice Quest",
                normalize_for_search("魔神抉择任务"),
                normalize_for_search("Archon Choice Quest"),
                "",
                "",
                0,
                0,
                0,
                0,
            ),
            (
                "REL",
                "quest:80602",
                "quest",
                "WQ",
                15,
                80602,
                "世界后续任务",
                "World Followup Quest",
                normalize_for_search("世界后续任务"),
                normalize_for_search("World Followup Quest"),
                "",
                "",
                0,
                0,
                0,
                0,
            ),
            (
                "REL",
                "quest:80603",
                "quest",
                "AQ",
                16,
                80603,
                "魔神独有支线",
                "Archon Exclusive Step",
                normalize_for_search("魔神独有支线"),
                normalize_for_search("Archon Exclusive Step"),
                "",
                "",
                0,
                0,
                0,
                0,
            ),
        ],
    )
    conn.executemany(
        "INSERT INTO quests VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("REL", 80500, "quest:80500", 10501, 0, 80501, None, None),
            ("REL", 80501, "quest:80501", 10501, 1, 80501, None, None),
            ("REL", 80502, "quest:80502", 10502, 0, 80501, None, None),
            ("REL", 80509, "quest:80509", 10509, 0, 80501, None, None),
            ("REL", 80601, "quest:80601", None, 0, 80601, None, None),
            ("REL", 80602, "quest:80602", None, 0, 80601, None, None),
            ("REL", 80603, "quest:80603", None, 0, 80601, None, None),
        ],
    )
    conn.commit()
    conn.close()

    with BundleSearcher(bundle_dir, manifest_sha256=None) as searcher:
        dlg = searcher.dialogue

        ch_finale = dlg.get_chapter(10501, channel="REL", locale="CHS")
        ch_afterword = dlg.get_chapter(10509, channel="REL", locale="CHS")
        assert [s.chapter_id for s in ch_finale.sibling_chapters] == [10501, 10502, 10509]
        assert [s.chapter_id for s in ch_afterword.sibling_chapters] == [10501, 10502, 10509]
        assert ch_finale.sibling_relation == "series"
        assert ch_afterword.sibling_relation == "series"
        assert ch_finale.sibling_chapters[0].primary_quest_title == "真正的终局任务"

        aq_only_hits = dlg.autocomplete_collections(
            "魔神独有支线", channel="REL", locale="CHS", quest_family="WQ"
        )
        assert not any(h.match_kind == "series" and h.series_id == 80601 for h in aq_only_hits)

        wq_hits = dlg.autocomplete_collections(
            "世界后续", channel="REL", locale="CHS", quest_family="WQ"
        )
        series_80601_hits = [
            h for h in wq_hits if h.match_kind == "series" and h.series_id == 80601
        ]
        assert len(series_80601_hits) == 1
        assert series_80601_hits[0].quest_family == "WQ"
