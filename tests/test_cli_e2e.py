from __future__ import annotations

import http.server
import importlib
import json
import logging
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Mapping
from contextlib import closing
from functools import partial
from pathlib import Path
from shutil import copytree as cp
from typing import override

import msgspec
import pytest
from click.testing import CliRunner, Result

from homodgcat.bundle import archive, models
from homodgcat.bundle import manifest as mm
from homodgcat.cli import main
from homodgcat.config import loader
from homodgcat.config.models import REL_CURRENT_SOURCE_ID
from homodgcat.pipeline import builder as builder_mod
from homodgcat.pipeline.tantivy_writer import build_tantivy_indexes
from homodgcat.schemas.resolver import check_active_schemas, resolve_active_schemas
from homodgcat.sources.timeline import load_timeline

from . import _fixtures as fx
from . import _web_helpers as wh

type _WS = fx.SyntheticWorkspace
type _MP = pytest.MonkeyPatch
type _BP = tuple[Path, models.Manifest]
type _Obj = dict[str, object]
type _Env = dict[str, str] | None
_Z64, _ER = "0" * 64, fx.assert_raises
_DS: dict[str, object] = {"J": "--json", "B": "BadParameter", "U": "UsageError", "L": "--url"}
_DS |= {"M": "--manifest-sha256", "N": "--no-pin", "V": "ValueError"}
_ERR_TBL = """\
~J|~U||build ~J|~U||unpack ~J|MissingParameter||~J check --bogus|NoSuchOption||~J check --only \
bogus|~B||~J check --workers 0|~B||~J build bundle --workers 0|~B||~J pack --level 99|~B||~J \
serve --port 0|~B||~J serve --workers 0|~B||~J dev --vite-port 0|~B||-q check -v ~J|~U||~J serve \
--pin ~M ~A|~U||~J inspect --pin ~M ~A|~U||~J fetch --no-pin ~M ~A|~U||~J check --sources ~T|~B"""


def _run(r: CliRunner, *args: str | Path, code: int = 0, env: _Env = None) -> Result:
    res = r.invoke(main, [str(a) for a in args], env=env)
    assert res.exit_code == code, res.output
    return res


def _has(d: Mapping[str, object], **exp: object) -> None:
    assert all(d.get(k) == v for k, v in exp.items()), (d, exp)


def _jh(r: CliRunner, args: str, *, code: int = 0, env: _Env = None, **exp: object) -> _Obj:
    res = _run(r, *args.split(), "--json", code=code, env=env)
    d = msgspec.json.decode(res.stdout, type=_Obj)
    _has(d, **exp)
    return d


def _at(m: object, *ks: str) -> object:
    for k in ks:
        assert isinstance(m, dict)
        m = m[k]
    return m


def _out(r: CliRunner, args: str, o: str = "", e: str = "", c: int = 0) -> Result:
    res = _run(r, *args.split(), code=c)
    for t in o.split("|"):
        if t:
            assert (t[1:] not in res.stdout) if t[0] == "!" else (t in res.stdout)
    assert res.stderr == "" if e == "!" else all(t in res.stderr for t in e.split("|") if t)
    return res


def _jerrs(r: CliRunner, spec: str, *, code: int = 1, env: _Env = None, **sub: object) -> None:
    for row in spec.split("||"):
        a_s, *rest = row.split("|")
        c, et = (int(rest[0]), rest[1]) if len(rest) == 2 else (code, rest[0])
        args = [a.replace("~E", "").replace("~_", " ") for a in a_s.split()]
        for k, v in (_DS | sub).items():
            args = [a.replace(f"~{k}", str(v)) for a in args]
            et = et.replace(f"~{k}", str(v))
        res = _run(r, *(args if "--json" in args else [*args, "--json"]), code=c, env=env)
        assert c != 2 or res.stderr == ""
        _has(msgspec.json.decode(res.stdout, type=_Obj), ok=False, error_type=et)


def _assert_stats(p: _Obj, *, verbose: bool = False) -> None:
    mf, cnts = p["manifest"], p["counts"]
    assert isinstance(mf, dict) and isinstance(cnts, dict)
    assert "versions" not in mf and "counts" not in mf
    assert cnts["versions"] == 5 and cnts["distinct_texts"] > 0
    if verbose:
        vers = p["versions"]
        assert isinstance(vers, list) and "file_count" not in mf
        assert [v["label"] for v in vers] == ["0.9", "7.1", "7.2", "7.2.50", "7.2.51"]
        assert isinstance(mf["sha256"], dict) and mf["sha256"]
    else:
        assert "versions" not in p and "sha256" not in mf
        assert isinstance(mf["file_count"], int) and mf["file_count"] > 0


def _write_rel_ws(ws: Path, repo: Path, commits: dict[str, str]) -> None:
    reg = {REL_CURRENT_SOURCE_ID: {"kind": "git", "channel": "REL", "commits": commits}}
    fx.write_json(ws / "config/registry.json", reg)
    fx.write_json(ws / "sources.json", {REL_CURRENT_SOURCE_ID: str(repo)})


def test_cli_end_to_end(
    compiled_bundle_rel_beta: _BP,
    schema_cli_workspace: _WS,
    synthetic_workspace: _WS,
    tmp_path: Path,
    monkeypatch: _MP,
) -> None:
    r, ib, t, sws = CliRunner(), mm.inspect_bundle, tmp_path, schema_cli_workspace
    cmds = "check build pack unpack fetch inspect pin serve dev"
    assert set(main.commands) == set(cmds.split())
    h_o = "pipeline, bundle & web CLI.|--json|--quiet|--verbose|--version|" + cmds.replace(" ", "|")
    _out(r, "--help", h_o)
    _out(r, "build --help", "bundle|web")
    for sc, ks in (
        ("pack inspect pin serve dev", "HOMODGCAT_BUNDLE"),
        ("check|build bundle|pack", "--workers|HOMODGCAT_WORKERS"),
        ("unpack fetch inspect serve dev", "--manifest-sha256|HOMODGCAT_MANIFEST_SHA256"),
    ):
        for s in sc.split("|" if "|" in sc else None):
            _out(r, f"{s} --help", ks)
    ver = _run(r, "--version").stdout.strip()
    cmd = [sys.executable, "-m", "homodgcat", "--version"]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", check=False)
    assert ver.startswith("homodgcat ") and "bundle schema" not in ver
    assert proc.returncode == 0 and proc.stdout.strip() == ver, proc.stderr
    log = logging.getLogger("homodgcat")
    orig = (list(log.handlers), log.level, log.propagate)
    _jerrs(r, _ERR_TBL, code=2, A="a" * 64, T=t)
    assert (list(log.handlers), log.level, log.propagate) == orig
    monkeypatch.chdir(sws.root)
    eo = "Versions: 5 distinct (3 REL, 2 BETA)|[OK] rel-current|latest=7.2|supplementary|"
    eo += "[OK] schema 7.1:|[OK] schema 7.2:|[OK] schema 7.2.51 (mapping 7.2.5x):|[OK] "
    eo += "substitutions (active latest: 7.2, 7.2.51): 0 unmapped REALNAME IDs|!tier1="
    e1 = "Done in |[1/3] Checking data sources...|[2/3] Resolving and validating active schemas..."
    _out(r, "check", eo, f"{e1}|[3/3] Checking active substitutions...")
    _out(r, "check --only schemas -v", "tier1=")
    p = json.loads(_out(r, "check --json", e="!").stdout)
    _has(p["sources"], ok=True, distinct_versions=5, rel_versions=3, beta_versions=2)
    _has(p["substitutions"], ok=True, checked_versions=["7.2", "7.2.51"], unmapped_realnames=[])
    snaps = p["schemas"]["snapshots"]
    assert p["ok"] and p["schemas"]["ok"]
    assert all(s["tiers"] and not s["diagnostics"] for s in snaps)
    assert [s["snapshot_version"] for s in snaps] == ["7.1", "7.2", "7.2.51"]
    assert [s["mapping_version"] for s in snaps] == ["7.1", "7.2", "7.2.5x"]
    vs = json.loads(_out(r, "check --only schemas -v --json", e="completed in ").stdout)
    assert all(len(s["diagnostics"]) == s["fields"] for s in vs["schemas"]["snapshots"])
    for flg, has_s in (("substitutions", False), ("sources,substitutions", True)):
        rc_ = _jh(r, f"check --only {flg}", ok=True, schemas=None)
        assert _at(rc_, "substitutions", "ok")
        assert _at(rc_, "sources", "ok") if has_s else rc_["sources"] is None
    ro_p = sws.sources_rel_only_path
    _out(r, f"check --only sources --sources {ro_p}", "[SKIP] beta-primary|[SKIP] beta-readable")
    mp = _jh(r, f"check --sources {t / 'missing.json'}", code=1, ok=False, error_type="ConfigError")
    assert "homodgcat fetch" in str(mp["error"])
    monkeypatch.chdir(synthetic_workspace.root)
    env = {"HOMODGCAT_SOURCES": str(synthetic_workspace.sources_rel_only_path)}
    ep = _jh(r, "check --only sources", env=env, ok=True)
    es_ = _at(ep, "sources", "sources")
    assert _at(ep, "sources", "unconfigured") == ["beta-primary", "beta-readable"]
    assert isinstance(es_, list) and {i["id"] for i in es_} == {"cbt3", REL_CURRENT_SOURCE_ID}
    _jerrs(r, "check --only ~E|BadParameter||check --only ,|BadParameter", code=2)
    ro = _jh(r, "check --only sources --only substitutions", env=env, ok=True, schemas=None)
    assert _at(ro, "sources", "ok") and _at(ro, "substitutions", "ok")
    unm, repo = t / "unm", t / "unm/rel_repo"
    ecs = [("REL 7.1", {"TextMap/a.json": "{}"})]
    ecs += [(f"Extra commit {i}", {"TextMap/a.json": f'{{"k": {i}}}'}) for i in range(7)]
    shas = fx.make_git_repo(repo, ecs)
    _write_rel_ws(unm, repo, {"7.1": shas[0]})
    monkeypatch.chdir(unm)
    m_u = f"INFO: 7 newer unmapped commit(s) on HEAD:|{shas[-1]}|"
    _out(r, "check --only sources", f"{m_u}... and 2 more (re-run with -v or --json for full list)")
    _out(r, "check --only sources -v", f"{shas[1]}|!... and ")
    _out(r, "check --only schemas", "[FAIL] schema 7.1:", "Failed in ", c=1)
    pbs = _jh(r, "check --only schemas", code=1, ok=False)
    ss_ = _at(pbs, "schemas", "snapshots")
    assert not _at(pbs, "schemas", "ok") and isinstance(ss_, list) and not ss_[0]["ok"]
    assert ss_[0]["error"]
    _write_rel_ws(brk := t / "brk", repo, {"7.2": "deadbeef" * 5})
    monkeypatch.chdir(brk)
    _out(r, "check --only sources,schemas", "[FAIL] rel-current|  ERROR:", "Failed in ", c=1)
    pb = json.loads(_out(r, "check --only sources,schemas --json -q", e="!", c=1).stdout)
    assert not pb["ok"] and not pb["sources"]["ok"] and pb["schemas"] is None
    sp_rn = cp(sws.root, t / "rn_ws") / "config/substitutions.json"
    sd = json.loads(sp_rn.read_text("utf-8"))
    sd["placeholders"]["realnames"] = {"2": {"CHS": "小家伙", "EN": "Little Guy"}}
    fx.write_json(sp_rn, sd)
    monkeypatch.chdir(t / "rn_ws")
    msg_rn = "[FAIL] substitutions (active latest: 7.2, 7.2.51): 1 unmapped REALNAME ID(s)"
    _out(r, "check", f"{msg_rn}|REALNAME ID 1:", c=1)
    rj = _jh(r, "check", code=1, ok=False)
    ur = _at(rj, "substitutions", "unmapped_realnames")
    assert _at(rj, "sources", "ok") and _at(rj, "schemas", "ok")
    assert not _at(rj, "substitutions", "ok") and isinstance(ur, list) and len(ur) == 1
    assert ur[0]["id"] == "1" and ur[0]["count"] >= 2
    assert {s["locale"] for s in ur[0]["samples"]} == {"CHS", "EN"}
    be = _jh(r, f"build bundle --out {t / 'rn_b'}", code=1, ok=False, error_type="ValueError")
    assert "REALNAME" in str(be["error"]) and "1" in str(be["error"])
    ws = cp(sws.root, t / "ws")
    monkeypatch.chdir(ws)
    bdir, arc = ws / "dist/bundle", ws / "dist/bundle.tar.zst"
    bp = json.loads(_out(r, f"build bundle --out {bdir} --json", e="!").stdout)
    mf, esha = bp["manifest"], mm.compute_file_sha256(bdir / "manifest.json")
    sch = ["field_mappings_7.1.json", "field_mappings_7.2.5x.json", "field_mappings_7.2.json"]
    _has(bp, ok=True, manifest_sha256=esha, schema_files=sch)
    assert bp["schemas_size_bytes"] > 0 and not arc.exists()
    assert (mf["latest_rel"], mf["latest_beta"]) == ("7.2", "7.2.51")
    assert all((bdir / "schemas" / n).is_file() for n in sch) and ib(bdir).checksums_ok
    _assert_stats(bp)
    eb1 = "[1/6] Loading timeline...|[6/6] Writing manifest and checksums...|completed in |Done in "
    bpv = json.loads(_out(r, f"build bundle --out {bdir} --json -v", e=eb1).stdout)
    _assert_stats(bpv, verbose=True)
    rrb = _out(r, f"build bundle -o {bdir} -q", e="!")
    rsha = mm.compute_file_sha256(bdir / "manifest.json")
    o_s = "Built bundle:|versions:        5 (3 REL, 2 BETA)|schemas:         3 files|"
    assert all(s in rrb.stdout for s in f"{o_s}manifest_sha256: {rsha}".split("|"))
    _jerrs(r, "build bundle --sources ~M|ConfigError", M=t / "missing.json")
    _jh(r, f"pin {bdir} --verify", ok=True, manifest_sha256=rsha, changed=True)
    pin_p = ws / "config/manifest.sha256"
    assert loader.load_manifest_pin(pin_p) == rsha and pin_p.read_text("utf-8") == f"{rsha}\n"
    _jh(r, f"pin {bdir}", changed=False)
    pk = _jh(r, f"pack {bdir} --verify", ok=True, manifest_sha256=rsha, pin_status="matched")
    assert pk["archive_size_bytes"] == arc.stat().st_size
    assert Path(str(pk["archive_path"])) == arc.resolve()
    assert isinstance(pk["schema_files"], list) and len(pk["schema_files"]) == 3
    _jh(r, f"pin {arc}", manifest_sha256=rsha)
    anv = _jh(r, f"inspect {arc} --no-verify --pin", ok=True, checksums_ok=None)
    anm = anv["manifest"]
    assert (anv["manifest_sha256"], anv["pin_status"]) == (rsha, "matched")
    assert isinstance(anm, dict) and "sha256" not in anm and anm["file_count"] == mf["file_count"]
    af = _jh(r, f"inspect {arc} --pin -v", ok=True, checksums_ok=True, checksum_errors=[])
    afs = _at(af, "manifest", "sha256")
    assert isinstance(afs, dict) and len(afs) == mf["file_count"]
    a_s = f"Archive: {arc.resolve()}|anchors:         latest_rel=7.2|schemas:         3 files|"
    _out(r, f"inspect {arc} --pin", f"{a_s}checksums:       OK")
    ru = json.loads(_out(r, f"unpack {arc} {(dest := ws / 'unp')} --json", e="!").stdout)
    _has(ru, ok=True, manifest_sha256=rsha, files_verified=mf["file_count"])
    assert ib(dest).checksums_ok and (dest / "schemas/field_mappings_7.2.json").is_file()
    (cor := ws / "cor.tar.zst").write_bytes(b"not a valid zstd archive")
    (tr_ := ws / "tr.tar.zst").write_bytes(arc.read_bytes()[: len(arc.read_bytes()) // 2])
    us = "inspect ~A --no-verify ~M ~Z|~V||unpack ~A ~W/bp ~M ~Z|~V||unpack ~A ~D|FileExistsError||"
    us += "unpack ~C ~W/cd ~N|ZstdError||unpack ~T ~W/td ~N|EOFError||unpack ~A ~W/cu ~N ~M ~R|2|~U"
    _jerrs(r, us, A=arc, Z=_Z64, W=ws, D=dest, C=cor, T=tr_, R=rsha)
    loader.write_manifest_pin(_Z64, pin_p)
    _jerrs(r, "unpack ~A ~W/mm|ValueError", A=arc, W=ws)
    _jh(r, f"unpack {arc} {ws / 'up'} --no-pin", ok=True)
    loader.write_manifest_pin(rsha, pin_p)
    with wh.serve_directory(arc.parent) as (burl, paths):
        furl, fdir, karc = f"{burl}/{arc.name}", ws / "fetched", ws / "kept.tar.zst"
        f1 = _jh(r, f"fetch {fdir} --url {furl} --keep-archive {karc}", ok=True, downloaded=True)
        assert f1["pin_enforced"] and karc.is_file() and ib(fdir).checksums_ok and len(paths) == 1
        _jh(r, f"fetch {fdir} --url {furl}", ok=True, downloaded=False, manifest_sha256=rsha)
        assert len(paths) == 1
        (fdir / "data.sqlite").write_bytes(b"corrupted")
        _jerrs(r, "fetch ~F --url ~U|FileExistsError", F=fdir, U=furl)
        _jh(r, f"fetch {fdir} --url {furl} --overwrite", downloaded=True)
        assert ib(fdir).checksums_ok and len(paths) == 2
        _jh(r, f"fetch {fdir} --url {furl} --force", downloaded=True)
        assert len(paths) == 3
        _jh(r, f"fetch {ws / 'uf'} --url {furl} --no-pin", ok=True, pin_enforced=False)
        (sd := ws / "stale").mkdir()
        (sd / "manifest.json").write_text("{}", encoding="utf-8")
        bk = ws / "bad_kept.tar.zst"
        fs = "fetch ~I ~L ~U --keep-archive ~I/a.z|~V||fetch ~W/nf ~L ~B/404.z|HTTPError||"
        fs += "fetch ~S ~L ~U|FileExistsError||fetch ~W/bf ~L ~U ~M ~Z --keep-archive ~K|~V||"
        fs += "fetch ~W/bu ~L file:///etc/passwd|~V||fetch ~W/su ~L http://ex~_ample.com/a|~V"
        _jerrs(r, fs, I=ws / "bki", U=furl, W=ws, B=burl, S=sd, Z=_Z64, K=bk)
        assert not bk.exists() and _jh(r, f"fetch {sd} --url {furl} --overwrite", downloaded=True)

    class _Edge(http.server.BaseHTTPRequestHandler):
        @override
        def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
            _ = (code, size)

        def do_GET(self) -> None:
            rt = {"/r": (302, "Location", "ftp://e.com/b"), "/t": (200, "Content-Length", "1024")}
            if (h := rt.get(self.path)) is None:
                self.send_error(404)
            else:
                self.send_response(h[0])
                self.send_header(h[1], h[2])
                self.end_headers()
                if self.path == "/t":
                    self.wfile.write(b"short")

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Edge) as srv:
        (th := threading.Thread(target=srv.serve_forever, daemon=True)).start()
        try:
            es = "fetch ~W/rd --url ~H/r|ValueError||fetch ~W/td --url ~H/t|EOFError"
            _jerrs(r, es, W=ws, H=f"http://{srv.server_address[0]}:{srv.server_address[1]}")
        finally:
            srv.shutdown()
            th.join(timeout=5.0)
    rb = compiled_bundle_rel_beta[0]
    bsha = mm.compute_file_sha256(rb / "manifest.json")
    toks = f"""\
!{{|checksums:       OK|manifest_sha256: {bsha}|anchors:         latest_rel=7.2, \
previous_rel=7.1, latest_beta=7.2.51, previous_beta_base=7.2.50|versions:        5 (3 REL, 2 \
BETA)|effective_latest.rel:  textmap=7.2 readable=7.2 subtitle=7.2|effective_latest.beta: \
textmap=7.2.51 readable=7.2.50 subtitle=7.2.51|changelog.excel:|quests="""
    _out(r, f"inspect {rb}", toks)
    p = _jh(r, f"inspect {rb} --manifest-sha256 {bsha}", ok=True, checksums_ok=True)
    assert p["checksum_errors"] == [] and p["manifest_sha256"] == bsha
    _assert_stats(p)
    _assert_stats(_jh(r, f"inspect {rb} --manifest-sha256 {bsha} -v"), verbose=True)
    _jerrs(r, "inspect ~B --manifest-sha256 ~Z|ValueError", B=rb, Z=_Z64)
    _jh(r, f"inspect {rb} --no-verify", checksums_ok=None)
    cp(rb, (dws := t / "dws") / "dist/bundle")
    loader.write_manifest_pin(bsha, pin_d := dws / "config/manifest.sha256")
    monkeypatch.chdir(dws)
    _out(r, "inspect --no-verify --pin", "checksums:       skipped|(pin: matched)")
    loader.write_manifest_pin(_Z64, pin_d)
    _jerrs(r, "inspect --no-verify --pin|ValueError", env={"HOMODGCAT_MANIFEST_SHA256": bsha})
    pin_d.write_text("not-a-valid-pin\n", encoding="utf-8")
    _jh(r, "inspect --no-verify", ok=True, pin_status="invalid", pinned_sha256=None)
    (dws / "web").mkdir()
    monkeypatch.chdir(dws / "web")
    psub = _jh(r, f"pin {rb}", ok=True)
    assert Path(str(psub["pin_path"])) == pin_d.resolve()
    assert not (dws / "web/config/manifest.sha256").exists()
    assert loader.load_manifest_pin(pin_d) == bsha
    monkeypatch.chdir(t)
    ma = _jh(r, f"inspect {t / 'missing.tar.zst'}", code=1, error_type="FileNotFoundError")
    em = str(ma["error"])
    assert "Bundle or archive not found" in em and "manifest.json" not in em
    env_ok = {"HOMODGCAT_BUNDLE": str(rb), "HOMODGCAT_MANIFEST_SHA256": bsha}
    _jh(r, "inspect", env=env_ok, ok=True, checksums_ok=True, manifest_sha256=bsha)
    _jerrs(r, "inspect ~B|BadParameter", code=2, env={"HOMODGCAT_MANIFEST_SHA256": ""}, B=rb)
    for v_ in ("~E", "bad"):
        _jerrs(r, f"inspect ~B --manifest-sha256 {v_}|BadParameter", code=2, B=rb)
    tamp, cor_b = cp(rb, t / "tb"), cp(rb, t / "cb")
    (tamp / "data.sqlite").write_bytes((tamp / "data.sqlite").read_bytes() + b"tamper")
    _out(r, f"inspect {tamp} -q", "checksums:       FAILED|!texts:", "!", c=1)
    pb = _jh(r, f"inspect {tamp}", code=1, ok=False, checksums_ok=False, counts=None)
    assert "versions" not in pb and pb["checksum_errors"]
    (cor_b / "data.sqlite").write_bytes(b"not-a-sqlite-database")
    c_sp = "inspect ~N|FileNotFoundError||pack ~T --verify|ValueError||pin ~T --verify|ValueError||"
    _jerrs(r, f"{c_sp}inspect ~C --no-verify|DatabaseError", N=t / "no_b", T=tamp, C=cor_b)
    monkeypatch.chdir(sws.root)
    cli_m = importlib.import_module("homodgcat.cli.main")
    with monkeypatch.context() as mp:
        mp.setattr(cli_m, "read_sqlite_stats", lambda *_a, **_k: pytest.fail("must reuse stats"))
        pbg = _jh(r, f"build bundle --out {(bg := t / 'bg_b')} -v", ok=True)
        ev_, ec = mm.read_sqlite_stats(bg / "data.sqlite")
        assert isinstance(pbg["versions"], list) and ib(bg).checksums_ok
        assert [v["label"] for v in pbg["versions"]] == [v.label for v in ev_]
        assert _at(pbg, "counts", "distinct_texts") == ec.distinct_texts
        assert _at(pbg, "counts", "text_records") == ec.text_records
    cap: list[tuple[list[models.VersionRow], models.BundleCounts]] = []
    with monkeypatch.context() as mp:
        err_r = RuntimeError("simulated stage 3 failure")
        mp.setattr(builder_mod, "run_text_pipeline", lambda *_a, **_k: (_ for _ in ()).throw(err_r))
        fout = t / "fail_ov"
        bb = partial(builder_mod.build_bundle, out_dir=fout / "b", schemas_dir=sws.schemas_dir)
        bb = partial(bb, sources_path=ro_p, heap_size=15_000_000, num_threads=1)
        bb = partial(bb, async_dialogue_min_docs=1, on_stats=lambda v, c: cap.append((v, c)))
        _ER(RuntimeError, bb, match="simulated stage 3 failure")
        assert not cap and not fout.exists()
    for bw in ("0", "abc"):
        _jerrs(r, "build bundle|BadParameter", code=2, env={"HOMODGCAT_WORKERS": bw})
    c1 = _jh(r, "check --only schemas --workers 1", ok=True)
    assert c1 == _jh(r, "check --only schemas", env={"HOMODGCAT_WORKERS": "2"})
    o1, o3, ew3 = t / "w1", t / "w3", {"HOMODGCAT_WORKERS": "3"}
    p1 = _jh(r, f"build bundle --out {o1} --workers 1 -v", env=ew3, ok=True)
    p3 = _jh(r, f"build bundle --out {o3} -v", env=ew3, ok=True)
    assert _at(p1, "counts", "dialogue") and p1["counts"] == p3["counts"]
    assert p1["versions"] == p3["versions"] and ib(o1).checksums_ok and ib(o3).checksums_ok
    sq = sqlite3.connect
    with closing(sq(o1 / "data.sqlite")) as s1, closing(sq(o3 / "data.sqlite")) as s3:
        assert list(s1.iterdump()) == list(s3.iterdump())
    with load_timeline(sws.sources_path, registry_path=sws.registry_path) as tl:
        assert set(resolve_active_schemas(tl, max_workers=1)) == {"7.1", "7.2", "7.2.5x"}
        assert check_active_schemas(tl, max_workers=1).ok
        for fn in (resolve_active_schemas, check_active_schemas):
            _ER(ValueError, fn, tl, max_workers=0, match="workers must be >= 1")
    sql1 = o1 / "data.sqlite"
    t1 = build_tantivy_indexes(t / "t1", sql1, heap_size=15_000_000, max_workers=1)
    assert t1 == build_tantivy_indexes(t / "t2", sql1, heap_size=15_000_000, max_workers=2)
    _ER(ValueError, build_tantivy_indexes, t / "t1", sql1, max_workers=0, match=">= 1")
    _ER(ValueError, mm.collect_bundle_checksums, o1, max_workers=0, match=">= 1")
    _ER(ValueError, archive.stage_bundle_archive, o1, t / "b.tar.zst", nb_workers=-1, match=">= 0")
    assert archive.pack_bundle(o1, t / "direct.tar.zst", level=1).is_file()
