from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest

from homodgcat.config import loader as config_loader
from homodgcat.config import models as config_models
from homodgcat.core.types import Channel
from homodgcat.core.version import parse_version
from homodgcat.sources.base import DIALOGUE_TREE_PATHS, SourceError, read_bytes_batch
from homodgcat.sources.checker import SourceCheckReport, check_sources
from homodgcat.sources.dir_reader import DirectorySnapshotReader
from homodgcat.sources.git_reader import GitRepoSession, GitSnapshotReader
from homodgcat.sources.timeline import build_timeline, load_timeline

from . import _fixtures as fx

type _Workspace = fx.SyntheticWorkspace
type _MonkeyPatch = pytest.MonkeyPatch

_SHA_A, _SHA_B, _SHA_C = "1" * 40, "2" * 40, "3" * 40
_REL_CURRENT = config_models.REL_CURRENT_SOURCE_ID
_BETA_READABLE = config_models.BETA_READABLE_SOURCE_ID
_V5 = ["0.9", "7.1", "7.2", "7.2.50", "7.2.51"]
_TM, _TMA = "TextMap/TextMapCHS.json", "TextMap/a.json"


def _d(ch: str, ver: str, **extra: object) -> dict[str, object]:
    return {"kind": "directory", "channel": ch, "version": ver, **extra}


def _g(ch: str, commits: dict[str, str]) -> dict[str, object]:
    return {"kind": "git", "channel": ch, "commits": commits}


def _full_reg(tmp: Path) -> Path:
    r = {"cbt3": _d("REL", "0.9"), _REL_CURRENT: _g("REL", {"7.2": _SHA_A})}
    r.update(
        {
            "beta-primary": _g("BETA", {"7.2.50": _SHA_B}),
            _BETA_READABLE: _g("BETA", {"7.2.50": _SHA_C}),
        }
    )
    return fx.write_json(tmp / "registry.json", r)


def _mk1(tmp: Path, name: str, msg: str, files: Mapping[str, str | bytes]) -> tuple[Path, str]:
    r = tmp / name
    return r, fx.make_git_repo(r, [(msg, files)])[0]


def _chk(tmp: Path, reg: Mapping[str, object], src: Mapping[str, object]) -> SourceCheckReport:
    sp, rp = fx.write_json(tmp / "s.json", src), fx.write_json(tmp / "r.json", reg)
    return check_sources(sp, registry_path=rp)


def _rg(
    sid: str, path: Path, ch: Channel, commits: dict[str, str]
) -> config_models.ResolvedSourceConfig:
    cmap = {parse_version(v, channel=ch): sha for v, sha in commits.items()}
    return config_models.ResolvedSourceConfig(
        id=sid, path=path, kind="git", channel=ch, commits=cmap
    )


def _rd(sid: str, path: Path, ch: Channel, ver: str) -> config_models.ResolvedSourceConfig:
    v = parse_version(ver)
    return config_models.ResolvedSourceConfig(
        id=sid, path=path, kind="directory", channel=ch, version=v
    )


def _reg_with_beta(bp_ver: str, br_ver: str | None = None) -> dict[str, object]:
    out: dict[str, object] = {_REL_CURRENT: _g("REL", {"7.2": _SHA_A})}
    out["beta-primary"] = _g("BETA", {bp_ver: _SHA_B})
    if br_ver is not None:
        out[_BETA_READABLE] = _g("BETA", {br_ver: _SHA_C})
    return out


_DUP_B = {_REL_CURRENT: _d("REL", "7.1"), "beta-a": _g("BETA", {"7.2.50": _SHA_A})}
_DUP_B["beta-b"] = _g("BETA", {"7.2.50": _SHA_B})
_BAD_REGS: list[tuple[str, dict[str, object]]] = [
    ("empty_registry", {}),
    ("invalid_source_id", {" rel-current ": _d("REL", "7.1")}),
    ("rel_current_wrong_channel", {_REL_CURRENT: _d("BETA", "7.2.50")}),
    (
        "beta_readable_wrong_channel",
        {_REL_CURRENT: _d("REL", "7.2"), _BETA_READABLE: _d("REL", "7.1")},
    ),
    ("empty_rel_git_commits", {_REL_CURRENT: _g("REL", {})}),
    ("missing_rel_source", {"beta-only": _g("BETA", {"7.2.50": _SHA_A})}),
    (
        "duplicate_rel_version",
        {"rel-a": _d("REL", "7.1"), _REL_CURRENT: _g("REL", {"7.1": _SHA_A})},
    ),
    ("duplicate_beta_version", _DUP_B),
    ("retired_beta_primary_version", _reg_with_beta("7.1.50")),
    ("orphan_beta_readable_version", _reg_with_beta("7.2.50", "7.2.51")),
    ("retired_beta_readable_version", _reg_with_beta("7.2.50", "7.1.50")),
    ("short_commit_sha", {_REL_CURRENT: _g("REL", {"7.2": "abc12"})}),
    ("non_hex_commit_sha", {_REL_CURRENT: _g("REL", {"7.2": "zzzzzzzz"})}),
    ("beta_version_in_rel_commits", {_REL_CURRENT: _g("REL", {"7.2.50": _SHA_A})}),
    ("invalid_directory_version", {"cbt3": _d("REL", "7.2.1")}),
    ("unknown_extra_field", {_REL_CURRENT: _d("REL", "7.2", extra_field=True)}),
]


_BAD_SRCS: list[tuple[str, dict[str, object]]] = [
    ("unknown_null", {_REL_CURRENT: "rel", "ghost-source": None}),
    ("missing_rel_current", {"cbt3": "cbt3"}),
    ("null_rel_current", {"cbt3": "cbt3", _REL_CURRENT: None}),
    ("unpaired_br", {_REL_CURRENT: "rel", "beta-primary": None, _BETA_READABLE: "br"}),
]
_ORPH: list[tuple[str, str, Channel, str]] = [
    ("beta-primary", "beta", "BETA", "7.2.54"),
    (_BETA_READABLE, "supp", "BETA", "7.2.53"),
]
_BAD_TL: list[tuple[str, list[tuple[str, str, Channel, str]]]] = [
    ("retired_beta", [("beta-primary", "beta", "BETA", "7.1.53")]),
    ("orphan_beta_readable", _ORPH),
    ("duplicate_rel", [("rel-dup", "beta", "REL", "7.2")]),
]


class TestSourcesAndConfig:
    def test_load_registry_sorts_commits_and_allows_empty_beta_commits(
        self, tmp_path: Path
    ) -> None:
        raw = {
            "cbt3": _d("REL", "0.9"),
            _REL_CURRENT: _g("REL", {"7.2": _SHA_B, "7.1": _SHA_A}),
        }
        raw["beta-primary"] = _g("BETA", {})
        reg = config_loader.load_registry(fx.write_json(tmp_path / "registry.json", raw))
        assert [v.label for v in reg.entries[_REL_CURRENT].commits] == ["7.1", "7.2"]
        assert reg.entries["cbt3"].version == parse_version("0.9", channel="REL")
        assert reg.entries["beta-primary"].commits == {}

    @pytest.mark.parametrize("payload", [p for _, p in _BAD_REGS], ids=[n for n, _ in _BAD_REGS])
    def test_load_registry_rejects_invalid_configs(
        self, tmp_path: Path, payload: dict[str, object]
    ) -> None:
        p = fx.write_json(tmp_path / "r.json", payload)
        fx.assert_raises(config_models.ConfigError, config_loader.load_registry, p)

    def test_load_registry_missing_file_raises_config_error(self, tmp_path: Path) -> None:
        fx.assert_raises(
            config_models.ConfigError,
            config_loader.load_registry,
            tmp_path / "does_not_exist.json",
        )

    def test_load_local_sources_resolves_relative_to_file_parent_not_cwd(
        self, tmp_path: Path, monkeypatch: _MonkeyPatch
    ) -> None:
        cfg_d, other = tmp_path / "project_root", tmp_path / "unrelated_cwd"
        other.mkdir()
        abs_c = (tmp_path / "abs_cbt3").resolve()
        s_d = {_REL_CURRENT: "./repos/rel", "beta-primary": None, "cbt3": str(abs_c)}
        src = fx.write_json(cfg_d / "sources.json", s_d)
        monkeypatch.chdir(other)
        exp = {
            _REL_CURRENT: (cfg_d / "repos/rel").resolve(),
            "beta-primary": None,
            "cbt3": abs_c,
        }
        assert config_loader.load_local_sources(src) == exp

    def test_load_local_sources_rejects_blank_path_and_bad_json(self, tmp_path: Path) -> None:
        bp = fx.write_json(tmp_path / "b.json", {_REL_CURRENT: "   "})
        fx.assert_raises(config_models.ConfigError, config_loader.load_local_sources, bp)
        (bad := tmp_path / "bad.json").write_text("{not valid json", encoding="utf-8")
        fx.assert_raises(config_models.ConfigError, config_loader.load_local_sources, bad)

    def test_load_sources_config_rel_only_and_null_disabling(self, tmp_path: Path) -> None:
        s_d = {_REL_CURRENT: "repos/rel", "cbt3": None, "beta-primary": None, _BETA_READABLE: None}
        sp = fx.write_json(tmp_path / "s.json", s_d)
        cfgs = config_loader.load_sources_config(sp, registry_path=_full_reg(tmp_path))
        assert [c.id for c in cfgs] == [_REL_CURRENT] and cfgs[0].path == (
            tmp_path / "repos/rel"
        ).resolve()

    @pytest.mark.parametrize("payload", [p for _, p in _BAD_SRCS], ids=[n for n, _ in _BAD_SRCS])
    def test_load_sources_config_rejects_unknown_missing_and_unpaired_beta_readable(
        self, tmp_path: Path, payload: dict[str, object]
    ) -> None:
        sp = fx.write_json(tmp_path / "s.json", payload)
        reg = _full_reg(tmp_path)
        fx.assert_raises(
            config_models.ConfigError, config_loader.load_sources_config, sp, registry_path=reg
        )

    def test_load_substitutions_valid_and_invalid(self, tmp_path: Path) -> None:
        sp = fx.write_json(tmp_path / "subs.json", fx.default_substitutions_dict())
        tbl = config_loader.load_substitutions(sp)
        assert (tbl.nickname("CHS"), tbl.nickname("EN")) == ("旅行者", "Traveler")
        assert (tbl.realname(1, "EN"), tbl.realname("999", "CHS")) == ("Wanderer", None)
        assert tbl.talk_role("TALK_ROLE_MATE_AVATAR", "CHS") == "反主"
        assert tbl.talk_role("TALK_ROLE_NPC", "EN") is None
        bad_extra = {**fx.default_substitutions_dict(), "extra": 1}
        bad_blank, bad_key = fx.default_substitutions_dict(), fx.default_substitutions_dict()
        ph1, ph2 = bad_blank["placeholders"], bad_key["placeholders"]
        assert isinstance(ph1, dict) and isinstance(ph1["nickname"], dict)
        assert isinstance(ph2, dict) and isinstance(ph2["realnames"], dict)
        ph1["nickname"]["EN"], ph2["realnames"]["abc"] = "   ", {"CHS": "甲", "EN": "A"}
        for name, p in (("extra", bad_extra), ("blank", bad_blank), ("key", bad_key)):
            sp = fx.write_json(tmp_path / f"{name}.json", p)
            fx.assert_raises(config_models.ConfigError, config_loader.load_substitutions, sp)
        fx.assert_raises(
            config_models.ConfigError,
            config_loader.load_substitutions,
            tmp_path / "missing_subs.json",
        )

    def test_excludes_dotfiles_and_dotdirs_and_supports_tree_paths(self, tmp_path: Path) -> None:
        (tmp_path / "outside.txt").write_text("secret", encoding="utf-8")
        root = tmp_path / "snap"
        pairs = (
            (_TM, b'{"1":"a"}'),
            ("TextMap/.DS_Store", b"junk"),
            ("TextMap/.hidden_dir/nested.json", b"{}"),
            (".git/HEAD", b"ref: refs/heads/main\n"),
            ("Extra/note.txt", b"extra-note"),
        )
        for rel, data in pairs:
            (p := root / rel).parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        with DirectorySnapshotReader(root) as rdr:
            assert rdr.list_files() == (_TM,)
            assert rdr.has_file(f"./{_TM}") and rdr.has_file("TextMap\\TextMapCHS.json")
            hidden = ("TextMap/.DS_Store", "TextMap/.hidden_dir/nested.json", "Extra/note.txt")
            assert not any(rdr.has_file(h) for h in (*hidden, "../outside.txt"))
            for b in ("../outside.txt", "Extra/note.txt", "TextMap/.DS_Store"):
                fx.assert_raises(FileNotFoundError, rdr.read_bytes, b)
                fx.assert_raises(FileNotFoundError, rdr.read_bytes_batch, [_TM, b])
            assert read_bytes_batch(rdr, []) == []
            assert read_bytes_batch(rdr, [_TM]) == [b'{"1":"a"}']
            with rdr.with_tree_paths(None) as all_r:
                assert all_r.list_files() == ("Extra/note.txt", _TM)
                assert all_r.list_files("Extra") == ("Extra/note.txt",)
                assert all_r.read_bytes_batch(["Extra/note.txt", _TM]) == [
                    b"extra-note",
                    b'{"1":"a"}',
                ]

    def test_missing_root_raises_source_error(self, tmp_path: Path) -> None:
        fx.assert_raises(SourceError, DirectorySnapshotReader, tmp_path / "missing_dir")

    def test_list_tree_blob_oid_batch_chunking_and_shared_session(self, tmp_path: Path) -> None:
        large = b"0123456789abcdef" * 16_384
        files: dict[str, str | bytes] = {
            f"TextMap/file_{i:02d}.txt": f"payload-{i}".encode() for i in range(10)
        }
        files["TextMap/large_blob.bin"] = large
        files["BinOutput/Talk/Quest/1.json"], files["Readable/CHS/风之书.txt"] = (
            '{"talkId": 1}',
            "风之书正文",
        )
        repo, sha = _mk1(tmp_path, "repo", "initial", files)
        with GitSnapshotReader(repo, sha[:10]) as rdr:
            assert rdr.commit_sha == sha and rdr.read_bytes("TextMap/large_blob.bin") == large
            listed = rdr.list_files()
            assert "TextMap/file_00.txt" in listed and "Readable/CHS/风之书.txt" in listed
            assert "BinOutput/Talk/Quest/1.json" not in listed
            oid_0 = rdr.blob_oid("TextMap/file_00.txt")
            assert (
                oid_0 is not None
                and len(oid_0) == 40
                and rdr.blob_oid("TextMap/absent.txt") is None
            )
            p70 = [f"TextMap/file_{i % 10:02d}.txt" for i in range(70)]
            assert rdr.read_bytes_batch(p70) == [f"payload-{i % 10}".encode() for i in range(70)]
            oids = [o for i in range(10) if (o := rdr.blob_oid(f"TextMap/file_{i:02d}.txt"))]
            assert len(oids) == 10
            exp10 = [f"payload-{i}".encode() for i in range(10)]
            with GitRepoSession(repo) as ses:
                assert ses.read_blobs(oids, chunk_size=3) == exp10
                dup_oids = [oids[0], oids[2], oids[0], oids[1], oids[2]]
                assert ses.read_blobs(dup_oids, chunk_size=2) == [
                    exp10[0],
                    exp10[2],
                    exp10[0],
                    exp10[1],
                    exp10[2],
                ]
            sizes = rdr.blob_sizes("TextMap")
            assert sizes["TextMap/large_blob.bin"] == len(large)
            assert sizes["TextMap/file_00.txt"] == len(b"payload-0")
            sib = rdr.with_tree_paths(DIALOGUE_TREE_PATHS)
            assert sib.list_files() == ("BinOutput/Talk/Quest/1.json",)
            assert sib.read_bytes("BinOutput/Talk/Quest/1.json") == b'{"talkId": 1}'
            sib.close()
            assert rdr.read_bytes("Readable/CHS/风之书.txt") == "风之书正文".encode()

    def test_missing_blob_stream_alignment_recovery(self, tmp_path: Path) -> None:
        b_in = {"TextMap/a.txt": b"alpha-bytes\nline2", "TextMap/b.txt": b"beta-bytes"}
        b_in["TextMap/c.txt"] = b"gamma-bytes"
        repo, sha = _mk1(tmp_path, "repo", "blobs", b_in)
        miss = "0" * 40
        with GitRepoSession(repo) as ses:
            blobs = ses.list_tree(sha)
            oa, ob, oc = blobs["TextMap/a.txt"], blobs["TextMap/b.txt"], blobs["TextMap/c.txt"]
            fx.assert_raises(
                FileNotFoundError, ses.read_blobs, [miss], path_hints=["TextMap/missing.txt"]
            )
            assert ses.read_blobs([oa]) == [b"alpha-bytes\nline2"]
            h, bs = ["a", "missing", "b", "c"], [oa, miss, ob, oc]
            fx.assert_raises(FileNotFoundError, ses.read_blobs, bs, path_hints=h, chunk_size=4)
            assert ses.read_blobs([ob]) == [b"beta-bytes"]
            assert ses.read_blobs([oc, oa], chunk_size=2) == [b"gamma-bytes", b"alpha-bytes\nline2"]
            fx.assert_raises(ValueError, ses.read_blobs, [oa], chunk_size=0)
            fx.assert_raises(ValueError, ses.read_blobs, [oa, ob], path_hints=["only-one"])
        fx.assert_raises(SourceError, ses.read_blobs, [oa])

    def test_verify_commit_failure_on_invalid_sha(self, tmp_path: Path) -> None:
        repo, _ = _mk1(tmp_path, "repo", "c1", {"TextMap/a.txt": "x"})
        fx.assert_raises(SourceError, GitSnapshotReader, repo, "deadbeef" * 5)

    def test_check_sources_clean_workspace(self, synthetic_workspace: _Workspace) -> None:
        ws = synthetic_workspace
        rep = check_sources(ws.sources_path, registry_path=ws.registry_path)
        assert rep.ok is True and len(rep.sources) == 4
        by_id = {i.id: i for i in rep.sources}
        assert (by_id[_REL_CURRENT].mapped_count, by_id[_REL_CURRENT].latest_mapped_version) == (
            2,
            "7.2",
        )
        assert all(i.ok and not i.unmapped_commits for i in rep.sources)

    def test_check_sources_reports_unmapped_ancestor_commits_as_warning(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path / "rel"
        cs = [("REL 7.1", {_TMA: "{}"}), ("Unmapped intermediate", {_TMA: '{"1":"x"}'})]
        cs.append(("Unmapped tip", {_TMA: '{"1":"y"}'}))
        shas = fx.make_git_repo(repo, cs)
        rep = _chk(tmp_path, {_REL_CURRENT: _g("REL", {"7.1": shas[0]})}, {_REL_CURRENT: str(repo)})
        uc = rep.sources[0].unmapped_commits
        assert rep.ok is True and rep.sources[0].ok is True
        assert [c.sha for c in uc] == [shas[2], shas[1]]
        assert [c.subject for c in uc] == ["Unmapped tip", "Unmapped intermediate"]

    def test_check_sources_diverged_head_uses_fallback_log(self, tmp_path: Path) -> None:
        repo, mapped = _mk1(tmp_path, "rel", "REL 7.1", {_TMA: "{}"})
        fx.git_run(repo, "checkout", "--orphan", "rebased")
        fx.git_run(repo, "rm", "-rf", "--ignore-unmatch", ".")
        (repo / "TextMap").mkdir(parents=True, exist_ok=True)
        (repo / _TMA).write_text('{"new": 1}', encoding="utf-8")
        fx.git_run(repo, "add", "-A")
        fx.git_run(repo, "commit", "-q", "-m", "Rebased HEAD commit")
        head = fx.git_run(repo, "rev-parse", "HEAD")
        rep = _chk(tmp_path, {_REL_CURRENT: _g("REL", {"7.1": mapped})}, {_REL_CURRENT: str(repo)})
        uc = rep.sources[0].unmapped_commits
        assert rep.ok is True and rep.sources[0].ok is True and len(uc) == 1
        assert (uc[0].sha, uc[0].subject) == (head, "Rebased HEAD commit")

    def test_check_sources_reports_bad_sha_and_missing_paths(self, tmp_path: Path) -> None:
        repo, _ = _mk1(tmp_path, "rel", "REL 7.1", {_TMA: "{}"})
        reg = {
            "cbt3": _d("REL", "0.9"),
            _REL_CURRENT: _g("REL", {"7.1": "abcdef0" * 5 + "12345"}),
        }
        reg["beta-primary"] = _g("BETA", {"7.2.50": _SHA_A})
        src = {"cbt3": str(tmp_path / "missing_cbt3"), _REL_CURRENT: str(repo)}
        src["beta-primary"] = str(tmp_path / "missing_beta_repo")
        rep = _chk(tmp_path, reg, src)
        assert rep.ok is False
        by_id = {i.id: i for i in rep.sources}
        assert not by_id["cbt3"].ok and "Directory does not exist" in by_id["cbt3"].errors[0]
        assert not by_id[_REL_CURRENT].ok and "Version 7.1" in by_id[_REL_CURRENT].errors[0]
        bp = by_id["beta-primary"]
        assert not bp.ok and "Git repository path does not exist" in bp.errors[0]

    def test_check_sources_skips_legacy_rel_head_and_reports_unconfigured(
        self, tmp_path: Path
    ) -> None:
        leg_r = tmp_path / "rel_legacy"
        leg_cs = [("REL 6.6", {_TMA: "{}"}), ("Edit README.md", {"README.md": "archived"})]
        leg_shas = fx.make_git_repo(leg_r, leg_cs)
        cur_r, cur_sha = _mk1(tmp_path, "rel_current", "REL 7.2", {_TMA: "{}"})
        reg = {
            "rel-legacy": _g("REL", {"6.6": leg_shas[0]}),
            _REL_CURRENT: _g("REL", {"7.2": cur_sha}),
        }
        reg["beta-primary"] = _g("BETA", {"7.2.50": _SHA_A})
        rep = _chk(tmp_path, reg, {"rel-legacy": str(leg_r), _REL_CURRENT: str(cur_r)})
        assert rep.ok is True and rep.unconfigured == ("beta-primary",)
        by_id = {i.id: i for i in rep.sources}
        assert (
            by_id["rel-legacy"].unmapped_commits == ()
            and by_id[_REL_CURRENT].unmapped_commits == ()
        )

    def test_check_sources_null_disabled_and_empty_beta_head_check(self, tmp_path: Path) -> None:
        cur_r, cur_sha = _mk1(tmp_path, "rel_current", "REL 7.2", {_TMA: "{}"})
        beta_r, beta_sha = _mk1(tmp_path, "beta_primary", "BETA 7.3.50 initial", {_TMA: "{}"})
        reg = {"cbt3": _d("REL", "0.9"), _REL_CURRENT: _g("REL", {"7.2": cur_sha})}
        reg["beta-primary"] = _g("BETA", {})
        rep = _chk(
            tmp_path, reg, {"cbt3": None, _REL_CURRENT: str(cur_r), "beta-primary": str(beta_r)}
        )
        assert rep.ok is True and rep.unconfigured == ("cbt3",)
        bp = {i.id: i for i in rep.sources}["beta-primary"]
        assert bp.mapped_count == 0 and [c.sha for c in bp.unmapped_commits] == [beta_sha]

    def test_load_timeline_ordering_pointers_inheritance_and_dialogue_cache(
        self, synthetic_workspace: _Workspace
    ) -> None:
        ws = synthetic_workspace
        with load_timeline(ws.sources_path, registry_path=ws.registry_path) as tl:
            assert [s.version.label for s in tl.snapshots] == _V5
            assert [s.seq_idx for s in tl.snapshots] == [0, 1, 2, 3, 4]
            assert tl.latest_rel.version.label == "7.2"
            assert tl.previous_rel is not None and tl.previous_rel.version.label == "7.1"
            assert tl.latest_beta is not None and tl.latest_beta.version.label == "7.2.51"
            pb = tl.previous_beta_base
            assert pb is not None and pb.version.label == "7.2.50"
            act_v = [s.version.label for s in tl.active_schema_snapshots()]
            assert act_v == ["7.1", "7.2", "7.2.51"]
            by_label = {s.version.label: s for s in tl.snapshots}
            s09, s72, s50, s51 = (
                by_label["0.9"],
                by_label["7.2"],
                by_label["7.2.50"],
                by_label["7.2.51"],
            )
            assert (s50.readable_is_supplementary, s50.readable_version.label) == (True, "7.2.50")
            assert (s51.readable_is_supplementary, s51.readable_version.label) == (True, "7.2.50")
            assert s51.readable_reader is s50.readable_reader and s51.has_readable is True
            dlg, cbt_dlg = s72.open_dialogue_reader(), s09.open_dialogue_reader()
            assert dlg is s72.open_dialogue_reader() and cbt_dlg is s09.open_dialogue_reader()
            df = dlg.list_files()
            assert any(p.startswith("BinOutput/Talk/") for p in df)
            assert not any(p.startswith("TextMap/") for p in df)
            assert isinstance(dlg, GitSnapshotReader) and isinstance(
                cbt_dlg, DirectorySnapshotReader
            )
            assert isinstance(s72.primary_reader, GitSnapshotReader)
            assert dlg.read_bytes(df[0]) and s72.primary_reader.read_bytes(_TM)

    def test_load_timeline_rel_only_has_no_beta_pointers(
        self, synthetic_workspace: _Workspace
    ) -> None:
        ws = synthetic_workspace
        with load_timeline(ws.sources_rel_only_path, registry_path=ws.registry_path) as tl:
            assert [s.version.label for s in tl.snapshots] == ["0.9", "7.1", "7.2"]
            assert tl.latest_beta is None and tl.previous_beta_base is None
            assert [s.version.label for s in tl.active_schema_snapshots()] == ["7.1", "7.2"]

    def test_beta_readable_fallbacks_to_primary_then_latest_rel(self, tmp_path: Path) -> None:
        r_f = {_TM: '{"1":"rel"}', "Readable/CHS/RelBook_CHS.txt": "rel book"}
        rel_r, rel_s = _mk1(tmp_path, "rel", "REL 7.2", r_f)
        b_p51 = {_TM: '{"1":"b51"}', "Readable/CHS/BetaPrimary_CHS.txt": "primary 51"}
        b_p53 = {_TM: '{"1":"b53"}', "Readable/CHS/BetaPrimary_CHS.txt": "primary 53"}
        b_p54 = {_TM: '{"1":"b54"}', "Readable/CHS/BetaPrimary_CHS.txt": "primary 54"}
        b_p55 = {_TM: '{"1":"b55"}', "Readable/JP/Other_JP.txt": "ignored jp"}
        b_cs = [
            ("BETA 7.2.50", {_TM: '{"1":"b50"}'}),
            ("BETA 7.2.51", b_p51),
            ("BETA 7.2.52", {_TM: '{"1":"b52"}'}),
            ("BETA 7.2.53", b_p53),
            ("BETA 7.2.54", b_p54),
            ("BETA 7.2.55", b_p55),
        ]
        beta_r = tmp_path / "beta"
        b50, b51, b52, b53, b54, b55 = fx.make_git_repo(beta_r, b_cs)
        br_r = tmp_path / "beta-readable"
        br53, br54_empty = fx.make_git_repo(
            br_r,
            [
                ("BR 7.2.53", {"CHS/Supp [Supp_CHS].txt": "supplementary 53"}),
                ("BR 7.2.54 empty", {"JP/Ignored [Supp_JP].txt": "no chs or en"}),
            ],
        )
        bp_map = {
            "7.2.50": b50,
            "7.2.51": b51,
            "7.2.52": b52,
            "7.2.53": b53,
            "7.2.54": b54,
            "7.2.55": b55,
        }
        c1, c2 = (
            _rg(_REL_CURRENT, rel_r, "REL", {"7.2": rel_s}),
            _rg("beta-primary", beta_r, "BETA", bp_map),
        )
        with build_timeline(
            (c1, c2, _rg(_BETA_READABLE, br_r, "BETA", {"7.2.53": br53, "7.2.54": br54_empty}))
        ) as tl:
            assert tl.previous_rel is None
            by_label = {s.version.label: s for s in tl.snapshots}
            s50, s51, s52 = by_label["7.2.50"], by_label["7.2.51"], by_label["7.2.52"]
            s53, s54, s55 = by_label["7.2.53"], by_label["7.2.54"], by_label["7.2.55"]
            assert (s50.readable_is_supplementary, s50.readable_version.label) == (False, "7.2")
            assert s50.readable_reader is tl.latest_rel.primary_reader
            assert (s51.readable_is_supplementary, s51.readable_version.label) == (False, "7.2.51")
            assert s51.readable_reader is s51.primary_reader
            assert (s52.readable_is_supplementary, s52.readable_version.label) == (False, "7.2.51")
            assert s52.readable_reader is s51.primary_reader
            assert (s53.readable_is_supplementary, s53.readable_version.label) == (True, "7.2.53")
            assert (s54.readable_is_supplementary, s54.readable_version.label) == (False, "7.2.54")
            assert s54.readable_reader is s54.primary_reader
            assert (s55.readable_is_supplementary, s55.readable_version.label) == (False, "7.2.54")
            assert s55.readable_reader is s54.primary_reader
        with build_timeline((c1, c2, _rg(_BETA_READABLE, br_r, "BETA", {"7.2.53": br53}))) as tl:
            by_label = {s.version.label: s for s in tl.snapshots}
            s54 = by_label["7.2.54"]
            assert (s54.readable_is_supplementary, s54.readable_version.label) == (False, "7.2.54")
            assert s54.readable_reader is s54.primary_reader

    def test_single_beta_previous_beta_base_is_latest_rel(self, tmp_path: Path) -> None:
        rel_r, rs = _mk1(tmp_path, "rel", "REL 7.2", {_TM: "{}"})
        beta_r, bs = _mk1(tmp_path, "beta", "BETA 7.2.50", {_TM: "{}"})
        c1, c2 = (
            _rg(_REL_CURRENT, rel_r, "REL", {"7.2": rs}),
            _rg("beta-primary", beta_r, "BETA", {"7.2.50": bs}),
        )
        with build_timeline((c1, c2)) as tl:
            assert tl.latest_beta is not None and tl.latest_beta.version.label == "7.2.50"
            assert tl.previous_beta_base is tl.latest_rel

    @pytest.mark.parametrize("extra_specs", [s for _, s in _BAD_TL], ids=[n for n, _ in _BAD_TL])
    def test_build_timeline_direct_rejects_retired_orphan_duplicate_and_closes_sessions(
        self, tmp_path: Path, extra_specs: list[tuple[str, str, Channel, str]]
    ) -> None:
        dirs = {name: tmp_path / name for name in ("rel", "beta", "supp")}
        for d in dirs.values():
            d.mkdir()
        extra = tuple(_rd(sid, dirs[dn], ch, ver) for sid, dn, ch, ver in extra_specs)
        cfgs = (_rd("rel-current", dirs["rel"], "REL", "7.2"), *extra)
        fx.assert_raises(SourceError, build_timeline, cfgs)

    def test_empty_tree_paths_and_missing_files(self, tmp_path: Path) -> None:
        dir_root, tme = tmp_path / "dir", "TextMap/TextMapEN.json"
        repo, sha = _mk1(tmp_path, "repo", "init", {tme: '{"1": "a"}'})
        (dir_root / "TextMap").mkdir(parents=True)
        (dir_root / tme).write_text('{"1": "a"}', encoding="utf-8")
        with GitSnapshotReader(repo, sha, tree_paths=()) as g_empty:
            assert g_empty.list_files() == ()
            fx.assert_raises(FileNotFoundError, g_empty.read_bytes, tme)
            fx.assert_raises(FileNotFoundError, g_empty.read_bytes_batch, [tme])
        with DirectorySnapshotReader(dir_root, tree_paths=()) as d_empty:
            assert d_empty.list_files() == ()

    def test_load_manifest_pin_validates_format_and_missing_file(self, tmp_path: Path) -> None:
        pin_file = tmp_path / "manifest.sha256"
        upper_sha = "AB" * 32
        pin_file.write_text(f"  {upper_sha} \n", encoding="utf-8")
        assert config_loader.load_manifest_pin(pin_file) == upper_sha.lower()

        pin_file.write_text("not-a-sha256\n", encoding="utf-8")
        fx.assert_raises(config_models.ConfigError, config_loader.load_manifest_pin, pin_file)

        pin_file.write_text("", encoding="utf-8")
        fx.assert_raises(config_models.ConfigError, config_loader.load_manifest_pin, pin_file)

        fx.assert_raises(
            config_models.ConfigError,
            config_loader.load_manifest_pin,
            tmp_path / "missing.sha256",
        )

    def test_trailing_carried_over_subtitle_detection(self, tmp_path: Path) -> None:
        sub_a = "1\n00:00:01,000 --> 00:00:02,000\n字幕甲\n"
        sub_b = "1\n00:00:01,000 --> 00:00:02,000\n字幕乙\n"
        repo = tmp_path / "rel_sub"
        shas = fx.make_git_repo(
            repo,
            [
                ("7.0", {_TM: '{"1": "a"}', "Subtitle/CHS/S1.srt": sub_a}),
                ("7.1", {_TM: '{"1": "b"}', "Subtitle/CHS/S1.srt": sub_a}),
                ("7.2", {_TM: '{"1": "c"}', "Subtitle/CHS/S1.srt": sub_b}),
                ("7.3", {_TM: '{"1": "d"}', "Subtitle/CHS/S1.srt": sub_b}),
                ("7.4", {_TM: '{"1": "e"}', "Subtitle/CHS/S1.srt": sub_b}),
            ],
        )
        reg = fx.write_json(
            tmp_path / "reg.json",
            {
                _REL_CURRENT: _g(
                    "REL",
                    {
                        "7.0": shas[0],
                        "7.1": shas[1],
                        "7.2": shas[2],
                        "7.3": shas[3],
                        "7.4": shas[4],
                    },
                )
            },
        )
        src = fx.write_json(tmp_path / "src.json", {_REL_CURRENT: str(repo)})
        with load_timeline(src, registry_path=reg) as tl:
            flags = [
                (s.version.label, s.subtitle_carried_over, s.has_subtitle) for s in tl.rel_snapshots
            ]
        assert flags == [
            ("7.0", False, True),
            ("7.1", False, True),
            ("7.2", False, True),
            ("7.3", True, False),
            ("7.4", True, False),
        ]

        dir_prev = tmp_path / "dir_prev"
        dir_curr = tmp_path / "dir_curr"
        for root, tm_val in ((dir_prev, '{"1": "a"}'), (dir_curr, '{"1": "b"}')):
            for rel, content in ((_TM, tm_val), ("Subtitle/CHS/S1.srt", sub_a)):
                target = root / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
        dir_reg = fx.write_json(
            tmp_path / "dir_reg.json",
            {"d1": _d("REL", "7.2"), "d2": _d("REL", "7.3")},
        )
        dir_src = fx.write_json(
            tmp_path / "dir_src.json", {"d1": str(dir_prev), "d2": str(dir_curr)}
        )
        with load_timeline(dir_src, registry_path=dir_reg) as tl:
            assert [(s.version.label, s.subtitle_carried_over) for s in tl.rel_snapshots] == [
                ("7.2", False),
                ("7.3", True),
            ]

    def test_check_sources_reports_upstream_directory_coverage(self, tmp_path: Path) -> None:
        rel_repo = tmp_path / "rel_cov"
        shas = fx.make_git_repo(
            rel_repo,
            [
                (
                    "REL 7.2",
                    {
                        _TM: '{"1":"a"}',
                        "Readable/CHS/B1.txt": "r1",
                        "Subtitle/CHS/S1.srt": "1\n00:00:01,000 --> 00:00:02,000\ns1\n",
                        "ExcelBinOutput/A.json": "[]",
                        "BinOutput/Talk/1.json": "{}",
                    },
                ),
                (
                    "REL 7.3",
                    {
                        _TM: '{"1":"b"}',
                        "Readable/CHS/B1.txt": "r2",
                        "Subtitle/CHS/S1.srt": "1\n00:00:01,000 --> 00:00:02,000\ns1\n",
                        "ExcelBinOutput/A.json": "[1]",
                        "BinOutput/Talk/1.json": '{"a":1}',
                    },
                ),
                (
                    "REL 7.4 unmapped",
                    {
                        _TM: '{"1":"c"}',
                        "Readable/CHS/B1.txt": "r2",
                        "Subtitle/CHS/S1.srt": "1\n00:00:01,000 --> 00:00:02,000\ns1\n",
                        "ExcelBinOutput/A.json": "[1]",
                        "BinOutput/Talk/1.json": '{"a":1}',
                    },
                ),
            ],
        )
        br_repo, br_sha = _mk1(tmp_path, "br_cov", "7.3.50", {"CHS/B1 [B1].txt": "x"})
        reg = {
            _REL_CURRENT: _g("REL", {"7.2": shas[0], "7.3": shas[1]}),
            "beta-primary": _g("BETA", {}),
            _BETA_READABLE: _g("BETA", {}),
        }
        src = {
            _REL_CURRENT: str(rel_repo),
            "beta-primary": str(rel_repo),
            _BETA_READABLE: str(br_repo),
        }
        rep = _chk(tmp_path, reg, src)
        by_id = {item.id: item for item in rep.sources}
        rel_item = by_id[_REL_CURRENT]
        assert rel_item.latest_dirs_present == (
            "BinOutput",
            "ExcelBinOutput",
            "Readable",
            "Subtitle",
            "TextMap",
        )
        assert rel_item.latest_dirs_changed == (
            "BinOutput",
            "ExcelBinOutput",
            "Readable",
            "TextMap",
        )
        assert len(rel_item.unmapped_commits) == 1
        assert rel_item.unmapped_commits[0].dirs_changed == ("TextMap",)
        br_item = by_id[_BETA_READABLE]
        assert len(br_item.unmapped_commits) == 1
        assert br_item.unmapped_commits[0].sha == br_sha
        assert br_item.unmapped_commits[0].dirs_present == ("CHS",)
        assert br_item.unmapped_commits[0].dirs_changed == ("CHS",)
