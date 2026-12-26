from __future__ import annotations

import contextlib
import functools
import gc
import itertools
import tempfile
from collections.abc import Generator, Iterable, Mapping, Sequence
from concurrent.futures import (
    FIRST_COMPLETED,
    Future,
    ProcessPoolExecutor,
    ThreadPoolExecutor,
    wait,
)
from pathlib import Path

import msgspec

from homodgcat.bundle import models as bm
from homodgcat.config.models import SubstitutionTable
from homodgcat.core.codec import dump_msgpack, load_msgpack
from homodgcat.core.logging import spawn_executor
from homodgcat.core.resources import resolve_build_concurrency
from homodgcat.core.types import CHANNELS, LOCALES, Channel, Locale
from homodgcat.core.version import Version
from homodgcat.schemas import models as sm
from homodgcat.schemas.loader import resolve_field_mapping
from homodgcat.sources import timeline as st
from homodgcat.sources.base import SnapshotReader
from homodgcat.sources.git_reader import batch_tree_object_sizes
from homodgcat.text import aggregator as ta
from homodgcat.text import excel as tx_ex
from homodgcat.text import extractors as tx_ext
from homodgcat.text import metadata as tx_meta
from homodgcat.text.changelog import build_changelogs
from homodgcat.text.models import TextBootDataLike, TextPipelineResult
from homodgcat.text.normalize import normalize_raw_textmap

_MAX_CHUNKS_PER_LOCALE = 6
_EXCEL_PATHS: tuple[str, ...] = ("ExcelBinOutput",)
type _ExcelMap = dict[str, tx_ex.ExcelSnapshotFileData]
type _SnapTask = tuple[st.SnapshotReaderSpec, st.SnapshotReaderSpec | None, bool, bool]
type _StreamEntry = tuple[int, Version, int, SnapshotReader, SnapshotReader | None, bool, bool]
type _ChunkResult = tuple[str, list[bm.VersionRow], bool, list[str] | None, list[str] | None]
type _DumpSpec = tuple[str, int, int | None, int | None]
type _DiffJob = tuple[Channel, st.SnapshotReaderSpec, str, list[str]]
type _ExJob = tuple[Channel, st.SnapshotReaderSpec, str, list[tuple[str, str]], str]

_diff_base_cache: dict[str, tuple[dict[Locale, dict[str, str]], dict[Locale, set[int]]]] = {}


@contextlib.contextmanager
def _suspend_gc() -> Generator[None]:
    if was_enabled := gc.isenabled():
        gc.disable()
    try:
        yield
    finally:
        if was_enabled:
            gc.enable()


def _snapshot_to_task(snap: st.Snapshot, locale: Locale) -> _SnapTask | None:
    has_rd, inc_sub = snap.readable_version == snap.version, not snap.subtitle_carried_over
    is_off = has_rd and not snap.readable_is_supplementary
    p_paths = (
        "TextMap",
        *((f"Readable/{locale}",) if is_off else ()),
        *((f"Subtitle/{locale}",) if inc_sub else ()),
    )
    if (p_spec := st.reader_to_spec(snap.primary_reader, p_paths)) is None:
        return None
    r_paths = p_paths if is_off else (locale, f"Readable/{locale}")
    r_spec = st.reader_to_spec(snap.readable_reader, r_paths) if has_rd else None
    if has_rd and r_spec is None:
        return None
    return p_spec, r_spec, snap.readable_is_supplementary, inc_sub


def _partition_weighted[T](
    items: Sequence[T], requested: int, group_keys: Sequence[str], tail_idx: int | None
) -> list[list[T]]:
    total, k_cnt = len(items), max(1, min(requested, len(items)))
    if k_cnt <= 1:
        return [list(items)] if total else []
    tail: list[T] | None = None
    if (
        tail_idx is not None
        and (k_cnt - 1) <= tail_idx < total
        and (total - tail_idx) <= max(6, total // k_cnt + 2)
    ):
        tail, items, group_keys = list(items[tail_idx:]), items[:tail_idx], group_keys[:tail_idx]
        total, k_cnt = len(items), k_cnt - 1
        if k_cnt == 1:
            return [list(items), tail]
    denom = max(1, total - 1)
    weights = [1.0 + 4.0 * ((i / denom) ** 2.8) for i in range(total)]
    pw, psw = [0.0] * (total + 1), [0.0] * (total + 1)
    for i, w in enumerate(weights):
        pw[i + 1] = pw[i] + w
        psw[i + 1] = psw[i] + (4.0 * w if i > 1 and group_keys[i] != group_keys[i - 1] else 0.0)
    inf = float("inf")
    dp: list[list[tuple[float, int]]] = [[(inf, -1)] * (total + 1) for _ in range(k_cnt + 1)]
    dp[0][0] = (0.0, 0)
    for k in range(1, k_cnt + 1):
        bias, prev = 1.30 if k == 1 else 1.0, dp[k - 1]
        for end in range(k, total - (k_cnt - k) + 1):
            pe, pse = pw[end], psw[end]
            dp[k][end] = min(
                (max(prev[s][0], (pe - pw[s] + 0.8 * weights[s] + pse - psw[s + 1]) * bias), s)
                for s in range(k - 1, end)
            )
    parts, cur = list[list[T]](), total
    for k in range(k_cnt, 0, -1):
        start = dp[k][cur][1]
        parts.append(list(items[start:cur]))
        cur = start
    parts.reverse()
    return [*parts, tail] if tail is not None else parts


def _submit_order(n: int) -> list[int]:
    return {1: [0], 2: [1, 0], 3: [2, 0, 1], 6: [5, 0, 4, 1, 2, 3]}.get(
        n, [n - 1, 0, n - 2, *range(n - 3, 0, -1)]
    )


def _snapshot_group_keys(tasks: Sequence[_SnapTask]) -> list[str]:
    by_repo: dict[str, list[tuple[int, str]]] = {}
    for i, (prim, _, _, _) in enumerate(tasks):
        if prim.kind == "git" and prim.commit_sha:
            by_repo.setdefault(prim.path, []).append((i, prim.commit_sha))
    if not by_repo:
        return [prim.path for prim, _, _, _ in tasks]
    with ThreadPoolExecutor(max_workers=min(4, len(by_repo))) as tpool:
        futs = [
            (its, tpool.submit(batch_tree_object_sizes, Path(rp), [s for _, s in its], "TextMap"))
            for rp, its in by_repo.items()
        ]
        buckets = [0] * len(tasks)
        for its, fut in futs:
            for (i, _), sz in zip(its, fut.result(), strict=True):
                buckets[i] = sz // 512
    return [f"{prim.path}|{buckets[i]}" for i, (prim, _, _, _) in enumerate(tasks)]


def _lpt_shards[T](items: Sequence[tuple[T, int]], shard_count: int) -> list[list[T]]:
    count = max(1, min(shard_count, len(items)))
    if count <= 1:
        return [[x for x, _ in items]] if items else []
    buckets: list[list[T]] = [[] for _ in range(count)]
    loads = [0] * count
    for _, (item, w) in sorted(enumerate(items), key=lambda p: (-p[1][1], p[0])):
        idx = min(range(count), key=loads.__getitem__)
        buckets[idx].append(item)
        loads[idx] += max(1, w)
    return [b for _, b in sorted(zip(loads, buckets, strict=True), key=lambda p: -p[0]) if b]


def _stream_into_aggregator(
    entries: Iterable[_StreamEntry],
    locale: Locale,
    manual: Mapping[str, str],
    subs: SubstitutionTable,
    dump_spec: _DumpSpec | None = None,
) -> tuple[ta.TextAggregator, bool, list[str] | None, list[str] | None]:
    agg = ta.TextAggregator(locales=(locale,))
    caches: tuple[dict[str, str], dict[str, str], dict[str, str]] = ({}, {}, {})
    tm_state, ext_sub = tx_ext.TextMapDeltaState(), tx_ext.extract_subtitle
    base_d, rel_ck, beta_ck, ro_full = False, None, None, False
    ro_ov: dict[str, str] | None = None
    base_t: dict[str, str] | None = None
    beta_t: set[str] | None = None
    norm = functools.partial(
        normalize_raw_textmap,
        locale=locale,
        manual_textmap=manual,
        substitutions=subs,
        strict_realnames=True,
    )

    def _save_ov(ch: str, src: dict[str, str], *, full: bool = False) -> list[str]:
        assert dump_spec is not None and base_t is not None
        ov = {k: v for k, v in src.items() if base_t.get(k, "") != v}
        if full:
            ov.update(dict.fromkeys(base_t.keys() - src.keys(), ""))
        dump_msgpack(f"{dump_spec[0]}/delta_{ch}_{locale}.mp", ov)
        return list(ov)

    for bit_idx, ver, seq_idx, p_rd, rd_rd, is_supp, inc_sub in entries:
        vl = ver.label
        is_delta, removed, changed = tx_ext.extract_textmap_delta(
            p_rd, locale, version_label=vl, state=tm_state
        )
        if ro_ov is not None and not ro_full:
            if is_delta:
                for k in itertools.chain(removed, changed):
                    if k not in ro_ov:
                        ro_ov[k] = agg.active_textmap_get(locale, k)
            else:
                cur_m = agg.active_textmap_texts(locale)
                cur_m.update(ro_ov)
                ro_ov, ro_full = cur_m, True
        if beta_t is not None:
            if is_delta:
                beta_t.update(removed, changed)
            else:
                beta_t = None
        rd_fn = (
            tx_ext.extract_readable_supplementary if is_supp else tx_ext.extract_readable_official
        )
        raw_rd = (
            rd_fn(rd_rd, locale, version_label=vl, blob_cache=caches[int(is_supp)]) if rd_rd else {}
        )
        raw_sub = ext_sub(p_rd, locale, version_label=vl, blob_cache=caches[2]) if inc_sub else {}
        agg.add_locale_snapshot_with_raw_textmap(
            ver, seq_idx, bit_idx, locale, changed, norm, raw_rd, raw_sub, delta=(is_delta, removed)
        )
        if dump_spec is not None:
            d_dir, bcode, ro, bn = dump_spec
            code = ver.code
            if code == ro and ro != bcode:
                ro_ov, ro_full = dict[str, str](), False
            if code == bcode:
                base_t = agg.active_textmap_texts(locale)
                dump_msgpack(f"{d_dir}/base_{locale}.mp", base_t)
                base_d = True
                if ro_ov is not None:
                    rel_ck, ro_ov = _save_ov("REL", ro_ov, full=ro_full), None
                beta_t = set() if bn is not None else None
            if code == bn and base_t is not None:
                beta_ck = _save_ov(
                    "BETA",
                    {k: agg.active_textmap_get(locale, k) for k in beta_t}
                    if beta_t is not None
                    else agg.active_textmap_texts(locale),
                    full=beta_t is None,
                )
    return agg, base_d, rel_ck, beta_ck


def _run_chunk_worker(
    items: list[tuple[int, Version, int, _SnapTask]],
    locale: Locale,
    manual: Mapping[str, str],
    subs: SubstitutionTable,
    out_p: str,
    dump_spec: _DumpSpec | None = None,
) -> _ChunkResult:
    with st.git_sessions() as sessions, _suspend_gc():
        open_r = st.open_reader_from_spec
        entries = (
            (bi, ver, si, pr, pr if rs == ps else (open_r(rs, sessions) if rs else None), sup, sub)
            for bi, ver, si, (ps, rs, sup, sub) in items
            for pr in (open_r(ps, sessions),)
        )
        agg, bd, rck, bck = _stream_into_aggregator(entries, locale, manual, subs, dump_spec)
        return dump_msgpack(out_p, agg.export_chunk(locale)), agg.version_presence(), bd, rck, bck


def _run_merge_worker(paths: list[str], locale: Locale, out_p: str) -> str:
    with _suspend_gc():
        merger = ta.ChunkMerger(locale=locale)
        for p in paths:
            merger.merge_chunk(load_msgpack(p, ta.ChunkAggregationData, unlink=True))
        return dump_msgpack(out_p, merger.export_chunk())


def _run_excel_worker(
    spec: st.SnapshotReaderSpec, vh_p: str, sub: list[tuple[str, str]], out_p: str
) -> str:
    with st.git_sessions() as sessions, _suspend_gc():
        rd = st.open_reader_from_spec(spec, sessions)
        vh = set(load_msgpack(vh_p, list[int]))
        return dump_msgpack(
            out_p,
            tx_ex.extract_excel_snapshot_data(rd, (), valid_text_hashes=vh, eligible_subset=sub),
        )


def _run_excel_joint_diff_task(td: str, jobs: list[_DiffJob], out_p: str) -> str:
    with st.git_sessions() as sessions, _suspend_gc():
        if (base_entry := _diff_base_cache.get(td)) is None:
            btms = {loc: load_msgpack(f"{td}/base_{loc}.mp", dict[str, str]) for loc in LOCALES}
            bvh = {loc: tx_ex.build_valid_hash_ints(btms[loc]) for loc in LOCALES}
            _diff_base_cache.clear()
            base_entry = _diff_base_cache[td] = (btms, bvh)
        btms, bvh = base_entry
        rows, bhi = list[bm.ExcelDiffRow](), tx_ex.build_valid_hash_ints
        for ch, ospec, snap_p, subset in jobs:
            ovs = {lc: load_msgpack(f"{td}/delta_{ch}_{lc}.mp", dict[str, str]) for lc in LOCALES}
            ov_tms, old_vh = dict[Locale, dict[str, str]](), set[int]()
            for loc in LOCALES:
                bm_l, ov = btms[loc], ovs[loc]
                d = dict(bm_l) if ov else bm_l
                rem, add = list[str](), list[str]()
                for k, v in ov.items():
                    if v:
                        if k not in bm_l:
                            add.append(k)
                        d[k] = v
                    elif d.pop(k, None) is not None:
                        rem.append(k)
                ov_tms[loc] = d
                old_vh |= bvh[loc] if ch == "BETA" else (bvh[loc] - bhi(rem)) | bhi(add)
            old_tms, new_tms = (btms, ov_tms) if ch == "BETA" else (ov_tms, btms)
            snap_d = load_msgpack(snap_p, dict[str, tx_ex.ExcelSnapshotFileData], unlink=True)
            rows.extend(
                tx_ex.build_excel_channel_diffs(
                    channel=ch,
                    old_reader=st.open_reader_from_spec(ospec, sessions),
                    old_textmaps=old_tms,
                    new_textmaps=new_tms,
                    new_snapshot_data=snap_d,
                    old_valid_text_hashes=old_vh,
                    changed_textmap_keys={loc: set(ovs[loc]) for loc in LOCALES},
                    filenames_subset=subset,
                )
            )
        return dump_msgpack(out_p, rows)


def _merge_versions(
    chs_v: Sequence[bm.VersionRow], en_v: Sequence[bm.VersionRow]
) -> list[bm.VersionRow]:
    return [
        msgspec.structs.replace(
            c,
            has_textmap=c.has_textmap or e.has_textmap,
            has_readable=c.has_readable or e.has_readable,
            has_subtitle=c.has_subtitle or e.has_subtitle,
        )
        for c, e in zip(chs_v, en_v, strict=True)
    ]


def _effective_capture_codes(
    snaps: Sequence[st.Snapshot], target: st.Snapshot | None, base: st.Snapshot | None
) -> set[int]:
    if target is None or base is None:
        return set()
    cands = [
        s
        for s in snaps
        if s.seq_idx < base.seq_idx
        and (base.version.channel == "BETA" or s.version.channel == "REL")
    ]
    return {base.version.code} | {
        fb
        for pred in (
            lambda s: s.has_textmap,
            lambda s: s.readable_version == s.version and s.has_readable,
            lambda s: s.has_subtitle,
        )
        if pred(target)
        and not pred(base)
        and (fb := next((s.version.code for s in reversed(cands) if pred(s)), None)) is not None
    }


def run_text_pipeline(
    timeline: st.SnapshotTimeline,
    *,
    substitutions: SubstitutionTable,
    schemas: str | Path | Mapping[int, sm.FieldMapping] | Mapping[str, sm.FieldMapping],
    max_workers: int | None = None,
    preloaded_boot: Mapping[Channel, TextBootDataLike] | None = None,
    executor: ProcessPoolExecutor | None = None,
) -> TextPipelineResult:
    lrel, lbeta, snaps = timeline.latest_rel, timeline.latest_beta, timeline.snapshots
    rel_map = resolve_field_mapping(schemas, lrel.version)
    beta_map = resolve_field_mapping(schemas, lbeta.version) if lbeta is not None else None
    if max_workers is not None and max_workers < 1:
        raise ValueError("max_workers must be >= 1")
    cap_codes = (
        {s.version.code for s in (lrel, lbeta) if s}
        | _effective_capture_codes(snaps, lrel, timeline.previous_rel)
        | _effective_capture_codes(snaps, lbeta, timeline.previous_beta_base)
    )
    w_cap = max_workers if max_workers is not None else resolve_build_concurrency().text_workers
    workers = 1 if len(snaps) <= 1 else max(1, min(w_cap, len(snaps)))
    tasks_by_loc: dict[Locale, list[_SnapTask]] | None = None
    if (
        workers > 1
        and (opt := {loc: [_snapshot_to_task(s, loc) for s in snaps] for loc in LOCALES})
        and all(all(t is not None for t in tl) for tl in opt.values())
    ):
        tasks_by_loc = {loc: [t for t in tl if t is not None] for loc, tl in opt.items()}

    mans: dict[Channel, dict[Locale, dict[str, str]]] = {}
    ttms: dict[Channel, Mapping[Locale, Mapping[str, str]]] = {}
    vhs: dict[Channel, set[int]] = {}
    for ch, snap, fm in zip(CHANNELS, (lrel, lbeta), (rel_map, beta_map), strict=True):
        if not (snap and fm):
            continue
        if preloaded_boot and (pre := preloaded_boot.get(ch)) is not None:
            mans[ch] = {loc: dict(pre.manual_textmap.get(loc, {})) for loc in LOCALES}
            ttms[ch], vhs[ch] = pre.title_textmaps, set(pre.valid_hash_ints)
        else:
            rtms = {
                loc: tx_ext.extract_textmap(
                    snap.primary_reader, loc, version_label=snap.version.label
                )
                for loc in LOCALES
            }
            ttms[ch] = rtms
            mans[ch] = tx_meta.extract_manual_textmap_for_snapshot(snap.primary_reader, fm, rtms)
            vhs[ch] = tx_ex.build_valid_hash_ints(rtms["CHS"].keys() | rtms["EN"].keys())
    manual = tx_meta.merge_manual_textmaps(mans["REL"], mans.get("BETA"))

    def _titles() -> list[bm.ReadableTitleRow]:
        out = tx_meta.merge_readable_titles(
            *(
                tx_meta.extract_readable_titles_for_snapshot(
                    st.narrow_reader(s.primary_reader, _EXCEL_PATHS),
                    fm,
                    ttms[ch],
                    manual_textmaps=manual,
                    substitutions=substitutions,
                )
                if s and fm and ch in ttms
                else {}
                for ch, s, fm in zip(CHANNELS, (lrel, lbeta), (rel_map, beta_map), strict=True)
            )
        )
        ttms.clear()
        return out

    def _merge_ex(
        re_: _ExcelMap, be_: _ExcelMap | None, fs: dict[str, int]
    ) -> tuple[list[bm.ExcelFileRow], list[bm.ExcelRefRow], list[bm.ExcelFileContentRow]]:
        return tx_ex.merge_excel_snapshot_data(
            re_,
            be_,
            first_seen_codes=fs,
            default_rel_code=lrel.version.code,
            default_beta_code=lbeta.version.code if lbeta else 0,
        )

    with contextlib.ExitStack() as stack:
        stack.enter_context(_suspend_gc())
        pending: set[Future[_ChunkResult] | Future[str]] = set()
        diff_futs: list[Future[str]] = []
        en_final_f: Future[str] | None = None
        launched: set[Channel] = set()
        tm_ck: dict[tuple[int, Locale], set[str]] = {}
        try:
            if tasks_by_loc is None:
                titles = _titles()
                rel_opt, beta_ex = (
                    tx_ex.extract_excel_snapshot_data(
                        s.primary_reader, (), valid_text_hashes=vhs[ch]
                    )
                    if s and ch in vhs
                    else None
                    for ch, s in zip(CHANNELS, (lrel, lbeta), strict=True)
                )
                rel_ex = rel_opt or {}
                first_seen = tx_ex.collect_excel_first_seen_codes(
                    [(s.version.code, s.primary_reader) for s in snaps]
                )
                entries: list[_StreamEntry] = [
                    (
                        i,
                        s.version,
                        s.seq_idx,
                        s.primary_reader,
                        s.readable_reader if s.readable_version == s.version else None,
                        s.readable_is_supplementary,
                        not s.subtitle_carried_over,
                    )
                    for i, s in enumerate(snaps)
                ]
                c_agg, e_agg = (
                    _stream_into_aggregator(entries, loc, manual[loc], substitutions)[0]
                    for loc in LOCALES
                )
                mvers = _merge_versions(c_agg.version_presence(), e_agg.version_presence())
                chs_d = c_agg.finalize(merged_versions=mvers, capture_version_codes=cap_codes)
                en_d = e_agg.finalize(
                    merged_versions=mvers,
                    doc_id_offset=len(chs_d.distinct_texts),
                    capture_version_codes=cap_codes,
                )
                ex_files, ex_refs, ex_contents = _merge_ex(rel_ex, beta_ex, first_seen)
                texts = [
                    "",
                    *(d.text for d in itertools.chain(chs_d.distinct_texts, en_d.distinct_texts)),
                ]
            else:
                td = stack.enter_context(
                    tempfile.TemporaryDirectory(prefix="hdg_text_", ignore_cleanup_errors=True)
                )
                pool = executor or stack.enter_context(spawn_executor(workers))
                n_loc = min(
                    _MAX_CHUNKS_PER_LOCALE, max(1, (workers + (2 if workers >= 8 else 1)) // 2)
                )
                req_c = min(n_loc, max(1, len(snaps) // 2)) if n_loc > 1 else 1
                gkeys = _snapshot_group_keys(tasks_by_loc["CHS"])
                prev_code = timeline.previous_rel.version.code if timeline.previous_rel else None
                tail_idx = (
                    next((i for i, s in enumerate(snaps) if s.version.code == prev_code), None)
                    if lrel.has_textmap and prev_code is not None
                    else None
                )
                lrel_c, lbeta_c = lrel.version.code, lbeta.version.code if lbeta else None
                dspec: _DumpSpec = (td, lrel_c, prev_code, lbeta_c)
                chunks_by_loc = {
                    loc: _partition_weighted(
                        [
                            (i, s.version, s.seq_idx, t)
                            for i, (s, t) in enumerate(zip(snaps, tasks_by_loc[loc], strict=True))
                        ],
                        req_c,
                        gkeys,
                        tail_idx,
                    )
                    for loc in LOCALES
                }
                n_c = len(chunks_by_loc["CHS"])
                chunk_meta: dict[Future[_ChunkResult], tuple[Locale, int]] = {}
                for idx in _submit_order(n_c):
                    for loc in LOCALES:
                        chunk = chunks_by_loc[loc][idx]
                        has_lr = lrel.has_textmap and any(v.code == lrel_c for _, v, _, _ in chunk)
                        fut = pool.submit(
                            _run_chunk_worker,
                            chunk,
                            loc,
                            manual[loc],
                            substitutions,
                            f"{td}/{loc}_{idx}.mp",
                            dspec if has_lr else None,
                        )
                        chunk_meta[fut] = (loc, idx)
                        pending.add(fut)

                str_meta: dict[Future[str], str] = {}
                ex_rem: dict[Channel, int] = {"REL": 0, "BETA": 0}
                ex_queue: list[_ExJob] = []
                n_ex_sh = min(4, max(2, (workers - 2) // 2))
                for ch, snap in zip(CHANNELS, (lrel, lbeta), strict=True):
                    if not (snap and vhs.get(ch)):
                        continue
                    spec = st.reader_to_spec(snap.primary_reader, _EXCEL_PATHS)
                    nr = st.narrow_reader(snap.primary_reader, _EXCEL_PATHS)
                    if spec is None or not (
                        eligs := tx_ex.list_eligible_excel_files_with_sizes(nr)
                    ):
                        continue
                    vh_p = dump_msgpack(f"{td}/vh_{ch}.mp", list(vhs[ch]))
                    shards = _lpt_shards([((p, n), sz) for p, n, sz in eligs], n_ex_sh)
                    ex_rem[ch] = len(shards)
                    for i, sub in enumerate(shards):
                        ex_queue.append((ch, spec, vh_p, sub, f"{td}/ex_{ch}_{i}.mp"))

                titles = _titles()
                first_seen = tx_ex.collect_excel_first_seen_codes(
                    [
                        (s.version.code, st.narrow_reader(s.primary_reader, _EXCEL_PATHS))
                        for s in snaps
                    ]
                )
                rel_ex = {}
                beta_ex = {} if lbeta is not None else None
                chs_agg = ta.ChunkMerger(locale="CHS", capture_version_codes=cap_codes)
                chs_ready, en_ready = dict[int, str](), dict[int, str]()
                en_vers: dict[int, list[bm.VersionRow]] = {}
                chs_next, chs_tail = 0, [n_c - 2, n_c - 1] if n_c >= 5 else []
                chs_tail_sub, chs_tail_idx = False, None
                sub_groups = {6: [[0, 1, 2], [4, 5]], 5: [[0, 1], [3, 4]]}.get(
                    n_c, [list(range(n_c - 2))] if n_c >= 4 else []
                )
                rem_en = set(range(n_c)) - {j for g in sub_groups for j in g}
                sub_futs, sub_done, base_ready = set[int](), dict[int, str](), set[Locale]()
                delta_ck: dict[Channel, dict[Locale, set[str]]] = {"REL": {}, "BETA": {}}
                diff_shards = min(6, max(1, workers - 2))

                def _dispatch_excel() -> None:
                    while ex_queue and (
                        not pending or len(pending) + int(en_final_f is not None) < workers
                    ):
                        ch, spec, vh_p, sub, out_p = ex_queue.pop(0)
                        str_meta[ef := pool.submit(_run_excel_worker, spec, vh_p, sub, out_p)] = (
                            f"EX_{ch}"
                        )
                        pending.add(ef)

                def _try_diffs() -> None:
                    if len(base_ready) < 2 or ex_rem["REL"] + ex_rem["BETA"] > 0:
                        return
                    pby: dict[Channel, tuple[st.SnapshotReaderSpec, _ExcelMap, set[str]]] = {}
                    weighted: list[tuple[tuple[Channel, str], int]] = []
                    for ch, old_s, sd in (
                        ("REL", timeline.previous_rel, rel_ex),
                        ("BETA", lrel, beta_ex),
                    ):
                        if ch in launched or len(delta_ck[ch]) < 2 or not old_s or sd is None:
                            continue
                        old_rd = st.narrow_reader(old_s.primary_reader, _EXCEL_PATHS)
                        cands = tx_ex.plan_excel_channel_diff_filenames(
                            old_reader=old_rd,
                            new_snapshot_data=sd,
                            changed_textmap_keys=delta_ck[ch],
                        )
                        if not cands:
                            launched.add(ch)
                        elif len(cands) >= 8 and (ospec := st.reader_to_spec(old_rd, _EXCEL_PATHS)):
                            launched.add(ch)
                            pby[ch] = (ospec, sd, delta_ck[ch]["CHS"] | delta_ck[ch]["EN"])
                            weighted.extend(((ch, n), sd[n].byte_size) for n in cands)
                    if not pby:
                        return
                    tag = "_".join(pby)
                    for si, pair_sub in enumerate(_lpt_shards(weighted, diff_shards)):
                        by_ch: dict[Channel, list[str]] = {}
                        for ch, n in pair_sub:
                            by_ch.setdefault(ch, []).append(n)
                        jobs, fk = list[_DiffJob](), dict.fromkeys
                        for ch, sub in by_ch.items():
                            ospec, sd, uc = pby[ch]
                            trimmed = {
                                n: msgspec.structs.replace(
                                    e, ref_positions=fk(e.ref_positions.keys() & uc, (1, 1))
                                )
                                for n in sub
                                for e in (sd[n],)
                            }
                            sp = dump_msgpack(f"{td}/snap_{tag}_{ch}_{si}.mp", trimmed)
                            jobs.append((ch, ospec, sp, sub))
                        diff_futs.append(
                            pool.submit(
                                _run_excel_joint_diff_task, td, jobs, f"{td}/out_{tag}_{si}.mp"
                            )
                        )

                def _drain_chs() -> None:
                    nonlocal chs_next
                    chs_agg.merge_chunk(
                        load_msgpack(chs_ready.pop(chs_next), ta.ChunkAggregationData, unlink=True)
                    )
                    chs_next += len(chs_tail) if chs_next == chs_tail_idx else 1

                def _wait_en() -> bool:
                    return (
                        en_final_f is None
                        and n_c > 1
                        and len(sub_futs) == len(sub_groups)
                        and sum(
                            (f in chunk_meta and chunk_meta[f][0] == "EN")
                            or (f in str_meta and str_meta[f].isdigit())
                            for f in pending
                        )
                        <= 2
                    )

                def _submit_merge(paths: list[str], loc: Locale, fname: str, tag: str) -> None:
                    str_meta[f := pool.submit(_run_merge_worker, paths, loc, f"{td}/{fname}")] = tag
                    pending.add(f)

                _dispatch_excel()
                while pending:
                    t_out = 0.0 if (chs_next in chs_ready and not _wait_en()) else None
                    for fut in wait(pending, timeout=t_out, return_when=FIRST_COMPLETED).done:
                        pending.discard(fut)
                        if fut in chunk_meta:
                            loc, idx = chunk_meta[fut]
                            op, cvers, bd, rck, bck = fut.result()
                            if bd:
                                base_ready.add(loc)
                            if rck is not None:
                                delta_ck["REL"][loc] = set(rck)
                            if bck is not None:
                                delta_ck["BETA"][loc] = set(bck)
                            if loc == "CHS":
                                chs_ready[idx] = op
                            else:
                                en_ready[idx], en_vers[idx] = op, cvers
                        else:
                            tag, op = str_meta[fut], fut.result()
                            if tag.startswith("EX_"):
                                ch: Channel = "REL" if tag == "EX_REL" else "BETA"
                                ex_rem[ch] -= 1
                                if (dst := rel_ex if ch == "REL" else beta_ex) is not None:
                                    dst.update(
                                        load_msgpack(
                                            op, dict[str, tx_ex.ExcelSnapshotFileData], unlink=True
                                        )
                                    )
                            elif tag == "CHS_TAIL":
                                chs_tail_idx = chs_tail[0]
                                chs_ready[chs_tail_idx] = op
                            else:
                                sub_done[int(tag)] = op
                    if (
                        chs_tail
                        and not chs_tail_sub
                        and chs_next < chs_tail[0]
                        and all(i in chs_ready for i in chs_tail)
                    ):
                        _submit_merge(
                            [chs_ready.pop(i) for i in chs_tail], "CHS", "chs_tail.mp", "CHS_TAIL"
                        )
                        chs_tail_sub = True
                    for gi, grp in enumerate(sub_groups):
                        if gi not in sub_futs and all(i in en_ready for i in grp):
                            _submit_merge([en_ready[i] for i in grp], "EN", f"en_g{gi}.mp", str(gi))
                            sub_futs.add(gi)
                    if (
                        n_c > 1
                        and en_final_f is None
                        and len(sub_done) == len(sub_groups)
                        and rem_en <= en_ready.keys()
                    ):
                        ordered = sorted(
                            (
                                *((grp[0], sub_done[gi]) for gi, grp in enumerate(sub_groups)),
                                *((i, en_ready[i]) for i in rem_en),
                            )
                        )
                        en_final_f = pool.submit(
                            _run_merge_worker, [p for _, p in ordered], "EN", f"{td}/en_all.mp"
                        )
                    _dispatch_excel()
                    if en_final_f is not None or len(pending) < workers:
                        _try_diffs()
                    if chs_next in chs_ready and not _wait_en():
                        _drain_chs()
                _try_diffs()
                while chs_next in chs_ready:
                    _drain_chs()
                mvers = _merge_versions(
                    chs_agg.version_presence(), [v for i in range(n_c) for v in en_vers[i]]
                )
                chs_d = chs_agg.finalize(merged_versions=mvers, textmap_changed_out=tm_ck)
                ex_files, ex_refs, ex_contents = _merge_ex(rel_ex, beta_ex, first_seen)
                en_merged = load_msgpack(
                    en_final_f.result() if en_final_f is not None else en_ready[0],
                    ta.ChunkAggregationData,
                    unlink=True,
                )
                texts = ["", *(dt.text for dt in chs_d.distinct_texts), *en_merged.distinct_texts]
                en_d = ta.finalize_from_chunk(
                    en_merged,
                    merged_versions=mvers,
                    doc_id_offset=len(chs_d.distinct_texts),
                    capture_version_codes=cap_codes,
                    textmap_changed_out=tm_ck,
                )

            lr, pr, lb = chs_d.latest_rel_code, chs_d.previous_rel_code, chs_d.latest_beta_code
            distinct_texts, text_records = chs_d.distinct_texts, chs_d.text_records
            distinct_texts.extend(en_d.distinct_texts)
            text_records.extend(en_d.text_records)
            captured = dict(chs_d.captured_snapshots)
            for vc, pm in en_d.captured_snapshots.items():
                captured.setdefault(vc, {}).update(pm)
            diffs_by_ch: dict[Channel, list[bm.ExcelDiffRow]] = {"REL": [], "BETA": []}
            for ch, os_, ns_, oc, nc, sd in (
                ("REL", timeline.previous_rel, lrel, pr, lr, rel_ex),
                ("BETA", lrel, lbeta, lr, lb, beta_ex),
            ):
                if ch in launched or not (os_ and ns_) or oc is None or nc is None or sd is None:
                    continue
                otms, ntms = (
                    {
                        loc: {
                            k: texts[d]
                            for k, d in captured.get(code, {}).get((loc, "TextMap"), {}).items()
                        }
                        for loc in LOCALES
                    }
                    for code in (oc, nc)
                )
                diffs_by_ch[ch].extend(
                    tx_ex.build_excel_channel_diffs(
                        channel=ch,
                        old_reader=st.narrow_reader(os_.primary_reader, _EXCEL_PATHS),
                        old_textmaps=otms,
                        new_textmaps=ntms,
                        new_snapshot_data=sd,
                    )
                )
            changelogs = build_changelogs(
                captured_snapshots=captured,
                latest_rel_code=lr,
                previous_rel_code=pr,
                latest_beta_code=lb,
                previous_beta_base_code=chs_d.previous_beta_base_code,
                distinct_text_by_doc_id=texts,
                textmap_changed_keys=tm_ck or None,
            )
            texts.clear()
            for fut in diff_futs:
                for row in load_msgpack(fut.result(), list[bm.ExcelDiffRow], unlink=True):
                    diffs_by_ch[row.channel].append(row)
            excel_diffs = [
                r
                for ch in CHANNELS
                for r in sorted(diffs_by_ch[ch], key=lambda r: (r.filename, r.locale != "CHS"))
            ]
        except BaseException:
            for fut in (*pending, *diff_futs, *((en_final_f,) if en_final_f else ())):
                fut.cancel()
            raise

    def _tm_docs(code: int | None) -> dict[Locale, dict[str, int]] | None:
        if code is None or code not in captured:
            return None
        return {loc: captured[code].get((loc, "TextMap"), {}) for loc in LOCALES}

    def _sub(
        code: int | None, cs: dict[Locale, dict[str, int]], es: dict[Locale, dict[str, int]]
    ) -> dict[Locale, dict[str, int]] | None:
        return {"CHS": cs["CHS"], "EN": es["EN"]} if code is not None else None

    return TextPipelineResult(
        versions=chs_d.versions,
        distinct_texts=distinct_texts,
        text_records=text_records,
        readable_titles=titles,
        excel_files=ex_files,
        excel_refs=ex_refs,
        excel_file_contents=ex_contents,
        excel_diffs=excel_diffs,
        changelog_entries=changelogs,
        latest_rel_code=lr,
        previous_rel_code=pr,
        latest_beta_code=lb,
        previous_beta_base_code=chs_d.previous_beta_base_code,
        effective_latest_rel=chs_d.effective_latest_rel,
        effective_latest_beta=chs_d.effective_latest_beta,
        latest_rel_textmap_doc_ids=_tm_docs(chs_d.effective_latest_rel.get("TextMap")),
        latest_rel_subtitle_doc_ids=_sub(lr, chs_d.latest_rel_subtitles, en_d.latest_rel_subtitles),
        previous_rel_textmap_doc_ids=_tm_docs(pr),
        latest_beta_textmap_doc_ids=_tm_docs(chs_d.effective_latest_beta.get("TextMap")),
        latest_beta_subtitle_doc_ids=_sub(
            lb, chs_d.latest_beta_subtitles, en_d.latest_beta_subtitles
        ),
    )
