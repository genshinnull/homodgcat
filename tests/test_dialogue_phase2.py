from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from contextlib import closing
from pathlib import Path

import msgspec

from homodgcat.bundle import models as bm
from homodgcat.dialogue import assembler as asm
from homodgcat.dialogue import models as dm
from homodgcat.dialogue import ordering
from homodgcat.dialogue.speakers import TALK_ROLE_NPC

from . import _dlg_fixtures as dlg
from . import _fixtures as fx

type _IO = int | None
type _SO = str | None
type _IT = tuple[int, ...]
type _N = dm.RawDialogNode

_G, _ACT_C = "TALK_ROLE_GADGET", "QUEST_COND_ACTIVITY_CLIENT_COND"


def _kv(s: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for x in s.split("|"):
        k, _, v = x.partition(":")
        out[k] = v
    return out


_SK = _kv(
    "n:npcs|g:gadgets|av:avatars|q:quests|ac:activities|an:anecdotes|hf:homeworld_furniture|"
    "hn:homeworld_npcs|he:homeworld_events|fs:furniture_suites|qs:quest_primary_scenery|"
    "qb:quest_binoutputs|cq:codex_quests|t:ordinary_talks|ag:activity_group_links|"
    "sg:scenery_group_links|sb:storyboard_group_links|fg:furniture_group_links|"
    "ng:npc_group_links|bg:blossom_group_links|gg:gadget_group_links|te:talk_excel_links"
)


def _snap(v: str, *parts: Mapping[str, object], **kw: object) -> dm.RawDialogueSnapshot:
    d: dict[str, object] = {"version": v}
    for p in (*parts, kw):
        for k, val in p.items():
            d[_SK.get(k, k)] = val
    return msgspec.convert(d, dm.RawDialogueSnapshot)


def _n(nid: int, ch: int, role: str = "1001", nxt: _IT = (), rt: str = TALK_ROLE_NPC) -> _N:
    return dm.RawDialogNode(nid, nxt, rt, role, ch)


def _t(tid: int, rel: str, ns: Sequence[_N], tt: _SO = None) -> dm.RawTalk:
    return dlg.talk(tid, rel, ns, talk_type=tt)


def _t1(
    tid: int, pfx: str, nid: int, ch: int, r: str = "1001", tt: _SO = None, **kw: object
) -> dm.RawTalk:
    nd = dlg.node(nid, ch, (), role_id=r, **kw)
    return dlg.talk(tid, f"{pfx}/{tid}.json", [nd], talk_type=tt)


def _q(qid: int, th: _IO = None, qt: str = "WQ", act: _IO = None) -> dm.RawQuest:
    return dm.RawQuest(qid, quest_type=qt, title_hash=th, activity_id=act)


def _qb(qid: int, subs: Sequence[int] = (), tids: Sequence[int] = ()) -> dm.RawQuestBinOutput:
    ss = tuple(dm.RawSubquest(s, i) for i, s in enumerate(subs, 1))
    return dm.RawQuestBinOutput(qid, ss, tuple(dm.RawQuestTalkLink(t) for t in tids))


def _cx(qid: int, sid: int) -> dm.RawCodexQuest:
    it = dm.RawCodexItem(1, dialogs=(dm.RawCodexDialog(sid),))
    return dm.RawCodexQuest(qid, (dm.RawCodexSubquest(items=(it,)),))


def _bc(t: str, *p: str) -> dm.RawBeginCond:
    return dm.RawBeginCond(t, p)


def _st(sid: int, st: str = "2") -> dm.RawBeginCond:
    return dm.RawBeginCond("QUEST_COND_STATE_EQUAL", (str(sid), st))


def _prov(ts: set[int], ns: set[int]) -> dm.BetaProvenance:
    return dm.BetaProvenance(beta_only_talk_ids=frozenset(ts), beta_only_node_ids=frozenset(ns))


def _tm(spec: str, n_end: int = 0) -> tuple[dict[str, str], dict[str, str]]:
    ps: dict[int | str, tuple[str, str]] = {}
    for k, rest in _kv(spec).items():
        c, _, e = rest.partition("/")
        ps[k] = (c, e)
    return dlg.dual_tm(ps, auto_range=range(1001, n_end) if n_end else None)


def _build(
    raw: dm.RawDialogueSnapshot,
    spec: str,
    n_end: int = 0,
    *,
    dk: Sequence[int] | None = None,
    prov: dm.BetaProvenance | None = None,
) -> dm.DialogueBuildResult:
    tm_c, tm_e = _tm(spec, n_end)
    dks = range(1001, n_end) if (dk is None and n_end) else dk
    return dlg.assemble(raw, tm_c, tm_e, doc_keys=dks, beta_provenance=prov)


def _routes(by: dict[int, dm.ConversationRecord], spec: str) -> None:
    for item in spec.split("|"):
        cid, _, tids = item.partition("=")
        for t in tids.split(","):
            assert by[int(t)].collection_id == cid


def test_phase2_3a_redacted_activity_talk_and_talk_level_metadata_speakers() -> None:
    tl = dlg.tlink
    tks = [
        _t1(536501, "Activity", 5365011, 990001, "1005", "ACTIVITY"),
        _t1(536502, "Scenery", 5365021, 990002, "1002", "SCENERY"),
        _t1(536503, "FreeGroup", 5365031, 990003, "1005", "FREE"),
    ]
    te = tuple(tl(t, 5365, load_type="TALK_ACTIVITY", npc_ids=(1003,)) for t in (536501, 536503))
    p1 = {
        "n": dlg.npcs((1001, 11), (1002, 12), (1003, 13), (1005, 15)),
        "ac": {5365: dm.RawActivity(5365, 20)},
        "qs": {101001: dm.RawQuestPrimaryScenery(101001, 5365001)},
    }
    p2 = {
        "t": tks,
        "ag": (tl(536501, 5365, npc_ids=(1001,)),),
        "sg": (tl(536502, 101001, npc_ids=(1002,)),),
        "te": te,
    }
    raw = _snap("7.3.50", p1, p2)
    spec = (
        "11:迪奥娜/Diona|12:班尼特/Bennett|13:菲谢尔/Fischl|"
        "15:派蒙/Paimon|20:活动五三六五/Event 5365"
    )
    prov = _prov({536501, 536502, 536503}, {5365011, 5365021, 5365031})
    built = _build(raw, spec, dk=[], prov=prov)
    spk = {s.speaker_id: s.name_en for s in built.speakers}
    act = [c for c in built.collection_speaker_counts if c.collection_id == "activity_talk:5365"]
    got = sorted((spk[c.speaker_id], c.is_metadata_fallback) for c in act)
    assert got == [("Bennett", True), ("Diona", True), ("Fischl", True)]
    rt = {r.talk_id: r for r in built.redacted_talks}
    r1, r2, r3 = rt[536501], rt[536502], rt[536503]
    assert (r1.collection_id, r1.has_unredacted_speakers) == ("activity_talk:5365", False)
    assert bm.decode_str_list(r1.metadata_speakers_en_json) == ["Diona", "Fischl"]
    assert bm.decode_str_list(r1.metadata_speakers_chs_json) == ["菲谢尔", "迪奥娜"]
    assert (r2.collection_id, r2.has_unredacted_speakers) == ("activity_talk:5365", True)
    assert (r2.metadata_speakers_chs_json, r2.metadata_speakers_en_json) == ("", "")
    r3t = (r3.collection_id, r3.metadata_speakers_chs_json, r3.metadata_speakers_en_json)
    assert r3t == ("talk_type:NARRATOR", "", "")


def test_phase2_3b_free_group_subquest_linking_isolation_dedup_and_chains() -> None:
    tl, ql = dlg.tlink, dlg.qlink
    s11 = tuple(dm.RawSubquest(s, i) for i, s in enumerate((500, 1102204, 1102205, 1102206), 1))
    s9 = (dlg.sub(99901, 1, finish_talks=(1102204,)),)
    qb1 = dm.RawQuestBinOutput(11022, s11, (ql(1102204, 4001), ql(1102206, 6001)))
    qbins = {11022: qb1, 999: dm.RawQuestBinOutput(999, s9, (ql(1102205),))}
    n4 = [_n(4101, 1002, "101"), _n(4102, 1003, "101")]
    n5 = [_n(5101, 1004, "101", (5102,)), _n(5102, 1005, "101")]
    n6 = [_n(6001, 1006, "101"), _n(6002, 1007, "101")]
    tks = [_t1(1102204, "Quest", 4001, 1001, "101", "QUEST")]
    tks += [_t(1102204, "FreeGroup/1102204.json", n4, "FREE")]
    tks += [_t(1102205, "FreeGroup/1102205.json", n5, "FREE")]
    tks += [_t(1102206, "Quest/1102206.json", n6, "QUEST")]
    tks += [_t1(1102206, "FreeGroup", 6001, 1006, "101", "FREE")]
    tks.append(_t1(500, "FreeGroup", 5001, 1008, "101", "FREE"))
    p1 = {"n": dlg.npcs((101, 10)), "q": {11022: _q(11022, 20), 999: _q(999, 21)}, "qb": qbins}
    p2 = {"ac": {90: dm.RawActivity(90, 22)}, "cq": {999: _cx(999, 5001)}, "t": tks}
    p3 = {"ag": (tl(1102205, 90),), "gg": (tl(1102205, 999),), "ng": (tl(1102205, 101),)}
    raw = _snap("7.3", p1, p2, p3, te=(tl(500, 999, load_type="TALK_NORMAL_QUEST"),))
    spec = "10:旁白角色/Speaker|20:主任务/Main Quest|"
    spec += "21:干扰任务/Decoy Quest|22:干扰活动/Decoy Activity"
    built = _build(raw, spec, 1009)
    q11 = [c for c in built.conversations if c.collection_id == "quest:11022"]
    fg4 = [c for c in q11 if c.talk_id == 1102204 and c.origin_kind == "narrator"]
    assert len(fg4) == 1 and fg4[0].subquest_id == 1102204
    assert (fg4[0].has_dialog_chains, fg4[0].link_source) == (False, "free_group")
    assert len([c for c in q11 if c.talk_id == 1102204 and c.origin_kind is None]) == 1
    fg5 = [c for c in q11 if c.talk_id == 1102205]
    assert len(fg5) == 1 and (fg5[0].subquest_id, fg5[0].origin_kind) == (1102205, "narrator")
    assert fg5[0].has_dialog_chains is True
    c6 = [c for c in built.conversations if c.talk_id == 1102206]
    assert len(c6) == 1 and c6[0].origin_kind is None
    nar = [c.talk_id for c in built.conversations if c.collection_id == "talk_type:NARRATOR"]
    assert nar == [500] and [c for c in built.conversations if c.collection_id == "quest:999"] == []


def test_phase2_3c_single_owner_scenery_furniture_and_teapot_gadgets() -> None:
    tl, qps = dlg.tlink, dm.RawQuestPrimaryScenery
    gt = ((70001, 1004), (70002, 1004), (70003, 1005), (70004, 1005))
    tks = [_t1(100, "Storyboard", 1001, 1001), _t1(200, "Scenery", 2001, 1002, tt="SCENERY")]
    tks += [_t(300, "300.json", [_n(3001, 1003)], "FURNITURE")]
    tks += [_t1(t, "Gadget", t * 10 + 1, c, "10212", "GADGET", role_name_hash=10) for t, c in gt]
    tks.append(_t1(71001, "Gadget", 710011, 1006, "1001", "GADGET", role_name_hash=12))
    g, g1 = 200100001, ((70001, 1001, (70004,)), (70002, 1002, (70004,)), (70003, 1001, ()))
    g2 = ((70004, 1002, ()), (71001, 2000, ()))
    gl = [tl(t, group_id=g, config_id=c, next_talks=nx) for t, c, nx in (*g1, *g2)]
    sc = {101001: qps(101001, 2045001), 101002: qps(101002, 9999001, (10,))}
    p1 = {
        "n": dlg.npcs((10212, 10), (1001, 11)),
        "q": {10: _q(10, 20)},
        "qb": {10: _qb(10, tids=(100,))},
    }
    p2 = {
        "ac": {2045: dm.RawActivity(2045, 21), 2049: dm.RawActivity(2049, 22)},
        "an": {70: dm.RawAnecdote(70, (700,), 23)},
    }
    p3 = {"hf": {373175: dm.RawHomeWorldFurniture(373175, 24, 25)}, "qs": sc, "t": tks, "gg": gl}
    p4 = {"sb": (tl(100, 700),), "ag": (tl(100, 2045),), "ng": (tl(100, 1001),)}
    raw = _snap("7.3", p1, p2, p3, p4, sg=(tl(200, 101001),), fg=(tl(300, 373175),))
    spec = "10:阿圆/Tubby|11:角色甲/Npc Alpha|12:阿嘟/Chubby|20:任务十/Quest 10|"
    spec += "21:活动二〇四五/Event 2045|22:活动二〇四九/Event 2049|"
    spec += "23:逸闻七十/Anecdote 70|24:花瓶摆设/Vase Furnishing|25:花瓶说明/Vase Desc"
    built = _build(raw, spec, 1007)
    colls = {c.collection_id: c for c in built.collections}
    assert len({c.conv_key for c in built.conversations}) == len(built.conversations)
    exp_c = {100: "anecdote:70", 200: "activity_talk:2045", 300: "homeworld:furniture:373175"}
    for tid, cid in exp_c.items():
        assert [c.collection_id for c in built.conversations if c.talk_id == tid] == [cid]
    fc = colls["homeworld:furniture:373175"]
    assert (fc.sort_order, fc.source_id) == (1_373_175, 373175)
    assert (fc.title_en, fc.desc_en) == ("Vase Furnishing", "Vase Desc")
    assert all(not cid.startswith("homeworld:spirit:") for cid in colls)
    gby = {c.talk_id: c for c in built.conversations if c.collection_id == "talk_type:GADGET"}
    assert set(gby) == {70001, 70002, 70003, 70004, 71001}
    assert (gby[70001].origin_label_en, gby[71001].origin_label_en) == ("Tubby", "Chubby")


def test_phase2_3d_modes_quest_reactive_blossom_npc_other_and_pools() -> None:
    tl, d1, inv = dlg.tlink, {"is_daily": True}, {"invisiable": True}
    ns: list[dlg.NpcSpec] = [(9047, 10), (9500, 11), (1417, 12, d1), (2001, 13)]
    ns += [(3159, 14, {"json_name": "ReadableNPC_Ioroi"} | d1)]
    ns += [(4001, 15, {"json_name": "Npc_Statue"} | d1 | inv)]
    ns += [(4002, 16, {"json_name": "ReadableNPC_Board"} | d1 | inv)]
    ns += [(4003, 17, {"json_name": "ReadableNPC_Note"} | inv)]
    sing = ((904701, 9047), (315901, 3159), (400101, 4001), (400201, 4002), (400301, 4003))
    rows = [(t, "Npc", n, None) for t, n in sing]
    rows += [(950000 + k, "Npc", 9500, None) for k in (1, 2, 3)]
    rows += [(141700 + k, "Npc", 1417, None) for k in (1, 2, 3, 4)]
    rows += [(141705, "Blossom", 1417, "BLOSSOM"), (1417, "NpcOther", 1417, None)]
    rows += [(200100 + k, "Npc", 2001, None) for k in (1, 2, 3)]
    tks = [_t1(t, p, 1000 + i, 1000 + i, str(n), tt) for i, (t, p, n, tt) in enumerate(rows, 1)]
    tks += [_t1(500101, "Gadget", 1018, 1018, "88001", "GADGET", role_type=_G)]
    tks += [_t1(500201, "Gadget", 1019, 1019, "88001", "GADGET", role_type=_G, role_name_hash=41)]
    p200 = "QuestDialogue/WQ/Test_200/Q200"
    nlinks = [tl(t, n) for t, n in (*sing, (950003, 9500), (141703, 1417))]
    nlinks += [tl(950001, 9500, next_talks=(950002, 950003))]
    nlinks += [tl(950002, 9500, begin_conds=(_bc("QUEST_COND_ROLE_COMBAT_OPEN"),))]
    nlinks += [tl(141701, 1417, next_talks=(141702, 141704))]
    nlinks += [tl(141702, 1417, perform_cfg="QuestDialogue/GCG/GCG_Wagner", next_talks=(141703,))]
    nlinks += [tl(141704, 1417, begin_conds=(_st(300, "3"),))]
    nlinks += [tl(200101, 2001, perform_cfg=p200, begin_conds=(_st(10001), _st(300, "3")))]
    nlinks += [tl(200102, 2001, perform_cfg=p200, begin_conds=(_st(300, "3"),))]
    nlinks += [tl(200103, 2001, begin_conds=(_st(100, "3"), _st(300, "3")))]
    hev = (dm.RawHomeWorldEvent(1, "HOME_AVATAR_REWARD_EVENT", 10000047, 501, 904701),)
    gg = (tl(500101, group_id=133000123, config_id=1), tl(500201, group_id=133800456, config_id=2))
    p1 = {
        "n": dlg.npcs(*ns),
        "g": {88001: dm.RawGadget(88001, 40)},
        "fs": {501: dm.RawFurnitureSuite(501, 35)},
    }
    p2 = {
        "q": {100: _q(100, 30), 200: _q(200, 31), 300: _q(300, 32)},
        "qb": {100: _qb(100, (10001,)), 200: _qb(200), 300: _qb(300)},
    }
    p3 = {"hn": {9047: dm.RawHomeWorldNpc(9047, 10000047)}, "he": hev, "t": tks, "ng": nlinks}
    raw = _snap("7.3", p1, p2, p3, bg=(tl(141705, npc_ids=(1005, 1417)),), gg=gg)
    spec = "10:枫原万叶/Kaedehara Kazuha|11:小狼/Wolfy|12:瓦格纳/Wagner|"
    spec += "13:任务专属角色/Quest-Only NPC|14:五百藏/Ioroi|15:七天神像/Statue of The Seven|"
    spec += "16:城门告示牌/Gate Bulletin Board|17:残破笔记/Torn Note|30:任务百/Quest 100|"
    spec += "31:任务二百/Quest 200|32:任务三百/Quest 300|35:樱花庭院/Sakura Courtyard|"
    spec += "40:蒙德机关物件/Mondstadt Gadget|41:至冬石碑/Snezhnaya Stele"
    built = _build(raw, spec, 1020)
    by = {c.talk_id: c for c in built.conversations if c.talk_id is not None}
    colls = {c.collection_id: c for c in built.collections}
    c9 = by[904701]
    assert (c9.collection_id, c9.origin_kind) == ("homeworld:9047", "gift_set")
    assert (c9.origin_label_chs, c9.origin_label_en) == ("樱花庭院", "Sakura Courtyard")
    assert colls["role_combat:9500"].sort_order == 0
    assert not hasattr(by[141701], "next_talk_ids_json")
    r_s = "role_combat:9500=950001,950002,950003|gcg:1417=141702,141703|npc:3159=315901|"
    r_s += "npc:1417=141701,141704,141705,1417|talk_type:FREE=400101,400201,400301|"
    _routes(by, f"{r_s}talk_type:GADGET=500101,500201")
    assert (by[141705].origin_kind, by[1417].origin_kind) == ("blossom", "npc_other")
    assert [b.kind for b in bm.decode_condition_badges(by[141704].conds_json)] == ["quest_complete"]
    ts = (200101, 200102, 200103)
    assert [by[t].collection_id for t in ts] == ["quest:100", "quest:200", "quest:300"]
    assert [by[t].subquest_id for t in ts] == [10001, None, None]
    assert [by[t].origin_kind for t in ts] == ["quest_optional", "quest_optional", "quest_followup"]
    lbl_s = "400101:Statue of The Seven|400201:Gate Bulletin Board|400301:Torn Note|"
    lbls = {
        int(k): v for k, v in _kv(f"{lbl_s}500101:Mondstadt Gadget|500201:Snezhnaya Stele").items()
    }
    assert {t: by[t].origin_label_en for t in lbls} == lbls
    assert all(not cid.startswith("interactable:") for cid in colls)
    assert "talk_type:BLOSSOM" not in colls and "talk_type:SCENERY" not in colls


def test_phase2_3e_condition_badges_and_group_ordering() -> None:
    tl, b = dlg.tlink, bm.StoredConditionBadge
    fg, dt = "QUEST_COND_AVATAR_FETTER_GT", "QUEST_COND_IS_DAYTIME"
    c100 = [_bc(fg, "10000047", "3"), _bc(fg, "10000047", "6")]
    c100 += [_bc("QUEST_COND_AVATAR_FETTER_EQ", "10000047", "5"), _bc(dt, "1"), _bc(dt, "0")]
    c100 += [
        _st(10, "3"),
        _st(20),
        _st(30, "3"),
        _bc("QUEST_COND_PLAYER_CURRENT_AVATAR", "10000047"),
    ]
    c100 += [_bc("QUEST_COND_PLAYER_TEAM_CONTAINS_AVATAR", "0", "2201")]
    c100 += [_bc("QUEST_COND_QUEST_GLOBAL_VAR_EQUAL", "1", "2")]
    tks = [_t1(100 + i, "Npc", 1001 + i, 1001 + i) for i in range(4)]
    tks.append(_t1(1001, "NpcOther", 1005, 1005))
    nlinks = [tl(100, 1001, next_talks=(102,), begin_conds=tuple(c100)), tl(101, 1001)]
    nlinks += [tl(102, 1001, next_talks=(100,))]
    nlinks += [tl(103, 1001, begin_cond_comb="LOGIC_NOT", begin_conds=(_st(10, "3"),))]
    p1 = {
        "n": dlg.npcs((1001, 10, {"is_daily": True})),
        "av": {10000047: dm.RawAvatar(10000047, 11)},
    }
    p2 = {"q": {10: _q(10, 20), 20: _q(20, 21), 30: _q(30)}, "t": tks, "ng": nlinks}
    raw = _snap("7.3", p1, p2)
    spec = "10:测试NPC/Test NPC|11:枫原万叶/Kaedehara Kazuha|"
    spec += "20:前置任务/Prereq Quest|21:进行任务/Active Quest"
    built = _build(raw, spec, 1006)
    nc = [c for c in built.conversations if c.collection_id == "npc:1001"]
    assert [c.talk_id for c in nc] == [101, 103, 100, 102, 1001]
    by = {c.talk_id: c for c in nc}
    got = bm.decode_condition_badges(by[100].conds_json)
    assert len(got) == 9 and by[103].conds_json == ""
    assert got[:2] == (b(kind="quest_complete", quest_id=10), b(kind="quest_active", quest_id=20))
    assert got[2:5] == tuple(b(kind="fetter_level", level=lv) for lv in (4, 5, 7))
    assert got[5] == b(kind="active_avatar")
    assert got[6] == b(kind="active_avatar", label_chs="枫原万叶", label_en="Kaedehara Kazuha")
    assert got[7:] == (b(kind="time_day"), b(kind="time_night"))
    gci = ordering.GroupConversationInput
    in_g = [gci("c_other", 1, origin_kind="npc_other"), gci("c_root", 10, next_talk_ids=(30,))]
    in_g += [gci("c_mid", 20), gci("c_child", 30)]
    in_g += [gci("c_gift", 2, origin_kind="gift_set"), gci("c_blos", 3, origin_kind="blossom")]
    ord_g = ordering.order_group_conversations(in_g)
    assert ord_g == ["c_root", "c_child", "c_mid", "c_gift", "c_blos", "c_other"]


def test_phase2_sqlite_writer_cross_channel_metadata_and_redacted_speakers(tmp_path: Path) -> None:
    tl, sp = dlg.tlink, "7.3–7.3.50"
    r1 = ((1, "1001", "CHS", "测试台词一"), (2, "1001", "EN", "Test line one"))
    rows = (*r1, (3, "1002", "CHS", "测试台词二"), (4, "1002", "EN", "Test line two"))
    dts = [fx.dt(d, tx, lo, ver=fx.V73, beta=True) for d, _, lo, tx in rows]
    trs = [fx.tr(d, k, lo, ver=fx.V73, spans="7.3", sa=sp, beta=True) for d, k, lo, _ in rows]
    s_tm = "10:瓦格纳/Wagner|15:派蒙/Paimon|20:活动/Event|"
    tm_c, tm_e = _tm(f"{s_tm}1001:测试台词一/Test line one|1002:测试台词二/Test line two")
    npcs = dlg.npcs((1417, 10, {"is_daily": True}), (1005, 15))
    base = (_t1(100, "Npc", 10001, 1001, "1417"), _t1(101, "Npc", 10101, 1002, "1417"))
    rng = (tl(100, 1417, begin_conds=(_bc("QUEST_COND_IS_DAYTIME", "1"),)), tl(101, 1417))
    rel_raw = _snap("7.3", n=npcs, t=base, ng=rng)
    bt = (*base, _t1(536501, "Activity", 5365011, 999999, "1005", "ACTIVITY"))
    bng = (tl(100, 1417, begin_conds=(_bc("QUEST_COND_IS_DAYTIME", "0"),)), tl(101, 1417))
    bp = {"n": npcs, "ac": {5365: dm.RawActivity(5365, 20)}, "t": bt, "ng": bng}
    beta_raw = _snap("7.3.50", bp, ag=(tl(536501, 5365, npc_ids=(1417,)),))
    dc, de = {"1001": 1, "1002": 3}, {"1001": 2, "1002": 4}
    rel_b = asm.build_dialogue_snapshot(rel_raw, dc, de, None, None, tm_c, tm_e)
    pv = _prov({536501}, {5365011})
    beta_b = asm.build_dialogue_snapshot(
        beta_raw, dc, de, None, None, tm_c, tm_e, beta_provenance=pv
    )
    out = fx.quick_bundle(
        tmp_path / "p2_sql", ["7.3", "7.3.50"], dts, trs, dlg={"REL": rel_b, "BETA": beta_b}
    )
    with closing(sqlite3.connect(out / bm.SQLITE_FILENAME)) as conn:
        q1 = "SELECT in_rel, in_beta, conds_json FROM conversations "
        r100 = conn.execute(f"{q1}WHERE talk_id = 100 ORDER BY in_rel DESC").fetchall()
        assert len(r100) == 2 and (r100[0][:2], r100[1][:2]) == ((1, 0), (0, 1))
        ks = [bm.decode_condition_badges(r[2])[0].kind for r in r100]
        assert ks == ["time_day", "time_night"]
        q101 = "SELECT in_rel, in_beta FROM conversations WHERE talk_id = 101"
        assert conn.execute(q101).fetchall() == [(1, 1)]
        q2 = "SELECT talk_id, has_unredacted_speakers, metadata_speakers_chs_json, "
        q2 += "metadata_speakers_en_json FROM redacted_talks WHERE collection_id = ?"
        assert conn.execute(q2, ("activity_talk:5365",)).fetchall() == [
            (536501, 0, '["瓦格纳"]', '["Wagner"]')
        ]


def test_phase2b_activity_daily_npc_and_gadget_signal_routing() -> None:
    tl, d1 = dlg.tlink, {"is_daily": True}
    ns: list[dlg.NpcSpec] = [(30930, 10, d1 | {"is_activity_daily_npc": True}), (1417, 11, d1)]
    npcs = dlg.npcs(*ns, (4001, 12, d1 | {"invisiable": True}))
    n_sp = [(4023150 + k, 30930) for k in (1, 2, 3, 4)]
    n_sp += [(141710 + k, 1417) for k in (1, 2, 3)] + [(400110 + k, 4001) for k in (1, 2, 3)]
    g_sp = (*((600100 + k, "GADGET") for k in (1, 2, 3, 4)), (6863205, "OTHER"))
    nt = [_t1(t, "Npc", 1000 + i, 1000 + i, str(n)) for i, (t, n) in enumerate(n_sp, 1)]
    gt = [
        _t1(t, "Gadget", 1010 + i, 1010 + i, "7001", tt, role_type=_G)
        for i, (t, tt) in enumerate(g_sp, 1)
    ]
    nlinks = [tl(4023151, 30930, perform_cfg="QuestDialogue/EQ/V6.4Bubble_40231/Q4023151")]
    nlinks += [tl(4023152, 30930, begin_conds=(_bc(_ACT_C, "2046"),))]
    nlinks += [tl(4023153, 30930, begin_conds=(_st(4023101),))]
    nlinks += [tl(4023154, 30930, begin_conds=(_st(40232, "3"),))]
    nlinks += [tl(141711, 1417, perform_cfg="QuestDialogue/EQ/Ev_40231/Q141711")]
    nlinks += [tl(141712, 1417, perform_cfg="QuestDialogue/IQ/Daily_40233/Q141712")]
    nlinks += [
        tl(141713, 1417),
        tl(400113, 4001),
        tl(400111, 4001, begin_conds=(_bc(_ACT_C, "2046"),)),
    ]
    nlinks += [tl(400112, 4001, begin_conds=(_st(4023201),))]
    gid, p_wq = 133000100, "QuestDialogue/WQ/Test_40232/Q600102"
    glinks = [tl(600101, group_id=gid, config_id=1, begin_conds=(_bc(_ACT_C, "2046"),))]
    glinks += [
        tl(600102, group_id=gid, config_id=2, perform_cfg=p_wq),
        tl(600104, group_id=gid, config_id=4),
    ]
    glinks += [tl(600103, group_id=gid, config_id=3, begin_conds=(_st(4023201),))]
    qbs = {40231: _qb(40231, (4023101,)), 40232: _qb(40232, (4023201,)), 40233: _qb(40233)}
    qs = {40231: _q(40231, 20, "EQ", 2046), 40232: _q(40232, 21), 40233: _q(40233, 22, "IQ")}
    p1 = {
        "n": npcs,
        "g": {7001: dm.RawGadget(7001, 13)},
        "q": qs,
        "ac": {2046: dm.RawActivity(2046, 25)},
    }
    raw = _snap("7.3", p1, qb=qbs, t=(*nt, *gt), ng=nlinks, gg=glinks)
    spec = "10:雷泽/Razor|11:瓦格纳/Wagner|12:告示牌/Bulletin Board|13:机关物件/Mechanism|"
    spec += (
        "20:活动任务/Event Quest|21:世界任务/World Quest|22:委托任务/Commission|25:风花节/Windblume"
    )
    built = _build(raw, spec, 1016)
    by = {c.talk_id: c for c in built.conversations if c.talk_id is not None}
    cids = {c.collection_id for c in built.collections}
    assert "npc:30930" not in cids and "talk_type:OTHER" not in cids
    r_s = "activity_talk:2046=4023151,4023152,4023153,141711,400111,600101|"
    r_s += "quest:40232=4023154,600102|quest:40233=141712|npc:1417=141713|"
    _routes(by, f"{r_s}talk_type:FREE=400113|talk_type:GADGET=600104,6863205")
    assert (by[4023154].origin_kind, by[141712].origin_kind) == ("quest_optional", "quest_optional")
    assert (by[400112].collection_id, by[400112].subquest_id) == ("quest:40232", 4023201)
    assert (by[600103].collection_id, by[600103].subquest_id) == ("quest:40232", 4023201)
    assert (
        by[400113].origin_label_en == "Bulletin Board" and by[600104].origin_label_en == "Mechanism"
    )


def test_phase2b_cutscene_recovery_and_subset_dedup() -> None:
    t1s = [(300001, "Quest", 30000101, 1001), (402201, "Quest", 40220101, 1002)]
    t1s += [(801210, "Cutscene", 80121001, 1005), (801299, "Cutscene", 80120101, 1003)]
    t1s += [(40220201, "Cutscene", 4022020101, 1006), (30000801, "Cutscene", 3000080101, 1007)]
    t1s += [(80210901, "Cutscene", 8021090101, 1008)]
    tks = [_t1(t, p, n, c, "101") for t, p, n, c in t1s]
    tks += [_t(801201, "Quest/801201.json", [_n(80120101, 1003, "101"), _n(80120102, 1004, "101")])]
    tks += [
        _t(402299, "Cutscene/402299.json", [_n(40220101, 1002, "101"), _n(40229901, 1009, "101")])
    ]
    qb1 = {3000: _qb(3000, (300008,), (300001,)), 4022: _qb(4022, (40220201,), (402201,))}
    qbins = qb1 | {8012: _qb(8012, (801201,), (801201,)), 8021: _qb(8021, (802109,))}
    qs = {3000: _q(3000, 20, "AQ"), 4022: _q(4022, 21, "LQ")}
    qs |= {8012: _q(8012, 22), 8021: _q(8021, 23)}
    raw = _snap("7.3", n=dlg.npcs((101, 10)), q=qs, qb=qbins, cq={8012: _cx(8012, 80121001)}, t=tks)
    spec = "10:角色/Speaker|20:主线三千/Quest 3000|21:传说四零二二/Quest 4022|"
    built = _build(raw, f"{spec}22:世界八零一二/Quest 8012|23:世界八零二一/Quest 8021", 1010)
    by = {c.talk_id: c for c in built.conversations if c.talk_id is not None}
    assert "talk_type:OTHER" not in {c.collection_id for c in built.collections}
    assert 801299 not in by and by[801210].collection_id == "quest:8012"
    assert by[402299].collection_id == "quest:4022"
    ts = (40220201, 30000801, 80210901)
    assert [by[t].collection_id for t in ts] == ["quest:4022", "quest:3000", "quest:8021"]
    assert [by[t].subquest_id for t in ts] == [40220201, 300008, 802109]


def test_phase2b_free_group_recovery_subset_dedup_and_beta_parity() -> None:
    tl, fg = dlg.tlink, "FreeGroup"
    t1s: list[tuple[int, str, int, int, str, _SO]] = [
        (1910401, "Quest", 191040101, 1001, "1005", None),
        (1910402, "Quest", 191040201, 1002, "1005", None),
    ]
    t1s += [
        (703399, fg, 70330101, 1003, "1005", "FREE"),
        (536599, fg, 53659901, 1006, "1005", "FREE"),
    ]
    t1s += [
        (6713501, fg, 671350101, 1007, "7135", "FREE"),
        (201291, fg, 20120101, 1008, "1005", "FREE"),
    ]
    t1s += [
        (99, fg, 70330101, 1003, "1005", "FREE"),
        (703398, fg, 70330199, 999901, "1005", "FREE"),
    ]
    t1s.append((70330101, "Cutscene", 7033010199, 999902, "1005", None))
    n12 = [_n(191040101, 1001, "1005"), _n(191040201, 1002, "1005")]
    n60 = [_n(6000101, 1004, "1005", (6000102,)), _n(6000102, 1005, "1005")]
    tks = [_t1(t, p, n, c, r, tt) for t, p, n, c, r, tt in t1s]
    tks += [
        _t(1910412, "FreeGroup/1910412.json", n12, "FREE"),
        _t(60005, "FreeGroup/60005.json", n60, "FREE"),
    ]
    qb1 = {600: _qb(600, (60001,), (60005,)), 7033: _qb(7033, (703301,))}
    qbins = qb1 | {19104: _qb(19104, (1910401,), (1910401, 1910402)), 2012: _qb(2012, (201201,))}
    te1 = tl(201291, 2012, load_type="TALK_NORMAL_QUEST", npc_ids=(7135,))
    te = (te1, tl(703398, 5365, load_type="TALK_ACTIVITY", npc_ids=(7135,)))
    qs = {600: _q(600, 20), 7033: _q(7033, 21), 19104: _q(19104, 22, "LQ"), 2012: _q(2012, 23)}
    p1 = {"n": dlg.npcs((7135, 10, {"is_daily": True}), (1005, 11)), "q": qs, "qb": qbins}
    p2 = {"ac": {5365: dm.RawActivity(5365, 25)}, "cq": {7033: _cx(7033, 70330101)}, "t": tks}
    raw = _snap(
        "7.3.50", p1, p2, ag=(tl(536599, 5365, npc_ids=(7135,)),), ng=(tl(6713501, 7135),), te=te
    )
    spec = "10:常驻角色/Daily NPC|11:派蒙/Paimon|20:任务六百/Quest 600|21:任务七零三三/Quest 7033|"
    spec += "22:任务一九一零四/Quest 19104|23:任务二零一二/Quest 2012|25:风花节/Windblume"
    prov = _prov({703398, 70330101}, {70330199, 7033010199})
    built = _build(raw, spec, 1009, prov=prov)
    by = {c.talk_id: c for c in built.conversations if c.talk_id is not None}
    rt = {r.talk_id: r for r in built.redacted_talks if r.talk_id is not None}
    assert "talk_type:OTHER" not in {c.collection_id for c in built.collections}
    assert 1910412 not in by and (by[703399].collection_id, by[703399].subquest_id) == (
        "quest:7033",
        703301,
    )
    assert (by[60005].collection_id, by[60005].subquest_id) == ("quest:600", 60001)
    assert by[60005].has_dialog_chains is True
    got_c = [by[t].collection_id for t in (536599, 6713501, 99)]
    assert got_c == ["activity_talk:5365", "npc:7135", "talk_type:NARRATOR"]
    assert (by[201291].collection_id, by[201291].subquest_id) == ("quest:2012", 201201)
    assert (rt[703398].collection_id, rt[703398].subquest_id) == ("quest:7033", 703301)
    assert (rt[703398].metadata_speakers_chs_json, rt[703398].metadata_speakers_en_json) == ("", "")
    assert (rt[70330101].collection_id, rt[70330101].subquest_id) == ("quest:7033", 703301)
