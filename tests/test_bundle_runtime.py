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
from collections.abc import Sequence
from compression import zstd
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext
from functools import partial
from pathlib import Path

import msgspec
import pytest

from homodgcat.bundle import archive, connection, manifest, models
from homodgcat.query import BundleSearcher, QueryLimits, QuestCollectionContent, SearchRequest

from . import _fixtures as fx
from . import _sql_fixtures as sql_fx

type _BP = tuple[Path, models.Manifest]
type _Mem = tuple[str, bytes] | tuple[str, bytes, str]
_ER, _Z64 = fx.assert_raises, "0" * 64
_MFS = "built_at_utc latest_rel previous_rel latest_beta previous_beta_base effective_latest sha256"
_SUBPROC_CLOSE_SCRIPT = """\
import pathlib,pytest,sqlite3 as sq,sys,threading as th,time
from homodgcat.bundle.connection import SqliteConnectionPool as P
q='WITH RECURSIVE c(x)AS(SELECT 1 UNION ALL SELECT x+1 FROM c WHERE x<50000)SELECT COUNT(*)FROM c'
for _ in range(20):
 bc,ev,ce,bad=P(pathlib.Path(sys.argv[1])),th.Event(),[],[]
 def w():
  try:
   while 1:
    with bc.acquire() as c: ev.set();c.execute(q).fetchone()
  except sq.ProgrammingError: ce.append(1)
  except Exception as e: bad.append(repr(e))
 ts=[th.Thread(target=w)for _ in(0,1)];[t.start()for t in ts];assert ev.wait(5);time.sleep(.002)
 bc.close();[t.join(10)for t in ts];assert not(bad or any(t.is_alive()for t in ts))and len(ce)==2
 with pytest.raises(sq.ProgrammingError): bc.acquire().__enter__().execute('SELECT 1')"""


def _wtar(ap: Path, mems: Sequence[_Mem]) -> Path:
    ap.parent.mkdir(parents=True, exist_ok=True)
    with zstd.open(ap, mode="wb") as zf, tarfile.open(fileobj=zf, mode="w|") as tf:
        for m in mems:
            ti = tarfile.TarInfo(m[0])
            if len(m) == 2:
                ti.size = len(m[1])
            else:
                ti.type, ti.linkname = m[1], m[2]
            tf.addfile(ti, io.BytesIO(m[1]) if len(m) == 2 else None)
    return ap


def _has(obj: object, **exp: object) -> None:
    assert all(getattr(obj, k) == v for k, v in exp.items()), (obj, exp)


def _fail_i(bdir: Path, err: str) -> None:
    rep = manifest.inspect_bundle(bdir)
    _has(rep, checksums_ok=False, counts=None, versions=[])
    assert any(err in e for e in rep.checksum_errors)


def test_bundle_runtime_contracts(
    synthetic_workspace: fx.SyntheticWorkspace,
    compiled_bundle_rel_beta: _BP,
    compiled_bundle_rel_only: _BP,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bdir, m, am, mm, t = *compiled_bundle_rel_beta, archive, manifest, tmp_path
    rm_, ib, vbc = mm.read_manifest_with_sha256, mm.inspect_bundle, mm.verify_bundle_checksums
    ia, ub, pb, da, db = am.inspect_archive, am.unpack_bundle, am.pack_bundle, t / "m_a", t / "m_b"
    rev = msgspec.structs.replace(m, sha256=dict(reversed(list(m.sha256.items()))))
    ba, bb_ = mm.write_manifest(da, m).read_bytes(), mm.write_manifest(db, rev).read_bytes()
    bd = json.loads(ba)
    assert ba == bb_ and ba.endswith(b"\n") and set(bd) == set(_MFS.split())
    assert rm_(da)[0] == rm_(db)[0] == m
    for k, v in (("versions", []), ("counts", {}), ("bundle_schema_version", 18)):
        (db / "manifest.json").write_text(json.dumps(bd | {k: v}), encoding="utf-8")
        _ER(msgspec.ValidationError, rm_, db)
    sha_g = mm.compute_file_sha256(da / "manifest.json")
    assert rm_(da) == rm_(da, expected_manifest_sha256=sha_g.upper()) == (m, sha_g)
    for sha, pat in ((_Z64, "sha256 mismatch"), ("not-a-sha256", "64 hex characters")):
        _ER(ValueError, rm_, da, expected_manifest_sha256=sha, match=pat)
    _ER(FileNotFoundError, rm_, t / "no_mf")
    rep, exp_sha = (iv := partial(ib, bdir))(), mm.compute_file_sha256(bdir / "manifest.json")
    _has(rep, checksums_ok=True, checksum_errors=[], manifest=m, manifest_sha256=exp_sha)
    nv = iv(verify_checksums=False, include_counts=False, expected_manifest_sha256=exp_sha.upper())
    _has(nv, manifest_sha256=exp_sha, versions=[], counts=None)
    vl = ["0.9", "7.1", "7.2", "7.2.50", "7.2.51"]
    em = [(("REL" if i < 3 else "BETA"), i, True, i < 4) for i in range(5)]
    assert [v.label for v in rep.versions] == vl
    assert [(v.channel, v.seq_idx, v.has_textmap, v.has_readable) for v in rep.versions] == em
    rd = (rep.counts.dialogue or {})["REL"] if rep.counts else None
    assert rep.counts and rep.counts.versions == 5 and rep.counts.distinct_texts > 0 and rd
    assert min(rd.quests, rd.lines, rd.speakers) > 0 and "quest" in rd.collections_by_kind
    assert rd.collections == sum(rd.collections_by_kind.values())
    assert rep.total_size_bytes > rep.sqlite_size_bytes > 0 and rep.schema_files
    assert min(rep.schemas_size_bytes, rep.tantivy_chs_size_bytes, rep.tantivy_en_size_bytes) > 0
    assert all(f"schemas/{n}" in m.sha256 for n in rep.schema_files)
    leg, cdir, tamp = (shutil.copytree(bdir, t / n) for n in "nit")
    shutil.rmtree(leg / "schemas")
    no_s = {k: v for k, v in m.sha256.items() if not k.startswith("schemas/")}
    mm.write_manifest(leg, msgspec.structs.replace(m, sha256=no_s))
    _has(ib(leg), checksums_ok=True, schema_files=[], schemas_size_bytes=0)
    (leg / "data.sqlite").rename(leg / "bundle.sqlite")
    l_sha = {("bundle.sqlite" if k == "data.sqlite" else k): v for k, v in no_s.items()}
    mm.write_manifest(leg, msgspec.structs.replace(m, sha256=l_sha))
    _fail_i(leg, msg_l := "missing required manifest entry: data.sqlite")
    assert not ib(leg, include_counts=False).checksums_ok
    _ER(FileNotFoundError, pb, leg, t / "leg.tar.zst", level=1)
    _ER(ValueError, BundleSearcher, leg, manifest_sha256=None, verify_checksums=True, match=msg_l)
    ig_s = ".DS_Store tantivy/chs/.DS_Store ._data.sqlite tantivy/chs/._meta "
    ig_s += "tantivy/chs/.tantivy-meta.lock tantivy/en/.tantivy-writer.lock"
    for rel in ig_s.split():
        (cdir / rel).write_bytes(b"" if rel.endswith(".lock") else b"mac")
    assert "tantivy/chs/.managed.json" in m.sha256 and mm.collect_bundle_checksums(cdir) == m.sha256
    assert vbc(cdir, m) == [] and ib(cdir).tantivy_chs_size_bytes == rep.tantivy_chs_size_bytes
    _has(ib(cdir), checksums_ok=True, checksum_errors=[], total_size_bytes=rep.total_size_bytes)
    ap, unp = t / "arcs/bundle.tar.zst", t / "unp"
    assert pb(cdir, ap, level=1, nb_workers=1) == ap.resolve() and ap.is_file()
    ar = ia(ap, expected_manifest_sha256=exp_sha)
    _has(ar, manifest=m, manifest_sha256=exp_sha, checksums_ok=True, checksum_errors=[])
    _has(ar, archive_path=str(ap.resolve()), archive_size_bytes=ap.stat().st_size)
    nv_a = ia(ap, verify_checksums=False, expected_manifest_sha256=exp_sha)
    assert nv_a.checksums_ok is None and ar.schema_files == rep.schema_files
    _ER(ValueError, ia, ap, verify_checksums=False, expected_manifest_sha256=_Z64, match="sha256")
    _ER(FileNotFoundError, ia, t / "missing.tar.zst")
    with zstd.open(ap, mode="rb") as zf, tarfile.open(fileobj=zf, mode="r|") as tf:
        m_s = {(i.uid, i.gid, i.uname, i.gname, i.mtime, i.mode, not i.pax_headers) for i in tf}
    assert m_s == {(0, 0, "", "", 0, 0o644, True)}
    assert ub(ap, unp) == unp.resolve() and ib(unp).checksums_ok is True
    assert not any((unp / p).exists() for p in ig_s.split())
    _ER(FileExistsError, ub, ap, unp, overwrite=False)
    (stf := unp / "stale.txt").write_text("stale", encoding="utf-8")
    _ER(ValueError, ub, ap, unp, overwrite=True, expected_manifest_sha256=_Z64, match="sha256")
    assert stf.is_file() and not list(unp.parent.glob("*.unpack.*"))
    ub(ap, unp, overwrite=True)
    assert not stf.exists() and ib(unp).checksums_ok is True
    (cdir / "tantivy/chs/rogue.bin").write_bytes(b"unexpected")
    assert any("unexpected file: tantivy/chs/rogue.bin" in e for e in vbc(cdir, m))
    (db_t := tamp / "data.sqlite").write_bytes(db_t.read_bytes() + b"corrupt")
    _fail_i(tamp, dm := "sha256 mismatch for data.sqlite")
    sk = ib(tamp, verify_checksums=False)
    assert sk.checksums_ok is None and sk.checksum_errors == [] and sk.counts is not None
    bad_r = ia(pb(tamp, t / "tamp.z", level=1, nb_workers=1), expected_manifest_sha256=exp_sha)
    assert not bad_r.checksums_ok and any(dm in e for e in bad_r.checksum_errors)
    for data, msg, exc in (
        (b"not-a-sqlite-database", dm, sqlite3.DatabaseError),
        (None, "missing file: data.sqlite", FileNotFoundError),
    ):
        db_t.unlink() if data is None else db_t.write_bytes(data)
        assert any(msg in e for e in vbc(tamp, m))
        _fail_i(tamp, msg)
        _ER(exc, ib, tamp, verify_checksums=False)
    (out := t / "escape_target.txt").write_text("outside", encoding="utf-8")
    ep, out_s = "../escape_target.txt", str(out.resolve())
    esc_e = vbc(bdir, msgspec.structs.replace(m, sha256=m.sha256 | {ep: _Z64, out_s: _Z64}))
    assert all(any(f"path escapes bundle directory: {p}" in e for e in esc_e) for p in (ep, out_s))
    for vc, sha, pat in ((True, _Z64, "sha256"), (False, _Z64, "sha256"), (True, "bad", "64 hex")):
        _ER(ValueError, iv, verify_checksums=vc, expected_manifest_sha256=sha, match=pat)
    with closing(sql_fx.open_sqlite_db(edb := t / "e.sqlite")) as c, c:
        c.execute("INSERT INTO versions VALUES (0, 70200, '7.2', 'REL', 1, 1, 0)")
    vs, cnt = mm.read_sqlite_stats(edb)
    assert len(vs) == 1
    _has(vs[0], seq_idx=0, code=70200, label="7.2", channel="REL", has_subtitle=False)
    _has(cnt, versions=1, distinct_texts=0, changelog={}, excel_changelogs=None, dialogue=None)
    with closing(sqlite3.connect(bdb := t / "b.sqlite")) as c, c:
        cols = "seq_idx, code, label, channel, has_textmap, has_readable, has_subtitle"
        c.execute(f"CREATE TABLE versions ({cols})")
        c.execute("INSERT INTO versions VALUES (0, 70200, '7.2', 'DEV', 1, 1, 1)")
    _ER(ValueError, mm.read_sqlite_stats, bdb, match="Invalid version channel")
    _ER(FileNotFoundError, mm.read_sqlite_stats, t / "missing.sqlite")
    _ER(ValueError, ia, _wtar(t / "bf.z", [("data.sqlite", b"1234")]), match="first archive member")
    ro_z, cp_ = zstd.open, zstd.CompressionParameter
    lk, wk, cur, seen = cp_.compression_level, cp_.nb_workers, [""], list[dict[int, int]]()

    class _FW:
        def write(self, _: bytes) -> int:
            raise zstd.ZstdError("thread pool allocation failed")

    def _fake(f: Path, mode: str = "rb", *, options: dict[int, int] | None = None) -> object:
        if cur[0] == "always":
            f.write_bytes(b"p")
            raise zstd.ZstdError("compression failed")
        if options is not None:
            seen.append(dict(options))
            if wk in options:
                if cur[0] == "val":
                    raise ValueError("nb_workers unsupported")
                f.write_bytes(b"p")
                return nullcontext(_FW())
        return ro_z(f, mode="wb", options=options) if mode == "wb" else ro_z(f, mode="rb")

    with monkeypatch.context() as mp:
        mp.setattr(zstd, "open", _fake)
        for kind in ("val", "write"):
            cur[0], seen[:] = kind, []
            fp, fo = t / f"fb_{kind}.tar.zst", t / f"fb_{kind}_out"
            assert pb(bdir, fp, level=1, nb_workers=4) == fp.resolve() and fp.is_file()
            assert seen == [{lk: 1, wk: 4}, {lk: 1}] and ub(fp, fo) == fo.resolve()
            _has(ib(fo), checksums_ok=True, manifest=m)
        cur[0], bad_ap = "always", t / "fail.tar.zst"
        for nw in (1, 4):
            _ER(zstd.ZstdError, pb, bdir, bad_ap, level=1, nb_workers=nw)
            assert not bad_ap.exists() and not list(t.glob(".fail.tar.zst.*"))
    _ER(FileNotFoundError, ub, t / "m.tar.zst", t / "o")
    lmfb, mf_n = msgspec.json.encode(msgspec.structs.replace(m, sha256=l_sha)), "manifest.json"
    bm = [(k, (bdir / k).read_bytes()) for k in (mf_n, *sorted(m.sha256))]
    s_, l_, mf_t = tarfile.SYMTYPE, tarfile.LNKTYPE, (mf_n, msgspec.json.encode(m))
    e_s: list[_Mem] = [("../escape.txt", b"evil"), ("escape_link", s_, "../../etc/passwd")]
    e_m: list[_Mem] = [("dangling_link", s_, "nonexistent"), ("hardlink.bin", l_, mf_n)]
    e_m += [("/data.sqlite", b"x"), ("foo/../data.sqlite", b"x"), mf_t, (".DS_Store", b"mac")]
    b_cs: list[Sequence[_Mem]] = [[(mf_n, b'{"unknown_field":1}'), ("data.sqlite", b"x")]]
    b_cs += [[(mf_n, lmfb), ("bundle.sqlite", b"x")], [*bm, ("tantivy/chs/rogue.bin", b"u")]]
    b_cs += [[(k, b + b"t" if k == "data.sqlite" else b) for k, b in bm], [mf_t]]
    b_cs += [[x] for x in e_s] + [[mf_t, x] for x in e_m]
    for i, mems in enumerate(b_cs):
        _ER(ValueError, ub, _wtar(t / f"bad_{i}.tar.zst", mems), op := t / f"out_{i}")
        assert not op.exists()
    assert not (t / "escape.txt").exists()
    pfa = _wtar(t / "pfa.z", [mf_t, ("data.sqlite", s_, mf_n)])
    dar = ia(dea := _wtar(t / "dea.z", [mf_t, ("../../evil_dir/", tarfile.DIRTYPE, "")]))
    assert not dar.checksums_ok and any("escapes bundle archive" in e for e in dar.checksum_errors)
    u_es = [(pfa, "pfo", "sha256 mismatch", _Z64), (pfa, "syo", "Unsupported archive member", None)]
    u_es += [(dea, "deo", "escapes bundle archive", None), (ap, "pb", "sha256 mismatch", _Z64)]
    u_es += [(ap, "pb", "64 hex characters", "invalid")]
    for a_, out_, pat, s_sha in u_es:
        _ER(ValueError, ub, a_, t / out_, expected_manifest_sha256=s_sha, match=pat)
        assert not (t / out_).exists()
    ds = bdir / "data.sqlite"
    for ln_, dst in (("dangling_link", "missing_target"), ("data.sqlite", str(ds))):
        (tamp / ln_).symlink_to(dst)
        assert any(f"symlink not allowed in bundle: {ln_}" in e for e in vbc(tamp, m))
        if ln_ == "dangling_link":
            (tamp / ln_).unlink()
    _ER(ValueError, pb, tamp, t / "sp.tar.zst", match="Symlink not allowed")
    _ER(ValueError, pb, bdir, bdir / "inside.tar.zst", match="inside bundle directory")
    (tamp / "data.sqlite").unlink()
    shutil.copyfile(ds, tamp / "data.sqlite")
    (tamp / "manifest.json").write_text("{not-json", encoding="utf-8")
    (ex_a := t / "ex.tar.zst").write_bytes(b"preserve-me")
    _ER(ValueError, pb, tamp, ex_a, verify_checksums=False)
    assert ex_a.read_bytes() == b"preserve-me"
    (bt := t / "broken_sym").symlink_to(t / "no_such")
    (ft_ := t / "reg_file").write_text("not a dir", encoding="utf-8")
    _ER(FileExistsError, ub, ap, bt, overwrite=False)
    for p_ in (bt, ft_):
        ub(ap, p_, overwrite=True)
        assert p_.is_dir() and not p_.is_symlink() and not list(t.glob(f".{p_.name}.old.*"))
    assert ub(ap, t / "pok", expected_manifest_sha256=exp_sha.upper()) == (t / "pok").resolve()
    tgt, tm = t / "live", t / "live/m"
    for tag in ("v1", "v2"):
        (stg := t / f"stg_{tag}").mkdir()
        (stg / "m").write_text(tag, encoding="utf-8")
        am.replace_dir(stg, tgt)
        assert tm.read_text("utf-8") == tag and not stg.exists()
    _ER(FileNotFoundError, am.replace_dir, t / "stg_miss", tgt)
    assert tgt.is_dir() and tm.read_text("utf-8") == "v2" and not list(t.glob(".live.old.*"))
    pc = connection.SqliteConnectionPool
    _ER(FileNotFoundError, pc, t / "nonexistent.sqlite")
    with pc(compiled_bundle_rel_only[0] / "data.sqlite") as ro:
        assert not hasattr(ro, "has_beta") and set(ro.version_labels.values()) == set(vl[:3])
        assert ro.effective_latest_rel_seq == (2, 2, 2)
        assert ro.effective_latest_beta_seq == (None, None, None)
    with pc(ds) as bc:
        se_ = bc.span_entries
        assert bc.path == ds.resolve() and set(bc.version_labels.values()) == set(vl)
        assert [v.label for v in bc.versions] == vl
        assert bc.seq_to_label == dict(enumerate(vl))
        assert bc.label_to_seq == {lb: i for i, lb in enumerate(vl)}
        assert bc.effective_latest_rel_seq == (2, 2, 2)
        assert bc.effective_latest_beta_seq == (4, 3, 4)
        assert bc.source_latest_groups("BETA") == ((4, ("TextMap", "Subtitle")), (3, ("Readable",)))
        assert se_ and all(
            isinstance(k, int) and isinstance(v, models.SpanInfo) for k, v in se_.items()
        )
        assert not hasattr(bc, "conn") and not hasattr(bc, "autocomplete_cache")
        with bc.acquire() as c:
            assert c.execute("PRAGMA query_only").fetchone() == (1,)
            for stmt in ("CREATE TABLE forbidden_write (id INTEGER)", "DELETE FROM versions"):
                _ER(sqlite3.OperationalError, c.execute, stmt)
            old_c = c
        ca, mqa = bc.primary_activity_maps_by_channel["REL"]
        assert bc.has_dialogue("REL") and not bc.has_dialogue("BETA")
        assert fx.ACTIVITY_ID in mqa.get(fx.MQ_AQ_START, ())
        assert f"activity_talk:{fx.ACTIVITY_ID}" in ca and f"quest:{fx.MQ_AQ_START}" in ca
    _ER(sqlite3.ProgrammingError, lambda: bc.acquire().__enter__())
    _ER(sqlite3.ProgrammingError, old_c.execute, "SELECT 1")
    exp_dt, cap = rep.counts.distinct_texts, list[sqlite3.Connection]()
    with pc(ds) as pool_c:

        def _wk(_: int) -> int:
            with pool_c.acquire() as c:
                hid = id(c)
            for _ in range(15):
                with pool_c.acquire() as c:
                    assert c.execute("SELECT COUNT(*) FROM distinct_texts").fetchone() == (exp_dt,)
                    assert id(c) == hid
            return hid

        def _cap_t() -> None:
            cap.append(c := pool_c.acquire().__enter__())
            assert c.execute("SELECT 1").fetchone() == (1,)

        with ThreadPoolExecutor(max_workers=8) as ex:
            res = list(ex.map(_wk, range(16)))
        assert len(res) == 16 and len(set(res)) >= 2
        (th := threading.Thread(target=_cap_t)).start()
        th.join(timeout=5.0)
        assert not th.is_alive() and len(cap) == 1
        gc.collect()
        _ER(sqlite3.ProgrammingError, cap[0].execute, "SELECT 1")
        with pool_c.acquire() as c:
            q_ = c.execute
            assert q_("SELECT 1").fetchone() == (1,) and not list(q_("PRAGMA foreign_key_check"))
            assert (q_("SELECT COUNT(*) FROM sqlite_stat1").fetchone() or (0,))[0] > 0
            q1 = (
                "SELECT span_id, COUNT(*) FROM ("
                "SELECT span_id FROM distinct_texts "
                "UNION ALL SELECT span_id FROM text_records "
                "UNION ALL SELECT span_id FROM excel_files"
                ") GROUP BY span_id ORDER BY span_id"
            )
            q2 = "SELECT talk_role_type_id, COUNT(*) FROM dialogue_lines WHERE talk_role_type_id "
            q2 += "IS NOT NULL GROUP BY talk_role_type_id ORDER BY talk_role_type_id ASC"
            for q in (q1, q2):
                cs_ = [int(n) for _, n in q_(q)]
                assert cs_ and cs_ == sorted(cs_, reverse=True)
            t_q = "SELECT DISTINCT typeof(locale), typeof(text_source) FROM text_records"
            assert set(q_(t_q)) == {("integer", "integer")}
            db_rt = dict(q_("SELECT talk_role_type_id, name FROM talk_role_types"))
            assert db_rt and dict(pool_c.talk_role_types) == db_rt
            sq = "SELECT c.conv_key,dl.dialog_node_id FROM dialogue_lines dl JOIN conversations c "
            sq += "USING(conversation_id) WHERE dl.next_dialog_ids_json='+' LIMIT 1"
            sr_ = q_(sq).fetchone()
            assert sr_ is not None
    with BundleSearcher(bdir, manifest_sha256=None) as s:
        cv, n = s.dialogue.get_conversation(str(sr_[0]), locale="CHS").conversation, int(sr_[1])
        assert any(ln.dialog_node_id == n and ln.next_dialog_ids == [n + 1] for ln in cv.lines)
        assert all(ln.talk_role_type in (None, *db_rt.values()) for ln in cv.lines)
    cmd = [sys.executable, "-X", "faulthandler", "-c", _SUBPROC_CLOSE_SCRIPT, str(ds)]
    proc = subprocess.run(cmd, capture_output=True, encoding="utf-8", timeout=60, check=False)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    fx.compile_synthetic_bundle(synthetic_workspace, r_b := t / "rb", rel_only=False)
    req, snaps = SearchRequest(locale="CHS", scope="all", limit=None, key_limit=None), []
    for bd_ in (bdir, r_b):
        with BundleSearcher(bd_, manifest_sha256=None, limits=QueryLimits.unbounded()) as s:
            hs, dl = s.text.search(req).hits, s.dialogue
            tks = {(h.text_source, k.text_key) for h in hs for k in h.keys}
            cds = {(r.filename, r.first_line) for h in hs for k in h.keys for r in k.excel_refs}
            cols, qids = dl.list_collections(locale="CHS"), set[int]()
            cks, nids, rids = set[str](), set[int](), set[str]()
            for col in cols:
                cid = col.collection_id
                if col.kind in {"quest", "anecdote", "activity_talk"}:
                    ct_ = dl.get_collection_content(cid, locale="CHS")
                    if isinstance(ct_, QuestCollectionContent):
                        qids.add(ct_.quest_id)
                        cvs = list(ct_.unattached_conversations)
                        cvs += [c for sq in ct_.subquests for c in sq.conversations]
                    else:
                        cvs = list(ct_.conversations)
                else:
                    cvs = list(dl.get_pool_page(cid, locale="CHS", limit=None).conversations)
                cks.update(cv.conversation_key for cv in cvs)
                nids.update(ln.dialog_node_id for cv in cvs for ln in cv.lines)
                rids.update(x for cv in cvs for r in cv.lines if (x := r.talk_role_id) is not None)
            chs = {c.chapter_id for c in dl.list_chapters(locale="CHS")}
            acts = {a.activity_id for a in dl.list_activities(locale="CHS")}
            exf = {f.filename for f in s.excel.list_files(locale="CHS").files}
            tags, cids = {x.tag for x in dl.list_quest_tags()}, {c.collection_id for c in cols}
            snaps.append((tks, cids, chs, cks, nids, qids, acts, tags, rids, exf, cds))
    assert all(snaps[0]) and snaps[0] == snaps[1]


def test_version_spans_epack2_and_wide_bitsets(tmp_path: Path) -> None:
    for seq in (0, 1, 53, 64, 255, 300):
        for rkr, rkb in ((0, 0), (1, 2), (3, 3)):
            meta = models.pack_record_meta(
                pair_first_seen_seq=seq,
                in_latest_rel=seq % 2 == 0,
                in_latest_beta=seq % 3 == 0,
                has_rel=seq < 255,
                ref_kind_rel=rkr,
                ref_kind_beta=rkb,
            )
            assert models.unpack_record_meta(meta) == (
                seq,
                seq % 2 == 0,
                seq % 3 == 0,
                seq < 255,
                rkr,
                rkb,
            )
            assert models.record_meta_first_seen_seq(meta) == seq
            assert models.record_meta_ref_kind(meta, "REL") == rkr
            assert models.record_meta_ref_kind(meta, "BETA") == rkb
            assert models.record_meta_in_latest(meta, "REL") is (seq % 2 == 0)
            assert models.record_meta_in_latest(meta, "BETA") is (seq % 3 == 0)
            assert models.record_meta_has_rel(meta) is (seq < 255)
    max_2b = models.pack_record_meta(
        pair_first_seen_seq=255,
        in_latest_rel=True,
        in_latest_beta=True,
        has_rel=True,
        ref_kind_rel=3,
        ref_kind_beta=3,
    )
    assert max_2b == 32_767
    _ER(
        ValueError,
        models.pack_record_meta,
        pair_first_seen_seq=-1,
        in_latest_rel=False,
        in_latest_beta=False,
        has_rel=False,
    )
    wide_n = 70
    b = sql_fx.SqliteBundleBuilder(tmp_path / "wide")
    vspecs: list[sql_fx.SqlVersionSpec] = [
        (f"{1 + i // 10}.{i % 10}", "REL", 1, int(i != 65), int(i <= 66)) for i in range(68)
    ]
    vspecs.extend([("7.8.50", "BETA", 1, 0, 0), ("7.8.51", "BETA", 1, 0, 0)])
    assert len(vspecs) == wide_n
    b.versions(*vspecs)
    m_carry = 1 << 66
    m_gap = (1 << 64) | (1 << 66)
    m_beta = 1 << 69
    b.spans((1, m_carry), (2, m_gap), (3, m_beta))
    b.commit_close()
    with connection.SqliteConnectionPool(tmp_path / "wide/data.sqlite") as pool:
        assert len(pool.versions) == wide_n
        assert pool.effective_latest_rel_seq == (67, 67, 66)
        assert pool.effective_latest_beta_seq == (69, 67, 66)
        assert pool.source_latest_groups("REL") == (
            (67, ("TextMap", "Readable")),
            (66, ("Subtitle",)),
        )
        assert pool.source_latest_groups("BETA") == (
            (69, ("TextMap",)),
            (67, ("Readable",)),
            (66, ("Subtitle",)),
        )
        sp1 = pool.span_entries[1]
        assert sp1.mask == m_carry and sp1.first_seen_seq == 66 and sp1.last_seen_seq == 66
        assert sp1.in_latest_rel(models.TEXT_SOURCE_SUBTITLE)
        assert not sp1.in_latest_rel(models.TEXT_SOURCE_TEXTMAP)
        assert sp1.in_latest_beta(models.TEXT_SOURCE_SUBTITLE)
        assert not sp1.in_latest_beta(models.TEXT_SOURCE_TEXTMAP)
        assert pool.span_ids_matching(
            channel="BETA", text_source="Subtitle", require_in_latest=True
        ) == (1, 2)
        assert pool.span_ids_matching(
            channel="BETA", text_source="TextMap", require_in_latest=True
        ) == (3,)
        assert pool.span_ids_matching(
            channel="BETA", text_source="TextMap", exclude_in_latest=True
        ) == (1, 2)
        assert pool.span_ids_matching(channel="REL", as_of_seq=64) == (2,)
        assert pool.format_span(2, "REL", "Readable") == (((64, 66),), "7.4-7.6")
        assert pool.format_span(2, "REL", "TextMap") == (((64, 64), (66, 66)), "7.4, 7.6")
        assert pool.format_span(3, "REL") == ((), "")
        assert pool.format_span(3, "BETA") == (((69, 69),), "7.8.51")
        with pool.acquire() as c:
            blobs = [bytes(r[0]) for r in c.execute("SELECT mask_blob FROM version_spans")]
            assert all(len(bl) == models.version_mask_byte_len(wide_n) == 9 for bl in blobs)
