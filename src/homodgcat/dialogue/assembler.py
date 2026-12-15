from __future__ import annotations

import contextlib
import gc
import itertools
import logging
from collections import defaultdict
from collections.abc import Generator, Mapping, Sequence
from collections.abc import Set as AbstractSet

import msgspec

from homodgcat.config.models import SubstitutionTable
from homodgcat.core import types as ct
from homodgcat.dialogue import dedup_link as dl
from homodgcat.dialogue import models as dm
from homodgcat.dialogue import ordering
from homodgcat.dialogue import speakers as spk

logger = logging.getLogger(__name__)

type _CollectionEntry = tuple[str, int | None, str, int | None]
type _ResolvedTextHash = tuple[str, int | None, int | None]
type _DialogSignalKey = tuple[str | None, str | None, int | None, int | None]
type _StagedLine = tuple[int, str, int, int, int, str, bool]

_QUEST_TYPE_TO_FAMILY: dict[str, ct.QuestFamily] = {family: family for family in ct.QUEST_FAMILIES}
_CHAPTER_STYLE_FAMILIES: dict[str, tuple[ct.QuestFamily, ...]] = {
    "CHAPTER_STYLE_TYPE_PERSONALLINE": ("LQ",),
    "CHAPTER_STYLE_TYPE_TRIBAL": ("LQ",),
    "CHAPTER_STYLE_TYPE_COOP_QUEST": ("LQ",),
    "CHAPTER_STYLE_TYPE_WORLD_QUEST_RANK_ZERO": ("WQ",),
    "CHAPTER_STYLE_TYPE_ACTIVITY_QUEST": ("EQ", "WQ"),
}
_PREFIX_TO_COLL_KIND: dict[str, ct.CollectionKind] = {
    "quest": "quest",
    "anecdote": "anecdote",
    "activity_talk": "activity_talk",
}
_QUEST_CONTENT_FINISH_PLOT = "QUEST_CONTENT_FINISH_PLOT"
_EMPTY_INT_SET: frozenset[int] = frozenset()
_EMPTY_PAIR_SET: frozenset[tuple[str, str]] = frozenset()


@contextlib.contextmanager
def _suspend_gc() -> Generator[None]:
    if was_enabled := gc.isenabled():
        gc.disable()
    try:
        yield
    finally:
        if was_enabled:
            gc.enable()


def _changelog_node_namespace(source_kind: ct.ConversationSourceKind) -> str:
    return "reminder" if source_kind == "reminder" else "dialog"


def compute_dialogue_changelog(
    *,
    collections: Sequence[dm.DialogueCollectionRecord],
    conversations: Sequence[dm.ConversationRecord],
    dialogue_lines: Sequence[dm.DialogueLineRecord],
    baseline: dm.DialogueBaselineSnapshot | None,
    redacted_nodes_by_collection: Mapping[str, AbstractSet[int]] | None = None,
    fallback_speaker_ids_by_collection: Mapping[str, Sequence[int]] | None = None,
    speaker_pair_by_id: Mapping[int, tuple[str, str]] | None = None,
) -> tuple[
    list[dm.DialogueChangelogCollectionRecord],
    list[dm.DialogueChangelogSpeakerRecord],
    tuple[int, ...],
]:
    if baseline is None:
        return [], [], ()
    base_ids_by_ns: dict[str, set[int]] = defaultdict(set)
    for source_kind, node_id in baseline.line_keys:
        base_ids_by_ns[_changelog_node_namespace(source_kind)].add(node_id)
    convs_by_collection: dict[str, list[dm.ConversationRecord]] = defaultdict(list)
    for conv in conversations:
        convs_by_collection[conv.collection_id].append(conv)
    lines_by_conv: dict[int, list[dm.DialogueLineRecord]] = defaultdict(list)
    for line in dialogue_lines:
        lines_by_conv[line.conversation_id].append(line)

    empty_ids: set[int] = set()
    redacted_map = redacted_nodes_by_collection or {}
    fallback_map = fallback_speaker_ids_by_collection or {}
    pair_map = speaker_pair_by_id or {}
    changelog_collections: list[dm.DialogueChangelogCollectionRecord] = []
    changelog_fallback_speakers: dict[str, list[int]] = {}
    emitted_new: list[dm.DialogueLineRecord] = []

    for coll in collections:
        coll_convs = convs_by_collection.get(coll.collection_id, ())
        coll_new = [
            line
            for conv in coll_convs
            for line in lines_by_conv.get(conv.conversation_id, ())
            if line.dialog_node_id
            not in base_ids_by_ns.get(_changelog_node_namespace(conv.source_kind), empty_ids)
        ]
        curr_redacted = redacted_map.get(coll.collection_id, _EMPTY_INT_SET)
        prev_redacted = baseline.redacted_node_ids_by_collection.get(
            coll.collection_id, _EMPTY_INT_SET
        )
        new_redacted_count = len(curr_redacted - prev_redacted) if curr_redacted else 0
        if not coll_new and new_redacted_count == 0:
            continue
        is_new_collection = (
            coll.kind in ct.BOUNDED_COLLECTION_KINDS
            and coll.collection_id not in baseline.bounded_collection_ids
            and (bool(coll_new) or not prev_redacted)
        )
        changelog_collections.append(
            dm.DialogueChangelogCollectionRecord(
                collection_id=coll.collection_id,
                is_new_collection=is_new_collection,
                new_line_count=len(coll_new),
                redacted_line_count=new_redacted_count,
            )
        )
        emitted_new.extend(coll_new)
        if new_redacted_count > 0 and (fallback_ids := fallback_map.get(coll.collection_id)):
            prev_meta = baseline.metadata_speakers_by_collection.get(
                coll.collection_id, _EMPTY_PAIR_SET
            )
            new_fb = [
                sid for sid in fallback_ids if not (prev_meta and pair_map.get(sid) in prev_meta)
            ]
            if new_fb:
                changelog_fallback_speakers[coll.collection_id] = new_fb

    changelog_collections.sort(key=lambda record: record.collection_id)
    new_line_ids = tuple(sorted(line.line_id for line in emitted_new))
    return (
        changelog_collections,
        spk.build_changelog_speaker_counts(
            emitted_new, fallback_speaker_ids_by_collection=changelog_fallback_speakers
        ),
        new_line_ids,
    )


def _effective_init_dialog_id(
    conv: dl.CanonicalConversation,
    ordered_lines: Sequence[ordering.OrderedDialogLine],
    link_init_dialog: int | None = None,
) -> int:
    if link_init_dialog is not None and link_init_dialog in conv.nonempty_node_ids:
        return link_init_dialog
    if conv.default_init_dialog is not None and conv.default_init_dialog in conv.nonempty_node_ids:
        return conv.default_init_dialog
    return ordered_lines[0].node.id


def _select_chapter_primary_family(
    chapter: dm.RawChapter,
    member_quest_ids: Sequence[int],
    quest_families: Mapping[int, ct.QuestFamily],
    quest_titles: Mapping[int, tuple[str, str]],
    chapter_title: tuple[str, str],
) -> ct.QuestFamily:
    if chapter.style == "CHAPTER_STYLE_TYPE_AQ":
        return "AQ"
    present = {quest_families[quest_id] for quest_id in member_quest_ids}
    if chapter.style is not None:
        for preferred in _CHAPTER_STYLE_FAMILIES.get(chapter.style, ()):
            if preferred in present:
                return preferred
    chapter_chs, chapter_en = chapter_title
    title_families = {
        quest_families[quest_id]
        for quest_id in member_quest_ids
        if (bool(chapter_chs) and quest_titles[quest_id][0] == chapter_chs)
        or (bool(chapter_en) and quest_titles[quest_id][1] == chapter_en)
    }
    if len(title_families) == 1:
        return next(iter(title_families))
    candidates = [
        (ct.QUEST_FAMILY_PRIORITY[quest_families[quest_id]], quest_id, quest_families[quest_id])
        for quest_id in member_quest_ids
    ]
    return min(candidates)[2]


def _collection_meta_sort(collection_id: str) -> tuple[int, int, str]:
    prefix, sep, rest = collection_id.partition(":")
    if sep:
        if (kind := _PREFIX_TO_COLL_KIND.get(prefix)) is not None:
            return (ct.COLLECTION_KIND_ORDER[kind], int(rest), collection_id)
        if prefix == "talk_type":
            return (
                ct.COLLECTION_KIND_ORDER["talk_type"],
                dm.TALK_TYPE_SORT_ORDER.get(rest, 99),
                collection_id,
            )
    singleton_kind: ct.CollectionKind = (
        "global_dialog" if collection_id == "global_dialog" else "reminder"
    )
    return (ct.COLLECTION_KIND_ORDER[singleton_kind], 0, collection_id)


def _aggregate_activities(
    raw: dm.RawDialogueSnapshot,
    all_quest_ids: Sequence[int],
    ordered_chapter_quests: Mapping[int, Sequence[int]],
    quest_chapter_by_id: Mapping[int, int],
    activity_convs_map: Mapping[int, Sequence[dl.CanonicalConversation]],
    normalizer: spk.SpeakerNormalizer,
) -> tuple[dict[int, int], list[dm.ActivityRecord], list[dm.ActivityLinkRecord]]:
    quest_id_set = set(all_quest_ids)
    quest_to_activities: dict[int, set[int]] = defaultdict(set)
    for quest_id in all_quest_ids:
        if (
            activity_id := raw.quests[quest_id].activity_id
        ) is not None and activity_id in raw.activities:
            quest_to_activities[quest_id].add(activity_id)
    for activity_quest in raw.activity_quests:
        if activity_quest.activity_id in raw.activities:
            for quest_id in activity_quest.quest_ids:
                if quest_id in quest_id_set:
                    quest_to_activities[quest_id].add(activity_quest.activity_id)
    for activity_id, convs in activity_convs_map.items():
        if activity_id in raw.activities:
            for conv in convs:
                for ref in conv.links:
                    if ref.target_kind == "quest" and ref.target_id in quest_id_set:
                        quest_to_activities[ref.target_id].add(activity_id)

    quest_primary_activity: dict[int, int] = {}
    activity_chapter_quests: dict[tuple[int, int], set[int]] = defaultdict(set)
    link_set: set[tuple[int, ct.ActivityTargetKind, str]] = set()
    for quest_id in all_quest_ids:
        if not (activity_ids := quest_to_activities.get(quest_id)):
            continue
        raw_activity_id = raw.quests[quest_id].activity_id
        quest_primary_activity[quest_id] = (
            raw_activity_id
            if raw_activity_id is not None and raw_activity_id in activity_ids
            else min(activity_ids)
        )
        if (chapter_id := quest_chapter_by_id.get(quest_id)) is not None:
            for activity_id in activity_ids:
                activity_chapter_quests[(activity_id, chapter_id)].add(quest_id)
        else:
            for activity_id in activity_ids:
                link_set.add((activity_id, "quest", str(quest_id)))

    for (activity_id, chapter_id), linked_quests in activity_chapter_quests.items():
        member_quests = ordered_chapter_quests.get(chapter_id, ())
        if member_quests and len(linked_quests) == len(member_quests):
            link_set.add((activity_id, "chapter", str(chapter_id)))
        else:
            for quest_id in linked_quests:
                link_set.add((activity_id, "quest", str(quest_id)))

    for activity_id in sorted(activity_convs_map):
        if activity_id in raw.activities:
            link_set.add((activity_id, "activity_talk", f"activity_talk:{activity_id}"))

    activities = [
        dm.ActivityRecord(
            activity_id=activity_id,
            name_chs=(pair := normalizer.resolve_hash(raw.activities[activity_id].name_hash))[0],
            name_en=pair[1],
        )
        for activity_id in sorted({act_id for act_id, _, _ in link_set})
    ]
    links = [
        dm.ActivityLinkRecord(activity_id=act_id, target_kind=target_kind, target_id=target_id)
        for act_id, target_kind, target_id in sorted(link_set)
    ]
    return quest_primary_activity, activities, links


def _build_quest_subtitles(
    raw: dm.RawDialogueSnapshot,
    sub_order_by_quest: Mapping[int, Mapping[int, int]],
    sub_to_quest: Mapping[int, int],
    subtitle_resolved: Mapping[str, tuple[int | None, int | None]],
) -> list[dm.QuestSubtitleRecord]:
    if not raw.cutscene_subtitles or not subtitle_resolved:
        return []
    links_by_quest: dict[int, dict[int, int | None]] = defaultdict(dict)
    assigned_cutscenes: set[int] = set()

    for quest_id in sorted(raw.codex_quests):
        if quest_id not in raw.quests:
            continue
        desc_to_subs: dict[int, list[int]] = defaultdict(list)
        valid_subs = set(sub_order_by_quest.get(quest_id, ()))
        if (qbin := raw.quest_binoutputs.get(quest_id)) is not None:
            for sub in qbin.subquests:
                if sub.desc_hash is not None:
                    desc_to_subs[sub.desc_hash].append(sub.sub_id)
        unique_sub_by_desc = {
            desc_hash: sub_ids[0]
            for desc_hash, sub_ids in desc_to_subs.items()
            if len(sub_ids) == 1
        }
        for codex_sub in raw.codex_quests[quest_id].subquests:
            matched_sub = (
                unique_sub_by_desc.get(codex_sub.title_hash)
                if codex_sub.title_hash is not None
                else None
            )
            for item in codex_sub.items:
                if (cs_id := item.cutscene_index) is None or cs_id not in raw.cutscene_subtitles:
                    continue
                sub_id = matched_sub
                if sub_id is None:
                    if cs_id in valid_subs:
                        sub_id = cs_id
                    elif (cs_id // 100) in valid_subs:
                        sub_id = cs_id // 100
                if cs_id not in links_by_quest[quest_id] or (
                    links_by_quest[quest_id][cs_id] is None and sub_id is not None
                ):
                    links_by_quest[quest_id][cs_id] = sub_id
                assigned_cutscenes.add(cs_id)

    for quest_id in sorted(raw.quest_binoutputs):
        if quest_id not in raw.quests:
            continue
        for sub in raw.quest_binoutputs[quest_id].subquests:
            for cond in sub.finish_conds:
                if cond.type != _QUEST_CONTENT_FINISH_PLOT:
                    continue
                for param in cond.param:
                    if param in raw.cutscene_subtitles:
                        if param not in links_by_quest[quest_id] or (
                            links_by_quest[quest_id][param] is None
                        ):
                            links_by_quest[quest_id][param] = sub.sub_id
                        assigned_cutscenes.add(param)

    for cs_id in sorted(raw.cutscene_subtitles):
        if cs_id in assigned_cutscenes:
            continue
        if (qid := sub_to_quest.get(cs_id)) is not None:
            links_by_quest[qid].setdefault(cs_id, cs_id)
        elif (qid := sub_to_quest.get(cs_id // 100)) is not None:
            links_by_quest[qid].setdefault(cs_id, cs_id // 100)
        elif (cs_id // 100) in raw.quests:
            links_by_quest[cs_id // 100].setdefault(cs_id, None)
        elif (cs_id // 10000) in raw.quests:
            links_by_quest[cs_id // 10000].setdefault(cs_id, None)

    records: list[dm.QuestSubtitleRecord] = []
    for quest_id in sorted(links_by_quest):
        sub_orders = sub_order_by_quest.get(quest_id, {})
        entries: list[tuple[tuple[int, int, int, int, int], int | None, int, str]] = []
        for cs_id, sub_id in links_by_quest[quest_id].items():
            sub_sort = (
                (0, sub_orders[sub_id], sub_id)
                if sub_id is not None and sub_id in sub_orders
                else (1, 0, 0)
            )
            for key_idx, sub_key in enumerate(raw.cutscene_subtitles[cs_id].subtitle_keys):
                if sub_key in subtitle_resolved:
                    entries.append(((*sub_sort, cs_id, key_idx), sub_id, cs_id, sub_key))
        entries.sort(key=lambda item: item[0])
        seen_keys: set[tuple[int, str]] = set()
        seq_idx = 0
        for _, sub_id, cs_id, sub_key in entries:
            if (cs_id, sub_key) in seen_keys:
                continue
            seen_keys.add((cs_id, sub_key))
            doc_chs, doc_en = subtitle_resolved[sub_key]
            records.append(
                dm.QuestSubtitleRecord(
                    quest_id=quest_id,
                    subquest_id=sub_id if sub_id in sub_orders else None,
                    cutscene_id=cs_id,
                    subtitle_key=sub_key,
                    seq_idx=seq_idx,
                    doc_id_chs=doc_chs,
                    doc_id_en=doc_en,
                )
            )
            seq_idx += 1
    return records


def build_dialogue_snapshot(
    raw: dm.RawDialogueSnapshot,
    *,
    doc_id_by_key_chs: Mapping[str, int],
    doc_id_by_key_en: Mapping[str, int],
    subtitle_doc_id_by_key_chs: Mapping[str, int] | None = None,
    subtitle_doc_id_by_key_en: Mapping[str, int] | None = None,
    raw_textmap_chs: Mapping[str, str] | None = None,
    raw_textmap_en: Mapping[str, str] | None = None,
    manual_textmap_chs: Mapping[str, str] | None = None,
    manual_textmap_en: Mapping[str, str] | None = None,
    substitutions: SubstitutionTable | None = None,
    previous_baseline: dm.DialogueBaselineSnapshot | None = None,
    beta_provenance: dm.BetaProvenance | None = None,
) -> dm.DialogueBuildResult:
    with _suspend_gc():
        resolved: dict[int, _ResolvedTextHash] = {}
        for content_hash in dm.iter_raw_content_hashes(raw):
            if content_hash not in resolved:
                text_key = str(content_hash)
                doc_chs = doc_id_by_key_chs.get(text_key)
                doc_en = doc_id_by_key_en.get(text_key)
                if doc_chs is not None or doc_en is not None:
                    resolved[content_hash] = (text_key, doc_chs, doc_en)
        sub_chs = subtitle_doc_id_by_key_chs or {}
        sub_en = subtitle_doc_id_by_key_en or {}
        subtitle_resolved: dict[str, tuple[int | None, int | None]] = {}
        for key in sub_chs.keys() | sub_en.keys():
            subtitle_resolved[key] = (sub_chs.get(key), sub_en.get(key))
        return _build_snapshot_from_resolved(
            raw,
            resolved,
            subtitle_resolved=subtitle_resolved,
            raw_textmap_chs=raw_textmap_chs,
            raw_textmap_en=raw_textmap_en,
            manual_textmap_chs=manual_textmap_chs,
            manual_textmap_en=manual_textmap_en,
            substitutions=substitutions,
            previous_baseline=previous_baseline,
            beta_provenance=beta_provenance,
        )


def build_preassembled_dialogue_snapshot(
    raw: dm.RawDialogueSnapshot,
    *,
    valid_text_hashes: AbstractSet[int],
    valid_subtitle_keys: AbstractSet[str] | None = None,
    raw_textmap_chs: Mapping[str, str],
    raw_textmap_en: Mapping[str, str],
    manual_textmap_chs: Mapping[str, str] | None = None,
    manual_textmap_en: Mapping[str, str] | None = None,
    substitutions: SubstitutionTable | None = None,
    previous_baseline: dm.DialogueBaselineSnapshot | None = None,
    beta_provenance: dm.BetaProvenance | None = None,
) -> dm.DialogueBuildResult:
    with _suspend_gc():
        subtitle_resolved = (
            dict.fromkeys(valid_subtitle_keys, (None, None))
            if valid_subtitle_keys is not None
            else {}
        )
        return _build_snapshot_from_resolved(
            raw,
            {content_hash: (str(content_hash), None, None) for content_hash in valid_text_hashes},
            subtitle_resolved=subtitle_resolved,
            raw_textmap_chs=raw_textmap_chs,
            raw_textmap_en=raw_textmap_en,
            manual_textmap_chs=manual_textmap_chs,
            manual_textmap_en=manual_textmap_en,
            substitutions=substitutions,
            previous_baseline=previous_baseline,
            beta_provenance=beta_provenance,
        )


def patch_preassembled_dialogue_result(
    prebuilt: dm.DialogueBuildResult,
    *,
    missing_keys: Sequence[str],
    doc_id_by_key_chs: Mapping[str, int],
    doc_id_by_key_en: Mapping[str, int],
    subtitle_doc_id_by_key_chs: Mapping[str, int] | None = None,
    subtitle_doc_id_by_key_en: Mapping[str, int] | None = None,
    previous_baseline: dm.DialogueBaselineSnapshot | None = None,
) -> dm.DialogueBuildResult | None:
    if any(key in doc_id_by_key_chs or key in doc_id_by_key_en for key in missing_keys):
        return None
    sub_chs = subtitle_doc_id_by_key_chs or {}
    sub_en = subtitle_doc_id_by_key_en or {}
    with _suspend_gc():
        patched_lines: list[dm.DialogueLineRecord] = []
        for line in prebuilt.dialogue_lines:
            doc_chs = doc_id_by_key_chs.get(line.text_key)
            doc_en = doc_id_by_key_en.get(line.text_key)
            if doc_chs is None and doc_en is None:
                return None
            patched_lines.append(
                msgspec.structs.replace(line, doc_id_chs=doc_chs, doc_id_en=doc_en)
            )
        patched_subtitles: list[dm.QuestSubtitleRecord] = []
        seq_by_quest: dict[int, int] = defaultdict(int)
        for sub_rec in prebuilt.quest_subtitles:
            s_chs = sub_chs.get(sub_rec.subtitle_key)
            s_en = sub_en.get(sub_rec.subtitle_key)
            if s_chs is None and s_en is None:
                continue
            new_seq = seq_by_quest[sub_rec.quest_id]
            seq_by_quest[sub_rec.quest_id] = new_seq + 1
            patched_subtitles.append(
                msgspec.structs.replace(sub_rec, seq_idx=new_seq, doc_id_chs=s_chs, doc_id_en=s_en)
            )
        changelog_collections = prebuilt.changelog_collections
        changelog_speakers = prebuilt.changelog_speakers
        changelog_new_line_ids = prebuilt.changelog_new_line_ids
        previous_version = prebuilt.previous_version
        if previous_baseline is not None and prebuilt.previous_version is None:
            if any(coll.redacted_line_count > 0 for coll in prebuilt.collections):
                return None
            changelog_collections, changelog_speakers, changelog_new_line_ids = (
                compute_dialogue_changelog(
                    collections=prebuilt.collections,
                    conversations=prebuilt.conversations,
                    dialogue_lines=patched_lines,
                    baseline=previous_baseline,
                )
            )
            previous_version = previous_baseline.version
        return msgspec.structs.replace(
            prebuilt,
            previous_version=previous_version,
            quest_subtitles=patched_subtitles,
            dialogue_lines=patched_lines,
            changelog_collections=changelog_collections,
            changelog_speakers=changelog_speakers,
            changelog_new_line_ids=changelog_new_line_ids,
        )


def _attach_redacted_metadata(
    *,
    raw: dm.RawDialogueSnapshot,
    resolved_by_hash: Mapping[int, _ResolvedTextHash],
    beta_provenance: dm.BetaProvenance,
    normalizer: spk.SpeakerNormalizer,
    counts_by_collection: Mapping[str, tuple[int, int]],
    ordered_chapter_quests: Mapping[int, Sequence[int]],
    speaker_records: list[dm.SpeakerRecord],
    dialogue_line_records: Sequence[dm.DialogueLineRecord],
    collection_records: list[dm.DialogueCollectionRecord],
    chapter_records: list[dm.ChapterRecord],
    activity_records: list[dm.ActivityRecord],
    activity_link_records: list[dm.ActivityLinkRecord],
) -> tuple[
    list[dm.SpeakerRecord],
    list[dm.DialogueCollectionRecord],
    list[dm.ChapterRecord],
    list[dm.ActivityRecord],
    list[dm.ActivityLinkRecord],
    dict[str, frozenset[int]],
    dict[str, tuple[int, ...]],
    dict[int, tuple[str, str]],
]:
    valid_collections_with_lines = {
        cid for cid, (_, line_count) in counts_by_collection.items() if line_count > 0
    }
    analysis = dl.analyze_redacted_beta_dialogue(
        raw,
        is_valid=lambda text_hash: bool(text_hash) and text_hash in resolved_by_hash,
        beta_provenance=beta_provenance,
        valid_collections_with_lines=valid_collections_with_lines,
        normalizer=normalizer,
    )
    if not analysis.redacted_nodes_by_collection:
        return (
            speaker_records,
            collection_records,
            chapter_records,
            activity_records,
            activity_link_records,
            {},
            {},
            {},
        )

    updated_speakers, raw_fallback_ids, id_to_pair = spk.resolve_metadata_fallback_speakers(
        speaker_records, analysis.metadata_speakers_by_collection
    )
    real_speakers_by_coll: dict[str, set[int]] = defaultdict(set)
    for line in dialogue_line_records:
        if line.speaker_id is not None:
            real_speakers_by_coll[line.collection_id].add(line.speaker_id)
    filtered_fallback_ids: dict[str, tuple[int, ...]] = {}
    for cid, sids in raw_fallback_ids.items():
        real_sids = real_speakers_by_coll.get(cid, ())
        remaining = tuple(sid for sid in sids if sid not in real_sids)
        if remaining:
            filtered_fallback_ids[cid] = remaining

    redacted_counts = {
        cid: len(node_ids) for cid, node_ids in analysis.redacted_nodes_by_collection.items()
    }
    updated_collections = [
        msgspec.structs.replace(coll, redacted_line_count=redacted_counts[coll.collection_id])
        if coll.collection_id in redacted_counts
        else coll
        for coll in collection_records
    ]
    existing_cids = {coll.collection_id for coll in updated_collections}

    for anecdote_id in sorted(analysis.withheld_anecdote_ids):
        cid = f"anecdote:{anecdote_id}"
        if cid not in existing_cids and (r_count := redacted_counts.get(cid, 0)) > 0:
            existing_cids.add(cid)
            updated_collections.append(
                dm.DialogueCollectionRecord(
                    collection_id=cid,
                    kind="anecdote",
                    sort_order=anecdote_id,
                    source_id=anecdote_id,
                    redacted_line_count=r_count,
                )
            )
    for anecdote_id in sorted(analysis.redacted_anecdote_ids):
        cid = f"anecdote:{anecdote_id}"
        if (
            cid not in existing_cids
            and (r_count := redacted_counts.get(cid, 0)) > 0
            and (anecdote := raw.anecdotes.get(anecdote_id)) is not None
        ):
            existing_cids.add(cid)
            title_pair = normalizer.resolve_hash(anecdote.title_hash)
            desc_pair = normalizer.resolve_hash(anecdote.desc_hash)
            updated_collections.append(
                dm.DialogueCollectionRecord(
                    collection_id=cid,
                    kind="anecdote",
                    sort_order=anecdote_id,
                    source_id=anecdote_id,
                    title_chs=title_pair[0],
                    title_en=title_pair[1],
                    desc_chs=desc_pair[0],
                    desc_en=desc_pair[1],
                    redacted_line_count=r_count,
                )
            )

    updated_activities = list(activity_records)
    updated_activity_links = list(activity_link_records)
    existing_act_ids = {act.activity_id for act in updated_activities}
    existing_act_links = {
        (link.activity_id, link.target_kind, link.target_id) for link in updated_activity_links
    }
    activities_changed = False
    links_changed = False
    for activity_id in sorted(analysis.redacted_activity_ids):
        cid = f"activity_talk:{activity_id}"
        if (r_count := redacted_counts.get(cid, 0)) <= 0:
            continue
        if (raw_act := raw.activities.get(activity_id)) is None:
            continue
        title_pair = normalizer.resolve_hash(raw_act.name_hash)
        if cid not in existing_cids:
            existing_cids.add(cid)
            updated_collections.append(
                dm.DialogueCollectionRecord(
                    collection_id=cid,
                    kind="activity_talk",
                    sort_order=activity_id,
                    source_id=activity_id,
                    title_chs=title_pair[0],
                    title_en=title_pair[1],
                    redacted_line_count=r_count,
                )
            )
        if activity_id not in existing_act_ids:
            existing_act_ids.add(activity_id)
            updated_activities.append(
                dm.ActivityRecord(
                    activity_id=activity_id, name_chs=title_pair[0], name_en=title_pair[1]
                )
            )
            activities_changed = True
        link_key: tuple[int, ct.ActivityTargetKind, str] = (activity_id, "activity_talk", cid)
        if link_key not in existing_act_links:
            existing_act_links.add(link_key)
            updated_activity_links.append(
                dm.ActivityLinkRecord(
                    activity_id=activity_id, target_kind="activity_talk", target_id=cid
                )
            )
            links_changed = True
    if activities_changed:
        updated_activities.sort(key=lambda item: item.activity_id)
    if links_changed:
        updated_activity_links.sort(
            key=lambda item: (item.activity_id, item.target_kind, item.target_id)
        )

    for cid in sorted(analysis.redacted_talk_type_collections, key=_collection_meta_sort):
        if cid not in existing_cids and (r_count := redacted_counts.get(cid, 0)) > 0:
            existing_cids.add(cid)
            talk_type = cid.split(":", 1)[1]
            updated_collections.append(
                dm.DialogueCollectionRecord(
                    collection_id=cid,
                    kind="talk_type",
                    sort_order=dm.TALK_TYPE_SORT_ORDER.get(talk_type, 99),
                    title_chs=talk_type,
                    title_en=talk_type,
                    redacted_line_count=r_count,
                )
            )
    if (
        analysis.has_redacted_global_dialog
        and "global_dialog" not in existing_cids
        and (r_count := redacted_counts.get("global_dialog", 0)) > 0
    ):
        existing_cids.add("global_dialog")
        updated_collections.append(
            dm.DialogueCollectionRecord(
                collection_id="global_dialog",
                kind="global_dialog",
                sort_order=0,
                title_chs="GlobalDialog",
                title_en="GlobalDialog",
                redacted_line_count=r_count,
            )
        )

    updated_collections.sort(key=lambda coll: _collection_meta_sort(coll.collection_id))
    updated_chapters = [
        msgspec.structs.replace(
            chapter,
            redacted_line_count=sum(
                redacted_counts.get(f"quest:{qid}", 0)
                for qid in ordered_chapter_quests[chapter.chapter_id]
            ),
        )
        for chapter in chapter_records
    ]
    return (
        updated_speakers,
        updated_collections,
        updated_chapters,
        updated_activities,
        updated_activity_links,
        analysis.redacted_nodes_by_collection,
        filtered_fallback_ids,
        id_to_pair,
    )


def _build_snapshot_from_resolved(
    raw: dm.RawDialogueSnapshot,
    resolved_by_hash: Mapping[int, _ResolvedTextHash],
    *,
    subtitle_resolved: Mapping[str, tuple[int | None, int | None]],
    raw_textmap_chs: Mapping[str, str] | None,
    raw_textmap_en: Mapping[str, str] | None,
    manual_textmap_chs: Mapping[str, str] | None,
    manual_textmap_en: Mapping[str, str] | None,
    substitutions: SubstitutionTable | None,
    previous_baseline: dm.DialogueBaselineSnapshot | None,
    beta_provenance: dm.BetaProvenance | None,
) -> dm.DialogueBuildResult:
    assert raw_textmap_chs is not None and raw_textmap_en is not None
    all_convs, conv_by_key = dl.deduplicate_and_link_conversations(
        raw, valid_text_hashes=resolved_by_hash.keys()
    )
    claimed_gd, claimed_rem = dl.collect_claimed_pool_ids(all_convs)

    ordered_lines_by_conv: dict[str, list[ordering.OrderedDialogLine]] = {}
    ordered_reminders_by_conv: dict[str, list[ordering.OrderedReminderLine]] = {}
    active_convs: list[dl.CanonicalConversation] = []
    for conv in all_convs:
        if conv.source_kind == "reminder":
            if conv.reminders:
                ordered_reminders_by_conv[conv.conv_key] = [
                    ordering.OrderedReminderLine(
                        reminder=rem,
                        seq_idx=idx,
                        next_reminder_ids=(
                            (rem.next_reminder_id,) if rem.next_reminder_id is not None else ()
                        ),
                    )
                    for idx, rem in enumerate(conv.reminders)
                ]
                active_convs.append(conv)
        elif ordered_lines := ordering.order_dialog_nodes(
            conv.nodes, conv.nonempty_node_ids, init_dialog_id=conv.default_init_dialog
        ):
            ordered_lines_by_conv[conv.conv_key] = ordered_lines
            active_convs.append(conv)

    nonempty_gd = frozenset(
        node.id for node in raw.global_dialog_nodes if node.content_hash in resolved_by_hash
    )
    nonempty_rem = frozenset(
        reminder.id for reminder in raw.reminders if reminder.content_hash in resolved_by_hash
    )
    global_dialog_components = ordering.split_global_dialog_components(
        raw.global_dialog_nodes, nonempty_gd - claimed_gd
    )
    reminder_components = ordering.split_reminder_components(
        raw.reminders, nonempty_rem - claimed_rem
    )
    normalizer = spk.SpeakerNormalizer(
        raw_textmap_chs=raw_textmap_chs,
        raw_textmap_en=raw_textmap_en,
        manual_textmap_chs=manual_textmap_chs,
        manual_textmap_en=manual_textmap_en,
        substitutions=substitutions,
    )

    quest_convs_map: dict[int, list[dl.CanonicalConversation]] = defaultdict(list)
    anecdote_convs_map: dict[int, list[dl.CanonicalConversation]] = defaultdict(list)
    activity_convs_map: dict[int, list[dl.CanonicalConversation]] = defaultdict(list)
    talk_type_convs_map: dict[str, list[dl.CanonicalConversation]] = defaultdict(list)
    target_maps = {
        "quest": quest_convs_map,
        "anecdote": anecdote_convs_map,
        "activity": activity_convs_map,
    }
    for conv in active_convs:
        if not conv.links:
            talk_type_convs_map[conv.unassociated_collection_id].append(conv)
        else:
            for ref in conv.links:
                target_maps[ref.target_kind][ref.target_id].append(conv)

    codex_chapter_by_quest, codex_sort_by_chapter = dl.build_codex_chapter_maps(raw.quest_codex)
    all_quest_ids = sorted(raw.quests)
    quest_families: dict[int, ct.QuestFamily] = {}
    quest_titles: dict[int, tuple[str, str]] = {}
    quest_descs: dict[int, tuple[str, str]] = {}
    chapter_quests: dict[int, list[int]] = defaultdict(list)
    quest_chapter_by_id: dict[int, int] = {}
    suggest_track_map: dict[int, tuple[int, ...]] = {}
    for quest_id in all_quest_ids:
        quest = raw.quests[quest_id]
        quest_families[quest_id] = (
            _QUEST_TYPE_TO_FAMILY.get(quest.quest_type, "AQ")
            if quest.quest_type is not None
            else "AQ"
        )
        quest_titles[quest_id] = normalizer.resolve_hash(quest.title_hash)
        quest_descs[quest_id] = normalizer.resolve_hash(quest.desc_hash)
        if quest.suggest_track_quests:
            suggest_track_map[quest_id] = quest.suggest_track_quests
        if (
            eff_ch := dl.effective_quest_chapter_id(quest, raw.chapters, codex_chapter_by_quest)
        ) is not None:
            chapter_quests[eff_ch].append(quest_id)
            quest_chapter_by_id[quest_id] = eff_ch

    ordered_chapter_quests = {
        chapter_id: ordering.order_chapter_quests(
            raw.chapters[chapter_id],
            member_ids,
            codex_order=codex_sort_by_chapter.get(chapter_id),
            suggest_track=suggest_track_map,
        )
        for chapter_id, member_ids in chapter_quests.items()
    }
    quest_chapter_seq = {
        quest_id: seq_idx
        for member_ids in ordered_chapter_quests.values()
        for seq_idx, quest_id in enumerate(member_ids)
    }

    quest_conv_order: dict[int, list[tuple[str, int | None]]] = {}
    subquest_records: list[dm.SubquestRecord] = []
    sub_order_by_quest: dict[int, dict[int, int]] = {}
    sub_to_quest: dict[int, int] = {}
    seen_sub_ids: set[int] = set()
    for quest_id in all_quest_ids:
        quest_binoutput = raw.quest_binoutputs.get(quest_id)
        unique_subs: list[dm.RawSubquest] = []
        seen_in_quest: set[int] = set()
        for subquest in quest_binoutput.subquests if quest_binoutput is not None else ():
            if subquest.sub_id in seen_in_quest:
                continue
            seen_in_quest.add(subquest.sub_id)
            if subquest.sub_id in seen_sub_ids:
                logger.warning(
                    "Duplicate subquest_id %d across quests; skipping in quest_id=%d",
                    subquest.sub_id,
                    quest_id,
                )
                continue
            seen_sub_ids.add(subquest.sub_id)
            unique_subs.append(subquest)

        sorted_subs = sorted(unique_subs, key=lambda sub: (sub.order, sub.sub_id))
        subquest_has_desc: dict[int, bool] = {}
        quest_sub_orders: dict[int, int] = {}
        for subquest in sorted_subs:
            desc_chs, desc_en = normalizer.resolve_hash(subquest.desc_hash)
            step_chs, step_en = normalizer.resolve_hash(subquest.step_desc_hash)
            subquest_has_desc[subquest.sub_id] = bool(desc_chs or desc_en or step_chs or step_en)
            quest_sub_orders[subquest.sub_id] = subquest.order
            sub_to_quest[subquest.sub_id] = quest_id
            subquest_records.append(
                dm.SubquestRecord(
                    subquest_id=subquest.sub_id,
                    quest_id=quest_id,
                    sub_order=subquest.order,
                    desc_chs=desc_chs,
                    desc_en=desc_en,
                    step_desc_chs=step_chs,
                    step_desc_en=step_en,
                )
            )
        sub_order_by_quest[quest_id] = quest_sub_orders

        q_convs = quest_convs_map.get(quest_id)
        if not q_convs:
            quest_conv_order[quest_id] = []
            continue
        conv_inputs: list[ordering.QuestConversationInput] = []
        finish_map: dict[int, list[str]] = defaultdict(list)
        seen_conv_keys: set[str] = set()
        for conv in q_convs:
            if conv.conv_key in seen_conv_keys:
                continue
            seen_conv_keys.add(conv.conv_key)
            init_dialog = (
                conv.reminders[0].id
                if conv.source_kind == "reminder"
                else _effective_init_dialog_id(conv, ordered_lines_by_conv[conv.conv_key])
            )
            conv_inputs.append(
                ordering.QuestConversationInput(
                    conv_key=conv.conv_key,
                    talk_id=conv.talk_id,
                    init_dialog_id=init_dialog,
                    coop_sub_id=conv.coop_sub_id,
                    quest_links=tuple(conv.quest_links_by_quest.get(quest_id, ())),
                    codex_sub_id=conv.codex_sub_by_quest.get(quest_id),
                    codex_order=conv.codex_pos_by_quest.get(quest_id),
                )
            )
            for done_sub in conv.finish_subs_by_quest.get(quest_id, ()):
                finish_map[done_sub].append(conv.conv_key)
        attributed = ordering.attribute_and_order_quest_conversations(
            sorted_subs,
            conv_inputs,
            finish_cond_conv_map=finish_map,
            subquest_has_desc=subquest_has_desc,
        )
        quest_conv_order[quest_id] = [(item.conv_key, item.subquest_id) for item in attributed]

    quest_primary_activity, activity_records, activity_link_records = _aggregate_activities(
        raw,
        all_quest_ids,
        ordered_chapter_quests,
        quest_chapter_by_id,
        activity_convs_map,
        normalizer,
    )
    quest_records = [
        dm.QuestRecord(
            quest_id=quest_id,
            collection_id=f"quest:{quest_id}",
            chapter_id=quest_chapter_by_id.get(quest_id),
            chapter_seq_idx=quest_chapter_seq.get(quest_id, 0),
            series=raw.quests[quest_id].series,
            quest_tag=raw.quests[quest_id].quest_tag,
            activity_id=quest_primary_activity.get(quest_id),
        )
        for quest_id in all_quest_ids
    ]
    quest_subtitle_records = _build_quest_subtitles(
        raw, sub_order_by_quest, sub_to_quest, subtitle_resolved
    )

    missing_sort_id = 1 << 62

    def fallback_key(conv_key: str) -> tuple[int, int, str]:
        conv = conv_by_key[conv_key]
        init_id = (
            conv.reminders[0].id
            if conv.source_kind == "reminder"
            else _effective_init_dialog_id(conv, ordered_lines_by_conv[conv_key])
        )
        return (
            conv.talk_id if conv.talk_id is not None else missing_sort_id,
            init_id,
            conv_key,
        )

    def link_meta(
        conv: dl.CanonicalConversation, target_kind: str, target_id: int
    ) -> tuple[str, int | None]:
        for ref in conv.links:
            if ref.target_kind == target_kind and ref.target_id == target_id:
                return ref.link_source, ref.init_dialog
        return "unassociated", conv.default_init_dialog

    entries_by_collection: dict[str, list[_CollectionEntry]] = {}
    for quest_id in all_quest_ids:
        entries_by_collection[f"quest:{quest_id}"] = [
            (conv_key, sub_id, *link_meta(conv_by_key[conv_key], "quest", quest_id))
            for conv_key, sub_id in quest_conv_order[quest_id]
        ]
    for target_id in sorted(activity_convs_map):
        conv_keys = sorted(
            {conv.conv_key for conv in activity_convs_map[target_id]}, key=fallback_key
        )
        entries_by_collection[f"activity_talk:{target_id}"] = [
            (conv_key, None, *link_meta(conv_by_key[conv_key], "activity", target_id))
            for conv_key in conv_keys
        ]
    for target_id in sorted(anecdote_convs_map):
        conv_keys = sorted(
            {conv.conv_key for conv in anecdote_convs_map[target_id]}, key=fallback_key
        )
        entries_by_collection[f"anecdote:{target_id}"] = [
            (conv_key, None, *link_meta(conv_by_key[conv_key], "anecdote", target_id))
            for conv_key in conv_keys
        ]
    for collection_id in sorted(talk_type_convs_map):
        conv_keys = sorted(
            {conv.conv_key for conv in talk_type_convs_map[collection_id]}, key=fallback_key
        )
        entries_by_collection[collection_id] = [
            (conv_key, None, "unassociated", None) for conv_key in conv_keys
        ]

    conversation_records: list[dm.ConversationRecord] = []
    counts_by_collection: dict[str, tuple[int, int]] = defaultdict(lambda: (0, 0))
    staged_lines: list[_StagedLine] = []
    staged_signals: list[spk.ResolvedLineSignals] = []
    signal_cache: dict[_DialogSignalKey, spk.ResolvedLineSignals] = {}
    reminder_signal_cache: dict[int | None, spk.ResolvedLineSignals] = {}
    override_cache: dict[tuple[str, int], list[ordering.OrderedDialogLine]] = {}

    def add_conversation(
        conv_key: str,
        collection_id: str,
        source_kind: ct.ConversationSourceKind,
        link_source: str,
        init_dialog_id: int | None,
        seq_idx: int,
        line_count: int,
        *,
        subquest_id: int | None = None,
        talk_id: int | None = None,
        talk_type: str | None = None,
    ) -> int:
        conversation_id = len(conversation_records) + 1
        conversation_records.append(
            dm.ConversationRecord(
                conversation_id=conversation_id,
                conv_key=conv_key,
                collection_id=collection_id,
                subquest_id=subquest_id,
                source_kind=source_kind,
                link_source=link_source,
                talk_id=talk_id,
                talk_type=talk_type,
                init_dialog_id=init_dialog_id,
                seq_idx=seq_idx,
                line_count=line_count,
            )
        )
        return conversation_id

    def stage_dialog_lines(
        conversation_id: int,
        collection_id: str,
        ordered_lines: Sequence[ordering.OrderedDialogLine],
    ) -> None:
        for ordered_line in ordered_lines:
            node = ordered_line.node
            assert node.content_hash is not None
            key: _DialogSignalKey = (
                node.talk_role_type,
                node.talk_role_id,
                node.role_name_hash,
                node.title_hash,
            )
            if (signal := signal_cache.get(key)) is None:
                signal = signal_cache[key] = spk.resolve_line_signals(
                    normalizer=normalizer,
                    npcs=raw.npcs,
                    gadgets=raw.gadgets,
                    talk_role_type=node.talk_role_type,
                    talk_role_id=node.talk_role_id,
                    role_name_hash=node.role_name_hash,
                    title_hash=node.title_hash,
                )
            staged_signals.append(signal)
            next_json = ordering.encode_dialog_id_list(ordered_line.next_dialog_ids)
            staged_lines.append(
                (
                    conversation_id,
                    collection_id,
                    ordered_line.seq_idx,
                    node.id,
                    node.content_hash,
                    next_json,
                    ordered_line.is_choice,
                )
            )

    def stage_reminder_lines(
        conversation_id: int,
        collection_id: str,
        comp_reminders: Sequence[ordering.OrderedReminderLine],
    ) -> None:
        for ordered_reminder in comp_reminders:
            reminder = ordered_reminder.reminder
            assert reminder.content_hash is not None
            if (signal := reminder_signal_cache.get(reminder.speaker_hash)) is None:
                signal = reminder_signal_cache[reminder.speaker_hash] = spk.resolve_line_signals(
                    normalizer=normalizer,
                    npcs=raw.npcs,
                    gadgets=raw.gadgets,
                    talk_role_type=spk.TALK_ROLE_REMINDER,
                    talk_role_id=None,
                    reminder_speaker_hash=reminder.speaker_hash,
                )
            staged_signals.append(signal)
            next_json = ordering.encode_dialog_id_list(ordered_reminder.next_reminder_ids)
            staged_lines.append(
                (
                    conversation_id,
                    collection_id,
                    ordered_reminder.seq_idx,
                    reminder.id,
                    reminder.content_hash,
                    next_json,
                    False,
                )
            )

    for collection_id in sorted(entries_by_collection, key=_collection_meta_sort):
        coll_line_count = 0
        entries = entries_by_collection[collection_id]
        for seq_idx, (conv_key, sub_id, link_source, link_init) in enumerate(entries):
            conv = conv_by_key[conv_key]
            global_conv_key = f"{collection_id}/{conv_key}"
            if conv.source_kind == "reminder":
                ordered_rems = ordered_reminders_by_conv[conv_key]
                coll_line_count += len(ordered_rems)
                conversation_id = add_conversation(
                    global_conv_key,
                    collection_id,
                    "reminder",
                    link_source,
                    ordered_rems[0].reminder.id,
                    seq_idx,
                    len(ordered_rems),
                    subquest_id=sub_id,
                    talk_id=None,
                    talk_type=None,
                )
                stage_reminder_lines(conversation_id, collection_id, ordered_rems)
                continue
            if link_init is not None and link_init != conv.default_init_dialog:
                if (ordered_lines := override_cache.get((conv_key, link_init))) is None:
                    ordered_lines = override_cache[(conv_key, link_init)] = (
                        ordering.order_dialog_nodes(
                            conv.nodes, conv.nonempty_node_ids, init_dialog_id=link_init
                        )
                    )
            else:
                ordered_lines = ordered_lines_by_conv[conv_key]
            coll_line_count += len(ordered_lines)
            conversation_id = add_conversation(
                global_conv_key,
                collection_id,
                conv.source_kind,
                link_source,
                _effective_init_dialog_id(conv, ordered_lines, link_init),
                seq_idx,
                len(ordered_lines),
                subquest_id=sub_id,
                talk_id=conv.talk_id,
                talk_type=conv.talk_type,
            )
            stage_dialog_lines(conversation_id, collection_id, ordered_lines)
        counts_by_collection[collection_id] = (len(entries), coll_line_count)

    if global_dialog_components:
        for seq_idx, comp_lines in enumerate(global_dialog_components):
            first_node_id = comp_lines[0].node.id
            conversation_id = add_conversation(
                f"global_dialog/{first_node_id}",
                "global_dialog",
                "global_dialog",
                "global_dialog",
                first_node_id,
                seq_idx,
                len(comp_lines),
            )
            stage_dialog_lines(conversation_id, "global_dialog", comp_lines)
        counts_by_collection["global_dialog"] = (
            len(global_dialog_components),
            sum(len(comp) for comp in global_dialog_components),
        )

    if reminder_components:
        for seq_idx, comp_reminders in enumerate(reminder_components):
            first_rem_id = comp_reminders[0].reminder.id
            conversation_id = add_conversation(
                f"reminder/{first_rem_id}",
                "reminder",
                "reminder",
                "reminder",
                first_rem_id,
                seq_idx,
                len(comp_reminders),
            )
            stage_reminder_lines(conversation_id, "reminder", comp_reminders)
        counts_by_collection["reminder"] = (
            len(reminder_components),
            sum(len(comp) for comp in reminder_components),
        )

    speaker_records, unified_speakers = spk.unify_speakers(
        staged_signals,
        unique_signals=itertools.chain(signal_cache.values(), reminder_signal_cache.values()),
    )
    dialogue_line_records = [
        dm.DialogueLineRecord(
            line_id=line_id,
            conversation_id=conversation_id,
            collection_id=collection_id,
            seq_idx=seq_idx,
            dialog_node_id=node_id,
            text_key=resolved_by_hash[content_hash][0],
            doc_id_chs=resolved_by_hash[content_hash][1],
            doc_id_en=resolved_by_hash[content_hash][2],
            speaker_id=unified.speaker_id,
            override_speaker_id=unified.override_speaker_id,
            title_speaker_id=unified.title_speaker_id,
            talk_role_type=unified.talk_role_type,
            talk_role_id=unified.talk_role_id,
            is_choice=is_choice,
            next_dialog_ids_json=next_json,
        )
        for line_id, (
            (conversation_id, collection_id, seq_idx, node_id, content_hash, next_json, is_choice),
            unified,
        ) in enumerate(zip(staged_lines, unified_speakers, strict=True), start=1)
    ]

    chapter_records: list[dm.ChapterRecord] = []
    for chapter_id in sorted(ordered_chapter_quests):
        chapter = raw.chapters[chapter_id]
        member_ids = ordered_chapter_quests[chapter_id]
        title_pair = normalizer.resolve_hash(chapter.title_hash)
        num_pair = normalizer.resolve_hash(chapter.num_hash)
        img_pair = normalizer.resolve_hash(chapter.image_title_hash)
        family = _select_chapter_primary_family(
            chapter, member_ids, quest_families, quest_titles, title_pair
        )
        ch_conv_count = sum(counts_by_collection[f"quest:{qid}"][0] for qid in member_ids)
        ch_line_count = sum(counts_by_collection[f"quest:{qid}"][1] for qid in member_ids)
        chapter_records.append(
            dm.ChapterRecord(
                chapter_id=chapter_id,
                quest_family=family,
                chapter_style=chapter.style,
                group_id=chapter.group_id,
                image_title_chs=img_pair[0],
                image_title_en=img_pair[1],
                num_chs=num_pair[0],
                num_en=num_pair[1],
                title_chs=title_pair[0],
                title_en=title_pair[1],
                quest_count=len(member_ids),
                conversation_count=ch_conv_count,
                line_count=ch_line_count,
            )
        )

    collection_records: list[dm.DialogueCollectionRecord] = []

    def add_collection(
        collection_id: str,
        kind: ct.CollectionKind,
        *,
        quest_family: ct.QuestFamily | None = None,
        sort_order: int | None = None,
        source_id: int | None = None,
        title: tuple[str, str] = ("", ""),
        desc: tuple[str, str] = ("", ""),
    ) -> None:
        conv_count, line_count = counts_by_collection[collection_id]
        collection_records.append(
            dm.DialogueCollectionRecord(
                collection_id=collection_id,
                kind=kind,
                quest_family=quest_family,
                sort_order=(source_id or 0) if sort_order is None else sort_order,
                source_id=source_id,
                title_chs=title[0],
                title_en=title[1],
                desc_chs=desc[0],
                desc_en=desc[1],
                line_count=line_count,
                conversation_count=conv_count,
            )
        )

    for quest_id in all_quest_ids:
        add_collection(
            f"quest:{quest_id}",
            "quest",
            quest_family=quest_families[quest_id],
            source_id=quest_id,
            title=quest_titles[quest_id],
            desc=quest_descs[quest_id],
        )
    for activity_id in sorted(activity_convs_map):
        add_collection(
            f"activity_talk:{activity_id}",
            "activity_talk",
            source_id=activity_id,
            title=normalizer.resolve_hash(raw.activities[activity_id].name_hash),
        )
    for anecdote_id in sorted(anecdote_convs_map):
        anecdote = raw.anecdotes[anecdote_id]
        add_collection(
            f"anecdote:{anecdote_id}",
            "anecdote",
            source_id=anecdote_id,
            title=normalizer.resolve_hash(anecdote.title_hash),
            desc=normalizer.resolve_hash(anecdote.desc_hash),
        )
    for collection_id in sorted(talk_type_convs_map, key=_collection_meta_sort):
        talk_type = collection_id.split(":", 1)[1]
        add_collection(
            collection_id,
            "talk_type",
            sort_order=dm.TALK_TYPE_SORT_ORDER.get(talk_type, 99),
            title=(talk_type, talk_type),
        )
    if global_dialog_components:
        add_collection("global_dialog", "global_dialog", title=("GlobalDialog", "GlobalDialog"))
    if reminder_components:
        add_collection("reminder", "reminder", title=("Reminder", "Reminder"))

    redacted_nodes_by_collection: dict[str, frozenset[int]] = {}
    fallback_speaker_ids_by_collection: dict[str, tuple[int, ...]] = {}
    speaker_pair_by_id: dict[int, tuple[str, str]] = {}
    if beta_provenance is not None:
        (
            speaker_records,
            collection_records,
            chapter_records,
            activity_records,
            activity_link_records,
            redacted_nodes_by_collection,
            fallback_speaker_ids_by_collection,
            speaker_pair_by_id,
        ) = _attach_redacted_metadata(
            raw=raw,
            resolved_by_hash=resolved_by_hash,
            beta_provenance=beta_provenance,
            normalizer=normalizer,
            counts_by_collection=counts_by_collection,
            ordered_chapter_quests=ordered_chapter_quests,
            speaker_records=speaker_records,
            dialogue_line_records=dialogue_line_records,
            collection_records=collection_records,
            chapter_records=chapter_records,
            activity_records=activity_records,
            activity_link_records=activity_link_records,
        )

    changelog_collections, changelog_speakers, changelog_new_line_ids = compute_dialogue_changelog(
        collections=collection_records,
        conversations=conversation_records,
        dialogue_lines=dialogue_line_records,
        baseline=previous_baseline,
        redacted_nodes_by_collection=redacted_nodes_by_collection,
        fallback_speaker_ids_by_collection=fallback_speaker_ids_by_collection,
        speaker_pair_by_id=speaker_pair_by_id,
    )
    return dm.DialogueBuildResult(
        version=raw.version,
        previous_version=previous_baseline.version if previous_baseline is not None else None,
        speakers=speaker_records,
        activities=activity_records,
        activity_links=activity_link_records,
        chapters=chapter_records,
        collections=collection_records,
        quests=quest_records,
        subquests=subquest_records,
        quest_subtitles=quest_subtitle_records,
        conversations=conversation_records,
        dialogue_lines=dialogue_line_records,
        collection_speaker_counts=spk.build_collection_speaker_counts(
            dialogue_line_records,
            fallback_speaker_ids_by_collection=fallback_speaker_ids_by_collection,
        ),
        changelog_collections=changelog_collections,
        changelog_speakers=changelog_speakers,
        changelog_new_line_ids=changelog_new_line_ids,
    )
