from __future__ import annotations

import gc
import io
import json
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import threading
from compression import zstd
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from typing import Self

import msgspec
import pytest

from homodgcat.bundle import archive as archive_mod
from homodgcat.bundle import manifest as manifest_mod
from homodgcat.bundle.connection import SqliteConnectionPool
from homodgcat.bundle.models import Manifest
from homodgcat.pipeline.schema_sql import TABLES_DDL
from homodgcat.query import BundleSearcher, QueryLimits, QuestCollectionContent, SearchRequest

from . import _fixtures as fx

type _BundlePair = tuple[Path, Manifest]
type _Workspace = fx.SyntheticWorkspace

_SUBPROC_CLOSE_SCRIPT = (
    "import sqlite3,sys,threading,time;from pathlib import Path;"
    "from homodgcat.bundle.connection import SqliteConnectionPool\n"
    "q='WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c WHERE x<50000) "
    "SELECT COUNT(*) FROM c'\n"
    "for _ in range(20):\n"
    " bc,ev,ce,bad=SqliteConnectionPool(Path(sys.argv[1])),threading.Event(),[],[]\n"
    " def w():\n"
    "  try:\n"
    "   while True:\n"
    "    with bc.acquire() as c: ev.set();c.execute(q).fetchone()\n"
    "  except sqlite3.ProgrammingError: ce.append(1)\n"
    "  except Exception as e: bad.append(repr(e))\n"
    " ts=[threading.Thread(target=w) for _ in range(2)];[t.start() for t in ts]\n"
    " assert ev.wait(5.0);time.sleep(0.002);bc.close()\n"
    " for t in ts: t.join(10.0);assert not t.is_alive()\n"
    " assert not bad and len(ce)==2,(bad,ce)\n"
    " try:\n"
    "  with bc.acquire() as c: c.execute('SELECT 1')\n"
    " except sqlite3.ProgrammingError: pass\n"
    " else: raise AssertionError('expected ProgrammingError')"
)

_MF_KEYS = {
    *("built_at_utc", "latest_rel", "previous_rel"),
    *("latest_beta", "previous_beta_base", "effective_latest", "sha256"),
}


def _pack(
    bundle_dir: Path,
    archive_path: Path,
    *,
    level: int = 1,
    nb_workers: int | None = None,
) -> Path:
    staged = archive_mod.stage_bundle_archive(
        bundle_dir, archive_path, level=level, nb_workers=nb_workers
    )
    try:
        staged.replace(archive_path)
    except BaseException:
        staged.unlink(missing_ok=True)
        raise
    return archive_path


def _bad_tar(
    tmp: Path, name: str, members: list[tuple[tarfile.TarInfo, bytes]], exc_cls: type[Exception]
) -> None:
    ap, op = tmp / f"{name}.tar.zst", tmp / f"out_{name}"
    ap.parent.mkdir(parents=True, exist_ok=True)
    with zstd.open(ap, mode="wb") as zf, tarfile.open(fileobj=zf, mode="w|") as tf:
        for info, payload in members:
            if info.isfile():
                info.size = len(payload)
                tf.addfile(info, io.BytesIO(payload))
            else:
                tf.addfile(info)
    fx.assert_raises(exc_cls, archive_mod.unpack_bundle, ap, op)
    assert not op.exists()


def _fail_inspect(bundle_dir: Path, expected_err: str) -> None:
    rep = manifest_mod.inspect_bundle(bundle_dir)
    assert rep.checksums_ok is False and rep.counts is None and rep.versions == []
    assert any(expected_err in e for e in rep.checksum_errors)


def _raw_mf(d: Path, payload: dict[str, object]) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    (d / "manifest.json").write_text(json.dumps(payload), encoding="utf-8")
    return d


class TestBundleRuntime:
    def test_write_manifest_is_deterministic_and_round_trips(
        self, compiled_bundle_rel_beta: _BundlePair, tmp_path: Path
    ) -> None:
        _, m = compiled_bundle_rel_beta
        rev = msgspec.structs.replace(m, sha256=dict(reversed(list(m.sha256.items()))))
        da, db = tmp_path / "m_a", tmp_path / "m_b"
        ba = manifest_mod.write_manifest(da, m).read_bytes()
        assert ba == manifest_mod.write_manifest(db, rev).read_bytes() and ba.endswith(b"\n")
        bd = json.loads(ba)
        assert (
            set(bd) == _MF_KEYS
            and manifest_mod.read_manifest_with_sha256(da)[0] == m
            and manifest_mod.read_manifest_with_sha256(db)[0] == m
        )
        for key, val in (("versions", []), ("counts", {}), ("bundle_schema_version", 18)):
            d = _raw_mf(tmp_path / f"m_extra_{key}", {**bd, key: val})
            fx.assert_raises(msgspec.ValidationError, manifest_mod.read_manifest_with_sha256, d)
        mf_got, sha_got = manifest_mod.read_manifest_with_sha256(da)
        assert mf_got == m and sha_got == manifest_mod.compute_file_sha256(da / "manifest.json")
        assert (
            manifest_mod.read_manifest_with_sha256(da, expected_manifest_sha256=sha_got.upper())[1]
            == sha_got
        )
        fx.assert_raises(
            ValueError,
            manifest_mod.read_manifest_with_sha256,
            da,
            expected_manifest_sha256="0" * 64,
            match="sha256 mismatch",
        )
        fx.assert_raises(
            ValueError,
            manifest_mod.read_manifest_with_sha256,
            da,
            expected_manifest_sha256="not-a-sha256",
            match="64 hex characters",
        )
        fx.assert_raises(
            FileNotFoundError,
            manifest_mod.read_manifest_with_sha256,
            tmp_path / "no_manifest_here",
        )

    def test_inspect_bundle_valid_and_ignored_files_skipped(
        self, compiled_bundle_rel_beta: _BundlePair, tmp_path: Path
    ) -> None:
        bdir, m = compiled_bundle_rel_beta
        rep = manifest_mod.inspect_bundle(bdir)
        expected_sha = manifest_mod.compute_file_sha256(bdir / "manifest.json")
        assert rep.checksums_ok is True and rep.checksum_errors == [] and rep.manifest == m
        assert rep.manifest_sha256 == expected_sha
        assert (
            manifest_mod.inspect_bundle(
                bdir,
                verify_checksums=False,
                include_counts=False,
                expected_manifest_sha256=expected_sha.upper(),
            ).manifest_sha256
            == expected_sha
        )
        assert [v.label for v in rep.versions] == ["0.9", "7.1", "7.2", "7.2.50", "7.2.51"]
        exp_m = [("REL", i, True, True) for i in range(3)]
        exp_m += [("BETA", 3, True, True), ("BETA", 4, True, False)]
        got_m = [(v.channel, v.seq_idx, v.has_textmap, v.has_readable) for v in rep.versions]
        assert got_m == exp_m and rep.counts is not None
        assert rep.counts.versions == 5 and rep.counts.distinct_texts > 0
        dlg = rep.counts.dialogue
        assert dlg is not None and "REL" in dlg
        rel_dlg = dlg["REL"]
        assert rel_dlg.collections == sum(rel_dlg.collections_by_kind.values())
        assert rel_dlg.quests > 0 and "quest" in rel_dlg.collections_by_kind
        assert rel_dlg.lines > 0 and rel_dlg.speakers > 0
        assert rep.sqlite_size_bytes > 0 and rep.tantivy_chs_size_bytes > 0
        assert rep.tantivy_en_size_bytes > 0 and rep.total_size_bytes > rep.sqlite_size_bytes
        assert rep.schema_files and rep.schemas_size_bytes > 0
        assert all(f"schemas/{name}" in m.sha256 for name in rep.schema_files)
        packed = archive_mod.pack_bundle(bdir, tmp_path / "packed_with_schemas.tar.zst", level=1)
        arc_rep = archive_mod.inspect_archive(packed)
        assert arc_rep.checksums_ok is True and arc_rep.schema_files == rep.schema_files
        legacy_no_schemas = shutil.copytree(bdir, tmp_path / "legacy_no_schemas")
        shutil.rmtree(legacy_no_schemas / "schemas")
        legacy_sha = {k: v for k, v in m.sha256.items() if not k.startswith("schemas/")}
        manifest_mod.write_manifest(
            legacy_no_schemas, msgspec.structs.replace(m, sha256=legacy_sha)
        )
        legacy_rep = manifest_mod.inspect_bundle(legacy_no_schemas)
        assert legacy_rep.checksums_ok is True
        assert legacy_rep.schema_files == [] and legacy_rep.schemas_size_bytes == 0
        nc = manifest_mod.inspect_bundle(bdir, verify_checksums=False, include_counts=False)
        assert nc.versions == [] and nc.counts is None
        cdir = shutil.copytree(bdir, tmp_path / "with_ignored")
        for rel in (".DS_Store", "tantivy/chs/.DS_Store", "._data.sqlite", "tantivy/chs/._meta"):
            (cdir / rel).write_bytes(b"mac-finder")
        for rel in ("tantivy/chs/.tantivy-meta.lock", "tantivy/en/.tantivy-writer.lock"):
            (cdir / rel).write_bytes(b"")
        assert "tantivy/chs/.managed.json" in m.sha256
        assert manifest_mod.collect_bundle_checksums(cdir) == m.sha256
        assert manifest_mod.verify_bundle_checksums(cdir, m) == []
        ri = manifest_mod.inspect_bundle(cdir)
        assert ri.checksums_ok is True and ri.checksum_errors == []
        assert ri.tantivy_chs_size_bytes == rep.tantivy_chs_size_bytes
        assert ri.total_size_bytes == rep.total_size_bytes

    def test_verify_detects_tampered_missing_extra_and_escape_paths(
        self, compiled_bundle_rel_beta: _BundlePair, tmp_path: Path
    ) -> None:
        bdir, m = compiled_bundle_rel_beta
        tamp = shutil.copytree(bdir, tmp_path / "t")
        corrupt = shutil.copytree(bdir, tmp_path / "c")
        (tamp / "data.sqlite").write_bytes((tamp / "data.sqlite").read_bytes() + b"corrupt")
        _fail_inspect(tamp, "sha256 mismatch for data.sqlite")
        sk = manifest_mod.inspect_bundle(tamp, verify_checksums=False)
        assert sk.checksums_ok is None and sk.checksum_errors == [] and sk.counts is not None
        (corrupt / "data.sqlite").write_bytes(b"not-a-sqlite-database")
        _fail_inspect(corrupt, "sha256 mismatch for data.sqlite")
        fx.assert_raises(
            sqlite3.DatabaseError, manifest_mod.inspect_bundle, corrupt, verify_checksums=False
        )
        miss, extra = shutil.copytree(bdir, tmp_path / "m"), shutil.copytree(bdir, tmp_path / "x")
        (miss / "data.sqlite").unlink()
        assert any(
            "missing file: data.sqlite" in e for e in manifest_mod.verify_bundle_checksums(miss, m)
        )
        _fail_inspect(miss, "missing file: data.sqlite")
        fx.assert_raises(
            FileNotFoundError, manifest_mod.inspect_bundle, miss, verify_checksums=False
        )
        legacy = shutil.copytree(bdir, tmp_path / "legacy")
        (legacy / "data.sqlite").rename(legacy / "bundle.sqlite")
        legacy_sha = {
            ("bundle.sqlite" if k == "data.sqlite" else k): v for k, v in m.sha256.items()
        }
        legacy_mf = msgspec.structs.replace(m, sha256=legacy_sha)
        manifest_mod.write_manifest(legacy, legacy_mf)
        _fail_inspect(legacy, "missing required manifest entry: data.sqlite")
        legacy_nc = manifest_mod.inspect_bundle(legacy, include_counts=False)
        assert legacy_nc.checksums_ok is False
        fx.assert_raises(FileNotFoundError, _pack, legacy, tmp_path / "legacy.tar.zst")
        fx.assert_raises(
            ValueError,
            BundleSearcher,
            legacy,
            manifest_sha256=None,
            verify_checksums=True,
            match="missing required manifest entry: data.sqlite",
        )
        (extra / "tantivy/chs/rogue.bin").write_bytes(b"unexpected")
        ex_e = manifest_mod.verify_bundle_checksums(extra, m)
        assert any("unexpected file: tantivy/chs/rogue.bin" in e for e in ex_e)
        outside = tmp_path / "escape_target.txt"
        outside.write_text("outside", encoding="utf-8")
        esc_dir, out_s = shutil.copytree(bdir, tmp_path / "escape"), str(outside.resolve())
        bad_sha = {**m.sha256, "../escape_target.txt": "0" * 64, out_s: "0" * 64}
        esc_e = manifest_mod.verify_bundle_checksums(
            esc_dir, msgspec.structs.replace(m, sha256=bad_sha)
        )
        assert any("path escapes bundle directory: ../escape_target.txt" in e for e in esc_e)
        assert any(f"path escapes bundle directory: {out_s}" in e for e in esc_e)
        fx.assert_raises(
            ValueError,
            manifest_mod.inspect_bundle,
            bdir,
            expected_manifest_sha256="0" * 64,
            match="sha256 mismatch",
        )
        fx.assert_raises(
            ValueError,
            manifest_mod.inspect_bundle,
            bdir,
            verify_checksums=False,
            expected_manifest_sha256="0" * 64,
            match="sha256 mismatch",
        )
        fx.assert_raises(
            ValueError,
            manifest_mod.inspect_bundle,
            bdir,
            expected_manifest_sha256="bad-digest",
            match="64 hex characters",
        )

    def test_read_sqlite_stats_empty_dialogue_and_invalid_channel(self, tmp_path: Path) -> None:
        empty_db, bad_db = tmp_path / "empty.sqlite", tmp_path / "bad_channel.sqlite"
        with closing(sqlite3.connect(empty_db)) as conn, conn:
            for ddl in TABLES_DDL:
                conn.execute(ddl)
            conn.execute("INSERT INTO versions VALUES (70200, '7.2', 'REL', 0, 1, 1, 0)")
        vs, cnt = manifest_mod.read_sqlite_stats(empty_db)
        assert len(vs) == 1 and (cnt.versions, cnt.distinct_texts, cnt.changelog) == (1, 0, {})
        v0 = vs[0]
        assert (v0.code, v0.label, v0.channel, v0.has_subtitle) == (70200, "7.2", "REL", False)
        assert cnt.excel_changelogs is None and cnt.dialogue is None
        with closing(sqlite3.connect(bad_db)) as conn, conn:
            cols = "code, label, channel, seq_idx, has_textmap, has_readable, has_subtitle"
            conn.execute(f"CREATE TABLE versions ({cols})")
            conn.execute("INSERT INTO versions VALUES (70200, '7.2', 'DEV', 0, 1, 1, 1)")
        fx.assert_raises(
            ValueError, manifest_mod.read_sqlite_stats, bad_db, match="Invalid version channel"
        )
        fx.assert_raises(
            FileNotFoundError, manifest_mod.read_sqlite_stats, tmp_path / "missing.sqlite"
        )

    def test_inspect_archive_verify_skip_and_errors(
        self, compiled_bundle_rel_beta: _BundlePair, tmp_path: Path
    ) -> None:
        bdir, m = compiled_bundle_rel_beta
        ap = _pack(bdir, tmp_path / "bundle.tar.zst", level=1, nb_workers=1)
        expected_sha = manifest_mod.compute_file_sha256(bdir / "manifest.json")

        rep = archive_mod.inspect_archive(ap, expected_manifest_sha256=expected_sha)
        assert rep.archive_path == str(ap.resolve())
        assert rep.manifest == m and rep.manifest_sha256 == expected_sha
        assert rep.archive_size_bytes == ap.stat().st_size
        assert rep.checksums_ok is True and rep.checksum_errors == []

        fast = archive_mod.inspect_archive(
            ap, verify_checksums=False, expected_manifest_sha256=expected_sha
        )
        assert fast.checksums_ok is None and fast.checksum_errors == []

        fx.assert_raises(
            ValueError,
            archive_mod.inspect_archive,
            ap,
            verify_checksums=False,
            expected_manifest_sha256="0" * 64,
            match="sha256 mismatch",
        )
        fx.assert_raises(
            FileNotFoundError, archive_mod.inspect_archive, tmp_path / "missing.tar.zst"
        )

        tampered = shutil.copytree(bdir, tmp_path / "tampered_arc_src")
        (tampered / "data.sqlite").write_bytes((tampered / "data.sqlite").read_bytes() + b"x")
        tampered_ap = _pack(tampered, tmp_path / "tampered.tar.zst", level=1, nb_workers=1)
        bad_rep = archive_mod.inspect_archive(tampered_ap, expected_manifest_sha256=expected_sha)
        assert bad_rep.checksums_ok is False
        assert any("sha256 mismatch for data.sqlite" in err for err in bad_rep.checksum_errors)

        bad_first = tmp_path / "bad_first.tar.zst"
        with zstd.open(bad_first, mode="wb") as zf, tarfile.open(fileobj=zf, mode="w|") as tf:
            info = tarfile.TarInfo("data.sqlite")
            info.size = 4
            tf.addfile(info, io.BytesIO(b"1234"))
        fx.assert_raises(
            ValueError, archive_mod.inspect_archive, bad_first, match="first archive member"
        )

    def test_pack_and_unpack_round_trip_and_overwrite_guard(
        self, compiled_bundle_rel_beta: _BundlePair, tmp_path: Path
    ) -> None:
        src_dir, m = compiled_bundle_rel_beta
        psrc = shutil.copytree(src_dir, tmp_path / "pack_src")
        (psrc / "tantivy/chs/.DS_Store").write_bytes(b"ignored")
        (psrc / "tantivy/chs/._meta.json").write_bytes(b"appledouble")
        (psrc / "tantivy/en/.tantivy-meta.lock").write_bytes(b"")
        ap, unp = tmp_path / "archives/bundle.tar.zst", tmp_path / "unpacked"
        assert _pack(psrc, ap, level=1, nb_workers=1) == ap and ap.is_file()
        with zstd.open(ap, mode="rb") as zf, tarfile.open(fileobj=zf, mode="r|") as tf:
            members = list(tf)
        assert members
        for info in members:
            assert (info.uid, info.gid, info.uname, info.gname) == (0, 0, "", "")
            assert (info.mtime, info.mode, info.pax_headers) == (0, 0o644, {})
        assert archive_mod.unpack_bundle(ap, unp) == unp.resolve()
        assert not (unp / "tantivy/chs/.DS_Store").exists()
        assert not (unp / "tantivy/chs/._meta.json").exists()
        assert not (unp / "tantivy/en/.tantivy-meta.lock").exists()
        rep = manifest_mod.inspect_bundle(unp)
        assert rep.checksums_ok is True and rep.manifest == m
        fx.assert_raises(FileExistsError, archive_mod.unpack_bundle, ap, unp, overwrite=False)
        (unp / "stale.txt").write_text("stale", encoding="utf-8")
        fx.assert_raises(
            ValueError,
            archive_mod.unpack_bundle,
            ap,
            unp,
            overwrite=True,
            expected_manifest_sha256="0" * 64,
            match="sha256 mismatch",
        )
        assert (unp / "stale.txt").is_file()
        assert not list(unp.parent.glob("*.unpack.*"))
        archive_mod.unpack_bundle(ap, unp, overwrite=True)
        assert (
            not (unp / "stale.txt").exists()
            and manifest_mod.inspect_bundle(unp).checksums_ok is True
        )

    def test_pack_bundle_falls_back_when_zstd_nb_workers_unsupported(
        self, compiled_bundle_rel_beta: _BundlePair, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        src_dir, m = compiled_bundle_rel_beta
        real_open = zstd.open
        lvl_key = zstd.CompressionParameter.compression_level
        wrk_key = zstd.CompressionParameter.nb_workers

        seen_val: list[dict[int, int]] = []

        def _reject_nb_workers_open(
            file: Path,
            mode: str = "rb",
            *,
            options: dict[int, int] | None = None,
        ) -> zstd.ZstdFile:
            if options is not None:
                seen_val.append(dict(options))
                if wrk_key in options:
                    raise ValueError("nb_workers unsupported")
            if mode == "wb":
                return real_open(file, mode="wb", options=options)
            return real_open(file, mode="rb", options=options)

        ap1, unp1 = tmp_path / "fallback_val.tar.zst", tmp_path / "fallback_val_out"
        with monkeypatch.context() as mp:
            mp.setattr(zstd, "open", _reject_nb_workers_open)
            assert _pack(src_dir, ap1, level=1, nb_workers=4) == ap1 and ap1.is_file()
        assert seen_val == [{lvl_key: 1, wrk_key: 4}, {lvl_key: 1}]
        archive_mod.unpack_bundle(ap1, unp1)
        rep1 = manifest_mod.inspect_bundle(unp1)
        assert rep1.checksums_ok is True and rep1.manifest == m

        class _FailOnWrite:
            def __enter__(self) -> Self:
                return self

            def __exit__(self, *_: object) -> None:
                return None

            def write(self, data: bytes) -> int:
                _ = data
                raise zstd.ZstdError("thread pool allocation failed")

        seen_write: list[dict[int, int]] = []

        def _fail_write_open(
            file: Path,
            mode: str = "rb",
            *,
            options: dict[int, int] | None = None,
        ) -> zstd.ZstdFile | _FailOnWrite:
            if options is not None:
                seen_write.append(dict(options))
                if wrk_key in options:
                    file.write_bytes(b"partial")
                    return _FailOnWrite()
            if mode == "wb":
                return real_open(file, mode="wb", options=options)
            return real_open(file, mode="rb", options=options)

        ap2, unp2 = tmp_path / "fallback_write.tar.zst", tmp_path / "fallback_write_out"
        with monkeypatch.context() as mp:
            mp.setattr(zstd, "open", _fail_write_open)
            assert _pack(src_dir, ap2, level=1, nb_workers=4) == ap2 and ap2.is_file()
        assert seen_write == [{lvl_key: 1, wrk_key: 4}, {lvl_key: 1}]
        archive_mod.unpack_bundle(ap2, unp2)
        rep2 = manifest_mod.inspect_bundle(unp2)
        assert rep2.checksums_ok is True and rep2.manifest == m

        def _always_fail(
            file: Path,
            mode: str = "rb",
            *,
            options: dict[int, int] | None = None,
        ) -> zstd.ZstdFile:
            _ = (mode, options)
            file.write_bytes(b"partial")
            raise zstd.ZstdError("compression failed")

        bad_ap = tmp_path / "fail.tar.zst"
        with monkeypatch.context() as mp:
            mp.setattr(zstd, "open", _always_fail)
            for nw in (1, 4):
                fx.assert_raises(
                    zstd.ZstdError,
                    _pack,
                    src_dir,
                    bad_ap,
                    level=1,
                    nb_workers=nw,
                )
                assert not bad_ap.exists() and not list(tmp_path.glob(".fail.tar.zst.*"))

    def test_unpack_rejects_bad_manifest_missing_sqlite_and_unsafe_tar_members(
        self, compiled_bundle_rel_beta: _BundlePair, tmp_path: Path
    ) -> None:
        src_dir, m = compiled_bundle_rel_beta
        fx.assert_raises(
            FileNotFoundError, archive_mod.unpack_bundle, tmp_path / "m.tar.zst", tmp_path / "o"
        )
        sym = tarfile.TarInfo("escape_link")
        sym.type, sym.linkname = tarfile.SYMTYPE, "../../etc/passwd"
        ti, mf_b = tarfile.TarInfo, msgspec.json.encode(m)
        bad_mf = json.dumps({"unknown_field": 1}).encode("utf-8")
        _bad_tar(
            tmp_path,
            "bad_mf",
            [(ti("manifest.json"), bad_mf), (ti("data.sqlite"), b"x")],
            ValueError,
        )
        _bad_tar(tmp_path, "no_sqlite", [(ti("manifest.json"), mf_b)], ValueError)
        legacy_mf_b = msgspec.json.encode(
            msgspec.structs.replace(
                m,
                sha256={
                    ("bundle.sqlite" if k == "data.sqlite" else k): v for k, v in m.sha256.items()
                },
            )
        )
        _bad_tar(
            tmp_path,
            "legacy_sqlite",
            [(ti("manifest.json"), legacy_mf_b), (ti("bundle.sqlite"), b"x")],
            ValueError,
        )
        _bad_tar(tmp_path, "traversal", [(ti("../escape.txt"), b"evil")], ValueError)
        _bad_tar(tmp_path, "symlink", [(sym, b"")], ValueError)
        assert not (tmp_path / "escape.txt").exists()

        bad_second_sym = tarfile.TarInfo("data.sqlite")
        bad_second_sym.type, bad_second_sym.linkname = tarfile.SYMTYPE, "manifest.json"
        pin_first_arc = tmp_path / "pin_before_extract.tar.zst"
        with (
            zstd.open(pin_first_arc, mode="wb") as zf,
            tarfile.open(fileobj=zf, mode="w|") as tf,
        ):
            m_info = ti("manifest.json")
            m_info.size = len(mf_b)
            tf.addfile(m_info, io.BytesIO(mf_b))
            tf.addfile(bad_second_sym)
        fx.assert_raises(
            ValueError,
            archive_mod.unpack_bundle,
            pin_first_arc,
            tmp_path / "pin_first_out",
            expected_manifest_sha256="0" * 64,
            match="sha256 mismatch",
        )
        assert not (tmp_path / "pin_first_out").exists()
        fx.assert_raises(
            ValueError,
            archive_mod.unpack_bundle,
            pin_first_arc,
            tmp_path / "sym_out",
            match="Unsupported archive member",
        )

        dangling_sym = tarfile.TarInfo("dangling_link")
        dangling_sym.type, dangling_sym.linkname = tarfile.SYMTYPE, "nonexistent"
        hardlink_info = tarfile.TarInfo("hardlink.bin")
        hardlink_info.type, hardlink_info.linkname = tarfile.LNKTYPE, "manifest.json"
        _bad_tar(
            tmp_path,
            "internal_symlink",
            [(ti("manifest.json"), mf_b), (dangling_sym, b"")],
            ValueError,
        )
        _bad_tar(
            tmp_path,
            "hardlink",
            [(ti("manifest.json"), mf_b), (hardlink_info, b"")],
            ValueError,
        )
        _bad_tar(
            tmp_path,
            "leading_slash",
            [(ti("manifest.json"), mf_b), (ti("/data.sqlite"), b"x")],
            ValueError,
        )
        _bad_tar(
            tmp_path,
            "dotdot_member",
            [(ti("manifest.json"), mf_b), (ti("foo/../data.sqlite"), b"x")],
            ValueError,
        )
        _bad_tar(
            tmp_path,
            "dup_manifest",
            [(ti("manifest.json"), mf_b), (ti("manifest.json"), mf_b)],
            ValueError,
        )
        _bad_tar(
            tmp_path,
            "ignored_member",
            [(ti("manifest.json"), mf_b), (ti(".DS_Store"), b"mac")],
            ValueError,
        )

        dir_escape = tarfile.TarInfo("../../evil_dir/")
        dir_escape.type = tarfile.DIRTYPE
        dir_escape_arc = tmp_path / "dir_escape.tar.zst"
        with (
            zstd.open(dir_escape_arc, mode="wb") as zf,
            tarfile.open(fileobj=zf, mode="w|") as tf,
        ):
            m_info = ti("manifest.json")
            m_info.size = len(mf_b)
            tf.addfile(m_info, io.BytesIO(mf_b))
            tf.addfile(dir_escape)
        esc_arc_rep = archive_mod.inspect_archive(dir_escape_arc)
        assert esc_arc_rep.checksums_ok is False
        assert any("path escapes bundle archive" in e for e in esc_arc_rep.checksum_errors)
        fx.assert_raises(
            ValueError,
            archive_mod.unpack_bundle,
            dir_escape_arc,
            tmp_path / "dir_escape_out",
            match="escapes bundle archive",
        )

        sym_bundle = shutil.copytree(src_dir, tmp_path / "sym_bundle")
        (sym_bundle / "dangling_link").symlink_to("missing_target")
        sym_errors = manifest_mod.verify_bundle_checksums(sym_bundle, m)
        assert any("symlink not allowed in bundle: dangling_link" in e for e in sym_errors)

        sym_data = shutil.copytree(src_dir, tmp_path / "sym_data_bundle")
        real_sqlite = tmp_path / "real_data.sqlite"
        shutil.copyfile(sym_data / "data.sqlite", real_sqlite)
        (sym_data / "data.sqlite").unlink()
        (sym_data / "data.sqlite").symlink_to(real_sqlite)
        sym_data_errors = manifest_mod.verify_bundle_checksums(sym_data, m)
        assert any("symlink not allowed in bundle: data.sqlite" in e for e in sym_data_errors)
        fx.assert_raises(
            ValueError,
            archive_mod.pack_bundle,
            sym_data,
            tmp_path / "sym_pack.tar.zst",
            match="Symlink not allowed",
        )

        fx.assert_raises(
            ValueError,
            archive_mod.pack_bundle,
            src_dir,
            src_dir / "inside.tar.zst",
            match="inside bundle directory",
        )
        bad_mf_dir = shutil.copytree(src_dir, tmp_path / "bad_mf_pack")
        (bad_mf_dir / "manifest.json").write_text("{not-json", encoding="utf-8")
        existing_arc = tmp_path / "existing.tar.zst"
        existing_arc.write_bytes(b"preserve-me")
        fx.assert_raises(
            ValueError,
            archive_mod.pack_bundle,
            bad_mf_dir,
            existing_arc,
            verify_checksums=False,
        )
        assert existing_arc.read_bytes() == b"preserve-me"

        ap = tmp_path / "pinned.tar.zst"
        _pack(src_dir, ap, level=1, nb_workers=1)
        broken_target = tmp_path / "broken_symlink_target"
        broken_target.symlink_to(tmp_path / "does_not_exist")
        fx.assert_raises(
            FileExistsError, archive_mod.unpack_bundle, ap, broken_target, overwrite=False
        )
        archive_mod.unpack_bundle(ap, broken_target, overwrite=True)
        assert broken_target.is_dir() and not broken_target.is_symlink()
        assert not list(tmp_path.glob(".broken_symlink_target.old.*"))

        file_target = tmp_path / "regular_file_target"
        file_target.write_text("not a dir", encoding="utf-8")
        archive_mod.unpack_bundle(ap, file_target, overwrite=True)
        assert file_target.is_dir()
        assert not list(tmp_path.glob(".regular_file_target.old.*"))
        expected_sha = manifest_mod.compute_file_sha256(src_dir / "manifest.json")
        bad_dest = tmp_path / "pinned_bad"
        fx.assert_raises(
            ValueError,
            archive_mod.unpack_bundle,
            ap,
            bad_dest,
            expected_manifest_sha256="0" * 64,
            match="sha256 mismatch",
        )
        assert not bad_dest.exists()
        fx.assert_raises(
            ValueError,
            archive_mod.unpack_bundle,
            ap,
            bad_dest,
            expected_manifest_sha256="invalid",
            match="64 hex characters",
        )
        ok_dest = tmp_path / "pinned_ok"
        assert (
            archive_mod.unpack_bundle(ap, ok_dest, expected_manifest_sha256=expected_sha.upper())
            == ok_dest.resolve()
        )

    def test_unpack_verifies_checksums_and_rejects_tampered_or_rogue_files(
        self, compiled_bundle_rel_beta: _BundlePair, tmp_path: Path
    ) -> None:
        src_dir, m = compiled_bundle_rel_beta
        va, vo = tmp_path / "valid.tar.zst", tmp_path / "valid_out"
        _pack(src_dir, va, level=1, nb_workers=1)
        assert archive_mod.unpack_bundle(va, vo) == vo.resolve()
        assert manifest_mod.inspect_bundle(vo).checksums_ok is True
        rest = [k for k in sorted(m.sha256) if k != "data.sqlite"]
        base = [(k, (src_dir / k).read_bytes()) for k in ("manifest.json", "data.sqlite", *rest)]
        ti = tarfile.TarInfo
        tamp = [(ti(k), b + b"tampered" if k == "data.sqlite" else b) for k, b in base]
        rogue = [*((ti(k), b) for k, b in base), (ti("tantivy/chs/rogue.bin"), b"unexpected")]
        _bad_tar(tmp_path, "tampered", tamp, ValueError)
        _bad_tar(tmp_path, "rogue", rogue, ValueError)

    def test_replace_dir_replaces_cleanly_and_rolls_back_on_error(self, tmp_path: Path) -> None:
        target = tmp_path / "live"
        for tag in ("v1", "v2"):
            stg = tmp_path / f"staging_{tag}"
            stg.mkdir()
            (stg / "marker.txt").write_text(tag, encoding="utf-8")
            archive_mod.replace_dir(stg, target)
            assert (target / "marker.txt").read_text(encoding="utf-8") == tag and not stg.exists()
        assert not [p for p in tmp_path.iterdir() if ".live.old." in p.name]
        fx.assert_raises(
            FileNotFoundError, archive_mod.replace_dir, tmp_path / "staging_missing", target
        )
        assert target.is_dir() and (target / "marker.txt").read_text(encoding="utf-8") == "v2"
        assert not [p for p in tmp_path.iterdir() if ".live.old." in p.name]

    def test_read_only_enforcement_caches_and_close_lifecycle(
        self,
        compiled_bundle_rel_beta: _BundlePair,
        compiled_bundle_rel_only: _BundlePair,
        tmp_path: Path,
    ) -> None:
        rb_dir, ro_dir = compiled_bundle_rel_beta[0], compiled_bundle_rel_only[0]
        fx.assert_raises(FileNotFoundError, SqliteConnectionPool, tmp_path / "nonexistent.sqlite")
        with SqliteConnectionPool(ro_dir / "data.sqlite") as ro:
            assert not hasattr(ro, "has_beta")
            assert set(ro.version_labels.values()) == {"0.9", "7.1", "7.2"}
        bc = SqliteConnectionPool(rb_dir / "data.sqlite")
        try:
            assert bc.path == (rb_dir / "data.sqlite").resolve()
            assert set(bc.version_labels.values()) == {"0.9", "7.1", "7.2", "7.2.50", "7.2.51"}
            assert bc.version_spans and all(
                isinstance(k, int) and len(v) == 2 for k, v in bc.version_spans.items()
            )
            assert not hasattr(bc, "conn") and not hasattr(bc, "autocomplete_cache")
            with bc.acquire() as conn:
                assert conn.execute("PRAGMA query_only").fetchone() == (1,)
                for stmt in ("CREATE TABLE forbidden_write (id INTEGER)", "DELETE FROM versions"):
                    fx.assert_raises(sqlite3.OperationalError, conn.execute, stmt)
                old_conn = conn
            ca, mqa = bc.primary_activity_maps_by_channel["REL"]
            assert bc.has_dialogue("REL") is True
            assert bc.has_dialogue("BETA") is False
            assert fx.ACTIVITY_ID in mqa.get(fx.MQ_AQ_START, ())
            assert f"activity_talk:{fx.ACTIVITY_ID}" in ca
            assert f"quest:{fx.MQ_AQ_START}" in ca
        finally:
            bc.close()
        fx.assert_raises(sqlite3.ProgrammingError, lambda: bc.acquire().__enter__())
        fx.assert_raises(sqlite3.ProgrammingError, old_conn.execute, "SELECT 1")

    def test_concurrent_multithreaded_reads_use_thread_local_handles(
        self, compiled_bundle_rel_beta: _BundlePair
    ) -> None:
        db = compiled_bundle_rel_beta[0] / "data.sqlite"
        exp = manifest_mod.read_sqlite_stats(db)[1].distinct_texts
        with SqliteConnectionPool(db) as bc:

            def _worker(idx: int) -> tuple[int, int]:
                with bc.acquire() as conn:
                    hid = id(conn)
                for _ in range(15):
                    with bc.acquire() as conn:
                        row = conn.execute("SELECT COUNT(*) FROM distinct_texts").fetchone()
                        assert row is not None and int(row[0]) == exp and id(conn) == hid
                return idx, hid

            with ThreadPoolExecutor(max_workers=8) as pool:
                res = list(pool.map(_worker, range(16)))
            assert len(res) == 16 and len({hid for _, hid in res}) >= 2

    def test_close_during_active_worker_queries_is_crash_free_in_subprocess(
        self, compiled_bundle_rel_beta: _BundlePair
    ) -> None:
        db = str(compiled_bundle_rel_beta[0] / "data.sqlite")
        cmd = [sys.executable, "-X", "faulthandler", "-c", _SUBPROC_CLOSE_SCRIPT, db]
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", timeout=60, check=False
        )
        assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"

    def test_ephemeral_thread_exit_closes_sqlite_connection(
        self, compiled_bundle_rel_beta: _BundlePair
    ) -> None:
        with SqliteConnectionPool(compiled_bundle_rel_beta[0] / "data.sqlite") as bc:
            cap: list[sqlite3.Connection] = []

            def _w() -> None:
                with bc.acquire() as conn:
                    assert conn.execute("SELECT 1").fetchone() == (1,)
                    cap.append(conn)

            t = threading.Thread(target=_w)
            t.start()
            t.join(timeout=5.0)
            assert not t.is_alive() and len(cap) == 1
            gc.collect()
            fx.assert_raises(sqlite3.ProgrammingError, cap[0].execute, "SELECT 1")
            with bc.acquire() as mc:
                assert mc.execute("SELECT 1").fetchone() == (1,)

    def test_compiled_bundle_sqlite_finalization_checks(
        self, compiled_bundle_rel_beta: _BundlePair
    ) -> None:
        with (
            SqliteConnectionPool(compiled_bundle_rel_beta[0] / "data.sqlite") as bc,
            bc.acquire() as c,
        ):
            assert c.execute("PRAGMA foreign_key_check").fetchall() == []
            stat = c.execute("SELECT COUNT(*) FROM sqlite_stat1").fetchone()
            assert stat is not None and stat[0] > 0
            span_rows = c.execute(
                "SELECT span_id, COUNT(*) AS cnt FROM text_records "
                "GROUP BY span_id ORDER BY span_id ASC"
            ).fetchall()
            assert span_rows
            counts_by_id = [int(cnt) for _, cnt in span_rows]
            assert counts_by_id == sorted(counts_by_id, reverse=True)
            loc_types = {
                row[0] for row in c.execute("SELECT DISTINCT typeof(locale) FROM text_records")
            }
            src_types = {
                row[0] for row in c.execute("SELECT DISTINCT typeof(text_source) FROM text_records")
            }
            assert loc_types == {"integer"} and src_types == {"integer"}
            db_role_types = {
                int(rid): str(name)
                for rid, name in c.execute("SELECT talk_role_type_id, name FROM talk_role_types")
            }
            assert db_role_types and dict(bc.talk_role_types) == db_role_types
            rt_counts = [
                int(cnt)
                for _, cnt in c.execute(
                    "SELECT talk_role_type_id, COUNT(*) FROM dialogue_lines "
                    "WHERE talk_role_type_id IS NOT NULL "
                    "GROUP BY talk_role_type_id ORDER BY talk_role_type_id ASC"
                )
            ]
            assert rt_counts == sorted(rt_counts, reverse=True)
            seq_row = c.execute(
                "SELECT c.conv_key, dl.dialog_node_id "
                "FROM dialogue_lines dl "
                "JOIN conversations c ON c.conversation_id = dl.conversation_id "
                "WHERE dl.next_dialog_ids_json = '+' LIMIT 1"
            ).fetchone()
            assert seq_row is not None
            seq_conv_key, seq_node_id = str(seq_row[0]), int(seq_row[1])
        with BundleSearcher(compiled_bundle_rel_beta[0], manifest_sha256=None) as s:
            conv = s.dialogue.get_conversation(seq_conv_key, locale="CHS").conversation
            matched = [ln for ln in conv.lines if ln.dialog_node_id == seq_node_id]
            assert matched and matched[0].next_dialog_ids == [seq_node_id + 1]
            assert all(
                ln.talk_role_type is None or ln.talk_role_type in db_role_types.values()
                for ln in conv.lines
            )

    def test_rebuild_preserves_permalink_ids(
        self, synthetic_workspace: _Workspace, compiled_bundle_rel_beta: _BundlePair, tmp_path: Path
    ) -> None:
        rebuilt_dir = tmp_path / "rebuilt_bundle"
        fx.compile_synthetic_bundle(synthetic_workspace, rebuilt_dir, rel_only=False)
        first = _collect_permalink_snapshot(compiled_bundle_rel_beta[0])
        assert all(first) and first == _collect_permalink_snapshot(rebuilt_dir)


def _collect_permalink_snapshot(bundle_dir: Path) -> tuple[object, ...]:
    with BundleSearcher(bundle_dir, manifest_sha256=None, limits=QueryLimits.unbounded()) as s:
        req = SearchRequest(locale="CHS", include_history=True, limit=None, key_limit=None)
        search_res = s.text.search(req)
        tks = {(h.text_source, k.text_key) for h in search_res.hits for k in h.keys}
        coords = {
            (r.filename, r.first_line)
            for h in search_res.hits
            for k in h.keys
            for r in k.excel_refs
        }
        cols = s.dialogue.list_collections(locale="CHS")
        nids, quest_ids, rids, conv_keys = set[int](), set[int](), set[str](), set[str]()
        full_k = {"quest", "anecdote", "activity_talk"}
        for col in cols:
            cid = col.collection_id
            if col.kind in full_k:
                content = s.dialogue.get_collection_content(cid, locale="CHS")
                if isinstance(content, QuestCollectionContent):
                    quest_ids.add(content.quest_id)
                    convs = [
                        *content.unattached_conversations,
                        *(c for sq in content.subquests for c in sq.conversations),
                    ]
                else:
                    convs = list(content.conversations)
            else:
                convs = list(s.dialogue.get_pool_page(cid, locale="CHS", limit=None).conversations)
            for conv in convs:
                conv_keys.add(conv.conversation_key)
                for ln in conv.lines:
                    nids.add(ln.dialog_node_id)
                    if ln.talk_role_id is not None:
                        rids.add(ln.talk_role_id)
        chapters = {ch.chapter_id for ch in s.dialogue.list_chapters(locale="CHS")}
        acts = {a.activity_id for a in s.dialogue.list_activities(locale="CHS")}
        tags = {t.tag for t in s.dialogue.list_quest_tags()}
        efiles = {f.filename for f in s.excel.list_files(locale="CHS").files}
        return (
            tks,
            {c.collection_id for c in cols},
            chapters,
            conv_keys,
            nids,
            quest_ids,
            acts,
            tags,
            rids,
            efiles,
            coords,
        )
