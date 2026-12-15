from __future__ import annotations

import importlib
import json
import logging
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner, Result

from homodgcat.bundle.archive import stage_bundle_archive
from homodgcat.bundle.manifest import (
    collect_bundle_checksums,
    compute_file_sha256,
    inspect_bundle,
    read_sqlite_stats,
)
from homodgcat.bundle.models import BundleCounts, Manifest, VersionRow
from homodgcat.cli import main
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


class TestCliEndToEnd:
    def test_root_help_version_and_module_entrypoint(self) -> None:
        r = CliRunner()
        res = _run(r, ["--help"])
        assert "pipeline, bundle & web CLI." in res.stdout
        assert set(main.commands) == {"check", "build", "inspect", "unpack", "serve"}
        toks = ("--json", "--quiet", "--verbose", "--version", *main.commands)
        assert all(tok in res.stdout for tok in toks)
        assert not ({"sources", "schema", "search", "dialogue"} & set(main.commands))
        pfx = ("check ", "build ", "inspect ", "unpack ", "serve ")
        assert all("..." not in ln for ln in res.stdout.splitlines() if ln.strip().startswith(pfx))
        for subcmd in ("inspect", "serve"):
            assert "HOMODGCAT_BUNDLE" in _run(r, [subcmd, "--help"]).stdout
        for subcmd in ("check", "build"):
            sub_help = _run(r, [subcmd, "--help"]).stdout
            assert "--workers" in sub_help and "HOMODGCAT_WORKERS" in sub_help
        for subcmd in ("inspect", "unpack", "serve"):
            sub_help = _run(r, [subcmd, "--help"]).stdout
            assert "--manifest-sha256" in sub_help and "HOMODGCAT_MANIFEST_SHA256" in sub_help
        for subcmd, expected_text in (
            ("check", "config/registry.json"),
            ("build", "data.sqlite"),
            ("unpack", "SHA-256"),
            ("serve", "config/manifest.sha256 and HOMODGCAT_MANIFEST_SHA256"),
        ):
            assert expected_text in " ".join(_run(r, [subcmd, "--help"]).stdout.split())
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
            (["unpack", "--json"], "MissingParameter"),
            (["--json", "check", "--bogus"], "NoSuchOption"),
            (["--json", "check", "--sources", str(tmp_path)], "BadParameter"),
            (["--json", "check", "--workers", "0"], "BadParameter"),
            (["--json", "build", "--workers", "0"], "BadParameter"),
            (["--json", "serve", "--port", "0"], "BadParameter"),
            (["--json", "serve", "--workers", "0"], "BadParameter"),
            (["--json", "serve", "--no-pin", "--manifest-sha256", "a" * 64], "UsageError"),
            (["-q", "check", "-v", "--json"], "UsageError"),
        ):
            _jerr(r, args, 2, et)
        assert (list(log.handlers), log.level, log.propagate) == orig

    def test_check_sources_and_schemas_end_to_end(
        self, schema_cli_workspace: _Workspace, tmp_path: Path, monkeypatch: _MonkeyPatch
    ) -> None:
        r = CliRunner()
        monkeypatch.chdir(schema_cli_workspace.root)
        txt = _run(r, ["check"])
        exp_out = [
            *("[OK] rel-current", "latest=7.2", "[OK] schema 7.1 (mapping 7.1):"),
            *("[OK] schema 7.2 (mapping 7.2):", "[OK] schema 7.2.51 (mapping 7.2.5x):"),
            "[OK] substitutions (7.2, 7.2.51): 0 unmapped REALNAME IDs",
        ]
        assert all(s in txt.stdout for s in exp_out) and "Done in " in txt.stderr
        assert "[1/3] Checking data sources..." in txt.stderr
        assert "[2/3] Resolving and validating active schemas..." in txt.stderr
        assert "[3/3] Checking active substitutions..." in txt.stderr

        rcj = _run(r, ["check", "--json"])
        assert rcj.stderr == ""
        p = json.loads(rcj.stdout)
        assert (
            p["ok"],
            p["sources"]["ok"],
            p["schemas"]["ok"],
            p["substitutions"]["ok"],
        ) == (True, True, True, True)
        assert p["substitutions"]["checked_versions"] == ["7.2", "7.2.51"]
        assert p["substitutions"]["unmapped_realnames"] == []
        snaps = p["schemas"]["snapshots"]
        assert [s["snapshot_version"] for s in snaps] == ["7.1", "7.2", "7.2.51"]
        assert [s["mapping_version"] for s in snaps] == ["7.1", "7.2", "7.2.5x"]
        assert all(s["tiers"] and s["diagnostics"] == [] for s in snaps)
        rv = _run(r, ["check", "--schemas-only", "-v", "--json"])
        vsnaps = json.loads(rv.stdout)["schemas"]["snapshots"]
        assert "completed in " in rv.stderr
        assert all(len(s["diagnostics"]) == s["fields"] for s in vsnaps)
        rq = _run(r, ["--json", "-q", "check", "--schemas-only"])
        pq = json.loads(rq.stdout)
        assert rq.stderr == "" and pq["ok"] is True and pq["sources"] is None
        assert pq["schemas"]["ok"] is True and pq["substitutions"] is None
        ro = str(schema_cli_workspace.sources_rel_only_path)
        rr = _run(r, ["check", "--sources-only", "--sources", ro])
        assert "[SKIP] beta-primary" in rr.stdout and "[SKIP] beta-readable" in rr.stdout
        _jerr(r, ["check", "--sources-only", "--schemas-only", "--json"], 2, "UsageError")
        _jerr(r, ["--json", "check", "--sources", str(tmp_path / "missing.json")], 1, "ConfigError")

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
        ru = _run(r, ["check", "--sources-only"])
        assert shas[-1] in ru.stdout
        assert "... and 2 more (re-run with -v or --json for full list)" in ru.stdout
        ruv = _run(r, ["check", "--sources-only", "-v"])
        assert shas[1] in ruv.stdout and "... and " not in ruv.stdout
        rbs = _run(r, ["check", "--schemas-only"], code=1)
        assert "[FAIL] schema 7.1 (mapping 7.1):" in rbs.stdout and "Failed in " in rbs.stderr
        pbs = json.loads(_run(r, ["check", "--schemas-only", "--json"], code=1).stdout)
        s0 = pbs["schemas"]["snapshots"][0]
        assert (pbs["ok"], pbs["schemas"]["ok"], s0["ok"]) == (False, False, False) and s0["error"]
        broken = tmp_path / "broken_ws"
        _write_rel_ws(broken, repo, {"7.2": "deadbeef" * 5})
        monkeypatch.chdir(broken)
        bt = _run(r, ["check"], code=1)
        assert "[FAIL] rel-current" in bt.stdout and "  ERROR:" in bt.stdout
        assert "Failed in " in bt.stderr
        bj = _run(r, ["check", "--json", "-q"], code=1)
        pb = json.loads(bj.stdout)
        assert bj.stderr == "" and pb["ok"] is False and pb["sources"]["ok"] is False
        assert pb["schemas"] is None

    def test_build_default_layout_rebuild_and_unpack_roundtrip(
        self, schema_cli_workspace: _Workspace, tmp_path: Path, monkeypatch: _MonkeyPatch
    ) -> None:
        r, out_root = CliRunner(), tmp_path / "dist_out"
        monkeypatch.chdir(schema_cli_workspace.root)
        rb = _run(r, ["build", "--out", str(out_root), "--json"])
        assert rb.stderr == ""
        bp = json.loads(rb.stdout)
        mf = bp["manifest"]
        bdir, arc = out_root / "bundle", out_root / "bundle.tar.zst"
        expected_sha = compute_file_sha256(str(bdir / "manifest.json"))
        assert (
            bp["ok"] is True
            and bp["manifest_sha256"] == expected_sha
            and bp["archive_size_bytes"] == arc.stat().st_size
            and bp["archive_size_bytes"] > 0
        )
        assert "bundle_schema_version" not in mf
        assert (mf["latest_rel"], mf["latest_beta"]) == ("7.2", "7.2.51")
        _assert_stats(bp)
        rbv = _run(r, ["build", "--out", str(out_root), "--json", "-v"])
        for s in (
            "[1/7] Loading timeline...",
            "[7/7] Packing .tar.zst archive...",
            "completed in ",
            "Done in ",
        ):
            assert s in rbv.stderr
        bpv = json.loads(rbv.stdout)
        assert bpv["ok"] is True
        _assert_stats(bpv, verbose=True)
        rrb = _run(r, ["build", "-o", str(out_root), "-q"])
        rebuilt_sha = compute_file_sha256(bdir / "manifest.json")
        assert (
            rrb.stderr == ""
            and "Built output at " in rrb.stdout
            and "(3 files)" in rrb.stdout
            and f"manifest_sha256: {rebuilt_sha}" in rrb.stdout
        )
        _jerr(r, ["build", "--sources", str(tmp_path / "missing.json"), "--json"], 1, "ConfigError")
        assert bdir.is_dir() and arc.is_file() and inspect_bundle(str(bdir)).checksums_ok is True
        sfiles = [out_root / f"schemas/field_mappings_{v}.json" for v in ("7.1", "7.2", "7.2.5x")]
        assert all(p.is_file() for p in sfiles)
        arc_nv = json.loads(
            _run(
                r,
                ["inspect", str(arc), "--no-verify", "--manifest-sha256", rebuilt_sha, "--json"],
            ).stdout
        )
        assert (
            arc_nv["ok"],
            arc_nv["checksums_ok"],
            arc_nv["manifest_sha256"],
            arc_nv["manifest"]["file_count"],
        ) == (True, None, rebuilt_sha, mf["file_count"])
        assert "sha256" not in arc_nv["manifest"]
        arc_full = json.loads(
            _run(r, ["inspect", str(arc), "--manifest-sha256", rebuilt_sha, "-v", "--json"]).stdout
        )
        assert (arc_full["ok"], arc_full["checksums_ok"], arc_full["checksum_errors"]) == (
            True,
            True,
            [],
        )
        assert len(arc_full["manifest"]["sha256"]) == mf["file_count"]
        arc_txt = _run(r, ["inspect", str(arc), "--manifest-sha256", rebuilt_sha])
        assert f"Archive: {arc.resolve()}" in arc_txt.stdout
        assert "checksums:       OK" in arc_txt.stdout
        _jerr(
            r,
            ["inspect", str(arc), "--no-verify", "--manifest-sha256", "0" * 64, "--json"],
            1,
            "ValueError",
        )
        dest = tmp_path / "unpacked_bundle"
        ru = _run(r, ["unpack", str(arc), str(dest), "--manifest-sha256", rebuilt_sha, "--json"])
        assert ru.stderr == ""
        up = json.loads(ru.stdout)
        assert (up["ok"], up["manifest_sha256"], up["files_verified"]) == (
            True,
            rebuilt_sha,
            mf["file_count"],
        )
        assert inspect_bundle(dest).checksums_ok is True
        _jerr(
            r,
            [
                "unpack",
                str(arc),
                str(tmp_path / "bad_pin_dest"),
                "--manifest-sha256",
                "0" * 64,
                "--json",
            ],
            1,
            "ValueError",
        )
        _jerr(r, ["unpack", str(arc), str(dest), "--json"], 1, "FileExistsError")
        corrupt = tmp_path / "corrupt.tar.zst"
        corrupt.write_bytes(b"not a valid zstd archive")
        _jerr(r, ["unpack", str(corrupt), str(tmp_path / "corrupt_dest"), "--json"], 1, "ZstdError")
        truncated = tmp_path / "truncated.tar.zst"
        arc_bytes = arc.read_bytes()
        truncated.write_bytes(arc_bytes[: len(arc_bytes) // 2])
        _jerr(r, ["unpack", str(truncated), str(tmp_path / "trunc_dest"), "--json"], 1, "EOFError")
        rov = _run(
            r,
            ["unpack", str(arc), str(dest), "--overwrite", "-q"],
            env={"HOMODGCAT_MANIFEST_SHA256": rebuilt_sha},
        )
        assert "Unpacked bundle" in rov.stdout and rebuilt_sha in rov.stdout and rov.stderr == ""
        for bad_val in ("", "bad"):
            res_bad = _run(
                r,
                [
                    "unpack",
                    str(arc),
                    str(tmp_path / "bad_fmt_dest"),
                    "--manifest-sha256",
                    bad_val,
                    "--json",
                ],
                code=2,
            )
            assert res_bad.stderr == ""
            bp_bad = json.loads(res_bad.stdout)
            assert (bp_bad["ok"], bp_bad["error_type"]) == (False, "BadParameter")
        res_empty_env = _run(
            r,
            ["unpack", str(arc), str(tmp_path / "empty_env_dest"), "--json"],
            code=2,
            env={"HOMODGCAT_MANIFEST_SHA256": ""},
        )
        assert res_empty_env.stderr == ""
        ep_bad = json.loads(res_empty_env.stdout)
        assert (ep_bad["ok"], ep_bad["error_type"]) == (False, "BadParameter")
        for env_val in ("bad", "0" * 64):
            res_ov = _run(
                r,
                [
                    "unpack",
                    str(arc),
                    str(dest),
                    "--overwrite",
                    "--manifest-sha256",
                    rebuilt_sha,
                    "--json",
                ],
                env={"HOMODGCAT_MANIFEST_SHA256": env_val},
            )
            assert json.loads(res_ov.stdout)["ok"] is True

    def test_inspect_positional_default_envvar_and_tampered(
        self, compiled_bundle_rel_beta: _BundlePair, tmp_path: Path, monkeypatch: _MonkeyPatch
    ) -> None:
        bdir, r = compiled_bundle_rel_beta[0], CliRunner()
        expected_sha = compute_file_sha256(bdir / "manifest.json")
        txt = _run(r, ["inspect", str(bdir)])
        assert "checksums:       OK" in txt.stdout and "{" not in txt.stdout
        assert f"manifest_sha256: {expected_sha}" in txt.stdout
        for lbl in (
            "previous_rel=7.1",
            "previous_beta_base=7.2.50",
            "effective_latest.rel:  textmap=7.2 readable=7.2 subtitle=7.2",
            "effective_latest.beta: textmap=7.2.51 readable=7.2.51 subtitle=7.2.51",
            "excel_changelogs:",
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
        monkeypatch.chdir(dws)
        assert "checksums:       skipped" in _run(r, ["inspect", "--no-verify"]).stdout
        monkeypatch.chdir(tmp_path)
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
        for env_val in ("bad", "0" * 64):
            p_ov = json.loads(
                _run(
                    r,
                    ["inspect", str(bdir), "--manifest-sha256", expected_sha, "--json"],
                    env={"HOMODGCAT_MANIFEST_SHA256": env_val},
                ).stdout
            )
            assert p_ov["ok"] is True and p_ov["manifest_sha256"] == expected_sha
        _jerr(r, ["inspect", str(tmp_path / "no_such_bundle"), "--json"], 1, "FileNotFoundError")
        tamp, corrupt = tmp_path / "tampered_bundle", tmp_path / "corrupt_bundle"
        shutil.copytree(bdir, tamp)
        (tamp / "data.sqlite").write_bytes((tamp / "data.sqlite").read_bytes() + b"tamper")
        bt = _run(r, ["inspect", str(tamp), "-q"], code=1)
        assert "checksums:       FAILED" in bt.stdout and "counts:" not in bt.stdout
        assert bt.stderr == ""
        pb = json.loads(_run(r, ["inspect", str(tamp), "--json"], code=1).stdout)
        assert pb["ok"] is False and pb["checksums_ok"] is False
        assert pb["counts"] is None and "versions" not in pb and pb["checksum_errors"]
        pbv = json.loads(_run(r, ["inspect", str(tamp), "-v", "--json"], code=1).stdout)
        assert pbv["versions"] == []
        _run(r, ["inspect", str(tamp), "--no-verify"])
        shutil.copytree(bdir, corrupt)
        (corrupt / "data.sqlite").write_bytes(b"not-a-sqlite-database")
        _jerr(r, ["inspect", str(corrupt), "--no-verify", "--json"], 1, "DatabaseError")

    def test_envvar_homodgcat_sources(
        self, synthetic_workspace: _Workspace, monkeypatch: _MonkeyPatch
    ) -> None:
        monkeypatch.chdir(synthetic_workspace.root)
        env = {"HOMODGCAT_SOURCES": str(synthetic_workspace.sources_rel_only_path)}
        p = json.loads(_run(CliRunner(), ["check", "--sources-only", "--json"], env=env).stdout)
        assert p["ok"] is True and p["sources"]["unconfigured"] == ["beta-primary", "beta-readable"]
        assert {i["id"] for i in p["sources"]["sources"]} == {"cbt3", REL_CURRENT_SOURCE_ID}

    def test_build_reuses_background_stats_and_cleans_up_overlapped_dialogue(
        self, schema_cli_workspace: _Workspace, tmp_path: Path, monkeypatch: _MonkeyPatch
    ) -> None:
        r, ws = CliRunner(), schema_cli_workspace
        monkeypatch.chdir(ws.root)

        def _forbid(*_a: object, **_k: object) -> object:
            raise AssertionError("CLI build must reuse precomputed bundle stats")

        cli_m = importlib.import_module("homodgcat.cli.main")
        monkeypatch.setattr(cli_m, "read_sqlite_stats", _forbid)
        out_root = tmp_path / "bg_stats_out"
        p = json.loads(_run(r, ["build", "--out", str(out_root), "-v", "--json"]).stdout)
        assert p["ok"] is True
        exp_v, exp_c = read_sqlite_stats(out_root / "bundle/data.sqlite")
        assert [v["label"] for v in p["versions"]] == [v.label for v in exp_v]
        assert p["counts"]["distinct_texts"] == exp_c.distinct_texts
        assert p["counts"]["text_records"] == exp_c.text_records
        assert inspect_bundle(out_root / "bundle").checksums_ok is True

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
                _run(r, ["build", "--json"], code=2, env={"HOMODGCAT_WORKERS": bad}).stdout
            )
            assert (err["ok"], err["error_type"]) == (False, "BadParameter")

        chk1 = json.loads(_run(r, ["check", "--schemas-only", "--workers", "1", "--json"]).stdout)
        chk2 = json.loads(
            _run(
                r,
                ["check", "--schemas-only", "--json"],
                env={"HOMODGCAT_WORKERS": "2"},
            ).stdout
        )
        assert chk1["ok"] is True and chk1 == chk2

        out1, out3 = tmp_path / "w1", tmp_path / "w3"
        p1 = json.loads(
            _run(
                r,
                ["build", "--out", str(out1), "--workers", "1", "-v", "--json"],
                env={"HOMODGCAT_WORKERS": "3"},
            ).stdout
        )
        p3 = json.loads(
            _run(
                r,
                ["build", "--out", str(out3), "-v", "--json"],
                env={"HOMODGCAT_WORKERS": "3"},
            ).stdout
        )
        assert p1["ok"] is True and p3["ok"] is True
        assert p1["counts"]["dialogue"] is not None
        assert p1["counts"] == p3["counts"]
        assert p1["versions"] == p3["versions"]
        assert inspect_bundle(out1 / "bundle").checksums_ok is True
        assert inspect_bundle(out3 / "bundle").checksums_ok is True

        def _dump_sqlite(path: Path) -> list[str]:
            with closing(sqlite3.connect(path)) as conn:
                return list(conn.iterdump())

        assert _dump_sqlite(out1 / "bundle/data.sqlite") == _dump_sqlite(
            out3 / "bundle/data.sqlite"
        )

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
        sql1 = out1 / "bundle/data.sqlite"
        assert build_tantivy_indexes(t_out1, sql1, heap_size=15_000_000, max_workers=1) == (
            build_tantivy_indexes(t_out2, sql1, heap_size=15_000_000, max_workers=2)
        )
        with pytest.raises(ValueError, match="max_workers must be >= 1"):
            build_tantivy_indexes(t_out1, sql1, max_workers=0)
        with pytest.raises(ValueError, match="max_workers must be >= 1"):
            collect_bundle_checksums(out1 / "bundle", max_workers=0)
        with pytest.raises(ValueError, match="nb_workers must be >= 0"):
            stage_bundle_archive(out1 / "bundle", tmp_path / "bad.tar.zst", nb_workers=-1)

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
        assert "[FAIL] substitutions (7.2, 7.2.51): 1 unmapped REALNAME ID(s)" in res_txt.stdout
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
            _run(r, ["build", "--out", str(tmp_path / "rn_out"), "--json"], code=1).stdout
        )
        assert (build_err["ok"], build_err["error_type"]) == (False, "ValueError")
        assert "REALNAME" in build_err["error"] and "1" in build_err["error"]
