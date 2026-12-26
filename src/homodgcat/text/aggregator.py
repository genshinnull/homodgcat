from __future__ import annotations

import itertools
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import override

import msgspec

from homodgcat.bundle import models as bm
from homodgcat.core.types import LOCALES, TEXT_SOURCES, Locale, TextSource
from homodgcat.core.version import Version

type _Normalizer = Callable[[Mapping[str, str]], tuple[list[tuple[str, str]], dict[str, str]]]
type _CapturedMap = dict[int, dict[tuple[Locale, TextSource], dict[str, int]]]

_SOURCE_HAS_ATTRS: tuple[str, ...] = ("has_textmap", "has_readable", "has_subtitle")


class ChunkAggregationData(msgspec.Struct):
    locale: Locale
    versions: list[bm.VersionRow]
    distinct_sources: bytes
    distinct_texts: list[str]
    distinct_rubies: dict[int, str]
    distinct_first_seen_codes: list[int]
    distinct_version_masks: list[int]
    record_sources: bytes
    record_doc_ids: list[int]
    record_keys: list[str]
    record_first_seen_codes: list[int]
    record_version_masks: list[int]
    version_cap: dict[int, dict[TextSource, dict[str, int]]]


@dataclass(slots=True)
class SourceDeltaCache:
    prev_raw: dict[str, str]
    active: dict[str, tuple[int, int, int]]
    prefix_or: list[int]


@dataclass(slots=True)
class AggregatedTextData:
    versions: list[bm.VersionRow]
    distinct_texts: list[bm.DistinctTextRow]
    text_records: list[bm.TextRecordRow]
    captured_snapshots: _CapturedMap
    latest_rel_code: int | None
    previous_rel_code: int | None
    latest_beta_code: int | None
    previous_beta_base_code: int | None
    effective_latest_rel: dict[TextSource, int | None]
    effective_latest_beta: dict[TextSource, int | None]
    latest_rel_subtitles: dict[Locale, dict[str, int]]
    latest_beta_subtitles: dict[Locale, dict[str, int]]


def _format_mask(mask: int, present: tuple[list[int], list[str]], cache: dict[int, str]) -> str:
    if not mask:
        return ""
    if (cached := cache.get(mask)) is not None:
        return cached
    indices, labels = present
    parts, start, end = list[str](), -1, -1
    for pos, slot in enumerate(indices):
        if (mask >> slot) & 1:
            start, end = pos if start == -1 else start, pos
        elif start != -1:
            parts.append(labels[start] if start == end else f"{labels[start]}-{labels[end]}")
            start = -1
    if start != -1:
        parts.append(labels[start] if start == end else f"{labels[start]}-{labels[end]}")
    res = cache[mask] = ", ".join(parts)
    return res


def _finalize_from_chunk(
    chunk: ChunkAggregationData,
    *,
    merged_versions: Sequence[bm.VersionRow],
    doc_id_offset: int = 0,
    capture_version_codes: Iterable[int] = (),
    captured_override: _CapturedMap | None = None,
    locales: tuple[Locale, ...] | None = None,
    distinct_locales: list[Locale] | None = None,
    record_locales: list[Locale] | None = None,
) -> AggregatedTextData:
    versions = list(merged_versions)
    active_locs = locales if locales is not None else (chunk.locale,)
    cap_in: _CapturedMap = (
        captured_override
        if captured_override is not None
        else {
            c: {(chunk.locale, s): d for s, d in sm.items()} for c, sm in chunk.version_cap.items()
        }
    )
    rel_idx = [(i, v) for i, v in enumerate(versions) if v.channel == "REL"]
    beta_idx = [(i, v) for i, v in enumerate(versions) if v.channel == "BETA"]
    lr_code, pr_code = (
        rel_idx[-1][1].code if rel_idx else None,
        rel_idx[-2][1].code if len(rel_idx) >= 2 else None,
    )
    lb_code = beta_idx[-1][1].code if beta_idx else None
    pb_code = beta_idx[-2][1].code if len(beta_idx) >= 2 else (lr_code if beta_idx else None)
    rel_mask = sum(1 << i for i, _ in rel_idx)
    eff_rel, eff_beta = dict[TextSource, int | None](), dict[TextSource, int | None]()
    rel_bits, beta_bits = list[int](), list[int]()
    rel_pres, all_pres = list[tuple[list[int], list[str]]](), list[tuple[list[int], list[str]]]()
    for sc, src in enumerate(TEXT_SOURCES):
        attr = _SOURCE_HAS_ATTRS[sc]
        rc, rb = next(
            ((v.code, 1 << i) for i, v in reversed(rel_idx) if getattr(v, attr)), (None, 0)
        )
        bc, bb = (
            (None, 0)
            if not beta_idx
            else next(
                ((v.code, 1 << i) for i, v in reversed(beta_idx) if getattr(v, attr)), (rc, rb)
            )
        )
        eff_rel[src], eff_beta[src] = rc, bc
        rel_bits.append(rb)
        beta_bits.append(bb)
        ai = [i for i, v in enumerate(versions) if getattr(v, attr)]
        ri = [i for i in ai if versions[i].channel == "REL"]
        all_pres.append((ai, [versions[i].label for i in ai]))
        rel_pres.append((ri, [versions[i].label for i in ri]))

    is_single, sloc = len(active_locs) == 1, active_locs[0]
    has_rub, rub_get = bool(chunk.distinct_rubies), chunk.distinct_rubies.get
    d_cls, r_cls = bm.DistinctTextRow, bm.TextRecordRow
    flag_cache: list[dict[int, tuple[TextSource, bool, bool, bool]]] = [{}, {}, {}]
    tm_fget = flag_cache[0].get
    d_rows, base_did = list[bm.DistinctTextRow](), doc_id_offset + 1
    app_d = d_rows.append
    d_locs: Iterable[Locale] = (
        distinct_locales if distinct_locales is not None else itertools.repeat(sloc)
    )
    for idx, sc, text, fs, mask, loc in zip(
        itertools.count(),
        chunk.distinct_sources,
        chunk.distinct_texts,
        chunk.distinct_first_seen_codes,
        chunk.distinct_version_masks,
        d_locs,
        strict=False,
    ):
        if (fl := (tm_fget(mask) if sc == 0 else flag_cache[sc].get(mask))) is None:
            fl = flag_cache[sc][mask] = (
                TEXT_SOURCES[sc],
                bool(mask & rel_bits[sc]),
                bool(mask & beta_bits[sc]),
                bool(mask & rel_mask),
            )
        app_d(
            d_cls(
                doc_id=base_did + idx,
                locale=loc,
                text_source=fl[0],
                text=text,
                ruby_json=rub_get(idx, "") if has_rub else "",
                value_first_seen_code=fs,
                in_latest_rel=fl[1],
                in_latest_beta=fl[2],
                has_rel=fl[3],
            )
        )

    cap_codes = set(capture_version_codes)
    cap_recs = [
        (
            v.code,
            1 << i,
            {(loc, src): dict[str, int]() for loc in active_locs for src in TEXT_SOURCES},
        )
        for i, v in enumerate(versions)
        if v.code in cap_codes and v.code not in cap_in
    ]
    cap_union = sum(bit for _, bit, _ in cap_recs)
    cap_buckets = tuple((bit, b) for _, bit, b in cap_recs)
    has_f4 = is_single and len(cap_buckets) == 4
    ft0, ft1, ft2, ft3 = (
        tuple(cap_buckets[j][1][(sloc, "TextMap")] for j in range(4))
        if has_f4
        else ({}, {}, {}, {})
    )
    rel_sc, all_sc = [dict[int, str]() for _ in range(3)], [dict[int, str]() for _ in range(3)]
    mcache: list[
        dict[int, tuple[TextSource, str, str, bool, bool, bool, bool, tuple[dict[str, int], ...]]]
    ] = [{}, {}, {}]
    tm_mget = mcache[0].get
    rel_subs: dict[Locale, dict[str, int]] = {"CHS": {}, "EN": {}}
    beta_subs: dict[Locale, dict[str, int]] = {"CHS": {}, "EN": {}}
    r_rows: list[bm.TextRecordRow] = []
    app_r = r_rows.append
    r_locs: Iterable[Locale] = (
        record_locales if record_locales is not None else itertools.repeat(sloc)
    )
    for sc, did, tk, fs, mask, loc in zip(
        chunk.record_sources,
        chunk.record_doc_ids,
        chunk.record_keys,
        chunk.record_first_seen_codes,
        chunk.record_version_masks,
        r_locs,
        strict=False,
    ):
        if (meta := (tm_mget(mask) if sc == 0 else mcache[sc].get(mask))) is None:
            matched, src_str = mask & cap_union, TEXT_SOURCES[sc]
            cf = has_f4 and sc == 0 and matched == cap_union
            ct = (
                tuple(b[(sloc, src_str)] for bit, b in cap_buckets if matched & bit)
                if is_single and matched and not cf
                else ()
            )
            meta = mcache[sc][mask] = (
                src_str,
                _format_mask(mask & rel_mask, rel_pres[sc], rel_sc[sc]),
                _format_mask(mask, all_pres[sc], all_sc[sc]),
                bool(mask & rel_bits[sc]),
                bool(mask & beta_bits[sc]),
                bool(mask & rel_mask),
                cf,
                ct,
            )
        src_str, sr, sa, in_rel, in_beta, has_rel, cf, ct = meta
        gdid = did + doc_id_offset if doc_id_offset else did
        app_r(
            r_cls(
                doc_id=gdid,
                locale=loc,
                text_source=src_str,
                text_key=tk,
                pair_first_seen_code=fs,
                spans_rel=sr,
                spans_all=sa,
                in_latest_rel=in_rel,
                in_latest_beta=in_beta,
                has_rel=has_rel,
            )
        )
        if sc == 2:
            if in_rel:
                rel_subs[loc][tk] = gdid
            if in_beta:
                beta_subs[loc][tk] = gdid
        if cf:
            ft0[tk] = ft1[tk] = ft2[tk] = ft3[tk] = gdid
        elif ct:
            for bkt in ct:
                bkt[tk] = gdid
        elif not is_single and (matched := mask & cap_union):
            pair = (loc, src_str)
            for bit, b in cap_buckets:
                if matched & bit:
                    b[pair][tk] = gdid

    cap_out: _CapturedMap = (
        dict(cap_in)
        if doc_id_offset == 0
        else {
            c: {p: {k: d + doc_id_offset for k, d in dm.items()} for p, dm in pm.items()}
            for c, pm in cap_in.items()
        }
    )
    for vc, _, b in cap_recs:
        cap_out[vc] = {pair: bkt for pair, bkt in b.items() if bkt}
    return AggregatedTextData(
        versions,
        d_rows,
        r_rows,
        cap_out,
        lr_code,
        pr_code,
        lb_code,
        pb_code,
        eff_rel,
        eff_beta,
        rel_subs,
        beta_subs,
    )


def finalize_from_chunk(
    chunk: ChunkAggregationData,
    *,
    merged_versions: Sequence[bm.VersionRow],
    doc_id_offset: int = 0,
    capture_version_codes: Iterable[int] = (),
) -> AggregatedTextData:
    return _finalize_from_chunk(
        chunk,
        merged_versions=merged_versions,
        doc_id_offset=doc_id_offset,
        capture_version_codes=capture_version_codes,
    )


class TextAggregator:
    def __init__(
        self, *, capture_version_codes: Iterable[int] = (), locales: tuple[Locale, ...] = LOCALES
    ) -> None:
        self._capture_codes, self._locales, self._multi = (
            set(capture_version_codes),
            locales,
            len(locales) > 1,
        )
        self._captured: _CapturedMap = {}
        self._versions: list[bm.VersionRow] = []
        self._last_code: int | None = None
        self._plain: dict[Locale, list[dict[str, int]]] = {loc: [{}, {}, {}] for loc in locales}
        self._ruby: dict[Locale, list[dict[tuple[str, str], int]]] = {
            loc: [{}, {}, {}] for loc in locales
        }
        self._rec_by_doc: list[int | dict[str, int] | None] = [None]
        self._pending: dict[tuple[Locale, TextSource], SourceDeltaCache] = {}
        self._reset_columns()

    def _reset_columns(self) -> None:
        self._d_src, self._d_txt, self._d_rub = bytearray(), list[str](), dict[int, str]()
        self._d_fs, self._d_msk = list[int](), list[int]()
        self._r_src, self._r_did, self._r_key = bytearray(), list[int](), list[str]()
        self._r_fs, self._r_msk = list[int](), list[int]()
        self._d_loc: list[Locale] | None = list[Locale]() if self._multi else None
        self._r_loc: list[Locale] | None = list[Locale]() if self._multi else None

    @property
    def distinct_count(self) -> int:
        return len(self._d_txt)

    def version_presence(self) -> list[bm.VersionRow]:
        return list(self._versions)

    def active_textmap_texts(self, locale: Locale) -> dict[str, str]:
        if (state := self._pending.get((locale, "TextMap"))) is None:
            return {}
        d_txt = self._d_txt
        return {k: d_txt[e[0]] for k, e in state.active.items()}

    def _flush_active(
        self, active: dict[str, tuple[int, int, int]], po: list[int], end_p: int
    ) -> None:
        if active and len(po) > 2:
            spans, dm, rm = [end_p ^ p for p in po], self._d_msk, self._r_msk
            for di, ri, sp in active.values():
                if span := spans[sp]:
                    dm[di] |= span
                    rm[ri] |= span
        active.clear()

    def _retire(self, state: SourceDeltaCache, keys: Iterable[str], end_p: int) -> None:
        apop, po, dm, rm = state.active.pop, state.prefix_or, self._d_msk, self._r_msk
        for k in keys:
            if (e := apop(k, None)) is not None and (span := end_p ^ po[e[2]]):
                dm[e[0]] |= span
                rm[e[1]] |= span

    def _flush_partition(self, key: tuple[Locale, TextSource]) -> None:
        if (state := self._pending.pop(key, None)) is not None:
            self._flush_active(state.active, state.prefix_or, state.prefix_or[-1])
            state.prev_raw, state.prefix_or = {}, [0]

    def _flush_all(self) -> None:
        for key in list(self._pending):
            self._flush_partition(key)

    def _ingest_items(
        self,
        locale: Locale,
        src: TextSource,
        code: int,
        bit: int,
        items: Sequence[tuple[str, str]],
        rubies: Mapping[str, str],
        active_out: dict[str, tuple[int, int, int]],
        start_pos: int,
    ) -> None:
        sc = bm.TEXT_SOURCE_TO_CODE[src]
        plain, ruby = self._plain[locale][sc], self._ruby[locale][sc]
        pget, rget, rubget, hrub = plain.get, ruby.get, rubies.get, bool(rubies)
        d_src, d_txt, d_rub = self._d_src, self._d_txt, self._d_rub
        d_fs, d_msk, d_loc = self._d_fs, self._d_msk, self._d_loc
        r_src, r_did, r_key = self._r_src, self._r_did, self._r_key
        r_fs, r_msk, r_loc, rbd = self._r_fs, self._r_msk, self._r_loc, self._rec_by_doc
        next_did, next_rec = len(d_txt) + 1, len(r_key)
        for tk, text in items:
            if not text:
                continue
            rj = rubget(tk, "") if hrub else ""
            if (did := rget((text, rj)) if rj else pget(text)) is None:
                did, next_did = next_did, next_did + 1
                if rj:
                    ruby[(text, rj)], d_rub[did - 1] = did, rj
                else:
                    plain[text] = did
                d_src.append(sc)
                d_txt.append(text)
                d_fs.append(code)
                d_msk.append(bit)
                if d_loc is not None:
                    d_loc.append(locale)
                rec_idx = next_rec
                rbd.append(rec_idx)
            else:
                d_msk[did - 1] |= bit
                slot = rbd[did]
                if slot is None:
                    rec_idx = rbd[did] = next_rec
                elif isinstance(slot, int):
                    if r_key[slot] == tk:
                        r_msk[slot] |= bit
                        rec_idx = slot
                    else:
                        rec_idx = next_rec
                        rbd[did] = {r_key[slot]: slot, tk: rec_idx}
                elif (ex := slot.get(tk)) is None:
                    rec_idx = slot[tk] = next_rec
                else:
                    r_msk[ex] |= bit
                    rec_idx = ex
            if rec_idx == next_rec:
                next_rec += 1
                r_src.append(sc)
                r_did.append(did)
                r_key.append(tk)
                r_fs.append(code)
                r_msk.append(bit)
                if r_loc is not None:
                    r_loc.append(locale)
            active_out[tk] = (did - 1, rec_idx, start_pos)

    def _ingest_source(
        self,
        locale: Locale,
        src: TextSource,
        code: int,
        bit: int,
        raw_map: Mapping[str, str],
        norm: _Normalizer,
        should_cap: bool,
        captured: dict[tuple[Locale, TextSource], dict[str, int]],
        delta: tuple[bool, set[str]] | None = None,
    ) -> tuple[SourceDeltaCache, bool]:
        part = (locale, src)
        state = self._pending.setdefault(part, SourceDeltaCache({}, {}, [0]))
        po, active, end_p = state.prefix_or, state.active, state.prefix_or[-1]
        changed: Mapping[str, str]
        if delta is not None:
            if not delta[0]:
                self._flush_active(active, po, end_p)
            else:
                self._retire(state, itertools.chain(delta[1], raw_map), end_p)
            changed = raw_map
        elif not raw_map:
            self._flush_active(active, po, end_p)
            state.prev_raw, changed = {}, dict[str, str]()
        else:
            raw_d = raw_map if isinstance(raw_map, dict) else dict(raw_map)
            if not (prev := state.prev_raw):
                changed = {k: v for k, v in raw_d.items() if v}
            else:
                pget, chg, n_new, retired = prev.get, dict[str, str](), 0, list[str]()
                for k, v in raw_d.items():
                    if (pv := pget(k)) != v:
                        if pv is None:
                            n_new += 1
                        else:
                            retired.append(k)
                        if v:
                            chg[k] = v
                if len(prev) - len(raw_d) + n_new > 0:
                    retired.extend(prev.keys() - raw_d.keys())
                if retired:
                    self._retire(state, retired, end_p)
                changed = chg
            state.prev_raw = raw_d
        po.append(end_p | bit)
        if changed and (res := norm(changed))[0]:
            self._ingest_items(locale, src, code, bit, res[0], res[1], active, len(po) - 1)
        if should_cap and active:
            captured[part] = {k: e[0] + 1 for k, e in active.items()}
        return state, bool(active)

    def add_snapshot(
        self,
        ver: Version,
        seq_idx: int,
        bit_idx: int,
        locale: Locale,
        tm_raw: Mapping[str, str],
        norm: _Normalizer,
        raw_rd: Mapping[str, str] | None = None,
        raw_sub: Mapping[str, str] | None = None,
        delta: tuple[bool, set[str]] | None = None,
    ) -> SourceDeltaCache:
        if self._last_code is not None and ver.code <= self._last_code:
            raise ValueError(
                f"Snapshots must be streamed in strictly increasing chronological order; "
                f"got {ver.label} ({ver.code}) after {self._last_code}"
            )
        self._last_code = code = ver.code
        bit, should_cap = 1 << bit_idx, code in self._capture_codes
        captured: dict[tuple[Locale, TextSource], dict[str, int]] = {}
        tm_state, has_tm = self._ingest_source(
            locale, "TextMap", code, bit, tm_raw, norm, should_cap, captured, delta
        )
        has_src: list[bool] = [has_tm, False, False]
        for idx, (src, raw) in enumerate(zip(TEXT_SOURCES[1:], (raw_rd, raw_sub), strict=True), 1):
            if raw is not None:
                has_src[idx] = self._ingest_source(
                    locale, src, code, bit, raw, norm, should_cap, captured
                )[1]
        if should_cap:
            self._captured[code] = captured
        self._versions.append(
            bm.VersionRow(
                code=code,
                label=ver.label,
                channel=ver.channel,
                seq_idx=seq_idx,
                has_textmap=has_src[0],
                has_readable=has_src[1],
                has_subtitle=has_src[2],
            )
        )
        return tm_state

    def add_locale_snapshot_with_raw_textmap(
        self,
        *,
        version: Version,
        seq_idx: int,
        bit_idx: int,
        locale: Locale,
        raw_textmap: Mapping[str, str],
        prev_textmap_cache: SourceDeltaCache | None,
        normalize_textmap: _Normalizer,
        raw_readable: Mapping[str, str] | None = None,
        raw_subtitle: Mapping[str, str] | None = None,
    ) -> SourceDeltaCache:
        if prev_textmap_cache is None:
            self._flush_partition((locale, "TextMap"))
        return self.add_snapshot(
            version,
            seq_idx,
            bit_idx,
            locale,
            raw_textmap,
            normalize_textmap,
            raw_readable,
            raw_subtitle,
        )

    def merge_chunk(self, chunk: ChunkAggregationData) -> None:
        self._flush_all()
        locale = chunk.locale
        for ver in chunk.versions:
            if self._last_code is not None and ver.code <= self._last_code:
                raise ValueError(
                    f"Chunks must be merged in strictly increasing chronological order; "
                    f"got {ver.label} ({ver.code}) after {self._last_code}"
                )
            self._last_code = ver.code
            self._versions.append(ver)
        doc_id_map: list[int] | None = None
        if chunk.distinct_texts or chunk.record_keys:
            plain_by, ruby_by = self._plain[locale], self._ruby[locale]
            if not self._d_txt and not self._r_key:
                d_src = self._d_src = bytearray(chunk.distinct_sources)
                d_txt = self._d_txt = list(chunk.distinct_texts)
                d_rub = self._d_rub = dict(chunk.distinct_rubies)
                self._d_fs, self._d_msk = (
                    list(chunk.distinct_first_seen_codes),
                    list(chunk.distinct_version_masks),
                )
                self._r_src, r_did, r_key = (
                    bytearray(chunk.record_sources),
                    list(chunk.record_doc_ids),
                    list(chunk.record_keys),
                )
                self._r_did, self._r_key = r_did, r_key
                self._r_fs, self._r_msk = (
                    list(chunk.record_first_seen_codes),
                    list(chunk.record_version_masks),
                )
                n_dt = len(d_txt)
                if self._multi:
                    self._d_loc, self._r_loc = [locale] * n_dt, [locale] * len(r_key)
                if not d_rub and d_src.count(0) == n_dt:
                    plain_by[0] = dict(zip(d_txt, range(1, n_dt + 1), strict=True))
                else:
                    rget, hrub = d_rub.get, bool(d_rub)
                    for idx, sc, tx in zip(itertools.count(), d_src, d_txt, strict=False):
                        if hrub and (rj := rget(idx)) is not None:
                            ruby_by[sc][(tx, rj)] = idx + 1
                        else:
                            plain_by[sc][tx] = idx + 1
                rbd: list[int | dict[str, int] | None] = [None] * (n_dt + 1)
                for ri, did, tk in zip(itertools.count(), r_did, r_key, strict=False):
                    if (slot := rbd[did]) is None:
                        rbd[did] = ri
                    elif isinstance(slot, int):
                        rbd[did] = {r_key[slot]: slot, tk: ri}
                    else:
                        slot[tk] = ri
                self._rec_by_doc = rbd
            else:
                d_src, d_txt, d_rub = self._d_src, self._d_txt, self._d_rub
                d_fs, d_msk, d_loc = self._d_fs, self._d_msk, self._d_loc
                r_src, r_did, r_key = self._r_src, self._r_did, self._r_key
                r_fs, r_msk, r_loc, rbd = self._r_fs, self._r_msk, self._r_loc, self._rec_by_doc
                tm_p, tm_get = plain_by[0], plain_by[0].get
                doc_id_map, next_did = [0], len(d_txt) + 1
                hrub, rget = bool(chunk.distinct_rubies), chunk.distinct_rubies.get
                for idx, sc, tx, fs, msk in zip(
                    itertools.count(),
                    chunk.distinct_sources,
                    chunk.distinct_texts,
                    chunk.distinct_first_seen_codes,
                    chunk.distinct_version_masks,
                    strict=False,
                ):
                    rj = rget(idx) if hrub else None
                    did = (
                        ruby_by[sc].get((tx, rj))
                        if rj is not None
                        else (tm_get(tx) if sc == 0 else plain_by[sc].get(tx))
                    )
                    if did is None:
                        did, next_did = next_did, next_did + 1
                        if rj is not None:
                            ruby_by[sc][(tx, rj)], d_rub[did - 1] = did, rj
                        else:
                            (tm_p if sc == 0 else plain_by[sc])[tx] = did
                        d_src.append(sc)
                        d_txt.append(tx)
                        d_fs.append(fs)
                        d_msk.append(msk)
                        rbd.append(None)
                        if d_loc is not None:
                            d_loc.append(locale)
                    else:
                        d_msk[did - 1] |= msk
                    doc_id_map.append(did)
                next_rec = len(r_key)
                for sc, ldid, tk, fs, msk in zip(
                    chunk.record_sources,
                    chunk.record_doc_ids,
                    chunk.record_keys,
                    chunk.record_first_seen_codes,
                    chunk.record_version_masks,
                    strict=True,
                ):
                    gdid = doc_id_map[ldid]
                    slot = rbd[gdid]
                    if isinstance(slot, int):
                        if r_key[slot] == tk:
                            r_msk[slot] |= msk
                            continue
                        rbd[gdid] = {r_key[slot]: slot, tk: next_rec}
                    elif slot is None:
                        rbd[gdid] = next_rec
                    elif (ri := slot.get(tk)) is None:
                        slot[tk] = next_rec
                    else:
                        r_msk[ri] |= msk
                        continue
                    next_rec += 1
                    r_src.append(sc)
                    r_did.append(gdid)
                    r_key.append(tk)
                    r_fs.append(fs)
                    r_msk.append(msk)
                    if r_loc is not None:
                        r_loc.append(locale)
        for code, smap in chunk.version_cap.items():
            bkt = self._captured.setdefault(code, {})
            for src, docs in smap.items():
                bkt[(locale, src)] = (
                    dict(docs)
                    if doc_id_map is None
                    else {k: doc_id_map[d] for k, d in docs.items()}
                )

    def export_chunk(self, locale: Locale) -> ChunkAggregationData:
        self._flush_all()
        self._plain.clear()
        self._ruby.clear()
        self._rec_by_doc.clear()
        vcap = {c: {s: d for (_, s), d in pm.items()} for c, pm in self._captured.items()}
        self._captured.clear()
        chunk = ChunkAggregationData(
            locale,
            list(self._versions),
            bytes(self._d_src),
            self._d_txt,
            self._d_rub,
            self._d_fs,
            self._d_msk,
            bytes(self._r_src),
            self._r_did,
            self._r_key,
            self._r_fs,
            self._r_msk,
            vcap,
        )
        self._reset_columns()
        return chunk

    def finalize(
        self,
        *,
        merged_versions: Sequence[bm.VersionRow] | None = None,
        doc_id_offset: int = 0,
        capture_version_codes: Iterable[int] | None = None,
    ) -> AggregatedTextData:
        self._flush_all()
        vers = list(merged_versions) if merged_versions is not None else list(self._versions)
        caps = self._capture_codes if capture_version_codes is None else capture_version_codes
        cap_in, self._captured = self._captured, {}
        d_loc, r_loc = self._d_loc, self._r_loc
        return _finalize_from_chunk(
            self.export_chunk(self._locales[0]),
            merged_versions=vers,
            doc_id_offset=doc_id_offset,
            capture_version_codes=caps,
            captured_override=cap_in,
            locales=self._locales,
            distinct_locales=d_loc,
            record_locales=r_loc,
        )


class ChunkMerger(TextAggregator):
    def __init__(self, *, locale: Locale, capture_version_codes: Iterable[int] = ()) -> None:
        super().__init__(capture_version_codes=capture_version_codes, locales=(locale,))

    @override
    def export_chunk(self, locale: Locale | None = None) -> ChunkAggregationData:
        return super().export_chunk(self._locales[0] if locale is None else locale)
