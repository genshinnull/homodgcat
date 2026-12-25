from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from litestar import Litestar
from litestar.testing import AsyncTestClient

from homodgcat.bundle.manifest import build_manifest, compute_file_sha256, write_manifest
from homodgcat.bundle.models import (
    LOCALE_CHS,
    LOCALE_EN,
    MANIFEST_FILENAME,
    REF_KIND_DIALOGUE,
    REF_KIND_NONE,
    SQLITE_FILENAME,
    TEXT_SOURCE_SUBTITLE,
    TEXT_SOURCE_TEXTMAP,
    EffectiveLatest,
    EffectiveLatestChannel,
)
from homodgcat.core.tokenize import normalize_for_search
from homodgcat.core.version import encode_version
from homodgcat.pipeline.schema_sql import INDEXES_DDL, TABLES_DDL
from homodgcat.pipeline.tantivy_writer import build_tantivy_indexes
from homodgcat.query import QueryLimits
from homodgcat.web.app import create_app
from homodgcat.web.codec import (
    decode_dialogue_changelog,
    decode_dialogue_collection,
    decode_dialogue_index,
    decode_doc_keys_request,
    decode_text_search,
    parse_channel,
)
from homodgcat.web.models import WEB_EXPORTED_TYPES, BundleInfo
from homodgcat.web.settings import WebSettings
from homodgcat.web.typegen import render_typescript_types, sync_typescript_types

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
    (public_dir / "favicon.ico").write_bytes(b"\x00\x00\x01\x00ico-stub")
    (public_dir / "favicon.png").write_bytes(b"\x89PNG\r\n\x1a\npng-stub")
    (public_dir / "apple-touch-icon.png").write_bytes(b"\x89PNG\r\n\x1a\napple-stub")
    assets_dir = web_root / "dist"
    (assets_dir / "assets").mkdir(parents=True)
    (assets_dir / "favicon.ico").write_bytes(b"\x00\x00\x01\x00ico-stub")
    (assets_dir / "favicon.png").write_bytes(b"\x89PNG\r\n\x1a\npng-stub")
    (assets_dir / "apple-touch-icon.png").write_bytes(b"\x89PNG\r\n\x1a\napple-stub")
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


def _create_empty_db(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON")
    for ddl in (*TABLES_DDL, *INDEXES_DDL):
        conn.execute(ddl)
    return conn


def _insert_versions_and_texts(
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
    conn.executemany("INSERT INTO versions VALUES (?, ?, ?, ?, ?, ?, ?)", versions)
    conn.execute("INSERT INTO version_spans VALUES (1, '7.2-7.3', '7.2-7.3.50')")
    conn.execute("INSERT INTO version_spans VALUES (2, '7.3', '7.3-7.3.50')")
    conn.execute("INSERT INTO version_spans VALUES (3, '', '7.3.50')")

    rel_ref = REF_KIND_DIALOGUE if rel_dialogue else REF_KIND_NONE
    beta_ref = REF_KIND_DIALOGUE if beta_dialogue else REF_KIND_NONE
    in_beta = 1 if has_beta else 0

    conn.executemany(
        "INSERT INTO distinct_texts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (1, LOCALE_CHS, TEXT_SOURCE_TEXTMAP, "共享星光台词", "", v_rel, 1, in_beta, 1),
            (2, LOCALE_EN, TEXT_SOURCE_TEXTMAP, "Shared starlight line", "", v_rel, 1, in_beta, 1),
            (3, LOCALE_CHS, TEXT_SOURCE_TEXTMAP, "旧版测试服台词", "", v_rel, 1, 0, 1),
            (4, LOCALE_EN, TEXT_SOURCE_TEXTMAP, "Old beta line", "", v_rel, 1, 0, 1),
            (5, LOCALE_CHS, TEXT_SOURCE_TEXTMAP, "新版测试服台词", "", v_beta, 0, in_beta, 0),
            (6, LOCALE_EN, TEXT_SOURCE_TEXTMAP, "New beta line", "", v_beta, 0, in_beta, 0),
            (7, LOCALE_CHS, TEXT_SOURCE_TEXTMAP, "测试服新增池台词", "", v_beta, 0, in_beta, 0),
            (8, LOCALE_EN, TEXT_SOURCE_TEXTMAP, "Beta pool line", "", v_beta, 0, in_beta, 0),
            (9, LOCALE_CHS, TEXT_SOURCE_SUBTITLE, "共享过场字幕", "", v_rel, 1, in_beta, 1),
            (
                10,
                LOCALE_EN,
                TEXT_SOURCE_SUBTITLE,
                "Shared cutscene subtitle",
                "",
                v_rel,
                1,
                in_beta,
                1,
            ),
            (11, LOCALE_CHS, TEXT_SOURCE_TEXTMAP, "正式服专属台词", "", v_rel, 1, in_beta, 1),
            (12, LOCALE_EN, TEXT_SOURCE_TEXTMAP, "Rel exclusive line", "", v_rel, 1, in_beta, 1),
        ],
    )
    conn.executemany(
        "INSERT INTO text_records VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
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
                rel_ref,
                beta_ref,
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
                rel_ref,
                beta_ref,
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
                beta_ref,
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
                beta_ref,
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
                beta_ref,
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
                beta_ref,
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
                rel_ref,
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
                rel_ref,
                REF_KIND_NONE,
            ),
        ],
    )
    changelog_rows: list[tuple[str, int, int, str, str, int | None, int, str]] = [
        ("REL", LOCALE_CHS, TEXT_SOURCE_TEXTMAP, "k_rel_only", "added", None, 11, ""),
        ("REL", LOCALE_EN, TEXT_SOURCE_TEXTMAP, "k_rel_only", "added", None, 12, ""),
    ]
    if has_beta:
        changelog_rows.extend(
            [
                ("BETA", LOCALE_CHS, TEXT_SOURCE_TEXTMAP, "k_beta_mod", "modified", 3, 5, ""),
                ("BETA", LOCALE_EN, TEXT_SOURCE_TEXTMAP, "k_beta_mod", "modified", 4, 6, ""),
                ("BETA", LOCALE_CHS, TEXT_SOURCE_TEXTMAP, "k_beta_pool", "added", None, 7, ""),
                ("BETA", LOCALE_EN, TEXT_SOURCE_TEXTMAP, "k_beta_pool", "added", None, 8, ""),
            ]
        )
    conn.executemany(
        "INSERT INTO changelog_entries VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        changelog_rows,
    )


def _insert_dialogue(
    conn: sqlite3.Connection,
    *,
    rel_dialogue: bool,
    beta_dialogue: bool,
) -> None:
    if not rel_dialogue and not beta_dialogue:
        return
    conn.execute("INSERT INTO talk_role_types VALUES (1, 'TALK_ROLE_NPC')")
    conn.executemany(
        "INSERT INTO speakers VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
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
                "共享向导",
                "SharedGuide",
                normalize_for_search("共享向导"),
                normalize_for_search("SharedGuide"),
                1 if rel_dialogue else 0,
                1 if beta_dialogue else 0,
                '["TALK_ROLE_NPC"]' if rel_dialogue else "[]",
                '["TALK_ROLE_NPC"]' if beta_dialogue else "[]",
                "[3003]" if rel_dialogue else "[]",
                "[3003]" if beta_dialogue else "[]",
                1 if rel_dialogue else 0,
                1 if beta_dialogue else 0,
                0,
                0,
                0,
                0,
            ),
            (
                4,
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
        ],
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
                2,
                2,
                3,
                0,
            ),
        )
        conn.executemany(
            "INSERT INTO dialogue_collections VALUES "
            "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)",
            [
                (
                    "REL",
                    "quest:100",
                    "quest",
                    "AQ",
                    100,
                    100,
                    "共享任务正式版",
                    "Shared Quest REL",
                    normalize_for_search("共享任务正式版"),
                    normalize_for_search("Shared Quest REL"),
                    "正式版描述",
                    "REL desc",
                    2,
                    1,
                    0,
                ),
                (
                    "REL",
                    "quest:101",
                    "quest",
                    "AQ",
                    101,
                    101,
                    "正式服专属任务",
                    "Rel Only Quest",
                    normalize_for_search("正式服专属任务"),
                    normalize_for_search("Rel Only Quest"),
                    "专属描述",
                    "Rel only desc",
                    1,
                    1,
                    0,
                ),
                (
                    "REL",
                    "anecdote:10",
                    "anecdote",
                    None,
                    10,
                    10,
                    "正式服逸闻",
                    "Rel Anecdote",
                    normalize_for_search("正式服逸闻"),
                    normalize_for_search("Rel Anecdote"),
                    "",
                    "",
                    0,
                    0,
                    0,
                ),
            ],
        )
        conn.execute("INSERT INTO activity_links VALUES ('REL', 500, 'chapter', '10')")
        conn.executemany(
            "INSERT INTO quests VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                ("REL", 100, "quest:100", 10, 0, 1, "RelTag", 500),
                ("REL", 101, "quest:101", 10, 1, 1, "RelTag", 500),
            ],
        )
        conn.executemany(
            "INSERT INTO subquests VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                ("REL", 10001, 100, 1, "正式步骤", "Rel step", "正式目标", "Rel obj"),
                ("REL", 10101, 101, 1, "专属步骤", "Rel only step", "专属目标", "Rel only obj"),
            ],
        )
        conn.execute(
            "INSERT INTO quest_subtitles VALUES "
            "('REL', 100, 10001, 9001, 'sub_shared', 0, 9, 10, NULL)"
        )
        conn.executemany(
            "INSERT INTO conversations "
            "(conversation_id, conv_key, collection_id, subquest_id, source_kind, "
            "talk_id, talk_type, seq_idx, line_count, in_rel, in_beta) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (1, "talk:shared_conv", "quest:100", 10001, "talk", 1001, "QUEST", 0, 2, 1, 0),
                (2, "talk:rel_only", "quest:101", 10101, "talk", 1002, "QUEST", 0, 1, 1, 0),
            ],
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
                    3,
                    None,
                    None,
                    1,
                    "3003",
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
                (
                    3,
                    2,
                    "quest:101",
                    0,
                    100201,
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
        conn.executemany(
            "INSERT INTO collection_speaker_counts VALUES (?, ?, ?, ?, 0, ?, ?, ?)",
            [
                ("REL", "quest:100", 1, 1, 0, "", ""),
                ("REL", "quest:100", 3, 1, 0, "", ""),
                ("REL", "quest:101", 1, 1, 0, "", ""),
            ],
        )
        conn.execute(
            "INSERT INTO dialogue_changelog_lines VALUES ('REL', 2, 'added', 'added', NULL, NULL)"
        )
        conn.execute(
            "INSERT INTO dialogue_changelog_collections VALUES "
            "('REL', 'quest:100', 1, 2, 2, 0, 0, 0)"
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
        conn.executemany(
            "INSERT INTO chapters VALUES "
            "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)",
            [
                (
                    "BETA",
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
                    "测试服共享章节",
                    "Beta Shared Chapter",
                    normalize_for_search("测试服共享章节"),
                    normalize_for_search("Beta Shared Chapter"),
                    1,
                    1,
                    1,
                    0,
                ),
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
                    2,
                    1,
                    2,
                    8,
                ),
            ],
        )
        conn.executemany(
            "INSERT INTO dialogue_collections VALUES "
            "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)",
            [
                (
                    "BETA",
                    "quest:100",
                    "quest",
                    "AQ",
                    100,
                    100,
                    "共享任务测试版",
                    "Shared Quest BETA",
                    normalize_for_search("共享任务测试版"),
                    normalize_for_search("Shared Quest BETA"),
                    "测试版描述",
                    "BETA desc",
                    1,
                    1,
                    0,
                ),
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
                    "anecdote:20",
                    "anecdote",
                    None,
                    20,
                    20,
                    "测试服逸闻",
                    "Beta Anecdote",
                    normalize_for_search("测试服逸闻"),
                    normalize_for_search("Beta Anecdote"),
                    "",
                    "",
                    0,
                    0,
                    4,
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
            ],
        )
        conn.executemany(
            "INSERT INTO activity_links VALUES (?, ?, ?, ?)",
            [
                ("BETA", 600, "chapter", "20"),
                ("BETA", 600, "quest", "200"),
            ],
        )
        conn.executemany(
            "INSERT INTO quests VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                ("BETA", 100, "quest:100", 10, 0, 1, "SharedBetaTag", None),
                ("BETA", 200, "quest:200", 20, 0, 2, "BetaMixedTag", 600),
                ("BETA", 201, "quest:201", 20, 1, 2, "BetaRedactedTag", None),
            ],
        )
        conn.executemany(
            "INSERT INTO subquests VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                ("BETA", 10001, 100, 1, "测试共享步骤", "Beta shared step", "目标", "Obj"),
                ("BETA", 20001, 200, 1, "测试步骤", "Beta step", "测试目标", "Beta obj"),
            ],
        )
        conn.execute(
            "INSERT INTO quest_subtitles VALUES "
            "('BETA', 200, 20001, 9002, 'sub_shared', 0, 9, 10, NULL)"
        )
        conn.executemany(
            "INSERT INTO conversations "
            "(conversation_id, conv_key, collection_id, subquest_id, source_kind, "
            "talk_id, talk_type, seq_idx, line_count, in_rel, in_beta) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (10, "talk:shared_conv", "quest:100", 10001, "talk", 1001, "QUEST", 0, 1, 0, 1),
                (11, "talk:beta_only", "quest:200", 20001, "talk", 2001, "QUEST", 0, 2, 0, 1),
                (
                    12,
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
                    10,
                    10,
                    "quest:100",
                    0,
                    100101,
                    "k_shared",
                    1,
                    2,
                    3,
                    None,
                    None,
                    1,
                    "3003",
                    0,
                    "",
                    0,
                    1,
                ),
                (
                    11,
                    11,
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
                    12,
                    11,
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
                    13,
                    12,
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
                ("BETA", "quest:100", 3, 1, 0, "", ""),
                ("BETA", "quest:200", 2, 2, 0, "", ""),
                ("BETA", "quest:200", 4, 0, 1, "", ""),
                ("BETA", "quest:201", 2, 0, 1, "", ""),
                ("BETA", "quest:201", 4, 0, 1, "", ""),
                ("BETA", "global_dialog", 2, 1, 0, "", ""),
            ],
        )
        conn.executemany(
            "INSERT INTO dialogue_changelog_lines VALUES (?, ?, ?, ?, ?, ?)",
            [
                ("BETA", 12, "modified", "modified", 3, 4),
                ("BETA", 13, "added", "added", None, None),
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
                ("BETA", "quest:200", 4, 0, 0, 0, 0, 0, 0, 1, "", ""),
                ("BETA", "quest:201", 2, 0, 0, 0, 0, 0, 0, 1, "", ""),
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
) -> tuple[Path, str]:
    bundle_dir.mkdir(parents=True, exist_ok=True)
    sqlite_path = bundle_dir / SQLITE_FILENAME
    conn = _create_empty_db(sqlite_path)
    try:
        _insert_versions_and_texts(
            conn,
            has_beta=has_beta,
            rel_dialogue=rel_dialogue,
            beta_dialogue=beta_dialogue,
        )
        _insert_dialogue(
            conn,
            rel_dialogue=rel_dialogue,
            beta_dialogue=beta_dialogue,
        )
        conn.commit()
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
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
    manifest = build_manifest(
        bundle_dir=bundle_dir,
        latest_rel="7.3",
        previous_rel="7.2",
        latest_beta="7.3.50" if has_beta else None,
        previous_beta_base="7.3" if has_beta else None,
        effective_latest=effective,
        built_at_utc="2026-01-01T00:00:00Z",
        max_workers=1,
    )
    write_manifest(bundle_dir, manifest)
    short_sha = compute_file_sha256(bundle_dir / MANIFEST_FILENAME)[:8]
    return bundle_dir, short_sha


def test_generated_typescript_types_match_web_models(tmp_path: Path) -> None:
    expected = render_typescript_types(WEB_EXPORTED_TYPES)
    generated_path, updated = sync_typescript_types(tmp_path / "types.ts", WEB_EXPORTED_TYPES)
    assert updated is True and generated_path.is_file()
    actual = generated_path.read_text(encoding="utf-8")
    assert actual == expected
    assert "has_rel_dialogue: boolean;" in actual
    assert "has_beta_dialogue: boolean;" in actual
    assert "redacted_talk_count?: number;" in actual
    assert "secondary_speaker_name?: string | null;" in actual
    assert "export interface RedactedTalksPageResponse" in actual
    assert "redacted_page?: RedactedTalksPageResponse | null;" in actual
    assert 'view?: "conversations" | "redacted";' in actual


def test_channel_codec_and_bundle_info_helpers() -> None:
    assert parse_channel(None, has_beta=True, has_rel=True) == "REL"
    assert parse_channel("BETA", has_beta=True, has_rel=True) == "BETA"
    assert parse_channel("BETA", has_beta=False, has_rel=True) == "REL"
    assert parse_channel("REL", has_beta=True, has_rel=False) == "BETA"
    assert parse_channel(None, has_beta=True, has_rel=False) == "BETA"
    assert parse_channel("BETA", has_beta=False, has_rel=False) == "REL"

    rel_errors: list[str] = []
    assert parse_channel("REL", has_beta=True, has_rel=False, errors=rel_errors) == "BETA"
    assert rel_errors

    limits = QueryLimits()
    idx_beta = decode_dialogue_index(
        {"channel": "BETA"}, limits=limits, has_beta=True, has_rel=True
    )
    assert idx_beta.channel == "BETA"
    idx_fallback_rel = decode_dialogue_index(
        {"channel": "BETA"}, limits=limits, has_beta=False, has_rel=True
    )
    assert idx_fallback_rel.channel == "REL"
    idx_fallback_beta = decode_dialogue_index(
        {"channel": "REL"}, limits=limits, has_beta=True, has_rel=False
    )
    assert idx_fallback_beta.channel == "BETA"

    coll_state, coll_err = decode_dialogue_collection(
        {"channel": "BETA", "changes": "1"}, limits=limits, has_beta=True, has_rel=True
    )
    assert coll_err is None
    assert coll_state.channel == "BETA"
    assert coll_state.view == "conversations"
    coll_redacted, coll_redacted_err = decode_dialogue_collection(
        {"channel": "BETA", "view": "REDACTED"}, limits=limits, has_beta=True, has_rel=True
    )
    assert coll_redacted_err is None
    assert coll_redacted.view == "redacted"
    coll_bad_view, coll_bad_view_err = decode_dialogue_collection(
        {"channel": "BETA", "view": "unknown"}, limits=limits, has_beta=True, has_rel=True
    )
    assert coll_bad_view_err is None
    assert coll_bad_view.view == "conversations"
    cl_state = decode_dialogue_changelog({"channel": "BETA"}, has_beta=True, has_rel=True)
    assert cl_state.channel == "BETA"

    ok_beta = decode_text_search(
        {"channel": "BETA", "speaker": "BetaHero", "refs": "dialogue"},
        has_beta=True,
        limits=limits,
        has_rel_dialogue=True,
        has_beta_dialogue=True,
    )
    assert ok_beta.error is None
    assert ok_beta.search_request is not None

    bad_degraded_beta = decode_text_search(
        {"channel": "BETA", "speaker": "BetaHero"},
        has_beta=True,
        limits=limits,
        has_rel_dialogue=True,
        has_beta_dialogue=False,
    )
    assert bad_degraded_beta.error is not None
    assert "BETA" in bad_degraded_beta.error

    bad_degraded_rel = decode_text_search(
        {"channel": "REL", "refs": "dialogue"},
        has_beta=True,
        limits=limits,
        has_rel_dialogue=False,
        has_beta_dialogue=True,
    )
    assert bad_degraded_rel.error is not None
    assert "REL" in bad_degraded_rel.error

    ok_doc_keys = decode_doc_keys_request(
        {"doc_id": "5", "channel": "BETA", "speaker": "BetaHero"},
        has_beta=True,
        limits=limits,
        has_rel_dialogue=True,
        has_beta_dialogue=True,
    )
    assert ok_doc_keys.channel == "BETA"
    assert ok_doc_keys.speaker_name == "BetaHero"

    with pytest.raises(ValueError, match="BETA"):
        decode_doc_keys_request(
            {"doc_id": "5", "channel": "BETA", "speaker": "BetaHero"},
            has_beta=True,
            limits=limits,
            has_rel_dialogue=True,
            has_beta_dialogue=False,
        )

    info = BundleInfo(
        manifest_sha256="a" * 64,
        short_sha="a" * 8,
        built_at_utc="2026-01-01T00:00:00Z",
        latest_rel="7.3",
        previous_rel="7.2",
        latest_beta="7.3.50",
        previous_beta_base="7.3",
        effective_latest=EffectiveLatest(rel=EffectiveLatestChannel()),
        has_beta=True,
        has_rel_dialogue=False,
        has_beta_dialogue=True,
        dev_mode=False,
    )
    assert info.has_dialogue("REL") is False
    assert info.has_dialogue("BETA") is True


@pytest.mark.anyio
async def test_dual_channel_dialogue_routes_cache_isolation_and_helpers(tmp_path: Path) -> None:
    bundle_dir, short_sha = _build_fixture_bundle(
        tmp_path / "bundle",
        has_beta=True,
        rel_dialogue=True,
        beta_dialogue=True,
    )
    app = _build_test_app(bundle_dir, tmp_path / "webenv")
    inertia = {"X-Inertia": "true"}

    async with AsyncTestClient(app=app) as client:
        home_rel = await client.get("/", headers=inertia)
        assert home_rel.status_code == 200
        rel_props = home_rel.json()["props"]
        assert rel_props["bundle"]["has_rel_dialogue"] is True
        assert rel_props["bundle"]["has_beta_dialogue"] is True
        assert rel_props["bundle"]["effective_latest"]["rel"]["dialogue"] == "7.3"
        assert rel_props["bundle"]["effective_latest"]["beta"]["dialogue"] == "7.3.50"
        assert rel_props["archive_stats"]["dialogue_collections"] == 7
        assert rel_props["archive_stats"]["dialogue_speakers"] == 3
        assert rel_props["patch_summary"]["channel"] == "REL"
        assert rel_props["patch_summary"]["dialogue_collections"] == 1
        assert rel_props["patch_summary"]["dialogue_speakers"] == 1

        home_beta = await client.get("/?channel=BETA", headers=inertia)
        assert home_beta.status_code == 200
        beta_props = home_beta.json()["props"]
        assert beta_props["channel"] == "BETA"
        assert beta_props["patch_summary"]["channel"] == "BETA"
        assert beta_props["patch_summary"]["dialogue_collections"] == 3
        assert beta_props["patch_summary"]["dialogue_collections_chs"] == 3
        assert beta_props["patch_summary"]["dialogue_collections_en"] == 3
        assert beta_props["patch_summary"]["dialogue_speakers_chs"] == 2
        assert beta_props["patch_summary"]["dialogue_speakers_en"] == 2

        idx_rel = await client.get(
            "/dialogue", params={"tab": "chapters", "locale": "EN"}, headers=inertia
        )
        assert idx_rel.status_code == 200
        idx_rel_props = idx_rel.json()["props"]
        assert idx_rel_props["state"]["channel"] == "REL"
        assert [c["chapter_id"] for c in idx_rel_props["chapters"]] == [10]
        assert idx_rel_props["chapters"][0]["title"] == "Rel Chapter"

        idx_beta = await client.get(
            "/dialogue",
            params={"channel": "BETA", "tab": "chapters", "locale": "EN"},
            headers=inertia,
        )
        assert idx_beta.status_code == 200
        idx_beta_props = idx_beta.json()["props"]
        assert idx_beta_props["state"]["channel"] == "BETA"
        assert [c["chapter_id"] for c in idx_beta_props["chapters"]] == [10, 20]
        assert idx_beta_props["chapters"][0]["title"] == "Beta Shared Chapter"
        assert idx_beta_props["chapters"][1]["redacted_line_count"] == 8
        assert idx_beta_props["counts"]["chapters"] == 2
        assert idx_rel_props["counts"]["chapters"] == 1

        for tab, expected_key in (
            ("quests", "quests_page"),
            ("tags", "quest_tags"),
            ("events", "activities"),
            ("anecdotes", "anecdotes"),
            ("pools", "pools"),
        ):
            rel_tab = await client.get(
                "/dialogue", params={"tab": tab, "locale": "EN"}, headers=inertia
            )
            beta_tab = await client.get(
                "/dialogue",
                params={"channel": "BETA", "tab": tab, "locale": "EN"},
                headers=inertia,
            )
            assert rel_tab.status_code == 200
            assert beta_tab.status_code == 200
            assert rel_tab.json()["props"]["state"]["channel"] == "REL"
            assert beta_tab.json()["props"]["state"]["channel"] == "BETA"
            assert beta_tab.json()["props"][expected_key]

        assert [
            a["collection_id"]
            for a in (
                await client.get(
                    "/dialogue",
                    params={"channel": "BETA", "tab": "anecdotes", "locale": "EN"},
                    headers=inertia,
                )
            ).json()["props"]["anecdotes"]
        ] == ["anecdote:20"]
        assert [
            p["collection_id"]
            for p in (
                await client.get(
                    "/dialogue",
                    params={"channel": "BETA", "tab": "pools", "locale": "EN"},
                    headers=inertia,
                )
            ).json()["props"]["pools"]
        ] == ["global_dialog"]

        ch_beta_20 = await client.get(
            "/dialogue/chapters/20", params={"channel": "BETA", "locale": "EN"}, headers=inertia
        )
        assert ch_beta_20.status_code == 200
        assert ch_beta_20.json()["props"]["channel"] == "BETA"
        assert ch_beta_20.json()["props"]["chapter"]["chapter"]["redacted_line_count"] == 8
        ch_rel_20 = await client.get(
            "/dialogue/chapters/20", params={"locale": "EN"}, headers=inertia
        )
        assert ch_rel_20.status_code == 404
        assert ch_rel_20.headers.get("x-inertia") == "true"
        assert ch_rel_20.headers.get("cache-control") == "no-store"
        ch_rel_20_props = ch_rel_20.json()["props"]
        assert ch_rel_20.json()["component"] == "NotFound"
        assert ch_rel_20_props["reason"] == "dialogue_chapter"
        assert ch_rel_20_props["resource_id"] == "20"
        assert ch_rel_20_props["other_channel_match"] == {
            "channel": "BETA",
            "version": "7.3.50",
            "url": "/dialogue/chapters/20?channel=BETA&locale=EN",
            "is_diff": False,
        }

        ch_rel_10 = await client.get(
            "/dialogue/chapters/10", params={"channel": "REL", "locale": "EN"}, headers=inertia
        )
        ch_beta_10 = await client.get(
            "/dialogue/chapters/10", params={"channel": "BETA", "locale": "EN"}, headers=inertia
        )
        assert ch_rel_10.status_code == 200 and ch_beta_10.status_code == 200
        assert ch_rel_10.json()["props"]["chapter"]["chapter"]["title"] == "Rel Chapter"
        assert ch_beta_10.json()["props"]["chapter"]["chapter"]["title"] == "Beta Shared Chapter"

        act_beta = await client.get(
            "/dialogue/activities/600", params={"channel": "BETA", "locale": "EN"}, headers=inertia
        )
        assert act_beta.status_code == 200
        assert act_beta.json()["props"]["channel"] == "BETA"
        assert act_beta.json()["props"]["activity"]["title"] == "Beta Event"
        act_rel_600 = await client.get(
            "/dialogue/activities/600", params={"channel": "REL"}, headers=inertia
        )
        assert act_rel_600.status_code == 404
        assert act_rel_600.json()["props"]["reason"] == "dialogue_activity"
        assert act_rel_600.json()["props"]["other_channel_match"] == {
            "channel": "BETA",
            "version": "7.3.50",
            "url": "/dialogue/activities/600?channel=BETA",
            "is_diff": False,
        }
        act_beta_500 = await client.get(
            "/dialogue/activities/500", params={"channel": "BETA"}, headers=inertia
        )
        assert act_beta_500.status_code == 404
        assert act_beta_500.json()["props"]["other_channel_match"] == {
            "channel": "REL",
            "version": "7.3",
            "url": "/dialogue/activities/500",
            "is_diff": False,
        }

        tag_beta = await client.get(
            "/dialogue/tags/BetaMixedTag",
            params={"channel": "BETA", "locale": "EN"},
            headers=inertia,
        )
        assert tag_beta.status_code == 200
        assert tag_beta.json()["props"]["channel"] == "BETA"
        assert any(t["tag"] == "BetaRedactedTag" for t in tag_beta.json()["props"]["all_tags"])
        tag_rel_miss = await client.get(
            "/dialogue/tags/BetaMixedTag", params={"channel": "REL"}, headers=inertia
        )
        assert tag_rel_miss.status_code == 404
        assert tag_rel_miss.json()["props"]["reason"] == "dialogue_tag"
        assert tag_rel_miss.json()["props"]["other_channel_match"] == {
            "channel": "BETA",
            "version": "7.3.50",
            "url": "/dialogue/tags/BetaMixedTag?channel=BETA",
            "is_diff": False,
        }
        tag_beta_miss = await client.get(
            "/dialogue/tags/RelTag", params={"channel": "BETA"}, headers=inertia
        )
        assert tag_beta_miss.status_code == 404
        assert tag_beta_miss.json()["props"]["other_channel_match"] == {
            "channel": "REL",
            "version": "7.3",
            "url": "/dialogue/tags/RelTag",
            "is_diff": False,
        }

        coll_rel_100 = await client.get(
            "/dialogue/collections/quest:100",
            params={"channel": "REL", "locale": "EN"},
            headers=inertia,
        )
        coll_beta_100 = await client.get(
            "/dialogue/collections/quest:100",
            params={"channel": "BETA", "locale": "EN"},
            headers=inertia,
        )
        assert coll_rel_100.status_code == 200 and coll_beta_100.status_code == 200
        assert coll_rel_100.json()["props"]["detail"]["collection"]["title"] == "Shared Quest REL"
        assert coll_beta_100.json()["props"]["detail"]["collection"]["title"] == "Shared Quest BETA"

        coll_beta_201 = await client.get(
            "/dialogue/collections/quest:201",
            params={"channel": "BETA", "locale": "EN"},
            headers=inertia,
        )
        assert coll_beta_201.status_code == 200
        c201_props = coll_beta_201.json()["props"]
        assert c201_props["state"]["channel"] == "BETA"
        assert c201_props["detail"]["collection"]["redacted_line_count"] == 5
        assert c201_props["detail"]["changelog_redacted_line_count"] == 5
        coll_rel_201 = await client.get(
            "/dialogue/collections/quest:201", params={"channel": "REL"}, headers=inertia
        )
        assert coll_rel_201.status_code == 404
        assert coll_rel_201.json()["props"]["reason"] == "dialogue_collection"
        assert coll_rel_201.json()["props"]["other_channel_match"] == {
            "channel": "BETA",
            "version": "7.3.50",
            "url": "/dialogue/collections/quest:201?channel=BETA",
            "is_diff": False,
        }
        coll_beta_101 = await client.get(
            "/dialogue/collections/quest:101", params={"channel": "BETA"}, headers=inertia
        )
        assert coll_beta_101.status_code == 404
        assert coll_beta_101.json()["props"]["other_channel_match"] == {
            "channel": "REL",
            "version": "7.3",
            "url": "/dialogue/collections/quest:101",
            "is_diff": False,
        }
        coll_missing_both = await client.get(
            "/dialogue/collections/quest:999999", params={"channel": "REL"}, headers=inertia
        )
        assert coll_missing_both.status_code == 404
        assert coll_missing_both.json()["props"]["other_channel_match"] is None

        pool_page = await client.get(
            "/dialogue/collections/global_dialog",
            params={"channel": "BETA", "locale": "EN"},
            headers=inertia,
        )
        assert pool_page.status_code == 200
        assert pool_page.json()["props"]["pool_page"]["total_conversations"] == 1
        assert pool_page.json()["props"]["pool_page"]["channel"] == "BETA"
        pool_win = await client.get(
            "/dialogue/collections/global_dialog",
            params={"channel": "BETA", "locale": "EN", "node": "700101"},
            headers=inertia,
        )
        assert pool_win.status_code == 200
        assert pool_win.json()["props"]["pool_window"]["target_dialog_node_id"] == 700101
        assert pool_win.json()["props"]["pool_window"]["channel"] == "BETA"

        conv_beta = await client.get(
            "/dialogue/conversations/talk:beta_only",
            params={"channel": "BETA", "locale": "EN"},
            headers=inertia,
        )
        assert conv_beta.status_code == 200
        assert conv_beta.json()["props"]["channel"] == "BETA"
        conv_rel_miss = await client.get(
            "/dialogue/conversations/talk:beta_only",
            params={"channel": "REL", "locale": "EN"},
            headers=inertia,
        )
        assert conv_rel_miss.status_code == 404
        assert conv_rel_miss.json()["props"]["reason"] == "dialogue_conversation"
        assert conv_rel_miss.json()["props"]["other_channel_match"] == {
            "channel": "BETA",
            "version": "7.3.50",
            "url": "/dialogue/conversations/talk:beta_only?channel=BETA&locale=EN",
            "is_diff": False,
        }
        conv_beta_miss = await client.get(
            "/dialogue/conversations/talk:rel_only",
            params={"channel": "BETA", "locale": "EN"},
            headers=inertia,
        )
        assert conv_beta_miss.status_code == 404
        assert conv_beta_miss.json()["props"]["other_channel_match"] == {
            "channel": "REL",
            "version": "7.3",
            "url": "/dialogue/conversations/talk:rel_only?locale=EN",
            "is_diff": False,
        }

        conv_rel_shared = await client.get(
            "/dialogue/conversations/talk:shared_conv",
            params={"channel": "REL", "locale": "EN"},
            headers=inertia,
        )
        conv_beta_shared = await client.get(
            "/dialogue/conversations/talk:shared_conv",
            params={"channel": "BETA", "locale": "EN"},
            headers=inertia,
        )
        assert conv_rel_shared.status_code == 200 and conv_beta_shared.status_code == 200
        assert conv_rel_shared.json()["props"]["data"]["collection_title"] == "Shared Quest REL"
        assert conv_beta_shared.json()["props"]["data"]["collection_title"] == "Shared Quest BETA"

        cl_rel = await client.get(
            "/changelog/dialogue", params={"channel": "REL", "locale": "EN"}, headers=inertia
        )
        cl_beta = await client.get(
            "/changelog/dialogue", params={"channel": "BETA", "locale": "EN"}, headers=inertia
        )
        assert cl_rel.status_code == 200 and cl_beta.status_code == 200
        cl_rel_props = cl_rel.json()["props"]
        cl_beta_props = cl_beta.json()["props"]
        assert cl_rel_props["dialogue_state"]["channel"] == "REL"
        assert cl_rel_props["patch_summary"]["channel"] == "REL"
        assert cl_rel_props["dialogue_changelog"]["from_version"] == "7.2"
        assert cl_rel_props["dialogue_changelog"]["to_version"] == "7.3"
        assert cl_beta_props["dialogue_state"]["channel"] == "BETA"
        assert cl_beta_props["patch_summary"]["channel"] == "BETA"
        assert cl_beta_props["state"]["channel"] == "BETA"
        assert cl_beta_props["dialogue_changelog"]["channel"] == "BETA"
        assert cl_beta_props["dialogue_changelog"]["from_version"] == "7.3"
        assert cl_beta_props["dialogue_changelog"]["to_version"] == "7.3.50"
        assert {
            e["collection"]["collection_id"] for e in cl_beta_props["dialogue_changelog"]["entries"]
        } == {"quest:200", "quest:201", "global_dialog"}
        beta_speakers = {s["name"]: s for s in cl_beta_props["dialogue_added_speakers"]}
        assert beta_speakers["BetaHero"]["is_metadata_fallback"] is False
        assert beta_speakers["MetaGhost"]["is_metadata_fallback"] is True

        txt_beta_spk = await client.get(
            "/text",
            params={"channel": "BETA", "locale": "EN", "speaker": "BetaHero"},
            headers=inertia,
        )
        assert txt_beta_spk.status_code == 200
        txt_beta_props = txt_beta_spk.json()["props"]
        assert txt_beta_props["error"] is None
        assert txt_beta_props["response"]["total"] == 3
        beta_refs = [
            ref
            for hit in txt_beta_props["response"]["hits"]
            for key in hit["keys"]
            for ref in key["dialogue_refs"]
        ]
        assert any(ref["collection_id"] == "quest:200" for ref in beta_refs)

        txt_beta_coll = await client.get(
            "/text",
            params={"channel": "BETA", "locale": "EN", "collection": "quest:200"},
            headers=inertia,
        )
        assert txt_beta_coll.status_code == 200
        assert txt_beta_coll.json()["props"]["active_container_label"] == "Beta Mixed Quest"

        txt_beta_ch = await client.get(
            "/text",
            params={"channel": "BETA", "locale": "EN", "chapter": "20"},
            headers=inertia,
        )
        assert txt_beta_ch.status_code == 200
        assert txt_beta_ch.json()["props"]["active_container_label"] == "Chapter II · Beta Chapter"

        txt_beta_act = await client.get(
            "/text",
            params={"channel": "BETA", "locale": "EN", "activity": "600"},
            headers=inertia,
        )
        assert txt_beta_act.status_code == 200
        assert txt_beta_act.json()["props"]["active_container_label"] == "Beta Event"

        ac_spk_beta = await client.get(
            "/_internal/autocomplete/speakers",
            params={"q": "Beta", "channel": "BETA", "locale": "EN", "v": short_sha},
        )
        assert ac_spk_beta.status_code == 200
        assert "immutable" in ac_spk_beta.headers["cache-control"]
        assert "Accept-Encoding" in ac_spk_beta.headers["vary"]
        assert [s["name"] for s in ac_spk_beta.json()["items"]] == ["BetaHero"]

        ac_spk_meta = await client.get(
            "/_internal/autocomplete/speakers",
            params={"q": "Meta", "channel": "BETA", "locale": "EN"},
        )
        assert ac_spk_meta.status_code == 200
        assert ac_spk_meta.json()["items"] == []

        ac_spk_rel_for_beta = await client.get(
            "/_internal/autocomplete/speakers",
            params={"q": "Beta", "channel": "REL", "locale": "EN"},
        )
        assert ac_spk_rel_for_beta.status_code == 200
        assert ac_spk_rel_for_beta.json()["items"] == []

        ac_coll_beta = await client.get(
            "/_internal/autocomplete/collections",
            params={"q": "Beta", "channel": "BETA", "locale": "EN", "v": short_sha},
        )
        assert ac_coll_beta.status_code == 200
        assert "immutable" in ac_coll_beta.headers["cache-control"]
        assert len(ac_coll_beta.json()["items"]) >= 1

        ac_coll_rel = await client.get(
            "/_internal/autocomplete/collections",
            params={"q": "Beta", "channel": "REL", "locale": "EN"},
        )
        assert ac_coll_rel.status_code == 200
        assert ac_coll_rel.json()["items"] == []

        cs_rel = await client.get(
            "/_internal/dialogue/collection-speakers",
            params={"collection": "quest:100", "channel": "REL", "locale": "EN", "v": short_sha},
        )
        cs_beta = await client.get(
            "/_internal/dialogue/collection-speakers",
            params={"collection": "quest:100", "channel": "BETA", "locale": "EN", "v": short_sha},
        )
        assert cs_rel.status_code == 200 and cs_beta.status_code == 200
        assert cs_rel.json()["channel"] == "REL"
        assert {s["name"] for s in cs_rel.json()["items"]} == {"RelSpeaker", "SharedGuide"}
        assert cs_beta.json()["channel"] == "BETA"
        assert {s["name"] for s in cs_beta.json()["items"]} == {"SharedGuide"}

        cs_beta_200 = await client.get(
            "/_internal/dialogue/collection-speakers",
            params={"collection": "quest:200", "channel": "BETA", "locale": "EN"},
        )
        assert cs_beta_200.status_code == 200
        by_name = {s["name"]: s for s in cs_beta_200.json()["items"]}
        assert by_name["BetaHero"]["is_metadata_fallback"] is False
        assert by_name["MetaGhost"]["is_metadata_fallback"] is True
        cs_rel_miss = await client.get(
            "/_internal/dialogue/collection-speakers",
            params={"collection": "quest:200", "channel": "REL", "locale": "EN"},
        )
        assert cs_rel_miss.status_code == 404
        assert cs_rel_miss.headers.get("cache-control") == "no-store"
        assert not cs_rel_miss.json()["detail"].startswith("'")

        hits_before = app.state.web_runtime.cache.stats().hits
        coll_cross_404 = await client.get(
            "/dialogue/collections/quest:200",
            params={"channel": "REL", "locale": "EN"},
            headers=inertia,
        )
        assert coll_cross_404.status_code == 404
        cross_match = coll_cross_404.json()["props"]["other_channel_match"]
        assert cross_match is not None
        assert cross_match["channel"] == "BETA"
        assert cross_match["url"] == "/dialogue/collections/quest:200?channel=BETA&locale=EN"
        coll_cross_follow = await client.get(cross_match["url"], headers=inertia)
        assert coll_cross_follow.status_code == 200
        assert app.state.web_runtime.cache.stats().hits > hits_before

        csc_beta = await client.get(
            "/_internal/dialogue/changelog-speaker-collections",
            params={"speaker": "BetaHero", "channel": "BETA", "locale": "EN", "v": short_sha},
        )
        assert csc_beta.status_code == 200
        assert "immutable" in csc_beta.headers["cache-control"]
        assert csc_beta.json()["channel"] == "BETA"
        assert {c["collection_id"] for c in csc_beta.json()["items"]} == {
            "quest:200",
            "quest:201",
            "global_dialog",
        }
        csc_rel = await client.get(
            "/_internal/dialogue/changelog-speaker-collections",
            params={"speaker": "BetaHero", "channel": "REL", "locale": "EN"},
        )
        assert csc_rel.status_code == 200
        assert csc_rel.json()["channel"] == "REL"
        assert csc_rel.json()["items"] == []

        dk_beta = await client.get(
            "/_internal/text/doc-keys",
            params={"doc_id": "6", "channel": "BETA", "locale": "EN", "speaker": "BetaHero"},
        )
        assert dk_beta.status_code == 200
        assert dk_beta.json()["total"] == 1
        assert dk_beta.json()["keys"][0]["text_key"] == "k_beta_mod"


@pytest.mark.anyio
async def test_degraded_beta_dialogue_bundle_behavior(tmp_path: Path) -> None:
    bundle_dir, _ = _build_fixture_bundle(
        tmp_path / "bundle",
        has_beta=True,
        rel_dialogue=True,
        beta_dialogue=False,
    )
    app = _build_test_app(bundle_dir, tmp_path / "webenv")
    inertia = {"X-Inertia": "true"}

    async with AsyncTestClient(app=app) as client:
        home_beta = await client.get("/?channel=BETA", headers=inertia)
        assert home_beta.status_code == 200
        props = home_beta.json()["props"]
        assert props["bundle"]["has_beta"] is True
        assert props["bundle"]["has_rel_dialogue"] is True
        assert props["bundle"]["has_beta_dialogue"] is False
        assert props["patch_summary"]["channel"] == "BETA"
        assert props["patch_summary"]["dialogue_collections"] is None
        assert props["patch_summary"]["dialogue_speakers"] is None

        idx_fallback = await client.get(
            "/dialogue", params={"channel": "BETA", "locale": "EN"}, headers=inertia
        )
        assert idx_fallback.status_code == 200
        assert idx_fallback.json()["props"]["state"]["channel"] == "REL"
        assert idx_fallback.json()["props"]["chapters"][0]["title"] == "Rel Chapter"

        cl_fallback = await client.get(
            "/changelog/dialogue", params={"channel": "BETA", "locale": "EN"}, headers=inertia
        )
        assert cl_fallback.status_code == 200
        assert cl_fallback.json()["props"]["dialogue_state"]["channel"] == "REL"
        assert cl_fallback.json()["props"]["patch_summary"]["channel"] == "REL"
        assert cl_fallback.json()["props"]["dialogue_changelog"]["from_version"] == "7.2"

        ch_fallback = await client.get(
            "/dialogue/chapters/10", params={"channel": "BETA", "locale": "EN"}, headers=inertia
        )
        assert ch_fallback.status_code == 200
        assert ch_fallback.json()["props"]["channel"] == "REL"

        coll_fallback = await client.get(
            "/dialogue/collections/quest:100",
            params={"channel": "BETA", "locale": "EN"},
            headers=inertia,
        )
        assert coll_fallback.status_code == 200
        assert coll_fallback.json()["props"]["state"]["channel"] == "REL"

        txt_err = await client.get(
            "/text",
            params={"channel": "BETA", "speaker": "RelSpeaker"},
            headers=inertia,
        )
        assert txt_err.status_code == 200
        assert txt_err.json()["props"]["error"] is not None
        assert txt_err.json()["props"]["response"] is None

        dk_err = await client.get(
            "/_internal/text/doc-keys",
            params={"doc_id": "1", "channel": "BETA", "speaker": "RelSpeaker"},
        )
        assert dk_err.status_code == 400

        ac_beta_spk_err = await client.get(
            "/_internal/autocomplete/speakers",
            params={"q": "Rel", "channel": "BETA", "locale": "EN"},
        )
        assert ac_beta_spk_err.status_code == 400

        ac_beta_coll_err = await client.get(
            "/_internal/autocomplete/collections",
            params={"q": "Rel", "channel": "BETA", "locale": "EN"},
        )
        assert ac_beta_coll_err.status_code == 400

        cs_beta_err = await client.get(
            "/_internal/dialogue/collection-speakers",
            params={"collection": "quest:100", "channel": "BETA", "locale": "EN"},
        )
        assert cs_beta_err.status_code == 400

        csc_beta_err = await client.get(
            "/_internal/dialogue/changelog-speaker-collections",
            params={"speaker": "RelSpeaker", "channel": "BETA", "locale": "EN"},
        )
        assert csc_beta_err.status_code == 400


@pytest.mark.anyio
async def test_degraded_rel_dialogue_and_no_dialogue_bundles(tmp_path: Path) -> None:
    beta_only_dlg_dir, _ = _build_fixture_bundle(
        tmp_path / "bundle_beta_only_dlg",
        has_beta=True,
        rel_dialogue=False,
        beta_dialogue=True,
    )
    app_beta_dlg = _build_test_app(beta_only_dlg_dir, tmp_path / "webenv_beta_dlg")
    inertia = {"X-Inertia": "true"}

    async with AsyncTestClient(app=app_beta_dlg) as client:
        home_rel = await client.get("/?channel=REL", headers=inertia)
        assert home_rel.status_code == 200
        rel_props = home_rel.json()["props"]
        assert rel_props["bundle"]["has_rel_dialogue"] is False
        assert rel_props["bundle"]["has_beta_dialogue"] is True
        assert rel_props["patch_summary"]["dialogue_collections"] is None

        home_beta = await client.get("/?channel=BETA", headers=inertia)
        assert home_beta.status_code == 200
        assert home_beta.json()["props"]["patch_summary"]["dialogue_collections"] == 3

        idx_fallback = await client.get(
            "/dialogue", params={"channel": "REL", "locale": "EN"}, headers=inertia
        )
        assert idx_fallback.status_code == 200
        assert idx_fallback.json()["props"]["state"]["channel"] == "BETA"
        assert [c["chapter_id"] for c in idx_fallback.json()["props"]["chapters"]] == [10, 20]

        cl_fallback = await client.get(
            "/changelog/dialogue", params={"channel": "REL", "locale": "EN"}, headers=inertia
        )
        assert cl_fallback.status_code == 200
        assert cl_fallback.json()["props"]["dialogue_state"]["channel"] == "BETA"
        assert cl_fallback.json()["props"]["patch_summary"]["channel"] == "BETA"

        coll_fallback = await client.get(
            "/dialogue/collections/quest:200",
            params={"channel": "REL", "locale": "EN"},
            headers=inertia,
        )
        assert coll_fallback.status_code == 200
        assert coll_fallback.json()["props"]["state"]["channel"] == "BETA"

        txt_rel_err = await client.get(
            "/text",
            params={"channel": "REL", "refs": "dialogue"},
            headers=inertia,
        )
        assert txt_rel_err.status_code == 200
        assert txt_rel_err.json()["props"]["error"] is not None

        txt_beta_ok = await client.get(
            "/text",
            params={"channel": "BETA", "locale": "EN", "speaker": "BetaHero"},
            headers=inertia,
        )
        assert txt_beta_ok.status_code == 200
        assert txt_beta_ok.json()["props"]["error"] is None
        assert txt_beta_ok.json()["props"]["response"]["total"] == 3

        ac_rel_err = await client.get(
            "/_internal/autocomplete/speakers",
            params={"q": "Beta", "channel": "REL", "locale": "EN"},
        )
        assert ac_rel_err.status_code == 400
        ac_empty_ch_err = await client.get(
            "/_internal/autocomplete/speakers",
            params={"q": "Beta", "channel": "", "locale": "EN"},
        )
        assert ac_empty_ch_err.status_code == 400
        ac_space_ch_err = await client.get(
            "/_internal/autocomplete/speakers",
            params={"q": "Beta", "channel": "  ", "locale": "EN"},
        )
        assert ac_space_ch_err.status_code == 400
        bad_dlg_ch = await client.get(
            "/dialogue",
            params={"channel": "bogus", "locale": "EN"},
            headers=inertia,
        )
        assert bad_dlg_ch.status_code == 404
        assert bad_dlg_ch.json()["props"]["reason"] == "channel"
        assert bad_dlg_ch.json()["props"]["channel"] == "BETA"
        ac_rel_coll_err = await client.get(
            "/_internal/autocomplete/collections",
            params={"q": "Beta", "channel": "REL", "locale": "EN"},
        )
        assert ac_rel_coll_err.status_code == 400
        ac_beta_ok = await client.get(
            "/_internal/autocomplete/speakers",
            params={"q": "Beta", "channel": "BETA", "locale": "EN"},
        )
        assert ac_beta_ok.status_code == 200
        assert [item["name"] for item in ac_beta_ok.json()["items"]] == ["BetaHero"]

    no_dlg_dir, _ = _build_fixture_bundle(
        tmp_path / "bundle_no_dlg",
        has_beta=True,
        rel_dialogue=False,
        beta_dialogue=False,
    )
    app_no_dlg = _build_test_app(no_dlg_dir, tmp_path / "webenv_no_dlg")

    async with AsyncTestClient(app=app_no_dlg) as client:
        cl_empty = await client.get("/changelog/dialogue", headers=inertia)
        assert cl_empty.status_code == 200
        assert cl_empty.json()["props"]["dialogue_state"]["channel"] == "REL"
        assert cl_empty.json()["props"]["dialogue_changelog"] is None
        assert cl_empty.json()["props"]["dialogue_added_speakers"] == []

        ac_no_dlg_empty = await client.get(
            "/_internal/autocomplete/speakers",
            params={"q": "a", "channel": ""},
        )
        assert ac_no_dlg_empty.status_code == 400

        idx_empty = await client.get("/dialogue", headers=inertia)
        assert idx_empty.status_code == 200
        assert idx_empty.json()["props"]["counts"]["chapters"] == 0

        missing_ch = await client.get("/dialogue/chapters/10", headers=inertia)
        assert missing_ch.status_code == 404
        assert missing_ch.json()["component"] == "NotFound"
        assert missing_ch.json()["props"]["other_channel_match"] is None

    rel_only_dir, _ = _build_fixture_bundle(
        tmp_path / "bundle_rel_only",
        has_beta=False,
        rel_dialogue=True,
        beta_dialogue=False,
    )
    app_rel_only = _build_test_app(rel_only_dir, tmp_path / "webenv_rel_only")

    async with AsyncTestClient(app=app_rel_only) as client:
        bad_ac = await client.get(
            "/_internal/autocomplete/speakers",
            params={"q": "Rel", "channel": "BETA"},
        )
        assert bad_ac.status_code == 400


@pytest.mark.anyio
async def test_web_redacted_talks_view_quest_search_and_changelog_tag_scoping(
    tmp_path: Path,
) -> None:
    bundle_dir, _ = _build_fixture_bundle(
        tmp_path / "bundle",
        has_beta=True,
        rel_dialogue=True,
        beta_dialogue=True,
    )
    sqlite_path = bundle_dir / SQLITE_FILENAME
    conn = sqlite3.connect(sqlite_path)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute(
            "INSERT INTO dialogue_collections VALUES "
            "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)",
            (
                "BETA",
                "reminder",
                "reminder",
                None,
                1000,
                None,
                "Reminder",
                "Reminder",
                normalize_for_search("Reminder"),
                normalize_for_search("Reminder"),
                "",
                "",
                0,
                0,
                0,
            ),
        )
        conn.execute(
            "INSERT INTO dialogue_collections VALUES "
            "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)",
            (
                "BETA",
                "quest:300",
                "quest",
                "WQ",
                300,
                300,
                "世界任务测试",
                "Beta World Quest",
                normalize_for_search("世界任务测试"),
                normalize_for_search("Beta World Quest"),
                "",
                "",
                0,
                0,
                2,
            ),
        )
        conn.execute(
            "INSERT INTO quests VALUES "
            "('BETA', 300, 'quest:300', NULL, 0, NULL, 'BetaWorldTag', NULL)"
        )
        conn.execute(
            "INSERT INTO dialogue_changelog_collections VALUES "
            "('BETA', 'quest:300', 1, 0, 0, 0, 0, 2)"
        )
        conn.executemany(
            "INSERT INTO redacted_talks "
            "(redacted_talk_id, channel, collection_id, seq_idx, subquest_id, "
            "source_kind, talk_id, line_count, voiced_line_count, has_unredacted_speakers) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (1, "BETA", "global_dialog", 0, None, "global_dialog", None, 1, 0, 1),
                (2, "BETA", "global_dialog", 1, None, "global_dialog", None, 1, 0, 1),
            ],
        )
        conn.executemany(
            "INSERT INTO redacted_lines VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (1, 0, 0, 910001, "rk_1", "", "测试服主角", "BetaHero"),
                (2, 0, 0, 910002, "rk_2", "", "共享向导", "SharedGuide"),
            ],
        )
        conn.commit()
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()

    app = _build_test_app(bundle_dir, tmp_path / "webenv")
    inertia = {"X-Inertia": "true"}

    async with AsyncTestClient(app=app) as client:
        conv_view = await client.get(
            "/dialogue/collections/global_dialog",
            params={"channel": "BETA", "locale": "EN", "secondary": "CHS"},
            headers=inertia,
        )
        assert conv_view.status_code == 200
        conv_props = conv_view.json()["props"]
        assert conv_props["state"]["view"] == "conversations"
        assert conv_props["detail"]["redacted_talk_count"] == 2
        assert conv_props["pool_page"]["total_conversations"] == 1
        assert conv_props["pool_page"]["redacted_talks"] == []
        assert conv_props["redacted_page"] is None

        redacted_p1 = await client.get(
            "/dialogue/collections/global_dialog",
            params={
                "channel": "BETA",
                "locale": "EN",
                "secondary": "CHS",
                "view": "redacted",
                "limit": "1",
                "page": "1",
            },
            headers=inertia,
        )
        assert redacted_p1.status_code == 200
        rp1_props = redacted_p1.json()["props"]
        assert rp1_props["state"]["view"] == "redacted"
        assert rp1_props["pool_page"] is None
        assert rp1_props["pool_window"] is None
        assert rp1_props["redacted_page"]["total_talks"] == 2
        assert rp1_props["redacted_page"]["offset"] == 0
        assert len(rp1_props["redacted_page"]["talks"]) == 1
        line1 = rp1_props["redacted_page"]["talks"][0]["lines"][0]
        assert line1["speaker_name"] == "BetaHero"
        assert line1["secondary_speaker_name"] == "测试服主角"

        redacted_p2 = await client.get(
            "/dialogue/collections/global_dialog",
            params={
                "channel": "BETA",
                "locale": "EN",
                "secondary": "CHS",
                "view": "redacted",
                "limit": "1",
                "page": "2",
            },
            headers=inertia,
        )
        assert redacted_p2.status_code == 200
        rp2_props = redacted_p2.json()["props"]
        assert rp2_props["redacted_page"]["offset"] == 1
        line2 = rp2_props["redacted_page"]["talks"][0]["lines"][0]
        assert line2["speaker_name"] == "SharedGuide"
        assert line2["secondary_speaker_name"] == "共享向导"

        empty_redacted_pool = await client.get(
            "/dialogue/collections/reminder",
            params={"channel": "BETA", "locale": "EN", "view": "redacted"},
            headers=inertia,
        )
        assert empty_redacted_pool.status_code == 200
        erp_props = empty_redacted_pool.json()["props"]
        assert erp_props["state"]["view"] == "conversations"
        assert erp_props["redacted_page"] is None
        assert erp_props["pool_page"] is not None

        bounded_redacted = await client.get(
            "/dialogue/collections/quest:200",
            params={"channel": "BETA", "locale": "EN", "view": "redacted"},
            headers=inertia,
        )
        assert bounded_redacted.status_code == 200
        br_props = bounded_redacted.json()["props"]
        assert br_props["state"]["view"] == "conversations"
        assert br_props["redacted_page"] is None
        assert br_props["bounded_content"] is not None

        q_prefixed = await client.get(
            "/dialogue",
            params={"channel": "BETA", "tab": "quests", "locale": "EN", "q": "quest:200"},
            headers=inertia,
        )
        assert q_prefixed.status_code == 200
        assert [
            q["collection_id"] for q in q_prefixed.json()["props"]["quests_page"]["quests"]
        ] == ["quest:200"]

        q_prefixed_upper = await client.get(
            "/dialogue",
            params={"channel": "BETA", "tab": "quests", "locale": "EN", "q": "QUEST:200"},
            headers=inertia,
        )
        assert q_prefixed_upper.status_code == 200
        assert [
            q["collection_id"] for q in q_prefixed_upper.json()["props"]["quests_page"]["quests"]
        ] == ["quest:200"]

        tag_html = await client.get(
            "/dialogue/tags/BetaMixedTag",
            params={"channel": "BETA", "locale": "EN"},
        )
        assert tag_html.status_code == 200
        assert "<title>BetaMixedTag — Dialogue — HomoDGCat</title>" in tag_html.text

        q_chapter_num = await client.get(
            "/dialogue",
            params={"channel": "BETA", "tab": "quests", "locale": "EN", "q": "Chapter II"},
            headers=inertia,
        )
        assert q_chapter_num.status_code == 200
        assert [
            q["collection_id"] for q in q_chapter_num.json()["props"]["quests_page"]["quests"]
        ] == ["quest:200", "quest:201"]

        cl_all = await client.get(
            "/changelog/dialogue",
            params={"channel": "BETA", "locale": "EN"},
            headers=inertia,
        )
        cl_aq = await client.get(
            "/changelog/dialogue",
            params={"channel": "BETA", "locale": "EN", "family": "AQ"},
            headers=inertia,
        )
        cl_wq = await client.get(
            "/changelog/dialogue",
            params={"channel": "BETA", "locale": "EN", "family": "WQ"},
            headers=inertia,
        )
        assert cl_all.status_code == 200 and cl_aq.status_code == 200 and cl_wq.status_code == 200
        assert {t["tag"] for t in cl_all.json()["props"]["dialogue_quest_tags"]} == {
            "BetaMixedTag",
            "BetaRedactedTag",
            "BetaWorldTag",
        }
        assert {t["tag"] for t in cl_aq.json()["props"]["dialogue_quest_tags"]} == {
            "BetaMixedTag",
            "BetaRedactedTag",
        }
        assert {t["tag"] for t in cl_wq.json()["props"]["dialogue_quest_tags"]} == {"BetaWorldTag"}
