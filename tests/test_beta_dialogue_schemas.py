from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import pytest

from homodgcat.config import models as cm
from homodgcat.core.types import Channel
from homodgcat.core.version import parse_version
from homodgcat.schemas import helpers as sh
from homodgcat.schemas import models as sm
from homodgcat.schemas import resolver as sr
from homodgcat.schemas import validator as sv
from homodgcat.sources.timeline import Snapshot, build_timeline

from . import _fixtures as fx

type _RV = tuple[Snapshot, sm.FieldMapping, sm.ResolutionReport]
_CFG, _QG, _CG = fx.LOW_SCHEMA_CFG, sm.BINOUTPUT_QUEST_GROUP, sm.BINOUTPUT_TALK_COOP_GROUP
_SG, _CX = sm.BINOUTPUT_STORYBOARD_GROUP, sm.BINOUTPUT_CODEX_QUEST_GROUP
_CS, _TE = sm.BINOUTPUT_CUTSCENE_GROUP, sm.TALK_EXCEL_TABLE
_TE_P = "ExcelBinOutput/TalkExcelConfigData.json"
_K_SUB = "OBF_SUB_ID OBF_MAIN_ID OBF_ORDER OBF_DESC OBF_STEP OBF_FINISH_COND OBF_FAIL_COND"
_K_TK = "OBF_TALK_ID OBF_INIT_DIALOG OBF_NEXT_TALKS OBF_NEXT_RANDOM OBF_COND_COMB OBF_BEGIN_COND"


def _bf() -> dict[str, str]:
    f = fx.build_snapshot_files("7.2", include_dialogue=True)
    rows = json.loads(f.pop("ExcelBinOutput/TalkExcelConfigData_Main.json"))
    add = ((40007, fx.STORYBOARD_EXISTING_ID, 50071), (40008, fx.STORYBOARD_NEW_ID, 50081))
    rows.extend(fx.row("id questId initDialog loadType", (*r, "TALK_STORYBOARD")) for r in add)
    return f | {_TE_P: fx.j(rows)}


def _rv(f: Mapping[str, object], v: str = "7.3.50") -> _RV:
    sn = fx.snap(f, v)
    m, rep = sr.resolve_snapshot_schema(sn, config=_CFG)
    assert sv.validate_snapshot_schema(sn, m, config=_CFG).ok is True
    return sn, m, rep


def _ws(m: sm.FieldMapping, src: str, **upd: str) -> sm.FieldMapping:
    req = m.sources[src].required_element_keys
    s = sm.SourceFieldMapping(fields={**m.get_fields(src), **upd}, required_element_keys=req)
    return sm.FieldMapping(version=m.version, sources={**m.sources, src: s})


def _vb(sn: Snapshot, m: sm.FieldMapping, pat: str | None = None) -> BaseException:
    fn = sv.validate_snapshot_schema
    return fx.assert_raises(sm.SchemaValidationError, fn, sn, m, config=_CFG, match=pat)


def _gc(sid: str, ch: Channel, repo: Path, pairs: Mapping[str, str]) -> cm.ResolvedSourceConfig:
    c = {parse_version(v): s for v, s in pairs.items()}
    return cm.ResolvedSourceConfig(id=sid, kind="git", channel=ch, path=repo, commits=c)


@pytest.mark.parametrize("ver", ["7.2", "7.3.50"])
def test_snapshot_has_dialogue_sources_and_gating(ver: str) -> None:
    base, has, ord_ = _bf(), sh.snapshot_has_dialogue_sources, sh.is_ordinary_talk_path
    assert has(fx.snap(base, ver)) is True
    shd = {k: v for k, v in base.items() if k != _TE_P}
    shd["ExcelBinOutput/TalkExcelConfigData_0.json"] = base[_TE_P]
    assert has(fx.snap(shd, ver)) is True
    req = {sm.NPC_TABLE, sm.MAIN_QUEST_TABLE, _TE_P}
    for t in req:
        assert has(fx.snap({p: c for p, c in base.items() if p != t}, ver)) is False
    qp = "BinOutput/Quest/"
    no_t = {p: c for p, c in base.items() if not ord_(p)}
    no_q = {p: c for p, c in base.items() if not p.startswith(qp)}
    assert has(fx.snap(no_t, ver)) is False and has(fx.snap(no_q, ver)) is False
    min_f = {p: c for p, c in base.items() if p in req or ord_(p) or p.startswith(qp)}
    assert has(fx.snap(min_f, ver)) is True


def test_optional_binoutput_and_excel_sources_omission() -> None:
    base = _bf()
    om = ("BinOutput/Cutscene/", "BinOutput/Talk/Coop/", "BinOutput/Talk/StoryboardGroup/")
    f = {p: c for p, c in base.items() if not p.startswith(om)}
    assert sh.snapshot_has_dialogue_sources(fx.snap(f, "7.2.54")) is True
    sn, m, _ = _rv(f, "7.2.54")
    assert not ({_CS, _CG, _SG} & set(m.sources)) and _CX in m.sources
    assert "subQuests.items.cutsceneIndex" not in m.get_fields(_CX)
    assert sm.ANECDOTE_TABLE in m.sources
    assert m.raw_key(sm.ANECDOTE_TABLE, "storyboardIds") == "storyboardIds"
    no_sb = [r for r in json.loads(f[_TE_P]) if r["loadType"] != "TALK_STORYBOARD"]
    _, m2, _ = _rv({**f, _TE_P: fx.j(no_sb)}, "7.2.54")
    assert m2.raw_key(sm.ANECDOTE_TABLE, "storyboardIds") == "storyboardIds"
    no_q = {k: v for k, v in m.sources.items() if k != _QG}
    _vb(sn, sm.FieldMapping(version=m.version, sources=no_q), "BinOutput/Quest")
    ex = ("BinOutput/Talk/ActivityGroup/", "BinOutput/Talk/GadgetGroup/", "BinOutput/CodexQuest/")
    opts = sm.OPTIONAL_DIALOGUE_SOURCES
    rem = {p: c for p, c in base.items() if p not in opts and not p.startswith((*om, *ex))}
    _, mm, _ = _rv(rem)
    assert set(mm.sources) >= sm.REQUIRED_DIALOGUE_SOURCES and not (opts & set(mm.sources))


def test_obfuscated_quest_four_disambiguations_and_tie_rejection() -> None:
    f, q1, q2 = _bf(), fx.MQ_AQ_START, fx.MQ_AQ_END
    qa, qb, qc, ea, eb = q1 * 100 + 11, q1 * 100 + 12, q1 * 100 + 13, q2 * 100 + 11, q2 * 100 + 12

    def _sub(mid: int, sid: int, o: int, xf: bool, fl: bool, sp: int = 0) -> dict[str, object]:
        fcs = [{"OBF_FC_TYPE": "QUEST_CONTENT_COMPLETE_TALK", "OBF_FC_PARAM": [qa, 0]}]
        if xf:
            fcs.append({"OBF_FC_TYPE": "QUEST_CONTENT_TRIGGER_FIRE", "OBF_FC_PARAM": [sid, 1]})
        fail = [{"OBF_FC_TYPE": "QUEST_CONTENT_FAIL_TALK", "OBF_FC_PARAM": [qb, 0]}] if fl else []
        vals = (sid, mid * 1000, o, fx.TM_SQ_DESC, fx.TM_SQ_STEP if o == 1 else 0, fcs, fail)
        return fx.row(_K_SUB, vals) | ({"OBF_SPARSE_SMALL": sp} if sp else {})

    def _tk(tid: int, d0: int, nx: list[int], rn: list[int], sid: int) -> dict[str, object]:
        bc = [{"OBF_BC_TYPE": "QUEST_COND_STATE_EQUAL", "OBF_BC_PARAM": [str(sid), "2"]}]
        return fx.row(_K_TK, (tid, d0, nx, rn, "LOGIC_AND", bc))

    p1, p2, s1, s2 = f"BinOutput/Quest/{q1}.json", f"BinOutput/Quest/{q2}.json", q1 * 100, q2 * 100
    t1 = [_tk(qa, 50001, [qb], [qc], s1 + 1), _tk(qb, 50031, [qc], [], s1 + 1)]
    t1.append(_tk(qc, 50041, [], [], s1 + 2))
    t2 = [_tk(ea, 50021, [eb], [], s2 + 1), _tk(eb, 50022, [], [], s2 + 2)]
    sq1 = [_sub(q1, s1 + 1, 1, True, True, 3), _sub(q1, s1 + 2, 2, True, False)]
    sq2 = [_sub(q2, s2 + 1, 1, True, True), _sub(q2, s2 + 2, 2, False, False)]
    d1 = json.loads(f[p1])["dialogList"]
    f[p1] = fx.j({"OBF_QUEST_ID": q1, "OBF_SUBQUESTS": sq1, "OBF_TALKS": t1, "OBF_DIALOGS": d1})
    f[p2] = fx.j({"OBF_QUEST_ID": q2, "OBF_SUBQUESTS": sq2, "OBF_TALKS": t2, "OBF_DIALOGS": []})
    _, m, rep = _rv(f, "7.2.54")
    ek = "subQuests:OBF_SUBQUESTS talks:OBF_TALKS subQuests.order:OBF_ORDER"
    ek += " subQuests.finishCond:OBF_FINISH_COND talks.nextTalks:OBF_NEXT_TALKS"
    tiers = {(d.source, d.canonical_field): d.tier for d in rep.diagnostics}
    for k, v in (p.split(":") for p in ek.split()):
        assert m.get_fields(_QG)[k] == v and tiers[(_QG, k)] == "tier1"
    ties = (
        ("OBF_SUBQUESTS", "OBF_FINISH_COND", "OBF_FAIL_COND", "subQuests.finishCond"),
        ("OBF_TALKS", "OBF_NEXT_TALKS", "OBF_NEXT_RANDOM", "talks.nextTalks"),
    )
    for lk, sk, dk, pat in ties:
        tied = dict(f)
        for qp in (p1, p2):
            qd = json.loads(tied[qp])
            for el in qd[lk]:
                el[dk] = list(el[sk])
            tied[qp] = fx.j(qd)
        sn_t, fn = fx.snap(tied, "7.2.54"), sr.resolve_snapshot_schema
        fx.assert_raises(sm.SchemaResolutionError, fn, sn_t, config=_CFG, match=pat)


def test_optional_recovery_and_anecdote_fields_resolve_validate_and_omit() -> None:
    base = _bf()
    _, bm, _ = _rv(base)
    om_s = "subQuests.exclusiveNpcList talks.npcId freeStyleDic"
    assert all(k not in bm.get_fields(_QG) for k in om_s.split())
    assert not ({"npcId", "beginCond"} & set(bm.get_fields(_TE)))
    cx_o = {"subQuests.items.itemType", "subQuests.items.speakerText"}
    assert not (cx_o & set(bm.get_fields(_CX)))
    f, te = dict(base), json.loads(base[_TE_P])
    ex = [{"OBF_EXEC_TYPE": "QUEST_EXEC_NOTIFY", "OBF_EXEC_PARAM": ["1"]}]
    for i, r in enumerate(te):
        sb = r["loadType"] == "TALK_STORYBOARD"
        bt = "QUEST_COND_ANECDOTE_STATE_EQUALS" if sb else "QUEST_COND_STATE_EQUAL"
        bp = [str(fx.ANECDOTE_NEW_ID), "1"] if sb else ["10101", "2"]
        bc = [{"OBF_BC_TYPE": bt, "OBF_BC_PARAM": bp}]
        np_ = [fx.NPC_AMBER, fx.NPC_KAEYA]
        r.update({"OBF_TE_NPC": np_, "OBF_FINISH_EXEC": ex, "OBF_BEGIN_COND": bc})
        if i == 0:
            r["OBF_TE_CROWD"] = [fx.NPC_PAIMON]
    f[_TE_P] = fx.j(te)
    for qi, qid in enumerate((fx.MQ_AQ_START, fx.MQ_AQ_END)):
        qp = f"BinOutput/Quest/{qid}.json"
        fs = {str(fx.NPC_AMBER): [1120], str(fx.NPC_KAEYA): []}
        qd = json.loads(f[qp]) | {"OBF_FREESTYLE": fs, "OBF_OTHER_DIC": {"nested": {"flag": True}}}
        subs = qd["subQuests"]
        if qi == 0:
            s0 = subs[0]
            subs.extend({**s0, "subId": s0["subId"] + d, "order": 1 + d} for d in (1, 2))
        for si, sb in enumerate(subs):
            sb["OBF_EXCL_NPC"] = [fx.NPC_AMBER, fx.NPC_PAIMON]
            if qi == 0 and si == 0:
                sb["OBF_MINOR_NPC"] = [fx.NPC_KAEYA]
        for ti, tk in enumerate(qd["talks"]):
            tk["OBF_TALK_NPC"] = [fx.NPC_AMBER]
            if qi == 0 and ti == 0:
                tk["OBF_CROWD_NPC"] = [fx.NPC_KAEYA]
        f[qp] = fx.j(qd)
    cxp = f"BinOutput/CodexQuest/{fx.MQ_AQ_START}.json"
    cxd = json.loads(f[cxp])
    a_, k_, p_ = fx.TM_NPC_AMBER, fx.TM_NPC_KAEYA, fx.TM_NPC_PAIMON
    s1_t = ("SingleDialogGender", a_, "SpeakerKnown", k_, "SpeakerKnown")
    sp = (s1_t, ("SingleDialog", p_, "SpeakerPlayer", 0, 0), ("Video", 0, 0, 0, 0))
    for it, (typ, t1, tt1, t2, tt2) in zip(cxd["subQuests"][0]["items"], sp, strict=True):
        it.pop("itemType", None)
        s1, s2 = {"OBF_TEXT_ID": t1, "OBF_TT": tt1}, {"OBF_TEXT_ID": t2, "OBF_TT": tt2}
        it.update({"OBF_ITEM_TYPE": typ, "OBF_SPK": s1, "OBF_SPK2": s2})
    f[cxp] = fx.j(cxd)
    sn, m, rep = _rv(f)
    sm_ = {"T": _TE, "Q": _QG, "C": _CX}
    ek = """\
T:npcId:OBF_TE_NPC T:beginCond:OBF_BEGIN_COND T:beginCond.type:OBF_BC_TYPE \
T:beginCond.param:OBF_BC_PARAM Q:subQuests.exclusiveNpcList:OBF_EXCL_NPC \
Q:talks.npcId:OBF_TALK_NPC Q:freeStyleDic:OBF_FREESTYLE C:subQuests.items.itemType:OBF_ITEM_TYPE \
C:subQuests.items.speakerText:OBF_SPK C:subQuests.items.speakerText.textType:OBF_TT"""
    tiers = {(d.source, d.canonical_field): d.tier for d in rep.diagnostics}
    for s0, k, v in (p.split(":") for p in ek.split()):
        assert m.raw_key(sm_[s0], k) == v and tiers[(sm_[s0], k)] == "tier1"
    _vb(sn, _ws(m, _QG, freeStyleDic="OBF_OTHER_DIC"), "freeStyleDic")
    bt_ = {"beginCond": "OBF_FINISH_EXEC", "beginCond.type": "OBF_EXEC_TYPE"}
    _vb(sn, _ws(m, _TE, **bt_, **{"beginCond.param": "OBF_EXEC_PARAM"}), "beginCond.type")
    bcx = json.loads(f[cxp])
    for it in bcx["subQuests"][0]["items"]:
        it["OBF_ITEM_TYPE"] = "SingleDialog"
        it["OBF_SPK"] = {"OBF_TEXT_ID": fx.TM_NPC_AMBER, "OBF_TT": "Aside"}
    exc = _vb(fx.snap({**f, cxp: fx.j(bcx)}, "7.3.50"), m)
    assert "subQuests.items.itemType" in str(exc) and "speakerText.textType" in str(exc)


def test_active_schema_snapshots_and_uniform_beta_resolution(tmp_path: Path) -> None:
    rr, br, bd = tmp_path / "rel", tmp_path / "beta", _bf()
    r1, r2 = fx.build_snapshot_files("7.1"), fx.build_snapshot_files("7.2")
    rs = fx.make_git_repo(rr, [("7.1", r1), ("7.2", r2)])
    no_d = fx.build_snapshot_files("7.2.50", include_dialogue=False)
    bs = fx.make_git_repo(br, [("7.2.54", bd), ("7.3.50", no_d), ("7.3.51", bd)])
    cr = _gc("rel-current", "REL", rr, {"7.1": rs[0], "7.2": rs[1]})
    cb = _gc("beta-primary", "BETA", br, {"7.2.54": bs[0], "7.3.50": bs[1], "7.3.51": bs[2]})
    with build_timeline((cr, cb)) as tl:
        assert [s.version.label for s in sr.active_schema_snapshots(tl)] == ["7.1", "7.2", "7.3.51"]
        res = sr.resolve_active_schemas(tl, out_dir=tmp_path / "s", config=_CFG, max_workers=2)
        assert set(res) == {"7.1", "7.2", "7.3.5x"}
        assert all({_QG, sm.BINOUTPUT_TALK_GROUP} <= set(res[k][0].sources) for k in res)
    with build_timeline((cr, _gc("beta-primary", "BETA", br, {"7.3.50": bs[1]}))) as tl2:
        res2 = sr.resolve_active_schemas(tl2, config=_CFG, max_workers=1)
        assert set(res2) == {"7.1", "7.2", "7.3.5x"} and _QG not in res2["7.3.5x"][0].sources
        assert set(res2["7.3.5x"][0].sources) == set(sm.CORE_TEXT_TABLES)
