from __future__ import annotations

import json
import shutil
import sqlite3
from collections.abc import Mapping, Sequence
from contextlib import closing
from pathlib import Path
from typing import Literal, NoReturn

import msgspec
import pytest
from click.testing import CliRunner
from litestar.testing import AsyncTestClient

from homodgcat import query as q
from homodgcat.bundle import manifest as mf_mod
from homodgcat.bundle import models as bm
from homodgcat.bundle.connection import SqliteConnectionPool
from homodgcat.cli import main as cli_main
from homodgcat.core import ruby
from homodgcat.core.types import LOCALES, Channel, Locale
from homodgcat.core.version import encode_version
from homodgcat.dialogue import models as dm
from homodgcat.pipeline import builder as builder_mod
from homodgcat.pipeline import index_stream
from homodgcat.pipeline import sqlite_writer as sw
from homodgcat.pipeline.builder import build_bundle, build_bundle_from_pipeline_result
from homodgcat.pipeline.tantivy_writer import build_tantivy_indexes

from . import _dlg_fixtures as dlg
from . import _fixtures as fx
from . import _web_helpers as wh

_V7251, _ER, _TS = encode_version("7.2.51"), fx.assert_raises, "2026-01-01T00:00:00Z"
_NPC, _NR = ("TALK_ROLE_NPC",), "TALK_ROLE_NPC"
type _ByCh = Mapping[Channel, dm.DialogueBuildResult]
type _Dual = tuple[fx.TextPipelineResult, dict[Channel, dm.DialogueBuildResult]]
_EF_K = (
    "file_id filename line_count_rel line_count_beta hash_count_rel hash_count_beta "
    "record_count_rel record_count_beta byte_size_rel byte_size_beta"
)


def _dump(db: Path) -> list[str]:
    with closing(sqlite3.connect(db)) as c:
        return list(c.iterdump())


def _sbytes(d: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(d.glob("*.json"))}


def _ra(o: int, t: str, k: Literal["S", "D"] | None) -> ruby.RubyAnnotation:
    return ruby.RubyAnnotation(offset=o, text=t, kind=k)


def _ef(i: int, fn: str, lr: int, lb: int, h: int, rc: int, br: int, bb: int) -> bm.ExcelFileRow:
    d = dict(zip(_EF_K.split(), (i, fn, lr, lb, h, h, rc, rc, br, bb), strict=True))
    return msgspec.convert(d | {"in_rel": True, "in_beta": True}, bm.ExcelFileRow)


def _fc(fn: str, ch: Channel) -> bm.ExcelFileContentRow:
    d: dict[str, object] = {"filename": fn, "channel": ch, "line_count": 1, "byte_size": 4}
    return msgspec.convert(
        d | {"content_zstd": b"c", "line_hashes_zstd": b"h"}, bm.ExcelFileContentRow
    )


def _ed(ch: Channel, fn: str, knd: str, z: bytes, add: int = 0, mod: int = 0) -> bm.ExcelDiffRow:
    d: dict[str, object] = {"channel": ch, "locale": "CHS", "filename": fn, "change_kind": knd}
    x = {"added_records": add, "modified_records": mod, "diff_zstd": z}
    return msgspec.convert(d | x, bm.ExcelDiffRow)


def _sv(sid: int, cnt: int) -> bm.SpeakerVariantCount:
    return bm.SpeakerVariantCount(speaker_id=sid, line_count=cnt)


def _qs(qid: int, cid: int, sk: str, seq: int, sc: int, se: int) -> dm.QuestSubtitleRecord:
    d = {"quest_id": qid, "cutscene_id": cid, "subtitle_key": sk, "seq_idx": seq}
    return msgspec.convert(d | {"doc_id_chs": sc, "doc_id_en": se}, dm.QuestSubtitleRecord)


def _write_db(
    db: Path,
    tr: fx.TextPipelineResult,
    by_ch: _ByCh | None = None,
    sp: bool = True,
    rk: bool = True,
) -> None:
    cn, stg = sw.open_sqlite_staging(db)
    sw.write_text_tables(
        cn,
        versions=tr.versions,
        distinct_texts=tr.distinct_texts,
        text_records=tr.text_records,
        readable_titles=tr.readable_titles,
        excel_files=tr.excel_files,
        excel_refs=tr.excel_refs,
        excel_file_contents=tr.excel_file_contents,
        excel_diffs=tr.excel_diffs,
        changelog_entries=tr.changelog_entries,
        dialogue_result=by_ch if sp else None,
        populate_ref_kinds=rk,
    )
    if by_ch is not None:
        sw.write_dialogue_tables(cn, by_ch)
    sw.finalize_sqlite(cn, stg, db, prune_overlap=not sp, ref_kinds_populated=rk, threads=1)


def _bfp(
    tr: fx.TextPipelineResult,
    out: Path,
    *,
    dlg_m: _ByCh | None = None,
    dlg_fn: builder_mod.DialogueBuilderHook | None = None,
    w: int = 1,
    stgs: list[tuple[int, int]] | None = None,
) -> bm.Manifest:
    cb = (lambda a, b, _l: stgs.append((a, b))) if stgs is not None else None
    return build_bundle_from_pipeline_result(
        tr,
        out,
        dialogue=dlg_m,
        dialogue_builder=dlg_fn,
        heap_size=15_000_000,
        num_threads=1,
        workers=w,
        built_at_utc=_TS,
        on_stage=cb,
    )


def _bld_ws(
    ws: fx.SyntheticWorkspace,
    out: Path,
    *,
    w: int = 1,
    sdir: Path | None = None,
    sout: Path | None = None,
    ro: bool = False,
    stgs: list[tuple[int, int]] | None = None,
) -> bm.Manifest:
    cb = (lambda a, b, _l: stgs.append((a, b))) if stgs is not None else None
    sp = ws.sources_rel_only_path if ro else ws.sources_path
    return build_bundle(
        out_dir=out,
        sources_path=sp,
        registry_path=ws.registry_path,
        substitutions_path=ws.substitutions_path,
        schemas_dir=sdir,
        schemas_out_dir=sout,
        heap_size=15_000_000,
        num_threads=1,
        workers=w,
        async_dialogue_min_docs=1 if w > 1 else 100_000,
        on_stage=cb,
    )


def _sr_eq(b1: Path, b2: Path, reqs: Sequence[q.SearchRequest]) -> None:
    with (
        q.BundleSearcher(b1, manifest_sha256=None) as s1,
        q.BundleSearcher(b2, manifest_sha256=None) as s2,
    ):
        for req in reqs:
            r1, r2 = s1.text.search(req), s2.text.search(req)
            assert r1.total == r2.total
            assert [h.doc_id for h in r1.hits] == [h.doc_id for h in r2.hits]


def _exq(text: str, cs: bool = False) -> q.ExactQuery:
    return q.ExactQuery(expr=q.ExactTerm(text=text), case_sensitive=cs)


def _sr(loc: Locale, **kw: object) -> q.SearchRequest:
    return msgspec.convert({"locale": loc, "sort": "alpha_asc", **kw}, q.SearchRequest)


def _ql(
    lid: int,
    cid: int,
    col: str,
    seq: int,
    nid: int,
    k: str,
    dc: int,
    de: int | None,
    sp: int,
    **kw: object,
) -> dm.DialogueLineRecord:
    base = {"role_type": _NR, "role_id": "2001", **kw}
    return dlg.dline(lid, cid, col, seq, nid, k, dc, de, sp, **base)


_DT_TBL = """\
1|C|共享不变台词|1|111|k_shared|7.1-7.2|7.1-7.2.51
2|E|Shared unchanged line|1|111|k_shared|7.1-7.2|7.1-7.2.51
3|C|旧版可改台词|1|001|k_mod|7.1|7.1
4|C|正式服改动台词|2|101|k_mod|7.2|7.2-7.2.50
5|C|测试服改动台词|5|010|k_mod||7.2.51
6|E|Modified EN old|1|101|k_mod|7.1-7.2|7.1-7.2.50
7|E|Modified EN beta|5|010|k_mod||7.2.51
8|C|测试服独有新台词|5|010|k_beta_only||7.2.51
9|E|Beta only new line|5|010|k_beta_only||7.2.51
10|C|纯表格条目|2|111|k_excel_only|7.2|7.2-7.2.51
11|C|无引用条目|2|111|k_unreferenced|7.2|7.2-7.2.51
12|C|正式服独有台词|2|111|k_rel_only|7.2|7.2-7.2.51"""


def _build_dual() -> _Dual:
    vmap = {"1": fx.V71, "2": fx.V72, "5": _V7251}
    dts, trs = list[bm.DistinctTextRow](), list[bm.TextRecordRow]()
    for ln in _DT_TBL.splitlines():
        i_s, lc_s, txt, vs, fl, tk, sr_, sa = ln.split("|")
        did, lc, v = int(i_s), ("CHS" if lc_s == "C" else "EN"), vmap[vs]
        ir, ib, hr = fl[0] == "1", fl[1] == "1", fl[2] == "1"
        dts.append(fx.dt(did, txt, lc, ver=v, rel=ir, beta=ib, hr=hr))
        trs.append(fx.tr(did, tk, lc, ver=v, spans=sr_, sa=sa, rel=ir, beta=ib, hr=hr))
    ef_s = (
        (1, "KeepBoth", 10, 12, 2, 2, 100, 120),
        (2, "PruneBetaKeepRel", 8, 9, 1, 1, 80, 90),
        (3, "PruneBoth", 5, 6, 1, 1, 50, 60),
        (4, "PruneRelKeepBeta", 7, 8, 1, 1, 70, 80),
    )
    ers = [
        fx.xref("k_excel_only", "KeepBoth", beta=True, line=1, cnt=1, b_line=2, b_cnt=1),
        fx.xref("k_shared", "KeepBoth", beta=True, line=3, cnt=1, b_line=4, b_cnt=1),
        fx.xref("k_excel_only", "PruneBetaKeepRel", line=1, cnt=1),
        fx.xref("k_beta_only", "PruneBetaKeepRel", rel=False, beta=True, b_line=2, b_cnt=1),
        fx.xref("k_shared", "PruneBoth", beta=True, line=1, cnt=1, b_line=1, b_cnt=1),
        fx.xref("k_rel_only", "PruneRelKeepBeta", beta=True, line=1, cnt=1, b_line=2, b_cnt=1),
    ]
    eds = [
        _ed("BETA", "PruneBetaKeepRel", "modified", b"beta-pruned", mod=1),
        _ed("REL", "PruneBetaKeepRel", "modified", b"rel-kept", mod=1),
        _ed("REL", "PruneRelKeepBeta", "modified", b"rel-pruned", mod=1),
        _ed("BETA", "PruneRelKeepBeta", "modified", b"beta-kept", mod=1),
        _ed("BETA", "PruneBoth", "added", b"both-pruned", add=1),
    ]
    cls = [
        fx.cl("k_mod", 4, 3),
        fx.cl("k_mod", 5, 4, ch="BETA"),
        fx.cl("k_mod", 7, 6, ch="BETA", loc="EN"),
    ]
    fcs = [_fc(fn, ch) for _, fn, *_ in ef_s for ch in ("REL", "BETA")]
    vs_ = fx.vers("7.1", "7.2", "7.2.50", "7.2.51")
    txt = fx.make_text_pipeline_result(
        versions=vs_,
        distinct_texts=dts,
        text_records=trs,
        latest_rel_code=fx.V72,
        previous_rel_code=fx.V71,
        latest_beta_code=_V7251,
        previous_beta_base_code=fx.V7250,
        excel_files=[_ef(*s) for s in ef_s],
        excel_refs=ers,
        excel_file_contents=fcs,
        excel_diffs=eds,
        changelog_entries=cls,
    )
    q1c = dlg.coll(
        "quest:1", "quest", "共享任务", "Shared Quest", fam="AQ", sort_order=1, source_id=1, lines=3
    )
    q1c = msgspec.structs.replace(q1c, conversation_count=2)
    q2b = dlg.coll(
        "quest:2",
        "quest",
        "测试服新增任务",
        "Beta Added Quest",
        fam="WQ",
        sort_order=2,
        source_id=2,
    )
    q2b = msgspec.structs.replace(q2b, redacted_line_count=3)

    def _qcv(cid: int, qid: int, tid: int, n_: int, seq: int, ln_: int) -> dm.ConversationRecord:
        qs_ = f"quest:{qid}"
        k_ = f"{qs_}/talk:{tid}:{n_}:0"
        return dlg.conv(cid, k_, qs_, talk_id=tid, talk_type="QUEST", seq=seq, lines=ln_)

    r_sp = [
        dlg.spk(1, "安柏", "Amber", roles=_NPC, role_ids=(2001,), lines=2),
        dlg.spk(2, "正式服专属", "Rel Exclusive", roles=_NPC, role_ids=(2099,), lines=1),
        dlg.spk(3, "神秘面具", "Mystery Mask", ov=1),
    ]
    r_dl = [
        _ql(101, 10, "quest:1", 0, 1001, "k_shared", 1, 2, 1, ov_id=3, next_json="[1002]"),
        _ql(102, 20, "quest:1", 0, 2001, "k_mod", 4, 6, 1),
        _ql(103, 20, "quest:1", 1, 2002, "k_rel_only", 12, None, 2, role_id="2099"),
    ]
    r_kw: dict[str, object] = {
        "previous_version": "7.1",
        "speakers": r_sp,
        "collections": [q1c],
        "quests": [dm.QuestRecord(quest_id=1, collection_id="quest:1")],
        "conversations": [_qcv(10, 1, 10, 1, 0, 1), _qcv(20, 1, 20, 2, 1, 2)],
        "dialogue_lines": r_dl,
        "collection_speaker_counts": [
            dlg.csc("quest:1", 1, 2, override_variants=(_sv(3, 1),)),
            dlg.csc("quest:1", 2, 1),
        ],
        "changelog_lines": [
            dlg.cl_line(102, ("modified", None), old_chs=3),
            dlg.cl_line(103, ("added", None)),
        ],
        "changelog_collections": [dlg.cl_coll("quest:1", False, mod_chs=1)],
        "changelog_speakers": [dlg.cl_spk("quest:1", 1, mod_chs=1)],
    }
    b_sp = [
        dlg.spk(7, "测试先驱", "Beta Vanguard", roles=_NPC, role_ids=(2004,), lines=1),
        dlg.spk(8, "神秘面具", "Mystery Mask", ov=1),
        dlg.spk(9, "安柏", "Amber", roles=_NPC, role_ids=(2001,), lines=2),
        dlg.spk(10, "隐秘观察者", "Hidden Observer"),
        dlg.spk(11, "正式服专属", "Rel Exclusive"),
    ]
    b_dl = [
        _ql(201, 30, "quest:1", 0, 1001, "k_shared", 1, 2, 9, ov_id=8, next_json="[1002]"),
        _ql(202, 40, "quest:1", 0, 2001, "k_mod", 5, 7, 9),
        _ql(
            203,
            50,
            "quest:2",
            0,
            3001,
            "k_beta_only",
            8,
            9,
            7,
            role_type="TALK_ROLE_PLAYER",
            role_id=None,
        ),
    ]
    b_kw: dict[str, object] = {
        "previous_version": "7.2.50",
        "speakers": b_sp,
        "collections": [msgspec.structs.replace(q1c, line_count=2), q2b],
        "quests": [dm.QuestRecord(1, "quest:1"), dm.QuestRecord(2, "quest:2")],
        "conversations": [
            _qcv(30, 1, 10, 1, 0, 1),
            _qcv(40, 1, 20, 2, 1, 1),
            _qcv(50, 2, 50, 1, 0, 1),
        ],
        "dialogue_lines": b_dl,
        "collection_speaker_counts": [
            dlg.csc("quest:1", 9, 2, override_variants=(_sv(8, 1),)),
            dlg.csc("quest:2", 7, 1),
            dlg.csc("quest:2", 10, 0, fallback=True),
            dlg.csc("quest:2", 11, 0, fallback=True),
        ],
        "changelog_lines": [
            dlg.cl_line(202, "modified", old_chs=4, old_en=6),
            dlg.cl_line(203, "added"),
        ],
        "changelog_collections": [
            dlg.cl_coll("quest:1", False, mod_chs=1, mod_en=1),
            dlg.cl_coll("quest:2", True, new_chs=1, new_en=1, redacted=3),
        ],
        "changelog_speakers": [
            dlg.cl_spk("quest:1", 9, mod_chs=1, mod_en=1),
            dlg.cl_spk("quest:2", 7, new_chs=1, new_en=1),
            dlg.cl_spk("quest:2", 10, fallback=True),
        ],
    }
    return txt, {"REL": dlg.dlg_result("7.2", **r_kw), "BETA": dlg.dlg_result("7.2.51", **b_kw)}


def _build_rich(pad: int = 0) -> _Dual:
    bt, bd = _build_dual()
    v1, v2, v51 = fx.V71, fx.V72, _V7251
    rb_c = ruby.encode_ruby_annotations([_ra(0, "风神", "S")])
    rb_e = ruby.encode_ruby_annotations([_ra(0, "Barbatos", "S"), _ra(4, "Archon’s Wind", "D")])
    nid = max(r.doc_id for r in bt.distinct_texts) + 1
    sc, se, bk, mc, me = nid + 2, nid + 3, nid + 4, nid + 5, nid + 6
    s_en = "Cutscene Subtitle — Paimon’s Café… 🌟"
    dts = [
        *bt.distinct_texts,
        fx.dt(nid, "   \t\n  ", "CHS", ver=v2, beta=True),
        fx.dt(nid + 1, "", "EN", ver=v2, beta=True),
        fx.dt(sc, "过场字幕台词", "CHS", "Subtitle", v2, beta=True, ruby_json=rb_c),
        fx.dt(se, s_en, "EN", "Subtitle", v2, beta=True, ruby_json=rb_e),
        fx.dt(bk, "Mondstadt Readable ΟΔΥΣΣΕΥΣ İSTANBUL", "EN", "Readable", v1, beta=True),
        fx.dt(mc, "多重引用条目", "CHS", ver=v1, beta=True),
        fx.dt(me, "Multi-record Excel and Dialogue entry", "EN", ver=v1, beta=True),
    ]
    trs = [
        *bt.text_records,
        fx.tr(sc, "cs_sub_1", "CHS", "Subtitle", v2, spans="7.2", sa="7.2-7.2.51", beta=True),
        fx.tr(se, "cs_sub_1", "EN", "Subtitle", v2, spans="7.2", sa="7.2-7.2.51", beta=True),
        fx.tr(bk, "Book1", "EN", "Readable", v1, spans="7.1-7.2", sa="7.1-7.2.51", beta=True),
        fx.tr(mc, "k_excel_only", "CHS", ver=v1, spans="7.1-7.2", sa="7.1-7.2.51", beta=True),
        fx.tr(
            mc,
            "k_multi_extra",
            "CHS",
            ver=v51,
            spans="",
            sa="7.2.51",
            rel=False,
            beta=True,
            hr=False,
        ),
        fx.tr(me, "k_excel_only", "EN", ver=v1, spans="7.1-7.2", sa="7.1-7.2.51", beta=True),
        fx.tr(me, "k_multi_dlg", "EN", ver=v2, spans="7.2", sa="7.2-7.2.51", beta=True),
    ]
    cur = nid + 7
    for i in range(pad):
        v, pe = (v1 if i % 2 == 0 else v2), f"Padding EN entry {i}: Mondstadt Wind’s Grace"
        dts.append(fx.dt(cur, f"填充中文台词{i}：风起之地", "CHS", ver=v, beta=True))
        dts.append(fx.dt(cur + 1, pe, "EN", ver=v, beta=True))
        trs.append(
            fx.tr(cur, f"pad_chs_{i}", "CHS", ver=v, spans="7.1-7.2", sa="7.1-7.2.51", beta=True)
        )
        trs.append(
            fx.tr(cur + 1, f"pad_en_{i}", "EN", ver=v, spans="7.1-7.2", sa="7.1-7.2.51", beta=True)
        )
        cur += 2
    a9 = "activity_talk:9"
    act_c = dlg.coll(a9, "activity_talk", "活动对话", "Activity Talk", sort_order=9)
    qs1, qs2 = _qs(1, 7001, "cs_sub_1", 0, sc, se), _qs(2, 7002, "cs_sub_2", 1, sc, se)
    ak, al, ar = f"{a9}/talk:30:1:0", dm.ActivityLinkRecord, dm.ActivityRecord
    al0, al_a = al(501, "chapter", "101"), al(501, "activity_talk", a9)
    c_r = dlg.conv(30, ak, a9, talk_id=30, talk_type="ACTIVITY", seq=0)
    c_b = dlg.conv(60, ak, a9, talk_id=30, talk_type="ACTIVITY", seq=0)
    l_r = _ql(104, 30, a9, 0, 3099, "k_multi_dlg", 1, me, 1, title_id=2, role_id=" 2001 ")
    l_b = _ql(204, 60, a9, 0, 3099, "k_multi_dlg", 1, me, 9, title_id=11)
    ch_r = [dlg.chap(101, "AQ", "第一章", "Chapter I", convs=2, lines=4)]
    ch_b = [dlg.chap(101, "AQ", "第一章", "Chapter I", convs=2, lines=3)]
    q1r = dm.QuestRecord(1, "quest:1", chapter_id=101, activity_id=501)
    q2b_ = dm.QuestRecord(2, "quest:2", activity_id=502)
    a_r = [ar(501, "风花节", "Windblume")]
    a_b = [*a_r, ar(502, "测试活动", "Beta Event", is_new=True)]
    rel_d = msgspec.structs.replace(
        bd["REL"],
        activities=a_r,
        activity_links=[al0, al(501, "quest", "1"), al_a],
        chapters=ch_r,
        collections=[*bd["REL"].collections, act_c],
        quests=[q1r],
        quest_subtitles=[qs1],
        conversations=[*bd["REL"].conversations, c_r],
        dialogue_lines=[*bd["REL"].dialogue_lines, l_r],
    )
    beta_d = msgspec.structs.replace(
        bd["BETA"],
        activities=a_b,
        activity_links=[al0, al(502, "quest", "2"), al_a],
        chapters=ch_b,
        collections=[*bd["BETA"].collections, act_c],
        quests=[q1r, q2b_],
        quest_subtitles=[qs1, qs2],
        conversations=[*bd["BETA"].conversations, c_b],
        dialogue_lines=[*bd["BETA"].dialogue_lines, l_b],
    )
    rtr_d = {"text_key": "Book1", "locale": "EN", "title_rel": "Book One", "title_beta": "Book One"}
    rtr = msgspec.convert(rtr_d | {"in_rel": True, "in_beta": True}, bm.ReadableTitleRow)
    vs_r = [msgspec.structs.replace(v, has_readable=True, has_subtitle=True) for v in bt.versions]
    er_m = {"TextMap": v2, "Readable": v2, "Subtitle": v2}
    eb_m = {"TextMap": v51, "Readable": v51, "Subtitle": v51}
    rich_t = msgspec.structs.replace(
        bt,
        versions=vs_r,
        distinct_texts=dts,
        text_records=trs,
        readable_titles=[rtr],
        effective_latest_rel=er_m,
        effective_latest_beta=eb_m,
    )
    return rich_t, {"REL": rel_d, "BETA": beta_d}


@pytest.mark.parametrize("single_pass", [False, True])
def test_hybrid_sqlite_dedup_pruning_ref_kinds_and_mod_backfill(
    tmp_path: Path, single_pass: bool
) -> None:
    tr, by_ch = _build_dual()
    db = tmp_path / f"dual_{int(single_pass)}.sqlite"
    _write_db(db, tr, by_ch, sp=single_pass, rk=bool(single_pass))
    with closing(sqlite3.connect(db)) as c:
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        sp_q = """\
SELECT speaker_id,name_chs,name_en,in_rel,in_beta,line_count_rel,\
line_count_beta,override_line_count_rel,override_line_count_beta FROM speakers"""
        spks = {(str(a), str(b)): (int(s), *(int(x) for x in r)) for s, a, b, *r in c.execute(sp_q)}
        assert spks[("安柏", "Amber")][1:] == (1, 1, 2, 2, 0, 0)
        assert spks[("正式服专属", "Rel Exclusive")][1:] == (1, 0, 1, 0, 0, 0)
        assert spks[("神秘面具", "Mystery Mask")][1:] == (1, 1, 0, 0, 1, 1)
        assert spks[("测试先驱", "Beta Vanguard")][1:] == (0, 1, 0, 1, 0, 0)
        assert spks[("隐秘观察者", "Hidden Observer")][1:] == (0, 0, 0, 0, 0, 0)
        aid, mid = spks[("安柏", "Amber")][0], spks[("神秘面具", "Mystery Mask")][0]
        ov_q = """\
SELECT override_variants_json FROM collection_speaker_counts \
WHERE channel='BETA' AND collection_id='quest:1' AND speaker_id=?"""
        bvr = c.execute(ov_q, (aid,)).fetchone()
        assert bvr is not None and bm.decode_speaker_variants(str(bvr[0])) == (_sv(mid, 1),)
        cv_q = (
            "SELECT conv_key,in_rel,in_beta,line_count FROM conversations ORDER BY conversation_id"
        )
        exp_cv = [
            ("quest:1/talk:10:1:0", 1, 1, 1),
            ("quest:1/talk:20:2:0", 1, 0, 2),
            ("quest:1/talk:20:2:0", 0, 1, 1),
            ("quest:2/talk:50:1:0", 0, 1, 1),
        ]
        assert c.execute(cv_q).fetchall() == exp_cv
        dl_q = (
            "SELECT text_key,in_rel,in_beta,next_dialog_ids_json "
            "FROM dialogue_lines ORDER BY line_id"
        )
        exp_dl = [
            ("k_shared", 1, 1, "+"),
            ("k_mod", 1, 0, ""),
            ("k_rel_only", 1, 0, ""),
            ("k_mod", 0, 1, ""),
            ("k_beta_only", 0, 1, ""),
        ]
        assert c.execute(dl_q).fetchall() == exp_dl
        ef_q = (
            "SELECT filename,in_rel,in_beta,hash_count_rel,hash_count_beta,"
            "line_count_rel,line_count_beta FROM excel_files"
        )
        exp_ef = {
            "KeepBoth": (1, 1, 1, 1, 10, 12),
            "PruneBetaKeepRel": (1, 0, 1, 0, 8, 0),
            "PruneRelKeepBeta": (0, 1, 0, 1, 0, 8),
        }
        assert {str(fn): tuple(int(x) for x in r) for fn, *r in c.execute(ef_q)} == exp_ef
        ecl_q = "SELECT channel,filename FROM excel_changelogs"
        got_ec = {(str(ch), str(fn)) for ch, fn in c.execute(ecl_q)}
        assert got_ec == {("REL", "PruneBetaKeepRel"), ("BETA", "PruneRelKeepBeta")}
        rk_q = "SELECT doc_id,text_key,meta FROM text_records"
        rks = {
            (int(d), str(tk)): (
                bm.record_meta_ref_kind(int(m), "REL"),
                bm.record_meta_ref_kind(int(m), "BETA"),
            )
            for d, tk, m in c.execute(rk_q)
        }
        rd_, rx_ = bm.REF_KIND_DIALOGUE, bm.REF_KIND_EXCEL
        rn_, ro_ = bm.REF_KIND_NONE, bm.REF_KIND_OTHER
        exp_rk = (
            ((1, "k_shared"), (rd_, rd_)),
            ((4, "k_mod"), (rd_, ro_)),
            ((5, "k_mod"), (ro_, rd_)),
            ((8, "k_beta_only"), (ro_, rd_)),
            ((10, "k_excel_only"), (rx_, rx_)),
            ((11, "k_unreferenced"), (rn_, rn_)),
            ((12, "k_rel_only"), (rd_, rx_)),
        )
        assert all(rks[k_] == exp for k_, exp in exp_rk)
        cc_q = """\
SELECT channel,collection_id,is_new_collection,new_line_count_chs,new_line_count_en,\
modified_line_count_chs,modified_line_count_en,redacted_line_count \
FROM dialogue_changelog_collections"""
        exp_cc = {
            ("REL", "quest:1"): (0, 0, 0, 1, 0, 0),
            ("BETA", "quest:1"): (0, 0, 0, 1, 1, 0),
            ("BETA", "quest:2"): (1, 1, 1, 0, 0, 3),
        }
        got_cc = {(str(ch), str(ci)): tuple(int(x) for x in r) for ch, ci, *r in c.execute(cc_q)}
        assert got_cc == exp_cc
        cs_q = """\
SELECT channel,collection_id,speaker_id,new_line_count_chs,new_line_count_en,\
modified_line_count_chs,modified_line_count_en,is_metadata_fallback \
FROM dialogue_changelog_speakers"""
        vid = spks[("测试先驱", "Beta Vanguard")][0]
        hid = spks[("隐秘观察者", "Hidden Observer")][0]
        got_cs = {
            (str(ch), str(ci), int(si)): tuple(int(x) for x in r)
            for ch, ci, si, *r in c.execute(cs_q)
        }
        exp_cs = {
            ("REL", "quest:1", aid): (0, 0, 1, 0, 0),
            ("BETA", "quest:1", aid): (0, 0, 1, 1, 0),
            ("BETA", "quest:2", vid): (1, 1, 0, 0, 0),
            ("BETA", "quest:2", hid): (0, 0, 0, 0, 1),
        }
        assert got_cs == exp_cs
    st = mf_mod.read_sqlite_stats(db)[1]
    assert st.dialogue is not None and set(st.dialogue) == {"REL", "BETA"}
    assert (st.dialogue["REL"].lines, st.dialogue["REL"].speakers) == (3, 3)
    bd = st.dialogue["BETA"]
    assert (bd.lines, bd.speakers, bd.redacted_collections, bd.redacted_lines) == (3, 3, 1, 3)


def test_single_pass_deferred_and_sqlite_voice_overlay_edge_cases(tmp_path: Path) -> None:
    tr, by_ch = _build_dual()
    os_, od = tmp_path / "single", tmp_path / "deferred"
    _bfp(tr, os_, dlg_m=by_ch, w=2)
    _bfp(tr, od, dlg_fn=lambda _a, _b: by_ch, w=1)
    assert _dump(os_ / "data.sqlite") == _dump(od / "data.sqlite")
    ve = dlg.voice_entry
    rel_u = [
        ve(30, "vo_shared", ("vo_old_rel", 2)),
        ve(10, ("vo_rel_only", 1)),
        ve(10, "vo_same_1"),
        ve(5, ("vo_rel_only", 1), ns=1),
    ]
    beta_u = [
        ve(40, ("vo_beta_only", 2)),
        ve(30, ("vo_new_beta", 1), "vo_shared"),
        ve(10, "vo_same_1"),
    ]
    rd = dlg.dlg_result("7.2", voice_entries=rel_u)
    bd, be_ = dlg.dlg_result("7.2.51", voice_entries=beta_u), dlg.dlg_result("7.2.51")

    def _vr(s: str) -> list[tuple[int, int, int, str, int, int, int]]:
        ps = (p.split(":") for p in s.split())
        return [
            (int(a), int(b), int(c), f, int(g), int(ir), int(ib)) for a, b, c, f, g, ir, ib in ps
        ]

    e_ro = """\
0:10:0:vo_same_1:0:1:0 0:30:0:vo_shared:0:1:0 \
0:30:1:vo_old_rel:2:1:0 1:5:0:vo_rel_only:1:1:0"""
    e_be = """\
0:10:0:vo_same_1:0:1:1 0:30:0:vo_shared:0:1:1 \
0:30:1:vo_old_rel:2:1:1 1:5:0:vo_rel_only:1:1:1"""
    e_df = """\
0:10:0:vo_same_1:0:1:1 0:30:0:vo_new_beta:1:0:1 0:30:1:vo_shared:0:1:1 \
0:30:2:vo_old_rel:2:1:0 0:40:0:vo_beta_only:2:0:1 1:5:0:vo_rel_only:1:1:1"""
    e_bo = """\
0:10:0:vo_same_1:0:0:1 0:30:0:vo_new_beta:1:0:1 \
0:30:1:vo_shared:0:0:1 0:40:0:vo_beta_only:2:0:1"""
    v_cases: tuple[tuple[str, dict[Channel, dm.DialogueBuildResult], str], ...] = (
        ("ro", {"REL": rd}, e_ro),
        ("be", {"REL": rd, "BETA": be_}, e_be),
        ("df", {"REL": rd, "BETA": bd}, e_df),
        ("bo", {"BETA": bd}, e_bo),
    )
    vsql = """\
SELECT source_ns,dialog_node_id,take_idx,source_file,gender,in_rel,in_beta \
FROM dialogue_voice_refs ORDER BY source_ns,dialog_node_id,take_idx"""
    for name, payload, exp_s in v_cases:
        dbp = tmp_path / f"v_{name}.sqlite"
        cn, stg = sw.open_sqlite_staging(dbp)
        sw.write_dialogue_tables(cn, payload)
        sw.finalize_sqlite(cn, stg, dbp, prune_overlap=False, ref_kinds_populated=True, threads=1)
        with closing(sqlite3.connect(dbp)) as cc:
            assert cc.execute(vsql).fetchall() == _vr(exp_s)


@pytest.mark.anyio
async def test_dual_channel_build_worker_parity_cli_web_and_degradation(
    synthetic_workspace: fx.SyntheticWorkspace,
    compiled_bundle_rel_only: tuple[Path, bm.Manifest],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws = fx.build_synthetic_workspace(
        tmp_path / "dual_ws", pad_for_schema_cli=True, rel_dialogue=True, beta_dialogue=True
    )
    ow1, oas = tmp_path / "out_w1", tmp_path / "out_async"
    mw1, mas = _bld_ws(ws, ow1, w=1), _bld_ws(ws, oas, w=3)
    assert mw1.effective_latest.rel.dialogue == "7.2" and mw1.effective_latest.beta is not None
    assert mw1.effective_latest.beta.dialogue == "7.2.51"
    assert mas.effective_latest == mw1.effective_latest
    assert _dump(ow1 / "data.sqlite") == _dump(oas / "data.sqlite")
    with SqliteConnectionPool(ow1 / "data.sqlite") as pool, pool.acquire() as c:
        assert pool.has_dialogue("REL") and pool.has_dialogue("BETA")
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        for cond in ("in_rel=1 AND in_beta=1", "in_rel=1 AND in_beta=0", "in_rel=0 AND in_beta=1"):
            row = c.execute(f"SELECT COUNT(*) FROM conversations WHERE {cond}").fetchone()
            assert row is not None and int(row[0]) > 0
    cnt = mf_mod.read_sqlite_stats(ow1 / "data.sqlite")[1]
    assert cnt.dialogue is not None and set(cnt.dialogue) == {"REL", "BETA"}
    dr_, db_ = cnt.dialogue["REL"], cnt.dialogue["BETA"]
    assert (dr_.redacted_collections, dr_.redacted_lines) == (0, 0)
    assert (db_.redacted_collections, db_.redacted_lines) == (1, 1)
    qnew, qred = f"quest:{fx.MQ_BETA_NEW}", f"quest:{fx.MQ_BETA_REDACTED}"
    with q.BundleSearcher(ow1, manifest_sha256=None) as s:
        ac = s.dialogue.autocomplete_speakers
        assert [h.name for h in ac("Beta Vanguard", locale="EN", channel="BETA")] == [
            "Beta Vanguard"
        ]
        assert ac("Beta Vanguard", locale="EN", channel="REL") == []
        assert ac("Hidden Observer", locale="EN", channel="BETA") == []
        assert s.text.search(_sr("EN", channel="BETA", collection_id=qnew)).total >= 2
        assert s.text.search(_sr("EN", channel="REL", collection_id=qnew)).total == 0
        bq = s.dialogue.get_collection(qred, locale="EN", channel="BETA").collection
        assert (bq.line_count, bq.redacted_line_count) == (0, 1)
        sp_r = s.dialogue.get_collection_speakers(qred, locale="EN", channel="BETA")
        got_sp = [(sp.name, sp.line_count, sp.is_metadata_fallback) for sp in sp_r]
        assert got_sp == [("Hidden Observer", 0, True)]
        bcl = s.dialogue.changelog(locale="EN", channel="BETA")
        by_c = {e.collection.collection_id: e for e in bcl.entries}
        assert (bcl.from_version, bcl.to_version) == ("7.2", "7.2.51")
        assert (by_c[qnew].new_line_count, by_c[qnew].modified_line_count) == (2, 0)
        assert by_c[qred].redacted_line_count == 1
    monkeypatch.chdir(ws.root)
    r = CliRunner()
    chk = json.loads(r.invoke(cli_main, ["check", "--json"]).stdout)
    svs = {s["snapshot_version"]: s for s in chk["schemas"]["snapshots"]}
    assert chk["ok"] and chk["schemas"]["ok"]
    assert svs["7.2"]["tables"] >= 20 and svs["7.2.51"]["tables"] >= 20
    bdir = tmp_path / "dist_dual/bundle"
    bld = json.loads(r.invoke(cli_main, ["build", "bundle", "--out", str(bdir), "--json"]).stdout)
    el_j = bld["manifest"]["effective_latest"]
    assert bld["ok"] and (el_j["rel"]["dialogue"], el_j["beta"]["dialogue"]) == ("7.2", "7.2.51")
    assert set(bld["counts"]["dialogue"]) == {"REL", "BETA"}
    bd_j = bld["counts"]["dialogue"]["BETA"]
    assert (bd_j["redacted_collections"], bd_j["redacted_lines"]) == (1, 1)
    assert mf_mod.inspect_bundle(bdir).checksums_ok
    itxt = r.invoke(cli_main, ["inspect", str(bdir)]).stdout
    toks = "dialogue=7.2|dialogue=7.2.51|dialogue.rel:|dialogue.beta:|redacted=1 (1 line)"
    assert all(tok in itxt for tok in toks.split("|"))
    ij = json.loads(r.invoke(cli_main, ["inspect", str(bdir), "--json"]).stdout)
    assert ij["ok"] and set(ij["counts"]["dialogue"]) == {"REL", "BETA"}
    async with AsyncTestClient(app=wh.build_test_app(bdir, tmp_path / "w")) as cli:
        bh = (await wh.get_inertia(cli, "/?channel=BETA")).json()["props"]
        assert bh["bundle"]["has_rel_dialogue"] and bh["bundle"]["has_beta_dialogue"]
        assert bh["patch_summary"]["dialogue_collections"] >= 2
        p1 = (await wh.get_inertia(cli, "/dialogue?channel=BETA")).json()["props"]
        assert p1["state"]["channel"] == "BETA"
        p2 = (
            await wh.get_inertia(cli, f"/dialogue/collections/{qnew}", params={"channel": "BETA"})
        ).json()["props"]
        assert p2["state"]["channel"] == "BETA"
        await wh.get_inertia(
            cli, f"/dialogue/collections/{qnew}", params={"channel": "REL"}, status=404
        )
        p3 = (
            await wh.get_inertia(cli, f"/dialogue/collections/{qred}", params={"channel": "BETA"})
        ).json()["props"]
        assert p3["detail"]["collection"]["redacted_line_count"] == 1
        p4 = (
            await wh.get_inertia(
                cli, "/changelog/dialogue", params={"channel": "BETA", "locale": "EN"}
            )
        ).json()["props"]
        assert p4["state"]["channel"] == "BETA"
        p5 = (
            await wh.get_inertia(cli, "/text", params={"channel": "BETA", "refs": "dialogue"})
        ).json()["props"]
        assert p5["response"]["total"] > 0
    deg_c = ((True, False, "7.2", None), (False, True, None, "7.2.51"), (False, False, None, None))
    for rd_, bd_, er_, eb_ in deg_c:
        tag = f"{int(rd_)}_{int(bd_)}"
        dws = fx.build_synthetic_workspace(
            tmp_path / f"deg_{tag}", rel_dialogue=rd_, beta_dialogue=bd_
        )
        odir = tmp_path / f"b_{tag}"
        dmf = _bld_ws(dws, odir, sdir=dws.schemas_dir)
        assert dmf.effective_latest.rel.dialogue == er_ and dmf.effective_latest.beta is not None
        assert dmf.effective_latest.beta.dialogue == eb_
        dc = mf_mod.read_sqlite_stats(odir / "data.sqlite")[1].dialogue
        exp_ch = ({"REL"} if rd_ else set()) | ({"BETA"} if bd_ else set())
        assert (dc is not None and set(dc) == exp_ch) if exp_ch else (dc is None)
        with SqliteConnectionPool(odir / "data.sqlite") as dp, dp.acquire() as c:
            assert dp.has_dialogue("REL") is rd_ and dp.has_dialogue("BETA") is bd_
            assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        if bd_ and not rd_:
            with q.BundleSearcher(odir, manifest_sha256=None) as ds:
                bcols = ds.dialogue.list_collections(locale="EN", channel="BETA")
                assert any(c.collection_id == qnew for c in bcols)
                assert ds.dialogue.list_collections(locale="EN", channel="REL") == []
                assert ds.text.search(_sr("EN", channel="BETA", ref_kinds=["dialogue"])).total > 0
                _ER(ValueError, ds.text.search, _sr("EN", channel="REL", ref_kinds=["dialogue"]))
    nout = tmp_path / "nested_b"
    msg_n = "schemas_out_dir cannot be inside"
    _ER(ValueError, _bld_ws, synthetic_workspace, nout, sout=nout / "schemas", ro=True, match=msg_n)
    sin = shutil.copytree(compiled_bundle_rel_only[0] / "schemas", tmp_path / "sjunk")
    (sin / "._field_mappings_7.2.json").write_bytes(b"appledouble")
    cmf = _bld_ws(synthetic_workspace, cout := tmp_path / "clean_b", sdir=sin, ro=True)
    assert "schemas/field_mappings_7.2.json" in cmf.sha256
    assert not (cout / "schemas/._field_mappings_7.2.json").exists()
    assert mf_mod.inspect_bundle(cout).checksums_ok


def test_tantivy_parallel_and_split_phase_build_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pad = "Mondstadt Paimon’s Archon War Adventure " * 12

    def _vf(i: int) -> int:
        return fx.V71 if i % 2 == 0 else fx.V72

    dc = [fx.dt(i, f"派蒙冒险第{i}条：{pad}", "CHS", ver=_vf(i), beta=True) for i in range(1, 1501)]
    de = [
        fx.dt(i, f"Entry {i}: {pad} ΟΔΥΣΣΕΥΣ", "EN", ver=_vf(i), beta=True)
        for i in range(1501, 3001)
    ]
    tc = [
        fx.tr(i, f"chs_{i}", "CHS", ver=_vf(i), spans="7.1-7.2", beta=True) for i in range(1, 1501)
    ]
    te = [
        fx.tr(i, f"en_{i}", "EN", ver=_vf(i), spans="7.1-7.2", beta=True) for i in range(1501, 3001)
    ]
    vs_ = fx.vers("7.1", "7.2")
    tr_l = fx.make_text_pipeline_result(
        versions=vs_, distinct_texts=[*dc, *de], text_records=[*tc, *te], latest_rel_code=fx.V72
    )
    _write_db(db := tmp_path / "large.sqlite", tr_l, None, sp=True, rk=True)
    assert db.stat().st_size >= 1_000_000
    sb, pb = tmp_path / "seq_b", tmp_path / "par_b"
    for bdir in (sb, pb):
        bdir.mkdir()
        shutil.copyfile(db, bdir / "data.sqlite")
    bti = build_tantivy_indexes
    t1 = bti(sb, sb / "data.sqlite", heap_size=15_000_000, num_threads=1, max_workers=1)
    t2 = bti(pb, pb / "data.sqlite", heap_size=15_000_000, num_threads=1, max_workers=2)
    assert t1 == t2 == {"CHS": 1_500, "EN": 1_500}
    el_ = bm.EffectiveLatest(rel=bm.EffectiveLatestChannel(textmap="7.2"), beta=None)
    for bdir in (sb, pb):
        m = mf_mod.build_manifest(
            bundle_dir=bdir,
            latest_rel="7.2",
            previous_rel="7.1",
            latest_beta=None,
            previous_beta_base=None,
            effective_latest=el_,
            built_at_utc=_TS,
            max_workers=1,
        )
        mf_mod.write_manifest(bdir, m)
    reqs = (
        _sr("EN", query=q.FuzzyQuery(text="Paimon")),
        _sr("EN", query=_exq("paimon’s")),
        _sr("EN", query=_exq("οδυσσευς")),
        _sr("CHS", query=q.FuzzyQuery(text="派蒙")),
    )
    _sr_eq(sb, pb, reqs)
    ws_d = fx.build_synthetic_workspace(
        tmp_path / "sp_d", pad_for_schema_cli=True, rel_dialogue=True, beta_dialogue=True
    )
    w1, w3, w6, so = tmp_path / "sp_w1", tmp_path / "sp_w3", tmp_path / "sp_w6", tmp_path / "sp_so"
    stgs: list[tuple[int, int]] = []
    _bld_ws(ws_d, w1, w=1)
    _bld_ws(ws_d, w3, w=3, sout=so, stgs=stgs)
    _bld_ws(ws_d, w6, w=6)
    exp_sc = _sbytes(w1 / "schemas")
    assert stgs == [(i, 6) for i in range(1, 7)]
    assert set(exp_sc) == {f"field_mappings_{v}.json" for v in ("7.1", "7.2", "7.2.5x")}
    assert _dump(w1 / "data.sqlite") == _dump(w3 / "data.sqlite") == _dump(w6 / "data.sqlite")
    assert _sbytes(w3 / "schemas") == _sbytes(so) == _sbytes(w6 / "schemas") == exp_sc
    assert mf_mod.inspect_bundle(w3).checksums_ok and mf_mod.inspect_bundle(w6).checksums_ok
    ws_n = fx.build_synthetic_workspace(
        tmp_path / "sp_n", pad_for_schema_cli=True, rel_dialogue=False, beta_dialogue=False
    )
    mfn = _bld_ws(ws_n, on_ := tmp_path / "sp_no", w=3, sout=(son := tmp_path / "sp_nso"))
    assert mfn.effective_latest.rel.dialogue is None and mfn.effective_latest.beta is not None
    assert mfn.effective_latest.beta.dialogue is None
    assert mf_mod.read_sqlite_stats(on_ / "data.sqlite")[1].dialogue is None
    assert _sbytes(son) == _sbytes(on_ / "schemas") and set(_sbytes(on_ / "schemas")) == set(exp_sc)
    assert mf_mod.inspect_bundle(on_).checksums_ok
    ws_b = fx.build_synthetic_workspace(
        tmp_path / "sp_b", pad_for_schema_cli=True, rel_dialogue=False, beta_dialogue=True
    )
    _bld_ws(ws_b, bo1 := tmp_path / "bo1", w=1)
    mfb = _bld_ws(ws_b, bo3 := tmp_path / "bo3", w=3)
    assert mfb.effective_latest.rel.dialogue is None and mfb.effective_latest.beta is not None
    assert mfb.effective_latest.beta.dialogue == "7.2.51"
    assert _dump(bo1 / "data.sqlite") == _dump(bo3 / "data.sqlite")
    fb, fs = tmp_path / "sp_fb", tmp_path / "sp_fs"
    with monkeypatch.context() as mp:
        mp.setattr(
            builder_mod,
            "run_text_pipeline",
            lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("split stage 3 boom")),
        )
        _ER(RuntimeError, _bld_ws, ws_d, fb, w=3, sout=fs, match="split stage 3 boom")
    assert not fb.exists() and not fs.exists() and not list(tmp_path.glob(".*.build.*"))


def test_in_memory_stream_and_overlapped_stage45_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tr, by_ch = _build_rich()
    _write_db(db := tmp_path / "ref.sqlite", tr, by_ch, sp=True, rk=True)
    (md := tmp_path / "mem_shards").mkdir()
    vspans = sw.prepare_version_spans(
        tr.versions, tr.distinct_texts, tr.text_records, tr.excel_files
    )
    dbl = index_stream.split_distinct_texts_by_locale(list(reversed(tr.distinct_texts)))
    specs: dict[Locale, list[tuple[int, int, Path, Path]]] = {"CHS": [], "EN": []}
    for loc in LOCALES:
        ld = dbl[loc]
        for i, (lo, hi) in enumerate(index_stream.split_slice_bounds(len(ld), 3, starters=False)):
            dp, rp = md / f"d_{loc.lower()}_{i}.bin", md / f"r_{loc.lower()}_{i}.bin"
            dlo, dhi = index_stream.write_locale_doc_shard(
                ld[lo:hi],
                dp,
                span_id_by_mask=vspans.span_id_by_mask,
                span_meta_by_id=vspans.span_meta_by_id,
            )
            specs[loc].append((dlo, dhi, dp, rp))
    pd = sw.prepare_dialogue_write_data(by_ch)
    r_tgts = {loc: [(lo, hi, rp) for lo, hi, _, rp in specs[loc]] for loc in LOCALES}
    pt = sw.prepare_text_write_data(
        versions=tr.versions,
        distinct_texts=tr.distinct_texts,
        text_records=list(reversed(tr.text_records)),
        excel_files=tr.excel_files,
        excel_refs=tr.excel_refs,
        excel_file_contents=tr.excel_file_contents,
        excel_diffs=tr.excel_diffs,
        dialogue_result=by_ch,
        populate_ref_kinds=True,
        prepared_dialogue=pd,
        rec_shard_targets=r_tgts,
        pre_version_spans=vspans,
    )
    srngs = {loc: [(lo, hi) for lo, hi, _, _ in specs[loc]] for loc in LOCALES}
    meta_p, dbks = index_stream.prepare_in_memory_stream_data_with_buckets(
        md,
        changelog_entries=tr.changelog_entries,
        prepared_text=pt,
        prepared_dialogue=pd,
        shard_ranges_by_locale=srngs,
    )
    dec_a = msgspec.msgpack.Decoder(list[tuple[str, str, int]]).decode
    ak_fn = index_stream.compute_alpha_key_from_mem_shard
    im_fn = index_stream.iter_mem_shard_payloads
    for loc in LOCALES:
        ai = sorted(x for _, _, dp, _ in specs[loc] for x in dec_a(ak_fn(dp, loc)))
        amap = {did: rk for rk, (_, _, did) in enumerate(ai, 1)}
        mem = [
            p
            for i, (_, _, dp, rp) in enumerate(specs[loc])
            for p in im_fn(
                dp,
                rp,
                loc,
                alpha_source=(None, 0, amap),
                shared_meta_path=meta_p,
                dialogue_bucket_path=dbks[loc][i],
                unlink_inputs=False,
            )
        ]
        assert mem and mem == list(index_stream.iter_doc_payloads(db, loc))
    trp, by_ch_p = _build_rich(pad=600)
    monkeypatch.setattr(builder_mod, "detect_memory_bytes", lambda: 32 * 1024**3)
    oseq, oovl, stgs = tmp_path / "seq_ov", tmp_path / "ovl_ov", list[tuple[int, int]]()
    m1 = _bfp(trp, oseq, dlg_m=by_ch_p, w=1)
    m2 = _bfp(trp, oovl, dlg_fn=lambda _t, _s: by_ch_p, w=4, stgs=stgs)
    assert stgs == [(1, 3), (2, 3), (3, 3)] and m2.effective_latest == m1.effective_latest
    assert (oseq / "data.sqlite").read_bytes() == (oovl / "data.sqlite").read_bytes()
    assert m2.sha256["data.sqlite"] == m1.sha256["data.sqlite"]
    assert mf_mod.inspect_bundle(oovl).checksums_ok
    reqs = (
        _sr("CHS", query=q.FuzzyQuery(text="风神")),
        _sr("CHS", channel="BETA", ref_kinds=["dialogue"], sort="newest"),
        _sr("CHS", chapter_id=101),
        _sr("CHS", activity_id=501),
        _sr("CHS", text_sources=["Subtitle"]),
        _sr("CHS", excel_filename="KeepBoth"),
        _sr("CHS", changelog="modified"),
        _sr("EN", query=q.FuzzyQuery(text="Barbatos")),
        _sr("EN", query=_exq("ΟΔΥΣΣΕΥΣ", True)),
        _sr("EN", query=_exq("paimon’s", False)),
        _sr("EN", channel="BETA", activity_id=502, sort="newest"),
        _sr("EN", speaker_name="Amber"),
        _sr("EN", scope="all", sort="oldest"),
    )
    _sr_eq(oseq, oovl, reqs)
    fout = tmp_path / "ovl_fail"

    def _boom(_t: builder_mod.ChannelDocIds, _s: builder_mod.ChannelDocIds) -> NoReturn:
        raise RuntimeError("overlapped dialogue boom")

    _ER(RuntimeError, _bfp, trp, fout, dlg_fn=_boom, w=4, match="overlapped dialogue boom")
    assert not fout.exists() and not list(tmp_path.glob(".*.build.*"))
