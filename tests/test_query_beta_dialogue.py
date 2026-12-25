from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from click.testing import CliRunner

from homodgcat.bundle.manifest import build_manifest, write_manifest
from homodgcat.bundle.models import (
    LOCALE_CHS,
    LOCALE_EN,
    REF_KIND_DIALOGUE,
    REF_KIND_NONE,
    SQLITE_FILENAME,
    TEXT_SOURCE_SUBTITLE,
    TEXT_SOURCE_TEXTMAP,
    EffectiveLatest,
    EffectiveLatestChannel,
)
from homodgcat.cli.main import main as cli_main
from homodgcat.core.tokenize import normalize_for_search
from homodgcat.core.types import Channel
from homodgcat.core.version import encode_version
from homodgcat.pipeline.schema_sql import INDEXES_DDL, TABLES_DDL
from homodgcat.pipeline.tantivy_writer import build_tantivy_indexes
from homodgcat.query import (
    AddedChange,
    BundleSearcher,
    DocKeysRequest,
    ExactQuery,
    ExactTerm,
    FuzzyQuery,
    ModifiedChange,
    QuestCollectionContent,
    SearchRequest,
)


def _create_empty_db(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON")
    for ddl in (*TABLES_DDL, *INDEXES_DDL):
        conn.execute(ddl)
    return conn


def _insert_base_versions_and_texts(
    conn: sqlite3.Connection,
    *,
    has_beta: bool,
    rel_dialogue: bool,
    beta_dialogue: bool,
) -> None:
    v_rel_prev = encode_version("7.2")
    v_rel = encode_version("7.3")
    v_beta = encode_version("7.3.50")
    versions: list[tuple[int, str, str, int, int, int, int]] = [
        (v_rel_prev, "7.2", "REL", 0, 1, 1, 1),
        (v_rel, "7.3", "REL", 1, 1, 1, 1),
    ]
    if has_beta:
        versions.append((v_beta, "7.3.50", "BETA", 2, 1, 1, 1))
    conn.executemany(
        "INSERT INTO versions VALUES (?, ?, ?, ?, ?, ?, ?)",
        versions,
    )
    conn.execute("INSERT INTO version_spans VALUES (1, '7.2-7.3', '7.2-7.3.50')")
    conn.execute("INSERT INTO version_spans VALUES (2, '7.3', '7.3-7.3.50')")
    conn.execute("INSERT INTO version_spans VALUES (3, '', '7.3.50')")

    rel_ref_shared = REF_KIND_DIALOGUE if rel_dialogue else REF_KIND_NONE
    beta_ref_shared = REF_KIND_DIALOGUE if beta_dialogue else REF_KIND_NONE
    beta_ref_beta_only = REF_KIND_DIALOGUE if beta_dialogue else REF_KIND_NONE
    in_beta = 1 if has_beta else 0

    distinct_rows = [
        (1, LOCALE_CHS, TEXT_SOURCE_TEXTMAP, "共享星光台词", "", v_rel, 1, in_beta, 1),
        (2, LOCALE_EN, TEXT_SOURCE_TEXTMAP, "Shared starlight line", "", v_rel, 1, in_beta, 1),
        (3, LOCALE_CHS, TEXT_SOURCE_TEXTMAP, "旧版测试服台词", "", v_rel, 1, 0, 1),
        (4, LOCALE_EN, TEXT_SOURCE_TEXTMAP, "Old beta line", "", v_rel, 1, 0, 1),
        (5, LOCALE_CHS, TEXT_SOURCE_TEXTMAP, "新版测试服台词", "", v_beta, 0, in_beta, 0),
        (6, LOCALE_EN, TEXT_SOURCE_TEXTMAP, "New beta line", "", v_beta, 0, in_beta, 0),
        (7, LOCALE_CHS, TEXT_SOURCE_TEXTMAP, "测试服新增池台词", "", v_beta, 0, in_beta, 0),
        (8, LOCALE_EN, TEXT_SOURCE_TEXTMAP, "Beta pool line", "", v_beta, 0, in_beta, 0),
        (9, LOCALE_CHS, TEXT_SOURCE_SUBTITLE, "共享过场字幕", "", v_rel, 1, in_beta, 1),
        (10, LOCALE_EN, TEXT_SOURCE_SUBTITLE, "Shared cutscene subtitle", "", v_rel, 1, in_beta, 1),
        (11, LOCALE_CHS, TEXT_SOURCE_TEXTMAP, "正式服专属台词", "", v_rel, 1, in_beta, 1),
        (12, LOCALE_EN, TEXT_SOURCE_TEXTMAP, "Rel exclusive line", "", v_rel, 1, in_beta, 1),
    ]
    conn.executemany(
        "INSERT INTO distinct_texts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        distinct_rows,
    )

    text_records = [
        (
            1,
            LOCALE_CHS,
            TEXT_SOURCE_TEXTMAP,
            "k_shared",
            v_rel,
            2,
            1,
            in_beta,
            1,
            rel_ref_shared,
            beta_ref_shared,
        ),
        (
            2,
            LOCALE_EN,
            TEXT_SOURCE_TEXTMAP,
            "k_shared",
            v_rel,
            2,
            1,
            in_beta,
            1,
            rel_ref_shared,
            beta_ref_shared,
        ),
        (
            3,
            LOCALE_CHS,
            TEXT_SOURCE_TEXTMAP,
            "k_beta_mod",
            v_rel,
            2,
            1,
            0,
            1,
            REF_KIND_NONE,
            REF_KIND_NONE,
        ),
        (
            4,
            LOCALE_EN,
            TEXT_SOURCE_TEXTMAP,
            "k_beta_mod",
            v_rel,
            2,
            1,
            0,
            1,
            REF_KIND_NONE,
            REF_KIND_NONE,
        ),
        (
            5,
            LOCALE_CHS,
            TEXT_SOURCE_TEXTMAP,
            "k_beta_mod",
            v_beta,
            3,
            0,
            in_beta,
            0,
            REF_KIND_NONE,
            beta_ref_beta_only,
        ),
        (
            6,
            LOCALE_EN,
            TEXT_SOURCE_TEXTMAP,
            "k_beta_mod",
            v_beta,
            3,
            0,
            in_beta,
            0,
            REF_KIND_NONE,
            beta_ref_beta_only,
        ),
        (
            7,
            LOCALE_CHS,
            TEXT_SOURCE_TEXTMAP,
            "k_beta_pool",
            v_beta,
            3,
            0,
            in_beta,
            0,
            REF_KIND_NONE,
            beta_ref_beta_only,
        ),
        (
            8,
            LOCALE_EN,
            TEXT_SOURCE_TEXTMAP,
            "k_beta_pool",
            v_beta,
            3,
            0,
            in_beta,
            0,
            REF_KIND_NONE,
            beta_ref_beta_only,
        ),
        (
            9,
            LOCALE_CHS,
            TEXT_SOURCE_SUBTITLE,
            "sub_shared",
            v_rel,
            2,
            1,
            in_beta,
            1,
            REF_KIND_NONE,
            REF_KIND_NONE,
        ),
        (
            10,
            LOCALE_EN,
            TEXT_SOURCE_SUBTITLE,
            "sub_shared",
            v_rel,
            2,
            1,
            in_beta,
            1,
            REF_KIND_NONE,
            REF_KIND_NONE,
        ),
        (
            11,
            LOCALE_CHS,
            TEXT_SOURCE_TEXTMAP,
            "k_rel_only",
            v_rel,
            2,
            1,
            in_beta,
            1,
            rel_ref_shared,
            REF_KIND_NONE,
        ),
        (
            12,
            LOCALE_EN,
            TEXT_SOURCE_TEXTMAP,
            "k_rel_only",
            v_rel,
            2,
            1,
            in_beta,
            1,
            rel_ref_shared,
            REF_KIND_NONE,
        ),
    ]
    conn.executemany(
        "INSERT INTO text_records VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        text_records,
    )

    if has_beta:
        conn.executemany(
            "INSERT INTO changelog_entries VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                ("REL", LOCALE_CHS, TEXT_SOURCE_TEXTMAP, "k_rel_only", "added", None, 11, ""),
                ("REL", LOCALE_EN, TEXT_SOURCE_TEXTMAP, "k_rel_only", "added", None, 12, ""),
                ("BETA", LOCALE_CHS, TEXT_SOURCE_TEXTMAP, "k_beta_mod", "modified", 3, 5, ""),
                ("BETA", LOCALE_EN, TEXT_SOURCE_TEXTMAP, "k_beta_mod", "modified", 4, 6, ""),
                ("BETA", LOCALE_CHS, TEXT_SOURCE_TEXTMAP, "k_beta_pool", "added", None, 7, ""),
                ("BETA", LOCALE_EN, TEXT_SOURCE_TEXTMAP, "k_beta_pool", "added", None, 8, ""),
            ],
        )


def _insert_dialogue_data(
    conn: sqlite3.Connection,
    *,
    rel_dialogue: bool,
    beta_dialogue: bool,
) -> None:
    if not rel_dialogue and not beta_dialogue:
        return
    conn.execute("INSERT INTO talk_role_types VALUES (1, 'TALK_ROLE_NPC')")

    speakers_rows = [
        (
            1,
            "正式服角色",
            "RelSpeaker",
            normalize_for_search("正式服角色"),
            normalize_for_search("RelSpeaker"),
            1 if rel_dialogue else 0,
            0,
            '["TALK_ROLE_NPC"]' if rel_dialogue else "[]",
            "[]",
            "[1001]" if rel_dialogue else "[]",
            "[]",
            2 if rel_dialogue else 0,
            0,
            0,
            0,
            0,
            0,
        ),
        (
            2,
            "测试服主角",
            "BetaHero",
            normalize_for_search("测试服主角"),
            normalize_for_search("BetaHero"),
            0,
            1 if beta_dialogue else 0,
            "[]",
            '["TALK_ROLE_NPC"]' if beta_dialogue else "[]",
            "[]",
            "[2002]" if beta_dialogue else "[]",
            0,
            3 if beta_dialogue else 0,
            0,
            0,
            0,
            0,
        ),
        (
            3,
            "元数据幽灵",
            "MetaGhost",
            normalize_for_search("元数据幽灵"),
            normalize_for_search("MetaGhost"),
            0,
            0,
            "[]",
            "[]",
            "[]",
            "[]",
            0,
            0,
            0,
            0,
            0,
            0,
        ),
        (
            4,
            "元数据阿尔法",
            "AlphaMeta",
            normalize_for_search("元数据阿尔法"),
            normalize_for_search("AlphaMeta"),
            0,
            0,
            "[]",
            "[]",
            "[]",
            "[]",
            0,
            0,
            0,
            0,
            0,
            0,
        ),
    ]
    conn.executemany(
        "INSERT INTO speakers VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        speakers_rows,
    )

    if rel_dialogue:
        conn.execute(
            "INSERT INTO activities VALUES (?, ?, ?, ?, ?, ?, 0)",
            (
                "REL",
                500,
                "正式服活动",
                "Rel Event",
                normalize_for_search("正式服活动"),
                normalize_for_search("Rel Event"),
            ),
        )
        conn.execute(
            "INSERT INTO chapters VALUES "
            "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)",
            (
                "REL",
                10,
                "AQ",
                None,
                1,
                "",
                "",
                "",
                "",
                "第一章",
                "Chapter I",
                normalize_for_search("第一章"),
                normalize_for_search("Chapter I"),
                "正式服章节",
                "Rel Chapter",
                normalize_for_search("正式服章节"),
                normalize_for_search("Rel Chapter"),
                1,
                1,
                2,
                0,
            ),
        )
        conn.execute(
            "INSERT INTO dialogue_collections VALUES "
            "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)",
            (
                "REL",
                "quest:100",
                "quest",
                "AQ",
                100,
                100,
                "正式服任务",
                "Rel Quest",
                normalize_for_search("正式服任务"),
                normalize_for_search("Rel Quest"),
                "正式服描述",
                "Rel desc",
                2,
                1,
                0,
            ),
        )
        conn.execute(
            "INSERT INTO activity_links VALUES ('REL', 500, 'chapter', '10')",
        )
        conn.execute(
            "INSERT INTO quests VALUES ('REL', 100, 'quest:100', 10, 0, 1, 'RelTag', 500)",
        )
        conn.execute(
            "INSERT INTO subquests VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("REL", 10001, 100, 1, "步骤描述", "Step desc", "目标", "Objective"),
        )
        conn.execute(
            "INSERT INTO quest_subtitles VALUES "
            "('REL', 100, 10001, 9001, 'sub_shared', 0, 9, 10, NULL)",
        )
        conn.execute(
            "INSERT INTO conversations "
            "(conversation_id, conv_key, collection_id, subquest_id, source_kind, "
            "talk_id, talk_type, seq_idx, line_count, in_rel, in_beta) VALUES "
            "(1, 'talk:1001', 'quest:100', 10001, 'talk', 1001, 'QUEST', 0, 2, 1, 0)",
        )
        conn.executemany(
            "INSERT INTO dialogue_lines VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    1,
                    1,
                    "quest:100",
                    0,
                    100101,
                    "k_shared",
                    1,
                    2,
                    1,
                    None,
                    None,
                    1,
                    "1001",
                    0,
                    "",
                    1,
                    0,
                ),
                (
                    2,
                    1,
                    "quest:100",
                    1,
                    100102,
                    "k_rel_only",
                    11,
                    12,
                    1,
                    None,
                    None,
                    1,
                    "1001",
                    0,
                    "",
                    1,
                    0,
                ),
            ],
        )
        conn.execute(
            "INSERT INTO collection_speaker_counts VALUES ('REL', 'quest:100', 1, 2, 0, 0, '', '')",
        )
        conn.execute(
            "INSERT INTO dialogue_changelog_lines VALUES ('REL', 2, 'added', 'added', NULL, NULL)",
        )
        conn.execute(
            "INSERT INTO dialogue_changelog_collections VALUES "
            "('REL', 'quest:100', 1, 2, 2, 0, 0, 0)",
        )
        conn.execute(
            "INSERT INTO dialogue_changelog_speakers VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("REL", "quest:100", 1, 2, 2, 0, 0, 0, 0, 0, "", ""),
        )

    if beta_dialogue:
        conn.execute(
            "INSERT INTO activities VALUES (?, ?, ?, ?, ?, ?, 1)",
            (
                "BETA",
                600,
                "测试服活动",
                "Beta Event",
                normalize_for_search("测试服活动"),
                normalize_for_search("Beta Event"),
            ),
        )
        conn.execute(
            "INSERT INTO chapters VALUES "
            "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
            (
                "BETA",
                20,
                "AQ",
                None,
                2,
                "",
                "",
                "",
                "",
                "第二章",
                "Chapter II",
                normalize_for_search("第二章"),
                normalize_for_search("Chapter II"),
                "测试服章节",
                "Beta Chapter",
                normalize_for_search("测试服章节"),
                normalize_for_search("Beta Chapter"),
                3,
                1,
                2,
                8,
            ),
        )
        conn.executemany(
            "INSERT INTO dialogue_collections VALUES "
            "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)",
            [
                (
                    "BETA",
                    "quest:200",
                    "quest",
                    "AQ",
                    200,
                    200,
                    "测试服混合任务",
                    "Beta Mixed Quest",
                    normalize_for_search("测试服混合任务"),
                    normalize_for_search("Beta Mixed Quest"),
                    "混合描述",
                    "Mixed desc",
                    2,
                    1,
                    3,
                ),
                (
                    "BETA",
                    "quest:201",
                    "quest",
                    "AQ",
                    201,
                    201,
                    "测试服保密任务",
                    "Beta Redacted Quest",
                    normalize_for_search("测试服保密任务"),
                    normalize_for_search("Beta Redacted Quest"),
                    "保密描述",
                    "Redacted desc",
                    0,
                    0,
                    5,
                ),
                (
                    "BETA",
                    "quest:202",
                    "quest",
                    "AQ",
                    202,
                    202,
                    "测试服空白任务",
                    "Beta Empty Quest",
                    normalize_for_search("测试服空白任务"),
                    normalize_for_search("Beta Empty Quest"),
                    "",
                    "",
                    0,
                    0,
                    0,
                ),
                (
                    "BETA",
                    "global_dialog",
                    "global_dialog",
                    None,
                    999,
                    None,
                    "全局对话池",
                    "Global Dialog",
                    normalize_for_search("全局对话池"),
                    normalize_for_search("Global Dialog"),
                    "",
                    "",
                    1,
                    1,
                    2,
                ),
                (
                    "BETA",
                    "activity_talk:600",
                    "activity_talk",
                    None,
                    600,
                    600,
                    "测试服活动直属对话",
                    "Beta Event Direct Talks",
                    normalize_for_search("测试服活动直属对话"),
                    normalize_for_search("Beta Event Direct Talks"),
                    "",
                    "",
                    0,
                    0,
                    0,
                ),
            ],
        )
        conn.executemany(
            "INSERT INTO activity_links VALUES (?, ?, ?, ?)",
            [
                ("BETA", 600, "chapter", "20"),
                ("BETA", 600, "quest", "200"),
                ("BETA", 600, "activity_talk", "activity_talk:600"),
            ],
        )
        conn.executemany(
            "INSERT INTO quests VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                ("BETA", 200, "quest:200", 20, 0, 2, "BetaMixedTag", 600),
                ("BETA", 201, "quest:201", 20, 1, 2, "BetaRedactedTag", None),
                ("BETA", 202, "quest:202", 20, 2, 2, None, None),
            ],
        )
        conn.execute(
            "INSERT INTO subquests VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("BETA", 20001, 200, 1, "测试步骤", "Beta step", "测试目标", "Beta obj"),
        )
        conn.execute(
            "INSERT INTO quest_subtitles VALUES "
            "('BETA', 200, 20001, 9002, 'sub_shared', 0, 9, 10, NULL)",
        )
        conn.executemany(
            "INSERT INTO conversations "
            "(conversation_id, conv_key, collection_id, subquest_id, source_kind, "
            "talk_id, talk_type, seq_idx, line_count, in_rel, in_beta) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (2, "talk:2001", "quest:200", 20001, "talk", 2001, "QUEST", 0, 2, 0, 1),
                (
                    3,
                    "global:7001",
                    "global_dialog",
                    None,
                    "global_dialog",
                    None,
                    None,
                    0,
                    1,
                    0,
                    1,
                ),
            ],
        )
        conn.executemany(
            "INSERT INTO dialogue_lines VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    3,
                    2,
                    "quest:200",
                    0,
                    200101,
                    "k_shared",
                    1,
                    2,
                    2,
                    None,
                    None,
                    1,
                    "2002",
                    0,
                    "",
                    0,
                    1,
                ),
                (
                    4,
                    2,
                    "quest:200",
                    1,
                    200102,
                    "k_beta_mod",
                    5,
                    6,
                    2,
                    None,
                    None,
                    1,
                    "2002",
                    0,
                    "",
                    0,
                    1,
                ),
                (
                    5,
                    3,
                    "global_dialog",
                    0,
                    700101,
                    "k_beta_pool",
                    7,
                    8,
                    2,
                    None,
                    None,
                    1,
                    "2002",
                    0,
                    "",
                    0,
                    1,
                ),
            ],
        )
        conn.executemany(
            "INSERT INTO collection_speaker_counts VALUES (?, ?, ?, ?, 0, ?, ?, ?)",
            [
                ("BETA", "quest:200", 2, 2, 0, "", ""),
                ("BETA", "quest:200", 3, 0, 1, "", ""),
                ("BETA", "quest:201", 2, 0, 1, "", ""),
                ("BETA", "quest:201", 3, 0, 1, "", ""),
                ("BETA", "quest:201", 4, 0, 1, "", ""),
                ("BETA", "global_dialog", 2, 1, 0, "", ""),
            ],
        )
        conn.executemany(
            "INSERT INTO dialogue_changelog_lines VALUES (?, ?, ?, ?, ?, ?)",
            [
                ("BETA", 4, "modified", "modified", 3, 4),
                ("BETA", 5, "added", "added", None, None),
            ],
        )
        conn.executemany(
            "INSERT INTO dialogue_changelog_collections VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                ("BETA", "quest:200", 0, 1, 1, 1, 1, 2),
                ("BETA", "quest:201", 1, 0, 0, 0, 0, 5),
                ("BETA", "global_dialog", 0, 1, 1, 0, 0, 2),
            ],
        )
        conn.executemany(
            "INSERT INTO dialogue_changelog_speakers VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                ("BETA", "quest:200", 2, 1, 1, 0, 0, 1, 1, 0, "", ""),
                ("BETA", "quest:200", 3, 0, 0, 0, 0, 0, 0, 1, "", ""),
                ("BETA", "quest:201", 2, 0, 0, 0, 0, 0, 0, 1, "", ""),
                ("BETA", "quest:201", 3, 0, 0, 0, 0, 0, 0, 1, "", ""),
                ("BETA", "quest:201", 4, 0, 0, 0, 0, 0, 0, 1, "", ""),
                ("BETA", "global_dialog", 2, 1, 1, 0, 0, 0, 0, 0, "", ""),
            ],
        )


def _build_fixture_bundle(
    bundle_dir: Path,
    *,
    has_beta: bool = True,
    rel_dialogue: bool = True,
    beta_dialogue: bool = True,
) -> Path:
    bundle_dir.mkdir(parents=True, exist_ok=True)
    sqlite_path = bundle_dir / SQLITE_FILENAME
    conn = _create_empty_db(sqlite_path)
    try:
        _insert_base_versions_and_texts(
            conn,
            has_beta=has_beta,
            rel_dialogue=rel_dialogue,
            beta_dialogue=beta_dialogue,
        )
        _insert_dialogue_data(
            conn,
            rel_dialogue=rel_dialogue,
            beta_dialogue=beta_dialogue,
        )
        conn.commit()
        fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
        assert fk_errors == []
    finally:
        conn.close()

    build_tantivy_indexes(bundle_dir, sqlite_path, num_threads=1, max_workers=1)
    effective = EffectiveLatest(
        rel=EffectiveLatestChannel(
            textmap="7.3",
            readable="7.3",
            subtitle="7.3",
            dialogue="7.3" if rel_dialogue else None,
        ),
        beta=(
            EffectiveLatestChannel(
                textmap="7.3.50",
                readable="7.3.50",
                subtitle="7.3.50",
                dialogue="7.3.50" if beta_dialogue else None,
            )
            if has_beta
            else None
        ),
    )
    bundle_manifest = build_manifest(
        bundle_dir=bundle_dir,
        latest_rel="7.3",
        previous_rel="7.2",
        latest_beta="7.3.50" if has_beta else None,
        previous_beta_base="7.3" if has_beta else None,
        effective_latest=effective,
        built_at_utc="2026-12-15T00:00:00Z",
        max_workers=1,
    )
    write_manifest(bundle_dir, bundle_manifest)
    return bundle_dir


def test_tantivy_and_text_channel_isolation_on_shared_doc_ids(tmp_path: Path) -> None:
    bundle_dir = _build_fixture_bundle(tmp_path / "dual_bundle")
    with BundleSearcher(bundle_dir, manifest_sha256=None) as searcher:
        beta_speaker_hits = searcher.text.search(
            SearchRequest(channel="BETA", locale="EN", speaker_name="BetaHero")
        )
        assert [h.doc_id for h in beta_speaker_hits.hits] == [6, 8, 2]
        shared_hit = next(h for h in beta_speaker_hits.hits if h.doc_id == 2)
        assert len(shared_hit.keys) == 1
        assert [ref.collection_id for ref in shared_hit.keys[0].dialogue_refs] == ["quest:200"]
        assert shared_hit.keys[0].dialogue_refs[0].speaker_name == "BetaHero"
        assert shared_hit.keys[0].dialogue_refs[0].activity_id == 600
        assert shared_hit.keys[0].dialogue_refs[0].activity_title == "Beta Event"

        rel_with_beta_speaker = searcher.text.search(
            SearchRequest(channel="REL", locale="EN", speaker_name="BetaHero")
        )
        assert rel_with_beta_speaker.total == 0

        for rel_req in (
            SearchRequest(channel="REL", locale="EN", talk_role_id="2002"),
            SearchRequest(channel="REL", locale="EN", collection_id="quest:200"),
            SearchRequest(channel="REL", locale="EN", chapter_id=20),
            SearchRequest(channel="REL", locale="EN", activity_id=600),
        ):
            assert searcher.text.search(rel_req).total == 0

        for beta_req in (
            SearchRequest(channel="BETA", locale="EN", talk_role_id="1001"),
            SearchRequest(channel="BETA", locale="EN", collection_id="quest:100"),
            SearchRequest(channel="BETA", locale="EN", chapter_id=10),
            SearchRequest(channel="BETA", locale="EN", activity_id=500),
            SearchRequest(channel="BETA", locale="EN", speaker_name="RelSpeaker"),
            SearchRequest(channel="BETA", locale="EN", speaker_name="MetaGhost"),
        ):
            assert searcher.text.search(beta_req).total == 0

        for beta_container_req in (
            SearchRequest(channel="BETA", locale="EN", talk_role_id="2002"),
            SearchRequest(channel="BETA", locale="EN", collection_id="quest:200"),
            SearchRequest(channel="BETA", locale="EN", chapter_id=20),
            SearchRequest(channel="BETA", locale="EN", activity_id=600),
        ):
            res = searcher.text.search(beta_container_req)
            assert 2 in [h.doc_id for h in res.hits]

        beta_sub = searcher.text.search(
            SearchRequest(
                channel="BETA",
                locale="EN",
                text_sources=["Subtitle"],
                chapter_id=20,
            )
        )
        assert [h.doc_id for h in beta_sub.hits] == [10]
        assert beta_sub.hits[0].keys[0].dialogue_refs[0].collection_id == "quest:200"
        assert beta_sub.hits[0].keys[0].dialogue_refs[0].source_kind == "subtitle"

        rel_sub_beta_ch = searcher.text.search(
            SearchRequest(
                channel="REL",
                locale="EN",
                text_sources=["Subtitle"],
                chapter_id=20,
            )
        )
        assert rel_sub_beta_ch.total == 0

        doc_keys_beta = searcher.text.doc_keys(
            DocKeysRequest(doc_id=2, channel="BETA", collection_id="quest:200")
        )
        assert doc_keys_beta.total == 1
        assert doc_keys_beta.keys[0].dialogue_refs[0].collection_id == "quest:200"

        doc_keys_rel_cross = searcher.text.doc_keys(
            DocKeysRequest(doc_id=2, channel="REL", collection_id="quest:200")
        )
        assert doc_keys_rel_cross.total == 0

        lookup_beta = searcher.text.lookup_key("k_shared", locale="EN", channel="BETA")
        assert lookup_beta.total == 1
        assert lookup_beta.hits[0].keys[0].dialogue_refs[0].collection_id == "quest:200"

        lookup_rel = searcher.text.lookup_key("k_shared", locale="EN", channel="REL")
        assert lookup_rel.total == 1
        assert lookup_rel.hits[0].keys[0].dialogue_refs[0].collection_id == "quest:100"

        exact_beta_ref = searcher.text.search(
            SearchRequest(
                channel="BETA",
                locale="EN",
                query=ExactQuery(expr=ExactTerm(text="New beta")),
                ref_kinds=["dialogue"],
            )
        )
        assert [h.doc_id for h in exact_beta_ref.hits] == [6]

        beta_cl_mod = searcher.text.search(
            SearchRequest(
                channel="BETA",
                locale="EN",
                changelog="modified",
                speaker_name="BetaHero",
                collection_id="quest:200",
            )
        )
        assert [h.doc_id for h in beta_cl_mod.hits] == [6]
        assert isinstance(beta_cl_mod.hits[0].change, ModifiedChange)

        beta_cl_all = searcher.text.search(
            SearchRequest(
                channel="BETA",
                locale="EN",
                changelog="all",
                speaker_name="BetaHero",
            )
        )
        assert {h.doc_id for h in beta_cl_all.hits} == {6, 8}


def test_autocomplete_channel_scoping_and_metadata_speaker_exclusion(tmp_path: Path) -> None:
    bundle_dir = _build_fixture_bundle(tmp_path / "autocomplete_bundle")
    with BundleSearcher(bundle_dir, manifest_sha256=None) as searcher:
        beta_speakers = searcher.dialogue.autocomplete_speakers("Beta", channel="BETA", locale="EN")
        assert [s.name for s in beta_speakers] == ["BetaHero"]
        assert beta_speakers[0].line_count == 3
        assert beta_speakers[0].talk_role_ids == [2002]

        assert searcher.dialogue.autocomplete_speakers("Meta", channel="BETA", locale="EN") == []
        assert searcher.dialogue.autocomplete_speakers("Meta", channel="REL", locale="EN") == []
        assert searcher.dialogue.autocomplete_speakers("Rel", channel="BETA", locale="EN") == []
        assert searcher.dialogue.autocomplete_speakers("Beta", channel="REL", locale="EN") == []

        rel_speakers = searcher.dialogue.autocomplete_speakers("1001", channel="REL", locale="EN")
        assert [s.name for s in rel_speakers] == ["RelSpeaker"]

        beta_colls = searcher.dialogue.autocomplete_collections("Beta", channel="BETA", locale="EN")
        hit_ids = {hit.collection_id for hit in beta_colls if hit.collection_id is not None}
        assert "quest:200" in hit_ids
        assert "quest:201" in hit_ids
        assert any(hit.match_kind == "chapter" and hit.chapter_id == 20 for hit in beta_colls)
        assert any(
            hit.match_kind == "activity"
            and hit.activity_id == 600
            and hit.direct_collection_id == "activity_talk:600"
            for hit in beta_colls
        )
        assert searcher.dialogue.autocomplete_collections("Rel", channel="BETA", locale="EN") == []
        assert searcher.dialogue.autocomplete_collections("Beta", channel="REL", locale="EN") == []


def test_dialogue_service_beta_browsing_redaction_and_changelogs(tmp_path: Path) -> None:
    bundle_dir = _build_fixture_bundle(tmp_path / "dialogue_bundle")
    with BundleSearcher(bundle_dir, manifest_sha256=None) as searcher:
        dlg = searcher.dialogue
        assert dlg.has_dialogue("REL") is True
        assert dlg.has_dialogue("BETA") is True

        beta_counts = dlg.browse_counts(channel="BETA")
        assert beta_counts.chapters == 1
        assert beta_counts.quests == 3
        assert beta_counts.non_empty_quests == 2
        assert beta_counts.quest_tags == 2
        assert beta_counts.activities == 1
        assert beta_counts.pools == 1

        rel_counts = dlg.browse_counts(channel="REL")
        assert rel_counts.quests == 1
        assert rel_counts.non_empty_quests == 1

        non_empty_page = dlg.list_quests(channel="BETA", locale="EN", include_empty=False)
        assert non_empty_page.channel == "BETA"
        assert non_empty_page.total == 2
        assert [(q.collection_id, q.redacted_line_count) for q in non_empty_page.quests] == [
            ("quest:200", 3),
            ("quest:201", 5),
        ]

        chapter_resp = dlg.get_chapter(20, channel="BETA", locale="EN")
        assert chapter_resp.channel == "BETA"
        assert chapter_resp.chapter.redacted_line_count == 8
        assert [(q.quest_id, q.redacted_line_count) for q in chapter_resp.quests] == [
            (200, 3),
            (201, 5),
            (202, 0),
        ]
        assert [
            (spk.name, spk.line_count, spk.is_metadata_fallback) for spk in chapter_resp.speakers
        ] == [
            ("BetaHero", 2, False),
            ("AlphaMeta", 0, True),
            ("MetaGhost", 0, True),
        ]

        with pytest.raises(KeyError):
            dlg.get_chapter(20, channel="REL", locale="EN")

        redacted_detail = dlg.get_collection("quest:201", channel="BETA", locale="EN")
        assert redacted_detail.channel == "BETA"
        assert redacted_detail.collection.redacted_line_count == 5
        assert redacted_detail.changelog_redacted_line_count == 5
        assert [
            (spk.name, spk.line_count, spk.is_metadata_fallback) for spk in redacted_detail.speakers
        ] == [
            ("AlphaMeta", 0, True),
            ("BetaHero", 0, True),
            ("MetaGhost", 0, True),
        ]

        mixed_content = dlg.get_collection_content(
            "quest:200", channel="BETA", locale="EN", include_changes=True
        )
        assert isinstance(mixed_content, QuestCollectionContent)
        assert mixed_content.channel == "BETA"
        lines = mixed_content.subquests[0].conversations[0].lines
        assert lines[0].change is None
        assert isinstance(lines[1].change, ModifiedChange)
        assert lines[1].change.old_doc_id == 4

        rel_content = dlg.get_collection_content(
            "quest:100", channel="REL", locale="EN", include_changes=True
        )
        assert isinstance(rel_content, QuestCollectionContent)
        assert isinstance(rel_content.subquests[0].conversations[0].lines[1].change, AddedChange)

        pool_page = dlg.get_pool_page("global_dialog", channel="BETA", locale="EN")
        assert pool_page.channel == "BETA"
        assert pool_page.total_conversations == 1
        assert pool_page.conversations[0].conversation_key == "global:7001"

        pool_win = dlg.get_pool_window("global_dialog", 700101, channel="BETA", locale="EN")
        assert pool_win.channel == "BETA"
        assert pool_win.target_conversation_key == "global:7001"

        conv = dlg.get_conversation("talk:2001", channel="BETA", locale="EN")
        assert conv.channel == "BETA"
        assert conv.collection_title == "Beta Mixed Quest"
        assert conv.activity_title == "Beta Event"
        with pytest.raises(KeyError):
            dlg.get_conversation("talk:2001", channel="REL", locale="EN")

        act = dlg.get_activity(600, channel="BETA", locale="EN")
        assert act.channel == "BETA"
        assert act.title == "Beta Event"
        assert act.direct_talks is not None
        assert act.direct_talks.collection_id == "activity_talk:600"

        tag_resp = dlg.get_quest_tag("BetaRedactedTag", channel="BETA", locale="EN")
        assert tag_resp.channel == "BETA"
        assert tag_resp.quests[0].redacted_line_count == 5

        summary_beta = dlg.changelog_summary_counts(channel="BETA")
        assert summary_beta.collections_chs == 3
        assert summary_beta.collections_en == 3
        assert summary_beta.added_speakers_chs == 3
        assert summary_beta.added_speakers_en == 3

        summary_rel = dlg.changelog_summary_counts(channel="REL")
        assert summary_rel.collections_en == 1
        assert summary_rel.added_speakers_en == 1

        cl_tags_beta = dlg.changelog_quest_tags(channel="BETA", locale="EN")
        assert {tag.tag for tag in cl_tags_beta} == {"BetaMixedTag", "BetaRedactedTag"}

        cl_beta = dlg.changelog(channel="BETA", locale="EN")
        assert cl_beta.channel == "BETA"
        assert cl_beta.from_version == "7.3"
        assert cl_beta.to_version == "7.3.50"
        by_cid = {entry.collection.collection_id: entry for entry in cl_beta.entries}
        assert set(by_cid) == {"quest:200", "quest:201", "global_dialog"}
        assert by_cid["quest:200"].collection.redacted_line_count == 3
        assert by_cid["quest:200"].redacted_line_count == 2
        assert [
            (s.name, s.line_count, s.is_metadata_fallback)
            for s in by_cid["quest:200"].added_speakers
        ] == [("BetaHero", 1, False), ("MetaGhost", 0, True)]
        assert [
            (s.name, s.line_count, s.is_metadata_fallback)
            for s in by_cid["quest:201"].added_speakers
        ] == [
            ("AlphaMeta", 0, True),
            ("BetaHero", 0, True),
            ("MetaGhost", 0, True),
        ]

        cl_beta_added = dlg.changelog(channel="BETA", locale="EN", change_kind="added")
        assert {entry.collection.collection_id for entry in cl_beta_added.entries} == {
            "quest:200",
            "quest:201",
            "global_dialog",
        }

        cl_beta_mod = dlg.changelog(channel="BETA", locale="EN", change_kind="modified")
        assert [entry.collection.collection_id for entry in cl_beta_mod.entries] == ["quest:200"]

        cl_rel = dlg.changelog(channel="REL", locale="EN")
        assert cl_rel.channel == "REL"
        assert cl_rel.from_version == "7.2"
        assert cl_rel.to_version == "7.3"
        assert [entry.collection.collection_id for entry in cl_rel.entries] == ["quest:100"]

        cl_speakers_beta = dlg.changelog_added_speakers(channel="BETA", locale="EN")
        assert [(s.name, s.new_line_count, s.is_metadata_fallback) for s in cl_speakers_beta] == [
            ("BetaHero", 2, False),
            ("AlphaMeta", 0, True),
            ("MetaGhost", 0, True),
        ]

        hero_colls = dlg.changelog_speaker_collections("BetaHero", channel="BETA", locale="EN")
        assert [
            (c.collection_id, c.new_line_count, c.modified_line_count, c.redacted_line_count)
            for c in hero_colls
        ] == [
            ("quest:200", 1, 1, 2),
            ("global_dialog", 1, 0, 2),
            ("quest:201", 0, 0, 5),
        ]

        meta_colls = dlg.changelog_speaker_collections("AlphaMeta", channel="BETA", locale="EN")
        assert [(c.collection_id, c.new_line_count, c.redacted_line_count) for c in meta_colls] == [
            ("quest:201", 0, 5)
        ]


@pytest.mark.parametrize(
    ("rel_dialogue", "beta_dialogue", "missing_channel", "present_channel"),
    [
        (True, False, "BETA", "REL"),
        (False, True, "REL", "BETA"),
    ],
)
def test_symmetric_graceful_degradation(
    tmp_path: Path,
    rel_dialogue: bool,
    beta_dialogue: bool,
    missing_channel: Channel,
    present_channel: Channel,
) -> None:
    bundle_dir = _build_fixture_bundle(
        tmp_path / f"degraded_{present_channel.lower()}",
        has_beta=True,
        rel_dialogue=rel_dialogue,
        beta_dialogue=beta_dialogue,
    )
    with BundleSearcher(bundle_dir, manifest_sha256=None) as searcher:
        assert searcher.dialogue.has_dialogue(present_channel) is True
        assert searcher.dialogue.has_dialogue(missing_channel) is False

        missing_counts = searcher.dialogue.browse_counts(channel=missing_channel)
        assert missing_counts.quests == 0
        assert missing_counts.chapters == 0
        assert searcher.dialogue.list_collections(channel=missing_channel) == []
        assert searcher.dialogue.changelog(channel=missing_channel).entries == []
        assert (
            searcher.dialogue.autocomplete_speakers("a", channel=missing_channel, locale="EN") == []
        )
        assert (
            searcher.dialogue.autocomplete_collections("a", channel=missing_channel, locale="EN")
            == []
        )

        msg = f"Dialogue filters are not available on the {missing_channel}"
        with pytest.raises(ValueError, match=msg):
            searcher.text.search(
                SearchRequest(channel=missing_channel, locale="EN", ref_kinds=["dialogue"])
            )
        with pytest.raises(ValueError, match=msg):
            searcher.text.search(
                SearchRequest(channel=missing_channel, locale="EN", speaker_name="Anyone")
            )
        with pytest.raises(ValueError, match=msg):
            searcher.text.doc_keys(
                DocKeysRequest(doc_id=2, channel=missing_channel, collection_id="quest:100")
            )

        normal_missing = searcher.text.search(
            SearchRequest(
                channel=missing_channel,
                locale="EN",
                query=FuzzyQuery(text="Shared starlight"),
            )
        )
        assert normal_missing.total == 1
        assert normal_missing.hits[0].keys[0].dialogue_refs == []

        normal_present = searcher.text.search(
            SearchRequest(
                channel=present_channel,
                locale="EN",
                query=FuzzyQuery(text="Shared starlight"),
                ref_kinds=["dialogue"],
            )
        )
        assert normal_present.total == 1
        assert len(normal_present.hits[0].keys[0].dialogue_refs) == 1


def test_rel_only_bundle_rejects_beta_channel_on_dialogue_service(tmp_path: Path) -> None:
    bundle_dir = _build_fixture_bundle(
        tmp_path / "rel_only_bundle",
        has_beta=False,
        rel_dialogue=True,
        beta_dialogue=False,
    )
    with BundleSearcher(bundle_dir, manifest_sha256=None) as searcher:
        assert searcher.dialogue.has_dialogue("REL") is True
        assert searcher.dialogue.has_dialogue("BETA") is False
        with pytest.raises(ValueError, match="Bundle does not contain BETA channel data"):
            searcher.dialogue.browse_counts(channel="BETA")
        with pytest.raises(ValueError, match="Bundle does not contain BETA channel data"):
            searcher.dialogue.autocomplete_speakers("Rel", channel="BETA", locale="EN")


def test_cli_inspect_text_and_json_multi_channel_dialogue(tmp_path: Path) -> None:
    bundle_dir = _build_fixture_bundle(tmp_path / "cli_bundle")
    runner = CliRunner()

    text_result = runner.invoke(cli_main, ["inspect", str(bundle_dir)])
    assert text_result.exit_code == 0, text_result.output
    expected_rel = "effective_latest.rel:  textmap=7.3 readable=7.3 subtitle=7.3 dialogue=7.3"
    expected_beta = (
        "effective_latest.beta: textmap=7.3.50 readable=7.3.50 subtitle=7.3.50 dialogue=7.3.50"
    )
    assert expected_rel in text_result.output
    assert expected_beta in text_result.output
    assert "dialogue.rel:" in text_result.output
    assert "dialogue.beta:" in text_result.output
    assert "redacted=3 (10 lines)" in text_result.output
    rel_line = next(line for line in text_result.output.splitlines() if "dialogue.rel:" in line)
    assert "redacted=" not in rel_line

    json_result = runner.invoke(cli_main, ["inspect", str(bundle_dir), "--json"])
    assert json_result.exit_code == 0, json_result.output
    payload = json.loads(json_result.output)
    assert payload["ok"] is True
    assert payload["manifest"]["effective_latest"]["rel"]["dialogue"] == "7.3"
    assert payload["manifest"]["effective_latest"]["beta"]["dialogue"] == "7.3.50"
    dialogue_counts = payload["counts"]["dialogue"]
    assert set(dialogue_counts) == {"REL", "BETA"}
    assert dialogue_counts["REL"]["redacted_collections"] == 0
    assert dialogue_counts["REL"]["redacted_lines"] == 0
    assert dialogue_counts["BETA"]["redacted_collections"] == 3
    assert dialogue_counts["BETA"]["redacted_lines"] == 10


def test_shared_conversation_dedup_renders_channel_specific_context(tmp_path: Path) -> None:
    bundle_dir = tmp_path / "shared_conv_bundle"
    bundle_dir.mkdir(parents=True, exist_ok=True)
    sqlite_path = bundle_dir / SQLITE_FILENAME
    conn = _create_empty_db(sqlite_path)
    try:
        v_rel = encode_version("7.3")
        v_beta = encode_version("7.3.50")
        conn.executemany(
            "INSERT INTO versions VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (v_rel, "7.3", "REL", 0, 1, 1, 1),
                (v_beta, "7.3.50", "BETA", 1, 1, 1, 1),
            ],
        )
        conn.execute("INSERT INTO version_spans VALUES (1, '7.3', '7.3-7.3.50')")
        conn.execute(
            "INSERT INTO distinct_texts VALUES (1, 1, 0, 'Dedup line', '', ?, 1, 1, 1)",
            (v_rel,),
        )
        conn.execute(
            "INSERT INTO text_records VALUES (1, 1, 0, 'k_dedup', ?, 1, 1, 1, 1, 3, 3)",
            (v_rel,),
        )
        conn.execute("INSERT INTO talk_role_types VALUES (1, 'TALK_ROLE_NPC')")
        conn.execute(
            "INSERT INTO speakers VALUES "
            "(1, '共声', 'SharedSpeaker', ?, ?, 1, 1, '[]', '[]', '[]', '[]', 1, 1, 0, 0, 0, 0)",
            (normalize_for_search("共声"), normalize_for_search("SharedSpeaker")),
        )
        conn.executemany(
            "INSERT INTO dialogue_collections VALUES "
            "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)",
            [
                (
                    "REL",
                    "quest:300",
                    "quest",
                    "WQ",
                    300,
                    300,
                    "旧标题",
                    "Rel Title",
                    normalize_for_search("旧标题"),
                    normalize_for_search("Rel Title"),
                    "",
                    "",
                    1,
                    1,
                    0,
                ),
                (
                    "BETA",
                    "quest:300",
                    "quest",
                    "WQ",
                    300,
                    300,
                    "新标题",
                    "Beta Title",
                    normalize_for_search("新标题"),
                    normalize_for_search("Beta Title"),
                    "",
                    "",
                    1,
                    1,
                    0,
                ),
            ],
        )
        conn.executemany(
            "INSERT INTO quests VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                ("REL", 300, "quest:300", None, 0, None, None, None),
                ("BETA", 300, "quest:300", None, 0, None, None, None),
            ],
        )
        conn.execute(
            "INSERT INTO conversations "
            "(conversation_id, conv_key, collection_id, subquest_id, source_kind, "
            "talk_id, talk_type, seq_idx, line_count, in_rel, in_beta) VALUES "
            "(10, 'talk:3001', 'quest:300', NULL, 'talk', 3001, 'QUEST', 0, 1, 1, 1)",
        )
        conn.execute(
            "INSERT INTO dialogue_lines VALUES "
            "(10, 10, 'quest:300', 0, 300101, 'k_dedup', "
            "NULL, 1, 1, NULL, NULL, 1, '3001', 0, '', 1, 1)",
        )
        conn.commit()
    finally:
        conn.close()

    build_tantivy_indexes(bundle_dir, sqlite_path, num_threads=1, max_workers=1)
    bundle_manifest = build_manifest(
        bundle_dir=bundle_dir,
        latest_rel="7.3",
        previous_rel=None,
        latest_beta="7.3.50",
        previous_beta_base="7.3",
        effective_latest=EffectiveLatest(
            rel=EffectiveLatestChannel(textmap="7.3", dialogue="7.3"),
            beta=EffectiveLatestChannel(textmap="7.3.50", dialogue="7.3.50"),
        ),
        built_at_utc="2026-12-15T00:00:00Z",
        max_workers=1,
    )
    write_manifest(bundle_dir, bundle_manifest)

    with BundleSearcher(bundle_dir, manifest_sha256=None) as searcher:
        rel_conv = searcher.dialogue.get_conversation("talk:3001", channel="REL", locale="EN")
        beta_conv = searcher.dialogue.get_conversation("talk:3001", channel="BETA", locale="EN")
        assert rel_conv.channel == "REL"
        assert rel_conv.collection_title == "Rel Title"
        assert beta_conv.channel == "BETA"
        assert beta_conv.collection_title == "Beta Title"
        assert rel_conv.conversation.lines[0].text == "Dedup line"
        assert beta_conv.conversation.lines[0].text == "Dedup line"
