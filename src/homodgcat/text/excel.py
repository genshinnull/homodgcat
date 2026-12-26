from __future__ import annotations

import hashlib
import itertools
import math
from collections import Counter, defaultdict
from collections.abc import Generator, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, cast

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
_U32_SIGN_BIT = 1 << 31
_HASH_FLOOR_100M = 100_000_000
_SINGLE_ROW_FLOOR = 200_000_000
_MIN_BACKGROUND_SIZE = 1_000_000
_MAX_LOG_PVALUE = -6.0 * math.log(10.0)
_EXCLUDED_EXCEL_FILES = frozenset({"DialogExcelConfigData.json", "ReminderExcelConfigData.json"})
_MISSING = object()
type _ColumnPair = tuple[tuple[str, ...] | None, tuple[str, ...] | None, str]
type _KeyMap = dict[tuple[str, ...], int]
type _Canonical = tuple[bytes, bytes, str, bool, int]
type _SideEntry = tuple[str, str, str, str]
type _SigRow = tuple[int, tuple[tuple[str, str], ...], list[_SideEntry]]


def eligible_excel_name(path: str) -> str | None:
    if not path.startswith("ExcelBinOutput/") or not path.endswith(".json") or path.count("/") != 1:
        return None
    name = path[15:]
    return (
        None
        if name in _EXCLUDED_EXCEL_FILES or name.startswith("TalkExcelConfigData")
        else name[:-5]
    )


def build_valid_hash_ints(textmap_keys: Iterable[str]) -> set[int]:
    return {
        val
        for k in textmap_keys
        if k
        and k.isascii()
        and (k.isdigit() or (k[0] == "-" and len(k) > 1 and k[1:].isdigit()))
        and (val := int(k))
    }


def _is_dict_of_dicts(payload: object) -> bool:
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


def _collect_unresolved_values(
    payload: object, unresolved: set[tuple[str, ...]]
) -> dict[tuple[str, ...], set[int]]:
    csets: dict[tuple[str, ...], set[str]] = defaultdict(set)
    for path in unresolved:
        for i in range(len(path)):
            csets[path[:i]].add(path[i])
    ch_by = {p: tuple(ks) for p, ks in csets.items()}
    out: dict[tuple[str, ...], set[int]] = {p: set() for p in unresolved}

    def _walk(obj: object, cur: tuple[str, ...]) -> None:
        if isinstance(obj, list):
            tgt, has_ch = out.get(cur), cur in ch_by
            if tgt is None and not has_ch:
                return
            for x in obj:
                if type(x) is int:
                    if tgt is not None and x != 0:
                        tgt.add(x)
                elif (isinstance(x, dict) and has_ch) or (isinstance(x, list) and x):
                    _walk(x, cur)
        elif isinstance(obj, dict):
            for k in ch_by.get(cur, ()):
                val, nxt = obj.get(k), (*cur, k)
                if type(val) is int:
                    if val != 0 and nxt in unresolved:
                        out[nxt].add(val)
                elif isinstance(val, (list, dict)) and val:
                    _walk(val, nxt)

    for rec in (
        cast("dict[str, object]", payload).values() if _is_dict_of_dicts(payload) else (payload,)
    ):
        _walk(rec, ())
    return out


def _is_u32_hash_column(
    values: set[int], hits: int, total: int, is_single: bool, bg_prob: float
) -> bool:
    if not (n := len(values)) or hits <= 0:
        return False
    if n == 1:
        return is_single and total == 1 and _SINGLE_ROW_FLOOR <= next(iter(values)) <= _U32_MAX
    qmask = ge_100m = ge_sign = lt_100m = 0
    max_lt = n // 2
    for v in values:
        if v <= 0 or v > _U32_MAX:
            return False
        qmask |= 1 << (v >> 30)
        if v >= _HASH_FLOOR_100M:
            ge_100m += 1
            ge_sign += v >= _U32_SIGN_BIT
        else:
            lt_100m += 1
            if lt_100m > max_lt:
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


def _scan_excel_object_refs_impl(
    payload: object,
    valid_hashes: set[int],
    *,
    min_distinct: int = 3,
    min_rate: float = 0.5,
    watch_hashes: set[int] | None = None,
) -> tuple[set[str], set[tuple[str, ...]], bool]:
    if not valid_hashes:
        return set(), set(), watch_hashes is not None
    explicit_hits, exp_cache = set[int](), dict[str, bool]()
    root = _ColumnNode(path=(), is_explicit=False)
    exp_add, exp_chk, node_cls = explicit_hits.add, el.is_explicit_hash_field, _ColumnNode
    u32_max, hfloor, hit_watch = _U32_MAX, _HASH_FLOOR_100M, False

    def _child(parent: _ColumnNode, key: str) -> _ColumnNode:
        if (ch := parent.children.get(key)) is not None:
            return ch
        if (is_exp := exp_cache.get(key)) is None:
            is_exp = exp_cache[key] = exp_chk(key)
        ch = parent.children[key] = node_cls(path=(*parent.path, key), is_explicit=is_exp)
        return ch

    def _rec(node: _ColumnNode, val: int) -> None:
        nonlocal hit_watch
        if watch_hashes is not None and not hit_watch and val in watch_hashes:
            hit_watch = True
        if node.is_explicit:
            if val in valid_hashes:
                exp_add(val)
                node.hits = 1
            return
        node.total += 1
        if val < 0 or val > u32_max:
            node.has_invalid = True
        elif val >= hfloor:
            node.has_ge_100m = True
        if val in valid_hashes:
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
                elif type(x) is int:
                    if x != 0:
                        _rec(node, x)
                elif isinstance(x, list) and x:
                    _walk(x, node)

    is_dod = _is_dict_of_dicts(payload)
    is_single = isinstance(payload, (list, dict)) and (
        len(payload) == 1 or (isinstance(payload, dict) and not is_dod)
    )
    for rec in cast("dict[str, object]", payload).values() if is_dod else (payload,):
        _walk(rec, root)

    matched, accepted = set(explicit_hits), set[tuple[str, ...]]()
    unresolved: dict[tuple[str, ...], _ColumnNode] = {}
    stack = [root]
    while stack:
        cur = stack.pop()
        stack.extend(cur.children.values())
        if cur.is_explicit:
            if cur.hits:
                accepted.add(cur.path)
        elif cur.distinct:
            if (
                len(cur.distinct) >= min_distinct
                and cur.total > 0
                and cur.hits / cur.total >= min_rate
            ):
                matched.update(cur.distinct)
                accepted.add(cur.path)
            elif not cur.has_invalid and cur.has_ge_100m:
                unresolved[cur.path] = cur
    if unresolved:
        bg_prob = max(len(valid_hashes), _MIN_BACKGROUND_SIZE) / _U32_SPACE
        uvals = _collect_unresolved_values(payload, set(unresolved))
        for cp, node in unresolved.items():
            if _is_u32_hash_column(uvals[cp], len(node.distinct), node.total, is_single, bg_prob):
                matched.update(node.distinct)
                accepted.add(cp)
    return {str(v) for v in matched}, accepted, hit_watch


def scan_excel_object_refs_detailed(
    payload: object,
    valid_text_hashes: set[int],
    *,
    min_distinct_matches: int = 3,
    min_hit_rate: float = 0.5,
) -> tuple[set[str], set[tuple[str, ...]]]:
    m, a, _ = _scan_excel_object_refs_impl(
        payload, valid_text_hashes, min_distinct=min_distinct_matches, min_rate=min_hit_rate
    )
    return m, a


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


def collect_excel_first_seen_codes(snapshots: Sequence[tuple[int, FileReader]]) -> dict[str, int]:
    first_seen: dict[str, int] = {}
    for code, reader in snapshots:
        for path in reader.list_files("ExcelBinOutput"):
            if (name := eligible_excel_name(path)) is not None:
                first_seen.setdefault(name, code)
    return first_seen


def _read_excel_batch(
    reader: FileReader, items: Sequence[tuple[str, str]]
) -> list[tuple[str, str, bytes]]:
    if not items:
        return []
    if isinstance(reader, SnapshotReader):
        return [
            (p, n, r)
            for (p, n), r in zip(
                items, read_bytes_batch(reader, [p for p, _ in items]), strict=True
            )
        ]
    out: list[tuple[str, str, bytes]] = []
    for p, n in items:
        try:
            out.append((p, n, reader.read_bytes(p)))
        except FileNotFoundError, KeyError:
            continue
    return out


def _iter_decoded_excel(
    reader: FileReader, items: Sequence[tuple[str, str]]
) -> Generator[tuple[str, bytes, object, str]]:
    git_rd = reader if isinstance(reader, GitSnapshotReader) else None
    for start in range(0, len(items), _BATCH_SIZE):
        for p, name, raw in _read_excel_batch(reader, items[start : start + _BATCH_SIZE]):
            if (payload := ct.decode_json_bytes(raw, context=p)) is not None:
                yield name, raw, payload, (git_rd.blob_oid(p) or "") if git_rd is not None else ""


def list_eligible_excel_files(reader: FileReader) -> list[tuple[str, str]]:
    return [
        (p, n)
        for p in sorted(reader.list_files("ExcelBinOutput"))
        if (n := eligible_excel_name(p)) is not None
    ]


def list_eligible_excel_files_with_sizes(reader: FileReader) -> list[tuple[str, str, int]]:
    eligible = list_eligible_excel_files(reader)
    sizes = (
        reader.blob_sizes("ExcelBinOutput")
        if eligible and isinstance(reader, GitSnapshotReader)
        else {}
    )
    return [(p, n, sizes.get(p, 1)) for p, n in eligible]


def _build_snapshot_file_data(
    filename: str,
    raw: bytes,
    payload: object,
    matched: set[str],
    hash_paths: set[tuple[str, ...]],
    hashes: set[int],
    blob_oid: str,
    canon: _Canonical | None = None,
) -> tuple[ExcelSnapshotFileData, _Canonical]:
    if canon is None:
        canonical = el.format_canonical_excel_json(payload)
        is_dod = _is_dict_of_dicts(payload)
        rc = (
            len(payload)
            if isinstance(payload, list)
            else (len(payload) if is_dod else 1)
            if isinstance(payload, dict)
            else 0
        )
        canon = (
            canonical,
            el.compress_excel_bytes(canonical),
            "" if blob_oid else el.sha256_hex(raw),
            is_dod,
            rc,
        )
    canonical, czstd, sha, is_dod, rc = canon
    line_hashes, line_count = el.collect_line_hashes_from_canonical_bytes(
        canonical,
        accepted_paths=hash_paths,
        valid_hashes=hashes,
        payload=payload,
        is_dict_of_dicts=is_dod,
        explicit_paths_included=True,
    )
    refs = el.summarize_line_hashes(line_hashes)
    for tk in matched:
        refs.setdefault(tk, (1, 1))
    return (
        ExcelSnapshotFileData(
            filename=filename,
            ref_positions=refs,
            line_count=line_count,
            byte_size=len(canonical),
            raw_sha256=sha,
            content_zstd=czstd,
            line_hashes_zstd=el.encode_line_hashes(line_hashes),
            hash_paths=sorted(hash_paths),
            record_count=rc,
            blob_oid=blob_oid,
            raw_byte_size=len(raw),
        ),
        canon,
    )


def extract_excel_snapshot_data(
    reader: FileReader,
    textmap_keys: Iterable[str],
    *,
    valid_text_hashes: set[int] | None = None,
    eligible_subset: Sequence[tuple[str, str]] | None = None,
    min_distinct_matches: int = 3,
    min_hit_rate: float = 0.5,
) -> dict[str, ExcelSnapshotFileData]:
    hashes = (
        valid_text_hashes if valid_text_hashes is not None else build_valid_hash_ints(textmap_keys)
    )
    eligible = (
        list(eligible_subset) if eligible_subset is not None else list_eligible_excel_files(reader)
    )
    if not hashes or not eligible:
        return {}
    out: dict[str, ExcelSnapshotFileData] = {}
    for name, raw, payload, oid in _iter_decoded_excel(reader, eligible):
        matched, hpaths, _ = _scan_excel_object_refs_impl(
            payload, hashes, min_distinct=min_distinct_matches, min_rate=min_hit_rate
        )
        if matched:
            out[name] = _build_snapshot_file_data(name, raw, payload, matched, hpaths, hashes, oid)[
                0
            ]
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
    by_mode: list[list[tuple[str, str]]] = [[], [], []]
    for mode, p, n in items:
        by_mode[mode].append((p, n))

    def _one(
        rd: FileReader | None, vh: set[int] | None, sub: list[tuple[str, str]]
    ) -> dict[str, ExcelSnapshotFileData]:
        return (
            extract_excel_snapshot_data(
                rd,
                (),
                valid_text_hashes=vh,
                eligible_subset=sub,
                min_distinct_matches=min_distinct_matches,
                min_hit_rate=min_hit_rate,
            )
            if sub and rd is not None and vh
            else {}
        )

    rel_out = _one(rel_reader, rel_valid_hashes, by_mode[0])
    beta_out = _one(beta_reader, beta_valid_hashes, by_mode[1])
    if by_mode[2] and beta_reader is not None and rel_valid_hashes and beta_valid_hashes:
        same_bg = max(len(rel_valid_hashes), _MIN_BACKGROUND_SIZE) == max(
            len(beta_valid_hashes), _MIN_BACKGROUND_SIZE
        )
        vh_delta = (rel_valid_hashes ^ beta_valid_hashes) if same_bg else None
        for name, raw, payload, oid in _iter_decoded_excel(rel_reader, by_mode[2]):
            rm, rp, hit_d = _scan_excel_object_refs_impl(
                payload,
                rel_valid_hashes,
                min_distinct=min_distinct_matches,
                min_rate=min_hit_rate,
                watch_hashes=vh_delta,
            )
            if same_bg and not hit_d:
                if rm:
                    rel_out[name] = beta_out[name] = _build_snapshot_file_data(
                        name, raw, payload, rm, rp, rel_valid_hashes, oid
                    )[0]
                continue
            canon: _Canonical | None = None
            if rm:
                rel_out[name], canon = _build_snapshot_file_data(
                    name, raw, payload, rm, rp, rel_valid_hashes, oid
                )
            bm_, bp_, _ = _scan_excel_object_refs_impl(
                payload, beta_valid_hashes, min_distinct=min_distinct_matches, min_rate=min_hit_rate
            )
            if bm_:
                beta_out[name] = _build_snapshot_file_data(
                    name, raw, payload, bm_, bp_, beta_valid_hashes, oid, canon
                )[0]
    return rel_out, beta_out


def merge_excel_snapshot_data(
    rel_data: Mapping[str, ExcelSnapshotFileData],
    beta_data: Mapping[str, ExcelSnapshotFileData] | None,
    *,
    first_seen_codes: Mapping[str, int] | None = None,
    default_rel_code: int = 0,
    default_beta_code: int = 0,
) -> tuple[list[bm.ExcelFileRow], list[bm.ExcelRefRow], list[bm.ExcelFileContentRow]]:
    bmap: Mapping[str, ExcelSnapshotFileData] = (
        beta_data if beta_data is not None else dict[str, ExcelSnapshotFileData]()
    )
    files: list[bm.ExcelFileRow] = []
    refs: list[bm.ExcelRefRow] = []
    contents: list[bm.ExcelFileContentRow] = []
    ref_cls = bm.ExcelRefRow
    for fid, fn in enumerate(sorted(rel_data.keys() | bmap.keys()), start=1):
        re_, be_ = rel_data.get(fn), bmap.get(fn)
        rp_map, bp_map = re_.ref_positions if re_ else {}, be_.ref_positions if be_ else {}
        fb = default_rel_code if re_ is not None else default_beta_code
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
                first_seen_code=first_seen_codes.get(fn, fb)
                if first_seen_codes is not None
                else fb,
                record_count_rel=re_.record_count if re_ else 0,
                record_count_beta=be_.record_count if be_ else 0,
                byte_size_rel=re_.byte_size if re_ else 0,
                byte_size_beta=be_.byte_size if be_ else 0,
            )
        )
        for ch, e in zip(ct.CHANNELS, (re_, be_), strict=True):
            if e is not None:
                contents.append(
                    bm.ExcelFileContentRow(
                        filename=fn,
                        channel=ch,
                        line_count=e.line_count,
                        byte_size=e.byte_size,
                        content_zstd=e.content_zstd,
                        line_hashes_zstd=e.line_hashes_zstd,
                    )
                )
        pairs: Iterable[tuple[str, tuple[int, int] | None, tuple[int, int] | None]] = (
            ((tk, pos, pos) for tk in sorted(rp_map) for pos in (rp_map[tk],))
            if re_ is be_ and re_ is not None
            else (
                (tk, rp_map.get(tk), bp_map.get(tk)) for tk in sorted(rp_map.keys() | bp_map.keys())
            )
        )
        refs.extend(
            ref_cls(
                text_key=tk,
                filename=fn,
                in_rel=rp is not None,
                in_beta=bp is not None,
                first_line_rel=rp[0] if rp else 0,
                match_count_rel=rp[1] if rp else 0,
                first_line_beta=bp[0] if bp else 0,
                match_count_beta=bp[1] if bp else 0,
            )
            for tk, rp, bp in pairs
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
        if is_s:
            raw = row.get(col0, _MISSING)
            a = None if raw is _MISSING else _scalar_anchor(raw)
            key = (a,) if a is not None else None
        else:
            raw = None
            parts = [v for c in cols if (v := _scalar_anchor(row.get(c))) is not None]
            key = tuple(parts) if len(parts) == len(cols) else None
        if key is None:
            miss_abs = miss_abs and raw is _MISSING
            miss_n, miss_i = miss_n + 1, i
            if (not is_s or miss_n > 1) and (total - miss_n) < needed:
                return None
            continue
        if is_s:
            if type(raw) is not int or raw <= 0:
                all_pos = False
            elif raw == 1:
                has_one = True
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
    cands = [
        (len(uniq), k)
        for k in keys
        if len(vals := [a for r in rows if (a := _scalar_anchor(r.get(k))) is not None]) >= min_cov
        and len(uniq := set(vals)) > 1
    ]
    if len(cands) < 2:
        return ()
    cands.sort(key=lambda x: (-x[0], _anchor_priority(x[1], hash_keys)))
    top = [k for _, k in cands[:10]]
    return ((2, top), (3, top[:6]))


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
    if isinstance(payload, dict):
        if _is_dict_of_dicts(payload):
            rows = [cast("dict[str, object]", v) for v in payload.values() if isinstance(v, dict)]
            return rows, list(range(len(rows))), [str(k) for k in payload], True
        return [cast("dict[str, object]", payload)], [0], None, False
    return [], [], None, False


def _resolve_row_ids(
    rows: Sequence[dict[str, object]],
    dict_keys: Sequence[str] | None,
    hash_paths: set[tuple[str, ...]],
) -> tuple[str | None, dict[int, str]]:
    if dict_keys is not None:
        return None, dict(enumerate(dict_keys))
    if not rows:
        return None, {}
    hroots = {p[0] for p in hash_paths if p}
    non_uniq: list[str] = []
    for k in sorted(
        {k for r in rows for k in r if _is_anchor_col(k, hroots)},
        key=lambda n: _anchor_priority(n, hroots),
    ):
        if (um := _unique_map(rows, (k,))) is not None:
            return k, {i: v[0] for v, i in um.items()}
        non_uniq.append(k)
    if len(rows) >= 2:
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
    best_sc: tuple[float, int, int, str] | None = None
    best_s: tuple[str, _KeyMap, _KeyMap] | None = None
    non_uniq: list[str] = []
    for k in shared:
        if (ov := _unique_map(old_rows, (k,))) is None or (
            nv := _unique_map(new_rows, (k,))
        ) is None:
            non_uniq.append(k)
            continue
        if not (common := ov.keys() & nv.keys()):
            continue
        overlap = len(common) / min(len(ov), len(nv))
        if overlap < 0.25 and len(common) < 2:
            continue
        prio = _anchor_priority(k, all_h)
        score = (overlap, len(common), -prio[1], k)
        if best_sc is None or score > best_sc:
            best_sc, best_s = score, (k, ov, nv)
            if overlap >= 0.99 and prio[1] == 0:
                break
    if best_s is not None:
        return _align_maps(*best_s)

    best_cs: tuple[float, int] | None = None
    best_c: tuple[str, _KeyMap, _KeyMap] | None = None
    for arity, pool in _composite_pools(old_rows, non_uniq, all_h):
        if best_c is not None:
            break
        for cols in itertools.combinations(pool, arity):
            if (
                (oc := _unique_map(old_rows, cols)) is None
                or (nc := _unique_map(new_rows, cols)) is None
                or not (cc := oc.keys() & nc.keys())
            ):
                continue
            overlap = len(cc) / min(len(oc), len(nc))
            if overlap >= 0.3 and (best_cs is None or (overlap, len(cc)) > best_cs):
                best_cs, best_c = (overlap, len(cc)), (", ".join(cols), oc, nc)
                if overlap >= 0.99:
                    break
    if best_c is not None:
        return _align_maps(*best_c)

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
            bpairs = [(uo[bok][v], un[bnk][v]) for v in uo[bok] if v in un[bnk]]
            if not any(
                cok == bok
                and cov == tov
                and ccnt == tcnt
                and [(uo[cok][v], un[cnk][v]) for v in uo[cok] if v in un[cnk]] != bpairs
                for cov, ccnt, _, cok, cnk in rcands[1:]
            ):
                return _align_maps(bnk, uo[bok], un[bnk])

    if len(old_rows) == 1 and len(new_rows) == 1:
        for k in shared:
            if (vs := _scalar_anchor(old_rows[0].get(k))) and vs == _scalar_anchor(
                new_rows[0].get(k)
            ):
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
            _walk(
                obj[seg],
                depth + 1,
                f"{pfx}.{seg}" if pfx else (base if depth == 0 and plen == 1 else seg),
            )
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
            if k in roots and k not in seen:
                seen[k] = len(seen)
        if len(seen) == len(roots):
            break
    fb = len(seen) + 1
    return sorted(plist, key=lambda p: (seen.get(p[0], fb) if p else fb, p))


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
    o2n: dict[tuple[str, ...], tuple[str, ...]] = {p: p for p in shared}
    matched_n: set[tuple[str, ...]] = set(shared)
    if only_o and only_n and pairs:
        ovecs, nvecs = (
            {
                p: [tuple(h for _, h in _extract_row_slots(rows[pr[si]], p, "")) for pr in pairs]
                for p in ps
            }
            for ps, rows, si in ((only_o, old_rows, 0), (only_n, new_rows, 1))
        )
        scored: list[tuple[float, int, tuple[str, ...], tuple[str, ...]]] = []
        for po in only_o:
            for pn in only_n:
                both = eq = 0
                for vo, vn in zip(ovecs[po], nvecs[pn], strict=True):
                    if vo or vn:
                        both += 1
                        if vo == vn or any(
                            (ot := tuple(old_tms[loc].get(k, "") for k in vo))
                            == tuple(new_tms[loc].get(k, "") for k in vn)
                            and any(ot)
                            for loc in ct.LOCALES
                        ):
                            eq += 1
                if both and eq / both >= 0.5:
                    scored.append((eq / both, eq, po, pn))
        used_o: set[tuple[str, ...]] = set()
        for _, _, po, pn in sorted(scored, key=lambda x: (-x[0], -x[1], x[2], x[3])):
            if po not in used_o and pn not in matched_n:
                o2n[po] = pn
                used_o.add(po)
                matched_n.add(pn)
        ro, rn = [p for p in only_o if p not in used_o], [p for p in only_n if p not in matched_n]
        if len(old_rows) == 1 and len(new_rows) == 1 and len(ro) == 1 and len(rn) == 1:
            o2n[ro[0]] = rn[0]
    n2o = {pn: po for po, pn in o2n.items()}
    cols: list[_ColumnPair] = [
        (
            po
            if (po := n2o.get(pn)) is not None
            else (pn if any(_extract_row_slots(r, pn, "") for r in old_rows) else None),
            pn,
            ".".join(pn),
        )
        for pn in _order_hash_paths(new_paths, new_rows)
    ]
    cols.extend(
        (po, po if any(_extract_row_slots(r, po, "") for r in new_rows) else None, ".".join(po))
        for po in _order_hash_paths([p for p in old_paths if p not in o2n], old_rows)
    )
    return cols


class _NewLineLocator:
    __slots__ = ("_is_dod", "_last_b", "_last_l", "_new_bytes", "_spans", "_targets")

    def __init__(self, new_bytes: bytes, is_dod: bool, targets: set[tuple[str, ...]]) -> None:
        self._new_bytes, self._is_dod, self._targets = new_bytes, is_dod, targets
        self._spans: list[tuple[int, int]] | None = None
        self._last_b, self._last_l = 0, 1

    def locate(self, idx: int) -> tuple[int | None, dict[str, int]]:
        if self._spans is None:
            self._spans = el.find_top_level_record_byte_spans(
                self._new_bytes, is_dict_of_dicts=self._is_dod
            )
        if not 0 <= idx < len(self._spans):
            return None, {}
        sb, eb = self._spans[idx]
        sline = (
            self._last_l + self._new_bytes.count(b"\n", self._last_b, sb)
            if sb >= self._last_b
            else self._new_bytes.count(b"\n", 0, sb) + 1
        )
        self._last_b, self._last_l = sb, sline
        return sline, el.index_record_field_lines(
            self._new_bytes[sb:eb].decode("utf-8").splitlines(),
            start_line=sline,
            target_paths=self._targets,
        )


def _localized_row_entries(
    row: dict[str, object], path_bases: Sequence[tuple[tuple[str, ...], str]], tm: Mapping[str, str]
) -> list[_SideEntry]:
    return [
        (b, s, h, t)
        for p, b in path_bases
        for s, h in _extract_row_slots(row, p, b)
        if (t := tm.get(h, ""))
    ]


@dataclass(frozen=True, slots=True)
class _DiffPlan:
    change_kind: ct.ChangeKind
    old_rows: list[dict[str, object]]
    new_rows: list[dict[str, object]]
    new_orig_indices: list[int]
    alignment: _RowAlignment
    col_pairs: list[_ColumnPair]
    locator: _NewLineLocator
    locale_filters: list[tuple[ct.Locale, set[str] | None]]


def _row_has_int_hit(
    row: dict[str, object], cols: Sequence[tuple[str, str]], targets: set[int]
) -> bool:
    for _, nk in cols:
        v = row.get(nk)
        if type(v) is int:
            if v != 0 and v in targets:
                return True
        elif isinstance(v, list) and any(type(e) is int and e != 0 and e in targets for e in v):
            return True
    return False


def _row_may_change(
    old_r: dict[str, object],
    new_r: dict[str, object],
    cols: Sequence[tuple[str, str]],
    cints: set[int],
) -> bool:
    for ok, nk in cols:
        ov, nv = old_r.get(ok), new_r.get(nk)
        if type(ov) is not type(nv) or ov != nv:
            return True
        if type(ov) is int:
            if ov != 0 and ov in cints:
                return True
        elif isinstance(ov, list):
            assert isinstance(nv, list)
            if any(
                type(eo) is not type(en) or (type(eo) is int and eo != 0 and eo in cints)
                for eo, en in zip(ov, nv, strict=True)
            ):
                return True
    return False


def _build_locale_diff_row(
    channel: ct.Channel,
    locale: ct.Locale,
    filename: str,
    plan: _DiffPlan,
    old_tm: Mapping[str, str],
    new_tm: Mapping[str, str],
    changed_filter: set[str] | None = None,
    changed_ints: set[int] | None = None,
) -> bm.ExcelDiffRow | None:
    old_rows, new_rows, new_orig = plan.old_rows, plan.new_rows, plan.new_orig_indices
    alignment, col_pairs, locator = plan.alignment, plan.col_pairs, plan.locator
    old_pb = [(op, b) for op, _, b in col_pairs if op is not None]
    new_pb = [(np, b) for _, np, b in col_pairs if np is not None]
    fcounts: dict[str, list[int]] = {}
    mod_recs: list[el.ExcelDiffRecord] = []
    add_recs: list[el.ExcelDiffRecord] = []
    rem_recs: list[el.ExcelDiffRecord] = []
    dcache: dict[tuple[str, str], list[DiffBlock]] = {}

    def _side_rec(
        side: Literal["added", "removed"],
        entries: Sequence[_SideEntry],
        rid: str | None,
        orig_i: int | None,
    ) -> el.ExcelDiffRecord:
        is_add = side == "added"
        rline, flines = locator.locate(orig_i) if is_add and orig_i is not None else (None, {})
        for base in {b for b, _, _, _ in entries}:
            fcounts.setdefault(base, [0, 0, 0])[0 if is_add else 2] += 1
        fields: list[el.ExcelDiffField] = (
            [
                el.AddedExcelField(field=s, text_key=h, text=t, new_line=flines.get(s))
                for _, s, h, t in entries
            ]
            if is_add
            else [el.RemovedExcelField(field=s, text_key=h, text=t) for _, s, h, t in entries]
        )
        return el.ExcelDiffRecord(change_kind=side, record_id=rid, new_line=rline, fields=fields)

    if alignment.aligned:
        matched_o, matched_n = set[int](), set[int]()
        scols = (
            [(op[0], np[0]) for op, np, _ in col_pairs if op and np]
            if all(op and np and len(op) == 1 and len(np) == 1 for op, np, _ in col_pairs)
            else None
        )
        fints = build_valid_hash_ints(changed_filter) if changed_filter and scols else None
        oget, nget = old_tm.get, new_tm.get
        for oi, ni in sorted(alignment.pairs, key=lambda p: p[1]):
            matched_o.add(oi)
            matched_n.add(ni)
            old_r, new_r = old_rows[oi], new_rows[ni]
            if changed_filter is not None:
                if scols is not None and fints is not None:
                    if not _row_has_int_hit(new_r, scols, fints):
                        continue
                elif not any(
                    h in changed_filter
                    for np, b in new_pb
                    for _, h in _extract_row_slots(new_r, np, b)
                ):
                    continue
            elif (
                scols is not None
                and changed_ints is not None
                and not _row_may_change(old_r, new_r, scols, changed_ints)
            ):
                continue
            entries: list[tuple[str, el.ExcelDiffField]] = []
            touched: set[tuple[str, int]] = set()
            for op, np, base in col_pairs:
                spairs: Sequence[tuple[str, str | None, str | None]] | None = None
                if (not op or len(op) == 1) and (not np or len(np) == 1):
                    ov, nv = old_r.get(op[0]) if op else None, new_r.get(np[0]) if np else None
                    if not isinstance(ov, list) and not isinstance(nv, list):
                        oh = str(ov) if type(ov) is int and ov != 0 else None
                        nh = str(nv) if type(nv) is int and nv != 0 else None
                        spairs = ((base, oh, nh),) if oh or nh else ()
                if spairs is None:
                    osl = dict(_extract_row_slots(old_r, op, base)) if op else {}
                    nsl = dict(_extract_row_slots(new_r, np, base)) if np else {}
                    spairs = [(s, osl.get(s), nsl.get(s)) for s in dict.fromkeys((*nsl, *osl))]
                for slot, oh, nh in spairs:
                    ot, nt = oget(oh, "") if oh else "", nget(nh, "") if nh else ""
                    if not ot and not nt:
                        continue
                    if ot == nt and nh is not None:
                        entries.append(
                            (slot, el.UnchangedExcelField(field=slot, text_key=nh, text=nt))
                        )
                    elif not ot and nh is not None:
                        touched.add((base, 0))
                        entries.append((slot, el.AddedExcelField(field=slot, text_key=nh, text=nt)))
                    elif not nt and oh is not None:
                        touched.add((base, 2))
                        entries.append(
                            (slot, el.RemovedExcelField(field=slot, text_key=oh, text=ot))
                        )
                    elif oh is not None and nh is not None:
                        touched.add((base, 1))
                        if (blks := dcache.get((ot, nt))) is None:
                            blks = dcache[(ot, nt)] = compute_diff_blocks(ot, nt, locale=locale)
                        entries.append(
                            (
                                slot,
                                el.ModifiedExcelField(
                                    field=slot, old_text_key=oh, new_text_key=nh, diff=blks
                                ),
                            )
                        )
            if not touched:
                continue
            rline, flines = locator.locate(new_orig[ni])
            for base, bidx in touched:
                fcounts.setdefault(base, [0, 0, 0])[bidx] += 1
            fields = [
                f
                if isinstance(f, el.RemovedExcelField) or (ln := flines.get(s)) is None
                else msgspec.structs.replace(f, new_line=ln)
                for s, f in entries
            ]
            mod_recs.append(
                el.ExcelDiffRecord(
                    change_kind="modified",
                    record_id=alignment.new_ids.get(ni) or alignment.old_ids.get(oi),
                    new_line=rline,
                    fields=fields,
                )
            )
        if changed_filter is None:
            add_recs.extend(
                _side_rec("added", rl, alignment.new_ids.get(ni), new_orig[ni])
                for ni, r in enumerate(new_rows)
                if ni not in matched_n and (rl := _localized_row_entries(r, new_pb, new_tm))
            )
            rem_recs.extend(
                _side_rec("removed", rl, alignment.old_ids.get(oi), None)
                for oi, r in enumerate(old_rows)
                if oi not in matched_o and (rl := _localized_row_entries(r, old_pb, old_tm))
            )
    else:
        osigs, nsigs = (
            [
                (i, tuple((s, t) for _, s, _, t in items), items)
                for i, r in enumerate(rows)
                if (items := _localized_row_entries(r, pb, tm))
            ]
            for rows, pb, tm in ((old_rows, old_pb, old_tm), (new_rows, new_pb, new_tm))
        )

        def _unaligned(
            side: Literal["added", "removed"], prim: list[_SigRow], oth: list[_SigRow]
        ) -> list[el.ExcelDiffRecord]:
            rcnt = Counter(sig for _, sig, _ in oth)
            out: list[el.ExcelDiffRecord] = []
            for idx, sig, items in prim:
                if rcnt[sig] > 0:
                    rcnt[sig] -= 1
                else:
                    out.append(
                        _side_rec(side, items, None, new_orig[idx] if side == "added" else None)
                    )
            return out

        add_recs, rem_recs = _unaligned("added", nsigs, osigs), _unaligned("removed", osigs, nsigs)

    if not (all_recs := [*mod_recs, *add_recs, *rem_recs]):
        return None
    summaries = [
        el.ExcelFieldDiffSummary(field=b, added=c[0], modified=c[1], removed=c[2])
        for b in dict.fromkeys((*(b for _, _, b in col_pairs), *sorted(fcounts)))
        if (c := fcounts.get(b)) is not None and (c[0] or c[1] or c[2])
    ]
    return bm.ExcelDiffRow(
        channel=channel,
        locale=locale,
        filename=filename,
        change_kind=plan.change_kind,
        added_records=len(add_recs),
        removed_records=len(rem_recs),
        modified_records=len(mod_recs),
        diff_zstd=el.encode_excel_diff_blob(
            el.ExcelDiffBlob(
                id_field=alignment.id_field, field_summaries=summaries, records=all_recs
            )
        ),
    )


def _same_blob_oid(
    old_git: GitSnapshotReader | None, snap_map: Mapping[str, ExcelSnapshotFileData], fn: str
) -> bool:
    return (
        old_git is not None
        and (s := snap_map.get(fn)) is not None
        and bool(s.blob_oid)
        and old_git.blob_oid(f"ExcelBinOutput/{fn}.json") == s.blob_oid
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
        if not (
            _same_blob_oid(old_git, new_snapshot_data, n)
            and all(
                new_snapshot_data[n].ref_positions.keys().isdisjoint(changed_textmap_keys[loc])
                for loc in ct.LOCALES
            )
        )
    ]


def _raw_matches_snap(old_raw: bytes, snap: ExcelSnapshotFileData, *, old_is_git: bool) -> bool:
    if (old_is_git and snap.blob_oid) or (
        snap.raw_byte_size and len(old_raw) != snap.raw_byte_size
    ):
        return False
    if snap.raw_sha256:
        return el.sha256_hex(old_raw) == snap.raw_sha256
    return bool(snap.blob_oid) and (
        hashlib.sha1(f"blob {len(old_raw)}\0".encode("ascii") + old_raw).hexdigest()
        == snap.blob_oid
    )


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
    old_hashes = (
        old_valid_text_hashes
        if old_valid_text_hashes is not None
        else build_valid_hash_ints(old_textmaps["CHS"].keys() | old_textmaps["EN"].keys())
    )
    changed_keys = (
        changed_textmap_keys
        if changed_textmap_keys is not None
        else {
            loc: {k for k, v in new_textmaps[loc].items() if old_textmaps[loc].get(k, "") != v}
            | {k for k, v in old_textmaps[loc].items() if v and new_textmaps[loc].get(k, "") != v}
            for loc in ct.LOCALES
        }
    )
    changed_ints = {loc: build_valid_hash_ints(changed_keys[loc]) for loc in ct.LOCALES}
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
    default_filters: list[tuple[ct.Locale, set[str] | None]] = [(loc, None) for loc in ct.LOCALES]
    old_git = old_reader if isinstance(old_reader, GitSnapshotReader) else None

    def _load_new(
        fn: str, snap: ExcelSnapshotFileData
    ) -> tuple[object, set[tuple[str, ...]], bytes] | None:
        nb = el.decompress_excel_bytes(snap.content_zstd)
        payload = ct.decode_json_bytes(nb, context=f"ExcelBinOutput/{fn}.json")
        return (payload, set(snap.hash_paths), nb) if payload is not None else None

    def _single(
        ck: ct.ChangeKind,
        payload: object,
        hpaths: set[tuple[str, ...]],
        nb: bytes,
        flts: list[tuple[ct.Locale, set[str] | None]],
    ) -> _DiffPlan:
        rows, orig, dkeys, is_dod = _extract_table_rows(payload)
        id_f, id_m = _resolve_row_ids(rows, dkeys, hpaths)
        is_add = ck == "added"
        pairs = [] if is_add else [(i, i) for i in range(len(rows))]
        return _DiffPlan(
            ck,
            [] if is_add else rows,
            rows,
            orig,
            _RowAlignment(id_f, True, pairs, {} if is_add else id_m, id_m),
            [(None if is_add else p, p, ".".join(p)) for p in _order_hash_paths(hpaths, rows)],
            _NewLineLocator(nb, is_dod, hpaths),
            flts,
        )

    rows_out: list[bm.ExcelDiffRow] = []
    for start in range(0, len(filenames), _BATCH_SIZE):
        batch = filenames[start : start + _BATCH_SIZE]
        same_oids = {n for n in batch if _same_blob_oid(old_git, new_snapshot_data, n)}
        rpairs = [
            (p, n)
            for n in batch
            if n not in same_oids and (p := f"ExcelBinOutput/{n}.json") in old_paths
        ]
        old_raws = {n: r for _, n, r in _read_excel_batch(old_reader, rpairs)}
        for name in batch:
            snap = new_snapshot_data[name]
            same_oid = name in same_oids
            old_raw = None if same_oid else old_raws.get(name)
            plan: _DiffPlan | None = None
            if not same_oid and old_raw is None:
                if (loaded := _load_new(name, snap)) and loaded[1]:
                    plan = _single("added", *loaded, default_filters)
            elif same_oid or (
                old_raw is not None
                and _raw_matches_snap(old_raw, snap, old_is_git=old_git is not None)
            ):
                flts: list[tuple[ct.Locale, set[str] | None]] = []
                lhashes: list[tuple[int, str]] | None = None
                rkeys = snap.ref_positions.keys()
                for loc in ct.LOCALES:
                    if not rkeys.isdisjoint(cset := changed_keys[loc]):
                        if lhashes is None:
                            lhashes = el.decode_line_hashes(snap.line_hashes_zstd)
                        if mkeys := {tk for _, tk in lhashes if tk in cset}:
                            flts.append((loc, mkeys))
                if flts and (loaded := _load_new(name, snap)) is not None:
                    plan = _single("modified", *loaded, flts)
            else:
                assert old_raw is not None
                opay = ct.decode_json_bytes(old_raw, context=f"ExcelBinOutput/{name}.json")
                if opay is not None and (loaded := _load_new(name, snap)) is not None and loaded[1]:
                    npay, npaths, nbytes = loaded
                    _, opaths = scan_excel_object_refs_detailed(opay, old_hashes)
                    orows, _, odk, odod = _extract_table_rows(opay)
                    nrows, norig, ndk, ndod = _extract_table_rows(npay)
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
                    plan = _DiffPlan(
                        "modified",
                        orows,
                        nrows,
                        norig,
                        alignment,
                        cpairs,
                        _NewLineLocator(nbytes, ndod, npaths),
                        default_filters,
                    )
            if plan is None:
                continue
            for loc, kflt in plan.locale_filters:
                if (
                    drow := _build_locale_diff_row(
                        channel,
                        loc,
                        name,
                        plan,
                        old_textmaps[loc],
                        new_textmaps[loc],
                        kflt,
                        changed_ints[loc] if plan.change_kind == "modified" else None,
                    )
                ) is not None:
                    rows_out.append(drow)
    return rows_out
