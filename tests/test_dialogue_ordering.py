from __future__ import annotations

from collections.abc import Mapping, Sequence

import msgspec
import pytest

from homodgcat.core.types import TALK_ROLE_PLAYER
from homodgcat.dialogue import models as dm
from homodgcat.dialogue import ordering as do

_FORCE_SELECT = do.TALK_SHOW_FORCE_SELECT


def _dialog_node(
    node_id: int,
    next_ids: tuple[int, ...] = (),
    role_type: str = "TALK_ROLE_NPC",
    **extra: object,
) -> dm.RawDialogNode:
    return msgspec.convert(
        {"id": node_id, "next_dialogs": next_ids, "talk_role_type": role_type, **extra},
        dm.RawDialogNode,
    )


def _graph(edges: Mapping[int, tuple[int, ...]]) -> list[dm.RawDialogNode]:
    return [_dialog_node(node_id, next_ids) for node_id, next_ids in edges.items()]


def _begin_cond(
    sub_id: int | str, state: str = "2", cond_type: str = do.QUEST_COND_STATE_EQUAL
) -> dm.RawBeginCond:
    return dm.RawBeginCond(type=cond_type, param=(str(sub_id), state))


def _subquest(
    sub_id: int,
    order: int,
    finish_talk_id: int | Sequence[int] | None = None,
    *,
    desc_hash: int | None = None,
    step_desc_hash: int | None = None,
    show_type: str | None = None,
) -> dm.RawSubquest:
    talk_ids = (
        (finish_talk_id,)
        if isinstance(finish_talk_id, int)
        else tuple(finish_talk_id)
        if finish_talk_id
        else ()
    )
    finish_conds = tuple(
        dm.RawFinishCond(type=do.QUEST_CONTENT_COMPLETE_TALK, param=(talk_id, 0))
        for talk_id in talk_ids
    )
    return dm.RawSubquest(
        sub_id=sub_id,
        order=order,
        desc_hash=desc_hash,
        step_desc_hash=step_desc_hash,
        show_type=show_type,
        finish_conds=finish_conds,
    )


def _conv_input(
    conv_key: str,
    talk_id: int,
    next_talks: tuple[int, ...] = (),
    coop_sub_id: int | None = None,
    **extra: object,
) -> do.QuestConversationInput:
    links = (
        msgspec.convert(
            {"talk_id": talk_id, "next_talks": next_talks, **extra}, dm.RawQuestTalkLink
        ),
    )
    return do.QuestConversationInput(
        conv_key=conv_key,
        talk_id=talk_id,
        quest_links=links if (next_talks or extra) else (),
        coop_sub_id=coop_sub_id,
    )


_GRAPH_CYCLE_BRIDGE = _graph({1: (1, 10), 10: (11,), 11: (1, 2), 2: (12,), 12: (13,), 13: (12,)})
_GRAPH_EMPTY_CHOICE_BRIDGE = [
    _dialog_node(100, (102,)),
    _dialog_node(102, (103,), talk_show_type=_FORCE_SELECT),
    *_graph({103: (200,), 200: (201,), 201: (), 50: ()}),
]
_GRAPH_DIAMOND = _graph({1: (2, 3), 2: (4,), 4: (5,), 3: (6,), 6: (5,), 5: (7,), 7: ()})
_GRAPH_TWO_CYCLES = _graph({10: (11,), 11: (12,), 12: (10,), 20: (21,), 21: (20,)})
_GRAPH_CHOICES = [
    _dialog_node(1, (2, 3)),
    _dialog_node(2, (4,), TALK_ROLE_PLAYER),
    _dialog_node(3, (4,)),
    _dialog_node(4, (5,), TALK_ROLE_PLAYER),
    _dialog_node(5, (6,), option_icon="UI_Icon_Intee_Talk"),
    _dialog_node(6, (), talk_show_type=_FORCE_SELECT),
]
_RANGE_1_TO_6, _RANGE_1_TO_7 = list(range(1, 7)), list(range(1, 8))
_EXPECTED_CHOICES = [False, True, False, False, True, True]


@pytest.mark.parametrize(
    "case",
    [
        (_GRAPH_CYCLE_BRIDGE, {1, 2}, 1, [1, 2], [(2,), ()], None),
        (
            _GRAPH_EMPTY_CHOICE_BRIDGE,
            {50, 200, 201},
            100,
            [200, 201, 50],
            None,
            [True, False, False],
        ),
        (_GRAPH_DIAMOND, set(_RANGE_1_TO_7), 1, [1, 2, 4, 3, 6, 5, 7], None, None),
        (_GRAPH_TWO_CYCLES, {10, 11, 12, 20, 21}, 10, [10, 11, 12, 20, 21], None, None),
        (_GRAPH_CHOICES, set(_RANGE_1_TO_6), 1, _RANGE_1_TO_6, None, _EXPECTED_CHOICES),
    ],
)
def test_order_dialog_nodes(
    case: tuple[
        list[dm.RawDialogNode],
        set[int],
        int,
        list[int],
        list[tuple[int, ...]] | None,
        list[bool] | None,
    ],
) -> None:
    nodes, nonempty, init_id, expected_ids, expected_nexts, expected_choices = case
    ordered = do.order_dialog_nodes(nodes, nonempty_node_ids=nonempty, init_dialog_id=init_id)
    assert [line.node.id for line in ordered] == expected_ids
    assert [line.seq_idx for line in ordered] == list(range(len(expected_ids)))
    if expected_nexts is not None:
        assert [line.next_dialog_ids for line in ordered] == expected_nexts
        assert [do.encode_dialog_id_list(line.next_dialog_ids) for line in ordered] == ["[2]", ""]
    if expected_choices is not None:
        assert [line.is_choice for line in ordered] == expected_choices


def test_partition_dialog_components_preserves_empty_bridges_and_drops_empty_only() -> None:
    nodes = _graph({10: (99,), 99: (20,), 20: (), 5: (6,), 6: (), 70: (71,), 71: ()})
    comps = do.partition_dialog_components(nodes, nonempty_node_ids={5, 6, 10, 20})
    assert [
        ([node.id for node in comp_nodes], sorted(nonempty)) for comp_nodes, nonempty in comps
    ] == [
        ([5, 6], [5, 6]),
        ([10, 20, 99], [10, 20]),
    ]


def test_split_global_dialog_components_wcc_and_empty_bridging() -> None:
    base = _graph({10: (99,), 99: (20,), 20: (), 5: (6, 7), 8: (), 30: (31,), 31: (30,)})
    nodes = [
        *base,
        _dialog_node(6, (8,), TALK_ROLE_PLAYER),
        _dialog_node(7, (8,), TALK_ROLE_PLAYER),
    ]
    components = do.split_global_dialog_components(
        nodes, nonempty_node_ids={5, 6, 7, 8, 10, 20, 30, 31}
    )
    assert [[line.node.id for line in comp] for comp in components] == [
        [5, 6, 7, 8],
        [10, 20],
        [30, 31],
    ]
    assert components[1][0].next_dialog_ids == (20,)
    assert [line.is_choice for line in components[0]] == [False, True, True, False]


def test_split_reminder_components_wcc_merging_empty_dangling_and_cycles() -> None:
    edges = {1: 99, 99: 3, 2: 3, 3: 9999, 10: 10, 20: 21, 21: 20}
    reminders = [
        dm.RawReminder(id=rem_id, next_reminder_id=next_id) for rem_id, next_id in edges.items()
    ]
    components = do.split_reminder_components(
        reminders, nonempty_reminder_ids={1, 2, 3, 10, 20, 21}
    )
    assert [[line.reminder.id for line in comp] for comp in components] == [
        [1, 2, 3],
        [10],
        [20, 21],
    ]
    assert (components[0][0].next_reminder_ids, components[0][2].next_reminder_ids) == ((3,), ())
    assert components[1][0].next_reminder_ids == ()


@pytest.mark.parametrize(
    ("comb", "sub_ids", "expected"),
    [
        (None, (101, 102), {101, 102}),
        ("LOGIC_NONE", (101, 102), {101, 102}),
        ("LOGIC_AND", (101, 102, 103), {101, 102, 103}),
        ("LOGIC_OR", (101, 102), set()),
        ("LOGIC_OR", (101, 101), {101}),
        ("LOGIC_NOT", (101,), set()),
        ("LOGIC_A_AND_ETCOR", (101, 102, 103), {101}),
        ("LOGIC_A_AND_ETCOR", (101, 102, 102), {101, 102}),
        ("LOGIC_A_AND_ETCOR", (101,), {101}),
        ("LOGIC_A_AND_B_AND_ETCOR", (101, 102, 103, 104), {101, 102}),
        ("LOGIC_A_AND_B_AND_ETCOR", (101, 102, 103, 103), {101, 102, 103}),
        ("LOGIC_A_AND_B_AND_ETCOR", (101, 102), {101, 102}),
        ("LOGIC_A_AND_B_OR_ETCAND", (101, 102, 102, 103), {102}),
        ("LOGIC_A_AND_B_OR_ETCAND", (101, 102, 103, 104), set()),
        ("LOGIC_A_AND_B_OR_ETCAND", (101, 102), {101, 102}),
        ("LOGIC_A_OR_ETCAND", (101, 101, 102), {101}),
        ("LOGIC_A_OR_ETCAND", (101, 102, 103), set()),
        ("LOGIC_A_OR_ETCAND", (101,), {101}),
        ("LOGIC_A_OR_B_OR_ETCAND", (101, 101, 101, 102), {101}),
        ("LOGIC_A_OR_B_OR_ETCAND", (101, 102, 101, 102), set()),
        ("LOGIC_A_OR_B_OR_ETCAND", (101, 101), {101}),
        ("LOGIC_FUTURE_UNKNOWN", (101, 102), set()),
        ("LOGIC_FUTURE_UNKNOWN", (101, 101), {101}),
    ],
)
def test_evaluate_begin_cond_all_9_modes(
    comb: str | None, sub_ids: Sequence[int], expected: set[int]
) -> None:
    got = do.evaluate_begin_cond_required_subquests([_begin_cond(sub) for sub in sub_ids], comb)
    assert got == frozenset(expected)


def test_evaluate_begin_cond_filters_state_type_and_valid_sub_ids() -> None:
    conds = [
        _begin_cond(101, "3"),
        _begin_cond(102, "2"),
        _begin_cond(999, "3"),
        _begin_cond("bad", "3"),
        _begin_cond(101, "3", "QUEST_COND_OTHER"),
    ]
    got = do.evaluate_begin_cond_required_subquests(
        conds, "LOGIC_AND", target_state="3", valid_sub_ids={101, 102}
    )
    assert got == frozenset({101})


def test_attribute_and_order_quest_conversations_4_step_cascade() -> None:
    convs = [
        _conv_input("c_fin", 10, (11,)),
        _conv_input("c_coop", 20, coop_sub_id=1002),
        _conv_input("c_s2", 30, begin_cond_comb="LOGIC_AND", begin_conds=(_begin_cond(1001, "2"),)),
        _conv_input("c_hop1", 11, (12,)),
        _conv_input("c_hop2", 12),
        _conv_input("c_s3", 40, begin_cond_comb="LOGIC_AND", begin_conds=(_begin_cond(1001, "3"),)),
        _conv_input(
            "c_unattached", 1, begin_cond_comb="LOGIC_NOT", begin_conds=(_begin_cond(1001, "2"),)
        ),
    ]
    attributed = do.attribute_and_order_quest_conversations(
        [_subquest(1001, 1, 10), _subquest(1002, 2)], convs
    )
    got = {item.conv_key: (item.subquest_id, item.is_post_subquest) for item in attributed}
    exp_a = {"c_fin": (1001, False), "c_s2": (1001, False), "c_hop1": (1001, False)}
    exp_b = {"c_hop2": (1001, False), "c_s3": (1001, True), "c_coop": (1002, False)}
    assert got == exp_a | exp_b | {"c_unattached": (None, False)}
    order = [item.conv_key for item in attributed]
    pos = order.index
    assert pos("c_s2") < pos("c_fin") < pos("c_hop1") < pos("c_hop2") and pos("c_fin") < pos("c_s3")
    assert order[-1] == "c_unattached"


def test_attribute_and_order_cycle_fallback_and_conflicting_parents() -> None:
    convs = [_conv_input("a", 1, (2, 3)), _conv_input("b", 2, (1, 3)), _conv_input("conflict", 3)]
    attributed = do.attribute_and_order_quest_conversations(
        [_subquest(1001, 1, 1), _subquest(1002, 2, 2)], convs
    )
    assert [item.conv_key for item in attributed] == ["a", "b", "conflict"]
    assert attributed[2].subquest_id is None


def test_attribute_and_order_multi_candidate_finish_and_visibility_tiers() -> None:
    subs = [
        _subquest(
            7308418,
            1,
            (7308401, 7308402),
            desc_hash=101,
            show_type=do.QUEST_SHOW_HIDDEN,
        ),
        _subquest(7308402, 3, (7308401, 7308402), desc_hash=102),
        _subquest(7308417, 20, 7308417, desc_hash=103),
    ]
    convs = [
        _conv_input(
            "t_end",
            7308417,
            begin_conds=(_begin_cond(7308417, "2"),),
        ),
        _conv_input(
            "t_open_a",
            7308401,
            begin_cond_comb="LOGIC_A_AND_ETCOR",
            begin_conds=(
                _begin_cond(73026, "0", "QUEST_COND_QUEST_GLOBAL_VAR_EQUAL"),
                _begin_cond(7308402, "2"),
                _begin_cond(7308418, "2"),
            ),
        ),
        _conv_input(
            "t_open_b",
            7308402,
            begin_cond_comb="LOGIC_A_AND_ETCOR",
            begin_conds=(
                _begin_cond(73026, "1", "QUEST_COND_QUEST_GLOBAL_VAR_EQUAL"),
                _begin_cond(7308402, "2"),
                _begin_cond(7308418, "2"),
            ),
        ),
        _conv_input("t_idle", 7308403),
    ]
    attributed = do.attribute_and_order_quest_conversations(subs, convs)
    assert [(item.conv_key, item.subquest_id) for item in attributed] == [
        ("t_open_a", 7308402),
        ("t_open_b", 7308402),
        ("t_end", 7308417),
        ("t_idle", None),
    ]

    tier_subs = [
        _subquest(101, 1, 10, desc_hash=1, show_type=do.QUEST_SHOW_HIDDEN),
        _subquest(102, 2, 10),
        _subquest(103, 3, 10, desc_hash=2),
        _subquest(201, 1, 20, desc_hash=3, show_type=do.QUEST_SHOW_HIDDEN),
        _subquest(202, 5, 20),
    ]
    tier_convs = [_conv_input("c_vis_desc", 10), _conv_input("c_vis_empty", 20)]
    tier_got = {
        item.conv_key: item.subquest_id
        for item in do.attribute_and_order_quest_conversations(
            tier_subs,
            tier_convs,
            subquest_has_desc={101: True, 102: False, 103: True, 201: True, 202: False},
        )
    }
    assert tier_got == {"c_vis_desc": 103, "c_vis_empty": 202}


def test_attribute_and_order_multi_candidate_begin_cond_unfinished_and_finished() -> None:
    subs = [
        _subquest(1001, 2, desc_hash=1),
        _subquest(1002, 5, desc_hash=2, show_type=do.QUEST_SHOW_HIDDEN),
        _subquest(1003, 10, desc_hash=3),
        _subquest(1004, 14, desc_hash=4),
        _subquest(1005, 25, desc_hash=5, show_type=do.QUEST_SHOW_HIDDEN),
        _subquest(1006, 25, desc_hash=6),
    ]
    convs = [
        _conv_input(
            "or_unfin",
            10,
            begin_cond_comb="LOGIC_OR",
            begin_conds=(_begin_cond(1002, "2"), _begin_cond(1003, "2"), _begin_cond(1004, "2")),
        ),
        _conv_input(
            "or_fin",
            20,
            begin_cond_comb="LOGIC_OR",
            begin_conds=(_begin_cond(1003, "3"), _begin_cond(1004, "3")),
        ),
        _conv_input(
            "and_fin_hidden_latest",
            30,
            begin_cond_comb="LOGIC_AND",
            begin_conds=(_begin_cond(1001, "3"), _begin_cond(1005, "3")),
        ),
        _conv_input(
            "and_fin_same_order_tie",
            40,
            begin_cond_comb="LOGIC_AND",
            begin_conds=(_begin_cond(1005, "3"), _begin_cond(1006, "3")),
        ),
    ]
    got = {
        item.conv_key: (item.subquest_id, item.is_post_subquest)
        for item in do.attribute_and_order_quest_conversations(subs, convs)
    }
    assert got == {
        "or_unfin": (1003, False),
        "or_fin": (1003, True),
        "and_fin_hidden_latest": (1005, True),
        "and_fin_same_order_tie": (1006, True),
    }


def test_attribute_and_order_multi_completer_topological_edges() -> None:
    subs = [_subquest(1001, 1, (10, 11), desc_hash=1)]
    convs = [
        _conv_input(
            "c_post", 1, begin_cond_comb="LOGIC_AND", begin_conds=(_begin_cond(1001, "3"),)
        ),
        _conv_input(
            "c_fin_a", 10, begin_cond_comb="LOGIC_AND", begin_conds=(_begin_cond(1001, "2"),)
        ),
        _conv_input(
            "c_fin_b", 11, begin_cond_comb="LOGIC_AND", begin_conds=(_begin_cond(1001, "2"),)
        ),
        _conv_input(
            "c_pre", 99, begin_cond_comb="LOGIC_AND", begin_conds=(_begin_cond(1001, "2"),)
        ),
    ]
    attributed = do.attribute_and_order_quest_conversations(subs, convs)
    assert [item.conv_key for item in attributed] == ["c_pre", "c_fin_a", "c_fin_b", "c_post"]
    assert [item.is_post_subquest for item in attributed] == [False, False, False, True]
    via_map = do.attribute_and_order_quest_conversations(
        [_subquest(1001, 1, desc_hash=1)],
        convs,
        finish_cond_conv_map={1001: ["c_fin_a", "c_fin_b"]},
    )
    assert [item.conv_key for item in via_map] == ["c_pre", "c_fin_a", "c_fin_b", "c_post"]


def test_attribute_and_order_cross_subquest_multi_completer_and_step_desc_fallback() -> None:
    subs = [
        _subquest(2007, 7, (10, 11), step_desc_hash=70),
        _subquest(2008, 8, (10, 11, 12), desc_hash=80),
        _subquest(2008, 99, 99, desc_hash=81),
        _subquest(2013, 13, 13, desc_hash=130),
        _subquest(2005, 5, (14, 13), desc_hash=50, show_type=do.QUEST_SHOW_HIDDEN),
    ]
    convs = [
        _conv_input("c_14", 14),
        _conv_input(
            "c_post5", 1, begin_cond_comb="LOGIC_AND", begin_conds=(_begin_cond(2005, "3"),)
        ),
        _conv_input("c_10", 10),
        _conv_input("c_11", 11),
        _conv_input("c_12", 12),
        _conv_input(
            "c_pre8", 90, begin_cond_comb="LOGIC_AND", begin_conds=(_begin_cond(2008, "2"),)
        ),
        _conv_input("c_13", 13),
        _conv_input("c_dup_ignored", 99),
    ]
    attributed = do.attribute_and_order_quest_conversations(subs, convs)
    order = [item.conv_key for item in attributed]
    pos = order.index
    assert pos("c_14") < pos("c_post5") < pos("c_10") < pos("c_pre8") < pos("c_12") < pos("c_13")
    by_key = {item.conv_key: item.subquest_id for item in attributed}
    assert by_key["c_10"] == 2007 and by_key["c_13"] == 2013 and by_key["c_dup_ignored"] is None


def test_attribute_and_order_multi_link_disjunction_semantics() -> None:
    subs = [
        _subquest(1001, 1, 10, desc_hash=1),
        _subquest(1002, 2, 20, desc_hash=2),
        _subquest(1010, 10, 30, desc_hash=3),
    ]
    multi_mixed = do.QuestConversationInput(
        conv_key="c_mixed",
        talk_id=40,
        quest_links=(
            dm.RawQuestTalkLink(
                talk_id=40,
                begin_cond_comb="LOGIC_AND",
                begin_conds=(_begin_cond(1010, "3"),),
            ),
            dm.RawQuestTalkLink(
                talk_id=40,
                begin_cond_comb="LOGIC_OR",
                begin_conds=(_begin_cond(1001, "3"), _begin_cond(1002, "3")),
            ),
        ),
    )
    multi_and = do.QuestConversationInput(
        conv_key="c_two_and",
        talk_id=41,
        quest_links=(
            dm.RawQuestTalkLink(
                talk_id=41,
                begin_cond_comb="LOGIC_AND",
                begin_conds=(_begin_cond(1001, "3"),),
            ),
            dm.RawQuestTalkLink(
                talk_id=41,
                begin_cond_comb="LOGIC_AND",
                begin_conds=(_begin_cond(1010, "3"),),
            ),
        ),
    )
    convs = [
        _conv_input("c_10", 10),
        _conv_input("c_20", 20),
        _conv_input("c_30", 30),
        multi_mixed,
        multi_and,
    ]
    attributed = do.attribute_and_order_quest_conversations(subs, convs)
    by_key = {item.conv_key: (item.subquest_id, item.is_post_subquest) for item in attributed}
    assert by_key["c_mixed"] == (1001, True)
    assert by_key["c_two_and"] == (1001, True)
    order = [item.conv_key for item in attributed]
    assert order.index("c_10") < order.index("c_mixed") < order.index("c_20")
    assert order.index("c_10") < order.index("c_two_and") < order.index("c_20")


@pytest.mark.parametrize(
    ("begin_quest_id", "end_quest_id", "members", "expected"),
    [
        (30101, 10105, [101, 201, 301, 401], [301, 201, 401, 101]),
        (20101, 20109, [301, 101, 201], [101, 201, 301]),
        (30101, 99901, [101, 201, 301], [301, 101, 201]),
        (None, 10101, [101, 201, 301], [201, 301, 101]),
        (None, None, [301, 101, 201, 101], [101, 201, 301]),
        (10101, 10101, [101, 101], [101]),
    ],
)
def test_order_chapter_quests(
    begin_quest_id: int | None, end_quest_id: int | None, members: list[int], expected: list[int]
) -> None:
    chapter = dm.RawChapter(id=1, begin_quest_id=begin_quest_id, end_quest_id=end_quest_id)
    assert do.order_chapter_quests(chapter, members) == expected


def test_order_chapter_quests_layered_codex_suggest_track_and_cycles() -> None:
    ch_1001 = dm.RawChapter(id=1001, begin_quest_id=35101, end_quest_id=31101)
    assert do.order_chapter_quests(
        ch_1001,
        [306, 307, 351, 354, 355, 360],
        codex_order={351: 1, 355: 2, 354: 3, 360: 4, 306: 5, 307: 6},
        suggest_track={351: (355,), 354: (355,), 355: (354,)},
    ) == [351, 355, 354, 360, 306, 307]

    ch_opener = dm.RawChapter(id=10079, begin_quest_id=400101, end_quest_id=400501)
    assert do.order_chapter_quests(
        ch_opener,
        [4001, 4002, 4003, 4004, 4005],
        suggest_track={4001: (4004,), 4004: (4002,), 4002: (4003,), 4003: (4005,)},
    ) == [4001, 4004, 4002, 4003, 4005]

    ch_hub = dm.RawChapter(id=10246, begin_quest_id=700101, end_quest_id=700901)
    assert do.order_chapter_quests(
        ch_hub,
        [7001, 7002, 7003, 7009],
        codex_order={7001: 1, 7003: 2, 7002: 3, 7009: 4},
        suggest_track={7001: (7002, 7003), 7002: (7009,), 7003: (7009,)},
    ) == [7001, 7003, 7002, 7009]

    ch_cycle = dm.RawChapter(id=99, begin_quest_id=10101, end_quest_id=10401)
    assert do.order_chapter_quests(
        ch_cycle,
        [101, 102, 103, 104],
        suggest_track={101: (102,), 102: (103,), 103: (101, 104)},
    ) == [101, 102, 103, 104]

    ch_mixed = dm.RawChapter(id=1001, begin_quest_id=35101, end_quest_id=35801)
    assert do.order_chapter_quests(
        ch_mixed,
        [351, 352, 353, 358, 999],
        codex_order={351: 1, 352: 2, 353: 3, 358: 4},
        suggest_track={351: (352,), 352: (999,), 999: (353,)},
    ) == [351, 352, 999, 353, 358]


def test_attribute_and_order_codex_fallback_tiebreak_and_optional_preservation() -> None:
    subs = [_subquest(1001, 1, 10, desc_hash=1), _subquest(1002, 2, desc_hash=2)]
    convs = [
        do.QuestConversationInput(
            conv_key="c_fin", talk_id=10, codex_sub_id=1002, codex_order=(0, 0)
        ),
        do.QuestConversationInput(
            conv_key="c_opt",
            talk_id=20,
            quest_links=(
                dm.RawQuestTalkLink(
                    talk_id=20,
                    begin_cond_comb="LOGIC_AND",
                    begin_conds=(_begin_cond(1001, "2"),),
                ),
            ),
            codex_order=(0, 5),
        ),
        do.QuestConversationInput(
            conv_key="c_codex_b", talk_id=30, codex_sub_id=1002, codex_order=(1, 2)
        ),
        do.QuestConversationInput(
            conv_key="c_codex_a", talk_id=40, codex_sub_id=1002, codex_order=(1, 1)
        ),
    ]
    attributed = do.attribute_and_order_quest_conversations(subs, convs)
    assert [(item.conv_key, item.subquest_id) for item in attributed] == [
        ("c_opt", 1001),
        ("c_fin", 1001),
        ("c_codex_a", 1002),
        ("c_codex_b", 1002),
    ]


def test_order_dialog_nodes_interaction_preferred_order_and_dialog_list_fallback() -> None:
    nodes = _graph({101: (102,), 102: (), 201: (202,), 202: (), 301: ()})
    nonempty = {101, 102, 201, 202, 301}

    by_list = do.order_dialog_nodes(nodes, nonempty_node_ids=nonempty, init_dialog_id=201)
    assert [line.node.id for line in by_list] == [101, 102, 201, 202, 301]

    by_ia = do.order_dialog_nodes(
        nodes,
        nonempty_node_ids=nonempty,
        init_dialog_id=101,
        preferred_order=(201, 202, 101, 102),
    )
    assert [line.node.id for line in by_ia] == [201, 202, 101, 102, 301]

    bridged_nodes = _graph({10: (11,), 11: (), 90: (20,), 20: ()})
    by_bridged_ia = do.order_dialog_nodes(
        bridged_nodes,
        nonempty_node_ids={10, 11, 20},
        init_dialog_id=10,
        preferred_order=(90, 10),
    )
    assert [line.node.id for line in by_bridged_ia] == [20, 10, 11]

    cycle_nodes = _graph({10: (11,), 11: (10,), 20: (21,), 21: (20,)})
    by_cycle_init = do.order_dialog_nodes(
        cycle_nodes, nonempty_node_ids={10, 11, 20, 21}, init_dialog_id=21
    )
    assert [line.node.id for line in by_cycle_init] == [10, 11, 21, 20]

    rooted_cycle = _graph({30: (20,), 20: (30,), 10: (20,)})
    assert [
        line.node.id for line in do.order_dialog_nodes(rooted_cycle, nonempty_node_ids={10, 20, 30})
    ] == [10, 20, 30]
    assert [
        line.node.id
        for line in do.order_dialog_nodes(
            rooted_cycle,
            nonempty_node_ids={10, 20, 30},
            init_dialog_id=10,
            preferred_order=(30,),
        )
    ] == [10, 20, 30]

    empty_fork = _graph({1: (3, 2), 2: (4,), 3: (4,), 4: ()})
    assert [
        line.node.id
        for line in do.order_dialog_nodes(
            empty_fork,
            nonempty_node_ids={2, 3, 4},
            init_dialog_id=1,
            preferred_order=(1,),
        )
    ] == [3, 2, 4]


def test_alias_talk_ids_preserve_next_talk_ordering_edges() -> None:
    subs = [_subquest(1001, 1, 10, desc_hash=1)]
    q_convs = [
        do.QuestConversationInput(
            conv_key="c_first",
            talk_id=10,
            quest_links=(dm.RawQuestTalkLink(talk_id=10, next_talks=(20,)),),
        ),
        do.QuestConversationInput(conv_key="c_second", talk_id=5, alias_talk_ids=(20,)),
    ]
    attributed = do.attribute_and_order_quest_conversations(subs, q_convs)
    assert [(item.conv_key, item.subquest_id) for item in attributed] == [
        ("c_first", 1001),
        ("c_second", 1001),
    ]

    g_convs = [
        do.GroupConversationInput(conv_key="g_b", talk_id=10, alias_talk_ids=(30,)),
        do.GroupConversationInput(conv_key="g_a", talk_id=20, next_talk_ids=(30,)),
    ]
    assert do.order_group_conversations(g_convs) == ["g_a", "g_b"]
