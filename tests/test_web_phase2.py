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


def test_decode_dialogue_index_canonical_tabs_and_modes_sub() -> None:
    limits = QueryLimits()

    for tab in ("chapters", "quests", "tags", "events", "anecdotes", "modes", "npc", "pools"):
        st = decode_dialogue_index({"tab": tab}, limits=limits)
        assert st.tab == tab
        assert st.sub is None

    for removed in ("world", "archives", "unknown"):
        st = decode_dialogue_index({"tab": removed, "sub": "npc"}, limits=limits)
        assert st.tab == "chapters"
        assert st.sub is None

    modes_hw = decode_dialogue_index({"tab": "modes", "sub": "homeworld"}, limits=limits)
    assert modes_hw.tab == "modes"
    assert modes_hw.sub == "homeworld"

    modes_gcg = decode_dialogue_index({"tab": "modes", "sub": "GCG"}, limits=limits)
    assert modes_gcg.tab == "modes"
    assert modes_gcg.sub == "gcg"

    modes_rc = decode_dialogue_index({"tab": "modes", "sub": "role_combat"}, limits=limits)
    assert modes_rc.tab == "modes"
    assert modes_rc.sub == "role_combat"

    modes_invalid = decode_dialogue_index({"tab": "modes", "sub": "invalid"}, limits=limits)
    assert modes_invalid.tab == "modes"
    assert modes_invalid.sub is None

    for non_mode in ("chapters", "npc", "pools"):
        st = decode_dialogue_index({"tab": non_mode, "sub": "gcg"}, limits=limits)
        assert st.tab == non_mode
        assert st.sub is None

    for kind in (
        "quest",
        "anecdote",
        "activity_talk",
        "homeworld",
        "gcg",
        "role_combat",
        "npc",
        "talk_type",
        "global_dialog",
        "reminder",
    ):
        assert parse_collection_kind(kind) == kind
    assert parse_collection_kind("interactable") is None


def test_typegen_renders_phase2_exported_types() -> None:
    ts = render_typescript_types(WEB_EXPORTED_TYPES)
    for snippet in (
        "export interface ConditionBadgeView {",
        "export interface CollectionListPage {",
        "metadata_speakers?: string[];",
        "origin_kind?:",
        "origin_label?: string | null;",
        "has_dialog_chains?: boolean;",
        "conditions?: ConditionBadgeView[];",
        "homeworld?: number;",
        "gcg?: number;",
        "role_combat?: number;",
        "npc?: number;",
        '"modes"',
        '"npc"',
        '"pools"',
        "collections?: CollectionSummary[];",
        "collections_page?: CollectionListPage | null;",
        'sub?: "gcg" | "homeworld" | "role_combat" | null;',
    ):
        assert snippet in ts, snippet
    for removed in (
        "ConversationJumpTarget",
        "next_talks",
        "interactable",
        '"world"',
        '"archives"',
        "DialogueWorldSub",
    ):
        assert removed not in ts, removed


@pytest.mark.anyio
async def test_phase2_web_dialogue_tabs_subtabs_and_collections(tmp_path: Path) -> None:
    bundle_dir, _pin = build_phase2_query_bundle(tmp_path / "bundle")
    app = _build_phase2_app(bundle_dir, tmp_path)
    inertia = {"X-Inertia": "true"}

    async with AsyncTestClient(app=app) as client:
        pools_resp = await client.get("/dialogue", params={"tab": "pools"}, headers=inertia)
        assert pools_resp.status_code == 200
        p_props = pools_resp.json()["props"]
        assert p_props["state"]["tab"] == "pools"
        assert p_props["state"]["sub"] is None
        assert sorted(p["collection_id"] for p in p_props["pools"]) == [
            "global_dialog",
            "reminder",
            "talk_type:FREE",
            "talk_type:GADGET",
            "talk_type:NARRATOR",
        ]
        assert p_props["counts"]["pools"] == 5
        assert p_props["counts"]["homeworld"] == 2
        assert p_props["counts"]["gcg"] == 1
        assert p_props["counts"]["role_combat"] == 1
        assert p_props["counts"]["npc"] == 5
        assert "interactable" not in p_props["counts"]

        for legacy_tab in ("world", "archives"):
            legacy_resp = await client.get("/dialogue", params={"tab": legacy_tab}, headers=inertia)
            assert legacy_resp.status_code == 200
            assert legacy_resp.json()["props"]["state"]["tab"] == "chapters"
            assert legacy_resp.json()["props"]["state"]["sub"] is None

        expected_modes = [
            "homeworld:9047",
            "homeworld:furniture:373175",
            "gcg:9501",
            "role_combat:9500",
        ]
        modes_default = await client.get("/dialogue", params={"tab": "modes"}, headers=inertia)
        assert modes_default.status_code == 200
        md_props = modes_default.json()["props"]
        assert md_props["state"]["tab"] == "modes"
        assert md_props["state"]["sub"] is None
        assert [c["collection_id"] for c in md_props["collections"]] == expected_modes
        assert md_props["collections_page"] is None
        assert md_props["filter_counts"] == {"all": 4, "changed": 1, "new": 1}

        for sub_val in ("homeworld", "gcg", "role_combat"):
            modes_sub = await client.get(
                "/dialogue", params={"tab": "modes", "sub": sub_val}, headers=inertia
            )
            assert modes_sub.status_code == 200
            ms_props = modes_sub.json()["props"]
            assert ms_props["state"]["sub"] == sub_val
            assert [c["collection_id"] for c in ms_props["collections"]] == expected_modes

        npc_p2 = await client.get(
            "/dialogue",
            params={"tab": "npc", "limit": "2", "page": "2"},
            headers=inertia,
        )
        assert npc_p2.status_code == 200
        npc_props = npc_p2.json()["props"]
        assert npc_props["state"]["tab"] == "npc"
        assert npc_props["state"]["sub"] is None
        assert npc_props["collections"] == []
        assert npc_props["collections_page"]["kind"] == "npc"
        assert npc_props["collections_page"]["total"] == 5
        assert npc_props["collections_page"]["page"] == 2
        assert [c["collection_id"] for c in npc_props["collections_page"]["items"]] == [
            "npc:3159",
            "npc:4001",
        ]
        assert npc_props["filter_counts"] == {"all": 5, "changed": 2, "new": 1}

        npc_q = await client.get(
            "/dialogue",
            params={"tab": "npc", "q": "npc:1417", "locale": "EN"},
            headers=inertia,
        )
        assert npc_q.status_code == 200
        assert [c["collection_id"] for c in npc_q.json()["props"]["collections_page"]["items"]] == [
            "npc:1417"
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
        assert "next_talks" not in convs[0]
        assert "next_talks" not in convs[1]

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
