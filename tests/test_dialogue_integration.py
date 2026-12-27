from __future__ import annotations

import dataclasses
import json
import logging
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from functools import partial
from pathlib import Path

import msgspec
import pytest

from homodgcat import query as q
from homodgcat.bundle import models as bm
from homodgcat.bundle.manifest import read_sqlite_stats
from homodgcat.core.types import TALK_ROLE_PLAYER, Locale
from homodgcat.core.version import encode_version
from homodgcat.dialogue import assembler as asm
from homodgcat.dialogue import dedup_link as dl
from homodgcat.dialogue import models as dm
from homodgcat.dialogue import pipeline as dp
from homodgcat.dialogue import speakers as spk_mod
from homodgcat.dialogue.extractors import DialogueBlobCache, extract_raw_dialogue_snapshot
from homodgcat.dialogue.ordering import encode_dialog_id_list
from homodgcat.pipeline.builder import build_bundle
from homodgcat.schemas.loader import resolve_field_mapping
from homodgcat.schemas.models import BINOUTPUT_QUEST_GROUP, BINOUTPUT_TALK_GROUP
from homodgcat.sources.base import DIALOGUE_TREE_PATHS
from homodgcat.sources.dir_reader import DirectorySnapshotReader
from homodgcat.sources.git_reader import GitSnapshotReader
from homodgcat.sources.timeline import SnapshotTimeline, load_timeline

from . import _dlg_fixtures as dlg
from . import _fixtures as fx

type _Bundle = tuple[Path, bm.Manifest]
type _TupS = Sequence[tuple[str, int]]
type _Obj = dict[str, object]
type _IO = int | None
type _SO = str | None
type _TM = Mapping[str, str] | None
type _BO = dm.DialogueBaselineSnapshot | None
type _Rbs = list[q.RubyAnnotation] | None
type _DLS = q.DialogueLineSecondary
type _CCS = q.ConversationContextSecondary

_T1 = ("speakers", "chapters", "activities", "activity_links", "dialogue_collections", "quests")
_T2 = ("subquests", "quest_subtitles", "conversations", "dialogue_lines")
_T3 = ("collection_speaker_counts", "dialogue_changelog_collections", "dialogue_changelog_speakers")
_DLG_TABLES = (*_T1, *_T2, *_T3)
_SUBS = fx.default_substitutions()
_SK1 = {"q": "quests", "ot": "ordinary_talks", "ct": "coop_talks", "qb": "quest_binoutputs"}
_SK2 = {"ch": "chapters", "act": "activities", "aq": "activity_quests", "an": "anecdotes"}
_SK3 = {"te": "talk_excel_links", "ag": "activity_group_links", "sg": "storyboard_group_links"}
_SK4 = {"gg": "gadget_group_links", "gd": "global_dialog_nodes", "rm": "reminders", "np": "npcs"}
_SK5 = {"qc": "quest_codex", "cx": "codex_quests", "cs": "cutscene_subtitles"}
_SNAP_K = {**_SK1, **_SK2, **_SK3, **_SK4, **_SK5, "ia": "interaction_infos"}
_DK1 = {"prev": "previous_version", "spks": "speakers", "chs": "chapters", "acts": "activities"}
_DK2 = {"alinks": "activity_links", "colls": "collections", "qs": "quests", "sqs": "subquests"}
_DK3 = {"qsubs": "quest_subtitles", "convs": "conversations", "lines": "dialogue_lines"}
_DK4 = {"csc": "collection_speaker_counts", "cll": "changelog_lines"}
_DR_K = {
    **_DK1,
    **_DK2,
    **_DK3,
    **_DK4,
    "clc": "changelog_collections",
    "cls": "changelog_speakers",
}


def _open(b: Path | _Bundle) -> q.BundleSearcher:
    return q.BundleSearcher(b[0] if isinstance(b, tuple) else b, manifest_sha256=None)


def _dump(p: Path) -> dict[str, list[tuple[object, ...]]]:
    with closing(sqlite3.connect(f"{p.as_uri()}?mode=ro", uri=True)) as c:
        return {t: c.execute(f"SELECT * FROM {t}").fetchall() for t in _DLG_TABLES}


def _search(s: q.BundleSearcher, loc: Locale = "EN", **kw: object) -> q.SearchResponse:
    return s.text.search(msgspec.convert({"locale": loc, "limit": 50} | kw, q.SearchRequest))


def _by_k(resp: q.SearchResponse) -> dict[str, q.HydratedKey]:
    return {k.text_key: k for h in resp.hits for k in h.keys}


def _dn(nid: int, ch: _IO = None, nxt: Sequence[int] = (), **kw: object) -> _Obj:
    return {"id": nid, "content_hash": ch, "next_dialogs": tuple(nxt)} | kw


def _rt(tid: int, sub: str, dl_: Sequence[object], **kw: object) -> _Obj:
    return {"talk_id": tid, "source_path": f"BinOutput/Talk/{sub}", "dialog_list": dl_} | kw


def _qf(qid: int, sid: int, *tids: int) -> _Obj:
    fcs = [{"type": "QUEST_CONTENT_COMPLETE_TALK", "param": [t]} for t in tids]
    return {"id": qid, "subquests": [{"sub_id": sid, "order": 1, "finish_conds": fcs}]}


def _qt(qid: int, tid: int, init_d: int) -> _Obj:
    return {"id": qid, "talks": [{"talk_id": tid, "init_dialog": init_d}]}


def _tl(tid: int, target: _IO = None, **kw: object) -> _Obj:
    return {"talk_id": tid, "target_id": target} | kw


def _rq(qid: int, qt: _SO = None, **kw: object) -> _Obj:
    return {"id": qid, "quest_type": qt} | kw


def _snap(v: str = "7.2", /, **kw: object) -> dm.RawDialogueSnapshot:
    d: _Obj = {"version": v} | {_SNAP_K.get(k, k): val for k, val in kw.items()}
    return msgspec.convert(d, dm.RawDialogueSnapshot)


def _dr(v: str = "7.2", /, **kw: object) -> dm.DialogueBuildResult:
    return dlg.dlg_result(v, **{_DR_K.get(k, k): val for k, val in kw.items()})


def _mini(out: Path, text: str = "占位文本", /, **kw: object) -> None:
    fx.quick_bundle(out, ("7.2",), [fx.dt(1, text)], [fx.tr(1, "1")], dlg=_dr(**kw))


def _tm(spec: str) -> tuple[dict[str, str], dict[str, str]]:
    c, e = dict[str, str](), dict[str, str]()
    for p in spec.split("|"):
        k, cv, ev = p.split(":")[0], *p.split(":", 1)[1].split("/", 1)
        if cv:
            c[k] = cv
        if ev:
            e[k] = ev
    return c, e


def _asm(
    raw: dm.RawDialogueSnapshot,
    ks: Sequence[int],
    tm: _TM = None,
    base: _BO = None,
    s: bool = False,
) -> dm.DialogueBuildResult:
    ids = {str(k): k for k in ks}
    rtm = dict(tm) if tm is not None else {str(k): f"t{k}" for k in ks}
    sb = _SUBS if s else None
    return asm.build_dialogue_snapshot(raw, ids, ids, None, None, rtm, rtm, None, None, sb, base)


def _cx(qid: int, th: int, ch: Sequence[tuple[int, int, bool]]) -> _Obj:
    k, dk, n = "item_id item_type next_item_ids dialogs", "sound_id text_hash is_reminder", len(ch)
    its = [
        fx.row(k, (i, "SingleDialog", [i + 1] if i < n else [], [fx.row(dk, r)]))
        for i, r in enumerate(ch, 1)
    ]
    return {"quest_id": qid, "subquests": [{"title_hash": th, "items": its}]}


def _qc(i: int, c: str, e: str, f: dlg.QF = "WQ", n: int = 1, **kw: object) -> dlg.Coll:
    d: _Obj = {"fam": f, "sort_order": i, "source_id": i, "lines": n}
    return dlg.coll(f"quest:{i}", "quest", c, e, **(d | kw))


def _cl_ids(resp: q.DialogueChangelogResponse) -> list[str]:
    return [e.collection.collection_id for e in resp.entries]


def _chk_cl(
    e: q.DialogueChangelogEntry, b: bool, nc: bool, nl: int, ml: int, a: _TupS, m: _TupS = ()
) -> None:
    got = (e.is_bounded, e.is_new_collection, e.new_line_count, e.modified_line_count)
    assert got == (b, nc, nl, ml)
    assert e.added_speakers == [q.SpeakerLineCount(name=n, line_count=c) for n, c in a]
    assert e.modified_speakers == [q.SpeakerLineCount(name=n, line_count=c) for n, c in m]


def _dls(d: _IO, t: str, s: _SO, o: _SO = None, tl: _SO = None, r: _Rbs = None) -> _DLS:
    k = "doc_id text speaker_name override_speaker_name title_speaker_name rubies"
    return msgspec.convert(fx.row(k, (d, t, s, o, tl, r or [])), q.DialogueLineSecondary)


def _dls_ln(x: q.DialogueLineView) -> _DLS:
    o, t = x.override_speaker_name, x.title_speaker_name
    return _dls(x.doc_id, x.text, x.speaker_name, o, t, x.rubies)


def _ccs(c: q.ConversationResponse, full: bool = False, act: bool = False) -> _CCS:
    n4 = (None,) * 4
    f = (c.subquest_desc, c.subquest_step_desc, c.chapter_num, c.chapter_title) if full else n4
    at = c.activity_title if (full or act) else None
    k = "collection_title subquest_desc subquest_step_desc chapter_num chapter_title activity_title"
    return msgspec.convert(fx.row(k, (c.collection_title, *f, at)), q.ConversationContextSecondary)


def _tri[T](fn: Callable[..., T], p: Locale, s: Locale, *a: object, **kw: object) -> tuple[T, T, T]:
    r1, r2 = fn(*a, locale=p, **kw), fn(*a, locale=s, **kw)
    return r1, r2, fn(*a, locale=p, secondary_locale=s, **kw)


def test_dialogue_all_six_collection_kinds_chapters_and_pool_windows(
    compiled_bundle_rel_beta: _Bundle,
) -> None:
    aq_s, aq_e = f"quest:{fx.MQ_AQ_START}", f"quest:{fx.MQ_AQ_END}"
    wq, coop = f"quest:{fx.MQ_WQ_SOLO}", f"quest:{fx.MQ_COOP}"
    act_id, anec_id = f"activity_talk:{fx.ACTIVITY_ID}", f"anecdote:{fx.ANECDOTE_NEW_ID}"
    with _open(compiled_bundle_rel_beta) as s:
        d = s.dialogue
        gc, gct = d.get_collection, d.get_collection_content
        gp, gw = d.get_pool_page, d.get_pool_window
        colls = d.list_collections(locale="CHS")
        bk = ["quest"] * 4 + ["anecdote", "anecdote", "activity_talk"]
        assert [c.kind for c in colls] == [*bk, "talk_type", "global_dialog", "reminder"]
        assert [c.quest_family for c in colls if c.kind == "quest"] == ["AQ", "AQ", "LQ", "WQ"]
        aqs = [c.collection_id for c in d.list_collections(locale="CHS", quest_family="AQ")]
        assert aqs == [aq_s, aq_e]
        chs = d.list_chapters(locale="CHS")
        assert [ch.chapter_id for ch in chs] == [fx.CHAPTER_ID] and chs[0].group_id == fx.CHAPTER_ID
        chap = d.get_chapter(fx.CHAPTER_ID, locale="CHS")
        assert [r.quest_id for r in chap.quests] == [fx.MQ_AQ_START, fx.MQ_AQ_END]
        assert [a.activity_id for a in chap.activities] == [fx.ACTIVITY_ID]
        assert any(sp.name == "安柏" for sp in chap.speakers)
        am = gc(aq_s, locale="CHS")
        assert am.is_bounded and am.chapter is not None
        am_c = am.chapter
        assert (am_c.chapter_id, am_c.seq_idx, am_c.prev_quest_id) == (fx.CHAPTER_ID, 0, None)
        assert (am_c.next_quest_id, am.subtitle_count) == (fx.MQ_AQ_END, 1)
        assert [a.activity_id for a in am.activities] == [fx.ACTIVITY_ID]
        ac = gct(aq_s, locale="CHS")
        assert isinstance(ac, q.QuestCollectionContent)
        sq0 = ac.subquests[0]
        assert sq0.subquest_id == fx.MQ_AQ_START * 100 + 1
        assert [x.text_key for x in sq0.subtitles] == ["Intro"]
        ae = gc(aq_e, locale="CHS")
        assert ae.chapter is not None and ae.collection.quest_tag == "MAINQUEST_TAG_GUIDE"
        assert (ae.chapter.prev_quest_id, ae.chapter.next_quest_id) == (fx.MQ_AQ_START, None)
        for fn, arg in ((gct, "global_dialog"), (gp, aq_s)):
            fx.assert_raises(ValueError, fn, arg, locale="CHS")
        fx.assert_raises(ValueError, gp, "global_dialog", limit=-1)
        fx.assert_raises(ValueError, gp, "global_dialog", offset=-1)
        for cid in (aq_s, wq, act_id, anec_id):
            fx.assert_raises(ValueError, gw, cid, 50001)
        for fn, arg in ((gc, "quest:999999"), (gct, "quest:999999")):
            fx.assert_raises(KeyError, fn, arg, locale="CHS")
        fx.assert_raises(KeyError, d.get_chapter, 999999, locale="CHS")
        for pid, nid in (("missing_pool:999", 50001), ("global_dialog", 999_999)):
            fx.assert_raises(KeyError, gw, pid, nid)
        wm, cm_ = gc(wq, locale="EN"), gc(coop, locale="EN")
        assert wm.is_bounded and cm_.is_bounded and cm_.collection.quest_family == "LQ"
        wc, cc = gct(wq, locale="EN"), gct(coop, locale="EN")
        assert isinstance(wc, q.QuestCollectionContent) and isinstance(cc, q.QuestCollectionContent)
        assert {c.talk_id for c in wc.unattached_conversations} == {40004, 40005}
        assert [c.talk_id for c in cc.unattached_conversations] == [45001]
        anc, atc = gct(anec_id, locale="CHS"), gct(act_id, locale="EN")
        assert isinstance(anc, q.FlatCollectionContent) and isinstance(atc, q.FlatCollectionContent)
        assert len(anc.conversations) == len(atc.conversations) == 1
        assert not gc("talk_type:NARRATOR", locale="CHS").is_bounded
        fr = gp("talk_type:NARRATOR", locale="CHS")
        assert (fr.limit, fr.offset) == (50, 0) and [c.talk_id for c in fr.conversations] == [40009]
        fk = _by_k(_search(s, "CHS", collection_id="talk_type:NARRATOR"))
        assert fk[str(fx.TM_DL_UNLINKED)].dialogue_refs[0].jump_kind == "conversation"
        p_g = ("global_dialog", str(fx.TM_DL_GLOBAL_1), str(fx.TM_DL_GLOBAL_SOLO), 60003)
        p_r = ("reminder", str(fx.TM_DL_REM_1), str(fx.TM_DL_REM_SOLO), 9103)
        for pid, mk, sk, sn in (p_g, p_r):
            p1, p2 = gp(pid, limit=1, offset=0), gp(pid, limit=1, offset=1)
            assert (p1.total_conversations, p1.limit, p1.offset) == (2, 1, 0)
            assert (p2.limit, p2.offset) == (1, 1)
            assert p1.conversations[0].conversation_key != p2.conversations[0].conversation_key
            wd, w1, w0 = gw(pid, sn), gw(pid, sn, radius=1), gw(pid, sn, radius=0)
            assert (wd.radius, wd.target_dialog_node_id, w1.total_conversations) == (25, sn, 2)
            assert w1.target_dialog_node_id == sn and len(w0.conversations) == 1
            assert w0.target_conversation_key == w1.target_conversation_key
            fx.assert_raises(ValueError, gw, pid, sn, radius=-1)
            pk = _by_k(_search(s, "CHS", collection_id=pid))
            j1, j2 = pk[mk].dialogue_refs[0].jump_kind, pk[sk].dialogue_refs[0].jump_kind
            assert j1 == j2 == "window"


def test_dialogue_conversations_activities_tags_and_refs(
    compiled_bundle_rel_beta: _Bundle,
) -> None:
    aq_s, act_id = f"quest:{fx.MQ_AQ_START}", f"activity_talk:{fx.ACTIVITY_ID}"
    with _open(compiled_bundle_rel_beta) as s:
        d = s.dialogue
        ct = d.get_collection_content(aq_s, locale="EN")
        assert isinstance(ct, q.QuestCollectionContent)
        t4 = next(c for c in ct.subquests[0].conversations if c.talk_id == 40001)
        cr = d.get_conversation(t4.conversation_key, locale="EN")
        assert (cr.collection_kind, cr.collection_title) == ("quest", "Windborne Arrival")
        assert (cr.chapter_id, cr.subquest_desc) == (fx.CHAPTER_ID, "Talk to Amber")
        assert (cr.activity_id, cr.activity_title) == (fx.ACTIVITY_ID, "Windblume Festival")
        assert len(cr.conversation.lines) == 5
        assert [a.activity_id for a in d.list_activities(locale="EN")] == [fx.ACTIVITY_ID]
        act = d.get_activity(fx.ACTIVITY_ID, locale="EN")
        assert act.title == "Windblume Festival" and [r.collection_id for r in act.quests] == [aq_s]
        assert act.direct_talks is not None and act.direct_talks.collection_id == act_id
        assert {t.tag: t.quest_count for t in d.list_quest_tags()}["MAINQUEST_TAG_GUIDE"] == 2
        g = d.get_quest_tag("MAINQUEST_TAG_GUIDE", locale="EN")
        assert {r.quest_id for r in g.quests} == {fx.MQ_AQ_END, fx.MQ_WQ_SOLO}
        fx.assert_raises(KeyError, d.get_conversation, "quest:999999/talk:1")
        fx.assert_raises(KeyError, d.get_activity, 999_999)
        fx.assert_raises(KeyError, d.get_quest_tag, "MAINQUEST_TAG_MISSING")
        bk = _by_k(_search(s, chapter_id=fx.CHAPTER_ID))
        rs = bk[str(fx.TM_DL_AQ_1)].dialogue_refs[0]
        exp_s = ("collection", aq_s, fx.CHAPTER_ID)
        assert (rs.jump_kind, rs.collection_id, rs.chapter_id) == exp_s
        re = bk[str(fx.TM_DL_AQ_NEW_CONV)].dialogue_refs[0]
        exp_e = (f"quest:{fx.MQ_AQ_END}", fx.MQ_AQ_END, fx.CHAPTER_ID)
        assert (re.collection_id, re.source_id, re.chapter_id) == exp_e
        rb = bk["Intro"].dialogue_refs[0]
        assert (rb.source_kind, rb.collection_id, rb.chapter_id) == (
            "subtitle",
            aq_s,
            fx.CHAPTER_ID,
        )


def test_conversation_dag_branch_depth_and_back_edges(tmp_path: Path) -> None:
    r7, e7, gd = list(range(1, 8)), [[]] * 7, "global_dialog"
    cases: list[tuple[list[int], list[list[int]], list[int], list[list[int]]]] = [
        ([], [], [], []),
        ([1, 2], [[2, 1], [1]], [0, 0], [[1], [1]]),
        ([1, 2, 4, 3, 5], [[2, 3], [4], [5], [5, 1], []], [0, 1, 1, 1, 0], [[], [], [], [1], []]),
        (r7, [[2, 6], [3, 4], [5], [5], [7], [7], []], [0, 1, 2, 2, 1, 1, 0], e7),
        ([1, 2, 3], [[2, 3], [3], []], [0, 1, 0], [[], [], []]),
        ([1, 2, 3], [[3], [3], []], [0, 0, 0], [[], [], []]),
    ]
    convs, lines, lid = list[dm.ConversationRecord](), list[dm.DialogueLineRecord](), 1
    for ci, (ns, nxs, _, _) in enumerate(cases, 1):
        convs.append(dlg.conv(ci, f"{gd}/{ci}", gd, source_kind=gd, seq_idx=ci - 1, lines=len(ns)))
        for si, (nid, nx) in enumerate(zip(ns, nxs, strict=True)):
            nx_j = encode_dialog_id_list(nx)
            lines.append(dlg.dline(lid, ci, gd, si, nid, "1", 1, next_json=nx_j))
            lid += 1
    col = dlg.coll(gd, gd, "全局对话", "Global Dialog", lines=len(lines), convs=len(convs))
    out = tmp_path / "dag_annotations_bundle"
    _mini(out, "对白", colls=[col], convs=convs, lines=lines)
    with _open(out) as s:
        for ci, (_, _, exp_d, exp_b) in enumerate(cases, 1):
            lns = s.dialogue.get_conversation(f"{gd}/{ci}", locale="CHS").conversation.lines
            assert [ln.branch_depth for ln in lns] == exp_d
            assert [ln.back_edge_ids for ln in lns] == exp_b


def test_dialogue_three_signal_speakers_and_unification(
    compiled_bundle_rel_beta: _Bundle,
) -> None:
    with _open(compiled_bundle_rel_beta) as s:
        d, ac = s.dialogue, s.dialogue.autocomplete_speakers
        chap = d.get_chapter(fx.CHAPTER_ID, locale="EN")
        aqc = d.get_collection_content(f"quest:{fx.MQ_AQ_START}", locale="EN")
        assert isinstance(aqc, q.QuestCollectionContent)
        t4 = next(c for c in aqc.subquests[0].conversations if c.talk_id == 40001)
        by_n = {ln.dialog_node_id: ln for ln in t4.lines}
        l1 = by_n[50001]
        assert (l1.speaker_name, l1.override_speaker_name) == ("Amber", "Mysterious Outrider")
        assert l1.title_speaker_name == "Outrider" and by_n[50005].speaker_name == "Twin"
        assert by_n[50003].speaker_name == by_n[50004].speaker_name == "Traveler"
        assert by_n[50003].is_choice and by_n[50004].is_choice
        sign = ac("Wooden Signpost", locale="EN")[0]
        assert sign.talk_role_ids == [fx.GADGET_SIGN] and "TALK_ROLE_GADGET" in sign.talk_role_types
        assert [x.name for x in ac(str(fx.GADGET_SIGN), locale="EN")] == ["Wooden Signpost"]
        assert [x.name for x in ac(str(fx.NPC_AMBER), locale="CHS")] == ["安柏"]
        bard = ac("Bard", locale="EN")[0]
        assert "REMINDER" in bard.talk_role_types and bard.line_count == 3
        amber = next(x for x in chap.speakers if x.name == "Amber")
        assert [v.name for v in amber.override_variants] == ["Mysterious Outrider"]
        assert [v.name for v in amber.title_variants] == ["Outrider"]
        outs = {x.name: x for x in ac("Outrider", locale="EN", limit=10)}
        o1, om = outs["Outrider"], outs["Mysterious Outrider"]
        assert (o1.line_count, o1.title_line_count) == (0, 3)
        assert (om.line_count, om.override_line_count) == (0, 1)
    rls, npc = spk_mod.ResolvedLineSignals, "TALK_ROLE_NPC"
    s1 = rls(primary=("派蒙", "Paimon"), talk_role_type=npc, resolved_talk_role_id=1)
    s2 = rls(primary=("派蒙", ""), override=("派蒙", "Paimon"))
    s3 = rls(primary=("卫兵", "Guard A"), talk_role_type=npc, resolved_talk_role_id=2)
    s4 = rls(primary=("卫兵", "Guard B"), talk_role_type=npc, resolved_talk_role_id=3)
    in_s = [s1, s2, rls(primary=("", "Paimon")), s3, s4, rls(primary=("卫兵", ""))]
    spks, uni = spk_mod.unify_speakers(in_s)
    bp = {(x.name_chs, x.name_en): x for x in spks}
    assert ("派蒙", "Paimon") in bp and not ({("派蒙", ""), ("", "Paimon")} & bp.keys())
    assert bp[("派蒙", "Paimon")].line_count == 3 and uni[1].override_speaker_id is None
    assert uni[0].speaker_id == uni[1].speaker_id == uni[2].speaker_id
    gid = bp[("卫兵", "")].speaker_id
    assert uni[5].speaker_id == gid
    assert gid not in (bp[("卫兵", "Guard A")].speaker_id, bp[("卫兵", "Guard B")].speaker_id)


def test_dialogue_speaker_literal_role_and_unicode_digit_quirks() -> None:
    em = spk_mod.SpeakerNormalizer(raw_textmap_chs={}, raw_textmap_en={})
    assert (em.player_pair, em.mate_pair, em.resolve_hash(None)) == (("", ""), ("", ""), ("", ""))
    tc, te = _tm("10:派蒙/Paimon|20:留言/Message|30:无名称号/Nameless Title")
    norm = spk_mod.SpeakerNormalizer(raw_textmap_chs=tc, raw_textmap_en=te, substitutions=_SUBS)
    assert norm.resolve_hash(10) == ("派蒙", "Paimon")
    npcs = {1005: dm.RawNpc(1005, 10)}
    gdgs = {7001: dm.RawGadget(7001), 7002: dm.RawGadget(7002, 10)}
    npc, gdg, mt = spk_mod.TALK_ROLE_NPC, spk_mod.TALK_ROLE_GADGET, spk_mod.TALK_ROLE_MATE_AVATAR
    rfn = partial(spk_mod.resolve_line_signals, normalizer=norm, npcs=npcs, gadgets=gdgs)
    bs = "TALK_ROLE_BLACK_SCREEN"
    s1 = ((npc, "1005 ", None, None), (None, "派蒙", None, None), (gdg, "7001", 20, None))
    s2 = ((npc, "9999", None, 30), (npc, "²", None, None), (gdg, "①", None, None))
    s3 = ((gdg, "7002", None, None), (TALK_ROLE_PLAYER, "1005", None, None))
    s4 = ((mt, "1006", None, None), (bs, "1007", 20, None), (npc, "0", 20, None))
    rows = (*s1, *s2, *s3, *s4)
    sigs = [
        rfn(talk_role_type=a, talk_role_id=b, role_name_hash=c, title_hash=d) for a, b, c, d in rows
    ]
    spks, uni = spk_mod.unify_speakers(sigs)
    bn = {(x.name_chs, x.name_en): x for x in spks}
    pm = bn[("派蒙", "Paimon")]
    assert uni[0].speaker_id == uni[1].speaker_id == uni[6].speaker_id == pm.speaker_id
    assert (pm.talk_role_ids, pm.talk_role_types) == ((1005, 7002), (gdg, npc))
    assert bn[("留言", "Message")].talk_role_ids == (7001,)
    nl = bn[("无名称号", "Nameless Title")]
    assert nl.talk_role_ids == (9999,) and uni[3].speaker_id == nl.speaker_id
    assert bn[("旅行者", "Traveler")].talk_role_ids == bn[("反主", "Twin")].talk_role_ids == ()
    assert (uni[3].title_speaker_id, uni[4].speaker_id, uni[5].speaker_id) == (None, None, None)


def test_dialogue_dedup_and_linking_precedence() -> None:
    n_sh, n_co, n_sc, n_mu, n_fc = (_dn(101 + i * 100, 1001 + i) for i in range(5))
    o1 = ((1000, "Quest", n_sh, "QUEST"), (3000, "FreeGroup", n_sc, "FREE"))
    o2 = ((4000, "Storyboard", n_mu, "FREE"), (5000, "Npc", n_fc, "FREE"))
    ord_t = [_rt(t, f"{d}/{t}.json", [n], talk_type=tt) for t, d, n, tt in (*o1, *o2)]
    cs = ((9001, 0, n_sh), (9003, 2, n_co), (9002, 1, n_co))
    cp = partial(_rt, talk_type="COOP", coop_sub_id=2001)
    coop_t = [cp(t, f"Coop/2001_{i}.json", [n]) for t, i, n in cs]
    te_l = [_tl(3000, 101001, load_type="TALK_SCENERY")]
    te_l += [_tl(t, 10, load_type="TALK_NORMAL_QUEST") for t in (4000, 5000, 1000)]
    qs = {10: _rq(10, "WQ"), 20: _rq(20, "LQ"), 30: _rq(30, "WQ")}
    ex: _Obj = {"act": {50: {"activity_id": 50}}, "an": {70: {"id": 70, "storyboard_ids": [700]}}}
    ex |= {"qb": {30: _qf(30, 3001, 4000, 5000)}, "sg": [_tl(4000, 700)], "ag": [_tl(4000, 50)]}
    raw = _snap(q=qs, ot=ord_t, ct=coop_t, te=te_l, **ex)
    convs, _ = dl.deduplicate_and_link_conversations(raw, has_text_key=lambda _k: True)
    assert all(isinstance(c, dl.CanonicalConversation) for c in convs)
    by_t = {c.talk_id: c for c in convs}
    assert 9001 not in by_t and 9003 not in by_t
    assert by_t[3000].links == [] and by_t[3000].unassociated_collection_id == "talk_type:NARRATOR"
    ts = (9002, 4000, 5000, 1000)
    got = {t: [(k.target_kind, k.target_id, k.link_source) for k in by_t[t].links] for t in ts}
    e1 = ((9002, "quest", 20, "coop"), (5000, "quest", 30, "finish_cond"))
    e2 = ((1000, "quest", 10, "talk_excel"), (4000, "anecdote", 70, "storyboard_group"))
    assert got == {t: [(k, i, sr)] for t, k, i, sr in (*e1, *e2)}
    tm = {str(h): f"line-{h}" for h in range(1001, 1006)}
    built = _asm(raw, range(1001, 1006), tm, s=True)
    got4 = {(c.collection_id, c.link_source) for c in built.conversations if c.talk_id == 4000}
    assert got4 == {("anecdote:70", "storyboard_group")}
    assert [c.collection_id for c in built.conversations if c.talk_id == 5000] == ["quest:30"]
    assert [c.collection_id for c in built.conversations if c.talk_id == 1000] == ["quest:10"]


def test_dialogue_reused_talk_id_dir_disambiguation_and_chapter_ownership() -> None:
    t1 = ((10001, "Quest", 11, 101, None), (500, "Quest", 12, 102, None))
    t2 = ((7777, "FreeGroup", 13, 103, "NARRATOR"), (7777, "Quest", 14, 104, None))
    t3 = ((8801, "Npc", 15, 105, "FREE"), (8801, "Gadget", 16, 106, "GADGET"))
    tks = [_rt(t, f"{d}/{t}.json", [_dn(n, h)], talk_type=tt) for t, d, n, h, tt in (*t1, *t2, *t3)]
    qs = {100: _rq(100, chapter_id=1), 200: _rq(200, "AQ", chapter_id=1), 300: _rq(300, "EQ")}
    qbs = {100: _qt(100, 10001, 11), 200: _qt(200, 500, 12), 300: _qf(300, 30001, 7777)}
    ch, te = {1: {"id": 1, "style": "CHAPTER_STYLE_TYPE_AQ"}}, [_tl(500, 100, init_dialog=12)]
    built = _asm(_snap(q=qs, ot=tks, qb=qbs, ch=ch, te=te, gg=[_tl(8801, 300)]), range(101, 107))
    q_seq = [(r.quest_id, r.chapter_seq_idx) for r in built.quests if r.chapter_id == 1]
    assert q_seq == [(100, 0), (200, 1)]
    q_cs = [(c.collection_id, c.talk_id, c.seq_idx) for c in built.conversations]
    got_q = [x for x in q_cs if x[1] in (10001, 500)]
    assert got_q == [("quest:100", 10001, 0), ("quest:200", 500, 0)]
    bi = {c.init_dialog_id: c.collection_id for c in built.conversations}
    exp = {14: "quest:300", 13: "talk_type:NARRATOR", 16: "quest:300", 15: "talk_type:OTHER"}
    assert {k: bi[k] for k in exp} == exp


def test_dialogue_chapter_families_orphan_coop_and_subquest_dedup(
    caplog: pytest.LogCaptureFixture,
) -> None:
    pt = [_rt(9002, "Quest/9002.json", [_dn(70, 108)])]
    pq, pqb = {500: _rq(500, "WQ")}, {500: _qt(500, 9002, 70)}
    gds, rms = [_dn(8001, 109)], [{"id": 7001, "content_hash": 110}]
    rp = _snap("7.1", q=pq, ot=pt, qb=pqb, gd=gds, rm=rms)
    base = dl.build_dialogue_baseline(rp, has_text_key=lambda _k: True)
    q1011 = [{"talk_id": 1011, "init_dialog": 17}]
    c10, c20 = {"id": 10, "title_hash": 9500}, {"id": 20, "style": "CHAPTER_STYLE_TYPE_COOP_QUEST"}
    q1 = ((101, "WQ", 10, 9500), (102, "WQ", 10, 9500), (103, "AQ", 10, 9501))
    q2 = ((201, "LQ", 20, 0), (600, "IQ", None, 0))
    qs = {i: _rq(i, t, chapter_id=c, title_hash=h) for i, t, c, h in (*q1, *q2)}
    t9 = _rt(9002, "Quest/9002.json", [_dn(70, 108, (71,)), _dn(71, 111)])
    t1 = _rt(1011, "Quest/1011.json", [_dn(17, 107)])
    tks = [t1, _rt(2011, "Quest/2011.json", [_dn(18, 112)]), t9]
    sa = {"sub_id": 50001, "order": 1, "desc_hash": 9500}
    sb = {"sub_id": 50001, "order": 99, "desc_hash": 9501}
    sc = {"sub_id": 50001, "order": 1, "desc_hash": 9501}
    qb1: dict[int, object] = {101: {"id": 101, "subquests": [sa, sb], "talks": q1011}}
    qb1[102] = {"id": 102, "subquests": [sc], "talks": q1011}
    qbs = qb1 | {103: _qt(103, 1011, 17), 201: _qt(201, 2011, 18), 600: _qt(600, 9002, 70)}
    coop = [_rt(42, "Coop/9999901_42.json", [_dn(99, 113)], talk_type="COOP", coop_sub_id=9999901)]
    act = {5001: {"activity_id": 5001, "name_hash": 9201}}
    aq = [{"activity_id": 5001, "quest_ids": [600]}]
    raw_cur = _snap(q=qs, ot=tks, qb=qbs, ch={10: c10, 20: c20}, act=act, aq=aq, ct=coop)
    keys = (107, 108, 111, 112, 113)
    tm = {str(k): f"t{k}" for k in (*keys, 9201, 9500, 9501)}
    with caplog.at_level(logging.WARNING):
        built = _asm(raw_cur, keys, tm, base=base)
    ch_f = {c.chapter_id: c.quest_family for c in built.chapters}
    co_f = {c.collection_id: c.quest_family for c in built.collections}
    assert (ch_f[10], ch_f[20], co_f["quest:600"]) == ("WQ", "LQ", "IQ")
    assert {c.init_dialog_id: c.collection_id for c in built.conversations}[99] == "talk_type:OTHER"
    assert "references missing quest 99999" in caplog.text
    assert sum(sq.subquest_id == 50001 for sq in built.subquests) == 1
    assert dm.ActivityLinkRecord(5001, "quest", "600") in built.activity_links
    q6 = next(i for i in built.changelog_collections if i.collection_id == "quest:600")
    assert (q6.is_new_collection, q6.new_line_count_chs, q6.new_line_count_en) == (True, 1, 1)
    nb = _asm(raw_cur, keys, tm)
    assert nb.previous_version is None and nb.changelog_collections == []


def test_assembler_uses_show_type_and_resolved_subquest_desc_for_multi_finish(
    tmp_path: Path,
) -> None:
    t_sp = ((7308401, 101, 107), (7308402, 102, 108), (7308417, 103, 111))
    tks = [_rt(t, f"Quest/{t}.json", [_dn(d, h)]) for t, d, h in t_sp]
    fin = [{"type": "QUEST_CONTENT_COMPLETE_TALK", "param": [t, 0]} for t in (7308401, 7308402)]
    f17 = [{"type": "QUEST_CONTENT_COMPLETE_TALK", "param": [7308417, 0]}]
    sq_k = "sub_id order desc_hash finish_conds"
    s1 = ((7308418, 1, 9501, fin, "QUEST_HIDDEN"), (7308419, 2, 9504, fin, None))
    s2 = ((7308402, 3, 9502, fin, None), (7308417, 20, 9503, f17, None))
    sqs = [fx.row(sq_k, r[:4]) | ({"show_type": r[4]} if r[4] else {}) for r in (*s1, *s2)]
    qt = [{"talk_id": t, "init_dialog": d} for t, d, _ in t_sp]
    qb = {73084: {"id": 73084, "subquests": sqs, "talks": qt}}
    raw = _snap(q={73084: _rq(73084, "WQ", title_hash=9500)}, ot=tks, qb=qb)
    keys = (107, 108, 111)
    tm = {str(k): f"t{k}" for k in (*keys, 9500, 9501, 9502, 9503)}
    tm["9504"] = "   <color=#fff>   </color>  "
    built = _asm(raw, keys, tm)
    p_fn = asm.build_preassembled_dialogue_snapshot
    pre = p_fn(raw, valid_text_hashes=set(keys), raw_textmap_chs=tm, raw_textmap_en=tm)
    exp = [(7308401, 7308402, 0), (7308402, 7308402, 1), (7308417, 7308417, 2)]
    assert [(c.talk_id, c.subquest_id, c.seq_idx) for c in built.conversations] == exp
    assert [(c.talk_id, c.subquest_id, c.seq_idx) for c in pre.conversations] == exp
    jk = "subId order descTextMapHash finishCond"
    sj1 = fx.row(jk, (7308418, 1, 9501, fin)) | {"showType": "QUEST_HIDDEN"}
    sj = [sj1, fx.row(jk, (7308402, 3, 9502, fin))]
    q_doc = {"id": 73084, "subQuests": sj, "talks": [], "dialogList": []}
    fx.write_json(tmp_path / "BinOutput/Quest/73084.json", q_doc)
    ov = {BINOUTPUT_QUEST_GROUP: {"subQuests.showType": "showType"}}
    fm = fx.canonical_field_mapping("7.2", overrides=ov)
    dr = DirectorySnapshotReader(tmp_path, tree_paths=DIALOGUE_TREE_PATHS)
    ex_fn = extract_raw_dialogue_snapshot
    ext = ex_fn(dr, dr, fm, version_label="7.2", include_speaker_tables=False)
    subs = {sub.sub_id: sub for sub in ext.quest_binoutputs[73084].subquests}
    assert subs[7308418].show_type == "QUEST_HIDDEN" and subs[7308402].show_type is None


def test_dialogue_in_process_baseline_and_sqlite_path_guard(
    synthetic_workspace: fx.SyntheticWorkspace,
) -> None:
    ws = synthetic_workspace
    with load_timeline(ws.sources_rel_only_path, registry_path=ws.registry_path) as tl:
        ps = tl.previous_rel
        assert ps is not None and tl.latest_rel is not None
        pr, pd = ps.primary_reader, ps.open_dialogue_reader()
        pf = {p: pd.read_bytes(p) for p in pd.list_files()} | {
            p: pr.read_bytes(p) for p in pr.list_files()
        }
        p_in = dataclasses.replace(ps, primary_reader=fx.MemoryReader(pf))
        tl_in = SnapshotTimeline(
            rel_snapshots=(p_in, tl.latest_rel), beta_snapshots=(), sessions=()
        )
        ex = dp.extract_all_dialogue_stages
        st = ex(tl_in, schemas=ws.schemas_dir, substitutions=_SUBS)["REL"]
        fx.assert_raises(ValueError, dp.assemble_dialogue_stage, st, _SUBS)
        ids = {str(k): k for k in range(101_401, 101_421)}
        res = dp.assemble_dialogue_stage(st, _SUBS, textmap_doc_ids={"CHS": ids, "EN": ids})
        assert res.previous_version == "7.1" and len(res.changelog_collections) == 5


def test_dialogue_changelog_shares_dialog_namespace_across_talk_and_quest_dialog() -> None:
    q19 = "quest:19182"
    rm_c = dlg.coll("reminder", "reminder", "Reminder", "Reminder", sort_order=0, lines=0, convs=0)
    colls = [_qc(19182, "假面", "Mask", n=0, convs=0), rm_c]
    c1 = dlg.conv(1, f"{q19}/coop:1918202:334:191822301", q19)
    c2 = dlg.conv(2, f"{q19}/quest_dialog:19182:191822301", q19, source_kind="quest_dialog")
    c3 = dlg.conv(3, "reminder/191822301", "reminder", source_kind="reminder")
    lns = [dlg.dline(i, i, q19, 0, 191822301, "833057746", 1) for i in (1, 2)]
    lns.append(dlg.dline(3, 3, "reminder", 0, 191822301, "999999", 2))
    base = dm.DialogueBaselineSnapshot(
        "7.2", frozenset({q19}), frozenset({("quest_dialog", 191822301)})
    )
    cl_l, cl_c, _ = asm.compute_dialogue_changelog(colls, [c1, c2, c3], lns, base)
    assert [(c.collection_id, c.new_line_count_chs) for c in cl_c] == [("reminder", 1)]
    assert [ln.line_id for ln in cl_l] == [3]


def test_async_dialogue_worker_path_parity(
    synthetic_workspace: fx.SyntheticWorkspace,
    compiled_bundle_rel_only: _Bundle,
    tmp_path: Path,
) -> None:
    ws, (s_dir, _) = synthetic_workspace, compiled_bundle_rel_only
    a_dir = tmp_path / "async_dialogue_bundle"
    build_bundle(
        out_dir=a_dir,
        sources_path=ws.sources_rel_only_path,
        registry_path=ws.registry_path,
        substitutions_path=ws.substitutions_path,
        schemas_dir=ws.schemas_dir,
        heap_size=15_000_000,
        num_threads=1,
        async_dialogue_min_docs=1,
    )
    a_db, s_db = a_dir / "data.sqlite", s_dir / "data.sqlite"
    _, ac = read_sqlite_stats(a_db)
    _, sc = read_sqlite_stats(s_db)
    assert ac.dialogue is not None and "REL" in ac.dialogue
    assert ac.dialogue["REL"].lines > 0 and ac.dialogue["REL"].quests > 0
    assert ac.dialogue == sc.dialogue and _dump(a_db) == _dump(s_db)
    with closing(sqlite3.connect(s_db)) as conn:
        ids = dp.read_channel_doc_ids(conn, "REL", bm.TEXT_SOURCE_TEXTMAP)
    assert set(ids) == {"CHS", "EN"}
    assert str(fx.TM_DL_AQ_1) in ids["CHS"] and str(fx.TM_DL_AQ_1) in ids["EN"]


def test_dialogue_collection_changelog(compiled_bundle_rel_beta: _Bundle) -> None:
    with _open(compiled_bundle_rel_beta) as s:
        d = s.dialogue
        cl = d.changelog(locale="EN")
        assert (cl.from_version, cl.to_version, len(cl.entries)) == ("7.1", "7.2", 5)
        assert all(isinstance(e, q.DialogueChangelogEntry) for e in cl.entries)
        aq_s, aq_e = f"quest:{fx.MQ_AQ_START}", f"quest:{fx.MQ_AQ_END}"
        anec_n = f"anecdote:{fx.ANECDOTE_NEW_ID}"
        assert _cl_ids(cl) == [aq_s, aq_e, anec_n, "global_dialog", "reminder"]
        by_c = {e.collection.collection_id: e for e in cl.entries}
        a1, a2 = by_c[aq_s], by_c[aq_e]
        _chk_cl(a1, True, False, 1, 0, [("Twin", 1)])
        assert (a1.collection.chapter_id, a1.activity_id) == (fx.CHAPTER_ID, fx.ACTIVITY_ID)
        assert a1.activity_title == "Windblume Festival"
        _chk_cl(a2, True, True, 2, 0, [("Amber", 2)])
        assert (a2.collection.source_id, a2.collection.chapter_id) == (fx.MQ_AQ_END, fx.CHAPTER_ID)
        _chk_cl(by_c[anec_n], True, True, 1, 0, [("Kaeya", 1)])
        _chk_cl(by_c["global_dialog"], False, False, 1, 0, [("Kaeya", 1)])
        _chk_cl(by_c["reminder"], False, False, 1, 0, [("Bard", 1)])
        oq = d.changelog(locale="EN", kind="quest", quest_family="AQ")
        assert _cl_ids(oq) == [aq_s, aq_e]
        assert (oq.kind, oq.quest_family, oq.change_kind) == ("quest", "AQ", None)
        assert len(d.changelog(locale="EN", change_kind="added").entries) == 5
        assert d.changelog(locale="EN", change_kind="modified").entries == []
        cas = partial(d.changelog_added_speakers, locale="EN")
        spks = cas()
        assert all(isinstance(x, q.ChangelogSpeakerBreakdown) for x in spks)
        exp_sp = {"Amber": 2, "Kaeya": 2, "Twin": 1, "Bard": 1}
        assert {x.name: x.new_line_count for x in spks} == exp_sp
        order = [(-x.new_line_count, x.name) for x in spks]
        assert order == sorted(order)
        qs = cas(kind="quest", quest_family="AQ")
        assert {x.name: x.new_line_count for x in qs} == {"Amber": 2, "Twin": 1}
        assert {x.name: x.new_line_count for x in cas(kind="global_dialog")} == {"Kaeya": 1}


def test_dialogue_changelog_modifications_ordering_and_locale_filtering(tmp_path: Path) -> None:
    v71, v72 = fx.V71, fx.V72
    q10, q15, q20, q30 = (f"quest:{i}" for i in (10, 15, 20, 30))
    fr, rm = "talk_type:FREE", "reminder"
    t1: tuple[tuple[int, Locale, str, str, int], ...] = (
        (1, "CHS", "旧台词新版", "k_mod_chs", v72),
        (2, "CHS", "旧台词旧版", "k_mod_chs", v71),
        (3, "EN", "Stable EN", "k_mod_chs", v71),
        (4, "CHS", "新增台词", "k_add", v72),
        (5, "EN", "Added EN", "k_add", v72),
        (6, "CHS", "池子修改新版", "k_pool_mod", v72),
        (7, "CHS", "池子修改旧版", "k_pool_mod", v71),
        (8, "EN", "Pool mod new", "k_pool_mod", v72),
        (9, "EN", "Pool mod old", "k_pool_mod", v71),
    )
    dts = [fx.dt(i, tx, lc, ver=v, rel=(v == v72 or i == 3), hr=True) for i, lc, tx, _, v in t1]
    sp = {i: "7.1-7.2" if i == 3 else ("7.2" if v == v72 else "7.1") for i, _, _, _, v in t1}
    tf = partial(fx.tr, hr=True)
    trs = [tf(i, k, lc, ver=v, rel=(v == v72 or i == 3), spans=sp[i]) for i, lc, _, k, v in t1]
    cls = [fx.cl("k_mod_chs", 1, 2), fx.cl("k_pool_mod", 6, 7), fx.cl("k_pool_mod", 8, 9, loc="EN")]
    s1 = ((1, "散兵", "Wanderer", 1, 0), (2, "派蒙", "Paimon", 5, 0))
    s2 = ((3, "神秘向导", "Mystery Guide", 0, 1), (4, "流浪者", "Wanderer", 2, 0))
    spks = [dlg.spk(i, c, e, lines=ln, ov=o) for i, c, e, ln, o in (*s1, *s2)]
    c1 = _qc(10, "新增主线", "New AQ", "AQ", desc=("主线简介", "AQ desc"))
    c2, c3 = _qc(15, "追加主线", "Appended AQ", "AQ"), _qc(20, "追加世界任务", "Appended WQ", n=2)
    c4 = _qc(30, "仅修改文本任务", "Modified Only WQ")
    c5 = dlg.coll(fr, "talk_type", "FREE", "FREE", sort_order=1, lines=4)
    colls = [c1, c2, c3, c4, c5, dlg.coll(rm, rm, "Reminder", "Reminder", sort_order=0)]
    qs = [dm.QuestRecord(10, q10, quest_tag="TAG_NEW")]
    qs += [dm.QuestRecord(i, f"quest:{i}") for i in (15, 20, 30)]
    cv_sp = ((1, q10, 1), (6, q15, 1), (2, q20, 2), (3, q30, 1), (4, fr, 4))
    convs = [dlg.conv(i, f"{c}/talk:{i}:{i}:0", c, lines=ln) for i, c, ln in cv_sp]
    convs.append(dlg.conv(5, "reminder/5", rm, source_kind=rm))
    ka, km = ("k_add", 4, 5, 2), ("k_pool_mod", 6, 8)
    d1 = ((1, 1, q10, 0, 101, *ka), (8, 6, q15, 0, 151, *ka), (2, 2, q20, 0, 201, *ka))
    d2 = ((10, 2, q20, 1, 202, "k_mod_chs", 1, 3, None), (3, 3, q30, 0, 301, "k_mod_chs", 1, 3, 1))
    d3 = ((4, 4, fr, 0, 401, *ka), (5, 4, fr, 1, 402, *km, 1), (7, 4, fr, 2, 403, *km, 4))
    d4 = ((9, 4, fr, 3, 404, *km, 4), (6, 5, rm, 0, 501, *ka))
    dls = [dlg.dline(*r, ov_id=3 if r[0] == 1 else None) for r in (*d1, *d2, *d3, *d4)]
    cl_l = [*(dlg.cl_line(i, "added") for i in (1, 8, 2, 4, 7, 6))]
    cl_l += [dlg.cl_line(i, ("modified", None), old_chs=2) for i in (10, 3)]
    cl_l += [dlg.cl_line(i, "modified", old_chs=7, old_en=9) for i in (5, 9)]
    cc1 = ((q10, True, 1, 1, 0, 0), (q15, False, 1, 1, 0, 0), (q20, False, 1, 1, 1, 0))
    cc2 = ((q30, False, 0, 0, 1, 0), (rm, False, 1, 1, 0, 0), (fr, False, 2, 2, 2, 2))
    ccs = (*cc1, *cc2)
    cl_c = [dlg.cl_coll(c, n, new_chs=a, new_en=b, mod_chs=x, mod_en=y) for c, n, a, b, x, y in ccs]
    ov_v = (bm.SpeakerVariantCount(speaker_id=3, line_count=1),)
    cl_s = [dlg.cl_spk(q10, 2, new_chs=1, new_en=1, override_variants=ov_v)]
    cl_s += [dlg.cl_spk(c, 2, new_chs=1, new_en=1) for c in (q15, q20, rm, fr)]
    cl_s += [dlg.cl_spk(q30, 1, mod_chs=1), dlg.cl_spk(fr, 1, mod_chs=1, mod_en=1)]
    cl_s.append(dlg.cl_spk(fr, 4, new_chs=1, new_en=1, mod_chs=1, mod_en=1))
    b1: _Obj = {"prev": "7.1", "spks": spks, "colls": colls, "qs": qs, "convs": convs}
    dr = _dr(**b1, lines=dls, cll=cl_l, clc=cl_c, cls=cl_s)
    out = fx.quick_bundle(tmp_path / "mod_order", ("7.1", "7.2"), dts, trs, cl=cls, dlg=dr)
    with _open(out) as s:
        d = s.dialogue
        chs = d.changelog(locale="CHS")
        assert _cl_ids(chs) == [q20, q30, q15, q10, fr, rm]
        e20, e30, e15, e10, efr, erm = chs.entries
        _chk_cl(e20, True, False, 1, 1, [("派蒙", 1)])
        _chk_cl(e30, True, False, 0, 1, [], [("散兵", 1)])
        _chk_cl(e15, True, False, 1, 0, [("派蒙", 1)])
        _chk_cl(e10, True, True, 1, 0, [("派蒙", 1)])
        assert (e10.collection.desc, e10.collection.quest_tag) == ("主线简介", "TAG_NEW")
        assert not hasattr(e10.added_speakers[0], "override_variants")
        _chk_cl(efr, False, False, 2, 2, [("派蒙", 1), ("流浪者", 1)], [("散兵", 1), ("流浪者", 1)])
        _chk_cl(erm, False, False, 1, 0, [("派蒙", 1)])
        exp_en = [q15, q20, q10, fr, rm]
        assert _cl_ids(d.changelog(locale="CHS", change_kind="modified")) == [q20, q30, fr]
        assert _cl_ids(d.changelog(locale="EN")) == exp_en
        assert _cl_ids(d.changelog(locale="CHS", change_kind="added")) == exp_en
        assert _cl_ids(d.changelog(locale="EN", change_kind="added")) == exp_en
        em = d.changelog(locale="EN", change_kind="modified")
        w2 = [q.SpeakerLineCount(name="Wanderer", line_count=2)]
        assert _cl_ids(em) == [fr] and em.entries[0].modified_speakers == w2
        ov_q = [q.ResolvedSpeakerVariant(name="Mystery Guide", line_count=1)]
        lb1 = q.ChangelogSpeakerBreakdown(name="Paimon", new_line_count=5, override_variants=ov_q)
        lb2 = q.ChangelogSpeakerBreakdown(name="Wanderer", new_line_count=1)
        assert d.changelog_added_speakers(locale="EN") == [lb1, lb2]
        aq_lb = d.changelog_added_speakers(locale="EN", kind="quest", quest_family="AQ")
        assert aq_lb[0].new_line_count == 2 and aq_lb[0].override_variants == ov_q


@pytest.fixture(scope="module")
def _batched_dialogue_bundle(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, int]:
    cnt, rng = 30, range(1, 31)

    anecs = list[dlg.Coll]()
    for i in rng:
        kw: _Obj = {"sort_order": i, "source_id": i, "lines": 2}
        anecs.append(dlg.coll(f"anecdote:{i}", "anecdote", f"轶闻{i}", f"Anecdote {i}", **kw))
    q1 = _qc(2001, "主线任务", "Archon Quest", "AQ", 0, convs=0)
    q2 = _qc(10002, "任务B", "Quest B", "WQ", 0, convs=0)
    c200 = dlg.chap(200, "AQ", "第二章", "Chapter 200", quests=1, convs=0, lines=0)
    c1000 = dlg.chap(1000, "AQ", "第十章", "Chapter 1000", quests=1, convs=0, lines=0)
    l_sp = (("quest", "10002"), ("quest", "2001"), ("chapter", "200"), ("chapter", "1000"))
    spks = [dlg.spk(1, "派蒙", "Paimon", lines=cnt), dlg.spk(2, "旅行者", "Traveler", lines=cnt)]
    cscs = [dlg.csc(f"anecdote:{i}", sid, 1) for i in rng for sid in (1, 2)]
    cl_c = [dlg.cl_coll(f"anecdote:{i}", True, new_chs=2, new_en=2) for i in rng]
    cl_s = [dlg.cl_spk(f"anecdote:{i}", sid, new_chs=1, new_en=1) for i in rng for sid in (1, 2)]
    al = [dm.ActivityLinkRecord(5001, k, t) for k, t in l_sp]
    k1: _Obj = {"prev": "7.1", "spks": spks, "chs": [c200, c1000], "alinks": al}
    k1["acts"] = [dm.ActivityRecord(5001, "活动一", "Event One")]
    k2: _Obj = {"colls": [q1, q2, *anecs], "csc": cscs, "clc": cl_c, "cls": cl_s}
    k2["qs"] = [dm.QuestRecord(2001, "quest:2001"), dm.QuestRecord(10002, "quest:10002")]
    return fx.shared_fixture_dir(tmp_path_factory, "batched_dlg", partial(_mini, **(k1 | k2))), cnt


def test_dialogue_changelog_hydrates_speakers_across_many_collections(
    _batched_dialogue_bundle: tuple[Path, int],
) -> None:
    bdir, cnt = _batched_dialogue_bundle
    with _open(bdir) as s:
        ents = s.dialogue.changelog(locale="CHS").entries
        assert len(ents) == cnt and all(len(i.added_speakers) == 2 for i in ents)
        assert all(isinstance(i, q.DialogueChangelogEntry) for i in ents)


def test_dialogue_activity_links_sort_and_quest_family_filter(
    _batched_dialogue_bundle: tuple[Path, int],
) -> None:
    with _open(_batched_dialogue_bundle[0]) as s:
        d = s.dialogue
        act = d.get_activity(5001, locale="EN")
        assert [c.chapter_id for c in act.chapters] == [200, 1000]
        assert [r.collection_id for r in act.quests] == ["quest:2001", "quest:10002"]
        assert act.direct_talks is None
        q2 = d.get_collection("quest:2001", locale="EN")
        assert [(a.activity_id, a.title) for a in q2.activities] == [(5001, "Event One")]
        aqs = [c.collection_id for c in d.list_collections(locale="EN", quest_family="AQ")]
        assert aqs == ["quest:2001"]


@pytest.fixture(scope="module")
def _repeated_owners_dialogue_bundle(tmp_path_factory: pytest.TempPathFactory) -> Path:
    n1 = {"talk_role_type": "TALK_ROLE_NPC", "talk_role_id": "1"}
    n2 = {"talk_role_type": "TALK_ROLE_NPC", "talk_role_id": "2"}
    pl = {"talk_role_type": TALK_ROLE_PLAYER}
    t3_1 = ((3001, 9004, (3002, 3003), n1), (3002, 9005, (3004,), pl), (3004, 9006, (3005,), n1))
    t3_2 = ((3003, 9007, (3005, 3001), pl), (3005, 9008, (), n1))
    t300 = [_dn(i, h, nx, **kw) for i, h, nx, kw in (*t3_1, *t3_2)]
    q10_1 = ((5001, 9009, (5002,), n1), (5002, None, (5003,), {}))
    q10_2 = ((5003, 9010, (), n1), (5010, 9011, (), n2))
    q10_dl = [_dn(i, h, nx, **kw) for i, h, nx, kw in (*q10_1, *q10_2)]
    q10 = _rq(10, "WQ", quest_tag="TAG_FALLBACK", title_hash=8102)
    q11 = _rq(11, "WQ", activity_id=51, title_hash=8106)
    q12 = _rq(12, "WQ", activity_id=52, title_hash=8107)
    q20 = _rq(20, "AQ", chapter_id=200, title_hash=8103)
    qs = {10: q10, 11: q11, 12: q12, 20: q20, 30: _rq(30, "WQ", title_hash=8108)}
    t100 = _rt(100, "Quest/100.json", [_dn(1001, 9001, (1002,), **n1), _dn(1002, 9002, (), **n1)])
    t200 = _rt(200, "Activity/200.json", [_dn(2001, 9003, (), **n2)], talk_type="ACTIVITY")
    t250 = _rt(250, "Npc/250.json", [_dn(2501, 9012, (), **n2)], talk_type="FREE")
    t400 = _rt(400, "FreeGroup/400.json", [_dn(4001, 9004, (), **n2)], talk_type="FREE")
    tks = [t100, t200, t250, _rt(300, "Quest/300.json", t300), t400]
    qb10 = {"id": 10, "talks": [{"talk_id": 100, "init_dialog": 1001}], "dialog_list": q10_dl}
    qb1: dict[int, object] = {10: qb10, 11: _qf(11, 1101, 250), 12: _qf(12, 1201, 250)}
    qbs = qb1 | {20: _qt(20, 300, 3001), 30: _qf(30, 3001, 100)}
    acts = {a: {"activity_id": a, "name_hash": h} for a, h in ((50, 8101), (51, 8104), (52, 8105))}
    nps = {1: {"id": 1, "name_hash": 8001}, 2: {"id": 2, "name_hash": 8002}}
    ch = {200: {"id": 200, "style": "CHAPTER_STYLE_TYPE_AQ", "title_hash": 8100}}
    ag = [_tl(100, 50, init_dialog=1001), _tl(200, 50, init_dialog=2001)]
    raw = _snap(q=qs, ot=tks, qb=qbs, np=nps, ch=ch, act=acts, ag=ag)
    tm_c, tm_e = _tm(
        "8001:卡齐娜/Kachina|8002:玛拉妮/Mualani|8100:主线章节/Archon Chapter|"
        "8101:绮绘的踪绪/Chromatic Traces|8102:(test)彩蛋对话$HIDDEN/|8103:章节任务/Chapter Quest|"
        "8104:冰雷与共/With Sleet and Storm|8105:三界路飨祭/Three Realms Gateway|"
        "8106:前置引导甲/Guide Quest Alpha|8107:前置引导乙/Guide Quest Beta|"
        "8108:(test)隐藏触发$HIDDEN/|9001:共享彩蛋台词甲/Shared Easter Egg Alpha|"
        "9002:共享彩蛋台词乙/Shared Easter Egg Beta|9003:活动专属台词/Activity Exclusive Line|"
        "9004:复用台词分支起点/Shared Branch Start|9005:选项分支一/Option One|"
        "9006:分支一回复/Branch One Reply|9007:选项分支二并回环/Option Two Loop|"
        "9008:汇合收尾/Merge Ending|9009:任务内嵌第一段甲/Embedded Scene One A|"
        "9010:任务内嵌第一段乙/Embedded Scene One B|"
        "9011:任务内嵌第二段独立/Embedded Scene Two Solo|"
        "9012:双活动共指台词/Dual Activity Shared Line"
    )
    prev = dl.build_dialogue_baseline(_snap("7.1"), has_text_key=lambda _k: True)
    tks_ = [str(k) for k in range(9001, 9013)]
    bf = fx.build_dialogue_test_bundle
    b = partial(bf, raw, tm_chs=tm_c, tm_en=tm_e, text_keys=tks_, previous_baseline=prev)
    return fx.shared_fixture_dir(tmp_path_factory, "repeated_dag", lambda d: b(out_dir=d))


def test_dialogue_repeated_owners_missing_locale_titles_and_quest_dialog_split(
    _repeated_owners_dialogue_bundle: Path,
) -> None:
    hid = "(test)彩蛋对话$HIDDEN"
    with _open(_repeated_owners_dialogue_bundle) as s:
        d = s.dialogue
        q30 = d.get_collection("quest:30", locale="EN")
        assert (q30.collection.line_count, q30.collection.conversation_count) == (0, 0)
        act = d.get_collection("activity_talk:50", locale="EN")
        assert (act.collection.conversation_count, act.collection.line_count) == (1, 1)
        assert {x.name: x.line_count for x in act.speakers} == {"Mualani": 1}
        ac = d.get_collection_content("activity_talk:50", locale="EN")
        assert isinstance(ac, q.FlatCollectionContent)
        assert {c.talk_id for c in ac.conversations} == {200}
        for name, cnt in (("Kachina", 7), ("Mualani", 4)):
            hit = next(x for x in d.autocomplete_speakers(name, locale="EN") if x.name == name)
            assert hit.line_count == cnt
        q10 = d.get_collection("quest:10", locale="EN")
        assert q10.collection.title == ""
        assert [(a.activity_id, a.title) for a in q10.activities] == [(50, "Chromatic Traces")]
        assert d.get_collection("quest:10", locale="CHS").collection.title == hid
        q10_c = d.get_collection_content("quest:10", locale="EN")
        assert isinstance(q10_c, q.QuestCollectionContent)
        t100 = next(c for c in q10_c.unattached_conversations if c.talk_id == 100)
        assert d.get_conversation(t100.conversation_key, locale="EN").collection_title == ""
        assert d.get_quest_tag("TAG_FALLBACK", locale="EN").quests[0].title == ""
        assert d.get_quest_tag("TAG_FALLBACK", locale="CHS").quests[0].title == hid
        qds = [c for c in q10_c.unattached_conversations if c.source_kind == "quest_dialog"]
        assert [[ln.dialog_node_id for ln in c.lines] for c in qds] == [[5001, 5003], [5010]]
        ar = d.get_activity(50, locale="EN")
        assert ar.direct_talks is not None
        dt = ar.direct_talks
        assert (dt.collection_id, dt.line_count) == ("activity_talk:50", 1)
        assert [(r.collection_id, r.line_count) for r in ar.quests] == [("quest:10", 5)]
        ents = d.changelog(locale="EN").entries
        assert "quest:30" not in {i.collection.collection_id for i in ents}
        q10_cl = next(i for i in ents if i.collection.collection_id == "quest:10")
        assert q10_cl.collection.title == "" and q10_cl.is_new_collection
        assert q10_cl.new_line_count == sum(x.line_count for x in q10_cl.added_speakers) == 5


def test_dialogue_repeated_owners_search_scopes_and_branch_depth(
    _repeated_owners_dialogue_bundle: Path,
) -> None:
    with _open(_repeated_owners_dialogue_bundle) as s:
        fq = q.FuzzyQuery
        ch = _search(s, query=fq(text="Shared Easter Egg Alpha"), collection_id="quest:10")
        r = ch.hits[0].keys[0].dialogue_refs[0]
        assert len(ch.hits) == 1 and (r.collection_id, r.activity_id) == ("quest:10", 50)
        assert r.collection_title == ""
        ah = _search(s, query=fq(text="Activity Exclusive Line"), collection_id="activity_talk:50")
        ar = ah.hits[0].keys[0].dialogue_refs[0]
        exp_a = ("activity_talk:50", 50, "Chromatic Traces")
        assert (ar.collection_id, ar.activity_id, ar.collection_title) == exp_a
        fq_d = fq(text="Dual Activity Shared Line")
        dh = _search(s, query=fq_d, activity_id=51)
        d_refs = [x.collection_id for x in dh.hits[0].keys[0].dialogue_refs]
        assert len(dh.hits) == 1 and d_refs == ["quest:11"]
        assert _search(s, speaker_name="Mualani", activity_id=51).total == 1
        assert _search(s, query=fq_d, activity_id=52).total == 0
        assert _search(s, speaker_name="Mualani", collection_id="activity_talk:50").total == 1
        k9004 = _by_k(_search(s, ref_kinds=["dialogue"]))["9004"]
        assert [x.collection_id for x in k9004.dialogue_refs] == ["quest:20", "talk_type:NARRATOR"]
        assert k9004.dialogue_refs[0].chapter_id == 200
        q20 = s.dialogue.get_collection_content("quest:20", locale="EN")
        assert isinstance(q20, q.QuestCollectionContent)
        dag = q20.unattached_conversations[0]
        exp = [(3001, 0, []), (3002, 1, []), (3004, 1, []), (3003, 1, [3001]), (3005, 0, [])]
        assert [(ln.dialog_node_id, ln.branch_depth, ln.back_edge_ids) for ln in dag.lines] == exp


def test_dialogue_two_phase_extract_and_assemble_parity(
    synthetic_workspace: fx.SyntheticWorkspace,
) -> None:
    ws, schemas, enc = synthetic_workspace, synthetic_workspace.schemas_dir, msgspec.msgpack.encode
    ids = {str(k): k for k in range(101_401, 101_421)}
    doc_m: dict[Locale, dict[str, int]] = {"CHS": ids, "EN": ids}
    with load_timeline(ws.sources_rel_only_path, registry_path=ws.registry_path) as tl:
        assert tl.latest_rel is not None and tl.previous_rel is not None
        ext = partial(dp.extract_all_dialogue_stages, tl, schemas=schemas, substitutions=_SUBS)
        asmb = partial(dp.assemble_dialogue_stage, substitutions=_SUBS, textmap_doc_ids=doc_m)
        st_dir = ext(preassemble=False)["REL"]
        oracle = enc(asmb(st_dir))
        st_pre = ext(preassemble=True)["REL"]
        assert st_pre.prebuilt_result is not None and enc(asmb(st_pre)) == oracle
        l_sp = dp.snapshot_to_dialogue_spec(tl.latest_rel)
        p_sp = dp.snapshot_to_dialogue_spec(tl.previous_rel)
        d_sp = dp.snapshot_to_dialogue_spec(tl.rel_snapshots[0])
        assert l_sp is not None and p_sp is not None and l_sp.reader_kind == "git"
        assert d_sp is not None and d_sp.reader_kind == "directory"
        specs = dm.MultiChannelDialogueSpecs(l_sp, p_sp)
        ex_sp = dp.extract_all_dialogue_stages_from_specs
        st_sp = ex_sp(specs, schemas=schemas, substitutions=_SUBS, preassemble=True)["REL"]
        assert enc(asmb(st_sp)) == oracle
        sub = {k: v for k, v in ids.items() if k != str(fx.TM_DL_AQ_1)}
        sub_m: dict[Locale, dict[str, int]] = {"CHS": sub, "EN": sub}
        assert enc(asmb(st_pre, textmap_doc_ids=sub_m)) == enc(asmb(st_dir, textmap_doc_ids=sub_m))


def test_dialogue_blob_cache_and_typed_decoder_fallback(
    synthetic_workspace: fx.SyntheticWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws, ext = synthetic_workspace, extract_raw_dialogue_snapshot
    with load_timeline(ws.sources_rel_only_path, registry_path=ws.registry_path) as tl:
        lat, prv = tl.latest_rel, tl.previous_rel
        assert lat is not None and prv is not None
        l_fm = resolve_field_mapping(ws.schemas_dir, lat.version)
        p_fm = resolve_field_mapping(ws.schemas_dir, prv.version)
        cache, lr, ld_raw = DialogueBlobCache(), lat.primary_reader, lat.open_dialogue_reader()
        assert isinstance(ld_raw, GitSnapshotReader)
        reads, orig = 0, ld_raw.read_bytes

        def _rb(path: str) -> bytes:
            nonlocal reads
            reads += 1
            return orig(path)

        monkeypatch.setattr(ld_raw, "read_bytes", _rb)
        r1 = ext(lr, ld_raw, l_fm, version_label=lat.version.label, blob_cache=cache)
        assert reads > 0
        reads = 0
        r2 = ext(lr, ld_raw, l_fm, version_label=lat.version.label, blob_cache=cache)
        assert r1 == r2 and reads == 0
        pr, pd, pv = prv.primary_reader, prv.open_dialogue_reader(), prv.version.label
        rp = ext(pr, pd, p_fm, version_label=pv, include_speaker_tables=False, blob_cache=cache)
        assert rp.ordinary_talks
        f = l_fm.get_fields(BINOUTPUT_TALK_GROUP)
        rt, ri = f["dialogList.talkRole.type"], f["dialogList.talkRole.id"]
        role = {rt: spk_mod.TALK_ROLE_NPC, ri: 1005}
        nd: _Obj = {f["dialogList.id"]: 9999901, f["dialogList.talkRole"]: role}
        nd[f["dialogList.nextDialogs"]] = ["bad", 9999902]
        nd[f["dialogList.talkContentTextMapHash"]] = 101401
        doc = {f["talkId"]: 99999, f["type"]: "FREE", f["dialogList"]: [nd]}
        fx.write_json(tmp_path / "BinOutput/Talk/Npc/99999.json", doc)
        dr = DirectorySnapshotReader(tmp_path, tree_paths=DIALOGUE_TREE_PATHS)
        fb = ext(dr, dr, l_fm, version_label="7.2", include_speaker_tables=False)
        assert len(fb.ordinary_talks) == 1 and fb.ordinary_talks[0].talk_id == 99999
        assert fb.ordinary_talks[0].dialog_list[0].next_dialogs == (9999902,)


def test_dialogue_codex_quest_linking_pool_exclusion_and_baseline_stability(
    tmp_path: Path,
) -> None:
    pm = {"talk_role_type": "TALK_ROLE_NPC", "talk_role_id": "1005"}
    pm_ov = pm | {"role_name_hash": 8002, "title_hash": 8003}
    g1 = ((3510001, 9001, (3510007,), pm_ov), (3510007, 9002, (3510008,), pm))
    g2 = ((3510008, 9003, (), pm), (600999, 9004, (), pm))
    gds = [_dn(i, h, nx, **kw) for i, h, nx, kw in (*g1, *g2)]
    t_nar = _rt(77001, "Npc/77001.json", [_dn(7700101, 9005, (), **pm)], talk_type="NARRATOR")
    t_ext = _rt(77002, "Quest/77002.json", [_dn(7700201, 9009, (), **pm)], talk_type="QUEST")
    rk = "id next_reminder_id speaker_hash content_hash"
    r_s = ((8801, 8802, 8001, 9006), (8802, None, 8001, 9007), (8899, None, 8001, 9008))
    rems = [fx.row(rk, r) for r in r_s]
    sqs = [fx.row("sub_id order desc_hash", r) for r in ((35101, 1, 8110), (35102, 2, 8111))]
    q351_b = {"id": 351, "subquests": sqs, "talks": []}
    ch1 = ((3510001, 9001, False), (3510007, 9002, False), (3510008, 9003, False))
    chain = (*ch1, (7700101, 9005, False), (8801, 9006, True), (8802, 9007, True))
    qck = "chapter_id quest_id sort_order"
    q351, q352 = _rq(351, None, title_hash=8101), _rq(352, "AQ", chapter_id=1001, title_hash=8102)
    ch1k = {"id": 1001, "style": "CHAPTER_STYLE_TYPE_AQ", "title_hash": 8100}
    qc = [fx.row(qck, (1001, 351, 1)), fx.row(qck, (1001, 352, 2))]
    np = {1005: {"id": 1005, "name_hash": 8001}}
    c1: _Obj = {"np": np, "ch": {1001: ch1k}, "q": {351: q351, 352: q352}}
    com: _Obj = c1 | {"qc": qc, "cx": {351: _cx(351, 8111, chain)}, "gd": gds, "rm": rems}
    raw_prev = _snap("7.1", ot=[t_nar], qb={351: q351_b}, **com)
    q351_c = q351_b | {"talks": [{"talk_id": 77002, "init_dialog": 7700201}]}
    raw_cur = _snap("7.2", ot=[t_nar, t_ext], qb={351: q351_c}, **com)
    tm_c, tm_e = _tm(
        "8001:派蒙/Paimon|8002:神秘向导/Mysterious Guide|8003:应急食品/Emergency Food|"
        "8100:捕风的异乡人/The Outlander Who Caught the Wind|8101:流浪者的足迹/Outlander Steps|"
        "8102:鸟瞰风物/Bird's Eye View|8110:跟随派蒙/Follow Paimon|8111:爬上岩台/Climb the Rock|"
        "9001:没路走咯/No path ahead|9002:攀爬会消耗体力/Climbing costs stamina|"
        "9003:出发吧/Let us go|9004:留在全局池/Unclaimed global|9005:旁白引导/Narrator line|"
        "9006:提示第一句/Reminder one|9007:提示第二句/Reminder two|"
        "9008:留在提示池/Unclaimed reminder|9009:新增任务对话/Added quest talk"
    )
    base = dl.build_dialogue_baseline(raw_prev, has_text_key=lambda _k: True)
    tks, bdir = [str(k) for k in range(9001, 9010)], tmp_path / "codex_q351"
    bf = fx.build_dialogue_test_bundle
    out = bf(raw_cur, tm_chs=tm_c, tm_en=tm_e, text_keys=tks, out_dir=bdir, previous_baseline=base)
    with _open(out) as s:
        d = s.dialogue
        assert [r.quest_id for r in d.get_chapter(1001, locale="CHS").quests] == [351, 352]
        qm = d.get_collection("quest:351", locale="EN")
        assert qm.collection.quest_family == "AQ" and qm.chapter is not None
        assert (qm.chapter.chapter_id, qm.chapter.seq_idx) == (1001, 0)
        assert (qm.chapter.prev_quest_id, qm.chapter.next_quest_id) == (None, 352)
        qc_ = d.get_collection_content("quest:351", locale="EN")
        assert isinstance(qc_, q.QuestCollectionContent)
        s35 = next(sq for sq in qc_.subquests if sq.subquest_id == 35102)
        assert [c.source_kind for c in s35.conversations] == ["global_dialog", "talk", "reminder"]
        gdl = s35.conversations[0].lines
        assert [ln.dialog_node_id for ln in gdl] == [3510001, 3510007, 3510008]
        g0 = gdl[0]
        assert (g0.speaker_name, g0.override_speaker_name) == ("Paimon", "Mysterious Guide")
        assert g0.title_speaker_name == "Emergency Food"
        assert [ln.dialog_node_id for ln in s35.conversations[2].lines] == [8801, 8802]
        gdp = d.get_pool_page("global_dialog", locale="EN").conversations
        assert [[ln.dialog_node_id for ln in c.lines] for c in gdp] == [[600999]]
        rmp = d.get_pool_page("reminder", locale="EN").conversations
        assert [[ln.dialog_node_id for ln in c.lines] for c in rmp] == [[8899]]
        assert "talk_type:NARRATOR" not in {c.collection_id for c in d.list_collections()}
        cl = d.changelog(locale="EN")
        e0 = cl.entries[0]
        assert len(cl.entries) == 1 and isinstance(e0, q.DialogueChangelogEntry)
        assert (e0.collection.collection_id, e0.collection.chapter_id) == ("quest:351", 1001)
        assert (e0.is_bounded, e0.is_new_collection, e0.new_line_count) == (True, False, 1)


def test_dialogue_codex_quest_dialog_attribution_and_duplicate_talk_suppression() -> None:
    sq = [{"sub_id": 1001, "order": 1, "desc_hash": 8001}]
    tk = [{"talk_id": 100, "init_dialog": 10001}]
    q10 = {"id": 10, "subquests": sq, "talks": tk, "dialog_list": [_dn(20001, 9002)]}
    ts1 = ((100, "Quest", 10001, 9001, None), (101, "FreeGroup", 10001, 9001, "FREE"))
    ts2 = ((102, "FreeGroup", 20001, 9002, "FREE"), (201, "Npc", 30001, 9003, "FREE"))
    ts = (*ts1, *ts2, (202, "Npc", 30001, 9003, "FREE"))
    tks = [_rt(t, f"{d}/{t}.json", [_dn(n, h)], talk_type=tt) for t, d, n, h, tt in ts]
    cx = {10: _cx(10, 8001, ((10001, 9001, False), (20001, 9002, False), (30001, 9003, False)))}
    raw = _snap(q={10: _rq(10, "AQ", title_hash=8000)}, ot=tks, qb={10: q10}, cx=cx)
    tm = {str(k): f"t{k}" for k in (8000, 8001, 9001, 9002, 9003)}
    built = _asm(raw, (9001, 9002, 9003), tm)
    q10_c = [c for c in built.conversations if c.collection_id == "quest:10"]
    got = [(c.source_kind, c.talk_id, c.subquest_id, c.link_source) for c in q10_c]
    e1, e2 = ("talk", 100, 1001, "quest_talk"), ("quest_dialog", None, 1001, "quest_dialog")
    assert got == [e1, e2, ("talk", 201, 1001, "codex_quest")]
    nar = {c.talk_id for c in built.conversations if c.collection_id == "talk_type:NARRATOR"}
    oth = {c.talk_id for c in built.conversations if c.collection_id == "talk_type:OTHER"}
    assert nar == {101, 102} and oth == {202}


def test_dialogue_cutscene_subtitles_and_empty_quest_orphan_chapter(tmp_path: Path) -> None:
    c1 = {"id": 1003, "style": "CHAPTER_STYLE_TYPE_AQ", "title_hash": 8200, "num_hash": 8201}
    c2 = {"id": 9999, "style": "CHAPTER_STYLE_TYPE_AQ", "title_hash": 8202}
    q394 = _rq(394, None, chapter_id=1003, activity_id=5001, title_hash=8210)
    qs = {394: q394, 395: _rq(395, None, chapter_id=1003, title_hash=8211)}
    fc, sk_ = "QUEST_CONTENT_FINISH_PLOT", "sub_id order desc_hash finish_conds"
    f0, f1 = [{"type": fc, "param": [39400]}], [{"type": fc, "param": [39401]}]
    sqs = [fx.row(sk_, (39400, 0, 8219, f0)), fx.row(sk_, (39401, 1, 8220, f1))]
    s_boy, s_girl = "Cs_MDAQ071_Davalin_Boy", "Cs_MDAQ071_Davalin_Girl"
    c0 = {"cutscene_id": 39400, "subtitle_keys": ["Cs_MDAQ071_EmptySrt"]}
    c1_ = {"cutscene_id": 39401, "subtitle_keys": [s_boy, s_girl]}
    c2_ = {"cutscene_id": 39402, "subtitle_keys": ["Cs_MDAQ071_Epilogue"]}
    act = {5001: {"activity_id": 5001, "name_hash": 8205}}
    qb, cs = {394: {"id": 394, "subquests": sqs, "talks": []}}, {39400: c0, 39401: c1_, 39402: c2_}
    raw = _snap(q=qs, ch={1003: c1, 9999: c2}, act=act, qb=qb, cs=cs)
    tm_c, tm_e = _tm(
        "8200:巨龙与自由之歌/Song of the Dragon and Freedom|8201:序章 第三幕/Prologue: Act III|"
        "8202:空章节/Orphan Chapter|8205:风龙活动/Stormterror Event|8210:终幕/Finale|"
        "8211:无台词后续/Silent Epilogue|8219:空白过渡动画/Silent Cutscene|"
        "8220:观看过场动画/Watch Cutscene"
    )
    rows: list[tuple[int, Locale, str, str]] = [
        (1, "CHS", s_boy, "特瓦林飞向天空（空）"),
        (2, "EN", s_boy, "Dvalin soars skyward (Boy)"),
        (3, "CHS", s_girl, "特瓦林飞向天空（荧）"),
        (4, "EN", s_girl, "Dvalin soars skyward (Girl)"),
        (5, "CHS", "Cs_MDAQ071_Epilogue", "风停了"),
    ]
    dts = [fx.dt(i, b, lc, "Subtitle") for i, lc, _, b in rows]
    trs = [fx.tr(i, sk, lc, "Subtitle") for i, lc, sk, _ in rows]
    sc = {sk: i for i, lc, sk, _ in rows if lc == "CHS"}
    se = {sk: i for i, lc, sk, _ in rows if lc == "EN"}
    built = asm.build_dialogue_snapshot(raw, {}, {}, sc, se, tm_c, tm_e, substitutions=_SUBS)
    vsk = frozenset(k for cs_ in raw.cutscene_subtitles.values() for k in cs_.subtitle_keys)
    pre_fn = partial(asm.build_preassembled_dialogue_snapshot, valid_text_hashes=frozenset())
    pre = pre_fn(
        raw, valid_subtitle_keys=vsk, raw_textmap_chs=tm_c, raw_textmap_en=tm_e, substitutions=_SUBS
    )
    p_fn = asm.patch_preassembled_dialogue_result
    patched = p_fn(pre, (), {}, {}, subtitle_doc_id_by_key_chs=sc, subtitle_doc_id_by_key_en=se)
    assert patched is not None and patched.quest_subtitles == built.quest_subtitles
    assert [sub.seq_idx for sub in patched.quest_subtitles] == [0, 1, 2]
    out = fx.quick_bundle(tmp_path / "sub_b", (("7.2", False, True),), dts, trs, dlg=patched)
    with _open(out) as s:
        d, lc_fn = s.dialogue, partial(s.dialogue.list_chapters, locale="EN")
        assert [c.chapter_id for c in lc_fn()] == [1003]
        aq_chs = lc_fn(chapter_style="CHAPTER_STYLE_TYPE_AQ", quest_family="AQ")
        assert [c.chapter_id for c in aq_chs] == [1003]
        assert lc_fn(chapter_style="CHAPTER_STYLE_TYPE_LQ") == []
        cqs = d.get_chapter(1003, locale="EN").quests
        assert [(r.quest_id, r.line_count, r.subtitle_count) for r in cqs] == [
            (394, 0, 3),
            (395, 0, 0),
        ]
        qm = d.get_collection("quest:394", locale="EN")
        assert (qm.collection.quest_family, qm.subtitle_count) == ("AQ", 3)
        q394 = d.get_collection_content("quest:394", locale="EN")
        assert isinstance(q394, q.QuestCollectionContent)
        sq1 = next(sq for sq in q394.subquests if sq.subquest_id == 39401)
        assert [x.text_key for x in sq1.subtitles] == [s_boy, s_girl]
        exp_u = [("Cs_MDAQ071_Epilogue", None, "")]
        assert [(x.text_key, x.doc_id, x.text) for x in q394.unattached_subtitles] == exp_u
        q395 = d.get_collection_content("quest:395", locale="EN")
        assert isinstance(q395, q.QuestCollectionContent)
        assert q395.subquests == [] and q395.unattached_conversations == []
        by_ch = _search(s, query=q.FuzzyQuery(text="Dvalin"), chapter_id=1003)
        assert by_ch.total == 2 and _search(s, speaker_name="Paimon").total == 0
        r0 = by_ch.hits[0].keys[0].dialogue_refs[0]
        assert (r0.source_kind, r0.collection_id, r0.chapter_id) == ("subtitle", "quest:394", 1003)
        assert (r0.activity_id, r0.jump_kind) == (5001, "collection")
        assert r0.chapter_num == "Prologue: Act III"
        assert r0.chapter_title == "Song of the Dragon and Freedom"
        assert _search(s, chapter_id=1003).total == 2 and _search(s, activity_id=5001).total == 2
        ba = _search(s, "CHS", query=q.FuzzyQuery(text="风停了"), activity_id=5001)
        bc = _search(s, "CHS", query=q.FuzzyQuery(text="风停了"), collection_id="quest:394")
        assert ba.total == bc.total == 1
        assert ba.hits[0].text_source == bc.hits[0].text_source == "Subtitle"
        dreq = q.DocKeysRequest(doc_id=by_ch.hits[0].doc_id, locale="EN", activity_id=5001)
        dk = s.text.doc_keys(dreq)
        assert dk.total == 1 and dk.keys[0].dialogue_refs[0].source_kind == "subtitle"


def test_dialogue_reading_endpoints_secondary_locale(
    compiled_bundle_rel_beta: _Bundle,
) -> None:
    aq, anec = f"quest:{fx.MQ_AQ_START}", f"anecdote:{fx.ANECDOTE_NEW_ID}"
    act, gd = f"activity_talk:{fx.ACTIVITY_ID}", "global_dialog"
    qcc, fcc = q.QuestCollectionContent, q.FlatCollectionContent
    with _open(compiled_bundle_rel_beta) as s:
        d = s.dialogue
        gct, gp = d.get_collection_content, d.get_pool_page
        gw, gv = d.get_pool_window, d.get_conversation
        for pri, sec in (("CHS", "EN"), ("EN", "CHS")):
            bq, oq, dq = _tri(gct, pri, sec, aq)
            assert isinstance(bq, qcc) and isinstance(oq, qcc) and isinstance(dq, qcc)
            assert bq.secondary_locale is None and dq.secondary_locale == sec
            for sq in bq.subquests:
                assert sq.secondary is None and all(sb.secondary is None for sb in sq.subtitles)
                assert all(ln.secondary is None for c in sq.conversations for ln in c.lines)
            for dsq, osq in zip(dq.subquests, oq.subquests, strict=True):
                assert dsq.secondary == q.SubquestSecondary(desc=osq.desc, step_desc=osq.step_desc)
                for dsb, osb in zip(dsq.subtitles, osq.subtitles, strict=True):
                    assert dsb.secondary == q.SubtitleSecondary(doc_id=osb.doc_id, text=osb.text)
                for dc, oc in zip(dsq.conversations, osq.conversations, strict=True):
                    assert [ln.secondary for ln in dc.lines] == [_dls_ln(ln) for ln in oc.lines]
            bf, of, df = _tri(gct, pri, sec, anec)
            assert isinstance(bf, fcc) and isinstance(of, fcc) and isinstance(df, fcc)
            assert bf.secondary_locale is None and df.secondary_locale == sec
            assert all(ln.secondary is None for c in bf.conversations for ln in c.lines)
            assert df.conversations[0].lines[0].secondary == _dls_ln(of.conversations[0].lines[0])
            ep = gp(gd, locale=pri, limit=0, secondary_locale=sec)
            assert ep.secondary_locale == sec and ep.conversations == []
            p_p = _tri(gp, pri, sec, gd, limit=1)
            bw, ow, dw = _tri(gw, pri, sec, gd, 60003, radius=0)
            for bp, op, dp_ in (p_p, (bw, ow, dw)):
                assert bp.secondary_locale is None and bp.total_conversations == 2
                assert all(ln.secondary is None for c in bp.conversations for ln in c.lines)
                assert dp_.secondary_locale == sec and dp_.total_conversations == 2
                l0 = dp_.conversations[0].lines[0].secondary
                assert l0 is not None and l0.text == op.conversations[0].lines[0].text
            qck = bq.subquests[0].conversations[0].conversation_key
            bc_, oc_, dc_ = _tri(gv, pri, sec, qck)
            assert bc_.secondary_locale is None and bc_.secondary is None
            assert all(ln.secondary is None for ln in bc_.conversation.lines)
            assert dc_.secondary_locale == sec and dc_.secondary == _ccs(oc_, full=True)
            l_dc = dc_.conversation.lines[0].secondary
            assert l_dc is not None and l_dc.text == oc_.conversation.lines[0].text
            pck = bw.target_conversation_key
            assert gv(pck, locale=pri, secondary_locale=sec).secondary == _ccs(gv(pck, locale=sec))
            ac_ = gct(act, locale=pri)
            assert isinstance(ac_, fcc)
            ack = ac_.conversations[0].conversation_key
            dac, oac = gv(ack, locale=pri, secondary_locale=sec), gv(ack, locale=sec)
            assert dac.activity_id == fx.ACTIVITY_ID and dac.secondary == _ccs(oac, act=True)
            for fn, a in ((gct, aq), (gp, gd), (gv, qck)):
                fx.assert_raises(ValueError, fn, a, locale=pri, secondary_locale=pri)
            fx.assert_raises(ValueError, gw, gd, 60003, radius=0, locale=pri, secondary_locale=pri)


def test_dialogue_secondary_missing_text_rubies_and_speaker_dedup(tmp_path: Path) -> None:
    en_r = json.dumps([{"offset": 0, "text": "note", "kind": "S"}])
    ch_r = json.dumps([{"offset": 0, "text": "注", "kind": "S"}])
    s_t: list[tuple[int, Locale, fx.Src, str, str]] = [
        (1, "CHS", "TextMap", "仅有中文文本", ""),
        (2, "CHS", "TextMap", "提瓦特", ch_r),
        (3, "EN", "TextMap", "Teyvat", en_r),
    ]
    s_t += [(4, "CHS", "Subtitle", "过场字幕一", ""), (5, "CHS", "Subtitle", "过场字幕二", "")]
    s_t.append((6, "EN", "Subtitle", "Cutscene Two", ""))
    dts = [fx.dt(i, t, lc, sr, ruby_json=rj) for i, lc, sr, t, rj in s_t]
    trs = [fx.tr(i, f"k{i}", lc, sr) for i, lc, sr, _, _ in s_t]
    qs_k = "quest_id subquest_id cutscene_id subtitle_key seq_idx doc_id_chs doc_id_en"
    qsr = ((901, 90101, 1, "SubMissingEn", 0, 4, None), (901, 90101, 2, "SubTwo", 1, 5, 6))
    qsubs = [msgspec.convert(fx.row(qs_k, r), dm.QuestSubtitleRecord) for r in qsr]
    s1, s2 = dlg.spk(1, "安柏", "Amber", lines=2), dlg.spk(2, "侦察骑士安柏", "Amber", ov=1)
    spks = [s1, s2, dlg.spk(3, "侦察骑士", "Outrider", title=1)]
    l1_ = dlg.dline(1, 1, "quest:901", 0, 1001, "k1", 1, None, 1)
    l2_ = dlg.dline(2, 1, "quest:901", 1, 1002, "k2", 2, 3, 1, ov_id=2, title_id=3)
    cv = dlg.conv(1, "quest:901/talk:1", "quest:901", subquest_id=90101, talk_id=1, lines=2)
    sq_r = dm.SubquestRecord(90101, 901, 1, "仅中文目标", "", "步骤", "Step")
    colls, qs = [_qc(901, "测试任务", "Test Quest", n=2)], [dm.QuestRecord(901, "quest:901")]
    dr = _dr(spks=spks, colls=colls, qs=qs, sqs=[sq_r], qsubs=qsubs, convs=[cv], lines=[l1_, l2_])
    out = fx.quick_bundle(tmp_path / "sec_edge", (("7.2", False, True),), dts, trs, dlg=dr)
    with _open(out) as s:
        ct = s.dialogue.get_collection_content("quest:901", locale="CHS", secondary_locale="EN")
        assert isinstance(ct, q.QuestCollectionContent) and ct.secondary_locale == "EN"
        sq = ct.subquests[0]
        assert sq.secondary == q.SubquestSecondary(desc="", step_desc="Step")
        l1, l2 = sq.conversations[0].lines
        assert l1.secondary == _dls(None, "", "Amber")
        assert (l2.speaker_name, l2.override_speaker_name) == ("安柏", "侦察骑士安柏")
        assert l2.title_speaker_name == "侦察骑士"
        r_en = [q.RubyAnnotation(offset=0, text="note", kind="S")]
        assert l2.secondary == _dls(3, "Teyvat", "Amber", None, "Outrider", r_en)
        s1_, s2_ = sq.subtitles
        assert s1_.secondary == q.SubtitleSecondary(doc_id=None, text="")
        assert s2_.secondary == q.SubtitleSecondary(doc_id=6, text="Cutscene Two")


def test_dialogue_polish_dag_grouping_tags_and_first_seen(tmp_path: Path) -> None:
    v09, v65, v72 = encode_version("0.9"), encode_version("6.5"), fx.V72
    d1, d2 = fx.dt(1, "旧台词", "CHS", ver=v09), fx.dt(2, "Old Line", "EN", ver=v09)
    dts = [d1, d2, fx.dt(3, "继续阅读", "CHS", ver=v72), fx.dt(4, "离开", "CHS", ver=v72)]
    tr_f = partial(fx.tr, key="rehashed_k", ver=v65, spans="6.5-7.2")
    trs = [tr_f(1, loc="CHS"), tr_f(2, loc="EN")]

    def _ch(cid: int, nt: str, f: dlg.QF = "WQ", g: _IO = None, q_: int = 0) -> dm.ChapterRecord:
        nc, ne, tc, te = nt.split("/")
        cv = int(q_ > 0)
        return dlg.chap(cid, f, tc, te, group_id=g, num=(nc, ne), quests=q_, convs=cv, lines=q_)

    chs = [
        _ch(10095, "山中好长日·第二章/Long Days II/地狱/Hell", q_=1),
        _ch(10086, "山中好长日·序章/Long Days Prologue/魔山/Magic Mountain", q_=2),
        _ch(10132, "山中好长日·第三章/Long Days III/审判/Judgement"),
        _ch(10094, "山中好长日·第一章/Long Days I/天堂/Heaven"),
        _ch(10181, "谐律上的咏叙诗·第三章/Canticles III/狂想曲/Rhapsody", g=10181),
        _ch(10183, "谐律上的咏叙诗·序曲/Canticles Overture/诡镇之梦/Dream"),
        _ch(10185, "谐律上的咏叙诗·终章/Canticles Finale/安魂曲/Requiem"),
        _ch(10196, "奔霄颂玉轮·尾声/Lantern Epilogue/白马闲游记/Epilogue", "EQ", 10268),
        _ch(10268, "奔霄颂玉轮 第一幕/Lantern Act I/在云间/Clouds", "EQ", 10268),
    ]
    q51, q52, q53, t_sz = "quest:501", "quest:502", "quest:503", "MAINQUEST_TAG_SNEZ_QUEEN"
    c51 = _qc(501, "山中一", "Mountain One", n=7, sort_order=10, desc=("描述一", "Desc One"))
    c52 = _qc(502, "独立空任务", "Standalone Empty", n=0, convs=0, sort_order=20)
    colls = [c51, c52, _qc(503, "山中二", "Mountain Two", sort_order=30)]
    q_1 = dm.QuestRecord(501, q51, 10086, 0, quest_tag=t_sz)
    q_2 = dm.QuestRecord(503, q53, 10086, 1, quest_tag=t_sz)
    qs = [q_1, dm.QuestRecord(502, q52, None, 0, quest_tag="MAINQUEST_TAG_GUIDE"), q_2]
    p1 = ((10, "rehashed_k", 1, 2, False, "[11,12]"), (11, "k3", 3, None, True, "[13]"))
    p2 = ((13, "k3", 3, None, False, "[14,15]"), (14, "k3", 3, None, True, "[16]"))
    p3 = ((16, "k3", 3, None, False, ""), (15, "k4", 4, None, True, ""))
    dls = [dlg.dline(8, 2, q53, 0, 20, "k3", 3, None, 2)]
    for i, (n, k, c, e, ic, x) in enumerate((*p1, *p2, *p3, (12, "k4", 4, None, True, "")), 1):
        dls.insert(i - 1, dlg.dline(i, 1, q51, i - 1, n, k, c, e, 1, is_choice=ic, next_json=x))
    cvs = [dlg.conv(1, f"{q51}/talk:1", q51, lines=7), dlg.conv(2, f"{q53}/talk:2", q53)]
    clc = [dlg.cl_coll(q51, False, mod_en=2), dlg.cl_coll(q53, True, new_chs=1, new_en=1)]
    cls = [dlg.cl_spk(q51, 1, mod_en=2), dlg.cl_spk(q53, 2, new_chs=1, new_en=1)]
    spks = [dlg.spk(1, "安柏", "Amber", lines=6), dlg.spk(2, "派蒙", "Paimon", lines=2)]
    dr = _dr(spks=spks, chs=chs, colls=colls, qs=qs, convs=cvs, lines=dls, clc=clc, cls=cls)
    qb = fx.quick_bundle
    out = qb(tmp_path / "polish", ("0.9", "6.5", "7.2"), dts, trs, dlg=dr, previous_rel_code=None)
    with _open(out) as s:
        d, lq = s.dialogue, s.dialogue.list_quests
        wq_c = [c.chapter_id for c in d.list_chapters(locale="EN", quest_family="WQ")]
        assert wq_c == [10086, 10094, 10095, 10132, 10183, 10181, 10185]
        eq_c = [c.chapter_id for c in d.list_chapters(locale="CHS", quest_family="EQ")]
        assert eq_c == [10268, 10196]
        lqc = partial(lq, locale="CHS")
        assert [i.collection_id for i in lqc().quests] == [q51, q53, q52]
        assert lqc(query="²").total == lqc(query="99999999999999999999").total == 0
        assert [i.collection_id for i in lqc(query=q51).quests] == [q51]
        assert [i.collection_id for i in lqc(query="QUEST:503").quests] == [q53]
        qlp = [i.collection_id for i in lq(locale="EN", query="Long Days Prologue").quests]
        assert qlp == [q51, q53] and d.browse_counts().quest_tags == 2
        tm_ = {i.tag: i for i in d.list_quest_tags()}[t_sz]
        assert (tm_.quest_count, tm_.line_count, tm_.quest_families) == (2, 8, ["WQ"])
        det = d.get_collection(q51, locale="CHS", secondary_locale="EN")
        assert (det.secondary_title, det.secondary_desc) == ("Mountain One", "Desc One")
        s_ch = (det.secondary_chapter_num, det.secondary_chapter_title)
        assert s_ch == ("Long Days Prologue", "Magic Mountain")
        m_cnt = (det.changelog_modified_line_count, det.secondary_changelog_modified_line_count)
        assert m_cnt == (0, 2)
        cv = d.get_conversation(f"{q51}/talk:1", locale="CHS", secondary_locale="EN")
        exp_bd = [(10, 0), (11, 0), (13, 0), (14, 0), (16, 0), (15, 1), (12, 1)]
        assert [(ln.dialog_node_id, ln.branch_depth) for ln in cv.conversation.lines] == exp_bd
        hist = s.text.history(locale="CHS", text_source="TextMap", text_key="rehashed_k")
        assert len(hist.entries) == 1
        assert (hist.entries[0].pair_first_seen, hist.entries[0].value_first_seen) == ("6.5", "0.9")
        sc_k = "collections_chs collections_en added_speakers_chs added_speakers_en"
        exp_sc = msgspec.convert(fx.row(sc_k, (1, 2, 1, 1)), q.DialogueChangelogSummaryCounts)
        assert d.changelog_summary_counts() == exp_sc
        cl_c = d.changelog(locale="CHS", quest_tag=t_sz)
        assert _cl_ids(cl_c) == [q53] and cl_c.quest_tag == t_sz
        assert _cl_ids(d.changelog(locale="EN", quest_tag=t_sz)) == [q51, q53]
        cas, csc = d.changelog_added_speakers, d.changelog_speaker_collections
        cqt = d.changelog_quest_tags
        assert [x.name for x in cas(locale="CHS", quest_tag=t_sz)] == ["派蒙"]
        assert [c.collection_id for c in csc("派蒙", locale="CHS", quest_tag=t_sz)] == [q53]
        assert csc("派蒙", locale="CHS", quest_tag="MAINQUEST_TAG_GUIDE") == []
        assert [(t.tag, t.quest_count) for t in cqt(locale="EN")] == [(t_sz, 2)]
        assert [(t.tag, t.quest_count) for t in cqt(locale="EN", quest_family="WQ")] == [(t_sz, 2)]
        assert cqt(locale="EN", quest_family="AQ") == []


def test_extract_strips_mainquest_tag_anecdote_end_to_end(tmp_path: Path) -> None:
    mq_c = "id chapterId series type mainQuestTag activityId "
    mq_c += "suggestTrackMainQuestList titleTextMapHash descTextMapHash"
    r1 = fx.row(mq_c, (10801, 0, 0, "WQ", "MAINQUEST_TAG_ANECDOTE", 0, [], 9101, 0))
    r2 = fx.row(mq_c, (10802, 0, 0, "WQ", "MAINQUEST_TAG_GUIDE", 0, [], 9102, 0))
    fx.write_json(tmp_path / "ExcelBinOutput/MainQuestExcelConfigData.json", [r1, r2])
    fm, rdr = fx.canonical_field_mapping("7.2"), DirectorySnapshotReader(tmp_path)
    ex_fn = extract_raw_dialogue_snapshot
    ext = ex_fn(rdr, rdr, fm, version_label="7.2", include_speaker_tables=False)
    assert [ext.quests[i].quest_tag for i in (10801, 10802)] == [None, "MAINQUEST_TAG_GUIDE"]
    built = _asm(ext, (), {"9101": "Hidden Anecdote Shell", "9102": "Guide Quest"})
    _mini(tmp_path / "bundle", colls=built.collections, qs=built.quests)
    with _open(tmp_path / "bundle") as s:
        d = s.dialogue
        assert d.browse_counts().quest_tags == 1
        assert [t.tag for t in d.list_quest_tags()] == ["MAINQUEST_TAG_GUIDE"]
        fx.assert_raises(KeyError, d.get_quest_tag, "MAINQUEST_TAG_ANECDOTE")
        aq = d.get_collection("quest:10801", locale="EN")
        assert aq.collection.quest_tag is None and aq.collection.title == "Hidden Anecdote Shell"
        qids = {i.collection_id for i in d.list_quests(locale="EN").quests}
        assert qids == {"quest:10801", "quest:10802"}


def test_within_collection_exact_subset_dedup_and_interaction_ordering() -> None:
    ia_k, bc = "QuestDialogue/AQ/Liyue1_1000/Q10000201", dlg.bc
    s6_ = dlg.sub(100006, 2, desc_hash=8006, finish_talks=(10000202,))
    s6 = msgspec.structs.replace(s6_, show_type="QUEST_HIDDEN")
    s2 = dlg.sub(100002, 1, desc_hash=8002, finish_talks=(100002, 10000201))
    sqs = (s2, s6, dlg.sub(100007, 3, desc_hash=8007), dlg.sub(100008, 4, desc_hash=8008))
    q1 = ((100002, 10000201, 100002, None), (10000201, 10000221, 100002, ia_k))
    q2 = ((10000202, 10000231, 100006, None), (10000203, 10000231, 100007, None))
    q3 = ((10000801, 10000801, 100008, None), (10000802, 10000802, 100008, None))
    qls = (*q1, *q2, *q3)
    qtks = tuple(dlg.qlink(t, i, perform_cfg=p, begin_conds=(bc(s),)) for t, i, s, p in qls)
    n02 = [_dn(10000201, 9001, (10000202,)), _dn(10000202, 9002)]
    n21 = [_dn(10000221, 9003, (10000222,)), _dn(10000222, 9004), *n02]
    n81 = [_dn(10000801, 9006, (10000810,)), _dn(10000810, 9008)]
    n82 = [_dn(10000802, 9007, (10000810,)), _dn(10000810, 9008)]
    n31, n51 = [_dn(10000231, 9005)], [_dn(5000101, 9009)]
    t1 = ((100002, "Quest", n02), (10000201, "Quest", n21), (10000202, "Quest", n31))
    t2 = ((10000203, "Quest", n31), (10000801, "Quest", n81), (10000802, "Quest", n82))
    t3 = ((50001, "Activity", n51), (50002, "Activity", n51))
    tks = [_rt(t, f"{d}/{t}.json", ns) for t, d, ns in (*t1, *t2, *t3)]
    a1 = dlg.tlink(50001, 2045, init_dialog=5000101)
    a2 = dlg.tlink(50002, 2045, init_dialog=5000101, begin_conds=(bc(1000, "3"),))
    g = (((10000201, False), (10000202, False), (10000221, False), (10000222, False)),)
    act = {2045: {"activity_id": 2045, "name_hash": 8045}}
    qb = {1000: dlg.qbin(1000, subquests=sqs, talks=qtks)}
    q_m, ia_m = {1000: _rq(1000, "AQ", title_hash=8000)}, {ia_k: dm.RawInterActionInfo(groups=g)}
    raw = _snap(q=q_m, ot=tks, act=act, qb=qb, ag=(a1, a2), ia=ia_m)
    keys = tuple(range(9001, 9010))
    tm = {str(k): f"t{k}" for k in (8000, 8002, 8006, 8007, 8008, 8045, *keys)}
    built = _asm(raw, keys, tm)
    qc = [c for c in built.conversations if c.collection_id == "quest:1000"]
    got = [(c.talk_id, c.subquest_id, c.line_count) for c in qc]
    exp_qc = [(10000201, 100002, 4), (10000203, 100007, 1)]
    assert got == [*exp_qc, (10000801, 100008, 2), (10000802, 100008, 2)]
    cid0 = qc[0].conversation_id
    sup = [ln.dialog_node_id for ln in built.dialogue_lines if ln.conversation_id == cid0]
    assert sup == [10000201, 10000202, 10000221, 10000222]
    ac = [c for c in built.conversations if c.collection_id == "activity_talk:2045"]
    assert [(c.talk_id, c.conds_json) for c in ac] == [(50001, "")]


def test_targeted_interaction_extraction_only_loads_multicomp_and_merges_beta(
    tmp_path: Path,
) -> None:
    p1, p2, p9 = (f"QuestDialogue/AQ/Test_10/{n}" for n in ("Q1001", "Q1002", "Q1099"))

    def _ia(*grps: tuple[tuple[int, bool], ...]) -> dm.RawInterActionInfo:
        ids = frozenset(d for g in grps for d, _ in g)
        return dm.RawInterActionInfo(groups=grps, qbin_dialog_ids=ids)

    nk = "id nextDialogs talkContentTextMapHash"
    t1 = {"id": 1001, "initDialog": 100101, "performCfg": p1}
    t2 = {"id": 1002, "initDialog": 100221, "performCfg": p2}
    d1 = [fx.row(nk, (100101, [100102], 1)), fx.row(nk, (100102, [], 2))]
    d2 = [fx.row(nk, r) for r in ((100201, [100202], 3), (100202, [], 4), (100221, [], 5))]
    g2: list[list[_Obj]] = [
        [{"type": "LOOK_AT"}],
        [{"type": "BLACK_SCREEN", "dialogID": 100201}],
        [{"type": "DIALOG_CLEAR", "dialogID": 100202}],
        [{"type": "DIALOG_SELECT", "dialogIDList": [100221]}],
    ]
    mq = [{"id": 10, "type": "AQ", "titleTextMapHash": 100, "descTextMapHash": 0}]
    q10 = {"id": 10, "subQuests": [], "talks": [t1, t2], "dialogList": []}
    for rel, obj in (
        ("ExcelBinOutput/MainQuestExcelConfigData.json", mq),
        ("BinOutput/Quest/10.json", q10),
        ("BinOutput/Talk/Quest/1001.json", {"talkId": 1001, "dialogList": d1}),
        ("BinOutput/Talk/Quest/1002.json", {"talkId": 1002, "dialogList": d2}),
        (f"BinOutput/InterAction/{p1}.json", {"group": [[{"type": "DIALOG", "dialogID": 100101}]]}),
        (f"BinOutput/InterAction/{p2}.json", {"group": g2}),
    ):
        fx.write_json(tmp_path / rel, obj)
    ov = {BINOUTPUT_QUEST_GROUP: {"talks.performCfg": "performCfg"}}
    ov["BinOutput/InterAction/**/*.json"] = {"group.dialogIDList": "dialogIDList"}
    fm = fx.canonical_field_mapping("7.3", overrides=ov)
    pr = DirectorySnapshotReader(tmp_path)
    dr = DirectorySnapshotReader(tmp_path, tree_paths=DIALOGUE_TREE_PATHS)
    ex_fn = extract_raw_dialogue_snapshot
    ext = ex_fn(pr, dr, fm, version_label="7.3", include_speaker_tables=False)
    i1 = _ia(((100101, False),))
    i2 = _ia(((100201, False),), ((100202, False),), ((100221, True),))
    assert ext.interaction_infos == {p1: i1, p2: i2}
    i9 = _ia(((109901, False), (109902, False)))
    b_ia = {p2: _ia(((100201, False), (100299, False))), p9: i9}
    beta = dm.RawDialogueSnapshot("7.3.51", interaction_infos=b_ia)
    merged = dl.merge_rel_and_beta_raw_dialogue(ext, beta)
    i2_m = _ia(((100201, False),), ((100202, False),), ((100221, True),), ((100299, False),))
    assert merged.raw.interaction_infos == {p1: i1, p2: i2_m, p9: i9}
