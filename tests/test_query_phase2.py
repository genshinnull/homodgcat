from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest

from homodgcat import query as qm
from homodgcat.bundle import models as bm
from homodgcat.core.types import Channel, CollectionKind, Locale, QuestFamily
from tests._fixtures import V72, V73
from tests._sql_fixtures import SqliteBundleBuilder

_P2_COLS = """\
REL\tquest:101\tAQ\t101\t101\t蒙德之风\tWinds of Mondstadt\t2\t1\t0
REL\tquest:200\tWQ\t200\t200\t序幕之后\tAfter the Prologue\t0\t0\t0
REL\tanecdote:10\t\t10\t10\t蒙德逸闻\tMondstadt Tale\t0\t0\t0
REL\tactivity_talk:5365\t\t5365\t5365\t风花节对话\tWindblume Talks\t0\t0\t0
REL\thomeworld:9047\t\t9147\t9047\t枫原万叶\tKazuha\t1\t1\t0
REL\thomeworld:furniture:373175\t\t1373175\t373175\t奇妙摆设\tCurious Furnishing\t0\t0\t0
REL\tgcg:9501\t\t9501\t9501\t小王子\tPrince\t0\t0\t0
REL\trole_combat:9500\t\t0\t9500\t小狼\tWolfy\t0\t0\t0
REL\tnpc:1417\t\t1417\t1417\t瓦格纳\tWagner\t5\t5\t0||REL\tnpc:1567\t\t1567\t1567\t提米\tTimmie\t0\t0\t0
REL\tnpc:3159\t\t3159\t3159\t五百藏\tIoroi\t0\t0\t0
REL\tnpc:4001\t\t4001\t4001\t蒙德卫兵\tMondstadt Guard\t0\t0\t0
REL\tnpc:4002\t\t4002\t4002\t凯瑟琳\tKatheryne\t0\t0\t0||REL\ttalk_type:GADGET\t\t0\t\t\t\t1\t1\t0
REL\ttalk_type:FREE\t\t1\t\t\t\t1\t1\t0||REL\ttalk_type:NARRATOR\t\t2\t\t\t\t0\t0\t0
REL\tglobal_dialog\t\t0\t\t\t\t0\t0\t0||REL\treminder\t\t0\t\t\t\t0\t0\t0
BETA\tactivity_talk:5365\t\t5365\t5365\t风花节对话\tWindblume Talks\t0\t0\t4"""
_P2_CONVS = """\
1\ttalk:npc:1417:1001\tnpc:1417\t\t1001\tFREE\t0\t1\t\t\t\t0\tN
2\ttalk:npc:1417:1002\tnpc:1417\t\t1002\tFREE\t1\t2\tblossom\t\t\t0\t
3\ttalk:npc:1417:1003\tnpc:1417\t\t1003\tFREE\t2\t2\t\t\t\t0\t
4\ttalk:npc:1417:1004\tnpc:1417\t\t1004\tFREE\t3\t1\t\t\t\t0\t
5\ttalk:npc:1417:1005\tnpc:1417\t\t1005\tFREE\t4\t1\tnpc_other\t\t\t0\t
6\ttalk:quest:101:narrator\tquest:101\t10101\t10101\tNARRATOR\t0\t2\tnarrator\t\t\t1\t
7\ttalk:homeworld:9047:gift\thomeworld:9047\t\t904701\tFREE\t0\t1\t\
gift_set\t花鸟喷泉\tBird and Blossom Park\t0\tG
8\ttalk:free:statue\ttalk_type:FREE\t\t30306\tFREE\t0\t1\t\t七天神像\tStatue of The Seven\t0\t
9\ttalk:gadget:tubby\ttalk_type:GADGET\t\t70001\tGADGET\t0\t1\t\t阿圆\tTubby\t0\t"""
_P2_LINES = """\
1\t1\tnpc:1417\t0\t100101\t1\t2\t1\t1\t1417\t0\t||2\t2\tnpc:1417\t0\t100201\t5\t6\t1\t1\t1417\t0\t
3\t2\tnpc:1417\t1\t100202\t3\t4\t\t2\t\t1\t||4\t3\tnpc:1417\t0\t100301\t5\t6\t1\t1\t1417\t0\t
5\t3\tnpc:1417\t1\t100302\t3\t4\t\t2\t\t1\t||6\t4\tnpc:1417\t0\t100401\t7\t8\t1\t1\t1417\t0\t
7\t5\tnpc:1417\t0\t100501\t17\t18\t1\t1\t1417\t0\t||8\t6\tquest:101\t0\t1010101\t9\t10\t\t\t\t0\t[1010102]
9\t6\tquest:101\t1\t1010102\t11\t12\t\t\t\t0\t||10\t7\thomeworld:9047\t0\t90470101\t13\t14\t2\t1\t9047\t0\t
11\t8\ttalk_type:FREE\t0\t3030601\t15\t16\t\t1\t30306\t0\t||12\t9\ttalk_type:GADGET\t0\t7000101\t13\t14\t2\t1\t10212\t0\t"""


_P2_TXT = """\
你好，旅行者。\tHello, Traveler.\t0||关于锻造\tAbout forging\t0
你想打造什么武器？\tWhat weapon would you like?\t0||旁白第一句\tNarrator line one\t1
旁白第二句\tNarrator line two\t1||欢迎来到尘歌壶！\tWelcome to the Serenitea Pot!\t1
七天神像散发出温和的光芒。\tThe Statue of The Seven emits a gentle glow.\t0||   \t   \t0"""


def _oi(s: str) -> int | None:
    return int(s) if s else None


def build_phase2_query_bundle(bundle_dir: Path) -> tuple[Path, str]:
    b = SqliteBundleBuilder(bundle_dir)
    b.versions(("7.2", "REL", 1, 0, 0), ("7.3", "REL", 1, 0, 0), ("7.3.50", "BETA", 1, 0, 0))
    b.spans((1, "7.2-7.3", "7.2-7.3.50"), (2, "7.3", "7.3-7.3.50"))
    lc = "这是一段非常长的中文对话开场白，用来测试在三十六个字符之后是否会被正确截断并添加省略号"
    le = "This is a deliberately verbose English opening line used to verify truncation "
    le += "beyond forty-eight characters"
    rows_t = [p.split("\t") for ln in _P2_TXT.splitlines() for p in ln.split("||")]
    rows_t.insert(3, [f"换行\n   {lc}", f"Line\n   {le}", "0"])
    for i, (ct, et, vf) in enumerate(rows_t):
        b.text_pair(
            2 * i + 1, 2 * i + 2, ct, et, V73 if vf == "1" else V72, span_id=2 if vf == "1" else 1
        )
    b.role_types((1, "TALK_ROLE_NPC"), (2, "TALK_ROLE_PLAYER"))
    for sid, chs, en in ((1, "瓦格纳", "Wagner"), (2, "阿圆", "Tubby"), (3, "迪奥娜", "Diona")):
        b.speaker(sid, chs, en, in_beta=1, lines_rel=5, lines_beta=5)
    b.activity("REL", 5365, "风花节", "Windblume")
    b.activity("BETA", 5365, "风花节", "Windblume", is_new=1)
    for row in (p.split("\t") for ln in _P2_COLS.splitlines() for p in ln.split("||")):
        ch, cid, fam, o, sid_, tc, te, lns, cvs, red = row
        kd, ch_t = cast(CollectionKind, cid.partition(":")[0]), cast(Channel, ch)
        kw: dict[str, object] = {"fam": cast(QuestFamily, fam) if fam else None, "order": int(o)}
        kw |= {"src_id": _oi(sid_), "lines": int(lns), "convs": int(cvs), "redacted": int(red)}
        b.collection(ch_t, cid, kd, (tc, te), **kw)
    b.quest("REL", 101).quest("REL", 200).subquest("REL", 10101, 101, 0, ("第一步", "Step 1"))
    for cid, is_n, n in (("npc:1417", 0, 1), ("npc:3159", 1, 2), ("homeworld:9047", 1, 1)):
        b.cl_coll("REL", cid, is_n, new_chs=n, new_en=n)
    b.speaker_count("REL", "npc:1417", 1, 5).speaker_count("REL", "homeworld:9047", 2, 1)
    sb, enc = bm.StoredConditionBadge, bm.encode_condition_badges
    n_b = [sb(kind="quest_complete", quest_id=101), sb(kind="quest_active", quest_id=200)]
    n_b += [sb(kind="time_day"), sb(kind="fetter_level", level=4)]
    n_b += [sb(kind="active_avatar", label_chs="琴", label_en="Jean"), sb(kind="active_avatar")]
    c_map = {"N": enc(n_b), "G": enc([sb(kind="time_night")])}
    for ci, key, col, sq, tid, tt, seq, lns, ok, oc, oe, chn, ck in (
        ln.split("\t") for ln in _P2_CONVS.splitlines()
    ):
        ckw: dict[str, object] = {"sub_id": _oi(sq), "talk_id": int(tid), "talk_type": tt}
        ckw |= {"seq": int(seq), "lines": int(lns), "origin_kind": ok or None, "chains": int(chn)}
        b.conv(int(ci), key, col, origin_label=(oc, oe), conds_json=c_map.get(ck, ""), **ckw)
    for lid, cv, col, sq, nid, c, e, spk, rt, rid, ch_, nxt in (
        p.split("\t") for ln in _P2_LINES.splitlines() for p in ln.split("||")
    ):
        lkw: dict[str, object] = {"chs": int(c), "en": int(e), "spk": _oi(spk), "rt_id": _oi(rt)}
        lkw |= {"role_id": rid or None, "is_choice": int(ch_), "next_json": nxt}
        b.line(int(lid), int(cv), col, int(sq), int(nid), nid, **lkw)
    for rtid, sq, tid, ur, mc, me in (
        (1, 0, 536501, 0, ["班尼特", "迪奥娜"], ["Bennett", "Diona"]),
        (2, 1, 536502, 1, ["迪奥娜"], ["Diona"]),
    ):
        kw_r: dict[str, object] = {"talk_id": tid, "lines": 2, "unredacted": ur}
        b.redacted_talk(rtid, "BETA", "activity_talk:5365", sq, meta_chs=mc, meta_en=me, **kw_r)
    for rt, sq, nid, sc, se in ((1, 0, 800001, "", ""), (1, 1, 800002, "", "")):
        b.redacted_line(rt, sq, nid, str(nid), spk_chs=sc, spk_en=se)
    for sq, nid in ((0, 800003), (1, 800004)):
        b.redacted_line(2, sq, nid, str(nid), spk_chs="迪奥娜", spk_en="Diona")
    return b.finalize(
        latest_rel="7.3", previous_rel="7.2", latest_beta="7.3.50", previous_beta_base="7.3"
    )


@pytest.fixture(scope="module")
def p2(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str]:
    return build_phase2_query_bundle(tmp_path_factory.mktemp("p2") / "bundle")


def test_browse_counts_and_list_collections_page(p2: tuple[Path, str]) -> None:
    with qm.BundleSearcher(p2[0], manifest_sha256=p2[1]) as s:
        c, lp = s.dialogue.browse_counts(), s.dialogue.list_collections_page
        vals = (c.quests, c.anecdotes, c.homeworld, c.gcg, c.role_combat, c.npc, c.pools)
        assert vals == (2, 1, 2, 1, 1, 5, 5) and not hasattr(c, "interactable")
        p1 = lp("npc", locale="CHS", page=1, limit=2)
        assert (p1.kind, p1.total, p1.page, p1.limit) == ("npc", 5, 1, 2)
        assert [x.collection_id for x in p1.items] == ["npc:1417", "npc:1567"]
        assert p1.change_counts is not None
        assert (p1.change_counts.all, p1.change_counts.changed, p1.change_counts.new) == (5, 2, 1)
        for pg, exp in ((2, ["npc:3159", "npc:4001"]), (3, ["npc:4002"])):
            assert [x.collection_id for x in lp("npc", locale="CHS", page=pg, limit=2).items] == exp
        qcs: tuple[tuple[Locale, str, list[str]], ...] = (
            ("EN", "wagn", ["npc:1417"]),
            ("CHS", "NPC:3159", ["npc:3159"]),
            ("CHS", "1567", ["npc:1567"]),
        )
        for loc, q, exp in qcs:
            r = lp("npc", locale=loc, query=q)
            assert (r.total, [x.collection_id for x in r.items]) == (len(exp), exp)
        chg, np_ = lp("npc", locale="CHS", change="changed"), lp("npc", locale="CHS", change="new")
        assert (chg.total, [x.collection_id for x in chg.items]) == (2, ["npc:1417", "npc:3159"])
        assert chg.change_counts is not None and chg.change_counts.all == 5
        assert (np_.total, [x.collection_id for x in np_.items]) == (1, ["npc:3159"])
        assert np_.items[0].changelog_status == "new"
        with pytest.raises(ValueError, match="page"):
            lp("npc", page=0)


def test_conversation_metadata_conditions_and_origin_labels(p2: tuple[Path, str]) -> None:
    with qm.BundleSearcher(p2[0], manifest_sha256=p2[1]) as s:
        dlg, fcc = s.dialogue, qm.FlatCollectionContent
        gc, gp, cb = dlg.get_collection_content, dlg.get_pool_page, qm.ConditionBadgeView
        npc_c = gc("npc:1417", locale="CHS")
        assert isinstance(npc_c, fcc) and len(npc_c.conversations) == 5
        c0, c1, _, _, c4 = npc_c.conversations
        assert not hasattr(c0, "next_talks")
        assert (c0.origin_kind, c0.origin_label, c0.has_dialog_chains) == (None, None, False)
        exp_cb = [cb(kind="quest_complete", quest_id=101, quest_title="蒙德之风")]
        exp_cb += [cb(kind="quest_active", quest_id=200, quest_title="序幕之后")]
        exp_cb += [cb(kind="time_day"), cb(kind="fetter_level", level=4)]
        exp_cb += [cb(kind="active_avatar", label="琴"), cb(kind="active_avatar", label=None)]
        assert c0.conditions == exp_cb
        assert (c1.origin_kind, c4.origin_kind) == ("blossom", "npc_other")
        npc_e = gc("npc:1417", locale="EN")
        assert isinstance(npc_e, fcc)
        ec = npc_e.conversations[0].conditions
        assert (ec[0].quest_title, ec[1].quest_title, ec[4].label) == (
            "Winds of Mondstadt",
            "After the Prologue",
            "Jean",
        )
        s0 = dlg.get_conversation("talk:npc:1417:1001", locale="EN").conversation
        assert s0.conditions == ec and not hasattr(s0, "next_talks")
        s1 = dlg.get_conversation("talk:npc:1417:1002", locale="EN").conversation
        assert s1.origin_kind == "blossom"
        qc = gc("quest:101", locale="CHS")
        assert isinstance(qc, qm.QuestCollectionContent)
        nc = qc.subquests[0].conversations[0]
        assert (nc.origin_kind, nc.has_dialog_chains) == ("narrator", True)
        hw_c, hw_e = gc("homeworld:9047", locale="CHS"), gc("homeworld:9047", locale="EN")
        assert isinstance(hw_c, fcc) and isinstance(hw_e, fcc)
        hc0, he0 = hw_c.conversations[0], hw_e.conversations[0]
        assert (hc0.origin_kind, hc0.origin_label) == ("gift_set", "花鸟喷泉")
        assert he0.origin_label == "Bird and Blossom Park"
        assert hc0.conditions == [cb(kind="time_night")]
        for pid, ok, oc, oe in (
            ("talk_type:FREE", None, "七天神像", "Statue of The Seven"),
            ("talk_type:GADGET", None, "阿圆", "Tubby"),
        ):
            pc, pe = gp(pid, locale="CHS").conversations[0], gp(pid, locale="EN").conversations[0]
            assert (pc.origin_kind, pc.origin_label, pe.origin_label) == (ok, oc, oe)


def test_redacted_speakers_and_phase2_autocomplete(p2: tuple[Path, str]) -> None:
    with qm.BundleSearcher(p2[0], manifest_sha256=p2[1]) as s:
        dlg = s.dialogue
        cc = dlg.get_collection_content("activity_talk:5365", channel="BETA", locale="CHS")
        assert isinstance(cc, qm.FlatCollectionContent)
        got_c = [(t.has_unredacted_speakers, t.metadata_speakers) for t in cc.redacted_talks]
        assert got_c == [(False, ["班尼特", "迪奥娜"]), (True, [])]
        pe = dlg.get_redacted_talks_page("activity_talk:5365", channel="BETA", locale="EN")
        got_e = [(t.has_unredacted_speakers, t.metadata_speakers) for t in pe.talks]
        assert got_e == [(False, ["Bennett", "Diona"]), (True, [])]
        ac = dlg.autocomplete_collections
        pairs = (
            "npc:1417=npc:1417||npc: 1417=npc:1417||homeworld:9047=homeworld:9047||"
            "homeworld:furniture:373175=homeworld:furniture:373175||"
            "homeworld:373175=homeworld:furniture:373175||gcg:9501=gcg:9501||"
            "role_combat:9500=role_combat:9500"
        )
        for pair in pairs.split("||"):
            q, exp = pair.split("=")
            hits = ac(q, locale="CHS")
            assert hits and hits[0].collection_id == exp, q
        ids = [h.collection_id for h in ac("蒙德", locale="CHS")]
        assert {"quest:101", "anecdote:10", "npc:4001"} <= set(ids)
        assert max(ids.index("quest:101"), ids.index("anecdote:10")) < ids.index("npc:4001")
