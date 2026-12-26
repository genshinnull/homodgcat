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
    for pos, slot in (*enumerate(indices), (-1, -1)):
        if slot >= 0 and (mask >> slot) & 1:
            start, end = pos if start == -1 else start, pos
        elif start != -1:
            parts.append(labels[start] if start == end else f"{labels[start]}-{labels[end]}")
            start = -1
    res = cache[mask] = ", ".join(parts)
    return res


def finalize_from_chunk(
    chunk: ChunkAggregationData,
    *,
    merged_versions: Sequence[bm.VersionRow],
    doc_id_offset: int = 0,
    capture_version_codes: Iterable[int] = (),
) -> AggregatedTextData:
    versions, loc = list(merged_versions), chunk.locale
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
    for attr, src in zip(_SOURCE_HAS_ATTRS, TEXT_SOURCES, strict=True):
        rc, rb = next(
            ((v.code, 1 << i) for i, v in reversed(rel_idx) if getattr(v, attr)), (None, 0)
        )
        bc, bb = (
            next(((v.code, 1 << i) for i, v in reversed(beta_idx) if getattr(v, attr)), (rc, rb))
            if beta_idx
            else (None, 0)
        )
        eff_rel[src], eff_beta[src] = rc, bc
        rel_bits.append(rb)
        beta_bits.append(bb)
        ai = [i for i, v in enumerate(versions) if getattr(v, attr)]
        ri = [i for i in ai if versions[i].channel == "REL"]
        all_pres.append((ai, [versions[i].label for i in ai]))
        rel_pres.append((ri, [versions[i].label for i in ri]))

    has_rub, rub_get = bool(chunk.distinct_rubies), chunk.distinct_rubies.get
    d_cls, r_cls, base_did = bm.DistinctTextRow, bm.TextRecordRow, doc_id_offset + 1
    d_rows = [
        d_cls(
            doc_id=base_did + idx,
            locale=loc,
            text_source=TEXT_SOURCES[sc],
            text=text,
            ruby_json=rub_get(idx, "") if has_rub else "",
            value_first_seen_code=fs,
            in_latest_rel=bool(mask & rel_bits[sc]),
            in_latest_beta=bool(mask & beta_bits[sc]),
            has_rel=bool(mask & rel_mask),
        )
        for idx, sc, text, fs, mask in zip(
            itertools.count(),
            chunk.distinct_sources,
            chunk.distinct_texts,
            chunk.distinct_first_seen_codes,
            chunk.distinct_version_masks,
            strict=False,
        )
    ]

    cap_codes = set(capture_version_codes)
    cap_recs = [
        (v.code, 1 << i, {src: dict[str, int]() for src in TEXT_SOURCES})
        for i, v in enumerate(versions)
        if v.code in cap_codes and v.code not in chunk.version_cap
    ]
    cap_union = sum(bit for _, bit, _ in cap_recs)
    cap_buckets = tuple((bit, b) for _, bit, b in cap_recs)
    rel_sc, all_sc = [dict[int, str]() for _ in range(3)], [dict[int, str]() for _ in range(3)]
    mcache: list[
        dict[int, tuple[TextSource, str, str, bool, bool, bool, tuple[dict[str, int], ...]]]
    ] = [{}, {}, {}]
    tm_mget = mcache[0].get
    rel_sub_l, beta_sub_l, r_rows = dict[str, int](), dict[str, int](), list[bm.TextRecordRow]()
    app_r = r_rows.append
    for sc, did, tk, fs, mask in zip(
        chunk.record_sources,
        chunk.record_doc_ids,
        chunk.record_keys,
        chunk.record_first_seen_codes,
        chunk.record_version_masks,
        strict=True,
    ):
        if (meta := (tm_mget(mask) if sc == 0 else mcache[sc].get(mask))) is None:
            matched, src_str = mask & cap_union, TEXT_SOURCES[sc]
            ct = tuple(b[src_str] for bit, b in cap_buckets if matched & bit) if matched else ()
            meta = mcache[sc][mask] = (
                src_str,
                _format_mask(mask & rel_mask, rel_pres[sc], rel_sc[sc]),
                _format_mask(mask, all_pres[sc], all_sc[sc]),
                bool(mask & rel_bits[sc]),
                bool(mask & beta_bits[sc]),
                bool(mask & rel_mask),
                ct,
            )
        src_str, sr, sa, in_rel, in_beta, has_rel, ct = meta
        gdid = did + doc_id_offset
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
                rel_sub_l[tk] = gdid
            if in_beta:
                beta_sub_l[tk] = gdid
        for bkt in ct:
            bkt[tk] = gdid

    cap_out: _CapturedMap = {
        c: {
            (loc, s): {k: d + doc_id_offset for k, d in dm.items()} if doc_id_offset else dict(dm)
            for s, dm in sm.items()
        }
        for c, sm in chunk.version_cap.items()
    }
    for vc, _, b in cap_recs:
        cap_out[vc] = {(loc, s): bkt for s, bkt in b.items() if bkt}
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
        {"CHS": rel_sub_l if loc == "CHS" else {}, "EN": rel_sub_l if loc == "EN" else {}},
        {"CHS": beta_sub_l if loc == "CHS" else {}, "EN": beta_sub_l if loc == "EN" else {}},
    )


class TextAggregator:
    def __init__(
        self, *, capture_version_codes: Iterable[int] = (), locales: tuple[Locale, ...] = LOCALES
    ) -> None:
        self._capture_codes, self._locale = set(capture_version_codes), locales[0]
        self._captured: dict[int, dict[TextSource, dict[str, int]]] = {}
        self._versions: list[bm.VersionRow] = []
        self._last_code: int | None = None
        self._plain: list[dict[str, int]] = [{}, {}, {}]
        self._ruby: list[dict[tuple[str, str], int]] = [{}, {}, {}]
        self._rec_by_doc: list[int | dict[str, int] | None] = [None]
        self._pending: dict[TextSource, SourceDeltaCache] = {}
        self._reset_columns()

    def _reset_columns(self) -> None:
        self._d_src, self._d_txt, self._d_rub = bytearray(), list[str](), dict[int, str]()
        self._d_fs, self._d_msk = list[int](), list[int]()
        self._r_src, self._r_did, self._r_key = bytearray(), list[int](), list[str]()
        self._r_fs, self._r_msk = list[int](), list[int]()

    @property
    def distinct_count(self) -> int:
        return len(self._d_txt)

    def version_presence(self) -> list[bm.VersionRow]:
        return list(self._versions)

    def active_textmap_texts(self, locale: Locale) -> dict[str, str]:
        if locale == self._locale and (state := self._pending.get("TextMap")) is not None:
            return {k: self._d_txt[e[0]] for k, e in state.active.items()}
        return {}

    def _retire(self, state: SourceDeltaCache, keys: Iterable[str] | None, end_p: int) -> None:
        po, dm, rm, active = state.prefix_or, self._d_msk, self._r_msk, state.active
        if keys is None:
            if active and len(po) > 2:
                spans = [end_p ^ p for p in po]
                for di, ri, sp in active.values():
                    if span := spans[sp]:
                        dm[di] |= span
                        rm[ri] |= span
            active.clear()
        else:
            for k in keys:
                if (e := active.pop(k, None)) is not None and (span := end_p ^ po[e[2]]):
                    dm[e[0]] |= span
                    rm[e[1]] |= span

    def _flush(self, src: TextSource | None = None) -> None:
        for s in list(self._pending) if src is None else (src,):
            if (state := self._pending.pop(s, None)) is not None:
                self._retire(state, None, state.prefix_or[-1])
                state.prev_raw, state.prefix_or = {}, [0]

    def _merge_distincts(
        self,
        srcs: Iterable[int],
        texts: Iterable[str],
        rubies: Mapping[int, str],
        fs_codes: Iterable[int],
        masks: Iterable[int],
    ) -> list[int]:
        plain, ruby = self._plain, self._ruby
        d_src, d_txt, d_rub = self._d_src, self._d_txt, self._d_rub
        d_fs, d_msk, rbd = self._d_fs, self._d_msk, self._rec_by_doc
        out: list[int] = []
        app_out, app_s, app_t = out.append, d_src.append, d_txt.append
        app_fs, app_m, app_r = d_fs.append, d_msk.append, rbd.append
        for idx, sc, tx, fs, msk in zip(
            itertools.count(), srcs, texts, fs_codes, masks, strict=False
        ):
            rj = rubies.get(idx, "") if rubies else ""
            did = ruby[sc].get((tx, rj)) if rj else plain[sc].get(tx)
            if did is None:
                did = len(d_txt) + 1
                if rj:
                    ruby[sc][(tx, rj)], d_rub[did - 1] = did, rj
                else:
                    plain[sc][tx] = did
                app_s(sc)
                app_t(tx)
                app_fs(fs)
                app_m(msk)
                app_r(None)
            else:
                d_msk[did - 1] |= msk
            app_out(did)
        return out

    def _merge_records(
        self,
        srcs: Iterable[int],
        dids: Iterable[int],
        keys: Iterable[str],
        fs_codes: Iterable[int],
        masks: Iterable[int],
        *,
        active: dict[str, tuple[int, int, int]] | None = None,
        start_pos: int = 0,
    ) -> None:
        rbd, r_src, r_did = self._rec_by_doc, self._r_src, self._r_did
        r_key, r_fs, r_msk = self._r_key, self._r_fs, self._r_msk
        app_s, app_d, app_k = r_src.append, r_did.append, r_key.append
        app_fs, app_m = r_fs.append, r_msk.append
        for sc, did, tk, fs, msk in zip(srcs, dids, keys, fs_codes, masks, strict=False):
            slot = rbd[did]
            if isinstance(slot, int):
                if r_key[slot] == tk:
                    r_msk[slot] |= msk
                    if active is not None:
                        active[tk] = (did - 1, slot, start_pos)
                    continue
                ri = len(r_key)
                rbd[did] = {r_key[slot]: slot, tk: ri}
            elif slot is None:
                ri = rbd[did] = len(r_key)
            elif (ex := slot.get(tk)) is None:
                ri = slot[tk] = len(r_key)
            else:
                r_msk[ex] |= msk
                if active is not None:
                    active[tk] = (did - 1, ex, start_pos)
                continue
            app_s(sc)
            app_d(did)
            app_k(tk)
            app_fs(fs)
            app_m(msk)
            if active is not None:
                active[tk] = (did - 1, ri, start_pos)

    def _ingest_source(
        self,
        src: TextSource,
        code: int,
        bit: int,
        raw_map: Mapping[str, str],
        norm: _Normalizer,
        should_cap: bool,
        captured: dict[TextSource, dict[str, int]],
        delta: tuple[bool, set[str]] | None = None,
    ) -> tuple[SourceDeltaCache, bool]:
        state = self._pending.setdefault(src, SourceDeltaCache({}, {}, [0]))
        po, active, end_p = state.prefix_or, state.active, state.prefix_or[-1]
        changed: Mapping[str, str]
        if delta is not None:
            self._retire(state, itertools.chain(delta[1], raw_map) if delta[0] else None, end_p)
            changed = raw_map
        elif not raw_map:
            self._retire(state, None, end_p)
            state.prev_raw, changed = {}, dict[str, str]()
        else:
            raw_d = raw_map if isinstance(raw_map, dict) else dict(raw_map)
            if (prev := state.prev_raw) and (
                retired := [k for k, v in prev.items() if raw_d.get(k) != v]
            ):
                self._retire(state, retired, end_p)
            changed = {k: v for k, v in raw_d.items() if v and (not prev or prev.get(k) != v)}
            state.prev_raw = raw_d
        po.append(end_p | bit)
        if (
            changed
            and (res := norm(changed))[0]
            and (rows := [(tk, tx) for tk, tx in res[0] if tx])
        ):
            sc, start_pos = bm.TEXT_SOURCE_TO_CODE[src], len(po) - 1
            ks, ts = [tk for tk, _ in rows], [tx for _, tx in rows]
            rub = {i: r for i, tk in enumerate(ks) if (r := res[1].get(tk))} if res[1] else {}
            rsc, rco, rbt = itertools.repeat(sc), itertools.repeat(code), itertools.repeat(bit)
            dids = self._merge_distincts(rsc, ts, rub, rco, rbt)
            self._merge_records(rsc, dids, ks, rco, rbt, active=active, start_pos=start_pos)
        if should_cap and active:
            captured[src] = {k: e[0] + 1 for k, e in active.items()}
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
        self._locale, self._last_code, code = locale, ver.code, ver.code
        bit, should_cap = 1 << bit_idx, code in self._capture_codes
        captured: dict[TextSource, dict[str, int]] = {}
        tm_state, has_tm = self._ingest_source(
            "TextMap", code, bit, tm_raw, norm, should_cap, captured, delta
        )
        has_rd, has_sub = (
            self._ingest_source(src, code, bit, raw, norm, should_cap, captured)[1]
            if raw is not None
            else False
            for src, raw in zip(TEXT_SOURCES[1:], (raw_rd, raw_sub), strict=True)
        )
        if should_cap:
            self._captured[code] = captured
        self._versions.append(
            bm.VersionRow(
                code=code,
                label=ver.label,
                channel=ver.channel,
                seq_idx=seq_idx,
                has_textmap=has_tm,
                has_readable=has_rd,
                has_subtitle=has_sub,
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
            self._flush("TextMap")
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
        self._flush()
        self._locale = chunk.locale
        for ver in chunk.versions:
            if self._last_code is not None and ver.code <= self._last_code:
                raise ValueError(
                    f"Chunks must be merged in strictly increasing chronological order; "
                    f"got {ver.label} ({ver.code}) after {self._last_code}"
                )
            self._last_code = ver.code
            self._versions.append(ver)
        doc_id_map: list[int] = [0]
        if chunk.distinct_texts or chunk.record_keys:
            doc_id_map.extend(
                self._merge_distincts(
                    chunk.distinct_sources,
                    chunk.distinct_texts,
                    chunk.distinct_rubies,
                    chunk.distinct_first_seen_codes,
                    chunk.distinct_version_masks,
                )
            )
            self._merge_records(
                chunk.record_sources,
                map(doc_id_map.__getitem__, chunk.record_doc_ids),
                chunk.record_keys,
                chunk.record_first_seen_codes,
                chunk.record_version_masks,
            )
        for code, smap in chunk.version_cap.items():
            bkt = self._captured.setdefault(code, {})
            for src, docs in smap.items():
                bkt[src] = {k: doc_id_map[d] for k, d in docs.items()}

    def export_chunk(self, locale: Locale) -> ChunkAggregationData:
        self._flush()
        self._plain.clear()
        self._ruby.clear()
        self._rec_by_doc.clear()
        vcap, self._captured = self._captured, {}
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
        return finalize_from_chunk(
            self.export_chunk(self._locale),
            merged_versions=self._versions if merged_versions is None else merged_versions,
            doc_id_offset=doc_id_offset,
            capture_version_codes=(
                self._capture_codes if capture_version_codes is None else capture_version_codes
            ),
        )


class ChunkMerger(TextAggregator):
    def __init__(self, *, locale: Locale, capture_version_codes: Iterable[int] = ()) -> None:
        super().__init__(capture_version_codes=capture_version_codes, locales=(locale,))

    @override
    def export_chunk(self, locale: Locale | None = None) -> ChunkAggregationData:
        return super().export_chunk(self._locale if locale is None else locale)
