from __future__ import annotations

import dataclasses
import json
import logging
import sqlite3
from collections.abc import Mapping, Sequence
from contextlib import closing
from functools import partial
from pathlib import Path

import msgspec
import pytest

from homodgcat import query as q
from homodgcat.bundle import models as bm
from homodgcat.bundle.manifest import read_sqlite_stats
from homodgcat.core.types import TALK_ROLE_PLAYER, Locale
from homodgcat.core.version import encode_version
from homodgcat.dialogue import dedup_link as dl
from homodgcat.dialogue import models as dm
from homodgcat.dialogue import pipeline as dp
from homodgcat.dialogue import speakers as spk_mod
from homodgcat.dialogue.assembler import (
    build_dialogue_snapshot,
    build_preassembled_dialogue_snapshot,
    compute_dialogue_changelog,
    patch_preassembled_dialogue_result,
)
from homodgcat.dialogue.extractors import DialogueBlobCache, extract_raw_dialogue_snapshot
from homodgcat.dialogue.ordering import encode_dialog_id_list
from homodgcat.pipeline.builder import build_bundle, build_bundle_from_pipeline_result
from homodgcat.schemas.loader import resolve_field_mapping
from homodgcat.schemas.models import (
    BINOUTPUT_QUEST_GROUP,
    BINOUTPUT_TALK_GROUP,
    FieldMapping,
    SourceFieldMapping,
)
from homodgcat.sources.base import DIALOGUE_TREE_PATHS
from homodgcat.sources.dir_reader import DirectorySnapshotReader
from homodgcat.sources.timeline import SnapshotTimeline, load_timeline

from . import _fixtures as fx

type _Bundle = tuple[Path, bm.Manifest]

_DLG_TABLES_PART1 = (
    "speakers",
    "chapters",
    "activities",
    "activity_links",
    "dialogue_collections",
    "quests",
)
_DLG_TABLES_PART2 = (
    "subquests",
    "quest_subtitles",
    "conversations",
    "dialogue_lines",
    "collection_speaker_counts",
)
_DLG_TABLES = (
    *_DLG_TABLES_PART1,
    *_DLG_TABLES_PART2,
    "dialogue_changelog_collections",
    "dialogue_changelog_speakers",
)
_DLG_SKIP = {"version", "previous_version"}
_DLG_EMPTY: dict[str, object] = {
    f.name: [] for f in msgspec.structs.fields(dm.DialogueBuildResult) if f.name not in _DLG_SKIP
}


def _row_dict(keys: tuple[str, ...], *vals: object, **extra: object) -> dict[str, object]:
    return dict(zip(keys, vals, strict=True)) | extra


def _dump(db_path: Path) -> dict[str, list[tuple[object, ...]]]:
    with closing(sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)) as conn:
        return {table: conn.execute(f"SELECT * FROM {table}").fetchall() for table in _DLG_TABLES}


def _search_en(searcher: q.BundleSearcher, **kwargs: object) -> q.SearchResponse:
    return searcher.text.search(
        msgspec.convert({"locale": "EN", "limit": 50, **kwargs}, q.SearchRequest)
    )


def _dialog_node(
    node_id: int,
    content_hash: int | None = None,
    next_dialogs: tuple[int, ...] = (),
    **extra: object,
) -> dict[str, object]:
    return {"id": node_id, "content_hash": content_hash, "next_dialogs": next_dialogs, **extra}


def _raw_talk(
    talk_id: int, sub_path: str, dialog_list: Sequence[object], **extra: object
) -> dict[str, object]:
    return {
        "talk_id": talk_id,
        "source_path": f"BinOutput/Talk/{sub_path}",
        "dialog_list": dialog_list,
        **extra,
    }


def _quest_finish_cond(quest_id: int, sub_id: int, *talk_ids: int) -> dict[str, object]:
    finish_conds = [{"type": "QUEST_CONTENT_COMPLETE_TALK", "param": [tid]} for tid in talk_ids]
    return {
        "id": quest_id,
        "subquests": [{"sub_id": sub_id, "order": 1, "finish_conds": finish_conds}],
    }


def _quest_talks(quest_id: int, talk_id: int, init_dialog: int) -> dict[str, object]:
    return {"id": quest_id, "talks": [{"talk_id": talk_id, "init_dialog": init_dialog}]}


def _talk_link(talk_id: int, target_id: int | None = None, **extra: object) -> dict[str, object]:
    return {"talk_id": talk_id, "target_id": target_id, **extra}


def _raw_quest(quest_id: int, quest_type: str | None = None, **extra: object) -> dict[str, object]:
    return {"id": quest_id, "quest_type": quest_type, **extra}


def _raw_snapshot(version: str = "7.2", **fields: object) -> dm.RawDialogueSnapshot:
    return msgspec.convert({"version": version, **fields}, dm.RawDialogueSnapshot)


def _build_mini_dlg(out_dir: Path, text: str = "占位文本", **fields: object) -> None:
    v72 = encode_version("7.2")
    base_flags = {
        "locale": "CHS",
        "text_source": "TextMap",
        "in_latest_rel": True,
        "in_latest_beta": False,
        "has_rel": True,
    }
    ver_keys = (
        "code",
        "label",
        "channel",
        "seq_idx",
        "has_textmap",
        "has_readable",
        "has_subtitle",
    )
    versions = [
        msgspec.convert(
            _row_dict(ver_keys, v72, "7.2", "REL", 0, True, False, False), bm.VersionRow
        )
    ]
    distinct_texts = [
        msgspec.convert(
            base_flags | {"doc_id": 1, "text": text, "value_first_seen_code": v72},
            bm.DistinctTextRow,
        )
    ]
    text_records = [
        msgspec.convert(
            base_flags
            | {
                "doc_id": 1,
                "text_key": "1",
                "pair_first_seen_code": v72,
                "spans_rel": "7.2",
                "spans_all": "7.2",
            },
            bm.TextRecordRow,
        )
    ]
    text_result = fx.make_text_pipeline_result(
        versions=versions,
        distinct_texts=distinct_texts,
        text_records=text_records,
        latest_rel_code=v72,
    )
    dialogue = msgspec.convert(_DLG_EMPTY | {"version": "7.2"} | fields, dm.DialogueBuildResult)
    build_bundle_from_pipeline_result(
        text_result, out_dir, dialogue=dialogue, heap_size=15_000_000, num_threads=1
    )


def _assemble_snapshot(
    raw: dm.RawDialogueSnapshot,
    keys: Sequence[int],
    textmap: Mapping[str, str] | None = None,
    previous_baseline: dm.DialogueBaselineSnapshot | None = None,
    with_substitutions: bool = False,
) -> dm.DialogueBuildResult:
    doc_ids = {str(key): key for key in keys}
    resolved_tm = dict(textmap) if textmap is not None else {str(key): f"t{key}" for key in keys}
    substitutions = fx.default_substitutions() if with_substitutions else None
    return build_dialogue_snapshot(
        raw,
        doc_id_by_key_chs=doc_ids,
        doc_id_by_key_en=doc_ids,
        raw_textmap_chs=resolved_tm,
        raw_textmap_en=resolved_tm,
        substitutions=substitutions,
        previous_baseline=previous_baseline,
    )


def test_dialogue_all_six_collection_kinds_chapters_and_pool_windows(
    compiled_bundle_rel_beta: _Bundle,
) -> None:
    aq_start_id, aq_end_id = f"quest:{fx.MQ_AQ_START}", f"quest:{fx.MQ_AQ_END}"
    wq_id, coop_id = f"quest:{fx.MQ_WQ_SOLO}", f"quest:{fx.MQ_COOP}"
    act_id, anec_id = f"activity_talk:{fx.ACTIVITY_ID}", f"anecdote:{fx.ANECDOTE_NEW_ID}"
    with q.BundleSearcher(compiled_bundle_rel_beta[0], manifest_sha256=None) as searcher:
        dialogue = searcher.dialogue
        get_coll = dialogue.get_collection
        get_content = dialogue.get_collection_content
        get_page = dialogue.get_pool_page
        get_win = dialogue.get_pool_window
        colls = dialogue.list_collections(locale="CHS")
        bounded_kinds = [
            "quest",
            "quest",
            "quest",
            "quest",
            "anecdote",
            "anecdote",
            "activity_talk",
        ]
        assert [c.kind for c in colls] == [*bounded_kinds, "talk_type", "global_dialog", "reminder"]
        assert [c.quest_family for c in colls if c.kind == "quest"] == ["AQ", "AQ", "LQ", "WQ"]
        aq = dialogue.list_collections(locale="CHS", quest_family="AQ")
        assert [c.collection_id for c in aq] == [aq_start_id, aq_end_id]
        chapters = dialogue.list_chapters(locale="CHS")
        assert [ch.chapter_id for ch in chapters] == [fx.CHAPTER_ID]
        assert chapters[0].group_id == fx.CHAPTER_ID
        chap = dialogue.get_chapter(fx.CHAPTER_ID, locale="CHS")
        assert [quest.quest_id for quest in chap.quests] == [fx.MQ_AQ_START, fx.MQ_AQ_END]
        assert [act.activity_id for act in chap.activities] == [fx.ACTIVITY_ID]
        assert any(spk.name == "安柏" for spk in chap.speakers)
        aq_meta = get_coll(aq_start_id, locale="CHS")
        assert aq_meta.is_bounded and aq_meta.chapter is not None
        assert aq_meta.chapter.chapter_id == fx.CHAPTER_ID and aq_meta.chapter.seq_idx == 0
        assert (aq_meta.chapter.prev_quest_id, aq_meta.chapter.next_quest_id) == (
            None,
            fx.MQ_AQ_END,
        )
        assert aq_meta.subtitle_count == 1
        assert [act.activity_id for act in aq_meta.activities] == [fx.ACTIVITY_ID]
        aq_content = get_content(aq_start_id, locale="CHS")
        assert isinstance(aq_content, q.QuestCollectionContent)
        assert aq_content.subquests[0].subquest_id == fx.MQ_AQ_START * 100 + 1
        assert [s.text_key for s in aq_content.subquests[0].subtitles] == ["Intro"]
        aq_end_meta = get_coll(aq_end_id, locale="CHS")
        assert aq_end_meta.chapter is not None
        assert (aq_end_meta.chapter.prev_quest_id, aq_end_meta.chapter.next_quest_id) == (
            fx.MQ_AQ_START,
            None,
        )
        assert aq_end_meta.collection.quest_tag == "MAINQUEST_TAG_GUIDE"
        for call in (
            lambda: get_content("global_dialog", locale="CHS"),
            lambda: get_page(aq_start_id, locale="CHS"),
            lambda: get_page("global_dialog", limit=-1),
            lambda: get_page("global_dialog", offset=-1),
        ):
            fx.assert_raises(ValueError, call)
        for cid in (aq_start_id, wq_id, act_id, anec_id):
            fx.assert_raises(ValueError, get_win, cid, 50001)
        for call in (
            lambda: get_coll("quest:999999", locale="CHS"),
            lambda: get_content("quest:999999", locale="CHS"),
            lambda: dialogue.get_chapter(999999, locale="CHS"),
            lambda: get_win("missing_pool:999", 50001),
            lambda: get_win("global_dialog", 999_999),
        ):
            fx.assert_raises(KeyError, call)
        wq_meta, coop_meta = get_coll(wq_id, locale="EN"), get_coll(coop_id, locale="EN")
        assert (
            wq_meta.is_bounded
            and coop_meta.is_bounded
            and coop_meta.collection.quest_family == "LQ"
        )
        wq_c, coop_c = get_content(wq_id, locale="EN"), get_content(coop_id, locale="EN")
        assert isinstance(wq_c, q.QuestCollectionContent)
        assert isinstance(coop_c, q.QuestCollectionContent)
        assert {c.talk_id for c in wq_c.unattached_conversations} == {40004, 40005}
        assert [c.talk_id for c in coop_c.unattached_conversations] == [45001]
        anec_c, act_c = get_content(anec_id, locale="CHS"), get_content(act_id, locale="EN")
        assert isinstance(anec_c, q.FlatCollectionContent) and len(anec_c.conversations) == 1
        assert isinstance(act_c, q.FlatCollectionContent) and len(act_c.conversations) == 1
        free_meta = get_coll("talk_type:NARRATOR", locale="CHS")
        assert not free_meta.is_bounded
        free = get_page("talk_type:NARRATOR", locale="CHS")
        assert (free.limit, free.offset) == (50, 0)
        assert [c.talk_id for c in free.conversations] == [40009]
        free_res = _search_en(searcher, locale="CHS", collection_id="talk_type:NARRATOR")
        unlk = next(
            k for h in free_res.hits for k in h.keys if k.text_key == str(fx.TM_DL_UNLINKED)
        )
        assert unlk.dialogue_refs[0].jump_kind == "conversation"
        pool_global = ("global_dialog", str(fx.TM_DL_GLOBAL_1), str(fx.TM_DL_GLOBAL_SOLO), 60003)
        pool_rem = ("reminder", str(fx.TM_DL_REM_1), str(fx.TM_DL_REM_SOLO), 9103)
        for pool_id, multi_key, solo_key, solo_node in (pool_global, pool_rem):
            page1, page2 = (
                get_page(pool_id, limit=1, offset=0),
                get_page(pool_id, limit=1, offset=1),
            )
            assert (page1.total_conversations, page1.limit, page1.offset) == (2, 1, 0)
            assert (page2.limit, page2.offset) == (1, 1)
            assert (
                page1.conversations[0].conversation_key != page2.conversations[0].conversation_key
            )
            w_def = get_win(pool_id, solo_node)
            w_one = get_win(pool_id, solo_node, radius=1)
            w_zero = get_win(pool_id, solo_node, radius=0)
            assert (w_def.radius, w_def.target_dialog_node_id, w_one.total_conversations) == (
                25,
                solo_node,
                2,
            )
            assert w_one.target_dialog_node_id == solo_node
            assert w_zero.target_conversation_key == w_one.target_conversation_key
            assert len(w_zero.conversations) == 1
            fx.assert_raises(ValueError, get_win, pool_id, solo_node, radius=-1)
            hits = _search_en(searcher, locale="CHS", collection_id=pool_id).hits
            by_key = {k.text_key: k for h in hits for k in h.keys}
            assert by_key[multi_key].dialogue_refs[0].jump_kind == "window"
            assert by_key[solo_key].dialogue_refs[0].jump_kind == "window"


def test_dialogue_conversations_activities_tags_and_refs(
    compiled_bundle_rel_beta: _Bundle,
) -> None:
    aq_start_id, act_id = f"quest:{fx.MQ_AQ_START}", f"activity_talk:{fx.ACTIVITY_ID}"
    with q.BundleSearcher(compiled_bundle_rel_beta[0], manifest_sha256=None) as searcher:
        dialogue = searcher.dialogue
        content = dialogue.get_collection_content(aq_start_id, locale="EN")
        assert isinstance(content, q.QuestCollectionContent)
        convs = content.subquests[0].conversations
        talk_40001 = next(c for c in convs if c.talk_id == 40001)
        conv_resp = dialogue.get_conversation(talk_40001.conversation_key, locale="EN")
        assert (conv_resp.collection_kind, conv_resp.collection_title) == (
            "quest",
            "Windborne Arrival",
        )
        assert conv_resp.chapter_id == fx.CHAPTER_ID
        assert (conv_resp.subquest_desc, conv_resp.activity_id) == ("Talk to Amber", fx.ACTIVITY_ID)
        assert (conv_resp.activity_title, len(conv_resp.conversation.lines)) == (
            "Windblume Festival",
            5,
        )
        assert [a.activity_id for a in dialogue.list_activities(locale="EN")] == [fx.ACTIVITY_ID]
        act = dialogue.get_activity(fx.ACTIVITY_ID, locale="EN")
        assert act.title == "Windblume Festival"
        assert [qitem.collection_id for qitem in act.quests] == [aq_start_id]
        assert act.direct_talks is not None and act.direct_talks.collection_id == act_id
        tag_counts = {t.tag: t.quest_count for t in dialogue.list_quest_tags()}
        assert tag_counts["MAINQUEST_TAG_GUIDE"] == 2
        guide = dialogue.get_quest_tag("MAINQUEST_TAG_GUIDE", locale="EN")
        assert {quest.quest_id for quest in guide.quests} == {fx.MQ_AQ_END, fx.MQ_WQ_SOLO}
        for call in (
            lambda: dialogue.get_conversation("quest:999999/talk:1"),
            lambda: dialogue.get_activity(999_999),
            lambda: dialogue.get_quest_tag("MAINQUEST_TAG_MISSING"),
        ):
            fx.assert_raises(KeyError, call)
        by_key = {
            k.text_key: k
            for h in _search_en(searcher, chapter_id=fx.CHAPTER_ID).hits
            for k in h.keys
        }
        ref_start = by_key[str(fx.TM_DL_AQ_1)].dialogue_refs[0]
        assert (ref_start.jump_kind, ref_start.collection_id, ref_start.chapter_id) == (
            "collection",
            aq_start_id,
            fx.CHAPTER_ID,
        )
        ref_end = by_key[str(fx.TM_DL_AQ_NEW_CONV)].dialogue_refs[0]
        assert (ref_end.collection_id, ref_end.source_id, ref_end.chapter_id) == (
            f"quest:{fx.MQ_AQ_END}",
            fx.MQ_AQ_END,
            fx.CHAPTER_ID,
        )
        ref_sub = by_key["Intro"].dialogue_refs[0]
        assert (ref_sub.source_kind, ref_sub.collection_id, ref_sub.chapter_id) == (
            "subtitle",
            aq_start_id,
            fx.CHAPTER_ID,
        )


def test_conversation_dag_branch_depth_and_back_edges(tmp_path: Path) -> None:
    r7, e7 = list(range(1, 8)), [[]] * 7
    cases: list[tuple[list[int], list[list[int]], list[int], list[list[int]]]] = [
        ([], [], [], []),
        ([1, 2], [[2, 1], [1]], [0, 0], [[1], [1]]),
        ([1, 2, 4, 3, 5], [[2, 3], [4], [5], [5, 1], []], [0, 1, 1, 1, 0], [[], [], [], [1], []]),
        (r7, [[2, 6], [3, 4], [5], [5], [7], [7], []], [0, 1, 2, 2, 1, 1, 0], e7),
        ([1, 2, 3], [[2, 3], [3], []], [0, 1, 0], [[], [], []]),
        ([1, 2, 3], [[3], [3], []], [0, 0, 0], [[], [], []]),
    ]
    gd = "global_dialog"
    conv_keys = (
        "conversation_id",
        "conv_key",
        "collection_id",
        "source_kind",
        "seq_idx",
        "line_count",
    )
    line_keys = ("line_id", "conversation_id", "collection_id", "seq_idx", "dialog_node_id")
    convs = [
        _row_dict(conv_keys, i, f"{gd}/{i}", gd, gd, i - 1, len(nodes))
        for i, (nodes, _, _, _) in enumerate(cases, 1)
    ]
    src = [
        (ci, si, nid, encode_dialog_id_list(nx))
        for ci, (ns, nxs, _, _) in enumerate(cases, 1)
        for si, (nid, nx) in enumerate(zip(ns, nxs, strict=True))
    ]
    extra = {"text_key": "1", "doc_id_chs": 1}
    lines = [
        _row_dict(line_keys, i, ci, gd, si, nid, **extra, next_dialog_ids_json=nj)
        for i, (ci, si, nid, nj) in enumerate(src, 1)
    ]
    col_keys = (
        "collection_id",
        "kind",
        "title_chs",
        "title_en",
        "line_count",
        "conversation_count",
    )
    col = _row_dict(col_keys, gd, gd, "全局对话", "Global Dialog", len(lines), len(convs))
    dag_dir = tmp_path / "dag_annotations_bundle"
    _build_mini_dlg(dag_dir, "对白", collections=[col], conversations=convs, dialogue_lines=lines)
    with q.BundleSearcher(dag_dir, manifest_sha256=None) as searcher:
        for ci, (_, _, exp_depth, exp_back) in enumerate(cases, 1):
            fetched = searcher.dialogue.get_conversation(
                f"{gd}/{ci}", locale="CHS"
            ).conversation.lines
            assert [ln.branch_depth for ln in fetched] == exp_depth
            assert [ln.back_edge_ids for ln in fetched] == exp_back


def test_dialogue_three_signal_speakers_and_unification(
    compiled_bundle_rel_beta: _Bundle,
) -> None:
    with q.BundleSearcher(compiled_bundle_rel_beta[0], manifest_sha256=None) as searcher:
        dialogue, ac_speakers = searcher.dialogue, searcher.dialogue.autocomplete_speakers
        chap = dialogue.get_chapter(fx.CHAPTER_ID, locale="EN")
        aq_content = dialogue.get_collection_content(f"quest:{fx.MQ_AQ_START}", locale="EN")
        assert isinstance(aq_content, q.QuestCollectionContent)
        convs = aq_content.subquests[0].conversations
        by_node = {
            ln.dialog_node_id: ln for ln in next(c for c in convs if c.talk_id == 40001).lines
        }
        first_line = by_node[50001]
        assert (first_line.speaker_name, first_line.override_speaker_name) == (
            "Amber",
            "Mysterious Outrider",
        )
        assert first_line.title_speaker_name == "Outrider"
        assert by_node[50003].speaker_name == "Traveler" and by_node[50003].is_choice
        assert by_node[50004].speaker_name == "Traveler" and by_node[50004].is_choice
        assert by_node[50005].speaker_name == "Twin"
        sign = ac_speakers("Wooden Signpost", locale="EN")[0]
        assert sign.talk_role_ids == [fx.GADGET_SIGN] and "TALK_ROLE_GADGET" in sign.talk_role_types
        assert [x.name for x in ac_speakers(str(fx.GADGET_SIGN), locale="EN")] == [
            "Wooden Signpost"
        ]
        assert [x.name for x in ac_speakers(str(fx.NPC_AMBER), locale="CHS")] == ["安柏"]
        bard = ac_speakers("Bard", locale="EN")[0]
        assert "REMINDER" in bard.talk_role_types and bard.line_count == 3
        amber = next(x for x in chap.speakers if x.name == "Amber")
        assert [v.name for v in amber.override_variants] == ["Mysterious Outrider"]
        assert [v.name for v in amber.title_variants] == ["Outrider"]
        outriders = {x.name: x for x in ac_speakers("Outrider", locale="EN", limit=10)}
        outrider, mystery = outriders["Outrider"], outriders["Mysterious Outrider"]
        assert (outrider.line_count, outrider.title_line_count) == (0, 3)
        assert (mystery.line_count, mystery.override_line_count) == (0, 1)
    rls, npc = spk_mod.ResolvedLineSignals, "TALK_ROLE_NPC"
    sigs = [rls(primary=("派蒙", "Paimon"), talk_role_type=npc, resolved_talk_role_id=1)]
    sigs += [rls(primary=("派蒙", ""), override=("派蒙", "Paimon")), rls(primary=("", "Paimon"))]
    sigs += [rls(primary=("卫兵", "Guard A"), talk_role_type=npc, resolved_talk_role_id=2)]
    sigs += [rls(primary=("卫兵", "Guard B"), talk_role_type=npc, resolved_talk_role_id=3)]
    sigs.append(rls(primary=("卫兵", "")))
    spks, uni = spk_mod.unify_speakers(sigs)
    by_pair = {(x.name_chs, x.name_en): x for x in spks}
    assert ("派蒙", "Paimon") in by_pair and not ({("派蒙", ""), ("", "Paimon")} & by_pair.keys())
    assert by_pair[("派蒙", "Paimon")].line_count == 3 and uni[1].override_speaker_id is None
    assert uni[0].speaker_id == uni[1].speaker_id == uni[2].speaker_id
    guard_id = by_pair[("卫兵", "")].speaker_id
    assert uni[5].speaker_id == guard_id
    assert guard_id not in (
        by_pair[("卫兵", "Guard A")].speaker_id,
        by_pair[("卫兵", "Guard B")].speaker_id,
    )


def test_dialogue_speaker_literal_role_and_unicode_digit_quirks() -> None:
    empty = spk_mod.SpeakerNormalizer(raw_textmap_chs={}, raw_textmap_en={})
    assert (empty.player_pair, empty.mate_pair) == (("", ""), ("", ""))
    assert empty.resolve_hash(None) == ("", "")
    tm_chs = {"10": "派蒙", "20": "留言", "30": "无名称号"}
    tm_en = {"10": "Paimon", "20": "Message", "30": "Nameless Title"}
    norm = spk_mod.SpeakerNormalizer(
        raw_textmap_chs=tm_chs, raw_textmap_en=tm_en, substitutions=fx.default_substitutions()
    )
    assert norm.resolve_hash(10) == ("派蒙", "Paimon")
    npcs = {1005: dm.RawNpc(id=1005, name_hash=10)}
    gadgets = {7001: dm.RawGadget(id=7001), 7002: dm.RawGadget(id=7002, name_hash=10)}
    npc, gdg, mate = spk_mod.TALK_ROLE_NPC, spk_mod.TALK_ROLE_GADGET, spk_mod.TALK_ROLE_MATE_AVATAR
    resolve_fn = partial(spk_mod.resolve_line_signals, normalizer=norm, npcs=npcs, gadgets=gadgets)

    def _sig(
        role_type: str | None,
        role_id: str,
        role_name_hash: int | None = None,
        title_hash: int | None = None,
    ) -> spk_mod.ResolvedLineSignals:
        return resolve_fn(
            talk_role_type=role_type,
            talk_role_id=role_id,
            role_name_hash=role_name_hash,
            title_hash=title_hash,
        )

    sigs = [
        _sig(npc, "1005 "),
        _sig(None, "派蒙"),
        _sig(gdg, "7001", 20),
        _sig(npc, "9999", None, 30),
        _sig(npc, "²"),
        _sig(gdg, "①"),
        _sig(gdg, "7002"),
        _sig(TALK_ROLE_PLAYER, "1005"),
        _sig(mate, "1006"),
        _sig("TALK_ROLE_BLACK_SCREEN", "1007", 20),
        _sig(npc, "0", 20),
    ]
    spks, uni = spk_mod.unify_speakers(sigs)
    by_name = {(x.name_chs, x.name_en): x for x in spks}
    paimon = by_name[("派蒙", "Paimon")]
    assert uni[0].speaker_id == uni[1].speaker_id == uni[6].speaker_id == paimon.speaker_id
    assert (paimon.talk_role_ids, paimon.talk_role_types) == ((1005, 7002), (gdg, npc))
    assert by_name[("留言", "Message")].talk_role_ids == (7001,)
    assert by_name[("无名称号", "Nameless Title")].talk_role_ids == (9999,)
    assert by_name[("旅行者", "Traveler")].talk_role_ids == ()
    assert by_name[("反主", "Twin")].talk_role_ids == ()
    assert uni[3].speaker_id == by_name[("无名称号", "Nameless Title")].speaker_id
    assert (uni[3].title_speaker_id, uni[4].speaker_id, uni[5].speaker_id) == (None, None, None)


def test_dialogue_dedup_and_linking_precedence() -> None:
    n_sh, n_co, n_sc, n_mu, n_fc = (_dialog_node(101 + i * 100, 1001 + i) for i in range(5))
    ord_talks = [
        _raw_talk(1000, "Quest/1000.json", [n_sh], talk_type="QUEST"),
        _raw_talk(3000, "FreeGroup/3000.json", [n_sc], talk_type="FREE"),
        _raw_talk(4000, "Storyboard/4000.json", [n_mu], talk_type="FREE"),
        _raw_talk(5000, "Npc/5000.json", [n_fc], talk_type="FREE"),
    ]
    coop_specs = ((9001, 0, n_sh), (9003, 2, n_co), (9002, 1, n_co))
    coop_talks = [
        _raw_talk(tid, f"Coop/2001_{idx}.json", [node], talk_type="COOP", coop_sub_id=2001)
        for tid, idx, node in coop_specs
    ]
    te_links = [_talk_link(3000, 101001, load_type="TALK_SCENERY")]
    te_links += [_talk_link(tid, 10, load_type="TALK_NORMAL_QUEST") for tid in (4000, 5000, 1000)]
    quests = {10: _raw_quest(10, "WQ"), 20: _raw_quest(20, "LQ"), 30: _raw_quest(30, "WQ")}
    activities = {50: {"activity_id": 50}}
    anecdotes = {70: {"id": 70, "storyboard_ids": [700]}}
    quest_bins = {30: _quest_finish_cond(30, 3001, 4000, 5000)}
    sb_links, ag_links = [_talk_link(4000, 700)], [_talk_link(4000, 50)]
    raw = _raw_snapshot(
        quests=quests,
        activities=activities,
        anecdotes=anecdotes,
        ordinary_talks=ord_talks,
        coop_talks=coop_talks,
        quest_binoutputs=quest_bins,
        storyboard_group_links=sb_links,
        activity_group_links=ag_links,
        talk_excel_links=te_links,
    )
    all_convs, _ = dl.deduplicate_and_link_conversations(raw, has_text_key=lambda _k: True)
    assert all(isinstance(conv, dl.CanonicalConversation) for conv in all_convs)
    by_tid = {c.talk_id: c for c in all_convs}
    assert 9001 not in by_tid and 9003 not in by_tid
    assert (
        by_tid[3000].links == [] and by_tid[3000].unassociated_collection_id == "talk_type:NARRATOR"
    )
    talk_ids = (9002, 4000, 5000, 1000)
    got_links = {
        tid: [(lk.target_kind, lk.target_id, lk.link_source) for lk in by_tid[tid].links]
        for tid in talk_ids
    }
    expected_links = {
        9002: [("quest", 20, "coop")],
        5000: [("quest", 30, "finish_cond")],
        1000: [("quest", 10, "talk_excel")],
        4000: [("anecdote", 70, "storyboard_group")],
    }
    assert got_links == expected_links
    textmap = {str(h): f"line-{h}" for h in range(1001, 1006)}
    built = _assemble_snapshot(raw, range(1001, 1006), textmap, with_substitutions=True)
    got_4k = {(c.collection_id, c.link_source) for c in built.conversations if c.talk_id == 4000}
    assert got_4k == {("anecdote:70", "storyboard_group")}
    assert [c.collection_id for c in built.conversations if c.talk_id == 5000] == ["quest:30"]
    assert [c.collection_id for c in built.conversations if c.talk_id == 1000] == ["quest:10"]


def test_dialogue_reused_talk_id_dir_disambiguation_and_chapter_ownership() -> None:
    talks = [
        _raw_talk(10001, "Quest/10001.json", [_dialog_node(11, 101)]),
        _raw_talk(500, "Quest/500.json", [_dialog_node(12, 102)]),
        _raw_talk(7777, "FreeGroup/7777.json", [_dialog_node(13, 103)], talk_type="NARRATOR"),
        _raw_talk(7777, "Quest/7777.json", [_dialog_node(14, 104)]),
        _raw_talk(8801, "Npc/8801.json", [_dialog_node(15, 105)], talk_type="FREE"),
        _raw_talk(8801, "Gadget/8801.json", [_dialog_node(16, 106)], talk_type="GADGET"),
    ]
    quests = {
        100: _raw_quest(100, chapter_id=1),
        200: _raw_quest(200, "AQ", chapter_id=1),
        300: _raw_quest(300, "EQ"),
    }
    quest_bins = {
        100: _quest_talks(100, 10001, 11),
        200: _quest_talks(200, 500, 12),
        300: _quest_finish_cond(300, 30001, 7777),
    }
    chapters = {1: {"id": 1, "style": "CHAPTER_STYLE_TYPE_AQ"}}
    te_links, gg_links = [_talk_link(500, 100, init_dialog=12)], [_talk_link(8801, 300)]
    raw = _raw_snapshot(
        chapters=chapters,
        quests=quests,
        ordinary_talks=talks,
        quest_binoutputs=quest_bins,
        talk_excel_links=te_links,
        gadget_group_links=gg_links,
    )
    built = _assemble_snapshot(raw, range(101, 107))
    convs = built.conversations
    ch1_quests = [
        (qrow.quest_id, qrow.chapter_seq_idx) for qrow in built.quests if qrow.chapter_id == 1
    ]
    assert ch1_quests == [(100, 0), (200, 1)]
    ch1_convs = [
        (c.collection_id, c.talk_id, c.seq_idx)
        for c in convs
        if c.collection_id in ("quest:100", "quest:200")
    ]
    assert ch1_convs == [("quest:100", 10001, 0), ("quest:200", 500, 0)]
    by_init = {c.init_dialog_id: c.collection_id for c in convs}
    expected_init = {
        14: "quest:300",
        13: "talk_type:NARRATOR",
        16: "quest:300",
        15: "talk_type:OTHER",
    }
    assert {k: by_init[k] for k in expected_init} == expected_init


def test_dialogue_chapter_families_orphan_coop_and_subquest_dedup(
    caplog: pytest.LogCaptureFixture,
) -> None:
    prev_talks = [_raw_talk(9002, "Quest/9002.json", [_dialog_node(70, 108)])]
    prev_quests = {500: _raw_quest(500, "WQ")}
    prev_bins = {500: _quest_talks(500, 9002, 70)}
    prev_reminders = [{"id": 7001, "content_hash": 110}]
    raw_prev = _raw_snapshot(
        "7.1",
        quests=prev_quests,
        ordinary_talks=prev_talks,
        quest_binoutputs=prev_bins,
        global_dialog_nodes=[_dialog_node(8001, 109)],
        reminders=prev_reminders,
    )
    baseline = dl.build_dialogue_baseline(raw_prev, has_text_key=lambda _k: True)
    q1011 = [{"talk_id": 1011, "init_dialog": 17}]
    chapters = {
        10: {"id": 10, "title_hash": 9500},
        20: {"id": 20, "style": "CHAPTER_STYLE_TYPE_COOP_QUEST"},
    }
    quests = {
        101: _raw_quest(101, "WQ", chapter_id=10, title_hash=9500),
        102: _raw_quest(102, "WQ", chapter_id=10, title_hash=9500),
        103: _raw_quest(103, "AQ", chapter_id=10, title_hash=9501),
        201: _raw_quest(201, "LQ", chapter_id=20),
        600: _raw_quest(600, "IQ"),
    }
    talks = [
        _raw_talk(1011, "Quest/1011.json", [_dialog_node(17, 107)]),
        _raw_talk(2011, "Quest/2011.json", [_dialog_node(18, 112)]),
        _raw_talk(9002, "Quest/9002.json", [_dialog_node(70, 108, (71,)), _dialog_node(71, 111)]),
    ]
    sq_a = {"sub_id": 50001, "order": 1, "desc_hash": 9500}
    sq_b = {"sub_id": 50001, "order": 99, "desc_hash": 9501}
    sq_c = {"sub_id": 50001, "order": 1, "desc_hash": 9501}
    quest_bins: dict[int, object] = {
        101: {"id": 101, "subquests": [sq_a, sq_b], "talks": q1011},
        102: {"id": 102, "subquests": [sq_c], "talks": q1011},
        103: _quest_talks(103, 1011, 17),
        201: _quest_talks(201, 2011, 18),
        600: _quest_talks(600, 9002, 70),
    }
    coop_talks = [
        _raw_talk(
            42,
            "Coop/9999901_42.json",
            [_dialog_node(99, 113)],
            talk_type="COOP",
            coop_sub_id=9999901,
        )
    ]
    activities = {5001: {"activity_id": 5001, "name_hash": 9201}}
    activity_quests = [{"activity_id": 5001, "quest_ids": [600]}]
    raw_cur = _raw_snapshot(
        chapters=chapters,
        activities=activities,
        activity_quests=activity_quests,
        quests=quests,
        ordinary_talks=talks,
        coop_talks=coop_talks,
        quest_binoutputs=quest_bins,
    )
    keys = (107, 108, 111, 112, 113)
    textmap = {str(k): f"t{k}" for k in (*keys, 9201, 9500, 9501)}
    with caplog.at_level(logging.WARNING):
        built = _assemble_snapshot(raw_cur, keys, textmap, previous_baseline=baseline)
    chaps = {ch.chapter_id: ch.quest_family for ch in built.chapters}
    colls = {c.collection_id: c.quest_family for c in built.collections}
    assert (chaps[10], chaps[20], colls["quest:600"]) == ("WQ", "LQ", "IQ")
    assert {c.init_dialog_id: c.collection_id for c in built.conversations}[99] == "talk_type:OTHER"
    assert "references missing quest 99999" in caplog.text
    assert sum(sq.subquest_id == 50001 for sq in built.subquests) == 1
    expected_link = dm.ActivityLinkRecord(activity_id=5001, target_kind="quest", target_id="600")
    assert expected_link in built.activity_links
    q600 = next(it for it in built.changelog_collections if it.collection_id == "quest:600")
    assert q600.is_new_collection is True and q600.new_line_count_chs == 1
    assert q600.new_line_count_en == 1
    no_base = _assemble_snapshot(raw_cur, keys, textmap)
    assert no_base.previous_version is None and no_base.changelog_collections == []


def test_assembler_uses_show_type_and_resolved_subquest_desc_for_multi_finish(
    tmp_path: Path,
) -> None:
    quests = {73084: _raw_quest(73084, "WQ", title_hash=9500)}
    talks = [
        _raw_talk(7308401, "Quest/7308401.json", [_dialog_node(101, 107)]),
        _raw_talk(7308402, "Quest/7308402.json", [_dialog_node(102, 108)]),
        _raw_talk(7308417, "Quest/7308417.json", [_dialog_node(103, 111)]),
    ]
    fin_open = [
        {"type": "QUEST_CONTENT_COMPLETE_TALK", "param": [7308401, 0]},
        {"type": "QUEST_CONTENT_COMPLETE_TALK", "param": [7308402, 0]},
    ]
    quest_bins: dict[int, object] = {
        73084: {
            "id": 73084,
            "subquests": [
                {
                    "sub_id": 7308418,
                    "order": 1,
                    "desc_hash": 9501,
                    "show_type": "QUEST_HIDDEN",
                    "finish_conds": fin_open,
                },
                {
                    "sub_id": 7308419,
                    "order": 2,
                    "desc_hash": 9504,
                    "finish_conds": fin_open,
                },
                {
                    "sub_id": 7308402,
                    "order": 3,
                    "desc_hash": 9502,
                    "finish_conds": fin_open,
                },
                {
                    "sub_id": 7308417,
                    "order": 20,
                    "desc_hash": 9503,
                    "finish_conds": [
                        {"type": "QUEST_CONTENT_COMPLETE_TALK", "param": [7308417, 0]}
                    ],
                },
            ],
            "talks": [
                {"talk_id": 7308401, "init_dialog": 101},
                {"talk_id": 7308402, "init_dialog": 102},
                {"talk_id": 7308417, "init_dialog": 103},
            ],
        }
    }
    raw_cur = _raw_snapshot(quests=quests, ordinary_talks=talks, quest_binoutputs=quest_bins)
    keys = (107, 108, 111)
    textmap = {
        **{str(k): f"t{k}" for k in (*keys, 9500, 9501, 9502, 9503)},
        "9504": "   <color=#fff>   </color>  ",
    }
    built = _assemble_snapshot(raw_cur, keys, textmap)
    pre = build_preassembled_dialogue_snapshot(
        raw_cur,
        valid_text_hashes=set(keys),
        raw_textmap_chs=textmap,
        raw_textmap_en=textmap,
    )
    expected = [(7308401, 7308402, 0), (7308402, 7308402, 1), (7308417, 7308417, 2)]
    assert [(c.talk_id, c.subquest_id, c.seq_idx) for c in built.conversations] == expected
    assert [(c.talk_id, c.subquest_id, c.seq_idx) for c in pre.conversations] == expected

    quest_dir = tmp_path / "BinOutput" / "Quest"
    quest_dir.mkdir(parents=True)
    quest_doc = {
        "id": 73084,
        "subQuests": [
            {
                "subId": 7308418,
                "order": 1,
                "descTextMapHash": 9501,
                "showType": "QUEST_HIDDEN",
                "finishCond": fin_open,
            },
            {
                "subId": 7308402,
                "order": 3,
                "descTextMapHash": 9502,
                "finishCond": fin_open,
            },
        ],
        "talks": [],
        "dialogList": [],
    }
    (quest_dir / "73084.json").write_text(json.dumps(quest_doc), encoding="utf-8")
    base_fm = fx.canonical_field_mapping("7.2", include_dialogue=True)
    quest_fields = {
        **base_fm.sources[BINOUTPUT_QUEST_GROUP].fields,
        "subQuests.showType": "showType",
    }
    fm = FieldMapping(
        version=base_fm.version,
        sources={**base_fm.sources, BINOUTPUT_QUEST_GROUP: SourceFieldMapping(fields=quest_fields)},
    )
    dir_reader = DirectorySnapshotReader(tmp_path, tree_paths=DIALOGUE_TREE_PATHS)
    extracted = extract_raw_dialogue_snapshot(
        dir_reader, dir_reader, fm, version_label="7.2", include_speaker_tables=False
    )
    subs_by_id = {sub.sub_id: sub for sub in extracted.quest_binoutputs[73084].subquests}
    assert subs_by_id[7308418].show_type == "QUEST_HIDDEN"
    assert subs_by_id[7308402].show_type is None


def test_dialogue_in_process_baseline_and_sqlite_path_guard(
    synthetic_workspace: fx.SyntheticWorkspace,
) -> None:
    ws, subs = synthetic_workspace, fx.default_substitutions()
    with load_timeline(ws.sources_rel_only_path, registry_path=ws.registry_path) as tl:
        prev_snap = tl.previous_rel
        assert prev_snap is not None
        prev_files: dict[str, bytes] = {
            path: prev_snap.primary_reader.read_bytes(path)
            for path in prev_snap.primary_reader.list_files()
        }
        prev_dlg = prev_snap.open_dialogue_reader()
        for path in prev_dlg.list_files():
            prev_files.setdefault(path, prev_dlg.read_bytes(path))
        mem_reader = fx.MemoryReader(prev_files)
        prev_in = dataclasses.replace(prev_snap, primary_reader=mem_reader)
        tl_in = SnapshotTimeline(
            rel_snapshots=(prev_in, tl.latest_rel), beta_snapshots=(), sessions=()
        )
        run = partial(dp.run_dialogue_pipeline, tl_in, schemas=ws.schemas_dir, substitutions=subs)
        fx.assert_raises(ValueError, run)
        doc_ids = {str(k): k for k in range(101_401, 101_421)}
        res = run(doc_id_by_key_chs=doc_ids, doc_id_by_key_en=doc_ids)
        assert res.previous_version == "7.1" and len(res.changelog_collections) == 5


def test_dialogue_changelog_shares_dialog_namespace_across_talk_and_quest_dialog() -> None:
    collections = [
        dm.DialogueCollectionRecord(
            collection_id="quest:19182",
            kind="quest",
            source_id=19182,
            sort_order=19182,
            title_chs="假面",
            title_en="Mask",
        ),
        dm.DialogueCollectionRecord(
            collection_id="reminder",
            kind="reminder",
            source_id=None,
            sort_order=0,
            title_chs="Reminder",
            title_en="Reminder",
        ),
    ]
    conversations = [
        dm.ConversationRecord(
            conversation_id=1,
            conv_key="quest:19182/coop:1918202:334:191822301",
            collection_id="quest:19182",
            source_kind="talk",
            line_count=1,
        ),
        dm.ConversationRecord(
            conversation_id=2,
            conv_key="quest:19182/quest_dialog:19182:191822301",
            collection_id="quest:19182",
            source_kind="quest_dialog",
            line_count=1,
        ),
        dm.ConversationRecord(
            conversation_id=3,
            conv_key="reminder/191822301",
            collection_id="reminder",
            source_kind="reminder",
            line_count=1,
        ),
    ]
    lines = [
        dm.DialogueLineRecord(
            line_id=1,
            conversation_id=1,
            collection_id="quest:19182",
            seq_idx=0,
            dialog_node_id=191822301,
            text_key="833057746",
            doc_id_chs=1,
        ),
        dm.DialogueLineRecord(
            line_id=2,
            conversation_id=2,
            collection_id="quest:19182",
            seq_idx=0,
            dialog_node_id=191822301,
            text_key="833057746",
            doc_id_chs=1,
        ),
        dm.DialogueLineRecord(
            line_id=3,
            conversation_id=3,
            collection_id="reminder",
            seq_idx=0,
            dialog_node_id=191822301,
            text_key="999999",
            doc_id_chs=2,
        ),
    ]
    baseline = dm.DialogueBaselineSnapshot(
        version="7.2",
        bounded_collection_ids=frozenset({"quest:19182"}),
        line_keys=frozenset({("quest_dialog", 191822301)}),
    )
    cl_lines, cl_colls, _ = compute_dialogue_changelog(
        collections=collections,
        conversations=conversations,
        dialogue_lines=lines,
        baseline=baseline,
    )
    assert [(c.collection_id, c.new_line_count_chs) for c in cl_colls] == [("reminder", 1)]
    assert [ln.line_id for ln in cl_lines] == [3]


def test_async_dialogue_worker_path_parity(
    synthetic_workspace: fx.SyntheticWorkspace,
    compiled_bundle_rel_only: _Bundle,
    tmp_path: Path,
) -> None:
    ws, (sync_dir, _) = synthetic_workspace, compiled_bundle_rel_only
    async_dir = tmp_path / "async_dialogue_bundle"
    build_bundle(
        out_dir=async_dir,
        sources_path=ws.sources_rel_only_path,
        registry_path=ws.registry_path,
        substitutions_path=ws.substitutions_path,
        schemas_dir=ws.schemas_dir,
        heap_size=15_000_000,
        num_threads=1,
        async_dialogue_min_docs=1,
    )
    async_db, sync_db = async_dir / "data.sqlite", sync_dir / "data.sqlite"
    _, async_counts = read_sqlite_stats(async_db)
    _, sync_counts = read_sqlite_stats(sync_db)
    assert async_counts.dialogue is not None and "REL" in async_counts.dialogue
    assert async_counts.dialogue["REL"].lines > 0
    assert async_counts.dialogue["REL"].quests > 0
    assert async_counts.dialogue == sync_counts.dialogue and _dump(async_db) == _dump(sync_db)
    with closing(sqlite3.connect(sync_db)) as conn:
        loaded_doc_ids = dp.read_channel_doc_ids(conn, "REL", bm.TEXT_SOURCE_TEXTMAP)
    assert set(loaded_doc_ids) == {"CHS", "EN"}
    assert (
        str(fx.TM_DL_AQ_1) in loaded_doc_ids["CHS"] and str(fx.TM_DL_AQ_1) in loaded_doc_ids["EN"]
    )


def test_dialogue_collection_changelog(compiled_bundle_rel_beta: _Bundle) -> None:
    with q.BundleSearcher(compiled_bundle_rel_beta[0], manifest_sha256=None) as searcher:
        changelog = searcher.dialogue.changelog(locale="EN")
        assert (changelog.from_version, changelog.to_version, len(changelog.entries)) == (
            "7.1",
            "7.2",
            5,
        )
        assert all(isinstance(entry, q.DialogueChangelogEntry) for entry in changelog.entries)
        assert [entry.collection.collection_id for entry in changelog.entries] == [
            f"quest:{fx.MQ_AQ_START}",
            f"quest:{fx.MQ_AQ_END}",
            f"anecdote:{fx.ANECDOTE_NEW_ID}",
            "global_dialog",
            "reminder",
        ]
        by_coll = {entry.collection.collection_id: entry for entry in changelog.entries}
        aq_start = by_coll[f"quest:{fx.MQ_AQ_START}"]
        assert (
            aq_start.is_bounded,
            aq_start.is_new_collection,
            aq_start.new_line_count,
            aq_start.modified_line_count,
            aq_start.collection.chapter_id,
            aq_start.activity_id,
            aq_start.activity_title,
        ) == (True, False, 1, 0, fx.CHAPTER_ID, fx.ACTIVITY_ID, "Windblume Festival")
        assert aq_start.added_speakers == [q.SpeakerLineCount(name="Twin", line_count=1)]
        assert aq_start.modified_speakers == []
        aq_end = by_coll[f"quest:{fx.MQ_AQ_END}"]
        assert (
            aq_end.is_bounded,
            aq_end.is_new_collection,
            aq_end.collection.source_id,
            aq_end.collection.chapter_id,
            aq_end.new_line_count,
            aq_end.modified_line_count,
        ) == (True, True, fx.MQ_AQ_END, fx.CHAPTER_ID, 2, 0)
        assert aq_end.added_speakers == [q.SpeakerLineCount(name="Amber", line_count=2)]
        anec = by_coll[f"anecdote:{fx.ANECDOTE_NEW_ID}"]
        assert (anec.is_bounded, anec.is_new_collection, anec.new_line_count) == (True, True, 1)
        assert anec.added_speakers == [q.SpeakerLineCount(name="Kaeya", line_count=1)]
        gd = by_coll["global_dialog"]
        assert (gd.is_bounded, gd.is_new_collection, gd.new_line_count) == (False, False, 1)
        assert gd.added_speakers == [q.SpeakerLineCount(name="Kaeya", line_count=1)]
        rem = by_coll["reminder"]
        assert (rem.is_bounded, rem.is_new_collection, rem.new_line_count) == (False, False, 1)
        assert rem.added_speakers == [q.SpeakerLineCount(name="Bard", line_count=1)]

        only_quests = searcher.dialogue.changelog(locale="EN", kind="quest", quest_family="AQ")
        assert [e.collection.collection_id for e in only_quests.entries] == [
            f"quest:{fx.MQ_AQ_START}",
            f"quest:{fx.MQ_AQ_END}",
        ]
        assert (only_quests.kind, only_quests.quest_family, only_quests.change_kind) == (
            "quest",
            "AQ",
            None,
        )
        assert len(searcher.dialogue.changelog(locale="EN", change_kind="added").entries) == 5
        assert searcher.dialogue.changelog(locale="EN", change_kind="modified").entries == []

        speakers = searcher.dialogue.changelog_added_speakers(locale="EN")
        assert all(isinstance(spk, q.ChangelogSpeakerBreakdown) for spk in speakers)
        expected_speakers = {"Amber": 2, "Kaeya": 2, "Twin": 1, "Bard": 1}
        assert {x.name: x.new_line_count for x in speakers} == expected_speakers
        order = [(-x.new_line_count, x.name) for x in speakers]
        assert order == sorted(order)
        quest_speakers = searcher.dialogue.changelog_added_speakers(
            locale="EN", kind="quest", quest_family="AQ"
        )
        assert {x.name: x.new_line_count for x in quest_speakers} == {"Amber": 2, "Twin": 1}
        pool_speakers = searcher.dialogue.changelog_added_speakers(
            locale="EN", kind="global_dialog"
        )
        assert {x.name: x.new_line_count for x in pool_speakers} == {"Kaeya": 1}


def test_dialogue_changelog_modifications_ordering_and_locale_filtering(tmp_path: Path) -> None:
    v71, v72 = encode_version("7.1"), encode_version("7.2")
    ver_keys = (
        "code",
        "label",
        "channel",
        "seq_idx",
        "has_textmap",
        "has_readable",
        "has_subtitle",
    )
    versions = [
        msgspec.convert(
            _row_dict(ver_keys, v71, "7.1", "REL", 0, True, False, False), bm.VersionRow
        ),
        msgspec.convert(
            _row_dict(ver_keys, v72, "7.2", "REL", 1, True, False, False), bm.VersionRow
        ),
    ]
    base_rel = {
        "text_source": "TextMap",
        "in_latest_rel": True,
        "in_latest_beta": False,
        "has_rel": True,
    }
    base_old = {
        "text_source": "TextMap",
        "in_latest_rel": False,
        "in_latest_beta": False,
        "has_rel": True,
    }
    distinct_texts = [
        msgspec.convert(
            base_rel
            | {"doc_id": 1, "locale": "CHS", "text": "旧台词新版", "value_first_seen_code": v72},
            bm.DistinctTextRow,
        ),
        msgspec.convert(
            base_old
            | {"doc_id": 2, "locale": "CHS", "text": "旧台词旧版", "value_first_seen_code": v71},
            bm.DistinctTextRow,
        ),
        msgspec.convert(
            base_rel
            | {"doc_id": 3, "locale": "EN", "text": "Stable EN", "value_first_seen_code": v71},
            bm.DistinctTextRow,
        ),
        msgspec.convert(
            base_rel
            | {"doc_id": 4, "locale": "CHS", "text": "新增台词", "value_first_seen_code": v72},
            bm.DistinctTextRow,
        ),
        msgspec.convert(
            base_rel
            | {"doc_id": 5, "locale": "EN", "text": "Added EN", "value_first_seen_code": v72},
            bm.DistinctTextRow,
        ),
        msgspec.convert(
            base_rel
            | {"doc_id": 6, "locale": "CHS", "text": "池子修改新版", "value_first_seen_code": v72},
            bm.DistinctTextRow,
        ),
        msgspec.convert(
            base_old
            | {"doc_id": 7, "locale": "CHS", "text": "池子修改旧版", "value_first_seen_code": v71},
            bm.DistinctTextRow,
        ),
        msgspec.convert(
            base_rel
            | {"doc_id": 8, "locale": "EN", "text": "Pool mod new", "value_first_seen_code": v72},
            bm.DistinctTextRow,
        ),
        msgspec.convert(
            base_old
            | {"doc_id": 9, "locale": "EN", "text": "Pool mod old", "value_first_seen_code": v71},
            bm.DistinctTextRow,
        ),
    ]
    text_records = [
        msgspec.convert(
            base_rel
            | {
                "doc_id": 1,
                "locale": "CHS",
                "text_key": "k_mod_chs",
                "pair_first_seen_code": v72,
                "spans_rel": "7.2",
                "spans_all": "7.2",
            },
            bm.TextRecordRow,
        ),
        msgspec.convert(
            base_old
            | {
                "doc_id": 2,
                "locale": "CHS",
                "text_key": "k_mod_chs",
                "pair_first_seen_code": v71,
                "spans_rel": "7.1",
                "spans_all": "7.1",
            },
            bm.TextRecordRow,
        ),
        msgspec.convert(
            base_rel
            | {
                "doc_id": 3,
                "locale": "EN",
                "text_key": "k_mod_chs",
                "pair_first_seen_code": v71,
                "spans_rel": "7.1-7.2",
                "spans_all": "7.1-7.2",
            },
            bm.TextRecordRow,
        ),
        msgspec.convert(
            base_rel
            | {
                "doc_id": 4,
                "locale": "CHS",
                "text_key": "k_add",
                "pair_first_seen_code": v72,
                "spans_rel": "7.2",
                "spans_all": "7.2",
            },
            bm.TextRecordRow,
        ),
        msgspec.convert(
            base_rel
            | {
                "doc_id": 5,
                "locale": "EN",
                "text_key": "k_add",
                "pair_first_seen_code": v72,
                "spans_rel": "7.2",
                "spans_all": "7.2",
            },
            bm.TextRecordRow,
        ),
        msgspec.convert(
            base_rel
            | {
                "doc_id": 6,
                "locale": "CHS",
                "text_key": "k_pool_mod",
                "pair_first_seen_code": v72,
                "spans_rel": "7.2",
                "spans_all": "7.2",
            },
            bm.TextRecordRow,
        ),
        msgspec.convert(
            base_old
            | {
                "doc_id": 7,
                "locale": "CHS",
                "text_key": "k_pool_mod",
                "pair_first_seen_code": v71,
                "spans_rel": "7.1",
                "spans_all": "7.1",
            },
            bm.TextRecordRow,
        ),
        msgspec.convert(
            base_rel
            | {
                "doc_id": 8,
                "locale": "EN",
                "text_key": "k_pool_mod",
                "pair_first_seen_code": v72,
                "spans_rel": "7.2",
                "spans_all": "7.2",
            },
            bm.TextRecordRow,
        ),
        msgspec.convert(
            base_old
            | {
                "doc_id": 9,
                "locale": "EN",
                "text_key": "k_pool_mod",
                "pair_first_seen_code": v71,
                "spans_rel": "7.1",
                "spans_all": "7.1",
            },
            bm.TextRecordRow,
        ),
    ]
    changelog_entries = [
        bm.ChangelogEntryRow(
            channel="REL",
            locale="CHS",
            text_source="TextMap",
            text_key="k_mod_chs",
            change_kind="modified",
            old_doc_id=2,
            new_doc_id=1,
        ),
        bm.ChangelogEntryRow(
            channel="REL",
            locale="CHS",
            text_source="TextMap",
            text_key="k_pool_mod",
            change_kind="modified",
            old_doc_id=7,
            new_doc_id=6,
        ),
        bm.ChangelogEntryRow(
            channel="REL",
            locale="EN",
            text_source="TextMap",
            text_key="k_pool_mod",
            change_kind="modified",
            old_doc_id=9,
            new_doc_id=8,
        ),
    ]
    text_result = fx.make_text_pipeline_result(
        versions=versions,
        distinct_texts=distinct_texts,
        text_records=text_records,
        changelog_entries=changelog_entries,
        latest_rel_code=v72,
        previous_rel_code=v71,
    )
    speakers = [
        dm.SpeakerRecord(speaker_id=1, name_chs="散兵", name_en="Wanderer", line_count=1),
        dm.SpeakerRecord(speaker_id=2, name_chs="派蒙", name_en="Paimon", line_count=5),
        dm.SpeakerRecord(
            speaker_id=3, name_chs="神秘向导", name_en="Mystery Guide", override_line_count=1
        ),
        dm.SpeakerRecord(speaker_id=4, name_chs="流浪者", name_en="Wanderer", line_count=2),
    ]
    collections = [
        dm.DialogueCollectionRecord(
            collection_id="quest:10",
            kind="quest",
            quest_family="AQ",
            sort_order=10,
            source_id=10,
            title_chs="新增主线",
            title_en="New AQ",
            desc_chs="主线简介",
            desc_en="AQ desc",
            line_count=1,
            conversation_count=1,
        ),
        dm.DialogueCollectionRecord(
            collection_id="quest:15",
            kind="quest",
            quest_family="AQ",
            sort_order=15,
            source_id=15,
            title_chs="追加主线",
            title_en="Appended AQ",
            line_count=1,
            conversation_count=1,
        ),
        dm.DialogueCollectionRecord(
            collection_id="quest:20",
            kind="quest",
            quest_family="WQ",
            sort_order=20,
            source_id=20,
            title_chs="追加世界任务",
            title_en="Appended WQ",
            line_count=2,
            conversation_count=1,
        ),
        dm.DialogueCollectionRecord(
            collection_id="quest:30",
            kind="quest",
            quest_family="WQ",
            sort_order=30,
            source_id=30,
            title_chs="仅修改文本任务",
            title_en="Modified Only WQ",
            line_count=1,
            conversation_count=1,
        ),
        dm.DialogueCollectionRecord(
            collection_id="talk_type:FREE",
            kind="talk_type",
            sort_order=1,
            title_chs="FREE",
            title_en="FREE",
            line_count=4,
            conversation_count=1,
        ),
        dm.DialogueCollectionRecord(
            collection_id="reminder",
            kind="reminder",
            sort_order=0,
            title_chs="Reminder",
            title_en="Reminder",
            line_count=1,
            conversation_count=1,
        ),
    ]
    quests = [
        dm.QuestRecord(quest_id=10, collection_id="quest:10", quest_tag="TAG_NEW"),
        dm.QuestRecord(quest_id=15, collection_id="quest:15"),
        dm.QuestRecord(quest_id=20, collection_id="quest:20"),
        dm.QuestRecord(quest_id=30, collection_id="quest:30"),
    ]
    conversations = [
        dm.ConversationRecord(
            conversation_id=1,
            conv_key="quest:10/talk:1:1:0",
            collection_id="quest:10",
            source_kind="talk",
            seq_idx=0,
            line_count=1,
        ),
        dm.ConversationRecord(
            conversation_id=6,
            conv_key="quest:15/talk:6:6:0",
            collection_id="quest:15",
            source_kind="talk",
            seq_idx=0,
            line_count=1,
        ),
        dm.ConversationRecord(
            conversation_id=2,
            conv_key="quest:20/talk:2:2:0",
            collection_id="quest:20",
            source_kind="talk",
            seq_idx=0,
            line_count=2,
        ),
        dm.ConversationRecord(
            conversation_id=3,
            conv_key="quest:30/talk:3:3:0",
            collection_id="quest:30",
            source_kind="talk",
            seq_idx=0,
            line_count=1,
        ),
        dm.ConversationRecord(
            conversation_id=4,
            conv_key="talk_type:FREE/talk:4:4:0",
            collection_id="talk_type:FREE",
            source_kind="talk",
            seq_idx=0,
            line_count=4,
        ),
        dm.ConversationRecord(
            conversation_id=5,
            conv_key="reminder/5",
            collection_id="reminder",
            source_kind="reminder",
            seq_idx=0,
            line_count=1,
        ),
    ]
    dialogue_lines = [
        dm.DialogueLineRecord(
            line_id=1,
            conversation_id=1,
            collection_id="quest:10",
            seq_idx=0,
            dialog_node_id=101,
            text_key="k_add",
            doc_id_chs=4,
            doc_id_en=5,
            speaker_id=2,
            override_speaker_id=3,
        ),
        dm.DialogueLineRecord(
            line_id=8,
            conversation_id=6,
            collection_id="quest:15",
            seq_idx=0,
            dialog_node_id=151,
            text_key="k_add",
            doc_id_chs=4,
            doc_id_en=5,
            speaker_id=2,
        ),
        dm.DialogueLineRecord(
            line_id=2,
            conversation_id=2,
            collection_id="quest:20",
            seq_idx=0,
            dialog_node_id=201,
            text_key="k_add",
            doc_id_chs=4,
            doc_id_en=5,
            speaker_id=2,
        ),
        dm.DialogueLineRecord(
            line_id=10,
            conversation_id=2,
            collection_id="quest:20",
            seq_idx=1,
            dialog_node_id=202,
            text_key="k_mod_chs",
            doc_id_chs=1,
            doc_id_en=3,
            speaker_id=None,
        ),
        dm.DialogueLineRecord(
            line_id=3,
            conversation_id=3,
            collection_id="quest:30",
            seq_idx=0,
            dialog_node_id=301,
            text_key="k_mod_chs",
            doc_id_chs=1,
            doc_id_en=3,
            speaker_id=1,
        ),
        dm.DialogueLineRecord(
            line_id=4,
            conversation_id=4,
            collection_id="talk_type:FREE",
            seq_idx=0,
            dialog_node_id=401,
            text_key="k_add",
            doc_id_chs=4,
            doc_id_en=5,
            speaker_id=2,
        ),
        dm.DialogueLineRecord(
            line_id=5,
            conversation_id=4,
            collection_id="talk_type:FREE",
            seq_idx=1,
            dialog_node_id=402,
            text_key="k_pool_mod",
            doc_id_chs=6,
            doc_id_en=8,
            speaker_id=1,
        ),
        dm.DialogueLineRecord(
            line_id=7,
            conversation_id=4,
            collection_id="talk_type:FREE",
            seq_idx=2,
            dialog_node_id=403,
            text_key="k_pool_mod",
            doc_id_chs=6,
            doc_id_en=8,
            speaker_id=4,
        ),
        dm.DialogueLineRecord(
            line_id=9,
            conversation_id=4,
            collection_id="talk_type:FREE",
            seq_idx=3,
            dialog_node_id=404,
            text_key="k_pool_mod",
            doc_id_chs=6,
            doc_id_en=8,
            speaker_id=4,
        ),
        dm.DialogueLineRecord(
            line_id=6,
            conversation_id=5,
            collection_id="reminder",
            seq_idx=0,
            dialog_node_id=501,
            text_key="k_add",
            doc_id_chs=4,
            doc_id_en=5,
            speaker_id=2,
        ),
    ]
    dlg = dm.DialogueBuildResult(
        version="7.2",
        previous_version="7.1",
        speakers=speakers,
        activities=[],
        activity_links=[],
        chapters=[],
        collections=collections,
        quests=quests,
        subquests=[],
        quest_subtitles=[],
        conversations=conversations,
        dialogue_lines=dialogue_lines,
        collection_speaker_counts=[],
        changelog_lines=[
            dm.DialogueChangelogLineRecord(
                line_id=1, change_kind_chs="added", change_kind_en="added"
            ),
            dm.DialogueChangelogLineRecord(
                line_id=8, change_kind_chs="added", change_kind_en="added"
            ),
            dm.DialogueChangelogLineRecord(
                line_id=2, change_kind_chs="added", change_kind_en="added"
            ),
            dm.DialogueChangelogLineRecord(
                line_id=10, change_kind_chs="modified", old_doc_id_chs=2
            ),
            dm.DialogueChangelogLineRecord(line_id=3, change_kind_chs="modified", old_doc_id_chs=2),
            dm.DialogueChangelogLineRecord(
                line_id=4, change_kind_chs="added", change_kind_en="added"
            ),
            dm.DialogueChangelogLineRecord(
                line_id=5,
                change_kind_chs="modified",
                change_kind_en="modified",
                old_doc_id_chs=7,
                old_doc_id_en=9,
            ),
            dm.DialogueChangelogLineRecord(
                line_id=7, change_kind_chs="added", change_kind_en="added"
            ),
            dm.DialogueChangelogLineRecord(
                line_id=9,
                change_kind_chs="modified",
                change_kind_en="modified",
                old_doc_id_chs=7,
                old_doc_id_en=9,
            ),
            dm.DialogueChangelogLineRecord(
                line_id=6, change_kind_chs="added", change_kind_en="added"
            ),
        ],
        changelog_collections=[
            dm.DialogueChangelogCollectionRecord(
                collection_id="quest:10",
                is_new_collection=True,
                new_line_count_chs=1,
                new_line_count_en=1,
            ),
            dm.DialogueChangelogCollectionRecord(
                collection_id="quest:15",
                is_new_collection=False,
                new_line_count_chs=1,
                new_line_count_en=1,
            ),
            dm.DialogueChangelogCollectionRecord(
                collection_id="quest:20",
                is_new_collection=False,
                new_line_count_chs=1,
                new_line_count_en=1,
                modified_line_count_chs=1,
            ),
            dm.DialogueChangelogCollectionRecord(
                collection_id="quest:30",
                is_new_collection=False,
                modified_line_count_chs=1,
            ),
            dm.DialogueChangelogCollectionRecord(
                collection_id="reminder",
                is_new_collection=False,
                new_line_count_chs=1,
                new_line_count_en=1,
            ),
            dm.DialogueChangelogCollectionRecord(
                collection_id="talk_type:FREE",
                is_new_collection=False,
                new_line_count_chs=2,
                new_line_count_en=2,
                modified_line_count_chs=2,
                modified_line_count_en=2,
            ),
        ],
        changelog_speakers=[
            dm.DialogueChangelogSpeakerRecord(
                collection_id="quest:10",
                speaker_id=2,
                new_line_count_chs=1,
                new_line_count_en=1,
                override_variants=(bm.SpeakerVariantCount(speaker_id=3, line_count=1),),
            ),
            dm.DialogueChangelogSpeakerRecord(
                collection_id="quest:15",
                speaker_id=2,
                new_line_count_chs=1,
                new_line_count_en=1,
            ),
            dm.DialogueChangelogSpeakerRecord(
                collection_id="quest:20",
                speaker_id=2,
                new_line_count_chs=1,
                new_line_count_en=1,
            ),
            dm.DialogueChangelogSpeakerRecord(
                collection_id="quest:30",
                speaker_id=1,
                modified_line_count_chs=1,
            ),
            dm.DialogueChangelogSpeakerRecord(
                collection_id="reminder",
                speaker_id=2,
                new_line_count_chs=1,
                new_line_count_en=1,
            ),
            dm.DialogueChangelogSpeakerRecord(
                collection_id="talk_type:FREE",
                speaker_id=1,
                modified_line_count_chs=1,
                modified_line_count_en=1,
            ),
            dm.DialogueChangelogSpeakerRecord(
                collection_id="talk_type:FREE",
                speaker_id=2,
                new_line_count_chs=1,
                new_line_count_en=1,
            ),
            dm.DialogueChangelogSpeakerRecord(
                collection_id="talk_type:FREE",
                speaker_id=4,
                new_line_count_chs=1,
                new_line_count_en=1,
                modified_line_count_chs=1,
                modified_line_count_en=1,
            ),
        ],
    )
    out = tmp_path / "mod_order_bundle"
    build_bundle_from_pipeline_result(
        text_result, out, dialogue=dlg, heap_size=15_000_000, num_threads=1
    )
    with q.BundleSearcher(out, manifest_sha256=None) as searcher:
        chs = searcher.dialogue.changelog(locale="CHS")
        assert [e.collection.collection_id for e in chs.entries] == [
            "quest:20",
            "quest:30",
            "quest:15",
            "quest:10",
            "talk_type:FREE",
            "reminder",
        ]
        q20, q30, q15, q10, free, rem = chs.entries
        assert (
            q20.is_bounded,
            q20.is_new_collection,
            q20.new_line_count,
            q20.modified_line_count,
        ) == (True, False, 1, 1)
        assert q20.added_speakers == [q.SpeakerLineCount(name="派蒙", line_count=1)]
        assert q20.modified_speakers == []
        assert (
            q30.is_bounded,
            q30.is_new_collection,
            q30.new_line_count,
            q30.modified_line_count,
        ) == (True, False, 0, 1)
        assert q30.added_speakers == []
        assert q30.modified_speakers == [q.SpeakerLineCount(name="散兵", line_count=1)]
        assert (
            q15.is_bounded,
            q15.is_new_collection,
            q15.new_line_count,
            q15.modified_line_count,
        ) == (
            True,
            False,
            1,
            0,
        )
        assert (q10.collection.desc, q10.collection.quest_tag, q10.is_new_collection) == (
            "主线简介",
            "TAG_NEW",
            True,
        )
        assert q10.added_speakers == [q.SpeakerLineCount(name="派蒙", line_count=1)]
        assert not hasattr(q10.added_speakers[0], "override_variants")
        assert (
            free.is_bounded,
            free.is_new_collection,
            free.new_line_count,
            free.modified_line_count,
        ) == (False, False, 2, 2)
        assert free.added_speakers == [
            q.SpeakerLineCount(name="派蒙", line_count=1),
            q.SpeakerLineCount(name="流浪者", line_count=1),
        ]
        assert free.modified_speakers == [
            q.SpeakerLineCount(name="散兵", line_count=1),
            q.SpeakerLineCount(name="流浪者", line_count=1),
        ]
        assert (rem.is_bounded, rem.new_line_count, rem.modified_line_count) == (False, 1, 0)

        en = searcher.dialogue.changelog(locale="EN")
        assert [e.collection.collection_id for e in en.entries] == [
            "quest:15",
            "quest:20",
            "quest:10",
            "talk_type:FREE",
            "reminder",
        ]
        chs_mod = searcher.dialogue.changelog(locale="CHS", change_kind="modified")
        assert [e.collection.collection_id for e in chs_mod.entries] == [
            "quest:20",
            "quest:30",
            "talk_type:FREE",
        ]
        chs_add = searcher.dialogue.changelog(locale="CHS", change_kind="added")
        en_add = searcher.dialogue.changelog(locale="EN", change_kind="added")
        assert [e.collection.collection_id for e in chs_add.entries] == [
            "quest:15",
            "quest:20",
            "quest:10",
            "talk_type:FREE",
            "reminder",
        ]
        assert [e.collection.collection_id for e in en_add.entries] == [
            e.collection.collection_id for e in chs_add.entries
        ]
        en_mod = searcher.dialogue.changelog(locale="EN", change_kind="modified")
        assert [e.collection.collection_id for e in en_mod.entries] == ["talk_type:FREE"]
        assert en_mod.entries[0].modified_speakers == [
            q.SpeakerLineCount(name="Wanderer", line_count=2)
        ]

        added_leaderboard = searcher.dialogue.changelog_added_speakers(locale="EN")
        assert added_leaderboard == [
            q.ChangelogSpeakerBreakdown(
                name="Paimon",
                new_line_count=5,
                override_variants=[q.ResolvedSpeakerVariant(name="Mystery Guide", line_count=1)],
            ),
            q.ChangelogSpeakerBreakdown(name="Wanderer", new_line_count=1),
        ]
        aq_leaderboard = searcher.dialogue.changelog_added_speakers(
            locale="EN", kind="quest", quest_family="AQ"
        )
        assert aq_leaderboard[0].new_line_count == 2
        assert aq_leaderboard[0].override_variants == [
            q.ResolvedSpeakerVariant(name="Mystery Guide", line_count=1)
        ]


@pytest.fixture(scope="module")
def _batched_dialogue_bundle(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, int]:
    count, anec_kind, id_range = 30, "anecdote", range(1, 31)
    coll_keys = ("collection_id", "kind", "sort_order", "source_id", "title_chs", "title_en")
    anec_keys = (*coll_keys, "line_count", "conversation_count")
    anecdotes = [
        _row_dict(anec_keys, f"{anec_kind}:{i}", anec_kind, i, i, f"轶闻{i}", f"Anecdote {i}", 2, 1)
        for i in id_range
    ]
    quest_aq = _row_dict(
        coll_keys, "quest:2001", "quest", 2001, 2001, "主线任务", "Archon Quest", quest_family="AQ"
    )
    quest_wq = _row_dict(
        coll_keys, "quest:10002", "quest", 10002, 10002, "任务B", "Quest B", quest_family="WQ"
    )
    chapters = [
        {
            "chapter_id": 200,
            "quest_family": "AQ",
            "title_chs": "第二章",
            "title_en": "Chapter 200",
            "quest_count": 1,
        },
        {
            "chapter_id": 1000,
            "quest_family": "AQ",
            "title_chs": "第十章",
            "title_en": "Chapter 1000",
            "quest_count": 1,
        },
    ]
    raw_links = (
        ("quest", "10002"),
        ("quest", "2001"),
        ("chapter", "200"),
        ("chapter", "1000"),
    )
    speakers = [
        {"speaker_id": 1, "name_chs": "派蒙", "name_en": "Paimon", "line_count": count},
        {"speaker_id": 2, "name_chs": "旅行者", "name_en": "Traveler", "line_count": count},
    ]
    quest_keys = ("quest_id", "collection_id", "quest_family", "title_chs", "title_en")
    q2001 = _row_dict(quest_keys, 2001, "quest:2001", "AQ", "主线任务", "Archon Quest")
    q10002 = _row_dict(quest_keys, 10002, "quest:10002", "WQ", "任务B", "Quest B", activity_id=5001)
    spk_count_keys = ("collection_id", "speaker_id", "line_count")
    cl_coll_keys = ("collection_id", "is_new_collection", "new_line_count_chs", "new_line_count_en")
    cl_spk_keys = ("collection_id", "speaker_id", "new_line_count_chs", "new_line_count_en")
    coll_spk_counts = [
        _row_dict(spk_count_keys, f"{anec_kind}:{i}", sid, 1) for i in id_range for sid in (1, 2)
    ]
    changelog_collections = [
        _row_dict(cl_coll_keys, f"{anec_kind}:{i}", True, 2, 2) for i in id_range
    ]
    changelog_speakers = [
        _row_dict(cl_spk_keys, f"{anec_kind}:{i}", sid, 1, 1) for i in id_range for sid in (1, 2)
    ]
    activity_links = [
        {"activity_id": 5001, "target_kind": kind, "target_id": tid} for kind, tid in raw_links
    ]
    activities = [{"activity_id": 5001, "name_chs": "活动一", "name_en": "Event One"}]
    out = fx.shared_fixture_dir(
        tmp_path_factory,
        "batched_dialogue_bundle",
        lambda d: _build_mini_dlg(
            d,
            previous_version="7.1",
            speakers=speakers,
            chapters=chapters,
            activities=activities,
            activity_links=activity_links,
            collections=[quest_aq, quest_wq, *anecdotes],
            quests=[q2001, q10002],
            collection_speaker_counts=coll_spk_counts,
            changelog_collections=changelog_collections,
            changelog_speakers=changelog_speakers,
        ),
    )
    return out, count


def test_dialogue_changelog_hydrates_speakers_across_many_collections(
    _batched_dialogue_bundle: tuple[Path, int],
) -> None:
    bundle_dir, coll_count = _batched_dialogue_bundle
    with q.BundleSearcher(bundle_dir, manifest_sha256=None) as searcher:
        changelog = searcher.dialogue.changelog(locale="CHS")
        assert len(changelog.entries) == coll_count
        assert all(
            isinstance(it, q.DialogueChangelogEntry) and len(it.added_speakers) == 2
            for it in changelog.entries
        )


def test_dialogue_activity_links_sort_and_quest_family_filter(
    _batched_dialogue_bundle: tuple[Path, int],
) -> None:
    with q.BundleSearcher(_batched_dialogue_bundle[0], manifest_sha256=None) as searcher:
        act = searcher.dialogue.get_activity(5001, locale="EN")
        assert [ch.chapter_id for ch in act.chapters] == [200, 1000]
        assert [qitem.collection_id for qitem in act.quests] == ["quest:2001", "quest:10002"]
        assert act.direct_talks is None
        q2001 = searcher.dialogue.get_collection("quest:2001", locale="EN")
        assert [(a.activity_id, a.title) for a in q2001.activities] == [(5001, "Event One")]
        aq_only = searcher.dialogue.list_collections(locale="EN", quest_family="AQ")
        assert [c.collection_id for c in aq_only] == ["quest:2001"]


@pytest.fixture(scope="module")
def _repeated_owners_dialogue_bundle(tmp_path_factory: pytest.TempPathFactory) -> Path:
    npc1 = {"talk_role_type": "TALK_ROLE_NPC", "talk_role_id": "1"}
    npc2 = {"talk_role_type": "TALK_ROLE_NPC", "talk_role_id": "2"}
    t300 = [
        _dialog_node(3001, 9004, (3002, 3003), **npc1),
        _dialog_node(3002, 9005, (3004,), talk_role_type=TALK_ROLE_PLAYER),
        _dialog_node(3004, 9006, (3005,), **npc1),
        _dialog_node(3003, 9007, (3005, 3001), talk_role_type=TALK_ROLE_PLAYER),
        _dialog_node(3005, 9008, (), **npc1),
    ]
    q10_dl = [
        _dialog_node(5001, 9009, (5002,), **npc1),
        _dialog_node(5002, None, (5003,)),
        _dialog_node(5003, 9010, (), **npc1),
        _dialog_node(5010, 9011, (), **npc2),
    ]
    quests = {
        10: _raw_quest(10, "WQ", quest_tag="TAG_FALLBACK", title_hash=8102),
        11: _raw_quest(11, "WQ", activity_id=51, title_hash=8106),
        12: _raw_quest(12, "WQ", activity_id=52, title_hash=8107),
        20: _raw_quest(20, "AQ", chapter_id=200, title_hash=8103),
        30: _raw_quest(30, "WQ", title_hash=8108),
    }
    talks = [
        _raw_talk(
            100,
            "Quest/100.json",
            [_dialog_node(1001, 9001, (1002,), **npc1), _dialog_node(1002, 9002, (), **npc1)],
        ),
        _raw_talk(
            200, "Activity/200.json", [_dialog_node(2001, 9003, (), **npc2)], talk_type="ACTIVITY"
        ),
        _raw_talk(250, "Npc/250.json", [_dialog_node(2501, 9012, (), **npc2)], talk_type="FREE"),
        _raw_talk(300, "Quest/300.json", t300),
        _raw_talk(
            400, "FreeGroup/400.json", [_dialog_node(4001, 9004, (), **npc2)], talk_type="FREE"
        ),
    ]
    q10_bin = {"id": 10, "talks": [{"talk_id": 100, "init_dialog": 1001}], "dialog_list": q10_dl}
    quest_bins: dict[int, object] = {
        10: q10_bin,
        11: _quest_finish_cond(11, 1101, 250),
        12: _quest_finish_cond(12, 1201, 250),
        20: _quest_talks(20, 300, 3001),
        30: _quest_finish_cond(30, 3001, 100),
    }
    activities = {
        a: {"activity_id": a, "name_hash": h} for a, h in ((50, 8101), (51, 8104), (52, 8105))
    }
    npcs = {1: {"id": 1, "name_hash": 8001}, 2: {"id": 2, "name_hash": 8002}}
    chapters = {200: {"id": 200, "style": "CHAPTER_STYLE_TYPE_AQ", "title_hash": 8100}}
    ag_links = [_talk_link(100, 50, init_dialog=1001), _talk_link(200, 50, init_dialog=2001)]
    raw = _raw_snapshot(
        npcs=npcs,
        chapters=chapters,
        activities=activities,
        quests=quests,
        ordinary_talks=talks,
        quest_binoutputs=quest_bins,
        activity_group_links=ag_links,
    )
    tm_chs = {"8001": "卡齐娜", "8002": "玛拉妮", "8100": "主线章节", "8101": "绮绘的踪绪"}
    tm_chs |= {"8102": "(test)彩蛋对话$HIDDEN", "8103": "章节任务", "8104": "冰雷与共"}
    tm_chs |= {"8105": "三界路飨祭", "8106": "前置引导甲", "8107": "前置引导乙"}
    tm_chs |= {"8108": "(test)隐藏触发$HIDDEN", "9001": "共享彩蛋台词甲", "9002": "共享彩蛋台词乙"}
    tm_chs |= {"9003": "活动专属台词", "9004": "复用台词分支起点", "9005": "选项分支一"}
    tm_chs |= {"9006": "分支一回复", "9007": "选项分支二并回环", "9008": "汇合收尾"}
    tm_chs |= {"9009": "任务内嵌第一段甲", "9010": "任务内嵌第一段乙", "9011": "任务内嵌第二段独立"}
    tm_chs["9012"] = "双活动共指台词"
    tm_en = {"8001": "Kachina", "8002": "Mualani", "8100": "Archon Chapter"}
    tm_en |= {"8101": "Chromatic Traces", "8103": "Chapter Quest", "8104": "With Sleet and Storm"}
    tm_en |= {"8105": "Three Realms Gateway", "8106": "Guide Quest Alpha"}
    tm_en |= {"8107": "Guide Quest Beta", "9001": "Shared Easter Egg Alpha"}
    tm_en |= {"9002": "Shared Easter Egg Beta", "9003": "Activity Exclusive Line"}
    tm_en |= {"9004": "Shared Branch Start", "9005": "Option One", "9006": "Branch One Reply"}
    tm_en |= {"9007": "Option Two Loop", "9008": "Merge Ending", "9009": "Embedded Scene One A"}
    tm_en |= {"9010": "Embedded Scene One B", "9011": "Embedded Scene Two Solo"}
    tm_en["9012"] = "Dual Activity Shared Line"
    prev = dl.build_dialogue_baseline(_raw_snapshot("7.1"), has_text_key=lambda _k: True)
    tkeys = [str(k) for k in range(9001, 9013)]
    return fx.shared_fixture_dir(
        tmp_path_factory,
        "repeated_and_dag_bundle",
        lambda d: fx.build_dialogue_test_bundle(
            raw, tm_chs=tm_chs, tm_en=tm_en, text_keys=tkeys, out_dir=d, previous_baseline=prev
        ),
    )


def test_dialogue_repeated_owners_missing_locale_titles_and_quest_dialog_split(
    _repeated_owners_dialogue_bundle: Path,
) -> None:
    with q.BundleSearcher(_repeated_owners_dialogue_bundle, manifest_sha256=None) as searcher:
        dialogue = searcher.dialogue
        q30 = dialogue.get_collection("quest:30", locale="EN")
        assert (q30.collection.line_count, q30.collection.conversation_count) == (0, 0)
        act = dialogue.get_collection("activity_talk:50", locale="EN")
        assert (act.collection.conversation_count, act.collection.line_count) == (1, 1)
        assert {x.name: x.line_count for x in act.speakers} == {"Mualani": 1}
        act_c = dialogue.get_collection_content("activity_talk:50", locale="EN")
        assert isinstance(act_c, q.FlatCollectionContent)
        assert {c.talk_id for c in act_c.conversations} == {200}
        for name, cnt in (("Kachina", 7), ("Mualani", 4)):
            spk = next(
                x for x in dialogue.autocomplete_speakers(name, locale="EN") if x.name == name
            )
            assert spk.line_count == cnt
        q10_meta = dialogue.get_collection("quest:10", locale="EN")
        assert q10_meta.collection.title == ""
        assert [(a.activity_id, a.title) for a in q10_meta.activities] == [(50, "Chromatic Traces")]
        q10_chs = dialogue.get_collection("quest:10", locale="CHS")
        assert q10_chs.collection.title == "(test)彩蛋对话$HIDDEN"
        q10_c = dialogue.get_collection_content("quest:10", locale="EN")
        assert isinstance(q10_c, q.QuestCollectionContent)
        talk_100 = next(c for c in q10_c.unattached_conversations if c.talk_id == 100)
        conv_resp = dialogue.get_conversation(talk_100.conversation_key, locale="EN")
        assert conv_resp.collection_title == ""
        tag_en = dialogue.get_quest_tag("TAG_FALLBACK", locale="EN").quests[0]
        assert tag_en.title == ""
        tag_chs = dialogue.get_quest_tag("TAG_FALLBACK", locale="CHS").quests[0]
        assert tag_chs.title == "(test)彩蛋对话$HIDDEN"
        quest_dialogs = [
            c for c in q10_c.unattached_conversations if c.source_kind == "quest_dialog"
        ]
        assert [[ln.dialog_node_id for ln in c.lines] for c in quest_dialogs] == [
            [5001, 5003],
            [5010],
        ]
        act_resp = dialogue.get_activity(50, locale="EN")
        assert act_resp.direct_talks is not None
        assert (act_resp.direct_talks.collection_id, act_resp.direct_talks.line_count) == (
            "activity_talk:50",
            1,
        )
        assert [(qrow.collection_id, qrow.line_count) for qrow in act_resp.quests] == [
            ("quest:10", 5)
        ]
        entries = dialogue.changelog(locale="EN").entries
        assert "quest:30" not in {it.collection.collection_id for it in entries}
        q10_cl = next(it for it in entries if it.collection.collection_id == "quest:10")
        assert q10_cl.collection.title == "" and q10_cl.is_new_collection is True
        assert q10_cl.new_line_count == sum(x.line_count for x in q10_cl.added_speakers) == 5


def test_dialogue_repeated_owners_search_scopes_and_branch_depth(
    _repeated_owners_dialogue_bundle: Path,
) -> None:
    with q.BundleSearcher(_repeated_owners_dialogue_bundle, manifest_sha256=None) as searcher:
        fq_shared = q.FuzzyQuery(text="Shared Easter Egg Alpha")
        ch = _search_en(searcher, query=fq_shared, collection_id="quest:10")
        ref = ch.hits[0].keys[0].dialogue_refs[0]
        assert len(ch.hits) == 1 and (ref.collection_id, ref.activity_id) == (
            "quest:10",
            50,
        )
        assert ref.collection_title == ""
        fq_exclusive = q.FuzzyQuery(text="Activity Exclusive Line")
        act_hit = _search_en(searcher, query=fq_exclusive, collection_id="activity_talk:50")
        act_ref = act_hit.hits[0].keys[0].dialogue_refs[0]
        assert (act_ref.collection_id, act_ref.activity_id, act_ref.collection_title) == (
            "activity_talk:50",
            50,
            "Chromatic Traces",
        )
        fq_dual = q.FuzzyQuery(text="Dual Activity Shared Line")
        ah = _search_en(searcher, query=fq_dual, activity_id=51)
        assert len(ah.hits) == 1
        assert [r.collection_id for r in ah.hits[0].keys[0].dialogue_refs] == ["quest:11"]
        assert _search_en(searcher, speaker_name="Mualani", activity_id=51).total == 1
        assert _search_en(searcher, query=fq_dual, activity_id=52).total == 0
        assert (
            _search_en(searcher, speaker_name="Mualani", collection_id="activity_talk:50").total
            == 1
        )
        hits = _search_en(searcher, ref_kinds=["dialogue"]).hits
        k9004 = next(k for h in hits for k in h.keys if k.text_key == "9004")
        assert [r.collection_id for r in k9004.dialogue_refs] == ["quest:20", "talk_type:NARRATOR"]
        assert k9004.dialogue_refs[0].chapter_id == 200
        q20_c = searcher.dialogue.get_collection_content("quest:20", locale="EN")
        assert isinstance(q20_c, q.QuestCollectionContent)
        dag = q20_c.unattached_conversations[0]
        got_dag = [(ln.dialog_node_id, ln.branch_depth, ln.back_edge_ids) for ln in dag.lines]
        expected_dag = [
            (3001, 0, []),
            (3002, 1, []),
            (3004, 1, []),
            (3003, 1, [3001]),
            (3005, 0, []),
        ]
        assert got_dag == expected_dag


def test_dialogue_two_phase_extract_and_assemble_parity(
    synthetic_workspace: fx.SyntheticWorkspace,
) -> None:
    ws, subs, schemas = (
        synthetic_workspace,
        fx.default_substitutions(),
        synthetic_workspace.schemas_dir,
    )
    doc_ids = {str(k): k for k in range(101_401, 101_421)}
    with load_timeline(ws.sources_rel_only_path, registry_path=ws.registry_path) as tl:
        enc = msgspec.msgpack.encode
        run = partial(dp.run_dialogue_pipeline, tl, schemas=schemas, substitutions=subs)
        ext = partial(dp.extract_dialogue_stage, tl, schemas=schemas, substitutions=subs)
        doc_map: dict[Locale, dict[str, int]] = {"CHS": doc_ids, "EN": doc_ids}
        asm = partial(
            dp.assemble_dialogue_stage, substitutions=subs, latest_rel_textmap_doc_ids=doc_map
        )
        oracle = run(doc_id_by_key_chs=doc_ids, doc_id_by_key_en=doc_ids)
        oracle_bytes = enc(oracle)
        assert enc(asm(ext(preassemble=False))) == oracle_bytes
        state_pre = ext(preassemble=True)
        assert state_pre.prebuilt_result is not None and enc(asm(state_pre)) == oracle_bytes
        latest_spec = dp.snapshot_to_dialogue_spec(tl.latest_rel)
        prev_spec = dp.snapshot_to_dialogue_spec(tl.previous_rel) if tl.previous_rel else None
        assert latest_spec is not None and prev_spec is not None
        assert latest_spec.reader_kind == "git"
        dir_spec = dp.snapshot_to_dialogue_spec(tl.rel_snapshots[0])
        assert dir_spec is not None and dir_spec.reader_kind == "directory"
        state_from_specs = dp.extract_dialogue_stage_from_specs(
            latest_spec, prev_spec, schemas=schemas, substitutions=subs, preassemble=True
        )
        assert enc(asm(state_from_specs)) == oracle_bytes
        sub_ids = {k: v for k, v in doc_ids.items() if k != str(fx.TM_DL_AQ_1)}
        exp_sub = run(doc_id_by_key_chs=sub_ids, doc_id_by_key_en=sub_ids)
        assert enc(
            asm(state_pre, latest_rel_textmap_doc_ids={"CHS": sub_ids, "EN": sub_ids})
        ) == enc(exp_sub)


def test_dialogue_blob_cache_and_typed_decoder_fallback(
    synthetic_workspace: fx.SyntheticWorkspace, tmp_path: Path
) -> None:
    ws, ext = synthetic_workspace, extract_raw_dialogue_snapshot
    with load_timeline(ws.sources_rel_only_path, registry_path=ws.registry_path) as tl:
        latest, prev = tl.latest_rel, tl.previous_rel
        assert prev is not None
        latest_fm = resolve_field_mapping(ws.schemas_dir, latest.version)
        prev_fm = resolve_field_mapping(ws.schemas_dir, prev.version)
        cache = DialogueBlobCache()
        lr, ld = latest.primary_reader, latest.open_dialogue_reader()
        r1 = ext(lr, ld, latest_fm, version_label=latest.version.label, blob_cache=cache)
        r2 = ext(lr, ld, latest_fm, version_label=latest.version.label, blob_cache=cache)
        assert r1 == r2 and cache.ordinary_talks
        pr, pd = prev.primary_reader, prev.open_dialogue_reader()
        rp = ext(
            pr,
            pd,
            prev_fm,
            version_label=prev.version.label,
            include_speaker_tables=False,
            blob_cache=cache,
        )
        assert rp.ordinary_talks
        fields = latest_fm.get_fields(BINOUTPUT_TALK_GROUP)
        talk_dir = tmp_path / "BinOutput" / "Talk" / "Npc"
        talk_dir.mkdir(parents=True)
        role = {
            fields["dialogList.talkRole.type"]: spk_mod.TALK_ROLE_NPC,
            fields["dialogList.talkRole.id"]: 1005,
        }
        node: dict[str, object] = {
            fields["dialogList.id"]: 9999901,
            fields["dialogList.talkRole"]: role,
            fields["dialogList.nextDialogs"]: ["bad", 9999902],
            fields["dialogList.talkContentTextMapHash"]: 101401,
        }
        doc: dict[str, object] = {
            fields["talkId"]: 99999,
            fields["type"]: "FREE",
            fields["dialogList"]: [node],
        }
        (talk_dir / "99999.json").write_text(json.dumps(doc), encoding="utf-8")
        dir_reader = DirectorySnapshotReader(tmp_path, tree_paths=DIALOGUE_TREE_PATHS)
        fallback = ext(
            dir_reader, dir_reader, latest_fm, version_label="7.2", include_speaker_tables=False
        )
        assert len(fallback.ordinary_talks) == 1 and fallback.ordinary_talks[0].talk_id == 99999
        assert fallback.ordinary_talks[0].dialog_list[0].next_dialogs == (9999902,)


def test_dialogue_codex_quest_linking_pool_exclusion_and_baseline_stability(
    tmp_path: Path,
) -> None:
    paimon = {"talk_role_type": "TALK_ROLE_NPC", "talk_role_id": "1005"}
    paimon_ov = {**paimon, "role_name_hash": 8002, "title_hash": 8003}
    gd_nodes = [
        _dialog_node(3510001, 9001, (3510007,), **paimon_ov),
        _dialog_node(3510007, 9002, (3510008,), **paimon),
        _dialog_node(3510008, 9003, (), **paimon),
        _dialog_node(600999, 9004, (), **paimon),
    ]
    narrator_talk = _raw_talk(
        77001,
        "Npc/77001.json",
        [_dialog_node(7700101, 9005, (), **paimon)],
        talk_type="NARRATOR",
    )
    extra_talk = _raw_talk(
        77002,
        "Quest/77002.json",
        [_dialog_node(7700201, 9009, (), **paimon)],
        talk_type="QUEST",
    )
    reminders = [
        {"id": 8801, "next_reminder_id": 8802, "speaker_hash": 8001, "content_hash": 9006},
        {"id": 8802, "speaker_hash": 8001, "content_hash": 9007},
        {"id": 8899, "speaker_hash": 8001, "content_hash": 9008},
    ]
    chapters = {1001: {"id": 1001, "style": "CHAPTER_STYLE_TYPE_AQ", "title_hash": 8100}}
    quests = {
        351: _raw_quest(351, None, title_hash=8101),
        352: _raw_quest(352, "AQ", chapter_id=1001, title_hash=8102),
    }
    quest_codex = [
        {"chapter_id": 1001, "quest_id": 351, "sort_order": 1},
        {"chapter_id": 1001, "quest_id": 352, "sort_order": 2},
    ]
    q351_bin = {
        "id": 351,
        "subquests": [
            {"sub_id": 35101, "order": 1, "desc_hash": 8110},
            {"sub_id": 35102, "order": 2, "desc_hash": 8111},
        ],
        "talks": [],
    }
    codex_q351 = {
        "quest_id": 351,
        "subquests": [
            {
                "title_hash": 8111,
                "items": [
                    {
                        "item_id": 1,
                        "item_type": "SingleDialog",
                        "next_item_ids": [2],
                        "dialogs": [{"sound_id": 3510001, "text_hash": 9001}],
                    },
                    {
                        "item_id": 2,
                        "item_type": "SingleDialog",
                        "next_item_ids": [3],
                        "dialogs": [{"sound_id": 3510007, "text_hash": 9002}],
                    },
                    {
                        "item_id": 3,
                        "item_type": "SingleDialog",
                        "next_item_ids": [4],
                        "dialogs": [{"sound_id": 3510008, "text_hash": 9003}],
                    },
                    {
                        "item_id": 4,
                        "item_type": "SingleDialog",
                        "next_item_ids": [5],
                        "dialogs": [{"sound_id": 7700101, "text_hash": 9005}],
                    },
                    {
                        "item_id": 5,
                        "item_type": "SingleDialog",
                        "next_item_ids": [6],
                        "dialogs": [{"sound_id": 8801, "is_reminder": True, "text_hash": 9006}],
                    },
                    {
                        "item_id": 6,
                        "item_type": "SingleDialog",
                        "dialogs": [{"sound_id": 8802, "is_reminder": True, "text_hash": 9007}],
                    },
                ],
            }
        ],
    }
    npcs = {1005: {"id": 1005, "name_hash": 8001}}
    raw_prev = _raw_snapshot(
        "7.1",
        npcs=npcs,
        chapters=chapters,
        quests=quests,
        quest_codex=quest_codex,
        ordinary_talks=[narrator_talk],
        quest_binoutputs={351: q351_bin},
        codex_quests={351: codex_q351},
        global_dialog_nodes=gd_nodes,
        reminders=reminders,
    )
    q351_bin_cur = {
        **q351_bin,
        "talks": [{"talk_id": 77002, "init_dialog": 7700201}],
    }
    raw_cur = _raw_snapshot(
        "7.2",
        npcs=npcs,
        chapters=chapters,
        quests=quests,
        quest_codex=quest_codex,
        ordinary_talks=[narrator_talk, extra_talk],
        quest_binoutputs={351: q351_bin_cur},
        codex_quests={351: codex_q351},
        global_dialog_nodes=gd_nodes,
        reminders=reminders,
    )
    tm_chs = {
        "8001": "派蒙",
        "8002": "神秘向导",
        "8003": "应急食品",
        "8100": "捕风的异乡人",
        "8101": "流浪者的足迹",
        "8102": "鸟瞰风物",
        "8110": "跟随派蒙",
        "8111": "爬上岩台",
        "9001": "没路走咯",
        "9002": "攀爬会消耗体力",
        "9003": "出发吧",
        "9004": "留在全局池",
        "9005": "旁白引导",
        "9006": "提示第一句",
        "9007": "提示第二句",
        "9008": "留在提示池",
        "9009": "新增任务对话",
    }
    tm_en = {
        "8001": "Paimon",
        "8002": "Mysterious Guide",
        "8003": "Emergency Food",
        "8100": "The Outlander Who Caught the Wind",
        "8101": "Outlander Steps",
        "8102": "Bird's Eye View",
        "8110": "Follow Paimon",
        "8111": "Climb the Rock",
        "9001": "No path ahead",
        "9002": "Climbing costs stamina",
        "9003": "Let us go",
        "9004": "Unclaimed global",
        "9005": "Narrator line",
        "9006": "Reminder one",
        "9007": "Reminder two",
        "9008": "Unclaimed reminder",
        "9009": "Added quest talk",
    }
    prev_baseline = dl.build_dialogue_baseline(raw_prev, has_text_key=lambda _k: True)
    tkeys = [str(k) for k in range(9001, 9010)]
    out_dir = fx.build_dialogue_test_bundle(
        raw_cur,
        tm_chs=tm_chs,
        tm_en=tm_en,
        text_keys=tkeys,
        out_dir=tmp_path / "codex_q351_bundle",
        previous_baseline=prev_baseline,
    )
    with q.BundleSearcher(out_dir, manifest_sha256=None) as searcher:
        dialogue = searcher.dialogue
        chap = dialogue.get_chapter(1001, locale="CHS")
        assert [qrow.quest_id for qrow in chap.quests] == [351, 352]
        q351_meta = dialogue.get_collection("quest:351", locale="EN")
        assert q351_meta.collection.quest_family == "AQ"
        assert q351_meta.chapter is not None
        assert (q351_meta.chapter.chapter_id, q351_meta.chapter.seq_idx) == (1001, 0)
        assert (q351_meta.chapter.prev_quest_id, q351_meta.chapter.next_quest_id) == (None, 352)
        q351_c = dialogue.get_collection_content("quest:351", locale="EN")
        assert isinstance(q351_c, q.QuestCollectionContent)
        sub35102 = next(sq for sq in q351_c.subquests if sq.subquest_id == 35102)
        assert [c.source_kind for c in sub35102.conversations] == [
            "global_dialog",
            "talk",
            "reminder",
        ]
        gd_lines = sub35102.conversations[0].lines
        assert [ln.dialog_node_id for ln in gd_lines] == [3510001, 3510007, 3510008]
        assert (
            gd_lines[0].speaker_name,
            gd_lines[0].override_speaker_name,
            gd_lines[0].title_speaker_name,
        ) == ("Paimon", "Mysterious Guide", "Emergency Food")
        assert [ln.dialog_node_id for ln in sub35102.conversations[2].lines] == [8801, 8802]
        gd_pool = dialogue.get_pool_page("global_dialog", locale="EN")
        assert [[ln.dialog_node_id for ln in c.lines] for c in gd_pool.conversations] == [[600999]]
        rem_pool = dialogue.get_pool_page("reminder", locale="EN")
        assert [[ln.dialog_node_id for ln in c.lines] for c in rem_pool.conversations] == [[8899]]
        assert "talk_type:NARRATOR" not in {c.collection_id for c in dialogue.list_collections()}
        cl = dialogue.changelog(locale="EN")
        assert len(cl.entries) == 1
        assert isinstance(cl.entries[0], q.DialogueChangelogEntry)
        assert (
            cl.entries[0].collection.collection_id,
            cl.entries[0].collection.chapter_id,
            cl.entries[0].is_bounded,
            cl.entries[0].is_new_collection,
            cl.entries[0].new_line_count,
        ) == ("quest:351", 1001, True, False, 1)


def test_dialogue_codex_quest_dialog_attribution_and_duplicate_talk_suppression() -> None:
    quests = {10: _raw_quest(10, "AQ", title_hash=8000)}
    quest_bins = {
        10: {
            "id": 10,
            "subquests": [{"sub_id": 1001, "order": 1, "desc_hash": 8001}],
            "talks": [{"talk_id": 100, "init_dialog": 10001}],
            "dialog_list": [_dialog_node(20001, 9002)],
        }
    }
    talks = [
        _raw_talk(100, "Quest/100.json", [_dialog_node(10001, 9001)]),
        _raw_talk(101, "FreeGroup/101.json", [_dialog_node(10001, 9001)], talk_type="FREE"),
        _raw_talk(102, "FreeGroup/102.json", [_dialog_node(20001, 9002)], talk_type="FREE"),
        _raw_talk(201, "Npc/201.json", [_dialog_node(30001, 9003)], talk_type="FREE"),
        _raw_talk(202, "Npc/202.json", [_dialog_node(30001, 9003)], talk_type="FREE"),
    ]
    codex_q10 = {
        "quest_id": 10,
        "subquests": [
            {
                "title_hash": 8001,
                "items": [
                    {
                        "item_id": 1,
                        "item_type": "SingleDialog",
                        "next_item_ids": [2],
                        "dialogs": [{"sound_id": 10001, "text_hash": 9001}],
                    },
                    {
                        "item_id": 2,
                        "item_type": "SingleDialog",
                        "next_item_ids": [3],
                        "dialogs": [{"sound_id": 20001, "text_hash": 9002}],
                    },
                    {
                        "item_id": 3,
                        "item_type": "SingleDialog",
                        "dialogs": [{"sound_id": 30001, "text_hash": 9003}],
                    },
                ],
            }
        ],
    }
    raw = _raw_snapshot(
        quests=quests,
        ordinary_talks=talks,
        quest_binoutputs=quest_bins,
        codex_quests={10: codex_q10},
    )
    textmap = {str(k): f"t{k}" for k in (8000, 8001, 9001, 9002, 9003)}
    built = _assemble_snapshot(raw, (9001, 9002, 9003), textmap)
    q10_convs = [c for c in built.conversations if c.collection_id == "quest:10"]
    assert [(c.source_kind, c.talk_id, c.subquest_id, c.link_source) for c in q10_convs] == [
        ("talk", 100, 1001, "quest_talk"),
        ("quest_dialog", None, 1001, "quest_dialog"),
        ("talk", 201, 1001, "codex_quest"),
    ]
    narrator_tids = {
        c.talk_id for c in built.conversations if c.collection_id == "talk_type:NARRATOR"
    }
    other_tids = {c.talk_id for c in built.conversations if c.collection_id == "talk_type:OTHER"}
    assert narrator_tids == {101, 102}
    assert other_tids == {202}


def test_dialogue_cutscene_subtitles_and_empty_quest_orphan_chapter(tmp_path: Path) -> None:
    v72 = encode_version("7.2")
    chapters = {
        1003: {"id": 1003, "style": "CHAPTER_STYLE_TYPE_AQ", "title_hash": 8200, "num_hash": 8201},
        9999: {"id": 9999, "style": "CHAPTER_STYLE_TYPE_AQ", "title_hash": 8202},
    }
    activities = {5001: {"activity_id": 5001, "name_hash": 8205}}
    quests = {
        394: _raw_quest(394, None, chapter_id=1003, activity_id=5001, title_hash=8210),
        395: _raw_quest(395, None, chapter_id=1003, title_hash=8211),
    }
    quest_bins: dict[int, object] = {
        394: {
            "id": 394,
            "subquests": [
                {
                    "sub_id": 39400,
                    "order": 0,
                    "desc_hash": 8219,
                    "finish_conds": [{"type": "QUEST_CONTENT_FINISH_PLOT", "param": [39400]}],
                },
                {
                    "sub_id": 39401,
                    "order": 1,
                    "desc_hash": 8220,
                    "finish_conds": [{"type": "QUEST_CONTENT_FINISH_PLOT", "param": [39401]}],
                },
            ],
            "talks": [],
        }
    }
    cutscene_subtitles = {
        39400: {
            "cutscene_id": 39400,
            "subtitle_keys": ["Cs_MDAQ071_EmptySrt"],
        },
        39401: {
            "cutscene_id": 39401,
            "subtitle_keys": ["Cs_MDAQ071_Davalin_Boy", "Cs_MDAQ071_Davalin_Girl"],
        },
        39402: {
            "cutscene_id": 39402,
            "subtitle_keys": ["Cs_MDAQ071_Epilogue"],
        },
    }
    raw = _raw_snapshot(
        chapters=chapters,
        activities=activities,
        quests=quests,
        quest_binoutputs=quest_bins,
        cutscene_subtitles=cutscene_subtitles,
    )
    tm_chs = {
        "8200": "巨龙与自由之歌",
        "8201": "序章 第三幕",
        "8202": "空章节",
        "8205": "风龙活动",
        "8210": "终幕",
        "8211": "无台词后续",
        "8219": "空白过渡动画",
        "8220": "观看过场动画",
    }
    tm_en = {
        "8200": "Song of the Dragon and Freedom",
        "8201": "Prologue: Act III",
        "8202": "Orphan Chapter",
        "8205": "Stormterror Event",
        "8210": "Finale",
        "8211": "Silent Epilogue",
        "8219": "Silent Cutscene",
        "8220": "Watch Cutscene",
    }
    dtexts: list[bm.DistinctTextRow] = []
    trecords: list[bm.TextRecordRow] = []
    sub_ids_chs: dict[str, int] = {}
    sub_ids_en: dict[str, int] = {}
    sub_entries: tuple[tuple[str, str, str | None], ...] = (
        ("Cs_MDAQ071_Davalin_Boy", "特瓦林飞向天空（空）", "Dvalin soars skyward (Boy)"),
        ("Cs_MDAQ071_Davalin_Girl", "特瓦林飞向天空（荧）", "Dvalin soars skyward (Girl)"),
        ("Cs_MDAQ071_Epilogue", "风停了", None),
    )
    next_did = 1
    for skey, s_chs, s_en in sub_entries:
        for loc, body, id_map in (("CHS", s_chs, sub_ids_chs), ("EN", s_en, sub_ids_en)):
            if body is None:
                continue
            did, next_did = next_did, next_did + 1
            id_map[skey] = did
            dtexts.append(
                bm.DistinctTextRow(
                    doc_id=did,
                    locale=loc,
                    text_source="Subtitle",
                    text=body,
                    value_first_seen_code=v72,
                    in_latest_rel=True,
                    in_latest_beta=False,
                    has_rel=True,
                )
            )
            trecords.append(
                bm.TextRecordRow(
                    doc_id=did,
                    locale=loc,
                    text_source="Subtitle",
                    text_key=skey,
                    pair_first_seen_code=v72,
                    spans_rel="7.2",
                    spans_all="7.2",
                    in_latest_rel=True,
                    in_latest_beta=False,
                    has_rel=True,
                )
            )
    built = build_dialogue_snapshot(
        raw,
        doc_id_by_key_chs={},
        doc_id_by_key_en={},
        subtitle_doc_id_by_key_chs=sub_ids_chs,
        subtitle_doc_id_by_key_en=sub_ids_en,
        raw_textmap_chs=tm_chs,
        raw_textmap_en=tm_en,
        substitutions=fx.default_substitutions(),
    )
    pre = build_preassembled_dialogue_snapshot(
        raw,
        valid_text_hashes=frozenset(),
        valid_subtitle_keys=frozenset(
            k for cs in raw.cutscene_subtitles.values() for k in cs.subtitle_keys
        ),
        raw_textmap_chs=tm_chs,
        raw_textmap_en=tm_en,
        substitutions=fx.default_substitutions(),
    )
    patched = patch_preassembled_dialogue_result(
        pre,
        missing_keys=(),
        doc_id_by_key_chs={},
        doc_id_by_key_en={},
        subtitle_doc_id_by_key_chs=sub_ids_chs,
        subtitle_doc_id_by_key_en=sub_ids_en,
    )
    assert patched is not None and patched.quest_subtitles == built.quest_subtitles
    assert [s.seq_idx for s in patched.quest_subtitles] == [0, 1, 2]
    ver = bm.VersionRow(
        code=v72,
        label="7.2",
        channel="REL",
        seq_idx=0,
        has_textmap=True,
        has_readable=False,
        has_subtitle=True,
    )
    text_res = fx.make_text_pipeline_result(
        versions=[ver], distinct_texts=dtexts, text_records=trecords, latest_rel_code=v72
    )
    out_dir = tmp_path / "subtitle_bundle"
    build_bundle_from_pipeline_result(
        text_res, out_dir, dialogue=patched, heap_size=15_000_000, num_threads=1
    )
    with q.BundleSearcher(out_dir, manifest_sha256=None) as searcher:
        dialogue = searcher.dialogue
        assert [ch.chapter_id for ch in dialogue.list_chapters(locale="EN")] == [1003]
        assert [
            ch.chapter_id
            for ch in dialogue.list_chapters(
                locale="EN", chapter_style="CHAPTER_STYLE_TYPE_AQ", quest_family="AQ"
            )
        ] == [1003]
        assert dialogue.list_chapters(locale="EN", chapter_style="CHAPTER_STYLE_TYPE_LQ") == []
        chap = dialogue.get_chapter(1003, locale="EN")
        assert [(qrow.quest_id, qrow.line_count, qrow.subtitle_count) for qrow in chap.quests] == [
            (394, 0, 3),
            (395, 0, 0),
        ]
        q394_meta = dialogue.get_collection("quest:394", locale="EN")
        assert (q394_meta.collection.quest_family, q394_meta.subtitle_count) == ("AQ", 3)
        q394_c = dialogue.get_collection_content("quest:394", locale="EN")
        assert isinstance(q394_c, q.QuestCollectionContent)
        sq39401 = next(sq for sq in q394_c.subquests if sq.subquest_id == 39401)
        assert [s.text_key for s in sq39401.subtitles] == [
            "Cs_MDAQ071_Davalin_Boy",
            "Cs_MDAQ071_Davalin_Girl",
        ]
        assert [(s.text_key, s.doc_id, s.text) for s in q394_c.unattached_subtitles] == [
            ("Cs_MDAQ071_Epilogue", None, "")
        ]
        q395_c = dialogue.get_collection_content("quest:395", locale="EN")
        assert isinstance(q395_c, q.QuestCollectionContent)
        assert q395_c.subquests == [] and q395_c.unattached_conversations == []
        by_ch = _search_en(searcher, query=q.FuzzyQuery(text="Dvalin"), chapter_id=1003)
        assert by_ch.total == 2
        ref0 = by_ch.hits[0].keys[0].dialogue_refs[0]
        assert (
            ref0.source_kind,
            ref0.collection_id,
            ref0.chapter_id,
            ref0.chapter_num,
            ref0.chapter_title,
            ref0.activity_id,
            ref0.jump_kind,
        ) == (
            "subtitle",
            "quest:394",
            1003,
            "Prologue: Act III",
            "Song of the Dragon and Freedom",
            5001,
            "collection",
        )
        browse_ch = _search_en(searcher, chapter_id=1003)
        assert browse_ch.total == 2
        browse_act = _search_en(searcher, activity_id=5001)
        assert browse_act.total == 2
        by_act_chs = searcher.text.search(
            q.SearchRequest(query=q.FuzzyQuery(text="风停了"), locale="CHS", activity_id=5001)
        )
        assert by_act_chs.total == 1 and by_act_chs.hits[0].text_source == "Subtitle"
        dk_sub = searcher.text.doc_keys(
            q.DocKeysRequest(doc_id=by_ch.hits[0].doc_id, locale="EN", activity_id=5001)
        )
        assert dk_sub.total == 1 and dk_sub.keys[0].dialogue_refs[0].source_kind == "subtitle"
        assert _search_en(searcher, speaker_name="Paimon").total == 0
        by_coll_chs = searcher.text.search(
            q.SearchRequest(
                query=q.FuzzyQuery(text="风停了"), locale="CHS", collection_id="quest:394"
            )
        )
        assert by_coll_chs.total == 1 and by_coll_chs.hits[0].text_source == "Subtitle"


def test_dialogue_reading_endpoints_secondary_locale(
    compiled_bundle_rel_beta: _Bundle,
) -> None:
    aq_id = f"quest:{fx.MQ_AQ_START}"
    anec_id = f"anecdote:{fx.ANECDOTE_NEW_ID}"
    act_id = f"activity_talk:{fx.ACTIVITY_ID}"
    with q.BundleSearcher(compiled_bundle_rel_beta[0], manifest_sha256=None) as searcher:
        dialogue = searcher.dialogue
        for primary, expected_sec in (("CHS", "EN"), ("EN", "CHS")):
            base_quest = dialogue.get_collection_content(aq_id, locale=primary)
            other_quest = dialogue.get_collection_content(aq_id, locale=expected_sec)
            dual_quest = dialogue.get_collection_content(
                aq_id, locale=primary, secondary_locale=expected_sec
            )
            assert isinstance(base_quest, q.QuestCollectionContent)
            assert isinstance(other_quest, q.QuestCollectionContent)
            assert isinstance(dual_quest, q.QuestCollectionContent)
            assert base_quest.secondary_locale is None
            assert dual_quest.secondary_locale == expected_sec
            assert all(
                sq.secondary is None
                and all(sub.secondary is None for sub in sq.subtitles)
                and all(ln.secondary is None for conv in sq.conversations for ln in conv.lines)
                for sq in base_quest.subquests
            )
            for dual_sq, other_sq in zip(dual_quest.subquests, other_quest.subquests, strict=True):
                assert dual_sq.secondary == q.SubquestSecondary(
                    desc=other_sq.desc, step_desc=other_sq.step_desc
                )
                for dual_sub, other_sub in zip(dual_sq.subtitles, other_sq.subtitles, strict=True):
                    assert dual_sub.secondary == q.SubtitleSecondary(
                        doc_id=other_sub.doc_id,
                        text=other_sub.text,
                    )
                for dual_conv, other_conv in zip(
                    dual_sq.conversations, other_sq.conversations, strict=True
                ):
                    for dual_ln, other_ln in zip(dual_conv.lines, other_conv.lines, strict=True):
                        assert dual_ln.secondary == q.DialogueLineSecondary(
                            doc_id=other_ln.doc_id,
                            text=other_ln.text,
                            rubies=other_ln.rubies,
                            speaker_name=other_ln.speaker_name,
                            override_speaker_name=other_ln.override_speaker_name,
                            title_speaker_name=other_ln.title_speaker_name,
                        )

            base_flat = dialogue.get_collection_content(anec_id, locale=primary)
            other_flat = dialogue.get_collection_content(anec_id, locale=expected_sec)
            dual_flat = dialogue.get_collection_content(
                anec_id, locale=primary, secondary_locale=expected_sec
            )
            assert isinstance(base_flat, q.FlatCollectionContent)
            assert isinstance(other_flat, q.FlatCollectionContent)
            assert isinstance(dual_flat, q.FlatCollectionContent)
            assert base_flat.secondary_locale is None
            assert dual_flat.secondary_locale == expected_sec
            assert all(
                ln.secondary is None for conv in base_flat.conversations for ln in conv.lines
            )
            assert dual_flat.conversations[0].lines[0].secondary == q.DialogueLineSecondary(
                doc_id=other_flat.conversations[0].lines[0].doc_id,
                text=other_flat.conversations[0].lines[0].text,
                rubies=other_flat.conversations[0].lines[0].rubies,
                speaker_name=other_flat.conversations[0].lines[0].speaker_name,
                override_speaker_name=other_flat.conversations[0].lines[0].override_speaker_name,
                title_speaker_name=other_flat.conversations[0].lines[0].title_speaker_name,
            )

            base_page = dialogue.get_pool_page("global_dialog", locale=primary, limit=1)
            other_page = dialogue.get_pool_page("global_dialog", locale=expected_sec, limit=1)
            dual_page = dialogue.get_pool_page(
                "global_dialog", locale=primary, limit=1, secondary_locale=expected_sec
            )
            empty_dual_page = dialogue.get_pool_page(
                "global_dialog", locale=primary, limit=0, secondary_locale=expected_sec
            )
            assert base_page.secondary_locale is None and base_page.total_conversations == 2
            assert all(
                ln.secondary is None for conv in base_page.conversations for ln in conv.lines
            )
            assert dual_page.secondary_locale == expected_sec
            assert dual_page.total_conversations == 2
            assert empty_dual_page.secondary_locale == expected_sec
            assert empty_dual_page.conversations == []
            assert dual_page.conversations[0].lines[0].secondary is not None
            assert (
                dual_page.conversations[0].lines[0].secondary.text
                == other_page.conversations[0].lines[0].text
            )

            base_win = dialogue.get_pool_window("global_dialog", 60003, radius=0, locale=primary)
            other_win = dialogue.get_pool_window(
                "global_dialog", 60003, radius=0, locale=expected_sec
            )
            dual_win = dialogue.get_pool_window(
                "global_dialog", 60003, radius=0, locale=primary, secondary_locale=expected_sec
            )
            assert base_win.secondary_locale is None and base_win.total_conversations == 2
            assert all(ln.secondary is None for conv in base_win.conversations for ln in conv.lines)
            assert dual_win.secondary_locale == expected_sec
            assert dual_win.total_conversations == 2
            assert dual_win.conversations[0].lines[0].secondary is not None
            assert (
                dual_win.conversations[0].lines[0].secondary.text
                == other_win.conversations[0].lines[0].text
            )

            quest_conv_key = base_quest.subquests[0].conversations[0].conversation_key
            base_conv = dialogue.get_conversation(quest_conv_key, locale=primary)
            other_conv = dialogue.get_conversation(quest_conv_key, locale=expected_sec)
            dual_conv = dialogue.get_conversation(
                quest_conv_key, locale=primary, secondary_locale=expected_sec
            )
            assert base_conv.secondary_locale is None and base_conv.secondary is None
            assert all(ln.secondary is None for ln in base_conv.conversation.lines)
            assert dual_conv.secondary_locale == expected_sec
            assert dual_conv.secondary == q.ConversationContextSecondary(
                collection_title=other_conv.collection_title,
                subquest_desc=other_conv.subquest_desc,
                subquest_step_desc=other_conv.subquest_step_desc,
                chapter_num=other_conv.chapter_num,
                chapter_title=other_conv.chapter_title,
                activity_title=other_conv.activity_title,
            )
            assert dual_conv.conversation.lines[0].secondary is not None
            assert (
                dual_conv.conversation.lines[0].secondary.text
                == other_conv.conversation.lines[0].text
            )

            pool_conv_key = base_win.target_conversation_key
            other_pool_conv = dialogue.get_conversation(pool_conv_key, locale=expected_sec)
            dual_pool_conv = dialogue.get_conversation(
                pool_conv_key, locale=primary, secondary_locale=expected_sec
            )
            assert dual_pool_conv.secondary == q.ConversationContextSecondary(
                collection_title=other_pool_conv.collection_title,
                subquest_desc=None,
                subquest_step_desc=None,
                chapter_num=None,
                chapter_title=None,
                activity_title=None,
            )

            act_content = dialogue.get_collection_content(act_id, locale=primary)
            assert isinstance(act_content, q.FlatCollectionContent)
            act_conv_key = act_content.conversations[0].conversation_key
            other_act_conv = dialogue.get_conversation(act_conv_key, locale=expected_sec)
            dual_act_conv = dialogue.get_conversation(
                act_conv_key, locale=primary, secondary_locale=expected_sec
            )
            assert dual_act_conv.activity_id == fx.ACTIVITY_ID
            assert dual_act_conv.secondary == q.ConversationContextSecondary(
                collection_title=other_act_conv.collection_title,
                subquest_desc=None,
                subquest_step_desc=None,
                chapter_num=None,
                chapter_title=None,
                activity_title=other_act_conv.activity_title,
            )
            for call in (
                lambda p=primary: dialogue.get_collection_content(
                    aq_id, locale=p, secondary_locale=p
                ),
                lambda p=primary: dialogue.get_pool_page(
                    "global_dialog", locale=p, secondary_locale=p
                ),
                lambda p=primary: dialogue.get_pool_window(
                    "global_dialog", 60003, radius=0, locale=p, secondary_locale=p
                ),
                lambda p=primary, ck=quest_conv_key: dialogue.get_conversation(
                    ck, locale=p, secondary_locale=p
                ),
            ):
                fx.assert_raises(ValueError, call)


def test_dialogue_secondary_missing_text_rubies_and_speaker_dedup(tmp_path: Path) -> None:
    v72 = encode_version("7.2")
    ver = bm.VersionRow(
        code=v72,
        label="7.2",
        channel="REL",
        seq_idx=0,
        has_textmap=True,
        has_readable=False,
        has_subtitle=True,
    )
    en_ruby_json = json.dumps([{"offset": 0, "text": "note", "kind": "S"}])
    chs_ruby_json = json.dumps([{"offset": 0, "text": "注", "kind": "S"}])
    dt_specs: tuple[tuple[int, Locale, str, str, str], ...] = (
        (1, "CHS", "TextMap", "仅有中文文本", ""),
        (2, "CHS", "TextMap", "提瓦特", chs_ruby_json),
        (3, "EN", "TextMap", "Teyvat", en_ruby_json),
        (4, "CHS", "Subtitle", "过场字幕一", ""),
        (5, "CHS", "Subtitle", "过场字幕二", ""),
        (6, "EN", "Subtitle", "Cutscene Two", ""),
    )
    dtexts = [
        msgspec.convert(
            {
                "doc_id": did,
                "locale": loc,
                "text_source": src,
                "text": txt,
                "ruby_json": rj,
                "value_first_seen_code": v72,
                "in_latest_rel": True,
                "in_latest_beta": False,
                "has_rel": True,
            },
            bm.DistinctTextRow,
        )
        for did, loc, src, txt, rj in dt_specs
    ]
    trecords = [
        msgspec.convert(
            {
                "doc_id": did,
                "locale": loc,
                "text_source": src,
                "text_key": f"k{did}",
                "pair_first_seen_code": v72,
                "spans_rel": "7.2",
                "spans_all": "7.2",
                "in_latest_rel": True,
                "in_latest_beta": False,
                "has_rel": True,
            },
            bm.TextRecordRow,
        )
        for did, loc, src, _, _ in dt_specs
    ]
    dialogue = msgspec.convert(
        _DLG_EMPTY
        | {
            "version": "7.2",
            "speakers": [
                {
                    "speaker_id": 1,
                    "name_chs": "安柏",
                    "name_en": "Amber",
                    "line_count": 2,
                },
                {
                    "speaker_id": 2,
                    "name_chs": "侦察骑士安柏",
                    "name_en": "Amber",
                    "line_count": 0,
                    "override_line_count": 1,
                },
                {
                    "speaker_id": 3,
                    "name_chs": "侦察骑士",
                    "name_en": "Outrider",
                    "line_count": 0,
                    "title_line_count": 1,
                },
            ],
            "collections": [
                {
                    "collection_id": "quest:901",
                    "kind": "quest",
                    "quest_family": "WQ",
                    "sort_order": 0,
                    "source_id": 901,
                    "title_chs": "测试任务",
                    "title_en": "Test Quest",
                    "line_count": 2,
                    "conversation_count": 1,
                }
            ],
            "quests": [{"quest_id": 901, "collection_id": "quest:901"}],
            "subquests": [
                {
                    "subquest_id": 90101,
                    "quest_id": 901,
                    "sub_order": 1,
                    "desc_chs": "仅中文目标",
                    "desc_en": "",
                    "step_desc_chs": "步骤",
                    "step_desc_en": "Step",
                }
            ],
            "quest_subtitles": [
                {
                    "quest_id": 901,
                    "subquest_id": 90101,
                    "cutscene_id": 1,
                    "subtitle_key": "SubMissingEn",
                    "seq_idx": 0,
                    "doc_id_chs": 4,
                    "doc_id_en": None,
                },
                {
                    "quest_id": 901,
                    "subquest_id": 90101,
                    "cutscene_id": 2,
                    "subtitle_key": "SubTwo",
                    "seq_idx": 1,
                    "doc_id_chs": 5,
                    "doc_id_en": 6,
                },
            ],
            "conversations": [
                {
                    "conversation_id": 1,
                    "conv_key": "quest:901/talk:1",
                    "collection_id": "quest:901",
                    "subquest_id": 90101,
                    "source_kind": "talk",
                    "talk_id": 1,
                    "seq_idx": 0,
                    "line_count": 2,
                }
            ],
            "dialogue_lines": [
                {
                    "line_id": 1,
                    "conversation_id": 1,
                    "collection_id": "quest:901",
                    "seq_idx": 0,
                    "dialog_node_id": 1001,
                    "text_key": "k1",
                    "doc_id_chs": 1,
                    "doc_id_en": None,
                    "speaker_id": 1,
                },
                {
                    "line_id": 2,
                    "conversation_id": 1,
                    "collection_id": "quest:901",
                    "seq_idx": 1,
                    "dialog_node_id": 1002,
                    "text_key": "k2",
                    "doc_id_chs": 2,
                    "doc_id_en": 3,
                    "speaker_id": 1,
                    "override_speaker_id": 2,
                    "title_speaker_id": 3,
                },
            ],
        },
        dm.DialogueBuildResult,
    )
    text_res = fx.make_text_pipeline_result(
        versions=[ver], distinct_texts=dtexts, text_records=trecords, latest_rel_code=v72
    )
    out_dir = tmp_path / "secondary_edge_bundle"
    build_bundle_from_pipeline_result(
        text_res, out_dir, dialogue=dialogue, heap_size=15_000_000, num_threads=1
    )
    with q.BundleSearcher(out_dir, manifest_sha256=None) as searcher:
        content = searcher.dialogue.get_collection_content(
            "quest:901", locale="CHS", secondary_locale="EN"
        )
        assert isinstance(content, q.QuestCollectionContent)
        assert content.secondary_locale == "EN"
        sq = content.subquests[0]
        assert sq.secondary == q.SubquestSecondary(desc="", step_desc="Step")
        line1, line2 = sq.conversations[0].lines
        assert line1.secondary == q.DialogueLineSecondary(
            doc_id=None,
            text="",
            rubies=[],
            speaker_name="Amber",
            override_speaker_name=None,
            title_speaker_name=None,
        )
        assert (line2.speaker_name, line2.override_speaker_name, line2.title_speaker_name) == (
            "安柏",
            "侦察骑士安柏",
            "侦察骑士",
        )
        assert line2.secondary == q.DialogueLineSecondary(
            doc_id=3,
            text="Teyvat",
            rubies=[q.RubyAnnotation(offset=0, text="note", kind="S")],
            speaker_name="Amber",
            override_speaker_name=None,
            title_speaker_name="Outrider",
        )
        sub1, sub2 = sq.subtitles
        assert sub1.secondary == q.SubtitleSecondary(doc_id=None, text="")
        assert sub2.secondary == q.SubtitleSecondary(doc_id=6, text="Cutscene Two")


def test_dialogue_polish_dag_grouping_tags_and_first_seen(tmp_path: Path) -> None:
    v09 = encode_version("0.9")
    v65 = encode_version("6.5")
    v72 = encode_version("7.2")
    versions = [
        bm.VersionRow(
            code=v09,
            label="0.9",
            channel="REL",
            seq_idx=0,
            has_textmap=True,
            has_readable=False,
            has_subtitle=False,
        ),
        bm.VersionRow(
            code=v65,
            label="6.5",
            channel="REL",
            seq_idx=1,
            has_textmap=True,
            has_readable=False,
            has_subtitle=False,
        ),
        bm.VersionRow(
            code=v72,
            label="7.2",
            channel="REL",
            seq_idx=2,
            has_textmap=True,
            has_readable=False,
            has_subtitle=False,
        ),
    ]
    dtexts = [
        msgspec.convert(
            {
                "doc_id": did,
                "locale": loc,
                "text_source": "TextMap",
                "text": txt,
                "ruby_json": "",
                "value_first_seen_code": first_code,
                "in_latest_rel": True,
                "in_latest_beta": False,
                "has_rel": True,
            },
            bm.DistinctTextRow,
        )
        for did, loc, txt, first_code in (
            (1, "CHS", "旧台词", v09),
            (2, "EN", "Old Line", v09),
            (3, "CHS", "继续阅读", v72),
            (4, "CHS", "离开", v72),
        )
    ]
    trecords = [
        msgspec.convert(
            {
                "doc_id": 1,
                "locale": "CHS",
                "text_source": "TextMap",
                "text_key": "rehashed_k",
                "pair_first_seen_code": v65,
                "spans_rel": "6.5-7.2",
                "spans_all": "6.5-7.2",
                "in_latest_rel": True,
                "in_latest_beta": False,
                "has_rel": True,
            },
            bm.TextRecordRow,
        ),
        msgspec.convert(
            {
                "doc_id": 2,
                "locale": "EN",
                "text_source": "TextMap",
                "text_key": "rehashed_k",
                "pair_first_seen_code": v65,
                "spans_rel": "6.5-7.2",
                "spans_all": "6.5-7.2",
                "in_latest_rel": True,
                "in_latest_beta": False,
                "has_rel": True,
            },
            bm.TextRecordRow,
        ),
    ]
    dialogue = msgspec.convert(
        _DLG_EMPTY
        | {
            "version": "7.2",
            "speakers": [
                {"speaker_id": 1, "name_chs": "安柏", "name_en": "Amber", "line_count": 6},
                {"speaker_id": 2, "name_chs": "派蒙", "name_en": "Paimon", "line_count": 2},
            ],
            "chapters": [
                {
                    "chapter_id": 10095,
                    "quest_family": "WQ",
                    "group_id": None,
                    "num_chs": "山中好长日·第二章",
                    "num_en": "Long Days II",
                    "title_chs": "地狱",
                    "title_en": "Hell",
                    "quest_count": 1,
                    "conversation_count": 1,
                    "line_count": 1,
                },
                {
                    "chapter_id": 10086,
                    "quest_family": "WQ",
                    "group_id": None,
                    "num_chs": "山中好长日·序章",
                    "num_en": "Long Days Prologue",
                    "title_chs": "魔山",
                    "title_en": "Magic Mountain",
                    "quest_count": 2,
                    "conversation_count": 1,
                    "line_count": 2,
                },
                {
                    "chapter_id": 10132,
                    "quest_family": "WQ",
                    "group_id": None,
                    "num_chs": "山中好长日·第三章",
                    "num_en": "Long Days III",
                    "title_chs": "审判",
                    "title_en": "Judgement",
                    "quest_count": 0,
                    "conversation_count": 0,
                    "line_count": 0,
                },
                {
                    "chapter_id": 10094,
                    "quest_family": "WQ",
                    "group_id": None,
                    "num_chs": "山中好长日·第一章",
                    "num_en": "Long Days I",
                    "title_chs": "天堂",
                    "title_en": "Heaven",
                    "quest_count": 0,
                    "conversation_count": 0,
                    "line_count": 0,
                },
                {
                    "chapter_id": 10181,
                    "quest_family": "WQ",
                    "group_id": 10181,
                    "num_chs": "谐律上的咏叙诗·第三章",
                    "num_en": "Canticles III",
                    "title_chs": "狂想曲",
                    "title_en": "Rhapsody",
                },
                {
                    "chapter_id": 10183,
                    "quest_family": "WQ",
                    "group_id": None,
                    "num_chs": "谐律上的咏叙诗·序曲",
                    "num_en": "Canticles Overture",
                    "title_chs": "诡镇之梦",
                    "title_en": "Dream",
                },
                {
                    "chapter_id": 10185,
                    "quest_family": "WQ",
                    "group_id": None,
                    "num_chs": "谐律上的咏叙诗·终章",
                    "num_en": "Canticles Finale",
                    "title_chs": "安魂曲",
                    "title_en": "Requiem",
                },
                {
                    "chapter_id": 10196,
                    "quest_family": "EQ",
                    "group_id": 10268,
                    "num_chs": "奔霄颂玉轮·尾声",
                    "num_en": "Lantern Epilogue",
                    "title_chs": "白马闲游记",
                    "title_en": "Epilogue",
                },
                {
                    "chapter_id": 10268,
                    "quest_family": "EQ",
                    "group_id": 10268,
                    "num_chs": "奔霄颂玉轮 第一幕",
                    "num_en": "Lantern Act I",
                    "title_chs": "在云间",
                    "title_en": "Clouds",
                },
            ],
            "collections": [
                {
                    "collection_id": "quest:501",
                    "kind": "quest",
                    "quest_family": "WQ",
                    "sort_order": 10,
                    "source_id": 501,
                    "title_chs": "山中一",
                    "title_en": "Mountain One",
                    "desc_chs": "描述一",
                    "desc_en": "Desc One",
                    "line_count": 7,
                    "conversation_count": 1,
                },
                {
                    "collection_id": "quest:502",
                    "kind": "quest",
                    "quest_family": "WQ",
                    "sort_order": 20,
                    "source_id": 502,
                    "title_chs": "独立空任务",
                    "title_en": "Standalone Empty",
                    "line_count": 0,
                    "conversation_count": 0,
                },
                {
                    "collection_id": "quest:503",
                    "kind": "quest",
                    "quest_family": "WQ",
                    "sort_order": 30,
                    "source_id": 503,
                    "title_chs": "山中二",
                    "title_en": "Mountain Two",
                    "line_count": 1,
                    "conversation_count": 1,
                },
            ],
            "quests": [
                {
                    "quest_id": 501,
                    "collection_id": "quest:501",
                    "chapter_id": 10086,
                    "chapter_seq_idx": 0,
                    "quest_tag": "MAINQUEST_TAG_SNEZ_QUEEN",
                },
                {
                    "quest_id": 502,
                    "collection_id": "quest:502",
                    "chapter_id": None,
                    "chapter_seq_idx": 0,
                    "quest_tag": "MAINQUEST_TAG_GUIDE",
                },
                {
                    "quest_id": 503,
                    "collection_id": "quest:503",
                    "chapter_id": 10086,
                    "chapter_seq_idx": 1,
                    "quest_tag": "MAINQUEST_TAG_SNEZ_QUEEN",
                },
            ],
            "conversations": [
                {
                    "conversation_id": 1,
                    "conv_key": "quest:501/talk:1",
                    "collection_id": "quest:501",
                    "source_kind": "talk",
                    "seq_idx": 0,
                    "line_count": 7,
                },
                {
                    "conversation_id": 2,
                    "conv_key": "quest:503/talk:2",
                    "collection_id": "quest:503",
                    "source_kind": "talk",
                    "seq_idx": 0,
                    "line_count": 1,
                },
            ],
            "dialogue_lines": [
                {
                    "line_id": 1,
                    "conversation_id": 1,
                    "collection_id": "quest:501",
                    "seq_idx": 0,
                    "dialog_node_id": 10,
                    "text_key": "rehashed_k",
                    "doc_id_chs": 1,
                    "doc_id_en": 2,
                    "speaker_id": 1,
                    "is_choice": False,
                    "next_dialog_ids_json": "[11,12]",
                },
                {
                    "line_id": 2,
                    "conversation_id": 1,
                    "collection_id": "quest:501",
                    "seq_idx": 1,
                    "dialog_node_id": 11,
                    "text_key": "k3",
                    "doc_id_chs": 3,
                    "speaker_id": 1,
                    "is_choice": True,
                    "next_dialog_ids_json": "[13]",
                },
                {
                    "line_id": 3,
                    "conversation_id": 1,
                    "collection_id": "quest:501",
                    "seq_idx": 2,
                    "dialog_node_id": 13,
                    "text_key": "k3",
                    "doc_id_chs": 3,
                    "speaker_id": 1,
                    "is_choice": False,
                    "next_dialog_ids_json": "[14,15]",
                },
                {
                    "line_id": 4,
                    "conversation_id": 1,
                    "collection_id": "quest:501",
                    "seq_idx": 3,
                    "dialog_node_id": 14,
                    "text_key": "k3",
                    "doc_id_chs": 3,
                    "speaker_id": 1,
                    "is_choice": True,
                    "next_dialog_ids_json": "[16]",
                },
                {
                    "line_id": 5,
                    "conversation_id": 1,
                    "collection_id": "quest:501",
                    "seq_idx": 4,
                    "dialog_node_id": 16,
                    "text_key": "k3",
                    "doc_id_chs": 3,
                    "speaker_id": 1,
                    "is_choice": False,
                    "next_dialog_ids_json": "",
                },
                {
                    "line_id": 6,
                    "conversation_id": 1,
                    "collection_id": "quest:501",
                    "seq_idx": 5,
                    "dialog_node_id": 15,
                    "text_key": "k4",
                    "doc_id_chs": 4,
                    "speaker_id": 1,
                    "is_choice": True,
                    "next_dialog_ids_json": "",
                },
                {
                    "line_id": 7,
                    "conversation_id": 1,
                    "collection_id": "quest:501",
                    "seq_idx": 6,
                    "dialog_node_id": 12,
                    "text_key": "k4",
                    "doc_id_chs": 4,
                    "speaker_id": 1,
                    "is_choice": True,
                    "next_dialog_ids_json": "",
                },
                {
                    "line_id": 8,
                    "conversation_id": 2,
                    "collection_id": "quest:503",
                    "seq_idx": 0,
                    "dialog_node_id": 20,
                    "text_key": "k3",
                    "doc_id_chs": 3,
                    "speaker_id": 2,
                    "is_choice": False,
                    "next_dialog_ids_json": "",
                },
            ],
            "changelog_collections": [
                {
                    "collection_id": "quest:501",
                    "is_new_collection": False,
                    "new_line_count_chs": 0,
                    "new_line_count_en": 0,
                    "modified_line_count_chs": 0,
                    "modified_line_count_en": 2,
                },
                {
                    "collection_id": "quest:503",
                    "is_new_collection": True,
                    "new_line_count_chs": 1,
                    "new_line_count_en": 1,
                    "modified_line_count_chs": 0,
                    "modified_line_count_en": 0,
                },
            ],
            "changelog_speakers": [
                {
                    "collection_id": "quest:501",
                    "speaker_id": 1,
                    "new_line_count_chs": 0,
                    "new_line_count_en": 0,
                    "modified_line_count_chs": 0,
                    "modified_line_count_en": 2,
                },
                {
                    "collection_id": "quest:503",
                    "speaker_id": 2,
                    "new_line_count_chs": 1,
                    "new_line_count_en": 1,
                    "modified_line_count_chs": 0,
                    "modified_line_count_en": 0,
                },
            ],
        },
        dm.DialogueBuildResult,
    )
    text_res = fx.make_text_pipeline_result(
        versions=versions,
        distinct_texts=dtexts,
        text_records=trecords,
        latest_rel_code=v72,
    )
    out_dir = tmp_path / "polish_bundle"
    build_bundle_from_pipeline_result(
        text_res, out_dir, dialogue=dialogue, heap_size=15_000_000, num_threads=1
    )
    with q.BundleSearcher(out_dir, manifest_sha256=None) as searcher:
        d = searcher.dialogue
        wq_chapters = d.list_chapters(locale="EN", quest_family="WQ")
        assert [ch.chapter_id for ch in wq_chapters] == [
            10086,
            10094,
            10095,
            10132,
            10183,
            10181,
            10185,
        ]
        eq_chapters = d.list_chapters(locale="CHS", quest_family="EQ")
        assert [ch.chapter_id for ch in eq_chapters] == [10268, 10196]

        quests_page = d.list_quests(locale="CHS")
        assert [item.collection_id for item in quests_page.quests] == [
            "quest:501",
            "quest:503",
            "quest:502",
        ]
        assert d.list_quests(locale="CHS", query="²").total == 0
        assert d.list_quests(locale="CHS", query="99999999999999999999").total == 0
        assert [
            item.collection_id for item in d.list_quests(locale="CHS", query="quest:501").quests
        ] == ["quest:501"]
        assert [
            item.collection_id for item in d.list_quests(locale="CHS", query="QUEST:503").quests
        ] == ["quest:503"]
        assert [
            item.collection_id
            for item in d.list_quests(locale="EN", query="Long Days Prologue").quests
        ] == ["quest:501", "quest:503"]

        counts = d.browse_counts()
        assert counts.quest_tags == 2
        tag_map = {item.tag: item for item in d.list_quest_tags()}
        assert tag_map["MAINQUEST_TAG_SNEZ_QUEEN"].quest_count == 2
        assert tag_map["MAINQUEST_TAG_SNEZ_QUEEN"].line_count == 8
        assert tag_map["MAINQUEST_TAG_SNEZ_QUEEN"].quest_families == ["WQ"]

        detail = d.get_collection("quest:501", locale="CHS", secondary_locale="EN")
        assert detail.secondary_title == "Mountain One"
        assert detail.secondary_desc == "Desc One"
        assert detail.secondary_chapter_num == "Long Days Prologue"
        assert detail.secondary_chapter_title == "Magic Mountain"
        assert detail.changelog_modified_line_count == 0
        assert detail.secondary_changelog_modified_line_count == 2

        conv = d.get_conversation("quest:501/talk:1", locale="CHS", secondary_locale="EN")
        assert [(ln.dialog_node_id, ln.branch_depth) for ln in conv.conversation.lines] == [
            (10, 0),
            (11, 0),
            (13, 0),
            (14, 0),
            (16, 0),
            (15, 1),
            (12, 1),
        ]

        hist = searcher.text.history(locale="CHS", text_source="TextMap", text_key="rehashed_k")
        assert len(hist.entries) == 1
        assert hist.entries[0].pair_first_seen == "6.5"
        assert hist.entries[0].value_first_seen == "0.9"

        summary = d.changelog_summary_counts()
        assert summary == q.DialogueChangelogSummaryCounts(
            collections_chs=1,
            collections_en=2,
            added_speakers_chs=1,
            added_speakers_en=1,
        )
        cl_chs = d.changelog(locale="CHS", quest_tag="MAINQUEST_TAG_SNEZ_QUEEN")
        assert [e.collection.collection_id for e in cl_chs.entries] == ["quest:503"]
        assert cl_chs.quest_tag == "MAINQUEST_TAG_SNEZ_QUEEN"
        cl_en = d.changelog(locale="EN", quest_tag="MAINQUEST_TAG_SNEZ_QUEEN")
        assert [e.collection.collection_id for e in cl_en.entries] == ["quest:501", "quest:503"]
        cl_spks = d.changelog_added_speakers(locale="CHS", quest_tag="MAINQUEST_TAG_SNEZ_QUEEN")
        assert [s.name for s in cl_spks] == ["派蒙"]
        cl_sp_colls = d.changelog_speaker_collections(
            "派蒙", locale="CHS", quest_tag="MAINQUEST_TAG_SNEZ_QUEEN"
        )
        assert [c.collection_id for c in cl_sp_colls] == ["quest:503"]
        assert (
            d.changelog_speaker_collections("派蒙", locale="CHS", quest_tag="MAINQUEST_TAG_GUIDE")
            == []
        )
        cl_tags = d.changelog_quest_tags(locale="EN")
        assert [(t.tag, t.quest_count) for t in cl_tags] == [("MAINQUEST_TAG_SNEZ_QUEEN", 2)]
        assert [
            (t.tag, t.quest_count) for t in d.changelog_quest_tags(locale="EN", quest_family="WQ")
        ] == [("MAINQUEST_TAG_SNEZ_QUEEN", 2)]
        assert d.changelog_quest_tags(locale="EN", quest_family="AQ") == []


def test_extract_strips_mainquest_tag_anecdote_end_to_end(tmp_path: Path) -> None:
    excel_dir = tmp_path / "ExcelBinOutput"
    excel_dir.mkdir(parents=True)
    main_quests = [
        {
            "id": 10801,
            "chapterId": 0,
            "series": 0,
            "type": "WQ",
            "mainQuestTag": "MAINQUEST_TAG_ANECDOTE",
            "activityId": 0,
            "suggestTrackMainQuestList": [],
            "titleTextMapHash": 9101,
            "descTextMapHash": 0,
        },
        {
            "id": 10802,
            "chapterId": 0,
            "series": 0,
            "type": "WQ",
            "mainQuestTag": "MAINQUEST_TAG_GUIDE",
            "activityId": 0,
            "suggestTrackMainQuestList": [],
            "titleTextMapHash": 9102,
            "descTextMapHash": 0,
        },
    ]
    (excel_dir / "MainQuestExcelConfigData.json").write_text(
        json.dumps(main_quests), encoding="utf-8"
    )
    fm = fx.canonical_field_mapping("7.2", include_dialogue=True)
    reader = DirectorySnapshotReader(tmp_path)
    extracted = extract_raw_dialogue_snapshot(
        reader, reader, fm, version_label="7.2", include_speaker_tables=False
    )
    assert extracted.quests[10801].quest_tag is None
    assert extracted.quests[10802].quest_tag == "MAINQUEST_TAG_GUIDE"

    built = _assemble_snapshot(
        extracted,
        keys=(),
        textmap={"9101": "Hidden Anecdote Shell", "9102": "Guide Quest"},
    )
    out_dir = tmp_path / "bundle"
    _build_mini_dlg(
        out_dir,
        collections=built.collections,
        quests=built.quests,
    )
    with q.BundleSearcher(out_dir, manifest_sha256=None) as searcher:
        dlg = searcher.dialogue
        assert dlg.browse_counts().quest_tags == 1
        assert [t.tag for t in dlg.list_quest_tags()] == ["MAINQUEST_TAG_GUIDE"]
        fx.assert_raises(KeyError, lambda: dlg.get_quest_tag("MAINQUEST_TAG_ANECDOTE"))
        anec_quest = dlg.get_collection("quest:10801", locale="EN")
        assert anec_quest.collection.quest_tag is None
        assert anec_quest.collection.title == "Hidden Anecdote Shell"
        assert {item.collection_id for item in dlg.list_quests(locale="EN").quests} == {
            "quest:10801",
            "quest:10802",
        }


def test_within_collection_exact_subset_dedup_and_interaction_ordering() -> None:
    quests = {1000: _raw_quest(1000, "AQ", title_hash=8000)}
    quest_bins = {
        1000: {
            "id": 1000,
            "subquests": [
                {
                    "sub_id": 100002,
                    "order": 1,
                    "desc_hash": 8002,
                    "finish_conds": [
                        {"type": "QUEST_CONTENT_COMPLETE_TALK", "param": [100002, 0]},
                        {"type": "QUEST_CONTENT_COMPLETE_TALK", "param": [10000201, 0]},
                    ],
                },
                {
                    "sub_id": 100006,
                    "order": 2,
                    "desc_hash": 8006,
                    "show_type": "QUEST_HIDDEN",
                    "finish_conds": [
                        {"type": "QUEST_CONTENT_COMPLETE_TALK", "param": [10000202, 0]},
                    ],
                },
                {"sub_id": 100007, "order": 3, "desc_hash": 8007},
                {"sub_id": 100008, "order": 4, "desc_hash": 8008},
            ],
            "talks": [
                {
                    "talk_id": 100002,
                    "init_dialog": 10000201,
                    "begin_conds": [{"type": "QUEST_COND_STATE_EQUAL", "param": ["100002", "2"]}],
                },
                {
                    "talk_id": 10000201,
                    "init_dialog": 10000221,
                    "perform_cfg": "QuestDialogue/AQ/Liyue1_1000/Q10000201",
                    "begin_conds": [{"type": "QUEST_COND_STATE_EQUAL", "param": ["100002", "2"]}],
                },
                {
                    "talk_id": 10000202,
                    "init_dialog": 10000231,
                    "begin_conds": [{"type": "QUEST_COND_STATE_EQUAL", "param": ["100006", "2"]}],
                },
                {
                    "talk_id": 10000203,
                    "init_dialog": 10000231,
                    "begin_conds": [{"type": "QUEST_COND_STATE_EQUAL", "param": ["100007", "2"]}],
                },
                {
                    "talk_id": 10000801,
                    "init_dialog": 10000801,
                    "begin_conds": [{"type": "QUEST_COND_STATE_EQUAL", "param": ["100008", "2"]}],
                },
                {
                    "talk_id": 10000802,
                    "init_dialog": 10000802,
                    "begin_conds": [{"type": "QUEST_COND_STATE_EQUAL", "param": ["100008", "2"]}],
                },
            ],
        }
    }
    talks = [
        _raw_talk(
            100002,
            "Quest/100002.json",
            [
                _dialog_node(10000201, 9001, next_dialogs=(10000202,)),
                _dialog_node(10000202, 9002),
            ],
        ),
        _raw_talk(
            10000201,
            "Quest/10000201.json",
            [
                _dialog_node(10000221, 9003, next_dialogs=(10000222,)),
                _dialog_node(10000222, 9004),
                _dialog_node(10000201, 9001, next_dialogs=(10000202,)),
                _dialog_node(10000202, 9002),
            ],
        ),
        _raw_talk(10000202, "Quest/10000202.json", [_dialog_node(10000231, 9005)]),
        _raw_talk(10000203, "Quest/10000203.json", [_dialog_node(10000231, 9005)]),
        _raw_talk(
            10000801,
            "Quest/10000801.json",
            [_dialog_node(10000801, 9006, next_dialogs=(10000810,)), _dialog_node(10000810, 9008)],
        ),
        _raw_talk(
            10000802,
            "Quest/10000802.json",
            [_dialog_node(10000802, 9007, next_dialogs=(10000810,)), _dialog_node(10000810, 9008)],
        ),
        _raw_talk(
            50001,
            "Activity/50001.json",
            [_dialog_node(5000101, 9009)],
        ),
        _raw_talk(
            50002,
            "Activity/50002.json",
            [_dialog_node(5000101, 9009)],
        ),
    ]
    raw = _raw_snapshot(
        quests=quests,
        activities={2045: {"activity_id": 2045, "name_hash": 8045}},
        ordinary_talks=talks,
        quest_binoutputs=quest_bins,
        activity_group_links=(
            dm.RawTalkLink(talk_id=50001, target_id=2045, init_dialog=5000101),
            dm.RawTalkLink(
                talk_id=50002,
                target_id=2045,
                init_dialog=5000101,
                begin_conds=(dm.RawBeginCond(type="QUEST_COND_STATE_EQUAL", param=("1000", "3")),),
            ),
        ),
        interaction_infos={
            "QuestDialogue/AQ/Liyue1_1000/Q10000201": dm.RawInterActionInfo(
                groups=(
                    (
                        (10000201, False),
                        (10000202, False),
                        (10000221, False),
                        (10000222, False),
                    ),
                ),
            ),
        },
    )
    all_keys = (9001, 9002, 9003, 9004, 9005, 9006, 9007, 9008, 9009)
    textmap = {str(k): f"t{k}" for k in (8000, 8002, 8006, 8007, 8008, 8045, *all_keys)}
    built = _assemble_snapshot(raw, all_keys, textmap)

    q_convs = [c for c in built.conversations if c.collection_id == "quest:1000"]
    assert [(c.talk_id, c.subquest_id, c.line_count) for c in q_convs] == [
        (10000201, 100002, 4),
        (10000203, 100007, 1),
        (10000801, 100008, 2),
        (10000802, 100008, 2),
    ]
    sup_nodes = [
        line.dialog_node_id
        for line in built.dialogue_lines
        if line.conversation_id == q_convs[0].conversation_id
    ]
    assert sup_nodes == [10000201, 10000202, 10000221, 10000222]

    act_convs = [c for c in built.conversations if c.collection_id == "activity_talk:2045"]
    assert [(c.talk_id, c.conds_json) for c in act_convs] == [(50001, "")]


def test_targeted_interaction_extraction_only_loads_multicomp_and_merges_beta(
    tmp_path: Path,
) -> None:
    (tmp_path / "ExcelBinOutput").mkdir(parents=True)
    (tmp_path / "BinOutput/Quest").mkdir(parents=True)
    (tmp_path / "BinOutput/Talk/Quest").mkdir(parents=True)
    (tmp_path / "BinOutput/InterAction/QuestDialogue/AQ/Test_10").mkdir(parents=True)

    (tmp_path / "ExcelBinOutput/MainQuestExcelConfigData.json").write_text(
        json.dumps([{"id": 10, "type": "AQ", "titleTextMapHash": 100, "descTextMapHash": 0}]),
        encoding="utf-8",
    )
    (tmp_path / "BinOutput/Quest/10.json").write_text(
        json.dumps(
            {
                "id": 10,
                "subQuests": [],
                "talks": [
                    {
                        "id": 1001,
                        "initDialog": 100101,
                        "performCfg": "QuestDialogue/AQ/Test_10/Q1001",
                    },
                    {
                        "id": 1002,
                        "initDialog": 100221,
                        "performCfg": "QuestDialogue/AQ/Test_10/Q1002",
                    },
                ],
                "dialogList": [],
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "BinOutput/Talk/Quest/1001.json").write_text(
        json.dumps(
            {
                "talkId": 1001,
                "dialogList": [
                    {"id": 100101, "nextDialogs": [100102], "talkContentTextMapHash": 1},
                    {"id": 100102, "nextDialogs": [], "talkContentTextMapHash": 2},
                ],
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "BinOutput/Talk/Quest/1002.json").write_text(
        json.dumps(
            {
                "talkId": 1002,
                "dialogList": [
                    {"id": 100201, "nextDialogs": [100202], "talkContentTextMapHash": 3},
                    {"id": 100202, "nextDialogs": [], "talkContentTextMapHash": 4},
                    {"id": 100221, "nextDialogs": [], "talkContentTextMapHash": 5},
                ],
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "BinOutput/InterAction/QuestDialogue/AQ/Test_10/Q1001.json").write_text(
        json.dumps({"group": [[{"type": "DIALOG", "dialogID": 100101}]]}),
        encoding="utf-8",
    )
    (tmp_path / "BinOutput/InterAction/QuestDialogue/AQ/Test_10/Q1002.json").write_text(
        json.dumps(
            {
                "group": [
                    [{"type": "LOOK_AT"}],
                    [{"type": "BLACK_SCREEN", "dialogID": 100201}],
                    [{"type": "DIALOG_CLEAR", "dialogID": 100202}],
                    [{"type": "DIALOG_SELECT", "dialogIDList": [100221]}],
                ]
            }
        ),
        encoding="utf-8",
    )

    fm = fx.canonical_field_mapping(
        "7.3",
        include_dialogue=True,
        overrides={
            BINOUTPUT_QUEST_GROUP: {"talks.performCfg": "performCfg"},
            "BinOutput/InterAction/**/*.json": {"group.dialogIDList": "dialogIDList"},
        },
    )
    primary_reader = DirectorySnapshotReader(tmp_path)
    dialogue_reader = DirectorySnapshotReader(tmp_path, tree_paths=DIALOGUE_TREE_PATHS)
    extracted = extract_raw_dialogue_snapshot(
        primary_reader, dialogue_reader, fm, version_label="7.3", include_speaker_tables=False
    )
    assert extracted.interaction_infos == {
        "QuestDialogue/AQ/Test_10/Q1001": dm.RawInterActionInfo(
            groups=(((100101, False),),),
            qbin_dialog_ids=frozenset({100101}),
        ),
        "QuestDialogue/AQ/Test_10/Q1002": dm.RawInterActionInfo(
            groups=(
                ((100201, False),),
                ((100202, False),),
                ((100221, True),),
            ),
            qbin_dialog_ids=frozenset({100201, 100202, 100221}),
        ),
    }

    beta_raw = dm.RawDialogueSnapshot(
        version="7.3.51",
        interaction_infos={
            "QuestDialogue/AQ/Test_10/Q1002": dm.RawInterActionInfo(
                groups=(((100201, False), (100299, False)),),
                qbin_dialog_ids=frozenset({100201, 100299}),
            ),
            "QuestDialogue/AQ/Test_10/Q1099": dm.RawInterActionInfo(
                groups=(((109901, False), (109902, False)),),
                qbin_dialog_ids=frozenset({109901, 109902}),
            ),
        },
    )
    merged = dl.merge_rel_and_beta_raw_dialogue(extracted, beta_raw)
    assert merged.raw.interaction_infos == {
        "QuestDialogue/AQ/Test_10/Q1001": dm.RawInterActionInfo(
            groups=(((100101, False),),),
            qbin_dialog_ids=frozenset({100101}),
        ),
        "QuestDialogue/AQ/Test_10/Q1002": dm.RawInterActionInfo(
            groups=(
                ((100201, False),),
                ((100202, False),),
                ((100221, True),),
                ((100299, False),),
            ),
            qbin_dialog_ids=frozenset({100201, 100202, 100221, 100299}),
        ),
        "QuestDialogue/AQ/Test_10/Q1099": dm.RawInterActionInfo(
            groups=(((109901, False), (109902, False)),),
            qbin_dialog_ids=frozenset({109901, 109902}),
        ),
    }
