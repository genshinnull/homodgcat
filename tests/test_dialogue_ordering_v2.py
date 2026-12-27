from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import msgspec

from homodgcat.dialogue import assembler as asm
from homodgcat.dialogue import dedup_link as dl
from homodgcat.dialogue import extractors as ex
from homodgcat.dialogue import models as dm
from homodgcat.dialogue import ordering as do
from homodgcat.query import BundleSearcher
from homodgcat.query import models as qm
from homodgcat.schemas import models as sm
from homodgcat.schemas import resolver as sr
from homodgcat.schemas import validator as sv

from . import _dlg_fixtures as dlg
from . import _fixtures as fx

type _IO = int | None
type _SO = str | None
type _IT = tuple[int, ...]
type _Obj = dict[str, object]
type _VS_T = tuple[str, int, dict[str, int]] | None
type _FS = tuple[tuple[int, int], ...]
type _BCs = Sequence[dm.RawBeginCond]

_HD, _VS, _IA = do.QUEST_SHOW_HIDDEN, do.VoiceSignature, dm.RawInterActionInfo
_QCI, _ATT = do.QuestConversationInput, do.attribute_and_order_quest_conversations
_NTQ, _NTN = "STORY_NARRATOR_TYPE_QUEST", "STORY_NARRATOR_TYPE_NPC"


def _n(nid: int, ch: _IO = None, nxt: _IT = (), **kw: object) -> dlg.RN:
    return dlg.node(nid, nid if ch is None else ch, nxt, role_id="101", **kw)


def _sq(
    sid: int, o: int, d: _IO = None, sh: _SO = None, ft: _IT = (), fs: _FS = (), fp: _IT = ()
) -> dm.RawSubquest:
    s = dlg.sub(sid, o, desc_hash=d, finish_talks=ft, finish_sub_states=fs, finish_plots=fp)
    return msgspec.structs.replace(s, show_type=sh) if sh else s


def _fg(tid: int, ch: int) -> str:
    dl_ = [{"id": tid * 10 + 1, "talkContentTextMapHash": ch}]
    return fx.j({"talkId": tid, "type": "FREE", "dialogList": dl_})


def _ia_doc(ak: str, av: int) -> str:
    g0 = [{"type": "DIALOG", "dialogID": 50001, "_actionId": 101}]
    g1 = [
        {"type": "BLACK_SCREEN", "dialogID": 50001, ak: av, "_actionId": 102},
        {"type": "BLACK_SCREEN", "dialogID": 50003, "_actionId": 103},
        {"type": "SIMPLE_BLACK_SCREEN", "dialogID": 50004, "_actionId": 104},
    ]
    ds = {"type": "DIALOG_SELECT", "dialogIDList": [50003, 50004], "grpIDList": [101]}
    g2 = [ds | {"_actionId": 105}, {"type": "CUTSCENE", "cutsceneIndex": 4000101, "_actionId": 106}]
    gids = [{"grpId": 100, "nextGrpId": 101}, {"grpId": 101}]
    return fx.j({"groupId": gids, "group": [g0, g1, g2]})


def _st_doc(items: object, obf: bool = True, qid: int = fx.MQ_AQ_START) -> str:
    k1, k2 = ("OBF_MQ", "OBF_GC") if obf else ("mainQuestContainer", "graphContainer")
    k3, k4 = ("OBF_GRAPHS", "OBF_ITEMS") if obf else ("graphs", "items")
    return fx.j({k1: {"mainQuestId": qid}, k2: {k3: [{k4: items}]}})


def _qc(
    k: str,
    tid: _IO = None,
    ns: _IT = (),
    *,
    vs: _VS_T = None,
    comb: _SO = None,
    cs: _BCs = (),
    narr: bool = False,
    **kw: object,
) -> do.QuestConversationInput:
    ql = (dlg.qlink(tid or 0, begin_cond_comb=comb, begin_conds=tuple(cs)),) if (comb or cs) else ()
    sig = _VS(vs[0], vs[1], vs[2]) if vs else None
    d: _Obj = {"conv_key": k, "talk_id": tid, "node_ids": ns, "is_narrator": narr}
    return msgspec.convert(d | {"quest_links": ql, "voice_sig": sig} | kw, _QCI)


def _csq(th: int, *items: tuple[int, _IO, _IO]) -> dm.RawCodexSubquest:
    its = tuple(
        dm.RawCodexItem(i, cutscene_index=c, dialogs=(dm.RawCodexDialog(s),) if s else ())
        for i, c, s in items
    )
    return dm.RawCodexSubquest(th, its)


def _snap(v: str, /, **kw: object) -> dm.RawDialogueSnapshot:
    return msgspec.convert({"version": v} | kw, dm.RawDialogueSnapshot)


def test_schema_resolution_and_validation_for_new_ordering_sources_and_fields() -> None:
    files = dict(fx.build_snapshot_files("7.3", include_dialogue=True))
    mq, qc = json.loads(files[sm.MAIN_QUEST_TABLE]), json.loads(files[sm.QUEST_CODEX_TABLE])
    mq[0]["showType"], qc[0]["isDisuse"], qc[-1]["isDisuse"] = "QUEST_HIDDEN", False, True
    tk_p, st_p = "ExcelBinOutput/TalkExcelConfigData_Main.json", "BinOutput/Story/11040001.json"
    ia_p = "BinOutput/InterAction/QuestDialogue/AQ/Test/Q40001.json"
    tk = json.loads(files[tk_p])
    tk[0] |= {"nextTalks": [40004], "performCfg": "QuestDialogue/AQ/Test/Q40001"}
    p1 = {"priority": 1, "OBF_NTID": 4000199, "OBF_NTYPE": _NTQ}
    p2 = {"priority": 2, "OBF_NTID": 4000198, "OBF_NTYPE": _NTN}
    rel_st = [{"id": 1, "OBF_PAYLOAD": p1}, {"id": 2, "OBF_ITEMS": [{"id": 3, "OBF_PAYLOAD": p2}]}]
    fmt_r = fx.rows("mainQuestID preMainQuestIds", [(fx.MQ_AQ_END, [fx.MQ_AQ_START])])
    files |= {sm.MAIN_QUEST_TABLE: fx.j(mq), sm.QUEST_CODEX_TABLE: fx.j(qc), tk_p: fx.j(tk)}
    files |= {sm.MAIN_QUEST_FMT_RELATE_TABLE: fmt_r, ia_p: _ia_doc("audioDialogID", 50002)}
    files |= {"BinOutput/Cutscene/4000101.json": fx.j({"id": 4000101}), st_p: _st_doc(rel_st)}
    files["BinOutput/Talk/FreeGroup/4000199.json"] = _fg(4000199, fx.TM_DL_AQ_1)
    files["BinOutput/Talk/FreeGroup/4000198.json"] = _fg(4000198, fx.TM_DL_AQ_2)
    rsnap = fx.snap(files, "7.3")
    fm, rep = sr.resolve_snapshot_schema(rsnap, config=fx.LOW_SCHEMA_CFG)
    assert rep.diagnostics and fm.sources[sm.MAIN_QUEST_TABLE].fields["showType"] == "showType"
    assert fm.sources[sm.QUEST_CODEX_TABLE].fields["isDisuse"] == "isDisuse"
    i1 = ("groupId", "groupId.grpId", "group.grpIDList")
    ia_ks = (*i1, "group.audioDialogID", "group.cutsceneIndex")
    for tbl, ks in (
        (sm.MAIN_QUEST_FMT_RELATE_TABLE, ("mainQuestID", "preMainQuestIds")),
        (sm.TALK_EXCEL_TABLE, ("nextTalks", "performCfg")),
        (sm.BINOUTPUT_INTERACTION_GROUP, ia_ks),
    ):
        assert {k: fm.sources[tbl].fields[k] for k in ks} == {k: k.rpartition(".")[2] for k in ks}
    st_f, gcp = fm.sources[sm.BINOUTPUT_STORY_GROUP].fields, "graphContainer.graphs.items.payload"
    s1 = {"mainQuestContainer": "OBF_MQ", "mainQuestContainer.mainQuestId": "mainQuestId"}
    s2 = {"graphContainer": "OBF_GC", "graphContainer.graphs": "OBF_GRAPHS"}
    s3 = {"graphContainer.graphs.items": "OBF_ITEMS", gcp: "OBF_PAYLOAD"}
    st_exp = (
        s1 | s2 | s3 | {f"{gcp}.narratorTalkId": "OBF_NTID", f"{gcp}.narratorType": "OBF_NTYPE"}
    )
    assert {k: st_f[k] for k in st_exp} == st_exp
    sv.validate_snapshot_schema(rsnap, fm, config=fx.LOW_SCHEMA_CFG)

    b_tk = fx.row("id questId initDialog loadType", (1, fx.MQ_AQ_START, 50001, "TALK_NORMAL_QUEST"))
    b_st = [
        {"id": 1, "OBF_PAYLOAD": {"priority": 1, "OBF_NTID": 4000199}},
        {"id": 2, "OBF_PAYLOAD": p2},
    ]
    bmap = {tk_p: fx.j([*tk, b_tk]), ia_p: _ia_doc("_audioDialogID", 4000101), st_p: _st_doc(b_st)}
    bsnap = fx.snap(files | bmap, "7.3.51")
    bfm, brep = sr.resolve_snapshot_schema(bsnap, config=fx.LOW_SCHEMA_CFG)
    bia = bfm.sources[sm.BINOUTPUT_INTERACTION_GROUP].fields
    bst = bfm.sources[sm.BINOUTPUT_STORY_GROUP].fields
    assert brep.diagnostics and bia["group.audioDialogID"] == "_audioDialogID"
    assert bst[f"{gcp}.narratorTalkId"] == "OBF_NTID" and bst[f"{gcp}.narratorType"] == "OBF_NTYPE"
    sv.validate_snapshot_schema(bsnap, bfm, config=fx.LOW_SCHEMA_CFG)

    b_src = bfm.sources[sm.BINOUTPUT_INTERACTION_GROUP]
    bad_ia = msgspec.structs.replace(b_src, fields={**bia, "group.audioDialogID": "_actionId"})
    b_srcs = dict(bfm.sources) | {sm.BINOUTPUT_INTERACTION_GROUP: bad_ia}
    bad_fm = sm.FieldMapping(version=bfm.version, sources=b_srcs)
    vfn, m_re = sv.validate_snapshot_schema, "unexpectedly present on DIALOG actions"
    fx.assert_raises(
        sm.SchemaValidationError, vfn, bsnap, bad_fm, config=fx.LOW_SCHEMA_CFG, match=m_re
    )


def test_extractors_story_nested_codex_disuse_fmt_relate_and_interaction_v23() -> None:
    def _pl(tid: int, nt: _SO = None) -> _Obj:
        return {"narratorTalkId": tid} | ({"priority": 1, "narratorType": nt} if nt else {})

    c5 = {"actionType": "ACT_NOT_EQUAL", "questId": 5002, "state": 2}
    st_items: list[_Obj] = [
        {"id": 1, "source": 10, "target": 2, "condition": {"questId": 5001, "state": 2}},
        {"id": 2, "payload": _pl(509901, _NTQ)},
        {"id": 3, "source": 2, "target": 4},
        {"id": 4, "payload": _pl(509905)},
        {"id": 5, "source": 20, "target": 6, "condition": c5},
        {"id": 6, "payload": _pl(509903, _NTN)},
        {"id": 68, "items": [{"id": 70, "payload": _pl(509904, _NTQ)}]},
        {
            "id": 93,
            "kind": "ACT_BOUNDARY_EFFECTOR_CANCEL",
            "targetGraph": 68,
            "cond": {"sub": 5003},
        },
    ]
    ds = {"type": "DIALOG_SELECT", "dialogIDList": [500103, 500104], "grpIDList": [10, 20]}
    ia_g = [
        [{"type": "DIALOG", "dialogID": 500100, "audioDialogID": 999999}],
        [{"type": "BLACK_SCREEN", "dialogID": 500101, "audioDialogID": 500102}],
        [ds, {"type": "CUTSCENE", "cutsceneIndex": 500199}],
    ]
    r_mq, r_qc = "id type titleTextMapHash descTextMapHash", "Id parentQuestId chapterId sortOrder"
    mq1, mq2 = (
        fx.row(r_mq, (50, "AQ", 100, 0)),
        fx.row(f"{r_mq} showType", (51, "AQ", 101, 0, "QUEST_HIDDEN")),
    )
    qc = [fx.row(r_qc, (1, 50, 10, 1)), fx.row(f"{r_qc} isDisuse", (2, 51, 10, 2, True))]
    pcfg = "QuestDialogue/AQ/Test_50/Q5001"
    tk_k = "id questId loadType initDialog nextTalks performCfg"
    tk = [fx.row(tk_k, (5001, 50, "TALK_NORMAL_QUEST", 500101, [5002], pcfg))]
    sqs = [{"subId": 5000 + i, "order": i} for i in (1, 2, 3)]
    q_tk = [{"id": 5001, "initDialog": 500101}]
    qb = {"id": 50, "subQuests": sqs, "talks": q_tk, "dialogList": []}
    cq_it = [{"itemId": 1, "itemType": "Video", "cutsceneIndex": 500101}]
    cq = {"mainQuestId": 50, "subQuests": [{"subQuestTitle": {"textId": 1}, "items": cq_it}]}
    q5001 = {"talkId": 5001, "dialogList": [{"id": 500101, "talkContentTextMapHash": 1001}]}
    fgs = {
        f"BinOutput/Talk/FreeGroup/{g}.json": _fg(g, g) for g in (509901, 509902, 509903, 509904)
    }
    f1: _Obj = {sm.MAIN_QUEST_TABLE: [mq1, mq2], sm.QUEST_CODEX_TABLE: qc}
    f1[sm.MAIN_QUEST_FMT_RELATE_TABLE] = [{"mainQuestID": 51, "preMainQuestIds": [50, 50]}]
    f2: _Obj = {"ExcelBinOutput/TalkExcelConfigData.json": tk, "BinOutput/Quest/50.json": qb}
    f2 |= {"BinOutput/CodexQuest/50.json": cq, "BinOutput/Talk/Quest/5001.json": q5001}
    f2["BinOutput/Story/999999.json"] = _st_doc(st_items, False, 50)
    f2[f"BinOutput/InterAction/{pcfg}.json"] = {
        "groupId": [{"grpId": 10}, {"grpId": 20}],
        "group": ia_g,
    }
    ov = {p: {f: f.rpartition(".")[2] for f in fs} for p, fs in sm.DIALOGUE_OPTIONAL_FIELDS.items()}
    rdr, fm = fx.MemoryReader(f1 | f2 | fgs), fx.canonical_field_mapping("7.3", overrides=ov)
    raw = ex.extract_raw_dialogue_snapshot(
        rdr, rdr, fm, version_label="7.3", include_speaker_tables=False
    )
    assert [e.quest_id for e in raw.quest_codex] == [50] and raw.quests[
        51
    ].show_type == "QUEST_HIDDEN"
    assert raw.quest_pre_quests == {51: (50,)}
    assert raw.codex_quests[50].subquests[0].items[0].cutscene_index == 500101
    tl0 = raw.talk_excel_links[0]
    assert (tl0.next_talks, tl0.perform_cfg) == ((5002,), pcfg)
    st = raw.story_quest_data[50]
    assert st.fg_sub_orders[509901][0][0] == 5001 and st.fg_sub_orders[509905][0][0] == 5001
    assert 509903 not in st.fg_sub_orders and st.fg_sub_orders[509904] == ((5003, 0),)
    assert (509901, 509905) in st.fg_pair_edges
    ia = raw.interaction_infos[pcfg]
    g_e = (((500100, False),), ((500101, False), (500102, False)), ((500103, True), (500104, True)))
    assert ia.groups == g_e and ia.has_branch is True and ia.cutscene_ids == (500199,)
    assert ia.qbin_dialog_ids == frozenset({500100, 500101, 500102, 500103, 500104})


def test_scc_kahn_order_effective_sub_orders_and_vo_helpers() -> None:
    ed = {"a": {"b"}, "b": {"a"}, "c": set[str]()}
    assert do.scc_kahn_order(["a", "b", "c"], ed, {"a": 1, "b": 2, "c": 5}) == ["a", "b", "c"]
    s_3 = _sq(1003, 3, 3, fs=((1005, 3),))
    subs = [_sq(1001, 1, 1), _sq(1002, 2, 2, _HD), s_3, _sq(1004, 10, 4), _sq(1005, 20, sh=_HD)]
    eff = do.compute_effective_subquest_orders(subs, codex_sub_seq=(1001, 1002, 1003))
    assert eff[1001] < eff[1002] < eff[1005] < eff[1003] < eff[1004]
    pvo = do.parse_vo_source_file
    assert pvo("VO_LQ/VO_lisa/vo_LSLQ001_7_lisa_02c") == ("LSLQ001", 7, "lisa", 2)
    assert pvo("VO_WQ/VO_kirara/vo_KWQ001_1_kirara_03a_1") == ("KWQ001", 1, "kirara", 3)
    assert pvo("VO_freetalk/VO_NPC/vo_dialog_NTAQ302_atea_01") is None
    assert do.is_coop_vo("BBLCOP001", 1900101) is True and do.is_coop_vo("NTAQ302", 16) is False
    sc1 = (("NKEQ101", 1), ("NKEQ101", 5), ("NKEQ101", 99))
    sc2 = (("WSNWQ001", 85), ("WSNWQ001", 92), ("WSNWQ001", 98))
    sent = do.detect_sentinel_vo_scenes([_VS(c, s, {"a": 1}) for c, s in (*sc1, *sc2)])
    assert ("NKEQ101", 99) in sent and ("WSNWQ001", 92) not in sent and ("WSNWQ001", 98) not in sent


def test_six_tier_attribution_and_tier5_tier6_guards() -> None:
    gv, bc = "QUEST_COND_QUEST_GLOBAL_VAR_EQUAL", dlg.bc
    subs = [_sq(5001, 1, 1, ft=(101,)), _sq(5002, 2, 2, ft=(102, 103)), _sq(5003, 3, 3, ft=(103,))]
    subs.append(_sq(5004, 10, sh=_HD, ft=(104,)))
    c_opt = _qc(
        "t_opt_or", 105, (10501,), comb="LOGIC_A_AND_ETCOR", cs=(bc(1, "1", gv), bc(5001), bc(5002))
    )
    c_m2 = _qc(
        "t_main2", 102, (10201,), ia_qbin_dialog_ids=frozenset({880001}), vs=("TESTQ", 2, {"p": 2})
    )
    c_sp = [
        _qc("t_main1", 101, (10101,), vs=("TESTQ", 1, {"p": 1})),
        c_opt,
        _qc("t_a2", 103, (10301,), comb="LOGIC_AND", cs=(bc(5003),), vs=("TESTQ", 3, {"p": 1})),
        _qc("t_a1", 104, (10401,), comb="LOGIC_AND", cs=(bc(5002),), vs=("TESTQ", 2, {"p": 1})),
        _qc("fg_story_b", 9902, (990201,), narr=True, weak_sub_id=5001),
        _qc("fg_story_a", 9901, (990101,), narr=True, weak_sub_id=5001),
        _qc("fg_vo_anchored", 9903, (990301,), narr=True, vs=("TESTQ", 3, {"p": 2})),
        _qc("fg_unvoiced_interp", 9904, (990350,), narr=True),
        _qc("fg_sentinel_fallback", 5002, (990050,), narr=True, vs=("TESTQ", 99, {"p": 1})),
        _qc("qd_ia", None, (880001,), source_kind="quest_dialog"),
        c_m2,
    ]
    sd = dm.RawStoryQuestData({9901: ((5002, 0),), 9902: ((5002, 1),)}, ((9901, 9902),))
    att = _ATT(subs, c_sp, story_data=sd)
    sby, pby = {x.conv_key: x.subquest_id for x in att}, {x.conv_key: i for i, x in enumerate(att)}
    k1 = ("t_a2", "t_a1", "fg_story_a", "fg_story_b")
    ks = (*k1, "fg_vo_anchored", "fg_unvoiced_interp", "qd_ia")
    assert [sby[k] for k in ks] == [5003, 5002, 5002, 5002, 5003, 5003, 5002]
    assert pby["fg_story_a"] < pby["fg_story_b"] and pby["qd_ia"] < pby["t_main2"]
    assert pby["t_opt_or"] < pby["t_main1"]

    c1 = _qc("fg_coop_exact", 1900199, (190019901,), narr=True, vs=("BBLCOP001", 1900102, {"b": 1}))
    c2 = _qc("fg_coop_cross", 1900198, (190019801,), narr=True, vs=("BBLCOP001", 1900501, {"b": 1}))
    cp = _ATT([_sq(1900101, 1, 1), _sq(1900102, 2, 2)], [c1, c2])
    exp_cp = {"fg_coop_exact": 1900102, "fg_coop_cross": None}
    assert {x.conv_key: x.subquest_id for x in cp} == exp_cp

    s1 = _qc(
        "fg_anch_only", 1502401, (150249901,), narr=True, codex_sub_id=1502401, codex_order=(0, 0)
    )
    s2 = _qc("fg_unvoiced_tid_sub", 1502402, (150249903,), narr=True)
    sg = _ATT([_sq(1502401, 1, 1), _sq(1502402, 2, 2)], [s1, s2])
    assert {x.conv_key: x.subquest_id for x in sg}["fg_unvoiced_tid_sub"] == 1502402

    s_a, s_b = _sq(4016401, 1, 1, ft=(4016401,)), _sq(4016430, 43, 3, ft=(4016430,))
    t6s = [s_a, _sq(4016429, 42, 2), s_b]
    day_bc = (dm.RawBeginCond("QUEST_COND_TIME_VAR_PASS_DAY", ("1",)),)
    t6c = [_qc("t_start", 4016401, (401640101,)), _qc("t_end", 4016430, (401643001,))]
    t6c += [_qc("t_cutscene_unattached", 4016429, (401642901, 401642902))]
    t6c += [_qc("t_mismatch_prefix", 4016429, (401649901, 401649902))]
    t6c.append(_qc("t_with_begin_cond", 4016429, (401642910,), cs=day_bc))
    t6 = _ATT(t6s, t6c)
    t6m = {x.conv_key: x.subquest_id for x in t6}
    assert t6m["t_cutscene_unattached"] == 4016429 and t6m["t_mismatch_prefix"] is None
    assert t6m["t_with_begin_cond"] is None
    att6 = [x.conv_key for x in t6 if x.subquest_id is not None]
    assert att6 == ["t_start", "t_cutscene_unattached", "t_end"]

    t5_sp = ((700908, 10), (700921, 11), (700910, 14), (700923, 15))
    t5s = [_sq(s, o, i, ft=(s,)) for i, (s, o) in enumerate(t5_sp, 1)]
    a1 = (("anch_08", 700908, 1), ("anch_21", 700921, 7))
    a2 = (("anch_10", 700910, 9), ("anch_23", 700923, 15))
    f1 = (("fg_mid", 700903, 70099904, {"hero": 14}), ("fg_tail", 700905, 70099909, {"hero": 19}))
    f2_a = ("fg_before_all", 700901, 70099901, {"hero": 0})
    f2_b = ("fg_disjoint_spk", 700902, 70099902, {"paimon": 99})
    t5c = [_qc(k, t, (t * 100 + 1,), vs=("ZDAQ009", 5, {"hero": ln})) for k, t, ln in (*a1, *a2)]
    t5c += [_qc(k, t, (n,), narr=True, vs=("ZDAQ009", 5, sp)) for k, t, n, sp in (*f1, f2_a, f2_b)]
    t5 = _ATT(t5s, t5c)
    t5m, t5q = {x.conv_key: x.subquest_id for x in t5}, [x.conv_key for x in t5]
    got5 = [t5m[k] for k in ("fg_mid", "fg_tail", "fg_before_all", "fg_disjoint_spk")]
    assert got5 == [700910, 700923, 700908, 700908]
    assert t5q.index("anch_10") < t5q.index("fg_mid") < t5q.index("anch_23") < t5q.index("fg_tail")


def test_order_dialog_nodes_interaction_v23_and_chapter_pre_quests() -> None:
    def _pl(nid: int, nxt: _IT = ()) -> dlg.RN:
        return dlg.node(nid, nid, nxt, role_type="TALK_ROLE_PLAYER", role_id=None)

    def _ids(
        ns: Sequence[dlg.RN], ne: set[int], ia: dm.RawInterActionInfo, init: _IO = None
    ) -> list[int]:
        out = do.order_dialog_nodes(ns, ne, init_dialog_id=init, interaction_info=ia)
        return [x.node.id for x in out]

    ns = (_n(101, nxt=(102,)), _n(102, nxt=(103,)), _n(103))
    gr = (((103, False),), ((101, False), (102, False)))
    assert _ids(ns, {101, 102, 103}, _IA(gr, False)) == [103, 101, 102]
    assert _ids(ns, {101, 102, 103}, _IA(gr, True)) == [101, 102, 103]

    mns = (_n(701, nxt=(702,)), _n(702, nxt=(704,)), _n(704), _n(747, nxt=(748,)), _n(748))
    ia_s = _IA((((747, False),), ((704, False),)), False)
    assert _ids(mns, {701, 702, 704, 747, 748}, ia_s, 701) == [701, 702, 704, 747, 748]

    b1 = (_n(201, nxt=(202, 203)), _pl(202, (204,)), _pl(203, (204,)))
    b2 = (_n(204, nxt=(205,)), _n(205, nxt=(201,)))
    ia_b = _IA((((201, False), (202, True), (203, True)), ((204, False),), ((205, False),)), True)
    bo = do.order_dialog_nodes(
        (*b1, *b2), {201, 202, 203, 204, 205}, init_dialog_id=201, interaction_info=ia_b
    )
    assert [x.node.id for x in bo] == [201, 202, 203, 204, 205]
    assert {x.node.id: x for x in bo}[205].next_dialog_ids == (201,)

    fns = (_n(301, nxt=(302,)), _n(302, nxt=(303, 304)), _pl(303), _pl(304))
    ia_f = _IA((((301, False),), ((302, False), (303, True), (304, True))), True)
    assert _ids(fns, {301, 302, 303, 304}, ia_f, 302) == [301, 302, 303, 304]

    ch, q1, pq1 = dm.RawChapter(1205, title_hash=1), [11009, 11013, 11016, 11017], {11013: (11009,)}
    r1 = do.order_chapter_quests(
        ch, q1, pre_quests=pq1, suggest_track=pq1, hidden_quests={11016, 11017}
    )
    r2 = do.order_chapter_quests(ch, [200, 201, 205], pre_quests={200: (201,), 201: (200,)})
    assert r1 == q1 and r2 == [200, 201, 205]


def test_end_to_end_quest_dialog_merge_codex_freegroup_cutscenes_nonquest_and_beta(
    tmp_path: Path,
) -> None:
    tk, ql, tl, p_ia = dlg.talk, dlg.qlink, dlg.tlink, "QuestDialogue/AQ/Test_71/Q"
    q71_s = (_sq(7101, 1, 31, ft=(710101,)), _sq(7102, 2, 32, ft=(710201,), fp=(710299,)))
    t71_1 = ql(710101, 7101001, perform_cfg=f"{p_ia}710101")
    t71_2 = ql(710201, 7102011, perform_cfg=f"{p_ia}710201")
    q71_d = (_n(7101001, 1001, (7101002,)), _n(7101002, 1002, (7101003,)))
    q71_bin = dlg.qbin(71, subquests=q71_s, talks=(t71_1, t71_2), dialog_list=q71_d)
    c_s1 = _csq(31, (1, 710199, None), (2, None, 7101001), (3, None, 719901))
    q71_cx = dm.RawCodexQuest(71, (c_s1, _csq(999999, (4, None, 7102011), (5, 710299, None))))
    o1 = ((710101, "Quest", 7101003, 1003, None), (7102, "FreeGroup", 719901, 1004, "FREE"))
    o2 = ((710201, "Quest", 7102011, 1005, None), (8001, "Activity", 800101, 1006, None))
    o3 = ((8002, "Activity", 800201, 1007, None), (9001, "Storyboard", 900101, 1008, None))
    ots = (*o1, *o2, *o3, (9002, "Storyboard", 900201, 1009, None))
    ord_t = tuple(tk(t, f"{d}/{t}.json", [_n(nid, h)], talk_type=tt) for t, d, nid, h, tt in ots)
    rcs = dm.RawCutsceneSubtitle
    cs_m = {710199: rcs(710199, ("cs_open",)), 710299: rcs(710299, ("cs_end",))}
    ag = (tl(8001, 2045, init_dialog=800101), tl(8002, 2045, init_dialog=800201))
    sg = (tl(9002, 901, init_dialog=900201, next_talks=(9001,)), tl(9001, 901, init_dialog=900101))
    ia_m = {f"{p_ia}710101": _IA((((7101003, False),),), cutscene_ids=(710199,))}
    ia_m[f"{p_ia}710201"] = _IA((((7102011, False),),), cutscene_ids=(710299,))
    q71_r, act_r = dm.RawQuest(71, quest_type="AQ", title_hash=20), dm.RawActivity(2045, 21)
    r1: _Obj = {"npcs": dlg.npcs((101, 10)), "quests": {71: q71_r}, "activities": {2045: act_r}}
    r1["anecdotes"] = {301: dm.RawAnecdote(301, (901,), 22)}
    r2: _Obj = {"quest_binoutputs": {71: q71_bin}, "codex_quests": {71: q71_cx}}
    r2 |= {"cutscene_subtitles": cs_m, "ordinary_talks": ord_t, "activity_group_links": ag}
    raw_rel = _snap("7.3", **(r1 | r2), storyboard_group_links=sg, interaction_infos=ia_m)
    m_s = (
        (10, "角色", "Speaker"),
        (20, "主线测试", "Main Test"),
        (21, "活动测试", "Activity Test"),
        (22, "逸闻测试", "Anecdote Test"),
        (31, "第一步", "Step 1"),
        (32, "第二步", "Step 2"),
    )
    tm_c, tm_e = dlg.dual_tm({k: (c, e) for k, c, e in m_s}, auto_range=range(1001, 1010))
    dids, sids = {str(k): k for k in range(1001, 1010)}, {"cs_open": 5001, "cs_end": 5002}
    vp = "VO_EQ/VO_paimon/vo_ACTEQ01_"
    ve = (dlg.voice_entry(800101, f"{vp}5_paimon_01"), dlg.voice_entry(800201, f"{vp}2_paimon_01"))
    built = asm.build_dialogue_snapshot(
        raw_rel, dids, dids, sids, sids, tm_c, tm_e, voice_entries=ve
    )

    q71 = [c for c in built.conversations if c.collection_id == "quest:71"]
    got71 = [(c.source_kind, c.talk_id, c.subquest_id) for c in q71]
    assert got71 == [("talk", 710101, 7101), ("talk", 7102, 7101), ("talk", 710201, 7102)]
    cid0 = q71[0].conversation_id
    c0_ns = [x.dialog_node_id for x in built.dialogue_lines if x.conversation_id == cid0]
    assert c0_ns == [7101001, 7101002, 7101003]
    qsubs = {q.cutscene_id: (q.subquest_id, q.after_conv_seq_idx) for q in built.quest_subtitles}
    assert qsubs == {710199: (7101, -1), 710299: (7102, None)}
    a_ids = [c.talk_id for c in built.conversations if c.collection_id == "activity_talk:2045"]
    n_ids = [c.talk_id for c in built.conversations if c.collection_id == "anecdote:301"]
    assert a_ids == [8002, 8001] and n_ids == [9002, 9001]

    dts = [fx.dt(k, f"台词{k}", ver=fx.V73) for k in range(1001, 1010)]
    dts += [fx.dt(sid, f"字幕{sk}", src="Subtitle", ver=fx.V73) for sk, sid in sids.items()]
    trs = [fx.tr(k, str(k), ver=fx.V73, spans="7.3") for k in range(1001, 1010)]
    trs += [fx.tr(sid, sk, src="Subtitle", ver=fx.V73, spans="7.3") for sk, sid in sids.items()]
    out = fx.quick_bundle(tmp_path / "ordering_v2", [("7.3", False, True)], dts, trs, dlg=built)
    with BundleSearcher(out, manifest_sha256=None) as s:
        ct = s.dialogue.get_collection_content("quest:71", locale="CHS")
        assert isinstance(ct, qm.QuestCollectionContent)
        got_s = {
            sb.cutscene_id: sb.after_conv_seq_idx for sq in ct.subquests for sb in sq.subtitles
        }
        assert got_s == {710199: -1, 710299: None}

    q95_s = (_sq(9501, 1, 31, ft=(950101,)), _sq(9502, 2, 32, ft=(950201,)))
    q95_t, q95_d = (ql(950101, 9501001), ql(950201, 9502011)), (_n(9501001, 95001, (9501002,)),)
    q95_bin = dlg.qbin(95, subquests=q95_s, talks=q95_t, dialog_list=q95_d)
    c95_1, c95_2 = _csq(31, (1, None, 959901), (2, None, 9501001)), _csq(32, (3, None, 9502011))
    b_tks = (
        tk(950101, "Quest/950101.json", [_n(9501002, 95002)]),
        tk(9502, "FreeGroup/9502.json", [_n(959901, 95003)], talk_type="FREE"),
        tk(950201, "Quest/950201.json", [_n(9502011, 95004)]),
    )
    q95_r, q95_cx = (
        dm.RawQuest(95, quest_type="AQ", title_hash=20),
        dm.RawCodexQuest(95, (c95_1, c95_2)),
    )
    b1: _Obj = {"npcs": raw_rel.npcs, "quests": {95: q95_r}, "quest_binoutputs": {95: q95_bin}}
    b2: _Obj = {
        "codex_quests": {95: q95_cx},
        "ordinary_talks": b_tks,
        "quest_pre_quests": {95: (71,)},
    }
    b2["story_quest_data"] = {95: dm.RawStoryQuestData({9502: ((9501, 0),)})}
    merged = dl.merge_rel_and_beta_raw_dialogue(raw_rel, _snap("7.3.51", **(b1 | b2)))
    assert merged.raw.quest_pre_quests == {95: (71,)} and 95 in merged.raw.story_quest_data
    bb = asm.build_dialogue_snapshot(
        merged.raw, dids, dids, None, None, tm_c, tm_e, beta_provenance=merged.provenance
    )
    q95_r = [r for r in bb.redacted_talks if r.collection_id == "quest:95"]
    got95 = [(r.source_kind, r.talk_id, r.subquest_id, r.line_count) for r in q95_r]
    assert got95 == [("talk", 9502, 9501, 1), ("talk", 950101, 9501, 2), ("talk", 950201, 9502, 1)]
