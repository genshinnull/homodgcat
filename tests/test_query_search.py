from __future__ import annotations

import shutil
import sqlite3
from collections.abc import Generator, Sequence
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import msgspec
import pytest

from homodgcat import query as qm
from homodgcat.bundle import models as bm
from homodgcat.bundle.manifest import compute_file_sha256, read_sqlite_stats
from homodgcat.core import excel_localize as xl_loc
from homodgcat.core.diff import compute_diff_blocks, encode_diff_json
from homodgcat.core.ruby import encode_ruby_annotations
from homodgcat.core.types import TEXT_SOURCE_RANK, CollectionKind
from homodgcat.core.version import encode_version
from homodgcat.dialogue import models as dm
from homodgcat.pipeline.builder import build_bundle_from_pipeline_result
from homodgcat.query import BundleSearcher, Channel, Locale, QueryLimits, SearchRequest

from . import _fixtures as fx

_V71, _V72, _V7250 = encode_version("7.1"), encode_version("7.2"), encode_version("7.2.50")
_XL, _LG = "CustomItemExcelConfigData", "LargeExcelConfigData"
_CH_ID, _MQ, _MQ_CID, _ACT = (
    fx.CHAPTER_ID,
    fx.MQ_AQ_START,
    f"quest:{fx.MQ_AQ_START}",
    fx.ACTIVITY_ID,
)
_LIMIT_FIELDS = tuple(f.name for f in msgspec.structs.fields(QueryLimits))

type _RubySpec = str | tuple[int, str]
type _DocSpec = str | tuple[str, Sequence[_RubySpec]]
type _LargeExcelFixture = tuple[BundleSearcher, int, int]


def _ss(raw: str) -> list[str]:
    return raw.split("|")


def _rp(*pairs: tuple[str, str]) -> list[_DocSpec]:
    return [x for host, phrase in pairs for x in ((host, [phrase]), phrase)]


def _vers(*specs: str | tuple[str, bool]) -> list[bm.VersionRow]:
    return [
        bm.VersionRow(
            code=encode_version(lbl),
            label=lbl,
            channel="BETA" if lbl.count(".") >= 2 else "REL",
            seq_idx=idx,
            has_textmap=True,
            has_readable=rd,
            has_subtitle=False,
        )
        for idx, spec in enumerate(specs)
        for lbl, rd in ((spec, False) if isinstance(spec, str) else spec,)
    ]


def _rubies(specs: Sequence[_RubySpec], loc: Locale) -> list[qm.RubyAnnotation]:
    k: qm.RubyKind = "S" if loc == "CHS" else "D"
    return [
        qm.RubyAnnotation(
            offset=0 if isinstance(s, str) else s[0], text=s if isinstance(s, str) else s[1], kind=k
        )
        for s in specs
    ]


def _dt(
    doc_id: int,
    text: str,
    loc: Locale = "CHS",
    src: qm.TextSource = "TextMap",
    ver: int = _V72,
    *,
    rel: bool = True,
    beta: bool = False,
) -> bm.DistinctTextRow:
    return bm.DistinctTextRow(
        doc_id=doc_id,
        locale=loc,
        text_source=src,
        text=text,
        value_first_seen_code=ver,
        in_latest_rel=rel,
        in_latest_beta=beta,
        has_rel=True,
    )


def _tr(
    doc_id: int,
    key: str,
    loc: Locale = "CHS",
    src: qm.TextSource = "TextMap",
    ver: int = _V72,
    spans: str = "7.2",
    *,
    sa: str | None = None,
    rel: bool = True,
    beta: bool = False,
    hr: bool = True,
) -> bm.TextRecordRow:
    return bm.TextRecordRow(
        doc_id=doc_id,
        locale=loc,
        text_source=src,
        text_key=key,
        pair_first_seen_code=ver,
        spans_rel=spans,
        spans_all=spans if sa is None else sa,
        in_latest_rel=rel,
        in_latest_beta=beta,
        has_rel=hr,
    )


def _cl(
    key: str,
    new_id: int,
    old_id: int | None = None,
    *,
    ch: Channel = "REL",
    loc: Locale = "CHS",
) -> bm.ChangelogEntryRow:
    return bm.ChangelogEntryRow(
        channel=ch,
        locale=loc,
        text_source="TextMap",
        text_key=key,
        change_kind="added" if old_id is None else "modified",
        old_doc_id=old_id,
        new_doc_id=new_id,
    )


def _xref(key: str, fn: str, *, beta: bool = False, line: int = 0, cnt: int = 0) -> bm.ExcelRefRow:
    return bm.ExcelRefRow(
        text_key=key,
        filename=fn,
        in_rel=True,
        in_beta=beta,
        first_line_rel=line,
        match_count_rel=cnt,
    )


def _quick_bundle(
    out_dir: Path,
    ver_specs: Sequence[str | tuple[str, bool]],
    dts: list[bm.DistinctTextRow],
    trs: list[bm.TextRecordRow],
    *,
    xrefs: list[bm.ExcelRefRow] | None = None,
    cl: list[bm.ChangelogEntryRow] | None = None,
    dlg: dm.DialogueBuildResult | None = None,
    ef: list[bm.ExcelFileRow] | None = None,
    ec: list[bm.ExcelFileContentRow] | None = None,
    ed: list[bm.ExcelDiffRow] | None = None,
    rt: list[bm.ReadableTitleRow] | None = None,
) -> Path:
    vers = _vers(*ver_specs)
    rels = [v.code for v in vers if v.channel == "REL"]
    betas = [v.code for v in vers if v.channel == "BETA"]
    res = fx.make_text_pipeline_result(
        versions=vers,
        distinct_texts=dts,
        text_records=trs,
        excel_refs=xrefs,
        changelog_entries=cl,
        excel_files=ef,
        latest_rel_code=rels[-1],
        previous_rel_code=rels[-2] if len(rels) >= 2 else None,
        latest_beta_code=betas[-1] if betas else None,
        previous_beta_base_code=rels[-1] if betas else None,
    )
    if ec is not None or ed is not None or rt is not None:
        res = msgspec.structs.replace(
            res, excel_file_contents=ec or [], excel_diffs=ed or [], readable_titles=rt or []
        )
    build_bundle_from_pipeline_result(
        res, out_dir, dialogue=dlg, heap_size=15_000_000, num_threads=1
    )
    return out_dir


def _build_tb_dir(
    out_dir: Path, chs: Sequence[_DocSpec] = (), en: Sequence[_DocSpec] = (), *, en_start: int = 101
) -> Path:
    dts: list[bm.DistinctTextRow] = []
    trs: list[bm.TextRecordRow] = []
    groups: tuple[tuple[Locale, int, Sequence[_DocSpec]], ...] = (
        ("CHS", 1, chs),
        ("EN", en_start, en),
    )
    for loc, start, specs in groups:
        for did, spec in enumerate(specs, start=start):
            text, rb_specs = (spec, ()) if isinstance(spec, str) else spec
            rec = _dt(did, text, loc)
            if rb_specs:
                rec = msgspec.structs.replace(
                    rec, ruby_json=encode_ruby_annotations(_rubies(rb_specs, loc))
                )
            dts.append(rec)
            trs.append(_tr(did, str(did), loc))
    return _quick_bundle(out_dir, ("7.2",), dts, trs)


@contextmanager
def _tb(
    out_dir: Path, chs: Sequence[_DocSpec] = (), en: Sequence[_DocSpec] = (), *, en_start: int = 101
) -> Generator[BundleSearcher]:
    with BundleSearcher(
        _build_tb_dir(out_dir, chs, en, en_start=en_start), manifest_sha256=None
    ) as s:
        yield s


def _node(expr: str | qm.ExactExpr) -> qm.ExactExpr:
    return qm.ExactTerm(text=expr) if isinstance(expr, str) else expr


def _and(*clauses: str | qm.ExactExpr, excl: Sequence[str | qm.ExactExpr] = ()) -> qm.ExactAnd:
    return qm.ExactAnd(clauses=[_node(c) for c in clauses], exclude=[_node(e) for e in excl])


def _or(*clauses: str | qm.ExactExpr) -> qm.ExactOr:
    return qm.ExactOr(clauses=[_node(c) for c in clauses])


def _ex(expr: str | qm.ExactExpr, *, cs: bool = False) -> qm.ExactQuery:
    return qm.ExactQuery(expr=_node(expr), case_sensitive=cs)


def _fz(text: str, op: qm.QueryOperator = "and") -> qm.FuzzyQuery:
    return qm.FuzzyQuery(text=text, operator=op)


def _search_req(
    query: qm.TextQuery | None = None,
    locale: Locale = "CHS",
    *,
    channel: Channel = "REL",
    include_history: bool = False,
    changelog: qm.ChangelogFilter | None = None,
    ref_kinds: list[qm.RefKind] | None = None,
    speaker_name: str | None = None,
    talk_role_id: str | None = None,
    collection_id: str | None = None,
    chapter_id: int | None = None,
    activity_id: int | None = None,
    excel_filename: str | None = None,
    first_seen_kind: qm.FirstSeenKind = "value",
    first_seen_min: str | None = None,
    first_seen_max: str | None = None,
    sort: qm.SearchSort | None = None,
    limit: int | None = 20,
    offset: int = 0,
    key_limit: int | None = 5,
) -> SearchRequest:
    return SearchRequest(
        query=query,
        locale=locale,
        channel=channel,
        include_history=include_history,
        changelog=changelog,
        ref_kinds=[] if ref_kinds is None else ref_kinds,
        speaker_name=speaker_name,
        talk_role_id=talk_role_id,
        collection_id=collection_id,
        chapter_id=chapter_id,
        activity_id=activity_id,
        excel_filename=excel_filename,
        first_seen_kind=first_seen_kind,
        first_seen_min=first_seen_min,
        first_seen_max=first_seen_max,
        sort=sort,
        limit=limit,
        offset=offset,
        key_limit=key_limit,
    )


def _ids(s: BundleSearcher, q: qm.TextQuery | None = None, loc: Locale = "CHS") -> list[int]:
    return [h.doc_id for h in s.text.search(_search_req(q, loc)).hits]


def _scores(s: BundleSearcher, q: qm.TextQuery, loc: Locale = "CHS") -> dict[int, float]:
    return {h.doc_id: h.score for h in s.text.search(_search_req(q, loc)).hits}


def _slice_spans(text: str, spans: Sequence[qm.HighlightSpan]) -> list[str]:
    return [text[sp.start : sp.end] for sp in spans]


def _spans(spans: Sequence[qm.HighlightSpan]) -> list[tuple[int, int]]:
    return [(sp.start, sp.end) for sp in spans]


def _text_keys(keys: Sequence[qm.HydratedKey]) -> list[str]:
    return [k.text_key for k in keys]


def _excel_window(resp: qm.ExcelFileResponse) -> tuple[bool, int, int]:
    return (resp.is_windowed, resp.start_line, resp.end_line)


@pytest.fixture(scope="module")
def _rel_beta_searcher(
    compiled_bundle_rel_beta: tuple[Path, bm.Manifest],
) -> Generator[BundleSearcher]:
    with BundleSearcher(compiled_bundle_rel_beta[0], manifest_sha256=None) as s:
        yield s


@pytest.fixture(scope="module")
def _ranking(tmp_path_factory: pytest.TempPathFactory) -> Generator[BundleSearcher]:
    chs: list[_DocSpec] = [
        "风神 降临在远方的山谷",
        ("古老的吟游诗篇", ["风神"]),
        *_ss("听说蒙德风神 降临此处|远方的风神与微风|古老的封神传说"),
        ("星辰与歌谣", [(0, "星河"), (3, "咏叹")]),
        "风神降临蒙德",
        "蒙德的风神与降临传说",
        ("水畔独白", ["河中浅咏"]),
    ]
    en: list[_DocSpec] = [
        "breeze whispers across the valley",
        ("ancient ballad of wind", ["breeze"]),
        *_ss(
            "the gentle breeze whispers softly|walking through the breeze at dawn|"
            "a light breezing day in Mondstadt"
        ),
        ("celestial hymn", [(0, "star"), (10, "song")]),
    ]
    out = fx.shared_fixture_dir(
        tmp_path_factory,
        "ranking",
        lambda d: _build_tb_dir(d / "dist", chs, en),
    )
    with BundleSearcher(out / "dist", manifest_sha256=None) as s:
        yield s


@pytest.fixture(scope="module")
def _ref_kind_searcher(tmp_path_factory: pytest.TempPathFactory) -> Generator[BundleSearcher]:
    rem: CollectionKind = "reminder"
    dlg = dm.DialogueBuildResult(
        version="7.2",
        speakers=[dm.SpeakerRecord(speaker_id=1, name_chs="派蒙", name_en="Paimon", line_count=3)],
        activities=[],
        activity_links=[],
        collections=[
            dm.DialogueCollectionRecord(
                collection_id=rem,
                kind=rem,
                sort_order=1,
                title_chs="提示",
                title_en="Reminder",
                line_count=3,
                conversation_count=1,
            )
        ],
        quests=[],
        subquests=[],
        conversations=[
            dm.ConversationRecord(
                conversation_id=1,
                conv_key=f"{rem}/10",
                collection_id=rem,
                source_kind=rem,
                line_count=3,
            )
        ],
        dialogue_lines=[
            dm.DialogueLineRecord(
                line_id=i + 1,
                conversation_id=1,
                collection_id=rem,
                seq_idx=i,
                dialog_node_id=10 + i,
                text_key=tk,
                doc_id_chs=did,
                speaker_id=1,
            )
            for i, (tk, did) in enumerate((("1001", 1), ("2001", 3), ("2002", 3)))
        ],
        collection_speaker_counts=[],
        changelog_collections=[],
        changelog_speakers=[],
    )
    out = fx.shared_fixture_dir(
        tmp_path_factory,
        "ref_kind_partition_bundle",
        lambda d: _quick_bundle(
            d,
            ("7.1", ("7.2", True), ("7.2.50", True)),
            [
                _dt(1, "共用文本", ver=_V71, beta=True),
                _dt(2, "共用文本", src="Readable", beta=True),
                _dt(3, "重叠加载词条", beta=True),
            ],
            [
                *(_tr(1, k, sa="7.2-7.2.50", beta=True) for k in ("1001", "1002", "1003")),
                _tr(1, "1004", ver=_V71, spans="7.1", rel=False),
                _tr(2, "BookShared", src="Readable", sa="7.2-7.2.50", beta=True),
                _tr(3, "2001", sa="7.2-7.2.50", beta=True),
                _tr(3, "2002"),
            ],
            xrefs=[
                _xref("1002", "ItemExcelConfigData", beta=True),
                _xref("2001", "QuestExcelConfigData", beta=True),
                _xref("2002", "OrphanExcelConfigData"),
            ],
            cl=[_cl("2001", 3, ch="REL"), _cl("2001", 3, ch="BETA")],
            dlg=dlg,
        ),
    )
    with BundleSearcher(out, manifest_sha256=None) as s:
        yield s


@pytest.fixture(scope="module")
def _phase_bundle(tmp_path_factory: pytest.TempPathFactory) -> Path:
    b = _tr(1, "k2_beta_only", ver=_V7250, spans="", sa="7.2.50", rel=False, beta=True, hr=False)
    return fx.shared_fixture_dir(
        tmp_path_factory,
        "phase_pagination_bundle",
        lambda d: _quick_bundle(
            d,
            ("7.1", "7.2", "7.2.50"),
            [_dt(1, "相位分页测试", ver=_V71, beta=True)],
            [
                _tr(1, "k0_hist_only", ver=_V71, spans="7.1", rel=False),
                _tr(1, "k1_rel_only"),
                b,
                _tr(1, "k3_both", ver=_V71, spans="7.1-7.2", sa="7.1-7.2.50", beta=True),
            ],
        ),
    )


@pytest.fixture(scope="module")
def _autocomplete_searcher(tmp_path_factory: pytest.TempPathFactory) -> Generator[BundleSearcher]:
    def _build_autocomplete_bundle(out_dir: Path) -> None:
        _quick_bundle(
            out_dir,
            ("7.2", "7.2.50"),
            [_dt(1, "占位", beta=True)],
            [_tr(1, "1", beta=True)],
        )
        with closing(sqlite3.connect(str(out_dir / "data.sqlite"))) as conn:
            spks = (
                (1, "无关", "Other", "[]", 10, 0, 0),
                (2, "星海", "Star Sea", "[]", 10, 0, 0),
                (3, "行", "Xing", "[]", 10, 0, 0),
                (4, "行者", "Xingzhe", "[]", 10, 0, 0),
                (5, "大行", "Baxing", "[]", 10, 0, 0),
                (6, "行长", "Xingzhang", "[]", 0, 0, 400),
                (7, "行人", "Xingren", "[]", 100, 300, 0),
                (8, "行旅", "Xinglv", "[]", 0, 200, 0),
                (9, "编号路人", "Role Holder", "[5555]", 10, 0, 0),
            )
            conn.executemany(
                "INSERT INTO speakers (speaker_id,name_chs,name_en,name_chs_norm,name_en_norm,"
                "in_rel,talk_role_ids_rel_json,line_count_rel,override_line_count_rel,"
                "title_line_count_rel) VALUES (?,?,?,?,?,1,?,?,?,?)",
                [(i, c, e, c.lower(), e.lower(), r, lc, ol, tl) for i, c, e, r, lc, ol, tl in spks],
            )
            cols = (
                ("quest:999", "quest", "AQ", 999, 999, "章节任务", "Chapter Quest"),
                ("anecdote:10", "anecdote", None, 10, 10, "无关", "Other"),
                ("anecdote:20", "anecdote", None, 20, 20, "一百", "One"),
                ("anecdote:30", "anecdote", None, 30, 30, "x100y", "Mid"),
                ("anecdote:40", "anecdote", None, 40, 40, "100abc", "Prefix"),
                ("anecdote:50", "anecdote", None, 50, 50, "100", "ExactText"),
                ("anecdote:100", "anecdote", None, 100, 100, "序", "ExactID"),
            )
            conn.executemany(
                "INSERT INTO dialogue_collections (channel,collection_id,kind,quest_family,"
                "sort_order,source_id,title_chs,title_en,title_chs_norm,title_en_norm,"
                "line_count,conversation_count) "
                "VALUES ('REL',?,?,?,?,?,?,?,?,?,1,1)",
                [
                    (cid, k, qf, o, sid, tc, te, tc.lower(), te.lower())
                    for cid, k, qf, o, sid, tc, te in cols
                ],
            )
            conn.executescript(
                "INSERT INTO chapters (channel,chapter_id,quest_family,title_chs,title_en,"
                "title_chs_norm,title_en_norm,quest_count,conversation_count,line_count) VALUES "
                "('REL',1,'AQ','父章节','Parent Chapter','父章节','parent chapter',1,1,1);"
                "INSERT INTO quests (channel,quest_id,collection_id,chapter_id,chapter_seq_idx) "
                "VALUES ('REL',999,'quest:999',1,0);"
                "INSERT INTO activities (channel,activity_id,name_chs,name_en,"
                "name_chs_norm,name_en_norm) VALUES ('REL',888,'无对话活动','No Talk Event',"
                "'无对话活动','no talk event');"
            )
            xln = _ss("AlphaItemConfig|Item|ItemExcelConfigData|ZetaConfig|BetaOnlyConfig")
            conn.executemany(
                "INSERT INTO excel_files (file_id, filename, filename_lower, in_rel, in_beta) "
                "VALUES (?,?,?,?,?)",
                [(i, fn, fn.casefold(), int(i < 5), int(i == 5)) for i, fn in enumerate(xln, 1)],
            )
            conn.commit()

    out = fx.shared_fixture_dir(
        tmp_path_factory, "autocomplete_ranking_bundle", _build_autocomplete_bundle
    )
    with BundleSearcher(out, manifest_sha256=None) as s:
        yield s


@pytest.fixture(scope="module")
def _changelog_searcher(tmp_path_factory: pytest.TempPathFactory) -> Generator[BundleSearcher]:
    sh_xl = "ShieldExcelConfigData"
    out = fx.shared_fixture_dir(
        tmp_path_factory,
        "cl_group_bundle",
        lambda d: _quick_bundle(
            d,
            (("7.1", True), ("7.2", True)),
            [
                _dt(1, "旧版承压护盾说明", ver=_V71, rel=False),
                _dt(2, "旧版突袭护盾说明", ver=_V71, rel=False),
                _dt(3, "新版统一护盾说明"),
                _dt(4, "复用旧文案", ver=_V71),
                _dt(5, "全新书卷内容\n第二段正文", src="Readable"),
            ],
            [
                _tr(1, "k_mod_a1", ver=_V71, spans="7.1", rel=False),
                _tr(1, "k_mod_a2", ver=_V71, spans="7.1", rel=False),
                _tr(2, "k_mod_b1", ver=_V71, spans="7.1", rel=False),
                *(_tr(3, k) for k in ("k_mod_a1", "k_mod_a2", "k_mod_b1", "k_add_same_doc3")),
                _tr(4, "k_existing_old", ver=_V71, spans="7.1-7.2"),
                *(_tr(4, k) for k in ("k_added_reused_1", "k_added_reused_2")),
                _tr(5, "BookNew", src="Readable"),
            ],
            xrefs=[_xref(k, sh_xl) for k in ("k_mod_a1", "k_mod_a2", "k_existing_old")],
            cl=[
                _cl("k_mod_a1", 3, 1),
                _cl("k_mod_a2", 3, 1),
                _cl("k_mod_b1", 3, 2),
                _cl("k_add_same_doc3", 3),
                _cl("k_added_reused_1", 4),
                _cl("k_added_reused_2", 4),
                msgspec.structs.replace(_cl("BookNew", 5), text_source="Readable"),
            ],
        ),
    )
    with BundleSearcher(out, manifest_sha256=None) as s:
        yield s


@pytest.fixture(scope="module")
def _large_excel(tmp_path_factory: pytest.TempPathFactory) -> Generator[_LargeExcelFixture]:
    raw = xl_loc.format_canonical_excel_json(
        [{"id": i, "nameTextMapHash": 1001 if i in (1, 2) else 0} for i in range(1, 1701)]
    )
    lines = raw.decode("utf-8").splitlines()
    n = len(lines)
    assert n > 5_000
    hl_lines = [i for i, ln in enumerate(lines, start=1) if '"nameTextMapHash": 1001' in ln]
    hl = hl_lines[0]
    ef = bm.ExcelFileRow(
        file_id=1, filename=_LG, in_rel=True, in_beta=False, line_count_rel=n, hash_count_rel=1
    )
    ec = bm.ExcelFileContentRow(
        filename=_LG,
        channel="REL",
        line_count=n,
        byte_size=len(raw),
        content_zstd=xl_loc.compress_excel_bytes(raw),
        line_hashes_zstd=xl_loc.encode_line_hashes([(ln, "1001") for ln in hl_lines]),
    )
    ed = [
        bm.ExcelDiffRow(
            channel="REL",
            locale="CHS",
            filename=f,
            change_kind=kind,
            added_records=a,
            removed_records=r,
            modified_records=m,
        )
        for f, kind, a, r, m in (
            ("ZAddedExcel", "added", 2, 0, 0),
            ("ZModifiedExcel", "modified", 0, 0, 1),
            ("AModifiedExcel", "modified", 0, 3, 4),
        )
    ]
    out = fx.shared_fixture_dir(
        tmp_path_factory,
        "large_excel_bundle",
        lambda d: _quick_bundle(
            d,
            ("7.1", "7.2"),
            [_dt(1, "仅中文文本")],
            [_tr(1, "1001")],
            xrefs=[_xref("1001", _LG, line=hl, cnt=len(hl_lines))],
            ef=[ef],
            ec=[ec],
            ed=ed,
        ),
    )
    with BundleSearcher(out, manifest_sha256=None) as s:
        yield s, n, hl


def _build_compound_dir(
    out_dir: Path,
    true_counts: dict[int, int],
    fp_count: int,
    true_prefix: str,
    fp_prefix: str,
    excel_file: str,
    *,
    with_noise: bool,
) -> Path:
    dts: list[bm.DistinctTextRow] = []
    trs: list[bm.TextRecordRow] = []
    xrefs: list[bm.ExcelRefRow] = []
    cls: list[bm.ChangelogEntryRow] = []

    def add_fp(did: int, ok: str, nk: str) -> None:
        trs.extend((_tr(did, ok, ver=_V71, spans="7.1-7.2"), _tr(did, nk)))
        xrefs.append(_xref(ok, excel_file))
        cls.append(_cl(nk, did))

    for did, cnt in true_counts.items():
        dts.append(_dt(did, f"{true_prefix}{did}", ver=_V71 if with_noise else _V72))
        for i in range(cnt):
            k = f"k_match_{did}_{i}"
            trs.append(_tr(did, k))
            xrefs.append(_xref(k, excel_file))
            cls.append(_cl(k, did))
        if with_noise:
            add_fp(did, f"k_old_excel_{did}", f"k_new_none_{did}")
    for j in range(1, fp_count + 1):
        did = len(true_counts) + j
        dts.append(_dt(did, f"{fp_prefix}{j}", ver=_V71))
        add_fp(did, f"k_fp_old_{j}", f"k_fp_new_{j}")
    return _quick_bundle(out_dir, ("7.1", "7.2"), dts, trs, xrefs=xrefs, cl=cls)


def _assert_compound_pages(
    s: BundleSearcher,
    req: SearchRequest,
    expected: dict[int, int],
    full_lim: int,
    step: int,
    klim: int | None = None,
) -> None:
    t, n = s.text, len(expected)
    zero = t.search(msgspec.structs.replace(req, limit=0, offset=0))
    assert zero.total == n and zero.hits == []
    full = t.search(
        msgspec.structs.replace(
            req, limit=full_lim, offset=0, key_limit=req.key_limit if klim is None else klim
        )
    )
    assert full.total == n and {h.doc_id: h.total_key_count for h in full.hits} == expected
    if klim is not None:
        assert all(len(h.keys) == klim for h in full.hits)
    paged: list[tuple[int, int]] = []
    for off in range(0, n + step, step):
        page = t.search(msgspec.structs.replace(req, limit=step, offset=off))
        assert page.total == n
        paged.extend((h.doc_id, h.total_key_count) for h in page.hits)
    assert paged == [(h.doc_id, h.total_key_count) for h in full.hits]


@pytest.fixture(scope="module")
def _compound_exact(tmp_path_factory: pytest.TempPathFactory) -> Generator[BundleSearcher]:
    out = fx.shared_fixture_dir(
        tmp_path_factory,
        "compound_exact",
        lambda d: _build_compound_dir(
            d,
            dict.fromkeys(range(1, 31), 1),
            530,
            "护盾测试真匹配",
            "护盾测试误匹配",
            "ShieldExcelConfigData",
            with_noise=False,
        ),
    )
    with BundleSearcher(out, manifest_sha256=None) as s:
        yield s


@pytest.fixture(scope="module")
def _multi_key(tmp_path_factory: pytest.TempPathFactory) -> Generator[BundleSearcher]:
    out = fx.shared_fixture_dir(
        tmp_path_factory,
        "multi_key",
        lambda d: _build_compound_dir(
            d / "dist",
            {1: 3, 2: 2, 3: 1},
            505,
            "多键真匹配",
            "误匹配条目",
            "MultiKeyExcelConfigData",
            with_noise=True,
        ),
    )
    with BundleSearcher(out / "dist", manifest_sha256=None) as s:
        yield s


_EXACT_PROBE = "exact_match_probe"
_EXACT_256 = "风" * qm.MAX_SEARCH_QUERY_CHARS
_OVER_256 = "风" * (qm.MAX_SEARCH_QUERY_CHARS + 5)

_FUZZY_SLICE_CORPUS: dict[str, tuple[Sequence[_DocSpec], Sequence[_DocSpec], int]] = {
    "sym_ladder": (
        [
            *_rp(
                ("无关记录甲", "愿望 就是"),
                ("无关记录乙", "愿望 就是星辰"),
                ("无关记录丙", "听说愿望 就是如此"),
            ),
            ("无关记录丁", [(0, "愿望与梦"), (2, "就是未来")]),
            "关于愿望与梦就是未来",
            *_rp(("无关记录戊", "愿之望 就之是")),
            ("愿望 就是", ["愿望 就是"]),
            "星光闪烁",
            ("无关单字", ["星河万里"]),
            "天边有星光",
        ],
        [
            *_rp(
                ("unrelated alpha", "glide shine"),
                ("unrelated beta", "glide shine bright"),
                ("unrelated gamma", "the glide shine fades"),
            ),
            ("unrelated delta", [(0, "before glide"), (10, "bright shine")]),
            "before glide with bright shine",
            *_rp(("unrelated epsilon", "gliding shining")),
            ("glide shine", ["glide shine"]),
            "z",
            ("unrelated single", ["zephyr"]),
            "zephyr wind",
        ],
        101,
    ),
    "punct_only": (
        _ss("派蒙 ！|派蒙你好|听说派蒙在这里|风神|封神"),
        _ss("alpha - beta|alpha beta|alpha and then beta|Paimon is here|Paimon!"),
        101,
    ),
}

_EXACT_SLICE_CORPUS: dict[str, tuple[Sequence[_DocSpec], Sequence[_DocSpec], int]] = {
    "exact_hash": (
        ["派蒙", "派蒙！", "派蒙…派蒙！", "派蒙 派蒙", "「派蒙」", _EXACT_256, _OVER_256],
        [("unrelated host", [_EXACT_PROBE]), _EXACT_PROBE, f"{_EXACT_PROBE} trailing words"],
        101,
    ),
    "exact_punct": (
        ["派蒙！", "派蒙", "「派蒙」说：……好吧", "好吧……", "第一行\n第二行\t制表"],
        _ss(
            "The Archon War... 100% real!|ArchonWar 100|What? Really?|Whats up|"
            "a*b and foo+bar [tag] (paren)|axb and foobar tag paren|in the box|"
            "the box|other box|Max HP +10|HP +10|throughput"
        ),
        101,
    ),
    "single_char": (
        [
            ("无关甲", ["风"]),
            "风",
            ("无关乙", ["风神"]),
            "风起之地",
            ("无关丙", ["微风"]),
            *_ss("山谷微风|「|「派蒙」|说「好」"),
        ],
        [("xyz", ["A"]), *_ss("A|a|Anemo|anemo|bar|?|?what|what?")],
        101,
    ),
    "case_sens": (
        ["测试HP文本"],
        _ss(
            "Max HP bonus|throughput rate|low hp warning|The Wind rises|the wind rises|"
            "Venti|venti|Windrise breeze|winter wind breeze|North Wind breeze"
        ),
        101,
    ),
    "bool_ast": (
        (),
        [
            *_ss(
                "alpha gamma|beta gamma|alpha gamma delta|beta delta|alpha beta|alpha gamma|"
                "alpha beta gamma|alpha|alpha beta delta|gamma only|gamma delta"
            ),
            ("alpha beta", ["omega"]),
            *_ss(
                "omega|omega short|omega very much longer trailing sentence for fieldnorm tiebreak"
            ),
            ("unrelated", ["omega prefix"]),
            ("unrelated", ["mid omega ruby"]),
            "middle omega base",
        ],
        1,
    ),
    "fuzzy_quoted": (
        _ss("「派蒙」来到璃月港|派蒙来到璃月港|「派蒙」听闻黎月传说|璃月港风声|「派蒙」在稻妻"),
        _ss(
            "During the Archon War, Celestia watched|During the Archons warring, Celestia watched|"
            "Archon War chronicle|Celestia observed the archon war|"
            "Please don't leave Mondstadt|Do not leave Mondstadt"
        ),
        101,
    ),
    "sentinel": (
        [("派蒙 风神\n测试\t文本", [(0, "星河"), (3, "咏叹")])],
        [("Paimon Wind\nline\ttab", [(0, "Star"), (7, "Song")])],
        101,
    ),
    "fuzzy_hl": (["派蒙 ！"], [("hello world!", ["note!"])], 101),
    "hl_fallbacks": (
        ["风起之地风神", "风之神殿", "PS5风神"],
        ["<i>Lumine</i>", "Welcome to Mondstadt!", "Chicome Acatl"],
        101,
    ),
    "hl_exact_unicode": (
        (),
        [
            ("Max HP and hp Boost", [(0, "HP Boost"), (5, "hp boost")]),
            "\u0130 foo bar",
            "\u0130 foo i\u0307",
        ],
        101,
    ),
    "hl_dnf": (
        (),
        [
            "A B C",
            "A C",
            ("alpha base", ["beta ruby"]),
            ("A C", ["B"]),
        ],
        101,
    ),
}

_SLICE_GROUPS: tuple[
    tuple[str, dict[str, tuple[Sequence[_DocSpec], Sequence[_DocSpec], int]]], ...
] = (
    ("sliced_fuzzy_bundle", _FUZZY_SLICE_CORPUS),
    ("sliced_exact_bundle", _EXACT_SLICE_CORPUS),
)
_SLICE_BASE: dict[str, int] = {
    name: i * 1_000 for _, corpus in _SLICE_GROUPS for i, name in enumerate(corpus, start=1)
}


@dataclass(frozen=True)
class _SliceView:
    searcher: BundleSearcher
    excel_filename: str
    base: int

    def search(self, query: qm.TextQuery, loc: Locale = "CHS") -> qm.SearchResponse:
        return self.searcher.text.search(
            _search_req(query, loc, excel_filename=self.excel_filename, limit=100)
        )

    def ids(self, query: qm.TextQuery, loc: Locale = "CHS") -> list[int]:
        return [h.doc_id - self.base for h in self.search(query, loc).hits]

    def scores(self, query: qm.TextQuery, loc: Locale = "CHS") -> dict[int, float]:
        return {h.doc_id - self.base: h.score for h in self.search(query, loc).hits}

    def hits_by_id(self, query: qm.TextQuery, loc: Locale = "CHS") -> dict[int, qm.SearchHit]:
        return {h.doc_id - self.base: h for h in self.search(query, loc).hits}


@dataclass(frozen=True)
class _SliceBank:
    views: dict[str, _SliceView]

    def __getitem__(self, name: str) -> _SliceView:
        return self.views[name]


def _build_slices_dir(
    out_dir: Path, corpus: dict[str, tuple[Sequence[_DocSpec], Sequence[_DocSpec], int]]
) -> Path:
    dts: list[bm.DistinctTextRow] = []
    trs: list[bm.TextRecordRow] = []
    xrefs: list[bm.ExcelRefRow] = []
    for name, (chs, en, en_start) in corpus.items():
        base = _SLICE_BASE[name]
        xl_name = f"Slice_{name}"
        groups: tuple[tuple[Locale, int, Sequence[_DocSpec]], ...] = (
            ("CHS", base + 1, chs),
            ("EN", base + en_start, en),
        )
        for loc, start, specs in groups:
            for did, spec in enumerate(specs, start=start):
                text, rb_specs = (spec, ()) if isinstance(spec, str) else spec
                rec = _dt(did, text, loc)
                if rb_specs:
                    rec = msgspec.structs.replace(
                        rec, ruby_json=encode_ruby_annotations(_rubies(rb_specs, loc))
                    )
                key = f"{name}_{loc}_{did}"
                dts.append(rec)
                trs.append(_tr(did, key, loc))
                xrefs.append(_xref(key, xl_name))
    return _quick_bundle(out_dir, ("7.2",), dts, trs, xrefs=xrefs)


@pytest.fixture(scope="module")
def _slices(tmp_path_factory: pytest.TempPathFactory) -> Generator[_SliceBank]:
    with ExitStack() as stack:
        views: dict[str, _SliceView] = {}
        for bundle_name, corpus in _SLICE_GROUPS:
            out = fx.shared_fixture_dir(
                tmp_path_factory,
                bundle_name,
                lambda d, c=corpus: _build_slices_dir(d, c),
            )
            searcher = stack.enter_context(BundleSearcher(out, manifest_sha256=None))
            for name in corpus:
                views[name] = _SliceView(searcher, f"Slice_{name}", _SLICE_BASE[name])
        yield _SliceBank(views)


_M = _fz("蒙德")


def test_tantivy_tiered_ranking_chs_and_en(_ranking: BundleSearcher) -> None:
    s = _ranking
    for hidden in ("connection", "text_repo", "dialogue_repo", "excel_repo", "autocomplete"):
        assert not hasattr(s, hidden)
    chs, multi = _scores(s, _fz("风神")), _scores(s, _fz("风神 降临"))
    assert chs[2] > chs[1] > chs[4] > chs[5] and multi[1] > multi[3] > multi[8]
    en = _scores(s, _fz("breeze"), "EN")
    assert en[102] > en[101] > en[104] > en[105]
    assert _ids(s, _fz("breeze whispers"), "EN") == [101, 103]
    assert _ids(s, _fz("Mondstat"), "EN") == [105]
    assert s.text.search(_search_req(_ex("Mondstat"), "EN")).total == 0


def test_ruby_gap_blocks_cross_annotation_phrases(_ranking: BundleSearcher) -> None:
    t = _ranking.text
    assert t.search(_search_req(_ex("星河"))).total == 1
    assert t.search(_search_req(_ex("咏叹"))).total == 1
    assert t.search(_search_req(_ex("河咏"))).total == 0
    chs = _scores(_ranking, _fz("河咏"))
    assert chs[9] > chs[6]
    for q in (_ex("starsong"), _fz("starsong"), _ex("star song")):
        assert t.search(_search_req(q, "EN")).total == 0
    assert t.search(_search_req(_ex(_and("star", "song")), "EN")).total == 1
    en_split = t.search(_search_req(_fz("star song"), "EN"))
    assert en_split.total == 1 and en_split.hits[0].score < 2_500.0


def test_search_modes_and_operators(_rel_beta_searcher: BundleSearcher) -> None:
    t = _rel_beta_searcher.text
    assert t.search(_search_req(_ex("封神"))).total == 0
    assert any(
        h.keys[0].text_key == str(fx.TM_STABLE_RUBY)
        for h in t.search(_search_req(_fz("封神"))).hits
    )
    assert t.search(_search_req(_fz("风"))).total >= 1
    assert t.search(_search_req(_ex("风"))).total >= 1
    assert t.search(_search_req(_ex("Mondstat"), "EN")).total == 0
    assert t.search(_search_req(_fz("Mondstat"), "EN")).total > 0
    assert t.search(_search_req(_ex(_and("温迪", "蒲公英酒")))).total == 0
    assert t.search(_search_req(_ex(_or("温迪", "蒲公英酒")))).total == 2
    assert t.search(_search_req(_fz("温迪 蒲公英酒", "and"))).total == 0
    assert t.search(_search_req(_fz("温迪 蒲公英酒", "or"))).total >= 2


def test_search_channel_and_history_scopes(_rel_beta_searcher: BundleSearcher) -> None:
    t = _rel_beta_searcher.text

    def texts(ch: Channel, hist: bool) -> list[str]:
        return [
            h.text
            for h in t.search(_search_req(_ex("蒙德诗歌"), channel=ch, include_history=hist)).hits
        ]

    assert texts("REL", False) == ["新版蒙德诗歌"]
    assert set(texts("REL", True)) == {"旧版蒙德诗歌", "新版蒙德诗歌"}
    assert texts("BETA", False) == ["测试版修订蒙德诗歌"]
    assert set(texts("BETA", True)) == set(
        _ss("旧版蒙德诗歌|新版蒙德诗歌|测试版初稿蒙德诗歌|测试版修订蒙德诗歌")
    )
    for term, ch, hist, total in (
        ("三测旧书正文", "REL", False, 0),
        ("三测旧书正文", "REL", True, 1),
        ("测试服独占秘闻", "REL", True, 0),
        ("测试服独占秘闻", "BETA", False, 1),
    ):
        assert t.search(_search_req(_ex(term), channel=ch, include_history=hist)).total == total


def test_rel_only_bundle_rejects_beta_channel_requests(
    compiled_bundle_rel_only: tuple[Path, bm.Manifest],
) -> None:
    with BundleSearcher(compiled_bundle_rel_only[0], manifest_sha256=None) as s:
        rel_r = s.text.search(_search_req(_ex("蒙德诗歌"), channel="REL"))
        assert [h.text for h in rel_r.hits] == ["新版蒙德诗歌"]
        did, t, excel_svc, k = rel_r.hits[0].doc_id, s.text, s.excel, str(fx.TM_STABLE_RUBY)
        for call in (
            lambda: t.search(_search_req(_ex("蒙德诗歌"), channel="BETA")),
            lambda: t.doc_keys(qm.DocKeysRequest(doc_id=did, channel="BETA")),
            lambda: t.history(locale="CHS", text_source="TextMap", text_key=k, channel="BETA"),
            lambda: excel_svc.list_files(channel="BETA"),
            lambda: excel_svc.get_file(_XL, channel="BETA"),
            lambda: excel_svc.changelog(channel="BETA"),
            lambda: excel_svc.get_diff(_XL, channel="BETA"),
            lambda: excel_svc.autocomplete_files("Custom", channel="BETA"),
        ):
            fx.assert_raises(ValueError, call)


def test_search_filter_matrix(_rel_beta_searcher: BundleSearcher) -> None:
    t = _rel_beta_searcher.text
    sub = t.search(SearchRequest(query=_fz("Windrise"), locale="EN", text_sources=["Subtitle"]))
    assert sub.total == 1 and sub.hits[0].text_source == "Subtitle"
    for term, ver, key in (
        ("风花之歌", "7.2", fx.TM_ADDED_REL),
        ("温迪", "0.9", fx.TM_STABLE_RUBY),
    ):
        r = t.search(
            _search_req(_ex(term), first_seen_kind="value", first_seen_min=ver, first_seen_max=ver)
        )
        assert r.total == 1 and r.hits[0].keys[0].text_key == str(key)
    by_role = t.search(_search_req(_fz("蒙德城"), talk_role_id=str(fx.NPC_AMBER)))
    assert any(k.text_key == str(fx.TM_DL_AQ_1) for h in by_role.hits for k in h.keys)
    assert (
        t.search(_search_req(_fz("蒲公英酒"), collection_id=f"anecdote:{fx.ANECDOTE_NEW_ID}")).total
        == 1
    )
    assert t.search(_search_req(_fz("古老铭文"), collection_id=f"quest:{fx.MQ_WQ_SOLO}")).total == 1
    assert t.search(_search_req(_fz("蒙德城"), chapter_id=_CH_ID)).total >= 1
    assert t.search(_search_req(_ex("风花节"), activity_id=_ACT)).total == 1
    by_xl = t.search(_search_req(_ex("新版蒙德诗歌"), excel_filename=f"{_XL}.json"))
    assert by_xl.total == 1
    assert all(any(r.filename == _XL for r in k.excel_refs) for k in by_xl.hits[0].keys)
    assert t.search(_search_req(excel_filename=_XL, ref_kinds=["excel"])).total >= 1
    assert (
        t.search(_search_req(_ex("测试版修订蒙德诗歌"), channel="BETA", excel_filename=_XL)).total
        == 1
    )
    by_xl_keys = t.doc_keys(qm.DocKeysRequest(doc_id=by_xl.hits[0].doc_id, excel_filename=_XL))
    assert by_xl_keys.total >= 1
    assert all(any(r.filename == _XL for r in k.excel_refs) for k in by_xl_keys.keys)


@pytest.mark.parametrize(
    ("req", "with_amber"),
    [
        pytest.param(
            _search_req(_M, talk_role_id=str(fx.NPC_AMBER)), True, id="both_speaker_and_talk_role"
        ),
        pytest.param(
            _search_req(_M, collection_id=_MQ_CID, chapter_id=_CH_ID),
            False,
            id="collection_and_chapter",
        ),
        pytest.param(
            _search_req(_M, chapter_id=_CH_ID, activity_id=_ACT),
            False,
            id="chapter_and_activity",
        ),
        pytest.param(_search_req(_M, speaker_name="   "), False, id="blank_speaker_name"),
        pytest.param(_search_req(_M, talk_role_id="   "), False, id="blank_talk_role_id"),
        pytest.param(_search_req(_M, collection_id="  "), False, id="blank_collection_id"),
        pytest.param(_search_req(_M, excel_filename="  "), False, id="blank_excel_filename"),
        pytest.param(_search_req(_M, excel_filename=_XL), True, id="excel_filename_with_speaker"),
        pytest.param(
            _search_req(_M, excel_filename=_XL, ref_kinds=["dialogue"]),
            False,
            id="excel_with_dialogue_rk",
        ),
        pytest.param(
            _search_req(_M, excel_filename=_XL, ref_kinds=["excel", "none"]),
            False,
            id="excel_with_none_rk",
        ),
        pytest.param(_search_req(_M, offset=51), False, id="offset_exceeds_max"),
        pytest.param(
            _search_req(_M, first_seen_min="7.2", first_seen_max="7.1"),
            False,
            id="inverted_version_range",
        ),
        pytest.param(_search_req(_M, first_seen_min="bad"), False, id="invalid_version_label"),
    ],
)
def test_search_rejects_invalid_filter_combinations(
    _rel_beta_searcher: BundleSearcher, req: SearchRequest, with_amber: bool
) -> None:
    with BundleSearcher(
        _rel_beta_searcher.bundle_dir,
        manifest_sha256=None,
        limits=QueryLimits(max_search_offset=50),
    ) as s:
        final = msgspec.structs.replace(req, speaker_name="安柏") if with_amber else req
        fx.assert_raises(ValueError, s.text.search, final)


def test_adaptive_overfetch_shared_doc_post_filtering(_rel_beta_searcher: BundleSearcher) -> None:
    t = _rel_beta_searcher.text
    xl_k, dl_k = str(fx.TM_SHARED_EXCEL), str(fx.TM_SHARED_DIALOGUE)
    shared = {xl_k, dl_k}
    for loc, query, amber_name in (
        ("CHS", "星海共鸣", "安柏"),
        ("EN", "Starlight Resonance", "Amber"),
    ):
        q = _ex(query)
        unf = t.search(_search_req(q, loc))
        h0 = unf.hits[0]
        assert unf.total == 1 and h0.total_key_count == 2 and set(_text_keys(h0.keys)) == shared
        for req, exp in (
            (_search_req(q, loc, speaker_name=amber_name), [dl_k]),
            (_search_req(q, loc, ref_kinds=["excel"]), [xl_k]),
            (_search_req(q, loc, ref_kinds=["dialogue"]), [dl_k]),
        ):
            r = t.search(req)
            assert r.total == 1 and _text_keys(r.hits[0].keys) == exp
        both = t.search(_search_req(q, loc, ref_kinds=["excel", "dialogue"]))
        assert both.total == 1 and set(_text_keys(both.hits[0].keys)) == shared
        none_rk = t.search(_search_req(q, loc, ref_kinds=["none"]))
        assert none_rk.total == 0 and none_rk.hits == []
        for bad in (
            _search_req(q, loc, speaker_name=amber_name, ref_kinds=["dialogue", "none"]),
            _search_req(q, loc, channel="BETA", ref_kinds=["dialogue"]),
            _search_req(q, loc, channel="BETA", speaker_name=amber_name),
        ):
            fx.assert_raises(ValueError, t.search, bad)
        fx.assert_raises(
            ValueError,
            t.doc_keys,
            qm.DocKeysRequest(doc_id=unf.hits[0].doc_id, channel="BETA", ref_kinds=["dialogue"]),
        )
        beta_sh = t.search(_search_req(q, loc, channel="BETA"))
        assert beta_sh.total == 1 and all(k.dialogue_refs == [] for k in beta_sh.hits[0].keys)


def test_empty_query_browse_sort_orders(_rel_beta_searcher: BundleSearcher) -> None:
    t = _rel_beta_searcher.text

    def br(sort: qm.SearchSort, loc: Locale = "CHS") -> list[qm.SearchHit]:
        return t.search(_search_req(locale=loc, sort=sort, limit=100)).hits

    fx.assert_raises(ValueError, t.search, _search_req(sort="relevance"))
    unf = t.search(_search_req(limit=100))
    assert unf.query is None and unf.total == len(unf.hits) > 5 and unf.sort == "newest"
    assert all(h.score == 0.0 and h.change is None for h in unf.hits)
    nc = [encode_version(h.value_first_seen) for h in unf.hits]
    assert nc == sorted(nc, reverse=True)
    oldest = t.search(_search_req(sort="oldest", limit=100))
    oc = [encode_version(h.value_first_seen) for h in oldest.hits]
    assert oldest.total == unf.total and oldest.sort == "oldest" and oc == sorted(oc)
    v72 = [TEXT_SOURCE_RANK[h.text_source] for h in unf.hits if h.value_first_seen == "7.2"]
    assert v72 == sorted(v72)
    la = [len(h.text) for h in br("length_asc", "EN")]
    ld = [len(h.text) for h in br("length_desc", "EN")]
    assert la == sorted(la) and ld == sorted(ld, reverse=True)
    ea, ed = br("alpha_asc", "EN"), br("alpha_desc", "EN")
    assert [h.doc_id for h in ea] == [h.doc_id for h in ed][::-1]
    assert [h.text[:40].lower() for h in ea] == sorted(h.text[:40].lower() for h in ea)
    assert [h.doc_id for h in br("alpha_asc")] == [h.doc_id for h in br("alpha_desc")][::-1]


def test_empty_query_browse_filters_and_pagination(_rel_beta_searcher: BundleSearcher) -> None:
    t = _rel_beta_searcher.text
    d = t.search(_search_req(ref_kinds=["dialogue"], limit=100))
    assert d.total == len(d.hits) >= 1 and all(k.dialogue_refs for h in d.hits for k in h.keys)
    x = t.search(_search_req(ref_kinds=["excel"], limit=100))
    assert x.total == len(x.hits) >= 1 and all(k.excel_refs for h in x.hits for k in h.keys)
    by_rng = t.search(_search_req(first_seen_min="7.1", first_seen_max="7.2", limit=100))
    assert by_rng.total == len(by_rng.hits) >= 2
    assert all(_V71 <= encode_version(h.value_first_seen) <= _V72 for h in by_rng.hits)
    by_xl_v = t.search(_search_req(ref_kinds=["excel"], first_seen_min="7.2", first_seen_max="7.2"))
    assert by_xl_v.total == len(by_xl_v.hits) >= 1
    assert all(h.score == 0.0 and h.value_first_seen == "7.2" for h in by_xl_v.hits)
    by_spk = t.search(_search_req(speaker_name="安柏"))
    sv = [encode_version(h.value_first_seen) for h in by_spk.hits]
    assert by_spk.total >= 5 and sv == sorted(sv, reverse=True)
    assert t.search(_search_req(locale="EN", talk_role_id=str(fx.NPC_AMBER))).total >= 4
    fx.assert_raises(ValueError, t.search, _search_req(channel="BETA", speaker_name="安柏"))
    bv = t.search(
        _search_req(first_seen_kind="value", first_seen_min="7.2", first_seen_max="7.2", limit=100)
    )
    assert bv.total == len(bv.hits) and all(h.value_first_seen == "7.2" for h in bv.hits)
    pb = _search_req(first_seen_kind="pair", first_seen_min="7.2", first_seen_max="7.2")
    by_pair = t.search(msgspec.structs.replace(pb, limit=100))
    assert by_pair.total == len(by_pair.hits) >= 1
    assert all(all(k.pair_first_seen == "7.2" for k in h.keys) for h in by_pair.hits)
    p1 = t.search(msgspec.structs.replace(pb, limit=2, offset=0))
    p2 = t.search(msgspec.structs.replace(pb, limit=2, offset=2))
    assert p1.total == p2.total == by_pair.total
    got = [h.doc_id for h in p1.hits + p2.hits]
    assert got == [h.doc_id for h in by_pair.hits[: len(got)]]
    cnt = t.search(
        msgspec.structs.replace(
            _search_req(first_seen_min="7.2", first_seen_max="7.2", limit=0),
            text_sources=["TextMap"],
        )
    )
    assert cnt.total >= 1 and cnt.hits == []


def test_ref_kind_dialogue_precedence_and_beta_excel_isolation(
    _ref_kind_searcher: BundleSearcher,
) -> None:
    s, t = _ref_kind_searcher, _ref_kind_searcher.text
    _, counts = read_sqlite_stats(s.bundle_dir / "data.sqlite")
    assert (counts.excel_files, counts.text_excel_refs) == (2, 2)
    qref = [qm.ExcelRef(filename="QuestExcelConfigData", first_line=0, match_count=1)]
    assert [f.filename for f in s.excel.list_files().files] == ["ItemExcelConfigData"]
    assert [f.filename for f in s.excel.list_files(channel="BETA").files] == [
        "ItemExcelConfigData",
        "QuestExcelConfigData",
    ]
    rel_ov = t.search(_search_req(_ex("重叠加载词条")))
    assert rel_ov.total == 1 and set(_text_keys(rel_ov.hits[0].keys)) == {"2001", "2002"}
    assert all(k.dialogue_refs and not k.excel_refs for k in rel_ov.hits[0].keys)
    assert t.search(_search_req(_ex("重叠加载词条"), ref_kinds=["excel"])).total == 0
    beta_ov = t.search(_search_req(_ex("重叠加载词条"), channel="BETA", ref_kinds=["excel"]))
    bk = beta_ov.hits[0].keys[0]
    assert beta_ov.total == 1 and _text_keys(beta_ov.hits[0].keys) == ["2001"]
    assert bk.excel_refs == qref and bk.dialogue_refs == []
    rel_cl = t.search(_search_req(channel="REL", changelog="all"))
    beta_cl = t.search(_search_req(channel="BETA", changelog="all"))
    rk0, bk0 = rel_cl.hits[0].keys[0], beta_cl.hits[0].keys[0]
    assert rel_cl.total == 1 and isinstance(rel_cl.hits[0].change, qm.AddedChange)
    assert rk0.dialogue_refs and not rk0.excel_refs
    assert beta_cl.total == 1 and isinstance(beta_cl.hits[0].change, qm.AddedChange)
    assert bk0.excel_refs == qref and bk0.dialogue_refs == []


@pytest.mark.parametrize(
    ("rk_list", "expected_keys"),
    [
        (["dialogue"], ["1001"]),
        (["excel"], ["1002"]),
        (["none"], ["1003"]),
        (["excel", "none"], ["1002", "1003"]),
        (["dialogue", "excel"], ["1001", "1002"]),
        (["dialogue", "none"], ["1001", "1003"]),
        (["dialogue", "excel", "none"], ["1001", "1002", "1003"]),
    ],
)
def test_ref_kind_subsets_partition_search_doc_keys_and_beta(
    _ref_kind_searcher: BundleSearcher, rk_list: list[qm.RefKind], expected_keys: list[str]
) -> None:
    t = _ref_kind_searcher.text
    for hist in (False, True):
        sr = t.search(_search_req(_ex("共用文本"), include_history=hist, ref_kinds=rk_list))
        h0 = sr.hits[0]
        assert (sr.total, h0.doc_id, h0.total_key_count) == (1, 1, len(expected_keys))
        assert _text_keys(h0.keys) == expected_keys
        dk = t.doc_keys(qm.DocKeysRequest(doc_id=1, include_history=hist, ref_kinds=rk_list))
        assert (dk.doc_id, dk.total) == (1, len(expected_keys))
        assert _text_keys(dk.keys) == expected_keys
        pair = t.search(
            _search_req(
                first_seen_kind="pair",
                first_seen_min="7.2",
                first_seen_max="7.2",
                include_history=hist,
                ref_kinds=rk_list,
            )
        )
        d1 = [h for h in pair.hits if h.doc_id == 1]
        assert len(d1) == 1 and _text_keys(d1[0].keys) == expected_keys
    if rk_list == ["none"]:
        bn = t.search(
            _search_req(_ex("共用文本"), channel="BETA", include_history=True, ref_kinds=["none"])
        )
        assert bn.total == 1 and _text_keys(bn.hits[0].keys) == ["1001", "1003"]
        assert all(k.dialogue_refs == [] for k in bn.hits[0].keys)


def test_cross_locale_secondary_hydration(_rel_beta_searcher: BundleSearcher) -> None:
    res = _rel_beta_searcher.text.search(
        SearchRequest(query=_ex("温迪"), locale="CHS", secondary_locale="EN")
    )
    key = res.hits[0].keys[0]
    assert (
        res.total == 1
        and res.secondary_locale == "EN"
        and key.text_key == str(fx.TM_STABLE_RUBY)
        and key.secondary is not None
    )
    sec = key.secondary
    assert "Venti" in sec.text and sec.rubies and sec.rubies[0].text == "DAnemo"
    assert (sec.version_spans, sec.pair_first_seen, sec.change) == ("0.9-7.2", "0.9", None)


def test_search_pair_first_seen_distinguishes_key_debut_from_value_debut(
    _phase_bundle: Path,
) -> None:
    with BundleSearcher(_phase_bundle, manifest_sha256=None) as s:
        t = s.text
        assert (
            t.search(
                _search_req(
                    _ex("相位分页测试"),
                    first_seen_kind="value",
                    first_seen_min="7.2",
                    first_seen_max="7.2",
                )
            ).total
            == 0
        )
        p = t.search(
            _search_req(
                _ex("相位分页测试"),
                first_seen_kind="pair",
                first_seen_min="7.2",
                first_seen_max="7.2",
            )
        )
        assert p.total == 1 and _text_keys(p.hits[0].keys) == ["k1_rel_only"]


def test_doc_keys_history_orders_latest_channel_before_historical_keys(_phase_bundle: Path) -> None:
    cases: tuple[tuple[Channel, list[str]], ...] = (
        ("BETA", ["k3_both", "k2_beta_only", "k1_rel_only", "k0_hist_only"]),
        ("REL", ["k1_rel_only", "k3_both", "k0_hist_only"]),
    )
    with BundleSearcher(_phase_bundle, manifest_sha256=None, limits=QueryLimits.unbounded()) as s:
        for ch, exp in cases:
            full = s.text.doc_keys(
                qm.DocKeysRequest(doc_id=1, channel=ch, include_history=True, limit=None)
            )
            assert full.total == len(exp) and _text_keys(full.keys) == exp
            paged = [
                s.text.doc_keys(
                    qm.DocKeysRequest(doc_id=1, channel=ch, include_history=True, limit=1, offset=i)
                )
                for i in range(len(exp))
            ]
            assert [r.keys[0].text_key for r in paged] == exp


def test_key_ordering_prioritizes_ref_kind_then_newest_first_seen_then_key(
    tmp_path: Path,
) -> None:
    v70 = encode_version("7.0")
    rem: CollectionKind = "reminder"
    dlg_keys = ("d_old", "d_new_b", "d_new_a")
    dlg = dm.DialogueBuildResult(
        version="7.2",
        speakers=[dm.SpeakerRecord(speaker_id=1, name_chs="派蒙", name_en="Paimon", line_count=3)],
        activities=[],
        activity_links=[],
        collections=[
            dm.DialogueCollectionRecord(
                collection_id=rem,
                kind=rem,
                sort_order=1,
                title_chs="提示",
                title_en="Reminder",
                line_count=3,
                conversation_count=1,
            )
        ],
        quests=[],
        subquests=[],
        conversations=[
            dm.ConversationRecord(
                conversation_id=1,
                conv_key=f"{rem}/10",
                collection_id=rem,
                source_kind=rem,
                line_count=3,
            )
        ],
        dialogue_lines=[
            dm.DialogueLineRecord(
                line_id=i + 1,
                conversation_id=1,
                collection_id=rem,
                seq_idx=i,
                dialog_node_id=10 + i,
                text_key=tk,
                doc_id_chs=1,
                speaker_id=1,
            )
            for i, tk in enumerate(dlg_keys)
        ],
        collection_speaker_counts=[],
        changelog_collections=[],
        changelog_speakers=[],
    )
    out = _quick_bundle(
        tmp_path,
        ("7.0", "7.1", ("7.2", True), ("7.2.50", True)),
        [
            _dt(1, "排序优先级词条", ver=v70, beta=True),
            _dt(2, "旧版词条", ver=v70, rel=False),
        ],
        [
            _tr(1, "n_old", ver=_V71, spans="7.1-7.2", sa="7.1-7.2.50", beta=True),
            _tr(1, "n_new", ver=_V72, spans="7.2", sa="7.2-7.2.50", beta=True),
            _tr(1, "x_old", ver=_V71, spans="7.1-7.2", sa="7.1-7.2.50", beta=True),
            _tr(1, "x_new_b", ver=_V72, spans="7.2", sa="7.2-7.2.50", beta=True),
            _tr(1, "x_new_a", ver=_V72, spans="7.2", sa="7.2-7.2.50", beta=True),
            _tr(1, "d_old", ver=_V71, spans="7.1-7.2", sa="7.1-7.2.50", beta=True),
            _tr(1, "d_new_b", ver=_V72, spans="7.2", sa="7.2-7.2.50", beta=True),
            _tr(1, "d_new_a", ver=_V72, spans="7.2", sa="7.2-7.2.50", beta=True),
            _tr(1, "h_old", ver=v70, spans="7.0", rel=False),
            _tr(1, "h_new", ver=_V71, spans="7.1", rel=False),
            _tr(2, "n_new", ver=_V71, spans="7.1", rel=False),
            _tr(2, "x_old", ver=_V71, spans="7.1", rel=False),
            _tr(2, "d_old", ver=_V71, spans="7.1", rel=False),
            _tr(2, "d_new_a", ver=_V71, spans="7.1", rel=False),
        ],
        xrefs=[
            _xref("x_old", "ItemExcelConfigData", beta=True),
            _xref("x_new_b", "ItemExcelConfigData", beta=True),
            _xref("x_new_a", "ItemExcelConfigData", beta=True),
        ],
        cl=[
            _cl("n_new", 1, 2, ch="REL"),
            _cl("x_old", 1, 2, ch="REL"),
            _cl("d_old", 1, 2, ch="REL"),
            _cl("d_new_a", 1, 2, ch="REL"),
        ],
        dlg=dlg,
    )
    exp_rel_latest = [
        "d_new_a",
        "d_new_b",
        "d_old",
        "x_new_a",
        "x_new_b",
        "x_old",
        "n_new",
        "n_old",
    ]
    exp_rel_hist = [*exp_rel_latest, "h_new", "h_old"]
    exp_beta_latest = [
        "x_new_a",
        "x_new_b",
        "x_old",
        "d_new_a",
        "d_new_b",
        "n_new",
        "d_old",
        "n_old",
    ]
    exp_modified = ["d_new_a", "d_old", "x_old", "n_new"]
    with BundleSearcher(out, manifest_sha256=None, limits=QueryLimits.unbounded()) as s:
        rel_search = s.text.search(_search_req(key_limit=5))
        rel_hit = next(h for h in rel_search.hits if h.doc_id == 1)
        assert _text_keys(rel_hit.keys) == exp_rel_latest[:5]
        rel_rest = s.text.doc_keys(qm.DocKeysRequest(doc_id=1, limit=50, offset=5))
        assert _text_keys(rel_rest.keys) == exp_rel_latest[5:]

        rel_hist = s.text.doc_keys(qm.DocKeysRequest(doc_id=1, include_history=True, limit=None))
        assert _text_keys(rel_hist.keys) == exp_rel_hist
        paged_hist = [
            s.text.doc_keys(qm.DocKeysRequest(doc_id=1, include_history=True, limit=1, offset=i))
            for i in range(len(exp_rel_hist))
        ]
        assert [r.keys[0].text_key for r in paged_hist] == exp_rel_hist

        beta_keys = s.text.doc_keys(qm.DocKeysRequest(doc_id=1, channel="BETA", limit=None))
        assert _text_keys(beta_keys.keys) == exp_beta_latest

        mod_search = s.text.search(_search_req(changelog="modified", key_limit=2))
        assert len(mod_search.hits) == 1
        assert _text_keys(mod_search.hits[0].keys) == exp_modified[:2]
        mod_dk = s.text.doc_keys(
            qm.DocKeysRequest(doc_id=1, changelog="modified", old_doc_id=2, limit=None)
        )
        assert _text_keys(mod_dk.keys) == exp_modified


def test_highlighting_clean_map_combining_marks_italics_and_fallbacks(
    _rel_beta_searcher: BundleSearcher, _slices: _SliceBank
) -> None:
    t, hk = _rel_beta_searcher.text, str(fx.TM_HIGHLIGHT)
    en, chs = (
        t.history(locale=lc, text_source="TextMap", text_key=hk).entries[0].text
        for lc in ("EN", "CHS")
    )
    assert en == "Caf\u0065\u0301 and Lumine running dawn" and chs == "咖啡与荧的晨光"
    browse_en = t.search(_search_req(locale="EN", limit=100))
    assert all(h.text_highlights == [] and h.ruby_highlights == [] for h in browse_en.hits)

    def _hit_for_text(query: qm.TextQuery, target: str, loc: Locale = "EN") -> qm.SearchHit:
        return next(
            h for h in t.search(_search_req(query, loc, limit=100)).hits if h.text == target
        )

    cafe_hit = _hit_for_text(_fz("caf\u00e9"), en)
    assert _spans(cafe_hit.text_highlights) == [(0, 5)]
    assert _slice_spans(en, cafe_hit.text_highlights) == ["Caf\u0065\u0301"]
    assert all(h.text != en for h in t.search(_search_req(_ex("caf\u00e9"), "EN")).hits)
    assert all(h.text != en for h in t.search(_search_req(_ex("runs"), "EN")).hits)
    for query, target, loc, exp in (
        (_ex("caf\u0065\u0301"), en, "EN", ["Caf\u0065\u0301"]),
        (_ex("and Lumine"), en, "EN", ["and Lumine"]),
        (_ex(_and("and", "Lumine")), en, "EN", ["and", "Lumine"]),
        (_ex("与荧的"), chs, "CHS", ["与荧的"]),
        (_fz("runs"), en, "EN", ["running"]),
    ):
        hit = _hit_for_text(query, target, loc)
        assert _slice_spans(hit.text, hit.text_highlights) == exp
    sv = _slices["hl_fallbacks"]
    for query, doc_idx, loc, exp in (
        (_ex("<i>"), 101, "EN", ["<i>"]),
        (_fz("Mondstat"), 102, "EN", ["Mondstadt"]),
        (_fz("Chicome Kalomte", "or"), 103, "EN", ["Chicome"]),
        (_fz("封神"), 1, "CHS", ["神"]),
        (_fz("风神"), 2, "CHS", ["风", "神"]),
        (_fz("PS5"), 3, "CHS", ["PS5"]),
    ):
        hit = sv.hits_by_id(query, loc)[doc_idx]
        assert _slice_spans(hit.text, hit.text_highlights) == exp
    assert sv.search(_fz("Kalomte"), "EN").total == 0
    assert sv.search(_fz("kanruiya"), "CHS").total == 0
    bh, rh = t.search(_search_req(_ex("温迪"))).hits[0], t.search(_search_req(_ex("风神"))).hits[0]
    assert bh.text_highlights and bh.ruby_highlights == []
    assert (
        rh.text_highlights == []
        and len(rh.ruby_highlights) == 1
        and rh.ruby_highlights[0].ruby_index == 0
    )


def test_autocomplete_validation_and_lookup_contracts(_rel_beta_searcher: BundleSearcher) -> None:
    ac_s, ac_c, ac_f = (
        _rel_beta_searcher.dialogue.autocomplete_speakers,
        _rel_beta_searcher.dialogue.autocomplete_collections,
        _rel_beta_searcher.excel.autocomplete_files,
    )
    for qs, qc, qf, lim in (
        ("", "", "", 20),
        ("", "", "", 0),
        ("   ", "   ", "   ", 20),
        ("   ", "   ", "   ", 0),
        ("Amber", "风", "Custom", -1),
    ):
        fx.assert_raises(ValueError, ac_s, qs, locale="EN", limit=lim)
        fx.assert_raises(ValueError, ac_c, qc, limit=lim)
        fx.assert_raises(ValueError, ac_f, qf, limit=lim)
    assert ac_s("Amber", locale="EN", limit=0) == [] and ac_s("<i></i>", locale="EN") == []
    assert ac_c("风", limit=0) == [] and ac_c("<i></i>") == []
    assert ac_f("Custom", limit=0) == [] and ac_f("<i></i>") == []
    assert [x.name for x in ac_s("Outrider", locale="EN", limit=10)] == [
        "Outrider",
        "Mysterious Outrider",
    ]
    assert ac_s("安柏", limit=10)[0].name == "安柏"
    for q, loc in (
        ("anbai", "CHS"),
        ("anbai", "EN"),
        ("Amber", "CHS"),
        ("安柏", "EN"),
        (str(fx.NPC_AMBER)[:-1], "EN"),
    ):
        assert ac_s(q, locale=loc, limit=10) == []
    assert [x.name for x in ac_s(str(fx.NPC_AMBER), locale="EN")] == ["Amber"]
    wind = ac_c("风", limit=20)
    assert {h.match_kind for h in wind} == {"collection", "chapter", "activity", "series"}
    quest_hit = next(h for h in wind if h.collection_id == _MQ_CID)
    assert (
        quest_hit.match_kind,
        quest_hit.source_id,
        quest_hit.chapter_id,
        quest_hit.parent_title,
    ) == (
        "collection",
        _MQ,
        _CH_ID,
        "捕风的异乡人",
    )
    act = next(h for h in wind if h.match_kind == "activity")
    assert (act.activity_id, act.direct_collection_id) == (_ACT, f"activity_talk:{_ACT}")
    assert ac_c("风花") and ac_c("Windblume", locale="EN")
    for q, loc in (
        ("风花", "EN"),
        ("fenghua", "CHS"),
        ("fenghua", "EN"),
        ("Windblume", "CHS"),
        (str(fx.CHAPTER_ID)[:-1], "CHS"),
    ):
        assert ac_c(q, locale=loc) == []
    assert ac_c(str(fx.CHAPTER_ID))[0].chapter_id == _CH_ID
    assert ac_c(str(_MQ))[0].collection_id == _MQ_CID
    assert ac_c(str(_ACT))[0].activity_id == _ACT
    assert ac_f("customitem") == [_XL]


def test_autocomplete_speakers_ranks_by_match_tier_and_total_lines(
    _autocomplete_searcher: BundleSearcher,
) -> None:
    def sp(q: str, loc: Locale) -> list[str]:
        return [
            s.name for s in _autocomplete_searcher.dialogue.autocomplete_speakers(q, locale=loc)
        ]

    assert sp("xing", "CHS") == []
    assert sp("行", "CHS") == ["行", "行人", "行长", "行旅", "行者", "大行"]
    assert sp("xing", "EN") == ["Xing", "Xingren", "Xingzhang", "Xinglv", "Xingzhe", "Baxing"]
    assert sp("5555", "EN") == ["Role Holder"] and sp("555", "EN") == []


def test_autocomplete_collections_and_excel_files_rank_match_tiers(
    _autocomplete_searcher: BundleSearcher,
) -> None:
    ac_c = _autocomplete_searcher.dialogue.autocomplete_collections
    ac_f = _autocomplete_searcher.excel.autocomplete_files
    assert [c.collection_id for c in ac_c("100")] == [f"anecdote:{n}" for n in (100, 50, 40, 30)]
    assert [c.collection_id for c in ac_c("100", locale="EN")] == ["anecdote:100"]
    assert ac_f("item") == ["Item", "ItemExcelConfigData", "AlphaItemConfig"]
    assert ac_f("beta", channel="BETA") == ["BetaOnlyConfig"]
    fx.assert_raises(ValueError, ac_f, "", channel="BETA")


def test_autocomplete_query_length_cap(_rel_beta_searcher: BundleSearcher) -> None:
    ok, bad = "a" * 128, "a" * 129
    assert _rel_beta_searcher.dialogue.autocomplete_speakers(ok, locale="EN") == []
    assert _rel_beta_searcher.dialogue.autocomplete_collections(ok, locale="EN") == []
    assert _rel_beta_searcher.excel.autocomplete_files(ok) == []
    for call in (
        lambda: _rel_beta_searcher.dialogue.autocomplete_speakers(bad, locale="EN"),
        lambda: _rel_beta_searcher.dialogue.autocomplete_collections(bad, locale="EN"),
        lambda: _rel_beta_searcher.excel.autocomplete_files(bad),
    ):
        fx.assert_raises(ValueError, call)


def test_searcher_lifecycle_error_handling_and_manifest_pinning(
    _rel_beta_searcher: BundleSearcher, tmp_path: Path
) -> None:
    bdir = _rel_beta_searcher.bundle_dir
    expected_sha = compute_file_sha256(bdir / "manifest.json")
    fx.assert_raises(ValueError, QueryLimits, max_search_offset=-1)
    fx.assert_raises(TypeError, BundleSearcher, bdir)
    broken = tmp_path / "broken_tantivy"
    shutil.copytree(bdir, broken)
    shutil.rmtree(broken / "tantivy" / "en")
    fx.assert_raises(ValueError, BundleSearcher, broken, manifest_sha256=None)
    fx.assert_raises(ValueError, BundleSearcher, bdir, manifest_sha256="0" * 64)
    fx.assert_raises(ValueError, BundleSearcher, bdir, manifest_sha256="not-a-sha256")
    tampered = tmp_path / "tampered_bundle"
    shutil.copytree(bdir, tampered)
    (tampered / "data.sqlite").write_bytes((tampered / "data.sqlite").read_bytes() + b"x")
    fx.assert_raises(
        ValueError,
        BundleSearcher,
        tampered,
        manifest_sha256=None,
        verify_checksums=True,
        match="checksum verification failed",
    )
    with BundleSearcher(bdir, manifest_sha256=expected_sha.upper(), verify_checksums=True) as s:
        assert s.bundle_dir == bdir.resolve()
        assert s.manifest_sha256 == expected_sha
        assert s.text.search(_search_req(_fz("温迪"))).total >= 1
    with BundleSearcher(str(bdir), manifest_sha256=None) as s2:
        assert s2.manifest_sha256 == expected_sha
    fx.assert_raises(sqlite3.ProgrammingError, s.dialogue.list_collections)
    fx.assert_raises(sqlite3.ProgrammingError, s.text.search, _search_req(_fz("温迪")))
    s.close()


def test_text_changelog_groups_modified_ahead_of_added_and_paginates(
    _changelog_searcher: BundleSearcher,
) -> None:
    t = _changelog_searcher.text
    _, counts = read_sqlite_stats(_changelog_searcher.bundle_dir / "data.sqlite")
    rc = counts.changelog["REL"]["CHS"]
    assert (rc["TextMap"]["modified"].groups, rc["TextMap"]["modified"].keys) == (2, 3)
    assert (rc["TextMap"]["added"].groups, rc["TextMap"]["added"].keys) == (2, 3)
    assert rc["Readable"]["added"].groups == 1
    for call in (
        lambda: t.search(_search_req(changelog="all", include_history=True)),
        lambda: t.search(_search_req(channel="BETA", changelog="all")),
    ):
        fx.assert_raises(ValueError, call)
    all_e = t.search(_search_req(changelog="all", limit=20))
    assert all_e.total == 5 and [h.doc_id for h in all_e.hits[2:]] == [5, 3, 4]
    assert [type(h.change) for h in all_e.hits] == [qm.ModifiedChange] * 2 + [qm.AddedChange] * 3
    mod = {
        h.change.old_doc_id: h for h in all_e.hits[:2] if isinstance(h.change, qm.ModifiedChange)
    }
    assert set(mod) == {1, 2} and (mod[1].total_key_count, mod[2].total_key_count) == (2, 1)
    assert _text_keys(mod[1].keys) == ["k_mod_a1", "k_mod_a2"]
    assert _text_keys(mod[2].keys) == ["k_mod_b1"]
    assert isinstance(mod[1].change, qm.ModifiedChange) and isinstance(
        mod[1].change.diff[0], qm.DiffReplaceBlock
    )
    doc4 = next(h for h in all_e.hits[2:] if h.doc_id == 4)
    assert doc4.total_key_count == 2
    assert _text_keys(doc4.keys) == ["k_added_reused_1", "k_added_reused_2"]
    paged = [t.search(_search_req(changelog="all", limit=1, offset=i)).hits[0] for i in range(5)]
    assert [(h.doc_id, type(h.change)) for h in paged] == [
        (h.doc_id, type(h.change)) for h in all_e.hits
    ]
    wire = msgspec.json.encode(all_e).decode("utf-8")
    for tag in ('"kind":"modified"', '"kind":"added"', '"kind":"replace"'):
        assert tag in wire


def test_text_changelog_searches_old_and_new_text_with_doc_key_isolation(
    _changelog_searcher: BundleSearcher,
) -> None:
    t = _changelog_searcher.text
    old_s = t.search(_search_req(_ex("承压"), changelog="modified", ref_kinds=["excel"]))
    hit = old_s.hits[0]
    assert old_s.total == 1 and hit.doc_id == 3 and isinstance(hit.change, qm.ModifiedChange)
    assert (
        hit.change.old_doc_id == 1
        and hit.text_highlights == []
        and len(hit.change.old_text_highlights) == 1
    )
    assert _text_keys(hit.keys) == ["k_mod_a1", "k_mod_a2"]
    by_xl = t.search(
        _search_req(_ex("承压"), changelog="modified", excel_filename="ShieldExcelConfigData")
    )
    assert by_xl.total == 1 and _text_keys(by_xl.hits[0].keys) == ["k_mod_a1", "k_mod_a2"]
    merged = t.search(_search_req(_ex("护盾"), changelog="all"))
    assert merged.total == 3
    assert sum(isinstance(h.change, qm.ModifiedChange) for h in merged.hits) == 2
    assert sum(isinstance(h.change, qm.AddedChange) for h in merged.hits) == 1
    xl_added = t.search(_search_req(changelog="added", ref_kinds=["excel"]))
    assert xl_added.total == 0 and xl_added.hits == []
    dk_a = t.doc_keys(
        qm.DocKeysRequest(doc_id=3, changelog="modified", old_doc_id=1, limit=1, offset=1)
    )
    assert dk_a.total == 2 and _text_keys(dk_a.keys) == ["k_mod_a2"]
    dk_b = t.doc_keys(qm.DocKeysRequest(doc_id=3, changelog="modified", old_doc_id=2))
    assert dk_b.total == 1 and _text_keys(dk_b.keys) == ["k_mod_b1"]
    dk_4 = t.doc_keys(qm.DocKeysRequest(doc_id=4, changelog="added"))
    assert dk_4.total == 2 and _text_keys(dk_4.keys) == ["k_added_reused_1", "k_added_reused_2"]


def test_excel_browser_localization_jump_windowing_diff_and_search(
    _rel_beta_searcher: BundleSearcher,
) -> None:
    _, counts = read_sqlite_stats(_rel_beta_searcher.bundle_dir / "data.sqlite")
    assert len(_rel_beta_searcher.manifest_sha256) == 64
    ec = counts.excel_changelogs
    assert ec is not None and ec["REL"]["CHS"]["modified"] >= 1
    excel_svc = _rel_beta_searcher.excel
    gf, gd = excel_svc.get_file, excel_svc.get_diff
    rel_list = excel_svc.list_files()
    custom = next(f for f in rel_list.files if f.filename == _XL)
    cd = custom.diff
    assert len(rel_list.files) >= 1 and custom.line_count > 0 and custom.hash_count > 0
    assert cd is not None and cd.change_kind == "modified" and cd.modified_records >= 1
    assert excel_svc.autocomplete_files("customitem") == [_XL]
    hit = _rel_beta_searcher.text.search(_search_req(_ex("新版蒙德诗歌"), ref_kinds=["excel"]))
    key_item = hit.hits[0].keys[0]
    ref = next(r for r in key_item.excel_refs if r.filename == _XL)
    assert ref.first_line > 1 and ref.match_count >= 1
    full = gf(_XL, around_line=ref.first_line)
    assert (full.is_windowed, full.start_line, full.highlight_line) == (False, 1, ref.first_line)
    assert " // " not in full.content and msgspec.json.decode(full.content)
    full_ann = next(a for a in full.annotations if a.line == ref.first_line)
    assert full_ann == qm.ExcelLineAnnotation(
        line=ref.first_line,
        text_key=key_item.text_key,
        doc_id=hit.hits[0].doc_id,
        text="新版蒙德诗歌",
    )
    win = gf(_XL, start_line=max(1, ref.first_line - 2), limit=5)
    assert win.is_windowed and win.start_line <= ref.first_line <= win.end_line
    assert win.end_line - win.start_line + 1 == 5 and " // " not in win.content
    assert all(win.start_line <= a.line <= win.end_line for a in win.annotations)
    assert any(a == full_ann for a in win.annotations)
    exp_w = gf(_XL, around_line=ref.first_line, limit=3)
    assert exp_w.is_windowed and exp_w.highlight_line == ref.first_line
    assert exp_w.end_line - exp_w.start_line + 1 == 3
    assert any(a == full_ann for a in exp_w.annotations)
    zero = gf(_XL, limit=0)
    assert (zero.is_windowed, zero.content, zero.annotations) == (True, "", [])
    assert (zero.total_lines, zero.hash_count) == (full.total_lines, full.hash_count)
    fx.assert_raises(ValueError, gf, _XL, limit=None)
    en_file = gf(_XL, locale="EN")
    assert en_file.secondary_locale is None and " // " not in en_file.content
    en_ann = next(a for a in en_file.annotations if a.line == ref.first_line)
    assert (en_ann.text_key, en_ann.text, en_ann.secondary_doc_id, en_ann.secondary_text) == (
        key_item.text_key,
        "New Mondstadt ballad",
        None,
        None,
    )
    assert en_ann.doc_id is not None
    sec_file = gf(_XL, locale="CHS", secondary_locale="EN")
    assert sec_file.secondary_locale == "EN"
    sec_ann = next(a for a in sec_file.annotations if a.line == ref.first_line)
    assert sec_ann == qm.ExcelLineAnnotation(
        line=ref.first_line,
        text_key=key_item.text_key,
        doc_id=hit.hits[0].doc_id,
        text="新版蒙德诗歌",
        secondary_doc_id=en_ann.doc_id,
        secondary_text="New Mondstadt ballad",
    )
    beta_file = gf(_XL, channel="BETA", locale="CHS", secondary_locale="EN")
    assert beta_file.channel == "BETA" and beta_file.secondary_locale == "EN"
    assert " // " not in beta_file.content
    assert msgspec.json.decode(beta_file.content)
    assert any(a.text is not None and a.secondary_text is not None for a in beta_file.annotations)
    fx.assert_raises(ValueError, gf, _XL, locale="CHS", secondary_locale="CHS")
    rel_cl, beta_cl = excel_svc.changelog(), excel_svc.changelog(channel="BETA")
    assert (rel_cl.from_version, rel_cl.to_version) == ("7.1", "7.2")
    assert rel_cl.summary.modified_files >= 1 and any(e.filename == _XL for e in rel_cl.entries)
    assert (beta_cl.from_version, beta_cl.to_version) == ("7.2", "7.2.51")
    bc = next(e for e in beta_cl.entries if e.filename == _XL)
    assert bc.added_records + bc.modified_records >= 1
    beta_diff = gd(_XL, channel="BETA")
    assert (beta_diff.counts.change_kind, beta_diff.from_version, beta_diff.to_version) == (
        "modified",
        "7.2",
        "7.2.51",
    )
    beta_mod = next(r for r in beta_diff.records if r.change_kind == "modified")
    beta_mf = next(f for f in beta_mod.fields if isinstance(f, qm.ModifiedExcelField))
    assert beta_mf.diff == compute_diff_blocks("新版蒙德诗歌", "测试版修订蒙德诗歌", locale="CHS")
    diff = gd(f"{_XL}.json")
    assert (diff.counts.change_kind, diff.from_version, diff.to_version, diff.secondary_locale) == (
        "modified",
        "7.1",
        "7.2",
        None,
    )
    assert diff.id_field == "id" and diff.field_summaries and len(diff.records) >= 1
    mod_rec = next(r for r in diff.records if r.change_kind == "modified")
    mf = next(f for f in mod_rec.fields if isinstance(f, qm.ModifiedExcelField))
    assert mod_rec.new_line is not None and not (hasattr(mf, "old_text") or hasattr(mf, "new_text"))
    assert mf.diff and isinstance(mf.diff[0], qm.DiffReplaceBlock) and mf.new_line == ref.first_line
    assert mf.secondary is None
    sec_diff = gd(_XL, locale="CHS", secondary_locale="EN")
    assert sec_diff.secondary_locale == "EN"
    sec_mod = next(r for r in sec_diff.records if r.change_kind == "modified")
    sec_mf = next(f for f in sec_mod.fields if isinstance(f, qm.ModifiedExcelField))
    assert isinstance(sec_mf.secondary, qm.ModifiedExcelFieldSecondary) and sec_mf.secondary.diff
    fx.assert_raises(ValueError, gd, _XL, locale="CHS", secondary_locale="CHS")
    mod_only = gd(_XL, change_kind="modified")
    assert mod_only.records and all(r.change_kind == "modified" for r in mod_only.records)
    raw_name, raw_bytes = excel_svc.get_raw_content(f"{_XL}.json")
    assert raw_name == _XL and raw_bytes.decode("utf-8") == full.content
    ann_name, ann_lines, ann_keys, ann_texts = excel_svc.get_file_annotations(
        f"{_XL}.json", locale="CHS"
    )
    assert ann_name == _XL
    assert ann_lines == [a.line for a in full.annotations]
    assert ann_keys == [a.text_key for a in full.annotations]
    assert ann_texts[key_item.text_key] == "新版蒙德诗歌"
    _, _, _, en_ann_texts = excel_svc.get_file_annotations(_XL, locale="EN")
    assert en_ann_texts[key_item.text_key] == "New Mondstadt ballad"
    for call in (
        lambda: gf("NoSuchExcelConfigData"),
        lambda: gd("NoSuchExcelConfigData"),
        lambda: excel_svc.get_raw_content("NoSuchExcelConfigData"),
        lambda: excel_svc.get_file_annotations("NoSuchExcelConfigData"),
    ):
        fx.assert_raises(KeyError, call)


def test_excel_get_file_auto_windows_large_tables_and_validates_bounds(
    _large_excel: _LargeExcelFixture,
) -> None:
    s, total, hl = _large_excel
    gf = s.excel.get_file
    for call in (
        lambda: gf(_LG, limit=-1),
        lambda: gf(_LG, limit=501),
        lambda: gf(_LG, limit=None),
        lambda: gf(_LG, around_line=0),
        lambda: gf(_LG, start_line=0),
    ):
        fx.assert_raises(ValueError, call)
    zero = gf(_LG, limit=0)
    assert (zero.is_windowed, zero.content, zero.annotations, zero.total_lines) == (
        True,
        "",
        [],
        total,
    )
    auto = gf(_LG)
    assert _excel_window(auto) == (True, 1, 500) and auto.total_lines == total
    assert " // " not in auto.content
    assert len(auto.annotations) == 2
    assert auto.annotations[0].line == hl and auto.annotations[1].line > hl
    assert all(
        a.text_key == "1001" and a.text == "仅中文文本" and a.doc_id is not None
        for a in auto.annotations
    )
    chs_ann = auto.annotations[0]
    assert chs_ann.secondary_doc_id is None and chs_ann.secondary_text is None
    chs_sec = gf(_LG, locale="CHS", secondary_locale="EN")
    assert chs_sec.secondary_locale == "EN"
    assert chs_sec.annotations[0] == qm.ExcelLineAnnotation(
        line=hl,
        text_key="1001",
        doc_id=chs_ann.doc_id,
        text="仅中文文本",
        secondary_doc_id=None,
        secondary_text=None,
    )
    en = gf(_LG, locale="EN")
    assert en.is_windowed and " // " not in en.content
    en_ann = next(a for a in en.annotations if a.line == hl)
    assert (en_ann.text_key, en_ann.doc_id, en_ann.text) == (chs_ann.text_key, None, None)
    assert en_ann.secondary_doc_id is None and en_ann.secondary_text is None
    en_sec = gf(_LG, locale="EN", secondary_locale="CHS")
    assert en_sec.secondary_locale == "CHS"
    en_sec_ann = next(a for a in en_sec.annotations if a.line == hl)
    assert en_sec_ann == qm.ExcelLineAnnotation(
        line=hl,
        text_key=chs_ann.text_key,
        doc_id=None,
        text=None,
        secondary_doc_id=chs_ann.doc_id,
        secondary_text="仅中文文本",
    )
    ctr = gf(_LG, around_line=2500, limit=100)
    assert ctr.is_windowed and ctr.highlight_line == 2500
    assert ctr.end_line - ctr.start_line + 1 == 100 and ctr.start_line <= 2500 <= ctr.end_line
    clamped_start = gf(_LG, start_line=total - 5, around_line=total + 50, limit=10)
    assert (
        clamped_start.start_line,
        clamped_start.end_line,
        clamped_start.highlight_line,
    ) == (total - 5, total, total)
    out_of_win = gf(_LG, start_line=1, around_line=total + 50, limit=10)
    assert (out_of_win.start_line, out_of_win.end_line, out_of_win.highlight_line) == (1, 10, None)
    tail_clamp = gf(_LG, start_line=total + 50, around_line=total + 50, limit=5)
    assert (tail_clamp.start_line, tail_clamp.end_line, tail_clamp.highlight_line) == (
        total,
        total,
        total,
    )
    with BundleSearcher(s.bundle_dir, manifest_sha256=None, limits=QueryLimits.unbounded()) as u:
        assert _excel_window(u.excel.get_file(_LG, limit=None)) == (False, 1, total)
        assert _excel_window(u.excel.get_file(_LG, start_line=2500, limit=None)) == (
            True,
            2500,
            total,
        )


def test_excel_changelog_sorts_by_change_kind_and_filters_entries(
    _large_excel: _LargeExcelFixture,
) -> None:
    excel_svc = _large_excel[0].excel
    cl_all = excel_svc.changelog()
    assert cl_all.summary == qm.ExcelChangelogSummary(
        added_files=1,
        modified_files=2,
        added_records=2,
        modified_records=5,
        removed_records=3,
    )
    assert [(e.change_kind, e.filename) for e in cl_all.entries] == [
        ("modified", "AModifiedExcel"),
        ("modified", "ZModifiedExcel"),
        ("added", "ZAddedExcel"),
    ]
    cl_add = excel_svc.changelog(change_kind="added")
    assert cl_add.summary == cl_all.summary
    assert [e.filename for e in cl_add.entries] == ["ZAddedExcel"]
    assert [e.filename for e in excel_svc.changelog(change_kind="modified").entries] == [
        "AModifiedExcel",
        "ZModifiedExcel",
    ]
    fx.assert_raises(
        ValueError,
        excel_svc.changelog,
        change_kind=cast("qm.ChangeKind", "removed".lower()),
    )


def test_msgspec_wire_format_for_dialogue_changelog_and_excel_diff_fields() -> None:
    entry = qm.DialogueChangelogEntry(
        collection=qm.CollectionSummary(collection_id="anecdote:1", kind="anecdote"),
        is_bounded=True,
        is_new_collection=True,
        new_line_count=2,
        modified_line_count=1,
        added_speakers=[qm.SpeakerLineCount(name="Amber", line_count=2)],
        modified_speakers=[qm.SpeakerLineCount(name="Kaeya", line_count=1)],
    )
    dlg_wire = msgspec.json.encode(entry).decode("utf-8")
    assert '"collection_id":"anecdote:1"' in dlg_wire and '"added_speakers"' in dlg_wire
    assert '"modified_speakers"' in dlg_wire and '"scope_kind"' not in dlg_wire
    xl_fields: list[qm.ExcelDiffField] = [
        qm.AddedExcelField(
            field="a",
            text_key="1",
            text="new",
            secondary=qm.AddedExcelFieldSecondary(text="new en"),
        ),
        qm.RemovedExcelField(
            field="b",
            text_key="2",
            text="old",
            secondary=qm.RemovedExcelFieldSecondary(text="old en"),
        ),
        qm.ModifiedExcelField(
            field="c",
            old_text_key="3",
            new_text_key="4",
            diff=[],
            secondary=qm.ModifiedExcelFieldSecondary(diff=[]),
        ),
        qm.UnchangedExcelField(
            field="d",
            text_key="5",
            text="same",
            secondary=qm.UnchangedExcelFieldSecondary(text="same en"),
        ),
    ]
    xl_wire = msgspec.json.encode(xl_fields).decode("utf-8")
    for kind in ("added", "removed", "modified", "unchanged"):
        assert f'"kind":"{kind}"' in xl_wire
    assert (
        '"status"' not in xl_wire
        and '"old_hash"' not in xl_wire
        and '"old_text_key":"3"' in xl_wire
    )
    assert msgspec.json.decode(xl_wire, type=list[qm.ExcelDiffField]) == xl_fields


def test_excel_get_diff_hydrates_secondary_locale_branches(tmp_path: Path) -> None:
    en_diff_blocks: list[qm.DiffBlock] = [
        qm.DiffDeleteBlock(text="Old EN"),
        qm.DiffInsertBlock(text="New EN"),
    ]
    chs_blob = xl_loc.ExcelDiffBlob(
        id_field="id",
        field_summaries=[qm.ExcelFieldDiffSummary(field="name", added=2, modified=2, removed=1)],
        records=[
            qm.ExcelDiffRecord(
                change_kind="modified",
                record_id="1",
                new_line=2,
                fields=[
                    qm.ModifiedExcelField(
                        field="name",
                        old_text_key="101",
                        new_text_key="101",
                        diff=[qm.DiffDeleteBlock(text="旧名"), qm.DiffInsertBlock(text="新名")],
                        new_line=3,
                    ),
                    qm.UnchangedExcelField(field="desc", text_key="102", text="说明", new_line=4),
                ],
            ),
            qm.ExcelDiffRecord(
                change_kind="modified",
                record_id="2",
                new_line=8,
                fields=[
                    qm.ModifiedExcelField(
                        field="name",
                        old_text_key="201",
                        new_text_key="202",
                        diff=[qm.DiffDeleteBlock(text="旧换"), qm.DiffInsertBlock(text="新换")],
                        new_line=9,
                    ),
                    qm.UnchangedExcelField(
                        field="shared", text_key="301", text="共享", new_line=10
                    ),
                    qm.RemovedExcelField(field="cleared", text_key="501", text="删中保英"),
                ],
            ),
            qm.ExcelDiffRecord(
                change_kind="added",
                record_id="3",
                new_line=12,
                fields=[
                    qm.AddedExcelField(field="name", text_key="301", text="新增有英", new_line=13),
                    qm.AddedExcelField(field="note", text_key="302", text="仅中文", new_line=14),
                ],
            ),
            qm.ExcelDiffRecord(
                change_kind="removed",
                record_id="4",
                fields=[
                    qm.RemovedExcelField(field="name", text_key="401", text="删除有英"),
                    qm.RemovedExcelField(field="note", text_key="402", text="删除仅中"),
                ],
            ),
        ],
    )
    en_blob = xl_loc.ExcelDiffBlob(
        id_field="id",
        field_summaries=[qm.ExcelFieldDiffSummary(field="name", added=1, modified=1, removed=1)],
        records=[
            qm.ExcelDiffRecord(
                change_kind="modified",
                record_id="1",
                new_line=2,
                fields=[
                    qm.UnchangedExcelField(field="name", text_key="101", text="Same EN"),
                    qm.ModifiedExcelField(
                        field="desc",
                        old_text_key="102",
                        new_text_key="102",
                        diff=en_diff_blocks,
                    ),
                ],
            ),
            qm.ExcelDiffRecord(
                change_kind="added",
                record_id="3",
                new_line=12,
                fields=[qm.AddedExcelField(field="name", text_key="301", text="Added EN")],
            ),
            qm.ExcelDiffRecord(
                change_kind="removed",
                record_id="4",
                fields=[qm.RemovedExcelField(field="name", text_key="401", text="Removed EN")],
            ),
        ],
    )
    unaligned_chs = xl_loc.ExcelDiffBlob(
        id_field=None,
        field_summaries=[qm.ExcelFieldDiffSummary(field="name", added=1, removed=1)],
        records=[
            qm.ExcelDiffRecord(
                change_kind="added",
                fields=[qm.AddedExcelField(field="name", text_key="301", text="新增")],
            ),
            qm.ExcelDiffRecord(
                change_kind="removed",
                fields=[qm.RemovedExcelField(field="name", text_key="401", text="删除")],
            ),
        ],
    )
    unaligned_en = xl_loc.ExcelDiffBlob(
        id_field=None,
        field_summaries=[qm.ExcelFieldDiffSummary(field="name", added=1, removed=1)],
        records=[
            qm.ExcelDiffRecord(
                change_kind="added",
                fields=[qm.AddedExcelField(field="name", text_key="301", text="Added EN")],
            ),
            qm.ExcelDiffRecord(
                change_kind="removed",
                fields=[qm.RemovedExcelField(field="name", text_key="401", text="Removed EN")],
            ),
        ],
    )
    no_sec_chs = xl_loc.ExcelDiffBlob(
        id_field="id",
        field_summaries=[qm.ExcelFieldDiffSummary(field="note", added=1)],
        records=[
            qm.ExcelDiffRecord(
                change_kind="modified",
                record_id="1",
                new_line=2,
                fields=[
                    qm.UnchangedExcelField(field="name", text_key="202", text="甲", new_line=3),
                    qm.AddedExcelField(field="note", text_key="202", text="新", new_line=4),
                ],
            ),
        ],
    )
    dts = [
        _dt(1, "Same EN", loc="EN"),
        _dt(2, "Swap EN Unchanged", loc="EN"),
        _dt(3, "Added EN", loc="EN"),
        _dt(4, "Keep EN", loc="EN"),
    ]
    trs = [
        _tr(1, "101", loc="EN"),
        _tr(2, "202", loc="EN"),
        _tr(3, "301", loc="EN"),
        _tr(4, "501", loc="EN"),
    ]
    cl = [
        bm.ChangelogEntryRow(
            channel="REL",
            locale="EN",
            text_source="TextMap",
            text_key="202",
            change_kind="modified",
            old_doc_id=1,
            new_doc_id=2,
            diff_json=msgspec.json.encode(en_diff_blocks).decode("utf-8"),
        )
    ]
    ed = [
        bm.ExcelDiffRow(
            channel="REL",
            locale="CHS",
            filename="SecondaryBranchExcel",
            change_kind="modified",
            added_records=1,
            removed_records=1,
            modified_records=2,
            diff_zstd=xl_loc.encode_excel_diff_blob(chs_blob),
        ),
        bm.ExcelDiffRow(
            channel="REL",
            locale="EN",
            filename="SecondaryBranchExcel",
            change_kind="modified",
            added_records=1,
            removed_records=1,
            modified_records=1,
            diff_zstd=xl_loc.encode_excel_diff_blob(en_blob),
        ),
        bm.ExcelDiffRow(
            channel="REL",
            locale="CHS",
            filename="NoSecBlobExcel",
            change_kind="modified",
            added_records=0,
            removed_records=0,
            modified_records=1,
            diff_zstd=xl_loc.encode_excel_diff_blob(no_sec_chs),
        ),
        bm.ExcelDiffRow(
            channel="REL",
            locale="CHS",
            filename="UnalignedSecondaryExcel",
            change_kind="modified",
            added_records=1,
            removed_records=1,
            modified_records=0,
            diff_zstd=xl_loc.encode_excel_diff_blob(unaligned_chs),
        ),
        bm.ExcelDiffRow(
            channel="REL",
            locale="EN",
            filename="UnalignedSecondaryExcel",
            change_kind="modified",
            added_records=1,
            removed_records=1,
            modified_records=0,
            diff_zstd=xl_loc.encode_excel_diff_blob(unaligned_en),
        ),
    ]
    bundle_dir = tmp_path / "sec_diff_bundle"
    _quick_bundle(bundle_dir, ("7.1", "7.2"), dts, trs, cl=cl, ed=ed)
    with BundleSearcher(bundle_dir, manifest_sha256=None) as s:
        res = s.excel.get_diff("SecondaryBranchExcel", locale="CHS", secondary_locale="EN")
        assert res.secondary_locale == "EN"
        rec_by_id = {r.record_id: {f.field: f for f in r.fields} for r in res.records}
        assert rec_by_id["1"]["name"].secondary == qm.UnchangedExcelFieldSecondary(text="Same EN")
        assert rec_by_id["1"]["desc"].secondary == qm.ModifiedExcelFieldSecondary(
            diff=en_diff_blocks
        )
        assert rec_by_id["2"]["name"].secondary == qm.UnchangedExcelFieldSecondary(
            text="Swap EN Unchanged"
        )
        assert rec_by_id["2"]["shared"].secondary == qm.UnchangedExcelFieldSecondary(
            text="Added EN"
        )
        assert rec_by_id["2"]["cleared"].secondary == qm.UnchangedExcelFieldSecondary(
            text="Keep EN"
        )
        assert rec_by_id["3"]["name"].secondary == qm.AddedExcelFieldSecondary(text="Added EN")
        assert rec_by_id["3"]["note"].secondary is None
        assert rec_by_id["4"]["name"].secondary == qm.RemovedExcelFieldSecondary(text="Removed EN")
        assert rec_by_id["4"]["note"].secondary is None

        removed_only = s.excel.get_diff(
            "SecondaryBranchExcel", locale="CHS", change_kind="removed", secondary_locale="EN"
        )
        assert [(r.record_id, r.change_kind) for r in removed_only.records] == [("4", "removed")]
        assert removed_only.records[0].fields[0].secondary == qm.RemovedExcelFieldSecondary(
            text="Removed EN"
        )

        no_sec = s.excel.get_diff("NoSecBlobExcel", locale="CHS", secondary_locale="EN")
        assert [f.secondary for f in no_sec.records[0].fields] == [
            qm.UnchangedExcelFieldSecondary(text="Swap EN Unchanged"),
            qm.UnchangedExcelFieldSecondary(text="Swap EN Unchanged"),
        ]
        empty_filtered = s.excel.get_diff(
            "NoSecBlobExcel", locale="CHS", change_kind="removed", secondary_locale="EN"
        )
        assert empty_filtered.records == []

        unaligned = s.excel.get_diff("UnalignedSecondaryExcel", locale="CHS", secondary_locale="EN")
        assert unaligned.records[0].fields[0].secondary == qm.AddedExcelFieldSecondary(
            text="Added EN"
        )
        assert unaligned.records[1].fields[0].secondary == qm.RemovedExcelFieldSecondary(
            text="Removed EN"
        )


@pytest.mark.parametrize(
    "base_req",
    [
        pytest.param(
            _search_req(first_seen_kind="pair", first_seen_min="7.2", ref_kinds=["excel"]),
            id="pair_browse",
        ),
        pytest.param(
            _search_req(
                _ex("护盾测试"), first_seen_kind="pair", first_seen_min="7.2", ref_kinds=["excel"]
            ),
            id="pair_text",
        ),
        pytest.param(_search_req(changelog="added", ref_kinds=["excel"]), id="changelog_browse"),
        pytest.param(
            _search_req(_ex("护盾测试"), changelog="added", ref_kinds=["excel"]),
            id="changelog_text",
        ),
    ],
)
def test_compound_search_exact_totals_and_pagination_invariants(
    _compound_exact: BundleSearcher, base_req: SearchRequest
) -> None:
    _assert_compound_pages(_compound_exact, base_req, dict.fromkeys(range(1, 31), 1), 100, 10)


@pytest.mark.parametrize(
    "base_req",
    [
        pytest.param(
            _search_req(first_seen_kind="pair", first_seen_min="7.2", ref_kinds=["excel"]),
            id="pair_browse",
        ),
        pytest.param(
            _search_req(
                _ex("多键真匹配"), first_seen_kind="pair", first_seen_min="7.2", ref_kinds=["excel"]
            ),
            id="pair_text",
        ),
        pytest.param(
            _search_req(changelog="added", ref_kinds=["excel"]), id="changelog_added_browse"
        ),
        pytest.param(
            _search_req(_ex("多键真匹配"), changelog="added", ref_kinds=["excel"]),
            id="changelog_added_text",
        ),
        pytest.param(_search_req(changelog="all", ref_kinds=["excel"]), id="changelog_all_browse"),
    ],
)
def test_compound_search_exact_key_counts_across_paths(
    _multi_key: BundleSearcher, base_req: SearchRequest
) -> None:
    expected = {1: 3, 2: 2, 3: 1}
    _assert_compound_pages(_multi_key, base_req, expected, 10, 1, 1)
    for did, exp_k in expected.items():
        dk = _multi_key.text.doc_keys(
            qm.DocKeysRequest(
                doc_id=did,
                first_seen_kind=base_req.first_seen_kind,
                first_seen_min=base_req.first_seen_min,
                ref_kinds=base_req.ref_kinds,
                changelog=base_req.changelog,
            )
        )
        assert dk.total == exp_k


def test_symmetric_five_tier_ruby_over_main_ladder_chs_and_en(_slices: _SliceBank) -> None:
    sv = _slices["sym_ladder"]
    cases: tuple[tuple[Locale, str, tuple[str, str], str, int, tuple[int, int, int]], ...] = (
        ("CHS", "愿望 就是", ("愿望", "就是"), "星", 0, (13, 12, 14)),
        ("EN", "glide shine", ("glide", "shine"), "z", 100, (112, 113, 114)),
    )
    for loc, phrase, (t1, t2), single, base, (c1, c2, c3) in cases:
        fz = sv.scores(_fz(phrase), loc)
        for i in range(base + 1, base + 10):
            assert fz[i] > fz[i + 1], f"{loc} tier {i} ({fz[i]}) <= {i + 1} ({fz[i + 1]})"
        assert 11_550.0 <= fz[base + 11] < 12_000.0
        ex = sv.scores(_ex(phrase), loc)
        assert set(ex) == {*range(base + 1, base + 7), base + 11}
        assert all(ex[i] > ex[i + 1] for i in range(base + 1, base + 6))
        assert set(sv.ids(_ex(_and(t1, t2)), loc)) == {*range(base + 1, base + 9), base + 11}
        ch = sv.scores(_ex(single), loc)
        assert ch[c1] > ch[c2] > ch[c3]


def test_exact_hash_punctuation_strict_repeated_word_and_high_u64(_slices: _SliceBank) -> None:
    sv = _slices["exact_hash"]
    bare = sv.scores(_ex("派蒙"))
    assert set(bare) == {1, 2, 3, 4, 5} and all(bare[1] > bare[k] for k in (2, 3, 4, 5))
    punct = sv.scores(_ex("派蒙！"))
    assert set(punct) == {2, 3} and punct[2] > punct[3] and sv.ids(_ex("「派蒙」")) == [5]
    cap, hi = sv.scores(_ex(_EXACT_256)), sv.scores(_ex(_EXACT_PROBE), "EN")
    assert cap[6] > cap[7] and hi[101] > hi[102] > hi[103]


def test_zero_scored_filters_preserve_exact_relevance_scores(
    _rel_beta_searcher: BundleSearcher,
) -> None:
    q = _ex("星海共鸣")
    base = _rel_beta_searcher.text.search(_search_req(q))
    assert base.total == 1
    score = base.hits[0].score
    for req in (
        SearchRequest(query=q, locale="CHS", text_sources=["TextMap"]),
        _search_req(q, ref_kinds=["dialogue"]),
        _search_req(q, ref_kinds=["excel"]),
        _search_req(q, speaker_name="安柏"),
        _search_req(q, talk_role_id=str(fx.NPC_AMBER)),
        _search_req(q, first_seen_kind="value", first_seen_min="0.9", first_seen_max="7.2"),
        _search_req(q, first_seen_kind="pair", first_seen_min="0.9", first_seen_max="7.2"),
        _search_req(q, excel_filename=_XL),
    ):
        res = _rel_beta_searcher.text.search(req)
        assert res.total == 1 and res.hits[0].score == score


def test_f32_tie_break_precision_and_no_long_fuzzy_overflow(tmp_path: Path) -> None:
    long_base = "".join(chr(0x4E00 + (i % 200)) for i in range(qm.MAX_SEARCH_QUERY_CHARS))
    long_mis = long_base[:-1] + "吗"
    chs: list[_DocSpec] = [
        ("无关长句", [long_base]),
        f"前缀{long_base}后缀",
        ("无关长注音", [long_mis]),
        long_mis,
        *("甲乙丙丁戊己庚辛" * 32 for _ in range(60)),
    ]
    en = [
        "the cat",
        "the cat sat on mat",
        "the cat sat on a very long soft woven mat near fireplace",
        (
            "the cat sat on a very long soft woven mat near one bright warm fireplace "
            "in mondstadt today"
        ),
    ]
    with _tb(tmp_path, chs, en) as s:
        en_the = s.text.search(_search_req(_fz("the"), "EN"))
        sc = [h.score for h in en_the.hits]
        assert [h.doc_id for h in en_the.hits] == [101, 102, 103, 104]
        assert len(set(sc)) == 4 and sc[0] > sc[1] > sc[2] > sc[3]
        lg = {h.doc_id: h.score for h in s.text.search(_search_req(_fz(long_base), limit=10)).hits}
        assert (
            lg[1] > lg[2] > lg[3] > lg[4] and lg[2] >= 1_000.0 and lg[3] < 500.0 and lg[4] < 200.0
        )


def test_punctuation_only_query_tokens_in_exact_and_fuzzy(_slices: _SliceBank) -> None:
    sv = _slices["punct_only"]
    assert sv.ids(_ex("派蒙 ！")) == [1] and sv.ids(_ex("alpha - beta"), "EN") == [101]
    fc = sv.scores(_fz("派蒙 ！", "and"))
    assert set(fc) == {1, 2, 3} and fc[1] > 10_000.0
    assert 6_000.0 <= fc[2] < 8_000.0 and 1_000.0 <= fc[3] < 2_000.0
    assert sv.ids(_fz('派蒙 "！"', "and")) == [1] and sv.search(_fz("！！！")).total == 0
    fe = sv.scores(_fz("alpha - beta", "and"), "EN")
    assert set(fe) == {101, 102, 103} and fe[101] > 10_000.0
    assert 6_000.0 <= fe[102] < 8_000.0 and 1_000.0 <= fe[103] < 1_200.0
    br = sv.scores(_fz("「风」"))
    assert 800.0 <= br[4] < 1_000.0 and 5 not in br
    cp, ep = sv.scores(_fz("派蒙！")), sv.scores(_fz("Paimon!"), "EN")
    assert 800.0 <= cp[2] < 1_000.0 and 800.0 <= cp[3] < 1_000.0
    assert ep[105] > 10_000.0 and 800.0 <= ep[104] < 1_000.0


def test_chs_fuzzy_subtiers_rank_slop_and_bigram_above_unigram_overlap(tmp_path: Path) -> None:
    chs: list[_DocSpec] = [
        ("无关甲", ["法厄同的遗产"]),
        "法厄同们全跳舞",
        ("无关乙", ["法尔伽"]),
        "法杖与书卷",
        ("无关丙", ["风神本尊降临"]),
        "即便是风神本尊降临",
        ("无关丁", ["风神之诗"]),
        "风神之诗",
        ("无关戊", ["而且还很棒"]),
        "而且还很自然地加入聊天了！",
        ("无关己", ["很节俭"]),
        "非常节俭的人",
        "而你很不错",
        ("无关庚", ["溯火而归的龙裔"]),
        "而今安在",
        ("无关多词甲", ["星辰", "大海", "风神"]),
        "星辰与大海还有风神本尊降临",
        "Yaya ika! Mani ye!",
        "（test）7.0影域列车ending",
        "坎瑞亚与温迪",
        ("无关辛", ["雷电将军"]),
        "本店将推出雷电将军周边",
        "将军…将军…那个…",
        "哈哈哈电将军",
        "哈哈哈",
        "雷…将军",
        "风…神降临",
        ("风……神", ["风神"]),
        "啊哈啊哈啊",
        "甲乙丙丁戊己庚辛",
        "甲乙丙丁戊己庚辛壬",
        *(f"普通填充文本编号{i}" for i in range(60)),
    ]
    with _tb(tmp_path, chs) as s:
        sc = _scores(s, _fz("法厄通"))
        assert sc[1] > sc[2] > sc[3] > sc[4]
        assert 50.0 <= sc[2] < sc[1] < 200.0
        assert sc[4] < sc[3] < 50.0
        strong = _scores(s, _fz("风神降临"))
        assert strong[5] > strong[6] > strong[7] > strong[8]
        assert 380.0 <= strong[5] < 450.0 and 350.0 <= strong[6] < 380.0
        assert 50.0 <= strong[8] < strong[7] < 200.0
        h1_hits = {h.doc_id: h for h in s.text.search(_search_req(_fz("雷店将军"), limit=20)).hits}
        assert h1_hits[21].score > h1_hits[22].score > h1_hits[23].score
        assert 230.0 <= h1_hits[21].score < 300.0 and 200.0 <= h1_hits[22].score < 230.0
        assert 50.0 <= h1_hits[23].score < 150.0
        assert _slice_spans(h1_hits[22].text, h1_hits[22].text_highlights) == ["雷", "将军"]
        b_start = {h.doc_id: h for h in s.text.search(_search_req(_fz("纳电将军"), limit=20)).hits}
        b_end = {h.doc_id: h for h in s.text.search(_search_req(_fz("雷电将君"), limit=20)).hits}
        assert 200.0 <= b_start[22].score < 230.0 and 200.0 <= b_end[22].score < 230.0
        assert _slice_spans(b_start[22].text, b_start[22].text_highlights) == ["电将军"]
        assert _slice_spans(b_end[22].text, b_end[22].text_highlights) == ["雷电将"]
        ov_hits = {
            h.doc_id: h for h in s.text.search(_search_req(_fz("哈哈店将军"), limit=20)).hits
        }
        assert 200.0 <= ov_hits[24].score < 230.0
        assert _slice_spans(ov_hits[24].text, ov_hits[24].text_highlights) == ["哈哈", "将军"]
        assert _scores(s, _fz("哈哈哈风"))[25] < 150.0
        el_h1 = {h.doc_id: h for h in s.text.search(_search_req(_fz("雷电将军"), limit=20)).hits}
        assert 200.0 <= el_h1[26].score < 230.0
        assert _slice_spans(el_h1[26].text, el_h1[26].text_highlights) == ["雷", "将军"]
        el_sl = {h.doc_id: h for h in s.text.search(_search_req(_fz("风神降临"), limit=20)).hits}
        assert 350.0 <= el_sl[27].score < 380.0
        assert _slice_spans(el_sl[27].text, el_sl[27].text_highlights) == ["风", "神降临"]
        el_rb = {h.doc_id: h for h in s.text.search(_search_req(_fz("风神"), limit=20)).hits}
        assert _slice_spans(el_rb[28].text, el_rb[28].text_highlights) == ["风", "神"]
        bo_hits = {h.doc_id: h for h in s.text.search(_search_req(_fz("风啊哈啊"), limit=20)).hits}
        assert _slice_spans(bo_hits[29].text, bo_hits[29].text_highlights) == ["啊哈啊哈啊"]
        len8 = {
            h.doc_id: h for h in s.text.search(_search_req(_fz("甲乙丙癸戊己庚辛"), limit=20)).hits
        }
        len9 = {
            h.doc_id: h
            for h in s.text.search(_search_req(_fz("甲乙丙癸戊己庚辛壬"), limit=20)).hits
        }
        assert 200.0 <= len8[30].score < 230.0
        assert _slice_spans(len8[30].text, len8[30].text_highlights) == ["甲乙丙", "戊己庚辛"]
        assert 50.0 <= len9[31].score < 200.0
        partial = _scores(s, _fz("而且还很节俭。"))
        assert (
            partial[9]
            > partial[10]
            > partial[11]
            > partial[12]
            > partial[13]
            > partial[14]
            > partial[15]
        )
        assert partial[12] >= 50.0 and partial[13] < 50.0 and partial[14] < 50.0
        multi = _scores(s, _fz("星辰 大海 风神降临"))
        assert multi[17] > multi[16]
        assert _scores(s, _fz("kanruiya")) == {}
        assert _scores(s, _fz("wendi")) == {}
        assert _scores(s, _fz("ending"))[19] >= 1_000.0


def test_en_fuzzy_subtiers_and_punctuated_word_matching(tmp_path: Path) -> None:
    en: list[_DocSpec] = [
        ("unrelated stem", ["glide"]),
        "glide across the sky",
        ("unrelated typo", ["glade"]),
        "glade across the sky",
        "gli lid idi din ing tokens",
        ("unrelated single", ["Dragonborn Who Braved the Flame"]),
        "Dragonspine",
        "Sky-ripping Dragon Spine",
        "Schemes Beneath the Dragon's Spine",
        "Archon's Rival",
        ("unrelated archon", ["Archon"]),
        "Archon wrath",
        "The Archon met Traveler's friend yesterday",
        ("unrelated lore", ["Khaenri'ah"]),
        "Khaenri'ah falls",
        "Khaenri'an relic",
        "Wooden shields",
        "Walked away slowly",
        "Hidden treasures nearby",
        "Mastery Talisman: Frugality",
        "Mondstadt",
        "A very long chronicle discussing old tales of Mondstadt in great detail today",
        "dragon door gold",
        "Text Mapping ID",
        ("Yes, Chosen of Dragons. I would hear your answer.", ["Dragonborn Who Braved the Flame"]),
        *(f"filler sentence number {i}" for i in range(60)),
    ]
    with _tb(tmp_path, [], en) as s:
        sc = _scores(s, _fz("gliding"), "EN")
        assert sc[101] > sc[102] > sc[103] > sc[104] and 105 not in sc
        assert 530.0 <= sc[101] < 600.0 and 500.0 <= sc[102] < 530.0
        assert 380.0 <= sc[103] < 450.0 and 350.0 <= sc[104] < 380.0
        ds = _scores(s, _fz("dragon-spine"), "EN")
        assert ds[107] > ds[108] and ds[107] > ds[109] and 800.0 <= ds[107] < 1_000.0
        assert 106 not in ds
        typo_ds = s.text.search(_search_req(_fz("drgon-spine"), "EN", limit=10))
        typo_by_id = {h.doc_id: h for h in typo_ds.hits}
        assert {108, 109} <= set(typo_by_id) and 106 not in typo_by_id
        assert _slice_spans(typo_by_id[108].text, typo_by_id[108].text_highlights) == [
            "Dragon",
            "Spine",
        ]
        for possessive in ("Archon's", "Archon\u2019s"):
            pos = _scores(s, _fz(possessive), "EN")
            assert pos[110] > 7_000.0 and pos[110] > pos[111] > pos[112] > pos[113]
            assert 530.0 <= pos[111] < 600.0 and 500.0 <= pos[112] < 530.0
        und = _scores(s, _fz("dragon's_spine"), "EN")
        assert {108, 109} <= set(und)
        lore = _scores(s, _fz("Khaenr'ah"), "EN")
        assert 114 in lore and 115 in lore and 116 not in lore and lore[114] > lore[115]
        hl_lore = {
            h.doc_id: h for h in s.text.search(_search_req(_fz("Khaeri'ah"), "EN", limit=10)).hits
        }
        assert _slice_spans(hl_lore[115].text, hl_lore[115].text_highlights) == ["Khaenri", "ah"]
        assert 107 in _scores(s, _fz("dragonspne"), "EN")
        assert 112 in _scores(s, _fz("archns"), "EN")
        assert 117 in _scores(s, _fz("sheilds"), "EN")
        assert 118 in _scores(s, _fz("wakled"), "EN")
        assert 119 in _scores(s, _fz("treasres"), "EN")
        assert 120 in _scores(s, _fz("frugelity"), "EN")
        mst = _scores(s, _fz("Mondstat"), "EN")
        assert mst[121] > mst[122] and 350.0 <= mst[122] < 380.0
        assert 123 not in _scores(s, _fz("doing"), "EN")
        assert 123 not in _scores(s, _fz("being"), "EN")
        tm = {h.doc_id: h for h in s.text.search(_search_req(_fz("text_map"), "EN", limit=5)).hits}
        assert _slice_spans(tm[124].text, tm[124].text_highlights) == ["Text", "Mapping"]
        rb = {
            h.doc_id: h
            for h in s.text.search(
                _search_req(_fz("Dragonborn Who Braved the Flame"), "EN", limit=5)
            ).hits
        }
        assert rb[125].text_highlights == [] and len(rb[125].ruby_highlights) == 1


def test_chs_edge_cases_long_f32_or_and_changelog_fuzzy(tmp_path: Path) -> None:
    tail = "".join(chr(0x4E10 + i) for i in range(99))
    long_q = f"普通{tail}"
    chs: list[_DocSpec] = [
        "星光闪烁",
        "行走在路上",
        "把书给我",
        "哈",
        "我已等待你许久，「受龙所选者」。",
        "受龙所选者，啊，受龙所选者啊…",
        "PhatomSamurai",
        "(test)查看alpha长钉",
        "3.5蕈兽2期TASK",
        "风神降临在监牢",
        "即便是风神本尊降临",
        "风之神之降临",
        ("我已等待你许久，「受龙所选者」。", ["溯火而归的龙裔"]),
        "普通",
        f"普通{'杂' * 40}",
        f"普通{'杂' * 160}",
        ("无关或甲", ["星辰"]),
        "星辰闪烁",
        "星辰与大海",
        *(f"填充句子编号{i}" for i in range(60)),
    ]
    with _tb(tmp_path, chs) as s:
        star = _scores(s, _fz("星星"))
        assert star[1] < 50.0 and 2 not in star
        assert 3 not in _scores(s, _fz("爸爸"))
        ha = _scores(s, _fz("哈哈哈"))
        assert ha[4] < 50.0
        br = _scores(s, _fz("「受龙所选者」"))
        assert br[5] > br[6] and br[5] >= 1_000.0 and 800.0 <= br[6] < 1_000.0
        assert _scores(s, _fz("HP")) == {}
        assert 9 not in _scores(s, _fz("ATK"))
        q_mix = _scores(s, _fz('"风神" 降临'))
        assert q_mix[10] > q_mix[11] and q_mix[10] >= 3_500.0
        sl2 = {h.doc_id: h for h in s.text.search(_search_req(_fz("风神降临"), limit=20)).hits}
        assert _slice_spans(sl2[12].text, sl2[12].text_highlights) == ["风", "神", "降临"]
        rb_h = {h.doc_id: h for h in s.text.search(_search_req(_fz("龙裔"), limit=10)).hits}
        assert rb_h[13].text_highlights == []
        assert len(rb_h[13].ruby_highlights) == 1
        assert _slice_spans(rb_h[13].rubies[0].text, rb_h[13].ruby_highlights[0].spans) == ["龙裔"]
        lg = _scores(s, _fz(long_q))
        assert lg[14] > lg[15] > lg[16]
        or_sc = _scores(s, _fz("星辰 大海", "or"))
        assert or_sc[19] > or_sc[17] > or_sc[18]
    cl_rows = (
        (1, "旧的法厄同记录", "k1", _V71, "7.1", False),
        (2, "新的无关文本", "k1", _V72, "7.2", True),
        (3, "旧的法杖与书卷", "k2", _V71, "7.1", False),
        (4, "新的法杖与书卷", "k2", _V72, "7.2", True),
    )
    out = _quick_bundle(
        tmp_path / "cl_fuzzy",
        ("7.1", "7.2"),
        [_dt(d, txt, "CHS", ver=v, rel=r) for d, txt, _, v, _, r in cl_rows],
        [_tr(d, k, "CHS", ver=v, spans=sp, rel=r) for d, _, k, v, sp, r in cl_rows],
        cl=[_cl("k1", 2, 1, loc="CHS"), _cl("k2", 4, 3, loc="CHS")],
    )
    with BundleSearcher(out, manifest_sha256=None) as s:
        mod = s.text.search(_search_req(_fz("法厄通"), changelog="modified"))
        assert [h.doc_id for h in mod.hits] == [2, 4]
        assert 50.0 <= mod.hits[0].score < 200.0 and mod.hits[1].score < 50.0


def test_text_query_msgspec_wire_roundtrip_and_strict_tags() -> None:
    enc, dec = msgspec.json.encode, msgspec.json.decode
    browse = SearchRequest(locale="CHS")
    assert dec(enc(browse), type=SearchRequest) == browse
    fuzzy = SearchRequest(query=_fz("Archon War", "or"), locale="EN")
    fw = enc(fuzzy).decode("utf-8")
    assert '"mode":"fuzzy"' in fw and dec(fw, type=SearchRequest) == fuzzy
    nested = _ex(_and(_or("HP", "ATK"), "100%", excl=["hp"]), cs=True)
    ex_req = SearchRequest(query=nested, locale="EN")
    ew = enc(ex_req).decode("utf-8")
    for tag in ('"mode":"exact"', '"op":"and"', '"op":"or"', '"op":"term"'):
        assert tag in ew
    assert dec(ew, type=SearchRequest) == ex_req
    resp = qm.SearchResponse(
        query=nested,
        locale="EN",
        channel="REL",
        include_history=False,
        changelog=None,
        sort="relevance",
        limit=20,
        offset=0,
        key_limit=5,
        total=0,
        hits=[],
    )
    assert dec(enc(resp), type=qm.SearchResponse) == resp
    for payload, tp in (
        (b'{"locale":"CHS","mode":"exact"}', SearchRequest),
        (b'{"locale":"CHS","operator":"and"}', SearchRequest),
        (b'{"locale":"CHS","key_offset":0}', SearchRequest),
        (b'{"mode":"fuzzy","text":"hi","extra":1}', qm.TextQuery),
        (b'{"mode":"exact","expr":{"op":"term","text":"hi"},"extra":1}', qm.TextQuery),
        (b'{"op":"term","text":"hi","extra":1}', qm.ExactExpr),
        (b'{"op":"and","clauses":[],"extra":1}', qm.ExactExpr),
        (b'{"op":"or","clauses":[],"extra":1}', qm.ExactExpr),
    ):
        with pytest.raises(msgspec.ValidationError):
            dec(payload, type=tp)


def test_exact_query_punctuation_symbols_spaces_and_escape_free(_slices: _SliceBank) -> None:
    sv = _slices["exact_punct"]
    assert set(sv.ids(_ex("……"))) == {3, 4}
    for term, exp in (("派蒙！", [1]), ("「派蒙」", [3]), ("第一行\n第二行\t制表", [5])):
        assert sv.ids(_ex(term)) == exp
    for term in ("...", "Archon War", "100%"):
        assert sv.ids(_ex(term), "EN") == [101]
    for term in ("a*b", "foo+bar", "[tag]", "(paren)"):
        assert sv.ids(_ex(term), "EN") == [105]
    for term, exp in (("What?", [103]), (" the ", [107]), (" HP ", [110])):
        assert sv.ids(_ex(term), "EN") == exp


def test_exact_query_single_char_queries_and_single_char_docs(_slices: _SliceBank) -> None:
    sv = _slices["single_char"]
    w = sv.scores(_ex("风"))
    assert set(w) == {1, 2, 3, 4, 5, 6} and w[1] > w[2] > w[3] > w[4] > w[5] > w[6]
    br, qm_sc = sv.scores(_ex("「")), sv.scores(_ex("?"), "EN")
    assert set(br) == {7, 8, 9} and br[7] > br[8] > br[9]
    assert set(qm_sc) == {107, 108, 109} and qm_sc[107] > qm_sc[108] > qm_sc[109]
    assert set(sv.ids(_ex("a"), "EN")) == {101, 102, 103, 104, 105, 106, 108, 109}
    hi_a, lo_a = sv.scores(_ex("A", cs=True), "EN"), sv.scores(_ex("a", cs=True), "EN")
    assert set(hi_a) == {101, 102, 104} and hi_a[101] > hi_a[102] > hi_a[104]
    assert set(lo_a) == {103, 105, 106, 108, 109} and lo_a[103] > lo_a[105] > lo_a[106]


def test_exact_query_case_sensitivity_en_only_and_exclude(_slices: _SliceBank) -> None:
    sv = _slices["case_sens"]
    with pytest.raises(ValueError):
        sv.search(_ex("HP", cs=True))
    assert set(sv.ids(_ex("HP", cs=False), "EN")) == {101, 102, 103}
    for term, exp in (
        ("HP", [101]),
        ("The ", [104]),
        ("the ", [105]),
        ("Venti", [106]),
        ("venti", [107]),
    ):
        assert sv.ids(_ex(term, cs=True), "EN") == exp
    assert sv.ids(_ex(_and("breeze", excl=["Wind"]), cs=True), "EN") == [109]
    assert set(sv.ids(_ex(_or("Venti", "HP"), cs=True), "EN")) == {101, 106}
    assert sv.ids(_ex(_or("HP", "\x07"), cs=True), "EN") == [101]


def test_exact_query_boolean_ast_semantics_and_ranking(_slices: _SliceBank) -> None:
    sv = _slices["bool_ast"]
    q1 = _ex(_and(_or("alpha", "beta"), "gamma", excl=["delta"]))
    q2 = _ex(_or(_and("alpha", excl=["beta"]), _and("gamma", excl=["delta"])))
    q3 = _ex(_and("alpha", excl=[_and("beta", "gamma")]))
    assert set(sv.ids(q1, "EN")) == {1, 2, 6, 7}
    assert set(sv.ids(q2, "EN")) == {1, 2, 3, 6, 7, 8, 10}
    assert set(sv.ids(q3, "EN")) == {1, 3, 5, 6, 8, 9, 12}
    or_sc = sv.scores(_ex(_or("alpha", "beta")), "EN")
    assert or_sc[8] > or_sc[5]
    bal = sv.scores(_ex(_or("omega", _and("alpha", "beta"))), "EN")
    assert bal[12] > bal[13] > bal[16] > bal[14] > bal[15] > bal[17] > bal[18] and bal[13] > bal[5]


def test_exact_query_ast_validation_bounds_and_errors(_rel_beta_searcher: BundleSearcher) -> None:
    def _nest(depth: int, *, excl: bool = False) -> qm.ExactExpr:
        n: qm.ExactExpr = qm.ExactTerm(text="wind")
        for _ in range(depth - 1):
            n = qm.ExactAnd(clauses=[n])
        return _and("wind", excl=[n]) if excl else n

    t = _rel_beta_searcher.text
    at_32 = _ex(_and(*(f"t{i}" for i in range(28)), excl=[f"e{i}" for i in range(4)]))
    assert t.search(_search_req(at_32, "EN")).total == 0
    assert t.search(_search_req(_ex(_nest(qm.MAX_EXACT_DEPTH)), "EN")).total >= 1
    assert t.search(_search_req(_ex(_nest(qm.MAX_EXACT_DEPTH - 1, excl=True)), "EN")).total == 0
    too_long = "a" * (qm.MAX_SEARCH_QUERY_CHARS + 1)
    for bad in (
        qm.ExactAnd(clauses=[]),
        qm.ExactOr(clauses=[]),
        qm.ExactTerm(text=""),
        qm.ExactTerm(text="   \t\n"),
        _and("wind", excl=["  "]),
        qm.ExactTerm(text=too_long),
        _and("wind", excl=[too_long]),
        _and(*(f"t{i}" for i in range(qm.MAX_EXACT_TERMS + 1))),
        _and(*(f"t{i}" for i in range(qm.MAX_EXACT_TERMS - 2)), excl=[f"e{i}" for i in range(3)]),
        _nest(qm.MAX_EXACT_DEPTH + 1),
        _nest(qm.MAX_EXACT_DEPTH, excl=True),
        _nest(40),
    ):
        fx.assert_raises(ValueError, t.search, _search_req(_ex(bad), "EN"))


def test_exact_query_sorts_and_modified_changelog_with_exclude_and_cs(tmp_path: Path) -> None:
    rows = (
        (1, "Old HP shield", "k1", _V71, "7.1", False),
        (2, "New barrier", "k1", _V72, "7.2", True),
        (3, "Old hp draft", "k2", _V71, "7.1", False),
        (4, "New HP shield deprecated", "k2", _V72, "7.2", True),
        (5, "Alpha HP", "k3", _V71, "7.1-7.2", True),
        (6, "Zeta HP longer line", "k4", _V72, "7.2", True),
    )
    out = _quick_bundle(
        tmp_path / "exact_cl_sorts",
        ("7.1", "7.2"),
        [_dt(d, txt, "EN", ver=v, rel=r) for d, txt, _, v, _, r in rows],
        [_tr(d, k, "EN", ver=v, spans=sp, rel=r) for d, _, k, v, sp, r in rows],
        cl=[_cl("k1", 2, 1, loc="EN"), _cl("k2", 4, 3, loc="EN"), _cl("k4", 6, loc="EN")],
    )
    with BundleSearcher(out, manifest_sha256=None) as s:
        cs_hp = _ex("HP", cs=True)

        def _sids(sort: qm.SearchSort) -> list[int]:
            return [h.doc_id for h in s.text.search(_search_req(cs_hp, "EN", sort=sort)).hits]

        nw, od = _sids("newest"), _sids("oldest")
        assert len(nw) == 3 and nw[-1] == 5 and len(od) == 3 and od[0] == 5
        assert _sids("length_asc") == [5, 6, 4] and _sids("length_desc") == [4, 6, 5]
        assert _sids("alpha_asc") == [5, 4, 6] and _sids("alpha_desc") == [6, 4, 5]
        assert s.text.search(_search_req(cs_hp, "EN", limit=0)).total == 3
        paged = s.text.search(_search_req(cs_hp, "EN", sort="alpha_asc", limit=1, offset=1))
        assert paged.total == 3 and [h.doc_id for h in paged.hits] == [4]
        rel_paged = s.text.search(_search_req(cs_hp, "EN", sort="relevance", limit=1, offset=1))
        assert rel_paged.total == 3 and len(rel_paged.hits) == 1
        mod = s.text.search(
            _search_req(_ex(_and("HP", excl=["deprecated"]), cs=True), "EN", changelog="modified")
        )
        hit = mod.hits[0]
        assert mod.total == 1 and hit.doc_id == 2 and isinstance(hit.change, qm.ModifiedChange)
        assert hit.change.old_doc_id == 1 and hit.text_highlights == []
        assert _slice_spans("Old HP shield", hit.change.old_text_highlights) == ["HP"]
        mod_alpha = s.text.search(_search_req(cs_hp, "EN", changelog="modified", sort="alpha_asc"))
        assert [h.doc_id for h in mod_alpha.hits] == [2, 4]
        cl_all = s.text.search(_search_req(cs_hp, "EN", changelog="all"))
        assert cl_all.total == 3 and {h.doc_id for h in cl_all.hits} == {2, 4, 6}
        overfetch = s.text.search(
            _search_req(
                cs_hp,
                "EN",
                first_seen_kind="pair",
                first_seen_min="7.2",
                ref_kinds=["none"],
                limit=1,
                offset=1,
            )
        )
        assert overfetch.total == 2 and len(overfetch.hits) == 1
        assert (
            s.text.search(
                _search_req(
                    cs_hp,
                    "EN",
                    first_seen_kind="pair",
                    first_seen_min="7.2",
                    ref_kinds=["none"],
                    limit=0,
                )
            ).total
            == 2
        )


def test_cs_sigma_ruby_exact_boundaries_and_chs_partial_bigram_negatives(tmp_path: Path) -> None:
    chs_docs = (
        (1, "风", ""),
        (2, "风风", ""),
        (3, "法厄同", ""),
        (4, "法甲厄乙", ""),
        (5, "厄法同", ""),
    )
    en_docs = (
        (101, "a", ""),
        (102, "aa", ""),
        (103, "aba", ""),
        (104, "\u0391\u03a1\u0397\u03a3", ""),
        (105, "\u039f\u0394\u03a5\u03a3\u03a3\u0395\u03a5\u03a3", ""),
        (106, "A\u03a3B", ""),
        (
            107,
            "host text",
            encode_ruby_annotations([qm.RubyAnnotation(offset=0, text="Archon Badge")]),
        ),
        (
            108,
            "host text",
            encode_ruby_annotations([qm.RubyAnnotation(offset=0, text="archon badge")]),
        ),
        (
            109,
            "host text",
            encode_ruby_annotations([qm.RubyAnnotation(offset=0, text="Archon Badge Secret")]),
        ),
        (110, "A", ""),
        (111, "AA", ""),
        (112, "bAb", ""),
    )
    all_dt = [
        *(
            msgspec.structs.replace(_dt(d, t, "CHS", ver=_V72), ruby_json=rj)
            for d, t, rj in chs_docs
        ),
        *(msgspec.structs.replace(_dt(d, t, "EN", ver=_V72), ruby_json=rj) for d, t, rj in en_docs),
    ]
    all_tr = [
        *(_tr(d, f"c{d}", "CHS", ver=_V72, spans="7.2") for d, _, _ in chs_docs),
        *(_tr(d, f"e{d}", "EN", ver=_V72, spans="7.2") for d, _, _ in en_docs),
    ]
    out = _quick_bundle(tmp_path / "edge_boundaries", ("7.2",), all_dt, all_tr)
    with BundleSearcher(out, manifest_sha256=None) as s:
        chs_1 = {h.doc_id: h.score for h in s.text.search(_search_req(_ex("风"))).hits}
        assert chs_1[1] >= 10_000.0 and 6_000.0 <= chs_1[2] < 10_000.0
        en_1 = {h.doc_id: h.score for h in s.text.search(_search_req(_ex("a"), "EN")).hits}
        assert en_1[101] >= 10_000.0
        assert 6_000.0 <= en_1[102] < 10_000.0 and 6_000.0 <= en_1[103] < 10_000.0
        en_1_cs = {
            h.doc_id: h.score for h in s.text.search(_search_req(_ex("A", cs=True), "EN")).hits
        }
        assert en_1_cs[110] >= 10_000.0
        assert 6_000.0 <= en_1_cs[111] < 10_000.0 and 1_000.0 <= en_1_cs[112] < 6_000.0
        assert 101 not in en_1_cs and 102 not in en_1_cs and 103 not in en_1_cs
        chs_fz = {h.doc_id: h.score for h in s.text.search(_search_req(_fz("法厄通"))).hits}
        assert chs_fz[3] >= 50.0 and chs_fz[4] < 50.0 and chs_fz[5] < 50.0
        for term, expected in (
            ("\u03a3", {104, 105, 106}),
            ("\u039f\u0394\u03a5\u03a3", {105}),
            ("A\u03a3", {106}),
        ):
            hits = s.text.search(_search_req(_ex(term, cs=True), "EN")).hits
            assert {h.doc_id for h in hits} == expected
        ruby_cs = s.text.search(
            _search_req(_ex(_and("Archon", excl=["Secret"]), cs=True), "EN")
        ).hits
        assert [h.doc_id for h in ruby_cs] == [107]
        ruby_excl_ci_mismatch = s.text.search(
            _search_req(_ex(_and("Archon", excl=["secret"]), cs=True), "EN")
        ).hits
        assert {h.doc_id for h in ruby_excl_ci_mismatch} == {107, 109}


def test_fuzzy_query_quoted_literals_edge_cases_and_punctuated_terms(_slices: _SliceBank) -> None:
    sv = _slices["fuzzy_quoted"]
    assert set(sv.ids(_fz('"Archon War" Celestia'), "EN")) == {101, 104}
    assert set(sv.ids(_fz('"Archon War" Celesti'), "EN")) == {101, 104}
    assert sv.ids(_fz('"「派蒙」" 璃月')) == [1, 3] and sv.ids(_fz('"「派蒙」" 黎月')) == [3, 1]
    assert {101, 103, 104} <= set(sv.ids(_fz('"Archon War'), "EN"))
    for empty_q in ('""', '"   "', '"'):
        assert sv.search(_fz(empty_q), "EN").total == 0
    assert set(sv.ids(_fz('"" Celestia'), "EN")) == {101, 102, 104}
    assert sv.ids(_fz("don't"), "EN")[0] == 105
    h_typo = sv.hits_by_id(_fz('"Archon War" Celestai'), "EN")[101]
    assert _slice_spans(h_typo.text, h_typo.text_highlights) == ["Archon War", "Celestia"]
    h_stem = sv.hits_by_id(_fz('"Archon War" watching'), "EN")[101]
    assert _slice_spans(h_stem.text, h_stem.text_highlights) == ["Archon War", "watched"]
    assert 102 not in sv.hits_by_id(_fz('"Archon War"'), "EN")
    h_warring = sv.hits_by_id(_fz('"Archon War" Celestia', "or"), "EN")[102]
    assert _slice_spans(h_warring.text, h_warring.text_highlights) == ["Celestia"]


def test_exact_highlighting_case_sensitivity_exclude_rubies_and_unicode_shift(
    _slices: _SliceBank,
) -> None:
    sv = _slices["hl_exact_unicode"]
    h_cs = sv.hits_by_id(_ex(_and("HP", excl=[_and("Boost", "Missing")]), cs=True), "EN")[101]
    assert _slice_spans(h_cs.text, h_cs.text_highlights) == ["HP"]
    assert len(h_cs.ruby_highlights) == 1 and h_cs.ruby_highlights[0].ruby_index == 0
    assert _slice_spans(h_cs.rubies[0].text, h_cs.ruby_highlights[0].spans) == ["HP"]
    assert sv.search(_ex(_and("HP", excl=["Boost"])), "EN").total == 0
    h_ci = sv.hits_by_id(_ex(_and("HP", excl=["Missing"])), "EN")[101]
    assert _slice_spans(h_ci.text, h_ci.text_highlights) == ["HP", "hp"]
    assert [rh.ruby_index for rh in h_ci.ruby_highlights] == [0, 1]
    for query, doc_idx, exp in (
        (_ex("bar"), 102, ["bar"]),
        (_ex("\u0130"), 102, ["\u0130"]),
        (_ex("i\u0307"), 102, ["\u0130"]),
        (_ex("\u0130", cs=True), 103, ["\u0130"]),
        (_fz('"bar"'), 102, ["bar"]),
    ):
        hit = sv.hits_by_id(query, "EN")[doc_idx]
        assert _slice_spans(hit.text, hit.text_highlights) == exp


def test_exact_query_sentinel_control_chars_never_leak(_slices: _SliceBank) -> None:
    sv = _slices["sentinel"]
    for ch_str in (
        "\x01",
        "\x02",
        "\x03",
        "\x04派",
        "\x04P",
        "\x05",
        "\x06",
        "\x07",
        "P\x07",
        "\x1f",
    ):
        assert sv.search(_ex(ch_str)).total == 0
        assert sv.search(_ex(ch_str), "EN").total == 0
        assert sv.search(_ex(ch_str, cs=True), "EN").total == 0
    for ch_str in ("\x01", "\x04P", "\x07", "\x1f"):
        assert sv.ids(_ex(_and("Paimon", excl=[ch_str])), "EN") == [101]
        assert sv.ids(_ex(_and("Paimon", excl=[ch_str]), cs=True), "EN") == [101]
        assert sv.ids(_ex(_and("派蒙", excl=[ch_str]))) == [1]
    assert sv.search(_fz('"\x01"'), "EN").total == 0
    assert sv.search(_fz('Paimon "\x01"', "and"), "EN").total == 0


def test_exact_highlighting_dnf_matched_branches_and_cross_ruby(_slices: _SliceBank) -> None:
    sv, dnf_excl = _slices["hl_dnf"], _ex(_or(_and("A", excl=["B"]), "C"))
    excl_hits = sv.hits_by_id(dnf_excl, "EN")
    for doc_idx in (101, 104):
        hit = excl_hits[doc_idx]
        assert _slice_spans(hit.text, hit.text_highlights) == ["C"] and hit.ruby_highlights == []
    h_or = sv.hits_by_id(_ex(_or(_and("A", "B"), "C")), "EN")[102]
    assert _slice_spans(h_or.text, h_or.text_highlights) == ["C"] and h_or.ruby_highlights == []
    h_cross = sv.hits_by_id(_ex(_and("alpha", "beta")), "EN")[103]
    assert _slice_spans(h_cross.text, h_cross.text_highlights) == ["alpha"]
    assert len(h_cross.ruby_highlights) == 1 and h_cross.ruby_highlights[0].ruby_index == 0
    assert _slice_spans(h_cross.rubies[0].text, h_cross.ruby_highlights[0].spans) == ["beta"]


def test_fuzzy_highlight_ignores_unquoted_punctuation_only_tokens(_slices: _SliceBank) -> None:
    sv = _slices["fuzzy_hl"]
    r_en, r_chs = sv.search(_fz("hello !"), "EN"), sv.search(_fz("派蒙 ！"))
    assert len(r_en.hits) == 1 and _spans(r_en.hits[0].text_highlights) == [(0, 5)]
    assert r_en.hits[0].ruby_highlights == []
    assert len(r_chs.hits) == 1 and _spans(r_chs.hits[0].text_highlights) == [(0, 2)]
    r_quoted = sv.search(_fz('hello "!"'), "EN")
    assert len(r_quoted.hits) == 1 and _spans(r_quoted.hits[0].text_highlights) == [
        (0, 5),
        (11, 12),
    ]
    assert sv.search(_fz("!!!"), "EN").total == 0


@pytest.mark.parametrize(
    "req",
    [
        pytest.param(_search_req(limit=-1), id="negative_limit"),
        pytest.param(_search_req(offset=-1), id="negative_offset"),
        pytest.param(_search_req(key_limit=-1), id="negative_key_limit"),
    ],
)
def test_text_search_negative_pagination_guards(
    _rel_beta_searcher: BundleSearcher, req: SearchRequest
) -> None:
    fx.assert_raises(ValueError, _rel_beta_searcher.text.search, req)


@pytest.mark.parametrize(
    "req",
    [
        pytest.param(qm.DocKeysRequest(doc_id=1, limit=-1), id="negative_limit"),
        pytest.param(qm.DocKeysRequest(doc_id=1, offset=-1), id="negative_offset"),
        pytest.param(
            qm.DocKeysRequest(doc_id=1, change_kind="added"), id="change_kind_no_changelog"
        ),
        pytest.param(
            qm.DocKeysRequest(doc_id=1, changelog="added", change_kind="modified"),
            id="conflicting_change_kind",
        ),
        pytest.param(
            qm.DocKeysRequest(doc_id=1, changelog="added", old_doc_id=2), id="old_doc_id_on_added"
        ),
        pytest.param(
            qm.DocKeysRequest(doc_id=1, changelog="all", change_kind="added", old_doc_id=2),
            id="old_doc_id_with_added_kind",
        ),
    ],
)
def test_text_doc_keys_validation_guards(
    _rel_beta_searcher: BundleSearcher, req: qm.DocKeysRequest
) -> None:
    fx.assert_raises(ValueError, _rel_beta_searcher.text.doc_keys, req)


def test_search_query_length_cap(_rel_beta_searcher: BundleSearcher) -> None:
    t = _rel_beta_searcher.text
    for q, loc in (
        (_ex("风" * 256), "CHS"),
        (_ex("a" * 256), "EN"),
        (_fz("风" * 256), "CHS"),
        (_fz("a" * 256), "EN"),
    ):
        assert t.search(_search_req(q, loc)).total == 0
    for txt in ("", "   \t\n ", "风" * 257, "a" * 257):
        fx.assert_raises(ValueError, t.search, _search_req(_fz(txt)))
        fx.assert_raises(ValueError, t.search, _search_req(_ex(txt)))
    fx.assert_raises(ValueError, t.search, _search_req(_fz(" " * 257)))


@pytest.mark.parametrize("field_name", _LIMIT_FIELDS)
def test_query_limits_rejects_negative_fields(field_name: str) -> None:
    fx.assert_raises(ValueError, lambda: QueryLimits(**{field_name: -1}))


def test_query_limits_defaults_and_unbounded_preset(_rel_beta_searcher: BundleSearcher) -> None:
    assert qm.MAX_AUTOCOMPLETE_QUERY_CHARS == 128
    defaults = QueryLimits()
    exp_names = _ss(
        "max_search_limit|max_search_offset|max_search_key_limit|max_doc_keys_limit|"
        "max_doc_keys_offset|max_collection_limit|max_pool_radius|max_excel_limit|"
        "excel_full_threshold|max_autocomplete_limit"
    )
    assert msgspec.structs.asdict(defaults) == dict(
        zip(exp_names, (100, 50_000, 5, 100, 500, 50, 25, 500, 5_000, 20), strict=True)
    )
    unbounded = QueryLimits.unbounded()
    assert all(getattr(unbounded, f) is None for f in _LIMIT_FIELDS if f != "excel_full_threshold")
    assert unbounded.excel_full_threshold == 5_000
    assert QueryLimits.unbounded(excel_full_threshold=0).excel_full_threshold == 0
    with BundleSearcher(_rel_beta_searcher.bundle_dir, manifest_sha256=None) as s:
        res = s.text.search(_search_req())
        assert s.limits == defaults and (res.limit, res.offset, res.key_limit) == (20, 0, 5)
    with BundleSearcher(
        _rel_beta_searcher.bundle_dir, manifest_sha256=None, limits=unbounded
    ) as us:
        assert us.limits == unbounded


def test_query_limits_default_caps_reject_exceeding_and_none(
    _rel_beta_searcher: BundleSearcher,
) -> None:
    t, d, excel_svc = (
        _rel_beta_searcher.text,
        _rel_beta_searcher.dialogue,
        _rel_beta_searcher.excel,
    )
    at_cap = t.search(_search_req(offset=50_000))
    assert at_cap.offset == 50_000 and at_cap.hits == []
    for req in (
        _search_req(limit=101),
        _search_req(limit=None),
        _search_req(offset=50_001),
        _search_req(key_limit=6),
        _search_req(key_limit=None),
    ):
        fx.assert_raises(ValueError, t.search, req)
    for lim in (101, None):
        fx.assert_raises(ValueError, t.doc_keys, qm.DocKeysRequest(doc_id=1, limit=lim))
    assert t.doc_keys(qm.DocKeysRequest(doc_id=1, limit=100)).limit == 100
    dk_at_cap = t.doc_keys(qm.DocKeysRequest(doc_id=1, offset=500))
    assert dk_at_cap.offset == 500 and dk_at_cap.keys == []
    fx.assert_raises(ValueError, t.doc_keys, qm.DocKeysRequest(doc_id=1, offset=501))
    for call in (
        lambda: d.get_pool_page("global_dialog", limit=51),
        lambda: d.get_pool_page("global_dialog", limit=None),
        lambda: d.get_pool_page("quest:999999", limit=51),
        lambda: d.get_redacted_talks_page("global_dialog", limit=51),
        lambda: d.get_redacted_talks_page("global_dialog", limit=None),
        lambda: d.get_redacted_talks_page("global_dialog", offset=-1),
        lambda: d.get_redacted_talks_page("global_dialog", locale="CHS", secondary_locale="CHS"),
        lambda: d.get_pool_window("global_dialog", 60003, radius=26),
        lambda: excel_svc.get_file(_XL, limit=501),
        lambda: excel_svc.get_file(_XL, limit=None),
    ):
        fx.assert_raises(ValueError, call)
    for lim in (21, None):
        fx.assert_raises(ValueError, d.autocomplete_speakers, "Amber", locale="EN", limit=lim)
        fx.assert_raises(ValueError, d.autocomplete_collections, "风", limit=lim)
        fx.assert_raises(ValueError, excel_svc.autocomplete_files, "Custom", limit=lim)


def test_query_limits_unbounded_returns_all_items_across_services(
    _rel_beta_searcher: BundleSearcher,
) -> None:
    with BundleSearcher(
        _rel_beta_searcher.bundle_dir, manifest_sha256=None, limits=QueryLimits.unbounded()
    ) as s:
        t, d, excel_svc, u = s.text, s.dialogue, s.excel, _search_req(limit=None, key_limit=None)
        all_b = t.search(u)
        assert (all_b.limit, all_b.key_limit) == (None, None) and len(all_b.hits) == all_b.total > 0
        assert len(t.search(msgspec.structs.replace(u, offset=1)).hits) == all_b.total - 1
        comp = t.search(msgspec.structs.replace(u, speaker_name="安柏", chapter_id=_CH_ID))
        assert len(comp.hits) == comp.total > 0
        cl_kinds: tuple[qm.ChangelogFilter, ...] = ("added", "modified", "all")
        for cl in cl_kinds:
            for req in (
                msgspec.structs.replace(u, changelog=cl),
                msgspec.structs.replace(u, query=_fz("蒙德"), changelog=cl),
            ):
                r = t.search(req)
                assert len(r.hits) == r.total
        all_k = t.doc_keys(qm.DocKeysRequest(doc_id=all_b.hits[0].doc_id, limit=None))
        assert all_k.limit is None and len(all_k.keys) == all_k.total
        deep_k = t.doc_keys(qm.DocKeysRequest(doc_id=all_b.hits[0].doc_id, offset=501, limit=10))
        assert deep_k.offset == 501 and deep_k.keys == []
        pa = d.get_pool_page("global_dialog", limit=None)
        assert (pa.limit, pa.offset) == (None, 0)
        assert len(pa.conversations) == pa.total_conversations == 2
        pz = d.get_pool_page("global_dialog", limit=0)
        assert (pz.limit, pz.conversations, pz.total_conversations) == (0, [], 2)
        wide = d.get_pool_window("global_dialog", 60003, radius=500)
        assert wide.radius == 500 and len(wide.conversations) == 2
        fx_all = excel_svc.get_file(_XL, limit=None)
        assert _excel_window(fx_all) == (False, 1, fx_all.total_lines)
        assert _excel_window(excel_svc.get_file(_XL, start_line=2, limit=None)) == (
            True,
            2,
            fx_all.total_lines,
        )
        assert d.autocomplete_speakers("Amber", locale="EN", limit=None)
        assert d.autocomplete_collections("风", limit=None)
        assert excel_svc.autocomplete_files("Custom", limit=None)


def test_excel_get_file_explicit_limit_and_custom_full_threshold(
    _rel_beta_searcher: BundleSearcher, _large_excel: _LargeExcelFixture
) -> None:
    gf, ql = _rel_beta_searcher.excel.get_file, QueryLimits
    full = gf(_XL)
    assert not full.is_windowed and full.total_lines > 4
    head = gf(_XL, limit=2)
    assert _excel_window(head) == (True, 1, 2) and len(head.content.splitlines()) == 2
    around = gf(_XL, around_line=3, limit=3)
    assert around.is_windowed and around.highlight_line == 3
    assert around.end_line - around.start_line + 1 == 3
    with BundleSearcher(
        _rel_beta_searcher.bundle_dir,
        manifest_sha256=None,
        limits=ql(excel_full_threshold=2, max_excel_limit=2),
    ) as u:
        auto_capped = u.excel.get_file(_XL)
        assert _excel_window(auto_capped) == (True, 1, 2)
        start_capped = u.excel.get_file(_XL, start_line=2)
        assert _excel_window(start_capped) == (True, 2, 3)
        fx.assert_raises(ValueError, u.excel.get_file, _XL, limit=3)
        sliced = u.excel.get_file(_XL, limit=2)
        assert sliced.is_windowed and sliced.end_line == 2
    with BundleSearcher(
        _rel_beta_searcher.bundle_dir,
        manifest_sha256=None,
        limits=ql(excel_full_threshold=2, max_excel_limit=0),
    ) as z:
        empty = z.excel.get_file(_XL, around_line=3)
        assert (empty.is_windowed, empty.start_line, empty.end_line, empty.highlight_line) == (
            True,
            3,
            2,
            None,
        )
        assert empty.content == "" and empty.annotations == []
    ls, total, _ = _large_excel
    with BundleSearcher(
        ls.bundle_dir, manifest_sha256=None, limits=ql(excel_full_threshold=total)
    ) as raised:
        assert _excel_window(raised.excel.get_file(_LG)) == (False, 1, total)
    with BundleSearcher(
        ls.bundle_dir, manifest_sha256=None, limits=ql(excel_full_threshold=total - 1)
    ) as below:
        assert _excel_window(below.excel.get_file(_LG)) == (True, 1, 500)


def test_invalid_runtime_channel_and_locale_raise_value_error(
    _rel_beta_searcher: BundleSearcher,
) -> None:
    bc, bl, k = cast(Channel, "dev".upper()), cast(Locale, "jp".upper()), str(fx.TM_STABLE_RUBY)
    t, d, excel_svc = (
        _rel_beta_searcher.text,
        _rel_beta_searcher.dialogue,
        _rel_beta_searcher.excel,
    )
    for dlg_fn in (
        d.list_collections,
        d.list_chapters,
        d.list_activities,
        d.changelog,
        d.changelog_added_speakers,
    ):
        fx.assert_raises(ValueError, dlg_fn, locale=bl)
    fx.assert_raises(ValueError, d.changelog, change_kind=cast(qm.ChangeKind, "REMOVED".lower()))
    for xl_fn in (excel_svc.list_files, excel_svc.changelog):
        fx.assert_raises(ValueError, xl_fn, channel=bc)
        fx.assert_raises(ValueError, xl_fn, locale=bl)
    for xl_file_fn in (excel_svc.get_file, excel_svc.get_diff):
        fx.assert_raises(ValueError, xl_file_fn, _XL, channel=bc)
        fx.assert_raises(ValueError, xl_file_fn, _XL, locale=bl)
    for call in (
        lambda: t.search(_search_req(channel=bc)),
        lambda: t.search(_search_req(locale=bl)),
        lambda: t.doc_keys(qm.DocKeysRequest(doc_id=1, channel=bc)),
        lambda: t.doc_keys(qm.DocKeysRequest(doc_id=1, locale=bl)),
        lambda: t.history(locale="CHS", text_source="TextMap", text_key=k, channel=bc),
        lambda: t.history(locale=bl, text_source="TextMap", text_key=k),
        lambda: t.lookup_key(k, locale=bl),
        lambda: t.lookup_key(k, locale="CHS", channel=bc),
        lambda: d.get_collection(_MQ_CID, locale=bl),
        lambda: d.get_collection_content(_MQ_CID, locale=bl),
        lambda: d.get_pool_page("global_dialog", locale=bl),
        lambda: d.get_redacted_talks_page("global_dialog", locale=bl),
        lambda: d.get_redacted_talks_page("global_dialog", channel=bc),
        lambda: d.get_chapter(_CH_ID, locale=bl),
        lambda: d.get_conversation("quest:1/talk:1", locale=bl),
        lambda: d.get_pool_window("global_dialog", 1, locale=bl),
        lambda: d.get_activity(_ACT, locale=bl),
        lambda: d.get_quest_tag("AQ", locale=bl),
        lambda: d.autocomplete_speakers("Amber", locale=bl),
        lambda: d.autocomplete_collections("风", locale=bl),
        lambda: excel_svc.autocomplete_files("Custom", channel=bc),
    ):
        fx.assert_raises(ValueError, call)


def test_limit_zero_and_missing_entity_key_errors_across_services(
    _rel_beta_searcher: BundleSearcher,
) -> None:
    t, d, excel_svc = (
        _rel_beta_searcher.text,
        _rel_beta_searcher.dialogue,
        _rel_beta_searcher.excel,
    )
    sz = t.search(_search_req(limit=0))
    assert sz.hits == [] and sz.total > 0
    dkz = t.doc_keys(
        qm.DocKeysRequest(doc_id=t.search(_search_req(limit=1)).hits[0].doc_id, limit=0)
    )
    assert dkz.keys == [] and dkz.total > 0
    pool_kinds = {"talk_type", "global_dialog", "reminder"}
    pools = [c for c in d.list_collections() if c.kind in pool_kinds and c.conversation_count > 0]
    assert pools
    pz = d.get_pool_page(pools[0].collection_id, limit=0)
    assert pz.conversations == [] and pz.total_conversations == pools[0].conversation_count
    xz = excel_svc.get_file(_XL, limit=0)
    assert xz.content == "" and xz.total_lines > 0
    assert d.autocomplete_speakers("Amber", locale="EN", limit=0) == []
    assert d.autocomplete_collections("风", limit=0) == []
    assert excel_svc.autocomplete_files("Custom", limit=0) == []
    for call in (
        lambda: d.get_collection("quest:999999999"),
        lambda: d.get_collection_content("quest:999999999"),
        lambda: d.get_pool_page("missing_pool:999999999"),
        lambda: d.get_redacted_talks_page("missing_pool:999999999"),
        lambda: d.get_chapter(999_999_999),
        lambda: d.get_conversation("quest:999999999/talk:1"),
        lambda: d.get_pool_window(pools[0].collection_id, 999_999_999),
        lambda: d.get_activity(999_999_999),
        lambda: d.get_quest_tag("NONEXISTENT_QUEST_TAG"),
        lambda: excel_svc.get_file("NonexistentExcelConfigData"),
        lambda: excel_svc.get_diff("NonexistentExcelConfigData"),
    ):
        fx.assert_raises(KeyError, call)


def test_text_lookup_key_hydrates_refs_secondary_and_history(
    _rel_beta_searcher: BundleSearcher,
) -> None:
    t = _rel_beta_searcher.text
    dl_key = str(fx.TM_SHARED_DIALOGUE)
    res = t.lookup_key(f" {dl_key} ", locale="CHS", secondary_locale="EN")
    assert (res.query, res.sort, res.limit, res.offset, res.key_limit, res.total) == (
        None,
        "newest",
        None,
        0,
        1,
        1,
    )
    assert res.secondary_locale == "EN"
    hit = res.hits[0]
    assert (hit.score, hit.total_key_count, hit.text_highlights, hit.ruby_highlights) == (
        0.0,
        1,
        [],
        [],
    )
    assert hit.text_source == "TextMap" and len(hit.keys) == 1
    key0 = hit.keys[0]
    assert key0.text_key == dl_key and key0.dialogue_refs and key0.secondary is not None
    assert key0.secondary.readable_title is None
    assert not hasattr(key0.dialogue_refs[0], "speaker_id")
    assert not hasattr(key0.dialogue_refs[0], "override_speaker_id")
    assert not hasattr(key0.dialogue_refs[0], "title_speaker_id")

    xl_res = t.lookup_key(str(fx.TM_SHARED_EXCEL), locale="EN", text_source="TextMap")
    assert xl_res.total == 1 and xl_res.hits[0].keys[0].excel_refs

    rd_hit = t.search(SearchRequest(locale="CHS", text_sources=["Readable"], limit=1)).hits[0]
    rd_key = rd_hit.keys[0].text_key
    rd_res = t.lookup_key(rd_key, locale="CHS", text_source="Readable", secondary_locale="EN")
    rd_en = t.lookup_key(rd_key, locale="EN", text_source="Readable")
    assert rd_res.total == 1 and rd_res.hits[0].text_source == "Readable"
    assert rd_res.hits[0].keys[0].readable_title is not None
    assert rd_res.hits[0].keys[0].secondary is not None
    assert (
        rd_res.hits[0].keys[0].secondary.readable_title
        == rd_en.hits[0].keys[0].readable_title
        is not None
    )

    mod_hits = t.search(_search_req(changelog="modified", limit=1)).hits
    assert mod_hits
    mod_key = mod_hits[0].keys[0].text_key
    mod_src = mod_hits[0].text_source
    cur = t.lookup_key(mod_key, locale="CHS", text_source=mod_src)
    hist = t.lookup_key(mod_key, locale="CHS", text_source=mod_src, include_history=True)
    assert cur.total == 1 and hist.total >= 2
    assert hist.hits[0].doc_id == cur.hits[0].doc_id and hist.hits[0].in_latest_rel

    beta_res = t.lookup_key(dl_key, locale="CHS", channel="BETA")
    assert beta_res.total == 1 and beta_res.hits[0].keys[0].dialogue_refs == []

    missing = t.lookup_key("999999999999", locale="CHS")
    assert missing.total == 0 and missing.hits == []
    sub_hits = t.search(SearchRequest(locale="CHS", text_sources=["Subtitle"], limit=1)).hits
    assert sub_hits
    sub_key = sub_hits[0].keys[0].text_key
    sub_res = t.lookup_key(sub_key, locale="CHS", text_source="Subtitle")
    assert sub_res.total == 1 and sub_res.hits[0].text_source == "Subtitle"
    ruby_res = t.lookup_key(str(fx.TM_STABLE_RUBY), locale="CHS")
    assert ruby_res.total == 1 and ruby_res.hits[0].rubies
    hist_stripped = t.history(locale="CHS", text_source="TextMap", text_key=f" {dl_key} ")
    assert hist_stripped.text_key == dl_key and hist_stripped.entries
    d, x = _rel_beta_searcher.dialogue, _rel_beta_searcher.excel
    bad_str = "bogus".lower()
    bad_src = cast("qm.TextSource", "bad".upper())
    bad_cl = cast("qm.ChangelogFilter", bad_str)
    bad_fsk = cast("qm.FirstSeenKind", bad_str)
    bad_rk = cast("qm.RefKind", bad_str)
    bad_sort = cast("qm.SearchSort", bad_str)
    bad_op = cast("qm.QueryOperator", "and".upper())
    bad_ck = cast("qm.ChangeKind", "removed".lower())
    bad_eck = cast("qm.ExcelChangeKind", bad_str)
    bad_kind = cast("qm.CollectionKind", "quests".lower())
    bad_fam = cast("qm.QuestFamily", "xx".upper())
    for call in (
        lambda: t.lookup_key("", locale="CHS"),
        lambda: t.lookup_key("   ", locale="CHS"),
        lambda: t.lookup_key(dl_key, locale="CHS", text_source=bad_src),
        lambda: t.history(locale="CHS", text_source=bad_src, text_key=dl_key),
        lambda: t.history(locale="CHS", text_source="TextMap", text_key="   "),
        lambda: t.search(SearchRequest(locale="CHS", text_sources=[bad_src])),
        lambda: t.search(SearchRequest(locale="CHS", text_sources=[bad_src], changelog="modified")),
        lambda: t.search(SearchRequest(locale="CHS", changelog=bad_cl)),
        lambda: t.search(SearchRequest(locale="CHS", first_seen_kind=bad_fsk)),
        lambda: t.search(SearchRequest(locale="CHS", ref_kinds=[bad_rk])),
        lambda: t.search(SearchRequest(locale="CHS", sort=bad_sort)),
        lambda: t.search(
            SearchRequest(locale="CHS", query=qm.FuzzyQuery(text="风", operator=bad_op))
        ),
        lambda: t.doc_keys(qm.DocKeysRequest(doc_id=1, changelog="all", change_kind=bad_ck)),
        lambda: d.list_collections(kind=bad_kind),
        lambda: d.list_chapters(quest_family=bad_fam),
        lambda: d.changelog(kind=bad_kind),
        lambda: d.changelog_added_speakers(quest_family=bad_fam),
        lambda: d.autocomplete_collections("风", kind=bad_kind, limit=0),
        lambda: x.changelog(change_kind=bad_ck),
        lambda: x.get_diff("ItemExcelConfigData", change_kind=bad_eck),
    ):
        fx.assert_raises(ValueError, call)
    bad_dyn: list[object] = ["风"]
    fx.assert_raises(
        TypeError,
        t.search,
        SearchRequest(locale="CHS", query=cast("qm.TextQuery", bad_dyn[0])),
    )
    fx.assert_raises(
        TypeError,
        t.search,
        SearchRequest(locale="CHS", query=qm.ExactQuery(expr=cast("qm.ExactExpr", bad_dyn[0]))),
    )


def test_text_lookup_key_cross_source_order_and_beta_history(tmp_path: Path) -> None:
    out = tmp_path / "lookup_edge_bundle"
    _quick_bundle(
        out,
        ("7.1", "7.2", "7.2.50"),
        [
            _dt(1, "文本碰撞", ver=_V72, beta=True),
            _dt(2, "书籍碰撞", src="Readable", ver=_V72, beta=True),
            _dt(3, "字幕碰撞", src="Subtitle", ver=_V72, beta=True),
            _dt(4, "旧版历史", ver=_V71, rel=False, beta=False),
            bm.DistinctTextRow(
                doc_id=5,
                locale="CHS",
                text_source="TextMap",
                text="仅测试服",
                value_first_seen_code=_V7250,
                in_latest_rel=False,
                in_latest_beta=True,
                has_rel=False,
            ),
            _dt(11, "Shared EN text", loc="EN", ver=_V72, beta=True),
        ],
        [
            _tr(1, "same_key", ver=_V72, sa="7.2-7.2.50", beta=True),
            _tr(2, "same_key", src="Readable", ver=_V72, sa="7.2-7.2.50", beta=True),
            _tr(3, "same_key", src="Subtitle", ver=_V72, sa="7.2-7.2.50", beta=True),
            _tr(4, "hist_key", ver=_V71, spans="7.1", rel=False, beta=False),
            _tr(1, "hist_key", ver=_V72, spans="7.2", sa="7.2", rel=True, beta=False),
            _tr(5, "hist_key", ver=_V7250, spans="", sa="7.2.50", rel=False, beta=True, hr=False),
            _tr(11, "hist_key", loc="EN", ver=_V72, sa="7.2-7.2.50", beta=True),
        ],
        xrefs=[_xref("same_key", "ItemExcelConfigData", beta=True)],
    )
    with BundleSearcher(out, manifest_sha256=None) as s:
        t = s.text
        cross = t.lookup_key("same_key", locale="CHS")
        assert [h.text_source for h in cross.hits] == ["Readable", "Subtitle", "TextMap"]
        assert cross.hits[0].keys[0].excel_refs == []
        assert cross.hits[1].keys[0].excel_refs == []
        assert [r.filename for r in cross.hits[2].keys[0].excel_refs] == ["ItemExcelConfigData"]

        rel_hist = t.lookup_key("hist_key", locale="CHS", channel="REL", include_history=True)
        assert [h.doc_id for h in rel_hist.hits] == [1, 4]
        beta_hist = t.lookup_key(
            "hist_key",
            locale="CHS",
            channel="BETA",
            include_history=True,
            secondary_locale="EN",
        )
        assert beta_hist.secondary_locale == "EN"
        assert [h.doc_id for h in beta_hist.hits] == [5, 1, 4]
        assert beta_hist.hits[0].keys[0].secondary is not None
        assert beta_hist.hits[0].keys[0].secondary.text == "Shared EN text"
        assert beta_hist.hits[1].keys[0].secondary is None
        assert beta_hist.hits[2].keys[0].secondary is None

    rel_only = tmp_path / "lookup_rel_only_bundle"
    _quick_bundle(rel_only, ("7.2",), [_dt(1, "仅正式服")], [_tr(1, "k1")])
    with BundleSearcher(rel_only, manifest_sha256=None) as s:
        fx.assert_raises(ValueError, s.text.lookup_key, "k1", locale="CHS", channel="BETA")


def test_speaker_name_filter_dedup_autocomplete_and_merged_breakdowns(tmp_path: Path) -> None:
    cid = "anecdote:77"
    dlg = dm.DialogueBuildResult(
        version="7.2",
        speakers=[
            dm.SpeakerRecord(
                speaker_id=1,
                name_chs="守卫",
                name_en="Guard",
                talk_role_types=("TALK_ROLE_NPC",),
                talk_role_ids=(101,),
                line_count=2,
            ),
            dm.SpeakerRecord(
                speaker_id=2,
                name_chs="卫兵",
                name_en="Guard",
                talk_role_types=("REMINDER", "TALK_ROLE_NPC"),
                talk_role_ids=(102,),
                line_count=1,
            ),
            dm.SpeakerRecord(speaker_id=3, name_chs="？？？", name_en="???", override_line_count=2),
            dm.SpeakerRecord(
                speaker_id=4, name_chs="「？？？」", name_en="???", override_line_count=1
            ),
            dm.SpeakerRecord(speaker_id=5, name_chs="保安", name_en="Guard", override_line_count=1),
            dm.SpeakerRecord(speaker_id=6, name_chs="称号甲", name_en="Title", title_line_count=1),
            dm.SpeakerRecord(speaker_id=7, name_chs="称号乙", name_en="Title", title_line_count=1),
            dm.SpeakerRecord(
                speaker_id=8,
                name_chs="仅中文",
                name_en="",
                talk_role_types=("TALK_ROLE_NPC",),
                talk_role_ids=(103,),
                line_count=1,
            ),
        ],
        activities=[],
        activity_links=[],
        collections=[
            dm.DialogueCollectionRecord(
                collection_id=cid,
                kind="anecdote",
                sort_order=77,
                source_id=77,
                title_chs="守卫巡逻",
                title_en="Guard Patrol",
                line_count=4,
                conversation_count=1,
            )
        ],
        quests=[],
        subquests=[],
        conversations=[
            dm.ConversationRecord(
                conversation_id=1,
                conv_key=f"{cid}/talk:1",
                collection_id=cid,
                source_kind="talk",
                talk_id=1,
                line_count=4,
            )
        ],
        dialogue_lines=[
            dm.DialogueLineRecord(
                line_id=1,
                conversation_id=1,
                collection_id=cid,
                seq_idx=0,
                dialog_node_id=10,
                text_key="101",
                doc_id_chs=1,
                doc_id_en=11,
                speaker_id=1,
                override_speaker_id=3,
                title_speaker_id=6,
                talk_role_type="TALK_ROLE_NPC",
                talk_role_id="101",
            ),
            dm.DialogueLineRecord(
                line_id=2,
                conversation_id=1,
                collection_id=cid,
                seq_idx=1,
                dialog_node_id=11,
                text_key="102",
                doc_id_chs=2,
                doc_id_en=12,
                speaker_id=1,
                override_speaker_id=5,
                talk_role_type="TALK_ROLE_NPC",
                talk_role_id="101",
            ),
            dm.DialogueLineRecord(
                line_id=3,
                conversation_id=1,
                collection_id=cid,
                seq_idx=2,
                dialog_node_id=12,
                text_key="103",
                doc_id_chs=3,
                doc_id_en=13,
                speaker_id=2,
                override_speaker_id=4,
                title_speaker_id=7,
                talk_role_type="TALK_ROLE_NPC",
                talk_role_id="102",
            ),
            dm.DialogueLineRecord(
                line_id=4,
                conversation_id=1,
                collection_id=cid,
                seq_idx=3,
                dialog_node_id=13,
                text_key="104",
                doc_id_chs=4,
                doc_id_en=14,
                speaker_id=8,
                talk_role_type="TALK_ROLE_NPC",
                talk_role_id="103",
            ),
        ],
        collection_speaker_counts=[
            dm.CollectionSpeakerCountRecord(
                collection_id=cid,
                speaker_id=1,
                line_count=2,
                override_variants=(
                    bm.SpeakerVariantCount(speaker_id=3, line_count=1),
                    bm.SpeakerVariantCount(speaker_id=5, line_count=1),
                ),
                title_variants=(bm.SpeakerVariantCount(speaker_id=6, line_count=1),),
            ),
            dm.CollectionSpeakerCountRecord(
                collection_id=cid,
                speaker_id=2,
                line_count=1,
                override_variants=(bm.SpeakerVariantCount(speaker_id=4, line_count=1),),
                title_variants=(bm.SpeakerVariantCount(speaker_id=7, line_count=1),),
            ),
            dm.CollectionSpeakerCountRecord(collection_id=cid, speaker_id=8, line_count=1),
        ],
        changelog_collections=[
            dm.DialogueChangelogCollectionRecord(
                collection_id=cid,
                is_new_collection=True,
                new_line_count_chs=4,
                new_line_count_en=4,
            ),
        ],
        changelog_speakers=[
            dm.DialogueChangelogSpeakerRecord(
                collection_id=cid,
                speaker_id=1,
                new_line_count_chs=2,
                new_line_count_en=2,
                override_variants=(
                    bm.SpeakerVariantCount(speaker_id=3, line_count=1),
                    bm.SpeakerVariantCount(speaker_id=5, line_count=1),
                ),
                title_variants=(bm.SpeakerVariantCount(speaker_id=6, line_count=1),),
            ),
            dm.DialogueChangelogSpeakerRecord(
                collection_id=cid,
                speaker_id=2,
                new_line_count_chs=1,
                new_line_count_en=1,
                override_variants=(bm.SpeakerVariantCount(speaker_id=4, line_count=1),),
                title_variants=(bm.SpeakerVariantCount(speaker_id=7, line_count=1),),
            ),
            dm.DialogueChangelogSpeakerRecord(
                collection_id=cid, speaker_id=8, new_line_count_chs=1, new_line_count_en=1
            ),
        ],
    )
    out = tmp_path / "merged_speakers_bundle"
    _quick_bundle(
        out,
        ("7.1", "7.2"),
        [
            _dt(1, "守卫台词甲"),
            _dt(2, "守卫台词乙"),
            _dt(3, "卫兵台词丙"),
            _dt(4, "仅中文台词"),
            _dt(11, "Guard line one", loc="EN"),
            _dt(12, "Guard line two", loc="EN"),
            _dt(13, "Guard line three", loc="EN"),
            _dt(14, "Untranslated speaker line", loc="EN"),
            _dt(15, "Old guard line", loc="EN", ver=_V71, rel=False),
        ],
        [
            _tr(1, "101"),
            _tr(2, "102"),
            _tr(3, "103"),
            _tr(4, "104"),
            _tr(11, "101", loc="EN"),
            _tr(12, "102", loc="EN"),
            _tr(13, "103", loc="EN"),
            _tr(14, "104", loc="EN"),
            _tr(15, "103", loc="EN", ver=_V71, spans="7.1", rel=False),
        ],
        cl=[
            _cl("101", 11, loc="EN"),
            _cl("103", 13, 15, loc="EN"),
        ],
        dlg=dlg,
    )
    with BundleSearcher(out, manifest_sha256=None) as s:
        expected_guard = qm.SpeakerSummary(
            name="Guard",
            talk_role_types=["REMINDER", "TALK_ROLE_NPC"],
            talk_role_ids=[101, 102],
            line_count=3,
            override_line_count=1,
            title_line_count=0,
        )
        assert s.dialogue.autocomplete_speakers("Guard", locale="EN") == [expected_guard]
        assert s.dialogue.autocomplete_speakers("101", locale="EN") == [expected_guard]
        assert s.dialogue.autocomplete_speakers("102", locale="EN") == [expected_guard]
        assert s.dialogue.autocomplete_speakers("103", locale="EN") == []
        assert not hasattr(expected_guard, "speaker_id")

        en_all = s.text.search(_search_req(locale="EN", speaker_name="guard"))
        assert en_all.total == 3
        en_overfetch = s.text.search(
            _search_req(locale="EN", speaker_name="guard", collection_id=cid)
        )
        assert en_overfetch.total == 3
        base_rel = s.text.search(_search_req(_ex("Guard line"), "EN"))
        spk_rel = s.text.search(_search_req(_ex("Guard line"), "EN", speaker_name="guard"))
        assert [h.score for h in spk_rel.hits] == [h.score for h in base_rel.hits]

        assert s.text.search(_search_req(locale="CHS", speaker_name="保安")).total == 1
        assert s.text.search(_search_req(locale="EN", speaker_name="title")).total == 2
        assert (
            s.text.search(_search_req(locale="EN", speaker_name="guard", changelog="added")).total
            == 1
        )
        mod_old = s.text.search(
            _search_req(_ex("Old guard"), "EN", speaker_name="guard", changelog="modified")
        )
        assert mod_old.total == 1 and mod_old.hits[0].doc_id == 13
        assert (
            s.text.search(_search_req(locale="EN", speaker_name="guard", changelog="all")).total
            == 2
        )

        chs_one = s.text.search(_search_req(locale="CHS", speaker_name="卫兵"))
        assert chs_one.total == 1 and chs_one.hits[0].text == "卫兵台词丙"
        unknown = s.text.search(_search_req(locale="EN", speaker_name="NoSuchSpeaker"))
        assert unknown.total == 0 and unknown.hits == []
        dk_ok = s.text.doc_keys(qm.DocKeysRequest(doc_id=13, locale="EN", speaker_name="GUARD"))
        assert dk_ok.total == 1
        dk_auto = s.text.doc_keys(qm.DocKeysRequest(doc_id=13, locale=None, speaker_name="guard"))
        assert dk_auto.total == 1
        dk_miss = s.text.doc_keys(qm.DocKeysRequest(doc_id=13, locale="EN", speaker_name="Nobody"))
        assert dk_miss.total == 0 and dk_miss.keys == []

        expected_coll_spk = [
            qm.CollectionSpeakerBreakdown(
                name="Guard",
                line_count=3,
                override_variants=[qm.ResolvedSpeakerVariant(name="???", line_count=2)],
                title_variants=[qm.ResolvedSpeakerVariant(name="Title", line_count=2)],
            )
        ]
        coll = s.dialogue.get_collection(cid, locale="EN")
        assert coll.speakers == expected_coll_spk
        cl_spks = s.dialogue.changelog_added_speakers(locale="EN")
        assert cl_spks == [
            qm.ChangelogSpeakerBreakdown(
                name="Guard",
                new_line_count=3,
                override_variants=[qm.ResolvedSpeakerVariant(name="???", line_count=2)],
                title_variants=[qm.ResolvedSpeakerVariant(name="Title", line_count=2)],
            )
        ]
        cl_en = s.dialogue.changelog(locale="EN")
        assert len(cl_en.entries) == 1
        assert isinstance(cl_en.entries[0], qm.DialogueChangelogEntry)
        assert (cl_en.entries[0].new_line_count, cl_en.entries[0].modified_line_count) == (4, 0)
        assert cl_en.entries[0].added_speakers == [qm.SpeakerLineCount(name="Guard", line_count=3)]
        assert cl_en.entries[0].modified_speakers == []
        cl_chs = s.dialogue.changelog(locale="CHS")
        assert cl_chs.entries[0].modified_line_count == 0
        assert cl_chs.entries[0].modified_speakers == []

        content_en = s.dialogue.get_collection_content(cid, locale="EN")
        assert isinstance(content_en, qm.FlatCollectionContent)
        lines_en = content_en.conversations[0].lines
        assert (
            lines_en[0].speaker_name,
            lines_en[0].override_speaker_name,
            lines_en[0].title_speaker_name,
        ) == ("Guard", "???", "Title")
        assert (lines_en[1].speaker_name, lines_en[1].override_speaker_name) == ("Guard", None)
        assert lines_en[3].speaker_name is None
        content_chs = s.dialogue.get_collection_content(cid, locale="CHS")
        assert isinstance(content_chs, qm.FlatCollectionContent)
        lines_chs = content_chs.conversations[0].lines
        assert (lines_chs[1].speaker_name, lines_chs[1].override_speaker_name) == ("守卫", "保安")
        untranslated_ref = s.text.lookup_key("104", locale="EN").hits[0].keys[0].dialogue_refs[0]
        assert untranslated_ref.speaker_name is None
        dup_ov_ref = s.text.lookup_key("102", locale="EN").hits[0].keys[0].dialogue_refs[0]
        assert (dup_ov_ref.speaker_name, dup_ov_ref.override_speaker_name) == ("Guard", None)
        for attr in ("speaker_id", "override_speaker_id", "title_speaker_id", "line_id"):
            assert not hasattr(lines_en[0], attr)
        for attr in ("conversation_id", "line_id"):
            assert not hasattr(dup_ov_ref, attr)


def test_dialogue_metadata_lookups_and_autocomplete_filters(tmp_path: Path) -> None:
    dlg = dm.DialogueBuildResult(
        version="7.2",
        speakers=[],
        chapters=[
            dm.ChapterRecord(
                chapter_id=10,
                quest_family="AQ",
                chapter_style="CHAPTER_STYLE_TYPE_AQ",
                group_id=10,
                image_title_chs="蒙德",
                image_title_en="Mondstadt",
                num_chs="第一章",
                num_en="Chapter I",
                title_chs="风起之地",
                title_en="Land of Wind",
                quest_count=1,
                conversation_count=1,
                line_count=1,
            )
        ],
        activities=[
            dm.ActivityRecord(activity_id=2001, name_chs="有集合活动", name_en="Backed Activity"),
            dm.ActivityRecord(
                activity_id=2002, name_chs="纯链接活动", name_en="Link Only Activity"
            ),
        ],
        activity_links=[
            dm.ActivityLinkRecord(
                activity_id=2001, target_kind="activity_talk", target_id="activity_talk:2001"
            ),
            dm.ActivityLinkRecord(activity_id=2002, target_kind="chapter", target_id="10"),
        ],
        collections=[
            dm.DialogueCollectionRecord(
                collection_id="quest:101",
                kind="quest",
                quest_family="AQ",
                sort_order=101,
                source_id=101,
                title_chs="风中序曲",
                title_en="Wind Prelude",
                line_count=1,
                conversation_count=1,
            ),
            dm.DialogueCollectionRecord(
                collection_id="quest:200",
                kind="quest",
                quest_family="WQ",
                sort_order=200,
                source_id=200,
                title_chs="风之独立任务",
                title_en="Wind Standalone Quest",
                line_count=1,
                conversation_count=1,
            ),
            dm.DialogueCollectionRecord(
                collection_id="activity_talk:2001",
                kind="activity_talk",
                sort_order=2001,
                source_id=2001,
                title_chs="有集合活动",
                title_en="Backed Activity",
                line_count=1,
                conversation_count=1,
            ),
            dm.DialogueCollectionRecord(
                collection_id="anecdote:30",
                kind="anecdote",
                sort_order=30,
                source_id=30,
                title_chs="风之轶闻",
                title_en="Wind Anecdote",
                line_count=1,
                conversation_count=1,
            ),
            dm.DialogueCollectionRecord(
                collection_id="global_dialog",
                kind="global_dialog",
                sort_order=999,
                title_chs="全局对话",
                title_en="Global Dialog",
                line_count=1,
                conversation_count=1,
            ),
            dm.DialogueCollectionRecord(
                collection_id="talk_type:FREE",
                kind="talk_type",
                sort_order=997,
                title_chs="自由对话",
                title_en="Free Talk",
                line_count=1,
                conversation_count=1,
            ),
            dm.DialogueCollectionRecord(
                collection_id="reminder",
                kind="reminder",
                sort_order=998,
                title_chs="提示语音",
                title_en="Reminder",
                line_count=1,
                conversation_count=1,
            ),
        ],
        quests=[
            dm.QuestRecord(
                quest_id=101, collection_id="quest:101", chapter_id=10, chapter_seq_idx=0
            ),
            dm.QuestRecord(quest_id=200, collection_id="quest:200"),
        ],
        subquests=[],
        conversations=[],
        dialogue_lines=[],
        collection_speaker_counts=[],
        changelog_collections=[],
        changelog_speakers=[],
    )
    out = tmp_path / "container_lookup_bundle"
    _quick_bundle(out, ("7.2",), [_dt(1, "占位")], [_tr(1, "1")], dlg=dlg)
    with BundleSearcher(out, manifest_sha256=None) as s:
        d = s.dialogue
        q101 = d.get_collection("quest:101", locale="EN")
        assert (q101.collection.title, q101.is_bounded) == ("Wind Prelude", True)
        assert q101.chapter is not None
        assert (q101.chapter.chapter_id, q101.chapter.title, q101.chapter.image_title) == (
            10,
            "Land of Wind",
            "Mondstadt",
        )
        assert [a.activity_id for a in q101.activities] == [2002]
        q200 = d.get_collection("quest:200", locale="EN")
        assert (q200.collection.quest_family, q200.chapter) == ("WQ", None)
        ch = d.get_chapter(10, locale="EN")
        assert (ch.chapter.title, ch.chapter.num, [qrow.quest_id for qrow in ch.quests]) == (
            "Land of Wind",
            "Chapter I",
            [101],
        )
        assert [a.activity_id for a in ch.activities] == [2002]
        anec = d.get_collection("anecdote:30", locale="EN")
        assert (anec.collection.kind, anec.is_bounded) == ("anecdote", True)
        gd = d.get_collection("global_dialog", locale="EN")
        assert (gd.collection.kind, gd.is_bounded) == ("global_dialog", False)
        tt = d.get_collection("talk_type:FREE", locale="CHS")
        assert (tt.collection.kind, tt.collection.title) == ("talk_type", "自由对话")
        rem = d.get_collection("reminder", locale="CHS")
        assert (rem.collection.kind, rem.collection.title) == ("reminder", "提示语音")
        act_backed = d.get_activity(2001, locale="EN")
        assert act_backed.direct_talks is not None
        assert act_backed.direct_talks.collection_id == "activity_talk:2001"
        act_link_only = d.get_activity(2002, locale="EN")
        assert act_link_only.direct_talks is None
        assert [c.chapter_id for c in act_link_only.chapters] == [10]

        ac_quests = d.autocomplete_collections("Wind", locale="EN", kind="quest")
        assert {(h.match_kind, h.source_id, h.collection_id) for h in ac_quests} == {
            ("collection", 101, "quest:101"),
            ("collection", 200, "quest:200"),
        }
        assert [
            h.source_id
            for h in d.autocomplete_collections(
                "Wind", locale="EN", kind="quest", quest_family="AQ"
            )
        ] == [101]
        assert [
            h.source_id
            for h in d.autocomplete_collections(
                "Wind", locale="EN", kind="quest", quest_family="WQ"
            )
        ] == [200]
        assert [h.chapter_id for h in d.autocomplete_collections("Mondstadt", locale="EN")] == [10]
        for q_str, exp_cid in (
            ("quest:200", "quest:200"),
            ("200", "quest:200"),
            ("quest:101", "quest:101"),
            ("101", "quest:101"),
        ):
            hits = d.autocomplete_collections(q_str, locale="EN")
            assert (hits[0].match_kind, hits[0].collection_id) == ("collection", exp_cid)
        ac_act = d.autocomplete_collections("Backed", locale="EN")
        assert len(ac_act) == 1
        assert (ac_act[0].match_kind, ac_act[0].activity_id, ac_act[0].direct_collection_id) == (
            "activity",
            2001,
            "activity_talk:2001",
        )
        ac_act_id = d.autocomplete_collections("activity_talk:2001", locale="EN")
        assert (ac_act_id[0].match_kind, ac_act_id[0].collection_id) == (
            "collection",
            "activity_talk:2001",
        )
        assert d.autocomplete_collections("chapter:10", locale="EN")[0].chapter_id == 10
        assert d.autocomplete_collections("activity:2001", locale="EN")[0].activity_id == 2001
        assert d.autocomplete_collections("Chapter I", locale="EN")[0].chapter_id == 10
        ac_act_talk = d.autocomplete_collections("Backed", locale="EN", kind="activity_talk")
        assert (ac_act_talk[0].match_kind, ac_act_talk[0].collection_id) == (
            "collection",
            "activity_talk:2001",
        )


def test_get_chapter_merges_speakers_across_multiple_quests(tmp_path: Path) -> None:
    dlg = dm.DialogueBuildResult(
        version="7.2",
        speakers=[
            dm.SpeakerRecord(speaker_id=1, name_chs="守卫", name_en="Guard", line_count=2),
            dm.SpeakerRecord(speaker_id=2, name_chs="卫兵", name_en="Guard", line_count=1),
            dm.SpeakerRecord(speaker_id=3, name_chs="？？？", name_en="???", override_line_count=2),
            dm.SpeakerRecord(speaker_id=4, name_chs="称号", name_en="Title", title_line_count=2),
        ],
        chapters=[
            dm.ChapterRecord(
                chapter_id=10,
                quest_family="AQ",
                title_chs="章节",
                title_en="Chapter",
                quest_count=2,
                conversation_count=2,
                line_count=3,
            )
        ],
        activities=[],
        activity_links=[],
        collections=[
            dm.DialogueCollectionRecord(
                collection_id="quest:1",
                kind="quest",
                quest_family="AQ",
                sort_order=1,
                source_id=1,
                title_chs="一",
                title_en="One",
                line_count=2,
                conversation_count=1,
            ),
            dm.DialogueCollectionRecord(
                collection_id="quest:2",
                kind="quest",
                quest_family="AQ",
                sort_order=2,
                source_id=2,
                title_chs="二",
                title_en="Two",
                line_count=1,
                conversation_count=1,
            ),
        ],
        quests=[
            dm.QuestRecord(quest_id=1, collection_id="quest:1", chapter_id=10, chapter_seq_idx=0),
            dm.QuestRecord(quest_id=2, collection_id="quest:2", chapter_id=10, chapter_seq_idx=1),
        ],
        subquests=[],
        conversations=[],
        dialogue_lines=[],
        collection_speaker_counts=[
            dm.CollectionSpeakerCountRecord(
                collection_id="quest:1",
                speaker_id=1,
                line_count=2,
                override_variants=(bm.SpeakerVariantCount(speaker_id=3, line_count=1),),
                title_variants=(bm.SpeakerVariantCount(speaker_id=4, line_count=1),),
            ),
            dm.CollectionSpeakerCountRecord(
                collection_id="quest:2",
                speaker_id=2,
                line_count=1,
                override_variants=(bm.SpeakerVariantCount(speaker_id=3, line_count=1),),
                title_variants=(bm.SpeakerVariantCount(speaker_id=4, line_count=1),),
            ),
        ],
        changelog_collections=[],
        changelog_speakers=[],
    )
    out = tmp_path / "chapter_speaker_merge_bundle"
    _quick_bundle(out, ("7.2",), [_dt(1, "占位")], [_tr(1, "1")], dlg=dlg)
    with BundleSearcher(out, manifest_sha256=None) as s:
        ch = s.dialogue.get_chapter(10, locale="EN")
        assert ch.speakers == [
            qm.CollectionSpeakerBreakdown(
                name="Guard",
                line_count=3,
                override_variants=[qm.ResolvedSpeakerVariant(name="???", line_count=2)],
                title_variants=[qm.ResolvedSpeakerVariant(name="Title", line_count=2)],
            )
        ]


def test_text_changelog_secondary_change_hydration_history_and_validation(tmp_path: Path) -> None:
    en_old_ruby = encode_ruby_annotations(_rubies([(0, "oldnote")], "EN"))
    en_new_ruby = encode_ruby_annotations(_rubies([(0, "newnote")], "EN"))
    dts = [
        _dt(1, "旧护盾描述", ver=_V71, rel=False),
        _dt(2, "新护盾描述", ver=_V72, rel=True),
        _dt(3, "新增护盾文本", ver=_V72, rel=True),
        _dt(4, "仅历史中文", ver=_V71, rel=False),
        bm.DistinctTextRow(
            doc_id=5,
            locale="CHS",
            text_source="TextMap",
            text="测试护盾描述",
            value_first_seen_code=_V7250,
            in_latest_rel=False,
            in_latest_beta=True,
            has_rel=False,
        ),
        msgspec.structs.replace(
            _dt(101, "Old shield text", "EN", ver=_V71, rel=False), ruby_json=en_old_ruby
        ),
        msgspec.structs.replace(
            _dt(102, "New shield text", "EN", ver=_V72, rel=True), ruby_json=en_new_ruby
        ),
        _dt(103, "Unchanged EN text", "EN", ver=_V71, rel=True),
        _dt(104, "Added EN text", "EN", ver=_V72, rel=True),
        _dt(105, "Fallback old EN", "EN", ver=_V71, rel=False),
        _dt(106, "Fallback new EN", "EN", ver=_V72, rel=True),
        _dt(107, "Live EN for hist CHS", "EN", ver=_V72, rel=True),
        bm.DistinctTextRow(
            doc_id=108,
            locale="EN",
            text_source="TextMap",
            text="Beta shield text",
            value_first_seen_code=_V7250,
            in_latest_rel=False,
            in_latest_beta=True,
            has_rel=False,
        ),
        _dt(6, "书籍正文", src="Readable", ver=_V72, rel=True, beta=True),
        _dt(109, "Book body EN", "EN", src="Readable", ver=_V72, rel=True, beta=True),
    ]
    trs = [
        _tr(1, "k_both_mod", ver=_V71, spans="7.1", rel=False),
        _tr(2, "k_both_mod", ver=_V72, spans="7.2", rel=True),
        _tr(5, "k_both_mod", ver=_V7250, spans="", sa="7.2.50", rel=False, beta=True, hr=False),
        _tr(1, "k_mod_unchanged", ver=_V71, spans="7.1", rel=False),
        _tr(2, "k_mod_unchanged", ver=_V72, spans="7.2", rel=True),
        _tr(1, "k_mod_added", ver=_V71, spans="7.1", rel=False),
        _tr(2, "k_mod_added", ver=_V72, spans="7.2", rel=True),
        _tr(1, "k_mod_missing", ver=_V71, spans="7.1", rel=False),
        _tr(2, "k_mod_missing", ver=_V72, spans="7.2", rel=True),
        _tr(3, "k_add_mod", ver=_V72, spans="7.2", rel=True),
        _tr(3, "k_add_add", ver=_V72, spans="7.2", rel=True),
        _tr(4, "k_hist_only", ver=_V71, spans="7.1", rel=False),
        _tr(101, "k_both_mod", "EN", ver=_V71, spans="7.1", rel=False),
        _tr(102, "k_both_mod", "EN", ver=_V72, spans="7.2", rel=True),
        _tr(
            108,
            "k_both_mod",
            "EN",
            ver=_V7250,
            spans="",
            sa="7.2.50",
            rel=False,
            beta=True,
            hr=False,
        ),
        _tr(103, "k_mod_unchanged", "EN", ver=_V71, spans="7.1-7.2", rel=True),
        _tr(104, "k_mod_added", "EN", ver=_V72, spans="7.2", rel=True),
        _tr(105, "k_add_mod", "EN", ver=_V71, spans="7.1", rel=False),
        _tr(106, "k_add_mod", "EN", ver=_V72, spans="7.2", rel=True),
        _tr(104, "k_add_add", "EN", ver=_V72, spans="7.2", rel=True),
        _tr(107, "k_hist_only", "EN", ver=_V72, spans="7.2", rel=True),
        _tr(
            6, "Book1", src="Readable", ver=_V72, spans="7.2", sa="7.2-7.2.50", rel=True, beta=True
        ),
        _tr(
            109,
            "Book1",
            "EN",
            src="Readable",
            ver=_V72,
            spans="7.2",
            sa="7.2-7.2.50",
            rel=True,
            beta=True,
        ),
    ]
    rt = [
        bm.ReadableTitleRow(
            text_key="Book1",
            locale="CHS",
            title_rel="正式书名",
            title_beta="测试书名",
            in_rel=True,
            in_beta=True,
        ),
        bm.ReadableTitleRow(
            text_key="Book1",
            locale="EN",
            title_rel="Rel Book Title",
            title_beta="Beta Book Title",
            in_rel=True,
            in_beta=True,
        ),
    ]
    precomputed_diff = encode_diff_json(
        compute_diff_blocks("Old shield text", "New shield text", locale="EN")
    )
    cl = [
        _cl("k_both_mod", 2, 1),
        _cl("k_mod_unchanged", 2, 1),
        _cl("k_mod_added", 2, 1),
        _cl("k_mod_missing", 2, 1),
        _cl("k_add_mod", 3),
        _cl("k_add_add", 3),
        msgspec.structs.replace(_cl("k_both_mod", 102, 101, loc="EN"), diff_json=precomputed_diff),
        _cl("k_mod_added", 104, loc="EN"),
        _cl("k_add_mod", 106, 105, loc="EN"),
        _cl("k_add_add", 104, loc="EN"),
        _cl("k_both_mod", 5, 2, ch="BETA"),
        _cl("k_both_mod", 108, 102, ch="BETA", loc="EN"),
    ]
    out = tmp_path / "secondary_changelog_bundle"
    _quick_bundle(out, ("7.1", "7.2", ("7.2.50", True)), dts, trs, cl=cl, rt=rt)
    with BundleSearcher(out, manifest_sha256=None) as s:
        t = s.text
        mod_res = t.search(SearchRequest(locale="CHS", changelog="modified", secondary_locale="EN"))
        assert mod_res.secondary_locale == "EN" and mod_res.total == 1
        mod_by_key = {k.text_key: k.secondary for k in mod_res.hits[0].keys}
        assert set(mod_by_key) == {
            "k_both_mod",
            "k_mod_unchanged",
            "k_mod_added",
            "k_mod_missing",
        }
        sec_bm = mod_by_key["k_both_mod"]
        assert sec_bm is not None and sec_bm.doc_id == 102 and sec_bm.text == "New shield text"
        assert sec_bm.rubies == _rubies([(0, "newnote")], "EN")
        assert isinstance(sec_bm.change, qm.ModifiedChange)
        assert sec_bm.change.old_doc_id == 101
        assert sec_bm.change.old_rubies == _rubies([(0, "oldnote")], "EN")
        assert sec_bm.change.diff == compute_diff_blocks(
            "Old shield text", "New shield text", locale="EN"
        )
        assert sec_bm.change.old_text_highlights == []
        assert sec_bm.change.old_ruby_highlights == []

        sec_unch = mod_by_key["k_mod_unchanged"]
        assert sec_unch is not None and sec_unch.text == "Unchanged EN text"
        assert sec_unch.change is None

        sec_add = mod_by_key["k_mod_added"]
        assert sec_add is not None and sec_add.text == "Added EN text"
        assert sec_add.change == qm.AddedChange()

        assert mod_by_key["k_mod_missing"] is None

        add_res = t.search(SearchRequest(locale="CHS", changelog="added", secondary_locale="EN"))
        assert add_res.secondary_locale == "EN" and add_res.total == 1
        add_by_key = {k.text_key: k.secondary for k in add_res.hits[0].keys}
        sec_am = add_by_key["k_add_mod"]
        assert sec_am is not None and isinstance(sec_am.change, qm.ModifiedChange)
        assert sec_am.change.old_doc_id == 105
        assert sec_am.change.diff == compute_diff_blocks(
            "Fallback old EN", "Fallback new EN", locale="EN"
        )
        sec_aa = add_by_key["k_add_add"]
        assert sec_aa is not None and sec_aa.change == qm.AddedChange()

        all_res = t.search(SearchRequest(locale="CHS", changelog="all", secondary_locale="EN"))
        assert all_res.total == 2 and all_res.secondary_locale == "EN"
        all_mod_keys = {k.text_key: k.secondary for k in all_res.hits[0].keys}
        all_add_keys = {k.text_key: k.secondary for k in all_res.hits[1].keys}
        assert all_mod_keys["k_both_mod"] is not None
        assert isinstance(all_mod_keys["k_both_mod"].change, qm.ModifiedChange)
        assert all_add_keys["k_add_add"] is not None
        assert all_add_keys["k_add_add"].change == qm.AddedChange()

        all_q = t.search(
            SearchRequest(query=_ex("护盾"), locale="CHS", changelog="all", secondary_locale="EN")
        )
        assert all_q.total == 2 and all_q.secondary_locale == "EN"
        all_q_by_doc = {h.doc_id: {k.text_key: k.secondary for k in h.keys} for h in all_q.hits}
        assert all_q_by_doc[2] == mod_by_key
        assert all_q_by_doc[3] == add_by_key

        beta_mod = t.search(
            SearchRequest(channel="BETA", locale="CHS", changelog="modified", secondary_locale="EN")
        )
        assert beta_mod.total == 1 and beta_mod.secondary_locale == "EN"
        beta_sec = beta_mod.hits[0].keys[0].secondary
        assert (
            beta_sec is not None and beta_sec.doc_id == 108 and beta_sec.version_spans == "7.2.50"
        )
        assert isinstance(beta_sec.change, qm.ModifiedChange)
        assert beta_sec.change.old_doc_id == 102
        assert beta_sec.change.diff == compute_diff_blocks(
            "New shield text", "Beta shield text", locale="EN"
        )

        dk_mod = t.doc_keys(
            qm.DocKeysRequest(doc_id=2, changelog="modified", old_doc_id=1, secondary_locale="EN")
        )
        assert dk_mod.secondary_locale == "EN" and dk_mod.total == 4
        dk_by_key = {k.text_key: k.secondary for k in dk_mod.keys}
        assert dk_by_key == mod_by_key

        present_keys = ("k_both_mod", "k_mod_unchanged", "k_mod_added")
        dk_plain = t.doc_keys(qm.DocKeysRequest(doc_id=2, secondary_locale="EN"))
        assert dk_plain.secondary_locale == "EN"
        dk_plain_map = {k.text_key: k.secondary for k in dk_plain.keys}
        assert all(
            (sec := dk_plain_map[k]) is not None and sec.change is None for k in present_keys
        )
        assert dk_plain_map["k_mod_missing"] is None

        plain_res = t.search(
            SearchRequest(query=_ex("新护盾描述"), locale="CHS", secondary_locale="EN")
        )
        assert plain_res.total == 1 and plain_res.secondary_locale == "EN"
        plain_map = {k.text_key: k.secondary for k in plain_res.hits[0].keys}
        assert all((sec := plain_map[k]) is not None and sec.change is None for k in present_keys)
        assert plain_map["k_mod_missing"] is None

        hist_res = t.search(
            SearchRequest(
                query=_ex("仅历史中文"), locale="CHS", include_history=True, secondary_locale="EN"
            )
        )
        assert hist_res.total == 1 and hist_res.secondary_locale == "EN"
        assert hist_res.hits[0].keys[0].secondary is None

        lk = t.lookup_key("k_both_mod", locale="CHS", include_history=True, secondary_locale="EN")
        assert [h.doc_id for h in lk.hits] == [2, 1]
        assert lk.hits[0].keys[0].secondary is not None
        assert lk.hits[0].keys[0].secondary.change is None
        assert lk.hits[1].keys[0].secondary is None

        h_single = t.history(locale="CHS", text_source="TextMap", text_key="k_both_mod")
        assert h_single.secondary_locale is None and h_single.secondary_entries == []
        assert [e.doc_id for e in h_single.entries] == [2, 1]

        h_dual = t.history(
            locale="CHS", text_source="TextMap", text_key="k_both_mod", secondary_locale="EN"
        )
        assert h_dual.secondary_locale == "EN"
        assert [e.doc_id for e in h_dual.entries] == [2, 1]
        assert [e.doc_id for e in h_dual.secondary_entries] == [102, 101]
        assert h_dual.secondary_entries[0].diff_from_prev == compute_diff_blocks(
            "Old shield text", "New shield text", locale="EN"
        )
        assert h_dual.secondary_entries[1].diff_from_prev == []
        assert h_dual.secondary_entries[0].rubies == _rubies([(0, "newnote")], "EN")

        h_beta = t.history(
            locale="CHS",
            text_source="TextMap",
            text_key="k_both_mod",
            channel="BETA",
            secondary_locale="EN",
        )
        assert h_beta.secondary_locale == "EN"
        assert [e.doc_id for e in h_beta.entries] == [5, 2, 1]
        assert [e.doc_id for e in h_beta.secondary_entries] == [108, 102, 101]
        assert h_beta.secondary_entries[0].version_spans == "7.2.50"

        h_missing_sec = t.history(
            locale="CHS", text_source="TextMap", text_key="k_mod_missing", secondary_locale="EN"
        )
        assert h_missing_sec.secondary_locale == "EN"
        assert [e.doc_id for e in h_missing_sec.entries] == [2, 1]
        assert h_missing_sec.secondary_entries == []

        rd_rel = t.lookup_key("Book1", locale="CHS", text_source="Readable", secondary_locale="EN")
        assert rd_rel.hits[0].keys[0].readable_title == "正式书名"
        assert rd_rel.hits[0].keys[0].secondary is not None
        assert rd_rel.hits[0].keys[0].secondary.readable_title == "Rel Book Title"

        rd_beta = t.lookup_key(
            "Book1", locale="CHS", text_source="Readable", channel="BETA", secondary_locale="EN"
        )
        assert rd_beta.hits[0].keys[0].readable_title == "测试书名"
        assert rd_beta.hits[0].keys[0].secondary is not None
        assert rd_beta.hits[0].keys[0].secondary.readable_title == "Beta Book Title"

        for call in (
            lambda: t.search(SearchRequest(locale="CHS", secondary_locale="CHS")),
            lambda: t.doc_keys(qm.DocKeysRequest(doc_id=2, locale="CHS", secondary_locale="CHS")),
            lambda: t.doc_keys(qm.DocKeysRequest(doc_id=2, secondary_locale="CHS")),
            lambda: t.lookup_key("k_both_mod", locale="CHS", secondary_locale="CHS"),
            lambda: t.history(
                locale="CHS", text_source="TextMap", text_key="k_both_mod", secondary_locale="CHS"
            ),
        ):
            fx.assert_raises(ValueError, call)


def test_excel_records_search_alignment_and_filtered_diff(
    _rel_beta_searcher: BundleSearcher,
    _large_excel: _LargeExcelFixture,
) -> None:
    ex = _rel_beta_searcher.excel
    listing = ex.list_files(channel="REL", locale="CHS")
    summary_by_name = {item.filename: item for item in listing.files}
    assert _XL in summary_by_name
    xl_sum = summary_by_name[_XL]
    assert xl_sum.record_count > 0
    assert xl_sum.byte_size > 0
    assert xl_sum.first_seen is not None

    recs = ex.get_records(_XL, channel="REL", locale="CHS", secondary_locale="EN", page=1, limit=25)
    assert recs.filename == _XL
    assert recs.total_records == xl_sum.record_count
    assert recs.byte_size == xl_sum.byte_size
    assert recs.first_seen == xl_sum.first_seen
    assert recs.matched_total == recs.total_records
    assert recs.records
    first_rec = recs.records[0]
    assert first_rec.record_index == 1
    assert first_rec.raw_json.strip().startswith("{")
    assert first_rec.text_fields
    first_field = first_rec.text_fields[0]
    assert first_field.field
    assert first_field.line >= first_rec.start_line
    assert first_field.line <= first_rec.end_line

    by_line = ex.get_records(_XL, around_line=first_field.line, limit=1)
    assert by_line.highlight_record_index == first_rec.record_index
    assert by_line.highlight_line == first_field.line
    assert by_line.records[0].record_index == first_rec.record_index

    if first_rec.record_id is not None:
        by_id = ex.get_records(_XL, record_id=f"#{first_rec.record_id}", limit=1)
        assert by_id.highlight_record_index == first_rec.record_index
        assert by_id.records[0].record_id == first_rec.record_id
        by_id_file = ex.get_file(_XL, record_id=first_rec.record_id, align_records=True)
        assert by_id_file.highlight_line == first_rec.start_line
        by_text_id = ex.get_records(_XL, query=first_rec.record_id, scope="text")
        assert by_text_id.matched_total >= 1
        assert by_text_id.records[0].record_id == first_rec.record_id
        by_raw = ex.get_records(_XL, query=first_field.field, scope="raw")
        assert by_raw.matched_total >= 1
        assert by_raw.records[0].matched_raw_lines

    if first_field.text:
        by_text = ex.get_records(_XL, query=first_field.text, scope="text")
        assert by_text.matched_total >= 1
        assert any(r.record_index == first_rec.record_index for r in by_text.records)

    by_key = ex.get_records(_XL, query=first_field.text_key, scope="text")
    assert by_key.matched_total >= 1
    assert by_key.records[0].record_index == first_rec.record_index

    fx.assert_raises(KeyError, ex.get_records, _XL, record_id="999999999")
    fx.assert_raises(KeyError, ex.get_file, _XL, record_id="999999999")
    fx.assert_raises(ValueError, ex.get_records, _XL, query="a", scope="raw")
    fx.assert_raises(ValueError, ex.get_records, _XL, page=0)
    fx.assert_raises(ValueError, ex.get_records, _XL, limit=0)

    large_searcher, _, _ = _large_excel
    aligned = large_searcher.excel.get_file(_LG, around_line=1500, limit=300, align_records=True)
    assert aligned.is_windowed
    assert aligned.highlight_line == 1500
    aligned_lines = aligned.content.splitlines()
    assert aligned_lines[0].lstrip().startswith("{")
    assert aligned_lines[-1].rstrip().rstrip(",").endswith("}")
    aligned_top = large_searcher.excel.get_file(_LG, start_line=3, limit=300, align_records=True)
    assert aligned_top.start_line == 1
    raw_capped = large_searcher.excel.get_records(
        _LG, query="nameTextMapHash", scope="raw", limit=5, max_raw_matches=10
    )
    assert raw_capped.matched_total == 10
    assert raw_capped.matched_capped is True
    assert len(raw_capped.records) == 5
    assert [r.record_index for r in raw_capped.records] == [1, 2, 3, 4, 5]

    cold_p1 = large_searcher.excel.get_records(_LG, page=1, limit=1)
    warm_p2 = large_searcher.excel.get_records(_LG, page=2, limit=1)
    warm_p1 = large_searcher.excel.get_records(_LG, page=1, limit=1)
    assert warm_p1 == cold_p1
    assert len(cold_p1.records) == 1
    assert len(warm_p2.records) == 1
    assert cold_p1.records[0].record_index != warm_p2.records[0].record_index
    target_rid = warm_p2.records[0].record_id
    assert target_rid is not None
    warm_by_id = large_searcher.excel.get_records(_LG, record_id=target_rid, limit=1)
    assert warm_by_id.page == 2
    assert warm_by_id.records[0].record_id == target_rid
    large_searcher.excel.clear_cache()
    reloaded_p2 = large_searcher.excel.get_records(_LG, page=2, limit=1)
    assert reloaded_p2 == warm_p2

    raw_indent = b'[\n  {\n    "id": 1\n  },\n  {\n    "id": 2\n  }\n]\n'
    indent_matches, indent_capped = xl_loc.search_raw_excel_records(raw_indent, "  {")
    assert indent_capped is False and len(indent_matches) == 2

    hash_lines = [
        "[",
        "  {",
        '    "AFKODLCOKMD": 123456,',
        '    "realId": 10',
        "  },",
        "  {",
        '    "AFKODLCOKMD": 654321,',
        '    "realId": 20',
        "  }",
        "]",
    ]
    roots = xl_loc.extract_hash_root_fields(hash_lines, [(3, "123456"), (7, "654321")])
    assert roots == {"AFKODLCOKMD"}
    detected_id, resolved_ids, _ = xl_loc.resolve_record_ids(
        [{"AFKODLCOKMD": 123456, "realId": 10}, {"AFKODLCOKMD": 654321, "realId": 20}],
        hash_roots=roots,
    )
    assert detected_id == "realId" and resolved_ids == ["10", "20"]

    cl = ex.changelog(channel="REL", locale="CHS")
    if cl.entries:
        diff_name = cl.entries[0].filename
        full_diff = ex.get_diff(diff_name, channel="REL", locale="CHS", secondary_locale="EN")
        assert full_diff.total_records == len(full_diff.records)
        assert full_diff.counts.change_kind in ("added", "modified")
        paged_diff = ex.get_diff(diff_name, channel="REL", locale="CHS", limit=1, offset=0)
        assert paged_diff.total_records == full_diff.total_records
        assert len(paged_diff.records) == min(1, full_diff.total_records)
        if full_diff.field_summaries:
            target_field = full_diff.field_summaries[0].field
            by_field = ex.get_diff(diff_name, channel="REL", locale="CHS", field=target_field)
            assert by_field.total_records >= 1
            assert all(
                any(
                    f.field == target_field and not isinstance(f, qm.UnchangedExcelField)
                    for f in rec.fields
                )
                for rec in by_field.records
            )
        if full_diff.records and full_diff.records[0].record_id is not None:
            rid = full_diff.records[0].record_id
            by_q = ex.get_diff(diff_name, channel="REL", locale="CHS", query=rid)
            assert by_q.total_records >= 1
            assert any(rec.record_id == rid for rec in by_q.records)


def test_excel_records_skips_textless_records_unless_jumped_or_raw_searched(
    tmp_path: Path,
) -> None:
    raw_lines = [
        "[",
        "  {",
        '    "id": 100,',
        '    "num": 1',
        "  },",
        "  {",
        '    "id": 200,',
        '    "nameTextMapHash": 1001',
        "  },",
        "  {",
        '    "id": 300,',
        '    "num": 2',
        "  },",
        "  {",
        '    "id": 400,',
        '    "nameTextMapHash": 1002',
        "  }",
        "]",
    ]
    raw_bytes = ("\n".join(raw_lines) + "\n").encode("utf-8")
    line_hashes = [(8, "1001"), (16, "1002")]
    dts = [_dt(1, "苹果", loc="CHS"), _dt(2, "日落果", loc="CHS")]
    trs = [_tr(1, "1001", loc="CHS"), _tr(2, "1002", loc="CHS")]
    ef = [
        bm.ExcelFileRow(
            file_id=1,
            filename="MixedExcelConfigData",
            in_rel=True,
            in_beta=False,
            line_count_rel=len(raw_lines),
            hash_count_rel=2,
            record_count_rel=4,
            byte_size_rel=len(raw_bytes),
        )
    ]
    ec = [
        bm.ExcelFileContentRow(
            filename="MixedExcelConfigData",
            channel="REL",
            line_count=len(raw_lines),
            byte_size=len(raw_bytes),
            content_zstd=xl_loc.compress_excel_bytes(raw_bytes),
            line_hashes_zstd=xl_loc.encode_line_hashes(line_hashes),
        )
    ]
    bundle_dir = tmp_path / "mixed_excel_bundle"
    _quick_bundle(bundle_dir, ("1.0",), dts, trs, ef=ef, ec=ec)
    with BundleSearcher(bundle_dir, manifest_sha256=None) as searcher:
        ex = searcher.excel
        browse = ex.get_records(
            "MixedExcelConfigData", channel="REL", locale="CHS", page=1, limit=25
        )
        assert browse.total_records == 4
        assert browse.matched_total == 2
        assert [r.record_id for r in browse.records] == ["200", "400"]

        jumped_localized = ex.get_records(
            "MixedExcelConfigData", channel="REL", locale="CHS", record_id="400", limit=1
        )
        assert jumped_localized.page == 2
        assert jumped_localized.matched_total == 2
        assert jumped_localized.highlight_record_index == 4
        assert [r.record_id for r in jumped_localized.records] == ["400"]

        jumped_textless = ex.get_records(
            "MixedExcelConfigData", channel="REL", locale="CHS", record_id="100", limit=25
        )
        assert jumped_textless.page == 1
        assert jumped_textless.matched_total == 1
        assert jumped_textless.highlight_record_index == 1
        assert [r.record_id for r in jumped_textless.records] == ["100"]
        assert jumped_textless.records[0].text_fields == []

        raw_hit = ex.get_records(
            "MixedExcelConfigData", channel="REL", locale="CHS", query="300", scope="raw"
        )
        assert raw_hit.matched_total == 1
        assert raw_hit.records[0].record_id == "300"
