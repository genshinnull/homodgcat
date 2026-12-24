from __future__ import annotations

import heapq
import itertools
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet

import msgspec

from homodgcat.core.types import TALK_ROLE_PLAYER, ConversationOriginKind
from homodgcat.dialogue import models as dm

QUEST_COND_STATE_EQUAL = "QUEST_COND_STATE_EQUAL"
QUEST_CONTENT_COMPLETE_TALK = "QUEST_CONTENT_COMPLETE_TALK"
QUEST_SHOW_HIDDEN = "QUEST_HIDDEN"
TALK_SHOW_FORCE_SELECT = "TALK_SHOW_FORCE_SELECT"
QUEST_STATE_UNFINISHED = "2"
QUEST_STATE_FINISHED = "3"

_EMPTY_INT_SET: frozenset[int] = frozenset()
_MISSING_SORT_ID = 1 << 62
_ORIGIN_SORT_PRIORITY: dict[ConversationOriginKind | None, int] = {
    None: 0,
    "narrator": 0,
    "quest_optional": 0,
    "quest_followup": 0,
    "gift_set": 1,
    "blossom": 2,
    "npc_other": 3,
}


def encode_dialog_id_list(ids: Sequence[int]) -> str:
    return f"[{','.join(map(str, ids))}]" if ids else ""


class OrderedDialogLine(msgspec.Struct, kw_only=True, frozen=True, gc=False):
    node: dm.RawDialogNode
    seq_idx: int
    next_dialog_ids: tuple[int, ...] = ()
    is_choice: bool = False


class OrderedReminderLine(msgspec.Struct, kw_only=True, frozen=True, gc=False):
    reminder: dm.RawReminder
    seq_idx: int
    next_reminder_ids: tuple[int, ...] = ()


class QuestConversationInput(msgspec.Struct, kw_only=True, frozen=True, gc=False):
    conv_key: str
    talk_id: int | None = None
    alias_talk_ids: tuple[int, ...] = ()
    init_dialog_id: int | None = None
    coop_sub_id: int | None = None
    explicit_sub_id: int | None = None
    is_post_subquest_hint: bool = False
    quest_links: tuple[dm.RawQuestTalkLink, ...] = ()
    codex_sub_id: int | None = None
    codex_order: tuple[int, int] | None = None
    next_talk_ids: tuple[int, ...] = ()


class GroupConversationInput(msgspec.Struct, kw_only=True, frozen=True, gc=False):
    conv_key: str
    talk_id: int | None = None
    alias_talk_ids: tuple[int, ...] = ()
    origin_kind: ConversationOriginKind | None = None
    init_dialog_id: int | None = None
    next_talk_ids: tuple[int, ...] = ()


class AttributedQuestConversation(msgspec.Struct, kw_only=True, frozen=True, gc=False):
    conv_key: str
    subquest_id: int | None
    is_post_subquest: bool


def _is_explicit_choice(node: dm.RawDialogNode) -> bool:
    return node.talk_show_type == TALK_SHOW_FORCE_SELECT or bool(
        node.option_icon and node.option_icon.strip()
    )


def _index_first[T](items: Sequence[T], get_id: Callable[[T], int]) -> dict[int, T]:
    indexed: dict[int, T] = {}
    for item in items:
        indexed.setdefault(get_id(item), item)
    return indexed


def _bridge_empty_graph(
    node_map: Mapping[int, dm.RawDialogNode],
    nonempty_ids: AbstractSet[int],
) -> tuple[
    dict[int, tuple[int, ...]],
    dict[int, tuple[int, ...]],
    dict[int, frozenset[int]],
    set[int],
]:
    empty_cache: dict[int, tuple[tuple[int, ...], frozenset[int]]] = {}

    def resolve_empty(start_id: int) -> tuple[tuple[int, ...], frozenset[int]]:
        if (cached := empty_cache.get(start_id)) is not None:
            return cached
        targets: list[int] = []
        seen_targets: set[int] = set()
        choice_targets: set[int] = set()
        stack: list[tuple[int, bool]] = [(start_id, False)]
        visited: set[int] = set()
        while stack:
            current_id, inherited_choice = stack.pop()
            if current_id in nonempty_ids:
                if current_id not in seen_targets:
                    seen_targets.add(current_id)
                    targets.append(current_id)
                if inherited_choice:
                    choice_targets.add(current_id)
                continue
            if current_id in visited or (node := node_map.get(current_id)) is None:
                continue
            visited.add(current_id)
            has_choice = inherited_choice or _is_explicit_choice(node)
            stack.extend(
                (next_id, has_choice)
                for next_id in reversed(node.next_dialogs)
                if next_id in node_map
            )
        result = (tuple(targets), frozenset(choice_targets))
        empty_cache[start_id] = result
        return result

    empty_targets: dict[int, tuple[int, ...]] = {}
    empty_choice_targets: dict[int, frozenset[int]] = {}
    bridged_choices: set[int] = set()
    has_empty = len(nonempty_ids) < len(node_map)

    if has_empty:
        has_incoming = {
            next_id
            for node_id, node in node_map.items()
            for next_id in node.next_dialogs
            if next_id in node_map and next_id != node_id
        }
        for node_id in node_map:
            if node_id not in nonempty_ids:
                resolved_targets, choice_ids = resolve_empty(node_id)
                if resolved_targets:
                    empty_targets[node_id] = resolved_targets
                if choice_ids:
                    empty_choice_targets[node_id] = choice_ids
                    if node_id not in has_incoming:
                        bridged_choices.update(choice_ids)

    adjacency: dict[int, tuple[int, ...]] = {}
    for node_id, node in node_map.items():
        if has_empty and node_id not in nonempty_ids:
            continue
        outgoing: dict[int, None] = {}
        for next_id in node.next_dialogs:
            if next_id not in node_map or next_id == node_id:
                continue
            if not has_empty or next_id in nonempty_ids:
                outgoing[next_id] = None
            else:
                target_ids, choice_ids = resolve_empty(next_id)
                bridged_choices.update(
                    choice_id for choice_id in choice_ids if choice_id != node_id
                )
                for target_id in target_ids:
                    if target_id != node_id:
                        outgoing[target_id] = None
        adjacency[node_id] = tuple(outgoing)
    return adjacency, empty_targets, empty_choice_targets, bridged_choices


def _dedup_roots(preferred: Iterable[int], fallback: Iterable[int]) -> list[int]:
    return list(dict.fromkeys((*preferred, *fallback)))


def _merge_deferred_dfs_order(
    node_ids: AbstractSet[int],
    adjacency: Mapping[int, tuple[int, ...]],
    preferred_roots: Sequence[int] = (),
) -> list[int]:
    node_count = len(node_ids)
    if node_count <= 1:
        return list(node_ids)

    in_degree: dict[int, int] = dict.fromkeys(node_ids, 0)
    internal_adj: dict[int, list[int]] = {}
    is_strict_dag = True
    for src_id in node_ids:
        children = [dst_id for dst_id in adjacency.get(src_id, ()) if dst_id in node_ids]
        internal_adj[src_id] = children
        for dst_id in children:
            in_degree[dst_id] += 1
            if dst_id <= src_id:
                is_strict_dag = False

    sorted_ids = sorted(node_ids)
    dag_adj, remaining_in_degree = internal_adj, in_degree
    if not is_strict_dag:
        color: dict[int, int] = dict.fromkeys(node_ids, 0)
        back_edges: set[tuple[int, int]] = set()
        dfs_starts = _dedup_roots(
            (
                *(root for root in preferred_roots if root in node_ids and in_degree[root] == 0),
                *(node_id for node_id in sorted_ids if in_degree[node_id] == 0),
                *(root for root in preferred_roots if root in node_ids),
            ),
            sorted_ids,
        )
        for start_id in dfs_starts:
            if color[start_id] != 0:
                continue
            color[start_id] = 1
            stack: list[tuple[int, int]] = [(start_id, 0)]
            while stack:
                node_id, idx = stack[-1]
                children = internal_adj[node_id]
                if idx < len(children):
                    stack[-1] = (node_id, idx + 1)
                    child_id = children[idx]
                    child_color = color[child_id]
                    if child_color == 1:
                        back_edges.add((node_id, child_id))
                    elif child_color == 0:
                        color[child_id] = 1
                        stack.append((child_id, 0))
                else:
                    color[node_id] = 2
                    stack.pop()

        if back_edges:
            dag_adj = {}
            remaining_in_degree = dict.fromkeys(node_ids, 0)
            for src_id, children in internal_adj.items():
                non_back = [dst_id for dst_id in children if (src_id, dst_id) not in back_edges]
                dag_adj[src_id] = non_back
                for dst_id in non_back:
                    remaining_in_degree[dst_id] += 1

    emitted: set[int] = set()
    order: list[int] = []
    ready_roots = _dedup_roots(
        (root for root in preferred_roots if root in node_ids and remaining_in_degree[root] == 0),
        (node_id for node_id in sorted_ids if remaining_in_degree[node_id] == 0),
    )
    for root in ready_roots:
        if root in emitted:
            continue
        dfs_stack = [root]
        while dfs_stack:
            current_id = dfs_stack.pop()
            if current_id in emitted:
                continue
            emitted.add(current_id)
            order.append(current_id)
            ready: list[int] = []
            for child_id in dag_adj[current_id]:
                if child_id not in emitted:
                    remaining_in_degree[child_id] -= 1
                    if remaining_in_degree[child_id] <= 0:
                        ready.append(child_id)
            dfs_stack.extend(reversed(ready))

    assert len(emitted) == node_count
    return order


def _materialize_lines(
    ordered_ids: Sequence[int],
    node_map: Mapping[int, dm.RawDialogNode],
    adjacency: Mapping[int, tuple[int, ...]],
    bridged_choices: AbstractSet[int],
    multi_targets: AbstractSet[int],
) -> list[OrderedDialogLine]:
    return [
        OrderedDialogLine(
            node=(node := node_map[node_id]),
            seq_idx=seq_idx,
            next_dialog_ids=adjacency.get(node_id, ()),
            is_choice=(
                _is_explicit_choice(node)
                or node_id in bridged_choices
                or (node.talk_role_type == TALK_ROLE_PLAYER and node_id in multi_targets)
            ),
        )
        for seq_idx, node_id in enumerate(ordered_ids)
    ]


def _component_preferred_roots(
    comp: Sequence[int],
    comp_set: AbstractSet[int],
    init_preferred: Sequence[int],
    ia_rank: Mapping[int, int],
    input_rank: Mapping[int, int],
) -> list[int]:
    init_in_comp = [nid for nid in init_preferred if nid in comp_set]
    rest = sorted(comp, key=lambda nid: (input_rank[nid], nid))
    if ia_rank and any(nid in ia_rank for nid in comp):
        ia_ordered = sorted(
            (nid for nid in comp if nid in ia_rank),
            key=lambda nid: (ia_rank[nid], input_rank[nid], nid),
        )
        return _dedup_roots((*ia_ordered, *init_in_comp), rest)
    return _dedup_roots(init_in_comp, rest)


def order_dialog_nodes(
    nodes: Sequence[dm.RawDialogNode],
    nonempty_node_ids: AbstractSet[int],
    *,
    init_dialog_id: int | None = None,
    preferred_order: Sequence[int] = (),
) -> list[OrderedDialogLine]:
    if not nodes:
        return []
    node_map = _index_first(nodes, lambda node: node.id)
    present = {node_id for node_id in node_map if node_id in nonempty_node_ids}
    if not present:
        return []

    adjacency, empty_targets, empty_choices, bridged_choices = _bridge_empty_graph(
        node_map, present
    )
    preferred: list[int] = []
    if init_dialog_id is not None:
        if init_dialog_id in present:
            preferred.append(init_dialog_id)
        elif init_dialog_id in empty_targets:
            preferred.extend(empty_targets[init_dialog_id])
        if init_dialog_id in empty_choices:
            bridged_choices.update(empty_choices[init_dialog_id])

    input_rank: dict[int, int] = {}
    for idx, node in enumerate(nodes):
        input_rank.setdefault(node.id, idx)

    ia_rank: dict[int, int] = {}
    next_ia_rank = 0
    for dialog_id in preferred_order:
        if dialog_id in present:
            if dialog_id not in ia_rank:
                ia_rank[dialog_id] = next_ia_rank
                next_ia_rank += 1
        elif dialog_id in empty_targets:
            for target_id in empty_targets[dialog_id]:
                if target_id not in ia_rank:
                    ia_rank[target_id] = next_ia_rank
                    next_ia_rank += 1

    components = _weakly_connected_components(present, adjacency)
    if len(components) == 1:
        comp = components[0]
        comp_preferred = _component_preferred_roots(comp, present, preferred, ia_rank, input_rank)
        ordered_ids = _merge_deferred_dfs_order(present, adjacency, comp_preferred)
    else:

        def comp_sort_key(comp: list[int]) -> tuple[int, int, int, int]:
            ia_hits = [ia_rank[nid] for nid in comp if nid in ia_rank]
            in_min = min(input_rank[nid] for nid in comp)
            if ia_hits:
                return (0, min(ia_hits), in_min, comp[0])
            return (1, 0, in_min, comp[0])

        components.sort(key=comp_sort_key)
        ordered_ids = []
        for comp in components:
            comp_set = set(comp)
            comp_adj = {
                node_id: tuple(
                    dst_id for dst_id in adjacency.get(node_id, ()) if dst_id in comp_set
                )
                for node_id in comp
            }
            comp_preferred = _component_preferred_roots(
                comp, comp_set, preferred, ia_rank, input_rank
            )
            ordered_ids.extend(_merge_deferred_dfs_order(comp_set, comp_adj, comp_preferred))

    multi_targets = {
        target_id
        for node_id in present
        if len(children := adjacency.get(node_id, ())) > 1
        for target_id in children
    }
    return _materialize_lines(ordered_ids, node_map, adjacency, bridged_choices, multi_targets)


def _weakly_connected_components(
    node_ids: AbstractSet[int],
    adjacency: Mapping[int, Sequence[int]],
) -> list[list[int]]:
    undirected: dict[int, list[int]] = {node_id: [] for node_id in node_ids}
    for src_id in node_ids:
        for dst_id in adjacency.get(src_id, ()):
            if dst_id in node_ids and dst_id != src_id:
                undirected[src_id].append(dst_id)
                undirected[dst_id].append(src_id)

    visited: set[int] = set()
    components: list[list[int]] = []
    for start_id in sorted(node_ids):
        if start_id in visited:
            continue
        component: list[int] = []
        stack = [start_id]
        visited.add(start_id)
        while stack:
            current_id = stack.pop()
            component.append(current_id)
            for neighbor_id in undirected[current_id]:
                if neighbor_id not in visited:
                    visited.add(neighbor_id)
                    stack.append(neighbor_id)
        components.append(sorted(component))
    components.sort(key=lambda component: component[0])
    return components


def partition_dialog_components(
    nodes: Sequence[dm.RawDialogNode],
    nonempty_node_ids: AbstractSet[int],
) -> list[tuple[tuple[dm.RawDialogNode, ...], frozenset[int]]]:
    node_map = _index_first(nodes, lambda node: node.id)
    present = {node_id for node_id in node_map if node_id in nonempty_node_ids}
    if not present:
        return []
    raw_adjacency = {
        node_id: tuple(
            next_id for next_id in node.next_dialogs if next_id in node_map and next_id != node_id
        )
        for node_id, node in node_map.items()
    }
    partitioned = [
        (min(comp_nonempty), tuple(node_map[node_id] for node_id in comp), comp_nonempty)
        for comp in _weakly_connected_components(set(node_map), raw_adjacency)
        if (comp_nonempty := frozenset(node_id for node_id in comp if node_id in present))
    ]
    partitioned.sort(key=lambda item: item[0])
    return [(comp_nodes, comp_nonempty) for _, comp_nodes, comp_nonempty in partitioned]


def _ordered_components(
    present: AbstractSet[int],
    adjacency: Mapping[int, tuple[int, ...]],
) -> list[tuple[list[int], dict[int, tuple[int, ...]]]]:
    ordered: list[tuple[list[int], dict[int, tuple[int, ...]]]] = []
    for comp in _weakly_connected_components(present, adjacency):
        comp_set = set(comp)
        comp_adj = {
            node_id: tuple(dst_id for dst_id in adjacency.get(node_id, ()) if dst_id in comp_set)
            for node_id in comp
        }
        ordered.append((_merge_deferred_dfs_order(comp_set, comp_adj), comp_adj))
    return ordered


def split_global_dialog_components(
    nodes: Sequence[dm.RawDialogNode],
    nonempty_node_ids: AbstractSet[int],
) -> list[list[OrderedDialogLine]]:
    node_map = _index_first(nodes, lambda node: node.id)
    present = {node_id for node_id in node_map if node_id in nonempty_node_ids}
    if not present:
        return []
    adjacency, _, _, bridged_choices = _bridge_empty_graph(node_map, present)
    multi_targets = {
        target_id
        for node_id in present
        if len(children := adjacency.get(node_id, ())) > 1
        for target_id in children
    }
    return [
        _materialize_lines(ordered_ids, node_map, comp_adj, bridged_choices, multi_targets)
        for ordered_ids, comp_adj in _ordered_components(present, adjacency)
    ]


def split_reminder_components(
    reminders: Sequence[dm.RawReminder],
    nonempty_reminder_ids: AbstractSet[int],
) -> list[list[OrderedReminderLine]]:
    reminder_map = _index_first(reminders, lambda reminder: reminder.id)
    present = {reminder_id for reminder_id in reminder_map if reminder_id in nonempty_reminder_ids}
    if not present:
        return []

    def resolve_next(reminder_id: int) -> tuple[int, ...]:
        current_id, visited = reminder_map[reminder_id].next_reminder_id, {reminder_id}
        while current_id is not None and current_id not in visited and current_id in reminder_map:
            if current_id in present:
                return (current_id,)
            visited.add(current_id)
            current_id = reminder_map[current_id].next_reminder_id
        return ()

    adjacency = {reminder_id: resolve_next(reminder_id) for reminder_id in present}
    return [
        [
            OrderedReminderLine(
                reminder=reminder_map[reminder_id],
                seq_idx=seq_idx,
                next_reminder_ids=comp_adj[reminder_id],
            )
            for seq_idx, reminder_id in enumerate(ordered_ids)
        ]
        for ordered_ids, comp_adj in _ordered_components(present, adjacency)
    ]


def _cond_subquest_set(
    cond: dm.RawBeginCond,
    *,
    target_state: str,
    valid_sub_ids: AbstractSet[int] | None,
) -> frozenset[int]:
    if cond.type != QUEST_COND_STATE_EQUAL or len(cond.param) < 2:
        return _EMPTY_INT_SET
    if cond.param[1].strip() != target_state or not (raw_sub := cond.param[0].strip()):
        return _EMPTY_INT_SET
    try:
        sub_id = int(raw_sub)
    except ValueError:
        return _EMPTY_INT_SET
    return (
        _EMPTY_INT_SET
        if (valid_sub_ids is not None and sub_id not in valid_sub_ids)
        else frozenset((sub_id,))
    )


def _and_sets(sets: Sequence[frozenset[int]]) -> frozenset[int]:
    return sets[0].union(*sets[1:]) if sets else _EMPTY_INT_SET


def _or_sets(sets: Sequence[frozenset[int]]) -> frozenset[int]:
    return sets[0].intersection(*sets[1:]) if sets else _EMPTY_INT_SET


def evaluate_begin_cond_required_subquests(
    begin_conds: Sequence[dm.RawBeginCond],
    begin_cond_comb: str | None,
    *,
    target_state: str = "2",
    valid_sub_ids: AbstractSet[int] | None = None,
) -> frozenset[int]:
    if not begin_conds:
        return _EMPTY_INT_SET
    terms = [
        _cond_subquest_set(cond, target_state=target_state, valid_sub_ids=valid_sub_ids)
        for cond in begin_conds
    ]
    match (begin_cond_comb or "LOGIC_NONE").strip():
        case "LOGIC_NONE" | "LOGIC_AND":
            return _and_sets(terms)
        case "LOGIC_NOT":
            return _EMPTY_INT_SET
        case "LOGIC_A_AND_ETCOR":
            return terms[0] if len(terms) == 1 else _and_sets((terms[0], _or_sets(terms[1:])))
        case "LOGIC_A_AND_B_AND_ETCOR":
            return _and_sets(
                terms if len(terms) <= 2 else (terms[0], terms[1], _or_sets(terms[2:]))
            )
        case "LOGIC_A_AND_B_OR_ETCAND":
            return (
                _and_sets(terms)
                if len(terms) <= 2
                else _or_sets((_and_sets(terms[:2]), _and_sets(terms[2:])))
            )
        case "LOGIC_A_OR_ETCAND":
            return terms[0] if len(terms) == 1 else _or_sets((terms[0], _and_sets(terms[1:])))
        case "LOGIC_A_OR_B_OR_ETCAND":
            return _or_sets(
                terms if len(terms) <= 2 else (terms[0], terms[1], _and_sets(terms[2:]))
            )
        case _:
            return _or_sets(terms)


def order_chapter_quests(
    chapter: dm.RawChapter,
    member_quest_ids: Iterable[int],
    *,
    codex_order: Mapping[int, int] | None = None,
    suggest_track: Mapping[int, Sequence[int]] | None = None,
) -> list[int]:
    members = sorted(set(member_quest_ids))
    if len(members) <= 1:
        return members
    member_set = set(members)
    begin_id = (chapter.begin_quest_id // 100) if chapter.begin_quest_id else None
    end_id = (chapter.end_quest_id // 100) if chapter.end_quest_id else None
    begin_id = begin_id if begin_id in member_set else None
    end_id = end_id if end_id in member_set else None
    if begin_id is not None and begin_id == end_id:
        begin_id = end_id = None

    codex_in_chapter = {
        qid: codex_order[qid] for qid in members if codex_order is not None and qid in codex_order
    }
    adjacency: dict[int, set[int]] = {qid: set() for qid in members}
    in_degree: dict[int, int] = dict.fromkeys(members, 0)

    def add_edge(src: int, dst: int) -> None:
        if src != dst and dst not in adjacency[src]:
            adjacency[src].add(dst)
            in_degree[dst] += 1

    if len(codex_in_chapter) >= 2:
        codex_chain = sorted(codex_in_chapter, key=lambda qid: (codex_in_chapter[qid], qid))
        for prev_q, next_q in itertools.pairwise(codex_chain):
            add_edge(prev_q, next_q)

    if suggest_track:
        raw_edges = {
            (src, dst)
            for src in members
            for dst in suggest_track.get(src, ())
            if dst in member_set and dst != src
        }
        for src, dst in sorted(raw_edges):
            if (dst, src) in raw_edges:
                continue
            if src in codex_in_chapter and dst in codex_in_chapter:
                continue
            add_edge(src, dst)

    pin_begin = begin_id is not None and in_degree[begin_id] == 0
    pin_end = end_id is not None and not adjacency[end_id]
    sort_keys = {
        qid: (
            1 if (pin_end and qid == end_id) else 0,
            0 if (pin_begin and qid == begin_id) else 1,
            0 if qid in codex_in_chapter else 1,
            codex_in_chapter.get(qid, 0),
            qid,
        )
        for qid in members
    }
    heap = [(sort_keys[qid], qid) for qid, deg in in_degree.items() if deg == 0]
    heapq.heapify(heap)
    ordered: list[int] = []
    emitted: set[int] = set()
    while len(emitted) < len(members):
        if not heap:
            next_q = min(
                (qid for qid in members if qid not in emitted),
                key=lambda qid: (in_degree[qid], sort_keys[qid]),
            )
            heapq.heappush(heap, (sort_keys[next_q], next_q))
        _, cur_q = heapq.heappop(heap)
        if cur_q in emitted:
            continue
        emitted.add(cur_q)
        ordered.append(cur_q)
        for neighbor in adjacency[cur_q]:
            if neighbor not in emitted:
                in_degree[neighbor] -= 1
                if in_degree[neighbor] <= 0:
                    heapq.heappush(heap, (sort_keys[neighbor], neighbor))
    return ordered


def attribute_and_order_quest_conversations(
    subquests: Sequence[dm.RawSubquest],
    conversations: Sequence[QuestConversationInput],
    *,
    finish_cond_conv_map: Mapping[int, Sequence[str]] | None = None,
    subquest_has_desc: Mapping[int, bool] | None = None,
) -> list[AttributedQuestConversation]:
    if not conversations:
        return []
    unique_subquests: list[dm.RawSubquest] = []
    sub_order_map: dict[int, int] = {}
    sub_tier_map: dict[int, int] = {}
    for subquest in subquests:
        if subquest.sub_id in sub_order_map:
            continue
        unique_subquests.append(subquest)
        sub_order_map[subquest.sub_id] = subquest.order
        if subquest.show_type == QUEST_SHOW_HIDDEN:
            sub_tier_map[subquest.sub_id] = 2
        else:
            has_desc = (
                subquest_has_desc.get(subquest.sub_id, False)
                if subquest_has_desc is not None
                else bool(subquest.desc_hash or subquest.step_desc_hash)
            )
            sub_tier_map[subquest.sub_id] = 0 if has_desc else 1
    valid_subs = set(sub_order_map)
    conv_by_key = {conv.conv_key: conv for conv in conversations}
    convs_by_talk_id: dict[int, list[str]] = defaultdict(list)
    for conv in conversations:
        talk_ids = (
            *((conv.talk_id,) if conv.talk_id is not None else ()),
            *conv.alias_talk_ids,
        )
        for tid in dict.fromkeys(talk_ids):
            convs_by_talk_id[tid].append(conv.conv_key)

    completing_by_sub: dict[int, set[str]] = defaultdict(set)
    completed_by_conv: dict[str, set[int]] = defaultdict(set)
    if finish_cond_conv_map is not None:
        for sub_id, conv_keys in finish_cond_conv_map.items():
            if sub_id in valid_subs:
                for conv_key in conv_keys:
                    if conv_key in conv_by_key:
                        completing_by_sub[sub_id].add(conv_key)
                        completed_by_conv[conv_key].add(sub_id)
    else:
        for subquest in unique_subquests:
            for finish_cond in subquest.finish_conds:
                if finish_cond.type == QUEST_CONTENT_COMPLETE_TALK and finish_cond.param:
                    matches = convs_by_talk_id.get(finish_cond.param[0], ())
                    if len(matches) == 1:
                        completing_by_sub[subquest.sub_id].add(matches[0])
                        completed_by_conv[matches[0]].add(subquest.sub_id)

    def mentioned_subs(links: Sequence[dm.RawQuestTalkLink], state: str) -> set[int]:
        return {
            sub_id
            for link in links
            if (link.begin_cond_comb or "").strip() != "LOGIC_NOT"
            for cond in link.begin_conds
            for sub_id in _cond_subquest_set(cond, target_state=state, valid_sub_ids=valid_subs)
        }

    def pick_earliest_sub(sub_ids: AbstractSet[int]) -> int:
        return min(
            sub_ids,
            key=lambda sub_id: (sub_tier_map[sub_id], sub_order_map[sub_id], sub_id),
        )

    def pick_latest_sub(sub_ids: AbstractSet[int]) -> int:
        return min(
            sub_ids,
            key=lambda sub_id: (-sub_order_map[sub_id], sub_tier_map[sub_id], sub_id),
        )

    subquest_of: dict[str, int] = {}
    post_flags: set[str] = set()
    for conv in conversations:
        if conv.explicit_sub_id is not None and conv.explicit_sub_id in valid_subs:
            subquest_of[conv.conv_key] = conv.explicit_sub_id
            if conv.is_post_subquest_hint:
                post_flags.add(conv.conv_key)
        elif completed := completed_by_conv.get(conv.conv_key):
            subquest_of[conv.conv_key] = pick_earliest_sub(completed)
        elif conv.coop_sub_id is not None and conv.coop_sub_id in valid_subs:
            subquest_of[conv.conv_key] = conv.coop_sub_id

    for conv in conversations:
        if (
            conv.conv_key not in subquest_of
            and conv.quest_links
            and (unfinished_subs := mentioned_subs(conv.quest_links, QUEST_STATE_UNFINISHED))
        ):
            subquest_of[conv.conv_key] = pick_earliest_sub(unfinished_subs)

    parents_of: dict[str, set[str]] = defaultdict(set)
    next_talk_edges: list[tuple[str, str]] = []
    for conv in conversations:
        for link in conv.quest_links:
            for next_talk_id in link.next_talks:
                matches = convs_by_talk_id.get(next_talk_id, ())
                for child_key in matches:
                    if child_key != conv.conv_key:
                        parents_of[child_key].add(conv.conv_key)
                if len(matches) == 1 and matches[0] != conv.conv_key:
                    next_talk_edges.append((conv.conv_key, matches[0]))
        for next_talk_id in conv.next_talk_ids:
            matches = convs_by_talk_id.get(next_talk_id, ())
            if len(matches) == 1 and matches[0] != conv.conv_key:
                next_talk_edges.append((conv.conv_key, matches[0]))

    changed = True
    while changed:
        changed = False
        for conv in conversations:
            conv_key = conv.conv_key
            if conv_key not in subquest_of:
                parent_subs = {
                    subquest_of[parent_key]
                    for parent_key in parents_of.get(conv_key, ())
                    if parent_key in subquest_of
                }
                if len(parent_subs) == 1:
                    subquest_of[conv_key] = next(iter(parent_subs))
                    changed = True

    for conv in conversations:
        if conv.conv_key not in subquest_of and conv.quest_links:
            link_candidates = {
                pick_latest_sub(req)
                if (
                    req := evaluate_begin_cond_required_subquests(
                        link.begin_conds,
                        link.begin_cond_comb,
                        target_state=QUEST_STATE_FINISHED,
                        valid_sub_ids=valid_subs,
                    )
                )
                else pick_earliest_sub(finished)
                for link in conv.quest_links
                if (finished := mentioned_subs((link,), QUEST_STATE_FINISHED))
            }
            if link_candidates:
                subquest_of[conv.conv_key] = pick_earliest_sub(link_candidates)
                post_flags.add(conv.conv_key)

    for conv in conversations:
        if (
            conv.conv_key not in subquest_of
            and conv.codex_sub_id is not None
            and conv.codex_sub_id in valid_subs
        ):
            subquest_of[conv.conv_key] = conv.codex_sub_id

    edge_completers_by_sub = {
        sub_id: (
            conv_keys
            if len(conv_keys) == 1
            else {conv_key for conv_key in conv_keys if subquest_of.get(conv_key) == sub_id}
        )
        for sub_id, conv_keys in completing_by_sub.items()
    }
    adjacency: dict[str, set[str]] = {conv.conv_key: set() for conv in conversations}
    in_degree: dict[str, int] = {conv.conv_key: 0 for conv in conversations}

    def add_edge(src_key: str, dst_key: str) -> None:
        if src_key != dst_key and dst_key not in adjacency[src_key]:
            adjacency[src_key].add(dst_key)
            in_degree[dst_key] += 1

    for src_key, dst_key in next_talk_edges:
        add_edge(src_key, dst_key)
    for conv in conversations:
        conv_key = conv.conv_key
        if conv.quest_links:
            for state, completer_first in (
                (QUEST_STATE_UNFINISHED, False),
                (QUEST_STATE_FINISHED, True),
            ):
                required_subs = _or_sets(
                    [
                        evaluate_begin_cond_required_subquests(
                            link.begin_conds,
                            link.begin_cond_comb,
                            target_state=state,
                            valid_sub_ids=valid_subs,
                        )
                        for link in conv.quest_links
                    ]
                )
                for sub_id in required_subs:
                    completers = edge_completers_by_sub.get(sub_id)
                    if not completers or conv_key in completers:
                        continue
                    for completer_key in completers:
                        if completer_first:
                            add_edge(completer_key, conv_key)
                        else:
                            add_edge(conv_key, completer_key)
        if conv_key in post_flags:
            completers = edge_completers_by_sub.get(subquest_of[conv_key])
            if completers and conv_key not in completers:
                for completer_key in completers:
                    add_edge(completer_key, conv_key)

    missing_sort_id = 1 << 62

    def sort_key(conv_key: str) -> tuple[int, int, int, int, int, tuple[int, int], int, int, str]:
        conv = conv_by_key[conv_key]
        talk_id = conv.talk_id if conv.talk_id is not None else missing_sort_id
        init_dialog = conv.init_dialog_id if conv.init_dialog_id is not None else missing_sort_id
        has_codex = 0 if conv.codex_order is not None else 1
        codex_pos = conv.codex_order if conv.codex_order is not None else (0, 0)
        if (sub_id := subquest_of.get(conv_key)) is None:
            return (1, 0, 0, 0, has_codex, codex_pos, talk_id, init_dialog, conv_key)
        return (
            0,
            sub_order_map[sub_id],
            sub_id,
            int(conv_key in post_flags),
            has_codex,
            codex_pos,
            talk_id,
            init_dialog,
            conv_key,
        )

    sort_keys = {conv.conv_key: sort_key(conv.conv_key) for conv in conversations}
    heap = [(sort_keys[conv_key], conv_key) for conv_key, deg in in_degree.items() if deg == 0]
    heapq.heapify(heap)
    ordered: list[str] = []
    emitted: set[str] = set()
    while len(emitted) < len(conversations):
        if not heap:
            next_key = min(
                (conv_key for conv_key in conv_by_key if conv_key not in emitted),
                key=lambda conv_key: (in_degree[conv_key], sort_keys[conv_key]),
            )
            heapq.heappush(heap, (sort_keys[next_key], next_key))
        _, current_key = heapq.heappop(heap)
        if current_key in emitted:
            continue
        emitted.add(current_key)
        ordered.append(current_key)
        for neighbor_key in adjacency[current_key]:
            if neighbor_key not in emitted:
                in_degree[neighbor_key] -= 1
                if in_degree[neighbor_key] <= 0:
                    heapq.heappush(heap, (sort_keys[neighbor_key], neighbor_key))

    return [
        AttributedQuestConversation(
            conv_key=conv_key,
            subquest_id=subquest_of.get(conv_key),
            is_post_subquest=conv_key in post_flags,
        )
        for conv_key in ordered
    ]


def order_group_conversations(conversations: Sequence[GroupConversationInput]) -> list[str]:
    if not conversations:
        return []
    by_key = {conv.conv_key: conv for conv in conversations}
    convs_by_talk_id: dict[int, list[str]] = defaultdict(list)
    for conv in conversations:
        talk_ids = (
            *((conv.talk_id,) if conv.talk_id is not None else ()),
            *conv.alias_talk_ids,
        )
        for tid in dict.fromkeys(talk_ids):
            convs_by_talk_id[tid].append(conv.conv_key)

    adjacency: dict[str, list[str]] = {conv.conv_key: [] for conv in conversations}
    seen_edges: dict[str, set[str]] = {conv.conv_key: set() for conv in conversations}
    in_degree: dict[str, int] = {conv.conv_key: 0 for conv in conversations}

    for conv in conversations:
        src = conv.conv_key
        for next_tid in conv.next_talk_ids:
            for dst in convs_by_talk_id.get(next_tid, ()):
                if dst != src and dst not in seen_edges[src]:
                    seen_edges[src].add(dst)
                    adjacency[src].append(dst)
                    in_degree[dst] += 1

    sort_keys = {
        conv.conv_key: (
            _ORIGIN_SORT_PRIORITY.get(conv.origin_kind, 0),
            conv.talk_id if conv.talk_id is not None else _MISSING_SORT_ID,
            conv.init_dialog_id if conv.init_dialog_id is not None else _MISSING_SORT_ID,
            conv.conv_key,
        )
        for conv in conversations
    }
    heap = [(sort_keys[conv_key], conv_key) for conv_key, deg in in_degree.items() if deg == 0]
    heapq.heapify(heap)
    dfs_stack: list[str] = []
    ordered: list[str] = []
    emitted: set[str] = set()
    target_count = len(by_key)

    while len(emitted) < target_count:
        current_key: str | None = None
        while dfs_stack:
            cand = dfs_stack.pop()
            if cand not in emitted:
                current_key = cand
                break
        if current_key is None:
            while heap and heap[0][1] in emitted:
                heapq.heappop(heap)
            if heap:
                heap_prio = heap[0][0][0]
                earlier_cycle = [
                    conv_key
                    for conv_key in by_key
                    if conv_key not in emitted and sort_keys[conv_key][0] < heap_prio
                ]
                if earlier_cycle:
                    current_key = min(
                        earlier_cycle,
                        key=lambda conv_key: (
                            sort_keys[conv_key][0],
                            in_degree[conv_key],
                            sort_keys[conv_key],
                        ),
                    )
                else:
                    _, current_key = heapq.heappop(heap)
            else:
                current_key = min(
                    (conv_key for conv_key in by_key if conv_key not in emitted),
                    key=lambda conv_key: (
                        sort_keys[conv_key][0],
                        in_degree[conv_key],
                        sort_keys[conv_key],
                    ),
                )
        emitted.add(current_key)
        ordered.append(current_key)
        ready_children: list[str] = []
        for child_key in adjacency[current_key]:
            if child_key not in emitted:
                in_degree[child_key] -= 1
                if in_degree[child_key] <= 0:
                    ready_children.append(child_key)
        dfs_stack.extend(reversed(ready_children))
    return ordered
