from __future__ import annotations

import hashlib
import itertools
import math
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Literal, cast

import msgspec

from homodgcat.bundle import models as bundle_models
from homodgcat.core import excel_localize
from homodgcat.core import types as core_types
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
type _ColumnPair = tuple[tuple[str, ...] | None, tuple[str, ...] | None, str]


def eligible_excel_name(path: str) -> str | None:
    if not path.startswith("ExcelBinOutput/") or not path.endswith(".json") or path.count("/") != 1:
        return None
    filename = path.split("/", 1)[1]
    if filename in _EXCLUDED_EXCEL_FILES or filename.startswith("TalkExcelConfigData"):
        return None
    return filename.removesuffix(".json")


def build_valid_hash_ints(textmap_keys: Iterable[str]) -> set[int]:
    out: set[int] = set()
    add = out.add
    for key in textmap_keys:
        if (
            key
            and key.isascii()
            and (key.isdigit() or (key[0] == "-" and len(key) > 1 and key[1:].isdigit()))
            and (val := int(key))
        ):
            add(val)
    return out


def _is_dict_of_dicts(payload: object) -> bool:
    return (
        isinstance(payload, dict)
        and bool(payload)
        and all(isinstance(val, dict) for val in payload.values())
    )


def _is_binomial_significant(hits: int, trials: int, prob: float) -> bool:
    if hits < 2 or hits > trials or prob <= 0.0 or prob >= 1.0 or hits <= trials * prob:
        return False
    lgamma = math.lgamma
    first_log = (
        lgamma(trials + 1)
        - lgamma(hits + 1)
        - lgamma(trials - hits + 1)
        + hits * math.log(prob)
        + (trials - hits) * math.log1p(-prob)
    )
    if first_log > _MAX_LOG_PVALUE:
        return False
    log_odds, current, tail_sum = math.log(prob / (1.0 - prob)), first_log, 1.0
    for idx in range(hits + 1, trials + 1):
        current += math.log((trials - idx + 1) / idx) + log_odds
        if (delta := current - first_log) < -20.0:
            break
        tail_sum += math.exp(delta)
    return (first_log + math.log(tail_sum)) <= _MAX_LOG_PVALUE


def _collect_unresolved_values(
    payload: object, unresolved_paths: set[tuple[str, ...]]
) -> dict[tuple[str, ...], set[int]]:
    child_sets: dict[tuple[str, ...], set[str]] = defaultdict(set)
    for path in unresolved_paths:
        for idx in range(len(path)):
            child_sets[path[:idx]].add(path[idx])
    children_by_path = {path: tuple(keys) for path, keys in child_sets.items()}
    collected: dict[tuple[str, ...], set[int]] = {path: set() for path in unresolved_paths}

    def _walk(obj: object, current_path: tuple[str, ...]) -> None:
        if isinstance(obj, list):
            target, has_children = collected.get(current_path), current_path in children_by_path
            if target is None and not has_children:
                return
            for item in obj:
                if type(item) is int:
                    if target is not None and item != 0:
                        target.add(item)
                elif (isinstance(item, dict) and has_children) or (isinstance(item, list) and item):
                    _walk(item, current_path)
        elif isinstance(obj, dict):
            for key in children_by_path.get(current_path, ()):
                val, next_path = obj.get(key), (*current_path, key)
                if type(val) is int:
                    if val != 0 and next_path in unresolved_paths:
                        collected[next_path].add(val)
                elif isinstance(val, (list, dict)) and val:
                    _walk(val, next_path)

    for record in (
        cast("dict[str, object]", payload).values() if _is_dict_of_dicts(payload) else (payload,)
    ):
        _walk(record, ())
    return collected


def _is_u32_hash_column(
    values: set[int], hits: int, total: int, is_single_row: bool, background_prob: float
) -> bool:
    if not (count := len(values)) or hits <= 0:
        return False
    if count == 1:
        val = next(iter(values))
        return is_single_row and total == 1 and _SINGLE_ROW_FLOOR <= val <= _U32_MAX
    quadrant_mask = ge_100m = ge_sign = lt_100m = 0
    max_lt_100m = count // 2
    for val in values:
        if val <= 0 or val > _U32_MAX:
            return False
        quadrant_mask |= 1 << (val >> 30)
        if val >= _HASH_FLOOR_100M:
            ge_100m += 1
            if val >= _U32_SIGN_BIT:
                ge_sign += 1
        else:
            lt_100m += 1
            if lt_100m > max_lt_100m:
                return False
    frac_100m, quadrant_count = ge_100m / count, quadrant_mask.bit_count()
    if hits >= 2 and frac_100m >= 0.5 and _is_binomial_significant(hits, count, background_prob):
        return True
    if (
        quadrant_count >= 3
        and frac_100m >= 0.5
        and (
            count < 20
            or (quadrant_count == 4 and 0.2 <= ge_sign / count <= 0.8 and frac_100m >= 0.8)
        )
    ):
        return True
    return count == 2 and quadrant_count == 2 and ge_sign >= 1 and ge_100m == 2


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
    valid_text_hashes: set[int],
    *,
    min_distinct_matches: int = 3,
    min_hit_rate: float = 0.5,
    watch_hashes: set[int] | None = None,
) -> tuple[set[str], set[tuple[str, ...]], bool]:
    if not valid_text_hashes:
        return set(), set(), watch_hashes is not None
    explicit_hits: set[int] = set()
    explicit_cache: dict[str, bool] = {}
    root = _ColumnNode(path=(), is_explicit=False)
    explicit_add = explicit_hits.add
    explicit_check = excel_localize.is_explicit_hash_field
    node_cls = _ColumnNode
    u32_max = _U32_MAX
    hash_floor = _HASH_FLOOR_100M
    hit_watch = False

    def _get_child(parent: _ColumnNode, key: str) -> _ColumnNode:
        children = parent.children
        if (child := children.get(key)) is not None:
            return child
        if (is_explicit := explicit_cache.get(key)) is None:
            is_explicit = explicit_cache[key] = explicit_check(key)
        child = children[key] = node_cls(path=(*parent.path, key), is_explicit=is_explicit)
        return child

    def _walk(obj: object, node: _ColumnNode) -> None:
        nonlocal hit_watch
        if isinstance(obj, list):
            for item in obj:
                if type(item) is int:
                    if item != 0:
                        if watch_hashes is not None and not hit_watch and item in watch_hashes:
                            hit_watch = True
                        if node.is_explicit:
                            if item in valid_text_hashes:
                                explicit_add(item)
                                node.hits = 1
                        else:
                            node.total += 1
                            if item < 0 or item > u32_max:
                                node.has_invalid = True
                            elif item >= hash_floor:
                                node.has_ge_100m = True
                            if item in valid_text_hashes:
                                node.hits += 1
                                node.distinct.add(item)
                elif (type(item) is dict or type(item) is list) and item:
                    _walk(item, node)
        elif isinstance(obj, dict):
            children = node.children
            children_get = children.get
            for key, val in obj.items():
                if type(val) is int:
                    if val != 0:
                        if watch_hashes is not None and not hit_watch and val in watch_hashes:
                            hit_watch = True
                        if (child := children_get(key)) is None:
                            if (is_explicit := explicit_cache.get(key)) is None:
                                is_explicit = explicit_cache[key] = explicit_check(key)
                            child = children[key] = node_cls(
                                path=(*node.path, key), is_explicit=is_explicit
                            )
                        if child.is_explicit:
                            if val in valid_text_hashes:
                                explicit_add(val)
                                child.hits = 1
                        else:
                            child.total += 1
                            if val < 0 or val > u32_max:
                                child.has_invalid = True
                            elif val >= hash_floor:
                                child.has_ge_100m = True
                            if val in valid_text_hashes:
                                child.hits += 1
                                child.distinct.add(val)
                elif (type(val) is list or type(val) is dict) and val:
                    _walk(val, _get_child(node, key))

    is_dod = _is_dict_of_dicts(payload)
    is_single_row = isinstance(payload, (list, dict)) and (
        len(payload) == 1 or (isinstance(payload, dict) and not is_dod)
    )
    root_children = root.children
    root_get = root_children.get
    if isinstance(payload, list):
        for item in payload:
            if type(item) is dict:
                for key, val in item.items():
                    if type(val) is int:
                        if val != 0:
                            if watch_hashes is not None and not hit_watch and val in watch_hashes:
                                hit_watch = True
                            if (child := root_get(key)) is None:
                                if (is_explicit := explicit_cache.get(key)) is None:
                                    is_explicit = explicit_cache[key] = explicit_check(key)
                                child = root_children[key] = node_cls(
                                    path=(key,), is_explicit=is_explicit
                                )
                            if child.is_explicit:
                                if val in valid_text_hashes:
                                    explicit_add(val)
                                    child.hits = 1
                            else:
                                child.total += 1
                                if val < 0 or val > u32_max:
                                    child.has_invalid = True
                                elif val >= hash_floor:
                                    child.has_ge_100m = True
                                if val in valid_text_hashes:
                                    child.hits += 1
                                    child.distinct.add(val)
                    elif (type(val) is list or type(val) is dict) and val:
                        _walk(val, _get_child(root, key))
            elif type(item) is int:
                if item != 0:
                    if watch_hashes is not None and not hit_watch and item in watch_hashes:
                        hit_watch = True
                    root.total += 1
                    if item < 0 or item > u32_max:
                        root.has_invalid = True
                    elif item >= hash_floor:
                        root.has_ge_100m = True
                    if item in valid_text_hashes:
                        root.hits += 1
                        root.distinct.add(item)
            elif type(item) is list and item:
                _walk(item, root)
    elif isinstance(payload, dict):
        for record in payload.values() if is_dod else (payload,):
            _walk(record, root)
    else:
        _walk(payload, root)

    matched, accepted = set(explicit_hits), set[tuple[str, ...]]()
    unresolved: dict[tuple[str, ...], _ColumnNode] = {}
    stack = [root]
    while stack:
        current = stack.pop()
        stack.extend(current.children.values())
        if current.is_explicit:
            if current.hits:
                accepted.add(current.path)
        elif current.distinct:
            if (
                len(current.distinct) >= min_distinct_matches
                and current.total > 0
                and (current.hits / current.total) >= min_hit_rate
            ):
                matched.update(current.distinct)
                accepted.add(current.path)
            elif not current.has_invalid and current.has_ge_100m:
                unresolved[current.path] = current
    if unresolved:
        background_prob = max(len(valid_text_hashes), _MIN_BACKGROUND_SIZE) / _U32_SPACE
        unresolved_vals = _collect_unresolved_values(payload, set(unresolved))
        for col_path, node in unresolved.items():
            if _is_u32_hash_column(
                unresolved_vals[col_path],
                len(node.distinct),
                node.total,
                is_single_row,
                background_prob,
            ):
                matched.update(node.distinct)
                accepted.add(col_path)
    return {str(val) for val in matched}, accepted, hit_watch


def scan_excel_object_refs_detailed(
    payload: object,
    valid_text_hashes: set[int],
    *,
    min_distinct_matches: int = 3,
    min_hit_rate: float = 0.5,
) -> tuple[set[str], set[tuple[str, ...]]]:
    matched, accepted, _ = _scan_excel_object_refs_impl(
        payload,
        valid_text_hashes,
        min_distinct_matches=min_distinct_matches,
        min_hit_rate=min_hit_rate,
    )
    return matched, accepted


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


def _count_top_level_records(payload: object, *, is_dict_of_dicts: bool) -> int:
    if isinstance(payload, list):
        return len(payload)
    if isinstance(payload, dict):
        return len(payload) if is_dict_of_dicts else 1
    return 0


def collect_excel_first_seen_codes(
    snapshots: Sequence[tuple[int, FileReader]],
) -> dict[str, int]:
    first_seen: dict[str, int] = {}
    for version_code, reader in snapshots:
        for path in reader.list_files("ExcelBinOutput"):
            if (filename := eligible_excel_name(path)) is not None:
                first_seen.setdefault(filename, version_code)
    return first_seen


def _read_excel_batch(
    reader: FileReader, items: Sequence[tuple[str, str]]
) -> list[tuple[str, str, bytes]]:
    if not items:
        return []
    if isinstance(reader, SnapshotReader):
        raws = read_bytes_batch(reader, [path for path, _ in items])
        return [(path, name, raw) for (path, name), raw in zip(items, raws, strict=True)]
    out: list[tuple[str, str, bytes]] = []
    for path, name in items:
        try:
            out.append((path, name, reader.read_bytes(path)))
        except FileNotFoundError, KeyError:
            continue
    return out


def list_eligible_excel_files(reader: FileReader) -> list[tuple[str, str]]:
    return [
        (path, filename)
        for path in sorted(reader.list_files("ExcelBinOutput"))
        if (filename := eligible_excel_name(path)) is not None
    ]


def list_eligible_excel_files_with_sizes(reader: FileReader) -> list[tuple[str, str, int]]:
    eligible = list_eligible_excel_files(reader)
    if not eligible:
        return []
    if isinstance(reader, GitSnapshotReader):
        sizes = reader.blob_sizes("ExcelBinOutput")
        return [(path, filename, sizes.get(path, 1)) for path, filename in eligible]
    return [(path, filename, 1) for path, filename in eligible]


def _build_snapshot_file_data(
    filename: str,
    raw: bytes,
    payload: object,
    matched: set[str],
    hash_paths: set[tuple[str, ...]],
    hashes: set[int],
    blob_oid: str,
    *,
    canonical: bytes | None = None,
    content_zstd: bytes | None = None,
    raw_sha256: str | None = None,
    is_dod: bool | None = None,
    record_count: int | None = None,
) -> tuple[ExcelSnapshotFileData, bytes, bytes, str, bool, int]:
    resolved_canonical = (
        canonical if canonical is not None else excel_localize.format_canonical_excel_json(payload)
    )
    resolved_is_dod = is_dod if is_dod is not None else _is_dict_of_dicts(payload)
    line_hashes, line_count = excel_localize.collect_line_hashes_from_canonical_bytes(
        resolved_canonical,
        accepted_paths=hash_paths,
        valid_hashes=hashes,
        payload=payload,
        is_dict_of_dicts=resolved_is_dod,
        explicit_paths_included=True,
    )
    ref_positions = excel_localize.summarize_line_hashes(line_hashes)
    for text_key in matched:
        ref_positions.setdefault(text_key, (1, 1))
    resolved_sha = (
        raw_sha256
        if raw_sha256 is not None
        else ("" if blob_oid else excel_localize.sha256_hex(raw))
    )
    resolved_zstd = (
        content_zstd
        if content_zstd is not None
        else excel_localize.compress_excel_bytes(resolved_canonical)
    )
    resolved_rc = (
        record_count
        if record_count is not None
        else _count_top_level_records(payload, is_dict_of_dicts=resolved_is_dod)
    )
    return (
        ExcelSnapshotFileData(
            filename=filename,
            ref_positions=ref_positions,
            line_count=line_count,
            byte_size=len(resolved_canonical),
            raw_sha256=resolved_sha,
            content_zstd=resolved_zstd,
            line_hashes_zstd=excel_localize.encode_line_hashes(line_hashes),
            hash_paths=sorted(hash_paths),
            record_count=resolved_rc,
            blob_oid=blob_oid,
            raw_byte_size=len(raw),
        ),
        resolved_canonical,
        resolved_zstd,
        resolved_sha,
        resolved_is_dod,
        resolved_rc,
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
    git_reader = reader if isinstance(reader, GitSnapshotReader) else None
    out: dict[str, ExcelSnapshotFileData] = {}
    for start in range(0, len(eligible), _BATCH_SIZE):
        for path, filename, raw in _read_excel_batch(reader, eligible[start : start + _BATCH_SIZE]):
            if (payload := core_types.decode_json_bytes(raw, context=path)) is None:
                continue
            matched, hash_paths = scan_excel_object_refs_detailed(
                payload,
                hashes,
                min_distinct_matches=min_distinct_matches,
                min_hit_rate=min_hit_rate,
            )
            if not matched:
                continue
            blob_oid = (git_reader.blob_oid(path) or "") if git_reader is not None else ""
            out[filename] = _build_snapshot_file_data(
                filename, raw, payload, matched, hash_paths, hashes, blob_oid
            )[0]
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
    rel_only = [(path, name) for mode, path, name in items if mode == 0]
    beta_only = [(path, name) for mode, path, name in items if mode == 1]
    shared = [(path, name) for mode, path, name in items if mode == 2]
    rel_out = (
        extract_excel_snapshot_data(
            rel_reader,
            (),
            valid_text_hashes=rel_valid_hashes,
            eligible_subset=rel_only,
            min_distinct_matches=min_distinct_matches,
            min_hit_rate=min_hit_rate,
        )
        if rel_only and rel_valid_hashes
        else {}
    )
    beta_out = (
        extract_excel_snapshot_data(
            beta_reader,
            (),
            valid_text_hashes=beta_valid_hashes,
            eligible_subset=beta_only,
            min_distinct_matches=min_distinct_matches,
            min_hit_rate=min_hit_rate,
        )
        if beta_only and beta_reader is not None and beta_valid_hashes
        else {}
    )
    if shared and beta_reader is not None and rel_valid_hashes and beta_valid_hashes:
        git_reader = rel_reader if isinstance(rel_reader, GitSnapshotReader) else None
        same_bg = max(len(rel_valid_hashes), _MIN_BACKGROUND_SIZE) == max(
            len(beta_valid_hashes), _MIN_BACKGROUND_SIZE
        )
        vh_delta = (rel_valid_hashes ^ beta_valid_hashes) if same_bg else None
        for start in range(0, len(shared), _BATCH_SIZE):
            for path, filename, raw in _read_excel_batch(
                rel_reader, shared[start : start + _BATCH_SIZE]
            ):
                if (payload := core_types.decode_json_bytes(raw, context=path)) is None:
                    continue
                rel_matched, rel_paths, hit_delta = _scan_excel_object_refs_impl(
                    payload,
                    rel_valid_hashes,
                    min_distinct_matches=min_distinct_matches,
                    min_hit_rate=min_hit_rate,
                    watch_hashes=vh_delta,
                )
                blob_oid = (git_reader.blob_oid(path) or "") if git_reader is not None else ""
                if same_bg and not hit_delta:
                    if rel_matched:
                        entry = _build_snapshot_file_data(
                            filename,
                            raw,
                            payload,
                            rel_matched,
                            rel_paths,
                            rel_valid_hashes,
                            blob_oid,
                        )[0]
                        rel_out[filename] = entry
                        beta_out[filename] = entry
                    continue
                canonical: bytes | None = None
                content_zstd: bytes | None = None
                raw_sha256: str | None = None
                is_dod: bool | None = None
                record_count: int | None = None
                if rel_matched:
                    (
                        rel_entry,
                        canonical,
                        content_zstd,
                        raw_sha256,
                        is_dod,
                        record_count,
                    ) = _build_snapshot_file_data(
                        filename, raw, payload, rel_matched, rel_paths, rel_valid_hashes, blob_oid
                    )
                    rel_out[filename] = rel_entry
                beta_matched, beta_paths = scan_excel_object_refs_detailed(
                    payload,
                    beta_valid_hashes,
                    min_distinct_matches=min_distinct_matches,
                    min_hit_rate=min_hit_rate,
                )
                if beta_matched:
                    beta_out[filename] = _build_snapshot_file_data(
                        filename,
                        raw,
                        payload,
                        beta_matched,
                        beta_paths,
                        beta_valid_hashes,
                        blob_oid,
                        canonical=canonical,
                        content_zstd=content_zstd,
                        raw_sha256=raw_sha256,
                        is_dod=is_dod,
                        record_count=record_count,
                    )[0]
    return rel_out, beta_out


def merge_excel_snapshot_data(
    rel_data: Mapping[str, ExcelSnapshotFileData],
    beta_data: Mapping[str, ExcelSnapshotFileData] | None,
    *,
    first_seen_codes: Mapping[str, int] | None = None,
    default_rel_code: int = 0,
    default_beta_code: int = 0,
) -> tuple[
    list[bundle_models.ExcelFileRow],
    list[bundle_models.ExcelRefRow],
    list[bundle_models.ExcelFileContentRow],
]:
    beta_map: Mapping[str, ExcelSnapshotFileData] = beta_data or dict[str, ExcelSnapshotFileData]()
    file_rows: list[bundle_models.ExcelFileRow] = []
    ref_rows: list[bundle_models.ExcelRefRow] = []
    content_rows: list[bundle_models.ExcelFileContentRow] = []
    for file_id, filename in enumerate(sorted(rel_data.keys() | beta_map.keys()), start=1):
        rel_entry, beta_entry = rel_data.get(filename), beta_map.get(filename)
        rel_positions = rel_entry.ref_positions if rel_entry else {}
        beta_positions = beta_entry.ref_positions if beta_entry else {}
        fallback_code = default_rel_code if rel_entry is not None else default_beta_code
        first_seen_code = (
            first_seen_codes.get(filename, fallback_code)
            if first_seen_codes is not None
            else fallback_code
        )
        file_rows.append(
            bundle_models.ExcelFileRow(
                file_id=file_id,
                filename=filename,
                in_rel=rel_entry is not None,
                in_beta=beta_entry is not None,
                line_count_rel=rel_entry.line_count if rel_entry else 0,
                line_count_beta=beta_entry.line_count if beta_entry else 0,
                hash_count_rel=len(rel_positions),
                hash_count_beta=len(beta_positions),
                first_seen_code=first_seen_code,
                record_count_rel=rel_entry.record_count if rel_entry else 0,
                record_count_beta=beta_entry.record_count if beta_entry else 0,
                byte_size_rel=rel_entry.byte_size if rel_entry else 0,
                byte_size_beta=beta_entry.byte_size if beta_entry else 0,
            )
        )
        for channel, entry in zip(core_types.CHANNELS, (rel_entry, beta_entry), strict=True):
            if entry is not None:
                content_rows.append(
                    bundle_models.ExcelFileContentRow(
                        filename=filename,
                        channel=channel,
                        line_count=entry.line_count,
                        byte_size=entry.byte_size,
                        content_zstd=entry.content_zstd,
                        line_hashes_zstd=entry.line_hashes_zstd,
                    )
                )
        ref_cls = bundle_models.ExcelRefRow
        append_ref = ref_rows.append
        if not beta_positions:
            for text_key in sorted(rel_positions):
                rel_pos = rel_positions[text_key]
                append_ref(
                    ref_cls(
                        text_key=text_key,
                        filename=filename,
                        in_rel=True,
                        in_beta=False,
                        first_line_rel=rel_pos[0],
                        match_count_rel=rel_pos[1],
                        first_line_beta=0,
                        match_count_beta=0,
                    )
                )
        elif not rel_positions:
            for text_key in sorted(beta_positions):
                beta_pos = beta_positions[text_key]
                append_ref(
                    ref_cls(
                        text_key=text_key,
                        filename=filename,
                        in_rel=False,
                        in_beta=True,
                        first_line_rel=0,
                        match_count_rel=0,
                        first_line_beta=beta_pos[0],
                        match_count_beta=beta_pos[1],
                    )
                )
        elif rel_positions.keys() == beta_positions.keys():
            for text_key in sorted(rel_positions):
                rel_pos = rel_positions[text_key]
                beta_pos = beta_positions[text_key]
                append_ref(
                    ref_cls(
                        text_key=text_key,
                        filename=filename,
                        in_rel=True,
                        in_beta=True,
                        first_line_rel=rel_pos[0],
                        match_count_rel=rel_pos[1],
                        first_line_beta=beta_pos[0],
                        match_count_beta=beta_pos[1],
                    )
                )
        else:
            rel_get, beta_get = rel_positions.get, beta_positions.get
            for text_key in sorted(rel_positions.keys() | beta_positions.keys()):
                rel_pos, beta_pos = rel_get(text_key), beta_get(text_key)
                append_ref(
                    ref_cls(
                        text_key=text_key,
                        filename=filename,
                        in_rel=rel_pos is not None,
                        in_beta=beta_pos is not None,
                        first_line_rel=rel_pos[0] if rel_pos else 0,
                        match_count_rel=rel_pos[1] if rel_pos else 0,
                        first_line_beta=beta_pos[0] if beta_pos else 0,
                        match_count_beta=beta_pos[1] if beta_pos else 0,
                    )
                )
    return file_rows, ref_rows, content_rows


def _scalar_anchor(value: object) -> str | None:
    return (
        str(value) if type(value) is int else (value if isinstance(value, str) and value else None)
    )


def _composite_anchor(columns: tuple[str, ...], row: dict[str, object]) -> tuple[str, ...] | None:
    parts: list[str] = []
    for col in columns:
        if (anchor := _scalar_anchor(row.get(col))) is None:
            return None
        parts.append(anchor)
    return tuple(parts)


def _anchor_priority(field_name: str, hash_keys: set[str]) -> tuple[int, int, str]:
    is_hash = int(field_name in hash_keys or excel_localize.is_explicit_hash_field(field_name))
    lower_name = field_name.lower()
    tier = (
        0
        if lower_name == "id"
        else 1
        if lower_name.endswith(("id", "_id"))
        else 3
        if lower_name.endswith("hash")
        else 2
    )
    return (is_hash, tier, field_name)


def _unique_key_map[K](
    rows: Sequence[dict[str, object]], extractor: Callable[[dict[str, object]], K | None]
) -> dict[K, int] | None:
    total = len(rows)
    needed, key_to_idx, missing = 0.95 * total, dict[K, int](), 0
    for idx, row in enumerate(rows):
        if (key := extractor(row)) is None:
            missing += 1
            if (total - missing) < needed:
                return None
            continue
        if key in key_to_idx:
            return None
        key_to_idx[key] = idx
    return key_to_idx if len(key_to_idx) >= needed else None


def _unique_scalar_map(rows: Sequence[dict[str, object]], column: str) -> dict[str, int] | None:
    total = len(rows)
    needed, key_to_idx, missing_idx, missing_count = 0.95 * total, dict[str, int](), -1, 0
    all_positive_int, has_one, missing_is_absent = True, False, True
    for idx, row in enumerate(rows):
        if column not in row:
            missing_count += 1
            missing_idx = idx
            if missing_count > 1 and (total - missing_count) < needed:
                return None
            continue
        raw = row[column]
        if (key := _scalar_anchor(raw)) is None:
            missing_is_absent = False
            missing_count += 1
            missing_idx = idx
            if missing_count > 1 and (total - missing_count) < needed:
                return None
            continue
        if type(raw) is not int or raw <= 0:
            all_positive_int = False
        elif raw == 1:
            has_one = True
        if key in key_to_idx:
            return None
        key_to_idx[key] = idx
    if (
        missing_count == 1
        and missing_is_absent
        and all_positive_int
        and has_one
        and len(key_to_idx) >= 2
    ):
        key_to_idx["0"] = missing_idx
    return key_to_idx if len(key_to_idx) >= needed else None


def _rank_composite_candidates(
    rows: Sequence[dict[str, object]], keys: Sequence[str], hash_keys: set[str]
) -> list[str]:
    min_coverage = 0.95 * len(rows)
    candidates: list[tuple[int, str]] = []
    for key in keys:
        scalar_vals = [
            anchor for row in rows if (anchor := _scalar_anchor(row.get(key))) is not None
        ]
        if len(scalar_vals) >= min_coverage and len(unique_vals := set(scalar_vals)) > 1:
            candidates.append((len(unique_vals), key))
    if len(candidates) < 2:
        return []
    candidates.sort(key=lambda item: (-item[0], _anchor_priority(item[1], hash_keys)))
    return [key for _, key in candidates[:10]]


@dataclass(frozen=True, slots=True)
class _RowAlignment:
    id_field: str | None
    aligned: bool
    pairs: list[tuple[int, int]]
    old_ids: dict[int, str]
    new_ids: dict[int, str]


def _align_key_maps[K](
    id_field: str | None,
    old_map: Mapping[K, int],
    new_map: Mapping[K, int],
    formatter: Callable[[K], str],
) -> _RowAlignment:
    return _RowAlignment(
        id_field,
        True,
        [(old_map[key], new_map[key]) for key in old_map if key in new_map],
        {idx: formatter(key) for key, idx in old_map.items()},
        {idx: formatter(key) for key, idx in new_map.items()},
    )


def _extract_table_rows(
    payload: object,
) -> tuple[list[dict[str, object]], list[int], list[str] | None, bool]:
    if isinstance(payload, list):
        indexed = [(idx, item) for idx, item in enumerate(payload) if isinstance(item, dict)]
        return [item for _, item in indexed], [idx for idx, _ in indexed], None, False
    if isinstance(payload, dict):
        if _is_dict_of_dicts(payload):
            rows = [
                cast("dict[str, object]", val) for val in payload.values() if isinstance(val, dict)
            ]
            return rows, list(range(len(rows))), [str(key) for key in payload], True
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
    hash_roots = {path[0] for path in hash_paths if path}
    non_unique_keys: list[str] = []
    for key in sorted(
        {key for row in rows for key in row}, key=lambda name: _anchor_priority(name, hash_roots)
    ):
        if key in hash_roots or excel_localize.is_explicit_hash_field(key):
            continue
        if (unique_map := _unique_scalar_map(rows, key)) is not None:
            return key, {idx: val for val, idx in unique_map.items()}
        non_unique_keys.append(key)
    if len(rows) >= 2 and (
        candidate_cols := _rank_composite_candidates(rows, non_unique_keys, hash_roots)
    ):
        for arity, pool in ((2, candidate_cols), (3, candidate_cols[:6])):
            for cols in itertools.combinations(pool, arity):
                if (
                    comp_map := _unique_key_map(rows, partial(_composite_anchor, cols))
                ) is not None:
                    return ", ".join(cols), {idx: ", ".join(val) for val, idx in comp_map.items()}
    return None, {}


def _align_rows(
    old_rows: Sequence[dict[str, object]],
    new_rows: Sequence[dict[str, object]],
    old_hash_keys: set[str],
    new_hash_keys: set[str],
) -> _RowAlignment:
    old_count, new_count = len(old_rows), len(new_rows)
    if old_count == 0 or new_count == 0:
        return _RowAlignment(None, True, [], {}, {})
    all_hash_keys = old_hash_keys | new_hash_keys
    old_key_set = {key for row in old_rows for key in row}
    new_key_set = {key for row in new_rows for key in row}
    shared_keys = sorted(
        old_key_set & new_key_set, key=lambda key: _anchor_priority(key, all_hash_keys)
    )
    best_score: tuple[float, int, int, str] | None = None
    best_single: tuple[str, dict[str, int], dict[str, int]] | None = None
    non_unique_keys: list[str] = []
    for key in shared_keys:
        if key in all_hash_keys or excel_localize.is_explicit_hash_field(key):
            continue
        if (old_vals := _unique_scalar_map(old_rows, key)) is None:
            non_unique_keys.append(key)
            continue
        if (new_vals := _unique_scalar_map(new_rows, key)) is None:
            non_unique_keys.append(key)
            continue
        if not (common := old_vals.keys() & new_vals.keys()):
            continue
        overlap = len(common) / min(len(old_vals), len(new_vals))
        if overlap < 0.25 and len(common) < 2:
            continue
        priority = _anchor_priority(key, all_hash_keys)
        score = (overlap, len(common), -priority[1], key)
        if best_score is None or score > best_score:
            best_score, best_single = score, (key, old_vals, new_vals)
            if overlap >= 0.99 and priority[1] == 0:
                break
    if best_single is not None:
        return _align_key_maps(best_single[0], best_single[1], best_single[2], str)

    if candidate_cols := _rank_composite_candidates(old_rows, non_unique_keys, all_hash_keys):
        best_comp_score: tuple[float, int] | None = None
        best_comp: (
            tuple[tuple[str, ...], dict[tuple[str, ...], int], dict[tuple[str, ...], int]] | None
        ) = None
        for arity, pool in ((2, candidate_cols), (3, candidate_cols[:6])):
            if best_comp is not None:
                break
            for cols in itertools.combinations(pool, arity):
                extractor = partial(_composite_anchor, cols)
                if (
                    (old_comp := _unique_key_map(old_rows, extractor)) is None
                    or (new_comp := _unique_key_map(new_rows, extractor)) is None
                    or not (common_comp := old_comp.keys() & new_comp.keys())
                ):
                    continue
                overlap = len(common_comp) / min(len(old_comp), len(new_comp))
                if overlap >= 0.3 and (
                    best_comp_score is None or (overlap, len(common_comp)) > best_comp_score
                ):
                    best_comp_score, best_comp = (
                        (overlap, len(common_comp)),
                        (
                            cols,
                            old_comp,
                            new_comp,
                        ),
                    )
                    if overlap >= 0.99:
                        break
        if best_comp is not None:
            return _align_key_maps(", ".join(best_comp[0]), best_comp[1], best_comp[2], ", ".join)

    only_old, only_new = sorted(old_key_set - new_key_set), sorted(new_key_set - old_key_set)
    if only_old and only_new and min(old_count, new_count) >= 2:
        unique_old = {
            key: mapping
            for key in only_old
            if key not in old_hash_keys
            and not excel_localize.is_explicit_hash_field(key)
            and (mapping := _unique_scalar_map(old_rows, key))
        }
        unique_new = {
            key: mapping
            for key in only_new
            if key not in new_hash_keys
            and not excel_localize.is_explicit_hash_field(key)
            and (mapping := _unique_scalar_map(new_rows, key))
        }
        rename_candidates = [
            (
                overlap,
                len(common_vals),
                int(sum(len(item) for item in common_vals) / len(common_vals) * 10),
                old_key,
                new_key,
            )
            for old_key, old_val_map in unique_old.items()
            for new_key, new_val_map in unique_new.items()
            if len(common_vals := old_val_map.keys() & new_val_map.keys()) >= 2
            and (overlap := len(common_vals) / min(len(old_val_map), len(new_val_map))) >= 0.5
        ]
        if rename_candidates:
            rename_candidates.sort(reverse=True)
            top_overlap, top_count, _, best_old_key, best_new_key = rename_candidates[0]

            def _row_pairs(old_k: str, new_k: str) -> list[tuple[int, int]]:
                return [
                    (unique_old[old_k][val], unique_new[new_k][val])
                    for val in unique_old[old_k]
                    if val in unique_new[new_k]
                ]

            best_pairs = _row_pairs(best_old_key, best_new_key)
            if not any(
                cand_old == best_old_key
                and cand_ov == top_overlap
                and cand_cnt == top_count
                and _row_pairs(cand_old, cand_new) != best_pairs
                for cand_ov, cand_cnt, _, cand_old, cand_new in rename_candidates[1:]
            ):
                return _align_key_maps(
                    best_new_key, unique_old[best_old_key], unique_new[best_new_key], str
                )

    if old_count == 1 and new_count == 1:
        old_row, new_row = old_rows[0], new_rows[0]
        for key in shared_keys:
            if (
                key not in all_hash_keys
                and not excel_localize.is_explicit_hash_field(key)
                and (val_str := _scalar_anchor(old_row.get(key)))
                and val_str == _scalar_anchor(new_row.get(key))
            ):
                return _RowAlignment(key, True, [(0, 0)], {0: val_str}, {0: val_str})
        return _RowAlignment(None, True, [(0, 0)], {}, {})
    return _RowAlignment(None, False, [], {}, {})


def _extract_row_slots(
    row: dict[str, object], path: tuple[str, ...], base: str
) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if len(path) == 1:
        val = row.get(path[0])
        if type(val) is int and val != 0:
            out.append((base, str(val)))
        elif isinstance(val, list):
            out.extend(
                (f"{base}[{idx}]", str(elem))
                for idx, elem in enumerate(val)
                if type(elem) is int and elem != 0
            )
        return out

    def _walk(obj: object, depth: int, prefix: str) -> None:
        if depth == len(path):
            if type(obj) is int and obj != 0:
                out.append((prefix, str(obj)))
            elif isinstance(obj, list):
                for idx, elem in enumerate(obj):
                    if type(elem) is int and elem != 0:
                        out.append((f"{prefix}[{idx}]", str(elem)))
                    elif isinstance(elem, list):
                        _walk(elem, depth, f"{prefix}[{idx}]")
            return
        segment = path[depth]
        if isinstance(obj, dict) and segment in obj:
            _walk(obj[segment], depth + 1, f"{prefix}.{segment}" if prefix else segment)
        elif isinstance(obj, list):
            for idx, elem in enumerate(obj):
                if isinstance(elem, dict) and segment in elem:
                    _walk(elem[segment], depth + 1, f"{prefix}[{idx}].{segment}")

    _walk(row, 0, "")
    return out


def _order_hash_paths(
    paths: Iterable[tuple[str, ...]], rows: Sequence[dict[str, object]]
) -> list[tuple[str, ...]]:
    path_list = list(paths)
    needed_roots = {path[0] for path in path_list if path}
    first_seen: dict[str, int] = {}
    if needed_roots:
        needed_count = len(needed_roots)
        for row in rows:
            for key in row:
                if key in needed_roots and key not in first_seen:
                    first_seen[key] = len(first_seen)
                    if len(first_seen) == needed_count:
                        break
            else:
                continue
            break
    fallback_rank = len(first_seen) + 1
    return sorted(
        path_list,
        key=lambda path: (first_seen.get(path[0], fallback_rank) if path else fallback_rank, path),
    )


def _align_hash_paths(
    old_paths: set[tuple[str, ...]],
    new_paths: set[tuple[str, ...]],
    old_rows: Sequence[dict[str, object]],
    new_rows: Sequence[dict[str, object]],
    pairs: Sequence[tuple[int, int]],
    old_textmaps: Mapping[core_types.Locale, Mapping[str, str]],
    new_textmaps: Mapping[core_types.Locale, Mapping[str, str]],
) -> list[_ColumnPair]:
    shared = old_paths & new_paths
    only_old, only_new = sorted(old_paths - new_paths), sorted(new_paths - old_paths)
    old_to_new: dict[tuple[str, ...], tuple[str, ...]] = {path: path for path in shared}
    matched_new: set[tuple[str, ...]] = set(shared)
    if only_old and only_new and pairs:
        old_vectors = {
            path: [
                tuple(text_hash for _, text_hash in _extract_row_slots(old_rows[old_idx], path, ""))
                for old_idx, _ in pairs
            ]
            for path in only_old
        }
        new_vectors = {
            path: [
                tuple(text_hash for _, text_hash in _extract_row_slots(new_rows[new_idx], path, ""))
                for _, new_idx in pairs
            ]
            for path in only_new
        }
        scored: list[tuple[float, int, tuple[str, ...], tuple[str, ...]]] = []
        for path_old in only_old:
            for path_new in only_new:
                both_nonempty = equal_count = 0
                for vec_old, vec_new in zip(
                    old_vectors[path_old], new_vectors[path_new], strict=True
                ):
                    if not (vec_old or vec_new):
                        continue
                    both_nonempty += 1
                    if vec_old == vec_new or any(
                        (old_texts := tuple(old_textmaps[loc].get(key, "") for key in vec_old))
                        == tuple(new_textmaps[loc].get(key, "") for key in vec_new)
                        and any(old_texts)
                        for loc in core_types.LOCALES
                    ):
                        equal_count += 1
                if both_nonempty > 0 and equal_count / both_nonempty >= 0.5:
                    scored.append((equal_count / both_nonempty, equal_count, path_old, path_new))
        used_old: set[tuple[str, ...]] = set()
        for _, _, path_old, path_new in sorted(
            scored, key=lambda item: (-item[0], -item[1], item[2], item[3])
        ):
            if path_old not in used_old and path_new not in matched_new:
                old_to_new[path_old] = path_new
                used_old.add(path_old)
                matched_new.add(path_new)
        rem_old = [path for path in only_old if path not in used_old]
        rem_new = [path for path in only_new if path not in matched_new]
        if len(old_rows) == 1 and len(new_rows) == 1 and len(rem_old) == 1 and len(rem_new) == 1:
            old_to_new[rem_old[0]] = rem_new[0]
    new_to_old = {path_new: path_old for path_old, path_new in old_to_new.items()}
    column_pairs: list[_ColumnPair] = [
        (
            path_old
            if (path_old := new_to_old.get(path_new)) is not None
            else (
                path_new if any(_extract_row_slots(row, path_new, "") for row in old_rows) else None
            ),
            path_new,
            ".".join(path_new),
        )
        for path_new in _order_hash_paths(new_paths, new_rows)
    ]
    column_pairs.extend(
        (
            path_old,
            path_old if any(_extract_row_slots(row, path_old, "") for row in new_rows) else None,
            ".".join(path_old),
        )
        for path_old in _order_hash_paths(
            [path for path in old_paths if path not in old_to_new], old_rows
        )
    )
    return column_pairs


class _NewLineLocator:
    __slots__ = (
        "_byte_spans",
        "_is_dict_of_dicts",
        "_last_byte",
        "_last_line",
        "_new_bytes",
        "_target_paths",
    )

    def __init__(
        self, new_bytes: bytes, is_dict_of_dicts: bool, target_paths: set[tuple[str, ...]]
    ) -> None:
        self._new_bytes = new_bytes
        self._is_dict_of_dicts = is_dict_of_dicts
        self._target_paths = target_paths
        self._byte_spans: list[tuple[int, int]] | None = None
        self._last_byte = 0
        self._last_line = 1

    def locate(self, idx: int) -> tuple[int | None, dict[str, int]]:
        if self._byte_spans is None:
            self._byte_spans = excel_localize.find_top_level_record_byte_spans(
                self._new_bytes, is_dict_of_dicts=self._is_dict_of_dicts
            )
        if idx < 0 or idx >= len(self._byte_spans):
            return None, {}
        start_byte, end_byte = self._byte_spans[idx]
        if start_byte >= self._last_byte:
            start_line = self._last_line + self._new_bytes.count(b"\n", self._last_byte, start_byte)
        else:
            start_line = self._new_bytes.count(b"\n", 0, start_byte) + 1
        self._last_byte = start_byte
        self._last_line = start_line
        record_lines = self._new_bytes[start_byte:end_byte].decode("utf-8").splitlines()
        return start_line, excel_localize.index_record_field_lines(
            record_lines,
            start_line=start_line,
            target_paths=self._target_paths,
        )


def _localized_row_entries(
    row: dict[str, object],
    path_bases: Sequence[tuple[tuple[str, ...], str]],
    textmap: Mapping[str, str],
) -> list[tuple[str, str, str, str]]:
    return [
        (base, slot, text_hash, text)
        for path, base in path_bases
        for slot, text_hash in _extract_row_slots(row, path, base)
        if (text := textmap.get(text_hash, ""))
    ]


@dataclass(frozen=True, slots=True)
class _DiffPlan:
    change_kind: core_types.ChangeKind
    old_rows: list[dict[str, object]]
    new_rows: list[dict[str, object]]
    new_orig_indices: list[int]
    alignment: _RowAlignment
    col_pairs: list[_ColumnPair]
    locator: _NewLineLocator
    locale_filters: list[tuple[core_types.Locale, set[str] | None]]


def _row_has_int_hit(
    row: dict[str, object], cols: Sequence[tuple[str, str]], target_ints: set[int]
) -> bool:
    for _, new_key in cols:
        new_val = row.get(new_key)
        if type(new_val) is int:
            if new_val != 0 and new_val in target_ints:
                return True
        elif isinstance(new_val, list) and any(
            type(elem) is int and elem != 0 and elem in target_ints for elem in new_val
        ):
            return True
    return False


def _row_may_change(
    old_row: dict[str, object],
    new_row: dict[str, object],
    cols: Sequence[tuple[str, str]],
    changed_ints: set[int],
) -> bool:
    for old_key, new_key in cols:
        old_val, new_val = old_row.get(old_key), new_row.get(new_key)
        if type(old_val) is not type(new_val) or old_val != new_val:
            return True
        if type(old_val) is int:
            if old_val != 0 and old_val in changed_ints:
                return True
        elif isinstance(old_val, list):
            assert isinstance(new_val, list)
            if any(
                type(elem_old) is not type(elem_new)
                or (type(elem_old) is int and elem_old != 0 and elem_old in changed_ints)
                for elem_old, elem_new in zip(old_val, new_val, strict=True)
            ):
                return True
    return False


def _build_locale_diff_row(
    channel: core_types.Channel,
    locale: core_types.Locale,
    filename: str,
    plan: _DiffPlan,
    old_textmap: Mapping[str, str],
    new_textmap: Mapping[str, str],
    changed_key_filter: set[str] | None = None,
    changed_ints: set[int] | None = None,
) -> bundle_models.ExcelDiffRow | None:
    old_rows, new_rows, new_orig_indices = plan.old_rows, plan.new_rows, plan.new_orig_indices
    alignment, col_pairs, locator = plan.alignment, plan.col_pairs, plan.locator
    old_path_bases = [(old_path, base) for old_path, _, base in col_pairs if old_path is not None]
    new_path_bases = [(new_path, base) for _, new_path, base in col_pairs if new_path is not None]
    field_counts: dict[str, list[int]] = {}
    modified_records: list[excel_localize.ExcelDiffRecord] = []
    added_records: list[excel_localize.ExcelDiffRecord] = []
    removed_records: list[excel_localize.ExcelDiffRecord] = []
    diff_cache: dict[tuple[str, str], list[DiffBlock]] = {}
    old_get, new_get = old_textmap.get, new_textmap.get

    def _side_record(
        side: Literal["added", "removed"],
        entries: Sequence[tuple[str, str, str, str]],
        record_id: str | None,
        orig_idx: int | None,
    ) -> excel_localize.ExcelDiffRecord:
        is_added = side == "added"
        record_line, field_lines = (
            locator.locate(orig_idx) if (is_added and orig_idx is not None) else (None, {})
        )
        for base in {base for base, _, _, _ in entries}:
            field_counts.setdefault(base, [0, 0, 0])[0 if is_added else 2] += 1
        fields: list[excel_localize.ExcelDiffField] = (
            [
                excel_localize.AddedExcelField(
                    field=slot, text_key=text_hash, text=text, new_line=field_lines.get(slot)
                )
                for _, slot, text_hash, text in entries
            ]
            if is_added
            else [
                excel_localize.RemovedExcelField(field=slot, text_key=text_hash, text=text)
                for _, slot, text_hash, text in entries
            ]
        )
        return excel_localize.ExcelDiffRecord(
            change_kind=side, record_id=record_id, new_line=record_line, fields=fields
        )

    if alignment.aligned:
        matched_old: set[int] = set()
        matched_new: set[int] = set()
        simple_cols = (
            [
                (old_path[0], new_path[0])
                for old_path, new_path, _ in col_pairs
                if old_path and new_path
            ]
            if all(
                old_path and new_path and len(old_path) == 1 and len(new_path) == 1
                for old_path, new_path, _ in col_pairs
            )
            else None
        )
        filter_ints = (
            build_valid_hash_ints(changed_key_filter)
            if (changed_key_filter and simple_cols)
            else None
        )
        for old_idx, new_idx in sorted(alignment.pairs, key=lambda pair: pair[1]):
            matched_old.add(old_idx)
            matched_new.add(new_idx)
            old_row, new_row = old_rows[old_idx], new_rows[new_idx]
            if changed_key_filter is not None:
                if simple_cols is not None and filter_ints is not None:
                    if not _row_has_int_hit(new_row, simple_cols, filter_ints):
                        continue
                elif not any(
                    text_hash in changed_key_filter
                    for new_path, base in new_path_bases
                    for _, text_hash in _extract_row_slots(new_row, new_path, base)
                ):
                    continue
            elif (
                simple_cols is not None
                and changed_ints is not None
                and not _row_may_change(old_row, new_row, simple_cols, changed_ints)
            ):
                continue
            entries: list[tuple[str, excel_localize.ExcelDiffField]] = []
            touched: set[tuple[str, int]] = set()
            for old_path, new_path, base in col_pairs:
                slot_pairs: Sequence[tuple[str, str | None, str | None]] | None = None
                if (not old_path or len(old_path) == 1) and (not new_path or len(new_path) == 1):
                    old_val = old_row.get(old_path[0]) if old_path else None
                    new_val = new_row.get(new_path[0]) if new_path else None
                    if not isinstance(old_val, list) and not isinstance(new_val, list):
                        old_hash = str(old_val) if type(old_val) is int and old_val != 0 else None
                        new_hash = str(new_val) if type(new_val) is int and new_val != 0 else None
                        slot_pairs = ((base, old_hash, new_hash),) if old_hash or new_hash else ()
                if slot_pairs is None:
                    old_slots = (
                        dict(_extract_row_slots(old_row, old_path, base)) if old_path else {}
                    )
                    new_slots = (
                        dict(_extract_row_slots(new_row, new_path, base)) if new_path else {}
                    )
                    slot_pairs = [
                        (slot, old_slots.get(slot), new_slots.get(slot))
                        for slot in dict.fromkeys((*new_slots, *old_slots))
                    ]
                for slot, old_hash, new_hash in slot_pairs:
                    old_text = old_get(old_hash, "") if old_hash else ""
                    new_text = new_get(new_hash, "") if new_hash else ""
                    if not old_text and not new_text:
                        continue
                    if old_text == new_text and new_hash is not None:
                        entries.append(
                            (
                                slot,
                                excel_localize.UnchangedExcelField(
                                    field=slot, text_key=new_hash, text=new_text
                                ),
                            )
                        )
                    elif not old_text and new_hash is not None:
                        touched.add((base, 0))
                        entries.append(
                            (
                                slot,
                                excel_localize.AddedExcelField(
                                    field=slot, text_key=new_hash, text=new_text
                                ),
                            )
                        )
                    elif not new_text and old_hash is not None:
                        touched.add((base, 2))
                        entries.append(
                            (
                                slot,
                                excel_localize.RemovedExcelField(
                                    field=slot, text_key=old_hash, text=old_text
                                ),
                            )
                        )
                    elif old_hash is not None and new_hash is not None:
                        touched.add((base, 1))
                        if (blocks := diff_cache.get((old_text, new_text))) is None:
                            blocks = diff_cache[(old_text, new_text)] = compute_diff_blocks(
                                old_text, new_text, locale=locale
                            )
                        mod_field = excel_localize.ModifiedExcelField(
                            field=slot, old_text_key=old_hash, new_text_key=new_hash, diff=blocks
                        )
                        entries.append((slot, mod_field))
            if not touched:
                continue
            record_line, field_lines = locator.locate(new_orig_indices[new_idx])
            for base, bucket_idx in touched:
                field_counts.setdefault(base, [0, 0, 0])[bucket_idx] += 1
            fields = [
                field
                if isinstance(field, excel_localize.RemovedExcelField)
                or (line_no := field_lines.get(slot)) is None
                else msgspec.structs.replace(field, new_line=line_no)
                for slot, field in entries
            ]
            record_id = alignment.new_ids.get(new_idx) or alignment.old_ids.get(old_idx)
            modified_records.append(
                excel_localize.ExcelDiffRecord(
                    change_kind="modified",
                    record_id=record_id,
                    new_line=record_line,
                    fields=fields,
                )
            )
        if changed_key_filter is None:
            added_records.extend(
                _side_record(
                    "added", row_entries, alignment.new_ids.get(new_idx), new_orig_indices[new_idx]
                )
                for new_idx, row in enumerate(new_rows)
                if new_idx not in matched_new
                and (row_entries := _localized_row_entries(row, new_path_bases, new_textmap))
            )
            removed_records.extend(
                _side_record("removed", row_entries, alignment.old_ids.get(old_idx), None)
                for old_idx, row in enumerate(old_rows)
                if old_idx not in matched_old
                and (row_entries := _localized_row_entries(row, old_path_bases, old_textmap))
            )
    else:
        old_sigs, new_sigs = (
            [
                (idx, tuple((slot, text) for _, slot, _, text in items), items)
                for idx, row in enumerate(rows)
                if (items := _localized_row_entries(row, path_bases, textmap))
            ]
            for rows, path_bases, textmap in (
                (old_rows, old_path_bases, old_textmap),
                (new_rows, new_path_bases, new_textmap),
            )
        )
        for side, primary_sigs, other_sigs, out_list in (
            ("added", new_sigs, old_sigs, added_records),
            ("removed", old_sigs, new_sigs, removed_records),
        ):
            side_literal: Literal["added", "removed"] = "added" if side == "added" else "removed"
            remaining = Counter(sig for _, sig, _ in other_sigs)
            for idx, sig, items in primary_sigs:
                if remaining[sig] > 0:
                    remaining[sig] -= 1
                else:
                    out_list.append(
                        _side_record(
                            side_literal,
                            items,
                            None,
                            new_orig_indices[idx] if side == "added" else None,
                        )
                    )

    if not (all_records := [*modified_records, *added_records, *removed_records]):
        return None
    summaries = [
        excel_localize.ExcelFieldDiffSummary(
            field=base, added=counts[0], modified=counts[1], removed=counts[2]
        )
        for base in dict.fromkeys((*(base for _, _, base in col_pairs), *sorted(field_counts)))
        if (counts := field_counts.get(base)) is not None and (counts[0] or counts[1] or counts[2])
    ]
    return bundle_models.ExcelDiffRow(
        channel=channel,
        locale=locale,
        filename=filename,
        change_kind=plan.change_kind,
        added_records=len(added_records),
        removed_records=len(removed_records),
        modified_records=len(modified_records),
        diff_zstd=excel_localize.encode_excel_diff_blob(
            excel_localize.ExcelDiffBlob(
                id_field=alignment.id_field, field_summaries=summaries, records=all_records
            )
        ),
    )


def compute_changed_textmap_keys(
    old_textmaps: Mapping[core_types.Locale, Mapping[str, str]],
    new_textmaps: Mapping[core_types.Locale, Mapping[str, str]],
) -> dict[core_types.Locale, set[str]]:
    changed_by_locale: dict[core_types.Locale, set[str]] = {}
    for locale in core_types.LOCALES:
        old_map, new_map = old_textmaps[locale], new_textmaps[locale]
        changed = {key for key, val in new_map.items() if old_map.get(key, "") != val}
        changed.update(key for key, val in old_map.items() if val and new_map.get(key, "") != val)
        changed_by_locale[locale] = changed
    return changed_by_locale


def _same_blob_oid(
    old_git: GitSnapshotReader | None,
    snap_map: Mapping[str, ExcelSnapshotFileData],
    filename: str,
) -> bool:
    return (
        old_git is not None
        and (new_snap := snap_map.get(filename)) is not None
        and bool(new_snap.blob_oid)
        and old_git.blob_oid(f"ExcelBinOutput/{filename}.json") == new_snap.blob_oid
    )


def plan_excel_channel_diff_filenames(
    *,
    old_reader: FileReader,
    new_snapshot_data: Mapping[str, ExcelSnapshotFileData],
    changed_textmap_keys: Mapping[core_types.Locale, set[str]],
) -> list[str]:
    old_git = old_reader if isinstance(old_reader, GitSnapshotReader) else None
    return [
        filename
        for filename in sorted(new_snapshot_data)
        if not (
            _same_blob_oid(old_git, new_snapshot_data, filename)
            and all(
                new_snapshot_data[filename]
                .ref_positions.keys()
                .isdisjoint(changed_textmap_keys[locale])
                for locale in core_types.LOCALES
            )
        )
    ]


def _raw_matches_snap(old_raw: bytes, new_snap: ExcelSnapshotFileData, *, old_is_git: bool) -> bool:
    if old_is_git and new_snap.blob_oid:
        return False
    if new_snap.raw_byte_size != 0 and len(old_raw) != new_snap.raw_byte_size:
        return False
    if new_snap.raw_sha256:
        return excel_localize.sha256_hex(old_raw) == new_snap.raw_sha256
    if new_snap.blob_oid:
        digest = hashlib.sha1(f"blob {len(old_raw)}\0".encode("ascii"))
        digest.update(old_raw)
        return digest.hexdigest() == new_snap.blob_oid
    return False


def _load_new_excel_state(
    filename: str,
    new_snap: ExcelSnapshotFileData,
) -> tuple[object, set[tuple[str, ...]], bytes] | None:
    new_bytes = excel_localize.decompress_excel_bytes(new_snap.content_zstd)
    new_payload = core_types.decode_json_bytes(new_bytes, context=f"ExcelBinOutput/{filename}.json")
    return (new_payload, set(new_snap.hash_paths), new_bytes) if new_payload is not None else None


def build_excel_channel_diffs(
    *,
    channel: core_types.Channel,
    old_reader: FileReader,
    old_textmaps: Mapping[core_types.Locale, Mapping[str, str]],
    new_textmaps: Mapping[core_types.Locale, Mapping[str, str]],
    new_snapshot_data: Mapping[str, ExcelSnapshotFileData],
    old_valid_text_hashes: set[int] | None = None,
    changed_textmap_keys: Mapping[core_types.Locale, set[str]] | None = None,
    filenames_subset: Sequence[str] | None = None,
) -> list[bundle_models.ExcelDiffRow]:
    old_hashes = (
        old_valid_text_hashes
        if old_valid_text_hashes is not None
        else build_valid_hash_ints(old_textmaps["CHS"].keys() | old_textmaps["EN"].keys())
    )
    changed_keys = (
        changed_textmap_keys
        if changed_textmap_keys is not None
        else compute_changed_textmap_keys(old_textmaps, new_textmaps)
    )
    changed_ints = {loc: build_valid_hash_ints(changed_keys[loc]) for loc in core_types.LOCALES}
    old_paths = set(old_reader.list_files("ExcelBinOutput"))
    filenames = (
        [name for name in filenames_subset if name in new_snapshot_data]
        if filenames_subset is not None
        else plan_excel_channel_diff_filenames(
            old_reader=old_reader,
            new_snapshot_data=new_snapshot_data,
            changed_textmap_keys=changed_keys,
        )
    )
    if not filenames:
        return []
    default_filters: list[tuple[core_types.Locale, set[str] | None]] = [
        (loc, None) for loc in core_types.LOCALES
    ]

    def _plan_single_side(
        change_kind: core_types.ChangeKind,
        payload: object,
        hash_paths: set[tuple[str, ...]],
        new_bytes: bytes,
        locale_filters: list[tuple[core_types.Locale, set[str] | None]],
    ) -> _DiffPlan:
        rows, orig_indices, dict_keys, is_dod = _extract_table_rows(payload)
        id_field, id_map = _resolve_row_ids(rows, dict_keys, hash_paths)
        ordered_paths = _order_hash_paths(hash_paths, rows)
        locator = _NewLineLocator(new_bytes, is_dod, hash_paths)
        is_added = change_kind == "added"
        pairs = [] if is_added else [(idx, idx) for idx in range(len(rows))]
        alignment = _RowAlignment(id_field, True, pairs, {} if is_added else id_map, id_map)
        col_pairs: list[_ColumnPair] = [
            (None if is_added else path, path, ".".join(path)) for path in ordered_paths
        ]
        return _DiffPlan(
            change_kind,
            [] if is_added else rows,
            rows,
            orig_indices,
            alignment,
            col_pairs,
            locator,
            locale_filters,
        )

    def _plan_file_diff(
        filename: str,
        same_oid: bool,
        old_raw: bytes | None,
        new_snap: ExcelSnapshotFileData,
    ) -> _DiffPlan | None:
        if not same_oid and old_raw is None:
            loaded = _load_new_excel_state(filename, new_snap)
            return (
                _plan_single_side("added", *loaded, default_filters)
                if loaded and loaded[1]
                else None
            )
        if same_oid or (
            old_raw is not None
            and _raw_matches_snap(old_raw, new_snap, old_is_git=old_git is not None)
        ):
            changed_filters: list[tuple[core_types.Locale, set[str] | None]] = []
            line_hashes: list[tuple[int, str]] | None = None
            ref_keys = new_snap.ref_positions.keys()
            for loc in core_types.LOCALES:
                if ref_keys.isdisjoint(changed_set := changed_keys[loc]):
                    continue
                if line_hashes is None:
                    line_hashes = excel_localize.decode_line_hashes(new_snap.line_hashes_zstd)
                if matched_keys := {
                    text_key for _, text_key in line_hashes if text_key in changed_set
                }:
                    changed_filters.append((loc, matched_keys))
            if not changed_filters or (loaded := _load_new_excel_state(filename, new_snap)) is None:
                return None
            return _plan_single_side("modified", *loaded, changed_filters)
        assert old_raw is not None
        old_payload = core_types.decode_json_bytes(
            old_raw, context=f"ExcelBinOutput/{filename}.json"
        )
        if old_payload is None or (loaded := _load_new_excel_state(filename, new_snap)) is None:
            return None
        new_payload, new_hash_paths, new_bytes = loaded
        if not new_hash_paths:
            return None
        _, old_hash_paths = scan_excel_object_refs_detailed(old_payload, old_hashes)
        old_rows, _, old_dict_keys, old_is_dod = _extract_table_rows(old_payload)
        new_rows, new_orig_indices, new_dict_keys, new_is_dod = _extract_table_rows(new_payload)
        if old_is_dod and new_is_dod and old_dict_keys is not None and new_dict_keys is not None:
            old_key_idx = {key: idx for idx, key in enumerate(old_dict_keys)}
            pairs = [
                (old_key_idx[key], idx)
                for idx, key in enumerate(new_dict_keys)
                if key in old_key_idx
            ]
            alignment = _RowAlignment(
                None, True, pairs, dict(enumerate(old_dict_keys)), dict(enumerate(new_dict_keys))
            )
        else:
            alignment = _align_rows(
                old_rows,
                new_rows,
                {path[0] for path in old_hash_paths if path},
                {path[0] for path in new_hash_paths if path},
            )
        col_pairs = _align_hash_paths(
            old_hash_paths,
            new_hash_paths,
            old_rows,
            new_rows,
            alignment.pairs,
            old_textmaps,
            new_textmaps,
        )
        return _DiffPlan(
            "modified",
            old_rows,
            new_rows,
            new_orig_indices,
            alignment,
            col_pairs,
            _NewLineLocator(new_bytes, new_is_dod, new_hash_paths),
            default_filters,
        )

    def _read_excel_files(
        reader: FileReader, names: Sequence[str], available: set[str]
    ) -> dict[str, bytes]:
        pairs = [
            (path, name) for name in names if (path := f"ExcelBinOutput/{name}.json") in available
        ]
        return {name: raw for _, name, raw in _read_excel_batch(reader, pairs)}

    old_git = old_reader if isinstance(old_reader, GitSnapshotReader) else None
    rows: list[bundle_models.ExcelDiffRow] = []
    for start in range(0, len(filenames), _BATCH_SIZE):
        batch = filenames[start : start + _BATCH_SIZE]
        same_oids = {name for name in batch if _same_blob_oid(old_git, new_snapshot_data, name)}
        old_raws = _read_excel_files(
            old_reader, [name for name in batch if name not in same_oids], old_paths
        )
        for filename in batch:
            same_oid = filename in same_oids
            old_raw = None if same_oid else old_raws.get(filename)
            if (
                plan := _plan_file_diff(filename, same_oid, old_raw, new_snapshot_data[filename])
            ) is None:
                continue
            for locale, key_filter in plan.locale_filters:
                locale_changed_ints = (
                    changed_ints[locale] if plan.change_kind == "modified" else None
                )
                if (
                    diff_row := _build_locale_diff_row(
                        channel,
                        locale,
                        filename,
                        plan,
                        old_textmaps[locale],
                        new_textmaps[locale],
                        key_filter,
                        locale_changed_ints,
                    )
                ) is not None:
                    rows.append(diff_row)
    return rows
