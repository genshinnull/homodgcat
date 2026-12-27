from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from homodgcat.core.types import Channel
from homodgcat.dialogue import models as dm
from homodgcat.dialogue import voice as vo
from homodgcat.dialogue.extractors import DialogueBlobCache
from homodgcat.pipeline.sqlite_writer import write_dialogue_tables
from homodgcat.schemas import models as sm
from homodgcat.schemas import resolver as sr
from homodgcat.schemas import validator as sv
from homodgcat.sources.base import DIALOGUE_TREE_PATHS
from homodgcat.sources.git_reader import GitSnapshotReader

from . import _dlg_fixtures as dlg
from . import _fixtures as fx
from . import _sql_fixtures as sql_fx

_CFG, _VG, _VI = fx.LOW_SCHEMA_CFG, sm.BINOUTPUT_VOICE_ITEMS_GROUP, "BinOutput/Voice/Items"
type _SI = str | tuple[str, int | None, str | None]
type _DlgIn = Mapping[Channel, dm.DialogueBuildResult] | dm.DialogueBuildResult
_TRIG = {"D": "Dialog", "R": "DungeonReminder"}
_VFS = """\
gameTrigger gameTriggerArgs sourceNames sourceNames.sourceFileName \
sourceNames.avatarName sourceNames.gender"""
_BVS = "JOBCDHOENHE PLMEIPELKPI GFFHOAHOJFH NEJFDOJBODD MICCIIMKMOL OAEDPBHGHKD"
_EXP_C: dict[str, str] = {k: k.rpartition(".")[2] for k in _VFS.split()}
_EXP_B: dict[str, str] = dict(zip(_VFS.split(), _BVS.split(), strict=True))
_V_SQL = """\
SELECT source_ns, dialog_node_id, take_idx, source_file, gender, in_rel, in_beta \
FROM dialogue_voice_refs ORDER BY source_ns, dialog_node_id, take_idx"""
_CUE_TBL = """\
VO_Anecdote/VO_NPC/vo_anecdote_110501_nervousthin_01\tVO_NPC\tnervousthin
VO_EQ/VO_NPC/vo_SCHJEQ002_2_kichiboushi_04c_1\tVO_NPC\tkichiboushi
VO_inGame/VO_NPC/NPC_XM/vo_npc_xm_f_fargana_01\tVO_NPC\tfargana
VO_AQ/VO_hero/vo_ZDAQ7028_3_hero_02\tVO_hero\thero
VO_AQ/VO_heroine/vo_ZDAQ7028_3_heroine_02\tVO_heroine\theroine
VO_EQ/VO_pingmo/vo_EQ_01_pingmo_01\tVO_pingmo\tpingmo
VO_HS/VO_pingmo/vo_pingmo_mimitomo_friendship1_01\tVO_pingmo\tpingmo
VO_tips/vo_tips_hexenzirkel/VO_nicole/vo_tips_hexenzirkel_NK_001_1_nicole_20\tVO_nicole\tnicole
VO_Tower/vo_mualani_saferoom_others_03\tVO_Tower\tmualani
VO_spice/vo_noelle_spice_event_pref_01\tVO_spice\tnoelle
VO_AQ/GNR01_REMIXED_M\tVO_AQ\tGNR01_REMIXED_M
VO_LQ/VO_CS/vo_RZLQ004_CS_hero_modal_04\tVO_CS\thero
VO_AQ/VO_paimon/vo_test_01\tVO_paimon\tpaimon||vo_lone_speaker_02a\t\tspeaker||\t\t"""
_CUE_CASES = [
    (p[0], (p[1], p[2]))
    for ln in _CUE_TBL.splitlines()
    for part in ln.split("||")
    for p in (part.split("\t"),)
]
_SK = {
    "c": "gameTrigger gameTriggerArgs sourceNames sourceFileName avatarName gender",
    "b": _BVS,
    "l": "BHOKINENJBN MEDGFBMLDDK JKDJFGBGOEB DCIHFJLBLAP GDIJGLOHHFM AODKLFKNGNC",
    "p": "GameTrigger gameTriggerArgs SourceNames sourceFileName - -",
}
_SB: dict[str, tuple[dict[str, object], dict[str, object]]] = {
    "c": ({"playRate": 1.0, "personalConfig": 2}, {"rate": 1.0}),
    "b": ({"FPOEJNLBBEF": 2, "GNAIJKDEPCB": 1}, {"GMMMFLBFKHE": 1}),
    "l": ({"CJPHHLMAGCH": 2, "OICDLNMHIEH": 1}, {"MNEIAGGGAGO": 1}),
    "p": ({"personalConfig": 2}, {"rate": 1.0}),
}
_SC_CASES = [("c", "7.3", "1001", _EXP_C), ("b", "7.3.50", "211557419", _EXP_B)]


def _vi(
    st: str, trig: str, arg: int | None, srcs: _SI | Sequence[_SI] | None = None, g: str = ""
) -> dict[str, object]:
    tk, ak, sk, fk, avk, gnk = _SK[st].split()
    base, ibase = _SB[st]
    is_t = isinstance(srcs, tuple) and len(srcs) == 3 and isinstance(srcs[0], str)
    raw = None if srcs is None else ((srcs,) if (isinstance(srcs, str) or is_t) else srcs)
    norm = [(x, None, None) if isinstance(x, str) else x for x in (raw or ())]
    d: dict[str, object] = {**base, tk: _TRIG.get(trig, trig), **({"guid": g} if g else {})}
    if arg is not None or st != "c":
        d[ak] = arg
    if raw is not None or st != "c":
        ex, its = {"emotion": ""} if g else {}, list[dict[str, object]]()
        for f, gn, a in norm:
            row = {**ibase, fk: f, **ex}
            if st == "l":
                row |= {gnk: gn or 0, avk: a or ""} | ({} if a else {"PNCPHAILKCK": ""})
            else:
                if avk != "-" and a is not None:
                    row[avk] = a
                if gnk != "-" and gn is not None:
                    row[gnk] = gn
            its.append(row)
        d[sk] = its
    return d


@pytest.mark.parametrize(("st", "ver", "iid", "exp"), _SC_CASES)
def test_camel_and_obfuscated_beta_voice_schema_resolution(
    st: str, ver: str, iid: str, exp: dict[str, str]
) -> None:
    hs = [
        (r"VO_AQ\VO_hero\vo_ZDAQ7028_3_hero_02.wem", 2, "Switch_hero"),
        (r"VO_AQ\VO_heroine\vo_ZDAQ7028_3_heroine_02.wem", 1, "Switch_heroine"),
    ]
    ic = st == "c"
    rf = r"VO_AQ\VO_paimon\vo_rem_01.wem" if ic else r"VO_AQ\VO_paimon\vo_ZDAQ7034_1_paimon_01.wem"
    g1, g2 = ("g1", "g2") if ic else ("", "")
    r2 = (rf, None, "" if ic else None)
    doc = {"g1": _vi(st, "D", 50001, hs, g1), "g2": _vi(st, "R", 9001, r2, g2)}
    if ic:
        doc["g3"] = _vi("c", "D", None, None, "g3")
    sn = fx.snap({**fx.build_snapshot_files("7.2"), f"{_VI}/{iid}.json": fx.j(doc)}, ver)
    m, rep = sr.resolve_snapshot_schema(sn, config=_CFG)
    assert m.get_fields(_VG) == exp and sv.validate_snapshot_schema(sn, m, config=_CFG).ok
    assert all(d.tier == "tier1" for d in rep.diagnostics if d.source == _VG)


def test_optional_voice_source_and_optional_subfields_graceful_noop() -> None:
    base = fx.build_snapshot_files("7.2", include_dialogue=True)
    sn0 = fx.snap(base, "7.2.54")
    m0, _ = sr.resolve_snapshot_schema(sn0, config=_CFG)
    assert _VG not in m0.sources and sv.validate_snapshot_schema(sn0, m0, config=_CFG).ok
    assert vo.extract_voice_index(sn0.open_dialogue_reader(), m0) == {}
    doc = {"g1": _vi("b", "D", 50001, r"VO_AQ\VO_paimon\vo_test_01.wem")}
    sn1 = fx.snap({**base, f"{_VI}/3001.json": fx.j(doc)}, "7.3.50")
    m1, _ = sr.resolve_snapshot_schema(sn1, config=_CFG)
    assert set(m1.get_fields(_VG)) == set(_VFS.split()[:4])
    assert sv.validate_snapshot_schema(sn1, m1, config=_CFG).ok


def test_multi_schema_fallback_hygiene_and_namespace_isolation() -> None:
    h1 = (r"VO_AQ\VO_hero\vo_ZDAQ7028_3_hero_02.wem", 2, "Switch_hero")
    h2 = (r"VO_AQ\VO_heroine\vo_ZDAQ7028_3_heroine_02.wem", 1, "Switch_heroine")
    e1 = (r"VO_EQ\VO_hero\vo_EQHDJ503_11_hero_01.wem", 2, "Switch_hero")
    e2 = (r"VO_EQ\VO_heroine\vo_EQHDJ503_11_heroine_01.wem", 1, "Switch_heroine")
    d1 = {
        "h": _vi("c", "D", 70280434, [h1, h1, h2]),
        "r": _vi("c", "R", 70280434, r"VO_AQ\VO_paimon\vo_rem_70280434_01.WEM"),
        "c": _vi("c", "Card", 888801, r"VO_Card\VO_test\vo_card_01.wem"),
        "f": _vi("c", "Fetter", 888802, r"VO_Fetter\VO_test\vo_fetter_01.wem"),
        "e1": _vi("c", "D", 888803, []),
        "e2": _vi("c", "D", 888804, None),
        "nw": _vi("c", "D", 888805, "not_a_voice_file.txt"),
        "ew": _vi("c", "D", 888806, ".wem"),
    }
    p_l = (r"VO_WQ\VO_NPC\vo_RCJWQ002_17_takeuchi_03.wem", 0, "")
    d2 = {"p": _vi("l", "D", 722791803, p_l), "g": _vi("l", "D", 722791804, [e1, e2])}
    d3 = {"p": _vi("p", "D", 690571101, r"VO_friendship\VO_itto\vo_itto_spice_pref_01.wem")}
    a_f = r"VO_Anecdote\VO_NPC\vo_anecdote_110501_nervousthin_01.wem"
    d4 = {"b": _vi("b", "D", 698540230, a_f)}
    fs = {f"{_VI}/100{i}.json": fx.j(d) for i, d in enumerate((d1, d2, d3, d4), 1)}
    rdr, vr = fx.MemoryReader(fs), vo.VoiceRef
    aq1, aq2 = (
        vr("VO_AQ/VO_hero/vo_ZDAQ7028_3_hero_02", 2),
        vr("VO_AQ/VO_heroine/vo_ZDAQ7028_3_heroine_02", 1),
    )
    eq1, eq2 = (
        vr("VO_EQ/VO_hero/vo_EQHDJ503_11_hero_01", 2),
        vr("VO_EQ/VO_heroine/vo_EQHDJ503_11_heroine_01", 1),
    )
    exp: vo.VoiceIndex = {
        (0, 70280434): (aq1, aq2),
        (1, 70280434): (vr("VO_AQ/VO_paimon/vo_rem_70280434_01", 0),),
        (0, 722791803): (vr("VO_WQ/VO_NPC/vo_RCJWQ002_17_takeuchi_03", 0),),
        (0, 722791804): (eq1, eq2),
        (0, 690571101): (vr("VO_friendship/VO_itto/vo_itto_spice_pref_01", 0),),
        (0, 698540230): (vr("VO_Anecdote/VO_NPC/vo_anecdote_110501_nervousthin_01", 0),),
    }
    cm = sm.FieldMapping(version="7.3", sources={_VG: sm.SourceFieldMapping(fields=_EXP_C)})
    assert vo.extract_voice_index(rdr, cm) == vo.extract_voice_index(rdr) == exp


def test_cross_file_tiebreak_lut_and_git_blob_cache(tmp_path: Path) -> None:
    pm, vr = r"VO_AQ\VO_paimon", vo.VoiceRef
    a1, a2 = (
        _vi("c", "D", 500001, rf"{pm}\vo_from_100001.wem"),
        _vi("c", "D", 500002, rf"{pm}\vo_500002_first.wem"),
    )
    b1, b2 = (
        _vi("c", "D", 500001, rf"{pm}\vo_from_200002.wem"),
        _vi("c", "D", 500002, rf"{pm}\vo_500002_second.wem"),
    )
    base = {
        f"{_VI}/100001.json": fx.j({"a1": a1, "a2": a2}),
        f"{_VI}/200002.json": fx.j({"b1": b1, "b2": b2}),
    }
    v0 = vo.extract_voice_index(fx.MemoryReader(base))
    assert v0[(0, 500001)] == (vr("VO_AQ/VO_paimon/vo_from_100001", 0),)
    assert v0[(0, 500002)] == (vr("VO_AQ/VO_paimon/vo_500002_first", 0),)
    lut = {"15095": {"fileID": 200002, "gameTrigger": "Dialog", "gameTriggerArgs": 500001}}
    lr = fx.MemoryReader({**base, vo.VOICE_LUT_PATH: fx.j(lut)})
    assert vo.extract_voice_lut(lr, frozenset({"100001", "200002"})) == {(0, 500001): "200002"}
    v1 = vo.extract_voice_index(lr)
    assert v1[(0, 500001)] == (vr("VO_AQ/VO_paimon/vo_from_200002", 0),)
    assert v1[(0, 500002)] == (vr("VO_AQ/VO_paimon/vo_500002_first", 0),)
    ol = {
        "999999": {"JOBCDHOENHE": "DungeonReminder", "LPIPJKAGBKI": 400002, "PLMEIPELKPI": 900001}
    }
    obf = {
        f"{_VI}/300001.json": fx.j({"x1": _vi("b", "R", 900001, rf"{pm}\vo_old.wem")}),
        f"{_VI}/400002.json": fx.j({"x2": _vi("b", "R", 900001, rf"{pm}\vo_lut_win.wem")}),
        vo.VOICE_LUT_PATH: fx.j(ol),
    }
    w_ref = (vr("VO_AQ/VO_paimon/vo_lut_win", 0),)
    assert vo.extract_voice_index(fx.MemoryReader(obf))[(1, 900001)] == w_ref
    gl = {"1": {"fileID": 555, "gameTrigger": "Dialog", "gameTriggerArgs": 123456}}
    gf = {
        f"{_VI}/555.json": fx.j({"g1": _vi("c", "D", 123456, r"VO_EQ\VO_pingmo\vo_eq_01.wem")}),
        vo.VOICE_LUT_PATH: fx.j(gl),
    }
    shas, cache = fx.make_git_repo(tmp_path / "r", [("v1", gf)]), DialogueBlobCache()
    with GitSnapshotReader(tmp_path / "r", shas[0], tree_paths=DIALOGUE_TREE_PATHS) as rdr:
        exp_g = {(0, 123456): (vr("VO_EQ/VO_pingmo/vo_eq_01", 0),)}
        assert vo.extract_voice_index(rdr, blob_cache=cache) == exp_g
        assert vo.extract_voice_index(rdr, blob_cache=cache) == exp_g


def test_sqlite_voice_ref_overlay_preserves_retired_rel_and_tracks_updates(tmp_path: Path) -> None:
    ve = dlg.voice_entry
    rel_e = [
        ve(100, "VO_EQ/VO_paimon/vo_retired_01"),
        ve(200, "VO_AQ/VO_paimon/vo_shared_01"),
        ve(300, "VO_WQ/VO_flins/vo_20"),
        ve(400, "VO_AQ/VO_paimon/vo_old_rem", ns=1),
    ]
    beta_e = [
        ve(200, "VO_AQ/VO_paimon/vo_shared_01"),
        ve(300, "VO_WQ/VO_flins/vo_20", "VO_WQ/VO_flins/vo_42"),
        ve(400, "VO_AQ/VO_paimon/vo_new_rem", ns=1),
        ve(500, "VO_Anecdote/VO_NPC/vo_anecdote_110501_nervousthin_01"),
    ]
    rel_d = dlg.dlg_result("7.2", voice_entries=rel_e)

    def _q(name: str, payload: _DlgIn) -> list[tuple[object, ...]]:
        conn = sql_fx.open_sqlite_db(tmp_path / f"{name}.sqlite")
        try:
            write_dialogue_tables(conn, payload)
            return [tuple(r) for r in conn.execute(_V_SQL).fetchall()]
        finally:
            conn.close()

    r0, r1 = _q("rel", rel_d), _q("empty_b", {"REL": rel_d, "BETA": dlg.dlg_result("7.2.50")})
    assert len(r0) == 4 and all(r[5:] == (1, 0) for r in r0)
    assert len(r1) == 4 and all(r[5:] == (1, 1) for r in r1)
    bd = dlg.dlg_result("7.2.50", voice_entries=beta_e)
    assert _q("merged", {"REL": rel_d, "BETA": bd}) == [
        (0, 100, 0, "VO_EQ/VO_paimon/vo_retired_01", 0, 1, 1),
        (0, 200, 0, "VO_AQ/VO_paimon/vo_shared_01", 0, 1, 1),
        (0, 300, 0, "VO_WQ/VO_flins/vo_20", 0, 1, 1),
        (0, 300, 1, "VO_WQ/VO_flins/vo_42", 0, 0, 1),
        (0, 500, 0, "VO_Anecdote/VO_NPC/vo_anecdote_110501_nervousthin_01", 0, 0, 1),
        (1, 400, 0, "VO_AQ/VO_paimon/vo_new_rem", 0, 0, 1),
        (1, 400, 1, "VO_AQ/VO_paimon/vo_old_rem", 0, 1, 0),
    ]


@pytest.mark.parametrize(("source_file", "expected"), _CUE_CASES)
def test_parse_voice_cue_token(source_file: str, expected: tuple[str, str]) -> None:
    assert vo.parse_voice_cue_token(source_file) == expected
