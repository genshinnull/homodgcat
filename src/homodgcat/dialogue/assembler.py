from __future__ import annotations

import contextlib
import gc
import itertools
import logging
import operator
from collections import Counter, defaultdict
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import cast

import msgspec

from homodgcat.bundle import models as bm
from homodgcat.bundle.models import VOICE_NS_DIALOG, VOICE_NS_REMINDER
from homodgcat.config.models import SubstitutionTable
from homodgcat.core import types as ct
from homodgcat.dialogue import dedup_link as dl
from homodgcat.dialogue import models as dm
from homodgcat.dialogue import ordering
from homodgcat.dialogue import speakers as spk
from homodgcat.dialogue import voice as dv

logger = logging.getLogger(__name__)

type _CollectionEntry = tuple[str, int | None, str, int | None]
type _ResolvedTextHash = tuple[str, int | None, int | None]
type _DialogSignalKey = tuple[str | None, str | None, int | None, int | None]
type _StagedLine = tuple[int, str, int, int, int, str, bool]
type _ExpandedRedacted = tuple[
    dl.RedactedTalkCandidate,
    list[ordering.OrderedDialogLine] | None,
    list[ordering.OrderedReminderLine] | None,
    int,
]

_QUEST_TYPE_TO_FAMILY: dict[str, ct.QuestFamily] = {family: family for family in ct.QUEST_FAMILIES}
_CHAPTER_STYLE_FAMILIES: dict[str, tuple[ct.QuestFamily, ...]] = {
    "CHAPTER_STYLE_TYPE_PERSONALLINE": ("LQ",),
    "CHAPTER_STYLE_TYPE_TRIBAL": ("LQ",),
    "CHAPTER_STYLE_TYPE_COOP_QUEST": ("LQ",),
    "CHAPTER_STYLE_TYPE_WORLD_QUEST_RANK_ZERO": ("WQ",),
    "CHAPTER_STYLE_TYPE_ACTIVITY_QUEST": ("EQ", "WQ"),
}
_QUEST_CONTENT_FINISH_PLOT = "QUEST_CONTENT_FINISH_PLOT"
_QUEST_COND_IS_DAYTIME = "QUEST_COND_IS_DAYTIME"
_QUEST_COND_AVATAR_FETTER_GT = "QUEST_COND_AVATAR_FETTER_GT"
_QUEST_COND_AVATAR_FETTER_EQ = "QUEST_COND_AVATAR_FETTER_EQ"
_QUEST_COND_PLAYER_CURRENT_AVATAR = "QUEST_COND_PLAYER_CURRENT_AVATAR"
_QUEST_COND_PLAYER_TEAM_CONTAINS_AVATAR = "QUEST_COND_PLAYER_TEAM_CONTAINS_AVATAR"
_CONDITION_KIND_ORDER: dict[ct.ConditionBadgeKind, int] = {
    "quest_complete": 0,
    "quest_active": 1,
    "fetter_level": 2,
    "active_avatar": 3,
    "time_day": 4,
    "time_night": 5,
}
_PLACEHOLDER_PAIMON_ROLE_ID = "1005"
_MISSING_SORT_ID = 1 << 62
_HOMEWORLD_FURNITURE_SORT_OFFSET = 1_000_000
_HOMEWORLD_NPC_SORT_OFFSET = 100
_GET_LINE_TEXT_KEY = operator.attrgetter("text_key")
_GET_LINE_NODE_ID = operator.attrgetter("dialog_node_id")


@contextlib.contextmanager
def _suspend_gc() -> Generator[None]:
    if was_enabled := gc.isenabled():
        gc.disable()
    try:
        yield
    finally:
        if was_enabled:
            gc.enable()


def _source_ns_of(source_kind: ct.ConversationSourceKind) -> int:
    return VOICE_NS_REMINDER if source_kind == "reminder" else VOICE_NS_DIALOG


def _build_conv_voice_sig(
    source_kind: ct.ConversationSourceKind,
    node_ids: Iterable[int],
    voice_refs_by_key: Mapping[tuple[int, int], tuple[dm.DialogueVoiceRefRecord, ...]],
) -> ordering.VoiceSignature | None:
    if not voice_refs_by_key:
        return None
    source_ns = _source_ns_of(source_kind)
    source_files: list[str] = []
    for nid in node_ids:
        if refs := voice_refs_by_key.get((source_ns, nid)):
            source_files.append(refs[0].source_file)
    return ordering.build_voice_signature(source_files) if source_files else None


def _build_conv_voice_sig_from_files(
    source_kind: ct.ConversationSourceKind,
    node_ids: Iterable[int],
    voice_file_dialog: Mapping[int, str],
    voice_file_reminder: Mapping[int, str],
) -> ordering.VoiceSignature | None:
    file_map = voice_file_reminder if source_kind == "reminder" else voice_file_dialog
    if not file_map:
        return None
    get_file = file_map.get
    source_files = [sf for nid in node_ids if (sf := get_file(nid))]
    return ordering.build_voice_signature(source_files) if source_files else None


def _compute_voiced_line_ids(
    conversations: Sequence[dm.ConversationRecord],
    dialogue_lines: Sequence[dm.DialogueLineRecord],
    voice_refs_by_key: Mapping[tuple[int, int], tuple[dm.DialogueVoiceRefRecord, ...]],
) -> set[int]:
    if not voice_refs_by_key:
        return set()
    voiced_dialog_ids: set[int] = set()
    voiced_reminder_ids: set[int] = set()
    for source_ns, node_id in voice_refs_by_key:
        if source_ns == VOICE_NS_REMINDER:
            voiced_reminder_ids.add(node_id)
        else:
            voiced_dialog_ids.add(node_id)
    reminder_conv_ids = {
        conv.conversation_id for conv in conversations if conv.source_kind == "reminder"
    }
    if not reminder_conv_ids:
        return {line.line_id for line in dialogue_lines if line.dialog_node_id in voiced_dialog_ids}
    return {
        line.line_id
        for line in dialogue_lines
        if (
            line.dialog_node_id in voiced_reminder_ids
            if line.conversation_id in reminder_conv_ids
            else line.dialog_node_id in voiced_dialog_ids
        )
    }


def _parse_collection_meta(collection_id: str) -> tuple[ct.CollectionKind, int, int | None]:
    if collection_id == "global_dialog":
        return ("global_dialog", 0, None)
    if collection_id == "reminder":
        return ("reminder", 0, None)
    prefix, sep, rest = collection_id.partition(":")
    if not sep:
        return ("reminder", 0, None)
    if prefix == "quest":
        qid = int(rest)
        return ("quest", qid, qid)
    if prefix == "anecdote":
        aid = int(rest)
        return ("anecdote", aid, aid)
    if prefix == "activity_talk":
        act_id = int(rest)
        return ("activity_talk", act_id, act_id)
    if prefix == "homeworld":
        if rest.startswith("furniture:"):
            fid = int(rest.split(":", 1)[1])
            return ("homeworld", _HOMEWORLD_FURNITURE_SORT_OFFSET + fid, fid)
        nid = int(rest)
        return ("homeworld", _HOMEWORLD_NPC_SORT_OFFSET + nid, nid)
    if prefix == "gcg":
        nid = int(rest)
        return ("gcg", nid, nid)
    if prefix == "role_combat":
        nid = int(rest)
        return ("role_combat", 0 if nid == dl.WOLFY_NPC_ID else nid, nid)
    if prefix == "npc":
        nid = int(rest)
        return ("npc", nid, nid)
    return ("talk_type", dm.TALK_TYPE_SORT_ORDER.get(rest, 99), None)


def _collection_meta_sort(collection_id: str) -> tuple[int, int, str]:
    kind, sort_order, _ = _parse_collection_meta(collection_id)
    return (ct.COLLECTION_KIND_ORDER[kind], sort_order, collection_id)


def _most_frequent_role_name(
    nodes: Iterable[dm.RawDialogNode],
    normalizer: spk.SpeakerNormalizer,
) -> tuple[str, str]:
    counts: Counter[tuple[str, str]] = Counter()
    for node in nodes:
        if node.role_name_hash is not None:
            pair = normalizer.resolve_hash(node.role_name_hash)
            if pair[0] or pair[1]:
                counts[pair] += 1
    if not counts:
        return ("", "")
    return min(counts.items(), key=lambda item: (-item[1], item[0]))[0]


def _resolve_gadget_prop_label(
    ordered_lines: Sequence[ordering.OrderedDialogLine],
    raw: dm.RawDialogueSnapshot,
    normalizer: spk.SpeakerNormalizer,
) -> tuple[str, str]:
    role_pair = _most_frequent_role_name((line.node for line in ordered_lines), normalizer)
    if role_pair[0] or role_pair[1]:
        return role_pair
    gadget_counts: Counter[tuple[str, str]] = Counter()
    for line in ordered_lines:
        raw_role_id = (line.node.talk_role_id or "").strip()
        if not raw_role_id or not raw_role_id.isascii() or not raw_role_id.isdigit():
            continue
        if (gadget := raw.gadgets.get(int(raw_role_id))) is not None and gadget.name_hash:
            pair = normalizer.resolve_hash(gadget.name_hash)
            if pair[0] or pair[1]:
                gadget_counts[pair] += 1
    if not gadget_counts:
        return ("", "")
    return min(gadget_counts.items(), key=lambda item: (-item[1], item[0]))[0]


def _resolve_collection_title_desc(
    collection_id: str,
    raw: dm.RawDialogueSnapshot,
    normalizer: spk.SpeakerNormalizer,
) -> tuple[tuple[str, str], tuple[str, str]]:
    kind, _, source_id = _parse_collection_meta(collection_id)
    if kind == "homeworld":
        if collection_id.startswith("homeworld:furniture:") and source_id is not None:
            if (furn := raw.homeworld_furniture.get(source_id)) is not None:
                return (
                    normalizer.resolve_hash(furn.name_hash),
                    normalizer.resolve_hash(furn.desc_hash),
                )
            return ("", ""), ("", "")
        if source_id is not None:
            if (npc := raw.npcs.get(source_id)) is not None:
                pair = normalizer.resolve_hash(npc.name_hash)
                if pair[0] or pair[1]:
                    return pair, ("", "")
            if (
                (hw_npc := raw.homeworld_npcs.get(source_id)) is not None
                and hw_npc.avatar_id is not None
                and (avatar := raw.avatars.get(hw_npc.avatar_id)) is not None
            ):
                return normalizer.resolve_hash(avatar.name_hash), ("", "")
            return ("", ""), ("", "")
    if kind in ("gcg", "role_combat", "npc") and source_id is not None:
        if (npc := raw.npcs.get(source_id)) is not None:
            return normalizer.resolve_hash(npc.name_hash), ("", "")
        return ("", ""), ("", "")
    if kind == "talk_type":
        label = collection_id.split(":", 1)[1]
        return (label, label), ("", "")
    return ("", ""), ("", "")


def _extract_condition_badges_json(
    begin_conds: Sequence[dm.RawBeginCond],
    begin_cond_comb: str | None,
    *,
    collection_id: str,
    raw: dm.RawDialogueSnapshot,
    sub_to_quest: Mapping[int, int],
    quest_titles: Mapping[int, tuple[str, str]],
    normalizer: spk.SpeakerNormalizer,
) -> str:
    if not begin_conds or (begin_cond_comb or "").strip() == "LOGIC_NOT":
        return ""
    badges: set[bm.StoredConditionBadge] = set()
    for cond in begin_conds:
        ctype = cond.type
        if ctype == ordering.QUEST_COND_STATE_EQUAL and len(cond.param) >= 2:
            raw_id = cond.param[0].strip()
            raw_state = cond.param[1].strip()
            if (
                raw_state not in (ordering.QUEST_STATE_UNFINISHED, ordering.QUEST_STATE_FINISHED)
                or not raw_id
                or not raw_id.isascii()
                or not raw_id.isdigit()
            ):
                continue
            id0 = int(raw_id)
            qid = sub_to_quest.get(id0, id0)
            if qid not in raw.quests or collection_id == f"quest:{qid}":
                continue
            q_chs, q_en = quest_titles.get(qid, ("", ""))
            if not q_chs and not q_en:
                continue
            badge_kind: ct.ConditionBadgeKind = (
                "quest_complete" if raw_state == ordering.QUEST_STATE_FINISHED else "quest_active"
            )
            badges.add(bm.StoredConditionBadge(kind=badge_kind, quest_id=qid))
        elif ctype == _QUEST_COND_IS_DAYTIME and len(cond.param) >= 1:
            flag = cond.param[0].strip()
            if flag == "1":
                badges.add(bm.StoredConditionBadge(kind="time_day"))
            elif flag == "0":
                badges.add(bm.StoredConditionBadge(kind="time_night"))
        elif ctype == _QUEST_COND_AVATAR_FETTER_GT and len(cond.param) >= 2:
            raw_lv = cond.param[1].strip()
            if raw_lv and raw_lv.isascii() and raw_lv.isdigit():
                badges.add(bm.StoredConditionBadge(kind="fetter_level", level=int(raw_lv) + 1))
        elif ctype == _QUEST_COND_AVATAR_FETTER_EQ and len(cond.param) >= 2:
            raw_lv = cond.param[1].strip()
            if raw_lv and raw_lv.isascii() and raw_lv.isdigit():
                badges.add(bm.StoredConditionBadge(kind="fetter_level", level=int(raw_lv)))
        elif (
            ctype in (_QUEST_COND_PLAYER_CURRENT_AVATAR, _QUEST_COND_PLAYER_TEAM_CONTAINS_AVATAR)
            and len(cond.param) >= 1
        ):
            raw_av = cond.param[0].strip()
            if (
                raw_av
                and raw_av.isascii()
                and raw_av.isdigit()
                and (av_id := int(raw_av)) > 0
                and (avatar := raw.avatars.get(av_id)) is not None
            ):
                av_chs, av_en = normalizer.resolve_hash(avatar.name_hash)
                if av_chs or av_en:
                    badges.add(
                        bm.StoredConditionBadge(
                            kind="active_avatar", label_chs=av_chs, label_en=av_en
                        )
                    )
                    continue
            badges.add(bm.StoredConditionBadge(kind="active_avatar"))

    if not badges:
        return ""
    ordered = sorted(
        badges,
        key=lambda b: (
            _CONDITION_KIND_ORDER[b.kind],
            b.quest_id or 0,
            b.level or 0,
            b.label_chs,
            b.label_en,
        ),
    )
    return bm.encode_condition_badges(ordered)


def _extra_baseline_line_ids(
    baseline: dm.DialogueBaselineSnapshot,
) -> tuple[set[int], set[int]]:
    extra_dialog_ids: set[int] = set()
    extra_reminder_ids: set[int] = set()
    if baseline.line_keys:
        dialog_keys = baseline.dialog_text_keys
        reminder_keys = baseline.reminder_text_keys
        for source_kind, node_id in baseline.line_keys:
            if source_kind == "reminder":
                if node_id not in reminder_keys:
                    extra_reminder_ids.add(node_id)
            elif node_id not in dialog_keys:
                extra_dialog_ids.add(node_id)
    return extra_dialog_ids, extra_reminder_ids


def _finalize_changelog_records(
    *,
    collections: Sequence[dm.DialogueCollectionRecord],
    baseline: dm.DialogueBaselineSnapshot,
    counts_by_coll: Mapping[str, list[int]],
    changelog_lines: list[dm.DialogueChangelogLineRecord],
    changed_pairs: Sequence[tuple[dm.DialogueLineRecord, dm.DialogueChangelogLineRecord]],
    voiced_line_ids: AbstractSet[int] | None,
    fallback_speaker_ids_by_collection: Mapping[str, Sequence[int]] | None,
) -> tuple[
    list[dm.DialogueChangelogLineRecord],
    list[dm.DialogueChangelogCollectionRecord],
    list[dm.DialogueChangelogSpeakerRecord],
]:
    fallback_map = fallback_speaker_ids_by_collection or {}
    bounded_ids = baseline.bounded_collection_ids
    bounded_kinds = ct.BOUNDED_COLLECTION_KINDS
    changelog_collections: list[dm.DialogueChangelogCollectionRecord] = []
    changelog_fallback_speakers: dict[str, list[int]] = {}
    for coll in collections:
        cid = coll.collection_id
        counts = counts_by_coll.get(cid)
        redacted_count = coll.redacted_line_count
        if counts is None:
            if not redacted_count:
                continue
            new_chs = new_en = mod_chs = mod_en = 0
        else:
            new_chs, new_en, mod_chs, mod_en = counts
        is_new_collection = coll.kind in bounded_kinds and cid not in bounded_ids
        changelog_collections.append(
            dm.DialogueChangelogCollectionRecord(
                collection_id=cid,
                is_new_collection=is_new_collection,
                new_line_count_chs=new_chs,
                new_line_count_en=new_en,
                modified_line_count_chs=mod_chs,
                modified_line_count_en=mod_en,
                redacted_line_count=redacted_count,
            )
        )
        if redacted_count > 0 and (fallback_ids := fallback_map.get(cid)):
            changelog_fallback_speakers[cid] = list(fallback_ids)
    changelog_lines.sort(key=operator.attrgetter("line_id"))
    changelog_collections.sort(key=operator.attrgetter("collection_id"))
    return (
        changelog_lines,
        changelog_collections,
        spk.build_changelog_speaker_counts(
            changed_pairs,
            voiced_line_ids=voiced_line_ids,
            fallback_speaker_ids_by_collection=changelog_fallback_speakers,
        ),
    )


def compute_dialogue_changelog(
    *,
    collections: Sequence[dm.DialogueCollectionRecord],
    conversations: Sequence[dm.ConversationRecord],
    dialogue_lines: Sequence[dm.DialogueLineRecord],
    baseline: dm.DialogueBaselineSnapshot | None,
    baseline_doc_id_by_key_chs: Mapping[str, int] | None = None,
    baseline_doc_id_by_key_en: Mapping[str, int] | None = None,
    voiced_line_ids: AbstractSet[int] | None = None,
    fallback_speaker_ids_by_collection: Mapping[str, Sequence[int]] | None = None,
) -> tuple[
    list[dm.DialogueChangelogLineRecord],
    list[dm.DialogueChangelogCollectionRecord],
    list[dm.DialogueChangelogSpeakerRecord],
]:
    if baseline is None:
        return [], [], []
    extra_dialog_ids, extra_reminder_ids = _extra_baseline_line_ids(baseline)
    has_extra_line_keys = bool(extra_dialog_ids or extra_reminder_ids)
    base_dialog_get = baseline.dialog_text_keys.get
    base_reminder_get = baseline.reminder_text_keys.get
    base_chs_get = (
        baseline_doc_id_by_key_chs.get if baseline_doc_id_by_key_chs is not None else None
    )
    base_en_get = baseline_doc_id_by_key_en.get if baseline_doc_id_by_key_en is not None else None

    coll_ids = {coll.collection_id for coll in collections}
    conv_coll_by_id: dict[int, str] = {}
    reminder_conv_ids: set[int] = set()
    for conv in conversations:
        conv_coll_by_id[conv.conversation_id] = conv.collection_id
        if conv.source_kind == "reminder":
            reminder_conv_ids.add(conv.conversation_id)
    has_reminders = bool(reminder_conv_ids)
    conv_coll_get = conv_coll_by_id.get

    cl_line_cls = dm.DialogueChangelogLineRecord
    changelog_lines: list[dm.DialogueChangelogLineRecord] = []
    changed_pairs: list[tuple[dm.DialogueLineRecord, dm.DialogueChangelogLineRecord]] = []
    counts_by_coll: dict[str, list[int]] = {}
    append_cl = changelog_lines.append
    append_pair = changed_pairs.append

    for line in dialogue_lines:
        conv_id = line.conversation_id
        cid = conv_coll_get(conv_id)
        if cid is None or cid not in coll_ids:
            continue
        node_id = line.dialog_node_id
        doc_chs = line.doc_id_chs
        doc_en = line.doc_id_en
        is_rem = has_reminders and conv_id in reminder_conv_ids
        base_text_key = base_reminder_get(node_id) if is_rem else base_dialog_get(node_id)
        kind_chs: ct.ChangeKind | None = None
        kind_en: ct.ChangeKind | None = None
        old_chs: int | None = None
        old_en: int | None = None
        if base_text_key is not None:
            if base_chs_get is not None and doc_chs is not None:
                base_doc_chs = base_chs_get(base_text_key)
                if base_doc_chs != doc_chs:
                    if base_doc_chs is None:
                        kind_chs = "added"
                    else:
                        kind_chs = "modified"
                        old_chs = base_doc_chs
            if base_en_get is not None and doc_en is not None:
                base_doc_en = base_en_get(base_text_key)
                if base_doc_en != doc_en:
                    if base_doc_en is None:
                        kind_en = "added"
                    else:
                        kind_en = "modified"
                        old_en = base_doc_en
        elif not has_extra_line_keys or node_id not in (
            extra_reminder_ids if is_rem else extra_dialog_ids
        ):
            if doc_chs is not None:
                kind_chs = "added"
            if doc_en is not None:
                kind_en = "added"
        if kind_chs is None and kind_en is None:
            continue
        counts = counts_by_coll.get(cid)
        if counts is None:
            counts = counts_by_coll[cid] = [0, 0, 0, 0]
        if kind_chs == "added":
            counts[0] += 1
        elif kind_chs == "modified":
            counts[2] += 1
        if kind_en == "added":
            counts[1] += 1
        elif kind_en == "modified":
            counts[3] += 1
        cl_line = cl_line_cls(line.line_id, kind_chs, kind_en, old_chs, old_en)
        append_cl(cl_line)
        append_pair((line, cl_line))

    return _finalize_changelog_records(
        collections=collections,
        baseline=baseline,
        counts_by_coll=counts_by_coll,
        changelog_lines=changelog_lines,
        changed_pairs=changed_pairs,
        voiced_line_ids=voiced_line_ids,
        fallback_speaker_ids_by_collection=fallback_speaker_ids_by_collection,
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


def _aggregate_activities(
    raw: dm.RawDialogueSnapshot,
    all_quest_ids: Sequence[int],
    ordered_chapter_quests: Mapping[int, Sequence[int]],
    quest_chapter_by_id: Mapping[int, int],
    quest_convs_map: Mapping[int, Sequence[dl.CanonicalConversation]],
    activity_convs_map: Mapping[int, Sequence[dl.CanonicalConversation]],
    normalizer: spk.SpeakerNormalizer,
    *,
    previous_baseline: dm.DialogueBaselineSnapshot | None = None,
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
    for quest_id, convs in quest_convs_map.items():
        if quest_id in quest_id_set:
            for conv in convs:
                for act_id in conv.secondary_activity_ids:
                    if act_id in raw.activities:
                        quest_to_activities[quest_id].add(act_id)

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
            is_new=(
                previous_baseline is not None and activity_id not in previous_baseline.activity_ids
            ),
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
    *,
    codex_block_subs_by_quest: Mapping[int, Sequence[int | None]] | None = None,
    quest_conv_order: Mapping[int, Sequence[tuple[str, int | None]]] | None = None,
    conv_by_key: Mapping[str, dl.CanonicalConversation] | None = None,
) -> list[dm.QuestSubtitleRecord]:
    if not raw.cutscene_subtitles or not subtitle_resolved:
        return []
    block_subs_map = codex_block_subs_by_quest or {}
    conv_order_map = quest_conv_order or {}
    convs_map = conv_by_key or {}
    links_by_quest: dict[int, dict[int, int | None]] = defaultdict(dict)
    codex_cs_pos: dict[tuple[int, int], tuple[int, int]] = {}
    assigned_cutscenes: set[int] = set()

    for quest_id in sorted(raw.codex_quests):
        if quest_id not in raw.quests:
            continue
        valid_subs = set(sub_order_by_quest.get(quest_id, ()))
        block_subs = block_subs_map.get(quest_id, ())
        for sub_idx, codex_sub in enumerate(raw.codex_quests[quest_id].subquests):
            matched_sub = block_subs[sub_idx] if sub_idx < len(block_subs) else None
            for item_order, item in enumerate(codex_sub.items):
                if (cs_id := item.cutscene_index) is None or cs_id not in raw.cutscene_subtitles:
                    continue
                codex_cs_pos.setdefault((quest_id, cs_id), (sub_idx, item_order))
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
        sub_convs_map: dict[int, list[tuple[int, dl.CanonicalConversation]]] = defaultdict(list)
        for conv_seq_idx, (conv_key, conv_sub_id) in enumerate(conv_order_map.get(quest_id, ())):
            if conv_sub_id is not None and (conv := convs_map.get(conv_key)) is not None:
                sub_convs_map[conv_sub_id].append((conv_seq_idx, conv))

        entries: list[
            tuple[tuple[int, int, int, int, int, int, int], int | None, int, str, int | None]
        ] = []
        for cs_id, sub_id in links_by_quest[quest_id].items():
            eff_sub_id = sub_id if sub_id in sub_orders else None
            after_conv_seq_idx: int | None = None
            if eff_sub_id is not None and (sub_convs := sub_convs_map.get(eff_sub_id)):
                if (cs_pos := codex_cs_pos.get((quest_id, cs_id))) is not None:
                    following = [
                        c_seq
                        for c_seq, conv in sub_convs
                        if (c_pos := conv.codex_pos_by_quest.get(quest_id)) is not None
                        and c_pos > cs_pos
                    ]
                    if following:
                        preceding = [
                            c_seq
                            for c_seq, conv in sub_convs
                            if (c_pos := conv.codex_pos_by_quest.get(quest_id)) is not None
                            and c_pos < cs_pos
                        ]
                        after_conv_seq_idx = max(preceding) if preceding else -1
                else:
                    ia_seqs = [
                        c_seq
                        for c_seq, conv in sub_convs
                        if conv.perform_cfg
                        and (ia := raw.interaction_infos.get(conv.perform_cfg)) is not None
                        and cs_id in ia.cutscene_ids
                    ]
                    if ia_seqs:
                        anchor_seq = max(ia_seqs)
                        if any(c_seq > anchor_seq for c_seq, _ in sub_convs):
                            after_conv_seq_idx = anchor_seq

            sub_sort = (
                (0, sub_orders[eff_sub_id], eff_sub_id) if eff_sub_id is not None else (1, 0, 0)
            )
            pos_sort = (0, after_conv_seq_idx) if after_conv_seq_idx is not None else (1, 0)
            for key_idx, sub_key in enumerate(raw.cutscene_subtitles[cs_id].subtitle_keys):
                if sub_key in subtitle_resolved:
                    entries.append(
                        (
                            (*sub_sort, *pos_sort, cs_id, key_idx),
                            eff_sub_id,
                            cs_id,
                            sub_key,
                            after_conv_seq_idx,
                        )
                    )
        entries.sort(key=lambda item: item[0])
        seen_keys: set[tuple[int, str]] = set()
        seq_idx = 0
        for _, eff_sub_id, cs_id, sub_key, after_conv_seq_idx in entries:
            if (cs_id, sub_key) in seen_keys:
                continue
            seen_keys.add((cs_id, sub_key))
            doc_chs, doc_en = subtitle_resolved[sub_key]
            records.append(
                dm.QuestSubtitleRecord(
                    quest_id=quest_id,
                    subquest_id=eff_sub_id,
                    cutscene_id=cs_id,
                    subtitle_key=sub_key,
                    seq_idx=seq_idx,
                    doc_id_chs=doc_chs,
                    doc_id_en=doc_en,
                    after_conv_seq_idx=after_conv_seq_idx,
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
    baseline_doc_id_by_key_chs: Mapping[str, int] | None = None,
    baseline_doc_id_by_key_en: Mapping[str, int] | None = None,
    beta_provenance: dm.BetaProvenance | None = None,
    voice_entries: Sequence[dm.DialogueVoiceEntry] = (),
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
            resolved.keys(),
            resolved_by_hash=resolved,
            subtitle_resolved=subtitle_resolved,
            raw_textmap_chs=raw_textmap_chs,
            raw_textmap_en=raw_textmap_en,
            manual_textmap_chs=manual_textmap_chs,
            manual_textmap_en=manual_textmap_en,
            substitutions=substitutions,
            previous_baseline=previous_baseline,
            baseline_doc_id_by_key_chs=baseline_doc_id_by_key_chs,
            baseline_doc_id_by_key_en=baseline_doc_id_by_key_en,
            beta_provenance=beta_provenance,
            voice_entries=voice_entries,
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
    voice_entries: Sequence[dm.DialogueVoiceEntry] = (),
) -> dm.DialogueBuildResult:
    with _suspend_gc():
        subtitle_resolved = (
            dict.fromkeys(valid_subtitle_keys, (None, None))
            if valid_subtitle_keys is not None
            else {}
        )
        return _build_snapshot_from_resolved(
            raw,
            valid_text_hashes,
            resolved_by_hash=None,
            subtitle_resolved=subtitle_resolved,
            raw_textmap_chs=raw_textmap_chs,
            raw_textmap_en=raw_textmap_en,
            manual_textmap_chs=manual_textmap_chs,
            manual_textmap_en=manual_textmap_en,
            substitutions=substitutions,
            previous_baseline=previous_baseline,
            baseline_doc_id_by_key_chs=None,
            baseline_doc_id_by_key_en=None,
            beta_provenance=beta_provenance,
            voice_entries=voice_entries,
            skip_changelog=True,
        )


def build_preassembled_dialogue_snapshot_with_baseline(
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
    voice_entries: Sequence[dm.DialogueVoiceEntry] = (),
) -> tuple[dm.DialogueBuildResult, dm.DialogueBaselineSnapshot]:
    with _suspend_gc():
        subtitle_resolved = (
            dict.fromkeys(valid_subtitle_keys, (None, None))
            if valid_subtitle_keys is not None
            else {}
        )
        derived_baselines: list[dm.DialogueBaselineSnapshot] = []
        result = _build_snapshot_from_resolved(
            raw,
            valid_text_hashes,
            resolved_by_hash=None,
            subtitle_resolved=subtitle_resolved,
            raw_textmap_chs=raw_textmap_chs,
            raw_textmap_en=raw_textmap_en,
            manual_textmap_chs=manual_textmap_chs,
            manual_textmap_en=manual_textmap_en,
            substitutions=substitutions,
            previous_baseline=previous_baseline,
            baseline_doc_id_by_key_chs=None,
            baseline_doc_id_by_key_en=None,
            beta_provenance=beta_provenance,
            voice_entries=voice_entries,
            skip_changelog=True,
            out_baseline=derived_baselines,
        )
        return result, derived_baselines[0]


def patch_preassembled_baseline_flags(
    prebuilt: dm.DialogueBuildResult,
    previous_baseline: dm.DialogueBaselineSnapshot,
) -> dm.DialogueBuildResult:
    base_chapter_ids = previous_baseline.chapter_ids
    base_activity_ids = previous_baseline.activity_ids
    chapters = [
        chapter
        if chapter.is_new == (want_new := chapter.chapter_id not in base_chapter_ids)
        else msgspec.structs.replace(chapter, is_new=want_new)
        for chapter in prebuilt.chapters
    ]
    activities = [
        act
        if act.is_new == (want_new := act.activity_id not in base_activity_ids)
        else msgspec.structs.replace(act, is_new=want_new)
        for act in prebuilt.activities
    ]
    return msgspec.structs.replace(prebuilt, chapters=chapters, activities=activities)


def patch_preassembled_dialogue_result(
    prebuilt: dm.DialogueBuildResult,
    *,
    missing_keys: Sequence[str],
    doc_id_by_key_chs: Mapping[str, int],
    doc_id_by_key_en: Mapping[str, int],
    subtitle_doc_id_by_key_chs: Mapping[str, int] | None = None,
    subtitle_doc_id_by_key_en: Mapping[str, int] | None = None,
    previous_baseline: dm.DialogueBaselineSnapshot | None = None,
    baseline_doc_id_by_key_chs: Mapping[str, int] | None = None,
    baseline_doc_id_by_key_en: Mapping[str, int] | None = None,
    in_place: bool = False,
) -> dm.DialogueBuildResult | None:
    if missing_keys:
        if isinstance(doc_id_by_key_chs, dict) and isinstance(doc_id_by_key_en, dict):
            if not (
                doc_id_by_key_chs.keys().isdisjoint(missing_keys)
                and doc_id_by_key_en.keys().isdisjoint(missing_keys)
            ):
                return None
        elif any(key in doc_id_by_key_chs or key in doc_id_by_key_en for key in missing_keys):
            return None
    sub_chs = subtitle_doc_id_by_key_chs or {}
    sub_en = subtitle_doc_id_by_key_en or {}
    get_chs = doc_id_by_key_chs.get
    get_en = doc_id_by_key_en.get
    replace_struct = msgspec.structs.replace
    lines = prebuilt.dialogue_lines
    with _suspend_gc():
        text_keys = list(map(_GET_LINE_TEXT_KEY, lines))
        doc_chs_list = list(map(get_chs, text_keys))
        doc_en_list = list(map(get_en, text_keys))
        del text_keys
        for doc_chs, doc_en in zip(doc_chs_list, doc_en_list, strict=True):
            if doc_chs is None and doc_en is None:
                return None
        if in_place:
            for line, doc_chs, doc_en in zip(lines, doc_chs_list, doc_en_list, strict=True):
                line.doc_id_chs = doc_chs
                line.doc_id_en = doc_en
            patched_lines = lines
        else:
            patched_lines = [
                replace_struct(line, doc_id_chs=doc_chs, doc_id_en=doc_en)
                for line, doc_chs, doc_en in zip(lines, doc_chs_list, doc_en_list, strict=True)
            ]
        changelog_lines = prebuilt.changelog_lines
        changelog_collections = prebuilt.changelog_collections
        changelog_speakers = prebuilt.changelog_speakers
        chapters = prebuilt.chapters
        activities = prebuilt.activities
        previous_version = prebuilt.previous_version

        if previous_baseline is not None:
            extra_dialog_ids, extra_reminder_ids = _extra_baseline_line_ids(previous_baseline)
            has_extra_line_keys = bool(extra_dialog_ids or extra_reminder_ids)
            base_dialog_get = previous_baseline.dialog_text_keys.get
            base_reminder_get = previous_baseline.reminder_text_keys.get
            has_base_chs = baseline_doc_id_by_key_chs is not None
            has_base_en = baseline_doc_id_by_key_en is not None
            base_chs_get = (
                baseline_doc_id_by_key_chs.get if baseline_doc_id_by_key_chs is not None else None
            )
            base_en_get = (
                baseline_doc_id_by_key_en.get if baseline_doc_id_by_key_en is not None else None
            )
            reminder_conv_ids = {
                conv.conversation_id
                for conv in prebuilt.conversations
                if conv.source_kind == "reminder"
            }
            has_reminders = bool(reminder_conv_ids)
            cl_line_cls = dm.DialogueChangelogLineRecord
            cl_lines_out: list[dm.DialogueChangelogLineRecord] = []
            changed_pairs: list[tuple[dm.DialogueLineRecord, dm.DialogueChangelogLineRecord]] = []
            counts_by_coll: dict[str, list[int]] = {}
            append_cl = cl_lines_out.append
            append_pair = changed_pairs.append

            can_fast_base_map = (
                baseline_doc_id_by_key_chs is None or isinstance(baseline_doc_id_by_key_chs, dict)
            ) and (baseline_doc_id_by_key_en is None or isinstance(baseline_doc_id_by_key_en, dict))
            if can_fast_base_map:
                base_dialog_tks = list(map(base_dialog_get, map(_GET_LINE_NODE_ID, patched_lines)))
                base_chs_vals: Sequence[int | None] | Iterator[int | None] = (
                    list(
                        map(
                            cast(
                                "Callable[[str | None], int | None]", baseline_doc_id_by_key_chs.get
                            ),
                            base_dialog_tks,
                        )
                    )
                    if isinstance(baseline_doc_id_by_key_chs, dict)
                    else itertools.repeat(None, len(patched_lines))
                )
                base_en_vals: Sequence[int | None] | Iterator[int | None] = (
                    list(
                        map(
                            cast(
                                "Callable[[str | None], int | None]", baseline_doc_id_by_key_en.get
                            ),
                            base_dialog_tks,
                        )
                    )
                    if isinstance(baseline_doc_id_by_key_en, dict)
                    else itertools.repeat(None, len(patched_lines))
                )
                for patched_line, doc_chs, doc_en, b_tk, b_chs, b_en in zip(
                    patched_lines,
                    doc_chs_list,
                    doc_en_list,
                    base_dialog_tks,
                    base_chs_vals,
                    base_en_vals,
                    strict=True,
                ):
                    is_rem = has_reminders and patched_line.conversation_id in reminder_conv_ids
                    if (
                        not is_rem
                        and b_tk is not None
                        and (not has_base_chs or doc_chs is None or b_chs == doc_chs)
                        and (not has_base_en or doc_en is None or b_en == doc_en)
                    ):
                        continue
                    node_id = patched_line.dialog_node_id
                    kind_chs: ct.ChangeKind | None = None
                    kind_en: ct.ChangeKind | None = None
                    old_chs: int | None = None
                    old_en: int | None = None
                    if not is_rem:
                        if b_tk is not None:
                            if has_base_chs and doc_chs is not None and b_chs != doc_chs:
                                if b_chs is None:
                                    kind_chs = "added"
                                else:
                                    assert isinstance(b_chs, int)
                                    kind_chs = "modified"
                                    old_chs = b_chs
                            if has_base_en and doc_en is not None and b_en != doc_en:
                                if b_en is None:
                                    kind_en = "added"
                                else:
                                    assert isinstance(b_en, int)
                                    kind_en = "modified"
                                    old_en = b_en
                        elif not has_extra_line_keys or node_id not in extra_dialog_ids:
                            if doc_chs is not None:
                                kind_chs = "added"
                            if doc_en is not None:
                                kind_en = "added"
                    else:
                        rem_base_tk = base_reminder_get(node_id)
                        if rem_base_tk is not None:
                            if base_chs_get is not None and doc_chs is not None:
                                base_doc_chs = base_chs_get(rem_base_tk)
                                if base_doc_chs != doc_chs:
                                    if base_doc_chs is None:
                                        kind_chs = "added"
                                    else:
                                        kind_chs = "modified"
                                        old_chs = base_doc_chs
                            if base_en_get is not None and doc_en is not None:
                                base_doc_en = base_en_get(rem_base_tk)
                                if base_doc_en != doc_en:
                                    if base_doc_en is None:
                                        kind_en = "added"
                                    else:
                                        kind_en = "modified"
                                        old_en = base_doc_en
                        elif not has_extra_line_keys or node_id not in extra_reminder_ids:
                            if doc_chs is not None:
                                kind_chs = "added"
                            if doc_en is not None:
                                kind_en = "added"
                    if kind_chs is None and kind_en is None:
                        continue
                    cid = patched_line.collection_id
                    counts = counts_by_coll.get(cid)
                    if counts is None:
                        counts = counts_by_coll[cid] = [0, 0, 0, 0]
                    if kind_chs == "added":
                        counts[0] += 1
                    elif kind_chs == "modified":
                        counts[2] += 1
                    if kind_en == "added":
                        counts[1] += 1
                    elif kind_en == "modified":
                        counts[3] += 1
                    cl_line = cl_line_cls(patched_line.line_id, kind_chs, kind_en, old_chs, old_en)
                    append_cl(cl_line)
                    append_pair((patched_line, cl_line))
            else:
                for patched_line, doc_chs, doc_en in zip(
                    patched_lines, doc_chs_list, doc_en_list, strict=True
                ):
                    conv_id = patched_line.conversation_id
                    node_id = patched_line.dialog_node_id
                    is_rem = has_reminders and conv_id in reminder_conv_ids
                    base_text_key = (
                        base_reminder_get(node_id) if is_rem else base_dialog_get(node_id)
                    )
                    kind_chs = None
                    kind_en = None
                    old_chs = None
                    old_en = None
                    if base_text_key is not None:
                        if base_chs_get is not None and doc_chs is not None:
                            base_doc_chs = base_chs_get(base_text_key)
                            if base_doc_chs != doc_chs:
                                if base_doc_chs is None:
                                    kind_chs = "added"
                                else:
                                    kind_chs = "modified"
                                    old_chs = base_doc_chs
                        if base_en_get is not None and doc_en is not None:
                            base_doc_en = base_en_get(base_text_key)
                            if base_doc_en != doc_en:
                                if base_doc_en is None:
                                    kind_en = "added"
                                else:
                                    kind_en = "modified"
                                    old_en = base_doc_en
                    elif not has_extra_line_keys or node_id not in (
                        extra_reminder_ids if is_rem else extra_dialog_ids
                    ):
                        if doc_chs is not None:
                            kind_chs = "added"
                        if doc_en is not None:
                            kind_en = "added"
                    if kind_chs is None and kind_en is None:
                        continue
                    cid = patched_line.collection_id
                    counts = counts_by_coll.get(cid)
                    if counts is None:
                        counts = counts_by_coll[cid] = [0, 0, 0, 0]
                    if kind_chs == "added":
                        counts[0] += 1
                    elif kind_chs == "modified":
                        counts[2] += 1
                    if kind_en == "added":
                        counts[1] += 1
                    elif kind_en == "modified":
                        counts[3] += 1
                    cl_line = cl_line_cls(patched_line.line_id, kind_chs, kind_en, old_chs, old_en)
                    append_cl(cl_line)
                    append_pair((patched_line, cl_line))

            base_chapter_ids = previous_baseline.chapter_ids
            base_activity_ids = previous_baseline.activity_ids
            chapters = [
                chapter
                if chapter.is_new == (want_new := chapter.chapter_id not in base_chapter_ids)
                else replace_struct(chapter, is_new=want_new)
                for chapter in chapters
            ]
            activities = [
                act
                if act.is_new == (want_new := act.activity_id not in base_activity_ids)
                else replace_struct(act, is_new=want_new)
                for act in activities
            ]
            voiced_line_ids: set[int] = set()
            if changed_pairs and prebuilt.voice_entries:
                changed_dialog_nids: set[int] = set()
                changed_rem_nids: set[int] = set()
                for ch_line, _ in changed_pairs:
                    if has_reminders and ch_line.conversation_id in reminder_conv_ids:
                        changed_rem_nids.add(ch_line.dialog_node_id)
                    else:
                        changed_dialog_nids.add(ch_line.dialog_node_id)
                voiced_dialog_hits: set[int] = set()
                voiced_rem_hits: set[int] = set()
                if changed_rem_nids:
                    for entry in prebuilt.voice_entries:
                        nid = entry.dialog_node_id
                        if entry.source_ns == VOICE_NS_REMINDER:
                            if nid in changed_rem_nids:
                                voiced_rem_hits.add(nid)
                        elif nid in changed_dialog_nids:
                            voiced_dialog_hits.add(nid)
                else:
                    for entry in prebuilt.voice_entries:
                        if (
                            entry.source_ns != VOICE_NS_REMINDER
                            and entry.dialog_node_id in changed_dialog_nids
                        ):
                            voiced_dialog_hits.add(entry.dialog_node_id)
                voiced_line_ids = {
                    ch_line.line_id
                    for ch_line, _ in changed_pairs
                    if (
                        ch_line.dialog_node_id in voiced_rem_hits
                        if (has_reminders and ch_line.conversation_id in reminder_conv_ids)
                        else ch_line.dialog_node_id in voiced_dialog_hits
                    )
                }
            fallback_map: dict[str, list[int]] = defaultdict(list)
            for rec in prebuilt.collection_speaker_counts:
                if rec.is_metadata_fallback:
                    fallback_map[rec.collection_id].append(rec.speaker_id)
            changelog_lines, changelog_collections, changelog_speakers = (
                _finalize_changelog_records(
                    collections=prebuilt.collections,
                    baseline=previous_baseline,
                    counts_by_coll=counts_by_coll,
                    changelog_lines=cl_lines_out,
                    changed_pairs=changed_pairs,
                    voiced_line_ids=voiced_line_ids,
                    fallback_speaker_ids_by_collection=fallback_map,
                )
            )
            previous_version = previous_baseline.version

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
        return msgspec.structs.replace(
            prebuilt,
            previous_version=previous_version,
            activities=activities,
            chapters=chapters,
            quest_subtitles=patched_subtitles,
            dialogue_lines=patched_lines,
            changelog_lines=changelog_lines,
            changelog_collections=changelog_collections,
            changelog_speakers=changelog_speakers,
        )


def _build_redacted_voice_cues(
    redacted_nodes_by_collection: Mapping[str, AbstractSet[tuple[int, int]]],
    voice_refs_by_key: Mapping[tuple[int, int], tuple[dm.DialogueVoiceRefRecord, ...]],
) -> list[dm.RedactedVoiceCueRecord]:
    if not voice_refs_by_key:
        return []
    records: list[dm.RedactedVoiceCueRecord] = []
    for collection_id in sorted(redacted_nodes_by_collection, key=_collection_meta_sort):
        counts: Counter[tuple[str, str]] = Counter()
        samples: dict[tuple[str, str], str] = {}
        for node_key in sorted(redacted_nodes_by_collection[collection_id]):
            if not (refs := voice_refs_by_key.get(node_key)):
                continue
            per_node = dv.extract_node_voice_cues([ref.source_file for ref in refs])
            for token_key, sample_file in per_node.items():
                counts[token_key] += 1
                if token_key not in samples or sample_file < samples[token_key]:
                    samples[token_key] = sample_file
        for seq_idx, ((voice_dir, voice_token), count) in enumerate(
            sorted(counts.items(), key=lambda item: (-item[1], item[0][0], item[0][1]))
        ):
            records.append(
                dm.RedactedVoiceCueRecord(
                    collection_id=collection_id,
                    seq_idx=seq_idx,
                    voice_dir=voice_dir,
                    voice_token=voice_token,
                    voiced_line_count=count,
                    sample_file=samples[(voice_dir, voice_token)],
                )
            )
    return records


def _classify_dialog_redacted_speakers(
    raw: dm.RawDialogueSnapshot,
    normalizer: spk.SpeakerNormalizer,
    ordered_lines: Sequence[ordering.OrderedDialogLine],
) -> tuple[bool, list[tuple[str, str]]]:
    has_unredacted = False
    raw_pairs: list[tuple[str, str]] = []
    for item in ordered_lines:
        node = item.node
        sig = spk.resolve_line_signals(
            normalizer=normalizer,
            npcs=raw.npcs,
            gadgets=raw.gadgets,
            talk_role_type=node.talk_role_type,
            talk_role_id=node.talk_role_id,
            role_name_hash=node.role_name_hash,
            title_hash=node.title_hash,
        )
        display = sig.override if sig.override is not None else (sig.primary or ("", ""))
        raw_pairs.append(display)
        is_placeholder_paimon = (
            node.talk_role_type == spk.TALK_ROLE_NPC
            and (node.talk_role_id or "").strip() == _PLACEHOLDER_PAIMON_ROLE_ID
            and sig.override is None
        )
        if not is_placeholder_paimon and (sig.override is not None or sig.primary is not None):
            has_unredacted = True
    if not has_unredacted:
        return False, [("", "")] * len(ordered_lines)
    return True, raw_pairs


def _classify_reminder_redacted_speakers(
    raw: dm.RawDialogueSnapshot,
    normalizer: spk.SpeakerNormalizer,
    ordered_reminders: Sequence[ordering.OrderedReminderLine],
) -> tuple[bool, list[tuple[str, str]]]:
    has_unredacted = False
    raw_pairs: list[tuple[str, str]] = []
    for item in ordered_reminders:
        sig = spk.resolve_line_signals(
            normalizer=normalizer,
            npcs=raw.npcs,
            gadgets=raw.gadgets,
            talk_role_type=spk.TALK_ROLE_REMINDER,
            talk_role_id=None,
            reminder_speaker_hash=item.reminder.speaker_hash,
        )
        if sig.primary is not None:
            has_unredacted = True
            raw_pairs.append(sig.primary)
        else:
            raw_pairs.append(("", ""))
    return has_unredacted, raw_pairs


def _materialize_redacted_talks(
    *,
    raw: dm.RawDialogueSnapshot,
    normalizer: spk.SpeakerNormalizer,
    redacted_talks_by_collection: Mapping[str, Sequence[dl.RedactedTalkCandidate]],
    voice_refs_by_key: Mapping[tuple[int, int], tuple[dm.DialogueVoiceRefRecord, ...]],
    quest_subquests_by_id: Mapping[int, Sequence[dm.RawSubquest]],
    quest_subquest_has_desc: Mapping[int, Mapping[int, bool]],
    quest_eff_sub_orders: Mapping[int, Mapping[int, int]],
    quest_codex_sub_seq: Mapping[int, Sequence[int]],
    quest_visible_conv_inputs: Mapping[int, Sequence[ordering.QuestConversationInput]],
    quest_visible_finish_map: Mapping[int, Mapping[int, Sequence[str]]],
    quest_visible_sub_by_talk: Mapping[int, Mapping[int, int]],
) -> tuple[list[dm.RedactedTalkRecord], list[dm.RedactedLineRecord]]:
    talk_records: list[dm.RedactedTalkRecord] = []
    line_records: list[dm.RedactedLineRecord] = []

    for collection_id in sorted(redacted_talks_by_collection, key=_collection_meta_sort):
        candidates = redacted_talks_by_collection[collection_id]
        expanded: list[_ExpandedRedacted] = []
        for cand in candidates:
            if collection_id == "global_dialog" and cand.source_kind == "global_dialog":
                for comp_lines in ordering.split_global_dialog_components(
                    cand.nodes, cand.redacted_node_ids
                ):
                    if comp_lines:
                        expanded.append((cand, comp_lines, None, comp_lines[0].node.id))
            elif collection_id == "reminder" and cand.source_kind == "reminder":
                for comp_rems in ordering.split_reminder_components(
                    cand.reminders, cand.redacted_node_ids
                ):
                    if comp_rems:
                        expanded.append((cand, None, comp_rems, comp_rems[0].reminder.id))
            elif cand.source_kind == "reminder":
                ordered_rems = [
                    ordering.OrderedReminderLine(
                        reminder=rem,
                        seq_idx=idx,
                        next_reminder_ids=(
                            (rem.next_reminder_id,) if rem.next_reminder_id is not None else ()
                        ),
                    )
                    for idx, rem in enumerate(cand.reminders)
                ]
                if ordered_rems:
                    expanded.append((cand, None, ordered_rems, ordered_rems[0].reminder.id))
            elif ordered_lines := ordering.order_dialog_nodes(
                cand.nodes,
                cand.redacted_node_ids,
                init_dialog_id=cand.init_dialog_id,
                interaction_info=(
                    raw.interaction_infos.get(cand.perform_cfg) if cand.perform_cfg else None
                ),
            ):
                expanded.append((cand, ordered_lines, None, ordered_lines[0].node.id))

        if not expanded:
            continue

        ordered_items: list[tuple[_ExpandedRedacted, int | None]] = []
        if collection_id.startswith("quest:"):
            quest_id = int(collection_id.split(":", 1)[1])
            sorted_subs = quest_subquests_by_id.get(quest_id, ())
            visible_inputs = quest_visible_conv_inputs.get(quest_id, ())
            visible_subs_by_talk = quest_visible_sub_by_talk.get(quest_id, {})
            combined_inputs = list(visible_inputs)
            combined_finish: dict[int, list[str]] = defaultdict(list)
            for sub_id, keys in quest_visible_finish_map.get(quest_id, {}).items():
                combined_finish[sub_id].extend(keys)
            expanded_by_key: dict[str, _ExpandedRedacted] = {}
            for idx, item in enumerate(expanded):
                cand, ordered_lines, ordered_rems, first_node_id = item
                rkey = f"__redacted__:{idx}"
                expanded_by_key[rkey] = item
                node_ids = (
                    tuple(rem_item.reminder.id for rem_item in ordered_rems)
                    if ordered_rems is not None
                    else tuple(dlg_item.node.id for dlg_item in (ordered_lines or ()))
                )
                ia_info = raw.interaction_infos.get(cand.perform_cfg) if cand.perform_cfg else None
                combined_inputs.append(
                    ordering.QuestConversationInput(
                        conv_key=rkey,
                        source_kind=cand.source_kind,
                        is_narrator=cand.is_narrator,
                        talk_id=cand.talk_id,
                        alias_talk_ids=cand.alias_talk_ids,
                        init_dialog_id=first_node_id,
                        coop_sub_id=cand.coop_sub_id,
                        explicit_sub_id=cand.explicit_sub_id,
                        weak_sub_id=cand.weak_sub_id,
                        quest_links=cand.quest_links,
                        codex_sub_id=cand.codex_sub_id,
                        codex_order=cand.codex_order,
                        node_ids=node_ids,
                        voice_sig=_build_conv_voice_sig(
                            cand.source_kind, node_ids, voice_refs_by_key
                        ),
                        ia_qbin_dialog_ids=(
                            ia_info.qbin_dialog_ids if ia_info is not None else frozenset()
                        ),
                    )
                )
                for sub_id in cand.finish_sub_ids:
                    combined_finish[sub_id].append(rkey)
            qbin = raw.quest_binoutputs.get(quest_id)
            attributed = ordering.attribute_and_order_quest_conversations(
                sorted_subs,
                combined_inputs,
                finish_cond_conv_map=combined_finish,
                subquest_has_desc=quest_subquest_has_desc.get(quest_id),
                effective_sub_orders=quest_eff_sub_orders.get(quest_id),
                codex_sub_seq=quest_codex_sub_seq.get(quest_id, ()),
                quest_talks=qbin.talks if qbin is not None else (),
                story_data=raw.story_quest_data.get(quest_id),
            )
            for attr in attributed:
                if (item := expanded_by_key.get(attr.conv_key)) is not None:
                    sub_id = attr.subquest_id
                    if sub_id is None:
                        cand = item[0]
                        for tid in (
                            *((cand.talk_id,) if cand.talk_id is not None else ()),
                            *cand.alias_talk_ids,
                        ):
                            if (vis_sub := visible_subs_by_talk.get(tid)) is not None:
                                sub_id = vis_sub
                                break
                    ordered_items.append((item, sub_id))
        elif collection_id in ("global_dialog", "reminder"):
            ordered_items = [(item, None) for item in expanded]
        else:
            indexed = list(enumerate(expanded))
            indexed.sort(
                key=lambda pair: (
                    pair[1][0].talk_id if pair[1][0].talk_id is not None else _MISSING_SORT_ID,
                    pair[1][3],
                    pair[0],
                )
            )
            ordered_items = [(item, None) for _, item in indexed]

        for seq_idx, ((cand, ordered_lines, ordered_rems, _), subquest_id) in enumerate(
            ordered_items
        ):
            redacted_talk_id = len(talk_records) + 1
            if ordered_rems is not None:
                has_unredacted, speaker_pairs = _classify_reminder_redacted_speakers(
                    raw, normalizer, ordered_rems
                )
                voiced_count = 0
                for line_idx, (rem_item, (spk_chs, spk_en)) in enumerate(
                    zip(ordered_rems, speaker_pairs, strict=True)
                ):
                    rem = rem_item.reminder
                    assert rem.content_hash is not None
                    if (VOICE_NS_REMINDER, rem.id) in voice_refs_by_key:
                        voiced_count += 1
                    line_records.append(
                        dm.RedactedLineRecord(
                            redacted_talk_id=redacted_talk_id,
                            seq_idx=line_idx,
                            source_ns=VOICE_NS_REMINDER,
                            dialog_node_id=rem.id,
                            text_key=str(rem.content_hash),
                            next_dialog_ids_json=ordering.encode_dialog_id_list(
                                rem_item.next_reminder_ids
                            ),
                            speaker_chs=spk_chs,
                            speaker_en=spk_en,
                        )
                    )
                talk_records.append(
                    dm.RedactedTalkRecord(
                        redacted_talk_id=redacted_talk_id,
                        collection_id=collection_id,
                        seq_idx=seq_idx,
                        subquest_id=subquest_id,
                        source_kind="reminder",
                        talk_id=None,
                        line_count=len(ordered_rems),
                        voiced_line_count=voiced_count,
                        has_unredacted_speakers=has_unredacted,
                    )
                )
            else:
                assert ordered_lines is not None
                has_unredacted, speaker_pairs = _classify_dialog_redacted_speakers(
                    raw, normalizer, ordered_lines
                )
                voiced_count = 0
                for line_idx, (dlg_item, (spk_chs, spk_en)) in enumerate(
                    zip(ordered_lines, speaker_pairs, strict=True)
                ):
                    node = dlg_item.node
                    assert node.content_hash is not None
                    if (VOICE_NS_DIALOG, node.id) in voice_refs_by_key:
                        voiced_count += 1
                    line_records.append(
                        dm.RedactedLineRecord(
                            redacted_talk_id=redacted_talk_id,
                            seq_idx=line_idx,
                            source_ns=VOICE_NS_DIALOG,
                            dialog_node_id=node.id,
                            text_key=str(node.content_hash),
                            next_dialog_ids_json=ordering.encode_dialog_id_list(
                                dlg_item.next_dialog_ids
                            ),
                            speaker_chs=spk_chs,
                            speaker_en=spk_en,
                        )
                    )
                meta_chs_json = ""
                meta_en_json = ""
                if not has_unredacted and cand.metadata_speaker_pairs:
                    meta_chs = sorted({chs for chs, _ in cand.metadata_speaker_pairs if chs})
                    meta_en = sorted({en for _, en in cand.metadata_speaker_pairs if en})
                    meta_chs_json = bm.encode_str_list(meta_chs)
                    meta_en_json = bm.encode_str_list(meta_en)
                talk_records.append(
                    dm.RedactedTalkRecord(
                        redacted_talk_id=redacted_talk_id,
                        collection_id=collection_id,
                        seq_idx=seq_idx,
                        subquest_id=subquest_id,
                        source_kind=cand.source_kind,
                        talk_id=cand.talk_id,
                        line_count=len(ordered_lines),
                        voiced_line_count=voiced_count,
                        has_unredacted_speakers=has_unredacted,
                        metadata_speakers_chs_json=meta_chs_json,
                        metadata_speakers_en_json=meta_en_json,
                    )
                )
    return talk_records, line_records


def _attach_redacted_metadata(
    *,
    raw: dm.RawDialogueSnapshot,
    valid_text_hashes: AbstractSet[int],
    beta_provenance: dm.BetaProvenance,
    normalizer: spk.SpeakerNormalizer,
    counts_by_collection: Mapping[str, tuple[int, int]],
    ordered_chapter_quests: Mapping[int, Sequence[int]],
    voice_refs_by_key: Mapping[tuple[int, int], tuple[dm.DialogueVoiceRefRecord, ...]],
    quest_subquests_by_id: Mapping[int, Sequence[dm.RawSubquest]],
    quest_subquest_has_desc: Mapping[int, Mapping[int, bool]],
    quest_eff_sub_orders: Mapping[int, Mapping[int, int]],
    quest_codex_sub_seq: Mapping[int, Sequence[int]],
    quest_visible_conv_inputs: Mapping[int, Sequence[ordering.QuestConversationInput]],
    quest_visible_finish_map: Mapping[int, Mapping[int, Sequence[str]]],
    quest_visible_sub_by_talk: Mapping[int, Mapping[int, int]],
    previous_baseline: dm.DialogueBaselineSnapshot | None,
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
    dict[str, tuple[int, ...]],
    list[dm.RedactedVoiceCueRecord],
    list[dm.RedactedTalkRecord],
    list[dm.RedactedLineRecord],
]:
    valid_collections_with_lines = {
        cid for cid, (_, line_count) in counts_by_collection.items() if line_count > 0
    }
    speaker_pair_by_id = {rec.speaker_id: (rec.name_chs, rec.name_en) for rec in speaker_records}
    real_speaker_pairs_by_collection: dict[str, set[tuple[str, str]]] = defaultdict(set)
    real_speakers_by_coll: dict[str, set[int]] = defaultdict(set)
    for line in dialogue_line_records:
        if line.speaker_id is not None:
            real_speakers_by_coll[line.collection_id].add(line.speaker_id)
            if (pair := speaker_pair_by_id.get(line.speaker_id)) is not None:
                real_speaker_pairs_by_collection[line.collection_id].add(pair)

    analysis = dl.analyze_redacted_beta_dialogue(
        raw,
        is_valid=lambda text_hash: bool(text_hash) and text_hash in valid_text_hashes,
        beta_provenance=beta_provenance,
        valid_collections_with_lines=valid_collections_with_lines,
        normalizer=normalizer,
        real_speaker_pairs_by_collection=real_speaker_pairs_by_collection,
    )
    if not analysis.redacted_nodes_by_collection:
        return (
            speaker_records,
            collection_records,
            chapter_records,
            activity_records,
            activity_link_records,
            {},
            [],
            [],
            [],
        )

    updated_speakers, raw_fallback_ids, _ = spk.resolve_metadata_fallback_speakers(
        speaker_records, analysis.metadata_speakers_by_collection
    )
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
                    activity_id=activity_id,
                    name_chs=title_pair[0],
                    name_en=title_pair[1],
                    is_new=(
                        previous_baseline is not None
                        and activity_id not in previous_baseline.activity_ids
                    ),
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

    for cid in sorted(analysis.redacted_bounded_collections, key=_collection_meta_sort):
        if cid not in existing_cids and (r_count := redacted_counts.get(cid, 0)) > 0:
            existing_cids.add(cid)
            kind, sort_order, source_id = _parse_collection_meta(cid)
            title_pair, desc_pair = _resolve_collection_title_desc(cid, raw, normalizer)
            updated_collections.append(
                dm.DialogueCollectionRecord(
                    collection_id=cid,
                    kind=kind,
                    sort_order=sort_order,
                    source_id=source_id,
                    title_chs=title_pair[0],
                    title_en=title_pair[1],
                    desc_chs=desc_pair[0],
                    desc_en=desc_pair[1],
                    redacted_line_count=r_count,
                )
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
    if (
        analysis.has_redacted_reminder
        and "reminder" not in existing_cids
        and (r_count := redacted_counts.get("reminder", 0)) > 0
    ):
        existing_cids.add("reminder")
        updated_collections.append(
            dm.DialogueCollectionRecord(
                collection_id="reminder",
                kind="reminder",
                sort_order=0,
                title_chs="Reminder",
                title_en="Reminder",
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
    redacted_voice_cues = _build_redacted_voice_cues(
        analysis.redacted_nodes_by_collection, voice_refs_by_key
    )
    redacted_talks, redacted_lines = _materialize_redacted_talks(
        raw=raw,
        normalizer=normalizer,
        redacted_talks_by_collection=analysis.redacted_talks_by_collection,
        voice_refs_by_key=voice_refs_by_key,
        quest_subquests_by_id=quest_subquests_by_id,
        quest_subquest_has_desc=quest_subquest_has_desc,
        quest_eff_sub_orders=quest_eff_sub_orders,
        quest_codex_sub_seq=quest_codex_sub_seq,
        quest_visible_conv_inputs=quest_visible_conv_inputs,
        quest_visible_finish_map=quest_visible_finish_map,
        quest_visible_sub_by_talk=quest_visible_sub_by_talk,
    )
    return (
        updated_speakers,
        updated_collections,
        updated_chapters,
        updated_activities,
        updated_activity_links,
        filtered_fallback_ids,
        redacted_voice_cues,
        redacted_talks,
        redacted_lines,
    )


def _build_snapshot_from_resolved(
    raw: dm.RawDialogueSnapshot,
    valid_text_hashes: AbstractSet[int],
    *,
    resolved_by_hash: Mapping[int, _ResolvedTextHash] | None,
    subtitle_resolved: Mapping[str, tuple[int | None, int | None]],
    raw_textmap_chs: Mapping[str, str] | None,
    raw_textmap_en: Mapping[str, str] | None,
    manual_textmap_chs: Mapping[str, str] | None,
    manual_textmap_en: Mapping[str, str] | None,
    substitutions: SubstitutionTable | None,
    previous_baseline: dm.DialogueBaselineSnapshot | None,
    baseline_doc_id_by_key_chs: Mapping[str, int] | None,
    baseline_doc_id_by_key_en: Mapping[str, int] | None,
    beta_provenance: dm.BetaProvenance | None,
    voice_entries: Sequence[dm.DialogueVoiceEntry] = (),
    skip_changelog: bool = False,
    out_baseline: list[dm.DialogueBaselineSnapshot] | None = None,
) -> dm.DialogueBuildResult:
    assert raw_textmap_chs is not None and raw_textmap_en is not None
    voice_file_dialog: dict[int, str] = {}
    voice_file_reminder: dict[int, str] = {}
    for entry in voice_entries:
        first_sf = entry.refs[0].source_file if entry.refs else ""
        if entry.source_ns == VOICE_NS_REMINDER:
            voice_file_reminder[entry.dialog_node_id] = first_sf
        else:
            voice_file_dialog[entry.dialog_node_id] = first_sf
    all_convs, conv_by_key = dl.deduplicate_and_link_conversations(
        raw, valid_text_hashes=valid_text_hashes
    )
    if out_baseline is not None:
        out_baseline.append(
            dl.build_dialogue_baseline_from_convs(
                raw,
                all_convs,
                valid_text_hashes=valid_text_hashes,
            )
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
            conv.nodes,
            conv.nonempty_node_ids,
            init_dialog_id=conv.default_init_dialog,
            interaction_info=(
                raw.interaction_infos.get(conv.perform_cfg) if conv.perform_cfg else None
            ),
        ):
            ordered_lines_by_conv[conv.conv_key] = ordered_lines
            active_convs.append(conv)

    nonempty_gd = frozenset(
        node.id for node in raw.global_dialog_nodes if node.content_hash in valid_text_hashes
    )
    nonempty_rem = frozenset(
        reminder.id for reminder in raw.reminders if reminder.content_hash in valid_text_hashes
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
    entity_convs_map: dict[str, list[dl.CanonicalConversation]] = defaultdict(list)
    talk_type_convs_map: dict[str, list[dl.CanonicalConversation]] = defaultdict(list)
    for conv in active_convs:
        cid = conv.owner_collection_id
        prefix, _, rest = cid.partition(":")
        if prefix == "quest":
            quest_convs_map[int(rest)].append(conv)
        elif prefix == "anecdote":
            anecdote_convs_map[int(rest)].append(conv)
        elif prefix == "activity_talk":
            activity_convs_map[int(rest)].append(conv)
        elif prefix == "talk_type":
            talk_type_convs_map[cid].append(conv)
        else:
            entity_convs_map[cid].append(conv)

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

    hidden_quests = {
        qid for qid, quest in raw.quests.items() if quest.show_type == ordering.QUEST_SHOW_HIDDEN
    }
    ordered_chapter_quests = {
        chapter_id: ordering.order_chapter_quests(
            raw.chapters[chapter_id],
            member_ids,
            codex_order=codex_sort_by_chapter.get(chapter_id),
            suggest_track=suggest_track_map,
            pre_quests=raw.quest_pre_quests,
            hidden_quests=hidden_quests,
        )
        for chapter_id, member_ids in chapter_quests.items()
    }
    quest_chapter_seq = {
        quest_id: seq_idx
        for member_ids in ordered_chapter_quests.values()
        for seq_idx, quest_id in enumerate(member_ids)
    }

    codex_block_subs_by_quest = dl.resolve_codex_block_subquests_map(raw)
    quest_conv_order: dict[int, list[tuple[str, int | None]]] = {}
    quest_subquests_by_id: dict[int, list[dm.RawSubquest]] = {}
    quest_subquest_has_desc: dict[int, dict[int, bool]] = {}
    quest_eff_sub_orders: dict[int, dict[int, int]] = {}
    quest_codex_sub_seq: dict[int, list[int]] = {}
    quest_visible_conv_inputs: dict[int, list[ordering.QuestConversationInput]] = {}
    quest_visible_finish_map: dict[int, dict[int, list[str]]] = {}
    quest_visible_sub_by_talk: dict[int, dict[int, int]] = {}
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

        codex_sub_seq = [
            sid for sid in codex_block_subs_by_quest.get(quest_id, ()) if sid is not None
        ]
        quest_talks = quest_binoutput.talks if quest_binoutput is not None else ()
        eff_sub_orders = ordering.compute_effective_subquest_orders(
            unique_subs,
            codex_sub_seq=codex_sub_seq,
            quest_talks=quest_talks,
        )
        sorted_subs = sorted(unique_subs, key=lambda sub: (eff_sub_orders[sub.sub_id], sub.sub_id))
        quest_subquests_by_id[quest_id] = sorted_subs
        quest_eff_sub_orders[quest_id] = eff_sub_orders
        quest_codex_sub_seq[quest_id] = codex_sub_seq
        subquest_has_desc: dict[int, bool] = {}
        quest_sub_orders: dict[int, int] = {}
        for subquest in sorted_subs:
            desc_chs, desc_en = normalizer.resolve_hash(subquest.desc_hash)
            step_chs, step_en = normalizer.resolve_hash(subquest.step_desc_hash)
            subquest_has_desc[subquest.sub_id] = bool(desc_chs or desc_en or step_chs or step_en)
            eff_ord = eff_sub_orders[subquest.sub_id]
            quest_sub_orders[subquest.sub_id] = eff_ord
            sub_to_quest[subquest.sub_id] = quest_id
            subquest_records.append(
                dm.SubquestRecord(
                    subquest_id=subquest.sub_id,
                    quest_id=quest_id,
                    sub_order=eff_ord,
                    desc_chs=desc_chs,
                    desc_en=desc_en,
                    step_desc_chs=step_chs,
                    step_desc_en=step_en,
                )
            )
        quest_subquest_has_desc[quest_id] = subquest_has_desc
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
            if conv.source_kind == "reminder":
                init_dialog = conv.reminders[0].id
                node_ids = tuple(rem.id for rem in conv.reminders)
            else:
                ordered_lines = ordered_lines_by_conv[conv.conv_key]
                init_dialog = _effective_init_dialog_id(conv, ordered_lines)
                node_ids = tuple(line.node.id for line in ordered_lines)
            ia_info = raw.interaction_infos.get(conv.perform_cfg) if conv.perform_cfg else None
            conv_inputs.append(
                ordering.QuestConversationInput(
                    conv_key=conv.conv_key,
                    source_kind=conv.source_kind,
                    is_narrator=conv.origin_kind == "narrator",
                    talk_id=conv.talk_id,
                    alias_talk_ids=conv.alias_talk_ids,
                    init_dialog_id=init_dialog,
                    coop_sub_id=conv.coop_sub_id,
                    explicit_sub_id=conv.explicit_sub_id,
                    weak_sub_id=conv.weak_sub_id,
                    is_post_subquest_hint=conv.is_post_subquest_hint,
                    quest_links=tuple(conv.quest_links_by_quest.get(quest_id, ())),
                    codex_sub_id=conv.codex_sub_by_quest.get(quest_id),
                    codex_order=conv.codex_pos_by_quest.get(quest_id),
                    next_talk_ids=conv.owner_next_talks,
                    node_ids=node_ids,
                    voice_sig=_build_conv_voice_sig_from_files(
                        conv.source_kind, node_ids, voice_file_dialog, voice_file_reminder
                    ),
                    ia_qbin_dialog_ids=(
                        ia_info.qbin_dialog_ids if ia_info is not None else frozenset()
                    ),
                )
            )
            for done_sub in conv.finish_subs_by_quest.get(quest_id, ()):
                finish_map[done_sub].append(conv.conv_key)
        quest_visible_conv_inputs[quest_id] = conv_inputs
        quest_visible_finish_map[quest_id] = finish_map
        attributed = ordering.attribute_and_order_quest_conversations(
            sorted_subs,
            conv_inputs,
            finish_cond_conv_map=finish_map,
            subquest_has_desc=subquest_has_desc,
            effective_sub_orders=eff_sub_orders,
            codex_sub_seq=codex_sub_seq,
            quest_talks=quest_talks,
            story_data=raw.story_quest_data.get(quest_id),
        )
        quest_conv_order[quest_id] = [(item.conv_key, item.subquest_id) for item in attributed]
        vis_sub_by_talk: dict[int, int] = {}
        for item in attributed:
            if item.subquest_id is not None:
                conv = conv_by_key[item.conv_key]
                for tid in (
                    *((conv.talk_id,) if conv.talk_id is not None else ()),
                    *conv.alias_talk_ids,
                ):
                    vis_sub_by_talk.setdefault(tid, item.subquest_id)
        if vis_sub_by_talk:
            quest_visible_sub_by_talk[quest_id] = vis_sub_by_talk

    quest_primary_activity, activity_records, activity_link_records = _aggregate_activities(
        raw,
        all_quest_ids,
        ordered_chapter_quests,
        quest_chapter_by_id,
        quest_convs_map,
        activity_convs_map,
        normalizer,
        previous_baseline=previous_baseline,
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
        raw,
        sub_order_by_quest,
        sub_to_quest,
        subtitle_resolved,
        codex_block_subs_by_quest=codex_block_subs_by_quest,
        quest_conv_order=quest_conv_order,
        conv_by_key=conv_by_key,
    )

    def conv_init_id(conv: dl.CanonicalConversation) -> int:
        return (
            conv.reminders[0].id
            if conv.source_kind == "reminder"
            else _effective_init_dialog_id(conv, ordered_lines_by_conv[conv.conv_key])
        )

    def fallback_key(conv_key: str) -> tuple[int, int, str]:
        conv = conv_by_key[conv_key]
        return (
            conv.talk_id if conv.talk_id is not None else _MISSING_SORT_ID,
            conv_init_id(conv),
            conv_key,
        )

    def order_group_convs(
        convs: Sequence[dl.CanonicalConversation],
        *,
        use_vo: bool = False,
    ) -> list[str]:
        unique_convs: list[dl.CanonicalConversation] = []
        seen_keys: set[str] = set()
        for conv in convs:
            if conv.conv_key not in seen_keys:
                seen_keys.add(conv.conv_key)
                unique_convs.append(conv)
        vo_sigs: dict[str, ordering.VoiceSignature | None] | None = None
        if use_vo and (voice_file_dialog or voice_file_reminder):
            vo_sigs = {
                conv.conv_key: _build_conv_voice_sig_from_files(
                    conv.source_kind,
                    (rem.id for rem in conv.reminders)
                    if conv.source_kind == "reminder"
                    else (line.node.id for line in ordered_lines_by_conv[conv.conv_key]),
                    voice_file_dialog,
                    voice_file_reminder,
                )
                for conv in unique_convs
            }
        return ordering.order_group_conversations(
            [
                ordering.GroupConversationInput(
                    conv_key=conv.conv_key,
                    talk_id=conv.talk_id,
                    alias_talk_ids=conv.alias_talk_ids,
                    origin_kind=conv.origin_kind,
                    init_dialog_id=conv_init_id(conv),
                    next_talk_ids=conv.owner_next_talks,
                )
                for conv in unique_convs
            ],
            vo_sigs=vo_sigs,
        )

    entries_by_collection: dict[str, list[_CollectionEntry]] = {}
    for quest_id in all_quest_ids:
        entries_by_collection[f"quest:{quest_id}"] = [
            (
                conv_key,
                sub_id,
                (conv := conv_by_key[conv_key]).owner_link_source or "unassociated",
                conv.default_init_dialog,
            )
            for conv_key, sub_id in quest_conv_order[quest_id]
        ]
    for target_id in sorted(activity_convs_map):
        ordered_keys = order_group_convs(activity_convs_map[target_id], use_vo=True)
        entries_by_collection[f"activity_talk:{target_id}"] = [
            (
                conv_key,
                None,
                (conv := conv_by_key[conv_key]).owner_link_source or "unassociated",
                conv.default_init_dialog,
            )
            for conv_key in ordered_keys
        ]
    for target_id in sorted(anecdote_convs_map):
        ordered_keys = order_group_convs(anecdote_convs_map[target_id])
        entries_by_collection[f"anecdote:{target_id}"] = [
            (
                conv_key,
                None,
                (conv := conv_by_key[conv_key]).owner_link_source or "unassociated",
                conv.default_init_dialog,
            )
            for conv_key in ordered_keys
        ]
    for collection_id in sorted(entity_convs_map, key=_collection_meta_sort):
        ordered_keys = order_group_convs(entity_convs_map[collection_id])
        entries_by_collection[collection_id] = [
            (
                conv_key,
                None,
                (conv := conv_by_key[conv_key]).owner_link_source or "unassociated",
                conv.default_init_dialog,
            )
            for conv_key in ordered_keys
        ]
    for collection_id in sorted(talk_type_convs_map, key=_collection_meta_sort):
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
        origin_kind: ct.ConversationOriginKind | None = None,
        origin_label_chs: str = "",
        origin_label_en: str = "",
        has_dialog_chains: bool = False,
        conds_json: str = "",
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
                origin_kind=origin_kind,
                origin_label_chs=origin_label_chs,
                origin_label_en=origin_label_en,
                has_dialog_chains=has_dialog_chains,
                conds_json=conds_json,
            )
        )
        return conversation_id

    def stage_dialog_lines(
        conversation_id: int,
        collection_id: str,
        ordered_lines: Sequence[ordering.OrderedDialogLine],
    ) -> None:
        get_sig = signal_cache.get
        append_sig = staged_signals.append
        append_line = staged_lines.append
        for ordered_line in ordered_lines:
            node = ordered_line.node
            assert node.content_hash is not None
            key: _DialogSignalKey = (
                node.talk_role_type,
                node.talk_role_id,
                node.role_name_hash,
                node.title_hash,
            )
            if (signal := get_sig(key)) is None:
                signal = signal_cache[key] = spk.resolve_line_signals(
                    normalizer=normalizer,
                    npcs=raw.npcs,
                    gadgets=raw.gadgets,
                    talk_role_type=node.talk_role_type,
                    talk_role_id=node.talk_role_id,
                    role_name_hash=node.role_name_hash,
                    title_hash=node.title_hash,
                )
            append_sig(signal)
            nxt_ids = ordered_line.next_dialog_ids
            if not nxt_ids:
                next_json = ""
            elif len(nxt_ids) == 1:
                next_json = f"[{nxt_ids[0]}]"
            else:
                next_json = f"[{','.join(map(str, nxt_ids))}]"
            append_line(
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
        is_labeled_pool = collection_id in ("talk_type:FREE", "talk_type:GADGET")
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
                            conv.nodes,
                            conv.nonempty_node_ids,
                            init_dialog_id=link_init,
                            interaction_info=(
                                raw.interaction_infos.get(conv.perform_cfg)
                                if conv.perform_cfg
                                else None
                            ),
                        )
                    )
            else:
                ordered_lines = ordered_lines_by_conv[conv_key]
            coll_line_count += len(ordered_lines)
            origin_label_chs = ""
            origin_label_en = ""
            if conv.origin_kind == "gift_set" and conv.gift_suite_id is not None:
                if (suite := raw.furniture_suites.get(conv.gift_suite_id)) is not None:
                    origin_label_chs, origin_label_en = normalizer.resolve_hash(suite.name_hash)
            elif is_labeled_pool:
                if (
                    conv.origin_npc_id is not None
                    and (npc := raw.npcs.get(conv.origin_npc_id)) is not None
                ):
                    origin_label_chs, origin_label_en = normalizer.resolve_hash(npc.name_hash)
                if not origin_label_chs and not origin_label_en:
                    origin_label_chs, origin_label_en = _resolve_gadget_prop_label(
                        ordered_lines, raw, normalizer
                    )
            conds_json = _extract_condition_badges_json(
                conv.owner_begin_conds,
                conv.owner_begin_cond_comb,
                collection_id=collection_id,
                raw=raw,
                sub_to_quest=sub_to_quest,
                quest_titles=quest_titles,
                normalizer=normalizer,
            )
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
                origin_kind=conv.origin_kind,
                origin_label_chs=origin_label_chs,
                origin_label_en=origin_label_en,
                has_dialog_chains=conv.has_dialog_chains,
                conds_json=conds_json,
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
    line_cls = dm.DialogueLineRecord
    if resolved_by_hash is None:
        dialogue_line_records = [
            line_cls(
                line_id,
                conversation_id,
                collection_id,
                seq_idx,
                node_id,
                str(content_hash),
                None,
                None,
                unified.speaker_id,
                unified.override_speaker_id,
                unified.title_speaker_id,
                unified.talk_role_type,
                unified.talk_role_id,
                is_choice,
                next_json,
            )
            for line_id, (
                (
                    conversation_id,
                    collection_id,
                    seq_idx,
                    node_id,
                    content_hash,
                    next_json,
                    is_choice,
                ),
                unified,
            ) in enumerate(zip(staged_lines, unified_speakers, strict=True), start=1)
        ]
    else:
        get_res = resolved_by_hash.__getitem__
        dialogue_line_records = [
            line_cls(
                line_id,
                conversation_id,
                collection_id,
                seq_idx,
                node_id,
                res[0],
                res[1],
                res[2],
                unified.speaker_id,
                unified.override_speaker_id,
                unified.title_speaker_id,
                unified.talk_role_type,
                unified.talk_role_id,
                is_choice,
                next_json,
            )
            for line_id, (
                (
                    conversation_id,
                    collection_id,
                    seq_idx,
                    node_id,
                    content_hash,
                    next_json,
                    is_choice,
                ),
                unified,
            ) in enumerate(zip(staged_lines, unified_speakers, strict=True), start=1)
            for res in (get_res(content_hash),)
        ]

    voiced_line_ids: set[int] = set()
    voiced_count_by_collection: dict[str, int] = {}
    if voice_file_dialog or voice_file_reminder:
        reminder_conv_ids = {
            conv.conversation_id for conv in conversation_records if conv.source_kind == "reminder"
        }
        add_voiced = voiced_line_ids.add
        get_vc = voiced_count_by_collection.get
        if not reminder_conv_ids:
            for line in dialogue_line_records:
                if line.dialog_node_id in voice_file_dialog:
                    add_voiced(line.line_id)
                    cid = line.collection_id
                    voiced_count_by_collection[cid] = get_vc(cid, 0) + 1
        else:
            for line in dialogue_line_records:
                if (
                    line.dialog_node_id in voice_file_reminder
                    if line.conversation_id in reminder_conv_ids
                    else line.dialog_node_id in voice_file_dialog
                ):
                    add_voiced(line.line_id)
                    cid = line.collection_id
                    voiced_count_by_collection[cid] = get_vc(cid, 0) + 1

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
                is_new=(
                    previous_baseline is not None
                    and chapter_id not in previous_baseline.chapter_ids
                ),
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
                voiced_line_count=voiced_count_by_collection.get(collection_id, 0),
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
    for collection_id in sorted(entity_convs_map, key=_collection_meta_sort):
        kind, sort_order, source_id = _parse_collection_meta(collection_id)
        title_pair, desc_pair = _resolve_collection_title_desc(collection_id, raw, normalizer)
        add_collection(
            collection_id,
            kind,
            sort_order=sort_order,
            source_id=source_id,
            title=title_pair,
            desc=desc_pair,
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
    collection_records.sort(key=lambda coll: _collection_meta_sort(coll.collection_id))

    fallback_speaker_ids_by_collection: dict[str, tuple[int, ...]] = {}
    redacted_voice_cues: list[dm.RedactedVoiceCueRecord] = []
    redacted_talks: list[dm.RedactedTalkRecord] = []
    redacted_lines: list[dm.RedactedLineRecord] = []
    if beta_provenance is not None:
        voice_refs_by_key = {
            (entry.source_ns, entry.dialog_node_id): entry.refs for entry in voice_entries
        }
        (
            speaker_records,
            collection_records,
            chapter_records,
            activity_records,
            activity_link_records,
            fallback_speaker_ids_by_collection,
            redacted_voice_cues,
            redacted_talks,
            redacted_lines,
        ) = _attach_redacted_metadata(
            raw=raw,
            valid_text_hashes=valid_text_hashes,
            beta_provenance=beta_provenance,
            normalizer=normalizer,
            counts_by_collection=counts_by_collection,
            ordered_chapter_quests=ordered_chapter_quests,
            voice_refs_by_key=voice_refs_by_key,
            quest_subquests_by_id=quest_subquests_by_id,
            quest_subquest_has_desc=quest_subquest_has_desc,
            quest_eff_sub_orders=quest_eff_sub_orders,
            quest_codex_sub_seq=quest_codex_sub_seq,
            quest_visible_conv_inputs=quest_visible_conv_inputs,
            quest_visible_finish_map=quest_visible_finish_map,
            quest_visible_sub_by_talk=quest_visible_sub_by_talk,
            previous_baseline=previous_baseline,
            speaker_records=speaker_records,
            dialogue_line_records=dialogue_line_records,
            collection_records=collection_records,
            chapter_records=chapter_records,
            activity_records=activity_records,
            activity_link_records=activity_link_records,
        )

    if skip_changelog:
        changelog_lines: list[dm.DialogueChangelogLineRecord] = []
        changelog_collections: list[dm.DialogueChangelogCollectionRecord] = []
        changelog_speakers: list[dm.DialogueChangelogSpeakerRecord] = []
    else:
        changelog_lines, changelog_collections, changelog_speakers = compute_dialogue_changelog(
            collections=collection_records,
            conversations=conversation_records,
            dialogue_lines=dialogue_line_records,
            baseline=previous_baseline,
            baseline_doc_id_by_key_chs=baseline_doc_id_by_key_chs,
            baseline_doc_id_by_key_en=baseline_doc_id_by_key_en,
            voiced_line_ids=voiced_line_ids,
            fallback_speaker_ids_by_collection=fallback_speaker_ids_by_collection,
        )
    return dm.DialogueBuildResult(
        version=raw.version,
        previous_version=(
            previous_baseline.version
            if previous_baseline is not None and not skip_changelog
            else None
        ),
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
            voiced_line_ids=voiced_line_ids,
            fallback_speaker_ids_by_collection=fallback_speaker_ids_by_collection,
        ),
        changelog_lines=changelog_lines,
        changelog_collections=changelog_collections,
        changelog_speakers=changelog_speakers,
        voice_entries=list(voice_entries),
        redacted_voice_cues=redacted_voice_cues,
        redacted_talks=redacted_talks,
        redacted_lines=redacted_lines,
    )
