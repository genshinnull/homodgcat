from __future__ import annotations

import json
import re
from collections.abc import Mapping
from functools import partial
from pathlib import Path
from typing import cast

import msgspec

from homodgcat.core import logging, types, version
from homodgcat.dialogue import extractors as de
from homodgcat.schemas import helpers, loader, models, resolver, solver, validator
from homodgcat.sources.timeline import load_timeline
from homodgcat.text import excel, extractors, metadata

from . import _fixtures as fx

type _Rows = list[dict[str, object]]
type _Map = Mapping[str, object]
type _FM = models.FieldMapping
type _Res = tuple[_FM, models.ResolutionReport]
type _FK = models.FieldKind
_CFG, _ER, _JD = fx.LOW_SCHEMA_CFG, fx.assert_raises, partial(msgspec.json.decode, type=_Rows)
_V, _VSF, _JL = validator.validate_snapshot_schema, validator.validate_source_fields, json.loads
_TG, _CG = models.BINOUTPUT_TALK_GROUP, models.BINOUTPUT_TALK_COOP_GROUP
_QG, _SG = models.BINOUTPUT_QUEST_GROUP, models.BINOUTPUT_STORYBOARD_GROUP
_ACT_G = (_TG, _CG, _QG, models.BINOUTPUT_ACTIVITY_GROUP, models.BINOUTPUT_GADGET_GROUP, _SG)
_ACT_J = """\
[[0,"talkId dialogList",{"talkId":1,"dialogList":[{"id":10}]},true],[0,"talkId dialogList",\
{"talkId":1,"dialogList":[]},false],[1,"talkId dialogList",{"talkId":true,"dialogList":\
[{"id":10}]},false],[2,"id subQuests",{"id":101,"subQuests":[]},true],[2,"id subQuests",\
{"id":101,"subQuests":["not_a_dict"]},false],[2,"id subQuests",{"STALE_ID":101,"STALE_SQ":[]},\
false],[3,"activityId talks",{"activityId":5001,"talks":[]},false],[4,"talks",{"talks":\
[{"id":1}]},true],[5,"talks",{"talks":[{"id":1}]},true]]"""


def _res(f: _Map, v: str = "7.2", dlg: bool = True) -> _Res:
    return resolver.resolve_snapshot_schema(fx.snap(f, v), include_dialogue=dlg, config=_CFG)


def _ok(f: _Map, m: _FM, v: str = "7.2") -> bool:
    return validator.validate_snapshot_schema(fx.snap(f, v), m, config=_CFG).ok


def _bad(f: _Map, m: _FM, p: str | None = None, u: tuple[str, str, str] | None = None) -> object:
    if u is not None:
        src, k, v = u
        s = models.SourceFieldMapping(fields={**m.sources[src].fields, k: v})
        m = models.FieldMapping(version=m.version, sources={**m.sources, src: s})
    return _ER(models.SchemaValidationError, _V, fx.snap(f, "7.2"), m, config=_CFG, match=p)


def test_schema_resolution_and_validation() -> None:
    sh, sm, iad, jl = helpers, models, helpers.is_active_binoutput_doc, _JL
    otp, base = sh.is_ordinary_talk_path, fx.build_snapshot_files("7.2", include_dialogue=True)
    a = '{"id":1,"talkContentTextMapHash":100,"DNMLOKMIDIO":"","IFIIEEEOPGL":""}'
    ds = [f'{{"talkId":10,"dialogList":[{a[:-1]},"nextDialogs":[2]}}]}}']
    ds += [f'{{"talkId":{i},"dialogList":[{a}]}}' for i in (11, 12, 13)]
    s0 = '{"id":2,"talkContentTextMapHash":200,"talkAudioName":""}'
    docs = _JD(f'[{",".join(ds)},{{"talkId":99,"dialogList":[{s0}]}}]')
    rk = sh.detect_required_element_keys(docs, "dialogList")
    tm_ = {"talkId": "talkId", "dialogList": "dialogList"}
    assert rk == ("DNMLOKMIDIO", "IFIIEEEOPGL")
    assert [iad(d, _CG, tm_, rk) for d in (docs[0], docs[-1])] == [True, False]
    f, cp, ek = dict(base), "BinOutput/Talk/Coop/", {"DNMLOKMIDIO": "", "IFIIEEEOPGL": ""}
    for p in [k for k in f if k.startswith(cp) or otp(k)]:
        d = jl(f[p])
        f[p] = fx.j(d | {"dialogList": [nd | ek for nd in d.get("dialogList", [])]})
    c0 = min(p for p in f if p.startswith(cp))
    pfx, cb = c0.rsplit("/", 1)[-1].split("_", 1)[0], jl(f[c0])
    f |= {f"{cp}{pfx}_{5010 + s}.json": fx.j({**cb, "talkId": 5010 + s}) for s in (1, 2, 3)}
    sn = {k: v for k, v in cb["dialogList"][0].items() if k not in ek} | {"talkAudioName": ""}
    st = fx.j({"talkId": 5999, "type": "COOP", "dialogList": [sn | {"id": 99599901}]})
    f[f"{cp}{pfx}_5999.json"] = f["BinOutput/Talk/Quest/995999.json"] = st
    m, _ = _res(f, "7.3")
    assert all(ek.keys() <= set(m.sources[g].required_element_keys) for g in (_CG, _TG))
    rdr, lbg = fx.snap(f, "7.3").open_dialogue_reader(), sh.list_binoutput_group_files
    no = de.extract_non_ordinary_binoutput(rdr, m, version_label="7.3")
    ot = de.extract_ordinary_talks_subset(rdr, m, lbg(rdr, _TG), version_label="7.3")
    assert _ok(f, m, "7.3") and 5999 not in {t.talk_id for t in (*no.coop_talks, *ot)}
    fin = partial(solver.finalize_field, resolved_so_far={}, channel="REL")
    cs, ft = ["OBF_OTHER", "material_id"], sm.AVATAR_FLYCLOAK_TABLE
    w1, d1 = fin(table_path=_TG, canonical_field="dialogList.id", tier1_candidates=["OBF_X", "id"])
    w2, d2 = fin(table_path=ft, canonical_field="materialId", tier1_candidates=cs, channel="BETA")
    assert (w1, d1.tier, w2, d2.tier) == ("id", "tier3", "material_id", "tier3")
    assert "snake_case" in d2.detail
    for t_, c_, k_ in ((ft, "materialId", cs), (sm.WEAPON_TABLE, "storyId", [])):
        _ER(sm.SchemaResolutionError, fin, table_path=t_, canonical_field=c_, tier1_candidates=k_)
    f2, ft_r = dict(base), [(60001 + i, 60001 + i, 101_115) for i in range(2)]
    f2[ft] = fx.rows("OBF_TWIN_A OBF_TWIN_B nameTextMapHash", ft_r)
    gr = [(3001, 999_999_001, fx.TM_GADGET_SIGN)]
    gr += [(3002 + i, 999_999_002 + i, 999_888_000 + i) for i in range(24)]
    f2[sm.GADGET_TABLE] = fx.rows("id nameTextMapHash OBF_INTERACT", gr)
    s99 = '{"OLD_TALK_ID":99999,"OLD_TYPE":"QUEST","OLD_DIALOG_LIST":[{"OLD_ID":1}]}'
    f2["BinOutput/Talk/Quest/99999.json"] = s99
    f2["BinOutput/Quest/201.json"] = '{"id":201,"subQuests":[],"talks":[],"dialogList":[]}'
    m, rep = _res(f2)
    rk2 = m.raw_key
    assert "flycloakId" not in m.get_fields(ft) and rk2(ft, "materialId") == "OBF_TWIN_A"
    assert rk2(sm.GADGET_TABLE, "nameTextMapHash") == "OBF_INTERACT"
    assert (rk2(_TG, "dialogList"), rk2(_QG, "subQuests")) == ("dialogList", "subQuests")
    ds2 = [d.tier for d in rep.diagnostics if (d.source, d.canonical_field) == (ft, "materialId")]
    assert ds2 == ["tier1+identical_twin"]
    sdd = sh.select_dominant_binoutput_docs
    dd, dk = sdd(_JD('[{"NEW_LIST":[{"a":1}]},{"NEW_LIST":[{"a":2}]},{"STALE_LIST":[{"a":3}]}]'))
    tie = _JD('[{"Z_KEY":[{"a":1}]},{"A_KEY":[{"a":2}]}]')
    assert (dk, len(dd), sdd(tie)[1]) == ("NEW_LIST", 2, "A_KEY")
    _ER(sm.SchemaError, sdd, [{"empty": []}])
    for gi, ks_s, doc, exp in jl(_ACT_J):
        grp, fm = _ACT_G[gi], {k: k for k in ks_s.split()}
        assert iad(doc, grp, fm) is exp
        assert bool(sh.filter_active_binoutput_docs([doc], grp, fm)) is exp
    vd_s = '[{"t":"Dialog","a":100,"s":[{"f":"a.wem"}]},{"t":"Dialog","a":0,"s":[{"f":"b.wem"}]},'
    vd = _JD(vd_s + '{"t":"Other","a":101,"s":[{"f":"c.wem"}]}]')
    vm = {"gameTrigger": "t", "gameTriggerArgs": "a", "sourceNames": "s"}
    vm["sourceNames.sourceFileName"] = "f"
    vg = sm.BINOUTPUT_VOICE_ITEMS_GROUP
    assert sh.filter_active_binoutput_docs(vd, vg, vm) == [d for d in vd if iad(d, vg, vm)]
    tp = ("FreeGroup/1001.json", "12345.json", "Quest/3001.json", "CustomFutureDir/999.json")
    ex_s = "ActivityGroup BlossomGroup Coop FurnitureGroup GadgetGroup NpcGroup SceneryGroup"
    fp = ("BinOutput/Talk/Quest/GlobalDialog.json", "BinOutput/Talk/FreeGroup/1001.txt")
    assert all(otp(f"BinOutput/Talk/{p}") for p in tp)
    assert not any(otp(f"BinOutput/Talk/{g}/s.json") for g in (*ex_s.split(), "StoryboardGroup"))
    assert not any(otp(p) for p in (*fp, "BinOutput/Quest/1001.json"))
    rows = _JD('[{"id":100,"dialogList":[{"id":500,"nullCol":null,"boolCol":true}]}]')
    req = ("id", "dialogList", "dialogList.id")
    opt = ("dialogList.talkTitleTextMapHash", "dialogList.optionIcon")
    ks = {(_QG, f): sm.ALL_FIELD_KINDS[(_QG, f)] for f in (*req, *opt)}
    vf = partial(_VSF, required_fields=req, optional_fields=opt)
    d_ok, e_ok = vf(_QG, rows, {k: k.rsplit(".", 1)[-1] for k in req}, field_kinds=ks)
    assert not e_ok and len(d_ok) == 3
    bm = {"dialogList": "dialogList", "dialogList.id": "nullCol", "dialogList.optionIcon": ""}
    bm["dialogList.talkTitleTextMapHash"] = "nullCol"
    j_e = "\n".join(vf(_QG, rows, bm, field_kinds=ks)[1])
    ms = "Missing mapping|Empty raw key mapping for optional|Duplicate raw key 'nullCol'"
    assert all(msg in j_e for msg in (*ms.split("|"), "column missing or fails expected JSON type"))
    bmap = fx.canonical_field_mapping("7.2", for_files=base)
    assert _ok(base, bmap) and fx.TM_ANEC_OLD_TITLE != fx.TM_ANEC_OLD_DESC
    assert fx.TM_ANEC_NEW_TITLE != fx.TM_ANEC_NEW_DESC
    no_d = {k: v for k, v in bmap.sources.items() if k != sm.DOCUMENT_TABLE}
    _bad(base, sm.FieldMapping(version="7.2", sources=no_d), re.escape(sm.DOCUMENT_TABLE))
    tk, dk, lt = "titleTextMapHash", "descTextMapHash", sm.LOCALIZATION_TABLE
    w, mt, mq, an = sm.WEAPON_TABLE, sm.MANUAL_TEXTMAP_TABLE, sm.MAIN_QUEST_TABLE, sm.ANECDOTE_TABLE
    bmt = '[{"textMapId":"HERO_M","textMapContentTextMapHash":888888888}]'
    for tbl, body, p_ in (
        (w, '[{"id":11401,"nameTextMapHash":101112,"storyId":999999}]', "storyId"),
        (mt, bmt, "textMapContentTextMapHash"),
        (mq, fx.j([{**r, "mainQuestTag": "BAD_TAG"} for r in jl(base[mq])]), "mainQuestTag"),
        (an, fx.j([{**r, tk: r[dk], dk: r[tk]} for r in jl(base[an])]), f"{tk}.*{dk}"),
    ):
        _bad({**base, tbl: body}, bmap, f"{re.escape(tbl)}.*{p_}")
    op_k = "dialogList.optionIcon"
    _bad(base, bmap, re.escape(f"{_QG}.{op_k}"), (_QG, op_k, ""))
    zrn, kn = dict(base), "talkRoleNameTextMapHash"
    for p in [k for k in zrn if otp(k)]:
        d = jl(zrn[p])
        zrn[p] = fx.j(d | {"dialogList": [n | {kn: 0} for n in d.get("dialogList", [])]})
    _bad(zrn, bmap, kn)
    cp_f = {k: ('{"staleKey":[]}' if k.startswith(cp) else v) for k, v in base.items()}
    _bad(cp_f, bmap, re.escape(_CG))
    ch_r = fx.j([{**r, "beginQuestId": 999_999_900} for r in jl(base[sm.CHAPTER_TABLE])])
    exc = _bad({**base, mt: bmt.replace("8", "9"), sm.CHAPTER_TABLE: ch_r}, bmap)
    assert mt in str(exc) and "beginQuestId" in str(exc)
    pv, rfm = version.parse_version, loader.resolve_field_mapping
    bmap0 = fx.canonical_field_mapping("7.2", include_dialogue=False)
    bm0, rv, bv = sm.FieldMapping(version="7.2.5x", sources={}), pv("7.2"), pv("7.2.54")
    assert rfm({"7.2": bmap0, "7.2.5x": bm0}, bv) is bm0
    assert rfm({rv.code: bmap0, bv.code: bm0}, bv) is bm0
    _ER(KeyError, rfm, {"7.2": bmap0}, bv)
    lr = jl(base[lt])
    lr[0]["enPath"] = "ART/UI/Readable/CHS/BookExclusive_CHS"
    fm, _ = _res({**base, lt: fx.j(lr)}, "7.2.54", False)
    assert (fm.raw_key(lt, "enPath"), fm.raw_key(lt, "scPath")) == ("enPath", "scPath")
    sq_e = {f"BinOutput/Quest/stale_{i}.json": fx.j({"bogusList": [{"x": i}]}) for i in range(12)}
    assert _res(base | sq_e)[0].raw_key(_QG, "subQuests") == "subQuests"
    assert "subQuests.showType" not in _res(base)[0].sources[_QG].fields
    f_sh, f_tie, f, exp_l, si = dict(base), dict(base), dict(base), list[tuple[int, int]](), 0
    for i, p in enumerate(sorted(p for p in base if p.startswith("BinOutput/Quest/"))):
        d1, d2, qd = jl(base[p]), jl(base[p]), jl(base[p])
        for s in d1.get("subQuests", []):
            s["OBF_SHOW"], s["showGuide"] = "QUEST_HIDDEN", "QUEST_GUIDE_ITEM_DISABLE"
            s.update({"OBF_FAIL": "QUEST_HIDDEN"} if i == 0 else {})
        for s in d2.get("subQuests", []):
            s["OBF_SHOW"] = s["OBF_FAIL"] = "QUEST_HIDDEN"
        subs = qd.get("subQuests", [])
        if si == 0 and subs:
            s0 = subs[0]
            sid, ord_ = s0["subId"], s0["order"]
            subs += [{**s0, "subId": sid + e * 10, "order": ord_ + e} for e in range(1, 5)]
        for sb in subs:
            nz, sv_ = (fx.TM_DL_AQ_1 if si == 0 else 0), sb.pop("stepDescTextMapHash")
            sb["OBF_DESC"], sb["OBF_STEP"] = sb.pop("descTextMapHash"), sv_ if si < 2 else 0
            sb["OBF_NOISE_A"] = sb["OBF_NOISE_B"] = nz
            si += 1
        f_sh[p], f_tie[p], f[p] = fx.j(d1), fx.j(d2), fx.j(qd)
    qm, rep, sk = *_res(f_sh), "subQuests.showType"
    ds_q = [d.tier for d in rep.diagnostics if (d.source, d.canonical_field) == (_QG, sk)]
    assert qm.raw_key(_QG, sk) == "OBF_SHOW" and _ok(f_sh, qm) and ds_q == ["tier1"]
    for bad_v in ("", "showGuide"):
        _bad(f_sh, qm, re.escape(f"{_QG}.{sk}"), (_QG, sk, bad_v))
    assert "['OBF_FAIL', 'OBF_SHOW']" in str(_ER(sm.SchemaResolutionError, _res, f_tie))
    for p in [k for k in f if k.startswith("BinOutput/Talk/StoryboardGroup/")]:
        d = jl(f[p])
        gid = d.pop("groupId")
        f[p] = fx.j(d | {"PHBCHAPNGHJ": 3_121_699_040 + gid})
        exp_l.extend((t["id"], gid) for t in d["talks"])
    rr, tm_d = jl(f[sm.REMINDER_TABLE]), jl(f["TextMap/TextMapCHS.json"])
    spk, cnt = rr[0]["speakerTextMapHash"], rr[0]["contentTextMapHash"]
    tm_d |= {str(spk): "派蒙", str(cnt): "这是一段明显比说话人名字长很多的提示内容文本。"}
    f["TextMap/TextMapCHS.json"] = fx.j(tm_d)
    rk = "id nextReminderId speakerTextMapHash contentTextMapHash"
    rr += [fx.row(rk, (x, x + 1 if x < 9019 else 0, spk, cnt)) for x in range(9010, 9020)]
    ok_, rks = "LAJGDDBHHPP NPKOHNMICFD OBF_SPEAKER OBF_CONTENT", rk.split()
    obf_r = [fx.row(ok_, [r[k] for k in rks]) for r in rr]
    obf_r[0] |= {"GJFOPPCMKFK": rr[0]["nextReminderId"]} if rr[0]["nextReminderId"] else {}
    f[sm.REMINDER_TABLE] = fx.j(obf_r)
    m, rep = _res(f, "7.3")
    assert si >= 6 and _ok(f, m, "7.3") and "groupId" not in m.get_fields(_SG)
    tiers = {(d.source, d.canonical_field): d.tier for d in rep.diagnostics}
    chk_s = "R:nextReminderId:NPKOHNMICFD R:speaker:OBF_SPEAKER R:content:OBF_CONTENT "
    for s0, k, e in (x.split(":") for x in f"{chk_s}Q:desc:OBF_DESC Q:stepDesc:OBF_STEP".split()):
        n, h = k == "nextReminderId", k if k == "nextReminderId" else f"{k}TextMapHash"
        src_, fk = (sm.REMINDER_TABLE, h) if s0 == "R" else (_QG, f"subQuests.{h}")
        assert m.raw_key(src_, fk) == e and (n or tiers[(src_, fk)] == "tier1")
    rdr = fx.snap(f, "7.3").open_dialogue_reader()
    raw_no = de.extract_non_ordinary_binoutput(rdr, m, version_label="7.3")
    assert sorted((x.talk_id, x.target_id) for x in raw_no.storyboard_group_links) == sorted(exp_l)


def test_boot_and_cache(schema_cli_workspace: fx.SyntheticWorkspace, tmp_path: Path) -> None:
    sh, sl, sm, sr, ws = helpers, loader, models, resolver, schema_cli_workspace
    d_f, d_s, d_bs, d_c, d_b, ls = *(tmp_path / n for n in "fsxkb"), types.LOCALES
    etm, md, bvh = extractors.extract_textmap, metadata, excel.build_valid_hash_ints
    with load_timeline(ws.sources_path, registry_path=ws.registry_path) as tl:
        full = sr.resolve_active_schemas(tl, out_dir=d_f)
        cmp_ = sr.check_active_schemas(tl, include_diagnostics=False)
        vrb = sr.check_active_schemas(tl, include_diagnostics=True)
        sub = tuple(s for s in (tl.latest_rel, tl.latest_beta) if s is not None)
        core = sr.resolve_core_active_schemas(tl, out_dir=d_c, snapshots=sub)
        boot = sr.resolve_core_active_schemas_with_boot(tl, out_dir=d_b, snapshots=sub)
        with logging.spawn_executor(2) as pool:
            split = sr.resolve_active_schemas(tl, out_dir=d_s, core_results=core, executor=pool)
            bsplit = sr.resolve_active_schemas(tl, out_dir=d_bs, core_boot=boot, executor=pool)
        r_b = sr.resolve_snapshot_schema(tl.latest_rel, version_label="7.2", boot_data=boot["7.2"])
        assert sr.resolve_snapshot_core_schema(tl.latest_rel, version_label="7.2") == core["7.2"]
        assert r_b == full["7.2"] and set(core["7.2"][0].sources) == set(sm.CORE_TEXT_TABLES)
        assert set(core) == set(boot) == {"7.2", "7.2.5x"}
        assert all((bd.mapping, bd.report) == core[v] for v, bd in boot.items())
        for sn in sub:
            bd, rdr = boot[sl.mapping_version_label(sn.version)], sn.primary_reader
            rm = {lc: etm(rdr, lc, version_label=sn.version.label) for lc in ls}
            assert bd.manual_textmap == md.extract_manual_textmap_for_snapshot(rdr, bd.mapping, rm)
            assert set(bd.valid_hash_ints) == bvh(rm["CHS"].keys() | rm["EN"].keys())
            tk = md.collect_readable_title_hash_keys(rdr, bd.mapping)
            assert bd.title_textmaps == {lc: {k: rm[lc][k] for k in tk if k in rm[lc]} for lc in ls}
    assert cmp_.ok and vrb.ok and all(i.diagnostics == () for i in cmp_.snapshots)
    assert all(len(i.diagnostics) == i.fields > 0 for i in vrb.snapshots)
    assert full == split == bsplit and set(full) == {"7.1", "7.2", "7.2.5x"}
    ws_ = sorted(d_f.glob("field_mappings_*.json"))
    assert [p.name for p in ws_] == [f"field_mappings_{v}.json" for v in ("7.1", "7.2.5x", "7.2")]
    od = sm.OPTIONAL_DIALOGUE_SOURCES
    dlg_req = {s: f for s, f in sm.DIALOGUE_SOURCES.items() if s not in od}
    opt_s = {sm.QUEST_CODEX_TABLE, sm.BINOUTPUT_CODEX_QUEST_GROUP, sm.BINOUTPUT_CUTSCENE_GROUP}
    for p in ws_:
        assert (d_s / p.name).read_bytes() == (d_bs / p.name).read_bytes() == p.read_bytes()
        m = sl.load_field_mapping(p)
        is_b = m.version.endswith(".5x")
        assert p.name == f"field_mappings_{m.version}.json"
        assert not is_b or version.beta_series_label(m.version.replace(".5x", ".50")) == m.version
        for sp, rf in (dict(sm.CORE_TEXT_TABLES) | ({} if is_b else dlg_req)).items():
            fm = m.sources[sp].fields
            assert not (set(fm) - (set(rf) | set(sm.DIALOGUE_OPTIONAL_FIELDS.get(sp, ()))))
            ded = [(c.rpartition(".")[0], fm[c]) for c in rf]
            assert all(k.strip() for _, k in ded) and len(ded) == len(set(ded))
        if not is_b:
            assert opt_s <= set(m.sources) and "groupId" in m.sources[sm.CHAPTER_TABLE].fields
            assert "suggestTrackMainQuestList" in m.sources[sm.MAIN_QUEST_TABLE].fields
    assert all((d_c / p.name).read_bytes() == (d_b / p.name).read_bytes() for p in ws_[1:])
    rs_s = """\
[{"s":"PFX_a","i":1,"b":true,"il":[1,2],"sl":["x"],"d":{"k":1},"dl":[{"a":1}],"dll":[[{"a":1}]],\
"si":"txt","bad_int":true,"empty_list":[],"only_none":null},{"s":"other","i":2,"b":false,"il":[],\
"sl":[],"d":{"k":2},"dl":[],"dll":[[]],"si":42,"bad_int":3,"empty_list":[],"only_none":null}]"""
    rs = _JD(rs_s)
    ks_s = """\
s:str i:int b:bool il:int_list sl:str_list d:dict dl:dict_list dll:dict_list_list si:str_or_int \
bad_int:int empty_list:int_list empty_list:dict_list only_none:int missing:str i:str"""
    chs = [(a, cast(_FK, b)) for p in ks_s.split() for a, b in (p.split(":"),)]
    assert sh.fields_match_kinds(rs, chs) == [sh.field_matches_kind(rs, k, kd) for k, kd in chs]
    pr = _JD('[{"a":"no","b":"TALK_1","c":123,"d":"no"},{"a":"TALK_2","b":"no","d":"no"}]')
    for cols, exp_k in ((("d", "a", "b", "c"), ["a", "b"]), (("d", "c"), []), (("b",), ["b"])):
        assert sh.keys_with_prefix(pr, cols, "TALK_") == exp_k
    with sh.SnapshotDataCache(fx.snap({}, "7.2")) as c:
        fs_ = '[{"id":1,"opt":"x","nested":[{"nid":10}]},{"id":2,"opt":null,"nested":[{"nid":20}]}]'
        full_r, csr, ssp = _JD(fs_), c.canonicalize_source_rows, c.superset_source_profile
        c.source_profile(full_r)
        c.record_source_rows("src", full_r)
        c.source_profile(c.nested_rows(full_r, "nested"))
        sub_r = [full_r[1]]
        assert csr("src", list(full_r)) is full_r and csr("src", sub_r) is sub_r
        assert ssp(sub_r) is c.source_profile(full_r) and ssp(c.nested_rows(sub_r, "nested"))
        k2 = "id:int opt:str nested:dict_list nested.nid:int"
        ks_t = {("src", str(a)): cast(_FK, b) for p in k2.split() for a, b in (p.split(":"),)}
        fm = {"id": "id", "opt": "opt", "nested": "nested", "nested.nid": "nid"}
        _, errs = _VSF("src", sub_r, fm, required_fields=tuple(fm), field_kinds=ks_t, cache=c)
        assert len(errs) == 1 and "src.opt" in errs[0]
