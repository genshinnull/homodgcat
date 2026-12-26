from __future__ import annotations

import contextlib
import itertools
import sqlite3
from array import array
from collections import defaultdict
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from operator import attrgetter
from pathlib import Path
from typing import Final, cast

import msgspec

from homodgcat.bundle import models as bm
from homodgcat.core.codec import encode_msgpack, staging_path
from homodgcat.core.diff import compute_diff_blocks, encode_diff_json
from homodgcat.core.resources import detect_memory_bytes, resolve_build_concurrency
from homodgcat.core.tokenize import normalize_for_search
from homodgcat.core.types import CHANNELS, Channel, Locale
from homodgcat.dialogue.models import (
    CollectionSpeakerCountRecord,
    ConversationRecord,
    DialogueBuildResult,
    DialogueChangelogLineRecord,
    DialogueChangelogSpeakerRecord,
    DialogueLineRecord,
    DialogueVoiceEntry,
    SpeakerRecord,
)
from homodgcat.pipeline.schema_sql import INDEXES_DDL, TABLES_DDL

type _SqlValue = int | str | bytes | None
type _SqlRow = tuple[_SqlValue, ...]
type _DialogueLookup = tuple[
    dict[str, int], set[tuple[str, int]], dict[str, int], set[tuple[str, int]]
]
type _DialogueInput = Mapping[Channel, DialogueBuildResult] | DialogueBuildResult | None
type _ConvHeader = tuple[
    str, str, int | None, str, int | None, str | None, int, int, str | None, str, str, int, str
]
type _LinePayload = tuple[
    str,
    int,
    int,
    str,
    int | None,
    int | None,
    int | None,
    int | None,
    int | None,
    str | None,
    str | None,
    int,
    str,
]
type _SpeakerMetricRow = CollectionSpeakerCountRecord | DialogueChangelogSpeakerRecord

_MAX_MULTI_INSERT_ROWS: Final = 2_000
_SQLITE_MAX_VARS: Final = 30_000
_SQLITE_STAGING_CACHE_KB: Final = -1_048_576
_SQLITE_INDEX_CACHE_KB: Final = -8_192
_SQLITE_VACUUM_MEM_CACHE_KB: Final = -524_288
_SQLITE_VACUUM_MEM_THRESHOLD_BYTES: Final = 16 * 1024 * 1024 * 1024
_SQLITE_MMAP_BYTES: Final = 1_073_741_824
_JSON_ENCODER: Final = msgspec.json.Encoder()
_EMPTY_LOOKUP: Final[_DialogueLookup] = ({}, set(), {}, set())
_EMPTY_REC_SHARD: Final = encode_msgpack((b"", []))
_EXHAUSTED_DOC_ID: Final = 1 << 63


@dataclass(slots=True)
class PreparedTextWriteData:
    excel_file_tuples: list[_SqlRow]
    ref_tuples: list[tuple[str, int, int, int, int, int, int, int]]
    content_tuples: list[_SqlRow]
    diff_tuples: list[_SqlRow]
    ordered_records: list[bm.TextRecordRow]
    ordered_spans: list[tuple[str, str, int]]
    span_nested_ids: dict[str, dict[str, int]]
    ref_kinds: bytearray | None


@dataclass(slots=True)
class PreparedDialogueWriteData:
    by_channel: dict[Channel, DialogueBuildResult]
    speaker_rows: list[_SqlRow]
    speaker_maps: dict[Channel, dict[int, int]]
    unified_convs: list[tuple[int, _ConvHeader, int]]
    conv_in_beta: bytearray
    unified_lines: list[tuple[int, int, _LinePayload, int]]
    line_in_beta: bytearray
    remapped_changelog_lines: dict[Channel, list[DialogueChangelogLineRecord]]
    ordered_role_types: list[tuple[str, int]]
    role_type_ids: dict[str, int]


@dataclass(slots=True)
class _RecShardBuf:
    targets: Sequence[tuple[int, int, Path]]
    idx: int = 0
    lo: int = _EXHAUSTED_DOC_ID
    hi: int = _EXHAUSTED_DOC_ID
    u64: array[int] = field(default_factory=lambda: array("Q"))
    ex: list[tuple[int, str]] = field(default_factory=list)
    u64_append: Callable[[int], None] = field(init=False)
    ex_append: Callable[[tuple[int, str]], None] = field(init=False)

    def __post_init__(self) -> None:
        self.u64_append = self.u64.append
        self.ex_append = self.ex.append
        if self.targets:
            self.lo, self.hi = self.targets[0][0], self.targets[0][1]

    def _flush(self) -> None:
        path = self.targets[self.idx][2]
        if self.u64:
            path.write_bytes(encode_msgpack((self.u64.tobytes(), self.ex)))
            del self.u64[:]
            self.ex.clear()
        else:
            path.write_bytes(_EMPTY_REC_SHARD)

    def advance(self, doc_id: int) -> bool:
        while self.idx < len(self.targets) and doc_id >= self.hi:
            self._flush()
            self.idx += 1
            if self.idx < len(self.targets):
                self.lo, self.hi = self.targets[self.idx][0], self.targets[self.idx][1]
            else:
                self.lo = self.hi = _EXHAUSTED_DOC_ID
        return doc_id >= self.lo

    def finish(self) -> None:
        while self.idx < len(self.targets):
            self._flush()
            self.idx += 1
        self.lo = self.hi = _EXHAUSTED_DOC_ID


def normalize_dialogue_input(dialogue: _DialogueInput) -> dict[Channel, DialogueBuildResult]:
    if dialogue is None:
        return {}
    if isinstance(dialogue, DialogueBuildResult):
        return {"REL": dialogue}
    return {ch: dialogue[ch] for ch in CHANNELS if ch in dialogue}


def check_locale_source_error(table: str, locale: str, source: str) -> sqlite3.IntegrityError:
    return sqlite3.IntegrityError(
        f"CHECK constraint failed for {table}: locale={locale!r}, source={source!r}"
    )


def _norm_pair(chs: str, en: str) -> tuple[str, str, str, str]:
    return (
        chs,
        en,
        normalize_for_search(chs) if chs else "",
        normalize_for_search(en) if en else "",
    )


def _compact_next_json(next_json: str, nid: int) -> str:
    return (
        "+"
        if len(next_json) > 2 and "," not in next_json and next_json == f"[{nid + 1}]"
        else next_json
    )


def _remap_variants(variants: Sequence[bm.SpeakerVariantCount], smap: Mapping[int, int]) -> str:
    if not variants:
        return ""
    remapped = [
        bm.SpeakerVariantCount(speaker_id=smap[x.speaker_id], line_count=x.line_count)
        for x in variants
    ]
    remapped.sort(key=lambda x: (-x.line_count, x.speaker_id))
    return bm.encode_speaker_variants(remapped)


def _astuple(item: msgspec.Struct) -> _SqlRow:
    return cast("_SqlRow", msgspec.structs.astuple(item))


def _set_pragmas(conn: sqlite3.Connection, *pragmas: str) -> None:
    for pragma in pragmas:
        conn.execute(f"PRAGMA {pragma}")


@contextlib.contextmanager
def _transaction(conn: sqlite3.Connection) -> Generator[None]:
    conn.execute("BEGIN")
    try:
        yield
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def _insert_rows(
    conn: sqlite3.Connection, table: str, rows: Iterable[_SqlRow], *, bulk: bool = False
) -> None:
    row_iter = iter(rows)
    if (first := next(row_iter, None)) is None:
        return
    cols = len(first)
    all_rows = itertools.chain((first,), row_iter)
    ph = f"({','.join('?' * cols)})"
    prefix = f"INSERT INTO {table} VALUES "
    if not bulk:
        conn.executemany(prefix + ph, all_rows)
        return
    batch_rows = max(1, min(_MAX_MULTI_INSERT_ROWS, _SQLITE_MAX_VARS // cols))
    full_len = batch_rows * cols
    rem: list[_SqlValue] = []

    def _full_chunks() -> Iterator[list[_SqlValue]]:
        for batch in itertools.batched(all_rows, batch_rows, strict=False):
            flat = list(itertools.chain.from_iterable(batch))
            if len(flat) == full_len:
                yield flat
            else:
                rem.extend(flat)

    conn.executemany(prefix + ",".join([ph] * batch_rows), _full_chunks())
    if rem:
        conn.execute(prefix + ",".join([ph] * (len(rem) // cols)), rem)


def open_sqlite_staging(target_path: Path) -> tuple[sqlite3.Connection, Path]:
    target_path = Path(target_path)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = staging_path(target_path)
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(str(tmp_path), isolation_level=None)
        _set_pragmas(
            conn,
            "page_size = 8192",
            "synchronous = OFF",
            "journal_mode = OFF",
            "temp_store = MEMORY",
            f"cache_size = {_SQLITE_STAGING_CACHE_KB}",
            "locking_mode = EXCLUSIVE",
            "foreign_keys = OFF",
        )
        for ddl in TABLES_DDL:
            conn.execute(ddl)
        return conn, tmp_path
    except BaseException:
        if conn is not None:
            conn.close()
        tmp_path.unlink(missing_ok=True)
        raise


def _prepare_excel_data(
    excel_files: Iterable[bm.ExcelFileRow],
    excel_refs: Iterable[bm.ExcelRefRow],
    excel_file_contents: Iterable[bm.ExcelFileContentRow],
    excel_diffs: Iterable[bm.ExcelDiffRow],
    dlg_keys: Mapping[Channel, set[str]],
    *,
    collect_excel_keys: bool = False,
) -> tuple[
    list[_SqlRow],
    list[tuple[str, int, int, int, int, int, int, int]],
    list[_SqlRow],
    list[_SqlRow],
    set[str],
    set[str],
]:
    file_list, raw_refs = list(excel_files), list(excel_refs)
    fid_map = {ef.filename: ef.file_id for ef in file_list}
    rel_dlg, beta_dlg = dlg_keys.get("REL", set()), dlg_keys.get("BETA", set())
    pruned_rel = bool(rel_dlg) and any(r.in_rel and r.text_key in rel_dlg for r in raw_refs)
    pruned_beta = bool(beta_dlg) and any(r.in_beta and r.text_key in beta_dlg for r in raw_refs)
    pruned_any = pruned_rel or pruned_beta

    rel_cnts: dict[int, int] = {}
    beta_cnts: dict[int, int] = {}
    ex_rel: set[str] = set()
    ex_beta: set[str] = set()
    fid_get, rel_has, beta_has = fid_map.__getitem__, rel_dlg.__contains__, beta_dlg.__contains__
    ref_tuples: list[tuple[str, int, int, int, int, int, int, int]] = []
    for ref in raw_refs:
        tk, fid = ref.text_key, fid_get(ref.filename)
        in_r = ref.in_rel and (not pruned_rel or not rel_has(tk))
        in_b = ref.in_beta and (not pruned_beta or not beta_has(tk))
        if pruned_any and not in_r and not in_b:
            continue
        if in_r:
            rel_cnts[fid] = rel_cnts.get(fid, 0) + 1
            if collect_excel_keys:
                ex_rel.add(tk)
        if in_b:
            beta_cnts[fid] = beta_cnts.get(fid, 0) + 1
            if collect_excel_keys:
                ex_beta.add(tk)
        kr, kb = in_r or not pruned_rel, in_b or not pruned_beta
        ref_tuples.append(
            (
                tk,
                fid,
                int(in_r),
                int(in_b),
                ref.first_line_rel if kr else 0,
                ref.match_count_rel if kr else 0,
                ref.first_line_beta if kb else 0,
                ref.match_count_beta if kb else 0,
            )
        )
    ref_tuples.sort()

    rel_ids, beta_ids = set(rel_cnts), set(beta_cnts)
    pruned_names: dict[Channel, set[str]] = {
        "REL": {f.filename for f in file_list if f.in_rel and f.file_id not in rel_ids}
        if pruned_rel
        else set(),
        "BETA": {f.filename for f in file_list if f.in_beta and f.file_id not in beta_ids}
        if pruned_beta
        else set(),
    }
    file_tuples: list[_SqlRow] = []
    for ef in file_list:
        fid = ef.file_id
        in_r = (fid in rel_ids) if pruned_any else ef.in_rel
        in_b = (fid in beta_ids) if pruned_any else ef.in_beta
        if pruned_any and not in_r and not in_b:
            continue
        kr, kb = in_r or not pruned_any, in_b or not pruned_any
        file_tuples.append(
            (
                fid,
                ef.filename,
                ef.filename.casefold(),
                ef.first_seen_code,
                int(in_r),
                int(in_b),
                ef.line_count_rel if kr else 0,
                ef.line_count_beta if kb else 0,
                rel_cnts.get(fid, 0) if pruned_any else ef.hash_count_rel,
                beta_cnts.get(fid, 0) if pruned_any else ef.hash_count_beta,
                ef.record_count_rel if kr else 0,
                ef.record_count_beta if kb else 0,
                ef.byte_size_rel if kr else 0,
                ef.byte_size_beta if kb else 0,
            )
        )
    content_tuples: list[_SqlRow] = [
        (fid, str(c.channel), c.content_zstd, c.line_hashes_zstd)
        for c in excel_file_contents
        if (fid := fid_map.get(c.filename)) is not None
        and (not pruned_any or fid in (rel_ids if c.channel == "REL" else beta_ids))
    ]
    loc_code = bm.LOCALE_TO_CODE
    diff_tuples: list[_SqlRow] = [
        (d.channel, loc_code[d.locale], *_astuple(d)[2:])
        for d in excel_diffs
        if d.filename not in pruned_names[d.channel]
    ]
    return file_tuples, ref_tuples, content_tuples, diff_tuples, ex_rel, ex_beta


def _build_dialogue_lookups(
    lines: Iterable[tuple[int, int, str, int | None, int | None]], *, need_pairs: bool
) -> tuple[dict[Channel, set[str]], dict[Channel, _DialogueLookup]]:
    rk: set[str] = set()
    bk: set[str] = set()
    rc_p: dict[str, int] = {}
    rc_e: set[tuple[str, int]] = set()
    re_p: dict[str, int] = {}
    re_e: set[tuple[str, int]] = set()
    bc_p: dict[str, int] = {}
    bc_e: set[tuple[str, int]] = set()
    be_p: dict[str, int] = {}
    be_e: set[tuple[str, int]] = set()
    rk_add, bk_add = rk.add, bk.add
    if need_pairs:
        rc_sd, rc_ea, re_sd, re_ea = rc_p.setdefault, rc_e.add, re_p.setdefault, re_e.add
        bc_sd, bc_ea, be_sd, be_ea = bc_p.setdefault, bc_e.add, be_p.setdefault, be_e.add
        for in_r, in_b, tk, dc, de in lines:
            if in_r:
                rk_add(tk)
                if dc is not None and rc_sd(tk, dc) != dc:
                    rc_ea((tk, dc))
                if de is not None and re_sd(tk, de) != de:
                    re_ea((tk, de))
            if in_b:
                bk_add(tk)
                if dc is not None and bc_sd(tk, dc) != dc:
                    bc_ea((tk, dc))
                if de is not None and be_sd(tk, de) != de:
                    be_ea((tk, de))
    else:
        for in_r, in_b, tk, _, _ in lines:
            if in_r:
                rk_add(tk)
            if in_b:
                bk_add(tk)
    return (
        {"REL": rk, "BETA": bk},
        {"REL": (rc_p, rc_e, re_p, re_e), "BETA": (bc_p, bc_e, be_p, be_e)},
    )


def _prepare_records_and_ref_kinds(
    records: Iterable[bm.TextRecordRow],
    populate: bool,
    dialogue_lookups: Mapping[Channel, _DialogueLookup],
    excel_keys: tuple[set[str], set[str]],
    rec_shard_targets: Mapping[Locale, Sequence[tuple[int, int, Path]]] | None = None,
) -> tuple[
    list[bm.TextRecordRow], list[tuple[str, str, int]], dict[str, dict[str, int]], bytearray | None
]:
    ordered = sorted(records, key=attrgetter("doc_id"))
    span_counts: dict[str, dict[str, int]] = {}
    nested_get = span_counts.get
    loc_get, src_get = bm.LOCALE_TO_CODE.get, bm.TEXT_SOURCE_TO_CODE.get
    src_tm = bm.TEXT_SOURCE_TEXTMAP
    rk_o, rk_n, rk_e, rk_d = (
        bm.REF_KIND_OTHER,
        bm.REF_KIND_NONE,
        bm.REF_KIND_EXCEL,
        bm.REF_KIND_DIALOGUE,
    )
    def_rk = rk_o | (rk_o << 3)
    ref_kinds = bytearray(len(ordered)) if populate else None
    bufs = (
        (
            _RecShardBuf(list(rec_shard_targets.get("CHS", ()))),
            _RecShardBuf(list(rec_shard_targets.get("EN", ()))),
        )
        if rec_shard_targets is not None
        else ()
    )
    rc_p, rc_e, re_p, re_e = dialogue_lookups.get("REL", _EMPTY_LOOKUP)
    bc_p, bc_e, be_p, be_e = dialogue_lookups.get("BETA", _EMPTY_LOOKUP)
    rel_p, rel_e, rel_he = (rc_p.get, re_p.get), (rc_e, re_e), (bool(rc_e), bool(re_e))
    beta_p, beta_e, beta_he = (bc_p.get, be_p.get), (bc_e, be_e), (bool(bc_e), bool(be_e))
    in_rel_ex, in_beta_ex = excel_keys[0].__contains__, excel_keys[1].__contains__

    for idx, rec in enumerate(ordered):
        sr, sa = rec.spans_rel, rec.spans_all
        if (inner := nested_get(sr)) is None:
            span_counts[sr] = {sa: 1}
        else:
            inner[sa] = inner.get(sa, 0) + 1
        if (lc := loc_get(rec.locale)) is None or (sc := src_get(rec.text_source)) is None:
            raise check_locale_source_error("text_records", rec.locale, rec.text_source)
        did, in_r, in_b = rec.doc_id, rec.in_latest_rel, rec.in_latest_beta
        ex_key: str | None = None
        if ref_kinds is not None:
            rkr = rkb = rk_o
            if sc == src_tm and (in_r or in_b):
                tk = rec.text_key
                if in_r:
                    if rel_p[lc](tk) == did or (rel_he[lc] and (tk, did) in rel_e[lc]):
                        rkr = rk_d
                    elif in_rel_ex(tk):
                        rkr, ex_key = rk_e, tk
                    else:
                        rkr = rk_n
                if in_b:
                    if beta_p[lc](tk) == did or (beta_he[lc] and (tk, did) in beta_e[lc]):
                        rkb = rk_d
                    elif in_beta_ex(tk):
                        rkb, ex_key = rk_e, tk
                    else:
                        rkb = rk_n
            rk_byte = rkr | (rkb << 3)
            ref_kinds[idx] = rk_byte
        else:
            rk_byte = def_rk
        if bufs:
            buf = bufs[lc]
            if did >= buf.lo and (did < buf.hi or buf.advance(did)):
                if ex_key is not None:
                    buf.ex_append((len(buf.u64) >> 1, ex_key))
                u64_app = buf.u64_append
                u64_app(did)
                u64_app(
                    (rec.pair_first_seen_code << 9)
                    | (1 if in_r else 0)
                    | (2 if in_b else 0)
                    | (4 if rec.has_rel else 0)
                    | (rk_byte << 3)
                )
    for buf in bufs:
        buf.finish()

    ord_spans = sorted(
        ((sr, sa, c) for sr, inner in span_counts.items() for sa, c in inner.items()),
        key=lambda x: (-x[2], x[0], x[1]),
    )
    span_ids: dict[str, dict[str, int]] = {}
    for idx, (sr, sa, _) in enumerate(ord_spans, start=1):
        span_ids.setdefault(sr, {})[sa] = idx
    return ordered, ord_spans, span_ids, ref_kinds


def prepare_text_write_data(
    *,
    text_records: Iterable[bm.TextRecordRow],
    excel_files: Iterable[bm.ExcelFileRow],
    excel_refs: Iterable[bm.ExcelRefRow],
    excel_file_contents: Iterable[bm.ExcelFileContentRow] = (),
    excel_diffs: Iterable[bm.ExcelDiffRow] = (),
    dialogue_result: _DialogueInput = None,
    populate_ref_kinds: bool | None = None,
    prepared_dialogue: PreparedDialogueWriteData | None = None,
    rec_shard_targets: Mapping[Locale, Sequence[tuple[int, int, Path]]] | None = None,
) -> PreparedTextWriteData:
    if prepared_dialogue is not None:
        populate = True if populate_ref_kinds is None else populate_ref_kinds
        line_iter: Iterable[tuple[int, int, str, int | None, int | None]] = (
            (ir, ib, p[3], p[4], p[5])
            for (_, _, p, ir), ib in zip(
                prepared_dialogue.unified_lines, prepared_dialogue.line_in_beta, strict=True
            )
        )
    else:
        by_ch = normalize_dialogue_input(dialogue_result)
        populate = bool(by_ch) if populate_ref_kinds is None else populate_ref_kinds
        line_iter = (
            (
                1 if ch == "REL" else 0,
                1 if ch == "BETA" else 0,
                ln.text_key,
                ln.doc_id_chs,
                ln.doc_id_en,
            )
            for ch in CHANNELS
            if (res := by_ch.get(ch)) is not None
            for ln in res.dialogue_lines
        )
    dlg_keys, dlg_lookups = _build_dialogue_lookups(line_iter, need_pairs=populate)
    ef_t, ref_t, cnt_t, diff_t, ex_r, ex_b = _prepare_excel_data(
        excel_files,
        excel_refs,
        excel_file_contents,
        excel_diffs,
        dlg_keys,
        collect_excel_keys=populate,
    )
    for k in dlg_keys.values():
        k.clear()
    ord_recs, ord_spans, span_ids, ref_kinds = _prepare_records_and_ref_kinds(
        text_records, populate, dlg_lookups, (ex_r, ex_b), rec_shard_targets=rec_shard_targets
    )
    for lk in dlg_lookups.values():
        for b in lk:
            b.clear()
    ex_r.clear()
    ex_b.clear()
    return PreparedTextWriteData(
        ef_t, ref_t, cnt_t, diff_t, ord_recs, ord_spans, span_ids, ref_kinds
    )


def _iter_distinct_text_rows(distinct_texts: Iterable[bm.DistinctTextRow]) -> Iterator[_SqlRow]:
    loc_get, src_get = bm.LOCALE_TO_CODE.get, bm.TEXT_SOURCE_TO_CODE.get
    for r in distinct_texts:
        if (lc := loc_get(r.locale)) is None or (sc := src_get(r.text_source)) is None:
            raise check_locale_source_error("distinct_texts", r.locale, r.text_source)
        yield (
            r.doc_id,
            lc,
            sc,
            r.text,
            r.ruby_json,
            r.value_first_seen_code,
            r.in_latest_rel,
            r.in_latest_beta,
            r.has_rel,
        )


def _backfill_changelog_diffs(conn: sqlite3.Connection) -> None:
    rows = conn.execute(
        "SELECT c.channel, c.locale, c.text_source, c.text_key, c.old_doc_id, c.new_doc_id, "
        "od.text, nd.text FROM changelog_entries c "
        "JOIN distinct_texts od ON od.doc_id = c.old_doc_id "
        "JOIN distinct_texts nd ON nd.doc_id = c.new_doc_id "
        "WHERE c.change_kind = 'modified' AND c.diff_json = ''"
    ).fetchall()
    cache: dict[tuple[int, int, int], str] = {}
    updates: list[tuple[str, str, int, int, str]] = []
    for ch, loc, src, tk, old_id, new_id, old_txt, new_txt in rows:
        lc, sc = int(loc), int(src)
        ck = (lc, int(old_id), int(new_id))
        if (enc := cache.get(ck)) is None:
            enc = cache[ck] = encode_diff_json(
                compute_diff_blocks(str(old_txt), str(new_txt), locale=bm.CODE_TO_LOCALE[lc])
            )
        updates.append((enc, str(ch), lc, sc, str(tk)))
    if updates:
        conn.executemany(
            "UPDATE changelog_entries SET diff_json = ? "
            "WHERE channel = ? AND locale = ? AND text_source = ? AND text_key = ?",
            updates,
        )


def write_text_tables(
    conn: sqlite3.Connection,
    *,
    versions: Iterable[bm.VersionRow],
    distinct_texts: Iterable[bm.DistinctTextRow],
    text_records: Iterable[bm.TextRecordRow],
    readable_titles: Iterable[bm.ReadableTitleRow],
    excel_files: Iterable[bm.ExcelFileRow],
    excel_refs: Iterable[bm.ExcelRefRow],
    changelog_entries: Iterable[bm.ChangelogEntryRow],
    excel_file_contents: Iterable[bm.ExcelFileContentRow] = (),
    excel_diffs: Iterable[bm.ExcelDiffRow] = (),
    dialogue_result: _DialogueInput = None,
    populate_ref_kinds: bool | None = None,
    prepared: PreparedTextWriteData | None = None,
) -> None:
    prep = (
        prepared
        if prepared is not None
        else prepare_text_write_data(
            text_records=text_records,
            excel_files=excel_files,
            excel_refs=excel_refs,
            excel_file_contents=excel_file_contents,
            excel_diffs=excel_diffs,
            dialogue_result=dialogue_result,
            populate_ref_kinds=populate_ref_kinds,
        )
    )
    loc_c, src_c = bm.LOCALE_TO_CODE, bm.TEXT_SOURCE_TO_CODE
    with _transaction(conn):
        _insert_rows(conn, "versions", map(_astuple, versions))
        conn.execute("PRAGMA ignore_check_constraints = ON")
        try:
            _insert_rows(
                conn, "distinct_texts", _iter_distinct_text_rows(distinct_texts), bulk=True
            )
            _insert_rows(
                conn,
                "version_spans",
                ((i, sr, sa) for i, (sr, sa, _) in enumerate(prep.ordered_spans, start=1)),
                bulk=True,
            )
            lg, sg, spg = loc_c.__getitem__, src_c.__getitem__, prep.span_nested_ids.__getitem__
            rks: Iterable[int] = (
                prep.ref_kinds
                if prep.ref_kinds is not None
                else itertools.repeat(
                    bm.REF_KIND_OTHER | (bm.REF_KIND_OTHER << 3), len(prep.ordered_records)
                )
            )
            _insert_rows(
                conn,
                "text_records",
                (
                    (
                        r.doc_id,
                        lg(r.locale),
                        sg(r.text_source),
                        r.text_key,
                        r.pair_first_seen_code,
                        spg(r.spans_rel)[r.spans_all],
                        r.in_latest_rel,
                        r.in_latest_beta,
                        r.has_rel,
                        rk & 7,
                        rk >> 3,
                    )
                    for r, rk in zip(prep.ordered_records, rks, strict=True)
                ),
                bulk=True,
            )
        finally:
            conn.execute("PRAGMA ignore_check_constraints = OFF")
        prep.ordered_records.clear()
        prep.ordered_spans.clear()
        prep.span_nested_ids.clear()
        if prep.ref_kinds is not None:
            prep.ref_kinds.clear()
        for tbl, rows, bulk in (
            ("excel_files", prep.excel_file_tuples, False),
            ("text_excel_refs", prep.ref_tuples, True),
            ("excel_file_contents", prep.content_tuples, False),
            ("excel_changelogs", prep.diff_tuples, False),
        ):
            _insert_rows(conn, tbl, rows, bulk=bulk)
            rows.clear()
        _insert_rows(
            conn,
            "readable_titles",
            (
                (r.text_key, loc_c[r.locale], r.title_rel, r.title_beta, r.in_rel, r.in_beta)
                for r in sorted(readable_titles, key=lambda x: (x.text_key, loc_c[x.locale]))
            ),
        )
        ord_cl = sorted(
            changelog_entries,
            key=lambda x: (x.channel, loc_c[x.locale], src_c[x.text_source], x.text_key),
        )
        _insert_rows(
            conn,
            "changelog_entries",
            ((e.channel, loc_c[e.locale], src_c[e.text_source], *_astuple(e)[3:]) for e in ord_cl),
            bulk=True,
        )
        if any(
            e.change_kind == "modified" and not e.diff_json and e.old_doc_id is not None
            for e in ord_cl
        ):
            _backfill_changelog_diffs(conn)


def _merge_speakers(
    by_ch: Mapping[Channel, DialogueBuildResult],
) -> tuple[list[_SqlRow], dict[Channel, dict[int, int]]]:
    encode = _JSON_ENCODER.encode
    per_key: dict[tuple[str, str], dict[Channel, SpeakerRecord]] = {}
    for ch in CHANNELS:
        if (res := by_ch.get(ch)) is None:
            continue
        for spk in sorted(res.speakers, key=lambda s: (s.speaker_id, s.name_chs, s.name_en)):
            per_key.setdefault((spk.name_chs, spk.name_en), {})[ch] = spk
    rows: list[_SqlRow] = []
    smaps: dict[Channel, dict[int, int]] = {ch: {} for ch in by_ch}
    for uid, (key, entry) in enumerate(per_key.items(), start=1):
        pair = (entry.get("REL"), entry.get("BETA"))
        for ch, spk in zip(CHANNELS, pair, strict=True):
            if spk is not None:
                smaps[ch][spk.speaker_id] = uid
        rows.append(
            (
                uid,
                *_norm_pair(*key),
                *(
                    int(bool(s and (s.line_count or s.override_line_count or s.title_line_count)))
                    for s in pair
                ),
                *(encode(s.talk_role_types).decode() if s is not None else "[]" for s in pair),
                *(encode(s.talk_role_ids).decode() if s is not None else "[]" for s in pair),
                *(s.line_count if s is not None else 0 for s in pair),
                *(s.override_line_count if s is not None else 0 for s in pair),
                *(s.title_line_count if s is not None else 0 for s in pair),
            )
        )
    return rows, smaps


def _conv_header(c: ConversationRecord) -> _ConvHeader:
    return (
        c.conv_key,
        c.collection_id,
        c.subquest_id,
        c.source_kind,
        c.talk_id,
        c.talk_type,
        c.seq_idx,
        c.line_count,
        c.origin_kind,
        c.origin_label_chs,
        c.origin_label_en,
        int(c.has_dialog_chains),
        c.conds_json,
    )


def _line_payload(ln: DialogueLineRecord, smap: Mapping[int, int]) -> _LinePayload:
    return (
        ln.collection_id,
        ln.seq_idx,
        ln.dialog_node_id,
        ln.text_key,
        ln.doc_id_chs,
        ln.doc_id_en,
        smap[ln.speaker_id] if ln.speaker_id is not None else None,
        smap[ln.override_speaker_id] if ln.override_speaker_id is not None else None,
        smap[ln.title_speaker_id] if ln.title_speaker_id is not None else None,
        ln.talk_role_type,
        ln.talk_role_id,
        int(ln.is_choice),
        _compact_next_json(ln.next_dialog_ids_json, ln.dialog_node_id),
    )


def _sorted_unique_voice_entries(entries: Sequence[DialogueVoiceEntry]) -> list[DialogueVoiceEntry]:
    if len(entries) <= 1:
        return list(entries)
    prev = (entries[0].source_ns, entries[0].dialog_node_id)
    for e in entries[1:]:
        cur = (e.source_ns, e.dialog_node_id)
        if cur <= prev:
            dedup = {(x.source_ns, x.dialog_node_id): x for x in entries}
            return [dedup[k] for k in sorted(dedup)]
        prev = cur
    return list(entries)


def _emit_voice_refs(entry: DialogueVoiceEntry, in_rel: int, in_beta: int) -> Iterator[_SqlRow]:
    ns, nid = entry.source_ns, entry.dialog_node_id
    for idx, ref in enumerate(entry.refs):
        yield (ns, nid, idx, ref.source_file, ref.gender, in_rel, in_beta)


def _iter_voice_ref_rows(
    rel_entries: Sequence[DialogueVoiceEntry], beta_entries: Sequence[DialogueVoiceEntry] | None
) -> Iterator[_SqlRow]:
    if not rel_entries and not beta_entries:
        return
    rel_list = _sorted_unique_voice_entries(rel_entries)
    if beta_entries is None:
        for e in rel_list:
            yield from _emit_voice_refs(e, 1, 0)
        return
    beta_list = _sorted_unique_voice_entries(beta_entries)
    i = j = 0
    nr, nb = len(rel_list), len(beta_list)
    while i < nr or j < nb:
        rk = (rel_list[i].source_ns, rel_list[i].dialog_node_id) if i < nr else None
        bk = (beta_list[j].source_ns, beta_list[j].dialog_node_id) if j < nb else None
        if bk is None or (rk is not None and rk < bk):
            yield from _emit_voice_refs(rel_list[i], 1, 1)
            i += 1
        elif rk is None or bk < rk:
            yield from _emit_voice_refs(beta_list[j], 0, 1)
            j += 1
        else:
            re_e, be_e = rel_list[i], beta_list[j]
            i += 1
            j += 1
            if re_e.refs == be_e.refs:
                yield from _emit_voice_refs(re_e, 1, 1)
            else:
                rs, bs = set(re_e.refs), set(be_e.refs)
                for idx, ref in enumerate(dict.fromkeys((*be_e.refs, *re_e.refs))):
                    yield (
                        re_e.source_ns,
                        re_e.dialog_node_id,
                        idx,
                        ref.source_file,
                        ref.gender,
                        int(ref in rs),
                        int(ref in bs),
                    )


def prepare_dialogue_write_data(dialogue: _DialogueInput) -> PreparedDialogueWriteData | None:
    by_ch = normalize_dialogue_input(dialogue)
    if not by_ch:
        return None
    speaker_rows, smaps = _merge_speakers(by_ch)
    u_convs: list[tuple[int, _ConvHeader, int]] = []
    c_beta, l_beta = bytearray(), bytearray()
    u_lines: list[tuple[int, int, _LinePayload, int]] = []
    rel_idx: dict[str, tuple[int, _ConvHeader, int, int]] = {}
    remapped_cl: dict[Channel, list[DialogueChangelogLineRecord]] = {}

    def _append_conv(
        hdr: _ConvHeader,
        lines: Sequence[DialogueLineRecord],
        smap: Mapping[int, int],
        in_r: int,
        in_b: int,
        cl_map: Mapping[int, DialogueChangelogLineRecord],
        cl_out: list[DialogueChangelogLineRecord],
    ) -> tuple[int, int, int]:
        cidx = len(u_convs)
        cid = cidx + 1
        u_convs.append((cid, hdr, in_r))
        c_beta.append(in_b)
        ls = len(u_lines)
        for ln in lines:
            lid = len(u_lines) + 1
            u_lines.append((lid, cid, _line_payload(ln, smap), in_r))
            l_beta.append(in_b)
            if cl_map and (e := cl_map.get(ln.line_id)) is not None:
                cl_out.append(msgspec.structs.replace(e, line_id=lid))
        return cidx, ls, len(u_lines)

    for ch in CHANNELS:
        if (res := by_ch.get(ch)) is None:
            continue
        smap = smaps[ch]
        cl_map = {e.line_id: e for e in res.changelog_lines}
        cl_out: list[DialogueChangelogLineRecord] = []
        by_conv: dict[int, list[DialogueLineRecord]] = defaultdict(list)
        for ln in res.dialogue_lines:
            by_conv[ln.conversation_id].append(ln)
        for conv in res.conversations:
            hdr, lines = _conv_header(conv), by_conv.get(conv.conversation_id, ())
            if ch == "REL":
                cidx, ls, le = _append_conv(hdr, lines, smap, 1, 0, cl_map, cl_out)
                rel_idx[conv.conv_key] = (cidx, hdr, ls, le)
                continue
            rm = rel_idx.get(conv.conv_key)
            if (
                rm is not None
                and rm[1] == hdr
                and (rm[3] - rm[2]) == len(lines)
                and all(
                    _line_payload(ln, smap) == u_lines[rm[2] + i][2] for i, ln in enumerate(lines)
                )
            ):
                rcidx, _, ls, le = rm
                c_beta[rcidx] = 1
                if le > ls:
                    l_beta[ls:le] = b"\x01" * (le - ls)
                if cl_map:
                    for i, ln in enumerate(lines):
                        if (e := cl_map.get(ln.line_id)) is not None:
                            cl_out.append(msgspec.structs.replace(e, line_id=u_lines[ls + i][0]))
            else:
                _append_conv(hdr, lines, smap, 0, 1, cl_map, cl_out)
        cl_out.sort(key=attrgetter("line_id"))
        remapped_cl[ch] = cl_out

    rt_counts: dict[str, int] = {}
    for _, _, p, _ in u_lines:
        if (rt := p[9]) is not None:
            rt_counts[rt] = rt_counts.get(rt, 0) + 1
    ord_rt = sorted(rt_counts.items(), key=lambda x: (-x[1], x[0]))
    return PreparedDialogueWriteData(
        by_ch,
        speaker_rows,
        smaps,
        u_convs,
        c_beta,
        u_lines,
        l_beta,
        remapped_cl,
        ord_rt,
        {n: i for i, (n, _) in enumerate(ord_rt)},
    )


def _insert_channel_structs(
    conn: sqlite3.Connection,
    table: str,
    channels: Sequence[Channel],
    by_ch: Mapping[Channel, DialogueBuildResult],
    attr: str,
    sort_fields: tuple[str, ...],
    *,
    bulk: bool = False,
) -> None:
    key = attrgetter(*sort_fields)
    _insert_rows(
        conn,
        table,
        ((ch, *_astuple(x)) for ch in channels for x in sorted(getattr(by_ch[ch], attr), key=key)),
        bulk=bulk,
    )


def _insert_speaker_metric_table(
    conn: sqlite3.Connection,
    table: str,
    channels: Sequence[Channel],
    by_ch: Mapping[Channel, DialogueBuildResult],
    smaps: Mapping[Channel, Mapping[int, int]],
    attr: str,
    *,
    bulk: bool = False,
) -> None:
    def _rows(ch: Channel) -> list[_SqlRow]:
        smap = smaps[ch]
        items = cast("Sequence[_SpeakerMetricRow]", getattr(by_ch[ch], attr))
        rows: list[_SqlRow] = [
            (
                x.collection_id,
                smap[x.speaker_id],
                *_astuple(x)[2:-2],
                _remap_variants(x.override_variants, smap),
                _remap_variants(x.title_variants, smap),
            )
            for x in items
        ]
        rows.sort(key=lambda r: (cast("str", r[0]), cast("int", r[1])))
        return rows

    _insert_rows(conn, table, ((ch, *r) for ch in channels for r in _rows(ch)), bulk=bulk)


def write_dialogue_tables(
    conn: sqlite3.Connection,
    dialogue: Mapping[Channel, DialogueBuildResult] | DialogueBuildResult,
    *,
    prepared: PreparedDialogueWriteData | None = None,
) -> None:
    prep = prepared if prepared is not None else prepare_dialogue_write_data(dialogue)
    if prep is None:
        return
    by_ch = prep.by_channel
    channels: tuple[Channel, ...] = tuple(ch for ch in ("BETA", "REL") if ch in by_ch)
    role_get = prep.role_type_ids.__getitem__

    with _transaction(conn):
        _insert_rows(conn, "speakers", prep.speaker_rows)
        _insert_rows(
            conn,
            "activities",
            (
                (ch, a.activity_id, *_norm_pair(a.name_chs, a.name_en), int(a.is_new))
                for ch in channels
                for a in sorted(by_ch[ch].activities, key=attrgetter("activity_id"))
            ),
        )
        _insert_rows(
            conn,
            "chapters",
            (
                (
                    ch,
                    *t[:4],
                    *_norm_pair(c.image_title_chs, c.image_title_en),
                    *_norm_pair(c.num_chs, c.num_en),
                    *_norm_pair(c.title_chs, c.title_en),
                    *t[10:],
                )
                for ch in channels
                for c in sorted(by_ch[ch].chapters, key=attrgetter("chapter_id"))
                for t in (_astuple(c),)
            ),
        )
        _insert_rows(
            conn,
            "dialogue_collections",
            (
                (ch, *t[:5], *_norm_pair(c.title_chs, c.title_en), *t[7:])
                for ch in channels
                for c in sorted(by_ch[ch].collections, key=attrgetter("collection_id"))
                for t in (_astuple(c),)
            ),
        )
        for tbl, attr, fields, bulk in (
            (
                "activity_links",
                "activity_links",
                ("activity_id", "target_kind", "target_id"),
                False,
            ),
            ("quests", "quests", ("quest_id",), False),
            ("subquests", "subquests", ("subquest_id",), True),
            (
                "quest_subtitles",
                "quest_subtitles",
                ("quest_id", "cutscene_id", "subtitle_key"),
                False,
            ),
            ("dialogue_changelog_collections", "changelog_collections", ("collection_id",), False),
        ):
            _insert_channel_structs(conn, tbl, channels, by_ch, attr, fields, bulk=bulk)
        _insert_rows(
            conn,
            "conversations",
            (
                (
                    cid,
                    h[0],
                    h[1],
                    h[2],
                    h[3],
                    h[4],
                    h[5],
                    h[6],
                    h[7],
                    ir,
                    ib,
                    h[8],
                    h[9],
                    h[10],
                    h[11],
                    h[12],
                )
                for (cid, h, ir), ib in zip(prep.unified_convs, prep.conv_in_beta, strict=True)
            ),
            bulk=True,
        )
        _insert_rows(
            conn, "talk_role_types", ((i, n) for i, (n, _) in enumerate(prep.ordered_role_types))
        )
        _insert_rows(
            conn,
            "dialogue_lines",
            (
                (
                    lid,
                    cid,
                    p[0],
                    p[1],
                    p[2],
                    p[3],
                    p[4],
                    p[5],
                    p[6],
                    p[7],
                    p[8],
                    role_get(p[9]) if p[9] is not None else None,
                    p[10],
                    p[11],
                    p[12],
                    ir,
                    ib,
                )
                for (lid, cid, p, ir), ib in zip(prep.unified_lines, prep.line_in_beta, strict=True)
            ),
            bulk=True,
        )
        _insert_rows(
            conn,
            "dialogue_changelog_lines",
            (
                (ch, *_astuple(e))
                for ch in channels
                for e in prep.remapped_changelog_lines.get(ch, ())
            ),
            bulk=True,
        )
        for tbl, attr, bulk in (
            ("collection_speaker_counts", "collection_speaker_counts", True),
            ("dialogue_changelog_speakers", "changelog_speakers", False),
        ):
            _insert_speaker_metric_table(
                conn, tbl, channels, by_ch, prep.speaker_maps, attr, bulk=bulk
            )
        _insert_rows(
            conn,
            "dialogue_voice_refs",
            _iter_voice_ref_rows(
                by_ch["REL"].voice_entries if "REL" in by_ch else (),
                by_ch["BETA"].voice_entries if "BETA" in by_ch else None,
            ),
            bulk=True,
        )
        _insert_channel_structs(
            conn,
            "redacted_collection_voice_cues",
            channels,
            by_ch,
            "redacted_voice_cues",
            ("collection_id", "seq_idx"),
        )
        redacted_talks: list[_SqlRow] = []
        redacted_lines: list[_SqlRow] = []
        next_rt = 1
        for ch in channels:
            res = by_ch[ch]
            if not res.redacted_talks:
                continue
            id_map: dict[int, int] = {}
            for t in sorted(res.redacted_talks, key=attrgetter("collection_id", "seq_idx")):
                id_map[t.redacted_talk_id] = gid = next_rt
                next_rt += 1
                redacted_talks.append((gid, ch, *_astuple(t)[1:]))
            for ln in sorted(
                res.redacted_lines, key=lambda x: (id_map[x.redacted_talk_id], x.seq_idx)
            ):
                lt = _astuple(ln)
                redacted_lines.append(
                    (
                        id_map[ln.redacted_talk_id],
                        *lt[1:5],
                        _compact_next_json(ln.next_dialog_ids_json, ln.dialog_node_id),
                        *lt[6:],
                    )
                )
        if redacted_talks:
            _insert_rows(conn, "redacted_talks", redacted_talks)
            _insert_rows(conn, "redacted_lines", redacted_lines, bulk=True)


_PRUNE_SQL: tuple[str, ...] = (
    "DELETE FROM text_excel_refs WHERE in_rel = 0 AND in_beta = 0",
    "DROP TABLE IF EXISTS temp._prune_file_stats",
    (
        "CREATE TEMP TABLE _prune_file_stats (file_id INTEGER PRIMARY KEY, in_rel INTEGER NOT NULL,"
        " in_beta INTEGER NOT NULL, hash_count_rel INTEGER NOT NULL,"
        " hash_count_beta INTEGER NOT NULL)"
    ),
    (
        "INSERT INTO temp._prune_file_stats "
        "(file_id, in_rel, in_beta, hash_count_rel, hash_count_beta) "
        "SELECT file_id, MAX(in_rel), MAX(in_beta), SUM(in_rel), SUM(in_beta) "
        "FROM text_excel_refs GROUP BY file_id"
    ),
    "DELETE FROM excel_changelogs WHERE "
    + " OR ".join(
        f"(channel = '{ch}' AND filename IN (SELECT ef.filename FROM excel_files ef "
        f"LEFT JOIN temp._prune_file_stats s ON s.file_id = ef.file_id "
        f"WHERE ef.{col} = 1 AND (s.file_id IS NULL OR s.{col} = 0)))"
        for ch, col in (("REL", "in_rel"), ("BETA", "in_beta"))
    ),
    (
        "DELETE FROM excel_file_contents WHERE NOT EXISTS ("
        "SELECT 1 FROM temp._prune_file_stats s WHERE s.file_id = excel_file_contents.file_id AND "
        "((excel_file_contents.channel = 'REL' AND s.in_rel = 1) "
        "OR (excel_file_contents.channel = 'BETA' AND s.in_beta = 1)))"
    ),
    (
        "DELETE FROM excel_files WHERE NOT EXISTS ("
        "SELECT 1 FROM temp._prune_file_stats s WHERE s.file_id = excel_files.file_id)"
    ),
    (
        "UPDATE excel_files SET in_rel = s.in_rel, in_beta = s.in_beta, "
        "hash_count_rel = s.hash_count_rel, hash_count_beta = s.hash_count_beta, "
        + ", ".join(
            f"{m}_{s} = CASE WHEN s.in_{s} = 1 THEN excel_files.{m}_{s} ELSE 0 END"
            for m in ("line_count", "record_count", "byte_size")
            for s in ("rel", "beta")
        )
        + " FROM temp._prune_file_stats AS s WHERE excel_files.file_id = s.file_id AND ("
        "excel_files.in_rel != s.in_rel OR excel_files.in_beta != s.in_beta "
        "OR excel_files.hash_count_rel != s.hash_count_rel "
        "OR excel_files.hash_count_beta != s.hash_count_beta OR "
        + " OR ".join(
            f"(s.in_{s} = 0 AND (excel_files.line_count_{s} != 0 "
            f"OR excel_files.record_count_{s} != 0 OR excel_files.byte_size_{s} != 0))"
            for s in ("rel", "beta")
        )
        + ")"
    ),
    "DROP TABLE temp._prune_file_stats",
)


def _ref_kind_case_sql(channel: Channel) -> str:
    latest_col = "in_latest_beta" if channel == "BETA" else "in_latest_rel"
    flag_col = "in_beta" if channel == "BETA" else "in_rel"
    return (
        f"CASE WHEN text_source = {bm.TEXT_SOURCE_TEXTMAP} AND {latest_col} = 1 THEN CASE "
        f"WHEN EXISTS (SELECT 1 FROM dialogue_lines dl WHERE dl.text_key = text_records.text_key "
        f"AND dl.{flag_col} = 1 AND ("
        f"(text_records.locale = {bm.LOCALE_CHS} AND dl.doc_id_chs = text_records.doc_id) OR "
        f"(text_records.locale = {bm.LOCALE_EN} AND dl.doc_id_en = text_records.doc_id))) "
        f"THEN {bm.REF_KIND_DIALOGUE} "
        f"WHEN EXISTS (SELECT 1 FROM text_excel_refs er WHERE er.text_key = text_records.text_key "
        f"AND er.{flag_col} = 1) THEN {bm.REF_KIND_EXCEL} "
        f"ELSE {bm.REF_KIND_NONE} END ELSE {bm.REF_KIND_OTHER} END"
    )


_BACKFILL_REF_KINDS_SQL = (
    f"UPDATE text_records SET ref_kind_rel = {_ref_kind_case_sql('REL')}, "
    f"ref_kind_beta = {_ref_kind_case_sql('BETA')} "
    f"WHERE text_source = {bm.TEXT_SOURCE_TEXTMAP} AND (in_latest_rel = 1 OR in_latest_beta = 1)"
)


def prune_dialogue_excel_overlap(conn: sqlite3.Connection) -> tuple[int, int]:
    if conn.execute("SELECT 1 FROM dialogue_lines LIMIT 1").fetchone() is not None:
        with _transaction(conn):
            updated = sum(
                conn.execute(
                    f"UPDATE text_excel_refs SET {fc} = 0, {fl} = 0, {mc} = 0 WHERE {fc} = 1 "
                    f"AND text_key IN (SELECT DISTINCT text_key FROM dialogue_lines WHERE {fc} = 1)"
                ).rowcount
                for fc, fl, mc in (
                    ("in_rel", "first_line_rel", "match_count_rel"),
                    ("in_beta", "first_line_beta", "match_count_beta"),
                )
            )
            if updated:
                for sql in _PRUNE_SQL:
                    conn.execute(sql)
    f_row = conn.execute("SELECT COUNT(*) FROM excel_files").fetchone()
    r_row = conn.execute("SELECT COUNT(*) FROM text_excel_refs").fetchone()
    return int(f_row[0]) if f_row else 0, int(r_row[0]) if r_row else 0


def finalize_sqlite(
    conn: sqlite3.Connection,
    tmp_path: Path,
    target_path: Path,
    *,
    prune_overlap: bool = True,
    ref_kinds_populated: bool = False,
    threads: int | None = None,
) -> Path:
    if threads is not None and threads < 0:
        raise ValueError("threads must be >= 0")
    try:
        sqlite_threads = (
            resolve_build_concurrency().sqlite_threads if threads is None else min(8, threads)
        )
        mem = detect_memory_bytes()
        high_mem = mem is not None and mem >= _SQLITE_VACUUM_MEM_THRESHOLD_BYTES
        _set_pragmas(
            conn,
            f"mmap_size = {_SQLITE_MMAP_BYTES}",
            "temp_store = MEMORY" if high_mem else "temp_store = FILE",
            f"cache_size = {_SQLITE_STAGING_CACHE_KB if high_mem else _SQLITE_INDEX_CACHE_KB}",
            f"threads = {sqlite_threads}",
        )
        conn.execute(INDEXES_DDL[0])
        if not high_mem:
            _set_pragmas(conn, "temp_store = MEMORY", f"cache_size = {_SQLITE_STAGING_CACHE_KB}")
        for ddl in INDEXES_DDL[1:]:
            conn.execute(ddl)
        if prune_overlap:
            prune_dialogue_excel_overlap(conn)
        if not ref_kinds_populated:
            with _transaction(conn):
                conn.execute(_BACKFILL_REF_KINDS_SQL)
        if fk_err := conn.execute("PRAGMA foreign_key_check").fetchall():
            raise ValueError(f"SQLite foreign key integrity check failed: {fk_err[:5]}")
        _set_pragmas(
            conn,
            "journal_mode = OFF",
            "temp_store = MEMORY" if high_mem else "temp_store = FILE",
            f"cache_size = {_SQLITE_VACUUM_MEM_CACHE_KB if high_mem else _SQLITE_INDEX_CACHE_KB}",
            "mmap_size = 0",
        )
        if not high_mem:
            conn.execute("PRAGMA shrink_memory")
        conn.execute("VACUUM")
        conn.execute(f"PRAGMA mmap_size = {_SQLITE_MMAP_BYTES}")
        conn.execute("ANALYZE")
        conn.close()
        tmp_path.replace(target_path)
        return target_path
    except BaseException:
        conn.close()
        tmp_path.unlink(missing_ok=True)
        raise
