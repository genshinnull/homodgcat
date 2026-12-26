from __future__ import annotations

import codecs
import logging
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from pathlib import Path
from typing import NoReturn

import msgspec
import pytest
import tantivy

from homodgcat import query as query_mod
from homodgcat.bundle import models as bundle_models
from homodgcat.bundle.manifest import read_sqlite_stats
from homodgcat.config.loader import load_substitutions
from homodgcat.core import diff as diff_mod
from homodgcat.core import excel_localize as excel_loc
from homodgcat.core import logging as log_mod
from homodgcat.core.types import Channel, Locale, TextSource
from homodgcat.core.version import Version, encode_version, parse_version
from homodgcat.dialogue import models as dialogue_models
from homodgcat.pipeline import builder as builder_mod
from homodgcat.pipeline import checks as checks_mod
from homodgcat.pipeline import sqlite_writer as sqlite_writer_mod
from homodgcat.schemas.models import DOCUMENT_TABLE, LOCALIZATION_TABLE, WEAPON_TABLE
from homodgcat.sources.git_reader import GitSnapshotReader, batch_tree_object_sizes
from homodgcat.sources.timeline import load_timeline
from homodgcat.text import excel as tx_excel
from homodgcat.text import extractors as tx_ext
from homodgcat.text import metadata as tx_meta
from homodgcat.text.aggregator import (
    ChunkMerger,
    SourceDeltaCache,
    TextAggregator,
    finalize_from_chunk,
)
from homodgcat.text.changelog import build_changelogs
from homodgcat.text.models import TextBootData, TextPipelineResult
from homodgcat.text.pipeline import run_text_pipeline

from . import _fixtures as fx

_M = 1_000_000
type _StrMap = Mapping[str, str]
type _BundlePair = tuple[Path, bundle_models.Manifest]
type _Cap = pytest.LogCaptureFixture
type _MonkeyPatch = pytest.MonkeyPatch
type _Workspace = fx.SyntheticWorkspace
type _NormFn = Callable[[_StrMap], tuple[list[tuple[str, str]], dict[str, str]]]
_DIFF_KINDS = (diff_mod.DiffReplaceBlock, diff_mod.DiffDeleteBlock, diff_mod.DiffInsertBlock)
_DLG_SKIP = {"version", "previous_version"}
_DLG_EMPTY: dict[str, object] = {
    f.name: []
    for f in msgspec.structs.fields(dialogue_models.DialogueBuildResult)
    if f.name not in _DLG_SKIP
}


def _rows[T: msgspec.Struct](
    cls: type[T], rows: Sequence[tuple[object, ...]], **fix: object
) -> list[T]:
    names = [f.name for f in msgspec.structs.fields(cls) if f.name not in fix]
    return [msgspec.convert(fix | dict(zip(names[: len(r)], r, strict=True)), cls) for r in rows]


def _r(k: str, *vs: int) -> list[dict[str, int]]:
    return [{k: v} for v in vs]


def _s(k: str, a: int, step: int, n: int) -> list[dict[str, int]]:
    return [{k: a + i * step} for i in range(n)]


def _bad32(k: str, v0: int) -> list[dict[str, int]]:
    return _r(k, v0, 500 * _M + 2, 1500 * _M + 3, 2500 * _M + 4, 3500 * _M + 5)


def _fail(exc: BaseException) -> Callable[..., NoReturn]:
    def _boom(*_a: object, **_kw: object) -> NoReturn:
        raise exc

    return _boom


def _has_log(cap: _Cap, lvl: int, pfx: str, *parts: str) -> bool:
    recs = [r.message for r in cap.records if r.levelno == lvl and r.message.startswith(pfx)]
    return any(all(p in m for p in parts) for m in recs)


def _has_diff(blocks: Sequence[object]) -> bool:
    return any(isinstance(b, _DIFF_KINDS) for b in blocks)


def _search(s: query_mod.BundleSearcher, **kw: object) -> query_mod.SearchResponse:
    return s.text.search(
        msgspec.convert({"locale": "CHS", "limit": 50, **kw}, query_mod.SearchRequest)
    )


def _identity_norm(changed: _StrMap) -> tuple[list[tuple[str, str]], dict[str, str]]:
    return [(k, changed[k]) for k in sorted(changed) if changed[k]], {}


def _delta(
    agg: TextAggregator,
    i: int,
    ver: Version,
    tm: _StrMap,
    prev: SourceDeltaCache | None,
    fn: _NormFn = _identity_norm,
    rd: _StrMap | None = None,
    sub: _StrMap | None = None,
) -> SourceDeltaCache:
    return agg.add_locale_snapshot_with_raw_textmap(
        version=ver,
        seq_idx=i,
        bit_idx=i,
        locale="CHS",
        raw_textmap=tm,
        prev_textmap_cache=prev,
        normalize_textmap=fn,
        raw_readable=rd,
        raw_subtitle=sub,
    )


def _mini_text(entries: Sequence[tuple[int, str, str]], ver: str = "7.2") -> TextPipelineResult:
    c = encode_version(ver)
    fl: dict[str, object] = {"locale": "CHS", "text_source": "TextMap", "in_latest_rel": True}
    fl |= {"in_latest_beta": False, "has_rel": True}
    vs = _rows(bundle_models.VersionRow, [(c, ver, "REL", 0, True, False, False)])
    dts = _rows(bundle_models.DistinctTextRow, [(d, t, "", c) for d, _, t in entries], **fl)
    trs = _rows(bundle_models.TextRecordRow, [(d, k, c, ver, ver) for d, k, _ in entries], **fl)
    return fx.make_text_pipeline_result(
        versions=vs, distinct_texts=dts, text_records=trs, latest_rel_code=c
    )


def _build_mini(res: TextPipelineResult, out: Path) -> None:
    builder_mod.build_bundle_from_pipeline_result(res, out, heap_size=15_000_000, num_threads=1)


def test_compiled_bundles_timeline_and_effective_latest(
    compiled_bundle_rel_beta: _BundlePair, compiled_bundle_rel_only: _BundlePair
) -> None:
    rb_dir, rb_m = compiled_bundle_rel_beta
    ro_dir, ro_m = compiled_bundle_rel_only
    rb_vers, _ = read_sqlite_stats(rb_dir / "data.sqlite")
    ro_vers, _ = read_sqlite_stats(ro_dir / "data.sqlite")
    assert [v.label for v in rb_vers] == ["0.9", "7.1", "7.2", "7.2.50", "7.2.51"]
    assert (rb_m.latest_rel, rb_m.previous_rel) == ("7.2", "7.1")
    assert (rb_m.latest_beta, rb_m.previous_beta_base) == ("7.2.51", "7.2.50")
    re, be = rb_m.effective_latest.rel, rb_m.effective_latest.beta
    assert (re.textmap, re.readable, re.subtitle) == ("7.2", "7.2", "7.2")
    assert be is not None and (be.textmap, be.readable, be.subtitle) == (
        "7.2.51",
        "7.2.50",
        "7.2.51",
    )
    assert [v.label for v in ro_vers] == ["0.9", "7.1", "7.2"]
    assert (ro_m.latest_rel, ro_m.previous_rel, ro_m.latest_beta) == ("7.2", "7.1", None)
    assert ro_m.previous_beta_base is None and ro_m.effective_latest.beta is None
    with query_mod.BundleSearcher(rb_dir, manifest_sha256=None) as s:
        assert s.manifest.latest_rel == "7.2"
        fq = query_mod.FuzzyQuery(text="测试服风之书内容")
        rd = _search(s, query=fq, channel="BETA", text_sources=["Readable"])
        hit = rd.hits[0]
        assert rd.total == 1 and hit.text == "测试服风之书内容"
        assert (hit.keys[0].text_key, hit.keys[0].version_spans) == ("BetaBook", "7.2.50")
    with query_mod.BundleSearcher(ro_dir, manifest_sha256=None) as ro_s:
        assert ro_s.manifest.latest_beta is None
        with pytest.raises(ValueError):
            _search(ro_s, channel="BETA")


def test_compiled_bundle_subtitles_normalization_titles_and_excel_refs(
    compiled_bundle_rel_beta: _BundlePair,
) -> None:
    with query_mod.BundleSearcher(compiled_bundle_rel_beta[0], manifest_sha256=None) as s:
        srt = _search(s, query=query_mod.FuzzyQuery(text="风起字幕正文"), text_sources=["Subtitle"])
        assert srt.total == 1 and srt.hits[0].keys[0].text_key == "Intro"
        eq = query_mod.ExactQuery(expr=query_mod.ExactTerm(text="应被SRT覆盖的旧字幕"))
        assert _search(s, query=eq, text_sources=["Subtitle"]).total == 0
        rich_k = str(fx.TM_RICH_NORMALIZE)
        c1: tuple[Locale, str] = ("CHS", "旅行者与流浪者和他/她按下E哥哥/妹妹")
        c2: tuple[Locale, str] = ("EN", "Traveler and Wanderer with he/she Press E Brother/Sister")
        for loc, exp in (c1, c2):
            h = s.text.history(locale=loc, text_source="TextMap", text_key=rich_k)
            assert [e.text for e in h.entries] == [exp]
        wpn = _search(
            s, query=query_mod.FuzzyQuery(text="天空之刃曾守护高塔"), text_sources=["Readable"]
        )
        wk = wpn.hits[0].keys[0]
        assert (wpn.total, wk.text_key, wk.readable_title) == (1, "WeaponSkyward", "天空之刃")
        en_q = query_mod.FuzzyQuery(text="guarded the spire")
        en_r = _search(s, locale="EN", query=en_q, text_sources=["Readable"])
        assert en_r.hits[0].keys[0].readable_title == "Skyward Blade"
        efiles = {f.filename for f in s.excel.list_files().files}
        assert "CustomItemExcelConfigData" in efiles
        assert not ({"ReminderExcelConfigData", "TalkExcelConfigData_Main"} & efiles)
        mq = query_mod.ExactQuery(expr=query_mod.ExactTerm(text="新版蒙德诗歌"))
        mod = _search(s, query=mq, ref_kinds=["excel"])
        mk = mod.hits[0].keys[0]
        assert mod.total == 1 and mk.text_key == str(fx.TM_MODIFIED)
        fn = "CustomItemExcelConfigData"
        refs = [r for r in mk.excel_refs if isinstance(r, query_mod.ExcelRef) and r.filename == fn]
        assert any(r.first_line > 0 and r.match_count >= 1 for r in refs)


def test_readable_title_precedence_exclusive_doc_and_equipment() -> None:
    p, items = "ART/UI/Readable", ((1, "BookWind"), (2, "WeaponSkyward"), (3, "BookExtra"))
    pc, pe = f"{p}/CHS", f"{p}/EN"
    locs = [
        {"id": i, "scPath": f"{pc}/{s}_CHS.txt", "enPath": f"{pe}/{s}_EN.txt"} for i, s in items
    ]
    d_in = ((100, [1, 3], 9001), (200, [1], 9002), (201, [2], 9003))
    docs = [{"id": d, "contentLocalizedIds": ids, "titleTextMapHash": h} for d, ids, h in d_in]
    wpn = [{"id": 11401, "nameTextMapHash": 9004, "storyId": 201}]
    reader = fx.MemoryReader({LOCALIZATION_TABLE: locs, DOCUMENT_TABLE: docs, WEAPON_TABLE: wpn})
    en_tm = {"9001": "Anthology Title", "9002": "Chronicle of Wind", "9003": "Armory Compendium"}
    chs_tm = {"9001": "合集标题", "9002": "风之史诗", "9003": "武器典籍", "9004": "天空之刃"}
    raw_tm: dict[Locale, dict[str, str]] = {"CHS": chs_tm, "EN": en_tm | {"9004": "Skyward Blade"}}
    fm, subs = fx.canonical_field_mapping("7.2", include_dialogue=False), fx.default_substitutions()
    titles = tx_meta.extract_readable_titles_for_snapshot(reader, fm, raw_tm, substitutions=subs)
    bw, ws, be = "BookWind", "WeaponSkyward", "BookExtra"
    exp_a: dict[tuple[str, Locale], tuple[str, str]] = {(bw, "CHS"): ("风之史诗", "document")}
    exp_a[(bw, "EN")] = ("Chronicle of Wind", "document")
    exp_a |= {(ws, "CHS"): ("天空之刃", "weapon"), (ws, "EN"): ("Skyward Blade", "weapon")}
    exp_a[(be, "CHS")] = ("合集标题", "document")
    assert {k: titles[k] for k in exp_a} == exp_a


def test_textmap_medium_merge_and_book155_supplementary_collision(caplog: _Cap) -> None:
    ex = tx_ext
    tm_d = {
        "TextMap/TextMapCHS.json": b'\xef\xbb\xbf{"1": "P1", "2": "Same", "3": "Primary"}',
        "TextMap/TextMapCHS_0.json": b'{"4": "Shard0"}',
        "TextMap/TextCHS_1.json": b'{"5": "ShortName"}',
        "TextMap/TextMap_MediumCHS.json": b'{"2": "Same", "3": "MedDiff", "6": "MedOnly"}',
        "TextMap/Text_MediumCHS_0.json": b'{"7": "MedShard", "8": null}',
        "TextMap/TextEN.json": b'{"10": "Base", "11": null}',
        "TextMap/TextMapEN_Medium.json": b'{"12": "AltMedEN"}',
    }
    tm_r = fx.MemoryReader(tm_d)
    with caplog.at_level(logging.WARNING):
        chs_tm = ex.extract_textmap(tm_r, "CHS", version_label="7.2")
    exp_chs = {"1": "P1", "2": "Same", "3": "Primary", "4": "Shard0", "5": "ShortName"}
    assert chs_tm == exp_chs | {"6": "MedOnly", "7": "MedShard"}
    msgs = [r.message for r in caplog.records]
    assert any("[7.2]" in m and "3" in m and "medium" in m.lower() for m in msgs)
    assert ex.extract_textmap(tm_r, "EN", version_label="7.2") == {"10": "Base", "12": "AltMedEN"}
    assert ex.parse_supplementary_readable_key("？？？ [Book155_EN (0)].txt", "EN") == "Book155"
    assert ex.parse_supplementary_readable_key("NoBrackets.txt", "EN") is None
    assert ex.strip_anime_book_header("<!-- LANG: EN | ID: Book155_EN -->\r\nBody") == "Body"
    assert ex.cjk_ratio("") == 0.0 and 0.4 < ex.cjk_ratio("你好ab") < 0.6
    hdr = "<!-- LANG: EN | ID: Book155_EN -->\n"
    s_d = {"EN/Thick Notebook [Book155_EN].txt": f"{hdr}这是一本厚厚的中文笔记本。"}
    s_d["EN/？？？ [Book155_EN (0)].txt"] = f"{hdr}This is an English notebook."
    s_d |= {"EN/Copy A [Book3_EN].txt": "Same English copy.\n"}
    s_d["EN/Copy B [Book3_EN (0)].txt"] = "Same English copy.\r\n "
    s_d |= {"CHS/A_Wrong [Book1_CHS].txt": "Accidental English text"}
    s_d["CHS/B_Right [Book1_CHS (0)].txt"] = "正确的中文内容"
    s_d["CHS/A_First [Book2_CHS].txt"] = "你好，世界！"
    s_d["CHS/B_Second [Book2_CHS (0)].txt"] = "再见世界。"
    supp = fx.MemoryReader(s_d)
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        en_rd = ex.extract_readable_supplementary(supp, "EN", version_label="7.2.54")
        chs_rd = ex.extract_readable_supplementary(supp, "CHS", version_label="7.2.54")
    assert en_rd == {"Book155": "This is an English notebook.", "Book3": "Same English copy.\n"}
    assert chs_rd == {"Book1": "正确的中文内容", "Book2": "再见世界。"}
    assert sum(r.levelno == logging.WARNING for r in caplog.records) == 1
    assert _has_log(caplog, logging.WARNING, "[7.2.54]", "Book2", "CHS/A_First [Book2_CHS].txt")
    for part in ("EN/Thick Notebook [Book155_EN].txt", "Book3", "Book1"):
        assert _has_log(caplog, logging.DEBUG, "[7.2.54]", part)


def test_readable_encoding_fallbacks_and_worker_logging(caplog: _Cap) -> None:
    dbg, wrn, ext_rd = logging.DEBUG, logging.WARNING, tx_ext.extract_readable_official
    utf16 = codecs.BOM_UTF16_LE + "Hello — world".encode("utf-16-le")
    cp_b, cp_s = b"don\x92t say \x93word\x97word\x94", "don\u2019t say \u201cword\u2014word\u201d"
    en_cases: list[tuple[str, bytes, str, str]] = [
        ("Book166", b"gemstone \xa1\xaa carved", "gemstone — carved", "gb18030"),
        ("Book168", b"Thanks \xa8\x80\xa8\x80", "Thanks ██", "gb18030"),
        ("Book171", b"course \x97 this", "course — this", "cp1252"),
        ("BookCp1252Adj", cp_b, cp_s, "cp1252"),
        ("BookUtf16", utf16, "Hello — world", "utf-16"),
        ("BookUtf8BomBad", b"\xef\xbb\xbfHello \xff", "Hello \ufffd", ""),
        ("BookBrokenUtf8", b"Hello \xe2\x80\x94 world \xff", "Hello — world \ufffd", ""),
        ("BookCorrupt", b"bad \x81 bytes", "bad \ufffd bytes", ""),
    ]
    en_f: dict[str, bytes] = {f"Readable/EN/{k}_EN.txt": raw for k, raw, _, _ in en_cases}
    en_f |= {"Readable/EN/Dup.txt": b"English A", "Readable/EN/Dup_EN.txt": b"English B"}
    en_f["Readable/EN/Clean.txt"] = "这是一段中文文本".encode()
    en_f["Readable/EN/Clean_EN.txt"] = b"Pure English text"
    with caplog.at_level(dbg):
        got_en = ext_rd(fx.MemoryReader(en_f), "EN", version_label="1.5")
    exp_en = {k: e for k, _, e, _ in en_cases} | {"Dup": "English A", "Clean": "Pure English text"}
    assert got_en == exp_en
    for k, _, _, enc in en_cases:
        lvl, tag = (dbg, "Decoded non-UTF-8") if enc else (wrn, "Invalid UTF-8 bytes in")
        assert _has_log(caplog, lvl, f"[1.5] {tag} Readable/EN/{k}_EN.txt", enc)
    assert _has_log(caplog, dbg, "[1.5] Official Readable collision", "Clean_EN.txt")
    assert _has_log(caplog, wrn, "[1.5] Official Readable collision", "Dup.txt")
    assert sum(r.levelno == wrn for r in caplog.records) == 4
    chs_d = {"Readable/CHS/BookGb_CHS.txt": "蒙德城的风".encode("gb18030")}
    chs_d["Readable/CHS/BookTruncUtf8_CHS.txt"] = b"\xe4\xbd\xa0\xe5\xa5"
    caplog.clear()
    with caplog.at_level(dbg):
        got_chs = ext_rd(fx.MemoryReader(chs_d), "CHS", version_label="1.5")
    assert got_chs == {"BookGb": "蒙德城的风", "BookTruncUtf8": "你\ufffd"}
    assert _has_log(caplog, dbg, "[1.5] Decoded non-UTF-8 Readable/CHS/BookGb_CHS.txt", "gb18030")
    assert _has_log(caplog, wrn, "[1.5] Invalid UTF-8 bytes in Readable/CHS/BookTruncUtf8_CHS.txt")
    hdr = b"1\n00:00:00,000 --> 00:00:01,000\n"
    sub_d = {"Subtitle/EN/Cut1.srt": hdr + b"Line A\n"}
    sub_d["Subtitle/EN/Cut1_EN.srt"] = hdr + b"Line B\n"
    caplog.clear()
    with caplog.at_level(wrn):
        got_s = tx_ext.extract_subtitle(fx.MemoryReader(sub_d), "EN", version_label="2.0")
    assert got_s == {"Cut1": "Line A"}
    assert _has_log(caplog, wrn, "[2.0] Subtitle key collision for (EN, Cut1)")
    caplog.clear()
    ps, ctx = tx_ext.parse_subtitle_srt, "Subtitle/EN/Cp.srt"
    with caplog.at_level(dbg):
        sub_s = ps(hdr + b"don\x92t go\n", context=ctx, locale="EN", version_label="2.0")
    assert sub_s == "don\u2019t go"
    assert _has_log(caplog, dbg, "[2.0] Decoded non-UTF-8 Subtitle/EN/Cp.srt", "cp1252")
    root = logging.getLogger(log_mod.ROOT_LOGGER_NAME)
    restore = log_mod.configure_logging(logging.NOTSET)
    try:
        assert log_mod.current_log_level() == dbg and not root.propagate
        assert len(root.handlers) == 1 and root.handlers[0].formatter is not None
        rec = logging.LogRecord("homodgcat.text.extractors", dbg, __file__, 1, "hello", (), None)
        assert root.handlers[0].formatter.format(rec) == "DEBUG homodgcat.text.extractors: hello"
    finally:
        restore()
    script = (
        "import logging,multiprocessing as m,concurrent.futures as f\n"
        "from homodgcat.core.logging import configure_worker_logging as c\n"
        "from homodgcat.text.extractors import parse_subtitle_srt as ps\n"
        "if __name__=='__main__':\n"
        " for l,t in ((logging.NOTSET,'notset'),(logging.ERROR,'err')):\n"
        "  with f.ProcessPoolExecutor(1,m.get_context('spawn'),c,(l,)) as pool:\n"
        "   for b,k in ((b'don\\x92t','dbg'),(b'bad \\x81','warn')):\n"
        "    pool.submit(ps,b,context=f'{k}-{t}',locale='EN',version_label='1.5').result()\n"
    )
    cmd = [sys.executable, "-c", script]
    err = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", check=True).stderr
    assert "DEBUG homodgcat.text.extractors: [1.5] Decoded non-UTF-8 dbg-notset" in err
    assert "WARNING homodgcat.text.extractors: [1.5] Invalid UTF-8 bytes in warn-notset" in err
    assert "dbg-err" not in err and "warn-err" not in err


def test_excel_ref_heuristics_and_readable_en_path_fallback() -> None:
    elig = tx_excel.eligible_excel_name
    assert elig("ExcelBinOutput/WeaponExcelConfigData.json") == "WeaponExcelConfigData"
    for p in ("DialogExcelConfigData", "TalkExcelConfigData_0", "Nested/Sub"):
        assert elig(f"ExcelBinOutput/{p}.json") is None
    assert elig("TextMap/TextMapEN.json") is None
    valid = {1, 2, 3, 100001, 200001, 200002, 200003, 300001, 300002, 300003}
    payload: list[dict[str, object]] = [
        {"id": 1, "flag": True, "singleTextMapHash": 100001, "obf": 200001, "arr": [300001, 0]},
        {"id": 2, "flag": True, "obf": 200002, "arr": [300002], "few": 1},
        {"id": 3, "flag": False, "obf": 200003, "arr": [300003, 999999], "few": 2},
    ]
    payload += [{"id": 4, "obf": 888888}, {"id": 5, "obf": 0}, {"id": 6}, {"id": 7}]
    matched = tx_excel.scan_excel_object_refs_detailed(payload, valid)[0]
    assert {"100001", "200001", "200002", "200003", "300001", "300002", "300003"} <= matched
    assert not ({"1", "2", "3"} & matched)
    assert tx_excel.scan_excel_object_refs_detailed({"r1": {"titleTextMapHash": 100001}}, valid)[
        0
    ] == {"100001"}
    loc = {"id": 201, "scPath": "ART/UI/Atlas/Icon", "enPath": "ART/UI/Readable/EN/OnlyEn_EN"}
    doc = {"id": 1, "contentLocalizedIds": [201], "titleTextMapHash": 5001}
    rd_r = fx.MemoryReader({LOCALIZATION_TABLE: [loc], DOCUMENT_TABLE: [doc]})
    fm = fx.canonical_field_mapping("7.2", include_dialogue=False)
    tm: dict[Locale, dict[str, str]] = {"CHS": {"5001": "书名"}, "EN": {"5001": "Title"}}
    got_t = tx_meta.extract_readable_titles_for_snapshot(rd_r, fm, tm)
    assert got_t[("OnlyEn", "EN")] == ("Title", "document")
    merged = tx_meta.merge_readable_titles({}, {("BetaBook", "EN"): ("Beta Title", "weapon")})
    assert merged[0].source_kind == "weapon" and merged[0].in_beta


_EX_LIST = [
    {"descTextMapHash": [1001, 9001, 9002, 9003, 9004]},
    {"tipTextMapHashList": [[1002], [9005, 9006, 9007]]},
    {"note_text_map_hash_list": [1003, 9008, 9009, 0]},
]
_OBF5 = _r("obf", 400 * _M + 1, 1500 * _M + 2, 2600 * _M + 3, 3700 * _M + 4, 900 * _M + 5)
_NEST = [{"items": [{"nested": [250 * _M + i * 130 * _M for i in range(24)]}]}]
_MIXED = _s("mixed", 1, 1, 49) + _r("mixed", 1500 * _M + 1, 2500 * _M + 2, 3500 * _M + 3)


@pytest.mark.parametrize(
    ("payload", "valid", "exp"),
    [
        (_EX_LIST, {1001, 1002, 1003}, None),
        (_r("obf", 200 * _M + 1, 400 * _M + 2), {200 * _M + 1, 400 * _M + 2}, None),
        (_s("obf", 150 * _M, 37 * _M, 100), {150 * _M, 187 * _M, 224 * _M}, None),
        (_s("obf", 200 * _M, 130 * _M, 30), {2150 * _M}, None),
        (_OBF5, {2600 * _M + 3}, None),
        (_r("obf", 1_352_868_596, 3_917_121_292), {3_917_121_292}, None),
        ([{"id": 1, "obf": 2_836_818_771}], {1, 2_836_818_771}, {2_836_818_771}),
        ({"id": 1, "obf": 251_510_305}, {251_510_305}, None),
        (_NEST, {1550 * _M}, None),
        (_s("id", 72141, 0, 20) + _s("id", 70000, 1, 500), {72141}, set()),
        (_s("groupId", 133_001_000, 1, 300), {133_001_123}, set()),
        (_bad32("audioHash", -1500 * _M - 1), {1500 * _M + 3, 2500 * _M + 4}, set()),
        (_bad32("pathHash", (1 << 32) + 99), {1500 * _M + 3, 2500 * _M + 4}, set()),
        (_MIXED, {2500 * _M + 2}, set()),
        (_s("dialogId", 4_015_142_100, 1, 25), {4_015_142_111}, set()),
        (_s("ts", 1600 * _M, 86_400, 25), {1_600_086_400}, set()),
        (_s("talkId", 100 * _M, 250 * _M, 7), {1100 * _M}, set()),
        ([{"id": 1, "dropId": 208_001_500}, *_s("id", 2, 1, 4)], {208_001_500}, set()),
        ([{"id": 1, "groupId": 133_711_120}], {133_711_120}, set()),
        ([{"id": 1, "ids": [250 * _M + 1, 450 * _M + 2]}], {250 * _M + 1}, set()),
    ],
)
def test_scan_excel_object_refs_uint32_and_false_positive_rejection(
    payload: object, valid: set[int], exp: set[int] | None
) -> None:
    expected = valid if exp is None else exp
    assert tx_excel.scan_excel_object_refs_detailed(payload, valid)[0] == {str(v) for v in expected}


def test_whitespace_only_skip_parity(compiled_bundle_rel_beta: _BundlePair, tmp_path: Path) -> None:
    ws_k = str(fx.TM_WHITESPACE)
    with query_mod.BundleSearcher(compiled_bundle_rel_beta[0], manifest_sha256=None) as s:
        assert not s.text.history(locale="CHS", text_source="TextMap", text_key=ws_k).entries
        browse = _search(s, first_seen_min="7.1", first_seen_max="7.1", limit=100)
        assert ws_k not in {k.text_key for h in browse.hits for k in h.keys}
        assert all(h.text.strip() for h in browse.hits)
    mini_out = tmp_path / "ws_parity_bundle"
    _build_mini(_mini_text([(1, ws_k, " \t\n\u3000\u00a0 "), (2, "200001", "蒙德晨风")]), mini_out)
    with query_mod.BundleSearcher(mini_out, manifest_sha256=None) as s:
        r1 = _search(s, first_seen_min="7.2", first_seen_max="7.2")
        r2 = _search(s, query=query_mod.FuzzyQuery(text="蒙德"))
        assert (r1.total, [h.doc_id for h in r1.hits]) == (1, [2])
        assert (r2.total, [h.doc_id for h in r2.hits]) == (1, [2])


def test_text_aggregator_source_aware_spans_and_delta_cache_parity() -> None:
    vers = [parse_version(v) for v in ("0.9", "7.1", "7.2", "7.2.50")]
    both = {"k_const": "不变文本", "k_gap": "间断文本"}
    tm_seq = [both, {"k_const": "不变文本"}, both, both]
    rd_seq: list[dict[str, str]] = [{"BookA": "书卷一"}] * 3 + [{}]
    sub_seq: list[dict[str, str]] = [{}] + [{"SubA": "字幕一"}] * 3
    codes = [v.code for v in vers]
    ref_agg = TextAggregator(capture_version_codes=codes, locales=("CHS",))
    for idx, (ver, tm, rd, sub) in enumerate(zip(vers, tm_seq, rd_seq, sub_seq, strict=True)):
        _delta(ref_agg, idx, ver, tm, None, _identity_norm, rd, sub)
    ref, calls = ref_agg.finalize(), []

    def _norm_tm(changed: _StrMap) -> tuple[list[tuple[str, str]], dict[str, str]]:
        keys = sorted(changed)
        calls.append(keys)
        return [(k, changed[k]) for k in keys], {}

    delta_agg, prev = TextAggregator(capture_version_codes=codes, locales=("CHS",)), None
    for idx, (ver, tm, rd, sub) in enumerate(zip(vers, tm_seq, rd_seq, sub_seq, strict=True)):
        prev = _delta(delta_agg, idx, ver, tm, prev, _norm_tm, rd, sub)
    delta = delta_agg.finalize()
    assert (delta.versions, delta.distinct_texts) == (ref.versions, ref.distinct_texts)
    assert delta.text_records == ref.text_records
    assert delta.captured_snapshots == ref.captured_snapshots
    assert calls == [["k_const", "k_gap"], ["BookA"], ["SubA"], ["k_gap"]]
    by_k = {(r.text_source, r.text_key): r for r in delta.text_records}
    exp = {("TextMap", "k_const"): ("0.9-7.2", "0.9-7.2.50")}
    exp[("TextMap", "k_gap")] = ("0.9, 7.2", "0.9, 7.2-7.2.50")
    exp[("Subtitle", "SubA")] = ("7.1-7.2", "7.1-7.2.50")
    exp[("Readable", "BookA")] = ("0.9-7.2", "0.9-7.2")
    assert {k: (r.spans_rel, r.spans_all) for k, r in by_k.items()} == exp
    assert by_k[("Readable", "BookA")].in_latest_beta
    assert delta.effective_latest_beta["Readable"] == encode_version("7.2")


def test_text_aggregator_chunked_export_merge_and_non_monotonic_guard() -> None:
    v1, v2, v3 = parse_version("7.1"), parse_version("7.2"), parse_version("7.2.50")
    agg_bad = TextAggregator()
    _delta(agg_bad, 0, v2, {}, None)
    with pytest.raises(ValueError):
        _delta(agg_bad, 1, v1, {}, None)
    s1 = (v1, {"1": "甲", "2": "共享"}, {"Book1": "卷一"})
    s2 = (v2, {"1": "乙", "2": "共享"}, {"Book1": "卷一"})
    snaps = [s1, s2, (v3, {"1": "甲", "9": "测"}, {})]
    cap = {v2.code, v3.code}
    seq, seq_prev = TextAggregator(capture_version_codes=cap, locales=("CHS",)), None
    for idx, (ver, tm, rd) in enumerate(snaps):
        seq_prev = _delta(seq, idx, ver, tm, seq_prev, _identity_norm, rd)
    seq_res, merged = seq.finalize(), TextAggregator(capture_version_codes=cap, locales=("CHS",))
    for start, end in ((0, 2), (2, 3)):
        local, prev = TextAggregator(capture_version_codes=cap, locales=("CHS",)), None
        for idx in range(start, end):
            ver, tm, rd = snaps[idx]
            prev = _delta(local, idx, ver, tm, prev, _identity_norm, rd)
        merged.merge_chunk(local.export_chunk("CHS"))
    ch = merged.finalize()
    assert (ch.distinct_texts, ch.text_records) == (seq_res.distinct_texts, seq_res.text_records)
    assert ch.captured_snapshots == seq_res.captured_snapshots


def test_run_text_pipeline_parallel_and_chunked_parity(synthetic_workspace: _Workspace) -> None:
    ws, subs, rp, sch = (
        synthetic_workspace,
        fx.default_substitutions(),
        run_text_pipeline,
        synthetic_workspace.schemas_dir,
    )
    with load_timeline(ws.sources_path, registry_path=ws.registry_path) as tl:
        runs = [rp(tl, substitutions=subs, schemas=sch, max_workers=w) for w in (1, 2, 4)]
    enc = msgspec.msgpack.encode
    assert enc(runs[1]) == enc(runs[0]) and enc(runs[2]) == enc(runs[0])


def test_text_history_and_changelogs(compiled_bundle_rel_beta: _BundlePair) -> None:
    bundle_dir, _ = compiled_bundle_rel_beta
    _, counts = read_sqlite_stats(bundle_dir / "data.sqlite")
    rc = counts.changelog["REL"]["CHS"]
    tm_add = rc["TextMap"]["added"]
    assert (tm_add.groups, tm_add.keys, rc["TextMap"]["modified"].groups) == (1, 1, 1)
    assert rc["Readable"]["modified"].groups == 1
    assert counts.excel_changelogs is not None
    tm_mod, tm_add_k, tm_beta_k = str(fx.TM_MODIFIED), str(fx.TM_ADDED_REL), str(fx.TM_ADDED_BETA)
    with query_mod.BundleSearcher(bundle_dir, manifest_sha256=None) as s:

        def _h(
            loc: Locale, src: TextSource, key: str, ch: Channel = "REL"
        ) -> query_mod.KeyHistoryResponse:
            return s.text.history(locale=loc, text_source=src, text_key=key, channel=ch)

        def _keys(hits: Sequence[query_mod.SearchHit], cls: type[object]) -> list[str]:
            return [k.text_key for h in hits if isinstance(h.change, cls) for k in h.keys]

        rel_h = _h("CHS", "TextMap", tm_mod, "REL")
        exp_r = [("7.2", "7.2"), ("7.1", "7.1")]
        assert [(e.pair_first_seen, e.version_spans) for e in rel_h.entries] == exp_r
        assert _has_diff(rel_h.entries[0].diff_from_prev) and rel_h.entries[1].diff_from_prev == []
        assert rel_h.entries[0].diff_from_prev == diff_mod.compute_diff_blocks(
            rel_h.entries[1].text, rel_h.entries[0].text, locale="CHS"
        )
        beta_h = _h("CHS", "TextMap", tm_mod, "BETA")
        exp_b = [(v, v) for v in ("7.2.51", "7.2.50", "7.2", "7.1")]
        assert [(e.pair_first_seen, e.version_spans) for e in beta_h.entries] == exp_b
        assert beta_h.entries[0].in_latest_beta and not beta_h.entries[0].in_latest_rel
        assert (
            all(_has_diff(e.diff_from_prev) for e in beta_h.entries[:-1])
            and beta_h.entries[-1].diff_from_prev == []
        )
        for idx in range(len(beta_h.entries) - 1):
            assert beta_h.entries[idx].diff_from_prev == diff_mod.compute_diff_blocks(
                beta_h.entries[idx + 1].text, beta_h.entries[idx].text, locale="CHS"
            )
        s_rel = _h("EN", "TextMap", str(fx.TM_STABLE_RUBY), "REL")
        s_beta = _h("EN", "TextMap", str(fx.TM_STABLE_RUBY), "BETA")
        assert len(s_rel.entries) == 1 and s_rel.entries[0].version_spans == "0.9-7.2"
        assert s_beta.entries[0].version_spans == "0.9-7.2.51"
        book_h = _h("EN", "Readable", "BookWind", "REL")
        assert [e.pair_first_seen for e in book_h.entries] == ["7.2", "7.1"]
        assert book_h.entries[1].diff_from_prev == []
        d1, rbc = book_h.entries[0].diff_from_prev, diff_mod.DiffReplaceBlock
        rb = [b for b in d1 if isinstance(b, rbc)]
        assert any(
            any(x.op == "delete" and "old" in x.text for x in b.segments)
            and any(x.op == "insert" and "new" in x.text for x in b.segments)
            for b in rb
        )
        rel_cl, mc, ac = (
            _search(s, changelog="all"),
            query_mod.ModifiedChange,
            query_mod.AddedChange,
        )
        assert (rel_cl.total, rel_cl.changelog, rel_cl.sort) == (3, "all", "newest")
        assert [type(h.change) for h in rel_cl.hits] == [mc, mc, ac]
        assert _keys(rel_cl.hits, ac) == [tm_add_k]
        m_hits = [h for h in rel_cl.hits if isinstance(h.change, mc)]
        mod_map = {(h.text_source, k.text_key): (h, k) for h in m_hits for k in h.keys}
        assert {("TextMap", tm_mod), ("Readable", "BookWind")} <= set(mod_map)
        refs = mod_map[("TextMap", tm_mod)][1].excel_refs
        assert any(r.filename == "CustomItemExcelConfigData" for r in refs)
        bk_h, bk_k = mod_map[("Readable", "BookWind")]
        assert bk_k.readable_title == "翠绿之影"
        assert isinstance(bk_h.change, mc) and _has_diff(bk_h.change.diff)
        beta_cl = _search(s, locale="EN", channel="BETA", changelog="all")
        assert _keys(beta_cl.hits, ac) == [tm_beta_k] and _keys(beta_cl.hits, mc) == [tm_mod]
        rd_only = _search(s, text_sources=["Readable"], changelog="modified")
        assert rd_only.total == 1 and rd_only.hits[0].keys[0].text_key == "BookWind"
        p1 = _search(s, changelog="modified", limit=1, offset=0)
        p2 = _search(s, changelog="modified", limit=1, offset=1)
        assert (p1.total, p2.total) == (2, 2)
        assert p1.hits[0].keys[0].text_key != p2.hits[0].keys[0].text_key


def test_build_bundle_staging_rollback_on_tantivy_failure(
    monkeypatch: _MonkeyPatch, tmp_path: Path
) -> None:
    text_res, out_dir = _mini_text([(1, "1", "占位文本")]), tmp_path / "rollback_bundle"
    _build_mini(text_res, out_dir)
    monkeypatch.setattr(
        builder_mod, "build_tantivy_indexes", _fail(RuntimeError("simulated tantivy boom"))
    )
    with pytest.raises(RuntimeError, match="simulated tantivy boom"):
        _build_mini(text_res, out_dir)
    assert (out_dir / "manifest.json").is_file() and not list(out_dir.parent.glob(".*.build.*"))


def test_build_bundle_pack_failure_rollback_and_stage_callbacks(
    synthetic_workspace: _Workspace, tmp_path: Path, monkeypatch: _MonkeyPatch
) -> None:
    ws = synthetic_workspace

    def _run(
        out: Path, s_out: Path | None = None, pack: Path | None = None
    ) -> list[tuple[int, int]]:
        st: list[tuple[int, int]] = []
        builder_mod.build_bundle(
            out_dir=out,
            sources_path=ws.sources_rel_only_path,
            registry_path=ws.registry_path,
            substitutions_path=ws.substitutions_path,
            schemas_dir=ws.schemas_dir,
            schemas_out_dir=s_out,
            pack_path=pack,
            heap_size=15_000_000,
            num_threads=1,
            on_stage=lambda s, t, _lbl: st.append((s, t)),
        )
        return st

    with pytest.raises(ValueError, match="cannot both be specified"):
        _run(tmp_path / "bad_combo", s_out=tmp_path / "schemas_out")
    out_dir, archive = tmp_path / "atomic_bundle", tmp_path / "atomic_bundle.tar.zst"
    assert _run(out_dir) == [(i, 6) for i in range(1, 7)]
    assert _run(out_dir, pack=archive) == [(i, 7) for i in range(1, 8)]
    orig_m, orig_a = (out_dir / "manifest.json").read_bytes(), archive.read_bytes()
    msg = "simulated disk full during pack"
    monkeypatch.setattr(builder_mod, "stage_bundle_archive", _fail(OSError(msg)))
    with pytest.raises(OSError, match=msg):
        _run(out_dir, pack=archive)
    assert (out_dir / "manifest.json").read_bytes() == orig_m and archive.read_bytes() == orig_a
    assert not list(tmp_path.glob(".*.build.*")) and not list(tmp_path.glob(".*.tmp.*"))


def _build_sample_excel_diffs() -> tuple[
    dict[tuple[Locale, str], bundle_models.ExcelDiffRow], list[str]
]:
    def _sample_row(
        c: str,
        kv: float,
        nh: int,
        dh: int = 0,
        new: bool = False,
        rate: float | None = None,
        ps: list[int] | None = None,
    ) -> dict[str, object]:
        kc, dc = ("NEWKEYBBBBB", "NEWDESCHASH") if new else ("OLDKEYAAAAA", "OLDDESCHASH")
        r: dict[str, object] = {"itemCode": c, kc: kv, "nameTextMapHash": nh}
        r |= ({dc: dh} if dh else {}) | ({"rate": rate} if rate is not None else {})
        return r | ({"paramDescList": ps} if ps is not None else {})

    def _n(s: str) -> list[dict[str, object]]:
        k1, k2 = f"OBFONE{s}", f"OBFTWO{s}"
        return [
            {"uid": u, k1: 20.0, k2: True, "nameTextMapHash": h} for u, h in ((1, 1001), (2, 1002))
        ]

    sp = (("K1", 1001), ("K2", 1002))
    same = [{"textMapId": k, "textMapContentTextMapHash": h} for k, h in sp]

    def _er(
        smp: object, n: list[dict[str, object]], ni: tuple[int, int], ek: str, ev: object
    ) -> fx.MemoryReader:
        tabs = {"Sample": smp, "PureNoise": n[:1], "NoiseOnly": n, "SameRaw": same, ek: ev}
        tabs["NoId"] = [{"tag": "dup", "nameTextMapHash": h} for h in ni]
        p = "ExcelBinOutput"
        return fx.MemoryReader({f"{p}/{k}ExcelConfigData.json": v for k, v in tabs.items()})

    old_rows = [
        _sample_row("ITEM_B", 20.0, 1002, 2002, False, 0.3, [3001, 0, 3002]),
        _sample_row("ITEM_A", 20.0, 1001, 2001, False, 0.6, [3001]),
        _sample_row("ITEM_DEL", 10.0, 1004, 2004),
    ]
    new_rows = [
        _sample_row("ITEM_A", 20.0, 1001, 2099, True, 0.6000000238418579, [3001]),
        _sample_row("ITEM_B", 20.0, 1002, 2002, True, 0.30000001192092896, [3001, 0, 3003]),
        _sample_row("ITEM_NEW", 30.0, 1003, 2003, True, ps=[3004]),
        _sample_row("ITEM_EMPTY", 40.0, 9999, 0, True),
    ]
    rem_r = [{"entryId": 9, "nameTextMapHash": 1001}]
    add_r = [{"entryId": 10, "nameTextMapHash": 1003}, {"entryId": 11, "nameTextMapHash": 9999}]
    old_r = _er(old_rows, _n("AAAAA"), (1001, 1004), "Removed", rem_r)
    new_r = _er(new_rows, _n("BBBBB"), (1003, 1001), "Added", add_r)
    bc = {"1001": "甲", "2002": "乙描述", "3001": "槽零", "3004": "槽新"}
    oc = bc | {"1002": "乙", "1004": "丁", "2001": "甲描述", "2004": "丁描述", "3002": "槽二旧"}
    nc = bc | {"1002": "乙改", "1003": "丙", "2099": "甲描述", "2003": "丙描述", "3003": "槽二新"}
    be = {"1001": "One", "3001": "Slot zero"}
    oe = be | {"2001": "One desc", "2002": "Two old desc"}
    ne = be | {"1003": "Three", "2099": "One desc", "2002": "Two new desc", "2003": "Three desc"}
    old_tm: dict[Locale, dict[str, str]] = {"CHS": oc, "EN": oe}
    new_tm: dict[Locale, dict[str, str]] = {"CHS": nc, "EN": ne}
    snaps = tx_excel.extract_excel_snapshot_data(new_r, nc.keys() | ne.keys())
    diffs = tx_excel.build_excel_channel_diffs(
        channel="REL",
        old_reader=old_r,
        old_textmaps=old_tm,
        new_textmaps=new_tm,
        new_snapshot_data=snaps,
    )
    lines = excel_loc.format_canonical_excel_json(new_rows).decode("utf-8").splitlines()
    return {(d.locale, d.filename): d for d in diffs}, lines


def test_excel_diff_aligns_rotated_columns_and_ignores_non_text_noise() -> None:
    by_key, lines = _build_sample_excel_diffs()
    pn, no = "PureNoiseExcelConfigData", "NoiseOnlyExcelConfigData"
    assert ("CHS", pn) not in by_key and ("EN", pn) not in by_key
    assert ("EN", no) not in by_key and ("CHS", no) in by_key
    s = by_key[("CHS", "SampleExcelConfigData")]
    assert s.change_kind == "modified"
    assert (s.modified_records, s.added_records, s.removed_records) == (1, 1, 1)
    blob = excel_loc.decode_excel_diff_blob(s.diff_zstd)
    exp_r = [("modified", "ITEM_B"), ("added", "ITEM_NEW"), ("removed", "ITEM_DEL")]
    assert (
        blob.id_field == "itemCode"
        and [(r.change_kind, r.record_id) for r in blob.records] == exp_r
    )
    mod_b = blob.records[0]
    assert mod_b.new_line is not None and lines[mod_b.new_line - 1] == "  {"
    by_f = {f.field: f for f in mod_b.fields}
    for fname, needle in (("nameTextMapHash", "1002"), ("paramDescList[2]", "3003")):
        fld = by_f[fname]
        assert (
            isinstance(fld, excel_loc.ModifiedExcelField) and fld.diff and fld.new_line is not None
        )
        assert fld.new_text_key == needle and needle in lines[fld.new_line - 1]
    desc_f = by_f["NEWDESCHASH"]
    assert isinstance(desc_f, excel_loc.UnchangedExcelField) and desc_f.text == "乙描述"
    assert desc_f.text_key == "2002"
    assert isinstance(by_f["paramDescList[0]"], excel_loc.UnchangedExcelField)
    exp_fs = {"nameTextMapHash": (1, 1, 1), "NEWDESCHASH": (1, 0, 1), "paramDescList": (1, 1, 0)}
    assert {fs.field: (fs.added, fs.modified, fs.removed) for fs in blob.field_summaries} == exp_fs
    en_blob = excel_loc.decode_excel_diff_blob(by_key[("EN", "SampleExcelConfigData")].diff_zstd)
    assert [(r.change_kind, r.record_id) for r in en_blob.records] == exp_r[:2]
    en_mod = {f.field: f for f in en_blob.records[0].fields}
    assert isinstance(en_mod["NEWDESCHASH"], excel_loc.ModifiedExcelField)
    assert "nameTextMapHash" not in en_mod


def test_excel_diff_handles_added_removed_same_raw_and_keyless_tables() -> None:
    by_key, _ = _build_sample_excel_diffs()
    dec = excel_loc.decode_excel_diff_blob
    added = by_key[("CHS", "AddedExcelConfigData")]
    ab = dec(added.diff_zstd)
    assert (added.change_kind, added.added_records, ab.id_field) == ("added", 1, "entryId")
    assert [r.record_id for r in ab.records] == ["10"] and ab.records[0].new_line is not None
    assert ("CHS", "RemovedExcelConfigData") not in by_key
    assert ("EN", "RemovedExcelConfigData") not in by_key
    old_emptied = fx.MemoryReader(
        {
            "ExcelBinOutput/RemovedExcelConfigData.json": [{"entryId": 9, "nameTextMapHash": 1001}],
            "ExcelBinOutput/EmptiedExcelConfigData.json": [{"entryId": 8, "nameTextMapHash": 1001}],
        }
    )
    new_emptied = fx.MemoryReader(
        {
            "ExcelBinOutput/EmptiedExcelConfigData.json": [],
            "ExcelBinOutput/AddedExcelConfigData.json": [{"entryId": 10, "nameTextMapHash": 1002}],
        }
    )
    em_tm: dict[Locale, dict[str, str]] = {"CHS": {"1001": "甲", "1002": "乙"}, "EN": {}}
    em_snaps = tx_excel.extract_excel_snapshot_data(new_emptied, em_tm["CHS"].keys())
    assert set(em_snaps) == {"AddedExcelConfigData"}
    subset_diffs = tx_excel.build_excel_channel_diffs(
        channel="REL",
        old_reader=old_emptied,
        old_textmaps=em_tm,
        new_textmaps=em_tm,
        new_snapshot_data=em_snaps,
        filenames_subset=[
            "RemovedExcelConfigData",
            "EmptiedExcelConfigData",
            "AddedExcelConfigData",
        ],
    )
    assert [(d.locale, d.filename, d.change_kind) for d in subset_diffs] == [
        ("CHS", "AddedExcelConfigData", "added")
    ]
    same = by_key[("CHS", "SameRawExcelConfigData")]
    sb = dec(same.diff_zstd)
    assert (same.modified_records, same.added_records, same.removed_records) == (1, 0, 0)
    assert (sb.id_field, sb.records[0].record_id) == ("textMapId", "K2")
    assert ("EN", "SameRawExcelConfigData") not in by_key
    nb = dec(by_key[("CHS", "NoIdExcelConfigData")].diff_zstd)
    assert nb.id_field is None
    assert [(r.change_kind, r.record_id) for r in nb.records] == [
        ("added", None),
        ("removed", None),
    ]
    add_f, rem_f = nb.records[0].fields[0], nb.records[1].fields[0]
    assert isinstance(add_f, excel_loc.AddedExcelField) and add_f.text == "丙"
    assert isinstance(rem_f, excel_loc.RemovedExcelField) and rem_f.text == "丁"


def test_excel_diff_proto3_default_zero_and_single_side_composite_ids() -> None:
    def _zero_table(obf: str, first_obf_hash: int) -> list[dict[str, object]]:
        return [
            {"levelDescTextMapHash": 1000, obf: first_obf_hash},
            {"num": 1, "levelDescTextMapHash": 1001, obf: 2001},
            {"num": 2, "levelDescTextMapHash": 1002, obf: 2002},
            {"num": 3, "levelDescTextMapHash": 1003, obf: 2003},
            {"num": 4, "levelDescTextMapHash": 1004, obf: 2004},
        ]

    comp_rows = [
        {"groupId": 1, "level": 1, "nameTextMapHash": 3001},
        {"groupId": 1, "level": 2, "nameTextMapHash": 3002},
        {"groupId": 2, "level": 1, "nameTextMapHash": 3003},
        {"groupId": 2, "level": 2, "nameTextMapHash": 3004},
    ]
    old_r = fx.MemoryReader(
        {
            "ExcelBinOutput/ZeroNoiseExcelConfigData.json": _zero_table("OLDHASHAAAA", 2010),
            "ExcelBinOutput/ZeroEditedExcelConfigData.json": _zero_table("OLDHASHAAAA", 2000),
            "ExcelBinOutput/CompSameRawExcelConfigData.json": comp_rows,
            "ExcelBinOutput/CompRemovedExcelConfigData.json": comp_rows,
        }
    )
    new_r = fx.MemoryReader(
        {
            "ExcelBinOutput/ZeroNoiseExcelConfigData.json": _zero_table("NEWHASHBBBB", 2010),
            "ExcelBinOutput/ZeroEditedExcelConfigData.json": _zero_table("NEWHASHBBBB", 2000),
            "ExcelBinOutput/CompSameRawExcelConfigData.json": comp_rows,
            "ExcelBinOutput/CompAddedExcelConfigData.json": comp_rows,
        }
    )
    base_tm = {
        "1000": "零级",
        "1001": "一级",
        "1002": "二级",
        "1003": "三级",
        "1004": "四级",
        "2000": "提示零",
        "2010": "提示静",
        "2001": "提示一",
        "2002": "提示二",
        "2003": "提示三",
        "2004": "提示四",
        "3001": "组一阶一",
        "3002": "组一阶二",
        "3003": "组二阶一",
        "3004": "组二阶二",
    }
    old_tm: dict[Locale, dict[str, str]] = {"CHS": dict(base_tm), "EN": {}}
    new_tm: dict[Locale, dict[str, str]] = {
        "CHS": base_tm | {"2000": "提示零改", "3002": "组一阶二改"},
        "EN": {},
    }
    snaps = tx_excel.extract_excel_snapshot_data(new_r, new_tm["CHS"].keys())
    diffs = tx_excel.build_excel_channel_diffs(
        channel="REL",
        old_reader=old_r,
        old_textmaps=old_tm,
        new_textmaps=new_tm,
        new_snapshot_data=snaps,
    )
    by_name = {d.filename: d for d in diffs if d.locale == "CHS"}
    assert "ZeroNoiseExcelConfigData" not in by_name
    zero_edited = excel_loc.decode_excel_diff_blob(by_name["ZeroEditedExcelConfigData"].diff_zstd)
    assert zero_edited.id_field == "num"
    assert [(r.change_kind, r.record_id) for r in zero_edited.records] == [("modified", "0")]
    same_raw = excel_loc.decode_excel_diff_blob(by_name["CompSameRawExcelConfigData"].diff_zstd)
    assert same_raw.id_field == "groupId, level"
    assert [(r.change_kind, r.record_id) for r in same_raw.records] == [("modified", "1, 2")]
    added_comp = excel_loc.decode_excel_diff_blob(by_name["CompAddedExcelConfigData"].diff_zstd)
    assert added_comp.id_field == "groupId, level"
    assert [r.record_id for r in added_comp.records] == ["1, 1", "1, 2", "2, 1", "2, 2"]
    assert "CompRemovedExcelConfigData" not in by_name


def test_excel_diff_alignment_guardrails_for_optional_ints_and_growing_composite_keys() -> None:
    two_row_opt = [
        {"groupId": 1, "level": 1, "nameTextMapHash": 4001},
        {"groupId": 1, "level": 2, "unlockQuestId": 20001, "nameTextMapHash": 4002},
    ]
    opt_pre_quest = [
        {"level": 1, "nameTextMapHash": 4001},
        {"level": 2, "preQuestId": 101, "nameTextMapHash": 4002},
        {"level": 3, "preQuestId": 102, "nameTextMapHash": 4003},
        {"level": 4, "preQuestId": 103, "nameTextMapHash": 4004},
        {"level": 5, "preQuestId": 104, "nameTextMapHash": 4005},
    ]
    explicit_null = [
        {"num": None, "nameTextMapHash": 4001},
        {"num": 1, "nameTextMapHash": 4002},
        {"num": 2, "nameTextMapHash": 4003},
        {"num": 3, "nameTextMapHash": 4004},
    ]
    old_grow = [
        {"groupId": 1, "level": 1, "nameTextMapHash": 4001},
        {"groupId": 2, "level": 2, "nameTextMapHash": 4002},
    ]
    new_grow = [
        {"groupId": 1, "level": 1, "nameTextMapHash": 4001},
        {"groupId": 1, "level": 2, "nameTextMapHash": 4003},
        {"groupId": 2, "level": 1, "nameTextMapHash": 4004},
        {"groupId": 2, "level": 2, "nameTextMapHash": 4002},
    ]
    old_r = fx.MemoryReader(
        {
            "ExcelBinOutput/GrowCompExcelConfigData.json": old_grow,
        }
    )
    new_r = fx.MemoryReader(
        {
            "ExcelBinOutput/TwoRowOptExcelConfigData.json": two_row_opt,
            "ExcelBinOutput/OptPreQuestExcelConfigData.json": opt_pre_quest,
            "ExcelBinOutput/ExplicitNullExcelConfigData.json": explicit_null,
            "ExcelBinOutput/GrowCompExcelConfigData.json": new_grow,
        }
    )
    base_tm = {"4001": "一", "4002": "二", "4003": "三", "4004": "四", "4005": "五"}
    old_tm: dict[Locale, dict[str, str]] = {"CHS": dict(base_tm), "EN": {}}
    new_tm: dict[Locale, dict[str, str]] = {"CHS": base_tm | {"4002": "二改"}, "EN": {}}
    snaps = tx_excel.extract_excel_snapshot_data(new_r, new_tm["CHS"].keys())
    diffs = tx_excel.build_excel_channel_diffs(
        channel="REL",
        old_reader=old_r,
        old_textmaps=old_tm,
        new_textmaps=new_tm,
        new_snapshot_data=snaps,
    )
    by_name = {d.filename: excel_loc.decode_excel_diff_blob(d.diff_zstd) for d in diffs}
    assert by_name["TwoRowOptExcelConfigData"].id_field == "level"
    assert by_name["OptPreQuestExcelConfigData"].id_field == "level"
    assert by_name["ExplicitNullExcelConfigData"].id_field is None
    grow_blob = by_name["GrowCompExcelConfigData"]
    assert grow_blob.id_field == "groupId, level"
    assert [(r.change_kind, r.record_id) for r in grow_blob.records] == [
        ("modified", "2, 2"),
        ("added", "1, 2"),
        ("added", "2, 1"),
    ]


def test_rel_only_bundle_has_zero_in_latest_beta_flags(
    compiled_bundle_rel_only: _BundlePair,
) -> None:
    ro_dir, ro_m = compiled_bundle_rel_only
    assert ro_m.latest_beta is None and ro_m.effective_latest.beta is None
    db_uri = f"{(ro_dir / 'data.sqlite').as_uri()}?mode=ro"
    with closing(sqlite3.connect(db_uri, uri=True)) as conn:
        for tbl in ("distinct_texts", "text_records"):
            cnt = conn.execute(f"SELECT COUNT(*) FROM {tbl} WHERE in_latest_beta != 0").fetchone()
            assert cnt == (0,)
    for sub in ("chs", "en"):
        idx = tantivy.Index.open(str(ro_dir / "tantivy" / sub))
        tq = tantivy.Query.term_query(idx.schema, "scopes", "latest_beta")
        sr = idx.searcher().search(tq, limit=10, count=True)
        assert int(getattr(sr, "count", None) or 0) == 0
    with query_mod.BundleSearcher(
        ro_dir, manifest_sha256=None, limits=query_mod.QueryLimits.unbounded()
    ) as s:
        for loc in ("CHS", "EN"):
            res = _search(s, locale=loc, include_history=True, limit=None)
            assert res.total > 0 and all(not h.in_latest_beta for h in res.hits)
            assert all(not k.in_latest_beta for h in res.hits for k in h.keys)


def test_text_aggregator_beta_subtitle_falls_back_to_latest_rel() -> None:
    v71, v72, v7250 = parse_version("7.1"), parse_version("7.2"), parse_version("7.2.50")
    ro_agg, prev = TextAggregator(locales=("CHS",)), None
    for idx, ver in enumerate((v71, v72)):
        prev = _delta(ro_agg, idx, ver, {"1": "正文"}, prev, sub={"Sub1": "字幕"})
    ro_res = ro_agg.finalize()
    assert all(v is None for v in ro_res.effective_latest_beta.values())
    assert not any(dt.in_latest_beta for dt in ro_res.distinct_texts)
    assert not any(r.in_latest_beta for r in ro_res.text_records)
    b_agg = TextAggregator(locales=("CHS",))
    b_prev = _delta(b_agg, 0, v72, {"1": "正式"}, None, sub={"Sub1": "字幕"})
    _delta(b_agg, 1, v7250, {"1": "测试"}, b_prev, sub={})
    b_res = b_agg.finalize()
    eb = b_res.effective_latest_beta
    assert (eb["TextMap"], eb["Subtitle"]) == (v7250.code, v72.code)
    sub_rec = next(r for r in b_res.text_records if r.text_source == "Subtitle")
    assert sub_rec.in_latest_rel and sub_rec.in_latest_beta


def test_text_aggregator_rel_subtitle_fallback_and_changelog_gap_baseline() -> None:
    v72, v73 = parse_version("7.2"), parse_version("7.3")
    v7350, v7351 = parse_version("7.3.50"), parse_version("7.3.51")
    v74 = parse_version("7.4")

    agg = TextAggregator(
        capture_version_codes={v72.code, v73.code, v7350.code},
        locales=("CHS",),
    )
    prev = _delta(agg, 0, v72, {"1": "甲"}, None, rd={"B1": "卷一"}, sub={"Sub1": "旧字幕"})
    prev = _delta(agg, 1, v73, {"1": "乙"}, prev, rd={"B1": "卷一"}, sub={})
    _delta(agg, 2, v7350, {"1": "丙"}, prev, rd={}, sub={})
    res = agg.finalize()
    assert res.effective_latest_rel == {
        "TextMap": v73.code,
        "Readable": v73.code,
        "Subtitle": v72.code,
    }
    assert res.effective_latest_beta == {
        "TextMap": v7350.code,
        "Readable": v73.code,
        "Subtitle": v72.code,
    }
    sub_rec = next(r for r in res.text_records if r.text_source == "Subtitle")
    assert (sub_rec.spans_rel, sub_rec.spans_all) == ("7.2", "7.2")
    assert sub_rec.in_latest_rel and sub_rec.in_latest_beta
    cl_empty = build_changelogs(
        captured_snapshots=res.captured_snapshots,
        latest_rel_code=v73.code,
        previous_rel_code=v72.code,
        latest_beta_code=v7350.code,
        previous_beta_base_code=v73.code,
    )
    assert [e for e in cl_empty if e.text_source == "Subtitle"] == []
    assert [e for e in cl_empty if e.channel == "BETA" and e.text_source == "Readable"] == []

    agg2 = TextAggregator(
        capture_version_codes={v72.code, v73.code, v74.code},
        locales=("CHS",),
    )
    p2 = _delta(agg2, 0, v72, {"1": "甲"}, None, sub={"SubOld": "旧字幕"})
    p2 = _delta(agg2, 1, v73, {"1": "乙"}, p2, sub={})
    _delta(agg2, 2, v74, {"1": "丙"}, p2, sub={"SubOld": "旧字幕", "SubNew": "新字幕"})
    res2 = agg2.finalize()
    cl_resume = build_changelogs(
        captured_snapshots=res2.captured_snapshots,
        latest_rel_code=v74.code,
        previous_rel_code=v73.code,
        latest_beta_code=None,
        previous_beta_base_code=None,
    )
    assert [(e.text_key, e.change_kind) for e in cl_resume if e.text_source == "Subtitle"] == [
        ("SubNew", "added")
    ]

    agg3 = TextAggregator(
        capture_version_codes={v73.code, v7350.code, v7351.code},
        locales=("CHS",),
    )
    p3 = _delta(agg3, 0, v73, {"1": "甲"}, None, rd={"BookOld": "旧书"})
    p3 = _delta(agg3, 1, v7350, {"1": "乙"}, p3, rd={})
    _delta(agg3, 2, v7351, {"1": "丙"}, p3, rd={"BookOld": "旧书", "BookNew": "新书"})
    res3 = agg3.finalize()
    cl_beta = build_changelogs(
        captured_snapshots=res3.captured_snapshots,
        latest_rel_code=v73.code,
        previous_rel_code=None,
        latest_beta_code=v7351.code,
        previous_beta_base_code=v7350.code,
    )
    assert [
        (e.text_key, e.change_kind)
        for e in cl_beta
        if e.channel == "BETA" and e.text_source == "Readable"
    ] == [("BookNew", "added")]


def test_run_text_pipeline_carried_over_rel_subtitle_serial_parallel_parity(
    tmp_path: Path,
) -> None:
    rel_repo = tmp_path / "rel"
    beta_repo = tmp_path / "beta"
    f71 = fx.build_snapshot_files("7.1", include_dialogue=False)
    f72 = fx.build_snapshot_files("7.2", include_dialogue=False)
    f73 = dict(f72)
    f73["TextMap/TextMapCHS.json"] = f73["TextMap/TextMapCHS.json"].replace("测试剑", "七三剑")
    f7350 = {
        path: body for path, body in f73.items() if not path.startswith(("Readable/", "Subtitle/"))
    }
    f7350["TextMap/TextMapCHS.json"] = f7350["TextMap/TextMapCHS.json"].replace("七三剑", "测服剑")
    rel_shas = fx.make_git_repo(rel_repo, [("7.1", f71), ("7.2", f72), ("7.3", f73)])
    beta_shas = fx.make_git_repo(beta_repo, [("7.3.50", f7350)])
    reg = fx.write_json(
        tmp_path / "registry.json",
        {
            "rel-current": {
                "kind": "git",
                "channel": "REL",
                "commits": dict(zip(("7.1", "7.2", "7.3"), rel_shas, strict=True)),
            },
            "beta-primary": {
                "kind": "git",
                "channel": "BETA",
                "commits": {"7.3.50": beta_shas[0]},
            },
            "beta-readable": {"kind": "git", "channel": "BETA", "commits": {}},
        },
    )
    src = fx.write_json(
        tmp_path / "sources.json",
        {
            "rel-current": str(rel_repo),
            "beta-primary": str(beta_repo),
            "beta-readable": str(beta_repo),
        },
    )
    schemas = {
        "7.3": fx.canonical_field_mapping("7.3", include_dialogue=False),
        "7.3.5x": fx.canonical_field_mapping("7.3.5x", include_dialogue=False),
    }
    subs = fx.default_substitutions()
    with load_timeline(src, registry_path=reg) as timeline:
        assert timeline.rel_snapshots[-1].subtitle_carried_over is True
        assert timeline.rel_snapshots[-1].has_subtitle is False
        serial = run_text_pipeline(timeline, substitutions=subs, schemas=schemas, max_workers=1)
        parallel = run_text_pipeline(timeline, substitutions=subs, schemas=schemas, max_workers=2)

    v72, v73, v7350 = encode_version("7.2"), encode_version("7.3"), encode_version("7.3.50")
    for res in (serial, parallel):
        assert res.effective_latest_rel == {"TextMap": v73, "Readable": v73, "Subtitle": v72}
        assert res.effective_latest_beta == {"TextMap": v7350, "Readable": v73, "Subtitle": v72}
        ver_by_label = {v.label: v for v in res.versions}
        assert ver_by_label["7.2"].has_subtitle is True
        assert ver_by_label["7.3"].has_subtitle is False
        assert res.latest_rel_subtitle_doc_ids is not None
        assert "Intro" in res.latest_rel_subtitle_doc_ids["CHS"]
        assert "Intro" in res.latest_rel_subtitle_doc_ids["EN"]
        assert not [e for e in res.changelog_entries if e.text_source == "Subtitle"]
        assert not [
            e for e in res.changelog_entries if e.channel == "BETA" and e.text_source == "Readable"
        ]
    assert serial.latest_rel_subtitle_doc_ids == parallel.latest_rel_subtitle_doc_ids
    assert serial.changelog_entries == parallel.changelog_entries


def test_run_text_pipeline_lagging_beta_readable_gap_and_primary_precedence(
    tmp_path: Path,
) -> None:
    rel_repo = tmp_path / "rel"
    beta_repo = tmp_path / "beta"
    br_repo = tmp_path / "beta_readable"
    f73 = fx.build_snapshot_files("7.2", include_dialogue=False)
    base_beta = {path: body for path, body in f73.items() if not path.startswith("Readable/")}
    f50 = dict(base_beta)
    f50["TextMap/TextMapCHS.json"] = f50["TextMap/TextMapCHS.json"].replace("测试剑", "测五十")
    f51 = dict(base_beta)
    f51["TextMap/TextMapCHS.json"] = f51["TextMap/TextMapCHS.json"].replace("测试剑", "测五一")
    f52 = dict(base_beta)
    f52["TextMap/TextMapCHS.json"] = f52["TextMap/TextMapCHS.json"].replace("测试剑", "测五二")
    f51_with_rd = dict(f51)
    f51_with_rd["Readable/CHS/BetaStay_CHS.txt"] = "常驻测试书"
    f51_with_rd["Readable/EN/BetaStay_EN.txt"] = "Stable beta book"
    f51_with_rd["Readable/CHS/BetaEdit_CHS.txt"] = "主源五一修订 {REALNAME[ID(999)]}"
    f51_with_rd["Readable/EN/BetaEdit_EN.txt"] = "Primary 51 revised"
    rel_sha = fx.make_git_repo(rel_repo, [("7.3", f73)])[0]
    b50, b51, b52, b51_rd = fx.make_git_repo(
        beta_repo,
        [("7.3.50", f50), ("7.3.51", f51), ("7.3.52", f52), ("7.3.51-rd", f51_with_rd)],
    )
    br50, br52 = fx.make_git_repo(
        br_repo,
        [
            (
                "7.3.50",
                {
                    "CHS/常驻 [BetaStay_CHS].txt": "<!-- LANG:CHS -->\n常驻测试书",
                    "EN/Stay [BetaStay_EN].txt": "<!-- LANG:EN -->\nStable beta book",
                    "CHS/修订 [BetaEdit_CHS].txt": "<!-- LANG:CHS -->\n五十初版",
                    "EN/Edit [BetaEdit_EN].txt": "<!-- LANG:EN -->\nDraft 50",
                },
            ),
            (
                "7.3.52",
                {
                    "CHS/常驻 [BetaStay_CHS].txt": "<!-- LANG:CHS -->\n常驻测试书",
                    "EN/Stay [BetaStay_EN].txt": "<!-- LANG:EN -->\nStable beta book",
                    "CHS/修订 [BetaEdit_CHS].txt": "<!-- LANG:CHS -->\n五二修订",
                    "EN/Edit [BetaEdit_EN].txt": "<!-- LANG:EN -->\nRevised 52",
                    "CHS/新增 [BetaAdded_CHS].txt": "<!-- LANG:CHS -->\n五二新增",
                    "EN/Added [BetaAdded_EN].txt": "<!-- LANG:EN -->\nAdded 52",
                },
            ),
        ],
    )
    src = fx.write_json(
        tmp_path / "sources.json",
        {
            "rel-current": str(rel_repo),
            "beta-primary": str(beta_repo),
            "beta-readable": str(br_repo),
        },
    )
    schemas = {
        "7.3": fx.canonical_field_mapping("7.3", include_dialogue=False),
        "7.3.5x": fx.canonical_field_mapping("7.3.5x", include_dialogue=False),
    }
    subs = fx.default_substitutions()
    subs_dict = fx.default_substitutions_dict()
    subs_path = fx.write_json(tmp_path / "substitutions.json", subs_dict)
    subs_999_dict = fx.default_substitutions_dict()
    placeholders = subs_999_dict["placeholders"]
    assert isinstance(placeholders, dict)
    realnames = placeholders["realnames"]
    assert isinstance(realnames, dict)
    realnames["999"] = {"CHS": "测试名", "EN": "Test Name"}
    subs_999 = load_substitutions(fx.write_json(tmp_path / "subs_999.json", subs_999_dict))
    v7350, v7351, v7352 = (
        encode_version("7.3.50"),
        encode_version("7.3.51"),
        encode_version("7.3.52"),
    )

    reg_lag = fx.write_json(
        tmp_path / "reg_lag.json",
        {
            "rel-current": {"kind": "git", "channel": "REL", "commits": {"7.3": rel_sha}},
            "beta-primary": {
                "kind": "git",
                "channel": "BETA",
                "commits": {"7.3.50": b50, "7.3.51": b51},
            },
            "beta-readable": {"kind": "git", "channel": "BETA", "commits": {"7.3.50": br50}},
        },
    )
    with load_timeline(src, registry_path=reg_lag) as tl:
        lag_s = run_text_pipeline(tl, substitutions=subs, schemas=schemas, max_workers=1)
        lag_p = run_text_pipeline(tl, substitutions=subs, schemas=schemas, max_workers=2)
    for res in (lag_s, lag_p):
        assert res.effective_latest_beta["Readable"] == v7350
        ver_by_label = {v.label: v for v in res.versions}
        assert (ver_by_label["7.3.50"].has_readable, ver_by_label["7.3.51"].has_readable) == (
            True,
            False,
        )
        stay = next(
            r
            for r in res.text_records
            if r.locale == "CHS" and r.text_source == "Readable" and r.text_key == "BetaStay"
        )
        assert stay.in_latest_beta is True and stay.spans_all == "7.3.50"
        assert not [
            e for e in res.changelog_entries if e.channel == "BETA" and e.text_source == "Readable"
        ]

    reg_gap = fx.write_json(
        tmp_path / "reg_gap.json",
        {
            "rel-current": {"kind": "git", "channel": "REL", "commits": {"7.3": rel_sha}},
            "beta-primary": {
                "kind": "git",
                "channel": "BETA",
                "commits": {"7.3.50": b50, "7.3.51": b51, "7.3.52": b52},
            },
            "beta-readable": {
                "kind": "git",
                "channel": "BETA",
                "commits": {"7.3.50": br50, "7.3.52": br52},
            },
        },
    )
    with load_timeline(src, registry_path=reg_gap) as tl:
        gap_s = run_text_pipeline(tl, substitutions=subs, schemas=schemas, max_workers=1)
        gap_p = run_text_pipeline(tl, substitutions=subs, schemas=schemas, max_workers=2)
    for res in (gap_s, gap_p):
        assert res.effective_latest_beta["Readable"] == v7352
        ver_by_label = {v.label: v for v in res.versions}
        assert (
            ver_by_label["7.3.50"].has_readable,
            ver_by_label["7.3.51"].has_readable,
            ver_by_label["7.3.52"].has_readable,
        ) == (True, False, True)
        stay = next(
            r
            for r in res.text_records
            if r.locale == "CHS" and r.text_source == "Readable" and r.text_key == "BetaStay"
        )
        assert stay.in_latest_beta is True and stay.spans_all == "7.3.50-7.3.52"
        rd_cl = {
            (e.locale, e.text_key): e.change_kind
            for e in res.changelog_entries
            if e.channel == "BETA" and e.text_source == "Readable"
        }
        assert rd_cl == {
            ("CHS", "BetaEdit"): "modified",
            ("EN", "BetaEdit"): "modified",
            ("CHS", "BetaAdded"): "added",
            ("EN", "BetaAdded"): "added",
        }

    reg_primary_wins = fx.write_json(
        tmp_path / "reg_primary_wins.json",
        {
            "rel-current": {"kind": "git", "channel": "REL", "commits": {"7.3": rel_sha}},
            "beta-primary": {
                "kind": "git",
                "channel": "BETA",
                "commits": {"7.3.50": b50, "7.3.51": b51_rd},
            },
            "beta-readable": {"kind": "git", "channel": "BETA", "commits": {"7.3.50": br50}},
        },
    )
    with load_timeline(src, registry_path=reg_primary_wins) as tl:
        assert tl.latest_beta is not None
        assert (
            tl.latest_beta.readable_is_supplementary,
            tl.latest_beta.readable_version.label,
        ) == (False, "7.3.51")
        sub_report = checks_mod.check_active_substitutions(tl, substitutions_path=subs_path)
        assert not sub_report.ok
        assert [item.id for item in sub_report.unmapped_realnames] == ["999"]
        pw_s = run_text_pipeline(tl, substitutions=subs_999, schemas=schemas, max_workers=1)
        pw_p = run_text_pipeline(tl, substitutions=subs_999, schemas=schemas, max_workers=2)
    for res in (pw_s, pw_p):
        assert res.effective_latest_beta["Readable"] == v7351
        ver_by_label = {v.label: v for v in res.versions}
        assert (ver_by_label["7.3.50"].has_readable, ver_by_label["7.3.51"].has_readable) == (
            True,
            True,
        )
        rd_cl = {
            (e.locale, e.text_key): e.change_kind
            for e in res.changelog_entries
            if e.channel == "BETA" and e.text_source == "Readable"
        }
        assert rd_cl == {("CHS", "BetaEdit"): "modified", ("EN", "BetaEdit"): "modified"}


def test_multi_beta_excel_uses_latest_rel_while_text_uses_previous_beta_base(
    tmp_path: Path,
) -> None:
    def _dump(obj: object) -> str:
        return msgspec.json.encode(obj).decode("utf-8")

    def _snap(
        *,
        chs_extra: Mapping[str, str],
        en_extra: Mapping[str, str],
        excel_extra: Mapping[str, object],
        include_readable: bool = True,
    ) -> dict[str, str]:
        base = fx.build_snapshot_files("7.2", include_dialogue=False)
        if not include_readable:
            base = {k: v for k, v in base.items() if not k.startswith("Readable/")}
        chs = msgspec.json.decode(base["TextMap/TextMapCHS.json"], type=dict[str, str])
        en = msgspec.json.decode(base["TextMap/TextMapEN.json"], type=dict[str, str])
        chs.update(chs_extra)
        en.update(en_extra)
        base["TextMap/TextMapCHS.json"] = _dump(chs)
        base["TextMap/TextMapEN.json"] = _dump(en)
        for name, rows in excel_extra.items():
            base[f"ExcelBinOutput/{name}.json"] = _dump(rows)
        return base

    k_shared, k_revert, k_early, k_late = "200001", "200002", "200003", "200004"
    k_batch = [str(200100 + i) for i in range(8)]
    shared_rel = [{"id": 1, "nameTextMapHash": int(k_shared)}]
    shared_beta = [
        {"id": 1, "nameTextMapHash": int(k_shared)},
        {"id": 2, "nameTextMapHash": int(k_early)},
    ]
    revert_tbl = [{"id": 1, "nameTextMapHash": int(k_revert)}]
    early_tbl = [{"id": 1, "nameTextMapHash": int(k_early)}]
    late_tbl = [{"id": 1, "nameTextMapHash": int(k_late)}]
    batch_tbls = {
        f"BatchBeta{i}ExcelConfigData": [{"id": 1, "nameTextMapHash": int(k_batch[i])}]
        for i in range(8)
    }
    batch_chs = {k_batch[i]: f"测试批表{i}" for i in range(8)}
    batch_en = {k_batch[i]: f"Beta batch {i}" for i in range(8)}

    f72 = _snap(
        chs_extra={k_shared: "七二文案", k_revert: "稳态文案"},
        en_extra={k_shared: "Rel 7.2 text", k_revert: "Stable text"},
        excel_extra={
            "SharedItemExcelConfigData": shared_rel,
            "RevertedExcelConfigData": revert_tbl,
        },
    )
    f73 = _snap(
        chs_extra={k_shared: "正式文案", k_revert: "稳态文案"},
        en_extra={k_shared: "Rel 7.3 text", k_revert: "Stable text"},
        excel_extra={
            "SharedItemExcelConfigData": shared_rel,
            "RevertedExcelConfigData": revert_tbl,
        },
    )
    f7350 = _snap(
        chs_extra={
            k_shared: "测服一版",
            k_revert: "临时改动",
            k_early: "测服早增",
            **batch_chs,
        },
        en_extra={
            k_shared: "Beta v1 text",
            k_revert: "Temp beta edit",
            k_early: "Beta early add",
            **batch_en,
        },
        excel_extra={
            "SharedItemExcelConfigData": shared_beta,
            "RevertedExcelConfigData": revert_tbl,
            "BetaEarlyAddedExcelConfigData": early_tbl,
            **batch_tbls,
        },
        include_readable=False,
    )
    f7351 = _snap(
        chs_extra={
            k_shared: "测服二版",
            k_revert: "稳态文案",
            k_early: "测服早增",
            k_late: "测服晚增",
            **batch_chs,
        },
        en_extra={
            k_shared: "Beta v2 text",
            k_revert: "Stable text",
            k_early: "Beta early add",
            k_late: "Beta late add",
            **batch_en,
        },
        excel_extra={
            "SharedItemExcelConfigData": shared_beta,
            "RevertedExcelConfigData": revert_tbl,
            "BetaEarlyAddedExcelConfigData": early_tbl,
            "BetaLateAddedExcelConfigData": late_tbl,
            **batch_tbls,
        },
        include_readable=False,
    )

    rel_repo, beta_repo, br_repo = tmp_path / "rel", tmp_path / "beta", tmp_path / "beta_rd"
    rel_shas = fx.make_git_repo(rel_repo, [("7.2", f72), ("7.3", f73)])
    beta_shas = fx.make_git_repo(beta_repo, [("7.3.50", f7350), ("7.3.51", f7351)])
    br_50 = {
        "CHS/早增测试书 [BetaBookStay_CHS].txt": "<!-- LANG:CHS -->\n早增书正文",
        "EN/Early Beta Book [BetaBookStay_EN].txt": "<!-- LANG:EN -->\nEarly book body",
        "CHS/修订测试书 [BetaBookMod_CHS].txt": "<!-- LANG:CHS -->\n测试书初版",
        "EN/Edited Beta Book [BetaBookMod_EN].txt": "<!-- LANG:EN -->\nBeta book draft",
    }
    br_51 = {
        **br_50,
        "CHS/修订测试书 [BetaBookMod_CHS].txt": "<!-- LANG:CHS -->\n测试书修订",
        "EN/Edited Beta Book [BetaBookMod_EN].txt": "<!-- LANG:EN -->\nBeta book revised",
        "CHS/新增测试书 [BetaBookNew_CHS].txt": "<!-- LANG:CHS -->\n测试书新增",
        "EN/New Beta Book [BetaBookNew_EN].txt": "<!-- LANG:EN -->\nBeta book added",
    }
    br_shas = fx.make_git_repo(br_repo, [("7.3.50", br_50), ("7.3.51", br_51)])
    reg = fx.write_json(
        tmp_path / "registry.json",
        {
            "rel-current": {
                "kind": "git",
                "channel": "REL",
                "commits": {"7.2": rel_shas[0], "7.3": rel_shas[1]},
            },
            "beta-primary": {
                "kind": "git",
                "channel": "BETA",
                "commits": {"7.3.50": beta_shas[0], "7.3.51": beta_shas[1]},
            },
            "beta-readable": {
                "kind": "git",
                "channel": "BETA",
                "commits": {"7.3.50": br_shas[0], "7.3.51": br_shas[1]},
            },
        },
    )
    src = fx.write_json(
        tmp_path / "sources.json",
        {
            "rel-current": str(rel_repo),
            "beta-primary": str(beta_repo),
            "beta-readable": str(br_repo),
        },
    )
    schemas = {
        "7.3": fx.canonical_field_mapping("7.3", include_dialogue=False),
        "7.3.5x": fx.canonical_field_mapping("7.3.5x", include_dialogue=False),
    }
    subs = fx.default_substitutions()
    with load_timeline(src, registry_path=reg) as timeline:
        serial = run_text_pipeline(timeline, substitutions=subs, schemas=schemas, max_workers=1)
        parallel = run_text_pipeline(timeline, substitutions=subs, schemas=schemas, max_workers=2)

    assert msgspec.msgpack.encode(parallel) == msgspec.msgpack.encode(serial)

    beta_tm_cl = {
        (e.locale, e.text_key): e.change_kind
        for e in parallel.changelog_entries
        if e.channel == "BETA" and e.text_source == "TextMap"
    }
    assert beta_tm_cl == {
        ("CHS", k_shared): "modified",
        ("EN", k_shared): "modified",
        ("CHS", k_revert): "modified",
        ("EN", k_revert): "modified",
        ("CHS", k_late): "added",
        ("EN", k_late): "added",
    }
    beta_rd_cl = {
        (e.locale, e.text_key): e.change_kind
        for e in parallel.changelog_entries
        if e.channel == "BETA" and e.text_source == "Readable"
    }
    assert beta_rd_cl == {
        ("CHS", "BetaBookMod"): "modified",
        ("EN", "BetaBookMod"): "modified",
        ("CHS", "BetaBookNew"): "added",
        ("EN", "BetaBookNew"): "added",
    }

    beta_xl_kinds = {
        (d.locale, d.filename): d.change_kind for d in parallel.excel_diffs if d.channel == "BETA"
    }
    for loc in ("CHS", "EN"):
        assert beta_xl_kinds[(loc, "BetaEarlyAddedExcelConfigData")] == "added"
        assert beta_xl_kinds[(loc, "BetaLateAddedExcelConfigData")] == "added"
        assert beta_xl_kinds[(loc, "SharedItemExcelConfigData")] == "modified"
        assert (loc, "RevertedExcelConfigData") not in beta_xl_kinds
        for i in range(8):
            assert beta_xl_kinds[(loc, f"BatchBeta{i}ExcelConfigData")] == "added"

    out_dir = tmp_path / "multi_beta_bundle"
    _build_mini(parallel, out_dir)
    with query_mod.BundleSearcher(out_dir, manifest_sha256=None) as s:
        assert (s.manifest.latest_rel, s.manifest.previous_rel) == ("7.3", "7.2")
        assert (s.manifest.latest_beta, s.manifest.previous_beta_base) == ("7.3.51", "7.3.50")

        beta_cl_chs = s.excel.changelog(channel="BETA", locale="CHS")
        beta_cl_en = s.excel.changelog(channel="BETA", locale="EN")
        assert (beta_cl_chs.from_version, beta_cl_chs.to_version) == ("7.3", "7.3.51")
        assert (beta_cl_en.from_version, beta_cl_en.to_version) == ("7.3", "7.3.51")
        by_fn = {e.filename: e for e in beta_cl_chs.entries}
        assert by_fn["BetaEarlyAddedExcelConfigData"].change_kind == "added"
        assert by_fn["BetaLateAddedExcelConfigData"].change_kind == "added"
        assert by_fn["SharedItemExcelConfigData"].change_kind == "modified"
        assert "RevertedExcelConfigData" not in by_fn

        early_diff = s.excel.get_diff("BetaEarlyAddedExcelConfigData", channel="BETA")
        assert (early_diff.from_version, early_diff.to_version) == ("7.3", "7.3.51")
        assert early_diff.counts.change_kind == "added"

        shared_diff = s.excel.get_diff("SharedItemExcelConfigData", channel="BETA")
        assert (shared_diff.from_version, shared_diff.to_version) == ("7.3", "7.3.51")
        assert [(r.change_kind, r.record_id) for r in shared_diff.records] == [
            ("modified", "1"),
            ("added", "2"),
        ]
        mod_fld = shared_diff.records[0].fields[0]
        assert isinstance(mod_fld, excel_loc.ModifiedExcelField)
        assert mod_fld.diff == diff_mod.compute_diff_blocks("正式文案", "测服二版", locale="CHS")

        shared_diff_en = s.excel.get_diff("SharedItemExcelConfigData", channel="BETA", locale="EN")
        assert (shared_diff_en.from_version, shared_diff_en.to_version) == ("7.3", "7.3.51")
        mod_fld_en = shared_diff_en.records[0].fields[0]
        assert isinstance(mod_fld_en, excel_loc.ModifiedExcelField)
        assert mod_fld_en.diff == diff_mod.compute_diff_blocks(
            "Rel 7.3 text", "Beta v2 text", locale="EN"
        )

        beta_files = {f.filename: f for f in s.excel.list_files(channel="BETA").files}
        early_file_diff = beta_files["BetaEarlyAddedExcelConfigData"].diff
        assert early_file_diff is not None and early_file_diff.change_kind == "added"
        assert beta_files["RevertedExcelConfigData"].diff is None
        early_detail = s.excel.get_file("BetaEarlyAddedExcelConfigData", channel="BETA")
        assert early_detail.diff is not None and early_detail.diff.change_kind == "added"

        text_beta_cl = _search(s, channel="BETA", changelog="all")
        text_cl_map = {
            (h.text_source, k.text_key): h.change for h in text_beta_cl.hits for k in h.keys
        }
        assert set(text_cl_map) == {
            ("TextMap", k_shared),
            ("TextMap", k_revert),
            ("TextMap", k_late),
            ("Readable", "BetaBookMod"),
            ("Readable", "BetaBookNew"),
        }
        shared_txt_change = text_cl_map[("TextMap", k_shared)]
        assert isinstance(shared_txt_change, query_mod.ModifiedChange)
        assert shared_txt_change.diff == diff_mod.compute_diff_blocks(
            "测服一版", "测服二版", locale="CHS"
        )
        revert_txt_change = text_cl_map[("TextMap", k_revert)]
        assert isinstance(revert_txt_change, query_mod.ModifiedChange)
        assert revert_txt_change.diff == diff_mod.compute_diff_blocks(
            "临时改动", "稳态文案", locale="CHS"
        )


def _seed_dialogue_excel_overlap_db(conn: sqlite3.Connection, *, single_pass: bool = False) -> None:
    v72, v7250 = encode_version("7.2"), encode_version("7.2.50")
    blob, lh = (
        excel_loc.compress_excel_bytes(b"[\n  {}\n]\n"),
        excel_loc.encode_line_hashes([(2, "1001")]),
    )
    p, k, o, t, f = "PartialExcel", "FullRelPrunedKeepBeta", "FullRelOnlyPruned", True, False
    fl: dict[str, object] = {"locale": "CHS", "text_source": "TextMap", "in_latest_rel": t}
    fl |= {"in_latest_beta": t, "has_rel": t}
    vf = {"has_textmap": t, "has_readable": f, "has_subtitle": f}
    cf: dict[str, object] = {"line_count": 3, "byte_size": 10, "content_zstd": blob}
    cf["line_hashes_zstd"] = lh
    vers = _rows(
        bundle_models.VersionRow, [(v72, "7.2", "REL", 0), (v7250, "7.2.50", "BETA", 1)], **vf
    )
    dts = _rows(
        bundle_models.DistinctTextRow, [(1, "重叠文本", "", v72), (2, "保留文本", "", v72)], **fl
    )
    tr_r = [(1, "1001", v72, "7.2", "7.2-7.2.50"), (2, "1002", v72, "7.2", "7.2-7.2.50")]
    ef_r = [(1, p, t, t, 20, 25, 2, 2), (2, k, t, t, 15, 18, 1, 1), (3, o, t, f, 10, 0, 1, 0)]
    er_r = [("1001", p, t, t, 4, 2, 5, 3), ("1002", p, t, t, 10, 1, 11, 1)]
    er_r += [("1001", k, t, t, 7, 4, 8, 2), ("1001", o, t, f, 3, 1, 0, 0)]
    fc_r = [(p, "REL"), (p, "BETA"), (k, "REL"), (k, "BETA"), (o, "REL")]
    ed_rows = [
        bundle_models.ExcelDiffRow(
            channel="REL",
            locale="CHS",
            filename=k,
            change_kind="modified",
            modified_records=1,
            diff_zstd=b"rel-diff",
        ),
        bundle_models.ExcelDiffRow(
            channel="BETA",
            locale="CHS",
            filename=k,
            change_kind="modified",
            modified_records=1,
            diff_zstd=b"beta-diff",
        ),
        bundle_models.ExcelDiffRow(
            channel="REL",
            locale="CHS",
            filename=o,
            change_kind="added",
            added_records=1,
            diff_zstd=b"rel-only-add",
        ),
    ]
    cid = "quest:1"
    col = [{"collection_id": cid, "kind": "quest", "line_count": 1, "conversation_count": 1}]
    conv = [
        {
            "conversation_id": 1,
            "conv_key": f"{cid}/talk:1:1:0",
            "collection_id": cid,
            "source_kind": "talk",
            "line_count": 1,
        }
    ]
    ln = _rows(dialogue_models.DialogueLineRecord, [(1, 1, cid, 0, 1, "1001", 1)])
    dlg_dict = _DLG_EMPTY | {"version": "7.2", "collections": col, "conversations": conv}
    dlg_dict["dialogue_lines"] = ln
    dlg = msgspec.convert(dlg_dict, dialogue_models.DialogueBuildResult)
    sqlite_writer_mod.write_text_tables(
        conn,
        versions=vers,
        distinct_texts=dts,
        text_records=_rows(bundle_models.TextRecordRow, tr_r, **fl),
        readable_titles=[],
        excel_files=_rows(bundle_models.ExcelFileRow, ef_r),
        excel_refs=_rows(bundle_models.ExcelRefRow, er_r),
        changelog_entries=[],
        excel_file_contents=_rows(bundle_models.ExcelFileContentRow, fc_r, **cf),
        excel_diffs=ed_rows,
        dialogue_result=dlg if single_pass else None,
    )
    sqlite_writer_mod.write_dialogue_tables(conn, dlg)


@pytest.mark.parametrize("single_pass", [False, True])
def test_prune_dialogue_excel_overlap_reconciles_rel_metrics_and_keeps_beta(
    tmp_path: Path, single_pass: bool
) -> None:
    conn, staging_path = sqlite_writer_mod.open_sqlite_staging(
        tmp_path / f"prune_{int(single_pass)}.sqlite"
    )
    try:
        _seed_dialogue_excel_overlap_db(conn, single_pass=single_pass)
        if not single_pass:
            assert sqlite_writer_mod.prune_dialogue_excel_overlap(conn) == (2, 3)
        r_cols = "text_key,file_id,in_rel,in_beta,first_line_rel,match_count_rel,"
        r_sql = f"SELECT {r_cols}first_line_beta,match_count_beta FROM text_excel_refs"
        refs = {(tk, fid): tuple(rest) for tk, fid, *rest in conn.execute(r_sql)}
        exp_r = {("1001", 1): (0, 1, 0, 0, 5, 3), ("1002", 1): (1, 1, 10, 1, 11, 1)}
        assert refs == exp_r | {("1001", 2): (0, 1, 0, 0, 8, 2)}
        f_sql = "SELECT filename,in_rel,in_beta,line_count_rel,line_count_beta,"
        f_sql += "hash_count_rel,hash_count_beta FROM excel_files"
        files = {fn: tuple(rest) for fn, *rest in conn.execute(f_sql)}
        exp_f = {"PartialExcel": (1, 1, 20, 25, 1, 2), "FullRelPrunedKeepBeta": (0, 1, 0, 18, 0, 1)}
        assert files == exp_f
        c_rows = conn.execute("SELECT file_id, channel FROM excel_file_contents")
        assert {(fid, ch) for fid, ch in c_rows} == {(1, "REL"), (1, "BETA"), (2, "BETA")}
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert "excel_blobs" not in tables and "excel_diff_blobs" not in tables
        cl_sql = "SELECT filename, channel, diff_zstd FROM excel_changelogs"
        got_cl = {(r[0], r[1], bytes(r[2])) for r in conn.execute(cl_sql)}
        assert got_cl == {("FullRelPrunedKeepBeta", "BETA", b"beta-diff")}
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO excel_changelogs (channel, locale, filename, change_kind) "
                "VALUES ('REL', 0, 'BadRemoved', 'removed')"
            )
    finally:
        conn.close()
        staging_path.unlink(missing_ok=True)


def test_extract_textmap_delta_edge_cases(tmp_path: Path) -> None:
    repo = tmp_path / "delta_repo"
    s0 = {"TextMap/TextMapCHS.json": '{\r\n    "1": "一",\r\n    "2": "二",\r\n    "3": "三"\r\n}'}
    s1 = dict(s0)
    s2 = {
        "TextMap/TextMapCHS.json": '{\r\n    "1": "一",\r\n    "2": "二改",\r\n    "4": "四"\r\n}'
    }
    s3 = {
        "TextMap/TextMapCHS.json": '{\n  "1": "一",\n  "2": "二改",\n  "4": "四",\n  "5": "五"\n}'
    }
    s4 = {
        "TextMap/TextMapCHS.json": '{\n  "1": "一",\n  "2": "二改",\n  "4": "四"\n}',
        "TextMap/TextMap_MediumCHS.json": '{\n  "4": "四",\n  "5": "五",\n  "6": "六"\n}',
    }
    s5 = {
        "TextMap/TextMapCHS.json": '{\n  "1": "一",\n  "2": "二改",\n  "4": "四",\n  "7": "七"\n}',
        "TextMap/TextMap_MediumCHS.json": '{\n  "4": "四",\n  "5": "五改",\n  "6": "六"\n}',
    }
    s6 = {
        "TextMap/TextMapCHS.json": '{\n  "1": "一",\n  "4": "主版本"\n}',
        "TextMap/TextMap_MediumCHS.json": '{\n  "4": "中版本",\n  "6": "六"\n}',
    }
    s7 = {"TextMap/TextMapCHS.json": '{\n  "1": "一",\n  "1": "一",\n  "8": "八"\n}'}
    s8: dict[str, str] = {"Readable/CHS/empty.txt": "placeholder"}
    s9 = {"TextMap/TextMapCHS.json": '{\n  "9": "九"\n}'}
    shas = fx.make_git_repo(
        repo,
        [
            ("1.0", s0),
            ("1.1", s1),
            ("1.2", s2),
            ("1.3", s3),
            ("1.4", s4),
            ("1.5", s5),
            ("1.6", s6),
            ("1.7", s7),
            ("1.8", s8),
            ("1.9", s9),
        ],
    )
    state = tx_ext.TextMapDeltaState()
    reconstructed: dict[str, str] = {}
    for idx, sha in enumerate(shas):
        label = f"1.{idx}"
        with GitSnapshotReader(repo, sha) as rdr:
            expected = tx_ext.extract_textmap(rdr, "CHS", version_label=label)
            is_delta, removed, changed = tx_ext.extract_textmap_delta(
                rdr, "CHS", version_label=label, state=state
            )
            if not is_delta:
                reconstructed = dict(changed)
            else:
                for key in removed:
                    reconstructed.pop(key, None)
                reconstructed.update(changed)
            assert reconstructed == expected, f"mismatch at {label}"


def test_run_text_pipeline_beta_doc_ids_and_preloaded_boot_parity(tmp_path: Path) -> None:
    ws = fx.build_synthetic_workspace(tmp_path)
    subs = load_substitutions(ws.substitutions_path)
    with load_timeline(ws.sources_path, registry_path=ws.registry_path) as timeline:
        serial = run_text_pipeline(
            timeline, substitutions=subs, schemas=ws.schemas_dir, max_workers=1
        )
        parallel = run_text_pipeline(
            timeline, substitutions=subs, schemas=ws.schemas_dir, max_workers=2
        )
        assert msgspec.msgpack.encode(parallel) == msgspec.msgpack.encode(serial)
        assert serial.latest_beta_textmap_doc_ids is not None
        assert serial.latest_beta_subtitle_doc_ids is not None
        assert serial.latest_rel_subtitle_doc_ids is not None
        exp_beta_tm: dict[Locale, dict[str, int]] = {"CHS": {}, "EN": {}}
        exp_beta_sub: dict[Locale, dict[str, int]] = {"CHS": {}, "EN": {}}
        for rec in serial.text_records:
            if rec.in_latest_beta:
                if rec.text_source == "TextMap":
                    exp_beta_tm[rec.locale][rec.text_key] = rec.doc_id
                elif rec.text_source == "Subtitle":
                    exp_beta_sub[rec.locale][rec.text_key] = rec.doc_id
        assert serial.latest_beta_textmap_doc_ids == exp_beta_tm
        assert serial.latest_beta_subtitle_doc_ids == exp_beta_sub

        boot_map: dict[Channel, TextBootData] = {}
        for ch, snap in (("REL", timeline.latest_rel), ("BETA", timeline.latest_beta)):
            if snap is None:
                continue
            fmap = fx.canonical_field_mapping(snap.version.label, include_dialogue=False)
            raw: dict[Locale, dict[str, str]] = {
                loc: tx_ext.extract_textmap(
                    snap.primary_reader, loc, version_label=snap.version.label
                )
                for loc in ("CHS", "EN")
            }
            man = tx_meta.extract_manual_textmap_for_snapshot(snap.primary_reader, fmap, raw)
            tkeys = tx_meta.collect_readable_title_hash_keys(snap.primary_reader, fmap)
            titles: dict[Locale, dict[str, str]] = {
                loc: {k: raw[loc][k] for k in tkeys if k in raw[loc]} for loc in ("CHS", "EN")
            }
            vh = tuple(tx_excel.build_valid_hash_ints(raw["CHS"].keys() | raw["EN"].keys()))
            boot_map[ch] = TextBootData(
                valid_hash_ints=vh, manual_textmap=man, title_textmaps=titles
            )

        serial_pre = run_text_pipeline(
            timeline,
            substitutions=subs,
            schemas=ws.schemas_dir,
            max_workers=1,
            preloaded_boot=boot_map,
        )
        with log_mod.spawn_executor(2) as pool:
            parallel_pre = run_text_pipeline(
                timeline,
                substitutions=subs,
                schemas=ws.schemas_dir,
                max_workers=2,
                preloaded_boot=boot_map,
                executor=pool,
            )
        assert msgspec.msgpack.encode(serial_pre) == msgspec.msgpack.encode(serial)
        assert msgspec.msgpack.encode(parallel_pre) == msgspec.msgpack.encode(serial)


def test_chunk_merger_and_finalize_from_chunk_match_aggregator() -> None:
    vers = [parse_version(lbl) for lbl in ("7.0", "7.1", "7.2", "7.3", "7.3.50")]
    tm_snaps: list[dict[str, str]] = [
        {"1": "风起", "2": "重复文案", "3": "风起"},
        {"1": "风起", "2": "变更文案", "4": "带注音"},
        {},
        {"1": "风起", "2": "变更文案", "4": "带注音", "5": "新增"},
        {"1": "风起", "2": "测服文案", "5": "新增"},
    ]
    sub_snaps: list[dict[str, str]] = [
        {"s1": "字幕一"},
        {"s1": "字幕一"},
        {},
        {"s1": "字幕二"},
        {"s1": "字幕二"},
    ]

    def _norm_with_ruby(changed: _StrMap) -> tuple[list[tuple[str, str]], dict[str, str]]:
        items = [(k, changed[k]) for k in sorted(changed) if changed[k]]
        rubies = {k: '[{"text":"注"}]' for k, v in items if v == "带注音"}
        return items, rubies

    capture_codes = {vers[1].code, vers[3].code, vers[4].code}
    direct = TextAggregator(capture_version_codes=capture_codes, locales=("CHS",))
    prev_cache: SourceDeltaCache | None = None
    for i, ver in enumerate(vers):
        prev_cache = direct.add_locale_snapshot_with_raw_textmap(
            version=ver,
            seq_idx=i,
            bit_idx=i,
            locale="CHS",
            raw_textmap=tm_snaps[i],
            prev_textmap_cache=prev_cache,
            normalize_textmap=_norm_with_ruby,
            raw_subtitle=sub_snaps[i],
        )
    direct_res = direct.finalize(doc_id_offset=10)

    chunks = []
    for start, end in ((0, 2), (2, 3), (3, 5)):
        part = TextAggregator(locales=("CHS",))
        for i in range(start, end):
            part.add_locale_snapshot_with_raw_textmap(
                version=vers[i],
                seq_idx=i,
                bit_idx=i,
                locale="CHS",
                raw_textmap=tm_snaps[i],
                prev_textmap_cache=None,
                normalize_textmap=_norm_with_ruby,
                raw_subtitle=sub_snaps[i],
            )
        chunks.append(part.export_chunk("CHS"))

    merger = ChunkMerger(locale="CHS", capture_version_codes=capture_codes)
    for chunk in chunks:
        merger.merge_chunk(chunk)
    assert merger.distinct_count == len(direct_res.distinct_texts)
    assert [v.code for v in merger.version_presence()] == [v.code for v in vers]
    merged_res = merger.finalize(doc_id_offset=10)
    assert msgspec.msgpack.encode(merged_res) == msgspec.msgpack.encode(direct_res)

    merger2 = ChunkMerger(locale="CHS")
    for chunk in chunks:
        merger2.merge_chunk(chunk)
    exported = merger2.export_chunk()
    finalized = finalize_from_chunk(
        exported,
        merged_versions=exported.versions,
        doc_id_offset=10,
        capture_version_codes=capture_codes,
    )
    assert msgspec.msgpack.encode(finalized) == msgspec.msgpack.encode(direct_res)

    bad_merger = ChunkMerger(locale="CHS")
    bad_merger.merge_chunk(chunks[2])
    with pytest.raises(ValueError, match="strictly increasing"):
        bad_merger.merge_chunk(chunks[0])


def test_extract_excel_dual_snapshot_data_and_top_level_byte_spans() -> None:
    same_no_delta = [
        {"id": 1, "titleTextMapHash": 100001},
        {"id": 2, "titleTextMapHash": 100002},
    ]
    same_with_delta = [
        {"id": 1, "titleTextMapHash": 100001},
        {"id": 2, "titleTextMapHash": 200002},
    ]
    rel_only = [{"id": 10, "nameTextMapHash": 100001}]
    beta_only = {"k1": {"id": 20, "nameTextMapHash": 200002}, "k2": {"id": 21}}
    rel_reader = fx.MemoryReader(
        {
            "ExcelBinOutput/SameNoDeltaExcelConfigData.json": same_no_delta,
            "ExcelBinOutput/SameDeltaHitExcelConfigData.json": same_with_delta,
            "ExcelBinOutput/RelOnlyExcelConfigData.json": rel_only,
        }
    )
    beta_reader = fx.MemoryReader(
        {
            "ExcelBinOutput/SameNoDeltaExcelConfigData.json": same_no_delta,
            "ExcelBinOutput/SameDeltaHitExcelConfigData.json": same_with_delta,
            "ExcelBinOutput/BetaOnlyExcelConfigData.json": beta_only,
        }
    )
    rel_vh = {100001, 100002}
    beta_vh = {100001, 100002, 200002}
    items = [
        (2, "ExcelBinOutput/SameNoDeltaExcelConfigData.json", "SameNoDeltaExcelConfigData"),
        (2, "ExcelBinOutput/SameDeltaHitExcelConfigData.json", "SameDeltaHitExcelConfigData"),
        (0, "ExcelBinOutput/RelOnlyExcelConfigData.json", "RelOnlyExcelConfigData"),
        (1, "ExcelBinOutput/BetaOnlyExcelConfigData.json", "BetaOnlyExcelConfigData"),
    ]
    got_rel, got_beta = tx_excel.extract_excel_dual_snapshot_data(
        rel_reader,
        beta_reader,
        rel_valid_hashes=rel_vh,
        beta_valid_hashes=beta_vh,
        items=items,
    )
    exp_rel = tx_excel.extract_excel_snapshot_data(rel_reader, (), valid_text_hashes=rel_vh)
    exp_beta = tx_excel.extract_excel_snapshot_data(beta_reader, (), valid_text_hashes=beta_vh)
    assert msgspec.msgpack.encode(dict(sorted(got_rel.items()))) == msgspec.msgpack.encode(
        dict(sorted(exp_rel.items()))
    )
    assert msgspec.msgpack.encode(dict(sorted(got_beta.items()))) == msgspec.msgpack.encode(
        dict(sorted(exp_beta.items()))
    )
    assert "200002" not in got_rel["SameDeltaHitExcelConfigData"].ref_positions
    assert "200002" in got_beta["SameDeltaHitExcelConfigData"].ref_positions

    canon_list = msgspec.json.format(msgspec.json.encode(same_with_delta), indent=2) + b"\n"
    spans_list = excel_loc.find_top_level_record_byte_spans(canon_list, is_dict_of_dicts=False)
    assert len(spans_list) == 2
    assert (
        msgspec.json.decode(canon_list[spans_list[0][0] : spans_list[0][1]].rstrip(b","))
        == same_with_delta[0]
    )
    assert (
        msgspec.json.decode(canon_list[spans_list[1][0] : spans_list[1][1]].rstrip(b","))
        == same_with_delta[1]
    )

    canon_dict = msgspec.json.format(msgspec.json.encode(beta_only), indent=2) + b"\n"
    spans_dict = excel_loc.find_top_level_record_byte_spans(canon_dict, is_dict_of_dicts=True)
    assert len(spans_dict) == 2
    assert b'"k1"' in canon_dict[spans_dict[0][0] : spans_dict[0][1]]
    assert b'"k2"' in canon_dict[spans_dict[1][0] : spans_dict[1][1]]


def test_extract_textmap_delta_chunked_large_sorted_and_transitions() -> None:
    def _dump_lines(entries: Sequence[tuple[str, str]]) -> bytes:
        body = ",\n".join(f'  "{k}": "{v}"' for k, v in entries)
        return f"{{\n{body}\n}}\n".encode()

    chs_pad = "蒙德城的风吹过翠绿的草原与高塔" * 6
    en_pad = "The wind of Mondstadt blows across emerald meadows and towers " * 4
    chs_base = [(f"{100000 + i}", f"{chs_pad}{i}。") for i in range(13_500)]
    chs_mod = [
        (k, (f"{chs_pad}改{k}。" if idx in (5, 7000, 13499) else v))
        for idx, (k, v) in enumerate(chs_base)
        if idx != 4000
    ]
    chs_mod.append(("999999", f"{chs_pad}新增。"))
    chs_mod.sort(key=lambda pair: pair[0])
    chs_unsorted = list(reversed(chs_mod[:200])) + chs_mod[200:]
    chs_med = [("888888", "中文本条目。")]

    en_base = [(f"{100000 + i}", f"{en_pad}{i}.") for i in range(15_000)]
    en_mod = [
        (k, (f"{en_pad}mod {k}." if idx in (10, 8000, 14999) else v))
        for idx, (k, v) in enumerate(en_base)
        if idx != 5000
    ]
    en_mod.append(("999999", f"{en_pad}added."))
    en_mod.sort(key=lambda pair: pair[0])

    chs_readers = [
        fx.MemoryReader({"TextMap/TextMapCHS.json": _dump_lines(chs_base)}),
        fx.MemoryReader({"TextMap/TextMapCHS.json": _dump_lines(chs_mod)}),
        fx.MemoryReader({"TextMap/TextMapCHS.json": _dump_lines(chs_unsorted)}),
        fx.MemoryReader(
            {
                "TextMap/TextMapCHS.json": _dump_lines(chs_mod),
                "TextMap/TextMap_MediumCHS.json": _dump_lines(chs_med),
            }
        ),
    ]
    en_readers = [
        fx.MemoryReader({"TextMap/TextMapEN.json": _dump_lines(en_base)}),
        fx.MemoryReader({"TextMap/TextMapEN.json": _dump_lines(en_mod)}),
    ]
    for loc, readers in (("CHS", chs_readers), ("EN", en_readers)):
        state = tx_ext.TextMapDeltaState()
        reconstructed: dict[str, str] = {}
        for idx, rdr in enumerate(readers):
            label = f"5.{idx}"
            expected = tx_ext.extract_textmap(rdr, loc, version_label=label)
            is_delta, removed, changed = tx_ext.extract_textmap_delta(
                rdr, loc, version_label=label, state=state
            )
            if not is_delta:
                reconstructed = dict(changed)
            else:
                for key in removed:
                    reconstructed.pop(key, None)
                reconstructed.update(changed)
            assert reconstructed == expected, f"chunked delta mismatch at {loc} {label}"


def test_build_changelogs_locale_subset_matches_full() -> None:
    v71, v72, v7250 = encode_version("7.1"), encode_version("7.2"), encode_version("7.2.50")
    captured: dict[int, dict[tuple[Locale, TextSource], dict[str, int]]] = {
        v71: {("CHS", "TextMap"): {"1": 1}, ("EN", "TextMap"): {"1": 3}},
        v72: {("CHS", "TextMap"): {"1": 2, "2": 2}, ("EN", "TextMap"): {"1": 4, "2": 4}},
        v7250: {("CHS", "TextMap"): {"1": 1, "2": 2}, ("EN", "TextMap"): {"1": 3, "2": 4}},
    }
    texts = {1: "旧中文", 2: "新中文", 3: "Old EN", 4: "New EN"}
    full = build_changelogs(
        captured_snapshots=captured,
        latest_rel_code=v72,
        previous_rel_code=v71,
        latest_beta_code=v7250,
        previous_beta_base_code=v72,
        distinct_text_by_doc_id=texts,
    )
    chs_only = build_changelogs(
        captured_snapshots=captured,
        latest_rel_code=v72,
        previous_rel_code=v71,
        latest_beta_code=v7250,
        previous_beta_base_code=v72,
        distinct_text_by_doc_id=texts,
        locales=("CHS",),
    )
    en_only = build_changelogs(
        captured_snapshots=captured,
        latest_rel_code=v72,
        previous_rel_code=v71,
        latest_beta_code=v7250,
        previous_beta_base_code=v72,
        distinct_text_by_doc_id=texts,
        locales=("EN",),
    )
    combined = [
        *[e for e in chs_only if e.channel == "REL"],
        *[e for e in en_only if e.channel == "REL"],
        *[e for e in chs_only if e.channel == "BETA"],
        *[e for e in en_only if e.channel == "BETA"],
    ]
    assert combined == full


def test_batch_tree_object_sizes_and_wide_parallel_text_pipeline_parity(tmp_path: Path) -> None:
    rel_versions = [
        "5.0",
        "5.1",
        "5.2",
        "5.3",
        "5.4",
        "5.5",
        "5.6",
        "5.7",
        "5.8",
        "6.0",
        "6.1",
        "6.2",
    ]
    beta_versions = ["6.2.50", "6.2.51"]
    shared_excel = [{"id": 1, "titleTextMapHash": 1001}]
    beta_hit_excel = [{"id": 1, "titleTextMapHash": 1001}, {"id": 2, "titleTextMapHash": 2002}]
    rel_commits_in: list[tuple[str, dict[str, bytes]]] = []
    for idx, ver in enumerate(rel_versions):
        chs = {"1001": f"基础文案{idx // 3}", str(1100 + idx): f"版本{ver}文案"}
        en = {"1001": f"Base text {idx // 3}", str(1100 + idx): f"Version {ver} text"}
        files: dict[str, bytes] = {
            "TextMap/TextMapCHS.json": msgspec.json.encode(chs),
            "TextMap/TextMapEN.json": msgspec.json.encode(en),
            "ExcelBinOutput/ManualTextMapConfigData.json": b"[]",
            "ExcelBinOutput/LocalizationExcelConfigData.json": b"[]",
            "ExcelBinOutput/DocumentExcelConfigData.json": b"[]",
            "ExcelBinOutput/WeaponExcelConfigData.json": b"[]",
            "ExcelBinOutput/SharedStaticExcelConfigData.json": msgspec.json.encode(shared_excel),
            "ExcelBinOutput/SharedDeltaHitExcelConfigData.json": msgspec.json.encode(
                beta_hit_excel
            ),
            "ExcelBinOutput/ChangingExcelConfigData.json": msgspec.json.encode(
                [{"id": 1, "titleTextMapHash": 1100 + idx}]
            ),
        }
        if idx >= 8:
            files["TextMap/TextMap_MediumCHS.json"] = msgspec.json.encode(
                {str(1500 + idx): f"中词条{ver}"}
            )
            files["TextMap/TextMap_MediumEN.json"] = msgspec.json.encode(
                {str(1500 + idx): f"Medium {ver}"}
            )
        rel_commits_in.append((ver, files))

    beta_commits_in: list[tuple[str, dict[str, bytes]]] = []
    for b_idx, ver in enumerate(beta_versions):
        chs = {"1001": "基础文案3", "1111": "版本6.2文案", "2002": f"测服新增{b_idx}"}
        en = {"1001": "Base text 3", "1111": "Version 6.2 text", "2002": f"Beta add {b_idx}"}
        files = {
            "TextMap/TextMapCHS.json": msgspec.json.encode(chs),
            "TextMap/TextMapEN.json": msgspec.json.encode(en),
            "TextMap/TextMap_MediumCHS.json": msgspec.json.encode({"1511": "中词条6.2"}),
            "TextMap/TextMap_MediumEN.json": msgspec.json.encode({"1511": "Medium 6.2"}),
            "ExcelBinOutput/ManualTextMapConfigData.json": b"[]",
            "ExcelBinOutput/LocalizationExcelConfigData.json": b"[]",
            "ExcelBinOutput/DocumentExcelConfigData.json": b"[]",
            "ExcelBinOutput/WeaponExcelConfigData.json": b"[]",
            "ExcelBinOutput/SharedStaticExcelConfigData.json": msgspec.json.encode(shared_excel),
            "ExcelBinOutput/SharedDeltaHitExcelConfigData.json": msgspec.json.encode(
                beta_hit_excel
            ),
            "ExcelBinOutput/ChangingExcelConfigData.json": msgspec.json.encode(
                [{"id": 1, "titleTextMapHash": 2002}]
            ),
        }
        beta_commits_in.append((ver, files))

    rel_repo, beta_repo = tmp_path / "rel_wide", tmp_path / "beta_wide"
    rel_shas = fx.make_git_repo(rel_repo, rel_commits_in)
    beta_shas = fx.make_git_repo(beta_repo, beta_commits_in)

    tree_sizes = batch_tree_object_sizes(rel_repo, rel_shas, "TextMap")
    assert len(tree_sizes) == len(rel_shas)
    assert all(sz > 0 for sz in tree_sizes)
    assert tree_sizes[8] > tree_sizes[7]
    assert batch_tree_object_sizes(rel_repo, rel_shas[:2], "NoSuchTree") == [0, 0]

    reg = fx.write_json(
        tmp_path / "registry.json",
        {
            "rel-current": {
                "kind": "git",
                "channel": "REL",
                "commits": dict(zip(rel_versions, rel_shas, strict=True)),
            },
            "beta-primary": {
                "kind": "git",
                "channel": "BETA",
                "commits": dict(zip(beta_versions, beta_shas, strict=True)),
            },
        },
    )
    src = fx.write_json(
        tmp_path / "sources.json",
        {"rel-current": str(rel_repo), "beta-primary": str(beta_repo)},
    )
    schemas = {
        "6.2": fx.canonical_field_mapping("6.2", include_dialogue=False),
        "6.2.5x": fx.canonical_field_mapping("6.2.5x", include_dialogue=False),
    }
    subs = fx.default_substitutions()
    with load_timeline(src, registry_path=reg) as timeline:
        serial = run_text_pipeline(timeline, substitutions=subs, schemas=schemas, max_workers=1)
        parallel = run_text_pipeline(timeline, substitutions=subs, schemas=schemas, max_workers=10)
    assert msgspec.msgpack.encode(parallel) == msgspec.msgpack.encode(serial)
