from __future__ import annotations

from pathlib import Path

import httpx
import msgspec
import pytest
from litestar.testing import AsyncTestClient

from homodgcat.bundle.models import EffectiveLatest, EffectiveLatestChannel
from homodgcat.query import QueryLimits
from homodgcat.web.codec import (
    decode_dialogue_changelog,
    decode_dialogue_collection,
    decode_dialogue_index,
    decode_doc_keys_request,
    decode_text_search,
    parse_channel,
)
from homodgcat.web.models import WEB_EXPORTED_TYPES, BundleInfo
from homodgcat.web.typegen import render_typescript_types, sync_typescript_types
from tests._fixtures import row
from tests._sql_fixtures import build_beta_dialogue_bundle
from tests._web_helpers import (
    GetClient,
    assert_inertia_404,
    build_test_app,
    get_inertia,
    other_match,
)

_DL, _CL = "/dialogue", "/changelog/dialogue"
_DC, _DV = "/dialogue/collections", "/dialogue/conversations"
_ACS, _ACC = "/_internal/autocomplete/speakers", "/_internal/autocomplete/collections"
_CS, _CSC = (
    "/_internal/dialogue/collection-speakers",
    "/_internal/dialogue/changelog-speaker-collections",
)


async def _g(c: GetClient[httpx.Response], path: str, **p: str) -> httpx.Response:
    return await get_inertia(c, path, params=p or None)


def test_generated_typescript_types_match_web_models(tmp_path: Path) -> None:
    expected = render_typescript_types(WEB_EXPORTED_TYPES)
    gp, updated = sync_typescript_types(tmp_path / "types.ts", WEB_EXPORTED_TYPES)
    assert updated and gp.is_file()
    actual = gp.read_text(encoding="utf-8")
    assert actual == expected
    snips = (
        "has_rel_dialogue: boolean;||has_beta_dialogue: boolean;||redacted_talk_count?: number;||"
        "secondary_speaker_name?: string | null;||export interface RedactedTalksPageResponse||"
        'redacted_page?: RedactedTalksPageResponse | null;||view?: "conversations" | "redacted";||'
        "export interface DialogueChangelogTabCounts||"
        "dialogue_tab_counts?: DialogueChangelogTabCounts | null;||"
        "export interface VersionSpanRange {||value_span_ranges: VersionSpanRange[];||"
        "value_last_seen: string;||value_first_seen_seqs: Record<string, number>;||"
        'scope: "all" | "latest" | "removed" | "snapshot";||as_of_version: string | null;||'
        "last_seen_min: string | null;||last_seen_max: string | null;||seq_idx: number;"
    )
    assert all(s in actual for s in snips.split("||"))


def test_channel_codec_and_bundle_info_helpers() -> None:
    pc_cases = (
        (None, True, True, "REL"),
        ("BETA", True, True, "BETA"),
        ("BETA", False, True, "REL"),
        ("REL", True, False, "BETA"),
        (None, True, False, "BETA"),
        ("BETA", False, False, "REL"),
    )
    for raw, hb, hr, exp in pc_cases:
        assert parse_channel(raw, has_beta=hb, has_rel=hr) == exp
    errs: list[str] = []
    assert parse_channel("REL", has_beta=True, has_rel=False, errors=errs) == "BETA" and errs
    lim = QueryLimits()
    for ch, hb, hr, exp in (
        ("BETA", True, True, "BETA"),
        ("BETA", False, True, "REL"),
        ("REL", True, False, "BETA"),
    ):
        assert (
            decode_dialogue_index({"channel": ch}, limits=lim, has_beta=hb, has_rel=hr).channel
            == exp
        )
    for params, exp_v in (
        ({"channel": "BETA", "changes": "1"}, "conversations"),
        ({"channel": "BETA", "view": "REDACTED"}, "redacted"),
        ({"channel": "BETA", "view": "unknown"}, "conversations"),
    ):
        st, err = decode_dialogue_collection(params, limits=lim, has_beta=True, has_rel=True)
        assert err is None and (st.channel, st.view) == ("BETA", exp_v)
    assert (
        decode_dialogue_changelog({"channel": "BETA"}, has_beta=True, has_rel=True).channel
        == "BETA"
    )
    ok = decode_text_search(
        {"channel": "BETA", "speaker": "BetaHero", "refs": "dialogue"},
        has_beta=True,
        limits=lim,
        has_rel_dialogue=True,
        has_beta_dialogue=True,
    )
    assert ok.error is None and ok.search_request is not None
    for params, hrd, hbd, exp_s in (
        ({"channel": "BETA", "speaker": "BetaHero"}, True, False, "BETA"),
        ({"channel": "REL", "refs": "dialogue"}, False, True, "REL"),
    ):
        bad = decode_text_search(
            params, has_beta=True, limits=lim, has_rel_dialogue=hrd, has_beta_dialogue=hbd
        )
        assert bad.error is not None and exp_s in bad.error
    dk_p = {"doc_id": "5", "channel": "BETA", "speaker": "BetaHero"}
    dk = decode_doc_keys_request(
        dk_p, has_beta=True, limits=lim, has_rel_dialogue=True, has_beta_dialogue=True
    )
    assert (dk.channel, dk.speaker_name) == ("BETA", "BetaHero")
    with pytest.raises(ValueError, match="BETA"):
        decode_doc_keys_request(
            dk_p, has_beta=True, limits=lim, has_rel_dialogue=True, has_beta_dialogue=False
        )
    bi_k = (
        "manifest_sha256 short_sha built_at_utc latest_rel previous_rel latest_beta "
        "previous_beta_base effective_latest has_beta has_rel_dialogue has_beta_dialogue dev_mode"
    )
    bi_v = (
        "a" * 64,
        "a" * 8,
        "2026-01-01T00:00:00Z",
        "7.3",
        "7.2",
        "7.3.50",
        "7.3",
        EffectiveLatest(rel=EffectiveLatestChannel()),
        True,
        False,
        True,
        False,
    )
    info = msgspec.convert(row(bi_k, bi_v), BundleInfo)
    assert not info.has_dialogue("REL") and info.has_dialogue("BETA")


@pytest.mark.anyio
async def test_dual_channel_dialogue_routes_cache_isolation_and_helpers(tmp_path: Path) -> None:
    bdir, pin = build_beta_dialogue_bundle(tmp_path / "bundle", variant="web")
    v, app = pin[:8], build_test_app(bdir, tmp_path / "webenv")
    async with AsyncTestClient(app=app) as c:
        rp = (await _g(c, "/")).json()["props"]
        el, ps, st = rp["bundle"]["effective_latest"], rp["patch_summary"], rp["archive_stats"]
        assert (rp["bundle"]["has_rel_dialogue"], rp["bundle"]["has_beta_dialogue"]) == (True, True)
        assert (el["rel"]["dialogue"], el["beta"]["dialogue"]) == ("7.3", "7.3.50")
        assert (st["dialogue_collections"], st["dialogue_speakers"]) == (7, 3)
        assert (ps["channel"], ps["dialogue_collections"], ps["dialogue_speakers"]) == ("REL", 1, 1)
        bp = (await _g(c, "/?channel=BETA")).json()["props"]
        bps = bp["patch_summary"]
        assert (bp["channel"], bps["channel"], bps["dialogue_collections"]) == ("BETA", "BETA", 3)
        assert (bps["dialogue_collections_chs"], bps["dialogue_collections_en"]) == (3, 3)
        assert (bps["dialogue_speakers_chs"], bps["dialogue_speakers_en"]) == (2, 2)
        ir = (await _g(c, _DL, tab="chapters", locale="EN")).json()["props"]
        ib = (await _g(c, _DL, channel="BETA", tab="chapters", locale="EN")).json()["props"]
        assert (ir["state"]["channel"], [x["chapter_id"] for x in ir["chapters"]]) == ("REL", [10])
        assert (ir["chapters"][0]["title"], ir["counts"]["chapters"]) == ("Rel Chapter", 1)
        assert (ib["state"]["channel"], [x["chapter_id"] for x in ib["chapters"]]) == (
            "BETA",
            [10, 20],
        )
        assert (ib["chapters"][0]["title"], ib["chapters"][1]["redacted_line_count"]) == (
            "Beta Shared Chapter",
            8,
        )
        assert ib["counts"]["chapters"] == 2
        tabs = (
            ("quests", "quests_page"),
            ("tags", "quest_tags"),
            ("events", "activities"),
            ("anecdotes", "anecdotes"),
            ("pools", "pools"),
        )
        for tab, key in tabs:
            rt = (await _g(c, _DL, tab=tab, locale="EN")).json()["props"]
            bt = (await _g(c, _DL, channel="BETA", tab=tab, locale="EN")).json()["props"]
            assert rt["state"]["channel"] == "REL" and bt["state"]["channel"] == "BETA" and bt[key]
            if tab == "anecdotes":
                assert [a["collection_id"] for a in bt["anecdotes"]] == ["anecdote:20"]
            elif tab == "pools":
                assert [p["collection_id"] for p in bt["pools"]] == ["global_dialog"]
        ch20 = (await _g(c, f"{_DL}/chapters/20", channel="BETA", locale="EN")).json()["props"]
        assert (ch20["channel"], ch20["chapter"]["chapter"]["redacted_line_count"]) == ("BETA", 8)
        c10r = (await _g(c, f"{_DL}/chapters/10", channel="REL", locale="EN")).json()["props"]
        c10b = (await _g(c, f"{_DL}/chapters/10", channel="BETA", locale="EN")).json()["props"]
        assert c10r["chapter"]["chapter"]["title"] == "Rel Chapter"
        assert c10b["chapter"]["chapter"]["title"] == "Beta Shared Chapter"
        act = (await _g(c, f"{_DL}/activities/600", channel="BETA", locale="EN")).json()["props"]
        assert (act["channel"], act["activity"]["title"]) == ("BETA", "Beta Event")
        tg = (await _g(c, f"{_DL}/tags/BetaMixedTag", channel="BETA", locale="EN")).json()["props"]
        assert tg["channel"] == "BETA" and any(
            t["tag"] == "BetaRedactedTag" for t in tg["all_tags"]
        )
        q100r = (await _g(c, f"{_DC}/quest:100", channel="REL", locale="EN")).json()["props"]
        q100b = (await _g(c, f"{_DC}/quest:100", channel="BETA", locale="EN")).json()["props"]
        assert q100r["detail"]["collection"]["title"] == "Shared Quest REL"
        assert q100b["detail"]["collection"]["title"] == "Shared Quest BETA"
        q201 = (await _g(c, f"{_DC}/quest:201", channel="BETA", locale="EN")).json()["props"]
        assert (q201["state"]["channel"], q201["detail"]["collection"]["redacted_line_count"]) == (
            "BETA",
            5,
        )
        assert q201["detail"]["changelog_redacted_line_count"] == 5
        pp = (await _g(c, f"{_DC}/global_dialog", channel="BETA", locale="EN")).json()["props"][
            "pool_page"
        ]
        pw = (
            await _g(c, f"{_DC}/global_dialog", channel="BETA", locale="EN", node="700101")
        ).json()["props"]["pool_window"]
        assert (pp["total_conversations"], pp["channel"]) == (1, "BETA")
        assert (pw["target_dialog_node_id"], pw["channel"]) == (700101, "BETA")
        assert (await _g(c, f"{_DV}/talk:beta_only", channel="BETA", locale="EN")).json()["props"][
            "channel"
        ] == "BETA"
        cvr = (await _g(c, f"{_DV}/talk:shared_conv", channel="REL", locale="EN")).json()["props"]
        cvb = (await _g(c, f"{_DV}/talk:shared_conv", channel="BETA", locale="EN")).json()["props"]
        assert (cvr["data"]["collection_title"], cvb["data"]["collection_title"]) == (
            "Shared Quest REL",
            "Shared Quest BETA",
        )
        nf_raw = """\
/dialogue/chapters/20\tlocale=EN\tdialogue_chapter\t20\tBETA\t?channel=BETA&locale=EN
/dialogue/activities/600\tchannel=REL\tdialogue_activity\t\tBETA\t?channel=BETA
/dialogue/activities/500\tchannel=BETA\t\t\tREL\t
/dialogue/tags/BetaMixedTag\tchannel=REL\tdialogue_tag\t\tBETA\t?channel=BETA
/dialogue/tags/RelTag\tchannel=BETA\t\t\tREL\t
/dialogue/collections/quest:201\tchannel=REL\tdialogue_collection\t\tBETA\t?channel=BETA
/dialogue/collections/quest:101\tchannel=BETA\t\t\tREL\t
/dialogue/collections/quest:999999\tchannel=REL\t\t\t\t
/dialogue/conversations/talk:beta_only\tchannel=REL&locale=EN\tdialogue_conversation\t\tBETA\t?channel=BETA&locale=EN
/dialogue/conversations/talk:rel_only\tchannel=BETA&locale=EN\t\t\tREL\t?locale=EN"""
        for path, qs_in, rsn, rid, tch, qs in (ln.split("\t") for ln in nf_raw.splitlines()):
            params: dict[str, str] = {
                k: v for k, _, v in (kv.partition("=") for kv in qs_in.split("&"))
            }
            m = (
                other_match(
                    "BETA" if tch == "BETA" else "REL",
                    "7.3.50" if tch == "BETA" else "7.3",
                    f"{path}{qs}",
                )
                if tch
                else None
            )
            await assert_inertia_404(
                c,
                path,
                params=params,
                reason=rsn or None,
                resource_id=rid or None,
                other_channel_match=m,
            )
        clr = (await _g(c, _CL, channel="REL", locale="EN")).json()["props"]
        clb = (await _g(c, _CL, channel="BETA", locale="EN")).json()["props"]
        dcr, dcb = clr["dialogue_changelog"], clb["dialogue_changelog"]
        assert (clr["dialogue_state"]["channel"], clr["patch_summary"]["channel"]) == ("REL", "REL")
        assert (dcr["from_version"], dcr["to_version"]) == ("7.2", "7.3")
        assert (
            clb["dialogue_state"]["channel"],
            clb["patch_summary"]["channel"],
            clb["state"]["channel"],
        ) == ("BETA", "BETA", "BETA")
        assert (dcb["channel"], dcb["from_version"], dcb["to_version"]) == ("BETA", "7.3", "7.3.50")
        assert {e["collection"]["collection_id"] for e in dcb["entries"]} == {
            "quest:200",
            "quest:201",
            "global_dialog",
        }
        assert (clb["dialogue_added_speakers"], clb["dialogue_redacted_voice_cues"]) == (None, None)
        assert clb["dialogue_tab_counts"] == {
            "collections": 3,
            "speakers": 2,
            "redacted_voice": 0,
        }
        clb_sp = (await _g(c, _CL, channel="BETA", locale="EN", view="speakers")).json()["props"]
        assert (clb_sp["dialogue_changelog"], clb_sp["dialogue_redacted_voice_cues"]) == (
            None,
            None,
        )
        assert clb_sp["dialogue_tab_counts"] == {
            "collections": 3,
            "speakers": 2,
            "redacted_voice": 0,
        }
        bspk = {s["name"]: s["is_metadata_fallback"] for s in clb_sp["dialogue_added_speakers"]}
        assert (bspk["BetaHero"], bspk["MetaGhost"]) == (False, True)
        p_sp = (
            await get_inertia(
                c,
                _CL,
                params={"channel": "BETA", "locale": "EN", "view": "speakers"},
                headers={
                    "X-Inertia-Partial-Component": "Changelog",
                    "X-Inertia-Partial-Data": "dialogue_state,dialogue_added_speakers",
                },
            )
        ).json()["props"]
        assert set(p_sp) - {"csrf_token", "errors"} == {
            "dialogue_state",
            "dialogue_added_speakers",
        }
        assert p_sp["dialogue_state"]["view"] == "speakers"
        assert {s["name"] for s in p_sp["dialogue_added_speakers"]} == {"BetaHero", "MetaGhost"}
        p_cl = (
            await get_inertia(
                c,
                _CL,
                params={"channel": "BETA", "locale": "EN", "view": "collections"},
                headers={
                    "X-Inertia-Partial-Component": "Changelog",
                    "X-Inertia-Partial-Data": "dialogue_state,dialogue_changelog",
                },
            )
        ).json()["props"]
        assert set(p_cl) - {"csrf_token", "errors"} == {"dialogue_state", "dialogue_changelog"}
        assert len(p_cl["dialogue_changelog"]["entries"]) == 3
        p_ex = (
            await get_inertia(
                c,
                _CL,
                params={"channel": "BETA", "locale": "EN", "view": "collections"},
                headers={
                    "X-Inertia-Partial-Component": "Changelog",
                    "X-Inertia-Partial-Data": "dialogue_added_speakers",
                },
            )
        ).json()["props"]
        assert set(p_ex) - {"csrf_token", "errors"} == {"dialogue_added_speakers"}
        assert {s["name"] for s in p_ex["dialogue_added_speakers"]} == {"BetaHero", "MetaGhost"}
        tp = (await _g(c, "/text", channel="BETA", locale="EN", speaker="BetaHero")).json()["props"]
        assert tp["error"] is None and tp["response"]["total"] == 3
        assert any(
            r["collection_id"] == "quest:200"
            for h in tp["response"]["hits"]
            for k in h["keys"]
            for r in k["dialogue_refs"]
        )
        for pk, pv, lbl in (
            ("collection", "quest:200", "Beta Mixed Quest"),
            ("chapter", "20", "Chapter II · Beta Chapter"),
            ("activity", "600", "Beta Event"),
        ):
            assert (await _g(c, "/text", channel="BETA", locale="EN", **{pk: pv})).json()["props"][
                "active_container_label"
            ] == lbl
        acs = await c.get(_ACS, params={"q": "Beta", "channel": "BETA", "locale": "EN", "v": v})
        assert acs.status_code == 200 and "immutable" in acs.headers["cache-control"]
        assert "Accept-Encoding" in acs.headers["vary"] and [
            s["name"] for s in acs.json()["items"]
        ] == ["BetaHero"]
        for path, q, ch in ((_ACS, "Meta", "BETA"), (_ACS, "Beta", "REL"), (_ACC, "Beta", "REL")):
            r = await c.get(path, params={"q": q, "channel": ch, "locale": "EN"})
            assert r.status_code == 200 and r.json()["items"] == []
        acc = await c.get(_ACC, params={"q": "Beta", "channel": "BETA", "locale": "EN", "v": v})
        assert (
            acc.status_code == 200
            and "immutable" in acc.headers["cache-control"]
            and acc.json()["items"]
        )
        csr = await c.get(
            _CS, params={"collection": "quest:100", "channel": "REL", "locale": "EN", "v": v}
        )
        csb = await c.get(
            _CS, params={"collection": "quest:100", "channel": "BETA", "locale": "EN", "v": v}
        )
        assert csr.status_code == 200 and csb.status_code == 200
        assert (csr.json()["channel"], {s["name"] for s in csr.json()["items"]}) == (
            "REL",
            {"RelSpeaker", "SharedGuide"},
        )
        assert (csb.json()["channel"], {s["name"] for s in csb.json()["items"]}) == (
            "BETA",
            {"SharedGuide"},
        )
        cs2 = await c.get(
            _CS, params={"collection": "quest:200", "channel": "BETA", "locale": "EN"}
        )
        assert cs2.status_code == 200
        bn = {s["name"]: s["is_metadata_fallback"] for s in cs2.json()["items"]}
        assert (bn["BetaHero"], bn["MetaGhost"]) == (False, True)
        csm = await c.get(_CS, params={"collection": "quest:200", "channel": "REL", "locale": "EN"})
        assert csm.status_code == 404 and csm.headers.get("cache-control") == "no-store"
        assert not csm.json()["detail"].startswith("'")
        hb = app.state.web_runtime.cache.stats().hits
        c404 = await assert_inertia_404(
            c,
            f"{_DC}/quest:200",
            params={"channel": "REL", "locale": "EN"},
            other_channel_match=other_match(
                "BETA", "7.3.50", f"{_DC}/quest:200?channel=BETA&locale=EN"
            ),
        )
        await _g(c, c404.json()["props"]["other_channel_match"]["url"])
        assert app.state.web_runtime.cache.stats().hits > hb
        cscb = await c.get(
            _CSC, params={"speaker": "BetaHero", "channel": "BETA", "locale": "EN", "v": v}
        )
        assert cscb.status_code == 200 and "immutable" in cscb.headers["cache-control"]
        assert cscb.json()["channel"] == "BETA"
        assert {x["collection_id"] for x in cscb.json()["items"]} == {
            "quest:200",
            "quest:201",
            "global_dialog",
        }
        cscr = await c.get(_CSC, params={"speaker": "BetaHero", "channel": "REL", "locale": "EN"})
        assert cscr.status_code == 200 and (cscr.json()["channel"], cscr.json()["items"]) == (
            "REL",
            [],
        )
        dk = await c.get(
            "/_internal/text/doc-keys",
            params={"doc_id": "6", "channel": "BETA", "locale": "EN", "speaker": "BetaHero"},
        )
        assert dk.status_code == 200 and (dk.json()["total"], dk.json()["keys"][0]["text_key"]) == (
            1,
            "k_beta_mod",
        )


@pytest.mark.anyio
async def test_degraded_beta_dialogue_bundle_behavior(tmp_path: Path) -> None:
    bdir, _ = build_beta_dialogue_bundle(tmp_path / "bundle", variant="web", beta_dialogue=False)
    async with AsyncTestClient(app=build_test_app(bdir, tmp_path / "webenv")) as c:
        hp = (await _g(c, "/?channel=BETA")).json()["props"]
        bd, ps = hp["bundle"], hp["patch_summary"]
        assert (bd["has_beta"], bd["has_rel_dialogue"], bd["has_beta_dialogue"]) == (
            True,
            True,
            False,
        )
        assert (ps["channel"], ps["dialogue_collections"], ps["dialogue_speakers"]) == (
            "BETA",
            None,
            None,
        )
        idx = (await _g(c, _DL, channel="BETA", locale="EN")).json()["props"]
        assert (idx["state"]["channel"], idx["chapters"][0]["title"]) == ("REL", "Rel Chapter")
        cl = (await _g(c, _CL, channel="BETA", locale="EN")).json()["props"]
        assert (cl["dialogue_state"]["channel"], cl["patch_summary"]["channel"]) == ("REL", "REL")
        assert cl["dialogue_changelog"]["from_version"] == "7.2"
        assert (await _g(c, f"{_DL}/chapters/10", channel="BETA", locale="EN")).json()["props"][
            "channel"
        ] == "REL"
        assert (await _g(c, f"{_DC}/quest:100", channel="BETA", locale="EN")).json()["props"][
            "state"
        ]["channel"] == "REL"
        te = (await _g(c, "/text", channel="BETA", speaker="RelSpeaker")).json()["props"]
        assert te["error"] is not None and te["response"] is None
        bad: tuple[tuple[str, dict[str, str]], ...] = (
            ("/_internal/text/doc-keys", {"doc_id": "1", "speaker": "RelSpeaker"}),
            (_ACS, {"q": "Rel", "locale": "EN"}),
            (_ACC, {"q": "Rel", "locale": "EN"}),
            (_CS, {"collection": "quest:100", "locale": "EN"}),
            (_CSC, {"speaker": "RelSpeaker", "locale": "EN"}),
        )
        for path, params in bad:
            assert (await c.get(path, params={"channel": "BETA", **params})).status_code == 400


@pytest.mark.anyio
async def test_degraded_rel_dialogue_and_no_dialogue_bundles(tmp_path: Path) -> None:
    b1, _ = build_beta_dialogue_bundle(
        tmp_path / "b1", variant="web", rel_dialogue=False, beta_dialogue=True
    )
    async with AsyncTestClient(app=build_test_app(b1, tmp_path / "w1")) as c:
        hr = (await _g(c, "/?channel=REL")).json()["props"]
        assert (hr["bundle"]["has_rel_dialogue"], hr["bundle"]["has_beta_dialogue"]) == (
            False,
            True,
        )
        assert hr["patch_summary"]["dialogue_collections"] is None
        assert (await _g(c, "/?channel=BETA")).json()["props"]["patch_summary"][
            "dialogue_collections"
        ] == 3
        idx = (await _g(c, _DL, channel="REL", locale="EN")).json()["props"]
        assert (idx["state"]["channel"], [x["chapter_id"] for x in idx["chapters"]]) == (
            "BETA",
            [10, 20],
        )
        cl = (await _g(c, _CL, channel="REL", locale="EN")).json()["props"]
        assert (cl["dialogue_state"]["channel"], cl["patch_summary"]["channel"]) == ("BETA", "BETA")
        assert (await _g(c, f"{_DC}/quest:200", channel="REL", locale="EN")).json()["props"][
            "state"
        ]["channel"] == "BETA"
        assert (await _g(c, "/text", channel="REL", refs="dialogue")).json()["props"][
            "error"
        ] is not None
        tb = (await _g(c, "/text", channel="BETA", locale="EN", speaker="BetaHero")).json()["props"]
        assert (tb["error"], tb["response"]["total"]) == (None, 3)
        for path, ch in ((_ACS, "REL"), (_ACS, ""), (_ACS, "  "), (_ACC, "REL")):
            assert (
                await c.get(path, params={"q": "Beta", "channel": ch, "locale": "EN"})
            ).status_code == 400
        await assert_inertia_404(
            c, _DL, params={"channel": "bogus", "locale": "EN"}, reason="channel", channel="BETA"
        )
        ok = await c.get(_ACS, params={"q": "Beta", "channel": "BETA", "locale": "EN"})
        assert ok.status_code == 200 and [x["name"] for x in ok.json()["items"]] == ["BetaHero"]

    b2, _ = build_beta_dialogue_bundle(
        tmp_path / "b2", variant="web", rel_dialogue=False, beta_dialogue=False
    )
    async with AsyncTestClient(app=build_test_app(b2, tmp_path / "w2")) as c:
        cl = (await _g(c, _CL)).json()["props"]
        assert (
            cl["dialogue_state"]["channel"],
            cl["dialogue_changelog"],
            cl["dialogue_added_speakers"],
            cl["dialogue_redacted_voice_cues"],
            cl["dialogue_tab_counts"],
        ) == ("REL", None, None, None, None)
        assert (await c.get(_ACS, params={"q": "a", "channel": ""})).status_code == 400
        assert (await _g(c, _DL)).json()["props"]["counts"]["chapters"] == 0
        await assert_inertia_404(c, f"{_DL}/chapters/10", other_channel_match=None)

    b3, _ = build_beta_dialogue_bundle(
        tmp_path / "b3", variant="web", has_beta=False, rel_dialogue=True, beta_dialogue=False
    )
    async with AsyncTestClient(app=build_test_app(b3, tmp_path / "w3")) as c:
        assert (await c.get(_ACS, params={"q": "Rel", "channel": "BETA"})).status_code == 400


@pytest.mark.anyio
async def test_web_redacted_talks_view_quest_search_and_changelog_tag_scoping(
    tmp_path: Path,
) -> None:
    bdir, _ = build_beta_dialogue_bundle(
        tmp_path / "bundle", variant="web", with_redacted_pool=True
    )
    async with AsyncTestClient(app=build_test_app(bdir, tmp_path / "webenv")) as c:
        gd = f"{_DC}/global_dialog"
        cv = (await _g(c, gd, channel="BETA", locale="EN", secondary="CHS")).json()["props"]
        assert (cv["state"]["view"], cv["detail"]["redacted_talk_count"], cv["redacted_page"]) == (
            "conversations",
            2,
            None,
        )
        assert (cv["pool_page"]["total_conversations"], cv["pool_page"]["redacted_talks"]) == (
            1,
            [],
        )
        for pg, off, se, sc in (
            ("1", 0, "BetaHero", "测试服主角"),
            ("2", 1, "SharedGuide", "共享向导"),
        ):
            p = {
                "channel": "BETA",
                "locale": "EN",
                "secondary": "CHS",
                "view": "redacted",
                "limit": "1",
                "page": pg,
            }
            rp = (await _g(c, gd, **p)).json()["props"]
            assert (rp["state"]["view"], rp["pool_page"], rp["pool_window"]) == (
                "redacted",
                None,
                None,
            )
            pg_, ln = rp["redacted_page"], rp["redacted_page"]["talks"][0]["lines"][0]
            assert (pg_["total_talks"], pg_["offset"], len(pg_["talks"])) == (2, off, 1)
            assert (ln["speaker_name"], ln["secondary_speaker_name"]) == (se, sc)
        er = (await _g(c, f"{_DC}/reminder", channel="BETA", locale="EN", view="redacted")).json()[
            "props"
        ]
        assert (er["state"]["view"], er["redacted_page"]) == ("conversations", None) and er[
            "pool_page"
        ] is not None
        br = (await _g(c, f"{_DC}/quest:200", channel="BETA", locale="EN", view="redacted")).json()[
            "props"
        ]
        assert (br["state"]["view"], br["redacted_page"]) == ("conversations", None) and br[
            "bounded_content"
        ] is not None
        for q, exp in (
            ("quest:200", ["quest:200"]),
            ("QUEST:200", ["quest:200"]),
            ("Chapter II", ["quest:200", "quest:201"]),
        ):
            qr = (await _g(c, _DL, channel="BETA", tab="quests", locale="EN", q=q)).json()["props"]
            assert [x["collection_id"] for x in qr["quests_page"]["quests"]] == exp
        html = await c.get(f"{_DL}/tags/BetaMixedTag", params={"channel": "BETA", "locale": "EN"})
        assert (
            html.status_code == 200
            and "<title>BetaMixedTag — Dialogue — HomoDGCat</title>" in html.text
        )
        for fam, exp_t in (
            (None, {"BetaMixedTag", "BetaRedactedTag", "BetaWorldTag"}),
            ("AQ", {"BetaMixedTag", "BetaRedactedTag"}),
            ("WQ", {"BetaWorldTag"}),
        ):
            kw = {"channel": "BETA", "locale": "EN"} | ({"family": fam} if fam else {})
            cl = (await _g(c, _CL, **kw)).json()["props"]
            assert {t["tag"] for t in cl["dialogue_quest_tags"]} == exp_t
