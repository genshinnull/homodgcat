from __future__ import annotations

import json
from collections.abc import Mapping

import msgspec
import pytest

from homodgcat.schemas import helpers as sh
from homodgcat.schemas import models as sm
from homodgcat.schemas import resolver as sr
from homodgcat.schemas import validator as sv
from homodgcat.sources.timeline import Snapshot

from . import _fixtures as fx

type _RV = tuple[Snapshot, sm.FieldMapping, sm.ResolutionReport]
type _Rows = list[dict[str, object]]
_CFG, _K_ND = fx.LOW_SCHEMA_CFG, "id nameTextMapHash descTextMapHash"
_ETM = """\
910001\t阿圆\tTubby||910002\t万叶\tKaedehara Kazuha||910003\t常驻铁匠\tDaily Blacksmith||\
910004\t七天神像\tStatue of The Seven||910005\t尘歌壶花瓶\tTeapot Vase||910006\t花瓶描述\t\
Vase Description||910007\t赠礼套装甲\tGift Suite Alpha||910008\t套装描述\tSuite Description||\
910009\t魔晶矿对话\tCrystal Outcrop line||910010\t家具对话\tFurniture line||910011\t场景对话\t\
Scenery line||910012\t心声闲聊\tAmbient line||910013\t常驻对话\tDaily NPC line"""
_NPCS = """\
9001 910002 Npc_Avatar_Kazuha 0010|9002 910001 Npc_Homeworld_Tubby 0010|\
9010 910003 Npc_Daily_Blacksmith 0110|9012 910003 Npc_Daily_Merchant 0110|\
9013 910003 Npc_Daily_Guard 0110|9011 910004 ReadableNPC 1100|9014 910003 Npc_Activity_Daily 0101"""
_SC_O = "DEKGLAEEENI SUBSCENERY BLPFIAOHDPK NHMIMCFHEPP"
_SC_C = "sceneryId subSceneryId activityCondId questIdList"
_IK = ["group", "group.type", "group.dialogID", "group.dialogIDList", "group.dialogIDOther"]
_IA_CASES = [
    ("7.3", "performCfg", "group type dialogID dialogID dialogIDList actionId", True, _IK[:4]),
    (
        "7.3.51",
        "OBFPERFCFG",
        "ADCKLPGDOLL _type NIGBIEFELOF _dialogID CMMMHHMOKMC _actionId",
        False,
        _IK,
    ),
]


def _patch(m: sm.FieldMapping, src: str, **upd: str) -> sm.FieldMapping:
    s = sm.SourceFieldMapping(fields={**m.sources[src].fields, **upd})
    return sm.FieldMapping(version=m.version, sources={**m.sources, src: s})


def _rv(f: Mapping[str, object], v: str = "7.3") -> _RV:
    sn = fx.snap(f, v)
    m, rep = sr.resolve_snapshot_schema(sn, include_dialogue=True, config=_CFG)
    assert sv.validate_snapshot_schema(sn, m, config=_CFG).ok is True
    return sn, m, rep


def _vbad(sn: Snapshot, m: sm.FieldMapping, pat: str, exc: type[Exception] | None = None) -> None:
    fn = sv.validate_snapshot_schema
    fx.assert_raises(exc or sm.SchemaValidationError, fn, sn, m, config=_CFG, match=pat)


def _bf(opts: str = "") -> dict[str, str]:
    fs = set(opts.split())
    shf, obf, efg, osg, adl = ("shf" in fs, "obf" in fs, "efg" in fs, "osg" in fs, "adl" in fs)
    f = fx.build_snapshot_files("7.2", include_dialogue=True)
    tc, te = (json.loads(f[f"TextMap/TextMap{x}.json"]) for x in ("CHS", "EN"))
    for p in _ETM.split("||"):
        k, tc[k], te[k] = p.split("\t")
    f["TextMap/TextMapCHS.json"], f["TextMap/TextMapEN.json"] = fx.j(tc), fx.j(te)
    npcs = json.loads(f[sm.NPC_TABLE])
    sh_d = {"isDaily": True, "HJACCMNLGNF": False} if shf else {"isDaily": False}
    for r in npcs:
        r.update({"jsonName": "Npc_Normal", "invisiable": False, **sh_d})
        if adl:
            r["isActivityDailyNpc"] = False
    for nid, nh, jn, fl in (p.split() for p in _NPCS.split("|")):
        inv, isd, hm, isad = (c == "1" for c in fl)
        d = fx.row("id nameTextMapHash jsonName invisiable", (int(nid), int(nh), jn, inv))
        d |= {"isDaily": hm, "HJACCMNLGNF": isd} if shf else {"isDaily": isd, "hasMove": hm}
        npcs.append(d | ({"isActivityDailyNpc": isad} if adl else {}))
    f[sm.NPC_TABLE] = fx.j(npcs)
    f[sm.AVATAR_TABLE] = fx.rows(_K_ND, [(10000047, 910002, 910006), (10000002, 910001, 910008)])
    hn_r = [(9001, 10000047, 373175, [81001]), (9002, 10000002, 373183, [])]
    f[sm.HOMEWORLD_NPC_TABLE] = fx.rows("npcID avatarID furnitureID talkIDs", hn_r)
    hf_r = [(373175, 910005, 910006), (373183, 910005, 910006)]
    f[sm.HOMEWORLD_FURNITURE_TABLE] = fx.rows(_K_ND, hf_r)
    fs_k = "suiteID suiteNameTextMapHash suiteDescTextMapHash"
    f[sm.FURNITURE_SUITE_TABLE] = fx.rows(fs_k, [(5001, 910007, 910008)])
    he_k = "eventID eventType avatarID furnitureSuitID talkID"
    he_r = [(7001, "HOME_AVATAR_REWARD_EVENT", 10000047, 5001, 81001)]
    f[sm.HOMEWORLD_EVENT_TABLE] = fx.rows(he_k, he_r)
    sc_r = [(101001, 10100101, fx.ACTIVITY_ID * 1000 + 1, [fx.MQ_AQ_START])]
    f[sm.QUEST_PRIMARY_SCENERY_TABLE] = fx.rows(_SC_O if obf else _SC_C, sc_r)
    ts_ = """\
Npc/81001 81001 FREE 9001 910013 910002|Blossom/82001 82001 BLOSSOM 9010 910009 910003|\
83001 83001 FURNITURE 9001 910010 910005|Scenery/84001 84001 SCENERY 9010 910011 910003|\
NpcOther/9010 9010 FREE 9010 910012 910003|NpcOther/9012 9012 FREE 9012 910012 910003|\
NpcOther/9013 9013 FREE 9013 910012 910003"""
    k_dn = "id talkRole talkContentTextMapHash talkRoleNameTextMapHash"
    for p, i, tp, rl, ch, rn in (x.split() for x in ts_.split("|")):
        tid = int(i)
        nd = fx.row(k_dn, (tid * 100 + 1, {"type": "TALK_ROLE_NPC", "id": rl}, int(ch), int(rn)))
        f[f"BinOutput/Talk/{p}.json"] = fx.j({"talkId": tid, "type": tp, "dialogList": [nd]})
    c1 = [{"type": "QUEST_COND_AVATAR_FETTER_GT", "param": ["10000047", "3"]}]
    c2 = [{"type": "QUEST_COND_IS_DAYTIME", "param": ["1"]}]
    k_nt = "id initDialog npcId nextTalks beginCond beginCondComb performCfg"
    nt = fx.row(k_nt, (81001, 8100101, [9001], [], c1, "LOGIC_AND", "QuestDialogue/HomeWorld/HW"))
    f["BinOutput/Talk/NpcGroup/9001.json"] = fx.j({"npcId": 9001, "talks": [nt]})
    k_bg = "id initDialog npcId loadType beginCond beginCondComb"
    bg = fx.row(k_bg, (82001, 8200101, [9010], "TALK_BLOSSOM", c2, "LOGIC_NONE"))
    f["BinOutput/Talk/BlossomGroup/82001.json"] = fx.j(bg)
    tp, tk_ = "ExcelBinOutput/TalkExcelConfigData_Main.json", "id questId initDialog loadType"
    ta_s = "81001 0 DEFAULT|82001 0 BLOSSOM|83001 373175 FURNITURE|84001 101001 SCENERY"
    t_rows = json.loads(f[tp])
    for i, q, t in (x.split() for x in ta_s.split("|")):
        t_rows.append(fx.row(tk_, (int(i), int(q), int(i) * 100 + 1, f"TALK_{t}")))
    f[tp] = fx.j(t_rows)
    fg_t = [] if efg else [{"id": 83001, "initDialog": 8300101, "questId": 373175}]
    fg_k = "furnitureId" if efg else "HOOFBFJKDMA"
    f["BinOutput/Talk/FurnitureGroup/373175.json"] = fx.j({fg_k: 373175, "talks": fg_t})
    if not osg:
        sgt = [{"id": 84001, "initDialog": 8400101, "questId": 101001, "npcId": [9010]}]
        f["BinOutput/Talk/SceneryGroup/101001.json"] = fx.j({"PHBCHAPNGHJ": 101001, "talks": sgt})
    ap = f"BinOutput/Talk/ActivityGroup/{fx.ACTIVITY_ID}.json"
    ad = json.loads(f[ap])
    for t in ad["talks"]:
        t["npcId"] = [9010]
    f[ap] = fx.j(ad)
    for gp in [p for p in f if p.startswith("BinOutput/Talk/GadgetGroup/")]:
        f[gp] = fx.j(json.loads(f[gp]) | {"groupId": 133001001, "configId": 1001})
    return f


def test_bool_npc_daily_and_optional_phase2_sources() -> None:
    rj = '[{"flag":true,"z":1,"num":42},{"flag":false,"z":0,"num":43}]'
    rows = msgspec.json.decode(rj, type=_Rows)
    prof = sh.SourceProfile(rows)
    assert prof.keys_of_kind("bool") == ("flag",)
    assert sorted(prof.keys_of_kind("int")) == ["num", "z"]
    cs = (("flag", "bool", True), ("z", "bool", False), ("flag", "int", False), ("z", "int", True))
    assert all(sh.field_matches_kind(rows, c, k) is e for c, k, e in cs)
    vf = sv.validate_source_fields
    for ks_, fk, n in ((("flag", "z"), "bi", 0), (("flag",), "i", 1), (("z",), "b", 1)):
        fks: dict[tuple[str, str], sm.FieldKind] = {
            ("t", c): "bool" if t == "b" else "int" for c, t in zip(ks_, fk, strict=True)
        }
        assert len(vf("t", rows, {c: c for c in ks_}, required_fields=ks_, field_kinds=fks)[1]) == n
    sn, m, rep = _rv(_bf("shf obf"), "7.3.50")
    nf, ks = m.sources[sm.NPC_TABLE].fields, ("isDaily", "invisiable", "jsonName")
    assert [nf[k] for k in ks] == ["HJACCMNLGNF", "invisiable", "jsonName"]
    ds = [x for x in rep.diagnostics if x.source == sm.NPC_TABLE and x.canonical_field == "isDaily"]
    assert (ds[0].tier, ds[0].raw_key) == ("tier1", "HJACCMNLGNF")
    _vbad(sn, _patch(m, sm.NPC_TABLE, isDaily="isDaily"), "isDaily")
    assert "isActivityDailyNpc" not in _rv(_bf(), "7.3")[1].sources[sm.NPC_TABLE].fields
    pr_sn, pr_m, _ = _rv(_bf("adl"), "7.3")
    assert pr_m.sources[sm.NPC_TABLE].fields["isActivityDailyNpc"] == "isActivityDailyNpc"
    _vbad(pr_sn, _patch(pr_m, sm.NPC_TABLE, isActivityDailyNpc="hasMove"), "isActivityDailyNpc")
    _, mo, _ = _rv(_bf("obf"), "7.3")
    qps = dict(zip(_SC_C.split(), _SC_O.split(), strict=True))
    qps.pop("subSceneryId")
    assert mo.sources[sm.QUEST_PRIMARY_SCENERY_TABLE].fields == qps
    assert mo.sources[sm.BINOUTPUT_FURNITURE_GROUP].fields["furnitureId"] == "HOOFBFJKDMA"
    assert mo.sources[sm.BINOUTPUT_SCENERY_GROUP].fields["sceneryId"] == "PHBCHAPNGHJ"
    assert {sm.BINOUTPUT_BLOSSOM_GROUP, sm.BINOUTPUT_NPC_GROUP} <= set(mo.sources)
    assert mo.sources[sm.BINOUTPUT_GADGET_GROUP].fields["groupId"] == "groupId"
    assert mo.sources[sm.BINOUTPUT_ACTIVITY_GROUP].fields["talks.npcId"] == "npcId"
    _, m72, _ = _rv(_bf("efg osg"), "7.2")
    assert not ({sm.BINOUTPUT_FURNITURE_GROUP, sm.BINOUTPUT_SCENERY_GROUP} & set(m72.sources))


@pytest.mark.parametrize(("ver", "pk", "ks", "sb", "ek"), _IA_CASES)
def test_interaction_cfg(ver: str, pk: str, ks: str, sb: bool, ek: list[str]) -> None:
    gk, tk, dk, bk, dlk, ak = ks.split()
    qp = f"BinOutput/Quest/{fx.MQ_AQ_START}.json"
    sp = f"BinOutput/Talk/StoryboardGroup/{fx.STORYBOARD_EXISTING_ID}.json"
    f = _bf()
    qd = json.loads(f[qp])
    qd["talks"][0][pk] = "QuestDialogue/AQ/Test_1001/Q100101"
    f[qp] = fx.j(qd)
    if sb:
        sd = json.loads(f[sp])
        sd["talks"][0]["performCfg"] = "QuestDialogue/Anecdote/Test_1/Q1"
        f[sp] = fx.j(sd)
    ex_sel = {} if sb else {"MLMECEBNGEE": [999999991, 999999992]}
    lk = {tk: "LOOK_AT", **({ak: 1} if sb else {})}
    sel = {tk: "DIALOG_SELECT", dlk: [50003, 50004], ak: 5, **ex_sel}
    g = [[lk], [{tk: "BLACK_SCREEN", bk: 50001, ak: 2}], [{tk: "DIALOG", dk: 50001, ak: 3}]]
    g2 = [[{tk: "DIALOG", dk: 50002, ak: 4}], [sel]]
    f["BinOutput/InterAction/QuestDialogue/AQ/Test_1001/Q100101.json"] = fx.j({gk: [*g, *g2]})
    sn, m, _ = _rv(f, ver)
    assert m.sources[sm.BINOUTPUT_QUEST_GROUP].fields["talks.performCfg"] == pk
    sbg = sm.BINOUTPUT_STORYBOARD_GROUP
    assert not sb or m.raw_key(sbg, "talks.performCfg") == "performCfg"
    vals = (gk, tk, dk, dlk) if sb else (gk, tk, dk, dlk, bk)
    assert m.sources[sm.BINOUTPUT_INTERACTION_GROUP].fields == dict(zip(ek, vals, strict=True))
    if sb:
        bad = _patch(m, sm.BINOUTPUT_INTERACTION_GROUP, **{"group.dialogID": "actionId"})
        _vbad(sn, bad, r"group\.dialogID", sm.SchemaError)
