from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from pathlib import Path

import msgspec

from homodgcat.bundle import models as bm
from homodgcat.config import models as cm
from homodgcat.core.codec import decode_msgpack, encode_msgpack
from homodgcat.core.logging import spawn_executor
from homodgcat.core.types import CHANNELS, Channel, Locale
from homodgcat.core.version import parse_version
from homodgcat.dialogue import assembler as asm
from homodgcat.dialogue import dedup_link as dl
from homodgcat.dialogue import extractors as ex
from homodgcat.dialogue import models as dm
from homodgcat.dialogue import pipeline as dp
from homodgcat.pipeline.schema_sql import TEXT_TABLES_DDL
from homodgcat.schemas import models as sm
from homodgcat.schemas import resolver as sr
from homodgcat.sources.timeline import SnapshotTimeline, build_timeline

from . import _dlg_fixtures as dlg
from . import _fixtures as fx

type _NS = (
    tuple[int, int | None]
    | tuple[int, int | None, str]
    | tuple[int, int | None, str, tuple[int, ...]]
)
type _QS = Sequence[tuple[int, str, int] | tuple[int, str, int, int]]
type _DM = dict[Locale, dict[str, int]]
type _I2 = Sequence[tuple[int, int]]
type _Qbs = Sequence[dm.RawQuestBinOutput]
type _Tks = Sequence[dm.RawTalk]
type _Raw = dm.RawDialogueSnapshot
type _Dk = Sequence[int] | None
type _BO = dm.DialogueBaselineSnapshot | None
type _PO = dm.BetaProvenance | None
type _SO = cm.SubstitutionTable | None
type _St = dm.DialogueExtractionState
type _Res = dm.DialogueBuildResult
type _Src = cm.ResolvedSourceConfig
type _Pool = ProcessPoolExecutor | None
type _Boot = Mapping[str, sm.CoreSchemaBootData] | None
type _RepoOut = tuple[_Src, _Src, Path, list[str], dict[str, dict[str, str]]]

_QC = (
    "id chapterId series type mainQuestTag activityId "
    "suggestTrackMainQuestList titleTextMapHash descTextMapHash"
)
_DC = "id nextDialogs talkRole talkContentTextMapHash talkRoleNameTextMapHash talkShowType"
_QL, _TL, _SUBS = dlg.qlink, dlg.tlink, fx.default_substitutions()


def _tm(spec: str) -> tuple[dict[str, str], dict[str, str]]:
    c, e = dict[str, str](), dict[str, str]()
    for p in spec.split("|"):
        k, cv, ev = p.split(":")[0], *p.split(":", 1)[1].split("/", 1)
        if cv:
            c[k] = cv
        if ev:
            e[k] = ev
    return c, e


def _dn(nid: int, ch: int, role: str = "1001") -> dict[str, object]:
    return fx.row(_DC, (nid, [], {"type": "TALK_ROLE_NPC", "id": role}, ch, 0, "TALK_SHOW_DEFAULT"))


def _n(s: _NS, r: str = "1001") -> dm.RawDialogNode:
    return dlg.node(s[0], s[1], s[3] if len(s) == 4 else (), role_id=s[2] if len(s) >= 3 else r)


def _qt(tid: int, *sp: _NS, d: str = "Quest", tt: str | None = None, r: str = "1001") -> dm.RawTalk:
    return dlg.talk(tid, f"{d}/{tid}.json", [_n(s, r) for s in sp], talk_type=tt)


def _qb(qid: int, *tks: dm.RawQuestTalkLink, **kw: object) -> dm.RawQuestBinOutput:
    return dlg.qbin(qid, talks=tks, **kw)


def _snap(v: str, n: _I2 = (), q: _QS = (), qb: _Qbs = (), t: _Tks = (), **kw: object) -> _Raw:
    d: dict[str, object] = {"version": v, "ordinary_talks": tuple(t)} | kw
    if n:
        d["npcs"] = dlg.npcs(*n)
    if q:
        d["quests"] = {
            x[0]: dm.RawQuest(x[0], x[3] if len(x) > 3 else 0, 0, x[1], title_hash=x[2]) for x in q
        }
    if qb:
        d["quest_binoutputs"] = {x.id: x for x in qb}
    return msgspec.convert(d, dm.RawDialogueSnapshot)


def _prov(
    q: Iterable[int] = (), t: Iterable[int] = (), n: Iterable[int] = (), a: Iterable[int] = ()
) -> dm.BetaProvenance:
    return dm.BetaProvenance(frozenset(q), frozenset(t), frozenset(n), frozenset(a))


def _asm(r: _Raw, tm: str, dk: _Dk = None, b: _BO = None, p: _PO = None, s: _SO = None) -> _Res:
    c, e = _tm(tm)
    kc = {str(x): i for i, x in enumerate(dk or sorted(c), 1)}
    ke = {str(x): i + 1000 for i, x in enumerate(dk or sorted(e), 1)}
    return asm.build_dialogue_snapshot(r, kc, ke, None, None, c, e, None, None, s, b, None, None, p)


def _cl(cid: str, new: int = 0, red: int = 0) -> dm.DialogueChangelogCollectionRecord:
    return dlg.cl_coll(cid, True, new_chs=new, new_en=new, redacted_line_count=red)


def _csc(b: _Res, cid: str) -> list[tuple[str, int, bool]]:
    sp = {s.speaker_id: s.name_en for s in b.speakers}
    rows = [c for c in b.collection_speaker_counts if c.collection_id == cid]
    return [(sp[c.speaker_id], c.line_count, c.is_metadata_fallback) for c in rows]


def _src(sid: str, ch: Channel, p: Path, cm_: Mapping[str, str]) -> _Src:
    commits = {parse_version(k): v for k, v in cm_.items()}
    return cm.ResolvedSourceConfig(id=sid, kind="git", channel=ch, path=p, commits=commits)


def _dmaps(f: Mapping[str, str]) -> _DM:
    c = {k: i for i, k in enumerate(sorted(json.loads(f["TextMap/TextMapCHS.json"])), 1)}
    e = {k: i for i, k in enumerate(sorted(json.loads(f["TextMap/TextMapEN.json"])), 10_001)}
    return {"CHS": c, "EN": e}


def _beta_files(*, red_9001: bool, extra: bool = False) -> dict[str, str]:
    f = fx.build_snapshot_files("7.2", include_dialogue=True)
    tr = json.loads(f.pop("ExcelBinOutput/TalkExcelConfigData_Main.json"))
    mr = json.loads(f[sm.MAIN_QUEST_TABLE])
    r1 = fx.NPC_PAIMON if red_9001 else fx.NPC_KAEYA
    t0, d0 = fx.TM_MQ_AQ_START_TITLE, fx.TM_MQ_AQ_START_DESC
    t1, d1 = fx.TM_MQ_AQ_END_TITLE, fx.TM_MQ_AQ_END_DESC
    sp = [(9001, 900101, 90011, 990011, fx.NPC_KAEYA, r1, t0, d0)]
    if extra:
        sp.append((9002, 900201, 90021, 990021, fx.NPC_AMBER, fx.NPC_PAIMON, t1, d1))
    tk_k, qt_k = "id questId initDialog loadType npcId", "id initDialog nextTalks beginCond npcId"
    for qid, tid, did, th, npc, role, ttl, dsc in sp:
        tr.append(fx.row(tk_k, (tid, qid, did, "TALK_NORMAL_QUEST", [npc])))
        mr.append(fx.row(_QC, (qid, fx.CHAPTER_ID, 0, "AQ", "", 0, [], ttl, dsc)))
        qt = [fx.row(qt_k, (tid, did, [], [], [npc]))]
        q_doc = {"id": qid, "subQuests": [], "talks": qt, "dialogList": []}
        t_doc = {"talkId": tid, "type": "QUEST", "dialogList": [_dn(did, th, str(role))]}
        f[f"BinOutput/Quest/{qid}.json"] = fx.j(q_doc)
        f[f"BinOutput/Talk/Quest/{tid}.json"] = fx.j(t_doc)
    f["ExcelBinOutput/TalkExcelConfigData.json"], f[sm.MAIN_QUEST_TABLE] = fx.j(tr), fx.j(mr)
    if not red_9001:
        for loc, txt in (("CHS", "解禁后的测试服对白"), ("EN", "Unredacted beta dialogue")):
            p = f"TextMap/TextMap{loc}.json"
            f[p] = fx.j(json.loads(f[p]) | {"990011": txt})
    return f


def _rs(
    tl: SnapshotTimeline, d: Path, mw: int | None = None, boot: _Boot = None, pool: _Pool = None
) -> dict[str, sm.FieldMapping]:
    cfg = fx.LOW_SCHEMA_CFG
    res = sr.resolve_active_schemas(
        tl, out_dir=d, config=cfg, max_workers=mw, core_boot=boot, executor=pool
    )
    return {k: v[0] for k, v in res.items()}


def _asmb(st: _St, dm_: _DM, bt: _DM | None = None) -> _Res:
    return dp.assemble_dialogue_stage(st, _SUBS, textmap_doc_ids=dm_, baseline_textmap_doc_ids=bt)


def _patch(st: _St, dm_: _DM, bm_: _DM | None = None, *, ip: bool = False) -> _Res | None:
    pre, mk, pb = st.prebuilt_result, st.preassembled_missing_keys, st.previous_baseline
    assert pre is not None
    bc, be = (bm_["CHS"], bm_["EN"]) if bm_ else (None, None)
    fn = asm.patch_preassembled_dialogue_result
    return fn(
        pre,
        mk,
        dm_["CHS"],
        dm_["EN"],
        previous_baseline=pb,
        baseline_doc_id_by_key_chs=bc,
        baseline_doc_id_by_key_en=be,
        in_place=ip,
    )


def _setup_repos(tmp: Path, *, extra: bool = False) -> _RepoOut:
    r_d, b_d = tmp / "rel", tmp / "beta"
    sn = {"7.1": fx.build_snapshot_files("7.1"), "7.2": fx.build_snapshot_files("7.2")}
    sn["7.2.50"] = _beta_files(red_9001=True)
    bc: list[tuple[str, Mapping[str, str]]] = [("BETA 7.2.50", sn["7.2.50"])]
    if extra:
        sn["7.2.51"] = fx.build_snapshot_files("7.2.50", include_dialogue=False)
        sn["7.2.52"] = _beta_files(red_9001=False, extra=True)
        bc += [("BETA 7.2.51", sn["7.2.51"]), ("BETA 7.2.52", sn["7.2.52"])]
    rs = fx.make_git_repo(r_d, [("REL 7.1", sn["7.1"]), ("REL 7.2", sn["7.2"])])
    bs = fx.make_git_repo(b_d, bc)
    rc = _src("rel-current", "REL", r_d, {"7.1": rs[0], "7.2": rs[1]})
    bc_ = _src("beta-primary", "BETA", b_d, {"7.2.50": bs[0]})
    return rc, bc_, b_d, bs, sn


def test_extractor_mixed_talk_id_fallback_and_optional_groups_omitted() -> None:
    qt = [{"id": 10001, "initDialog": 50001, "nextTalks": [], "beginCond": []}]
    te = fx.rows("id questId initDialog loadType", [(10001, 100, 50001, "TALK_NORMAL_QUEST")])
    q_doc = {"id": 100, "subQuests": [], "talks": qt, "dialogList": []}
    files: dict[str, str] = {
        sm.NPC_TABLE: fx.rows("id nameTextMapHash", [(1001, 9001)]),
        sm.MAIN_QUEST_TABLE: fx.rows(_QC, [(100, 0, 0, "WQ", "", 0, [], 9010, 9011)]),
        "ExcelBinOutput/TalkExcelConfigData.json": te,
        "BinOutput/Quest/100.json": fx.j(q_doc),
    }
    ts = ((10001, "OBF_TID", "QUEST", 50001, 8001), (10002, "talkId", "FREE", 50002, 8002))
    for tid, tk, tt, nid, h in (*ts, (10003, "talkId", 999, 50003, 8003)):
        doc = {tk: tid, "OBF_TYPE": tt, "OBF_DL": [_dn(nid, h)]}
        files[f"BinOutput/Talk/Quest/{tid}.json"] = fx.j(doc)
    sub = (sm.LOCALIZATION_TABLE, sm.NPC_TABLE, sm.MAIN_QUEST_TABLE, sm.TALK_EXCEL_TABLE)
    sub += (sm.BINOUTPUT_TALK_GROUP, sm.BINOUTPUT_QUEST_GROUP)
    ov_t = {"talkId": "OBF_TID", "type": "OBF_TYPE", "dialogList": "OBF_DL"}
    ov = {sm.BINOUTPUT_TALK_GROUP: ov_t, sm.BINOUTPUT_QUEST_GROUP: {"talks.nextTalks": "nextTalks"}}
    fm = fx.canonical_field_mapping("7.3.5x", subset=sub, overrides=ov)
    rdr = fx.MemoryReader(files)
    raw = ex.extract_raw_dialogue_snapshot(rdr, rdr, fm, version_label="7.3.50")
    by_id = {t.talk_id: t for t in raw.ordinary_talks}
    assert set(by_id) == {10001, 10002, 10003}
    assert [by_id[k].talk_type for k in (10001, 10002, 10003)] == ["QUEST", "FREE", None]
    assert (by_id[10002].dialog_list[0].id, by_id[10003].dialog_list[0].id) == (50002, 50003)
    assert raw.coop_talks == () and raw.cutscene_subtitles == {} and raw.codex_quests == {}
    assert raw.storyboard_group_links == () and raw.chapters == {}


def test_extractor_optional_metadata_fields_and_freestyle_keys() -> None:
    files = fx.build_snapshot_files("7.2", include_dialogue=True)
    tr = json.loads(files.pop("ExcelBinOutput/TalkExcelConfigData_Main.json"))
    a, k, pm, cd = fx.NPC_AMBER, fx.NPC_KAEYA, fx.NPC_PAIMON, "QUEST_COND_ANECDOTE_STATE_EQUALS"
    bc_r = (("QUEST_COND_OTHER", ["999", "1"]), (cd, ["7701", "1"]), (cd, ["bad", "1"]))
    bcs = [fx.row("OBF_T OBF_P", r) for r in (*bc_r, (cd, ["7701", "2"]))]
    tk_k = "id questId initDialog loadType OBF_NPC_ID OBF_BC"
    tr.append(fx.row(tk_k, (91001, 0, 95001, "TALK_STORYBOARD", [a, 0, a, k], bcs)))
    tr.append(fx.row(tk_k, (91002, 0, 0, "TALK_NORMAL_QUEST", [pm], [])))
    files["ExcelBinOutput/TalkExcelConfigData.json"] = fx.j(tr)
    qp, qep = f"BinOutput/Quest/{fx.MQ_AQ_START}.json", f"BinOutput/Quest/{fx.MQ_AQ_END}.json"
    qd, qed = json.loads(files[qp]), json.loads(files[qep])
    fs = {str(a): [88001, 88002], str(k): [], str(pm): [88003]}
    qd["OBF_FREESTYLE"] = fs | {"0": [88004], "non_numeric": [88005]}
    qd["subQuests"][0]["OBF_EXCL"], qd["talks"][0]["OBF_TALK_NPC"] = [k, 0, k], [a, pm]
    qed["OBF_FREESTYLE"] = {str(a): [88006], str(k): [88007], str(pm): []}
    files[qp], files[qep] = fx.j(qd), fx.j(qed)
    cp = f"BinOutput/CodexQuest/{fx.MQ_AQ_START}.json"
    cxd = json.loads(files[cp])
    cxd["subQuests"][0]["items"][0] |= {"OBF_IT": "SingleDialogGender", "OBF_ST": {"OBF_TT": 0}}
    it1 = {"OBF_IT": "SingleDialog", "OBF_ST": {"OBF_TT": "SpeakerPlayer"}}
    cxd["subQuests"][0]["items"][1] |= it1
    files[cp] = fx.j(cxd)
    it_k = "itemId nextItemId OBF_IT OBF_ST dialogs"
    it = fx.row(it_k, (1, 0, "SingleDialog", {"OBF_TT": 0}, [{"soundId": 50021}]))
    cx_e = {
        "mainQuestId": fx.MQ_AQ_END,
        "subQuests": [{"subQuestTitle": {"textId": fx.TM_SQ_DESC}, "items": [it]}],
    }
    files[f"BinOutput/CodexQuest/{fx.MQ_AQ_END}.json"] = fx.j(cx_e)
    s = fx.snap(files, "7.3.50")
    fm, _ = sr.resolve_snapshot_schema(s, config=fx.LOW_SCHEMA_CFG)
    r = s.primary_reader
    raw = ex.extract_raw_dialogue_snapshot(r, r, fm, version_label="7.3.50")
    qb = raw.quest_binoutputs[fx.MQ_AQ_START]
    assert qb.freestyle_npc_ids == (a, k, pm) and qb.subquests[0].exclusive_npc_ids == (k,)
    assert qb.talks[0].npc_ids == (a, pm)
    te = {lk.talk_id: lk for lk in raw.talk_excel_links}
    assert te[91001].target_id is None and te[91001].npc_ids == (a, k)
    assert te[91001].anecdote_cond_ids == (7701,)
    assert te[91002].npc_ids == (pm,) and te[91002].anecdote_cond_ids == ()
    cs, ce = raw.codex_quests[fx.MQ_AQ_START], raw.codex_quests[fx.MQ_AQ_END]
    assert cs.has_player and cs.has_mate and not ce.has_player and not ce.has_mate


def test_merge_rel_authoritative_same_path_node_level_and_textmap_changes() -> None:
    t_r1 = _qt(701701, (1001, 5001, "1001", (1002,)), (1002, 5002, "1002"), tt="QUEST")
    t_r2 = _qt(7766604, (2001, 5003, "1001", (2002,)), (2002, 5004, "1002"), tt="QUEST")
    t_r3 = _qt(88888, (8001, 5005), d="FreeGroup", tt="FREE")
    rq70 = _qb(7017, _QL(701701, 1001), subquests=(dlg.sub(701701),))
    rq77 = _qb(77666, _QL(7766604, 2001), subquests=(dlg.sub(7766601),))
    r_qs, r_np = ((7017, "AQ", 101, 1), (77666, "WQ", 102, 1)), ((1001, 10), (1002, 20), (1005, 50))
    ch1 = {1: dm.RawChapter(1, style="CHAPTER_STYLE_TYPE_AQ", title_hash=100)}
    rem = (dm.RawReminder(6001, speaker_hash=10, content_hash=5007),)
    gd1 = (_n((9001, 5006)),)
    ex_r: dict[str, object] = {"chapters": ch1, "global_dialog_nodes": gd1, "reminders": rem}
    rel_raw = _snap("7.3", r_np, r_qs, (rq70, rq77), (t_r1, t_r2, t_r3), **ex_r)
    s77 = (dlg.sub(7766601, 99), dlg.sub(7766602, 2))
    q77 = _qb(77666, _QL(7766604, 2001), _QL(7766605, 2010), subquests=s77)
    n77 = ((2001, 5003, "1005", (2002,)), (2002, 5004, "1005", (2003,)), (2003, 5008, "1003"))
    b1 = _qt(701701, (1001, 5001, "1005", (1002,)), (1002, 5002, "1005"), tt="QUEST")
    b2 = _qt(701701, (1001, 5001), (1099, 5099), d="FreeGroup", tt="FREE", r="1005")
    b_t = (b1, b2, _qt(7766604, *n77, tt="QUEST"), _qt(7900001, (3001, 5009, "1003"), tt="QUEST"))
    b_qs = ((7017, "AQ", 101, 99), (77666, "WQ", 102, 1), (79000, "WQ", 103, 99))
    b_qbs = (q77, _qb(79000, _QL(7900001, 3001)))
    ex_b: dict[str, object] = {
        "chapters": {99: dm.RawChapter(99, style="CHAPTER_STYLE_TYPE_AQ", title_hash=199)},
        "global_dialog_nodes": (_n((9002, 5010, "1003")),),
    }
    beta_raw = _snap("7.3.50", ((1003, 30),), b_qs, b_qbs, b_t, **ex_b)
    merged = dl.merge_rel_and_beta_raw_dialogue(rel_raw, beta_raw)
    prov = merged.provenance
    assert prov == _prov({79000}, {7766605, 7900001}, {2003, 3001, 9002})
    assert merged.raw.quests[7017].chapter_id == 1
    by_id = {t.talk_id: t for t in merged.raw.ordinary_talks}
    assert 88888 in by_id and sum(t.talk_id == 701701 for t in merged.raw.ordinary_talks) == 1
    exp_70 = [(1001, "1001"), (1002, "1002")]
    assert [(n.id, n.talk_role_id) for n in by_id[701701].dialog_list] == exp_70
    exp_77 = [(2001, "1001"), (2002, "1002"), (2003, "1003")]
    assert [(n.id, n.talk_role_id) for n in by_id[7766604].dialog_list] == exp_77
    q77_s = merged.raw.quest_binoutputs[77666].subquests
    assert [(s.sub_id, s.order) for s in q77_s] == [(7766601, 1), (7766602, 2)]
    tm_c, tm_e = _tm(
        "10:安柏/Amber|20:凯亚/Kaeya|30:迪卢克/Diluc|50:派蒙/Paimon|100:第一章/Chapter I|"
        "101:旧任务/Old Quest|102:原地追加任务/In-Place Append Quest|103:新任务/New Quest|"
        "199:新章/New Chapter|5001:修改后的文本/Modified Text|5003:旧行A/Old Line A|"
        "5004:旧行B/Old Line B|5005:保留的自由对话池/Preserved Free Pool|"
        "5006:保留的全局对话/Preserved Global|5007:保留的提示/Preserved Reminder|"
        "5008:原地追加的新行/Appended In-Place Line|5009:新任务对白/New Quest Line|"
        "5010:新增全局对白/New Global Line"
    )
    dc, de = {k: int(k) + 100_000 for k in tm_c}, {k: int(k) + 200_000 for k in tm_e}
    b_fn = asm.build_dialogue_snapshot
    built = b_fn(merged.raw, dc, de, None, None, tm_c, tm_e, beta_provenance=prov)
    spks = {s.speaker_id: s.name_en for s in built.speakers}
    lines = {ln.dialog_node_id: ln for ln in built.dialogue_lines}
    assert 1001 in lines and lines[1001].doc_id_chs == 105_001
    assert spks[lines[1001].speaker_id or 0] == "Amber"
    assert 1002 not in lines and 1099 not in lines and 2003 in lines
    assert spks[lines[2003].speaker_id or 0] == "Diluc" and {8001, 9001, 9002} <= set(lines)
    colls = {c.collection_id: c for c in built.collections}
    assert colls["quest:7017"].redacted_line_count == 0
    assert colls["quest:77666"].line_count == 3 and colls["talk_type:NARRATOR"].line_count == 1


def test_merge_standalone_beta_when_rel_raw_is_none() -> None:
    q5, t5 = _qb(500, _QL(50001, npc_ids=(1001,))), _qt(50001, (500010, 999999), r="1005")
    an = {700: dm.RawAnecdote(700, storyboard_ids=(7001,))}
    beta_raw = _snap("7.3.50", ((1001, 10),), ((500, "WQ", 11),), (q5,), (t5,), anecdotes=an)
    merged = dl.merge_rel_and_beta_raw_dialogue(None, beta_raw)
    assert merged.raw == beta_raw and merged.provenance == _prov({500}, {50001}, {500010}, {700})
    tm_s = "10:安柏/Amber|11:独立测试服任务/Standalone Beta Quest"
    built = _asm(merged.raw, tm_s, p=merged.provenance)
    c500 = {c.collection_id: c for c in built.collections}["quest:500"]
    assert (c500.line_count, c500.redacted_line_count) == (0, 1) and built.dialogue_lines == []
    assert len(built.speakers) == 1
    assert (built.speakers[0].name_en, built.speakers[0].line_count) == ("Amber", 0)


def test_redacted_full_beta_quest_all_five_metadata_sources_and_zero_count_speakers() -> None:
    sq, dl9 = (dlg.sub(900101, exclusive_npc_ids=(1004,)),), (_n((90019, 777003, "1005")),)
    ql9 = _QL(900101, 90011, npc_ids=(1001,))
    q9 = _qb(9001, ql9, subquests=sq, freestyle_npc_ids=(1003,), dialog_list=dl9)
    n9 = ((90011, 777001, "1005", (90012,)), (90012, None, "1005", (90013,)))
    t9 = _qt(900101, *n9, (90013, 777002, "1005"))
    npcs = ((1001, 11), (1002, 12), (1003, 13), (1004, 14), (1005, 15))
    qs = ((100, "AQ", 21, 500), (9001, "AQ", 22, 500))
    qbs, tks = (_qb(100, _QL(10001, 1001)), q9), (_qt(10001, (1001, 5001)), t9)
    ch5 = {500: dm.RawChapter(500, style="CHAPTER_STYLE_TYPE_AQ", title_hash=20)}
    tl = (_TL(900101, 9001, load_type="TALK_NORMAL_QUEST", npc_ids=(1002,)),)
    cx = {9001: dm.RawCodexQuest(9001, has_player=True, has_mate=True)}
    raw = _snap("7.3.50", npcs, qs, qbs, tks, chapters=ch5, talk_excel_links=tl, codex_quests=cx)
    tm_s = (
        "11:安柏/Amber|12:凯亚/Kaeya|13:迪卢克/Diluc|14:琴/Jean|15:派蒙/Paimon|"
        "20:测试章/Test Chapter|21:已发布任务/Released Quest|"
        "22:被隐藏的新任务/Redacted Quest|5001:正常对白/Normal line"
    )
    prov = _prov({9001}, {900101}, {90011, 90012, 90013, 90019})
    built = _asm(raw, tm_s, [5001], p=prov, s=_SUBS)
    colls = {c.collection_id: c for c in built.collections}
    c9, c1 = colls["quest:9001"], colls["quest:100"]
    assert (c9.line_count, c9.conversation_count, c9.redacted_line_count) == (0, 0, 3)
    assert (c1.line_count, c1.redacted_line_count) == (1, 0)
    assert built.chapters[0].redacted_line_count == 3
    assert [c.collection_id for c in built.conversations] == ["quest:100"]
    assert [ln.collection_id for ln in built.dialogue_lines] == ["quest:100"]
    q9_csc = _csc(built, "quest:9001")
    assert {n for n, _, _ in q9_csc} == {"Amber", "Kaeya", "Diluc", "Jean", "Traveler", "Twin"}
    assert all(cnt == 0 and fb for _, cnt, fb in q9_csc)
    by_en = {s.name_en: s for s in built.speakers}
    assert "Paimon" not in by_en and by_en["Amber"].line_count == 1
    for name in ("Kaeya", "Diluc", "Jean", "Traveler", "Twin"):
        r = by_en[name]
        assert (r.line_count, r.override_line_count, r.title_line_count) == (0, 0, 0)
    rel = _asm(raw, tm_s, [5001], s=_SUBS)
    assert all(c.redacted_line_count == 0 for c in rel.collections)
    assert all(ch.redacted_line_count == 0 for ch in rel.chapters)
    assert all(not c.is_metadata_fallback for c in rel.collection_speaker_counts)


def test_redacted_mixed_beta_quest_ignores_legacy_rel_gaps_and_uses_strict_dropped_talk_cast() -> (
    None
):
    sq = (dlg.sub(7614201, exclusive_npc_ids=(1006,)),)
    lk1, lk2 = _QL(7614201, 8001, npc_ids=(1004,)), _QL(7614202, 9001, npc_ids=(1001, 1002))
    q76 = _qb(76142, lk1, lk2, subquests=sq, freestyle_npc_ids=(1004,))
    tks = (
        _qt(7600001, (7001, 5001), (7002, 999001)),
        _qt(7614201, (8001, 5002, "1001", (8002,)), (8002, 5003), (8003, 999002)),
        _qt(7614202, (9001, 999003), (9002, 999004), (9003, 999005), r="1005"),
    )
    npcs = ((1001, 11), (1002, 12), (1003, 13), (1004, 14), (1006, 16))
    qbs = (_qb(76000, _QL(7600001, 7001, npc_ids=(1004,))), q76)
    tl = (_TL(7614202, 76142, load_type="TALK_NORMAL_QUEST", npc_ids=(1003,)),)
    cx = {76142: dm.RawCodexQuest(76142, has_player=True, has_mate=True)}
    qs = ((76000, "WQ", 20), (76142, "WQ", 21))
    raw = _snap("7.3.50", npcs, qs, qbs, tks, talk_excel_links=tl, codex_quests=cx)
    tm_s = (
        "11:安柏/Amber|12:凯亚/Kaeya|13:迪卢克/Diluc|14:琴/Jean|16:丽莎/Lisa|"
        "20:纯旧任务/Legacy Quest|21:混合任务/Mixed Quest|"
        "5001:旧行1/Legacy 1|5002:旧行2/Legacy 2|5003:旧行3/Legacy 3"
    )
    prov = _prov(t={7614202}, n={9001, 9002, 9003})
    built = _asm(raw, tm_s, [5001, 5002, 5003], p=prov, s=_SUBS)
    colls = {c.collection_id: c for c in built.collections}
    assert colls["quest:76000"].redacted_line_count == 0
    assert (colls["quest:76142"].line_count, colls["quest:76142"].redacted_line_count) == (2, 3)
    q_csc = _csc(built, "quest:76142")
    assert {n: c for n, c, fb in q_csc if not fb} == {"Amber": 2}
    assert {n: c for n, c, fb in q_csc if fb} == {"Kaeya": 0, "Diluc": 0}


def test_redacted_withheld_anecdote_unlinked_talks_activity_and_global_dialog() -> None:
    t1 = _qt(880101, (88011, 990001), (88012, 990002), d="Storyboard", tt="STORYBOARD", r="1005")
    t2 = _qt(880201, (88021, 5001), (88022, 990003, "1005"), d="Storyboard", tt="STORYBOARD")
    t3 = _qt(50101, (50111, 990004), (50112, 990005), d="Activity", tt="ACTIVITY", r="1005")
    t4 = _qt(99001, (99101, 990006), (99102, 990007), d="FreeGroup", tt="FREE", r="1005")
    lks = (
        _TL(880101, load_type="TALK_STORYBOARD", npc_ids=(1002,), anecdote_cond_ids=(8801,)),
        _TL(880201, load_type="TALK_STORYBOARD", npc_ids=(1002,), anecdote_cond_ids=(8802,)),
        _TL(50101, 501, load_type="TALK_ACTIVITY", npc_ids=(1001,)),
    )
    ex_w: dict[str, object] = {
        "talk_excel_links": lks,
        "activities": {501: dm.RawActivity(501, 20)},
        "global_dialog_nodes": tuple(_n((70001 + i, 990008 + i, "1005")) for i in range(3)),
    }
    raw = _snap("7.3.50", ((1001, 11), (1002, 12)), (), (), (t1, t2, t3, t4), **ex_w)
    tm_s = "11:安柏/Amber|12:凯亚/Kaeya|20:活动名称/Event Name|5001:非隐藏对白/Visible line"
    bn = {88011, 88012, 88021, 88022, 50111, 50112, 99101, 99102, 70002, 70003}
    built = _asm(raw, tm_s, [5001], p=_prov(t={880101, 880201, 50101, 99001}, n=bn))
    colls = {c.collection_id: c for c in built.collections}
    assert "anecdote:8801" in colls and "anecdote:8802" not in colls
    anec, act = colls["anecdote:8801"], colls["activity_talk:501"]
    assert (anec.kind, anec.source_id, anec.title_chs, anec.title_en) == ("anecdote", 8801, "", "")
    assert (anec.line_count, anec.redacted_line_count) == (0, 2)
    assert [(n, fb) for n, _, fb in _csc(built, "anecdote:8801")] == [("Kaeya", True)]
    assert (act.line_count, act.redacted_line_count) == (0, 2)
    assert dm.ActivityLinkRecord(501, "activity_talk", "activity_talk:501") in built.activity_links
    assert colls["talk_type:NARRATOR"].redacted_line_count == 2
    assert colls["global_dialog"].redacted_line_count == 2
    assert [(n, fb) for n, _, fb in _csc(built, "activity_talk:501")] == [("Amber", True)]
    pools = ("talk_type:NARRATOR", "global_dialog")
    assert not any(
        c.collection_id in pools and c.is_metadata_fallback for c in built.collection_speaker_counts
    )


def test_multi_beta_changelog_diff_unchanged_expanded_and_unredacted() -> None:
    npcs = ((1001, 11), (1002, 12), (1003, 13))
    tm_s = (
        "11:安柏/Amber|12:凯亚/Kaeya|13:迪卢克/Diluc|21:未变隐藏任务/Unchanged Redacted|"
        "22:新增隐藏行任务/Expanded Redacted|23:解禁任务/Unredacted Quest|"
        "24:全新隐藏任务/Brand New Redacted|70001:已有台词/Existing line|"
        "80005:解禁第一句/Unredacted line 1|80006:解禁第二句/Unredacted line 2"
    )
    q90, t90 = _qb(9000, _QL(90001, npc_ids=(1001,))), _qt(90001, (9001, 70001))
    rel_raw = _snap("7.3", npcs, ((9000, "WQ", 21),), (q90,), (t90,))
    base = dl.build_dialogue_baseline(rel_raw, valid_text_hashes=frozenset({70001}))
    assert base.bounded_collection_ids == frozenset({"quest:9000"})
    assert base.dialog_text_keys == {9001: "70001"}
    qb_s = ((9100, 91001, (1002,)), (9200, 92001, (1002, 1001)), (9300, 93001, (1003,)))
    qbs = (q90, *(_qb(q, _QL(t, npc_ids=ns)) for q, t, ns in (*qb_s, (9400, 94001, (1002,)))))
    tks = (
        t90,
        _qt(91001, (9101, 80001), (9102, 80002)),
        _qt(92001, (9201, 80003), (9202, 80004), (9203, 80009)),
        _qt(93001, (9301, 80005, "1003", (9302,)), (9302, 80006, "1003")),
        _qt(94001, (9401, 80010), (9402, 80011)),
    )
    qs = ((9000, "WQ", 21), (9100, "WQ", 21), (9200, "WQ", 22), (9300, "WQ", 23), (9400, "WQ", 24))
    curr = dl.merge_rel_and_beta_raw_dialogue(rel_raw, _snap("7.3.51", npcs, qs, qbs, tks))
    built = _asm(curr.raw, tm_s, [70001, 80005, 80006], base, curr.provenance)
    cl_c = {c.collection_id: c for c in built.changelog_collections}
    assert "quest:9000" not in cl_c and cl_c["quest:9100"] == _cl("quest:9100", red=2)
    assert cl_c["quest:9200"] == _cl("quest:9200", red=3)
    assert cl_c["quest:9300"] == _cl("quest:9300", new=2)
    assert cl_c["quest:9400"] == _cl("quest:9400", red=2)
    sp = {s.speaker_id: s.name_en for s in built.speakers}
    cs: dict[str, list[tuple[str, int, bool]]] = {}
    for r in built.changelog_speakers:
        it = (sp[r.speaker_id], r.new_line_count_en, r.is_metadata_fallback)
        cs.setdefault(r.collection_id, []).append(it)
    assert "quest:9000" not in cs
    assert sorted(cs["quest:9200"]) == [("Amber", 0, True), ("Kaeya", 0, True)]
    assert cs["quest:9300"] == [("Diluc", 2, False)] and cs["quest:9400"] == [("Kaeya", 0, True)]
    assert decode_msgpack(encode_msgpack(base), dm.DialogueBaselineSnapshot) == base
    assert decode_msgpack(encode_msgpack(built), dm.DialogueBuildResult) == built


def test_read_channel_doc_ids_filters_by_channel_and_text_source() -> None:
    lc, le, tm, sub = bm.LOCALE_CHS, bm.LOCALE_EN, bm.TEXT_SOURCE_TEXTMAP, bm.TEXT_SOURCE_SUBTITLE
    rows = [
        (10, lc, tm, "a", "100", 0, 1, 0, 1),
        (11, lc, tm, "b", "100", 1, 0, 1, 0),
        (12, le, tm, "c", "100", 0, 1, 1, 1),
        (20, lc, sub, "s1", "Intro", 0, 1, 1, 1),
        (21, le, sub, "s2", "BetaSub", 1, 0, 1, 0),
    ]
    dts = [(i, l_, s, tx, "", 1) for i, l_, s, tx, *_ in rows]
    trs = [
        (
            i,
            l_,
            s,
            k,
            1,
            bm.pack_record_meta(
                pair_first_seen_seq=v,
                in_latest_rel=bool(r),
                in_latest_beta=bool(b),
                has_rel=bool(hr),
            ),
        )
        for i, l_, s, _, k, v, r, b, hr in rows
    ]
    with closing(sqlite3.connect(":memory:")) as conn:
        for ddl in TEXT_TABLES_DDL:
            conn.execute(ddl)
        conn.execute("INSERT INTO version_spans VALUES (1, 0, 0, 0, 1, 7, 7, X'01')")
        conn.executemany("INSERT INTO distinct_texts VALUES (?, ?, ?, ?, ?, ?)", dts)
        conn.executemany("INSERT INTO text_records VALUES (?, ?, ?, ?, ?, ?)", trs)
        assert dp.read_channel_doc_ids(conn, "REL", tm) == {"CHS": {"100": 10}, "EN": {"100": 12}}
        assert dp.read_channel_doc_ids(conn, "BETA", tm) == {"CHS": {"100": 11}, "EN": {"100": 12}}
        assert dp.read_channel_doc_ids(conn, "REL", sub) == {"CHS": {"Intro": 20}, "EN": {}}
        exp_bs = {"CHS": {"Intro": 20}, "EN": {"BetaSub": 21}}
        assert dp.read_channel_doc_ids(conn, "BETA", sub) == exp_bs


def test_multi_channel_pipeline_walkback_reuse_and_preassembly_parity(tmp_path: Path) -> None:
    rel_cfg, b1, b_dir, b_sh, sn = _setup_repos(tmp_path, extra=True)
    rel_d, b50_d = _dmaps(sn["7.2"]), _dmaps(sn["7.2.50"])
    ex_tl, ex_sp = dp.extract_all_dialogue_stages, dp.extract_all_dialogue_stages_from_specs
    with build_timeline((rel_cfg, b1)) as tl:
        s1 = tmp_path / "s1"
        _rs(tl, s1, 1)
        specs = dp.resolve_dialogue_channel_specs(tl)
        assert specs.rel_latest and specs.rel_previous and specs.beta_latest
        assert decode_msgpack(encode_msgpack(specs), dm.MultiChannelDialogueSpecs) == specs
        st_d = ex_tl(tl, schemas=s1, substitutions=_SUBS, preassemble=False, max_workers=1)
        st_p = ex_sp(specs, schemas=s1, substitutions=_SUBS, preassemble=True, max_workers=1)
        assert set(st_d) == {"REL", "BETA"} and st_d["BETA"].previous_baseline is not None
        assert st_d["BETA"].previous_baseline.version == "7.2"
        assert st_p["BETA"].prebuilt_result is not None
        docs: dict[Channel, _DM] = {"REL": rel_d, "BETA": b50_d}
        direct = {ch: _asmb(st_d[ch], docs[ch], rel_d if ch == "BETA" else None) for ch in CHANNELS}
        for ch in CHANNELS:
            assert _asmb(st_p[ch], docs[ch], rel_d if ch == "BETA" else None) == direct[ch]
        b_cl = {c.collection_id: c for c in direct["BETA"].changelog_collections}
        assert b_cl["quest:9001"] == _cl("quest:9001", red=1)
    b_cm = {"7.2.50": b_sh[0], "7.2.51": b_sh[1], "7.2.52": b_sh[2]}
    with build_timeline((rel_cfg, _src("beta-primary", "BETA", b_dir, b_cm))) as tl_m:
        sm_d = tmp_path / "sm"
        _rs(tl_m, sm_d, 1)
        sp_m = dp.resolve_dialogue_channel_specs(tl_m)
        assert sp_m.rel_latest and sp_m.beta_latest and sp_m.beta_latest.version_label == "7.2.52"
        st_m = ex_sp(sp_m, schemas=sm_d, substitutions=_SUBS, preassemble=True, max_workers=1)
        b_res = _asmb(st_m["BETA"], _dmaps(sn["7.2.52"]), rel_d)
        assert b_res.previous_version == "7.2"
        cl_m = {c.collection_id: c for c in b_res.changelog_collections}
        assert cl_m["quest:9001"] == _cl("quest:9001", new=1)
        assert cl_m["quest:9002"] == _cl("quest:9002", red=1)
    nd = tmp_path / "rel_no_dlg"
    nd_f = fx.build_snapshot_files("7.2", include_dialogue=False)
    nd_sha = fx.make_git_repo(nd, [("REL 7.2 no dlg", nd_f)])
    with build_timeline((_src("rel-current", "REL", nd, {"7.2": nd_sha[0]}), b1)) as tl_bo:
        sbo = tmp_path / "sbo"
        _rs(tl_bo, sbo, 1)
        sp_bo = dp.resolve_dialogue_channel_specs(tl_bo)
        assert sp_bo.rel_latest is None and sp_bo.beta_latest is not None
        st_bo = ex_tl(tl_bo, schemas=sbo, substitutions=_SUBS, preassemble=True)
        assert set(st_bo) == {"BETA"} and st_bo["BETA"].previous_baseline is None
        assert st_bo["BETA"].beta_provenance is not None
        r_bo = _asmb(st_bo["BETA"], b50_d)
        c9 = {c.collection_id: c for c in r_bo.collections}["quest:9001"]
        assert (c9.line_count, c9.redacted_line_count) == (0, 1)
        assert r_bo.changelog_collections == []


def test_baseline_captures_quest_dialog_text_keys_and_canonicalizes_monolingual_fallback() -> None:
    npcs = ((1001, 11), (1002, 12), (1003, 13))
    tm_s = (
        "11:安柏/Amber|12:凯亚/Kaeya|13:凯亚/|20:辅助任务/Helper Quest|"
        "21:内嵌任务/Embedded Quest|5001:凯亚双语对白/Kaeya bilingual line|"
        "5002:安柏内嵌对白/Amber embedded line"
    )
    q100, t100 = _qb(100, _QL(10001, 1001)), _qt(10001, (1001, 5001, "1002"))
    qs, dl2 = ((100, "WQ", 20), (200, "WQ", 21)), (_n((2001, 5002)),)
    raw_rel = _snap("7.3", npcs, qs, (q100, _qb(200, dialog_list=dl2)), (t100,))
    base = dl.build_dialogue_baseline(raw_rel, valid_text_hashes=frozenset({5001, 5002}))
    assert base.dialog_text_keys == {1001: "5001", 2001: "5002"}
    q200 = _qb(200, _QL(20001, npc_ids=(1001, 1003)), dialog_list=dl2)
    t200 = _qt(20001, (20091, 999001), (20092, 999002), r="1005")
    raw_cur = _snap("7.3.51", npcs, qs, (q100, q200), (t100, t200))
    built = _asm(raw_cur, tm_s, [5001, 5002], base, _prov(t={20001}, n={20091, 20092}))
    cl2 = {c.collection_id: c for c in built.changelog_collections}["quest:200"]
    assert cl2.redacted_line_count == 2
    by_id = {s.speaker_id: (s.name_chs, s.name_en) for s in built.speakers}
    fb = [
        by_id[r.speaker_id]
        for r in built.changelog_speakers
        if r.collection_id == "quest:200" and r.is_metadata_fallback
    ]
    assert fb == [("凯亚", "Kaeya")]


def test_patch_preassembled_computes_changelog_on_late_baseline_with_redacted_collections() -> None:
    q9, t9 = _qb(9001, _QL(900101, npc_ids=(1001,))), _qt(900101, (90011, 888001), r="1005")
    raw = _snap("7.3.50", ((1001, 11),), ((9001, "WQ", 21),), (q9,), (t9,))
    tm_c, tm_e = _tm("11:安柏/Amber|21:隐藏任务/Redacted Quest")
    prov = _prov({9001}, {900101}, {90011})
    late = dm.DialogueBaselineSnapshot("7.3", frozenset(), frozenset())
    p_fn, f_fn = asm.build_preassembled_dialogue_snapshot, asm.patch_preassembled_dialogue_result
    pre = p_fn(
        raw,
        valid_text_hashes=frozenset(),
        raw_textmap_chs=tm_c,
        raw_textmap_en=tm_e,
        beta_provenance=prov,
    )
    patched = f_fn(pre, ("888001",), {}, {}, previous_baseline=late)
    assert patched is not None
    state = dm.DialogueExtractionState(raw, tm_c, tm_e, {}, {}, late, prov, (), pre, ("888001",))
    assembled = _asmb(state, {"CHS": {}, "EN": {}})
    assert assembled == patched and assembled.previous_version == "7.3"
    assert assembled.changelog_collections == [_cl("quest:9001", red=1)]
    assert len(assembled.changelog_speakers) == 1
    assert assembled.changelog_speakers[0].is_metadata_fallback


def test_mixed_beta_only_quest_counts_only_beta_only_nodes_and_codex_dedups_linked_talk() -> None:
    it = dm.RawCodexItem(1, dialogs=(dm.RawCodexDialog(9601),))
    cx = dm.RawCodexQuest(9600, (dm.RawCodexSubquest(items=(it,)),))
    dl95 = (_n((9511, 770001, "1005")), _n((9512, 770002, "1005")))
    qbs = (_qb(9500, _QL(95001, 9501), dialog_list=dl95), _qb(9600, _QL(96001)))
    tks = (
        _qt(95001, (9501, 5001, "1001"), (9502, 770003, "1005"), (9503, 770004, "1005")),
        _qt(96001, (9601, 770005), r="1005"),
        _qt(96002, (9601, 770005), (9602, 770006), d="Npc", tt="FREE", r="1005"),
    )
    qs = ((9500, "WQ", 21), (9600, "WQ", 22))
    raw = _snap("7.3.50", ((1001, 11),), qs, qbs, tks, codex_quests={9600: cx})
    tm_s = (
        "11:安柏/Amber|21:混合新任务/Mixed New Quest|"
        "22:图鉴去重任务/Codex Dedup Quest|5001:有效行/Valid"
    )
    prov = _prov({9500, 9600}, {95001, 96001, 96002}, {9501, 9503, 9512, 9601, 9602})
    colls = {c.collection_id: c for c in _asm(raw, tm_s, [5001], p=prov).collections}
    assert (colls["quest:9500"].line_count, colls["quest:9500"].redacted_line_count) == (1, 2)
    assert colls["quest:9600"].redacted_line_count == 1
    assert colls["talk_type:OTHER"].redacted_line_count == 2


def test_redacted_talks_dedup_exact_subset_and_interaction_ordering() -> None:
    sq1 = dlg.sub(970001, 1, desc_hash=31, finish_talks=(970010,))
    s2_b = dlg.sub(970002, 2, desc_hash=32, finish_talks=(970002,))
    sq2 = msgspec.structs.replace(s2_b, show_type="QUEST_HIDDEN")
    ia_k, bc = "QuestDialogue/AQ/Test_9700/Q97000101", dlg.bc
    lks = (
        _QL(970001, 970101, begin_conds=(bc(970001),)),
        _QL(97000101, 970121, perform_cfg=ia_k, begin_conds=(bc(970001),)),
        _QL(970002, 970201, begin_conds=(bc(970002),)),
        _QL(970003, 970201, begin_conds=(bc(970003),)),
        _QL(970010, 970301),
    )
    q97 = _qb(9700, *lks, subquests=(sq1, sq2, dlg.sub(970003, 3, desc_hash=33)))
    t1 = _qt(970001, (970101, 880101, "1001", (970102,)), (970102, 880102))
    t2 = _qt(97000101, (970121, 880121), (970101, 880101, "1001", (970102,)), (970102, 880102))
    tks = (t1, t2, _qt(970002, (970201, 880201)), _qt(970003, (970201, 880201)))
    tks += (_qt(970010, (970301, 34)), _qt(970011, (970301, 34), (970302, 880302)))
    g = (((970101, False), (970102, False), (970121, False)),)
    ex_i: dict[str, object] = {
        "talk_excel_links": (_TL(970011, 9700, init_dialog=970301),),
        "interaction_infos": {ia_k: dm.RawInterActionInfo(groups=g)},
    }
    raw = _snap("7.3.51", ((1001, 11),), ((9700, "AQ", 21),), (q97,), tks, **ex_i)
    tm_s = (
        "11:安柏/Amber|21:测试/Test|31:步骤一/Step 1|"
        "32:隐藏/Hidden|33:步骤三/Step 3|34:可见台词/Visible line"
    )
    bt, bn = {970001, 97000101, 970002, 970003}, {970101, 970102, 970121, 970201, 970302}
    built = _asm(raw, tm_s, [34], p=_prov({9700}, bt, bn))
    q_rt = [t for t in built.redacted_talks if t.collection_id == "quest:9700"]
    exp = [(97000101, 970001, 3), (970003, 970003, 1), (970011, 970001, 1)]
    assert [(t.talk_id, t.subquest_id, t.line_count) for t in q_rt] == exp
    rid = q_rt[0].redacted_talk_id
    sup = [ln.dialog_node_id for ln in built.redacted_lines if ln.redacted_talk_id == rid]
    assert sup == [970101, 970102, 970121]


def test_shared_executor_preloaded_boot_and_in_place_patch_parity(tmp_path: Path) -> None:
    rel_cfg, beta_cfg, _, _, sn = _setup_repos(tmp_path)
    prev_rel = _dmaps(sn["7.1"])
    docs: dict[Channel, _DM] = {"REL": _dmaps(sn["7.2"]), "BETA": _dmaps(sn["7.2.50"])}
    ex_sp = dp.extract_all_dialogue_stages_from_specs
    with build_timeline((rel_cfg, beta_cfg)) as tl:
        sub = tuple(s for s in (tl.latest_rel, tl.latest_beta) if s is not None)
        b_fn = sr.resolve_core_active_schemas_with_boot
        boot = b_fn(tl, out_dir=tmp_path / "boot", config=fx.LOW_SCHEMA_CFG, snapshots=sub)
        specs = dp.resolve_dialogue_channel_specs(tl)
        d_dir, s_dir = tmp_path / "s_def", tmp_path / "s_shr"
        d_m = _rs(tl, d_dir, 1)
        d_st = ex_sp(specs, schemas=d_m, substitutions=_SUBS, preassemble=True, max_workers=2)
        with spawn_executor(2) as pool:
            s_m = _rs(tl, s_dir, boot=boot, pool=pool)
            s_st = ex_sp(
                specs,
                schemas=s_m,
                substitutions=_SUBS,
                preassemble=True,
                executor=pool,
                preloaded_boot=boot,
            )
            assert pool.submit(int, "7").result() == 7
        for fname in sorted(p.name for p in d_dir.glob("*.json")):
            assert (s_dir / fname).read_bytes() == (d_dir / fname).read_bytes()
        for ch in CHANNELS:
            bt = prev_rel if ch == "REL" else docs["REL"]
            d_out, st = _asmb(d_st[ch], docs[ch], bt), s_st[ch]
            assert st.prebuilt_result is not None and _patch(st, docs[ch], bt) == d_out
            orig = st.prebuilt_result.dialogue_lines
            assert _patch(st, {"CHS": {}, "EN": {}}, ip=True) is None
            assert all(ln.doc_id_chs is None and ln.doc_id_en is None for ln in orig)
            ip = _patch(st, docs[ch], bt, ip=True)
            assert ip == d_out and ip is not None and ip.dialogue_lines is orig
