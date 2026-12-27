from __future__ import annotations

from pathlib import Path
from typing import cast

import httpx
import pytest
from litestar.testing import AsyncTestClient

from homodgcat.bundle.models import EffectiveLatestChannel
from homodgcat.core.types import Channel, QuestFamily
from homodgcat.dialogue.voice import (
    HERO_MERGED_VOICE_DIR,
    HERO_MERGED_VOICE_TOKEN,
    extract_node_voice_cues,
)
from homodgcat.query import (
    BundleSearcher,
    ChangelogRedactedVoiceCue,
    QueryLimits,
    RedactedVoiceCueView,
)
from homodgcat.web.codec import (
    decode_dialogue_changelog,
    decode_dialogue_collection,
    decode_dialogue_index,
)
from tests._fixtures import V73
from tests._sql_fixtures import SqliteBundleBuilder
from tests._web_helpers import assert_inertia_404, build_test_app, get_inertia, other_match

_RS_CHAPS = """\
REL\t10305\tWQ\t\t\t\t宫廷女仆的自我修养\tThe Royal Maid's Training\t1\t1\t0\t0
REL\t10312\tWQ\t\t\t\t宫廷女仆的自我修养\tThe Royal Maid's Training\t1\t1\t0\t0
REL\t10218\tEQ\t10218\t春曦画桃符·第一回\tPart I\t璃月港佳节兴\tFestivities Begin\t0\t0\t0\t0
REL\t10219\tEQ\t10218\t春曦画桃符·第二回\tPart II\t\
往生堂三日无主\tThree Days Without a Director\t0\t0\t0\t0
BETA\t10301\tEQ\t10301\t\t\t\t\t0\t0\t3\t1||BETA\t10302\tEQ\t10301\t\t\t\t\t0\t0\t2\t1"""
_RS_QUESTS = """\
REL\t77259\tWQ\t1\t《宫廷女仆特训计划》\tRoyal Maid Training Plan\t1\t1\t0\t10305\t77259\tQT_MAID\t
REL\t77260\tWQ\t2\t杯盏之间，答案之外\tBetween Cups and Answers\t1\t1\t0\t10312\t77259\tQT_MAID\t
REL\t77119\tWQ\t3\t(test)隐藏$HIDDEN\t(test)Hidden$HIDDEN\t0\t0\t0\t\t77259\t\t
REL\t40184\tEQ\t4\t璃月港佳节兴\tFestivities Begin\t0\t0\t0\t10218\t40184\t\t2036
REL\t40185\tEQ\t5\t往生堂三日无主\tThree Days Without a Director\t0\t0\t0\t10219\t40184\t\t2036
REL\t71107\tWQ\t6\t哐哐锵锵王山行\tWangshan Hall\t0\t0\t0\t\t71107\t\t
REL\t71108\tWQ\t7\t古华书剑谱\tGuhua Manual\t0\t0\t0\t\t71107\t\t
REL\t99901\tWQ\t8\t单任务系列\tSolo Series Quest\t0\t0\t0\t\t99901\t\t
BETA\t40258\tEQ\t1\t\t\t0\t0\t3\t10301\t40258\tQT_BETA\t2054
BETA\t40259\tEQ\t2\t\t\t0\t0\t2\t10302\t40258\tQT_BETA\t2054"""


def _oi(s: str) -> int | None:
    return int(s) if s else None


def _build_fixture_bundle(tmp_path: Path) -> Path:
    b = SqliteBundleBuilder(tmp_path / "bundle")
    b.versions(("7.2", "REL", 1, 0, 0), ("7.3", "REL", 1, 0, 0), ("7.3.50", "BETA", 1, 0, 0))
    b.spans((1, "7.3", "7.3-7.3.50"))
    b.text_pair(1, 2, "女仆训练第一句", "Maid training line one", V73, key="tk1")
    b.text_pair(3, 4, "女仆训练第二句", "Maid training line two", V73, key="tk2")
    b.role_types((1, "TALK_ROLE_NPC"))
    npc = ["TALK_ROLE_NPC"]
    b.speaker(
        1,
        "派蒙",
        "Paimon",
        in_beta=1,
        roles_rel=npc,
        roles_beta=npc,
        role_ids_rel=[1005],
        role_ids_beta=[1005],
        lines_rel=2,
    )
    b.speaker(2, "诺艾尔", "Noelle", roles_rel=npc, role_ids_rel=[1034], lines_rel=2)
    b.activity("REL", 2036, "春曦画桃符", "Springtime Charms")
    b.activity("BETA", 2054, "测试大活动", "Beta Flagship", is_new=1)
    for row in (p.split("\t") for line in _RS_CHAPS.splitlines() for p in line.split("||")):
        ch, cid, fam, gid, nc, ne, tc, te, cvs, lns, red, is_n = row
        kw: dict[str, object] = {
            "group_id": _oi(gid),
            "num": (nc, ne),
            "title": (tc, te),
            "convs": int(cvs),
            "lines": int(lns),
            "redacted": int(red),
            "is_new": int(is_n),
        }
        b.chapter(cast(Channel, ch), int(cid), cast(QuestFamily, fam), **kw)
    for row in (line.split("\t") for line in _RS_QUESTS.splitlines()):
        ch, qid, fam, ord_, tc, te, lns, cvs, red, chid, ser, tag, aid = row
        ch_t = cast(Channel, ch)
        q_i = int(qid)
        ckw: dict[str, object] = {
            "fam": cast(QuestFamily, fam),
            "order": int(ord_),
            "src_id": q_i,
            "lines": int(lns),
            "convs": int(cvs),
            "redacted": int(red),
        }
        b.collection(ch_t, f"quest:{q_i}", "quest", (tc, te), **ckw)
        b.quest(
            ch_t, q_i, chapter_id=_oi(chid), series=_oi(ser), tag=tag or None, activity_id=_oi(aid)
        )
    for cv, qid, nid, tk, c, e, spk, rid in (
        (1, 77259, 1001, "tk1", 1, 2, 1, "1005"),
        (2, 77260, 1002, "tk2", 3, 4, 2, "1034"),
    ):
        col = f"quest:{qid}"
        b.conv(cv, f"{col}/talk:{cv}", col, talk_id=cv)
        b.line(cv, cv, col, 0, nid, tk, chs=c, en=e, spk=spk, rt_id=1, role_id=rid)
        b.speaker_count("REL", col, spk, 1)
    b.cl_coll("REL", "quest:77259", 1, new_chs=1, new_en=1).cl_coll(
        "REL", "quest:77260", 1, new_chs=1
    )
    b.cl_coll("BETA", "quest:40258", 1, redacted=3).cl_coll("BETA", "quest:40259", 1, redacted=2)
    p1 = "VO_EQ/VO_pingmo/vo_EQ258_1_pingmo_01"
    h1 = "VO_EQ/VO_hero/vo_EQ258_2_hero_01"
    p2 = "VO_EQ/VO_pingmo/vo_EQ259_1_pingmo_01"
    for nid, take, stem, g in (
        (50001, 0, p1, 0),
        (50002, 0, h1, 2),
        (50002, 1, "VO_EQ/VO_heroine/vo_EQ258_2_heroine_01", 1),
        (50004, 0, p2, 0),
    ):
        b.voice_ref(nid, stem, take=take, gender=g, in_rel=0, in_beta=1)
    b.redacted_cue("BETA", "quest:40258", 0, HERO_MERGED_VOICE_DIR, HERO_MERGED_VOICE_TOKEN, 1, h1)
    b.redacted_cue("BETA", "quest:40258", 1, "VO_pingmo", "pingmo", 1, p1)
    b.redacted_cue("BETA", "quest:40259", 0, "VO_pingmo", "pingmo", 1, p2)
    b.redacted_talk(1, "BETA", "quest:40258", 0, talk_id=4025801, lines=3, voiced=2)
    b.redacted_talk(2, "BETA", "quest:40259", 0, talk_id=4025901, lines=2, voiced=1)
    for rt, sq, nid, tk, vd in (
        (1, 0, 50001, "rtk1", "+"),
        (1, 1, 50002, "rtk2", "+"),
        (1, 2, 50003, "rtk3", ""),
        (2, 0, 50004, "rtk4", "+"),
        (2, 1, 50005, "rtk5", ""),
    ):
        b.redacted_line(rt, sq, nid, tk, next_json=vd)
    bdir, _ = b.finalize(
        latest_rel="7.3",
        previous_rel="7.2",
        latest_beta="7.3.50",
        previous_beta_base="7.3",
        rel_effective=EffectiveLatestChannel(textmap="7.3"),
        beta_effective=EffectiveLatestChannel(textmap="7.3.50"),
        built_at_utc="2026-01-01T00:00:00Z",
    )
    return bdir


@pytest.mark.parametrize(
    ("stems", "expected"),
    [
        (
            [
                "VO_EQ/VO_heroine/vo_EQ1_heroine_01",
                "VO_EQ/VO_hero/vo_EQ1_hero_01",
                "VO_EQ/VO_paimon/vo_EQ1_paimon_01",
            ],
            {
                (HERO_MERGED_VOICE_DIR, HERO_MERGED_VOICE_TOKEN): "VO_EQ/VO_hero/vo_EQ1_hero_01",
                ("VO_paimon", "paimon"): "VO_EQ/VO_paimon/vo_EQ1_paimon_01",
            },
        ),
        (["VO_EQ/VO_hero/vo_EQ1_hero_01"], {("VO_hero", "hero"): "VO_EQ/VO_hero/vo_EQ1_hero_01"}),
        (
            ["VO_EQ/VO_heroine/vo_EQ1_heroine_01"],
            {("VO_heroine", "heroine"): "VO_EQ/VO_heroine/vo_EQ1_heroine_01"},
        ),
        (
            ["VO_AQ/VO_CS/vo_AQ1_heroine_modal_01", "VO_AQ/VO_CS/vo_AQ1_hero_modal_01"],
            {("VO_CS", HERO_MERGED_VOICE_TOKEN): "VO_AQ/VO_CS/vo_AQ1_hero_modal_01"},
        ),
        (
            ["VO_WQ/VO_NPC/vo_WQ1_hero_01", "VO_WQ/VO_NPC/vo_WQ1_heroine_01"],
            {("VO_NPC", HERO_MERGED_VOICE_TOKEN): "VO_WQ/VO_NPC/vo_WQ1_hero_01"},
        ),
        (
            ["VO_AQ/VO_CS/vo_AQ1_hero_modal_01"],
            {("VO_CS", "hero"): "VO_AQ/VO_CS/vo_AQ1_hero_modal_01"},
        ),
    ],
)
def test_extract_node_voice_cues_merges_hero_heroine_pairs_only(
    stems: list[str], expected: dict[tuple[str, str], str]
) -> None:
    assert extract_node_voice_cues(stems) == expected


def test_query_series_siblings_and_redacted_voice_leaderboard(tmp_path: Path) -> None:
    with BundleSearcher(_build_fixture_bundle(tmp_path), manifest_sha256=None) as s:
        dlg = s.dialogue
        assert dlg.browse_counts(channel="REL").quest_series == 3
        by_id = {x.series_id: x for x in dlg.list_quest_series(channel="REL", locale="CHS")}
        assert set(by_id) == {77259, 40184, 71107} and 99901 not in by_id
        s7 = by_id[77259]
        assert (s7.title, s7.quest_count, s7.chapter_count, s7.changelog_status) == (
            "宫廷女仆的自我修养",
            3,
            2,
            "new",
        )
        assert (by_id[40184].title, by_id[40184].changelog_status, by_id[71107].title) == (
            "春曦画桃符",
            None,
            "哐哐锵锵王山行",
        )
        en_new = dlg.list_quest_series(channel="REL", locale="EN", change_filter="new")
        assert [(x.series_id, x.changelog_status) for x in en_new] == [(77259, "new")]
        wq_s = dlg.list_quest_series(channel="REL", locale="CHS", quest_family="WQ")
        assert {x.series_id for x in wq_s} == {77259, 71107}
        d7 = dlg.get_quest_series(77259, channel="REL", locale="CHS")
        assert ([q.quest_id for q in d7.quests], [x.name for x in d7.speakers]) == (
            [77259, 77260, 77119],
            ["派蒙", "诺艾尔"],
        )
        with pytest.raises(KeyError):
            dlg.get_quest_series(99901, channel="REL", locale="CHS")
        c1 = dlg.get_collection("quest:77259", channel="REL", locale="CHS")
        assert (c1.collection.series, c1.collection.series_quest_count) == (77259, 3)
        assert c1.series_ref is not None
        sr1 = c1.series_ref
        assert (sr1.series_id, sr1.title, sr1.prev_quest_id, sr1.next_quest_id) == (
            77259,
            "宫廷女仆的自我修养",
            None,
            77260,
        )
        sr2 = dlg.get_collection("quest:77260", channel="REL", locale="CHS").series_ref
        sr3 = dlg.get_collection("quest:77119", channel="REL", locale="CHS").series_ref
        assert sr2 is not None and (sr2.prev_quest_id, sr2.next_quest_id) == (77259, 77119)
        assert sr3 is not None and (sr3.prev_quest_id, sr3.next_quest_id) == (77260, None)
        solo = dlg.get_collection("quest:99901", channel="REL", locale="CHS")
        assert (solo.series, solo.series_ref, solo.collection.series_quest_count) == (
            99901,
            None,
            1,
        )
        ch_sum = next(
            c for c in dlg.list_chapters(channel="REL", locale="CHS") if c.chapter_id == 10305
        )
        assert (ch_sum.quest_titles, ch_sum.series_ids) == (["《宫廷女仆特训计划》"], [77259])
        ch5 = dlg.get_chapter(10305, channel="REL", locale="CHS")
        assert (ch5.sibling_relation, ch5.sibling_group_id) == ("series", None)
        assert [(x.chapter_id, x.primary_quest_title) for x in ch5.sibling_chapters] == [
            (10305, "《宫廷女仆特训计划》"),
            (10312, "杯盏之间，答案之外"),
        ]
        ch18 = dlg.get_chapter(10218, channel="REL", locale="CHS")
        assert (ch18.sibling_relation, ch18.sibling_group_id) == ("group", 10218)
        assert [x.chapter_id for x in ch18.sibling_chapters] == [10218, 10219]
        ac = dlg.autocomplete_collections
        assert any(
            h.match_kind == "series" and h.series_id == 77259
            for h in ac("series:77259", channel="REL", locale="CHS")
        )
        assert all(
            h.match_kind != "series"
            for h in ac("宫廷女仆", channel="REL", locale="CHS", include_series=False)
        )
        assert any(
            h.match_kind == "series" and h.series_id == 77259
            for h in ac("宫廷女仆", channel="REL", locale="CHS")
        )
        assert not dlg.has_changelog_redacted_voice_cues(channel="REL")
        assert dlg.has_changelog_redacted_voice_cues(channel="BETA")
        p1, h1 = "VO_EQ/VO_pingmo/vo_EQ258_1_pingmo_01", "VO_EQ/VO_hero/vo_EQ258_2_hero_01"
        cv = ChangelogRedactedVoiceCue
        cues = dlg.changelog_redacted_voice_cues(channel="BETA")
        assert cues == [
            cv(
                voice_dir="VO_pingmo",
                voice_token="pingmo",
                voiced_line_count=2,
                collection_count=2,
                sample_file=p1,
            ),
            cv(
                voice_dir=HERO_MERGED_VOICE_DIR,
                voice_token=HERO_MERGED_VOICE_TOKEN,
                voiced_line_count=1,
                collection_count=1,
                sample_file=h1,
            ),
        ]
        assert (
            dlg.changelog_redacted_voice_cues(
                channel="BETA", kind="quest", quest_family="EQ", quest_tag="QT_BETA"
            )
            == cues
        )
        assert (
            dlg.changelog_redacted_voice_cues(channel="BETA", kind="quest", quest_family="WQ") == []
        )
        assert dlg.changelog_redacted_voice_cues(channel="BETA", quest_tag="QT_OTHER") == []
        pc = dlg.changelog_redacted_voice_collections(
            "VO_pingmo", "pingmo", channel="BETA", locale="CHS"
        )
        assert [c.collection_id for c in pc] == ["quest:40258", "quest:40259"]
        assert (
            dlg.changelog_redacted_voice_collections(
                "VO_pingmo", "pingmo", channel="BETA", locale="CHS", kind="quest", quest_family="WQ"
            )
            == []
        )
        cl = dlg.changelog(channel="BETA", locale="CHS").entries
        e58 = next(e for e in cl if e.collection.collection_id == "quest:40258")
        rv = RedactedVoiceCueView
        assert e58.redacted_voiced_line_count == 2
        assert e58.redacted_voice_cues == [
            rv(
                voice_dir=HERO_MERGED_VOICE_DIR,
                voice_token=HERO_MERGED_VOICE_TOKEN,
                voiced_line_count=1,
                sample_file=h1,
            ),
            rv(voice_dir="VO_pingmo", voice_token="pingmo", voiced_line_count=1, sample_file=p1),
        ]
        c301 = dlg.get_chapter(10301, channel="BETA", locale="CHS")
        assert (c301.redacted_voiced_line_count, len(c301.redacted_voice_cues)) == (2, 2)
        assert c301.quests[0].redacted_voiced_line_count == 2
        bs = dlg.get_quest_series(40258, channel="BETA", locale="CHS")
        assert (bs.series.title, bs.series.redacted_voiced_line_count) == ("测试大活动", 3)
        assert (
            bs.redacted_voice_cues[0].voice_dir,
            bs.redacted_voice_cues[0].voiced_line_count,
        ) == (
            "VO_pingmo",
            2,
        )


def test_web_codecs_new_params() -> None:
    lim = QueryLimits()
    assert (
        decode_dialogue_index(
            {"tab": "quests", "view": "series"}, limits=lim, has_beta=True
        ).quests_view
        == "series"
    )
    assert (
        decode_dialogue_index(
            {"tab": "chapters", "view": "series"}, limits=lim, has_beta=True
        ).quests_view
        == "quests"
    )
    st, err = decode_dialogue_collection({"cue": "VO_pingmo"}, limits=lim, has_beta=True)
    assert err is None and st.cue == "VO_pingmo"
    cl = decode_dialogue_changelog({"channel": "BETA", "view": "redacted_voice"}, has_beta=True)
    assert cl.view == "redacted_voice"


@pytest.mark.anyio
async def test_web_routes_series_and_redacted_voice(tmp_path: Path) -> None:
    app = build_test_app(_build_fixture_bundle(tmp_path), tmp_path)
    async with AsyncTestClient(app=app) as client:

        async def g(path: str, **p: str) -> httpx.Response:
            return await get_inertia(client, path, params=p or None)

        ip = (await g("/dialogue", tab="quests", view="series")).json()["props"]
        assert (ip["state"]["quests_view"], ip["quests_page"]) == ("series", None)
        assert {s["series_id"] for s in ip["quest_series"]} == {77259, 40184, 71107}
        sr = await get_inertia(client, "/dialogue/series/77259", component="DialogueSeries")
        assert sr.json()["props"]["series"]["series"]["title"] == "宫廷女仆的自我修养"
        await assert_inertia_404(
            client,
            "/dialogue/series/40258",
            reason="dialogue_series",
            other_channel_match=other_match(
                "BETA", "7.3.50", "/dialogue/series/40258?channel=BETA"
            ),
        )
        clr = (await g("/changelog/dialogue", view="redacted_voice")).json()["props"]
        assert (clr["dialogue_has_redacted_voice_cues"], clr["dialogue_state"]["view"]) == (
            False,
            "collections",
        )
        assert clr["dialogue_changelog"] is not None
        assert (clr["dialogue_added_speakers"], clr["dialogue_redacted_voice_cues"]) == (None, None)
        assert clr["dialogue_tab_counts"]["redacted_voice"] == 0
        clb = (await g("/changelog/dialogue", channel="BETA", view="redacted_voice")).json()[
            "props"
        ]
        assert (clb["dialogue_has_redacted_voice_cues"], clb["dialogue_state"]["view"]) == (
            True,
            "redacted_voice",
        )
        assert (clb["dialogue_changelog"], clb["dialogue_added_speakers"]) == (None, None)
        assert len(clb["dialogue_redacted_voice_cues"]) == 2
        assert clb["dialogue_tab_counts"]["redacted_voice"] == 2
        p_vc = (
            await get_inertia(
                client,
                "/changelog/dialogue",
                params={"channel": "BETA", "view": "redacted_voice"},
                headers={
                    "X-Inertia-Partial-Component": "Changelog",
                    "X-Inertia-Partial-Data": "dialogue_state,dialogue_redacted_voice_cues",
                },
            )
        ).json()["props"]
        assert set(p_vc) - {"csrf_token", "errors"} == {
            "dialogue_state",
            "dialogue_redacted_voice_cues",
        }
        assert len(p_vc["dialogue_redacted_voice_cues"]) == 2
        ep = "/_internal/dialogue/changelog-redacted-voice-collections"
        bp = {"channel": "BETA", "voice_dir": "VO_pingmo", "voice_token": "pingmo"}
        rh = await client.get(ep, params=bp)
        assert rh.status_code == 200
        assert [x["collection_id"] for x in rh.json()["items"]] == ["quest:40258", "quest:40259"]
        rhf = await client.get(ep, params={**bp, "kind": "quest", "family": "EQ", "tag": "QT_BETA"})
        assert rhf.status_code == 200 and len(rhf.json()["items"]) == 2
        assert (await client.get(ep, params={"channel": "BETA"})).status_code == 400
        ac_ep = "/_internal/autocomplete/collections"
        rac = await client.get(ac_ep, params={"q": "宫廷女仆", "include_series": "0"})
        assert rac.status_code == 200 and all(
            x["match_kind"] != "series" for x in rac.json()["items"]
        )
        assert (
            await client.get(ac_ep, params={"q": "宫廷女仆", "include_series": "maybe"})
        ).status_code == 400


def test_sibling_symmetry_hidden_title_act_order_and_multifamily_autocomplete(
    tmp_path: Path,
) -> None:
    bdir = _build_fixture_bundle(tmp_path)
    b = SqliteBundleBuilder(bdir, init_schema=False)
    for cid, gid, num, title, qc in (
        (10501, 10501, ("活动·终局", "Finale"), ("终局章", "Finale Chapter"), 2),
        (10502, 10501, ("活动·尾声", "Epilogue"), ("尾声章", "Epilogue Chapter"), 1),
        (10509, None, ("活动·后日谈", "Afterword"), ("后日谈章", "Afterword Chapter"), 1),
    ):
        b.chapter("REL", cid, "EQ", group_id=gid, num=num, title=title, quests=qc)
    extra_q: tuple[tuple[int, QuestFamily, int, str, str, int | None, int, int], ...] = (
        (80500, "EQ", 10, "(test)控制隐藏$HIDDEN", "(test)Hidden$HIDDEN", 10501, 0, 80501),
        (80501, "EQ", 11, "真正的终局任务", "Real Finale Quest", 10501, 1, 80501),
        (80502, "EQ", 12, "尾声任务", "Epilogue Quest", 10502, 0, 80501),
        (80509, "EQ", 13, "后日谈任务", "Afterword Quest", 10509, 0, 80501),
        (80601, "AQ", 14, "魔神抉择任务", "Archon Choice Quest", None, 0, 80601),
        (80602, "WQ", 15, "世界后续任务", "World Followup Quest", None, 0, 80601),
        (80603, "AQ", 16, "魔神独有支线", "Archon Exclusive Step", None, 0, 80601),
    )
    for qid, fam, ord_, tc, te, chid, seq, ser in extra_q:
        b.collection("REL", f"quest:{qid}", "quest", (tc, te), fam=fam, order=ord_, src_id=qid)
        b.quest("REL", qid, chapter_id=chid, seq=seq, series=ser)
    b.commit_close()
    with BundleSearcher(bdir, manifest_sha256=None) as s:
        dlg = s.dialogue
        cf = dlg.get_chapter(10501, channel="REL", locale="CHS")
        ca = dlg.get_chapter(10509, channel="REL", locale="CHS")
        assert [x.chapter_id for x in cf.sibling_chapters] == [10501, 10502, 10509]
        assert [x.chapter_id for x in ca.sibling_chapters] == [10501, 10502, 10509]
        assert (cf.sibling_relation, ca.sibling_relation) == ("series", "series")
        assert cf.sibling_chapters[0].primary_quest_title == "真正的终局任务"
        aq_h = dlg.autocomplete_collections(
            "魔神独有支线", channel="REL", locale="CHS", quest_family="WQ"
        )
        assert not any(h.match_kind == "series" and h.series_id == 80601 for h in aq_h)
        wq_h = dlg.autocomplete_collections(
            "世界后续", channel="REL", locale="CHS", quest_family="WQ"
        )
        s_h = [h for h in wq_h if h.match_kind == "series" and h.series_id == 80601]
        assert len(s_h) == 1 and s_h[0].quest_family == "WQ"
