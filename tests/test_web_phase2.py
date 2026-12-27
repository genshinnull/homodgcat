from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from litestar.testing import AsyncTestClient

from homodgcat.query import QueryLimits
from homodgcat.web import codec, models, typegen
from tests._web_helpers import build_test_app, get_inertia
from tests.test_query_phase2 import build_phase2_query_bundle

_CASES = """world:npc:chapters: archives:npc:chapters: unknown:npc:chapters: modes:invalid:modes: \
modes:homeworld:modes:homeworld modes:GCG:modes:gcg modes:role_combat:modes:role_combat \
chapters:gcg:chapters: npc:gcg:npc: pools:gcg:pools:"""
_PRES = """export interface ConditionBadgeView {||export interface CollectionListPage {||\
metadata_speakers?: string[];||origin_kind?:||origin_label?: string | null;||\
has_dialog_chains?: boolean;||conditions?: ConditionBadgeView[];||homeworld?: number;||\
gcg?: number;||role_combat?: number;||npc?: number;||"modes"||"npc"||"pools"||\
collections?: CollectionSummary[];||collections_page?: CollectionListPage | null;||\
sub?: "gcg" | "homeworld" | "role_combat" | null;"""


def test_decode_dialogue_index_and_typegen_phase2() -> None:
    lim, ts = QueryLimits(), typegen.render_typescript_types(models.WEB_EXPORTED_TYPES)
    di, pck = codec.decode_dialogue_index, codec.parse_collection_kind
    tabs = "chapters quests tags events anecdotes modes npc pools"
    assert all((s := di({"tab": t}, limits=lim)).tab == t and s.sub is None for t in tabs.split())
    for tab, sub, et, es in (r.split(":") for r in _CASES.split()):
        assert (s := di({"tab": tab, "sub": sub}, limits=lim)).tab == et and s.sub == (es or None)
    ks = "quest anecdote activity_talk homeworld gcg role_combat npc talk_type global_dialog"
    assert all(pck(x) == x for x in (*ks.split(), "reminder")) and pck("interactable") is None
    rem = 'ConversationJumpTarget next_talks interactable "world" "archives" DialogueWorldSub'
    assert all(s in ts for s in _PRES.split("||")) and all(r not in ts for r in rem.split())


@pytest.mark.anyio
async def test_phase2_web_dialogue_tabs_subtabs_and_collections(tmp_path: Path) -> None:
    bdir, _ = build_phase2_query_bundle(tmp_path / "bundle")
    modes = ["homeworld:9047", "homeworld:furniture:373175", "gcg:9501", "role_combat:9500"]
    dl, dc = "/dialogue", "/dialogue/collections"
    async with AsyncTestClient(app=build_test_app(bdir, tmp_path, cache_max_entries=16)) as cl:

        async def g(p: str, **kw: str) -> httpx.Response:
            return await get_inertia(cl, p, params=kw or None)

        pp = (await g(dl, tab="pools")).json()["props"]
        st, c = pp["state"], pp["counts"]
        ps = "global_dialog reminder talk_type:FREE talk_type:GADGET talk_type:NARRATOR"
        assert (st["tab"], st["sub"], "interactable" in c) == ("pools", None, False)
        assert sorted(p["collection_id"] for p in pp["pools"]) == ps.split()
        assert (c["pools"], c["homeworld"], c["gcg"], c["role_combat"], c["npc"]) == (5, 2, 1, 1, 5)
        for t in ("world", "archives"):
            assert (s := (await g(dl, tab=t)).json()["props"]["state"])["tab"] == "chapters"
            assert s["sub"] is None
        for sub in (None, "homeworld", "gcg", "role_combat"):
            ms = (await g(dl, tab="modes", **({"sub": sub} if sub else {}))).json()["props"]
            s, ids = ms["state"], [x["collection_id"] for x in ms["collections"]]
            assert (s["tab"], s["sub"], ms["collections_page"]) == ("modes", sub, None)
            assert (ms["filter_counts"], ids) == ({"all": 4, "changed": 1, "new": 1}, modes)
        np_ = (await g(dl, tab="npc", limit="2", page="2")).json()["props"]
        cp, s = np_["collections_page"], np_["state"]
        assert (s["tab"], s["sub"], np_["collections"]) == ("npc", None, [])
        assert (cp["kind"], cp["total"], cp["page"]) == ("npc", 5, 2)
        assert [x["collection_id"] for x in cp["items"]] == ["npc:3159", "npc:4001"]
        assert np_["filter_counts"] == {"all": 5, "changed": 2, "new": 1}
        nq = (await g(dl, tab="npc", q="npc:1417", locale="EN")).json()["props"]
        assert [x["collection_id"] for x in nq["collections_page"]["items"]] == ["npc:1417"]
        nd = (await g(f"{dc}/npc:1417", locale="EN")).json()["props"]
        cvs, spks = nd["bounded_content"]["conversations"], nd["detail"]["speakers"]
        assert nd["detail"]["is_bounded"] and [x["name"] for x in spks] == ["Wagner"]
        assert cvs[0]["conditions"][0]["quest_title"] == "Winds of Mondstadt"
        assert "next_talks" not in cvs[0] and "next_talks" not in cvs[1]
        ba = (await g(f"{dc}/activity_talk:5365", channel="BETA", locale="EN")).json()["props"]
        rt = ba["bounded_content"]["redacted_talks"]
        got = [(t["has_unredacted_speakers"], t["metadata_speakers"]) for t in rt]
        assert got == [(False, ["Bennett", "Diona"]), (True, [])]
        r_cl = (await g("/changelog/dialogue", kind="npc")).json()["props"]
        assert r_cl["dialogue_state"]["kind"] == "npc"
