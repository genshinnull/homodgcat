from __future__ import annotations

from functools import partial

from homodgcat.core import ruby
from homodgcat.text import normalize as nm

from . import _fixtures as fx

_S, _K = fx.default_substitutions(), "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVW"
_DATA = """\
{NICKNAME}^{PLAYERAVATAR#SEXPRO[^HERO_M|HERO_F^{LAYOUT_MOBILE^{LAYOUT_PC^{LAYOUT_PS^\
{SPRITE_JOYPAD_ICON#^{SPACE}^{NON_BREAK_SPACE}^{M#^{F#^<color=#^</color>^{REALNAME[ID(^\
{RUBY#[^Brother^Sister^Traveler^Press E^Press L1^\\n^\n^\r^\t^\ufeff^\u00a0^\u200b^\u200c^\
\u200d^\u2060^leading ^trailing ^space^Plain^title^newline^italic^HERO_M^HERO_F^MISSING^\
SPRITE_^)|HOSTONLY(true)]}^)]}^he/she^ and ^without braces^hash with ^<I>^</I>^double ^alpha^\
beta^~l~l^~9he}^~ashe}^Attack^~eS]^~eD]^~3#Tap}~4#@@@~x English sentence.;蒙德城的微风吹过果酒湖。;\
#Hashtag ~J stays intact;##Double hash ~J;Single~l~z~Qand ~N~z;A;数字123与English混合;Punctuation:\
 []()!?/@$%^&*-+=|~`;#~x ~y;~d999~G;~1~D_A|~D_B]}@@@;   ~n~l~m~p  ;~o~q~r~s~t;~bfff>~c<image \
name=x/>;<i></i>;~L   ~M;{~6123}};~9}~a};~4#   }~5#};~Uonly_ruby}@@@ ~u~w^~u~w;Two  ~ws^Two ~ws;\
#~u~K~0^~u~K旅行者;##~N~K~0^##~N~K旅行者;~9他}~a她} ~4#E}~5#L1}^他/她 E;~1~2]}^哥哥/妹妹;~oBOM \
prefix^BOM prefix;CRLF~m~land~mCR^CRLF~land~lCR;Too~Q~lmany ~zs^Too~Qmany ~zs@@@~v~w ^~v~w;\
#~7/~7^/;#~x  ~y^#~x ~y;#~0!^~h!;##~0!^##~h!;#~8Activity^Activity;~1~2]}^~f/~g;~9son}~a}^(son);\
~9}~adaughter}^(daughter);~LItalic~M~I~bfff>colored~c^Italic~Icolored;##~7Heading^## Heading;\
#Total Score Obtained:~7^Total Score Obtained:;#~bD3BC8EFF>Intro~c~8text^Intro text;\
{MATEAVATAR#SEXPRO[ ~B | ~C ]}^~f/~g;NBSP~phere^NBSP here;~1~B|~D]}^~f/~D;~1~D|~C]}^~D/~g;\
prefix ~9}~a} suffix^prefix suffix;~q#~7Trimmed~t^Trimmed;~3#}~5#~T}^~T;~W~i}~5#~T}^~i;A~8B~pC\
~7D^A B C D;standalone ~9sir}~I~ama'am}~I~a}^standalone (sir)~I(ma'am) and;~W   }~5#~T}^Tap;\
<i>~A</i>~I~LUPPER~M^~A~IUPPER;Press {~6UI_{INNER}}} now^Press now;~4#~i} then ~5#Hold R2}~3#\
Hold}^~i then Hold R2;literal~k~z^literal~l~z;{~EPRESET#2101}~I{~EUI_1#icon}!^and !;Line ~v~l\
next^Line trailing~lnext;~oA~kB~m~lC~mD^A~lB~lC~lD;  a~n~n  b   ~l  c  ~Q~Qd  ^a b~l c~Qd;\
~6123}~j^~j;{~6123}}~j^~j;~0 met ~d1~F~I~d2~G^~h met Wanderer~ILittle Guy;~bFFD780FF><size=24>\
~LVenti~M</size>~c<c1>A</c1><c2>B</c2><c3>C</c3><multi>D</multi>{LINK#N101}link{/LINK}{SPRITE#\
UI_Icon_{INNER}}text<center>E</center><right>F</right><title>G</title><region>H</region><image\
 name=UI_Img/>^VentiABCDlinktextEFGH;~R~S^~H;~R ~S^~H;~S~R^~H;~S ~R^~H;~O~q~P^~O~P;~O~r~P^~O~P;\
~O~s~P^~O~P;~O~t~P^~O~P@@@~0 met ~d1~F~I~d2~G@@@~d1~G ~d99~G ~d42~F ~d99~G@@@#~0 ~d1~G@@@CHS^风起\
~U风神}温迪^风起温迪^2:风神:S;EN^ab  ~Usp}  cd^ab cd^3:sp:S;EN^a~l~Vnl}~Q~lb^a~Qb^2:nl:D;CHS^\
   ~ULead}A   ~VMid}  B   ~Q~Q{RUBY#Plain}C~UTail}   ^A B~QC^0:Lead:S,2:Mid:D,5:Plain:,6:Tail:S"""


def test_normalize_rules_empty_realnames_and_ruby() -> None:
    nt, nrt, fur = nm.normalize_text, nm.normalize_raw_textmap, nm.find_unmapped_realname_ids
    vs, rest = _DATA.split("@@@", 1)
    for k, b in reversed(list(zip(_K, vs.split("^"), strict=True))):
        rest = rest.replace(f"~{k}", b)
    cs_, es, ct, et, real, bad, ns, rbs_s = rest.split("@@@")
    mc, me = {"HERO_M": "哥哥", "HERO_F": "妹妹"}, {"HERO_M": "Brother", "HERO_F": "Sister"}
    for lc, blob, mp in (("CHS", ct, mc), ("EN", et, me)):
        qs = [tuple(p.split("^")) for p in blob.split(";")] + [(x, x) for x in cs_.split(";")]
        for raw, exp in qs:
            r = nt(raw, locale=lc, manual_textmap=mp, substitutions=_S)
            assert r is not None and (r.text, r.rubies, r.ruby_json) == (exp, (), "")
    assert all(nt(e, locale="CHS", substitutions=_S) is None for e in es.split(";"))
    assert getattr(nt(ns, locale="EN", substitutions=None), "text", None) == ns[1:]
    rb, z_ = rbs_s.split(";")[0].split("^")[1], es.split(";")[2][1:]
    rd = {"3": rb, "1": "Plain", "2": "   ", "4": rb, "5": "alpha\u200bbeta", "6": z_}
    its, rbs, dr = *nrt(rd, locale="CHS"), ruby.decode_ruby_annotations
    assert its == [("1", "Plain"), ("3", "风起温迪"), ("4", "风起温迪"), ("5", "alphabeta")]
    assert set(rbs) == {"3", "4"} and rbs["3"] == rbs["4"]
    assert [(a.offset, a.text, a.kind) for a in dr(rbs["3"])] == [(2, "风神", "S")]
    fs = [fur(t, locale="EN", substitutions=_S) for t in ("plain", real, bad)]
    ne = partial(nrt, locale="EN", substitutions=_S, strict_realnames=True)
    assert fs == [(), (), ("99", "42")]
    assert ne({"1": real})[0] == [("1", "Traveler met Wanderer and Little Guy")]
    fx.assert_raises(ValueError, ne, {"1": bad}, match="42, 99")
    for loc, raw, et_, er_s in (p.split("^") for p in rbs_s.split(";")):
        er = [(int(o), t, k or None) for o, t, k in (x.split(":") for x in er_s.split(","))]
        r = nt(raw, locale="CHS" if loc == "CHS" else "EN", substitutions=_S)
        assert r is not None and (r.text, dr(r.ruby_json)) == (et_, list(r.rubies))
        assert [(a.offset, a.text, a.kind) for a in r.rubies] == er
