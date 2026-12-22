from __future__ import annotations

import json
from pathlib import Path

import pytest
from litestar import Litestar
from litestar.testing import AsyncTestClient

from homodgcat.query import QueryLimits
from homodgcat.web.app import create_app
from homodgcat.web.codec import decode_dialogue_index, parse_collection_kind
from homodgcat.web.models import WEB_EXPORTED_TYPES
from homodgcat.web.settings import WebSettings
from homodgcat.web.typegen import render_typescript_types
from tests.test_query_phase2 import build_phase2_query_bundle


def _build_phase2_app(bundle_dir: Path, tmp_path: Path) -> Litestar:
    web_root = tmp_path / "web_root"
    assets_dir = web_root / "public"
    (web_root / "templates").mkdir(parents=True, exist_ok=True)
    (assets_dir / "assets").mkdir(parents=True, exist_ok=True)
    (web_root / "templates" / "index.html.j2").write_text(
        "<!doctype html><html><body>{{ inertia }}</body></html>",
        encoding="utf-8",
    )
    (assets_dir / "manifest.json").write_text(
        json.dumps(
            {
                "src/main.ts": {
                    "file": "assets/main-test1234.js",
                    "css": ["assets/main-test1234.css"],
                    "isEntry": True,
                    "src": "src/main.ts",
                }
            }
        ),
        encoding="utf-8",
    )
    settings = WebSettings(
        bundle_dir=bundle_dir,
        web_root=web_root,
        bundle_output_dir=assets_dir,
        asset_url="/static/",
        dev_mode=False,
        debug=False,
        log_json=False,
        cache_max_entries=16,
    )
    return create_app(settings=settings, enable_vite=True)


def test_decode_dialogue_index_tabs_sub_and_pools_alias() -> None:
    limits = QueryLimits()

    pools_state = decode_dialogue_index({"tab": "pools"}, limits=limits)
    assert pools_state.tab == "archives"
    assert pools_state.sub is None

    archives_state = decode_dialogue_index({"tab": "archives", "sub": "npc"}, limits=limits)
    assert archives_state.tab == "archives"
    assert archives_state.sub is None

    modes_default = decode_dialogue_index({"tab": "modes"}, limits=limits)
    assert modes_default.tab == "modes"
    assert modes_default.sub == "homeworld"

    modes_gcg = decode_dialogue_index({"tab": "modes", "sub": "GCG"}, limits=limits)
    assert modes_gcg.tab == "modes"
    assert modes_gcg.sub == "gcg"

    modes_rc = decode_dialogue_index({"tab": "modes", "sub": "role_combat"}, limits=limits)
    assert modes_rc.tab == "modes"
    assert modes_rc.sub == "role_combat"

    modes_invalid = decode_dialogue_index({"tab": "modes", "sub": "invalid"}, limits=limits)
    assert modes_invalid.tab == "modes"
    assert modes_invalid.sub == "homeworld"

    world_default = decode_dialogue_index({"tab": "world"}, limits=limits)
    assert world_default.tab == "world"
    assert world_default.sub == "npc"

    world_inter = decode_dialogue_index({"tab": "world", "sub": "interactable"}, limits=limits)
    assert world_inter.tab == "world"
    assert world_inter.sub == "interactable"

    world_invalid = decode_dialogue_index({"tab": "world", "sub": "bad"}, limits=limits)
    assert world_invalid.tab == "world"
    assert world_invalid.sub == "npc"

    chapters_with_sub = decode_dialogue_index({"tab": "chapters", "sub": "gcg"}, limits=limits)
    assert chapters_with_sub.tab == "chapters"
    assert chapters_with_sub.sub is None

    for kind in (
        "quest",
        "anecdote",
        "activity_talk",
        "homeworld",
        "gcg",
        "role_combat",
        "npc",
        "interactable",
        "talk_type",
        "global_dialog",
        "reminder",
    ):
        assert parse_collection_kind(kind) == kind


def test_typegen_renders_phase2_exported_types() -> None:
    ts = render_typescript_types(WEB_EXPORTED_TYPES)
    for snippet in (
        "export interface ConditionBadgeView {",
        "export interface ConversationJumpTarget {",
        "export interface CollectionListPage {",
        "metadata_speakers?: string[];",
        "origin_kind?:",
        "origin_label?: string | null;",
        "has_dialog_chains?: boolean;",
        "conditions?: ConditionBadgeView[];",
        "next_talks?: ConversationJumpTarget[];",
        "homeworld?: number;",
        "gcg?: number;",
        "role_combat?: number;",
        "npc?: number;",
        "interactable?: number;",
        '"modes"',
        '"world"',
        '"archives"',
        "collections?: CollectionSummary[];",
        "collections_page?: CollectionListPage | null;",
        "sub?: string | null;",
    ):
        assert snippet in ts, snippet


@pytest.mark.anyio
async def test_phase2_web_dialogue_tabs_subtabs_and_collections(tmp_path: Path) -> None:
    bundle_dir, _pin = build_phase2_query_bundle(tmp_path / "bundle")
    app = _build_phase2_app(bundle_dir, tmp_path)
    inertia = {"X-Inertia": "true"}

    async with AsyncTestClient(app=app) as client:
        pools_alias = await client.get("/dialogue", params={"tab": "pools"}, headers=inertia)
        assert pools_alias.status_code == 200
        pa_props = pools_alias.json()["props"]
        assert pa_props["state"]["tab"] == "archives"
        assert pa_props["state"]["sub"] is None
        assert sorted(p["collection_id"] for p in pa_props["pools"]) == [
            "global_dialog",
            "reminder",
            "talk_type:NARRATOR",
            "talk_type:OTHER",
        ]
        assert pa_props["counts"]["pools"] == 4
        assert pa_props["counts"]["homeworld"] == 3
        assert pa_props["counts"]["gcg"] == 1
        assert pa_props["counts"]["role_combat"] == 1
        assert pa_props["counts"]["npc"] == 5
        assert pa_props["counts"]["interactable"] == 2

        modes_default = await client.get("/dialogue", params={"tab": "modes"}, headers=inertia)
        assert modes_default.status_code == 200
        md_props = modes_default.json()["props"]
        assert md_props["state"]["tab"] == "modes"
        assert md_props["state"]["sub"] == "homeworld"
        assert [c["collection_id"] for c in md_props["collections"]] == [
            "homeworld:spirit:tubby",
            "homeworld:9047",
            "homeworld:furniture:373175",
        ]
        assert md_props["collections_page"] is None
        assert md_props["filter_counts"] == {"all": 3, "changed": 1, "new": 1}

        modes_gcg = await client.get(
            "/dialogue", params={"tab": "modes", "sub": "gcg"}, headers=inertia
        )
        assert modes_gcg.status_code == 200
        assert [c["collection_id"] for c in modes_gcg.json()["props"]["collections"]] == [
            "gcg:9501"
        ]

        modes_rc = await client.get(
            "/dialogue", params={"tab": "modes", "sub": "role_combat"}, headers=inertia
        )
        assert modes_rc.status_code == 200
        assert [c["collection_id"] for c in modes_rc.json()["props"]["collections"]] == [
            "role_combat:9500"
        ]

        world_npc_p2 = await client.get(
            "/dialogue",
            params={"tab": "world", "sub": "npc", "limit": "2", "page": "2"},
            headers=inertia,
        )
        assert world_npc_p2.status_code == 200
        wn_props = world_npc_p2.json()["props"]
        assert wn_props["state"]["tab"] == "world"
        assert wn_props["state"]["sub"] == "npc"
        assert wn_props["collections"] == []
        assert wn_props["collections_page"]["kind"] == "npc"
        assert wn_props["collections_page"]["total"] == 5
        assert wn_props["collections_page"]["page"] == 2
        assert [c["collection_id"] for c in wn_props["collections_page"]["items"]] == [
            "npc:3159",
            "npc:4001",
        ]
        assert wn_props["filter_counts"] == {"all": 5, "changed": 2, "new": 1}

        world_npc_q = await client.get(
            "/dialogue",
            params={"tab": "world", "sub": "npc", "q": "npc:1417", "locale": "EN"},
            headers=inertia,
        )
        assert world_npc_q.status_code == 200
        assert [
            c["collection_id"] for c in world_npc_q.json()["props"]["collections_page"]["items"]
        ] == ["npc:1417"]

        world_inter = await client.get(
            "/dialogue", params={"tab": "world", "sub": "interactable"}, headers=inertia
        )
        assert world_inter.status_code == 200
        wi_props = world_inter.json()["props"]
        assert wi_props["collections_page"] is None
        assert [c["collection_id"] for c in wi_props["collections"]] == [
            "interactable:gadget_mondstadt",
            "interactable:world_shrines_props",
        ]

        npc_detail = await client.get(
            "/dialogue/collections/npc:1417", params={"locale": "EN"}, headers=inertia
        )
        assert npc_detail.status_code == 200
        nd_props = npc_detail.json()["props"]
        assert nd_props["detail"]["is_bounded"] is True
        assert [s["name"] for s in nd_props["detail"]["speakers"]] == ["Wagner"]
        convs = nd_props["bounded_content"]["conversations"]
        assert convs[0]["conditions"][0]["quest_title"] == "Winds of Mondstadt"
        assert convs[0]["next_talks"] == []
        assert [t["talk_id"] for t in convs[1]["next_talks"]] == [1003, 1004]

        beta_act = await client.get(
            "/dialogue/collections/activity_talk:5365",
            params={"channel": "BETA", "locale": "EN"},
            headers=inertia,
        )
        assert beta_act.status_code == 200
        redacted = beta_act.json()["props"]["bounded_content"]["redacted_talks"]
        assert redacted[0]["has_unredacted_speakers"] is False
        assert redacted[0]["metadata_speakers"] == ["Bennett", "Diona"]
        assert redacted[1]["has_unredacted_speakers"] is True
        assert redacted[1]["metadata_speakers"] == []

        cl_npc = await client.get("/changelog/dialogue", params={"kind": "npc"}, headers=inertia)
        assert cl_npc.status_code == 200
        assert cl_npc.json()["props"]["dialogue_state"]["kind"] == "npc"
