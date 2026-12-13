from __future__ import annotations

import itertools
import logging
import operator
from collections import defaultdict, deque
from collections.abc import Callable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from typing import Literal

import msgspec

from homodgcat.core.types import ConversationSourceKind
from homodgcat.dialogue import models as dm
from homodgcat.dialogue.ordering import QUEST_CONTENT_COMPLETE_TALK, partition_dialog_components

logger = logging.getLogger(__name__)

type _LinkTargetKind = Literal["anecdote", "quest", "activity"]
_TARGET_RANK: dict[_LinkTargetKind, int] = {"anecdote": 0, "quest": 1, "activity": 2}
_CONTEXT_PREFS: dict[str, tuple[str, str]] = {
    "activity": ("BinOutput/Talk/Activity/", "ACTIVITY"),
    "anecdote": ("BinOutput/Talk/Storyboard/", "STORYBOARD"),
    "gadget": ("BinOutput/Talk/Gadget/", "GADGET"),
}

_PRIO_QUEST_DIALOG = 1
_PRIO_QUEST_TALK = 2
_PRIO_GROUP = 3
_PRIO_FINISH_COND = 4
_PRIO_TALK_EXCEL = 5
_PRIO_CODEX_QUEST = 6


@dataclass(slots=True)
class _LinkRef:
    priority: int
    link_source: str
    target_kind: _LinkTargetKind
    target_id: int
    init_dialog: int | None = None


@dataclass(slots=True)
class CanonicalConversation:
    conv_key: str
    source_kind: ConversationSourceKind
    talk_id: int | None
    talk_type: str | None
    source_paths: list[str]
    nodes: tuple[dm.RawDialogNode, ...]
    nonempty_node_ids: frozenset[int]
    reminders: tuple[dm.RawReminder, ...] = ()
    coop_sub_id: int | None = None
    links: list[_LinkRef] = field(default_factory=list)
    quest_links_by_quest: dict[int, list[dm.RawQuestTalkLink]] = field(default_factory=dict)
    finish_subs_by_quest: dict[int, set[int]] = field(default_factory=dict)
    codex_sub_by_quest: dict[int, int] = field(default_factory=dict)
    codex_pos_by_quest: dict[int, tuple[int, int]] = field(default_factory=dict)
    unassociated_collection_id: str = ""
    default_init_dialog: int | None = None


def build_codex_chapter_maps(
    quest_codex: Sequence[dm.RawQuestCodexEntry],
) -> tuple[dict[int, int], dict[int, dict[int, int]]]:
    chapter_by_quest: dict[int, int] = {}
    sort_by_chapter: dict[int, dict[int, int]] = defaultdict(dict)
    for entry in quest_codex:
        chapter_by_quest.setdefault(entry.quest_id, entry.chapter_id)
        chapter_sort = sort_by_chapter[entry.chapter_id]
        prev = chapter_sort.get(entry.quest_id)
        if prev is None or entry.sort_order < prev:
            chapter_sort[entry.quest_id] = entry.sort_order
    return chapter_by_quest, dict(sort_by_chapter)


def effective_quest_chapter_id(
    quest: dm.RawQuest,
    chapters: Mapping[int, dm.RawChapter],
    codex_chapter_by_quest: Mapping[int, int] | None = None,
) -> int | None:
    if quest.chapter_id is not None and quest.chapter_id in chapters:
        return quest.chapter_id
    if (
        codex_chapter_by_quest is not None
        and (cid := codex_chapter_by_quest.get(quest.id)) is not None
        and cid in chapters
    ):
        return cid
    return None


def collect_claimed_pool_ids(
    all_convs: Sequence[CanonicalConversation],
) -> tuple[set[int], set[int]]:
    claimed_gd: set[int] = set()
    claimed_rem: set[int] = set()
    for conv in all_convs:
        if conv.source_kind == "global_dialog":
            claimed_gd.update(conv.nonempty_node_ids)
        elif conv.source_kind == "reminder":
            claimed_rem.update(conv.nonempty_node_ids)
    return claimed_gd, claimed_rem


def _make_hash_checker(
    has_text_key: Callable[[str], bool] | None,
    valid_text_hashes: AbstractSet[int] | None,
) -> Callable[[int | None], bool]:
    if valid_text_hashes is not None:
        return lambda text_hash: bool(text_hash) and text_hash in valid_text_hashes
    if has_text_key is not None:
        return lambda text_hash: bool(text_hash) and has_text_key(str(text_hash))
    raise ValueError(
        "deduplicate_and_link_conversations requires has_text_key or valid_text_hashes"
    )


def _resolve_talk_candidate(
    convs_by_talk_id: Mapping[int, list[CanonicalConversation]],
    talk_id: int,
    context: str,
) -> CanonicalConversation | None:
    candidates = convs_by_talk_id.get(talk_id)
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]
    if context == "quest":
        preferred = [
            conv
            for conv in candidates
            if any(path.startswith("BinOutput/Talk/Quest/") for path in conv.source_paths)
        ] or [conv for conv in candidates if conv.talk_type is None]
    elif (rule := _CONTEXT_PREFS.get(context)) is not None:
        prefix, expected_type = rule
        preferred = [
            conv
            for conv in candidates
            if any(path.startswith(prefix) for path in conv.source_paths)
            or conv.talk_type == expected_type
        ]
    else:
        preferred = candidates
    chosen = preferred or candidates
    return chosen[0] if len(chosen) == 1 else None


def _partition_codex_runs(
    items: Sequence[tuple[int, int, tuple[int, ...], list[int]]],
) -> list[list[tuple[int, int, tuple[int, ...], list[int]]]]:
    if not items:
        return []
    by_item_id: dict[int, int] = {}
    for idx, (_, item_id, _, _) in enumerate(items):
        by_item_id.setdefault(item_id, idx)
    undirected: dict[int, set[int]] = defaultdict(set)
    for idx, (_, _, next_ids, _) in enumerate(items):
        for nxt in next_ids:
            if (nxt_idx := by_item_id.get(nxt)) is not None and nxt_idx != idx:
                undirected[idx].add(nxt_idx)
                undirected[nxt_idx].add(idx)
    visited: set[int] = set()
    runs: list[list[tuple[int, int, tuple[int, ...], list[int]]]] = []
    for start in range(len(items)):
        if start in visited:
            continue
        comp_idxs: list[int] = []
        queue: deque[int] = deque([start])
        visited.add(start)
        while queue:
            cur = queue.popleft()
            comp_idxs.append(cur)
            for nb in undirected.get(cur, ()):
                if nb not in visited:
                    visited.add(nb)
                    queue.append(nb)
        comp_idxs.sort()
        runs.append([items[idx] for idx in comp_idxs])
    return runs


def _apply_codex_links(
    raw: dm.RawDialogueSnapshot,
    conv_by_key: dict[str, CanonicalConversation],
    is_valid: Callable[[int | None], bool],
    *,
    for_baseline: bool,
) -> None:
    if not raw.codex_quests:
        return
    convs_by_node_id: dict[int, list[CanonicalConversation]] = defaultdict(list)
    for conv in conv_by_key.values():
        if conv.source_kind in ("talk", "quest_dialog"):
            for node_id in conv.nonempty_node_ids:
                convs_by_node_id[node_id].append(conv)
    gd_by_id = {node.id: node for node in raw.global_dialog_nodes if is_valid(node.content_hash)}
    rem_by_id = {rem.id: rem for rem in raw.reminders if is_valid(rem.content_hash)}
    claimed_gd: set[int] = set()
    claimed_rem: set[int] = set()

    for quest_id in sorted(raw.codex_quests):
        if quest_id not in raw.quests:
            continue
        codex_quest = raw.codex_quests[quest_id]
        desc_to_subs: dict[int, list[int]] = defaultdict(list)
        if (qbin := raw.quest_binoutputs.get(quest_id)) is not None:
            for sub in qbin.subquests:
                if sub.desc_hash is not None:
                    desc_to_subs[sub.desc_hash].append(sub.sub_id)
        unique_sub_by_desc = {
            desc_hash: sub_ids[0]
            for desc_hash, sub_ids in desc_to_subs.items()
            if len(sub_ids) == 1
        }
        for sub_idx, codex_sub in enumerate(codex_quest.subquests):
            matched_sub_id = (
                unique_sub_by_desc.get(codex_sub.title_hash)
                if codex_sub.title_hash is not None
                else None
            )
            gd_items: list[tuple[int, int, tuple[int, ...], list[int]]] = []
            rem_items: list[tuple[int, int, tuple[int, ...], list[int]]] = []
            for item_order, item in enumerate(codex_sub.items):
                item_gd: list[int] = []
                item_rem: list[int] = []
                for dlg in item.dialogs:
                    if dlg.is_reminder:
                        if dlg.sound_id in rem_by_id and dlg.sound_id not in claimed_rem:
                            item_rem.append(dlg.sound_id)
                        continue
                    if matched_convs := convs_by_node_id.get(dlg.sound_id):
                        already_in_quest = [
                            conv
                            for conv in matched_convs
                            if any(
                                ref.target_kind == "quest" and ref.target_id == quest_id
                                for ref in conv.links
                            )
                        ]
                        if already_in_quest:
                            targets = already_in_quest
                        elif unlinked := [conv for conv in matched_convs if not conv.links]:
                            chosen = min(
                                unlinked, key=lambda c: (-len(c.nonempty_node_ids), c.conv_key)
                            )
                            chosen.links.append(
                                _LinkRef(_PRIO_CODEX_QUEST, "codex_quest", "quest", quest_id)
                            )
                            targets = [chosen]
                        else:
                            targets = []
                        if not for_baseline:
                            for conv in targets:
                                conv.codex_pos_by_quest.setdefault(quest_id, (sub_idx, item_order))
                                if matched_sub_id is not None:
                                    conv.codex_sub_by_quest.setdefault(quest_id, matched_sub_id)
                    elif dlg.sound_id in gd_by_id and dlg.sound_id not in claimed_gd:
                        item_gd.append(dlg.sound_id)
                if item_gd:
                    gd_items.append((item_order, item.item_id, item.next_item_ids, item_gd))
                if item_rem:
                    rem_items.append((item_order, item.item_id, item.next_item_ids, item_rem))

            for run in _partition_codex_runs(gd_items):
                first_node_by_item = {
                    item_id: node_ids[0] for _, item_id, _, node_ids in run if node_ids
                }
                ordered_ids: list[int] = []
                seen_ids: set[int] = set()
                extra_next: dict[int, list[int]] = defaultdict(list)
                for _, _, next_item_ids, node_ids in run:
                    unique_item_ids = [
                        nid for nid in dict.fromkeys(node_ids) if nid not in claimed_gd
                    ]
                    if not unique_item_ids:
                        continue
                    for nid in unique_item_ids:
                        if nid not in seen_ids:
                            seen_ids.add(nid)
                            ordered_ids.append(nid)
                    for prev_n, cur_n in itertools.pairwise(unique_item_ids):
                        if cur_n not in extra_next[prev_n]:
                            extra_next[prev_n].append(cur_n)
                    last_n = unique_item_ids[-1]
                    for nxt_item in next_item_ids:
                        if (
                            (target_n := first_node_by_item.get(nxt_item)) is not None
                            and target_n != last_n
                            and target_n not in extra_next[last_n]
                        ):
                            extra_next[last_n].append(target_n)
                if not ordered_ids:
                    continue
                claimed_gd.update(ordered_ids)
                run_id_set = frozenset(ordered_ids)
                augmented_nodes: list[dm.RawDialogNode] = []
                for nid in ordered_ids:
                    orig = gd_by_id[nid]
                    merged_next: list[int] = [
                        target for target in orig.next_dialogs if target in run_id_set
                    ]
                    for target in extra_next.get(nid, ()):
                        if target in run_id_set and target not in merged_next:
                            merged_next.append(target)
                    augmented_nodes.append(
                        msgspec.structs.replace(orig, next_dialogs=tuple(merged_next))
                    )
                conv_key = f"codex_gd:{quest_id}:{min(ordered_ids)}"
                conv_by_key[conv_key] = CanonicalConversation(
                    conv_key=conv_key,
                    source_kind="global_dialog",
                    talk_id=None,
                    talk_type=None,
                    source_paths=[] if for_baseline else [f"BinOutput/CodexQuest/{quest_id}.json"],
                    nodes=tuple(augmented_nodes),
                    nonempty_node_ids=run_id_set,
                    links=[
                        _LinkRef(
                            _PRIO_CODEX_QUEST, "codex_quest", "quest", quest_id, ordered_ids[0]
                        )
                    ],
                    codex_sub_by_quest=(
                        {quest_id: matched_sub_id}
                        if not for_baseline and matched_sub_id is not None
                        else {}
                    ),
                    codex_pos_by_quest=(
                        {quest_id: (sub_idx, run[0][0])} if not for_baseline else {}
                    ),
                )

            for run in _partition_codex_runs(rem_items):
                ordered_rem_ids: list[int] = []
                seen_rems: set[int] = set()
                for _, _, _, rem_ids in run:
                    for rid in rem_ids:
                        if rid not in claimed_rem and rid not in seen_rems:
                            seen_rems.add(rid)
                            ordered_rem_ids.append(rid)
                if not ordered_rem_ids:
                    continue
                claimed_rem.update(ordered_rem_ids)
                run_rem_set = frozenset(ordered_rem_ids)
                ordered_rems = tuple(
                    msgspec.structs.replace(
                        rem_by_id[rid],
                        next_reminder_id=(
                            ordered_rem_ids[idx + 1] if idx + 1 < len(ordered_rem_ids) else None
                        ),
                    )
                    for idx, rid in enumerate(ordered_rem_ids)
                )
                conv_key = f"codex_rem:{quest_id}:{min(ordered_rem_ids)}"
                conv_by_key[conv_key] = CanonicalConversation(
                    conv_key=conv_key,
                    source_kind="reminder",
                    talk_id=None,
                    talk_type=None,
                    source_paths=[] if for_baseline else [f"BinOutput/CodexQuest/{quest_id}.json"],
                    nodes=(),
                    reminders=ordered_rems,
                    nonempty_node_ids=run_rem_set,
                    links=[
                        _LinkRef(
                            _PRIO_CODEX_QUEST,
                            "codex_quest",
                            "quest",
                            quest_id,
                            ordered_rem_ids[0],
                        )
                    ],
                    codex_sub_by_quest=(
                        {quest_id: matched_sub_id}
                        if not for_baseline and matched_sub_id is not None
                        else {}
                    ),
                    codex_pos_by_quest=(
                        {quest_id: (sub_idx, run[0][0])} if not for_baseline else {}
                    ),
                )


def _finalize_links(
    all_convs: Sequence[CanonicalConversation], *, for_baseline: bool = False
) -> None:
    for conv in all_convs:
        if not conv.links:
            if not for_baseline:
                talk_type = conv.talk_type
                bucket = (
                    talk_type
                    if (talk_type and talk_type in dm.TALK_TYPE_SORT_ORDER and talk_type != "OTHER")
                    else "OTHER"
                )
                conv.unassociated_collection_id = f"talk_type:{bucket}"
                conv.default_init_dialog = None
            continue

        active = (
            [ref for ref in conv.links if ref.priority <= _PRIO_GROUP]
            or [ref for ref in conv.links if ref.priority == _PRIO_FINISH_COND]
            or [ref for ref in conv.links if ref.priority == _PRIO_TALK_EXCEL]
            or conv.links
        )
        if for_baseline:
            conv.links = active
            continue

        best: dict[tuple[_LinkTargetKind, int], _LinkRef] = {}
        for ref in active:
            target_key = (ref.target_kind, ref.target_id)
            if (prev := best.get(target_key)) is None:
                best[target_key] = ref
                continue
            rank_new = (ref.priority, 0 if ref.init_dialog else 1, ref.link_source)
            rank_prev = (prev.priority, 0 if prev.init_dialog else 1, prev.link_source)
            winner, loser = (ref, prev) if rank_new < rank_prev else (prev, ref)
            merged_init = (
                winner.init_dialog if winner.init_dialog is not None else loser.init_dialog
            )
            best[target_key] = _LinkRef(
                winner.priority,
                winner.link_source,
                winner.target_kind,
                winner.target_id,
                merged_init,
            )

        deduped = sorted(
            best.values(),
            key=lambda ref: (_TARGET_RANK[ref.target_kind], ref.priority, ref.target_id),
        )
        conv.links = deduped
        conv.unassociated_collection_id = ""
        conv.default_init_dialog = next(
            (ref.init_dialog for ref in deduped if ref.init_dialog is not None), None
        )


def _nonempty_and_raw(
    nodes: Sequence[dm.RawDialogNode], is_valid: Callable[[int | None], bool]
) -> tuple[frozenset[int], frozenset[int]] | None:
    nonempty = frozenset(node.id for node in nodes if is_valid(node.content_hash))
    if not nonempty:
        return None
    raw_ids = nonempty if len(nonempty) == len(nodes) else frozenset(node.id for node in nodes)
    return nonempty, raw_ids


def deduplicate_and_link_conversations(
    raw: dm.RawDialogueSnapshot,
    *,
    has_text_key: Callable[[str], bool] | None = None,
    valid_text_hashes: AbstractSet[int] | None = None,
    for_baseline: bool = False,
) -> tuple[list[CanonicalConversation], dict[str, CanonicalConversation]]:
    is_valid = _make_hash_checker(has_text_key, valid_text_hashes)

    conv_by_key: dict[str, CanonicalConversation] = {}
    convs_by_talk_id: dict[int, list[CanonicalConversation]] = defaultdict(list)
    ordinary_by_sig: dict[tuple[int, frozenset[int]], CanonicalConversation] = {}
    quest_node_sets: set[frozenset[int]] = set()

    for talk in sorted(raw.ordinary_talks, key=operator.attrgetter("talk_id", "source_path")):
        if (
            not talk.dialog_list
            or (extracted := _nonempty_and_raw(talk.dialog_list, is_valid)) is None
        ):
            continue
        nonempty, raw_node_ids = extracted
        if talk.source_path.startswith("BinOutput/Talk/Quest/"):
            quest_node_sets.add(raw_node_ids)
        signature = (talk.talk_id, raw_node_ids)
        if (existing := ordinary_by_sig.get(signature)) is not None:
            existing.source_paths.append(talk.source_path)
            if existing.talk_type is None and talk.talk_type is not None:
                existing.talk_type = talk.talk_type
            continue
        conv_key = f"talk:{talk.talk_id}:{min(raw_node_ids)}:{len(convs_by_talk_id[talk.talk_id])}"
        conv = CanonicalConversation(
            conv_key,
            "talk",
            talk.talk_id,
            talk.talk_type,
            [talk.source_path],
            talk.dialog_list,
            nonempty,
        )
        ordinary_by_sig[signature] = conv_by_key[conv_key] = conv
        convs_by_talk_id[talk.talk_id].append(conv)

    seen_coop: set[tuple[int, frozenset[int]]] = set()
    for talk in sorted(
        raw.coop_talks, key=lambda item: (item.coop_sub_id or 0, item.talk_id, item.source_path)
    ):
        if (
            not talk.dialog_list
            or talk.coop_sub_id is None
            or (extracted := _nonempty_and_raw(talk.dialog_list, is_valid)) is None
        ):
            continue
        nonempty, raw_node_ids = extracted
        coop_sig = (talk.coop_sub_id, raw_node_ids)
        if raw_node_ids in quest_node_sets or coop_sig in seen_coop:
            continue
        seen_coop.add(coop_sig)
        conv_key = f"coop:{talk.coop_sub_id}:{talk.talk_id}:{min(raw_node_ids)}"
        conv = CanonicalConversation(
            conv_key,
            "talk",
            talk.talk_id,
            "COOP",
            [talk.source_path],
            talk.dialog_list,
            nonempty,
            coop_sub_id=talk.coop_sub_id,
        )
        quest_id = talk.coop_sub_id // 100
        if quest_id in raw.quests:
            conv.links.append(_LinkRef(_PRIO_QUEST_TALK, "coop", "quest", quest_id))
        else:
            logger.warning(
                "Coop talk %d (%s) references missing quest %d; routing to talk_type:COOP",
                talk.talk_id,
                talk.source_path,
                quest_id,
            )
        conv_by_key[conv_key] = conv

    for quest_id in sorted(raw.quest_binoutputs):
        if quest_id not in raw.quests:
            continue
        quest_binoutput = raw.quest_binoutputs[quest_id]
        if quest_binoutput.dialog_list and (
            nonempty := frozenset(
                node.id for node in quest_binoutput.dialog_list if is_valid(node.content_hash)
            )
        ):
            components = (
                [((), nonempty)]
                if for_baseline
                else partition_dialog_components(quest_binoutput.dialog_list, nonempty)
            )
            for comp_nodes, comp_nonempty in components:
                conv_key = f"quest_dialog:{quest_id}:{min(comp_nonempty)}"
                conv_by_key[conv_key] = CanonicalConversation(
                    conv_key,
                    "quest_dialog",
                    None,
                    None,
                    [] if for_baseline else [f"BinOutput/Quest/{quest_id}.json"],
                    comp_nodes,
                    comp_nonempty,
                    links=[_LinkRef(_PRIO_QUEST_DIALOG, "quest_dialog", "quest", quest_id)],
                )

        for quest_link in quest_binoutput.talks:
            if (
                conv := _resolve_talk_candidate(convs_by_talk_id, quest_link.talk_id, "quest")
            ) is None:
                continue
            if not for_baseline:
                conv.quest_links_by_quest.setdefault(quest_id, []).append(quest_link)
            conv.links.append(
                _LinkRef(_PRIO_QUEST_TALK, "quest_talk", "quest", quest_id, quest_link.init_dialog)
            )

        for subquest in quest_binoutput.subquests:
            for finish_cond in subquest.finish_conds:
                if finish_cond.type != QUEST_CONTENT_COMPLETE_TALK or not finish_cond.param:
                    continue
                if (
                    conv := _resolve_talk_candidate(convs_by_talk_id, finish_cond.param[0], "quest")
                ) is None:
                    continue
                if not for_baseline:
                    conv.finish_subs_by_quest.setdefault(quest_id, set()).add(subquest.sub_id)
                conv.links.append(_LinkRef(_PRIO_FINISH_COND, "finish_cond", "quest", quest_id))

    def link_talk(
        talk_link: dm.RawTalkLink,
        context: str,
        priority: int,
        link_source: str,
        target_kind: _LinkTargetKind,
        targets: Sequence[int],
    ) -> None:
        if (conv := _resolve_talk_candidate(convs_by_talk_id, talk_link.talk_id, context)) is None:
            return
        conv.links.extend(
            _LinkRef(priority, link_source, target_kind, target_id, talk_link.init_dialog)
            for target_id in targets
        )

    anecdotes_by_storyboard: dict[int, list[int]] = defaultdict(list)
    for anecdote_id in sorted(raw.anecdotes):
        for storyboard_id in raw.anecdotes[anecdote_id].storyboard_ids:
            anecdotes_by_storyboard[storyboard_id].append(anecdote_id)

    for talk_link in raw.storyboard_group_links:
        if talk_link.target_id is not None and (
            anecdote_ids := anecdotes_by_storyboard.get(talk_link.target_id)
        ):
            link_talk(
                talk_link, "anecdote", _PRIO_GROUP, "storyboard_group", "anecdote", anecdote_ids
            )
    for talk_link in raw.activity_group_links:
        if talk_link.target_id is not None and talk_link.target_id in raw.activities:
            link_talk(
                talk_link,
                "activity",
                _PRIO_GROUP,
                "activity_group",
                "activity",
                (talk_link.target_id,),
            )
    for talk_link in raw.gadget_group_links:
        if talk_link.target_id is not None and talk_link.target_id in raw.quests:
            link_talk(
                talk_link, "gadget", _PRIO_GROUP, "gadget_group", "quest", (talk_link.target_id,)
            )
    for talk_link in raw.talk_excel_links:
        if talk_link.target_id is None:
            continue
        is_activity = talk_link.load_type == "TALK_ACTIVITY"
        if talk_link.target_id in (raw.activities if is_activity else raw.quests):
            context: str = "activity" if is_activity else "quest"
            target_kind: _LinkTargetKind = "activity" if is_activity else "quest"
            link_talk(
                talk_link,
                context,
                _PRIO_TALK_EXCEL,
                "talk_excel",
                target_kind,
                (talk_link.target_id,),
            )

    _apply_codex_links(raw, conv_by_key, is_valid, for_baseline=for_baseline)
    all_convs = list(conv_by_key.values())
    _finalize_links(all_convs, for_baseline=for_baseline)
    return all_convs, conv_by_key


def build_dialogue_baseline(
    raw: dm.RawDialogueSnapshot,
    *,
    has_text_key: Callable[[str], bool] | None = None,
    valid_text_hashes: AbstractSet[int] | None = None,
) -> dm.DialogueBaselineSnapshot:
    is_valid = _make_hash_checker(has_text_key, valid_text_hashes)
    all_convs, _ = deduplicate_and_link_conversations(
        raw, has_text_key=has_text_key, valid_text_hashes=valid_text_hashes, for_baseline=True
    )
    bounded: set[str] = set()
    line_keys: set[dm.BaselineLineKey] = set()
    for conv in all_convs:
        for ref in conv.links:
            if ref.target_kind == "quest":
                bounded.add(f"quest:{ref.target_id}")
            elif ref.target_kind == "activity":
                bounded.add(f"activity_talk:{ref.target_id}")
            else:
                bounded.add(f"{ref.target_kind}:{ref.target_id}")
        line_keys.update((conv.source_kind, node_id) for node_id in conv.nonempty_node_ids)
    line_keys.update(
        ("global_dialog", node.id)
        for node in raw.global_dialog_nodes
        if is_valid(node.content_hash)
    )
    line_keys.update(
        ("reminder", reminder.id) for reminder in raw.reminders if is_valid(reminder.content_hash)
    )
    return dm.DialogueBaselineSnapshot(
        version=raw.version,
        bounded_collection_ids=frozenset(bounded),
        line_keys=frozenset(line_keys),
    )
