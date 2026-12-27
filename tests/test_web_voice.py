from __future__ import annotations

import http.server
import json
import sys
import threading
from collections.abc import Sequence
from compression import zstd
from contextlib import closing
from pathlib import Path
from typing import override

import anyio
import pytest
from click.testing import CliRunner
from litestar.testing import AsyncTestClient

from homodgcat.bundle.models import REF_KIND_DIALOGUE
from homodgcat.cli import main as cli_group
from homodgcat.core.version import encode_version
from homodgcat.web import runner, settings, state, voice

from ._fixtures import assert_raises
from ._sql_fixtures import SqliteBundleBuilder
from ._web_helpers import WEB_ROOT, build_test_app, get_inertia

_PAQ, _VURL, _L2 = "vo_aq/vo_npc", "https://storage.homodgcat.wiki/voice", ["zh-cn", "en-us"]
_S1, _S2A, _S2B = (f"{_PAQ}/vo_lyaq001_6_changshun_{s}" for s in ("01", "02a", "02b"))
_EU, _ED, _ER = "HOMODGCAT_VOICE_URL", "HOMODGCAT_VOICE_DIR", "HOMODGCAT_VOICE_REFRESH_SECONDS"
_Q1, _T1 = "/dialogue/collections/quest:1000", "/dialogue/conversations/talk:10001"
_IDX, _VM = voice.VOICE_INDEX_FILENAME, {"7": "7.3", "5": "5.0", "-": "-", "": ""}
_CFG = {"base_url": "/_voice", "ext": ".m4a", "mime_type": "audio/mp4", "languages": _L2}
_PFX = {"A": "VO_AQ/VO_NPC/vo_", "E": "VO_EQ/vo_", "F": "VO_FREETALK/vo_"}
_V0 = "10002101,0,A,LYAQ001_6_changshun_01,0,7,7 10002102,0,A,LYAQ001_6_changshun_02a,2,7,7"
_V1 = "10002102,1,A,LYAQ001_6_changshun_02b,1,7, 10002103,0,A,MISSING_beta_only,0,-,"
_V2 = "10002201,0,A,UNATTACHED_01,0,7,7 20001001,0,E,ANECDOTE_01,0,7,7 30001001,0,F,LISA_cn,0,5,"
_V3 = "30002001,0,F,POOL_p2,0,7,7 9000101,0,A,R_sub,0,7,7 9000201,0,A,R_u,0,7, 9000301,0,E,R_a,0,7,"
_V4 = "9000401,0,F,RED_p1,0,7, 9000501,0,F,RED_p2,0,,7"
_SPECS = [x.split(",") for x in f"{_V0} {_V1} {_V2} {_V3} {_V4}".split()]


def _mk_idx(rows: Sequence[tuple[str, ...]], langs: Sequence[str] = _L2, **kw: object) -> bytes:
    m0 = {"schema_version": 1, "format": "m4a", "ext": ".m4a", "mime_type": "audio/mp4"}
    m1 = {"languages": list(langs), "revision": "rev000000001", "generated_at_utc": "2026-12-24"}
    hdr = "# " + json.dumps(m0 | m1 | kw, separators=(",", ":"))
    txt = "\n".join((hdr, "\t".join(["stem", *langs]), *("\t".join(r) for r in sorted(rows))))
    return zstd.compress(f"{txt}\n".encode())


@pytest.fixture(scope="module")
def voice_bundle(tmp_path_factory: pytest.TempPathFactory) -> Path:
    b, rn = SqliteBundleBuilder(tmp_path_factory.mktemp("voice_bundle")), "TALK_ROLE_NPC"
    b.versions(("7.3", "REL")).spans((1, "7.3", "7.3")).role_types((1, rn))
    b.speaker(1, "长顺", "Changshun", roles_rel=(rn,), role_ids_rel=(100,), lines_rel=6)
    b.speaker(2, "丽莎", "Lisa", roles_rel=(rn,), role_ids_rel=(101,), lines_rel=1)
    for cid, kd, t, f, o, sid, ln, cv in (
        ("quest:1000", "quest", "Q", "AQ", 1000, 1000, 4, 2),
        ("anecdote:1", "anecdote", "A", None, 1, 1, 1, 1),
        ("talk_type:FREE", "talk_type", "F", None, 10, None, 2, 2),
    ):
        kw = {"fam": f, "order": o, "src_id": sid, "lines": ln, "convs": cv, "redacted": cv}
        b.collection("REL", cid, kd, (t, t), voiced=ln, **kw)
        b.speaker_count("REL", cid, 1, 1 if cid == "talk_type:FREE" else ln)
    b.speaker_count("REL", "talk_type:FREE", 2, 1)
    b.quest("REL", 1000).subquest("REL", 100001, 1000, 1, ("S", "S"))
    cm = {"q": "quest:1000", "a": "anecdote:1", "f": "talk_type:FREE"}
    cv_s = "q:10001:0:3 q:10002:1:1 a:20001:0:1 f:30001:0:1 f:30002:1:1"
    for cid, (ck, t_s, sq_s, n_s) in enumerate([x.split(":") for x in cv_s.split()], 1):
        col, tid, sq, r, sub = cm[ck], int(t_s), int(sq_s), 90000 + cid, 100001 if cid == 1 else 0
        s_id = sub or None
        b.conv(cid, f"talk:{tid}", col, sub_id=s_id, talk_id=tid, seq=sq, lines=int(n_s))
        rt_b = b.redacted_talk(cid, "REL", col, sq, sub_id=s_id, talk_id=r, voiced=1)
        rt_b.redacted_line(cid, 0, r * 100 + 1, f"rk{cid}")
    nids = list(dict.fromkeys(int(r[0]) for r in _SPECS if int(r[0]) >= 10_000_000))
    vr, l_s = encode_version("7.3"), "1q0 1q1 1q2 2q0 3a0 4f0 5f0"
    for i, (n, t) in enumerate(zip(nids, l_s.split(), strict=True), 1):
        c, e, k, spk = 2 * i - 1, 2 * i, f"k{i}", 2 if i == 7 else 1
        b.text_pair(c, e, f"台词{i}", f"L{i}", vr, key=k, in_beta=0, rel_ref=REF_KIND_DIALOGUE)
        b.line(
            i, int(t[0]), cm[t[1]], int(t[2]), n, k, chs=c, en=e, spk=spk, rt_id=1, role_id="100"
        )
    for a, tk, p, s, g, _, _ in _SPECS:
        b.voice_ref(int(a), _PFX[p] + s, take=int(tk), gender=int(g))
    return b.finalize(latest_rel="7.3")[0]


class _Rem:
    def __init__(self, code: int, body: bytes, etag: str | None) -> None:
        st, self.code, self.body, self.etag, idx_p = self, code, body, etag, f"/{_IDX}"
        self.reqs: list[tuple[str, str | None]] = []

        class _H(http.server.BaseHTTPRequestHandler):
            @override
            def log_message(self, format: str, *args: object) -> None:
                _ = (format, args)

            def do_GET(self) -> None:
                st.reqs.append((self.path, inm := self.headers.get("If-None-Match")))
                ok = self.path == idx_p and st.code == 200
                hit = ok and st.etag is not None and inm == st.etag
                c = (304 if hit else 200) if ok else (404 if self.path != idx_p else st.code)
                self.send_response(c)
                if ok and st.etag:
                    self.send_header("ETag", st.etag)
                if c == 200:
                    self.send_header("Content-Type", "application/zstd")
                    self.send_header("Content-Length", str(len(st.body)))
                self.end_headers()
                if c == 200:
                    self.wfile.write(st.body)

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.th = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.th.start()

    def close(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self.th.join(timeout=5.0)


def test_voice_index_and_byte_ranges() -> None:
    ls, parse = "vo_freetalk/vo_lisa/vo_dialog_mdaq025_lisa_01", voice.VoiceIndex.from_zst_bytes
    z, dc, v73 = zstd.compress, zstd.decompress, {"zh-cn": "7.3", "en-us": "7.3"}
    r1 = [(_S1, "7.3", "7.3"), (_S2A, "7.3-2", "7.3"), (ls, "5.0", "")]
    r2 = [("vo_aq/popcorn _01", "6.1", "6.1"), ("vo_aq/mu'izz_02", "", "6.2")]
    idx = parse(_mk_idx([*r1, *r2], revision="abc123def456"))
    li, rs = idx.lookup, idx.resolve_stems
    assert (idx.revision, idx.languages, idx.ext) == ("abc123def456", ("zh-cn", "en-us"), ".m4a")
    assert (idx.mime_type, idx.stem_count, idx.memory_bytes) == ("audio/mp4", 5, 50)
    assert li(_S2A.upper()) == {"zh-cn": "7.3-2", "en-us": "7.3"} and li(ls) == {"zh-cn": "5.0"}
    assert (li("vo_aq/missing"), li(""), li("VO_AQ/Mu'izz_02")) == (None, None, {"en-us": "6.2"})
    assert li("VO_AQ/popcorn _01") == {"zh-cn": "6.1", "en-us": "6.1"}
    assert rs([_S1.upper(), _S1, "vo_aq/missing", ls.upper()]) == {_S1: v73, ls: {"zh-cn": "5.0"}}
    c = idx.to_config_view(voice.LOCAL_VOICE_BASE_URL)
    assert (c.base_url, c.ext, c.mime_type, c.languages) == ("/_voice", ".m4a", "audio/mp4", _L2)
    e = parse(_mk_idx([], revision="empty000"))
    assert (e.stem_count, e.lookup("vo_aq/x"), e.resolve_stems(["vo_aq/x"])) == (0, None, {})
    w = parse(_mk_idx([(f"vo_test/line_{i:04d}", f"r{i}", f"e{i}") for i in range(260)]))
    assert (w.stem_count, w.memory_bytes) == (260, 260 * 12)
    assert w.lookup("vo_test/line_0259") == {"zh-cn": "r259", "en-us": "e259"}
    f4 = parse(_mk_idx([("vo_aq/a", "7.3", "7.3", "7.3", "")], langs=[*_L2, "ja-jp", "ko-kr"]))
    assert f4.lookup("vo_aq/a") == {**v73, "ja-jp": "7.3"}
    m1, m2 = (dc(_mk_idx([], x)).decode().splitlines()[0] for x in (["zh-cn"], _L2))
    b0 = (b"", b"not-zstd", z(b"x\nstem\tzh-cn\n"), z(f"{m1}\nstem\ten-us\n".encode()))
    b1 = (z(f"{m2}\nstem\tzh-cn\ten-us\nvo_aq/x\t7.3\n".encode()), _mk_idx([("a/d", "7", "7")] * 2))
    b_ls = [_mk_idx([], x) for x in ([], ["zh-cn", "zh-cn"], ["../bad"])]
    for bad in (*b0, *b1, _mk_idx([], schema_version=2), _mk_idx([], ext="m4a"), *b_ls):
        assert_raises((ValueError, zstd.ZstdError), parse, bad)
    br, pbr, em = voice.ByteRange, voice.parse_byte_range, voice.etag_matches
    os = "bytes=0-15:0:15 BYTES=10-200:10:99 bytes=90-:90:99 bytes=-10:90:99 bytes=-500:0:99"
    assert all(pbr(h, 100) == br(int(a), int(b)) for h, a, b in (x.split(":") for x in os.split()))
    uns = "bytes=100-105 bytes=100- bytes=50-10 bytes=-0 bytes=- bytes=abc-10 bytes=0-def bytes=0"
    assert pbr("bytes=0-0", 0) == "unsatisfiable"
    assert all(pbr(u, 100) == "unsatisfiable" for u in uns.split())
    assert all(pbr(g, 100) == "ignore" for g in ("", "items=0-5", "bytes=0-5, 10-15"))
    assert all(em(h, '"abc"') for h in ('"abc"', 'W/"abc"', '"other", W/"abc"', "*"))
    assert not any(em(h, '"abc"') for h in ('"nope"', None))


def test_voice_settings_and_cli(
    compiled_bundle_rel_only: tuple[Path, object], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wr, ws, bdir = runner, settings, compiled_bundle_rel_only[0]
    (vdir := tmp_path / "voice_archive").mkdir()
    vr, nv = vdir.resolve(), ws.normalize_voice_url

    def _cfg(**kw: str) -> settings.WebSettings:
        for k in (_EU, _ED, _ER):
            monkeypatch.setenv(k, kw[k]) if k in kw else monkeypatch.delenv(k, raising=False)
        return ws.load_web_settings()

    d, u, ds = _cfg(), _cfg(**{_EU: f"{_VURL}/", _ER: "0"}), _cfg(**{_ED: str(vdir)})
    assert (d.voice_url, d.voice_dir, d.voice_refresh_seconds) == (None, None, 900)
    assert (u.voice_url, u.voice_dir, u.voice_refresh_seconds) == (_VURL, None, 0)
    assert (ds.voice_dir, ds.voice_url) == (vr, None)
    assert nv(f"{_VURL}///") == _VURL and nv("http://127.0.0.1:9000/") == "http://127.0.0.1:9000"
    bad_u = ("ftp://x/v", "not-a-url", f"{_VURL}?x=1", f"{_VURL}#frag", "https://x/bad path")
    e0 = [({_EU: _VURL, _ED: str(vdir)}, _EU), ({_ED: str(tmp_path / "m")}, _ED)]
    for env, m in (*e0, ({_ER: "-1"}, _ER), *(({_EU: bu}, _EU) for bu in bad_u)):
        assert_raises(ValueError, _cfg, match=m, **env)
    _cfg()
    se = wr.build_serve_env(wr.ServeOptions(bundle_dir=bdir, voice_url=_VURL))
    de = wr.build_dev_env(wr.DevOptions(bundle_dir=bdir, voice_dir=vdir))
    we = wr.build_web_build_env(wr.WebBuildOptions(), web_root=WEB_ROOT, bundle_output_dir=WEB_ROOT)
    assert (se[_EU], se[_ED], de[_ED]) == (_VURL, None, str(vr))
    assert (de[_EU], we[_EU], we[_ED]) == (None, None, None)
    cm = sys.modules["homodgcat.cli.main"]
    cs, cd, inv = list[runner.ServeOptions](), list[runner.DevOptions](), CliRunner().invoke
    monkeypatch.setattr(cm, "run_web_server", cs.append)
    monkeypatch.setattr(cm, "run_dev_server", cd.append)
    for sub in ("serve", "dev"):
        out = inv(cli_group, [sub, "--help"]).stdout
        assert all(t in out for t in ("--voice-url", _EU, "--voice-dir", _ED))
    sb, sv, nope = str(bdir), str(vdir), str(tmp_path / "nope")
    assert inv(cli_group, ["serve", sb, "--voice-url", f"{_VURL}/"]).exit_code == 0
    assert inv(cli_group, ["dev", sb, "--voice-dir", sv]).exit_code == 0
    s0, d0 = cs[-1], cd[-1]
    assert (s0.voice_url, s0.voice_dir, d0.voice_dir, d0.voice_url) == (_VURL, None, vr, None)
    for args, env, code, err in (
        (["serve", sb, "--voice-url", _VURL, "--voice-dir", sv, "--json"], None, 2, "UsageError"),
        (["dev", sb, "--voice-dir", sv, "--json"], {_EU: _VURL}, 2, "UsageError"),
        (["serve", sb, "--voice-url", "ftp://bad", "--json"], None, 2, "BadParameter"),
        (["serve", sb, "--voice-dir", nope, "--json"], None, 1, "FileNotFoundError"),
    ):
        res = inv(cli_group, args, env=env)
        assert res.exit_code == code and json.loads(res.stdout)["error_type"] == err


@pytest.mark.anyio
async def test_local_and_disabled_voice_serving(voice_bundle: Path, tmp_path: Path) -> None:
    rob, cc = "noindex, nofollow", "public, max-age=31536000, immutable"
    async with AsyncTestClient(app=build_test_app(voice_bundle, tmp_path / "off")) as c0:
        h = (await c0.get("/health")).json()
        assert (h["status"], h["voice_enabled"], h["voice_revision"]) == ("ok", False, None)
        for p in (_Q1, _T1):
            pr = (await get_inertia(c0, p)).json()["props"]
            assert pr["voice_config"] is None and pr["voice_audio"] == {}
        for m in ("GET", "HEAD"):
            r = await c0.request(m, "/_voice/zh-cn/vo_aq/foo.m4a")
            h = r.headers
            assert (r.status_code, h["cache-control"], h["x-robots-tag"]) == (404, "no-store", rob)
            assert "text/plain" in h["content-type"] and (m != "HEAD" or r.content == b"")
    (miss := tmp_path / "missing_idx").mkdir()
    assert_raises(FileNotFoundError, voice.VoiceManager.from_local_dir, miss, match=_IDX)
    vdir, out, z = tmp_path / "voice_dir", tmp_path / "outside", tmp_path / "voice_dir/zh-cn"
    sample, large, space, apos = bytes(range(256)) * 16, b"M4A-LARGE-CHUNK-" * 40_000, b"sp", b"ap"
    s0 = f"en-us/{_S1}.m4a zh-cn/.fetched.tsv zh-cn/.hidden.m4a zh-cn/.hidden/inside.m4a"
    f0 = [(z / f"{_S1}.m4a", sample), (z / "vo_aq/vo_large.m4a", large), (out / "secret.m4a", b"o")]
    f1 = [(z / "vo_aq/popcorn _01.m4a", space), (z / "vo_aq/mu'izz_02.m4a", apos)]
    files = [*f0, *f1, (z / "vo_aq/notes.txt", b"t"), *((vdir / r, b"x") for r in s0.split())]
    for p, data in files:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    (z / "vo_aq/escape_file.m4a").symlink_to(out / "secret.m4a")
    (z / "escape_dir").symlink_to(out)
    (z / "vo_aq/cross_lang.m4a").symlink_to(vdir / f"en-us/{_S1}.m4a")
    (z / "vo_aq/to_hidden.m4a").symlink_to(z / ".hidden.m4a")
    rs = [((_PFX[p] + s).lower(), _VM[c], _VM[e]) for _, _, p, s, _, c, e in _SPECS if c != "-"]
    (vdir / _IDX).write_bytes(_mk_idx(rs, revision="localrev0001"))
    app = build_test_app(voice_bundle, tmp_path / "web_local", cache_max_entries=32, voice_dir=vdir)
    url, n, p_aq = f"/_voice/zh-cn/{_S1}.m4a", len(sample), "/_voice/zh-cn/vo_aq"
    async with AsyncTestClient(app=app) as client:
        g, hd = client.get, client.head
        h = (await g("/health")).json()
        assert (h["voice_enabled"], h["voice_revision"]) == (True, "localrev0001")
        r = await g(f"{url}?v=7.3", headers={"Accept-Encoding": "gzip"})
        etag, rh = r.headers["etag"], r.headers
        assert r.status_code == 200 and r.content == sample and rh.get("content-encoding") is None
        assert etag and "Content-Range" in rh["access-control-expose-headers"]
        hk = "content-type accept-ranges content-length access-control-allow-origin x-robots-tag"
        assert [rh[k] for k in hk.split()] == ["audio/mp4", "bytes", str(n), "*", rob]
        assert rh["cache-control"] == cc
        nv, nm = await g(url), await g(url, headers={"If-None-Match": etag})
        assert (nv.status_code, nv.headers["cache-control"]) == (200, "no-cache")
        assert (nm.status_code, nm.content) == (304, b"")
        hf, hr = await hd(f"{url}?v=7.3"), await hd(url, headers={"Range": "bytes=0-15"})
        assert (hf.status_code, hf.content, hf.headers["etag"]) == (200, b"", etag)
        assert (hf.headers["content-length"], hf.headers["accept-ranges"]) == (str(n), "bytes")
        assert (hr.status_code, hr.content, hr.headers["content-length"]) == (206, b"", "16")
        assert hr.headers["content-range"] == f"bytes 0-15/{n}"
        lg, lg_cr = f"{p_aq}/vo_large.m4a", f"bytes 1000-70999/{len(large)}"
        for u_p, hdrs, code, cr, body in (
            (url, {"Range": "bytes=4-19"}, 206, f"bytes 4-19/{n}", sample[4:20]),
            (url, {"Range": f"bytes={n - 12}-"}, 206, f"bytes {n - 12}-{n - 1}/{n}", sample[-12:]),
            (url, {"Range": "bytes=-24"}, 206, f"bytes {n - 24}-{n - 1}/{n}", sample[-24:]),
            (url, {"Range": "bytes=0-15", "If-Range": '"stale-etag"'}, 200, None, sample),
            (lg, {}, 200, None, large),
            (lg, {"Range": "bytes=1000-70999"}, 206, lg_cr, large[1000:71000]),
            (f"{p_aq}/popcorn%20_01.m4a", {}, 200, None, space),
            (f"{p_aq}/mu'izz_02.m4a", {}, 200, None, apos),
        ):
            rr = await g(u_p, headers=hdrs)
            assert (rr.status_code, rr.headers["content-length"]) == (code, str(len(body)))
            assert rr.content == body and (cr is None or rr.headers["content-range"] == cr)
        for bad in ("bytes=999999-", "bytes=20-10", "bytes=-0", "bytes=bad-range"):
            r4 = await g(url, headers={"Range": bad})
            assert r4.status_code == 416 and r4.headers["content-range"] == f"bytes */{n}"
            assert r4.headers["x-robots-tag"] == rob
        assert (await client.post(url)).status_code == 405
        z1 = "%2e%2e/outside/secret.m4a vo_aq/%2e%2e/%2e%2e/outside/secret.m4a .fetched.tsv"
        z2 = ".hidden.m4a .hidden/inside.m4a vo_aq/notes.txt voice-index.tsv.zst"
        z3 = "escape_dir/secret.m4a vo_aq/escape_file.m4a vo_aq/cross_lang.m4a vo_aq/to_hidden.m4a"
        bad_s = (*f"{z1} {z2} {z3}".split(), f"{_S1.replace('/', '%5c')}.m4a")
        for suf in (*(f"zh-cn/{s}" for s in bad_s), f"fr-fr/{_S1}.m4a"):
            bl = await g(f"/_voice/{suf}")
            assert (bl.status_code, bl.headers["x-robots-tag"]) == (404, rob)
            assert "NotFound" not in bl.text
        vm = {s: {k: v for k, v in (("zh-cn", zh), ("en-us", en)) if v} for s, zh, en in rs}
        dc, vf = "/dialogue/collections/", "vo_freetalk/vo_"
        fp, q_k = f"{dc}talk_type:FREE?", [k for k in vm if k.startswith(_PAQ)]
        lc, rp = f"{vf}lisa_cn", f"{vf}red_p2"
        assert (vm[lc], vm[rp]) == ({"zh-cn": "5.0"}, {"en-us": "7.3"})
        for path, cfg_ok, extra, keys in (
            (_Q1, True, None, q_k),
            (f"{dc}anecdote:1", True, None, [k for k in vm if k.startswith("vo_eq/")]),
            (_T1, True, None, [_S1, _S2A, _S2B]),
            (f"{dc}talk_type:FREE", False, None, [lc, f"{vf}pool_p2"]),
            (f"{fp}speaker=%E9%95%BF%E9%A1%BA", False, None, [lc]),
            (f"{fp}speaker=%E4%B8%BD%E8%8E%8E", False, None, [f"{vf}pool_p2"]),
            (f"{fp}limit=1&page=1", False, None, [lc]),
            (f"{fp}node=30002001&radius=0", False, "pool_window", [f"{vf}pool_p2"]),
            (f"{fp}view=redacted&limit=1&page=1", False, "redacted_page", [f"{vf}red_p1"]),
            (f"{fp}view=redacted&limit=1&page=2", False, None, [rp]),
        ):
            pr = (await get_inertia(client, path)).json()["props"]
            assert pr["voice_audio"] == {k: vm[k] for k in keys}
            assert (not cfg_ok or pr["voice_config"] == _CFG) and (extra is None or pr[extra])
        assert f"{_PAQ}/vo_missing_beta_only" not in vm and "vo_eq/vo_anecdote_01" not in q_k


@pytest.mark.anyio
async def test_remote_voice_refresh_and_backoff(voice_bundle: Path, tmp_path: Path) -> None:
    rv1, rv2 = "remoterev001", "remoterev002"
    rev2 = _mk_idx([(_S1, "7.4", "7.4"), (_S2A, "7.4", "7.4")], revision=rv2)
    with closing(_Rem(503, _mk_idx([(_S1, "7.3", "")], revision=rv1), '"etag-1"')) as st:
        app = build_test_app(voice_bundle, tmp_path / "rem", voice_url=st.url)
        async with AsyncTestClient(app=app) as client:
            g, hp = client.get, "/health"
            h = (await g(hp)).json()
            assert (h["status"], h["voice_enabled"], h["voice_revision"]) == ("ok", False, None)
            p0 = (await get_inertia(client, _T1)).json()["props"]
            assert (p0["voice_config"], p0["voice_audio"]) == (None, {})
            assert (await g("/_voice/zh-cn/vo_aq/foo.m4a")).status_code == 404
            rt = app.state.web_runtime
            assert isinstance(rt, state.WebRuntime) and rt.voice and not rt.voice.should_poll
            rf, st.code = rt.voice.refresh_once, 200
            assert (r1 := rf()).status == "loaded" and (r1.revision, r1.etag) == (rv1, '"etag-1"')
            assert (h := (await g(hp)).json())["voice_enabled"] and h["voice_revision"] == rv1
            p1 = (await get_inertia(client, _T1)).json()["props"]
            assert p1["voice_config"] == {**_CFG, "base_url": st.url}
            assert p1["voice_audio"] == {_S1: {"zh-cn": "7.3"}}
            assert (nm := rf()).status == "not_modified" and nm.revision == rv1
            assert st.reqs[-1] == (f"/{_IDX}", '"etag-1"')
            st.code = 500
            assert (rf().status, rt.voice_revision) == ("error", rv1)
            st.code, st.body, st.etag = 200, rev2, '"etag-2"'
            assert (r2 := rf()).status == "updated" and (r2.revision, r2.etag) == (rv2, '"etag-2"')
            assert (h := (await g(hp)).json())["voice_enabled"] and h["voice_revision"] == rv2
            exp2 = {_S1: (v74 := {"zh-cn": "7.4", "en-us": "7.4"}), _S2A: v74}
            for p in (_T1, _Q1):
                assert (await get_inertia(client, p)).json()["props"]["voice_audio"] == exp2
    with closing(_Rem(503, _mk_idx([(_S1, "7.3", "7.3")], revision="bgrev001"), '"bg-1"')) as st2:
        kw = {"refresh_seconds": 1, "fetch_timeout": 2.0, "initial_retry_seconds": 0.02}
        mgr = voice.VoiceManager.for_remote_url(st2.url, max_retry_seconds=0.05, **kw)
        assert (mgr.should_poll, mgr.refresh_once().status, mgr.enabled) == (True, "error", False)
        async with anyio.create_task_group() as tg:
            tg.start_soon(mgr.run_refresh_loop)
            await anyio.sleep(0.06)
            assert len(st2.reqs) >= 2
            st2.code = 200
            with anyio.fail_after(1.0):
                while not mgr.enabled:
                    await anyio.sleep(0.02)
            tg.cancel_scope.cancel()
        assert (mgr.enabled, mgr.revision) == (True, "bgrev001")
