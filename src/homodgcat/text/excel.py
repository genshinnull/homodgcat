from __future__ import annotations

import contextlib
import hashlib
import itertools
import math
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Literal, TypeGuard, cast

import msgspec

from homodgcat.bundle import models as bm
from homodgcat.core import excel_localize as el
from homodgcat.core import types as ct
from homodgcat.core.diff import DiffBlock, compute_diff_blocks
from homodgcat.sources.base import SnapshotReader, read_bytes_batch
from homodgcat.sources.git_reader import GitSnapshotReader
from homodgcat.text.extractors import FileReader

_BATCH_SIZE = 128
_U32_SPACE = 1 << 32
_U32_MAX = _U32_SPACE - 1
_HASH_FLOOR_100M = 100_000_000
_MAX_LOG_PVALUE = -6.0 * math.log(10.0)
_EXCLUDED_EXCEL_FILES = frozenset({"DialogExcelConfigData.json", "ReminderExcelConfigData.json"})
_MISSING = object()
type _ColumnPair = tuple[tuple[str, ...] | None, tuple[str, ...] | None, str]
type _KeyMap = dict[tuple[str, ...], int]


def eligible_excel_name(path: str) -> str | None:
    if path.startswith("ExcelBinOutput/") and path.endswith(".json") and path.count("/") == 1:
        name = path[15:]
        if name not in _EXCLUDED_EXCEL_FILES and not name.startswith("TalkExcelConfigData"):
            return name[:-5]
    return None


def build_valid_hash_ints(textmap_keys: Iterable[str]) -> set[int]:
    return {
        v
        for k in textmap_keys
        if k
        and k.isascii()
        and (k.isdigit() or (k[0] == "-" and k[1:].isdigit()))
        and (v := int(k))
    }


def _is_dict_of_dicts(payload: object) -> TypeGuard[dict[str, object]]:
    return (
        isinstance(payload, dict)
        and bool(payload)
        and all(isinstance(v, dict) for v in payload.values())
    )


def _is_binomial_significant(hits: int, trials: int, prob: float) -> bool:
    if hits < 2 or hits > trials or not 0.0 < prob < 1.0 or hits <= trials * prob:
        return False
    lg = math.lgamma
    first = (
        lg(trials + 1)
        - lg(hits + 1)
        - lg(trials - hits + 1)
        + hits * math.log(prob)
        + (trials - hits) * math.log1p(-prob)
    )
    if first > _MAX_LOG_PVALUE:
        return False
    log_odds, cur, tail = math.log(prob / (1.0 - prob)), first, 1.0
    for i in range(hits + 1, trials + 1):
        cur += math.log((trials - i + 1) / i) + log_odds
        if (d := cur - first) < -20.0:
            break
        tail += math.exp(d)
    return first + math.log(tail) <= _MAX_LOG_PVALUE


def _is_u32_hash_column(
    values: set[int], hits: int, total: int, is_single: bool, bg_prob: float
) -> bool:
    if not (n := len(values)) or hits <= 0:
        return False
    if n == 1:
        return is_single and total == 1 and 200_000_000 <= next(iter(values)) <= _U32_MAX
    qmask = ge_100m = ge_sign = lt_100m = 0
    max_lt = n // 2
    for v in values:
        if v <= 0 or v > _U32_MAX:
            return False
        qmask |= 1 << (v >> 30)
        if v >= _HASH_FLOOR_100M:
            ge_100m, ge_sign = ge_100m + 1, ge_sign + (v >= (1 << 31))
        elif (lt_100m := lt_100m + 1) > max_lt:
            return False
    frac, qcnt = ge_100m / n, qmask.bit_count()
    return (
        (hits >= 2 and frac >= 0.5 and _is_binomial_significant(hits, n, bg_prob))
        or (
            qcnt >= 3
            and frac >= 0.5
            and (n < 20 or (qcnt == 4 and 0.2 <= ge_sign / n <= 0.8 and frac >= 0.8))
        )
        or (n == 2 and qcnt == 2 and ge_sign >= 1 and ge_100m == 2)
    )


class _ColumnNode(msgspec.Struct, gc=False):
    path: tuple[str, ...]
    is_explicit: bool
    total: int = 0
    hits: int = 0
    has_invalid: bool = False
    has_ge_100m: bool = False
    distinct: set[int] = msgspec.field(default_factory=set)
    children: dict[str, _ColumnNode] = msgspec.field(default_factory=dict)


def _collect_vals(payload: object, paths: set[tuple[str, ...]]) -> dict[tuple[str, ...], set[int]]:
    ch_by: dict[tuple[str, ...], set[str]] = {}
    for p in paths:
        for i in range(len(p)):
            ch_by.setdefault(p[:i], set()).add(p[i])
    out: dict[tuple[str, ...], set[int]] = {p: set() for p in paths}

    def _walk(obj: object, cur: tuple[str, ...]) -> None:
        if isinstance(obj, list):
            tgt, subs = out.get(cur), cur in ch_by
            for x in obj if tgt is not None or subs else ():
                if type(x) is int and x != 0 and tgt is not None:
                    tgt.add(x)
                elif (isinstance(x, dict) and subs) or (isinstance(x, list) and x):
                    _walk(x, cur)
        elif isinstance(obj, dict):
            for k in ch_by.get(cur, ()):
                if type(v := obj.get(k)) is int and v != 0 and (nxt := (*cur, k)) in out:
                    out[nxt].add(v)
                elif isinstance(v, (list, dict)) and v:
                    _walk(v, (*cur, k))

    for rec in payload.values() if _is_dict_of_dicts(payload) else (payload,):
        _walk(rec, ())
    return out


def scan_excel_object_refs_detailed(
    payload: object,
    valid_text_hashes: set[int],
    *,
    min_distinct_matches: int = 3,
    min_hit_rate: float = 0.5,
) -> tuple[set[str], set[tuple[str, ...]]]:
    if not valid_text_hashes:
        return set(), set()
    explicit_hits, exp_cache = set[int](), dict[str, bool]()
    root, exp_add, exp_chk = _ColumnNode((), False), explicit_hits.add, el.is_explicit_hash_field
    u32_max, hfloor = _U32_MAX, _HASH_FLOOR_100M

    def _child(parent: _ColumnNode, key: str) -> _ColumnNode:
        if (is_exp := exp_cache.get(key)) is None:
            is_exp = exp_cache[key] = exp_chk(key)
        ch = parent.children[key] = _ColumnNode((*parent.path, key), is_exp)
        return ch

    def _rec(node: _ColumnNode, val: int) -> None:
        if node.is_explicit:
            if val in valid_text_hashes:
                exp_add(val)
                node.hits = 1
            return
        node.total += 1
        if val < 0 or val > u32_max:
            node.has_invalid = True
        elif val >= hfloor:
            node.has_ge_100m = True
        if val in valid_text_hashes:
            node.hits += 1
            node.distinct.add(val)

    def _walk(obj: object, node: _ColumnNode) -> None:
        if isinstance(obj, dict):
            cget = node.children.get
            for k, v in obj.items():
                if type(v) is int:
                    if v != 0:
                        _rec(cget(k) or _child(node, k), v)
                elif isinstance(v, (list, dict)) and v:
                    _walk(v, cget(k) or _child(node, k))
        elif isinstance(obj, list):
            for x in obj:
                if isinstance(x, dict):
                    _walk(x, node)
                elif type(x) is int and x != 0:
                    _rec(node, x)
                elif isinstance(x, list) and x:
                    _walk(x, node)

    is_dod = _is_dict_of_dicts(payload)
    is_single = isinstance(payload, (list, dict)) and (
        len(payload) == 1 or (isinstance(payload, dict) and not is_dod)
    )
    for rec in payload.values() if is_dod else (payload,):
        _walk(rec, root)

    matched, accepted, stack = set(explicit_hits), set[tuple[str, ...]](), [root]
    unresolved: dict[tuple[str, ...], _ColumnNode] = {}
    while stack:
        cur = stack.pop()
        stack.extend(cur.children.values())
        if cur.is_explicit and cur.hits:
            accepted.add(cur.path)
        elif not cur.is_explicit and cur.distinct:
            if (
                len(cur.distinct) >= min_distinct_matches
                and cur.total
                and cur.hits / cur.total >= min_hit_rate
            ):
                matched.update(cur.distinct)
                accepted.add(cur.path)
            elif not cur.has_invalid and cur.has_ge_100m:
                unresolved[cur.path] = cur
    if unresolved:
        bg_prob = max(len(valid_text_hashes), 1_000_000) / _U32_SPACE
        for cp, vals in _collect_vals(payload, set(unresolved)).items():
            node = unresolved[cp]
            if _is_u32_hash_column(vals, len(node.distinct), node.total, is_single, bg_prob):
                matched.update(node.distinct)
                accepted.add(cp)
    return {str(v) for v in matched}, accepted


class ExcelSnapshotFileData(msgspec.Struct, frozen=True, kw_only=True):
    filename: str
    ref_positions: dict[str, tuple[int, int]]
    line_count: int
    byte_size: int
    raw_sha256: str
    content_zstd: bytes
    line_hashes_zstd: bytes
    hash_paths: list[tuple[str, ...]]
    record_count: int = 0
    blob_oid: str = ""
    raw_byte_size: int = 0


def collect_excel_version_masks(snapshots: Sequence[tuple[int, FileReader]]) -> dict[str, int]:
    if len(snapshots) > 1 and any(isinstance(r, GitSnapshotReader) for _, r in snapshots):
        with ThreadPoolExecutor(max_workers=min(8, len(snapshots))) as tpool:
            all_paths = list(tpool.map(lambda p: p[1].list_files("ExcelBinOutput"), snapshots))
    else:
        all_paths = [r.list_files("ExcelBinOutput") for _, r in snapshots]
    masks: dict[str, int] = {}
    m_get = masks.get
    for (seq_idx, _), paths in zip(snapshots, all_paths, strict=True):
        bit = 1 << seq_idx
        for path in paths:
            if (name := eligible_excel_name(path)) is not None:
                masks[name] = m_get(name, 0) | bit
    return masks


def _read_excel_batch(
    reader: FileReader, items: Sequence[tuple[str, str]]
) -> list[tuple[str, str, bytes]]:
    if isinstance(reader, SnapshotReader):
        raws = read_bytes_batch(reader, [p for p, _ in items]) if items else []
        return [(p, n, r) for (p, n), r in zip(items, raws, strict=True)]
    out: list[tuple[str, str, bytes]] = []
    for p, n in items:
        with contextlib.suppress(FileNotFoundError, KeyError):
            out.append((p, n, reader.read_bytes(p)))
    return out


def list_eligible_excel_files(reader: FileReader) -> list[tuple[str, str]]:
    return [
        (p, n) for p in sorted(reader.list_files("ExcelBinOutput")) if (n := eligible_excel_name(p))
    ]


def list_eligible_excel_files_with_sizes(reader: FileReader) -> list[tuple[str, str, int]]:
    if not (eligs := list_eligible_excel_files(reader)):
        return []
    sz = reader.blob_sizes("ExcelBinOutput") if isinstance(reader, GitSnapshotReader) else {}
    return [(p, n, sz.get(p, 1)) for p, n in eligs]


def extract_excel_snapshot_data(
    reader: FileReader,
    textmap_keys: Iterable[str],
    *,
    valid_text_hashes: set[int] | None = None,
    eligible_subset: Sequence[tuple[str, str]] | None = None,
    min_distinct_matches: int = 3,
    min_hit_rate: float = 0.5,
) -> dict[str, ExcelSnapshotFileData]:
    hashes = build_valid_hash_ints(textmap_keys) if valid_text_hashes is None else valid_text_hashes
    eligible = list_eligible_excel_files(reader) if eligible_subset is None else eligible_subset
    if not hashes or not eligible:
        return {}
    git_rd = reader if isinstance(reader, GitSnapshotReader) else None
    out: dict[str, ExcelSnapshotFileData] = {}
    for start in range(0, len(eligible), _BATCH_SIZE):
        for p, name, raw in _read_excel_batch(reader, eligible[start : start + _BATCH_SIZE]):
            if (payload := ct.decode_json_bytes(raw, context=p)) is None:
                continue
            matched, hpaths = scan_excel_object_refs_detailed(
                payload,
                hashes,
                min_distinct_matches=min_distinct_matches,
                min_hit_rate=min_hit_rate,
            )
            if not matched:
                continue
            oid = (git_rd.blob_oid(p) or "") if git_rd is not None else ""
            canonical = el.format_canonical_excel_json(payload)
            is_dod = _is_dict_of_dicts(payload)
            rc = (
                len(payload)
                if isinstance(payload, list) or is_dod
                else int(isinstance(payload, dict))
            )
            line_hashes, line_count = el.collect_line_hashes_from_canonical_bytes(
                canonical,
                accepted_paths=hpaths,
                valid_hashes=hashes,
                payload=payload,
                is_dict_of_dicts=is_dod,
                explicit_paths_included=True,
            )
            refs = el.summarize_line_hashes(line_hashes)
            for tk in matched:
                refs.setdefault(tk, (1, 1))
            out[name] = ExcelSnapshotFileData(
                filename=name,
                ref_positions=refs,
                line_count=line_count,
                byte_size=len(canonical),
                raw_sha256="" if oid else el.sha256_hex(raw),
                content_zstd=el.compress_excel_bytes(canonical),
                line_hashes_zstd=el.encode_line_hashes(line_hashes),
                hash_paths=sorted(hpaths),
                record_count=rc,
                blob_oid=oid,
                raw_byte_size=len(raw),
            )
    return out


def extract_excel_dual_snapshot_data(
    rel_reader: FileReader,
    beta_reader: FileReader | None,
    *,
    rel_valid_hashes: set[int],
    beta_valid_hashes: set[int] | None,
    items: Sequence[tuple[int, str, str]],
    min_distinct_matches: int = 3,
    min_hit_rate: float = 0.5,
) -> tuple[dict[str, ExcelSnapshotFileData], dict[str, ExcelSnapshotFileData]]:
    both = beta_reader is not None and bool(rel_valid_hashes) and bool(beta_valid_hashes)
    r0, r1 = (
        extract_excel_snapshot_data(
            rd,
            (),
            valid_text_hashes=vh,
            eligible_subset=sub,
            min_distinct_matches=min_distinct_matches,
            min_hit_rate=min_hit_rate,
        )
        if rd and vh and (sub := [(p, n) for m, p, n in items if m == mode or (m == 2 and both)])
        else {}
        for mode, rd, vh in ((0, rel_reader, rel_valid_hashes), (1, beta_reader, beta_valid_hashes))
    )
    return r0, r1


def merge_excel_snapshot_data(
    rel_data: Mapping[str, ExcelSnapshotFileData],
    beta_data: Mapping[str, ExcelSnapshotFileData] | None,
    *,
    version_masks: Mapping[str, int] | None = None,
    default_rel_seq: int | None = None,
    default_beta_seq: int | None = None,
) -> tuple[list[bm.ExcelFileRow], list[bm.ExcelRefRow], list[bm.ExcelFileContentRow]]:
    bmap, vm_map = beta_data or {}, version_masks or {}
    files: list[bm.ExcelFileRow] = []
    refs: list[bm.ExcelRefRow] = []
    contents: list[bm.ExcelFileContentRow] = []
    for fid, fn in enumerate(sorted(rel_data.keys() | bmap.keys()), start=1):
        re_, be_ = rel_data.get(fn), bmap.get(fn)
        rp_map, bp_map = re_.ref_positions if re_ else {}, be_.ref_positions if be_ else {}
        def_mask = (
            (1 << default_rel_seq) if re_ is not None and default_rel_seq is not None else 0
        ) | ((1 << default_beta_seq) if be_ is not None and default_beta_seq is not None else 0)
        files.append(
            bm.ExcelFileRow(
                file_id=fid,
                filename=fn,
                in_rel=re_ is not None,
                in_beta=be_ is not None,
                line_count_rel=re_.line_count if re_ else 0,
                line_count_beta=be_.line_count if be_ else 0,
                hash_count_rel=len(rp_map),
                hash_count_beta=len(bp_map),
                version_mask=vm_map.get(fn) or def_mask,
                record_count_rel=re_.record_count if re_ else 0,
                record_count_beta=be_.record_count if be_ else 0,
                byte_size_rel=re_.byte_size if re_ else 0,
                byte_size_beta=be_.byte_size if be_ else 0,
            )
        )
        contents.extend(
            bm.ExcelFileContentRow(
                filename=fn,
                channel=ch,
                line_count=e.line_count,
                byte_size=e.byte_size,
                content_zstd=e.content_zstd,
                line_hashes_zstd=e.line_hashes_zstd,
            )
            for ch, e in zip(ct.CHANNELS, (re_, be_), strict=True)
            if e is not None
        )
        refs.extend(
            bm.ExcelRefRow(
                text_key=tk,
                filename=fn,
                in_rel=rp is not None,
                in_beta=bp is not None,
                first_line_rel=rp[0] if rp else 0,
                match_count_rel=rp[1] if rp else 0,
                first_line_beta=bp[0] if bp else 0,
                match_count_beta=bp[1] if bp else 0,
            )
            for tk in sorted(rp_map.keys() | bp_map.keys())
            for rp, bp in ((rp_map.get(tk), bp_map.get(tk)),)
        )
    return files, refs, contents


def _scalar_anchor(val: object) -> str | None:
    return str(val) if type(val) is int else (val if isinstance(val, str) and val else None)


def _is_anchor_col(key: str, hash_keys: set[str]) -> bool:
    return key not in hash_keys and not el.is_explicit_hash_field(key)


def _anchor_priority(name: str, hash_keys: set[str]) -> tuple[int, int, str]:
    low = name.lower()
    tier = (
        0 if low == "id" else 1 if low.endswith(("id", "_id")) else 3 if low.endswith("hash") else 2
    )
    return (int(not _is_anchor_col(name, hash_keys)), tier, name)


def _unique_map(rows: Sequence[dict[str, object]], cols: tuple[str, ...]) -> _KeyMap | None:
    total, needed, out = len(rows), 0.95 * len(rows), dict[tuple[str, ...], int]()
    is_s, col0 = len(cols) == 1, cols[0]
    miss_i, miss_n, all_pos, has_one, miss_abs = -1, 0, is_s, False, is_s
    for i, row in enumerate(rows):
        raw = row.get(col0, _MISSING) if is_s else None
        if is_s:
            key = (a,) if raw is not _MISSING and (a := _scalar_anchor(raw)) is not None else None
        else:
            parts = [v for c in cols if (v := _scalar_anchor(row.get(c))) is not None]
            key = tuple(parts) if len(parts) == len(cols) else None
        if key is None:
            miss_abs = miss_abs and raw is _MISSING
            miss_n, miss_i = miss_n + 1, i
            if (not is_s or miss_n > 1) and (total - miss_n) < needed:
                return None
            continue
        if is_s:
            all_pos, has_one = all_pos and type(raw) is int and raw > 0, has_one or raw == 1
        if key in out:
            return None
        out[key] = i
    if is_s and miss_n == 1 and miss_abs and all_pos and has_one and len(out) >= 2:
        out[("0",)] = miss_i
    return out if len(out) >= needed else None


def _composite_pools(
    rows: Sequence[dict[str, object]], keys: Sequence[str], hash_keys: set[str]
) -> tuple[tuple[int, list[str]], ...]:
    min_cov = 0.95 * len(rows)
    cands = sorted(
        (-len(uniq), _anchor_priority(k, hash_keys), k)
        for k in keys
        if len(vals := [a for r in rows if (a := _scalar_anchor(r.get(k))) is not None]) >= min_cov
        and len(uniq := set(vals)) > 1
    )
    return ((2, top := [k for _, _, k in cands[:10]]), (3, top[:6])) if len(cands) >= 2 else ()


@dataclass(frozen=True, slots=True)
class _RowAlignment:
    id_field: str | None
    aligned: bool
    pairs: list[tuple[int, int]]
    old_ids: dict[int, str]
    new_ids: dict[int, str]


def _align_maps(id_field: str | None, old_m: _KeyMap, new_m: _KeyMap) -> _RowAlignment:
    return _RowAlignment(
        id_field,
        True,
        [(old_m[k], new_m[k]) for k in old_m if k in new_m],
        {i: ", ".join(k) for k, i in old_m.items()},
        {i: ", ".join(k) for k, i in new_m.items()},
    )


def _extract_table_rows(
    payload: object,
) -> tuple[list[dict[str, object]], list[int], list[str] | None, bool]:
    if isinstance(payload, list):
        idxed = [(i, x) for i, x in enumerate(payload) if isinstance(x, dict)]
        return [x for _, x in idxed], [i for i, _ in idxed], None, False
    if _is_dict_of_dicts(payload):
        rows = [cast("dict[str, object]", v) for v in payload.values() if isinstance(v, dict)]
        return rows, list(range(len(rows))), [str(k) for k in payload], True
    if isinstance(payload, dict):
        return [cast("dict[str, object]", payload)], [0], None, False
    return [], [], None, False


def _resolve_row_ids(
    rows: Sequence[dict[str, object]],
    dict_keys: Sequence[str] | None,
    hash_paths: set[tuple[str, ...]],
) -> tuple[str | None, dict[int, str]]:
    if dict_keys is not None or not rows:
        return None, dict(enumerate(dict_keys)) if dict_keys is not None else {}
    hroots, non_uniq = {p[0] for p in hash_paths if p}, list[str]()
    for k in sorted(
        {k for r in rows for k in r if _is_anchor_col(k, hroots)},
        key=lambda n: _anchor_priority(n, hroots),
    ):
        if (um := _unique_map(rows, (k,))) is not None:
            return k, {i: v[0] for v, i in um.items()}
        non_uniq.append(k)
    for arity, pool in _composite_pools(rows, non_uniq, hroots):
        for cols in itertools.combinations(pool, arity):
            if (cm := _unique_map(rows, cols)) is not None:
                return ", ".join(cols), {i: ", ".join(v) for v, i in cm.items()}
    return None, {}


def _align_rows(
    old_rows: Sequence[dict[str, object]],
    new_rows: Sequence[dict[str, object]],
    old_hkeys: set[str],
    new_hkeys: set[str],
) -> _RowAlignment:
    if not old_rows or not new_rows:
        return _RowAlignment(None, True, [], {}, {})
    all_h = old_hkeys | new_hkeys
    ok_set, nk_set = {k for r in old_rows for k in r}, {k for r in new_rows for k in r}
    shared = sorted(
        (k for k in ok_set & nk_set if _is_anchor_col(k, all_h)),
        key=lambda k: _anchor_priority(k, all_h),
    )

    def _pair(cols: tuple[str, ...]) -> tuple[_KeyMap, _KeyMap, int, float] | None:
        if not ((om := _unique_map(old_rows, cols)) and (nm := _unique_map(new_rows, cols))):
            return None
        c = len(om.keys() & nm.keys())
        return om, nm, c, c / min(len(om), len(nm))

    best_s: tuple[tuple[float, int, int, str], str, _KeyMap, _KeyMap] | None = None
    non_uniq: list[str] = []
    for k in shared:
        if (pr := _pair((k,))) is None:
            non_uniq.append(k)
        elif pr[2] and (pr[3] >= 0.25 or pr[2] >= 2):
            prio = _anchor_priority(k, all_h)
            sc = (pr[3], pr[2], -prio[1], k)
            if best_s is None or sc > best_s[0]:
                best_s = (sc, k, pr[0], pr[1])
                if pr[3] >= 0.99 and prio[1] == 0:
                    break
    if best_s is not None:
        return _align_maps(best_s[1], best_s[2], best_s[3])

    best_c: tuple[tuple[float, int], str, _KeyMap, _KeyMap] | None = None
    for arity, pool in _composite_pools(old_rows, non_uniq, all_h):
        for cols in itertools.combinations(pool, arity):
            if (
                (pr := _pair(cols))
                and pr[3] >= 0.3
                and (best_c is None or (pr[3], pr[2]) > best_c[0])
            ):
                best_c = ((pr[3], pr[2]), ", ".join(cols), pr[0], pr[1])
                if pr[3] >= 0.99:
                    break
        if best_c is not None:
            return _align_maps(best_c[1], best_c[2], best_c[3])

    only_o, only_n = sorted(ok_set - nk_set), sorted(nk_set - ok_set)
    if only_o and only_n and min(len(old_rows), len(new_rows)) >= 2:
        uo, un = (
            {k: m for k in ks if _is_anchor_col(k, hk) and (m := _unique_map(rs, (k,)))}
            for ks, hk, rs in ((only_o, old_hkeys, old_rows), (only_n, new_hkeys, new_rows))
        )
        rcands = sorted(
            (
                (ov, len(cv), int(sum(len(s[0]) for s in cv) / len(cv) * 10), ok, nk)
                for ok, om in uo.items()
                for nk, nm in un.items()
                if len(cv := om.keys() & nm.keys()) >= 2
                and (ov := len(cv) / min(len(om), len(nm))) >= 0.5
            ),
            reverse=True,
        )
        if rcands:
            tov, tcnt, _, bok, bnk = rcands[0]
            bm_o = uo[bok]
            bpairs = [(bm_o[v], un[bnk][v]) for v in bm_o if v in un[bnk]]
            if not any(
                cok == bok
                and cov == tov
                and ccnt == tcnt
                and [(bm_o[v], un[cnk][v]) for v in bm_o if v in un[cnk]] != bpairs
                for cov, ccnt, _, cok, cnk in rcands[1:]
            ):
                return _align_maps(bnk, bm_o, un[bnk])

    if len(old_rows) == len(new_rows) == 1:
        r0, r1 = old_rows[0], new_rows[0]
        for k in shared:
            if (vs := _scalar_anchor(r0.get(k))) and vs == _scalar_anchor(r1.get(k)):
                return _RowAlignment(k, True, [(0, 0)], {0: vs}, {0: vs})
        return _RowAlignment(None, True, [(0, 0)], {}, {})
    return _RowAlignment(None, False, [], {}, {})


def _extract_row_slots(
    row: dict[str, object], path: tuple[str, ...], base: str
) -> list[tuple[str, str]]:
    out, plen = list[tuple[str, str]](), len(path)

    def _walk(obj: object, depth: int, pfx: str) -> None:
        if depth == plen:
            if type(obj) is int and obj != 0:
                out.append((pfx, str(obj)))
            elif isinstance(obj, list):
                for i, e in enumerate(obj):
                    if type(e) is int and e != 0:
                        out.append((f"{pfx}[{i}]", str(e)))
                    elif isinstance(e, list):
                        _walk(e, depth, f"{pfx}[{i}]")
            return
        seg = path[depth]
        if isinstance(obj, dict) and seg in obj:
            _walk(obj[seg], depth + 1, f"{pfx}.{seg}" if pfx else (base if plen == 1 else seg))
        elif isinstance(obj, list):
            for i, e in enumerate(obj):
                if isinstance(e, dict) and seg in e:
                    _walk(e[seg], depth + 1, f"{pfx}[{i}].{seg}")

    _walk(row, 0, "")
    return out


def _order_hash_paths(
    paths: Iterable[tuple[str, ...]], rows: Sequence[dict[str, object]]
) -> list[tuple[str, ...]]:
    plist = list(paths)
    roots, seen = {p[0] for p in plist if p}, dict[str, int]()
    for row in rows:
        for k in row:
            if k in roots:
                seen.setdefault(k, len(seen))
        if len(seen) == len(roots):
            break
    return sorted(plist, key=lambda p: (seen.get(p[0], len(seen) + 1) if p else len(seen) + 1, p))


def _align_hash_paths(
    old_paths: set[tuple[str, ...]],
    new_paths: set[tuple[str, ...]],
    old_rows: Sequence[dict[str, object]],
    new_rows: Sequence[dict[str, object]],
    pairs: Sequence[tuple[int, int]],
    old_tms: Mapping[ct.Locale, Mapping[str, str]],
    new_tms: Mapping[ct.Locale, Mapping[str, str]],
) -> list[_ColumnPair]:
    shared = old_paths & new_paths
    only_o, only_n = sorted(old_paths - new_paths), sorted(new_paths - old_paths)
    o2n, matched_n = {p: p for p in shared}, set(shared)
    if only_o and only_n and pairs:
        ovecs, nvecs = (
            {
                p: [tuple(h for _, h in _extract_row_slots(rows[pr[si]], p, "")) for pr in pairs]
                for p in ps
            }
            for ps, rows, si in ((only_o, old_rows, 0), (only_n, new_rows, 1))
        )
        scored = [
            (eq / len(ne), eq, po, pn)
            for po in only_o
            for pn in only_n
            if (ne := [(vo, vn) for vo, vn in zip(ovecs[po], nvecs[pn], strict=True) if vo or vn])
            and (
                eq := sum(
                    vo == vn
                    or any(
                        (ot := tuple(old_tms[loc].get(k, "") for k in vo))
                        == tuple(new_tms[loc].get(k, "") for k in vn)
                        and any(ot)
                        for loc in ct.LOCALES
                    )
                    for vo, vn in ne
                )
            )
            * 2
            >= len(ne)
        ]
        for _, _, po, pn in sorted(scored, key=lambda x: (-x[0], -x[1], x[2], x[3])):
            if po not in o2n and pn not in matched_n:
                o2n[po] = pn
                matched_n.add(pn)
        ro, rn = [p for p in only_o if p not in o2n], [p for p in only_n if p not in matched_n]
        if len(old_rows) == len(new_rows) == len(ro) == len(rn) == 1:
            o2n[ro[0]] = rn[0]
    n2o, ex = {pn: po for po, pn in o2n.items()}, _extract_row_slots
    return [
        *(
            (
                n2o.get(pn) or (pn if any(ex(r, pn, "") for r in old_rows) else None),
                pn,
                ".".join(pn),
            )
            for pn in _order_hash_paths(new_paths, new_rows)
        ),
        *(
            (po, po if any(ex(r, po, "") for r in new_rows) else None, ".".join(po))
            for po in _order_hash_paths([p for p in old_paths if p not in o2n], old_rows)
        ),
    ]


def _row_may_change(
    old_r: dict[str, object],
    new_r: dict[str, object],
    cols: Sequence[tuple[str, str]],
    cints: set[int],
) -> bool:
    for ok, nk in cols:
        ov, nv = old_r.get(ok), new_r.get(nk)
        if (ov is not nv and (type(ov) is not type(nv) or ov != nv)) or (
            type(ov) is int and ov in cints
        ):
            return True
        if isinstance(ov, list) and any(
            (ov is not nv and type(eo) is not type(en))
            or isinstance(eo, list)
            or (type(eo) is int and eo in cints)
            for eo, en in zip(ov, cast("list[object]", nv), strict=True)
        ):
            return True
    return False


type _LocCtx = tuple[bytes, bool, set[tuple[str, ...]], list[tuple[int, int]], list[int]]


def _locate_record_lines(ctx: _LocCtx, idx: int) -> tuple[int | None, dict[str, int]]:
    nb, ndod, npaths, spans, pos = ctx
    if not spans:
        spans.extend(el.find_top_level_record_byte_spans(nb, is_dict_of_dicts=ndod))
    if not 0 <= idx < len(spans):
        return None, {}
    sb, eb = spans[idx]
    sline = pos[1] + nb.count(b"\n", pos[0], sb) if sb >= pos[0] else nb.count(b"\n", 0, sb) + 1
    pos[0], pos[1] = sb, sline
    return sline, el.index_record_field_lines(
        nb[sb:eb].decode("utf-8").splitlines(), start_line=sline, target_paths=npaths
    )


def _make_side_rec(
    side: Literal["added", "removed"],
    entries: Sequence[tuple[str, str, str, str]],
    rid: str | None,
    orig_i: int | None,
    fc: dict[str, list[int]],
    ctx: _LocCtx,
) -> el.ExcelDiffRecord:
    is_add = side == "added"
    rline, flines = (
        _locate_record_lines(ctx, orig_i) if is_add and orig_i is not None else (None, {})
    )
    for base in {b for b, _, _, _ in entries}:
        fc.setdefault(base, [0, 0, 0])[0 if is_add else 2] += 1
    fields: list[el.ExcelDiffField] = [
        el.AddedExcelField(field=s, text_key=h, text=t, new_line=flines.get(s))
        if is_add
        else el.RemovedExcelField(field=s, text_key=h, text=t)
        for _, s, h, t in entries
    ]
    return el.ExcelDiffRecord(change_kind=side, record_id=rid, new_line=rline, fields=fields)


def _loc_entries(
    row: dict[str, object], pb: Sequence[tuple[tuple[str, ...], str]], tm: Mapping[str, str]
) -> list[tuple[str, str, str, str]]:
    return [
        (b, s, h, t)
        for p, b in pb
        for s, h in _extract_row_slots(row, p, b)
        if (t := tm.get(h, ""))
    ]


def _same_oid(old_git: GitSnapshotReader | None, snap: ExcelSnapshotFileData, fn: str) -> bool:
    return bool(
        old_git and snap.blob_oid and old_git.blob_oid(f"ExcelBinOutput/{fn}.json") == snap.blob_oid
    )


def plan_excel_channel_diff_filenames(
    *,
    old_reader: FileReader,
    new_snapshot_data: Mapping[str, ExcelSnapshotFileData],
    changed_textmap_keys: Mapping[ct.Locale, set[str]],
) -> list[str]:
    old_git = old_reader if isinstance(old_reader, GitSnapshotReader) else None
    return [
        n
        for n in sorted(new_snapshot_data)
        if not _same_oid(old_git, s := new_snapshot_data[n], n)
        or any(
            not s.ref_positions.keys().isdisjoint(changed_textmap_keys[loc]) for loc in ct.LOCALES
        )
    ]


def build_excel_channel_diffs(
    *,
    channel: ct.Channel,
    old_reader: FileReader,
    old_textmaps: Mapping[ct.Locale, Mapping[str, str]],
    new_textmaps: Mapping[ct.Locale, Mapping[str, str]],
    new_snapshot_data: Mapping[str, ExcelSnapshotFileData],
    old_valid_text_hashes: set[int] | None = None,
    changed_textmap_keys: Mapping[ct.Locale, set[str]] | None = None,
    filenames_subset: Sequence[str] | None = None,
) -> list[bm.ExcelDiffRow]:
    old_hashes = old_valid_text_hashes or build_valid_hash_ints(
        old_textmaps["CHS"].keys() | old_textmaps["EN"].keys()
    )
    changed_keys = (
        changed_textmap_keys
        if changed_textmap_keys is not None
        else {
            loc: {
                k
                for k in old_textmaps[loc].keys() | new_textmaps[loc].keys()
                if old_textmaps[loc].get(k, "") != new_textmaps[loc].get(k, "")
            }
            for loc in ct.LOCALES
        }
    )
    old_paths = set(old_reader.list_files("ExcelBinOutput"))
    filenames = (
        [n for n in filenames_subset if n in new_snapshot_data]
        if filenames_subset is not None
        else plan_excel_channel_diff_filenames(
            old_reader=old_reader,
            new_snapshot_data=new_snapshot_data,
            changed_textmap_keys=changed_keys,
        )
    )
    if not filenames:
        return []
    old_git = old_reader if isinstance(old_reader, GitSnapshotReader) else None
    changed_ints = {loc: build_valid_hash_ints(cset) for loc, cset in changed_keys.items()}
    rows_out: list[bm.ExcelDiffRow] = []
    for start in range(0, len(filenames), _BATCH_SIZE):
        batch = filenames[start : start + _BATCH_SIZE]
        same_oids = {n for n in batch if _same_oid(old_git, new_snapshot_data[n], n)}
        rpairs = [
            (p, n)
            for n in batch
            if n not in same_oids and (p := f"ExcelBinOutput/{n}.json") in old_paths
        ]
        old_raws = {n: r for _, n, r in _read_excel_batch(old_reader, rpairs)}
        for name in batch:
            snap, same_oid = new_snapshot_data[name], name in same_oids
            old_raw = None if same_oid else old_raws.get(name)
            same_raw = same_oid or (
                old_raw is not None
                and not (old_git and snap.blob_oid)
                and not (snap.raw_byte_size and len(old_raw) != snap.raw_byte_size)
                and (
                    el.sha256_hex(old_raw) == snap.raw_sha256
                    if snap.raw_sha256
                    else bool(snap.blob_oid)
                    and hashlib.sha1(f"blob {len(old_raw)}\0".encode() + old_raw).hexdigest()
                    == snap.blob_oid
                )
            )
            flts: list[tuple[ct.Locale, set[str] | None]] = [(loc, None) for loc in ct.LOCALES]
            if same_raw:
                flts.clear()
                lhashes: list[tuple[int, str]] | None = None
                for loc in ct.LOCALES:
                    if not snap.ref_positions.keys().isdisjoint(cset := changed_keys[loc]):
                        if lhashes is None:
                            lhashes = el.decode_line_hashes(snap.line_hashes_zstd)
                        if mkeys := {tk for _, tk in lhashes if tk in cset}:
                            flts.append((loc, mkeys))
                if not flts:
                    continue
            nb, ctx = el.decompress_excel_bytes(snap.content_zstd), f"ExcelBinOutput/{name}.json"
            npay, npaths = ct.decode_json_bytes(nb, context=ctx), set(snap.hash_paths)
            if npay is None or (not same_raw and not npaths):
                continue
            nrows, norig, ndk, ndod = _extract_table_rows(npay)
            if same_raw or old_raw is None:
                id_f, id_m = _resolve_row_ids(nrows, ndk, npaths)
                is_add = not same_raw
                ckind: ct.ChangeKind = "added" if is_add else "modified"
                orows, pairs = ([], []) if is_add else (nrows, [(i, i) for i in range(len(nrows))])
                alignment = _RowAlignment(id_f, True, pairs, {} if is_add else id_m, id_m)
                cpairs: list[_ColumnPair] = [
                    (None if is_add else p, p, ".".join(p))
                    for p in _order_hash_paths(npaths, nrows)
                ]
            elif (opay := ct.decode_json_bytes(old_raw, context=ctx)) is None:
                continue
            else:
                _, opaths = scan_excel_object_refs_detailed(opay, old_hashes)
                orows, _, odk, odod = _extract_table_rows(opay)
                ckind = "modified"
                alignment = (
                    _align_maps(
                        None,
                        {(k,): i for i, k in enumerate(odk)},
                        {(k,): i for i, k in enumerate(ndk)},
                    )
                    if odod and ndod and odk is not None and ndk is not None
                    else _align_rows(
                        orows, nrows, {p[0] for p in opaths if p}, {p[0] for p in npaths if p}
                    )
                )
                cpairs = _align_hash_paths(
                    opaths, npaths, orows, nrows, alignment.pairs, old_textmaps, new_textmaps
                )
            lctx: _LocCtx = (nb, ndod, npaths, [], [0, 1])
            old_pb = [(op, b) for op, _, b in cpairs if op is not None]
            new_pb = [(np, b) for _, np, b in cpairs if np is not None]
            scols = (
                [(op[0], np[0]) for op, np, _ in cpairs if op and np]
                if all(op and np and len(op) == len(np) == 1 for op, np, _ in cpairs)
                else None
            )
            sorted_pairs = sorted(alignment.pairs, key=lambda p: p[1])
            for loc, kflt in flts:
                old_tm, new_tm = old_textmaps[loc], new_textmaps[loc]
                oget, nget = old_tm.get, new_tm.get
                fcounts, dcache = dict[str, list[int]](), dict[tuple[str, str], list[DiffBlock]]()
                mod_recs: list[el.ExcelDiffRecord] = []
                add_recs: list[el.ExcelDiffRecord] = []
                rem_recs: list[el.ExcelDiffRecord] = []
                if alignment.aligned:
                    matched_o, matched_n, cints = set[int](), set[int](), changed_ints[loc]
                    for oi, ni in sorted_pairs:
                        matched_o.add(oi)
                        matched_n.add(ni)
                        old_r, new_r = orows[oi], nrows[ni]
                        if kflt is not None:
                            if not any(
                                h in kflt
                                for np, b in new_pb
                                for _, h in _extract_row_slots(new_r, np, b)
                            ):
                                continue
                        elif scols is not None and not _row_may_change(old_r, new_r, scols, cints):
                            continue
                        raw_f: list[tuple[int, str, str, str, str, str, str]] = []
                        for op, np, base in cpairs:
                            osl = dict(_extract_row_slots(old_r, op, base)) if op else {}
                            nsl = dict(_extract_row_slots(new_r, np, base)) if np else {}
                            for slot in dict.fromkeys((*nsl, *osl)):
                                oh, nh = osl.get(slot, ""), nsl.get(slot, "")
                                ot, nt = oget(oh, "") if oh else "", nget(nh, "") if nh else ""
                                if ot or nt:
                                    k = 3 if ot == nt else 0 if not ot else 2 if not nt else 1
                                    raw_f.append((k, base, slot, oh, nh, ot, nt))
                        if not (touched := {(b, k) for k, b, *_ in raw_f if k < 3}):
                            continue
                        rline, flines = _locate_record_lines(lctx, norig[ni])
                        for base, bidx in touched:
                            fcounts.setdefault(base, [0, 0, 0])[bidx] += 1
                        fields: list[el.ExcelDiffField] = [
                            (el.UnchangedExcelField if k == 3 else el.AddedExcelField)(
                                field=s, text_key=nh, text=nt, new_line=flines.get(s)
                            )
                            if k in (0, 3)
                            else el.RemovedExcelField(field=s, text_key=oh, text=ot)
                            if k == 2
                            else el.ModifiedExcelField(
                                field=s,
                                old_text_key=oh,
                                new_text_key=nh,
                                diff=dcache[pk]
                                if (pk := (ot, nt)) in dcache
                                else dcache.setdefault(pk, compute_diff_blocks(ot, nt, locale=loc)),
                                new_line=flines.get(s),
                            )
                            for k, _, s, oh, nh, ot, nt in raw_f
                        ]
                        rid = alignment.new_ids.get(ni) or alignment.old_ids.get(oi)
                        mod_recs.append(
                            el.ExcelDiffRecord(
                                change_kind="modified", record_id=rid, new_line=rline, fields=fields
                            )
                        )
                    if kflt is None:
                        add_recs = [
                            _make_side_rec(
                                "added", rl, alignment.new_ids.get(ni), norig[ni], fcounts, lctx
                            )
                            for ni, r in enumerate(nrows)
                            if ni not in matched_n and (rl := _loc_entries(r, new_pb, new_tm))
                        ]
                        rem_recs = [
                            _make_side_rec(
                                "removed", rl, alignment.old_ids.get(oi), None, fcounts, lctx
                            )
                            for oi, r in enumerate(orows)
                            if oi not in matched_o and (rl := _loc_entries(r, old_pb, old_tm))
                        ]
                else:
                    osigs, nsigs = (
                        [
                            (i, tuple((s, t) for _, s, _, t in items), items)
                            for i, r in enumerate(rows)
                            if (items := _loc_entries(r, pb, tm))
                        ]
                        for rows, pb, tm in ((orows, old_pb, old_tm), (nrows, new_pb, new_tm))
                    )
                    for side, prim, oth, dst in (
                        ("added", nsigs, osigs, add_recs),
                        ("removed", osigs, nsigs, rem_recs),
                    ):
                        rcnt = Counter(sig for _, sig, _ in oth)
                        for idx, sig, items in prim:
                            if rcnt[sig] > 0:
                                rcnt[sig] -= 1
                            else:
                                oi = norig[idx] if side == "added" else None
                                dst.append(_make_side_rec(side, items, None, oi, fcounts, lctx))
                if all_recs := [*mod_recs, *add_recs, *rem_recs]:
                    summaries = [
                        el.ExcelFieldDiffSummary(field=b, added=c[0], modified=c[1], removed=c[2])
                        for b in dict.fromkeys((*(b for _, _, b in cpairs), *sorted(fcounts)))
                        if (c := fcounts.get(b)) is not None and any(c)
                    ]
                    blob = el.ExcelDiffBlob(
                        id_field=alignment.id_field, field_summaries=summaries, records=all_recs
                    )
                    rows_out.append(
                        bm.ExcelDiffRow(
                            channel=channel,
                            locale=loc,
                            filename=name,
                            change_kind=ckind,
                            added_records=len(add_recs),
                            removed_records=len(rem_recs),
                            modified_records=len(mod_recs),
                            diff_zstd=el.encode_excel_diff_blob(blob),
                        )
                    )
    return rows_out
