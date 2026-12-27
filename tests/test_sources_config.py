from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from homodgcat.config import loader, models
from homodgcat.core import types, version
from homodgcat.sources import base, checker, dir_reader, git_reader, timeline

from . import _fixtures as fx

type _Files = Sequence[tuple[str, Mapping[str, str | bytes]]]
type _RSC = models.ResolvedSourceConfig
_ER, _SH = fx.assert_raises, {"a": "1" * 40, "b": "2" * 40, "c": "3" * 40}
_RC, _BR, _BP = models.REL_CURRENT_SOURCE_ID, models.BETA_READABLE_SOURCE_ID, "beta-primary"
_TM, _TMA, _ID = "TextMap/TextMapCHS.json", "TextMap/a.json", {"rc": _RC, "br": _BR, "bp": _BP}
_BAD_RS = """\
| rel-current :d:R:7.1|rc:d:B:7.2.50|rc:d:R:7.2;br:d:R:7.1|rc:g:R:|beta-only:g:B:7.2.50=a|\
rel-a:d:R:7.1;rc:g:R:7.1=a|rc:d:R:7.1;ba:g:B:7.2.50=a;bb:g:B:7.2.50=b|rc:g:R:7.2=a;bp:g:B:7.1.50=b|\
rc:g:R:7.2=a;bp:g:B:7.2.50=b;br:g:B:7.2.51=c|rc:g:R:7.2=a;bp:g:B:7.2.50=b;br:g:B:7.1.50=c|\
rc:g:R:7.2=abc12|rc:g:R:7.2=zzzzzzzz|rc:g:R:7.2.50=a|cbt3:d:R:7.2.1|rc:d:R:7.2:X"""


def _reg(spec: str) -> dict[str, object]:
    out: dict[str, object] = {}
    for p in spec.split(";") if spec else ():
        sid, kd, ch_, val, *ex = p.split(":")
        ch = "REL" if ch_ == "R" else "BETA"
        if kd == "d":
            e: dict[str, object] = {"kind": "directory", "channel": ch, "version": val}
            out[_ID.get(sid, sid)] = e | ({"extra_field": True} if ex else {})
        else:
            cs = {k: _SH.get(v, v) for k, _, v in (x.partition("=") for x in val.split(",") if x)}
            out[_ID.get(sid, sid)] = {"kind": "git", "channel": ch, "commits": cs}
    return out


def _mk(tmp: Path, n: str, cs: _Files) -> tuple[Path, list[str]]:
    return (r := tmp / n), fx.make_git_repo(r, cs)


def _chk(tmp: Path, spec: str, src: Mapping[str, object]) -> checker.SourceCheckReport:
    sp, rp = fx.write_json(tmp / "s.json", src), fx.write_json(tmp / "r.json", _reg(spec))
    return checker.check_sources(sp, registry_path=rp)


def _rc(sid: str, p: Path, ch: types.Channel, vc: str | dict[str, str]) -> _RSC:
    pv, cls = version.parse_version, models.ResolvedSourceConfig
    if isinstance(vc, str):
        return cls(id=sid, path=p, kind="directory", channel=ch, version=pv(vc))
    cs = {pv(v, channel=ch): s for v, s in vc.items()}
    return cls(id=sid, path=p, kind="git", channel=ch, commits=cs)


def _wf(root: Path, files: Mapping[str, str | bytes]) -> None:
    for rel, data in files.items():
        (p := root / rel).parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))


def test_config_loaders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cl, wj, ce, t = loader, fx.write_json, models.ConfigError, tmp_path
    es = cl.load_registry(wj(t / "r", _reg("cbt3:d:R:0.9;rc:g:R:7.2=b,7.1=a;bp:g:B:"))).entries
    assert ([v.label for v in es[_RC].commits], es[_BP].commits) == (["7.1", "7.2"], {})
    assert es["cbt3"].version == version.parse_version("0.9", channel="REL")
    for fn in (cl.load_registry, cl.load_substitutions, cl.load_manifest_pin):
        _ER(ce, fn, t / "no.json")
    for s in _BAD_RS.split("|"):
        _ER(ce, cl.load_registry, wj(t / "r.json", _reg(s)))
    d, ac = t / "root", (t / "abs_cbt3").resolve()
    monkeypatch.chdir(t)
    src = wj(d / "sources.json", {_RC: "./repos/rel", "bp": None, "cbt3": str(ac)})
    assert cl.load_local_sources(src) == {_RC: (d / "repos/rel").resolve(), "bp": None, "cbt3": ac}
    (bad := t / "bad.json").write_text("{not valid json", encoding="utf-8")
    for bp in (wj(t / "b.json", {_RC: "   "}), bad):
        _ER(ce, cl.load_local_sources, bp)
    freg = wj(t / "f.json", _reg("cbt3:d:R:0.9;rc:g:R:7.2=a;bp:g:B:7.2.50=b;br:g:B:7.2.50=c"))
    sp = wj(t / "s.json", {_RC: "repos/rel", "cbt3": None, _BP: None, _BR: None})
    cfgs = cl.load_sources_config(sp, registry_path=freg)
    assert [c.id for c in cfgs] == [_RC] and cfgs[0].path == (t / "repos/rel").resolve()
    bs_s = f'[{{"{_RC}":"rel","ghost-source":null}},{{"cbt3":"cbt3"}},'
    bs_s += f'{{"cbt3":"cbt3","{_RC}":null}},{{"{_RC}":"rel","{_BP}":null,"{_BR}":"br"}}]'
    for pay in json.loads(bs_s):
        _ER(ce, cl.load_sources_config, wj(t / "s.json", pay), registry_path=freg)
    s_d = fx.default_substitutions_dict()
    tbl = cl.load_substitutions(wj(t / "subs.json", s_d))
    tr = tbl.talk_role
    assert (tbl.nickname("CHS"), tbl.nickname("EN")) == ("旅行者", "Traveler")
    assert (tbl.realname(1, "EN"), tbl.realname("999", "CHS")) == ("Wanderer", None)
    assert (tr("TALK_ROLE_MATE_AVATAR", "CHS"), tr("TALK_ROLE_NPC", "EN")) == ("反主", None)
    r_ = json.dumps(s_d).replace
    for body in (json.dumps(s_d | {"extra": 1}), r_('"Traveler"', '"   "'), r_('"1":', '"abc":')):
        (p := t / "bs.json").write_text(body, encoding="utf-8")
        _ER(ce, cl.load_substitutions, p)
    (pin := t / "m.sha256").write_text(f"  {'AB' * 32} \n", encoding="utf-8")
    assert cl.load_manifest_pin(pin) == ("ab" * 32)
    for bad_p in ("not-a-sha256\n", ""):
        pin.write_text(bad_p, encoding="utf-8")
        _ER(ce, cl.load_manifest_pin, pin)


def test_readers_timeline(synthetic_workspace: fx.SyntheticWorkspace, tmp_path: Path) -> None:
    dsr, gsr, t = dir_reader.DirectorySnapshotReader, git_reader.GitSnapshotReader, tmp_path
    grs, se, rbb = git_reader.GitRepoSession, base.SourceError, base.read_bytes_batch
    ws, bt, lt = synthetic_workspace, timeline.build_timeline, timeline.load_timeline
    ex_ = "Extra/note.txt"
    df_s = f'{_TM}={{"1":"a"}}|TextMap/.DS_Store=junk|TextMap/.hidden_dir/nested.json={{}}|'
    df_s += f".git/HEAD=ref: refs/heads/main\n|{ex_}=extra-note|../outside.txt=secret"
    _wf(root := t / "snap", dict(p.partition("=")[::2] for p in df_s.split("|")))
    with dsr(root) as rdr:
        assert rdr.list_files() == (_TM,) and rdr.has_file(f"./{_TM}")
        assert rdr.has_file("TextMap\\TextMapCHS.json")
        hid_s = f"TextMap/.DS_Store TextMap/.hidden_dir/nested.json {ex_} ../outside.txt"
        assert not any(rdr.has_file(h) for h in hid_s.split())
        for b in ("../outside.txt", ex_, "TextMap/.DS_Store"):
            _ER(FileNotFoundError, rdr.read_bytes, b)
            _ER(FileNotFoundError, rdr.read_bytes_batch, [_TM, b])
        assert (rbb(rdr, []), rbb(rdr, [_TM])) == ([], [b'{"1":"a"}'])
        with rdr.with_tree_paths(None) as ar:
            assert (ar.list_files(), ar.list_files("Extra")) == ((ex_, _TM), (ex_,))
            assert ar.read_bytes_batch([ex_, _TM]) == [b"extra-note", b'{"1":"a"}']
    _ER(se, dsr, t / "missing_dir")
    large, btq, nl = b"0123456789abcdef" * 16_384, "BinOutput/Talk/Quest/1.json", b"alpha\nline2"
    p10, lb = [f"TextMap/file_{i:02d}.txt" for i in range(10)], "TextMap/large_blob.bin"
    e10, rbf = [f"payload-{i}".encode() for i in range(10)], "Readable/CHS/风之书.txt"
    fs: dict[str, str | bytes] = {p: f"payload-{i}" for i, p in enumerate(p10)}
    fs |= {lb: large, btq: '{"talkId": 1}', "TextMap/nl.txt": nl, rbf: "风之书正文"}
    repo, [sha] = _mk(t, "repo", [("initial", fs)])
    with gsr(repo, sha[:10]) as rdr:
        lf = rdr.list_files()
        assert rdr.commit_sha == sha and rdr.read_bytes(lb) == large
        assert {p10[0], rbf} <= set(lf) and btq not in lf
        assert rdr.blob_oid("TextMap/absent.txt") is None
        oids, oa = [o for p in p10 if (o := rdr.blob_oid(p))], rdr.blob_oid("TextMap/nl.txt")
        assert len(oids) == 10 and len(oids[0]) == 40 and oa is not None
        assert rdr.read_bytes_batch(p10 * 7) == e10 * 7
        sz = rdr.blob_sizes("TextMap")
        assert (sz[lb], sz[p10[0]]) == (len(large), 9)
        with rdr.with_tree_paths(base.DIALOGUE_TREE_PATHS) as sib:
            assert (sib.list_files(), sib.read_bytes(btq)) == ((btq,), b'{"talkId": 1}')
        assert rdr.read_bytes(rbf) == "风之书正文".encode()
    _ER(se, gsr, repo, "deadbeef" * 5)
    with grs(repo) as ses:
        rb, ob, oc, ix = ses.read_blobs, oids[1], oids[2], (0, 2, 0, 1, 2)
        assert rb(oids, chunk_size=3) == e10 and ses.list_tree(sha)["TextMap/nl.txt"] == oa
        assert rb([oids[i] for i in ix], chunk_size=2) == [e10[i] for i in ix]
        _ER(FileNotFoundError, rb, ["0" * 40], path_hints=["TextMap/missing.txt"])
        assert rb([oa]) == [nl]
        _ER(FileNotFoundError, rb, [oa, "0" * 40, ob, oc], path_hints=list("ambc"), chunk_size=4)
        assert (rb([ob]), rb([oc, oa], chunk_size=2)) == ([e10[1]], [e10[2], nl])
        _ER(ValueError, rb, [oa], chunk_size=0)
        _ER(ValueError, rb, [oa, ob], path_hints=["only-one"])
    _ER(se, ses.read_blobs, [oa])
    with gsr(repo, sha, tree_paths=()) as ge, dsr(root, tree_paths=()) as de:
        assert ge.list_files() == de.list_files() == ()
        _ER(FileNotFoundError, ge.read_bytes, "TextMap/nl.txt")
        _ER(FileNotFoundError, ge.read_bytes_batch, ["TextMap/nl.txt"])
    rep = checker.check_sources(ws.sources_path, registry_path=ws.registry_path)
    by_id = {i.id: i for i in rep.sources}
    assert rep.ok and len(by_id) == 4 and all(i.ok and not i.unmapped_commits for i in rep.sources)
    assert (by_id[_RC].mapped_count, by_id[_RC].latest_mapped_version) == (2, "7.2")
    ucs = [("REL 7.1", {_TMA: "{}"}), ("Unmapped intermediate", {_TMA: '{"1":"x"}'})]
    r_u, shas = _mk(t, "unm", [*ucs, ("Unmapped tip", {_TMA: '{"1":"y"}'})])
    uc_r = (ru := _chk(t, f"rc:g:R:7.1={shas[0]}", {_RC: str(r_u)})).sources[0].unmapped_commits
    assert ru.ok and ru.sources[0].ok and [c.sha for c in uc_r] == [shas[2], shas[1]]
    assert [c.subject for c in uc_r] == ["Unmapped tip", "Unmapped intermediate"]
    r_div, [mapped] = _mk(t, "div", [("REL 7.1", {_TMA: "{}"})])
    for ga in ("checkout --orphan rebased", "rm -rf --ignore-unmatch ."):
        fx.git_run(r_div, *ga.split())
    _wf(r_div, {_TMA: '{"new": 1}'})
    for ga in (("add", "-A"), ("commit", "-q", "-m", "Rebased HEAD commit")):
        fx.git_run(r_div, *ga)
    head = fx.git_run(r_div, "rev-parse", "HEAD")
    us = (rd := _chk(t, f"rc:g:R:7.1={mapped}", {_RC: str(r_div)})).sources[0].unmapped_commits
    assert rd.ok and [(c.sha, c.subject) for c in us] == [(head, "Rebased HEAD commit")]
    src_b = {"cbt3": str(t / "m_c"), _RC: str(r_div), _BP: str(t / "m_b")}
    rb = _chk(t, f"cbt3:d:R:0.9;rc:g:R:7.1={'abcdef0' * 5}12345;bp:g:B:7.2.50=a", src_b)
    bid = {i.id: i.errors[0] for i in rb.sources}
    assert not rb.ok and "Directory does not exist" in bid["cbt3"] and "Version 7.1" in bid[_RC]
    assert "Git repository path does not exist" in bid[_BP]
    leg_r, lsh = _mk(t, "leg", [("REL 6.6", {_TMA: "{}"}), ("Edit README.md", {"README.md": "a"})])
    rl_sp = f"rel-legacy:g:R:6.6={lsh[0]};rc:g:R:7.2={head};bp:g:B:7.2.50=a"
    rl = _chk(t, rl_sp, {"rel-legacy": str(leg_r), _RC: str(r_div)})
    assert rl.ok and rl.unconfigured == (_BP,) and all(not i.unmapped_commits for i in rl.sources)
    re_s = {"cbt3": None, _RC: str(r_div), _BP: str(r_div)}
    re_ = _chk(t, f"cbt3:d:R:0.9;rc:g:R:7.2={head};bp:g:B:", re_s)
    bp_i = {i.id: i for i in re_.sources}[_BP]
    assert re_.ok and re_.unconfigured == ("cbt3",) and bp_i.mapped_count == 0
    assert [c.sha for c in bp_i.unmapped_commits] == [head]
    srt, sf = "1\n00:00:01,000 --> 00:00:02,000\n字幕", "Subtitle/CHS/S1.srt"
    ek, bk = "ExcelBinOutput/A.json", "BinOutput/Talk/1.json"
    c1 = {_TM: '{"1":"a"}', "Readable/CHS/B1.txt": "r1", sf: f"{srt}甲\n", ek: "[]", bk: "{}"}
    c2 = c1 | {_TM: '{"1":"b"}', "Readable/CHS/B1.txt": "r2", ek: "[1]", bk: '{"a":1}'}
    cov_r, cs = _mk(t, "cov", [("7.2", c1), ("7.3", c2), ("7.4", c2 | {_TM: '{"1":"c"}'})])
    br_c, [br_s] = _mk(t, "br_cov", [("7.3.50", {"CHS/B1 [B1].txt": "x"})])
    src_c = {_RC: str(cov_r), _BP: str(cov_r), _BR: str(br_c)}
    c_sp = f"rc:g:R:7.2={cs[0]},7.3={cs[1]};bp:g:B:;br:g:B:"
    cid = {i.id: i for i in _chk(t, c_sp, src_c).sources}
    dp = ("BinOutput", "ExcelBinOutput", "Readable", "Subtitle", "TextMap")
    assert (cid[_RC].latest_dirs_present, cid[_RC].latest_dirs_changed) == (dp, dp[:3] + dp[4:])
    assert [u.dirs_changed for u in cid[_RC].unmapped_commits] == [("TextMap",)]
    br_u = [(u.sha, u.dirs_present, u.dirs_changed) for u in cid[_BR].unmapped_commits]
    assert br_u == [(br_s, ("CHS",), ("CHS",))]
    with lt(ws.sources_path, registry_path=ws.registry_path) as tl:
        vs = ("0.9", "7.1", "7.2", "7.2.50", "7.2.51")
        assert [(s.seq_idx, s.version.label) for s in tl.snapshots] == list(enumerate(vs))
        pts = (tl.latest_rel, tl.previous_rel, tl.latest_beta, tl.previous_beta_base)
        assert [s.version.label if s else None for s in pts] == ["7.2", "7.1", "7.2.51", "7.2.50"]
        assert [s.version.label for s in tl.active_schema_snapshots()] == ["7.1", "7.2", "7.2.51"]
        s09, _, s72, s50, s51 = tl.snapshots
        for s in (s50, s51):
            assert (s.readable_is_supplementary, s.readable_version.label) == (True, "7.2.50")
        assert s51.has_readable and s51.readable_reader is s50.readable_reader
        dlg, cbt = s72.open_dialogue_reader(), s09.open_dialogue_reader()
        assert dlg is s72.open_dialogue_reader() and cbt is s09.open_dialogue_reader()
        df = dlg.list_files()
        assert any(p.startswith("BinOutput/Talk/") for p in df)
        assert not any(p.startswith("TextMap/") for p in df)
        assert isinstance(dlg, gsr) and isinstance(cbt, dsr) and isinstance(s72.primary_reader, gsr)
        assert dlg.read_bytes(df[0]) and s72.primary_reader.read_bytes(_TM)
    with lt(ws.sources_rel_only_path, registry_path=ws.registry_path) as tl:
        assert [s.version.label for s in tl.snapshots] == ["0.9", "7.1", "7.2"]
        assert tl.latest_beta is None and tl.previous_beta_base is None
        assert [s.version.label for s in tl.active_schema_snapshots()] == ["7.1", "7.2"]
    rel_r, [rel_s] = _mk(t, "frel", [("7.2", {_TM: '{"1":"rel"}', "Readable/CHS/R.txt": "r"})])
    bp = "Readable/CHS/BetaPrimary_CHS.txt"
    be = {51: {bp: "p51"}, 53: {bp: "p53"}, 54: {bp: "p54"}, 55: {"Readable/JP/Other.txt": "j"}}
    b_cs: _Files = [(f"7.2.{n}", {_TM: f'{{"1":"b{n}"}}'} | be.get(n, {})) for n in range(50, 56)]
    beta_r, bsh = _mk(t, "fbeta", b_cs)
    br_cs = [("53", {"CHS/Supp [S_CHS].txt": "s53"}), ("54", {"JP/Ig [S_JP].txt": "jp"})]
    br_r, (br53, br54) = _mk(t, "fbr", br_cs)
    c1_ = _rc(_RC, rel_r, "REL", {"7.2": rel_s})
    c2_ = _rc(_BP, beta_r, "BETA", dict(zip((v for v, _ in b_cs), bsh, strict=True)))
    c3_ = _rc(_BR, br_r, "BETA", {"7.2.53": br53, "7.2.54": br54})
    with bt((c1_, c2_, c3_)) as tl:
        bl = {s.version.label: s for s in tl.snapshots}
        assert tl.previous_rel is None and bl["7.2"] is tl.latest_rel
        ef_s = "50:0:7.2 51:0:7.2.51 52:0:7.2.51 53:1:7.2.53 54:0:7.2.54 55:0:7.2.54"
        for v_, sp_, r in (x.split(":") for x in ef_s.split()):
            s = bl[f"7.2.{v_}"]
            assert (s.readable_is_supplementary, s.readable_version.label) == (sp_ == "1", r)
        for a, b in (("7.2.50", "7.2"), ("7.2.52", "7.2.51"), ("7.2.55", "7.2.54")):
            assert bl[a].readable_reader is bl[b].primary_reader
    with bt((c1_, c2_, _rc(_BR, br_r, "BETA", {"7.2.53": br53}))) as tl:
        s54 = {s.version.label: s for s in tl.snapshots}["7.2.54"]
        assert (s54.readable_is_supplementary, s54.readable_version.label) == (False, "7.2.54")
        assert s54.readable_reader is s54.primary_reader
    with bt((c1_, _rc(_BP, beta_r, "BETA", {"7.2.50": bsh[0]}))) as tl:
        assert tl.latest_beta is not None and tl.latest_beta.version.label == "7.2.50"
        assert tl.previous_beta_base is tl.latest_rel
    for sp_ in ("bp:B:7.1.53", "bp:B:7.2.54;br:B:7.2.53", "rel-dup:R:7.2"):
        xs = [x.split(":") for x in sp_.split(";")]
        ex = (_rc(_ID.get(a, a), t, "REL" if c == "R" else "BETA", v) for a, c, v in xs)
        _ER(base.SourceError, bt, (_rc(_RC, t, "REL", "7.2"), *ex))
    sub_cs = [(f"7.{i}", {_TM: f'{{"1":"{i}"}}', sf: f"{srt}{'甲乙'[i >= 2]}\n"}) for i in range(5)]
    sp, rp = fx.make_multi_repo_timeline(t / "sub_co", rel=sub_cs)
    with lt(sp, registry_path=rp) as tl:
        rs = tl.rel_snapshots
        got_c = [(s.version.label, s.subtitle_carried_over, s.has_subtitle) for s in rs]
        assert got_c == [(f"7.{i}", i >= 3, i < 3) for i in range(5)]
    for rt, tv in ((t / "dp", '{"1":"a"}'), (t / "dc", '{"1":"b"}')):
        _wf(rt, {_TM: tv, sf: f"{srt}甲\n"})
    dr_p = fx.write_json(t / "dr.json", _reg("d1:d:R:7.2;d2:d:R:7.3"))
    ds_p = fx.write_json(t / "ds.json", {"d1": str(t / "dp"), "d2": str(t / "dc")})
    with lt(ds_p, registry_path=dr_p) as tl:
        got_d = [(s.version.label, s.subtitle_carried_over) for s in tl.rel_snapshots]
        assert got_d == [("7.2", False), ("7.3", True)]
