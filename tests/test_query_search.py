from __future__ import annotations

import itertools
import shutil
import sqlite3
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Self, cast

import msgspec
import pytest

from homodgcat import query as qm
from homodgcat.bundle import models as bm
from homodgcat.bundle.manifest import compute_file_sha256, read_sqlite_stats
from homodgcat.core import excel_localize as xl_loc
from homodgcat.core.diff import compute_diff_blocks, encode_diff_json
from homodgcat.core.ruby import encode_ruby_annotations
from homodgcat.core.types import TEXT_SOURCE_RANK
from homodgcat.core.version import encode_version
from homodgcat.dialogue import models as dm
from homodgcat.query import BundleSearcher, Channel, Locale, QueryLimits, SearchRequest

from . import _dlg_fixtures as dfx
from . import _fixtures as fx
from . import _sql_fixtures as sfx
from ._fixtures import V71, V72, V7250, cl, dt, tr, xref

_EA = qm.ExcelLineAnnotation
_REQ = SearchRequest
ar, qb = fx.assert_raises, fx.quick_bundle
_VMAP = {"7.0": encode_version("7.0"), "7.1": V71, "7.2": V72, "7.2.50": V7250}
_XL, _LG = "CustomItemExcelConfigData", "LargeExcelConfigData"
_CH_ID, _MQ, _ACT = fx.CHAPTER_ID, fx.MQ_AQ_START, fx.ACTIVITY_ID
_MQ_CID, _DEF_LIM = f"quest:{_MQ}", QueryLimits()
_LIMIT_FIELDS = tuple(f.name for f in msgspec.structs.fields(QueryLimits))
_EXACT_PROBE, _EXACT_256 = "exact_match_probe", "风" * qm.MAX_SEARCH_QUERY_CHARS
_REP, _DIFF, _ER = msgspec.structs.replace, compute_diff_blocks, encode_ruby_annotations
_ve = partial(ar, ValueError, match=None)
_SR_S = """ch:channel sc:scope as_of:as_of_version cl:changelog srcs:text_sources
fsk:first_seen_kind fmin:first_seen_min fmax:first_seen_max lmin:last_seen_min lmax:last_seen_max
rk:ref_kinds xl:excel_filename spk:speaker_name rid:talk_role_id cid:collection_id
chap:chapter_id act:activity_id sec:secondary_locale lim:limit off:offset klim:key_limit
ck:change_kind old:old_doc_id loc:locale"""
_SR_K = {a: b for p in _SR_S.split() for a, b in (p.split(":"),)}

type _L = Locale
type _C = Channel
type _S = qm.TextSource
type _OL = Locale | None
type _OS = qm.TextSource | None
type _OI = int | None
type _OT = str | None
type _Q = qm.TextQuery | None
type _SR = qm.SearchResponse
type _H = qm.KeyHistoryResponse
type _DS = str | tuple[str, Sequence[str | tuple[int, str]]]
type _SDS = Sequence[_DS]


def _rows(spec: str) -> list[list[str]]:
    return [p.split("\t") for ln in spec.strip("\n").splitlines() for p in ln.split("||")]


def _mc[T](cls: type[T], keys: str, vals: Sequence[object]) -> T:
    return msgspec.convert(fx.row(keys, vals), cls)


def _kws(spec: str) -> list[dict[str, object]]:
    def pv(k: str, v: str) -> object:
        if v == "~" or v.startswith("["):
            return None if v == "~" else v[1:-1].split(";")
        return int(v) if k not in {"rid", "record_id"} and v.lstrip("-").isdigit() else v

    rs = [r.split(",") for r in spec.split("|")]
    return [{k: pv(k, v) for p in r for k, v in (p.split("=", 1),)} for r in rs]


def _docs(*parts: str, esc: bool = False) -> list[_DS]:
    out: list[_DS] = []
    raws = [x for p in parts for ln in p.strip("\n").splitlines() for x in ln.split("|")]
    for it in (r.replace("\\n", "\n").replace("\\t", "\t") for r in raws) if esc else raws:
        txt, sep, rbs = it.removeprefix("^").partition("@")
        rs = [r.partition(":") for r in rbs.split(";")]
        out.append((txt, [(int(o), t) if s else o for o, s, t in rs]) if sep else txt)
        if it.startswith("^"):
            out.append(rbs)
    return out


def _rb(specs: Sequence[str | tuple[int, str]], loc: _L) -> list[qm.RubyAnnotation]:
    k: qm.RubyKind = "S" if loc == "CHS" else "D"
    ps = [(0, s) if isinstance(s, str) else s for s in specs]
    return [qm.RubyAnnotation(offset=o, text=t, kind=k) for o, t in ps]


def _vk(obj: object, spec: str, *a: object, exc: type[Exception] = ValueError) -> None:
    for it in [f":{spec.replace('|', '/')}"] if callable(obj) else spec.split("|"):
        m, _, kws = it.partition(":")
        fn: Callable[..., object] = obj if callable(obj) else getattr(obj, m)
        for kw in _kws(kws.replace("/", "|")) if kws else [{}]:
            ar(exc, fn, *a, match=None, **kw)


def _ck(obj: object, *no: str, **kw: object) -> bool:
    assert {k: getattr(obj, k) for k in kw} == kw
    return all(not hasattr(obj, n) for s in no for n in s.split())


def _pl(xs: Sequence[object], attr: str) -> list[object]:
    return [getattr(x, attr) for x in xs]


def _and(*cs: str | qm.ExactExpr, excl: Sequence[str | qm.ExactExpr] = ()) -> qm.ExactAnd:
    a, b = ([qm.ExactTerm(text=x) if isinstance(x, str) else x for x in xs] for xs in (cs, excl))
    return qm.ExactAnd(clauses=a, exclude=b)


def _or(*cs: str | qm.ExactExpr) -> qm.ExactOr:
    return qm.ExactOr(clauses=[qm.ExactTerm(text=c) if isinstance(c, str) else c for c in cs])


def _ex(e: str | qm.ExactExpr, *, cs: bool = False) -> qm.ExactQuery:
    return qm.ExactQuery(expr=qm.ExactTerm(text=e) if isinstance(e, str) else e, case_sensitive=cs)


def _fz(text: str, op: qm.QueryOperator = "and") -> qm.FuzzyQuery:
    return qm.FuzzyQuery(text=text, operator=op)


def _desc(sc: Mapping[int, float], *ids: int) -> bool:
    return all(sc[a] > sc[b] for a, b in itertools.pairwise(ids))


def _rng(sc: Mapping[int, float], *cs: tuple[int, float, float]) -> bool:
    return all(lo <= sc[i] < hi for i, lo, hi in cs)


def _hl(h: qm.SearchHit | str, sp: Sequence[qm.HighlightSpan] = ()) -> list[str]:
    t, xs = (h, sp) if isinstance(h, str) else (h.text, h.text_highlights)
    return [t[s.start : s.end] for s in xs]


def _rhl(h: qm.SearchHit) -> list[tuple[int, list[str]]]:
    return [(r.ruby_index, _hl(h.rubies[r.ruby_index].text, r.spans)) for r in h.ruby_highlights]


def _tks(keys: Sequence[qm.HydratedKey]) -> list[str]:
    return [k.text_key for k in keys]


def _xlw(r: qm.ExcelFileResponse) -> tuple[bool, int, int]:
    return (r.is_windowed, r.start_line, r.end_line)


@dataclass(frozen=True)
class _W:
    s: BundleSearcher
    xl: _OT = None
    base: int = 0

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.s.close()

    def q(self, query: _Q = None, lc: _L = "CHS", /, **kw: object) -> _SR:
        k = ({"xl": self.xl, "lim": 100} | kw) if self.xl else dict(kw)
        if "hist" in k:
            k["scope"] = "all" if k.pop("hist") else "latest"
        m = {_SR_K.get(a, a): b for a, b in k.items()}
        return self.s.text.search(_REP(_REQ(query=query, locale=lc), **m))

    def h0(self, query: _Q = None, lc: _L = "CHS", /, **kw: object) -> qm.SearchHit:
        return self.q(query, lc, **kw).hits[0]

    def dk(self, did: int, /, **kw: object) -> qm.DocKeysResponse:
        k = dict(kw)
        if "hist" in k:
            k["scope"] = "all" if k.pop("hist") else "latest"
        m = {_SR_K.get(a, a): v for a, v in k.items()}
        return self.s.text.doc_keys(_REP(qm.DocKeysRequest(doc_id=did), **m))

    def lk(
        self,
        k: str,
        lc: _L = "CHS",
        sc: _OS = None,
        m: str = "R",
        sec: _OL = None,
        *,
        scope: qm.TextScope | None = None,
        as_of: _OT = None,
    ) -> _SR:
        ch = cast("_C", {"R": "REL", "H": "REL", "B": "BETA", "BH": "BETA"}.get(m, m))
        eff_scope: qm.TextScope = (
            scope if scope is not None else ("all" if m in ("H", "BH") else "latest")
        )
        return self.s.text.lookup_key(
            k,
            locale=lc,
            text_source=sc,
            channel=ch,
            scope=eff_scope,
            as_of_version=as_of,
            secondary_locale=sec,
        )

    def hi(self, k: str, lc: _L = "CHS", sc: _S = "TextMap", c: _C = "REL", sec: _OL = None) -> _H:
        return self.s.text.history(
            locale=lc, text_source=sc, text_key=k, channel=c, secondary_locale=sec
        )

    def tot(self, q: _Q = None, lc: _L = "CHS", /, **kw: object) -> int:
        return self.q(q, lc, **kw).total

    def ids(self, q: _Q = None, lc: _L = "CHS", /, **kw: object) -> list[int]:
        return [h.doc_id - self.base for h in self.q(q, lc, **kw).hits]

    def sc(self, q: _Q, lc: _L = "CHS", /, **kw: object) -> dict[int, float]:
        return {h.doc_id - self.base: h.score for h in self.q(q, lc, **kw).hits}

    def hs(self, q: _Q, lc: _L = "CHS", /, **kw: object) -> dict[int, qm.SearchHit]:
        return {h.doc_id - self.base: h for h in self.q(q, lc, **kw).hits}


def _open(path: Path | str, limits: QueryLimits = _DEF_LIM) -> _W:
    return _W(BundleSearcher(path, manifest_sha256=None, limits=limits))


def _tb(out: Path, chs: _SDS = (), en: _SDS = (), e0: int = 101) -> _W:
    dts, trs = list[bm.DistinctTextRow](), list[bm.TextRecordRow]()
    for lc, st, specs in (("CHS", 1, chs), ("EN", e0, en)):
        for did, x in enumerate(specs, st):
            tx, rbs = (x, ()) if isinstance(x, str) else x
            dts.append(dt(did, tx, lc, ruby_json=_ER(_rb(rbs, lc)) if rbs else ""))
            trs.append(tr(did, str(did), lc))
    return _open(qb(out, ("7.2",), dts, trs))


def _qb(out: Path, vs: Sequence[fx.VersionSpec], *tbl: str, **kw: object) -> Path:
    def pf(fl: str) -> tuple[_L, _S, str, bool, bool, _OT]:
        f = set(fl.split(",")) if fl else set()
        lc: _L = "EN" if "E" in f else "CHS"
        sc: _S = "Readable" if "R" in f else ("Subtitle" if "S" in f else "TextMap")
        vl = "7.0" if "7.0" in f else "7.1" if f & {"7.1", "h"} else "7.2.50" if "B" in f else "7.2"
        sa = "7.2-7.2.50" if "ba" in f else ("7.2.50" if "B" in f else None)
        return lc, sc, vl, not (f & {"h", "B"}), bool(f & {"b", "ba", "B"}), sa

    dt_s, tr_s, cl_s, xr_s = (*tbl, "", "", "", "")[:4]
    do, xo = list[bm.DistinctTextRow](), list[bm.ExcelRefRow]()
    to = list(cast("Sequence[bm.TextRecordRow]", kw.pop("trs", ())))
    co = list(cast("Sequence[bm.ChangelogEntryRow]", kw.pop("cls", ())))
    for d, t, fl, rj in [(*r, "", "")[:4] for r in _rows(dt_s)]:
        lc, sc, vl, rel, bt, _ = pf(fl)
        t_, dkw = t.replace("\\n", "\n"), {"rel": rel, "beta": bt, "ruby_json": rj}
        do.append(dt(int(d), t_, lc, sc, _VMAP[vl], **dkw))
    for d, k, fl, sp, sa in [(*r, "", "", "")[:5] for r in _rows(tr_s)]:
        lc, sc, vl, rel, bt, dsa = pf(fl)
        spv = sp or ("" if bt and not rel else vl)
        to.append(tr(int(d), k, lc, sc, _VMAP[vl], spans=spv, sa=sa or dsa, rel=rel, beta=bt))
    for k, ni, oi, fl in [(*r, "", "")[:4] for r in _rows(cl_s)]:
        lc, sc, _, _, bt, _ = pf(fl)
        ch_: _C = "BETA" if bt else "REL"
        co.append(cl(k, int(ni), int(oi) if oi else None, ch=ch_, loc=lc, src=sc))
    for k, fn, bt, ln, cn in [(*r, "", "", "")[:5] for r in _rows(xr_s)]:
        xo.append(xref(k, fn, beta=bt == "1", line=int(ln or 0), cnt=int(cn or 0)))
    dlg = cast("fx.DlgIn", kw.pop("dlg", None))
    return qb(out, vs, do, to, xrefs=xo or None, cl=co or None, dlg=dlg, **kw)


@pytest.fixture(scope="module")
def _rb_s(compiled_bundle_rel_beta: tuple[Path, bm.Manifest]) -> Generator[_W]:
    with _open(compiled_bundle_rel_beta[0]) as w:
        yield w


_SL_FUZZY = """
sym_ladder\tC\t^无关记录甲@愿望 就是|^无关记录乙@愿望 就是星辰|^无关记录丙@听说愿望 就是如此
sym_ladder\tC\t无关记录丁@0:愿望与梦;2:就是未来|关于愿望与梦就是未来|^无关记录戊@愿之望 就之是
sym_ladder\tC\t愿望 就是@愿望 就是|星光闪烁|无关单字@星河万里|天边有星光
punct_only\tC\t派蒙 ！|派蒙你好|听说派蒙在这里|风神|封神
sym_ladder\tE\t^unrelated alpha@glide shine|^unrelated beta@glide shine bright
sym_ladder\tE\t^unrelated gamma@the glide shine fades|unrelated delta@0:before glide;10:bright shine
sym_ladder\tE\tbefore glide with bright shine|^unrelated epsilon@gliding shining
sym_ladder\tE\tglide shine@glide shine|z|unrelated single@zephyr|zephyr wind
punct_only\tE\talpha - beta|alpha beta|alpha and then beta|Paimon is here|Paimon!"""
_SL_EXACT = f"""
exact_hash\tC\t派蒙|派蒙！|派蒙…派蒙！|派蒙 派蒙|「派蒙」|{_EXACT_256}|{_EXACT_256}风风风风风
exact_hash\tE\tunrelated host@{_EXACT_PROBE}|{_EXACT_PROBE}|{_EXACT_PROBE} trailing words
exact_punct\tC\t派蒙！|派蒙|「派蒙」说：……好吧|好吧……|第一行\\n第二行\\t制表||fuzzy_hl\tC\t派蒙 ！
exact_punct\tE\tThe Archon War... 100% real!|ArchonWar 100|What? Really?|Whats up
exact_punct\tE\ta*b and foo+bar [tag] (paren)|axb and foobar tag paren|in the box|the box|other box
exact_punct\tE\tMax HP +10|HP +10|throughput||hl_dnf\tE\tA B C|A C|alpha base@beta ruby|A C@B
single_char\tE\txyz@A|A|a|Anemo|anemo|bar|?|?what|what?||case_sens\tC\t测试HP文本
single_char\tC\t无关甲@风|风|无关乙@风神|风起之地|无关丙@微风|山谷微风|「|「派蒙」|说「好」
case_sens\tE\tMax HP bonus|throughput rate|low hp warning|The Wind rises|the wind rises
case_sens\tE\tVenti|venti|Windrise breeze|winter wind breeze|North Wind breeze
bool_ast\tE\talpha gamma|beta gamma|alpha gamma delta|beta delta|alpha beta|alpha gamma
bool_ast\tE\talpha beta gamma|alpha|alpha beta delta|gamma only|gamma delta|alpha beta@omega
bool_ast\tE\tomega|omega short|omega very much longer trailing sentence for fieldnorm tiebreak
bool_ast\tE\tunrelated@omega prefix|unrelated@mid omega ruby|middle omega base
fuzzy_quoted\tC\t「派蒙」来到璃月港|派蒙来到璃月港|「派蒙」听闻黎月传说|璃月港风声|「派蒙」在稻妻
fuzzy_quoted\tE\tDuring the Archon War, Celestia watched||fuzzy_hl\tE\thello world!@note!
fuzzy_quoted\tE\tDuring the Archons warring, Celestia watched|Archon War chronicle
fuzzy_quoted\tE\tCelestia observed the archon war|Please don't leave Mondstadt
fuzzy_quoted\tE\tDo not leave Mondstadt||sentinel\tE\tPaimon Wind\\nline\\ttab@0:Star;7:Song
sentinel\tC\t派蒙 风神\\n测试\\t文本@0:星河;3:咏叹||hl_fallbacks\tC\t风起之地风神|风之神殿|PS5风神
hl_fallbacks\tE\t<i>Lumine</i>|Welcome to Mondstadt!|Chicome Acatl
hl_exact_unicode\tE\tMax HP and hp Boost@0:HP Boost;5:hp boost|\u0130 foo bar|\u0130 foo i\u0307"""


@pytest.fixture(scope="module")
def _sl_b(tmp_path_factory: pytest.TempPathFactory) -> Generator[dict[str, _W]]:
    def mk_dir(out_dir: Path, raw: str) -> Path:
        corp: dict[str, tuple[list[str], list[str]]] = {}
        for nm, sd, tx in _rows(raw):
            corp.setdefault(nm, ([], []))[sd != "C"].append(tx)
        dts, trs, xrs = list[bm.DistinctTextRow](), list[bm.TextRecordRow](), list[bm.ExcelRefRow]()
        for idx, (nm, (cp, ep)) in enumerate(corp.items(), 1):
            base, xl, e0 = idx * 1_000, f"Slice_{nm}", 1 if nm == "bool_ast" else 101
            for lc, st, p in (("CHS", base + 1, cp), ("EN", base + e0, ep)):
                for did, x in enumerate(_docs(*p, esc=True) if p else (), st):
                    tx, rbs = (x, ()) if isinstance(x, str) else x
                    dts.append(dt(did, tx, lc, ruby_json=_ER(_rb(rbs, lc)) if rbs else ""))
                    trs.append(tr(did, f"{nm}_{lc}_{did}", lc))
                    xrs.append(xref(f"{nm}_{lc}_{did}", xl))
        return qb(out_dir, ("7.2",), dts, trs, xrefs=xrs)

    with ExitStack() as stack:
        views: dict[str, _W] = {}
        for bname, raw in (("sliced_fuzzy_bundle", _SL_FUZZY), ("sliced_exact_bundle", _SL_EXACT)):
            names = list(dict.fromkeys(r[0] for r in _rows(raw)))
            out = fx.shared_fixture_dir(tmp_path_factory, bname, lambda d, r=raw: mk_dir(d, r))
            w = stack.enter_context(_open(out))
            views |= {nm: _W(w.s, f"Slice_{nm}", i * 1_000) for i, nm in enumerate(names, 1)}
        yield views


def test_ranking_channels_filters_and_rel_only(
    _rb_s: _W, compiled_bundle_rel_only: tuple[Path, bm.Manifest], tmp_path: Path
) -> None:
    chs = _docs("""风神 降临在远方的山谷|古老的吟游诗篇@风神|听说蒙德风神 降临此处|远方的风神与微风
古老的封神传说|星辰与歌谣@0:星河;3:咏叹|风神降临蒙德|蒙德的风神与降临传说|水畔独白@河中浅咏""")
    en = _docs("""breeze whispers across the valley|ancient ballad of wind@breeze
the gentle breeze whispers softly|walking through the breeze at dawn
a light breezing day in Mondstadt|celestial hymn@0:star;10:song""")
    with _tb(tmp_path / "ranking", chs, en) as w:
        assert _ck(w.s, "connection text_repo dialogue_repo excel_repo autocomplete")
        cs, ms, es = w.sc(_fz("风神")), w.sc(_fz("风神 降临")), w.sc(_fz("breeze"), "EN")
        assert _desc(cs, 2, 1, 4, 5) and _desc(ms, 1, 3, 8) and _desc(es, 102, 101, 104, 105)
        assert w.ids(_fz("breeze whispers"), "EN") == [101, 103]
        assert w.ids(_fz("Mondstat"), "EN") == [105] and w.tot(_ex("Mondstat"), "EN") == 0
        assert [w.tot(_ex(q)) for q in ("星河", "咏叹", "河咏")] == [1, 1, 0]
        rv, en_sp = w.sc(_fz("河咏")), w.q(_fz("star song"), "EN")
        assert rv[9] > rv[6] and w.tot(_ex(_and("star", "song")), "EN") == 1
        assert not any(w.tot(q, "EN") for q in (_ex("starsong"), _fz("starsong"), _ex("star song")))
        assert en_sp.total == 1 and en_sp.hits[0].score < 2_500.0
    w = _rb_s
    assert w.tot(_ex("封神")) == 0 and w.tot(_fz("风")) >= 1 and w.tot(_ex("风")) >= 1
    assert any(h.keys[0].text_key == str(fx.TM_STABLE_RUBY) for h in w.q(_fz("封神")).hits)
    assert w.tot(_ex("Mondstat"), "EN") == 0 and w.tot(_fz("Mondstat"), "EN") > 0
    assert w.tot(_ex(_and("温迪", "蒲公英酒"))) == 0 and w.tot(_ex(_or("温迪", "蒲公英酒"))) == 2
    assert w.tot(_fz("温迪 蒲公英酒", "and")) == 0 and w.tot(_fz("温迪 蒲公英酒", "or")) >= 2
    ch_r = """REL\t0\t新版蒙德诗歌||BETA\t0\t测试版修订蒙德诗歌||REL\t1\t旧版蒙德诗歌|新版蒙德诗歌
BETA\t1\t旧版蒙德诗歌|新版蒙德诗歌|测试版初稿蒙德诗歌|测试版修订蒙德诗歌"""
    for ch, h, ex_s in _rows(ch_r):
        got = sorted(x.text for x in w.q(_ex("蒙德诗歌"), ch=cast("_C", ch), hist=h == "1").hits)
        assert got == sorted(ex_s.split("|"))
    sc_r = """三测旧书正文\tREL\t0\t0||三测旧书正文\tREL\t1\t1
测试服独占秘闻\tREL\t1\t0||测试服独占秘闻\tBETA\t0\t1"""
    for tm, ch, h, tot in _rows(sc_r):
        assert w.tot(_ex(tm), ch=cast("_C", ch), hist=h == "1") == int(tot)
    sub = w.q(_fz("Windrise"), "EN", srcs=["Subtitle"])
    assert sub.total == 1 and sub.hits[0].text_source == "Subtitle"
    for tm, v, k in (("风花之歌", "7.2", fx.TM_ADDED_REL), ("温迪", "0.9", fx.TM_STABLE_RUBY)):
        r = w.q(_ex(tm), fsk="value", fmin=v, fmax=v)
        assert r.total == 1 and r.hits[0].keys[0].text_key == str(k)
    by_role = w.q(_fz("蒙德城"), rid=str(fx.NPC_AMBER))
    assert any(k.text_key == str(fx.TM_DL_AQ_1) for h in by_role.hits for k in h.keys)
    assert w.tot(_fz("蒲公英酒"), cid=f"anecdote:{fx.ANECDOTE_NEW_ID}") == 1
    assert w.tot(_fz("古老铭文"), cid=f"quest:{fx.MQ_WQ_SOLO}") == 1
    assert w.tot(_fz("蒙德城"), chap=_CH_ID) >= 1 and w.tot(_ex("风花节"), act=_ACT) == 1
    by_xl, res = w.q(_ex("新版蒙德诗歌"), xl=f"{_XL}.json"), w.q(_ex("温迪"), sec="EN")
    xl_k = w.dk(by_xl.hits[0].doc_id, xl=_XL)
    assert by_xl.total == 1 and w.tot(xl=_XL, rk=["excel"]) >= 1 and xl_k.total >= 1
    assert w.tot(_ex("测试版修订蒙德诗歌"), ch="BETA", xl=_XL) == 1
    assert all(any(r.filename == _XL for r in k.excel_refs) for k in by_xl.hits[0].keys + xl_k.keys)
    k0, sec = res.hits[0].keys[0], res.hits[0].keys[0].secondary
    assert (res.total, res.secondary_locale, k0.text_key) == (1, "EN", str(fx.TM_STABLE_RUBY))
    assert sec is not None and "Venti" in sec.text and sec.rubies[0].text == "DAnemo"
    assert _ck(
        sec,
        version_spans="0.9-7.2",
        span_ranges=[qm.VersionSpanRange(start_seq=0, end_seq=2)],
        pair_first_seen="0.9",
        change=None,
    )
    with _open(compiled_bundle_rel_only[0]) as rw:
        rel_r, sr_k = rw.q(_ex("蒙德诗歌"), ch="REL"), str(fx.TM_STABLE_RUBY)
        assert _pl(rel_r.hits, "text") == ["新版蒙德诗歌"]
        _ve(rw.q, _ex("蒙德诗歌"), ch="BETA")
        _ve(rw.dk, rel_r.hits[0].doc_id, ch="BETA")
        _vk(rw, "hi:c=BETA|lk:m=B", sr_k)
        _vk(rw.s.excel, "list_files:channel=BETA|changelog:channel=BETA")
        _vk(rw.s.excel, "get_file:channel=BETA|get_diff:channel=BETA", _XL)
        _ve(rw.s.excel.autocomplete_files, "Custom", channel="BETA")
    xl_k, dl_k = str(fx.TM_SHARED_EXCEL), str(fx.TM_SHARED_DIALOGUE)
    shared, br = {xl_k, dl_k}, partial(w.q, None, lim=100)

    def ev(hs: Sequence[qm.SearchHit]) -> list[int]:
        return [encode_version(h.value_first_seen) for h in hs]

    for loc, query, amber in (("CHS", "星海共鸣", "安柏"), ("EN", "Starlight Resonance", "Amber")):
        q, unf = _ex(query), w.q(_ex(query), loc)
        h0 = unf.hits[0]
        assert (unf.total, h0.total_key_count, set(_tks(h0.keys))) == (1, 2, shared)
        for kw, exp in _rows(f"spk={amber}\t{dl_k}||rk=[excel]\t{xl_k}||rk=[dialogue]\t{dl_k}"):
            r = w.q(q, loc, **_kws(kw)[0])
            assert r.total == 1 and _tks(r.hits[0].keys) == [exp]
        both, nrk = w.q(q, loc, rk=["excel", "dialogue"]), w.q(q, loc, rk=["none"])
        bsh = w.q(q, loc, ch="BETA")
        assert both.total == 1 and set(_tks(both.hits[0].keys)) == shared
        assert (nrk.total, nrk.hits) == (0, []) and bsh.total == 1
        assert all(k.dialogue_refs == [] for k in bsh.hits[0].keys)
        bk = f"spk={amber},rk=[dialogue;none]|ch=BETA,rk=[dialogue]|ch=BETA,spk={amber}"
        _vk(w.q, bk, q, loc)
        _ve(w.dk, h0.doc_id, ch="BETA", rk=["dialogue"])
    q, score = _ex("星海共鸣"), w.h0(_ex("星海共鸣")).score
    z_f = f"""srcs=[TextMap]|rk=[dialogue]|rk=[excel]|spk=安柏|rid={fx.NPC_AMBER}|
fsk=value,fmin=0.9,fmax=7.2|fsk=pair,fmin=0.9,fmax=7.2|xl={_XL}""".replace("\n", "")
    assert all((r := w.q(q, **kw)).total == 1 and r.hits[0].score == score for kw in _kws(z_f))
    _ve(w.q, sort="relevance")
    unf, oldest = br(), br(sort="oldest")
    assert (unf.query, unf.sort) == (None, "newest") and unf.total == len(unf.hits) > 5
    assert all(h.score == 0.0 and h.change is None for h in unf.hits)
    nc, oc = ev(unf.hits), ev(oldest.hits)
    v72 = [TEXT_SOURCE_RANK[h.text_source] for h in unf.hits if h.value_first_seen == "7.2"]
    assert nc == sorted(nc, reverse=True) and oc == sorted(oc) and v72 == sorted(v72)
    assert (oldest.total, oldest.sort) == (unf.total, "oldest")
    la, ld = ([len(h.text) for h in br("EN", sort=s).hits] for s in ("length_asc", "length_desc"))
    assert la == sorted(la) and ld == sorted(ld, reverse=True)
    ea, ca = br("EN", sort="alpha_asc").hits, br(sort="alpha_asc").hits
    assert _pl(ea, "doc_id") == _pl(br("EN", sort="alpha_desc").hits, "doc_id")[::-1]
    assert _pl(ca, "doc_id") == _pl(br(sort="alpha_desc").hits, "doc_id")[::-1]
    assert [h.text[:40].lower() for h in ea] == sorted(h.text[:40].lower() for h in ea)
    d, x = br(rk=["dialogue"]), br(rk=["excel"])
    assert d.total == len(d.hits) >= 1 and all(k.dialogue_refs for h in d.hits for k in h.keys)
    assert x.total == len(x.hits) >= 1 and all(k.excel_refs for h in x.hits for k in h.keys)
    rng, xl_v = br(fmin="7.1", fmax="7.2"), w.q(rk=["excel"], fmin="7.2", fmax="7.2")
    assert rng.total == len(rng.hits) >= 2 and all(V71 <= v <= V72 for v in ev(rng.hits))
    assert all(h.score == 0.0 and h.value_first_seen == "7.2" for h in xl_v.hits)
    spk, cnt = w.q(spk="安柏"), w.q(fmin="7.2", fmax="7.2", lim=0, srcs=["TextMap"])
    sv = ev(spk.hits)
    assert spk.total >= 5 and sv == sorted(sv, reverse=True) and xl_v.total == len(xl_v.hits) >= 1
    assert cnt.total >= 1 and cnt.hits == [] and w.tot(None, "EN", rid=str(fx.NPC_AMBER)) >= 4
    _ve(w.q, ch="BETA", spk="安柏")
    bv, bp = br(fsk="value", fmin="7.2", fmax="7.2"), br(fsk="pair", fmin="7.2", fmax="7.2")
    assert bv.total == len(bv.hits) and all(h.value_first_seen == "7.2" for h in bv.hits)
    assert bp.total == len(bp.hits) >= 1
    assert all(k.pair_first_seen == "7.2" for h in bp.hits for k in h.keys)
    p1, p2 = (w.q(fsk="pair", fmin="7.2", fmax="7.2", lim=2, off=o) for o in (0, 2))
    got = _pl(p1.hits + p2.hits, "doc_id")
    assert p1.total == p2.total == bp.total and got == _pl(bp.hits[: len(got)], "doc_id")


def test_ref_kind_subsets_phase_pagination_and_key_ordering(tmp_path: Path) -> None:
    def rem(ps: Sequence[tuple[str, int]]) -> dm.DialogueBuildResult:
        dl, n = dfx.dline, len(ps)
        ls = [dl(i + 1, 1, "reminder", i, 10 + i, k, d, None, 1) for i, (k, d) in enumerate(ps)]
        c = [dfx.coll("reminder", "reminder", "提示", "Reminder", sort_order=1, lines=n)]
        cv = [dfx.conv(1, "reminder/10", "reminder", source_kind="reminder", lines=n)]
        sp = [dfx.spk(1, "派蒙", "Paimon", lines=n)]
        return dfx.dlg_result(speakers=sp, collections=c, conversations=cv, dialogue_lines=ls)

    dt_s = "1\t共用文本\t7.1,b||2\t共用文本\tR,b||3\t重叠加载词条\tb"
    tr_s = """1\t1001\tba||1\t1002\tba||1\t1003\tba||1\t1004\th
2\tBookShared\tR,ba||3\t2001\tba||3\t2002"""
    xr_s = """1002\tItemExcelConfigData\t1||2001\tQuestExcelConfigData\t1
2002\tOrphanExcelConfigData"""
    cl_s, vs = "2001\t3||2001\t3\t\tB", ("7.1", ("7.2", True), ("7.2.50", True))
    dlg1 = rem((("1001", 1), ("2001", 3), ("2002", 3)))
    with _open(_qb(tmp_path / "rk", vs, dt_s, tr_s, cl_s, xr_s, dlg=dlg1)) as w:
        counts = read_sqlite_stats(w.s.bundle_dir / "data.sqlite")[1]
        qref = [qm.ExcelRef(filename="QuestExcelConfigData", first_line=0, match_count=1)]
        assert (counts.excel_files, counts.text_excel_refs) == (2, 2)
        assert _pl(w.s.excel.list_files().files, "filename") == ["ItemExcelConfigData"]
        bfn = _pl(w.s.excel.list_files(channel="BETA").files, "filename")
        assert bfn == ["ItemExcelConfigData", "QuestExcelConfigData"]
        rel_ov, bov = w.q(_ex("重叠加载词条")), w.q(_ex("重叠加载词条"), ch="BETA", rk=["excel"])
        rcl, bcl = w.q(ch="REL", cl="all"), w.q(ch="BETA", cl="all")
        assert rel_ov.total == 1 and set(_tks(rel_ov.hits[0].keys)) == {"2001", "2002"}
        assert all(k.dialogue_refs and not k.excel_refs for k in rel_ov.hits[0].keys)
        assert w.tot(_ex("重叠加载词条"), rk=["excel"]) == 0 and bov.total == 1
        assert _tks(bov.hits[0].keys) == ["2001"] and (rcl.total, bcl.total) == (1, 1)
        assert all(isinstance(r.hits[0].change, qm.AddedChange) for r in (rcl, bcl))
        assert rcl.hits[0].keys[0].dialogue_refs and not rcl.hits[0].keys[0].excel_refs
        assert all(_ck(r.hits[0].keys[0], excel_refs=qref, dialogue_refs=[]) for r in (bov, bcl))
        sub_r = """dialogue\t1001||excel\t1002||none\t1003||excel,none\t1002,1003
dialogue,excel\t1001,1002||dialogue,none\t1001,1003||dialogue,excel,none\t1001,1002,1003"""
        for rks, exps in _rows(sub_r):
            rk, exp = rks.split(","), exps.split(",")
            for hist in (False, True):
                sr, dk = w.q(_ex("共用文本"), hist=hist, rk=rk), w.dk(1, hist=hist, rk=rk)
                h0 = sr.hits[0]
                assert (sr.total, h0.doc_id, h0.total_key_count) == (1, 1, len(exp))
                assert _tks(h0.keys) == _tks(dk.keys) == exp
                assert (dk.doc_id, dk.total) == (1, len(exp))
                pr = w.q(fsk="pair", fmin="7.2", fmax="7.2", hist=hist, rk=rk)
                d1 = [h for h in pr.hits if h.doc_id == 1]
                assert len(d1) == 1 and _tks(d1[0].keys) == exp
        bn = w.q(_ex("共用文本"), ch="BETA", hist=True, rk=["none"])
        assert bn.total == 1 and _tks(bn.hits[0].keys) == ["1001", "1003"]
        assert all(k.dialogue_refs == [] for k in bn.hits[0].keys)
    dt2 = "1\t排序优先级词条\t7.0,b||2\t旧版词条\t7.0,h||3\t相位分页测试\t7.1,b"
    tr2 = """3\tk0_hist_only\th||3\tk1_rel_only||3\tk2_beta_only\tB
3\tk3_both\t7.1,b\t7.1-7.2\t7.1-7.2.50||1\th_old\t7.0,h||1\th_new\th
1\tn_old\t7.1,b\t7.1-7.2\t7.1-7.2.50||1\tx_old\t7.1,b\t7.1-7.2\t7.1-7.2.50
1\td_old\t7.1,b\t7.1-7.2\t7.1-7.2.50||1\tn_new\tba||1\tx_new_b\tba||1\tx_new_a\tba
1\td_new_b\tba||1\td_new_a\tba||2\tn_new\th||2\tx_old\th||2\td_old\th||2\td_new_a\th"""
    xr2 = "\n".join(f"{k}\tItemExcelConfigData\t1" for k in ("x_old", "x_new_b", "x_new_a"))
    cl2 = "n_new\t1\t2||x_old\t1\t2||d_old\t1\t2||d_new_a\t1\t2"
    vs2 = ("7.0", "7.1", ("7.2", True), ("7.2.50", True))
    er = ["d_new_a", "d_new_b", "d_old", "x_new_a", "x_new_b", "x_old", "n_new", "n_old"]
    eh, em = [*er, "h_new", "h_old"], ["d_new_a", "d_old", "x_old", "n_new"]
    eb = ["x_new_a", "x_new_b", "x_old", "d_new_a", "d_new_b", "n_new", "d_old", "n_old"]
    dlg2 = rem((("d_old", 1), ("d_new_b", 1), ("d_new_a", 1)))
    o2 = _qb(tmp_path / "ord", vs2, dt2, tr2, cl2, xr2, dlg=dlg2)
    with _open(o2, QueryLimits.unbounded()) as w:
        assert w.tot(_ex("相位分页测试"), fsk="value", fmin="7.2", fmax="7.2") == 0
        p = w.q(_ex("相位分页测试"), fsk="pair", fmin="7.2", fmax="7.2")
        assert p.total == 1 and _tks(p.hits[0].keys) == ["k1_rel_only"]
        pc_r = """BETA\tk3_both|k2_beta_only|k1_rel_only|k0_hist_only
REL\tk1_rel_only|k3_both|k0_hist_only"""
        for ch_s, ex_s in _rows(pc_r):
            ch, exp = cast("_C", ch_s), ex_s.split("|")
            full = w.dk(3, ch=ch, hist=True, lim=None)
            pg = [w.dk(3, ch=ch, hist=True, lim=1, off=i).keys[0].text_key for i in range(len(exp))]
            assert (full.total, _tks(full.keys), pg) == (len(exp), exp, exp)
        rh, ms = next(h for h in w.q(klim=5).hits if h.doc_id == 1), w.q(cl="modified", klim=2)
        assert _tks(rh.keys) == er[:5] and _tks(w.dk(1, lim=50, off=5).keys) == er[5:]
        assert _tks(w.dk(1, hist=True, lim=None).keys) == eh
        assert [w.dk(1, hist=True, lim=1, off=i).keys[0].text_key for i in range(len(eh))] == eh
        assert _tks(w.dk(1, ch="BETA", lim=None).keys) == eb
        assert len(ms.hits) == 1 and _tks(ms.hits[0].keys) == em[:2]
        assert _tks(w.dk(1, cl="modified", old=2, lim=None).keys) == em


def test_autocomplete_lifecycle_manifest_and_wire(_rb_s: _W, tmp_path: Path) -> None:
    d, ac_f = _rb_s.s.dialogue, _rb_s.s.excel.autocomplete_files
    ac_s, ac_c = d.autocomplete_speakers, d.autocomplete_collections
    acs_e = partial(ac_s, locale="EN")
    for fn in (acs_e, ac_c, ac_f):
        for q, lm in (("", 20), ("", 0), ("   ", 20), ("   ", 0), ("Amber", -1)):
            _ve(fn, q, limit=lm)
    for fn, q in ((acs_e, "Amber"), (ac_c, "风"), (ac_f, "Custom")):
        assert fn(q, limit=0) == [] and fn("<i></i>") == []
    assert _pl(acs_e("Outrider", limit=10), "name") == ["Outrider", "Mysterious Outrider"]
    assert ac_s("安柏", limit=10)[0].name == "安柏"
    assert _pl(acs_e(str(fx.NPC_AMBER)), "name") == ["Amber"]
    sm_r = f"anbai\tCHS||anbai\tEN||Amber\tCHS||安柏\tEN||{str(fx.NPC_AMBER)[:-1]}\tEN"
    assert all(ac_s(q, locale=cast("_L", lc), limit=10) == [] for q, lc in _rows(sm_r))
    wind = ac_c("风", limit=20)
    assert set(_pl(wind, "match_kind")) == {"collection", "chapter", "activity", "series"}
    qh = next(h for h in wind if h.collection_id == _MQ_CID)
    act = next(h for h in wind if h.match_kind == "activity")
    assert _ck(qh, match_kind="collection", source_id=_MQ, chapter_id=_CH_ID)
    assert qh.parent_title == "捕风的异乡人" and ac_c("风花") and ac_c("Windblume", locale="EN")
    assert _ck(act, activity_id=_ACT, direct_collection_id=f"activity_talk:{_ACT}")
    cm_r = f"风花\tEN||fenghua\tCHS||fenghua\tEN||Windblume\tCHS||{str(_CH_ID)[:-1]}\tCHS"
    assert all(ac_c(q, locale=cast("_L", lc)) == [] for q, lc in _rows(cm_r))
    assert ac_c(str(_CH_ID))[0].chapter_id == _CH_ID and ac_c(str(_MQ))[0].collection_id == _MQ_CID
    assert ac_c(str(_ACT))[0].activity_id == _ACT and ac_f("customitem") == [_XL]
    ok, over = "a" * 128, "a" * 129
    for fn in (acs_e, partial(ac_c, locale="EN"), ac_f):
        assert fn(ok) == []
        _ve(fn, over)
    out = _qb(tmp_path / "ac", ("7.2", "7.2.50"), "1\t占位\tb", "1\t1\tb")
    b = sfx.SqliteBundleBuilder(out, init_schema=False)
    try:
        sp_r = """1\t无关\tOther\t\t10\t0\t0||2\t星海\tStar Sea\t\t10\t0\t0||3\t行\tXing\t\t10\t0\t0
4\t行者\tXingzhe\t\t10\t0\t0||5\t大行\tBaxing\t\t10\t0\t0||6\t行长\tXingzhang\t\t0\t0\t400
7\t行人\tXingren\t\t100\t300\t0||8\t行旅\tXinglv\t\t0\t200\t0
9\t编号路人\tRole Holder\t5555\t10\t0\t0"""
        sk = "role_ids_rel lines_rel ov_rel title_rel"
        for sid, c, e, rid, lc, ol, tl in _rows(sp_r):
            rids = (int(rid),) if rid else ()
            b.speaker(int(sid), c, e, **fx.row(sk, (rids, int(lc), int(ol), int(tl))))
        b.chapter("REL", 1, "AQ", title=("父章节", "Parent Chapter"), quests=1, convs=1, lines=1)
        col_r = """quest:999\tquest\tAQ\t999\t章节任务\tChapter Quest
anecdote:10\tanecdote\t\t10\t无关\tOther||anecdote:20\tanecdote\t\t20\t一百\tOne
anecdote:30\tanecdote\t\t30\tx100y\tMid||anecdote:40\tanecdote\t\t40\t100abc\tPrefix
anecdote:50\tanecdote\t\t50\t100\tExactText||anecdote:100\tanecdote\t\t100\t序\tExactID"""
        ckw = "fam order src_id lines convs"
        for cid, k, qf, o, tc, te in _rows(col_r):
            n, ck_ = int(o), cast("qm.CollectionKind", k)
            b.collection("REL", cid, ck_, (tc, te), **fx.row(ckw, (qf or None, n, n, 1, 1)))
        b.quest("REL", 999, chapter_id=1, seq=0).activity("REL", 888, "无对话活动", "No Talk Event")
        xl_n = ["AlphaItemConfig", "Item", "ItemExcelConfigData", "ZetaConfig", "BetaOnlyConfig"]
        fk = "file_id filename filename_lower span_id in_rel in_beta"
        for i, fn in enumerate(xl_n, 1):
            b.insert("excel_files", fx.row(fk, (i, fn, fn.casefold(), 1, int(i < 5), int(i == 5))))
    finally:
        b.commit_close()
    with _open(out) as acs:
        ad, af = acs.s.dialogue, acs.s.excel.autocomplete_files

        def sp(q: str, loc: _L = "EN") -> list[object]:
            return _pl(ad.autocomplete_speakers(q, locale=loc), "name")

        assert sp("xing", "CHS") == [] and sp("5555") == ["Role Holder"] and sp("555") == []
        assert sp("行", "CHS") == ["行", "行人", "行长", "行旅", "行者", "大行"]
        assert sp("xing") == ["Xing", "Xingren", "Xingzhang", "Xinglv", "Xingzhe", "Baxing"]
        c100 = _pl(ad.autocomplete_collections("100"), "collection_id")
        c100e = _pl(ad.autocomplete_collections("100", locale="EN"), "collection_id")
        assert c100 == [f"anecdote:{n}" for n in (100, 50, 40, 30)] and c100e == ["anecdote:100"]
        assert af("item") == ["Item", "ItemExcelConfigData", "AlphaItemConfig"]
        assert af("beta", channel="BETA") == ["BetaOnlyConfig"]
        _ve(af, "", channel="BETA")
    bdir, sha = _rb_s.s.bundle_dir, compute_file_sha256(_rb_s.s.bundle_dir / "manifest.json")
    ar(TypeError, BundleSearcher, bdir)
    broken, tampered = tmp_path / "broken_tantivy", tmp_path / "tampered_bundle"
    shutil.copytree(bdir, broken)
    shutil.rmtree(broken / "tantivy" / "en")
    _ve(_open, broken)
    for bad in ("0" * 64, "not-a-sha256"):
        _ve(BundleSearcher, bdir, manifest_sha256=bad)
    shutil.copytree(bdir, tampered)
    (tampered / "data.sqlite").write_bytes((tampered / "data.sqlite").read_bytes() + b"x")
    with pytest.raises(ValueError, match="checksum verification failed"):
        BundleSearcher(tampered, manifest_sha256=None, verify_checksums=True)
    with BundleSearcher(bdir, manifest_sha256=sha.upper(), verify_checksums=True) as s:
        assert (s.bundle_dir, s.manifest_sha256) == (bdir.resolve(), sha)
        assert _W(s).tot(_fz("温迪")) >= 1
    with _open(str(bdir)) as s2:
        assert s2.s.manifest_sha256 == sha
    ar(sqlite3.ProgrammingError, s.dialogue.list_collections)
    ar(sqlite3.ProgrammingError, _W(s).q, _fz("温迪"))
    s.close()
    enc, dec = msgspec.json.encode, msgspec.json.decode
    ek = """collection is_bounded is_new_collection new_line_count modified_line_count
added_speakers modified_speakers"""
    a_sp = [qm.SpeakerLineCount(name="Amber", line_count=2)]
    m_sp = [qm.SpeakerLineCount(name="Kaeya", line_count=1)]
    c_s = qm.CollectionSummary(collection_id="anecdote:1", kind="anecdote")
    dw = enc(_mc(qm.DialogueChangelogEntry, ek, (c_s, True, True, 2, 1, a_sp, m_sp))).decode()
    assert '"collection_id":"anecdote:1"' in dw and '"added_speakers"' in dw
    assert '"modified_speakers"' in dw and '"scope_kind"' not in dw
    xf_j = """[{"kind":"added","field":"a","text_key":"1","text":"new","secondary":{"kind":"added",
"text":"new en"}},{"kind":"removed","field":"b","text_key":"2","text":"old","secondary":{
"kind":"removed","text":"old en"}},{"kind":"modified","field":"c","old_text_key":"3",
"new_text_key":"4","diff":[],"secondary":{"kind":"modified","diff":[]}},{"kind":"unchanged",
"field":"d","text_key":"5","text":"same","secondary":{"kind":"unchanged","text":"same en"}}]"""
    xl_fields = dec(xf_j, type=list[qm.ExcelDiffField])
    xw = enc(xl_fields).decode()
    assert all(f'"kind":"{k}"' in xw for k in ("added", "removed", "modified", "unchanged"))
    assert '"status"' not in xw and '"old_hash"' not in xw and '"old_text_key":"3"' in xw
    assert dec(xw, type=list[qm.ExcelDiffField]) == xl_fields
    browse, fuzzy = _REQ(locale="CHS"), _REQ(query=_fz("Archon War", "or"), locale="EN")
    nested = _ex(_and(_or("HP", "ATK"), "100%", excl=["hp"]), cs=True)
    ex_req = _REQ(query=nested, locale="EN")
    fw, ew = enc(fuzzy).decode(), enc(ex_req).decode()
    assert dec(enc(browse), type=_REQ) == browse and '"mode":"fuzzy"' in fw
    assert dec(fw, type=_REQ) == fuzzy and dec(ew, type=_REQ) == ex_req
    assert all(tag in ew for tag in ('"mode":"exact"', '"op":"and"', '"op":"or"', '"op":"term"'))
    rk = "query locale channel scope as_of_version changelog sort limit offset key_limit total hits"
    rv = (nested, "EN", "REL", "latest", None, None, "relevance", 20, 0, 5, 0, [])
    resp = _mc(qm.SearchResponse, rk, rv)
    assert dec(enc(resp), type=qm.SearchResponse) == resp
    b_m = {"sr": _REQ, "tq": qm.TextQuery, "ee": qm.ExactExpr}
    b_s = """sr\t{"locale":"CHS","mode":"exact"}||sr\t{"locale":"CHS","operator":"and"}
sr\t{"locale":"CHS","key_offset":0}||tq\t{"mode":"fuzzy","text":"hi","extra":1}
tq\t{"mode":"exact","expr":{"op":"term","text":"hi"},"extra":1}
ee\t{"op":"term","text":"hi","extra":1}||ee\t{"op":"and","clauses":[],"extra":1}
ee\t{"op":"or","clauses":[],"extra":1}"""
    for k_, s_ in _rows(b_s):
        ar(msgspec.ValidationError, dec, s_.encode(), type=b_m[k_])


def test_text_changelog_and_excel_browser_window_diff(_rb_s: _W, tmp_path: Path) -> None:
    dt_s = """1\t旧版承压护盾说明\th||2\t旧版突袭护盾说明\th||3\t新版统一护盾说明
4\t复用旧文案\t7.1||5\t全新书卷内容\\n第二段正文\tR"""
    tr_s = """1\tk_mod_a1\th||1\tk_mod_a2\th||2\tk_mod_b1\th||3\tk_mod_a1||3\tk_mod_a2||3\tk_mod_b1
3\tk_add_same_doc3||4\tk_existing_old\t7.1\t7.1-7.2||4\tk_added_reused_1||4\tk_added_reused_2
5\tBookNew\tR"""
    xr_s = """k_mod_a1\tShieldExcelConfigData||k_mod_a2\tShieldExcelConfigData
k_existing_old\tShieldExcelConfigData"""
    cl_s = """k_mod_a1\t3\t1||k_mod_a2\t3\t1||k_mod_b1\t3\t2||k_add_same_doc3\t3
k_added_reused_1\t4||k_added_reused_2\t4||BookNew\t5\t\tR"""
    o1 = _qb(tmp_path / "cl_grp", (("7.1", True), ("7.2", True)), dt_s, tr_s, cl_s, xr_s)
    with _open(o1) as w:
        rc = read_sqlite_stats(w.s.bundle_dir / "data.sqlite")[1].changelog["REL"]["CHS"]
        assert _ck(rc["TextMap"]["modified"], groups=2, keys=3)
        assert _ck(rc["TextMap"]["added"], groups=2, keys=3) and rc["Readable"]["added"].groups == 1
        _ve(w.q, cl="all", hist=True)
        _ve(w.q, ch="BETA", cl="all")
        all_e, mc_t, ac_t = w.q(cl="all", lim=20), qm.ModifiedChange, qm.AddedChange
        ma, ra = ["k_mod_a1", "k_mod_a2"], ["k_added_reused_1", "k_added_reused_2"]
        assert (all_e.total, _pl(all_e.hits[2:], "doc_id")) == (5, [5, 3, 4])
        assert [type(h.change) for h in all_e.hits] == [mc_t, mc_t, ac_t, ac_t, ac_t]
        mod = {h.change.old_doc_id: h for h in all_e.hits[:2] if isinstance(h.change, mc_t)}
        assert set(mod) == {1, 2} and (mod[1].total_key_count, mod[2].total_key_count) == (2, 1)
        assert _tks(mod[1].keys) == ma and _tks(mod[2].keys) == ["k_mod_b1"]
        c1 = mod[1].change
        assert isinstance(c1, mc_t) and isinstance(c1.diff[0], qm.DiffReplaceBlock)
        doc4 = next(h for h in all_e.hits[2:] if h.doc_id == 4)
        assert (doc4.total_key_count, _tks(doc4.keys)) == (2, ra)
        pg = [w.h0(cl="all", lim=1, off=i) for i in range(5)]
        exp_p = [(h.doc_id, type(h.change)) for h in all_e.hits]
        wire = msgspec.json.encode(all_e).decode()
        assert [(h.doc_id, type(h.change)) for h in pg] == exp_p
        assert all(t in wire for t in ('"kind":"modified"', '"kind":"added"', '"kind":"replace"'))
        old_s = w.q(_ex("承压"), cl="modified", rk=["excel"])
        by_xl = w.q(_ex("承压"), cl="modified", xl="ShieldExcelConfigData")
        hit = old_s.hits[0]
        assert old_s.total == 1 and hit.doc_id == 3 and isinstance(hit.change, mc_t)
        assert (hit.change.old_doc_id, hit.text_highlights) == (1, [])
        assert len(hit.change.old_text_highlights) == 1 and _tks(hit.keys) == ma
        assert by_xl.total == 1 and _tks(by_xl.hits[0].keys) == ma
        mg, xl_a = w.q(_ex("护盾"), cl="all"), w.q(cl="added", rk=["excel"])
        assert mg.total == 3 and (xl_a.total, xl_a.hits) == (0, [])
        assert [sum(isinstance(h.change, t) for h in mg.hits) for t in (mc_t, ac_t)] == [2, 1]
        dk_a, dk_b = w.dk(3, cl="modified", old=1, lim=1, off=1), w.dk(3, cl="modified", old=2)
        dk_4, exp_d = w.dk(4, cl="added"), [(2, ["k_mod_a2"]), (1, ["k_mod_b1"]), (2, ra)]
        assert [(x.total, _tks(x.keys)) for x in (dk_a, dk_b, dk_4)] == exp_d
    ro, rn = _ER(_rb(["oldnote"], "EN")), _ER(_rb(["newnote"], "EN"))
    mod_ks = ("k_both_mod", "k_mod_unchanged", "k_mod_added", "k_mod_missing")
    dt2 = f"""1\t旧护盾描述\th||2\t新护盾描述||3\t新增护盾文本||4\t仅历史中文\th||5\t测试护盾描述\tB
101\tOld shield text\tE,h\t{ro}||102\tNew shield text\tE\t{rn}||103\tUnchanged EN text\tE,7.1
104\tAdded EN text\tE||105\tFallback old EN\tE,h||106\tFallback new EN\tE
107\tLive EN for hist CHS\tE||108\tBeta shield text\tE,B
6\t书籍正文\tR,b||109\tBook body EN\tE,R,b"""
    tr2 = """5\tk_both_mod\tB||3\tk_add_mod||3\tk_add_add||4\tk_hist_only\th||101\tk_both_mod\tE,h
102\tk_both_mod\tE||108\tk_both_mod\tE,B||103\tk_mod_unchanged\tE,7.1\t7.1-7.2||104\tk_mod_added\tE
105\tk_add_mod\tE,h||106\tk_add_mod\tE||104\tk_add_add\tE||107\tk_hist_only\tE
6\tBook1\tR,ba||109\tBook1\tE,R,ba"""
    m_sp = ((1, V71, "7.1", False), (2, V72, "7.2", True))
    m_trs = [tr(d, k, ver=v, spans=sp, rel=r) for k in mod_ks for d, v, sp, r in m_sp]
    rtk = "text_key locale title_rel title_beta in_rel in_beta"
    rts = (("CHS", "正式书名", "测试书名"), ("EN", "Rel Book Title", "Beta Book Title"))
    rt = [_mc(bm.ReadableTitleRow, rtk, ("Book1", lc, t1, t2, True, True)) for lc, t1, t2 in rts]
    d_en = _DIFF("Old shield text", "New shield text", locale="EN")
    cl2 = """k_both_mod\t2\t1||k_mod_unchanged\t2\t1||k_mod_added\t2\t1||k_mod_missing\t2\t1
k_add_mod\t3||k_add_add\t3||k_mod_added\t104\t\tE||k_add_mod\t106\t105\tE||k_add_add\t104\t\tE
k_both_mod\t5\t2\tB||k_both_mod\t108\t102\tB,E"""
    vs = ("7.1", "7.2", ("7.2.50", True))
    cls_ = [cl("k_both_mod", 102, 101, loc="EN", diff_json=encode_diff_json(d_en))]
    bdir = _qb(tmp_path / "sec_cl", vs, dt2, tr2, cl2, trs=m_trs, cls=cls_, rt=rt)
    sk_s = "doc_id text rubies version_spans span_ranges pair_first_seen change"
    v_seq = {"7.1": 0, "7.2": 1, "7.2.50": 2}

    def sm(ks: Sequence[qm.HydratedKey]) -> dict[str, qm.SecondaryText | None]:
        return {k.text_key: k.secondary for k in ks}

    def st(d: int, t: str, ch: object = None, rb: str = "", sp: str = "7.2") -> qm.SecondaryText:
        rbs = _rb([rb], "EN") if rb else []
        a, _, b = sp.partition("-")
        sr = [qm.VersionSpanRange(start_seq=v_seq[a], end_seq=v_seq[b or a])]
        return _mc(qm.SecondaryText, sk_s, (d, t, rbs, sp, sr, a, ch))

    def mc_(o: int, d: list[qm.DiffBlock], rb: str = "") -> qm.ModifiedChange:
        return qm.ModifiedChange(old_doc_id=o, old_rubies=_rb([rb], "EN") if rb else [], diff=d)

    with _open(bdir) as w:
        mod_r, add_r = w.q(cl="modified", sec="EN"), w.q(cl="added", sec="EN")
        all_r, ea_s = w.q(cl="all", sec="EN"), st(104, "Added EN text", qm.AddedChange())
        mod_m, add_m = sm(mod_r.hits[0].keys), sm(add_r.hits[0].keys)
        assert (mod_r.secondary_locale, mod_r.total, set(mod_m)) == ("EN", 1, set(mod_ks))
        exp_am = mc_(105, _DIFF("Fallback old EN", "Fallback new EN", locale="EN"))
        e_bm = st(102, "New shield text", mc_(101, d_en, "oldnote"), "newnote")
        e_mu = st(103, "Unchanged EN text", None, "", "7.1-7.2")
        assert mod_m == fx.row(" ".join(mod_ks), (e_bm, e_mu, ea_s, None))
        assert (add_r.secondary_locale, add_r.total) == ("EN", 1)
        assert add_m == {"k_add_mod": st(106, "Fallback new EN", exp_am), "k_add_add": ea_s}
        all_q = w.q(_ex("护盾"), cl="all", sec="EN")
        assert all((r.total, r.secondary_locale) == (2, "EN") for r in (all_r, all_q))
        assert sm(all_r.hits[0].keys) == mod_m and sm(all_r.hits[1].keys) == add_m
        assert {h.doc_id: sm(h.keys) for h in all_q.hits} == {2: mod_m, 3: add_m}
        bmod = w.q(ch="BETA", cl="modified", sec="EN")
        dk_m = w.dk(2, cl="modified", old=1, sec="EN")
        exp_bm = mc_(102, _DIFF("New shield text", "Beta shield text", locale="EN"), "newnote")
        assert (bmod.total, bmod.secondary_locale) == (1, "EN")
        assert bmod.hits[0].keys[0].secondary == st(108, "Beta shield text", exp_bm, "", "7.2.50")
        assert (dk_m.secondary_locale, dk_m.total, sm(dk_m.keys)) == ("EN", 4, mod_m)
        present = ("k_both_mod", "k_mod_unchanged", "k_mod_added")
        dk_p, pl_r = w.dk(2, sec="EN"), w.q(_ex("新护盾描述"), sec="EN")
        assert (dk_p.secondary_locale, pl_r.total, pl_r.secondary_locale) == ("EN", 1, "EN")
        for rm in (sm(dk_p.keys), sm(pl_r.hits[0].keys)):
            assert all((x := rm[k]) is not None and x.change is None for k in present)
            assert rm["k_mod_missing"] is None
        hr, lk = w.q(_ex("仅历史中文"), hist=True, sec="EN"), w.lk("k_both_mod", m="H", sec="EN")
        ls0, ls1 = lk.hits[0].keys[0].secondary, lk.hits[1].keys[0].secondary
        assert (hr.total, hr.secondary_locale, hr.hits[0].keys[0].secondary) == (1, "EN", None)
        assert _pl(lk.hits, "doc_id") == [2, 1] and ls1 == st(
            101, "Old shield text", None, "oldnote", "7.1"
        )
        h1, h2 = w.hi("k_both_mod"), w.hi("k_both_mod", sec="EN")
        hb, hm = w.hi("k_both_mod", c="BETA", sec="EN"), w.hi("k_mod_missing", sec="EN")
        s2, sb = h2.secondary_entries, hb.secondary_entries
        assert _ck(h1, secondary_locale=None, secondary_entries=[]) and hm.secondary_locale == "EN"
        assert hm.secondary_entries == [] and ls0 is not None and ls0.change is None
        assert all(_pl(x.entries, "doc_id") == [2, 1] for x in (h1, h2, hm))
        assert (h2.secondary_locale, _pl(s2, "doc_id")) == ("EN", [102, 101])
        assert _pl(s2, "diff_from_prev") == [d_en, []] and s2[0].rubies == _rb(["newnote"], "EN")
        assert (hb.secondary_locale, _pl(hb.entries, "doc_id")) == ("EN", [5, 2, 1])
        assert (_pl(sb, "doc_id"), sb[0].version_spans) == ([108, 102, 101], "7.2.50")
        for m_, ct, et in _rows("R\t正式书名\tRel Book Title||B\t测试书名\tBeta Book Title"):
            k0 = w.lk("Book1", "CHS", "Readable", m=m_, sec="EN").hits[0].keys[0]
            assert k0.readable_title == ct and k0.secondary is not None
            assert k0.secondary.readable_title == et
        for fn, a in ((w.q, ()), (w.lk, ("k_both_mod",)), (w.hi, ("k_both_mod",))):
            _ve(fn, *a, sec="CHS")
        _vk(w.dk, "loc=CHS,sec=CHS|sec=CHS", 2)

    def fa(r: qm.ExcelFileResponse, ln: int) -> _EA:
        return next(a for a in r.annotations if a.line == ln)

    def ann(ln: int, tk: str, d: _OI, t: _OT, sd: _OI = None, st: _OT = None) -> _EA:
        return _EA(line=ln, text_key=tk, doc_id=d, text=t, secondary_doc_id=sd, secondary_text=st)

    def modf(d: qm.ExcelDiffResponse) -> qm.ModifiedExcelField:
        ms = (f for r in d.records if r.change_kind == "modified" for f in r.fields)
        return next(f for f in ms if isinstance(f, qm.ModifiedExcelField))

    def xlr(
        fid: int, fn: str, raw: bytes, lh: Sequence[tuple[int, str]], recs: int = 0
    ) -> tuple[bm.ExcelFileRow, bm.ExcelFileContentRow]:
        n, hc, bsz = len(raw.decode().splitlines()), len({k for _, k in lh}), len(raw)
        efk = """file_id filename in_rel in_beta line_count_rel hash_count_rel
record_count_rel byte_size_rel"""
        eck = "filename channel line_count byte_size content_zstd line_hashes_zstd"
        fv = (fid, fn, True, False, n, hc, recs, bsz if recs else 0)
        cv = (fn, "REL", n, bsz, xl_loc.compress_excel_bytes(raw), xl_loc.encode_line_hashes(lh))
        return _mc(bm.ExcelFileRow, efk, fv), _mc(bm.ExcelFileContentRow, eck, cv)

    w, ex, ql = _rb_s, _rb_s.s.excel, QueryLimits
    ec = read_sqlite_stats(w.s.bundle_dir / "data.sqlite")[1].excel_changelogs
    assert len(w.s.manifest_sha256) == 64 and ec is not None and ec["REL"]["CHS"]["modified"] >= 1
    gf, gd, gr = partial(ex.get_file, _XL), partial(ex.get_diff, _XL), partial(ex.get_records, _XL)
    rl, h0 = ex.list_files(), w.h0(_ex("新版蒙德诗歌"), rk=["excel"])
    cust, ki = next(f for f in rl.files if f.filename == _XL), h0.keys[0]
    cd, ref = cust.diff, next(r for r in ki.excel_refs if r.filename == _XL)
    fl = ref.first_line
    assert len(rl.files) >= 1 and cust.line_count > 0 and cust.hash_count > 0
    assert cust.record_count > 0 and cust.byte_size > 0 and cust.first_seen is not None
    assert cd is not None and cd.change_kind == "modified" and cd.modified_records >= 1
    full, win = gf(around_line=fl), gf(start_line=max(1, fl - 2), limit=5)
    ew, z, fa0 = gf(around_line=fl, limit=3), gf(limit=0), fa(full, fl)
    assert _ck(full, is_windowed=False, start_line=1, highlight_line=fl)
    assert " // " not in full.content and msgspec.json.decode(full.content)
    assert fa0 == ann(fl, ki.text_key, h0.doc_id, "新版蒙德诗歌")
    assert win.is_windowed and win.start_line <= fl <= win.end_line and " // " not in win.content
    assert win.end_line - win.start_line == 4 and fa0 in win.annotations and fa0 in ew.annotations
    assert all(win.start_line <= a.line <= win.end_line for a in win.annotations)
    assert ew.is_windowed and ew.highlight_line == fl and ew.end_line - ew.start_line == 2
    assert fl > 1 and ref.match_count >= 1 and _ck(z, is_windowed=True, content="", annotations=[])
    assert (z.total_lines, z.hash_count) == (full.total_lines, full.hash_count)
    en_f, sf = gf(locale="EN"), gf(secondary_locale="EN")
    bf, ea = gf(channel="BETA", secondary_locale="EN"), fa(en_f, fl)
    assert en_f.secondary_locale is None and " // " not in en_f.content and ea.doc_id is not None
    assert ea == ann(fl, ki.text_key, ea.doc_id, "New Mondstadt ballad")
    exp_sa = ann(fl, ki.text_key, h0.doc_id, "新版蒙德诗歌", ea.doc_id, "New Mondstadt ballad")
    assert sf.secondary_locale == "EN" and fa(sf, fl) == exp_sa
    assert _ck(bf, channel="BETA", secondary_locale="EN") and " // " not in bf.content
    assert any(a.text and a.secondary_text for a in bf.annotations)
    rcl, bcl, bdiff = ex.changelog(), ex.changelog(channel="BETA"), gd(channel="BETA")
    assert msgspec.json.decode(bf.content) and any(e.filename == _XL for e in rcl.entries)
    assert _ck(rcl, from_version="7.1", to_version="7.2") and rcl.summary.modified_files >= 1
    assert all(_ck(x, from_version="7.2", to_version="7.2.51") for x in (bcl, bdiff))
    bc = next(e for e in bcl.entries if e.filename == _XL)
    assert bc.added_records + bc.modified_records >= 1 and bdiff.counts.change_kind == "modified"
    assert modf(bdiff).diff == _DIFF("新版蒙德诗歌", "测试版修订蒙德诗歌", locale="CHS")
    diff = ex.get_diff(f"{_XL}.json")
    assert _ck(diff, from_version="7.1", to_version="7.2", secondary_locale=None, id_field="id")
    assert diff.counts.change_kind == "modified" and diff.field_summaries and diff.records
    mrec = next(r for r in diff.records if r.change_kind == "modified")
    mf = next(f for f in mrec.fields if isinstance(f, qm.ModifiedExcelField))
    assert mrec.new_line is not None and _ck(mf, "old_text new_text", new_line=fl, secondary=None)
    assert mf.diff and isinstance(mf.diff[0], qm.DiffReplaceBlock)
    sdiff, mo = gd(secondary_locale="EN"), gd(change_kind="modified")
    s_sec = modf(sdiff).secondary
    assert sdiff.secondary_locale == "EN" and isinstance(s_sec, qm.ModifiedExcelFieldSecondary)
    assert s_sec.diff and mo.records and all(r.change_kind == "modified" for r in mo.records)
    _vk(ex, "get_file:secondary_locale=CHS|get_diff:secondary_locale=CHS", _XL)
    rn, rb = ex.get_raw_content(f"{_XL}.json")
    an, al_, ak_, at_, afs_ = ex.get_file_annotations(f"{_XL}.json")
    assert (rn, rb.decode(), an) == (_XL, full.content, _XL) and at_[ki.text_key] == "新版蒙德诗歌"
    assert (al_, ak_) == (_pl(full.annotations, "line"), _pl(full.annotations, "text_key"))
    assert set(afs_) == set(at_) and isinstance(afs_[ki.text_key], int)
    assert ex.get_file_annotations(_XL, locale="EN")[3][ki.text_key] == "New Mondstadt ballad"
    ms_nf = "get_file|get_diff|get_raw_content|get_file_annotations"
    _vk(ex, ms_nf, "NoSuchExcelConfigData", exc=KeyError)
    f_def, head, around = gf(), gf(limit=2), gf(around_line=3, limit=3)
    assert not f_def.is_windowed and f_def.total_lines > 4 and _xlw(head) == (True, 1, 2)
    assert len(head.content.splitlines()) == 2 and around.is_windowed and around.highlight_line == 3
    assert around.end_line - around.start_line == 2
    with _open(w.s.bundle_dir, ql(excel_full_threshold=2, max_excel_limit=2)) as u:
        ugf = partial(u.s.excel.get_file, _XL)
        assert _xlw(ugf()) == _xlw(ugf(limit=2)) == (True, 1, 2)
        assert _xlw(ugf(start_line=2)) == (True, 2, 3)
        _ve(ugf, limit=3)
    with _open(w.s.bundle_dir, ql(excel_full_threshold=2, max_excel_limit=0)) as z0:
        em = z0.s.excel.get_file(_XL, around_line=3)
        assert _xlw(em) == (True, 3, 2) and _ck(em, highlight_line=None, content="", annotations=[])
    recs = gr(secondary_locale="EN")
    assert _ck(recs, filename=_XL, total_records=cust.record_count, matched_total=cust.record_count)
    assert _ck(recs, byte_size=cust.byte_size, first_seen=cust.first_seen)
    r, f0 = recs.records[0], recs.records[0].text_fields[0]
    bl, bk = gr(around_line=f0.line, limit=1), gr(query=f0.text_key)
    assert r.record_index == 1 and r.raw_json.strip().startswith("{") and f0.field and f0.text
    assert r.record_id is not None and r.start_line <= f0.line <= r.end_line
    assert bl.records[0].record_index == bk.records[0].record_index == r.record_index
    assert _ck(bl, highlight_record_index=r.record_index, highlight_line=f0.line)
    bi, btx = gr(record_id=f"#{r.record_id}", limit=1), gr(query=f0.text)
    bt, br = gr(query=r.record_id), gr(query=f0.field, scope="raw")
    assert (bi.highlight_record_index, bi.records[0].record_id) == (r.record_index, r.record_id)
    assert gf(record_id=r.record_id, align_records=True).highlight_line == r.start_line
    assert bt.matched_total >= 1 and bt.records[0].record_id == r.record_id
    assert br.matched_total >= 1 and br.records[0].matched_raw_lines
    assert btx.matched_total >= 1 and r.record_index in _pl(btx.records, "record_index")
    _vk(ex, "get_records:record_id=999999999|get_file:record_id=999999999", _XL, exc=KeyError)
    _vk(gr, "query=a,scope=raw|page=0|limit=0")
    raw_s = b'[\n  {\n    "id": 1\n  },\n  {\n    "id": 2\n  }\n]\n'
    im, ic = xl_loc.search_raw_excel_records(raw_s, "  {")
    h_objs = [{"AFKODLCOKMD": 123456, "realId": 10}, {"AFKODLCOKMD": 654321, "realId": 20}]
    h_lns = xl_loc.format_canonical_excel_json(h_objs).decode().splitlines()
    roots = xl_loc.extract_hash_root_fields(h_lns, [(3, "123456"), (7, "654321")])
    assert (ic, len(im)) == (False, 2) and roots == {"AFKODLCOKMD"} and bk.matched_total >= 1
    assert xl_loc.resolve_record_ids(h_objs, hash_roots=roots)[:2] == ("realId", ["10", "20"])
    dn = rcl.entries[0].filename
    fd, pd = ex.get_diff(dn, secondary_locale="EN"), ex.get_diff(dn, limit=1)
    t_, u, rid = fd.field_summaries[0].field, qm.UnchangedExcelField, fd.records[0].record_id
    assert rid is not None and fd.total_records == len(fd.records)
    assert fd.counts.change_kind in {"added", "modified"}
    assert (pd.total_records, len(pd.records)) == (fd.total_records, min(1, fd.total_records))
    b_, bq = ex.get_diff(dn, field=t_), ex.get_diff(dn, query=rid)
    assert b_.total_records >= 1 and bq.total_records >= 1 and rid in _pl(bq.records, "record_id")
    assert all(any(f.field == t_ and type(f) is not u for f in x.fields) for x in b_.records)
    recs_j = [{"id": i, "nameTextMapHash": 1001 if i in (1, 2) else 0} for i in range(1, 1701)]
    raw = xl_loc.format_canonical_excel_json(recs_j)
    t = len(lines := raw.decode().splitlines())
    hl_lns = [i for i, ln in enumerate(lines, 1) if '"nameTextMapHash": 1001' in ln]
    hl, (ef, ec_) = hl_lns[0], xlr(1, _LG, raw, [(ln, "1001") for ln in hl_lns])
    o_p = ((100, 1), (200, 2001), (300, 2), (400, 2002))
    o_a = [{"id": i, ("num" if i in (100, 300) else "nameTextMapHash"): v} for i, v in o_p]
    fn2 = "MixedExcelConfigData"
    ef2, ec2 = xlr(2, fn2, xl_loc.format_canonical_excel_json(o_a), [(8, "2001"), (16, "2002")], 4)
    ek = "channel locale filename change_kind added_records removed_records modified_records"
    ed_r = """ZAddedExcel\tadded\t2\t0\t0||ZModifiedExcel\tmodified\t0\t0\t1
AModifiedExcel\tmodified\t0\t3\t4"""
    ed = [_mc(bm.ExcelDiffRow, ek, ("REL", "CHS", f, c, *map(int, n))) for f, c, *n in _rows(ed_r)]
    dt_l, tr_l = "1\t仅中文文本||2\t苹果||3\t日落果", "1\t1001||2\t2001||3\t2002"
    xr_s, kw_l = f"1001\t{_LG}\t0\t{hl}\t{len(hl_lns)}", {"ef": [ef, ef2], "ec": [ec_, ec2]}
    ldir = _qb(tmp_path / "lg", ("7.1", "7.2"), dt_l, tr_l, "", xr_s, ed=ed, **kw_l)
    with _open(ldir) as lw:
        lx, lgf = lw.s.excel, partial(lw.s.excel.get_file, _LG)
        lgr, gr2 = partial(lx.get_records, _LG), partial(lx.get_records, fn2)
        _vk(lgf, "limit=-1|limit=501|limit=~|around_line=0|start_line=0")
        z_, auto = lgf(limit=0), lgf()
        ans = auto.annotations
        assert t > 5_000 and _ck(z_, is_windowed=True, content="", annotations=[], total_lines=t)
        assert _xlw(auto) == (True, 1, 500) and auto.total_lines == t
        assert " // " not in auto.content and len(ans) == 2 and ans[0].line == hl < ans[1].line
        assert all((a.text_key, a.text) == ("1001", "仅中文文本") and a.doc_id for a in ans)
        ca, cs = ans[0], lgf(secondary_locale="EN")
        assert _ck(ca, secondary_doc_id=None, secondary_text=None) and cs.secondary_locale == "EN"
        assert cs.annotations[0] == ann(hl, "1001", ca.doc_id, "仅中文文本")
        en, es = lgf(locale="EN"), lgf(locale="EN", secondary_locale="CHS")
        ctr = lgf(around_line=2500, limit=100)
        assert en.is_windowed and " // " not in en.content and ctr.is_windowed
        assert fa(en, hl) == ann(hl, ca.text_key, None, None) and es.secondary_locale == "CHS"
        assert fa(es, hl) == ann(hl, ca.text_key, None, None, ca.doc_id, "仅中文文本")
        assert ctr.end_line - ctr.start_line == 99 and ctr.start_line <= 2500 <= ctr.end_line
        for sl_, al_, lm, exp in (
            (t - 5, t + 50, 10, (t - 5, t, t)),
            (1, t + 50, 10, (1, 10, None)),
            (t + 50, t + 50, 5, (t, t, t)),
        ):
            r_ = lgf(start_line=sl_, around_line=al_, limit=lm)
            assert (r_.start_line, r_.end_line, r_.highlight_line) == exp
        with _open(ldir, ql.unbounded()) as u:
            ug = partial(u.s.excel.get_file, _LG)
            assert _xlw(ug(limit=None)) == (False, 1, t) and ctr.highlight_line == 2500
            assert _xlw(ug(start_line=2500, limit=None)) == (True, 2500, t)
        ca_, cad = lx.changelog(), lx.changelog(change_kind="added")
        cm_ = lx.changelog(change_kind="modified")
        sk = "added_files modified_files added_records modified_records removed_records"
        assert ca_.summary == cad.summary == _mc(qm.ExcelChangelogSummary, sk, (1, 2, 2, 5, 3))
        assert _pl(cad.entries, "filename") == ["ZAddedExcel"]
        assert _pl(cm_.entries, "filename") == ["AModifiedExcel", "ZModifiedExcel"]
        ec_s = "modified\tAModifiedExcel||modified\tZModifiedExcel||added\tZAddedExcel"
        assert [(e.change_kind, e.filename) for e in ca_.entries] == list(map(tuple, _rows(ec_s)))
        _ve(lx.changelog, change_kind="removed")
        for thr, exp_w in ((t, (False, 1, t)), (t - 1, (True, 1, 500))):
            with _open(ldir, ql(excel_full_threshold=thr)) as ts:
                assert _xlw(ts.s.excel.get_file(_LG)) == exp_w
        al = lgf(around_line=1500, limit=300, align_records=True)
        al_lns = al.content.splitlines()
        rc = lgr(query="nameTextMapHash", scope="raw", limit=5, max_raw_matches=10)
        assert al.is_windowed and al.highlight_line == 1500 and rc.matched_capped
        assert al_lns[0].lstrip().startswith("{") and al_lns[-1].rstrip().rstrip(",").endswith("}")
        assert lgf(start_line=3, limit=300, align_records=True).start_line == 1
        assert rc.matched_total == 10 and _pl(rc.records, "record_index") == [1, 2, 3, 4, 5]
        cp1, wp2 = lgr(page=1, limit=1), lgr(page=2, limit=1)
        tid = wp2.records[0].record_id
        assert lgr(page=1, limit=1) == cp1 and len(cp1.records) == len(wp2.records) == 1
        assert cp1.records[0].record_index != wp2.records[0].record_index and tid is not None
        wbi = lgr(record_id=tid, limit=1)
        lx.clear_cache()
        assert (wbi.page, wbi.records[0].record_id) == (2, tid) and lgr(page=2, limit=1) == wp2
        br2, jl2 = gr2(), gr2(record_id="400", limit=1)
        jt2, rh2 = gr2(record_id="100"), gr2(query="300", scope="raw")
        assert _ck(br2, total_records=4, matched_total=2) and jt2.records[0].text_fields == []
        assert _pl(br2.records, "record_id") == ["200", "400"]
        for rx, pg, mt, hi_, ids in ((jl2, 2, 2, 4, ["400"]), (jt2, 1, 1, 1, ["100"])):
            assert _ck(rx, page=pg, matched_total=mt, highlight_record_index=hi_)
            assert _pl(rx.records, "record_id") == ids
        assert (rh2.matched_total, rh2.records[0].record_id) == (1, "300")
    afs, rfs = qm.AddedExcelFieldSecondary, qm.RemovedExcelFieldSecondary
    mfs, ufs = qm.ModifiedExcelFieldSecondary, qm.UnchangedExcelFieldSecondary
    f1, f2, f3 = "SecondaryBranchExcel", "NoSecBlobExcel", "UnalignedSecondaryExcel"
    km = {"m": "modified", "u": "unchanged", "a": "added", "r": "removed"}
    fk_m = "kind field old_text_key new_text_key diff new_line"
    fk_o = "kind field text_key text new_line"
    rk, fsk = "change_kind record_id new_line fields", "field added modified removed"
    ek2 = f"{ek} diff_zstd"

    def pf(spec: str) -> dict[str, object]:
        ps = spec.split(":")
        k = km[ps[0]]
        if k == "modified":
            o, n = ps[4].split(">")
            d = [{"kind": "delete", "text": o}, {"kind": "insert", "text": n}]
            return fx.row(fk_m, (k, *ps[1:4], d, int(ps[5]) if len(ps) > 5 else None))
        return fx.row(fk_o, (k, *ps[1:4], int(ps[4]) if len(ps) > 4 else None))

    def edr(lc: _L, fn: str, cs: str, raw: str, idf: _OT = "id") -> bm.ExcelDiffRow:
        c_s, f_s = cs.split("|")
        cnt, fp = tuple(int(x) for x in c_s.split(",")), f_s.split(",")
        fs_ = (fp[0], *map(int, fp[1:]))
        r2 = [(c, i or None, int(n) if n else None, f) for c, i, n, f in _rows(raw)]
        rs = [fx.row(rk, (c, i, n, [*map(pf, f.split(";"))])) for c, i, n, f in r2]
        bd = {"id_field": idf, "field_summaries": [fx.row(fsk, fs_)], "records": rs}
        z_ = xl_loc.encode_excel_diff_blob(msgspec.convert(bd, xl_loc.ExcelDiffBlob))
        return _mc(bm.ExcelDiffRow, ek2, ("REL", lc, fn, "modified", *cnt, z_))

    chs_b = """modified\t1\t2\tm:name:101:101:旧名>新名:3;u:desc:102:说明:4
modified\t2\t8\tm:name:201:202:旧换>新换:9;u:shared:301:共享:10;r:cleared:501:删中保英
added\t3\t12\ta:name:301:新增有英:13;a:note:302:仅中文:14
removed\t4\t\tr:name:401:删除有英;r:note:402:删除仅中"""
    en_b = """modified\t1\t2\tu:name:101:Same EN;m:desc:102:102:Old EN>New EN
added\t3\t12\ta:name:301:Added EN||removed\t4\t\tr:name:401:Removed EN"""
    dd, di = qm.DiffDeleteBlock, qm.DiffInsertBlock
    en_d: list[qm.DiffBlock] = [dd(text="Old EN"), di(text="New EN")]
    ns_ = "modified\t1\t2\tu:name:202:甲:3;a:note:202:新:4"
    ed2 = [edr("CHS", f1, "1,1,2|name,2,2,1", chs_b), edr("EN", f1, "1,1,1|name,1,1,1", en_b)]
    ed2.append(edr("CHS", f2, "0,0,1|note,1,0,0", ns_))
    for lc, a, r_ in (("CHS", "新增", "删除"), ("EN", "Added EN", "Removed EN")):
        s = f"added\t\t\ta:name:301:{a}||removed\t\t\tr:name:401:{r_}"
        ed2.append(edr(lc, f3, "1,1,0|name,1,0,1", s, None))
    dt_s = "1\tSame EN\tE||2\tSwap EN Unchanged\tE||3\tAdded EN\tE||4\tKeep EN\tE"
    tr_s = "1\t101\tE||2\t202\tE||3\t301\tE||4\t501\tE"
    cls = [cl("202", 2, 1, loc="EN", diff_json=msgspec.json.encode(en_d).decode())]
    with _open(_qb(tmp_path / "sec_diff", ("7.1", "7.2"), dt_s, tr_s, cls=cls, ed=ed2)) as w2:
        gd2 = partial(w2.s.excel.get_diff, secondary_locale="EN")
        res, fm = gd2(f1), {"u": ufs, "a": afs, "r": rfs}
        got = {(r_.record_id, f.field): f.secondary for r_ in res.records for f in r_.fields}
        exp_r = """1\tname\tu\tSame EN||2\tname\tu\tSwap EN Unchanged||2\tshared\tu\tAdded EN
2\tcleared\tu\tKeep EN||3\tname\ta\tAdded EN||3\tnote\t\t||4\tname\tr\tRemoved EN||4\tnote\t\t"""
        exp: dict[tuple[_OT, str], object] = {("1", "desc"): mfs(diff=en_d)}
        exp.update({(i, f): fm[k](text=v) if k else None for i, f, k, v in _rows(exp_r)})
        rem, u3 = gd2(f1, change_kind="removed"), [r_.fields[0].secondary for r_ in gd2(f3).records]
        assert res.secondary_locale == "EN" and gd2(f2, change_kind="removed").records == []
        assert got == exp and u3 == [afs(text="Added EN"), rfs(text="Removed EN")]
        assert [(r_.record_id, r_.change_kind) for r_ in rem.records] == [("4", "removed")]
        assert rem.records[0].fields[0].secondary == rfs(text="Removed EN")
        assert _pl(gd2(f2).records[0].fields, "secondary") == [ufs(text="Swap EN Unchanged")] * 2


def test_compound_search_exact_totals_pagination_and_key_counts(tmp_path: Path) -> None:
    def mk(out: Path, tc: dict[int, int], fp_n: int, pfx: tuple[str, str, str], ns: bool) -> Path:
        tp, fp, xl = pfx
        dts = [dt(d, f"{tp}{d}", ver=V71 if ns else V72) for d in tc]
        dts += [dt(len(tc) + j, f"{fp}{j}", ver=V71) for j in range(1, fp_n + 1)]
        m_ks = [(d, f"k_match_{d}_{i}") for d, cnt in tc.items() for i in range(cnt)]
        p_ks = [(d, f"k_old_excel_{d}", f"k_new_none_{d}") for d in tc if ns]
        p_ks += [(len(tc) + j, f"k_fp_old_{j}", f"k_fp_new_{j}") for j in range(1, fp_n + 1)]
        trs = [tr(d, k) for d, k in m_ks]
        trs += [x for d, ok, nk in p_ks for x in (tr(d, ok, ver=V71, spans="7.1-7.2"), tr(d, nk))]
        xrs = [xref(k, xl) for _, k in m_ks] + [xref(ok, xl) for _, ok, _ in p_ks]
        cls = [cl(k, d) for d, k in m_ks] + [cl(nk, d) for d, _, nk in p_ks]
        return qb(out, ("7.1", "7.2"), dts, trs, xrefs=xrs, cl=cls)

    def chk(w: _W, q: _Q, k: dict[str, object], e: dict[int, int], c: tuple[int, int, int]) -> None:
        fl, st, kl = c
        n, kl_ = len(e), kl or 5
        z, full = w.q(q, lim=0, off=0, **k), w.q(q, lim=fl, off=0, klim=kl_, **k)
        ps = [w.q(q, lim=st, off=o, **k) for o in range(0, n + st, st)]
        fp = [(h.doc_id, h.total_key_count) for h in full.hits]
        assert (z.total, z.hits) == (n, []) and full.total == n and all(p.total == n for p in ps)
        assert {h.doc_id: h.total_key_count for h in full.hits} == e
        assert not kl or all(len(h.keys) == kl for h in full.hits)
        assert [(h.doc_id, h.total_key_count) for p in ps for h in p.hits] == fp

    e1, e2 = dict.fromkeys(range(1, 31), 1), {1: 3, 2: 2, 3: 1}
    p1 = ("护盾测试真匹配", "护盾测试误匹配", "ShieldExcelConfigData")
    p2 = ("多键真匹配", "误匹配条目", "MultiKeyExcelConfigData")
    d1, d2 = mk(tmp_path / "c1", e1, 530, p1, False), mk(tmp_path / "c2", e2, 505, p2, True)
    pk, ak, all_k = _kws("fsk=pair,fmin=7.2,rk=[excel]|cl=added,rk=[excel]|cl=all,rk=[excel]")
    with _open(d1) as w1, _open(d2) as w2:
        for q, kw in ((None, pk), (_ex("护盾测试"), pk), (None, ak), (_ex("护盾测试"), ak)):
            chk(w1, q, kw, e1, (100, 10, 0))
        q2 = _ex("多键真匹配")
        for q, kw in ((None, pk), (q2, pk), (None, ak), (q2, ak), (None, all_k)):
            chk(w2, q, kw, e2, (10, 1, 1))
            assert all(w2.dk(did, **kw).total == ek for did, ek in e2.items())


def test_slices_fuzzy_exact_limits_and_lookup(
    _rb_s: _W, _sl_b: dict[str, _W], tmp_path: Path
) -> None:
    def sp_(xs: Sequence[qm.HighlightSpan]) -> list[tuple[int, int]]:
        return [(s.start, s.end) for s in xs]

    w, hk = _rb_s, str(fx.TM_HIGHLIGHT)
    en, chs = w.hi(hk, "EN").entries[0].text, w.hi(hk).entries[0].text
    assert (en, chs) == ("Caf\u0065\u0301 and Lumine running dawn", "咖啡与荧的晨光")
    assert all(not (h.text_highlights or h.ruby_highlights) for h in w.q(None, "EN", lim=100).hits)
    cafe = next(h for h in w.q(_fz("caf\u00e9"), "EN", lim=100).hits if h.text == en)
    assert sp_(cafe.text_highlights) == [(0, 5)] and _hl(cafe) == ["Caf\u0065\u0301"]
    assert all(h.text != en for q in (_ex("caf\u00e9"), _ex("runs")) for h in w.q(q, "EN").hits)

    def h_(q: _Q, tgt: str = en, lc: _L = "EN") -> list[str]:
        return _hl(next(h for h in w.q(q, lc, lim=100).hits if h.text == tgt))

    assert h_(_ex("caf\u0065\u0301")) == ["Caf\u0065\u0301"] and h_(_fz("runs")) == ["running"]
    assert h_(_ex("and Lumine")) == ["and Lumine"] and h_(_ex("与荧的"), chs, "CHS") == ["与荧的"]
    assert h_(_ex(_and("and", "Lumine"))) == ["and", "Lumine"]
    fb_v = _sl_b["hl_fallbacks"]
    fb_r = """e\t<i>\t101\tEN\t<i>||f\tMondstat\t102\tEN\tMondstadt||f\tPS5\t3\tCHS\tPS5
o\tChicome Kalomte\t103\tEN\tChicome||f\t封神\t1\tCHS\t神||f\t风神\t2\tCHS\t风,神"""
    for md, q_s, did, loc, exp in _rows(fb_r):
        q_: qm.TextQuery = _ex(q_s) if md == "e" else _fz(q_s, "or" if md == "o" else "and")
        assert _hl(fb_v.hs(q_, cast("_L", loc))[int(did)]) == exp.split(",")
    assert fb_v.tot(_fz("Kalomte"), "EN") == 0 and fb_v.tot(_fz("kanruiya"), "CHS") == 0
    bh, rh = w.h0(_ex("温迪")), w.h0(_ex("风神"))
    assert bh.text_highlights and bh.ruby_highlights == [] and rh.text_highlights == []
    assert len(rh.ruby_highlights) == 1 and rh.ruby_highlights[0].ruby_index == 0
    sv, sp, sq = _sl_b["sym_ladder"], _sl_b["punct_only"], _sl_b["fuzzy_quoted"]
    sr_ = "CHS\t愿望 就是\t星\t0\t13,12,14||EN\tglide shine\tz\t100\t112,113,114"
    for lc_, ph, sg, bs, cs in _rows(sr_):
        lc, b = cast("_L", lc_), int(bs)
        fz, ex, ch = sv.sc(_fz(ph), lc), sv.sc(_ex(ph), lc), sv.sc(_ex(sg), lc)
        assert _desc(fz, *range(b + 1, b + 11)) and 11_550.0 <= fz[b + 11] < 12_000.0
        assert set(ex) == {*range(b + 1, b + 7), b + 11} and _desc(ex, *range(b + 1, b + 7))
        assert _desc(ch, *(int(x) for x in cs.split(",")))
        assert set(sv.ids(_ex(_and(*ph.split())), lc)) == {*range(b + 1, b + 9), b + 11}
    assert sp.ids(_ex("派蒙 ！")) == [1] and sp.ids(_ex("alpha - beta"), "EN") == [101]
    fc, fe = sp.sc(_fz("派蒙 ！", "and")), sp.sc(_fz("alpha - beta", "and"), "EN")
    assert set(fc) == {1, 2, 3} and fc[1] > 10_000.0 and set(fe) == {101, 102, 103}
    assert _rng(fc, (2, 6_000.0, 8_000.0), (3, 1_000.0, 2_000.0))
    assert sp.ids(_fz('派蒙 "！"', "and")) == [1] and sp.tot(_fz("！！！")) == 0
    assert fe[101] > 10_000.0 and _rng(fe, (102, 6_000.0, 8_000.0), (103, 1_000.0, 1_200.0))
    br, cp, ep = sp.sc(_fz("「风」")), sp.sc(_fz("派蒙！")), sp.sc(_fz("Paimon!"), "EN")
    assert _rng(br, (4, 800.0, 1_000.0)) and 5 not in br
    assert _rng(cp, (2, 800.0, 1_000.0), (3, 800.0, 1_000.0))
    assert ep[105] > 10_000.0 and _rng(ep, (104, 800.0, 1_000.0))
    assert set(sq.ids(_fz('"Archon War" Celestia'), "EN")) == {101, 104}
    assert set(sq.ids(_fz('"Archon War" Celesti'), "EN")) == {101, 104}
    assert set(sq.ids(_fz('"" Celestia'), "EN")) == {101, 102, 104}
    assert sq.ids(_fz('"「派蒙」" 璃月')) == [1, 3] and sq.ids(_fz('"「派蒙」" 黎月')) == [3, 1]
    assert {101, 103, 104} <= set(sq.ids(_fz('"Archon War'), "EN"))
    assert all(sq.tot(_fz(q), "EN") == 0 for q in ('""', '"   "', '"'))
    assert sq.ids(_fz("don't"), "EN")[0] == 105 and 102 not in sq.hs(_fz('"Archon War"'), "EN")
    sq_r = """"Archon War" Celestai\tand\t101\tArchon War,Celestia
"Archon War" watching\tand\t101\tArchon War,watched||"Archon War" Celestia\tor\t102\tCelestia"""
    for q_s, op, i, exp in _rows(sq_r):
        assert _hl(sq.hs(_fz(q_s, cast("qm.QueryOperator", op)), "EN")[int(i)]) == exp.split(",")
    sh, sep, sc = _sl_b["exact_hash"], _sl_b["exact_punct"], _sl_b["single_char"]
    scs, sb = _sl_b["case_sens"], _sl_b["bool_ast"]
    bare, punct = sh.sc(_ex("派蒙")), sh.sc(_ex("派蒙！"))
    assert set(bare) == {1, 2, 3, 4, 5} and all(bare[1] > bare[k] for k in (2, 3, 4, 5))
    assert set(punct) == {2, 3} and punct[2] > punct[3] and sh.ids(_ex("「派蒙」")) == [5]
    cap, hi = sh.sc(_ex(_EXACT_256)), sh.sc(_ex(_EXACT_PROBE), "EN")
    assert cap[6] > cap[7] and _desc(hi, 101, 102, 103) and set(sep.ids(_ex("……"))) == {3, 4}
    chs_p = (("派蒙！", [1]), ("「派蒙」", [3]), ("第一行\n第二行\t制表", [5]))
    assert all(sep.ids(_ex(t)) == e for t, e in chs_p)
    assert all(sep.ids(_ex(t), "EN") == [101] for t in ("...", "Archon War", "100%"))
    assert all(sep.ids(_ex(t), "EN") == [105] for t in ("a*b", "foo+bar", "[tag]", "(paren)"))
    en_p = (("What?", [103]), (" the ", [107]), (" HP ", [110]))
    assert all(sep.ids(_ex(t), "EN") == e for t, e in en_p)
    sc_r = """风\tCHS\t0\t1,2,3,4,5,6\t1,2,3,4,5,6||「\tCHS\t0\t7,8,9\t7,8,9
?\tEN\t0\t107,108,109\t107,108,109||A\tEN\t1\t101,102,104\t101,102,104
a\tEN\t1\t103,105,106,108,109\t103,105,106"""
    for t, lc, cs, es, eo in _rows(sc_r):
        got = sc.sc(_ex(t, cs=cs == "1"), cast("_L", lc))
        assert set(got) == {int(x) for x in es.split(",")}
        assert _desc(got, *(int(x) for x in eo.split(",")))
    assert set(sc.ids(_ex("a"), "EN")) == {101, 102, 103, 104, 105, 106, 108, 109}
    _ve(scs.q, _ex("HP", cs=True))
    assert set(scs.ids(_ex("HP", cs=False), "EN")) == {101, 102, 103}
    cs_c = (("HP", [101]), ("The ", [104]), ("the ", [105]), ("Venti", [106]), ("venti", [107]))
    assert all(scs.ids(_ex(t, cs=True), "EN") == e for t, e in cs_c)
    assert scs.ids(_ex(_and("breeze", excl=["Wind"]), cs=True), "EN") == [109]
    assert set(scs.ids(_ex(_or("Venti", "HP"), cs=True), "EN")) == {101, 106}
    assert scs.ids(_ex(_or("HP", "\x07"), cs=True), "EN") == [101]
    b_c = (
        (_and(_or("alpha", "beta"), "gamma", excl=["delta"]), {1, 2, 6, 7}),
        (_or(_and("alpha", excl=["beta"]), _and("gamma", excl=["delta"])), {1, 2, 3, 6, 7, 8, 10}),
        (_and("alpha", excl=[_and("beta", "gamma")]), {1, 3, 5, 6, 8, 9, 12}),
    )
    assert all(set(sb.ids(_ex(e), "EN")) == exp for e, exp in b_c)
    or_sc = sb.sc(_ex(_or("alpha", "beta")), "EN")
    bal = sb.sc(_ex(_or("omega", _and("alpha", "beta"))), "EN")
    assert or_sc[8] > or_sc[5] and _desc(bal, 12, 13, 16, 14, 15, 17, 18) and bal[13] > bal[5]
    shu, sd = _sl_b["hl_exact_unicode"], _sl_b["hl_dnf"]
    sf, sn = _sl_b["fuzzy_hl"], _sl_b["sentinel"]
    h_cs = shu.hs(_ex(_and("HP", excl=[_and("Boost", "Missing")]), cs=True), "EN")[101]
    assert _hl(h_cs) == ["HP"] and _rhl(h_cs) == [(0, ["HP"])]
    assert shu.tot(_ex(_and("HP", excl=["Boost"])), "EN") == 0
    h_ci = shu.hs(_ex(_and("HP", excl=["Missing"])), "EN")[101]
    assert _hl(h_ci) == ["HP", "hp"] and _pl(h_ci.ruby_highlights, "ruby_index") == [0, 1]
    uc_r = """e\tbar\t102\tbar||e\t\u0130\t102\t\u0130||e\ti\u0307\t102\t\u0130
c\t\u0130\t103\t\u0130||f\t"bar"\t102\tbar"""
    for md, q_s, did, exp in _rows(uc_r):
        q2: qm.TextQuery = _fz(q_s) if md == "f" else _ex(q_s, cs=md == "c")
        assert _hl(shu.hs(q2, "EN")[int(did)]) == [exp]
    eh = sd.hs(_ex(_or(_and("A", excl=["B"]), "C")), "EN")
    assert all(_hl(eh[i]) == ["C"] and eh[i].ruby_highlights == [] for i in (101, 104))
    h_or = sd.hs(_ex(_or(_and("A", "B"), "C")), "EN")[102]
    h_cr = sd.hs(_ex(_and("alpha", "beta")), "EN")[103]
    assert _hl(h_or) == ["C"] and h_or.ruby_highlights == [] and sf.tot(_fz("!!!"), "EN") == 0
    assert _hl(h_cr) == ["alpha"] and _rhl(h_cr) == [(0, ["beta"])]
    rs = (sf.q(_fz("hello !"), "EN"), sf.q(_fz("派蒙 ！")), sf.q(_fz('hello "!"'), "EN"))
    assert all(len(r.hits) == 1 for r in rs) and rs[0].hits[0].ruby_highlights == []
    assert [sp_(r.hits[0].text_highlights) for r in rs] == [[(0, 5)], [(0, 2)], [(0, 5), (11, 12)]]
    for ch in ("\x01", "\x02", "\x03", "\x04派", "\x04P", "\x05", "\x06", "\x07", "P\x07", "\x1f"):
        assert (sn.tot(_ex(ch)), sn.tot(_ex(ch), "EN"), sn.tot(_ex(ch, cs=True), "EN")) == (0, 0, 0)
    for ch in ("\x01", "\x04P", "\x07", "\x1f"):
        assert sn.ids(_ex(_and("Paimon", excl=[ch])), "EN") == [101]
        assert sn.ids(_ex(_and("Paimon", excl=[ch]), cs=True), "EN") == [101]
        assert sn.ids(_ex(_and("派蒙", excl=[ch]))) == [1]
    assert sn.tot(_fz('"\x01"'), "EN") == 0 and sn.tot(_fz('Paimon "\x01"', "and"), "EN") == 0
    lb = "".join(chr(0x4E00 + (i % 200)) for i in range(qm.MAX_SEARCH_QUERY_CHARS))
    lm, pad = lb[:-1] + "吗", ("甲乙丙丁戊己庚辛" * 32 for _ in range(60))
    chs1: list[_DS] = [("无关长句", [lb]), f"前缀{lb}后缀", ("无关长注音", [lm]), lm, *pad]
    en_s = """the cat|the cat sat on mat|the cat sat on a very long soft woven mat near fireplace
the cat sat on a very long soft woven mat near one bright warm fireplace in mondstadt today"""
    with _tb(tmp_path / "f32", chs1, _docs(en_s)) as w:
        en_h, lg = w.q(_fz("the"), "EN").hits, w.sc(_fz(lb), lim=10)
        sc = [h.score for h in en_h]
        assert _pl(en_h, "doc_id") == [101, 102, 103, 104] and sc[0] > sc[1] > sc[2] > sc[3]
        assert _desc(lg, 1, 2, 3, 4) and lg[2] >= 1_000.0 and lg[3] < 500.0 and lg[4] < 200.0
    c2_s = """无关甲@法厄同的遗产|法厄同们全跳舞|无关乙@法尔伽|法杖与书卷|无关丙@风神本尊降临
即便是风神本尊降临|无关丁@风神之诗|风神之诗|无关戊@而且还很棒|而且还很自然地加入聊天了！
无关己@很节俭|非常节俭的人|而你很不错|无关庚@溯火而归的龙裔|而今安在|无关多词甲@星辰;大海;风神
星辰与大海还有风神本尊降临|Yaya ika! Mani ye!|（test）7.0影域列车ending|坎瑞亚与温迪
无关辛@雷电将军|本店将推出雷电将军周边|将军…将军…那个…|哈哈哈电将军|哈哈哈|雷…将军
风…神降临|风……神@风神|啊哈啊哈啊|甲乙丙丁戊己庚辛|甲乙丙丁戊己庚辛壬"""
    c2 = [*_docs(c2_s), *(f"普通填充文本编号{i}" for i in range(60))]
    with _tb(tmp_path / "chs_sub", c2) as w:
        sc, st = w.sc(_fz("法厄通")), w.sc(_fz("风神降临"))
        assert _desc(sc, 1, 2, 3, 4) and 50.0 <= sc[2] < sc[1] < 200.0 and sc[3] < 50.0
        assert _desc(st, 5, 6, 7, 8) and _rng(st, (5, 380.0, 450.0), (6, 350.0, 380.0))
        h1 = w.hs(_fz("雷店将军"))
        h1s = {k: v.score for k, v in h1.items()}
        assert _desc(h1s, 21, 22, 23) and _hl(h1[22]) == ["雷", "将军"]
        assert _rng(h1s, (21, 230.0, 300.0), (22, 200.0, 230.0), (23, 50.0, 150.0))
        hl_r = """纳电将军\t22\t200\t230\t电将军||雷电将君\t22\t200\t230\t雷电将
哈哈店将军\t24\t200\t230\t哈哈,将军||雷电将军\t26\t200\t230\t雷,将军
风神降临\t27\t350\t380\t风,神降临||甲乙丙癸戊己庚辛\t30\t200\t230\t甲乙丙,戊己庚辛"""
        for q, did, lo, hi, exp in _rows(hl_r):
            h = w.hs(_fz(q))[int(did)]
            assert float(lo) <= h.score < float(hi) and _hl(h) == exp.split(",")
        assert w.sc(_fz("哈哈哈风"))[25] < 150.0 and _hl(w.hs(_fz("风神"))[28]) == ["风", "神"]
        assert 50.0 <= w.sc(_fz("甲乙丙癸戊己庚辛壬"))[31] < 200.0
        assert _hl(w.hs(_fz("风啊哈啊"))[29]) == ["啊哈啊哈啊"]
        pt, mt = w.sc(_fz("而且还很节俭。")), w.sc(_fz("星辰 大海 风神降临"))
        assert _desc(pt, 9, 10, 11, 12, 13, 14, 15) and pt[12] >= 50.0
        assert max(pt[13], pt[14]) < 50.0 and mt[17] > mt[16] and w.sc(_fz("ending"))[19] >= 1_000.0
        assert 50.0 <= st[8] < st[7] < 200.0 and w.sc(_fz("kanruiya")) == w.sc(_fz("wendi")) == {}
    en_s2 = """unrelated stem@glide|glide across the sky|unrelated typo@glade|glade across the sky
gli lid idi din ing tokens|unrelated single@Dragonborn Who Braved the Flame|Dragonspine
Sky-ripping Dragon Spine|Schemes Beneath the Dragon's Spine|Archon's Rival|unrelated archon@Archon
Archon wrath|The Archon met Traveler's friend yesterday|unrelated lore@Khaenri'ah|Khaenri'ah falls
Khaenri'an relic|Wooden shields|Walked away slowly|Hidden treasures nearby
Mastery Talisman: Frugality|Mondstadt
A very long chronicle discussing old tales of Mondstadt in great detail today|dragon door gold
Text Mapping ID|Yes, Chosen of Dragons. I would hear your answer.@Dragonborn Who Braved the Flame"""
    en_d = [*_docs(en_s2), *(f"filler sentence number {i}" for i in range(60))]
    with _tb(tmp_path / "en_sub", [], en_d) as w:
        sc, ds = w.sc(_fz("gliding"), "EN"), w.sc(_fz("dragon-spine"), "EN")
        tds, lore = w.hs(_fz("drgon-spine"), "EN", lim=10), w.sc(_fz("Khaenr'ah"), "EN")
        mst = w.sc(_fz("Mondstat"), "EN")
        assert _desc(sc, 101, 102, 103, 104) and 105 not in sc
        assert _rng(sc, (101, 530.0, 600.0), (102, 500.0, 530.0))
        assert _rng(sc, (103, 380.0, 450.0), (104, 350.0, 380.0))
        assert ds[107] > ds[108] and ds[107] > ds[109] and 106 not in ds
        assert _rng(ds, (107, 800.0, 1_000.0)) and {108, 109} <= set(tds) and 106 not in tds
        assert _hl(tds[108]) == ["Dragon", "Spine"] and _rng(mst, (122, 350.0, 380.0))
        assert {108, 109} <= set(w.sc(_fz("dragon's_spine"), "EN")) and mst[121] > mst[122]
        for poss in ("Archon's", "Archon\u2019s"):
            pos = w.sc(_fz(poss), "EN")
            assert pos[110] > 7_000.0 and _desc(pos, 110, 111, 112, 113)
            assert _rng(pos, (111, 530.0, 600.0), (112, 500.0, 530.0))
        assert 114 in lore and 115 in lore and 116 not in lore and lore[114] > lore[115]
        assert _hl(w.hs(_fz("Khaeri'ah"), "EN", lim=10)[115]) == ["Khaenri", "ah"]
        t_r = """dragonspne\t107||archns\t112||sheilds\t117||wakled\t118
treasres\t119||frugelity\t120"""
        assert all(int(did) in w.sc(_fz(q), "EN") for q, did in _rows(t_r))
        assert 123 not in w.sc(_fz("doing"), "EN") and 123 not in w.sc(_fz("being"), "EN")
        assert _hl(w.hs(_fz("text_map"), "EN", lim=5)[124]) == ["Text", "Mapping"]
        rb = w.hs(_fz("Dragonborn Who Braved the Flame"), "EN", lim=5)[125]
        assert rb.text_highlights == [] and len(rb.ruby_highlights) == 1
    lq = "普通" + "".join(chr(0x4E10 + i) for i in range(99))
    ce_s = f"""星光闪烁|行走在路上|把书给我|哈|我已等待你许久，「受龙所选者」。
受龙所选者，啊，受龙所选者啊…|PhatomSamurai|(test)查看alpha长钉|3.5蕈兽2期TASK|风神降临在监牢
即便是风神本尊降临|风之神之降临|我已等待你许久，「受龙所选者」。@溯火而归的龙裔
普通|普通{"杂" * 40}|普通{"杂" * 160}|无关或甲@星辰|星辰闪烁|星辰与大海"""
    ce = [*_docs(ce_s), *(f"填充句子编号{i}" for i in range(60))]
    with _tb(tmp_path / "chs_edge", ce) as w:
        star, br, qm_ = w.sc(_fz("星星")), w.sc(_fz("「受龙所选者」")), w.sc(_fz('"风神" 降临'))
        assert star[1] < 50.0 and 2 not in star and 3 not in w.sc(_fz("爸爸"))
        assert w.sc(_fz("哈哈哈"))[4] < 50.0 and br[5] > br[6] and br[5] >= 1_000.0
        assert _rng(br, (6, 800.0, 1_000.0)) and w.sc(_fz("HP")) == {}
        assert 9 not in w.sc(_fz("ATK")) and qm_[10] > qm_[11] and qm_[10] >= 3_500.0
        assert _hl(w.hs(_fz("风神降临"))[12]) == ["风", "神", "降临"]
        rb = w.hs(_fz("龙裔"), lim=10)[13]
        assert rb.text_highlights == [] and _rhl(rb) == [(0, ["龙裔"])]
        assert _desc(w.sc(_fz(lq)), 14, 15, 16) and _desc(w.sc(_fz("星辰 大海", "or")), 19, 17, 18)
    dt_f = "1\t旧的法厄同记录\th||2\t新的无关文本||3\t旧的法杖与书卷\th||4\t新的法杖与书卷"
    tr_f = "1\tk1\th||2\tk1||3\tk2\th||4\tk2"
    with _open(_qb(tmp_path / "cl_fz", ("7.1", "7.2"), dt_f, tr_f, "k1\t2\t1||k2\t4\t3")) as w:
        mod = w.q(_fz("法厄通"), cl="modified")
        assert _pl(mod.hits, "doc_id") == [2, 4]
        assert 50.0 <= mod.hits[0].score < 200.0 and mod.hits[1].score < 50.0
    chs_b = ["风", "风风", "法厄同", "法甲厄乙", "厄法同"]
    en_b = _docs("""a|aa|aba|\u0391\u03a1\u0397\u03a3
\u039f\u0394\u03a5\u03a3\u03a3\u0395\u03a5\u03a3|A\u03a3B|host text@Archon Badge
host text@archon badge|host text@Archon Badge Secret|A|AA|bAb""")
    with _tb(tmp_path / "edge_b", chs_b, en_b) as w:
        c1, e1, ecs = w.sc(_ex("风")), w.sc(_ex("a"), "EN"), w.sc(_ex("A", cs=True), "EN")
        cfz = w.sc(_fz("法厄通"))
        assert c1[1] >= 10_000.0 and _rng(c1, (2, 6_000.0, 10_000.0)) and e1[101] >= 10_000.0
        assert _rng(e1, (102, 6_000.0, 10_000.0), (103, 6_000.0, 10_000.0))
        assert ecs[110] >= 10_000.0 and _rng(ecs, (111, 6_000.0, 10_000.0), (112, 1_000.0, 6_000.0))
        assert not ({101, 102, 103} & set(ecs)) and cfz[3] >= 50.0 and max(cfz[4], cfz[5]) < 50.0
        for t, exp in _rows("\u03a3\t104,105,106||\u039f\u0394\u03a5\u03a3\t105||A\u03a3\t106"):
            assert set(w.ids(_ex(t, cs=True), "EN")) == {int(x) for x in exp.split(",")}
        assert w.ids(_ex(_and("Archon", excl=["Secret"]), cs=True), "EN") == [107]
        assert set(w.ids(_ex(_and("Archon", excl=["secret"]), cs=True), "EN")) == {107, 109}
    et = qm.ExactTerm

    def nest(depth: int, *, excl: bool = False) -> qm.ExactExpr:
        n: qm.ExactExpr = et(text="wind")
        for _ in range(depth - 1):
            n = qm.ExactAnd(clauses=[n])
        return _and("wind", excl=[n]) if excl else n

    w, tl = _rb_s, "a" * (qm.MAX_SEARCH_QUERY_CHARS + 1)
    at32 = _and(*(f"t{i}" for i in range(28)), excl=[f"e{i}" for i in range(4)])
    assert w.tot(_ex(at32), "EN") == 0 and w.tot(_ex(nest(qm.MAX_EXACT_DEPTH)), "EN") >= 1
    assert w.tot(_ex(nest(qm.MAX_EXACT_DEPTH - 1, excl=True)), "EN") == 0
    ot = _and(*(f"t{i}" for i in range(qm.MAX_EXACT_TERMS + 1)))
    oe = _and(*(f"t{i}" for i in range(qm.MAX_EXACT_TERMS - 2)), excl=[f"e{i}" for i in range(3)])
    b1 = (qm.ExactAnd(clauses=[]), qm.ExactOr(clauses=[]), et(text=""), et(text="   \t\n"))
    b2 = (_and("wind", excl=["  "]), et(text=tl), _and("wind", excl=[tl]), ot, oe)
    b3 = (nest(qm.MAX_EXACT_DEPTH + 1), nest(qm.MAX_EXACT_DEPTH, excl=True), nest(40))
    for bad in (*b1, *b2, *b3):
        _ve(w.q, _ex(bad), "EN")
    dt_s = """1\tOld HP shield\tE,h||2\tNew barrier\tE||3\tOld hp draft\tE,h
4\tNew HP shield deprecated\tE||5\tAlpha HP\tE,7.1||6\tZeta HP longer line\tE"""
    tr_s = "1\tk1\tE,h||2\tk1\tE||3\tk2\tE,h||4\tk2\tE||5\tk3\tE,7.1\t7.1-7.2||6\tk4\tE"
    cl_s = "k1\t2\t1\tE||k2\t4\t3\tE||k4\t6\t\tE"
    with _open(_qb(tmp_path / "ex_cl", ("7.1", "7.2"), dt_s, tr_s, cl_s)) as w2:
        cs_hp = _ex("HP", cs=True)
        nw, od = w2.ids(cs_hp, "EN", sort="newest"), w2.ids(cs_hp, "EN", sort="oldest")
        assert len(nw) == 3 and nw[-1] == 5 and len(od) == 3 and od[0] == 5
        s_r = "length_asc\t5,6,4||length_desc\t4,6,5||alpha_asc\t5,4,6||alpha_desc\t6,4,5"
        for sr, es in _rows(s_r):
            assert w2.ids(cs_hp, "EN", sort=sr) == [int(x) for x in es.split(",")]
        pg = w2.q(cs_hp, "EN", sort="alpha_asc", lim=1, off=1)
        rp_ = w2.q(cs_hp, "EN", sort="relevance", lim=1, off=1)
        assert (pg.total, _pl(pg.hits, "doc_id"), rp_.total, len(rp_.hits)) == (3, [4], 3, 1)
        mod = w2.q(_ex(_and("HP", excl=["deprecated"]), cs=True), "EN", cl="modified")
        hit = mod.hits[0]
        assert mod.total == 1 and hit.doc_id == 2 and isinstance(hit.change, qm.ModifiedChange)
        assert (hit.change.old_doc_id, hit.text_highlights) == (1, [])
        assert _hl("Old HP shield", hit.change.old_text_highlights) == ["HP"]
        assert w2.ids(cs_hp, "EN", cl="modified", sort="alpha_asc") == [2, 4]
        cl_all = w2.q(cs_hp, "EN", cl="all")
        ov = w2.q(cs_hp, "EN", fsk="pair", fmin="7.2", rk=["none"], lim=1, off=1)
        assert cl_all.total == 3 and set(_pl(cl_all.hits, "doc_id")) == {2, 4, 6}
        assert (ov.total, len(ov.hits)) == (2, 1) and w2.tot(cs_hp, "EN", lim=0) == 3
        assert w2.tot(cs_hp, "EN", fsk="pair", fmin="7.2", rk=["none"], lim=0) == 2
    t, d, ex = w.s.text, w.s.dialogue, w.s.excel
    bc, bl, k, gd = "DEV", "JP", str(fx.TM_STABLE_RUBY), "global_dialog"
    _vk(QueryLimits, "|".join(f"{f}=-1" for f in _LIMIT_FIELDS))
    dk_b = "lim=-1|off=-1|ck=added|cl=added,ck=modified|cl=added,old=2|cl=all,ck=added,old=2"
    _vk(w.dk, f"{dk_b}|lim=101|lim=~|off=501|ch={bc}|loc={bl}|cl=all,ck=removed", 1)
    with _open(w.s.bundle_dir, QueryLimits(max_search_offset=50)) as o50:
        bads = f"""spk=安柏,rid={fx.NPC_AMBER}|cid={_MQ_CID},chap={_CH_ID}|chap={_CH_ID},act={_ACT}|
spk=   |rid=   |cid=  |xl=  |spk=安柏,xl={_XL}|xl={_XL},rk=[dialogue]|
xl={_XL},rk=[excel;none]|off=51|fmin=7.2,fmax=7.1|fmin=bad"""
        _vk(o50.q, bads.replace("\n", ""), _fz("蒙德"))
    for txt, loc in (("风" * 256, "CHS"), ("a" * 256, "EN")):
        assert w.tot(_ex(txt), loc) == 0 and w.tot(_fz(txt), loc) == 0
    for txt in ("", "   \t\n ", "风" * 257, "a" * 257, " " * 257):
        _ve(w.q, _fz(txt))
        _ve(w.q, _ex(txt))
    defaults, unbounded = QueryLimits(), QueryLimits.unbounded()
    lim_k = """max_search_limit max_search_offset max_search_key_limit max_doc_keys_limit
max_doc_keys_offset max_collection_limit max_pool_radius max_excel_limit
excel_full_threshold max_autocomplete_limit"""
    lim_v = (100, 50_000, 5, 100, 500, 50, 25, 500, 5_000, 20)
    u0 = QueryLimits.unbounded(excel_full_threshold=0)
    res, at_cap, dk_cap = w.q(), w.q(off=50_000), w.dk(1, off=500)
    assert qm.MAX_AUTOCOMPLETE_QUERY_CHARS == 128 and w.s.limits == defaults
    assert msgspec.structs.asdict(defaults) == fx.row(lim_k, lim_v)
    assert all(getattr(unbounded, f) is None for f in _LIMIT_FIELDS if f != "excel_full_threshold")
    assert (unbounded.excel_full_threshold, u0.excel_full_threshold) == (5_000, 0)
    assert (at_cap.offset, at_cap.hits) == (50_000, []) and _ck(dk_cap, offset=500, keys=[])
    assert w.dk(1, lim=100).limit == 100 and _ck(res, limit=20, offset=0, key_limit=5)
    _vk(w.q, f"lim=-1|off=-1|klim=-1|lim=101|lim=~|off=50001|klim=6|klim=~|ch={bc}|loc={bl}")
    _vk(w.q, "srcs=[BAD]|srcs=[BAD],cl=modified|cl=bogus|fsk=bogus|rk=[bogus]|sort=bogus")
    _vk(d, f"get_pool_page:limit=51/limit=~|get_redacted_talks_page:channel={bc}", gd)
    _vk(d, "get_redacted_talks_page:limit=51/limit=~/offset=-1/secondary_locale=CHS", gd)
    _ve(d.get_pool_page, "quest:999999", limit=51)
    _ve(d.get_pool_window, gd, 60003, radius=26)
    _ve(d.get_pool_window, gd, 1, locale=bl)
    _vk(d.autocomplete_speakers, f"locale=EN,limit=21|locale=EN,limit=~|locale={bl}", "Amber")
    _vk(d.autocomplete_collections, f"limit=21|limit=~|locale={bl}|kind=quests,limit=0", "风")
    _vk(ex.autocomplete_files, f"limit=21|limit=~|channel={bc}", "Custom")
    with _open(w.s.bundle_dir, unbounded) as uw:
        ud, ux, ku = uw.s.dialogue, uw.s.excel, {"lim": None, "klim": None}
        all_b, comp = uw.q(**ku), uw.q(spk="安柏", chap=_CH_ID, **ku)
        assert _ck(all_b, limit=None, key_limit=None) and uw.s.limits == unbounded
        assert len(all_b.hits) == all_b.total > 0 and len(uw.q(off=1, **ku).hits) == all_b.total - 1
        assert len(comp.hits) == comp.total > 0 and ud.autocomplete_collections("风", limit=None)
        for cl_v in ("added", "modified", "all"):
            r1, r2 = uw.q(cl=cl_v, **ku), uw.q(_fz("蒙德"), cl=cl_v, **ku)
            assert len(r1.hits) == r1.total and len(r2.hits) == r2.total
        d0 = all_b.hits[0].doc_id
        all_k, deep_k = uw.dk(d0, lim=None), uw.dk(d0, off=501, lim=10)
        pa, pz = ud.get_pool_page(gd, limit=None), ud.get_pool_page(gd, limit=0)
        wide, fx_all = ud.get_pool_window(gd, 60003, radius=500), ux.get_file(_XL, limit=None)
        assert _xlw(fx_all) == (False, 1, fx_all.total_lines) and all_k.limit is None
        assert len(all_k.keys) == all_k.total and ux.autocomplete_files("Custom", limit=None)
        assert (deep_k.offset, deep_k.keys) == (501, []) and len(wide.conversations) == 2
        assert _ck(pa, limit=None, offset=0, total_conversations=2) and len(pa.conversations) == 2
        assert _ck(pz, limit=0, conversations=[], total_conversations=2) and wide.radius == 500
        assert _xlw(ux.get_file(_XL, start_line=2, limit=None)) == (True, 2, fx_all.total_lines)
        assert ud.autocomplete_speakers("Amber", locale="EN", limit=None)
    _vk(d, f"list_collections:locale={bl}/kind=quests|list_chapters:locale={bl}/quest_family=XX")
    _vk(d, f"list_activities:locale={bl}|changelog:locale={bl}/change_kind=removed/kind=quests")
    _vk(d, f"changelog_added_speakers:locale={bl}/quest_family=XX")
    _vk(ex, f"list_files:channel={bc}/locale={bl}|changelog:channel={bc}/locale={bl}")
    ex_s = f"get_file:limit=501/limit=~/channel={bc}/locale={bl}|get_diff:channel={bc}/locale={bl}"
    _vk(ex, ex_s, _XL)
    _vk(w, f"lk:lc={bl}/m={bc}|hi:c={bc}/lc={bl}", k)
    dm_r = f"""get_collection\t{_MQ_CID}\tquest:999999999||get_chapter\t{_CH_ID}\t999999999
get_collection_content\t{_MQ_CID}\tquest:999999999||get_quest_tag\tAQ\tNONEXISTENT_QUEST_TAG
get_pool_page\t{gd}\tmissing_pool:999999999||get_redacted_talks_page\t{gd}\tmissing_pool:999999999
get_conversation\tquest:1/talk:1\tquest:999999999/talk:1||get_activity\t{_ACT}\t999999999"""
    for m, ok_a, bad_a in _rows(dm_r):
        _ve(getattr(d, m), int(ok_a) if ok_a.isdigit() else ok_a, locale=bl)
        ar(KeyError, getattr(d, m), int(bad_a) if bad_a.isdigit() else bad_a)
    sz, dkz = w.q(lim=0), w.dk(w.h0(lim=1).doc_id, lim=0)
    assert sz.hits == [] and sz.total > 0 and dkz.keys == [] and dkz.total > 0
    pk = {"talk_type", "global_dialog", "reminder"}
    p0 = next(c for c in d.list_collections() if c.kind in pk and c.conversation_count > 0)
    pz = d.get_pool_page(p0.collection_id, limit=0)
    assert pz.conversations == [] and pz.total_conversations == p0.conversation_count
    ar(KeyError, d.get_pool_window, p0.collection_id, 999_999_999)
    dl_k = str(fx.TM_SHARED_DIALOGUE)
    lres, rd_k = w.lk(f" {dl_k} ", sec="EN"), w.h0(srcs=["Readable"], lim=1).keys[0].text_key
    h, k0 = lres.hits[0], lres.hits[0].keys[0]
    assert _ck(lres, query=None, sort="newest", limit=None, offset=0, key_limit=1, total=1)
    assert _ck(h, score=0.0, total_key_count=1, text_source="TextMap") and len(h.keys) == 1
    assert lres.secondary_locale == "EN" and _ck(h, text_highlights=[], ruby_highlights=[])
    assert k0.text_key == dl_k and k0.dialogue_refs and k0.secondary is not None
    assert k0.secondary.readable_title is None
    assert _ck(k0.dialogue_refs[0], "speaker_id override_speaker_id title_speaker_id")
    assert w.lk(str(fx.TM_SHARED_EXCEL), "EN", "TextMap").hits[0].keys[0].excel_refs
    rd_r, rd_e = w.lk(rd_k, "CHS", "Readable", sec="EN"), w.lk(rd_k, "EN", "Readable")
    rk0, re_t = rd_r.hits[0].keys[0], rd_e.hits[0].keys[0].readable_title
    assert (rd_r.total, rd_r.hits[0].text_source) == (1, "Readable") and rk0.readable_title
    assert rk0.secondary is not None and rk0.secondary.readable_title == re_t is not None
    mh, sub_k = w.h0(cl="modified", lim=1), w.h0(srcs=["Subtitle"], lim=1).keys[0].text_key
    mk_, ms_ = mh.keys[0].text_key, mh.text_source
    cur, hist = w.lk(mk_, "CHS", ms_), w.lk(mk_, "CHS", ms_, m="H")
    br, miss = w.lk(dl_k, m="B"), w.lk("999999999999")
    sub_r, hs = w.lk(sub_k, "CHS", "Subtitle"), w.hi(f" {dl_k} ")
    assert cur.total == 1 and hist.total >= 2 and hist.hits[0].doc_id == cur.hits[0].doc_id
    assert hist.hits[0].in_latest_rel and br.total == 1 and br.hits[0].keys[0].dialogue_refs == []
    assert (miss.total, miss.hits) == (0, []) and hs.text_key == dl_k and hs.entries
    assert (sub_r.total, sub_r.hits[0].text_source) == (1, "Subtitle") and w.lk(k).hits[0].rubies
    for a in (("",), ("   ",), (dl_k, "CHS", "BAD")):
        _ve(w.lk, *a)
    _ve(w.hi, dl_k, "CHS", "BAD")
    _ve(w.hi, "   ")
    _ve(w.q, qm.FuzzyQuery(text="风", operator=cast("qm.QueryOperator", "and".upper())))
    _ve(ex.get_diff, "ItemExcelConfigData", change_kind="bogus")
    bd: list[object] = ["风"]
    for q_ in (cast("qm.TextQuery", bd[0]), qm.ExactQuery(expr=cast("qm.ExactExpr", bd[0]))):
        ar(TypeError, t.search, _REQ(locale="CHS", query=q_))
    dt_x = """1\t文本碰撞\tb||2\t书籍碰撞\tR,b||3\t字幕碰撞\tS,b||4\t旧版历史\th
5\t仅测试服\tB||11\tShared EN text\tE,b"""
    tr_x = """1\tsame_key\tba||2\tsame_key\tR,ba||3\tsame_key\tS,ba||4\thist_key\th
1\thist_key||5\thist_key\tB||11\thist_key\tE,ba"""
    xr_x = "same_key\tItemExcelConfigData\t1"
    with _open(_qb(tmp_path / "lk_edge", ("7.1", "7.2", "7.2.50"), dt_x, tr_x, "", xr_x)) as w2:
        cr, rh = w2.lk("same_key"), w2.lk("hist_key", m="H")
        bh = w2.lk("hist_key", m="BH", sec="EN")
        s0 = bh.hits[0].keys[0].secondary
        assert _pl(cr.hits, "text_source") == ["Readable", "Subtitle", "TextMap"]
        assert (cr.hits[0].keys[0].excel_refs, cr.hits[1].keys[0].excel_refs) == ([], [])
        assert _pl(cr.hits[2].keys[0].excel_refs, "filename") == ["ItemExcelConfigData"]
        assert _pl(rh.hits, "doc_id") == [1, 4] and _pl(bh.hits, "doc_id") == [5, 1, 4]
        assert bh.secondary_locale == "EN" and s0 is not None and s0.text == "Shared EN text"
        s1 = bh.hits[1].keys[0].secondary
        assert (
            s1 is not None and s1.text == "Shared EN text" and bh.hits[2].keys[0].secondary is None
        )


def test_speaker_name_filter_dedup_metadata_and_chapter_merge(tmp_path: Path) -> None:
    cid, rt = "anecdote:77", "TALK_ROLE_NPC"
    vc, rv = bm.SpeakerVariantCount, qm.ResolvedSpeakerVariant
    vs = ((1, 2, ((3, 1), (5, 1)), ((6, 1),)), (2, 1, ((4, 1),), ((7, 1),)), (8, 1, (), ()))
    dk, dls = "ov_id title_id role_type role_id", list[dm.DialogueLineRecord]()
    for r in _rows("1\t1\t3\t6\t101||2\t1\t5\t\t101||3\t2\t4\t7\t102||4\t8\t\t\t103"):
        n, o_, t_ = int(r[0]), int(r[2]) if r[2] else None, int(r[3]) if r[3] else None
        kw = fx.row(dk, (o_, t_, rt, r[4]))
        dls.append(dfx.dline(n, 1, cid, n - 1, 9 + n, f"10{n}", n, 10 + n, int(r[1]), **kw))
    sp_r = """1\t守卫\tGuard\tTALK_ROLE_NPC\t101\t2\t0\t0
2\t卫兵\tGuard\tREMINDER,TALK_ROLE_NPC\t102\t1\t0\t0||3\t？？？\t???\t\t\t0\t2\t0
4\t「？？？」\t???\t\t\t0\t1\t0||5\t保安\tGuard\t\t\t0\t1\t0||6\t称号甲\tTitle\t\t\t0\t0\t1
7\t称号乙\tTitle\t\t\t0\t0\t1||8\t仅中文\t\tTALK_ROLE_NPC\t103\t1\t0\t0"""
    sk, spks = "roles role_ids lines ov title", list[dm.SpeakerRecord]()
    for i, c, e, rs, ri, ln, ov, tl in _rows(sp_r):
        rs_, ri_ = tuple(rs.split(",")) if rs else (), (int(ri),) if ri else ()
        spks.append(dfx.spk(int(i), c, e, **fx.row(sk, (rs_, ri_, int(ln), int(ov), int(tl)))))
    v1, v2 = (vc(speaker_id=3, line_count=1),), (vc(speaker_id=6, line_count=1),)
    okw = {"override_variants": v1, "title_variants": v2}
    cols1 = [
        dfx.coll(cid, "anecdote", "守卫巡逻", "Guard Patrol", sort_order=77, source_id=77, lines=4),
        dfx.coll("quest:1", "quest", "一", "One", family="AQ", sort_order=1, source_id=1, lines=2),
        dfx.coll("quest:2", "quest", "二", "Two", family="AQ", sort_order=2, source_id=2),
    ]
    qr, qk = dm.QuestRecord, "quest_id collection_id chapter_id chapter_seq_idx"
    mq = [_mc(qr, qk, (i, f"quest:{i}", 10, i - 1)) for i in (1, 2)]
    cscs = [dfx.csc(f"quest:{i}", i, 3 - i, **okw) for i in (1, 2)]
    clsp: list[dm.DialogueChangelogSpeakerRecord] = []
    for s_, c, o, t_ in vs:
        ovt = tuple(vc(speaker_id=x, line_count=y) for x, y in o)
        tvt = tuple(vc(speaker_id=x, line_count=y) for x, y in t_)
        cscs.append(dfx.csc(cid, s_, c, override_variants=ovt, title_variants=tvt))
        kw_v = {"override_variants": ovt, "title_variants": tvt}
        clsp.append(dfx.cl_spk(cid, s_, new_chs=c, new_en=c, **kw_v))
    cv = [dfx.conv(1, f"{cid}/talk:1", cid, talk_id=1, lines=4)]
    clc = [dfx.cl_coll(cid, True, new_chs=4, new_en=4)]
    m_ch = [dfx.chap(10, "AQ", "章节", "Chapter", quests=2, convs=2, lines=3)]
    dl_k = """speakers chapters collections quests conversations dialogue_lines
collection_speaker_counts changelog_collections changelog_speakers"""
    dlg = dfx.dlg_result("7.2", **fx.row(dl_k, (spks, m_ch, cols1, mq, cv, dls, cscs, clc, clsp)))
    dt_s = """1\t守卫台词甲||2\t守卫台词乙||3\t卫兵台词丙||4\t仅中文台词||11\tGuard line one\tE
12\tGuard line two\tE||13\tGuard line three\tE||14\tUntranslated speaker line\tE
15\tOld guard line\tE,h"""
    tr_s = """1\t101||2\t102||3\t103||4\t104||11\t101\tE||12\t102\tE||13\t103\tE||14\t104\tE
15\t103\tE,h"""
    cl_ms = "101\t11\t\tE||103\t13\t15\tE"
    with _open(_qb(tmp_path / "merged_spk", ("7.1", "7.2"), dt_s, tr_s, cl_ms, dlg=dlg)) as w:
        d = w.s.dialogue
        egk = "name talk_role_types talk_role_ids line_count override_line_count title_line_count"
        eg = _mc(qm.SpeakerSummary, egk, ("Guard", ["REMINDER", rt], [101, 102], 3, 1, 0))
        ac_e = partial(d.autocomplete_speakers, locale="EN")
        assert all(ac_e(q) == [eg] for q in ("Guard", "101", "102"))
        assert ac_e("103") == [] and not hasattr(eg, "speaker_id")
        assert (w.tot(None, "EN", spk="guard"), w.tot(None, "EN", spk="guard", cid=cid)) == (3, 3)
        s1 = _pl(w.q(_ex("Guard line"), "EN", spk="guard").hits, "score")
        assert s1 == _pl(w.q(_ex("Guard line"), "EN").hits, "score")
        assert (w.tot(spk="保安"), w.tot(None, "EN", spk="title")) == (1, 2)
        assert [w.tot(None, "EN", spk="guard", cl=c) for c in ("added", "all")] == [1, 2]
        mod_old, chs_one = w.q(_ex("Old guard"), "EN", spk="guard", cl="modified"), w.q(spk="卫兵")
        unk, dk_m = w.q(None, "EN", spk="NoSuchSpeaker"), w.dk(13, loc="EN", spk="Nobody")
        assert (mod_old.total, mod_old.hits[0].doc_id) == (1, 13)
        assert (chs_one.total, chs_one.hits[0].text) == (1, "卫兵台词丙")
        assert (unk.total, unk.hits, dk_m.total, dk_m.keys) == (0, [], 0, [])
        assert w.dk(13, loc="EN", spk="GUARD").total == w.dk(13, loc=None, spk="guard").total == 1
        ov_v, tl_v = [rv(name="???", line_count=2)], [rv(name="Title", line_count=2)]
        cbk = "name line_count override_variants title_variants"
        clbk = "name new_line_count override_variants title_variants"
        exp_cb = _mc(qm.CollectionSpeakerBreakdown, cbk, ("Guard", 3, ov_v, tl_v))
        exp_clb = _mc(qm.ChangelogSpeakerBreakdown, clbk, ("Guard", 3, ov_v, tl_v))
        assert d.get_collection(cid, locale="EN").speakers == [exp_cb]
        assert d.get_chapter(10, locale="EN").speakers == [exp_cb]
        assert d.changelog_added_speakers(locale="EN") == [exp_clb]
        cl_en, cl_chs = d.changelog(locale="EN"), d.changelog()
        cen, cchs = d.get_collection_content(cid, locale="EN"), d.get_collection_content(cid)
        e0, fc = cl_en.entries[0], qm.FlatCollectionContent
        assert len(cl_en.entries) == 1 and isinstance(e0, qm.DialogueChangelogEntry)
        assert _ck(e0, new_line_count=4, modified_line_count=0, modified_speakers=[])
        assert e0.added_speakers == [qm.SpeakerLineCount(name="Guard", line_count=3)]
        assert _ck(cl_chs.entries[0], modified_line_count=0, modified_speakers=[])
        assert isinstance(cen, fc) and isinstance(cchs, fc)
        le, lc = cen.conversations[0].lines, cchs.conversations[0].lines
        r4, r2 = (w.lk(k, "EN").hits[0].keys[0].dialogue_refs[0] for k in ("104", "102"))
        assert _ck(le[0], "speaker_id override_speaker_id title_speaker_id line_id")
        assert _ck(le[0], speaker_name="Guard", override_speaker_name="???")
        assert le[0].title_speaker_name == "Title" and le[3].speaker_name is None is r4.speaker_name
        assert _ck(le[1], speaker_name="Guard", override_speaker_name=None)
        assert _ck(lc[1], speaker_name="守卫", override_speaker_name="保安")
        assert _ck(r2, "conversation_id line_id", speaker_name="Guard", override_speaker_name=None)
    col_r = """quest:101\tquest\tAQ\t101\t101\t风中序曲\tWind Prelude
quest:200\tquest\tWQ\t200\t200\t风之独立任务\tWind Standalone Quest
activity_talk:2001\tactivity_talk\t\t2001\t2001\t有集合活动\tBacked Activity
anecdote:30\tanecdote\t\t30\t30\t风之轶闻\tWind Anecdote
global_dialog\tglobal_dialog\t\t999\t\t全局对话\tGlobal Dialog
talk_type:FREE\ttalk_type\t\t997\t\t自由对话\tFree Talk
reminder\treminder\t\t998\t\t提示语音\tReminder"""
    cols = []
    for ci, k, qf, o, si, tc, te in _rows(col_r):
        kw_c = fx.row("family sort_order source_id", (qf or None, int(o), int(si) if si else None))
        cols.append(dfx.coll(ci, cast("qm.CollectionKind", k), tc, te, **kw_c))
    a_r = ((2001, "有集合活动", "Backed Activity"), (2002, "纯链接活动", "Link Only Activity"))
    acts = [dm.ActivityRecord(activity_id=i, name_chs=c, name_en=e) for i, c, e in a_r]
    l_r = ((2001, "activity_talk", "activity_talk:2001"), (2002, "chapter", "10"))
    alr = dm.ActivityLinkRecord
    links = [alr(activity_id=i, target_kind=tk, target_id=ti) for i, tk, ti in l_r]
    qs = [_mc(qr, qk, (101, "quest:101", 10, 0)), qr(quest_id=200, collection_id="quest:200")]
    v = ("CHAPTER_STYLE_TYPE_AQ", 10, ("蒙德", "Mondstadt"), ("第一章", "Chapter I"))
    ch_rec = [dfx.chap(10, "AQ", "风起之地", "Land of Wind", **fx.row("style group_id img num", v))]
    dk2 = "chapters activities activity_links collections quests"
    dlg2 = dfx.dlg_result("7.2", **fx.row(dk2, (ch_rec, acts, links, cols, qs)))
    with _open(qb(tmp_path / "meta", ("7.2",), [dt(1, "占位")], [tr(1, "1")], dlg=dlg2)) as w:
        d = w.s.dialogue
        ace = partial(d.autocomplete_collections, locale="EN")
        gc = partial(d.get_collection, locale="EN")
        q101, q200, ch = gc("quest:101"), gc("quest:200"), d.get_chapter(10, locale="EN")
        assert (q101.collection.title, q101.is_bounded) == ("Wind Prelude", True)
        assert _pl(q101.activities, "activity_id") == [2002] and q101.chapter is not None
        assert _ck(q101.chapter, chapter_id=10, title="Land of Wind", image_title="Mondstadt")
        assert (q200.collection.quest_family, q200.chapter) == ("WQ", None)
        assert _ck(ch.chapter, title="Land of Wind", num="Chapter I")
        assert (_pl(ch.quests, "quest_id"), _pl(ch.activities, "activity_id")) == ([101], [2002])
        c_r = """anecdote:30\tEN\tanecdote\t1\tWind Anecdote
global_dialog\tEN\tglobal_dialog\t0\tGlobal Dialog||reminder\tCHS\treminder\t0\t提示语音
talk_type:FREE\tCHS\ttalk_type\t0\t自由对话"""
        for c_i, loc, kd, bd, tl in _rows(c_r):
            r = d.get_collection(c_i, locale=cast("_L", loc))
            assert (r.collection.kind, r.is_bounded, r.collection.title) == (kd, bd == "1", tl)
        ab, al = d.get_activity(2001, locale="EN"), d.get_activity(2002, locale="EN")
        assert ab.direct_talks is not None and ab.direct_talks.collection_id == "activity_talk:2001"
        assert al.direct_talks is None and _pl(al.chapters, "chapter_id") == [10]
        got_w = {(h.match_kind, h.source_id, h.collection_id) for h in ace("Wind", kind="quest")}
        assert got_w == {("collection", 101, "quest:101"), ("collection", 200, "quest:200")}
        assert _pl(ace("Wind", kind="quest", quest_family="AQ"), "source_id") == [101]
        assert _pl(ace("Wind", kind="quest", quest_family="WQ"), "source_id") == [200]
        assert _pl(ace("Mondstadt"), "chapter_id") == [10] and ace("Chapter I")[0].chapter_id == 10
        q_r = "quest:200\tquest:200||200\tquest:200||quest:101\tquest:101||101\tquest:101"
        for q_s, ecid in (*_rows(q_r), ["activity_talk:2001", "activity_talk:2001"]):
            assert _ck(ace(q_s)[0], match_kind="collection", collection_id=ecid)
        ac_a, at0 = ace("Backed"), ace("Backed", kind="activity_talk")[0]
        assert len(ac_a) == 1 and _ck(ac_a[0], match_kind="activity", activity_id=2001)
        assert ac_a[0].direct_collection_id == "activity_talk:2001"
        assert (ace("chapter:10")[0].chapter_id, ace("activity:2001")[0].activity_id) == (10, 2001)
        assert _ck(at0, match_kind="collection", collection_id="activity_talk:2001")


def test_temporal_scopes_bilingual_subtitle_carryover_and_excel_spans(
    _rb_s: _W, tmp_path: Path
) -> None:
    vr = qm.VersionSpanRange
    vs: tuple[fx.VersionSpec, ...] = (
        ("0.9", True, False),
        ("7.1", True, True),
        ("7.2", True, True),
        ("7.2.50", True, False),
    )

    def _d(
        did: int, txt: str, mask: int, loc: _L = "CHS", src: _S = "TextMap"
    ) -> bm.DistinctTextRow:
        rel_bit = 1 << 2
        beta_bit = (1 << 2) if src == "Subtitle" else (1 << 3)
        return dt(
            did,
            txt,
            loc,
            src,
            mask=mask,
            rel=bool(mask & rel_bit),
            beta=bool(mask & beta_bit),
            hr=bool(mask & 0b0111),
        )

    def _r(did: int, key: str, mask: int, loc: _L = "CHS", src: _S = "TextMap") -> bm.TextRecordRow:
        rel_bit = 1 << 2
        beta_bit = (1 << 2) if src == "Subtitle" else (1 << 3)
        return tr(
            did,
            key,
            loc,
            src,
            mask=mask,
            rel=bool(mask & rel_bit),
            beta=bool(mask & beta_bit),
            hr=bool(mask & 0b0111),
        )

    dts = [
        _d(1, "共享持久文案", 0b1111),
        _d(2, "三测绝版文案", 0b0001),
        _d(3, "正式服在测试服被移除", 0b0110),
        _d(4, "继承过场字幕", 0b0110, src="Subtitle"),
        _d(5, "已删除旧字幕", 0b0010, src="Subtitle"),
        _d(6, "测试服新增文案", 0b1000),
        _d(7, "跨版本中文", 0b0111),
        _d(8, "平局中文", 0b0110),
        _d(9, "测试服隔离中文", 0b1010),
        _d(10, "七点二新表文本", 0b0100),
        _d(102, "CBT3 retired EN", 0b0001, loc="EN"),
        _d(107, "Short overlap EN", 0b0001, loc="EN"),
        _d(108, "Long overlap EN", 0b0110, loc="EN"),
        _d(109, "Tie retired EN", 0b0010, loc="EN"),
        _d(110, "Tie live EN", 0b0100, loc="EN"),
        _d(111, "Beta only EN", 0b1000, loc="EN"),
    ]
    trs = [
        _r(1, "k_persist_dl", 0b1111),
        _r(1, "k_persist_xl", 0b1111),
        _r(1, "k_rotated", 0b0011),
        _r(2, "k_cbt3", 0b0001),
        _r(3, "k_rel_only_val", 0b0110),
        _r(4, "k_sub_carry", 0b0110, src="Subtitle"),
        _r(5, "k_sub_old", 0b0010, src="Subtitle"),
        _r(6, "k_beta_new", 0b1000),
        _r(7, "k_bilingual_ov", 0b0111),
        _r(8, "k_bilingual_tie", 0b0110),
        _r(9, "k_bilingual_beta_iso", 0b1010),
        _r(10, "k_v72_xl", 0b0100),
        _r(102, "k_cbt3", 0b0001, loc="EN"),
        _r(107, "k_bilingual_ov", 0b0001, loc="EN"),
        _r(108, "k_bilingual_ov", 0b0110, loc="EN"),
        _r(109, "k_bilingual_tie", 0b0010, loc="EN"),
        _r(110, "k_bilingual_tie", 0b0100, loc="EN"),
        _r(111, "k_bilingual_beta_iso", 0b1000, loc="EN"),
    ]
    payload = [{"id": 1, "aTextMapHash": "k_persist_xl", "bTextMapHash": "k_v72_xl"}]
    raw_xl = xl_loc.format_canonical_excel_json(payload)
    xl_lines = raw_xl.decode("utf-8").splitlines()
    lh = [
        (i, k)
        for i, ln in enumerate(xl_lines, 1)
        for k in ("k_persist_xl", "k_v72_xl")
        if f'"{k}"' in ln
    ]
    fn_xl = "EraSpanExcelConfigData"
    ef_row = bm.ExcelFileRow(
        file_id=1,
        filename=fn_xl,
        in_rel=True,
        in_beta=True,
        line_count_rel=len(xl_lines),
        line_count_beta=len(xl_lines),
        hash_count_rel=len(lh),
        hash_count_beta=len(lh),
        version_mask=0b1110,
        record_count_rel=1,
        record_count_beta=1,
        byte_size_rel=len(raw_xl),
        byte_size_beta=len(raw_xl),
    )
    ec_rows = [
        bm.ExcelFileContentRow(
            filename=fn_xl,
            channel=ch,
            line_count=len(xl_lines),
            byte_size=len(raw_xl),
            content_zstd=xl_loc.compress_excel_bytes(raw_xl),
            line_hashes_zstd=xl_loc.encode_line_hashes(lh),
        )
        for ch in ("REL", "BETA")
    ]
    ed_row = bm.ExcelDiffRow(
        channel="REL",
        locale="CHS",
        filename=fn_xl,
        change_kind="modified",
        added_records=1,
        removed_records=0,
        modified_records=0,
    )
    xrs = [xref("k_persist_xl", fn_xl, beta=True, line=lh[0][0], cnt=1)]
    xrs.append(xref("k_v72_xl", fn_xl, beta=False, line=lh[1][0], cnt=1))
    dlg = dfx.dlg_result(
        speakers=[dfx.spk(1, "派蒙", "Paimon", lines=1)],
        collections=[dfx.coll("reminder", "reminder", "提示", "Reminder", sort_order=1, lines=1)],
        conversations=[dfx.conv(1, "reminder/1", "reminder", source_kind="reminder", lines=1)],
        dialogue_lines=[dfx.dline(1, 1, "reminder", 0, 1, "k_persist_dl", 1, None, 1)],
    )
    bdir = qb(
        tmp_path / "temporal",
        vs,
        dts,
        trs,
        dlg=dlg,
        xrefs=xrs,
        ef=[ef_row],
        ec=ec_rows,
        ed=[ed_row],
    )
    with _open(bdir) as w:
        rel_rem = w.q(sc="removed", sec="EN")
        assert (rel_rem.scope, rel_rem.as_of_version) == ("removed", None)
        assert set(_pl(rel_rem.hits, "doc_id")) == {2, 5, 9}
        h2 = next(h for h in rel_rem.hits if h.doc_id == 2)
        assert _ck(
            h2,
            value_first_seen="0.9",
            value_last_seen="0.9",
            value_span_ranges=[vr(start_seq=0, end_seq=0)],
        )
        assert h2.keys[0].secondary is not None and h2.keys[0].secondary.doc_id == 102
        assert h2.keys[0].secondary.span_ranges == [vr(start_seq=0, end_seq=0)]
        h9_rel = next(h for h in rel_rem.hits if h.doc_id == 9)
        assert h9_rel.value_last_seen == "7.1" and h9_rel.keys[0].secondary is None

        beta_rem = w.q(ch="BETA", sc="removed", sec="EN")
        assert set(_pl(beta_rem.hits, "doc_id")) == {2, 3, 5, 7, 8, 10}
        assert 4 not in _pl(beta_rem.hits, "doc_id")
        h3 = next(h for h in beta_rem.hits if h.doc_id == 3)
        assert (h3.in_latest_rel, h3.in_latest_beta, h3.value_last_seen) == (True, False, "7.2")
        h7_rm = next(h for h in beta_rem.hits if h.doc_id == 7)
        assert h7_rm.keys[0].secondary is not None and h7_rm.keys[0].secondary.doc_id == 108

        beta_lat = w.q(ch="BETA", sc="latest")
        assert set(_pl(beta_lat.hits, "doc_id")) == {1, 4, 6, 9}
        h4 = next(h for h in beta_lat.hits if h.doc_id == 4)
        assert (h4.in_latest_rel, h4.in_latest_beta) == (True, True)
        bp_71 = w.q(ch="BETA", sc="latest", fsk="pair", fmin="7.1", fmax="7.1")
        assert set(_pl(bp_71.hits, "doc_id")) == {4, 9}
        bp_b = w.q(ch="BETA", sc="latest", fsk="pair", fmin="7.2.50", fmax="7.2.50")
        assert _pl(bp_b.hits, "doc_id") == [6]

        sn09 = w.q(sc="snapshot", as_of="0.9", sec="EN")
        assert (sn09.scope, sn09.as_of_version) == ("snapshot", "0.9")
        assert set(_pl(sn09.hits, "doc_id")) == {1, 2, 7}
        h7_09 = next(h for h in sn09.hits if h.doc_id == 7)
        assert h7_09.keys[0].secondary is not None and h7_09.keys[0].secondary.doc_id == 107

        sn71 = w.q(sc="snapshot", as_of="7.1", sec="EN")
        assert set(_pl(sn71.hits, "doc_id")) == {1, 3, 4, 5, 7, 8, 9}
        h1_71 = next(h for h in sn71.hits if h.doc_id == 1)
        assert (h1_71.value_last_seen, h1_71.value_span_ranges) == (
            "7.2",
            [vr(start_seq=0, end_seq=2)],
        )
        kmap = {k.text_key: k for k in h1_71.keys}
        assert set(kmap) == {"k_persist_dl", "k_persist_xl", "k_rotated"}
        assert len(kmap["k_persist_dl"].dialogue_refs) == 1
        assert len(kmap["k_persist_xl"].excel_refs) == 1
        assert kmap["k_rotated"].dialogue_refs == [] and kmap["k_rotated"].excel_refs == []
        h7_71 = next(h for h in sn71.hits if h.doc_id == 7)
        assert h7_71.keys[0].secondary is not None and h7_71.keys[0].secondary.doc_id == 108

        sn_b = w.q(ch="BETA", sc="snapshot", as_of="7.2.50", sec="EN")
        assert set(_pl(sn_b.hits, "doc_id")) == {1, 6, 9}
        h1_b = next(h for h in sn_b.hits if h.doc_id == 1)
        assert (h1_b.value_last_seen, h1_b.value_span_ranges) == (
            "7.2.50",
            [vr(start_seq=0, end_seq=3)],
        )
        h9_b = next(h for h in sn_b.hits if h.doc_id == 9)
        assert h9_b.keys[0].secondary is not None and h9_b.keys[0].secondary.doc_id == 111

        sn_pair = w.q(sc="snapshot", as_of="7.1", fsk="pair", fmin="0.9", fmax="0.9")
        assert set(_pl(sn_pair.hits, "doc_id")) == {1, 7}

        all_rel = w.q(sc="all", sec="EN")
        h8_rel = next(h for h in all_rel.hits if h.doc_id == 8)
        assert h8_rel.keys[0].secondary is not None and h8_rel.keys[0].secondary.doc_id == 110
        all_b = w.q(ch="BETA", sc="all", sec="EN")
        h9_ab = next(h for h in all_b.hits if h.doc_id == 9)
        assert h9_ab.keys[0].secondary is not None and h9_ab.keys[0].secondary.doc_id == 111

        assert _pl(w.q(sc="removed", lmin="0.9", lmax="0.9").hits, "doc_id") == [2]
        assert set(_pl(w.q(sc="removed", lmin="7.1", lmax="7.1").hits, "doc_id")) == {5, 9}
        ls_rel72 = set(_pl(w.q(sc="all", lmin="7.2", lmax="7.2").hits, "doc_id"))
        assert {1, 3, 4, 7, 8, 10} == ls_rel72
        ls_beta72 = set(_pl(w.q(ch="BETA", sc="all", lmin="7.2", lmax="7.2").hits, "doc_id"))
        assert ls_beta72 == {3, 4, 7, 8, 10}
        ls_pair = w.q(sc="all", fsk="pair", fmin="0.9", fmax="0.9", lmin="7.2", lmax="7.2")
        assert set(_pl(ls_pair.hits, "doc_id")) == {1, 7}

        assert w.dk(1, sc="removed").total == 0
        assert w.dk(2, sc="removed", lmin="7.1").total == 0
        assert w.dk(2, sc="removed", lmin="0.9", lmax="0.9").total == 1
        assert set(_tks(w.dk(1, sc="snapshot", as_of="7.1").keys)) == {
            "k_persist_dl",
            "k_persist_xl",
            "k_rotated",
        }
        assert w.lk("k_cbt3", scope="removed", sec="EN").total == 1
        assert w.lk("k_rotated", scope="removed").total == 0
        lk_09 = w.lk("k_bilingual_ov", scope="snapshot", as_of="0.9", sec="EN")
        assert lk_09.total == 1 and lk_09.hits[0].keys[0].secondary is not None
        assert lk_09.hits[0].keys[0].secondary.doc_id == 107

        hist_ov = w.hi("k_bilingual_ov")
        assert hist_ov.entries[0].span_ranges == [vr(start_seq=0, end_seq=2)]
        assert hist_ov.entries[0].value_span_ranges == [vr(start_seq=0, end_seq=2)]

        bad_q = (
            "sc=snapshot|sc=latest,as_of=7.2|sc=all,as_of=7.2|sc=removed,as_of=7.2|"
            "sc=snapshot,as_of=7.2.50|sc=snapshot,as_of=9.9|sc=all,cl=added|"
            "sc=removed,cl=modified|sc=snapshot,as_of=7.2,cl=all|"
            "sc=latest,lmin=0.9|sc=snapshot,as_of=7.1,lmax=7.2|sc=removed,lmin=7.2,lmax=7.1|"
            f"sc=snapshot,as_of=7.1,rk=[excel]|sc=snapshot,as_of=7.1,xl={fn_xl}|"
            "sc=snapshot,as_of=7.1,spk=派蒙|sc=snapshot,as_of=7.1,rid=1|"
            "sc=snapshot,as_of=7.1,cid=reminder|sc=snapshot,as_of=7.1,chap=1|"
            "sc=snapshot,as_of=7.1,act=1|sc=removed,rk=[none]|"
            f"sc=removed,xl={fn_xl}|sc=removed,spk=派蒙"
        )
        _vk(w.q, bad_q)
        _vk(w.dk, "sc=snapshot|sc=removed,rk=[excel]|sc=snapshot,as_of=7.1,spk=派蒙", 1)
        _ve(w.lk, "k_cbt3", scope="snapshot")
        _ve(w.lk, "k_cbt3", scope="latest", as_of="7.2")

        ex = w.s.excel
        ef_rel = ex.list_files(channel="REL").files[0]
        ef_beta = ex.list_files(channel="BETA").files[0]
        assert _ck(
            ef_rel,
            first_seen="7.1",
            first_seen_seq=1,
            version_spans="7.1-7.2",
            span_ranges=[vr(start_seq=1, end_seq=2)],
        )
        assert _ck(
            ef_beta,
            first_seen="7.1",
            first_seen_seq=1,
            version_spans="7.1-7.2.50",
            span_ranges=[vr(start_seq=1, end_seq=3)],
        )
        gf_rel = ex.get_file(fn_xl, channel="REL")
        gr_rel = ex.get_records(fn_xl, channel="REL")
        gd_rel = ex.get_diff(fn_xl, channel="REL")
        for view in (gf_rel, gr_rel, gd_rel):
            assert _ck(
                view,
                first_seen="7.1",
                first_seen_seq=1,
                version_spans="7.1-7.2",
                span_ranges=[vr(start_seq=1, end_seq=2)],
            )
        an_fn, an_lns, an_ks, an_tx, an_seqs = ex.get_file_annotations(fn_xl, channel="REL")
        assert (an_fn, len(an_lns), an_ks) == (fn_xl, 2, ["k_persist_xl", "k_v72_xl"])
        assert an_tx == {"k_persist_xl": "共享持久文案", "k_v72_xl": "七点二新表文本"}
        assert an_seqs == {"k_persist_xl": 0, "k_v72_xl": 2}

    cbt3_r = _rb_s.q(sc="snapshot", as_of="0.9", sec="EN")
    assert cbt3_r.total >= 2
    old_bk = next(h for h in cbt3_r.hits if h.text == "三测旧书正文")
    assert old_bk.keys[0].secondary is not None and old_bk.keys[0].secondary.text == "CBT3 old book"
    rel_rm = _rb_s.q(sc="removed", sec="EN")
    assert any(
        h.text == "三测旧书正文"
        and h.keys[0].secondary is not None
        and h.keys[0].secondary.text == "CBT3 old book"
        for h in rel_rm.hits
    )
