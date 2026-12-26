from __future__ import annotations

import contextlib
import functools
import gc
import tempfile
from collections.abc import Generator, Iterable, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, wait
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
    r_spec = (
        st.reader_to_spec(
            snap.readable_reader, p_paths if is_off else (locale, f"Readable/{locale}")
        )
        if has_rd
        else None
    )
    if has_rd and r_spec is None:
        return None
    return (p_spec, r_spec, snap.readable_is_supplementary, inc_sub)


def _partition_chunks[T](items: Sequence[T], requested: int, tail_idx: int | None) -> list[list[T]]:
    total, k_cnt = len(items), max(1, min(requested, len(items)))
    if k_cnt <= 1:
        return [list(items)] if total else []
    tail: list[T] | None = None
    if (
        tail_idx is not None
        and (k_cnt - 1) <= tail_idx < total
        and (total - tail_idx) <= max(6, total // k_cnt + 2)
    ):
        tail, items = list(items[tail_idx:]), items[:tail_idx]
        total, k_cnt = len(items), k_cnt - 1
        if k_cnt == 1:
            return [list(items), tail]
    denom = max(1, total - 1)
    weights = [1.0 + 4.5 * ((i / denom) ** 3.0) for i in range(total)]
    rem_w, parts, start, acc = sum(weights), list[list[T]](), 0, 0.0
    for i, w in enumerate(weights):
        acc += w
        rem_p = k_cnt - len(parts) - 1
        if rem_p > 0 and (
            acc >= (rem_w / (rem_p + 1)) * (0.85 if not parts else 1.0) or total - i - 1 == rem_p
        ):
            parts.append(list(items[start : i + 1]))
            rem_w -= acc
            start, acc = i + 1, 0.0
    if start < total:
        parts.append(list(items[start:]))
    return [*parts, tail] if tail is not None else parts


def _stream_into_aggregator(
    entries: Iterable[_StreamEntry],
    locale: Locale,
    manual: Mapping[str, str],
    subs: SubstitutionTable,
    dump_spec: _DumpSpec | None = None,
) -> tuple[ta.TextAggregator, bool, list[str] | None, list[str] | None]:
    agg = ta.TextAggregator(locales=(locale,))
    caches: tuple[dict[str, str], dict[str, str], dict[str, str]] = ({}, {}, {})
    tm_state, snaps = tx_ext.TextMapDeltaState(), dict[int, dict[str, str]]()
    dump_codes = {c for c in dump_spec[1:] if c is not None} if dump_spec is not None else set()
    base_d, rel_ck, beta_ck = False, None, None
    norm = functools.partial(
        normalize_raw_textmap,
        locale=locale,
        manual_textmap=manual,
        substitutions=subs,
        strict_realnames=True,
    )

    def _dump_ov(base: Mapping[str, str], other: Mapping[str, str], ch: str) -> list[str]:
        assert dump_spec is not None
        ov = {k: v for k, v in other.items() if base.get(k) != v}
        ov.update(dict.fromkeys(base.keys() - other.keys(), ""))
        dump_msgpack(f"{dump_spec[0]}/delta_{ch}_{locale}.mp", ov)
        return list(ov)

    for bit_idx, ver, seq_idx, p_rd, rd_rd, is_supp, inc_sub in entries:
        vl = ver.label
        is_delta, removed, changed = tx_ext.extract_textmap_delta(
            p_rd, locale, version_label=vl, state=tm_state
        )
        rd_fn = (
            tx_ext.extract_readable_supplementary if is_supp else tx_ext.extract_readable_official
        )
        raw_rd = (
            rd_fn(rd_rd, locale, version_label=vl, blob_cache=caches[int(is_supp)]) if rd_rd else {}
        )
        raw_sub = (
            tx_ext.extract_subtitle(p_rd, locale, version_label=vl, blob_cache=caches[2])
            if inc_sub
            else {}
        )
        agg.add_snapshot(
            ver, seq_idx, bit_idx, locale, changed, norm, raw_rd, raw_sub, (is_delta, removed)
        )
        if dump_spec is not None and (code := ver.code) in dump_codes:
            d_dir, bcode, ro, bn = dump_spec
            cur_t = snaps[code] = agg.active_textmap_texts(locale)
            if code == bcode:
                dump_msgpack(f"{d_dir}/base_{locale}.mp", cur_t)
                base_d = True
                if ro in snaps and ro != code:
                    rel_ck = _dump_ov(cur_t, snaps.pop(ro), "REL")
            if code == bn and bcode in snaps:
                beta_ck = _dump_ov(snaps[bcode], cur_t, "BETA")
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
            (
                bi,
                ver,
                si,
                pr,
                None if rs is None else pr if rs == ps else open_r(rs, sessions),
                is_supp,
                inc_sub,
            )
            for bi, ver, si, (ps, rs, is_supp, inc_sub) in items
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
        data = tx_ex.extract_excel_snapshot_data(
            st.open_reader_from_spec(spec, sessions),
            (),
            valid_text_hashes=set(load_msgpack(vh_p, list[int])),
            eligible_subset=sub,
        )
        return dump_msgpack(out_p, data)


def _run_excel_joint_diff_task(td: str, jobs: list[_DiffJob], out_p: str) -> str:
    with st.git_sessions() as sessions, _suspend_gc():
        btms = {loc: load_msgpack(f"{td}/base_{loc}.mp", dict[str, str]) for loc in LOCALES}
        bvh = tx_ex.build_valid_hash_ints(btms["CHS"].keys() | btms["EN"].keys())
        rows: list[bm.ExcelDiffRow] = []
        for ch, ospec, snap_p, subset in jobs:
            ovs = {
                loc: load_msgpack(f"{td}/delta_{ch}_{loc}.mp", dict[str, str]) for loc in LOCALES
            }
            ov_tms: dict[Locale, dict[str, str]] = {}
            for loc in LOCALES:
                d = dict(btms[loc]) if (ov := ovs[loc]) else btms[loc]
                for k, v in ov.items():
                    if v:
                        d[k] = v
                    else:
                        d.pop(k, None)
                ov_tms[loc] = d
            old_tms, new_tms = (btms, ov_tms) if ch == "BETA" else (ov_tms, btms)
            rows.extend(
                tx_ex.build_excel_channel_diffs(
                    channel=ch,
                    old_reader=st.open_reader_from_spec(ospec, sessions),
                    old_textmaps=old_tms,
                    new_textmaps=new_tms,
                    new_snapshot_data=load_msgpack(
                        snap_p, dict[str, tx_ex.ExcelSnapshotFileData], unlink=True
                    ),
                    old_valid_text_hashes=bvh
                    if ch == "BETA"
                    else tx_ex.build_valid_hash_ints(ov_tms["CHS"].keys() | ov_tms["EN"].keys()),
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

    with contextlib.ExitStack() as stack:
        stack.enter_context(_suspend_gc())
        all_futs: list[Future[_ChunkResult] | Future[str]] = []
        diff_futs: list[Future[str]] = []
        launched: set[Channel] = set()
        try:
            if tasks_by_loc is None:
                titles = _titles()
                rel_ex = tx_ex.extract_excel_snapshot_data(
                    lrel.primary_reader, (), valid_text_hashes=vhs["REL"]
                )
                beta_ex = (
                    tx_ex.extract_excel_snapshot_data(
                        lbeta.primary_reader, (), valid_text_hashes=vhs["BETA"]
                    )
                    if lbeta and "BETA" in vhs
                    else None
                )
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
                texts = [
                    "",
                    *(d.text for d in chs_d.distinct_texts),
                    *(d.text for d in en_d.distinct_texts),
                ]
            else:
                td = stack.enter_context(
                    tempfile.TemporaryDirectory(
                        prefix="homodgcat_text_", ignore_cleanup_errors=True
                    )
                )
                pool = executor or stack.enter_context(spawn_executor(workers))
                n_loc = min(_MAX_CHUNKS_PER_LOCALE, max(1, (workers + 1) // 2))
                prev_code = timeline.previous_rel.version.code if timeline.previous_rel else None
                tail_idx = (
                    next((i for i, s in enumerate(snaps) if s.version.code == prev_code), None)
                    if lrel.has_textmap and prev_code is not None
                    else None
                )
                lrel_c, lbeta_c = lrel.version.code, lbeta.version.code if lbeta else None
                dspec: _DumpSpec = (td, lrel_c, prev_code, lbeta_c)
                chunk_meta: dict[Future[_ChunkResult], tuple[Locale, int]] = {}
                en_n = 0
                for loc in LOCALES:
                    chunks = _partition_chunks(
                        [
                            (i, s.version, s.seq_idx, t)
                            for i, (s, t) in enumerate(zip(snaps, tasks_by_loc[loc], strict=True))
                        ],
                        min(n_loc, max(1, len(snaps) // 2)) if n_loc > 1 else 1,
                        tail_idx,
                    )
                    en_n = n_c = len(chunks)
                    order = (
                        [n_c - 1, 0, *range(n_c - 2, 0, -1)]
                        if n_c >= 3
                        else list(range(n_c - 1, -1, -1))
                    )
                    for idx in order:
                        fut = pool.submit(
                            _run_chunk_worker,
                            chunks[idx],
                            loc,
                            manual[loc],
                            substitutions,
                            f"{td}/{loc}_{idx}.mp",
                            dspec
                            if lrel.has_textmap
                            and any(v.code == lrel_c for _, v, _, _ in chunks[idx])
                            else None,
                        )
                        chunk_meta[fut] = (loc, idx)
                        all_futs.append(fut)

                ex_meta: dict[Future[str], Channel] = {}
                ex_rem: dict[Channel, int] = {"REL": 0, "BETA": 0}
                for ch, snap in zip(CHANNELS, (lrel, lbeta), strict=True):
                    if not (snap and vhs.get(ch)):
                        continue
                    spec = st.reader_to_spec(snap.primary_reader, _EXCEL_PATHS)
                    eligs = tx_ex.list_eligible_excel_files(
                        st.narrow_reader(snap.primary_reader, _EXCEL_PATHS)
                    )
                    if spec is None or not eligs:
                        continue
                    vh_p = dump_msgpack(f"{td}/vh_{ch}.mp", list(vhs[ch]))
                    for i in range(3):
                        if sub := eligs[i::3]:
                            ef = pool.submit(
                                _run_excel_worker, spec, vh_p, sub, f"{td}/ex_{ch}_{i}.mp"
                            )
                            ex_meta[ef], ex_rem[ch] = ch, ex_rem[ch] + 1
                            all_futs.append(ef)

                titles = _titles()
                first_seen = tx_ex.collect_excel_first_seen_codes(
                    [(s.version.code, s.primary_reader) for s in snaps]
                )
                rel_ex: _ExcelMap = {}
                beta_ex: _ExcelMap | None = {} if lbeta is not None else None
                chs_agg = ta.ChunkMerger(locale="CHS", capture_version_codes=cap_codes)
                chs_ready: dict[int, str] = {}
                en_ready: dict[int, str] = {}
                en_vers: dict[int, list[bm.VersionRow]] = {}
                chs_next, en_mid = 0, en_n - 2 if en_n >= 4 else 0
                en_pre_f: Future[str] | None = None
                en_pre_p: str | None = None
                en_final_f: Future[str] | None = None
                base_ready = set[Locale]()
                delta_ck: dict[Channel, dict[Locale, set[str]]] = {"REL": {}, "BETA": {}}
                pending: set[Future[_ChunkResult] | Future[str]] = {*chunk_meta, *ex_meta}

                def _try_early_diffs() -> None:
                    if len(base_ready) < 2:
                        return
                    pby: dict[Channel, tuple[st.SnapshotReaderSpec, _ExcelMap, set[str]]] = {}
                    weighted: list[tuple[tuple[Channel, str], int]] = []
                    for ch, old_s, sd in (
                        ("REL", timeline.previous_rel, rel_ex),
                        ("BETA", lrel, beta_ex),
                    ):
                        if (
                            ch in launched
                            or ex_rem[ch] > 0
                            or len(delta_ck[ch]) < 2
                            or not (old_s and sd is not None)
                        ):
                            continue
                        old_rd = st.narrow_reader(old_s.primary_reader, _EXCEL_PATHS)
                        cands = tx_ex.plan_excel_channel_diff_filenames(
                            old_reader=old_rd,
                            new_snapshot_data=sd,
                            changed_textmap_keys=delta_ck[ch],
                        )
                        if not cands:
                            launched.add(ch)
                        elif (
                            len(cands) >= 8
                            and (ospec := st.reader_to_spec(old_rd, _EXCEL_PATHS)) is not None
                        ):
                            launched.add(ch)
                            pby[ch] = (ospec, sd, delta_ck[ch]["CHS"] | delta_ck[ch]["EN"])
                            weighted.extend(((ch, n), sd[n].byte_size) for n in cands)
                    if not pby:
                        return
                    tag = "_".join(pby)
                    ws = [pair for pair, _ in sorted(weighted, key=lambda p: -p[1])]
                    cnt = max(1, min(8, max(1, workers - 1), len(ws)))
                    for si in range(cnt):
                        by_ch: dict[Channel, list[str]] = {}
                        for ch, n in ws[si::cnt]:
                            by_ch.setdefault(ch, []).append(n)
                        jobs: list[_DiffJob] = [
                            (
                                ch,
                                ospec,
                                dump_msgpack(
                                    f"{td}/snap_{tag}_{ch}_{si}.mp",
                                    {
                                        n: msgspec.structs.replace(
                                            sd[n],
                                            ref_positions=dict.fromkeys(
                                                sd[n].ref_positions.keys() & uc, (1, 1)
                                            ),
                                        )
                                        for n in sub
                                    },
                                ),
                                sub,
                            )
                            for ch, sub in by_ch.items()
                            for ospec, sd, uc in (pby[ch],)
                        ]
                        f = pool.submit(
                            _run_excel_joint_diff_task, td, jobs, f"{td}/out_{tag}_{si}.mp"
                        )
                        diff_futs.append(f)
                        all_futs.append(f)

                def _drain_chs() -> None:
                    nonlocal chs_next
                    chs_agg.merge_chunk(
                        load_msgpack(chs_ready.pop(chs_next), ta.ChunkAggregationData, unlink=True)
                    )
                    chs_next += 1

                while pending:
                    t_out = 0.0 if chs_next in chs_ready else None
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
                        elif en_pre_f is not None and fut is en_pre_f:
                            en_pre_p = en_pre_f.result()
                        else:
                            ch = ex_meta[fut]
                            ex_rem[ch] -= 1
                            part = load_msgpack(
                                fut.result(), dict[str, tx_ex.ExcelSnapshotFileData], unlink=True
                            )
                            if (dst := rel_ex if ch == "REL" else beta_ex) is not None:
                                dst.update(part)
                    if en_n > 1 and en_final_f is None:
                        if len(en_ready) == en_n and (en_pre_f is None or en_pre_p is not None):
                            en_paths = (
                                [en_pre_p, *(en_ready[i] for i in range(en_mid, en_n))]
                                if en_pre_p is not None
                                else [en_ready[i] for i in range(en_n)]
                            )
                            en_final_f = pool.submit(
                                _run_merge_worker, en_paths, "EN", f"{td}/en_all.mp"
                            )
                            all_futs.append(en_final_f)
                        elif (
                            en_mid
                            and en_pre_f is None
                            and all(i in en_ready for i in range(en_mid))
                        ):
                            en_pre_f = pool.submit(
                                _run_merge_worker,
                                [en_ready[i] for i in range(en_mid)],
                                "EN",
                                f"{td}/en_pre.mp",
                            )
                            pending.add(en_pre_f)
                            all_futs.append(en_pre_f)
                    _try_early_diffs()
                    if chs_next in chs_ready:
                        _drain_chs()
                while chs_next in chs_ready:
                    _drain_chs()
                mvers = _merge_versions(
                    chs_agg.version_presence(), [v for i in range(en_n) for v in en_vers[i]]
                )
                chs_d = chs_agg.finalize(merged_versions=mvers, doc_id_offset=0)
                texts = ["", *(dt.text for dt in chs_d.distinct_texts)]
                en_merged = load_msgpack(
                    en_final_f.result() if en_final_f is not None else en_ready[0],
                    ta.ChunkAggregationData,
                    unlink=True,
                )
                texts.extend(en_merged.distinct_texts)
                en_d = ta.finalize_from_chunk(
                    en_merged,
                    merged_versions=mvers,
                    doc_id_offset=len(chs_d.distinct_texts),
                    capture_version_codes=cap_codes,
                )

            lr, pr, lb = chs_d.latest_rel_code, chs_d.previous_rel_code, chs_d.latest_beta_code
            ex_files, ex_refs, ex_contents = tx_ex.merge_excel_snapshot_data(
                rel_ex,
                beta_ex,
                first_seen_codes=first_seen,
                default_rel_code=lr or 0,
                default_beta_code=lb or 0,
            )
            distinct_texts = chs_d.distinct_texts
            distinct_texts.extend(en_d.distinct_texts)
            text_records = chs_d.text_records
            text_records.extend(en_d.text_records)
            captured = dict(chs_d.captured_snapshots)
            for vc, pm in en_d.captured_snapshots.items():
                captured.setdefault(vc, {}).update(pm)
            diffs_by_ch: dict[Channel, list[bm.ExcelDiffRow]] = {"REL": [], "BETA": []}
            n_txt = len(texts)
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
                            if 1 <= d < n_txt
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
            for fut in all_futs:
                fut.cancel()
            raise

    def _tm_docs(code: int | None) -> dict[Locale, dict[str, int]] | None:
        return (
            {loc: captured[code].get((loc, "TextMap"), {}) for loc in LOCALES}
            if code is not None and code in captured
            else None
        )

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
