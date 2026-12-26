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
from homodgcat.dialogue import speakers as spk
from homodgcat.dialogue.ordering import (
    QUEST_COND_STATE_EQUAL,
    QUEST_CONTENT_COMPLETE_TALK,
    QUEST_SHOW_HIDDEN,
    QUEST_STATE_FINISHED,
    QUEST_STATE_UNFINISHED,
    evaluate_begin_cond_required_subquests,
    extract_mentioned_subquests,
    partition_dialog_components,
    weakly_connected_components,
)

logger = logging.getLogger(__name__)

PAIMON_NPC_ID = 1005
WOLFY_NPC_ID = 9500

_QUEST_PERFORM_CFG_RE = re.compile(r"QuestDialogue/(?:AQ|LQ|EQ|WQ|IQ)/[^/]*_(\d+)/")
_QUEST_COND_ACTIVITY_CLIENT_COND = "QUEST_COND_ACTIVITY_CLIENT_COND"

type _TalkLane = Literal["standard", "free_group", "npc_other"]
type _LinkTargetKind = Literal["anecdote", "withheld_anecdote", "quest", "activity"]
type _SignalPolicy = Literal["activity_daily", "non_daily", "daily", "daily_invis", "gadget"]
type _CodexRunItem = tuple[int, int, tuple[int, ...], list[int]]

_TARGET_RANK: dict[_LinkTargetKind, int] = {
    "anecdote": 0,
    "withheld_anecdote": 0,
    "quest": 1,
    "activity": 2,
}
_TARGET_PREFIX: dict[_LinkTargetKind, str] = {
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
_PRIO_QUEST_DIALOG, _PRIO_QUEST_TALK, _PRIO_GROUP = 1, 2, 3
_PRIO_FINISH_COND, _PRIO_TALK_EXCEL, _PRIO_CODEX_QUEST = 4, 5, 6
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
    target_kind: _LinkTargetKind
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
    metadata_speaker_pairs: tuple[tuple[str, str], ...] = ()


class RedactedBetaAnalysis(msgspec.Struct, frozen=True):
    redacted_nodes_by_collection: dict[str, frozenset[tuple[int, int]]]
    redacted_talks_by_collection: dict[str, tuple[CanonicalConversation, ...]]
    metadata_speakers_by_collection: dict[str, frozenset[tuple[str, str]]]
    withheld_anecdote_ids: frozenset[int]
    redacted_anecdote_ids: frozenset[int]
    redacted_activity_ids: frozenset[int]
    redacted_bounded_collections: frozenset[str] = frozenset()
    redacted_talk_type_collections: frozenset[str] = frozenset()
    has_redacted_global_dialog: bool = False
    has_redacted_reminder: bool = False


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
    nodes_by_coll: dict[str, set[tuple[int, int]]] = field(default_factory=lambda: defaultdict(set))
    emitted: list[CanonicalConversation] = field(default_factory=list)
    quest_linked_tids: dict[int, set[int]] = field(default_factory=lambda: defaultdict(set))
    quest_dropped_tids: dict[int, set[int]] = field(default_factory=lambda: defaultdict(set))
    anec_dropped_tids: dict[int, set[int]] = field(default_factory=lambda: defaultdict(set))
    act_redacted_tids: dict[int, set[int]] = field(default_factory=lambda: defaultdict(set))
    withheld_anec_ids: set[int] = field(default_factory=set)
    redacted_anec_ids: set[int] = field(default_factory=set)
    redacted_act_ids: set[int] = field(default_factory=set)
    bounded_colls: set[str] = field(default_factory=set)
    talk_type_colls: set[str] = field(default_factory=set)
    quest_node_to_quests: dict[int, set[int]] = field(default_factory=lambda: defaultdict(set))
    quest_existing_nodes: dict[int, set[int]] = field(default_factory=lambda: defaultdict(set))
    has_unclaimed_gd: bool = False
    has_unclaimed_rem: bool = False


def scenery_to_activity_id(scenery_id: int, raw: dm.RawDialogueSnapshot) -> int | None:
    if (entry := raw.quest_primary_scenery.get(scenery_id)) is None:
        return None
    if (act_id := entry.activity_cond_id // 1000) in raw.activities:
        return act_id
    return next(
        (
            q.activity_id
            for qid in entry.quest_ids
            if (q := raw.quests.get(qid)) is not None and q.activity_id in raw.activities
        ),
        None,
    )


def _talk_lane_of(path: str) -> _TalkLane:
    if path.startswith("BinOutput/Talk/FreeGroup/"):
        return "free_group"
    return "npc_other" if path.startswith("BinOutput/Talk/NpcOther/") else "standard"


def _is_cutscene_talk(paths: Sequence[str]) -> bool:
    return any(p.startswith("BinOutput/Talk/Cutscene/") for p in paths)


def _is_gadget_talk(paths: Sequence[str], talk_type: str | None) -> bool:
    return talk_type == "GADGET" or any(p.startswith("BinOutput/Talk/Gadget/") for p in paths)


def _has_mode_marker(link: dm.RawTalkLink, perf_tok: str, cond_tok: str) -> bool:
    return bool(link.perform_cfg and perf_tok in link.perform_cfg) or any(
        cond_tok in c.type for c in link.begin_conds
    )


def _bfs_closure(
    links: Sequence[dm.RawTalkLink], gtids: AbstractSet[int], seeds: set[int], *, undirected: bool
) -> set[int]:
    adj: dict[int, set[int]] = defaultdict(set)
    for lk in links:
        for nxt in lk.next_talks:
            if nxt in gtids and nxt != lk.talk_id:
                adj[lk.talk_id].add(nxt)
                if undirected:
                    adj[nxt].add(lk.talk_id)
    visited, queue = set(seeds), deque(seeds)
    while queue:
        for nb in adj.get(queue.popleft(), ()):
            if nb not in visited:
                visited.add(nb)
                queue.append(nb)
    return visited


def build_linking_indexes(raw: dm.RawDialogueSnapshot) -> LinkingIndexes:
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

    anec_by_sb: dict[int, list[int]] = defaultdict(list)
    for aid in sorted(raw.anecdotes):
        for sb in raw.anecdotes[aid].storyboard_ids:
            anec_by_sb[sb].append(aid)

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

    rc_by_npc, gcg_by_npc = dict[int, set[int]](), dict[int, set[int]]()
    for nid, links in by_npc.items():
        gtids = {lk.talk_id for lk in links}
        if seeds := {
            lk.talk_id for lk in links if _has_mode_marker(lk, "RoleCombat", "ROLE_COMBAT")
        }:
            rc_by_npc[nid] = _bfs_closure(links, gtids, seeds, undirected=True)
        if seeds := {lk.talk_id for lk in links if _has_mode_marker(lk, "GCG", "GCG")}:
            gcg_by_npc[nid] = _bfs_closure(links, gtids, seeds, undirected=False)

    codex_sound: dict[int, set[int]] = defaultdict(set)
    for qid, cq in raw.codex_quests.items():
        if qid in raw.quests:
            for cs in cq.subquests:
                for it in cs.items:
                    for d in it.dialogs:
                        if not d.is_reminder:
                            codex_sound[d.sound_id].add(qid)

    act_grp: dict[int, set[int]] = defaultdict(set)
    for lk in raw.activity_group_links:
        if lk.target_id is not None and lk.target_id in raw.activities:
            act_grp[lk.talk_id].add(lk.target_id)
    suites: dict[int, int] = {}
    for ev in raw.homeworld_events:
        if ev.talk_id is not None and ev.furniture_suit_id > 0:
            suites.setdefault(ev.talk_id, ev.furniture_suit_id)
    return LinkingIndexes(
        sub_to_q,
        anec_by_sb,
        rc_by_npc,
        gcg_by_npc,
        codex_sound,
        q_subs,
        q_talks,
        act_grp,
        npc_vis,
        suites,
    )


def _select_primary_npc_id(
    nodes: Sequence[dm.RawDialogNode],
    active_ids: AbstractSet[int] | None,
    npc_links: Mapping[int, dm.RawTalkLink],
    npcs: Mapping[int, dm.RawNpc],
) -> tuple[int, list[int]]:
    pool = [nid for nid in npc_links if nid != PAIMON_NPC_ID] or list(npc_links)
    if len(pool) == 1:
        return pool[0], pool
    pstr = {str(nid): nid for nid in pool}
    counts = Counter(
        mid
        for n in nodes
        if (active_ids is None or n.id in active_ids)
        and n.talk_role_type == spk.TALK_ROLE_NPC
        and n.talk_role_id
        and (mid := pstr.get(n.talk_role_id.strip())) is not None
    )

    def mpos(nid: int) -> int:
        ids = [x for x in npc_links[nid].npc_ids if x != PAIMON_NPC_ID]
        return ids.index(nid) if nid in ids else _MISSING_SORT_INT

    return min(pool, key=lambda n: (-counts[n], mpos(n), 0 if npcs[n].is_daily else 1, n)), pool


def _route_signal(
    link: dm.RawTalkLink,
    raw: dm.RawDialogueSnapshot,
    sub_to_q: Mapping[int, int],
    policy: _SignalPolicy,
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

    def q_route(
        qid: int,
        origin: ct.ConversationOriginKind,
        id0: int | None = None,
        *,
        post: bool = False,
        pref_act: Literal["none", "eq", "all"] = "none",
    ) -> _SignalRoute:
        q = raw.quests.get(qid)
        if (
            pref_act != "none"
            and q is not None
            and q.activity_id in raw.activities
            and (pref_act == "all" or q.quest_type == "EQ")
        ):
            assert q.activity_id is not None
            return _SignalRoute(f"activity_talk:{q.activity_id}", activity_id=q.activity_id)
        esub = id0 if id0 is not None and sub_to_q.get(id0) == qid else None
        return _SignalRoute(f"quest:{qid}", qid, None, origin, esub, post and esub is not None)

    if policy in ("activity_daily", "non_daily", "gadget") and (hit := act_cond()) is not None:
        return hit
    perf_qid = (
        pq
        if link.perform_cfg
        and (m := _QUEST_PERFORM_CFG_RE.search(link.perform_cfg)) is not None
        and (pq := int(m.group(1))) in raw.quests
        else None
    )
    if policy != "non_daily" and perf_qid is not None:
        return q_route(
            perf_qid, "quest_optional", pref_act="all" if policy == "activity_daily" else "eq"
        )
    if policy == "daily":
        return None
    if policy == "daily_invis" and (hit := act_cond()) is not None:
        return hit
    s2, s3 = list[tuple[int, int]](), list[tuple[int, int]]()
    for c in conds:
        if (
            c.type == QUEST_COND_STATE_EQUAL
            and len(c.param) >= 2
            and (st := c.param[1].strip()) in (QUEST_STATE_UNFINISHED, QUEST_STATE_FINISHED)
            and ct.is_ascii_int(rid := c.param[0].strip())
            and (qid := sub_to_q.get(id0 := int(rid), id0)) in raw.quests
        ):
            (s2 if st == QUEST_STATE_UNFINISHED else s3).append((id0, qid))
    pref: Literal["none", "all"] = "all" if policy == "activity_daily" else "none"
    if s2:
        id0, qid = min(s2)
        return q_route(qid, "quest_optional", id0, pref_act=pref)
    if policy == "non_daily" and perf_qid is not None:
        return q_route(perf_qid, "quest_optional")
    if policy in ("activity_daily", "non_daily") and s3:
        id0, qid = max(s3, key=lambda p: (p[1], p[0]))
        orig: ct.ConversationOriginKind = (
            "quest_optional" if policy == "activity_daily" else "quest_followup"
        )
        return q_route(qid, orig, id0, post=True, pref_act=pref)
    return None


def _infer_fg_sub(node_ids: AbstractSet[int], valid_subs: AbstractSet[int]) -> int | None:
    if not node_ids or not valid_subs or len(cands := {n // 100 for n in node_ids}) != 1:
        return None
    cand = next(iter(cands))
    return cand if cand in valid_subs else None


def _resolve_cutscene_quest(
    talk_id: int | None,
    node_ids: AbstractSet[int],
    raw: dm.RawDialogueSnapshot,
    idx: LinkingIndexes,
    qnode_to_qs: Mapping[int, AbstractSet[int]],
) -> tuple[int | None, int | None]:
    if node_ids:
        for tbl in (idx.codex_sound_to_quests, qnode_to_qs):
            if len(qs := {q for nid in node_ids for q in tbl.get(nid, ())}) == 1:
                return next(iter(qs)), None
    if talk_id is not None:
        for cs in (talk_id, talk_id // 100):
            if (qid := idx.subquest_to_quest.get(cs)) is not None:
                return qid, cs
        if node_ids:
            for cq in (talk_id, talk_id // 100, talk_id // 10000):
                if cq in raw.quests and all(str(n).startswith(str(cq)) for n in node_ids):
                    return cq, None
    return None, None


def _resolve_free_group_owner(
    talk_id: int | None,
    node_ids: AbstractSet[int],
    raw: dm.RawDialogueSnapshot,
    idx: LinkingIndexes,
) -> tuple[str | None, int | None, int | None, int | None]:
    if talk_id is None or talk_id < 1000:
        return None, None, None, None

    def qhit(qid: int) -> tuple[str, int, None, int | None]:
        vsubs = idx.quest_sub_ids_by_quest.get(qid, frozenset())
        return f"quest:{qid}", qid, None, _infer_fg_sub(node_ids, vsubs)

    if (qid := idx.subquest_to_quest.get(talk_id)) is not None:
        return qhit(qid)
    if (
        node_ids
        and len(cqs := {q for nid in node_ids for q in idx.codex_sound_to_quests.get(nid, ())}) == 1
    ):
        return qhit(next(iter(cqs)))
    if len(qts := idx.quest_talks_to_quests.get(talk_id, ())) == 1:
        return qhit(next(iter(qts)))
    if len(acts := idx.activity_group_to_acts.get(talk_id, ())) == 1:
        aid = next(iter(acts))
        return f"activity_talk:{aid}", None, aid, None
    if len(npcs := idx.npc_visible_by_talk.get(talk_id, ())) == 1:
        nid = next(iter(npcs))
        cid = f"homeworld:{nid}" if nid in raw.homeworld_npcs else f"npc:{nid}"
        return cid, None, None, None
    if node_ids:
        for cq in (talk_id, talk_id // 100, talk_id // 1000):
            if cq >= 100 and cq in raw.quests:
                qs = str(cq)
                if all((ns := str(n)).startswith(qs) and len(ns) >= len(qs) + 2 for n in node_ids):
                    return qhit(cq)
        matched_qs: set[int] = set()
        for nid in node_ids:
            if len(ns := str(nid)) in (8, 9) and (q := int(ns[:-4])) in raw.quests:
                matched_qs.add(q)
            else:
                return None, None, None, None
        if len(matched_qs) == 1:
            return qhit(next(iter(matched_qs)))
    return None, None, None, None


def _route_npc_entity(npc_id: int, raw: dm.RawDialogueSnapshot) -> tuple[str, int | None]:
    if npc_id in raw.homeworld_npcs:
        return f"homeworld:{npc_id}", None
    return ("talk_type:FREE", npc_id) if raw.npcs[npc_id].invisiable else (f"npc:{npc_id}", None)


def _resolve_npc_pairs(
    npc_ids: Iterable[int], npcs: Mapping[int, dm.RawNpc], normalizer: spk.SpeakerNormalizer
) -> set[tuple[str, str]]:
    return {
        pair
        for nid in npc_ids
        if (npc := npcs.get(nid)) is not None
        and npc.name_hash
        and any(pair := normalizer.resolve_hash(npc.name_hash))
    }


def build_codex_chapter_maps(
    quest_codex: Sequence[dm.RawQuestCodexEntry],
) -> tuple[dict[int, int], dict[int, dict[int, int]]]:
    ch_by_q, sort_by_ch = dict[int, int](), defaultdict[int, dict[int, int]](dict)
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
    if (
        codex_chapter_by_quest is not None
        and (cid := codex_chapter_by_quest.get(quest.id)) in chapters
    ):
        return cid
    return None


def collect_claimed_pool_ids(
    all_convs: Sequence[CanonicalConversation],
) -> tuple[set[int], set[int]]:
    return (
        {n for c in all_convs if c.source_kind == "global_dialog" for n in c.nonempty_node_ids},
        {n for c in all_convs if c.source_kind == "reminder" for n in c.nonempty_node_ids},
    )


def _materialize_valid_set(
    raw: dm.RawDialogueSnapshot,
    has_text_key: Callable[[str], bool] | None,
    valid_text_hashes: AbstractSet[int] | None,
) -> AbstractSet[int]:
    if valid_text_hashes is not None:
        return valid_text_hashes - {0} if 0 in valid_text_hashes else valid_text_hashes
    if has_text_key is None:
        raise ValueError(
            "deduplicate_and_link_conversations requires has_text_key or valid_text_hashes"
        )
    cands = set(dm.iter_raw_content_hashes(raw))
    for qb in raw.quest_binoutputs.values():
        for s in qb.subquests:
            for h in (s.desc_hash, s.step_desc_hash):
                if h:
                    cands.add(h)
    return frozenset(h for h in cands if h and has_text_key(str(h)))


def _resolve_talk_candidate(
    convs_by_tid: Mapping[int, list[CanonicalConversation]], talk_id: int, context: str
) -> CanonicalConversation | None:
    cands = convs_by_tid.get(talk_id)
    if not cands or len(cands) == 1:
        return cands[0] if cands else None
    if context == "quest":
        pref = [
            c for c in cands if any(p.startswith("BinOutput/Talk/Quest/") for p in c.source_paths)
        ]
        pref = pref or [c for c in cands if c.talk_type is None]
    elif (rule := _CONTEXT_PREFS.get(context)) is not None:
        pfx, exp_type = rule
        pref = [
            c
            for c in cands
            if any(p.startswith(pfx) for p in c.source_paths) or c.talk_type == exp_type
        ]
    else:
        pref = cands
    chosen = pref or cands
    return chosen[0] if len(chosen) == 1 else None


def _partition_codex_runs(items: Sequence[_CodexRunItem]) -> list[list[_CodexRunItem]]:
    if not items:
        return []
    by_id: dict[int, int] = {}
    for i, (_, iid, _, _) in enumerate(items):
        by_id.setdefault(iid, i)
    adj = {
        i: [ni for nxt in nids if (ni := by_id.get(nxt)) is not None and ni != i]
        for i, (_, _, nids, _) in enumerate(items)
    }
    return [
        [items[i] for i in comp]
        for comp in weakly_connected_components(set(range(len(items))), adj)
    ]


def resolve_codex_block_subquests(
    raw: dm.RawDialogueSnapshot, quest_id: int, block_standard_talk_ids: Sequence[Sequence[int]]
) -> list[int | None]:
    if (cq := raw.codex_quests.get(quest_id)) is None:
        return []
    sub_ord: dict[int, int] = {}
    desc_subs, fin_subs, act_bc = (
        defaultdict[int, list[int]](list),
        defaultdict[int, set[int]](set),
        defaultdict[int, set[int]](set),
    )
    if (qb := raw.quest_binoutputs.get(quest_id)) is not None:
        for s in qb.subquests:
            if s.sub_id in sub_ord:
                continue
            sub_ord[s.sub_id] = s.order
            if s.desc_hash is not None:
                desc_subs[s.desc_hash].append(s.sub_id)
            for fc in s.finish_conds:
                if fc.type == QUEST_CONTENT_COMPLETE_TALK and fc.param:
                    fin_subs[fc.param[0]].add(s.sub_id)
        for qt in qb.talks:
            if active := extract_mentioned_subquests((qt,), QUEST_STATE_UNFINISHED, sub_ord.keys()):
                act_bc[qt.talk_id].update(active)
    uniq_desc = {h: sids[0] for h, sids in desc_subs.items() if len(sids) == 1}
    exact = [
        uniq_desc.get(cs.title_hash) if cs.title_hash is not None else None for cs in cq.subquests
    ]
    used_exact, closed, prev_open, out = (
        {s for s in exact if s is not None},
        set[int](),
        None,
        list[int | None](),
    )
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


def resolve_codex_block_subquests_map(raw: dm.RawDialogueSnapshot) -> dict[int, list[int | None]]:
    if not raw.codex_quests:
        return {}
    node_to_tids: dict[int, list[int]] = defaultdict(list)
    for t in itertools.chain(
        (x for x in raw.ordinary_talks if _talk_lane_of(x.source_path) == "standard"),
        raw.coop_talks,
    ):
        for n in t.dialog_list:
            node_to_tids[n.id].append(t.talk_id)
    result: dict[int, list[int | None]] = {}
    for qid in sorted(raw.codex_quests):
        if qid not in raw.quests:
            continue
        qtids: set[int] = set()
        if (qb := raw.quest_binoutputs.get(qid)) is not None:
            qtids.update(qt.talk_id for qt in qb.talks)
            for s in qb.subquests:
                for fc in s.finish_conds:
                    if fc.type == QUEST_CONTENT_COMPLETE_TALK and fc.param:
                        qtids.add(fc.param[0])
        block_tids = [
            [
                tid
                for it in cs.items
                for d in it.dialogs
                if not d.is_reminder and (m := node_to_tids.get(d.sound_id))
                for tid in ([x for x in m if x in qtids] or m)
            ]
            for cs in raw.codex_quests[qid].subquests
        ]
        result[qid] = resolve_codex_block_subquests(raw, qid, block_tids)
    return result


def _materialize_codex_run(
    qid: int,
    sub_idx: int,
    msub: int | None,
    run: Sequence[_CodexRunItem],
    claimed: set[int],
    *,
    for_baseline: bool,
    gd_by_id: Mapping[int, dm.RawDialogNode] | None = None,
    rem_by_id: Mapping[int, dm.RawReminder] | None = None,
) -> CanonicalConversation | None:
    ordered_ids, seen_ids = list[int](), set[int]()
    extra_next: dict[int, list[int]] = defaultdict(list)
    first_by_item = (
        {iid: nids[0] for _, iid, _, nids in run if nids} if gd_by_id is not None else {}
    )
    for _, _, next_iids, node_ids in run:
        if not (uids := [n for n in dict.fromkeys(node_ids) if n not in claimed]):
            continue
        for nid in uids:
            if nid not in seen_ids:
                seen_ids.add(nid)
                ordered_ids.append(nid)
        if gd_by_id is not None:
            for a, b in itertools.pairwise(uids):
                if b not in extra_next[a]:
                    extra_next[a].append(b)
            last_n = uids[-1]
            for ni in next_iids:
                if (
                    (tn := first_by_item.get(ni)) is not None
                    and tn != last_n
                    and tn not in extra_next[last_n]
                ):
                    extra_next[last_n].append(tn)
    if not ordered_ids:
        return None
    claimed.update(ordered_ids)
    run_ids, is_gd, rep = frozenset(ordered_ids), gd_by_id is not None, msgspec.structs.replace
    nodes: tuple[dm.RawDialogNode, ...] = (
        tuple(
            rep(
                orig := gd_by_id[n],
                next_dialogs=tuple(
                    dict.fromkeys(
                        t for t in (*orig.next_dialogs, *extra_next.get(n, ())) if t in run_ids
                    )
                ),
            )
            for n in ordered_ids
        )
        if gd_by_id is not None
        else ()
    )
    rems: tuple[dm.RawReminder, ...] = (
        tuple(
            rep(
                rem_by_id[r],
                next_reminder_id=ordered_ids[i + 1] if i + 1 < len(ordered_ids) else None,
            )
            for i, r in enumerate(ordered_ids)
        )
        if rem_by_id is not None
        else ()
    )
    ck = f"{'codex_gd' if is_gd else 'codex_rem'}:{qid}:{min(ordered_ids)}"
    paths = [] if for_baseline else [f"BinOutput/CodexQuest/{qid}.json"]
    return CanonicalConversation(
        ck,
        "global_dialog" if is_gd else "reminder",
        run_ids,
        source_paths=paths,
        nodes=nodes,
        reminders=rems,
        links=[_LinkRef(_PRIO_CODEX_QUEST, "codex_quest", "quest", qid, ordered_ids[0])],
        codex_sub_by_quest={qid: msub} if not for_baseline and msub is not None else {},
        codex_pos_by_quest={qid: (sub_idx, run[0][0])} if not for_baseline else {},
        default_init_dialog=ordered_ids[0],
    )


def _resolve_p12_winner(links: Sequence[_LinkRef], *, redacted: bool) -> _LinkRef:
    active = (
        [r for r in links if r.priority <= _PRIO_GROUP]
        or [r for r in links if r.priority == _PRIO_FINISH_COND]
        or [r for r in links if r.priority == _PRIO_TALK_EXCEL]
        or list(links)
    )
    best: dict[tuple[_LinkTargetKind, int], _LinkRef] = {}
    ordered = (
        sorted(active, key=lambda r: (r.priority, r.init_dialog is None)) if redacted else active
    )
    for ref in ordered:
        tkey = (ref.target_kind, ref.target_id)
        if (prev := best.get(tkey)) is None:
            best[tkey] = ref
            continue
        p_k = (prev.priority, not prev.init_dialog, prev.link_source)
        r_k = (ref.priority, not ref.init_dialog, ref.link_source)
        w, lo = (prev, ref) if redacted or p_k <= r_k else (ref, prev)
        comb = w.begin_cond_comb if w.begin_conds or not lo.begin_conds else lo.begin_cond_comb
        best[tkey] = _LinkRef(
            w.priority,
            w.link_source,
            w.target_kind,
            w.target_id,
            w.init_dialog if w.init_dialog is not None else lo.init_dialog,
            w.begin_conds or lo.begin_conds,
            comb,
            w.next_talks or lo.next_talks,
            w.perform_cfg or lo.perform_cfg,
        )
    return min(best.values(), key=lambda r: (_TARGET_RANK[r.target_kind], r.priority, r.target_id))


def _claim(conv: CanonicalConversation, cid: str, src: str, lk: _LinkRef | dm.RawTalkLink) -> None:
    conv.owner_collection_id, conv.owner_link_source = cid, src
    conv.default_init_dialog, conv.perform_cfg = lk.init_dialog, lk.perform_cfg
    conv.owner_begin_conds, conv.owner_begin_cond_comb, conv.owner_next_talks = (
        lk.begin_conds,
        lk.begin_cond_comb,
        lk.next_talks,
    )


class _Linker:
    def __init__(
        self,
        raw: dm.RawDialogueSnapshot,
        valid_set: AbstractSet[int],
        idx: LinkingIndexes,
        *,
        for_baseline: bool,
        red: _RedState | None,
    ) -> None:
        self.raw, self.valid_set, self.idx = raw, valid_set, idx
        self.for_baseline, self.red = for_baseline, red
        self.conv_by_key: dict[str, CanonicalConversation] = {}
        self.std_by_tid: dict[int, list[CanonicalConversation]] = defaultdict(list)
        self.std_convs: list[CanonicalConversation] = []
        self.fg_convs: list[CanonicalConversation] = []
        self.npco_convs: list[CanonicalConversation] = []
        self.quest_node_sets: set[frozenset[int]] = set()

    def _split_red_nodes(
        self, nodes: Sequence[dm.RawDialogNode]
    ) -> tuple[frozenset[int], frozenset[int], bool]:
        assert self.red is not None
        active = frozenset(
            n.id
            for n in nodes
            if n.content_hash is not None and n.content_hash not in self.valid_set
        )
        return (
            active,
            active & self.red.beta_node_ids,
            any(n.content_hash in self.valid_set for n in nodes),
        )

    def _eff_red(self, conv: CanonicalConversation, qid: int) -> frozenset[int]:
        assert self.red is not None
        return (
            conv.nonempty_node_ids if qid in self.red.full_beta_quest_ids else conv.beta_missing_ids
        )

    def _record_red_quest(
        self, qid: int, nids: AbstractSet[int], conv: CanonicalConversation | None = None
    ) -> None:
        assert self.red is not None
        self.red.quest_existing_nodes[qid].update(nids)
        for nid in nids:
            self.red.quest_node_to_quests[nid].add(qid)
        if conv is not None and conv.talk_id is not None:
            self.red.quest_linked_tids[qid].add(conv.talk_id)
            if not conv.has_valid:
                self.red.quest_dropped_tids[qid].add(conv.talk_id)

    def _red_meta(
        self,
        talk_id: int | None,
        qlinks: Sequence[dm.RawQuestTalkLink] = (),
        extra: Sequence[int] = (),
    ) -> tuple[tuple[str, str], ...]:
        assert self.red is not None
        if self.red.normalizer is None or talk_id is None:
            return ()
        nids = [
            *(n for ql in qlinks for n in ql.npc_ids),
            *self.red.talk_npcs.get(talk_id, ()),
            *extra,
        ]
        return (
            tuple(
                sorted(_resolve_npc_pairs(dict.fromkeys(nids), self.raw.npcs, self.red.normalizer))
            )
            if nids
            else ()
        )

    def _emit_red(
        self,
        conv: CanonicalConversation,
        cid: str,
        eff: frozenset[int],
        *,
        lk: _LinkRef | dm.RawTalkLink | None = None,
        init: int | None = None,
        omit_perf: bool = False,
        meta: tuple[tuple[str, str], ...] = (),
        esub: int | None = None,
        wsub: int | None = None,
        origin: ct.ConversationOriginKind | None = None,
    ) -> None:
        assert self.red is not None
        ns = VOICE_NS_REMINDER if conv.source_kind == "reminder" else VOICE_NS_DIALOG
        self.red.nodes_by_coll[cid].update((ns, nid) for nid in eff)
        conv.owner_collection_id, conv.nonempty_node_ids = cid, eff
        conv.default_init_dialog = lk.init_dialog if lk is not None else init
        conv.perform_cfg = None if lk is None or omit_perf else lk.perform_cfg
        conv.metadata_speaker_pairs = meta
        conv.explicit_sub_id, conv.weak_sub_id, conv.origin_kind = esub, wsub, origin
        self.red.emitted.append(conv)

    def _emit_red_quest(
        self,
        conv: CanonicalConversation,
        qid: int,
        lk: _LinkRef | dm.RawTalkLink | None = None,
        qlinks: Sequence[dm.RawQuestTalkLink] = (),
        extra: Sequence[int] = (),
        esub: int | None = None,
    ) -> None:
        if not (eff := self._eff_red(conv, qid)):
            self._record_red_quest(qid, conv.nonempty_node_ids)
            return
        self._record_red_quest(qid, conv.nonempty_node_ids, conv)
        meta = self._red_meta(conv.talk_id, qlinks, extra)
        self._emit_red(conv, f"quest:{qid}", eff, lk=lk, meta=meta, esub=esub)

    def _emit_red_activity(
        self,
        conv: CanonicalConversation,
        aid: int,
        lk: _LinkRef | dm.RawTalkLink | None = None,
        extra: Sequence[int] = (),
    ) -> None:
        assert self.red is not None
        if not conv.beta_missing_ids:
            return
        self.red.redacted_act_ids.add(aid)
        if conv.talk_id is not None:
            self.red.act_redacted_tids[aid].add(conv.talk_id)
        if extra:
            self.red.act_npcs[aid].extend(extra)
        meta = self._red_meta(conv.talk_id, extra=extra)
        self._emit_red(conv, f"activity_talk:{aid}", conv.beta_missing_ids, lk=lk, meta=meta)

    def _emit_red_entity(
        self,
        conv: CanonicalConversation,
        cid: str,
        lk: _LinkRef | dm.RawTalkLink | None = None,
        extra: Sequence[int] = (),
        *,
        omit_perf: bool = False,
    ) -> None:
        assert self.red is not None
        if not conv.beta_missing_ids:
            return
        (self.red.talk_type_colls if cid.startswith("talk_type:") else self.red.bounded_colls).add(
            cid
        )
        meta = self._red_meta(conv.talk_id, extra=extra)
        self._emit_red(conv, cid, conv.beta_missing_ids, lk=lk, omit_perf=omit_perf, meta=meta)

    def _ingest_ordinary_talks(self) -> None:
        by_sig: dict[tuple[int, _TalkLane, frozenset[int]], CanonicalConversation] = {}
        key_counts: Counter[int] = Counter()
        q_by_tid: dict[int, list[frozenset[int]]] = defaultdict(list)
        deferred: list[tuple[dm.RawTalk, _TalkLane]] = []
        red, valid = self.red, self.valid_set

        def track_lane(talk: dm.RawTalk, lane: _TalkLane, raw_ids: frozenset[int]) -> bool:
            if lane == "standard" and talk.source_path.startswith("BinOutput/Talk/Quest/"):
                self.quest_node_sets.add(raw_ids)
                q_by_tid[talk.talk_id].append(raw_ids)
            elif lane == "free_group" and any(raw_ids <= q for q in q_by_tid.get(talk.talk_id, ())):
                return False
            return True

        def process(talk: dm.RawTalk, lane: _TalkLane) -> None:
            if not (nodes := talk.dialog_list):
                return
            if red is None:
                if not (active := frozenset(n.id for n in nodes if n.content_hash in valid)):
                    return
                raw_ids = active if len(active) == len(nodes) else frozenset(n.id for n in nodes)
                if not track_lane(talk, lane, raw_ids):
                    return
                bm, hv = frozenset[int](), True
            else:
                raw_ids = frozenset(n.id for n in nodes)
                if not track_lane(talk, lane, raw_ids):
                    return
                active, bm, hv = self._split_red_nodes(nodes)
                if not active or (not bm and not (red.full_beta_quest_ids and lane != "npc_other")):
                    return
            sig = (talk.talk_id, lane, raw_ids)
            if (ex := by_sig.get(sig)) is not None:
                ex.source_paths.append(talk.source_path)
                if ex.talk_type is None and talk.talk_type is not None:
                    ex.talk_type = talk.talk_type
                return
            cnt = key_counts[talk.talk_id]
            key_counts[talk.talk_id] = cnt + 1
            ck = f"talk:{talk.talk_id}:{min(raw_ids)}:{cnt}"
            conv = CanonicalConversation(
                ck,
                "talk",
                active,
                talk.talk_id,
                talk.talk_type,
                [talk.source_path],
                nodes,
                talk_lane=lane,
                beta_missing_ids=bm,
                has_valid=hv,
            )
            by_sig[sig] = self.conv_by_key[ck] = conv
            if lane == "standard":
                self.std_by_tid[talk.talk_id].append(conv)
                self.std_convs.append(conv)
            else:
                (self.fg_convs if lane == "free_group" else self.npco_convs).append(conv)

        for talk in sorted(
            self.raw.ordinary_talks, key=operator.attrgetter("talk_id", "source_path")
        ):
            if (lane := _talk_lane_of(talk.source_path)) == "standard":
                process(talk, lane)
            else:
                deferred.append((talk, lane))
        for talk, lane in deferred:
            process(talk, lane)

    def _ingest_coop_talks(self) -> None:
        seen, red, valid, raw = (
            set[tuple[int, frozenset[int]]](),
            self.red,
            self.valid_set,
            self.raw,
        )
        for t in sorted(
            raw.coop_talks, key=lambda x: (x.coop_sub_id or 0, x.talk_id, x.source_path)
        ):
            if not t.dialog_list or t.coop_sub_id is None:
                continue
            if red is None:
                if not (
                    active := frozenset(n.id for n in t.dialog_list if n.content_hash in valid)
                ):
                    continue
                raw_ids = (
                    active
                    if len(active) == len(t.dialog_list)
                    else frozenset(n.id for n in t.dialog_list)
                )
                if raw_ids in self.quest_node_sets or (sig := (t.coop_sub_id, raw_ids)) in seen:
                    continue
                seen.add(sig)
                bm, hv = frozenset[int](), True
            else:
                raw_ids = frozenset(n.id for n in t.dialog_list)
                if raw_ids in self.quest_node_sets or (sig := (t.coop_sub_id, raw_ids)) in seen:
                    continue
                seen.add(sig)
                active, bm, hv = self._split_red_nodes(t.dialog_list)
                if not active:
                    continue
            qid, ck = t.coop_sub_id // 100, f"coop:{t.coop_sub_id}:{t.talk_id}:{min(raw_ids)}"
            conv = CanonicalConversation(
                ck,
                "talk",
                active,
                t.talk_id,
                "COOP",
                [t.source_path],
                t.dialog_list,
                coop_sub_id=t.coop_sub_id,
                beta_missing_ids=bm,
                has_valid=hv,
            )
            if red is not None:
                if qid in raw.quests:
                    self._emit_red_quest(conv, qid)
                elif bm:
                    self._emit_red_entity(conv, "talk_type:OTHER")
            else:
                if qid in raw.quests:
                    conv.links.append(_LinkRef(_PRIO_QUEST_TALK, "coop", "quest", qid))
                else:
                    logger.warning(
                        "Coop talk %d (%s) references missing quest %d; routing to talk_type:OTHER",
                        t.talk_id,
                        t.source_path,
                        qid,
                    )
                self.conv_by_key[ck] = conv

    def _attach_primary_talk_links(self) -> None:
        raw, idx, std, red = self.raw, self.idx, self.std_by_tid, self.red
        for qid in sorted(raw.quest_binoutputs):
            if qid not in raw.quests:
                continue
            qb = raw.quest_binoutputs[qid]
            for ql in qb.talks:
                if (conv := _resolve_talk_candidate(std, ql.talk_id, "quest")) is None:
                    continue
                if not self.for_baseline:
                    conv.quest_links_by_quest.setdefault(qid, []).append(ql)
                conv.links.append(
                    _LinkRef(
                        _PRIO_QUEST_TALK,
                        "quest_talk",
                        "quest",
                        qid,
                        ql.init_dialog,
                        perform_cfg=ql.perform_cfg,
                    )
                )
            for s in qb.subquests:
                for fc in s.finish_conds:
                    if (
                        fc.type == QUEST_CONTENT_COMPLETE_TALK
                        and fc.param
                        and (conv := _resolve_talk_candidate(std, fc.param[0], "quest")) is not None
                    ):
                        if not self.for_baseline:
                            conv.finish_subs_by_quest.setdefault(qid, set()).add(s.sub_id)
                        conv.links.append(_LinkRef(_PRIO_FINISH_COND, "finish_cond", "quest", qid))

        def add_refs(
            tl: dm.RawTalkLink,
            ctx: str,
            prio: int,
            src: str,
            kind: _LinkTargetKind,
            tgts: Sequence[int],
        ) -> None:
            if (conv := _resolve_talk_candidate(std, tl.talk_id, ctx)) is None:
                return
            tail = (
                tl.init_dialog,
                tl.begin_conds,
                tl.begin_cond_comb,
                tl.next_talks,
                tl.perform_cfg,
            )
            conv.links.extend(_LinkRef(prio, src, kind, t, *tail) for t in tgts)

        for tl in raw.storyboard_group_links:
            if tl.target_id is not None and (aids := idx.anecdotes_by_storyboard.get(tl.target_id)):
                add_refs(tl, "anecdote", _PRIO_GROUP, "storyboard_group", "anecdote", aids)
        for tl in raw.activity_group_links:
            if tl.target_id is not None and tl.target_id in raw.activities:
                add_refs(tl, "activity", _PRIO_GROUP, "activity_group", "activity", (tl.target_id,))
        for tl in raw.scenery_group_links:
            if (
                tl.target_id is not None
                and (aid := scenery_to_activity_id(tl.target_id, raw)) is not None
            ):
                add_refs(tl, "scenery", _PRIO_GROUP, "scenery_group", "activity", (aid,))
        for tl in raw.gadget_group_links:
            if tl.target_id is not None and tl.target_id in raw.quests:
                add_refs(tl, "gadget", _PRIO_GROUP, "gadget_group", "quest", (tl.target_id,))
        for tl in raw.talk_excel_links:
            if tl.load_type == "TALK_ACTIVITY":
                if tl.target_id is not None and tl.target_id in raw.activities:
                    add_refs(
                        tl, "activity", _PRIO_TALK_EXCEL, "talk_excel", "activity", (tl.target_id,)
                    )
            elif tl.load_type == "TALK_STORYBOARD":
                if red is None:
                    if va := [a for a in tl.anecdote_cond_ids if a in raw.anecdotes]:
                        add_refs(tl, "anecdote", _PRIO_TALK_EXCEL, "talk_excel", "anecdote", va)
                elif tl.anecdote_cond_ids and (
                    conv := _resolve_talk_candidate(std, tl.talk_id, "anecdote")
                ):
                    for aid in tl.anecdote_cond_ids:
                        if aid in raw.anecdotes:
                            kind: _LinkTargetKind = "anecdote"
                        elif not conv.has_valid and conv.beta_missing_ids:
                            kind = "withheld_anecdote"
                            red.withheld_anec_npcs[aid].extend(tl.npc_ids)
                        else:
                            continue
                        conv.links.append(
                            _LinkRef(
                                _PRIO_TALK_EXCEL,
                                "talk_excel",
                                kind,
                                aid,
                                tl.init_dialog,
                                perform_cfg=tl.perform_cfg,
                            )
                        )
            elif tl.target_id is not None and tl.target_id in raw.quests:
                add_refs(tl, "quest", _PRIO_TALK_EXCEL, "talk_excel", "quest", (tl.target_id,))

    def _merge_quest_dialog_components(self) -> list[CanonicalConversation]:
        raw, red, valid = self.raw, self.red, self.valid_set
        quest_std: dict[int, list[CanonicalConversation]] = defaultdict(list)
        if not self.for_baseline:
            for c in self.conv_by_key.values():
                if (
                    c.source_kind == "talk"
                    and c.talk_lane == "standard"
                    and not any(r.target_kind in ("anecdote", "withheld_anecdote") for r in c.links)
                ):
                    for qid in {r.target_id for r in c.links if r.target_kind == "quest"}:
                        quest_std[qid].append(c)

        standalone: list[CanonicalConversation] = []
        for qid in sorted(raw.quest_binoutputs):
            if qid not in raw.quests or not (qb := raw.quest_binoutputs[qid]).dialog_list:
                continue
            if red is None:
                active_ids = frozenset(n.id for n in qb.dialog_list if n.content_hash in valid)
            else:
                is_full = qid in red.full_beta_quest_ids
                active_ids = frozenset(
                    n.id
                    for n in qb.dialog_list
                    if n.content_hash is not None
                    and n.content_hash not in valid
                    and (n.id in red.beta_node_ids or is_full)
                )
            if not active_ids:
                continue
            by_node: dict[int, set[str]] = defaultdict(set)
            out_to: dict[int, set[str]] = defaultdict(set)
            by_init: dict[int, set[str]] = defaultdict(set)
            if self.for_baseline:
                parts: list[tuple[tuple[dm.RawDialogNode, ...], frozenset[int]]] = [
                    ((), active_ids)
                ]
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
                parts = partition_dialog_components(qb.dialog_list, active_ids)

            for cnodes, cactive in parts:
                adj_tgts, prec = set[str](), set[str]()
                for n in cnodes:
                    if h := by_init.get(n.id):
                        adj_tgts.update(h)
                        prec.update(h)
                    if h := out_to.get(n.id):
                        adj_tgts.update(h)
                    for nxt in n.next_dialogs:
                        if h := by_node.get(nxt):
                            adj_tgts.update(h)
                            prec.update(h)
                if len(adj_tgts) == 1:
                    tck = next(iter(adj_tgts))
                    tc = self.conv_by_key[tck]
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
                paths = [] if self.for_baseline else [f"BinOutput/Quest/{qid}.json"]
                lks = [_LinkRef(_PRIO_QUEST_DIALOG, "quest_dialog", "quest", qid)]
                conv = CanonicalConversation(
                    ck, "quest_dialog", cactive, source_paths=paths, nodes=cnodes, links=lks
                )
                if red is None:
                    self.conv_by_key[ck] = conv
                standalone.append(conv)
        return standalone

    def _apply_codex_links(self, standalone_qds: Sequence[CanonicalConversation]) -> None:
        raw, red, valid = self.raw, self.red, self.valid_set
        if not raw.codex_quests:
            return
        codex_sids, codex_rids = set[int](), set[int]()
        for qid, cq in raw.codex_quests.items():
            if qid in raw.quests:
                for cs in cq.subquests:
                    for it in cs.items:
                        for d in it.dialogs:
                            (codex_rids if d.is_reminder else codex_sids).add(d.sound_id)

        convs_by_node: dict[int, list[CanonicalConversation]] = defaultdict(list)
        if codex_sids:
            for c in self.conv_by_key.values():
                ok_fg = c.talk_lane == "free_group" and c.talk_id is not None and c.talk_id >= 1000
                elig = (c.source_kind == "quest_dialog" and red is None) or (
                    c.source_kind == "talk" and (c.talk_lane == "standard" or ok_fg)
                )
                if elig and not codex_sids.isdisjoint(c.nonempty_node_ids):
                    for nid in c.nonempty_node_ids & codex_sids:
                        convs_by_node[nid].append(c)

        qdialogs_by_qnode: dict[tuple[int, int], list[CanonicalConversation]] = defaultdict(list)
        if red is not None:
            for qd in standalone_qds:
                qid = qd.links[0].target_id
                for nid in qd.nonempty_node_ids:
                    qdialogs_by_qnode[(qid, nid)].append(qd)
            gd_by_id, rem_by_id, seen_gd, seen_rem = (
                red.gd_nodes,
                red.rem_by_id,
                red.claimed_gd,
                red.claimed_rem,
            )
        else:
            gd_by_id = (
                {
                    n.id: n
                    for n in raw.global_dialog_nodes
                    if n.id in codex_sids and n.content_hash in valid
                }
                if codex_sids
                else {}
            )
            rem_by_id = (
                {r.id: r for r in raw.reminders if r.id in codex_rids and r.content_hash in valid}
                if codex_rids
                else {}
            )
            seen_gd, seen_rem = set[int](), set[int]()

        def unlinked_key(c: CanonicalConversation) -> tuple[int, int, int, str]:
            return (
                _TALK_LANE_RANK[c.talk_lane],
                -len(c.nonempty_node_ids),
                (c.talk_id or 0) if red is not None else 0,
                c.source_paths[0] if red is not None else c.conv_key,
            )

        for qid in sorted(raw.codex_quests):
            if qid not in raw.quests:
                continue
            is_full = red is not None and qid in red.full_beta_quest_ids
            cq = raw.codex_quests[qid]
            blocks = []
            for sub_idx, cs in enumerate(cq.subquests):
                hits, std_tids = list[CanonicalConversation](), list[int]()
                gd_items, rem_items = list[_CodexRunItem](), list[_CodexRunItem]()
                for i_ord, it in enumerate(cs.items):
                    igd, irem = list[int](), list[int]()
                    for d in it.dialogs:
                        sid = d.sound_id
                        if d.is_reminder:
                            if (
                                sid in rem_by_id
                                and sid not in seen_rem
                                and (red is None or sid in red.beta_reminder_ids or is_full)
                            ):
                                irem.append(sid)
                            continue
                        if red is not None and (mqds := qdialogs_by_qnode.get((qid, sid))):
                            for qd in mqds:
                                qd.codex_pos_by_quest.setdefault(qid, (sub_idx, i_ord))
                                hits.append(qd)
                            continue
                        if matched := convs_by_node.get(sid):
                            tgts = [
                                c
                                for c in matched
                                if any(
                                    r.target_kind == "quest" and r.target_id == qid for r in c.links
                                )
                            ]
                            if not tgts and (unl := [c for c in matched if not c.links]):
                                ch = min(unl, key=unlinked_key)
                                ch.links.append(
                                    _LinkRef(_PRIO_CODEX_QUEST, "codex_quest", "quest", qid)
                                )
                                tgts = [ch]
                            if not self.for_baseline:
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
                            sid in gd_by_id
                            and sid not in seen_gd
                            and (red is None or sid in red.beta_node_ids or is_full)
                        ):
                            igd.append(sid)
                    if igd:
                        gd_items.append((i_ord, it.item_id, it.next_item_ids, igd))
                    if irem:
                        rem_items.append((i_ord, it.item_id, it.next_item_ids, irem))
                blocks.append((hits, std_tids, gd_items, rem_items))
            bsubs = (
                resolve_codex_block_subquests(raw, qid, [b[1] for b in blocks])
                if not self.for_baseline
                else [None] * len(cq.subquests)
            )
            for sub_idx, (hits, _, gd_items, rem_items) in enumerate(blocks):
                msub = bsubs[sub_idx]
                if not self.for_baseline and msub is not None:
                    for c in hits:
                        c.codex_sub_by_quest.setdefault(qid, msub)
                for items, seen_p, gd_m, rem_m in (
                    (gd_items, seen_gd, gd_by_id, None),
                    (rem_items, seen_rem, None, rem_by_id),
                ):
                    for run in _partition_codex_runs(items):
                        conv = _materialize_codex_run(
                            qid,
                            sub_idx,
                            msub,
                            run,
                            seen_p,
                            for_baseline=self.for_baseline,
                            gd_by_id=gd_m,
                            rem_by_id=rem_m,
                        )
                        if conv is None:
                            continue
                        if red is not None:
                            self._emit_red(
                                conv,
                                f"quest:{qid}",
                                conv.nonempty_node_ids,
                                init=conv.default_init_dialog,
                            )
                        else:
                            self.conv_by_key[conv.conv_key] = conv

    def _assign_entity(
        self,
        conv: CanonicalConversation,
        cid: str,
        src: str,
        tl: dm.RawTalkLink,
        extra: tuple[int, ...] = (),
        *,
        origin: ct.ConversationOriginKind | None = None,
        onpc: int | None = None,
        suite_id: int | None = None,
        omit_perf_red: bool = False,
    ) -> None:
        if self.red is not None:
            conv.owner_collection_id = "__claimed__"
            self._emit_red_entity(conv, cid, tl, extra, omit_perf=omit_perf_red)
            return
        _claim(conv, cid, src, tl)
        if origin is not None:
            conv.origin_kind = origin
        conv.origin_npc_id = onpc
        if suite_id is not None:
            conv.gift_suite_id = suite_id
        if cid.startswith("talk_type:"):
            conv.unassociated_collection_id = cid

    def _assign_signal(
        self,
        conv: CanonicalConversation,
        route: _SignalRoute,
        src: str,
        tl: dm.RawTalkLink,
        extra: tuple[int, ...] = (),
    ) -> None:
        if self.red is not None:
            conv.owner_collection_id = "__claimed__"
            if route.activity_id is not None:
                self._emit_red_activity(conv, route.activity_id, tl, extra)
            elif route.quest_id is not None:
                self._emit_red_quest(conv, route.quest_id, tl, (), extra, route.explicit_sub_id)
            return
        _claim(conv, route.collection_id, src, tl)
        conv.origin_kind, conv.explicit_sub_id, conv.is_post_subquest_hint = (
            route.origin_kind,
            route.explicit_sub_id,
            route.is_post_subquest_hint,
        )

    def _route_entity_and_group_talks(self) -> None:
        raw, idx, std, red = self.raw, self.idx, self.std_by_tid, self.red
        for tl in raw.furniture_group_links:
            if (
                (fid := tl.target_id) in raw.homeworld_furniture
                and (conv := _resolve_talk_candidate(std, tl.talk_id, "furniture"))
                and not conv.owner_collection_id
            ):
                self._assign_entity(
                    conv, f"homeworld:furniture:{fid}", "furniture_group", tl, omit_perf_red=True
                )

        npc_links_by_conv: dict[str, dict[int, dm.RawTalkLink]] = defaultdict(dict)
        for tl in raw.npc_group_links:
            if (
                (nid := tl.target_id) is not None
                and nid in raw.npcs
                and (conv := _resolve_talk_candidate(std, tl.talk_id, "npc"))
                and not conv.owner_collection_id
            ):
                npc_links_by_conv[conv.conv_key].setdefault(nid, tl)

        deferred_npcs: list[tuple[CanonicalConversation, int, dm.RawTalkLink]] = []
        for ck, nlinks in npc_links_by_conv.items():
            conv = self.conv_by_key[ck]
            pid, pool = _select_primary_npc_id(
                conv.nodes, None if red is not None else conv.nonempty_node_ids, nlinks, raw.npcs
            )
            plink = nlinks[pid]
            if pid in raw.homeworld_npcs:
                sid = (
                    idx.homeworld_event_suites.get(conv.talk_id)
                    if red is None and conv.talk_id is not None
                    else None
                )
                self._assign_entity(
                    conv,
                    f"homeworld:{pid}",
                    "npc_group",
                    plink,
                    (pid,),
                    origin="gift_set" if sid is not None else None,
                    suite_id=sid,
                )
            elif conv.talk_id is not None and conv.talk_id in idx.rc_by_npc.get(pid, ()):
                self._assign_entity(conv, f"role_combat:{pid}", "npc_group", plink, (pid,))
            elif conv.talk_id is not None and conv.talk_id in idx.gcg_by_npc.get(pid, ()):
                self._assign_entity(conv, f"gcg:{pid}", "npc_group", plink, (pid,))
            else:
                pnpc = raw.npcs[pid]
                policy: _SignalPolicy = (
                    "activity_daily"
                    if pnpc.is_activity_daily_npc
                    else "non_daily"
                    if all(not raw.npcs[nid].is_daily for nid in pool)
                    else "daily_invis"
                    if pnpc.invisiable
                    else "daily"
                )
                if (route := _route_signal(plink, raw, idx.subquest_to_quest, policy)) is not None:
                    self._assign_signal(conv, route, "npc_group", plink, (pid,))
                else:
                    deferred_npcs.append((conv, pid, plink))

        fb_gadgets: list[dm.RawTalkLink] = []
        glinks = sorted(
            (
                lk
                for lk in raw.gadget_group_links
                if lk.target_id is None or lk.target_id not in raw.quests
            ),
            key=lambda x: (
                x.talk_id,
                x.group_id if x.group_id is not None else _MISSING_SORT_INT,
                x.config_id if x.config_id is not None else _MISSING_SORT_INT,
            ),
        )
        for tl in glinks:
            if (
                conv := _resolve_talk_candidate(std, tl.talk_id, "gadget")
            ) is None or conv.owner_collection_id:
                continue
            if (route := _route_signal(tl, raw, idx.subquest_to_quest, "gadget")) is not None:
                self._assign_signal(conv, route, "gadget_group", tl)
            else:
                fb_gadgets.append(tl)

        for tl in sorted(raw.blossom_group_links, key=_GET_TALK_ID):
            if (
                conv := _resolve_talk_candidate(std, tl.talk_id, "blossom")
            ) is None or conv.owner_collection_id:
                continue
            vnpcs = [nid for nid in tl.npc_ids if nid in raw.npcs]
            if chosen := [nid for nid in vnpcs if nid != PAIMON_NPC_ID] or vnpcs:
                cid, onpc = _route_npc_entity(chosen[0], raw)
                self._assign_entity(
                    conv, cid, "blossom_group", tl, (chosen[0],), origin="blossom", onpc=onpc
                )

        for conv, pid, plink in deferred_npcs:
            if not conv.owner_collection_id:
                cid, onpc = _route_npc_entity(pid, raw)
                self._assign_entity(conv, cid, "npc_group", plink, (pid,), onpc=onpc)

        for tl in fb_gadgets:
            if (
                conv := _resolve_talk_candidate(std, tl.talk_id, "gadget")
            ) and not conv.owner_collection_id:
                self._assign_entity(conv, "talk_type:GADGET", "gadget_group", tl)

    def run(self) -> list[CanonicalConversation]:
        raw, red = self.raw, self.red
        self._ingest_ordinary_talks()
        if red is None:
            self._ingest_coop_talks()
        self._attach_primary_talk_links()
        standalone_qds = self._merge_quest_dialog_components()
        self._apply_codex_links(standalone_qds)

        for conv in self.npco_convs:
            if red is not None and not conv.beta_missing_ids:
                continue
            has_npc = conv.talk_id is not None and conv.talk_id in raw.npcs
            cid, onpc = (
                _route_npc_entity(conv.talk_id, raw)
                if has_npc and conv.talk_id is not None
                else ("talk_type:OTHER", None)
            )
            if red is not None:
                (red.talk_type_colls if cid.startswith("talk_type:") else red.bounded_colls).add(
                    cid
                )
                meta = (
                    tuple(sorted(_resolve_npc_pairs((conv.talk_id,), raw.npcs, red.normalizer)))
                    if has_npc and conv.talk_id is not None and red.normalizer
                    else ()
                )
                self._emit_red(conv, cid, conv.beta_missing_ids, meta=meta)
            else:
                conv.owner_collection_id, conv.owner_link_source = (
                    cid,
                    "npc_other" if has_npc else "unassociated",
                )
                if has_npc:
                    conv.origin_kind, conv.origin_npc_id = "npc_other", onpc
                if cid.startswith("talk_type:"):
                    conv.unassociated_collection_id = cid

        for conv in self.std_convs if red is not None else list(self.conv_by_key.values()):
            if conv.owner_collection_id or not conv.links:
                continue
            w = _resolve_p12_winner(conv.links, redacted=red is not None)
            if red is not None:
                conv.owner_collection_id = "__claimed__"
                if w.target_kind == "quest":
                    self._emit_red_quest(
                        conv, w.target_id, w, conv.quest_links_by_quest.get(w.target_id, ())
                    )
                elif w.target_kind == "activity":
                    self._emit_red_activity(conv, w.target_id, w)
                elif conv.beta_missing_ids and (w.target_kind == "anecdote" or not conv.has_valid):
                    if w.target_kind == "anecdote":
                        red.redacted_anec_ids.add(w.target_id)
                        if not conv.has_valid and conv.talk_id is not None:
                            red.anec_dropped_tids[w.target_id].add(conv.talk_id)
                    else:
                        red.withheld_anec_ids.add(w.target_id)
                    self._emit_red(
                        conv,
                        f"anecdote:{w.target_id}",
                        conv.beta_missing_ids,
                        lk=w,
                        meta=self._red_meta(conv.talk_id),
                    )
            else:
                if w.target_kind == "quest" and (
                    sec := sorted({r.target_id for r in conv.links if r.target_kind == "activity"})
                ):
                    conv.secondary_activity_ids = tuple(sec)
                conv.links, conv.unassociated_collection_id = [w], ""
                _claim(conv, f"{_TARGET_PREFIX[w.target_kind]}:{w.target_id}", w.link_source, w)

        self._route_entity_and_group_talks()

        if red is not None:
            self._ingest_coop_talks()
            for qd in standalone_qds:
                qid = qd.links[0].target_id
                self._record_red_quest(qid, qd.nonempty_node_ids)
                self._emit_red(qd, f"quest:{qid}", qd.nonempty_node_ids)

        dropped, q_existing = self._route_cutscenes()
        self._route_free_groups(q_existing, dropped)

        if red is None:
            for dk in dropped:
                self.conv_by_key.pop(dk, None)
        pool = self.std_convs if red is not None else list(self.conv_by_key.values())
        for conv in pool:
            if conv.owner_collection_id:
                continue
            tt = (
                "talk_type:GADGET"
                if _is_gadget_talk(conv.source_paths, conv.talk_type)
                else "talk_type:OTHER"
            )
            if red is not None:
                self._emit_red_entity(conv, tt)
            else:
                conv.owner_collection_id = conv.unassociated_collection_id = tt
                conv.owner_link_source, conv.default_init_dialog = "unassociated", None
        if red is not None:
            if ug := frozenset(
                n for n in red.gd_nodes if n not in red.claimed_gd and n in red.beta_node_ids
            ):
                red.has_unclaimed_gd = True
                c = CanonicalConversation(
                    "global_dialog", "global_dialog", ug, nodes=raw.global_dialog_nodes
                )
                self._emit_red(c, "global_dialog", ug)
            if ur := frozenset(
                r for r in red.rem_by_id if r not in red.claimed_rem and r in red.beta_reminder_ids
            ):
                red.has_unclaimed_rem = True
                c = CanonicalConversation("reminder", "reminder", ur, reminders=raw.reminders)
                self._emit_red(c, "reminder", ur)
            return red.emitted
        return pool

    def _route_cutscenes(self) -> tuple[set[str], dict[int, set[int]]]:
        raw, idx, red, dropped = self.raw, self.idx, self.red, set[str]()
        cutscenes = [
            c
            for c in (self.std_convs if red is not None else self.conv_by_key.values())
            if not c.owner_collection_id
            and c.talk_lane == "standard"
            and _is_cutscene_talk(c.source_paths)
        ]
        if red is None:
            cs_nids: AbstractSet[int] = (
                {n for c in cutscenes for n in c.nonempty_node_ids} if cutscenes else frozenset()
            )
            qnode_to_qs, q_existing = (
                defaultdict[int, set[int]](set),
                defaultdict[int, set[int]](set),
            )
            for c in self.conv_by_key.values():
                if c.talk_lane != "free_group" and c.owner_collection_id.startswith("quest:"):
                    qid = int(c.owner_collection_id.split(":", 1)[1])
                    q_existing[qid].update(c.nonempty_node_ids)
                    for nid in c.nonempty_node_ids & cs_nids if cs_nids else ():
                        qnode_to_qs[nid].add(qid)
        else:
            qnode_to_qs, q_existing = red.quest_node_to_quests, red.quest_existing_nodes
        for conv in cutscenes:
            cs_ids = (
                frozenset(n.id for n in conv.nodes if n.content_hash is not None)
                if red is not None
                else conv.nonempty_node_ids
            )
            tqid, esub = _resolve_cutscene_quest(conv.talk_id, cs_ids, raw, idx, qnode_to_qs)
            if tqid is None:
                continue
            if red is not None:
                conv.owner_collection_id = "__claimed__"
                if (eff := self._eff_red(conv, tqid)) and not (eff <= q_existing.get(tqid, set())):
                    self._record_red_quest(tqid, eff, conv)
                    self._emit_red(
                        conv, f"quest:{tqid}", eff, meta=self._red_meta(conv.talk_id), esub=esub
                    )
            elif conv.nonempty_node_ids <= q_existing.get(tqid, set()):
                dropped.add(conv.conv_key)
            else:
                conv.owner_collection_id, conv.owner_link_source, conv.explicit_sub_id = (
                    f"quest:{tqid}",
                    "cutscene",
                    esub,
                )
                q_existing[tqid].update(conv.nonempty_node_ids)
        return dropped, q_existing

    def _route_free_groups(
        self, q_existing: Mapping[int, AbstractSet[int]], dropped: set[str]
    ) -> None:
        raw, idx, red = self.raw, self.idx, self.red
        for conv in self.fg_convs:
            fg_ids = (
                frozenset(n.id for n in conv.nodes if n.content_hash is not None)
                if red is not None
                else conv.nonempty_node_ids
            )
            codex_qid = (
                next((r.target_id for r in conv.links if r.target_kind == "quest"), None)
                if red is not None
                else (
                    int(conv.owner_collection_id.split(":", 1)[1])
                    if conv.owner_collection_id.startswith("quest:")
                    else None
                )
            )
            if codex_qid is not None:
                owner_cid: str | None = f"quest:{codex_qid}"
                fg_qid, fg_act = codex_qid, None
                fg_sub = _infer_fg_sub(
                    fg_ids, idx.quest_sub_ids_by_quest.get(codex_qid, frozenset())
                )
            else:
                owner_cid, fg_qid, fg_act, fg_sub = _resolve_free_group_owner(
                    conv.talk_id, fg_ids, raw, idx
                )
            if red is not None:
                if fg_qid is not None:
                    if (eff := self._eff_red(conv, fg_qid)) and not (
                        eff <= q_existing.get(fg_qid, set())
                    ):
                        self._emit_red(conv, f"quest:{fg_qid}", eff, wsub=fg_sub, origin="narrator")
                elif conv.beta_missing_ids:
                    if fg_act is not None:
                        red.redacted_act_ids.add(fg_act)
                        cid = f"activity_talk:{fg_act}"
                    elif owner_cid is not None:
                        red.bounded_colls.add(owner_cid)
                        cid = owner_cid
                    else:
                        red.talk_type_colls.add("talk_type:NARRATOR")
                        cid = "talk_type:NARRATOR"
                    self._emit_red(conv, cid, conv.beta_missing_ids, origin="narrator")
                continue
            conv.has_dialog_chains, conv.origin_kind = (
                any(bool(n.next_dialogs) for n in conv.nodes),
                "narrator",
            )
            if fg_qid is not None:
                if conv.nonempty_node_ids <= q_existing.get(fg_qid, set()):
                    dropped.add(conv.conv_key)
                else:
                    conv.owner_collection_id, conv.weak_sub_id = f"quest:{fg_qid}", fg_sub
                    if codex_qid is None:
                        conv.owner_link_source = "free_group"
            elif owner_cid is not None:
                conv.owner_collection_id, conv.owner_link_source = owner_cid, "free_group"
            else:
                conv.owner_collection_id = conv.unassociated_collection_id = "talk_type:NARRATOR"
                conv.owner_link_source = "unassociated"


def _quest_subquest_tiers(
    raw: dm.RawDialogueSnapshot, quest_id: int, valid_set: AbstractSet[int]
) -> tuple[dict[int, int], dict[int, int]]:
    if (qb := raw.quest_binoutputs.get(quest_id)) is None:
        return {}, {}
    sub_tier, sub_order = dict[int, int](), dict[int, int]()
    for s in qb.subquests:
        if s.sub_id not in sub_order:
            sub_order[s.sub_id] = s.order
            has_d = s.desc_hash in valid_set or s.step_desc_hash in valid_set
            sub_tier[s.sub_id] = 2 if s.show_type == QUEST_SHOW_HIDDEN else (0 if has_d else 1)
    return sub_tier, sub_order


def _conv_quest_sub_rank(
    conv: CanonicalConversation,
    quest_id: int,
    sub_tier: Mapping[int, int],
    sub_order: Mapping[int, int],
) -> tuple[int, int, int]:
    vsubs = sub_order.keys()

    def earliest(sids: AbstractSet[int]) -> int:
        return min(sids, key=lambda s: (sub_tier[s], sub_order[s], s))

    qlinks = conv.quest_links_by_quest.get(quest_id, ())
    cands: AbstractSet[int] = frozenset()
    if (csub := conv.codex_sub_by_quest.get(quest_id)) is not None and csub in vsubs:
        cands = {csub}
    elif conv.explicit_sub_id is not None and conv.explicit_sub_id in vsubs:
        cands = {conv.explicit_sub_id}
    elif vfin := {s for s in conv.finish_subs_by_quest.get(quest_id, ()) if s in vsubs}:
        cands = vfin
    elif conv.coop_sub_id is not None and conv.coop_sub_id in vsubs:
        cands = {conv.coop_sub_id}
    elif unf := extract_mentioned_subquests(qlinks, QUEST_STATE_UNFINISHED, vsubs):
        cands = unf
    else:
        fin_cands = {
            min(req, key=lambda s: (-sub_order[s], sub_tier[s], s))
            if (
                req := evaluate_begin_cond_required_subquests(
                    lk.begin_conds,
                    lk.begin_cond_comb,
                    target_state=QUEST_STATE_FINISHED,
                    valid_sub_ids=vsubs,
                )
            )
            else earliest(fin)
            for lk in qlinks
            if (fin := extract_mentioned_subquests((lk,), QUEST_STATE_FINISHED, vsubs))
        }
        if fin_cands:
            cands = {earliest(fin_cands)}
    return (
        min((sub_tier[s], sub_order[s], s) for s in cands)
        if cands
        else (3, _MISSING_SORT_INT, _MISSING_SORT_INT)
    )


def _append_unique_links(
    dst: list[dm.RawQuestTalkLink], src: Sequence[dm.RawQuestTalkLink]
) -> None:
    seen = set(dst)
    for lk in src:
        if lk not in seen:
            seen.add(lk)
            dst.append(lk)


def _merge_quest_maps(
    target: CanonicalConversation,
    donor: CanonicalConversation,
    *,
    only_qid: int | None = None,
    skip_qid: int | None = None,
) -> None:
    for qid, links in donor.quest_links_by_quest.items():
        if (only_qid is None or qid == only_qid) and qid != skip_qid:
            _append_unique_links(target.quest_links_by_quest.setdefault(qid, []), links)
    for qid, subs in donor.finish_subs_by_quest.items():
        if (only_qid is None or qid == only_qid) and qid != skip_qid:
            target.finish_subs_by_quest.setdefault(qid, set()).update(subs)
    for qid, sid in donor.codex_sub_by_quest.items():
        if only_qid is None or qid == only_qid:
            target.codex_sub_by_quest.setdefault(qid, sid)
    for qid, cpos in donor.codex_pos_by_quest.items():
        if (only_qid is None or qid == only_qid) and (
            (prev := target.codex_pos_by_quest.get(qid)) is None or cpos < prev
        ):
            target.codex_pos_by_quest[qid] = cpos


def _backfill_quest_scalars(
    target: CanonicalConversation, donor: CanonicalConversation, *, copy_weak: bool = True
) -> None:
    if target.explicit_sub_id is None and donor.explicit_sub_id is not None:
        target.explicit_sub_id, target.is_post_subquest_hint = (
            donor.explicit_sub_id,
            donor.is_post_subquest_hint,
        )
    if copy_weak and target.weak_sub_id is None and donor.weak_sub_id is not None:
        target.weak_sub_id = donor.weak_sub_id
    if target.coop_sub_id is None and donor.coop_sub_id is not None:
        target.coop_sub_id = donor.coop_sub_id


def _merge_shared_conv_meta(target: CanonicalConversation, donor: CanonicalConversation) -> None:
    if donor.talk_id is not None or donor.alias_talk_ids:
        seen = set(target.alias_talk_ids) | (
            {target.talk_id} if target.talk_id is not None else set()
        )
        d_ids = (*((donor.talk_id,) if donor.talk_id is not None else ()), *donor.alias_talk_ids)
        if extra := [t for t in dict.fromkeys(d_ids) if t not in seen]:
            target.alias_talk_ids = (*target.alias_talk_ids, *extra)
    if donor.secondary_activity_ids:
        target.secondary_activity_ids = tuple(
            sorted({*target.secondary_activity_ids, *donor.secondary_activity_ids})
        )
    if donor.owner_next_talks:
        target.owner_next_talks = tuple(
            dict.fromkeys((*target.owner_next_talks, *donor.owner_next_talks))
        )
    if donor.metadata_speaker_pairs:
        target.metadata_speaker_pairs = tuple(
            sorted({*target.metadata_speaker_pairs, *donor.metadata_speaker_pairs})
        )


def _dedup_bucket(
    bucket: Sequence[tuple[int, CanonicalConversation]],
    quest_id: int | None,
    sub_tier: Mapping[int, int],
    sub_order: Mapping[int, int],
    ia_infos: Mapping[str, dm.RawInterActionInfo],
    *,
    for_baseline: bool,
    redacted: bool,
) -> list[int]:
    by_nodes: dict[frozenset[int], list[tuple[int, CanonicalConversation]]] = defaultdict(list)
    for entry in bucket:
        by_nodes[entry[1].nonempty_node_ids].append(entry)

    def has_sub(c: CanonicalConversation) -> bool:
        return bool(
            quest_id is not None
            and sub_order
            and _conv_quest_sub_rank(c, quest_id, sub_tier, sub_order)[0] < 3
        )

    def tie(e: tuple[int, CanonicalConversation]) -> tuple[int, str]:
        return (e[0], "") if redacted else (0, e[1].conv_key)

    def exact_key(
        item: tuple[int, CanonicalConversation],
    ) -> tuple[int, int, int, tuple[int, int, int], int, int, int, int, int, str]:
        _, c = item
        qr = (
            _conv_quest_sub_rank(c, quest_id, sub_tier, sub_order)
            if quest_id is not None and sub_order
            else (0, 0, 0)
        )
        return (
            _SOURCE_KIND_RANK[c.source_kind],
            0 if redacted else _TALK_LANE_RANK[c.talk_lane],
            0 if redacted else _ORIGIN_DEDUP_RANK.get(c.origin_kind, 7),
            qr,
            0 if (redacted or not c.owner_begin_conds) else 1,
            0 if (c.perform_cfg and c.perform_cfg in ia_infos) else 1,
            0 if c.perform_cfg else 1,
            c.talk_id if c.talk_id is not None else _MISSING_SORT_INT,
            *tie(item),
        )

    unique: list[tuple[int, CanonicalConversation]] = []
    for grp in by_nodes.values():
        if len(grp) == 1:
            unique.append(grp[0])
            continue
        ranked = sorted(grp, key=exact_key)
        win_pos, w = ranked[0]
        w_has_sub = has_sub(w)
        for _, lo in ranked[1:]:
            w.source_paths.extend(p for p in lo.source_paths if p not in w.source_paths)
            _merge_shared_conv_meta(w, lo)
            if w.default_init_dialog is None and lo.default_init_dialog is not None:
                w.default_init_dialog = lo.default_init_dialog
            w_ia, l_ia = (
                bool(w.perform_cfg and w.perform_cfg in ia_infos),
                bool(lo.perform_cfg and lo.perform_cfg in ia_infos),
            )
            if (not w_ia and l_ia) or (w.perform_cfg is None and lo.perform_cfg is not None):
                w.perform_cfg = lo.perform_cfg
            if not for_baseline:
                if quest_id is not None and not w_has_sub:
                    _backfill_quest_scalars(w, lo)
                _merge_quest_maps(w, lo, skip_qid=quest_id if w_has_sub else None)
                if not w_has_sub:
                    w_has_sub = has_sub(w)
        unique.append((win_pos, w))

    if len(unique) <= 1:
        return [pos for pos, _ in unique]
    unique.sort(key=lambda e: (-len(e[1].nonempty_node_ids), *tie(e)))
    kept, kept_by_node = list[tuple[int, CanonicalConversation]](), dict[int, list[int]]()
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
            supersets := [kept[i] for i in best_cands if nids < kept[i][1].nonempty_node_ids]
        ):
            _, sup = min(supersets, key=lambda e: (len(e[1].nonempty_node_ids), *tie(e)))
            _merge_shared_conv_meta(sup, conv)
            if (
                quest_id is not None
                and not for_baseline
                and sub_order
                and not has_sub(sup)
                and has_sub(conv)
            ):
                _backfill_quest_scalars(sup, conv, copy_weak=not redacted)
                _merge_quest_maps(sup, conv, only_qid=quest_id)
            continue
        new_idx = len(kept)
        kept.append(entry)
        for nid in nids:
            kept_by_node.setdefault(nid, []).append(new_idx)
    return [pos for pos, _ in kept]


def _deduplicate_collection_conversations(
    all_convs: Sequence[CanonicalConversation],
    raw: dm.RawDialogueSnapshot,
    valid_set: AbstractSet[int],
    *,
    for_baseline: bool,
    redacted: bool = False,
) -> tuple[list[CanonicalConversation], dict[str, CanonicalConversation]]:
    buckets: dict[tuple[str, bool], list[tuple[int, CanonicalConversation]]] = defaultdict(list)
    for pos, c in enumerate(all_convs):
        buckets[(c.owner_collection_id, c.source_kind == "reminder")].append((pos, c))
    sub_cache, surviving = dict[int, tuple[dict[int, int], dict[int, int]]](), set[int]()
    for (cid, _), bucket in buckets.items():
        if len(bucket) <= 1 or (redacted and cid in ("global_dialog", "reminder")):
            surviving.update(pos for pos, _ in bucket)
            continue
        qid = int(cid.split(":", 1)[1]) if cid.startswith("quest:") else None
        st, so = (
            sub_cache.setdefault(qid, _quest_subquest_tiers(raw, qid, valid_set))
            if qid is not None and not for_baseline
            else ({}, {})
        )
        surviving.update(
            _dedup_bucket(
                bucket,
                qid,
                st,
                so,
                raw.interaction_infos,
                for_baseline=for_baseline,
                redacted=redacted,
            )
        )
    ordered = [c for pos, c in enumerate(all_convs) if pos in surviving]
    return ordered, {c.conv_key: c for c in ordered}


def deduplicate_and_link_conversations(
    raw: dm.RawDialogueSnapshot,
    *,
    has_text_key: Callable[[str], bool] | None = None,
    valid_text_hashes: AbstractSet[int] | None = None,
    for_baseline: bool = False,
    indexes: LinkingIndexes | None = None,
) -> tuple[list[CanonicalConversation], dict[str, CanonicalConversation]]:
    valid_set = _materialize_valid_set(raw, has_text_key, valid_text_hashes)
    idx = indexes if indexes is not None else build_linking_indexes(raw)
    linked = _Linker(raw, valid_set, idx, for_baseline=for_baseline, red=None).run()
    return _deduplicate_collection_conversations(linked, raw, valid_set, for_baseline=for_baseline)


def _collect_redacted_npc_maps(
    raw: dm.RawDialogueSnapshot,
) -> tuple[dict[int, list[int]], dict[int, list[int]], dict[int, list[int]], dict[int, list[int]]]:
    talk_npcs, act_npcs, excel_t, excel_q = (
        defaultdict[int, list[int]](list),
        defaultdict[int, list[int]](list),
        defaultdict[int, list[int]](list),
        defaultdict[int, list[int]](list),
    )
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
            if kind == "act" and lk.target_id is not None:
                act_npcs[lk.target_id].extend(lk.npc_ids)
            elif (
                kind == "scn"
                and lk.target_id is not None
                and (aid := scenery_to_activity_id(lk.target_id, raw)) is not None
            ):
                act_npcs[aid].extend(lk.npc_ids)
            elif kind == "exc":
                excel_t[lk.talk_id].extend(lk.npc_ids)
                if lk.target_id in raw.quests and lk.load_type not in (
                    "TALK_ACTIVITY",
                    "TALK_STORYBOARD",
                ):
                    assert lk.target_id is not None
                    excel_q[lk.target_id].extend(lk.npc_ids)
    return talk_npcs, act_npcs, excel_t, excel_q


def analyze_redacted_beta_dialogue(
    raw: dm.RawDialogueSnapshot,
    *,
    valid_text_hashes: AbstractSet[int],
    beta_provenance: dm.BetaProvenance,
    valid_collections_with_lines: AbstractSet[str],
    normalizer: spk.SpeakerNormalizer | None = None,
    real_speaker_pairs_by_collection: Mapping[str, AbstractSet[tuple[str, str]]] | None = None,
    indexes: LinkingIndexes | None = None,
) -> RedactedBetaAnalysis:
    valid_set = valid_text_hashes - {0} if 0 in valid_text_hashes else valid_text_hashes
    idx = indexes if indexes is not None else build_linking_indexes(raw)
    full_bq = frozenset(
        q
        for q in beta_provenance.beta_only_quest_ids
        if f"quest:{q}" not in valid_collections_with_lines
    )
    has_bq, b_nids, b_rids = (
        bool(full_bq),
        beta_provenance.beta_only_node_ids,
        beta_provenance.beta_only_reminder_ids,
    )
    talk_npcs, act_npcs, excel_t, excel_q = _collect_redacted_npc_maps(raw)
    gd_nodes = {
        n.id: n
        for n in raw.global_dialog_nodes
        if n.content_hash is not None
        and n.content_hash not in valid_set
        and (n.id in b_nids or has_bq)
    }
    rem_by_id = {
        r.id: r
        for r in raw.reminders
        if r.content_hash is not None
        and r.content_hash not in valid_set
        and (r.id in b_rids or has_bq)
    }
    red = _RedState(b_nids, b_rids, full_bq, normalizer, talk_npcs, act_npcs, gd_nodes, rem_by_id)
    _Linker(raw, valid_set, idx, for_baseline=False, red=red).run()

    meta_spks: dict[str, frozenset[tuple[str, str]]] = {}
    if normalizer is not None:
        for cid, nids in red.nodes_by_coll.items():
            pfx, _, rest = cid.partition(":")
            if not nids or pfx not in ("quest", "anecdote", "activity_talk"):
                continue
            tid, is_mixed = int(rest), cid in valid_collections_with_lines
            npc_ids, pairs, talk_ids = list[int](), set[tuple[str, str]](), set[int]()
            if pfx == "quest":
                qb = raw.quest_binoutputs.get(tid)
                if not is_mixed:
                    talk_ids = set(red.quest_linked_tids.get(tid, ()))
                    if qb is not None:
                        talk_ids.update(qt.talk_id for qt in qb.talks)
                        npc_ids.extend(
                            (
                                *(n for qt in qb.talks for n in qt.npc_ids),
                                *qb.freestyle_npc_ids,
                                *(n for s in qb.subquests for n in s.exclusive_npc_ids),
                            )
                        )
                    npc_ids.extend(excel_q.get(tid, ()))
                    if (codex := raw.codex_quests.get(tid)) is not None:
                        for fl, pr in (
                            (codex.has_player, normalizer.player_pair),
                            (codex.has_mate, normalizer.mate_pair),
                        ):
                            if fl and any(pr):
                                pairs.add(pr)
                elif qb is not None and (talk_ids := set(red.quest_dropped_tids.get(tid, ()))):
                    npc_ids.extend(
                        n for qt in qb.talks if qt.talk_id in talk_ids for n in qt.npc_ids
                    )
            elif pfx == "anecdote":
                npc_ids.extend(red.withheld_anec_npcs.get(tid, ()))
                talk_ids = set(red.anec_dropped_tids.get(tid, ()))
            else:
                npc_ids.extend(act_npcs.get(tid, ()))
                talk_ids = set(red.act_redacted_tids.get(tid, ()))
            npc_ids.extend(n for t in talk_ids for n in excel_t.get(t, ()))
            pairs.update(_resolve_npc_pairs(npc_ids, raw.npcs, normalizer))
            if is_mixed and real_speaker_pairs_by_collection:
                pairs.difference_update(real_speaker_pairs_by_collection.get(cid, ()))
            if pairs:
                meta_spks[cid] = frozenset(pairs)

    deduped, _ = _deduplicate_collection_conversations(
        red.emitted, raw, valid_set, for_baseline=False, redacted=True
    )
    by_coll: dict[str, list[CanonicalConversation]] = defaultdict(list)
    for c in deduped:
        by_coll[c.owner_collection_id].append(c)
    return RedactedBetaAnalysis(
        {c: frozenset(n) for c, n in red.nodes_by_coll.items() if n},
        {c: tuple(cs) for c, cs in by_coll.items()},
        meta_spks,
        frozenset(red.withheld_anec_ids),
        frozenset(red.redacted_anec_ids),
        frozenset(red.redacted_act_ids),
        frozenset(red.bounded_colls),
        frozenset(red.talk_type_colls),
        red.has_unclaimed_gd,
        red.has_unclaimed_rem,
    )


def _fill_text_keys(
    dst: dict[int, str],
    items: Iterable[dm.RawDialogNode | dm.RawReminder],
    valid_set: AbstractSet[int],
    allowed_ids: AbstractSet[int] | None = None,
) -> None:
    for it in items:
        if (
            it.id not in dst
            and (allowed_ids is None or it.id in allowed_ids)
            and (ch := it.content_hash) is not None
            and (allowed_ids is not None or ch in valid_set)
        ):
            dst[it.id] = str(ch)


def build_dialogue_baseline_from_convs(
    raw: dm.RawDialogueSnapshot,
    all_convs: Sequence[CanonicalConversation],
    *,
    has_text_key: Callable[[str], bool] | None = None,
    valid_text_hashes: AbstractSet[int] | None = None,
) -> dm.DialogueBaselineSnapshot:
    valid_set = _materialize_valid_set(raw, has_text_key, valid_text_hashes)
    bounded, act_ids, dialog_tks, rem_tks = (
        set[str](),
        set[int](),
        dict[int, str](),
        dict[int, str](),
    )
    for c in all_convs:
        pfx, _, rest = c.owner_collection_id.partition(":")
        if pfx in ct.BOUNDED_COLLECTION_KINDS:
            bounded.add(c.owner_collection_id)
            if (
                pfx == "activity_talk"
                and ct.is_ascii_int(rest)
                and (aid := int(rest)) in raw.activities
            ):
                act_ids.add(aid)
        act_ids.update(aid for aid in c.secondary_activity_ids if aid in raw.activities)
        if c.source_kind == "reminder":
            _fill_text_keys(rem_tks, c.reminders, valid_set)
        else:
            _fill_text_keys(dialog_tks, c.nodes, valid_set, c.nonempty_node_ids)

    for qid, qb in raw.quest_binoutputs.items():
        if qid in raw.quests:
            _fill_text_keys(dialog_tks, qb.dialog_list, valid_set)
    _fill_text_keys(dialog_tks, raw.global_dialog_nodes, valid_set)
    _fill_text_keys(rem_tks, raw.reminders, valid_set)

    extra_lks = frozenset(
        (c.source_kind, nid)
        for c in all_convs
        for cov in (rem_tks.keys() if c.source_kind == "reminder" else dialog_tks.keys(),)
        if not (c.nonempty_node_ids <= cov)
        for nid in c.nonempty_node_ids - cov
    )
    codex_ch, _ = build_codex_chapter_maps(raw.quest_codex)
    ch_ids: set[int] = set()
    for q in raw.quests.values():
        if (ch := effective_quest_chapter_id(q, raw.chapters, codex_ch)) is not None:
            ch_ids.add(ch)
        if q.activity_id is not None and q.activity_id in raw.activities:
            act_ids.add(q.activity_id)
    for aq in raw.activity_quests:
        if aq.activity_id in raw.activities and any(qid in raw.quests for qid in aq.quest_ids):
            act_ids.add(aq.activity_id)
    return dm.DialogueBaselineSnapshot(
        raw.version,
        frozenset(bounded),
        extra_lks,
        dialog_tks,
        rem_tks,
        frozenset(ch_ids),
        frozenset(act_ids),
    )


def build_dialogue_baseline(
    raw: dm.RawDialogueSnapshot,
    *,
    has_text_key: Callable[[str], bool] | None = None,
    valid_text_hashes: AbstractSet[int] | None = None,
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
    exclude_beta_only: AbstractSet[K] | None = None,
) -> tuple[T, ...]:
    merged, seen = list(rel), {key_fn(x) for x in rel}
    for it in beta:
        if (k := key_fn(it)) not in seen:
            seen.add(k)
            merged.append(it)
            if beta_only is not None and (exclude_beta_only is None or k not in exclude_beta_only):
                beta_only.add(k)
    return tuple(merged)


def _talk_link_key(
    lk: dm.RawTalkLink,
) -> tuple[int, str | None, int | None, int | None, int | None]:
    return (lk.talk_id, lk.load_type, lk.target_id, lk.group_id, lk.config_id)


def _all_talk_ids(raw: dm.RawDialogueSnapshot) -> set[int]:
    return {
        *(t.talk_id for t in raw.ordinary_talks),
        *(t.talk_id for t in raw.coop_talks),
        *(lk.talk_id for qb in raw.quest_binoutputs.values() for lk in qb.talks),
    }


def _merge_talks(
    rel_talks: Sequence[dm.RawTalk],
    beta_talks: Sequence[dm.RawTalk],
    bo_tids: set[int],
    bo_nids: set[int],
    inact_tids: AbstractSet[int],
    inact_paths: AbstractSet[str],
) -> tuple[dm.RawTalk, ...]:
    merged, rel_tids, rel_by_ip = list(rel_talks), set[int](), dict[tuple[int, str], int]()
    for i, t in enumerate(merged):
        rel_tids.add(t.talk_id)
        rel_by_ip.setdefault((t.talk_id, t.source_path), i)
    for bt in beta_talks:
        if bt.source_path in inact_paths:
            continue
        if bt.talk_id not in rel_tids:
            if bt.talk_id not in inact_tids:
                merged.append(bt)
                bo_tids.add(bt.talk_id)
                bo_nids.update(n.id for n in bt.dialog_list)
            continue
        if (i := rel_by_ip.get((bt.talk_id, bt.source_path))) is None:
            continue
        ex = merged[i]
        if bt is not ex and bt.dialog_list is not ex.dialog_list:
            nn = _merge_unique(ex.dialog_list, bt.dialog_list, _GET_ID, beta_only=bo_nids)
            if len(nn) > len(ex.dialog_list):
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
        if (
            extra_grps
            or (bi.qbin_dialog_ids - ri.qbin_dialog_ids)
            or extra_cs
            or (bi.has_branch and not ri.has_branch)
        ):
            merged[cfg] = dm.RawInterActionInfo(
                (*ri.groups, *extra_grps),
                ri.has_branch or bi.has_branch,
                ri.qbin_dialog_ids | bi.qbin_dialog_ids,
                (*ri.cutscene_ids, *extra_cs),
            )
    return merged


def _merge_story_quest_data(
    rel_story: Mapping[int, dm.RawStoryQuestData], beta_story: Mapping[int, dm.RawStoryQuestData]
) -> dict[int, dm.RawStoryQuestData]:
    merged = dict(rel_story)
    for qid, bd in beta_story.items():
        if (rd := merged.get(qid)) is None:
            merged[qid] = bd
            continue
        fg_orders = {
            **rd.fg_sub_orders,
            **{
                k: v
                if k not in rd.fg_sub_orders
                else tuple(dict.fromkeys((*rd.fg_sub_orders[k], *v)))
                for k, v in bd.fg_sub_orders.items()
            },
        }
        merged[qid] = dm.RawStoryQuestData(
            fg_orders, tuple(dict.fromkeys((*rd.fg_pair_edges, *bd.fg_pair_edges)))
        )
    return merged


def merge_rel_and_beta_raw_dialogue(
    rel_raw: dm.RawDialogueSnapshot | None, beta_raw: dm.RawDialogueSnapshot
) -> dm.MergedBetaRawDialogue:
    if rel_raw is None:
        prov = dm.BetaProvenance(
            frozenset(beta_raw.quests),
            frozenset(_all_talk_ids(beta_raw)),
            frozenset(n.id for n in dm.iter_raw_dialog_nodes(beta_raw)),
            frozenset(beta_raw.anecdotes),
            frozenset(r.id for r in beta_raw.reminders),
        )
        return dm.MergedBetaRawDialogue(beta_raw, prov)

    rel_tids, bo_tids, bo_nids, bo_rems = _all_talk_ids(rel_raw), set[int](), set[int](), set[int]()
    inact = (rel_raw.inactive_talk_ids, rel_raw.inactive_talk_paths)
    merged_ord = _merge_talks(
        rel_raw.ordinary_talks, beta_raw.ordinary_talks, bo_tids, bo_nids, *inact
    )
    merged_coop = _merge_talks(rel_raw.coop_talks, beta_raw.coop_talks, bo_tids, bo_nids, *inact)

    merged_qbins = dict(rel_raw.quest_binoutputs)
    for qid, bqb in beta_raw.quest_binoutputs.items():
        if (rqb := merged_qbins.get(qid)) is None:
            merged_qbins[qid] = bqb
            bo_tids.update(qt.talk_id for qt in bqb.talks if qt.talk_id not in rel_tids)
            bo_nids.update(n.id for n in bqb.dialog_list)
        elif bqb is not rqb:
            nsubs = _merge_unique(rqb.subquests, bqb.subquests, operator.attrgetter("sub_id"))
            ntalks = _merge_unique(
                rqb.talks, bqb.talks, _GET_TALK_ID, beta_only=bo_tids, exclude_beta_only=rel_tids
            )
            nnodes = _merge_unique(rqb.dialog_list, bqb.dialog_list, _GET_ID, beta_only=bo_nids)
            nfs = _merge_unique(rqb.freestyle_npc_ids, bqb.freestyle_npc_ids, lambda x: x)
            if (len(nsubs), len(ntalks), len(nnodes), len(nfs)) != (
                len(rqb.subquests),
                len(rqb.talks),
                len(rqb.dialog_list),
                len(rqb.freestyle_npc_ids),
            ):
                merged_qbins[qid] = msgspec.structs.replace(
                    rqb, subquests=nsubs, talks=ntalks, dialog_list=nnodes, freestyle_npc_ids=nfs
                )

    rel_aq_pairs = {(e.activity_id, qid) for e in rel_raw.activity_quests for qid in e.quest_ids}
    merged_aq = list(rel_raw.activity_quests)
    for entry in beta_raw.activity_quests:
        if extra_qids := [
            q for q in dict.fromkeys(entry.quest_ids) if (entry.activity_id, q) not in rel_aq_pairs
        ]:
            rel_aq_pairs.update((entry.activity_id, q) for q in extra_qids)
            merged_aq.append(dm.RawActivityQuest(entry.activity_id, tuple(extra_qids)))

    fields: dict[str, object] = {
        "activity_quests": tuple(merged_aq),
        "ordinary_talks": merged_ord,
        "coop_talks": merged_coop,
        "quest_binoutputs": merged_qbins,
        "story_quest_data": _merge_story_quest_data(
            rel_raw.story_quest_data, beta_raw.story_quest_data
        ),
        "interaction_infos": _merge_interaction_infos(
            rel_raw.interaction_infos, beta_raw.interaction_infos
        ),
    }
    for f in dm.RawDialogueSnapshot.__struct_fields__:
        if f in fields:
            continue
        rv, bv = getattr(rel_raw, f), getattr(beta_raw, f)
        if isinstance(rv, dict) and f not in _SPECIAL_RAW_DICTS:
            fields[f] = {**bv, **rv}
        elif f.endswith("_group_links") or f == "talk_excel_links":
            fields[f] = _merge_unique(rv, bv, _talk_link_key)
    for attr, kfn, bo in (
        ("homeworld_events", operator.attrgetter("event_id"), None),
        ("reminders", _GET_ID, bo_rems),
        ("quest_codex", operator.attrgetter("quest_id"), None),
        ("global_dialog_nodes", _GET_ID, bo_nids),
    ):
        fields[attr] = _merge_unique(
            getattr(rel_raw, attr), getattr(beta_raw, attr), kfn, beta_only=bo
        )
    merged_raw = cast("Callable[..., dm.RawDialogueSnapshot]", dm.RawDialogueSnapshot)(
        version=beta_raw.version, **fields
    )
    prov = dm.BetaProvenance(
        frozenset(q for q in beta_raw.quests if q not in rel_raw.quests),
        frozenset(bo_tids),
        frozenset(bo_nids),
        frozenset(a for a in beta_raw.anecdotes if a not in rel_raw.anecdotes),
        frozenset(bo_rems),
    )
    return dm.MergedBetaRawDialogue(merged_raw, prov)
