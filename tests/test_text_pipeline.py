from __future__ import annotations

import logging
import sqlite3
import subprocess
import sys
from collections.abc import Collection, Mapping, Sequence
from contextlib import ExitStack, closing
from functools import partial
from pathlib import Path

import msgspec
import pytest
import tantivy

from homodgcat import query as q
from homodgcat.bundle import manifest, models
from homodgcat.config import loader as cfg_loader
from homodgcat.config.models import SubstitutionTable as SubsTable
from homodgcat.core import diff, excel_localize, types, version
from homodgcat.core import logging as clg
from homodgcat.pipeline import builder, checks, sqlite_writer
from homodgcat.schemas import models as sm
from homodgcat.sources import base, git_reader, timeline
from homodgcat.text import aggregator, changelog, excel, extractors, metadata, pipeline
from homodgcat.text import models as tx_m

from . import _dlg_fixtures as dlg
from . import _fixtures as fx

_M, _ER, _ENC, _DEC = 1_000_000, fx.assert_raises, msgspec.msgpack.encode, msgspec.json.decode
_DK = (diff.DiffReplaceBlock, diff.DiffDeleteBlock, diff.DiffInsertBlock)
type _TM = dict[fx.Loc, dict[str, str]]
type _PE = list[tuple[str, str]]
type _TR = tx_m.TextPipelineResult
type _TA = aggregator.TextAggregator
type _AD = aggregator.AggregatedTextData
type _R = base.SnapshotReader


def test_text_pipeline_end_to_end(
    synthetic_workspace: fx.SyntheticWorkspace,
    compiled_bundle_rel_beta: tuple[Path, models.Manifest],
    compiled_bundle_rel_only: tuple[Path, models.Manifest],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def _ex(n: str, p: int = 0) -> str:
        return f"ExcelBinOutput/{n}ExcelConfigData.json" if p else f"{n}ExcelConfigData"

    def _d(s: str, sep: str = "|") -> dict[str, str]:
        return dict(p.partition("=")[::2] for p in s.split(sep)) if s else {}

    def _has(obj: object, **kw: object) -> None:
        assert all(getattr(obj, k) == v for k, v in kw.items()), (obj, kw)

    def _srch(s: q.BundleSearcher, **kw: object) -> q.SearchResponse:
        return s.text.search(msgspec.convert({"locale": "CHS", "limit": 50, **kw}, q.SearchRequest))

    def _hlog(lvl: int, pfx: str, *ps: str) -> bool:
        recs = [r.message for r in cl.records if r.levelno == lvl and r.message.startswith(pfx)]
        return any(all(p in m for p in ps) for m in recs)

    def _rb(o: Path, s: Path | None = None, pk: Path | None = None) -> list[tuple[int, int]]:
        st: list[tuple[int, int]] = []
        p_bb(out_dir=o, schemas_out_dir=s, pack_path=pk, on_stage=lambda a, b, _: st.append((a, b)))
        return st

    def _feed(sp: str, c: Collection[int] = (), md: str = "", sl: tuple[int, int] = (0, 9)) -> _TA:
        def _nf(ch: Mapping[str, str]) -> tuple[_PE, dict[str, str]]:
            its = [(k, ch[k]) for k in sorted(ch) if ch[k]]
            if md == "log":
                calls.append([k for k, _ in its])
            return its, {k: '[{"text":"注"}]' for k, v in its if md == "ruby" and v == "带注音"}

        ag, pr = ta(capture_version_codes=c, locales=("CHS",)), None
        for i, raw in list(enumerate(sp.split("||")))[sl[0] : sl[1]]:
            vs, tms, rds, sbs = raw.split(";")
            rd, sb = None if rds == "-" else _d(rds), None if sbs == "-" else _d(sbs)
            add_ = ag.add_locale_snapshot_with_raw_textmap
            pr = add_(pv(vs), i, i, "CHS", _d(tms), _nf, rd, sb, None if md == "raw" else pr)
        return ag

    def _ra(sp: str, c: Collection[int] = (), md: str = "", off: int = 0) -> _AD:
        return _feed(sp, c, md).finalize(doc_id_offset=off)

    def _bcl(ag: _AD, *cs: int | None) -> list[models.ChangelogEntryRow]:
        r, p, b, q_ = (*cs, None, None)[:4]
        fn = partial(bcl, captured_snapshots=ag.captured_snapshots, latest_rel_code=r)
        return fn(previous_rel_code=p, latest_beta_code=b, previous_beta_base_code=q_)

    def _dseq(readers: Sequence[_R], loc: fx.Loc, pfx: str) -> None:
        st, rec = ext.TextMapDeltaState(), dict[str, str]()
        for i, rdr in enumerate(readers):
            exp = etm(rdr, loc, version_label=(lbl := f"{pfx}.{i}"))
            is_d, rem, chg = ext.extract_textmap_delta(rdr, loc, version_label=lbl, state=st)
            rec = ({k: v for k, v in rec.items() if k not in rem} if is_d else {}) | dict(chg)
            assert rec == exp, f"mismatch at {loc} {lbl}"

    def _tj(src: str | _PE, crlf: bool = False) -> str:
        es = [s.partition(":")[::2] for s in src.split()] if isinstance(src, str) else src
        nl, ind = ("\r\n", "    ") if crlf else ("\n", "  ")
        return f"{{{nl}" + f",{nl}".join(f'{ind}"{x}": "{v}"' for x, v in es) + f"{nl}}}{nl}"

    def _mk(n: int, p: str, s: str, ms: str, mi: Sequence[int], di: int, a: str) -> tuple[_PE, _PE]:
        b = [(f"{100000 + i}", f"{p}{i}{s}") for i in range(n)]
        m = [(x, f"{p}{ms}{x}{s}" if i in mi else v) for i, (x, v) in enumerate(b) if i != di]
        return b, sorted([*m, ("999999", f"{p}{a}")])

    def _s(k: str, a: int, step: int, n: int) -> list[dict[str, int]]:
        return [{k: a + i * step} for i in range(n)]

    def _nv(s: str) -> int:
        return int(s.partition("m")[0]) * _M + int(s.partition("m")[2] or 0) if "m" in s else int(s)

    def _xmr(tbls: Mapping[str, object]) -> fx.MemoryReader:
        return fx.MemoryReader({_ex(k, 1): v for k, v in tbls.items()})

    def _xld(o: _R, n: _R, ot: _TM, nt: _TM, sub: Sequence[str] = ()) -> list[models.ExcelDiffRow]:
        sn = excel.extract_excel_snapshot_data(n, nt["CHS"].keys() | nt["EN"].keys())
        p = partial(excel.build_excel_channel_diffs, channel="REL", old_reader=o, old_textmaps=ot)
        return p(new_textmaps=nt, new_snapshot_data=sn, filenames_subset=sub or None)

    def _zt(obf: str, h0: int) -> list[dict[str, int]]:
        rs = [{"num": i, "levelDescTextMapHash": 1000 + i, obf: 2000 + i} for i in range(1, 5)]
        return [{"levelDescTextMapHash": 1000, obf: h0}, *rs]

    def _sp(src: Path, reg: Path, vs: Sequence[str], sb: SubsTable, w: int = 2) -> tuple[_TR, _TR]:
        with timeline.load_timeline(src, registry_path=reg) as tl:
            p = partial(rtp, tl, substitutions=sb, schemas={v: cfm(v) for v in vs})
            return p(max_workers=1), p(max_workers=w)

    def _srd(spec: str) -> dict[str, str]:
        rows = [x.split(":") for x in spec.split("|")]
        c = {f"CHS/{cl_} [{k}_CHS].txt": f"<!-- LANG:CHS -->\n{ct}" for k, cl_, _, ct, _ in rows}
        return c | {f"EN/{e} [{k}_EN].txt": f"<!-- LANG:EN -->\n{et}" for k, _, e, _, et in rows}

    def _bcl_m(res: _TR, src: fx.Src) -> dict[tuple[fx.Loc, str], str]:
        es = [e for e in res.changelog_entries if e.channel == "BETA" and e.text_source == src]
        return {(e.locale, e.text_key): e.change_kind for e in es}

    def _ms(ce: str, ee: str, xs: str, beta: bool = False) -> dict[str, str]:
        bf, nk = dict(bb if beta else f72), f"id {nh}"
        for p_, raw, tp in ((tm_p, ce, "测试批表"), (tme, ee, "Beta batch ")):
            ex = {f"20000{k}": v for k, v in _d(raw).items()}
            ex |= {str(200100 + i): f"{tp}{i}" for i in range(8 if beta else 0)}
            bf[p_] = fx.j(_DEC(bf[p_], type=dict[str, str]) | ex)
        for n, _, hs in (x.partition(":") for x in xs.split("|")):
            rs = [(j + 1, 200000 + int(h)) for j, h in enumerate(hs.split(","))]
            bf[_ex(n, 1)] = fx.rows(nk, rs)
        for i in range(8 if beta else 0):
            bf[_ex(f"BatchBeta{i}", 1)] = fx.rows(nk, [(1, 200100 + i)])
        return bf

    def _wf(i: int, v: str, beta: bool = False) -> tuple[str, dict[str, bytes]]:
        h, k, bv = (2002, "1111", "6.2") if beta else (1100 + i, str(1100 + i), v)
        c_ = {"1001": f"基础文案{3 if beta else i // 3}", k: f"版本{bv}文案"}
        e_ = {"1001": f"Base text {3 if beta else i // 3}", k: f"Version {bv} text"}
        if beta:
            c_["2002"], e_["2002"] = f"测服新增{i}", f"Beta add {i}"
        d = {**exl, tm_p: je(c_), tme: je(e_), _ex("Changing", 1): je([{"id": 1, th: h}])}
        if beta or i >= 8:
            mk, mv = ("1511", "6.2") if beta else (str(1500 + i), v)
            d |= {med_p: je({mk: f"中词条{mv}"}), med_e: je({mk: f"Medium {mv}"})}
        return v, d

    (rb_d, rb_m), (ro_d, ro_m), t = compiled_bundle_rel_beta, compiled_bundle_rel_only, tmp_path
    cl, dbg, wrn, ext = caplog, logging.DEBUG, logging.WARNING, extractors
    etm, mr, ta = ext.extract_textmap, fx.MemoryReader, aggregator.TextAggregator
    pv, ev_, sw, bd = version.parse_version, version.encode_version, sqlite_writer, builder
    mc, el, je, cdb = msgspec.convert, excel_localize, msgspec.json.encode, diff.compute_diff_blocks
    cfm = partial(fx.canonical_field_mapping, include_dialogue=False)
    rtp, bcl, md_ = pipeline.run_text_pipeline, changelog.build_changelogs, metadata
    mmt, nh, th = fx.make_multi_repo_timeline, "nameTextMapHash", "titleTextMapHash"
    tm_p, tme, mgr = "TextMap/TextMapCHS.json", "TextMap/TextMapEN.json", fx.make_git_repo
    med_p, med_e = "TextMap/TextMap_MediumCHS.json", "TextMap/TextMap_MediumEN.json"
    subs, calls = fx.default_substitutions(), list[list[str]]()
    rb_vs, rc = manifest.read_sqlite_stats(rb_d / "data.sqlite")
    ro_vs = manifest.read_sqlite_stats(ro_d / "data.sqlite")[0]
    vl = ["0.9", "7.1", "7.2", "7.2.50", "7.2.51"]
    assert [v.label for v in rb_vs] == vl and [v.label for v in ro_vs] == vl[:3]
    _has(rb_m, latest_rel="7.2", previous_rel="7.1", latest_beta="7.2.51")
    be_, re_ = rb_m.effective_latest.beta, ro_m.effective_latest.beta
    assert rb_m.previous_beta_base == "7.2.50" and be_ is not None and re_ is None
    _has(rb_m.effective_latest.rel, textmap="7.2", readable="7.2", subtitle="7.2")
    _has(be_, textmap="7.2.51", readable="7.2.50", subtitle="7.2.51")
    _has(ro_m, latest_rel="7.2", previous_rel="7.1", latest_beta=None, previous_beta_base=None)
    c_c, ci, ws_k = rc.changelog["REL"]["CHS"], _ex("CustomItem"), str(fx.TM_WHITESPACE)
    a_, m_ = c_c["TextMap"]["added"], c_c["TextMap"]["modified"]
    assert (a_.groups, a_.keys, m_.groups, c_c["Readable"]["modified"].groups) == (1, 1, 1, 1)
    fq, eq, et, mc_, ac = q.FuzzyQuery, q.ExactQuery, q.ExactTerm, q.ModifiedChange, q.AddedChange
    tmod, tadd, tbeta = str(fx.TM_MODIFIED), str(fx.TM_ADDED_REL), str(fx.TM_ADDED_BETA)
    with q.BundleSearcher(rb_d, manifest_sha256=None) as s:
        q_ = partial(_srch, s)

        def _h(
            lc: fx.Loc, sc: fx.Src, k: str, ch: types.Channel = "REL"
        ) -> list[q.KeyHistoryEntry]:
            return s.text.history(locale=lc, text_source=sc, text_key=k, channel=ch).entries

        def _one(txt: str = "", sc: fx.Src | None = None, **kw: object) -> q.SearchHit:
            kw |= ({"query": fq(text=txt)} if txt else {}) | ({"text_sources": [sc]} if sc else {})
            res = q_(**kw)
            assert res.total == 1
            return res.hits[0]

        h_rd = _one("测试服风之书内容", "Readable", channel="BETA")
        assert h_rd.text == "测试服风之书内容"
        assert (h_rd.keys[0].text_key, h_rd.keys[0].version_spans) == ("BetaBook", "7.2.50")
        assert _one("风起字幕正文", "Subtitle").keys[0].text_key == "Intro"
        s_q = eq(expr=et(text="应被SRT覆盖的旧字幕"))
        assert not q_(query=s_q, text_sources=["Subtitle"]).total
        en_s = "Traveler and Wanderer with he/she Press E Brother/Sister"
        for loc, exp in (("CHS", "旅行者与流浪者和他/她按下E哥哥/妹妹"), ("EN", en_s)):
            assert [e.text for e in _h(loc, "TextMap", str(fx.TM_RICH_NORMALIZE))] == [exp]
        wk = _one("天空之刃曾守护高塔", "Readable").keys[0]
        ek = _one("guarded the spire", "Readable", locale="EN").keys[0]
        assert (wk.text_key, wk.readable_title) == ("WeaponSkyward", "天空之刃")
        efs = {f.filename for f in s.excel.list_files().files}
        assert ek.readable_title == "Skyward Blade" and ci in efs
        assert not ({_ex("Reminder"), "TalkExcelConfigData_Main"} & efs)
        mk = _one(query=eq(expr=et(text="新版蒙德诗歌")), ref_kinds=["excel"]).keys[0]
        assert s.manifest.latest_rel == "7.2" and rc.excel_changelogs and mk.text_key == tmod
        assert any(r.filename == ci and r.first_line > 0 and r.match_count for r in mk.excel_refs)
        br = q_(first_seen_min="7.1", first_seen_max="7.1", limit=100)
        assert not _h("CHS", "TextMap", ws_k) and all(h.text.strip() for h in br.hits)
        assert ws_k not in {k.text_key for h in br.hits for k in h.keys}
        for ch_, vs_ in (("REL", ("7.2", "7.1")), ("BETA", ("7.2.51", "7.2.50", "7.2", "7.1"))):
            hs = _h("CHS", "TextMap", tmod, ch_)
            assert [(e.pair_first_seen, e.version_spans) for e in hs] == [(v, v) for v in vs_]
            assert not hs[-1].diff_from_prev
            for i, e in enumerate(hs[:-1]):
                assert any(isinstance(b, _DK) for b in e.diff_from_prev)
                assert e.diff_from_prev == cdb(hs[i + 1].text, e.text, locale="CHS")
        assert hs[0].in_latest_beta and not hs[0].in_latest_rel
        assert _h("EN", "TextMap", str(fx.TM_STABLE_RUBY))[0].version_spans == "0.9-7.2"
        assert _h("EN", "TextMap", str(fx.TM_STABLE_RUBY), "BETA")[0].version_spans == "0.9-7.2.51"
        bkh = _h("EN", "Readable", "BookWind")
        assert [e.pair_first_seen for e in bkh] == ["7.2", "7.1"] and not bkh[1].diff_from_prev
        rbs = [b.segments for b in bkh[0].diff_from_prev if isinstance(b, diff.DiffReplaceBlock)]
        ok_ = [{(x.op, w) for x in g for w in ("old", "new") if w in x.text} for g in rbs]
        assert any({("delete", "old"), ("insert", "new")} <= m for m in ok_)
        rcl, bcl_r = q_(changelog="all"), q_(locale="EN", channel="BETA", changelog="all")
        _has(rcl, total=3, changelog="all", sort="newest")
        assert [type(h.change) for h in rcl.hits] == [mc_, mc_, ac]
        for hs, cl_, ex in ((rcl.hits, ac, tadd), (bcl_r.hits, ac, tbeta), (bcl_r.hits, mc_, tmod)):
            assert [k.text_key for h in hs if isinstance(h.change, cl_) for k in h.keys] == [ex]
        mmap = {(h.text_source, k.text_key): (h, k) for h in rcl.hits[:2] for k in h.keys}
        assert any(r.filename == ci for r in mmap[("TextMap", tmod)][1].excel_refs)
        b_h, b_k = mmap[("Readable", "BookWind")]
        assert b_k.readable_title == "翠绿之影" and isinstance(b_h.change, mc_)
        assert any(isinstance(b, _DK) for b in b_h.change.diff)
        assert _one("", "Readable", changelog="modified").keys[0].text_key == "BookWind"
        a, b = (q_(changelog="modified", limit=1, offset=i) for i in (0, 1))
        assert a.total == b.total == 2 and a.hits[0].keys[0].text_key != b.hits[0].keys[0].text_key
    dts_w, trs_w = [fx.dt(1, " \t\n\u3000\u00a0 "), fx.dt(2, "蒙德晨风")], [fx.tr(1, ws_k)]
    wb = fx.quick_bundle(t / "ws_b", ("7.2",), dts_w, [*trs_w, fx.tr(2, "200001")])
    with q.BundleSearcher(wb, manifest_sha256=None) as ms:
        qm = partial(_srch, ms)
        r1, r2 = qm(first_seen_min="7.2", first_seen_max="7.2"), qm(query=fq(text="蒙德"))
        assert all((r_.total, [h.doc_id for h in r_.hits]) == (1, [2]) for r_ in (r1, r2))
    with closing(sqlite3.connect(f"{(ro_d / 'data.sqlite').as_uri()}?mode=ro", uri=True)) as cn:
        q_vs = "SELECT 1 FROM version_spans WHERE in_latest_beta_mask!=0"
        q_tr = f"SELECT 1 FROM text_records WHERE (meta & {models.REC_META_IN_LATEST_BETA}) != 0"
        assert cn.execute(q_vs).fetchone() is None and cn.execute(q_tr).fetchone() is None
    for sub in ("chs", "en"):
        idx = tantivy.Index.open(str(ro_d / "tantivy" / sub))
        tq = tantivy.Query.term_query(idx.schema, "scopes", "latest_beta")
        assert not getattr(idx.searcher().search(tq, limit=10, count=True), "count", 0)
    with q.BundleSearcher(ro_d, manifest_sha256=None, limits=q.QueryLimits.unbounded()) as ro_s:
        assert ro_s.manifest.latest_beta is None
        _ER(ValueError, _srch, ro_s, channel="BETA")
        for loc in types.LOCALES:
            r_ = _srch(ro_s, locale=loc, scope="all", limit=None)
            assert r_.total > 0 and not any(x.in_latest_beta for h in r_.hits for x in (h, *h.keys))
    sws = cfg_loader.load_substitutions((ws := synthetic_workspace).substitutions_path)
    with timeline.load_timeline(ws.sources_path, registry_path=ws.registry_path) as tl:
        p_tp = partial(rtp, tl, substitutions=sws, schemas=ws.schemas_dir)
        ser, par, r4 = p_tp(max_workers=1), p_tp(max_workers=2), p_tp(max_workers=4)
        assert _ENC(par) == _ENC(r4) == _ENC(ser) and ser.latest_rel_subtitle_doc_ids is not None
        eb_ = {sc: {lc: dict[str, int]() for lc in types.LOCALES} for sc in ("TextMap", "Subtitle")}
        for r in (x for x in ser.text_records if x.in_latest_beta and x.text_source in eb_):
            eb_[r.text_source][r.locale][r.text_key] = r.doc_id
        assert ser.latest_beta_textmap_doc_ids == eb_["TextMap"]
        assert ser.latest_beta_subtitle_doc_ids == eb_["Subtitle"]
        bmap: dict[types.Channel, tx_m.TextBootData] = {}
        for ch, sn in (("REL", tl.latest_rel), ("BETA", tl.latest_beta)):
            assert sn is not None
            vl_, pr = sn.version.label, sn.primary_reader
            fm, raw = cfm(vl_), {lc: etm(pr, lc, version_label=vl_) for lc in types.LOCALES}
            man = md_.extract_manual_textmap_for_snapshot(pr, fm, raw)
            tks = md_.collect_readable_title_hash_keys(pr, fm)
            vh = tuple(excel.build_valid_hash_ints(raw["CHS"].keys() | raw["EN"].keys()))
            ttm = {lc: {k: raw[lc][k] for k in tks if k in raw[lc]} for lc in types.LOCALES}
            bmap[ch] = tx_m.TextBootData(valid_hash_ints=vh, manual_textmap=man, title_textmaps=ttm)
        with clg.spawn_executor(2) as pool:
            assert _ENC(p_tp(max_workers=1, preloaded_boot=bmap)) == _ENC(ser)
            assert _ENC(p_tp(max_workers=2, preloaded_boot=bmap, executor=pool)) == _ENC(ser)
    mr_ = partial(fx.make_text_pipeline_result, versions=fx.vers("7.2"), latest_rel_code=fx.V72)
    m_res = mr_(distinct_texts=[fx.dt(1, "占位文本")], text_records=[fx.tr(1, "1")])
    bbf = partial(bd.build_bundle_from_pipeline_result, heap_size=15_000_000, num_threads=1)
    bbf(m_res, rb_out := t / "rb_b")
    with monkeypatch.context() as mp:
        err_t = RuntimeError("simulated tantivy boom")
        mp.setattr(bd, "build_tantivy_indexes", lambda *_a, **_k: (_ for _ in ()).throw(err_t))
        _ER(RuntimeError, bbf, m_res, rb_out, match="tantivy boom")
    assert (rb_out / "manifest.json").is_file() and not list(rb_out.parent.glob(".*.build.*"))
    with monkeypatch.context() as mp:
        mp.chdir(ws.root)
        p_bb = partial(bd.build_bundle, sources_path=ws.sources_rel_only_path, num_threads=1)
        p_bb = partial(p_bb, schemas_dir=ws.schemas_dir, heap_size=15_000_000)
        _ER(ValueError, _rb, t / "bad_c", t / "sch_o", match="cannot both be specified")
        ao, aa = t / "at_b", t / "at_b.tar.zst"
        assert [_rb(ao), _rb(ao, pk=aa)] == [[(i, n) for i in range(1, n + 1)] for n in (6, 7)]
        om, oa = (ao / "manifest.json").read_bytes(), aa.read_bytes()
        err_p = OSError("disk full during pack")
        mp.setattr(bd, "stage_bundle_archive", lambda *_a, **_k: (_ for _ in ()).throw(err_p))
        _ER(OSError, _rb, ao, None, aa, match="disk full during pack")
        assert (ao / "manifest.json").read_bytes() == om and aa.read_bytes() == oa
        assert not list(t.glob(".*.build.*")) and not list(t.glob(".*.tmp.*"))
    rp_, ls_ = "ART/UI/Readable", ("BookWind", "WeaponSkyward", "BookExtra")
    lr = [(i, f"{rp_}/CHS/{s}_CHS.txt", f"{rp_}/EN/{s}_EN.txt") for i, s in enumerate(ls_, 1)]
    lr.append((4, "ART/UI/Atlas/Icon", f"{rp_}/EN/OnlyEn_EN"))
    d_r = [(100, [1, 3], 9001), (200, [1], 9002), (201, [2], 9003), (202, [4], 9005)]
    rm_: dict[str, object] = {sm.LOCALIZATION_TABLE: fx.rows("id scPath enPath", lr)}
    rm_[sm.DOCUMENT_TABLE] = fx.rows("id contentLocalizedIds titleTextMapHash", d_r)
    rm_[sm.WEAPON_TABLE] = [{"id": 11401, nh: 9004, "storyId": 201}]
    tc = _d("9001=合集标题|9002=风之史诗|9003=武器典籍|9004=天空之刃|9005=书名")
    e_s = "9001=Anthology Title|9002=Chronicle of Wind|9003=Armory Compendium|"
    tms_: _TM = {"CHS": tc, "EN": _d(f"{e_s}9004=Skyward Blade|9005=Title")}
    ts_ = md_.extract_readable_titles_for_snapshot(mr(rm_), cfm("7.2"), tms_, substitutions=subs)
    et_s = "BookWind:9002:document:CE|WeaponSkyward:9004:weapon:CE|BookExtra:9001:document:C"
    for k, h, sk, md in (x.split(":") for x in f"{et_s}|OnlyEn:9005:document:E".split("|")):
        assert "C" not in md or ts_[(k, "CHS")] == (tc[h], sk)
        assert "E" not in md or ts_[(k, "EN")] == (tms_["EN"][h], sk)
    mrg_t = md_.merge_readable_titles({}, {("BetaBook", "EN"): ("Beta Title", "weapon")})
    assert mrg_t[0].source_kind == "weapon" and mrg_t[0].in_beta
    tm_s = 'MapCHS=\xef\xbb\xbf{"1":"P1","2":"Same","3":"Primary"}|MapCHS_0={"4":"Shard0"}|'
    tm_s += 'CHS_1={"5":"ShortName"}|Map_MediumCHS={"2":"Same","3":"MedDiff","6":"MedOnly"}|'
    tm_s += '_MediumCHS_0={"7":"MedShard","8":null}|EN={"10":"Base","11":null}|'
    tm_s += 'MapEN_Medium={"12":"AltMedEN"}'
    tm_r = mr({f"TextMap/Text{k}.json": v.encode("latin1") for k, v in _d(tm_s).items()})
    with cl.at_level(wrn):
        chs_tm = etm(tm_r, "CHS", version_label="7.2")
    assert chs_tm == _d("1=P1|2=Same|3=Primary|4=Shard0|5=ShortName|6=MedOnly|7=MedShard")
    assert any(all(x in r.message.lower() for x in ("[7.2]", "3", "medium")) for r in cl.records)
    assert etm(tm_r, "EN", version_label="7.2") == {"10": "Base", "12": "AltMedEN"}
    pk = ext.parse_supplementary_readable_key
    assert pk("？？？ [Book155_EN (0)].txt", "EN") == "Book155"
    assert ext.strip_anime_book_header("<!-- LANG: EN | ID: Book155_EN -->\r\nBody") == "Body"
    assert ext.cjk_ratio("") == 0.0 and 0.4 < ext.cjk_ratio("你好ab") < 0.6
    hdr, sc_ = "<!-- LANG: EN | ID: Book155_EN -->\n", "Same English copy."
    sp_s = f"EN/Thick Notebook [Book155_EN]={hdr}这是一本厚厚的中文笔记本。||"
    sp_s += f"EN/？？？ [Book155_EN (0)]={hdr}This is an English notebook.||"
    sp_s += f"EN/Copy A [Book3_EN]={sc_}\n||EN/Copy B [Book3_EN (0)]={sc_}\r\n ||"
    sp_s += "CHS/A_Wrong [Book1_CHS]=Accidental English text||"
    sp_s += "CHS/B_Right [Book1_CHS (0)]=正确的中文内容||CHS/A_First [Book2_CHS]=你好，世界！||"
    sp_s += "CHS/B_Second [Book2_CHS (0)]=再见世界。"
    supp = mr({f"{k}.txt": v for k, v in _d(sp_s, "||").items()})
    cl.clear()
    es_ = partial(ext.extract_readable_supplementary, supp, version_label="7.2.54")
    with cl.at_level(dbg):
        assert es_("EN") == {"Book155": "This is an English notebook.", "Book3": f"{sc_}\n"}
        assert es_("CHS") == {"Book1": "正确的中文内容", "Book2": "再见世界。"}
    assert sum(r.levelno == wrn for r in cl.records) == 1 and pk("NoBrackets.txt", "EN") is None
    assert _hlog(wrn, "[7.2.54]", "Book2", "CHS/A_First [Book2_CHS].txt")
    for tok in ("EN/Thick Notebook [Book155_EN].txt", "Book3", "Book1"):
        assert _hlog(dbg, "[7.2.54]", tok)
    en_c = (
        ("Book166", b"gemstone \xa1\xaa carved", "gemstone — carved", "gb18030"),
        ("Book168", b"Thanks \xa8\x80\xa8\x80", "Thanks ██", "gb18030"),
        ("Book171", b"course \x97 this", "course — this", "cp1252"),
        ("BookCp1252Adj", b"don\x92t say \x93word\x97word\x94", "don’t say “word—word”", "cp1252"),
        ("BookUtf16", "Hello — world".encode("utf-16"), "Hello — world", "utf-16"),
        ("BookUtf8BomBad", b"\xef\xbb\xbfHello \xff", "Hello \ufffd", ""),
        ("BookBrokenUtf8", b"Hello \xe2\x80\x94 world \xff", "Hello — world \ufffd", ""),
        ("BookCorrupt", b"bad \x81 bytes", "bad \ufffd bytes", ""),
    )
    en_x = {"Dup.txt": b"English A", "Dup_EN.txt": b"English B"}
    en_x |= {"Clean.txt": "这是一段中文文本".encode(), "Clean_EN.txt": b"Pure English text"}
    en_f = {f"Readable/EN/{k}_EN.txt": b for k, b, _, _ in en_c}
    en_f |= {f"Readable/EN/{k}": v for k, v in en_x.items()}
    cl.clear()
    with cl.at_level(dbg):
        got_en = ext.extract_readable_official(mr(en_f), "EN", version_label="1.5")
    exp_en = {k: e for k, _, e, _ in en_c} | {"Dup": "English A", "Clean": "Pure English text"}
    assert got_en == exp_en and sum(r.levelno == wrn for r in cl.records) == 4
    for k, _, _, enc in en_c:
        lvl, tag = (dbg, "Decoded non-UTF-8") if enc else (wrn, "Invalid UTF-8 bytes in")
        assert _hlog(lvl, f"[1.5] {tag} Readable/EN/{k}_EN.txt", enc)
    assert _hlog(dbg, "[1.5] Official Readable collision", "Clean_EN.txt")
    assert _hlog(wrn, "[1.5] Official Readable collision", "Dup.txt")
    chs_f = {"Readable/CHS/BookGb_CHS.txt": "蒙德城的风".encode("gb18030")}
    chs_f["Readable/CHS/BookTruncUtf8_CHS.txt"] = b"\xe4\xbd\xa0\xe5\xa5"
    shdr = b"1\n00:00:00,000 --> 00:00:01,000\n"
    sf = {"Subtitle/EN/Cut1.srt": shdr + b"Line A\n", "Subtitle/EN/Cut1_EN.srt": shdr + b"Line B\n"}
    cl.clear()
    with cl.at_level(dbg):
        got_c = ext.extract_readable_official(mr(chs_f), "CHS", version_label="1.5")
        assert ext.extract_subtitle(mr(sf), "EN", version_label="2.0") == {"Cut1": "Line A"}
        ps = partial(ext.parse_subtitle_srt, context="Subtitle/EN/Cp.srt", locale="EN")
        assert ps(shdr + b"don\x92t go\n", version_label="2.0") == "don\u2019t go"
    assert got_c == {"BookGb": "蒙德城的风", "BookTruncUtf8": "你\ufffd"}
    assert _hlog(dbg, "[1.5] Decoded non-UTF-8 Readable/CHS/BookGb_CHS.txt", "gb18030")
    assert _hlog(wrn, "[1.5] Invalid UTF-8 bytes in Readable/CHS/BookTruncUtf8_CHS.txt")
    assert _hlog(wrn, "[2.0] Subtitle key collision for (EN, Cut1)")
    assert _hlog(dbg, "[2.0] Decoded non-UTF-8 Subtitle/EN/Cp.srt", "cp1252")
    root, restore = logging.getLogger(clg.ROOT_LOGGER_NAME), clg.configure_logging(logging.NOTSET)
    try:
        fm_ = root.handlers[0].formatter
        assert clg.current_log_level() == dbg and not root.propagate and len(root.handlers) == 1
        rec = logging.LogRecord("homodgcat.text.extractors", dbg, __file__, 1, "hello", (), None)
        assert fm_ is not None and fm_.format(rec) == "DEBUG homodgcat.text.extractors: hello"
    finally:
        restore()
    script = """import concurrent.futures as f,logging as g,multiprocessing as m
import homodgcat.core.logging as c,homodgcat.text.extractors as x
for l,t in((g.NOTSET,'notset'),(g.ERROR,'err'))if __name__=='__main__'else():
 with f.ProcessPoolExecutor(1,m.get_context('spawn'),c.configure_worker_logging,(l,))as p:
  for b,k in((b'don\\x92t','dbg'),(b'bad \\x81','warn')):
   p.submit(x.parse_subtitle_srt,b,context=f'{k}-{t}',locale='EN',version_label='1.5').result()"""
    cmd = [sys.executable, "-c", script]
    err = subprocess.run(cmd, capture_output=True, encoding="utf-8", check=True).stderr
    assert "DEBUG homodgcat.text.extractors: [1.5] Decoded non-UTF-8 dbg-notset" in err
    assert "WARNING homodgcat.text.extractors: [1.5] Invalid UTF-8 bytes in warn-notset" in err
    assert "dbg-err" not in err and "warn-err" not in err
    c71, c72, c725, c73, c50 = fx.V71, fx.V72, fx.V7250, fx.V73, fx.V7350
    b_, c74, c51 = "k_const=不变文本|k_gap=间断文本", ev_("7.4"), ev_("7.3.51")
    s0 = f"0.9;{b_};BookA=书卷一;||7.1;k_const=不变文本;BookA=书卷一;SubA=字幕一||"
    s0 += f"7.2;{b_};BookA=书卷一;SubA=字幕一||7.2.50;{b_};;SubA=字幕一"
    ref, d0 = _ra(s0, cs0 := (ev_("0.9"), c71, c72, c725), "raw"), _ra(s0, cs0, "log")
    assert _ENC(d0) == _ENC(ref)
    assert calls == [["k_const", "k_gap"], ["BookA"], ["SubA"], ["k_gap"]]
    bk = {(r.text_source, r.text_key): r for r in d0.text_records}
    exp_m = {
        ("TextMap", "k_const"): (0b1111, 0),
        ("TextMap", "k_gap"): (0b1101, 0),
        ("Subtitle", "SubA"): (0b1110, 1),
        ("Readable", "BookA"): (0b0111, 0),
    }
    assert {k: (r.version_mask, r.pair_first_seen_seq) for k, r in bk.items()} == exp_m
    assert all(d.version_mask > 0 for d in d0.distinct_texts)
    assert bk[("Readable", "BookA")].in_latest_beta and d0.effective_latest_beta["Readable"] == c72
    _ER(ValueError, _feed, "7.2;;-;-||7.1;;-;-")
    s3_s = "7.1;1=甲|2=共享;Book1=卷一;-||7.2;1=乙|2=共享;Book1=卷一;-||7.2.50;1=甲|9=测;;-"
    s_res, mrg = _ra(s3_s, cap := {c72, c725}), ta(capture_version_codes=cap, locales=("CHS",))
    for sl in ((0, 2), (2, 3)):
        mrg.merge_chunk(_feed(s3_s, cap, "", sl).export_chunk("CHS"))
    ch, ks_ = mrg.finalize(), ("distinct_texts", "text_records", "captured_snapshots")
    assert all(_ENC(getattr(ch, k)) == _ENC(getattr(s_res, k)) for k in ks_)
    ro_r = _ra("7.1;1=正文;-;Sub1=字幕||7.2;1=正文;-;Sub1=字幕")
    assert all(v is None for v in ro_r.effective_latest_beta.values())
    assert not any(x.in_latest_beta for x in (*ro_r.distinct_texts, *ro_r.text_records))
    br = _ra("7.2;1=正式;-;Sub1=字幕||7.2.50;1=测试;-;")
    assert br.effective_latest_beta == {"TextMap": c725, "Readable": None, "Subtitle": c72}
    assert next(r for r in br.text_records if r.text_source == "Subtitle").in_latest_beta
    r1 = _ra("7.2;1=甲;B1=卷一;Sub1=旧字幕||7.3;1=乙;B1=卷一;||7.3.50;1=丙;;", (c72, c73, c50))
    assert r1.effective_latest_rel == {"TextMap": c73, "Readable": c73, "Subtitle": c72}
    assert r1.effective_latest_beta == {"TextMap": c50, "Readable": c73, "Subtitle": c72}
    sr1 = next(r for r in r1.text_records if r.text_source == "Subtitle")
    _has(sr1, version_mask=1, pair_first_seen_seq=0, in_latest_rel=True, in_latest_beta=True)
    cl1 = _bcl(r1, c73, c72, c50, c73)
    assert {(e.channel, e.text_source) for e in cl1} == {("REL", "TextMap"), ("BETA", "TextMap")}
    s2 = "7.2;1=甲;-;SubOld=旧字幕||7.3;1=乙;-;||7.4;1=丙;-;SubOld=旧字幕|SubNew=新字幕"
    cl2 = [e for e in _bcl(_ra(s2, (c72, c73, c74)), c74, c73) if e.text_source == "Subtitle"]
    assert [(e.text_key, e.change_kind) for e in cl2] == [("SubNew", "added")]
    s3 = "7.3;1=甲;BookOld=旧书;-||7.3.50;1=乙;;-||7.3.51;1=丙;BookOld=旧书|BookNew=新书;-"
    cl3 = _bcl(_ra(s3, (c73, c50, c51)), c73, None, c51, c50)
    rd3 = [e for e in cl3 if e.channel == "BETA" and e.text_source == "Readable"]
    assert [(e.text_key, e.change_kind) for e in rd3] == [("BookNew", "added")]
    s5 = "7.0;1=风起|2=重复文案|3=风起;-;s1=字幕一||7.1;1=风起|2=变更文案|4=带注音;-;s1=字幕一||"
    s5 += "7.2;;-;||7.3;1=风起|2=变更文案|4=带注音|5=新增;-;s1=字幕二||"
    s5 += "7.3.50;1=风起|2=测服文案|5=新增;-;s1=字幕二"
    vs5, cm_ = [ev_("7.0"), c71, c72, c73, c50], aggregator.ChunkMerger
    d_res = _ra(s5, cc5 := {c71, c73, c50}, "ruby", 10)
    chunks = [_feed(s5, (), "ruby", sl).export_chunk("CHS") for sl in ((0, 2), (2, 3), (3, 5))]
    cm1, cm2 = cm_(locale="CHS", capture_version_codes=cc5), cm_(locale="CHS")
    for c_ in chunks:
        cm1.merge_chunk(c_)
        cm2.merge_chunk(c_)
    assert cm1.distinct_count == len(d_res.distinct_texts)
    assert [v.code for v in cm1.version_presence()] == vs5
    exp_c, fc_ = cm2.export_chunk(), aggregator.finalize_from_chunk
    ffc = fc_(exp_c, merged_versions=exp_c.versions, doc_id_offset=10, capture_version_codes=cc5)
    assert _ENC(cm1.finalize(doc_id_offset=10)) == _ENC(ffc) == _ENC(d_res)
    (bm_ := cm_(locale="CHS")).merge_chunk(chunks[2])
    _ER(ValueError, bm_.merge_chunk, chunks[0], match="strictly increasing")
    txts = {1: "旧中文", 2: "新中文", 3: "Old EN", 4: "New EN"}
    cs_: dict[int, dict[tuple[fx.Loc, fx.Src], dict[str, int]]] = {
        c71: {("CHS", "TextMap"): {"1": 1}, ("EN", "TextMap"): {"1": 3}},
        c72: {("CHS", "TextMap"): {"1": 2, "2": 2}, ("EN", "TextMap"): {"1": 4, "2": 4}},
        c725: {("CHS", "TextMap"): {"1": 1, "2": 2}, ("EN", "TextMap"): {"1": 3, "2": 4}},
    }
    p_bc = partial(bcl, captured_snapshots=cs_, distinct_text_by_doc_id=txts, latest_rel_code=c72)
    p_bc = partial(p_bc, previous_rel_code=c71, latest_beta_code=c725, previous_beta_base_code=c72)
    co, eo = p_bc(locales=("CHS",)), p_bc(locales=("EN",))
    got = [e for c_ in ("REL", "BETA") for xs in (co, eo) for e in xs if e.channel == c_]
    assert got == p_bc(locales=types.LOCALES)
    p, k, o = "PartialExcel", "FullRelPrunedKeepBeta", "FullRelOnlyPruned"
    blob, lh = el.compress_excel_bytes(b"[\n  {}\n]\n"), el.encode_line_hashes([(2, "1001")])
    c1, v1 = [dlg.coll("quest:1", "quest")], [dlg.conv(1, "quest:1/talk:1:1:0", "quest:1")]
    l1 = [dlg.dline(1, 1, "quest:1", 0, 1, "1001", 1)]
    d_res_p = dlg.dlg_result("7.2", collections=c1, conversations=v1, dialogue_lines=l1)
    ek_ = (
        "file_id filename in_beta line_count_rel line_count_beta "
        "hash_count_rel hash_count_beta version_mask"
    )
    ef_t = (
        (1, p, True, 20, 25, 2, 2, 0b11),
        (2, k, True, 15, 18, 1, 1, 0b11),
        (3, o, False, 10, 0, 1, 0, 0b01),
    )
    efs = [mc(fx.row(ek_, r) | {"in_rel": True}, models.ExcelFileRow) for r in ef_t]
    xr_t = (("1001", p, 4, 2, 5, 3), ("1002", p, 10, 1, 11, 1), ("1001", k, 7, 4, 8, 2))
    ers = [fx.xref(x, f, beta=True, line=a, cnt=b, b_line=c, b_cnt=d) for x, f, a, b, c, d in xr_t]
    ers.append(fx.xref("1001", o, line=3, cnt=1))
    fc_b = {"line_count": 3, "byte_size": 10, "content_zstd": blob, "line_hashes_zstd": lh}
    fc_p = ((p, "REL"), (p, "BETA"), (k, "REL"), (k, "BETA"), (o, "REL"))
    fcs = [mc({"filename": f, "channel": c, **fc_b}, models.ExcelFileContentRow) for f, c in fc_p]
    ed_k, ed_r = "channel filename change_kind diff_zstd", models.ExcelDiffRow
    ed_t = [("REL", k, "modified", b"rel-diff"), ("BETA", k, "modified", b"beta-diff")]
    ed_t.append(("REL", o, "added", b"rel-only-add"))
    eds = [mc(fx.row(ed_k, r) | {"locale": "CHS", f"{r[2]}_records": 1}, ed_r) for r in ed_t]
    dts = [fx.dt(1, "重叠文本", mask=0b11, beta=True), fx.dt(2, "保留文本", mask=0b11, beta=True)]
    trs = [fx.tr(i, f"100{i}", mask=0b11, beta=True) for i in (1, 2)]
    exp_c, exp_r = {(1, "REL"), (1, "BETA"), (2, "BETA")}, {("1001", 2, 0, 1, 0, 0, 8, 2)}
    exp_r |= {("1001", 1, 0, 1, 0, 0, 5, 3), ("1002", 1, 1, 1, 10, 1, 11, 1)}
    ins = "INSERT INTO excel_changelogs VALUES('REL',0,'BadRemoved','removed',0,0,0,X'')"
    wt = partial(sw.write_text_tables, versions=fx.vers("7.2", "7.2.50"), distinct_texts=dts)
    wt = partial(wt, text_records=trs, readable_titles=[], excel_files=efs, excel_refs=ers)
    wt = partial(wt, changelog_entries=[], excel_file_contents=fcs, excel_diffs=eds)
    for sp_ in (False, True):
        conn, stg = sw.open_sqlite_staging(t / f"prune_{int(sp_)}.sqlite")
        with closing(conn):
            wt(conn, dialogue_result=d_res_p if sp_ else None)
            sw.write_dialogue_tables(conn, d_res_p)
            if not sp_:
                assert sw.prune_dialogue_excel_overlap(conn) == (2, 3)
            q_s = conn.execute
            assert set(q_s("SELECT * FROM text_excel_refs")) == exp_r
            f_rs = {(r[1], *r[4:10]) for r in q_s("SELECT * FROM excel_files")}
            assert f_rs == {(p, 1, 1, 20, 25, 1, 2), (k, 0, 1, 0, 18, 0, 1)}
            assert set(q_s("SELECT file_id,channel FROM excel_file_contents")) == exp_c
            tbls = {r[0] for r in q_s("SELECT name FROM sqlite_master WHERE type='table'")}
            assert "excel_blobs" not in tbls and "excel_diff_blobs" not in tbls
            ec_r = q_s("SELECT filename,channel,diff_zstd FROM excel_changelogs")
            assert {(r[0], r[1], bytes(r[2])) for r in ec_r} == {(k, "BETA", b"beta-diff")}
            _ER(sqlite3.IntegrityError, q_s, ins)
        stg.unlink(missing_ok=True)
    sp_d = "1.0;1:一 2:二 3:三;;1|1.1;1:一 2:二 3:三;;1|1.2;1:一 2:二改 4:四;;1|"
    sp_d += "1.3;1:一 2:二改 4:四 5:五;;0|1.4;1:一 2:二改 4:四;4:四 5:五 6:六;0|"
    sp_d += "1.5;1:一 2:二改 4:四 7:七;4:四 5:五改 6:六;0|1.6;1:一 4:主版本;4:中版本 6:六;0|"
    sp_d += "1.7;1:一 1:一 8:八;;0|1.8;;;0|1.9;9:九;;0"
    cs = []
    for v, pv_, m_, cr in (x.split(";") for x in sp_d.split("|")):
        f_ = {tm_p: _tj(pv_, cr == "1")} if pv_ else {"Readable/CHS/empty.txt": "placeholder"}
        cs.append((v, f_ | ({med_p: _tj(m_)} if m_ else {})))
    shas = mgr(repo := t / "delta_repo", cs)
    with ExitStack() as st:
        _dseq([st.enter_context(git_reader.GitSnapshotReader(repo, s)) for s in shas], "CHS", "1")
    cpfx = "蒙德城的风吹过翠绿的草原与高塔" * 6
    epfx = "The wind of Mondstadt blows across emerald meadows and towers " * 4
    cb, cm = _mk(13_500, cpfx, "。", "改", (5, 7000, 13499), 4000, "新增。")
    eb_d, em_d = _mk(15_000, epfx, ".", "mod ", (10, 8000, 14999), 5000, "added.")
    chs_r = [mr({tm_p: _tj(x)}) for x in (cb, cm, [*reversed(cm[:200]), *cm[200:]])]
    _dseq([*chs_r, mr({tm_p: _tj(cm), med_p: _tj([("888888", "中文本条目。")])})], "CHS", "5")
    _dseq([mr({tme: _tj(x)}) for x in (eb_d, em_d)], "EN", "5")
    elig, scan = excel.eligible_excel_name, excel.scan_excel_object_refs_detailed
    assert elig(_ex("Weapon", 1)) == _ex("Weapon") and elig(tme) is None
    bp_s = "DialogExcelConfigData.json TalkExcelConfigData_0.json Nested/Sub.json"
    assert all(elig(f"ExcelBinOutput/{p_}") is None for p_ in bp_s.split())
    valid = {1, 2, 3, 100001, 200001, 200002, 200003, 300001, 300002, 300003}
    pay = _DEC("""[{"id":1,"flag":true,"singleTextMapHash":100001,"obf":200001,"arr":[300001,0]},\
{"id":2,"flag":true,"obf":200002,"arr":[300002],"few":1},{"id":3,"flag":false,"obf":200003,\
"arr":[300003,999999],"few":2},{"id":4,"obf":888888},{"id":5,"obf":0},{"id":6},{"id":7}]""")
    m_set = scan(pay, valid)[0]
    assert {str(x) for x in valid if x > 3} <= m_set and not ({"1", "2", "3"} & m_set)
    assert scan({"r1": {th: 100001}}, valid)[0] == {"100001"}
    ex_l = _DEC("""[{"descTextMapHash":[1001,9001,9002,9003,9004]},{"tipTextMapHashList":[[1002],\
[9005,9006,9007]]},{"note_text_map_hash_list":[1003,9008,9009,0]}]""")
    n_sp = "r:obf:400m+1,1500m+2,2600m+3,3700m+4,900m+5:2600m+3:1|"
    n_sp += "r:obf:200m+1,400m+2:200m+1,400m+2:1|r:obf:1352868596,3917121292:3917121292:1|"
    n_sp += "s:obf:150m,37m,100:150m,187m,224m:1|s:obf:200m,130m,30:2150m:1|"
    n_sp += "s:talkId:100m,250m,7:1100m:0|s:groupId:133001000,1,300:133001123:0|"
    n_sp += "s:ts:1600m,86400,25:1600086400:0|s:dialogId:4015142100,1,25:4015142111:0|"
    n_sp += "b:audioHash:-1500m-1:1500m+3,2500m+4:0|b:pathHash:4294967395:1500m+3,2500m+4:0|"
    n_sp += "d:obf:251510305:251510305:1|1:groupId:133711120:133711120:0|"
    n_sp += "a:ids:250m+1,450m+2:250m+1:0"
    b3t = (500 * _M + 2, 1500 * _M + 3, 2500 * _M + 4, 3500 * _M + 5)
    for kd, k_, ps_, vs_, ok in (x.split(":") for x in n_sp.split("|")):
        ns, vh = [_nv(x) for x in ps_.split(",")], {_nv(x) for x in vs_.split(",")}
        d1, r_ = {"id": 1, k_: ns[0]}, [{k_: v} for v in (*ns, *(b3t if kd == "b" else ()))]
        pm: dict[str, object] = {"d": d1, "1": [d1], "a": [{"id": 1, k_: ns}]}
        p_: object = _s(k_, ns[0], ns[1], ns[2]) if kd == "s" else pm.get(kd, r_)
        assert scan(p_, vh)[0] == ({str(x) for x in vh} if ok == "1" else set())
    nest = [{"items": [{"nested": [250 * _M + i * 130 * _M for i in range(24)]}]}]
    mixed = _s("mixed", 1, 1, 49) + _s("mixed", 1500 * _M + 1, 1000 * _M + 1, 3)
    assert scan(ex_l, {1001, 1002, 1003})[0] == {"1001", "1002", "1003"}
    assert scan(nest, {1550 * _M})[0] == {str(1550 * _M)} and not scan(mixed, {2500 * _M + 2})[0]
    assert scan([{"id": 1, "obf": 2836818771}], {1, 2836818771})[0] == {"2836818771"}
    assert not scan(_s("id", 72141, 0, 20) + _s("id", 70000, 1, 500), {72141})[0]
    assert not scan([{"id": 1, "dropId": 208001500}, *_s("id", 2, 1, 4)], {208001500})[0]
    same = fx.rows("textMapId textMapContentTextMapHash", [("K1", 1001), ("K2", 1002)])
    ors = _DEC("""[{"itemCode":"ITEM_B","OLDKEYAAAAA":20.0,"nameTextMapHash":1002,\
"OLDDESCHASH":2002,"rate":0.3,"paramDescList":[3001,0,3002]},{"itemCode":"ITEM_A",\
"OLDKEYAAAAA":20.0,"nameTextMapHash":1001,"OLDDESCHASH":2001,"rate":0.6,"paramDescList":[3001]},\
{"itemCode":"ITEM_DEL","OLDKEYAAAAA":10.0,"nameTextMapHash":1004,"OLDDESCHASH":2004}]""")
    nrs = _DEC("""[{"itemCode":"ITEM_A","NEWKEYBBBBB":20.0,"nameTextMapHash":1001,\
"NEWDESCHASH":2099,"rate":0.6000000238418579,"paramDescList":[3001]},{"itemCode":"ITEM_B",\
"NEWKEYBBBBB":20.0,"nameTextMapHash":1002,"NEWDESCHASH":2002,"rate":0.30000001192092896,\
"paramDescList":[3001,0,3003]},{"itemCode":"ITEM_NEW","NEWKEYBBBBB":30.0,"nameTextMapHash":1003,\
"NEWDESCHASH":2003,"paramDescList":[3004]},{"itemCode":"ITEM_EMPTY","NEWKEYBBBBB":40.0,\
"nameTextMapHash":9999}]""")
    na = [fx.row(f"uid OBFONEAAAAA OBFTWOAAAAA {nh}", (u, 20.0, True, 1000 + u)) for u in (1, 2)]
    nb = [fx.row(f"uid OBFONEBBBBB OBFTWOBBBBB {nh}", (u, 20.0, True, 1000 + u)) for u in (1, 2)]
    o_d: dict[str, object] = {"Sample": ors, "PureNoise": na[:1], "NoiseOnly": na, "SameRaw": same}
    o_d["Removed"] = '[{"entryId":9,"nameTextMapHash":1001}]'
    o_d["NoId"] = '[{"tag":"dup","nameTextMapHash":1001},{"tag":"dup","nameTextMapHash":1004}]'
    n_d: dict[str, object] = {"Sample": nrs, "PureNoise": nb[:1], "NoiseOnly": nb, "SameRaw": same}
    n_d["Added"] = '[{"entryId":10,"nameTextMapHash":1003},{"entryId":11,"nameTextMapHash":9999}]'
    n_d["NoId"] = '[{"tag":"dup","nameTextMapHash":1003},{"tag":"dup","nameTextMapHash":1001}]'
    bc, dec = _d("1001=甲|2002=乙描述|3001=槽零|3004=槽新"), el.decode_excel_diff_blob
    oc = bc | _d("1002=乙|1004=丁|2001=甲描述|2004=丁描述|3002=槽二旧")
    nc = bc | _d("1002=乙改|1003=丙|2099=甲描述|2003=丙描述|3003=槽二新")
    ne = _d("1001=One|3001=Slot zero|1003=Three|2099=One desc|2002=Two new desc|2003=Three desc")
    otm: _TM = {"CHS": oc, "EN": _d("1001=One|3001=Slot zero|2001=One desc|2002=Two old desc")}
    bx = {(d.locale, d.filename): d for d in _xld(_xmr(o_d), _xmr(n_d), otm, {"CHS": nc, "EN": ne})}
    lines = el.format_canonical_excel_json(nrs).decode().splitlines()
    m_s = "CHS:PureNoise EN:PureNoise EN:NoiseOnly CHS:Removed EN:Removed EN:SameRaw"
    assert not ({(c, _ex(n)) for c, n in (x.split(":") for x in m_s.split())} & set(bx))
    sb_ = dec((sd_x := bx[("CHS", _ex("Sample"))]).diff_zstd)
    exp_x = [("modified", "ITEM_B"), ("added", "ITEM_NEW"), ("removed", "ITEM_DEL")]
    _has(sd_x, change_kind="modified", modified_records=1, added_records=1, removed_records=1)
    assert ("CHS", _ex("NoiseOnly")) in bx and sb_.id_field == "itemCode"
    assert [(r.change_kind, r.record_id) for r in sb_.records] == exp_x
    r0 = sb_.records[0]
    assert r0.new_line is not None and lines[r0.new_line - 1] == "  {"
    by_f = {f.field: f for f in r0.fields}
    for fn, ndl in ((nh, "1002"), ("paramDescList[2]", "3003")):
        fl = by_f[fn]
        assert isinstance(fl, el.ModifiedExcelField) and fl.diff and fl.new_line is not None
        assert fl.new_text_key == ndl and ndl in lines[fl.new_line - 1]
    uf = by_f["NEWDESCHASH"]
    assert isinstance(uf, el.UnchangedExcelField) and (uf.text, uf.text_key) == ("乙描述", "2002")
    assert isinstance(by_f["paramDescList[0]"], el.UnchangedExcelField)
    efs_ = {nh: (1, 1, 1), "NEWDESCHASH": (1, 0, 1), "paramDescList": (1, 1, 0)}
    assert {f.field: (f.added, f.modified, f.removed) for f in sb_.field_summaries} == efs_
    enb = dec(bx[("EN", _ex("Sample"))].diff_zstd)
    enm = {f.field: f for f in enb.records[0].fields}
    assert [(r.change_kind, r.record_id) for r in enb.records] == exp_x[:2]
    assert isinstance(enm["NEWDESCHASH"], el.ModifiedExcelField) and nh not in enm
    ab = dec((ad := bx[("CHS", _ex("Added"))]).diff_zstd)
    _has(ad, change_kind="added", added_records=1)
    assert ab.id_field == "entryId" and [r.record_id for r in ab.records] == ["10"]
    assert ab.records[0].new_line is not None
    em_o = _xmr({"Removed": o_d["Removed"], "Emptied": [{"entryId": 8, nh: 1001}]})
    em_n = _xmr({"Emptied": "[]", "Added": [{"entryId": 10, nh: 1002}]})
    em_tm: _TM = {"CHS": {"1001": "甲", "1002": "乙"}, "EN": {}}
    assert set(excel.extract_excel_snapshot_data(em_n, em_tm["CHS"].keys())) == {_ex("Added")}
    ed = _xld(em_o, em_n, em_tm, em_tm, [_ex(x) for x in ("Removed", "Emptied", "Added")])
    assert [(d.locale, d.filename, d.change_kind) for d in ed] == [("CHS", _ex("Added"), "added")]
    sb = dec((sm_ := bx[("CHS", _ex("SameRaw"))]).diff_zstd)
    _has(sm_, modified_records=1, added_records=0, removed_records=0)
    assert (sb.id_field, sb.records[0].record_id) == ("textMapId", "K2")
    nid = dec(bx[("CHS", _ex("NoId"))].diff_zstd)
    nr_ = [(r.change_kind, r.record_id) for r in nid.records]
    assert nid.id_field is None and nr_ == [("added", None), ("removed", None)]
    f0, f1 = nid.records[0].fields[0], nid.records[1].fields[0]
    assert isinstance(f0, el.AddedExcelField) and f0.text == "丙"
    assert isinstance(f1, el.RemovedExcelField) and f1.text == "丁"
    ck, oa_, na_ = f"groupId level {nh}", "OLDHASHAAAA", "NEWHASHBBBB"
    comp = fx.rows(ck, [(g, v, 3000 + (g - 1) * 2 + v) for g in (1, 2) for v in (1, 2)])
    g_n = fx.rows(ck, [(1, 1, 4001), (1, 2, 4003), (2, 1, 4004), (2, 2, 4002)])
    t01 = [{"groupId": 1, "level": 1, nh: 4001}]
    t01.append({"groupId": 1, "level": 2, "unlockQuestId": 20001, nh: 4002})
    opt_p = [{"level": 1, nh: 4001}]
    opt_p += [{"level": i, "preQuestId": 99 + i, nh: 4000 + i} for i in range(2, 6)]
    zo_d = {"ZeroNoise": _zt(oa_, 2010), "ZeroEdited": _zt(oa_, 2000), "CompSameRaw": comp}
    z_o = _xmr(zo_d | {"CompRemoved": comp, "GrowComp": fx.rows(ck, [(1, 1, 4001), (2, 2, 4002)])})
    zn_d: dict[str, object] = {"ZeroNoise": _zt(na_, 2010), "ZeroEdited": _zt(na_, 2000)}
    zn_d |= {"CompSameRaw": comp, "CompAdded": comp, "TwoRowOpt": t01, "OptPreQuest": opt_p}
    zn_d["ExplicitNull"] = [{"num": i or None, nh: 4001 + i} for i in range(4)]
    btm = {str(1000 + i): f"级{i}" for i in range(5)} | {str(2000 + i): f"提{i}" for i in range(5)}
    btm |= _d("2010=静|3001=a|3002=b|3003=c|3004=d") | {str(4000 + i): f"v{i}" for i in range(1, 6)}
    zt1: _TM = {"CHS": btm, "EN": {}}
    zt2: _TM = {"CHS": btm | {"2000": "提0改", "3002": "b改", "4002": "v2改"}, "EN": {}}
    zb = {d.filename: dec(d.diff_zstd) for d in _xld(z_o, _xmr(zn_d | {"GrowComp": g_n}), zt1, zt2)}
    assert _ex("ZeroNoise") not in zb and _ex("CompRemoved") not in zb
    gl, c_a = "groupId, level", [("added", x) for x in ("1, 1", "1, 2", "2, 1", "2, 2")]
    g_c = [("modified", "2, 2"), ("added", "1, 2"), ("added", "2, 1")]
    z_cs = [("ZeroEdited", "num", [("modified", "0")]), ("CompSameRaw", gl, [("modified", "1, 2")])]
    for k_, fid, recs in (*z_cs, ("CompAdded", gl, c_a), ("GrowComp", gl, g_c)):
        b_ = zb[_ex(k_)]
        assert b_.id_field == fid and [(r.change_kind, r.record_id) for r in b_.records] == recs
    ns_ = ("TwoRowOpt", "OptPreQuest", "ExplicitNull")
    assert [zb[_ex(k)].id_field for k in ns_] == ["level", "level", None]
    snd = [{"id": 1, th: 100001}, {"id": 2, th: 100002}]
    swd = [{"id": 1, th: 100001}, {"id": 2, th: 200002}]
    bo = {"k1": {"id": 20, nh: 200002}, "k2": {"id": 21}}
    rr_ = _xmr({"SameNoDelta": snd, "SameDeltaHit": swd, "RelOnly": [{"id": 10, nh: 100001}]})
    br_ = _xmr({"SameNoDelta": snd, "SameDeltaHit": swd, "BetaOnly": bo})
    it_p = ((2, "SameNoDelta"), (2, "SameDeltaHit"), (0, "RelOnly"), (1, "BetaOnly"))
    its, sdh = [(m_, _ex(n, 1), _ex(n)) for m_, n in it_p], _ex("SameDeltaHit")
    rvh, bvh = {100001, 100002}, {100001, 100002, 200002}
    ex_d, ed_fn = excel.extract_excel_snapshot_data, excel.extract_excel_dual_snapshot_data
    gr, gb = ed_fn(rr_, br_, rel_valid_hashes=rvh, beta_valid_hashes=bvh, items=its)
    er, eb2 = ex_d(rr_, (), valid_text_hashes=rvh), ex_d(br_, (), valid_text_hashes=bvh)
    assert all(_ENC(sorted(a.items())) == _ENC(sorted(b.items())) for a, b in ((gr, er), (gb, eb2)))
    assert "200002" not in gr[sdh].ref_positions and "200002" in gb[sdh].ref_positions
    jf, fsp = partial(msgspec.json.format, indent=2), el.find_top_level_record_byte_spans
    cl_b, cd_b = jf(je(swd)) + b"\n", jf(je(bo)) + b"\n"
    sl_, sd_ = fsp(cl_b, is_dict_of_dicts=False), fsp(cd_b, is_dict_of_dicts=True)
    assert len(sl_) == 2 and [_DEC(cl_b[a:b].rstrip(b",")) for a, b in sl_] == swd
    assert len(sd_) == 2 and b'"k1"' in cd_b[slice(*sd_[0])] and b'"k2"' in cd_b[slice(*sd_[1])]
    f71, f72 = (fx.build_snapshot_files(v, include_dialogue=False) for v in ("7.1", "7.2"))
    f73 = {**f72, tm_p: f72[tm_p].replace("测试剑", "七三剑")}
    f7350 = {p: b for p, b in f73.items() if not p.startswith(("Readable/", "Subtitle/"))}
    f7350[tm_p] = f73[tm_p].replace("七三剑", "测服剑")
    sp, rp = mmt(t / "co", rel=[("7.1", f71), ("7.2", f72), ("7.3", f73)], beta=[("7.3.50", f7350)])
    with timeline.load_timeline(sp, registry_path=rp) as tl:
        assert tl.rel_snapshots[-1].subtitle_carried_over and not tl.rel_snapshots[-1].has_subtitle
    cr, cp = _sp(sp, rp, v73 := ("7.3", "7.3.5x"), subs)
    assert _ENC(cp) == _ENC(cr)
    assert cr.effective_latest_rel == {"TextMap": c73, "Readable": c73, "Subtitle": c72}
    assert cr.effective_latest_beta == {"TextMap": c50, "Readable": c73, "Subtitle": c72}
    vb, sids = {v.label: v for v in cr.versions}, cr.latest_rel_subtitle_doc_ids
    assert vb["7.2"].has_subtitle and not vb["7.3"].has_subtitle
    assert sids is not None and "Intro" in sids["CHS"] and "Intro" in sids["EN"]
    ces = cr.changelog_entries
    assert {(e.channel, e.text_source) for e in ces} <= {("REL", "TextMap"), ("BETA", "TextMap")}
    rr, br_p, brr = t / "l_rel", t / "l_beta", t / "l_br"
    bb = {p: b for p, b in f72.items() if not p.startswith("Readable/")}
    ts_5 = ("测五十", "测五一", "测五二")
    f50, f51, f52 = ({**bb, tm_p: bb[tm_p].replace("测试剑", x)} for x in ts_5)
    f51_s = "CHS/BetaStay_CHS=常驻测试书|EN/BetaStay_EN=Stable beta book|"
    f51_s += "CHS/BetaEdit_CHS=主源五一修订 {REALNAME[ID(999)]}|EN/BetaEdit_EN=Primary 51 revised"
    f51_rd = f51 | {f"Readable/{k}.txt": v for k, v in _d(f51_s).items()}
    b_cs = [("7.3.50", f50), ("7.3.51", f51), ("7.3.52", f52), ("7.3.51r", f51_rd)]
    b50, b51, b52, b51r = mgr(br_p, b_cs)
    s50 = "BetaStay:常驻:Stay:常驻测试书:Stable beta book|BetaEdit:修订:Edit:五十初版:Draft 50"
    s52 = "BetaEdit:修订:Edit:五二修订:Revised 52|BetaAdded:新增:Added:五二新增:Added 52"
    br50, br52 = mgr(brr, [("7.3.50", _srd(s50)), ("7.3.52", _srd(s50) | _srd(s52))])
    sm_l = {"rel-current": str(rr), "beta-primary": str(br_p), "beta-readable": str(brr)}
    lsrc = fx.write_json(t / "lsrc.json", sm_l)
    sub_p = fx.write_json(t / "subs.json", sd_d := fx.default_substitutions_dict())
    s999_j = fx.j(sd_d).replace('"2":', '"999":{"CHS":"测试名","EN":"Test Name"},"2":')
    subs999 = cfg_loader.load_substitutions(fx.write_json(t / "s999.json", _DEC(s999_j)))
    exp_p = {(lc, "BetaEdit"): "modified" for lc in types.LOCALES}
    exp_g = exp_p | {(lc, "BetaAdded"): "added" for lc in types.LOCALES}
    bp1, bp3 = {"7.3.50": b50, "7.3.51": b51}, {"7.3.50": b50, "7.3.51": b51r}
    bp2, br1, br2 = bp1 | {"7.3.52": b52}, {"7.3.50": br50}, {"7.3.50": br50, "7.3.52": br52}
    r_c = {"kind": "git", "channel": "REL", "commits": {"7.3": mgr(rr, [("7.3", f72)])[0]}}
    bk_, rk_ = {"kind": "git", "channel": "BETA"}, ("CHS", "Readable", "BetaStay")
    lag_c = (
        ("rlag", bp1, br1, subs, "7.3.50", [True, False], 1 << 1, {}),
        ("rgap", bp2, br2, subs, "7.3.52", [True, False, True], (1 << 1) | (1 << 3), exp_g),
        ("rpw", bp3, br1, subs999, "7.3.51", [True, True], None, exp_p),
    )
    for nm_, bp, brc, sub_, ev, ehr, esp_, ecl in lag_c:
        reg_d = {"rel-current": r_c, "beta-primary": bk_ | {"commits": bp}}
        rg = fx.write_json(t / f"{nm_}.json", reg_d | {"beta-readable": bk_ | {"commits": brc}})
        if nm_ == "rpw":
            with timeline.load_timeline(lsrc, registry_path=rg) as tl:
                lb = tl.latest_beta
                assert lb is not None and not lb.readable_is_supplementary
                assert lb.readable_version.label == "7.3.51"
                srep = checks.check_active_substitutions(tl, substitutions_path=sub_p)
                assert not srep.ok and [i.id for i in srep.unmapped_realnames] == ["999"]
        for res in _sp(lsrc, rg, v73, sub_):
            vb, trs = {v.label: v for v in res.versions}, res.text_records
            assert res.effective_latest_beta["Readable"] == ev_(ev)
            assert [vb[k].has_readable for k in bp] == ehr and _bcl_m(res, "Readable") == ecl
            if esp_ is not None:
                st = next(r for r in trs if (r.locale, r.text_source, r.text_key) == rk_)
                assert st.in_latest_beta and st.version_mask == esp_
    xr, c2, e2 = "SharedItem:1|Reverted:2", "2=稳态文案", "2=Stable text"
    xb, c3, e3 = "SharedItem:1,3|Reverted:2|BetaEarlyAdded:3", "3=测服早增", "3=Beta early add"
    m72 = _ms(f"1=七二文案|{c2}", f"1=Rel 7.2 text|{e2}", xr)
    m50 = _ms(f"1=测服一版|2=临时改动|{c3}", f"1=Beta v1 text|2=Temp beta edit|{e3}", xb, True)
    c51, e51 = f"1=测服二版|{c2}|{c3}|4=测服晚增", f"1=Beta v2 text|{e2}|{e3}|4=Beta late add"
    sb0 = "BetaBookStay:早增测试书:Early Beta Book:早增书正文:Early book body|"
    mb50 = _srd(f"{sb0}BetaBookMod:修订测试书:Edited Beta Book:测试书初版:Beta book draft")
    sb1 = "BetaBookMod:修订测试书:Edited Beta Book:测试书修订:Beta book revised|"
    mb51 = mb50 | _srd(f"{sb1}BetaBookNew:新增测试书:New Beta Book:测试书新增:Beta book added")
    rl_ = [("7.2", m72), ("7.3", _ms(f"1=正式文案|{c2}", f"1=Rel 7.3 text|{e2}", xr))]
    bt_ = [("7.3.50", m50), ("7.3.51", _ms(c51, e51, f"{xb}|BetaLateAdded:4", True))]
    msp, mrp = mmt(t / "mb", rel=rl_, beta=bt_, beta_readable=[("7.3.50", mb50), ("7.3.51", mb51)])
    mser, mpar = _sp(msp, mrp, v73, subs)
    assert _ENC(mpar) == _ENC(mser)
    tp_ = (("200001", "modified"), ("200002", "modified"), ("200004", "added"))
    v7, rp_b = ("7.3", "7.3.51"), (("BetaBookMod", "modified"), ("BetaBookNew", "added"))
    assert _bcl_m(mpar, "TextMap") == {(lc, k): m for k, m in tp_ for lc in types.LOCALES}
    assert _bcl_m(mpar, "Readable") == {(lc, k): m for k, m in rp_b for lc in types.LOCALES}
    sh, rv, ea, lt = map(_ex, ("SharedItem", "Reverted", "BetaEarlyAdded", "BetaLateAdded"))
    bxk = {(d.locale, d.filename): d.change_kind for d in mpar.excel_diffs if d.channel == "BETA"}
    for loc in types.LOCALES:
        assert bxk[(loc, ea)] == bxk[(loc, lt)] == "added" and bxk[(loc, sh)] == "modified"
        assert (loc, rv) not in bxk
        assert all(bxk[(loc, _ex(f"BatchBeta{i}"))] == "added" for i in range(8))
    bbf(mpar, mout := t / "mb_b")
    with q.BundleSearcher(mout, manifest_sha256=None) as s:
        ex_s, gf = s.excel, partial(s.excel.get_diff, channel="BETA")
        _has(s.manifest, latest_rel="7.3", previous_rel="7.2", latest_beta="7.3.51")
        assert s.manifest.previous_beta_base == "7.3.50"
        cs_l = (("CHS", "正式文案", "测服二版"), ("EN", "Rel 7.3 text", "Beta v2 text"))
        for loc, o_, n_ in cs_l:
            bc_, sd_ = ex_s.changelog(channel="BETA", locale=loc), gf(sh, locale=loc)
            assert (bc_.from_version, bc_.to_version) == (sd_.from_version, sd_.to_version) == v7
            bf = {e.filename: e.change_kind for e in bc_.entries}
            assert bf[ea] == bf[lt] == "added" and bf[sh] == "modified" and rv not in bf
            sr_ = [(r.change_kind, r.record_id) for r in sd_.records]
            assert sr_ == [("modified", "1"), ("added", "2")]
            f0_ = sd_.records[0].fields[0]
            assert isinstance(f0_, el.ModifiedExcelField) and f0_.diff == cdb(o_, n_, locale=loc)
        ed_, bfs = gf(ea), {f.filename: f.diff for f in ex_s.list_files(channel="BETA").files}
        assert (ed_.from_version, ed_.to_version) == v7 and ed_.counts.change_kind == "added"
        ed_f, edet = bfs[ea], ex_s.get_file(ea, channel="BETA").diff
        assert bfs[rv] is None and all(d and d.change_kind == "added" for d in (ed_f, edet))
        bh_ = _srch(s, channel="BETA", changelog="all").hits
        tmap = {(h.text_source, k.text_key): h.change for h in bh_ for k in h.keys}
        assert set(tmap) == {("TextMap", k) for k, _ in tp_} | {("Readable", k) for k, _ in rp_b}
        for k_, o_, n_ in (("200001", "测服一版", "测服二版"), ("200002", "临时改动", "稳态文案")):
            chg = tmap[("TextMap", k_)]
            assert isinstance(chg, mc_) and chg.diff == cdb(o_, n_, locale="CHS")
    rvers = [*(f"5.{i}" for i in range(9)), "6.0", "6.1", "6.2"]
    en_s = "ManualTextMapConfigData LocalizationExcelConfigData DocumentExcelConfigData"
    exl = {f"ExcelBinOutput/{n}.json": b"[]" for n in (*en_s.split(), "WeaponExcelConfigData")}
    exl[_ex("SharedStatic", 1)] = je([{"id": 1, th: 1001}])
    exl[_ex("SharedDeltaHit", 1)] = je([{"id": 1, th: 1001}, {"id": 2, th: 2002}])
    bc_in = [_wf(i, v, True) for i, v in enumerate(("6.2.50", "6.2.51"))]
    wsp, wrp = mmt(t / "wide", rel=[_wf(i, v) for i, v in enumerate(rvers)], beta=bc_in)
    rcm = _DEC(wrp.read_bytes(), type=dict[str, dict[str, object]])["rel-current"]["commits"]
    assert isinstance(rcm, dict)
    rshas, bts = [str(s) for s in rcm.values()], git_reader.batch_tree_object_sizes
    ts = bts(t / "wide/rel", rshas, "TextMap")
    assert len(ts) == len(rvers) and all(x > 0 for x in ts) and ts[8] > ts[7]
    assert bts(t / "wide/rel", rshas[:2], "NoSuchTree") == [0, 0]
    ws1, ws10 = _sp(wsp, wrp, ("6.2", "6.2.5x"), subs, 10)
    assert _ENC(ws10) == _ENC(ws1)
    ex_masks = excel.collect_excel_version_masks(
        [
            (0, _xmr({"Alpha": [], "OnlyEarly": []})),
            (1, _xmr({"Alpha": []})),
            (2, _xmr({"Alpha": [], "OnlyEarly": [], "BetaNew": []})),
        ]
    )
    assert ex_masks == {
        _ex("Alpha"): 0b111,
        _ex("OnlyEarly"): 0b101,
        _ex("BetaNew"): 0b100,
    }
