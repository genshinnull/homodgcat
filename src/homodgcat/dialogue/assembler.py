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
from homodgcat.dialogue import ordering
from homodgcat.dialogue import speakers as spk
from homodgcat.dialogue import voice as dv

logger = logging.getLogger(__name__)

type _CollEntry = tuple[str, int | None, str]
type _SigKey = tuple[str | None, str | None, int | None, int | None]
type _StagedLine = tuple[int, str, int, int, int, str, bool]
type _ExpandedRed = tuple[
    dl.CanonicalConversation,
    list[ordering.OrderedDialogLine] | None,
    list[ordering.OrderedReminderLine] | None,
    int,
]

_QUEST_TYPE_TO_FAMILY: dict[str, ct.QuestFamily] = {f: f for f in ct.QUEST_FAMILIES}
_CHAPTER_STYLE_FAMILIES: dict[str, tuple[ct.QuestFamily, ...]] = {
    "CHAPTER_STYLE_TYPE_PERSONALLINE": ("LQ",),
    "CHAPTER_STYLE_TYPE_TRIBAL": ("LQ",),
    "CHAPTER_STYLE_TYPE_COOP_QUEST": ("LQ",),
    "CHAPTER_STYLE_TYPE_WORLD_QUEST_RANK_ZERO": ("WQ",),
    "CHAPTER_STYLE_TYPE_ACTIVITY_QUEST": ("EQ", "WQ"),
}
_QUEST_CONTENT_FINISH_PLOT = "QUEST_CONTENT_FINISH_PLOT"
_QUEST_COND_IS_DAYTIME = "QUEST_COND_IS_DAYTIME"
_QUEST_COND_AVATAR_FETTER_GT = "QUEST_COND_AVATAR_FETTER_GT"
_QUEST_COND_AVATAR_FETTER_EQ = "QUEST_COND_AVATAR_FETTER_EQ"
_QUEST_COND_PLAYER_CURRENT_AVATAR = "QUEST_COND_PLAYER_CURRENT_AVATAR"
_QUEST_COND_PLAYER_TEAM_CONTAINS_AVATAR = "QUEST_COND_PLAYER_TEAM_CONTAINS_AVATAR"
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
_PLACEHOLDER_PAIMON = "1005"
_MISSING_SORT_ID = 1 << 62
_HW_FURN_OFFSET = 1_000_000
_HW_NPC_OFFSET = 100
_EMPTY_PAIR: tuple[str, str] = ("", "")
_GET_TEXT_KEY = operator.attrgetter("text_key")
_GET_NODE_ID = operator.attrgetter("dialog_node_id")


@dataclass(slots=True)
class _QuestCtx:
    sorted_subs: list[dm.RawSubquest]
    has_desc: dict[int, bool]
    eff_orders: dict[int, int]
    codex_seq: list[int]
    vis_inputs: list[ordering.QuestConversationInput] = field(default_factory=list)
    vis_finish: dict[int, list[str]] = field(default_factory=dict)
    vis_sub_by_talk: dict[int, int] = field(default_factory=dict)


@dataclass(slots=True)
class _RedactedBuild:
    speakers: list[dm.SpeakerRecord]
    rcounts: dict[str, int] = field(default_factory=dict)
    extra_cids: list[str] = field(default_factory=list)
    extra_acts: list[int] = field(default_factory=list)
    fb_ids: dict[str, tuple[int, ...]] = field(default_factory=dict)
    cues: list[dm.RedactedVoiceCueRecord] = field(default_factory=list)
    talks: list[dm.RedactedTalkRecord] = field(default_factory=list)
    lines: list[dm.RedactedLineRecord] = field(default_factory=list)


def _order_reminders(rems: Sequence[dm.RawReminder]) -> list[ordering.OrderedReminderLine]:
    return [
        ordering.OrderedReminderLine(
            r, i, (r.next_reminder_id,) if r.next_reminder_id is not None else ()
        )
        for i, r in enumerate(rems)
    ]


def _parse_collection_meta(cid: str) -> tuple[ct.CollectionKind, int, int | None]:
    if cid == "global_dialog":
        return ("global_dialog", 0, None)
    pfx, sep, rest = cid.partition(":")
    if not sep:
        return ("reminder", 0, None)
    if (direct := _DIRECT_COLL_KINDS.get(pfx)) is not None:
        return (direct, sid := int(rest), sid)
    if pfx == "homeworld":
        if rest.startswith("furniture:"):
            fid = int(rest.split(":", 1)[1])
            return ("homeworld", _HW_FURN_OFFSET + fid, fid)
        return ("homeworld", _HW_NPC_OFFSET + (nid := int(rest)), nid)
    if pfx == "role_combat":
        nid = int(rest)
        return ("role_combat", 0 if nid == dl.WOLFY_NPC_ID else nid, nid)
    return ("talk_type", dm.TALK_TYPE_SORT_ORDER.get(rest, 99), None)


def _coll_sort(cid: str) -> tuple[int, int, str]:
    kind, sort_order, _ = _parse_collection_meta(cid)
    return (ct.COLLECTION_KIND_ORDER[kind], sort_order, cid)


def _eff_init(conv: dl.CanonicalConversation, ol: Sequence[ordering.OrderedDialogLine]) -> int:
    if conv.default_init_dialog is not None and conv.default_init_dialog in conv.nonempty_node_ids:
        return conv.default_init_dialog
    return ol[0].node.id


def _most_freq_pair(hashes: Iterable[int | None], norm: spk.SpeakerNormalizer) -> tuple[str, str]:
    counts = Counter(p for h in hashes if h is not None and any(p := norm.resolve_hash(h)))
    return min(counts.items(), key=lambda it: (-it[1], it[0]))[0] if counts else _EMPTY_PAIR


def _diff_locale(
    doc_id: int | None, base_id: int | None
) -> tuple[ct.ChangeKind | None, int | None]:
    if doc_id is None or base_id == doc_id:
        return None, None
    return ("added", None) if base_id is None else ("modified", base_id)


def _select_chapter_primary_family(
    ch: dm.RawChapter,
    mids: Sequence[int],
    families: Mapping[int, ct.QuestFamily],
    titles: Mapping[int, tuple[str, str]],
    ch_title: tuple[str, str],
) -> ct.QuestFamily:
    if ch.style == "CHAPTER_STYLE_TYPE_AQ":
        return "AQ"
    present = {families[q] for q in mids}
    if ch.style is not None:
        for pref in _CHAPTER_STYLE_FAMILIES.get(ch.style, ()):
            if pref in present:
                return pref
    c0, c1 = ch_title
    tf = {families[q] for q in mids if (c0 and titles[q][0] == c0) or (c1 and titles[q][1] == c1)}
    if len(tf) == 1:
        return next(iter(tf))
    return min((ct.QUEST_FAMILY_PRIORITY[families[q]], q, families[q]) for q in mids)[2]


@dataclass(slots=True, frozen=True)
class _Env:
    raw: dm.RawDialogueSnapshot
    norm: spk.SpeakerNormalizer
    vf_dlg: dict[int, str]
    vf_rem: dict[int, str]

    def voice_sig(
        self, sk: ct.ConversationSourceKind, nids: Iterable[int]
    ) -> ordering.VoiceSignature | None:
        fmap = self.vf_rem if sk == "reminder" else self.vf_dlg
        if not fmap or not (files := [sf for nid in nids if (sf := fmap.get(nid))]):
            return None
        return ordering.build_voice_signature(files)

    def quest_input(
        self, conv: dl.CanonicalConversation, qid: int, ck: str, init_id: int, nids: tuple[int, ...]
    ) -> ordering.QuestConversationInput:
        ia = self.raw.interaction_infos.get(conv.perform_cfg) if conv.perform_cfg else None
        return ordering.QuestConversationInput(
            ck,
            conv.source_kind,
            conv.origin_kind == "narrator",
            conv.talk_id,
            conv.alias_talk_ids,
            init_id,
            conv.coop_sub_id,
            conv.explicit_sub_id,
            conv.weak_sub_id,
            conv.is_post_subquest_hint,
            tuple(conv.quest_links_by_quest.get(qid, ())),
            conv.codex_sub_by_quest.get(qid),
            conv.codex_pos_by_quest.get(qid),
            conv.owner_next_talks,
            nids,
            self.voice_sig(conv.source_kind, nids),
            ia.qbin_dialog_ids if ia is not None else frozenset(),
        )

    def attribute_quest(
        self,
        qid: int,
        qctx: _QuestCtx | None,
        inputs: Sequence[ordering.QuestConversationInput],
        finish_map: Mapping[int, Sequence[str]],
    ) -> list[ordering.AttributedQuestConversation]:
        qb = self.raw.quest_binoutputs.get(qid)
        return ordering.attribute_and_order_quest_conversations(
            qctx.sorted_subs if qctx else (),
            inputs,
            finish_cond_conv_map=finish_map,
            subquest_has_desc=qctx.has_desc if qctx else None,
            effective_sub_orders=qctx.eff_orders if qctx else None,
            codex_sub_seq=qctx.codex_seq if qctx else (),
            quest_talks=qb.talks if qb else (),
            story_data=self.raw.story_quest_data.get(qid),
        )

    def order_dialog(self, conv: dl.CanonicalConversation) -> list[ordering.OrderedDialogLine]:
        ia = self.raw.interaction_infos.get(conv.perform_cfg) if conv.perform_cfg else None
        return ordering.order_dialog_nodes(
            conv.nodes,
            conv.nonempty_node_ids,
            init_dialog_id=conv.default_init_dialog,
            interaction_info=ia,
        )

    def coll_title_desc(self, cid: str) -> tuple[tuple[str, str], tuple[str, str]]:
        raw, res = self.raw, self.norm.resolve_hash
        kind, _, sid = _parse_collection_meta(cid)
        if kind in ("global_dialog", "reminder", "talk_type"):
            lbl = (
                "GlobalDialog"
                if kind == "global_dialog"
                else "Reminder"
                if kind == "reminder"
                else cid.split(":", 1)[1]
            )
            return (lbl, lbl), _EMPTY_PAIR
        if sid is None:
            return _EMPTY_PAIR, _EMPTY_PAIR
        if kind == "activity_talk":
            return (
                res(a.name_hash) if (a := raw.activities.get(sid)) else _EMPTY_PAIR
            ), _EMPTY_PAIR
        if kind == "anecdote":
            return (
                (res(a.title_hash), res(a.desc_hash))
                if (a := raw.anecdotes.get(sid))
                else (_EMPTY_PAIR, _EMPTY_PAIR)
            )
        if kind == "homeworld":
            if cid.startswith("homeworld:furniture:"):
                return (
                    (res(f.name_hash), res(f.desc_hash))
                    if (f := raw.homeworld_furniture.get(sid))
                    else (_EMPTY_PAIR, _EMPTY_PAIR)
                )
            if (n := raw.npcs.get(sid)) is not None and any(p := res(n.name_hash)):
                return p, _EMPTY_PAIR
            if (
                (hw := raw.homeworld_npcs.get(sid))
                and hw.avatar_id
                and (av := raw.avatars.get(hw.avatar_id))
            ):
                return res(av.name_hash), _EMPTY_PAIR
        elif kind in ("gcg", "role_combat", "npc") and (n := raw.npcs.get(sid)) is not None:
            return res(n.name_hash), _EMPTY_PAIR
        return _EMPTY_PAIR, _EMPTY_PAIR

    def gadget_label(self, olines: Sequence[ordering.OrderedDialogLine]) -> tuple[str, str]:
        if any(p := _most_freq_pair((ln.node.role_name_hash for ln in olines), self.norm)):
            return p
        return _most_freq_pair(
            (
                g.name_hash
                for ln in olines
                if ct.is_ascii_int(rid := (ln.node.talk_role_id or "").strip())
                and (g := self.raw.gadgets.get(int(rid))) is not None
                and g.name_hash
            ),
            self.norm,
        )

    def cond_badges_json(
        self,
        conds: Sequence[dm.RawBeginCond],
        comb: str | None,
        cid: str,
        sub_to_q: Mapping[int, int],
        q_titles: Mapping[int, tuple[str, str]],
    ) -> str:
        if not conds or (comb or "").strip() == "LOGIC_NOT":
            return ""
        badge, badges = bm.StoredConditionBadge, set[bm.StoredConditionBadge]()
        for c in conds:
            cty, p = c.type, c.param
            if (
                cty == ordering.QUEST_COND_STATE_EQUAL
                and len(p) >= 2
                and (rst := p[1].strip())
                in (ordering.QUEST_STATE_UNFINISHED, ordering.QUEST_STATE_FINISHED)
                and ct.is_ascii_int(rid := p[0].strip())
                and (qid := sub_to_q.get(id0 := int(rid), id0)) in self.raw.quests
                and cid != f"quest:{qid}"
                and any(q_titles.get(qid, _EMPTY_PAIR))
            ):
                k: ct.ConditionBadgeKind = (
                    "quest_complete" if rst == ordering.QUEST_STATE_FINISHED else "quest_active"
                )
                badges.add(badge(kind=k, quest_id=qid))
            elif cty == _QUEST_COND_IS_DAYTIME and p and (fl := p[0].strip()) in ("0", "1"):
                badges.add(badge(kind="time_day" if fl == "1" else "time_night"))
            elif (
                cty in (_QUEST_COND_AVATAR_FETTER_GT, _QUEST_COND_AVATAR_FETTER_EQ)
                and len(p) >= 2
                and ct.is_ascii_int(lv := p[1].strip())
            ):
                badges.add(
                    badge(
                        kind="fetter_level",
                        level=int(lv) + int(cty == _QUEST_COND_AVATAR_FETTER_GT),
                    )
                )
            elif (
                cty in (_QUEST_COND_PLAYER_CURRENT_AVATAR, _QUEST_COND_PLAYER_TEAM_CONTAINS_AVATAR)
                and p
            ):
                if (
                    ct.is_ascii_int(rav := p[0].strip())
                    and (aid := int(rav)) > 0
                    and (av := self.raw.avatars.get(aid)) is not None
                    and any(pair := self.norm.resolve_hash(av.name_hash))
                ):
                    badges.add(badge(kind="active_avatar", label_chs=pair[0], label_en=pair[1]))
                else:
                    badges.add(badge(kind="active_avatar"))
        if not badges:
            return ""
        return bm.encode_condition_badges(
            sorted(
                badges,
                key=lambda b: (
                    _COND_KIND_ORDER[b.kind],
                    b.quest_id or 0,
                    b.level or 0,
                    b.label_chs,
                    b.label_en,
                ),
            )
        )

    def classify_redacted(
        self,
        olines: Sequence[ordering.OrderedDialogLine] | None,
        orems: Sequence[ordering.OrderedReminderLine] | None,
    ) -> tuple[bool, list[tuple[str, str]]]:
        norm, npcs, gads, has_unred, pairs = (
            self.norm,
            self.raw.npcs,
            self.raw.gadgets,
            False,
            list[tuple[str, str]](),
        )
        if orems is not None:
            for it in orems:
                sig = spk.resolve_line_signals(
                    norm,
                    npcs,
                    gads,
                    spk.TALK_ROLE_REMINDER,
                    None,
                    reminder_speaker_hash=it.reminder.speaker_hash,
                )
                has_unred = has_unred or sig.primary is not None
                pairs.append(sig.primary or _EMPTY_PAIR)
            return has_unred, pairs
        assert olines is not None
        for it in olines:
            n = it.node
            sig = spk.resolve_line_signals(
                norm, npcs, gads, n.talk_role_type, n.talk_role_id, n.role_name_hash, n.title_hash
            )
            pairs.append(sig.override if sig.override is not None else (sig.primary or _EMPTY_PAIR))
            is_p = (
                n.talk_role_type == spk.TALK_ROLE_NPC
                and (n.talk_role_id or "").strip() == _PLACEHOLDER_PAIMON
                and sig.override is None
            )
            if not is_p and (sig.override is not None or sig.primary is not None):
                has_unred = True
        return (True, pairs) if has_unred else (False, [_EMPTY_PAIR] * len(olines))

    def materialize_redacted(
        self,
        talks_by_coll: Mapping[str, Sequence[dl.CanonicalConversation]],
        quest_ctxs: Mapping[int, _QuestCtx],
    ) -> tuple[list[dm.RedactedTalkRecord], list[dm.RedactedLineRecord]]:
        talks, lines = list[dm.RedactedTalkRecord](), list[dm.RedactedLineRecord]()
        for cid in sorted(talks_by_coll, key=_coll_sort):
            expanded: list[_ExpandedRed] = []
            for conv in talks_by_coll[cid]:
                if cid == "global_dialog" and conv.source_kind == "global_dialog":
                    expanded.extend(
                        (conv, c, None, c[0].node.id)
                        for c in ordering.split_global_dialog_components(
                            conv.nodes, conv.nonempty_node_ids
                        )
                        if c
                    )
                elif cid == "reminder" and conv.source_kind == "reminder":
                    expanded.extend(
                        (conv, None, c, c[0].reminder.id)
                        for c in ordering.split_reminder_components(
                            conv.reminders, conv.nonempty_node_ids
                        )
                        if c
                    )
                elif conv.source_kind == "reminder":
                    if rems := _order_reminders(conv.reminders):
                        expanded.append((conv, None, rems, rems[0].reminder.id))
                elif ol := self.order_dialog(conv):
                    expanded.append((conv, ol, None, ol[0].node.id))
            if not expanded:
                continue
            if cid.startswith("quest:"):
                qid = int(cid.split(":", 1)[1])
                qctx = quest_ctxs.get(qid)
                inputs = list(qctx.vis_inputs) if qctx else []
                finish: dict[int, list[str]] = defaultdict(list)
                for sid, ks in qctx.vis_finish.items() if qctx else ():
                    finish[sid].extend(ks)
                exp_by_key: dict[str, _ExpandedRed] = {}
                for i, item in enumerate(expanded):
                    conv, ol, orem, fid = item
                    exp_by_key[rkey := f"__redacted__:{i}"] = item
                    nids = (
                        tuple(r.reminder.id for r in orem)
                        if orem is not None
                        else tuple(d.node.id for d in (ol or ()))
                    )
                    inputs.append(self.quest_input(conv, qid, rkey, fid, nids))
                    for sid in sorted(conv.finish_subs_by_quest.get(qid, ())):
                        finish[sid].append(rkey)
                vis_sub = qctx.vis_sub_by_talk if qctx else {}
                ordered_items: list[tuple[_ExpandedRed, int | None]] = []
                for attr in self.attribute_quest(qid, qctx, inputs, finish):
                    if (item := exp_by_key.get(attr.conv_key)) is None:
                        continue
                    sid, c0 = attr.subquest_id, item[0]
                    if sid is None:
                        tids = (
                            *((c0.talk_id,) if c0.talk_id is not None else ()),
                            *c0.alias_talk_ids,
                        )
                        sid = next((vis_sub[t] for t in tids if t in vis_sub), None)
                    ordered_items.append((item, sid))
            elif cid in ("global_dialog", "reminder"):
                ordered_items = [(item, None) for item in expanded]
            else:
                ordered_items = [
                    (item, None)
                    for _, item in sorted(
                        enumerate(expanded),
                        key=lambda p: (
                            p[1][0].talk_id if p[1][0].talk_id is not None else _MISSING_SORT_ID,
                            p[1][3],
                            p[0],
                        ),
                    )
                ]
            for seq_idx, ((conv, ol, orem, _), sub_id) in enumerate(ordered_items):
                rt_id, is_rem = len(talks) + 1, orem is not None
                has_unred, spk_pairs = self.classify_redacted(ol, orem)
                vmap, ns = (
                    (self.vf_rem, VOICE_NS_REMINDER) if is_rem else (self.vf_dlg, VOICE_NS_DIALOG)
                )
                rows = (
                    [(r.reminder.id, r.reminder.content_hash, r.next_reminder_ids) for r in orem]
                    if orem is not None
                    else [(d.node.id, d.node.content_hash, d.next_dialog_ids) for d in (ol or ())]
                )
                voiced = 0
                for l_idx, ((nid, ch, nxt), (sc, se)) in enumerate(
                    zip(rows, spk_pairs, strict=True)
                ):
                    assert ch is not None
                    voiced += nid in vmap
                    lines.append(
                        dm.RedactedLineRecord(
                            rt_id,
                            l_idx,
                            ns,
                            nid,
                            str(ch),
                            ordering.encode_dialog_id_list(nxt),
                            sc,
                            se,
                        )
                    )
                m_chs = m_en = ""
                if not is_rem and not has_unred and conv.metadata_speaker_pairs:
                    m_chs = bm.encode_str_list(
                        sorted({c for c, _ in conv.metadata_speaker_pairs if c})
                    )
                    m_en = bm.encode_str_list(
                        sorted({e for _, e in conv.metadata_speaker_pairs if e})
                    )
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
                        metadata_speakers_chs_json=m_chs,
                        metadata_speakers_en_json=m_en,
                    )
                )
        return talks, lines

    def build_redacted(
        self,
        valid_hashes: AbstractSet[int],
        beta_prov: dm.BetaProvenance,
        indexes: dl.LinkingIndexes,
        speaker_recs: list[dm.SpeakerRecord],
        dialogue_lines: Sequence[dm.DialogueLineRecord],
        counts_by_coll: Mapping[str, tuple[int, int]],
        voice_entries: Sequence[dm.DialogueVoiceEntry],
        q_ctxs: Mapping[int, _QuestCtx],
    ) -> _RedactedBuild:
        spk_pair = {r.speaker_id: (r.name_chs, r.name_en) for r in speaker_recs}
        real_pairs, real_sids = (
            defaultdict[str, set[tuple[str, str]]](set),
            defaultdict[str, set[int]](set),
        )
        for ln in dialogue_lines:
            if ln.speaker_id is not None:
                real_sids[ln.collection_id].add(ln.speaker_id)
                if (p := spk_pair.get(ln.speaker_id)) is not None:
                    real_pairs[ln.collection_id].add(p)
        an = dl.analyze_redacted_beta_dialogue(
            self.raw,
            valid_text_hashes=valid_hashes,
            beta_provenance=beta_prov,
            valid_collections_with_lines={c for c, (_, lc) in counts_by_coll.items() if lc > 0},
            normalizer=self.norm,
            real_speaker_pairs_by_collection=real_pairs,
            indexes=indexes,
        )
        if not an.redacted_nodes_by_collection:
            return _RedactedBuild(speaker_recs)
        speaker_recs, raw_fb, _ = spk.resolve_metadata_fallback_speakers(
            speaker_recs, an.metadata_speakers_by_collection
        )
        fb_ids = {
            c: rem
            for c, sids in raw_fb.items()
            if (rem := tuple(s for s in sids if s not in real_sids.get(c, ())))
        }
        rcounts = {c: len(n) for c, n in an.redacted_nodes_by_collection.items()}
        extra_acts = [
            a
            for a in an.redacted_activity_ids
            if rcounts.get(f"activity_talk:{a}", 0) > 0 and a in self.raw.activities
        ]
        cand_cids = (
            *(f"activity_talk:{a}" for a in extra_acts),
            *(f"anecdote:{a}" for a in an.withheld_anecdote_ids),
            *(f"anecdote:{a}" for a in an.redacted_anecdote_ids if a in self.raw.anecdotes),
            *an.redacted_bounded_collections,
            *an.redacted_talk_type_collections,
            *(("global_dialog",) if an.has_redacted_global_dialog else ()),
            *(("reminder",) if an.has_redacted_reminder else ()),
        )
        extra_cids = [c for c in cand_cids if rcounts.get(c, 0) > 0]
        red_cues: list[dm.RedactedVoiceCueRecord] = []
        if vrefs := {(e.source_ns, e.dialog_node_id): e.refs for e in voice_entries}:
            for cid in sorted(an.redacted_nodes_by_collection, key=_coll_sort):
                cc, samp = Counter[tuple[str, str]](), dict[tuple[str, str], str]()
                for nkey in sorted(an.redacted_nodes_by_collection[cid]):
                    for tk, sf in (
                        dv.extract_node_voice_cues([r.source_file for r in refs]).items()
                        if (refs := vrefs.get(nkey))
                        else ()
                    ):
                        cc[tk] += 1
                        if tk not in samp or sf < samp[tk]:
                            samp[tk] = sf
                for si, ((vd, vt), cnt) in enumerate(
                    sorted(cc.items(), key=lambda it: (-it[1], it[0][0], it[0][1]))
                ):
                    red_cues.append(dm.RedactedVoiceCueRecord(cid, si, vd, vt, cnt, samp[(vd, vt)]))
        red_talks, red_lines = self.materialize_redacted(an.redacted_talks_by_collection, q_ctxs)
        return _RedactedBuild(
            speaker_recs, rcounts, extra_cids, extra_acts, fb_ids, red_cues, red_talks, red_lines
        )

    def aggregate_activities(
        self,
        all_qids: Sequence[int],
        ord_ch_qs: Mapping[int, Sequence[int]],
        q_chapter: Mapping[int, int],
        convs_by_cid: Mapping[str, Sequence[dl.CanonicalConversation]],
        extra_acts: Iterable[int],
    ) -> tuple[dict[int, int], list[dm.ActivityRecord], list[dm.ActivityLinkRecord]]:
        raw, qid_set, q_acts = self.raw, set(all_qids), defaultdict[int, set[int]](set)
        for qid in all_qids:
            if (aid := raw.quests[qid].activity_id) is not None and aid in raw.activities:
                q_acts[qid].add(aid)
            for conv in convs_by_cid.get(f"quest:{qid}", ()):
                q_acts[qid].update(a for a in conv.secondary_activity_ids if a in raw.activities)
        for aq in raw.activity_quests:
            if aq.activity_id in raw.activities:
                for qid in aq.quest_ids:
                    if qid in qid_set:
                        q_acts[qid].add(aq.activity_id)
        primary_act, act_ch_qs, links = (
            dict[int, int](),
            defaultdict[tuple[int, int], set[int]](set),
            set[tuple[int, ct.ActivityTargetKind, str]](),
        )
        for qid in all_qids:
            if not (aids := q_acts.get(qid)):
                continue
            ra = raw.quests[qid].activity_id
            primary_act[qid] = ra if ra is not None and ra in aids else min(aids)
            if (ch := q_chapter.get(qid)) is not None:
                for aid in aids:
                    act_ch_qs[(aid, ch)].add(qid)
            else:
                links.update((aid, "quest", str(qid)) for aid in aids)
        for (aid, ch), lqs in act_ch_qs.items():
            if (m := ord_ch_qs.get(ch, ())) and len(lqs) == len(m):
                links.add((aid, "chapter", str(ch)))
            else:
                links.update((aid, "quest", str(q)) for q in lqs)
        for cid in convs_by_cid:
            if (
                cid.startswith("activity_talk:")
                and (aid := int(cid.split(":", 1)[1])) in raw.activities
            ):
                links.add((aid, "activity_talk", cid))
        for aid in extra_acts:
            if aid in raw.activities:
                links.add((aid, "activity_talk", f"activity_talk:{aid}"))
        acts = [
            dm.ActivityRecord(a, *self.norm.resolve_hash(raw.activities[a].name_hash))
            for a in sorted({a for a, _, _ in links})
        ]
        return primary_act, acts, [dm.ActivityLinkRecord(a, k, t) for a, k, t in sorted(links)]


def compute_dialogue_changelog(
    *,
    collections: Sequence[dm.DialogueCollectionRecord],
    conversations: Sequence[dm.ConversationRecord],
    dialogue_lines: Sequence[dm.DialogueLineRecord],
    baseline: dm.DialogueBaselineSnapshot | None,
    baseline_doc_id_by_key_chs: Mapping[str, int] | None = None,
    baseline_doc_id_by_key_en: Mapping[str, int] | None = None,
    voiced_line_ids: AbstractSet[int] | None = None,
    fallback_speaker_ids_by_collection: Mapping[str, Sequence[int]] | None = None,
    voice_entries: Sequence[dm.DialogueVoiceEntry] = (),
) -> tuple[
    list[dm.DialogueChangelogLineRecord],
    list[dm.DialogueChangelogCollectionRecord],
    list[dm.DialogueChangelogSpeakerRecord],
]:
    if baseline is None:
        return [], [], []
    extra_dlg, extra_rem = set[int](), set[int]()
    for sk, nid in baseline.line_keys:
        if sk == "reminder":
            if nid not in baseline.reminder_text_keys:
                extra_rem.add(nid)
        elif nid not in baseline.dialog_text_keys:
            extra_dlg.add(nid)
    has_extra = bool(extra_dlg or extra_rem)
    b_dlg, b_rem = baseline.dialog_text_keys.get, baseline.reminder_text_keys.get
    b_chs = baseline_doc_id_by_key_chs.get if baseline_doc_id_by_key_chs is not None else None
    b_en = baseline_doc_id_by_key_en.get if baseline_doc_id_by_key_en is not None else None
    coll_ids = {c.collection_id for c in collections}
    conv_coll_get = {c.conversation_id: c.collection_id for c in conversations}.get
    rem_convs = {c.conversation_id for c in conversations if c.source_kind == "reminder"}
    has_rem = bool(rem_convs)

    cl_cls = dm.DialogueChangelogLineRecord
    cl_lines, changed, counts = (
        list[dm.DialogueChangelogLineRecord](),
        list[tuple[dm.DialogueLineRecord, dm.DialogueChangelogLineRecord]](),
        dict[str, list[int]](),
    )
    if (
        isinstance(baseline_doc_id_by_key_chs, dict)
        and isinstance(baseline_doc_id_by_key_en, dict)
        and len(dialogue_lines) > 1000
    ):
        btks = list(map(b_dlg, map(_GET_NODE_ID, dialogue_lines)))
        bc_g = cast("Callable[[str | None], int | None]", baseline_doc_id_by_key_chs.get)
        be_g = cast("Callable[[str | None], int | None]", baseline_doc_id_by_key_en.get)
        cands = [
            ln
            for ln, btk, bc, be in zip(
                dialogue_lines, btks, map(bc_g, btks), map(be_g, btks), strict=True
            )
            if btk is None
            or (ln.doc_id_chs is not None and bc != ln.doc_id_chs)
            or (ln.doc_id_en is not None and be != ln.doc_id_en)
            or (has_rem and ln.conversation_id in rem_convs)
        ]
    else:
        cands = dialogue_lines
    for ln in cands:
        conv_id, nid = ln.conversation_id, ln.dialog_node_id
        is_rem = has_rem and conv_id in rem_convs
        dc, de = ln.doc_id_chs, ln.doc_id_en
        btk = b_rem(nid) if is_rem else b_dlg(nid)
        if (
            btk is not None
            and (b_chs is None or dc is None or b_chs(btk) == dc)
            and (b_en is None or de is None or b_en(btk) == de)
        ):
            continue
        if (cid := conv_coll_get(conv_id)) is None or cid not in coll_ids:
            continue
        kc: ct.ChangeKind | None = None
        ke: ct.ChangeKind | None = None
        oc = oe = None
        if btk is not None:
            if b_chs is not None and dc is not None:
                kc, oc = _diff_locale(dc, b_chs(btk))
            if b_en is not None and de is not None:
                ke, oe = _diff_locale(de, b_en(btk))
        elif not has_extra or nid not in (extra_rem if is_rem else extra_dlg):
            kc, ke = ("added" if dc is not None else None), ("added" if de is not None else None)
        if kc is None and ke is None:
            continue
        if (cnt := counts.get(cid)) is None:
            cnt = counts[cid] = [0, 0, 0, 0]
        if kc is not None:
            cnt[0 if kc == "added" else 2] += 1
        if ke is not None:
            cnt[1 if ke == "added" else 3] += 1
        cl = cl_cls(ln.line_id, kc, ke, oc, oe)
        cl_lines.append(cl)
        changed.append((ln, cl))

    eff_voiced = voiced_line_ids
    if eff_voiced is None and voice_entries and changed:
        ch_keys = {
            (int(has_rem and ln.conversation_id in rem_convs), ln.dialog_node_id)
            for ln, _ in changed
        }
        v_hit = {
            k
            for e in voice_entries
            if (k := (int(e.source_ns == VOICE_NS_REMINDER), e.dialog_node_id)) in ch_keys
        }
        eff_voiced = {
            ln.line_id
            for ln, _ in changed
            if (int(has_rem and ln.conversation_id in rem_convs), ln.dialog_node_id) in v_hit
        }

    fb_map = fallback_speaker_ids_by_collection or {}
    cl_colls, cl_fb = list[dm.DialogueChangelogCollectionRecord](), dict[str, list[int]]()
    for coll in collections:
        cid, rcnt = coll.collection_id, coll.redacted_line_count
        if (cnt := counts.get(cid)) is None and not rcnt:
            continue
        nc, ne, mc, me = cnt if cnt is not None else (0, 0, 0, 0)
        is_new = (
            coll.kind in ct.BOUNDED_COLLECTION_KINDS and cid not in baseline.bounded_collection_ids
        )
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
    raw: dm.RawDialogueSnapshot,
    sub_order_by_q: Mapping[int, Mapping[int, int]],
    sub_to_q: Mapping[int, int],
    valid_subs: AbstractSet[str],
    codex_block_subs: Mapping[int, Sequence[int | None]],
    quest_conv_order: Mapping[int, Sequence[tuple[str, int | None]]],
    conv_by_key: Mapping[str, dl.CanonicalConversation],
) -> list[dm.QuestSubtitleRecord]:
    if not raw.cutscene_subtitles or not valid_subs:
        return []
    links_by_q: dict[int, dict[int, int | None]] = defaultdict(dict)
    codex_pos, assigned = dict[tuple[int, int], tuple[int, int]](), set[int]()

    def set_link(qid: int, cs_id: int, sub_id: int | None) -> None:
        if cs_id not in links_by_q[qid] or (links_by_q[qid][cs_id] is None and sub_id is not None):
            links_by_q[qid][cs_id] = sub_id
        assigned.add(cs_id)

    for qid in sorted(raw.codex_quests):
        if qid not in raw.quests:
            continue
        vsubs, bsubs = sub_order_by_q.get(qid, ()), codex_block_subs.get(qid, ())
        for s_idx, csub in enumerate(raw.codex_quests[qid].subquests):
            msub = bsubs[s_idx] if s_idx < len(bsubs) else None
            for i_ord, it in enumerate(csub.items):
                if (cs_id := it.cutscene_index) is None or cs_id not in raw.cutscene_subtitles:
                    continue
                codex_pos.setdefault((qid, cs_id), (s_idx, i_ord))
                fb = cs_id if cs_id in vsubs else (cs_id // 100 if cs_id // 100 in vsubs else None)
                set_link(qid, cs_id, msub if msub is not None else fb)

    for qid in sorted(raw.quest_binoutputs):
        if qid in raw.quests:
            for sub in raw.quest_binoutputs[qid].subquests:
                for cond in sub.finish_conds:
                    if cond.type == _QUEST_CONTENT_FINISH_PLOT:
                        for p in cond.param:
                            if p in raw.cutscene_subtitles:
                                set_link(qid, p, sub.sub_id)

    for cs_id in sorted(raw.cutscene_subtitles):
        if cs_id in assigned:
            continue
        for q_cand, s_cand in (
            (sub_to_q.get(cs_id), cs_id),
            (sub_to_q.get(cs_id // 100), cs_id // 100),
            (cs_id // 100 if cs_id // 100 in raw.quests else None, None),
            (cs_id // 10000 if cs_id // 10000 in raw.quests else None, None),
        ):
            if q_cand is not None:
                links_by_q[q_cand].setdefault(cs_id, s_cand)
                break

    records: list[dm.QuestSubtitleRecord] = []
    for qid in sorted(links_by_q):
        s_ords = sub_order_by_q.get(qid, {})
        s_convs: dict[int, list[tuple[int, dl.CanonicalConversation]]] = defaultdict(list)
        for c_seq, (ck, c_sub) in enumerate(quest_conv_order.get(qid, ())):
            if c_sub is not None and (conv := conv_by_key.get(ck)) is not None:
                s_convs[c_sub].append((c_seq, conv))
        entries: list[
            tuple[tuple[int, int, int, int, int, int, int], int | None, int, str, int | None]
        ] = []
        for cs_id, sub_id in links_by_q[qid].items():
            esub, after = sub_id if sub_id in s_ords else None, None
            if esub is not None and (sconvs := s_convs.get(esub)):
                if (cpos := codex_pos.get((qid, cs_id))) is not None:
                    if any(
                        (cp := c.codex_pos_by_quest.get(qid)) is not None and cp > cpos
                        for _, c in sconvs
                    ):
                        prec = [
                            s
                            for s, c in sconvs
                            if (cp := c.codex_pos_by_quest.get(qid)) is not None and cp < cpos
                        ]
                        after = max(prec) if prec else -1
                elif ia_seqs := [
                    s
                    for s, c in sconvs
                    if c.perform_cfg
                    and (ia := raw.interaction_infos.get(c.perform_cfg)) is not None
                    and cs_id in ia.cutscene_ids
                ]:
                    anc = max(ia_seqs)
                    if any(s > anc for s, _ in sconvs):
                        after = anc
            sub_s = (0, s_ords[esub], esub) if esub is not None else (1, 0, 0)
            pos_s = (0, after) if after is not None else (1, 0)
            for k_idx, sk in enumerate(raw.cutscene_subtitles[cs_id].subtitle_keys):
                if sk in valid_subs:
                    entries.append(((*sub_s, *pos_s, cs_id, k_idx), esub, cs_id, sk, after))
        entries.sort(key=operator.itemgetter(0))
        seen, seq = set[tuple[int, str]](), 0
        for _, esub, cs_id, sk, after in entries:
            if (cs_id, sk) not in seen:
                seen.add((cs_id, sk))
                records.append(
                    dm.QuestSubtitleRecord(
                        quest_id=qid,
                        subquest_id=esub,
                        cutscene_id=cs_id,
                        subtitle_key=sk,
                        seq_idx=seq,
                        after_conv_seq_idx=after,
                    )
                )
                seq += 1
    return records


def _make_norm(
    raw_chs: Mapping[str, str] | None,
    raw_en: Mapping[str, str] | None,
    man_chs: Mapping[str, str] | None,
    man_en: Mapping[str, str] | None,
    subs: SubstitutionTable | None,
) -> spk.SpeakerNormalizer:
    assert raw_chs is not None and raw_en is not None
    return spk.SpeakerNormalizer(
        raw_textmap_chs=raw_chs,
        raw_textmap_en=raw_en,
        manual_textmap_chs=man_chs,
        manual_textmap_en=man_en,
        substitutions=subs,
    )


def _assemble_core(
    raw: dm.RawDialogueSnapshot,
    valid_hashes: AbstractSet[int],
    valid_subs: AbstractSet[str],
    norm: spk.SpeakerNormalizer,
    prev_base: dm.DialogueBaselineSnapshot | None,
    beta_prov: dm.BetaProvenance | None,
    voice_entries: Sequence[dm.DialogueVoiceEntry] = (),
    *,
    derive_base: bool = False,
) -> tuple[dm.DialogueBuildResult, dm.DialogueBaselineSnapshot | None]:
    vf_dlg, vf_rem = dict[int, str](), dict[int, str]()
    for e in voice_entries:
        (vf_rem if e.source_ns == VOICE_NS_REMINDER else vf_dlg)[e.dialog_node_id] = (
            e.refs[0].source_file if e.refs else ""
        )
    env = _Env(raw, norm, vf_dlg, vf_rem)
    indexes = dl.build_linking_indexes(raw) if beta_prov is not None else None
    all_convs, conv_by_key = dl.deduplicate_and_link_conversations(
        raw, valid_text_hashes=valid_hashes, indexes=indexes
    )
    derived_base = (
        dl.build_dialogue_baseline_from_convs(raw, all_convs, valid_text_hashes=valid_hashes)
        if derive_base
        else None
    )
    claimed_gd, claimed_rem = dl.collect_claimed_pool_ids(all_convs)

    ol_by_conv: dict[str, list[ordering.OrderedDialogLine]] = {}
    orem_by_conv: dict[str, list[ordering.OrderedReminderLine]] = {}
    convs_by_cid: dict[str, list[dl.CanonicalConversation]] = defaultdict(list)
    for conv in all_convs:
        if conv.source_kind == "reminder":
            if conv.reminders:
                orem_by_conv[conv.conv_key] = _order_reminders(conv.reminders)
                convs_by_cid[conv.owner_collection_id].append(conv)
        elif ol := env.order_dialog(conv):
            ol_by_conv[conv.conv_key] = ol
            convs_by_cid[conv.owner_collection_id].append(conv)

    gd_comps = ordering.split_global_dialog_components(
        raw.global_dialog_nodes,
        frozenset(n.id for n in raw.global_dialog_nodes if n.content_hash in valid_hashes)
        - claimed_gd,
    )
    rem_comps = ordering.split_reminder_components(
        raw.reminders,
        frozenset(r.id for r in raw.reminders if r.content_hash in valid_hashes) - claimed_rem,
    )

    codex_ch, codex_sort = dl.build_codex_chapter_maps(raw.quest_codex)
    all_qids = sorted(raw.quests)
    q_families = {
        q: _QUEST_TYPE_TO_FAMILY.get(raw.quests[q].quest_type or "", "AQ") for q in all_qids
    }
    q_titles = {q: norm.resolve_hash(raw.quests[q].title_hash) for q in all_qids}
    s_track = {q: t for q in all_qids if (t := raw.quests[q].suggest_track_quests)}
    ch_qs, q_chapter = defaultdict[int, list[int]](list), dict[int, int]()
    for q in all_qids:
        if (ch := dl.effective_quest_chapter_id(raw.quests[q], raw.chapters, codex_ch)) is not None:
            ch_qs[ch].append(q)
            q_chapter[q] = ch
    hidden_qs = {q for q, r in raw.quests.items() if r.show_type == ordering.QUEST_SHOW_HIDDEN}
    ord_ch_qs = {
        ch: ordering.order_chapter_quests(
            raw.chapters[ch],
            mids,
            codex_order=codex_sort.get(ch),
            suggest_track=s_track,
            pre_quests=raw.quest_pre_quests,
            hidden_quests=hidden_qs,
        )
        for ch, mids in ch_qs.items()
    }
    q_ch_seq = {q: i for mids in ord_ch_qs.values() for i, q in enumerate(mids)}

    codex_bsubs = dl.resolve_codex_block_subquests_map(raw)
    q_conv_order, q_ctxs, sub_order_by_q, sub_to_q = (
        dict[int, list[tuple[str, int | None]]](),
        dict[int, _QuestCtx](),
        dict[int, dict[int, int]](),
        dict[int, int](),
    )
    subquest_recs, seen_subs = list[dm.SubquestRecord](), set[int]()
    for qid in all_qids:
        qb = raw.quest_binoutputs.get(qid)
        uniq_subs, seen_q = list[dm.RawSubquest](), set[int]()
        for s in qb.subquests if qb is not None else ():
            if s.sub_id in seen_q:
                continue
            seen_q.add(s.sub_id)
            if s.sub_id in seen_subs:
                logger.warning(
                    "Duplicate subquest_id %d across quests; skipping in quest_id=%d", s.sub_id, qid
                )
                continue
            seen_subs.add(s.sub_id)
            uniq_subs.append(s)
        cseq = [s for s in codex_bsubs.get(qid, ()) if s is not None]
        eff_ord = ordering.compute_effective_subquest_orders(
            uniq_subs, codex_sub_seq=cseq, quest_talks=qb.talks if qb is not None else ()
        )
        s_subs = sorted(uniq_subs, key=lambda s: (eff_ord[s.sub_id], s.sub_id))
        has_d, q_ords = dict[int, bool](), dict[int, int]()
        for s in s_subs:
            dc, de = norm.resolve_hash(s.desc_hash)
            sc, se = norm.resolve_hash(s.step_desc_hash)
            o = eff_ord[s.sub_id]
            has_d[s.sub_id], q_ords[s.sub_id], sub_to_q[s.sub_id] = (
                bool(dc or de or sc or se),
                o,
                qid,
            )
            subquest_recs.append(dm.SubquestRecord(s.sub_id, qid, o, dc, de, sc, se))
        qctx = q_ctxs[qid] = _QuestCtx(s_subs, has_d, eff_ord, cseq)
        sub_order_by_q[qid] = q_ords
        if not (q_convs := convs_by_cid.get(f"quest:{qid}")):
            q_conv_order[qid] = []
            continue
        fmap, inputs = defaultdict[int, list[str]](list), list[ordering.QuestConversationInput]()
        for conv in {c.conv_key: c for c in q_convs}.values():
            if conv.source_kind == "reminder":
                init_d, nids = conv.reminders[0].id, tuple(r.id for r in conv.reminders)
            else:
                ol = ol_by_conv[conv.conv_key]
                init_d, nids = _eff_init(conv, ol), tuple(ln.node.id for ln in ol)
            inputs.append(env.quest_input(conv, qid, conv.conv_key, init_d, nids))
            for ds in conv.finish_subs_by_quest.get(qid, ()):
                fmap[ds].append(conv.conv_key)
        qctx.vis_inputs, qctx.vis_finish = inputs, fmap
        attributed = env.attribute_quest(qid, qctx, inputs, fmap)
        q_conv_order[qid] = [(a.conv_key, a.subquest_id) for a in attributed]
        for a in attributed:
            if a.subquest_id is not None:
                c = conv_by_key[a.conv_key]
                for tid in (*((c.talk_id,) if c.talk_id is not None else ()), *c.alias_talk_ids):
                    qctx.vis_sub_by_talk.setdefault(tid, a.subquest_id)

    quest_subtitles = _build_quest_subtitles(
        raw, sub_order_by_q, sub_to_q, valid_subs, codex_bsubs, q_conv_order, conv_by_key
    )

    def c_init(c: dl.CanonicalConversation) -> int:
        return (
            c.reminders[0].id
            if c.source_kind == "reminder"
            else _eff_init(c, ol_by_conv[c.conv_key])
        )

    entries_by_coll: dict[str, list[_CollEntry]] = {
        f"quest:{q}": [
            (ck, sid, conv_by_key[ck].owner_link_source or "unassociated")
            for ck, sid in q_conv_order[q]
        ]
        for q in all_qids
    }
    for cid, c_list in convs_by_cid.items():
        if cid.startswith("quest:"):
            continue
        if cid.startswith("talk_type:"):
            keys = sorted(
                {c.conv_key for c in c_list},
                key=lambda ck: (
                    conv_by_key[ck].talk_id
                    if conv_by_key[ck].talk_id is not None
                    else _MISSING_SORT_ID,
                    c_init(conv_by_key[ck]),
                    ck,
                ),
            )
            entries_by_coll[cid] = [(ck, None, "unassociated") for ck in keys]
        else:
            uniq = list({c.conv_key: c for c in c_list}.values())
            vo = (
                {
                    c.conv_key: env.voice_sig(
                        c.source_kind,
                        (r.id for r in c.reminders)
                        if c.source_kind == "reminder"
                        else (ln.node.id for ln in ol_by_conv[c.conv_key]),
                    )
                    for c in uniq
                }
                if cid.startswith("activity_talk:") and (vf_dlg or vf_rem)
                else None
            )
            g_in = [
                ordering.GroupConversationInput(
                    c.conv_key,
                    c.talk_id,
                    c.alias_talk_ids,
                    c.origin_kind,
                    c_init(c),
                    c.owner_next_talks,
                )
                for c in uniq
            ]
            entries_by_coll[cid] = [
                (ck, None, conv_by_key[ck].owner_link_source or "unassociated")
                for ck in ordering.order_group_conversations(g_in, vo_sigs=vo)
            ]

    conv_recs: list[dm.ConversationRecord] = []
    counts_by_coll: dict[str, tuple[int, int]] = defaultdict(lambda: (0, 0))
    staged_lines, staged_sigs = list[_StagedLine](), list[spk.ResolvedLineSignals]()
    sig_cache, rem_cache = (
        dict[_SigKey, spk.ResolvedLineSignals](),
        dict[int | None, spk.ResolvedLineSignals](),
    )
    enc, npcs, gads = ordering.encode_dialog_id_list, raw.npcs, raw.gadgets

    add_sig, add_line = staged_sigs.append, staged_lines.append

    def stage_dlg(conv_id: int, cid: str, ol: Sequence[ordering.OrderedDialogLine]) -> None:
        for it in ol:
            n = it.node
            assert n.content_hash is not None
            k: _SigKey = (n.talk_role_type, n.talk_role_id, n.role_name_hash, n.title_hash)
            if (sig := sig_cache.get(k)) is None:
                sig = sig_cache[k] = spk.resolve_line_signals(norm, npcs, gads, *k)
            add_sig(sig)
            row = (
                conv_id,
                cid,
                it.seq_idx,
                n.id,
                n.content_hash,
                enc(it.next_dialog_ids),
                it.is_choice,
            )
            add_line(row)

    def stage_rem(conv_id: int, cid: str, orem: Sequence[ordering.OrderedReminderLine]) -> None:
        for it in orem:
            r = it.reminder
            assert r.content_hash is not None
            if (sig := rem_cache.get(r.speaker_hash)) is None:
                sig = rem_cache[r.speaker_hash] = spk.resolve_line_signals(
                    norm,
                    npcs,
                    gads,
                    spk.TALK_ROLE_REMINDER,
                    None,
                    reminder_speaker_hash=r.speaker_hash,
                )
            add_sig(sig)
            row = (conv_id, cid, it.seq_idx, r.id, r.content_hash, enc(it.next_reminder_ids), False)
            add_line(row)

    def add_conv(
        cid: str,
        ck: str,
        sk: ct.ConversationSourceKind,
        lsrc: str,
        init_id: int,
        seq: int,
        cnt: int,
        sub_id: int | None = None,
        conv: dl.CanonicalConversation | None = None,
        o_label: tuple[str, str] = _EMPTY_PAIR,
        conds: str = "",
    ) -> int:
        conv_id = len(conv_recs) + 1
        rec = dm.ConversationRecord(
            conversation_id=conv_id,
            conv_key=f"{cid}/{ck}",
            collection_id=cid,
            subquest_id=sub_id,
            source_kind=sk,
            link_source=lsrc,
            talk_id=conv.talk_id if conv else None,
            talk_type=conv.talk_type if conv else None,
            init_dialog_id=init_id,
            seq_idx=seq,
            line_count=cnt,
            origin_kind=conv.origin_kind if conv else None,
            origin_label_chs=o_label[0],
            origin_label_en=o_label[1],
            has_dialog_chains=conv.has_dialog_chains if conv else False,
            conds_json=conds,
        )
        conv_recs.append(rec)
        return conv_id

    for cid in sorted(entries_by_coll, key=_coll_sort):
        entries, coll_lines = entries_by_coll[cid], 0
        is_lbl = cid in ("talk_type:FREE", "talk_type:GADGET")
        for seq_idx, (ck, sub_id, lsrc) in enumerate(entries):
            conv = conv_by_key[ck]
            if conv.source_kind == "reminder":
                orem = orem_by_conv[ck]
                coll_lines += len(orem)
                fid = orem[0].reminder.id
                c_id = add_conv(cid, ck, "reminder", lsrc, fid, seq_idx, len(orem), sub_id)
                stage_rem(c_id, cid, orem)
                continue
            ol = ol_by_conv[ck]
            coll_lines += len(ol)
            o_lbl = _EMPTY_PAIR
            if (
                conv.origin_kind == "gift_set"
                and conv.gift_suite_id is not None
                and (suite := raw.furniture_suites.get(conv.gift_suite_id))
            ):
                o_lbl = norm.resolve_hash(suite.name_hash)
            elif is_lbl:
                if conv.origin_npc_id is not None and (npc := npcs.get(conv.origin_npc_id)):
                    o_lbl = norm.resolve_hash(npc.name_hash)
                if not any(o_lbl):
                    o_lbl = env.gadget_label(ol)
            conds = env.cond_badges_json(
                conv.owner_begin_conds, conv.owner_begin_cond_comb, cid, sub_to_q, q_titles
            )
            init_id = _eff_init(conv, ol)
            c_id = add_conv(
                cid,
                ck,
                conv.source_kind,
                lsrc,
                init_id,
                seq_idx,
                len(ol),
                sub_id,
                conv,
                o_lbl,
                conds,
            )
            stage_dlg(c_id, cid, ol)
        counts_by_coll[cid] = (len(entries), coll_lines)

    gd_k: ct.ConversationSourceKind = "global_dialog"
    for i, dcomp in enumerate(gd_comps):
        fid = dcomp[0].node.id
        stage_dlg(add_conv(gd_k, str(fid), gd_k, gd_k, fid, i, len(dcomp)), gd_k, dcomp)
    if gd_comps:
        counts_by_coll[gd_k] = (len(gd_comps), sum(len(c) for c in gd_comps))
    rm_k: ct.ConversationSourceKind = "reminder"
    for i, rcomp in enumerate(rem_comps):
        fid = rcomp[0].reminder.id
        stage_rem(add_conv(rm_k, str(fid), rm_k, rm_k, fid, i, len(rcomp)), rm_k, rcomp)
    if rem_comps:
        counts_by_coll[rm_k] = (len(rem_comps), sum(len(c) for c in rem_comps))

    speaker_recs, unified = spk.unify_speakers(
        staged_sigs, unique_signals=itertools.chain(sig_cache.values(), rem_cache.values())
    )
    dl_cls = dm.DialogueLineRecord
    dialogue_lines: list[dm.DialogueLineRecord] = []
    add_dl = dialogue_lines.append
    for lid, ((cn, cid, sq, nid, ch, nxt, ich), u) in enumerate(
        zip(staged_lines, unified, strict=True), 1
    ):
        u_sp = (
            u.speaker_id,
            u.override_speaker_id,
            u.title_speaker_id,
            u.talk_role_type,
            u.talk_role_id,
        )
        add_dl(dl_cls(lid, cn, cid, sq, nid, str(ch), None, None, *u_sp, ich, nxt))

    voiced_ids, voiced_by_coll = set[int](), dict[str, int]()
    if vf_dlg or vf_rem:
        rem_convs = {c.conversation_id for c in conv_recs if c.source_kind == "reminder"}
        for ln in dialogue_lines:
            vmap = vf_rem if rem_convs and ln.conversation_id in rem_convs else vf_dlg
            if ln.dialog_node_id in vmap:
                voiced_ids.add(ln.line_id)
                voiced_by_coll[ln.collection_id] = voiced_by_coll.get(ln.collection_id, 0) + 1

    rb = _RedactedBuild(speaker_recs)
    if beta_prov is not None:
        assert indexes is not None
        rb = env.build_redacted(
            valid_hashes,
            beta_prov,
            indexes,
            speaker_recs,
            dialogue_lines,
            counts_by_coll,
            voice_entries,
            q_ctxs,
        )

    q_act, act_recs, act_links = env.aggregate_activities(
        all_qids, ord_ch_qs, q_chapter, convs_by_cid, rb.extra_acts
    )
    quest_recs: list[dm.QuestRecord] = []
    for q in all_qids:
        rq = raw.quests[q]
        rec_q = dm.QuestRecord(
            q,
            f"quest:{q}",
            q_chapter.get(q),
            q_ch_seq.get(q, 0),
            rq.series,
            rq.quest_tag,
            q_act.get(q),
        )
        quest_recs.append(rec_q)
    chapter_recs: list[dm.ChapterRecord] = []
    for ch_id in sorted(ord_ch_qs):
        ch, mids = raw.chapters[ch_id], ord_ch_qs[ch_id]
        tp = norm.resolve_hash(ch.title_hash)
        fam = _select_chapter_primary_family(ch, mids, q_families, q_titles, tp)
        im, nm = norm.resolve_hash(ch.image_title_hash), norm.resolve_hash(ch.num_hash)
        cc = sum(counts_by_coll[f"quest:{q}"][0] for q in mids)
        lc = sum(counts_by_coll[f"quest:{q}"][1] for q in mids)
        rc = sum(rb.rcounts.get(f"quest:{q}", 0) for q in mids)
        chapter_recs.append(
            dm.ChapterRecord(
                ch_id, fam, ch.style, ch.group_id, *im, *nm, *tp, len(mids), cc, lc, rc
            )
        )
    all_cids = sorted(
        {
            *(f"quest:{q}" for q in all_qids),
            *convs_by_cid,
            *((gd_k,) if gd_comps else ()),
            *((rm_k,) if rem_comps else ()),
            *rb.extra_cids,
        },
        key=_coll_sort,
    )
    coll_recs: list[dm.DialogueCollectionRecord] = []
    for cid in all_cids:
        kind, sort_order, source_id = _parse_collection_meta(cid)
        if kind == "quest" and source_id is not None:
            qf: ct.QuestFamily | None = q_families[source_id]
            title, desc = q_titles[source_id], norm.resolve_hash(raw.quests[source_id].desc_hash)
        else:
            qf, (title, desc) = None, env.coll_title_desc(cid)
        ccnt, lcnt = counts_by_coll[cid]
        rc, vc = rb.rcounts.get(cid, 0), voiced_by_coll.get(cid, 0)
        rec_c = dm.DialogueCollectionRecord(
            cid, kind, qf, sort_order, source_id, *title, *desc, lcnt, ccnt, rc, vc
        )
        coll_recs.append(rec_c)

    csc = spk.build_collection_speaker_counts(
        dialogue_lines, voiced_line_ids=voiced_ids, fallback_speaker_ids_by_collection=rb.fb_ids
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
        dialogue_lines=dialogue_lines,
        collection_speaker_counts=csc,
        voice_entries=list(voice_entries),
        redacted_voice_cues=rb.cues,
        redacted_talks=rb.talks,
        redacted_lines=rb.lines,
    )
    return (
        patch_preassembled_baseline_flags(result, prev_base) if prev_base is not None else result
    ), derived_base


def build_preassembled_dialogue_snapshot(
    raw: dm.RawDialogueSnapshot,
    *,
    valid_text_hashes: AbstractSet[int],
    valid_subtitle_keys: AbstractSet[str] | None = None,
    raw_textmap_chs: Mapping[str, str],
    raw_textmap_en: Mapping[str, str],
    manual_textmap_chs: Mapping[str, str] | None = None,
    manual_textmap_en: Mapping[str, str] | None = None,
    substitutions: SubstitutionTable | None = None,
    previous_baseline: dm.DialogueBaselineSnapshot | None = None,
    beta_provenance: dm.BetaProvenance | None = None,
    voice_entries: Sequence[dm.DialogueVoiceEntry] = (),
) -> dm.DialogueBuildResult:
    norm = _make_norm(
        raw_textmap_chs, raw_textmap_en, manual_textmap_chs, manual_textmap_en, substitutions
    )
    with dm.suspend_gc():
        return _assemble_core(
            raw,
            valid_text_hashes,
            valid_subtitle_keys or frozenset(),
            norm,
            previous_baseline,
            beta_provenance,
            voice_entries,
        )[0]


def build_preassembled_dialogue_snapshot_with_baseline(
    raw: dm.RawDialogueSnapshot,
    *,
    valid_text_hashes: AbstractSet[int],
    valid_subtitle_keys: AbstractSet[str] | None = None,
    raw_textmap_chs: Mapping[str, str],
    raw_textmap_en: Mapping[str, str],
    manual_textmap_chs: Mapping[str, str] | None = None,
    manual_textmap_en: Mapping[str, str] | None = None,
    substitutions: SubstitutionTable | None = None,
    previous_baseline: dm.DialogueBaselineSnapshot | None = None,
    beta_provenance: dm.BetaProvenance | None = None,
    voice_entries: Sequence[dm.DialogueVoiceEntry] = (),
) -> tuple[dm.DialogueBuildResult, dm.DialogueBaselineSnapshot]:
    norm = _make_norm(
        raw_textmap_chs, raw_textmap_en, manual_textmap_chs, manual_textmap_en, substitutions
    )
    with dm.suspend_gc():
        res, base = _assemble_core(
            raw,
            valid_text_hashes,
            valid_subtitle_keys or frozenset(),
            norm,
            previous_baseline,
            beta_provenance,
            voice_entries,
            derive_base=True,
        )
        assert base is not None
        return res, base


def patch_preassembled_baseline_flags(
    prebuilt: dm.DialogueBuildResult, previous_baseline: dm.DialogueBaselineSnapshot
) -> dm.DialogueBuildResult:
    bch, bact, rep = (
        previous_baseline.chapter_ids,
        previous_baseline.activity_ids,
        msgspec.structs.replace,
    )
    return rep(
        prebuilt,
        chapters=[
            c if c.is_new == (w := c.chapter_id not in bch) else rep(c, is_new=w)
            for c in prebuilt.chapters
        ],
        activities=[
            a if a.is_new == (w := a.activity_id not in bact) else rep(a, is_new=w)
            for a in prebuilt.activities
        ],
    )


def patch_preassembled_dialogue_result(
    prebuilt: dm.DialogueBuildResult,
    *,
    missing_keys: Sequence[str],
    doc_id_by_key_chs: Mapping[str, int],
    doc_id_by_key_en: Mapping[str, int],
    subtitle_doc_id_by_key_chs: Mapping[str, int] | None = None,
    subtitle_doc_id_by_key_en: Mapping[str, int] | None = None,
    previous_baseline: dm.DialogueBaselineSnapshot | None = None,
    baseline_doc_id_by_key_chs: Mapping[str, int] | None = None,
    baseline_doc_id_by_key_en: Mapping[str, int] | None = None,
    in_place: bool = False,
) -> dm.DialogueBuildResult | None:
    if missing_keys and any(k in doc_id_by_key_chs or k in doc_id_by_key_en for k in missing_keys):
        return None
    sub_chs, sub_en = subtitle_doc_id_by_key_chs or {}, subtitle_doc_id_by_key_en or {}
    rep, lines = msgspec.structs.replace, prebuilt.dialogue_lines
    with dm.suspend_gc():
        tks = list(map(_GET_TEXT_KEY, lines))
        d_chs, d_en = list(map(doc_id_by_key_chs.get, tks)), list(map(doc_id_by_key_en.get, tks))
        del tks
        if any(c is None and e is None for c, e in zip(d_chs, d_en, strict=True)):
            return None
        if in_place:
            for ln, c, e in zip(lines, d_chs, d_en, strict=True):
                ln.doc_id_chs, ln.doc_id_en = c, e
            patched_lines = lines
        else:
            patched_lines = [
                rep(ln, doc_id_chs=c, doc_id_en=e)
                for ln, c, e in zip(lines, d_chs, d_en, strict=True)
            ]

        patched_subs, seq_by_q = list[dm.QuestSubtitleRecord](), defaultdict[int, int](int)
        for sr in prebuilt.quest_subtitles:
            sc, se = sub_chs.get(sr.subtitle_key), sub_en.get(sr.subtitle_key)
            if sc is not None or se is not None:
                seq = seq_by_q[sr.quest_id]
                seq_by_q[sr.quest_id] = seq + 1
                patched_subs.append(rep(sr, seq_idx=seq, doc_id_chs=sc, doc_id_en=se))

        if previous_baseline is None:
            return rep(prebuilt, quest_subtitles=patched_subs, dialogue_lines=patched_lines)

        flagged = patch_preassembled_baseline_flags(prebuilt, previous_baseline)
        fb_map: dict[str, list[int]] = defaultdict(list)
        for rec in prebuilt.collection_speaker_counts:
            if rec.is_metadata_fallback:
                fb_map[rec.collection_id].append(rec.speaker_id)
        cl_lines, cl_colls, cl_spks = compute_dialogue_changelog(
            collections=prebuilt.collections,
            conversations=prebuilt.conversations,
            dialogue_lines=patched_lines,
            baseline=previous_baseline,
            baseline_doc_id_by_key_chs=baseline_doc_id_by_key_chs,
            baseline_doc_id_by_key_en=baseline_doc_id_by_key_en,
            fallback_speaker_ids_by_collection=fb_map,
            voice_entries=prebuilt.voice_entries,
        )
        return rep(
            flagged,
            previous_version=previous_baseline.version,
            quest_subtitles=patched_subs,
            dialogue_lines=patched_lines,
            changelog_lines=cl_lines,
            changelog_collections=cl_colls,
            changelog_speakers=cl_spks,
        )


def build_dialogue_snapshot(
    raw: dm.RawDialogueSnapshot,
    *,
    doc_id_by_key_chs: Mapping[str, int],
    doc_id_by_key_en: Mapping[str, int],
    subtitle_doc_id_by_key_chs: Mapping[str, int] | None = None,
    subtitle_doc_id_by_key_en: Mapping[str, int] | None = None,
    raw_textmap_chs: Mapping[str, str] | None = None,
    raw_textmap_en: Mapping[str, str] | None = None,
    manual_textmap_chs: Mapping[str, str] | None = None,
    manual_textmap_en: Mapping[str, str] | None = None,
    substitutions: SubstitutionTable | None = None,
    previous_baseline: dm.DialogueBaselineSnapshot | None = None,
    baseline_doc_id_by_key_chs: Mapping[str, int] | None = None,
    baseline_doc_id_by_key_en: Mapping[str, int] | None = None,
    beta_provenance: dm.BetaProvenance | None = None,
    voice_entries: Sequence[dm.DialogueVoiceEntry] = (),
) -> dm.DialogueBuildResult:
    norm = _make_norm(
        raw_textmap_chs, raw_textmap_en, manual_textmap_chs, manual_textmap_en, substitutions
    )
    with dm.suspend_gc():
        valid_hashes = {
            h
            for h in dm.iter_raw_content_hashes(raw)
            if (tk := str(h)) in doc_id_by_key_chs or tk in doc_id_by_key_en
        }
        sub_chs, sub_en = subtitle_doc_id_by_key_chs or {}, subtitle_doc_id_by_key_en or {}
        prebuilt = _assemble_core(
            raw,
            valid_hashes,
            sub_chs.keys() | sub_en.keys(),
            norm,
            None,
            beta_provenance,
            voice_entries,
        )[0]
        patched = patch_preassembled_dialogue_result(
            prebuilt,
            missing_keys=(),
            doc_id_by_key_chs=doc_id_by_key_chs,
            doc_id_by_key_en=doc_id_by_key_en,
            subtitle_doc_id_by_key_chs=subtitle_doc_id_by_key_chs,
            subtitle_doc_id_by_key_en=subtitle_doc_id_by_key_en,
            previous_baseline=previous_baseline,
            baseline_doc_id_by_key_chs=baseline_doc_id_by_key_chs,
            baseline_doc_id_by_key_en=baseline_doc_id_by_key_en,
            in_place=True,
        )
        assert patched is not None
        return patched
