from __future__ import annotations

from typing import Literal

import pytest

from homodgcat.core.ruby import RubyAnnotation, decode_ruby_annotations
from homodgcat.core.types import Locale
from homodgcat.text.normalize import (
    find_unmapped_realname_ids,
    normalize_raw_textmap,
    normalize_text,
)

from ._fixtures import default_substitutions

_SUBSTITUTIONS = default_substitutions()
_ZW = "\u200b\u200c\u200d\u2060"
type _RubySpec = tuple[int, str, Literal["S", "D"] | None]
_MANUAL_TEXTMAPS: dict[Locale, dict[str, str]] = {
    "CHS": {"HERO_M": "哥哥", "HERO_F": "妹妹"},
    "EN": {"HERO_M": "Brother", "HERO_F": "Sister"},
}
_RICH = (
    "<color=#FFD780FF><size=24><I>Venti</I></size></color><c1>A</c1><c2>B</c2><c3>C</c3>"
    "<multi>D</multi>{LINK#N101}link{/LINK}{SPRITE#UI_Icon_{INNER}}text"
    "<center>E</center><right>F</right><title>G</title><region>H</region><image name=UI_Img/>"
)
_HE_SHE = ("{M#he}{F#she}", "{M#he} {F#she}", "{F#she}{M#he}", "{F#she} {M#he}")
_SPRITE = ("{SPRITE_JOYPAD_ICON#123}", "{{SPRITE_JOYPAD_ICON#123}}")
_LAY_MIX = "{LAYOUT_PC#Press E} then {LAYOUT_PS#Hold R2}{LAYOUT_MOBILE#Hold}"
_REAL_MIX = "{NICKNAME} met {REALNAME[ID(1)|HOSTONLY(true)]} and {REALNAME[ID(2)]}"
_CLEAN = (
    "Plain English sentence.",
    "蒙德城的微风吹过果酒湖。",
    "#Hashtag without braces stays intact",
    "##Double hash without braces",
    "Single\nnewline\n\nand double newline",
    "Punctuation: []()!?/@$%^&*-+=|~`",
    "A",
    "数字123与English混合",
)
_EMPTY = (
    "",
    "   \t\n\r\u00a0  ",
    "\ufeff\u200b\u200c\u200d\u2060",
    "<color=#fff></color><image name=x/>",
    "<i></i>",
    "<I>   </I>",
    "{{SPRITE_JOYPAD_ICON#123}}",
    "{M#}{F#}",
    "{LAYOUT_PC#   }{LAYOUT_PS#}",
    "{RUBY#[S]only_ruby}",
)


@pytest.mark.parametrize("locale", ["CHS", "EN"])
@pytest.mark.parametrize("raw", _CLEAN)
def test_normalize_text_preserves_clean_strings_verbatim(raw: str, locale: Locale) -> None:
    res = normalize_text(raw, locale=locale, substitutions=_SUBSTITUTIONS)
    assert res is not None and (res.text, res.rubies, res.ruby_json) == (raw, (), "")


@pytest.mark.parametrize(
    ("locale", "raw", "expected"),
    [
        ("CHS", " leading space", "leading space"),
        ("EN", "trailing space ", "trailing space"),
        ("CHS", "\ufeffBOM prefix", "BOM prefix"),
        ("EN", "literal\\nnewline", "literal\nnewline"),
        ("CHS", "CRLF\r\nand\rCR", "CRLF\nand\nCR"),
        ("EN", "NBSP\u00a0here", "NBSP here"),
        ("CHS", "Two  spaces", "Two spaces"),
        ("EN", "Line trailing \nnext", "Line trailing\nnext"),
        ("CHS", "Too\n\n\nmany newlines", "Too\n\nmany newlines"),
        ("CHS", "#leading hash with {NICKNAME}", "leading hash with 旅行者"),
        ("CHS", "##double hash with {NICKNAME}", "##double hash with 旅行者"),
        ("EN", "<I>Italic</I> and <color=#fff>colored</color>", "Italic and colored"),
        ("CHS", "{M#他}{F#她} {LAYOUT_PC#E}{LAYOUT_PS#L1}", "他/她 E"),
        ("CHS", "{PLAYERAVATAR#SEXPRO[HERO_M|HERO_F]}", "哥哥/妹妹"),
        ("EN", "#Plain title", "#Plain title"),
        ("EN", "#Plain  title", "#Plain title"),
        ("EN", "#{NICKNAME}!", "Traveler!"),
        ("EN", "##{NICKNAME}!", "##Traveler!"),
        ("EN", "#Total Score Obtained:{SPACE}", "Total Score Obtained:"),
        ("EN", "#{SPACE}/{SPACE}", "/"),
        ("EN", "#{NON_BREAK_SPACE}Activity", "Activity"),
        ("EN", "#<color=#D3BC8EFF>Intro</color>{NON_BREAK_SPACE}text", "Intro text"),
        ("EN", "##{SPACE}Heading", "## Heading"),
        ("EN", "\u200b#{SPACE}Trimmed\u2060", "Trimmed"),
        *[("EN", f"alpha{c}beta", "alphabeta") for c in "\u200b\u200c\u200d\u2060"],
        ("EN", "\ufeffA\\nB\r\nC\rD", "A\nB\nC\nD"),
        ("EN", "A{NON_BREAK_SPACE}B\u00a0C{SPACE}D", "A B C D"),
        ("EN", "{PLAYERAVATAR#SEXPRO[HERO_M|HERO_F]}", "Brother/Sister"),
        ("EN", "{MATEAVATAR#SEXPRO[ HERO_M | HERO_F ]}", "Brother/Sister"),
        ("EN", "{PLAYERAVATAR#SEXPRO[HERO_M|MISSING]}", "Brother/MISSING"),
        ("EN", "{PLAYERAVATAR#SEXPRO[MISSING|HERO_F]}", "MISSING/Sister"),
        ("EN", "{PLAYERAVATAR#SEXPRO[MISS_A|MISS_B]}", "{PLAYERAVATAR#SEXPRO[MISS_A|MISS_B]}"),
        *[("EN", s, "he/she") for s in _HE_SHE],
        ("EN", "{M#son}{F#}", "(son)"),
        ("EN", "{M#}{F#daughter}", "(daughter)"),
        ("EN", "prefix {M#}{F#} suffix", "prefix suffix"),
        ("EN", "standalone {M#sir} and {F#ma'am} and {F#}", "standalone (sir) and (ma'am) and"),
        ("EN", "{LAYOUT_MOBILE#Tap}{LAYOUT_PC#Press E}{LAYOUT_PS#Press L1}", "Press E"),
        ("EN", "{LAYOUT_MOBILE#Tap}{LAYOUT_PC#   }{LAYOUT_PS#Press L1}", "Tap"),
        ("EN", "{LAYOUT_MOBILE#}{LAYOUT_PS#Press L1}", "Press L1"),
        ("EN", _LAY_MIX, "Press E then Hold R2"),
        ("EN", _REAL_MIX, "Traveler met Wanderer and Little Guy"),
        ("EN", "{REALNAME[ID(999)]}", "{REALNAME[ID(999)]}"),
        ("EN", _RICH, "VentiABCDlinktextEFGH"),
        ("EN", "<i>italic</i> and <I>UPPER</I>", "italic and UPPER"),
        *[("EN", f"{b}Attack", "Attack") for b in _SPRITE],
        ("EN", "Press {{SPRITE_JOYPAD_ICON#UI_{INNER}}} now", "Press now"),
        ("EN", "{SPRITE_PRESET#2101} and {SPRITE_UI_1#icon}!", "and !"),
        ("EN", "  a\t\t  b   \n  c  \n\n\n\nd  ", "a b\n c\n\nd"),
    ],
)
def test_normalize_text_ordered_rules(locale: Locale, raw: str, expected: str) -> None:
    res = normalize_text(
        raw, locale=locale, manual_textmap=_MANUAL_TEXTMAPS[locale], substitutions=_SUBSTITUTIONS
    )
    assert res is not None and (res.text, res.rubies, res.ruby_json) == (expected, (), "")


def test_normalize_text_without_substitutions_preserves_placeholders() -> None:
    res = normalize_text("#{NICKNAME} {REALNAME[ID(1)]}", locale="EN", substitutions=None)
    assert res is not None and res.text == "{NICKNAME} {REALNAME[ID(1)]}"


@pytest.mark.parametrize("empty_raw", _EMPTY)
def test_normalize_text_empty_results_return_none(empty_raw: str) -> None:
    assert normalize_text(empty_raw, locale="CHS", substitutions=_SUBSTITUTIONS) is None


_RUBY_LONG = "   {RUBY#[S]Lead}A   {RUBY#[D]Mid}  B   \n\n\n\n{RUBY#Plain}C{RUBY#[S]Tail}   "
_RUBY_EXP = ((0, "Lead", "S"), (2, "Mid", "D"), (5, "Plain", None), (6, "Tail", "S"))


@pytest.mark.parametrize(
    ("locale", "raw", "exp_text", "exp_rubies"),
    [
        ("CHS", "风起{RUBY#[S]风神}温迪", "风起温迪", ((2, "风神", "S"),)),
        ("EN", "ab  {RUBY#[S]sp}  cd", "ab cd", ((3, "sp", "S"),)),
        ("EN", "a\n{RUBY#[D]nl}\n\n\nb", "a\n\nb", ((2, "nl", "D"),)),
        ("CHS", _RUBY_LONG, "A B\n\nC", _RUBY_EXP),
    ],
)
def test_ruby_extraction_kinds_and_offset_remapping(
    locale: Locale, raw: str, exp_text: str, exp_rubies: tuple[_RubySpec, ...]
) -> None:
    exp = tuple(RubyAnnotation(offset=o, text=t, kind=k) for o, t, k in exp_rubies)
    res = normalize_text(raw, locale=locale, substitutions=_SUBSTITUTIONS)
    assert res is not None and (res.text, res.rubies) == (exp_text, exp)
    assert decode_ruby_annotations(res.ruby_json) == list(exp)


def test_normalize_raw_textmap_sorting_and_sparse_rubies() -> None:
    r = "风起{RUBY#[S]风神}温迪"
    raw = {"3": r, "1": "Plain", "2": "   ", "4": r, "5": "alpha\u200bbeta", "6": _ZW}
    items, rubies = normalize_raw_textmap(raw, locale="CHS")
    assert items == [("1", "Plain"), ("3", "风起温迪"), ("4", "风起温迪"), ("5", "alphabeta")]
    assert set(rubies) == {"3", "4"} and rubies["3"] == rubies["4"]
    assert decode_ruby_annotations(rubies["3"]) == [RubyAnnotation(offset=2, text="风神", kind="S")]


def test_unmapped_realname_detection_and_strict_mode() -> None:
    assert find_unmapped_realname_ids("plain text", locale="EN", substitutions=_SUBSTITUTIONS) == ()
    assert find_unmapped_realname_ids(_REAL_MIX, locale="EN", substitutions=_SUBSTITUTIONS) == ()
    raw_bad = (
        "{REALNAME[ID(1)]} and {REALNAME[ID(99)]} and "
        "{REALNAME[ID(42)|HOSTONLY(true)]} and {REALNAME[ID(99)]}"
    )
    assert find_unmapped_realname_ids(raw_bad, locale="EN", substitutions=_SUBSTITUTIONS) == (
        "99",
        "42",
    )
    items, _ = normalize_raw_textmap(
        {"1": _REAL_MIX}, locale="EN", substitutions=_SUBSTITUTIONS, strict_realnames=True
    )
    assert items == [("1", "Traveler met Wanderer and Little Guy")]
    with pytest.raises(ValueError, match="42, 99"):
        normalize_raw_textmap(
            {"1": raw_bad}, locale="EN", substitutions=_SUBSTITUTIONS, strict_realnames=True
        )
