from __future__ import annotations

from collections.abc import Mapping, Sequence

import msgspec

from homodgcat.core.types import TALK_ROLE_PLAYER
from homodgcat.dialogue import models as dm
from homodgcat.dialogue import ordering as do

from . import _dlg_fixtures as dlg

type _IO = int | None
type _SO = str | None
type _IT = tuple[int, ...]
type _BL = list[bool] | None
type _LI = list[int] | None
type _ST = Mapping[int, Sequence[int]] | None
type _BCs = Sequence[dm.RawBeginCond]
type _QLs = tuple[dm.RawQuestTalkLink, ...]

_FS, _HD, _P = do.TALK_SHOW_FORCE_SELECT, do.QUEST_SHOW_HIDDEN, TALK_ROLE_PLAYER
_AND, _OR, _ATT = "LOGIC_AND", "LOGIC_OR", do.attribute_and_order_quest_conversations
_CT, _BC = do.QUEST_CONTENT_COMPLETE_TALK, dlg.bc


def _nd(nid: int, nxt: _IT = (), rt: str = "TALK_ROLE_NPC", **kw: object) -> dlg.RN:
    return dlg.node(nid, None, nxt, role_type=rt, role_id=None, **kw)


def _g(spec: str) -> list[dlg.RN]:
    pts = (tok.partition(":") for tok in spec.split())
    return dlg.graph({int(k): tuple(int(x) for x in v.split(",") if x) for k, _, v in pts})


def _sq(
    s: int, o: int, ft: int | Sequence[int] = (), d: _IO = None, sh: _SO = None
) -> dm.RawSubquest:
    fts = (ft,) if isinstance(ft, int) else tuple(ft)
    return dm.RawSubquest(s, o, d, None, sh, tuple(dm.RawFinishCond(_CT, (t, 0)) for t in fts))


def _ql(tid: int, comb: _SO, *cs: dm.RawBeginCond, nxt: _IT = ()) -> dm.RawQuestTalkLink:
    return dlg.qlink(tid, next_talks=nxt, begin_cond_comb=comb, begin_conds=cs)


def _ci(
    k: str, t: int, nx: _IT = (), cb: _SO = None, cs: _BCs = (), ls: _QLs = (), **kw: object
) -> do.QuestConversationInput:
    ql = ls or ((_ql(t, cb, *cs, nxt=nx),) if (nx or cb or cs) else ())
    return msgspec.convert(
        {"conv_key": k, "talk_id": t, "quest_links": ql} | kw, do.QuestConversationInput
    )


def test_order_dialog_nodes_and_preferred_order() -> None:
    def _ok(
        ns: list[dlg.RN], ne: set[int], init: _IO, exp: list[int], pref: _IT = (), ch: _BL = None
    ) -> list[do.OrderedDialogLine]:
        got = do.order_dialog_nodes(ns, ne, init_dialog_id=init, preferred_order=pref)
        assert [x.node.id for x in got] == exp and [x.seq_idx for x in got] == list(range(len(exp)))
        assert ch is None or [x.is_choice for x in got] == ch
        return got

    r0 = _ok(_g("1:1,10 10:11 11:1,2 2:12 12:13 13:12"), {1, 2}, 1, [1, 2])
    assert [x.next_dialog_ids for x in r0] == [(2,), ()]
    assert [do.encode_dialog_id_list(x.next_dialog_ids) for x in r0] == ["[2]", ""]
    ec = [_nd(100, (102,)), _nd(102, (103,), show_type=_FS), *_g("103:200 200:201 201: 50:")]
    _ok(ec, {50, 200, 201}, 100, [200, 201, 50], ch=[True, False, False])
    _ok(_g("1:2,3 2:4 4:5 3:6 6:5 5:7 7:"), set(range(1, 8)), 1, [1, 2, 4, 3, 6, 5, 7])
    _ok(_g("10:11 11:12 12:10 20:21 21:20"), {10, 11, 12, 20, 21}, 10, [10, 11, 12, 20, 21])
    gch = [_nd(1, (2, 3)), _nd(2, (4,), _P), _nd(3, (4,)), _nd(4, (5,), _P)]
    gch += [_nd(5, (6,), option_icon="UI_Icon_Intee_Talk"), _nd(6, (), show_type=_FS)]
    _ok(gch, set(range(1, 7)), 1, list(range(1, 7)), ch=[False, True, False, False, True, True])
    ia, sia = _g("101:102 102: 201:202 202: 301:"), {101, 102, 201, 202, 301}
    _ok(ia, sia, 201, [101, 102, 201, 202, 301])
    _ok(ia, sia, 101, [201, 202, 101, 102, 301], (201, 202, 101, 102))
    _ok(_g("10:11 11: 90:20 20:"), {10, 11, 20}, 10, [20, 10, 11], (90, 10))
    _ok(_g("10:11 11:10 20:21 21:20"), {10, 11, 20, 21}, 21, [10, 11, 21, 20])
    rc = _g("30:20 20:30 10:20")
    _ok(rc, {10, 20, 30}, None, [10, 20, 30])
    _ok(rc, {10, 20, 30}, 10, [10, 20, 30], (30,))
    _ok(_g("1:3,2 2:4 3:4 4:"), {2, 3, 4}, 1, [3, 2, 4], (1,))


def test_dialog_and_reminder_component_splitting() -> None:
    cs = do.partition_dialog_components(_g("10:99 99:20 20: 5:6 6: 70:71 71:"), {5, 6, 10, 20})
    got_c = [([n.id for n in c], sorted(e)) for c, e in cs]
    assert got_c == [([5, 6], [5, 6]), ([10, 20, 99], [10, 20])]
    ga = [*_g("10:99 99:20 20: 5:6,7 8: 30:31 31:30"), _nd(6, (8,), _P), _nd(7, (8,), _P)]
    gc = do.split_global_dialog_components(ga, {5, 6, 7, 8, 10, 20, 30, 31})
    assert [[x.node.id for x in c] for c in gc] == [[5, 6, 7, 8], [10, 20], [30, 31]]
    assert gc[1][0].next_dialog_ids == (20,)
    assert [x.is_choice for x in gc[0]] == [False, True, True, False]
    re = {1: 99, 99: 3, 2: 3, 3: 9999, 10: 10, 20: 21, 21: 20}
    rms = [dm.RawReminder(k, v) for k, v in re.items()]
    rc = do.split_reminder_components(rms, {1, 2, 3, 10, 20, 21})
    assert [[x.reminder.id for x in c] for c in rc] == [[1, 2, 3], [10], [20, 21]]
    assert (rc[0][0].next_reminder_ids, rc[0][2].next_reminder_ids) == ((3,), ())
    assert rc[1][0].next_reminder_ids == ()


def test_evaluate_begin_cond_modes_and_filtering() -> None:
    ev = do.evaluate_begin_cond_required_subquests
    raw = "NONE=12:12;LOGIC_NONE=12:12;LOGIC_AND=123:123;LOGIC_NOT=1:;LOGIC_OR=12:|11:1;"
    raw += "LOGIC_A_AND_ETCOR=123:1|122:12|1:1;LOGIC_A_AND_B_AND_ETCOR=1234:12|1233:123|12:12;"
    raw += "LOGIC_A_AND_B_OR_ETCAND=1223:2|1234:|12:12;LOGIC_A_OR_ETCAND=112:1|123:|1:1;"
    raw += "LOGIC_A_OR_B_OR_ETCAND=1112:1|1212:|11:1;LOGIC_FUTURE_UNKNOWN=12:|11:1"
    for row in raw.split(";"):
        m, sp = row.split("=")
        for s, e in (p.split(":") for p in sp.split("|")):
            got = ev([_BC(100 + int(c)) for c in s], None if m == "NONE" else m)
            assert got == frozenset(100 + int(c) for c in e)
    o = "QUEST_COND_OTHER"
    cs = [_BC(101, "3"), _BC(102, "2"), _BC(999, "3"), _BC("bad", "3"), _BC(101, "3", o)]
    assert ev(cs, _AND, target_state="3", valid_sub_ids={101, 102}) == frozenset({101})


def test_attribute_cascade_cycles_aliases_and_tiers() -> None:
    gv, et = "QUEST_COND_QUEST_GLOBAL_VAR_EQUAL", "LOGIC_A_AND_ETCOR"
    cs = [_ci("c_fin", 10, (11,)), _ci("c_coop", 20, coop_sub_id=1002), _ci("c_hop1", 11, (12,))]
    cs += [_ci("c_s2", 30, (), _AND, (_BC(1001),)), _ci("c_hop2", 12)]
    cs += [_ci("c_s3", 40, (), _AND, (_BC(1001, "3"),))]
    cs.append(_ci("c_unattached", 1, (), "LOGIC_NOT", (_BC(1001),)))
    att = _ATT([_sq(1001, 1, 10), _sq(1002, 2)], cs)
    got = {x.conv_key: (x.subquest_id, x.is_post_subquest) for x in att}
    e0 = dict.fromkeys(("c_fin", "c_s2", "c_hop1", "c_hop2"), (1001, False))
    e1 = {"c_s3": (1001, True), "c_coop": (1002, False), "c_unattached": (None, False)}
    assert got == e0 | e1
    p = [x.conv_key for x in att].index
    assert p("c_s2") < p("c_fin") < p("c_hop1") < p("c_hop2") and p("c_fin") < p("c_s3")
    assert att[-1].conv_key == "c_unattached"
    c_in = [_ci("a", 1, (2, 3)), _ci("b", 2, (1, 3)), _ci("conflict", 3)]
    cyc = _ATT([_sq(1001, 1, 1), _sq(1002, 2, 2)], c_in)
    assert [x.conv_key for x in cyc] == ["a", "b", "conflict"] and cyc[2].subquest_id is None
    q_in = [_ci("c_first", 10, (20,)), _ci("c_second", 5, alias_talk_ids=(20,))]
    qa = [(x.conv_key, x.subquest_id) for x in _ATT([_sq(1001, 1, 10, 1)], q_in)]
    assert qa == [("c_first", 1001), ("c_second", 1001)]
    gci = do.GroupConversationInput
    gs = [gci("g_b", 10, alias_talk_ids=(30,)), gci("g_a", 20, next_talk_ids=(30,))]
    assert do.order_group_conversations(gs) == ["g_a", "g_b"]

    s1 = [_sq(7308418, 1, (7308401, 7308402), 101, _HD), _sq(7308402, 3, (7308401, 7308402), 102)]
    s1.append(_sq(7308417, 20, 7308417, 103))
    c1 = [_ci("t_end", 7308417, (), None, (_BC(7308417),)), _ci("t_idle", 7308403)]
    c1 += [_ci("t_open_a", 7308401, (), et, (_BC(73026, "0", gv), _BC(7308402), _BC(7308418)))]
    c1 += [_ci("t_open_b", 7308402, (), et, (_BC(73026, "1", gv), _BC(7308402), _BC(7308418)))]
    r1 = [(x.conv_key, x.subquest_id) for x in _ATT(s1, c1)]
    e_r1 = [("t_open_a", 7308402), ("t_open_b", 7308402), ("t_end", 7308417), ("t_idle", None)]
    assert r1 == e_r1
    ts = [_sq(101, 1, 10, 1, _HD), _sq(102, 2, 10), _sq(103, 3, 10, 2), _sq(201, 1, 20, 3, _HD)]
    ts.append(_sq(202, 5, 20))
    hd = {101: True, 102: False, 103: True, 201: True, 202: False}
    tg = _ATT(ts, [_ci("c_vis_desc", 10), _ci("c_vis_empty", 20)], subquest_has_desc=hd)
    assert {x.conv_key: x.subquest_id for x in tg} == {"c_vis_desc": 103, "c_vis_empty": 202}
    bs = [_sq(1001, 2, d=1), _sq(1002, 5, d=2, sh=_HD), _sq(1003, 10, d=3), _sq(1004, 14, d=4)]
    bs += [_sq(1005, 25, d=5, sh=_HD), _sq(1006, 25, d=6)]
    bcs = [_ci("or_unfin", 10, (), _OR, (_BC(1002), _BC(1003), _BC(1004)))]
    bcs += [_ci("or_fin", 20, (), _OR, (_BC(1003, "3"), _BC(1004, "3")))]
    bcs += [_ci("and_fin_hidden_latest", 30, (), _AND, (_BC(1001, "3"), _BC(1005, "3")))]
    bcs += [_ci("and_fin_same_order_tie", 40, (), _AND, (_BC(1005, "3"), _BC(1006, "3")))]
    bm_ = {x.conv_key: (x.subquest_id, x.is_post_subquest) for x in _ATT(bs, bcs)}
    assert bm_["or_unfin"] == (1003, False) and bm_["or_fin"] == (1003, True)
    assert bm_["and_fin_hidden_latest"] == (1005, True)
    assert bm_["and_fin_same_order_tie"] == (1006, True)


def test_attribute_multi_completer_disjunction_and_codex_fallback() -> None:
    m_sp = (("c_fin_a", 10), ("c_fin_b", 11), ("c_pre", 99))
    mc = [_ci("c_post", 1, (), _AND, (_BC(1001, "3"),))]
    mc += [_ci(k, t, (), _AND, (_BC(1001),)) for k, t in m_sp]
    a1 = _ATT([_sq(1001, 1, (10, 11), 1)], mc)
    assert [x.conv_key for x in a1] == ["c_pre", "c_fin_a", "c_fin_b", "c_post"]
    assert [x.is_post_subquest for x in a1] == [False, False, False, True]
    a2 = _ATT([_sq(1001, 1, d=1)], mc, finish_cond_conv_map={1001: ["c_fin_a", "c_fin_b"]})
    assert [x.conv_key for x in a2] == ["c_pre", "c_fin_a", "c_fin_b", "c_post"]

    xs = [msgspec.structs.replace(_sq(2007, 7, (10, 11)), step_desc_hash=70)]
    xs += [_sq(2008, 8, (10, 11, 12), 80), _sq(2008, 99, 99, 81), _sq(2013, 13, 13, 130)]
    xs.append(_sq(2005, 5, (14, 13), 50, _HD))
    xc = [_ci("c_post5", 1, (), _AND, (_BC(2005, "3"),)), _ci("c_pre8", 90, (), _AND, (_BC(2008),))]
    xc += [_ci(f"c_{t}", t) for t in (14, 10, 11, 12, 13)] + [_ci("c_dup_ignored", 99)]
    xa = _ATT(xs, xc)
    xp, xm = [x.conv_key for x in xa].index, {x.conv_key: x.subquest_id for x in xa}
    assert xp("c_14") < xp("c_post5") < xp("c_10") < xp("c_pre8") < xp("c_12") < xp("c_13")
    assert xm["c_10"] == 2007 and xm["c_13"] == 2013 and xm["c_dup_ignored"] is None

    dl = _ql(40, _OR, _BC(1001, "3"), _BC(1002, "3"))
    lm = (_ql(40, _AND, _BC(1010, "3")), dl)
    lt = (_ql(41, _AND, _BC(1001, "3")), _ql(41, _AND, _BC(1010, "3")))
    dc = [_ci(f"c_{t}", t) for t in (10, 20, 30)]
    dc += [_ci("c_mixed", 40, ls=lm), _ci("c_two_and", 41, ls=lt)]
    da = _ATT([_sq(1001, 1, 10, 1), _sq(1002, 2, 20, 2), _sq(1010, 10, 30, 3)], dc)
    dm_ = {x.conv_key: (x.subquest_id, x.is_post_subquest) for x in da}
    dp = [x.conv_key for x in da].index
    assert dm_["c_mixed"] == (1001, True) and dm_["c_two_and"] == (1001, True)
    assert dp("c_10") < dp("c_mixed") < dp("c_20") and dp("c_10") < dp("c_two_and") < dp("c_20")

    cc = [_ci("c_opt", 20, (), _AND, (_BC(1001),), codex_order=(0, 5))]
    c_sp = (("c_fin", 10, (0, 0)), ("c_codex_b", 30, (1, 2)), ("c_codex_a", 40, (1, 1)))
    cc += [_ci(k, t, codex_sub_id=1002, codex_order=o) for k, t, o in c_sp]
    ca = [(x.conv_key, x.subquest_id) for x in _ATT([_sq(1001, 1, 10, 1), _sq(1002, 2, d=2)], cc)]
    assert ca == [("c_opt", 1001), ("c_fin", 1002), ("c_codex_a", 1002), ("c_codex_b", 1002)]


def test_order_chapter_quests() -> None:
    e1, s1 = [351, 355, 354, 360, 306, 307], {351: (355,), 354: (355,), 355: (354,)}
    e3, s3 = [7001, 7003, 7002, 7009], {7001: (7002, 7003), 7002: (7009,), 7003: (7009,)}
    m4, s4 = [101, 102, 103, 104], {101: (102,), 102: (103,), 103: (101, 104)}
    c5, s5 = [351, 352, 353, 358], {351: (352,), 352: (999,), 999: (353,)}
    e2 = [4001, 4004, 4002, 4003, 4005]
    s2 = {4001: (4004,), 4004: (4002,), 4002: (4003,), 4003: (4005,)}
    cases: tuple[tuple[int, _IO, _IO, list[int], list[int], _LI, _ST], ...] = (
        (1, 30101, 10105, [101, 201, 301, 401], [301, 201, 401, 101], None, None),
        (1, 20101, 20109, [301, 101, 201], [101, 201, 301], None, None),
        (1, 30101, 99901, [101, 201, 301], [301, 101, 201], None, None),
        (1, None, 10101, [101, 201, 301], [201, 301, 101], None, None),
        (1, None, None, [301, 101, 201, 101], [101, 201, 301], None, None),
        (1, 10101, 10101, [101, 101], [101], None, None),
        (1001, 35101, 31101, [306, 307, 351, 354, 355, 360], e1, e1, s1),
        (10079, 400101, 400501, [4001, 4002, 4003, 4004, 4005], e2, None, s2),
        (10246, 700101, 700901, [7001, 7002, 7003, 7009], e3, e3, s3),
        (99, 10101, 10401, m4, m4, None, s4),
        (1001, 35101, 35801, [*c5, 999], [351, 352, 999, 353, 358], c5, s5),
    )
    for c, b, e, m, exp, cx, st in cases:
        co = {q: i for i, q in enumerate(cx, 1)} if cx else None
        got = do.order_chapter_quests(dm.RawChapter(c, b, e), m, codex_order=co, suggest_track=st)
        assert got == exp
