from __future__ import annotations

import itertools
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass

import msgspec

from homodgcat.bundle import models as bm
from homodgcat.core.types import LOCALES, TEXT_SOURCES, Locale, TextSource
from homodgcat.core.version import Version

type _Normalizer = Callable[[Mapping[str, str]], tuple[list[tuple[str, str]], dict[str, str]]]
type _CapturedMap = dict[int, dict[tuple[Locale, TextSource], dict[str, int]]]
type _RecMeta = tuple[TextSource, str, str, bool, bool, bool, bool, tuple[dict[str, int], ...]]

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
    textmap_changed_out: dict[tuple[int, Locale], set[str]] | None = None,
) -> AggregatedTextData:
    versions, loc = list(merged_versions), chunk.locale
    rel_idx = [(i, v) for i, v in enumerate(versions) if v.channel == "REL"]
    beta_idx = [(i, v) for i, v in enumerate(versions) if v.channel == "BETA"]
    lr_code = rel_idx[-1][1].code if rel_idx else None
    pr_code = rel_idx[-2][1].code if len(rel_idx) >= 2 else None
    lb_code = beta_idx[-1][1].code if beta_idx else None
    pb_code = beta_idx[-2][1].code if len(beta_idx) >= 2 else (lr_code if beta_idx else None)
    rel_mask = sum(1 << i for i, _ in rel_idx)
    eff_rel, eff_beta = dict[TextSource, int | None](), dict[TextSource, int | None]()
    rel_bits, beta_bits = list[int](), list[int]()
    rel_pres, all_pres = list[tuple[list[int], list[str]]](), list[tuple[list[int], list[str]]]()
    for attr, src in zip(_SOURCE_HAS_ATTRS, TEXT_SOURCES, strict=True):
        ai = [i for i, v in enumerate(versions) if getattr(v, attr)]
        ri = [i for i in ai if versions[i].channel == "REL"]
        bi = [i for i in ai if versions[i].channel == "BETA"]
        rc, rb = (versions[ri[-1]].code, 1 << ri[-1]) if ri else (None, 0)
        bc, bb = (
            ((versions[bi[-1]].code, 1 << bi[-1]) if bi else (rc, rb)) if beta_idx else (None, 0)
        )
        eff_rel[src], eff_beta[src] = rc, bc
        rel_bits.append(rb)
        beta_bits.append(bb)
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
    cb = tuple((bit, b) for _, bit, b in cap_recs)
    has_common = len(cb) >= 2
    common_tm: dict[str, int] = {}
    rel_sc, all_sc = [dict[int, str]() for _ in range(3)], [dict[int, str]() for _ in range(3)]
    mcache: list[dict[int, _RecMeta]] = [{}, {}, {}]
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
            m, src = mask & cap_union, TEXT_SOURCES[sc]
            cf = has_common and sc == 0 and m == cap_union
            ct = tuple(b[src] for bit, b in cb if m & bit) if m and not cf else ()
            meta = mcache[sc][mask] = (
                src,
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
                rel_sub_l[tk] = gdid
            if in_beta:
                beta_sub_l[tk] = gdid
        if cf:
            common_tm[tk] = gdid
        elif ct:
            for bkt in ct:
                bkt[tk] = gdid

    cap_out: _CapturedMap = {
        c: {
            (loc, s): {k: d + doc_id_offset for k, d in dm.items()} if doc_id_offset else dict(dm)
            for s, dm in sm.items()
        }
        for c, sm in chunk.version_cap.items()
    }
    for i, (vc, _, b) in enumerate(cap_recs):
        if has_common:
            ov = b["TextMap"]
            if textmap_changed_out is not None:
                textmap_changed_out[(vc, loc)] = set(ov)
            if common_tm:
                b["TextMap"] = mtm = common_tm if i == len(cap_recs) - 1 else common_tm.copy()
                mtm.update(ov)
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
            d_txt = self._d_txt
            return {k: d_txt[e[0]] for k, e in state.active.items()}
        return {}

    def active_textmap_get(self, locale: Locale, key: str) -> str:
        st = self._pending.get("TextMap") if locale == self._locale else None
        return self._d_txt[e[0]] if st is not None and (e := st.active.get(key)) is not None else ""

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

    def _ingest_items(
        self,
        src: TextSource,
        code: int,
        bit: int,
        items: Sequence[tuple[str, str]],
        rubies: Mapping[str, str],
        active_out: dict[str, tuple[int, int, int]],
        start_pos: int,
    ) -> None:
        sc = bm.TEXT_SOURCE_TO_CODE[src]
        plain, ruby = self._plain[sc], self._ruby[sc]
        pget, rget, rubget, hrub = plain.get, ruby.get, rubies.get, bool(rubies)
        d_src, d_txt, d_rub = self._d_src, self._d_txt, self._d_rub
        d_fs, d_msk = self._d_fs, self._d_msk
        r_src, r_did, r_key = self._r_src, self._r_did, self._r_key
        r_fs, r_msk, rbd = self._r_fs, self._r_msk, self._rec_by_doc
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
            active_out[tk] = (did - 1, rec_idx, start_pos)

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
        if changed and (res := norm(changed))[0]:
            self._ingest_items(src, code, bit, res[0], res[1], active, len(po) - 1)
        if should_cap and active:
            captured[src] = {k: e[0] + 1 for k, e in active.items()}
        return state, bool(active)

    def add_locale_snapshot_with_raw_textmap(
        self,
        version: Version,
        seq_idx: int,
        bit_idx: int,
        locale: Locale,
        raw_textmap: Mapping[str, str],
        normalize_textmap: _Normalizer,
        raw_readable: Mapping[str, str] | None = None,
        raw_subtitle: Mapping[str, str] | None = None,
        prev_textmap_cache: SourceDeltaCache | None = None,
        delta: tuple[bool, set[str]] | None = None,
    ) -> SourceDeltaCache:
        if delta is None and prev_textmap_cache is None:
            self._flush("TextMap")
        if self._last_code is not None and version.code <= self._last_code:
            raise ValueError(
                f"Snapshots must be streamed in strictly increasing chronological order; "
                f"got {version.label} ({version.code}) after {self._last_code}"
            )
        self._locale, self._last_code, code = locale, version.code, version.code
        bit, should_cap = 1 << bit_idx, code in self._capture_codes
        captured: dict[TextSource, dict[str, int]] = {}
        tm_state, has_tm = self._ingest_source(
            "TextMap", code, bit, raw_textmap, normalize_textmap, should_cap, captured, delta
        )
        has_rd, has_sub = (
            self._ingest_source(src, code, bit, raw, normalize_textmap, should_cap, captured)[1]
            if raw is not None
            else False
            for src, raw in zip(TEXT_SOURCES[1:], (raw_readable, raw_subtitle), strict=True)
        )
        if should_cap:
            self._captured[code] = captured
        self._versions.append(
            bm.VersionRow(
                code=code,
                label=version.label,
                channel=version.channel,
                seq_idx=seq_idx,
                has_textmap=has_tm,
                has_readable=has_rd,
                has_subtitle=has_sub,
            )
        )
        return tm_state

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
        doc_id_map: list[int] | None = None
        if chunk.distinct_texts or chunk.record_keys:
            plain_by, ruby_by, c = self._plain, self._ruby, chunk
            if not self._d_txt and not self._r_key:
                d_src = self._d_src = bytearray(c.distinct_sources)
                d_txt = self._d_txt = list(c.distinct_texts)
                d_rub = self._d_rub = dict(c.distinct_rubies)
                self._d_fs = list(c.distinct_first_seen_codes)
                self._d_msk = list(c.distinct_version_masks)
                self._r_src = bytearray(c.record_sources)
                r_did = self._r_did = list(c.record_doc_ids)
                r_key = self._r_key = list(c.record_keys)
                self._r_fs = list(c.record_first_seen_codes)
                self._r_msk = list(c.record_version_masks)
                n_dt = len(d_txt)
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
                d_fs, d_msk = self._d_fs, self._d_msk
                r_src, r_did, r_key = self._r_src, self._r_did, self._r_key
                r_fs, r_msk, rbd = self._r_fs, self._r_msk, self._rec_by_doc
                tm_p, tm_get = plain_by[0], plain_by[0].get
                doc_id_map, next_did = [0], len(d_txt) + 1
                hrub, rget = bool(c.distinct_rubies), c.distinct_rubies.get
                for idx, sc, tx, fs, msk in zip(
                    itertools.count(),
                    c.distinct_sources,
                    c.distinct_texts,
                    c.distinct_first_seen_codes,
                    c.distinct_version_masks,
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
                    else:
                        d_msk[did - 1] |= msk
                    doc_id_map.append(did)
                next_rec = len(r_key)
                for sc, ldid, tk, fs, msk in zip(
                    c.record_sources,
                    c.record_doc_ids,
                    c.record_keys,
                    c.record_first_seen_codes,
                    c.record_version_masks,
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
        for code, smap in chunk.version_cap.items():
            self._captured.setdefault(code, {}).update(
                (
                    src,
                    dict(docs)
                    if doc_id_map is None
                    else {k: doc_id_map[d] for k, d in docs.items()},
                )
                for src, docs in smap.items()
            )

    def export_chunk(self, locale: Locale | None = None) -> ChunkAggregationData:
        self._flush()
        self._plain.clear()
        self._ruby.clear()
        self._rec_by_doc.clear()
        vcap, self._captured, s = self._captured, {}, self
        chunk = ChunkAggregationData(
            s._locale if locale is None else locale,
            list(s._versions),
            bytes(s._d_src),
            s._d_txt,
            s._d_rub,
            s._d_fs,
            s._d_msk,
            bytes(s._r_src),
            s._r_did,
            s._r_key,
            s._r_fs,
            s._r_msk,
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
        textmap_changed_out: dict[tuple[int, Locale], set[str]] | None = None,
    ) -> AggregatedTextData:
        mv = self._versions if merged_versions is None else merged_versions
        cc = self._capture_codes if capture_version_codes is None else capture_version_codes
        return finalize_from_chunk(
            self.export_chunk(),
            merged_versions=mv,
            doc_id_offset=doc_id_offset,
            capture_version_codes=cc,
            textmap_changed_out=textmap_changed_out,
        )


class ChunkMerger(TextAggregator):
    def __init__(self, *, locale: Locale, capture_version_codes: Iterable[int] = ()) -> None:
        super().__init__(capture_version_codes=capture_version_codes, locales=(locale,))
