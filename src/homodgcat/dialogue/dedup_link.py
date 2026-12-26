from __future__ import annotations

import itertools
import logging
import operator
import re
from collections import Counter, defaultdict, deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from functools import partial
from typing import Literal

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
    partition_dialog_components,
)

logger = logging.getLogger(__name__)

PAIMON_NPC_ID = 1005
WOLFY_NPC_ID = 9500

_QUEST_PERFORM_CFG_RE = re.compile(r"QuestDialogue/(?:AQ|LQ|EQ|WQ|IQ)/[^/]*_(\d+)/")
_QUEST_COND_ACTIVITY_CLIENT_COND = "QUEST_COND_ACTIVITY_CLIENT_COND"

type _TalkLane = Literal["standard", "free_group", "npc_other"]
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
    "npc": ("BinOutput/Talk/Npc/", "FREE"),
    "blossom": ("BinOutput/Talk/Blossom/", "BLOSSOM"),
    "scenery": ("BinOutput/Talk/Scenery/", "SCENERY"),
    "furniture": ("BinOutput/Talk/", "FURNITURE"),
}

_PRIO_QUEST_DIALOG = 1
_PRIO_QUEST_TALK = 2
_PRIO_GROUP = 3
_PRIO_FINISH_COND = 4
_PRIO_TALK_EXCEL = 5
_PRIO_CODEX_QUEST = 6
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


def scenery_to_activity_id(scenery_id: int, raw: dm.RawDialogueSnapshot) -> int | None:
    if (entry := raw.quest_primary_scenery.get(scenery_id)) is None:
        return None
    act_id = entry.activity_cond_id // 1000
    if act_id in raw.activities:
        return act_id
    for qid in entry.quest_ids:
        if (
            (quest := raw.quests.get(qid)) is not None
            and quest.activity_id is not None
            and quest.activity_id in raw.activities
        ):
            return quest.activity_id
    return None


def _talk_lane_of(source_path: str) -> _TalkLane:
    if source_path.startswith("BinOutput/Talk/FreeGroup/"):
        return "free_group"
    if source_path.startswith("BinOutput/Talk/NpcOther/"):
        return "npc_other"
    return "standard"


def _is_role_combat_link(link: dm.RawTalkLink) -> bool:
    return bool(link.perform_cfg and "RoleCombat" in link.perform_cfg) or any(
        "ROLE_COMBAT" in cond.type for cond in link.begin_conds
    )


def _is_gcg_link(link: dm.RawTalkLink) -> bool:
    return bool(link.perform_cfg and "GCG" in link.perform_cfg) or any(
        "GCG" in cond.type for cond in link.begin_conds
    )


def _compute_npc_group_mode_closures(
    npc_group_links: Sequence[dm.RawTalkLink],
    valid_npcs: AbstractSet[int],
) -> tuple[dict[int, set[int]], dict[int, set[int]]]:
    by_npc: dict[int, list[dm.RawTalkLink]] = defaultdict(list)
    for link in npc_group_links:
        if link.target_id is not None and link.target_id in valid_npcs:
            by_npc[link.target_id].append(link)

    rc_by_npc: dict[int, set[int]] = {}
    gcg_by_npc: dict[int, set[int]] = {}
    for npc_id, links in by_npc.items():
        group_talk_ids = {link.talk_id for link in links}
        rc_seeds = {link.talk_id for link in links if _is_role_combat_link(link)}
        gcg_seeds = {link.talk_id for link in links if _is_gcg_link(link)}
        if rc_seeds:
            undirected: dict[int, set[int]] = defaultdict(set)
            for link in links:
                for nxt in link.next_talks:
                    if nxt in group_talk_ids and nxt != link.talk_id:
                        undirected[link.talk_id].add(nxt)
                        undirected[nxt].add(link.talk_id)
            rc_visited = set(rc_seeds)
            rc_queue: deque[int] = deque(rc_seeds)
            while rc_queue:
                cur = rc_queue.popleft()
                for nb in undirected.get(cur, ()):
                    if nb not in rc_visited:
                        rc_visited.add(nb)
                        rc_queue.append(nb)
            rc_by_npc[npc_id] = rc_visited
        if gcg_seeds:
            directed: dict[int, set[int]] = defaultdict(set)
            for link in links:
                for nxt in link.next_talks:
                    if nxt in group_talk_ids and nxt != link.talk_id:
                        directed[link.talk_id].add(nxt)
            gcg_visited = set(gcg_seeds)
            gcg_queue: deque[int] = deque(gcg_seeds)
            while gcg_queue:
                cur = gcg_queue.popleft()
                for nb in directed.get(cur, ()):
                    if nb not in gcg_visited:
                        gcg_visited.add(nb)
                        gcg_queue.append(nb)
            gcg_by_npc[npc_id] = gcg_visited
    return rc_by_npc, gcg_by_npc


def _select_primary_npc_id(
    nodes: Sequence[dm.RawDialogNode],
    active_node_ids: AbstractSet[int] | None,
    npc_links: Mapping[int, dm.RawTalkLink],
    npcs: Mapping[int, dm.RawNpc],
) -> tuple[int, list[int]]:
    candidates = list(npc_links)
    non_paimon = [nid for nid in candidates if nid != PAIMON_NPC_ID]
    pool = non_paimon or candidates
    if len(pool) == 1:
        return pool[0], pool
    pool_str_to_id = {str(nid): nid for nid in pool}
    speak_counts: Counter[int] = Counter()
    for node in nodes:
        if active_node_ids is not None and node.id not in active_node_ids:
            continue
        if (
            node.talk_role_type == spk.TALK_ROLE_NPC
            and node.talk_role_id is not None
            and (matched_id := pool_str_to_id.get(node.talk_role_id.strip())) is not None
        ):
            speak_counts[matched_id] += 1

    def meta_pos(nid: int) -> int:
        meta_ids = [x for x in npc_links[nid].npc_ids if x != PAIMON_NPC_ID]
        try:
            return meta_ids.index(nid)
        except ValueError:
            return _MISSING_SORT_INT

    primary = min(
        pool,
        key=lambda nid: (
            -speak_counts.get(nid, 0),
            meta_pos(nid),
            0 if npcs[nid].is_daily else 1,
            nid,
        ),
    )
    return primary, pool


@dataclass(slots=True, frozen=True)
class _SignalRoute:
    collection_id: str
    quest_id: int | None = None
    activity_id: int | None = None
    origin_kind: ct.ConversationOriginKind | None = None
    explicit_sub_id: int | None = None
    is_post_subquest_hint: bool = False


def _extract_activity_client_cond_id(
    link: dm.RawTalkLink,
    valid_activities: AbstractSet[int],
) -> int | None:
    if (link.begin_cond_comb or "").strip() == "LOGIC_NOT":
        return None
    matched: list[int] = []
    for cond in link.begin_conds:
        if cond.type != _QUEST_COND_ACTIVITY_CLIENT_COND or not cond.param:
            continue
        raw_id = cond.param[0].strip()
        if ct.is_ascii_int(raw_id) and (act_id := int(raw_id)) in valid_activities:
            matched.append(act_id)
    return min(matched) if matched else None


def _extract_perform_cfg_quest_id(
    link: dm.RawTalkLink,
    valid_quests: AbstractSet[int],
) -> int | None:
    if link.perform_cfg and (match := _QUEST_PERFORM_CFG_RE.search(link.perform_cfg)) is not None:
        perf_qid = int(match.group(1))
        if perf_qid in valid_quests:
            return perf_qid
    return None


def _extract_state_equal_links(
    link: dm.RawTalkLink,
    subquest_to_quest: Mapping[int, int],
    valid_quests: AbstractSet[int],
) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    s2: list[tuple[int, int]] = []
    s3: list[tuple[int, int]] = []
    if (link.begin_cond_comb or "").strip() == "LOGIC_NOT":
        return s2, s3
    for cond in link.begin_conds:
        if cond.type != QUEST_COND_STATE_EQUAL or len(cond.param) < 2:
            continue
        raw_id = cond.param[0].strip()
        raw_state = cond.param[1].strip()
        if raw_state not in (QUEST_STATE_UNFINISHED, QUEST_STATE_FINISHED) or not ct.is_ascii_int(
            raw_id
        ):
            continue
        id0 = int(raw_id)
        qid = subquest_to_quest.get(id0, id0)
        if qid not in valid_quests:
            continue
        if raw_state == QUEST_STATE_UNFINISHED:
            s2.append((id0, qid))
        else:
            s3.append((id0, qid))
    return s2, s3


def _resolve_quest_or_activity_owner(
    qid: int,
    raw: dm.RawDialogueSnapshot,
    *,
    prefer_activity_for_eq: bool,
    prefer_activity_all: bool = False,
) -> tuple[str, int | None]:
    quest = raw.quests.get(qid)
    if (
        quest is not None
        and quest.activity_id is not None
        and quest.activity_id in raw.activities
        and (prefer_activity_all or (prefer_activity_for_eq and quest.quest_type == "EQ"))
    ):
        return f"activity_talk:{quest.activity_id}", quest.activity_id
    return f"quest:{qid}", None


def _extract_npc_quest_link(
    link: dm.RawTalkLink,
    subquest_to_quest: Mapping[int, int],
    valid_quests: AbstractSet[int],
) -> tuple[int, ct.ConversationOriginKind, int | None, bool] | None:
    s2, s3 = _extract_state_equal_links(link, subquest_to_quest, valid_quests)

    if s2:
        id0, qid = min(s2)
        explicit_sub = id0 if subquest_to_quest.get(id0) == qid else None
        return qid, "quest_optional", explicit_sub, False

    if (perf_qid := _extract_perform_cfg_quest_id(link, valid_quests)) is not None:
        return perf_qid, "quest_optional", None, False

    if s3:
        id0, qid = max(s3, key=lambda pair: (pair[1], pair[0]))
        explicit_sub = id0 if subquest_to_quest.get(id0) == qid else None
        return qid, "quest_followup", explicit_sub, explicit_sub is not None

    return None


def _route_npc_group_signal(
    link: dm.RawTalkLink,
    primary_npc: dm.RawNpc,
    pool: Sequence[int],
    raw: dm.RawDialogueSnapshot,
    subquest_to_quest: Mapping[int, int],
) -> _SignalRoute | None:
    valid_quests = raw.quests.keys()
    valid_activities = raw.activities.keys()
    if primary_npc.is_activity_daily_npc:
        if (act_id := _extract_activity_client_cond_id(link, valid_activities)) is not None:
            return _SignalRoute(collection_id=f"activity_talk:{act_id}", activity_id=act_id)
        perf_qid = _extract_perform_cfg_quest_id(link, valid_quests)
        s2, s3 = _extract_state_equal_links(link, subquest_to_quest, valid_quests)
        matched_qid: int | None = None
        explicit_sub: int | None = None
        is_post_hint = False
        if perf_qid is not None:
            matched_qid = perf_qid
        elif s2:
            id0, matched_qid = min(s2)
            explicit_sub = id0 if subquest_to_quest.get(id0) == matched_qid else None
        elif s3:
            id0, matched_qid = max(s3, key=lambda pair: (pair[1], pair[0]))
            explicit_sub = id0 if subquest_to_quest.get(id0) == matched_qid else None
            is_post_hint = explicit_sub is not None
        if matched_qid is not None:
            cid, act_id = _resolve_quest_or_activity_owner(
                matched_qid,
                raw,
                prefer_activity_for_eq=True,
                prefer_activity_all=True,
            )
            if act_id is not None:
                return _SignalRoute(collection_id=cid, activity_id=act_id)
            return _SignalRoute(
                collection_id=cid,
                quest_id=matched_qid,
                origin_kind="quest_optional",
                explicit_sub_id=explicit_sub,
                is_post_subquest_hint=is_post_hint,
            )
        return None

    if all(not raw.npcs[nid].is_daily for nid in pool):
        if (act_id := _extract_activity_client_cond_id(link, valid_activities)) is not None:
            return _SignalRoute(collection_id=f"activity_talk:{act_id}", activity_id=act_id)
        quest_match = _extract_npc_quest_link(link, subquest_to_quest, valid_quests)
        if quest_match is not None:
            target_qid, origin_kind, explicit_sub_id, is_post_hint = quest_match
            return _SignalRoute(
                collection_id=f"quest:{target_qid}",
                quest_id=target_qid,
                origin_kind=origin_kind,
                explicit_sub_id=explicit_sub_id,
                is_post_subquest_hint=is_post_hint,
            )
        return None

    if (perf_qid := _extract_perform_cfg_quest_id(link, valid_quests)) is not None:
        cid, act_id = _resolve_quest_or_activity_owner(perf_qid, raw, prefer_activity_for_eq=True)
        if act_id is not None:
            return _SignalRoute(collection_id=cid, activity_id=act_id)
        return _SignalRoute(
            collection_id=cid,
            quest_id=perf_qid,
            origin_kind="quest_optional",
        )
    if primary_npc.invisiable:
        if (act_id := _extract_activity_client_cond_id(link, valid_activities)) is not None:
            return _SignalRoute(collection_id=f"activity_talk:{act_id}", activity_id=act_id)
        s2, _ = _extract_state_equal_links(link, subquest_to_quest, valid_quests)
        if s2:
            id0, target_qid = min(s2)
            explicit_sub_id = id0 if subquest_to_quest.get(id0) == target_qid else None
            return _SignalRoute(
                collection_id=f"quest:{target_qid}",
                quest_id=target_qid,
                origin_kind="quest_optional",
                explicit_sub_id=explicit_sub_id,
            )
    return None


def _route_gadget_group_signal(
    link: dm.RawTalkLink,
    raw: dm.RawDialogueSnapshot,
    subquest_to_quest: Mapping[int, int],
) -> _SignalRoute | None:
    if (act_id := _extract_activity_client_cond_id(link, raw.activities.keys())) is not None:
        return _SignalRoute(collection_id=f"activity_talk:{act_id}", activity_id=act_id)
    if (perf_qid := _extract_perform_cfg_quest_id(link, raw.quests.keys())) is not None:
        cid, act_id = _resolve_quest_or_activity_owner(perf_qid, raw, prefer_activity_for_eq=True)
        if act_id is not None:
            return _SignalRoute(collection_id=cid, activity_id=act_id)
        return _SignalRoute(
            collection_id=cid,
            quest_id=perf_qid,
            origin_kind="quest_optional",
        )
    s2, _ = _extract_state_equal_links(link, subquest_to_quest, raw.quests.keys())
    if s2:
        id0, target_qid = min(s2)
        explicit_sub_id = id0 if subquest_to_quest.get(id0) == target_qid else None
        return _SignalRoute(
            collection_id=f"quest:{target_qid}",
            quest_id=target_qid,
            origin_kind="quest_optional",
            explicit_sub_id=explicit_sub_id,
        )
    return None


def _build_subquest_to_quest(raw: dm.RawDialogueSnapshot) -> dict[int, int]:
    sub_to_quest: dict[int, int] = {}
    for quest_id in sorted(raw.quest_binoutputs):
        if quest_id not in raw.quests:
            continue
        for sub in raw.quest_binoutputs[quest_id].subquests:
            sub_to_quest.setdefault(sub.sub_id, quest_id)
    return sub_to_quest


def _build_codex_sound_to_quests(raw: dm.RawDialogueSnapshot) -> dict[int, set[int]]:
    sound_to_quests: dict[int, set[int]] = defaultdict(set)
    for quest_id, codex_quest in raw.codex_quests.items():
        if quest_id not in raw.quests:
            continue
        for codex_sub in codex_quest.subquests:
            for item in codex_sub.items:
                for dlg in item.dialogs:
                    if not dlg.is_reminder:
                        sound_to_quests[dlg.sound_id].add(quest_id)
    return sound_to_quests


def _build_free_group_indexes(
    raw: dm.RawDialogueSnapshot,
) -> tuple[
    dict[int, set[int]],
    dict[int, set[int]],
    dict[int, set[int]],
    dict[int, set[int]],
]:
    quest_sub_ids_by_quest: dict[int, set[int]] = {}
    quest_talks_to_quests: dict[int, set[int]] = defaultdict(set)
    for quest_id, qbin in raw.quest_binoutputs.items():
        if quest_id not in raw.quests:
            continue
        quest_sub_ids_by_quest[quest_id] = {sub.sub_id for sub in qbin.subquests}
        for qtalk in qbin.talks:
            quest_talks_to_quests[qtalk.talk_id].add(quest_id)
    activity_group_to_acts: dict[int, set[int]] = defaultdict(set)
    for talk_link in raw.activity_group_links:
        if talk_link.target_id is not None and talk_link.target_id in raw.activities:
            activity_group_to_acts[talk_link.talk_id].add(talk_link.target_id)
    npc_visible_by_talk: dict[int, set[int]] = defaultdict(set)
    for talk_link in raw.npc_group_links:
        nid = talk_link.target_id
        if (
            nid is not None
            and nid != PAIMON_NPC_ID
            and (npc := raw.npcs.get(nid)) is not None
            and not npc.invisiable
        ):
            npc_visible_by_talk[talk_link.talk_id].add(nid)
    for talk_link in raw.talk_excel_links:
        if talk_link.target_id is not None or talk_link.load_type in (
            "TALK_ACTIVITY",
            "TALK_STORYBOARD",
        ):
            continue
        for nid in talk_link.npc_ids:
            if (
                nid != PAIMON_NPC_ID
                and (npc := raw.npcs.get(nid)) is not None
                and not npc.invisiable
            ):
                npc_visible_by_talk[talk_link.talk_id].add(nid)
    return (
        quest_sub_ids_by_quest,
        quest_talks_to_quests,
        activity_group_to_acts,
        npc_visible_by_talk,
    )


def _infer_free_group_sub_id(
    node_ids: AbstractSet[int],
    valid_sub_ids: AbstractSet[int],
) -> int | None:
    if not node_ids or not valid_sub_ids:
        return None
    sub_cands = {nid // 100 for nid in node_ids}
    if len(sub_cands) == 1:
        cand = next(iter(sub_cands))
        if cand in valid_sub_ids:
            return cand
    return None


def _resolve_cutscene_quest(
    talk_id: int | None,
    node_ids: AbstractSet[int],
    raw: dm.RawDialogueSnapshot,
    *,
    codex_sound_to_quests: Mapping[int, AbstractSet[int]],
    quest_node_to_quests: Mapping[int, AbstractSet[int]],
    subquest_to_quest: Mapping[int, int],
) -> tuple[int | None, int | None]:
    if node_ids:
        codex_qs = {qid for nid in node_ids for qid in codex_sound_to_quests.get(nid, ())}
        if len(codex_qs) == 1:
            return next(iter(codex_qs)), None
        overlap_qs = {qid for nid in node_ids for qid in quest_node_to_quests.get(nid, ())}
        if len(overlap_qs) == 1:
            return next(iter(overlap_qs)), None
    if talk_id is not None:
        if (qid := subquest_to_quest.get(talk_id)) is not None:
            return qid, talk_id
        if (qid := subquest_to_quest.get(talk_id // 100)) is not None:
            return qid, talk_id // 100
        if node_ids:
            for cand_q in (talk_id, talk_id // 100, talk_id // 10000):
                if cand_q in raw.quests:
                    prefix = str(cand_q)
                    if all(str(nid).startswith(prefix) for nid in node_ids):
                        return cand_q, None
    return None, None


def _resolve_free_group_owner(
    talk_id: int | None,
    node_ids: AbstractSet[int],
    raw: dm.RawDialogueSnapshot,
    *,
    subquest_to_quest: Mapping[int, int],
    quest_sub_ids_by_quest: Mapping[int, AbstractSet[int]],
    codex_sound_to_quests: Mapping[int, AbstractSet[int]],
    quest_talks_to_quests: Mapping[int, AbstractSet[int]],
    activity_group_to_acts: Mapping[int, AbstractSet[int]],
    npc_visible_by_talk: Mapping[int, AbstractSet[int]],
) -> tuple[str | None, int | None, int | None, int | None]:
    if talk_id is None or talk_id < 1000:
        return None, None, None, None
    if (qid := subquest_to_quest.get(talk_id)) is not None:
        return (
            f"quest:{qid}",
            qid,
            None,
            _infer_free_group_sub_id(node_ids, quest_sub_ids_by_quest.get(qid, frozenset())),
        )
    if node_ids:
        codex_qs = {cqid for nid in node_ids for cqid in codex_sound_to_quests.get(nid, ())}
        if len(codex_qs) == 1:
            qid = next(iter(codex_qs))
            return (
                f"quest:{qid}",
                qid,
                None,
                _infer_free_group_sub_id(node_ids, quest_sub_ids_by_quest.get(qid, frozenset())),
            )
    if len(qt_qs := quest_talks_to_quests.get(talk_id, ())) == 1:
        qid = next(iter(qt_qs))
        return (
            f"quest:{qid}",
            qid,
            None,
            _infer_free_group_sub_id(node_ids, quest_sub_ids_by_quest.get(qid, frozenset())),
        )
    if len(ag_acts := activity_group_to_acts.get(talk_id, ())) == 1:
        act_id = next(iter(ag_acts))
        return f"activity_talk:{act_id}", None, act_id, None
    if len(npc_cands := npc_visible_by_talk.get(talk_id, ())) == 1:
        npc_id = next(iter(npc_cands))
        cid = f"homeworld:{npc_id}" if npc_id in raw.homeworld_npcs else f"npc:{npc_id}"
        return cid, None, None, None
    if node_ids:
        for cand_q in (talk_id, talk_id // 100, talk_id // 1000):
            if cand_q >= 100 and cand_q in raw.quests:
                q_str = str(cand_q)
                min_len = len(q_str) + 2
                if all(
                    (ns := str(nid)).startswith(q_str) and len(ns) >= min_len for nid in node_ids
                ):
                    return (
                        f"quest:{cand_q}",
                        cand_q,
                        None,
                        _infer_free_group_sub_id(
                            node_ids, quest_sub_ids_by_quest.get(cand_q, frozenset())
                        ),
                    )
        matched_qs: set[int] = set()
        all_ok = True
        for nid in node_ids:
            ns = str(nid)
            if len(ns) == 9 and (q5 := int(ns[:5])) in raw.quests:
                matched_qs.add(q5)
            elif len(ns) == 8 and (q4 := int(ns[:4])) in raw.quests:
                matched_qs.add(q4)
            else:
                all_ok = False
                break
        if all_ok and len(matched_qs) == 1:
            qid = next(iter(matched_qs))
            return (
                f"quest:{qid}",
                qid,
                None,
                _infer_free_group_sub_id(node_ids, quest_sub_ids_by_quest.get(qid, frozenset())),
            )
    return None, None, None, None


def _is_cutscene_talk(source_paths: Sequence[str]) -> bool:
    return any(path.startswith("BinOutput/Talk/Cutscene/") for path in source_paths)


def _is_gadget_talk(source_paths: Sequence[str], talk_type: str | None) -> bool:
    return talk_type == "GADGET" or any(
        path.startswith("BinOutput/Talk/Gadget/") for path in source_paths
    )


def _build_homeworld_event_suites(raw: dm.RawDialogueSnapshot) -> dict[int, int]:
    suite_by_talk: dict[int, int] = {}
    for event in raw.homeworld_events:
        if event.talk_id is not None and event.furniture_suit_id > 0:
            suite_by_talk.setdefault(event.talk_id, event.furniture_suit_id)
    return suite_by_talk


def _route_npc_entity_collection(
    npc_id: int,
    raw: dm.RawDialogueSnapshot,
) -> tuple[str, int | None]:
    if npc_id in raw.homeworld_npcs:
        return f"homeworld:{npc_id}", None
    npc = raw.npcs[npc_id]
    if npc.invisiable:
        return "talk_type:FREE", npc_id
    return f"npc:{npc_id}", None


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
    talk_id: int | None
    talk_type: str | None
    source_paths: list[str]
    nodes: tuple[dm.RawDialogNode, ...]
    nonempty_node_ids: frozenset[int]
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


def _build_codex_block_subquest_context(
    raw: dm.RawDialogueSnapshot,
    quest_id: int,
) -> tuple[
    dict[int, int],
    dict[int, int],
    dict[int, set[int]],
    dict[int, set[int]],
]:
    qbin = raw.quest_binoutputs.get(quest_id)
    if qbin is None:
        return {}, {}, {}, {}
    sub_order_map: dict[int, int] = {}
    desc_to_subs: dict[int, list[int]] = defaultdict(list)
    finish_talk_to_subs: dict[int, set[int]] = defaultdict(set)
    for sub in qbin.subquests:
        if sub.sub_id in sub_order_map:
            continue
        sub_order_map[sub.sub_id] = sub.order
        if sub.desc_hash is not None:
            desc_to_subs[sub.desc_hash].append(sub.sub_id)
        for fc in sub.finish_conds:
            if fc.type == QUEST_CONTENT_COMPLETE_TALK and fc.param:
                finish_talk_to_subs[fc.param[0]].add(sub.sub_id)
    unique_sub_by_desc = {
        desc_hash: sub_ids[0] for desc_hash, sub_ids in desc_to_subs.items() if len(sub_ids) == 1
    }
    valid_subs = set(sub_order_map)
    talk_active_bc: dict[int, set[int]] = defaultdict(set)
    for qt in qbin.talks:
        if (qt.begin_cond_comb or "").strip() == "LOGIC_NOT":
            continue
        for cond in qt.begin_conds:
            if (
                cond.type == QUEST_COND_STATE_EQUAL
                and len(cond.param) >= 2
                and cond.param[1].strip() == QUEST_STATE_UNFINISHED
                and ct.is_ascii_int(raw_sub := cond.param[0].strip())
                and (sub_id := int(raw_sub)) in valid_subs
            ):
                talk_active_bc[qt.talk_id].add(sub_id)
    return sub_order_map, unique_sub_by_desc, finish_talk_to_subs, talk_active_bc


def resolve_codex_block_subquests(
    raw: dm.RawDialogueSnapshot,
    quest_id: int,
    block_standard_talk_ids: Sequence[Sequence[int]],
) -> list[int | None]:
    codex_quest = raw.codex_quests.get(quest_id)
    if codex_quest is None:
        return []
    sub_order_map, unique_sub_by_desc, finish_talk_to_subs, talk_active_bc = (
        _build_codex_block_subquest_context(raw, quest_id)
    )
    valid_subs = set(sub_order_map)
    exact_subs: list[int | None] = [
        (unique_sub_by_desc.get(codex_sub.title_hash) if codex_sub.title_hash is not None else None)
        for codex_sub in codex_quest.subquests
    ]
    used_exact = {sid for sid in exact_subs if sid is not None}
    closed_subs: set[int] = set()
    prev_open: int | None = None
    resolved: list[int | None] = []
    for bi, exact_sub in enumerate(exact_subs):
        msub = exact_sub
        if msub is None and bi < len(block_standard_talk_ids) and block_standard_talk_ids[bi]:
            cand_subs: Counter[int] = Counter()
            for tid in block_standard_talk_ids[bi]:
                if fsubs := finish_talk_to_subs.get(tid):
                    for fs in fsubs:
                        if fs in valid_subs and fs not in closed_subs and fs not in used_exact:
                            cand_subs[fs] += 2
                elif asubs := talk_active_bc.get(tid):
                    for asub in asubs:
                        if (
                            asub in valid_subs
                            and asub not in closed_subs
                            and asub not in used_exact
                        ):
                            cand_subs[asub] += 1
            if cand_subs:
                msub = min(cand_subs, key=lambda sid: (-cand_subs[sid], sub_order_map[sid], sid))
        if msub is None:
            msub = (
                prev_open
                if prev_open is not None
                else next((sid for sid in exact_subs[bi + 1 :] if sid is not None), None)
            )
        if prev_open is not None and msub != prev_open:
            closed_subs.add(prev_open)
        prev_open = msub
        resolved.append(msub)
    return resolved


def resolve_codex_block_subquests_map(
    raw: dm.RawDialogueSnapshot,
) -> dict[int, list[int | None]]:
    if not raw.codex_quests:
        return {}
    node_to_std_tids: dict[int, list[int]] = defaultdict(list)
    for talk in raw.ordinary_talks:
        if _talk_lane_of(talk.source_path) != "standard":
            continue
        for node in talk.dialog_list:
            node_to_std_tids[node.id].append(talk.talk_id)
    for talk in raw.coop_talks:
        for node in talk.dialog_list:
            node_to_std_tids[node.id].append(talk.talk_id)
    result: dict[int, list[int | None]] = {}
    for quest_id in sorted(raw.codex_quests):
        if quest_id not in raw.quests:
            continue
        codex_quest = raw.codex_quests[quest_id]
        qbin = raw.quest_binoutputs.get(quest_id)
        quest_tids: set[int] = set()
        if qbin is not None:
            for qt in qbin.talks:
                quest_tids.add(qt.talk_id)
            for sub in qbin.subquests:
                for fc in sub.finish_conds:
                    if fc.type == QUEST_CONTENT_COMPLETE_TALK and fc.param:
                        quest_tids.add(fc.param[0])
        block_tids: list[list[int]] = []
        for codex_sub in codex_quest.subquests:
            hits: list[int] = []
            for item in codex_sub.items:
                for dlg in item.dialogs:
                    if dlg.is_reminder:
                        continue
                    if matched_tids := node_to_std_tids.get(dlg.sound_id):
                        q_matched = [tid for tid in matched_tids if tid in quest_tids]
                        hits.extend(q_matched or matched_tids)
            block_tids.append(hits)
        result[quest_id] = resolve_codex_block_subquests(raw, quest_id, block_tids)
    return result


def _apply_codex_links(
    raw: dm.RawDialogueSnapshot,
    conv_by_key: dict[str, CanonicalConversation],
    is_valid: Callable[[int | None], bool],
    *,
    for_baseline: bool,
    valid_set: AbstractSet[int] | None = None,
) -> None:
    if not raw.codex_quests:
        return
    codex_sound_ids: set[int] = set()
    codex_rem_ids: set[int] = set()
    add_sound = codex_sound_ids.add
    add_rem = codex_rem_ids.add
    for quest_id, codex_quest in raw.codex_quests.items():
        if quest_id not in raw.quests:
            continue
        for codex_sub in codex_quest.subquests:
            for item in codex_sub.items:
                for dlg in item.dialogs:
                    if dlg.is_reminder:
                        add_rem(dlg.sound_id)
                    else:
                        add_sound(dlg.sound_id)
    convs_by_node_id: dict[int, list[CanonicalConversation]] = defaultdict(list)
    if codex_sound_ids:
        is_disjoint = codex_sound_ids.isdisjoint
        for conv in conv_by_key.values():
            if (
                conv.source_kind == "quest_dialog"
                or (
                    conv.source_kind == "talk"
                    and (
                        conv.talk_lane == "standard"
                        or (
                            conv.talk_lane == "free_group"
                            and conv.talk_id is not None
                            and conv.talk_id >= 1000
                        )
                    )
                )
            ) and not is_disjoint(conv.nonempty_node_ids):
                for node_id in conv.nonempty_node_ids & codex_sound_ids:
                    convs_by_node_id[node_id].append(conv)
    gd_by_id = (
        (
            {
                node.id: node
                for node in raw.global_dialog_nodes
                if node.id in codex_sound_ids and node.content_hash in valid_set
            }
            if valid_set is not None
            else {
                node.id: node
                for node in raw.global_dialog_nodes
                if node.id in codex_sound_ids and is_valid(node.content_hash)
            }
        )
        if codex_sound_ids
        else {}
    )
    rem_by_id = (
        (
            {
                rem.id: rem
                for rem in raw.reminders
                if rem.id in codex_rem_ids and rem.content_hash in valid_set
            }
            if valid_set is not None
            else {
                rem.id: rem
                for rem in raw.reminders
                if rem.id in codex_rem_ids and is_valid(rem.content_hash)
            }
        )
        if codex_rem_ids
        else {}
    )
    claimed_gd: set[int] = set()
    claimed_rem: set[int] = set()

    for quest_id in sorted(raw.codex_quests):
        if quest_id not in raw.quests:
            continue
        codex_quest = raw.codex_quests[quest_id]
        block_hits: list[list[CanonicalConversation]] = []
        block_std_tids: list[list[int]] = []
        block_gd_items: list[list[tuple[int, int, tuple[int, ...], list[int]]]] = []
        block_rem_items: list[list[tuple[int, int, tuple[int, ...], list[int]]]] = []

        for sub_idx, codex_sub in enumerate(codex_quest.subquests):
            hits: list[CanonicalConversation] = []
            std_tids: list[int] = []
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
                                unlinked,
                                key=lambda c: (
                                    _TALK_LANE_RANK[c.talk_lane],
                                    -len(c.nonempty_node_ids),
                                    c.conv_key,
                                ),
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
                                hits.append(conv)
                                if (
                                    conv.source_kind == "talk"
                                    and conv.talk_lane == "standard"
                                    and conv.talk_id is not None
                                ):
                                    std_tids.append(conv.talk_id)
                    elif dlg.sound_id in gd_by_id and dlg.sound_id not in claimed_gd:
                        item_gd.append(dlg.sound_id)
                if item_gd:
                    gd_items.append((item_order, item.item_id, item.next_item_ids, item_gd))
                if item_rem:
                    rem_items.append((item_order, item.item_id, item.next_item_ids, item_rem))
            block_hits.append(hits)
            block_std_tids.append(std_tids)
            block_gd_items.append(gd_items)
            block_rem_items.append(rem_items)

        codex_block_subs = (
            resolve_codex_block_subquests(raw, quest_id, block_std_tids)
            if not for_baseline
            else [None] * len(codex_quest.subquests)
        )

        for sub_idx, (hits, gd_items, rem_items) in enumerate(
            zip(block_hits, block_gd_items, block_rem_items, strict=True)
        ):
            matched_sub_id = codex_block_subs[sub_idx]
            if not for_baseline and matched_sub_id is not None:
                for conv in hits:
                    conv.codex_sub_by_quest.setdefault(quest_id, matched_sub_id)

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


def _finalize_p12_links(all_convs: Sequence[CanonicalConversation]) -> None:
    for conv in all_convs:
        if conv.owner_collection_id or not conv.links:
            continue

        active = (
            [ref for ref in conv.links if ref.priority <= _PRIO_GROUP]
            or [ref for ref in conv.links if ref.priority == _PRIO_FINISH_COND]
            or [ref for ref in conv.links if ref.priority == _PRIO_TALK_EXCEL]
            or conv.links
        )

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
            merged_conds = winner.begin_conds or loser.begin_conds
            merged_comb = (
                winner.begin_cond_comb
                if winner.begin_conds
                else (loser.begin_cond_comb if loser.begin_conds else winner.begin_cond_comb)
            )
            merged_next = winner.next_talks or loser.next_talks
            merged_perf = winner.perform_cfg or loser.perform_cfg
            best[target_key] = _LinkRef(
                winner.priority,
                winner.link_source,
                winner.target_kind,
                winner.target_id,
                merged_init,
                merged_conds,
                merged_comb,
                merged_next,
                merged_perf,
            )

        deduped = sorted(
            best.values(),
            key=lambda ref: (_TARGET_RANK[ref.target_kind], ref.priority, ref.target_id),
        )
        winner = deduped[0]
        if winner.target_kind == "quest":
            conv.owner_collection_id = f"quest:{winner.target_id}"
            secondary_acts = sorted(
                {ref.target_id for ref in conv.links if ref.target_kind == "activity"}
            )
            if secondary_acts:
                conv.secondary_activity_ids = tuple(secondary_acts)
        elif winner.target_kind == "activity":
            conv.owner_collection_id = f"activity_talk:{winner.target_id}"
        else:
            conv.owner_collection_id = f"anecdote:{winner.target_id}"
        conv.owner_link_source = winner.link_source
        conv.links = [winner]
        conv.default_init_dialog = winner.init_dialog
        conv.owner_begin_conds = winner.begin_conds
        conv.owner_begin_cond_comb = winner.begin_cond_comb
        conv.owner_next_talks = winner.next_talks
        conv.perform_cfg = winner.perform_cfg
        conv.unassociated_collection_id = ""


def _apply_talk_link_meta(conv: CanonicalConversation, talk_link: dm.RawTalkLink) -> None:
    conv.default_init_dialog = talk_link.init_dialog
    conv.owner_begin_conds = talk_link.begin_conds
    conv.owner_begin_cond_comb = talk_link.begin_cond_comb
    conv.owner_next_talks = talk_link.next_talks
    conv.perform_cfg = talk_link.perform_cfg


def _quest_subquest_tiers(
    raw: dm.RawDialogueSnapshot,
    quest_id: int,
    *,
    is_valid: Callable[[int | None], bool],
) -> tuple[dict[int, int], dict[int, int]]:
    qbin = raw.quest_binoutputs.get(quest_id)
    if qbin is None:
        return {}, {}
    sub_tier: dict[int, int] = {}
    sub_order: dict[int, int] = {}
    for sub in qbin.subquests:
        if sub.sub_id in sub_order:
            continue
        sub_order[sub.sub_id] = sub.order
        if sub.show_type == QUEST_SHOW_HIDDEN:
            sub_tier[sub.sub_id] = 2
        elif is_valid(sub.desc_hash) or is_valid(sub.step_desc_hash):
            sub_tier[sub.sub_id] = 0
        else:
            sub_tier[sub.sub_id] = 1
    return sub_tier, sub_order


def _quest_links_mentioned_subs(
    links: Sequence[dm.RawQuestTalkLink],
    state: str,
    valid_subs: AbstractSet[int],
) -> set[int]:
    matched: set[int] = set()
    for link in links:
        if (link.begin_cond_comb or "").strip() == "LOGIC_NOT":
            continue
        for cond in link.begin_conds:
            if cond.type != QUEST_COND_STATE_EQUAL or len(cond.param) < 2:
                continue
            if cond.param[1].strip() != state:
                continue
            raw_sub = cond.param[0].strip()
            if ct.is_ascii_int(raw_sub) and (sub_id := int(raw_sub)) in valid_subs:
                matched.add(sub_id)
    return matched


def _quest_sub_rank_for(
    sub_tier: Mapping[int, int],
    sub_order: Mapping[int, int],
    *,
    explicit_sub_id: int | None,
    finish_subs: AbstractSet[int],
    coop_sub_id: int | None,
    quest_links: Sequence[dm.RawQuestTalkLink],
    codex_sub_id: int | None,
) -> tuple[int, int, int]:
    valid_subs = sub_order.keys()

    def pick_earliest_sub(sub_ids: AbstractSet[int]) -> int:
        return min(sub_ids, key=lambda sid: (sub_tier[sid], sub_order[sid], sid))

    def pick_latest_sub(sub_ids: AbstractSet[int]) -> int:
        return min(sub_ids, key=lambda sid: (-sub_order[sid], sub_tier[sid], sid))

    candidates: AbstractSet[int] = frozenset()
    if codex_sub_id is not None and codex_sub_id in valid_subs:
        candidates = {codex_sub_id}
    elif explicit_sub_id is not None and explicit_sub_id in valid_subs:
        candidates = {explicit_sub_id}
    elif valid_finish := {sub_id for sub_id in finish_subs if sub_id in valid_subs}:
        candidates = valid_finish
    elif coop_sub_id is not None and coop_sub_id in valid_subs:
        candidates = {coop_sub_id}
    elif unfinished := _quest_links_mentioned_subs(quest_links, QUEST_STATE_UNFINISHED, valid_subs):
        candidates = unfinished
    elif finished_cands := {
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
        for link in quest_links
        if (finished := _quest_links_mentioned_subs((link,), QUEST_STATE_FINISHED, valid_subs))
    }:
        candidates = {pick_earliest_sub(finished_cands)}
    if not candidates:
        return (3, _MISSING_SORT_INT, _MISSING_SORT_INT)
    return min((sub_tier[sub_id], sub_order[sub_id], sub_id) for sub_id in candidates)


def _merge_alias_talk_ids(
    winner_talk_id: int | None,
    winner_aliases: tuple[int, ...],
    loser_talk_id: int | None,
    loser_aliases: tuple[int, ...],
) -> tuple[int, ...]:
    if loser_talk_id is None and not loser_aliases:
        return winner_aliases
    aliases = list(winner_aliases)
    seen = set(aliases)
    if winner_talk_id is not None:
        seen.add(winner_talk_id)
    for tid in (*((loser_talk_id,) if loser_talk_id is not None else ()), *loser_aliases):
        if tid not in seen:
            seen.add(tid)
            aliases.append(tid)
    return tuple(aliases)


def _conv_quest_sub_rank(
    conv: CanonicalConversation,
    quest_id: int,
    sub_tier: Mapping[int, int],
    sub_order: Mapping[int, int],
) -> tuple[int, int, int]:
    return _quest_sub_rank_for(
        sub_tier,
        sub_order,
        explicit_sub_id=conv.explicit_sub_id,
        finish_subs=conv.finish_subs_by_quest.get(quest_id, frozenset()),
        coop_sub_id=conv.coop_sub_id,
        quest_links=conv.quest_links_by_quest.get(quest_id, ()),
        codex_sub_id=conv.codex_sub_by_quest.get(quest_id),
    )


def _backfill_quest_attribution(
    target: CanonicalConversation,
    donor: CanonicalConversation,
    quest_id: int,
) -> None:
    if target.explicit_sub_id is None and donor.explicit_sub_id is not None:
        target.explicit_sub_id = donor.explicit_sub_id
        target.is_post_subquest_hint = donor.is_post_subquest_hint
    if target.weak_sub_id is None and donor.weak_sub_id is not None:
        target.weak_sub_id = donor.weak_sub_id
    if target.coop_sub_id is None and donor.coop_sub_id is not None:
        target.coop_sub_id = donor.coop_sub_id
    if donor_subs := donor.finish_subs_by_quest.get(quest_id):
        target.finish_subs_by_quest.setdefault(quest_id, set()).update(donor_subs)
    if donor_links := donor.quest_links_by_quest.get(quest_id):
        dst_links = target.quest_links_by_quest.setdefault(quest_id, [])
        existing = set(dst_links)
        for link in donor_links:
            if link not in existing:
                existing.add(link)
                dst_links.append(link)
    if (codex_sub := donor.codex_sub_by_quest.get(quest_id)) is not None:
        target.codex_sub_by_quest.setdefault(quest_id, codex_sub)
    if (codex_pos := donor.codex_pos_by_quest.get(quest_id)) is not None:
        prev_pos = target.codex_pos_by_quest.get(quest_id)
        if prev_pos is None or codex_pos < prev_pos:
            target.codex_pos_by_quest[quest_id] = codex_pos


def _exact_conv_rank_key(
    conv: CanonicalConversation,
    *,
    quest_id: int | None,
    sub_tier: Mapping[int, int],
    sub_order: Mapping[int, int],
    ia_infos: Mapping[str, dm.RawInterActionInfo],
) -> tuple[int, int, int, tuple[int, int, int], int, int, int, int, str]:
    q_rank = (
        _conv_quest_sub_rank(conv, quest_id, sub_tier, sub_order)
        if quest_id is not None and sub_order
        else (0, 0, 0)
    )
    return (
        _SOURCE_KIND_RANK[conv.source_kind],
        _TALK_LANE_RANK[conv.talk_lane],
        _ORIGIN_DEDUP_RANK.get(conv.origin_kind, 7),
        q_rank,
        0 if not conv.owner_begin_conds else 1,
        0 if (conv.perform_cfg and conv.perform_cfg in ia_infos) else 1,
        0 if conv.perform_cfg else 1,
        conv.talk_id if conv.talk_id is not None else _MISSING_SORT_INT,
        conv.conv_key,
    )


def _exact_redacted_rank_key(
    item: tuple[int, RedactedTalkCandidate],
    *,
    quest_id: int | None,
    sub_tier: Mapping[int, int],
    sub_order: Mapping[int, int],
    ia_infos: Mapping[str, dm.RawInterActionInfo],
) -> tuple[int, tuple[int, int, int], int, int, int, int]:
    pos, cand = item
    q_rank = (
        _quest_sub_rank_for(
            sub_tier,
            sub_order,
            explicit_sub_id=cand.explicit_sub_id,
            finish_subs=frozenset(cand.finish_sub_ids),
            coop_sub_id=cand.coop_sub_id,
            quest_links=cand.quest_links,
            codex_sub_id=cand.codex_sub_id,
        )
        if quest_id is not None and sub_order
        else (0, 0, 0)
    )
    return (
        _SOURCE_KIND_RANK[cand.source_kind],
        q_rank,
        0 if (cand.perform_cfg and cand.perform_cfg in ia_infos) else 1,
        0 if cand.perform_cfg else 1,
        cand.talk_id if cand.talk_id is not None else _MISSING_SORT_INT,
        pos,
    )


def _merge_exact_conversation(
    winner: CanonicalConversation,
    loser: CanonicalConversation,
    *,
    owner_quest_id: int | None,
    winner_has_sub: bool,
    ia_infos: Mapping[str, dm.RawInterActionInfo],
    for_baseline: bool,
) -> None:
    for path in loser.source_paths:
        if path not in winner.source_paths:
            winner.source_paths.append(path)
    winner.alias_talk_ids = _merge_alias_talk_ids(
        winner.talk_id, winner.alias_talk_ids, loser.talk_id, loser.alias_talk_ids
    )
    if loser.secondary_activity_ids:
        winner.secondary_activity_ids = tuple(
            sorted({*winner.secondary_activity_ids, *loser.secondary_activity_ids})
        )
    if loser.owner_next_talks:
        winner.owner_next_talks = tuple(
            dict.fromkeys((*winner.owner_next_talks, *loser.owner_next_talks))
        )
    if winner.default_init_dialog is None and loser.default_init_dialog is not None:
        winner.default_init_dialog = loser.default_init_dialog
    winner_has_ia = bool(winner.perform_cfg and winner.perform_cfg in ia_infos)
    loser_has_ia = bool(loser.perform_cfg and loser.perform_cfg in ia_infos)
    if (not winner_has_ia and loser_has_ia) or (
        winner.perform_cfg is None and loser.perform_cfg is not None
    ):
        winner.perform_cfg = loser.perform_cfg
    if for_baseline:
        return
    if owner_quest_id is not None and not winner_has_sub:
        _backfill_quest_attribution(winner, loser, owner_quest_id)
    for qid, links in loser.quest_links_by_quest.items():
        if qid == owner_quest_id:
            continue
        dst_links = winner.quest_links_by_quest.setdefault(qid, [])
        existing = set(dst_links)
        for link in links:
            if link not in existing:
                existing.add(link)
                dst_links.append(link)
    for qid, subs in loser.finish_subs_by_quest.items():
        if qid == owner_quest_id:
            continue
        winner.finish_subs_by_quest.setdefault(qid, set()).update(subs)
    for qid, sub_id in loser.codex_sub_by_quest.items():
        winner.codex_sub_by_quest.setdefault(qid, sub_id)
    for qid, pos in loser.codex_pos_by_quest.items():
        prev_pos = winner.codex_pos_by_quest.get(qid)
        if prev_pos is None or pos < prev_pos:
            winner.codex_pos_by_quest[qid] = pos


def _deduplicate_collection_conversations(
    all_convs: list[CanonicalConversation],
    raw: dm.RawDialogueSnapshot,
    *,
    is_valid: Callable[[int | None], bool],
    for_baseline: bool,
) -> tuple[list[CanonicalConversation], dict[str, CanonicalConversation]]:
    buckets: dict[tuple[str, bool], list[CanonicalConversation]] = defaultdict(list)
    for conv in all_convs:
        buckets[(conv.owner_collection_id, conv.source_kind == "reminder")].append(conv)

    ia_infos = raw.interaction_infos
    sub_tier_cache: dict[int, tuple[dict[int, int], dict[int, int]]] = {}
    surviving: list[CanonicalConversation] = []

    def get_sub_tiers(qid: int) -> tuple[dict[int, int], dict[int, int]]:
        if qid not in sub_tier_cache:
            sub_tier_cache[qid] = _quest_subquest_tiers(raw, qid, is_valid=is_valid)
        return sub_tier_cache[qid]

    for (cid, _), bucket in buckets.items():
        if len(bucket) <= 1:
            surviving.extend(bucket)
            continue
        quest_id = int(cid.split(":", 1)[1]) if cid.startswith("quest:") else None
        sub_tier, sub_order = (
            get_sub_tiers(quest_id) if quest_id is not None and not for_baseline else ({}, {})
        )
        by_nodes: dict[frozenset[int], list[CanonicalConversation]] = defaultdict(list)
        for conv in bucket:
            by_nodes[conv.nonempty_node_ids].append(conv)

        unique_convs: list[CanonicalConversation] = []
        for group in by_nodes.values():
            if len(group) == 1:
                unique_convs.append(group[0])
                continue
            ranked = sorted(
                group,
                key=partial(
                    _exact_conv_rank_key,
                    quest_id=quest_id,
                    sub_tier=sub_tier,
                    sub_order=sub_order,
                    ia_infos=ia_infos,
                ),
            )
            winner = ranked[0]
            winner_has_sub = bool(
                quest_id is not None
                and sub_order
                and _conv_quest_sub_rank(winner, quest_id, sub_tier, sub_order)[0] < 3
            )
            for loser in ranked[1:]:
                _merge_exact_conversation(
                    winner,
                    loser,
                    owner_quest_id=quest_id,
                    winner_has_sub=winner_has_sub,
                    ia_infos=ia_infos,
                    for_baseline=for_baseline,
                )
                if not winner_has_sub and quest_id is not None and sub_order:
                    winner_has_sub = (
                        _conv_quest_sub_rank(winner, quest_id, sub_tier, sub_order)[0] < 3
                    )
            unique_convs.append(winner)

        if len(unique_convs) <= 1:
            surviving.extend(unique_convs)
            continue

        unique_convs.sort(key=lambda conv: (-len(conv.nonempty_node_ids), conv.conv_key))
        kept: list[CanonicalConversation] = []
        kept_by_node: dict[int, list[int]] = {}
        get_kept = kept_by_node.get
        for conv in unique_convs:
            node_ids = conv.nonempty_node_ids
            best_cands: list[int] | None = None
            best_len = 1 << 62
            for nid in node_ids:
                if (cands := get_kept(nid)) is None:
                    best_cands = None
                    break
                if (clen := len(cands)) < best_len:
                    best_len = clen
                    best_cands = cands
                    if clen == 1:
                        break
            supersets = (
                [kept[idx] for idx in best_cands if node_ids < kept[idx].nonempty_node_ids]
                if best_cands is not None
                else []
            )
            if supersets:
                sup = min(supersets, key=lambda item: (len(item.nonempty_node_ids), item.conv_key))
                sup.alias_talk_ids = _merge_alias_talk_ids(
                    sup.talk_id, sup.alias_talk_ids, conv.talk_id, conv.alias_talk_ids
                )
                if conv.secondary_activity_ids:
                    sup.secondary_activity_ids = tuple(
                        sorted({*sup.secondary_activity_ids, *conv.secondary_activity_ids})
                    )
                if conv.owner_next_talks:
                    sup.owner_next_talks = tuple(
                        dict.fromkeys((*sup.owner_next_talks, *conv.owner_next_talks))
                    )
                if (
                    quest_id is not None
                    and not for_baseline
                    and sub_order
                    and _conv_quest_sub_rank(sup, quest_id, sub_tier, sub_order)[0] == 3
                    and _conv_quest_sub_rank(conv, quest_id, sub_tier, sub_order)[0] < 3
                ):
                    _backfill_quest_attribution(sup, conv, quest_id)
                continue
            new_idx = len(kept)
            kept.append(conv)
            for nid in node_ids:
                if (bucket_idxs := get_kept(nid)) is None:
                    kept_by_node[nid] = [new_idx]
                else:
                    bucket_idxs.append(new_idx)
        surviving.extend(kept)

    surviving_keys = {conv.conv_key for conv in surviving}
    ordered_convs = [conv for conv in all_convs if conv.conv_key in surviving_keys]
    return ordered_convs, {conv.conv_key: conv for conv in ordered_convs}


def _nonempty_and_raw(
    nodes: Sequence[dm.RawDialogNode],
    is_valid: Callable[[int | None], bool],
    valid_set: AbstractSet[int] | None = None,
) -> tuple[frozenset[int], frozenset[int]] | None:
    nonempty_ids = (
        [node.id for node in nodes if node.content_hash in valid_set]
        if valid_set is not None
        else [node.id for node in nodes if is_valid(node.content_hash)]
    )
    if not nonempty_ids:
        return None
    nonempty = frozenset(nonempty_ids)
    raw_ids = nonempty if len(nonempty) == len(nodes) else frozenset([node.id for node in nodes])
    return nonempty, raw_ids


def deduplicate_and_link_conversations(
    raw: dm.RawDialogueSnapshot,
    *,
    has_text_key: Callable[[str], bool] | None = None,
    valid_text_hashes: AbstractSet[int] | None = None,
    for_baseline: bool = False,
) -> tuple[list[CanonicalConversation], dict[str, CanonicalConversation]]:
    is_valid = _make_hash_checker(has_text_key, valid_text_hashes)
    valid_set: AbstractSet[int] | None = (
        (valid_text_hashes - {0} if 0 in valid_text_hashes else valid_text_hashes)
        if valid_text_hashes is not None
        else None
    )

    conv_by_key: dict[str, CanonicalConversation] = {}
    standard_convs_by_talk_id: dict[int, list[CanonicalConversation]] = defaultdict(list)
    free_group_convs: list[CanonicalConversation] = []
    npc_other_convs: list[CanonicalConversation] = []
    ordinary_by_sig: dict[tuple[int, _TalkLane, frozenset[int]], CanonicalConversation] = {}
    talk_key_counts: Counter[int] = Counter()
    quest_node_sets: set[frozenset[int]] = set()
    quest_node_sets_by_talk_id: dict[int, list[frozenset[int]]] = defaultdict(list)

    sorted_ordinary = sorted(raw.ordinary_talks, key=operator.attrgetter("talk_id", "source_path"))
    deferred_isolated: list[tuple[dm.RawTalk, _TalkLane]] = []

    for talk in sorted_ordinary:
        lane = _talk_lane_of(talk.source_path)
        if lane != "standard":
            deferred_isolated.append((talk, lane))
            continue
        if (
            not talk.dialog_list
            or (extracted := _nonempty_and_raw(talk.dialog_list, is_valid, valid_set)) is None
        ):
            continue
        nonempty, raw_node_ids = extracted
        if talk.source_path.startswith("BinOutput/Talk/Quest/"):
            quest_node_sets.add(raw_node_ids)
            quest_node_sets_by_talk_id[talk.talk_id].append(raw_node_ids)
        signature = (talk.talk_id, lane, raw_node_ids)
        if (existing := ordinary_by_sig.get(signature)) is not None:
            existing.source_paths.append(talk.source_path)
            if existing.talk_type is None and talk.talk_type is not None:
                existing.talk_type = talk.talk_type
            continue
        idx = talk_key_counts[talk.talk_id]
        talk_key_counts[talk.talk_id] = idx + 1
        conv_key = f"talk:{talk.talk_id}:{min(raw_node_ids)}:{idx}"
        conv = CanonicalConversation(
            conv_key,
            "talk",
            talk.talk_id,
            talk.talk_type,
            [talk.source_path],
            talk.dialog_list,
            nonempty,
            talk_lane="standard",
        )
        ordinary_by_sig[signature] = conv_by_key[conv_key] = conv
        standard_convs_by_talk_id[talk.talk_id].append(conv)

    for talk, lane in deferred_isolated:
        if (
            not talk.dialog_list
            or (extracted := _nonempty_and_raw(talk.dialog_list, is_valid, valid_set)) is None
        ):
            continue
        nonempty, raw_node_ids = extracted
        if lane == "free_group" and any(
            raw_node_ids <= q_nodes for q_nodes in quest_node_sets_by_talk_id.get(talk.talk_id, ())
        ):
            continue
        signature = (talk.talk_id, lane, raw_node_ids)
        if (existing := ordinary_by_sig.get(signature)) is not None:
            existing.source_paths.append(talk.source_path)
            if existing.talk_type is None and talk.talk_type is not None:
                existing.talk_type = talk.talk_type
            continue
        idx = talk_key_counts[talk.talk_id]
        talk_key_counts[talk.talk_id] = idx + 1
        conv_key = f"talk:{talk.talk_id}:{min(raw_node_ids)}:{idx}"
        conv = CanonicalConversation(
            conv_key,
            "talk",
            talk.talk_id,
            talk.talk_type,
            [talk.source_path],
            talk.dialog_list,
            nonempty,
            talk_lane=lane,
        )
        ordinary_by_sig[signature] = conv_by_key[conv_key] = conv
        if lane == "free_group":
            free_group_convs.append(conv)
        else:
            npc_other_convs.append(conv)

    subquest_to_quest = _build_subquest_to_quest(raw)
    homeworld_event_suites = _build_homeworld_event_suites(raw)

    for conv in npc_other_convs:
        npc_id = conv.talk_id
        if npc_id is not None and npc_id in raw.npcs:
            cid, origin_npc_id = _route_npc_entity_collection(npc_id, raw)
            conv.owner_collection_id = cid
            conv.owner_link_source = "npc_other"
            conv.origin_kind = "npc_other"
            conv.origin_npc_id = origin_npc_id
            if cid.startswith("talk_type:"):
                conv.unassociated_collection_id = cid
        else:
            conv.owner_collection_id = "talk_type:OTHER"
            conv.owner_link_source = "unassociated"
            conv.unassociated_collection_id = "talk_type:OTHER"

    seen_coop: set[tuple[int, frozenset[int]]] = set()
    for talk in sorted(
        raw.coop_talks, key=lambda item: (item.coop_sub_id or 0, item.talk_id, item.source_path)
    ):
        if (
            not talk.dialog_list
            or talk.coop_sub_id is None
            or (extracted := _nonempty_and_raw(talk.dialog_list, is_valid, valid_set)) is None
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
                "Coop talk %d (%s) references missing quest %d; routing to talk_type:OTHER",
                talk.talk_id,
                talk.source_path,
                quest_id,
            )
        conv_by_key[conv_key] = conv

    for quest_id in sorted(raw.quest_binoutputs):
        if quest_id not in raw.quests:
            continue
        quest_binoutput = raw.quest_binoutputs[quest_id]

        for quest_link in quest_binoutput.talks:
            if (
                conv := _resolve_talk_candidate(
                    standard_convs_by_talk_id, quest_link.talk_id, "quest"
                )
            ) is None:
                continue
            if not for_baseline:
                conv.quest_links_by_quest.setdefault(quest_id, []).append(quest_link)
            conv.links.append(
                _LinkRef(
                    _PRIO_QUEST_TALK,
                    "quest_talk",
                    "quest",
                    quest_id,
                    quest_link.init_dialog,
                    perform_cfg=quest_link.perform_cfg,
                )
            )

        for subquest in quest_binoutput.subquests:
            for finish_cond in subquest.finish_conds:
                if finish_cond.type != QUEST_CONTENT_COMPLETE_TALK or not finish_cond.param:
                    continue
                if (
                    conv := _resolve_talk_candidate(
                        standard_convs_by_talk_id, finish_cond.param[0], "quest"
                    )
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
        if (
            conv := _resolve_talk_candidate(standard_convs_by_talk_id, talk_link.talk_id, context)
        ) is None:
            return
        conv.links.extend(
            _LinkRef(
                priority,
                link_source,
                target_kind,
                target_id,
                talk_link.init_dialog,
                talk_link.begin_conds,
                talk_link.begin_cond_comb,
                talk_link.next_talks,
                talk_link.perform_cfg,
            )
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
    for talk_link in raw.scenery_group_links:
        if (
            talk_link.target_id is not None
            and (act_id := scenery_to_activity_id(talk_link.target_id, raw)) is not None
        ):
            link_talk(talk_link, "scenery", _PRIO_GROUP, "scenery_group", "activity", (act_id,))
    for talk_link in raw.gadget_group_links:
        if talk_link.target_id is not None and talk_link.target_id in raw.quests:
            link_talk(
                talk_link, "gadget", _PRIO_GROUP, "gadget_group", "quest", (talk_link.target_id,)
            )
    for talk_link in raw.talk_excel_links:
        if talk_link.load_type == "TALK_ACTIVITY":
            if talk_link.target_id is not None and talk_link.target_id in raw.activities:
                link_talk(
                    talk_link,
                    "activity",
                    _PRIO_TALK_EXCEL,
                    "talk_excel",
                    "activity",
                    (talk_link.target_id,),
                )
        elif talk_link.load_type == "TALK_STORYBOARD":
            if valid_anecs := [aid for aid in talk_link.anecdote_cond_ids if aid in raw.anecdotes]:
                link_talk(
                    talk_link,
                    "anecdote",
                    _PRIO_TALK_EXCEL,
                    "talk_excel",
                    "anecdote",
                    valid_anecs,
                )
        elif talk_link.target_id is not None and talk_link.target_id in raw.quests:
            link_talk(
                talk_link,
                "quest",
                _PRIO_TALK_EXCEL,
                "talk_excel",
                "quest",
                (talk_link.target_id,),
            )

    quest_std_talks_by_quest: dict[int, list[CanonicalConversation]] = defaultdict(list)
    if not for_baseline:
        for conv in conv_by_key.values():
            if (
                conv.source_kind == "talk"
                and conv.talk_lane == "standard"
                and not any(ref.target_kind == "anecdote" for ref in conv.links)
            ):
                for qid in {ref.target_id for ref in conv.links if ref.target_kind == "quest"}:
                    quest_std_talks_by_quest[qid].append(conv)

    for quest_id in sorted(raw.quest_binoutputs):
        if quest_id not in raw.quests:
            continue
        quest_binoutput = raw.quest_binoutputs[quest_id]
        if not quest_binoutput.dialog_list or not (
            nonempty := (
                frozenset(
                    node.id
                    for node in quest_binoutput.dialog_list
                    if node.content_hash in valid_set
                )
                if valid_set is not None
                else frozenset(
                    node.id for node in quest_binoutput.dialog_list if is_valid(node.content_hash)
                )
            )
        ):
            continue
        if for_baseline:
            conv_key = f"quest_dialog:{quest_id}:{min(nonempty)}"
            conv_by_key[conv_key] = CanonicalConversation(
                conv_key,
                "quest_dialog",
                None,
                None,
                [],
                (),
                nonempty,
                links=[_LinkRef(_PRIO_QUEST_DIALOG, "quest_dialog", "quest", quest_id)],
            )
            continue

        q_std_talks = quest_std_talks_by_quest.get(quest_id, ())
        talk_by_node: dict[int, set[str]] = defaultdict(set)
        talk_outgoing_to: dict[int, set[str]] = defaultdict(set)
        talk_by_init: dict[int, set[str]] = defaultdict(set)
        q_std_keys = {conv.conv_key for conv in q_std_talks}
        for conv in q_std_talks:
            for node in conv.nodes:
                talk_by_node[node.id].add(conv.conv_key)
                for nxt in node.next_dialogs:
                    talk_outgoing_to[nxt].add(conv.conv_key)
        for quest_link in quest_binoutput.talks:
            if (
                quest_link.init_dialog is not None
                and (
                    conv := _resolve_talk_candidate(
                        standard_convs_by_talk_id, quest_link.talk_id, "quest"
                    )
                )
                is not None
                and conv.conv_key in q_std_keys
            ):
                talk_by_init[quest_link.init_dialog].add(conv.conv_key)

        for comp_nodes, comp_nonempty in partition_dialog_components(
            quest_binoutput.dialog_list, nonempty
        ):
            comp_all_ids = {node.id for node in comp_nodes}
            adj_targets: set[str] = set()
            preceding_targets: set[str] = set()
            for nid in comp_all_ids:
                if init_hits := talk_by_init.get(nid):
                    adj_targets.update(init_hits)
                    preceding_targets.update(init_hits)
                if in_hits := talk_outgoing_to.get(nid):
                    adj_targets.update(in_hits)
            for node in comp_nodes:
                for nxt in node.next_dialogs:
                    if out_hits := talk_by_node.get(nxt):
                        adj_targets.update(out_hits)
                        preceding_targets.update(out_hits)
            if len(adj_targets) == 1:
                target_ck = next(iter(adj_targets))
                target_conv = conv_by_key[target_ck]
                existing_ids = {node.id for node in target_conv.nodes}
                extra_nodes = tuple(node for node in comp_nodes if node.id not in existing_ids)
                if extra_nodes:
                    if target_ck in preceding_targets:
                        target_conv.nodes = (*extra_nodes, *target_conv.nodes)
                    else:
                        target_conv.nodes = (*target_conv.nodes, *extra_nodes)
                    for node in extra_nodes:
                        talk_by_node[node.id].add(target_ck)
                        for nxt in node.next_dialogs:
                            talk_outgoing_to[nxt].add(target_ck)
                target_conv.nonempty_node_ids = target_conv.nonempty_node_ids | comp_nonempty
                continue
            conv_key = f"quest_dialog:{quest_id}:{min(comp_nonempty)}"
            conv_by_key[conv_key] = CanonicalConversation(
                conv_key,
                "quest_dialog",
                None,
                None,
                [f"BinOutput/Quest/{quest_id}.json"],
                comp_nodes,
                comp_nonempty,
                links=[_LinkRef(_PRIO_QUEST_DIALOG, "quest_dialog", "quest", quest_id)],
            )

    _apply_codex_links(raw, conv_by_key, is_valid, for_baseline=for_baseline, valid_set=valid_set)
    _finalize_p12_links(list(conv_by_key.values()))

    for talk_link in raw.furniture_group_links:
        furn_id = talk_link.target_id
        if furn_id is None or furn_id not in raw.homeworld_furniture:
            continue
        conv = _resolve_talk_candidate(standard_convs_by_talk_id, talk_link.talk_id, "furniture")
        if conv is None or conv.owner_collection_id:
            continue
        conv.owner_collection_id = f"homeworld:furniture:{furn_id}"
        conv.owner_link_source = "furniture_group"
        _apply_talk_link_meta(conv, talk_link)

    dropped_conv_keys: set[str] = set()
    rc_by_npc, gcg_by_npc = _compute_npc_group_mode_closures(raw.npc_group_links, raw.npcs.keys())
    npc_links_by_conv: dict[str, dict[int, dm.RawTalkLink]] = defaultdict(dict)
    for talk_link in raw.npc_group_links:
        npc_id = talk_link.target_id
        if npc_id is None or npc_id not in raw.npcs:
            continue
        conv = _resolve_talk_candidate(standard_convs_by_talk_id, talk_link.talk_id, "npc")
        if conv is None or conv.owner_collection_id:
            continue
        npc_links_by_conv[conv.conv_key].setdefault(npc_id, talk_link)

    deferred_npc_convs: list[tuple[CanonicalConversation, int, dm.RawTalkLink]] = []
    for conv_key, npc_links in npc_links_by_conv.items():
        conv = conv_by_key[conv_key]
        primary_npc_id, pool = _select_primary_npc_id(
            conv.nodes, conv.nonempty_node_ids, npc_links, raw.npcs
        )
        primary_link = npc_links[primary_npc_id]
        if primary_npc_id in raw.homeworld_npcs:
            conv.owner_collection_id = f"homeworld:{primary_npc_id}"
            conv.owner_link_source = "npc_group"
            _apply_talk_link_meta(conv, primary_link)
            if (
                conv.talk_id is not None
                and (suite_id := homeworld_event_suites.get(conv.talk_id)) is not None
            ):
                conv.origin_kind = "gift_set"
                conv.gift_suite_id = suite_id
            continue
        if conv.talk_id is not None and conv.talk_id in rc_by_npc.get(primary_npc_id, ()):
            conv.owner_collection_id = f"role_combat:{primary_npc_id}"
            conv.owner_link_source = "npc_group"
            _apply_talk_link_meta(conv, primary_link)
            continue
        if conv.talk_id is not None and conv.talk_id in gcg_by_npc.get(primary_npc_id, ()):
            conv.owner_collection_id = f"gcg:{primary_npc_id}"
            conv.owner_link_source = "npc_group"
            _apply_talk_link_meta(conv, primary_link)
            continue
        if (
            signal_route := _route_npc_group_signal(
                primary_link, raw.npcs[primary_npc_id], pool, raw, subquest_to_quest
            )
        ) is not None:
            conv.owner_collection_id = signal_route.collection_id
            conv.owner_link_source = "npc_group"
            conv.origin_kind = signal_route.origin_kind
            conv.explicit_sub_id = signal_route.explicit_sub_id
            conv.is_post_subquest_hint = signal_route.is_post_subquest_hint
            _apply_talk_link_meta(conv, primary_link)
            continue
        deferred_npc_convs.append((conv, primary_npc_id, primary_link))

    sorted_gadget_links = sorted(
        (
            link
            for link in raw.gadget_group_links
            if link.target_id is None or link.target_id not in raw.quests
        ),
        key=lambda item: (
            item.talk_id,
            item.group_id if item.group_id is not None else _MISSING_SORT_INT,
            item.config_id if item.config_id is not None else _MISSING_SORT_INT,
        ),
    )
    fallback_gadget_links: list[dm.RawTalkLink] = []
    for talk_link in sorted_gadget_links:
        conv = _resolve_talk_candidate(standard_convs_by_talk_id, talk_link.talk_id, "gadget")
        if conv is None or conv.owner_collection_id:
            continue
        if (
            signal_route := _route_gadget_group_signal(talk_link, raw, subquest_to_quest)
        ) is not None:
            conv.owner_collection_id = signal_route.collection_id
            conv.owner_link_source = "gadget_group"
            conv.origin_kind = signal_route.origin_kind
            conv.explicit_sub_id = signal_route.explicit_sub_id
            _apply_talk_link_meta(conv, talk_link)
        else:
            fallback_gadget_links.append(talk_link)

    for talk_link in sorted(raw.blossom_group_links, key=operator.attrgetter("talk_id")):
        conv = _resolve_talk_candidate(standard_convs_by_talk_id, talk_link.talk_id, "blossom")
        if conv is None or conv.owner_collection_id:
            continue
        valid_npcs = [nid for nid in talk_link.npc_ids if nid in raw.npcs]
        non_paimon = [nid for nid in valid_npcs if nid != PAIMON_NPC_ID]
        chosen_pool = non_paimon or valid_npcs
        if not chosen_pool:
            continue
        cid, origin_npc_id = _route_npc_entity_collection(chosen_pool[0], raw)
        conv.owner_collection_id = cid
        conv.owner_link_source = "blossom_group"
        conv.origin_kind = "blossom"
        conv.origin_npc_id = origin_npc_id
        if cid.startswith("talk_type:"):
            conv.unassociated_collection_id = cid
        _apply_talk_link_meta(conv, talk_link)

    for conv, primary_npc_id, primary_link in deferred_npc_convs:
        if conv.owner_collection_id:
            continue
        cid, origin_npc_id = _route_npc_entity_collection(primary_npc_id, raw)
        conv.owner_collection_id = cid
        conv.origin_npc_id = origin_npc_id
        if cid.startswith("talk_type:"):
            conv.unassociated_collection_id = cid
        conv.owner_link_source = "npc_group"
        _apply_talk_link_meta(conv, primary_link)

    for talk_link in fallback_gadget_links:
        conv = _resolve_talk_candidate(standard_convs_by_talk_id, talk_link.talk_id, "gadget")
        if conv is None or conv.owner_collection_id:
            continue
        conv.owner_collection_id = "talk_type:GADGET"
        conv.owner_link_source = "gadget_group"
        conv.unassociated_collection_id = "talk_type:GADGET"
        _apply_talk_link_meta(conv, talk_link)

    codex_sound_to_quests = _build_codex_sound_to_quests(raw)
    cutscene_convs = [
        conv
        for conv in conv_by_key.values()
        if not conv.owner_collection_id
        and conv.talk_lane == "standard"
        and _is_cutscene_talk(conv.source_paths)
    ]
    cutscene_node_ids: AbstractSet[int] = (
        {nid for conv in cutscene_convs for nid in conv.nonempty_node_ids}
        if cutscene_convs
        else frozenset()
    )
    quest_node_to_quests: dict[int, set[int]] = defaultdict(set)
    quest_existing_nodes: dict[int, set[int]] = defaultdict(set)
    for conv in conv_by_key.values():
        if conv.talk_lane != "free_group" and conv.owner_collection_id.startswith("quest:"):
            qid = int(conv.owner_collection_id.split(":", 1)[1])
            quest_existing_nodes[qid].update(conv.nonempty_node_ids)
            if cutscene_node_ids:
                for nid in conv.nonempty_node_ids:
                    if nid in cutscene_node_ids:
                        quest_node_to_quests[nid].add(qid)

    for conv in cutscene_convs:
        target_qid, explicit_sub_id = _resolve_cutscene_quest(
            conv.talk_id,
            conv.nonempty_node_ids,
            raw,
            codex_sound_to_quests=codex_sound_to_quests,
            quest_node_to_quests=quest_node_to_quests,
            subquest_to_quest=subquest_to_quest,
        )
        if target_qid is None:
            continue
        if conv.nonempty_node_ids <= quest_existing_nodes.get(target_qid, set()):
            dropped_conv_keys.add(conv.conv_key)
            continue
        conv.owner_collection_id = f"quest:{target_qid}"
        conv.owner_link_source = "cutscene"
        conv.explicit_sub_id = explicit_sub_id
        quest_existing_nodes[target_qid].update(conv.nonempty_node_ids)

    (
        quest_sub_ids_by_quest,
        quest_talks_to_quests,
        activity_group_to_acts,
        npc_visible_by_talk,
    ) = _build_free_group_indexes(raw)
    for conv in free_group_convs:
        conv.has_dialog_chains = any(bool(node.next_dialogs) for node in conv.nodes)
        conv.origin_kind = "narrator"
        if conv.owner_collection_id.startswith("quest:"):
            codex_qid = int(conv.owner_collection_id.split(":", 1)[1])
            if conv.nonempty_node_ids <= quest_existing_nodes.get(codex_qid, set()):
                dropped_conv_keys.add(conv.conv_key)
                continue
            conv.weak_sub_id = _infer_free_group_sub_id(
                conv.nonempty_node_ids, quest_sub_ids_by_quest.get(codex_qid, frozenset())
            )
            continue
        owner_cid, fg_qid, _, fg_sub_id = _resolve_free_group_owner(
            conv.talk_id,
            conv.nonempty_node_ids,
            raw,
            subquest_to_quest=subquest_to_quest,
            quest_sub_ids_by_quest=quest_sub_ids_by_quest,
            codex_sound_to_quests=codex_sound_to_quests,
            quest_talks_to_quests=quest_talks_to_quests,
            activity_group_to_acts=activity_group_to_acts,
            npc_visible_by_talk=npc_visible_by_talk,
        )
        if fg_qid is not None:
            if conv.nonempty_node_ids <= quest_existing_nodes.get(fg_qid, set()):
                dropped_conv_keys.add(conv.conv_key)
                continue
            conv.owner_collection_id = f"quest:{fg_qid}"
            conv.owner_link_source = "free_group"
            conv.weak_sub_id = fg_sub_id
        elif owner_cid is not None:
            conv.owner_collection_id = owner_cid
            conv.owner_link_source = "free_group"
        else:
            conv.owner_collection_id = "talk_type:NARRATOR"
            conv.owner_link_source = "unassociated"
            conv.unassociated_collection_id = "talk_type:NARRATOR"

    if dropped_conv_keys:
        for dropped_key in dropped_conv_keys:
            conv_by_key.pop(dropped_key, None)

    all_convs = list(conv_by_key.values())
    for conv in all_convs:
        if not conv.owner_collection_id:
            if _is_gadget_talk(conv.source_paths, conv.talk_type):
                conv.owner_collection_id = "talk_type:GADGET"
                conv.owner_link_source = "unassociated"
                conv.unassociated_collection_id = "talk_type:GADGET"
            else:
                conv.owner_collection_id = "talk_type:OTHER"
                conv.owner_link_source = "unassociated"
                conv.unassociated_collection_id = "talk_type:OTHER"
            conv.default_init_dialog = None
    return _deduplicate_collection_conversations(
        all_convs, raw, is_valid=is_valid, for_baseline=for_baseline
    )


def build_dialogue_baseline_from_convs(
    raw: dm.RawDialogueSnapshot,
    all_convs: Sequence[CanonicalConversation],
    *,
    has_text_key: Callable[[str], bool] | None = None,
    valid_text_hashes: AbstractSet[int] | None = None,
    text_keys_by_hash: Mapping[int, str] | None = None,
) -> dm.DialogueBaselineSnapshot:
    is_valid = _make_hash_checker(has_text_key, valid_text_hashes)
    valid_set: AbstractSet[int] | None = (
        (valid_text_hashes - {0} if 0 in valid_text_hashes else valid_text_hashes)
        if valid_text_hashes is not None
        else None
    )
    bounded: set[str] = set()
    dialog_text_keys: dict[int, str] = {}
    reminder_text_keys: dict[int, str] = {}
    activity_ids: set[int] = set()
    get_text_key = text_keys_by_hash.get if text_keys_by_hash is not None else None
    bounded_kinds = ct.BOUNDED_COLLECTION_KINDS
    raw_activities = raw.activities

    for conv in all_convs:
        prefix, _, rest = conv.owner_collection_id.partition(":")
        if prefix in bounded_kinds:
            bounded.add(conv.owner_collection_id)
            if prefix == "activity_talk" and rest.isascii() and rest.isdigit():
                act_id = int(rest)
                if act_id in raw_activities:
                    activity_ids.add(act_id)
        for sec_act_id in conv.secondary_activity_ids:
            if sec_act_id in raw_activities:
                activity_ids.add(sec_act_id)
        if conv.source_kind == "reminder":
            for rem in conv.reminders:
                if (
                    rem.id not in reminder_text_keys
                    and (ch := rem.content_hash) is not None
                    and (ch in valid_set if valid_set is not None else is_valid(ch))
                ):
                    reminder_text_keys[rem.id] = (
                        get_text_key(ch) or str(ch) if get_text_key is not None else str(ch)
                    )
        else:
            nonempty = conv.nonempty_node_ids
            if get_text_key is None:
                for node in conv.nodes:
                    nid = node.id
                    if (
                        nid not in dialog_text_keys
                        and nid in nonempty
                        and (ch := node.content_hash) is not None
                    ):
                        dialog_text_keys[nid] = str(ch)
            else:
                for node in conv.nodes:
                    nid = node.id
                    if (
                        nid not in dialog_text_keys
                        and nid in nonempty
                        and (ch := node.content_hash) is not None
                    ):
                        dialog_text_keys[nid] = get_text_key(ch) or str(ch)

    for quest_id, qbin in raw.quest_binoutputs.items():
        if quest_id not in raw.quests:
            continue
        for node in qbin.dialog_list:
            nid = node.id
            if (
                nid not in dialog_text_keys
                and (ch := node.content_hash) is not None
                and (ch in valid_set if valid_set is not None else is_valid(ch))
            ):
                dialog_text_keys[nid] = (
                    get_text_key(ch) or str(ch) if get_text_key is not None else str(ch)
                )

    for node in raw.global_dialog_nodes:
        nid = node.id
        if (
            nid not in dialog_text_keys
            and (ch := node.content_hash) is not None
            and (ch in valid_set if valid_set is not None else is_valid(ch))
        ):
            dialog_text_keys[nid] = (
                get_text_key(ch) or str(ch) if get_text_key is not None else str(ch)
            )

    for reminder in raw.reminders:
        rid = reminder.id
        if (
            rid not in reminder_text_keys
            and (ch := reminder.content_hash) is not None
            and (ch in valid_set if valid_set is not None else is_valid(ch))
        ):
            reminder_text_keys[rid] = (
                get_text_key(ch) or str(ch) if get_text_key is not None else str(ch)
            )

    extra_line_keys: set[dm.BaselineLineKey] = set()
    dialog_key_view = dialog_text_keys.keys()
    reminder_key_view = reminder_text_keys.keys()
    for conv in all_convs:
        covered = reminder_key_view if conv.source_kind == "reminder" else dialog_key_view
        if not (conv.nonempty_node_ids <= covered):
            for node_id in conv.nonempty_node_ids - covered:
                extra_line_keys.add((conv.source_kind, node_id))

    codex_chapter_by_quest, _ = build_codex_chapter_maps(raw.quest_codex)
    chapter_ids: set[int] = set()
    for quest in raw.quests.values():
        if (
            ch_id := effective_quest_chapter_id(quest, raw.chapters, codex_chapter_by_quest)
        ) is not None:
            chapter_ids.add(ch_id)
        if quest.activity_id is not None and quest.activity_id in raw.activities:
            activity_ids.add(quest.activity_id)
    for activity_quest in raw.activity_quests:
        if activity_quest.activity_id in raw.activities and any(
            qid in raw.quests for qid in activity_quest.quest_ids
        ):
            activity_ids.add(activity_quest.activity_id)

    return dm.DialogueBaselineSnapshot(
        version=raw.version,
        bounded_collection_ids=frozenset(bounded),
        line_keys=frozenset(extra_line_keys),
        dialog_text_keys=dialog_text_keys,
        reminder_text_keys=reminder_text_keys,
        chapter_ids=frozenset(chapter_ids),
        activity_ids=frozenset(activity_ids),
    )


def build_dialogue_baseline(
    raw: dm.RawDialogueSnapshot,
    *,
    has_text_key: Callable[[str], bool] | None = None,
    valid_text_hashes: AbstractSet[int] | None = None,
) -> dm.DialogueBaselineSnapshot:
    all_convs, _ = deduplicate_and_link_conversations(
        raw, has_text_key=has_text_key, valid_text_hashes=valid_text_hashes, for_baseline=True
    )
    return build_dialogue_baseline_from_convs(
        raw,
        all_convs,
        has_text_key=has_text_key,
        valid_text_hashes=valid_text_hashes,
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
    *,
    rel_inactive_talk_ids: AbstractSet[int] = frozenset(),
    rel_inactive_talk_paths: AbstractSet[str] = frozenset(),
) -> tuple[dm.RawTalk, ...]:
    merged: list[dm.RawTalk] = list(rel_talks)
    rel_talk_ids: set[int] = set()
    rel_by_id_path: dict[tuple[int, str], int] = {}
    for idx, talk in enumerate(merged):
        rel_talk_ids.add(talk.talk_id)
        rel_by_id_path.setdefault((talk.talk_id, talk.source_path), idx)

    for beta_talk in beta_talks:
        if beta_talk.source_path in rel_inactive_talk_paths:
            continue
        if beta_talk.talk_id not in rel_talk_ids:
            if beta_talk.talk_id in rel_inactive_talk_ids:
                continue
            merged.append(beta_talk)
            beta_only_talk_ids.add(beta_talk.talk_id)
            beta_only_node_ids.update(node.id for node in beta_talk.dialog_list)
            continue
        if (idx := rel_by_id_path.get((beta_talk.talk_id, beta_talk.source_path))) is None:
            continue
        existing = merged[idx]
        if beta_talk is existing or beta_talk.dialog_list is existing.dialog_list:
            continue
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
    seen = {
        (link.talk_id, link.load_type, link.target_id, link.group_id, link.config_id)
        for link in rel_links
    }
    for link in beta_links:
        key = (link.talk_id, link.load_type, link.target_id, link.group_id, link.config_id)
        if key not in seen:
            seen.add(key)
            merged.append(link)
    return tuple(merged)


def _merge_homeworld_events(
    rel_events: Sequence[dm.RawHomeWorldEvent],
    beta_events: Sequence[dm.RawHomeWorldEvent],
) -> tuple[dm.RawHomeWorldEvent, ...]:
    merged = list(rel_events)
    seen = {event.event_id for event in rel_events}
    for event in beta_events:
        if event.event_id not in seen:
            seen.add(event.event_id)
            merged.append(event)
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
        all_reminder_ids = frozenset(rem.id for rem in beta_raw.reminders)
        return dm.MergedBetaRawDialogue(
            raw=beta_raw,
            provenance=dm.BetaProvenance(
                beta_only_quest_ids=frozenset(beta_raw.quests),
                beta_only_talk_ids=frozenset(all_talk_ids),
                beta_only_node_ids=all_node_ids,
                beta_only_anecdote_ids=frozenset(beta_raw.anecdotes),
                beta_only_reminder_ids=all_reminder_ids,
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
    beta_only_reminder_ids: set[int] = set()

    merged_ordinary = _merge_talks(
        rel_raw.ordinary_talks,
        beta_raw.ordinary_talks,
        beta_only_talk_ids,
        beta_only_node_ids,
        rel_inactive_talk_ids=rel_raw.inactive_talk_ids,
        rel_inactive_talk_paths=rel_raw.inactive_talk_paths,
    )
    merged_coop = _merge_talks(
        rel_raw.coop_talks,
        beta_raw.coop_talks,
        beta_only_talk_ids,
        beta_only_node_ids,
        rel_inactive_talk_ids=rel_raw.inactive_talk_ids,
        rel_inactive_talk_paths=rel_raw.inactive_talk_paths,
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
        if beta_qbin is rel_qbin:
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
            beta_only_reminder_ids.add(rem.id)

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
        avatars=_merge_dict(rel_raw.avatars, beta_raw.avatars),
        homeworld_npcs=_merge_dict(rel_raw.homeworld_npcs, beta_raw.homeworld_npcs),
        homeworld_events=_merge_homeworld_events(
            rel_raw.homeworld_events, beta_raw.homeworld_events
        ),
        furniture_suites=_merge_dict(rel_raw.furniture_suites, beta_raw.furniture_suites),
        homeworld_furniture=_merge_dict(rel_raw.homeworld_furniture, beta_raw.homeworld_furniture),
        quest_primary_scenery=_merge_dict(
            rel_raw.quest_primary_scenery, beta_raw.quest_primary_scenery
        ),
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
        npc_group_links=_merge_talk_links(rel_raw.npc_group_links, beta_raw.npc_group_links),
        blossom_group_links=_merge_talk_links(
            rel_raw.blossom_group_links, beta_raw.blossom_group_links
        ),
        furniture_group_links=_merge_talk_links(
            rel_raw.furniture_group_links, beta_raw.furniture_group_links
        ),
        scenery_group_links=_merge_talk_links(
            rel_raw.scenery_group_links, beta_raw.scenery_group_links
        ),
        talk_excel_links=_merge_talk_links(rel_raw.talk_excel_links, beta_raw.talk_excel_links),
        quest_pre_quests=_merge_dict(rel_raw.quest_pre_quests, beta_raw.quest_pre_quests),
        story_quest_data=_merge_story_quest_data(
            rel_raw.story_quest_data, beta_raw.story_quest_data
        ),
        interaction_infos=_merge_interaction_infos(
            rel_raw.interaction_infos, beta_raw.interaction_infos
        ),
    )
    return dm.MergedBetaRawDialogue(
        raw=merged_raw,
        provenance=dm.BetaProvenance(
            beta_only_quest_ids=beta_only_quest_ids,
            beta_only_talk_ids=frozenset(beta_only_talk_ids),
            beta_only_node_ids=frozenset(beta_only_node_ids),
            beta_only_anecdote_ids=beta_only_anecdote_ids,
            beta_only_reminder_ids=frozenset(beta_only_reminder_ids),
        ),
    )


class RedactedTalkCandidate(msgspec.Struct, kw_only=True, frozen=True):
    collection_id: str
    source_kind: ct.ConversationSourceKind
    is_narrator: bool = False
    talk_id: int | None = None
    init_dialog_id: int | None = None
    coop_sub_id: int | None = None
    explicit_sub_id: int | None = None
    weak_sub_id: int | None = None
    quest_links: tuple[dm.RawQuestTalkLink, ...] = ()
    finish_sub_ids: tuple[int, ...] = ()
    codex_sub_id: int | None = None
    codex_order: tuple[int, int] | None = None
    nodes: tuple[dm.RawDialogNode, ...] = ()
    redacted_node_ids: frozenset[int] = frozenset()
    reminders: tuple[dm.RawReminder, ...] = ()
    metadata_speaker_pairs: tuple[tuple[str, str], ...] = ()
    perform_cfg: str | None = None
    alias_talk_ids: tuple[int, ...] = ()


class RedactedBetaAnalysis(msgspec.Struct, kw_only=True, frozen=True):
    redacted_nodes_by_collection: dict[str, frozenset[tuple[int, int]]]
    redacted_talks_by_collection: dict[str, tuple[RedactedTalkCandidate, ...]]
    metadata_speakers_by_collection: dict[str, frozenset[tuple[str, str]]]
    withheld_anecdote_ids: frozenset[int]
    redacted_anecdote_ids: frozenset[int]
    redacted_activity_ids: frozenset[int]
    redacted_bounded_collections: frozenset[str] = frozenset()
    redacted_talk_type_collections: frozenset[str]
    has_redacted_global_dialog: bool
    has_redacted_reminder: bool


@dataclass(slots=True)
class _RedactedLinkRef:
    priority: int
    target_kind: _RedactedTargetKind
    target_id: int
    init_dialog: int | None = None
    perform_cfg: str | None = None


@dataclass(slots=True)
class _RedactedTalk:
    entry_id: int
    talk_id: int
    talk_type: str | None
    source_paths: list[str]
    nodes: tuple[dm.RawDialogNode, ...]
    all_missing_ids: frozenset[int]
    beta_missing_ids: frozenset[int]
    has_valid: bool
    talk_lane: _TalkLane = "standard"
    links: list[_RedactedLinkRef] = field(default_factory=list)
    quest_links_by_quest: dict[int, list[dm.RawQuestTalkLink]] = field(default_factory=dict)
    finish_subs_by_quest: dict[int, set[int]] = field(default_factory=dict)
    codex_sub_by_quest: dict[int, int] = field(default_factory=dict)
    codex_pos_by_quest: dict[int, tuple[int, int]] = field(default_factory=dict)
    claimed: bool = False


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


@dataclass(slots=True)
class _RedactedQuestDialog:
    quest_id: int
    nodes: tuple[dm.RawDialogNode, ...]
    redacted_node_ids: frozenset[int]
    codex_sub_id: int | None = None
    codex_order: tuple[int, int] | None = None


def _merge_interaction_infos(
    rel_infos: Mapping[str, dm.RawInterActionInfo],
    beta_infos: Mapping[str, dm.RawInterActionInfo],
) -> dict[str, dm.RawInterActionInfo]:
    merged = dict(rel_infos)
    for perf_cfg, beta_info in beta_infos.items():
        if (rel_info := merged.get(perf_cfg)) is None:
            merged[perf_cfg] = beta_info
            continue
        rel_ids = {did for grp in rel_info.groups for did, _ in grp}
        extra_groups: list[tuple[tuple[int, bool], ...]] = []
        for grp in beta_info.groups:
            extra_items = tuple((did, is_sel) for did, is_sel in grp if did not in rel_ids)
            if extra_items:
                extra_groups.append(extra_items)
                rel_ids.update(did for did, _ in extra_items)
        extra_qbin = beta_info.qbin_dialog_ids - rel_info.qbin_dialog_ids
        extra_cs = tuple(cs for cs in beta_info.cutscene_ids if cs not in rel_info.cutscene_ids)
        if (
            extra_groups
            or extra_qbin
            or extra_cs
            or (beta_info.has_branch and not rel_info.has_branch)
        ):
            merged[perf_cfg] = dm.RawInterActionInfo(
                groups=(*rel_info.groups, *extra_groups),
                has_branch=rel_info.has_branch or beta_info.has_branch,
                qbin_dialog_ids=rel_info.qbin_dialog_ids | beta_info.qbin_dialog_ids,
                cutscene_ids=(*rel_info.cutscene_ids, *extra_cs),
            )
    return merged


def _merge_story_quest_data(
    rel_story: Mapping[int, dm.RawStoryQuestData],
    beta_story: Mapping[int, dm.RawStoryQuestData],
) -> dict[int, dm.RawStoryQuestData]:
    merged = dict(rel_story)
    for qid, beta_data in beta_story.items():
        if (rel_data := merged.get(qid)) is None:
            merged[qid] = beta_data
            continue
        fg_sub_orders = dict(rel_data.fg_sub_orders)
        for fg_tid, beta_hits in beta_data.fg_sub_orders.items():
            if fg_tid not in fg_sub_orders:
                fg_sub_orders[fg_tid] = beta_hits
            else:
                existing = fg_sub_orders[fg_tid]
                existing_set = set(existing)
                extra = tuple(hit for hit in beta_hits if hit not in existing_set)
                if extra:
                    fg_sub_orders[fg_tid] = (*existing, *extra)
        pair_edges = tuple(dict.fromkeys((*rel_data.fg_pair_edges, *beta_data.fg_pair_edges)))
        merged[qid] = dm.RawStoryQuestData(
            fg_sub_orders=fg_sub_orders,
            fg_pair_edges=pair_edges,
        )
    return merged


def _redacted_has_quest_sub(
    cand: RedactedTalkCandidate,
    sub_tier: Mapping[int, int],
    sub_order: Mapping[int, int],
) -> bool:
    return (
        bool(sub_order)
        and _quest_sub_rank_for(
            sub_tier,
            sub_order,
            explicit_sub_id=cand.explicit_sub_id,
            finish_subs=frozenset(cand.finish_sub_ids),
            coop_sub_id=cand.coop_sub_id,
            quest_links=cand.quest_links,
            codex_sub_id=cand.codex_sub_id,
        )[0]
        < 3
    )


def _deduplicate_redacted_talks(
    redacted_talks: Mapping[str, Sequence[RedactedTalkCandidate]],
    raw: dm.RawDialogueSnapshot,
    *,
    is_valid: Callable[[int | None], bool],
) -> dict[str, tuple[RedactedTalkCandidate, ...]]:
    ia_infos = raw.interaction_infos
    result: dict[str, tuple[RedactedTalkCandidate, ...]] = {}
    for cid, items in redacted_talks.items():
        if not items:
            continue
        if len(items) == 1 or cid in ("global_dialog", "reminder"):
            result[cid] = tuple(items)
            continue
        quest_id = int(cid.split(":", 1)[1]) if cid.startswith("quest:") else None
        sub_tier, sub_order = (
            _quest_subquest_tiers(raw, quest_id, is_valid=is_valid)
            if quest_id is not None
            else ({}, {})
        )
        by_ns: dict[bool, list[tuple[int, RedactedTalkCandidate]]] = defaultdict(list)
        for pos, cand in enumerate(items):
            by_ns[cand.source_kind == "reminder"].append((pos, cand))

        kept_entries: list[tuple[int, RedactedTalkCandidate]] = []
        for bucket in by_ns.values():
            if len(bucket) <= 1:
                kept_entries.extend(bucket)
                continue
            by_nodes: dict[frozenset[int], list[tuple[int, RedactedTalkCandidate]]] = defaultdict(
                list
            )
            for entry in bucket:
                by_nodes[entry[1].redacted_node_ids].append(entry)

            unique_entries: list[tuple[int, RedactedTalkCandidate]] = []
            for group in by_nodes.values():
                if len(group) == 1:
                    unique_entries.append(group[0])
                    continue

                ranked = sorted(
                    group,
                    key=partial(
                        _exact_redacted_rank_key,
                        quest_id=quest_id,
                        sub_tier=sub_tier,
                        sub_order=sub_order,
                        ia_infos=ia_infos,
                    ),
                )
                win_pos, winner = ranked[0]
                winner_has_sub = _redacted_has_quest_sub(winner, sub_tier, sub_order)
                merged_explicit = winner.explicit_sub_id
                merged_weak = winner.weak_sub_id
                merged_coop = winner.coop_sub_id
                merged_qlinks = list(winner.quest_links)
                seen_qlinks = set(merged_qlinks)
                merged_finish = set(winner.finish_sub_ids)
                merged_codex_sub = winner.codex_sub_id
                merged_codex_order = winner.codex_order
                merged_meta = set(winner.metadata_speaker_pairs)
                merged_init = winner.init_dialog_id
                merged_perf = winner.perform_cfg
                merged_aliases = winner.alias_talk_ids
                for _, loser in ranked[1:]:
                    if not winner_has_sub:
                        if merged_explicit is None and loser.explicit_sub_id is not None:
                            merged_explicit = loser.explicit_sub_id
                        if merged_weak is None and loser.weak_sub_id is not None:
                            merged_weak = loser.weak_sub_id
                        if merged_coop is None and loser.coop_sub_id is not None:
                            merged_coop = loser.coop_sub_id
                        for qlink in loser.quest_links:
                            if qlink not in seen_qlinks:
                                seen_qlinks.add(qlink)
                                merged_qlinks.append(qlink)
                        merged_finish.update(loser.finish_sub_ids)
                    if merged_codex_sub is None and loser.codex_sub_id is not None:
                        merged_codex_sub = loser.codex_sub_id
                    if loser.codex_order is not None and (
                        merged_codex_order is None or loser.codex_order < merged_codex_order
                    ):
                        merged_codex_order = loser.codex_order
                    if not winner_has_sub and sub_order:
                        winner_has_sub = (
                            _quest_sub_rank_for(
                                sub_tier,
                                sub_order,
                                explicit_sub_id=merged_explicit,
                                finish_subs=merged_finish,
                                coop_sub_id=merged_coop,
                                quest_links=merged_qlinks,
                                codex_sub_id=merged_codex_sub,
                            )[0]
                            < 3
                        )
                    merged_meta.update(loser.metadata_speaker_pairs)
                    if merged_init is None and loser.init_dialog_id is not None:
                        merged_init = loser.init_dialog_id
                    win_has_ia = bool(merged_perf and merged_perf in ia_infos)
                    los_has_ia = bool(loser.perform_cfg and loser.perform_cfg in ia_infos)
                    if (not win_has_ia and los_has_ia) or (
                        merged_perf is None and loser.perform_cfg is not None
                    ):
                        merged_perf = loser.perform_cfg
                    merged_aliases = _merge_alias_talk_ids(
                        winner.talk_id, merged_aliases, loser.talk_id, loser.alias_talk_ids
                    )
                unique_entries.append(
                    (
                        win_pos,
                        msgspec.structs.replace(
                            winner,
                            init_dialog_id=merged_init,
                            coop_sub_id=merged_coop,
                            explicit_sub_id=merged_explicit,
                            weak_sub_id=merged_weak,
                            quest_links=tuple(merged_qlinks),
                            finish_sub_ids=tuple(sorted(merged_finish)),
                            codex_sub_id=merged_codex_sub,
                            codex_order=merged_codex_order,
                            metadata_speaker_pairs=tuple(sorted(merged_meta)),
                            perform_cfg=merged_perf,
                            alias_talk_ids=merged_aliases,
                        ),
                    )
                )

            if len(unique_entries) <= 1:
                kept_entries.extend(unique_entries)
                continue

            unique_entries.sort(key=lambda item: (-len(item[1].redacted_node_ids), item[0]))
            kept: list[tuple[int, RedactedTalkCandidate]] = []
            kept_by_node: dict[int, list[int]] = defaultdict(list)
            for entry in unique_entries:
                cand = entry[1]
                node_ids = cand.redacted_node_ids
                pivot = min(node_ids, key=lambda nid: len(kept_by_node.get(nid, ())))
                sup_indices = [
                    idx
                    for idx in kept_by_node.get(pivot, ())
                    if node_ids < kept[idx][1].redacted_node_ids
                ]
                if sup_indices:
                    sup_idx = min(
                        sup_indices,
                        key=lambda idx: (len(kept[idx][1].redacted_node_ids), kept[idx][0]),
                    )
                    sup_pos, sup = kept[sup_idx]
                    new_aliases = _merge_alias_talk_ids(
                        sup.talk_id, sup.alias_talk_ids, cand.talk_id, cand.alias_talk_ids
                    )
                    new_meta = tuple(
                        sorted({*sup.metadata_speaker_pairs, *cand.metadata_speaker_pairs})
                    )
                    if (
                        quest_id is not None
                        and sub_order
                        and not _redacted_has_quest_sub(sup, sub_tier, sub_order)
                        and _redacted_has_quest_sub(cand, sub_tier, sub_order)
                    ):
                        kept[sup_idx] = (
                            sup_pos,
                            msgspec.structs.replace(
                                sup,
                                coop_sub_id=sup.coop_sub_id
                                if sup.coop_sub_id is not None
                                else cand.coop_sub_id,
                                explicit_sub_id=sup.explicit_sub_id
                                if sup.explicit_sub_id is not None
                                else cand.explicit_sub_id,
                                quest_links=tuple(
                                    dict.fromkeys((*sup.quest_links, *cand.quest_links))
                                ),
                                finish_sub_ids=tuple(
                                    sorted({*sup.finish_sub_ids, *cand.finish_sub_ids})
                                ),
                                codex_sub_id=sup.codex_sub_id
                                if sup.codex_sub_id is not None
                                else cand.codex_sub_id,
                                codex_order=cand.codex_order
                                if (
                                    cand.codex_order is not None
                                    and (
                                        sup.codex_order is None
                                        or cand.codex_order < sup.codex_order
                                    )
                                )
                                else sup.codex_order,
                                metadata_speaker_pairs=new_meta,
                                alias_talk_ids=new_aliases,
                            ),
                        )
                    elif (
                        new_aliases != sup.alias_talk_ids or new_meta != sup.metadata_speaker_pairs
                    ):
                        kept[sup_idx] = (
                            sup_pos,
                            msgspec.structs.replace(
                                sup,
                                metadata_speaker_pairs=new_meta,
                                alias_talk_ids=new_aliases,
                            ),
                        )
                    continue
                new_idx = len(kept)
                kept.append(entry)
                for nid in node_ids:
                    kept_by_node[nid].append(new_idx)
            kept_entries.extend(kept)

        kept_entries.sort(key=lambda item: item[0])
        result[cid] = tuple(cand for _, cand in kept_entries)
    return result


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
    beta_reminder_ids = beta_provenance.beta_only_reminder_ids
    full_beta_quest_ids = frozenset(
        qid for qid in beta_quest_ids if f"quest:{qid}" not in valid_collections_with_lines
    )
    has_beta_quests = bool(full_beta_quest_ids)

    ordinary_by_sig: dict[tuple[int, _TalkLane, frozenset[int]], _RedactedTalk] = {}
    standard_talks_by_id: dict[int, list[_RedactedTalk]] = defaultdict(list)
    quest_node_sets: set[frozenset[int]] = set()
    quest_node_sets_by_talk_id: dict[int, list[frozenset[int]]] = defaultdict(list)
    standard_talks: list[_RedactedTalk] = []
    free_group_talks: list[_RedactedTalk] = []
    npc_other_talks: list[_RedactedTalk] = []
    deferred_isolated: list[tuple[dm.RawTalk, _TalkLane]] = []
    next_entry_id = 0

    for talk in sorted(raw.ordinary_talks, key=operator.attrgetter("talk_id", "source_path")):
        if not talk.dialog_list:
            continue
        lane = _talk_lane_of(talk.source_path)
        if lane != "standard":
            deferred_isolated.append((talk, lane))
            continue
        raw_node_ids = frozenset(node.id for node in talk.dialog_list)
        if talk.source_path.startswith("BinOutput/Talk/Quest/"):
            quest_node_sets.add(raw_node_ids)
            quest_node_sets_by_talk_id[talk.talk_id].append(raw_node_ids)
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
        signature = (talk.talk_id, lane, raw_node_ids)
        if (existing := ordinary_by_sig.get(signature)) is not None:
            existing.source_paths.append(talk.source_path)
            if existing.talk_type is None and talk.talk_type is not None:
                existing.talk_type = talk.talk_type
            continue
        has_valid = any(is_valid(node.content_hash) for node in talk.dialog_list)
        entry = _RedactedTalk(
            entry_id=next_entry_id,
            talk_id=talk.talk_id,
            talk_type=talk.talk_type,
            source_paths=[talk.source_path],
            nodes=talk.dialog_list,
            all_missing_ids=all_missing,
            beta_missing_ids=beta_missing,
            has_valid=has_valid,
            talk_lane="standard",
        )
        next_entry_id += 1
        ordinary_by_sig[signature] = entry
        standard_talks_by_id[talk.talk_id].append(entry)
        standard_talks.append(entry)

    for talk, lane in deferred_isolated:
        raw_node_ids = frozenset(node.id for node in talk.dialog_list)
        if lane == "free_group" and any(
            raw_node_ids <= q_nodes for q_nodes in quest_node_sets_by_talk_id.get(talk.talk_id, ())
        ):
            continue
        all_missing = frozenset(
            node.id
            for node in talk.dialog_list
            if node.content_hash is not None and not is_valid(node.content_hash)
        )
        if not all_missing:
            continue
        beta_missing = frozenset(nid for nid in all_missing if nid in beta_node_ids)
        if not beta_missing and not (lane == "free_group" and has_beta_quests):
            continue
        signature = (talk.talk_id, lane, raw_node_ids)
        if (existing := ordinary_by_sig.get(signature)) is not None:
            existing.source_paths.append(talk.source_path)
            if existing.talk_type is None and talk.talk_type is not None:
                existing.talk_type = talk.talk_type
            continue
        has_valid = any(is_valid(node.content_hash) for node in talk.dialog_list)
        entry = _RedactedTalk(
            entry_id=next_entry_id,
            talk_id=talk.talk_id,
            talk_type=talk.talk_type,
            source_paths=[talk.source_path],
            nodes=talk.dialog_list,
            all_missing_ids=all_missing,
            beta_missing_ids=beta_missing,
            has_valid=has_valid,
            talk_lane=lane,
        )
        next_entry_id += 1
        ordinary_by_sig[signature] = entry
        if lane == "free_group":
            free_group_talks.append(entry)
        else:
            npc_other_talks.append(entry)

    subquest_to_quest = _build_subquest_to_quest(raw)
    standard_by_entry_id = {entry.entry_id: entry for entry in standard_talks}

    anecdotes_by_storyboard: dict[int, list[int]] = defaultdict(list)
    for anecdote_id in sorted(raw.anecdotes):
        for storyboard_id in raw.anecdotes[anecdote_id].storyboard_ids:
            anecdotes_by_storyboard[storyboard_id].append(anecdote_id)

    for quest_id in sorted(raw.quest_binoutputs):
        if quest_id not in raw.quests:
            continue
        qbin = raw.quest_binoutputs[quest_id]
        for qtalk in qbin.talks:
            if cand := _resolve_redacted_talk_candidate(
                standard_talks_by_id, qtalk.talk_id, "quest"
            ):
                cand.quest_links_by_quest.setdefault(quest_id, []).append(qtalk)
                cand.links.append(
                    _RedactedLinkRef(
                        _PRIO_QUEST_TALK,
                        "quest",
                        quest_id,
                        qtalk.init_dialog,
                        qtalk.perform_cfg,
                    )
                )
        for subquest in qbin.subquests:
            for finish_cond in subquest.finish_conds:
                if finish_cond.type != QUEST_CONTENT_COMPLETE_TALK or not finish_cond.param:
                    continue
                if cand := _resolve_redacted_talk_candidate(
                    standard_talks_by_id, finish_cond.param[0], "quest"
                ):
                    cand.finish_subs_by_quest.setdefault(quest_id, set()).add(subquest.sub_id)
                    cand.links.append(_RedactedLinkRef(_PRIO_FINISH_COND, "quest", quest_id))

    activity_group_npcs_by_talk: dict[int, list[int]] = defaultdict(list)
    activity_group_npcs_by_activity: dict[int, list[int]] = defaultdict(list)
    scenery_group_npcs_by_talk: dict[int, list[int]] = defaultdict(list)
    npc_group_npcs_by_talk: dict[int, list[int]] = defaultdict(list)
    blossom_group_npcs_by_talk: dict[int, list[int]] = defaultdict(list)

    for talk_link in raw.storyboard_group_links:
        if (
            talk_link.target_id is not None
            and (anecdote_ids := anecdotes_by_storyboard.get(talk_link.target_id))
            and (
                cand := _resolve_redacted_talk_candidate(
                    standard_talks_by_id, talk_link.talk_id, "anecdote"
                )
            )
        ):
            cand.links.extend(
                _RedactedLinkRef(
                    _PRIO_GROUP, "anecdote", aid, talk_link.init_dialog, talk_link.perform_cfg
                )
                for aid in anecdote_ids
            )
    for talk_link in raw.activity_group_links:
        if talk_link.npc_ids:
            activity_group_npcs_by_talk[talk_link.talk_id].extend(talk_link.npc_ids)
            if talk_link.target_id is not None:
                activity_group_npcs_by_activity[talk_link.target_id].extend(talk_link.npc_ids)
        if (
            talk_link.target_id is not None
            and talk_link.target_id in raw.activities
            and (
                cand := _resolve_redacted_talk_candidate(
                    standard_talks_by_id, talk_link.talk_id, "activity"
                )
            )
        ):
            cand.links.append(
                _RedactedLinkRef(
                    _PRIO_GROUP,
                    "activity",
                    talk_link.target_id,
                    talk_link.init_dialog,
                    talk_link.perform_cfg,
                )
            )
    for talk_link in raw.scenery_group_links:
        act_id = (
            scenery_to_activity_id(talk_link.target_id, raw)
            if talk_link.target_id is not None
            else None
        )
        if talk_link.npc_ids:
            scenery_group_npcs_by_talk[talk_link.talk_id].extend(talk_link.npc_ids)
            if act_id is not None:
                activity_group_npcs_by_activity[act_id].extend(talk_link.npc_ids)
        if act_id is not None and (
            cand := _resolve_redacted_talk_candidate(
                standard_talks_by_id, talk_link.talk_id, "scenery"
            )
        ):
            cand.links.append(
                _RedactedLinkRef(
                    _PRIO_GROUP, "activity", act_id, talk_link.init_dialog, talk_link.perform_cfg
                )
            )
    for talk_link in raw.gadget_group_links:
        if (
            talk_link.target_id is not None
            and talk_link.target_id in raw.quests
            and (
                cand := _resolve_redacted_talk_candidate(
                    standard_talks_by_id, talk_link.talk_id, "gadget"
                )
            )
        ):
            cand.links.append(
                _RedactedLinkRef(
                    _PRIO_GROUP,
                    "quest",
                    talk_link.target_id,
                    talk_link.init_dialog,
                    talk_link.perform_cfg,
                )
            )
    for talk_link in raw.npc_group_links:
        if talk_link.npc_ids:
            npc_group_npcs_by_talk[talk_link.talk_id].extend(talk_link.npc_ids)
        elif talk_link.target_id is not None:
            npc_group_npcs_by_talk[talk_link.talk_id].append(talk_link.target_id)
    for talk_link in raw.blossom_group_links:
        if talk_link.npc_ids:
            blossom_group_npcs_by_talk[talk_link.talk_id].extend(talk_link.npc_ids)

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
                        standard_talks_by_id, talk_link.talk_id, "activity"
                    )
                )
            ):
                cand.links.append(
                    _RedactedLinkRef(
                        _PRIO_TALK_EXCEL,
                        "activity",
                        talk_link.target_id,
                        talk_link.init_dialog,
                        talk_link.perform_cfg,
                    )
                )
        elif talk_link.load_type == "TALK_STORYBOARD" and talk_link.anecdote_cond_ids:
            if cand := _resolve_redacted_talk_candidate(
                standard_talks_by_id, talk_link.talk_id, "anecdote"
            ):
                for anecdote_id in talk_link.anecdote_cond_ids:
                    if anecdote_id in raw.anecdotes:
                        cand.links.append(
                            _RedactedLinkRef(
                                _PRIO_TALK_EXCEL,
                                "anecdote",
                                anecdote_id,
                                talk_link.init_dialog,
                                talk_link.perform_cfg,
                            )
                        )
                    elif not cand.has_valid and cand.beta_missing_ids:
                        cand.links.append(
                            _RedactedLinkRef(
                                _PRIO_TALK_EXCEL,
                                "withheld_anecdote",
                                anecdote_id,
                                talk_link.init_dialog,
                                talk_link.perform_cfg,
                            )
                        )
                        if talk_link.npc_ids:
                            withheld_anec_npcs[anecdote_id].extend(talk_link.npc_ids)
        elif (
            talk_link.target_id is not None
            and talk_link.target_id in raw.quests
            and (
                cand := _resolve_redacted_talk_candidate(
                    standard_talks_by_id, talk_link.talk_id, "quest"
                )
            )
        ):
            cand.links.append(
                _RedactedLinkRef(
                    _PRIO_TALK_EXCEL,
                    "quest",
                    talk_link.target_id,
                    talk_link.init_dialog,
                    talk_link.perform_cfg,
                )
            )

    def resolve_talk_metadata_pairs(
        talk_id: int,
        quest_links: Sequence[dm.RawQuestTalkLink] = (),
        extra_npc_ids: Sequence[int] = (),
    ) -> tuple[tuple[str, str], ...]:
        if normalizer is None:
            return ()
        npc_ids: list[int] = []
        for qlink in quest_links:
            npc_ids.extend(qlink.npc_ids)
        npc_ids.extend(activity_group_npcs_by_talk.get(talk_id, ()))
        npc_ids.extend(scenery_group_npcs_by_talk.get(talk_id, ()))
        npc_ids.extend(npc_group_npcs_by_talk.get(talk_id, ()))
        npc_ids.extend(blossom_group_npcs_by_talk.get(talk_id, ()))
        npc_ids.extend(talk_excel_npcs_by_talk.get(talk_id, ()))
        npc_ids.extend(extra_npc_ids)
        if not npc_ids:
            return ()
        pairs = _resolve_npc_pairs(dict.fromkeys(npc_ids), raw.npcs, normalizer)
        return tuple(sorted(pairs))

    redacted_gd_nodes: dict[int, dm.RawDialogNode] = {
        node.id: node
        for node in raw.global_dialog_nodes
        if node.content_hash is not None
        and not is_valid(node.content_hash)
        and (node.id in beta_node_ids or has_beta_quests)
    }
    redacted_rem_by_id: dict[int, dm.RawReminder] = {
        rem.id: rem
        for rem in raw.reminders
        if rem.content_hash is not None
        and not is_valid(rem.content_hash)
        and (rem.id in beta_reminder_ids or has_beta_quests)
    }
    claimed_redacted_gd: set[int] = set()
    claimed_redacted_rem: set[int] = set()
    redacted_nodes: dict[str, set[tuple[int, int]]] = defaultdict(set)
    redacted_talks: dict[str, list[RedactedTalkCandidate]] = defaultdict(list)

    redacted_quest_std_talks: dict[int, list[_RedactedTalk]] = defaultdict(list)
    for entry in standard_talks:
        if any(ref.target_kind in ("anecdote", "withheld_anecdote") for ref in entry.links):
            continue
        for qid in {ref.target_id for ref in entry.links if ref.target_kind == "quest"}:
            redacted_quest_std_talks[qid].append(entry)

    standalone_redacted_qdialogs: list[_RedactedQuestDialog] = []
    for quest_id in sorted(raw.quest_binoutputs):
        if quest_id not in raw.quests:
            continue
        qbin = raw.quest_binoutputs[quest_id]
        is_full_beta_quest = quest_id in full_beta_quest_ids
        q_redacted_ids = frozenset(
            node.id
            for node in qbin.dialog_list
            if node.content_hash is not None
            and not is_valid(node.content_hash)
            and (node.id in beta_node_ids or is_full_beta_quest)
        )
        if not q_redacted_ids:
            continue
        q_std_entries = redacted_quest_std_talks.get(quest_id, ())
        q_std_eids = {entry.entry_id for entry in q_std_entries}
        rtalk_by_node: dict[int, set[int]] = defaultdict(set)
        rtalk_outgoing_to: dict[int, set[int]] = defaultdict(set)
        rtalk_by_init: dict[int, set[int]] = defaultdict(set)
        for entry in q_std_entries:
            for node in entry.nodes:
                rtalk_by_node[node.id].add(entry.entry_id)
                for nxt in node.next_dialogs:
                    rtalk_outgoing_to[nxt].add(entry.entry_id)
        for qtalk in qbin.talks:
            if (
                qtalk.init_dialog is not None
                and (
                    cand := _resolve_redacted_talk_candidate(
                        standard_talks_by_id, qtalk.talk_id, "quest"
                    )
                )
                is not None
                and cand.entry_id in q_std_eids
            ):
                rtalk_by_init[qtalk.init_dialog].add(cand.entry_id)

        for comp_nodes, comp_nonempty in partition_dialog_components(
            qbin.dialog_list, q_redacted_ids
        ):
            comp_all_ids = {node.id for node in comp_nodes}
            adj_eids: set[int] = set()
            preceding_eids: set[int] = set()
            for nid in comp_all_ids:
                if init_hits := rtalk_by_init.get(nid):
                    adj_eids.update(init_hits)
                    preceding_eids.update(init_hits)
                if in_hits := rtalk_outgoing_to.get(nid):
                    adj_eids.update(in_hits)
            for node in comp_nodes:
                for nxt in node.next_dialogs:
                    if out_hits := rtalk_by_node.get(nxt):
                        adj_eids.update(out_hits)
                        preceding_eids.update(out_hits)
            if len(adj_eids) == 1:
                target_eid = next(iter(adj_eids))
                target_entry = standard_by_entry_id[target_eid]
                existing_ids = {node.id for node in target_entry.nodes}
                extra_nodes = tuple(node for node in comp_nodes if node.id not in existing_ids)
                if extra_nodes:
                    if target_eid in preceding_eids:
                        target_entry.nodes = (*extra_nodes, *target_entry.nodes)
                    else:
                        target_entry.nodes = (*target_entry.nodes, *extra_nodes)
                    for node in extra_nodes:
                        rtalk_by_node[node.id].add(target_eid)
                        for nxt in node.next_dialogs:
                            rtalk_outgoing_to[nxt].add(target_eid)
                target_entry.all_missing_ids = target_entry.all_missing_ids | comp_nonempty
                comp_beta = frozenset(nid for nid in comp_nonempty if nid in beta_node_ids)
                if comp_beta:
                    target_entry.beta_missing_ids = target_entry.beta_missing_ids | comp_beta
                continue
            standalone_redacted_qdialogs.append(
                _RedactedQuestDialog(
                    quest_id=quest_id,
                    nodes=comp_nodes,
                    redacted_node_ids=comp_nonempty,
                )
            )

    if raw.codex_quests:
        talks_by_missing_node: dict[int, list[_RedactedTalk]] = defaultdict(list)
        for entry in standard_talks:
            for nid in entry.all_missing_ids:
                talks_by_missing_node[nid].append(entry)
        for entry in free_group_talks:
            if entry.talk_id >= 1000:
                for nid in entry.all_missing_ids:
                    talks_by_missing_node[nid].append(entry)
        qdialogs_by_quest_node: dict[tuple[int, int], list[_RedactedQuestDialog]] = defaultdict(
            list
        )
        for qd in standalone_redacted_qdialogs:
            for nid in qd.redacted_node_ids:
                qdialogs_by_quest_node[(qd.quest_id, nid)].append(qd)

        for quest_id in sorted(raw.codex_quests):
            if quest_id not in raw.quests:
                continue
            is_full_beta_quest = quest_id in full_beta_quest_ids
            codex_quest = raw.codex_quests[quest_id]
            block_talk_hits: list[list[_RedactedTalk]] = []
            block_qd_hits: list[list[_RedactedQuestDialog]] = []
            block_std_tids: list[list[int]] = []
            block_gd_items: list[list[tuple[int, int, tuple[int, ...], list[int]]]] = []
            block_rem_items: list[list[tuple[int, int, tuple[int, ...], list[int]]]] = []

            for sub_idx, codex_sub in enumerate(codex_quest.subquests):
                talk_hits: list[_RedactedTalk] = []
                qd_hits: list[_RedactedQuestDialog] = []
                std_tids: list[int] = []
                gd_items: list[tuple[int, int, tuple[int, ...], list[int]]] = []
                rem_items: list[tuple[int, int, tuple[int, ...], list[int]]] = []
                for item_order, item in enumerate(codex_sub.items):
                    item_gd: list[int] = []
                    item_rem: list[int] = []
                    for dlg in item.dialogs:
                        if dlg.is_reminder:
                            if (
                                dlg.sound_id in redacted_rem_by_id
                                and dlg.sound_id not in claimed_redacted_rem
                                and (dlg.sound_id in beta_reminder_ids or is_full_beta_quest)
                            ):
                                item_rem.append(dlg.sound_id)
                            continue
                        if matched_qds := qdialogs_by_quest_node.get((quest_id, dlg.sound_id)):
                            for qd in matched_qds:
                                if qd.codex_order is None:
                                    qd.codex_order = (sub_idx, item_order)
                                qd_hits.append(qd)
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
                            if already_in_quest:
                                targets = already_in_quest
                            elif unlinked := [entry for entry in matched if not entry.links]:
                                chosen = min(
                                    unlinked,
                                    key=lambda item_t: (
                                        _TALK_LANE_RANK[item_t.talk_lane],
                                        -len(item_t.all_missing_ids),
                                        item_t.talk_id,
                                        item_t.source_paths[0],
                                    ),
                                )
                                chosen.links.append(
                                    _RedactedLinkRef(_PRIO_CODEX_QUEST, "quest", quest_id)
                                )
                                targets = [chosen]
                            else:
                                targets = []
                            for target in targets:
                                target.codex_pos_by_quest.setdefault(
                                    quest_id, (sub_idx, item_order)
                                )
                                talk_hits.append(target)
                                if target.talk_lane == "standard":
                                    std_tids.append(target.talk_id)
                        elif (
                            dlg.sound_id in redacted_gd_nodes
                            and dlg.sound_id not in claimed_redacted_gd
                            and (dlg.sound_id in beta_node_ids or is_full_beta_quest)
                        ):
                            item_gd.append(dlg.sound_id)
                    if item_gd:
                        gd_items.append((item_order, item.item_id, item.next_item_ids, item_gd))
                    if item_rem:
                        rem_items.append((item_order, item.item_id, item.next_item_ids, item_rem))
                block_talk_hits.append(talk_hits)
                block_qd_hits.append(qd_hits)
                block_std_tids.append(std_tids)
                block_gd_items.append(gd_items)
                block_rem_items.append(rem_items)

            codex_block_subs = resolve_codex_block_subquests(raw, quest_id, block_std_tids)
            for sub_idx, (talk_hits, qd_hits, gd_items, rem_items) in enumerate(
                zip(block_talk_hits, block_qd_hits, block_gd_items, block_rem_items, strict=True)
            ):
                matched_sub_id = codex_block_subs[sub_idx]
                if matched_sub_id is not None:
                    for target in talk_hits:
                        target.codex_sub_by_quest.setdefault(quest_id, matched_sub_id)
                    for qd in qd_hits:
                        if qd.codex_sub_id is None:
                            qd.codex_sub_id = matched_sub_id

                for run in _partition_codex_runs(gd_items):
                    first_node_by_item = {
                        item_id: node_ids[0] for _, item_id, _, node_ids in run if node_ids
                    }
                    ordered_ids: list[int] = []
                    seen_ids: set[int] = set()
                    extra_next: dict[int, list[int]] = defaultdict(list)
                    for _, _, next_item_ids, node_ids in run:
                        unique_item_ids = [
                            nid for nid in dict.fromkeys(node_ids) if nid not in claimed_redacted_gd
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
                    claimed_redacted_gd.update(ordered_ids)
                    run_id_set = frozenset(ordered_ids)
                    augmented_nodes: list[dm.RawDialogNode] = []
                    for nid in ordered_ids:
                        orig = redacted_gd_nodes[nid]
                        merged_next = [
                            target for target in orig.next_dialogs if target in run_id_set
                        ]
                        for target in extra_next.get(nid, ()):
                            if target in run_id_set and target not in merged_next:
                                merged_next.append(target)
                        augmented_nodes.append(
                            msgspec.structs.replace(orig, next_dialogs=tuple(merged_next))
                        )
                    cid = f"quest:{quest_id}"
                    redacted_nodes[cid].update((VOICE_NS_DIALOG, nid) for nid in ordered_ids)
                    redacted_talks[cid].append(
                        RedactedTalkCandidate(
                            collection_id=cid,
                            source_kind="global_dialog",
                            init_dialog_id=ordered_ids[0],
                            codex_sub_id=matched_sub_id,
                            codex_order=(sub_idx, run[0][0]),
                            nodes=tuple(augmented_nodes),
                            redacted_node_ids=run_id_set,
                        )
                    )

                for run in _partition_codex_runs(rem_items):
                    ordered_rem_ids: list[int] = []
                    seen_rems: set[int] = set()
                    for _, _, _, rem_ids in run:
                        for rid in rem_ids:
                            if rid not in claimed_redacted_rem and rid not in seen_rems:
                                seen_rems.add(rid)
                                ordered_rem_ids.append(rid)
                    if not ordered_rem_ids:
                        continue
                    claimed_redacted_rem.update(ordered_rem_ids)
                    run_rem_set = frozenset(ordered_rem_ids)
                    ordered_rems = tuple(
                        msgspec.structs.replace(
                            redacted_rem_by_id[rid],
                            next_reminder_id=(
                                ordered_rem_ids[idx + 1] if idx + 1 < len(ordered_rem_ids) else None
                            ),
                        )
                        for idx, rid in enumerate(ordered_rem_ids)
                    )
                    cid = f"quest:{quest_id}"
                    redacted_nodes[cid].update((VOICE_NS_REMINDER, rid) for rid in ordered_rem_ids)
                    redacted_talks[cid].append(
                        RedactedTalkCandidate(
                            collection_id=cid,
                            source_kind="reminder",
                            init_dialog_id=ordered_rem_ids[0],
                            codex_sub_id=matched_sub_id,
                            codex_order=(sub_idx, run[0][0]),
                            redacted_node_ids=run_rem_set,
                            reminders=ordered_rems,
                        )
                    )

    quest_linked_talk_ids: dict[int, set[int]] = defaultdict(set)
    quest_dropped_beta_talk_ids: dict[int, set[int]] = defaultdict(set)
    anecdote_dropped_beta_talk_ids: dict[int, set[int]] = defaultdict(set)
    activity_redacted_talk_ids: dict[int, set[int]] = defaultdict(set)
    withheld_anecdote_ids: set[int] = set()
    redacted_anecdote_ids: set[int] = set()
    redacted_activity_ids: set[int] = set()
    redacted_bounded_collections: set[str] = set()
    redacted_talk_type_collections: set[str] = set()
    quest_redacted_node_to_quests: dict[int, set[int]] = defaultdict(set)
    quest_existing_redacted_nodes: dict[int, set[int]] = defaultdict(set)

    for entry in npc_other_talks:
        if not entry.beta_missing_ids:
            continue
        npc_id = entry.talk_id
        if npc_id in raw.npcs:
            cid, _ = _route_npc_entity_collection(npc_id, raw)
            if cid.startswith("talk_type:"):
                redacted_talk_type_collections.add(cid)
            else:
                redacted_bounded_collections.add(cid)
            meta_pairs = (
                tuple(sorted(_resolve_npc_pairs((npc_id,), raw.npcs, normalizer)))
                if normalizer is not None
                else ()
            )
        else:
            cid = "talk_type:OTHER"
            redacted_talk_type_collections.add(cid)
            meta_pairs = ()
        redacted_nodes[cid].update((VOICE_NS_DIALOG, nid) for nid in entry.beta_missing_ids)
        redacted_talks[cid].append(
            RedactedTalkCandidate(
                collection_id=cid,
                source_kind="talk",
                talk_id=entry.talk_id,
                nodes=entry.nodes,
                redacted_node_ids=entry.beta_missing_ids,
                metadata_speaker_pairs=meta_pairs,
            )
        )

    def record_quest_redacted_nodes(quest_id: int, node_ids: AbstractSet[int]) -> None:
        quest_existing_redacted_nodes[quest_id].update(node_ids)
        for nid in node_ids:
            quest_redacted_node_to_quests[nid].add(quest_id)

    for entry in standard_talks:
        if not entry.links:
            continue
        entry.claimed = True
        active = (
            [ref for ref in entry.links if ref.priority <= _PRIO_GROUP]
            or [ref for ref in entry.links if ref.priority == _PRIO_FINISH_COND]
            or [ref for ref in entry.links if ref.priority == _PRIO_TALK_EXCEL]
            or entry.links
        )
        best_by_target: dict[
            tuple[_RedactedTargetKind, int], tuple[int, int | None, str | None]
        ] = {}
        for ref in sorted(
            active, key=lambda r: (r.priority, 0 if r.init_dialog is not None else 1)
        ):
            tkey = (ref.target_kind, ref.target_id)
            if tkey not in best_by_target:
                best_by_target[tkey] = (ref.priority, ref.init_dialog, ref.perform_cfg)
            else:
                prev_prio, prev_init, prev_perf = best_by_target[tkey]
                best_by_target[tkey] = (
                    prev_prio,
                    prev_init if prev_init is not None else ref.init_dialog,
                    prev_perf or ref.perform_cfg,
                )
        target_kind, target_id = min(
            best_by_target,
            key=lambda item: (
                _REDACTED_TARGET_RANK[item[0]],
                best_by_target[item][0],
                item[1],
            ),
        )
        _, init_dlg, perf_cfg = best_by_target[(target_kind, target_id)]
        if target_kind == "quest":
            record_quest_redacted_nodes(target_id, entry.all_missing_ids)
            effective = (
                entry.all_missing_ids
                if target_id in full_beta_quest_ids
                else entry.beta_missing_ids
            )
            if not effective:
                continue
            cid = f"quest:{target_id}"
            redacted_nodes[cid].update((VOICE_NS_DIALOG, nid) for nid in effective)
            quest_linked_talk_ids[target_id].add(entry.talk_id)
            if not entry.has_valid:
                quest_dropped_beta_talk_ids[target_id].add(entry.talk_id)
            q_links = tuple(entry.quest_links_by_quest.get(target_id, ()))
            redacted_talks[cid].append(
                RedactedTalkCandidate(
                    collection_id=cid,
                    source_kind="talk",
                    talk_id=entry.talk_id,
                    init_dialog_id=init_dlg,
                    quest_links=q_links,
                    finish_sub_ids=tuple(sorted(entry.finish_subs_by_quest.get(target_id, ()))),
                    codex_sub_id=entry.codex_sub_by_quest.get(target_id),
                    codex_order=entry.codex_pos_by_quest.get(target_id),
                    nodes=entry.nodes,
                    redacted_node_ids=effective,
                    metadata_speaker_pairs=resolve_talk_metadata_pairs(entry.talk_id, q_links),
                    perform_cfg=perf_cfg,
                )
            )
        elif target_kind == "anecdote":
            if not entry.beta_missing_ids:
                continue
            cid = f"anecdote:{target_id}"
            redacted_nodes[cid].update((VOICE_NS_DIALOG, nid) for nid in entry.beta_missing_ids)
            redacted_anecdote_ids.add(target_id)
            if not entry.has_valid:
                anecdote_dropped_beta_talk_ids[target_id].add(entry.talk_id)
            redacted_talks[cid].append(
                RedactedTalkCandidate(
                    collection_id=cid,
                    source_kind="talk",
                    talk_id=entry.talk_id,
                    init_dialog_id=init_dlg,
                    nodes=entry.nodes,
                    redacted_node_ids=entry.beta_missing_ids,
                    metadata_speaker_pairs=resolve_talk_metadata_pairs(entry.talk_id),
                    perform_cfg=perf_cfg,
                )
            )
        elif target_kind == "withheld_anecdote":
            if not entry.beta_missing_ids or entry.has_valid:
                continue
            cid = f"anecdote:{target_id}"
            redacted_nodes[cid].update((VOICE_NS_DIALOG, nid) for nid in entry.beta_missing_ids)
            withheld_anecdote_ids.add(target_id)
            redacted_talks[cid].append(
                RedactedTalkCandidate(
                    collection_id=cid,
                    source_kind="talk",
                    talk_id=entry.talk_id,
                    init_dialog_id=init_dlg,
                    nodes=entry.nodes,
                    redacted_node_ids=entry.beta_missing_ids,
                    metadata_speaker_pairs=resolve_talk_metadata_pairs(entry.talk_id),
                    perform_cfg=perf_cfg,
                )
            )
        elif target_kind == "activity":
            if not entry.beta_missing_ids:
                continue
            cid = f"activity_talk:{target_id}"
            redacted_nodes[cid].update((VOICE_NS_DIALOG, nid) for nid in entry.beta_missing_ids)
            redacted_activity_ids.add(target_id)
            activity_redacted_talk_ids[target_id].add(entry.talk_id)
            redacted_talks[cid].append(
                RedactedTalkCandidate(
                    collection_id=cid,
                    source_kind="talk",
                    talk_id=entry.talk_id,
                    init_dialog_id=init_dlg,
                    nodes=entry.nodes,
                    redacted_node_ids=entry.beta_missing_ids,
                    metadata_speaker_pairs=resolve_talk_metadata_pairs(entry.talk_id),
                    perform_cfg=perf_cfg,
                )
            )

    def emit_entity_or_pool_redacted(
        entry: _RedactedTalk,
        cid: str,
        init_dialog: int | None,
        extra_npc_ids: Sequence[int] = (),
        perform_cfg: str | None = None,
    ) -> None:
        entry.claimed = True
        if not entry.beta_missing_ids:
            return
        redacted_nodes[cid].update((VOICE_NS_DIALOG, nid) for nid in entry.beta_missing_ids)
        if cid.startswith("talk_type:"):
            redacted_talk_type_collections.add(cid)
        else:
            redacted_bounded_collections.add(cid)
        redacted_talks[cid].append(
            RedactedTalkCandidate(
                collection_id=cid,
                source_kind="talk",
                talk_id=entry.talk_id,
                init_dialog_id=init_dialog,
                nodes=entry.nodes,
                redacted_node_ids=entry.beta_missing_ids,
                metadata_speaker_pairs=resolve_talk_metadata_pairs(
                    entry.talk_id, extra_npc_ids=extra_npc_ids
                ),
                perform_cfg=perform_cfg,
            )
        )

    def emit_signal_route_redacted(
        entry: _RedactedTalk,
        signal_route: _SignalRoute,
        init_dialog: int | None,
        extra_npc_ids: Sequence[int] = (),
        perform_cfg: str | None = None,
    ) -> None:
        entry.claimed = True
        if signal_route.activity_id is not None:
            act_id = signal_route.activity_id
            if not entry.beta_missing_ids:
                return
            cid = signal_route.collection_id
            redacted_nodes[cid].update((VOICE_NS_DIALOG, nid) for nid in entry.beta_missing_ids)
            redacted_activity_ids.add(act_id)
            activity_redacted_talk_ids[act_id].add(entry.talk_id)
            if extra_npc_ids:
                activity_group_npcs_by_activity[act_id].extend(extra_npc_ids)
            redacted_talks[cid].append(
                RedactedTalkCandidate(
                    collection_id=cid,
                    source_kind="talk",
                    talk_id=entry.talk_id,
                    init_dialog_id=init_dialog,
                    nodes=entry.nodes,
                    redacted_node_ids=entry.beta_missing_ids,
                    metadata_speaker_pairs=resolve_talk_metadata_pairs(
                        entry.talk_id, extra_npc_ids=extra_npc_ids
                    ),
                    perform_cfg=perform_cfg,
                )
            )
            return
        if signal_route.quest_id is not None:
            target_qid = signal_route.quest_id
            record_quest_redacted_nodes(target_qid, entry.all_missing_ids)
            effective = (
                entry.all_missing_ids
                if target_qid in full_beta_quest_ids
                else entry.beta_missing_ids
            )
            if not effective:
                return
            cid = signal_route.collection_id
            redacted_nodes[cid].update((VOICE_NS_DIALOG, nid) for nid in effective)
            quest_linked_talk_ids[target_qid].add(entry.talk_id)
            if not entry.has_valid:
                quest_dropped_beta_talk_ids[target_qid].add(entry.talk_id)
            redacted_talks[cid].append(
                RedactedTalkCandidate(
                    collection_id=cid,
                    source_kind="talk",
                    talk_id=entry.talk_id,
                    init_dialog_id=init_dialog,
                    explicit_sub_id=signal_route.explicit_sub_id,
                    nodes=entry.nodes,
                    redacted_node_ids=effective,
                    metadata_speaker_pairs=resolve_talk_metadata_pairs(
                        entry.talk_id, extra_npc_ids=extra_npc_ids
                    ),
                    perform_cfg=perform_cfg,
                )
            )

    for talk_link in raw.furniture_group_links:
        furn_id = talk_link.target_id
        if furn_id is None or furn_id not in raw.homeworld_furniture:
            continue
        entry = _resolve_redacted_talk_candidate(
            standard_talks_by_id, talk_link.talk_id, "furniture"
        )
        if entry is None or entry.claimed:
            continue
        emit_entity_or_pool_redacted(entry, f"homeworld:furniture:{furn_id}", talk_link.init_dialog)

    rc_by_npc, gcg_by_npc = _compute_npc_group_mode_closures(raw.npc_group_links, raw.npcs.keys())
    redacted_npc_links: dict[int, dict[int, dm.RawTalkLink]] = defaultdict(dict)
    for talk_link in raw.npc_group_links:
        npc_id = talk_link.target_id
        if npc_id is None or npc_id not in raw.npcs:
            continue
        entry = _resolve_redacted_talk_candidate(standard_talks_by_id, talk_link.talk_id, "npc")
        if entry is None or entry.claimed:
            continue
        redacted_npc_links[entry.entry_id].setdefault(npc_id, talk_link)

    deferred_redacted_npcs: list[tuple[_RedactedTalk, int, dm.RawTalkLink]] = []
    for entry_id, npc_links in redacted_npc_links.items():
        entry = standard_by_entry_id[entry_id]
        primary_npc_id, pool = _select_primary_npc_id(entry.nodes, None, npc_links, raw.npcs)
        primary_link = npc_links[primary_npc_id]
        if primary_npc_id in raw.homeworld_npcs:
            emit_entity_or_pool_redacted(
                entry,
                f"homeworld:{primary_npc_id}",
                primary_link.init_dialog,
                (primary_npc_id,),
                primary_link.perform_cfg,
            )
            continue
        if entry.talk_id in rc_by_npc.get(primary_npc_id, ()):
            emit_entity_or_pool_redacted(
                entry,
                f"role_combat:{primary_npc_id}",
                primary_link.init_dialog,
                (primary_npc_id,),
                primary_link.perform_cfg,
            )
            continue
        if entry.talk_id in gcg_by_npc.get(primary_npc_id, ()):
            emit_entity_or_pool_redacted(
                entry,
                f"gcg:{primary_npc_id}",
                primary_link.init_dialog,
                (primary_npc_id,),
                primary_link.perform_cfg,
            )
            continue
        if (
            signal_route := _route_npc_group_signal(
                primary_link, raw.npcs[primary_npc_id], pool, raw, subquest_to_quest
            )
        ) is not None:
            emit_signal_route_redacted(
                entry,
                signal_route,
                primary_link.init_dialog,
                (primary_npc_id,),
                primary_link.perform_cfg,
            )
            continue
        deferred_redacted_npcs.append((entry, primary_npc_id, primary_link))

    sorted_redacted_gadgets = sorted(
        (
            link
            for link in raw.gadget_group_links
            if link.target_id is None or link.target_id not in raw.quests
        ),
        key=lambda item: (
            item.talk_id,
            item.group_id if item.group_id is not None else _MISSING_SORT_INT,
            item.config_id if item.config_id is not None else _MISSING_SORT_INT,
        ),
    )
    fallback_redacted_gadgets: list[dm.RawTalkLink] = []
    for talk_link in sorted_redacted_gadgets:
        entry = _resolve_redacted_talk_candidate(standard_talks_by_id, talk_link.talk_id, "gadget")
        if entry is None or entry.claimed:
            continue
        if (
            signal_route := _route_gadget_group_signal(talk_link, raw, subquest_to_quest)
        ) is not None:
            emit_signal_route_redacted(
                entry, signal_route, talk_link.init_dialog, perform_cfg=talk_link.perform_cfg
            )
        else:
            fallback_redacted_gadgets.append(talk_link)

    for talk_link in sorted(raw.blossom_group_links, key=operator.attrgetter("talk_id")):
        entry = _resolve_redacted_talk_candidate(standard_talks_by_id, talk_link.talk_id, "blossom")
        if entry is None or entry.claimed:
            continue
        valid_npcs = [nid for nid in talk_link.npc_ids if nid in raw.npcs]
        non_paimon = [nid for nid in valid_npcs if nid != PAIMON_NPC_ID]
        chosen_pool = non_paimon or valid_npcs
        if not chosen_pool:
            continue
        cid, _ = _route_npc_entity_collection(chosen_pool[0], raw)
        emit_entity_or_pool_redacted(
            entry, cid, talk_link.init_dialog, (chosen_pool[0],), talk_link.perform_cfg
        )

    for entry, primary_npc_id, primary_link in deferred_redacted_npcs:
        if entry.claimed:
            continue
        cid, _ = _route_npc_entity_collection(primary_npc_id, raw)
        emit_entity_or_pool_redacted(
            entry, cid, primary_link.init_dialog, (primary_npc_id,), primary_link.perform_cfg
        )

    for talk_link in fallback_redacted_gadgets:
        entry = _resolve_redacted_talk_candidate(standard_talks_by_id, talk_link.talk_id, "gadget")
        if entry is None or entry.claimed:
            continue
        emit_entity_or_pool_redacted(
            entry, "talk_type:GADGET", talk_link.init_dialog, perform_cfg=talk_link.perform_cfg
        )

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
            record_quest_redacted_nodes(quest_id, all_missing)
            effective = all_missing if quest_id in full_beta_quest_ids else beta_missing
            if effective:
                cid = f"quest:{quest_id}"
                redacted_nodes[cid].update((VOICE_NS_DIALOG, nid) for nid in effective)
                quest_linked_talk_ids[quest_id].add(talk.talk_id)
                if not any(is_valid(node.content_hash) for node in talk.dialog_list):
                    quest_dropped_beta_talk_ids[quest_id].add(talk.talk_id)
                redacted_talks[cid].append(
                    RedactedTalkCandidate(
                        collection_id=cid,
                        source_kind="talk",
                        talk_id=talk.talk_id,
                        coop_sub_id=talk.coop_sub_id,
                        nodes=talk.dialog_list,
                        redacted_node_ids=effective,
                        metadata_speaker_pairs=resolve_talk_metadata_pairs(talk.talk_id),
                    )
                )
        elif beta_missing:
            cid = "talk_type:OTHER"
            redacted_nodes[cid].update((VOICE_NS_DIALOG, nid) for nid in beta_missing)
            redacted_talk_type_collections.add(cid)
            redacted_talks[cid].append(
                RedactedTalkCandidate(
                    collection_id=cid,
                    source_kind="talk",
                    talk_id=talk.talk_id,
                    coop_sub_id=talk.coop_sub_id,
                    nodes=talk.dialog_list,
                    redacted_node_ids=beta_missing,
                    metadata_speaker_pairs=resolve_talk_metadata_pairs(talk.talk_id),
                )
            )

    for qd in standalone_redacted_qdialogs:
        record_quest_redacted_nodes(qd.quest_id, qd.redacted_node_ids)
        cid = f"quest:{qd.quest_id}"
        redacted_nodes[cid].update((VOICE_NS_DIALOG, nid) for nid in qd.redacted_node_ids)
        redacted_talks[cid].append(
            RedactedTalkCandidate(
                collection_id=cid,
                source_kind="quest_dialog",
                codex_sub_id=qd.codex_sub_id,
                codex_order=qd.codex_order,
                nodes=qd.nodes,
                redacted_node_ids=qd.redacted_node_ids,
            )
        )

    codex_sound_to_quests = _build_codex_sound_to_quests(raw)
    for entry in standard_talks:
        if entry.claimed or not _is_cutscene_talk(entry.source_paths):
            continue
        cs_node_ids = frozenset(node.id for node in entry.nodes if node.content_hash is not None)
        target_qid, explicit_sub_id = _resolve_cutscene_quest(
            entry.talk_id,
            cs_node_ids,
            raw,
            codex_sound_to_quests=codex_sound_to_quests,
            quest_node_to_quests=quest_redacted_node_to_quests,
            subquest_to_quest=subquest_to_quest,
        )
        if target_qid is None:
            continue
        entry.claimed = True
        effective = (
            entry.all_missing_ids if target_qid in full_beta_quest_ids else entry.beta_missing_ids
        )
        if not effective or effective <= quest_existing_redacted_nodes.get(target_qid, set()):
            continue
        record_quest_redacted_nodes(target_qid, effective)
        cid = f"quest:{target_qid}"
        redacted_nodes[cid].update((VOICE_NS_DIALOG, nid) for nid in effective)
        quest_linked_talk_ids[target_qid].add(entry.talk_id)
        if not entry.has_valid:
            quest_dropped_beta_talk_ids[target_qid].add(entry.talk_id)
        redacted_talks[cid].append(
            RedactedTalkCandidate(
                collection_id=cid,
                source_kind="talk",
                talk_id=entry.talk_id,
                explicit_sub_id=explicit_sub_id,
                nodes=entry.nodes,
                redacted_node_ids=effective,
                metadata_speaker_pairs=resolve_talk_metadata_pairs(entry.talk_id),
            )
        )

    (
        quest_sub_ids_by_quest,
        quest_talks_to_quests,
        activity_group_to_acts,
        npc_visible_by_talk,
    ) = _build_free_group_indexes(raw)
    for entry in free_group_talks:
        fg_node_ids = frozenset(node.id for node in entry.nodes if node.content_hash is not None)
        codex_fg_qid = next(
            (ref.target_id for ref in entry.links if ref.target_kind == "quest"), None
        )
        if codex_fg_qid is not None:
            owner_cid: str | None = f"quest:{codex_fg_qid}"
            fg_qid: int | None = codex_fg_qid
            fg_act_id: int | None = None
            fg_sub_id = _infer_free_group_sub_id(
                fg_node_ids, quest_sub_ids_by_quest.get(codex_fg_qid, frozenset())
            )
        else:
            owner_cid, fg_qid, fg_act_id, fg_sub_id = _resolve_free_group_owner(
                entry.talk_id,
                fg_node_ids,
                raw,
                subquest_to_quest=subquest_to_quest,
                quest_sub_ids_by_quest=quest_sub_ids_by_quest,
                codex_sound_to_quests=codex_sound_to_quests,
                quest_talks_to_quests=quest_talks_to_quests,
                activity_group_to_acts=activity_group_to_acts,
                npc_visible_by_talk=npc_visible_by_talk,
            )
        if fg_qid is not None:
            effective = (
                entry.all_missing_ids if fg_qid in full_beta_quest_ids else entry.beta_missing_ids
            )
            if effective and not (effective <= quest_existing_redacted_nodes.get(fg_qid, set())):
                cid = f"quest:{fg_qid}"
                redacted_nodes[cid].update((VOICE_NS_DIALOG, nid) for nid in effective)
                redacted_talks[cid].append(
                    RedactedTalkCandidate(
                        collection_id=cid,
                        source_kind="talk",
                        is_narrator=True,
                        talk_id=entry.talk_id,
                        weak_sub_id=fg_sub_id,
                        codex_sub_id=entry.codex_sub_by_quest.get(fg_qid),
                        codex_order=entry.codex_pos_by_quest.get(fg_qid),
                        nodes=entry.nodes,
                        redacted_node_ids=effective,
                    )
                )
        elif fg_act_id is not None:
            if entry.beta_missing_ids:
                cid = f"activity_talk:{fg_act_id}"
                redacted_nodes[cid].update((VOICE_NS_DIALOG, nid) for nid in entry.beta_missing_ids)
                redacted_activity_ids.add(fg_act_id)
                redacted_talks[cid].append(
                    RedactedTalkCandidate(
                        collection_id=cid,
                        source_kind="talk",
                        is_narrator=True,
                        talk_id=entry.talk_id,
                        nodes=entry.nodes,
                        redacted_node_ids=entry.beta_missing_ids,
                    )
                )
        elif owner_cid is not None:
            if entry.beta_missing_ids:
                redacted_nodes[owner_cid].update(
                    (VOICE_NS_DIALOG, nid) for nid in entry.beta_missing_ids
                )
                redacted_bounded_collections.add(owner_cid)
                redacted_talks[owner_cid].append(
                    RedactedTalkCandidate(
                        collection_id=owner_cid,
                        source_kind="talk",
                        is_narrator=True,
                        talk_id=entry.talk_id,
                        nodes=entry.nodes,
                        redacted_node_ids=entry.beta_missing_ids,
                    )
                )
        elif entry.beta_missing_ids:
            cid = "talk_type:NARRATOR"
            redacted_nodes[cid].update((VOICE_NS_DIALOG, nid) for nid in entry.beta_missing_ids)
            redacted_talk_type_collections.add(cid)
            redacted_talks[cid].append(
                RedactedTalkCandidate(
                    collection_id=cid,
                    source_kind="talk",
                    is_narrator=True,
                    talk_id=entry.talk_id,
                    nodes=entry.nodes,
                    redacted_node_ids=entry.beta_missing_ids,
                )
            )

    for entry in standard_talks:
        if entry.claimed or not entry.beta_missing_ids:
            continue
        cid = (
            "talk_type:GADGET"
            if _is_gadget_talk(entry.source_paths, entry.talk_type)
            else "talk_type:OTHER"
        )
        redacted_nodes[cid].update((VOICE_NS_DIALOG, nid) for nid in entry.beta_missing_ids)
        redacted_talk_type_collections.add(cid)
        redacted_talks[cid].append(
            RedactedTalkCandidate(
                collection_id=cid,
                source_kind="talk",
                talk_id=entry.talk_id,
                nodes=entry.nodes,
                redacted_node_ids=entry.beta_missing_ids,
                metadata_speaker_pairs=resolve_talk_metadata_pairs(entry.talk_id),
            )
        )

    unclaimed_gd_ids = frozenset(
        node_id
        for node_id in redacted_gd_nodes
        if node_id not in claimed_redacted_gd and node_id in beta_node_ids
    )
    has_redacted_global_dialog = bool(unclaimed_gd_ids)
    if unclaimed_gd_ids:
        redacted_nodes["global_dialog"].update((VOICE_NS_DIALOG, nid) for nid in unclaimed_gd_ids)
        redacted_talks["global_dialog"].append(
            RedactedTalkCandidate(
                collection_id="global_dialog",
                source_kind="global_dialog",
                nodes=raw.global_dialog_nodes,
                redacted_node_ids=unclaimed_gd_ids,
            )
        )

    unclaimed_rem_ids = frozenset(
        rem_id
        for rem_id in redacted_rem_by_id
        if rem_id not in claimed_redacted_rem and rem_id in beta_reminder_ids
    )
    has_redacted_reminder = bool(unclaimed_rem_ids)
    if unclaimed_rem_ids:
        redacted_nodes["reminder"].update((VOICE_NS_REMINDER, rid) for rid in unclaimed_rem_ids)
        redacted_talks["reminder"].append(
            RedactedTalkCandidate(
                collection_id="reminder",
                source_kind="reminder",
                redacted_node_ids=unclaimed_rem_ids,
                reminders=raw.reminders,
            )
        )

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
            elif prefix == "activity_talk":
                activity_id = int(rest)
                npc_ids = list(activity_group_npcs_by_activity.get(activity_id, ()))
                for tid in activity_redacted_talk_ids.get(activity_id, ()):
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
        redacted_talks_by_collection=_deduplicate_redacted_talks(
            redacted_talks, raw, is_valid=is_valid
        ),
        metadata_speakers_by_collection=metadata_speakers,
        withheld_anecdote_ids=frozenset(withheld_anecdote_ids),
        redacted_anecdote_ids=frozenset(redacted_anecdote_ids),
        redacted_activity_ids=frozenset(redacted_activity_ids),
        redacted_bounded_collections=frozenset(redacted_bounded_collections),
        redacted_talk_type_collections=frozenset(redacted_talk_type_collections),
        has_redacted_global_dialog=has_redacted_global_dialog,
        has_redacted_reminder=has_redacted_reminder,
    )
