from __future__ import annotations

import heapq
import itertools
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Protocol, Self

import msgspec

from homodgcat.core import types as ct
from homodgcat.dialogue import models as dm

QUEST_COND_STATE_EQUAL = "QUEST_COND_STATE_EQUAL"
QUEST_CONTENT_COMPLETE_TALK = "QUEST_CONTENT_COMPLETE_TALK"
QUEST_CONTENT_QUEST_STATE_EQUAL = "QUEST_CONTENT_QUEST_STATE_EQUAL"
QUEST_SHOW_HIDDEN = "QUEST_HIDDEN"
TALK_SHOW_FORCE_SELECT = "TALK_SHOW_FORCE_SELECT"
QUEST_STATE_UNFINISHED = "2"
QUEST_STATE_FINISHED = "3"

_VO_SCENE_RE = re.compile(
    r"(?:^|/)vo_([A-Za-z0-9]+)_(\d+)_([A-Za-z0-9]+)_(\d+)[A-Za-z]*(?:_[A-Za-z0-9]+)*\Z",
    re.ASCII | re.IGNORECASE,
)
_COP_CODE_RE = re.compile(r"COP\d+$", re.IGNORECASE)
_AND_COMBS: frozenset[str] = frozenset({"", "LOGIC_NONE", "LOGIC_AND"})
_EMPTY_INT_SET: frozenset[int] = frozenset()
_MISSING_SORT_ID = 1 << 62
_ORIGIN_SORT_PRIORITY: dict[ct.ConversationOriginKind | None, int] = {
    "gift_set": 1,
    "blossom": 2,
    "npc_other": 3,
}


class _Comparable(Protocol):
    def __lt__(self, other: Self, /) -> bool: ...


class _HasId(Protocol):
    @property
    def id(self) -> int: ...


class VoiceSignature(msgspec.Struct, frozen=True, gc=False):
    code: str
    dom_scene: int
    speaker_min_lines: dict[str, int]


class OrderedDialogLine(msgspec.Struct, frozen=True, gc=False):
    node: dm.RawDialogNode
    seq_idx: int
    next_dialog_ids: tuple[int, ...] = ()
    is_choice: bool = False


class OrderedReminderLine(msgspec.Struct, frozen=True, gc=False):
    reminder: dm.RawReminder
    seq_idx: int
    next_reminder_ids: tuple[int, ...] = ()


class QuestConversationInput(msgspec.Struct, frozen=True, gc=False):
    conv_key: str
    source_kind: ct.ConversationSourceKind = "talk"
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


class GroupConversationInput(msgspec.Struct, frozen=True, gc=False):
    conv_key: str
    talk_id: int | None = None
    alias_talk_ids: tuple[int, ...] = ()
    origin_kind: ct.ConversationOriginKind | None = None
    init_dialog_id: int | None = None
    next_talk_ids: tuple[int, ...] = ()


class AttributedQuestConversation(msgspec.Struct, frozen=True, gc=False):
    conv_key: str
    subquest_id: int | None
    is_post_subquest: bool


def parse_vo_source_file(source_file: str) -> tuple[str, int, str, int] | None:
    stem = source_file.rsplit(".", 1)[0] if "." in source_file else source_file
    if "\n" in stem or (m := _VO_SCENE_RE.search(stem)) is None or m.group(1).lower() == "dialog":
        return None
    return (str(m.group(1)), int(m.group(2)), str(m.group(3)).lower(), int(m.group(4)))


def build_voice_signature(source_files: Iterable[str]) -> VoiceSignature | None:
    parsed = [info for sf in source_files if sf and (info := parse_vo_source_file(sf)) is not None]
    if not parsed:
        return None
    cc = Counter(p[0] for p in parsed)
    dom_code = min(cc, key=lambda c: (-cc[c], c))
    filtered = [p for p in parsed if p[0] == dom_code]
    sc = Counter(p[1] for p in filtered)
    dom_scene = min(sc, key=lambda s: (-sc[s], s))
    smin: dict[str, int] = {}
    for _, scene, spk, ln in filtered:
        if scene == dom_scene and (spk not in smin or ln < smin[spk]):
            smin[spk] = ln
    return VoiceSignature(dom_code, dom_scene, smin)


def is_coop_vo(code: str, scene: int) -> bool:
    return bool(_COP_CODE_RE.search(code)) or scene >= 1_000_000


def detect_sentinel_vo_scenes(
    vo_sigs: Iterable[VoiceSignature | None],
) -> frozenset[tuple[str, int]]:
    code_scenes: dict[str, set[int]] = defaultdict(set)
    for sig in vo_sigs:
        if sig is not None and not is_coop_vo(sig.code, sig.dom_scene):
            code_scenes[sig.code].add(sig.dom_scene)
    sentinels: set[tuple[str, int]] = set()
    for code, scenes in code_scenes.items():
        in_sent, prev_sc = False, None
        for sc in sorted(scenes):
            in_sent = in_sent or (sc >= 90 and (prev_sc is None or sc - prev_sc > 15))
            if in_sent:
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
    code, sa, sb = sig_a.code, sig_a.dom_scene, sig_b.dom_scene
    if (code, sa) in sentinel_vo or (code, sb) in sentinel_vo:
        return 0
    if sa != sb:
        return 0 if (is_coop_vo(code, sa) or is_coop_vo(code, sb)) else (-1 if sa < sb else 1)
    if shared := sig_a.speaker_min_lines.keys() & sig_b.speaker_min_lines.keys():
        lt = sum(sig_a.speaker_min_lines[s] < sig_b.speaker_min_lines[s] for s in shared)
        gt = sum(sig_a.speaker_min_lines[s] > sig_b.speaker_min_lines[s] for s in shared)
        return -1 if lt > gt else 1 if gt > lt else 0
    return 0


def _tarjan_scc[T: (int, str)](
    nodes: Sequence[T], adj: Mapping[T, AbstractSet[T]]
) -> list[list[T]]:
    nset, nxt_i = set(nodes), 0
    stack, on_stack = list[T](), set[T]()
    index, low, sccs = dict[T, int](), dict[T, int](), list[list[T]]()

    def push(v: T) -> tuple[T, list[T], int]:
        nonlocal nxt_i
        index[v] = low[v] = nxt_i
        nxt_i += 1
        stack.append(v)
        on_stack.add(v)
        return (v, sorted(nb for nb in adj.get(v, ()) if nb in nset), 0)

    for root in nodes:
        if root in index:
            continue
        cstack = [push(root)]
        while cstack:
            v, nbrs, i = cstack[-1]
            if i < len(nbrs):
                cstack[-1] = (v, nbrs, i + 1)
                if (w := nbrs[i]) not in index:
                    cstack.append(push(w))
                elif w in on_stack:
                    low[v] = min(low[v], index[w])
                continue
            cstack.pop()
            if cstack:
                low[cstack[-1][0]] = min(low[cstack[-1][0]], low[v])
            if low[v] == index[v]:
                comp: list[T] = []
                while True:
                    on_stack.remove(w := stack.pop())
                    comp.append(w)
                    if w == v:
                        break
                sccs.append(comp)
    return sccs


def scc_kahn_order[T: (int, str), K: _Comparable](
    nodes: Sequence[T], adj: Mapping[T, AbstractSet[T]], sort_keys: Mapping[T, K]
) -> list[T]:
    if len(nodes) <= 1:
        return list(nodes)
    if not any(adj.get(n) for n in nodes):
        return sorted(nodes, key=sort_keys.__getitem__)
    sccs = [sorted(c, key=sort_keys.__getitem__) for c in _tarjan_scc(nodes, adj)]
    smin = [sort_keys[m[0]] for m in sccs]
    n2c = {it: i for i, m in enumerate(sccs) for it in m}
    sadj: list[set[int]] = [set() for _ in sccs]
    sind = [0] * len(sccs)
    for src in nodes:
        cu = n2c[src]
        for dst in adj.get(src, ()):
            if (cv := n2c.get(dst)) is not None and cu != cv and cv not in sadj[cu]:
                sadj[cu].add(cv)
                sind[cv] += 1
    heap: list[tuple[K, int]] = [(smin[c], c) for c, d in enumerate(sind) if d == 0]
    heapq.heapify(heap)
    out: list[T] = []
    while heap:
        cid = heapq.heappop(heap)[1]
        out.extend(sccs[cid])
        for nxt in sadj[cid]:
            sind[nxt] -= 1
            if sind[nxt] == 0:
                heapq.heappush(heap, (smin[nxt], nxt))
    assert len(out) == len(nodes)
    return out


def weakly_connected_components[T: (int, str)](
    node_ids: AbstractSet[T], adjacency: Mapping[T, Iterable[T]]
) -> list[list[T]]:
    if len(node_ids) <= 1:
        return [list(node_ids)] if node_ids else []
    und: dict[T, list[T]] = {nid: [] for nid in node_ids}
    for src in node_ids:
        for dst in adjacency.get(src, ()):
            if dst in node_ids and dst != src:
                und[src].append(dst)
                und[dst].append(src)
    visited, comps = set[T](), list[list[T]]()
    for start in sorted(node_ids):
        if start in visited:
            continue
        comp, stack = list[T](), [start]
        visited.add(start)
        while stack:
            comp.append(cur := stack.pop())
            for nb in und[cur]:
                if nb not in visited:
                    visited.add(nb)
                    stack.append(nb)
        comp.sort()
        if len(visited) == len(node_ids) and not comps:
            return [comp]
        comps.append(comp)
    return comps


def encode_dialog_id_list(ids: Sequence[int]) -> str:
    if not ids:
        return ""
    return f"[{ids[0]}]" if len(ids) == 1 else f"[{','.join(map(str, ids))}]"


def _is_explicit_choice(node: dm.RawDialogNode) -> bool:
    return node.talk_show_type == TALK_SHOW_FORCE_SELECT or bool(
        node.option_icon and node.option_icon.strip()
    )


def _index_by_id[T: _HasId](items: Sequence[T]) -> dict[int, T]:
    out: dict[int, T] = {}
    for item in items:
        out.setdefault(item.id, item)
    return out


def _conv_talk_ids(talk_id: int | None, aliases: tuple[int, ...]) -> tuple[int, ...]:
    return tuple(dict.fromkeys((*((talk_id,) if talk_id is not None else ()), *aliases)))


def _direct_adj(node_map: Mapping[int, dm.RawDialogNode]) -> dict[int, tuple[int, ...]]:
    return {
        nid: tuple(dict.fromkeys(x for x in node.next_dialogs if x in node_map and x != nid))
        for nid, node in node_map.items()
    }


def _bridge_empty_graph(
    node_map: Mapping[int, dm.RawDialogNode], nonempty_ids: AbstractSet[int]
) -> tuple[
    dict[int, tuple[int, ...]], dict[int, tuple[int, ...]], dict[int, frozenset[int]], set[int]
]:
    if len(nonempty_ids) == len(node_map):
        return _direct_adj(node_map), {}, {}, set()
    cache: dict[int, tuple[tuple[int, ...], frozenset[int]]] = {}

    def resolve(start: int) -> tuple[tuple[int, ...], frozenset[int]]:
        if (hit := cache.get(start)) is not None:
            return hit
        tgts, chs, seen, stack = dict[int, None](), set[int](), set[int](), [(start, False)]
        while stack:
            cur, inh = stack.pop()
            if cur in nonempty_ids:
                tgts[cur] = None
                if inh:
                    chs.add(cur)
                continue
            if cur in seen or (node := node_map.get(cur)) is None:
                continue
            seen.add(cur)
            hc = inh or _is_explicit_choice(node)
            stack.extend((n, hc) for n in reversed(node.next_dialogs) if n in node_map)
        cache[start] = res = (tuple(tgts), frozenset(chs))
        return res

    has_in = {
        n for nid, nd in node_map.items() for n in nd.next_dialogs if n in node_map and n != nid
    }
    e_tgts: dict[int, tuple[int, ...]] = {}
    e_chs: dict[int, frozenset[int]] = {}
    bridged: set[int] = set()
    adj: dict[int, tuple[int, ...]] = {}
    for nid, node in node_map.items():
        if nid not in nonempty_ids:
            tgts, cids = resolve(nid)
            if tgts:
                e_tgts[nid] = tgts
            if cids:
                e_chs[nid] = cids
                if nid not in has_in:
                    bridged.update(cids)
            continue
        out: dict[int, None] = {}
        for nxt in node.next_dialogs:
            if nxt not in node_map or nxt == nid:
                continue
            if nxt in nonempty_ids:
                out[nxt] = None
            else:
                tgts, cids = resolve(nxt)
                bridged.update(cids - {nid})
                out.update(dict.fromkeys(t for t in tgts if t != nid))
        adj[nid] = tuple(out)
    return adj, e_tgts, e_chs, bridged


def _merge_deferred_dfs_order(
    node_ids: AbstractSet[int],
    adjacency: Mapping[int, tuple[int, ...]],
    preferred_roots: Sequence[int] = (),
) -> list[int]:
    if len(node_ids) <= 1:
        return list(node_ids)
    in_deg = dict.fromkeys(node_ids, 0)
    int_adj: dict[int, list[int]] = {}
    strict_dag = True
    for src in node_ids:
        int_adj[src] = ch = [d for d in adjacency.get(src, ()) if d in node_ids]
        for dst in ch:
            in_deg[dst] += 1
            if dst <= src:
                strict_dag = False
    sids = sorted(node_ids)
    dag_adj, rem_in = int_adj, in_deg
    if not strict_dag:
        color, back = dict.fromkeys(node_ids, 0), set[tuple[int, int]]()
        pin = [r for r in preferred_roots if r in node_ids]
        starts = dict.fromkeys(
            (*(r for r in pin if in_deg[r] == 0), *(n for n in sids if in_deg[n] == 0), *pin, *sids)
        )
        for st in starts:
            if color[st]:
                continue
            color[st], stack = 1, [(st, 0)]
            while stack:
                nid, idx = stack[-1]
                ch = int_adj[nid]
                if idx < len(ch):
                    stack[-1] = (nid, idx + 1)
                    cid = ch[idx]
                    if color[cid] == 1:
                        back.add((nid, cid))
                    elif color[cid] == 0:
                        color[cid] = 1
                        stack.append((cid, 0))
                else:
                    color[nid] = 2
                    stack.pop()
        if back:
            dag_adj = {s: [d for d in ch if (s, d) not in back] for s, ch in int_adj.items()}
            rem_in = dict.fromkeys(node_ids, 0)
            for ch in dag_adj.values():
                for dst in ch:
                    rem_in[dst] += 1
    emitted, order = set[int](), list[int]()
    roots = dict.fromkeys(
        (
            *(r for r in preferred_roots if r in node_ids and rem_in[r] == 0),
            *(n for n in sids if rem_in[n] == 0),
        )
    )
    for root in roots:
        if root in emitted:
            continue
        dfs = [root]
        while dfs:
            if (cur := dfs.pop()) in emitted:
                continue
            emitted.add(cur)
            order.append(cur)
            ready: list[int] = []
            for cid in dag_adj[cur]:
                if cid not in emitted:
                    rem_in[cid] -= 1
                    if rem_in[cid] <= 0:
                        ready.append(cid)
            dfs.extend(reversed(ready))
    assert len(emitted) == len(node_ids)
    return order


def _materialize_lines(
    ordered_ids: Sequence[int],
    node_map: Mapping[int, dm.RawDialogNode],
    adj: Mapping[int, tuple[int, ...]],
    bridged: AbstractSet[int],
    multi: AbstractSet[int],
) -> list[OrderedDialogLine]:
    out: list[OrderedDialogLine] = []
    for i, nid in enumerate(ordered_ids):
        nd = node_map[nid]
        is_c = (
            _is_explicit_choice(nd)
            or nid in bridged
            or (nd.talk_role_type == ct.TALK_ROLE_PLAYER and nid in multi)
        )
        out.append(OrderedDialogLine(nd, i, adj.get(nid, ()), is_c))
    return out


def _multi_targets(present: AbstractSet[int], adj: Mapping[int, tuple[int, ...]]) -> set[int]:
    return {t for nid in present if len(ch := adj.get(nid, ())) > 1 for t in ch}


def _flatten_interaction_order(
    ia: dm.RawInterActionInfo,
    adj: Mapping[int, tuple[int, ...]],
    node_map: Mapping[int, dm.RawDialogNode],
) -> list[int]:
    ordered, seen = list[int](), set[int]()
    for grp in ia.groups:
        is_sel: dict[int, bool] = {}
        for did, sel in grp:
            is_sel.setdefault(did, sel)
        gids = list(is_sel)
        if len(gids) > 1:
            gset, g_adj = is_sel.keys(), dict[int, set[int]]()
            for did in gids:
                rn = node_map[did].next_dialogs if did in node_map else ()
                if edges := {n for n in (*adj.get(did, ()), *rn) if n in gset and n != did}:
                    g_adj[did] = edges
            if g_adj:
                gids = scc_kahn_order(
                    gids, g_adj, {d: (int(is_sel[d]), i) for i, d in enumerate(gids)}
                )
            elif any(is_sel.values()):
                gids.sort(key=is_sel.__getitem__)
        for did in gids:
            if did not in seen:
                seen.add(did)
                ordered.append(did)
    return ordered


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
    node_map = _index_by_id(nodes)
    if not (present := node_map.keys() & nonempty_node_ids):
        return []
    if len(node_map) == 1:
        only = next(iter(node_map.values()))
        return [OrderedDialogLine(only, 0, (), _is_explicit_choice(only))]
    adj, e_tgts, e_chs, bridged = _bridge_empty_graph(node_map, present)
    pref: list[int] = []
    if init_dialog_id is not None:
        pref.extend(
            (init_dialog_id,) if init_dialog_id in present else e_tgts.get(init_dialog_id, ())
        )
        bridged.update(e_chs.get(init_dialog_id, ()))

    eff_pref: Sequence[int] = preferred_order
    if interaction_info is not None and interaction_info.groups:
        ia_ord = _flatten_interaction_order(interaction_info, adj, node_map)
        if not interaction_info.has_branch:
            ia_in = [d for d in ia_ord if d in present]
            if len(ia_in) == len(present) and not any(
                len(adj.get(n, ())) > 1 or _is_explicit_choice(node_map[n]) or n in bridged
                for n in present
            ):
                return _materialize_lines(ia_in, node_map, adj, bridged, _EMPTY_INT_SET)
        eff_pref = ia_ord

    in_rank, ia_rank = {nid: i for i, nid in enumerate(node_map)}, dict[int, int]()
    for did in eff_pref:
        for tid in (did,) if did in present else e_tgts.get(did, ()):
            ia_rank.setdefault(tid, len(ia_rank))

    ord_adj = adj
    if pref and ia_rank and (itgts := {p for p in pref if p in ia_rank}):
        ord_adj = {
            s: dsts
            if s not in ia_rank
            else tuple(d for d in dsts if not (d in itgts and ia_rank[d] < ia_rank[s]))
            for s, dsts in adj.items()
        }

    comps = weakly_connected_components(present, ord_adj)
    if len(comps) > 1:
        comps.sort(
            key=lambda c: (
                int(not (ia_rank and pref and any(p not in ia_rank and p in c for p in pref))),
                int(not (hits := [ia_rank[n] for n in c if n in ia_rank])),
                min(hits, default=0),
                min(in_rank[n] for n in c),
                c[0],
            )
        )
    ordered_ids: list[int] = []
    for comp in comps:
        cset = present if len(comps) == 1 else set(comp)
        ia_in = sorted((n for n in comp if n in ia_rank), key=lambda n: (ia_rank[n], in_rank[n], n))
        cpref = list(
            dict.fromkeys(
                (
                    *ia_in,
                    *(n for n in pref if n in cset),
                    *sorted(comp, key=lambda n: (in_rank[n], n)),
                )
            )
        )
        ordered_ids.extend(_merge_deferred_dfs_order(cset, ord_adj, cpref))
    return _materialize_lines(ordered_ids, node_map, adj, bridged, _multi_targets(present, adj))


def partition_dialog_components(
    nodes: Sequence[dm.RawDialogNode], nonempty_node_ids: AbstractSet[int]
) -> list[tuple[tuple[dm.RawDialogNode, ...], frozenset[int]]]:
    node_map = _index_by_id(nodes)
    if not (present := node_map.keys() & nonempty_node_ids):
        return []
    parts = [
        (min(c_ne), tuple(node_map[n] for n in comp), c_ne)
        for comp in weakly_connected_components(node_map.keys(), _direct_adj(node_map))
        if (c_ne := frozenset(n for n in comp if n in present))
    ]
    parts.sort(key=lambda item: item[0])
    return [(cn, cne) for _, cn, cne in parts]


def split_global_dialog_components(
    nodes: Sequence[dm.RawDialogNode], nonempty_node_ids: AbstractSet[int]
) -> list[list[OrderedDialogLine]]:
    node_map = _index_by_id(nodes)
    if not (present := node_map.keys() & nonempty_node_ids):
        return []
    adj, _, _, bridged = _bridge_empty_graph(node_map, present)
    multi = _multi_targets(present, adj)
    return [
        _materialize_lines(_merge_deferred_dfs_order(set(c), adj), node_map, adj, bridged, multi)
        for c in weakly_connected_components(present, adj)
    ]


def split_reminder_components(
    reminders: Sequence[dm.RawReminder], nonempty_reminder_ids: AbstractSet[int]
) -> list[list[OrderedReminderLine]]:
    rmap = _index_by_id(reminders)
    if not (present := rmap.keys() & nonempty_reminder_ids):
        return []

    def res_next(rid: int) -> tuple[int, ...]:
        cur, seen = rmap[rid].next_reminder_id, {rid}
        while cur is not None and cur not in seen and cur in rmap:
            if cur in present:
                return (cur,)
            seen.add(cur)
            cur = rmap[cur].next_reminder_id
        return ()

    adj = {rid: res_next(rid) for rid in present}
    return [
        [
            OrderedReminderLine(rmap[r], i, adj[r])
            for i, r in enumerate(_merge_deferred_dfs_order(set(c), adj))
        ]
        for c in weakly_connected_components(present, adj)
    ]


def _cond_subquest_id(
    cond: dm.RawBeginCond, target_state: str, valid_subs: AbstractSet[int] | None
) -> int | None:
    if (
        cond.type != QUEST_COND_STATE_EQUAL
        or len(cond.param) < 2
        or cond.param[1].strip() != target_state
        or not ct.is_ascii_int(rs := cond.param[0].strip(), allow_negative=True)
    ):
        return None
    sid = int(rs)
    return None if valid_subs is not None and sid not in valid_subs else sid


def extract_mentioned_subquests(
    links: Iterable[dm.RawQuestTalkLink], state: str, valid_subs: AbstractSet[int] | None = None
) -> set[int]:
    return {
        sid
        for lk in links
        if (lk.begin_cond_comb or "").strip() != "LOGIC_NOT"
        for c in lk.begin_conds
        if (sid := _cond_subquest_id(c, state, valid_subs)) is not None
    }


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
        frozenset((s,))
        if (s := _cond_subquest_id(c, target_state, valid_sub_ids)) is not None
        else _EMPTY_INT_SET
        for c in begin_conds
    ]
    comb = (begin_cond_comb or "LOGIC_NONE").strip()
    if comb in ("LOGIC_NONE", "LOGIC_AND"):
        return _and_sets(terms)
    if comb == "LOGIC_NOT":
        return _EMPTY_INT_SET
    if comb in ("LOGIC_A_AND_ETCOR", "LOGIC_A_AND_B_AND_ETCOR"):
        k = 1 if comb == "LOGIC_A_AND_ETCOR" else 2
        return _and_sets(terms if len(terms) <= k else (*terms[:k], _or_sets(terms[k:])))
    if comb == "LOGIC_A_AND_B_OR_ETCAND":
        return (
            _and_sets(terms)
            if len(terms) <= 2
            else _or_sets((_and_sets(terms[:2]), _and_sets(terms[2:])))
        )
    if comb in ("LOGIC_A_OR_ETCAND", "LOGIC_A_OR_B_OR_ETCAND"):
        k = 1 if comb == "LOGIC_A_OR_ETCAND" else 2
        return _or_sets(terms if len(terms) <= k else (*terms[:k], _and_sets(terms[k:])))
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
    mset = set(members)
    bid, eid = (
        b if q and (b := q // 100) in mset else None
        for q in (chapter.begin_quest_id, chapter.end_quest_id)
    )
    if bid is not None and bid == eid:
        bid = eid = None
    codex_in = {q: codex_order[q] for q in members if codex_order is not None and q in codex_order}
    adj: dict[int, set[int]] = {q: set() for q in members}
    in_deg = dict.fromkeys(members, 0)

    def add_e(u: int, v: int) -> None:
        if u != v and v not in adj[u]:
            adj[u].add(v)
            in_deg[v] += 1

    for u, v in itertools.pairwise(sorted(codex_in, key=lambda q: (codex_in[q], q))):
        add_e(u, v)
    pre_e: set[tuple[int, int]] = set()
    if pre_quests:
        for dst in members:
            for src in pre_quests.get(dst, ()):
                if src in mset and src != dst and not (src in codex_in and dst in codex_in):
                    pre_e.add((src, dst))
                    add_e(src, dst)
    if suggest_track:
        raw_e = {(s, d) for s in members for d in suggest_track.get(s, ()) if d in mset and d != s}
        for s, d in sorted(raw_e):
            if (
                (d, s) not in raw_e
                and (d, s) not in pre_e
                and not (s in codex_in and d in codex_in)
            ):
                add_e(s, d)
    pin_b, pin_e = bid is not None and in_deg[bid] == 0, eid is not None and not adj[eid]
    skeys = {
        q: (
            int(pin_e and q == eid),
            int(not (pin_b and q == bid)),
            int(q not in codex_in),
            codex_in.get(q, 0),
            int(hidden_quests is not None and q in hidden_quests),
            q,
        )
        for q in members
    }
    return scc_kahn_order(members, adj, skeys)


def compute_effective_subquest_orders(
    subquests: Sequence[dm.RawSubquest],
    *,
    codex_sub_seq: Sequence[int] = (),
    quest_talks: Sequence[dm.RawQuestTalkLink] = (),
) -> dict[int, int]:
    sub_ord, sub_hid = dict[int, int](), dict[int, bool]()
    fin_talk: dict[int, set[int]] = defaultdict(set)
    fin_deps: list[tuple[int, int]] = []
    for sub in subquests:
        if (sid := sub.sub_id) in sub_ord:
            continue
        sub_ord[sid], sub_hid[sid] = sub.order, sub.show_type == QUEST_SHOW_HIDDEN
        for fc in sub.finish_conds:
            if fc.type == QUEST_CONTENT_COMPLETE_TALK and fc.param:
                fin_talk[fc.param[0]].add(sid)
            elif (
                fc.type == QUEST_CONTENT_QUEST_STATE_EQUAL
                and len(fc.param) >= 2
                and fc.param[1] == 3
                and fc.param[0] != sid
            ):
                fin_deps.append((fc.param[0], sid))
    if len(sub_ord) <= 1:
        return sub_ord
    valid = sub_ord.keys()
    t_act, t_fin, t_comb = (
        defaultdict[int, set[int]](set),
        defaultdict[int, set[int]](set),
        dict[int, str | None](),
    )
    for qt in quest_talks:
        t_comb.setdefault(qt.talk_id, qt.begin_cond_comb)
        if act := extract_mentioned_subquests((qt,), QUEST_STATE_UNFINISHED, valid):
            t_act[qt.talk_id].update(act)
        if fin := extract_mentioned_subquests((qt,), QUEST_STATE_FINISHED, valid):
            t_fin[qt.talk_id].update(fin)
    bsubs = list(dict.fromkeys(bs for bs in codex_sub_seq if bs in valid))
    crank = {bs: i for i, bs in enumerate(bsubs)}
    dag_e = (
        list(itertools.pairwise(bsubs))
        if any(sub_ord[a] > sub_ord[b] for a, b in itertools.pairwise(bsubs))
        else []
    )
    hid_e: set[tuple[int, int]] = set()

    def add_hid(ch: int, pa: int) -> None:
        if (
            ch != pa
            and ch in valid
            and pa in valid
            and sub_hid[ch]
            and sub_ord[ch] > sub_ord[pa]
            and not (ch in crank and pa in crank and crank[ch] > crank[pa])
        ):
            hid_e.add((ch, pa))

    for ch, pa in fin_deps:
        add_hid(ch, pa)
    for tid, csubs in fin_talk.items():
        if (
            len(csubs) == 1
            and (pa := next(iter(csubs))) in valid
            and (t_comb.get(tid) or "").strip() in _AND_COMBS
            and pa in t_act.get(tid, ())
        ):
            for ch in t_fin.get(tid, ()):
                add_hid(ch, pa)
    if hid_e:
        dag_e.extend((*itertools.pairwise(bsubs), *sorted(hid_e)))
    if not dag_e:
        return sub_ord
    s_adj: dict[int, set[int]] = {s: set() for s in valid}
    min_pa: dict[int, int] = {}
    for src, dst in dag_e:
        s_adj[src].add(dst)
        if (src, dst) in hid_e:
            min_pa[src] = min(min_pa.get(src, sub_ord[dst]), sub_ord[dst])
    s_keys = {
        s: (min_pa[s] - 0.5, 0, sub_ord[s], s)
        if s in min_pa
        else (float(sub_ord[s]), int(sub_hid[s]), sub_ord[s], s)
        for s in valid
    }
    return {s: i for i, s in enumerate(scc_kahn_order(sorted(valid), s_adj, s_keys))}


def _nearest_anchor(
    anchors: Sequence[tuple[int, int, int] | tuple[int, int, int, dict[str, int]]], target: int
) -> int:
    if le := [a for a in anchors if a[0] < target]:
        return max(le, key=lambda a: (a[0], a[1], -a[2]))[2]
    return min(anchors, key=lambda a: (a[0], a[1], a[2]))[2]


def _talk_id_prefix_sub(conv: QuestConversationInput, valid_subs: AbstractSet[int]) -> int | None:
    tid = conv.talk_id
    return (
        tid
        if tid is not None
        and tid in valid_subs
        and conv.node_ids
        and all(nid // 100 == tid for nid in conv.node_ids)
        else None
    )


def _pick_same_scene_sub(
    same_sc: Sequence[tuple[int, int, int, dict[str, int]]], target_smin: Mapping[str, int]
) -> int:
    if len({a[2] for a in same_sc}) > 1 and target_smin:
        le_s = [
            a
            for a in same_sc
            if (sh := a[3].keys() & target_smin.keys())
            and 2 * sum(a[3][s] <= target_smin[s] for s in sh) > len(sh)
        ]
        if le_s:
            return max(le_s, key=lambda a: (a[1], -a[2]))[2]
    return min(same_sc, key=lambda a: (a[1], a[2]))[2]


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
    unique_subs, raw_ord, tier = list[dm.RawSubquest](), dict[int, int](), dict[int, int]()
    for sub in subquests:
        if (sid := sub.sub_id) in raw_ord:
            continue
        unique_subs.append(sub)
        raw_ord[sid] = sub.order
        has_d = (
            subquest_has_desc.get(sid, False)
            if subquest_has_desc is not None
            else bool(sub.desc_hash or sub.step_desc_hash)
        )
        tier[sid] = 2 if sub.show_type == QUEST_SHOW_HIDDEN else (0 if has_d else 1)
    valid = raw_ord.keys()

    if effective_sub_orders is not None:
        sub_ord = {s: effective_sub_orders.get(s, raw_ord[s]) for s in valid}
    else:
        cpairs = sorted(
            (c.codex_order, c.codex_sub_id)
            for c in conversations
            if c.codex_sub_id is not None and c.codex_order is not None
        )
        sub_ord = compute_effective_subquest_orders(
            unique_subs,
            codex_sub_seq=codex_sub_seq or [s for _, s in cpairs],
            quest_talks=quest_talks or tuple(ln for c in conversations for ln in c.quest_links),
        )

    conv_by_key = {c.conv_key: c for c in conversations}
    convs_by_tid: dict[int, list[str]] = defaultdict(list)
    fg_by_tid: dict[int, list[str]] = defaultdict(list)
    for c in conversations:
        dst_m = fg_by_tid if c.is_narrator else convs_by_tid
        for tid in _conv_talk_ids(c.talk_id, c.alias_talk_ids):
            dst_m[tid].append(c.conv_key)

    comp_by_sub, comp_by_conv = defaultdict[int, set[str]](set), defaultdict[str, set[int]](set)
    if finish_cond_conv_map is not None:
        for sid, cks in finish_cond_conv_map.items():
            if sid in valid:
                for ck in cks:
                    if ck in conv_by_key and not conv_by_key[ck].is_narrator:
                        comp_by_sub[sid].add(ck)
                        comp_by_conv[ck].add(sid)
    else:
        for sub in unique_subs:
            for fc in sub.finish_conds:
                if (
                    fc.type == QUEST_CONTENT_COMPLETE_TALK
                    and fc.param
                    and len(m := convs_by_tid.get(fc.param[0], ())) == 1
                ):
                    comp_by_sub[sub.sub_id].add(m[0])
                    comp_by_conv[m[0]].add(sub.sub_id)

    unf_by_conv = {
        c.conv_key: subs
        for c in conversations
        if not c.is_narrator
        and c.quest_links
        and (subs := extract_mentioned_subquests(c.quest_links, QUEST_STATE_UNFINISHED, valid))
    }
    vo_sigs = {c.conv_key: c.voice_sig for c in conversations}
    sentinel_vo = detect_sentinel_vo_scenes(vo_sigs.values())
    valid_vo = {
        ck: s
        for ck, s in vo_sigs.items()
        if s is not None and (s.code, s.dom_scene) not in sentinel_vo
    }
    sub_of = {
        c.conv_key: c.codex_sub_id
        for c in conversations
        if c.codex_sub_id is not None and c.codex_sub_id in valid
    }
    post_flags, story_ord = set[str](), dict[str, tuple[int, int]]()

    def pick_early(sids: AbstractSet[int]) -> int:
        return min(sids, key=lambda s: (tier[s], sub_ord[s], s))

    def pick_late(sids: AbstractSet[int]) -> int:
        return min(sids, key=lambda s: (-sub_ord[s], tier[s], s))

    def req_fin(ln: dm.RawQuestTalkLink) -> frozenset[int]:
        return evaluate_begin_cond_required_subquests(
            ln.begin_conds,
            ln.begin_cond_comb,
            target_state=QUEST_STATE_FINISHED,
            valid_sub_ids=valid,
        )

    if story_data is not None and story_data.fg_sub_orders:
        for c in conversations:
            if (
                c.conv_key not in sub_of
                and c.is_narrator
                and c.talk_id is not None
                and (
                    hits := [
                        (s, o) for s, o in story_data.fg_sub_orders.get(c.talk_id, ()) if s in valid
                    ]
                )
            ):
                best = min(hits, key=lambda p: (int(tier[p[0]] == 2), sub_ord[p[0]], p[0], p[1]))
                sub_of[c.conv_key], story_ord[c.conv_key] = best[0], best

    for c in conversations:
        ck = c.conv_key
        if ck in sub_of or c.is_narrator or c.source_kind == "quest_dialog":
            continue
        if c.explicit_sub_id is not None and c.explicit_sub_id in valid:
            sub_of[ck] = c.explicit_sub_id
            if c.is_post_subquest_hint:
                post_flags.add(ck)
        elif completed := comp_by_conv.get(ck):
            act_bc = unf_by_conv.get(ck, _EMPTY_INT_SET)
            csubs = (
                (completed & act_bc) if len(completed) > 1 and (completed & act_bc) else completed
            )
            and_c = all((ln.begin_cond_comb or "").strip() in _AND_COMBS for ln in c.quest_links)
            vis_act = {s for s in act_bc if tier[s] < 2}
            one_vis = len(vis_act) == 1
            if (
                vis_act
                and not (csubs & act_bc)
                and (
                    (all(tier[s] == 2 for s in csubs) and (and_c or one_vis))
                    or (
                        one_vis
                        and and_c
                        and sub_ord[next(iter(vis_act))] < min(sub_ord[s] for s in csubs)
                    )
                )
            ):
                sub_of[ck] = pick_early(vis_act)
            elif len(csubs) == 1:
                sub_of[ck] = next(iter(csubs))
            elif fin_bc := extract_mentioned_subquests(c.quest_links, QUEST_STATE_FINISHED, valid):
                mreq = max(sub_ord[s] for s in fin_bc)
                sub_of[ck] = pick_early({s for s in csubs if sub_ord[s] >= mreq} or csubs)
            else:
                sub_of[ck] = pick_early(csubs)
        elif c.coop_sub_id is not None and c.coop_sub_id in valid:
            sub_of[ck] = c.coop_sub_id
        elif unf := unf_by_conv.get(ck):
            sub_of[ck] = pick_early(unf)

    parents_of, nt_edges = defaultdict[str, set[str]](set), list[tuple[str, str]]()
    for c in conversations:
        if c.is_narrator:
            continue
        ck = c.conv_key
        for is_lk, ntids in (
            (True, [t for ln in c.quest_links for t in ln.next_talks]),
            (False, c.next_talk_ids),
        ):
            for ntid in ntids:
                ms = convs_by_tid.get(ntid, ())
                if is_lk:
                    for ch in ms:
                        if ch != ck:
                            parents_of[ch].add(ck)
                if len(ms) == 1 and ms[0] != ck:
                    nt_edges.append((ck, ms[0]))

    changed = True
    while changed:
        changed = False
        for c in conversations:
            ck = c.conv_key
            if (
                ck not in sub_of
                and not c.is_narrator
                and len(ps := {sub_of[p] for p in parents_of.get(ck, ()) if p in sub_of}) == 1
            ):
                sub_of[ck], changed = next(iter(ps)), True

    for c in conversations:
        ck = c.conv_key
        if ck in sub_of or c.is_narrator or c.source_kind == "quest_dialog" or not c.quest_links:
            continue
        if cands := {
            pick_late(req) if (req := req_fin(ln)) else pick_early(fin)
            for ln in c.quest_links
            if (fin := extract_mentioned_subquests((ln,), QUEST_STATE_FINISHED, valid))
        }:
            sub_of[ck] = pick_early(cands)
            post_flags.add(ck)

    init_to_talk = {
        ln.init_dialog: ln.talk_id for ln in reversed(quest_talks) if ln.init_dialog is not None
    }
    talk_to_sub, ia_to_convs = dict[int, int](), defaultdict[int, list[str]](list)
    for c in conversations:
        if c.source_kind != "talk" or c.is_narrator:
            continue
        for ln in c.quest_links:
            if ln.init_dialog is not None:
                init_to_talk.setdefault(ln.init_dialog, ln.talk_id)
        if (sid := sub_of.get(c.conv_key)) is not None:
            for tid in _conv_talk_ids(c.talk_id, c.alias_talk_ids):
                talk_to_sub.setdefault(tid, sid)
        for ia_nid in c.ia_qbin_dialog_ids:
            ia_to_convs[ia_nid].append(c.conv_key)

    qd_before: list[tuple[str, str]] = []
    for c in conversations:
        ck = c.conv_key
        if ck in sub_of or c.source_kind != "quest_dialog":
            continue
        for nid in c.node_ids:
            if attr_t := [(sub_of[tk], tk) for tk in ia_to_convs.get(nid, ()) if tk in sub_of]:
                ms, tk = min(attr_t, key=lambda p: (tier[p[0]], sub_ord[p[0]], p[0], p[1]))
                sub_of[ck] = ms
                qd_before.append((ck, tk))
                break
        else:
            m = next(
                (talk_to_sub[t] for n in c.node_ids if (t := init_to_talk.get(n)) in talk_to_sub),
                None,
            )
            if m is None:
                m = next(
                    (
                        talk_to_sub.get(p, p)
                        for n in c.node_ids
                        if (p := n // 100) in talk_to_sub or (p in valid and tier[p] < 2)
                    ),
                    None,
                )
            if m is not None:
                sub_of[ck] = m

    anch_by_code: dict[str, list[tuple[int, int, int, dict[str, int]]]] = defaultdict(list)
    for ck, sig in valid_vo.items():
        if (sid := sub_of.get(ck)) is not None:
            anch_by_code[sig.code].append((sig.dom_scene, sub_ord[sid], sid, sig.speaker_min_lines))

    coop_cross: set[str] = set()
    for c in conversations:
        ck = c.conv_key
        if ck in sub_of or (sig := valid_vo.get(ck)) is None:
            continue
        code, sc = sig.code, sig.dom_scene
        anchs = anch_by_code.get(code, ())
        same_sc = [a for a in anchs if a[0] == sc]
        if is_coop_vo(code, sc):
            if sc in valid:
                sub_of[ck] = sc
            elif same_sc:
                sub_of[ck] = _pick_same_scene_sub(same_sc, sig.speaker_min_lines)
            else:
                coop_cross.add(ck)
        elif same_sc:
            sub_of[ck] = _pick_same_scene_sub(same_sc, sig.speaker_min_lines)
        elif anchs:
            sub_of[ck] = _nearest_anchor(anchs, sc)

    tier15 = [
        (min(c.node_ids), sub_ord[sub_of[c.conv_key]], sub_of[c.conv_key])
        for c in conversations
        if c.is_narrator and c.node_ids and c.conv_key in sub_of
    ]
    a_min, a_max = min((a[0] for a in tier15), default=0), max((a[0] for a in tier15), default=0)
    for c in conversations:
        ck = c.conv_key
        if ck in sub_of or ck in coop_cross:
            continue
        if not c.is_narrator:
            if (
                c.source_kind == "talk"
                and (psub := _talk_id_prefix_sub(c, valid)) is not None
                and not comp_by_conv.get(ck)
                and not any(ln.begin_conds for ln in c.quest_links)
            ):
                sub_of[ck] = psub
        elif c.weak_sub_id is not None and c.weak_sub_id in valid:
            sub_of[ck] = c.weak_sub_id
        elif (psub := _talk_id_prefix_sub(c, valid)) is not None:
            sub_of[ck] = psub
        elif c.node_ids and ck not in valid_vo:
            my_nid, tid_ok = min(c.node_ids), c.talk_id is not None and c.talk_id in valid
            if tier15 and (not tid_ok or len(tier15) >= 2 or a_min <= my_nid <= a_max):
                sub_of[ck] = _nearest_anchor(tier15, my_nid)
            elif tid_ok and c.talk_id is not None:
                sub_of[ck] = c.talk_id

    edge_comp = {
        sid: ks if len(ks) == 1 else {ck for ck in ks if sub_of.get(ck) == sid}
        for sid, ks in comp_by_sub.items()
    }
    codex_pos = {c.conv_key: c.codex_order for c in conversations if c.codex_order is not None}
    adjacency: dict[str, set[str]] = {c.conv_key: set() for c in conversations}

    def add_e(u: str, v: str) -> None:
        if u == v or (u in codex_pos and v in codex_pos and codex_pos[u] > codex_pos[v]):
            return
        su, sv = sub_of.get(u), sub_of.get(v)
        if (su is None and sv is None) or (
            su is not None and sv is not None and (sub_ord[su], su) <= (sub_ord[sv], sv)
        ):
            adjacency[u].add(v)

    for u, v in (*nt_edges, *qd_before):
        add_e(u, v)
    if story_data is not None:
        for fa, fb in story_data.fg_pair_edges:
            if len(ak := fg_by_tid.get(fa, ())) == 1 and len(bk := fg_by_tid.get(fb, ())) == 1:
                add_e(ak[0], bk[0])

    def add_comp_e(ck: str, sids: Iterable[int], *, before: bool) -> None:
        for sid in sids:
            if not (comps := edge_comp.get(sid)) or ck in comps:
                continue
            for comp_k in comps:
                u, v = (ck, comp_k) if before else (comp_k, ck)
                if (not before or sub_of.get(u) == sub_of.get(v)) and _compare_vo_sigs(
                    vo_sigs[u], vo_sigs[v], sentinel_vo
                ) <= 0:
                    add_e(u, v)

    for c in conversations:
        ck = c.conv_key
        if c.is_narrator:
            continue
        if c.quest_links:
            if unf := unf_by_conv.get(ck):
                add_comp_e(ck, unf, before=True)
            add_comp_e(ck, _or_sets([req_fin(ln) for ln in c.quest_links]), before=False)
        if ck in post_flags:
            add_comp_e(ck, (sub_of[ck],), before=False)

    def orient(a: QuestConversationInput, b: QuestConversationInput) -> int:
        ka, kb = a.conv_key, b.conv_key
        if (
            (pa := codex_pos.get(ka)) is not None
            and (pb := codex_pos.get(kb)) is not None
            and pa != pb
        ):
            return -1 if pa < pb else 1
        if (
            (sa := story_ord.get(ka)) is not None
            and (sb := story_ord.get(kb)) is not None
            and sa[0] == sb[0]
        ):
            return -1 if sa[1] < sb[1] else 1 if sb[1] < sa[1] else 0
        for sign, qd, tk in ((-1, a, b), (1, b, a)):
            if (
                qd.source_kind == "quest_dialog"
                and tk.source_kind == "talk"
                and any(init_to_talk.get(n) == tk.talk_id for n in qd.node_ids)
            ):
                return sign
        return _compare_vo_sigs(vo_sigs[ka], vo_sigs[kb], sentinel_vo)

    by_sub: dict[int | None, list[QuestConversationInput]] = defaultdict(list)
    for c in conversations:
        by_sub[sub_of.get(c.conv_key)].append(c)
    for members in by_sub.values():
        for i, a in enumerate(members):
            for b in members[i + 1 :]:
                if d := orient(a, b):
                    add_e(*(a.conv_key, b.conv_key) if d < 0 else (b.conv_key, a.conv_key))

    skeys: dict[str, tuple[int, int, int, int, tuple[int, int], int, int, int, int, str]] = {}
    for c in conversations:
        ck, sid, sig = c.conv_key, sub_of.get(c.conv_key), valid_vo.get(c.conv_key)
        vsc = sig.dom_scene if sig and not is_coop_vo(sig.code, sig.dom_scene) else _MISSING_SORT_ID
        s_t = (1, 0, 0) if sid is None else (0, sub_ord[sid], sid)
        tid = c.talk_id if c.talk_id is not None else _MISSING_SORT_ID
        iid = c.init_dialog_id if c.init_dialog_id is not None else _MISSING_SORT_ID
        skeys[ck] = (
            *s_t,
            int(c.codex_order is None),
            c.codex_order or (0, 0),
            vsc,
            int(ck in post_flags),
            tid,
            iid,
            ck,
        )

    ordered = scc_kahn_order([c.conv_key for c in conversations], adjacency, skeys)
    return [AttributedQuestConversation(ck, sub_of.get(ck), ck in post_flags) for ck in ordered]


def order_group_conversations(
    conversations: Sequence[GroupConversationInput],
    *,
    vo_sigs: Mapping[str, VoiceSignature | None] | None = None,
) -> list[str]:
    if not conversations:
        return []
    keys = list(dict.fromkeys(c.conv_key for c in conversations))
    convs_by_tid: dict[int, list[str]] = defaultdict(list)
    for c in conversations:
        for tid in _conv_talk_ids(c.talk_id, c.alias_talk_ids):
            convs_by_tid[tid].append(c.conv_key)
    adj: dict[str, dict[str, None]] = {ck: {} for ck in keys}
    in_deg = dict.fromkeys(keys, 0)
    for c in conversations:
        for ntid in c.next_talk_ids:
            for dst in convs_by_tid.get(ntid, ()):
                if dst != c.conv_key and dst not in adj[c.conv_key]:
                    adj[c.conv_key][dst] = None
                    in_deg[dst] += 1
    skeys = {
        c.conv_key: (
            _ORIGIN_SORT_PRIORITY.get(c.origin_kind, 0),
            c.talk_id if c.talk_id is not None else _MISSING_SORT_ID,
            c.init_dialog_id if c.init_dialog_id is not None else _MISSING_SORT_ID,
            c.conv_key,
        )
        for c in conversations
    }
    if (
        vo_sigs is not None
        and len(vkeys := [ck for ck in keys if vo_sigs.get(ck) is not None]) >= 2
    ):
        sent_vo = detect_sentinel_vo_scenes(vo_sigs.get(ck) for ck in vkeys)
        adj_sets = {ck: set(adj[ck]) for ck in keys}
        by_code: dict[str, list[str]] = defaultdict(list)
        for ck in vkeys:
            if (sig := vo_sigs.get(ck)) is not None and (sig.code, sig.dom_scene) not in sent_vo:
                by_code[sig.code].append(ck)
        for members in by_code.values():
            for i, ka in enumerate(members):
                sa = vo_sigs.get(ka)
                for kb in members[i + 1 :]:
                    vc = _compare_vo_sigs(sa, vo_sigs.get(kb), sent_vo)
                    if vc < 0 and ka not in adj[kb]:
                        adj_sets[ka].add(kb)
                    elif vc > 0 and kb not in adj[ka]:
                        adj_sets[kb].add(ka)
        return scc_kahn_order(keys, adj_sets, skeys)

    def cyc_key(ck: str) -> tuple[int, int, tuple[int, int, int, str]]:
        return (skeys[ck][0], in_deg[ck], skeys[ck])

    heap = [(skeys[ck], ck) for ck, deg in in_deg.items() if deg == 0]
    heapq.heapify(heap)
    dfs, ordered, emitted = list[str](), list[str](), set[str]()
    while len(emitted) < len(keys):
        cur = next((cand for _ in range(len(dfs)) if (cand := dfs.pop()) not in emitted), None)
        if cur is None:
            while heap and heap[0][1] in emitted:
                heapq.heappop(heap)
            if heap:
                earlier = [ck for ck in keys if ck not in emitted and skeys[ck][0] < heap[0][0][0]]
                cur = min(earlier, key=cyc_key) if earlier else heapq.heappop(heap)[1]
            else:
                cur = min((ck for ck in keys if ck not in emitted), key=cyc_key)
        emitted.add(cur)
        ordered.append(cur)
        ready: list[str] = []
        for ch in adj[cur]:
            if ch not in emitted:
                in_deg[ch] -= 1
                if in_deg[ch] <= 0:
                    ready.append(ch)
        dfs.extend(reversed(ready))
    return ordered
