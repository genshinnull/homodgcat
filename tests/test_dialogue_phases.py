from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import closing
from pathlib import Path
from typing import override

import anyio
from litestar import Litestar
from litestar.testing import AsyncTestClient

from homodgcat.bundle import models as bm
from homodgcat.core.types import ChangeKind, Channel, Locale, TextSource
from homodgcat.core.version import encode_version
from homodgcat.dialogue import assembler as asm
from homodgcat.dialogue import dedup_link as dl
from homodgcat.dialogue import extractors as ex
from homodgcat.dialogue import models as dm
from homodgcat.dialogue import ordering
from homodgcat.dialogue import speakers as spk
from homodgcat.dialogue import voice as dv
from homodgcat.pipeline.builder import build_bundle, build_bundle_from_pipeline_result
from homodgcat.query import (
    AddedChange,
    BundleSearcher,
    ChangelogSpeakerBreakdown,
    CollectionSpeakerBreakdown,
    DialogueChangeFilterCounts,
    DialogueVoiceRefView,
    FlatCollectionContent,
    ModifiedChange,
    QuestCollectionContent,
    RedactedVoiceCueView,
)
from homodgcat.schemas import models as sm
from homodgcat.sources.dir_reader import DirectorySnapshotReader
from homodgcat.web.app import create_app
from homodgcat.web.settings import WebSettings
from tests import _fixtures as fx

REPO_ROOT = Path(__file__).resolve().parent.parent
WEB_ROOT = REPO_ROOT / "web"


def _make_stub_web_app(bundle_dir: Path, tmp_path: Path) -> Litestar:
    web_root = tmp_path / "web"
    templates_dir = web_root / "templates"
    templates_dir.mkdir(parents=True, exist_ok=True)
    (templates_dir / "base.html.j2").write_text(
        (WEB_ROOT / "templates" / "base.html.j2").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    public_dir = web_root / "public"
    public_dir.mkdir(exist_ok=True)
    assets_dir = web_root / "dist"
    (assets_dir / "assets").mkdir(parents=True, exist_ok=True)
    for target in (public_dir, assets_dir):
        for name, body in (
            ("favicon.ico", b"\x00\x00\x01\x00ico-stub"),
            ("favicon.png", b"\x89PNG\r\n\x1a\npng-stub"),
            ("apple-touch-icon.png", b"\x89PNG\r\n\x1a\napple-stub"),
        ):
            (target / name).write_bytes(body)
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


def _ver(
    code: int,
    label: str,
    channel: Channel,
    seq_idx: int,
    has_textmap: bool,
    has_readable: bool,
    has_subtitle: bool,
) -> bm.VersionRow:
    return bm.VersionRow(
        code=code,
        label=label,
        channel=channel,
        seq_idx=seq_idx,
        has_textmap=has_textmap,
        has_readable=has_readable,
        has_subtitle=has_subtitle,
    )


def _dt(
    doc_id: int,
    locale: Locale,
    text_source: TextSource,
    text: str,
    ruby_json: str,
    value_first_seen_code: int,
    in_latest_rel: bool,
    in_latest_beta: bool,
    has_rel: bool,
) -> bm.DistinctTextRow:
    return bm.DistinctTextRow(
        doc_id=doc_id,
        locale=locale,
        text_source=text_source,
        text=text,
        ruby_json=ruby_json,
        value_first_seen_code=value_first_seen_code,
        in_latest_rel=in_latest_rel,
        in_latest_beta=in_latest_beta,
        has_rel=has_rel,
    )


def _tr(
    doc_id: int,
    locale: Locale,
    text_source: TextSource,
    text_key: str,
    pair_first_seen_code: int,
    spans_rel: str,
    spans_all: str,
    in_latest_rel: bool,
    in_latest_beta: bool,
    has_rel: bool,
) -> bm.TextRecordRow:
    return bm.TextRecordRow(
        doc_id=doc_id,
        locale=locale,
        text_source=text_source,
        text_key=text_key,
        pair_first_seen_code=pair_first_seen_code,
        spans_rel=spans_rel,
        spans_all=spans_all,
        in_latest_rel=in_latest_rel,
        in_latest_beta=in_latest_beta,
        has_rel=has_rel,
    )


def _cl(
    channel: Channel,
    locale: Locale,
    text_source: TextSource,
    text_key: str,
    change_kind: ChangeKind,
    old_doc_id: int | None,
    new_doc_id: int,
) -> bm.ChangelogEntryRow:
    return bm.ChangelogEntryRow(
        channel=channel,
        locale=locale,
        text_source=text_source,
        text_key=text_key,
        change_kind=change_kind,
        old_doc_id=old_doc_id,
        new_doc_id=new_doc_id,
    )


def _write_json(root: Path, rel_path: str, payload: object) -> None:
    target = root / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _node(
    node_id: int,
    content_hash: int,
    *,
    role_type: str | None = "TALK_ROLE_NPC",
    role_id: str | None = "1001",
    role_name_hash: int | None = None,
    next_dialogs: tuple[int, ...] = (),
) -> dm.RawDialogNode:
    return dm.RawDialogNode(
        id=node_id,
        content_hash=content_hash,
        talk_role_type=role_type,
        talk_role_id=role_id,
        role_name_hash=role_name_hash,
        next_dialogs=next_dialogs,
    )


def test_phase1_rel_inactive_talk_blocked_in_beta_overlay(tmp_path: Path) -> None:
    rel_dir = tmp_path / "rel"
    beta_dir = tmp_path / "beta"

    legacy_gadget_doc = {
        "talkId": 6800211,
        "type": "GADGET",
        "dialogList": [
            {
                "id": 680021101,
                "talkRole": {"type": "TALK_ROLE_NPC", "id": "1001"},
                "talkContentTextMapHash": 55001,
            }
        ],
    }
    legacy_gd_overlap_doc = {
        "talkId": 6800001,
        "type": "GADGET",
        "dialogList": [
            {
                "id": 680000101,
                "talkRole": {"type": "TALK_ROLE_NPC", "id": "1001"},
                "talkContentTextMapHash": 55002,
            }
        ],
    }
    active_rel_doc = {
        "talkId": 10001,
        "type": "FREE",
        "dialogList": [
            {
                "id": 1000101,
                "talkRole": {"type": "TALK_ROLE_NPC", "id": "1001"},
                "talkContentTextMapHash": 55003,
                "ACTIVE_MARKER": 1,
            }
        ],
    }
    new_beta_doc = {
        "talkId": 99001,
        "type": "FREE",
        "dialogList": [
            {
                "id": 9900101,
                "talkRole": {"type": "TALK_ROLE_NPC", "id": "1001"},
                "talkContentTextMapHash": 55004,
            }
        ],
    }
    empty_stub_doc = {"talkId": 77777, "type": "FREE"}

    for root in (rel_dir, beta_dir):
        _write_json(root, "BinOutput/Talk/Gadget/6800211.json", legacy_gadget_doc)
        _write_json(root, "BinOutput/Talk/Gadget/6800001.json", legacy_gd_overlap_doc)
        _write_json(root, "BinOutput/Talk/Free/10001.json", active_rel_doc)
        _write_json(root, "BinOutput/Talk/Free/77777.json", empty_stub_doc)
    _write_json(beta_dir, "BinOutput/Talk/Free/99001.json", new_beta_doc)

    rel_mapping = sm.FieldMapping(
        version="7.3",
        sources={
            sm.BINOUTPUT_TALK_GROUP: sm.SourceFieldMapping(
                fields={
                    "talkId": "talkId",
                    "type": "type",
                    "dialogList": "dialogList",
                    "dialogList.id": "id",
                    "dialogList.talkRole": "talkRole",
                    "dialogList.talkRole.type": "type",
                    "dialogList.talkRole.id": "id",
                    "dialogList.talkContentTextMapHash": "talkContentTextMapHash",
                },
                required_element_keys=("ACTIVE_MARKER",),
            )
        },
    )
    beta_mapping = sm.FieldMapping(
        version="7.3.50",
        sources={
            sm.BINOUTPUT_TALK_GROUP: sm.SourceFieldMapping(
                fields=rel_mapping.sources[sm.BINOUTPUT_TALK_GROUP].fields,
                required_element_keys=(),
            )
        },
    )

    with DirectorySnapshotReader(rel_dir, tree_paths=None) as rel_reader:
        rel_talks, inactive_ids, inactive_paths = ex.extract_ordinary_talks_with_inactive(
            rel_reader,
            rel_mapping,
            sorted(rel_reader.list_files("BinOutput/Talk")),
            version_label="7.3",
        )
    with DirectorySnapshotReader(beta_dir, tree_paths=None) as beta_reader:
        beta_talks, _, _ = ex.extract_ordinary_talks_with_inactive(
            beta_reader,
            beta_mapping,
            sorted(beta_reader.list_files("BinOutput/Talk")),
            version_label="7.3.50",
        )

    assert [t.talk_id for t in rel_talks] == [10001]
    assert inactive_ids == frozenset({6800001, 6800211})
    assert inactive_paths == frozenset(
        {"BinOutput/Talk/Gadget/6800001.json", "BinOutput/Talk/Gadget/6800211.json"}
    )
    assert 77777 not in inactive_ids

    gd_node = _node(680000101, 55002)
    rel_raw = dm.RawDialogueSnapshot(
        version="7.3",
        ordinary_talks=rel_talks,
        global_dialog_nodes=(gd_node,),
        inactive_talk_ids=inactive_ids,
        inactive_talk_paths=inactive_paths,
    )
    beta_raw = dm.RawDialogueSnapshot(
        version="7.3.50",
        ordinary_talks=beta_talks,
        global_dialog_nodes=(gd_node,),
    )
    merged = dl.merge_rel_and_beta_raw_dialogue(rel_raw, beta_raw)
    assert sorted(t.talk_id for t in merged.raw.ordinary_talks) == [10001, 99001]
    assert merged.provenance.beta_only_talk_ids == frozenset({99001})

    tm_map = {"55001": "遗留文本", "55002": "全局对白", "55003": "已有对白", "55004": "新增对白"}
    doc_ids = {k: i for i, k in enumerate(tm_map, start=1)}
    rel_base = dl.build_dialogue_baseline(rel_raw, valid_text_hashes=frozenset({55002, 55003}))
    built = asm.build_dialogue_snapshot(
        merged.raw,
        doc_id_by_key_chs=doc_ids,
        doc_id_by_key_en=doc_ids,
        raw_textmap_chs=tm_map,
        raw_textmap_en=tm_map,
        previous_baseline=rel_base,
        baseline_doc_id_by_key_chs=doc_ids,
        baseline_doc_id_by_key_en=doc_ids,
        beta_provenance=merged.provenance,
    )
    assert all(c.collection_id != "talk_type:GADGET" for c in built.collections)
    assert any(c.collection_id == "global_dialog" and c.line_count == 1 for c in built.collections)
    assert [c.collection_id for c in built.changelog_collections] == ["talk_type:OTHER"]


def test_phase1_changelog_lines_decoupling_null_to_nonnull_and_counterpart(tmp_path: Path) -> None:
    v72 = encode_version("7.2")
    v73 = encode_version("7.3")
    v7350 = encode_version("7.3.50")
    versions = [
        _ver(v72, "7.2", "REL", 0, True, False, False),
        _ver(v73, "7.3", "REL", 1, True, False, False),
        _ver(v7350, "7.3.50", "BETA", 2, True, False, False),
    ]
    dtexts = [
        _dt(1, "CHS", "TextMap", "保持不变", "", v72, True, True, True),
        _dt(2, "EN", "TextMap", "Added EN translation", "", v7350, False, True, False),
        _dt(3, "CHS", "TextMap", "旧复用文案", "", v72, True, False, True),
        _dt(4, "CHS", "TextMap", "新复用文案", "", v7350, False, True, False),
        _dt(5, "EN", "TextMap", "Old reused text", "", v72, True, False, True),
        _dt(6, "EN", "TextMap", "New reused text", "", v7350, False, True, False),
        _dt(7, "CHS", "TextMap", "正式服原句", "", v73, True, False, True),
        _dt(8, "CHS", "TextMap", "测试服改句", "", v7350, False, True, False),
        _dt(9, "CHS", "TextMap", "中间测试服句", "", v7350, False, False, False),
    ]
    trecords = [
        _tr(1, "CHS", "TextMap", "1001", v72, "7.2-7.3", "7.2-7.3.50", True, True, True),
        _tr(2, "EN", "TextMap", "1001", v7350, "", "7.3.50", False, True, False),
        _tr(3, "CHS", "TextMap", "1002", v72, "7.2-7.3", "7.2-7.3", True, False, True),
        _tr(4, "CHS", "TextMap", "1002", v7350, "", "7.3.50", False, True, False),
        _tr(5, "EN", "TextMap", "1002", v72, "7.2-7.3", "7.2-7.3", True, False, True),
        _tr(6, "EN", "TextMap", "1002", v7350, "", "7.3.50", False, True, False),
        _tr(7, "CHS", "TextMap", "1003", v73, "7.3", "7.3", True, False, True),
        _tr(8, "CHS", "TextMap", "1003", v7350, "", "7.3.50", False, True, False),
    ]
    cl_entries = [
        _cl("BETA", "CHS", "TextMap", "1002", "modified", 3, 4),
        _cl("BETA", "EN", "TextMap", "1002", "modified", 5, 6),
        _cl("BETA", "CHS", "TextMap", "1003", "modified", 9, 8),
    ]
    text_res = fx.make_text_pipeline_result(
        versions=versions,
        distinct_texts=dtexts,
        text_records=trecords,
        changelog_entries=cl_entries,
        latest_rel_code=v73,
        previous_rel_code=v72,
        latest_beta_code=v7350,
        previous_beta_base_code=v73,
    )

    npcs = {1001: dm.RawNpc(id=1001, name_hash=50)}
    rel_raw = dm.RawDialogueSnapshot(
        version="7.3",
        npcs=npcs,
        quests={
            79080: dm.RawQuest(id=79080, quest_type="WQ", title_hash=60),
            79081: dm.RawQuest(id=79081, quest_type="WQ", title_hash=61),
        },
        quest_binoutputs={
            79080: dm.RawQuestBinOutput(id=79080, talks=(dm.RawQuestTalkLink(talk_id=790801),)),
            79081: dm.RawQuestBinOutput(id=79081, talks=(dm.RawQuestTalkLink(talk_id=790811),)),
        },
        ordinary_talks=(
            dm.RawTalk(
                talk_id=790801,
                source_path="BinOutput/Talk/Quest/790801.json",
                dialog_list=(_node(7908001, 1001),),
            ),
            dm.RawTalk(
                talk_id=790811,
                source_path="BinOutput/Talk/Quest/790811.json",
                dialog_list=(_node(7908101, 1003),),
            ),
        ),
    )
    beta_raw = dm.RawDialogueSnapshot(
        version="7.3.50",
        npcs=npcs,
        quests=rel_raw.quests,
        quest_binoutputs=rel_raw.quest_binoutputs,
        ordinary_talks=(
            dm.RawTalk(
                talk_id=790801,
                source_path="BinOutput/Talk/Quest/790801.json",
                dialog_list=(_node(7908001, 1001),),
            ),
            dm.RawTalk(
                talk_id=790811,
                source_path="BinOutput/Talk/Quest/790811.json",
                dialog_list=(
                    _node(7908101, 1003, next_dialogs=(7908102,)),
                    _node(7908102, 1002),
                ),
            ),
        ),
    )

    rel_doc_chs = {"1001": 1, "1002": 3, "1003": 7}
    rel_doc_en = {"1002": 5}
    beta_doc_chs = {"1001": 1, "1002": 4, "1003": 8}
    beta_doc_en = {"1001": 2, "1002": 6}
    meta_chs = {"50": "派蒙", "60": "仅英译新增任务", "61": "复用与修改任务"}
    meta_en = {"50": "Paimon", "60": "EN Added Quest", "61": "Reused and Modified Quest"}

    rel_base = dl.build_dialogue_baseline(rel_raw, valid_text_hashes=frozenset({1001, 1003}))
    rel_built = asm.build_dialogue_snapshot(
        rel_raw,
        doc_id_by_key_chs=rel_doc_chs,
        doc_id_by_key_en=rel_doc_en,
        raw_textmap_chs=meta_chs,
        raw_textmap_en=meta_en,
    )
    beta_built = asm.build_dialogue_snapshot(
        beta_raw,
        doc_id_by_key_chs=beta_doc_chs,
        doc_id_by_key_en=beta_doc_en,
        raw_textmap_chs=meta_chs,
        raw_textmap_en=meta_en,
        previous_baseline=rel_base,
        baseline_doc_id_by_key_chs=rel_doc_chs,
        baseline_doc_id_by_key_en=rel_doc_en,
    )

    out_dir = tmp_path / "phase1_bundle"
    build_bundle_from_pipeline_result(
        text_res,
        out_dir,
        dialogue={"REL": rel_built, "BETA": beta_built},
        heap_size=15_000_000,
        num_threads=1,
    )

    with BundleSearcher(out_dir, manifest_sha256=None) as searcher:
        dlg = searcher.dialogue
        cl_chs = dlg.changelog(channel="BETA", locale="CHS")
        cl_en = dlg.changelog(channel="BETA", locale="EN")
        assert [e.collection.collection_id for e in cl_chs.entries] == ["quest:79081"]
        assert [
            (e.collection.collection_id, e.new_line_count, e.modified_line_count)
            for e in cl_en.entries
        ] == [
            ("quest:79080", 1, 0),
            ("quest:79081", 1, 0),
        ]

        q79080_chs = dlg.get_collection("quest:79080", channel="BETA", locale="CHS")
        assert q79080_chs.changelog_new_line_count == 0
        assert q79080_chs.changelog_modified_line_count == 0
        assert q79080_chs.counterpart_locale == "EN"
        assert q79080_chs.counterpart_changelog_new_line_count == 1
        assert q79080_chs.counterpart_changelog_modified_line_count == 0
        assert q79080_chs.secondary_changelog_new_line_count == 0
        assert q79080_chs.other_channel_has_changelog is False

        q79080_bi = dlg.get_collection(
            "quest:79080", channel="BETA", locale="CHS", secondary_locale="EN"
        )
        assert q79080_bi.secondary_changelog_new_line_count == 1

        q79080_content = dlg.get_collection_content(
            "quest:79080",
            channel="BETA",
            locale="CHS",
            secondary_locale="EN",
            include_changes=True,
        )
        assert isinstance(q79080_content, QuestCollectionContent)
        line0 = q79080_content.unattached_conversations[0].lines[0]
        assert line0.change is None
        assert line0.secondary is not None
        assert isinstance(line0.secondary.change, AddedChange)

        q79081_content = dlg.get_collection_content(
            "quest:79081", channel="BETA", locale="CHS", include_changes=True
        )
        assert isinstance(q79081_content, QuestCollectionContent)
        l_mod, l_reused = q79081_content.unattached_conversations[0].lines
        assert isinstance(l_mod.change, ModifiedChange)
        assert l_mod.change.old_doc_id == 7
        assert len(l_mod.change.diff) > 0
        assert isinstance(l_reused.change, AddedChange)


def test_phase1_unbounded_pool_changes_only_and_web_route(tmp_path: Path) -> None:
    v72 = encode_version("7.2")
    v73 = encode_version("7.3")
    versions = [
        _ver(v72, "7.2", "REL", 0, True, False, False),
        _ver(v73, "7.3", "REL", 1, True, False, False),
    ]
    dtexts = [
        _dt(1, "CHS", "TextMap", "静态对白", "", v72, True, False, True),
        _dt(2, "EN", "TextMap", "Static line", "", v72, True, False, True),
        _dt(3, "CHS", "TextMap", "旧中文对白", "", v72, False, False, True),
        _dt(4, "CHS", "TextMap", "新中文对白", "", v73, True, False, True),
        _dt(5, "EN", "TextMap", "Stable EN", "", v72, True, False, True),
        _dt(6, "EN", "TextMap", "Brand new EN line", "", v73, True, False, True),
    ]
    trecords = [
        _tr(1, "CHS", "TextMap", "10", v72, "7.2-7.3", "7.2-7.3", True, False, True),
        _tr(2, "EN", "TextMap", "10", v72, "7.2-7.3", "7.2-7.3", True, False, True),
        _tr(4, "CHS", "TextMap", "20", v73, "7.3", "7.3", True, False, True),
        _tr(5, "EN", "TextMap", "20", v72, "7.2-7.3", "7.2-7.3", True, False, True),
        _tr(6, "EN", "TextMap", "30", v73, "7.3", "7.3", True, False, True),
    ]
    text_res = fx.make_text_pipeline_result(
        versions=versions,
        distinct_texts=dtexts,
        text_records=trecords,
        latest_rel_code=v73,
        previous_rel_code=v72,
    )
    dlg = dm.DialogueBuildResult(
        version="7.3",
        previous_version="7.2",
        speakers=[dm.SpeakerRecord(speaker_id=1, name_chs="路人", name_en="NPC", line_count=3)],
        activities=[],
        activity_links=[],
        chapters=[],
        collections=[
            dm.DialogueCollectionRecord(
                collection_id="talk_type:FREE",
                kind="talk_type",
                sort_order=1,
                title_chs="FREE",
                title_en="FREE",
                line_count=3,
                conversation_count=3,
            )
        ],
        quests=[],
        subquests=[],
        conversations=[
            dm.ConversationRecord(
                conversation_id=1,
                conv_key="talk_type:FREE/talk:1:101:0",
                collection_id="talk_type:FREE",
                source_kind="talk",
                talk_id=1,
                talk_type="FREE",
                seq_idx=0,
                line_count=1,
            ),
            dm.ConversationRecord(
                conversation_id=2,
                conv_key="talk_type:FREE/talk:2:102:0",
                collection_id="talk_type:FREE",
                source_kind="talk",
                talk_id=2,
                talk_type="FREE",
                seq_idx=1,
                line_count=1,
            ),
            dm.ConversationRecord(
                conversation_id=3,
                conv_key="talk_type:FREE/talk:3:103:0",
                collection_id="talk_type:FREE",
                source_kind="talk",
                talk_id=3,
                talk_type="FREE",
                seq_idx=2,
                line_count=1,
            ),
        ],
        dialogue_lines=[
            dm.DialogueLineRecord(
                line_id=1,
                conversation_id=1,
                collection_id="talk_type:FREE",
                seq_idx=0,
                dialog_node_id=101,
                text_key="10",
                doc_id_chs=1,
                doc_id_en=2,
                speaker_id=1,
            ),
            dm.DialogueLineRecord(
                line_id=2,
                conversation_id=2,
                collection_id="talk_type:FREE",
                seq_idx=0,
                dialog_node_id=102,
                text_key="20",
                doc_id_chs=4,
                doc_id_en=5,
                speaker_id=1,
            ),
            dm.DialogueLineRecord(
                line_id=3,
                conversation_id=3,
                collection_id="talk_type:FREE",
                seq_idx=0,
                dialog_node_id=103,
                text_key="30",
                doc_id_chs=None,
                doc_id_en=6,
                speaker_id=1,
            ),
        ],
        collection_speaker_counts=[
            dm.CollectionSpeakerCountRecord(
                collection_id="talk_type:FREE", speaker_id=1, line_count=3
            )
        ],
        changelog_lines=[
            dm.DialogueChangelogLineRecord(line_id=2, change_kind_chs="modified", old_doc_id_chs=3),
            dm.DialogueChangelogLineRecord(line_id=3, change_kind_en="added"),
        ],
        changelog_collections=[
            dm.DialogueChangelogCollectionRecord(
                collection_id="talk_type:FREE",
                is_new_collection=False,
                new_line_count_chs=0,
                new_line_count_en=1,
                modified_line_count_chs=1,
                modified_line_count_en=0,
            )
        ],
        changelog_speakers=[
            dm.DialogueChangelogSpeakerRecord(
                collection_id="talk_type:FREE",
                speaker_id=1,
                new_line_count_en=1,
                modified_line_count_chs=1,
            )
        ],
    )
    out_dir = tmp_path / "pool_changes_bundle"
    build_bundle_from_pipeline_result(
        text_res, out_dir, dialogue=dlg, heap_size=15_000_000, num_threads=1
    )

    with BundleSearcher(out_dir, manifest_sha256=None) as searcher:
        chs_page = searcher.dialogue.get_pool_page(
            "talk_type:FREE", locale="CHS", changes_only=True
        )
        assert chs_page.changes_only is True
        assert chs_page.total_conversations == 1
        assert [c.conversation_key for c in chs_page.conversations] == [
            "talk_type:FREE/talk:2:102:0"
        ]
        assert isinstance(chs_page.conversations[0].lines[0].change, ModifiedChange)
        assert chs_page.conversations[0].lines[0].change.old_doc_id == 3

        en_page = searcher.dialogue.get_pool_page("talk_type:FREE", locale="EN", changes_only=True)
        assert en_page.total_conversations == 1
        assert [c.conversation_key for c in en_page.conversations] == [
            "talk_type:FREE/talk:3:103:0"
        ]
        assert isinstance(en_page.conversations[0].lines[0].change, AddedChange)

        bi_page = searcher.dialogue.get_pool_page(
            "talk_type:FREE", locale="CHS", secondary_locale="EN", changes_only=True
        )
        assert bi_page.total_conversations == 2

        win = searcher.dialogue.get_pool_window(
            "talk_type:FREE", 102, locale="CHS", include_changes=True
        )
        by_key = {c.conversation_key: c for c in win.conversations}
        assert isinstance(by_key["talk_type:FREE/talk:2:102:0"].lines[0].change, ModifiedChange)

    async def _check_web() -> None:
        app = _make_stub_web_app(out_dir, tmp_path / "web_pool")
        headers = {"X-Inertia": "true"}
        async with AsyncTestClient(app=app) as client:
            resp = await client.get(
                "/dialogue/collections/talk_type:FREE",
                params={"locale": "CHS", "changes": "1"},
                headers=headers,
            )
            assert resp.status_code == 200
            props = resp.json()["props"]
            assert props["pool_page"]["changes_only"] is True
            assert props["pool_page"]["total_conversations"] == 1
            assert (
                props["pool_page"]["conversations"][0]["lines"][0]["change"]["kind"] == "modified"
            )

    anyio.run(_check_web)


def test_phase2_multi_beta_split_baselines_and_directory_filters(tmp_path: Path) -> None:
    ws = fx.build_synthetic_workspace(
        tmp_path / "multi_beta_ws",
        rel_dialogue=True,
        beta_dialogue=True,
    )
    out_dir = tmp_path / "multi_beta_bundle"
    build_bundle(
        out_dir=out_dir,
        sources_path=ws.sources_path,
        registry_path=ws.registry_path,
        substitutions_path=ws.substitutions_path,
        schemas_dir=ws.schemas_dir,
        heap_size=15_000_000,
        num_threads=1,
        workers=1,
    )

    with BundleSearcher(out_dir, manifest_sha256=None) as searcher:
        dlg = searcher.dialogue
        beta_cl = dlg.changelog(channel="BETA", locale="EN")
        assert (beta_cl.from_version, beta_cl.to_version) == ("7.2", "7.2.51")

        excel_cl = searcher.excel.changelog(channel="BETA", locale="EN")
        assert (excel_cl.from_version, excel_cl.to_version) == ("7.2", "7.2.51")

        q_beta_new_content = dlg.get_collection_content(
            f"quest:{fx.MQ_BETA_NEW}", channel="BETA", locale="EN", include_changes=True
        )
        assert isinstance(q_beta_new_content, QuestCollectionContent)
        q_lines = [
            ln
            for sq in q_beta_new_content.subquests
            for conv in sq.conversations
            for ln in conv.lines
        ] + [ln for conv in q_beta_new_content.unattached_conversations for ln in conv.lines]
        assert len(q_lines) == 2
        assert all(isinstance(ln.change, AddedChange) for ln in q_lines)

        quests_all = dlg.list_quests(channel="BETA", locale="EN", change_filter="all")
        quests_changed = dlg.list_quests(channel="BETA", locale="EN", change_filter="changed")
        quests_new = dlg.list_quests(channel="BETA", locale="EN", change_filter="new")
        assert quests_all.filter_counts is not None
        assert quests_all.filter_counts == DialogueChangeFilterCounts(
            all=quests_all.total,
            changed=quests_changed.total,
            new=quests_new.total,
        )
        assert quests_new.total <= quests_changed.total <= quests_all.total
        assert f"quest:{fx.MQ_BETA_NEW}" in {q.collection_id for q in quests_new.quests}
        assert f"quest:{fx.MQ_BETA_REDACTED}" in {q.collection_id for q in quests_new.quests}
        assert all(q.changelog_status == "new" for q in quests_new.quests)
        assert all(q.changelog_status in ("changed", "new") for q in quests_changed.quests)

        pools_new = dlg.list_collections(
            channel="BETA", locale="EN", kind="talk_type", change_filter="new"
        )
        assert pools_new == []

        rel_chapters = dlg.list_chapters(channel="REL", locale="EN", change_filter="all")
        rel_chapters_changed = dlg.list_chapters(
            channel="REL", locale="EN", change_filter="changed"
        )
        rel_chapters_new = dlg.list_chapters(channel="REL", locale="EN", change_filter="new")
        assert len(rel_chapters_new) <= len(rel_chapters_changed) <= len(rel_chapters)

    async def _check_web() -> None:
        app = _make_stub_web_app(out_dir, tmp_path / "web_phase2")
        headers = {"X-Inertia": "true"}
        async with AsyncTestClient(app=app) as client:
            home_beta = await client.get("/", params={"channel": "BETA"}, headers=headers)
            assert home_beta.status_code == 200
            ps = home_beta.json()["props"]["patch_summary"]
            assert ps["to_version"] == "7.2.51"
            assert ps["text_from_version"] == "7.2.50"
            assert ps["excel_from_version"] == "7.2"
            assert ps["dialogue_from_version"] == "7.2"

            dlg_quests_new = await client.get(
                "/dialogue",
                params={"channel": "BETA", "tab": "quests", "change": "new", "locale": "EN"},
                headers=headers,
            )
            assert dlg_quests_new.status_code == 200
            props = dlg_quests_new.json()["props"]
            assert props["state"]["change"] == "new"
            assert props["filter_counts"]["new"] == props["quests_page"]["total"]
            assert all(q["changelog_status"] == "new" for q in props["quests_page"]["quests"])

            for tab_name in ("chapters", "tags", "events", "anecdotes", "pools"):
                tab_resp = await client.get(
                    "/dialogue",
                    params={
                        "channel": "BETA",
                        "tab": tab_name,
                        "change": "changed",
                        "locale": "EN",
                    },
                    headers=headers,
                )
                assert tab_resp.status_code == 200
                tab_props = tab_resp.json()["props"]
                assert tab_props["state"]["change"] == "changed"
                assert tab_props["filter_counts"] is not None
                fc = tab_props["filter_counts"]
                assert fc["new"] <= fc["changed"] <= fc["all"]
                if tab_name == "pools":
                    assert fc["new"] == 0

    anyio.run(_check_web)


def test_phase3_and_phase4_voices_redacted_reminders_and_speaker_rules(tmp_path: Path) -> None:
    v73 = encode_version("7.3")
    v7350 = encode_version("7.3.50")
    versions = [
        _ver(v73, "7.3", "REL", 0, True, False, False),
        _ver(v7350, "7.3.50", "BETA", 1, True, False, False),
    ]
    dtexts = [
        _dt(1, "CHS", "TextMap", "正式服共享有配音", "", v73, True, True, True),
        _dt(2, "EN", "TextMap", "Shared voiced line", "", v73, True, True, True),
        _dt(3, "CHS", "TextMap", "测试服新增有配音", "", v7350, False, True, False),
        _dt(4, "EN", "TextMap", "Beta voiced line", "", v7350, False, True, False),
        _dt(5, "CHS", "TextMap", "测试服新增无配音", "", v7350, False, True, False),
        _dt(6, "EN", "TextMap", "Beta unvoiced line", "", v7350, False, True, False),
    ]
    trecords = [
        _tr(1, "CHS", "TextMap", "101", v73, "7.3", "7.3-7.3.50", True, True, True),
        _tr(2, "EN", "TextMap", "101", v73, "7.3", "7.3-7.3.50", True, True, True),
        _tr(3, "CHS", "TextMap", "102", v7350, "", "7.3.50", False, True, False),
        _tr(4, "EN", "TextMap", "102", v7350, "", "7.3.50", False, True, False),
        _tr(5, "CHS", "TextMap", "103", v7350, "", "7.3.50", False, True, False),
        _tr(6, "EN", "TextMap", "103", v7350, "", "7.3.50", False, True, False),
    ]
    text_res = fx.make_text_pipeline_result(
        versions=versions,
        distinct_texts=dtexts,
        text_records=trecords,
        latest_rel_code=v73,
        latest_beta_code=v7350,
        previous_beta_base_code=v73,
    )

    npcs = {
        1001: dm.RawNpc(id=1001, name_hash=501),
        1005: dm.RawNpc(id=1005, name_hash=505),
        3630: dm.RawNpc(id=3630, name_hash=530),
    }
    meta_chs = {
        "501": "安柏",
        "505": "派蒙",
        "530": "弗拉斯特",
        "601": "已有任务",
        "602": "保留说话人保密任务",
        "603": "纯空白无配音保密任务",
        "604": "有配音线索逸闻",
    }
    meta_en = {
        "501": "Amber",
        "505": "Paimon",
        "530": "Vlast",
        "601": "Existing Quest",
        "602": "Unredacted Speaker Quest",
        "603": "Silent Redacted Quest",
        "604": "Voiced Cue Anecdote",
    }
    subs = fx.default_substitutions()

    rel_raw = dm.RawDialogueSnapshot(
        version="7.3",
        npcs=npcs,
        quests={100: dm.RawQuest(id=100, quest_type="AQ", title_hash=601)},
        quest_binoutputs={
            100: dm.RawQuestBinOutput(
                id=100,
                subquests=(dm.RawSubquest(sub_id=10001, order=1),),
                talks=(dm.RawQuestTalkLink(talk_id=10001),),
            )
        },
        ordinary_talks=(
            dm.RawTalk(
                talk_id=10001,
                source_path="BinOutput/Talk/Quest/10001.json",
                dialog_list=(_node(100011, 101, role_id="1001"),),
            ),
        ),
    )
    beta_only_raw = dm.RawDialogueSnapshot(
        version="7.3.50",
        npcs=npcs,
        quests={
            77015: dm.RawQuest(id=77015, quest_type="WQ", title_hash=602),
            76142: dm.RawQuest(id=76142, quest_type="WQ", title_hash=603),
        },
        anecdotes={110501: dm.RawAnecdote(id=110501, storyboard_ids=(501,), title_hash=604)},
        quest_binoutputs={
            100: dm.RawQuestBinOutput(
                id=100,
                talks=(dm.RawQuestTalkLink(talk_id=10002),),
            ),
            77015: dm.RawQuestBinOutput(
                id=77015,
                subquests=(dm.RawSubquest(sub_id=770151, order=1),),
                talks=(
                    dm.RawQuestTalkLink(
                        talk_id=7701501,
                        init_dialog=77015011,
                        begin_conds=(
                            dm.RawBeginCond(type="QUEST_COND_STATE_EQUAL", param=("770151", "2")),
                        ),
                    ),
                ),
            ),
            76142: dm.RawQuestBinOutput(
                id=76142,
                subquests=(dm.RawSubquest(sub_id=761421, order=1),),
                talks=(dm.RawQuestTalkLink(talk_id=7614206, init_dialog=76142061),),
            ),
        },
        storyboard_group_links=(
            dm.RawTalkLink(talk_id=6985402, target_id=501, init_dialog=69854021),
        ),
        ordinary_talks=(
            dm.RawTalk(
                talk_id=10002,
                source_path="BinOutput/Talk/Quest/10002.json",
                dialog_list=(
                    _node(100021, 102, role_id="1001", next_dialogs=(100022,)),
                    _node(100022, 103, role_id="1001"),
                ),
            ),
            dm.RawTalk(
                talk_id=7701501,
                source_path="BinOutput/Talk/Quest/7701501.json",
                dialog_list=(
                    _node(
                        77015011,
                        90001,
                        role_type="TALK_ROLE_NPC",
                        role_id="3630",
                        next_dialogs=(77015012,),
                    ),
                    _node(
                        77015012,
                        90002,
                        role_type="TALK_ROLE_PLAYER",
                        role_id=None,
                        next_dialogs=(77015013,),
                    ),
                    _node(77015013, 90003, role_type="TALK_ROLE_NPC", role_id="1005"),
                ),
            ),
            dm.RawTalk(
                talk_id=7614206,
                source_path="BinOutput/Talk/Quest/7614206.json",
                dialog_list=(
                    _node(
                        76142061,
                        90101,
                        role_type="TALK_ROLE_NPC",
                        role_id="1005",
                        next_dialogs=(76142062,),
                    ),
                    _node(76142062, 90102, role_type="TALK_ROLE_NPC", role_id="1005"),
                ),
            ),
            dm.RawTalk(
                talk_id=6985402,
                source_path="BinOutput/Talk/Activity/6985402.json",
                dialog_list=(
                    _node(
                        69854021,
                        90201,
                        role_type="TALK_ROLE_NPC",
                        role_id="1005",
                        role_name_hash=999888,
                        next_dialogs=(69854022, 69854023),
                    ),
                    _node(69854022, 90202, role_type="TALK_ROLE_NPC", role_id="1005"),
                    _node(69854023, 90203, role_type="TALK_ROLE_NPC", role_id="1005"),
                ),
            ),
        ),
        reminders=(
            dm.RawReminder(id=88001, next_reminder_id=88002, content_hash=95001),
            dm.RawReminder(id=88002, next_reminder_id=None, content_hash=95002),
        ),
    )
    merged = dl.merge_rel_and_beta_raw_dialogue(rel_raw, beta_only_raw)

    rel_voices = (
        dm.DialogueVoiceEntry(
            source_ns=dv.VOICE_NS_DIALOG,
            dialog_node_id=100011,
            refs=(
                dm.DialogueVoiceRefRecord(
                    source_file="VO_AQ/VO_amber/vo_AQ100_1_amber_01",
                    gender=dv.VOICE_GENDER_ANY,
                ),
            ),
        ),
    )
    beta_voices = (
        *rel_voices,
        dm.DialogueVoiceEntry(
            source_ns=dv.VOICE_NS_DIALOG,
            dialog_node_id=100021,
            refs=(
                dm.DialogueVoiceRefRecord(
                    source_file="VO_AQ/VO_hero/vo_AQ100_2_hero_01",
                    gender=dv.VOICE_GENDER_MALE,
                ),
                dm.DialogueVoiceRefRecord(
                    source_file="VO_AQ/VO_heroine/vo_AQ100_2_heroine_01",
                    gender=dv.VOICE_GENDER_FEMALE,
                ),
            ),
        ),
        dm.DialogueVoiceEntry(
            source_ns=dv.VOICE_NS_DIALOG,
            dialog_node_id=69854021,
            refs=(
                dm.DialogueVoiceRefRecord(
                    source_file="VO_EQ/VO_kinich/vo_EQ110_1_kinich_01",
                    gender=dv.VOICE_GENDER_ANY,
                ),
            ),
        ),
        dm.DialogueVoiceEntry(
            source_ns=dv.VOICE_NS_DIALOG,
            dialog_node_id=69854022,
            refs=(
                dm.DialogueVoiceRefRecord(
                    source_file="VO_EQ/VO_hero/vo_EQ110_1_hero_01",
                    gender=dv.VOICE_GENDER_MALE,
                ),
                dm.DialogueVoiceRefRecord(
                    source_file="VO_EQ/VO_heroine/vo_EQ110_1_heroine_01",
                    gender=dv.VOICE_GENDER_FEMALE,
                ),
            ),
        ),
        dm.DialogueVoiceEntry(
            source_ns=dv.VOICE_NS_REMINDER,
            dialog_node_id=88001,
            refs=(
                dm.DialogueVoiceRefRecord(
                    source_file="VO_AQ/VO_paimon/vo_REM88001_paimon_01",
                    gender=dv.VOICE_GENDER_ANY,
                ),
            ),
        ),
    )

    rel_doc_chs = {"101": 1}
    rel_doc_en = {"101": 2}
    beta_doc_chs = {"101": 1, "102": 3, "103": 5}
    beta_doc_en = {"101": 2, "102": 4, "103": 6}
    rel_base = dl.build_dialogue_baseline(rel_raw, valid_text_hashes=frozenset({101}))

    rel_built = asm.build_dialogue_snapshot(
        rel_raw,
        doc_id_by_key_chs=rel_doc_chs,
        doc_id_by_key_en=rel_doc_en,
        raw_textmap_chs=meta_chs,
        raw_textmap_en=meta_en,
        substitutions=subs,
        voice_entries=rel_voices,
    )
    beta_built = asm.build_dialogue_snapshot(
        merged.raw,
        doc_id_by_key_chs=beta_doc_chs,
        doc_id_by_key_en=beta_doc_en,
        raw_textmap_chs=meta_chs,
        raw_textmap_en=meta_en,
        substitutions=subs,
        previous_baseline=rel_base,
        baseline_doc_id_by_key_chs=rel_doc_chs,
        baseline_doc_id_by_key_en=rel_doc_en,
        beta_provenance=merged.provenance,
        voice_entries=beta_voices,
    )

    out_dir = tmp_path / "phase34_bundle"
    build_bundle_from_pipeline_result(
        text_res,
        out_dir,
        dialogue={"REL": rel_built, "BETA": beta_built},
        heap_size=15_000_000,
        num_threads=1,
    )

    with closing(sqlite3.connect(out_dir / bm.SQLITE_FILENAME)) as conn:
        cols = [row[1] for row in conn.execute("PRAGMA table_info(dialogue_lines)")]
        assert "voice" not in " ".join(cols).lower()
        shared_convs = conn.execute(
            "SELECT conv_key, in_rel, in_beta FROM conversations"
            " WHERE conv_key = 'quest:100/talk:10001:100011:0'"
        ).fetchall()
        assert shared_convs == [("quest:100/talk:10001:100011:0", 1, 1)]
        vlast_speakers = conn.execute(
            "SELECT speaker_id FROM speakers WHERE name_en = 'Vlast'"
        ).fetchall()
        assert vlast_speakers == []

    with BundleSearcher(out_dir, manifest_sha256=None) as searcher:
        dlg = searcher.dialogue

        q100_detail = dlg.get_collection("quest:100", channel="BETA", locale="EN")
        assert q100_detail.voiced_line_count == 2
        assert q100_detail.redacted_talk_count == 0
        assert q100_detail.speakers == [
            CollectionSpeakerBreakdown(name="Amber", line_count=3, voiced_line_count=2)
        ]

        q100_content = dlg.get_collection_content("quest:100", channel="BETA", locale="EN")
        assert isinstance(q100_content, QuestCollectionContent)
        talk1_lines = q100_content.unattached_conversations[0].lines
        assert talk1_lines[0].voices == [
            DialogueVoiceRefView(
                source_file="VO_AQ/VO_amber/vo_AQ100_1_amber_01",
                gender=dv.VOICE_GENDER_ANY,
            )
        ]
        talk2_lines = q100_content.unattached_conversations[1].lines
        assert talk2_lines[0].voices == [
            DialogueVoiceRefView(
                source_file="VO_AQ/VO_hero/vo_AQ100_2_hero_01",
                gender=dv.VOICE_GENDER_MALE,
            ),
            DialogueVoiceRefView(
                source_file="VO_AQ/VO_heroine/vo_AQ100_2_heroine_01",
                gender=dv.VOICE_GENDER_FEMALE,
            ),
        ]
        assert talk2_lines[1].voices == []

        cl_spks = dlg.changelog_added_speakers(channel="BETA", locale="EN")
        assert cl_spks == [
            ChangelogSpeakerBreakdown(name="Amber", new_line_count=2, new_voiced_line_count=1)
        ]
        amber_colls = dlg.changelog_speaker_collections("Amber", channel="BETA", locale="EN")
        assert len(amber_colls) == 1
        assert amber_colls[0].new_line_count == 2
        assert amber_colls[0].new_voiced_line_count == 1

        q77015_detail = dlg.get_collection("quest:77015", channel="BETA", locale="EN")
        assert q77015_detail.redacted_talk_count == 1
        q77015_content = dlg.get_collection_content("quest:77015", channel="BETA", locale="EN")
        assert isinstance(q77015_content, QuestCollectionContent)
        assert len(q77015_content.subquests) == 1
        assert len(q77015_content.subquests[0].redacted_talks) == 1
        rt77015 = q77015_content.subquests[0].redacted_talks[0]
        assert rt77015.talk_id == 7701501
        assert rt77015.has_unredacted_speakers is True
        assert [ln.speaker_name for ln in rt77015.lines] == ["Vlast", "Traveler", "Paimon"]
        assert [ln.secondary_speaker_name for ln in rt77015.lines] == [None, None, None]
        q77015_bilingual = dlg.get_collection_content(
            "quest:77015", channel="BETA", locale="EN", secondary_locale="CHS"
        )
        assert isinstance(q77015_bilingual, QuestCollectionContent)
        rt77015_bi = q77015_bilingual.subquests[0].redacted_talks[0]
        assert [ln.speaker_name for ln in rt77015_bi.lines] == ["Vlast", "Traveler", "Paimon"]
        assert [ln.secondary_speaker_name for ln in rt77015_bi.lines] == [
            "弗拉斯特",
            "旅行者",
            "派蒙",
        ]
        assert dlg.get_collection_speakers("quest:77015", channel="BETA", locale="EN") == []

        q76142_content = dlg.get_collection_content(
            "quest:76142", channel="BETA", locale="EN", secondary_locale="CHS"
        )
        assert isinstance(q76142_content, QuestCollectionContent)
        assert len(q76142_content.unattached_redacted_talks) == 1
        rt76142 = q76142_content.unattached_redacted_talks[0]
        assert rt76142.has_unredacted_speakers is False
        assert rt76142.voiced_line_count == 0
        assert [ln.speaker_name for ln in rt76142.lines] == [None, None]
        assert [ln.secondary_speaker_name for ln in rt76142.lines] == [None, None]

        anec_detail = dlg.get_collection("anecdote:110501", channel="BETA", locale="EN")
        assert anec_detail.collection.redacted_line_count == 3
        assert anec_detail.redacted_talk_count == 1
        assert anec_detail.redacted_voiced_line_count == 2
        assert anec_detail.redacted_voice_cues == [
            RedactedVoiceCueView(
                voice_dir="VO_hero/heroine",
                voice_token="hero/heroine",
                voiced_line_count=1,
                sample_file="VO_EQ/VO_hero/vo_EQ110_1_hero_01",
            ),
            RedactedVoiceCueView(
                voice_dir="VO_kinich",
                voice_token="kinich",
                voiced_line_count=1,
                sample_file="VO_EQ/VO_kinich/vo_EQ110_1_kinich_01",
            ),
        ]
        anec_content = dlg.get_collection_content("anecdote:110501", channel="BETA", locale="EN")
        assert isinstance(anec_content, FlatCollectionContent)
        assert len(anec_content.redacted_talks) == 1
        rt_anec = anec_content.redacted_talks[0]
        assert rt_anec.has_unredacted_speakers is False
        assert rt_anec.voiced_line_count == 2
        assert [ln.speaker_name for ln in rt_anec.lines] == [None, None, None]
        assert [ln.branch_depth for ln in rt_anec.lines] == [0, 1, 1]
        assert len(rt_anec.lines[0].voices) == 1
        assert len(rt_anec.lines[1].voices) == 2
        assert rt_anec.lines[2].voices == []

        rem_detail = dlg.get_collection("reminder", channel="BETA", locale="EN")
        assert rem_detail.collection.redacted_line_count == 2
        assert rem_detail.redacted_talk_count == 1
        assert rem_detail.redacted_voiced_line_count == 1
        assert rem_detail.redacted_voice_cues == [
            RedactedVoiceCueView(
                voice_dir="VO_paimon",
                voice_token="paimon",
                voiced_line_count=1,
                sample_file="VO_AQ/VO_paimon/vo_REM88001_paimon_01",
            )
        ]
        rem_pool = dlg.get_pool_page("reminder", channel="BETA", locale="EN")
        assert rem_pool.total_conversations == 0
        assert rem_pool.redacted_talks == []

        rem_redacted = dlg.get_redacted_talks_page("reminder", channel="BETA", locale="EN")
        assert rem_redacted.channel == "BETA"
        assert rem_redacted.locale == "EN"
        assert rem_redacted.secondary_locale is None
        assert rem_redacted.collection_id == "reminder"
        assert rem_redacted.total_talks == 1
        assert len(rem_redacted.talks) == 1
        assert rem_redacted.talks[0].source_kind == "reminder"
        assert rem_redacted.talks[0].line_count == 2
        assert rem_redacted.talks[0].voiced_line_count == 1
        assert [ln.dialog_node_id for ln in rem_redacted.talks[0].lines] == [88001, 88002]
        assert len(rem_redacted.talks[0].lines[0].voices) == 1
        assert rem_redacted.talks[0].lines[1].voices == []

        q77015_redacted = dlg.get_redacted_talks_page(
            "quest:77015", channel="BETA", locale="EN", secondary_locale="CHS"
        )
        assert q77015_redacted.total_talks == 1
        assert q77015_redacted.secondary_locale == "CHS"
        assert [ln.secondary_speaker_name for ln in q77015_redacted.talks[0].lines] == [
            "弗拉斯特",
            "旅行者",
            "派蒙",
        ]
        assert dlg.get_redacted_talks_page("reminder", channel="BETA", limit=0).talks == []
        assert dlg.get_redacted_talks_page("reminder", channel="BETA", offset=1).talks == []
        q100_redacted = dlg.get_redacted_talks_page("quest:100", channel="BETA")
        assert q100_redacted.total_talks == 0
        assert q100_redacted.talks == []


def test_other_channel_has_changelog_matches_readable_updates(tmp_path: Path) -> None:
    v72 = encode_version("7.2")
    v73 = encode_version("7.3")
    v7350 = encode_version("7.3.50")
    versions = [
        _ver(v72, "7.2", "REL", 0, True, False, False),
        _ver(v73, "7.3", "REL", 1, True, False, False),
        _ver(v7350, "7.3.50", "BETA", 2, True, False, False),
    ]
    dtexts = [
        _dt(1, "CHS", "TextMap", "机关旧台词", "", v72, True, True, True),
        _dt(2, "EN", "TextMap", "Old gadget line", "", v72, True, True, True),
        _dt(3, "CHS", "TextMap", "机关新增台词", "", v73, True, True, True),
        _dt(4, "EN", "TextMap", "New gadget line", "", v73, True, True, True),
        _dt(5, "CHS", "TextMap", "新任务初始台词", "", v73, True, False, True),
        _dt(6, "EN", "TextMap", "New quest line", "", v73, True, True, True),
        _dt(7, "CHS", "TextMap", "新任务测试服修订", "", v7350, False, True, False),
    ]
    trecords = [
        _tr(1, "CHS", "TextMap", "1001", v72, "7.2–7.3", "7.2–7.3.50", True, True, True),
        _tr(2, "EN", "TextMap", "1001", v72, "7.2–7.3", "7.2–7.3.50", True, True, True),
        _tr(3, "CHS", "TextMap", "1002", v73, "7.3", "7.3–7.3.50", True, True, True),
        _tr(4, "EN", "TextMap", "1002", v73, "7.3", "7.3–7.3.50", True, True, True),
        _tr(5, "CHS", "TextMap", "2001", v73, "7.3", "7.3", True, False, True),
        _tr(6, "EN", "TextMap", "2001", v73, "7.3", "7.3–7.3.50", True, True, True),
        _tr(7, "CHS", "TextMap", "2001", v7350, "", "7.3.50", False, True, False),
    ]
    text_res = fx.make_text_pipeline_result(
        versions=versions,
        distinct_texts=dtexts,
        text_records=trecords,
        changelog_entries=[
            _cl("REL", "CHS", "TextMap", "1002", "added", None, 3),
            _cl("REL", "EN", "TextMap", "1002", "added", None, 4),
            _cl("REL", "CHS", "TextMap", "2001", "added", None, 5),
            _cl("REL", "EN", "TextMap", "2001", "added", None, 6),
            _cl("BETA", "CHS", "TextMap", "2001", "modified", 5, 7),
        ],
        previous_rel_code=v72,
        latest_rel_code=v73,
        latest_beta_code=v7350,
        previous_beta_base_code=v73,
    )

    meta_chs = {"9001": "安柏", "8001": "测试任务"}
    meta_en = {"9001": "Amber", "8001": "Test Quest"}
    npcs = {1001: dm.RawNpc(id=1001, name_hash=9001)}

    prev_rel_raw = dm.RawDialogueSnapshot(
        version="7.2",
        npcs=npcs,
        ordinary_talks=(
            dm.RawTalk(
                talk_id=68001,
                source_path="BinOutput/Talk/Gadget/68001.json",
                talk_type="GADGET",
                dialog_list=(_node(6800101, 1001),),
            ),
        ),
    )
    rel_raw = dm.RawDialogueSnapshot(
        version="7.3",
        npcs=npcs,
        quests={
            77261: dm.RawQuest(
                id=77261,
                quest_type="WQ",
                title_hash=8001,
            )
        },
        quest_binoutputs={
            77261: dm.RawQuestBinOutput(
                id=77261,
                talks=(dm.RawQuestTalkLink(talk_id=7726101),),
            )
        },
        ordinary_talks=(
            dm.RawTalk(
                talk_id=68001,
                source_path="BinOutput/Talk/Gadget/68001.json",
                talk_type="GADGET",
                dialog_list=(_node(6800101, 1001),),
            ),
            dm.RawTalk(
                talk_id=68002,
                source_path="BinOutput/Talk/Gadget/68002.json",
                talk_type="GADGET",
                dialog_list=(_node(6800201, 1002),),
            ),
            dm.RawTalk(
                talk_id=7726101,
                source_path="BinOutput/Talk/Quest/7726101.json",
                talk_type="QUEST",
                dialog_list=(_node(772610101, 2001),),
            ),
        ),
    )
    beta_only_raw = dm.RawDialogueSnapshot(
        version="7.3.50",
        npcs=npcs,
        ordinary_talks=(
            dm.RawTalk(
                talk_id=68003,
                source_path="BinOutput/Talk/Gadget/68003.json",
                talk_type="GADGET",
                dialog_list=(_node(6800301, 999999),),
            ),
        ),
    )
    merged = dl.merge_rel_and_beta_raw_dialogue(rel_raw, beta_only_raw)

    rel_doc_chs = {"1001": 1, "1002": 3, "2001": 5}
    rel_doc_en = {"1001": 2, "1002": 4, "2001": 6}
    beta_doc_chs = {"1001": 1, "1002": 3, "2001": 7}
    beta_doc_en = {"1001": 2, "1002": 4, "2001": 6}

    prev_rel_base = dl.build_dialogue_baseline(
        prev_rel_raw,
        valid_text_hashes=frozenset({1001}),
    )
    rel_base = dl.build_dialogue_baseline(
        rel_raw,
        valid_text_hashes=frozenset({1001, 1002, 2001}),
    )
    rel_built = asm.build_dialogue_snapshot(
        rel_raw,
        doc_id_by_key_chs=rel_doc_chs,
        doc_id_by_key_en=rel_doc_en,
        raw_textmap_chs=meta_chs,
        raw_textmap_en=meta_en,
        previous_baseline=prev_rel_base,
        baseline_doc_id_by_key_chs={"1001": 1},
        baseline_doc_id_by_key_en={"1001": 2},
    )
    beta_built = asm.build_dialogue_snapshot(
        merged.raw,
        doc_id_by_key_chs=beta_doc_chs,
        doc_id_by_key_en=beta_doc_en,
        raw_textmap_chs=meta_chs,
        raw_textmap_en=meta_en,
        previous_baseline=rel_base,
        baseline_doc_id_by_key_chs=rel_doc_chs,
        baseline_doc_id_by_key_en=rel_doc_en,
        beta_provenance=merged.provenance,
    )

    out_dir = tmp_path / "other_channel_changelog_bundle"
    build_bundle_from_pipeline_result(
        text_res,
        out_dir,
        dialogue={"REL": rel_built, "BETA": beta_built},
        heap_size=15_000_000,
        num_threads=1,
    )

    with BundleSearcher(out_dir, manifest_sha256=None) as searcher:
        dlg = searcher.dialogue

        gadget_rel = dlg.get_collection("talk_type:GADGET", channel="REL", locale="CHS")
        assert gadget_rel.is_new_in_changelog is False
        assert gadget_rel.changelog_new_line_count == 1
        assert gadget_rel.other_channel_has_changelog is False

        gadget_beta = dlg.get_collection("talk_type:GADGET", channel="BETA", locale="CHS")
        assert gadget_beta.is_new_in_changelog is False
        assert gadget_beta.changelog_new_line_count == 0
        assert gadget_beta.changelog_modified_line_count == 0
        assert gadget_beta.changelog_redacted_line_count == 1
        assert gadget_beta.other_channel_has_changelog is True

        quest_rel = dlg.get_collection("quest:77261", channel="REL", locale="CHS")
        assert quest_rel.is_new_in_changelog is True
        assert quest_rel.changelog_new_line_count == 1
        assert quest_rel.other_channel_has_changelog is True

        quest_beta = dlg.get_collection("quest:77261", channel="BETA", locale="CHS")
        assert quest_beta.is_new_in_changelog is False
        assert quest_beta.changelog_modified_line_count == 1
        assert quest_beta.other_channel_has_changelog is False


class _ReadOnlyMap[K, V](Mapping[K, V]):
    def __init__(self, inner: dict[K, V]) -> None:
        self._inner = inner

    @override
    def __getitem__(self, key: K) -> V:
        return self._inner[key]

    @override
    def __iter__(self) -> Iterator[K]:
        return iter(self._inner)

    @override
    def __len__(self) -> int:
        return len(self._inner)


def test_ordering_fast_paths_linear_scc_and_vo_parsing() -> None:
    assert ordering.parse_vo_source_file("VO_AQ/VO_paimon/vo_AQ7001_3_paimon_05") == (
        "AQ7001",
        3,
        "paimon",
        5,
    )
    assert ordering.parse_vo_source_file("VO_LQ/VO_Hero/VO_LQ12_10_Hero_02a_alt.wem") == (
        "LQ12",
        10,
        "hero",
        2,
    )
    assert ordering.parse_vo_source_file("VO_AQ/vo_dialog_1001_paimon_01") is None
    assert ordering.parse_vo_source_file("short") is None
    assert ordering.parse_vo_source_file("vo_AQ_1_paimon_2\n") is None

    single_sig = ordering.build_voice_signature(["VO_AQ/vo_AQ1_2_paimon_04"])
    assert single_sig == ordering.VoiceSignature(
        code="AQ1", dom_scene=2, speaker_min_lines={"paimon": 4}
    )
    same_scene_sig = ordering.build_voice_signature(
        ["VO_AQ/vo_AQ1_2_paimon_04", "VO_AQ/vo_AQ1_2_paimon_01", "VO_AQ/vo_AQ1_2_hero_03"]
    )
    assert same_scene_sig == ordering.VoiceSignature(
        code="AQ1", dom_scene=2, speaker_min_lines={"paimon": 1, "hero": 3}
    )
    multi_sig = ordering.build_voice_signature(
        [
            "VO_AQ/vo_AQ1_2_paimon_05",
            "VO_AQ/vo_AQ1_5_paimon_02",
            "VO_AQ/vo_AQ1_5_hero_01",
            "VO_AQ/vo_AQ2_1_paimon_01",
        ]
    )
    assert multi_sig == ordering.VoiceSignature(
        code="AQ1", dom_scene=5, speaker_min_lines={"paimon": 2, "hero": 1}
    )

    assert ordering.scc_kahn_order([1, 2], {1: {2}}, {1: 10, 2: 1}) == [1, 2]
    assert ordering.scc_kahn_order([1, 2], {2: {1}}, {1: 1, 2: 10}) == [2, 1]
    assert ordering.scc_kahn_order([1, 2], {1: {2}, 2: {1}}, {1: 5, 2: 3}) == [2, 1]
    assert ordering.scc_kahn_order([1, 2], {}, {1: 5, 2: 3}) == [2, 1]
    assert ordering.scc_kahn_order([1, 2, 3], {}, {1: 30, 2: 10, 3: 20}) == [2, 3, 1]

    assert ordering.encode_dialog_id_list(()) == ""
    assert ordering.encode_dialog_id_list((42,)) == "[42]"
    assert ordering.encode_dialog_id_list((42, 43)) == "[42,43]"

    n1 = _node(101, 1, next_dialogs=(102,))
    n2 = _node(102, 2, next_dialogs=(103,))
    n3 = _node(103, 3)
    linear = ordering.order_dialog_nodes((n3, n1, n2), frozenset({101, 102, 103}))
    assert [line.node.id for line in linear] == [101, 102, 103]
    assert [line.next_dialog_ids for line in linear] == [(102,), (103,), ()]

    ia_info = dm.RawInterActionInfo(
        groups=(((103, True), (101, False)), ((102, False),)),
        has_branch=False,
    )
    ia_ordered = ordering.order_dialog_nodes(
        (n1, n2, n3), frozenset({101, 102, 103}), interaction_info=ia_info
    )
    assert [line.node.id for line in ia_ordered] == [101, 103, 102]


def test_preassembled_with_baseline_and_patch_edge_cases() -> None:
    npcs = {1001: dm.RawNpc(id=1001, name_hash=50)}
    chapters = {10: dm.RawChapter(id=10, title_hash=60)}
    activities = {20: dm.RawActivity(activity_id=20, name_hash=70)}
    raw_prev = dm.RawDialogueSnapshot(
        version="7.2",
        npcs=npcs,
        chapters=chapters,
        activities=activities,
        quests={
            100: dm.RawQuest(id=100, chapter_id=10, quest_type="WQ", activity_id=20, title_hash=80)
        },
        quest_binoutputs={
            100: dm.RawQuestBinOutput(id=100, talks=(dm.RawQuestTalkLink(talk_id=1001),))
        },
        ordinary_talks=(
            dm.RawTalk(
                talk_id=1001,
                source_path="BinOutput/Talk/Quest/1001.json",
                dialog_list=(_node(100101, 5001),),
            ),
        ),
        reminders=(dm.RawReminder(id=9001, content_hash=6001, speaker_hash=50),),
    )
    raw_latest = dm.RawDialogueSnapshot(
        version="7.3",
        npcs=npcs,
        chapters={10: chapters[10], 11: dm.RawChapter(id=11, title_hash=61)},
        activities={20: activities[20], 21: dm.RawActivity(activity_id=21, name_hash=71)},
        quests={
            100: raw_prev.quests[100],
            101: dm.RawQuest(id=101, chapter_id=11, quest_type="WQ", activity_id=21, title_hash=81),
        },
        quest_binoutputs={
            100: raw_prev.quest_binoutputs[100],
            101: dm.RawQuestBinOutput(id=101, talks=(dm.RawQuestTalkLink(talk_id=1002),)),
        },
        ordinary_talks=(
            dm.RawTalk(
                talk_id=1001,
                source_path="BinOutput/Talk/Quest/1001.json",
                dialog_list=(_node(100101, 5001),),
            ),
            dm.RawTalk(
                talk_id=1002,
                source_path="BinOutput/Talk/Quest/1002.json",
                dialog_list=(_node(100201, 5002),),
            ),
        ),
        reminders=(
            dm.RawReminder(id=9001, content_hash=6001, speaker_hash=50),
            dm.RawReminder(id=9002, content_hash=6002, speaker_hash=50),
        ),
    )
    meta_chs = {
        "50": "派蒙",
        "60": "第一章",
        "61": "第二章",
        "70": "旧活动",
        "71": "新活动",
        "80": "旧任务",
        "81": "新任务",
    }
    meta_en = {
        "50": "Paimon",
        "60": "Ch1",
        "61": "Ch2",
        "70": "OldAct",
        "71": "NewAct",
        "80": "OldQ",
        "81": "NewQ",
    }
    voice_entries = (
        dm.DialogueVoiceEntry(
            bm.VOICE_NS_DIALOG, 100201, (dm.DialogueVoiceRefRecord("VO_WQ/vo_WQ_1_paimon_01"),)
        ),
        dm.DialogueVoiceEntry(
            bm.VOICE_NS_REMINDER, 9002, (dm.DialogueVoiceRefRecord("VO_WQ/vo_WQ_1_paimon_02"),)
        ),
    )
    prev_doc_chs = {"5001": 1, "6001": 2}
    prev_doc_en = {"5001": 11, "6001": 12}
    latest_doc_chs = {"5001": 1, "5002": 3, "6001": 4, "6002": 5}
    latest_doc_en = {"5001": 11, "5002": 13, "6001": 12, "6002": 15}

    prev_base = dl.build_dialogue_baseline(raw_prev, valid_text_hashes=frozenset({5001, 6001}))
    direct = asm.build_dialogue_snapshot(
        raw_latest,
        doc_id_by_key_chs=latest_doc_chs,
        doc_id_by_key_en=latest_doc_en,
        raw_textmap_chs=meta_chs,
        raw_textmap_en=meta_en,
        previous_baseline=prev_base,
        baseline_doc_id_by_key_chs=prev_doc_chs,
        baseline_doc_id_by_key_en=prev_doc_en,
        voice_entries=voice_entries,
    )
    prebuilt, derived_base = asm.build_preassembled_dialogue_snapshot_with_baseline(
        raw_latest,
        valid_text_hashes=frozenset({5001, 5002, 6001, 6002}),
        raw_textmap_chs=meta_chs,
        raw_textmap_en=meta_en,
        previous_baseline=None,
        voice_entries=voice_entries,
    )
    assert derived_base == dl.build_dialogue_baseline(
        raw_latest, valid_text_hashes=frozenset({5001, 5002, 6001, 6002})
    )
    flagged = asm.patch_preassembled_baseline_flags(prebuilt, prev_base)
    assert [(c.chapter_id, c.is_new) for c in flagged.chapters] == [(10, False), (11, True)]
    assert [(a.activity_id, a.is_new) for a in flagged.activities] == [(20, False), (21, True)]

    patched_dict = asm.patch_preassembled_dialogue_result(
        prebuilt,
        missing_keys=("99999",),
        doc_id_by_key_chs=latest_doc_chs,
        doc_id_by_key_en=latest_doc_en,
        previous_baseline=prev_base,
        baseline_doc_id_by_key_chs=prev_doc_chs,
        baseline_doc_id_by_key_en=prev_doc_en,
    )
    assert patched_dict == direct

    patched_mapping = asm.patch_preassembled_dialogue_result(
        prebuilt,
        missing_keys=("99999",),
        doc_id_by_key_chs=_ReadOnlyMap(latest_doc_chs),
        doc_id_by_key_en=_ReadOnlyMap(latest_doc_en),
        previous_baseline=prev_base,
        baseline_doc_id_by_key_chs=_ReadOnlyMap(prev_doc_chs),
        baseline_doc_id_by_key_en=_ReadOnlyMap(prev_doc_en),
    )
    assert patched_mapping == direct

    assert (
        asm.patch_preassembled_dialogue_result(
            prebuilt,
            missing_keys=("5001",),
            doc_id_by_key_chs=latest_doc_chs,
            doc_id_by_key_en=latest_doc_en,
        )
        is None
    )

    patched_none_base_docs = asm.patch_preassembled_dialogue_result(
        prebuilt,
        missing_keys=(),
        doc_id_by_key_chs=latest_doc_chs,
        doc_id_by_key_en=latest_doc_en,
        previous_baseline=prev_base,
        baseline_doc_id_by_key_chs=None,
        baseline_doc_id_by_key_en=None,
    )
    assert patched_none_base_docs is not None
    assert len(patched_none_base_docs.changelog_lines) == 2

    sig_a = spk.ResolvedLineSignals(primary=("派蒙", "Paimon"), talk_role_type="TALK_ROLE_NPC")
    sig_a_dup = spk.ResolvedLineSignals(primary=("派蒙", "Paimon"), talk_role_type="TALK_ROLE_NPC")
    sig_b = spk.ResolvedLineSignals(
        primary=("派蒙", ""), override=("向导", "Guide"), talk_role_type="TALK_ROLE_NPC"
    )
    spks_u, unified_u = spk.unify_speakers([sig_a, sig_b, sig_a], unique_signals=[sig_a, sig_b])
    spks_plain, unified_plain = spk.unify_speakers([sig_a, sig_b, sig_a])
    assert spks_u == spks_plain
    assert unified_u == unified_plain
    spks_dup, unified_dup = spk.unify_speakers(
        [sig_a, sig_b, sig_a_dup], unique_signals=[sig_a, sig_b]
    )
    assert spks_dup == spks_plain
    assert unified_dup == unified_plain
