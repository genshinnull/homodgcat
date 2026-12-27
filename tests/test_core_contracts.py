from __future__ import annotations

import dataclasses
import itertools
import subprocess
import sys
from compression import zstd as std_zstd
from functools import partial
from pathlib import Path
from typing import Literal

import msgspec

from homodgcat.core import codec, diff, excel_localize, resources, ruby, tokenize, types, version

from ._fixtures import assert_raises as _er

_DERR, _GIB, _DEC = (msgspec.DecodeError, msgspec.ValidationError), 1024**3, msgspec.json.decode
_LOW_TBL = """\
C|？？？|新标题||E|Old|New||E|A B|C D||E|foo _ bar|baz _ qux||C|甲_乙|丙_丁||C|\
甲乙丙丁戊己庚辛壬癸子丑寅|甲天地玄黄宇宙洪荒日月盈昃||C|甲乙丙丁戊己|甲天地玄黄宇||C|\
「赤目的阿掘」|「刃连岛秀满」||C|「甲」「乙」「丙」「丁」「戊」|「天」「地」「玄」「黄」「宇」\
||C|那是她从自己唯一的主人那里取得，作为嘉奖的饰品。|\
翠玉雕琢的步摇，曾被某位乐师珍重地收于妆匣。||E|"Amanojaku Ietoshi"|"Prodigal Jiroumasaichi"\
||E|Favorite Food|Ganyu's Troubles||E|Icebreaker's Doom|Frozen Homeland's Demise||E|\
The red fox jumps over the lazy brown dog now|One big cat leaps past the wild black rat yes"""
_SH_TBL = 'C|甲乙丙丁戊|甲天地玄黄||C|旅人的羽饰|归乡之羽||C|……|「……」||E|...|"..."||'
_SH_TBL += "E|Cooking Tutorial|The Art of Cooking"
_VER_S = "0.9:900:R 1.0:10000:R 7.2:70200:R 10.99:109900:R 0.0:0:R 7.2.50:70250:B "
_VER_S += "7.2.51:70251:B 7.2.59:70259:B 12.0.55:120055:B"
_BAD_VS = "7 07.2 7.02 7.100 7.2.0 7.2.49 7.2.60 7.2.050 7.2.5x 7.2.50.1 -1.0 v7.2"
_DIFF_J = """\
[["CHS","","",""],["EN","same","same","=same"],["EN","The cat sat.","The car sat.",\
"~=The ;-cat;+car;= sat."],["CHS","旧版蒙德诗歌","新版蒙德诗歌","~-旧;+新;=版蒙德诗歌"],\
["EN","Hello world","Hello","~=Hello;- world"],["CHS","首行\\n尾行","首行\\n新增中行\\n尾行",\
"=首行|+新增中行|=尾行"],["EN","A B C D E F\\nkeep","A G H I J K\\nM N O P Q R\\nkeep",\
"-A B C D E F|+A G H I J K|+M N O P Q R|=keep"],["CHS","「甲乙」\\n保留",\
"「丙丁」\\n新增\\n保留","-「甲乙」|+「丙丁」|+新增|=保留"]]"""
_PAR_JSON = """\
[[{"id":1,"nameTextMapHash":1001,"descTextMapHash":0},{"id":2,"nameTextMapHash":-3003,\
"descTextMapHash":9999},{"id":3,"nameTextMapHash":2002,"descTextMapHash":4004}],[{"id":1,\
"nameTextMapHash":1001,"other":0},{"id":2,"nameTextMapHash":-3003,"other":9999},{"id":3,\
"nameTextMapHash":2002,"other":4004}],[{"id":1,"titleTextMapHash":1001,"descTextMapHash":2002,\
"tags":[4004,0,-3003]},{"id":2,"titleTextMapHash":9999,"descTextMapHash":5005,"tags":[]}],\
{"10":{"nameTextMapHash":1001,"sub":2002},"20":{"nameTextMapHash":-3003,"sub":0}},[{"id":1,\
"nested":{"innerHash":1001}},{"id":2,"nested":{"innerHash":2002}}],[{"id":1,"matrix":[[1001,2002]]}]]"""
_CONC_JSON = """\
[[[14,8,[1,1,1,false,1,0,1,1,1,1]],[14,12,[2,2,2,false,1,1,2,1,2,2]],[14,16,[4,3,3,true,1,3,4,2,\
4,4]],[4,16,[4,3,3,true,1,3,4,2,4,4]],[8,24,[8,3,6,true,2,7,8,3,8,8]],[14,48,[14,3,10,true,4,8,\
10,3,8,14]],[32,128,[16,3,12,true,4,8,10,3,8,16]]],[[3,[3,3,2,true,1,2,3,2,3,3]],[12,[12,3,8,\
true,4,8,10,3,8,12]],[16,[16,3,12,true,4,8,10,3,8,16]]]]"""
_OPS: dict[str, Literal["equal", "delete", "insert"]] = {"=": "equal", "-": "delete", "+": "insert"}
_BCLS = {"=": diff.DiffEqualBlock, "-": diff.DiffDeleteBlock, "+": diff.DiffInsertBlock}


def _blks(spec: str) -> list[diff.DiffBlock]:
    out: list[diff.DiffBlock] = []
    for p in spec.split("|") if spec else ():
        if p[0] == "~":
            ss = [diff.InlineDiffSegment(op=_OPS[s[0]], text=s[1:]) for s in p[1:].split(";")]
            out.append(diff.DiffReplaceBlock(segments=ss))
        else:
            out.append(_BCLS[p[0]](text=p[1:]))
    return out


def _rec(blocks: list[diff.DiffBlock]) -> tuple[str, str]:
    ol, nl = list[str](), list[str]()
    for b in blocks:
        if isinstance(b, diff.DiffReplaceBlock):
            assert all("\n" not in s.text for s in b.segments)
            ol.append("".join(s.text for s in b.segments if s.op != "insert"))
            nl.append("".join(s.text for s in b.segments if s.op != "delete"))
        else:
            assert "\n" not in b.text
            ol += [] if isinstance(b, diff.DiffInsertBlock) else [b.text]
            nl += [] if isinstance(b, diff.DiffDeleteBlock) else [b.text]
    return "\n".join(ol), "\n".join(nl)


def test_version_and_codec_contracts() -> None:
    vm, dm = version, diff
    for lbl, cs, ch_ in (x.split(":") for x in _VER_S.split()):
        code, ch = int(cs), ("REL" if ch_ == "R" else "BETA")
        p = vm.parse_version(lbl)
        assert (p.code, p.label, p.channel) == (code, lbl, ch)
        assert vm.encode_version(lbl) == vm.encode_version(lbl, channel=ch) == code
        assert (vm.version_channel(code), vm.format_version(code)) == (ch, lbl)
    ord_s = "0.9 1.0 1.6 2.0 6.7 7.1 7.2 7.2.50 7.2.51 7.2.59 7.3"
    parsed = [vm.parse_version(x) for x in ord_s.split()]
    rev = parsed[::-1]
    assert sorted(rev) == parsed and [v.code for v in parsed] == sorted(v.code for v in parsed)
    for v_in, exp in (("7.2.50", "7.2.5x"), ("7.2.59", "7.2.5x"), ("10.0.51", "10.0.5x")):
        assert vm.beta_series_label(v_in) == vm.beta_series_label(vm.parse_version(v_in)) == exp
    for arg in ("7.2", vm.parse_version("7.2")):
        _er(ValueError, vm.beta_series_label, arg)
    for bad in ("", " 7.2", "7.2 ", *_BAD_VS.split()):
        _er(ValueError, vm.parse_version, bad)
        _er(ValueError, vm.encode_version, bad)
    for v, ch in (("7.2", "BETA"), ("7.2.50", "REL")):
        _er(ValueError, vm.parse_version, v, channel=ch)
    for bc in (True, False, -1, -10_000, 70_201, 70_249, 70_260, 70_299):
        _er(ValueError, vm.version_channel, bc)
        _er(ValueError, vm.format_version, bc)
    assert ruby.encode_ruby_annotations([]) == dm.encode_diff_json([]) == ""
    assert ruby.decode_ruby_annotations("") == dm.decode_diff_json("") == []
    r_j = '[{"offset":0,"text":"风神","kind":"S"},{"offset":4,"text":"Barbatos","kind":"D"},'
    r = ruby.decode_ruby_annotations(r_j + '{"offset":10,"text":"plain"}]')
    enc, blks = ruby.encode_ruby_annotations(r), _blks("=Intro|~=Hello ;-old;+new|-rem|+add")
    denc = dm.encode_diff_json(blks)
    assert enc.startswith("[") and ruby.decode_ruby_annotations(enc) == r
    assert '"kind":"equal"' in denc and '"kind":"replace"' in denc
    assert dm.decode_diff_json(denc) == blks
    for bad in ("{not valid", '[{"offset":"bad","text":"x"}]'):
        _er(_DERR, ruby.decode_ruby_annotations, bad)
    for bad in ("[broken", '[{"kind":"unknown","text":"x"}]'):
        _er(_DERR, dm.decode_diff_json, bad)


def test_compute_diff_blocks_contracts() -> None:
    dm, eq, dl, ins = diff, diff.DiffEqualBlock, diff.DiffDeleteBlock, diff.DiffInsertBlock
    for loc, o, n, sp in _DEC(_DIFF_J):
        b = dm.compute_diff_blocks(o, n, locale=loc)
        assert b == _blks(sp) and _rec(b) == (o, n)
    o1 = "Para one alpha.\nShared middle paragraph.\nTail old word."
    n1 = "Para one beta.\nShared middle paragraph.\nTail new word."
    b1 = dm.compute_diff_blocks(o1, n1, locale="EN")
    assert _rec(b1) == (o1, n1) and b1[1] == eq(text="Shared middle paragraph.")
    assert isinstance(b1[0], dm.DiffReplaceBlock) and isinstance(b1[2], dm.DiffReplaceBlock)
    assert all(x.op != y.op for x, y in itertools.pairwise(b1[0].segments))
    db = dm.compute_diff_blocks("keep\ndrop1\ndrop2", "keep\n", locale="EN")
    assert _rec(db) == ("keep\ndrop1\ndrop2", "keep\n") and db[0] == eq(text="keep")
    ln_c = "星辰与雪景无法兼得。要么雪云盖住星空，要么星汉灿烂、夜空晴好。"
    ln_c += "在人间灯火明亮之处，若是天气好，更有可能是既无星辰，也无雪景。"
    rw = dm.compute_diff_blocks("？？？", ln_c, locale="CHS")
    assert rw == [dl(text="？？？"), ins(text=ln_c)] and _rec(rw) == ("？？？", ln_c)
    uo, un = "First sentence old.\nSecond sentence.", "First sentence new.\nInserted middle.\n"
    ub = dm.compute_diff_blocks(uo, un + "Second sentence.", locale="EN")
    assert _rec(ub) == (uo, un + "Second sentence.") and isinstance(ub[0], dm.DiffReplaceBlock)
    assert ub[1:] == _blks("+Inserted middle.|=Second sentence.")
    for tbl, rep_len, is_sh in ((_LOW_TBL, 27, False), (_SH_TBL, 26, True)):
        rows = [p.split("|") for p in tbl.split("||")]
        rows.append(["E", "same-aa-bb-cc-" + "d" * rep_len, "same+ee+ff+gg+" + "h" * rep_len])
        for lc, o, n in rows:
            b = dm.compute_diff_blocks(o, n, locale="CHS" if lc == "C" else "EN")
            exp_ok = len(b) == 1 and isinstance(b[0], dm.DiffReplaceBlock)
            assert _rec(b) == (o, n) and (exp_ok if is_sh else b == [dl(text=o), ins(text=n)])


def test_tokenize_pinyin_and_core_types() -> None:
    tm, ct, sk = tokenize, types, tokenize.chs_alpha_sort_key
    ns_s = "<i>Venti</i> and <I>BARBATOS</I>=<i>venti</i> and <i>barbatos</i>|"
    ns_s += "ＡＢＣ１２３　Ｆｕｌｌ=abc123 full|"
    ns_s += "Caf\u0065\u0301=caf\u00e9|plain ASCII 123=plain ascii 123"
    assert all(tm.normalize_for_search(a) == b for a, b in (p.split("=") for p in ns_s.split("|")))
    p, e, lx = tm.LITERAL_START_PREFIX, tm.LITERAL_END_SUFFIX, tm.literal_exact_tokens
    tl, tlu, lsw = tm.tokenize_literal, tm.tokenize_literal_unigrams, tm.literal_starts_with_tokens
    lbt, lut = tm.literal_bigram_tokens, tm.literal_unigram_tokens
    lus, lue = tm.literal_unigram_starts_with_tokens, tm.literal_unigram_exact_tokens
    assert (tm.MAX_SEARCH_QUERY_CHARS, tm.MAX_EXACT_TERMS, tm.MAX_EXACT_DEPTH) == (256, 32, 6)
    assert lx("Paimon") == lx("paimon") and lx("派蒙") != lx("派蒙！")
    assert lx("Paimon", case_sensitive=True) != lx("paimon", case_sensitive=True)
    assert lx("Caf\u0065\u0301") != lx("caf\u00e9") and tm.has_cjk("温迪Venti")
    assert not tm.has_cjk("Mondstadt 123") and lus("派蒙") == [(0, f"{p}派"), (2, "蒙")]
    assert lue("派蒙") == [(0, f"{p}派"), (3, f"蒙{e}")]
    assert lue("旅行者") == [(0, f"{p}旅"), (2, "行"), (4, f"者{e}")]
    assert tm.tokenize_bigram("A_风起之地!") == ["风起", "起之", "之地"]
    assert tm.tokenize_unigram("A_风起!") == ["a", "风", "起"]
    asc = "0123456789 abcdefghijklmnopqrstuvwxyz abcdefghijklmnopqrstuvwxyz"
    st_s = "Running_fast, 2026!=running fast 2026|...!!!___=|Caf\u00e9_2026!=caf\u00e9 2026"
    for a, b in (x.split("=") for x in f"{st_s}|ＡＢＣ_123! Café=abc 123 café".split("|")):
        assert tm.tokenize_stem_input(a) == b
    assert tm.tokenize_stem_input("".join(chr(c) for c in range(128))) == asc
    assert "pypinyin" not in sys.modules and sk("风起之地AB1") == "fengqizhidiab1"
    assert sk("ＡＢＣ风", max_chars=4) == "abcfeng"
    c_ = "import sys;from homodgcat.core.tokenize import chs_alpha_sort_key as s;"
    c_ += "assert s('蒙德HP100')=='mengdehp100' and 'pypinyin' not in sys.modules"
    cmd = [sys.executable, "-W", "error", "-c", c_]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", check=False)
    assert proc.returncode == 0, proc.stderr
    s_j = """\
["","   ","a","A","Aa","A\\u000ba","plain lowercase 123","Mixed Case\\nLine\\tTwo!","Paimon’s \
Adventure… — “Mondstadt” Café!","Éclair naïve ÜBER","ΟΔΥΣΣΕΥΣ","Σ","ΑΒΣ","ΣΑ","ΟΣ ","İ",\
"İSTANBUL","AİB","a\\u0001b","派蒙Paimon","z","Z"," \\n\\t\\r\\f","A\\nB\\tC\\rD\\fE","🌟",\
"A🌟B","Hello 🌟 WORLD!"]"""
    for s in (*_DEC(s_j), "AbCd123! " * 600, "Paimon’s — Café… " * 400):
        bc, uc, bs, us = tm.tokenize_literal_pair(s)
        assert (bc, uc) == tl(s, case_sensitive=False) and (bs, us) == tl(s, case_sensitive=True)
    assert lut("a b\nc\td\re\x0cf") == list("a\x01b\x02c\x03d\x05e\x06f")
    bads = ["", "   \t\n  ", *"\x01\x02\x03\x04\x05\x06\x07\x1f", "\x04P", "P\x07", "a\x01b"]
    for bad in (*bads, "a\x1fb"):
        ws = bad == "   \t\n  "
        for cs in (False, True):
            assert ws or (lbt(bad, case_sensitive=cs) == lut(bad, case_sensitive=cs) == [])
            assert (ws or lsw(bad, case_sensitive=cs) == []) and lx(bad, case_sensitive=cs) == []
        assert (ws or lus(bad) == []) and lue(bad) == []
    tl_s = f"|0|||风|0|{p}风 风{e}|风|İ|0|{p}i i\u0307 \u0307{e}|i \u0307|İ|1|{p}İ İ{e}|İ|"
    tl_s += f"A b!a|0|{p}a a\x01 \x01b b! !a a{e}|a \x01 b !|"
    tl_s += f"A b!a|1|{p}A A\x01 \x01b b! !a a{e}|A \x01 b ! a"
    xs_ = tl_s.split("|")
    for i in range(0, len(xs_), 4):
        assert tl(xs_[i], case_sensitive=xs_[i + 1] == "1") == (xs_[i + 2], xs_[i + 3])
    assert (tlu(""), tlu("风"), tlu("派蒙")) == ("", f"{p}风 风 风{e}", f"{p}派 派 蒙 蒙{e}")
    assert (lbt("风"), lut("风"), lsw("风")) == ([], ["风"], [f"{p}风"])
    assert (lx("风"), lus("风")) == ([f"{p}风", f"风{e}"], [(0, f"{p}风")])
    assert lue("风") == [(0, f"{p}风"), (2, f"风{e}")]
    for cs, a in ((False, "a"), (True, "A")):
        sw = [f"{p}{a}", f"{a}\x01", "\x01b", "b!"]
        assert tl("A b!", case_sensitive=cs) == (f"{p}{a} {a}\x01 \x01b b! !{e}", f"{a} \x01 b !")
        got = [fn("A b!", case_sensitive=cs) for fn in (lsw, lbt, lx, lut)]
        assert got == [sw, sw[1:], [*sw, f"!{e}"], [a, "\x01", "b", "!"]]
    fz_j = """\
[["Archon War",[["Archon",false],["War",false]]],["\\"Archon War\\" Celestia",\
[["Archon War",true],["Celestia",false]]],["\\"「派蒙」\\" 蒙德",[["「派蒙」",true],\
["蒙德",false]]],["\\" the \\" foo",[[" the ",true],["foo",false]]],["\\"\\" \\"   \\" ok",\
[["ok",false]]],["\\"\\"",[]],["\\"",[]],["pre \\"unclosed span",[["pre",false],\
["unclosed",false],["span",false]]]]"""
    for r, ex in _DEC(fz_j):
        assert tm.parse_fuzzy_query(r) == [tm.FuzzyQueryPart(t, q) for t, q in ex]
    i_s = "0:0:1 1234567890:0:1 -42:0:0 -42:1:1 -:1:0 :0:0 :1:0 12~3:0:0 ²:0:0 ١٢٣:0:0 １２３:0:0"
    for v, n, ex in (x.split(":") for x in f"{i_s} -²:1:0".split()):
        assert ct.is_ascii_int(v.replace("~", " "), allow_negative=n == "1") is (ex == "1")
    djb, nen = ct.decode_json_bytes, ct.normalize_excel_name
    assert djb(ct.UTF8_BOM_BYTES + b'{"k": [1, 2, 3]}') == {"k": [1, 2, 3]}
    assert djb(b'["ok"]') == ["ok"] and djb(b"") is None and djb(b"{corrupt", context="t") is None
    ex_t = (("AvatarExcelConfigData.json", "Avatar"), ("  WeaponExcelConfigData.JSON  ", "Weapon"))
    assert all(nen(r) == f"{e_}ExcelConfigData" for r, e_ in (*ex_t, ("NpcExcelConfigData", "Npc")))


def test_excel_localize_zstd_and_concurrency_resources(tmp_path: Path) -> None:
    el, rm, rc = excel_localize, resources, resources.resolve_build_concurrency
    r_j = '{"id":1001,"nameTextMapHash":1001,"tipsTextMapHashList":[2002,3003],"OBFUSCATEDK":4004,'
    can0 = el.format_canonical_excel_json([_DEC(r_j + '"nested":{"descTextMapHash":2002}}')])
    lines, vh0 = can0.decode().splitlines(), {1001, 2002, 3003, 4004}
    lh = el.collect_line_hashes(lines, accepted_paths={("OBFUSCATEDK",)}, valid_hashes=vh0)
    assert [k for _, k in lh] == ["1001", "2002", "3003", "4004", "2002"]
    assert all('"id":' not in lines[ln - 1] for ln, _ in lh)
    s = el.summarize_line_hashes(lh)
    edge = [(1, "4294967295"), (1, "-12345"), (1000, "0"), (1005, "non_int_key")]
    assert (s["2002"][1], s["1001"][1]) == (2, 1)
    assert all(el.decode_line_hashes(el.encode_line_hashes(x)) == x for x in (lh, [], edge))
    tp_s = "nameTextMapHash tipsTextMapHashList OBFUSCATEDK nested.descTextMapHash"
    tp = {tuple(x.split(".")) for x in tp_s.split()}
    fl = el.index_record_field_lines(lines[1:-1], start_line=2, target_paths=tp)
    fks = ("nameTextMapHash", "tipsTextMapHashList[0]", "tipsTextMapHashList[1]", "OBFUSCATEDK")
    assert el.find_top_level_record_spans(lines) == [(2, len(lines) - 1)]
    assert "nested.descTextMapHash" in fl
    assert [fl[k] for k in fks] == [s[h][0] for h in ("1001", "2002", "3003", "4004")]
    bd_j = """\
{"id_field":"itemId","field_summaries":[{"field":"nameTextMapHash","modified":1}],"records":\
[{"change_kind":"modified","record_id":"1001","new_line":2,"fields":[{"kind":"modified",\
"field":"nameTextMapHash","old_text_key":"1001","new_text_key":"1001","new_line":4}]}]}"""
    bd = _DEC(bd_j)
    bd["records"][0]["fields"][0]["diff"] = diff.compute_diff_blocks("Old", "New", locale="EN")
    blob, dec = msgspec.convert(bd, el.ExcelDiffBlob), el.decode_excel_diff_blob
    assert dec(el.encode_excel_diff_blob(blob)) == blob and dec(b"") == el.ExcelDiffBlob()
    vh, pays = {1001, 2002, -3003, 4004, 5005}, _DEC(_PAR_JSON)
    m_s = "nameTextMapHash:0:0|nameTextMapHash:0:1|titleTextMapHash,descTextMapHash,tags:0:1|"
    m_s += "nameTextMapHash,sub:1:1|nested.innerHash:0:1|matrix:0:1"
    fn = partial(el.collect_line_hashes_from_canonical_bytes, valid_hashes=vh)
    for pay, spec in zip(pays, m_s.split("|"), strict=True):
        ps, d_f, i_f = spec.split(":")
        ap, dod, inc = {tuple(x.split(".")) for x in ps.split(",")}, d_f == "1", i_f == "1"
        can = el.format_canonical_excel_json(pay)
        ls = can.decode("utf-8").splitlines()
        exp = el.collect_line_hashes(ls, accepted_paths=ap, valid_hashes=vh, is_dict_of_dicts=dod)
        p_ = partial(fn, accepted_paths=ap, payload=pay)
        assert p_(can, is_dict_of_dicts=dod, explicit_paths_included=inc) == (exp, len(ls))
    for smpl in (b"", b"short", b"{" + b'"k": "v",' * 500 + b'"z": 1}', bytes(range(256)) * 64):
        for lv in (9, 3):
            assert codec.zstd_compress(smpl, level=lv) == std_zstd.compress(smpl, level=lv)
    assert all(rm.memory_worker_cap(mb) is None for mb in (None, 0, -1))
    assert [rm.memory_worker_cap(g * _GIB) for g in (8, 12, 16, 24, 32)] == [1, 2, 4, 8, 11]
    cap48, det = rm.memory_worker_cap(48 * _GIB), rm.detect_memory_bytes()
    assert cap48 is not None and cap48 >= 14 and (det is None or det > 0)
    auto_c, w_cs = _DEC(_CONC_JSON)
    for cpu, gb, exp_l in auto_c:
        c = rc(cpu_count=cpu, memory_bytes=gb * _GIB)
        assert list(dataclasses.astuple(c)) == exp_l
        assert not c.dialogue_overlap or c.text_workers + c.dialogue_workers <= c.workers
    assert (rm.DEFAULT_WORKERS_CAP, rm.MAX_TEXT_WORKERS, rm.MAX_DIALOGUE_WORKERS) == (16, 12, 4)
    c1 = rc(cpu_count=1, auto_detect_memory=False)
    assert (c1.workers, c1.dialogue_overlap, c1.sqlite_threads) == (1, False, 0)
    assert all(list(dataclasses.astuple(rc(w))) == e for w, e in w_cs)
    for w in range(1, 20):
        c = rc(w)
        assert not c.dialogue_overlap or c.text_workers + c.dialogue_workers <= c.workers
        assert rc(c.tantivy_workers).tantivy_workers == c.tantivy_workers
        assert rc(c.schema_workers).schema_workers == c.schema_workers
    for bw in (0, -2):
        _er(ValueError, rc, bw, match="workers must be >= 1")
    root, v1_r, rcg = tmp_path / "cg", tmp_path / "cgv1", rm.read_cgroup_memory_limit
    cg_s = f"""\
cg/memory.max=max|cg/user.slice/memory.max={16 * _GIB}|cg/user.slice/app.scope/memory.max=\
{12 * _GIB}|p2=0::/user.slice/app.scope|cgv1/memory/memory.limit_in_bytes={1 << 62}|\
cgv1/memory/docker/cid1/memory.limit_in_bytes={8 * _GIB}|p1=5:cpu,memory:/docker/cid1"""
    for rel, txt in (x.split("=", 1) for x in cg_s.split("|")):
        (fp := tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(f"{txt}\n", encoding="utf-8")
    p2, p1 = tmp_path / "p2", tmp_path / "p1"
    for p_, r_, ev in (
        (p2, root, 12 * _GIB),
        (p1, v1_r, 8 * _GIB),
        (tmp_path / "m", tmp_path / "e", None),
    ):
        assert rcg(proc_cgroup_path=p_, cgroup_root=r_) == ev
    (root / "user.slice/app.scope/memory.max").write_text("max\n", encoding="utf-8")
    assert rcg(proc_cgroup_path=p2, cgroup_root=root) == 16 * _GIB
