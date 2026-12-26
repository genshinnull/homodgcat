from __future__ import annotations

import itertools
import subprocess
import sys
from compression import zstd as std_zstd
from pathlib import Path
from typing import Literal

import msgspec
import pytest

from homodgcat.core import codec as codec_mod
from homodgcat.core import diff as diff_mod
from homodgcat.core import excel_localize as excel_loc
from homodgcat.core import resources as resources_mod
from homodgcat.core import ruby
from homodgcat.core import tokenize as tokenize_mod
from homodgcat.core import types as core_types
from homodgcat.core import version as version_mod

from ._fixtures import assert_raises


def _rep(*segs: tuple[Literal["equal", "delete", "insert"], str]) -> diff_mod.DiffReplaceBlock:
    return diff_mod.DiffReplaceBlock(
        segments=[diff_mod.InlineDiffSegment(op=op, text=t) for op, t in segs]
    )


def _reconstruct(blocks: list[diff_mod.DiffBlock]) -> tuple[str, str]:
    old_l: list[str] = []
    new_l: list[str] = []
    for blk in blocks:
        if isinstance(blk, diff_mod.DiffReplaceBlock):
            assert all("\n" not in s.text for s in blk.segments)
            old_l.append("".join(s.text for s in blk.segments if s.op in ("equal", "delete")))
            new_l.append("".join(s.text for s in blk.segments if s.op in ("equal", "insert")))
            continue
        assert "\n" not in blk.text
        if not isinstance(blk, diff_mod.DiffInsertBlock):
            old_l.append(blk.text)
        if not isinstance(blk, diff_mod.DiffDeleteBlock):
            new_l.append(blk.text)
    return "\n".join(old_l), "\n".join(new_l)


_EQ, _DEL, _INS = diff_mod.DiffEqualBlock, diff_mod.DiffDeleteBlock, diff_mod.DiffInsertBlock
_VER_CASES: list[tuple[str, int, core_types.Channel]] = [
    *(("0.9", 900, "REL"), ("1.0", 10_000, "REL"), ("7.2", 70_200, "REL")),
    *(("10.99", 109_900, "REL"), ("0.0", 0, "REL"), ("7.2.50", 70_250, "BETA")),
    *(("7.2.51", 70_251, "BETA"), ("7.2.59", 70_259, "BETA"), ("12.0.55", 120_055, "BETA")),
]
_BAD_VERS = [
    *("", "7", "07.2", "7.02", "7.100", "7.2.0", "7.2.49", "7.2.60"),
    *("7.2.050", "7.2.5x", "7.2.50.1", " 7.2", "7.2 ", "-1.0", "v7.2"),
]
_BAD_CODES = [True, False, -1, -10_000, 70_201, 70_249, 70_260, 70_299]
_DECODE_ERR = (msgspec.DecodeError, msgspec.ValidationError)
_R_CAT = _rep(("equal", "The "), ("delete", "cat"), ("insert", "car"), ("equal", " sat."))
_R_POEM = _rep(("delete", "旧"), ("insert", "新"), ("equal", "版蒙德诗歌"))
_ML_BLK = [_EQ(text="首行"), _INS(text="新增中行"), _EQ(text="尾行")]
_DIFF_CASES: list[tuple[core_types.Locale, str, str, list[diff_mod.DiffBlock]]] = [
    ("CHS", "", "", []),
    ("EN", "same", "same", [_EQ(text="same")]),
    ("EN", "The cat sat.", "The car sat.", [_R_CAT]),
    ("CHS", "旧版蒙德诗歌", "新版蒙德诗歌", [_R_POEM]),
    ("EN", "Hello world", "Hello", [_rep(("equal", "Hello"), ("delete", " world"))]),
    ("CHS", "首行\n尾行", "首行\n新增中行\n尾行", _ML_BLK),
]
_L1 = "那是她从自己唯一的主人那里取得，作为嘉奖的饰品。"
_L2 = "翠玉雕琢的步摇，曾被某位乐师珍重地收于妆匣。"
_LOW_SIM: list[tuple[core_types.Locale, str, str]] = [
    ("CHS", "？？？", "新标题"),
    ("EN", "Old", "New"),
    ("CHS", "甲乙丙丁戊己庚辛壬癸子丑寅", "甲天地玄黄宇宙洪荒日月盈昃"),
    ("CHS", "甲乙丙丁戊己", "甲天地玄黄宇"),
    ("CHS", "「赤目的阿掘」", "「刃连岛秀满」"),
    ("CHS", "「甲」「乙」「丙」「丁」「戊」", "「天」「地」「玄」「黄」「宇」"),
    ("CHS", "甲_乙", "丙_丁"),
    ("CHS", _L1, _L2),
    ("EN", "A B", "C D"),
    ("EN", "foo _ bar", "baz _ qux"),
    ("EN", '"Amanojaku Ietoshi"', '"Prodigal Jiroumasaichi"'),
    ("EN", "Icebreaker's Doom", "Frozen Homeland's Demise"),
    ("EN", "Favorite Food", "Ganyu's Troubles"),
    (
        "EN",
        "The red fox jumps over the lazy brown dog now",
        "One big cat leaps past the wild black rat yes",
    ),
    ("EN", "same-aa-bb-cc-" + "d" * 27, "same+ee+ff+gg+" + "h" * 27),
]
_SHORT_OLAP: list[tuple[core_types.Locale, str, str]] = [
    ("CHS", "甲乙丙丁戊", "甲天地玄黄"),
    ("CHS", "旅人的羽饰", "归乡之羽"),
    ("CHS", "……", "「……」"),
    ("EN", "...", '"..."'),
    ("EN", "same-aa-bb-cc-" + "d" * 26, "same+ee+ff+gg+" + "h" * 26),
    ("EN", "Cooking Tutorial", "The Art of Cooking"),
]
_NORM_CASES = [
    ("<i>Venti</i> and <I>BARBATOS</I>", "<i>venti</i> and <i>barbatos</i>"),
    *(("ＡＢＣ１２３　Ｆｕｌｌ", "abc123 full"), ("Caf\u0065\u0301", "caf\u00e9")),
    ("plain ASCII 123", "plain ascii 123"),
]
_FUZZY_CASES: list[tuple[str, list[tuple[str, bool]]]] = [
    ("Archon War", [("Archon", False), ("War", False)]),
    ('"Archon War" Celestia', [("Archon War", True), ("Celestia", False)]),
    ('"「派蒙」" 蒙德', [("「派蒙」", True), ("蒙德", False)]),
    ('" the " foo', [(" the ", True), ("foo", False)]),
    *(('"" "   " ok', [("ok", False)]), ('""', []), ('"', [])),
    ('pre "unclosed span', [("pre", False), ("unclosed", False), ("span", False)]),
]
_INT_CASES = [
    *(("0", False, True), ("1234567890", False, True), ("-42", False, False), ("-42", True, True)),
    *(("-", True, False), ("", False, False), ("", True, False), ("12 3", False, False)),
    *(("²", False, False), ("١٢٣", False, False), ("１２３", False, False), ("-²", True, False)),
]
_EXCEL_NAMES = [
    ("AvatarExcelConfigData.json", "AvatarExcelConfigData"),
    ("  WeaponExcelConfigData.JSON  ", "WeaponExcelConfigData"),
    ("NpcExcelConfigData", "NpcExcelConfigData"),
]


class TestCoreContracts:
    @pytest.mark.parametrize(("label", "code", "channel"), _VER_CASES)
    def test_version_parse_encode_round_trip(
        self, label: str, code: int, channel: core_types.Channel
    ) -> None:
        p = version_mod.parse_version(label)
        assert (p.code, p.label, p.channel) == (code, label, channel)
        assert version_mod.encode_version(label) == code
        assert version_mod.encode_version(label, channel=channel) == code
        assert (
            version_mod.version_channel(code),
            version_mod.format_version(code),
        ) == (channel, label)

    def test_version_chronological_ordering(self) -> None:
        lbls = [
            *("0.9", "1.0", "1.6", "2.0", "6.7", "7.1"),
            *("7.2", "7.2.50", "7.2.51", "7.2.59", "7.3"),
        ]
        parsed = [version_mod.parse_version(x) for x in lbls]
        rev = parsed[::-1]
        assert sorted(rev) == parsed and [v.code for v in parsed] == sorted(v.code for v in parsed)

    @pytest.mark.parametrize(
        ("ver_in", "exp"), [("7.2.50", "7.2.5x"), ("7.2.59", "7.2.5x"), ("10.0.51", "10.0.5x")]
    )
    def test_beta_series_label_valid(self, ver_in: str, exp: str) -> None:
        assert version_mod.beta_series_label(ver_in) == exp
        assert version_mod.beta_series_label(version_mod.parse_version(ver_in)) == exp

    def test_beta_series_label_rejects_rel(self) -> None:
        for arg in ("7.2", version_mod.parse_version("7.2")):
            assert_raises(ValueError, version_mod.beta_series_label, arg)

    @pytest.mark.parametrize("bad_label", _BAD_VERS)
    def test_parse_version_rejects_invalid_strings(self, bad_label: str) -> None:
        assert_raises(ValueError, version_mod.parse_version, bad_label)
        assert_raises(ValueError, version_mod.encode_version, bad_label)

    def test_parse_version_channel_mismatch_rejected(self) -> None:
        assert_raises(ValueError, version_mod.parse_version, "7.2", channel="BETA")
        assert_raises(ValueError, version_mod.parse_version, "7.2.50", channel="REL")

    @pytest.mark.parametrize("bad_code", _BAD_CODES)
    def test_version_code_rejects_invalid_and_bool_codes(self, bad_code: int) -> None:
        for fn in (
            version_mod.version_channel,
            version_mod.format_version,
        ):
            assert_raises(ValueError, fn, bad_code)

    def test_ruby_codec_round_trip_and_corruption(self) -> None:
        assert ruby.encode_ruby_annotations([]) == "" and ruby.decode_ruby_annotations("") == []
        ra = ruby.RubyAnnotation
        r = [ra(offset=0, text="风神", kind="S"), ra(offset=4, text="Barbatos", kind="D")]
        r.append(ra(offset=10, text="plain", kind=None))
        enc = ruby.encode_ruby_annotations(r)
        assert enc.startswith("[") and ruby.decode_ruby_annotations(enc) == r
        for bad in ("{not valid json", '[{"offset":"bad","text":"x"}]'):
            assert_raises(_DECODE_ERR, ruby.decode_ruby_annotations, bad)

    def test_diff_codec_round_trip_and_corruption(self) -> None:
        assert diff_mod.encode_diff_json([]) == "" and diff_mod.decode_diff_json("") == []
        rep = _rep(("equal", "Hello "), ("delete", "old"), ("insert", "new"))
        blks: list[diff_mod.DiffBlock] = [_EQ(text="Intro"), rep, _DEL(text="removed line")]
        blks.append(_INS(text="added line"))
        enc = diff_mod.encode_diff_json(blks)
        assert '"kind":"equal"' in enc and '"kind":"replace"' in enc
        assert diff_mod.decode_diff_json(enc) == blks
        for bad in ("[broken", '[{"kind":"unknown","text":"x"}]'):
            assert_raises(_DECODE_ERR, diff_mod.decode_diff_json, bad)

    @pytest.mark.parametrize(("locale", "old_t", "new_t", "exp"), _DIFF_CASES)
    def test_compute_diff_blocks_locale_granularity(
        self, locale: core_types.Locale, old_t: str, new_t: str, exp: list[diff_mod.DiffBlock]
    ) -> None:
        blks = diff_mod.compute_diff_blocks(old_t, new_t, locale=locale)
        assert blks == exp and _reconstruct(blks) == (old_t, new_t)

    def test_compute_diff_blocks_multiline_scoping_rewrites_and_alignment(self) -> None:
        old_d = "Para one alpha.\nShared middle paragraph.\nTail old word."
        new_d = "Para one beta.\nShared middle paragraph.\nTail new word."
        blks = diff_mod.compute_diff_blocks(old_d, new_d, locale="EN")
        assert _reconstruct(blks) == (old_d, new_d) and isinstance(
            blks[0], diff_mod.DiffReplaceBlock
        )
        assert all(a.op != b.op for a, b in itertools.pairwise(blks[0].segments))
        assert blks[1] == _EQ(text="Shared middle paragraph.")
        assert isinstance(blks[2], diff_mod.DiffReplaceBlock)
        dblks = diff_mod.compute_diff_blocks("keep\ndrop1\ndrop2", "keep\n", locale="EN")
        assert _reconstruct(dblks) == ("keep\ndrop1\ndrop2", "keep\n")
        assert dblks[0] == _EQ(text="keep")
        long_n = (
            "星辰与雪景无法兼得。要么雪云盖住星空，要么星汉灿烂、夜空晴好。"
            "在人间灯火明亮之处，若是天气好，更有可能是既无星辰，也无雪景。"
        )
        rw = diff_mod.compute_diff_blocks("？？？", long_n, locale="CHS")
        assert rw == [_DEL(text="？？？"), _INS(text=long_n)] and _reconstruct(rw) == (
            "？？？",
            long_n,
        )
        u_old = "First sentence old.\nSecond sentence."
        u_new = "First sentence new.\nInserted middle.\nSecond sentence."
        ub = diff_mod.compute_diff_blocks(u_old, u_new, locale="EN")
        assert _reconstruct(ub) == (u_old, u_new) and isinstance(ub[0], diff_mod.DiffReplaceBlock)
        assert ub[1:] == [_INS(text="Inserted middle."), _EQ(text="Second sentence.")]
        ws_old = "A B C D E F\nkeep"
        ws_new = "A G H I J K\nM N O P Q R\nkeep"
        ws_b = diff_mod.compute_diff_blocks(ws_old, ws_new, locale="EN")
        assert ws_b == [
            _DEL(text="A B C D E F"),
            _INS(text="A G H I J K"),
            _INS(text="M N O P Q R"),
            _EQ(text="keep"),
        ]
        assert _reconstruct(ws_b) == (ws_old, ws_new)
        chs_p_old, chs_p_new = "「甲乙」\n保留", "「丙丁」\n新增\n保留"
        chs_p_b = diff_mod.compute_diff_blocks(chs_p_old, chs_p_new, locale="CHS")
        assert chs_p_b == [
            _DEL(text="「甲乙」"),
            _INS(text="「丙丁」"),
            _INS(text="新增"),
            _EQ(text="保留"),
        ]
        assert _reconstruct(chs_p_b) == (chs_p_old, chs_p_new)

    @pytest.mark.parametrize(("locale", "old_t", "new_t"), _LOW_SIM)
    def test_compute_diff_blocks_low_similarity_or_disjoint_falls_back_to_delete_insert(
        self, locale: core_types.Locale, old_t: str, new_t: str
    ) -> None:
        blks = diff_mod.compute_diff_blocks(old_t, new_t, locale=locale)
        assert blks == [_DEL(text=old_t), _INS(text=new_t)] and _reconstruct(blks) == (old_t, new_t)

    @pytest.mark.parametrize(("locale", "old_t", "new_t"), _SHORT_OLAP)
    def test_compute_diff_blocks_short_line_with_overlap_uses_inline_replace(
        self, locale: core_types.Locale, old_t: str, new_t: str
    ) -> None:
        blks = diff_mod.compute_diff_blocks(old_t, new_t, locale=locale)
        assert len(blks) == 1 and isinstance(blks[0], diff_mod.DiffReplaceBlock)
        assert _reconstruct(blks) == (old_t, new_t)

    @pytest.mark.parametrize(("raw", "expected"), _NORM_CASES)
    def test_normalize_for_search(self, raw: str, expected: str) -> None:
        assert tokenize_mod.normalize_for_search(raw) == expected

    def test_literal_token_bounds_and_sentinel_helpers(self) -> None:
        assert (
            tokenize_mod.MAX_SEARCH_QUERY_CHARS,
            tokenize_mod.MAX_EXACT_TERMS,
            tokenize_mod.MAX_EXACT_DEPTH,
        ) == (256, 32, 6)
        assert tokenize_mod.literal_exact_tokens("") == []
        assert tokenize_mod.literal_exact_tokens("   \t\n  ") == []
        assert tokenize_mod.literal_unigram_exact_tokens("") == []
        assert tokenize_mod.literal_unigram_exact_tokens("   \t\n  ") == []
        assert tokenize_mod.literal_exact_tokens("Paimon") == tokenize_mod.literal_exact_tokens(
            "paimon"
        )
        assert tokenize_mod.literal_exact_tokens(
            "Paimon", case_sensitive=True
        ) != tokenize_mod.literal_exact_tokens("paimon", case_sensitive=True)
        assert tokenize_mod.literal_exact_tokens("派蒙") != tokenize_mod.literal_exact_tokens(
            "派蒙！"
        )
        assert tokenize_mod.literal_exact_tokens("Caf\u0065\u0301") != (
            tokenize_mod.literal_exact_tokens("caf\u00e9")
        )
        assert tokenize_mod.literal_unigram_exact_tokens("派蒙") == [
            (0, f"{tokenize_mod.LITERAL_START_PREFIX}派"),
            (3, f"蒙{tokenize_mod.LITERAL_END_SUFFIX}"),
        ]
        assert tokenize_mod.literal_unigram_exact_tokens("旅行者") == [
            (0, f"{tokenize_mod.LITERAL_START_PREFIX}旅"),
            (2, "行"),
            (4, f"者{tokenize_mod.LITERAL_END_SUFFIX}"),
        ]
        assert tokenize_mod.literal_unigram_starts_with_tokens("派蒙") == [
            (0, f"{tokenize_mod.LITERAL_START_PREFIX}派"),
            (2, "蒙"),
        ]

    def test_tokenizers_and_cjk_detection(self) -> None:
        assert tokenize_mod.has_cjk("温迪Venti") is True
        assert tokenize_mod.has_cjk("Mondstadt 123") is False
        assert tokenize_mod.tokenize_bigram("A_风起之地!") == ["风起", "起之", "之地"]
        assert tokenize_mod.tokenize_unigram("A_风起!") == ["a", "风", "起"]
        assert tokenize_mod.tokenize_stem_input("Running_fast, 2026!") == "running fast 2026"
        assert tokenize_mod.tokenize_stem_input("...!!!___") == ""
        assert tokenize_mod.tokenize_stem_input("Caf\u00e9_2026!") == "caf\u00e9 2026"
        assert "pypinyin" not in sys.modules
        assert tokenize_mod.chs_alpha_sort_key("风起之地AB1") == "fengqizhidiab1"
        assert tokenize_mod.chs_alpha_sort_key("ＡＢＣ风", max_chars=4) == "abcfeng"

    def test_pinyin_loading_emits_no_warnings_and_skips_pypinyin_import(self) -> None:
        code = (
            "import sys; "
            "from homodgcat.core import tokenize as tokenize_mod; "
            "assert tokenize_mod.chs_alpha_sort_key('蒙德HP100') == 'mengdehp100'; "
            "assert 'pypinyin' not in sys.modules"
        )
        proc = subprocess.run(
            [sys.executable, "-W", "error", "-c", code],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert proc.returncode == 0, proc.stderr

    def test_paired_literal_helpers_match_single_helpers(self) -> None:
        samples = [
            "",
            "   ",
            "a",
            "A",
            "Aa",
            "A\x0ba",
            "plain lowercase 123",
            "Mixed Case\nLine\tTwo!",
            "Paimon’s Adventure… — “Mondstadt” Café!",
            "Éclair naïve ÜBER",
            "ΟΔΥΣΣΕΥΣ",
            "Σ",
            "ΑΒΣ",
            "ΣΑ",
            "ΟΣ ",
            "İ",
            "İSTANBUL",
            "AİB",
            "a\x01b",
            "派蒙Paimon",
            "z",
            "Z",
            " \n\t\r\x0c",
            "A\nB\tC\rD\x0cE",
            "🌟",
            "A🌟B",
            "Hello 🌟 WORLD!",
            "AbCd123! " * 600,
            "Paimon’s — Café… " * 400,
        ]
        for s in samples:
            bi_ci, uni_ci, bi_cs, uni_cs = tokenize_mod.tokenize_literal_pair(s)
            assert (bi_ci, uni_ci) == tokenize_mod.tokenize_literal(s, case_sensitive=False)
            assert (bi_cs, uni_cs) == tokenize_mod.tokenize_literal(s, case_sensitive=True)

        all_ascii = "".join(chr(cp) for cp in range(128))
        assert tokenize_mod.tokenize_stem_input(all_ascii) == (
            "0123456789 abcdefghijklmnopqrstuvwxyz abcdefghijklmnopqrstuvwxyz"
        )
        assert tokenize_mod.tokenize_stem_input("ＡＢＣ_123! Café") == "abc 123 café"

    def test_literal_tokenizers_and_sentinel_guards(self) -> None:
        p = tokenize_mod.LITERAL_START_PREFIX
        e = tokenize_mod.LITERAL_END_SUFFIX
        assert tokenize_mod.literal_unigram_tokens("a b\nc\td\re\x0cf") == list(
            "a\x01b\x02c\x03d\x05e\x06f"
        )
        assert tokenize_mod.tokenize_literal("") == ("", "")
        assert tokenize_mod.tokenize_literal_unigrams("") == ""
        assert tokenize_mod.literal_bigram_tokens("") == []
        assert tokenize_mod.literal_unigram_tokens("") == []
        assert tokenize_mod.literal_starts_with_tokens("") == []
        assert tokenize_mod.literal_exact_tokens("") == []
        assert tokenize_mod.literal_unigram_starts_with_tokens("") == []
        assert tokenize_mod.literal_unigram_exact_tokens("") == []
        bads = (
            "\x01",
            "\x02",
            "\x03",
            "\x04",
            "\x04P",
            "\x05",
            "\x06",
            "\x07",
            "P\x07",
            "\x1f",
            "a\x01b",
            "a\x1fb",
        )
        for bad in bads:
            for cs in (False, True):
                assert tokenize_mod.literal_bigram_tokens(bad, case_sensitive=cs) == []
                assert tokenize_mod.literal_unigram_tokens(bad, case_sensitive=cs) == []
                assert tokenize_mod.literal_starts_with_tokens(bad, case_sensitive=cs) == []
                assert tokenize_mod.literal_exact_tokens(bad, case_sensitive=cs) == []
            assert tokenize_mod.literal_unigram_starts_with_tokens(bad) == []
            assert tokenize_mod.literal_unigram_exact_tokens(bad) == []
        assert tokenize_mod.tokenize_literal("风") == (f"{p}风 风{e}", "风")
        assert tokenize_mod.tokenize_literal_unigrams("风") == f"{p}风 风 风{e}"
        assert tokenize_mod.tokenize_literal_unigrams("派蒙") == f"{p}派 派 蒙 蒙{e}"
        assert tokenize_mod.literal_bigram_tokens("风") == []
        assert tokenize_mod.literal_unigram_tokens("风") == ["风"]
        assert tokenize_mod.literal_starts_with_tokens("风") == [f"{p}风"]
        assert tokenize_mod.literal_exact_tokens("风") == [f"{p}风", f"风{e}"]
        assert tokenize_mod.literal_unigram_starts_with_tokens("风") == [(0, f"{p}风")]
        assert tokenize_mod.literal_unigram_exact_tokens("风") == [(0, f"{p}风"), (2, f"风{e}")]
        assert tokenize_mod.tokenize_literal("İ") == (
            f"{p}i i\u0307 \u0307{e}",
            "i \u0307",
        )
        assert tokenize_mod.tokenize_literal("İ", case_sensitive=True) == (
            f"{p}İ İ{e}",
            "İ",
        )
        assert tokenize_mod.tokenize_literal("A b!a") == (
            f"{p}a a\x01 \x01b b! !a a{e}",
            "a \x01 b !",
        )
        assert tokenize_mod.tokenize_literal("A b!a", case_sensitive=True) == (
            f"{p}A A\x01 \x01b b! !a a{e}",
            "A \x01 b ! a",
        )
        assert tokenize_mod.tokenize_literal("A b!") == (
            f"{p}a a\x01 \x01b b! !{e}",
            "a \x01 b !",
        )
        assert tokenize_mod.tokenize_literal("A b!", case_sensitive=True) == (
            f"{p}A A\x01 \x01b b! !{e}",
            "A \x01 b !",
        )
        assert tokenize_mod.literal_starts_with_tokens("A b!") == [f"{p}a", "a\x01", "\x01b", "b!"]
        assert tokenize_mod.literal_starts_with_tokens("A b!", case_sensitive=True) == [
            f"{p}A",
            "A\x01",
            "\x01b",
            "b!",
        ]
        assert tokenize_mod.literal_exact_tokens("A b!") == [
            f"{p}a",
            "a\x01",
            "\x01b",
            "b!",
            f"!{e}",
        ]
        assert tokenize_mod.literal_exact_tokens("A b!", case_sensitive=True) == [
            f"{p}A",
            "A\x01",
            "\x01b",
            "b!",
            f"!{e}",
        ]
        assert tokenize_mod.literal_bigram_tokens("A b!") == ["a\x01", "\x01b", "b!"]
        assert tokenize_mod.literal_bigram_tokens("A b!", case_sensitive=True) == [
            "A\x01",
            "\x01b",
            "b!",
        ]
        assert tokenize_mod.literal_unigram_tokens("A b!") == ["a", "\x01", "b", "!"]
        assert tokenize_mod.literal_unigram_tokens("A b!", case_sensitive=True) == [
            "A",
            "\x01",
            "b",
            "!",
        ]

    @pytest.mark.parametrize(("raw", "expected"), _FUZZY_CASES)
    def test_parse_fuzzy_query_quotes_and_unmatched_fallback(
        self, raw: str, expected: list[tuple[str, bool]]
    ) -> None:
        assert tokenize_mod.parse_fuzzy_query(raw) == [
            tokenize_mod.FuzzyQueryPart(t, q) for t, q in expected
        ]

    @pytest.mark.parametrize(("value", "allow_negative", "expected"), _INT_CASES)
    def test_is_ascii_int(self, value: str, allow_negative: bool, expected: bool) -> None:
        assert core_types.is_ascii_int(value, allow_negative=allow_negative) is expected

    def test_decode_json_bytes_bom_and_corrupt_fallback(self) -> None:
        assert core_types.decode_json_bytes(core_types.UTF8_BOM_BYTES + b'{"k": [1, 2, 3]}') == {
            "k": [1, 2, 3]
        }
        assert core_types.decode_json_bytes(b'["ok"]') == ["ok"]
        assert core_types.decode_json_bytes(b"{corrupt", context="unit-test") is None
        assert core_types.decode_json_bytes(b"") is None

    @pytest.mark.parametrize(("raw", "expected"), _EXCEL_NAMES)
    def test_normalize_excel_name(self, raw: str, expected: str) -> None:
        assert core_types.normalize_excel_name(raw) == expected

    def test_excel_localize_line_hashes_spans_and_roundtrips(self) -> None:
        row = {
            "id": 1001,
            "nameTextMapHash": 1001,
            "tipsTextMapHashList": [2002, 3003],
            "OBFUSCATEDK": 4004,
            "nested": {"descTextMapHash": 2002},
        }
        lines = excel_loc.format_canonical_excel_json([row]).decode("utf-8").splitlines()
        vh = {1001, 2002, 3003, 4004}
        lh = excel_loc.collect_line_hashes(
            lines, accepted_paths={("OBFUSCATEDK",)}, valid_hashes=vh
        )
        assert [k for _, k in lh] == ["1001", "2002", "3003", "4004", "2002"]
        assert all('"id":' not in lines[ln - 1] for ln, _ in lh)
        s = excel_loc.summarize_line_hashes(lh)
        assert (s["2002"][1], s["1001"][1]) == (2, 1)
        assert excel_loc.decode_line_hashes(excel_loc.encode_line_hashes(lh)) == lh
        assert excel_loc.decode_line_hashes(excel_loc.encode_line_hashes([])) == []
        edge_lh = [(1, "4294967295"), (1, "-12345"), (1000, "0"), (1005, "non_int_key")]
        assert excel_loc.decode_line_hashes(excel_loc.encode_line_hashes(edge_lh)) == edge_lh
        spans = excel_loc.find_top_level_record_spans(lines)
        assert spans == [(2, len(lines) - 1)]
        tp = {("nameTextMapHash",), ("tipsTextMapHashList",), ("OBFUSCATEDK",)}
        tp.add(("nested", "descTextMapHash"))
        rec_l = lines[spans[0][0] - 1 : spans[0][1]]
        fl = excel_loc.index_record_field_lines(rec_l, start_line=spans[0][0], target_paths=tp)
        assert (fl["nameTextMapHash"], fl["tipsTextMapHashList[0]"]) == (s["1001"][0], s["2002"][0])
        assert (fl["tipsTextMapHashList[1]"], fl["OBFUSCATEDK"]) == (s["3003"][0], s["4004"][0])
        assert "nested.descTextMapHash" in fl
        db = diff_mod.compute_diff_blocks("Old", "New", locale="EN")
        mod = excel_loc.ModifiedExcelField(
            field="nameTextMapHash",
            old_text_key="1001",
            new_text_key="1001",
            diff=db,
            new_line=4,
        )
        rec = excel_loc.ExcelDiffRecord(
            change_kind="modified", record_id="1001", new_line=2, fields=[mod]
        )
        f_sum = [excel_loc.ExcelFieldDiffSummary(field="nameTextMapHash", modified=1)]
        blob = excel_loc.ExcelDiffBlob(id_field="itemId", field_summaries=f_sum, records=[rec])
        assert excel_loc.decode_excel_diff_blob(excel_loc.encode_excel_diff_blob(blob)) == blob
        assert excel_loc.decode_excel_diff_blob(b"") == excel_loc.ExcelDiffBlob()


class TestBuildConcurrencyResources:
    def test_memory_cap_and_auto_concurrency_scaling(self) -> None:
        gib = 1024**3
        assert resources_mod.memory_worker_cap(None) is None
        assert resources_mod.memory_worker_cap(0) is None
        assert resources_mod.memory_worker_cap(-1) is None
        assert resources_mod.memory_worker_cap(8 * gib) == 1
        assert resources_mod.memory_worker_cap(12 * gib) == 2
        assert resources_mod.memory_worker_cap(16 * gib) == 4
        assert resources_mod.memory_worker_cap(24 * gib) == 8
        assert resources_mod.memory_worker_cap(32 * gib) == 11
        cap48 = resources_mod.memory_worker_cap(48 * gib)
        assert cap48 is not None and cap48 >= 14

        c8 = resources_mod.resolve_build_concurrency(cpu_count=14, memory_bytes=8 * gib)
        assert (c8.workers, c8.schema_workers, c8.text_workers) == (1, 1, 1)
        assert (c8.dialogue_overlap, c8.dialogue_workers) == (False, 1)
        assert (c8.sqlite_threads, c8.tantivy_workers, c8.tantivy_threads) == (0, 1, 1)
        assert (c8.manifest_workers, c8.archive_workers) == (1, 1)

        c12 = resources_mod.resolve_build_concurrency(cpu_count=14, memory_bytes=12 * gib)
        assert (c12.workers, c12.schema_workers, c12.text_workers) == (2, 2, 2)
        assert (c12.dialogue_overlap, c12.dialogue_workers, c12.sqlite_threads) == (False, 1, 1)
        assert (c12.tantivy_workers, c12.tantivy_threads) == (2, 1)

        c16 = resources_mod.resolve_build_concurrency(cpu_count=14, memory_bytes=16 * gib)
        assert (c16.workers, c16.schema_workers, c16.text_workers) == (4, 3, 3)
        assert (c16.dialogue_overlap, c16.dialogue_workers, c16.sqlite_threads) == (True, 1, 3)
        assert (c16.tantivy_workers, c16.tantivy_threads) == (4, 2)
        assert (c16.manifest_workers, c16.archive_workers) == (4, 4)

        c4 = resources_mod.resolve_build_concurrency(cpu_count=4, memory_bytes=16 * gib)
        assert c4 == c16
        assert c4.text_workers + c4.dialogue_workers <= 4

        c_cpu8 = resources_mod.resolve_build_concurrency(cpu_count=8, memory_bytes=24 * gib)
        assert (c_cpu8.workers, c_cpu8.schema_workers, c_cpu8.text_workers) == (8, 3, 6)
        assert (c_cpu8.dialogue_overlap, c_cpu8.dialogue_workers, c_cpu8.sqlite_threads) == (
            True,
            2,
            7,
        )
        assert (c_cpu8.tantivy_workers, c_cpu8.tantivy_threads) == (8, 3)
        assert (c_cpu8.manifest_workers, c_cpu8.archive_workers) == (8, 8)
        assert c_cpu8.text_workers + c_cpu8.dialogue_workers <= 8

        c48 = resources_mod.resolve_build_concurrency(cpu_count=14, memory_bytes=48 * gib)
        assert (c48.workers, c48.schema_workers, c48.text_workers) == (14, 3, 10)
        assert (c48.dialogue_overlap, c48.dialogue_workers, c48.sqlite_threads) == (True, 4, 8)
        assert (c48.tantivy_workers, c48.tantivy_threads) == (10, 3)
        assert (c48.manifest_workers, c48.archive_workers) == (8, 14)
        assert c48.text_workers + c48.dialogue_workers <= 14

        c64 = resources_mod.resolve_build_concurrency(cpu_count=32, memory_bytes=128 * gib)
        assert c64.workers == resources_mod.DEFAULT_WORKERS_CAP == 16
        assert (c64.text_workers, c64.dialogue_workers) == (
            resources_mod.MAX_TEXT_WORKERS,
            resources_mod.MAX_DIALOGUE_WORKERS,
        )
        assert (c64.tantivy_workers, c64.tantivy_threads, c64.archive_workers) == (10, 3, 16)

        c_cpu1 = resources_mod.resolve_build_concurrency(cpu_count=1, auto_detect_memory=False)
        assert (c_cpu1.workers, c_cpu1.dialogue_overlap, c_cpu1.sqlite_threads) == (1, False, 0)

        c3 = resources_mod.resolve_build_concurrency(3)
        assert (c3.workers, c3.text_workers, c3.dialogue_overlap, c3.dialogue_workers) == (
            3,
            2,
            True,
            1,
        )
        assert c3.sqlite_threads == 2

        c_explicit12 = resources_mod.resolve_build_concurrency(12)
        assert (c_explicit12.workers, c_explicit12.text_workers, c_explicit12.dialogue_workers) == (
            12,
            8,
            4,
        )
        assert (c_explicit12.sqlite_threads, c_explicit12.tantivy_workers) == (8, 10)
        assert (c_explicit12.tantivy_threads, c_explicit12.archive_workers) == (3, 12)

        c_explicit16 = resources_mod.resolve_build_concurrency(16)
        assert c_explicit16.workers == 16
        assert c_explicit16.text_workers == resources_mod.MAX_TEXT_WORKERS == 12
        assert (c_explicit16.dialogue_workers, c_explicit16.archive_workers) == (4, 16)

        for w in range(1, 20):
            cfg = resources_mod.resolve_build_concurrency(w)
            if cfg.dialogue_overlap:
                assert cfg.text_workers + cfg.dialogue_workers <= cfg.workers
            assert (
                resources_mod.resolve_build_concurrency(cfg.tantivy_workers).tantivy_workers
                == cfg.tantivy_workers
            )
            assert (
                resources_mod.resolve_build_concurrency(cfg.schema_workers).schema_workers
                == cfg.schema_workers
            )

        detected = resources_mod.detect_memory_bytes()
        assert detected is None or detected > 0
        with pytest.raises(ValueError, match="workers must be >= 1"):
            resources_mod.resolve_build_concurrency(0)
        with pytest.raises(ValueError, match="workers must be >= 1"):
            resources_mod.resolve_build_concurrency(-2)

    def test_read_cgroup_memory_limit_v2_v1_and_nested(self, tmp_path: Path) -> None:
        gib = 1024**3
        root = tmp_path / "cgroup"
        nested = root / "user.slice" / "app.scope"
        nested.mkdir(parents=True)
        (root / "memory.max").write_text("max\n", encoding="utf-8")
        (root / "user.slice" / "memory.max").write_text(f"{16 * gib}\n", encoding="utf-8")
        (nested / "memory.max").write_text(f"{12 * gib}\n", encoding="utf-8")
        proc_v2 = tmp_path / "proc_v2"
        proc_v2.write_text("0::/user.slice/app.scope\n", encoding="utf-8")
        assert (
            resources_mod.read_cgroup_memory_limit(proc_cgroup_path=proc_v2, cgroup_root=root)
            == 12 * gib
        )

        (nested / "memory.max").write_text("max\n", encoding="utf-8")
        assert (
            resources_mod.read_cgroup_memory_limit(proc_cgroup_path=proc_v2, cgroup_root=root)
            == 16 * gib
        )

        v1_root = tmp_path / "cgv1"
        v1_sub = v1_root / "memory" / "docker" / "cid1"
        v1_sub.mkdir(parents=True)
        (v1_root / "memory" / "memory.limit_in_bytes").write_text(f"{1 << 62}\n", encoding="utf-8")
        (v1_sub / "memory.limit_in_bytes").write_text(f"{8 * gib}\n", encoding="utf-8")
        proc_v1 = tmp_path / "proc_v1"
        proc_v1.write_text("5:cpu,memory:/docker/cid1\n", encoding="utf-8")
        assert (
            resources_mod.read_cgroup_memory_limit(proc_cgroup_path=proc_v1, cgroup_root=v1_root)
            == 8 * gib
        )

        assert (
            resources_mod.read_cgroup_memory_limit(
                proc_cgroup_path=tmp_path / "missing", cgroup_root=tmp_path / "empty_cg"
            )
            is None
        )


def test_collect_line_hashes_from_canonical_bytes_parity() -> None:
    valid_hashes = {1001, 2002, -3003, 4004, 5005}
    cases: list[tuple[object, set[tuple[str, ...]], bool, bool]] = [
        (
            [
                {"id": 1, "nameTextMapHash": 1001, "descTextMapHash": 0},
                {"id": 2, "nameTextMapHash": -3003, "descTextMapHash": 9999},
                {"id": 3, "nameTextMapHash": 2002, "descTextMapHash": 4004},
            ],
            {("nameTextMapHash",)},
            False,
            False,
        ),
        (
            [
                {"id": 1, "nameTextMapHash": 1001, "other": 0},
                {"id": 2, "nameTextMapHash": -3003, "other": 9999},
                {"id": 3, "nameTextMapHash": 2002, "other": 4004},
            ],
            {("nameTextMapHash",)},
            False,
            True,
        ),
        (
            [
                {
                    "id": 1,
                    "titleTextMapHash": 1001,
                    "descTextMapHash": 2002,
                    "tags": [4004, 0, -3003],
                },
                {"id": 2, "titleTextMapHash": 9999, "descTextMapHash": 5005, "tags": []},
            ],
            {("titleTextMapHash",), ("descTextMapHash",), ("tags",)},
            False,
            True,
        ),
        (
            {
                "10": {"nameTextMapHash": 1001, "sub": 2002},
                "20": {"nameTextMapHash": -3003, "sub": 0},
            },
            {("nameTextMapHash",), ("sub",)},
            True,
            True,
        ),
        (
            [
                {"id": 1, "nested": {"innerHash": 1001}},
                {"id": 2, "nested": {"innerHash": 2002}},
            ],
            {("nested", "innerHash")},
            False,
            True,
        ),
        (
            [
                {"id": 1, "matrix": [[1001, 2002]]},
            ],
            {("matrix",)},
            False,
            True,
        ),
    ]
    for payload, accepted_paths, is_dod, explicit_included in cases:
        canonical = excel_loc.format_canonical_excel_json(payload)
        lines = canonical.decode("utf-8").splitlines()
        exp = excel_loc.collect_line_hashes(
            lines,
            accepted_paths=accepted_paths,
            valid_hashes=valid_hashes,
            is_dict_of_dicts=is_dod,
        )
        got, line_count = excel_loc.collect_line_hashes_from_canonical_bytes(
            canonical,
            accepted_paths=accepted_paths,
            valid_hashes=valid_hashes,
            payload=payload,
            is_dict_of_dicts=is_dod,
            explicit_paths_included=explicit_included,
        )
        assert got == exp
        assert line_count == len(lines)


def test_zstd_compress_reused_compressor_parity() -> None:
    samples = [b"", b"short", b"{" + b'"k": "v",' * 500 + b'"z": 1}', bytes(range(256)) * 64]
    for sample in samples:
        assert codec_mod.zstd_compress(sample, level=9) == std_zstd.compress(sample, level=9)
        assert codec_mod.zstd_compress(sample, level=3) == std_zstd.compress(sample, level=3)
