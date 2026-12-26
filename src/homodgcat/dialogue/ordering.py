from __future__ import annotations

import heapq
import itertools
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Protocol, Self

import msgspec

from homodgcat.core.types import TALK_ROLE_PLAYER, ConversationOriginKind, ConversationSourceKind
from homodgcat.dialogue import models as dm

QUEST_COND_STATE_EQUAL = "QUEST_COND_STATE_EQUAL"
QUEST_CONTENT_COMPLETE_TALK = "QUEST_CONTENT_COMPLETE_TALK"
QUEST_CONTENT_QUEST_STATE_EQUAL = "QUEST_CONTENT_QUEST_STATE_EQUAL"
QUEST_SHOW_HIDDEN = "QUEST_HIDDEN"
TALK_SHOW_FORCE_SELECT = "TALK_SHOW_FORCE_SELECT"
QUEST_STATE_UNFINISHED = "2"
QUEST_STATE_FINISHED = "3"

_VO_SCENE_RE = re.compile(
    r"(?:^|/)vo_([A-Za-z0-9]+)_(\d+)_([A-Za-z0-9]+)_(\d+)[A-Za-z]*(?:_[A-Za-z0-9]+)*$",
    re.IGNORECASE,
)
_COP_CODE_RE = re.compile(r"COP\d+$", re.IGNORECASE)
_AND_COMBS: frozenset[str] = frozenset({"", "LOGIC_NONE", "LOGIC_AND"})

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


class _Comparable(Protocol):
    def __lt__(self, other: Self, /) -> bool: ...


class VoiceSignature(msgspec.Struct, kw_only=True, frozen=True, gc=False):
    code: str
    dom_scene: int
    speaker_min_lines: dict[str, int]


def parse_vo_source_file(source_file: str) -> tuple[str, int, str, int] | None:
    stem = source_file.rsplit(".", 1)[0] if "." in source_file else source_file
    slash_idx = stem.rfind("/")
    name = stem[slash_idx + 1 :] if slash_idx != -1 else stem
    if len(name) < 10 or name[:3].lower() != "vo_" or "\n" in name:
        return None
    parts = name.split("_")
    if len(parts) < 5:
        return None
    code = parts[1]
    if code.lower() == "dialog":
        return None
    scene_s = parts[2]
    speaker = parts[3]
    line_s = parts[4]
    if (
        code
        and code.isascii()
        and code.isalnum()
        and scene_s
        and scene_s.isascii()
        and scene_s.isdigit()
        and speaker
        and speaker.isascii()
        and speaker.isalnum()
        and line_s
        and line_s.isascii()
        and line_s.isdigit()
        and (len(parts) == 5 or all(p and p.isascii() and p.isalnum() for p in parts[5:]))
    ):
        return (code, int(scene_s), speaker.lower(), int(line_s))
    match = _VO_SCENE_RE.search(stem)
    if match is None:
        return None
    return (
        str(match.group(1)),
        int(match.group(2)),
        str(match.group(3)).lower(),
        int(match.group(4)),
    )


def build_voice_signature(source_files: Iterable[str]) -> VoiceSignature | None:
    parsed = [info for sf in source_files if sf and (info := parse_vo_source_file(sf)) is not None]
    if not parsed:
        return None
    if len(parsed) == 1:
        code, sc, speaker, line_num = parsed[0]
        return VoiceSignature(code=code, dom_scene=sc, speaker_min_lines={speaker: line_num})
    first_code, first_sc, _, _ = parsed[0]
    same_code = True
    same_scene = True
    for code, sc, _, _ in parsed:
        if code != first_code:
            same_code = False
            same_scene = False
            break
        if sc != first_sc:
            same_scene = False
    if same_scene:
        speaker_min: dict[str, int] = {}
        for _, _, speaker, line_num in parsed:
            if speaker not in speaker_min or line_num < speaker_min[speaker]:
                speaker_min[speaker] = line_num
        return VoiceSignature(code=first_code, dom_scene=first_sc, speaker_min_lines=speaker_min)
    if same_code:
        dom_code = first_code
        filtered = parsed
    else:
        code_counts = Counter(item[0] for item in parsed)
        dom_code = min(code_counts, key=lambda code: (-code_counts[code], code))
        filtered = [item for item in parsed if item[0] == dom_code]
    scene_counts = Counter(item[1] for item in filtered)
    dom_scene = min(scene_counts, key=lambda sc: (-scene_counts[sc], sc))
    speaker_min = {}
    for _, sc, speaker, line_num in filtered:
        if sc == dom_scene and (speaker not in speaker_min or line_num < speaker_min[speaker]):
            speaker_min[speaker] = line_num
    return VoiceSignature(code=dom_code, dom_scene=dom_scene, speaker_min_lines=speaker_min)


def is_coop_vo(code: str, scene: int) -> bool:
    return bool(_COP_CODE_RE.search(code)) or scene >= 1_000_000


def detect_sentinel_vo_scenes(
    vo_sigs: Iterable[VoiceSignature | None],
) -> frozenset[tuple[str, int]]:
    code_scenes: dict[str, set[int]] = defaultdict(set)
    for sig in vo_sigs:
        if sig is not None:
            code_scenes[sig.code].add(sig.dom_scene)
    sentinels: set[tuple[str, int]] = set()
    for code, scenes in code_scenes.items():
        if _COP_CODE_RE.search(code):
            continue
        normal_scenes = sorted(sc for sc in scenes if sc < 1_000_000)
        in_sentinel = False
        prev_sc: int | None = None
        for sc in normal_scenes:
            if sc >= 90 and (prev_sc is None or sc - prev_sc > 15):
                in_sentinel = True
            if in_sentinel:
                sentinels.add((code, sc))
            else:
                prev_sc = sc
    return frozenset(sentinels)


def _compare_vo_sigs(
    sig_a: VoiceSignature | None,
    sig_b: VoiceSignature | None,
    sentinel_vo: AbstractSet[tuple[str, int]],
) -> int:
    if sig_a is None or sig_b is None or sig_a.code != sig_b.code:
        return 0
    code = sig_a.code
    if (code, sig_a.dom_scene) in sentinel_vo or (code, sig_b.dom_scene) in sentinel_vo:
        return 0
    if is_coop_vo(code, sig_a.dom_scene) or is_coop_vo(code, sig_b.dom_scene):
        if sig_a.dom_scene != sig_b.dom_scene:
            return 0
    elif sig_a.dom_scene != sig_b.dom_scene:
        return -1 if sig_a.dom_scene < sig_b.dom_scene else 1
    shared = sig_a.speaker_min_lines.keys() & sig_b.speaker_min_lines.keys()
    if shared:
        lt = sum(1 for spk in shared if sig_a.speaker_min_lines[spk] < sig_b.speaker_min_lines[spk])
        gt = sum(1 for spk in shared if sig_a.speaker_min_lines[spk] > sig_b.speaker_min_lines[spk])
        if lt > gt:
            return -1
        if gt > lt:
            return 1
    return 0


def _tarjan_scc[T: (int, str)](
    nodes: Sequence[T],
    adj: Mapping[T, AbstractSet[T]],
) -> list[list[T]]:
    node_set = set(nodes)
    index_counter = 0
    stack: list[T] = []
    on_stack: set[T] = set()
    index: dict[T, int] = {}
    lowlink: dict[T, int] = {}
    sccs: list[list[T]] = []

    for root in nodes:
        if root in index:
            continue
        call_stack: list[tuple[T, list[T], int]] = [
            (root, sorted(nb for nb in adj.get(root, ()) if nb in node_set), 0)
        ]
        index[root] = lowlink[root] = index_counter
        index_counter += 1
        stack.append(root)
        on_stack.add(root)
        while call_stack:
            v, nbrs, idx = call_stack[-1]
            if idx < len(nbrs):
                call_stack[-1] = (v, nbrs, idx + 1)
                w = nbrs[idx]
                if w not in index:
                    index[w] = lowlink[w] = index_counter
                    index_counter += 1
                    stack.append(w)
                    on_stack.add(w)
                    call_stack.append((w, sorted(nb for nb in adj.get(w, ()) if nb in node_set), 0))
                elif w in on_stack:
                    lowlink[v] = min(lowlink[v], index[w])
            else:
                call_stack.pop()
                if call_stack:
                    parent = call_stack[-1][0]
                    lowlink[parent] = min(lowlink[parent], lowlink[v])
                if lowlink[v] == index[v]:
                    comp: list[T] = []
                    while True:
                        w = stack.pop()
                        on_stack.remove(w)
                        comp.append(w)
                        if w == v:
                            break
                    sccs.append(comp)
    return sccs


def scc_kahn_order[T: (int, str), K: _Comparable](
    nodes: Sequence[T],
    adj: Mapping[T, AbstractSet[T]],
    sort_keys: Mapping[T, K],
) -> list[T]:
    n = len(nodes)
    if n <= 1:
        return list(nodes)
    if n == 2:
        a, b = nodes[0], nodes[1]
        a_to_b = b in adj.get(a, ())
        b_to_a = a in adj.get(b, ())
        if a_to_b and not b_to_a:
            return [a, b]
        if b_to_a and not a_to_b:
            return [b, a]
        if a_to_b and b_to_a:
            return [a, b] if sort_keys[a] < sort_keys[b] else [b, a]
        return [b, a] if sort_keys[b] < sort_keys[a] else [a, b]
    if not any(adj.get(node) for node in nodes):
        return sorted(nodes, key=sort_keys.__getitem__)
    sccs = _tarjan_scc(nodes, adj)
    node_to_scc: dict[T, int] = {}
    scc_members: dict[int, list[T]] = {}
    scc_min_key: dict[int, K] = {}
    for cid, comp in enumerate(sccs):
        comp_sorted = sorted(comp, key=lambda item: sort_keys[item])
        scc_members[cid] = comp_sorted
        scc_min_key[cid] = sort_keys[comp_sorted[0]]
        for item in comp:
            node_to_scc[item] = cid

    scc_adj: dict[int, set[int]] = {cid: set() for cid in scc_members}
    scc_indeg: dict[int, int] = dict.fromkeys(scc_members, 0)
    for src in nodes:
        cu = node_to_scc[src]
        for dst in adj.get(src, ()):
            if (cv := node_to_scc.get(dst)) is not None and cu != cv and cv not in scc_adj[cu]:
                scc_adj[cu].add(cv)
                scc_indeg[cv] += 1

    heap: list[tuple[K, int]] = [
        (scc_min_key[cid], cid) for cid, deg in scc_indeg.items() if deg == 0
    ]
    heapq.heapify(heap)
    out: list[T] = []
    while heap:
        _, cid = heapq.heappop(heap)
        out.extend(scc_members[cid])
        for nxt in scc_adj[cid]:
            scc_indeg[nxt] -= 1
            if scc_indeg[nxt] == 0:
                heapq.heappush(heap, (scc_min_key[nxt], nxt))
    assert len(out) == len(nodes)
    return out


def encode_dialog_id_list(ids: Sequence[int]) -> str:
    if not ids:
        return ""
    if len(ids) == 1:
        return f"[{ids[0]}]"
    return f"[{','.join(map(str, ids))}]"


class OrderedDialogLine(msgspec.Struct, frozen=True, gc=False):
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
    source_kind: ConversationSourceKind = "talk"
    is_narrator: bool = False
    talk_id: int | None = None
    alias_talk_ids: tuple[int, ...] = ()
    init_dialog_id: int | None = None
    coop_sub_id: int | None = None
    explicit_sub_id: int | None = None
    weak_sub_id: int | None = None
    is_post_subquest_hint: bool = False
    quest_links: tuple[dm.RawQuestTalkLink, ...] = ()
    codex_sub_id: int | None = None
    codex_order: tuple[int, int] | None = None
    next_talk_ids: tuple[int, ...] = ()
    node_ids: tuple[int, ...] = ()
    voice_sig: VoiceSignature | None = None
    ia_qbin_dialog_ids: frozenset[int] = frozenset()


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
    if not has_empty:
        for node_id, node in node_map.items():
            nxt_list = node.next_dialogs
            if not nxt_list:
                adjacency[node_id] = ()
            elif len(nxt_list) == 1:
                nxt = nxt_list[0]
                adjacency[node_id] = (nxt,) if (nxt in node_map and nxt != node_id) else ()
            else:
                outgoing_fast: dict[int, None] = {}
                for next_id in nxt_list:
                    if next_id in node_map and next_id != node_id:
                        outgoing_fast[next_id] = None
                adjacency[node_id] = tuple(outgoing_fast)
        return adjacency, empty_targets, empty_choice_targets, bridged_choices

    for node_id, node in node_map.items():
        if node_id not in nonempty_ids:
            continue
        outgoing: dict[int, None] = {}
        for next_id in node.next_dialogs:
            if next_id not in node_map or next_id == node_id:
                continue
            if next_id in nonempty_ids:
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
    line_cls = OrderedDialogLine
    adj_get = adjacency.get
    if not bridged_choices and not multi_targets:
        return [
            line_cls(
                (node := node_map[node_id]),
                seq_idx,
                adj_get(node_id, ()),
                _is_explicit_choice(node),
            )
            for seq_idx, node_id in enumerate(ordered_ids)
        ]
    return [
        line_cls(
            (node := node_map[node_id]),
            seq_idx,
            adj_get(node_id, ()),
            (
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


def _flatten_interaction_order(
    interaction_info: dm.RawInterActionInfo,
    adjacency: Mapping[int, tuple[int, ...]],
    node_map: Mapping[int, dm.RawDialogNode],
) -> list[int]:
    ordered: list[int] = []
    seen: set[int] = set()
    add_seen = seen.add
    append_ord = ordered.append
    for grp in interaction_info.groups:
        if not grp:
            continue
        if len(grp) == 1:
            did = grp[0][0]
            if did not in seen:
                add_seen(did)
                append_ord(did)
            continue
        grp_ids: list[int] = []
        is_sel: dict[int, bool] = {}
        for did, sel in grp:
            if did not in is_sel:
                grp_ids.append(did)
                is_sel[did] = sel
        if len(grp_ids) > 1:
            gset = set(grp_ids)
            has_edge = False
            g_adj: dict[int, set[int]] = {}
            for did in grp_ids:
                edges: set[int] | None = None
                for nxt in adjacency.get(did, ()):
                    if nxt in gset and nxt != did:
                        if edges is None:
                            edges = set()
                        edges.add(nxt)
                if (raw_node := node_map.get(did)) is not None:
                    for nxt in raw_node.next_dialogs:
                        if nxt in gset and nxt != did:
                            if edges is None:
                                edges = set()
                            edges.add(nxt)
                if edges is not None:
                    g_adj[did] = edges
                    has_edge = True
            if has_edge:
                g_keys = {did: (1 if is_sel[did] else 0, idx) for idx, did in enumerate(grp_ids)}
                grp_ids = scc_kahn_order(grp_ids, g_adj, g_keys)
            elif any(is_sel.values()):
                grp_ids.sort(key=is_sel.__getitem__)
        for did in grp_ids:
            if did not in seen:
                add_seen(did)
                append_ord(did)
    return ordered


def _try_linear_chain_order(
    node_map: Mapping[int, dm.RawDialogNode],
    adjacency: Mapping[int, tuple[int, ...]],
) -> list[OrderedDialogLine] | None:
    node_count = len(node_map)
    has_incoming: set[int] = set()
    for children in adjacency.values():
        if len(children) > 1:
            return None
        if children:
            dst = children[0]
            if dst in has_incoming:
                return None
            has_incoming.add(dst)
    if len(has_incoming) != node_count - 1:
        return None
    root: int | None = None
    for nid in node_map:
        if nid not in has_incoming:
            root = nid
            break
    if root is None:
        return None
    line_cls = OrderedDialogLine
    out: list[OrderedDialogLine] = []
    append_out = out.append
    cur: int | None = root
    seq_idx = 0
    while cur is not None and seq_idx < node_count:
        node = node_map[cur]
        nxt_tup = adjacency[cur]
        append_out(line_cls(node, seq_idx, nxt_tup, _is_explicit_choice(node)))
        cur = nxt_tup[0] if nxt_tup else None
        seq_idx += 1
    if seq_idx != node_count or cur is not None:
        return None
    return out


def order_dialog_nodes(
    nodes: Sequence[dm.RawDialogNode],
    nonempty_node_ids: AbstractSet[int],
    *,
    init_dialog_id: int | None = None,
    preferred_order: Sequence[int] = (),
    interaction_info: dm.RawInterActionInfo | None = None,
) -> list[OrderedDialogLine]:
    if not nodes:
        return []
    if len(nodes) == 1:
        only = nodes[0]
        if only.id not in nonempty_node_ids:
            return []
        return [OrderedDialogLine(only, 0, (), _is_explicit_choice(only))]
    node_map: dict[int, dm.RawDialogNode] = {}
    for node in nodes:
        if node.id not in node_map:
            node_map[node.id] = node
    present = {node_id for node_id in node_map if node_id in nonempty_node_ids}
    if not present:
        return []

    has_empty = len(present) < len(node_map)
    if (
        not has_empty
        and not preferred_order
        and (interaction_info is None or not interaction_info.groups)
    ):
        if len(present) == 1:
            only_node = next(iter(node_map.values()))
            return [OrderedDialogLine(only_node, 0, (), _is_explicit_choice(only_node))]
        fast_adj: dict[int, tuple[int, ...]] = {}
        is_linear = True
        for nid, node in node_map.items():
            nxt_list = node.next_dialogs
            if not nxt_list:
                fast_adj[nid] = ()
            elif len(nxt_list) == 1:
                nxt = nxt_list[0]
                fast_adj[nid] = (nxt,) if (nxt in node_map and nxt != nid) else ()
            else:
                outgoing_fast: dict[int, None] = {}
                for next_id in nxt_list:
                    if next_id in node_map and next_id != nid:
                        outgoing_fast[next_id] = None
                out_tup = tuple(outgoing_fast)
                fast_adj[nid] = out_tup
                if len(out_tup) > 1:
                    is_linear = False
        if is_linear and (linear_lines := _try_linear_chain_order(node_map, fast_adj)) is not None:
            return linear_lines
        adjacency = fast_adj
        empty_targets: dict[int, tuple[int, ...]] = {}
        empty_choices: dict[int, frozenset[int]] = {}
        bridged_choices: set[int] = set()
    else:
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

    effective_preferred: Sequence[int] = preferred_order
    if interaction_info is not None and interaction_info.groups:
        ia_order = _flatten_interaction_order(interaction_info, adjacency, node_map)
        if not interaction_info.has_branch:
            ia_in_present = [did for did in ia_order if did in present]
            if (
                len(ia_in_present) == len(present)
                and not any(len(adjacency.get(nid, ())) > 1 for nid in present)
                and not any(
                    _is_explicit_choice(node_map[nid]) or nid in bridged_choices for nid in present
                )
            ):
                return _materialize_lines(
                    ia_in_present, node_map, adjacency, bridged_choices, _EMPTY_INT_SET
                )
        effective_preferred = ia_order

    input_rank: dict[int, int] = {}
    for idx, node in enumerate(nodes):
        input_rank.setdefault(node.id, idx)

    ia_rank: dict[int, int] = {}
    next_ia_rank = 0
    for dialog_id in effective_preferred:
        if dialog_id in present:
            if dialog_id not in ia_rank:
                ia_rank[dialog_id] = next_ia_rank
                next_ia_rank += 1
        elif dialog_id in empty_targets:
            for target_id in empty_targets[dialog_id]:
                if target_id not in ia_rank:
                    ia_rank[target_id] = next_ia_rank
                    next_ia_rank += 1

    order_adjacency = adjacency
    if preferred and ia_rank:
        init_targets = {pid for pid in preferred if pid in ia_rank}
        if init_targets:
            pruned: dict[int, tuple[int, ...]] = {}
            changed = False
            for src_id, dsts in adjacency.items():
                if src_id in ia_rank and any(
                    dst_id in init_targets and ia_rank[dst_id] < ia_rank[src_id] for dst_id in dsts
                ):
                    pruned[src_id] = tuple(
                        dst_id
                        for dst_id in dsts
                        if not (dst_id in init_targets and ia_rank[dst_id] < ia_rank[src_id])
                    )
                    changed = True
                else:
                    pruned[src_id] = dsts
            if changed:
                order_adjacency = pruned

    components = _weakly_connected_components(present, order_adjacency)
    if len(components) == 1:
        comp = components[0]
        comp_preferred = _component_preferred_roots(comp, present, preferred, ia_rank, input_rank)
        ordered_ids = _merge_deferred_dfs_order(present, order_adjacency, comp_preferred)
    else:

        def comp_sort_key(comp: list[int]) -> tuple[int, int, int, int, int]:
            comp_set = set(comp)
            ia_hits = [ia_rank[nid] for nid in comp if nid in ia_rank]
            in_min = min(input_rank[nid] for nid in comp)
            init_outside_ia = (
                0
                if (
                    ia_rank
                    and preferred
                    and any(pid in comp_set and pid not in ia_rank for pid in preferred)
                )
                else 1
            )
            if ia_hits:
                return (init_outside_ia, 0, min(ia_hits), in_min, comp[0])
            return (init_outside_ia, 1, 0, in_min, comp[0])

        components.sort(key=comp_sort_key)
        ordered_ids = []
        for comp in components:
            comp_set = set(comp)
            comp_adj = {
                node_id: tuple(
                    dst_id for dst_id in order_adjacency.get(node_id, ()) if dst_id in comp_set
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
    node_count = len(node_ids)
    if node_count <= 1:
        return [list(node_ids)] if node_count == 1 else []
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
        component.sort()
        if len(visited) == node_count and not components:
            return [component]
        components.append(component)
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
    pre_quests: Mapping[int, Sequence[int]] | None = None,
    hidden_quests: AbstractSet[int] | None = None,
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

    pre_edge_set: set[tuple[int, int]] = set()
    if pre_quests:
        for dst in members:
            for src in pre_quests.get(dst, ()):
                if src not in member_set or src == dst:
                    continue
                if src in codex_in_chapter and dst in codex_in_chapter:
                    continue
                add_edge(src, dst)
                pre_edge_set.add((src, dst))

    if suggest_track:
        raw_edges = {
            (src, dst)
            for src in members
            for dst in suggest_track.get(src, ())
            if dst in member_set and dst != src
        }
        for src, dst in sorted(raw_edges):
            if (dst, src) in raw_edges or (dst, src) in pre_edge_set:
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
            1 if (hidden_quests is not None and qid in hidden_quests) else 0,
            qid,
        )
        for qid in members
    }
    return scc_kahn_order(members, adjacency, sort_keys)


def compute_effective_subquest_orders(
    subquests: Sequence[dm.RawSubquest],
    *,
    codex_sub_seq: Sequence[int] = (),
    quest_talks: Sequence[dm.RawQuestTalkLink] = (),
) -> dict[int, int]:
    sub_order_map: dict[int, int] = {}
    sub_hidden: dict[int, bool] = {}
    finish_talk_to_subs: dict[int, set[int]] = defaultdict(set)
    finish_sub_deps: list[tuple[int, int]] = []
    for subquest in subquests:
        sid = subquest.sub_id
        if sid in sub_order_map:
            continue
        sub_order_map[sid] = subquest.order
        sub_hidden[sid] = subquest.show_type == QUEST_SHOW_HIDDEN
        for fc in subquest.finish_conds:
            if fc.type == QUEST_CONTENT_COMPLETE_TALK and fc.param:
                finish_talk_to_subs[fc.param[0]].add(sid)
            elif (
                fc.type == QUEST_CONTENT_QUEST_STATE_EQUAL
                and len(fc.param) >= 2
                and fc.param[1] == 3
                and fc.param[0] != sid
            ):
                finish_sub_deps.append((fc.param[0], sid))
    if len(sub_order_map) <= 1:
        return sub_order_map

    valid_subs = set(sub_order_map)
    talk_active_bc: dict[int, set[int]] = defaultdict(set)
    talk_fin_bc: dict[int, set[int]] = defaultdict(set)
    talk_bc_comb: dict[int, str | None] = {}
    for qt in quest_talks:
        tid = qt.talk_id
        talk_bc_comb.setdefault(tid, qt.begin_cond_comb)
        if (qt.begin_cond_comb or "").strip() == "LOGIC_NOT":
            continue
        for bc in qt.begin_conds:
            talk_active_bc[tid].update(
                _cond_subquest_set(
                    bc, target_state=QUEST_STATE_UNFINISHED, valid_sub_ids=valid_subs
                )
            )
            talk_fin_bc[tid].update(
                _cond_subquest_set(bc, target_state=QUEST_STATE_FINISHED, valid_sub_ids=valid_subs)
            )

    codex_sub_rank: dict[int, int] = {}
    seen_bsubs: list[int] = []
    for bs in codex_sub_seq:
        if bs in valid_subs and bs not in codex_sub_rank:
            codex_sub_rank[bs] = len(seen_bsubs)
            seen_bsubs.append(bs)

    sub_dag_edges: list[tuple[int, int]] = []
    if any(
        sub_order_map[seen_bsubs[i]] > sub_order_map[seen_bsubs[j]]
        for i in range(len(seen_bsubs))
        for j in range(i + 1, len(seen_bsubs))
    ):
        sub_dag_edges.extend(itertools.pairwise(seen_bsubs))

    hidden_exec_edges: set[tuple[int, int]] = set()
    for child_s, parent_s in finish_sub_deps:
        if (
            child_s in valid_subs
            and parent_s in valid_subs
            and sub_hidden[child_s]
            and sub_order_map[child_s] > sub_order_map[parent_s]
        ):
            if (
                child_s in codex_sub_rank
                and parent_s in codex_sub_rank
                and codex_sub_rank[child_s] > codex_sub_rank[parent_s]
            ):
                continue
            hidden_exec_edges.add((child_s, parent_s))

    for tid, comp_subs in finish_talk_to_subs.items():
        if len(comp_subs) != 1:
            continue
        parent_s = next(iter(comp_subs))
        if parent_s not in valid_subs:
            continue
        if (talk_bc_comb.get(tid) or "").strip() in _AND_COMBS and parent_s in talk_active_bc.get(
            tid, ()
        ):
            for child_s in talk_fin_bc.get(tid, ()):
                if (
                    child_s != parent_s
                    and sub_hidden[child_s]
                    and sub_order_map[child_s] > sub_order_map[parent_s]
                ):
                    if (
                        child_s in codex_sub_rank
                        and parent_s in codex_sub_rank
                        and codex_sub_rank[child_s] > codex_sub_rank[parent_s]
                    ):
                        continue
                    hidden_exec_edges.add((child_s, parent_s))

    if hidden_exec_edges:
        sub_dag_edges.extend(itertools.pairwise(seen_bsubs))
        sub_dag_edges.extend(sorted(hidden_exec_edges))

    if not sub_dag_edges:
        return sub_order_map

    s_adj: dict[int, set[int]] = {sid: set() for sid in valid_subs}
    min_parent_ord: dict[int, int] = {}
    for src_s, dst_s in sub_dag_edges:
        s_adj[src_s].add(dst_s)
        if (src_s, dst_s) in hidden_exec_edges:
            pord = sub_order_map[dst_s]
            if src_s not in min_parent_ord or pord < min_parent_ord[src_s]:
                min_parent_ord[src_s] = pord

    s_keys: dict[int, tuple[float, int, int, int]] = {}
    for sid in valid_subs:
        if sid in min_parent_ord:
            s_keys[sid] = (min_parent_ord[sid] - 0.5, 0, sub_order_map[sid], sid)
        else:
            s_keys[sid] = (
                float(sub_order_map[sid]),
                1 if sub_hidden[sid] else 0,
                sub_order_map[sid],
                sid,
            )
    ordered_subs = scc_kahn_order(sorted(valid_subs), s_adj, s_keys)
    return {sid: idx for idx, sid in enumerate(ordered_subs)}


def attribute_and_order_quest_conversations(
    subquests: Sequence[dm.RawSubquest],
    conversations: Sequence[QuestConversationInput],
    *,
    finish_cond_conv_map: Mapping[int, Sequence[str]] | None = None,
    subquest_has_desc: Mapping[int, bool] | None = None,
    effective_sub_orders: Mapping[int, int] | None = None,
    codex_sub_seq: Sequence[int] = (),
    quest_talks: Sequence[dm.RawQuestTalkLink] = (),
    story_data: dm.RawStoryQuestData | None = None,
) -> list[AttributedQuestConversation]:
    if not conversations:
        return []
    unique_subquests: list[dm.RawSubquest] = []
    raw_sub_order_map: dict[int, int] = {}
    sub_hidden: dict[int, bool] = {}
    sub_tier_map: dict[int, int] = {}
    for subquest in subquests:
        if subquest.sub_id in raw_sub_order_map:
            continue
        unique_subquests.append(subquest)
        raw_sub_order_map[subquest.sub_id] = subquest.order
        is_hid = subquest.show_type == QUEST_SHOW_HIDDEN
        sub_hidden[subquest.sub_id] = is_hid
        if is_hid:
            sub_tier_map[subquest.sub_id] = 2
        else:
            has_desc = (
                subquest_has_desc.get(subquest.sub_id, False)
                if subquest_has_desc is not None
                else bool(subquest.desc_hash or subquest.step_desc_hash)
            )
            sub_tier_map[subquest.sub_id] = 0 if has_desc else 1
    valid_subs = set(raw_sub_order_map)

    if effective_sub_orders is not None:
        sub_order_map = {
            sid: effective_sub_orders.get(sid, raw_sub_order_map[sid]) for sid in valid_subs
        }
    else:
        inferred_codex_seq: Sequence[int] = codex_sub_seq
        if not inferred_codex_seq:
            codex_ordered = sorted(
                (
                    (conv.codex_order, conv.codex_sub_id)
                    for conv in conversations
                    if conv.codex_sub_id is not None and conv.codex_order is not None
                ),
                key=lambda item: item[0],
            )
            inferred_codex_seq = [sid for _, sid in codex_ordered]
        all_qtalks = quest_talks or tuple(
            link for conv in conversations for link in conv.quest_links
        )
        sub_order_map = compute_effective_subquest_orders(
            unique_subquests,
            codex_sub_seq=inferred_codex_seq,
            quest_talks=all_qtalks,
        )

    conv_by_key = {conv.conv_key: conv for conv in conversations}
    convs_by_talk_id: dict[int, list[str]] = defaultdict(list)
    fg_by_talk_id: dict[int, list[str]] = defaultdict(list)
    for conv in conversations:
        talk_ids = (
            *((conv.talk_id,) if conv.talk_id is not None else ()),
            *conv.alias_talk_ids,
        )
        target_index = fg_by_talk_id if conv.is_narrator else convs_by_talk_id
        for tid in dict.fromkeys(talk_ids):
            target_index[tid].append(conv.conv_key)

    completing_by_sub: dict[int, set[str]] = defaultdict(set)
    completed_by_conv: dict[str, set[int]] = defaultdict(set)
    if finish_cond_conv_map is not None:
        for sub_id, conv_keys in finish_cond_conv_map.items():
            if sub_id in valid_subs:
                for conv_key in conv_keys:
                    if conv_key in conv_by_key and not conv_by_key[conv_key].is_narrator:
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

    def is_and_comb(links: Sequence[dm.RawQuestTalkLink]) -> bool:
        return not links or all(
            (link.begin_cond_comb or "").strip() in _AND_COMBS for link in links
        )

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

    vo_sigs: dict[str, VoiceSignature | None] = {
        conv.conv_key: conv.voice_sig for conv in conversations
    }
    sentinel_vo = detect_sentinel_vo_scenes(vo_sigs.values())

    subquest_of: dict[str, int] = {}
    post_flags: set[str] = set()
    story_order_of: dict[str, tuple[int, int]] = {}

    for conv in conversations:
        if conv.codex_sub_id is not None and conv.codex_sub_id in valid_subs:
            subquest_of[conv.conv_key] = conv.codex_sub_id

    q_story_sub_orders = story_data.fg_sub_orders if story_data is not None else {}
    for conv in conversations:
        ck = conv.conv_key
        if ck in subquest_of or not conv.is_narrator or conv.talk_id is None:
            continue
        if hits := q_story_sub_orders.get(conv.talk_id):
            valid_hits = [(sid, oidx) for sid, oidx in hits if sid in valid_subs]
            if valid_hits:
                s_best, o_best = min(
                    valid_hits,
                    key=lambda pair: (
                        1 if sub_hidden[pair[0]] else 0,
                        sub_order_map[pair[0]],
                        pair[0],
                        pair[1],
                    ),
                )
                subquest_of[ck] = s_best
                story_order_of[ck] = (s_best, o_best)

    for conv in conversations:
        ck = conv.conv_key
        if ck in subquest_of or conv.is_narrator or conv.source_kind == "quest_dialog":
            continue
        if conv.explicit_sub_id is not None and conv.explicit_sub_id in valid_subs:
            subquest_of[ck] = conv.explicit_sub_id
            if conv.is_post_subquest_hint:
                post_flags.add(ck)
        elif completed := completed_by_conv.get(ck):
            comp_subs = set(completed)
            act_bc = mentioned_subs(conv.quest_links, QUEST_STATE_UNFINISHED)
            fin_bc = mentioned_subs(conv.quest_links, QUEST_STATE_FINISHED)
            and_comb = is_and_comb(conv.quest_links)
            if len(comp_subs) > 1 and (inter := comp_subs & act_bc):
                comp_subs = inter
            vis_act = {sid for sid in act_bc if not sub_hidden[sid]}
            if not (comp_subs & act_bc) and vis_act:
                if all(sub_hidden[sid] for sid in comp_subs) and (and_comb or len(vis_act) == 1):
                    subquest_of[ck] = pick_earliest_sub(vis_act)
                    continue
                if (
                    len(vis_act) == 1
                    and and_comb
                    and sub_order_map[next(iter(vis_act))]
                    < min(sub_order_map[sid] for sid in comp_subs)
                ):
                    subquest_of[ck] = next(iter(vis_act))
                    continue
            if len(comp_subs) == 1:
                subquest_of[ck] = next(iter(comp_subs))
            elif fin_bc:
                max_req_ord = max(sub_order_map[sid] for sid in fin_bc)
                after_subs = {sid for sid in comp_subs if sub_order_map[sid] >= max_req_ord}
                subquest_of[ck] = pick_earliest_sub(after_subs or comp_subs)
            else:
                subquest_of[ck] = pick_earliest_sub(comp_subs)
        elif conv.coop_sub_id is not None and conv.coop_sub_id in valid_subs:
            subquest_of[ck] = conv.coop_sub_id

    for conv in conversations:
        ck = conv.conv_key
        if (
            ck not in subquest_of
            and not conv.is_narrator
            and conv.source_kind != "quest_dialog"
            and conv.quest_links
            and (unfinished_subs := mentioned_subs(conv.quest_links, QUEST_STATE_UNFINISHED))
        ):
            subquest_of[ck] = pick_earliest_sub(unfinished_subs)

    parents_of: dict[str, set[str]] = defaultdict(set)
    next_talk_edges: list[tuple[str, str]] = []
    for conv in conversations:
        if conv.is_narrator:
            continue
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
            if conv_key not in subquest_of and not conv.is_narrator:
                parent_subs = {
                    subquest_of[parent_key]
                    for parent_key in parents_of.get(conv_key, ())
                    if parent_key in subquest_of
                }
                if len(parent_subs) == 1:
                    subquest_of[conv_key] = next(iter(parent_subs))
                    changed = True

    for conv in conversations:
        if (
            conv.conv_key not in subquest_of
            and not conv.is_narrator
            and conv.source_kind != "quest_dialog"
            and conv.quest_links
        ):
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

    talk_to_sub: dict[int, int] = {}
    ia_node_to_convs: dict[int, list[str]] = defaultdict(list)
    init_dialog_to_talk: dict[int, int] = {}
    for qt in quest_talks:
        if qt.init_dialog is not None:
            init_dialog_to_talk.setdefault(qt.init_dialog, qt.talk_id)
    for conv in conversations:
        if conv.source_kind == "talk" and not conv.is_narrator:
            for link in conv.quest_links:
                if link.init_dialog is not None:
                    init_dialog_to_talk.setdefault(link.init_dialog, link.talk_id)
            if (sid := subquest_of.get(conv.conv_key)) is not None:
                for tid in (
                    *((conv.talk_id,) if conv.talk_id is not None else ()),
                    *conv.alias_talk_ids,
                ):
                    talk_to_sub.setdefault(tid, sid)
            for ia_nid in conv.ia_qbin_dialog_ids:
                ia_node_to_convs[ia_nid].append(conv.conv_key)

    qdialog_before_edges: list[tuple[str, str]] = []
    for conv in conversations:
        ck = conv.conv_key
        if ck in subquest_of or conv.source_kind != "quest_dialog":
            continue
        matched_s: int | None = None
        for nid in conv.node_ids:
            if ia_targets := ia_node_to_convs.get(nid):
                attr_targets = [(subquest_of[tk], tk) for tk in ia_targets if tk in subquest_of]
                if attr_targets:
                    matched_s, target_k = min(
                        attr_targets,
                        key=lambda pair: (
                            sub_tier_map[pair[0]],
                            sub_order_map[pair[0]],
                            pair[0],
                            pair[1],
                        ),
                    )
                    qdialog_before_edges.append((ck, target_k))
                    break
        if matched_s is None:
            for nid in conv.node_ids:
                if (tid := init_dialog_to_talk.get(nid)) is not None and tid in talk_to_sub:
                    matched_s = talk_to_sub[tid]
                    break
        if matched_s is None:
            for nid in conv.node_ids:
                prefix_id = nid // 100
                if prefix_id in talk_to_sub:
                    matched_s = talk_to_sub[prefix_id]
                    break
                if prefix_id in valid_subs and not sub_hidden[prefix_id]:
                    matched_s = prefix_id
                    break
        if matched_s is not None:
            subquest_of[ck] = matched_s

    anchored_by_code: dict[str, list[tuple[int, dict[str, int], int, int]]] = defaultdict(list)
    for conv in conversations:
        ck = conv.conv_key
        if (
            (sid := subquest_of.get(ck)) is not None
            and (sig := vo_sigs[ck]) is not None
            and (sig.code, sig.dom_scene) not in sentinel_vo
        ):
            anchored_by_code[sig.code].append(
                (sig.dom_scene, sig.speaker_min_lines, sub_order_map[sid], sid)
            )

    def anchor_precedes_on_shared_speaker(
        anchor_spk_min: Mapping[str, int],
        target_spk_min: Mapping[str, int],
    ) -> bool:
        shared = anchor_spk_min.keys() & target_spk_min.keys()
        if not shared:
            return False
        le_cnt = sum(1 for spk in shared if anchor_spk_min[spk] <= target_spk_min[spk])
        return le_cnt > len(shared) - le_cnt

    def pick_same_scene_sub(
        same_sc: Sequence[tuple[int, dict[str, int], int, int]],
        target_spk_min: Mapping[str, int],
    ) -> int:
        if len({a[3] for a in same_sc}) > 1 and target_spk_min:
            le_same = [
                a for a in same_sc if anchor_precedes_on_shared_speaker(a[1], target_spk_min)
            ]
            if le_same:
                return max(le_same, key=lambda a: (a[2], -a[3]))[3]
        return min(same_sc, key=lambda a: (a[2], a[3]))[3]

    coop_cross_quest: set[str] = set()
    for conv in conversations:
        ck = conv.conv_key
        if ck in subquest_of:
            continue
        sig = vo_sigs[ck]
        if sig is None or (sig.code, sig.dom_scene) in sentinel_vo:
            continue
        code, sc = sig.code, sig.dom_scene
        if is_coop_vo(code, sc):
            if sc in valid_subs:
                subquest_of[ck] = sc
            elif same_sc := [a for a in anchored_by_code.get(code, ()) if a[0] == sc]:
                subquest_of[ck] = pick_same_scene_sub(same_sc, sig.speaker_min_lines)
            else:
                coop_cross_quest.add(ck)
        elif anchors := anchored_by_code.get(code):
            if same_sc := [a for a in anchors if a[0] == sc]:
                subquest_of[ck] = pick_same_scene_sub(same_sc, sig.speaker_min_lines)
            else:
                le = [a for a in anchors if a[0] < sc]
                subquest_of[ck] = (
                    max(le, key=lambda a: (a[0], a[2], -a[3]))[3]
                    if le
                    else min(anchors, key=lambda a: (a[0], a[2], a[3]))[3]
                )

    tier15_anch_fgs = [
        (min(c.node_ids), sub_order_map[subquest_of[c.conv_key]], subquest_of[c.conv_key])
        for c in conversations
        if c.is_narrator and c.node_ids and c.conv_key in subquest_of
    ]
    anch_fg_min = min((a[0] for a in tier15_anch_fgs), default=0)
    anch_fg_max = max((a[0] for a in tier15_anch_fgs), default=0)

    for conv in conversations:
        ck = conv.conv_key
        if ck in subquest_of or ck in coop_cross_quest:
            continue
        if not conv.is_narrator:
            if (
                conv.source_kind == "talk"
                and conv.talk_id is not None
                and conv.talk_id in valid_subs
                and conv.node_ids
                and not completed_by_conv.get(ck)
                and not any(link.begin_conds for link in conv.quest_links)
                and all(nid // 100 == conv.talk_id for nid in conv.node_ids)
            ):
                subquest_of[ck] = conv.talk_id
            continue
        if conv.weak_sub_id is not None and conv.weak_sub_id in valid_subs:
            subquest_of[ck] = conv.weak_sub_id
            continue
        if (
            conv.talk_id is not None
            and conv.talk_id in valid_subs
            and conv.node_ids
            and all(nid // 100 == conv.talk_id for nid in conv.node_ids)
        ):
            subquest_of[ck] = conv.talk_id
            continue
        sig = vo_sigs[ck]
        is_sentinel = sig is not None and (sig.code, sig.dom_scene) in sentinel_vo
        if conv.node_ids and (sig is None or is_sentinel):
            my_nid = min(conv.node_ids)
            tid_is_valid_sub = conv.talk_id is not None and conv.talk_id in valid_subs
            if tier15_anch_fgs and (
                not tid_is_valid_sub
                or len(tier15_anch_fgs) >= 2
                or (anch_fg_min <= my_nid <= anch_fg_max)
            ):
                le = [a for a in tier15_anch_fgs if a[0] < my_nid]
                subquest_of[ck] = (
                    max(le, key=lambda a: (a[0], a[1], -a[2]))[2]
                    if le
                    else min(tier15_anch_fgs, key=lambda a: (a[0], a[1], a[2]))[2]
                )
                continue
            if tid_is_valid_sub:
                assert conv.talk_id is not None
                subquest_of[ck] = conv.talk_id

    edge_completers_by_sub = {
        sub_id: (
            conv_keys
            if len(conv_keys) == 1
            else {conv_key for conv_key in conv_keys if subquest_of.get(conv_key) == sub_id}
        )
        for sub_id, conv_keys in completing_by_sub.items()
    }
    codex_pos_of = {
        conv.conv_key: conv.codex_order for conv in conversations if conv.codex_order is not None
    }
    adjacency: dict[str, set[str]] = {conv.conv_key: set() for conv in conversations}

    def can_add_edge(src_key: str, dst_key: str) -> bool:
        if src_key == dst_key:
            return False
        if (
            src_key in codex_pos_of
            and dst_key in codex_pos_of
            and codex_pos_of[src_key] > codex_pos_of[dst_key]
        ):
            return False
        su, sv = subquest_of.get(src_key), subquest_of.get(dst_key)
        if su is None or sv is None:
            return su is None and sv is None
        return (sub_order_map[su], su) <= (sub_order_map[sv], sv)

    def add_edge(src_key: str, dst_key: str) -> None:
        if can_add_edge(src_key, dst_key):
            adjacency[src_key].add(dst_key)

    for src_key, dst_key in next_talk_edges:
        add_edge(src_key, dst_key)
    for src_key, dst_key in qdialog_before_edges:
        add_edge(src_key, dst_key)

    if story_data is not None:
        for fg_a, fg_b in story_data.fg_pair_edges:
            a_keys = fg_by_talk_id.get(fg_a, ())
            b_keys = fg_by_talk_id.get(fg_b, ())
            if len(a_keys) == 1 and len(b_keys) == 1:
                add_edge(a_keys[0], b_keys[0])

    for conv in conversations:
        conv_key = conv.conv_key
        if conv.is_narrator:
            continue
        if conv.quest_links:
            for sub_id in mentioned_subs(conv.quest_links, QUEST_STATE_UNFINISHED):
                completers = edge_completers_by_sub.get(sub_id)
                if not completers or conv_key in completers:
                    continue
                for completer_key in completers:
                    if (
                        subquest_of.get(conv_key) == subquest_of.get(completer_key)
                        and _compare_vo_sigs(vo_sigs[conv_key], vo_sigs[completer_key], sentinel_vo)
                        <= 0
                    ):
                        add_edge(conv_key, completer_key)
            required_finished = _or_sets(
                [
                    evaluate_begin_cond_required_subquests(
                        link.begin_conds,
                        link.begin_cond_comb,
                        target_state=QUEST_STATE_FINISHED,
                        valid_sub_ids=valid_subs,
                    )
                    for link in conv.quest_links
                ]
            )
            for sub_id in required_finished:
                completers = edge_completers_by_sub.get(sub_id)
                if not completers or conv_key in completers:
                    continue
                for completer_key in completers:
                    if (
                        _compare_vo_sigs(vo_sigs[completer_key], vo_sigs[conv_key], sentinel_vo)
                        <= 0
                    ):
                        add_edge(completer_key, conv_key)
        if conv_key in post_flags:
            completers = edge_completers_by_sub.get(subquest_of[conv_key])
            if completers and conv_key not in completers:
                for completer_key in completers:
                    if (
                        _compare_vo_sigs(vo_sigs[completer_key], vo_sigs[conv_key], sentinel_vo)
                        <= 0
                    ):
                        add_edge(completer_key, conv_key)

    by_sub: dict[int | None, list[QuestConversationInput]] = defaultdict(list)
    for conv in conversations:
        by_sub[subquest_of.get(conv.conv_key)].append(conv)

    for members in by_sub.values():
        if len(members) <= 1:
            continue
        for i in range(len(members)):
            a = members[i]
            ka = a.conv_key
            for j in range(i + 1, len(members)):
                b = members[j]
                kb = b.conv_key
                if (
                    ka in codex_pos_of
                    and kb in codex_pos_of
                    and codex_pos_of[ka] != codex_pos_of[kb]
                ):
                    if codex_pos_of[ka] < codex_pos_of[kb]:
                        add_edge(ka, kb)
                    else:
                        add_edge(kb, ka)
                    continue
                if (
                    ka in story_order_of
                    and kb in story_order_of
                    and story_order_of[ka][0] == story_order_of[kb][0]
                ):
                    if story_order_of[ka][1] < story_order_of[kb][1]:
                        add_edge(ka, kb)
                    elif story_order_of[kb][1] < story_order_of[ka][1]:
                        add_edge(kb, ka)
                    continue
                if (
                    a.source_kind == "quest_dialog"
                    and b.source_kind == "talk"
                    and any(init_dialog_to_talk.get(nid) == b.talk_id for nid in a.node_ids)
                ):
                    add_edge(ka, kb)
                    continue
                if (
                    b.source_kind == "quest_dialog"
                    and a.source_kind == "talk"
                    and any(init_dialog_to_talk.get(nid) == a.talk_id for nid in b.node_ids)
                ):
                    add_edge(kb, ka)
                    continue
                vc = _compare_vo_sigs(vo_sigs[ka], vo_sigs[kb], sentinel_vo)
                if vc < 0:
                    add_edge(ka, kb)
                elif vc > 0:
                    add_edge(kb, ka)

    missing_sort_id = _MISSING_SORT_ID

    def sort_key(
        conv_key: str,
    ) -> tuple[int, int, int, int, tuple[int, int], int, int, int, int, str]:
        conv = conv_by_key[conv_key]
        talk_id = conv.talk_id if conv.talk_id is not None else missing_sort_id
        init_dialog = conv.init_dialog_id if conv.init_dialog_id is not None else missing_sort_id
        has_codex = 0 if conv.codex_order is not None else 1
        codex_pos = conv.codex_order if conv.codex_order is not None else (0, 0)
        sig = vo_sigs[conv_key]
        vo_sc = (
            sig.dom_scene
            if sig is not None
            and (sig.code, sig.dom_scene) not in sentinel_vo
            and not is_coop_vo(sig.code, sig.dom_scene)
            else missing_sort_id
        )
        post_flag = int(conv_key in post_flags)
        if (sub_id := subquest_of.get(conv_key)) is None:
            return (1, 0, 0, has_codex, codex_pos, vo_sc, post_flag, talk_id, init_dialog, conv_key)
        return (
            0,
            sub_order_map[sub_id],
            sub_id,
            has_codex,
            codex_pos,
            vo_sc,
            post_flag,
            talk_id,
            init_dialog,
            conv_key,
        )

    sort_keys = {conv.conv_key: sort_key(conv.conv_key) for conv in conversations}
    ordered = scc_kahn_order([conv.conv_key for conv in conversations], adjacency, sort_keys)

    return [
        AttributedQuestConversation(
            conv_key=conv_key,
            subquest_id=subquest_of.get(conv_key),
            is_post_subquest=conv_key in post_flags,
        )
        for conv_key in ordered
    ]


def order_group_conversations(
    conversations: Sequence[GroupConversationInput],
    *,
    vo_sigs: Mapping[str, VoiceSignature | None] | None = None,
) -> list[str]:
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
    if vo_sigs is not None:
        voiced_keys = [
            conv.conv_key for conv in conversations if vo_sigs.get(conv.conv_key) is not None
        ]
        if len(voiced_keys) >= 2:
            sentinel_vo = detect_sentinel_vo_scenes(vo_sigs.get(ck) for ck in voiced_keys)
            adj_sets: dict[str, set[str]] = {
                conv.conv_key: set(seen_edges[conv.conv_key]) for conv in conversations
            }
            by_code: dict[str, list[str]] = defaultdict(list)
            for ck in voiced_keys:
                sig = vo_sigs.get(ck)
                if sig is not None and (sig.code, sig.dom_scene) not in sentinel_vo:
                    by_code[sig.code].append(ck)
            for members in by_code.values():
                if len(members) <= 1:
                    continue
                for i in range(len(members)):
                    ka = members[i]
                    sa = vo_sigs.get(ka)
                    for j in range(i + 1, len(members)):
                        kb = members[j]
                        sb = vo_sigs.get(kb)
                        vc = _compare_vo_sigs(sa, sb, sentinel_vo)
                        if vc < 0 and ka not in seen_edges[kb]:
                            adj_sets[ka].add(kb)
                        elif vc > 0 and kb not in seen_edges[ka]:
                            adj_sets[kb].add(ka)
            return scc_kahn_order([conv.conv_key for conv in conversations], adj_sets, sort_keys)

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
