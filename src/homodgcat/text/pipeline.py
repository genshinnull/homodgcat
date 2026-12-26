from __future__ import annotations

import contextlib
import functools
import gc
import tempfile
from collections.abc import Generator, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import (
    FIRST_COMPLETED,
    Future,
    ProcessPoolExecutor,
    ThreadPoolExecutor,
    wait,
)
from pathlib import Path
from typing import override

import msgspec

from homodgcat.bundle import models as bm
from homodgcat.config.models import SubstitutionTable
from homodgcat.core.codec import dump_msgpack, load_msgpack
from homodgcat.core.logging import spawn_executor
from homodgcat.core.resources import resolve_build_concurrency
from homodgcat.core.types import CHANNELS, LOCALES, Channel, Locale, TextSource
from homodgcat.core.version import Version
from homodgcat.schemas import models as sm
from homodgcat.schemas.loader import resolve_field_mapping
from homodgcat.sources import timeline as st
from homodgcat.sources.base import SnapshotReader
from homodgcat.sources.git_reader import GitSnapshotReader, batch_tree_object_sizes
from homodgcat.text import aggregator as ta
from homodgcat.text import excel as tx_ex
from homodgcat.text import extractors as tx_ext
from homodgcat.text import metadata as tx_meta
from homodgcat.text.changelog import build_changelogs
from homodgcat.text.models import TextBootDataLike, TextPipelineResult
from homodgcat.text.normalize import normalize_raw_textmap

_MAX_CHUNKS_PER_LOCALE = 6
_EXCEL_PATHS: tuple[str, ...] = ("ExcelBinOutput",)
_BOOT_PATHS: tuple[str, ...] = ("TextMap", "ExcelBinOutput")
type _ExcelMap = dict[str, tx_ex.ExcelSnapshotFileData]
type _SnapTask = tuple[st.SnapshotReaderSpec, st.SnapshotReaderSpec | None, bool, bool]
type _StreamEntry = tuple[int, Version, int, SnapshotReader, SnapshotReader | None, bool, bool]
type _ChunkResult = tuple[str, list[bm.VersionRow], bool, list[str] | None, list[str] | None]
type _DumpSpec = tuple[int, str, int | None, str | None, int | None, str | None]
type _DiffJob = tuple[
    Channel, st.SnapshotReaderSpec, tuple[str, str], tuple[str, str], str, list[str]
]
type _SerialDiff = tuple[
    Channel,
    SnapshotReader,
    int,
    int,
    _ExcelMap,
    tuple[dict[Locale, set[str]], list[str]] | None,
]
type _BootFut = Future[
    tuple[dict[str, str], dict[str, str], list[tuple[str, str, int]], str | None]
]
type _AnyFuture = Future[None] | _BootFut | Future[_ChunkResult] | Future[str]

_diff_base_cache: dict[
    tuple[str, str], tuple[dict[Locale, dict[str, str]], dict[Locale, set[int]]]
] = {}
_diff_ctx_cache: dict[
    tuple[Channel, tuple[str, str]],
    tuple[
        set[int],
        dict[Locale, set[str]],
        dict[Locale, Mapping[str, str]],
        dict[Locale, Mapping[str, str]],
    ],
] = {}


class _DeltaTextMap(Mapping[str, str]):
    __slots__ = ("_base", "_overrides")

    def __init__(self, base: Mapping[str, str], overrides: Mapping[str, str]) -> None:
        self._base, self._overrides = base, overrides

    @override
    def __getitem__(self, key: str) -> str:
        if (val := self._overrides.get(key)) is None:
            return self._base[key]
        if val:
            return val
        raise KeyError(key)

    @override
    def __iter__(self) -> Iterator[str]:
        yield from (k for k in self._base if (v := self._overrides.get(k)) is None or v)
        yield from (k for k, v in self._overrides.items() if v and k not in self._base)

    @override
    def __len__(self) -> int:
        return len(self._base) + sum(
            (1 if v and k not in self._base else -1 if not v and k in self._base else 0)
            for k, v in self._overrides.items()
        )


@contextlib.contextmanager
def _suspend_gc() -> Generator[None]:
    if was_enabled := gc.isenabled():
        gc.disable()
    try:
        yield
    finally:
        if was_enabled:
            gc.enable()


def _noop_warmup() -> None:
    return None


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
    r_spec = (
        st.reader_to_spec(
            snap.readable_reader, p_paths if is_off else (locale, f"Readable/{locale}")
        )
        if has_rd
        else None
    )
    return (
        None
        if has_rd and r_spec is None
        else (p_spec, r_spec, snap.readable_is_supplementary, inc_sub)
    )


def _partition_weighted[T](
    items: Sequence[T], requested_chunks: int, group_keys: Sequence[str], tail_idx: int | None
) -> list[list[T]]:
    total, k_cnt = len(items), max(1, min(requested_chunks, len(items)))
    if k_cnt <= 1:
        return [list(items)] if total else []
    tail_chunk: list[T] | None = None
    if (
        tail_idx is not None
        and k_cnt >= 2
        and (k_cnt - 1) <= tail_idx < total
        and (total - tail_idx) <= max(6, total // k_cnt + 2)
    ):
        tail_chunk, items, group_keys = (
            list(items[tail_idx:]),
            items[:tail_idx],
            group_keys[:tail_idx],
        )
        total, k_cnt = len(items), k_cnt - 1
        if k_cnt == 1:
            return [list(items), tail_chunk]
    denom = max(1, total - 1)
    weights = [1.0 + 4.0 * ((i / denom) ** 2.8) for i in range(total)]
    pw, psw = [0.0] * (total + 1), [0.0] * (total + 1)
    for i in range(total):
        pw[i + 1] = pw[i] + weights[i]
        psw[i + 1] = psw[i] + (
            4.0 * weights[i] if i > 1 and group_keys[i] != group_keys[i - 1] else 0.0
        )
    inf = float("inf")
    dp = [[inf] * (total + 1) for _ in range(k_cnt + 1)]
    parent = [[-1] * (total + 1) for _ in range(k_cnt + 1)]
    dp[0][0] = 0.0
    for k in range(1, k_cnt + 1):
        bias, prev_row = 1.30 if k == 1 else 1.0, dp[k - 1]
        for end in range(k, total - (k_cnt - k) + 1):
            best, best_s, pwe, pswe = inf, -1, pw[end], psw[end]
            for s in range(k - 1, end):
                seg = ((pwe - pw[s]) + 0.8 * weights[s] + (pswe - psw[s + 1])) * bias
                if (cost := max(prev_row[s], seg)) < best:
                    best, best_s = cost, s
            dp[k][end], parent[k][end] = best, best_s
    bounds, cur = list[tuple[int, int]](), total
    for k in range(k_cnt, 0, -1):
        bounds.append((start := parent[k][cur], cur))
        cur = start
    parts = [list(items[s:e]) for s, e in reversed(bounds)]
    return [*parts, tail_chunk] if tail_chunk is not None else parts


def _submit_order(n: int) -> list[int]:
    if n <= 2:
        return list(reversed(range(n)))
    return (
        [2, 0, 1]
        if n == 3
        else [5, 0, 4, 1, 2, 3]
        if n == 6
        else [n - 1, 0, n - 2, *range(n - 3, 0, -1)]
    )


def _snapshot_group_keys(tasks: Sequence[_SnapTask]) -> list[str]:
    by_repo: dict[str, list[tuple[int, str]]] = {}
    for i, (prim, _, _, _) in enumerate(tasks):
        if prim.kind == "git" and prim.commit_sha:
            by_repo.setdefault(prim.path, []).append((i, prim.commit_sha))
    if not by_repo:
        return [prim.path for prim, _, _, _ in tasks]
    repo_items = list(by_repo.items())

    def _query(item: tuple[str, list[tuple[int, str]]]) -> list[int]:
        return batch_tree_object_sizes(Path(item[0]), [sha for _, sha in item[1]], "TextMap")

    if len(repo_items) == 1:
        all_sizes = [_query(repo_items[0])]
    else:
        with ThreadPoolExecutor(max_workers=min(4, len(repo_items))) as pool:
            all_sizes = list(pool.map(_query, repo_items))
    buckets = [0] * len(tasks)
    for (_, items), sizes in zip(repo_items, all_sizes, strict=True):
        for (i, _), sz in zip(items, sizes, strict=True):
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


def _dict_overrides(base: Mapping[str, str], other: Mapping[str, str]) -> dict[str, str]:
    bget = base.get
    ov = {k: v for k, v in other.items() if bget(k) != v}
    ov.update(dict.fromkeys(base.keys() - other.keys(), ""))
    return ov


def _stream_into_aggregator(
    entries: Iterable[_StreamEntry],
    locale: Locale,
    manual: Mapping[str, str],
    subs: SubstitutionTable,
    diff_dump: _DumpSpec | None = None,
) -> tuple[ta.TextAggregator, bool, list[str] | None, list[str] | None]:
    agg = ta.TextAggregator(locales=(locale,))
    rd_off_c, rd_supp_c, sub_c = dict[str, str](), dict[str, str](), dict[str, str]()
    tm_state, snaps = tx_ext.TextMapDeltaState(), dict[int, dict[str, str]]()
    dump_codes = (
        {c for c in (diff_dump[0], diff_dump[2], diff_dump[4]) if c is not None}
        if diff_dump is not None
        else set[int]()
    )
    base_d, rel_ck, beta_ck = False, None, None
    norm = functools.partial(
        normalize_raw_textmap,
        locale=locale,
        manual_textmap=manual,
        substitutions=subs,
        strict_realnames=True,
    )
    for bit_idx, ver, seq_idx, p_rd, rd_rd, is_supp, inc_sub in entries:
        vl = ver.label
        is_delta, removed, changed = tx_ext.extract_textmap_delta(
            p_rd, locale, version_label=vl, state=tm_state
        )
        raw_rd = (
            (
                tx_ext.extract_readable_supplementary
                if is_supp
                else tx_ext.extract_readable_official
            )(rd_rd, locale, version_label=vl, blob_cache=rd_supp_c if is_supp else rd_off_c)
            if rd_rd is not None
            else {}
        )
        raw_sub = (
            tx_ext.extract_subtitle(p_rd, locale, version_label=vl, blob_cache=sub_c)
            if inc_sub
            else {}
        )
        agg.add_snapshot(
            ver, seq_idx, bit_idx, locale, changed, norm, raw_rd, raw_sub, (is_delta, removed)
        )
        if diff_dump is not None and (code := ver.code) in dump_codes:
            bcode, bout, ro, rout, bn, bout_b = diff_dump
            cur_t = snaps[code] = agg.active_textmap_texts(locale)
            if code == bcode:
                dump_msgpack(bout, cur_t)
                base_d = True
                if ro in snaps and ro != code and rout:
                    ov = _dict_overrides(cur_t, snaps.pop(ro))
                    dump_msgpack(rout, ov)
                    rel_ck = list(ov)
            if code == bn and bcode in snaps and bout_b:
                ov = _dict_overrides(snaps[bcode], cur_t)
                dump_msgpack(bout_b, ov)
                beta_ck = list(ov)
    return agg, base_d, rel_ck, beta_ck


def _run_boot_task(
    spec: st.SnapshotReaderSpec,
    locale: Locale,
    vlabel: str,
    fmap: sm.FieldMapping,
    vh_out: str,
    want_ex: bool,
) -> tuple[dict[str, str], dict[str, str], list[tuple[str, str, int]], str | None]:
    with st.git_sessions() as sessions:
        rd = st.open_reader_from_spec(spec, sessions)
        raw_tm = tx_ext.extract_textmap(rd, locale, version_label=vlabel)
        manual = tx_meta.extract_manual_textmap_for_snapshot(rd, fmap, {locale: raw_tm})[locale]
        vh_p = (
            dump_msgpack(vh_out, list(vh)) if (vh := tx_ex.build_valid_hash_ints(raw_tm)) else None
        )
        tkeys = tx_meta.collect_readable_title_hash_keys(rd, fmap)
        ex = tx_ex.list_eligible_excel_files_with_sizes(rd) if want_ex else []
        return manual, {k: raw_tm[k] for k in tkeys if k in raw_tm}, ex, vh_p


def _run_chunk_worker(
    items: list[tuple[int, Version, int, _SnapTask]],
    locale: Locale,
    manual: Mapping[str, str],
    subs: SubstitutionTable,
    out_p: str,
    dd: _DumpSpec | None = None,
) -> _ChunkResult:
    with st.git_sessions() as sessions, _suspend_gc():
        entries = (
            (
                bi,
                ver,
                si,
                pr,
                None
                if rspec is None
                else pr
                if rspec == pspec
                else st.open_reader_from_spec(rspec, sessions),
                is_supp,
                inc_sub,
            )
            for bi, ver, si, (pspec, rspec, is_supp, inc_sub) in items
            for pr in (st.open_reader_from_spec(pspec, sessions),)
        )
        agg, bd, rck, bck = _stream_into_aggregator(entries, locale, manual, subs, dd)
        vers, chunk = agg.version_presence(), agg.export_chunk(locale)
        del agg
        return dump_msgpack(out_p, chunk), vers, bd, rck, bck


def _run_merge_worker(paths: list[str], locale: Locale, out_p: str) -> str:
    with _suspend_gc():
        merger = ta.ChunkMerger(locale=locale)
        for p in paths:
            merger.merge_chunk(load_msgpack(p, ta.ChunkAggregationData, unlink=True))
        return dump_msgpack(out_p, merger.export_chunk())


def _run_excel_task(
    rel_spec: st.SnapshotReaderSpec,
    beta_spec: st.SnapshotReaderSpec | None,
    rel_vh_p: str | None,
    beta_vh_p: str | None,
    items: list[tuple[int, str, str]],
    out_p: str,
) -> str:
    with st.git_sessions() as sessions, _suspend_gc():
        rel_vh = set(load_msgpack(rel_vh_p, list[int])) if rel_vh_p else set[int]()
        beta_vh = set(load_msgpack(beta_vh_p, list[int])) if beta_vh_p else None
        return dump_msgpack(
            out_p,
            tx_ex.extract_excel_dual_snapshot_data(
                st.open_reader_from_spec(rel_spec, sessions),
                st.open_reader_from_spec(beta_spec, sessions) if beta_spec else None,
                rel_valid_hashes=rel_vh,
                beta_valid_hashes=beta_vh,
                items=items,
            ),
        )


def _run_excel_joint_diff_task(jobs: list[_DiffJob], out_p: str) -> str:
    with st.git_sessions() as sessions, _suspend_gc():
        rows: list[bm.ExcelDiffRow] = []
        for ch, ospec, bpaths, dpaths, snap_p, subset in jobs:
            if (cached := _diff_ctx_cache.get(ck := (ch, dpaths))) is None:
                if (base_entry := _diff_base_cache.get(bpaths)) is None:
                    btms = {
                        loc: load_msgpack(p, dict[str, str])
                        for loc, p in zip(LOCALES, bpaths, strict=True)
                    }
                    bvh = {loc: tx_ex.build_valid_hash_ints(btms[loc]) for loc in LOCALES}
                    _diff_base_cache.clear()
                    base_entry = _diff_base_cache[bpaths] = (btms, bvh)
                btms, bvh = base_entry
                ovs = {
                    loc: load_msgpack(p, dict[str, str])
                    for loc, p in zip(LOCALES, dpaths, strict=True)
                }
                ch_keys = {loc: set(ovs[loc]) for loc in LOCALES}
                base_m: dict[Locale, Mapping[str, str]] = {loc: btms[loc] for loc in LOCALES}
                ov_m: dict[Locale, Mapping[str, str]] = {
                    loc: _DeltaTextMap(btms[loc], d) if (d := ovs[loc]) else btms[loc]
                    for loc in LOCALES
                }
                if ch == "BETA":
                    old_vh, old_m, new_m = bvh["CHS"] | bvh["EN"], base_m, ov_m
                else:
                    old_vh = set()
                    for loc in LOCALES:
                        bm_l, ov = btms[loc], ovs[loc]
                        rem = tx_ex.build_valid_hash_ints(
                            k for k, v in ov.items() if not v and k in bm_l
                        )
                        add = tx_ex.build_valid_hash_ints(
                            k for k, v in ov.items() if v and k not in bm_l
                        )
                        old_vh |= (bvh[loc] - rem) | add
                    old_m, new_m = ov_m, base_m
                cached = (old_vh, ch_keys, old_m, new_m)
                if len(_diff_ctx_cache) >= 4:
                    _diff_ctx_cache.clear()
                _diff_ctx_cache[ck] = cached
            old_vh, ch_keys, old_tms, new_tms = cached
            rows.extend(
                tx_ex.build_excel_channel_diffs(
                    channel=ch,
                    old_reader=st.open_reader_from_spec(ospec, sessions),
                    old_textmaps=old_tms,
                    new_textmaps=new_tms,
                    new_snapshot_data=load_msgpack(
                        snap_p, dict[str, tx_ex.ExcelSnapshotFileData], unlink=True
                    ),
                    old_valid_text_hashes=old_vh,
                    changed_textmap_keys=ch_keys,
                    filenames_subset=subset,
                )
            )
        return dump_msgpack(out_p, rows)


def _merge_versions(
    chs_v: Sequence[bm.VersionRow], en_v: Sequence[bm.VersionRow]
) -> list[bm.VersionRow]:
    return [
        bm.VersionRow(
            code=c.code,
            label=c.label,
            channel=c.channel,
            seq_idx=c.seq_idx,
            has_textmap=c.has_textmap or e.has_textmap,
            has_readable=c.has_readable or e.has_readable,
            has_subtitle=c.has_subtitle or e.has_subtitle,
        )
        for c, e in zip(chs_v, en_v, strict=True)
    ]


def _diff_specs(
    tl: st.SnapshotTimeline,
    chs_d: ta.AggregatedTextData,
    rel_ex: _ExcelMap,
    beta_ex: _ExcelMap | None,
) -> list[tuple[Channel, SnapshotReader, int, int, _ExcelMap]]:
    return [
        (ch, os_.primary_reader, oc, nc, sd)
        for ch, os_, ns_, oc, nc, sd in zip(
            CHANNELS,
            (tl.previous_rel, tl.latest_rel),
            (tl.latest_rel, tl.latest_beta),
            (chs_d.previous_rel_code, chs_d.latest_rel_code),
            (chs_d.latest_rel_code, chs_d.latest_beta_code),
            (rel_ex, beta_ex),
            strict=True,
        )
        if os_ and ns_ and oc is not None and nc is not None and sd is not None
    ]


def _build_cl(
    captured: Mapping[int, Mapping[tuple[Locale, TextSource], Mapping[str, int]]],
    chs_d: ta.AggregatedTextData,
    texts: list[str],
    locales: tuple[Locale, ...] = LOCALES,
) -> list[bm.ChangelogEntryRow]:
    return build_changelogs(
        captured_snapshots=captured,
        latest_rel_code=chs_d.latest_rel_code,
        previous_rel_code=chs_d.previous_rel_code,
        latest_beta_code=chs_d.latest_beta_code,
        previous_beta_base_code=chs_d.previous_beta_base_code,
        distinct_text_by_doc_id=texts,
        locales=locales,
    )


def _boot_and_titles(
    tl: st.SnapshotTimeline,
    rel_map: sm.FieldMapping,
    beta_map: sm.FieldMapping | None,
    preboot: Mapping[Channel, TextBootDataLike] | None,
    executor: ProcessPoolExecutor | None,
    tmp_dir: Path | None,
    workers: int,
    all_futs: list[_AnyFuture],
    warm_pool: bool,
) -> tuple[
    dict[Locale, dict[str, str]],
    dict[Channel, Mapping[Locale, Mapping[str, str]]],
    dict[Channel, set[int]],
    dict[Channel, list[str]],
    dict[Channel, list[tuple[str, str, int]]],
]:
    ch_snaps = list(
        zip(CHANNELS, (tl.latest_rel, tl.latest_beta), (rel_map, beta_map), strict=True)
    )
    boot_futs: dict[tuple[Channel, Locale], _BootFut] = {}
    if executor is not None and tmp_dir is not None:
        for ch, snap, fm in ch_snaps:
            if snap and fm and not (preboot and preboot.get(ch)):
                bspec = st.reader_to_spec(snap.primary_reader, _BOOT_PATHS)
                assert bspec is not None
                for loc in LOCALES:
                    fut = executor.submit(
                        _run_boot_task,
                        bspec,
                        loc,
                        snap.version.label,
                        fm,
                        str(tmp_dir / f"vh_{ch}_{loc}.mp"),
                        loc == "CHS",
                    )
                    boot_futs[(ch, loc)] = fut
                    all_futs.append(fut)
        if boot_futs and not warm_pool:
            all_futs.extend(
                executor.submit(_noop_warmup) for _ in range(max(0, workers - len(all_futs)))
            )
    eligs: dict[Channel, list[tuple[str, str, int]]] = {"REL": [], "BETA": []}
    mans: dict[Channel, dict[Locale, dict[str, str]]] = {}
    ttms: dict[Channel, Mapping[Locale, Mapping[str, str]]] = {}
    vhs: dict[Channel, set[int]] = {}
    vh_files: dict[Channel, list[str]] = {"REL": [], "BETA": []}
    for ch, snap, fm in ch_snaps:
        if not (snap and fm):
            continue
        if preboot and (pre := preboot.get(ch)) is not None:
            mans[ch] = {loc: dict(pre.manual_textmap.get(loc, {})) for loc in LOCALES}
            ttms[ch] = {loc: pre.title_textmaps.get(loc, {}) for loc in LOCALES}
            vhs[ch] = set(pre.valid_hash_ints)
            if executor is not None:
                eligs[ch] = tx_ex.list_eligible_excel_files_with_sizes(
                    st.narrow_reader(snap.primary_reader, _EXCEL_PATHS)
                )
        elif executor is not None:
            mc, tc, eligs[ch], vhc = boot_futs[(ch, "CHS")].result()
            me, te, _, vhe = boot_futs[(ch, "EN")].result()
            mans[ch] = {"CHS": mc, "EN": me}
            ttms[ch] = {"CHS": tc, "EN": te}
            vh_files[ch] = [p for p in (vhc, vhe) if p]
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
    return tx_meta.merge_manual_textmaps(mans["REL"], mans.get("BETA")), ttms, vhs, vh_files, eligs


def _extract_titles(
    tl: st.SnapshotTimeline,
    rel_map: sm.FieldMapping,
    beta_map: sm.FieldMapping | None,
    ttms: Mapping[Channel, Mapping[Locale, Mapping[str, str]]],
    manual: Mapping[Locale, Mapping[str, str]],
    subs: SubstitutionTable,
    *,
    narrow: bool = False,
) -> list[bm.ReadableTitleRow]:
    def _rd(snap: st.Snapshot) -> SnapshotReader:
        return (
            st.narrow_reader(snap.primary_reader, _EXCEL_PATHS) if narrow else snap.primary_reader
        )

    rel_t = tx_meta.extract_readable_titles_for_snapshot(
        _rd(tl.latest_rel), rel_map, ttms["REL"], manual_textmaps=manual, substitutions=subs
    )
    beta_t = (
        tx_meta.extract_readable_titles_for_snapshot(
            _rd(tl.latest_beta), beta_map, ttms["BETA"], manual_textmaps=manual, substitutions=subs
        )
        if tl.latest_beta and beta_map and "BETA" in ttms
        else None
    )
    return tx_meta.merge_readable_titles(rel_t, beta_t)


def _run_parallel(
    executor: ProcessPoolExecutor,
    tmp_dir: Path,
    workers: int,
    timeline: st.SnapshotTimeline,
    tasks: Mapping[Locale, list[_SnapTask]],
    rel_map: sm.FieldMapping,
    beta_map: sm.FieldMapping | None,
    substitutions: SubstitutionTable,
    capture_codes: set[int],
    diff_futures: list[Future[str]],
    all_futures: list[_AnyFuture],
    serial_specs: list[_SerialDiff],
    preloaded_boot: Mapping[Channel, TextBootDataLike] | None,
    warm_pool: bool,
) -> tuple[
    ta.AggregatedTextData,
    ta.AggregatedTextData,
    tuple[list[bm.ExcelFileRow], list[bm.ExcelRefRow], list[bm.ExcelFileContentRow]],
    list[bm.ReadableTitleRow],
    list[str],
    list[bm.ChangelogEntryRow] | None,
]:
    snaps, lrel, lbeta = timeline.snapshots, timeline.latest_rel, timeline.latest_beta
    chs_w = min(
        _MAX_CHUNKS_PER_LOCALE, max(1, (workers + 2) // 2 if workers >= 8 else workers // 2)
    )
    loc_w: dict[Locale, int] = {
        "CHS": chs_w,
        "EN": min(_MAX_CHUNKS_PER_LOCALE, max(chs_w, workers - workers // 2)),
    }
    gkeys = _snapshot_group_keys(tasks["CHS"])
    prev_code = timeline.previous_rel.version.code if timeline.previous_rel else None
    tail_idx = (
        next((i for i, s in enumerate(snaps) if s.version.code == prev_code), None)
        if lrel.has_textmap and prev_code is not None
        else None
    )
    chunks_by_loc = {
        loc: _partition_weighted(
            [
                (i, s.version, s.seq_idx, t)
                for i, (s, t) in enumerate(zip(snaps, tasks[loc], strict=True))
            ],
            min(loc_w[loc], max(1, len(snaps) // 2)) if loc_w[loc] > 1 else 1,
            gkeys,
            tail_idx,
        )
        for loc in LOCALES
    }
    rel_ex_spec = st.reader_to_spec(lrel.primary_reader, _EXCEL_PATHS)
    beta_ex_spec = st.reader_to_spec(lbeta.primary_reader, _EXCEL_PATHS) if lbeta else None
    assert rel_ex_spec is not None

    merged_manual, ttms, vh_sets, vh_files, eligs = _boot_and_titles(
        timeline,
        rel_map,
        beta_map,
        preloaded_boot,
        executor,
        tmp_dir,
        workers,
        all_futures,
        warm_pool,
    )
    base_p = {loc: str(tmp_dir / f"base_{loc}.mp") for loc in LOCALES}
    delta_p = {
        (ch, loc): str(tmp_dir / f"delta_{ch}_{loc}.mp") for ch in CHANNELS for loc in LOCALES
    }
    lrel_c, lbeta_c = lrel.version.code, lbeta.version.code if lbeta else None
    chunk_meta: dict[Future[_ChunkResult], tuple[Locale, int]] = {}
    chs_chunks, en_chunks = chunks_by_loc["CHS"], chunks_by_loc["EN"]
    chs_ord, en_ord = _submit_order(len(chs_chunks)), _submit_order(len(en_chunks))
    for pos in range(max(len(chs_ord), len(en_ord))):
        for loc, order, chunks in (("CHS", chs_ord, chs_chunks), ("EN", en_ord, en_chunks)):
            if pos >= len(order):
                continue
            idx = order[pos]
            dd: _DumpSpec | None = None
            if lrel.has_textmap and lrel_c in (ccodes := {v.code for _, v, _, _ in chunks[idx]}):
                ro = prev_code if (prev_code is not None and prev_code in ccodes) else None
                bn = lbeta_c if (lbeta_c is not None and lbeta_c in ccodes) else None
                dd = (
                    lrel_c,
                    base_p[loc],
                    ro,
                    delta_p[("REL", loc)] if ro is not None else None,
                    bn,
                    delta_p[("BETA", loc)] if bn is not None else None,
                )
            fut = executor.submit(
                _run_chunk_worker,
                chunks[idx],
                loc,
                merged_manual[loc],
                substitutions,
                str(tmp_dir / f"{loc}_{idx}.mp"),
                dd,
            )
            chunk_meta[fut] = (loc, idx)
            all_futures.append(fut)

    vh_p: dict[Channel, str | None] = {"REL": None, "BETA": None}
    for ch in CHANNELS:
        hs = vh_sets.get(ch, set())
        for p in vh_files[ch]:
            hs.update(load_msgpack(p, list[int], unlink=True))
        if hs:
            vh_p[ch] = dump_msgpack(tmp_dir / f"vh_{ch}.mp", list(hs))
        else:
            eligs[ch] = []
    del vh_sets

    str_meta: dict[Future[str], str] = {}
    excel_rem = 0
    if eligs["REL"] or (eligs["BETA"] and beta_ex_spec and lbeta):
        use_beta = bool(eligs["BETA"] and beta_ex_spec and lbeta)
        rel_rd = st.narrow_reader(lrel.primary_reader, _EXCEL_PATHS)
        rel_git = rel_rd if isinstance(rel_rd, GitSnapshotReader) else None
        beta_rd = (
            st.narrow_reader(lbeta.primary_reader, _EXCEL_PATHS) if (use_beta and lbeta) else None
        )
        beta_git = beta_rd if isinstance(beta_rd, GitSnapshotReader) else None
        beta_by_n = {n: p for p, n, _ in eligs["BETA"]} if use_beta else {}
        ex_items: list[tuple[tuple[int, str, str], int]] = []
        shared_n: set[str] = set()
        for p, n, sz in eligs["REL"]:
            if (
                use_beta
                and beta_by_n.get(n) == p
                and rel_git is not None
                and beta_git is not None
                and (o := rel_git.blob_oid(p)) is not None
                and o == beta_git.blob_oid(p)
            ):
                ex_items.append(((2, p, n), sz))
                shared_n.add(n)
            else:
                ex_items.append(((0, p, n), sz))
        if use_beta:
            ex_items.extend(((1, p, n), sz) for p, n, sz in eligs["BETA"] if n not in shared_n)
        n_sh = (
            min(8, max(2, workers - 2))
            if (eligs["REL"] and use_beta)
            else min(4, max(2, workers // 2))
        )
        shards = _lpt_shards(ex_items, n_sh)
        excel_rem = len(shards)
        for i, sub in enumerate(shards):
            f = executor.submit(
                _run_excel_task,
                rel_ex_spec,
                beta_ex_spec if use_beta else None,
                vh_p["REL"] if eligs["REL"] else None,
                vh_p["BETA"] if use_beta else None,
                sub,
                str(tmp_dir / f"EX_{i}.mp"),
            )
            str_meta[f] = "EX"
            all_futures.append(f)

    readable_titles = _extract_titles(
        timeline, rel_map, beta_map, ttms, merged_manual, substitutions, narrow=True
    )
    del ttms
    fs_items = [
        (s.version.code, sp)
        for s in snaps
        if (sp := st.reader_to_spec(s.primary_reader, _EXCEL_PATHS)) is not None
    ]
    excel_first_seen: dict[str, int] = {}
    if fs_items:
        with ThreadPoolExecutor(max_workers=min(8, len(fs_items))) as pool:
            fs_res = list(
                pool.map(
                    lambda s: st.open_reader_from_spec(s, {}).list_files("ExcelBinOutput"),
                    (s for _, s in fs_items),
                )
            )
        for (code, _), paths in zip(fs_items, fs_res, strict=True):
            for p in paths:
                if (name := tx_ex.eligible_excel_name(p)) is not None:
                    excel_first_seen.setdefault(name, code)

    rel_excel: _ExcelMap = {}
    beta_excel: _ExcelMap | None = {} if lbeta else None
    diff_shards, base_pair = min(6, max(1, workers - 2)), (base_p["CHS"], base_p["EN"])

    with _suspend_gc():
        chs_agg = ta.ChunkMerger(locale="CHS", capture_version_codes=capture_codes)
        chs_ready, en_ready = dict[int, str](), dict[int, str]()
        en_vers: dict[int, list[bm.VersionRow]] = {}
        chs_next, chs_n, en_n = 0, len(chs_chunks), len(en_chunks)
        chs_tail = [chs_n - 2, chs_n - 1] if chs_n >= 5 else []
        chs_tail_sub, chs_tail_idx = False, None
        sub_groups = (
            [[0, 1, 2], [4, 5]]
            if en_n == 6
            else [[0, 1], [3, 4]]
            if en_n == 5
            else ([list(range(en_n - 2))] if en_n >= 4 else [])
        )
        rem_en = [i for i in range(en_n) if i not in {j for g in sub_groups for j in g}]
        sub_futs, sub_done = set[int](), dict[int, str]()
        en_final_f: Future[str] | None = None
        en_final_p: str | None = None
        base_ready, launched = set[Locale](), set[Channel]()
        delta_ck: dict[Channel, dict[Locale, set[str]]] = {"REL": {}, "BETA": {}}
        pending: set[Future[_ChunkResult] | Future[str]] = {*chunk_meta, *str_meta}

        def _try_early_diffs() -> None:
            if len(base_ready) < 2 or excel_rem > 0:
                return
            plans: list[tuple[Channel, st.SnapshotReaderSpec, _ExcelMap, set[str], list[str]]] = []
            for ch, old_s, oc, nc, sd in (
                ("REL", timeline.previous_rel, prev_code, lrel_c, rel_excel),
                ("BETA", lrel, lrel_c, lbeta_c, beta_excel),
            ):
                if (
                    ch in launched
                    or len(delta_ck[ch]) < 2
                    or not old_s
                    or oc is None
                    or nc is None
                    or sd is None
                ):
                    continue
                launched.add(ch)
                old_rd, ch_k = st.narrow_reader(old_s.primary_reader, _EXCEL_PATHS), delta_ck[ch]
                if not (
                    cands := tx_ex.plan_excel_channel_diff_filenames(
                        old_reader=old_rd, new_snapshot_data=sd, changed_textmap_keys=ch_k
                    )
                ):
                    continue
                if (ospec := st.reader_to_spec(old_rd, _EXCEL_PATHS)) is not None and len(
                    cands
                ) >= 8:
                    plans.append((ch, ospec, sd, ch_k["CHS"] | ch_k["EN"], cands))
                else:
                    serial_specs.append((ch, old_rd, oc, nc, sd, (ch_k, cands)))
            if not plans:
                return
            pby = {ch: (ospec, sd, uc) for ch, ospec, sd, uc, _ in plans}
            tag = "_".join(pby)
            weighted = [((ch, n), sd[n].byte_size) for ch, _, sd, _, cs in plans for n in cs]
            for si, pair_sub in enumerate(_lpt_shards(weighted, diff_shards)):
                by_ch: dict[Channel, list[str]] = {}
                for ch, n in pair_sub:
                    by_ch.setdefault(ch, []).append(n)
                jobs: list[_DiffJob] = [
                    (
                        ch,
                        pby[ch][0],
                        base_pair,
                        (delta_p[(ch, "CHS")], delta_p[(ch, "EN")]),
                        dump_msgpack(
                            tmp_dir / f"snap_{tag}_{ch}_{si}.mp",
                            {
                                n: msgspec.structs.replace(
                                    s,
                                    ref_positions={}
                                    if s.ref_positions.keys().isdisjoint(pby[ch][2])
                                    else dict.fromkeys(s.ref_positions.keys() & pby[ch][2], (1, 1)),
                                )
                                if s.ref_positions
                                else s
                                for n in sub
                                for s in (pby[ch][1][n],)
                            },
                        ),
                        sub,
                    )
                    for ch, sub in by_ch.items()
                ]
                fut = executor.submit(
                    _run_excel_joint_diff_task, jobs, str(tmp_dir / f"out_{tag}_{si}.mp")
                )
                diff_futures.append(fut)
                all_futures.append(fut)

        def _drain_chs() -> None:
            nonlocal chs_next
            cur = chs_next
            chs_agg.merge_chunk(
                load_msgpack(chs_ready.pop(cur), ta.ChunkAggregationData, unlink=True)
            )
            chs_next += len(chs_tail) if cur == chs_tail_idx else 1

        def _wait_en() -> bool:
            if en_final_f is not None or en_final_p is not None:
                return False
            en_p = sum(
                1
                for f in pending
                if (f in chunk_meta and chunk_meta[f][0] == "EN")
                or (f in str_meta and str_meta[f].isdigit())
            )
            return en_p <= 2 and (len(sub_futs) == len(sub_groups) or en_p == 1)

        def _submit_merge(paths: list[str], loc: Locale, fname: str, tag: str) -> None:
            f = executor.submit(_run_merge_worker, paths, loc, str(tmp_dir / fname))
            str_meta[f] = tag
            pending.add(f)
            all_futures.append(f)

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
                    if tag == "EX":
                        excel_rem -= 1
                        rp, bp = load_msgpack(
                            op,
                            tuple[
                                dict[str, tx_ex.ExcelSnapshotFileData],
                                dict[str, tx_ex.ExcelSnapshotFileData],
                            ],
                            unlink=True,
                        )
                        rel_excel.update(rp)
                        if beta_excel is not None:
                            beta_excel.update(bp)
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
                en_final_f is None
                and en_final_p is None
                and len(sub_done) == len(sub_groups)
                and all(i in en_ready for i in rem_en)
            ):
                if en_n == 1:
                    en_final_p = en_ready[0]
                else:
                    ins = [
                        p
                        for _, p in sorted(
                            [
                                *((grp[0], sub_done[gi]) for gi, grp in enumerate(sub_groups)),
                                *((i, en_ready[i]) for i in rem_en),
                            ]
                        )
                    ]
                    en_final_f = executor.submit(
                        _run_merge_worker, ins, "EN", str(tmp_dir / "en_all.mp")
                    )
                    all_futures.append(en_final_f)
            if en_final_f is not None or en_final_p is not None or len(pending) < workers:
                _try_early_diffs()
            if chs_next in chs_ready and not _wait_en():
                _drain_chs()
        _try_early_diffs()
        while chs_next in chs_ready:
            _drain_chs()

        merged_vers = _merge_versions(
            chs_agg.version_presence(), [v for i in range(en_n) for v in en_vers[i]]
        )
        chs_n_dt = chs_agg.distinct_count
        chs_data = chs_agg.finalize(merged_versions=merged_vers, doc_id_offset=0)
        texts = ["", *(dt.text for dt in chs_data.distinct_texts)]
        chs_cl = _build_cl(chs_data.captured_snapshots, chs_data, texts, ("CHS",))
        merged_excel = tx_ex.merge_excel_snapshot_data(
            rel_excel,
            beta_excel,
            first_seen_codes=excel_first_seen,
            default_rel_code=chs_data.latest_rel_code or 0,
            default_beta_code=chs_data.latest_beta_code or 0,
        )
        if en_final_f is not None:
            en_final_p = en_final_f.result()
        assert en_final_p is not None
        en_merged = load_msgpack(en_final_p, ta.ChunkAggregationData, unlink=True)
        texts.extend(en_merged.distinct_texts)
        en_data = ta.finalize_from_chunk(
            en_merged,
            merged_versions=merged_vers,
            doc_id_offset=chs_n_dt,
            capture_version_codes=capture_codes,
        )
        del en_merged
        serial_specs.extend(
            (ch, st.narrow_reader(ord_, _EXCEL_PATHS), oc, nc, sd, None)
            for ch, ord_, oc, nc, sd in _diff_specs(timeline, chs_data, rel_excel, beta_excel)
            if ch not in launched
        )
    return chs_data, en_data, merged_excel, readable_titles, texts, chs_cl


def _run_serial(
    tl: st.SnapshotTimeline,
    rel_map: sm.FieldMapping,
    beta_map: sm.FieldMapping | None,
    subs: SubstitutionTable,
    cap_codes: set[int],
    serial_specs: list[_SerialDiff],
    preboot: Mapping[Channel, TextBootDataLike] | None,
) -> tuple[
    ta.AggregatedTextData,
    ta.AggregatedTextData,
    tuple[list[bm.ExcelFileRow], list[bm.ExcelRefRow], list[bm.ExcelFileContentRow]],
    list[bm.ReadableTitleRow],
    list[str],
    list[bm.ChangelogEntryRow] | None,
]:
    manual, ttms, vhs, _, _ = _boot_and_titles(
        tl, rel_map, beta_map, preboot, None, None, 1, [], False
    )
    titles = _extract_titles(tl, rel_map, beta_map, ttms, manual, subs)
    rel_ex = tx_ex.extract_excel_snapshot_data(
        tl.latest_rel.primary_reader, (), valid_text_hashes=vhs["REL"]
    )
    beta_ex = (
        tx_ex.extract_excel_snapshot_data(
            tl.latest_beta.primary_reader, (), valid_text_hashes=vhs["BETA"]
        )
        if tl.latest_beta and "BETA" in vhs
        else None
    )
    first_seen = tx_ex.collect_excel_first_seen_codes(
        [(s.version.code, s.primary_reader) for s in tl.snapshots]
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
        for i, s in enumerate(tl.snapshots)
    ]
    c_agg, e_agg = (_stream_into_aggregator(entries, loc, manual[loc], subs)[0] for loc in LOCALES)
    mvers = _merge_versions(c_agg.version_presence(), e_agg.version_presence())
    c_data = c_agg.finalize(merged_versions=mvers, doc_id_offset=0, capture_version_codes=cap_codes)
    e_data = e_agg.finalize(
        merged_versions=mvers,
        doc_id_offset=len(c_data.distinct_texts),
        capture_version_codes=cap_codes,
    )
    texts = ["", *(d.text for d in c_data.distinct_texts), *(d.text for d in e_data.distinct_texts)]
    merged_excel = tx_ex.merge_excel_snapshot_data(
        rel_ex,
        beta_ex,
        first_seen_codes=first_seen,
        default_rel_code=c_data.latest_rel_code or 0,
        default_beta_code=c_data.latest_beta_code or 0,
    )
    serial_specs.extend((*sp, None) for sp in _diff_specs(tl, c_data, rel_ex, beta_ex))
    return c_data, e_data, merged_excel, titles, texts, None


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

    def _eff_codes(target: st.Snapshot | None, base: st.Snapshot | None) -> set[int]:
        if target is None or base is None:
            return set()
        cands = [
            s
            for s in snaps
            if s.seq_idx < base.seq_idx
            and (base.version.channel == "BETA" or s.version.channel == "REL")
        ]
        preds = (
            lambda s: s.has_textmap,
            lambda s: s.readable_version == s.version and s.has_readable,
            lambda s: s.has_subtitle,
        )
        return {base.version.code} | {
            fb
            for pred in preds
            if pred(target)
            and not pred(base)
            and (fb := next((s.version.code for s in reversed(cands) if pred(s)), None)) is not None
        }

    cap_codes = (
        {s.version.code for s in (lrel, lbeta) if s}
        | _eff_codes(lrel, timeline.previous_rel)
        | _eff_codes(lbeta, timeline.previous_beta_base)
    )
    if max_workers is not None and max_workers < 1:
        raise ValueError("max_workers must be >= 1")
    w_cap = max_workers if max_workers is not None else resolve_build_concurrency().text_workers
    workers = 1 if len(snaps) <= 1 else max(1, min(w_cap, len(snaps)))
    tasks_by_loc: dict[Locale, list[_SnapTask]] | None = None
    if workers > 1:
        opt = {loc: [_snapshot_to_task(s, loc) for s in snaps] for loc in LOCALES}
        if all(all(t is not None for t in tl) for tl in opt.values()):
            tasks_by_loc = {loc: [t for t in tl if t is not None] for loc, tl in opt.items()}

    with contextlib.ExitStack() as stack:
        all_futs: list[_AnyFuture] = []
        diff_futs: list[Future[str]] = []
        serial_specs: list[_SerialDiff] = []
        try:
            if tasks_by_loc is not None:
                tmp_dir = Path(
                    stack.enter_context(
                        tempfile.TemporaryDirectory(
                            prefix="homodgcat_text_", ignore_cleanup_errors=True
                        )
                    )
                )
                pool = (
                    executor
                    if executor is not None
                    else stack.enter_context(spawn_executor(workers))
                )
                chs_d, en_d, merged_excel, titles, texts, pre_chs_cl = _run_parallel(
                    pool,
                    tmp_dir,
                    workers,
                    timeline,
                    tasks_by_loc,
                    rel_map,
                    beta_map,
                    substitutions,
                    cap_codes,
                    diff_futs,
                    all_futs,
                    serial_specs,
                    preloaded_boot,
                    executor is not None,
                )
            else:
                chs_d, en_d, merged_excel, titles, texts, pre_chs_cl = _run_serial(
                    timeline,
                    rel_map,
                    beta_map,
                    substitutions,
                    cap_codes,
                    serial_specs,
                    preloaded_boot,
                )

            with _suspend_gc():
                distinct_texts = chs_d.distinct_texts
                distinct_texts.extend(en_d.distinct_texts)
                text_records = chs_d.text_records
                text_records.extend(en_d.text_records)
                captured = dict(chs_d.captured_snapshots)
                for vc, pm in en_d.captured_snapshots.items():
                    captured.setdefault(vc, {}).update(pm)
                ex_files, ex_refs, ex_contents = merged_excel
                diffs_by_ch: dict[Channel, list[bm.ExcelDiffRow]] = {"REL": [], "BETA": []}
                n_txt = len(texts)
                for ch, old_rd, oc, nc, sd, extra in serial_specs:
                    s_ch, s_cands = extra or (None, None)
                    otms, ntms = (
                        {
                            loc: {
                                k: texts[d]
                                for k, d in captured.get(code, {}).get((loc, "TextMap"), {}).items()
                                if 1 <= d < n_txt
                            }
                            for loc in LOCALES
                        }
                        for code in (oc, nc)
                    )
                    diffs_by_ch[ch].extend(
                        tx_ex.build_excel_channel_diffs(
                            channel=ch,
                            old_reader=old_rd,
                            old_textmaps=otms,
                            new_textmaps=ntms,
                            new_snapshot_data=sd,
                            changed_textmap_keys=s_ch,
                            filenames_subset=s_cands,
                        )
                    )
                if pre_chs_cl is not None:
                    en_cl = _build_cl(captured, chs_d, texts, ("EN",))
                    changelogs = [
                        e
                        for ch in CHANNELS
                        for seq in (pre_chs_cl, en_cl)
                        for e in seq
                        if e.channel == ch
                    ]
                else:
                    changelogs = _build_cl(captured, chs_d, texts)
                texts.clear()
                for fut in diff_futs:
                    for row in load_msgpack(fut.result(), list[bm.ExcelDiffRow], unlink=True):
                        diffs_by_ch[row.channel].append(row)
                excel_diffs = [
                    row
                    for ch in CHANNELS
                    for row in sorted(
                        diffs_by_ch[ch], key=lambda r: (r.filename, 0 if r.locale == "CHS" else 1)
                    )
                ]
        except BaseException:
            for fut in all_futs:
                fut.cancel()
            raise

    def _tm_docs(code: int | None) -> dict[Locale, dict[str, int]] | None:
        return (
            {loc: captured[code].get((loc, "TextMap"), {}) for loc in LOCALES}
            if code is not None and code in captured
            else None
        )

    def _sub_docs(
        code: int | None,
        chs_s: Mapping[Locale, dict[str, int]],
        en_s: Mapping[Locale, dict[str, int]],
    ) -> dict[Locale, dict[str, int]] | None:
        return {"CHS": chs_s.get("CHS", {}), "EN": en_s.get("EN", {})} if code is not None else None

    lr, pr, lb = chs_d.latest_rel_code, chs_d.previous_rel_code, chs_d.latest_beta_code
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
        latest_rel_subtitle_doc_ids=_sub_docs(
            lr, chs_d.latest_rel_subtitles, en_d.latest_rel_subtitles
        ),
        previous_rel_textmap_doc_ids=_tm_docs(pr),
        latest_beta_textmap_doc_ids=_tm_docs(chs_d.effective_latest_beta.get("TextMap")),
        latest_beta_subtitle_doc_ids=_sub_docs(
            lb, chs_d.latest_beta_subtitles, en_d.latest_beta_subtitles
        ),
    )
