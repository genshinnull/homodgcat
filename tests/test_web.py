from __future__ import annotations

import functools
import json
import logging
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import override

import anyio
import msgspec
import pytest
from click.testing import CliRunner
from litestar import Litestar, get
from litestar.testing import AsyncTestClient
from litestar_vite import StaticPlacement, VitePlugin

from homodgcat import query as hq
from homodgcat.bundle.manifest import compute_file_sha256, read_sqlite_stats
from homodgcat.bundle.models import MANIFEST_FILENAME, SQLITE_FILENAME, Manifest
from homodgcat.cli import main as cli_group
from homodgcat.config.loader import load_manifest_pin
from homodgcat.core.tokenize import MAX_SEARCH_QUERY_CHARS
from homodgcat.core.types import Channel, Locale
from homodgcat.web import app, cache, codec, models, runner, settings, state, typegen
from homodgcat.web.logging import JsonLogFormatter, build_logging_config

from . import _web_helpers as wh
from ._fixtures import assert_raises

_REPO, _ROB, _NO_SUCH = wh.WEB_ROOT.parent, "noindex, nofollow", "NoSuchExcelConfigData"
_ONCE, _I9 = {"bundle", "supported_locales", "versions"}, "9" * 20
_GI, _N4, _IH = wh.get_inertia, wh.assert_inertia_404, wh.INERTIA_HEADERS
_CC, _XR, _CT = "cache-control", "x-robots-tag", "content-type"
_CE, _AE = "content-encoding", "Accept-Encoding"


def _count_calls[**P, T](fn: Callable[P, T], log: list[int]) -> Callable[P, T]:
    @functools.wraps(fn)
    def _wrapped(*args: P.args, **kwargs: P.kwargs) -> T:
        log.append(1)
        return fn(*args, **kwargs)

    return _wrapped


def _pm(spec: str) -> dict[str, str]:
    return dict(item.split("=", 1) for item in spec.split())


def _h(resp: wh.ResponseLike, *keys: str) -> tuple[str | None, ...]:
    return tuple(resp.headers.get(k) for k in keys)


@pytest.mark.anyio
async def test_health_home_shell_dev_custom_assets_and_readonly_prod(
    compiled_bundle_rel_beta: tuple[Path, Manifest],
    compiled_bundle_rel_only: tuple[Path, Manifest],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bdir, mf = compiled_bundle_rel_beta
    lr, rdir = mf.latest_rel, compiled_bundle_rel_only[0]
    wapp = wh.build_test_app(bdir, tmp_path / "main", cache_max_entries=16)
    async with AsyncTestClient(app=wapp) as c:
        hp = (hr := await c.get("/health")).json()
        assert (hr.status_code, *_h(hr, _CC)) == (200, "no-store")
        assert (hp["status"], len(hp["bundle_short_sha"]), hp["cache_size"]) == ("ok", 8, 0)
        assert (hp["latest_rel"], hp["latest_beta"]) == (lr, mf.latest_beta)
        for hidden in ("/schema", "/schema/openapi.json"):
            assert (await c.get(hidden)).status_code == 404
        body = (await _GI(c, "/", component="Home")).json()
        pr, bun = body["props"], body["props"]["bundle"]
        assert body["url"] == "/" and mf.effective_latest.beta is not None
        assert (bun["latest_rel"], bun["latest_beta"]) == (lr, mf.latest_beta)
        assert (bun["has_beta"], bun["dev_mode"], pr["channel"]) == (True, False, "REL")
        assert pr["supported_locales"] == ["CHS", "EN"] and "supported_channels" not in pr
        er, eb, el = mf.effective_latest.rel, mf.effective_latest.beta, bun["effective_latest"]
        assert (el["rel"]["subtitle"], el["rel"]["dialogue"]) == (er.subtitle, er.dialogue)
        assert el["beta"] == msgspec.structs.asdict(eb)
        st_, ps = pr["archive_stats"], pr["patch_summary"]
        assert [v["seq_idx"] for v in pr["versions"]] == list(range(len(pr["versions"])))
        assert "dialogue_lines" not in st_ and st_["version_count"] >= 1
        assert st_["distinct_texts"] >= 1 and (ps["channel"], ps["to_version"]) == ("REL", lr)
        assert "excel_removed_chs" not in ps and "excel_removed_en" not in ps
        assert ps["excel_added_chs"] >= 0 and ps["excel_modified_chs"] >= 0
        bps = (bp := (await _GI(c, "/?channel=BETA")).json()["props"])["patch_summary"]
        assert (bp["channel"], bps["channel"]) == ("BETA", "BETA")
        assert (bps["to_version"], bps["dialogue_collections"]) == (mf.latest_beta, None)
        h_resp = await c.get("/")
        assert h_resp.status_code == 200 and "text/html" in h_resp.headers[_CT]
        desc, a_js = "Genshin Impact in-game text archive", "/static/assets/main-test1234"
        s1 = f'<meta name="color-scheme" content="light dark"|<title>HomoDGCat — REL {lr}'
        s2 = f'<meta name="description" content="{desc}"|property="og:title"'
        s3 = f'property="og:description" content="{desc}"|{a_js}.js|{a_js}.css'
        s4 = '<script type="application/json" id="app_page" data-page="app">'
        assert all(t in h_resp.text for t in f"{s1}|{s2}|{s3}|{s4}".split("|"))
        ar = await c.get(f"{a_js}.js")
        assert ar.status_code == 200 and "immutable" in ar.headers[_CC]
        ico = b"\x00\x00\x01\x00ico-stub"
        wk_cc = "public, max-age=604800, stale-while-revalidate=86400"
        for fp, raw in (
            ("/static/favicon.ico", ico),
            ("/static/favicon.png", b"\x89PNG\r\n\x1a\npng-stub"),
            ("/static/apple-touch-icon.png", b"\x89PNG\r\n\x1a\napple-stub"),
        ):
            fr = await c.get(fp)
            assert fr.status_code == 200 and fr.content == raw and f'href="{fp}"' in h_resp.text
            assert fr.headers[_CC] == wk_cc
        rf = await c.get("/favicon.ico")
        assert (rf.status_code, rf.content, rf.headers[_CC]) == (200, ico, wk_cc)
        assert rf.headers[_CT].startswith("image/x-icon")
        assert "viewport-fit=cover" in h_resp.text
        assert (await c.get("/static/manifest.json")).status_code == 404
        assert wapp.template_engine is not None
        tpl = "{{ default_site_title() }}|{{ default_site_description() }}"
        assert wapp.template_engine.render_string(tpl, {}) == f"HomoDGCat|{desc}"
    monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    monkeypatch.delenv("VITE_PORT", raising=False)
    dev_app = wh.build_test_app(bdir, tmp_path / "dev", dev_mode=True, debug=True)
    (tmp_path / "dev/web/src").mkdir()
    gen = tmp_path / "dev/web/src/generated/types.ts"
    assert not gen.exists()
    async with AsyncTestClient(app=dev_app) as dc:
        assert gen.is_file() and (await dc.get("/health")).status_code == 200
        assert (await _GI(dc, "/")).json()["props"]["bundle"]["dev_mode"] is True
        dh = await dc.get("/")
        assert dh.status_code == 200 and "text/html" in dh.headers[_CT]
        assert "/@vite/client" in dh.text and '"dev_mode":true' in dh.text
    cdn_app = wh.build_test_app(rdir, tmp_path / "cdn", asset_url="/cdn-assets/")
    async with AsyncTestClient(app=cdn_app) as cc:
        ch, nf = await cc.get("/"), await cc.get("/missing-page")
        assert (ch.status_code, nf.status_code, *_h(nf, _CC)) == (200, 404, "public, max-age=300")
        for fn_ in ("favicon.ico", "favicon.png", "apple-touch-icon.png"):
            assert f'href="/cdn-assets/{fn_}"' in ch.text and f'href="/cdn-assets/{fn_}"' in nf.text
        assert "<title>404 — HomoDGCat</title>" in nf.text and '"component":"NotFound"' in nf.text
        assert "404 — Page not found" in nf.text
        for sp in ("/cdn-assets/missing.js", "/cdn-assets"):
            sr = await cc.get(sp)
            assert (sr.status_code, *_h(sr, _CC)) == (404, "no-store")
            assert "text/plain" in sr.headers.get(_CT, "") and "NotFound" not in sr.text
        cr, cf = await cc.get("/robots.txt"), await cc.get("/cdn-assets/favicon.png")
        assert cr.status_code == 200 and "Allow: /$\nAllow: /cdn-assets/\nDisallow: /\n" in cr.text
        assert cf.status_code == 200 and _XR not in cf.headers
        assert cf.headers[_CC] == "public, max-age=604800, stale-while-revalidate=86400"
    rw, ra = wh.make_stub_web_env(tmp_path / "prod_ro")
    ev1 = f"HOMODGCAT_BUNDLE={rdir} HOMODGCAT_WEB_ROOT={rw} HOMODGCAT_ASSETS_DIR={ra}"
    for k, v in _pm(f"{ev1} HOMODGCAT_DEV_MODE=0 HOMODGCAT_LOG_JSON=0").items():
        monkeypatch.setenv(k, v)
    rw.chmod(0o555)
    try:
        async with AsyncTestClient(app=app.create_app(settings.load_web_settings())) as rc:
            assert (await rc.get("/health")).status_code == 200
            assert not (rw / ".litestar.json").exists()
    finally:
        rw.chmod(0o755)


@pytest.mark.anyio
async def test_query_cache_lru_singleflight_concurrency_and_cancellation() -> None:
    qc_cls, ev, rs = cache.QueryCache, threading.Event, anyio.to_thread.run_sync
    qc, seen = qc_cls(max_entries=2), list[str]()
    for k in ("a", "a", "b", "a", "c"):
        assert await qc.run_cached(k, lambda v=k: seen.append(v) or f"loaded:{v}") == f"loaded:{k}"
    st = qc.stats()
    assert seen == ["a", "b", "c"] and (st.hits, st.misses, st.size) == (2, 3, 2)
    assert await qc.run_cached("b", lambda: seen.append("b2") or "loaded:b2") == "loaded:b2"
    zero = qc_cls(max_entries=0)
    assert await zero.run_cached("k", lambda: 1) == 1 and await zero.run_cached("k", lambda: 2) == 2
    assert (zero.stats().size, zero.stats().misses) == (0, 2)
    assert_raises(ValueError, qc_cls, max_entries=-1, match="non-negative")
    assert_raises(ValueError, qc_cls, max_entries=4, max_concurrency=0, match="max_concurrency")
    sf = qc_cls(max_entries=8, max_concurrency=2)

    async def _coalesce(cached: bool, key: str, lbl: str) -> tuple[list[str], int]:
        st_, rel, n, out = ev(), ev(), [0], list[str]()
        fn = sf.run_cached if cached else sf.run_uncached

        def _work() -> str:
            n[0] += 1
            st_.set()
            rel.wait(timeout=2.0)
            return lbl if cached else f"{lbl}-{n[0]}"

        async def _w() -> None:
            out.append(await fn(key, _work))

        async with anyio.create_task_group() as tg:
            for _ in range(3):
                tg.start_soon(_w)
            await rs(st_.wait, 2.0)
            await anyio.sleep(0.02)
            rel.set()
        return out, n[0]

    r_c, n_c = await _coalesce(True, "same", "shared-value")
    assert r_c == ["shared-value"] * 3 and n_c == 1 and sf.stats().coalesced >= 1
    fail_n, active, peak, done, guard = [0], [0], [0], list[int](), threading.Lock()

    def _flaky() -> str:
        fail_n[0] += 1
        if fail_n[0] == 1:
            raise RuntimeError("transient")
        return "recovered"

    with pytest.raises(RuntimeError, match="transient"):
        await sf.run_cached("retry-key", _flaky)
    assert await sf.run_cached("retry-key", _flaky) == "recovered" and fail_n[0] == 2

    def _bounded(i: int) -> int:
        with guard:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        time.sleep(0.02)
        with guard:
            active[0] -= 1
            done.append(i)
        return i

    async with anyio.create_task_group() as tg:
        for i in range(6):
            tg.start_soon(sf.run_cached, f"k-{i}", lambda j=i: _bounded(j))
    assert peak[0] <= 2 and sorted(done) == list(range(6))
    cs, cr, hc, fout, sc = ev(), ev(), [0], list[str](), anyio.CancelScope()

    def _cancellable() -> str:
        hc[0] += 1
        if hc[0] > 1:
            return "second"
        cs.set()
        cr.wait(timeout=2.0)
        return "first"

    async def _cf(leader: bool) -> None:
        if leader:
            with sc:
                await sf.run_cached("cancel-key", _cancellable)
        else:
            await rs(cs.wait, 2.0)
            fout.append(await sf.run_cached("cancel-key", _cancellable))

    async with anyio.create_task_group() as outer:
        outer.start_soon(_cf, True)
        outer.start_soon(_cf, False)
        await rs(cs.wait, 2.0)
        await anyio.sleep(0.02)
        sc.cancel()
        cr.set()
    assert fout in (["first"], ["second"]) and hc[0] >= 1
    sb, cb = sf.stats().size, sf.stats().coalesced
    r_u, n_u = await _coalesce(False, "uncached-key", "uncached")
    assert r_u == ["uncached-1"] * 3 and n_u == 1
    assert sf.stats().size == sb and sf.stats().coalesced >= cb + 2
    assert await sf.run_uncached("uncached-key", lambda: "uncached-2") == "uncached-2"
    assert sf.stats().size == sb


def test_logging_settings_manifest_pin_and_runner_builders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fmt, ap = JsonLogFormatter(), runner.APP_IMPORT_PATH
    rec = logging.LogRecord("homodgcat.web", logging.INFO, "app.py", 1, "ready %s", ("ok",), None)
    p = json.loads(fmt.format(rec))
    assert (p["level"], p["logger"], p["message"]) == ("INFO", "homodgcat.web", "ready ok")
    assert "ts" in p and "exception" not in p
    try:
        raise RuntimeError("boom")
    except RuntimeError:
        rec.exc_info = sys.exc_info()
    assert "RuntimeError: boom" in json.loads(fmt.format(rec))["exception"]
    for lvl, js in (("ERROR", True), ("DEBUG", False)):
        cfg = build_logging_config(level=lvl, json_logs=js)
        assert (cfg.root["level"], cfg.loggers["litestar"]["level"]) == (lvl, lvl)
        assert cfg.disable_stack_trace == set(range(400, 500))
        assert ValueError not in cfg.disable_stack_trace
    c_pin = _pm("HOMODGCAT_DEV_MODE=1 HOMODGCAT_ALLOW_UNPINNED=1 HOMODGCAT_REQUIRE_PIN=1")
    e_s1 = "HOMODGCAT_DEV_MODE=maybe HOMODGCAT_CACHE_MAX_ENTRIES=abc HOMODGCAT_CACHE_MAX_ENTRIES=-5"
    e_s2 = "HOMODGCAT_MAX_CONCURRENCY=0 VITE_PORT=0"
    b1 = [({k: v}, k) for k, v in (x.split("=") for x in f"{e_s1} {e_s2}".split())]
    b2 = [({"VITE_PORT": "70000"}, "<= 65535"), ({"ASSET_URL": ""}, "Invalid ASSET_URL")]
    b3 = [({"ASSET_URL": "static/"}, "Invalid ASSET_URL"), (c_pin, "Cannot combine allow_unpinned")]
    for env_map, pat in (*b1, *b2, *b3):
        with monkeypatch.context() as mp:
            for k, v in env_map.items():
                mp.setenv(k, v)
            assert_raises(ValueError, settings.load_web_settings, match=pat)
    cb = tmp_path / "custom-bundle"
    with monkeypatch.context() as mp:
        for k, v in _pm(f"HOMODGCAT_BUNDLE={cb} HOMODGCAT_DEV_MODE=0 VITE_DEV_MODE=bogus").items():
            mp.setenv(k, v)
        dels = "HOMODGCAT_REQUIRE_PIN HOMODGCAT_MANIFEST_SHA256 HOMODGCAT_CACHE_MAX_ENTRIES"
        for k in dels.split():
            mp.delenv(k, raising=False)
        s0 = settings.load_web_settings()
        assert (s0.bundle_dir, s0.dev_mode, s0.vite_set_environment) == (cb.resolve(), False, False)
        assert (s0.manifest_sha256, s0.cache_max_entries) == (None, 512)
        mp.setenv("HOMODGCAT_REQUIRE_PIN", "1")
        pin_exp = load_manifest_pin(_REPO / "config/manifest.sha256")
        assert settings.load_web_settings().manifest_sha256 == pin_exp
    pin_sha, ov_sha, rmp = "1" * 64, "2" * 64, settings.resolve_manifest_pin
    (tmp_path / "config").mkdir()
    (tmp_path / "config/manifest.sha256").write_text(f"{pin_sha}\n", encoding="utf-8")
    p_c = ((None, True, False, pin_sha), (None, False, False, None), (None, False, True, None))
    for sh, rq, al, w in (*p_c, (ov_sha.upper(), True, False, ov_sha)):
        assert rmp(tmp_path, explicit_sha256=sh, require_pin=rq, allow_unpinned=al) == w
    for sh, rq in ((ov_sha, False), (None, True)):
        kw = {"explicit_sha256": sh, "require_pin": rq, "allow_unpinned": True}
        assert_raises(ValueError, rmp, tmp_path, match="allow_unpinned", **kw)
    prod = runner.ServeOptions(bundle_dir=tmp_path)
    pe = runner.build_serve_env(prod)
    p_kv = "DEV_MODE=0 DEBUG=0 VITE_SET_ENVIRONMENT=0 REQUIRE_PIN=0 ALLOW_UNPINNED=0"
    assert (pe["LITESTAR_APP"], pe["HOMODGCAT_BUNDLE"]) == (ap, str(tmp_path.resolve()))
    assert all(pe[f"HOMODGCAT_{k}"] == v for k, v in _pm(p_kv).items())
    assert (pe["HOMODGCAT_VERIFY_CHECKSUMS"], pe["HOMODGCAT_MANIFEST_SHA256"]) == ("0", None)
    assert (pe["VITE_ENABLED"], pe["VITE_PROXY_MODE"]) == (None, None)
    p_s = f"--app {ap} run --host 127.0.0.1 --port 8000 --workers 1 --static-path-expires 31536000"
    assert runner.build_litestar_run_args(prod) == p_s.split()
    d_a = {"bundle_dir": tmp_path, "host": "0.0.0.0", "port": 9000, "vite_port": 5179}
    d_b = {"reload": True, "manifest_sha256": "a" * 64, "verify_checksums": True}
    dev = msgspec.convert(d_a | d_b | {"log_level": "DEBUG", "log_json": True}, runner.DevOptions)
    de = runner.build_dev_env(dev)
    d_kv1 = "DEV_MODE=1 DEBUG=1 VITE_SET_ENVIRONMENT=1 REQUIRE_PIN=0 VERIFY_CHECKSUMS=1"
    d_kv2 = "SKIP_TYPEGEN=1 LOG_LEVEL=DEBUG LOG_JSON=1"
    assert all(de[f"HOMODGCAT_{k}"] == v for k, v in _pm(f"{d_kv1} {d_kv2}").items())
    assert (de["HOMODGCAT_MANIFEST_SHA256"], de["VITE_PORT"]) == ("a" * 64, "5179")
    assert (de["VITE_ENABLED"], de["VITE_PROXY_MODE"]) == (None, None)
    assert runner.build_dev_env(runner.DevOptions(bundle_dir=tmp_path))["VITE_PORT"] is None
    rpaths = runner.default_dev_reload_paths(_REPO)
    assert rpaths == ((_REPO / "src/homodgcat").resolve(), (_REPO / "web/templates").resolve())
    d_s1 = f"--app {ap} run --host 0.0.0.0 --port 9000 --workers 1 --static-path-expires 0"
    d_s2 = f"--debug --reload --reload-paths {rpaths[0]} --reload-paths {rpaths[1]}"
    assert runner.build_litestar_dev_args(dev, reload_paths=rpaths) == f"{d_s1} {d_s2}".split()
    nr = runner.DevOptions(bundle_dir=tmp_path, reload=False)
    assert "--reload" not in runner.build_litestar_dev_args(nr, reload_paths=rpaths)
    wr, dist_p = wh.WEB_ROOT, wh.WEB_ROOT / "dist"
    bo = runner.WebBuildOptions(asset_url="/assets/", verbose=True)
    be = runner.build_web_build_env(bo, web_root=wr, bundle_output_dir=dist_p)
    b_kv = _pm("DEV_MODE=0 VITE_SET_ENVIRONMENT=1 SKIP_TYPEGEN=1")
    assert all(be[f"HOMODGCAT_{k}"] == v for k, v in b_kv.items()) and be["ASSET_URL"] == "/assets/"
    b_s = f"--app {ap} assets build --verbose"
    assert runner.build_litestar_assets_build_args(bo) == b_s.split()
    e_fn = settings.ensure_built_frontend_assets
    assert_raises(FileNotFoundError, e_fn, tmp_path / "missing_dist", match="homodgcat build web")
    (dok := tmp_path / "built_dist").mkdir()
    (dok / "manifest.json").write_text("{}", encoding="utf-8")
    assert e_fn(dok) == dok / "manifest.json"
    ro_s = settings.WebSettings(bundle_dir=tmp_path, web_root=wr, bundle_output_dir=dist_p)
    bvc = app.build_vite_config
    assert not ro_s.vite_set_environment and not bvc(ro_s).set_environment
    monkeypatch.setenv("VITE_ENABLED", "0")
    monkeypatch.setenv("VITE_PROXY_MODE", "proxy")
    pv, dv = bvc(ro_s), bvc(msgspec.structs.replace(ro_s, dev_mode=True))
    assert (pv.enabled, pv.proxy_mode, dv.enabled, dv.proxy_mode) == (True, None, True, "vite")


def test_cli_typegen_and_runner_cleanup(
    compiled_bundle_rel_only: tuple[Path, Manifest], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bdir, sb = compiled_bundle_rel_only[0], str(compiled_bundle_rel_only[0])
    bsha, cm = compute_file_sha256(bdir / MANIFEST_FILENAME), sys.modules["homodgcat.cli.main"]
    cs, cd = list[runner.ServeOptions](), list[runner.DevOptions]()
    cb, inv = list[runner.WebBuildOptions](), CliRunner().invoke
    monkeypatch.setattr(cm, "run_web_server", cs.append)
    monkeypatch.setattr(cm, "run_dev_server", cd.append)

    def _fake_build(opts: runner.WebBuildOptions) -> runner.WebBuildResult:
        cb.append(opts)
        w = tmp_path / "web"
        d1 = {"assets_dir": str(w / "dist"), "manifest_path": str(w / "dist/manifest.json")}
        d2 = {"types_path": str(w / "src/generated/types.ts"), "types_updated": True}
        d3 = {"installed_deps": False, "entry_count": 1, "asset_count": 4, "total_size_bytes": 4096}
        return msgspec.convert(d1 | d2 | d3, runner.WebBuildResult)

    monkeypatch.setattr(cm, "run_web_build", _fake_build)
    r1 = inv(cli_group, ["serve", sb, "--port", "8081", "--workers", "2", "--verify-checksums"])
    so_d = {"bundle_dir": bdir.resolve(), "port": 8081, "workers": 2, "verify_checksums": True}
    assert r1.exit_code == 0 and cs[-1] == msgspec.convert(so_d, runner.ServeOptions)
    for arg, et in ((f"{sb} --pin", "ValueError"), (f"{tmp_path}/missing", "FileNotFoundError")):
        er = inv(cli_group, ["serve", *arg.split(), "--json"])
        ep_ = json.loads(er.stdout)
        assert er.exit_code == 1 and (ep_["ok"], ep_["error_type"]) == (False, et)
    e_ov = {"HOMODGCAT_REQUIRE_PIN": "1", "HOMODGCAT_VERIFY_CHECKSUMS": "1"}
    for args, env, exp in (
        (["serve", sb, "--manifest-sha256", bsha], None, (bsha, False, False)),
        (["serve", sb, "--pin"], {"HOMODGCAT_MANIFEST_SHA256": bsha}, (bsha, True, False)),
        (["serve", sb, "--manifest-sha256", bsha], e_ov, (bsha, True, True)),
    ):
        assert inv(cli_group, args, env=env).exit_code == 0
        assert (cs[-1].manifest_sha256, cs[-1].require_pin, cs[-1].verify_checksums) == exp
    assert inv(cli_group, ["serve", sb, "--pin", "--manifest-sha256", bsha]).exit_code == 2
    dv_e = inv(cli_group, ["dev", sb, "--no-reload"], env={"HOMODGCAT_VERIFY_CHECKSUMS": "1"})
    assert dv_e.exit_code == 0 and cd[-1].verify_checksums
    d_cmd = f"dev {sb} --port 8082 --vite-port 5180 --no-reload --verify-checksums"
    do_d = {"bundle_dir": bdir.resolve(), "port": 8082, "vite_port": 5180, "reload": False}
    assert inv(cli_group, d_cmd.split()).exit_code == 0
    assert cd[-1] == msgspec.convert(do_d | {"verify_checksums": True}, runner.DevOptions)
    wb = inv(cli_group, ["build", "web", "--asset-url", "/cdn/", "--json"])
    wp = json.loads(wb.stdout)
    assert wb.exit_code == 0 and (wp["ok"], wp["types_updated"]) == (True, True)
    assert (cb[-1].asset_url, cb[-1].capture_output) == ("/cdn/", True)
    assert typegen.default_types_output_path(_REPO) == _REPO / "web/src/generated/types.ts"
    cw = tmp_path / "custom_web"
    with monkeypatch.context() as mp:
        mp.setenv("HOMODGCAT_WEB_ROOT", str(cw))
        assert typegen.default_types_output_path() == cw.resolve() / "src/generated/types.ts"
    tgt, tt = tmp_path / "generated/types.ts", models.WEB_EXPORTED_TYPES
    all_ts = typegen.render_typescript_types(tt)
    assert typegen.sync_typescript_types(tgt, tt) == (tgt, True)
    mt1 = tgt.stat().st_mtime_ns
    assert tgt.read_text(encoding="utf-8") == all_ts
    assert typegen.sync_typescript_types(tgt, tt) == (tgt, False) and tgt.stat().st_mtime_ns == mt1
    v_t = ("export interface VoiceConfigView {", "voice_config?: VoiceConfigView | null;")
    assert all(t in all_ts for t in (*v_t, "voice_audio?: Record<string, Record<string, string>>;"))
    sw = tmp_path / "skip_web"
    senv = os.environ | {"HOMODGCAT_WEB_ROOT": str(sw), "HOMODGCAT_SKIP_TYPEGEN": "1"}
    cmd = [sys.executable, "-m", "homodgcat.web.typegen"]
    sp = subprocess.run(cmd, env=senv, capture_output=True, check=False)
    assert sp.returncode == 0 and not (sw / "src/generated/types.ts").exists()
    ts = typegen.render_typescript_types((hq.ExactQuery, hq.AddedChange))
    ts1 = 'export interface ExactQuery {|mode: "exact";|expr: ExactTerm | ExactAnd | ExactOr;'
    ts2 = "case_sensitive?: boolean;|clauses: (ExactTerm | ExactAnd | ExactOr)[];"
    ts3 = "exclude?: (ExactTerm | ExactAnd | ExactOr)[];"
    assert all(tok in ts for tok in f"{ts1}|{ts2}|{ts3}".split("|"))
    assert 'export interface AddedChange {\n  kind: "added";\n}' in ts

    class EmptyStrict(msgspec.Struct, frozen=True, kw_only=True, forbid_unknown_fields=True):
        pass

    es_ts = typegen.render_typescript_types((EmptyStrict,))
    assert "export type EmptyStrict = Record<string, never>;" in es_ts
    wr, ad = wh.make_stub_web_env(tmp_path / "runner_ws")
    (wr / "src").mkdir()
    (wr / "node_modules").mkdir()
    ic, ia, bc, sh = (
        list[bool](),
        list[list[str]](),
        list[tuple[list[str], bool]](),
        list[bool](),
    )

    def _fake_run(
        args: list[str], *, capture_output: bool = False, **_: object
    ) -> subprocess.CompletedProcess[str]:
        if args[0] == "/fake/pnpm":
            ic.append(capture_output)
            ia.append(args)
            (wr / "node_modules/.modules.yaml").write_text("ok: true\n", encoding="utf-8")
            lf = wr / "pnpm-lock.yaml"
            if lf.is_file():
                raw = lf.read_text(encoding="utf-8")
                body = raw.rsplit("\n---\n", 1)[-1].lstrip("\n")
                pdir = wr / "node_modules/.pnpm"
                pdir.mkdir(parents=True, exist_ok=True)
                (pdir / "lock.yaml").write_text(body, encoding="utf-8")
        else:
            bc.append((args, capture_output))
            (wr / ".litestar.json").write_text('{"assetUrl":"/static/"}', encoding="utf-8")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(runner, "ensure_pnpm_available", lambda: "/fake/pnpm")
    monkeypatch.setattr(subprocess, "run", _fake_run)
    assert runner.ensure_web_dependencies(wr, capture_output=True) is True and ic == [True]
    assert ia[-1] == ["/fake/pnpm", "install"]
    assert runner.ensure_web_dependencies(wr, capture_output=True) is False
    lock_v1 = "---\nlockfileVersion: '9.0'\nimporters: {}\n---\nlockfileVersion: '9.0'\nv: 1\n"
    lock_v2 = "---\nlockfileVersion: '9.0'\nimporters: {}\n---\nlockfileVersion: '9.0'\nv: 2\n"
    (wr / "pnpm-lock.yaml").write_text(lock_v1, encoding="utf-8")
    assert runner.ensure_web_dependencies(wr, capture_output=True) is True
    assert ia[-1] == ["/fake/pnpm", "install", "--frozen-lockfile"]
    assert runner.ensure_web_dependencies(wr, capture_output=True) is False
    (wr / "pnpm-lock.yaml").write_text(lock_v2, encoding="utf-8")
    assert runner.ensure_web_dependencies(wr, capture_output=True) is True
    assert ia[-1] == ["/fake/pnpm", "install", "--frozen-lockfile"]
    assert runner.ensure_web_dependencies(wr, capture_output=True) is False
    (wr / "node_modules/.modules.yaml").unlink()
    opt = runner.WebBuildOptions(web_root=wr, bundle_output_dir=ad, quiet=True)
    assert runner.run_web_build(opt).installed_deps is True and len(ic) == 4 and bc[-1][1]
    assert not (wr / ".litestar.json").exists()
    for hf in ("hot", "hot.hmr"):
        (ad / hf).write_text("http://127.0.0.1:9999", encoding="utf-8")

    def _fake_main(**_: object) -> None:
        sh.append((ad / "hot").exists())
        (ad / "hot").write_text("http://127.0.0.1:5173", encoding="utf-8")
        (wr / ".litestar.json").write_text("{}", encoding="utf-8")

    monkeypatch.setenv("HOMODGCAT_WEB_ROOT", str(wr))
    monkeypatch.setenv("HOMODGCAT_ASSETS_DIR", str(ad))
    monkeypatch.setattr(runner.litestar_group, "main", _fake_main)
    runner.run_dev_server(runner.DevOptions(bundle_dir=bdir, reload=False))
    assert sh == [False] and not (ad / "hot").exists() and not (ad / "hot.hmr").exists()
    assert not (wr / ".litestar.json").exists()


def test_page_codecs_text_dialogue_and_excel() -> None:
    lim, c_, et = hq.QueryLimits(), codec, hq.ExactTerm
    dt, dk, pne = c_.decode_text_search, c_.decode_doc_keys_request, models.PageNotFoundError
    or_e = hq.ExactOr(clauses=[et(text="Alpha"), et(text="Beta")])
    expr = hq.ExactAnd(clauses=[or_e, et(text="Gamma")], exclude=[et(text="Skip")])
    w1 = "mode=exact locale=EN secondary_locale=CHS first_seen_kind=pair first_seen_min=1.0"
    w2 = "first_seen_max=7.2 speaker_name=Paimon collection_id=quest:100 sort=oldest"
    w_a = {"exact": expr, "case_sensitive": True, "scope": "all", "page": 3, "limit": 25}
    w_b = {"text_sources": ["TextMap", "Readable"], "ref_kinds": ["dialogue"]}
    d0 = msgspec.structs.asdict(models.TextSearchQueryState.default())
    want_d = d0 | _pm(f"{w1} {w2}") | w_a | w_b
    t1 = "locale=EN secondary=1 mode=exact cs=1 history=1 sources=TextMap,Readable refs=dialogue"
    t2 = "fs_kind=pair fs_min=1.0 fs_max=7.2 speaker=Paimon collection=quest:100 sort=oldest"
    tp = _pm(f"{t1} {t2} page=3 limit=25") | {"exact": msgspec.json.encode(expr).decode()}
    dec = dt(tp, has_beta=True, limits=lim)
    sr = dec.search_request
    assert dec.error is None and msgspec.structs.asdict(dec.state) == want_d
    assert sr is not None and (sr.offset, sr.limit, sr.scope) == (50, 25, "all")
    assert isinstance(sr.query, hq.ExactQuery) and sr.query.case_sensitive is True
    snap_d = dt(_pm("scope=snapshot as_of=7.1 secondary=1"), has_beta=True, limits=lim)
    assert snap_d.error is None and snap_d.search_request is not None
    assert (snap_d.state.scope, snap_d.state.as_of_version) == ("snapshot", "7.1")
    assert (snap_d.search_request.scope, snap_d.search_request.as_of_version) == ("snapshot", "7.1")
    rem_d = dt(_pm("scope=removed ls_min=0.9 ls_max=7.1"), has_beta=True, limits=lim)
    assert rem_d.error is None and rem_d.search_request is not None
    assert (rem_d.state.scope, rem_d.state.last_seen_min, rem_d.state.last_seen_max) == (
        "removed",
        "0.9",
        "7.1",
    )
    k_sn = dt(_pm("mode=key key=100001 scope=snapshot as_of=0.9"), has_beta=True, limits=lim)
    assert k_sn.error is None and k_sn.key_lookup is not None
    assert (k_sn.key_lookup.scope, k_sn.key_lookup.as_of_version) == ("snapshot", "0.9")
    b_sn = dt(_pm("channel=BETA scope=snapshot as_of=7.2.50"), has_beta=True, limits=lim)
    assert b_sn.error is None and b_sn.search_request is not None
    br = dt({"sort": "relevance"}, has_beta=True, limits=lim)
    cl = dt({}, has_beta=True, limits=hq.QueryLimits(max_search_limit=25))
    assert (br.error, br.state.sort, br.state.limit) == (None, None, 50)
    assert cl.error is None and cl.search_request is not None
    assert (cl.state.limit, cl.search_request.limit) == (25, 25)
    ac = dt({"page": "1000", "limit": "50"}, has_beta=True, limits=lim)
    pf = dt({"page": "1667", "limit": "30"}, has_beta=True, limits=lim)
    ov = dt({"page": "1001", "limit": "50"}, has_beta=True, limits=lim)
    ar, pr_ = ac.search_request, pf.search_request
    assert ac.error is None and pf.error is None and ar is not None and pr_ is not None
    assert (ar.offset, ar.limit, pf.state.limit) == (49_950, 50, 30)
    assert (pr_.offset, pr_.limit) == (49_980, 20)
    assert ov.error is not None and ov.search_request is None and ov.state.page == 1001
    dr = dk(_pm("doc_id=42 locale=CHS secondary=1 limit=10 offset=5"), has_beta=True, limits=lim)
    dc_c = dk(_pm("doc_id=42 offset=400 limit=100"), has_beta=True, limits=lim)
    ub = dk({"doc_id": "42", "offset": "999"}, has_beta=True, limits=hq.QueryLimits.unbounded())
    assert (dr.doc_id, dr.secondary_locale, dr.limit, dr.offset) == (42, "EN", 10, 5)
    assert (dc_c.offset, dc_c.limit, ub.offset) == (400, 100, 999)
    d42 = "doc_id=42"
    dk_sn = dk(_pm(f"{d42} scope=snapshot as_of=7.1"), has_beta=True, limits=lim)
    assert (dk_sn.scope, dk_sn.as_of_version) == ("snapshot", "7.1")
    dk_rm = dk(_pm(f"{d42} scope=removed ls_min=0.9 ls_max=7.1"), has_beta=True, limits=lim)
    assert (dk_rm.scope, dk_rm.last_seen_min, dk_rm.last_seen_max) == ("removed", "0.9", "7.1")
    dk_b = (
        (f"{d42} offset=500", "offset"),
        (f"{d42} offset=450 limit=100", r"offset \+ limit"),
        (f"{d42} scope=bogus", "scope"),
        (f"{d42} scope=snapshot", "as_of"),
        (f"{d42} scope=latest as_of=7.1", "as_of"),
        (f"{d42} scope=removed refs=excel", "Reference filters"),
        (f"{d42} scope=all change=added", "changelog"),
    )
    for s_b, pat in (*dk_b, ("", "doc_id"), (f"{d42} collection={'c' * 300}", "collection")):
        assert_raises(ValueError, dk, _pm(s_b), has_beta=True, limits=lim, match=pat)
    deep = json.dumps({"op": "and", "clauses": [{"op": "or", "clauses": []}] * 40, "exclude": []})
    short, big = msgspec.json.encode(et(text="a")).decode("utf-8"), "{" + " " * 17_000 + "}"
    b1 = "channel=BETA&speaker=Paimon excel=AvatarExcelConfigData&speaker=Paimon"
    b2 = "speaker=Paimon&role_id=1 chapter=1&activity=2 fs_min=7.2&fs_max=1.0 page=0 limit=999"
    b3 = f"chapter={_I9} activity={_I9} mode=key&key=123&sources=TextMap,Readable page={10**40}"
    b3b = (
        "scope=snapshot scope=latest&as_of=7.1 scope=all&as_of=7.1 scope=snapshot&as_of=7.2.50 "
        "scope=snapshot&as_of=bad scope=latest&ls_min=7.1 scope=snapshot&as_of=7.1&ls_min=0.9 "
        "scope=removed&ls_min=7.2&ls_max=7.1 scope=snapshot&as_of=7.1&refs=excel "
        "scope=snapshot&as_of=7.1&speaker=Paimon scope=removed&excel=ItemExcelConfigData "
        "scope=removed&collection=quest:100"
    )
    long_ks, x300 = "q speaker role_id collection excel", "x" * 300
    b4 = f"mode=key&key={x300} " + " ".join(f"{k}={x300}" for k in long_ks.split())
    bad_s = '{"kind":"term","text":"   "}'
    bad_ts = [({"mode": "exact", "exact": x}, False) for x in ("not-json", big, deep)]
    bad_ts += [({"mode": "exact", "exact": short, "cs": "1"}, False), ({"mode": "key"}, True)]
    bad_ts += [({"locale": "BOGUS", "mode": "exact", "exact": bad_s}, False)]
    bad_ts += [(_pm(x.replace("&", " ")), False) for x in f"{b1} {b2} {b3} {b3b} {b4}".split()]
    for bp, cl_m in bad_ts:
        r = dt(bp, has_beta=True, limits=lim, changelog_mode=cl_m)
        assert r.error is not None and r.search_request is None and r.key_lookup is None
        assert r.state.page == 1 and len(r.state.q) <= 256 and len(r.state.key) <= 256
        assert "exact" not in bp or bp.get("cs") == "1" or r.state.exact is None
    fb = dt({"channel": "BETA"}, has_beta=False, limits=lim)
    assert fb.error is None and fb.state.channel == "REL" and fb.search_request is not None
    df1 = "locale=JP secondary=CHS mode=bogus op=xor cs=maybe history=maybe scope=bogus"
    df_p = _pm(f"{df1} fs_kind=bogus sort=bogus sources=bogus refs=bogus")
    df = dt(df_p, has_beta=True, limits=lim)
    ds = df.state
    assert df.error is None and (ds.locale, ds.secondary_locale, ds.mode) == ("CHS", None, "fuzzy")
    assert (ds.operator, ds.case_sensitive, ds.scope, ds.as_of_version) == (
        "and",
        False,
        "latest",
        None,
    )
    assert (ds.first_seen_kind, ds.sort, ds.text_sources, ds.ref_kinds) == ("value", None, [], [])
    cld = dt({"change": "bogus"}, has_beta=True, limits=lim, changelog_mode=True)
    assert cld.error is None and cld.state.changelog == "all"
    assert c_.parse_page_channel("BETA", has_beta=False) == "REL"
    assert c_.parse_page_channel("REL", has_beta=True, has_rel=False) == "BETA"
    pe = assert_raises(pne, c_.parse_page_channel, "bogus", has_beta=True)
    assert isinstance(pe, pne) and (pe.reason, pe.requested_channel) == ("channel", "bogus")
    bg = {"channel": "bogus"}
    for fn in (dt, c_.decode_dialogue_index, c_.decode_dialogue_collection):
        assert_raises(pne, fn, bg, has_beta=True, limits=lim)
    fns = (c_.decode_dialogue_changelog, c_.decode_excel_index, c_.decode_excel_file)
    for fn in (*fns, c_.decode_excel_diff, c_.decode_excel_changelog):
        assert_raises(pne, fn, bg, has_beta=True)
    i0 = c_.decode_dialogue_index({}, limits=lim)
    it = c_.decode_dialogue_index(_pm("tab=tags locale=EN"), limits=lim)
    q_s = "tab=quests locale=EN family=WQ q=aranyaka page=2 limit=25"
    iq = c_.decode_dialogue_index(_pm(q_s), limits=lim)
    assert (i0.tab, i0.locale, i0.page, it.tab, it.locale) == ("chapters", "CHS", 1, "tags", "EN")
    assert (iq.tab, iq.locale, iq.quest_family) == ("quests", "EN", "WQ")
    assert (iq.q, iq.page, iq.limit) == ("aranyaka", 2, 25)
    c_s = "locale=CHS secondary=1 changes=1 speaker=Paimon conv=talk:1:101:0 node=101 radius=10"
    cs_, ce_ = c_.decode_dialogue_collection(_pm(c_s), limits=lim)
    assert ce_ is None and (cs_.secondary_locale, cs_.changes) == ("EN", True)
    assert (cs_.speaker, cs_.conv, cs_.node, cs_.radius) == ("Paimon", "talk:1:101:0", 101, 10)
    cl_s = "locale=EN view=speakers kind=anecdote family=AQ tag=MAINQUEST_TAG_GUIDE"
    dcl = c_.decode_dialogue_changelog(_pm(cl_s))
    assert (dcl.locale, dcl.view, dcl.kind) == ("EN", "speakers", "anecdote")
    assert (dcl.quest_family, dcl.quest_tag) == (None, None)
    t_tag = _pm("locale=CHS kind=quest tag=MAINQUEST_TAG_SNEZ_QUEEN")
    dcl_t = c_.decode_dialogue_changelog(t_tag)
    assert dcl_t.quest_tag == "MAINQUEST_TAG_SNEZ_QUEEN"
    assert "change_kind" not in msgspec.structs.asdict(dcl_t)
    assert c_.decode_dialogue_changelog(t_tag | {"change": "modified"}) == dcl_t
    ei = c_.decode_excel_index(_pm("channel=BETA locale=EN q=Mat"), has_beta=True)
    assert (ei.channel, ei.locale, ei.q) == ("BETA", "EN", "Mat")
    assert c_.decode_excel_index({"channel": "BETA"}, has_beta=False).channel == "REL"
    efn = c_.decode_excel_file
    ef_s = "channel=BETA locale=EN secondary=1 view=json q=ab cs=1 regex=1 line=12 record=#42"
    ef, ef_e = efn(_pm(f"{ef_s} page=2 limit=50"), has_beta=True)
    assert ef_e is None and (ef.channel, ef.locale, ef.secondary_locale) == ("BETA", "EN", "CHS")
    assert (ef.view, ef.q, ef.cs, ef.regex) == ("json", "ab", True, True)
    assert (ef.record, ef.line, ef.page, ef.limit) == ("42", 12, 2, 50)
    ex1 = (({"view": "json", "cs": "bogus"}, "cs", False), ({"view": "bogus"}, "view", "records"))
    ex2 = ({"view": "json", "q": '  ": '}, "q", '  ": ')
    ex3 = ({"view": "records", "q": "  ab  "}, "q", "ab")
    for p_, attr, want in (*ex1, ex2, ex3):
        st_e, err_e = efn(p_, has_beta=True)
        assert err_e is None and getattr(st_e, attr) == want
    lj, lj_e = efn({"view": "json", "q": "x" * (MAX_SEARCH_QUERY_CHARS + 1)}, has_beta=True)
    assert lj_e is not None and lj.q == ""
    ed_s = "locale=CHS secondary=EN kind=modified field=nameTextMapHash q=1001 page=2 limit=25"
    ed, ed_e = c_.decode_excel_diff(_pm(ed_s), has_beta=True)
    rd_, rd_e = c_.decode_excel_diff({"kind": "removed"}, has_beta=True)
    bd_, bd_e = c_.decode_excel_diff({"kind": "bogus"}, has_beta=True)
    ecl = c_.decode_excel_changelog({"channel": "BETA", "locale": "EN"}, has_beta=True)
    assert ed_e is None and (ed.kind, ed.field) == ("modified", "nameTextMapHash")
    assert (ed.secondary_locale, ed.page, ed.limit) == ("EN", 2, 25)
    assert (rd_e, rd_.kind, bd_e, bd_.kind) == (None, "removed", None, None)
    assert (ecl.channel, ecl.locale) == ("BETA", "EN")


@pytest.mark.anyio
async def test_text_dialogue_changelog_internal_once_props_and_robots(
    compiled_bundle_rel_beta: tuple[Path, Manifest], tmp_path: Path
) -> None:
    bdir, mf = compiled_bundle_rel_beta
    sha8 = (pin := compute_file_sha256(bdir / MANIFEST_FILENAME))[:8]
    with hq.BundleSearcher(bdir, manifest_sha256=pin) as s:
        req = codec.decode_text_search({}, has_beta=True, limits=s.limits).search_request
        assert req is not None
        hit = s.text.search(req).hits[0]
        fkey, did = hit.keys[0].text_key, hit.doc_id
        ef = s.excel.list_files(channel="REL", locale="CHS").files
        s_excel, dl = ef[0].filename if ef else None, s.dialogue
        chs, acts = dl.list_chapters(locale="CHS"), dl.list_activities(locale="CHS")
        tags, cols = dl.list_quest_tags(), dl.list_collections(locale="CHS")
        s_chap = chs[0].chapter_id if chs else None
        spks = dl.autocomplete_speakers("派", locale="CHS", limit=5)
        spks = spks or dl.autocomplete_speakers("a", locale="EN", limit=5)
        b_sam = next((c for c in cols if c.kind == "quest"), None)
        bnd = {"quest", "anecdote", "activity_talk"}
        p_sam = next((c for c in cols if c.kind not in bnd), None)
        conv_k: str | None = None
        pool_n: int | None = None
        if b_sam is not None:
            ct = dl.get_collection_content(b_sam.collection_id, locale="CHS")
            if isinstance(ct, hq.QuestCollectionContent):
                convs = [c for sq in ct.subquests for c in sq.conversations]
                convs.extend(ct.unattached_conversations)
            else:
                convs = list(ct.conversations)
            conv_k = convs[0].conversation_key if convs else None
        if p_sam is not None:
            for cv in dl.get_pool_page(p_sam.collection_id, locale="CHS", limit=5).conversations:
                if cv.lines:
                    pool_n, conv_k = cv.lines[0].dialog_node_id, conv_k or cv.conversation_key
                    break
        cl_spks = dl.changelog_added_speakers(locale="CHS")
    d_u, dc_u, cl_d = "/dialogue", "/dialogue/collections", "/changelog/dialogue"
    hp = (1 << 63) - 1
    async with AsyncTestClient(app=wh.build_test_app(bdir, tmp_path / "main")) as c:
        g = c.get
        h0 = (await _GI(c, "/")).json()
        assert set(h0.get("onceProps", {})) >= _ONCE and set(h0["props"]) >= _ONCE
        eh = {"X-Inertia-Except-Once-Props": ",".join(sorted(_ONCE))}
        hc = (await _GI(c, "/", headers=eh)).json()["props"]
        assert _ONCE.isdisjoint(hc) and "archive_stats" in hc
        b0 = (await _GI(c, "/text", component="TextSearch")).json()["props"]
        assert b0["error"] is None and b0["response"]["total"] >= 1 and len(b0["versions"]) >= 1
        snip = hit.text.strip().split()[0][:12]
        fp = (await _GI(c, "/text", params={"q": snip, "secondary": "1"})).json()["props"]
        assert fp["state"]["secondary_locale"] == "EN" and fp["response"]["total"] >= 1
        f = await g("/text", params={"q": snip})
        assert f.status_code == 200 and f"<title>{snip} — Text Search — HomoDGCat</title>" in f.text
        ex_j = msgspec.json.encode(hq.ExactTerm(text=snip)).decode("utf-8")
        er = (await _GI(c, "/text", params={"mode": "exact", "exact": ex_j})).json()["props"]
        kr = (await _GI(c, f"/text?mode=key&key={fkey}")).json()["props"]
        assert er["response"]["total"] >= 1 and kr["response"]["total"] >= 1
        iv = (await _GI(c, "/text?channel=BETA&speaker=Paimon")).json()["props"]
        assert iv["error"] is not None and iv["response"] is None
        sn_p = (await _GI(c, "/text?scope=snapshot&as_of=0.9&secondary=1")).json()["props"]
        assert sn_p["error"] is None and sn_p["response"]["scope"] == "snapshot"
        assert sn_p["response"]["as_of_version"] == "0.9" and sn_p["response"]["total"] >= 1
        rm_p = (await _GI(c, "/text?scope=removed&secondary=1")).json()["props"]
        assert rm_p["error"] is None and rm_p["response"]["scope"] == "removed"
        assert rm_p["response"]["total"] >= 1
        bad_sn = (await _GI(c, "/text?scope=snapshot&as_of=7.1&refs=excel")).json()["props"]
        assert bad_sn["error"] is not None and bad_sn["response"] is None
        if s_chap is not None:
            cp = (await _GI(c, f"/text?chapter={s_chap}")).json()["props"]
            assert cp["active_container_label"] is not None
        cl0 = (await _GI(c, "/changelog", component="Changelog")).json()["props"]
        assert (cl0["active_tab"], cl0["state"]["changelog"]) == ("text", "all") and cl0["response"]
        clb = (await _GI(c, "/changelog/text?channel=BETA&change=modified")).json()["props"]
        assert (clb["state"]["channel"], clb["state"]["changelog"]) == ("BETA", "modified")
        assert clb["patch_summary"]["to_version"] == mf.latest_beta
        cld = (await _GI(c, f"{cl_d}?channel=BETA")).json()["props"]
        assert (cld["active_tab"], cld["state"]["channel"]) == ("dialogue", "REL")
        assert (await _GI(c, "/changelog/excel")).json()["props"]["active_tab"] == "excel"
        await _N4(c, "/changelog/unknown", reason="page", section="changelog")
        umh = await g("/changelog/unknown")
        assert (umh.status_code, *_h(umh, _CC)) == (404, "public, max-age=300")
        assert '"component":"Changelog"' not in umh.text and '"component":"NotFound"' in umh.text
        xss = await g("/text", params={"q": "</title><script>alert(1)</script>"})
        assert xss.status_code == 200 and "<script>alert(1)</script>" not in xss.text
        assert "&lt;/title&gt;&lt;script&gt;alert(1)&lt;/script&gt;" in xss.text
        dk_p, kh_p = "/_internal/text/doc-keys", "/_internal/text/key-history"
        ac_p, dv, qx = "/_internal/autocomplete", f"{dk_p}?doc_id={did}", "x" * 200
        ac_sp = f"{ac_p}/speakers"
        u1 = f"{ac_sp}?q={qx} {ac_sp}?q=a&limit=999 {kh_p}?text_key=%20%20%20&text_source=TextMap"
        u2 = f"{kh_p}?text_key={fkey}&text_source=InvalidSource {dk_p}?doc_id={_I9}"
        u3 = f"{dv}&offset=500&v={sha8} {dv}&offset=450&limit=100&v={sha8}"
        for bad_u in f"{u1} {u2} {u3}".split():
            assert (await g(bad_u)).status_code == 400
        d_ok = await g(f"{dv}&v={sha8}")
        assert d_ok.status_code == 200 and "immutable" in d_ok.headers[_CC]
        assert d_ok.headers["vary"] == _AE and d_ok.json()["total"] >= 1
        for dq in ("", "&v=00000000"):
            dr_ = await g(f"{dv}{dq}")
            assert (dr_.status_code, *_h(dr_, _CC)) == (200, "no-store")
        dcap = await g(f"{dv}&offset=400&limit=100&v={sha8}")
        dc_j = dcap.json()
        assert (dcap.status_code, dc_j["offset"], dc_j["limit"]) == (200, 400, 100)
        for p_m in ("/text", "/changelog/text", "/changelog/excel", cl_d):
            assert (await _GI(c, p_m)).json()["props"]["max_doc_keys_offset"] == 500
        assert (await _GI(c, f"/text?chapter={_I9}")).json()["props"]["error"] is not None
        hk_q = f"?text_key={fkey}&text_source={hit.text_source}&locale={hit.locale}"
        hk = await g(f"{kh_p}{hk_q}&secondary=1&v={sha8}")
        assert hk.status_code == 200 and "immutable" in hk.headers[_CC] and hk.json()["entries"]
        if s_excel is not None:
            ae = await g(f"{ac_p}/excel-files?q={s_excel[:4]}&v={sha8}")
            assert ae.status_code == 200 and "immutable" in ae.headers[_CC]
            assert s_excel in ae.json()["items"]
        for ac_u in (f"{ac_p}/collections?q=quest:&v={sha8}", f"{ac_sp}?q=a&locale=EN&v={sha8}"):
            assert (ar_ := await g(ac_u)).status_code == 200 and "items" in ar_.json()
        assert isinstance(spks, list)
        tabs = "chapters quests tags events anecdotes modes npc pools"
        for tab in tabs.split():
            tr = await _GI(c, f"{d_u}?tab={tab}", component="DialogueIndex")
            p = (tb := tr.json())["props"]
            assert tr.headers.get(_XR) == _ROB and set(tb.get("onceProps", {})) >= _ONCE
            assert (p["state"]["tab"], p["state"]["sub"]) == (tab, None)
            if tab == "quests":
                qp = p["quests_page"]
                assert isinstance(qp, dict) and isinstance(qp["quests"], list)
                assert isinstance(qp["total"], int) and qp["offset"] == 0
            elif tab == "tags":
                assert isinstance(p["quest_tags"], list) and p["counts"]["quest_tags"] == len(tags)
            elif tab == "npc":
                cp = p["collections_page"]
                assert isinstance(cp, dict) and cp["kind"] == "npc" and cp["page"] == 1
                assert isinstance(cp["items"], list)
        assert (await _GI(c, f"{d_u}?tab=quests&page={hp}")).json()["props"]["state"]["page"] == 1
        if chs:
            r_c = await _GI(c, f"{d_u}/chapters/{chs[0].chapter_id}", component="DialogueChapter")
            assert r_c.json()["props"]["chapter"]["chapter"]["chapter_id"] == chs[0].chapter_id
        if acts:
            aid = acts[0].activity_id
            r_a = await _GI(c, f"{d_u}/activities/{aid}", component="DialogueActivity")
            assert r_a.json()["props"]["activity"]["activity_id"] == aid
        if tags:
            r_t = await _GI(c, f"{d_u}/tags/{tags[0].tag}", component="DialogueTag")
            assert r_t.json()["props"]["tag_data"]["tag"] == tags[0].tag
        m1 = f"{d_u}/chapters/99999999 {d_u}/activities/99999999 {d_u}/tags/NO_SUCH_TAG"
        m2 = f"{dc_u}/quest:999999999 {d_u}/conversations/quest:1/no-such-conv"
        for mp_ in f"{m1} {m2}".split():
            assert (await g(mp_, headers=_IH)).status_code == 404
        cs_u = "/_internal/dialogue/collection-speakers"
        if b_sam is not None:
            bcid = b_sam.collection_id
            bp = (await _GI(c, f"{dc_u}/{bcid}?secondary=1&changes=1")).json()["props"]
            bd = bp["detail"]
            assert bd["is_bounded"] is True and bp["bounded_content"] and bp["pool_page"] is None
            assert (bp["state"]["secondary_locale"], bp["state"]["changes"]) == ("EN", True)
            assert "secondary_title" in bd and "secondary_changelog_modified_line_count" in bd
            sh = await g(f"{cs_u}?collection={bcid}&locale=CHS&v={sha8}")
            su = await g(f"{cs_u}?collection={bcid}&locale=CHS")
            assert sh.status_code == 200 and "immutable" in sh.headers[_CC]
            assert sh.json()["collection_id"] == bcid
            assert (su.status_code, *_h(su, _CC)) == (200, "no-store")
        assert (await g(f"{cs_u}?collection=quest:999999999")).status_code == 404
        assert (await g(cs_u, params={"collection": "   "})).status_code == 400
        if p_sam is not None:
            pid = p_sam.collection_id
            pp = (await _GI(c, f"{dc_u}/{pid}")).json()["props"]
            assert pp["detail"]["is_bounded"] is False and pp["detail"]["speakers"] == []
            assert pp["pool_page"] is not None and pp["bounded_content"] is None
            if pool_n is not None:
                wp = (await _GI(c, f"{dc_u}/{pid}?node={pool_n}&radius=5")).json()["props"]
                assert wp["pool_window"] and wp["pool_window"]["target_dialog_node_id"] == pool_n
            bn = (await _GI(c, f"{dc_u}/{pid}?node=999999999")).json()["props"]
            assert bn["error"] is not None and bn["pool_page"] is not None
            assert (await _GI(c, f"{dc_u}/{pid}?page={hp}")).json()["props"]["state"]["page"] == 1
        if conv_k is not None:
            u_cv = f"{d_u}/conversations/{conv_k}?secondary=1"
            cr_ = await _GI(c, u_cv, component="DialogueConversation")
            assert cr_.json()["props"]["data"]["conversation"]["conversation_key"] == conv_k
        cdp = (await _GI(c, f"{cl_d}?channel=BETA&locale=EN&view=speakers")).json()["props"]
        ds_, dcl = cdp["dialogue_state"], cdp["dialogue_changelog"]
        assert (cdp["active_tab"], cdp["state"]["channel"]) == ("dialogue", "REL")
        assert (ds_["locale"], ds_["view"]) == ("EN", "speakers")
        assert "change_kind" not in ds_ and dcl is None
        assert isinstance(cdp["dialogue_added_speakers"], list)
        assert cdp["dialogue_redacted_voice_cues"] is None
        assert isinstance(cdp["dialogue_tab_counts"], dict)
        assert isinstance(cdp["dialogue_quest_tags"], list)
        d_def = (await _GI(c, cl_d)).json()["props"]
        assert d_def["dialogue_added_speakers"] is None
        assert d_def["dialogue_redacted_voice_cues"] is None
        assert d_def["dialogue_tab_counts"]["collections"] == len(
            d_def["dialogue_changelog"]["entries"]
        )
        d_leg = (await _GI(c, f"{cl_d}?change=modified")).json()["props"]
        dl_c = d_leg["dialogue_changelog"]
        assert "change_kind" not in d_leg["dialogue_state"] and dl_c["change_kind"] is None
        assert dl_c["entries"] == d_def["dialogue_changelog"]["entries"]
        ps, pk = cdp["patch_summary"], "collections_chs collections_en speakers_chs speakers_en"
        assert all(isinstance(ps[f"dialogue_{k}"], int) for k in pk.split())
        if tags:
            tp_ = (await _GI(c, f"{cl_d}?tag={tags[0].tag}")).json()["props"]
            assert tp_["dialogue_state"]["quest_tag"] == tags[0].tag
        csc_u = "/_internal/dialogue/changelog-speaker-collections"
        if cl_spks:
            sn = cl_spks[0].name
            qp_ = {"speaker": sn, "locale": "CHS", "tag": tags[0].tag if tags else None, "v": sha8}
            csp = await g(csc_u, params=qp_)
            assert csp.status_code == 200 and "immutable" in csp.headers[_CC]
            assert csp.json()["speaker"] == sn
        for q_bad in ({"speaker": "  "}, {"speaker": "Paimon", "kind": "invalid_kind"}):
            assert (await g(csc_u, params=q_bad)).status_code == 400
        for eq in ("²", _I9):
            ep = (await _GI(c, d_u, params={"tab": "quests", "q": eq})).json()["props"]
            assert ep["quests_page"]["total"] == 0
        raw_cnt = read_sqlite_stats(bdir / SQLITE_FILENAME)[1]
        to_cnt = msgspec.structs.replace(raw_cnt, dialogue=None)
        d_k = "collections_chs collections_en added_speakers_chs added_speakers_en"
        d_z = msgspec.convert(dict.fromkeys(d_k.split(), 0), hq.DialogueChangelogSummaryCounts)
        ts_ = models.PatchSummary.from_bundle_stats(mf, to_cnt, "REL", dialogue_cl_counts=d_z)
        d_f = "collections collections_chs collections_en speakers_chs speakers_en"
        assert all(getattr(ts_, f"dialogue_{k}") is None for k in d_f.split())
        pt, rb = "text/plain; charset=utf-8", await g("/robots.txt")
        assert (rb.status_code, *_h(rb, _CT, _XR, _CC)) == (200, pt, None, "public, max-age=86400")
        assert "Allow: /$\nAllow: /static/\nDisallow: /\n" in rb.text
        h_msg = "optimized for human browsing only"
        urls = (models.GITHUB_REPO_URL, models.BUNDLE_DOWNLOAD_URL)
        assert h_msg in rb.text and all(u in rb.text for u in urls)
        hm = await g("/")
        assert hm.status_code == 200 and _XR not in hm.headers and "<noscript>" in hm.text
        assert h_msg in " ".join(hm.text.split()) and all(u in hm.text for u in urls)
        for path in ("/?channel=BETA", "/health", f"{ac_sp}?q=a"):
            assert ((r_ := await g(path)).status_code, *_h(r_, _XR)) == (200, _ROB)
        for path in ("/text", "/changelog", "/changelog/excel", cl_d):
            for hdrs in (None, _IH):
                assert ((r := await g(path, headers=hdrs)).status_code, *_h(r, _XR)) == (200, _ROB)
        for fp_ in ("/static/favicon.png", "/favicon.ico"):
            assert (r_ := await g(fp_)).status_code == 200 and _XR not in r_.headers
    ext_app = wh.build_test_app(bdir, tmp_path / "ext", asset_url="https://cdn.example.com/static/")
    async with AsyncTestClient(app=ext_app) as ec:
        er_ = await ec.get("/robots.txt")
        assert er_.status_code == 200 and "Allow: /$\nDisallow: /\n" in er_.text


@pytest.mark.anyio
async def test_excel_pages_internal_changelog_and_compression(
    compiled_bundle_rel_beta: tuple[Path, Manifest], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bdir, ns = compiled_bundle_rel_beta[0], _NO_SUCH
    sha8 = compute_file_sha256(bdir / MANIFEST_FILENAME)[:8]
    ec_u, ea_u, gz_h = "/_internal/excel/content", "/_internal/excel/annotations", {_AE: "gzip"}
    pt = "text/plain; charset=utf-8"
    async with AsyncTestClient(app=wh.build_test_app(bdir, tmp_path / "ex")) as c:
        g = c.get
        ir = await _GI(c, "/excel", headers=gz_h, component="ExcelIndex")
        assert _h(ir, _XR, _CE) == (_ROB, "gzip") and len(ir.content) >= 1024
        vt = [t.strip().lower() for t in ir.headers["vary"].split(",")]
        assert len(vt) == len(set(vt)) and "accept-encoding" in vt
        ip = ir.json()["props"]
        files = ip["data"]["files"]
        sf, f0 = files[0]["filename"], files[0]
        assert "patch_summary" not in ip and f0["record_count"] >= 0 and f0["byte_size"] > 0
        assert isinstance(f0["first_seen_seq"], int) and isinstance(f0["span_ranges"], list)
        assert f0["span_ranges"] and isinstance(f0["version_spans"], str)
        bi = (await _GI(c, "/excel?channel=BETA&locale=EN")).json()["props"]["state"]
        assert (bi["channel"], bi["locale"]) == ("BETA", "EN")
        rr = await _GI(c, f"/excel/{sf}?secondary=1", component="ExcelFile")
        rp = rr.json()["props"]
        assert rr.headers.get(_XR) == _ROB and sha8 in (rr.headers.get("x-inertia-version") or "")
        assert (rp["filename"], rp["file_meta"], rp["error"]) == (sf, None, None)
        assert "patch_summary" not in rp and rp["records_data"]["secondary_locale"] == "EN"
        st_h = {**_IH, "X-Inertia-Version": "stale"}
        assert (await g("/excel", headers=st_h)).status_code == 409
        r_js = await _N4(c, f"/excel/{sf}.json", reason="excel_file", resource_id=f"{sf}.json")
        assert r_js.json()["props"]["other_channel_match"] is None
        r_jd = await _N4(c, f"/excel/{sf}.json/diff", reason="excel_diff")
        assert r_jd.json()["props"]["other_channel_match"] is None
        jp = (await _GI(c, f"/excel/{sf}?view=json&line=2&q=id&cs=1&regex=1")).json()["props"]
        fm, js = jp["file_meta"], jp["state"]
        assert "patch_summary" not in jp and jp["records_data"] is None
        assert fm["filename"] == sf and fm["total_lines"] > 0
        assert isinstance(fm["first_seen_seq"], int) and fm["span_ranges"]
        assert "content" not in fm and "annotations" not in fm
        assert (js["line"], js["q"], js["cs"], js["regex"]) == (2, "id", True, True)
        c_bef = (await g("/health")).json()["cache_size"]
        cr = await g(f"{ec_u}?file={sf}&channel=REL&v={sha8}", headers=gz_h)
        assert (cr.status_code, *_h(cr, _CT, "vary")) == (200, pt, _AE)
        assert "immutable" in cr.headers[_CC] and cr.text.lstrip().startswith(("[", "{"))
        cn = await g(f"{ec_u}?file={sf}&v={sha8}", headers={_AE: "gzip;q=0"})
        assert (cn.status_code, *_h(cn, _CE, "vary")) == (200, None, _AE)
        assert ((u := await g(f"{ec_u}?file={sf}")).status_code, *_h(u, _CC)) == (200, "no-store")
        ar = await g(f"{ea_u}?file={sf}&channel=REL&locale=CHS&v={sha8}", headers=gz_h)
        ab = ar.json()
        assert (ar.status_code, *_h(ar, _CT, "vary")) == (200, "application/json", _AE)
        assert "immutable" in ar.headers[_CC]
        assert (ab["filename"], ab["channel"], ab["locale"]) == (sf, "REL", "CHS")
        assert len(ab["lines"]) == len(ab["keys"]) and isinstance(ab["texts"], dict)
        assert isinstance(ab["value_first_seen_seqs"], dict)
        assert set(ab["value_first_seen_seqs"]) == set(ab["texts"])
        au = await g(f"{ea_u}?file={sf}&locale=EN")
        assert (au.status_code, *_h(au, _CC)) == (200, "no-store") and au.json()["locale"] == "EN"
        assert (await g("/health")).json()["cache_size"] == c_bef
        cr_ = "&channel=REL"
        e1 = f"c:{sf}.json{cr_}:404 c:%20{sf}%20{cr_}:404 c:{ns}:404 c:%20%20%20:400"
        e2 = f"a:{sf}.json{cr_}&locale=CHS:404 a:{ns}&locale=CHS:404 a:{sf}&locale=BOGUS:400"
        for item in f"{e1} {e2}".split():
            k_, qs, sc_s = item.split(":")
            er, sc = await g(f"{ec_u if k_ == 'c' else ea_u}?file={qs}"), int(sc_s)
            assert er.status_code == sc and (sc != 404 or er.headers.get(_CC) == "no-store")
        br = (await _GI(c, f"/excel/{sf}?record=999999999")).json()["props"]
        assert br["error"] is not None and br["records_data"] is not None
        bv = (await _GI(c, f"/excel/{sf}?view=bogus")).json()["props"]
        assert bv["error"] is None and bv["state"]["view"] == "records" and bv["records_data"]
        np_ = (await _N4(c, f"/excel/{ns}", reason="excel_file", resource_id=ns)).json()["props"]
        assert (np_["section"], np_["other_channel_match"]) == ("excel", None)
        mh = await g(f"/excel/{ns}")
        assert (mh.status_code, *_h(mh, _CC)) == (404, "no-store")
        assert '"component":"ExcelFile"' not in mh.text and '"component":"NotFound"' in mh.text
        assert (await g(f"/dialogue/chapters/{(1 << 63) + 7}")).status_code == 404
        assert (await g(f"/dialogue/activities/{(1 << 63) + 7}")).status_code == 404
        ecp = (await _GI(c, "/changelog/excel?locale=CHS")).json()["props"]
        assert (ecp["active_tab"], ecp["excel_state"]["locale"]) == ("excel", "CHS")
        ecs, ents = ecp["excel_changelog"]["summary"], ecp["excel_changelog"]["entries"]
        assert "removed_files" not in ecs and ecs["added_files"] >= 0 and ecs["modified_files"] >= 0
        assert ents and all(e["change_kind"] in {"added", "modified"} for e in ents)
        df = ents[0]["filename"]
        dp = (await _GI(c, f"/excel/{df}/diff?secondary=1")).json()["props"]
        dm, dd = dp["file_meta"], dp["diff"]
        assert "patch_summary" not in dp and dd is not None and "file_exists" not in dd
        assert (dm["filename"], dm["diff"], dd["secondary_locale"]) == (df, dd["counts"], "EN")
        assert "content" not in dm and "annotations" not in dm
        assert (dp["counterpart_diff"], dp["error"]) == (None, None)
        bkd = (await _GI(c, f"/excel/{df}/diff?kind=bogus")).json()["props"]
        assert (bkd["error"], bkd["state"]["kind"]) == (None, None) and bkd["diff"] is not None
        uf = next(f["filename"] for f in files if f["diff"] is None)
        for u_s in ("", "?kind=bogus"):
            up = (await _GI(c, f"/excel/{uf}/diff{u_s}")).json()["props"]
            um = up["file_meta"]
            assert (up["diff"], um["filename"], um["diff"]) == (None, uf, None)
            assert (up["counterpart_diff"], up["error"], up["state"]["kind"]) == (None, None, None)
        await _N4(c, f"/excel/{ns}/diff", reason="excel_diff")
        assert (await g(f"/excel/{ns}/diff?kind=bogus", headers=_IH)).status_code == 404
        rof = next((f["filename"] for f in files if not f["in_beta"]), None)
        if rof is not None:
            r4 = await _N4(c, f"/excel/{rof}/diff?channel=BETA", reason="excel_diff")
            mat = r4.json()["props"]["other_channel_match"]
            exp_d = next(f["diff"] is not None for f in files if f["filename"] == rof)
            assert mat is not None and (mat["channel"], mat["is_diff"]) == ("REL", exp_d)
            assert mat["url"] == (f"/excel/{rof}/diff" if exp_d else f"/excel/{rof}")
    c_app = wh.build_test_app(bdir, tmp_path / "comp", cache_max_entries=16)
    cw = tmp_path / "comp/web"
    lico, lpng = b"\x00\x00\x01\x00" + b"I" * 2048, b"\x89PNG\r\n\x1a\n" + b"P" * 2048
    (cw / "public/favicon.ico").write_bytes(lico)
    (cw / "dist/favicon.ico").write_bytes(lico)
    (cw / "dist/favicon.png").write_bytes(lpng)
    rows_j = ",\n".join(f'  {{"id": {i}, "label": "row_{i:04d}"}}' for i in range(80))
    ljson = f"[\n{rows_j}\n]".encode()
    llines, lkeys = list(range(2, 162, 2)), [str(100_000 + i) for i in range(80)]
    ltexts = {k: f"Localized text entry {k} with enough bytes to compress" for k in lkeys}
    lfs_seqs = {k: i % 3 for i, k in enumerate(lkeys)}
    sn = "SyntheticLargeConfigData"
    async with AsyncTestClient(app=c_app) as cc:
        for fp, raw in (("/favicon.ico", lico), ("/static/favicon.png", lpng)):
            r_ = await cc.get(fp, headers=gz_h)
            assert (r_.status_code, *_h(r_, _CE)) == (200, None) and r_.content == raw
        ex_s, ms = c_app.state.web_runtime.searcher.excel, monkeypatch.setattr
        ac_l = [f"LongTableNameForCompressionTest{i:03d}ExcelConfigData" for i in range(40)]
        ms(ex_s, "get_raw_content", lambda *_, **__: (sn, ljson))
        ms(ex_s, "get_file_annotations", lambda *_, **__: (sn, llines, lkeys, ltexts, lfs_seqs))
        ms(ex_s, "autocomplete_files", lambda *_, **__: ac_l)
        cg = await cc.get(f"{ec_u}?file={sn}&v={sha8}", headers={_AE: "gzip, br"})
        cp = await cc.get(f"{ec_u}?file={sn}&v={sha8}", headers={_AE: "identity"})
        ag = await cc.get(f"{ea_u}?file={sn}&locale=CHS&v={sha8}", headers=gz_h)
        ac = await cc.get(f"/_internal/autocomplete/excel-files?q=Long&v={sha8}", headers=gz_h)
        assert (cg.status_code, *_h(cg, _CE, "vary", _CT)) == (200, "gzip", _AE, pt)
        assert (cp.status_code, *_h(cp, _CE, "vary")) == (200, None, _AE)
        assert cg.content == ljson and cp.content == ljson
        assert (ag.status_code, *_h(ag, _CE, _CT, "vary")) == (
            200,
            "gzip",
            "application/json",
            _AE,
        )
        assert (ac.status_code, *_h(ac, _CE, "vary")) == (200, "gzip", _AE)
        assert ag.json()["texts"] == ltexts and ag.json()["value_first_seen_seqs"] == lfs_seqs
        assert len(ac.json()["items"]) == 40


@pytest.mark.anyio
async def test_not_found_consistency_channel_policy_and_strict_routes(
    compiled_bundle_rel_beta: tuple[Path, Manifest],
    compiled_bundle_rel_only: tuple[Path, Manifest],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bdir, bmf = compiled_bundle_rel_beta
    ns = _NO_SUCH
    assert bmf.latest_rel is not None
    wapp = wh.build_test_app(bdir, tmp_path / "dual", cache_max_entries=16)
    async with AsyncTestClient(app=wapp) as c:
        g, ms = c.get, monkeypatch.setattr
        h4 = await g("/missing-page")
        assert (h4.status_code, *_h(h4, _CC, _XR)) == (404, "public, max-age=300", _ROB)
        assert "text/html" in h4.headers[_CT] and "x-inertia" in h4.headers.get("vary", "").lower()
        t4 = ("<title>404 — HomoDGCat</title>", "404 — Page not found", '"component":"NotFound"')
        assert all(t in h4.text for t in t4)
        for legacy in ("/CHS", "/EN", "/CHS/q/traveler"):
            lr_h = await g(legacy)
            assert (lr_h.status_code, *_h(lr_h, _CC, _XR)) == (404, "public, max-age=300", _ROB)
            await _N4(c, legacy, reason="page", requested_path=legacy)
        for data_404 in (
            f"/excel/{ns}",
            f"/excel/{ns}/diff",
            "/dialogue/chapters/99999999",
            "/dialogue/collections/quest:999999999",
            "/text?channel=bogus",
        ):
            dr_h = await g(data_404)
            assert (dr_h.status_code, *_h(dr_h, _CC, _XR)) == (404, "no-store", _ROB)
        i4 = (await _N4(c, "/missing-page", reason="page", requested_path="/missing-page")).json()
        ip4 = i4["props"]
        assert set(i4["onceProps"]) == _ONCE and (ip4["locale"], ip4["channel"]) == (None, "REL")
        assert (ip4["section"], ip4["other_channel_match"]) == (None, None)
        eo_h = {"X-Inertia-Except-Once-Props": "bundle,supported_locales,versions"}
        u_eo = "/missing-page?locale=EN&channel=BETA"
        r_eo = await _N4(c, u_eo, headers=eo_h, locale="EN", channel="BETA")
        assert _ONCE.isdisjoint(r_eo.json()["props"])
        p_s = "X-Inertia-Partial-Component=ExcelFile X-Inertia-Partial-Data=records_data"
        p_h = _pm(f"{p_s} X-Inertia-Partial-Except=bundle")
        p4 = (await _N4(c, f"/excel/{ns}", headers=p_h, reason="excel_file")).json()
        assert p4["props"]["resource_id"] == ns
        assert set(p4["onceProps"]) == _ONCE and set(p4["props"]) >= _ONCE
        for up in ("/missing-page", f"/excel/{ns}"):
            ur = await g(up, headers={"X-Inertia": "TRUE"})
            assert (ur.status_code, *_h(ur, _CC)) == (404, "no-store")
            assert "text/html" in ur.headers[_CT] and '"component":"NotFound"' in ur.text
        st_h = {**_IH, "X-Inertia-Version": "stale-version-id"}
        st4 = await g("/missing-page?locale=EN", headers=st_h)
        assert (st4.status_code, *_h(st4, "x-inertia-location")) == (409, "/missing-page?locale=EN")
        assert _h(st4, _CC, _XR) == ("no-store", _ROB)
        assert "x-inertia" in st4.headers.get("vary", "").lower()
        hm, hi = await c.head("/missing-page"), await c.head("/_internal/missing")
        assert (hm.status_code, hm.content, *_h(hm, _CC, _XR)) == (
            404,
            b"",
            "public, max-age=300",
            _ROB,
        )
        assert (hi.status_code, hi.content, *_h(hi, _CC)) == (404, b"", "no-store")
        assert "application/json" in hi.headers[_CT]
        assert (await g("/")).status_code == 200
        assert (await _GI(c, "/")).status_code == 200
        for ep_, exp_cc in (
            ("/favicon.ico", "public, max-age=604800, stale-while-revalidate=86400"),
            ("/robots.txt", "public, max-age=86400"),
            ("/health", "no-store"),
        ):
            rg, rh = await g(ep_), await c.head(ep_)
            assert (rg.status_code, rh.status_code, rh.content) == (200, 200, b"")
            assert (rg.headers[_CC], rh.headers[_CC]) == (exp_cc, exp_cc)
            assert rh.headers.get("content-length") == str(len(rg.content))
            if ep_ in {"/favicon.ico", "/robots.txt"}:
                for hdrs in (None, _IH):
                    ri = await g(ep_, headers=hdrs)
                    assert ri.status_code == 200 and "x-inertia" not in ri.headers
                    assert "x-inertia-version" not in ri.headers
                    assert "x-inertia" not in ri.headers.get("vary", "").lower()
        p405, h405 = await c.post("/text"), await c.head("/")
        for r405 in (p405, h405):
            assert (r405.status_code, *_h(r405, _CC, _XR)) == (405, "no-store", _ROB)
            assert "GET" in r405.headers.get("allow", "")
        assert p405.json()["status_code"] == 405 and h405.content == b""
        ts_h, ev_p = "http://testserver.local/", "/evil.com/foo"
        ds = await g(f"{ts_h}{ev_p}", headers=_IH)
        dj = ds.json()
        assert (ds.status_code, dj["url"], dj["props"]["requested_path"]) == (404, ev_p, ev_p)
        ds409 = await g(f"{ts_h}{ev_p}", headers=st_h)
        assert (ds409.status_code, *_h(ds409, "x-inertia-location")) == (409, ev_p)
        dsi = await g(f"{ts_h}/_internal/missing")
        assert dsi.status_code == 404 and "application/json" in dsi.headers[_CT]
        assert dsi.json() == {"status_code": 404, "detail": "Not Found"}
        eh = await g("/excel/Foo%23Bar%3FBaz?locale=EN", headers=_IH)
        assert eh.status_code == 404 and eh.json()["url"] == "/excel/Foo%23Bar%3FBaz?locale=EN"
        x4 = await g("/</script><script>alert(1)</script>")
        assert x4.status_code == 404 and "</script><script>alert(1)</script>" not in x4.text
        assert "<h1 " in x4.text
        aj, th = "application/json", "text/html"
        ac = ((aj, aj), ("APPLICATION/JSON", aj), (f"{th};q=0, {aj}", aj), (f"{aj};q=0, */*", th))
        for acc, ct in (*ac, (f"{aj}, text/plain, */*", aj)):
            ar = await g("/missing-page", headers={"Accept": acc})
            assert ar.status_code == 404 and ct in ar.headers[_CT]
            if acc == aj:
                assert ar.headers.get(_CC) == "no-store"
                assert ar.json() == {"status_code": 404, "detail": "Not Found"}
        det = (i_int := await g("/_internal/excel/content?file=NoSuchTable")).json()["detail"]
        assert (i_int.status_code, *_h(i_int, _CC)) == (404, "no-store")
        assert not det.startswith("'") and not det.endswith("'")
        pad_u = "/_internal/dialogue/collection-speakers?collection=%20quest:1%20"
        assert (await g(pad_u)).status_code == 404
        for sp in ("/static/does-not-exist.js", "/static"):
            sr = await g(sp)
            assert (sr.status_code, *_h(sr, _CC)) == (404, "no-store")
            assert "text/plain" in sr.headers.get(_CT, "") and "NotFound" not in sr.text
        l_id = (await _N4(c, f"/excel/{'A' * 300}")).json()["props"]["resource_id"]
        assert len(l_id) == 129 and l_id.endswith("…")
        for dq in ("channel=bogus&channel=REL", "channel=REL&channel=bogus"):
            for dr in ("/", "/text", "/excel", "/dialogue/chapters/999"):
                await _N4(c, f"{dr}?{dq}", reason="channel", requested_channel="bogus")
        await _N4(c, "/dialogue/chapters/999?locale=EN&locale=CHS", locale="EN")
        efiles = (await _GI(c, "/excel")).json()["props"]["data"]["files"]
        sf = efiles[0]["filename"]
        dhp = (await _GI(c, f"/excel/{sf}", params={"record": "##42"})).json()["props"]
        assert dhp["state"]["record"] is None and "Invalid record ID" in (dhp["error"] or "")
        rt = wapp.state.web_runtime
        ssc = wapp.plugins.get(VitePlugin).get_static_server_config()
        assert isinstance(rt, state.WebRuntime) and ssc.placement == StaticPlacement.NATIVE
        rlog, tlog, ex_, tx_ = list[int](), list[int](), rt.searcher.excel, rt.searcher.text
        ms(ex_, "get_records", _count_calls(ex_.get_records, rlog))
        assert (await g(f"/excel/{ns}?record=42", headers=_IH)).status_code == 404
        assert len(rlog) == 1
        ms(tx_, "find_excel_matching_keys", _count_calls(tx_.find_excel_matching_keys, tlog))
        assert (await g(f"/excel/{ns}?q=traveler", headers=_IH)).status_code == 404 and not tlog
        monkeypatch.undo()
        cdn = "CounterpartDiffOnlyExcelConfigData"
        ef0 = {"filename": cdn, "channel": "REL", "total_lines": 10, "start_line": 1, "end_line": 0}
        ef1 = {"is_windowed": False, "hash_count": 1, "record_count": 1, "byte_size": 64}
        dc_ = {"change_kind": "modified", "added_records": 1, "removed_records": 0}

        def _fake_gf(
            fn: str, *, channel: Channel = "REL", locale: Locale = "CHS", **_: object
        ) -> hq.ExcelFileResponse:
            if fn == cdn and channel == "REL":
                diff = (dc_ | {"modified_records": 2}) if locale == "EN" else None
                d = ef0 | ef1 | {"content": "", "locale": locale, "diff": diff}
                return msgspec.convert(d, hq.ExcelFileResponse)
            raise KeyError(f"Excel file not found: {fn!r} (channel={channel})")

        ms(ex_, "get_file", _fake_gf)
        om = wh.other_match("REL", bmf.latest_rel, f"/excel/{cdn}/diff?locale=EN", is_diff=True)
        await _N4(c, f"/excel/{cdn}/diff?channel=BETA&locale=CHS", other_channel_match=om)
        monkeypatch.undo()
        r1 = "/ /text /changelog /changelog/text /changelog/excel /changelog/dialogue /excel"
        r2 = f"/excel/{sf} /excel/{sf}/diff /dialogue /dialogue/chapters/1 /dialogue/activities/1"
        r3 = "/dialogue/tags/tag /dialogue/collections/quest:1 /dialogue/conversations/talk:1"
        for route in f"{r1} {r2} {r3}".split():
            u_b = f"{route}?channel=bogus"
            br_ = await _N4(c, u_b, reason="channel", requested_channel="bogus")
            assert br_.headers.get(_XR) == _ROB
        rof = next((f["filename"] for f in efiles if not f["in_beta"]), None)
        if rof is not None:
            om_f = wh.other_match("REL", bmf.latest_rel, f"/excel/{rof}?locale=EN")
            u_r = f"/excel/{rof}?channel=BETA&locale=EN"
            await _N4(c, u_r, reason="excel_file", locale="EN", other_channel_match=om_f)
    rdir, rmf = compiled_bundle_rel_only
    rapp = wh.build_test_app(rdir, tmp_path / "rel_only", cache_max_entries=16)
    async with AsyncTestClient(app=rapp) as rc:
        rp = (await _GI(rc, "/")).json()["props"]
        assert (rp["bundle"]["latest_rel"], rp["bundle"]["latest_beta"]) == (rmf.latest_rel, None)
        assert rp["bundle"]["has_beta"] is False and "supported_channels" not in rp
        rs = (await _GI(rc, "/excel")).json()["props"]["data"]["files"][0]["filename"]
        rk1 = "/:channel /text:state.channel /changelog:state.channel /dialogue:state.channel"
        rk2 = "/changelog/excel:excel_state.channel /changelog/dialogue:dialogue_state.channel"
        rk3 = f"/excel:state.channel /excel/{rs}:state.channel /excel/{rs}/diff:state.channel"
        for item in f"{rk1} {rk2} {rk3}".split():
            rt_, cp = item.split(":")
            pr = (await _GI(rc, f"{rt_}?channel=BETA")).json()["props"]
            val = pr[cp] if "." not in cp else pr[cp.split(".")[0]][cp.split(".")[1]]
            assert val == "REL" and pr.get("error") is None
        ms(rapp.state.web_runtime, "favicon_ico", None)
        mf_r = await rc.get("/favicon.ico")
        mf_h = await rc.head("/favicon.ico")
        assert (mf_r.status_code, *_h(mf_r, _CC), mf_r.text) == (404, "no-store", "404 Not Found")
        assert (mf_h.status_code, mf_h.content, *_h(mf_h, _CC)) == (404, b"", "no-store")
        assert "text/plain" in mf_r.headers[_CT]


@pytest.mark.anyio
async def test_favicons_size_budget_and_html_modulepreloads_and_i18n_preload(
    compiled_bundle_rel_only: tuple[Path, Manifest], tmp_path: Path
) -> None:
    pub = wh.WEB_ROOT / "public"
    assert (pub / "favicon.png").stat().st_size <= 15_000
    assert (pub / "apple-touch-icon.png").stat().st_size <= 15_000
    assert 0 < (pub / "favicon.ico").stat().st_size <= 15_000

    bdir = compiled_bundle_rel_only[0]
    root, assets = wh.make_stub_web_env(tmp_path / "preload")
    rich_manifest = {
        "src/main.ts": {
            "file": "assets/main-abc.js",
            "css": ["assets/main-abc.css"],
            "isEntry": True,
            "imports": ["_shared-111.js"],
        },
        "_shared-111.js": {"file": "assets/shared-111.js", "imports": ["src/main.ts"]},
        "_AppShell-222.js": {
            "file": "assets/AppShell-222.js",
            "imports": ["src/main.ts", "_icons-333.js"],
        },
        "_icons-333.js": {"file": "assets/icons-333.js", "imports": ["src/main.ts"]},
        "_TextSearchWorkspace-444.js": {
            "file": "assets/TextSearchWorkspace-444.js",
            "imports": ["src/main.ts", "_AppShell-222.js"],
        },
        "src/pages/Home.svelte": {
            "file": "assets/Home-555.js",
            "isDynamicEntry": True,
            "imports": ["src/main.ts", "_AppShell-222.js", "_icons-333.js"],
        },
        "src/pages/TextSearch.svelte": {
            "file": "assets/TextSearch-666.js",
            "isDynamicEntry": True,
            "imports": ["src/main.ts", "_AppShell-222.js", "_TextSearchWorkspace-444.js"],
        },
        "src/pages/NotFound.svelte": {
            "file": "assets/NotFound-777.js",
            "isDynamicEntry": True,
            "imports": ["src/main.ts", "_AppShell-222.js"],
        },
        "src/i18n/en.json": {"file": "assets/en-888.js", "isDynamicEntry": True},
        "src/i18n/zh-Hans.json": {"file": "assets/zh-Hans-999.js", "isDynamicEntry": True},
    }
    (assets / "manifest.json").write_text(json.dumps(rich_manifest), encoding="utf-8")
    cfg = settings.WebSettings(
        bundle_dir=bdir,
        web_root=root,
        bundle_output_dir=assets,
        asset_url="/cdn/",
        dev_mode=False,
        debug=False,
        log_json=False,
    )
    async with AsyncTestClient(app=app.create_app(cfg, enable_vite=True)) as c:
        home_html = (await c.get("/")).text
        assert 'content="width=device-width, initial-scale=1.0, viewport-fit=cover"' in home_html
        home_chunks = (
            "main-abc.js",
            "shared-111.js",
            "Home-555.js",
            "AppShell-222.js",
            "icons-333.js",
        )
        for chunk in home_chunks:
            href = f'href="/cdn/assets/{chunk}"'
            assert home_html.count(f'rel="modulepreload" crossorigin {href}') == 1
        assert "TextSearch-666.js" not in home_html
        assert "TextSearchWorkspace-444.js" not in home_html
        i18n_json = '{"en":"/cdn/assets/en-888.js","zh-Hans":"/cdn/assets/zh-Hans-999.js"}'
        assert i18n_json in home_html
        assert home_html.index('localStorage.getItem("color-scheme")') < home_html.index(i18n_json)
        assert 'localStorage.getItem("ui-lang")' in home_html
        assert "navigator.language" in home_html

        ts_html = (await c.get("/text")).text
        for chunk in (
            "main-abc.js",
            "shared-111.js",
            "TextSearch-666.js",
            "AppShell-222.js",
            "TextSearchWorkspace-444.js",
            "icons-333.js",
        ):
            assert f'rel="modulepreload" crossorigin href="/cdn/assets/{chunk}"' in ts_html
        assert "Home-555.js" not in ts_html

        for nf_path in ("/missing-page", f"/excel/{_NO_SUCH}"):
            nf_html = (await c.get(nf_path)).text
            assert 'rel="modulepreload" crossorigin href="/cdn/assets/NotFound-777.js"' in nf_html
            assert 'rel="modulepreload" crossorigin href="/cdn/assets/AppShell-222.js"' in nf_html
            assert "Home-555.js" not in nf_html

    dev_app = wh.build_test_app(bdir, tmp_path / "dev_preload", dev_mode=True)
    async with AsyncTestClient(app=dev_app) as dc:
        dh = (await dc.get("/")).text
        assert 'rel="modulepreload"' not in dh
        assert 'localStorage.getItem("ui-lang")' not in dh

    min_app = wh.build_test_app(bdir, tmp_path / "min_preload")
    async with AsyncTestClient(app=min_app) as mc:
        mh = (await mc.get("/")).text
        assert 'rel="modulepreload" crossorigin href="/static/assets/main-test1234.js"' in mh
        assert 'localStorage.getItem("ui-lang")' not in mh


@pytest.mark.anyio
async def test_dialogue_changelog_partial_reload_skips_inactive_queries(
    compiled_bundle_rel_beta: tuple[Path, Manifest],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bdir = compiled_bundle_rel_beta[0]
    wapp = wh.build_test_app(bdir, tmp_path / "cl_partial", cache_max_entries=16)
    async with AsyncTestClient(app=wapp) as c:
        rt = wapp.state.web_runtime
        assert isinstance(rt, state.WebRuntime)
        dlg = rt.searcher.dialogue
        cl_calls, sp_calls, tag_calls = list[int](), list[int](), list[int]()
        monkeypatch.setattr(dlg, "changelog", _count_calls(dlg.changelog, cl_calls))
        monkeypatch.setattr(
            dlg,
            "changelog_added_speakers",
            _count_calls(dlg.changelog_added_speakers, sp_calls),
        )
        monkeypatch.setattr(
            dlg, "changelog_quest_tags", _count_calls(dlg.changelog_quest_tags, tag_calls)
        )
        p_sp = (
            await _GI(
                c,
                "/changelog/dialogue?view=speakers",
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
        assert isinstance(p_sp["dialogue_added_speakers"], list)
        assert (len(cl_calls), len(sp_calls), len(tag_calls)) == (0, 1, 0)

        p_cl = (
            await _GI(
                c,
                "/changelog/dialogue?view=collections",
                headers={
                    "X-Inertia-Partial-Component": "Changelog",
                    "X-Inertia-Partial-Data": "dialogue_state,dialogue_changelog",
                },
            )
        ).json()["props"]
        assert set(p_cl) - {"csrf_token", "errors"} == {"dialogue_state", "dialogue_changelog"}
        assert isinstance(p_cl["dialogue_changelog"], dict)
        assert (len(cl_calls), len(sp_calls), len(tag_calls)) == (1, 1, 0)

        rt.cache.clear()
        p_exc = (
            await _GI(
                c,
                "/changelog/dialogue?view=collections",
                headers={
                    "X-Inertia-Partial-Component": "Changelog",
                    "X-Inertia-Partial-Except": "dialogue_quest_tags",
                },
            )
        ).json()["props"]
        assert "dialogue_quest_tags" not in p_exc
        assert p_exc["dialogue_changelog"] is not None and p_exc["dialogue_tab_counts"] is not None
        assert len(tag_calls) == 0


@pytest.mark.anyio
async def test_structured_request_logging_middleware(
    compiled_bundle_rel_beta: tuple[Path, Manifest],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bdir, _ = compiled_bundle_rel_beta
    monkeypatch.delenv("HOMODGCAT_LOG_REQUESTS", raising=False)
    assert settings.load_web_settings().log_requests is False
    monkeypatch.setenv("HOMODGCAT_LOG_REQUESTS", "1")
    assert settings.load_web_settings().log_requests is True
    monkeypatch.delenv("HOMODGCAT_LOG_REQUESTS", raising=False)

    records: list[dict[str, object]] = []
    litestar_records: list[dict[str, object]] = []
    fmt = JsonLogFormatter()

    class _CaptureHandler(logging.Handler):
        def __init__(self, target: list[dict[str, object]]) -> None:
            super().__init__()
            self._target = target

        @override
        def emit(self, record: logging.LogRecord) -> None:
            self._target.append(json.loads(fmt.format(record)))

    req_logger = logging.getLogger("homodgcat.web.request")
    ls_logger = logging.getLogger("litestar")
    handler = _CaptureHandler(records)
    ls_handler = _CaptureHandler(litestar_records)
    wapp_off = wh.build_test_app(bdir, tmp_path / "reqlog_off", cache_max_entries=16)
    async with AsyncTestClient(app=wapp_off) as c_off:
        req_logger.addHandler(handler)
        try:
            assert (await c_off.get("/text?q=test")).status_code == 200
            assert (await c_off.get("/wordpress")).status_code == 404
        finally:
            req_logger.removeHandler(handler)
    assert records == []

    wapp = wh.build_test_app(bdir, tmp_path / "reqlog", cache_max_entries=16, log_requests=True)
    async with AsyncTestClient(app=wapp) as c:
        req_logger.addHandler(handler)
        ls_logger.addHandler(ls_handler)
        try:
            assert (await c.get("/health")).status_code == 200
            assert (await c.get("/favicon.ico")).status_code == 200
            assert (await c.get("/static/assets/main-test1234.js")).status_code == 200
            assert records == []

            r_search = await c.get(
                "/text?q=%E8%8A%99%E5%AE%81%E5%A8%9C&locale=CHS&channel=REL&speaker=Paimon",
                headers={
                    "CF-Ray": "a70d92e9afe07f18-HKG",
                    "CF-IPCountry": "CN",
                    "CF-Connecting-IP": "203.0.113.10",
                    "Referer": "https://homodgcat.wiki/",
                    "User-Agent": "TestAgent/1.0",
                    **_IH,
                },
            )
            assert r_search.status_code == 200

            r_404 = await c.get("/wordpress")
            assert r_404.status_code == 404

            r_405 = await c.post("/health")
            assert r_405.status_code == 405

            r_400 = await c.get("/_internal/excel/content?table=Foo")
            assert r_400.status_code == 400
        finally:
            req_logger.removeHandler(handler)
            ls_logger.removeHandler(ls_handler)

    assert litestar_records == []
    assert len(records) == 4
    rec_search, rec_404, rec_405, rec_400 = records
    assert rec_search["event"] == "http_request"
    assert rec_search["level"] == "INFO"
    assert rec_search["method"] == "GET"
    assert rec_search["path"] == "/text"
    assert rec_search["status"] == 200
    assert rec_search["q"] == "芙宁娜"
    assert rec_search["speaker"] == "Paimon"
    assert rec_search["locale"] == "CHS"
    assert rec_search["channel"] == "REL"
    assert rec_search["query"] == "q=芙宁娜&locale=CHS&channel=REL&speaker=Paimon"
    assert rec_search["cf_ray"] == "a70d92e9afe07f18-HKG"
    assert rec_search["cf_country"] == "CN"
    assert rec_search["cf_ip"] == "203.0.113.10"
    assert rec_search["referer"] == "https://homodgcat.wiki/"
    assert rec_search["user_agent"] == "TestAgent/1.0"
    assert rec_search["is_inertia"] is True
    assert isinstance(rec_search["duration_ms"], float)

    assert (rec_404["path"], rec_404["status"], rec_404["level"]) == ("/wordpress", 404, "INFO")
    assert "query" not in rec_404 and "q" not in rec_404
    assert (rec_405["path"], rec_405["status"], rec_405["level"]) == ("/health", 405, "WARNING")
    assert (rec_400["path"], rec_400["status"], rec_400["level"], rec_400["query"]) == (
        "/_internal/excel/content",
        400,
        "WARNING",
        "table=Foo",
    )

    @get("/boom")
    async def _boom() -> str:
        raise ValueError("unexpected failure")

    err_app = Litestar(
        route_handlers=[_boom],
        logging_config=build_logging_config(level="INFO", json_logs=True),
    )
    async with AsyncTestClient(app=err_app) as ec:
        ls_logger.addHandler(ls_handler)
        try:
            assert (await ec.get("/boom")).status_code == 500
        finally:
            ls_logger.removeHandler(ls_handler)
    assert len(litestar_records) == 1
    assert litestar_records[0]["level"] == "ERROR"
    assert "/boom" in str(litestar_records[0]["message"])
    assert "ValueError: unexpected failure" in str(litestar_records[0]["exception"])
