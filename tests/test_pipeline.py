from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import msgspec
import pytest
from click.testing import CliRunner
from litestar import Litestar
from litestar.testing import AsyncTestClient

from homodgcat import query as q
from homodgcat.bundle import models as bm
from homodgcat.bundle.connection import SqliteConnectionPool
from homodgcat.bundle.manifest import (
    build_manifest,
    inspect_bundle,
    read_sqlite_stats,
    write_manifest,
)
from homodgcat.cli import main as cli_main
from homodgcat.core import ruby
from homodgcat.core.types import LOCALES, Channel, Locale
from homodgcat.core.version import encode_version
from homodgcat.dialogue import models as dm
from homodgcat.dialogue.voice import VoiceRef, overlay_beta_voices
from homodgcat.pipeline import builder as builder_mod
from homodgcat.pipeline import index_stream
from homodgcat.pipeline import sqlite_writer as sw
from homodgcat.pipeline.builder import build_bundle, build_bundle_from_pipeline_result
from homodgcat.pipeline.tantivy_writer import build_tantivy_indexes
from homodgcat.web.app import create_app
from homodgcat.web.settings import WebSettings

from . import _fixtures as fx

REPO_ROOT = Path(__file__).resolve().parent.parent
WEB_ROOT = REPO_ROOT / "web"


def _make_stub_web_app(bundle_dir: Path, tmp_path: Path) -> Litestar:
    web_root = tmp_path / "web"
    templates_dir = web_root / "templates"
    templates_dir.mkdir(parents=True)
    (templates_dir / "base.html.j2").write_text(
        (WEB_ROOT / "templates" / "base.html.j2").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    public_dir = web_root / "public"
    public_dir.mkdir()
    for name, body in (
        ("favicon.ico", b"\x00\x00\x01\x00ico-stub"),
        ("favicon.png", b"\x89PNG\r\n\x1a\npng-stub"),
        ("apple-touch-icon.png", b"\x89PNG\r\n\x1a\napple-stub"),
    ):
        (public_dir / name).write_bytes(body)
    assets_dir = web_root / "dist"
    (assets_dir / "assets").mkdir(parents=True)
    for name, body in (
        ("favicon.ico", b"\x00\x00\x01\x00ico-stub"),
        ("favicon.png", b"\x89PNG\r\n\x1a\npng-stub"),
        ("apple-touch-icon.png", b"\x89PNG\r\n\x1a\napple-stub"),
    ):
        (assets_dir / name).write_bytes(body)
    (assets_dir / "assets" / "main-test1234.js").write_text("console.log('ok');", encoding="utf-8")
    (assets_dir / "assets" / "main-test1234.css").write_text("body {}", encoding="utf-8")
    (assets_dir / "manifest.json").write_text(
        json.dumps(
            {
                "src/main.ts": {
                    "file": "assets/main-test1234.js",
                    "css": ["assets/main-test1234.css"],
                    "isEntry": True,
                    "src": "src/main.ts",
                }
            }
        ),
        encoding="utf-8",
    )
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


def _dump_sqlite_text(db_path: Path) -> list[str]:
    with closing(sqlite3.connect(db_path)) as conn:
        return list(conn.iterdump())


def _build_dual_channel_synthetic_inputs() -> tuple[
    fx.TextPipelineResult, dict[Channel, dm.DialogueBuildResult]
]:
    v71 = encode_version("7.1")
    v72 = encode_version("7.2")
    v7250 = encode_version("7.2.50")
    v7251 = encode_version("7.2.51")
    versions = [
        bm.VersionRow(
            code=v71,
            label="7.1",
            channel="REL",
            seq_idx=0,
            has_textmap=True,
            has_readable=False,
            has_subtitle=False,
        ),
        bm.VersionRow(
            code=v72,
            label="7.2",
            channel="REL",
            seq_idx=1,
            has_textmap=True,
            has_readable=False,
            has_subtitle=False,
        ),
        bm.VersionRow(
            code=v7250,
            label="7.2.50",
            channel="BETA",
            seq_idx=2,
            has_textmap=True,
            has_readable=False,
            has_subtitle=False,
        ),
        bm.VersionRow(
            code=v7251,
            label="7.2.51",
            channel="BETA",
            seq_idx=3,
            has_textmap=True,
            has_readable=False,
            has_subtitle=False,
        ),
    ]
    distinct_texts = [
        bm.DistinctTextRow(
            doc_id=1,
            locale="CHS",
            text_source="TextMap",
            text="共享不变台词",
            value_first_seen_code=v71,
            in_latest_rel=True,
            in_latest_beta=True,
            has_rel=True,
        ),
        bm.DistinctTextRow(
            doc_id=2,
            locale="EN",
            text_source="TextMap",
            text="Shared unchanged line",
            value_first_seen_code=v71,
            in_latest_rel=True,
            in_latest_beta=True,
            has_rel=True,
        ),
        bm.DistinctTextRow(
            doc_id=3,
            locale="CHS",
            text_source="TextMap",
            text="旧版可改台词",
            value_first_seen_code=v71,
            in_latest_rel=False,
            in_latest_beta=False,
            has_rel=True,
        ),
        bm.DistinctTextRow(
            doc_id=4,
            locale="CHS",
            text_source="TextMap",
            text="正式服改动台词",
            value_first_seen_code=v72,
            in_latest_rel=True,
            in_latest_beta=False,
            has_rel=True,
        ),
        bm.DistinctTextRow(
            doc_id=5,
            locale="CHS",
            text_source="TextMap",
            text="测试服改动台词",
            value_first_seen_code=v7251,
            in_latest_rel=False,
            in_latest_beta=True,
            has_rel=False,
        ),
        bm.DistinctTextRow(
            doc_id=6,
            locale="EN",
            text_source="TextMap",
            text="Modified EN old",
            value_first_seen_code=v71,
            in_latest_rel=True,
            in_latest_beta=False,
            has_rel=True,
        ),
        bm.DistinctTextRow(
            doc_id=7,
            locale="EN",
            text_source="TextMap",
            text="Modified EN beta",
            value_first_seen_code=v7251,
            in_latest_rel=False,
            in_latest_beta=True,
            has_rel=False,
        ),
        bm.DistinctTextRow(
            doc_id=8,
            locale="CHS",
            text_source="TextMap",
            text="测试服独有新台词",
            value_first_seen_code=v7251,
            in_latest_rel=False,
            in_latest_beta=True,
            has_rel=False,
        ),
        bm.DistinctTextRow(
            doc_id=9,
            locale="EN",
            text_source="TextMap",
            text="Beta only new line",
            value_first_seen_code=v7251,
            in_latest_rel=False,
            in_latest_beta=True,
            has_rel=False,
        ),
        bm.DistinctTextRow(
            doc_id=10,
            locale="CHS",
            text_source="TextMap",
            text="纯表格条目",
            value_first_seen_code=v72,
            in_latest_rel=True,
            in_latest_beta=True,
            has_rel=True,
        ),
        bm.DistinctTextRow(
            doc_id=11,
            locale="CHS",
            text_source="TextMap",
            text="无引用条目",
            value_first_seen_code=v72,
            in_latest_rel=True,
            in_latest_beta=True,
            has_rel=True,
        ),
        bm.DistinctTextRow(
            doc_id=12,
            locale="CHS",
            text_source="TextMap",
            text="正式服独有台词",
            value_first_seen_code=v72,
            in_latest_rel=True,
            in_latest_beta=True,
            has_rel=True,
        ),
    ]
    text_records = [
        bm.TextRecordRow(
            doc_id=1,
            locale="CHS",
            text_source="TextMap",
            text_key="k_shared",
            pair_first_seen_code=v71,
            spans_rel="7.1-7.2",
            spans_all="7.1-7.2.51",
            in_latest_rel=True,
            in_latest_beta=True,
            has_rel=True,
        ),
        bm.TextRecordRow(
            doc_id=2,
            locale="EN",
            text_source="TextMap",
            text_key="k_shared",
            pair_first_seen_code=v71,
            spans_rel="7.1-7.2",
            spans_all="7.1-7.2.51",
            in_latest_rel=True,
            in_latest_beta=True,
            has_rel=True,
        ),
        bm.TextRecordRow(
            doc_id=3,
            locale="CHS",
            text_source="TextMap",
            text_key="k_mod",
            pair_first_seen_code=v71,
            spans_rel="7.1",
            spans_all="7.1",
            in_latest_rel=False,
            in_latest_beta=False,
            has_rel=True,
        ),
        bm.TextRecordRow(
            doc_id=4,
            locale="CHS",
            text_source="TextMap",
            text_key="k_mod",
            pair_first_seen_code=v72,
            spans_rel="7.2",
            spans_all="7.2-7.2.50",
            in_latest_rel=True,
            in_latest_beta=False,
            has_rel=True,
        ),
        bm.TextRecordRow(
            doc_id=5,
            locale="CHS",
            text_source="TextMap",
            text_key="k_mod",
            pair_first_seen_code=v7251,
            spans_rel="",
            spans_all="7.2.51",
            in_latest_rel=False,
            in_latest_beta=True,
            has_rel=False,
        ),
        bm.TextRecordRow(
            doc_id=6,
            locale="EN",
            text_source="TextMap",
            text_key="k_mod",
            pair_first_seen_code=v71,
            spans_rel="7.1-7.2",
            spans_all="7.1-7.2.50",
            in_latest_rel=True,
            in_latest_beta=False,
            has_rel=True,
        ),
        bm.TextRecordRow(
            doc_id=7,
            locale="EN",
            text_source="TextMap",
            text_key="k_mod",
            pair_first_seen_code=v7251,
            spans_rel="",
            spans_all="7.2.51",
            in_latest_rel=False,
            in_latest_beta=True,
            has_rel=False,
        ),
        bm.TextRecordRow(
            doc_id=8,
            locale="CHS",
            text_source="TextMap",
            text_key="k_beta_only",
            pair_first_seen_code=v7251,
            spans_rel="",
            spans_all="7.2.51",
            in_latest_rel=False,
            in_latest_beta=True,
            has_rel=False,
        ),
        bm.TextRecordRow(
            doc_id=9,
            locale="EN",
            text_source="TextMap",
            text_key="k_beta_only",
            pair_first_seen_code=v7251,
            spans_rel="",
            spans_all="7.2.51",
            in_latest_rel=False,
            in_latest_beta=True,
            has_rel=False,
        ),
        bm.TextRecordRow(
            doc_id=10,
            locale="CHS",
            text_source="TextMap",
            text_key="k_excel_only",
            pair_first_seen_code=v72,
            spans_rel="7.2",
            spans_all="7.2-7.2.51",
            in_latest_rel=True,
            in_latest_beta=True,
            has_rel=True,
        ),
        bm.TextRecordRow(
            doc_id=11,
            locale="CHS",
            text_source="TextMap",
            text_key="k_unreferenced",
            pair_first_seen_code=v72,
            spans_rel="7.2",
            spans_all="7.2-7.2.51",
            in_latest_rel=True,
            in_latest_beta=True,
            has_rel=True,
        ),
        bm.TextRecordRow(
            doc_id=12,
            locale="CHS",
            text_source="TextMap",
            text_key="k_rel_only",
            pair_first_seen_code=v72,
            spans_rel="7.2",
            spans_all="7.2-7.2.51",
            in_latest_rel=True,
            in_latest_beta=True,
            has_rel=True,
        ),
    ]
    excel_files = [
        bm.ExcelFileRow(
            file_id=1,
            filename="KeepBoth",
            in_rel=True,
            in_beta=True,
            line_count_rel=10,
            line_count_beta=12,
            hash_count_rel=2,
            hash_count_beta=2,
            record_count_rel=2,
            record_count_beta=2,
            byte_size_rel=100,
            byte_size_beta=120,
        ),
        bm.ExcelFileRow(
            file_id=2,
            filename="PruneBetaKeepRel",
            in_rel=True,
            in_beta=True,
            line_count_rel=8,
            line_count_beta=9,
            hash_count_rel=1,
            hash_count_beta=1,
            record_count_rel=1,
            record_count_beta=1,
            byte_size_rel=80,
            byte_size_beta=90,
        ),
        bm.ExcelFileRow(
            file_id=3,
            filename="PruneBoth",
            in_rel=True,
            in_beta=True,
            line_count_rel=5,
            line_count_beta=6,
            hash_count_rel=1,
            hash_count_beta=1,
            record_count_rel=1,
            record_count_beta=1,
            byte_size_rel=50,
            byte_size_beta=60,
        ),
        bm.ExcelFileRow(
            file_id=4,
            filename="PruneRelKeepBeta",
            in_rel=True,
            in_beta=True,
            line_count_rel=7,
            line_count_beta=8,
            hash_count_rel=1,
            hash_count_beta=1,
            record_count_rel=1,
            record_count_beta=1,
            byte_size_rel=70,
            byte_size_beta=80,
        ),
    ]
    excel_refs = [
        bm.ExcelRefRow(
            text_key="k_excel_only",
            filename="KeepBoth",
            in_rel=True,
            in_beta=True,
            first_line_rel=1,
            match_count_rel=1,
            first_line_beta=2,
            match_count_beta=1,
        ),
        bm.ExcelRefRow(
            text_key="k_shared",
            filename="KeepBoth",
            in_rel=True,
            in_beta=True,
            first_line_rel=3,
            match_count_rel=1,
            first_line_beta=4,
            match_count_beta=1,
        ),
        bm.ExcelRefRow(
            text_key="k_excel_only",
            filename="PruneBetaKeepRel",
            in_rel=True,
            in_beta=False,
            first_line_rel=1,
            match_count_rel=1,
        ),
        bm.ExcelRefRow(
            text_key="k_beta_only",
            filename="PruneBetaKeepRel",
            in_rel=False,
            in_beta=True,
            first_line_beta=2,
            match_count_beta=1,
        ),
        bm.ExcelRefRow(
            text_key="k_shared",
            filename="PruneBoth",
            in_rel=True,
            in_beta=True,
            first_line_rel=1,
            match_count_rel=1,
            first_line_beta=1,
            match_count_beta=1,
        ),
        bm.ExcelRefRow(
            text_key="k_rel_only",
            filename="PruneRelKeepBeta",
            in_rel=True,
            in_beta=True,
            first_line_rel=1,
            match_count_rel=1,
            first_line_beta=2,
            match_count_beta=1,
        ),
    ]
    excel_contents = [
        bm.ExcelFileContentRow(
            filename=fn,
            channel=ch,
            line_count=1,
            byte_size=4,
            content_zstd=b"c",
            line_hashes_zstd=b"h",
        )
        for fn in ("KeepBoth", "PruneBetaKeepRel", "PruneBoth", "PruneRelKeepBeta")
        for ch in ("REL", "BETA")
    ]
    excel_diffs = [
        bm.ExcelDiffRow(
            channel="BETA",
            locale="CHS",
            filename="PruneBetaKeepRel",
            change_kind="modified",
            modified_records=1,
            diff_zstd=b"beta-pruned",
        ),
        bm.ExcelDiffRow(
            channel="REL",
            locale="CHS",
            filename="PruneBetaKeepRel",
            change_kind="modified",
            modified_records=1,
            diff_zstd=b"rel-kept",
        ),
        bm.ExcelDiffRow(
            channel="REL",
            locale="CHS",
            filename="PruneRelKeepBeta",
            change_kind="modified",
            modified_records=1,
            diff_zstd=b"rel-pruned",
        ),
        bm.ExcelDiffRow(
            channel="BETA",
            locale="CHS",
            filename="PruneRelKeepBeta",
            change_kind="modified",
            modified_records=1,
            diff_zstd=b"beta-kept",
        ),
        bm.ExcelDiffRow(
            channel="BETA",
            locale="CHS",
            filename="PruneBoth",
            change_kind="added",
            added_records=1,
            diff_zstd=b"both-pruned",
        ),
    ]
    changelog_entries = [
        bm.ChangelogEntryRow(
            channel="REL",
            locale="CHS",
            text_source="TextMap",
            text_key="k_mod",
            change_kind="modified",
            old_doc_id=3,
            new_doc_id=4,
        ),
        bm.ChangelogEntryRow(
            channel="BETA",
            locale="CHS",
            text_source="TextMap",
            text_key="k_mod",
            change_kind="modified",
            old_doc_id=4,
            new_doc_id=5,
        ),
        bm.ChangelogEntryRow(
            channel="BETA",
            locale="EN",
            text_source="TextMap",
            text_key="k_mod",
            change_kind="modified",
            old_doc_id=6,
            new_doc_id=7,
        ),
    ]
    text_result = fx.TextPipelineResult(
        versions=versions,
        distinct_texts=distinct_texts,
        text_records=text_records,
        readable_titles=[],
        excel_files=excel_files,
        excel_refs=excel_refs,
        excel_file_contents=excel_contents,
        excel_diffs=excel_diffs,
        changelog_entries=changelog_entries,
        latest_rel_code=v72,
        previous_rel_code=v71,
        latest_beta_code=v7251,
        previous_beta_base_code=v7250,
        effective_latest_rel={"TextMap": v72, "Readable": None, "Subtitle": None},
        effective_latest_beta={"TextMap": v7251, "Readable": None, "Subtitle": None},
    )

    rel_dlg = dm.DialogueBuildResult(
        version="7.2",
        previous_version="7.1",
        speakers=[
            dm.SpeakerRecord(
                speaker_id=1,
                name_chs="安柏",
                name_en="Amber",
                talk_role_types=("TALK_ROLE_NPC",),
                talk_role_ids=(2001,),
                line_count=2,
            ),
            dm.SpeakerRecord(
                speaker_id=2,
                name_chs="正式服专属",
                name_en="Rel Exclusive",
                talk_role_types=("TALK_ROLE_NPC",),
                talk_role_ids=(2099,),
                line_count=1,
            ),
            dm.SpeakerRecord(
                speaker_id=3,
                name_chs="神秘面具",
                name_en="Mystery Mask",
                override_line_count=1,
            ),
        ],
        activities=[],
        activity_links=[],
        chapters=[],
        collections=[
            dm.DialogueCollectionRecord(
                collection_id="quest:1",
                kind="quest",
                quest_family="AQ",
                sort_order=1,
                source_id=1,
                title_chs="共享任务",
                title_en="Shared Quest",
                line_count=3,
                conversation_count=2,
            )
        ],
        quests=[dm.QuestRecord(quest_id=1, collection_id="quest:1")],
        subquests=[],
        quest_subtitles=[],
        conversations=[
            dm.ConversationRecord(
                conversation_id=10,
                conv_key="quest:1/talk:10:1:0",
                collection_id="quest:1",
                source_kind="talk",
                talk_id=10,
                talk_type="QUEST",
                seq_idx=0,
                line_count=1,
            ),
            dm.ConversationRecord(
                conversation_id=20,
                conv_key="quest:1/talk:20:2:0",
                collection_id="quest:1",
                source_kind="talk",
                talk_id=20,
                talk_type="QUEST",
                seq_idx=1,
                line_count=2,
            ),
        ],
        dialogue_lines=[
            dm.DialogueLineRecord(
                line_id=101,
                conversation_id=10,
                collection_id="quest:1",
                seq_idx=0,
                dialog_node_id=1001,
                text_key="k_shared",
                doc_id_chs=1,
                doc_id_en=2,
                speaker_id=1,
                override_speaker_id=3,
                talk_role_type="TALK_ROLE_NPC",
                talk_role_id="2001",
                next_dialog_ids_json="[1002]",
            ),
            dm.DialogueLineRecord(
                line_id=102,
                conversation_id=20,
                collection_id="quest:1",
                seq_idx=0,
                dialog_node_id=2001,
                text_key="k_mod",
                doc_id_chs=4,
                doc_id_en=6,
                speaker_id=1,
                talk_role_type="TALK_ROLE_NPC",
                talk_role_id="2001",
            ),
            dm.DialogueLineRecord(
                line_id=103,
                conversation_id=20,
                collection_id="quest:1",
                seq_idx=1,
                dialog_node_id=2002,
                text_key="k_rel_only",
                doc_id_chs=12,
                doc_id_en=None,
                speaker_id=2,
                talk_role_type="TALK_ROLE_NPC",
                talk_role_id="2099",
            ),
        ],
        collection_speaker_counts=[
            dm.CollectionSpeakerCountRecord(
                collection_id="quest:1",
                speaker_id=1,
                line_count=2,
                override_variants=(bm.SpeakerVariantCount(speaker_id=3, line_count=1),),
            ),
            dm.CollectionSpeakerCountRecord(
                collection_id="quest:1",
                speaker_id=2,
                line_count=1,
            ),
        ],
        changelog_lines=[
            dm.DialogueChangelogLineRecord(
                line_id=102, change_kind_chs="modified", old_doc_id_chs=3
            ),
            dm.DialogueChangelogLineRecord(line_id=103, change_kind_chs="added"),
        ],
        changelog_collections=[
            dm.DialogueChangelogCollectionRecord(
                collection_id="quest:1",
                is_new_collection=False,
                modified_line_count_chs=1,
            ),
        ],
        changelog_speakers=[
            dm.DialogueChangelogSpeakerRecord(
                collection_id="quest:1",
                speaker_id=1,
                modified_line_count_chs=1,
            ),
        ],
    )

    beta_dlg = dm.DialogueBuildResult(
        version="7.2.51",
        previous_version="7.2.50",
        speakers=[
            dm.SpeakerRecord(
                speaker_id=7,
                name_chs="测试先驱",
                name_en="Beta Vanguard",
                talk_role_types=("TALK_ROLE_NPC",),
                talk_role_ids=(2004,),
                line_count=1,
            ),
            dm.SpeakerRecord(
                speaker_id=8,
                name_chs="神秘面具",
                name_en="Mystery Mask",
                override_line_count=1,
            ),
            dm.SpeakerRecord(
                speaker_id=9,
                name_chs="安柏",
                name_en="Amber",
                talk_role_types=("TALK_ROLE_NPC",),
                talk_role_ids=(2001,),
                line_count=2,
            ),
            dm.SpeakerRecord(
                speaker_id=10,
                name_chs="隐秘观察者",
                name_en="Hidden Observer",
                line_count=0,
                override_line_count=0,
                title_line_count=0,
            ),
            dm.SpeakerRecord(
                speaker_id=11,
                name_chs="正式服专属",
                name_en="Rel Exclusive",
                line_count=0,
                override_line_count=0,
                title_line_count=0,
            ),
        ],
        activities=[],
        activity_links=[],
        chapters=[],
        collections=[
            dm.DialogueCollectionRecord(
                collection_id="quest:1",
                kind="quest",
                quest_family="AQ",
                sort_order=1,
                source_id=1,
                title_chs="共享任务",
                title_en="Shared Quest",
                line_count=2,
                conversation_count=2,
            ),
            dm.DialogueCollectionRecord(
                collection_id="quest:2",
                kind="quest",
                quest_family="WQ",
                sort_order=2,
                source_id=2,
                title_chs="测试服新增任务",
                title_en="Beta Added Quest",
                line_count=1,
                conversation_count=1,
                redacted_line_count=3,
            ),
        ],
        quests=[
            dm.QuestRecord(quest_id=1, collection_id="quest:1"),
            dm.QuestRecord(quest_id=2, collection_id="quest:2"),
        ],
        subquests=[],
        quest_subtitles=[],
        conversations=[
            dm.ConversationRecord(
                conversation_id=30,
                conv_key="quest:1/talk:10:1:0",
                collection_id="quest:1",
                source_kind="talk",
                talk_id=10,
                talk_type="QUEST",
                seq_idx=0,
                line_count=1,
            ),
            dm.ConversationRecord(
                conversation_id=40,
                conv_key="quest:1/talk:20:2:0",
                collection_id="quest:1",
                source_kind="talk",
                talk_id=20,
                talk_type="QUEST",
                seq_idx=1,
                line_count=1,
            ),
            dm.ConversationRecord(
                conversation_id=50,
                conv_key="quest:2/talk:50:1:0",
                collection_id="quest:2",
                source_kind="talk",
                talk_id=50,
                talk_type="QUEST",
                seq_idx=0,
                line_count=1,
            ),
        ],
        dialogue_lines=[
            dm.DialogueLineRecord(
                line_id=201,
                conversation_id=30,
                collection_id="quest:1",
                seq_idx=0,
                dialog_node_id=1001,
                text_key="k_shared",
                doc_id_chs=1,
                doc_id_en=2,
                speaker_id=9,
                override_speaker_id=8,
                talk_role_type="TALK_ROLE_NPC",
                talk_role_id="2001",
                next_dialog_ids_json="[1002]",
            ),
            dm.DialogueLineRecord(
                line_id=202,
                conversation_id=40,
                collection_id="quest:1",
                seq_idx=0,
                dialog_node_id=2001,
                text_key="k_mod",
                doc_id_chs=5,
                doc_id_en=7,
                speaker_id=9,
                talk_role_type="TALK_ROLE_NPC",
                talk_role_id="2001",
            ),
            dm.DialogueLineRecord(
                line_id=203,
                conversation_id=50,
                collection_id="quest:2",
                seq_idx=0,
                dialog_node_id=3001,
                text_key="k_beta_only",
                doc_id_chs=8,
                doc_id_en=9,
                speaker_id=7,
                talk_role_type="TALK_ROLE_PLAYER",
            ),
        ],
        collection_speaker_counts=[
            dm.CollectionSpeakerCountRecord(
                collection_id="quest:1",
                speaker_id=9,
                line_count=2,
                override_variants=(bm.SpeakerVariantCount(speaker_id=8, line_count=1),),
            ),
            dm.CollectionSpeakerCountRecord(
                collection_id="quest:2",
                speaker_id=7,
                line_count=1,
            ),
            dm.CollectionSpeakerCountRecord(
                collection_id="quest:2",
                speaker_id=10,
                line_count=0,
                is_metadata_fallback=True,
            ),
            dm.CollectionSpeakerCountRecord(
                collection_id="quest:2",
                speaker_id=11,
                line_count=0,
                is_metadata_fallback=True,
            ),
        ],
        changelog_lines=[
            dm.DialogueChangelogLineRecord(
                line_id=202,
                change_kind_chs="modified",
                change_kind_en="modified",
                old_doc_id_chs=4,
                old_doc_id_en=6,
            ),
            dm.DialogueChangelogLineRecord(
                line_id=203,
                change_kind_chs="added",
                change_kind_en="added",
            ),
        ],
        changelog_collections=[
            dm.DialogueChangelogCollectionRecord(
                collection_id="quest:1",
                is_new_collection=False,
                modified_line_count_chs=1,
                modified_line_count_en=1,
            ),
            dm.DialogueChangelogCollectionRecord(
                collection_id="quest:2",
                is_new_collection=True,
                new_line_count_chs=1,
                new_line_count_en=1,
                redacted_line_count=3,
            ),
        ],
        changelog_speakers=[
            dm.DialogueChangelogSpeakerRecord(
                collection_id="quest:1",
                speaker_id=9,
                modified_line_count_chs=1,
                modified_line_count_en=1,
            ),
            dm.DialogueChangelogSpeakerRecord(
                collection_id="quest:2",
                speaker_id=7,
                new_line_count_chs=1,
                new_line_count_en=1,
            ),
            dm.DialogueChangelogSpeakerRecord(
                collection_id="quest:2",
                speaker_id=10,
                is_metadata_fallback=True,
            ),
        ],
    )
    return text_result, {"REL": rel_dlg, "BETA": beta_dlg}


@pytest.mark.parametrize("single_pass", [False, True])
def test_hybrid_sqlite_dedup_pruning_ref_kinds_and_mod_backfill(
    tmp_path: Path, single_pass: bool
) -> None:
    text_result, by_channel = _build_dual_channel_synthetic_inputs()
    db_path = tmp_path / f"dual_{int(single_pass)}.sqlite"
    conn, staging = sw.open_sqlite_staging(db_path)
    sw.write_text_tables(
        conn,
        versions=text_result.versions,
        distinct_texts=text_result.distinct_texts,
        text_records=text_result.text_records,
        readable_titles=text_result.readable_titles,
        excel_files=text_result.excel_files,
        excel_refs=text_result.excel_refs,
        excel_file_contents=text_result.excel_file_contents,
        excel_diffs=text_result.excel_diffs,
        changelog_entries=text_result.changelog_entries,
        dialogue_result=by_channel if single_pass else None,
        populate_ref_kinds=bool(single_pass),
    )
    sw.write_dialogue_tables(conn, by_channel)
    sw.finalize_sqlite(
        conn,
        staging,
        db_path,
        prune_overlap=not single_pass,
        ref_kinds_populated=single_pass,
        threads=1,
    )

    with closing(sqlite3.connect(db_path)) as check_conn:
        assert check_conn.execute("PRAGMA foreign_key_check").fetchall() == []

        speakers = {
            (str(chs), str(en)): (
                int(sid),
                int(in_rel),
                int(in_beta),
                int(lc_rel),
                int(lc_beta),
                int(ov_rel),
                int(ov_beta),
            )
            for sid, chs, en, in_rel, in_beta, lc_rel, lc_beta, ov_rel, ov_beta in (
                check_conn.execute(
                    "SELECT speaker_id, name_chs, name_en, in_rel, in_beta, "
                    "line_count_rel, line_count_beta, "
                    "override_line_count_rel, override_line_count_beta FROM speakers"
                )
            )
        }
        assert speakers[("安柏", "Amber")][1:] == (1, 1, 2, 2, 0, 0)
        assert speakers[("正式服专属", "Rel Exclusive")][1:] == (1, 0, 1, 0, 0, 0)
        assert speakers[("神秘面具", "Mystery Mask")][1:] == (1, 1, 0, 0, 1, 1)
        assert speakers[("测试先驱", "Beta Vanguard")][1:] == (0, 1, 0, 1, 0, 0)
        assert speakers[("隐秘观察者", "Hidden Observer")][1:] == (0, 0, 0, 0, 0, 0)

        amber_id = speakers[("安柏", "Amber")][0]
        mask_id = speakers[("神秘面具", "Mystery Mask")][0]
        beta_var_row = check_conn.execute(
            "SELECT override_variants_json FROM collection_speaker_counts "
            "WHERE channel = 'BETA' AND collection_id = 'quest:1' AND speaker_id = ?",
            (amber_id,),
        ).fetchone()
        assert beta_var_row is not None
        assert bm.decode_speaker_variants(str(beta_var_row[0])) == (
            bm.SpeakerVariantCount(speaker_id=mask_id, line_count=1),
        )

        convs = check_conn.execute(
            "SELECT conv_key, in_rel, in_beta, line_count FROM conversations "
            "ORDER BY conversation_id"
        ).fetchall()
        assert convs == [
            ("quest:1/talk:10:1:0", 1, 1, 1),
            ("quest:1/talk:20:2:0", 1, 0, 2),
            ("quest:1/talk:20:2:0", 0, 1, 1),
            ("quest:2/talk:50:1:0", 0, 1, 1),
        ]

        lines = check_conn.execute(
            "SELECT text_key, in_rel, in_beta, next_dialog_ids_json FROM dialogue_lines "
            "ORDER BY line_id"
        ).fetchall()
        assert lines == [
            ("k_shared", 1, 1, "+"),
            ("k_mod", 1, 0, ""),
            ("k_rel_only", 1, 0, ""),
            ("k_mod", 0, 1, ""),
            ("k_beta_only", 0, 1, ""),
        ]

        excel_files_rows = {
            str(fn): (int(ir), int(ib), int(hr), int(hb), int(lr), int(lb))
            for fn, ir, ib, hr, hb, lr, lb in check_conn.execute(
                "SELECT filename, in_rel, in_beta, hash_count_rel, hash_count_beta, "
                "line_count_rel, line_count_beta FROM excel_files"
            )
        }
        assert excel_files_rows == {
            "KeepBoth": (1, 1, 1, 1, 10, 12),
            "PruneBetaKeepRel": (1, 0, 1, 0, 8, 0),
            "PruneRelKeepBeta": (0, 1, 0, 1, 0, 8),
        }

        excel_diffs = {
            (str(ch), str(fn))
            for ch, fn in check_conn.execute("SELECT channel, filename FROM excel_changelogs")
        }
        assert excel_diffs == {
            ("REL", "PruneBetaKeepRel"),
            ("BETA", "PruneRelKeepBeta"),
        }

        ref_kinds = {
            (int(doc_id), str(tk)): (int(rr), int(rb))
            for doc_id, tk, rr, rb in check_conn.execute(
                "SELECT doc_id, text_key, ref_kind_rel, ref_kind_beta FROM text_records"
            )
        }
        assert ref_kinds[(1, "k_shared")] == (bm.REF_KIND_DIALOGUE, bm.REF_KIND_DIALOGUE)
        assert ref_kinds[(4, "k_mod")] == (bm.REF_KIND_DIALOGUE, bm.REF_KIND_OTHER)
        assert ref_kinds[(5, "k_mod")] == (bm.REF_KIND_OTHER, bm.REF_KIND_DIALOGUE)
        assert ref_kinds[(8, "k_beta_only")] == (bm.REF_KIND_OTHER, bm.REF_KIND_DIALOGUE)
        assert ref_kinds[(10, "k_excel_only")] == (bm.REF_KIND_EXCEL, bm.REF_KIND_EXCEL)
        assert ref_kinds[(11, "k_unreferenced")] == (bm.REF_KIND_NONE, bm.REF_KIND_NONE)
        assert ref_kinds[(12, "k_rel_only")] == (bm.REF_KIND_DIALOGUE, bm.REF_KIND_EXCEL)

        cl_colls = {
            (str(ch), str(cid)): (int(is_new), int(nl_c), int(nl_e), int(mc), int(me), int(rc))
            for ch, cid, is_new, nl_c, nl_e, mc, me, rc in check_conn.execute(
                "SELECT channel, collection_id, is_new_collection, new_line_count_chs, "
                "new_line_count_en, modified_line_count_chs, modified_line_count_en, "
                "redacted_line_count FROM dialogue_changelog_collections"
            )
        }
        assert cl_colls == {
            ("REL", "quest:1"): (0, 0, 0, 1, 0, 0),
            ("BETA", "quest:1"): (0, 0, 0, 1, 1, 0),
            ("BETA", "quest:2"): (1, 1, 1, 0, 0, 3),
        }

        cl_spks = {
            (str(ch), str(cid), int(sid)): (int(nl_c), int(nl_e), int(mc), int(me), int(fb))
            for ch, cid, sid, nl_c, nl_e, mc, me, fb in check_conn.execute(
                "SELECT channel, collection_id, speaker_id, new_line_count_chs, "
                "new_line_count_en, modified_line_count_chs, modified_line_count_en, "
                "is_metadata_fallback FROM dialogue_changelog_speakers"
            )
        }
        vanguard_id = speakers[("测试先驱", "Beta Vanguard")][0]
        hidden_id = speakers[("隐秘观察者", "Hidden Observer")][0]
        assert cl_spks == {
            ("REL", "quest:1", amber_id): (0, 0, 1, 0, 0),
            ("BETA", "quest:1", amber_id): (0, 0, 1, 1, 0),
            ("BETA", "quest:2", vanguard_id): (1, 1, 0, 0, 0),
            ("BETA", "quest:2", hidden_id): (0, 0, 0, 0, 1),
        }

    _, stats = read_sqlite_stats(db_path)
    assert stats.dialogue is not None and set(stats.dialogue) == {"REL", "BETA"}
    assert (stats.dialogue["REL"].lines, stats.dialogue["REL"].speakers) == (3, 3)
    assert (
        stats.dialogue["BETA"].lines,
        stats.dialogue["BETA"].speakers,
        stats.dialogue["BETA"].redacted_collections,
        stats.dialogue["BETA"].redacted_lines,
    ) == (3, 3, 1, 3)


def test_single_pass_and_deferred_sqlite_dumps_are_identical(tmp_path: Path) -> None:
    text_result, by_channel = _build_dual_channel_synthetic_inputs()
    out_single = tmp_path / "single"
    out_deferred = tmp_path / "deferred"
    build_bundle_from_pipeline_result(
        text_result,
        out_single,
        dialogue=by_channel,
        heap_size=15_000_000,
        num_threads=1,
        workers=2,
        built_at_utc="2026-01-01T00:00:00Z",
    )
    build_bundle_from_pipeline_result(
        text_result,
        out_deferred,
        dialogue_builder=lambda _tm, _sub: by_channel,
        heap_size=15_000_000,
        num_threads=1,
        workers=1,
        built_at_utc="2026-01-01T00:00:00Z",
    )
    assert _dump_sqlite_text(out_single / "data.sqlite") == _dump_sqlite_text(
        out_deferred / "data.sqlite"
    )


def test_dual_channel_build_bundle_worker_parity_tantivy_and_redaction(tmp_path: Path) -> None:
    ws = fx.build_synthetic_workspace(
        tmp_path / "dual_ws",
        pad_for_schema_cli=True,
        rel_dialogue=True,
        beta_dialogue=True,
    )
    out_w1 = tmp_path / "out_w1"
    out_async = tmp_path / "out_async"
    manifest_w1 = build_bundle(
        out_dir=out_w1,
        sources_path=ws.sources_path,
        registry_path=ws.registry_path,
        substitutions_path=ws.substitutions_path,
        schemas_dir=None,
        heap_size=15_000_000,
        num_threads=1,
        workers=1,
    )
    manifest_async = build_bundle(
        out_dir=out_async,
        sources_path=ws.sources_path,
        registry_path=ws.registry_path,
        substitutions_path=ws.substitutions_path,
        schemas_dir=None,
        heap_size=15_000_000,
        num_threads=1,
        workers=3,
        async_dialogue_min_docs=1,
    )
    assert manifest_w1.effective_latest.rel.dialogue == "7.2"
    assert manifest_w1.effective_latest.beta is not None
    assert manifest_w1.effective_latest.beta.dialogue == "7.2.51"
    assert manifest_async.effective_latest == manifest_w1.effective_latest
    assert _dump_sqlite_text(out_w1 / "data.sqlite") == _dump_sqlite_text(out_async / "data.sqlite")

    with SqliteConnectionPool(out_w1 / "data.sqlite") as pool:
        assert pool.has_dialogue("REL") is True
        assert pool.has_dialogue("BETA") is True
        with pool.acquire() as conn:
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
            shared_convs = conn.execute(
                "SELECT COUNT(*) FROM conversations WHERE in_rel = 1 AND in_beta = 1"
            ).fetchone()
            split_rel = conn.execute(
                "SELECT COUNT(*) FROM conversations WHERE in_rel = 1 AND in_beta = 0"
            ).fetchone()
            beta_only_convs = conn.execute(
                "SELECT COUNT(*) FROM conversations WHERE in_rel = 0 AND in_beta = 1"
            ).fetchone()
            assert shared_convs is not None and int(shared_convs[0]) > 0
            assert split_rel is not None and int(split_rel[0]) > 0
            assert beta_only_convs is not None and int(beta_only_convs[0]) > 0

    _, counts = read_sqlite_stats(out_w1 / "data.sqlite")
    assert counts.dialogue is not None and set(counts.dialogue) == {"REL", "BETA"}
    assert counts.dialogue["REL"].redacted_collections == 0
    assert counts.dialogue["REL"].redacted_lines == 0
    assert counts.dialogue["BETA"].redacted_collections == 1
    assert counts.dialogue["BETA"].redacted_lines == 1

    with q.BundleSearcher(out_w1, manifest_sha256=None) as searcher:
        beta_vanguard = searcher.dialogue.autocomplete_speakers(
            "Beta Vanguard", locale="EN", channel="BETA"
        )
        assert [hit.name for hit in beta_vanguard] == ["Beta Vanguard"]
        assert (
            searcher.dialogue.autocomplete_speakers("Beta Vanguard", locale="EN", channel="REL")
            == []
        )
        assert (
            searcher.dialogue.autocomplete_speakers("Hidden Observer", locale="EN", channel="BETA")
            == []
        )

        beta_hits = searcher.text.search(
            q.SearchRequest(
                locale="EN",
                channel="BETA",
                collection_id=f"quest:{fx.MQ_BETA_NEW}",
            )
        )
        assert beta_hits.total >= 2
        assert (
            searcher.text.search(
                q.SearchRequest(
                    locale="EN",
                    channel="REL",
                    collection_id=f"quest:{fx.MQ_BETA_NEW}",
                )
            ).total
            == 0
        )

        beta_quest_meta = searcher.dialogue.get_collection(
            f"quest:{fx.MQ_BETA_REDACTED}", locale="EN", channel="BETA"
        )
        assert beta_quest_meta.collection.line_count == 0
        assert beta_quest_meta.collection.redacted_line_count == 1
        redacted_speakers = searcher.dialogue.get_collection_speakers(
            f"quest:{fx.MQ_BETA_REDACTED}", locale="EN", channel="BETA"
        )
        assert [(s.name, s.line_count, s.is_metadata_fallback) for s in redacted_speakers] == [
            ("Hidden Observer", 0, True)
        ]

        beta_cl = searcher.dialogue.changelog(locale="EN", channel="BETA")
        assert (beta_cl.from_version, beta_cl.to_version) == ("7.2", "7.2.51")
        by_cid = {entry.collection.collection_id: entry for entry in beta_cl.entries}
        assert f"quest:{fx.MQ_BETA_NEW}" in by_cid
        assert by_cid[f"quest:{fx.MQ_BETA_NEW}"].new_line_count == 2
        assert by_cid[f"quest:{fx.MQ_BETA_NEW}"].modified_line_count == 0
        assert f"quest:{fx.MQ_BETA_REDACTED}" in by_cid
        assert by_cid[f"quest:{fx.MQ_BETA_REDACTED}"].redacted_line_count == 1


@pytest.mark.parametrize(
    ("rel_dialogue", "beta_dialogue", "expected_rel_ver", "expected_beta_ver"),
    [
        (True, False, "7.2", None),
        (False, True, None, "7.2.51"),
        (False, False, None, None),
    ],
)
def test_symmetric_graceful_degradation_through_build_bundle(
    tmp_path: Path,
    rel_dialogue: bool,
    beta_dialogue: bool,
    expected_rel_ver: str | None,
    expected_beta_ver: str | None,
) -> None:
    ws = fx.build_synthetic_workspace(
        tmp_path / f"deg_{int(rel_dialogue)}_{int(beta_dialogue)}",
        rel_dialogue=rel_dialogue,
        beta_dialogue=beta_dialogue,
    )
    out_dir = tmp_path / f"bundle_{int(rel_dialogue)}_{int(beta_dialogue)}"
    manifest = build_bundle(
        out_dir=out_dir,
        sources_path=ws.sources_path,
        registry_path=ws.registry_path,
        substitutions_path=ws.substitutions_path,
        schemas_dir=ws.schemas_dir,
        heap_size=15_000_000,
        num_threads=1,
    )
    assert manifest.effective_latest.rel.dialogue == expected_rel_ver
    assert manifest.effective_latest.beta is not None
    assert manifest.effective_latest.beta.dialogue == expected_beta_ver

    _, counts = read_sqlite_stats(out_dir / "data.sqlite")
    expected_channels: set[Channel] = set()
    if rel_dialogue:
        expected_channels.add("REL")
    if beta_dialogue:
        expected_channels.add("BETA")
    if expected_channels:
        assert counts.dialogue is not None and set(counts.dialogue) == expected_channels
    else:
        assert counts.dialogue is None

    with SqliteConnectionPool(out_dir / "data.sqlite") as pool:
        assert pool.has_dialogue("REL") is rel_dialogue
        assert pool.has_dialogue("BETA") is beta_dialogue
        with pool.acquire() as conn:
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

    if beta_dialogue and not rel_dialogue:
        with q.BundleSearcher(out_dir, manifest_sha256=None) as searcher:
            beta_cols = searcher.dialogue.list_collections(locale="EN", channel="BETA")
            assert any(c.collection_id == f"quest:{fx.MQ_BETA_NEW}" for c in beta_cols)
            assert searcher.dialogue.list_collections(locale="EN", channel="REL") == []
            beta_text = searcher.text.search(
                q.SearchRequest(locale="EN", channel="BETA", ref_kinds=["dialogue"])
            )
            assert beta_text.total > 0
            fx.assert_raises(
                ValueError,
                searcher.text.search,
                q.SearchRequest(locale="EN", channel="REL", ref_kinds=["dialogue"]),
            )


@pytest.mark.anyio
async def test_cli_and_web_end_to_end_on_real_dual_channel_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = fx.build_synthetic_workspace(
        tmp_path / "cli_web_dual_ws",
        pad_for_schema_cli=True,
        rel_dialogue=True,
        beta_dialogue=True,
    )
    monkeypatch.chdir(ws.root)
    runner = CliRunner()

    chk = runner.invoke(cli_main, ["check", "--json"])
    assert chk.exit_code == 0, chk.output
    chk_payload = json.loads(chk.stdout)
    assert chk_payload["ok"] is True
    assert chk_payload["schemas"]["ok"] is True
    snap_by_ver = {s["snapshot_version"]: s for s in chk_payload["schemas"]["snapshots"]}
    assert snap_by_ver["7.2"]["tables"] >= 20
    assert snap_by_ver["7.2.51"]["tables"] >= 20

    bundle_dir = tmp_path / "dist_dual" / "bundle"
    bld = runner.invoke(cli_main, ["build", "bundle", "--out", str(bundle_dir), "--json"])
    assert bld.exit_code == 0, bld.output
    bld_payload = json.loads(bld.stdout)
    assert bld_payload["ok"] is True
    assert bld_payload["manifest"]["effective_latest"]["rel"]["dialogue"] == "7.2"
    assert bld_payload["manifest"]["effective_latest"]["beta"]["dialogue"] == "7.2.51"
    assert set(bld_payload["counts"]["dialogue"]) == {"REL", "BETA"}
    assert bld_payload["counts"]["dialogue"]["BETA"]["redacted_collections"] == 1
    assert bld_payload["counts"]["dialogue"]["BETA"]["redacted_lines"] == 1

    assert inspect_bundle(bundle_dir).checksums_ok is True
    insp_txt = runner.invoke(cli_main, ["inspect", str(bundle_dir)])
    assert insp_txt.exit_code == 0, insp_txt.output
    assert "dialogue=7.2" in insp_txt.stdout
    assert "dialogue=7.2.51" in insp_txt.stdout
    assert "dialogue.rel:" in insp_txt.stdout
    assert "dialogue.beta:" in insp_txt.stdout
    assert "redacted=1 (1 line)" in insp_txt.stdout

    insp_json = json.loads(runner.invoke(cli_main, ["inspect", str(bundle_dir), "--json"]).stdout)
    assert insp_json["ok"] is True
    assert set(insp_json["counts"]["dialogue"]) == {"REL", "BETA"}

    app = _make_stub_web_app(bundle_dir, tmp_path)
    async with AsyncTestClient(app=app) as client:
        beta_home = await client.get("/?channel=BETA", headers={"X-Inertia": "true"})
        assert beta_home.status_code == 200
        bh_props = beta_home.json()["props"]
        assert bh_props["bundle"]["has_rel_dialogue"] is True
        assert bh_props["bundle"]["has_beta_dialogue"] is True
        assert bh_props["patch_summary"]["dialogue_collections"] is not None
        assert bh_props["patch_summary"]["dialogue_collections"] >= 2

        beta_dlg = await client.get("/dialogue?channel=BETA", headers={"X-Inertia": "true"})
        assert beta_dlg.status_code == 200
        assert beta_dlg.json()["props"]["state"]["channel"] == "BETA"

        beta_only_ok = await client.get(
            f"/dialogue/collections/quest:{fx.MQ_BETA_NEW}",
            params={"channel": "BETA"},
            headers={"X-Inertia": "true"},
        )
        assert beta_only_ok.status_code == 200
        assert beta_only_ok.json()["props"]["state"]["channel"] == "BETA"

        beta_only_rel_404 = await client.get(
            f"/dialogue/collections/quest:{fx.MQ_BETA_NEW}",
            params={"channel": "REL"},
            headers={"X-Inertia": "true"},
        )
        assert beta_only_rel_404.status_code == 404

        beta_redacted = await client.get(
            f"/dialogue/collections/quest:{fx.MQ_BETA_REDACTED}",
            params={"channel": "BETA"},
            headers={"X-Inertia": "true"},
        )
        assert beta_redacted.status_code == 200
        red_props = beta_redacted.json()["props"]
        assert red_props["detail"]["collection"]["redacted_line_count"] == 1

        beta_cl_resp = await client.get(
            "/changelog/dialogue",
            params={"channel": "BETA", "locale": "EN"},
            headers={"X-Inertia": "true"},
        )
        assert beta_cl_resp.status_code == 200
        assert beta_cl_resp.json()["props"]["state"]["channel"] == "BETA"

        beta_text_resp = await client.get(
            "/text",
            params={"channel": "BETA", "refs": "dialogue"},
            headers={"X-Inertia": "true"},
        )
        assert beta_text_resp.status_code == 200
        assert beta_text_resp.json()["props"]["response"]["total"] > 0


def test_build_bundle_rejects_nested_schemas_out_dir_and_skips_appledouble(
    synthetic_workspace: fx.SyntheticWorkspace,
    compiled_bundle_rel_only: tuple[Path, bm.Manifest],
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "nested_bundle"
    with pytest.raises(ValueError, match="schemas_out_dir cannot be inside"):
        build_bundle(
            out_dir=out_dir,
            sources_path=synthetic_workspace.sources_rel_only_path,
            registry_path=synthetic_workspace.registry_path,
            substitutions_path=synthetic_workspace.substitutions_path,
            schemas_out_dir=out_dir / "schemas",
        )

    schemas_in = shutil.copytree(compiled_bundle_rel_only[0] / "schemas", tmp_path / "schemas_junk")
    (schemas_in / "._field_mappings_7.2.json").write_bytes(b"appledouble")
    clean_out = tmp_path / "clean_bundle"
    manifest = build_bundle(
        out_dir=clean_out,
        sources_path=synthetic_workspace.sources_rel_only_path,
        registry_path=synthetic_workspace.registry_path,
        substitutions_path=synthetic_workspace.substitutions_path,
        schemas_dir=schemas_in,
    )
    assert "schemas/field_mappings_7.2.json" in manifest.sha256
    assert not (clean_out / "schemas" / "._field_mappings_7.2.json").exists()
    assert inspect_bundle(clean_out).checksums_ok is True


def test_sqlite_writer_voice_overlay_edge_cases_match_reference(tmp_path: Path) -> None:
    def _empty_dialogue(
        version: str, voice_entries: list[dm.DialogueVoiceEntry]
    ) -> dm.DialogueBuildResult:
        return dm.DialogueBuildResult(
            version=version,
            speakers=[],
            activities=[],
            activity_links=[],
            collections=[],
            quests=[],
            subquests=[],
            conversations=[],
            dialogue_lines=[],
            collection_speaker_counts=[],
            changelog_collections=[],
            changelog_speakers=[],
            voice_entries=voice_entries,
        )

    r_same = (dm.DialogueVoiceRefRecord(source_file="vo_same_1", gender=0),)
    r_rel_only = (dm.DialogueVoiceRefRecord(source_file="vo_rel_only", gender=1),)
    r_diff_rel = (
        dm.DialogueVoiceRefRecord(source_file="vo_shared", gender=0),
        dm.DialogueVoiceRefRecord(source_file="vo_old_rel", gender=2),
    )
    r_diff_beta = (
        dm.DialogueVoiceRefRecord(source_file="vo_new_beta", gender=1),
        dm.DialogueVoiceRefRecord(source_file="vo_shared", gender=0),
    )
    r_beta_only = (dm.DialogueVoiceRefRecord(source_file="vo_beta_only", gender=2),)

    rel_unsorted_with_dup = [
        dm.DialogueVoiceEntry(source_ns=0, dialog_node_id=30, refs=r_diff_rel),
        dm.DialogueVoiceEntry(source_ns=0, dialog_node_id=10, refs=r_rel_only),
        dm.DialogueVoiceEntry(source_ns=0, dialog_node_id=10, refs=r_same),
        dm.DialogueVoiceEntry(source_ns=1, dialog_node_id=5, refs=r_rel_only),
    ]
    beta_unsorted = [
        dm.DialogueVoiceEntry(source_ns=0, dialog_node_id=40, refs=r_beta_only),
        dm.DialogueVoiceEntry(source_ns=0, dialog_node_id=30, refs=r_diff_beta),
        dm.DialogueVoiceEntry(source_ns=0, dialog_node_id=10, refs=r_same),
    ]

    cases: list[tuple[str, dict[Channel, dm.DialogueBuildResult]]] = [
        ("rel_only", {"REL": _empty_dialogue("7.2", rel_unsorted_with_dup)}),
        (
            "beta_empty_inherits_rel",
            {
                "REL": _empty_dialogue("7.2", rel_unsorted_with_dup),
                "BETA": _empty_dialogue("7.2.51", []),
            },
        ),
        (
            "dual_full_overlay",
            {
                "REL": _empty_dialogue("7.2", rel_unsorted_with_dup),
                "BETA": _empty_dialogue("7.2.51", beta_unsorted),
            },
        ),
        ("beta_only", {"BETA": _empty_dialogue("7.2.51", beta_unsorted)}),
    ]

    for case_name, by_channel in cases:
        db_path = tmp_path / f"voices_{case_name}.sqlite"
        conn, staging = sw.open_sqlite_staging(db_path)
        sw.write_dialogue_tables(conn, by_channel)
        sw.finalize_sqlite(
            conn, staging, db_path, prune_overlap=False, ref_kinds_populated=True, threads=1
        )
        with closing(sqlite3.connect(db_path)) as check_conn:
            actual = check_conn.execute(
                "SELECT source_ns, dialog_node_id, take_idx, source_file, gender, in_rel, in_beta "
                "FROM dialogue_voice_refs ORDER BY source_ns, dialog_node_id, take_idx"
            ).fetchall()

        rel_idx = (
            {
                (e.source_ns, e.dialog_node_id): tuple(
                    VoiceRef(source_file=ref.source_file, gender=ref.gender) for ref in e.refs
                )
                for e in by_channel["REL"].voice_entries
            }
            if "REL" in by_channel
            else {}
        )
        beta_idx = (
            {
                (e.source_ns, e.dialog_node_id): tuple(
                    VoiceRef(source_file=ref.source_file, gender=ref.gender) for ref in e.refs
                )
                for e in by_channel["BETA"].voice_entries
            }
            if "BETA" in by_channel
            else None
        )
        expected = [
            (
                row.source_ns,
                row.dialog_node_id,
                row.take_idx,
                row.source_file,
                row.gender,
                int(row.in_rel),
                int(row.in_beta),
            )
            for row in overlay_beta_voices(rel_idx, beta_idx)
        ]
        assert actual == expected, f"voice overlay mismatch in case {case_name}"


def test_tantivy_parallel_matches_sequential_on_large_synthetic_db(tmp_path: Path) -> None:
    v71 = encode_version("7.1")
    v72 = encode_version("7.2")
    versions = [
        bm.VersionRow(
            code=v71,
            label="7.1",
            channel="REL",
            seq_idx=0,
            has_textmap=True,
            has_readable=False,
            has_subtitle=False,
        ),
        bm.VersionRow(
            code=v72,
            label="7.2",
            channel="REL",
            seq_idx=1,
            has_textmap=True,
            has_readable=False,
            has_subtitle=False,
        ),
    ]
    pad = "Mondstadt Paimon’s Archon War Adventure " * 12
    distinct_texts: list[bm.DistinctTextRow] = []
    text_records: list[bm.TextRecordRow] = []
    for idx in range(1, 1_501):
        distinct_texts.append(
            bm.DistinctTextRow(
                doc_id=idx,
                locale="CHS",
                text_source="TextMap",
                text=f"派蒙冒险第{idx}条：{pad}",
                value_first_seen_code=v71 if idx % 2 == 0 else v72,
                in_latest_rel=True,
                in_latest_beta=True,
                has_rel=True,
            )
        )
        text_records.append(
            bm.TextRecordRow(
                doc_id=idx,
                locale="CHS",
                text_source="TextMap",
                text_key=f"chs_{idx}",
                pair_first_seen_code=v71 if idx % 2 == 0 else v72,
                spans_rel="7.1-7.2",
                spans_all="7.1-7.2",
                in_latest_rel=True,
                in_latest_beta=True,
                has_rel=True,
            )
        )
    for idx in range(1_501, 3_001):
        distinct_texts.append(
            bm.DistinctTextRow(
                doc_id=idx,
                locale="EN",
                text_source="TextMap",
                text=f"Entry {idx}: {pad} ΟΔΥΣΣΕΥΣ",
                value_first_seen_code=v71 if idx % 2 == 0 else v72,
                in_latest_rel=True,
                in_latest_beta=True,
                has_rel=True,
            )
        )
        text_records.append(
            bm.TextRecordRow(
                doc_id=idx,
                locale="EN",
                text_source="TextMap",
                text_key=f"en_{idx}",
                pair_first_seen_code=v71 if idx % 2 == 0 else v72,
                spans_rel="7.1-7.2",
                spans_all="7.1-7.2",
                in_latest_rel=True,
                in_latest_beta=True,
                has_rel=True,
            )
        )

    db_path = tmp_path / "large.sqlite"
    conn, staging = sw.open_sqlite_staging(db_path)
    sw.write_text_tables(
        conn,
        versions=versions,
        distinct_texts=distinct_texts,
        text_records=text_records,
        readable_titles=[],
        excel_files=[],
        excel_refs=[],
        changelog_entries=[],
        populate_ref_kinds=True,
    )
    sw.finalize_sqlite(
        conn, staging, db_path, prune_overlap=False, ref_kinds_populated=True, threads=1
    )
    assert db_path.stat().st_size >= 1_000_000

    seq_bundle = tmp_path / "seq_bundle"
    par_bundle = tmp_path / "par_bundle"
    seq_bundle.mkdir()
    par_bundle.mkdir()
    shutil.copyfile(db_path, seq_bundle / "data.sqlite")
    shutil.copyfile(db_path, par_bundle / "data.sqlite")

    seq_counts = build_tantivy_indexes(
        seq_bundle, seq_bundle / "data.sqlite", heap_size=15_000_000, num_threads=1, max_workers=1
    )
    par_counts = build_tantivy_indexes(
        par_bundle, par_bundle / "data.sqlite", heap_size=15_000_000, num_threads=1, max_workers=2
    )
    assert seq_counts == par_counts == {"CHS": 1_500, "EN": 1_500}

    eff_latest = bm.EffectiveLatest(
        rel=bm.EffectiveLatestChannel(textmap="7.2"),
        beta=None,
    )
    for bdir in (seq_bundle, par_bundle):
        write_manifest(
            bdir,
            build_manifest(
                bundle_dir=bdir,
                latest_rel="7.2",
                previous_rel="7.1",
                latest_beta=None,
                previous_beta_base=None,
                effective_latest=eff_latest,
                built_at_utc="2026-01-01T00:00:00Z",
                max_workers=1,
            ),
        )

    with (
        q.BundleSearcher(seq_bundle, manifest_sha256=None) as seq_s,
        q.BundleSearcher(par_bundle, manifest_sha256=None) as par_s,
    ):
        for req in (
            q.SearchRequest(locale="EN", query=q.FuzzyQuery(text="Paimon"), sort="alpha_asc"),
            q.SearchRequest(
                locale="EN",
                query=q.ExactQuery(expr=q.ExactTerm(text="paimon’s"), case_sensitive=False),
                sort="alpha_asc",
            ),
            q.SearchRequest(
                locale="EN",
                query=q.ExactQuery(expr=q.ExactTerm(text="οδυσσευς"), case_sensitive=False),
                sort="alpha_asc",
            ),
            q.SearchRequest(locale="CHS", query=q.FuzzyQuery(text="派蒙"), sort="alpha_asc"),
        ):
            r1 = seq_s.text.search(req)
            r2 = par_s.text.search(req)
            assert r1.total == r2.total and [h.doc_id for h in r1.hits] == [
                h.doc_id for h in r2.hits
            ]


def test_split_phase_build_bundle_schemas_out_no_dialogue_and_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _schema_bytes(directory: Path) -> dict[str, bytes]:
        return {p.name: p.read_bytes() for p in sorted(directory.glob("*.json"))}

    ws_dual = fx.build_synthetic_workspace(
        tmp_path / "split_dual_ws",
        pad_for_schema_cli=True,
        rel_dialogue=True,
        beta_dialogue=True,
    )
    out_w1 = tmp_path / "split_w1"
    out_split = tmp_path / "split_w3"
    schemas_out = tmp_path / "split_schemas_out"
    build_bundle(
        out_dir=out_w1,
        sources_path=ws_dual.sources_path,
        registry_path=ws_dual.registry_path,
        substitutions_path=ws_dual.substitutions_path,
        schemas_dir=None,
        heap_size=15_000_000,
        num_threads=1,
        workers=1,
    )
    stages: list[tuple[int, int]] = []
    build_bundle(
        out_dir=out_split,
        sources_path=ws_dual.sources_path,
        registry_path=ws_dual.registry_path,
        substitutions_path=ws_dual.substitutions_path,
        schemas_dir=None,
        schemas_out_dir=schemas_out,
        heap_size=15_000_000,
        num_threads=1,
        workers=3,
        async_dialogue_min_docs=1,
        on_stage=lambda step, total, _lbl: stages.append((step, total)),
    )
    assert stages == [(i, 6) for i in range(1, 7)]
    assert _dump_sqlite_text(out_w1 / "data.sqlite") == _dump_sqlite_text(out_split / "data.sqlite")
    expected_schemas = _schema_bytes(out_w1 / "schemas")
    assert set(expected_schemas) == {
        "field_mappings_7.1.json",
        "field_mappings_7.2.json",
        "field_mappings_7.2.5x.json",
    }
    assert _schema_bytes(out_split / "schemas") == expected_schemas
    assert _schema_bytes(schemas_out) == expected_schemas
    assert inspect_bundle(out_split).checksums_ok is True

    out_split_w6 = tmp_path / "split_w6"
    build_bundle(
        out_dir=out_split_w6,
        sources_path=ws_dual.sources_path,
        registry_path=ws_dual.registry_path,
        substitutions_path=ws_dual.substitutions_path,
        schemas_dir=None,
        heap_size=15_000_000,
        num_threads=1,
        workers=6,
        async_dialogue_min_docs=1,
    )
    assert _dump_sqlite_text(out_w1 / "data.sqlite") == _dump_sqlite_text(
        out_split_w6 / "data.sqlite"
    )
    assert _schema_bytes(out_split_w6 / "schemas") == expected_schemas
    assert inspect_bundle(out_split_w6).checksums_ok is True

    ws_nodlg = fx.build_synthetic_workspace(
        tmp_path / "split_nodlg_ws",
        pad_for_schema_cli=True,
        rel_dialogue=False,
        beta_dialogue=False,
    )
    out_nodlg = tmp_path / "split_nodlg"
    schemas_nodlg = tmp_path / "split_nodlg_schemas"
    mf_nodlg = build_bundle(
        out_dir=out_nodlg,
        sources_path=ws_nodlg.sources_path,
        registry_path=ws_nodlg.registry_path,
        substitutions_path=ws_nodlg.substitutions_path,
        schemas_dir=None,
        schemas_out_dir=schemas_nodlg,
        heap_size=15_000_000,
        num_threads=1,
        workers=3,
        async_dialogue_min_docs=1,
    )
    assert mf_nodlg.effective_latest.rel.dialogue is None
    assert mf_nodlg.effective_latest.beta is not None
    assert mf_nodlg.effective_latest.beta.dialogue is None
    assert read_sqlite_stats(out_nodlg / "data.sqlite")[1].dialogue is None
    assert set(_schema_bytes(out_nodlg / "schemas")) == {
        "field_mappings_7.1.json",
        "field_mappings_7.2.json",
        "field_mappings_7.2.5x.json",
    }
    assert _schema_bytes(schemas_nodlg) == _schema_bytes(out_nodlg / "schemas")
    assert inspect_bundle(out_nodlg).checksums_ok is True

    ws_beta_only = fx.build_synthetic_workspace(
        tmp_path / "split_beta_only_ws",
        pad_for_schema_cli=True,
        rel_dialogue=False,
        beta_dialogue=True,
    )
    out_bo_w1 = tmp_path / "split_bo_w1"
    out_bo_w3 = tmp_path / "split_bo_w3"
    build_bundle(
        out_dir=out_bo_w1,
        sources_path=ws_beta_only.sources_path,
        registry_path=ws_beta_only.registry_path,
        substitutions_path=ws_beta_only.substitutions_path,
        schemas_dir=None,
        heap_size=15_000_000,
        num_threads=1,
        workers=1,
    )
    mf_bo_w3 = build_bundle(
        out_dir=out_bo_w3,
        sources_path=ws_beta_only.sources_path,
        registry_path=ws_beta_only.registry_path,
        substitutions_path=ws_beta_only.substitutions_path,
        schemas_dir=None,
        heap_size=15_000_000,
        num_threads=1,
        workers=3,
        async_dialogue_min_docs=1,
    )
    assert mf_bo_w3.effective_latest.rel.dialogue is None
    assert mf_bo_w3.effective_latest.beta is not None
    assert mf_bo_w3.effective_latest.beta.dialogue == "7.2.51"
    assert _dump_sqlite_text(out_bo_w1 / "data.sqlite") == _dump_sqlite_text(
        out_bo_w3 / "data.sqlite"
    )

    def _boom(*_a: object, **_k: object) -> object:
        raise RuntimeError("split stage 3 boom")

    monkeypatch.setattr(builder_mod, "run_text_pipeline", _boom)
    fail_bundle = tmp_path / "split_fail_bundle"
    fail_schemas = tmp_path / "split_fail_schemas"
    with pytest.raises(RuntimeError, match="split stage 3 boom"):
        build_bundle(
            out_dir=fail_bundle,
            sources_path=ws_dual.sources_path,
            registry_path=ws_dual.registry_path,
            substitutions_path=ws_dual.substitutions_path,
            schemas_dir=None,
            schemas_out_dir=fail_schemas,
            heap_size=15_000_000,
            num_threads=1,
            workers=3,
            async_dialogue_min_docs=1,
        )
    assert not fail_bundle.exists() and not fail_schemas.exists()
    assert not list(tmp_path.glob(".*.build.*"))


def _build_rich_overlapped_synthetic_inputs(
    *, extra_padding_per_locale: int = 0
) -> tuple[fx.TextPipelineResult, dict[Channel, dm.DialogueBuildResult]]:
    base_text, base_dlg = _build_dual_channel_synthetic_inputs()
    v71 = encode_version("7.1")
    v72 = encode_version("7.2")
    v7251 = encode_version("7.2.51")

    ruby_chs = ruby.encode_ruby_annotations([ruby.RubyAnnotation(offset=0, text="风神", kind="S")])
    ruby_en = ruby.encode_ruby_annotations(
        [
            ruby.RubyAnnotation(offset=0, text="Barbatos", kind="S"),
            ruby.RubyAnnotation(offset=4, text="Archon’s Wind", kind="D"),
        ]
    )

    distinct_texts = list(base_text.distinct_texts)
    text_records = list(base_text.text_records)
    next_id = max(row.doc_id for row in distinct_texts) + 1

    extra_docs: list[bm.DistinctTextRow] = [
        bm.DistinctTextRow(
            doc_id=next_id,
            locale="CHS",
            text_source="TextMap",
            text="   \t\n  ",
            value_first_seen_code=v72,
            in_latest_rel=True,
            in_latest_beta=True,
            has_rel=True,
        ),
        bm.DistinctTextRow(
            doc_id=next_id + 1,
            locale="EN",
            text_source="TextMap",
            text="",
            value_first_seen_code=v72,
            in_latest_rel=True,
            in_latest_beta=True,
            has_rel=True,
        ),
        bm.DistinctTextRow(
            doc_id=next_id + 2,
            locale="CHS",
            text_source="Subtitle",
            text="过场字幕台词",
            ruby_json=ruby_chs,
            value_first_seen_code=v72,
            in_latest_rel=True,
            in_latest_beta=True,
            has_rel=True,
        ),
        bm.DistinctTextRow(
            doc_id=next_id + 3,
            locale="EN",
            text_source="Subtitle",
            text="Cutscene Subtitle — Paimon’s Café… 🌟",
            ruby_json=ruby_en,
            value_first_seen_code=v72,
            in_latest_rel=True,
            in_latest_beta=True,
            has_rel=True,
        ),
        bm.DistinctTextRow(
            doc_id=next_id + 4,
            locale="EN",
            text_source="Readable",
            text="Mondstadt Readable ΟΔΥΣΣΕΥΣ İSTANBUL",
            value_first_seen_code=v71,
            in_latest_rel=True,
            in_latest_beta=True,
            has_rel=True,
        ),
        bm.DistinctTextRow(
            doc_id=next_id + 5,
            locale="CHS",
            text_source="TextMap",
            text="多重引用条目",
            value_first_seen_code=v71,
            in_latest_rel=True,
            in_latest_beta=True,
            has_rel=True,
        ),
        bm.DistinctTextRow(
            doc_id=next_id + 6,
            locale="EN",
            text_source="TextMap",
            text="Multi-record Excel and Dialogue entry",
            value_first_seen_code=v71,
            in_latest_rel=True,
            in_latest_beta=True,
            has_rel=True,
        ),
    ]
    sub_chs_id = next_id + 2
    sub_en_id = next_id + 3
    multi_chs_id = next_id + 5
    multi_en_id = next_id + 6
    distinct_texts.extend(extra_docs)
    text_records.extend(
        [
            bm.TextRecordRow(
                doc_id=sub_chs_id,
                locale="CHS",
                text_source="Subtitle",
                text_key="cs_sub_1",
                pair_first_seen_code=v72,
                spans_rel="7.2",
                spans_all="7.2-7.2.51",
                in_latest_rel=True,
                in_latest_beta=True,
                has_rel=True,
            ),
            bm.TextRecordRow(
                doc_id=sub_en_id,
                locale="EN",
                text_source="Subtitle",
                text_key="cs_sub_1",
                pair_first_seen_code=v72,
                spans_rel="7.2",
                spans_all="7.2-7.2.51",
                in_latest_rel=True,
                in_latest_beta=True,
                has_rel=True,
            ),
            bm.TextRecordRow(
                doc_id=next_id + 4,
                locale="EN",
                text_source="Readable",
                text_key="Book1",
                pair_first_seen_code=v71,
                spans_rel="7.1-7.2",
                spans_all="7.1-7.2.51",
                in_latest_rel=True,
                in_latest_beta=True,
                has_rel=True,
            ),
            bm.TextRecordRow(
                doc_id=multi_chs_id,
                locale="CHS",
                text_source="TextMap",
                text_key="k_excel_only",
                pair_first_seen_code=v71,
                spans_rel="7.1-7.2",
                spans_all="7.1-7.2.51",
                in_latest_rel=True,
                in_latest_beta=True,
                has_rel=True,
            ),
            bm.TextRecordRow(
                doc_id=multi_chs_id,
                locale="CHS",
                text_source="TextMap",
                text_key="k_multi_extra",
                pair_first_seen_code=v7251,
                spans_rel="",
                spans_all="7.2.51",
                in_latest_rel=False,
                in_latest_beta=True,
                has_rel=False,
            ),
            bm.TextRecordRow(
                doc_id=multi_en_id,
                locale="EN",
                text_source="TextMap",
                text_key="k_excel_only",
                pair_first_seen_code=v71,
                spans_rel="7.1-7.2",
                spans_all="7.1-7.2.51",
                in_latest_rel=True,
                in_latest_beta=True,
                has_rel=True,
            ),
            bm.TextRecordRow(
                doc_id=multi_en_id,
                locale="EN",
                text_source="TextMap",
                text_key="k_multi_dlg",
                pair_first_seen_code=v72,
                spans_rel="7.2",
                spans_all="7.2-7.2.51",
                in_latest_rel=True,
                in_latest_beta=True,
                has_rel=True,
            ),
        ]
    )

    cur_id = next_id + len(extra_docs)
    for idx in range(extra_padding_per_locale):
        chs_id = cur_id
        en_id = cur_id + 1
        cur_id += 2
        distinct_texts.append(
            bm.DistinctTextRow(
                doc_id=chs_id,
                locale="CHS",
                text_source="TextMap",
                text=f"填充中文台词{idx}：风起之地",
                value_first_seen_code=v71 if idx % 2 == 0 else v72,
                in_latest_rel=True,
                in_latest_beta=True,
                has_rel=True,
            )
        )
        text_records.append(
            bm.TextRecordRow(
                doc_id=chs_id,
                locale="CHS",
                text_source="TextMap",
                text_key=f"pad_chs_{idx}",
                pair_first_seen_code=v71 if idx % 2 == 0 else v72,
                spans_rel="7.1-7.2",
                spans_all="7.1-7.2.51",
                in_latest_rel=True,
                in_latest_beta=True,
                has_rel=True,
            )
        )
        distinct_texts.append(
            bm.DistinctTextRow(
                doc_id=en_id,
                locale="EN",
                text_source="TextMap",
                text=f"Padding EN entry {idx}: Mondstadt Wind’s Grace",
                value_first_seen_code=v71 if idx % 2 == 0 else v72,
                in_latest_rel=True,
                in_latest_beta=True,
                has_rel=True,
            )
        )
        text_records.append(
            bm.TextRecordRow(
                doc_id=en_id,
                locale="EN",
                text_source="TextMap",
                text_key=f"pad_en_{idx}",
                pair_first_seen_code=v71 if idx % 2 == 0 else v72,
                spans_rel="7.1-7.2",
                spans_all="7.1-7.2.51",
                in_latest_rel=True,
                in_latest_beta=True,
                has_rel=True,
            )
        )

    rel_base = base_dlg["REL"]
    beta_base = base_dlg["BETA"]
    rel_dlg = msgspec.structs.replace(
        rel_base,
        activities=[dm.ActivityRecord(activity_id=501, name_chs="风花节", name_en="Windblume")],
        activity_links=[
            dm.ActivityLinkRecord(activity_id=501, target_kind="chapter", target_id="101"),
            dm.ActivityLinkRecord(activity_id=501, target_kind="quest", target_id="1"),
            dm.ActivityLinkRecord(
                activity_id=501, target_kind="activity_talk", target_id="activity_talk:9"
            ),
        ],
        chapters=[
            dm.ChapterRecord(
                chapter_id=101,
                quest_family="AQ",
                title_chs="第一章",
                title_en="Chapter I",
                quest_count=1,
                conversation_count=2,
                line_count=4,
            )
        ],
        collections=[
            *rel_base.collections,
            dm.DialogueCollectionRecord(
                collection_id="activity_talk:9",
                kind="activity_talk",
                sort_order=9,
                title_chs="活动对话",
                title_en="Activity Talk",
                line_count=1,
                conversation_count=1,
            ),
        ],
        quests=[
            dm.QuestRecord(quest_id=1, collection_id="quest:1", chapter_id=101, activity_id=501)
        ],
        quest_subtitles=[
            dm.QuestSubtitleRecord(
                quest_id=1,
                cutscene_id=7001,
                subtitle_key="cs_sub_1",
                seq_idx=0,
                doc_id_chs=sub_chs_id,
                doc_id_en=sub_en_id,
            )
        ],
        conversations=[
            *rel_base.conversations,
            dm.ConversationRecord(
                conversation_id=30,
                conv_key="activity_talk:9/talk:30:1:0",
                collection_id="activity_talk:9",
                source_kind="talk",
                talk_id=30,
                talk_type="ACTIVITY",
                seq_idx=0,
                line_count=1,
            ),
        ],
        dialogue_lines=[
            *rel_base.dialogue_lines,
            dm.DialogueLineRecord(
                line_id=104,
                conversation_id=30,
                collection_id="activity_talk:9",
                seq_idx=0,
                dialog_node_id=3099,
                text_key="k_multi_dlg",
                doc_id_chs=1,
                doc_id_en=multi_en_id,
                speaker_id=1,
                title_speaker_id=2,
                talk_role_type="TALK_ROLE_NPC",
                talk_role_id=" 2001 ",
            ),
        ],
    )
    beta_dlg = msgspec.structs.replace(
        beta_base,
        activities=[
            dm.ActivityRecord(activity_id=501, name_chs="风花节", name_en="Windblume"),
            dm.ActivityRecord(
                activity_id=502, name_chs="测试活动", name_en="Beta Event", is_new=True
            ),
        ],
        activity_links=[
            dm.ActivityLinkRecord(activity_id=501, target_kind="chapter", target_id="101"),
            dm.ActivityLinkRecord(activity_id=502, target_kind="quest", target_id="2"),
            dm.ActivityLinkRecord(
                activity_id=501, target_kind="activity_talk", target_id="activity_talk:9"
            ),
        ],
        chapters=[
            dm.ChapterRecord(
                chapter_id=101,
                quest_family="AQ",
                title_chs="第一章",
                title_en="Chapter I",
                quest_count=1,
                conversation_count=2,
                line_count=3,
            )
        ],
        collections=[
            *beta_base.collections,
            dm.DialogueCollectionRecord(
                collection_id="activity_talk:9",
                kind="activity_talk",
                sort_order=9,
                title_chs="活动对话",
                title_en="Activity Talk",
                line_count=1,
                conversation_count=1,
            ),
        ],
        quests=[
            dm.QuestRecord(quest_id=1, collection_id="quest:1", chapter_id=101, activity_id=501),
            dm.QuestRecord(quest_id=2, collection_id="quest:2", activity_id=502),
        ],
        quest_subtitles=[
            dm.QuestSubtitleRecord(
                quest_id=1,
                cutscene_id=7001,
                subtitle_key="cs_sub_1",
                seq_idx=0,
                doc_id_chs=sub_chs_id,
                doc_id_en=sub_en_id,
            ),
            dm.QuestSubtitleRecord(
                quest_id=2,
                cutscene_id=7002,
                subtitle_key="cs_sub_2",
                seq_idx=1,
                doc_id_chs=sub_chs_id,
                doc_id_en=sub_en_id,
            ),
        ],
        conversations=[
            *beta_base.conversations,
            dm.ConversationRecord(
                conversation_id=60,
                conv_key="activity_talk:9/talk:30:1:0",
                collection_id="activity_talk:9",
                source_kind="talk",
                talk_id=30,
                talk_type="ACTIVITY",
                seq_idx=0,
                line_count=1,
            ),
        ],
        dialogue_lines=[
            *beta_base.dialogue_lines,
            dm.DialogueLineRecord(
                line_id=204,
                conversation_id=60,
                collection_id="activity_talk:9",
                seq_idx=0,
                dialog_node_id=3099,
                text_key="k_multi_dlg",
                doc_id_chs=1,
                doc_id_en=multi_en_id,
                speaker_id=9,
                title_speaker_id=11,
                talk_role_type="TALK_ROLE_NPC",
                talk_role_id="2001",
            ),
        ],
    )
    rich_text = msgspec.structs.replace(
        base_text,
        versions=[
            msgspec.structs.replace(v, has_readable=True, has_subtitle=True)
            for v in base_text.versions
        ],
        distinct_texts=distinct_texts,
        text_records=text_records,
        readable_titles=[
            bm.ReadableTitleRow(
                text_key="Book1",
                locale="EN",
                title_rel="Book One",
                title_beta="Book One",
                in_rel=True,
                in_beta=True,
            )
        ],
        effective_latest_rel={"TextMap": v72, "Readable": v72, "Subtitle": v72},
        effective_latest_beta={"TextMap": v7251, "Readable": v7251, "Subtitle": v7251},
    )
    return rich_text, {"REL": rel_dlg, "BETA": beta_dlg}


def test_in_memory_tantivy_stream_matches_sqlite_payloads_exactly(tmp_path: Path) -> None:
    text_result, by_channel = _build_rich_overlapped_synthetic_inputs()
    db_path = tmp_path / "ref.sqlite"
    conn, staging = sw.open_sqlite_staging(db_path)
    sw.write_text_tables(
        conn,
        versions=text_result.versions,
        distinct_texts=text_result.distinct_texts,
        text_records=text_result.text_records,
        readable_titles=text_result.readable_titles,
        excel_files=text_result.excel_files,
        excel_refs=text_result.excel_refs,
        excel_file_contents=text_result.excel_file_contents,
        excel_diffs=text_result.excel_diffs,
        changelog_entries=text_result.changelog_entries,
        dialogue_result=by_channel,
        populate_ref_kinds=True,
    )
    sw.write_dialogue_tables(conn, by_channel)
    sw.finalize_sqlite(
        conn, staging, db_path, prune_overlap=False, ref_kinds_populated=True, threads=1
    )

    mem_dir = tmp_path / "mem_shards"
    mem_dir.mkdir()
    docs_by_locale = index_stream.split_distinct_texts_by_locale(
        list(reversed(text_result.distinct_texts))
    )
    shard_specs: dict[Locale, list[tuple[int, int, Path, Path]]] = {"CHS": [], "EN": []}
    for locale in LOCALES:
        loc_docs = docs_by_locale[locale]
        for idx, (s_lo, s_hi) in enumerate(
            index_stream.split_slice_bounds(len(loc_docs), 3, starters=False)
        ):
            docs_path = mem_dir / f"docs_{locale.lower()}_{idx}.bin"
            doc_lo, doc_hi = index_stream.write_locale_doc_shard(loc_docs[s_lo:s_hi], docs_path)
            recs_path = mem_dir / f"recs_{locale.lower()}_{idx}.bin"
            shard_specs[locale].append((doc_lo, doc_hi, docs_path, recs_path))

    rec_targets: dict[Locale, list[tuple[int, int, Path]]] = {
        locale: [(lo, hi, recs_path) for lo, hi, _, recs_path in shard_specs[locale]]
        for locale in LOCALES
    }
    shard_ranges: dict[Locale, list[tuple[int, int]]] = {
        locale: [(lo, hi) for lo, hi, _, _ in shard_specs[locale]] for locale in LOCALES
    }
    prep_dlg = sw.prepare_dialogue_write_data(by_channel)
    prep_txt = sw.prepare_text_write_data(
        text_records=list(reversed(text_result.text_records)),
        excel_files=text_result.excel_files,
        excel_refs=text_result.excel_refs,
        excel_file_contents=text_result.excel_file_contents,
        excel_diffs=text_result.excel_diffs,
        dialogue_result=by_channel,
        populate_ref_kinds=True,
        prepared_dialogue=prep_dlg,
        rec_shard_targets=rec_targets,
    )
    shared_meta_path, dlg_buckets = index_stream.prepare_in_memory_stream_data_with_buckets(
        mem_dir,
        changelog_entries=text_result.changelog_entries,
        prepared_text=prep_txt,
        prepared_dialogue=prep_dlg,
        shard_ranges_by_locale=shard_ranges,
    )

    decode_alpha = msgspec.msgpack.Decoder(list[tuple[str, str, int]]).decode
    for locale in LOCALES:
        alpha_items: list[tuple[str, str, int]] = []
        for _, _, docs_path, _ in shard_specs[locale]:
            alpha_items.extend(
                decode_alpha(index_stream.compute_alpha_key_from_mem_shard(docs_path, locale))
            )
        alpha_items.sort()
        alpha_map = {doc_id: rank for rank, (_, _, doc_id) in enumerate(alpha_items, start=1)}

        mem_payloads: list[tuple[str, str, dict[str, object]]] = []
        for idx, (_, _, docs_path, recs_path) in enumerate(shard_specs[locale]):
            mem_payloads.extend(
                index_stream.iter_mem_shard_payloads(
                    docs_path,
                    recs_path,
                    locale,
                    alpha_source=(None, 0, alpha_map),
                    shared_meta_path=shared_meta_path,
                    dialogue_bucket_path=dlg_buckets[locale][idx],
                    unlink_inputs=False,
                )
            )
        sqlite_payloads = list(index_stream.iter_doc_payloads(db_path, locale))
        assert mem_payloads == sqlite_payloads, f"Payload mismatch for locale {locale}"
        assert len(mem_payloads) > 0


def test_overlapped_stage45_matches_sequential_sqlite_and_tantivy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text_result, by_channel = _build_rich_overlapped_synthetic_inputs(extra_padding_per_locale=600)
    monkeypatch.setattr(builder_mod, "detect_memory_bytes", lambda: 32 * 1024**3)
    out_seq = tmp_path / "seq_bundle"
    out_ovl = tmp_path / "ovl_bundle"

    mf_seq = build_bundle_from_pipeline_result(
        text_result,
        out_seq,
        dialogue=by_channel,
        heap_size=15_000_000,
        num_threads=1,
        workers=1,
        built_at_utc="2026-01-01T00:00:00Z",
    )
    stages: list[tuple[int, int]] = []
    mf_ovl = build_bundle_from_pipeline_result(
        text_result,
        out_ovl,
        dialogue_builder=lambda _tm, _sub: by_channel,
        heap_size=15_000_000,
        num_threads=1,
        workers=4,
        built_at_utc="2026-01-01T00:00:00Z",
        on_stage=lambda step, total, _lbl: stages.append((step, total)),
    )
    assert stages == [(1, 3), (2, 3), (3, 3)]
    assert mf_ovl.effective_latest == mf_seq.effective_latest
    assert (out_seq / "data.sqlite").read_bytes() == (out_ovl / "data.sqlite").read_bytes()
    assert mf_ovl.sha256["data.sqlite"] == mf_seq.sha256["data.sqlite"]
    assert inspect_bundle(out_ovl).checksums_ok is True

    with (
        q.BundleSearcher(out_seq, manifest_sha256=None) as s1,
        q.BundleSearcher(out_ovl, manifest_sha256=None) as s2,
    ):
        for req in (
            q.SearchRequest(locale="CHS", query=q.FuzzyQuery(text="风神"), sort="alpha_asc"),
            q.SearchRequest(locale="CHS", channel="BETA", ref_kinds=["dialogue"], sort="newest"),
            q.SearchRequest(locale="CHS", chapter_id=101, sort="alpha_asc"),
            q.SearchRequest(locale="CHS", activity_id=501, sort="alpha_asc"),
            q.SearchRequest(locale="CHS", text_sources=["Subtitle"], sort="alpha_asc"),
            q.SearchRequest(locale="CHS", excel_filename="KeepBoth", sort="alpha_asc"),
            q.SearchRequest(locale="CHS", changelog="modified", sort="alpha_asc"),
            q.SearchRequest(locale="EN", query=q.FuzzyQuery(text="Barbatos"), sort="alpha_asc"),
            q.SearchRequest(
                locale="EN",
                query=q.ExactQuery(expr=q.ExactTerm(text="ΟΔΥΣΣΕΥΣ"), case_sensitive=True),
                sort="alpha_asc",
            ),
            q.SearchRequest(
                locale="EN",
                query=q.ExactQuery(expr=q.ExactTerm(text="paimon’s"), case_sensitive=False),
                sort="alpha_asc",
            ),
            q.SearchRequest(locale="EN", channel="BETA", activity_id=502, sort="newest"),
            q.SearchRequest(locale="EN", speaker_name="Amber", sort="alpha_asc"),
            q.SearchRequest(locale="EN", include_history=True, sort="oldest"),
        ):
            r1 = s1.text.search(req)
            r2 = s2.text.search(req)
            assert r1.total == r2.total and [h.doc_id for h in r1.hits] == [
                h.doc_id for h in r2.hits
            ], f"Search parity mismatch for {req!r}"

    def _boom_dlg(_tm: object, _sub: object) -> dict[Channel, dm.DialogueBuildResult]:
        raise RuntimeError("overlapped dialogue boom")

    fail_out = tmp_path / "ovl_fail"
    with pytest.raises(RuntimeError, match="overlapped dialogue boom"):
        build_bundle_from_pipeline_result(
            text_result,
            fail_out,
            dialogue_builder=_boom_dlg,
            heap_size=15_000_000,
            num_threads=1,
            workers=4,
        )
    assert not fail_out.exists()
    assert not list(tmp_path.glob(".*.build.*"))
