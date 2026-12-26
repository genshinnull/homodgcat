from __future__ import annotations

import heapq
import itertools
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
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
_ORIGIN_PRI: dict[str, int] = {"gift_set": 1, "blossom": 2, "npc_other": 3}

type _Adj = dict[int, tuple[int, ...]]
type _NodeMap = Mapping[int, dm.RawDialogNode]


class _Comparable(Protocol):
    def __lt__(self, other: Self, /) -> bool: ...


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
    if not (parsed := [p for sf in source_files if sf and (p := parse_vo_source_file(sf))]):
        return None
    code = min(cc := Counter(p[0] for p in parsed), key=lambda c: (-cc[c], c))
    filt = [p for p in parsed if p[0] == code]
    dom = min(sc := Counter(p[1] for p in filt), key=lambda s: (-sc[s], s))
    smin: dict[str, int] = {}
    for _, scene, spk, ln in filt:
        if scene == dom and (spk not in smin or ln < smin[spk]):
            smin[spk] = ln
    return VoiceSignature(code, dom, smin)


def is_coop_vo(code: str, scene: int) -> bool:
    return bool(_COP_CODE_RE.search(code)) or scene >= 1_000_000


def detect_sentinel_vo_scenes(
    vo_sigs: Iterable[VoiceSignature | None],
) -> frozenset[tuple[str, int]]:
    by_code: dict[str, set[int]] = defaultdict(set)
    for sig in vo_sigs:
        if sig is not None and not is_coop_vo(sig.code, sig.dom_scene):
            by_code[sig.code].add(sig.dom_scene)
    sent: set[tuple[str, int]] = set()
    for code, scenes in by_code.items():
        in_sent, prev = False, None
        for sc in sorted(scenes):
            if in_sent := in_sent or (sc >= 90 and (prev is None or sc - prev > 15)):
                sent.add((code, sc))
            else:
                prev = sc
    return frozenset(sent)


def _compare_vo_sigs(
    a: VoiceSignature | None, b: VoiceSignature | None, sent: AbstractSet[tuple[str, int]]
) -> int:
    if a is None or b is None or a.code != b.code:
        return 0
    c, sa, sb = a.code, a.dom_scene, b.dom_scene
    if (c, sa) in sent or (c, sb) in sent:
        return 0
    if sa != sb:
        return 0 if is_coop_vo(c, sa) or is_coop_vo(c, sb) else (sa > sb) - (sa < sb)
    ma, mb = a.speaker_min_lines, b.speaker_min_lines
    diff = sum((ma[s] > mb[s]) - (ma[s] < mb[s]) for s in ma.keys() & mb.keys())
    return (diff > 0) - (diff < 0)


def scc_kahn_order[T: (int, str), K: _Comparable](
    nodes: Sequence[T], adj: Mapping[T, AbstractSet[T]], sort_keys: Mapping[T, K]
) -> list[T]:
    if len(nodes) <= 1:
        return list(nodes)
    if not any(adj.get(n) for n in nodes):
        return sorted(nodes, key=sort_keys.__getitem__)
    nset, index, low, n2c = set(nodes), dict[T, int](), dict[T, int](), dict[T, int]()
    stack, sccs, smin = list[T](), list[list[T]](), list[K]()
    for root in nodes:
        if root in index:
            continue
        cstack: list[tuple[T, int, Iterator[T]]] = []
        cur: T | None = root
        while cur is not None or cstack:
            if cur is not None:
                index[cur] = low[cur] = len(index)
                cstack.append((cur, len(stack), iter(sorted(nset.intersection(adj.get(cur, ()))))))
                stack.append(cur)
                cur = None
            elif (w := next(cstack[-1][2], None)) is not None:
                if w not in index:
                    cur = w
                elif w not in n2c:
                    low[cstack[-1][0]] = min(low[cstack[-1][0]], index[w])
            else:
                v, sp, _ = cstack.pop()
                if cstack:
                    low[cstack[-1][0]] = min(low[cstack[-1][0]], low[v])
                if low[v] == index[v]:
                    comp, stack[sp:] = sorted(stack[sp:], key=sort_keys.__getitem__), []
                    n2c.update(dict.fromkeys(comp, len(sccs)))
                    sccs.append(comp)
                    smin.append(sort_keys[comp[0]])
    sadj, sind = [set[int]() for _ in sccs], [0] * len(sccs)
    for src in nodes:
        cu = n2c[src]
        for dst in adj.get(src, ()):
            if (cv := n2c.get(dst)) is not None and cu != cv and cv not in sadj[cu]:
                sadj[cu].add(cv)
                sind[cv] += 1
    heap: list[tuple[K, int]] = [(smin[c], c) for c, d in enumerate(sind) if not d]
    heapq.heapify(heap)
    out: list[T] = []
    while heap:
        cid = heapq.heappop(heap)[1]
        out.extend(sccs[cid])
        for nxt in sadj[cid]:
            sind[nxt] -= 1
            if not sind[nxt]:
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
            for nbr in und[cur]:
                if nbr not in visited:
                    visited.add(nbr)
                    stack.append(nbr)
        comps.append(sorted(comp))
        if len(visited) == len(node_ids):
            break
    return comps


def encode_dialog_id_list(ids: Sequence[int]) -> str:
    return "" if not ids else f"[{ids[0]}]" if len(ids) == 1 else f"[{','.join(map(str, ids))}]"


def _is_explicit_choice(nd: dm.RawDialogNode) -> bool:
    return nd.talk_show_type == TALK_SHOW_FORCE_SELECT or bool((nd.option_icon or "").strip())


def _index_by_id[T: (dm.RawDialogNode, dm.RawReminder)](items: Sequence[T]) -> dict[int, T]:
    out: dict[int, T] = {}
    for item in items:
        out.setdefault(item.id, item)
    return out


def _conv_talk_ids(talk_id: int | None, aliases: tuple[int, ...]) -> tuple[int, ...]:
    return tuple(dict.fromkeys((*((talk_id,) if talk_id is not None else ()), *aliases)))


def _direct_adj(nm: _NodeMap) -> _Adj:
    adj: _Adj = {}
    for nid, nd in nm.items():
        nxts = nd.next_dialogs
        if not nxts:
            adj[nid] = ()
        elif len(nxts) == 1:
            adj[nid] = (x,) if (x := nxts[0]) in nm and x != nid else ()
        else:
            adj[nid] = tuple(dict.fromkeys(x for x in nxts if x in nm and x != nid))
    return adj


def _try_linear_chain_order(nm: _NodeMap, adj: _Adj) -> list[OrderedDialogLine] | None:
    has_in: set[int] = set()
    for ch in adj.values():
        if len(ch) > 1 or (ch and ch[0] in has_in):
            return None
        if ch:
            has_in.add(ch[0])
    if (
        len(has_in) != len(nm) - 1
        or (root := next((n for n in nm if n not in has_in), None)) is None
    ):
        return None
    out: list[OrderedDialogLine] = []
    cur: int | None = root
    cls = OrderedDialogLine
    while cur is not None and len(out) < len(nm):
        nd, nxt = nm[cur], adj[cur]
        out.append(cls(nd, len(out), nxt, _is_explicit_choice(nd)))
        cur = nxt[0] if nxt else None
    return out if len(out) == len(nm) and cur is None else None


def _push_ready[T: (int, str)](
    children: Iterable[T], emitted: AbstractSet[T], in_deg: dict[T, int], dfs: list[T]
) -> None:
    ready: list[T] = []
    for ch in children:
        if ch not in emitted:
            in_deg[ch] -= 1
            if in_deg[ch] <= 0:
                ready.append(ch)
    dfs.extend(reversed(ready))


def _bridge_empty_graph(
    nm: _NodeMap, nonempty: AbstractSet[int]
) -> tuple[_Adj, dict[int, tuple[tuple[int, ...], frozenset[int]]], set[int]]:
    if len(nonempty) == len(nm):
        return _direct_adj(nm), {}, set()
    cache: dict[int, tuple[tuple[int, ...], frozenset[int]]] = {}

    def resolve(start: int) -> tuple[tuple[int, ...], frozenset[int]]:
        if (hit := cache.get(start)) is not None:
            return hit
        tgts, chs, seen, stack = dict[int, None](), set[int](), set[int](), [(start, False)]
        while stack:
            cur, inh = stack.pop()
            if cur in nonempty:
                tgts[cur] = None
                if inh:
                    chs.add(cur)
            elif cur not in seen and (nd := nm.get(cur)) is not None:
                seen.add(cur)
                hc = inh or _is_explicit_choice(nd)
                stack.extend((n, hc) for n in reversed(nd.next_dialogs) if n in nm)
        cache[start] = res = (tuple(tgts), frozenset(chs))
        return res

    has_in = {n for nid, nd in nm.items() for n in nd.next_dialogs if n in nm and n != nid}
    adj, bridged = dict[int, tuple[int, ...]](), set[int]()
    for nid, nd in nm.items():
        if nid not in nonempty:
            if (cids := resolve(nid)[1]) and nid not in has_in:
                bridged.update(cids)
            continue
        out: dict[int, None] = {}
        for nxt in nd.next_dialogs:
            if nxt in nm and nxt != nid:
                if nxt in nonempty:
                    out[nxt] = None
                else:
                    tgts, cids = resolve(nxt)
                    bridged.update(cids - {nid})
                    out.update(dict.fromkeys(t for t in tgts if t != nid))
        adj[nid] = tuple(out)
    return adj, cache, bridged


def _merge_deferred_dfs_order(
    node_ids: AbstractSet[int], adjacency: Mapping[int, tuple[int, ...]], pref: Sequence[int] = ()
) -> list[int]:
    if len(node_ids) <= 1:
        return list(node_ids)
    in_deg = dict.fromkeys(node_ids, 0)
    int_adj = {src: [d for d in adjacency.get(src, ()) if d in node_ids] for src in node_ids}
    strict_dag = True
    for src, ch in int_adj.items():
        for dst in ch:
            in_deg[dst] += 1
            strict_dag &= dst > src
    sids = sorted(node_ids)
    if not strict_dag:
        color, back = dict.fromkeys(node_ids, 0), set[tuple[int, int]]()
        pin = [r for r in pref if r in node_ids]
        z_pin, z_all = (r for r in pin if not in_deg[r]), (n for n in sids if not in_deg[n])
        for st in dict.fromkeys((*z_pin, *z_all, *pin, *sids)):
            if color[st]:
                continue
            color[st], stack = 1, [(st, iter(int_adj[st]))]
            while stack:
                nid, it = stack[-1]
                if (cid := next(it, None)) is None:
                    color[nid] = 2
                    stack.pop()
                elif color[cid] == 1:
                    back.add((nid, cid))
                elif color[cid] == 0:
                    color[cid] = 1
                    stack.append((cid, iter(int_adj[cid])))
        if back:
            int_adj = {s: [d for d in ch if (s, d) not in back] for s, ch in int_adj.items()}
            for _, dst in back:
                in_deg[dst] -= 1
    emitted, order = set[int](), list[int]()
    r_all = (n for n in sids if not in_deg[n])
    for root in dict.fromkeys((*(r for r in pref if r in node_ids and not in_deg[r]), *r_all)):
        dfs = [root]
        while dfs:
            if (cur := dfs.pop()) not in emitted:
                emitted.add(cur)
                order.append(cur)
                _push_ready(int_adj[cur], emitted, in_deg, dfs)
    assert len(emitted) == len(node_ids)
    return order


def _materialize_lines(
    ids: Sequence[int], nm: _NodeMap, adj: _Adj, bridged: AbstractSet[int]
) -> list[OrderedDialogLine]:
    multi = {t for nid in ids if len(ch := adj.get(nid, ())) > 1 for t in ch}
    p, out = ct.TALK_ROLE_PLAYER, list[OrderedDialogLine]()
    for i, nid in enumerate(ids):
        nd = nm[nid]
        ch = _is_explicit_choice(nd) or nid in bridged or (nd.talk_role_type == p and nid in multi)
        out.append(OrderedDialogLine(nd, i, adj.get(nid, ()), ch))
    return out


def _flatten_interaction_order(ia: dm.RawInterActionInfo, adj: _Adj, nm: _NodeMap) -> list[int]:
    ordered: dict[int, None] = {}
    for grp in ia.groups:
        is_sel: dict[int, bool] = {}
        for did, sel in grp:
            is_sel.setdefault(did, sel)
        if len(gids := list(is_sel)) > 1:
            gset, g_adj = is_sel.keys(), dict[int, set[int]]()
            for did in gids:
                nbrs = (*adj.get(did, ()), *(nm[did].next_dialogs if did in nm else ()))
                if es := {n for n in nbrs if n in gset and n != did}:
                    g_adj[did] = es
            if g_adj:
                k = {d: (int(is_sel[d]), i) for i, d in enumerate(gids)}
                gids = scc_kahn_order(gids, g_adj, k)
            elif any(is_sel.values()):
                gids.sort(key=is_sel.__getitem__)
        ordered.update(dict.fromkeys(gids))
    return list(ordered)


def order_dialog_nodes(
    nodes: Sequence[dm.RawDialogNode],
    nonempty_node_ids: AbstractSet[int],
    *,
    init_dialog_id: int | None = None,
    preferred_order: Sequence[int] = (),
    interaction_info: dm.RawInterActionInfo | None = None,
) -> list[OrderedDialogLine]:
    if not nodes or not (present := (nm := _index_by_id(nodes)).keys() & nonempty_node_ids):
        return []
    if len(nm) == 1:
        only = next(iter(nm.values()))
        return [OrderedDialogLine(only, 0, (), _is_explicit_choice(only))]
    if (
        len(present) == len(nm)
        and not preferred_order
        and (interaction_info is None or not interaction_info.groups)
    ):
        adj = _direct_adj(nm)
        if (linear := _try_linear_chain_order(nm, adj)) is not None:
            return linear
        e_res, bridged = dict[int, tuple[tuple[int, ...], frozenset[int]]](), set[int]()
    else:
        adj, e_res, bridged = _bridge_empty_graph(nm, present)
    pref: tuple[int, ...] = ()
    if (id0 := init_dialog_id) is not None:
        pref, cids = ((id0,), ()) if id0 in present else e_res.get(id0, ((), ()))
        bridged.update(cids)
    eff_pref: Sequence[int] = preferred_order
    if interaction_info is not None and interaction_info.groups:
        ia_ord = _flatten_interaction_order(interaction_info, adj, nm)
        if not interaction_info.has_branch:
            ia_in = [d for d in ia_ord if d in present]
            has_ch = any(
                len(adj.get(n, ())) > 1 or _is_explicit_choice(nm[n]) or n in bridged
                for n in present
            )
            if len(ia_in) == len(present) and not has_ch:
                return _materialize_lines(ia_in, nm, adj, bridged)
        eff_pref = ia_ord
    in_rank, r = {nid: i for i, nid in enumerate(nm)}, dict[int, int]()
    for did in eff_pref:
        for tid in (did,) if did in present else e_res[did][0] if did in e_res else ():
            r.setdefault(tid, len(r))
    ord_adj = adj
    if pref and r and (itgts := {p for p in pref if p in r}):
        ord_adj = {
            s: tuple(d for d in ds if d not in itgts or r[d] >= r[s]) if s in r else ds
            for s, ds in adj.items()
        }
    comps = weakly_connected_components(present, ord_adj)
    if len(comps) > 1:
        u_pref = {p for p in pref if p not in r} if r else _EMPTY_INT_SET
        comps.sort(
            key=lambda c: (
                int(u_pref.isdisjoint(c)),
                (0, min(h)) if (h := [r[n] for n in c if n in r]) else (1, 0),
                min(in_rank[n] for n in c),
                c[0],
            )
        )
    ordered_ids: list[int] = []
    for comp in comps:
        cset = present if len(comps) == 1 else set(comp)
        ia_in = sorted((n for n in comp if n in r), key=lambda n: (r[n], in_rank[n], n))
        in_c = sorted(comp, key=lambda n: (in_rank[n], n))
        cpref = list(dict.fromkeys((*ia_in, *(n for n in pref if n in cset), *in_c)))
        ordered_ids.extend(_merge_deferred_dfs_order(cset, ord_adj, cpref))
    return _materialize_lines(ordered_ids, nm, adj, bridged)


def partition_dialog_components(
    nodes: Sequence[dm.RawDialogNode], nonempty_node_ids: AbstractSet[int]
) -> list[tuple[tuple[dm.RawDialogNode, ...], frozenset[int]]]:
    if not (present := (nm := _index_by_id(nodes)).keys() & nonempty_node_ids):
        return []
    parts = [
        (tuple(nm[n] for n in comp), c_ne)
        for comp in weakly_connected_components(nm.keys(), _direct_adj(nm))
        if (c_ne := frozenset(n for n in comp if n in present))
    ]
    return sorted(parts, key=lambda item: min(item[1]))


def split_global_dialog_components(
    nodes: Sequence[dm.RawDialogNode], nonempty_node_ids: AbstractSet[int]
) -> list[list[OrderedDialogLine]]:
    if not (present := (nm := _index_by_id(nodes)).keys() & nonempty_node_ids):
        return []
    adj, _, bridged = _bridge_empty_graph(nm, present)
    return [
        _materialize_lines(_merge_deferred_dfs_order(set(c), adj), nm, adj, bridged)
        for c in weakly_connected_components(present, adj)
    ]


def split_reminder_components(
    reminders: Sequence[dm.RawReminder], nonempty_reminder_ids: AbstractSet[int]
) -> list[list[OrderedReminderLine]]:
    if not (present := (rmap := _index_by_id(reminders)).keys() & nonempty_reminder_ids):
        return []
    adj: _Adj = {}
    for rid in present:
        cur, seen = rmap[rid].next_reminder_id, {rid}
        while cur is not None and cur not in seen and cur in rmap and cur not in present:
            seen.add(cur)
            cur = rmap[cur].next_reminder_id
        adj[rid] = (cur,) if cur is not None and cur in present and cur not in seen else ()
    orl = OrderedReminderLine
    return [
        [orl(rmap[r], i, adj[r]) for i, r in enumerate(_merge_deferred_dfs_order(set(c), adj))]
        for c in weakly_connected_components(present, adj)
    ]


def _cond_subquest_id(c: dm.RawBeginCond, state: str, valid: AbstractSet[int] | None) -> int | None:
    if c.type != QUEST_COND_STATE_EQUAL or len(c.param) < 2 or c.param[1].strip() != state:
        return None
    if not ct.is_ascii_int(rs := c.param[0].strip(), allow_negative=True):
        return None
    sid = int(rs)
    return None if valid is not None and sid not in valid else sid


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


def _or_sets(sets: Sequence[frozenset[int]]) -> frozenset[int]:
    return sets[0].intersection(*sets[1:]) if sets else _EMPTY_INT_SET


def evaluate_begin_cond_required_subquests(
    begin_conds: Sequence[dm.RawBeginCond],
    begin_cond_comb: str | None,
    *,
    target_state: str = "2",
    valid_sub_ids: AbstractSet[int] | None = None,
) -> frozenset[int]:
    comb, em = (begin_cond_comb or "LOGIC_NONE").strip(), _EMPTY_INT_SET
    if not begin_conds or comb == "LOGIC_NOT":
        return em
    cs = (_cond_subquest_id(c, target_state, valid_sub_ids) for c in begin_conds)
    ts = [frozenset((s,)) if s is not None else em for s in cs]
    u = em.union
    if comb in ("LOGIC_NONE", "LOGIC_AND"):
        return u(*ts)
    if comb in ("LOGIC_A_AND_ETCOR", "LOGIC_A_AND_B_AND_ETCOR"):
        k = 1 if comb == "LOGIC_A_AND_ETCOR" else 2
        return u(*ts[:k], _or_sets(ts[k:]))
    if comb == "LOGIC_A_AND_B_OR_ETCAND":
        return u(*ts) if len(ts) <= 2 else _or_sets((u(*ts[:2]), u(*ts[2:])))
    if comb in ("LOGIC_A_OR_ETCAND", "LOGIC_A_OR_B_OR_ETCAND"):
        k = 1 if comb == "LOGIC_A_OR_ETCAND" else 2
        return _or_sets(ts if len(ts) <= k else (*ts[:k], u(*ts[k:])))
    return _or_sets(ts)


def order_chapter_quests(
    chapter: dm.RawChapter,
    member_quest_ids: Iterable[int],
    *,
    codex_order: Mapping[int, int] | None = None,
    suggest_track: Mapping[int, Sequence[int]] | None = None,
    pre_quests: Mapping[int, Sequence[int]] | None = None,
    hidden_quests: AbstractSet[int] | None = None,
) -> list[int]:
    if len(members := sorted(set(member_quest_ids))) <= 1:
        return members
    mset = set(members)
    bid = b if chapter.begin_quest_id and (b := chapter.begin_quest_id // 100) in mset else None
    eid = e if chapter.end_quest_id and (e := chapter.end_quest_id // 100) in mset else None
    if bid == eid:
        bid = eid = None
    cx = {q: codex_order[q] for q in members if codex_order is not None and q in codex_order}
    adj: dict[int, set[int]] = {q: set() for q in members}
    for u, v in itertools.pairwise(sorted(cx, key=lambda q: (cx[q], q))):
        adj[u].add(v)
    pre_e: set[tuple[int, int]] = set()
    if pre_quests:
        for d in members:
            for s in pre_quests.get(d, ()):
                if s in mset and s != d and not (s in cx and d in cx):
                    pre_e.add((s, d))
                    adj[s].add(d)
    if suggest_track:
        raw_e = {(s, d) for s in members for d in suggest_track.get(s, ()) if d in mset and d != s}
        for s, d in raw_e:
            if (d, s) not in raw_e and (d, s) not in pre_e and not (s in cx and d in cx):
                adj[s].add(d)
    pb = bid if bid is not None and all(bid not in vs for vs in adj.values()) else None
    pe = eid if eid is not None and not adj[eid] else None
    hid = hidden_quests or _EMPTY_INT_SET
    skeys = {
        q: (int(q == pe), int(q != pb), int(q not in cx), cx.get(q, 0), int(q in hid), q)
        for q in members
    }
    return scc_kahn_order(members, adj, skeys)


def compute_effective_subquest_orders(
    subquests: Sequence[dm.RawSubquest],
    *,
    codex_sub_seq: Sequence[int] = (),
    quest_talks: Sequence[dm.RawQuestTalkLink] = (),
) -> dict[int, int]:
    so, sh = dict[int, int](), dict[int, bool]()
    fin_talk, fin_deps = defaultdict[int, set[int]](set), list[tuple[int, int]]()
    qse = QUEST_CONTENT_QUEST_STATE_EQUAL
    for sub in subquests:
        if (sid := sub.sub_id) in so:
            continue
        so[sid], sh[sid] = sub.order, sub.show_type == QUEST_SHOW_HIDDEN
        for fc in sub.finish_conds:
            if fc.type == QUEST_CONTENT_COMPLETE_TALK and fc.param:
                fin_talk[fc.param[0]].add(sid)
            elif fc.type == qse and len(p := fc.param) >= 2 and p[1] == 3:
                fin_deps.append((p[0], sid))
    if len(so) <= 1:
        return so
    valid = so.keys()
    t_act, t_fin = defaultdict[int, set[int]](set), defaultdict[int, set[int]](set)
    t_comb: dict[int, str | None] = {}
    for qt in quest_talks:
        t_comb.setdefault(qt.talk_id, qt.begin_cond_comb)
        t_act[qt.talk_id].update(extract_mentioned_subquests((qt,), QUEST_STATE_UNFINISHED, valid))
        t_fin[qt.talk_id].update(extract_mentioned_subquests((qt,), QUEST_STATE_FINISHED, valid))
    bsubs = list(dict.fromkeys(bs for bs in codex_sub_seq if bs in valid))
    crank, bpairs = {bs: i for i, bs in enumerate(bsubs)}, list(itertools.pairwise(bsubs))
    for tid, csubs in fin_talk.items():
        if len(csubs) != 1 or (t_comb.get(tid) or "").strip() not in _AND_COMBS:
            continue
        if (pa := next(iter(csubs))) in t_act.get(tid, ()):
            fin_deps.extend((ch, pa) for ch in t_fin.get(tid, ()))
    hid_e = {
        (c, p)
        for c, p in fin_deps
        if sh.get(c) and p in valid and so[c] > so[p] and crank.get(c, -1) <= crank.get(p, 1 << 30)
    }
    if not hid_e and not any(so[a] > so[b] for a, b in bpairs):
        return so
    s_adj, min_pa = {s: set[int]() for s in valid}, dict[int, int]()
    for src, dst in bpairs:
        s_adj[src].add(dst)
    for ch, pa in hid_e:
        s_adj[ch].add(pa)
        min_pa[ch] = min(min_pa.get(ch, so[pa]), so[pa])
    s_keys = {
        s: (min_pa[s] - 0.5, 0, so[s], s) if s in min_pa else (float(so[s]), int(sh[s]), so[s], s)
        for s in valid
    }
    return {s: i for i, s in enumerate(scc_kahn_order(sorted(valid), s_adj, s_keys))}


def _nearest_anchor(
    anchors: Sequence[tuple[int, int, int] | tuple[int, int, int, dict[str, int]]], target: int
) -> int:
    if le := [a for a in anchors if a[0] < target]:
        return max(le, key=lambda a: (a[0], a[1], -a[2]))[2]
    return min(anchors, key=lambda a: (a[0], a[1], a[2]))[2]


def _tid_sub(c: QuestConversationInput, valid: AbstractSet[int]) -> int | None:
    tid = c.talk_id
    if tid is not None and tid in valid and c.node_ids and all(n // 100 == tid for n in c.node_ids):
        return tid
    return None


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
    if not (convs := conversations):
        return []
    unique_subs, raw_ord, tier = list[dm.RawSubquest](), dict[int, int](), dict[int, int]()
    sd, ems = subquest_has_desc, extract_mentioned_subquests
    su, sf = QUEST_STATE_UNFINISHED, QUEST_STATE_FINISHED
    for sub in subquests:
        if (sid := sub.sub_id) in raw_ord:
            continue
        unique_subs.append(sub)
        raw_ord[sid] = sub.order
        has_d = sd.get(sid, False) if sd is not None else bool(sub.desc_hash or sub.step_desc_hash)
        tier[sid] = 2 if sub.show_type == QUEST_SHOW_HIDDEN else int(not has_d)
    valid = raw_ord.keys()
    if effective_sub_orders is not None:
        so = {s: effective_sub_orders.get(s, raw_ord[s]) for s in valid}
    else:
        cp = [
            (c.codex_order, c.codex_sub_id)
            for c in convs
            if c.codex_order and c.codex_sub_id is not None
        ]
        cseq = codex_sub_seq or [s for _, s in sorted(cp)]
        qt = quest_talks or tuple(ln for c in convs for ln in c.quest_links)
        so = compute_effective_subquest_orders(unique_subs, codex_sub_seq=cseq, quest_talks=qt)
    nn, narrs = [c for c in convs if not c.is_narrator], [c for c in convs if c.is_narrator]
    nn_keys = {c.conv_key for c in nn}
    cbt, fg_by_tid = defaultdict[int, list[str]](list), defaultdict[int, list[str]](list)
    for c in convs:
        dst = fg_by_tid if c.is_narrator else cbt
        for tid in _conv_talk_ids(c.talk_id, c.alias_talk_ids):
            dst[tid].append(c.conv_key)
    c_sub, c_conv = defaultdict[int, set[str]](set), defaultdict[str, set[int]](set)
    if (fcm := finish_cond_conv_map) is not None:
        cpairs = [(s, k) for s, ks in fcm.items() if s in valid for k in ks if k in nn_keys]
    else:
        ct_t = QUEST_CONTENT_COMPLETE_TALK
        cpairs = [
            (sub.sub_id, m[0])
            for sub in unique_subs
            for fc in sub.finish_conds
            if fc.type == ct_t and fc.param and len(m := cbt.get(fc.param[0], ())) == 1
        ]
    for sid, ck in cpairs:
        c_sub[sid].add(ck)
        c_conv[ck].add(sid)
    unf_map = {c.conv_key: s for c in nn if c.quest_links and (s := ems(c.quest_links, su, valid))}
    vo_sigs = {c.conv_key: c.voice_sig for c in convs}
    sent_vo = detect_sentinel_vo_scenes(vo_sigs.values())
    valid_vo = {ck: s for ck, s in vo_sigs.items() if s and (s.code, s.dom_scene) not in sent_vo}
    sub_of = {c.conv_key: s for c in convs if (s := c.codex_sub_id) is not None and s in valid}
    post_flags, story_ord = set[str](), dict[str, tuple[int, int]]()
    eval_req = evaluate_begin_cond_required_subquests

    def pe(sids: AbstractSet[int]) -> int:
        return min(sids, key=lambda s: (tier[s], so[s], s))

    def req_fin(ln: dm.RawQuestTalkLink) -> frozenset[int]:
        return eval_req(ln.begin_conds, ln.begin_cond_comb, target_state=sf, valid_sub_ids=valid)

    if story_data and (fg_ord := story_data.fg_sub_orders):
        for c in narrs:
            if c.conv_key not in sub_of and c.talk_id is not None:
                hits = [(s, o) for s, o in fg_ord.get(c.talk_id, ()) if s in valid]
                if hits:
                    best = min(hits, key=lambda p: (int(tier[p[0]] == 2), so[p[0]], p[0], p[1]))
                    sub_of[c.conv_key], story_ord[c.conv_key] = best[0], best
    for c in nn:
        if (ck := c.conv_key) in sub_of or c.source_kind == "quest_dialog":
            continue
        if c.explicit_sub_id is not None and c.explicit_sub_id in valid:
            sub_of[ck] = c.explicit_sub_id
            if c.is_post_subquest_hint:
                post_flags.add(ck)
        elif comp := c_conv.get(ck):
            act = unf_map.get(ck, _EMPTY_INT_SET)
            cs = (comp & act) if len(comp) > 1 and (comp & act) else comp
            and_c = all((ln.begin_cond_comb or "").strip() in _AND_COMBS for ln in c.quest_links)
            vis = {s for s in act if tier[s] < 2}
            all_h = all(tier[s] == 2 for s in cs)
            v_lt = len(vis) == 1 and and_c and so[next(iter(vis))] < min(so[s] for s in cs)
            if vis and not (cs & act) and ((all_h and (and_c or len(vis) == 1)) or v_lt):
                sub_of[ck] = pe(vis)
            else:
                if len(cs) > 1 and (fin := ems(c.quest_links, sf, valid)):
                    mreq = max(so[s] for s in fin)
                    cs = {s for s in cs if so[s] >= mreq} or cs
                sub_of[ck] = pe(cs)
        elif c.coop_sub_id is not None and c.coop_sub_id in valid:
            sub_of[ck] = c.coop_sub_id
        elif unf := unf_map.get(ck):
            sub_of[ck] = pe(unf)
    parents_of, nt_edges = defaultdict[str, set[str]](set), list[tuple[str, str]]()
    for c in nn:
        ck = c.conv_key
        for ntid in (lk_nt := [t for ln in c.quest_links for t in ln.next_talks]):
            for ch in cbt.get(ntid, ()):
                if ch != ck:
                    parents_of[ch].add(ck)
        for ntid in (*lk_nt, *c.next_talk_ids):
            if len(ms := cbt.get(ntid, ())) == 1 and ms[0] != ck:
                nt_edges.append((ck, ms[0]))
    changed = True
    while changed:
        changed = False
        for c in nn:
            if (ck := c.conv_key) not in sub_of:
                ps = {sub_of[p] for p in parents_of.get(ck, ()) if p in sub_of}
                if len(ps) == 1:
                    sub_of[ck], changed = next(iter(ps)), True
    for c in nn:
        if (ck := c.conv_key) in sub_of or c.source_kind == "quest_dialog" or not c.quest_links:
            continue
        cands = {
            min(req, key=lambda s: (-so[s], tier[s], s)) if (req := req_fin(ln)) else pe(fin)
            for ln in c.quest_links
            if (fin := ems((ln,), sf, valid))
        }
        if cands:
            sub_of[ck] = pe(cands)
            post_flags.add(ck)
    i2t = {ln.init_dialog: ln.talk_id for ln in reversed(quest_talks) if ln.init_dialog is not None}
    t2s, ia2c = dict[int, int](), defaultdict[int, list[str]](list)
    for c in nn:
        if c.source_kind != "talk":
            continue
        for ln in c.quest_links:
            if ln.init_dialog is not None:
                i2t.setdefault(ln.init_dialog, ln.talk_id)
        if (sid := sub_of.get(c.conv_key)) is not None:
            for tid in _conv_talk_ids(c.talk_id, c.alias_talk_ids):
                t2s.setdefault(tid, sid)
        for ia_nid in c.ia_qbin_dialog_ids:
            ia2c[ia_nid].append(c.conv_key)
    qd_before: list[tuple[str, str]] = []
    for c in convs:
        if (ck := c.conv_key) in sub_of or c.source_kind != "quest_dialog":
            continue
        for nid in (ns := c.node_ids):
            if attr_t := [(sub_of[tk], tk) for tk in ia2c.get(nid, ()) if tk in sub_of]:
                ms, tk = min(attr_t, key=lambda p: (tier[p[0]], so[p[0]], p[0], p[1]))
                sub_of[ck] = ms
                qd_before.append((ck, tk))
                break
        else:
            m = next((t2s[t] for n in ns if (t := i2t.get(n)) in t2s), None)
            if m is None:
                m = next(
                    (
                        t2s.get(p, p)
                        for n in ns
                        if (p := n // 100) in t2s or (p in valid and tier[p] < 2)
                    ),
                    None,
                )
            if m is not None:
                sub_of[ck] = m
    anch_by_code: dict[str, list[tuple[int, int, int, dict[str, int]]]] = defaultdict(list)
    for ck, sig in valid_vo.items():
        if (sid := sub_of.get(ck)) is not None:
            anch_by_code[sig.code].append((sig.dom_scene, so[sid], sid, sig.speaker_min_lines))
    coop_cross: set[str] = set()
    for c in convs:
        if (ck := c.conv_key) in sub_of or (sig := valid_vo.get(ck)) is None:
            continue
        code, sc = sig.code, sig.dom_scene
        anchs = anch_by_code.get(code, ())
        same_sc, is_coop = [a for a in anchs if a[0] == sc], is_coop_vo(code, sc)
        if is_coop and sc in valid:
            sub_of[ck] = sc
        elif same_sc:
            sm = sig.speaker_min_lines
            src = same_sc if len({a[2] for a in same_sc}) > 1 and sm else ()
            le_s = [
                a
                for a in src
                if (sh := a[3].keys() & sm.keys())
                and 2 * sum(a[3][s] <= sm[s] for s in sh) > len(sh)
            ]
            if le_s:
                sub_of[ck] = max(le_s, key=lambda a: (a[1], -a[2]))[2]
            else:
                sub_of[ck] = min(same_sc, key=lambda a: (a[1], a[2]))[2]
        elif is_coop:
            coop_cross.add(ck)
        elif anchs:
            sub_of[ck] = _nearest_anchor(anchs, sc)
    t15: list[tuple[int, int, int]] = []
    for c in narrs:
        if c.node_ids and (s := sub_of.get(c.conv_key)) is not None:
            t15.append((min(c.node_ids), so[s], s))
    a_min, a_max = min((a[0] for a in t15), default=0), max((a[0] for a in t15), default=0)
    for c in convs:
        if (ck := c.conv_key) in sub_of or ck in coop_cross:
            continue
        if not c.is_narrator:
            no_c = not c_conv.get(ck) and not any(ln.begin_conds for ln in c.quest_links)
            if c.source_kind == "talk" and no_c and (p := _tid_sub(c, valid)) is not None:
                sub_of[ck] = p
        elif c.weak_sub_id is not None and c.weak_sub_id in valid:
            sub_of[ck] = c.weak_sub_id
        elif (p := _tid_sub(c, valid)) is not None:
            sub_of[ck] = p
        elif c.node_ids and ck not in valid_vo:
            my_nid, tid_ok = min(c.node_ids), c.talk_id is not None and c.talk_id in valid
            if t15 and (not tid_ok or len(t15) >= 2 or a_min <= my_nid <= a_max):
                sub_of[ck] = _nearest_anchor(t15, my_nid)
            elif tid_ok and c.talk_id is not None:
                sub_of[ck] = c.talk_id
    ec = {
        s: ks if len(ks) == 1 else {k for k in ks if sub_of.get(k) == s} for s, ks in c_sub.items()
    }
    codex_pos = {c.conv_key: c.codex_order for c in convs if c.codex_order is not None}
    adjacency: dict[str, set[str]] = {c.conv_key: set() for c in convs}
    cmp_vo = _compare_vo_sigs

    def add_e(u: str, v: str) -> None:
        if u == v or (u in codex_pos and v in codex_pos and codex_pos[u] > codex_pos[v]):
            return
        su, sv = sub_of.get(u), sub_of.get(v)
        if (su is None and sv is None) or (
            su is not None and sv is not None and (so[su], su) <= (so[sv], sv)
        ):
            adjacency[u].add(v)

    for u, v in (*nt_edges, *qd_before):
        add_e(u, v)
    for fa, fb in story_data.fg_pair_edges if story_data is not None else ():
        if len(ak := fg_by_tid.get(fa, ())) == 1 and len(bk := fg_by_tid.get(fb, ())) == 1:
            add_e(ak[0], bk[0])
    for c in nn:
        ck = c.conv_key
        rf = _or_sets([req_fin(ln) for ln in c.quest_links]) if c.quest_links else ()
        s_aft = (*rf, sub_of[ck]) if ck in post_flags else rf
        for before, sids in ((True, unf_map.get(ck, ())), (False, s_aft)):
            for sid in sids:
                if not (comps := ec.get(sid)) or ck in comps:
                    continue
                for comp_k in comps:
                    u, v = (ck, comp_k) if before else (comp_k, ck)
                    if (not before or sub_of.get(u) == sub_of.get(v)) and cmp_vo(
                        vo_sigs[u], vo_sigs[v], sent_vo
                    ) <= 0:
                        add_e(u, v)
    by_sub: dict[int | None, list[QuestConversationInput]] = defaultdict(list)
    for c in convs:
        by_sub[sub_of.get(c.conv_key)].append(c)
    for members in by_sub.values():
        for i, a in enumerate(members):
            ka, pa, sa = a.conv_key, codex_pos.get(a.conv_key), story_ord.get(a.conv_key)
            for b in members[i + 1 :]:
                kb, pb, sb = b.conv_key, codex_pos.get(b.conv_key), story_ord.get(b.conv_key)
                if pa is not None and pb is not None and pa != pb:
                    d = -1 if pa < pb else 1
                elif sa is not None and sb is not None and sa[0] == sb[0]:
                    d = (sa[1] > sb[1]) - (sa[1] < sb[1])
                else:
                    qd, tk, sgn = (a, b, -1) if a.source_kind == "quest_dialog" else (b, a, 1)
                    is_qt = {a.source_kind, b.source_kind} == {"quest_dialog", "talk"}
                    if is_qt and any(i2t.get(n) == tk.talk_id for n in qd.node_ids):
                        d = sgn
                    else:
                        d = cmp_vo(vo_sigs[ka], vo_sigs[kb], sent_vo)
                if d:
                    add_e(*(ka, kb) if d < 0 else (kb, ka))
    ms = _MISSING_SORT_ID
    vsc = {ck: s.dom_scene for ck, s in valid_vo.items() if not is_coop_vo(s.code, s.dom_scene)}
    skeys = {
        (k := c.conv_key): (
            (1, 0, 0) if (s := sub_of.get(k)) is None else (0, so[s], s),
            (int(not c.codex_order), c.codex_order or (0, 0), vsc.get(k, ms), int(k in post_flags)),
            ms if c.talk_id is None else c.talk_id,
            ms if c.init_dialog_id is None else c.init_dialog_id,
            k,
        )
        for c in convs
    }
    ordered = scc_kahn_order([c.conv_key for c in convs], adjacency, skeys)
    return [AttributedQuestConversation(ck, sub_of.get(ck), ck in post_flags) for ck in ordered]


def order_group_conversations(
    conversations: Sequence[GroupConversationInput],
    *,
    vo_sigs: Mapping[str, VoiceSignature | None] | None = None,
) -> list[str]:
    if not (convs := conversations):
        return []
    keys = list(dict.fromkeys(c.conv_key for c in convs))
    cbt: dict[int, list[str]] = defaultdict(list)
    for c in convs:
        for tid in _conv_talk_ids(c.talk_id, c.alias_talk_ids):
            cbt[tid].append(c.conv_key)
    adj, in_deg = {ck: dict[str, None]() for ck in keys}, dict.fromkeys(keys, 0)
    for c in convs:
        for ntid in c.next_talk_ids:
            for dst in cbt.get(ntid, ()):
                if dst != c.conv_key and dst not in adj[c.conv_key]:
                    adj[c.conv_key][dst] = None
                    in_deg[dst] += 1
    m = _MISSING_SORT_ID
    skeys = {
        c.conv_key: (
            _ORIGIN_PRI.get(c.origin_kind or "", 0),
            m if c.talk_id is None else c.talk_id,
            m if c.init_dialog_id is None else c.init_dialog_id,
            c.conv_key,
        )
        for c in convs
    }
    vkeys = [ck for ck in keys if vo_sigs.get(ck) is not None] if vo_sigs is not None else []
    if vo_sigs is not None and len(vkeys) >= 2:
        sent_vo = detect_sentinel_vo_scenes(vo_sigs[ck] for ck in vkeys)
        adj_sets, by_code = {ck: set(adj[ck]) for ck in keys}, defaultdict[str, list[str]](list)
        for ck in vkeys:
            if (sig := vo_sigs[ck]) and (sig.code, sig.dom_scene) not in sent_vo:
                by_code[sig.code].append(ck)
        for members in by_code.values():
            for i, ka in enumerate(members):
                for kb in members[i + 1 :]:
                    vc = _compare_vo_sigs(vo_sigs[ka], vo_sigs[kb], sent_vo)
                    if vc < 0 and ka not in adj[kb]:
                        adj_sets[ka].add(kb)
                    elif vc > 0 and kb not in adj[ka]:
                        adj_sets[kb].add(ka)
        return scc_kahn_order(keys, adj_sets, skeys)
    heap = [(skeys[ck], ck) for ck, deg in in_deg.items() if deg == 0]
    heapq.heapify(heap)
    dfs, ordered, emitted = list[str](), list[str](), set[str]()
    while len(emitted) < len(keys):
        cur = next((cand for _ in range(len(dfs)) if (cand := dfs.pop()) not in emitted), None)
        if cur is None:
            while heap and heap[0][1] in emitted:
                heapq.heappop(heap)
            lim = heap[0][0][0] if heap else 1 << 30
            if cands := [ck for ck in keys if ck not in emitted and skeys[ck][0] < lim]:
                cur = min(cands, key=lambda k: (skeys[k][0], in_deg[k], skeys[k]))
            else:
                cur = heapq.heappop(heap)[1]
        emitted.add(cur)
        ordered.append(cur)
        _push_ready(adj[cur], emitted, in_deg, dfs)
    return ordered
