from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from contextlib import closing
from functools import partial
from pathlib import Path
from types import MappingProxyType
from typing import Literal

import anyio
import msgspec
from litestar.testing import AsyncTestClient

from homodgcat import query as q
from homodgcat.bundle import models as bm
from homodgcat.dialogue import assembler as asm
from homodgcat.dialogue import dedup_link as dl
from homodgcat.dialogue import extractors as ex
from homodgcat.dialogue import models as dm
from homodgcat.dialogue import ordering
from homodgcat.dialogue import speakers as spk
from homodgcat.dialogue import voice as dv
from homodgcat.pipeline.builder import build_bundle
from homodgcat.schemas import models as sm

from . import _dlg_fixtures as dlg
from . import _fixtures as fx
from . import _web_helpers as wh

type _IM = dict[str, int]
type _SM = dict[str, str]
type _SO = str | None
type _IT = tuple[int, ...]
type _Loc = Literal["CHS", "EN"]


def _kv(s: str) -> _SM:
    out: _SM = {}
    for x in s.split("|"):
        k, _, v = x.partition(":")
        out[k] = v
    return out


_SK = _kv(
    "n:npcs|ch:chapters|ac:activities|q:quests|an:anecdotes|qb:quest_binoutputs|"
    "sb:storyboard_group_links|t:ordinary_talks|gd:global_dialog_nodes|r:reminders|"
    "ii:inactive_talk_ids|ip:inactive_talk_paths"
)


def _snap(v: str, *parts: Mapping[str, object], **kw: object) -> dm.RawDialogueSnapshot:
    d: dict[str, object] = {"version": v}
    for p in (*parts, kw):
        for k, val in p.items():
            d[_SK.get(k, k)] = val
    return msgspec.convert(d, dm.RawDialogueSnapshot)


def _tm(spec: str) -> tuple[_SM, _SM]:
    ps: dict[int | str, tuple[str, str]] = {}
    for k, rest in _kv(spec).items():
        c, _, e = rest.partition("/")
        ps[k] = (c, e)
    return dlg.dual_tm(ps)


def _dt(
    i: int, tx: str, lo: _Loc, v: int, f: str = "r", hr: bool | None = None
) -> bm.DistinctTextRow:
    return fx.dt(i, tx, lo, ver=v, rel="r" in f, beta="b" in f, hr=hr)


def _tr(
    i: int, k: str, lo: _Loc, v: int, sp: str, sa: _SO = None, f: str = "r"
) -> bm.TextRecordRow:
    return fx.tr(i, k, lo, ver=v, spans=sp, sa=sa, rel="r" in f, beta="b" in f)


def _nd(
    nid: int,
    ch: int,
    nxt: _IT = (),
    rid: _SO = "1001",
    rt: _SO = "TALK_ROLE_NPC",
    rn: int | None = None,
) -> dm.RawDialogNode:
    return dm.RawDialogNode(nid, nxt, rt, rid, ch, rn)


def _tk(tid: int, rel: str, ns: Sequence[dm.RawDialogNode], tt: _SO = None) -> dm.RawTalk:
    return dlg.talk(tid, rel, ns, talk_type=tt)


def _tk_json(tid: int, tt: str, nid: int, ch: int, *, active: bool = False) -> dict[str, object]:
    tr = {"type": "TALK_ROLE_NPC", "id": "1001"}
    nd: dict[str, object] = {"id": nid, "talkRole": tr, "talkContentTextMapHash": ch}
    if active:
        nd["ACTIVE_MARKER"] = 1
    return {"talkId": tid, "type": tt, "dialogList": [nd]}


def _asm(
    raw: dm.RawDialogueSnapshot,
    d: tuple[_IM, _IM],
    tm: tuple[_SM, _SM],
    *,
    prev: dm.DialogueBaselineSnapshot | None = None,
    b: tuple[_IM | None, _IM | None] = (None, None),
    prov: dm.BetaProvenance | None = None,
    subs: bool = False,
    ve: Sequence[dm.DialogueVoiceEntry] = (),
) -> dm.DialogueBuildResult:
    st = fx.default_substitutions() if subs else None
    return asm.build_dialogue_snapshot(
        raw, d[0], d[1], None, None, tm[0], tm[1], None, None, st, prev, b[0], b[1], prov, ve
    )


def test_phase1_rel_inactive_talk_blocked_in_beta_overlay() -> None:
    pg, pf = "BinOutput/Talk/Gadget/", "BinOutput/Talk/Free/"
    bf: dict[str, object] = {f"{pg}6800211.json": _tk_json(6800211, "GADGET", 680021101, 55001)}
    bf[f"{pg}6800001.json"] = _tk_json(6800001, "GADGET", 680000101, 55002)
    bf[f"{pf}10001.json"] = _tk_json(10001, "FREE", 1000101, 55003, active=True)
    bf[f"{pf}77777.json"] = {"talkId": 77777, "type": "FREE"}
    beta_files = bf | {f"{pf}99001.json": _tk_json(99001, "FREE", 9900101, 55004)}
    tk_g, ext = sm.BINOUTPUT_TALK_GROUP, ex.extract_ordinary_talks_with_inactive
    req = {tk_g: ("ACTIVE_MARKER",)}
    rel_fm = fx.canonical_field_mapping("7.3", subset={tk_g}, required_element_keys=req)
    beta_fm = fx.canonical_field_mapping("7.3.50", subset={tk_g})
    rr, br = fx.MemoryReader(bf), fx.MemoryReader(beta_files)
    rel_t, in_ids, in_paths = ext(
        rr, rel_fm, sorted(rr.list_files("BinOutput/Talk")), version_label="7.3"
    )
    beta_t, _, _ = ext(br, beta_fm, sorted(br.list_files("BinOutput/Talk")), version_label="7.3.50")
    assert [t.talk_id for t in rel_t] == [10001] and in_ids == frozenset({6800001, 6800211})
    assert 77777 not in in_ids and in_paths == frozenset({f"{pg}6800001.json", f"{pg}6800211.json"})
    gd = _nd(680000101, 55002)
    rel_raw = _snap("7.3", t=rel_t, gd=(gd,), ii=in_ids, ip=in_paths)
    merged = dl.merge_rel_and_beta_raw_dialogue(rel_raw, _snap("7.3.50", t=beta_t, gd=(gd,)))
    assert sorted(t.talk_id for t in merged.raw.ordinary_talks) == [10001, 99001]
    assert merged.provenance.beta_only_talk_ids == frozenset({99001})
    tm = _kv("55001:遗留文本|55002:全局对白|55003:已有对白|55004:新增对白")
    dids = {k: i for i, k in enumerate(tm, 1)}
    rb = dl.build_dialogue_baseline(rel_raw, valid_text_hashes=frozenset({55002, 55003}))
    pv = merged.provenance
    built = _asm(merged.raw, (dids, dids), (tm, tm), prev=rb, b=(dids, dids), prov=pv)
    assert all(c.collection_id != "talk_type:GADGET" for c in built.collections)
    assert any(c.collection_id == "global_dialog" and c.line_count == 1 for c in built.collections)
    assert [c.collection_id for c in built.changelog_collections] == ["talk_type:OTHER"]


def test_phase1_changelog_lines_decoupling_null_to_nonnull_and_counterpart(tmp_path: Path) -> None:
    v2, v3, vb = fx.V72, fx.V73, fx.V7350
    dts = [_dt(1, "保持不变", "CHS", v2, "rb"), _dt(2, "Added EN translation", "EN", vb, "b")]
    dts += [_dt(3, "旧复用文案", "CHS", v2), _dt(4, "新复用文案", "CHS", vb, "b")]
    dts += [_dt(5, "Old reused text", "EN", v2), _dt(6, "New reused text", "EN", vb, "b")]
    dts += [_dt(7, "正式服原句", "CHS", v3), _dt(8, "测试服改句", "CHS", vb, "b")]
    dts.append(_dt(9, "中间测试服句", "CHS", vb, "", False))
    trs = [_tr(1, "1001", "CHS", v2, "7.2-7.3", "7.2-7.3.50", "rb")]
    trs += [_tr(3, "1002", "CHS", v2, "7.2-7.3"), _tr(5, "1002", "EN", v2, "7.2-7.3")]
    trs += [_tr(7, "1003", "CHS", v3, "7.3")]
    sb = "7.3.50"
    trs += [_tr(2, "1001", "EN", vb, "", sb, "b"), _tr(4, "1002", "CHS", vb, "", sb, "b")]
    trs += [_tr(6, "1002", "EN", vb, "", sb, "b"), _tr(8, "1003", "CHS", vb, "", sb, "b")]
    cls = [fx.cl("1002", 4, 3, ch="BETA"), fx.cl("1002", 6, 5, ch="BETA", loc="EN")]
    cls.append(fx.cl("1003", 8, 9, ch="BETA"))
    q0 = dm.RawQuest(79080, quest_type="WQ", title_hash=60)
    q1 = dm.RawQuest(79081, quest_type="WQ", title_hash=61)
    qbs = {79080: dlg.qbin(79080, talks=(dlg.qlink(790801),))}
    qbs[79081] = dlg.qbin(79081, talks=(dlg.qlink(790811),))
    t0 = _tk(790801, "Quest/790801.json", (_nd(7908001, 1001),))
    base = {"n": dlg.npcs((1001, 50)), "q": {79080: q0, 79081: q1}, "qb": qbs}
    rel_raw = _snap("7.3", base, t=(t0, _tk(790811, "Quest/790811.json", (_nd(7908101, 1003),))))
    n1b = (_nd(7908101, 1003, (7908102,)), _nd(7908102, 1002))
    beta_raw = _snap("7.3.50", base, t=(t0, _tk(790811, "Quest/790811.json", n1b)))
    rd = ({"1001": 1, "1002": 3, "1003": 7}, {"1002": 5})
    bd = ({"1001": 1, "1002": 4, "1003": 8}, {"1001": 2, "1002": 6})
    ms = "50:派蒙/Paimon|60:仅英译新增任务/EN Added Quest|"
    tm = _tm(f"{ms}61:复用与修改任务/Reused and Modified Quest")
    rbase = dl.build_dialogue_baseline(rel_raw, valid_text_hashes=frozenset({1001, 1003}))
    rb, bb = _asm(rel_raw, rd, tm), _asm(beta_raw, bd, tm, prev=rbase, b=rd)
    out = fx.quick_bundle(
        tmp_path / "p1_b", ["7.2", "7.3", "7.3.50"], dts, trs, cl=cls, dlg={"REL": rb, "BETA": bb}
    )

    with q.BundleSearcher(out, manifest_sha256=None) as s:
        d = s.dialogue
        ce = d.changelog(channel="BETA", locale="CHS").entries
        ee = d.changelog(channel="BETA", locale="EN").entries
        assert [e.collection.collection_id for e in ce] == ["quest:79081"]
        e_en = [(e.collection.collection_id, e.new_line_count, e.modified_line_count) for e in ee]
        assert e_en == [("quest:79080", 1, 0), ("quest:79081", 1, 0)]
        q0v = d.get_collection("quest:79080", channel="BETA", locale="CHS")
        assert (q0v.changelog_new_line_count, q0v.changelog_modified_line_count) == (0, 0)
        assert q0v.counterpart_locale == "EN" and q0v.counterpart_changelog_new_line_count == 1
        assert q0v.counterpart_changelog_modified_line_count == 0
        assert q0v.secondary_changelog_new_line_count == 0
        assert q0v.other_channel_has_changelog is False
        q0s = d.get_collection("quest:79080", channel="BETA", locale="CHS", secondary_locale="EN")
        assert q0s.secondary_changelog_new_line_count == 1
        gc = partial(d.get_collection_content, channel="BETA", locale="CHS", include_changes=True)
        c0 = gc("quest:79080", secondary_locale="EN")
        assert isinstance(c0, q.QuestCollectionContent)
        ln0 = c0.unattached_conversations[0].lines[0]
        assert ln0.change is None and ln0.secondary is not None
        assert isinstance(ln0.secondary.change, q.AddedChange)
        c1 = gc("quest:79081")
        assert isinstance(c1, q.QuestCollectionContent)
        lm, lr = c1.unattached_conversations[0].lines
        assert isinstance(lm.change, q.ModifiedChange) and lm.change.old_doc_id == 7
        assert len(lm.change.diff) > 0 and isinstance(lr.change, q.AddedChange)


def test_phase1_unbounded_pool_changes_only_and_web_route(tmp_path: Path) -> None:
    v2, v3, cid = fx.V72, fx.V73, "talk_type:FREE"
    dts = [_dt(1, "静态对白", "CHS", v2), _dt(2, "Static line", "EN", v2)]
    dts += [_dt(3, "旧中文对白", "CHS", v2, "", True), _dt(4, "新中文对白", "CHS", v3)]
    dts += [_dt(5, "Stable EN", "EN", v2), _dt(6, "Brand new EN line", "EN", v3)]
    trs = [_tr(1, "10", "CHS", v2, "7.2-7.3"), _tr(2, "10", "EN", v2, "7.2-7.3")]
    trs += [_tr(4, "20", "CHS", v3, "7.3"), _tr(5, "20", "EN", v2, "7.2-7.3")]
    trs.append(_tr(6, "30", "EN", v3, "7.3"))
    ks = [(i, f"{cid}/talk:{i}:{100 + i}:0") for i in (1, 2, 3)]
    convs = [dlg.conv(i, k, cid, talk_id=i, talk_type="FREE", seq=i - 1) for i, k in ks]
    dls = [dlg.dline(1, 1, cid, 0, 101, "10", 1, 2, 1), dlg.dline(2, 2, cid, 0, 102, "20", 4, 5, 1)]
    dls.append(dlg.dline(3, 3, cid, 0, 103, "30", None, 6, 1))
    cl_ls = [dlg.cl_line(2, ("modified", None), old_chs=3), dlg.cl_line(3, (None, "added"))]
    co = dlg.coll(cid, "talk_type", "FREE", "FREE", sort_order=1, lines=3, convs=3)
    res = dlg.dlg_result(
        "7.3",
        previous_version="7.2",
        speakers=[dlg.spk(1, "路人", "NPC", lines=3)],
        collections=[co],
        conversations=convs,
        dialogue_lines=dls,
        collection_speaker_counts=[dlg.csc(cid, 1, 3)],
        changelog_lines=cl_ls,
        changelog_collections=[dlg.cl_coll(cid, False, new_en=1, mod_chs=1)],
        changelog_speakers=[dlg.cl_spk(cid, 1, new_en=1, mod_chs=1)],
    )
    out = fx.quick_bundle(tmp_path / "pool_b", ["7.2", "7.3"], dts, trs, dlg=res)
    with q.BundleSearcher(out, manifest_sha256=None) as s:
        gp = s.dialogue.get_pool_page
        cp = gp(cid, locale="CHS", changes_only=True)
        assert cp.changes_only is True and cp.total_conversations == 1
        assert [c.conversation_key for c in cp.conversations] == [f"{cid}/talk:2:102:0"]
        ch0 = cp.conversations[0].lines[0].change
        assert isinstance(ch0, q.ModifiedChange) and ch0.old_doc_id == 3
        ep = gp(cid, locale="EN", changes_only=True)
        assert ep.total_conversations == 1
        assert [c.conversation_key for c in ep.conversations] == [f"{cid}/talk:3:103:0"]
        assert isinstance(ep.conversations[0].lines[0].change, q.AddedChange)
        p2 = gp(cid, locale="CHS", secondary_locale="EN", changes_only=True)
        assert p2.total_conversations == 2
        win = s.dialogue.get_pool_window(cid, 102, locale="CHS", include_changes=True)
        wc = {c.conversation_key: c for c in win.conversations}[f"{cid}/talk:2:102:0"]
        assert isinstance(wc.lines[0].change, q.ModifiedChange)

    async def _web() -> None:
        async with AsyncTestClient(app=wh.build_test_app(out, tmp_path / "web_pool")) as cl:
            pm = {"locale": "CHS", "changes": "1"}
            pp = (await wh.get_inertia(cl, f"/dialogue/collections/{cid}", params=pm)).json()[
                "props"
            ]["pool_page"]
            assert pp["changes_only"] is True and pp["total_conversations"] == 1
            assert pp["conversations"][0]["lines"][0]["change"]["kind"] == "modified"

    anyio.run(_web)


def test_unbounded_pool_speaker_filter_and_changes_composition(tmp_path: Path) -> None:
    v2, v3, cid = fx.V72, fx.V73, "talk_type:FREE"
    dts = [
        _dt(1, "第一句", "CHS", v2),
        _dt(2, "First", "EN", v2),
        _dt(3, "第二句", "CHS", v2),
        _dt(4, "Second", "EN", v2),
        _dt(5, "旧改动句", "CHS", v2, "", True),
        _dt(6, "新改动句", "CHS", v3),
        _dt(7, "Third", "EN", v2),
        _dt(8, "第四句", "CHS", v2),
        _dt(9, "Fourth", "EN", v2),
    ]
    trs = [
        _tr(1, "10", "CHS", v2, "7.2-7.3"),
        _tr(2, "10", "EN", v2, "7.2-7.3"),
        _tr(3, "20", "CHS", v2, "7.2-7.3"),
        _tr(4, "20", "EN", v2, "7.2-7.3"),
        _tr(6, "30", "CHS", v3, "7.3"),
        _tr(7, "30", "EN", v2, "7.2-7.3"),
        _tr(8, "40", "CHS", v2, "7.2-7.3"),
        _tr(9, "40", "EN", v2, "7.2-7.3"),
    ]
    ks = [(i, f"{cid}/talk:{i}:{100 + i}:0") for i in (1, 2, 3)]
    convs = [
        dlg.conv(1, ks[0][1], cid, talk_id=1, talk_type="FREE", seq=0, lines=3),
        dlg.conv(2, ks[1][1], cid, talk_id=2, talk_type="FREE", seq=1, lines=2),
        dlg.conv(3, ks[2][1], cid, talk_id=3, talk_type="FREE", seq=2, lines=1),
    ]
    dls = [
        dlg.dline(1, 1, cid, 0, 101, "10", 1, 2, 1),
        dlg.dline(2, 1, cid, 1, 102, "20", 3, 4, 2),
        dlg.dline(3, 1, cid, 2, 103, "10", 1, 2, 3),
        dlg.dline(4, 2, cid, 0, 201, "10", 1, 2, 3),
        dlg.dline(5, 2, cid, 1, 202, "30", 6, 7, 2),
        dlg.dline(6, 3, cid, 0, 301, "40", 8, 9, 2, ov_spk=1),
    ]
    co = dlg.coll(cid, "talk_type", "FREE", "FREE", sort_order=1, lines=6, convs=3)
    res = dlg.dlg_result(
        "7.3",
        previous_version="7.2",
        speakers=[
            dlg.spk(1, "派蒙", "Paimon", lines=1),
            dlg.spk(2, "旅行者", "Traveler", lines=3),
            dlg.spk(3, "派蒙", "Paimon_Alt", lines=2),
        ],
        collections=[co],
        conversations=convs,
        dialogue_lines=dls,
        collection_speaker_counts=[dlg.csc(cid, 1, 1), dlg.csc(cid, 2, 3), dlg.csc(cid, 3, 2)],
        changelog_lines=[
            dlg.cl_line(2, (None, "added")),
            dlg.cl_line(5, ("modified", None), old_chs=5),
        ],
        changelog_collections=[dlg.cl_coll(cid, False, new_en=1, mod_chs=1)],
        changelog_speakers=[dlg.cl_spk(cid, 2, new_en=1, mod_chs=1)],
    )
    out = fx.quick_bundle(tmp_path / "pool_spk", ["7.2", "7.3"], dts, trs, dlg=res)
    with q.BundleSearcher(out, manifest_sha256=None) as s:
        gp = s.dialogue.get_pool_page
        p1 = gp(cid, locale="CHS", speaker_name="  派蒙  ")
        assert (p1.speaker_name, p1.total_conversations) == ("派蒙", 2)
        assert [c.conversation_key for c in p1.conversations] == [ks[0][1], ks[1][1]]
        p1_z = gp(cid, locale="CHS", speaker_name="派蒙", limit=0)
        assert (p1_z.total_conversations, p1_z.conversations) == (2, [])
        p_blank = gp(cid, locale="CHS", speaker_name="   ")
        assert (p_blank.speaker_name, p_blank.total_conversations) == (None, 3)
        p1_pg = gp(cid, locale="CHS", speaker_name="派蒙", limit=1, offset=1)
        assert p1_pg.total_conversations == 2
        assert [c.conversation_key for c in p1_pg.conversations] == [ks[1][1]]
        p1_en = gp(cid, locale="EN", speaker_name="Paimon")
        assert (p1_en.speaker_name, p1_en.total_conversations) == ("Paimon", 1)
        p1_chg = gp(cid, locale="CHS", speaker_name="派蒙", changes_only=True)
        assert (p1_chg.changes_only, p1_chg.speaker_name, p1_chg.total_conversations) == (
            True,
            "派蒙",
            1,
        )
        assert [c.conversation_key for c in p1_chg.conversations] == [ks[1][1]]
        p1_bi = gp(cid, locale="CHS", secondary_locale="EN", speaker_name="派蒙", changes_only=True)
        assert p1_bi.total_conversations == 2
        p_miss = gp(cid, locale="CHS", speaker_name="不存在")
        assert (p_miss.speaker_name, p_miss.total_conversations, p_miss.conversations) == (
            "不存在",
            0,
            [],
        )

    async def _web() -> None:
        async with AsyncTestClient(app=wh.build_test_app(out, tmp_path / "web_pool_spk")) as cl:
            pm = {"locale": "CHS", "speaker": "派蒙"}
            pp = (await wh.get_inertia(cl, f"/dialogue/collections/{cid}", params=pm)).json()[
                "props"
            ]["pool_page"]
            assert pp["speaker_name"] == "派蒙" and pp["total_conversations"] == 2
            pm2 = {"locale": "CHS", "speaker": "派蒙", "changes": "1"}
            pp2 = (await wh.get_inertia(cl, f"/dialogue/collections/{cid}", params=pm2)).json()[
                "props"
            ]["pool_page"]
            assert pp2["speaker_name"] == "派蒙" and pp2["changes_only"] is True
            assert pp2["total_conversations"] == 1
            pw = (
                await wh.get_inertia(
                    cl, f"/dialogue/collections/{cid}", params={**pm, "node": "101"}
                )
            ).json()["props"]
            assert pw["pool_window"] is not None and pw["pool_page"] is None
            pf = (
                await wh.get_inertia(
                    cl, f"/dialogue/collections/{cid}", params={**pm, "node": "999999"}
                )
            ).json()["props"]
            assert pf["error"] is not None and pf["pool_page"]["speaker_name"] == "派蒙"
            assert pf["pool_page"]["total_conversations"] == 2

    anyio.run(_web)


def test_phase2_multi_beta_split_baselines_and_directory_filters(tmp_path: Path) -> None:
    ws = fx.build_synthetic_workspace(tmp_path / "mb_ws", rel_dialogue=True, beta_dialogue=True)
    out = tmp_path / "mb_b"
    build_bundle(
        out_dir=out,
        sources_path=ws.sources_path,
        registry_path=ws.registry_path,
        substitutions_path=ws.substitutions_path,
        schemas_dir=ws.schemas_dir,
        heap_size=15_000_000,
        num_threads=1,
        workers=1,
    )
    with q.BundleSearcher(out, manifest_sha256=None) as s:
        d = s.dialogue
        bcl = d.changelog(channel="BETA", locale="EN")
        ecl = s.excel.changelog(channel="BETA", locale="EN")
        assert (bcl.from_version, bcl.to_version) == ("7.2", "7.2.51")
        assert (ecl.from_version, ecl.to_version) == ("7.2", "7.2.51")
        cid = f"quest:{fx.MQ_BETA_NEW}"
        qct = d.get_collection_content(cid, channel="BETA", locale="EN", include_changes=True)
        assert isinstance(qct, q.QuestCollectionContent)
        qlns = [ln for sq in qct.subquests for c in sq.conversations for ln in c.lines]
        qlns += [ln for c in qct.unattached_conversations for ln in c.lines]
        assert len(qlns) == 2 and all(isinstance(ln.change, q.AddedChange) for ln in qlns)
        lq = partial(d.list_quests, channel="BETA", locale="EN")
        qa, qc, qn = lq(change_filter="all"), lq(change_filter="changed"), lq(change_filter="new")
        fc_e = q.DialogueChangeFilterCounts(all=qa.total, changed=qc.total, new=qn.total)
        assert qa.filter_counts == fc_e and qn.total <= qc.total <= qa.total
        exp_q = {cid, f"quest:{fx.MQ_BETA_REDACTED}"}
        assert exp_q <= {x.collection_id for x in qn.quests}
        assert all(x.changelog_status == "new" for x in qn.quests)
        assert all(x.changelog_status in ("changed", "new") for x in qc.quests)
        lc = d.list_collections(channel="BETA", locale="EN", kind="talk_type", change_filter="new")
        assert lc == []
        lch = partial(d.list_chapters, channel="REL", locale="EN")
        rca, rcc, rcn = (lch(change_filter=f) for f in ("all", "changed", "new"))
        assert len(rcn) <= len(rcc) <= len(rca)

    async def _web() -> None:
        async with AsyncTestClient(app=wh.build_test_app(out, tmp_path / "web_p2")) as cl:
            r0 = await wh.get_inertia(cl, "/", params={"channel": "BETA"})
            ps = r0.json()["props"]["patch_summary"]
            ks = ("to_version", "text_from_version", "excel_from_version", "dialogue_from_version")
            assert [ps[k] for k in ks] == ["7.2.51", "7.2.50", "7.2", "7.2"]
            qp_p = {"channel": "BETA", "tab": "quests", "change": "new", "locale": "EN"}
            qp = (await wh.get_inertia(cl, "/dialogue", params=qp_p)).json()["props"]
            assert qp["state"]["change"] == "new"
            assert qp["filter_counts"]["new"] == qp["quests_page"]["total"]
            assert all(x["changelog_status"] == "new" for x in qp["quests_page"]["quests"])
            for tab in ("chapters", "tags", "events", "anecdotes", "pools"):
                tp_p = {"channel": "BETA", "tab": tab, "change": "changed", "locale": "EN"}
                tp = (await wh.get_inertia(cl, "/dialogue", params=tp_p)).json()["props"]
                fc = tp["filter_counts"]
                assert tp["state"]["change"] == "changed" and fc is not None
                assert fc["new"] <= fc["changed"] <= fc["all"]
                if tab == "pools":
                    assert fc["new"] == 0

    anyio.run(_web)


def test_phase3_and_phase4_voices_redacted_reminders_and_speaker_rules(tmp_path: Path) -> None:
    v3, vb = fx.V73, fx.V7350
    dts = [_dt(1, "正式服共享有配音", "CHS", v3, "rb")]
    dts += [_dt(2, "Shared voiced line", "EN", v3, "rb"), _dt(4, "Beta voiced line", "EN", vb, "b")]
    dts += [_dt(3, "测试服新增有配音", "CHS", vb, "b"), _dt(5, "测试服新增无配音", "CHS", vb, "b")]
    dts.append(_dt(6, "Beta unvoiced line", "EN", vb, "b"))
    s3 = "7.3-7.3.50"
    trs = [_tr(1, "101", "CHS", v3, "7.3", s3, "rb"), _tr(2, "101", "EN", v3, "7.3", s3, "rb")]
    trs += [_tr(3, "102", "CHS", vb, "", "7.3.50", "b"), _tr(4, "102", "EN", vb, "", "7.3.50", "b")]
    trs += [_tr(5, "103", "CHS", vb, "", "7.3.50", "b"), _tr(6, "103", "EN", vb, "", "7.3.50", "b")]
    npcs, ql = dlg.npcs((1001, 501), (1005, 505), (3630, 530)), dlg.qlink
    ms = "501:安柏/Amber|505:派蒙/Paimon|530:弗拉斯特/Vlast|601:已有任务/Existing Quest|"
    ms += "602:保留说话人保密任务/Unredacted Speaker Quest|"
    ms += "603:纯空白无配音保密任务/Silent Redacted Quest|604:有配音线索逸闻/Voiced Cue Anecdote"
    tm = _tm(ms)
    rqb = {100: dlg.qbin(100, subquests=(dm.RawSubquest(10001, 1),), talks=(ql(10001),))}
    rp1 = {"n": npcs, "q": {100: dm.RawQuest(100, quest_type="AQ", title_hash=601)}, "qb": rqb}
    rel_raw = _snap("7.3", rp1, t=(_tk(10001, "Quest/10001.json", (_nd(100011, 101),)),))
    t77 = (ql(7701501, 77015011, begin_conds=(dlg.bc(770151),)),)
    q77 = dlg.qbin(77015, subquests=(dm.RawSubquest(770151, 1),), talks=t77)
    q76 = dlg.qbin(76142, subquests=(dm.RawSubquest(761421, 1),), talks=(ql(7614206, 76142061),))
    b_qbs = {100: dlg.qbin(100, talks=(ql(10002),)), 77015: q77, 76142: q76}
    n77a = _nd(77015012, 90002, (77015013,), None, "TALK_ROLE_PLAYER")
    n77 = (_nd(77015011, 90001, (77015012,), "3630"), n77a, _nd(77015013, 90003, (), "1005"))
    n76 = (_nd(76142061, 90101, (76142062,), "1005"), _nd(76142062, 90102, (), "1005"))
    n69a = _nd(69854021, 90201, (69854022, 69854023), "1005", rn=999888)
    n69 = (n69a, _nd(69854022, 90202, (), "1005"), _nd(69854023, 90203, (), "1005"))
    t10 = _tk(10002, "Quest/10002.json", (_nd(100021, 102, (100022,)), _nd(100022, 103)))
    b_tks = [t10, _tk(7701501, "Quest/7701501.json", n77), _tk(7614206, "Quest/7614206.json", n76)]
    b_tks.append(_tk(6985402, "Activity/6985402.json", n69))
    q77r = dm.RawQuest(77015, quest_type="WQ", title_hash=602)
    q76r = dm.RawQuest(76142, quest_type="WQ", title_hash=603)
    rm1 = dm.RawReminder(88001, 88002, content_hash=95001)
    b_rm = (rm1, dm.RawReminder(88002, None, content_hash=95002))
    an = {110501: dm.RawAnecdote(110501, (501,), 604)}
    p1 = {"n": npcs, "q": {77015: q77r, 76142: q76r}, "an": an, "qb": b_qbs}
    p2 = {"sb": (dlg.tlink(6985402, 501, init_dialog=69854021),), "t": b_tks, "r": b_rm}
    merged = dl.merge_rel_and_beta_raw_dialogue(rel_raw, _snap("7.3.50", p1, p2))
    ve, m_, f_ = dlg.voice_entry, dv.VOICE_GENDER_MALE, dv.VOICE_GENDER_FEMALE

    def _vh(nid: int, d_: str, p_: str) -> dm.DialogueVoiceEntry:
        return ve(nid, (f"{d_}/VO_hero/{p_}_hero_01", m_), (f"{d_}/VO_heroine/{p_}_heroine_01", f_))

    rel_v = (ve(100011, "VO_AQ/VO_amber/vo_AQ100_1_amber_01"),)
    vh1, vh2 = _vh(100021, "VO_AQ", "vo_AQ100_2"), _vh(69854022, "VO_EQ", "vo_EQ110_1")
    vk = ve(69854021, "VO_EQ/VO_kinich/vo_EQ110_1_kinich_01")
    vr_ = ve(88001, "VO_AQ/VO_paimon/vo_REM88001_paimon_01", ns=dv.VOICE_NS_REMINDER)
    beta_v = (*rel_v, vh1, vk, vh2, vr_)
    rd = ({"101": 1}, {"101": 2})
    bd = ({"101": 1, "102": 3, "103": 5}, {"101": 2, "102": 4, "103": 6})
    rbase = dl.build_dialogue_baseline(rel_raw, valid_text_hashes=frozenset({101}))
    rb = _asm(rel_raw, rd, tm, subs=True, ve=rel_v)
    bb = _asm(merged.raw, bd, tm, prev=rbase, b=rd, prov=merged.provenance, subs=True, ve=beta_v)
    out = fx.quick_bundle(
        tmp_path / "p34_b", ["7.3", "7.3.50"], dts, trs, dlg={"REL": rb, "BETA": bb}
    )

    with closing(sqlite3.connect(out / bm.SQLITE_FILENAME)) as conn:
        cols = " ".join(r[1] for r in conn.execute("PRAGMA table_info(dialogue_lines)")).lower()
        assert "voice" not in cols
        q_ck = "quest:100/talk:10001:100011:0"
        sql_c = "SELECT conv_key, in_rel, in_beta FROM conversations WHERE conv_key = ?"
        assert conn.execute(sql_c, (q_ck,)).fetchall() == [(q_ck, 1, 1)]
        sql_v = "SELECT speaker_id FROM speakers WHERE name_en = 'Vlast'"
        assert conn.execute(sql_v).fetchall() == []

    with q.BundleSearcher(out, manifest_sha256=None) as s:
        d, vr, rvc = s.dialogue, q.DialogueVoiceRefView, q.RedactedVoiceCueView
        gc = partial(d.get_collection, channel="BETA", locale="EN")
        gct = partial(d.get_collection_content, channel="BETA", locale="EN")
        grp = partial(d.get_redacted_talks_page, channel="BETA")

        def _cue(vd: str, vt: str, sf: str) -> q.RedactedVoiceCueView:
            return rvc(voice_dir=vd, voice_token=vt, voiced_line_count=1, sample_file=sf)

        q100 = gc("quest:100")
        assert (q100.voiced_line_count, q100.redacted_talk_count) == (2, 0)
        sp_e = q.CollectionSpeakerBreakdown(name="Amber", line_count=3, voiced_line_count=2)
        assert q100.speakers == [sp_e]
        q100c = gct("quest:100")
        assert isinstance(q100c, q.QuestCollectionContent)
        v0 = vr(source_file="VO_AQ/VO_amber/vo_AQ100_1_amber_01", gender=dv.VOICE_GENDER_ANY)
        assert q100c.unattached_conversations[0].lines[0].voices == [v0]
        t2 = q100c.unattached_conversations[1].lines
        vm = vr(source_file="VO_AQ/VO_hero/vo_AQ100_2_hero_01", gender=m_)
        vf = vr(source_file="VO_AQ/VO_heroine/vo_AQ100_2_heroine_01", gender=f_)
        assert t2[0].voices == [vm, vf] and t2[1].voices == []
        sp_b = q.ChangelogSpeakerBreakdown(name="Amber", new_line_count=2, new_voiced_line_count=1)
        assert d.changelog_added_speakers(channel="BETA", locale="EN") == [sp_b]
        ac = d.changelog_speaker_collections("Amber", channel="BETA", locale="EN")
        assert len(ac) == 1 and (ac[0].new_line_count, ac[0].new_voiced_line_count) == (2, 1)

        assert gc("quest:77015").redacted_talk_count == 1
        c77 = gct("quest:77015")
        assert isinstance(c77, q.QuestCollectionContent) and len(c77.subquests) == 1
        assert len(c77.subquests[0].redacted_talks) == 1
        rt77 = c77.subquests[0].redacted_talks[0]
        assert rt77.talk_id == 7701501 and rt77.has_unredacted_speakers is True
        assert [x.speaker_name for x in rt77.lines] == ["Vlast", "Traveler", "Paimon"]
        assert [x.secondary_speaker_name for x in rt77.lines] == [None, None, None]
        c77b = gct("quest:77015", secondary_locale="CHS")
        assert isinstance(c77b, q.QuestCollectionContent)
        rt77b = c77b.subquests[0].redacted_talks[0]
        assert [x.speaker_name for x in rt77b.lines] == ["Vlast", "Traveler", "Paimon"]
        assert [x.secondary_speaker_name for x in rt77b.lines] == ["弗拉斯特", "旅行者", "派蒙"]
        assert d.get_collection_speakers("quest:77015", channel="BETA", locale="EN") == []

        c76 = gct("quest:76142", secondary_locale="CHS")
        assert isinstance(c76, q.QuestCollectionContent) and len(c76.unattached_redacted_talks) == 1
        rt76 = c76.unattached_redacted_talks[0]
        assert rt76.has_unredacted_speakers is False and rt76.voiced_line_count == 0
        assert [x.speaker_name for x in rt76.lines] == [None, None]
        assert [x.secondary_speaker_name for x in rt76.lines] == [None, None]

        an = gc("anecdote:110501")
        assert (an.collection.redacted_line_count, an.redacted_talk_count) == (3, 1)
        assert an.redacted_voiced_line_count == 2
        c_h = _cue("VO_hero/heroine", "hero/heroine", "VO_EQ/VO_hero/vo_EQ110_1_hero_01")
        c_k = _cue("VO_kinich", "kinich", "VO_EQ/VO_kinich/vo_EQ110_1_kinich_01")
        assert an.redacted_voice_cues == [c_h, c_k]
        anc = gct("anecdote:110501")
        assert isinstance(anc, q.FlatCollectionContent) and len(anc.redacted_talks) == 1
        rta = anc.redacted_talks[0]
        assert rta.has_unredacted_speakers is False and rta.voiced_line_count == 2
        assert [x.speaker_name for x in rta.lines] == [None, None, None]
        assert [x.branch_depth for x in rta.lines] == [0, 1, 1]
        assert [len(x.voices) for x in rta.lines] == [1, 2, 0]

        rm = gc("reminder")
        assert (rm.collection.redacted_line_count, rm.redacted_talk_count) == (2, 1)
        assert rm.redacted_voiced_line_count == 1
        c_p = _cue("VO_paimon", "paimon", "VO_AQ/VO_paimon/vo_REM88001_paimon_01")
        assert rm.redacted_voice_cues == [c_p]
        rp = d.get_pool_page("reminder", channel="BETA", locale="EN")
        assert rp.total_conversations == 0 and rp.redacted_talks == []
        rr = grp("reminder", locale="EN")
        assert (rr.channel, rr.locale, rr.secondary_locale) == ("BETA", "EN", None)
        assert (rr.collection_id, rr.total_talks) == ("reminder", 1)
        rt0 = rr.talks[0]
        assert len(rr.talks) == 1 and (rt0.source_kind, rt0.line_count) == ("reminder", 2)
        assert rt0.voiced_line_count == 1
        assert [x.dialog_node_id for x in rt0.lines] == [88001, 88002]
        assert [len(x.voices) for x in rt0.lines] == [1, 0]
        q77p = grp("quest:77015", locale="EN", secondary_locale="CHS")
        assert (q77p.total_talks, q77p.secondary_locale) == (1, "CHS")
        got_s = [x.secondary_speaker_name for x in q77p.talks[0].lines]
        assert got_s == ["弗拉斯特", "旅行者", "派蒙"]
        assert grp("reminder", limit=0).talks == [] and grp("reminder", offset=1).talks == []
        q100r = grp("quest:100")
        assert q100r.total_talks == 0 and q100r.talks == []


def test_other_channel_has_changelog_matches_readable_updates(tmp_path: Path) -> None:
    v2, v3, vb = fx.V72, fx.V73, fx.V7350
    s23, s3b = "7.2–7.3.50", "7.3–7.3.50"
    dts = [_dt(1, "机关旧台词", "CHS", v2, "rb"), _dt(2, "Old gadget line", "EN", v2, "rb")]
    dts += [_dt(3, "机关新增台词", "CHS", v3, "rb"), _dt(4, "New gadget line", "EN", v3, "rb")]
    dts += [_dt(5, "新任务初始台词", "CHS", v3), _dt(6, "New quest line", "EN", v3, "rb")]
    dts.append(_dt(7, "新任务测试服修订", "CHS", vb, "b"))
    s2 = "7.2–7.3"
    trs = [_tr(1, "1001", "CHS", v2, s2, s23, "rb"), _tr(2, "1001", "EN", v2, s2, s23, "rb")]
    trs += [_tr(3, "1002", "CHS", v3, "7.3", s3b, "rb"), _tr(4, "1002", "EN", v3, "7.3", s3b, "rb")]
    trs += [_tr(5, "2001", "CHS", v3, "7.3"), _tr(6, "2001", "EN", v3, "7.3", s3b, "rb")]
    trs.append(_tr(7, "2001", "CHS", vb, "", "7.3.50", "b"))
    cls = [fx.cl("1002", 3), fx.cl("1002", 4, loc="EN"), fx.cl("2001", 5)]
    cls += [fx.cl("2001", 6, loc="EN"), fx.cl("2001", 7, 5, ch="BETA")]
    tm, npcs = _tm("9001:安柏/Amber|8001:测试任务/Test Quest"), dlg.npcs((1001, 9001))
    g1 = _tk(68001, "Gadget/68001.json", (_nd(6800101, 1001),), "GADGET")
    g2 = _tk(68002, "Gadget/68002.json", (_nd(6800201, 1002),), "GADGET")
    tq = _tk(7726101, "Quest/7726101.json", (_nd(772610101, 2001),), "QUEST")
    prev_raw = _snap("7.2", n=npcs, t=(g1,))
    rq = {77261: dm.RawQuest(77261, quest_type="WQ", title_hash=8001)}
    rqb = {77261: dlg.qbin(77261, talks=(dlg.qlink(7726101),))}
    rel_raw = _snap("7.3", n=npcs, q=rq, qb=rqb, t=(g1, g2, tq))
    bt = (_tk(68003, "Gadget/68003.json", (_nd(6800301, 999999),), "GADGET"),)
    merged = dl.merge_rel_and_beta_raw_dialogue(rel_raw, _snap("7.3.50", n=npcs, t=bt))
    rd = ({"1001": 1, "1002": 3, "2001": 5}, {"1001": 2, "1002": 4, "2001": 6})
    bd = ({"1001": 1, "1002": 3, "2001": 7}, {"1001": 2, "1002": 4, "2001": 6})
    pbase = dl.build_dialogue_baseline(prev_raw, valid_text_hashes=frozenset({1001}))
    rbase = dl.build_dialogue_baseline(rel_raw, valid_text_hashes=frozenset({1001, 1002, 2001}))
    rb = _asm(rel_raw, rd, tm, prev=pbase, b=({"1001": 1}, {"1001": 2}))
    bb = _asm(merged.raw, bd, tm, prev=rbase, b=rd, prov=merged.provenance)
    out = fx.quick_bundle(
        tmp_path / "och_b", ["7.2", "7.3", "7.3.50"], dts, trs, cl=cls, dlg={"REL": rb, "BETA": bb}
    )

    with q.BundleSearcher(out, manifest_sha256=None) as s:
        gc = partial(s.dialogue.get_collection, locale="CHS")
        gr, gb = gc("talk_type:GADGET", channel="REL"), gc("talk_type:GADGET", channel="BETA")
        assert (gr.is_new_in_changelog, gr.changelog_new_line_count) == (False, 1)
        assert gr.other_channel_has_changelog is False
        assert (gb.is_new_in_changelog, gb.changelog_new_line_count) == (False, 0)
        assert (gb.changelog_modified_line_count, gb.changelog_redacted_line_count) == (0, 1)
        assert gb.other_channel_has_changelog is True
        qr, qb = gc("quest:77261", channel="REL"), gc("quest:77261", channel="BETA")
        assert (qr.is_new_in_changelog, qr.changelog_new_line_count) == (True, 1)
        assert qr.other_channel_has_changelog is True
        assert (qb.is_new_in_changelog, qb.changelog_modified_line_count) == (False, 1)
        assert qb.other_channel_has_changelog is False


def test_ordering_fast_paths_linear_scc_and_vo_parsing() -> None:
    pvo, bvs = ordering.parse_vo_source_file, ordering.build_voice_signature
    scc, vs = ordering.scc_kahn_order, ordering.VoiceSignature
    assert pvo("VO_AQ/VO_paimon/vo_AQ7001_3_paimon_05") == ("AQ7001", 3, "paimon", 5)
    assert pvo("VO_LQ/VO_Hero/VO_LQ12_10_Hero_02a_alt.wem") == ("LQ12", 10, "hero", 2)
    bad = ("VO_AQ/vo_dialog_1001_paimon_01", "short", "vo_AQ_1_paimon_2\n")
    assert all(pvo(x) is None for x in bad)
    assert bvs(["VO_AQ/vo_AQ1_2_paimon_04"]) == vs("AQ1", 2, {"paimon": 4})
    v1 = ["VO_AQ/vo_AQ1_2_paimon_04", "VO_AQ/vo_AQ1_2_paimon_01", "VO_AQ/vo_AQ1_2_hero_03"]
    assert bvs(v1) == vs("AQ1", 2, {"paimon": 1, "hero": 3})
    v2 = ["VO_AQ/vo_AQ1_2_paimon_05", "VO_AQ/vo_AQ1_5_paimon_02"]
    v2 += ["VO_AQ/vo_AQ1_5_hero_01", "VO_AQ/vo_AQ2_1_paimon_01"]
    assert bvs(v2) == vs("AQ1", 5, {"paimon": 2, "hero": 1})
    for ns, ed, rk, exp in (
        ([1, 2], {1: {2}}, {1: 10, 2: 1}, [1, 2]),
        ([1, 2], {2: {1}}, {1: 1, 2: 10}, [2, 1]),
        ([1, 2], {1: {2}, 2: {1}}, {1: 5, 2: 3}, [2, 1]),
        ([1, 2], {}, {1: 5, 2: 3}, [2, 1]),
        ([1, 2, 3], {}, {1: 30, 2: 10, 3: 20}, [2, 3, 1]),
    ):
        assert scc(ns, ed, rk) == exp
    enc = [ordering.encode_dialog_id_list(t) for t in ((), (42,), (42, 43))]
    assert enc == ["", "[42]", "[42,43]"]
    n1, n2, n3 = _nd(101, 1, (102,)), _nd(102, 2, (103,)), _nd(103, 3)
    lin = ordering.order_dialog_nodes((n3, n1, n2), frozenset({101, 102, 103}))
    assert [x.node.id for x in lin] == [101, 102, 103]
    assert [x.next_dialog_ids for x in lin] == [(102,), (103,), ()]
    ia = dm.RawInterActionInfo((((103, True), (101, False)), ((102, False),)), False)
    got = ordering.order_dialog_nodes((n1, n2, n3), frozenset({101, 102, 103}), interaction_info=ia)
    assert [x.node.id for x in got] == [101, 103, 102]


def test_preassembled_with_baseline_and_patch_edge_cases() -> None:
    npcs = dlg.npcs((1001, 50))
    ch10, act20 = dm.RawChapter(10, title_hash=60), dm.RawActivity(20, 70)
    q100 = dm.RawQuest(100, 10, quest_type="WQ", activity_id=20, title_hash=80)
    q101 = dm.RawQuest(101, 11, quest_type="WQ", activity_id=21, title_hash=81)
    qb100, qb101 = dlg.qbin(100, talks=(dlg.qlink(1001),)), dlg.qbin(101, talks=(dlg.qlink(1002),))
    t1001 = _tk(1001, "Quest/1001.json", (_nd(100101, 5001),))
    t1002 = _tk(1002, "Quest/1002.json", (_nd(100201, 5002),))
    r1 = dm.RawReminder(9001, speaker_hash=50, content_hash=6001)
    r2 = dm.RawReminder(9002, speaker_hash=50, content_hash=6002)
    pp1 = {"n": npcs, "ch": {10: ch10}, "ac": {20: act20}, "q": {100: q100}}
    raw_prev = _snap("7.2", pp1, qb={100: qb100}, t=(t1001,), r=(r1,))
    chs = {10: ch10, 11: dm.RawChapter(11, title_hash=61)}
    acts = {20: act20, 21: dm.RawActivity(21, 71)}
    pl1 = {"n": npcs, "ch": chs, "ac": acts, "q": {100: q100, 101: q101}}
    raw_lat = _snap("7.3", pl1, qb={100: qb100, 101: qb101}, t=(t1001, t1002), r=(r1, r2))
    ms = "50:派蒙/Paimon|60:第一章/Ch1|61:第二章/Ch2|70:旧活动/OldAct|"
    tm = _tm(f"{ms}71:新活动/NewAct|80:旧任务/OldQ|81:新任务/NewQ")
    v1 = dlg.voice_entry(100201, "VO_WQ/vo_WQ_1_paimon_01")
    ve = (v1, dlg.voice_entry(9002, "VO_WQ/vo_WQ_1_paimon_02", ns=bm.VOICE_NS_REMINDER))
    pdc, pde = {"5001": 1, "6001": 2}, {"5001": 11, "6001": 12}
    ldc = {"5001": 1, "5002": 3, "6001": 4, "6002": 5}
    lde = {"5001": 11, "5002": 13, "6001": 12, "6002": 15}
    pbase = dl.build_dialogue_baseline(raw_prev, valid_text_hashes=frozenset({5001, 6001}))
    direct = _asm(raw_lat, (ldc, lde), tm, prev=pbase, b=(pdc, pde), ve=ve)
    vh = frozenset({5001, 5002, 6001, 6002})
    pre, dbase = asm.build_preassembled_dialogue_snapshot_with_baseline(
        raw_lat,
        valid_text_hashes=vh,
        raw_textmap_chs=tm[0],
        raw_textmap_en=tm[1],
        previous_baseline=None,
        voice_entries=ve,
    )
    assert dbase == dl.build_dialogue_baseline(raw_lat, valid_text_hashes=vh)
    fl = asm.patch_preassembled_baseline_flags(pre, pbase)
    assert [(c.chapter_id, c.is_new) for c in fl.chapters] == [(10, False), (11, True)]
    assert [(a.activity_id, a.is_new) for a in fl.activities] == [(20, False), (21, True)]
    patch, mp = asm.patch_preassembled_dialogue_result, MappingProxyType
    pr = partial(patch, pre, previous_baseline=pbase)
    p_dir = pr(("99999",), ldc, lde, baseline_doc_id_by_key_chs=pdc, baseline_doc_id_by_key_en=pde)
    mc_, me_, bc_, be_ = mp(ldc), mp(lde), mp(pdc), mp(pde)
    p_ro = pr(("99999",), mc_, me_, baseline_doc_id_by_key_chs=bc_, baseline_doc_id_by_key_en=be_)
    assert p_dir == direct and p_ro == direct and patch(pre, ("5001",), ldc, lde) is None
    p_none = pr((), ldc, lde, baseline_doc_id_by_key_chs=None, baseline_doc_id_by_key_en=None)
    assert p_none is not None and len(p_none.changelog_lines) == 2

    sa = spk.ResolvedLineSignals(("派蒙", "Paimon"), talk_role_type="TALK_ROLE_NPC")
    sa2 = spk.ResolvedLineSignals(("派蒙", "Paimon"), talk_role_type="TALK_ROLE_NPC")
    sb = spk.ResolvedLineSignals(("派蒙", ""), ("向导", "Guide"), talk_role_type="TALK_ROLE_NPC")
    sp_p, un_p = spk.unify_speakers([sa, sb, sa])
    assert spk.unify_speakers([sa, sb, sa], unique_signals=[sa, sb]) == (sp_p, un_p)
    assert spk.unify_speakers([sa, sb, sa2], unique_signals=[sa, sb]) == (sp_p, un_p)
