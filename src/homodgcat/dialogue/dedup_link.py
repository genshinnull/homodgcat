from __future__ import annotations

import itertools
import logging
import operator
import re
from collections import Counter, defaultdict, deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from typing import Literal, cast

import msgspec

from homodgcat.bundle.models import VOICE_NS_DIALOG, VOICE_NS_REMINDER
from homodgcat.core import types as ct
from homodgcat.dialogue import models as dm
from homodgcat.dialogue import ordering as do
from homodgcat.dialogue import speakers as spk

logger = logging.getLogger(__name__)

PAIMON_NPC_ID = 1005
WOLFY_NPC_ID = 9500

_QUEST_PERFORM_CFG_RE = re.compile(r"QuestDialogue/(?:AQ|LQ|EQ|WQ|IQ)/[^/]*_(\d+)/")
_QUEST_COND_ACTIVITY_CLIENT_COND = "QUEST_COND_ACTIVITY_CLIENT_COND"

type _TalkLane = Literal["standard", "free_group", "npc_other"]
type _TargetKind = Literal["anecdote", "withheld_anecdote", "quest", "activity"]
type _SignalPolicy = Literal["activity_daily", "non_daily", "daily", "daily_invis", "gadget"]
type _CodexRunItem = tuple[int, int, tuple[int, ...], list[int]]
type _Raw = dm.RawDialogueSnapshot
type _IntSet = AbstractSet[int]
type _Conv = CanonicalConversation
type _AnyLink = _LinkRef | dm.RawTalkLink
type _Pairs = tuple[tuple[str, str], ...]

_TARGET_RANK: dict[_TargetKind, int] = {
    "anecdote": 0,
    "withheld_anecdote": 0,
    "quest": 1,
    "activity": 2,
}
_TARGET_PREFIX: dict[_TargetKind, str] = {
    "quest": "quest",
    "activity": "activity_talk",
    "anecdote": "anecdote",
    "withheld_anecdote": "anecdote",
}
_CONTEXT_PREFS: dict[str, tuple[str, str]] = {
    "activity": ("BinOutput/Talk/Activity/", "ACTIVITY"),
    "anecdote": ("BinOutput/Talk/Storyboard/", "STORYBOARD"),
    "gadget": ("BinOutput/Talk/Gadget/", "GADGET"),
    "npc": ("BinOutput/Talk/Npc/", "FREE"),
    "blossom": ("BinOutput/Talk/Blossom/", "BLOSSOM"),
    "scenery": ("BinOutput/Talk/Scenery/", "SCENERY"),
    "furniture": ("BinOutput/Talk/", "FURNITURE"),
}
_PRIO_QD, _PRIO_QT, _PRIO_GRP = 1, 2, 3
_PRIO_FIN, _PRIO_EXC, _PRIO_CDX = 4, 5, 6
_MISSING_SORT_INT = 1 << 62
_SOURCE_KIND_RANK: dict[ct.ConversationSourceKind, int] = {
    "quest_dialog": 0,
    "talk": 1,
    "global_dialog": 2,
    "reminder": 3,
}
_TALK_LANE_RANK: dict[_TalkLane, int] = {"standard": 0, "free_group": 1, "npc_other": 2}
_ORIGIN_DEDUP_RANK: dict[ct.ConversationOriginKind | None, int] = {
    None: 0,
    "quest_optional": 1,
    "gift_set": 2,
    "quest_followup": 3,
    "blossom": 4,
    "narrator": 5,
    "npc_other": 6,
}
_SPECIAL_RAW_DICTS = frozenset({"quest_binoutputs", "story_quest_data", "interaction_infos"})
_GET_ID = operator.attrgetter("id")
_GET_TALK_ID = operator.attrgetter("talk_id")


@dataclass(slots=True, frozen=True)
class LinkingIndexes:
    subquest_to_quest: dict[int, int]
    anecdotes_by_storyboard: dict[int, list[int]]
    rc_by_npc: dict[int, set[int]]
    gcg_by_npc: dict[int, set[int]]
    codex_sound_to_quests: dict[int, set[int]]
    quest_sub_ids_by_quest: dict[int, set[int]]
    quest_talks_to_quests: dict[int, set[int]]
    activity_group_to_acts: dict[int, set[int]]
    npc_visible_by_talk: dict[int, set[int]]
    homeworld_event_suites: dict[int, int]


@dataclass(slots=True, frozen=True)
class _SignalRoute:
    collection_id: str
    quest_id: int | None = None
    activity_id: int | None = None
    origin_kind: ct.ConversationOriginKind | None = None
    explicit_sub_id: int | None = None
    is_post_subquest_hint: bool = False


@dataclass(slots=True)
class _LinkRef:
    priority: int
    link_source: str
    target_kind: _TargetKind
    target_id: int
    init_dialog: int | None = None
    begin_conds: tuple[dm.RawBeginCond, ...] = ()
    begin_cond_comb: str | None = None
    next_talks: tuple[int, ...] = ()
    perform_cfg: str | None = None


@dataclass(slots=True)
class CanonicalConversation:
    conv_key: str
    source_kind: ct.ConversationSourceKind
    nonempty_node_ids: frozenset[int]
    talk_id: int | None = None
    talk_type: str | None = None
    source_paths: list[str] = field(default_factory=list)
    nodes: tuple[dm.RawDialogNode, ...] = ()
    reminders: tuple[dm.RawReminder, ...] = ()
    coop_sub_id: int | None = None
    talk_lane: _TalkLane = "standard"
    links: list[_LinkRef] = field(default_factory=list)
    quest_links_by_quest: dict[int, list[dm.RawQuestTalkLink]] = field(default_factory=dict)
    finish_subs_by_quest: dict[int, set[int]] = field(default_factory=dict)
    codex_sub_by_quest: dict[int, int] = field(default_factory=dict)
    codex_pos_by_quest: dict[int, tuple[int, int]] = field(default_factory=dict)
    owner_collection_id: str = ""
    owner_link_source: str = ""
    origin_kind: ct.ConversationOriginKind | None = None
    has_dialog_chains: bool = False
    explicit_sub_id: int | None = None
    weak_sub_id: int | None = None
    is_post_subquest_hint: bool = False
    gift_suite_id: int | None = None
    origin_npc_id: int | None = None
    owner_begin_conds: tuple[dm.RawBeginCond, ...] = ()
    owner_begin_cond_comb: str | None = None
    owner_next_talks: tuple[int, ...] = ()
    secondary_activity_ids: tuple[int, ...] = ()
    unassociated_collection_id: str = ""
    default_init_dialog: int | None = None
    perform_cfg: str | None = None
    alias_talk_ids: tuple[int, ...] = ()
    beta_missing_ids: frozenset[int] = frozenset()
    has_valid: bool = False
    metadata_speaker_pairs: _Pairs = ()


class RedactedBetaAnalysis(msgspec.Struct, frozen=True):
    redacted_nodes_by_collection: dict[str, frozenset[tuple[int, int]]]
    redacted_talks_by_collection: dict[str, tuple[_Conv, ...]]
    metadata_speakers_by_collection: dict[str, frozenset[tuple[str, str]]]


@dataclass(slots=True)
class _RedState:
    beta_node_ids: frozenset[int]
    beta_reminder_ids: frozenset[int]
    full_beta_quest_ids: frozenset[int]
    normalizer: spk.SpeakerNormalizer | None
    talk_npcs: dict[int, list[int]]
    act_npcs: dict[int, list[int]]
    gd_nodes: dict[int, dm.RawDialogNode]
    rem_by_id: dict[int, dm.RawReminder]
    withheld_anec_npcs: dict[int, list[int]] = field(default_factory=lambda: defaultdict(list))
    claimed_gd: set[int] = field(default_factory=set)
    claimed_rem: set[int] = field(default_factory=set)
    emitted: list[_Conv] = field(default_factory=list)
    quest_linked_tids: dict[int, set[int]] = field(default_factory=lambda: defaultdict(set))
    cid_tids: dict[str, set[int]] = field(default_factory=lambda: defaultdict(set))
    quest_node_to_quests: dict[int, set[int]] = field(default_factory=lambda: defaultdict(set))
    quest_existing_nodes: dict[int, set[int]] = field(default_factory=lambda: defaultdict(set))


def scenery_to_activity_id(scenery_id: int, raw: _Raw) -> int | None:
    if (e := raw.quest_primary_scenery.get(scenery_id)) is None:
        return None
    if (aid := e.activity_cond_id // 1000) in raw.activities:
        return aid
    for qid in e.quest_ids:
        if (q := raw.quests.get(qid)) is not None and q.activity_id in raw.activities:
            return q.activity_id
    return None


def _talk_lane_of(path: str) -> _TalkLane:
    if path.startswith("BinOutput/Talk/FreeGroup/"):
        return "free_group"
    return "npc_other" if path.startswith("BinOutput/Talk/NpcOther/") else "standard"


def _bfs_closure(
    links: Sequence[dm.RawTalkLink], gtids: _IntSet, seeds: set[int], undir: bool
) -> set[int]:
    adj: dict[int, set[int]] = defaultdict(set)
    for lk in links:
        for nxt in lk.next_talks:
            if nxt in gtids and nxt != lk.talk_id:
                adj[lk.talk_id].add(nxt)
                if undir:
                    adj[nxt].add(lk.talk_id)
    vis, q = set(seeds), deque(seeds)
    while q:
        for nb in adj.get(q.popleft(), ()):
            if nb not in vis:
                vis.add(nb)
                q.append(nb)
    return vis


def build_linking_indexes(raw: _Raw) -> LinkingIndexes:
    sub_to_q: dict[int, int] = {}
    q_subs: dict[int, set[int]] = {}
    q_talks: dict[int, set[int]] = defaultdict(set)
    for qid in sorted(raw.quest_binoutputs):
        if qid not in raw.quests:
            continue
        qb = raw.quest_binoutputs[qid]
        q_subs[qid] = {s.sub_id for s in qb.subquests}
        for s in qb.subquests:
            sub_to_q.setdefault(s.sub_id, qid)
        for qt in qb.talks:
            q_talks[qt.talk_id].add(qid)
    anec_sb: dict[int, list[int]] = defaultdict(list)
    for aid in sorted(raw.anecdotes):
        for sb in raw.anecdotes[aid].storyboard_ids:
            anec_sb[sb].append(aid)
    by_npc: dict[int, list[dm.RawTalkLink]] = defaultdict(list)
    npc_vis: dict[int, set[int]] = defaultdict(set)
    for lk in raw.npc_group_links:
        if (nid := lk.target_id) is not None and (npc := raw.npcs.get(nid)) is not None:
            by_npc[nid].append(lk)
            if nid != PAIMON_NPC_ID and not npc.invisiable:
                npc_vis[lk.talk_id].add(nid)
    for lk in raw.talk_excel_links:
        if lk.target_id is None and lk.load_type not in ("TALK_ACTIVITY", "TALK_STORYBOARD"):
            for nid in lk.npc_ids:
                if nid != PAIMON_NPC_ID and (npc := raw.npcs.get(nid)) and not npc.invisiable:
                    npc_vis[lk.talk_id].add(nid)
    rc_npc: dict[int, set[int]] = {}
    gcg_npc: dict[int, set[int]] = {}
    rules = ((rc_npc, "RoleCombat", "ROLE_COMBAT", True), (gcg_npc, "GCG", "GCG", False))
    for nid, links in by_npc.items():
        gtids = {lk.talk_id for lk in links}
        for dst, pt, ct_, undir in rules:
            seeds = {
                lk.talk_id
                for lk in links
                if (lk.perform_cfg and pt in lk.perform_cfg)
                or any(ct_ in c.type for c in lk.begin_conds)
            }
            if seeds:
                dst[nid] = _bfs_closure(links, gtids, seeds, undir)
    cdx_s: dict[int, set[int]] = defaultdict(set)
    for qid, cq in raw.codex_quests.items():
        if qid in raw.quests:
            for cs in cq.subquests:
                for it in cs.items:
                    for d in it.dialogs:
                        if not d.is_reminder:
                            cdx_s[d.sound_id].add(qid)
    act_grp: dict[int, set[int]] = defaultdict(set)
    for lk in raw.activity_group_links:
        if lk.target_id is not None and lk.target_id in raw.activities:
            act_grp[lk.talk_id].add(lk.target_id)
    suites: dict[int, int] = {}
    for ev in raw.homeworld_events:
        if ev.talk_id is not None and ev.furniture_suit_id > 0:
            suites.setdefault(ev.talk_id, ev.furniture_suit_id)
    p1 = (sub_to_q, anec_sb, rc_npc, gcg_npc, cdx_s)
    return LinkingIndexes(*p1, q_subs, q_talks, act_grp, npc_vis, suites)


def _select_primary_npc_id(
    nodes: Sequence[dm.RawDialogNode],
    act_ids: _IntSet | None,
    npc_links: Mapping[int, dm.RawTalkLink],
    npcs: Mapping[int, dm.RawNpc],
) -> tuple[int, list[int]]:
    pool = [nid for nid in npc_links if nid != PAIMON_NPC_ID] or list(npc_links)
    if len(pool) == 1:
        return pool[0], pool
    pstr, counts = {str(nid): nid for nid in pool}, Counter[int]()
    for n in nodes:
        if (
            (act_ids is None or n.id in act_ids)
            and n.talk_role_type == spk.TALK_ROLE_NPC
            and n.talk_role_id
            and (mid := pstr.get(n.talk_role_id.strip())) is not None
        ):
            counts[mid] += 1

    def rank(nid: int) -> tuple[int, int, int, int]:
        ids = [x for x in npc_links[nid].npc_ids if x != PAIMON_NPC_ID]
        pos = ids.index(nid) if nid in ids else _MISSING_SORT_INT
        return (-counts[nid], pos, 0 if npcs[nid].is_daily else 1, nid)

    return min(pool, key=rank), pool


def _route_signal(
    link: dm.RawTalkLink, raw: _Raw, sub_to_q: Mapping[int, int], pol: _SignalPolicy
) -> _SignalRoute | None:
    conds = () if (link.begin_cond_comb or "").strip() == "LOGIC_NOT" else link.begin_conds

    def act_cond() -> _SignalRoute | None:
        hits = [
            aid
            for c in conds
            if c.type == _QUEST_COND_ACTIVITY_CLIENT_COND
            and c.param
            and ct.is_ascii_int(s := c.param[0].strip())
            and (aid := int(s)) in raw.activities
        ]
        return _SignalRoute(f"activity_talk:{(m := min(hits))}", activity_id=m) if hits else None

    def qr(
        qid: int,
        orig: ct.ConversationOriginKind,
        id0: int | None = None,
        post: bool = False,
        pref: str = "",
    ) -> _SignalRoute:
        q = raw.quests.get(qid)
        if (
            pref
            and q
            and (aid := q.activity_id) in raw.activities
            and (pref == "all" or q.quest_type == "EQ")
        ):
            assert aid is not None
            return _SignalRoute(f"activity_talk:{aid}", activity_id=aid)
        esub = id0 if id0 is not None and sub_to_q.get(id0) == qid else None
        return _SignalRoute(f"quest:{qid}", qid, None, orig, esub, post and esub is not None)

    if pol in ("activity_daily", "non_daily", "gadget") and (hit := act_cond()) is not None:
        return hit
    m = _QUEST_PERFORM_CFG_RE.search(link.perform_cfg) if link.perform_cfg else None
    pq = q0 if m is not None and (q0 := int(m.group(1))) in raw.quests else None
    if pol != "non_daily" and pq is not None:
        return qr(pq, "quest_optional", pref="all" if pol == "activity_daily" else "eq")
    if pol == "daily":
        return None
    if pol == "daily_invis" and (hit := act_cond()) is not None:
        return hit
    s2: list[tuple[int, int]] = []
    s3: list[tuple[int, int]] = []
    su, sf = do.QUEST_STATE_UNFINISHED, do.QUEST_STATE_FINISHED
    for c in conds:
        if c.type == do.QUEST_COND_STATE_EQUAL and len(c.param) >= 2:
            st, rid = c.param[1].strip(), c.param[0].strip()
            if (
                st in (su, sf)
                and ct.is_ascii_int(rid)
                and (qid := sub_to_q.get(id0 := int(rid), id0)) in raw.quests
            ):
                (s2 if st == su else s3).append((id0, qid))
    pref = "all" if pol == "activity_daily" else ""
    if s2:
        id0, qid = min(s2)
        return qr(qid, "quest_optional", id0, pref=pref)
    if pol == "non_daily" and pq is not None:
        return qr(pq, "quest_optional")
    if pol in ("activity_daily", "non_daily") and s3:
        id0, qid = max(s3, key=lambda p: (p[1], p[0]))
        orig: ct.ConversationOriginKind = (
            "quest_optional" if pol == "activity_daily" else "quest_followup"
        )
        return qr(qid, orig, id0, post=True, pref=pref)
    return None


def _infer_fg_sub(nids: _IntSet, valid_subs: _IntSet | None) -> int | None:
    if not nids or not valid_subs or len(cands := {n // 100 for n in nids}) != 1:
        return None
    cand = next(iter(cands))
    return cand if cand in valid_subs else None


def _resolve_cutscene_quest(
    tid: int | None, nids: _IntSet, raw: _Raw, idx: LinkingIndexes, qnode_qs: Mapping[int, _IntSet]
) -> tuple[int | None, int | None]:
    if nids:
        for tbl in (idx.codex_sound_to_quests, qnode_qs):
            if len(qs := {q for nid in nids for q in tbl.get(nid, ())}) == 1:
                return next(iter(qs)), None
    if tid is not None:
        for cs in (tid, tid // 100):
            if (qid := idx.subquest_to_quest.get(cs)) is not None:
                return qid, cs
        if nids:
            for cq in (tid, tid // 100, tid // 10000):
                if cq in raw.quests and all(str(n).startswith(str(cq)) for n in nids):
                    return cq, None
    return None, None


def _resolve_free_group_owner(
    tid: int | None, nids: _IntSet, raw: _Raw, idx: LinkingIndexes
) -> tuple[str | None, int | None, int | None]:
    if tid is None or tid < 1000:
        return None, None, None

    def qhit(qid: int) -> tuple[str, int, int | None]:
        return f"quest:{qid}", qid, _infer_fg_sub(nids, idx.quest_sub_ids_by_quest.get(qid))

    if (qid := idx.subquest_to_quest.get(tid)) is not None:
        return qhit(qid)
    csq = idx.codex_sound_to_quests
    if nids and len(cqs := {q for nid in nids for q in csq.get(nid, ())}) == 1:
        return qhit(next(iter(cqs)))
    if len(qts := idx.quest_talks_to_quests.get(tid, ())) == 1:
        return qhit(next(iter(qts)))
    if len(acts := idx.activity_group_to_acts.get(tid, ())) == 1:
        return f"activity_talk:{next(iter(acts))}", None, None
    if len(npcs := idx.npc_visible_by_talk.get(tid, ())) == 1:
        nid = next(iter(npcs))
        return (f"homeworld:{nid}" if nid in raw.homeworld_npcs else f"npc:{nid}"), None, None
    if nids:
        for cq in (tid, tid // 100, tid // 1000):
            if cq >= 100 and cq in raw.quests:
                qs = str(cq)
                if all((ns := str(n)).startswith(qs) and len(ns) >= len(qs) + 2 for n in nids):
                    return qhit(cq)
        matched_qs: set[int] = set()
        for nid in nids:
            if len(ns := str(nid)) in (8, 9) and (q := int(ns[:-4])) in raw.quests:
                matched_qs.add(q)
            else:
                return None, None, None
        if len(matched_qs) == 1:
            return qhit(next(iter(matched_qs)))
    return None, None, None


def _route_npc_entity(npc_id: int, raw: _Raw) -> tuple[str, int | None]:
    if npc_id in raw.homeworld_npcs:
        return f"homeworld:{npc_id}", None
    return ("talk_type:FREE", npc_id) if raw.npcs[npc_id].invisiable else (f"npc:{npc_id}", None)


def _resolve_npc_pairs(
    npc_ids: Iterable[int], npcs: Mapping[int, dm.RawNpc], norm: spk.SpeakerNormalizer
) -> set[tuple[str, str]]:
    out: set[tuple[str, str]] = set()
    for nid in npc_ids:
        if (npc := npcs.get(nid)) and npc.name_hash and any(p := norm.resolve_hash(npc.name_hash)):
            out.add(p)
    return out


def build_codex_chapter_maps(
    quest_codex: Sequence[dm.RawQuestCodexEntry],
) -> tuple[dict[int, int], dict[int, dict[int, int]]]:
    ch_by_q: dict[int, int] = {}
    sort_by_ch: dict[int, dict[int, int]] = defaultdict(dict)
    for e in quest_codex:
        ch_by_q.setdefault(e.quest_id, e.chapter_id)
        cs = sort_by_ch[e.chapter_id]
        if (prev := cs.get(e.quest_id)) is None or e.sort_order < prev:
            cs[e.quest_id] = e.sort_order
    return ch_by_q, dict(sort_by_ch)


def effective_quest_chapter_id(
    quest: dm.RawQuest,
    chapters: Mapping[int, dm.RawChapter],
    codex_chapter_by_quest: Mapping[int, int] | None = None,
) -> int | None:
    if quest.chapter_id is not None and quest.chapter_id in chapters:
        return quest.chapter_id
    if codex_chapter_by_quest and (cid := codex_chapter_by_quest.get(quest.id)) in chapters:
        return cid
    return None


def collect_claimed_pool_ids(all_convs: Sequence[_Conv]) -> tuple[set[int], set[int]]:
    gd = {n for c in all_convs if c.source_kind == "global_dialog" for n in c.nonempty_node_ids}
    rm = {n for c in all_convs if c.source_kind == "reminder" for n in c.nonempty_node_ids}
    return gd, rm


def _materialize_valid_set(
    raw: _Raw, has_key: Callable[[str], bool] | None, valid: _IntSet | None
) -> _IntSet:
    if valid is not None:
        return valid - {0} if 0 in valid else valid
    if has_key is None:
        msg = "deduplicate_and_link_conversations requires has_text_key or valid_text_hashes"
        raise ValueError(msg)
    cands = set(dm.iter_raw_content_hashes(raw))
    for qb in raw.quest_binoutputs.values():
        for s in qb.subquests:
            if s.desc_hash:
                cands.add(s.desc_hash)
            if s.step_desc_hash:
                cands.add(s.step_desc_hash)
    return frozenset(h for h in cands if h and has_key(str(h)))


def _resolve_talk_candidate(
    convs_by_tid: Mapping[int, list[_Conv]], talk_id: int, ctx: str
) -> _Conv | None:
    cands = convs_by_tid.get(talk_id)
    if not cands or len(cands) == 1:
        return cands[0] if cands else None
    if ctx == "quest":
        pref = [
            c for c in cands if any(p.startswith("BinOutput/Talk/Quest/") for p in c.source_paths)
        ]
        pref = pref or [c for c in cands if c.talk_type is None]
    elif (rule := _CONTEXT_PREFS.get(ctx)) is not None:
        pfx, exp = rule
        pref = [
            c for c in cands if c.talk_type == exp or any(p.startswith(pfx) for p in c.source_paths)
        ]
    else:
        pref = cands
    chosen = pref or cands
    return chosen[0] if len(chosen) == 1 else None


def resolve_codex_block_subquests(
    raw: _Raw, quest_id: int, block_standard_talk_ids: Sequence[Sequence[int]]
) -> list[int | None]:
    if (cq := raw.codex_quests.get(quest_id)) is None:
        return []
    sub_ord: dict[int, int] = {}
    desc_subs: dict[int, list[int]] = defaultdict(list)
    fin_subs: dict[int, set[int]] = defaultdict(set)
    act_bc: dict[int, set[int]] = defaultdict(set)
    if (qb := raw.quest_binoutputs.get(quest_id)) is not None:
        for s in qb.subquests:
            if s.sub_id in sub_ord:
                continue
            sub_ord[s.sub_id] = s.order
            if s.desc_hash is not None:
                desc_subs[s.desc_hash].append(s.sub_id)
            for fc in s.finish_conds:
                if fc.type == do.QUEST_CONTENT_COMPLETE_TALK and fc.param:
                    fin_subs[fc.param[0]].add(s.sub_id)
        for qt in qb.talks:
            if act := do.extract_mentioned_subquests(
                (qt,), do.QUEST_STATE_UNFINISHED, sub_ord.keys()
            ):
                act_bc[qt.talk_id].update(act)
    udesc = {h: sids[0] for h, sids in desc_subs.items() if len(sids) == 1}
    exact = [udesc.get(cs.title_hash) if cs.title_hash is not None else None for cs in cq.subquests]
    used_exact = {s for s in exact if s is not None}
    closed: set[int] = set()
    prev_open: int | None = None
    out: list[int | None] = []
    for bi, exact_sub in enumerate(exact):
        msub = exact_sub
        if msub is None and bi < len(block_standard_talk_ids) and block_standard_talk_ids[bi]:
            cands: Counter[int] = Counter()
            for tid in block_standard_talk_ids[bi]:
                src, w = (fs, 2) if (fs := fin_subs.get(tid)) else (act_bc.get(tid, ()), 1)
                for sid in src:
                    if sid in sub_ord and sid not in closed and sid not in used_exact:
                        cands[sid] += w
            if cands:
                msub = min(cands, key=lambda s: (-cands[s], sub_ord[s], s))
        if msub is None:
            msub = (
                prev_open
                if prev_open is not None
                else next((s for s in exact[bi + 1 :] if s is not None), None)
            )
        if prev_open is not None and msub != prev_open:
            closed.add(prev_open)
        prev_open = msub
        out.append(msub)
    return out


def resolve_codex_block_subquests_map(raw: _Raw) -> dict[int, list[int | None]]:
    if not raw.codex_quests:
        return {}
    node_tids: dict[int, list[int]] = defaultdict(list)
    std_talks = (x for x in raw.ordinary_talks if _talk_lane_of(x.source_path) == "standard")
    for t in itertools.chain(std_talks, raw.coop_talks):
        for n in t.dialog_list:
            node_tids[n.id].append(t.talk_id)
    result: dict[int, list[int | None]] = {}
    for qid in sorted(raw.codex_quests):
        if qid not in raw.quests:
            continue
        qtids: set[int] = set()
        if (qb := raw.quest_binoutputs.get(qid)) is not None:
            qtids.update(qt.talk_id for qt in qb.talks)
            for s in qb.subquests:
                for fc in s.finish_conds:
                    if fc.type == do.QUEST_CONTENT_COMPLETE_TALK and fc.param:
                        qtids.add(fc.param[0])
        btids: list[list[int]] = []
        for cs in raw.codex_quests[qid].subquests:
            bt: list[int] = []
            for it in cs.items:
                for d in it.dialogs:
                    if not d.is_reminder and (m := node_tids.get(d.sound_id)):
                        bt.extend([x for x in m if x in qtids] or m)
            btids.append(bt)
        result[qid] = resolve_codex_block_subquests(raw, qid, btids)
    return result


def _resolve_p12_winner(links: Sequence[_LinkRef], *, redacted: bool) -> _LinkRef:
    active = (
        [r for r in links if r.priority <= _PRIO_GRP]
        or [r for r in links if r.priority == _PRIO_FIN]
        or [r for r in links if r.priority == _PRIO_EXC]
        or list(links)
    )
    best: dict[tuple[_TargetKind, int], _LinkRef] = {}
    ordered = (
        sorted(active, key=lambda r: (r.priority, r.init_dialog is None)) if redacted else active
    )
    for ref in ordered:
        tkey = (ref.target_kind, ref.target_id)
        if (prev := best.get(tkey)) is None:
            best[tkey] = ref
            continue
        pk = (prev.priority, not prev.init_dialog, prev.link_source)
        rk = (ref.priority, not ref.init_dialog, ref.link_source)
        w, lo = (prev, ref) if redacted or pk <= rk else (ref, prev)
        cb = w.begin_cond_comb if w.begin_conds or not lo.begin_conds else lo.begin_cond_comb
        id_ = w.init_dialog if w.init_dialog is not None else lo.init_dialog
        bc = w.begin_conds or lo.begin_conds
        nt, pc = w.next_talks or lo.next_talks, w.perform_cfg or lo.perform_cfg
        best[tkey] = _LinkRef(
            w.priority, w.link_source, w.target_kind, w.target_id, id_, bc, cb, nt, pc
        )
    return min(best.values(), key=lambda r: (_TARGET_RANK[r.target_kind], r.priority, r.target_id))


def _link_from_tl(pr: int, src: str, k: _TargetKind, tgt: int, tl: dm.RawTalkLink) -> _LinkRef:
    t = (tl.init_dialog, tl.begin_conds, tl.begin_cond_comb, tl.next_talks, tl.perform_cfg)
    return _LinkRef(pr, src, k, tgt, *t)


class _Linker:
    def __init__(
        self, raw: _Raw, vs: _IntSet, idx: LinkingIndexes, *, for_base: bool, red: _RedState | None
    ) -> None:
        self.raw, self.valid_set, self.idx = raw, vs, idx
        self.for_base, self.red = for_base, red
        self.conv_by_key: dict[str, _Conv] = {}
        self.std_by_tid: dict[int, list[_Conv]] = defaultdict(list)
        self.std_convs: list[_Conv] = []
        self.fg_convs: list[_Conv] = []
        self.npco_convs: list[_Conv] = []
        self.quest_node_sets: set[frozenset[int]] = set()

    def _talk(self, tid: int, ctx: str) -> _Conv | None:
        return _resolve_talk_candidate(self.std_by_tid, tid, ctx)

    def _free_talk(self, tid: int, ctx: str) -> _Conv | None:
        c = self._talk(tid, ctx)
        return c if c is not None and not c.owner_collection_id else None

    def _red_eff(self, c: _Conv, qid: int) -> frozenset[int]:
        assert self.red is not None
        return c.nonempty_node_ids if qid in self.red.full_beta_quest_ids else c.beta_missing_ids

    def _all_nids(self, c: _Conv) -> frozenset[int]:
        if self.red is None:
            return c.nonempty_node_ids
        return frozenset(n.id for n in c.nodes if n.content_hash is not None)

    def _split_red(
        self, nodes: Sequence[dm.RawDialogNode]
    ) -> tuple[frozenset[int], frozenset[int], bool]:
        assert self.red is not None
        vs = self.valid_set
        act = frozenset(
            n.id for n in nodes if n.content_hash is not None and n.content_hash not in vs
        )
        return act, act & self.red.beta_node_ids, any(n.content_hash in vs for n in nodes)

    def _prep_nodes(
        self, nodes: Sequence[dm.RawDialogNode]
    ) -> tuple[frozenset[int], frozenset[int]] | None:
        if self.red is not None:
            return frozenset(n.id for n in nodes), frozenset()
        if not (act := frozenset(n.id for n in nodes if n.content_hash in self.valid_set)):
            return None
        return (act if len(act) == len(nodes) else frozenset(n.id for n in nodes)), act

    def _rec_red_q(self, qid: int, nids: _IntSet, c: _Conv | None = None) -> None:
        assert self.red is not None
        self.red.quest_existing_nodes[qid].update(nids)
        for nid in nids:
            self.red.quest_node_to_quests[nid].add(qid)
        if c is not None and c.talk_id is not None:
            self.red.quest_linked_tids[qid].add(c.talk_id)
            if not c.has_valid:
                self.red.cid_tids[f"quest:{qid}"].add(c.talk_id)

    def _red_meta(
        self, tid: int | None, qls: Sequence[dm.RawQuestTalkLink] = (), extra: Sequence[int] = ()
    ) -> _Pairs:
        assert self.red is not None
        if self.red.normalizer is None or tid is None:
            return ()
        nids = [*(n for ql in qls for n in ql.npc_ids), *self.red.talk_npcs.get(tid, ()), *extra]
        if not nids:
            return ()
        return tuple(
            sorted(_resolve_npc_pairs(dict.fromkeys(nids), self.raw.npcs, self.red.normalizer))
        )

    def _emit_red(
        self, c: _Conv, cid: str, eff: frozenset[int], lk: _AnyLink | None = None, meta: _Pairs = ()
    ) -> None:
        assert self.red is not None
        c.owner_collection_id, c.nonempty_node_ids, c.metadata_speaker_pairs = cid, eff, meta
        if lk is not None:
            c.default_init_dialog, c.perform_cfg = lk.init_dialog, lk.perform_cfg
        else:
            c.perform_cfg = None
        self.red.emitted.append(c)

    def _emit_red_q(
        self,
        c: _Conv,
        qid: int,
        lk: _AnyLink | None = None,
        qls: Sequence[dm.RawQuestTalkLink] = (),
        ex: Sequence[int] = (),
    ) -> None:
        if not (eff := self._red_eff(c, qid)):
            self._rec_red_q(qid, c.nonempty_node_ids)
            return
        self._rec_red_q(qid, c.nonempty_node_ids, c)
        self._emit_red(c, f"quest:{qid}", eff, lk, self._red_meta(c.talk_id, qls, ex))

    def _emit_red_act(
        self, c: _Conv, aid: int, lk: _AnyLink | None = None, ex: Sequence[int] = ()
    ) -> None:
        assert self.red is not None
        if not c.beta_missing_ids:
            return
        cid = f"activity_talk:{aid}"
        if c.talk_id is not None:
            self.red.cid_tids[cid].add(c.talk_id)
        if ex:
            self.red.act_npcs[aid].extend(ex)
        self._emit_red(c, cid, c.beta_missing_ids, lk, self._red_meta(c.talk_id, extra=ex))

    def _claim_norm(self, c: _Conv, cid: str, src: str, lk: _AnyLink) -> None:
        c.owner_collection_id, c.owner_link_source = cid, src
        c.default_init_dialog, c.perform_cfg = lk.init_dialog, lk.perform_cfg
        c.owner_begin_conds, c.owner_begin_cond_comb = lk.begin_conds, lk.begin_cond_comb
        c.owner_next_talks = lk.next_talks
        if cid.startswith("talk_type:"):
            c.unassociated_collection_id = cid

    def _assign_ent(
        self, c: _Conv, cid: str, src: str, lk: dm.RawTalkLink, ex: tuple[int, ...] = ()
    ) -> None:
        if self.red is not None:
            c.owner_collection_id = "__claimed__"
            if c.beta_missing_ids:
                self._emit_red(c, cid, c.beta_missing_ids, lk, self._red_meta(c.talk_id, extra=ex))
            return
        self._claim_norm(c, cid, src, lk)

    def _assign_sig(
        self, c: _Conv, r: _SignalRoute, src: str, lk: dm.RawTalkLink, ex: tuple[int, ...] = ()
    ) -> None:
        if self.red is not None:
            c.owner_collection_id = "__claimed__"
            if r.activity_id is not None:
                self._emit_red_act(c, r.activity_id, lk, ex)
            elif r.quest_id is not None:
                c.explicit_sub_id = r.explicit_sub_id
                self._emit_red_q(c, r.quest_id, lk, ex=ex)
            return
        self._claim_norm(c, r.collection_id, src, lk)
        c.origin_kind, c.explicit_sub_id = r.origin_kind, r.explicit_sub_id
        c.is_post_subquest_hint = r.is_post_subquest_hint

    def _ingest_ordinary_talks(self) -> None:
        by_sig: dict[tuple[int, _TalkLane, frozenset[int]], _Conv] = {}
        key_counts: Counter[int] = Counter()
        q_by_tid: dict[int, list[frozenset[int]]] = defaultdict(list)
        deferred: list[tuple[dm.RawTalk, _TalkLane]] = []
        red = self.red

        def process(t: dm.RawTalk, lane: _TalkLane) -> None:
            if not (nodes := t.dialog_list) or (prep := self._prep_nodes(nodes)) is None:
                return
            raw_ids, act = prep
            if lane == "standard" and t.source_path.startswith("BinOutput/Talk/Quest/"):
                self.quest_node_sets.add(raw_ids)
                q_by_tid[t.talk_id].append(raw_ids)
            elif lane == "free_group" and any(raw_ids <= q for q in q_by_tid.get(t.talk_id, ())):
                return
            if red is not None:
                act, bm, hv = self._split_red(nodes)
                if not act or (not bm and not (red.full_beta_quest_ids and lane != "npc_other")):
                    return
            else:
                bm, hv = frozenset[int](), True
            sig = (t.talk_id, lane, raw_ids)
            if (ex := by_sig.get(sig)) is not None:
                ex.source_paths.append(t.source_path)
                if ex.talk_type is None and t.talk_type is not None:
                    ex.talk_type = t.talk_type
                return
            cnt = key_counts[t.talk_id]
            key_counts[t.talk_id] = cnt + 1
            ck = f"talk:{t.talk_id}:{min(raw_ids)}:{cnt}"
            b = (ck, "talk", act, t.talk_id, t.talk_type, [t.source_path], nodes)
            conv = CanonicalConversation(*b, talk_lane=lane, beta_missing_ids=bm, has_valid=hv)
            by_sig[sig] = self.conv_by_key[ck] = conv
            if lane == "standard":
                self.std_by_tid[t.talk_id].append(conv)
                self.std_convs.append(conv)
            else:
                (self.fg_convs if lane == "free_group" else self.npco_convs).append(conv)

        key_t = operator.attrgetter("talk_id", "source_path")
        for talk in sorted(self.raw.ordinary_talks, key=key_t):
            if (lane := _talk_lane_of(talk.source_path)) == "standard":
                process(talk, lane)
            else:
                deferred.append((talk, lane))
        for talk, lane in deferred:
            process(talk, lane)

    def _ingest_coop_talks(self) -> None:
        seen: set[tuple[int, frozenset[int]]] = set()
        red, raw = self.red, self.raw
        ordered = sorted(
            raw.coop_talks, key=lambda x: (x.coop_sub_id or 0, x.talk_id, x.source_path)
        )
        for t in ordered:
            if not (nodes := t.dialog_list) or t.coop_sub_id is None:
                continue
            if (prep := self._prep_nodes(nodes)) is None:
                continue
            raw_ids, act = prep
            if raw_ids in self.quest_node_sets or (sig := (t.coop_sub_id, raw_ids)) in seen:
                continue
            seen.add(sig)
            if red is not None:
                act, bm, hv = self._split_red(nodes)
                if not act:
                    continue
            else:
                bm, hv = frozenset[int](), True
            qid, ck = t.coop_sub_id // 100, f"coop:{t.coop_sub_id}:{t.talk_id}:{min(raw_ids)}"
            b = (ck, "talk", act, t.talk_id, "COOP", [t.source_path], nodes)
            conv = CanonicalConversation(
                *b, coop_sub_id=t.coop_sub_id, beta_missing_ids=bm, has_valid=hv
            )
            if red is not None:
                if qid in raw.quests:
                    self._emit_red_q(conv, qid)
                elif bm:
                    self._emit_red(conv, "talk_type:OTHER", bm, meta=self._red_meta(conv.talk_id))
            else:
                if qid in raw.quests:
                    conv.links.append(_LinkRef(_PRIO_QT, "coop", "quest", qid))
                else:
                    msg = (
                        "Coop talk %d (%s) references missing quest %d; routing to talk_type:OTHER"
                    )
                    logger.warning(msg, t.talk_id, t.source_path, qid)
                self.conv_by_key[ck] = conv

    def _attach_primary_talk_links(self) -> None:
        raw, idx, red = self.raw, self.idx, self.red
        for qid in sorted(raw.quest_binoutputs):
            if qid not in raw.quests:
                continue
            qb = raw.quest_binoutputs[qid]
            for ql in qb.talks:
                if (conv := self._talk(ql.talk_id, "quest")) is None:
                    continue
                if not self.for_base:
                    conv.quest_links_by_quest.setdefault(qid, []).append(ql)
                id_, pc = ql.init_dialog, ql.perform_cfg
                conv.links.append(
                    _LinkRef(_PRIO_QT, "quest_talk", "quest", qid, id_, perform_cfg=pc)
                )
            for s in qb.subquests:
                for fc in s.finish_conds:
                    if (
                        fc.type == do.QUEST_CONTENT_COMPLETE_TALK
                        and fc.param
                        and (conv := self._talk(fc.param[0], "quest")) is not None
                    ):
                        if not self.for_base:
                            conv.finish_subs_by_quest.setdefault(qid, set()).add(s.sub_id)
                        conv.links.append(_LinkRef(_PRIO_FIN, "finish_cond", "quest", qid))

        def add_r(
            tl: dm.RawTalkLink, ctx: str, pr: int, src: str, k: _TargetKind, tgts: Sequence[int]
        ) -> None:
            if (conv := self._talk(tl.talk_id, ctx)) is not None:
                conv.links.extend(_link_from_tl(pr, src, k, t, tl) for t in tgts)

        for tl in raw.storyboard_group_links:
            if tl.target_id is not None and (aids := idx.anecdotes_by_storyboard.get(tl.target_id)):
                add_r(tl, "anecdote", _PRIO_GRP, "storyboard_group", "anecdote", aids)
        for tl in raw.activity_group_links:
            if (tid := tl.target_id) is not None and tid in raw.activities:
                add_r(tl, "activity", _PRIO_GRP, "activity_group", "activity", (tid,))
        for tl in raw.scenery_group_links:
            if (
                tl.target_id is not None
                and (aid := scenery_to_activity_id(tl.target_id, raw)) is not None
            ):
                add_r(tl, "scenery", _PRIO_GRP, "scenery_group", "activity", (aid,))
        for tl in raw.gadget_group_links:
            if (tid := tl.target_id) is not None and tid in raw.quests:
                add_r(tl, "gadget", _PRIO_GRP, "gadget_group", "quest", (tid,))
        for tl in raw.talk_excel_links:
            if tl.load_type == "TALK_ACTIVITY":
                if (tid := tl.target_id) is not None and tid in raw.activities:
                    add_r(tl, "activity", _PRIO_EXC, "talk_excel", "activity", (tid,))
            elif tl.load_type == "TALK_STORYBOARD":
                if tl.anecdote_cond_ids and (c := self._talk(tl.talk_id, "anecdote")):
                    for aid in tl.anecdote_cond_ids:
                        if aid in raw.anecdotes:
                            c.links.append(
                                _link_from_tl(_PRIO_EXC, "talk_excel", "anecdote", aid, tl)
                            )
                        elif red is not None and not c.has_valid and c.beta_missing_ids:
                            red.withheld_anec_npcs[aid].extend(tl.npc_ids)
                            c.links.append(
                                _link_from_tl(_PRIO_EXC, "talk_excel", "withheld_anecdote", aid, tl)
                            )
            elif (tid := tl.target_id) is not None and tid in raw.quests:
                add_r(tl, "quest", _PRIO_EXC, "talk_excel", "quest", (tid,))

    def _merge_quest_dialog_components(self) -> list[_Conv]:
        raw, red, valid = self.raw, self.red, self.valid_set
        quest_std: dict[int, list[_Conv]] = defaultdict(list)
        if not self.for_base:
            for c in self.conv_by_key.values():
                if c.source_kind != "talk" or c.talk_lane != "standard":
                    continue
                if any(r.target_kind in ("anecdote", "withheld_anecdote") for r in c.links):
                    continue
                for qid in {r.target_id for r in c.links if r.target_kind == "quest"}:
                    quest_std[qid].append(c)
        standalone: list[_Conv] = []
        for qid in sorted(raw.quest_binoutputs):
            if qid not in raw.quests or not (qb := raw.quest_binoutputs[qid]).dialog_list:
                continue
            if red is None:
                act_ids = frozenset(n.id for n in qb.dialog_list if n.content_hash in valid)
            else:
                full, bn = qid in red.full_beta_quest_ids, red.beta_node_ids
                act_ids = frozenset(
                    n.id
                    for n in qb.dialog_list
                    if n.content_hash not in valid
                    and n.content_hash is not None
                    and (n.id in bn or full)
                )
            if not act_ids:
                continue
            by_node: dict[int, set[str]] = defaultdict(set)
            out_to: dict[int, set[str]] = defaultdict(set)
            by_init: dict[int, set[str]] = defaultdict(set)
            if self.for_base:
                parts: list[tuple[tuple[dm.RawDialogNode, ...], frozenset[int]]] = [((), act_ids)]
            else:
                q_std = quest_std.get(qid, ())
                q_keys = {c.conv_key for c in q_std}
                for c in q_std:
                    for n in c.nodes:
                        by_node[n.id].add(c.conv_key)
                        for nxt in n.next_dialogs:
                            out_to[nxt].add(c.conv_key)
                for ql in qb.talks:
                    if ql.init_dialog is not None:
                        c = _resolve_talk_candidate(self.std_by_tid, ql.talk_id, "quest")
                        if c is not None and c.conv_key in q_keys:
                            by_init[ql.init_dialog].add(c.conv_key)
                parts = do.partition_dialog_components(qb.dialog_list, act_ids)
            for cnodes, cactive in parts:
                adj_tgts: set[str] = set()
                prec: set[str] = set()
                for n in cnodes:
                    for h in (by_init.get(n.id), *(by_node.get(nxt) for nxt in n.next_dialogs)):
                        if h:
                            adj_tgts.update(h)
                            prec.update(h)
                    if h := out_to.get(n.id):
                        adj_tgts.update(h)
                if len(adj_tgts) == 1:
                    tc = self.conv_by_key[tck := next(iter(adj_tgts))]
                    ex_ids = {n.id for n in tc.nodes}
                    if extra := tuple(n for n in cnodes if n.id not in ex_ids):
                        tc.nodes = (*extra, *tc.nodes) if tck in prec else (*tc.nodes, *extra)
                        for n in extra:
                            by_node[n.id].add(tck)
                            for nxt in n.next_dialogs:
                                out_to[nxt].add(tck)
                    tc.nonempty_node_ids |= cactive
                    if red is not None and (cb := cactive & red.beta_node_ids):
                        tc.beta_missing_ids |= cb
                    continue
                ck = f"quest_dialog:{qid}:{min(cactive)}"
                paths = [] if self.for_base else [f"BinOutput/Quest/{qid}.json"]
                lks = [_LinkRef(_PRIO_QD, "quest_dialog", "quest", qid)]
                conv = CanonicalConversation(
                    ck, "quest_dialog", cactive, source_paths=paths, nodes=cnodes, links=lks
                )
                if red is None:
                    self.conv_by_key[ck] = conv
                standalone.append(conv)
        return standalone

    def _apply_codex_links(self, standalone_qds: Sequence[_Conv]) -> None:
        raw, red, valid = self.raw, self.red, self.valid_set
        if not raw.codex_quests:
            return
        csids: set[int] = set()
        crids: set[int] = set()
        for qid, cq in raw.codex_quests.items():
            if qid in raw.quests:
                for cs in cq.subquests:
                    for it in cs.items:
                        for d in it.dialogs:
                            (crids if d.is_reminder else csids).add(d.sound_id)
        convs_by_node: dict[int, list[_Conv]] = defaultdict(list)
        if csids:
            for c in self.conv_by_key.values():
                ok_fg = c.talk_lane == "free_group" and c.talk_id is not None and c.talk_id >= 1000
                elig = (c.source_kind == "quest_dialog" and red is None) or (
                    c.source_kind == "talk" and (c.talk_lane == "standard" or ok_fg)
                )
                if elig and not csids.isdisjoint(c.nonempty_node_ids):
                    for nid in c.nonempty_node_ids & csids:
                        convs_by_node[nid].append(c)
        qdialogs_by_qn: dict[tuple[int, int], list[_Conv]] = defaultdict(list)
        if red is not None:
            for qd in standalone_qds:
                qid = qd.links[0].target_id
                for nid in qd.nonempty_node_ids:
                    qdialogs_by_qn[(qid, nid)].append(qd)
            gd_map, rem_map = red.gd_nodes, red.rem_by_id
            seen_gd, seen_rem = red.claimed_gd, red.claimed_rem
        else:
            gd_src = raw.global_dialog_nodes if csids else ()
            gd_map = {n.id: n for n in gd_src if n.id in csids and n.content_hash in valid}
            rem_src = raw.reminders if crids else ()
            rem_map = {r.id: r for r in rem_src if r.id in crids and r.content_hash in valid}
            seen_gd, seen_rem = set[int](), set[int]()

        def mat_run(
            qid: int, si: int, msub: int | None, run: Sequence[_CodexRunItem], is_gd: bool
        ) -> None:
            claimed = seen_gd if is_gd else seen_rem
            ord_ids: list[int] = []
            seen: set[int] = set()
            xnext: dict[int, list[int]] = defaultdict(list)
            f_item = {iid: nids[0] for _, iid, _, nids in run if nids} if is_gd else {}
            for _, _, next_iids, node_ids in run:
                if not (uids := [n for n in dict.fromkeys(node_ids) if n not in claimed]):
                    continue
                for nid in uids:
                    if nid not in seen:
                        seen.add(nid)
                        ord_ids.append(nid)
                if is_gd:
                    for a, b in itertools.pairwise(uids):
                        if b not in xnext[a]:
                            xnext[a].append(b)
                    ln = uids[-1]
                    for ni in next_iids:
                        if (tn := f_item.get(ni)) is not None and tn != ln and tn not in xnext[ln]:
                            xnext[ln].append(tn)
            if not ord_ids:
                return
            claimed.update(ord_ids)
            rids, rep = frozenset(ord_ids), msgspec.structs.replace
            if is_gd:
                nodes = tuple(
                    rep(
                        o := gd_map[n],
                        next_dialogs=tuple(
                            dict.fromkeys(
                                t for t in (*o.next_dialogs, *xnext.get(n, ())) if t in rids
                            )
                        ),
                    )
                    for n in ord_ids
                )
                rems: tuple[dm.RawReminder, ...] = ()
            else:
                n_ord = len(ord_ids)
                nodes = ()
                rems = tuple(
                    rep(rem_map[r], next_reminder_id=ord_ids[i + 1] if i + 1 < n_ord else None)
                    for i, r in enumerate(ord_ids)
                )
            ck = f"{'codex_gd' if is_gd else 'codex_rem'}:{qid}:{min(ord_ids)}"
            sk: ct.ConversationSourceKind = "global_dialog" if is_gd else "reminder"
            conv = CanonicalConversation(ck, sk, rids, nodes=nodes, reminders=rems)
            conv.links.append(_LinkRef(_PRIO_CDX, "codex_quest", "quest", qid, ord_ids[0]))
            conv.default_init_dialog = ord_ids[0]
            if not self.for_base:
                conv.source_paths.append(f"BinOutput/CodexQuest/{qid}.json")
                if msub is not None:
                    conv.codex_sub_by_quest[qid] = msub
                conv.codex_pos_by_quest[qid] = (si, run[0][0])
            if red is not None:
                self._emit_red(conv, f"quest:{qid}", conv.nonempty_node_ids)
            else:
                self.conv_by_key[ck] = conv

        def unlinked_key(c: _Conv) -> tuple[int, int, int, str]:
            tid = (c.talk_id or 0) if red is not None else 0
            tail = c.source_paths[0] if red is not None else c.conv_key
            return (_TALK_LANE_RANK[c.talk_lane], -len(c.nonempty_node_ids), tid, tail)

        def part_runs(items: Sequence[_CodexRunItem]) -> list[list[_CodexRunItem]]:
            if not items:
                return []
            by_id: dict[int, int] = {}
            for i, (_, iid, _, _) in enumerate(items):
                by_id.setdefault(iid, i)
            adj = {
                i: [ni for nxt in nids if (ni := by_id.get(nxt)) is not None and ni != i]
                for i, (_, _, nids, _) in enumerate(items)
            }
            comps = do.weakly_connected_components(set(range(len(items))), adj)
            return [[items[i] for i in comp] for comp in comps]

        for qid in sorted(raw.codex_quests):
            if qid not in raw.quests:
                continue
            is_full = red is not None and qid in red.full_beta_quest_ids
            cq = raw.codex_quests[qid]
            blocks: list[
                tuple[list[_Conv], list[int], list[_CodexRunItem], list[_CodexRunItem]]
            ] = []
            for sub_idx, cs in enumerate(cq.subquests):
                hits: list[_Conv] = []
                std_tids: list[int] = []
                gd_items: list[_CodexRunItem] = []
                rem_items: list[_CodexRunItem] = []
                for i_ord, it in enumerate(cs.items):
                    igd: list[int] = []
                    irem: list[int] = []
                    for d in it.dialogs:
                        sid = d.sound_id
                        if d.is_reminder:
                            if (
                                sid in rem_map
                                and sid not in seen_rem
                                and (red is None or is_full or sid in red.beta_reminder_ids)
                            ):
                                irem.append(sid)
                        elif red is not None and (mqds := qdialogs_by_qn.get((qid, sid))):
                            for qd in mqds:
                                qd.codex_pos_by_quest.setdefault(qid, (sub_idx, i_ord))
                                hits.append(qd)
                        elif matched := convs_by_node.get(sid):
                            tgts = [
                                c
                                for c in matched
                                if any(
                                    r.target_kind == "quest" and r.target_id == qid for r in c.links
                                )
                            ]
                            if not tgts and (unl := [c for c in matched if not c.links]):
                                ch = min(unl, key=unlinked_key)
                                ch.links.append(_LinkRef(_PRIO_CDX, "codex_quest", "quest", qid))
                                tgts = [ch]
                            if not self.for_base:
                                for c in tgts:
                                    c.codex_pos_by_quest.setdefault(qid, (sub_idx, i_ord))
                                    hits.append(c)
                                    if (
                                        c.source_kind == "talk"
                                        and c.talk_lane == "standard"
                                        and c.talk_id is not None
                                    ):
                                        std_tids.append(c.talk_id)
                        elif (
                            sid in gd_map
                            and sid not in seen_gd
                            and (red is None or is_full or sid in red.beta_node_ids)
                        ):
                            igd.append(sid)
                    if igd:
                        gd_items.append((i_ord, it.item_id, it.next_item_ids, igd))
                    if irem:
                        rem_items.append((i_ord, it.item_id, it.next_item_ids, irem))
                blocks.append((hits, std_tids, gd_items, rem_items))
            bsubs = (
                [None] * len(cq.subquests)
                if self.for_base
                else resolve_codex_block_subquests(raw, qid, [b[1] for b in blocks])
            )
            for sub_idx, (hits, _, gd_items, rem_items) in enumerate(blocks):
                msub = bsubs[sub_idx]
                if not self.for_base and msub is not None:
                    for c in hits:
                        c.codex_sub_by_quest.setdefault(qid, msub)
                for items, is_gd in ((gd_items, True), (rem_items, False)):
                    for run in part_runs(items):
                        mat_run(qid, sub_idx, msub, run, is_gd)

    def _route_entity_and_group_talks(self) -> None:
        raw, idx, red = self.raw, self.idx, self.red
        for tl in raw.furniture_group_links:
            if (fid := tl.target_id) in raw.homeworld_furniture and (
                c := self._free_talk(tl.talk_id, "furniture")
            ):
                self._assign_ent(c, f"homeworld:furniture:{fid}", "furniture_group", tl)
                if red is not None:
                    c.perform_cfg = None
        npc_links: dict[str, dict[int, dm.RawTalkLink]] = defaultdict(dict)
        for tl in raw.npc_group_links:
            if (
                (nid := tl.target_id) is not None
                and nid in raw.npcs
                and (c := self._free_talk(tl.talk_id, "npc"))
            ):
                npc_links[c.conv_key].setdefault(nid, tl)
        deferred_npcs: list[tuple[_Conv, int, dm.RawTalkLink]] = []
        for ck, nlinks in npc_links.items():
            conv = self.conv_by_key[ck]
            act = None if red is not None else conv.nonempty_node_ids
            pid, pool = _select_primary_npc_id(conv.nodes, act, nlinks, raw.npcs)
            plink = nlinks[pid]
            if pid in raw.homeworld_npcs:
                self._assign_ent(conv, f"homeworld:{pid}", "npc_group", plink, (pid,))
                if (
                    red is None
                    and conv.talk_id is not None
                    and (sid := idx.homeworld_event_suites.get(conv.talk_id))
                ):
                    conv.origin_kind, conv.gift_suite_id = "gift_set", sid
            elif conv.talk_id is not None and conv.talk_id in idx.rc_by_npc.get(pid, ()):
                self._assign_ent(conv, f"role_combat:{pid}", "npc_group", plink, (pid,))
            elif conv.talk_id is not None and conv.talk_id in idx.gcg_by_npc.get(pid, ()):
                self._assign_ent(conv, f"gcg:{pid}", "npc_group", plink, (pid,))
            else:
                pnpc = raw.npcs[pid]
                if pnpc.is_activity_daily_npc:
                    policy: _SignalPolicy = "activity_daily"
                elif all(not raw.npcs[nid].is_daily for nid in pool):
                    policy = "non_daily"
                else:
                    policy = "daily_invis" if pnpc.invisiable else "daily"
                if (route := _route_signal(plink, raw, idx.subquest_to_quest, policy)) is not None:
                    self._assign_sig(conv, route, "npc_group", plink, (pid,))
                else:
                    deferred_npcs.append((conv, pid, plink))

        def gkey(x: dm.RawTalkLink) -> tuple[int, int, int]:
            g = x.group_id if x.group_id is not None else _MISSING_SORT_INT
            return (x.talk_id, g, x.config_id if x.config_id is not None else _MISSING_SORT_INT)

        fb_gadgets: list[dm.RawTalkLink] = []
        g_raw = [
            lk
            for lk in raw.gadget_group_links
            if lk.target_id is None or lk.target_id not in raw.quests
        ]
        for tl in sorted(g_raw, key=gkey):
            if (conv := self._free_talk(tl.talk_id, "gadget")) is None:
                continue
            if (route := _route_signal(tl, raw, idx.subquest_to_quest, "gadget")) is not None:
                self._assign_sig(conv, route, "gadget_group", tl)
            else:
                fb_gadgets.append(tl)
        for tl in sorted(raw.blossom_group_links, key=_GET_TALK_ID):
            if (conv := self._free_talk(tl.talk_id, "blossom")) is None:
                continue
            vnpcs = [nid for nid in tl.npc_ids if nid in raw.npcs]
            if chosen := [nid for nid in vnpcs if nid != PAIMON_NPC_ID] or vnpcs:
                cid, onpc = _route_npc_entity(chosen[0], raw)
                self._assign_ent(conv, cid, "blossom_group", tl, (chosen[0],))
                if red is None:
                    conv.origin_kind, conv.origin_npc_id = "blossom", onpc
        for conv, pid, plink in deferred_npcs:
            if not conv.owner_collection_id:
                cid, onpc = _route_npc_entity(pid, raw)
                self._assign_ent(conv, cid, "npc_group", plink, (pid,))
                if red is None:
                    conv.origin_npc_id = onpc
        for tl in fb_gadgets:
            if conv := self._free_talk(tl.talk_id, "gadget"):
                self._assign_ent(conv, "talk_type:GADGET", "gadget_group", tl)

    def run(self) -> list[_Conv]:
        raw, red = self.raw, self.red
        self._ingest_ordinary_talks()
        if red is None:
            self._ingest_coop_talks()
        self._attach_primary_talk_links()
        standalone_qds = self._merge_quest_dialog_components()
        self._apply_codex_links(standalone_qds)

        for c in self.npco_convs:
            if red is not None and not c.beta_missing_ids:
                continue
            tid = c.talk_id
            has_npc = tid is not None and tid in raw.npcs
            cid, onpc = (
                _route_npc_entity(tid, raw)
                if has_npc and tid is not None
                else ("talk_type:OTHER", None)
            )
            if red is not None:
                meta: _Pairs = ()
                if has_npc and tid is not None and red.normalizer:
                    meta = tuple(sorted(_resolve_npc_pairs((tid,), raw.npcs, red.normalizer)))
                self._emit_red(c, cid, c.beta_missing_ids, meta=meta)
            else:
                c.owner_collection_id, c.owner_link_source = (
                    cid,
                    ("npc_other" if has_npc else "unassociated"),
                )
                if has_npc:
                    c.origin_kind, c.origin_npc_id = "npc_other", onpc
                if cid.startswith("talk_type:"):
                    c.unassociated_collection_id = cid

        for c in self.std_convs if red is not None else list(self.conv_by_key.values()):
            if c.owner_collection_id or not c.links:
                continue
            w = _resolve_p12_winner(c.links, redacted=red is not None)
            if red is not None:
                c.owner_collection_id = "__claimed__"
                if w.target_kind == "quest":
                    self._emit_red_q(c, w.target_id, w, c.quest_links_by_quest.get(w.target_id, ()))
                elif w.target_kind == "activity":
                    self._emit_red_act(c, w.target_id, w)
                elif c.beta_missing_ids and (w.target_kind == "anecdote" or not c.has_valid):
                    cid_a = f"anecdote:{w.target_id}"
                    if w.target_kind == "anecdote" and not c.has_valid and c.talk_id is not None:
                        red.cid_tids[cid_a].add(c.talk_id)
                    self._emit_red(c, cid_a, c.beta_missing_ids, w, self._red_meta(c.talk_id))
            else:
                if w.target_kind == "quest" and (
                    sec := sorted({r.target_id for r in c.links if r.target_kind == "activity"})
                ):
                    c.secondary_activity_ids = tuple(sec)
                c.links, c.unassociated_collection_id = [w], ""
                self._claim_norm(
                    c, f"{_TARGET_PREFIX[w.target_kind]}:{w.target_id}", w.link_source, w
                )

        self._route_entity_and_group_talks()
        if red is not None:
            self._ingest_coop_talks()
            for qd in standalone_qds:
                qid = qd.links[0].target_id
                self._rec_red_q(qid, qd.nonempty_node_ids)
                self._emit_red(qd, f"quest:{qid}", qd.nonempty_node_ids)

        dropped, q_existing = self._route_cutscenes()
        self._route_free_groups(q_existing, dropped)
        if red is None:
            for dk in dropped:
                self.conv_by_key.pop(dk, None)
        pool = self.std_convs if red is not None else list(self.conv_by_key.values())
        for c in pool:
            if c.owner_collection_id:
                continue
            is_g = c.talk_type == "GADGET" or any(
                p.startswith("BinOutput/Talk/Gadget/") for p in c.source_paths
            )
            tt = "talk_type:GADGET" if is_g else "talk_type:OTHER"
            if red is not None:
                if c.beta_missing_ids:
                    self._emit_red(c, tt, c.beta_missing_ids, meta=self._red_meta(c.talk_id))
            else:
                c.owner_collection_id = c.unassociated_collection_id = tt
                c.owner_link_source, c.default_init_dialog = "unassociated", None
        if red is not None:
            if ug := frozenset(
                n for n in red.gd_nodes if n not in red.claimed_gd and n in red.beta_node_ids
            ):
                gc = CanonicalConversation(
                    "global_dialog", "global_dialog", ug, nodes=raw.global_dialog_nodes
                )
                self._emit_red(gc, "global_dialog", ug)
            if ur := frozenset(
                r for r in red.rem_by_id if r not in red.claimed_rem and r in red.beta_reminder_ids
            ):
                rc = CanonicalConversation("reminder", "reminder", ur, reminders=raw.reminders)
                self._emit_red(rc, "reminder", ur)
            return red.emitted
        return pool

    def _route_cutscenes(self) -> tuple[set[str], dict[int, set[int]]]:
        raw, idx, red, dropped = self.raw, self.idx, self.red, set[str]()
        src = self.std_convs if red is not None else self.conv_by_key.values()
        cutscenes = [
            c
            for c in src
            if not c.owner_collection_id
            and c.talk_lane == "standard"
            and any(p.startswith("BinOutput/Talk/Cutscene/") for p in c.source_paths)
        ]
        if red is None:
            cs_nids: _IntSet = (
                {n for c in cutscenes for n in c.nonempty_node_ids} if cutscenes else frozenset()
            )
            qnode_to_qs: dict[int, set[int]] = defaultdict(set)
            q_existing: dict[int, set[int]] = defaultdict(set)
            for c in self.conv_by_key.values():
                if c.talk_lane != "free_group" and c.owner_collection_id.startswith("quest:"):
                    qid = int(c.owner_collection_id[6:])
                    q_existing[qid].update(c.nonempty_node_ids)
                    for nid in c.nonempty_node_ids & cs_nids if cs_nids else ():
                        qnode_to_qs[nid].add(qid)
        else:
            qnode_to_qs, q_existing = red.quest_node_to_quests, red.quest_existing_nodes
        for c in cutscenes:
            tqid, esub = _resolve_cutscene_quest(
                c.talk_id, self._all_nids(c), raw, idx, qnode_to_qs
            )
            if tqid is None:
                continue
            if red is not None:
                c.owner_collection_id = "__claimed__"
                if (eff := self._red_eff(c, tqid)) and not (eff <= q_existing.get(tqid, set())):
                    self._rec_red_q(tqid, eff, c)
                    c.explicit_sub_id = esub
                    self._emit_red(c, f"quest:{tqid}", eff, meta=self._red_meta(c.talk_id))
            elif c.nonempty_node_ids <= q_existing.get(tqid, set()):
                dropped.add(c.conv_key)
            else:
                c.owner_collection_id, c.owner_link_source = f"quest:{tqid}", "cutscene"
                c.explicit_sub_id = esub
                q_existing[tqid].update(c.nonempty_node_ids)
        return dropped, q_existing

    def _route_free_groups(self, q_existing: Mapping[int, _IntSet], dropped: set[str]) -> None:
        raw, idx, red = self.raw, self.idx, self.red
        for c in self.fg_convs:
            fg_ids = self._all_nids(c)
            if red is not None:
                cqid = next((r.target_id for r in c.links if r.target_kind == "quest"), None)
            else:
                cqid = (
                    int(c.owner_collection_id[6:])
                    if c.owner_collection_id.startswith("quest:")
                    else None
                )
            if cqid is not None:
                owner_cid: str | None = f"quest:{cqid}"
                fg_qid = cqid
                fg_sub = _infer_fg_sub(fg_ids, idx.quest_sub_ids_by_quest.get(cqid))
            else:
                owner_cid, fg_qid, fg_sub = _resolve_free_group_owner(c.talk_id, fg_ids, raw, idx)
            if red is None:
                c.has_dialog_chains = any(bool(n.next_dialogs) for n in c.nodes)
            c.origin_kind = "narrator"
            if fg_qid is not None:
                eff = self._red_eff(c, fg_qid) if red is not None else c.nonempty_node_ids
                if not eff or eff <= q_existing.get(fg_qid, set()):
                    if red is None:
                        dropped.add(c.conv_key)
                elif red is not None:
                    c.weak_sub_id = fg_sub
                    self._emit_red(c, f"quest:{fg_qid}", eff)
                else:
                    c.owner_collection_id, c.weak_sub_id = f"quest:{fg_qid}", fg_sub
                    if cqid is None:
                        c.owner_link_source = "free_group"
            elif red is not None:
                if c.beta_missing_ids:
                    self._emit_red(c, owner_cid or "talk_type:NARRATOR", c.beta_missing_ids)
            elif owner_cid is not None:
                c.owner_collection_id, c.owner_link_source = owner_cid, "free_group"
            else:
                c.owner_collection_id = c.unassociated_collection_id = "talk_type:NARRATOR"
                c.owner_link_source = "unassociated"


def _quest_subquest_tiers(
    raw: _Raw, qid: int, valid_set: _IntSet
) -> tuple[dict[int, int], dict[int, int]]:
    if (qb := raw.quest_binoutputs.get(qid)) is None:
        return {}, {}
    st: dict[int, int] = {}
    so: dict[int, int] = {}
    for s in qb.subquests:
        if s.sub_id not in so:
            so[s.sub_id] = s.order
            has_d = s.desc_hash in valid_set or s.step_desc_hash in valid_set
            st[s.sub_id] = 2 if s.show_type == do.QUEST_SHOW_HIDDEN else (0 if has_d else 1)
    return st, so


def _conv_quest_sub_rank(
    conv: _Conv, qid: int, st: Mapping[int, int], so: Mapping[int, int]
) -> tuple[int, int, int]:
    vsubs = so.keys()

    def earliest(sids: _IntSet) -> int:
        return min(sids, key=lambda s: (st[s], so[s], s))

    qlinks = conv.quest_links_by_quest.get(qid, ())
    cands: _IntSet = frozenset()
    if (csub := conv.codex_sub_by_quest.get(qid)) is not None and csub in vsubs:
        cands = {csub}
    elif conv.explicit_sub_id is not None and conv.explicit_sub_id in vsubs:
        cands = {conv.explicit_sub_id}
    elif vfin := {s for s in conv.finish_subs_by_quest.get(qid, ()) if s in vsubs}:
        cands = vfin
    elif conv.coop_sub_id is not None and conv.coop_sub_id in vsubs:
        cands = {conv.coop_sub_id}
    elif unf := do.extract_mentioned_subquests(qlinks, do.QUEST_STATE_UNFINISHED, vsubs):
        cands = unf
    else:
        fin_cands: set[int] = set()
        st_f = do.QUEST_STATE_FINISHED
        for lk in qlinks:
            if fin := do.extract_mentioned_subquests((lk,), st_f, vsubs):
                req = do.evaluate_begin_cond_required_subquests(
                    lk.begin_conds, lk.begin_cond_comb, target_state=st_f, valid_sub_ids=vsubs
                )
                fin_cands.add(min(req, key=lambda s: (-so[s], st[s], s)) if req else earliest(fin))
        if fin_cands:
            cands = {earliest(fin_cands)}
    return (
        min((st[s], so[s], s) for s in cands)
        if cands
        else (3, _MISSING_SORT_INT, _MISSING_SORT_INT)
    )


def _merge_quest_meta(
    dst: _Conv,
    src: _Conv,
    *,
    only_q: int | None = None,
    skip_q: int | None = None,
    scalars: bool = False,
    copy_weak: bool = True,
) -> None:
    if scalars:
        if dst.explicit_sub_id is None and src.explicit_sub_id is not None:
            dst.explicit_sub_id, dst.is_post_subquest_hint = (
                src.explicit_sub_id,
                src.is_post_subquest_hint,
            )
        if copy_weak and dst.weak_sub_id is None and src.weak_sub_id is not None:
            dst.weak_sub_id = src.weak_sub_id
        if dst.coop_sub_id is None and src.coop_sub_id is not None:
            dst.coop_sub_id = src.coop_sub_id
    for qid, links in src.quest_links_by_quest.items():
        if (only_q is None or qid == only_q) and qid != skip_q:
            out = dst.quest_links_by_quest.setdefault(qid, [])
            seen = set(out)
            for lk in links:
                if lk not in seen:
                    seen.add(lk)
                    out.append(lk)
    for qid, subs in src.finish_subs_by_quest.items():
        if (only_q is None or qid == only_q) and qid != skip_q:
            dst.finish_subs_by_quest.setdefault(qid, set()).update(subs)
    for qid, sid in src.codex_sub_by_quest.items():
        if only_q is None or qid == only_q:
            dst.codex_sub_by_quest.setdefault(qid, sid)
    for qid, cpos in src.codex_pos_by_quest.items():
        if (only_q is None or qid == only_q) and (
            (p := dst.codex_pos_by_quest.get(qid)) is None or cpos < p
        ):
            dst.codex_pos_by_quest[qid] = cpos


def _merge_shared_meta(dst: _Conv, src: _Conv) -> None:
    if src.talk_id is not None or src.alias_talk_ids:
        seen = set(dst.alias_talk_ids) | ({dst.talk_id} if dst.talk_id is not None else set())
        d_ids = (
            (src.talk_id, *src.alias_talk_ids) if src.talk_id is not None else src.alias_talk_ids
        )
        if extra := [t for t in dict.fromkeys(d_ids) if t not in seen]:
            dst.alias_talk_ids = (*dst.alias_talk_ids, *extra)
    if src.secondary_activity_ids:
        dst.secondary_activity_ids = tuple(
            sorted({*dst.secondary_activity_ids, *src.secondary_activity_ids})
        )
    if src.owner_next_talks:
        dst.owner_next_talks = tuple(dict.fromkeys((*dst.owner_next_talks, *src.owner_next_talks)))
    if src.metadata_speaker_pairs:
        dst.metadata_speaker_pairs = tuple(
            sorted({*dst.metadata_speaker_pairs, *src.metadata_speaker_pairs})
        )


def _dedup_bucket(
    bucket: Sequence[tuple[int, _Conv]],
    qid: int | None,
    subs: tuple[Mapping[int, int], Mapping[int, int]],
    ias: Mapping[str, dm.RawInterActionInfo],
    for_base: bool,
    red: bool,
) -> list[int]:
    st, so = subs
    by_nodes: dict[frozenset[int], list[tuple[int, _Conv]]] = defaultdict(list)
    for entry in bucket:
        by_nodes[entry[1].nonempty_node_ids].append(entry)

    def has_sub(c: _Conv) -> bool:
        return bool(qid is not None and so and _conv_quest_sub_rank(c, qid, st, so)[0] < 3)

    def tie(e: tuple[int, _Conv]) -> tuple[int, str]:
        return (e[0], "") if red else (0, e[1].conv_key)

    def exact_key(
        item: tuple[int, _Conv],
    ) -> tuple[int, int, int, tuple[int, int, int], int, int, int, int, int, str]:
        _, c = item
        qr = _conv_quest_sub_rank(c, qid, st, so) if qid is not None and so else (0, 0, 0)
        tl = 0 if red else _TALK_LANE_RANK[c.talk_lane]
        og = 0 if red else _ORIGIN_DEDUP_RANK.get(c.origin_kind, 7)
        cd = 0 if red or not c.owner_begin_conds else 1
        ia = 0 if c.perform_cfg and c.perform_cfg in ias else 1
        pc = 0 if c.perform_cfg else 1
        tid = c.talk_id if c.talk_id is not None else _MISSING_SORT_INT
        return (_SOURCE_KIND_RANK[c.source_kind], tl, og, qr, cd, ia, pc, tid, *tie(item))

    unique: list[tuple[int, _Conv]] = []
    for grp in by_nodes.values():
        if len(grp) == 1:
            unique.append(grp[0])
            continue
        ranked = sorted(grp, key=exact_key)
        win_pos, w = ranked[0]
        w_has_sub = has_sub(w)
        for _, lo in ranked[1:]:
            w.source_paths.extend(p for p in lo.source_paths if p not in w.source_paths)
            _merge_shared_meta(w, lo)
            if w.default_init_dialog is None and lo.default_init_dialog is not None:
                w.default_init_dialog = lo.default_init_dialog
            w_ia, l_ia = (
                bool(w.perform_cfg and w.perform_cfg in ias),
                bool(lo.perform_cfg and lo.perform_cfg in ias),
            )
            if (not w_ia and l_ia) or (w.perform_cfg is None and lo.perform_cfg is not None):
                w.perform_cfg = lo.perform_cfg
            if not for_base:
                sq, sc = (qid if w_has_sub else None), (qid is not None and not w_has_sub)
                _merge_quest_meta(w, lo, skip_q=sq, scalars=sc)
                if not w_has_sub:
                    w_has_sub = has_sub(w)
        unique.append((win_pos, w))

    if len(unique) <= 1:
        return [pos for pos, _ in unique]
    unique.sort(key=lambda e: (-len(e[1].nonempty_node_ids), *tie(e)))
    kept: list[tuple[int, _Conv]] = []
    kept_by_node: dict[int, list[int]] = {}
    for entry in unique:
        conv, nids = entry[1], entry[1].nonempty_node_ids
        best_cands, best_len = None, _MISSING_SORT_INT
        for nid in nids:
            if (cands := kept_by_node.get(nid)) is None:
                best_cands = None
                break
            if (clen := len(cands)) < best_len:
                best_len, best_cands = clen, cands
                if clen == 1:
                    break
        if best_cands is not None and (
            sups := [kept[i] for i in best_cands if nids < kept[i][1].nonempty_node_ids]
        ):
            _, sup = min(sups, key=lambda e: (len(e[1].nonempty_node_ids), *tie(e)))
            _merge_shared_meta(sup, conv)
            if qid is not None and not for_base and so and not has_sub(sup) and has_sub(conv):
                _merge_quest_meta(sup, conv, only_q=qid, scalars=True, copy_weak=not red)
            continue
        new_idx = len(kept)
        kept.append(entry)
        for nid in nids:
            kept_by_node.setdefault(nid, []).append(new_idx)
    return [pos for pos, _ in kept]


def _dedup_collection_convs(
    all_convs: Sequence[_Conv], raw: _Raw, valid_set: _IntSet, *, for_base: bool, red: bool = False
) -> tuple[list[_Conv], dict[str, _Conv]]:
    buckets: dict[tuple[str, bool], list[tuple[int, _Conv]]] = defaultdict(list)
    for pos, c in enumerate(all_convs):
        buckets[(c.owner_collection_id, c.source_kind == "reminder")].append((pos, c))
    sub_cache: dict[int, tuple[dict[int, int], dict[int, int]]] = {}
    surviving: set[int] = set()
    for (cid, _), bucket in buckets.items():
        if len(bucket) <= 1 or (red and cid in ("global_dialog", "reminder")):
            surviving.update(pos for pos, _ in bucket)
            continue
        qid = int(cid[6:]) if cid.startswith("quest:") else None
        subs = (
            sub_cache.setdefault(qid, _quest_subquest_tiers(raw, qid, valid_set))
            if qid is not None and not for_base
            else ({}, {})
        )
        surviving.update(_dedup_bucket(bucket, qid, subs, raw.interaction_infos, for_base, red))
    ordered = [c for pos, c in enumerate(all_convs) if pos in surviving]
    return ordered, {c.conv_key: c for c in ordered}


def deduplicate_and_link_conversations(
    raw: _Raw,
    *,
    has_text_key: Callable[[str], bool] | None = None,
    valid_text_hashes: _IntSet | None = None,
    for_baseline: bool = False,
    indexes: LinkingIndexes | None = None,
) -> tuple[list[_Conv], dict[str, _Conv]]:
    valid_set = _materialize_valid_set(raw, has_text_key, valid_text_hashes)
    idx = indexes if indexes is not None else build_linking_indexes(raw)
    linked = _Linker(raw, valid_set, idx, for_base=for_baseline, red=None).run()
    return _dedup_collection_convs(linked, raw, valid_set, for_base=for_baseline)


def analyze_redacted_beta_dialogue(
    raw: _Raw,
    valid_hashes: _IntSet,
    bp: dm.BetaProvenance,
    vcolls: AbstractSet[str],
    norm: spk.SpeakerNormalizer | None = None,
    r_pairs: Mapping[str, AbstractSet[tuple[str, str]]] | None = None,
    indexes: LinkingIndexes | None = None,
) -> RedactedBetaAnalysis:
    vs = valid_hashes - {0} if 0 in valid_hashes else valid_hashes
    idx = indexes if indexes is not None else build_linking_indexes(raw)
    full_bq = frozenset(q for q in bp.beta_only_quest_ids if f"quest:{q}" not in vcolls)
    has_bq, bn, br = bool(full_bq), bp.beta_only_node_ids, bp.beta_only_reminder_ids
    talk_npcs: dict[int, list[int]] = defaultdict(list)
    act_npcs: dict[int, list[int]] = defaultdict(list)
    excel_t: dict[int, list[int]] = defaultdict(list)
    excel_q: dict[int, list[int]] = defaultdict(list)
    for kind, src in (
        ("act", raw.activity_group_links),
        ("scn", raw.scenery_group_links),
        ("npc", raw.npc_group_links),
        ("bls", raw.blossom_group_links),
        ("exc", raw.talk_excel_links),
    ):
        for lk in src:
            if not lk.npc_ids:
                if kind == "npc" and lk.target_id is not None:
                    talk_npcs[lk.talk_id].append(lk.target_id)
                continue
            talk_npcs[lk.talk_id].extend(lk.npc_ids)
            tid = lk.target_id
            if kind == "act" and tid is not None:
                act_npcs[tid].extend(lk.npc_ids)
            elif kind == "scn" and tid is not None and (aid := scenery_to_activity_id(tid, raw)):
                act_npcs[aid].extend(lk.npc_ids)
            elif kind == "exc":
                excel_t[lk.talk_id].extend(lk.npc_ids)
                if tid in raw.quests and lk.load_type not in ("TALK_ACTIVITY", "TALK_STORYBOARD"):
                    assert tid is not None
                    excel_q[tid].extend(lk.npc_ids)
    gd_nodes = {
        n.id: n
        for n in raw.global_dialog_nodes
        if n.content_hash is not None and n.content_hash not in vs and (n.id in bn or has_bq)
    }
    rem_by_id = {
        r.id: r
        for r in raw.reminders
        if r.content_hash is not None and r.content_hash not in vs and (r.id in br or has_bq)
    }
    red = _RedState(bn, br, full_bq, norm, talk_npcs, act_npcs, gd_nodes, rem_by_id)
    _Linker(raw, vs, idx, for_base=False, red=red).run()
    deduped, _ = _dedup_collection_convs(red.emitted, raw, vs, for_base=False, red=True)
    by_coll: dict[str, list[_Conv]] = defaultdict(list)
    nodes_by_coll: dict[str, set[tuple[int, int]]] = defaultdict(set)
    for c in deduped:
        by_coll[c.owner_collection_id].append(c)
        ns = VOICE_NS_REMINDER if c.source_kind == "reminder" else VOICE_NS_DIALOG
        nodes_by_coll[c.owner_collection_id].update((ns, nid) for nid in c.nonempty_node_ids)

    meta_spks: dict[str, frozenset[tuple[str, str]]] = {}
    if norm is not None:
        for cid, nids in nodes_by_coll.items():
            pfx, _, rest = cid.partition(":")
            if not nids or pfx not in ("quest", "anecdote", "activity_talk"):
                continue
            tid, is_mixed = int(rest), cid in vcolls
            npc_ids: list[int] = []
            pairs: set[tuple[str, str]] = set()
            talk_ids: set[int] = set()
            if pfx == "quest":
                qb = raw.quest_binoutputs.get(tid)
                if not is_mixed:
                    talk_ids = set(red.quest_linked_tids.get(tid, ()))
                    if qb is not None:
                        talk_ids.update(qt.talk_id for qt in qb.talks)
                        npc_ids.extend(n for qt in qb.talks for n in qt.npc_ids)
                        npc_ids.extend(qb.freestyle_npc_ids)
                        npc_ids.extend(n for s in qb.subquests for n in s.exclusive_npc_ids)
                    npc_ids.extend(excel_q.get(tid, ()))
                    if (codex := raw.codex_quests.get(tid)) is not None:
                        if codex.has_player and any(norm.player_pair):
                            pairs.add(norm.player_pair)
                        if codex.has_mate and any(norm.mate_pair):
                            pairs.add(norm.mate_pair)
                elif qb is not None and (talk_ids := set(red.cid_tids.get(cid, ()))):
                    npc_ids.extend(
                        n for qt in qb.talks if qt.talk_id in talk_ids for n in qt.npc_ids
                    )
            else:
                npc_ids.extend(
                    (red.withheld_anec_npcs if pfx == "anecdote" else act_npcs).get(tid, ())
                )
                talk_ids = set(red.cid_tids.get(cid, ()))
            npc_ids.extend(n for t in talk_ids for n in excel_t.get(t, ()))
            pairs.update(_resolve_npc_pairs(npc_ids, raw.npcs, norm))
            if is_mixed and r_pairs:
                pairs.difference_update(r_pairs.get(cid, ()))
            if pairs:
                meta_spks[cid] = frozenset(pairs)
    rn = {c: frozenset(n) for c, n in nodes_by_coll.items() if n}
    rt = {c: tuple(cs) for c, cs in by_coll.items()}
    return RedactedBetaAnalysis(rn, rt, meta_spks)


def _fill_text_keys(
    dst: dict[int, str],
    items: Iterable[dm.RawDialogNode | dm.RawReminder],
    valid_set: _IntSet,
    allowed: _IntSet | None = None,
) -> None:
    for it in items:
        if it.id in dst or (allowed is not None and it.id not in allowed):
            continue
        if (ch := it.content_hash) is not None and (allowed is not None or ch in valid_set):
            dst[it.id] = str(ch)


def build_dialogue_baseline_from_convs(
    raw: _Raw,
    all_convs: Sequence[_Conv],
    *,
    has_text_key: Callable[[str], bool] | None = None,
    valid_text_hashes: _IntSet | None = None,
) -> dm.DialogueBaselineSnapshot:
    valid_set = _materialize_valid_set(raw, has_text_key, valid_text_hashes)
    bounded, act_ids, dtks, rtks = set[str](), set[int](), dict[int, str](), dict[int, str]()
    for c in all_convs:
        pfx, _, rest = c.owner_collection_id.partition(":")
        if pfx in ct.BOUNDED_COLLECTION_KINDS:
            bounded.add(c.owner_collection_id)
            if pfx == "activity_talk" and ct.is_ascii_int(rest) and int(rest) in raw.activities:
                act_ids.add(int(rest))
        act_ids.update(aid for aid in c.secondary_activity_ids if aid in raw.activities)
        if c.source_kind == "reminder":
            _fill_text_keys(rtks, c.reminders, valid_set)
        else:
            _fill_text_keys(dtks, c.nodes, valid_set, c.nonempty_node_ids)
    for qid, qb in raw.quest_binoutputs.items():
        if qid in raw.quests:
            _fill_text_keys(dtks, qb.dialog_list, valid_set)
    _fill_text_keys(dtks, raw.global_dialog_nodes, valid_set)
    _fill_text_keys(rtks, raw.reminders, valid_set)
    xlks: set[dm.BaselineLineKey] = set()
    for c in all_convs:
        cov = rtks.keys() if c.source_kind == "reminder" else dtks.keys()
        if not (c.nonempty_node_ids <= cov):
            xlks.update((c.source_kind, nid) for nid in c.nonempty_node_ids - cov)
    codex_ch, _ = build_codex_chapter_maps(raw.quest_codex)
    cids: set[int] = set()
    for q in raw.quests.values():
        if (ch := effective_quest_chapter_id(q, raw.chapters, codex_ch)) is not None:
            cids.add(ch)
        if q.activity_id is not None and q.activity_id in raw.activities:
            act_ids.add(q.activity_id)
    for aq in raw.activity_quests:
        if aq.activity_id in raw.activities and any(q in raw.quests for q in aq.quest_ids):
            act_ids.add(aq.activity_id)
    fb, fx, fc, fa = frozenset(bounded), frozenset(xlks), frozenset(cids), frozenset(act_ids)
    return dm.DialogueBaselineSnapshot(raw.version, fb, fx, dtks, rtks, fc, fa)


def build_dialogue_baseline(
    raw: _Raw,
    *,
    has_text_key: Callable[[str], bool] | None = None,
    valid_text_hashes: _IntSet | None = None,
) -> dm.DialogueBaselineSnapshot:
    convs, _ = deduplicate_and_link_conversations(
        raw, has_text_key=has_text_key, valid_text_hashes=valid_text_hashes, for_baseline=True
    )
    return build_dialogue_baseline_from_convs(
        raw, convs, has_text_key=has_text_key, valid_text_hashes=valid_text_hashes
    )


def _merge_unique[T, K](
    rel: Sequence[T],
    beta: Sequence[T],
    key_fn: Callable[[T], K],
    *,
    beta_only: set[K] | None = None,
    exclude: AbstractSet[K] | None = None,
) -> tuple[T, ...]:
    seen = {key_fn(x) for x in rel}
    extra: list[T] = []
    for it in beta:
        if (k := key_fn(it)) not in seen:
            seen.add(k)
            extra.append(it)
            if beta_only is not None and (exclude is None or k not in exclude):
                beta_only.add(k)
    return (*rel, *extra) if extra else (rel if isinstance(rel, tuple) else tuple(rel))


def _talk_link_key(
    lk: dm.RawTalkLink,
) -> tuple[int, str | None, int | None, int | None, int | None]:
    return (lk.talk_id, lk.load_type, lk.target_id, lk.group_id, lk.config_id)


def _all_talk_ids(raw: _Raw) -> set[int]:
    tids = {t.talk_id for t in itertools.chain(raw.ordinary_talks, raw.coop_talks)}
    tids.update(lk.talk_id for qb in raw.quest_binoutputs.values() for lk in qb.talks)
    return tids


def _merge_talks(
    rel_t: Sequence[dm.RawTalk],
    beta_t: Sequence[dm.RawTalk],
    bo_tids: set[int],
    bo_nids: set[int],
    inact_tids: _IntSet,
    inact_paths: AbstractSet[str],
) -> tuple[dm.RawTalk, ...]:
    merged, rel_tids = list(rel_t), set[int]()
    rel_by_ip: dict[tuple[int, str], int] = {}
    for i, t in enumerate(merged):
        rel_tids.add(t.talk_id)
        rel_by_ip.setdefault((t.talk_id, t.source_path), i)
    for bt in beta_t:
        if bt.source_path in inact_paths:
            continue
        if bt.talk_id not in rel_tids:
            if bt.talk_id not in inact_tids:
                merged.append(bt)
                bo_tids.add(bt.talk_id)
                bo_nids.update(n.id for n in bt.dialog_list)
        elif (i := rel_by_ip.get((bt.talk_id, bt.source_path))) is not None:
            ex = merged[i]
            if bt is not ex and bt.dialog_list is not ex.dialog_list:
                nn = _merge_unique(ex.dialog_list, bt.dialog_list, _GET_ID, beta_only=bo_nids)
                if nn is not ex.dialog_list:
                    merged[i] = msgspec.structs.replace(ex, dialog_list=nn)
    return tuple(merged)


def _merge_interaction_infos(
    rel_infos: Mapping[str, dm.RawInterActionInfo], beta_infos: Mapping[str, dm.RawInterActionInfo]
) -> dict[str, dm.RawInterActionInfo]:
    merged = dict(rel_infos)
    for cfg, bi in beta_infos.items():
        if (ri := merged.get(cfg)) is None:
            merged[cfg] = bi
            continue
        rel_ids = {d for grp in ri.groups for d, _ in grp}
        extra_grps: list[tuple[tuple[int, bool], ...]] = []
        for grp in bi.groups:
            if extra := tuple((d, s) for d, s in grp if d not in rel_ids):
                extra_grps.append(extra)
                rel_ids.update(d for d, _ in extra)
        extra_cs = tuple(cs for cs in bi.cutscene_ids if cs not in ri.cutscene_ids)
        changed = bool(extra_grps or extra_cs or (bi.qbin_dialog_ids - ri.qbin_dialog_ids))
        if changed or (bi.has_branch and not ri.has_branch):
            grps, hb = (*ri.groups, *extra_grps), ri.has_branch or bi.has_branch
            merged[cfg] = dm.RawInterActionInfo(
                grps, hb, ri.qbin_dialog_ids | bi.qbin_dialog_ids, (*ri.cutscene_ids, *extra_cs)
            )
    return merged


def merge_rel_and_beta_raw_dialogue(
    rel_raw: _Raw | None, beta_raw: _Raw
) -> dm.MergedBetaRawDialogue:
    if rel_raw is None:
        nids = frozenset(n.id for n in dm.iter_raw_dialog_nodes(beta_raw))
        rids = frozenset(r.id for r in beta_raw.reminders)
        bq, bt, ba = (
            frozenset(beta_raw.quests),
            frozenset(_all_talk_ids(beta_raw)),
            frozenset(beta_raw.anecdotes),
        )
        return dm.MergedBetaRawDialogue(beta_raw, dm.BetaProvenance(bq, bt, nids, ba, rids))

    rel_tids, bo_tids, bo_nids, bo_rems = _all_talk_ids(rel_raw), set[int](), set[int](), set[int]()
    inact = (rel_raw.inactive_talk_ids, rel_raw.inactive_talk_paths)
    merged_qbins = dict(rel_raw.quest_binoutputs)
    for qid, bqb in beta_raw.quest_binoutputs.items():
        if (rqb := merged_qbins.get(qid)) is None:
            merged_qbins[qid] = bqb
            bo_tids.update(qt.talk_id for qt in bqb.talks if qt.talk_id not in rel_tids)
            bo_nids.update(n.id for n in bqb.dialog_list)
        elif bqb is not rqb:
            ns = _merge_unique(rqb.subquests, bqb.subquests, operator.attrgetter("sub_id"))
            nt = _merge_unique(
                rqb.talks, bqb.talks, _GET_TALK_ID, beta_only=bo_tids, exclude=rel_tids
            )
            nn = _merge_unique(rqb.dialog_list, bqb.dialog_list, _GET_ID, beta_only=bo_nids)
            nf = _merge_unique(rqb.freestyle_npc_ids, bqb.freestyle_npc_ids, lambda x: x)
            chg = ns is not rqb.subquests or nt is not rqb.talks
            if chg or nn is not rqb.dialog_list or nf is not rqb.freestyle_npc_ids:
                merged_qbins[qid] = msgspec.structs.replace(
                    rqb, subquests=ns, talks=nt, dialog_list=nn, freestyle_npc_ids=nf
                )
    rel_aq = {(e.activity_id, qid) for e in rel_raw.activity_quests for qid in e.quest_ids}
    merged_aq = list(rel_raw.activity_quests)
    for e in beta_raw.activity_quests:
        if extra_q := [q for q in dict.fromkeys(e.quest_ids) if (e.activity_id, q) not in rel_aq]:
            rel_aq.update((e.activity_id, q) for q in extra_q)
            merged_aq.append(dm.RawActivityQuest(e.activity_id, tuple(extra_q)))
    m_st = dict(rel_raw.story_quest_data)
    for qid, bd in beta_raw.story_quest_data.items():
        if (rd := m_st.get(qid)) is None:
            m_st[qid] = bd
        else:
            fg = {**rd.fg_sub_orders}
            for k, v in bd.fg_sub_orders.items():
                fg[k] = tuple(dict.fromkeys((*fg[k], *v))) if k in fg else v
            m_st[qid] = dm.RawStoryQuestData(
                fg, tuple(dict.fromkeys((*rd.fg_pair_edges, *bd.fg_pair_edges)))
            )
    m_ord = _merge_talks(rel_raw.ordinary_talks, beta_raw.ordinary_talks, bo_tids, bo_nids, *inact)
    m_coop = _merge_talks(rel_raw.coop_talks, beta_raw.coop_talks, bo_tids, bo_nids, *inact)
    m_ia = _merge_interaction_infos(rel_raw.interaction_infos, beta_raw.interaction_infos)
    fields: dict[str, object] = {
        "activity_quests": tuple(merged_aq),
        "ordinary_talks": m_ord,
        "coop_talks": m_coop,
        "quest_binoutputs": merged_qbins,
        "story_quest_data": m_st,
        "interaction_infos": m_ia,
    }
    for f in dm.RawDialogueSnapshot.__struct_fields__:
        if f in fields:
            continue
        rv, bv = getattr(rel_raw, f), getattr(beta_raw, f)
        if isinstance(rv, dict) and f not in _SPECIAL_RAW_DICTS:
            fields[f] = {**bv, **rv}
        elif f.endswith("_group_links") or f == "talk_excel_links":
            fields[f] = _merge_unique(rv, bv, _talk_link_key)
    for a, kfn, bo in (
        ("homeworld_events", operator.attrgetter("event_id"), None),
        ("reminders", _GET_ID, bo_rems),
        ("quest_codex", operator.attrgetter("quest_id"), None),
        ("global_dialog_nodes", _GET_ID, bo_nids),
    ):
        fields[a] = _merge_unique(getattr(rel_raw, a), getattr(beta_raw, a), kfn, beta_only=bo)
    raw_ctor = cast("Callable[..., _Raw]", dm.RawDialogueSnapshot)
    merged_raw = raw_ctor(version=beta_raw.version, **fields)
    bo_q = frozenset(q for q in beta_raw.quests if q not in rel_raw.quests)
    bo_a = frozenset(a for a in beta_raw.anecdotes if a not in rel_raw.anecdotes)
    prov = dm.BetaProvenance(bo_q, frozenset(bo_tids), frozenset(bo_nids), bo_a, frozenset(bo_rems))
    return dm.MergedBetaRawDialogue(merged_raw, prov)
