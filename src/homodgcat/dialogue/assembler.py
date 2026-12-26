from __future__ import annotations

import itertools
import logging
import operator
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from typing import cast

import msgspec

from homodgcat.bundle import models as bm
from homodgcat.bundle.models import VOICE_NS_DIALOG, VOICE_NS_REMINDER
from homodgcat.config.models import SubstitutionTable
from homodgcat.core import types as ct
from homodgcat.dialogue import dedup_link as dl
from homodgcat.dialogue import models as dm
from homodgcat.dialogue import ordering as do
from homodgcat.dialogue import speakers as spk
from homodgcat.dialogue import voice as dv

logger = logging.getLogger(__name__)

type _Raw = dm.RawDialogueSnapshot
type _Base = dm.DialogueBaselineSnapshot
type _Res = dm.DialogueBuildResult
type _Conv = dl.CanonicalConversation
type _OLine = do.OrderedDialogLine
type _ORem = do.OrderedReminderLine
type _IntSet = AbstractSet[int]
type _DocMap = Mapping[str, int]
type _StrMap = Mapping[str, str]
type _SigKey = tuple[str | None, str | None, int | None, int | None]
type _ConvEx = tuple[str, int | None, tuple[str, str], str]
type _ExpandedRed = tuple[_Conv, list[_OLine] | None, list[_ORem] | None, int]

_QUEST_TYPE_TO_FAMILY: dict[str, ct.QuestFamily] = {f: f for f in ct.QUEST_FAMILIES}
_CHAPTER_STYLE_FAMILIES: dict[str, tuple[ct.QuestFamily, ...]] = {
    "CHAPTER_STYLE_TYPE_PERSONALLINE": ("LQ",),
    "CHAPTER_STYLE_TYPE_TRIBAL": ("LQ",),
    "CHAPTER_STYLE_TYPE_COOP_QUEST": ("LQ",),
    "CHAPTER_STYLE_TYPE_WORLD_QUEST_RANK_ZERO": ("WQ",),
    "CHAPTER_STYLE_TYPE_ACTIVITY_QUEST": ("EQ", "WQ"),
}
_COND_KIND_ORDER: dict[ct.ConditionBadgeKind, int] = {
    "quest_complete": 0,
    "quest_active": 1,
    "fetter_level": 2,
    "active_avatar": 3,
    "time_day": 4,
    "time_night": 5,
}
_DIRECT_COLL_KINDS: dict[str, ct.CollectionKind] = {
    k: k for k in ("quest", "anecdote", "activity_talk", "gcg", "npc")
}
_MISSING_SORT_ID = 1 << 62
_EMPTY_PAIR: tuple[str, str] = ("", "")
_DEF_EX: _ConvEx = ("", None, _EMPTY_PAIR, "")
_GET_TEXT_KEY = operator.attrgetter("text_key")
_GET_NODE_ID = operator.attrgetter("dialog_node_id")


@dataclass(slots=True)
class _QuestCtx:
    sorted_subs: list[dm.RawSubquest]
    has_desc: dict[int, bool]
    eff_orders: dict[int, int]
    codex_seq: list[int]
    vis_inputs: list[do.QuestConversationInput] = field(default_factory=list)
    vis_finish: dict[int, list[str]] = field(default_factory=dict)
    vis_sub_by_talk: dict[int, int] = field(default_factory=dict)


@dataclass(slots=True)
class _RedactedBuild:
    speakers: list[dm.SpeakerRecord]
    rcounts: dict[str, int] = field(default_factory=dict)
    fb_ids: dict[str, tuple[int, ...]] = field(default_factory=dict)
    cues: list[dm.RedactedVoiceCueRecord] = field(default_factory=list)
    talks: list[dm.RedactedTalkRecord] = field(default_factory=list)
    lines: list[dm.RedactedLineRecord] = field(default_factory=list)


@dataclass(slots=True, frozen=True)
class _Env:
    raw: _Raw
    norm: spk.SpeakerNormalizer
    vf_dlg: dict[int, str]
    vf_rem: dict[int, str]

    def voice_sig(
        self, sk: ct.ConversationSourceKind, nids: Iterable[int]
    ) -> do.VoiceSignature | None:
        fmap = self.vf_rem if sk == "reminder" else self.vf_dlg
        files = [sf for nid in nids if (sf := fmap.get(nid))] if fmap else []
        return do.build_voice_signature(files) if files else None

    def q_input(
        self, c: _Conv, qid: int, ck: str, init_id: int, nids: tuple[int, ...]
    ) -> do.QuestConversationInput:
        ia = self.raw.interaction_infos.get(c.perform_cfg) if c.perform_cfg else None
        h1 = (ck, c.source_kind, c.origin_kind == "narrator", c.talk_id, c.alias_talk_ids)
        h2 = (init_id, c.coop_sub_id, c.explicit_sub_id, c.weak_sub_id, c.is_post_subquest_hint)
        ql = tuple(c.quest_links_by_quest.get(qid, ()))
        h3 = (ql, c.codex_sub_by_quest.get(qid), c.codex_pos_by_quest.get(qid))
        vs, qbi = self.voice_sig(c.source_kind, nids), (ia.qbin_dialog_ids if ia else frozenset())
        return do.QuestConversationInput(*h1, *h2, *h3, c.owner_next_talks, nids, vs, qbi)

    def attr_quest(
        self,
        qid: int,
        q: _QuestCtx | None,
        ins: Sequence[do.QuestConversationInput],
        fin: Mapping[int, Sequence[str]],
    ) -> list[do.AttributedQuestConversation]:
        qb = self.raw.quest_binoutputs.get(qid)
        subs, desc, ords, cseq = (
            (q.sorted_subs, q.has_desc, q.eff_orders, q.codex_seq) if q else ((), None, None, ())
        )
        return do.attribute_and_order_quest_conversations(
            subs,
            ins,
            finish_cond_conv_map=fin,
            subquest_has_desc=desc,
            effective_sub_orders=ords,
            codex_sub_seq=cseq,
            quest_talks=qb.talks if qb else (),
            story_data=self.raw.story_quest_data.get(qid),
        )

    def order_dialog(self, c: _Conv) -> list[_OLine]:
        ia = self.raw.interaction_infos.get(c.perform_cfg) if c.perform_cfg else None
        init = c.default_init_dialog
        return do.order_dialog_nodes(
            c.nodes, c.nonempty_node_ids, init_dialog_id=init, interaction_info=ia
        )


def make_normalizer(
    rc: _StrMap | None,
    re_: _StrMap | None,
    mc: _StrMap | None,
    me: _StrMap | None,
    subs: SubstitutionTable | None,
) -> spk.SpeakerNormalizer:
    return spk.SpeakerNormalizer(
        raw_textmap_chs=rc or {},
        raw_textmap_en=re_ or {},
        manual_textmap_chs=mc,
        manual_textmap_en=me,
        substitutions=subs,
    )


def _order_reminders(rems: Sequence[dm.RawReminder]) -> list[_ORem]:
    ol = do.OrderedReminderLine
    return [
        ol(r, i, () if r.next_reminder_id is None else (r.next_reminder_id,))
        for i, r in enumerate(rems)
    ]


def _parse_collection_meta(cid: str) -> tuple[ct.CollectionKind, int, int | None]:
    pfx, sep, rest = cid.partition(":")
    if not sep:
        return ("global_dialog" if cid == "global_dialog" else "reminder", 0, None)
    if (direct := _DIRECT_COLL_KINDS.get(pfx)) is not None:
        return (direct, sid := int(rest), sid)
    if pfx == "homeworld":
        if rest.startswith("furniture:"):
            return ("homeworld", 1_000_000 + (fid := int(rest[10:])), fid)
        return ("homeworld", 100 + (nid := int(rest)), nid)
    if pfx == "role_combat":
        nid = int(rest)
        return ("role_combat", 0 if nid == dl.WOLFY_NPC_ID else nid, nid)
    return ("talk_type", dm.TALK_TYPE_SORT_ORDER.get(rest, 99), None)


def _coll_sort(cid: str) -> tuple[int, int, str]:
    kind, sort_order, _ = _parse_collection_meta(cid)
    return (ct.COLLECTION_KIND_ORDER[kind], sort_order, cid)


def _eff_init(conv: _Conv, ol: Sequence[_OLine]) -> int:
    init = conv.default_init_dialog
    return init if init is not None and init in conv.nonempty_node_ids else ol[0].node.id


def _conv_talk_ids(c: _Conv) -> tuple[int, ...]:
    return (c.talk_id, *c.alias_talk_ids) if c.talk_id is not None else c.alias_talk_ids


def _most_freq_pair(hashes: Iterable[int | None], norm: spk.SpeakerNormalizer) -> tuple[str, str]:
    counts = Counter(p for h in hashes if h is not None and any(p := norm.resolve_hash(h)))
    return min(counts.items(), key=lambda it: (-it[1], it[0]))[0] if counts else _EMPTY_PAIR


def _diff_locale(
    doc_id: int | None, base_id: int | None
) -> tuple[ct.ChangeKind | None, int | None]:
    if doc_id is None or base_id == doc_id:
        return None, None
    return ("added", None) if base_id is None else ("modified", base_id)


def _badge_sort_key(b: bm.StoredConditionBadge) -> tuple[int, int, int, str, str]:
    return (_COND_KIND_ORDER[b.kind], b.quest_id or 0, b.level or 0, b.label_chs, b.label_en)


def _select_chapter_primary_family(
    ch: dm.RawChapter,
    mids: Sequence[int],
    fams: Mapping[int, ct.QuestFamily],
    titles: Mapping[int, tuple[str, str]],
    ch_t: tuple[str, str],
) -> ct.QuestFamily:
    if ch.style == "CHAPTER_STYLE_TYPE_AQ":
        return "AQ"
    present = {fams[q] for q in mids}
    for pref in _CHAPTER_STYLE_FAMILIES.get(ch.style or "", ()):
        if pref in present:
            return pref
    c0, c1 = ch_t
    tf = {fams[q] for q in mids if (c0 and titles[q][0] == c0) or (c1 and titles[q][1] == c1)}
    if len(tf) == 1:
        return next(iter(tf))
    return min((ct.QUEST_FAMILY_PRIORITY[fams[q]], q, fams[q]) for q in mids)[2]


def _coll_title_desc(env: _Env, cid: str) -> tuple[tuple[str, str], tuple[str, str]]:
    raw, res = env.raw, env.norm.resolve_hash
    kind, _, sid = _parse_collection_meta(cid)
    if kind in ("global_dialog", "reminder", "talk_type"):
        lbl = {"global_dialog": "GlobalDialog", "reminder": "Reminder"}.get(kind, cid[10:])
        return (lbl, lbl), _EMPTY_PAIR
    if sid is None:
        return _EMPTY_PAIR, _EMPTY_PAIR
    if kind == "activity_talk":
        a = raw.activities.get(sid)
        return (res(a.name_hash) if a else _EMPTY_PAIR), _EMPTY_PAIR
    if kind == "anecdote":
        an = raw.anecdotes.get(sid)
        return (res(an.title_hash), res(an.desc_hash)) if an else (_EMPTY_PAIR, _EMPTY_PAIR)
    if kind == "homeworld" and cid.startswith("homeworld:furniture:"):
        f = raw.homeworld_furniture.get(sid)
        return (res(f.name_hash), res(f.desc_hash)) if f else (_EMPTY_PAIR, _EMPTY_PAIR)
    if kind in ("homeworld", "gcg", "role_combat", "npc"):
        if (n := raw.npcs.get(sid)) and (kind != "homeworld" or any(res(n.name_hash))):
            return res(n.name_hash), _EMPTY_PAIR
        hw = raw.homeworld_npcs.get(sid) if kind == "homeworld" else None
        if hw and hw.avatar_id and (av := raw.avatars.get(hw.avatar_id)):
            return res(av.name_hash), _EMPTY_PAIR
    return _EMPTY_PAIR, _EMPTY_PAIR


def _cond_badges_json(
    env: _Env,
    conds: Sequence[dm.RawBeginCond],
    comb: str | None,
    cid: str,
    sub_to_q: Mapping[int, int],
    q_titles: Mapping[int, tuple[str, str]],
) -> str:
    if not conds or (comb or "").strip() == "LOGIC_NOT":
        return ""
    mk, st_eq = bm.StoredConditionBadge, do.QUEST_COND_STATE_EQUAL
    st_u, st_f = do.QUEST_STATE_UNFINISHED, do.QUEST_STATE_FINISHED
    badges: set[bm.StoredConditionBadge] = set()
    for c in conds:
        if not c.param:
            continue
        cty, p0 = c.type, c.param[0].strip()
        p1 = c.param[1].strip() if len(c.param) >= 2 else ""
        if cty == st_eq and p1 in (st_u, st_f) and ct.is_ascii_int(p0):
            qid = sub_to_q.get(id0 := int(p0), id0)
            if qid in env.raw.quests and cid != f"quest:{qid}" and any(q_titles.get(qid, ())):
                k: ct.ConditionBadgeKind = "quest_complete" if p1 == st_f else "quest_active"
                badges.add(mk(kind=k, quest_id=qid))
        elif cty == "QUEST_COND_IS_DAYTIME" and p0 in ("0", "1"):
            badges.add(mk(kind="time_day" if p0 == "1" else "time_night"))
        elif cty in ("QUEST_COND_AVATAR_FETTER_GT", "QUEST_COND_AVATAR_FETTER_EQ"):
            if ct.is_ascii_int(p1):
                badges.add(mk(kind="fetter_level", level=int(p1) + int(cty.endswith("_GT"))))
        elif cty in ("QUEST_COND_PLAYER_CURRENT_AVATAR", "QUEST_COND_PLAYER_TEAM_CONTAINS_AVATAR"):
            av = env.raw.avatars.get(int(p0)) if ct.is_ascii_int(p0) and int(p0) > 0 else None
            c_l, e_l = env.norm.resolve_hash(av.name_hash) if av is not None else _EMPTY_PAIR
            badges.add(mk(kind="active_avatar", label_chs=c_l, label_en=e_l))
    return bm.encode_condition_badges(sorted(badges, key=_badge_sort_key)) if badges else ""


def _classify_redacted(
    env: _Env, olines: Sequence[_OLine] | None, orems: Sequence[_ORem] | None
) -> tuple[bool, list[tuple[str, str]]]:
    norm, npcs, gads = env.norm, env.raw.npcs, env.raw.gadgets
    rsig, has_unred = spk.resolve_line_signals, False
    pairs: list[tuple[str, str]] = []
    if orems is not None:
        for it in orems:
            sh = it.reminder.speaker_hash
            sig = rsig(norm, npcs, gads, spk.TALK_ROLE_REMINDER, None, None, None, sh)
            has_unred = has_unred or sig.primary is not None
            pairs.append(sig.primary or _EMPTY_PAIR)
        return has_unred, pairs
    assert olines is not None
    for it in olines:
        n = it.node
        rt, rid = n.talk_role_type, n.talk_role_id
        sig = rsig(norm, npcs, gads, rt, rid, n.role_name_hash, n.title_hash)
        pairs.append(sig.override if sig.override is not None else (sig.primary or _EMPTY_PAIR))
        is_p = rt == spk.TALK_ROLE_NPC and (rid or "").strip() == "1005" and sig.override is None
        if not is_p and (sig.override is not None or sig.primary is not None):
            has_unred = True
    return (True, pairs) if has_unred else (False, [_EMPTY_PAIR] * len(olines))


def _materialize_redacted(
    env: _Env, talks_by_coll: Mapping[str, Sequence[_Conv]], quest_ctxs: Mapping[int, _QuestCtx]
) -> tuple[list[dm.RedactedTalkRecord], list[dm.RedactedLineRecord]]:
    talks: list[dm.RedactedTalkRecord] = []
    lines: list[dm.RedactedLineRecord] = []
    for cid in sorted(talks_by_coll, key=_coll_sort):
        expanded: list[_ExpandedRed] = []
        for conv in talks_by_coll[cid]:
            sk = conv.source_kind
            if cid == "global_dialog" and sk == "global_dialog":
                cs = do.split_global_dialog_components(conv.nodes, conv.nonempty_node_ids)
                expanded.extend((conv, c, None, c[0].node.id) for c in cs if c)
            elif cid == "reminder" and sk == "reminder":
                rcs = do.split_reminder_components(conv.reminders, conv.nonempty_node_ids)
                expanded.extend((conv, None, c, c[0].reminder.id) for c in rcs if c)
            elif sk == "reminder":
                if rems := _order_reminders(conv.reminders):
                    expanded.append((conv, None, rems, rems[0].reminder.id))
            elif ol := env.order_dialog(conv):
                expanded.append((conv, ol, None, ol[0].node.id))
        if not expanded:
            continue
        ordered: list[tuple[_ExpandedRed, int | None]]
        if cid.startswith("quest:"):
            qid = int(cid[6:])
            qctx = quest_ctxs.get(qid)
            inputs = list(qctx.vis_inputs) if qctx else []
            fin: dict[int, list[str]] = defaultdict(list)
            for sid, ks in qctx.vis_finish.items() if qctx else ():
                fin[sid].extend(ks)
            exp_map: dict[str, _ExpandedRed] = {}
            for i, item in enumerate(expanded):
                c0, ol, orem, fid = item
                exp_map[rk := f"__redacted__:{i}"] = item
                nids = (
                    tuple(r.reminder.id for r in orem)
                    if orem
                    else tuple(d.node.id for d in ol or ())
                )
                inputs.append(env.q_input(c0, qid, rk, fid, nids))
                for sid in c0.finish_subs_by_quest.get(qid, ()):
                    fin[sid].append(rk)
            vis_sub = qctx.vis_sub_by_talk if qctx else {}
            ordered = []
            for a in env.attr_quest(qid, qctx, inputs, fin):
                if (item := exp_map.get(a.conv_key)) is None:
                    continue
                sid = a.subquest_id
                if sid is None:
                    sid = next((vis_sub[t] for t in _conv_talk_ids(item[0]) if t in vis_sub), None)
                ordered.append((item, sid))
        elif cid in ("global_dialog", "reminder"):
            ordered = [(item, None) for item in expanded]
        else:
            ranked = sorted(
                enumerate(expanded),
                key=lambda p: (
                    _MISSING_SORT_ID if p[1][0].talk_id is None else p[1][0].talk_id,
                    p[1][3],
                    p[0],
                ),
            )
            ordered = [(item, None) for _, item in ranked]
        for seq_idx, ((conv, ol, orem, _), sub_id) in enumerate(ordered):
            rt_id, is_rem = len(talks) + 1, orem is not None
            has_unred, spk_pairs = _classify_redacted(env, ol, orem)
            vmap, ns = (env.vf_rem, VOICE_NS_REMINDER) if is_rem else (env.vf_dlg, VOICE_NS_DIALOG)
            rows = (
                [(r.reminder.id, r.reminder.content_hash, r.next_reminder_ids) for r in orem]
                if orem is not None
                else [(d.node.id, d.node.content_hash, d.next_dialog_ids) for d in (ol or ())]
            )
            voiced = 0
            for l_idx, ((nid, ch, nxt), (sc, se)) in enumerate(zip(rows, spk_pairs, strict=True)):
                assert ch is not None
                voiced += nid in vmap
                nj = do.encode_dialog_id_list(nxt)
                lines.append(dm.RedactedLineRecord(rt_id, l_idx, ns, nid, str(ch), nj, sc, se))
            mp = conv.metadata_speaker_pairs if not is_rem and not has_unred else ()
            mc_j = bm.encode_str_list(sorted({c for c, _ in mp if c})) if mp else ""
            me_j = bm.encode_str_list(sorted({e for _, e in mp if e})) if mp else ""
            talks.append(
                dm.RedactedTalkRecord(
                    redacted_talk_id=rt_id,
                    collection_id=cid,
                    seq_idx=seq_idx,
                    subquest_id=sub_id,
                    source_kind="reminder" if is_rem else conv.source_kind,
                    talk_id=None if is_rem else conv.talk_id,
                    line_count=len(rows),
                    voiced_line_count=voiced,
                    has_unredacted_speakers=has_unred,
                    metadata_speakers_chs_json=mc_j,
                    metadata_speakers_en_json=me_j,
                )
            )
    return talks, lines


def _build_redacted(
    env: _Env,
    vh: _IntSet,
    bp: dm.BetaProvenance,
    idx: dl.LinkingIndexes,
    spks: list[dm.SpeakerRecord],
    lines: Sequence[dm.DialogueLineRecord],
    vc: AbstractSet[str],
    ve: Sequence[dm.DialogueVoiceEntry],
    q_ctxs: Mapping[int, _QuestCtx],
) -> _RedactedBuild:
    spk_pair = {r.speaker_id: (r.name_chs, r.name_en) for r in spks}
    real_pairs: dict[str, set[tuple[str, str]]] = defaultdict(set)
    real_sids: dict[str, set[int]] = defaultdict(set)
    for ln in lines:
        if (sid := ln.speaker_id) is not None:
            real_sids[ln.collection_id].add(sid)
            if (p := spk_pair.get(sid)) is not None:
                real_pairs[ln.collection_id].add(p)
    an = dl.analyze_redacted_beta_dialogue(env.raw, vh, bp, vc, env.norm, real_pairs, idx)
    nodes_by_c = an.redacted_nodes_by_collection
    if not nodes_by_c:
        return _RedactedBuild(spks)
    spks, raw_fb, _ = spk.resolve_metadata_fallback_speakers(
        spks, an.metadata_speakers_by_collection
    )
    fb_ids: dict[str, tuple[int, ...]] = {}
    for c, s in raw_fb.items():
        if r := tuple(x for x in s if x not in real_sids.get(c, ())):
            fb_ids[c] = r
    rcounts = {c: len(n) for c, n in nodes_by_c.items()}
    cues: list[dm.RedactedVoiceCueRecord] = []
    if vrefs := {(e.source_ns, e.dialog_node_id): e.refs for e in ve}:
        for cid in sorted(nodes_by_c, key=_coll_sort):
            cc: Counter[tuple[str, str]] = Counter()
            samp: dict[tuple[str, str], str] = {}
            for nk in sorted(nodes_by_c[cid]):
                sfs = [r.source_file for r in vrefs.get(nk, ())]
                for tk, sf in dv.extract_node_voice_cues(sfs).items():
                    cc[tk] += 1
                    if tk not in samp or sf < samp[tk]:
                        samp[tk] = sf
            for si, ((vd, vt), cnt) in enumerate(sorted(cc.items(), key=lambda x: (-x[1], x[0]))):
                cues.append(dm.RedactedVoiceCueRecord(cid, si, vd, vt, cnt, samp[(vd, vt)]))
    rtalks, rlines = _materialize_redacted(env, an.redacted_talks_by_collection, q_ctxs)
    return _RedactedBuild(spks, rcounts, fb_ids, cues, rtalks, rlines)


def _aggregate_activities(
    env: _Env,
    all_qids: Sequence[int],
    ord_ch_qs: Mapping[int, Sequence[int]],
    q_ch: Mapping[int, int],
    convs_by_cid: Mapping[str, Sequence[_Conv]],
    rcounts: Mapping[str, int],
) -> tuple[dict[int, int], list[dm.ActivityRecord], list[dm.ActivityLinkRecord]]:
    raw, qid_set = env.raw, set(all_qids)
    q_acts: dict[int, set[int]] = defaultdict(set)
    for qid in all_qids:
        if (aid := raw.quests[qid].activity_id) in raw.activities and aid is not None:
            q_acts[qid].add(aid)
        for c in convs_by_cid.get(f"quest:{qid}", ()):
            q_acts[qid].update(a for a in c.secondary_activity_ids if a in raw.activities)
    for aq in raw.activity_quests:
        if aq.activity_id in raw.activities:
            for qid in aq.quest_ids:
                if qid in qid_set:
                    q_acts[qid].add(aq.activity_id)
    primary: dict[int, int] = {}
    act_ch_qs: dict[tuple[int, int], set[int]] = defaultdict(set)
    links: set[tuple[int, ct.ActivityTargetKind, str]] = set()
    for qid in all_qids:
        if not (aids := q_acts.get(qid)):
            continue
        ra = raw.quests[qid].activity_id
        primary[qid] = ra if ra is not None and ra in aids else min(aids)
        if (ch := q_ch.get(qid)) is not None:
            for aid in aids:
                act_ch_qs[(aid, ch)].add(qid)
        else:
            links.update((aid, "quest", str(qid)) for aid in aids)
    for (aid, ch), lqs in act_ch_qs.items():
        if (m := ord_ch_qs.get(ch, ())) and len(lqs) == len(m):
            links.add((aid, "chapter", str(ch)))
        else:
            links.update((aid, "quest", str(q)) for q in lqs)
    for cid in itertools.chain(convs_by_cid, rcounts):
        if cid.startswith("activity_talk:") and (aid := int(cid[14:])) in raw.activities:
            links.add((aid, "activity_talk", cid))
    res = env.norm.resolve_hash
    aids_all = sorted({a for a, _, _ in links})
    acts = [dm.ActivityRecord(a, *res(raw.activities[a].name_hash)) for a in aids_all]
    return primary, acts, [dm.ActivityLinkRecord(a, k, t) for a, k, t in sorted(links)]


def compute_dialogue_changelog(
    collections: Sequence[dm.DialogueCollectionRecord],
    conversations: Sequence[dm.ConversationRecord],
    dialogue_lines: Sequence[dm.DialogueLineRecord],
    baseline: _Base | None,
    baseline_doc_id_by_key_chs: _DocMap | None = None,
    baseline_doc_id_by_key_en: _DocMap | None = None,
    voiced_line_ids: _IntSet | None = None,
    fallback_speaker_ids_by_collection: Mapping[str, Sequence[int]] | None = None,
    voice_entries: Sequence[dm.DialogueVoiceEntry] = (),
) -> tuple[
    list[dm.DialogueChangelogLineRecord],
    list[dm.DialogueChangelogCollectionRecord],
    list[dm.DialogueChangelogSpeakerRecord],
]:
    if baseline is None:
        return [], [], []
    b_dtk, b_rtk = baseline.dialog_text_keys, baseline.reminder_text_keys
    extra_rem = {n for sk, n in baseline.line_keys if sk == "reminder" and n not in b_rtk}
    extra_dlg = {n for sk, n in baseline.line_keys if sk != "reminder" and n not in b_dtk}
    has_extra = bool(extra_dlg or extra_rem)
    b_dlg, b_rem = b_dtk.get, b_rtk.get
    bdc, bde = baseline_doc_id_by_key_chs, baseline_doc_id_by_key_en
    b_chs, b_en = (bdc.get if bdc is not None else None), (bde.get if bde is not None else None)
    coll_ids = {c.collection_id for c in collections}
    conv_coll_get = {c.conversation_id: c.collection_id for c in conversations}.get
    rem_convs = {c.conversation_id for c in conversations if c.source_kind == "reminder"}
    has_rem = bool(rem_convs)

    cl_lines: list[dm.DialogueChangelogLineRecord] = []
    changed: list[tuple[dm.DialogueLineRecord, dm.DialogueChangelogLineRecord]] = []
    counts: dict[str, list[int]] = {}
    if isinstance(bdc, dict) and isinstance(bde, dict) and len(dialogue_lines) > 1000:
        btks = list(map(b_dlg, map(_GET_NODE_ID, dialogue_lines)))
        bc_g = cast("Callable[[str | None], int | None]", bdc.get)
        be_g = cast("Callable[[str | None], int | None]", bde.get)
        z = zip(dialogue_lines, btks, map(bc_g, btks), map(be_g, btks), strict=True)
        cands = [
            ln
            for ln, btk, bc, be in z
            if btk is None
            or (ln.doc_id_chs is not None and bc != ln.doc_id_chs)
            or (ln.doc_id_en is not None and be != ln.doc_id_en)
            or (has_rem and ln.conversation_id in rem_convs)
        ]
    else:
        cands = dialogue_lines
    for ln in cands:
        cid_k, nid, dc, de = ln.conversation_id, ln.dialog_node_id, ln.doc_id_chs, ln.doc_id_en
        is_rem = has_rem and cid_k in rem_convs
        btk = b_rem(nid) if is_rem else b_dlg(nid)
        if btk is not None:
            same_c = b_chs is None or dc is None or b_chs(btk) == dc
            same_e = b_en is None or de is None or b_en(btk) == de
            if same_c and same_e:
                continue
        if (cid := conv_coll_get(cid_k)) is None or cid not in coll_ids:
            continue
        kc = ke = oc = oe = None
        if btk is not None:
            if b_chs is not None and dc is not None:
                kc, oc = _diff_locale(dc, b_chs(btk))
            if b_en is not None and de is not None:
                ke, oe = _diff_locale(de, b_en(btk))
        elif not has_extra or nid not in (extra_rem if is_rem else extra_dlg):
            kc = "added" if dc is not None else None
            ke = "added" if de is not None else None
        if kc is None and ke is None:
            continue
        cnt = counts.setdefault(cid, [0, 0, 0, 0])
        if kc is not None:
            cnt[0 if kc == "added" else 2] += 1
        if ke is not None:
            cnt[1 if ke == "added" else 3] += 1
        cl = dm.DialogueChangelogLineRecord(ln.line_id, kc, ke, oc, oe)
        cl_lines.append(cl)
        changed.append((ln, cl))

    eff_voiced = voiced_line_ids
    if eff_voiced is None and voice_entries and changed:
        ch_k = {
            (has_rem and ln.conversation_id in rem_convs, ln.dialog_node_id) for ln, _ in changed
        }
        vh = {
            k
            for e in voice_entries
            if (k := (e.source_ns == VOICE_NS_REMINDER, e.dialog_node_id)) in ch_k
        }
        eff_voiced = {
            ln.line_id
            for ln, _ in changed
            if (has_rem and ln.conversation_id in rem_convs, ln.dialog_node_id) in vh
        }
    fb_map = fallback_speaker_ids_by_collection or {}
    cl_colls: list[dm.DialogueChangelogCollectionRecord] = []
    cl_fb: dict[str, list[int]] = {}
    b_colls = baseline.bounded_collection_ids
    for coll in collections:
        cid, rcnt = coll.collection_id, coll.redacted_line_count
        if (cnt := counts.get(cid)) is None and not rcnt:
            continue
        nc, ne, mc, me = cnt if cnt is not None else (0, 0, 0, 0)
        is_new = coll.kind in ct.BOUNDED_COLLECTION_KINDS and cid not in b_colls
        cl_colls.append(dm.DialogueChangelogCollectionRecord(cid, is_new, nc, ne, mc, me, rcnt))
        if rcnt > 0 and (fids := fb_map.get(cid)):
            cl_fb[cid] = list(fids)
    cl_lines.sort(key=operator.attrgetter("line_id"))
    cl_colls.sort(key=operator.attrgetter("collection_id"))
    cl_spks = spk.build_changelog_speaker_counts(
        changed, voiced_line_ids=eff_voiced, fallback_speaker_ids_by_collection=cl_fb
    )
    return cl_lines, cl_colls, cl_spks


def _build_quest_subtitles(
    raw: _Raw,
    sub_ords: Mapping[int, Mapping[int, int]],
    sub_to_q: Mapping[int, int],
    valid_subs: AbstractSet[str],
    cbsubs: Mapping[int, Sequence[int | None]],
    q_convs: Mapping[int, Sequence[tuple[str, int | None]]],
    by_key: Mapping[str, _Conv],
) -> list[dm.QuestSubtitleRecord]:
    if not raw.cutscene_subtitles or not valid_subs:
        return []
    cs_map = raw.cutscene_subtitles
    links_by_q: dict[int, dict[int, int | None]] = defaultdict(dict)
    codex_pos: dict[tuple[int, int], tuple[int, int]] = {}
    assigned: set[int] = set()

    def set_link(qid: int, cs_id: int, sub_id: int | None) -> None:
        cur = links_by_q[qid]
        if cs_id not in cur or (cur[cs_id] is None and sub_id is not None):
            cur[cs_id] = sub_id
        assigned.add(cs_id)

    for qid in sorted(raw.codex_quests):
        if qid not in raw.quests:
            continue
        vsubs, bsubs = sub_ords.get(qid, ()), cbsubs.get(qid, ())
        for s_idx, csub in enumerate(raw.codex_quests[qid].subquests):
            msub = bsubs[s_idx] if s_idx < len(bsubs) else None
            for i_ord, it in enumerate(csub.items):
                if (cs := it.cutscene_index) in cs_map and cs is not None:
                    codex_pos.setdefault((qid, cs), (s_idx, i_ord))
                    fb = cs if cs in vsubs else (cs // 100 if cs // 100 in vsubs else None)
                    set_link(qid, cs, msub if msub is not None else fb)
    for qid in sorted(raw.quest_binoutputs):
        if qid in raw.quests:
            for sub in raw.quest_binoutputs[qid].subquests:
                for cond in sub.finish_conds:
                    if cond.type == "QUEST_CONTENT_FINISH_PLOT":
                        for p in cond.param:
                            if p in cs_map:
                                set_link(qid, p, sub.sub_id)
    for cs in sorted(cs_map):
        if cs not in assigned:
            c1, c2 = cs // 100, cs // 10000
            for qc, sc in (
                (sub_to_q.get(cs), cs),
                (sub_to_q.get(c1), c1),
                (c1 if c1 in raw.quests else None, None),
                (c2 if c2 in raw.quests else None, None),
            ):
                if qc is not None:
                    links_by_q[qc].setdefault(cs, sc)
                    break

    records: list[dm.QuestSubtitleRecord] = []
    ias = raw.interaction_infos
    for qid in sorted(links_by_q):
        s_ords = sub_ords.get(qid, {})
        s_convs: dict[int, list[tuple[int, _Conv]]] = defaultdict(list)
        for c_seq, (ck, c_sub) in enumerate(q_convs.get(qid, ())):
            if c_sub is not None and (conv := by_key.get(ck)) is not None:
                s_convs[c_sub].append((c_seq, conv))
        entries: list[tuple[tuple[int, ...], int | None, int, str, int | None]] = []
        for cs, sub_id in links_by_q[qid].items():
            esub = sub_id if sub_id in s_ords else None
            after: int | None = None
            if esub is not None and (sconvs := s_convs.get(esub)):
                if (cpos := codex_pos.get((qid, cs))) is not None:
                    c_pos = [(s, cp) for s, c in sconvs if (cp := c.codex_pos_by_quest.get(qid))]
                    if any(cp > cpos for _, cp in c_pos):
                        prec = [s for s, cp in c_pos if cp < cpos]
                        after = max(prec) if prec else -1
                else:
                    ia_s = [
                        s
                        for s, c in sconvs
                        if (pc := c.perform_cfg) and (ia := ias.get(pc)) and cs in ia.cutscene_ids
                    ]
                    if ia_s and any(s > (anc := max(ia_s)) for s, _ in sconvs):
                        after = anc
            sub_s = (0, s_ords[esub], esub) if esub is not None else (1, 0, 0)
            pos_s = (0, after) if after is not None else (1, 0)
            for k_idx, sk in enumerate(cs_map[cs].subtitle_keys):
                if sk in valid_subs:
                    entries.append(((*sub_s, *pos_s, cs, k_idx), esub, cs, sk, after))
        seen: set[tuple[int, str]] = set()
        seq = 0
        for _, esub, cs, sk, after in sorted(entries, key=operator.itemgetter(0)):
            if (cs, sk) not in seen:
                seen.add((cs, sk))
                records.append(
                    dm.QuestSubtitleRecord(
                        quest_id=qid,
                        subquest_id=esub,
                        cutscene_id=cs,
                        subtitle_key=sk,
                        seq_idx=seq,
                        after_conv_seq_idx=after,
                    )
                )
                seq += 1
    return records


def assemble_core(
    raw: _Raw,
    vh: _IntSet,
    valid_subs: AbstractSet[str],
    norm: spk.SpeakerNormalizer,
    prev_base: _Base | None,
    bp: dm.BetaProvenance | None,
    ve: Sequence[dm.DialogueVoiceEntry] = (),
    *,
    derive_base: bool = False,
) -> tuple[_Res, _Base | None]:
    vf_dlg: dict[int, str] = {}
    vf_rem: dict[int, str] = {}
    for e in ve:
        sf = e.refs[0].source_file if e.refs else ""
        (vf_rem if e.source_ns == VOICE_NS_REMINDER else vf_dlg)[e.dialog_node_id] = sf
    env = _Env(raw, norm, vf_dlg, vf_rem)
    idx = dl.build_linking_indexes(raw) if bp is not None else None
    all_convs, by_key = dl.deduplicate_and_link_conversations(
        raw, valid_text_hashes=vh, indexes=idx
    )
    derived_base = (
        dl.build_dialogue_baseline_from_convs(raw, all_convs, valid_text_hashes=vh)
        if derive_base
        else None
    )
    claimed_gd, claimed_rem = dl.collect_claimed_pool_ids(all_convs)

    ol_by_conv: dict[str, list[_OLine]] = {}
    orem_by_conv: dict[str, list[_ORem]] = {}
    meta_by_ck: dict[str, tuple[int, tuple[int, ...]]] = {}
    convs_by_cid: dict[str, list[_Conv]] = defaultdict(list)
    for conv in all_convs:
        ck = conv.conv_key
        if conv.source_kind == "reminder":
            if conv.reminders:
                orem_by_conv[ck] = _order_reminders(conv.reminders)
                meta_by_ck[ck] = (conv.reminders[0].id, tuple(r.id for r in conv.reminders))
                convs_by_cid[conv.owner_collection_id].append(conv)
        elif ol := env.order_dialog(conv):
            ol_by_conv[ck] = ol
            meta_by_ck[ck] = (_eff_init(conv, ol), tuple(ln.node.id for ln in ol))
            convs_by_cid[conv.owner_collection_id].append(conv)

    gd_ids = frozenset(n.id for n in raw.global_dialog_nodes if n.content_hash in vh) - claimed_gd
    gd_comps = do.split_global_dialog_components(raw.global_dialog_nodes, gd_ids)
    rem_ids = frozenset(r.id for r in raw.reminders if r.content_hash in vh) - claimed_rem
    rem_comps = do.split_reminder_components(raw.reminders, rem_ids)

    codex_ch, codex_sort = dl.build_codex_chapter_maps(raw.quest_codex)
    all_qids = sorted(raw.quests)
    q_fams = {q: _QUEST_TYPE_TO_FAMILY.get(raw.quests[q].quest_type or "", "AQ") for q in all_qids}
    q_titles = {q: norm.resolve_hash(raw.quests[q].title_hash) for q in all_qids}
    s_track = {q: t for q in all_qids if (t := raw.quests[q].suggest_track_quests)}
    ch_qs: dict[int, list[int]] = defaultdict(list)
    q_ch: dict[int, int] = {}
    for q in all_qids:
        if (ch := dl.effective_quest_chapter_id(raw.quests[q], raw.chapters, codex_ch)) is not None:
            ch_qs[ch].append(q)
            q_ch[q] = ch
    hid = {q for q, r in raw.quests.items() if r.show_type == do.QUEST_SHOW_HIDDEN}
    ord_ch_qs: dict[int, list[int]] = {}
    ocq, pq = do.order_chapter_quests, raw.quest_pre_quests
    for ch, mids in ch_qs.items():
        cs = codex_sort.get(ch)
        ord_ch_qs[ch] = ocq(
            raw.chapters[ch],
            mids,
            codex_order=cs,
            suggest_track=s_track,
            pre_quests=pq,
            hidden_quests=hid,
        )
    q_ch_seq = {q: i for mids in ord_ch_qs.values() for i, q in enumerate(mids)}

    codex_bsubs = dl.resolve_codex_block_subquests_map(raw)
    q_conv_order: dict[int, list[tuple[str, int | None]]] = {}
    q_ctxs: dict[int, _QuestCtx] = {}
    sub_order_by_q: dict[int, dict[int, int]] = {}
    sub_to_q: dict[int, int] = {}
    subquest_recs: list[dm.SubquestRecord] = []
    seen_subs: set[int] = set()
    for qid in all_qids:
        qb = raw.quest_binoutputs.get(qid)
        uniq_subs: list[dm.RawSubquest] = []
        seen_q: set[int] = set()
        for s in qb.subquests if qb is not None else ():
            if s.sub_id in seen_q:
                continue
            seen_q.add(s.sub_id)
            if s.sub_id in seen_subs:
                msg = "Duplicate subquest_id %d across quests; skipping in quest_id=%d"
                logger.warning(msg, s.sub_id, qid)
                continue
            seen_subs.add(s.sub_id)
            uniq_subs.append(s)
        cseq = [s for s in codex_bsubs.get(qid, ()) if s is not None]
        qt = qb.talks if qb else ()
        eff_ord = do.compute_effective_subquest_orders(
            uniq_subs, codex_sub_seq=cseq, quest_talks=qt
        )
        s_subs = sorted(uniq_subs, key=lambda s: (eff_ord[s.sub_id], s.sub_id))
        has_d: dict[int, bool] = {}
        q_ords: dict[int, int] = {}
        for s in s_subs:
            dc, de = norm.resolve_hash(s.desc_hash)
            sc, se = norm.resolve_hash(s.step_desc_hash)
            sid, o = s.sub_id, eff_ord[s.sub_id]
            has_d[sid], q_ords[sid], sub_to_q[sid] = bool(dc or de or sc or se), o, qid
            subquest_recs.append(dm.SubquestRecord(sid, qid, o, dc, de, sc, se))
        qctx = q_ctxs[qid] = _QuestCtx(s_subs, has_d, eff_ord, cseq)
        sub_order_by_q[qid] = q_ords
        if not (q_convs := convs_by_cid.get(f"quest:{qid}")):
            q_conv_order[qid] = []
            continue
        fmap: dict[int, list[str]] = defaultdict(list)
        inputs: list[do.QuestConversationInput] = []
        for conv in {c.conv_key: c for c in q_convs}.values():
            init_d, nids = meta_by_ck[conv.conv_key]
            inputs.append(env.q_input(conv, qid, conv.conv_key, init_d, nids))
            for ds in conv.finish_subs_by_quest.get(qid, ()):
                fmap[ds].append(conv.conv_key)
        qctx.vis_inputs, qctx.vis_finish = inputs, fmap
        attributed = env.attr_quest(qid, qctx, inputs, fmap)
        q_conv_order[qid] = [(a.conv_key, a.subquest_id) for a in attributed]
        for a in attributed:
            if a.subquest_id is not None:
                for tid in _conv_talk_ids(by_key[a.conv_key]):
                    qctx.vis_sub_by_talk.setdefault(tid, a.subquest_id)

    quest_subtitles = _build_quest_subtitles(
        raw, sub_order_by_q, sub_to_q, valid_subs, codex_bsubs, q_conv_order, by_key
    )
    entries_by_coll: dict[str, list[tuple[str, int | None, str]]] = {}
    for q in all_qids:
        entries_by_coll[f"quest:{q}"] = [
            (ck, sid, by_key[ck].owner_link_source or "unassociated") for ck, sid in q_conv_order[q]
        ]
    gci = do.GroupConversationInput
    for cid, c_list in convs_by_cid.items():
        if cid.startswith("quest:"):
            continue
        uniq = list({c.conv_key: c for c in c_list}.values())
        if cid.startswith("talk_type:"):

            def tk(c: _Conv) -> tuple[int, int, str]:
                return (
                    _MISSING_SORT_ID if c.talk_id is None else c.talk_id,
                    meta_by_ck[c.conv_key][0],
                    c.conv_key,
                )

            entries_by_coll[cid] = [
                (c.conv_key, None, "unassociated") for c in sorted(uniq, key=tk)
            ]
            continue
        vo = None
        if cid.startswith("activity_talk:") and (vf_dlg or vf_rem):
            vo = {c.conv_key: env.voice_sig(c.source_kind, meta_by_ck[c.conv_key][1]) for c in uniq}
        g_in = [
            gci(
                c.conv_key,
                c.talk_id,
                c.alias_talk_ids,
                c.origin_kind,
                meta_by_ck[c.conv_key][0],
                c.owner_next_talks,
            )
            for c in uniq
        ]
        ord_ks = do.order_group_conversations(g_in, vo_sigs=vo)
        entries_by_coll[cid] = [
            (ck, None, by_key[ck].owner_link_source or "unassociated") for ck in ord_ks
        ]

    conv_recs: list[dm.ConversationRecord] = []
    dlines: list[dm.DialogueLineRecord] = []
    counts_by_coll: dict[str, tuple[int, int]] = defaultdict(lambda: (0, 0))
    staged_sigs: list[spk.ResolvedLineSignals] = []
    sig_cache: dict[_SigKey, spk.ResolvedLineSignals] = {}
    rem_cache: dict[int | None, spk.ResolvedLineSignals] = {}
    enc, npcs, gads, dl_cls = do.encode_dialog_id_list, raw.npcs, raw.gadgets, dm.DialogueLineRecord
    add_sig, add_line = staged_sigs.append, dlines.append
    sig_get, rem_get = sig_cache.get, rem_cache.get

    def stage_dlg(conv_id: int, cid: str, ol: Sequence[_OLine]) -> None:
        for lid, it in enumerate(ol, len(dlines) + 1):
            n = it.node
            assert n.content_hash is not None
            k: _SigKey = (n.talk_role_type, n.talk_role_id, n.role_name_hash, n.title_hash)
            if (sig := sig_get(k)) is None:
                sig = sig_cache[k] = spk.resolve_line_signals(norm, npcs, gads, *k)
            add_sig(sig)
            ln = dl_cls(lid, conv_id, cid, it.seq_idx, n.id, str(n.content_hash))
            ln.is_choice, ln.next_dialog_ids_json = it.is_choice, enc(it.next_dialog_ids)
            add_line(ln)

    def stage_rem(conv_id: int, cid: str, orem: Sequence[_ORem]) -> None:
        for lid, it in enumerate(orem, len(dlines) + 1):
            r = it.reminder
            assert r.content_hash is not None
            if (sig := rem_get(r.speaker_hash)) is None:
                sig = rem_cache[r.speaker_hash] = spk.resolve_line_signals(
                    norm, npcs, gads, spk.TALK_ROLE_REMINDER, None, None, None, r.speaker_hash
                )
            add_sig(sig)
            ln = dl_cls(lid, conv_id, cid, it.seq_idx, r.id, str(r.content_hash))
            ln.next_dialog_ids_json = enc(it.next_reminder_ids)
            add_line(ln)

    def add_conv(
        cid: str,
        ck: str,
        seq: int,
        init_id: int,
        cnt: int,
        conv: _Conv | None = None,
        ex: _ConvEx = _DEF_EX,
    ) -> int:
        lsrc, sub_id, o_lbl, conds = ex
        sk: ct.ConversationSourceKind = (
            conv.source_kind if conv else cast("ct.ConversationSourceKind", cid)
        )
        conv_id = len(conv_recs) + 1
        conv_recs.append(
            dm.ConversationRecord(
                conversation_id=conv_id,
                conv_key=f"{cid}/{ck}",
                collection_id=cid,
                subquest_id=sub_id,
                source_kind=sk,
                link_source=lsrc or cid,
                talk_id=conv.talk_id if conv else None,
                talk_type=conv.talk_type if conv else None,
                init_dialog_id=init_id,
                seq_idx=seq,
                line_count=cnt,
                origin_kind=conv.origin_kind if conv else None,
                origin_label_chs=o_lbl[0],
                origin_label_en=o_lbl[1],
                has_dialog_chains=conv.has_dialog_chains if conv else False,
                conds_json=conds,
            )
        )
        return conv_id

    for cid in sorted(entries_by_coll, key=_coll_sort):
        entries, coll_lines = entries_by_coll[cid], 0
        is_lbl = cid in ("talk_type:FREE", "talk_type:GADGET")
        for seq_idx, (ck, sub_id, lsrc) in enumerate(entries):
            conv, fid = by_key[ck], meta_by_ck[ck][0]
            if conv.source_kind == "reminder":
                orem = orem_by_conv[ck]
                coll_lines += len(orem)
                ex_r = (lsrc, sub_id, _EMPTY_PAIR, "")
                stage_rem(add_conv(cid, ck, seq_idx, fid, len(orem), conv, ex_r), cid, orem)
                continue
            ol = ol_by_conv[ck]
            coll_lines += len(ol)
            o_lbl = _EMPTY_PAIR
            gs = conv.gift_suite_id
            if (
                conv.origin_kind == "gift_set"
                and gs is not None
                and (su := raw.furniture_suites.get(gs))
            ):
                o_lbl = norm.resolve_hash(su.name_hash)
            elif is_lbl:
                if conv.origin_npc_id is not None and (npc := npcs.get(conv.origin_npc_id)):
                    o_lbl = norm.resolve_hash(npc.name_hash)
                if not any(o_lbl):
                    o_lbl = _most_freq_pair((ln.node.role_name_hash for ln in ol), norm)
                if not any(o_lbl):
                    gh = [
                        g.name_hash
                        for ln in ol
                        if ct.is_ascii_int(rid := (ln.node.talk_role_id or "").strip())
                        and (g := gads.get(int(rid))) is not None
                        and g.name_hash
                    ]
                    o_lbl = _most_freq_pair(gh, norm)
            bcs, bcc = conv.owner_begin_conds, conv.owner_begin_cond_comb
            conds = _cond_badges_json(env, bcs, bcc, cid, sub_to_q, q_titles)
            ex_d = (lsrc, sub_id, o_lbl, conds)
            stage_dlg(add_conv(cid, ck, seq_idx, fid, len(ol), conv, ex_d), cid, ol)
        counts_by_coll[cid] = (len(entries), coll_lines)

    for i, dcomp in enumerate(gd_comps):
        fid = dcomp[0].node.id
        stage_dlg(add_conv("global_dialog", str(fid), i, fid, len(dcomp)), "global_dialog", dcomp)
    if gd_comps:
        counts_by_coll["global_dialog"] = (len(gd_comps), sum(len(c) for c in gd_comps))
    for i, rcomp in enumerate(rem_comps):
        fid = rcomp[0].reminder.id
        stage_rem(add_conv("reminder", str(fid), i, fid, len(rcomp)), "reminder", rcomp)
    if rem_comps:
        counts_by_coll["reminder"] = (len(rem_comps), sum(len(c) for c in rem_comps))

    uniq_sigs = itertools.chain(sig_cache.values(), rem_cache.values())
    spks, unified = spk.unify_speakers(staged_sigs, unique_signals=uniq_sigs)
    for ln, u in zip(dlines, unified, strict=True):
        ln.speaker_id, ln.override_speaker_id = u.speaker_id, u.override_speaker_id
        ln.title_speaker_id = u.title_speaker_id
        ln.talk_role_type, ln.talk_role_id = u.talk_role_type, u.talk_role_id

    voiced_ids: set[int] = set()
    voiced_by_coll: dict[str, int] = {}
    if vf_dlg or vf_rem:
        rem_convs = {c.conversation_id for c in conv_recs if c.source_kind == "reminder"}
        add_v, vc_get = voiced_ids.add, voiced_by_coll.get
        for ln in dlines:
            vm = vf_rem if rem_convs and ln.conversation_id in rem_convs else vf_dlg
            if ln.dialog_node_id in vm:
                add_v(ln.line_id)
                cid_l = ln.collection_id
                voiced_by_coll[cid_l] = vc_get(cid_l, 0) + 1

    rb = _RedactedBuild(spks)
    if bp is not None and idx is not None:
        vc = {c for c, (_, lc) in counts_by_coll.items() if lc > 0}
        rb = _build_redacted(env, vh, bp, idx, spks, dlines, vc, ve, q_ctxs)
    q_act, act_recs, act_links = _aggregate_activities(
        env, all_qids, ord_ch_qs, q_ch, convs_by_cid, rb.rcounts
    )
    quest_recs: list[dm.QuestRecord] = []
    for q in all_qids:
        rq = raw.quests[q]
        tail = (q_ch.get(q), q_ch_seq.get(q, 0), rq.series, rq.quest_tag, q_act.get(q))
        quest_recs.append(dm.QuestRecord(q, f"quest:{q}", *tail))
    chapter_recs: list[dm.ChapterRecord] = []
    for ch_id in sorted(ord_ch_qs):
        ch, mids = raw.chapters[ch_id], ord_ch_qs[ch_id]
        tp = norm.resolve_hash(ch.title_hash)
        fam = _select_chapter_primary_family(ch, mids, q_fams, q_titles, tp)
        im, nm = norm.resolve_hash(ch.image_title_hash), norm.resolve_hash(ch.num_hash)
        cc = sum(counts_by_coll[f"quest:{q}"][0] for q in mids)
        lc = sum(counts_by_coll[f"quest:{q}"][1] for q in mids)
        cnts = (len(mids), cc, lc, sum(rb.rcounts.get(f"quest:{q}", 0) for q in mids))
        chapter_recs.append(
            dm.ChapterRecord(ch_id, fam, ch.style, ch.group_id, *im, *nm, *tp, *cnts)
        )
    cid_set = {*(f"quest:{q}" for q in all_qids), *convs_by_cid, *counts_by_coll, *rb.rcounts}
    coll_recs: list[dm.DialogueCollectionRecord] = []
    for cid in sorted(cid_set, key=_coll_sort):
        kind, sort_order, source_id = _parse_collection_meta(cid)
        if kind == "quest" and source_id is not None:
            qf: ct.QuestFamily | None = q_fams[source_id]
            title, desc = q_titles[source_id], norm.resolve_hash(raw.quests[source_id].desc_hash)
        else:
            qf, (title, desc) = None, _coll_title_desc(env, cid)
        ccnt, lcnt = counts_by_coll[cid]
        head = (cid, kind, qf, sort_order, source_id)
        cnts_c = (lcnt, ccnt, rb.rcounts.get(cid, 0), voiced_by_coll.get(cid, 0))
        coll_recs.append(dm.DialogueCollectionRecord(*head, *title, *desc, *cnts_c))

    csc = spk.build_collection_speaker_counts(
        dlines, voiced_line_ids=voiced_ids, fallback_speaker_ids_by_collection=rb.fb_ids
    )
    result = dm.DialogueBuildResult(
        version=raw.version,
        speakers=rb.speakers,
        activities=act_recs,
        activity_links=act_links,
        chapters=chapter_recs,
        collections=coll_recs,
        quests=quest_recs,
        subquests=subquest_recs,
        quest_subtitles=quest_subtitles,
        conversations=conv_recs,
        dialogue_lines=dlines,
        collection_speaker_counts=csc,
        voice_entries=list(ve),
        redacted_voice_cues=rb.cues,
        redacted_talks=rb.talks,
        redacted_lines=rb.lines,
    )
    out = patch_preassembled_baseline_flags(result, prev_base) if prev_base is not None else result
    return out, derived_base


def build_preassembled_dialogue_snapshot(
    raw: _Raw,
    *,
    valid_text_hashes: _IntSet,
    valid_subtitle_keys: AbstractSet[str] | None = None,
    raw_textmap_chs: _StrMap,
    raw_textmap_en: _StrMap,
    manual_textmap_chs: _StrMap | None = None,
    manual_textmap_en: _StrMap | None = None,
    substitutions: SubstitutionTable | None = None,
    previous_baseline: _Base | None = None,
    beta_provenance: dm.BetaProvenance | None = None,
    voice_entries: Sequence[dm.DialogueVoiceEntry] = (),
) -> _Res:
    tm = (raw_textmap_chs, raw_textmap_en, manual_textmap_chs, manual_textmap_en, substitutions)
    norm, sks = make_normalizer(*tm), valid_subtitle_keys or frozenset()
    args = (raw, valid_text_hashes, sks, norm, previous_baseline, beta_provenance, voice_entries)
    with dm.suspend_gc():
        return assemble_core(*args)[0]


def build_preassembled_dialogue_snapshot_with_baseline(
    raw: _Raw,
    *,
    valid_text_hashes: _IntSet,
    valid_subtitle_keys: AbstractSet[str] | None = None,
    raw_textmap_chs: _StrMap,
    raw_textmap_en: _StrMap,
    manual_textmap_chs: _StrMap | None = None,
    manual_textmap_en: _StrMap | None = None,
    substitutions: SubstitutionTable | None = None,
    previous_baseline: _Base | None = None,
    beta_provenance: dm.BetaProvenance | None = None,
    voice_entries: Sequence[dm.DialogueVoiceEntry] = (),
) -> tuple[_Res, _Base]:
    tm = (raw_textmap_chs, raw_textmap_en, manual_textmap_chs, manual_textmap_en, substitutions)
    norm, sks = make_normalizer(*tm), valid_subtitle_keys or frozenset()
    args = (raw, valid_text_hashes, sks, norm, previous_baseline, beta_provenance, voice_entries)
    with dm.suspend_gc():
        res, base = assemble_core(*args, derive_base=True)
    assert base is not None
    return res, base


def patch_preassembled_baseline_flags(prebuilt: _Res, previous_baseline: _Base) -> _Res:
    bch, bact = previous_baseline.chapter_ids, previous_baseline.activity_ids
    rep = msgspec.structs.replace
    ch = [
        c if c.is_new == (w := c.chapter_id not in bch) else rep(c, is_new=w)
        for c in prebuilt.chapters
    ]
    ac = [
        a if a.is_new == (w := a.activity_id not in bact) else rep(a, is_new=w)
        for a in prebuilt.activities
    ]
    return rep(prebuilt, chapters=ch, activities=ac)


def patch_preassembled_dialogue_result(
    prebuilt: _Res,
    missing_keys: Sequence[str],
    doc_id_by_key_chs: _DocMap,
    doc_id_by_key_en: _DocMap,
    subtitle_doc_id_by_key_chs: _DocMap | None = None,
    subtitle_doc_id_by_key_en: _DocMap | None = None,
    previous_baseline: _Base | None = None,
    baseline_doc_id_by_key_chs: _DocMap | None = None,
    baseline_doc_id_by_key_en: _DocMap | None = None,
    *,
    in_place: bool = False,
) -> _Res | None:
    dc, de = doc_id_by_key_chs, doc_id_by_key_en
    if missing_keys:
        if isinstance(dc, dict) and isinstance(de, dict):
            if not (dc.keys().isdisjoint(missing_keys) and de.keys().isdisjoint(missing_keys)):
                return None
        elif any(k in dc or k in de for k in missing_keys):
            return None
    sub_c, sub_e = subtitle_doc_id_by_key_chs or {}, subtitle_doc_id_by_key_en or {}
    rep, lines = msgspec.structs.replace, prebuilt.dialogue_lines
    with dm.suspend_gc():
        tks = list(map(_GET_TEXT_KEY, lines))
        d_c, d_e = list(map(dc.get, tks)), list(map(de.get, tks))
        del tks
        for c, e in zip(d_c, d_e, strict=True):
            if c is None and e is None:
                return None
        if in_place:
            for ln, c, e in zip(lines, d_c, d_e, strict=True):
                ln.doc_id_chs, ln.doc_id_en = c, e
            p_lines = lines
        else:
            p_lines = [
                rep(ln, doc_id_chs=c, doc_id_en=e) for ln, c, e in zip(lines, d_c, d_e, strict=True)
            ]
        p_subs: list[dm.QuestSubtitleRecord] = []
        seq_q: dict[int, int] = defaultdict(int)
        for sr in prebuilt.quest_subtitles:
            sc, se = sub_c.get(sr.subtitle_key), sub_e.get(sr.subtitle_key)
            if sc is not None or se is not None:
                seq = seq_q[sr.quest_id]
                seq_q[sr.quest_id] = seq + 1
                p_subs.append(rep(sr, seq_idx=seq, doc_id_chs=sc, doc_id_en=se))
        if previous_baseline is None:
            return rep(prebuilt, quest_subtitles=p_subs, dialogue_lines=p_lines)
        flagged = patch_preassembled_baseline_flags(prebuilt, previous_baseline)
        fb: dict[str, list[int]] = defaultdict(list)
        for rec in prebuilt.collection_speaker_counts:
            if rec.is_metadata_fallback:
                fb[rec.collection_id].append(rec.speaker_id)
        bc, be, pb = baseline_doc_id_by_key_chs, baseline_doc_id_by_key_en, prebuilt
        cl_h = (pb.collections, pb.conversations, p_lines, previous_baseline)
        cl_l, cl_c, cl_s = compute_dialogue_changelog(*cl_h, bc, be, None, fb, pb.voice_entries)
        return rep(
            flagged,
            previous_version=previous_baseline.version,
            quest_subtitles=p_subs,
            dialogue_lines=p_lines,
            changelog_lines=cl_l,
            changelog_collections=cl_c,
            changelog_speakers=cl_s,
        )


def build_dialogue_snapshot(
    raw: _Raw,
    doc_id_by_key_chs: _DocMap,
    doc_id_by_key_en: _DocMap,
    subtitle_doc_id_by_key_chs: _DocMap | None = None,
    subtitle_doc_id_by_key_en: _DocMap | None = None,
    raw_textmap_chs: _StrMap | None = None,
    raw_textmap_en: _StrMap | None = None,
    manual_textmap_chs: _StrMap | None = None,
    manual_textmap_en: _StrMap | None = None,
    substitutions: SubstitutionTable | None = None,
    previous_baseline: _Base | None = None,
    baseline_doc_id_by_key_chs: _DocMap | None = None,
    baseline_doc_id_by_key_en: _DocMap | None = None,
    beta_provenance: dm.BetaProvenance | None = None,
    voice_entries: Sequence[dm.DialogueVoiceEntry] = (),
) -> _Res:
    dc, de = doc_id_by_key_chs, doc_id_by_key_en
    sc, se = subtitle_doc_id_by_key_chs, subtitle_doc_id_by_key_en
    bc, be = baseline_doc_id_by_key_chs, baseline_doc_id_by_key_en
    tm = (raw_textmap_chs, raw_textmap_en, manual_textmap_chs, manual_textmap_en, substitutions)
    norm = make_normalizer(*tm)
    with dm.suspend_gc():
        vh = {h for h in dm.iter_raw_content_hashes(raw) if (tk := str(h)) in dc or tk in de}
        sks = (sc or {}).keys() | (se or {}).keys()
        pb = assemble_core(raw, vh, sks, norm, None, beta_provenance, voice_entries)[0]
        res = patch_preassembled_dialogue_result(
            pb, (), dc, de, sc, se, previous_baseline, bc, be, in_place=True
        )
        assert res is not None
        return res
