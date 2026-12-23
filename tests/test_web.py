from __future__ import annotations

import importlib
import json
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import anyio
import msgspec
import pytest
from click.testing import CliRunner
from litestar import Litestar
from litestar.testing import AsyncTestClient
from litestar_vite import StaticPlacement, VitePlugin

from homodgcat.bundle.manifest import compute_file_sha256, read_sqlite_stats
from homodgcat.bundle.models import MANIFEST_FILENAME, SQLITE_FILENAME, Manifest
from homodgcat.cli import main as cli_group
from homodgcat.config.loader import load_manifest_pin
from homodgcat.core.tokenize import MAX_SEARCH_QUERY_CHARS
from homodgcat.core.types import Channel, ExcelSearchScope, Locale
from homodgcat.query import (
    AddedChange,
    BundleSearcher,
    DialogueChangelogSummaryCounts,
    ExactAnd,
    ExactOr,
    ExactQuery,
    ExactTerm,
    ExcelDiffCounts,
    ExcelFileResponse,
    ExcelRecordsResponse,
    QueryLimits,
    QuestCollectionContent,
)
from homodgcat.web.app import build_vite_config, create_app
from homodgcat.web.cache import QueryCache
from homodgcat.web.codec import (
    decode_dialogue_changelog,
    decode_dialogue_collection,
    decode_dialogue_index,
    decode_doc_keys_request,
    decode_excel_changelog,
    decode_excel_diff,
    decode_excel_file,
    decode_excel_index,
    decode_text_search,
    parse_page_channel,
)
from homodgcat.web.logging import JsonLogFormatter, build_logging_config
from homodgcat.web.models import (
    BUNDLE_DOWNLOAD_URL,
    GITHUB_REPO_URL,
    WEB_EXPORTED_TYPES,
    PageNotFoundError,
    PatchSummary,
    TextSearchQueryState,
)
from homodgcat.web.runner import (
    APP_IMPORT_PATH,
    DevOptions,
    ServeOptions,
    WebBuildOptions,
    WebBuildResult,
    build_dev_env,
    build_litestar_assets_build_args,
    build_litestar_dev_args,
    build_litestar_run_args,
    build_serve_env,
    build_web_build_env,
    default_dev_reload_paths,
    ensure_web_dependencies,
    run_dev_server,
    run_web_build,
)
from homodgcat.web.settings import (
    WebSettings,
    ensure_built_frontend_assets,
    load_web_settings,
    resolve_manifest_pin,
)
from homodgcat.web.state import WebRuntime
from homodgcat.web.typegen import (
    default_types_output_path,
    render_typescript_types,
    sync_typescript_types,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
WEB_ROOT = REPO_ROOT / "web"


def _make_stub_web_env(tmp_path: Path) -> tuple[Path, Path]:
    web_root = tmp_path / "web"
    templates_dir = web_root / "templates"
    templates_dir.mkdir(parents=True)
    (templates_dir / "base.html.j2").write_text(
        (WEB_ROOT / "templates" / "base.html.j2").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    public_dir = web_root / "public"
    public_dir.mkdir()
    (public_dir / "favicon.ico").write_bytes(b"\x00\x00\x01\x00ico-stub")
    (public_dir / "favicon.png").write_bytes(b"\x89PNG\r\n\x1a\npng-stub")
    (public_dir / "apple-touch-icon.png").write_bytes(b"\x89PNG\r\n\x1a\napple-stub")
    assets_dir = web_root / "dist"
    (assets_dir / "assets").mkdir(parents=True)
    (assets_dir / "favicon.ico").write_bytes(b"\x00\x00\x01\x00ico-stub")
    (assets_dir / "favicon.png").write_bytes(b"\x89PNG\r\n\x1a\npng-stub")
    (assets_dir / "apple-touch-icon.png").write_bytes(b"\x89PNG\r\n\x1a\napple-stub")
    (assets_dir / "assets" / "main-test1234.js").write_text("console.log('ok');", encoding="utf-8")
    (assets_dir / "assets" / "main-test1234.css").write_text("body {}", encoding="utf-8")
    manifest = {
        "src/main.ts": {
            "file": "assets/main-test1234.js",
            "css": ["assets/main-test1234.css"],
            "isEntry": True,
            "src": "src/main.ts",
        }
    }
    (assets_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return web_root, assets_dir


def _build_test_app(
    bundle_dir: Path,
    tmp_path: Path,
    *,
    asset_url: str = "/static/",
    dev_mode: bool = False,
) -> Litestar:
    web_root, assets_dir = _make_stub_web_env(tmp_path)
    settings = WebSettings(
        bundle_dir=bundle_dir,
        web_root=web_root,
        bundle_output_dir=assets_dir,
        asset_url=asset_url,
        dev_mode=dev_mode,
        debug=False,
        log_json=False,
        cache_max_entries=16,
    )
    return create_app(settings=settings, enable_vite=True)


@pytest.mark.anyio
async def test_health_and_hidden_openapi(
    compiled_bundle_rel_beta: tuple[Path, Manifest],
    tmp_path: Path,
) -> None:
    bundle_dir, manifest = compiled_bundle_rel_beta
    app = _build_test_app(bundle_dir, tmp_path)
    async with AsyncTestClient(app=app) as client:
        health_resp = await client.get("/health")
        assert health_resp.status_code == 200
        assert health_resp.headers.get("cache-control") == "no-store"
        payload = health_resp.json()
        assert payload["status"] == "ok"
        assert len(payload["bundle_short_sha"]) == 8
        assert payload["latest_rel"] == manifest.latest_rel
        assert payload["latest_beta"] == manifest.latest_beta
        assert payload["cache_size"] == 0

        schema_resp = await client.get("/schema")
        assert schema_resp.status_code == 404
        openapi_resp = await client.get("/schema/openapi.json")
        assert openapi_resp.status_code == 404


@pytest.mark.anyio
async def test_home_inertia_json_and_html_shell(
    compiled_bundle_rel_beta: tuple[Path, Manifest],
    tmp_path: Path,
) -> None:
    bundle_dir, manifest = compiled_bundle_rel_beta
    app = _build_test_app(bundle_dir, tmp_path)
    async with AsyncTestClient(app=app) as client:
        inertia_resp = await client.get("/", headers={"X-Inertia": "true"})
        assert inertia_resp.status_code == 200
        assert inertia_resp.headers.get("x-inertia") == "true"
        body = inertia_resp.json()
        assert body["component"] == "Home"
        assert body["url"] == "/"
        props = body["props"]
        assert props["bundle"]["latest_rel"] == manifest.latest_rel
        assert props["bundle"]["latest_beta"] == manifest.latest_beta
        assert props["bundle"]["effective_latest"]["rel"]["subtitle"] == (
            manifest.effective_latest.rel.subtitle
        )
        assert props["bundle"]["effective_latest"]["rel"]["dialogue"] == (
            manifest.effective_latest.rel.dialogue
        )
        assert manifest.effective_latest.beta is not None
        assert props["bundle"]["effective_latest"]["beta"] == {
            "textmap": manifest.effective_latest.beta.textmap,
            "readable": manifest.effective_latest.beta.readable,
            "subtitle": manifest.effective_latest.beta.subtitle,
            "dialogue": manifest.effective_latest.beta.dialogue,
        }
        assert props["bundle"]["has_beta"] is True
        assert props["bundle"]["dev_mode"] is False
        assert props["channel"] == "REL"
        assert props["supported_locales"] == ["CHS", "EN"]
        assert "supported_channels" not in props
        assert props["archive_stats"]["version_count"] >= 1
        assert props["archive_stats"]["distinct_texts"] >= 1
        assert "dialogue_lines" not in props["archive_stats"]
        assert props["patch_summary"]["channel"] == "REL"
        assert props["patch_summary"]["to_version"] == manifest.latest_rel
        assert "excel_removed_chs" not in props["patch_summary"]
        assert "excel_removed_en" not in props["patch_summary"]
        assert props["patch_summary"]["excel_added_chs"] >= 0
        assert props["patch_summary"]["excel_modified_chs"] >= 0

        beta_home = await client.get("/?channel=BETA", headers={"X-Inertia": "true"})
        assert beta_home.status_code == 200
        beta_props = beta_home.json()["props"]
        assert beta_props["channel"] == "BETA"
        assert beta_props["patch_summary"]["channel"] == "BETA"
        assert beta_props["patch_summary"]["to_version"] == manifest.latest_beta
        assert beta_props["patch_summary"]["dialogue_collections"] is None

        html_resp = await client.get("/")
        assert html_resp.status_code == 200
        assert "text/html" in html_resp.headers["content-type"]
        html = html_resp.text
        assert '<meta name="color-scheme" content="light dark"' in html
        assert f"<title>HomoDGCat — REL {manifest.latest_rel}" in html
        assert '<meta name="description" content="Genshin Impact in-game text archive"' in html
        assert 'property="og:title"' in html
        assert 'property="og:description" content="Genshin Impact in-game text archive"' in html
        assert '<script type="application/json" id="app_page" data-page="app">' in html
        assert "/static/assets/main-test1234.js" in html
        assert "/static/assets/main-test1234.css" in html
        assert 'href="/static/favicon.ico"' in html
        assert 'href="/static/favicon.png"' in html
        assert 'href="/static/apple-touch-icon.png"' in html

        asset_resp = await client.get("/static/assets/main-test1234.js")
        assert asset_resp.status_code == 200
        assert "immutable" in asset_resp.headers.get("cache-control", "")

        favicon_ico_resp = await client.get("/static/favicon.ico")
        assert favicon_ico_resp.status_code == 200
        assert favicon_ico_resp.content == b"\x00\x00\x01\x00ico-stub"

        favicon_png_resp = await client.get("/static/favicon.png")
        assert favicon_png_resp.status_code == 200
        assert favicon_png_resp.content == b"\x89PNG\r\n\x1a\npng-stub"

        apple_icon_resp = await client.get("/static/apple-touch-icon.png")
        assert apple_icon_resp.status_code == 200
        assert apple_icon_resp.content == b"\x89PNG\r\n\x1a\napple-stub"

        root_favicon_resp = await client.get("/favicon.ico")
        assert root_favicon_resp.status_code == 200
        assert root_favicon_resp.headers["content-type"].startswith("image/x-icon")
        assert root_favicon_resp.content == b"\x00\x00\x01\x00ico-stub"
        assert "max-age=86400" in root_favicon_resp.headers.get("cache-control", "")

        manifest_resp = await client.get("/static/manifest.json")
        assert manifest_resp.status_code == 404

        assert app.template_engine is not None
        rendered_defaults = app.template_engine.render_string(
            "{{ default_site_title() }}|{{ default_site_description() }}",
            {},
        )
        assert rendered_defaults == "HomoDGCat|Genshin Impact in-game text archive"


@pytest.mark.anyio
async def test_home_dev_mode_prop_and_shell(
    compiled_bundle_rel_beta: tuple[Path, Manifest],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    monkeypatch.delenv("VITE_PORT", raising=False)
    bundle_dir, _ = compiled_bundle_rel_beta
    dev_app = _build_test_app(bundle_dir, tmp_path / "dev", dev_mode=True)
    async with AsyncTestClient(app=dev_app) as dev_client:
        inertia_resp = await dev_client.get("/", headers={"X-Inertia": "true"})
        assert inertia_resp.status_code == 200
        assert inertia_resp.json()["props"]["bundle"]["dev_mode"] is True

        html_resp = await dev_client.get("/")
        assert html_resp.status_code == 200
        assert "text/html" in html_resp.headers["content-type"]
        assert "/@vite/client" in html_resp.text
        assert '"dev_mode":true' in html_resp.text


@pytest.mark.anyio
async def test_custom_asset_url_applies_to_favicon(
    compiled_bundle_rel_only: tuple[Path, Manifest],
    tmp_path: Path,
) -> None:
    bundle_dir, _ = compiled_bundle_rel_only
    app = _build_test_app(bundle_dir, tmp_path, asset_url="/cdn-assets/")
    async with AsyncTestClient(app=app) as client:
        html_resp = await client.get("/")
        assert html_resp.status_code == 200
        assert 'href="/cdn-assets/favicon.ico"' in html_resp.text
        assert 'href="/cdn-assets/favicon.png"' in html_resp.text
        assert 'href="/cdn-assets/apple-touch-icon.png"' in html_resp.text

        not_found_resp = await client.get("/missing-page")
        assert not_found_resp.status_code == 404
        assert not_found_resp.headers.get("cache-control") == "no-store"
        assert 'href="/cdn-assets/favicon.ico"' in not_found_resp.text
        assert 'href="/cdn-assets/favicon.png"' in not_found_resp.text
        assert 'href="/cdn-assets/apple-touch-icon.png"' in not_found_resp.text
        assert "<title>404 — HomoDGCat</title>" in not_found_resp.text
        assert '"component":"NotFound"' in not_found_resp.text
        assert "404 — Page not found" in not_found_resp.text

        static_missing = await client.get("/cdn-assets/missing.js")
        assert static_missing.status_code == 404
        assert static_missing.headers.get("cache-control") == "no-store"
        assert "text/plain" in static_missing.headers.get("content-type", "")
        assert "NotFound" not in static_missing.text

        bare_static = await client.get("/cdn-assets")
        assert bare_static.status_code == 404
        assert bare_static.headers.get("cache-control") == "no-store"
        assert "text/plain" in bare_static.headers.get("content-type", "")
        assert "NotFound" not in bare_static.text


@pytest.mark.anyio
async def test_home_rel_only_bundle_omits_beta_channel(
    compiled_bundle_rel_only: tuple[Path, Manifest],
    tmp_path: Path,
) -> None:
    bundle_dir, manifest = compiled_bundle_rel_only
    app = _build_test_app(bundle_dir, tmp_path)
    async with AsyncTestClient(app=app) as client:
        resp = await client.get("/", headers={"X-Inertia": "true"})
        assert resp.status_code == 200
        props = resp.json()["props"]
        assert props["bundle"]["latest_rel"] == manifest.latest_rel
        assert props["bundle"]["latest_beta"] is None
        assert props["bundle"]["has_beta"] is False
        assert "supported_channels" not in props


@pytest.mark.anyio
async def test_query_cache_lru_and_async_loader() -> None:
    cache = QueryCache(max_entries=2)
    calls = 0

    def _load(value: str) -> str:
        nonlocal calls
        calls += 1
        return f"loaded:{value}"

    assert await cache.run_cached("a", lambda: _load("a")) == "loaded:a"
    assert await cache.run_cached("a", lambda: _load("a")) == "loaded:a"
    assert calls == 1
    assert await cache.run_cached("b", lambda: _load("b")) == "loaded:b"
    assert await cache.run_cached("a", lambda: _load("a")) == "loaded:a"
    assert await cache.run_cached("c", lambda: _load("c")) == "loaded:c"

    stats = cache.stats()
    assert stats.hits == 2
    assert stats.misses == 3
    assert stats.size == 2
    assert await cache.run_cached("b", lambda: _load("b2")) == "loaded:b2"


@pytest.mark.anyio
async def test_query_cache_zero_capacity_and_validation() -> None:
    zero = QueryCache(max_entries=0)
    assert await zero.run_cached("k", lambda: 1) == 1
    assert await zero.run_cached("k", lambda: 2) == 2
    assert zero.stats().size == 0
    assert zero.stats().misses == 2
    with pytest.raises(ValueError, match="non-negative"):
        QueryCache(max_entries=-1)


def test_json_log_formatter_and_logging_config() -> None:
    formatter = JsonLogFormatter()
    record = logging.LogRecord(
        name="homodgcat.web",
        level=logging.INFO,
        pathname="app.py",
        lineno=1,
        msg="ready %s",
        args=("ok",),
        exc_info=None,
    )
    parsed = json.loads(formatter.format(record))
    assert parsed["level"] == "INFO"
    assert parsed["logger"] == "homodgcat.web"
    assert parsed["message"] == "ready ok"
    assert "ts" in parsed
    assert "exception" not in parsed

    try:
        raise RuntimeError("boom")
    except RuntimeError:
        exc_record = logging.LogRecord(
            name="homodgcat.web",
            level=logging.ERROR,
            pathname="app.py",
            lineno=2,
            msg="failed",
            args=(),
            exc_info=sys.exc_info(),
        )
    exc_parsed = json.loads(formatter.format(exc_record))
    assert "RuntimeError: boom" in exc_parsed["exception"]

    error_cfg = build_logging_config(level="ERROR", json_logs=True)
    assert error_cfg.root["level"] == "ERROR"
    assert error_cfg.loggers["litestar"]["level"] == "ERROR"
    debug_cfg = build_logging_config(level="DEBUG", json_logs=False)
    assert debug_cfg.root["level"] == "DEBUG"
    assert debug_cfg.loggers["litestar"]["level"] == "DEBUG"


@pytest.mark.parametrize(
    ("env_name", "env_val"),
    [
        ("HOMODGCAT_DEV_MODE", "maybe"),
        ("HOMODGCAT_CACHE_MAX_ENTRIES", "abc"),
        ("HOMODGCAT_CACHE_MAX_ENTRIES", "-5"),
        ("HOMODGCAT_MAX_CONCURRENCY", "0"),
        ("VITE_PORT", "0"),
    ],
)
def test_load_web_settings_rejects_invalid_env(
    monkeypatch: pytest.MonkeyPatch,
    env_name: str,
    env_val: str,
) -> None:
    monkeypatch.setenv(env_name, env_val)
    with pytest.raises(ValueError, match=env_name):
        load_web_settings()


def test_load_web_settings_reads_homodgcat_bundle_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    custom_bundle = tmp_path / "custom-bundle"
    monkeypatch.setenv("HOMODGCAT_BUNDLE", str(custom_bundle))
    monkeypatch.setenv("HOMODGCAT_DEV_MODE", "0")
    monkeypatch.setenv("VITE_DEV_MODE", "bogus")
    monkeypatch.delenv("HOMODGCAT_REQUIRE_PIN", raising=False)
    monkeypatch.delenv("HOMODGCAT_MANIFEST_SHA256", raising=False)
    monkeypatch.delenv("HOMODGCAT_CACHE_MAX_ENTRIES", raising=False)
    settings = load_web_settings()
    assert settings.bundle_dir == custom_bundle.resolve()
    assert settings.dev_mode is False
    assert settings.vite_set_environment is False
    assert settings.manifest_sha256 is None
    assert settings.cache_max_entries == 512

    monkeypatch.setenv("HOMODGCAT_REQUIRE_PIN", "1")
    pinned_settings = load_web_settings()
    assert pinned_settings.manifest_sha256 == load_manifest_pin(
        REPO_ROOT / "config" / "manifest.sha256"
    )


def test_resolve_manifest_pin_precedence(tmp_path: Path) -> None:
    pin_sha = "1" * 64
    override_sha = "2" * 64
    pin_dir = tmp_path / "config"
    pin_dir.mkdir()
    (pin_dir / "manifest.sha256").write_text(f"{pin_sha}\n", encoding="utf-8")

    assert (
        resolve_manifest_pin(
            tmp_path,
            explicit_sha256=None,
            require_pin=True,
            allow_unpinned=False,
        )
        == pin_sha
    )
    assert (
        resolve_manifest_pin(
            tmp_path,
            explicit_sha256=None,
            require_pin=False,
            allow_unpinned=False,
        )
        is None
    )
    assert (
        resolve_manifest_pin(
            tmp_path,
            explicit_sha256=None,
            require_pin=False,
            allow_unpinned=True,
        )
        is None
    )
    assert (
        resolve_manifest_pin(
            tmp_path,
            explicit_sha256=override_sha.upper(),
            require_pin=True,
            allow_unpinned=False,
        )
        == override_sha
    )
    with pytest.raises(ValueError, match="allow_unpinned"):
        resolve_manifest_pin(
            tmp_path,
            explicit_sha256=override_sha,
            require_pin=False,
            allow_unpinned=True,
        )
    with pytest.raises(ValueError, match="allow_unpinned"):
        resolve_manifest_pin(
            tmp_path,
            explicit_sha256=None,
            require_pin=True,
            allow_unpinned=True,
        )


def test_serve_runner_env_and_args_builders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prod = ServeOptions(bundle_dir=tmp_path)
    prod_env = build_serve_env(prod)
    assert prod_env["LITESTAR_APP"] == APP_IMPORT_PATH
    assert prod_env["HOMODGCAT_BUNDLE"] == str(tmp_path.resolve())
    assert prod_env["HOMODGCAT_DEV_MODE"] == "0"
    assert prod_env["HOMODGCAT_DEBUG"] == "0"
    assert prod_env["HOMODGCAT_VITE_SET_ENVIRONMENT"] == "0"
    assert prod_env["HOMODGCAT_REQUIRE_PIN"] == "0"
    assert prod_env["HOMODGCAT_ALLOW_UNPINNED"] == "0"
    assert prod_env["HOMODGCAT_VERIFY_CHECKSUMS"] == "0"
    assert prod_env["HOMODGCAT_MANIFEST_SHA256"] is None
    assert build_litestar_run_args(prod) == [
        "--app",
        APP_IMPORT_PATH,
        "run",
        "--host",
        "127.0.0.1",
        "--port",
        "8000",
        "--workers",
        "1",
        "--static-path-expires",
        "31536000",
    ]

    dev = DevOptions(
        bundle_dir=tmp_path,
        host="0.0.0.0",
        port=9000,
        vite_port=5179,
        reload=True,
        manifest_sha256="a" * 64,
        verify_checksums=True,
        log_level="DEBUG",
        log_json=True,
    )
    dev_env = build_dev_env(dev)
    assert dev_env["HOMODGCAT_DEV_MODE"] == "1"
    assert dev_env["HOMODGCAT_DEBUG"] == "1"
    assert dev_env["HOMODGCAT_VITE_SET_ENVIRONMENT"] == "1"
    assert dev_env["HOMODGCAT_REQUIRE_PIN"] == "0"
    assert dev_env["HOMODGCAT_VERIFY_CHECKSUMS"] == "1"
    assert dev_env["HOMODGCAT_MANIFEST_SHA256"] == "a" * 64
    assert dev_env["HOMODGCAT_SKIP_TYPEGEN"] == "1"
    assert dev_env["VITE_PORT"] == "5179"
    assert dev_env["VITE_ENABLED"] is None and dev_env["VITE_PROXY_MODE"] is None
    assert dev_env["HOMODGCAT_LOG_LEVEL"] == "DEBUG"
    assert dev_env["HOMODGCAT_LOG_JSON"] == "1"
    assert build_dev_env(DevOptions(bundle_dir=tmp_path))["VITE_PORT"] is None
    assert prod_env["VITE_ENABLED"] is None and prod_env["VITE_PROXY_MODE"] is None

    reload_paths = default_dev_reload_paths(REPO_ROOT)
    assert reload_paths == (
        (REPO_ROOT / "src" / "homodgcat").resolve(),
        (REPO_ROOT / "web" / "templates").resolve(),
    )
    assert build_litestar_dev_args(dev, reload_paths=reload_paths) == [
        "--app",
        APP_IMPORT_PATH,
        "run",
        "--host",
        "0.0.0.0",
        "--port",
        "9000",
        "--workers",
        "1",
        "--static-path-expires",
        "0",
        "--debug",
        "--reload",
        "--reload-paths",
        str((REPO_ROOT / "src" / "homodgcat").resolve()),
        "--reload-paths",
        str((REPO_ROOT / "web" / "templates").resolve()),
    ]
    no_reload_dev = DevOptions(bundle_dir=tmp_path, reload=False)
    assert "--reload" not in build_litestar_dev_args(no_reload_dev, reload_paths=reload_paths)

    build_opts = WebBuildOptions(asset_url="/assets/", verbose=True)
    build_env = build_web_build_env(
        build_opts, web_root=WEB_ROOT, bundle_output_dir=WEB_ROOT / "dist"
    )
    assert build_env["HOMODGCAT_DEV_MODE"] == "0"
    assert build_env["HOMODGCAT_VITE_SET_ENVIRONMENT"] == "1"
    assert build_env["HOMODGCAT_SKIP_TYPEGEN"] == "1"
    assert build_env["ASSET_URL"] == "/assets/"
    assert build_litestar_assets_build_args(build_opts) == [
        "--app",
        APP_IMPORT_PATH,
        "assets",
        "build",
        "--verbose",
    ]

    with pytest.raises(FileNotFoundError, match="homodgcat build web"):
        ensure_built_frontend_assets(tmp_path / "missing_dist")
    dist_ok = tmp_path / "built_dist"
    dist_ok.mkdir()
    (dist_ok / "manifest.json").write_text("{}", encoding="utf-8")
    assert ensure_built_frontend_assets(dist_ok) == dist_ok / "manifest.json"

    ro_settings = WebSettings(
        bundle_dir=tmp_path,
        web_root=WEB_ROOT,
        bundle_output_dir=WEB_ROOT / "dist",
    )
    assert ro_settings.vite_set_environment is False
    assert build_vite_config(ro_settings).set_environment is False

    monkeypatch.setenv("VITE_ENABLED", "0")
    monkeypatch.setenv("VITE_PROXY_MODE", "proxy")
    prod_vite_cfg = build_vite_config(ro_settings)
    assert prod_vite_cfg.enabled is True
    assert prod_vite_cfg.proxy_mode is None
    dev_settings = WebSettings(
        bundle_dir=tmp_path,
        web_root=WEB_ROOT,
        bundle_output_dir=WEB_ROOT / "dist",
        dev_mode=True,
    )
    dev_vite_cfg = build_vite_config(dev_settings)
    assert dev_vite_cfg.enabled is True
    assert dev_vite_cfg.proxy_mode == "vite"

    monkeypatch.setenv("HOMODGCAT_DEV_MODE", "1")
    monkeypatch.setenv("HOMODGCAT_ALLOW_UNPINNED", "1")
    monkeypatch.setenv("HOMODGCAT_REQUIRE_PIN", "1")
    with pytest.raises(ValueError, match="Cannot combine allow_unpinned"):
        load_web_settings()
    monkeypatch.delenv("HOMODGCAT_ALLOW_UNPINNED", raising=False)
    monkeypatch.delenv("HOMODGCAT_REQUIRE_PIN", raising=False)

    monkeypatch.setenv("VITE_PORT", "70000")
    with pytest.raises(ValueError, match="<= 65535"):
        load_web_settings()
    monkeypatch.delenv("VITE_PORT", raising=False)

    for bad_asset_url in ("", "static/"):
        monkeypatch.setenv("ASSET_URL", bad_asset_url)
        with pytest.raises(ValueError, match="Invalid ASSET_URL"):
            load_web_settings()
    monkeypatch.delenv("ASSET_URL", raising=False)


def test_cli_serve_and_dev_invoke_runners_and_enforce_pin(
    compiled_bundle_rel_only: tuple[Path, Manifest],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle_dir, _ = compiled_bundle_rel_only
    bundle_sha = compute_file_sha256(bundle_dir / MANIFEST_FILENAME)
    cli_main_module = importlib.import_module("homodgcat.cli.main")
    captured_serve: list[ServeOptions] = []
    captured_dev: list[DevOptions] = []
    captured_build: list[WebBuildOptions] = []
    monkeypatch.setattr(cli_main_module, "run_web_server", captured_serve.append)
    monkeypatch.setattr(cli_main_module, "run_dev_server", captured_dev.append)

    def _fake_web_build(opts: WebBuildOptions) -> WebBuildResult:
        captured_build.append(opts)
        return WebBuildResult(
            assets_dir=str(tmp_path / "web/dist"),
            manifest_path=str(tmp_path / "web/dist/manifest.json"),
            types_path=str(tmp_path / "web/src/generated/types.ts"),
            types_updated=True,
            installed_deps=False,
            entry_count=1,
            asset_count=4,
            total_size_bytes=4096,
        )

    monkeypatch.setattr(cli_main_module, "run_web_build", _fake_web_build)
    runner = CliRunner()

    local_res = runner.invoke(
        cli_group,
        ["serve", str(bundle_dir), "--port", "8081", "--workers", "2", "--verify-checksums"],
    )
    assert local_res.exit_code == 0, local_res.output
    assert captured_serve[-1] == ServeOptions(
        bundle_dir=bundle_dir.resolve(),
        host="127.0.0.1",
        port=8081,
        workers=2,
        manifest_sha256=None,
        require_pin=False,
        verify_checksums=True,
        log_level=None,
        log_json=None,
    )

    mismatch = runner.invoke(cli_group, ["serve", str(bundle_dir), "--pin", "--json"])
    assert mismatch.exit_code == 1
    mismatch_err = json.loads(mismatch.stdout)
    assert mismatch_err["ok"] is False
    assert mismatch_err["error_type"] == "ValueError"

    pinned = runner.invoke(
        cli_group,
        ["serve", str(bundle_dir), "--manifest-sha256", bundle_sha],
    )
    assert pinned.exit_code == 0, pinned.output
    assert captured_serve[-1].manifest_sha256 == bundle_sha
    assert captured_serve[-1].require_pin is False

    monkeypatch.setenv("HOMODGCAT_MANIFEST_SHA256", bundle_sha)
    env_override_with_pin = runner.invoke(cli_group, ["serve", str(bundle_dir), "--pin"])
    assert env_override_with_pin.exit_code == 0, env_override_with_pin.output
    assert captured_serve[-1].manifest_sha256 == bundle_sha
    assert captured_serve[-1].require_pin is True
    monkeypatch.delenv("HOMODGCAT_MANIFEST_SHA256", raising=False)

    monkeypatch.setenv("HOMODGCAT_REQUIRE_PIN", "1")
    monkeypatch.setenv("HOMODGCAT_VERIFY_CHECKSUMS", "1")
    cli_override_env_pin = runner.invoke(
        cli_group,
        ["serve", str(bundle_dir), "--manifest-sha256", bundle_sha],
    )
    assert cli_override_env_pin.exit_code == 0, cli_override_env_pin.output
    assert captured_serve[-1].manifest_sha256 == bundle_sha
    assert captured_serve[-1].verify_checksums is True
    monkeypatch.delenv("HOMODGCAT_REQUIRE_PIN", raising=False)
    monkeypatch.delenv("HOMODGCAT_VERIFY_CHECKSUMS", raising=False)

    conflict = runner.invoke(
        cli_group,
        ["serve", str(bundle_dir), "--pin", "--manifest-sha256", bundle_sha],
    )
    assert conflict.exit_code == 2

    missing = runner.invoke(cli_group, ["serve", str(tmp_path / "missing"), "--json"])
    assert missing.exit_code == 1
    err = json.loads(missing.stdout)
    assert err["ok"] is False
    assert err["error_type"] == "FileNotFoundError"

    monkeypatch.setenv("HOMODGCAT_VERIFY_CHECKSUMS", "1")
    dev_env_chk = runner.invoke(cli_group, ["dev", str(bundle_dir), "--no-reload"])
    assert dev_env_chk.exit_code == 0, dev_env_chk.output
    assert captured_dev[-1].verify_checksums is True
    monkeypatch.delenv("HOMODGCAT_VERIFY_CHECKSUMS", raising=False)

    dev_res = runner.invoke(
        cli_group,
        [
            "dev",
            str(bundle_dir),
            "--port",
            "8082",
            "--vite-port",
            "5180",
            "--no-reload",
            "--verify-checksums",
        ],
    )
    assert dev_res.exit_code == 0, dev_res.output
    assert captured_dev[-1] == DevOptions(
        bundle_dir=bundle_dir.resolve(),
        host="127.0.0.1",
        port=8082,
        vite_port=5180,
        reload=False,
        manifest_sha256=None,
        verify_checksums=True,
        log_level=None,
        log_json=None,
    )

    wb_json = runner.invoke(
        cli_group,
        ["build", "web", "--asset-url", "/cdn/", "--json"],
    )
    assert wb_json.exit_code == 0, wb_json.output
    wb_payload = json.loads(wb_json.stdout)
    assert wb_payload["ok"] is True and wb_payload["types_updated"] is True
    assert captured_build[-1].asset_url == "/cdn/"
    assert captured_build[-1].capture_output is True


def test_typegen_sync_is_atomic_and_write_if_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert default_types_output_path(REPO_ROOT) == REPO_ROOT / "web/src/generated/types.ts"
    custom_web = tmp_path / "custom_web"
    monkeypatch.setenv("HOMODGCAT_WEB_ROOT", str(custom_web))
    assert default_types_output_path() == custom_web.resolve() / "src/generated/types.ts"
    monkeypatch.delenv("HOMODGCAT_WEB_ROOT", raising=False)

    target = tmp_path / "generated" / "types.ts"
    written_path, changed_first = sync_typescript_types(target, WEB_EXPORTED_TYPES)
    assert written_path == target and changed_first is True
    assert target.read_text(encoding="utf-8") == render_typescript_types(WEB_EXPORTED_TYPES)
    mtime_first = target.stat().st_mtime_ns
    written_again, changed_second = sync_typescript_types(target, WEB_EXPORTED_TYPES)
    assert written_again == target and changed_second is False
    assert target.stat().st_mtime_ns == mtime_first

    skip_web = tmp_path / "skip_web"
    skip_proc = subprocess.run(
        [sys.executable, "-m", "homodgcat.web.typegen"],
        env={
            **os.environ,
            "HOMODGCAT_WEB_ROOT": str(skip_web),
            "HOMODGCAT_SKIP_TYPEGEN": "1",
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert skip_proc.returncode == 0, skip_proc.stderr
    assert not (skip_web / "src/generated/types.ts").exists()


@pytest.mark.anyio
async def test_dev_typegen_runs_in_lifespan_and_readonly_prod_serves(
    compiled_bundle_rel_only: tuple[Path, Manifest],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle_dir, _ = compiled_bundle_rel_only
    dev_web, dev_assets = _make_stub_web_env(tmp_path / "dev_ro")
    (dev_web / "src").mkdir()
    dev_settings = WebSettings(
        bundle_dir=bundle_dir,
        web_root=dev_web,
        bundle_output_dir=dev_assets,
        dev_mode=True,
        debug=True,
        log_json=False,
    )
    dev_app = create_app(settings=dev_settings, enable_vite=True)
    gen_file = dev_web / "src/generated/types.ts"
    assert not gen_file.exists()
    async with AsyncTestClient(app=dev_app) as client:
        assert gen_file.is_file()
        assert (await client.get("/health")).status_code == 200

    ro_web, ro_assets = _make_stub_web_env(tmp_path / "prod_ro")
    monkeypatch.setenv("HOMODGCAT_BUNDLE", str(bundle_dir))
    monkeypatch.setenv("HOMODGCAT_WEB_ROOT", str(ro_web))
    monkeypatch.setenv("HOMODGCAT_ASSETS_DIR", str(ro_assets))
    monkeypatch.setenv("HOMODGCAT_DEV_MODE", "0")
    monkeypatch.setenv("HOMODGCAT_LOG_JSON", "0")
    ro_web.chmod(0o555)
    try:
        ro_app = create_app(load_web_settings())
        async with AsyncTestClient(app=ro_app) as ro_client:
            resp = await ro_client.get("/health")
            assert resp.status_code == 200
            assert not (ro_web / ".litestar.json").exists()
    finally:
        ro_web.chmod(0o755)


def test_runner_build_and_dev_cleanup_and_dep_checks(
    compiled_bundle_rel_only: tuple[Path, Manifest],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle_dir, _ = compiled_bundle_rel_only
    runner_mod = importlib.import_module("homodgcat.web.runner")
    web_root, assets_dir = _make_stub_web_env(tmp_path / "runner_ws")
    (web_root / "src").mkdir()
    (web_root / "node_modules").mkdir()

    install_calls: list[bool] = []
    build_calls: list[tuple[list[str], bool]] = []

    def _fake_subprocess_run(
        args: list[str],
        *,
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
        capture_output: bool = False,
        text: bool = False,
        encoding: str | None = None,
        check: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        _ = (cwd, env, text, encoding, check)
        if args[0] == "/fake/pnpm":
            install_calls.append(capture_output)
            (web_root / "node_modules" / ".modules.yaml").write_text("ok: true\n", encoding="utf-8")
            return subprocess.CompletedProcess(args, 0, "", "")
        build_calls.append((args, capture_output))
        (web_root / ".litestar.json").write_text('{"assetUrl":"/static/"}', encoding="utf-8")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(runner_mod, "ensure_pnpm_available", lambda: "/fake/pnpm")
    monkeypatch.setattr(subprocess, "run", _fake_subprocess_run)

    assert ensure_web_dependencies(web_root, capture_output=True) is True
    assert install_calls == [True]
    assert ensure_web_dependencies(web_root, capture_output=True) is False

    (web_root / "node_modules" / ".modules.yaml").unlink()
    result = run_web_build(
        WebBuildOptions(web_root=web_root, bundle_output_dir=assets_dir, quiet=True)
    )
    assert result.installed_deps is True
    assert install_calls == [True, True]
    assert build_calls and build_calls[-1][1] is True
    assert not (web_root / ".litestar.json").exists()

    (assets_dir / "hot").write_text("http://127.0.0.1:9999", encoding="utf-8")
    (assets_dir / "hot.hmr").write_text("http://127.0.0.1:9999", encoding="utf-8")
    seen_hot_at_start: list[bool] = []

    def _fake_litestar_main(
        *,
        args: list[str],
        prog_name: str,
        standalone_mode: bool,
    ) -> None:
        _ = (args, prog_name, standalone_mode)
        seen_hot_at_start.append((assets_dir / "hot").exists())
        (assets_dir / "hot").write_text("http://127.0.0.1:5173", encoding="utf-8")
        (web_root / ".litestar.json").write_text("{}", encoding="utf-8")

    monkeypatch.setenv("HOMODGCAT_WEB_ROOT", str(web_root))
    monkeypatch.setenv("HOMODGCAT_ASSETS_DIR", str(assets_dir))
    monkeypatch.setattr(runner_mod.litestar_group, "main", _fake_litestar_main)
    run_dev_server(DevOptions(bundle_dir=bundle_dir, reload=False))
    assert seen_hot_at_start == [False]
    assert not (assets_dir / "hot").exists()
    assert not (assets_dir / "hot.hmr").exists()
    assert not (web_root / ".litestar.json").exists()


def test_typegen_renders_recursive_unions_and_optional_fields() -> None:
    rendered = render_typescript_types((ExactQuery, AddedChange))
    assert "export interface ExactQuery {" in rendered
    assert 'mode: "exact";' in rendered
    assert "expr: ExactTerm | ExactAnd | ExactOr;" in rendered
    assert "case_sensitive?: boolean;" in rendered
    assert "clauses: (ExactTerm | ExactAnd | ExactOr)[];" in rendered
    assert "exclude?: (ExactTerm | ExactAnd | ExactOr)[];" in rendered
    assert 'export interface AddedChange {\n  kind: "added";\n}' in rendered

    class EmptyStrict(msgspec.Struct, frozen=True, kw_only=True, forbid_unknown_fields=True):
        pass

    empty_rendered = render_typescript_types((EmptyStrict,))
    assert "export type EmptyStrict = Record<string, never>;" in empty_rendered


@pytest.mark.anyio
async def test_query_cache_singleflight_coalescing_and_concurrency_cap() -> None:
    cache = QueryCache(max_entries=8, max_concurrency=2)
    started = threading.Event()
    release = threading.Event()
    calls = 0

    def _slow_load() -> str:
        nonlocal calls
        calls += 1
        started.set()
        release.wait(timeout=2.0)
        return "shared-value"

    results: list[str] = []

    async def _worker() -> None:
        results.append(await cache.run_cached("same", _slow_load))

    async def _unblock() -> None:
        await anyio.to_thread.run_sync(started.wait, 2.0)
        await anyio.sleep(0.02)
        release.set()

    async with anyio.create_task_group() as tg:
        tg.start_soon(_worker)
        tg.start_soon(_worker)
        tg.start_soon(_worker)
        tg.start_soon(_unblock)

    assert results == ["shared-value", "shared-value", "shared-value"]
    assert calls == 1
    assert cache.stats().coalesced >= 1

    fail_calls = 0

    def _flaky() -> str:
        nonlocal fail_calls
        fail_calls += 1
        if fail_calls == 1:
            raise RuntimeError("transient")
        return "recovered"

    with pytest.raises(RuntimeError, match="transient"):
        await cache.run_cached("retry-key", _flaky)
    assert await cache.run_cached("retry-key", _flaky) == "recovered"
    assert fail_calls == 2

    active = 0
    peak = 0
    guard = threading.Lock()

    def _bounded(idx: int) -> int:
        nonlocal active, peak
        with guard:
            active += 1
            peak = max(peak, active)
        time.sleep(0.02)
        with guard:
            active -= 1
        return idx

    async def _run_distinct(idx: int) -> None:
        assert await cache.run_cached(f"k-{idx}", lambda: _bounded(idx)) == idx

    async with anyio.create_task_group() as tg:
        for i in range(6):
            tg.start_soon(_run_distinct, i)

    assert peak <= 2
    with pytest.raises(ValueError, match="max_concurrency"):
        QueryCache(max_entries=4, max_concurrency=0)

    cancel_started = threading.Event()
    cancel_release = threading.Event()
    handoff_calls = 0

    def _cancellable_load() -> str:
        nonlocal handoff_calls
        handoff_calls += 1
        if handoff_calls == 1:
            cancel_started.set()
            cancel_release.wait(timeout=2.0)
            return "first"
        return "second"

    follower_out: list[str] = []

    async def _leader() -> None:
        await cache.run_cached("cancel-key", _cancellable_load)

    async def _follower() -> None:
        await anyio.to_thread.run_sync(cancel_started.wait, 2.0)
        follower_out.append(await cache.run_cached("cancel-key", _cancellable_load))

    async def _cancel_leader(scope: anyio.CancelScope) -> None:
        await anyio.to_thread.run_sync(cancel_started.wait, 2.0)
        await anyio.sleep(0.02)
        scope.cancel()
        cancel_release.set()

    async with anyio.create_task_group() as outer_tg:
        leader_scope = anyio.CancelScope()

        async def _scoped_leader() -> None:
            with leader_scope:
                await _leader()

        outer_tg.start_soon(_scoped_leader)
        outer_tg.start_soon(_follower)
        outer_tg.start_soon(_cancel_leader, leader_scope)

    assert follower_out in (["first"], ["second"])
    assert handoff_calls >= 1

    uncached_started = threading.Event()
    uncached_release = threading.Event()
    uncached_calls = 0

    def _uncached_load() -> str:
        nonlocal uncached_calls
        uncached_calls += 1
        uncached_started.set()
        uncached_release.wait(timeout=2.0)
        return f"uncached-{uncached_calls}"

    uncached_results: list[str] = []
    size_before = cache.stats().size
    coalesced_before = cache.stats().coalesced

    async def _uncached_worker() -> None:
        uncached_results.append(await cache.run_uncached("uncached-key", _uncached_load))

    async def _uncached_unblock() -> None:
        await anyio.to_thread.run_sync(uncached_started.wait, 2.0)
        await anyio.sleep(0.02)
        uncached_release.set()

    async with anyio.create_task_group() as tg:
        tg.start_soon(_uncached_worker)
        tg.start_soon(_uncached_worker)
        tg.start_soon(_uncached_worker)
        tg.start_soon(_uncached_unblock)

    assert uncached_results == ["uncached-1", "uncached-1", "uncached-1"]
    assert uncached_calls == 1
    assert cache.stats().size == size_before
    assert cache.stats().coalesced >= coalesced_before + 2
    assert await cache.run_uncached("uncached-key", _uncached_load) == "uncached-2"
    assert uncached_calls == 2
    assert cache.stats().size == size_before


def test_text_search_codec_round_trip_and_validation() -> None:
    limits = QueryLimits()
    expr = ExactAnd(
        clauses=[
            ExactOr(clauses=[ExactTerm(text="Alpha"), ExactTerm(text="Beta")]),
            ExactTerm(text="Gamma"),
        ],
        exclude=[ExactTerm(text="Skip")],
    )
    state = TextSearchQueryState(
        mode="exact",
        channel="REL",
        locale="EN",
        secondary_locale="CHS",
        q="",
        operator="and",
        exact=expr,
        case_sensitive=True,
        key="",
        include_history=True,
        changelog=None,
        text_sources=["TextMap", "Readable"],
        ref_kinds=["dialogue"],
        first_seen_kind="pair",
        first_seen_min="1.0",
        first_seen_max="7.2",
        speaker_name="Paimon",
        talk_role_id=None,
        collection_id="quest:100",
        chapter_id=None,
        activity_id=None,
        excel_filename=None,
        sort="oldest",
        page=3,
        limit=25,
    )
    params = {
        "locale": "EN",
        "secondary": "1",
        "mode": "exact",
        "exact": msgspec.json.encode(expr).decode("utf-8"),
        "cs": "1",
        "history": "1",
        "sources": "TextMap,Readable",
        "refs": "dialogue",
        "fs_kind": "pair",
        "fs_min": "1.0",
        "fs_max": "7.2",
        "speaker": "Paimon",
        "collection": "quest:100",
        "sort": "oldest",
        "page": "3",
        "limit": "25",
    }
    decoded = decode_text_search(params, has_beta=True, limits=limits, changelog_mode=False)
    assert decoded.error is None
    assert decoded.state == state
    assert decoded.search_request is not None
    assert decoded.search_request.offset == 50
    assert decoded.search_request.limit == 25
    assert isinstance(decoded.search_request.query, ExactQuery)
    assert decoded.search_request.query.case_sensitive is True

    blank_rel = decode_text_search(
        {"sort": "relevance"}, has_beta=True, limits=limits, changelog_mode=False
    )
    assert blank_rel.error is None
    assert blank_rel.state.sort is None
    assert blank_rel.state.limit == 50

    clamped_default = decode_text_search(
        {}, has_beta=True, limits=QueryLimits(max_search_limit=25), changelog_mode=False
    )
    assert clamped_default.error is None
    assert clamped_default.state.limit == 25
    assert clamped_default.search_request is not None
    assert clamped_default.search_request.limit == 25

    at_search_cap = decode_text_search(
        {"page": "1000", "limit": "50"}, has_beta=True, limits=limits, changelog_mode=False
    )
    assert at_search_cap.error is None
    assert at_search_cap.search_request is not None
    assert at_search_cap.search_request.offset == 49_950
    assert at_search_cap.search_request.limit == 50

    partial_final_page = decode_text_search(
        {"page": "1667", "limit": "30"}, has_beta=True, limits=limits, changelog_mode=False
    )
    assert partial_final_page.error is None
    assert partial_final_page.state.limit == 30
    assert partial_final_page.search_request is not None
    assert partial_final_page.search_request.offset == 49_980
    assert partial_final_page.search_request.limit == 20

    over_search_cap = decode_text_search(
        {"page": "1001", "limit": "50"}, has_beta=True, limits=limits, changelog_mode=False
    )
    assert over_search_cap.error is not None
    assert over_search_cap.search_request is None
    assert over_search_cap.state.page == 1001

    doc_req = decode_doc_keys_request(
        {"doc_id": "42", "locale": "CHS", "secondary": "1", "limit": "10", "offset": "5"},
        has_beta=True,
        limits=limits,
    )
    assert doc_req.doc_id == 42
    assert doc_req.secondary_locale == "EN"
    assert doc_req.limit == 10
    assert doc_req.offset == 5
    at_offset_cap = decode_doc_keys_request(
        {"doc_id": "42", "offset": "400", "limit": "100"},
        has_beta=True,
        limits=limits,
    )
    assert at_offset_cap.offset == 400
    assert at_offset_cap.limit == 100
    with pytest.raises(ValueError, match="offset"):
        decode_doc_keys_request(
            {"doc_id": "42", "offset": "500"},
            has_beta=True,
            limits=limits,
        )
    with pytest.raises(ValueError, match="offset \\+ limit"):
        decode_doc_keys_request(
            {"doc_id": "42", "offset": "450", "limit": "100"},
            has_beta=True,
            limits=limits,
        )
    unbounded_offset = decode_doc_keys_request(
        {"doc_id": "42", "offset": "999"},
        has_beta=True,
        limits=QueryLimits.unbounded(),
    )
    assert unbounded_offset.offset == 999
    with pytest.raises(ValueError, match="doc_id"):
        decode_doc_keys_request({}, has_beta=True, limits=limits)
    with pytest.raises(ValueError, match="collection"):
        decode_doc_keys_request(
            {"doc_id": "42", "collection": "c" * 300},
            has_beta=True,
            limits=limits,
        )


@pytest.mark.parametrize(
    ("params", "has_beta", "cl_mode"),
    [
        ({"mode": "exact", "exact": "not-json"}, True, False),
        ({"mode": "exact", "exact": "{" + " " * 17_000 + "}"}, True, False),
        (
            {
                "mode": "exact",
                "exact": json.dumps(
                    {
                        "op": "and",
                        "clauses": [{"op": "or", "clauses": []}] * 40,
                        "exclude": [],
                    }
                ),
            },
            True,
            False,
        ),
        (
            {
                "mode": "exact",
                "exact": msgspec.json.encode(ExactTerm(text="a")).decode("utf-8"),
                "cs": "1",
            },
            True,
            False,
        ),
        ({"mode": "key"}, True, True),
        ({"channel": "BETA", "speaker": "Paimon"}, True, False),
        ({"excel": "AvatarExcelConfigData", "speaker": "Paimon"}, True, False),
        ({"speaker": "Paimon", "role_id": "1"}, True, False),
        ({"chapter": "1", "activity": "2"}, True, False),
        ({"fs_min": "7.2", "fs_max": "1.0"}, True, False),
        ({"page": "0"}, True, False),
        ({"page": str(10**40)}, True, False),
        ({"limit": "999"}, True, False),
        ({"chapter": "99999999999999999999"}, True, False),
        ({"activity": "99999999999999999999"}, True, False),
        ({"q": "x" * 300}, True, False),
        ({"speaker": "s" * 300}, True, False),
        ({"role_id": "r" * 300}, True, False),
        ({"collection": "c" * 300}, True, False),
        ({"excel": "e" * 300}, True, False),
        ({"mode": "key", "key": "x" * 300}, True, False),
        ({"mode": "key", "key": "123", "sources": "TextMap,Readable"}, True, False),
    ],
)
def test_text_search_codec_rejects_invalid_inputs(
    params: dict[str, str],
    has_beta: bool,
    cl_mode: bool,
) -> None:
    limits = QueryLimits()
    res = decode_text_search(params, has_beta=has_beta, limits=limits, changelog_mode=cl_mode)
    assert res.error is not None
    assert res.search_request is None
    assert res.key_lookup is None
    assert res.state.page == 1
    assert len(res.state.q) <= 256
    assert len(res.state.key) <= 256
    if "exact" in params and params.get("cs") != "1":
        assert res.state.exact is None


def test_page_codecs_default_malformed_enums_and_enforce_channel_policy() -> None:
    limits = QueryLimits()
    fallback_beta = decode_text_search({"channel": "BETA"}, has_beta=False, limits=limits)
    assert fallback_beta.error is None
    assert fallback_beta.state.channel == "REL"
    assert fallback_beta.search_request is not None

    defaulted = decode_text_search(
        {
            "locale": "JP",
            "secondary": "CHS",
            "mode": "bogus",
            "op": "xor",
            "cs": "maybe",
            "history": "maybe",
            "fs_kind": "bogus",
            "sort": "bogus",
            "sources": "bogus",
            "refs": "bogus",
        },
        has_beta=True,
        limits=limits,
    )
    assert defaulted.error is None
    assert defaulted.state.locale == "CHS"
    assert defaulted.state.secondary_locale is None
    assert defaulted.state.mode == "fuzzy"
    assert defaulted.state.operator == "and"
    assert defaulted.state.case_sensitive is False
    assert defaulted.state.include_history is False
    assert defaulted.state.first_seen_kind == "value"
    assert defaulted.state.sort is None
    assert defaulted.state.text_sources == []
    assert defaulted.state.ref_kinds == []

    cl_defaulted = decode_text_search(
        {"change": "bogus"}, has_beta=True, limits=limits, changelog_mode=True
    )
    assert cl_defaulted.error is None
    assert cl_defaulted.state.changelog == "all"

    assert parse_page_channel("BETA", has_beta=False) == "REL"
    assert parse_page_channel("REL", has_beta=True, has_rel=False) == "BETA"
    with pytest.raises(PageNotFoundError) as exc_info:
        parse_page_channel("bogus", has_beta=True)
    assert exc_info.value.reason == "channel"
    assert exc_info.value.requested_channel == "bogus"
    with pytest.raises(PageNotFoundError):
        decode_text_search({"channel": "bogus"}, has_beta=True, limits=limits)
    with pytest.raises(PageNotFoundError):
        decode_dialogue_index({"channel": "bogus"}, limits=limits, has_beta=True)
    with pytest.raises(PageNotFoundError):
        decode_dialogue_collection({"channel": "bogus"}, limits=limits, has_beta=True)
    with pytest.raises(PageNotFoundError):
        decode_dialogue_changelog({"channel": "bogus"}, has_beta=True)
    with pytest.raises(PageNotFoundError):
        decode_excel_index({"channel": "bogus"}, has_beta=True)
    with pytest.raises(PageNotFoundError):
        decode_excel_file({"channel": "bogus"}, has_beta=True)
    with pytest.raises(PageNotFoundError):
        decode_excel_diff({"channel": "bogus"}, has_beta=True)
    with pytest.raises(PageNotFoundError):
        decode_excel_changelog({"channel": "bogus"}, has_beta=True)


@pytest.mark.anyio
async def test_text_search_changelog_and_internal_helpers(
    compiled_bundle_rel_beta: tuple[Path, Manifest],
    tmp_path: Path,
) -> None:
    bundle_dir, manifest = compiled_bundle_rel_beta
    short_sha = compute_file_sha256(bundle_dir / MANIFEST_FILENAME)[:8]
    with BundleSearcher(bundle_dir, manifest_sha256=None) as searcher:
        browse_req = decode_text_search({}, has_beta=True, limits=searcher.limits).search_request
        assert browse_req is not None
        sample_browse = searcher.text.search(browse_req)
        assert sample_browse.hits
        first_hit = sample_browse.hits[0]
        first_key = first_hit.keys[0].text_key
        excel_files = searcher.excel.list_files(channel="REL", locale="CHS").files
        sample_excel = excel_files[0].filename if excel_files else None
        chapters = searcher.dialogue.list_chapters(locale="CHS")
        sample_chapter_id = chapters[0].chapter_id if chapters else None
        speakers = searcher.dialogue.autocomplete_speakers("派", locale="CHS", limit=5)
        if not speakers:
            speakers = searcher.dialogue.autocomplete_speakers("a", locale="EN", limit=5)

    app = _build_test_app(bundle_dir, tmp_path)
    async with AsyncTestClient(app=app) as client:
        browse_resp = await client.get("/text", headers={"X-Inertia": "true"})
        assert browse_resp.status_code == 200
        browse_body = browse_resp.json()
        assert browse_body["component"] == "TextSearch"
        assert browse_body["props"]["error"] is None
        assert browse_body["props"]["response"]["total"] >= 1
        assert len(browse_body["props"]["versions"]) >= 1

        snippet = first_hit.text.strip().split()[0][:12]
        fuzzy_resp = await client.get(
            "/text",
            params={"q": snippet, "secondary": "1"},
            headers={"X-Inertia": "true"},
        )
        assert fuzzy_resp.status_code == 200
        fuzzy_props = fuzzy_resp.json()["props"]
        assert fuzzy_props["state"]["secondary_locale"] == "EN"
        assert fuzzy_props["response"]["total"] >= 1

        fuzzy_html = await client.get("/text", params={"q": snippet})
        assert fuzzy_html.status_code == 200
        assert f"<title>{snippet} — Text Search — HomoDGCat</title>" in fuzzy_html.text

        exact_json = msgspec.json.encode(ExactTerm(text=snippet)).decode("utf-8")
        exact_resp = await client.get(
            "/text",
            params={"mode": "exact", "exact": exact_json},
            headers={"X-Inertia": "true"},
        )
        assert exact_resp.status_code == 200
        assert exact_resp.json()["props"]["response"]["total"] >= 1

        key_resp = await client.get(
            "/text",
            params={"mode": "key", "key": first_key},
            headers={"X-Inertia": "true"},
        )
        assert key_resp.status_code == 200
        assert key_resp.json()["props"]["response"]["total"] >= 1

        invalid_resp = await client.get(
            "/text",
            params={"channel": "BETA", "speaker": "Paimon"},
            headers={"X-Inertia": "true"},
        )
        assert invalid_resp.status_code == 200
        assert invalid_resp.json()["props"]["error"] is not None
        assert invalid_resp.json()["props"]["response"] is None

        if sample_chapter_id is not None:
            ch_resp = await client.get(
                "/text",
                params={"chapter": str(sample_chapter_id)},
                headers={"X-Inertia": "true"},
            )
            assert ch_resp.status_code == 200
            assert ch_resp.json()["props"]["active_container_label"] is not None

        cl_resp = await client.get("/changelog", headers={"X-Inertia": "true"})
        assert cl_resp.status_code == 200
        cl_body = cl_resp.json()
        assert cl_body["component"] == "Changelog"
        assert cl_body["props"]["active_tab"] == "text"
        assert cl_body["props"]["state"]["changelog"] == "all"
        assert cl_body["props"]["response"] is not None

        cl_beta = await client.get(
            "/changelog/text",
            params={"channel": "BETA", "change": "modified"},
            headers={"X-Inertia": "true"},
        )
        assert cl_beta.status_code == 200
        assert cl_beta.json()["props"]["state"]["channel"] == "BETA"
        assert cl_beta.json()["props"]["state"]["changelog"] == "modified"
        assert cl_beta.json()["props"]["patch_summary"]["to_version"] == manifest.latest_beta

        cl_dialogue = await client.get(
            "/changelog/dialogue",
            params={"channel": "BETA"},
            headers={"X-Inertia": "true"},
        )
        assert cl_dialogue.status_code == 200
        assert cl_dialogue.json()["props"]["active_tab"] == "dialogue"
        assert cl_dialogue.json()["props"]["state"]["channel"] == "REL"

        cl_excel = await client.get("/changelog/excel", headers={"X-Inertia": "true"})
        assert cl_excel.status_code == 200
        assert cl_excel.json()["props"]["active_tab"] == "excel"

        cl_missing = await client.get("/changelog/unknown", headers={"X-Inertia": "true"})
        assert cl_missing.status_code == 404
        assert cl_missing.headers.get("x-inertia") == "true"
        assert cl_missing.headers.get("cache-control") == "no-store"
        cl_missing_body = cl_missing.json()
        assert cl_missing_body["component"] == "NotFound"
        assert cl_missing_body["props"]["reason"] == "page"
        assert cl_missing_body["props"]["section"] == "changelog"

        cl_missing_html = await client.get("/changelog/unknown")
        assert cl_missing_html.status_code == 404
        assert cl_missing_html.headers.get("cache-control") == "no-store"
        assert '"component":"Changelog"' not in cl_missing_html.text
        assert '"component":"NotFound"' in cl_missing_html.text

        xss_html = await client.get("/text", params={"q": "</title><script>alert(1)</script>"})
        assert xss_html.status_code == 200
        assert "<script>alert(1)</script>" not in xss_html.text
        assert "&lt;/title&gt;&lt;script&gt;alert(1)&lt;/script&gt;" in xss_html.text

        ac_too_long = await client.get("/_internal/autocomplete/speakers", params={"q": "x" * 200})
        assert ac_too_long.status_code == 400
        ac_bad_limit = await client.get(
            "/_internal/autocomplete/speakers", params={"q": "a", "limit": "999"}
        )
        assert ac_bad_limit.status_code == 400
        history_empty = await client.get(
            "/_internal/text/key-history",
            params={"text_key": "   ", "text_source": "TextMap"},
        )
        assert history_empty.status_code == 400

        doc_keys_ok = await client.get(
            "/_internal/text/doc-keys",
            params={"doc_id": str(first_hit.doc_id), "v": short_sha},
        )
        assert doc_keys_ok.status_code == 200
        assert "immutable" in doc_keys_ok.headers["cache-control"]
        assert doc_keys_ok.headers["vary"] == "Accept-Encoding"
        assert doc_keys_ok.json()["total"] >= 1

        doc_keys_unversioned = await client.get(
            "/_internal/text/doc-keys",
            params={"doc_id": str(first_hit.doc_id)},
        )
        assert doc_keys_unversioned.status_code == 200
        assert doc_keys_unversioned.headers["cache-control"] == "no-store"

        doc_keys_wrong_v = await client.get(
            "/_internal/text/doc-keys",
            params={"doc_id": str(first_hit.doc_id), "v": "00000000"},
        )
        assert doc_keys_wrong_v.status_code == 200
        assert doc_keys_wrong_v.headers["cache-control"] == "no-store"

        doc_keys_overflow = await client.get(
            "/_internal/text/doc-keys",
            params={"doc_id": "99999999999999999999"},
        )
        assert doc_keys_overflow.status_code == 400

        doc_keys_at_offset_cap = await client.get(
            "/_internal/text/doc-keys",
            params={
                "doc_id": str(first_hit.doc_id),
                "offset": "400",
                "limit": "100",
                "v": short_sha,
            },
        )
        assert doc_keys_at_offset_cap.status_code == 200
        assert doc_keys_at_offset_cap.json()["offset"] == 400
        assert doc_keys_at_offset_cap.json()["limit"] == 100

        doc_keys_offset_overflow = await client.get(
            "/_internal/text/doc-keys",
            params={"doc_id": str(first_hit.doc_id), "offset": "500", "v": short_sha},
        )
        assert doc_keys_offset_overflow.status_code == 400

        doc_keys_window_overflow = await client.get(
            "/_internal/text/doc-keys",
            params={
                "doc_id": str(first_hit.doc_id),
                "offset": "450",
                "limit": "100",
                "v": short_sha,
            },
        )
        assert doc_keys_window_overflow.status_code == 400

        text_props = await client.get("/text", headers={"X-Inertia": "true"})
        assert text_props.status_code == 200
        assert text_props.json()["props"]["max_doc_keys_offset"] == 500

        cl_text_props = await client.get("/changelog/text", headers={"X-Inertia": "true"})
        assert cl_text_props.status_code == 200
        assert cl_text_props.json()["props"]["max_doc_keys_offset"] == 500

        cl_excel_props = await client.get("/changelog/excel", headers={"X-Inertia": "true"})
        assert cl_excel_props.status_code == 200
        assert cl_excel_props.json()["props"]["max_doc_keys_offset"] == 500

        cl_dialogue_props = await client.get("/changelog/dialogue", headers={"X-Inertia": "true"})
        assert cl_dialogue_props.status_code == 200
        assert cl_dialogue_props.json()["props"]["max_doc_keys_offset"] == 500

        chapter_overflow = await client.get(
            "/text",
            params={"chapter": "99999999999999999999"},
            headers={"X-Inertia": "true"},
        )
        assert chapter_overflow.status_code == 200
        assert chapter_overflow.json()["props"]["error"] is not None

        history_ok = await client.get(
            "/_internal/text/key-history",
            params={
                "text_key": first_key,
                "text_source": first_hit.text_source,
                "locale": first_hit.locale,
                "secondary": "1",
                "v": short_sha,
            },
        )
        assert history_ok.status_code == 200
        assert "immutable" in history_ok.headers["cache-control"]
        assert len(history_ok.json()["entries"]) >= 1

        history_bad = await client.get(
            "/_internal/text/key-history",
            params={"text_key": first_key, "text_source": "InvalidSource"},
        )
        assert history_bad.status_code == 400

        if sample_excel is not None:
            ac_excel = await client.get(
                "/_internal/autocomplete/excel-files",
                params={"q": sample_excel[:4], "v": short_sha},
            )
            assert ac_excel.status_code == 200
            assert "immutable" in ac_excel.headers["cache-control"]
            assert sample_excel in ac_excel.json()["items"]

        ac_col = await client.get(
            "/_internal/autocomplete/collections",
            params={"q": "quest:", "v": short_sha},
        )
        assert ac_col.status_code == 200
        assert "items" in ac_col.json()

        ac_spk = await client.get(
            "/_internal/autocomplete/speakers",
            params={"q": "a", "locale": "EN", "v": short_sha},
        )
        assert ac_spk.status_code == 200
        assert "items" in ac_spk.json()
        if speakers:
            assert len(speakers) >= 1


@pytest.mark.anyio
async def test_robots_txt_noscript_and_robots_headers(
    compiled_bundle_rel_beta: tuple[Path, Manifest],
    tmp_path: Path,
) -> None:
    bundle_dir, _manifest = compiled_bundle_rel_beta
    app = _build_test_app(bundle_dir, tmp_path)
    async with AsyncTestClient(app=app) as client:
        robots = await client.get("/robots.txt")
        assert robots.status_code == 200
        assert robots.headers["content-type"] == "text/plain; charset=utf-8"
        assert robots.headers["cache-control"] == "public, max-age=86400"
        assert "x-robots-tag" not in robots.headers
        assert "optimized for human browsing only" in robots.text
        assert GITHUB_REPO_URL in robots.text
        assert BUNDLE_DOWNLOAD_URL in robots.text
        assert "Allow: /$\nAllow: /static/\nDisallow: /\n" in robots.text

        home = await client.get("/")
        assert home.status_code == 200
        assert "x-robots-tag" not in home.headers
        assert "<noscript>" in home.text
        assert "optimized for human browsing only" in " ".join(home.text.split())
        assert GITHUB_REPO_URL in home.text
        assert BUNDLE_DOWNLOAD_URL in home.text

        home_beta = await client.get("/", params={"channel": "BETA"})
        assert home_beta.status_code == 200
        assert home_beta.headers.get("x-robots-tag") == "noindex, nofollow"

        for path in ("/text", "/changelog", "/changelog/excel", "/changelog/dialogue"):
            html_resp = await client.get(path)
            assert html_resp.status_code == 200
            assert html_resp.headers.get("x-robots-tag") == "noindex, nofollow"
            inertia_resp = await client.get(path, headers={"X-Inertia": "true"})
            assert inertia_resp.status_code == 200
            assert inertia_resp.headers.get("x-robots-tag") == "noindex, nofollow"

        health = await client.get("/health")
        assert health.status_code == 200
        assert health.headers.get("x-robots-tag") == "noindex, nofollow"

        helper = await client.get("/_internal/autocomplete/speakers", params={"q": "a"})
        assert helper.status_code == 200
        assert helper.headers.get("x-robots-tag") == "noindex, nofollow"

        favicon = await client.get("/static/favicon.png")
        assert favicon.status_code == 200
        assert "x-robots-tag" not in favicon.headers

        root_favicon = await client.get("/favicon.ico")
        assert root_favicon.status_code == 200
        assert "x-robots-tag" not in root_favicon.headers

    custom_app = _build_test_app(bundle_dir, tmp_path / "custom", asset_url="/cdn-assets/")
    async with AsyncTestClient(app=custom_app) as client:
        custom_robots = await client.get("/robots.txt")
        assert custom_robots.status_code == 200
        assert "Allow: /$\nAllow: /cdn-assets/\nDisallow: /\n" in custom_robots.text

        custom_favicon = await client.get("/cdn-assets/favicon.png")
        assert custom_favicon.status_code == 200
        assert "x-robots-tag" not in custom_favicon.headers

    external_app = _build_test_app(
        bundle_dir, tmp_path / "external", asset_url="https://cdn.example.com/static/"
    )
    async with AsyncTestClient(app=external_app) as client:
        external_robots = await client.get("/robots.txt")
        assert external_robots.status_code == 200
        assert "Allow: /$\nDisallow: /\n" in external_robots.text


def test_dialogue_codec_parsing() -> None:
    limits = QueryLimits()
    idx_default = decode_dialogue_index([], limits=limits)
    assert idx_default.tab == "chapters"
    assert idx_default.locale == "CHS"
    assert idx_default.page == 1

    idx_tags = decode_dialogue_index([("tab", "tags"), ("locale", "EN")], limits=limits)
    assert idx_tags.tab == "tags"
    assert idx_tags.locale == "EN"

    idx_quests = decode_dialogue_index(
        [
            ("tab", "quests"),
            ("locale", "EN"),
            ("family", "WQ"),
            ("q", "aranyaka"),
            ("page", "2"),
            ("limit", "25"),
        ],
        limits=limits,
    )
    assert idx_quests.tab == "quests"
    assert idx_quests.locale == "EN"
    assert idx_quests.quest_family == "WQ"
    assert idx_quests.q == "aranyaka"
    assert idx_quests.page == 2
    assert idx_quests.limit == 25

    coll_state, coll_err = decode_dialogue_collection(
        [
            ("locale", "CHS"),
            ("secondary", "1"),
            ("changes", "1"),
            ("speaker", "Paimon"),
            ("conv", "talk:1:101:0"),
            ("node", "101"),
            ("radius", "10"),
        ],
        limits=limits,
    )
    assert coll_err is None
    assert coll_state.secondary_locale == "EN"
    assert coll_state.changes is True
    assert coll_state.speaker == "Paimon"
    assert coll_state.conv == "talk:1:101:0"
    assert coll_state.node == 101
    assert coll_state.radius == 10

    cl_state = decode_dialogue_changelog(
        [
            ("locale", "EN"),
            ("view", "speakers"),
            ("kind", "anecdote"),
            ("family", "AQ"),
            ("tag", "MAINQUEST_TAG_GUIDE"),
        ]
    )
    assert cl_state.locale == "EN"
    assert cl_state.view == "speakers"
    assert cl_state.kind == "anecdote"
    assert cl_state.quest_family is None
    assert cl_state.quest_tag is None

    cl_tag_state = decode_dialogue_changelog(
        [("locale", "CHS"), ("kind", "quest"), ("tag", "MAINQUEST_TAG_SNEZ_QUEEN")]
    )
    assert cl_tag_state.quest_tag == "MAINQUEST_TAG_SNEZ_QUEEN"
    assert "change_kind" not in msgspec.structs.asdict(cl_tag_state)

    cl_legacy_change = decode_dialogue_changelog(
        [
            ("locale", "CHS"),
            ("kind", "quest"),
            ("tag", "MAINQUEST_TAG_SNEZ_QUEEN"),
            ("change", "modified"),
        ]
    )
    assert cl_legacy_change == cl_tag_state


@pytest.mark.anyio
async def test_inertia_once_props_and_dialogue_routes_end_to_end(
    compiled_bundle_rel_beta: tuple[Path, Manifest],
    tmp_path: Path,
) -> None:
    bundle_dir, _manifest = compiled_bundle_rel_beta
    pin = compute_file_sha256(bundle_dir / MANIFEST_FILENAME)
    short_sha = pin[:8]
    with BundleSearcher(bundle_dir, manifest_sha256=pin) as searcher:
        chapters = searcher.dialogue.list_chapters(locale="CHS")
        activities = searcher.dialogue.list_activities(locale="CHS")
        tags = searcher.dialogue.list_quest_tags()
        collections = searcher.dialogue.list_collections(locale="CHS")
        bounded_sample = next((c for c in collections if c.kind == "quest"), None)
        pool_sample = next(
            (c for c in collections if c.kind not in {"quest", "anecdote", "activity_talk"}),
            None,
        )
        conv_sample_key: str | None = None
        pool_sample_node: int | None = None
        if bounded_sample is not None:
            content = searcher.dialogue.get_collection_content(
                bounded_sample.collection_id, locale="CHS"
            )
            if isinstance(content, QuestCollectionContent):
                for sq in content.subquests:
                    if sq.conversations:
                        conv_sample_key = sq.conversations[0].conversation_key
                        break
                if conv_sample_key is None and content.unattached_conversations:
                    conv_sample_key = content.unattached_conversations[0].conversation_key
            elif content.conversations:
                conv_sample_key = content.conversations[0].conversation_key
        if pool_sample is not None:
            page = searcher.dialogue.get_pool_page(pool_sample.collection_id, locale="CHS", limit=5)
            for conv in page.conversations:
                if conv.lines:
                    pool_sample_node = conv.lines[0].dialog_node_id
                    if conv_sample_key is None:
                        conv_sample_key = conv.conversation_key
                    break
        cl_speakers = searcher.dialogue.changelog_added_speakers(locale="CHS")

    app = _build_test_app(bundle_dir, tmp_path)
    async with AsyncTestClient(app=app) as client:
        once_expected = {"bundle", "supported_locales", "versions"}
        home_initial = await client.get("/", headers={"X-Inertia": "true"})
        assert home_initial.status_code == 200
        home_body = home_initial.json()
        assert once_expected <= set(home_body.get("onceProps", {}))
        assert once_expected <= set(home_body["props"])

        home_cached = await client.get(
            "/",
            headers={
                "X-Inertia": "true",
                "X-Inertia-Except-Once-Props": ",".join(sorted(once_expected)),
            },
        )
        assert home_cached.status_code == 200
        cached_props = home_cached.json()["props"]
        assert once_expected.isdisjoint(cached_props)
        assert "archive_stats" in cached_props

        for raw_tab, expected_tab, expected_sub in (
            ("chapters", "chapters", None),
            ("quests", "quests", None),
            ("tags", "tags", None),
            ("events", "events", None),
            ("anecdotes", "anecdotes", None),
            ("modes", "modes", None),
            ("npc", "npc", None),
            ("pools", "pools", None),
        ):
            tab_resp = await client.get(
                "/dialogue",
                params={"tab": raw_tab},
                headers={"X-Inertia": "true"},
            )
            assert tab_resp.status_code == 200
            assert tab_resp.headers.get("x-robots-tag") == "noindex, nofollow"
            body = tab_resp.json()
            assert body["component"] == "DialogueIndex"
            assert body["props"]["state"]["tab"] == expected_tab
            assert body["props"]["state"]["sub"] == expected_sub
            assert once_expected <= set(body.get("onceProps", {}))
            if raw_tab == "quests":
                qp = body["props"]["quests_page"]
                assert isinstance(qp, dict)
                assert isinstance(qp["quests"], list)
                assert isinstance(qp["total"], int)
                assert qp["offset"] == 0
            if raw_tab == "tags":
                assert isinstance(body["props"]["quest_tags"], list)
                assert body["props"]["counts"]["quest_tags"] == len(tags)
            if raw_tab == "npc":
                cp = body["props"]["collections_page"]
                assert isinstance(cp, dict)
                assert cp["kind"] == "npc"
                assert isinstance(cp["items"], list)
                assert cp["page"] == 1

        huge_quests_resp = await client.get(
            "/dialogue",
            params={"tab": "quests", "page": str((1 << 63) - 1)},
            headers={"X-Inertia": "true"},
        )
        assert huge_quests_resp.status_code == 200
        assert huge_quests_resp.json()["props"]["state"]["page"] == 1

        if chapters:
            ch_id = chapters[0].chapter_id
            ch_resp = await client.get(
                f"/dialogue/chapters/{ch_id}",
                headers={"X-Inertia": "true"},
            )
            assert ch_resp.status_code == 200
            assert ch_resp.json()["component"] == "DialogueChapter"
            assert ch_resp.json()["props"]["chapter"]["chapter"]["chapter_id"] == ch_id
        assert (
            await client.get("/dialogue/chapters/99999999", headers={"X-Inertia": "true"})
        ).status_code == 404

        if activities:
            act_id = activities[0].activity_id
            act_resp = await client.get(
                f"/dialogue/activities/{act_id}",
                headers={"X-Inertia": "true"},
            )
            assert act_resp.status_code == 200
            assert act_resp.json()["component"] == "DialogueActivity"
            assert act_resp.json()["props"]["activity"]["activity_id"] == act_id
        assert (
            await client.get("/dialogue/activities/99999999", headers={"X-Inertia": "true"})
        ).status_code == 404

        if tags:
            tag_name = tags[0].tag
            tag_resp = await client.get(
                f"/dialogue/tags/{tag_name}",
                headers={"X-Inertia": "true"},
            )
            assert tag_resp.status_code == 200
            assert tag_resp.json()["component"] == "DialogueTag"
            assert tag_resp.json()["props"]["tag_data"]["tag"] == tag_name
        assert (
            await client.get("/dialogue/tags/NO_SUCH_TAG", headers={"X-Inertia": "true"})
        ).status_code == 404

        if bounded_sample is not None:
            cid = bounded_sample.collection_id
            b_resp = await client.get(
                f"/dialogue/collections/{cid}",
                params={"secondary": "1", "changes": "1"},
                headers={"X-Inertia": "true"},
            )
            assert b_resp.status_code == 200
            b_props = b_resp.json()["props"]
            assert b_props["detail"]["is_bounded"] is True
            assert b_props["bounded_content"] is not None
            assert b_props["pool_page"] is None
            assert b_props["state"]["secondary_locale"] == "EN"
            assert b_props["state"]["changes"] is True
            assert "secondary_title" in b_props["detail"]
            assert "secondary_changelog_modified_line_count" in b_props["detail"]

            sp_helper = await client.get(
                "/_internal/dialogue/collection-speakers",
                params={"collection": cid, "locale": "CHS", "v": short_sha},
            )
            assert sp_helper.status_code == 200
            assert "immutable" in sp_helper.headers["cache-control"]
            assert sp_helper.json()["collection_id"] == cid

            sp_unversioned = await client.get(
                "/_internal/dialogue/collection-speakers",
                params={"collection": cid, "locale": "CHS"},
            )
            assert sp_unversioned.status_code == 200
            assert sp_unversioned.headers["cache-control"] == "no-store"

        assert (
            await client.get(
                "/dialogue/collections/quest:999999999",
                headers={"X-Inertia": "true"},
            )
        ).status_code == 404
        assert (
            await client.get(
                "/_internal/dialogue/collection-speakers",
                params={"collection": "quest:999999999"},
            )
        ).status_code == 404
        assert (
            await client.get(
                "/_internal/dialogue/collection-speakers",
                params={"collection": "   "},
            )
        ).status_code == 400

        if pool_sample is not None:
            pid = pool_sample.collection_id
            p_resp = await client.get(
                f"/dialogue/collections/{pid}",
                headers={"X-Inertia": "true"},
            )
            assert p_resp.status_code == 200
            p_props = p_resp.json()["props"]
            assert p_props["detail"]["is_bounded"] is False
            assert p_props["detail"]["speakers"] == []
            assert p_props["pool_page"] is not None
            assert p_props["bounded_content"] is None

            if pool_sample_node is not None:
                w_resp = await client.get(
                    f"/dialogue/collections/{pid}",
                    params={"node": str(pool_sample_node), "radius": "5"},
                    headers={"X-Inertia": "true"},
                )
                assert w_resp.status_code == 200
                w_props = w_resp.json()["props"]
                assert w_props["pool_window"] is not None
                assert w_props["pool_window"]["target_dialog_node_id"] == pool_sample_node

            bad_node_resp = await client.get(
                f"/dialogue/collections/{pid}",
                params={"node": "999999999"},
                headers={"X-Inertia": "true"},
            )
            assert bad_node_resp.status_code == 200
            bad_props = bad_node_resp.json()["props"]
            assert bad_props["error"] is not None
            assert bad_props["pool_page"] is not None

            huge_pool_resp = await client.get(
                f"/dialogue/collections/{pid}",
                params={"page": str((1 << 63) - 1)},
                headers={"X-Inertia": "true"},
            )
            assert huge_pool_resp.status_code == 200
            assert huge_pool_resp.json()["props"]["state"]["page"] == 1

        if conv_sample_key is not None:
            c_resp = await client.get(
                f"/dialogue/conversations/{conv_sample_key}",
                params={"secondary": "1"},
                headers={"X-Inertia": "true"},
            )
            assert c_resp.status_code == 200
            assert c_resp.json()["component"] == "DialogueConversation"
            assert (
                c_resp.json()["props"]["data"]["conversation"]["conversation_key"]
                == conv_sample_key
            )
        assert (
            await client.get(
                "/dialogue/conversations/quest:1/no-such-conv",
                headers={"X-Inertia": "true"},
            )
        ).status_code == 404

        cl_dlg = await client.get(
            "/changelog/dialogue",
            params={"channel": "BETA", "locale": "EN", "view": "speakers"},
            headers={"X-Inertia": "true"},
        )
        assert cl_dlg.status_code == 200
        cl_props = cl_dlg.json()["props"]
        assert cl_props["active_tab"] == "dialogue"
        assert cl_props["state"]["channel"] == "REL"
        assert cl_props["dialogue_state"]["locale"] == "EN"
        assert cl_props["dialogue_state"]["view"] == "speakers"
        assert "change_kind" not in cl_props["dialogue_state"]
        assert cl_props["dialogue_changelog"] is not None
        assert cl_props["dialogue_changelog"]["change_kind"] is None
        assert isinstance(cl_props["dialogue_quest_tags"], list)

        cl_default = await client.get(
            "/changelog/dialogue",
            headers={"X-Inertia": "true"},
        )
        cl_legacy = await client.get(
            "/changelog/dialogue",
            params={"change": "modified"},
            headers={"X-Inertia": "true"},
        )
        assert cl_default.status_code == 200
        assert cl_legacy.status_code == 200
        cl_default_props = cl_default.json()["props"]
        cl_legacy_props = cl_legacy.json()["props"]
        assert "change_kind" not in cl_legacy_props["dialogue_state"]
        assert cl_legacy_props["dialogue_changelog"]["change_kind"] is None
        assert (
            cl_legacy_props["dialogue_changelog"]["entries"]
            == cl_default_props["dialogue_changelog"]["entries"]
        )
        ps = cl_props["patch_summary"]
        assert isinstance(ps["dialogue_collections_chs"], int)
        assert isinstance(ps["dialogue_collections_en"], int)
        assert isinstance(ps["dialogue_speakers_chs"], int)
        assert isinstance(ps["dialogue_speakers_en"], int)

        if tags:
            cl_tag_resp = await client.get(
                "/changelog/dialogue",
                params={"tag": tags[0].tag},
                headers={"X-Inertia": "true"},
            )
            assert cl_tag_resp.status_code == 200
            assert cl_tag_resp.json()["props"]["dialogue_state"]["quest_tag"] == tags[0].tag

        if cl_speakers:
            sp_name = cl_speakers[0].name
            cl_sp_resp = await client.get(
                "/_internal/dialogue/changelog-speaker-collections",
                params={
                    "speaker": sp_name,
                    "locale": "CHS",
                    "tag": tags[0].tag if tags else None,
                    "v": short_sha,
                },
            )
            assert cl_sp_resp.status_code == 200
            assert "immutable" in cl_sp_resp.headers["cache-control"]
            assert cl_sp_resp.json()["speaker"] == sp_name

        assert (
            await client.get(
                "/_internal/dialogue/changelog-speaker-collections",
                params={"speaker": "  "},
            )
        ).status_code == 400
        assert (
            await client.get(
                "/_internal/dialogue/changelog-speaker-collections",
                params={"speaker": "Paimon", "kind": "invalid_kind"},
            )
        ).status_code == 400

        for edge_q in ("²", "99999999999999999999"):
            edge_resp = await client.get(
                "/dialogue",
                params={"tab": "quests", "q": edge_q},
                headers={"X-Inertia": "true"},
            )
            assert edge_resp.status_code == 200
            assert edge_resp.json()["props"]["quests_page"]["total"] == 0

        text_only_counts = msgspec.structs.replace(
            read_sqlite_stats(bundle_dir / SQLITE_FILENAME)[1],
            dialogue=None,
        )
        text_only_summary = PatchSummary.from_bundle_stats(
            _manifest,
            text_only_counts,
            "REL",
            dialogue_cl_counts=DialogueChangelogSummaryCounts(
                collections_chs=0,
                collections_en=0,
                added_speakers_chs=0,
                added_speakers_en=0,
            ),
        )
        assert text_only_summary.dialogue_collections is None
        assert text_only_summary.dialogue_collections_chs is None
        assert text_only_summary.dialogue_collections_en is None
        assert text_only_summary.dialogue_speakers_chs is None
        assert text_only_summary.dialogue_speakers_en is None


def test_excel_codecs_validation() -> None:
    idx_state = decode_excel_index({"channel": "BETA", "locale": "EN", "q": "Mat"}, has_beta=True)
    assert (idx_state.channel, idx_state.locale, idx_state.q) == ("BETA", "EN", "Mat")
    idx_no_beta = decode_excel_index({"channel": "BETA"}, has_beta=False)
    assert idx_no_beta.channel == "REL"

    file_state, file_err = decode_excel_file(
        {
            "channel": "BETA",
            "locale": "EN",
            "secondary": "1",
            "view": "json",
            "q": "ab",
            "cs": "1",
            "regex": "1",
            "line": "12",
            "record": "#42",
            "page": "2",
            "limit": "50",
        },
        has_beta=True,
    )
    assert file_err is None
    assert file_state.channel == "BETA"
    assert file_state.locale == "EN"
    assert file_state.secondary_locale == "CHS"
    assert file_state.view == "json"
    assert file_state.q == "ab"
    assert file_state.cs is True
    assert file_state.regex is True
    assert file_state.record == "42"
    assert file_state.line == 12
    assert file_state.page == 2
    assert file_state.limit == 50

    bad_cs_state, bad_cs_err = decode_excel_file({"view": "json", "cs": "bogus"}, has_beta=True)
    assert bad_cs_err is None
    assert bad_cs_state.cs is False

    bad_view_state, bad_view_err = decode_excel_file({"view": "bogus"}, has_beta=True)
    assert bad_view_err is None
    assert bad_view_state.view == "records"

    ws_json_state, ws_json_err = decode_excel_file(
        {"view": "json", "q": '  ": '},
        has_beta=True,
    )
    assert ws_json_err is None
    assert ws_json_state.q == '  ": '

    ws_rec_state, ws_rec_err = decode_excel_file(
        {"view": "records", "q": "  ab  "},
        has_beta=True,
    )
    assert ws_rec_err is None
    assert ws_rec_state.q == "ab"

    long_json_state, long_json_err = decode_excel_file(
        {"view": "json", "q": "x" * (MAX_SEARCH_QUERY_CHARS + 1)},
        has_beta=True,
    )
    assert long_json_err is not None
    assert long_json_state.q == ""

    diff_state, diff_err = decode_excel_diff(
        {
            "locale": "CHS",
            "secondary": "EN",
            "kind": "modified",
            "field": "nameTextMapHash",
            "q": "1001",
            "page": "2",
            "limit": "25",
        },
        has_beta=True,
    )
    assert diff_err is None
    assert diff_state.kind == "modified"
    assert diff_state.field == "nameTextMapHash"
    assert diff_state.secondary_locale == "EN"
    assert diff_state.page == 2
    assert diff_state.limit == 25

    removed_diff_state, removed_diff_err = decode_excel_diff({"kind": "removed"}, has_beta=True)
    assert removed_diff_err is None
    assert removed_diff_state.kind == "removed"

    bad_kind_state, bad_kind_err = decode_excel_diff({"kind": "bogus"}, has_beta=True)
    assert bad_kind_err is None
    assert bad_kind_state.kind is None

    cl_state = decode_excel_changelog({"channel": "BETA", "locale": "EN"}, has_beta=True)
    assert (cl_state.channel, cl_state.locale) == ("BETA", "EN")


@pytest.mark.anyio
async def test_excel_pages_and_changelog(
    compiled_bundle_rel_beta: tuple[Path, Manifest],
    tmp_path: Path,
) -> None:
    bundle_dir, _manifest = compiled_bundle_rel_beta
    pin = compute_file_sha256(bundle_dir / MANIFEST_FILENAME)
    app = _build_test_app(bundle_dir, tmp_path)
    async with AsyncTestClient(app=app) as client:
        idx_resp = await client.get(
            "/excel",
            headers={"X-Inertia": "true", "Accept-Encoding": "gzip"},
        )
        assert idx_resp.status_code == 200
        assert idx_resp.headers.get("x-robots-tag") == "noindex, nofollow"
        assert len(idx_resp.content) >= 1024
        assert idx_resp.headers.get("content-encoding") == "gzip"
        vary_tokens = [tok.strip().lower() for tok in idx_resp.headers["vary"].split(",")]
        assert len(vary_tokens) == len(set(vary_tokens))
        assert "accept-encoding" in vary_tokens
        idx_body = idx_resp.json()
        assert idx_body["component"] == "ExcelIndex"
        assert "patch_summary" not in idx_body["props"]
        files = idx_body["props"]["data"]["files"]
        assert len(files) >= 1
        sample_file = files[0]["filename"]
        assert files[0]["record_count"] >= 0
        assert files[0]["byte_size"] > 0

        beta_idx = await client.get(
            "/excel",
            params={"channel": "BETA", "locale": "EN"},
            headers={"X-Inertia": "true"},
        )
        assert beta_idx.status_code == 200
        assert beta_idx.json()["props"]["state"]["channel"] == "BETA"
        assert beta_idx.json()["props"]["state"]["locale"] == "EN"

        rec_resp = await client.get(
            f"/excel/{sample_file}",
            params={"secondary": "1"},
            headers={"X-Inertia": "true"},
        )
        assert rec_resp.status_code == 200
        assert rec_resp.headers.get("x-robots-tag") == "noindex, nofollow"
        rec_body = rec_resp.json()
        assert rec_body["component"] == "ExcelFile"
        rec_props = rec_body["props"]
        assert rec_props["filename"] == sample_file
        assert "patch_summary" not in rec_props
        assert rec_props["records_data"] is not None
        assert rec_props["file_meta"] is None
        assert rec_props["error"] is None
        assert rec_props["records_data"]["secondary_locale"] == "EN"

        json_suffix_resp = await client.get(
            f"/excel/{sample_file}.json",
            headers={"X-Inertia": "true"},
        )
        assert json_suffix_resp.status_code == 404
        assert json_suffix_resp.headers.get("x-inertia") == "true"
        assert json_suffix_resp.headers.get("cache-control") == "no-store"
        json_suffix_body = json_suffix_resp.json()
        assert json_suffix_body["component"] == "NotFound"
        assert json_suffix_body["props"]["reason"] == "excel_file"
        assert json_suffix_body["props"]["resource_id"] == f"{sample_file}.json"
        assert json_suffix_body["props"]["other_channel_match"] is None

        json_suffix_diff_resp = await client.get(
            f"/excel/{sample_file}.json/diff",
            headers={"X-Inertia": "true"},
        )
        assert json_suffix_diff_resp.status_code == 404
        assert json_suffix_diff_resp.json()["props"]["reason"] == "excel_diff"
        assert json_suffix_diff_resp.json()["props"]["other_channel_match"] is None

        json_resp = await client.get(
            f"/excel/{sample_file}",
            params={"view": "json", "line": "2", "q": "id", "cs": "1", "regex": "1"},
            headers={"X-Inertia": "true"},
        )
        assert json_resp.status_code == 200
        json_props = json_resp.json()["props"]
        assert "patch_summary" not in json_props
        assert json_props["file_meta"] is not None
        assert json_props["records_data"] is None
        assert json_props["file_meta"]["filename"] == sample_file
        assert json_props["file_meta"]["total_lines"] > 0
        assert "content" not in json_props["file_meta"]
        assert "annotations" not in json_props["file_meta"]
        assert json_props["state"]["line"] == 2
        assert json_props["state"]["q"] == "id"
        assert json_props["state"]["cs"] is True
        assert json_props["state"]["regex"] is True

        short_sha = pin[:8]
        cache_before = (await client.get("/health")).json()["cache_size"]
        content_resp = await client.get(
            "/_internal/excel/content",
            params={"file": sample_file, "channel": "REL", "v": short_sha},
            headers={"Accept-Encoding": "gzip"},
        )
        assert content_resp.status_code == 200
        assert content_resp.headers["content-type"] == "text/plain; charset=utf-8"
        assert "immutable" in content_resp.headers["cache-control"]
        assert content_resp.headers["vary"] == "Accept-Encoding"
        assert content_resp.text.lstrip().startswith(("[", "{"))

        content_json_suffix = await client.get(
            "/_internal/excel/content",
            params={"file": f"{sample_file}.json", "channel": "REL"},
        )
        assert content_json_suffix.status_code == 404
        assert content_json_suffix.headers.get("cache-control") == "no-store"

        content_padded = await client.get(
            "/_internal/excel/content",
            params={"file": f" {sample_file} ", "channel": "REL"},
        )
        assert content_padded.status_code == 404

        ann_json_suffix = await client.get(
            "/_internal/excel/annotations",
            params={"file": f"{sample_file}.json", "channel": "REL", "locale": "CHS"},
        )
        assert ann_json_suffix.status_code == 404
        assert ann_json_suffix.headers.get("cache-control") == "no-store"

        content_no_gzip = await client.get(
            "/_internal/excel/content",
            params={"file": sample_file, "v": short_sha},
            headers={"Accept-Encoding": "gzip;q=0"},
        )
        assert content_no_gzip.status_code == 200
        assert content_no_gzip.headers.get("content-encoding") is None
        assert content_no_gzip.headers["vary"] == "Accept-Encoding"

        content_unversioned = await client.get(
            "/_internal/excel/content",
            params={"file": sample_file},
        )
        assert content_unversioned.status_code == 200
        assert content_unversioned.headers["cache-control"] == "no-store"

        ann_resp = await client.get(
            "/_internal/excel/annotations",
            params={"file": sample_file, "channel": "REL", "locale": "CHS", "v": short_sha},
            headers={"Accept-Encoding": "gzip"},
        )
        assert ann_resp.status_code == 200
        assert ann_resp.headers["content-type"] == "application/json"
        assert "immutable" in ann_resp.headers["cache-control"]
        assert ann_resp.headers["vary"] == "Accept-Encoding"
        ann_body = ann_resp.json()
        assert ann_body["filename"] == sample_file
        assert ann_body["channel"] == "REL"
        assert ann_body["locale"] == "CHS"
        assert len(ann_body["lines"]) == len(ann_body["keys"])
        assert isinstance(ann_body["texts"], dict)

        ann_unversioned = await client.get(
            "/_internal/excel/annotations",
            params={"file": sample_file, "locale": "EN"},
        )
        assert ann_unversioned.status_code == 200
        assert ann_unversioned.headers["cache-control"] == "no-store"
        assert ann_unversioned.json()["locale"] == "EN"

        cache_after = (await client.get("/health")).json()["cache_size"]
        assert cache_after == cache_before

        assert (
            await client.get(
                "/_internal/excel/content",
                params={"file": "NoSuchExcelConfigData"},
            )
        ).status_code == 404
        assert (
            await client.get(
                "/_internal/excel/content",
                params={"file": "   "},
            )
        ).status_code == 400
        assert (
            await client.get(
                "/_internal/excel/annotations",
                params={"file": "NoSuchExcelConfigData", "locale": "CHS"},
            )
        ).status_code == 404
        assert (
            await client.get(
                "/_internal/excel/annotations",
                params={"file": sample_file, "locale": "BOGUS"},
            )
        ).status_code == 400

        bad_rec_resp = await client.get(
            f"/excel/{sample_file}",
            params={"record": "999999999"},
            headers={"X-Inertia": "true"},
        )
        assert bad_rec_resp.status_code == 200
        bad_rec_props = bad_rec_resp.json()["props"]
        assert bad_rec_props["error"] is not None
        assert bad_rec_props["records_data"] is not None

        bad_view_resp = await client.get(
            f"/excel/{sample_file}",
            params={"view": "bogus"},
            headers={"X-Inertia": "true"},
        )
        assert bad_view_resp.status_code == 200
        assert bad_view_resp.json()["props"]["error"] is None
        assert bad_view_resp.json()["props"]["state"]["view"] == "records"
        assert bad_view_resp.json()["props"]["records_data"] is not None

        missing_excel_inertia = await client.get(
            "/excel/NoSuchExcelConfigData",
            headers={"X-Inertia": "true"},
        )
        assert missing_excel_inertia.status_code == 404
        assert missing_excel_inertia.headers.get("x-inertia") == "true"
        assert missing_excel_inertia.headers.get("cache-control") == "no-store"
        missing_excel_body = missing_excel_inertia.json()
        assert missing_excel_body["component"] == "NotFound"
        assert missing_excel_body["props"]["reason"] == "excel_file"
        assert missing_excel_body["props"]["resource_id"] == "NoSuchExcelConfigData"
        assert missing_excel_body["props"]["section"] == "excel"
        assert missing_excel_body["props"]["other_channel_match"] is None

        missing_excel_html = await client.get("/excel/NoSuchExcelConfigData")
        assert missing_excel_html.status_code == 404
        assert missing_excel_html.headers.get("cache-control") == "no-store"
        assert '"component":"ExcelFile"' not in missing_excel_html.text
        assert '"component":"NotFound"' in missing_excel_html.text

        assert (await client.get(f"/dialogue/chapters/{(1 << 63) + 7}")).status_code == 404
        assert (await client.get(f"/dialogue/activities/{(1 << 63) + 7}")).status_code == 404

        inertia_version = rec_resp.headers.get("x-inertia-version") or ""
        assert short_sha in inertia_version
        stale_version_resp = await client.get(
            "/excel",
            headers={"X-Inertia": "true", "X-Inertia-Version": "stale-version"},
        )
        assert stale_version_resp.status_code == 409

        cl_resp = await client.get(
            "/changelog/excel",
            params={"locale": "CHS"},
            headers={"X-Inertia": "true"},
        )
        assert cl_resp.status_code == 200
        cl_props = cl_resp.json()["props"]
        assert cl_props["active_tab"] == "excel"
        assert cl_props["excel_state"]["locale"] == "CHS"
        assert cl_props["excel_changelog"] is not None
        cl_summary = cl_props["excel_changelog"]["summary"]
        assert "removed_files" not in cl_summary
        assert cl_summary["added_files"] >= 0 and cl_summary["modified_files"] >= 0
        entries = cl_props["excel_changelog"]["entries"]
        assert entries
        assert all(e["change_kind"] in {"added", "modified"} for e in entries)

        diff_file = entries[0]["filename"]
        diff_resp = await client.get(
            f"/excel/{diff_file}/diff",
            params={"secondary": "1"},
            headers={"X-Inertia": "true"},
        )
        assert diff_resp.status_code == 200
        diff_props = diff_resp.json()["props"]
        assert "patch_summary" not in diff_props
        assert diff_props["diff"] is not None
        assert "file_exists" not in diff_props["diff"]
        assert diff_props["file_meta"]["filename"] == diff_file
        assert diff_props["file_meta"]["diff"] == diff_props["diff"]["counts"]
        assert "content" not in diff_props["file_meta"]
        assert "annotations" not in diff_props["file_meta"]
        assert diff_props["counterpart_diff"] is None
        assert diff_props["diff"]["secondary_locale"] == "EN"
        assert diff_props["error"] is None

        bad_kind_diff = await client.get(
            f"/excel/{diff_file}/diff",
            params={"kind": "bogus"},
            headers={"X-Inertia": "true"},
        )
        assert bad_kind_diff.status_code == 200
        bad_kind_props = bad_kind_diff.json()["props"]
        assert bad_kind_props["error"] is None
        assert bad_kind_props["state"]["kind"] is None
        assert bad_kind_props["diff"] is not None

        unchanged_file = next(f["filename"] for f in files if f["diff"] is None)
        empty_diff_resp = await client.get(
            f"/excel/{unchanged_file}/diff",
            headers={"X-Inertia": "true"},
        )
        assert empty_diff_resp.status_code == 200
        empty_props = empty_diff_resp.json()["props"]
        assert empty_props["diff"] is None
        assert empty_props["file_meta"]["filename"] == unchanged_file
        assert empty_props["file_meta"]["diff"] is None
        assert empty_props["counterpart_diff"] is None
        assert empty_props["error"] is None

        bad_unchanged_diff = await client.get(
            f"/excel/{unchanged_file}/diff",
            params={"kind": "bogus"},
            headers={"X-Inertia": "true"},
        )
        assert bad_unchanged_diff.status_code == 200
        bad_unchanged_props = bad_unchanged_diff.json()["props"]
        assert bad_unchanged_props["error"] is None
        assert bad_unchanged_props["state"]["kind"] is None
        assert bad_unchanged_props["diff"] is None
        assert bad_unchanged_props["file_meta"]["filename"] == unchanged_file

        missing_diff = await client.get(
            "/excel/NoSuchExcelConfigData/diff",
            headers={"X-Inertia": "true"},
        )
        assert missing_diff.status_code == 404
        assert missing_diff.headers.get("x-inertia") == "true"
        assert missing_diff.headers.get("cache-control") == "no-store"
        missing_diff_body = missing_diff.json()
        assert missing_diff_body["component"] == "NotFound"
        assert missing_diff_body["props"]["reason"] == "excel_diff"
        assert (
            await client.get(
                "/excel/NoSuchExcelConfigData/diff",
                params={"kind": "bogus"},
                headers={"X-Inertia": "true"},
            )
        ).status_code == 404

        rel_only_file = next((f["filename"] for f in files if not f["in_beta"]), None)
        if rel_only_file is not None:
            beta_missing_diff = await client.get(
                f"/excel/{rel_only_file}/diff",
                params={"channel": "BETA"},
                headers={"X-Inertia": "true"},
            )
            assert beta_missing_diff.status_code == 404
            assert beta_missing_diff.headers.get("x-inertia") == "true"
            beta_diff_props = beta_missing_diff.json()["props"]
            assert beta_diff_props["reason"] == "excel_diff"
            match = beta_diff_props["other_channel_match"]
            assert match is not None
            assert match["channel"] == "REL"
            expected_is_diff = next(
                f["diff"] is not None for f in files if f["filename"] == rel_only_file
            )
            assert match["is_diff"] is expected_is_diff
            assert match["url"] == (
                f"/excel/{rel_only_file}/diff" if expected_is_diff else f"/excel/{rel_only_file}"
            )

        decoded_bad = decode_text_search(
            [
                ("locale", "BOGUS"),
                ("mode", "exact"),
                ("exact", '{"kind":"term","text":"   "}'),
            ],
            has_beta=True,
            limits=QueryLimits(),
        )
        assert decoded_bad.error is not None
        assert decoded_bad.state.exact is None


@pytest.mark.anyio
async def test_compression_excludes_and_excel_worker_gzip(
    compiled_bundle_rel_beta: tuple[Path, Manifest],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle_dir, _manifest = compiled_bundle_rel_beta
    web_root, assets_dir = _make_stub_web_env(tmp_path)
    large_ico = b"\x00\x00\x01\x00" + b"I" * 2048
    large_png = b"\x89PNG\r\n\x1a\n" + b"P" * 2048
    (web_root / "public" / "favicon.ico").write_bytes(large_ico)
    (assets_dir / "favicon.ico").write_bytes(large_ico)
    (assets_dir / "favicon.png").write_bytes(large_png)
    settings = WebSettings(
        bundle_dir=bundle_dir,
        web_root=web_root,
        bundle_output_dir=assets_dir,
        dev_mode=False,
        debug=False,
        log_json=False,
        cache_max_entries=16,
    )
    app = create_app(settings=settings, enable_vite=True)
    short_sha = compute_file_sha256(bundle_dir / MANIFEST_FILENAME)[:8]
    large_json = (
        "[\n" + ",\n".join(f'  {{"id": {i}, "label": "row_{i:04d}"}}' for i in range(80)) + "\n]"
    ).encode("utf-8")
    large_lines = list(range(2, 162, 2))
    large_keys = [str(100_000 + i) for i in range(80)]
    large_texts = {k: f"Localized text entry {k} with enough bytes to compress" for k in large_keys}

    async with AsyncTestClient(app=app) as client:
        ico_resp = await client.get("/favicon.ico", headers={"Accept-Encoding": "gzip"})
        assert ico_resp.status_code == 200
        assert ico_resp.headers.get("content-encoding") is None
        assert ico_resp.content == large_ico

        png_resp = await client.get("/static/favicon.png", headers={"Accept-Encoding": "gzip"})
        assert png_resp.status_code == 200
        assert png_resp.headers.get("content-encoding") is None
        assert png_resp.content == large_png

        runtime = app.state.web_runtime
        monkeypatch.setattr(
            runtime.searcher.excel,
            "get_raw_content",
            lambda *_args, **_kwargs: ("SyntheticLargeConfigData", large_json),
        )
        monkeypatch.setattr(
            runtime.searcher.excel,
            "get_file_annotations",
            lambda *_args, **_kwargs: (
                "SyntheticLargeConfigData",
                large_lines,
                large_keys,
                large_texts,
            ),
        )

        content_gz = await client.get(
            "/_internal/excel/content",
            params={"file": "SyntheticLargeConfigData", "v": short_sha},
            headers={"Accept-Encoding": "gzip, br"},
        )
        assert content_gz.status_code == 200
        assert content_gz.headers["content-encoding"] == "gzip"
        assert content_gz.headers["content-type"] == "text/plain; charset=utf-8"
        assert content_gz.headers["vary"] == "Accept-Encoding"
        assert content_gz.content == large_json

        content_plain = await client.get(
            "/_internal/excel/content",
            params={"file": "SyntheticLargeConfigData", "v": short_sha},
            headers={"Accept-Encoding": "identity"},
        )
        assert content_plain.status_code == 200
        assert content_plain.headers.get("content-encoding") is None
        assert content_plain.headers["vary"] == "Accept-Encoding"
        assert content_plain.content == large_json

        ann_gz = await client.get(
            "/_internal/excel/annotations",
            params={"file": "SyntheticLargeConfigData", "locale": "CHS", "v": short_sha},
            headers={"Accept-Encoding": "gzip"},
        )
        assert ann_gz.status_code == 200
        assert ann_gz.headers["content-encoding"] == "gzip"
        assert ann_gz.headers["content-type"] == "application/json"
        assert ann_gz.headers["vary"] == "Accept-Encoding"
        assert ann_gz.json()["texts"] == large_texts

        monkeypatch.setattr(
            runtime.searcher.excel,
            "autocomplete_files",
            lambda *_args, **_kwargs: [
                f"LongTableNameForCompressionTest{i:03d}ExcelConfigData" for i in range(40)
            ],
        )
        ac_gz = await client.get(
            "/_internal/autocomplete/excel-files",
            params={"q": "Long", "v": short_sha},
            headers={"Accept-Encoding": "gzip"},
        )
        assert ac_gz.status_code == 200
        assert ac_gz.headers["content-encoding"] == "gzip"
        assert ac_gz.headers["vary"] == "Accept-Encoding"
        assert len(ac_gz.json()["items"]) == 40


@pytest.mark.anyio
async def test_not_found_consistency_channel_policy_and_strict_routes(
    compiled_bundle_rel_beta: tuple[Path, Manifest],
    compiled_bundle_rel_only: tuple[Path, Manifest],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    beta_bundle_dir, beta_manifest = compiled_bundle_rel_beta
    app = _build_test_app(beta_bundle_dir, tmp_path / "dual")
    inertia = {"X-Inertia": "true"}

    async with AsyncTestClient(app=app) as client:
        html_404 = await client.get("/missing-page")
        assert html_404.status_code == 404
        assert "text/html" in html_404.headers["content-type"]
        assert html_404.headers.get("cache-control") == "no-store"
        assert html_404.headers.get("x-robots-tag") == "noindex, nofollow"
        assert "x-inertia" in html_404.headers.get("vary", "").lower()
        assert "<title>404 — HomoDGCat</title>" in html_404.text
        assert "404 — Page not found" in html_404.text
        assert '"component":"NotFound"' in html_404.text

        inertia_404 = await client.get("/missing-page", headers=inertia)
        assert inertia_404.status_code == 404
        assert inertia_404.headers.get("x-inertia") == "true"
        assert inertia_404.headers.get("cache-control") == "no-store"
        body = inertia_404.json()
        assert body["component"] == "NotFound"
        assert set(body["onceProps"]) == {"bundle", "supported_locales", "versions"}
        props = body["props"]
        assert props["reason"] == "page"
        assert props["requested_path"] == "/missing-page"
        assert props["locale"] is None
        assert props["channel"] == "REL"
        assert props["section"] is None
        assert props["other_channel_match"] is None

        inertia_404_cached_once = await client.get(
            "/missing-page?locale=EN&channel=BETA",
            headers={
                "X-Inertia": "true",
                "X-Inertia-Except-Once-Props": "bundle,supported_locales,versions",
            },
        )
        assert inertia_404_cached_once.status_code == 404
        cached_props = inertia_404_cached_once.json()["props"]
        assert "bundle" not in cached_props
        assert "supported_locales" not in cached_props
        assert "versions" not in cached_props
        assert cached_props["locale"] == "EN"
        assert cached_props["channel"] == "BETA"

        partial_404 = await client.get(
            "/excel/NoSuchExcelConfigData",
            headers={
                "X-Inertia": "true",
                "X-Inertia-Partial-Component": "ExcelFile",
                "X-Inertia-Partial-Data": "records_data",
                "X-Inertia-Partial-Except": "bundle",
            },
        )
        assert partial_404.status_code == 404
        partial_body = partial_404.json()
        assert partial_body["component"] == "NotFound"
        assert set(partial_body["onceProps"]) == {"bundle", "supported_locales", "versions"}
        assert "bundle" in partial_body["props"]
        assert "supported_locales" in partial_body["props"]
        assert "versions" in partial_body["props"]
        assert partial_body["props"]["reason"] == "excel_file"
        assert partial_body["props"]["resource_id"] == "NoSuchExcelConfigData"

        upper_inertia_unmatched = await client.get("/missing-page", headers={"X-Inertia": "TRUE"})
        assert upper_inertia_unmatched.status_code == 404
        assert "text/html" in upper_inertia_unmatched.headers["content-type"]
        assert '"component":"NotFound"' in upper_inertia_unmatched.text

        upper_inertia_matched = await client.get(
            "/excel/NoSuchExcelConfigData", headers={"X-Inertia": "TRUE"}
        )
        assert upper_inertia_matched.status_code == 404
        assert "text/html" in upper_inertia_matched.headers["content-type"]
        assert '"component":"NotFound"' in upper_inertia_matched.text

        stale_version_404 = await client.get(
            "/missing-page?locale=EN",
            headers={"X-Inertia": "true", "X-Inertia-Version": "stale-version-id"},
        )
        assert stale_version_404.status_code == 409
        assert stale_version_404.headers.get("x-inertia-location") == "/missing-page?locale=EN"
        assert stale_version_404.headers.get("cache-control") == "no-store"
        assert stale_version_404.headers.get("x-robots-tag") == "noindex, nofollow"
        assert "x-inertia" in stale_version_404.headers.get("vary", "").lower()

        head_missing = await client.head("/missing-page")
        assert head_missing.status_code == 404
        assert head_missing.content == b""
        assert head_missing.headers.get("cache-control") == "no-store"
        assert head_missing.headers.get("x-robots-tag") == "noindex, nofollow"

        head_internal = await client.head("/_internal/missing")
        assert head_internal.status_code == 404
        assert head_internal.content == b""
        assert "application/json" in head_internal.headers["content-type"]
        assert head_internal.headers.get("cache-control") == "no-store"

        post_405 = await client.post("/text")
        assert post_405.status_code == 405
        assert "GET" in post_405.headers.get("allow", "")
        assert post_405.headers.get("cache-control") == "no-store"
        assert post_405.headers.get("x-robots-tag") == "noindex, nofollow"
        assert post_405.json()["status_code"] == 405

        head_home_405 = await client.head("/")
        assert head_home_405.status_code == 405
        assert head_home_405.content == b""
        assert "GET" in head_home_405.headers.get("allow", "")
        assert head_home_405.headers.get("cache-control") == "no-store"
        assert head_home_405.headers.get("x-robots-tag") == "noindex, nofollow"

        double_slash_inertia = await client.get(
            "http://testserver.local//evil.com/foo", headers=inertia
        )
        assert double_slash_inertia.status_code == 404
        assert double_slash_inertia.json()["url"] == "/evil.com/foo"
        assert double_slash_inertia.json()["props"]["requested_path"] == "/evil.com/foo"

        double_slash_stale = await client.get(
            "http://testserver.local//evil.com/foo",
            headers={"X-Inertia": "true", "X-Inertia-Version": "stale-version-id"},
        )
        assert double_slash_stale.status_code == 409
        assert double_slash_stale.headers.get("x-inertia-location") == "/evil.com/foo"

        double_slash_internal = await client.get("http://testserver.local//_internal/missing")
        assert double_slash_internal.status_code == 404
        assert "application/json" in double_slash_internal.headers["content-type"]
        assert double_slash_internal.json() == {"status_code": 404, "detail": "Not Found"}

        encoded_hash_404 = await client.get("/excel/Foo%23Bar%3FBaz?locale=EN", headers=inertia)
        assert encoded_hash_404.status_code == 404
        assert encoded_hash_404.json()["url"] == "/excel/Foo%23Bar%3FBaz?locale=EN"

        xss_404 = await client.get("/</script><script>alert(1)</script>")
        assert xss_404.status_code == 404
        assert "</script><script>alert(1)</script>" not in xss_404.text
        assert "<h1 " in xss_404.text

        json_404 = await client.get("/missing-page", headers={"Accept": "application/json"})
        assert json_404.status_code == 404
        assert "application/json" in json_404.headers["content-type"]
        assert json_404.headers.get("cache-control") == "no-store"
        assert json_404.json() == {"status_code": 404, "detail": "Not Found"}

        upper_json_404 = await client.get("/missing-page", headers={"Accept": "APPLICATION/JSON"})
        assert upper_json_404.status_code == 404
        assert "application/json" in upper_json_404.headers["content-type"]

        q_zero_html = await client.get(
            "/missing-page", headers={"Accept": "text/html;q=0, application/json"}
        )
        assert q_zero_html.status_code == 404
        assert "application/json" in q_zero_html.headers["content-type"]

        q_zero_json = await client.get(
            "/missing-page", headers={"Accept": "application/json;q=0, */*"}
        )
        assert q_zero_json.status_code == 404
        assert "text/html" in q_zero_json.headers["content-type"]

        fetch_json_404 = await client.get(
            "/missing-page", headers={"Accept": "application/json, text/plain, */*"}
        )
        assert fetch_json_404.status_code == 404
        assert "application/json" in fetch_json_404.headers["content-type"]

        internal_404 = await client.get("/_internal/excel/content", params={"file": "NoSuchTable"})
        assert internal_404.status_code == 404
        assert internal_404.headers.get("cache-control") == "no-store"
        internal_detail = internal_404.json()["detail"]
        assert not internal_detail.startswith("'")
        assert not internal_detail.endswith("'")

        padded_coll_speakers = await client.get(
            "/_internal/dialogue/collection-speakers",
            params={"collection": " quest:1 "},
        )
        assert padded_coll_speakers.status_code == 404

        static_404 = await client.get("/static/does-not-exist.js")
        assert static_404.status_code == 404
        assert static_404.headers.get("cache-control") == "no-store"
        assert "text/plain" in static_404.headers.get("content-type", "")
        assert "NotFound" not in static_404.text

        bare_static_404 = await client.get("/static")
        assert bare_static_404.status_code == 404
        assert bare_static_404.headers.get("cache-control") == "no-store"
        assert "text/plain" in bare_static_404.headers.get("content-type", "")
        assert "NotFound" not in bare_static_404.text

        long_name = "A" * 300
        long_excel_404 = await client.get(f"/excel/{long_name}", headers=inertia)
        assert long_excel_404.status_code == 404
        long_res_id = long_excel_404.json()["props"]["resource_id"]
        assert len(long_res_id) == 129
        assert long_res_id.endswith("…")

        for dup_query in ("channel=bogus&channel=REL", "channel=REL&channel=bogus"):
            for dup_route in ("/", "/text", "/excel", "/dialogue/chapters/999"):
                dup_resp = await client.get(f"{dup_route}?{dup_query}", headers=inertia)
                assert dup_resp.status_code == 404, (dup_route, dup_query)
                assert dup_resp.json()["props"]["reason"] == "channel"
                assert dup_resp.json()["props"]["requested_channel"] == "bogus"

        dup_locale_404 = await client.get(
            "/dialogue/chapters/999?locale=EN&locale=CHS", headers=inertia
        )
        assert dup_locale_404.status_code == 404
        assert dup_locale_404.json()["props"]["locale"] == "EN"

        excel_files = (await client.get("/excel", headers=inertia)).json()["props"]["data"]["files"]
        sample_file = excel_files[0]["filename"]

        double_hash_rec = await client.get(
            f"/excel/{sample_file}",
            params={"record": "##42"},
            headers=inertia,
        )
        assert double_hash_rec.status_code == 200
        dh_props = double_hash_rec.json()["props"]
        assert dh_props["state"]["record"] is None
        assert dh_props["error"] is not None
        assert "Invalid record ID" in dh_props["error"]

        runtime = app.state.web_runtime
        assert isinstance(runtime, WebRuntime)
        vite_plugin = app.plugins.get(VitePlugin)
        assert vite_plugin.get_static_server_config().placement == StaticPlacement.NATIVE

        get_records_calls = 0
        orig_get_records = runtime.searcher.excel.get_records

        def _counting_get_records(
            filename: str,
            *,
            channel: Channel = "REL",
            locale: Locale = "CHS",
            secondary_locale: Locale | None = None,
            query: str | None = None,
            scope: ExcelSearchScope = "text",
            around_line: int | None = None,
            record_id: str | None = None,
            page: int = 1,
            limit: int = 25,
            max_raw_matches: int = 500,
        ) -> ExcelRecordsResponse:
            nonlocal get_records_calls
            get_records_calls += 1
            return orig_get_records(
                filename,
                channel=channel,
                locale=locale,
                secondary_locale=secondary_locale,
                query=query,
                scope=scope,
                around_line=around_line,
                record_id=record_id,
                page=page,
                limit=limit,
                max_raw_matches=max_raw_matches,
            )

        monkeypatch.setattr(runtime.searcher.excel, "get_records", _counting_get_records)
        missing_with_rec = await client.get(
            "/excel/NoSuchExcelConfigData",
            params={"record": "42"},
            headers=inertia,
        )
        assert missing_with_rec.status_code == 404
        assert get_records_calls == 1
        monkeypatch.undo()

        tantivy_calls = 0
        orig_find_keys = runtime.searcher.text.find_excel_matching_keys

        def _counting_find_keys(
            filename: str,
            query_text: str,
            *,
            channel: Channel = "REL",
            locale: Locale = "CHS",
            secondary_locale: Locale | None = None,
            max_docs: int = 1_000,
        ) -> tuple[dict[str, float], bool]:
            nonlocal tantivy_calls
            tantivy_calls += 1
            return orig_find_keys(
                filename,
                query_text,
                channel=channel,
                locale=locale,
                secondary_locale=secondary_locale,
                max_docs=max_docs,
            )

        monkeypatch.setattr(runtime.searcher.text, "find_excel_matching_keys", _counting_find_keys)
        missing_with_q = await client.get(
            "/excel/NoSuchExcelConfigData",
            params={"q": "traveler"},
            headers=inertia,
        )
        assert missing_with_q.status_code == 404
        assert tantivy_calls == 0
        monkeypatch.undo()

        counterpart_diff_name = "CounterpartDiffOnlyExcelConfigData"

        def _fake_get_file(
            filename: str,
            *,
            channel: Channel = "REL",
            locale: Locale = "CHS",
            start_line: int = 1,
            limit: int | msgspec.UnsetType = msgspec.UNSET,
            around_line: int | None = None,
            secondary_locale: Locale | None = None,
            align_records: bool = False,
            record_id: str | None = None,
        ) -> ExcelFileResponse:
            del start_line, limit, around_line, secondary_locale, align_records, record_id
            if filename == counterpart_diff_name and channel == "REL":
                diff_counts = (
                    ExcelDiffCounts(
                        change_kind="modified",
                        added_records=1,
                        removed_records=0,
                        modified_records=2,
                    )
                    if locale == "EN"
                    else None
                )
                return ExcelFileResponse(
                    filename=counterpart_diff_name,
                    channel="REL",
                    locale=locale,
                    total_lines=10,
                    start_line=1,
                    end_line=0,
                    is_windowed=False,
                    hash_count=1,
                    record_count=1,
                    byte_size=64,
                    content="",
                    diff=diff_counts,
                )
            raise KeyError(f"Excel file not found: {filename!r} (channel={channel})")

        monkeypatch.setattr(runtime.searcher.excel, "get_file", _fake_get_file)
        counterpart_404 = await client.get(
            f"/excel/{counterpart_diff_name}/diff",
            params={"channel": "BETA", "locale": "CHS"},
            headers=inertia,
        )
        assert counterpart_404.status_code == 404
        assert counterpart_404.json()["props"]["other_channel_match"] == {
            "channel": "REL",
            "version": beta_manifest.latest_rel,
            "url": f"/excel/{counterpart_diff_name}/diff?locale=EN",
            "is_diff": True,
        }
        monkeypatch.undo()

        for route in (
            "/",
            "/text",
            "/changelog",
            "/changelog/text",
            "/changelog/excel",
            "/changelog/dialogue",
            "/excel",
            f"/excel/{sample_file}",
            f"/excel/{sample_file}/diff",
            "/dialogue",
            "/dialogue/chapters/1",
            "/dialogue/activities/1",
            "/dialogue/tags/tag",
            "/dialogue/collections/quest:1",
            "/dialogue/conversations/talk:1",
        ):
            bad_ch = await client.get(route, params={"channel": "bogus"}, headers=inertia)
            assert bad_ch.status_code == 404, route
            assert bad_ch.headers.get("x-inertia") == "true", route
            assert bad_ch.headers.get("cache-control") == "no-store", route
            assert bad_ch.headers.get("x-robots-tag") == "noindex, nofollow", route
            bad_body = bad_ch.json()
            assert bad_body["component"] == "NotFound", route
            assert bad_body["props"]["reason"] == "channel", route
            assert bad_body["props"]["requested_channel"] == "bogus", route

        rel_only_file = next((f["filename"] for f in excel_files if not f["in_beta"]), None)
        if rel_only_file is not None:
            beta_file_404 = await client.get(
                f"/excel/{rel_only_file}",
                params={"channel": "BETA", "locale": "EN"},
                headers=inertia,
            )
            assert beta_file_404.status_code == 404
            bf_props = beta_file_404.json()["props"]
            assert bf_props["reason"] == "excel_file"
            assert bf_props["locale"] == "EN"
            assert bf_props["other_channel_match"] == {
                "channel": "REL",
                "version": beta_manifest.latest_rel,
                "url": f"/excel/{rel_only_file}?locale=EN",
                "is_diff": False,
            }

    rel_bundle_dir, _ = compiled_bundle_rel_only
    rel_app = _build_test_app(rel_bundle_dir, tmp_path / "rel_only")
    async with AsyncTestClient(app=rel_app) as rel_client:
        rel_files = (await rel_client.get("/excel", headers=inertia)).json()["props"]["data"][
            "files"
        ]
        rel_sample = rel_files[0]["filename"]

        for route, channel_key in (
            ("/", ("channel",)),
            ("/text", ("state", "channel")),
            ("/changelog", ("state", "channel")),
            ("/changelog/excel", ("excel_state", "channel")),
            ("/changelog/dialogue", ("dialogue_state", "channel")),
            ("/excel", ("state", "channel")),
            (f"/excel/{rel_sample}", ("state", "channel")),
            (f"/excel/{rel_sample}/diff", ("state", "channel")),
            ("/dialogue", ("state", "channel")),
        ):
            resp = await rel_client.get(route, params={"channel": "BETA"}, headers=inertia)
            assert resp.status_code == 200, route
            props = resp.json()["props"]
            val: object = props
            for part in channel_key:
                assert isinstance(val, dict)
                val = val[part]
            assert val == "REL", route
            if "error" in props:
                assert props["error"] is None, route

        monkeypatch.setattr(rel_app.state.web_runtime, "favicon_ico", None)
        missing_favicon = await rel_client.get("/favicon.ico")
        assert missing_favicon.status_code == 404
        assert missing_favicon.headers.get("cache-control") == "no-store"
        assert "text/plain" in missing_favicon.headers["content-type"]
        assert missing_favicon.text == "404 Not Found"
