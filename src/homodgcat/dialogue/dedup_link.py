from __future__ import annotations

import itertools
import logging
import operator
from collections import defaultdict, deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from typing import Literal

import msgspec

from homodgcat.config.models import SubstitutionTable
from homodgcat.core.types import ConversationSourceKind
from homodgcat.dialogue import models as dm
from homodgcat.dialogue import speakers as spk
from homodgcat.dialogue.ordering import QUEST_CONTENT_COMPLETE_TALK, partition_dialog_components

logger = logging.getLogger(__name__)

type _LinkTargetKind = Literal["anecdote", "quest", "activity"]
type _RedactedTargetKind = Literal["anecdote", "withheld_anecdote", "quest", "activity"]
_TARGET_RANK: dict[_LinkTargetKind, int] = {"anecdote": 0, "quest": 1, "activity": 2}
_REDACTED_TARGET_RANK: dict[_RedactedTargetKind, int] = {
    "anecdote": 0,
    "withheld_anecdote": 0,
    "quest": 1,
    "activity": 2,
}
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
    beta_provenance: dm.BetaProvenance | None = None,
    raw_textmap_chs: Mapping[str, str] | None = None,
    raw_textmap_en: Mapping[str, str] | None = None,
    manual_textmap_chs: Mapping[str, str] | None = None,
    manual_textmap_en: Mapping[str, str] | None = None,
    substitutions: SubstitutionTable | None = None,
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
    redacted_nodes_by_collection: dict[str, frozenset[int]] = {}
    metadata_speakers_by_collection: dict[str, frozenset[tuple[str, str]]] = {}
    if beta_provenance is not None:
        normalizer: spk.SpeakerNormalizer | None = None
        real_pairs_by_collection: dict[str, set[tuple[str, str]]] = {}
        all_real_pairs: set[tuple[str, str]] = set()
        if raw_textmap_chs is not None and raw_textmap_en is not None:
            normalizer = spk.SpeakerNormalizer(
                raw_textmap_chs=raw_textmap_chs,
                raw_textmap_en=raw_textmap_en,
                manual_textmap_chs=manual_textmap_chs,
                manual_textmap_en=manual_textmap_en,
                substitutions=substitutions,
            )
            real_pairs_by_collection, all_real_pairs = _collect_real_speaker_pairs(
                raw, all_convs, normalizer, is_valid
            )
        analysis = analyze_redacted_beta_dialogue(
            raw,
            is_valid=is_valid,
            beta_provenance=beta_provenance,
            valid_collections_with_lines=bounded,
            normalizer=normalizer,
        )
        redacted_nodes_by_collection = analysis.redacted_nodes_by_collection
        if analysis.metadata_speakers_by_collection:
            all_fallback_pairs = {
                pair
                for pairs in analysis.metadata_speakers_by_collection.values()
                for pair in pairs
                if pair[0] or pair[1]
            }
            real_canon, fb_canon = spk.canonicalize_speaker_pairs(
                all_real_pairs, all_fallback_pairs
            )
            for cid, pairs in analysis.metadata_speakers_by_collection.items():
                real_in_coll = {
                    real_canon[pair]
                    for pair in real_pairs_by_collection.get(cid, ())
                    if pair in real_canon
                }
                canonical_fb = frozenset(
                    canon_pair
                    for pair in pairs
                    if pair in fb_canon and (canon_pair := fb_canon[pair]) not in real_in_coll
                )
                if canonical_fb:
                    metadata_speakers_by_collection[cid] = canonical_fb
    return dm.DialogueBaselineSnapshot(
        version=raw.version,
        bounded_collection_ids=frozenset(bounded),
        line_keys=frozenset(line_keys),
        redacted_node_ids_by_collection=redacted_nodes_by_collection,
        metadata_speakers_by_collection=metadata_speakers_by_collection,
    )


def _merge_dict[K, V](rel_map: Mapping[K, V], beta_map: Mapping[K, V]) -> dict[K, V]:
    merged = dict(rel_map)
    for key, val in beta_map.items():
        if key not in merged:
            merged[key] = val
    return merged


def _merge_talks(
    rel_talks: Sequence[dm.RawTalk],
    beta_talks: Sequence[dm.RawTalk],
    beta_only_talk_ids: set[int],
    beta_only_node_ids: set[int],
) -> tuple[dm.RawTalk, ...]:
    merged: list[dm.RawTalk] = list(rel_talks)
    rel_talk_ids: set[int] = set()
    rel_by_id_path: dict[tuple[int, str], int] = {}
    for idx, talk in enumerate(merged):
        rel_talk_ids.add(talk.talk_id)
        rel_by_id_path.setdefault((talk.talk_id, talk.source_path), idx)

    for beta_talk in beta_talks:
        if beta_talk.talk_id not in rel_talk_ids:
            merged.append(beta_talk)
            beta_only_talk_ids.add(beta_talk.talk_id)
            beta_only_node_ids.update(node.id for node in beta_talk.dialog_list)
            continue
        if (idx := rel_by_id_path.get((beta_talk.talk_id, beta_talk.source_path))) is None:
            continue
        existing = merged[idx]
        existing_node_ids = {node.id for node in existing.dialog_list}
        appended: list[dm.RawDialogNode] = []
        for node in beta_talk.dialog_list:
            if node.id not in existing_node_ids:
                existing_node_ids.add(node.id)
                appended.append(node)
                beta_only_node_ids.add(node.id)
        if appended:
            merged[idx] = msgspec.structs.replace(
                existing, dialog_list=(*existing.dialog_list, *appended)
            )
    return tuple(merged)


def _merge_talk_links(
    rel_links: Sequence[dm.RawTalkLink], beta_links: Sequence[dm.RawTalkLink]
) -> tuple[dm.RawTalkLink, ...]:
    merged = list(rel_links)
    seen = {(link.talk_id, link.load_type, link.target_id) for link in rel_links}
    for link in beta_links:
        key = (link.talk_id, link.load_type, link.target_id)
        if key not in seen:
            seen.add(key)
            merged.append(link)
    return tuple(merged)


def merge_rel_and_beta_raw_dialogue(
    rel_raw: dm.RawDialogueSnapshot | None,
    beta_raw: dm.RawDialogueSnapshot,
) -> dm.MergedBetaRawDialogue:
    if rel_raw is None:
        all_talk_ids: set[int] = {
            *(talk.talk_id for talk in beta_raw.ordinary_talks),
            *(talk.talk_id for talk in beta_raw.coop_talks),
            *(link.talk_id for qbin in beta_raw.quest_binoutputs.values() for link in qbin.talks),
        }
        all_node_ids = frozenset(node.id for node in dm.iter_raw_dialog_nodes(beta_raw))
        return dm.MergedBetaRawDialogue(
            raw=beta_raw,
            provenance=dm.BetaProvenance(
                beta_only_quest_ids=frozenset(beta_raw.quests),
                beta_only_talk_ids=frozenset(all_talk_ids),
                beta_only_node_ids=all_node_ids,
                beta_only_anecdote_ids=frozenset(beta_raw.anecdotes),
            ),
        )

    rel_all_talk_ids: set[int] = {
        *(talk.talk_id for talk in rel_raw.ordinary_talks),
        *(talk.talk_id for talk in rel_raw.coop_talks),
        *(link.talk_id for qbin in rel_raw.quest_binoutputs.values() for link in qbin.talks),
    }
    beta_only_quest_ids = frozenset(
        quest_id for quest_id in beta_raw.quests if quest_id not in rel_raw.quests
    )
    beta_only_anecdote_ids = frozenset(
        anecdote_id for anecdote_id in beta_raw.anecdotes if anecdote_id not in rel_raw.anecdotes
    )
    beta_only_talk_ids: set[int] = set()
    beta_only_node_ids: set[int] = set()

    merged_ordinary = _merge_talks(
        rel_raw.ordinary_talks, beta_raw.ordinary_talks, beta_only_talk_ids, beta_only_node_ids
    )
    merged_coop = _merge_talks(
        rel_raw.coop_talks, beta_raw.coop_talks, beta_only_talk_ids, beta_only_node_ids
    )

    merged_quest_bins: dict[int, dm.RawQuestBinOutput] = dict(rel_raw.quest_binoutputs)
    for quest_id, beta_qbin in beta_raw.quest_binoutputs.items():
        if (rel_qbin := merged_quest_bins.get(quest_id)) is None:
            merged_quest_bins[quest_id] = beta_qbin
            for qtalk in beta_qbin.talks:
                if qtalk.talk_id not in rel_all_talk_ids:
                    beta_only_talk_ids.add(qtalk.talk_id)
            beta_only_node_ids.update(node.id for node in beta_qbin.dialog_list)
            continue
        rel_sub_ids = {sub.sub_id for sub in rel_qbin.subquests}
        new_subs = [sub for sub in beta_qbin.subquests if sub.sub_id not in rel_sub_ids]
        rel_qtalk_ids = {qtalk.talk_id for qtalk in rel_qbin.talks}
        new_qtalks: list[dm.RawQuestTalkLink] = []
        for qtalk in beta_qbin.talks:
            if qtalk.talk_id not in rel_qtalk_ids:
                rel_qtalk_ids.add(qtalk.talk_id)
                new_qtalks.append(qtalk)
                if qtalk.talk_id not in rel_all_talk_ids:
                    beta_only_talk_ids.add(qtalk.talk_id)
        rel_qnode_ids = {node.id for node in rel_qbin.dialog_list}
        new_qnodes: list[dm.RawDialogNode] = []
        for node in beta_qbin.dialog_list:
            if node.id not in rel_qnode_ids:
                rel_qnode_ids.add(node.id)
                new_qnodes.append(node)
                beta_only_node_ids.add(node.id)
        rel_fs_ids = set(rel_qbin.freestyle_npc_ids)
        new_fs_ids = [npc_id for npc_id in beta_qbin.freestyle_npc_ids if npc_id not in rel_fs_ids]
        if new_subs or new_qtalks or new_qnodes or new_fs_ids:
            merged_quest_bins[quest_id] = msgspec.structs.replace(
                rel_qbin,
                subquests=(*rel_qbin.subquests, *new_subs),
                talks=(*rel_qbin.talks, *new_qtalks),
                dialog_list=(*rel_qbin.dialog_list, *new_qnodes),
                freestyle_npc_ids=(*rel_qbin.freestyle_npc_ids, *new_fs_ids),
            )

    rel_gd_ids = {node.id for node in rel_raw.global_dialog_nodes}
    merged_gd = list(rel_raw.global_dialog_nodes)
    for node in beta_raw.global_dialog_nodes:
        if node.id not in rel_gd_ids:
            rel_gd_ids.add(node.id)
            merged_gd.append(node)
            beta_only_node_ids.add(node.id)

    rel_rem_ids = {rem.id for rem in rel_raw.reminders}
    merged_rems = list(rel_raw.reminders)
    for rem in beta_raw.reminders:
        if rem.id not in rel_rem_ids:
            rel_rem_ids.add(rem.id)
            merged_rems.append(rem)

    rel_aq_pairs = {
        (entry.activity_id, qid) for entry in rel_raw.activity_quests for qid in entry.quest_ids
    }
    merged_aq = list(rel_raw.activity_quests)
    for entry in beta_raw.activity_quests:
        extra_qids: list[int] = []
        for qid in entry.quest_ids:
            pair = (entry.activity_id, qid)
            if pair not in rel_aq_pairs:
                rel_aq_pairs.add(pair)
                extra_qids.append(qid)
        if extra_qids:
            merged_aq.append(
                dm.RawActivityQuest(activity_id=entry.activity_id, quest_ids=tuple(extra_qids))
            )

    rel_codex_qids = {entry.quest_id for entry in rel_raw.quest_codex}
    merged_quest_codex = list(rel_raw.quest_codex)
    for entry in beta_raw.quest_codex:
        if entry.quest_id not in rel_codex_qids:
            rel_codex_qids.add(entry.quest_id)
            merged_quest_codex.append(entry)

    merged_raw = dm.RawDialogueSnapshot(
        version=beta_raw.version,
        npcs=_merge_dict(rel_raw.npcs, beta_raw.npcs),
        gadgets=_merge_dict(rel_raw.gadgets, beta_raw.gadgets),
        quests=_merge_dict(rel_raw.quests, beta_raw.quests),
        chapters=_merge_dict(rel_raw.chapters, beta_raw.chapters),
        activities=_merge_dict(rel_raw.activities, beta_raw.activities),
        activity_quests=tuple(merged_aq),
        anecdotes=_merge_dict(rel_raw.anecdotes, beta_raw.anecdotes),
        reminders=tuple(merged_rems),
        quest_codex=tuple(merged_quest_codex),
        ordinary_talks=merged_ordinary,
        coop_talks=merged_coop,
        quest_binoutputs=merged_quest_bins,
        codex_quests=_merge_dict(rel_raw.codex_quests, beta_raw.codex_quests),
        cutscene_subtitles=_merge_dict(rel_raw.cutscene_subtitles, beta_raw.cutscene_subtitles),
        global_dialog_nodes=tuple(merged_gd),
        activity_group_links=_merge_talk_links(
            rel_raw.activity_group_links, beta_raw.activity_group_links
        ),
        gadget_group_links=_merge_talk_links(
            rel_raw.gadget_group_links, beta_raw.gadget_group_links
        ),
        storyboard_group_links=_merge_talk_links(
            rel_raw.storyboard_group_links, beta_raw.storyboard_group_links
        ),
        talk_excel_links=_merge_talk_links(rel_raw.talk_excel_links, beta_raw.talk_excel_links),
    )
    return dm.MergedBetaRawDialogue(
        raw=merged_raw,
        provenance=dm.BetaProvenance(
            beta_only_quest_ids=beta_only_quest_ids,
            beta_only_talk_ids=frozenset(beta_only_talk_ids),
            beta_only_node_ids=frozenset(beta_only_node_ids),
            beta_only_anecdote_ids=beta_only_anecdote_ids,
        ),
    )


class RedactedBetaAnalysis(msgspec.Struct, kw_only=True, frozen=True):
    redacted_nodes_by_collection: dict[str, frozenset[int]]
    metadata_speakers_by_collection: dict[str, frozenset[tuple[str, str]]]
    withheld_anecdote_ids: frozenset[int]
    redacted_anecdote_ids: frozenset[int]
    redacted_activity_ids: frozenset[int]
    redacted_talk_type_collections: frozenset[str]
    has_redacted_global_dialog: bool


@dataclass(slots=True)
class _RedactedLinkRef:
    priority: int
    target_kind: _RedactedTargetKind
    target_id: int


@dataclass(slots=True)
class _RedactedTalk:
    talk_id: int
    talk_type: str | None
    source_paths: list[str]
    all_missing_ids: frozenset[int]
    beta_missing_ids: frozenset[int]
    has_valid: bool
    links: list[_RedactedLinkRef] = field(default_factory=list)


def _resolve_redacted_talk_candidate(
    talks_by_id: Mapping[int, list[_RedactedTalk]],
    talk_id: int,
    context: str,
) -> _RedactedTalk | None:
    candidates = talks_by_id.get(talk_id)
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]
    if context == "quest":
        preferred = [
            talk
            for talk in candidates
            if any(path.startswith("BinOutput/Talk/Quest/") for path in talk.source_paths)
        ] or [talk for talk in candidates if talk.talk_type is None]
    elif (rule := _CONTEXT_PREFS.get(context)) is not None:
        prefix, expected_type = rule
        preferred = [
            talk
            for talk in candidates
            if any(path.startswith(prefix) for path in talk.source_paths)
            or talk.talk_type == expected_type
        ]
    else:
        preferred = candidates
    chosen = preferred or candidates
    return chosen[0] if len(chosen) == 1 else None


def _collect_real_speaker_pairs(
    raw: dm.RawDialogueSnapshot,
    all_convs: Sequence[CanonicalConversation],
    normalizer: spk.SpeakerNormalizer,
    is_valid: Callable[[int | None], bool],
) -> tuple[dict[str, set[tuple[str, str]]], set[tuple[str, str]]]:
    pairs_by_collection: dict[str, set[tuple[str, str]]] = defaultdict(set)
    all_real_pairs: set[tuple[str, str]] = set()

    def _record_node(
        node: dm.RawDialogNode,
        target_pairs: set[tuple[str, str]] | None = None,
    ) -> None:
        sig = spk.resolve_line_signals(
            normalizer=normalizer,
            npcs=raw.npcs,
            gadgets=raw.gadgets,
            talk_role_type=node.talk_role_type,
            talk_role_id=node.talk_role_id,
            role_name_hash=node.role_name_hash,
            title_hash=node.title_hash,
        )
        for pair in (sig.primary, sig.override, sig.title):
            if pair is not None:
                all_real_pairs.add(pair)
        if target_pairs is not None and sig.primary is not None:
            target_pairs.add(sig.primary)

    def _record_reminder(
        rem: dm.RawReminder,
        target_pairs: set[tuple[str, str]] | None = None,
    ) -> None:
        sig = spk.resolve_line_signals(
            normalizer=normalizer,
            npcs=raw.npcs,
            gadgets=raw.gadgets,
            talk_role_type=spk.TALK_ROLE_REMINDER,
            talk_role_id=None,
            reminder_speaker_hash=rem.speaker_hash,
        )
        for pair in (sig.primary, sig.override, sig.title):
            if pair is not None:
                all_real_pairs.add(pair)
        if target_pairs is not None and sig.primary is not None:
            target_pairs.add(sig.primary)

    for conv in all_convs:
        target_cids: list[str] = []
        quest_target_ids: list[int] = []
        for ref in conv.links:
            if ref.target_kind == "quest":
                target_cids.append(f"quest:{ref.target_id}")
                quest_target_ids.append(ref.target_id)
            elif ref.target_kind == "anecdote":
                target_cids.append(f"anecdote:{ref.target_id}")
            elif ref.target_kind == "activity":
                target_cids.append(f"activity_talk:{ref.target_id}")
        conv_pairs: set[tuple[str, str]] = set()
        if conv.source_kind == "reminder":
            for rem in conv.reminders:
                _record_reminder(rem, conv_pairs if target_cids else None)
        elif conv.source_kind == "quest_dialog" and not conv.nodes:
            for quest_id in quest_target_ids:
                if (qbin := raw.quest_binoutputs.get(quest_id)) is None:
                    continue
                for node in qbin.dialog_list:
                    if node.id in conv.nonempty_node_ids:
                        _record_node(node, conv_pairs if target_cids else None)
        else:
            for node in conv.nodes:
                if node.id in conv.nonempty_node_ids:
                    _record_node(node, conv_pairs if target_cids else None)
        if conv_pairs:
            for cid in target_cids:
                pairs_by_collection[cid].update(conv_pairs)
    for node in raw.global_dialog_nodes:
        if is_valid(node.content_hash):
            _record_node(node)
    for rem in raw.reminders:
        if is_valid(rem.content_hash):
            _record_reminder(rem)
    return pairs_by_collection, all_real_pairs


def _resolve_npc_pairs(
    npc_ids: Iterable[int],
    npcs: Mapping[int, dm.RawNpc],
    normalizer: spk.SpeakerNormalizer,
) -> set[tuple[str, str]]:
    pairs: set[tuple[str, str]] = set()
    for npc_id in npc_ids:
        if (npc := npcs.get(npc_id)) is not None and npc.name_hash:
            pair = normalizer.resolve_hash(npc.name_hash)
            if pair[0] or pair[1]:
                pairs.add(pair)
    return pairs


def analyze_redacted_beta_dialogue(
    raw: dm.RawDialogueSnapshot,
    *,
    is_valid: Callable[[int | None], bool],
    beta_provenance: dm.BetaProvenance,
    valid_collections_with_lines: AbstractSet[str],
    normalizer: spk.SpeakerNormalizer | None = None,
    real_speaker_pairs_by_collection: Mapping[str, AbstractSet[tuple[str, str]]] | None = None,
) -> RedactedBetaAnalysis:
    beta_node_ids = beta_provenance.beta_only_node_ids
    beta_quest_ids = beta_provenance.beta_only_quest_ids
    full_beta_quest_ids = frozenset(
        qid for qid in beta_quest_ids if f"quest:{qid}" not in valid_collections_with_lines
    )
    has_beta_quests = bool(full_beta_quest_ids)

    ordinary_by_sig: dict[tuple[int, frozenset[int]], _RedactedTalk] = {}
    talks_by_id: dict[int, list[_RedactedTalk]] = defaultdict(list)
    quest_node_sets: set[frozenset[int]] = set()
    logical_talks: list[_RedactedTalk] = []

    for talk in sorted(raw.ordinary_talks, key=operator.attrgetter("talk_id", "source_path")):
        if not talk.dialog_list:
            continue
        raw_node_ids = frozenset(node.id for node in talk.dialog_list)
        if talk.source_path.startswith("BinOutput/Talk/Quest/"):
            quest_node_sets.add(raw_node_ids)
        all_missing = frozenset(
            node.id
            for node in talk.dialog_list
            if node.content_hash is not None and not is_valid(node.content_hash)
        )
        if not all_missing:
            continue
        beta_missing = frozenset(nid for nid in all_missing if nid in beta_node_ids)
        if not beta_missing and not has_beta_quests:
            continue
        signature = (talk.talk_id, raw_node_ids)
        if (existing := ordinary_by_sig.get(signature)) is not None:
            existing.source_paths.append(talk.source_path)
            if existing.talk_type is None and talk.talk_type is not None:
                existing.talk_type = talk.talk_type
            continue
        has_valid = any(is_valid(node.content_hash) for node in talk.dialog_list)
        entry = _RedactedTalk(
            talk_id=talk.talk_id,
            talk_type=talk.talk_type,
            source_paths=[talk.source_path],
            all_missing_ids=all_missing,
            beta_missing_ids=beta_missing,
            has_valid=has_valid,
        )
        ordinary_by_sig[signature] = entry
        talks_by_id[talk.talk_id].append(entry)
        logical_talks.append(entry)

    anecdotes_by_storyboard: dict[int, list[int]] = defaultdict(list)
    for anecdote_id in sorted(raw.anecdotes):
        for storyboard_id in raw.anecdotes[anecdote_id].storyboard_ids:
            anecdotes_by_storyboard[storyboard_id].append(anecdote_id)

    for quest_id in sorted(raw.quest_binoutputs):
        if quest_id not in raw.quests:
            continue
        qbin = raw.quest_binoutputs[quest_id]
        for qtalk in qbin.talks:
            if cand := _resolve_redacted_talk_candidate(talks_by_id, qtalk.talk_id, "quest"):
                cand.links.append(_RedactedLinkRef(_PRIO_QUEST_TALK, "quest", quest_id))
        for subquest in qbin.subquests:
            for finish_cond in subquest.finish_conds:
                if finish_cond.type != QUEST_CONTENT_COMPLETE_TALK or not finish_cond.param:
                    continue
                if cand := _resolve_redacted_talk_candidate(
                    talks_by_id, finish_cond.param[0], "quest"
                ):
                    cand.links.append(_RedactedLinkRef(_PRIO_FINISH_COND, "quest", quest_id))

    for talk_link in raw.storyboard_group_links:
        if (
            talk_link.target_id is not None
            and (anecdote_ids := anecdotes_by_storyboard.get(talk_link.target_id))
            and (
                cand := _resolve_redacted_talk_candidate(talks_by_id, talk_link.talk_id, "anecdote")
            )
        ):
            cand.links.extend(
                _RedactedLinkRef(_PRIO_GROUP, "anecdote", aid) for aid in anecdote_ids
            )
    for talk_link in raw.activity_group_links:
        if (
            talk_link.target_id is not None
            and talk_link.target_id in raw.activities
            and (
                cand := _resolve_redacted_talk_candidate(talks_by_id, talk_link.talk_id, "activity")
            )
        ):
            cand.links.append(_RedactedLinkRef(_PRIO_GROUP, "activity", talk_link.target_id))
    for talk_link in raw.gadget_group_links:
        if (
            talk_link.target_id is not None
            and talk_link.target_id in raw.quests
            and (cand := _resolve_redacted_talk_candidate(talks_by_id, talk_link.talk_id, "gadget"))
        ):
            cand.links.append(_RedactedLinkRef(_PRIO_GROUP, "quest", talk_link.target_id))

    withheld_anec_npcs: dict[int, list[int]] = defaultdict(list)
    talk_excel_npcs_by_talk: dict[int, list[int]] = defaultdict(list)
    talk_excel_npcs_by_quest: dict[int, list[int]] = defaultdict(list)
    for talk_link in raw.talk_excel_links:
        if talk_link.npc_ids:
            talk_excel_npcs_by_talk[talk_link.talk_id].extend(talk_link.npc_ids)
            if (
                talk_link.target_id is not None
                and talk_link.load_type not in ("TALK_ACTIVITY", "TALK_STORYBOARD")
                and talk_link.target_id in raw.quests
            ):
                talk_excel_npcs_by_quest[talk_link.target_id].extend(talk_link.npc_ids)
        if talk_link.load_type == "TALK_ACTIVITY":
            if (
                talk_link.target_id is not None
                and talk_link.target_id in raw.activities
                and (
                    cand := _resolve_redacted_talk_candidate(
                        talks_by_id, talk_link.talk_id, "activity"
                    )
                )
            ):
                cand.links.append(
                    _RedactedLinkRef(_PRIO_TALK_EXCEL, "activity", talk_link.target_id)
                )
        elif talk_link.load_type == "TALK_STORYBOARD" and talk_link.anecdote_cond_ids:
            if cand := _resolve_redacted_talk_candidate(talks_by_id, talk_link.talk_id, "anecdote"):
                for anecdote_id in talk_link.anecdote_cond_ids:
                    if anecdote_id in raw.anecdotes:
                        cand.links.append(
                            _RedactedLinkRef(_PRIO_TALK_EXCEL, "anecdote", anecdote_id)
                        )
                    elif not cand.has_valid and cand.beta_missing_ids:
                        cand.links.append(
                            _RedactedLinkRef(_PRIO_TALK_EXCEL, "withheld_anecdote", anecdote_id)
                        )
                        if talk_link.npc_ids:
                            withheld_anec_npcs[anecdote_id].extend(talk_link.npc_ids)
        elif (
            talk_link.target_id is not None
            and talk_link.target_id in raw.quests
            and (cand := _resolve_redacted_talk_candidate(talks_by_id, talk_link.talk_id, "quest"))
        ):
            cand.links.append(_RedactedLinkRef(_PRIO_TALK_EXCEL, "quest", talk_link.target_id))

    redacted_gd_nodes: dict[int, dm.RawDialogNode] = {
        node.id: node
        for node in raw.global_dialog_nodes
        if node.content_hash is not None
        and not is_valid(node.content_hash)
        and (node.id in beta_node_ids or has_beta_quests)
    }
    claimed_redacted_gd: set[int] = set()
    redacted_nodes: dict[str, set[int]] = defaultdict(set)

    if raw.codex_quests:
        talks_by_missing_node: dict[int, list[_RedactedTalk]] = defaultdict(list)
        for entry in logical_talks:
            for nid in entry.all_missing_ids:
                talks_by_missing_node[nid].append(entry)
        for quest_id in sorted(raw.codex_quests):
            if quest_id not in raw.quests:
                continue
            is_full_beta_quest = quest_id in full_beta_quest_ids
            for codex_sub in raw.codex_quests[quest_id].subquests:
                for item in codex_sub.items:
                    for dlg in item.dialogs:
                        if dlg.is_reminder:
                            continue
                        if matched := talks_by_missing_node.get(dlg.sound_id):
                            already_in_quest = [
                                entry
                                for entry in matched
                                if any(
                                    ref.target_kind == "quest" and ref.target_id == quest_id
                                    for ref in entry.links
                                )
                            ]
                            if not already_in_quest and (
                                unlinked := [entry for entry in matched if not entry.links]
                            ):
                                chosen = min(
                                    unlinked,
                                    key=lambda item_t: (
                                        -len(item_t.all_missing_ids),
                                        item_t.talk_id,
                                        item_t.source_paths[0],
                                    ),
                                )
                                chosen.links.append(
                                    _RedactedLinkRef(_PRIO_CODEX_QUEST, "quest", quest_id)
                                )
                        elif (
                            dlg.sound_id in redacted_gd_nodes
                            and dlg.sound_id not in claimed_redacted_gd
                            and (dlg.sound_id in beta_node_ids or is_full_beta_quest)
                        ):
                            claimed_redacted_gd.add(dlg.sound_id)
                            redacted_nodes[f"quest:{quest_id}"].add(dlg.sound_id)

    quest_linked_talk_ids: dict[int, set[int]] = defaultdict(set)
    quest_dropped_beta_talk_ids: dict[int, set[int]] = defaultdict(set)
    anecdote_dropped_beta_talk_ids: dict[int, set[int]] = defaultdict(set)
    withheld_anecdote_ids: set[int] = set()
    redacted_anecdote_ids: set[int] = set()
    redacted_activity_ids: set[int] = set()
    redacted_talk_type_collections: set[str] = set()

    for entry in logical_talks:
        if not entry.links:
            if entry.beta_missing_ids:
                talk_type = entry.talk_type
                bucket = (
                    talk_type
                    if (talk_type and talk_type in dm.TALK_TYPE_SORT_ORDER and talk_type != "OTHER")
                    else "OTHER"
                )
                cid = f"talk_type:{bucket}"
                redacted_nodes[cid].update(entry.beta_missing_ids)
                redacted_talk_type_collections.add(cid)
            continue
        active = (
            [ref for ref in entry.links if ref.priority <= _PRIO_GROUP]
            or [ref for ref in entry.links if ref.priority == _PRIO_FINISH_COND]
            or [ref for ref in entry.links if ref.priority == _PRIO_TALK_EXCEL]
            or entry.links
        )
        unique_targets = sorted(
            {(ref.target_kind, ref.target_id) for ref in active},
            key=lambda item: (_REDACTED_TARGET_RANK[item[0]], item[1]),
        )
        for target_kind, target_id in unique_targets:
            if target_kind == "quest":
                effective = (
                    entry.all_missing_ids
                    if target_id in full_beta_quest_ids
                    else entry.beta_missing_ids
                )
                if not effective:
                    continue
                redacted_nodes[f"quest:{target_id}"].update(effective)
                quest_linked_talk_ids[target_id].add(entry.talk_id)
                if not entry.has_valid:
                    quest_dropped_beta_talk_ids[target_id].add(entry.talk_id)
            elif target_kind == "anecdote":
                if not entry.beta_missing_ids:
                    continue
                redacted_nodes[f"anecdote:{target_id}"].update(entry.beta_missing_ids)
                redacted_anecdote_ids.add(target_id)
                if not entry.has_valid:
                    anecdote_dropped_beta_talk_ids[target_id].add(entry.talk_id)
            elif target_kind == "withheld_anecdote":
                if not entry.beta_missing_ids or entry.has_valid:
                    continue
                redacted_nodes[f"anecdote:{target_id}"].update(entry.beta_missing_ids)
                withheld_anecdote_ids.add(target_id)
            elif target_kind == "activity":
                if not entry.beta_missing_ids:
                    continue
                redacted_nodes[f"activity_talk:{target_id}"].update(entry.beta_missing_ids)
                redacted_activity_ids.add(target_id)

    seen_coop: set[tuple[int, frozenset[int]]] = set()
    for talk in sorted(
        raw.coop_talks, key=lambda item: (item.coop_sub_id or 0, item.talk_id, item.source_path)
    ):
        if not talk.dialog_list or talk.coop_sub_id is None:
            continue
        raw_node_ids = frozenset(node.id for node in talk.dialog_list)
        coop_sig = (talk.coop_sub_id, raw_node_ids)
        if raw_node_ids in quest_node_sets or coop_sig in seen_coop:
            continue
        seen_coop.add(coop_sig)
        all_missing = frozenset(
            node.id
            for node in talk.dialog_list
            if node.content_hash is not None and not is_valid(node.content_hash)
        )
        if not all_missing:
            continue
        beta_missing = frozenset(nid for nid in all_missing if nid in beta_node_ids)
        quest_id = talk.coop_sub_id // 100
        if quest_id in raw.quests:
            effective = all_missing if quest_id in full_beta_quest_ids else beta_missing
            if effective:
                redacted_nodes[f"quest:{quest_id}"].update(effective)
                quest_linked_talk_ids[quest_id].add(talk.talk_id)
                if not any(is_valid(node.content_hash) for node in talk.dialog_list):
                    quest_dropped_beta_talk_ids[quest_id].add(talk.talk_id)
        elif beta_missing:
            cid = "talk_type:COOP"
            redacted_nodes[cid].update(beta_missing)
            redacted_talk_type_collections.add(cid)

    for quest_id in sorted(raw.quest_binoutputs):
        if quest_id not in raw.quests:
            continue
        qbin = raw.quest_binoutputs[quest_id]
        is_full_beta_quest = quest_id in full_beta_quest_ids
        for node in qbin.dialog_list:
            if (
                node.content_hash is not None
                and not is_valid(node.content_hash)
                and (node.id in beta_node_ids or is_full_beta_quest)
            ):
                redacted_nodes[f"quest:{quest_id}"].add(node.id)

    has_redacted_global_dialog = False
    for node_id in redacted_gd_nodes:
        if node_id not in claimed_redacted_gd and node_id in beta_node_ids:
            redacted_nodes["global_dialog"].add(node_id)
            has_redacted_global_dialog = True

    metadata_speakers: dict[str, frozenset[tuple[str, str]]] = {}
    if normalizer is not None:
        for cid, node_ids in redacted_nodes.items():
            if not node_ids:
                continue
            prefix, _, rest = cid.partition(":")
            if prefix == "quest":
                quest_id = int(rest)
                qbin = raw.quest_binoutputs.get(quest_id)
                is_mixed = cid in valid_collections_with_lines
                pairs: set[tuple[str, str]] = set()
                if not is_mixed:
                    npc_ids: list[int] = []
                    all_quest_talk_ids: set[int] = set(quest_linked_talk_ids.get(quest_id, ()))
                    if qbin is not None:
                        for qtalk in qbin.talks:
                            all_quest_talk_ids.add(qtalk.talk_id)
                            npc_ids.extend(qtalk.npc_ids)
                        npc_ids.extend(qbin.freestyle_npc_ids)
                        for sub in qbin.subquests:
                            npc_ids.extend(sub.exclusive_npc_ids)
                    for tid in all_quest_talk_ids:
                        npc_ids.extend(talk_excel_npcs_by_talk.get(tid, ()))
                    npc_ids.extend(talk_excel_npcs_by_quest.get(quest_id, ()))
                    pairs.update(_resolve_npc_pairs(npc_ids, raw.npcs, normalizer))
                    if (codex := raw.codex_quests.get(quest_id)) is not None:
                        if codex.has_player and (
                            normalizer.player_pair[0] or normalizer.player_pair[1]
                        ):
                            pairs.add(normalizer.player_pair)
                        if codex.has_mate and (normalizer.mate_pair[0] or normalizer.mate_pair[1]):
                            pairs.add(normalizer.mate_pair)
                else:
                    dropped_tids = quest_dropped_beta_talk_ids.get(quest_id, set())
                    if dropped_tids:
                        npc_ids = []
                        if qbin is not None:
                            for qtalk in qbin.talks:
                                if qtalk.talk_id in dropped_tids:
                                    npc_ids.extend(qtalk.npc_ids)
                        for tid in dropped_tids:
                            npc_ids.extend(talk_excel_npcs_by_talk.get(tid, ()))
                        pairs.update(_resolve_npc_pairs(npc_ids, raw.npcs, normalizer))
                    if real_speaker_pairs_by_collection is not None:
                        pairs.difference_update(real_speaker_pairs_by_collection.get(cid, ()))
                if pairs:
                    metadata_speakers[cid] = frozenset(pairs)
            elif prefix == "anecdote":
                anecdote_id = int(rest)
                npc_ids = list(withheld_anec_npcs.get(anecdote_id, ()))
                for tid in anecdote_dropped_beta_talk_ids.get(anecdote_id, ()):
                    npc_ids.extend(talk_excel_npcs_by_talk.get(tid, ()))
                pairs = _resolve_npc_pairs(npc_ids, raw.npcs, normalizer)
                if cid in valid_collections_with_lines and real_speaker_pairs_by_collection:
                    pairs.difference_update(real_speaker_pairs_by_collection.get(cid, ()))
                if pairs:
                    metadata_speakers[cid] = frozenset(pairs)

    return RedactedBetaAnalysis(
        redacted_nodes_by_collection={
            cid: frozenset(nids) for cid, nids in redacted_nodes.items() if nids
        },
        metadata_speakers_by_collection=metadata_speakers,
        withheld_anecdote_ids=frozenset(withheld_anecdote_ids),
        redacted_anecdote_ids=frozenset(redacted_anecdote_ids),
        redacted_activity_ids=frozenset(redacted_activity_ids),
        redacted_talk_type_collections=frozenset(redacted_talk_type_collections),
        has_redacted_global_dialog=has_redacted_global_dialog,
    )
