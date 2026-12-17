from __future__ import annotations

import functools
import http.server
import importlib
import json
import logging
import shutil
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Generator, Sequence
from contextlib import closing, contextmanager
from pathlib import Path
from typing import override

import pytest
from click.testing import CliRunner, Result

from homodgcat.bundle.archive import pack_bundle, stage_bundle_archive
from homodgcat.bundle.manifest import (
    collect_bundle_checksums,
    compute_file_sha256,
    inspect_bundle,
    read_sqlite_stats,
)
from homodgcat.bundle.models import BundleCounts, Manifest, VersionRow
from homodgcat.cli import main
from homodgcat.config.loader import load_manifest_pin, write_manifest_pin
from homodgcat.config.models import REL_CURRENT_SOURCE_ID
from homodgcat.pipeline import builder as builder_mod
from homodgcat.pipeline.builder import build_bundle
from homodgcat.pipeline.tantivy_writer import build_tantivy_indexes
from homodgcat.schemas.resolver import check_active_schemas, resolve_active_schemas
from homodgcat.sources.timeline import load_timeline

from ._fixtures import SyntheticWorkspace, make_git_repo, write_json

type _Workspace = SyntheticWorkspace
type _MonkeyPatch = pytest.MonkeyPatch
type _BundlePair = tuple[Path, Manifest]


def _run(
    runner: CliRunner, args: Sequence[str], code: int = 0, env: dict[str, str] | None = None
) -> Result:
    res = runner.invoke(main, list(args), env=env)
    assert res.exit_code == code, res.output
    return res


def _jerr(runner: CliRunner, args: Sequence[str], code: int, err_type: str) -> None:
    p = json.loads(_run(runner, args, code=code).stdout)
    assert (p["ok"], p["error_type"]) == (False, err_type)


def _assert_stats(p: dict[str, object], *, verbose: bool = False) -> None:
    mf, cnts = p["manifest"], p["counts"]
    assert isinstance(mf, dict) and isinstance(cnts, dict)
    assert "versions" not in mf and "counts" not in mf
    assert cnts["versions"] == 5 and cnts["distinct_texts"] > 0
    if verbose:
        vers = p["versions"]
        assert isinstance(vers, list)
        assert [v["label"] for v in vers] == ["0.9", "7.1", "7.2", "7.2.50", "7.2.51"]
        assert isinstance(mf["sha256"], dict) and mf["sha256"]
        assert "file_count" not in mf
    else:
        assert "versions" not in p
        assert "sha256" not in mf
        assert isinstance(mf["file_count"], int) and mf["file_count"] > 0


def _write_rel_ws(ws: Path, repo: Path, commits: dict[str, str]) -> None:
    reg = {REL_CURRENT_SOURCE_ID: {"kind": "git", "channel": "REL", "commits": commits}}
    write_json(ws / "config/registry.json", reg)
    write_json(ws / "sources.json", {REL_CURRENT_SOURCE_ID: str(repo)})


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    @override
    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        _ = (code, size)


@contextmanager
def _serve_directory(directory: Path) -> Generator[tuple[str, list[str]]]:
    requests: list[str] = []

    class _TrackingHandler(_QuietHandler):
        @override
        def do_GET(self) -> None:
            requests.append(self.path)
            super().do_GET()

    handler = functools.partial(_TrackingHandler, directory=str(directory))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address[:2]
        yield f"http://{host}:{port}", requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)


class TestCliEndToEnd:
    def test_root_help_version_and_module_entrypoint(self) -> None:
        r = CliRunner()
        res = _run(r, ["--help"])
        assert "pipeline, bundle & web CLI." in res.stdout
        expected_cmds = {
            "check",
            "build",
            "pack",
            "unpack",
            "fetch",
            "inspect",
            "pin",
            "serve",
            "dev",
        }
        assert set(main.commands) == expected_cmds
        toks = ("--json", "--quiet", "--verbose", "--version", *expected_cmds)
        assert all(tok in res.stdout for tok in toks)
        build_help = _run(r, ["build", "--help"]).stdout
        assert "bundle" in build_help and "web" in build_help
        for subcmd in ("pack", "inspect", "pin", "serve", "dev"):
            assert "HOMODGCAT_BUNDLE" in _run(r, [subcmd, "--help"]).stdout
        for subcmd in (["check"], ["build", "bundle"], ["pack"]):
            sub_help = _run(r, [*subcmd, "--help"]).stdout
            assert "--workers" in sub_help and "HOMODGCAT_WORKERS" in sub_help
        for subcmd in ("unpack", "fetch", "inspect", "serve", "dev"):
            sub_help = _run(r, [subcmd, "--help"]).stdout
            assert "--manifest-sha256" in sub_help and "HOMODGCAT_MANIFEST_SHA256" in sub_help
        ver_out = _run(r, ["--version"]).stdout.strip()
        assert ver_out.startswith("homodgcat ") and "bundle schema" not in ver_out
        cmd = [sys.executable, "-m", "homodgcat", "--version"]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", check=False)
        assert proc.returncode == 0 and proc.stdout.strip() == ver_out, proc.stderr

    def test_json_usage_errors_and_logger_restoration(self, tmp_path: Path) -> None:
        r, log = CliRunner(), logging.getLogger("homodgcat")
        orig = (list(log.handlers), log.level, log.propagate)
        for args, et in (
            (["--json"], "UsageError"),
            (["build", "--json"], "UsageError"),
            (["unpack", "--json"], "MissingParameter"),
            (["--json", "check", "--bogus"], "NoSuchOption"),
            (["--json", "check", "--only", "bogus"], "BadParameter"),
            (["--json", "check", "--sources", str(tmp_path)], "BadParameter"),
            (["--json", "check", "--workers", "0"], "BadParameter"),
            (["--json", "build", "bundle", "--workers", "0"], "BadParameter"),
            (["--json", "pack", "--level", "99"], "BadParameter"),
            (["--json", "serve", "--port", "0"], "BadParameter"),
            (["--json", "serve", "--workers", "0"], "BadParameter"),
            (["--json", "serve", "--pin", "--manifest-sha256", "a" * 64], "UsageError"),
            (["--json", "inspect", "--pin", "--manifest-sha256", "a" * 64], "UsageError"),
            (["--json", "fetch", "--no-pin", "--manifest-sha256", "a" * 64], "UsageError"),
            (["--json", "dev", "--vite-port", "0"], "BadParameter"),
            (["-q", "check", "-v", "--json"], "UsageError"),
        ):
            _jerr(r, args, 2, et)
        assert (list(log.handlers), log.level, log.propagate) == orig

    def test_check_sources_schemas_substitutions_and_missing_sources_hint(
        self, schema_cli_workspace: _Workspace, tmp_path: Path, monkeypatch: _MonkeyPatch
    ) -> None:
        r = CliRunner()
        monkeypatch.chdir(schema_cli_workspace.root)
        txt = _run(r, ["check"])
        exp_out = [
            "Versions: 5 distinct (3 REL, 2 BETA)",
            "[OK] rel-current",
            "latest=7.2",
            "supplementary",
            "[OK] schema 7.1:",
            "[OK] schema 7.2:",
            "[OK] schema 7.2.51 (mapping 7.2.5x):",
            "[OK] substitutions (active latest: 7.2, 7.2.51): 0 unmapped REALNAME IDs",
        ]
        assert all(s in txt.stdout for s in exp_out) and "Done in " in txt.stderr
        assert "tier1=" not in txt.stdout
        assert "[1/3] Checking data sources..." in txt.stderr
        assert "[2/3] Resolving and validating active schemas..." in txt.stderr
        assert "[3/3] Checking active substitutions..." in txt.stderr

        txt_v = _run(r, ["check", "--only", "schemas", "-v"])
        assert "tier1=" in txt_v.stdout

        rcj = _run(r, ["check", "--json"])
        assert rcj.stderr == ""
        p = json.loads(rcj.stdout)
        assert (
            p["ok"],
            p["sources"]["ok"],
            p["sources"]["distinct_versions"],
            p["sources"]["rel_versions"],
            p["sources"]["beta_versions"],
            p["schemas"]["ok"],
            p["substitutions"]["ok"],
        ) == (True, True, 5, 3, 2, True, True)
        assert p["substitutions"]["checked_versions"] == ["7.2", "7.2.51"]
        assert p["substitutions"]["unmapped_realnames"] == []
        snaps = p["schemas"]["snapshots"]
        assert [s["snapshot_version"] for s in snaps] == ["7.1", "7.2", "7.2.51"]
        assert [s["mapping_version"] for s in snaps] == ["7.1", "7.2", "7.2.5x"]
        assert all(s["tiers"] and s["diagnostics"] == [] for s in snaps)

        rv = _run(r, ["check", "--only", "schemas", "-v", "--json"])
        vsnaps = json.loads(rv.stdout)["schemas"]["snapshots"]
        assert "completed in " in rv.stderr
        assert all(len(s["diagnostics"]) == s["fields"] for s in vsnaps)

        rsub = json.loads(_run(r, ["check", "--only", "substitutions", "--json"]).stdout)
        assert rsub["ok"] is True and rsub["sources"] is None and rsub["schemas"] is None
        assert rsub["substitutions"]["ok"] is True

        rcombo = json.loads(_run(r, ["check", "--only", "sources,substitutions", "--json"]).stdout)
        assert rcombo["ok"] is True and rcombo["sources"]["ok"] is True
        assert rcombo["schemas"] is None and rcombo["substitutions"]["ok"] is True

        ro = str(schema_cli_workspace.sources_rel_only_path)
        rr = _run(r, ["check", "--only", "sources", "--sources", ro])
        assert "[SKIP] beta-primary" in rr.stdout and "[SKIP] beta-readable" in rr.stdout

        missing_res = _run(
            r, ["--json", "check", "--sources", str(tmp_path / "missing.json")], code=1
        )
        missing_payload = json.loads(missing_res.stdout)
        assert (missing_payload["ok"], missing_payload["error_type"]) == (False, "ConfigError")
        assert "homodgcat fetch" in missing_payload["error"]

    def test_check_unmapped_sha_truncation_and_broken_sources_and_schemas(
        self, tmp_path: Path, monkeypatch: _MonkeyPatch
    ) -> None:
        r, unmapped = CliRunner(), tmp_path / "unmapped_ws"
        repo = unmapped / "rel_repo"
        commits = [("REL 7.1", {"TextMap/a.json": "{}"})] + [
            (f"Extra commit {i}", {"TextMap/a.json": f'{{"k": {i}}}'}) for i in range(7)
        ]
        shas = make_git_repo(repo, commits)
        _write_rel_ws(unmapped, repo, {"7.1": shas[0]})
        monkeypatch.chdir(unmapped)
        ru = _run(r, ["check", "--only", "sources"])
        assert "INFO: 7 newer unmapped commit(s) on HEAD:" in ru.stdout
        assert shas[-1] in ru.stdout
        assert "... and 2 more (re-run with -v or --json for full list)" in ru.stdout
        ruv = _run(r, ["check", "--only", "sources", "-v"])
        assert shas[1] in ruv.stdout and "... and " not in ruv.stdout
        rbs = _run(r, ["check", "--only", "schemas"], code=1)
        assert "[FAIL] schema 7.1:" in rbs.stdout and "Failed in " in rbs.stderr
        pbs = json.loads(_run(r, ["check", "--only", "schemas", "--json"], code=1).stdout)
        s0 = pbs["schemas"]["snapshots"][0]
        assert (pbs["ok"], pbs["schemas"]["ok"], s0["ok"]) == (False, False, False) and s0["error"]
        broken = tmp_path / "broken_ws"
        _write_rel_ws(broken, repo, {"7.2": "deadbeef" * 5})
        monkeypatch.chdir(broken)
        bt = _run(r, ["check", "--only", "sources,schemas"], code=1)
        assert "[FAIL] rel-current" in bt.stdout and "  ERROR:" in bt.stdout
        assert "Failed in " in bt.stderr
        bj = _run(r, ["check", "--only", "sources,schemas", "--json", "-q"], code=1)
        pb = json.loads(bj.stdout)
        assert bj.stderr == "" and pb["ok"] is False and pb["sources"]["ok"] is False
        assert pb["schemas"] is None

    def test_build_bundle_pin_pack_unpack_and_fetch_roundtrip(
        self, schema_cli_workspace: _Workspace, tmp_path: Path, monkeypatch: _MonkeyPatch
    ) -> None:
        r = CliRunner()
        ws_copy = tmp_path / "ws"
        shutil.copytree(schema_cli_workspace.root, ws_copy)
        monkeypatch.chdir(ws_copy)

        bdir = ws_copy / "dist/bundle"
        rb = _run(r, ["build", "bundle", "--out", str(bdir), "--json"])
        assert rb.stderr == ""
        bp = json.loads(rb.stdout)
        mf = bp["manifest"]
        expected_sha = compute_file_sha256(bdir / "manifest.json")
        assert (
            bp["ok"] is True
            and bp["manifest_sha256"] == expected_sha
            and bp["schema_files"]
            == [
                "field_mappings_7.1.json",
                "field_mappings_7.2.5x.json",
                "field_mappings_7.2.json",
            ]
            and bp["schemas_size_bytes"] > 0
            and not (ws_copy / "dist/bundle.tar.zst").exists()
        )
        assert (mf["latest_rel"], mf["latest_beta"]) == ("7.2", "7.2.51")
        _assert_stats(bp)
        assert all((bdir / "schemas" / name).is_file() for name in bp["schema_files"])
        assert inspect_bundle(bdir).checksums_ok is True

        rbv = _run(r, ["build", "bundle", "--out", str(bdir), "--json", "-v"])
        for stage in (
            "[1/6] Loading timeline...",
            "[6/6] Writing manifest and checksums...",
            "completed in ",
            "Done in ",
        ):
            assert stage in rbv.stderr
        bpv = json.loads(rbv.stdout)
        assert bpv["ok"] is True
        _assert_stats(bpv, verbose=True)

        rrb = _run(r, ["build", "bundle", "-o", str(bdir), "-q"])
        rebuilt_sha = compute_file_sha256(bdir / "manifest.json")
        assert (
            rrb.stderr == ""
            and "Built bundle:" in rrb.stdout
            and "versions:        5 (3 REL, 2 BETA)" in rrb.stdout
            and "schemas:         3 files" in rrb.stdout
            and f"manifest_sha256: {rebuilt_sha}" in rrb.stdout
        )
        _jerr(
            r,
            ["build", "bundle", "--sources", str(tmp_path / "missing.json"), "--json"],
            1,
            "ConfigError",
        )

        pin_res = json.loads(_run(r, ["pin", str(bdir), "--verify", "--json"]).stdout)
        assert (
            pin_res["ok"],
            pin_res["manifest_sha256"],
            pin_res["changed"],
        ) == (True, rebuilt_sha, True)
        assert load_manifest_pin(ws_copy / "config/manifest.sha256") == rebuilt_sha
        assert (ws_copy / "config/manifest.sha256").read_text(
            encoding="utf-8"
        ) == f"{rebuilt_sha}\n"

        pin_repeat = json.loads(_run(r, ["pin", str(bdir), "--json"]).stdout)
        assert (pin_repeat["ok"], pin_repeat["changed"]) == (True, False)

        pack_res = json.loads(_run(r, ["pack", str(bdir), "--verify", "--json"]).stdout)
        arc = ws_copy / "dist/bundle.tar.zst"
        assert (
            pack_res["ok"] is True
            and Path(pack_res["archive_path"]) == arc.resolve()
            and pack_res["archive_size_bytes"] == arc.stat().st_size
            and pack_res["manifest_sha256"] == rebuilt_sha
            and pack_res["pin_status"] == "matched"
            and len(pack_res["schema_files"]) == 3
        )

        pin_from_arc = json.loads(_run(r, ["pin", str(arc), "--json"]).stdout)
        assert (pin_from_arc["ok"], pin_from_arc["manifest_sha256"]) == (True, rebuilt_sha)

        arc_nv = json.loads(_run(r, ["inspect", str(arc), "--no-verify", "--pin", "--json"]).stdout)
        assert (
            arc_nv["ok"],
            arc_nv["checksums_ok"],
            arc_nv["manifest_sha256"],
            arc_nv["pin_status"],
            arc_nv["manifest"]["file_count"],
        ) == (True, None, rebuilt_sha, "matched", mf["file_count"])
        assert "sha256" not in arc_nv["manifest"]

        arc_full = json.loads(_run(r, ["inspect", str(arc), "--pin", "-v", "--json"]).stdout)
        assert (arc_full["ok"], arc_full["checksums_ok"], arc_full["checksum_errors"]) == (
            True,
            True,
            [],
        )
        assert len(arc_full["manifest"]["sha256"]) == mf["file_count"]
        arc_txt = _run(r, ["inspect", str(arc), "--pin"])
        assert f"Archive: {arc.resolve()}" in arc_txt.stdout
        assert "anchors:         latest_rel=7.2" in arc_txt.stdout
        assert "schemas:         3 files" in arc_txt.stdout
        assert "checksums:       OK" in arc_txt.stdout

        _jerr(
            r,
            ["inspect", str(arc), "--no-verify", "--manifest-sha256", "0" * 64, "--json"],
            1,
            "ValueError",
        )

        dest = ws_copy / "unpacked_bundle"
        ru = _run(r, ["unpack", str(arc), str(dest), "--json"])
        assert ru.stderr == ""
        up = json.loads(ru.stdout)
        assert (up["ok"], up["manifest_sha256"], up["files_verified"]) == (
            True,
            rebuilt_sha,
            mf["file_count"],
        )
        assert inspect_bundle(dest).checksums_ok is True
        assert (dest / "schemas/field_mappings_7.2.json").is_file()

        _jerr(
            r,
            [
                "unpack",
                str(arc),
                str(ws_copy / "bad_pin_dest"),
                "--manifest-sha256",
                "0" * 64,
                "--json",
            ],
            1,
            "ValueError",
        )
        _jerr(r, ["unpack", str(arc), str(dest), "--json"], 1, "FileExistsError")

        write_manifest_pin("0" * 64, ws_copy / "config/manifest.sha256")
        _jerr(r, ["unpack", str(arc), str(ws_copy / "mismatch_dest"), "--json"], 1, "ValueError")
        unpinned_unpack = json.loads(
            _run(
                r, ["unpack", str(arc), str(ws_copy / "unpinned_dest"), "--no-pin", "--json"]
            ).stdout
        )
        assert unpinned_unpack["ok"] is True
        write_manifest_pin(rebuilt_sha, ws_copy / "config/manifest.sha256")

        corrupt = ws_copy / "corrupt.tar.zst"
        corrupt.write_bytes(b"not a valid zstd archive")
        _jerr(
            r,
            ["unpack", str(corrupt), str(ws_copy / "corrupt_dest"), "--no-pin", "--json"],
            1,
            "ZstdError",
        )
        truncated = ws_copy / "truncated.tar.zst"
        arc_bytes = arc.read_bytes()
        truncated.write_bytes(arc_bytes[: len(arc_bytes) // 2])
        _jerr(
            r,
            ["unpack", str(truncated), str(ws_copy / "trunc_dest"), "--no-pin", "--json"],
            1,
            "EOFError",
        )

        with _serve_directory(arc.parent) as (base_url, served_paths):
            fetch_url = f"{base_url}/{arc.name}"
            fetched_dir = ws_copy / "fetched_bundle"
            keep_arc = ws_copy / "kept.tar.zst"

            f1 = json.loads(
                _run(
                    r,
                    [
                        "fetch",
                        str(fetched_dir),
                        "--url",
                        fetch_url,
                        "--keep-archive",
                        str(keep_arc),
                        "--json",
                    ],
                ).stdout
            )
            assert (f1["ok"], f1["downloaded"], f1["manifest_sha256"], f1["pin_enforced"]) == (
                True,
                True,
                rebuilt_sha,
                True,
            )
            assert keep_arc.is_file() and inspect_bundle(fetched_dir).checksums_ok is True
            assert len(served_paths) == 1

            f2 = json.loads(
                _run(r, ["fetch", str(fetched_dir), "--url", fetch_url, "--json"]).stdout
            )
            assert (f2["ok"], f2["downloaded"], f2["manifest_sha256"], f2["pin_enforced"]) == (
                True,
                False,
                rebuilt_sha,
                True,
            )
            assert len(served_paths) == 1

            (fetched_dir / "data.sqlite").write_bytes(b"corrupted-local-sqlite")
            _jerr(
                r,
                ["fetch", str(fetched_dir), "--url", fetch_url, "--json"],
                1,
                "FileExistsError",
            )
            f_repaired = json.loads(
                _run(
                    r,
                    ["fetch", str(fetched_dir), "--url", fetch_url, "--overwrite", "--json"],
                ).stdout
            )
            assert (f_repaired["ok"], f_repaired["downloaded"]) == (True, True)
            assert inspect_bundle(fetched_dir).checksums_ok is True
            assert len(served_paths) == 2

            f3 = json.loads(
                _run(
                    r,
                    ["fetch", str(fetched_dir), "--url", fetch_url, "--force", "--json"],
                ).stdout
            )
            assert (f3["ok"], f3["downloaded"]) == (True, True)
            assert len(served_paths) == 3

            f_unpinned = json.loads(
                _run(
                    r,
                    [
                        "fetch",
                        str(ws_copy / "unpinned_fetch"),
                        "--url",
                        fetch_url,
                        "--no-pin",
                        "--json",
                    ],
                ).stdout
            )
            assert (f_unpinned["ok"], f_unpinned["pin_enforced"]) == (True, False)

            _jerr(
                r,
                [
                    "fetch",
                    str(ws_copy / "bad_keep_inside"),
                    "--url",
                    fetch_url,
                    "--keep-archive",
                    str(ws_copy / "bad_keep_inside" / "a.tar.zst"),
                    "--json",
                ],
                1,
                "ValueError",
            )
            _jerr(
                r,
                [
                    "fetch",
                    str(ws_copy / "not_found_dest"),
                    "--url",
                    f"{base_url}/404.tar.zst",
                    "--json",
                ],
                1,
                "HTTPError",
            )

            stale_dir = ws_copy / "stale_bundle"
            stale_dir.mkdir()
            (stale_dir / "manifest.json").write_text("{}", encoding="utf-8")
            _jerr(r, ["fetch", str(stale_dir), "--url", fetch_url, "--json"], 1, "FileExistsError")
            f_ov = json.loads(
                _run(
                    r,
                    ["fetch", str(stale_dir), "--url", fetch_url, "--overwrite", "--json"],
                ).stdout
            )
            assert (f_ov["ok"], f_ov["downloaded"]) == (True, True)

            bad_keep = ws_copy / "bad_kept.tar.zst"
            _jerr(
                r,
                [
                    "fetch",
                    str(ws_copy / "bad_fetch"),
                    "--url",
                    fetch_url,
                    "--manifest-sha256",
                    "0" * 64,
                    "--keep-archive",
                    str(bad_keep),
                    "--json",
                ],
                1,
                "ValueError",
            )
            assert not bad_keep.exists()

        _jerr(
            r,
            ["fetch", str(ws_copy / "bad_url"), "--url", "file:///etc/passwd", "--json"],
            1,
            "ValueError",
        )
        _jerr(
            r,
            ["fetch", str(ws_copy / "space_url"), "--url", "http://ex ample.com/a", "--json"],
            1,
            "ValueError",
        )
        _jerr(
            r,
            [
                "unpack",
                str(arc),
                str(ws_copy / "conflict_unpack"),
                "--no-pin",
                "--manifest-sha256",
                rebuilt_sha,
                "--json",
            ],
            2,
            "UsageError",
        )

        class _EdgeHttpHandler(_QuietHandler):
            @override
            def do_GET(self) -> None:
                if self.path == "/redirect-ftp":
                    self.send_response(302)
                    self.send_header("Location", "ftp://example.com/bundle.tar.zst")
                    self.end_headers()
                    return
                if self.path == "/truncated":
                    self.send_response(200)
                    self.send_header("Content-Length", "1024")
                    self.end_headers()
                    self.wfile.write(b"short")
                    return
                self.send_error(404)

        edge_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _EdgeHttpHandler)
        edge_thread = threading.Thread(target=edge_srv.serve_forever, daemon=True)
        edge_thread.start()
        try:
            ehost, eport = edge_srv.server_address[:2]
            ebase = f"http://{ehost}:{eport}"
            _jerr(
                r,
                ["fetch", str(ws_copy / "redir_dest"), "--url", f"{ebase}/redirect-ftp", "--json"],
                1,
                "ValueError",
            )
            _jerr(
                r,
                ["fetch", str(ws_copy / "trunc_dest"), "--url", f"{ebase}/truncated", "--json"],
                1,
                "EOFError",
            )
        finally:
            edge_srv.shutdown()
            edge_srv.server_close()
            edge_thread.join(timeout=5.0)

    def test_inspect_positional_default_envvar_pin_and_tampered(
        self, compiled_bundle_rel_beta: _BundlePair, tmp_path: Path, monkeypatch: _MonkeyPatch
    ) -> None:
        bdir, r = compiled_bundle_rel_beta[0], CliRunner()
        expected_sha = compute_file_sha256(bdir / "manifest.json")
        txt = _run(r, ["inspect", str(bdir)])
        assert "checksums:       OK" in txt.stdout and "{" not in txt.stdout
        assert f"manifest_sha256: {expected_sha}" in txt.stdout
        assert (
            "anchors:         latest_rel=7.2, previous_rel=7.1, "
            "latest_beta=7.2.51, previous_beta_base=7.2.50" in txt.stdout
        )
        for lbl in (
            "versions:        5 (3 REL, 2 BETA)",
            "effective_latest.rel:  textmap=7.2 readable=7.2 subtitle=7.2",
            "effective_latest.beta: textmap=7.2.51 readable=7.2.51 subtitle=7.2.51",
            "changelog.excel:",
            "quests=",
        ):
            assert lbl in txt.stdout

        p = json.loads(
            _run(r, ["inspect", str(bdir), "--manifest-sha256", expected_sha, "--json"]).stdout
        )
        assert (p["ok"], p["checksums_ok"], p["checksum_errors"], p["manifest_sha256"]) == (
            True,
            True,
            [],
            expected_sha,
        )
        _assert_stats(p)
        pv = json.loads(
            _run(
                r, ["inspect", str(bdir), "--manifest-sha256", expected_sha, "-v", "--json"]
            ).stdout
        )
        _assert_stats(pv, verbose=True)
        _jerr(
            r,
            ["inspect", str(bdir), "--manifest-sha256", "0" * 64, "--json"],
            1,
            "ValueError",
        )
        ps = json.loads(_run(r, ["inspect", str(bdir), "--no-verify", "--json"]).stdout)
        assert (ps["ok"], ps["checksums_ok"]) == (True, None)

        dws = tmp_path / "default_inspect_ws"
        shutil.copytree(bdir, dws / "dist/bundle")
        write_manifest_pin(expected_sha, dws / "config/manifest.sha256")
        monkeypatch.chdir(dws)
        matched_out = _run(r, ["inspect", "--no-verify", "--pin"]).stdout
        assert "checksums:       skipped" in matched_out and "(pin: matched)" in matched_out

        write_manifest_pin("0" * 64, dws / "config/manifest.sha256")
        override_attempt = _run(
            r,
            ["inspect", "--no-verify", "--pin", "--json"],
            code=1,
            env={"HOMODGCAT_MANIFEST_SHA256": expected_sha},
        )
        override_payload = json.loads(override_attempt.stdout)
        assert (override_payload["ok"], override_payload["error_type"]) == (False, "ValueError")

        (dws / "config/manifest.sha256").write_text("not-a-valid-pin\n", encoding="utf-8")
        inv_pin = json.loads(_run(r, ["inspect", "--no-verify", "--json"]).stdout)
        assert (inv_pin["ok"], inv_pin["pin_status"], inv_pin["pinned_sha256"]) == (
            True,
            "invalid",
            None,
        )

        (dws / "web").mkdir()
        monkeypatch.chdir(dws / "web")
        pin_from_sub = json.loads(_run(r, ["pin", str(bdir), "--json"]).stdout)
        assert pin_from_sub["ok"] is True
        assert Path(pin_from_sub["pin_path"]) == (dws / "config/manifest.sha256").resolve()
        assert not (dws / "web/config/manifest.sha256").exists()
        assert load_manifest_pin(dws / "config/manifest.sha256") == expected_sha

        monkeypatch.chdir(tmp_path)
        missing_arc = _run(r, ["inspect", str(tmp_path / "missing.tar.zst"), "--json"], code=1)
        missing_payload = json.loads(missing_arc.stdout)
        assert missing_payload["error_type"] == "FileNotFoundError"
        assert "Bundle or archive not found" in missing_payload["error"]
        assert "manifest.json" not in missing_payload["error"]

        env = {"HOMODGCAT_BUNDLE": str(bdir), "HOMODGCAT_MANIFEST_SHA256": expected_sha}
        pe = json.loads(_run(r, ["inspect", "--json"], env=env).stdout)
        assert (pe["ok"], pe["checksums_ok"], pe["manifest_sha256"]) == (True, True, expected_sha)

        res_ie = _run(
            r,
            ["inspect", str(bdir), "--json"],
            code=2,
            env={"HOMODGCAT_MANIFEST_SHA256": ""},
        )
        assert res_ie.stderr == ""
        assert (json.loads(res_ie.stdout)["ok"], json.loads(res_ie.stdout)["error_type"]) == (
            False,
            "BadParameter",
        )
        for bad_val in ("", "bad"):
            res_ib = _run(r, ["inspect", str(bdir), "--manifest-sha256", bad_val, "--json"], code=2)
            assert res_ib.stderr == ""
            p_ib = json.loads(res_ib.stdout)
            assert (p_ib["ok"], p_ib["error_type"]) == (False, "BadParameter")

        _jerr(r, ["inspect", str(tmp_path / "no_such_bundle"), "--json"], 1, "FileNotFoundError")
        tamp, corrupt = tmp_path / "tampered_bundle", tmp_path / "corrupt_bundle"
        shutil.copytree(bdir, tamp)
        (tamp / "data.sqlite").write_bytes((tamp / "data.sqlite").read_bytes() + b"tamper")
        bt = _run(r, ["inspect", str(tamp), "-q"], code=1)
        assert "checksums:       FAILED" in bt.stdout and "texts:" not in bt.stdout
        assert bt.stderr == ""
        pb = json.loads(_run(r, ["inspect", str(tamp), "--json"], code=1).stdout)
        assert pb["ok"] is False and pb["checksums_ok"] is False
        assert pb["counts"] is None and "versions" not in pb and pb["checksum_errors"]
        _jerr(r, ["pack", str(tamp), "--verify", "--json"], 1, "ValueError")
        _jerr(r, ["pin", str(tamp), "--verify", "--json"], 1, "ValueError")

        shutil.copytree(bdir, corrupt)
        (corrupt / "data.sqlite").write_bytes(b"not-a-sqlite-database")
        _jerr(r, ["inspect", str(corrupt), "--no-verify", "--json"], 1, "DatabaseError")

    def test_envvar_homodgcat_sources(
        self, synthetic_workspace: _Workspace, monkeypatch: _MonkeyPatch
    ) -> None:
        monkeypatch.chdir(synthetic_workspace.root)
        env = {"HOMODGCAT_SOURCES": str(synthetic_workspace.sources_rel_only_path)}
        p = json.loads(_run(CliRunner(), ["check", "--only", "sources", "--json"], env=env).stdout)
        assert p["ok"] is True and p["sources"]["unconfigured"] == ["beta-primary", "beta-readable"]
        assert {i["id"] for i in p["sources"]["sources"]} == {"cbt3", REL_CURRENT_SOURCE_ID}
        for empty_only in ("", ","):
            _jerr(
                CliRunner(),
                ["check", "--only", empty_only, "--json"],
                2,
                "BadParameter",
            )
        rep_only = json.loads(
            _run(
                CliRunner(),
                ["check", "--only", "sources", "--only", "substitutions", "--json"],
                env=env,
            ).stdout
        )
        assert rep_only["ok"] is True and rep_only["schemas"] is None
        assert rep_only["sources"]["ok"] is True and rep_only["substitutions"]["ok"] is True

    def test_build_reuses_background_stats_and_cleans_up_overlapped_dialogue(
        self, schema_cli_workspace: _Workspace, tmp_path: Path, monkeypatch: _MonkeyPatch
    ) -> None:
        r, ws = CliRunner(), schema_cli_workspace
        monkeypatch.chdir(ws.root)

        def _forbid(*_a: object, **_k: object) -> object:
            raise AssertionError("CLI build must reuse precomputed bundle stats")

        cli_m = importlib.import_module("homodgcat.cli.main")
        monkeypatch.setattr(cli_m, "read_sqlite_stats", _forbid)
        out_bundle = tmp_path / "bg_stats_bundle"
        p = json.loads(
            _run(r, ["build", "bundle", "--out", str(out_bundle), "-v", "--json"]).stdout
        )
        assert p["ok"] is True
        exp_v, exp_c = read_sqlite_stats(out_bundle / "data.sqlite")
        assert [v["label"] for v in p["versions"]] == [v.label for v in exp_v]
        assert p["counts"]["distinct_texts"] == exp_c.distinct_texts
        assert p["counts"]["text_records"] == exp_c.text_records
        assert inspect_bundle(out_bundle).checksums_ok is True

        captured: list[tuple[list[VersionRow], BundleCounts]] = []

        def _boom(*_a: object, **_k: object) -> object:
            raise RuntimeError("simulated stage 3 failure")

        monkeypatch.setattr(builder_mod, "run_text_pipeline", _boom)
        fout = tmp_path / "failed_overlap_out"
        with pytest.raises(RuntimeError, match="simulated stage 3 failure"):
            build_bundle(
                out_dir=fout / "bundle",
                sources_path=ws.sources_rel_only_path,
                registry_path=ws.registry_path,
                substitutions_path=ws.substitutions_path,
                schemas_dir=ws.schemas_dir,
                heap_size=15_000_000,
                num_threads=1,
                async_dialogue_min_docs=1,
                on_stats=lambda v, c: captured.append((v, c)),
            )
        assert not captured and not fout.exists()

    def test_build_workers_option_and_envvar(
        self, schema_cli_workspace: _Workspace, tmp_path: Path, monkeypatch: _MonkeyPatch
    ) -> None:
        r = CliRunner()
        monkeypatch.chdir(schema_cli_workspace.root)
        for bad in ("0", "abc"):
            err = json.loads(
                _run(
                    r, ["build", "bundle", "--json"], code=2, env={"HOMODGCAT_WORKERS": bad}
                ).stdout
            )
            assert (err["ok"], err["error_type"]) == (False, "BadParameter")

        chk1 = json.loads(
            _run(r, ["check", "--only", "schemas", "--workers", "1", "--json"]).stdout
        )
        chk2 = json.loads(
            _run(
                r,
                ["check", "--only", "schemas", "--json"],
                env={"HOMODGCAT_WORKERS": "2"},
            ).stdout
        )
        assert chk1["ok"] is True and chk1 == chk2

        out1, out3 = tmp_path / "w1_bundle", tmp_path / "w3_bundle"
        p1 = json.loads(
            _run(
                r,
                ["build", "bundle", "--out", str(out1), "--workers", "1", "-v", "--json"],
                env={"HOMODGCAT_WORKERS": "3"},
            ).stdout
        )
        p3 = json.loads(
            _run(
                r,
                ["build", "bundle", "--out", str(out3), "-v", "--json"],
                env={"HOMODGCAT_WORKERS": "3"},
            ).stdout
        )
        assert p1["ok"] is True and p3["ok"] is True
        assert p1["counts"]["dialogue"] is not None
        assert p1["counts"] == p3["counts"]
        assert p1["versions"] == p3["versions"]
        assert inspect_bundle(out1).checksums_ok is True
        assert inspect_bundle(out3).checksums_ok is True

        def _dump_sqlite(path: Path) -> list[str]:
            with closing(sqlite3.connect(path)) as conn:
                return list(conn.iterdump())

        assert _dump_sqlite(out1 / "data.sqlite") == _dump_sqlite(out3 / "data.sqlite")

        with load_timeline(
            schema_cli_workspace.sources_path, registry_path=schema_cli_workspace.registry_path
        ) as tl:
            assert set(resolve_active_schemas(tl, max_workers=1)) == {"7.1", "7.2", "7.2.5x"}
            assert check_active_schemas(tl, max_workers=1).ok is True
            with pytest.raises(ValueError, match="workers must be >= 1"):
                resolve_active_schemas(tl, max_workers=0)
            with pytest.raises(ValueError, match="workers must be >= 1"):
                check_active_schemas(tl, max_workers=0)

        t_out1, t_out2 = tmp_path / "tantivy1", tmp_path / "tantivy2"
        sql1 = out1 / "data.sqlite"
        assert build_tantivy_indexes(t_out1, sql1, heap_size=15_000_000, max_workers=1) == (
            build_tantivy_indexes(t_out2, sql1, heap_size=15_000_000, max_workers=2)
        )
        with pytest.raises(ValueError, match="max_workers must be >= 1"):
            build_tantivy_indexes(t_out1, sql1, max_workers=0)
        with pytest.raises(ValueError, match="max_workers must be >= 1"):
            collect_bundle_checksums(out1, max_workers=0)
        with pytest.raises(ValueError, match="nb_workers must be >= 0"):
            stage_bundle_archive(out1, tmp_path / "bad.tar.zst", nb_workers=-1)
        assert pack_bundle(out1, tmp_path / "direct.tar.zst", level=1).is_file()

    def test_check_and_build_reject_unmapped_realname_ids(
        self, schema_cli_workspace: _Workspace, tmp_path: Path, monkeypatch: _MonkeyPatch
    ) -> None:
        r = CliRunner()
        ws_copy = tmp_path / "realname_ws"
        shutil.copytree(schema_cli_workspace.root, ws_copy)
        sub_path = ws_copy / "config/substitutions.json"
        sub_data = json.loads(sub_path.read_text(encoding="utf-8"))
        sub_data["placeholders"]["realnames"] = {"2": {"CHS": "小家伙", "EN": "Little Guy"}}
        write_json(sub_path, sub_data)
        monkeypatch.chdir(ws_copy)

        res_txt = _run(r, ["check"], code=1)
        expected_sub_fail = (
            "[FAIL] substitutions (active latest: 7.2, 7.2.51): 1 unmapped REALNAME ID(s)"
        )
        assert expected_sub_fail in res_txt.stdout
        assert "REALNAME ID 1:" in res_txt.stdout

        res_json = _run(r, ["check", "--json"], code=1)
        payload = json.loads(res_json.stdout)
        assert (payload["ok"], payload["sources"]["ok"], payload["schemas"]["ok"]) == (
            False,
            True,
            True,
        )
        sub_rep = payload["substitutions"]
        assert sub_rep["ok"] is False and len(sub_rep["unmapped_realnames"]) == 1
        item = sub_rep["unmapped_realnames"][0]
        assert item["id"] == "1" and item["count"] >= 2
        locales = {sample["locale"] for sample in item["samples"]}
        assert locales == {"CHS", "EN"}

        build_err = json.loads(
            _run(
                r, ["build", "bundle", "--out", str(tmp_path / "rn_bundle"), "--json"], code=1
            ).stdout
        )
        assert (build_err["ok"], build_err["error_type"]) == (False, "ValueError")
        assert "REALNAME" in build_err["error"] and "1" in build_err["error"]
