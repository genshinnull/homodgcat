from __future__ import annotations

import hashlib
import re
import sqlite3
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import msgspec

from homodgcat.bundle import models as bm
from homodgcat.bundle.connection import open_readonly_sqlite
from homodgcat.core.codec import atomic_write_bytes
from homodgcat.core.resources import resolve_build_concurrency
from homodgcat.core.types import CHANNELS, Channel

_MANIFEST_ENCODER = msgspec.json.Encoder(order="deterministic")
_MANIFEST_DECODER = msgspec.json.Decoder(bm.Manifest)
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_BASE_COUNT_SQL = (
    "SELECT (SELECT COUNT(*) FROM readable_titles), "
    "(SELECT COUNT(*) FROM excel_files), "
    "(SELECT COUNT(*) FROM text_excel_refs)"
)
_DIALOGUE_COUNT_TABLES = (
    "chapters",
    "quests",
    "subquests",
    "quest_subtitles",
    "activities",
    "dialogue_changelog_collections",
    "dialogue_changelog_speakers",
)
_DIALOGUE_CHANNEL_COUNT_SQL = (
    "SELECT "
    + ", ".join(f"(SELECT COUNT(*) FROM {t} WHERE channel = :ch)" for t in _DIALOGUE_COUNT_TABLES)
    + ", (SELECT COUNT(*) FROM dialogue_collections "
    + "WHERE channel = :ch AND redacted_line_count > 0)"
    + ", (SELECT COALESCE(SUM(redacted_line_count), 0) "
    + "FROM dialogue_collections WHERE channel = :ch)"
)
_SHARED_DIALOGUE_COUNTS_SQL = " UNION ALL ".join(
    f"SELECT COALESCE(SUM(in_rel), 0), COALESCE(SUM(in_beta), 0) FROM {t}"
    for t in ("conversations", "dialogue_lines", "speakers")
)


def is_ignored_bundle_file(path: Path) -> bool:
    name = path.name
    return (
        name == ".DS_Store"
        or name.startswith("._")
        or (name.startswith(".tantivy-") and name.endswith(".lock"))
    )


def compute_file_sha256(path: str | Path) -> str:
    with Path(path).open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def _hash_files(paths: Sequence[Path], *, max_workers: int | None = None) -> list[str]:
    if max_workers is not None and max_workers < 1:
        raise ValueError("max_workers must be >= 1")
    cap = resolve_build_concurrency().manifest_workers if max_workers is None else max_workers
    if len(paths) <= 1 or cap <= 1:
        return [compute_file_sha256(p) for p in paths]
    with ThreadPoolExecutor(max_workers=min(len(paths), cap, 8)) as pool:
        return list(pool.map(compute_file_sha256, paths))


def iter_bundle_data_files(bundle_dir: str | Path) -> list[tuple[str, Path]]:
    root = Path(bundle_dir)
    files = [sf] if (sf := root / bm.SQLITE_FILENAME).is_file() else []
    for subdir_name in (bm.TANTIVY_DIRNAME, bm.SCHEMAS_DIRNAME):
        if (subdir := root / subdir_name).is_dir():
            files.extend(
                c for c in subdir.rglob("*") if c.is_file() and not is_ignored_bundle_file(c)
            )
    return sorted(((fp.relative_to(root).as_posix(), fp) for fp in files), key=lambda x: x[0])


def manifest_schema_files(manifest: bm.Manifest) -> list[str]:
    prefix = f"{bm.SCHEMAS_DIRNAME}/"
    return sorted(key.removeprefix(prefix) for key in manifest.sha256 if key.startswith(prefix))


def collect_bundle_checksums(
    bundle_dir: str | Path,
    *,
    precomputed_sha256: Mapping[str, str] | None = None,
    max_workers: int | None = None,
) -> dict[str, str]:
    entries = iter_bundle_data_files(bundle_dir)
    computed = dict(precomputed_sha256 or {})
    pending = [(rel, fp) for rel, fp in entries if rel not in computed]
    for (rel, _), digest in zip(
        pending, _hash_files([fp for _, fp in pending], max_workers=max_workers), strict=True
    ):
        computed[rel] = digest
    return {rel: computed[rel] for rel, _ in entries}


def build_manifest(
    *,
    bundle_dir: str | Path,
    latest_rel: str | None,
    previous_rel: str | None,
    latest_beta: str | None,
    previous_beta_base: str | None,
    effective_latest: bm.EffectiveLatest,
    built_at_utc: str | None = None,
    precomputed_sha256: Mapping[str, str] | None = None,
    max_workers: int | None = None,
) -> bm.Manifest:
    return bm.Manifest(
        built_at_utc=built_at_utc or datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        latest_rel=latest_rel,
        previous_rel=previous_rel,
        latest_beta=latest_beta,
        previous_beta_base=previous_beta_base,
        effective_latest=effective_latest,
        sha256=collect_bundle_checksums(
            bundle_dir, precomputed_sha256=precomputed_sha256, max_workers=max_workers
        ),
    )


def write_manifest(bundle_dir: str | Path, manifest: bm.Manifest) -> Path:
    data = msgspec.json.format(_MANIFEST_ENCODER.encode(manifest), indent=2) + b"\n"
    return atomic_write_bytes(Path(bundle_dir) / bm.MANIFEST_FILENAME, data)


def normalize_sha256(digest: str) -> str:
    cleaned = digest.strip()
    if _SHA256_RE.fullmatch(cleaned) is None:
        raise ValueError(
            f"Invalid manifest_sha256 digest: expected 64 hex characters, got {digest!r}"
        )
    return cleaned.lower()


def normalize_optional_sha256(digest: str | None) -> str | None:
    return None if digest is None else normalize_sha256(digest)


def decode_manifest_with_sha256(
    raw: bytes, *, expected_manifest_sha256: str | None = None
) -> tuple[bm.Manifest, str]:
    expected_norm = normalize_optional_sha256(expected_manifest_sha256)
    actual_sha256 = hashlib.sha256(raw).hexdigest()
    if expected_norm is not None and actual_sha256 != expected_norm:
        raise ValueError(
            f"Bundle manifest sha256 mismatch: expected {expected_norm}, got {actual_sha256}"
        )
    return _MANIFEST_DECODER.decode(raw), actual_sha256


def read_manifest_with_sha256(
    bundle_dir: str | Path, *, expected_manifest_sha256: str | None = None
) -> tuple[bm.Manifest, str]:
    expected_norm = normalize_optional_sha256(expected_manifest_sha256)
    path = Path(bundle_dir) / bm.MANIFEST_FILENAME
    if not path.is_file():
        raise FileNotFoundError(f"Bundle manifest not found: {path}")
    return decode_manifest_with_sha256(path.read_bytes(), expected_manifest_sha256=expected_norm)


def verify_bundle_checksums(bundle_dir: str | Path, manifest: bm.Manifest) -> list[str]:
    root = Path(bundle_dir).resolve()
    errors: list[str] = (
        []
        if bm.SQLITE_FILENAME in manifest.sha256
        else [f"missing required manifest entry: {bm.SQLITE_FILENAME}"]
    )
    reported_symlinks: set[str] = set()
    pending: list[tuple[str, str, Path]] = []
    for rel_path, expected in sorted(manifest.sha256.items()):
        rel_obj = Path(rel_path)
        if rel_obj.is_absolute() or ".." in rel_obj.parts:
            errors.append(f"path escapes bundle directory: {rel_path}")
            continue
        raw_path = root / rel_obj
        file_path = raw_path.resolve()
        if raw_path.is_symlink():
            errors.append(f"symlink not allowed in bundle: {rel_path}")
            reported_symlinks.add(rel_path)
        elif not file_path.is_relative_to(root):
            errors.append(f"path escapes bundle directory: {rel_path}")
        elif not file_path.is_file():
            errors.append(f"missing file: {rel_path}")
        elif file_path != raw_path:
            errors.append(f"symlink not allowed in bundle: {rel_path}")
            reported_symlinks.add(rel_path)
        else:
            pending.append((rel_path, expected, file_path))
    for (rel_path, expected, _), actual in zip(
        pending, _hash_files([fp for _, _, fp in pending]), strict=True
    ):
        if actual != expected:
            errors.append(f"sha256 mismatch for {rel_path}: expected {expected}, got {actual}")
    if root.is_dir():
        known = set(manifest.sha256) | {bm.MANIFEST_FILENAME}
        for child in sorted(root.rglob("*")):
            rel = child.relative_to(root).as_posix()
            if child.is_symlink():
                if rel not in reported_symlinks:
                    errors.append(f"symlink not allowed in bundle: {rel}")
                    reported_symlinks.add(rel)
            elif child.is_file() and not is_ignored_bundle_file(child) and rel not in known:
                errors.append(f"unexpected file: {rel}")
    return errors


def _dir_size(path: Path) -> int:
    if not path.exists():
        return 0
    if path.is_file():
        return path.stat().st_size
    return sum(
        c.stat().st_size for c in path.rglob("*") if c.is_file() and not is_ignored_bundle_file(c)
    )


def _locale_group_counts(conn: sqlite3.Connection, table: str) -> dict[str, int]:
    return {
        bm.CODE_TO_LOCALE[int(k)]: int(cnt)
        for k, cnt in conn.execute(f"SELECT locale, COUNT(*) FROM {table} GROUP BY 1 ORDER BY 1")
    }


def _read_dialogue_channel_counts(
    conn: sqlite3.Connection, channel: Channel, shared_counts: tuple[int, int, int]
) -> bm.DialogueCounts | None:
    conv_cnt, line_cnt, spk_cnt = shared_counts
    by_kind = {
        str(k): int(cnt)
        for k, cnt in conn.execute(
            "SELECT kind, COUNT(*) FROM dialogue_collections "
            "WHERE channel = ? GROUP BY 1 ORDER BY 1",
            (channel,),
        )
    }
    row = conn.execute(_DIALOGUE_CHANNEL_COUNT_SQL, {"ch": channel}).fetchone()
    assert row is not None
    ch_cnt, q_cnt, sq_cnt, sub_cnt, act_cnt, cl_col, cl_spk, red_col, red_line = map(int, row)
    total_cols = sum(by_kind.values())
    if not any((total_cols, ch_cnt, q_cnt, sub_cnt, conv_cnt, line_cnt, spk_cnt, act_cnt)):
        return None
    return bm.DialogueCounts(
        collections=total_cols,
        collections_by_kind=by_kind,
        chapters=ch_cnt,
        quests=q_cnt,
        subquests=sq_cnt,
        quest_subtitles=sub_cnt,
        conversations=conv_cnt,
        lines=line_cnt,
        speakers=spk_cnt,
        activities=act_cnt,
        changelog_collections=cl_col,
        changelog_speakers=cl_spk,
        redacted_collections=red_col,
        redacted_lines=red_line,
    )


def read_sqlite_stats(sqlite_path: str | Path) -> tuple[list[bm.VersionRow], bm.BundleCounts]:
    with closing(
        open_readonly_sqlite(sqlite_path, cache_size=-65_536, mmap_size=536_870_912)
    ) as conn:
        versions: list[bm.VersionRow] = []
        for code, label, raw_ch, seq_idx, has_tm, has_rd, has_sub in conn.execute(
            "SELECT code, label, channel, seq_idx, has_textmap, has_readable, has_subtitle "
            "FROM versions ORDER BY seq_idx ASC"
        ):
            if raw_ch not in ("BETA", "REL"):
                raise ValueError(f"Invalid version channel in {Path(sqlite_path).name}: {raw_ch!r}")
            versions.append(
                bm.VersionRow(
                    code=int(code),
                    label=str(label),
                    channel="BETA" if raw_ch == "BETA" else "REL",
                    seq_idx=int(seq_idx),
                    has_textmap=bool(has_tm),
                    has_readable=bool(has_rd),
                    has_subtitle=bool(has_sub),
                )
            )
        distinct_by_loc = _locale_group_counts(conn, "distinct_texts")
        records_by_loc = _locale_group_counts(conn, "text_records")
        row = conn.execute(_BASE_COUNT_SQL).fetchone()
        assert row is not None
        readable_cnt, excel_file_cnt, excel_ref_cnt = map(int, row)
        changelog_counts: dict[str, dict[str, dict[str, dict[str, bm.ChangelogCountPair]]]] = {}
        for ch_s, loc, src, kind, key_cnt, grp_cnt in conn.execute(
            "SELECT channel, locale, text_source, change_kind, SUM(kc), COUNT(*) FROM ("
            "SELECT channel, locale, text_source, change_kind, COUNT(*) AS kc "
            "FROM changelog_entries GROUP BY 1, 2, 3, 4, old_doc_id, new_doc_id) "
            "GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3, 4"
        ):
            changelog_counts.setdefault(str(ch_s), {}).setdefault(
                bm.CODE_TO_LOCALE[int(loc)], {}
            ).setdefault(bm.CODE_TO_TEXT_SOURCE[int(src)], {})[str(kind)] = bm.ChangelogCountPair(
                groups=int(grp_cnt), keys=int(key_cnt)
            )
        excel_changelogs: dict[str, dict[str, dict[str, int]]] = {}
        for ch_s, loc, kind, cnt in conn.execute(
            "SELECT channel, locale, change_kind, COUNT(*) FROM excel_changelogs "
            "GROUP BY 1, 2, 3 ORDER BY 1, 2, 3"
        ):
            excel_changelogs.setdefault(str(ch_s), {}).setdefault(bm.CODE_TO_LOCALE[int(loc)], {})[
                str(kind)
            ] = int(cnt)
        sr = conn.execute(_SHARED_DIALOGUE_COUNTS_SQL).fetchall()
        dialogue_by_ch = {
            ch: counts
            for idx, ch in enumerate(CHANNELS)
            if (
                counts := _read_dialogue_channel_counts(
                    conn, ch, (int(sr[0][idx]), int(sr[1][idx]), int(sr[2][idx]))
                )
            )
            is not None
        }
        return versions, bm.BundleCounts(
            versions=len(versions),
            distinct_texts=sum(distinct_by_loc.values()),
            distinct_texts_by_locale=distinct_by_loc,
            text_records=sum(records_by_loc.values()),
            text_records_by_locale=records_by_loc,
            readable_titles=readable_cnt,
            excel_files=excel_file_cnt,
            text_excel_refs=excel_ref_cnt,
            changelog=changelog_counts,
            excel_changelogs=excel_changelogs or None,
            dialogue=dialogue_by_ch or None,
        )


def build_bundle_inspect_report(
    bundle_dir: str | Path,
    *,
    manifest: bm.Manifest,
    manifest_sha256: str,
    versions: list[bm.VersionRow],
    counts: bm.BundleCounts | None,
    checksums_ok: bool | None,
    checksum_errors: list[str],
) -> bm.BundleInspectReport:
    root = Path(bundle_dir).resolve()
    sql_sz, chs_sz, en_sz, sch_sz, mf_sz = (
        _dir_size(root / rel)
        for rel in (
            bm.SQLITE_FILENAME,
            f"{bm.TANTIVY_DIRNAME}/chs",
            f"{bm.TANTIVY_DIRNAME}/en",
            bm.SCHEMAS_DIRNAME,
            bm.MANIFEST_FILENAME,
        )
    )
    return bm.BundleInspectReport(
        bundle_dir=str(root),
        manifest=manifest,
        manifest_sha256=manifest_sha256,
        versions=versions,
        counts=counts,
        schema_files=manifest_schema_files(manifest),
        total_size_bytes=sql_sz + chs_sz + en_sz + sch_sz + mf_sz,
        sqlite_size_bytes=sql_sz,
        tantivy_chs_size_bytes=chs_sz,
        tantivy_en_size_bytes=en_sz,
        schemas_size_bytes=sch_sz,
        checksums_ok=checksums_ok,
        checksum_errors=checksum_errors,
    )


def inspect_bundle(
    bundle_dir: str | Path,
    *,
    verify_checksums: bool = True,
    include_counts: bool = True,
    expected_manifest_sha256: str | None = None,
) -> bm.BundleInspectReport:
    root = Path(bundle_dir).resolve()
    manifest, manifest_sha256 = read_manifest_with_sha256(
        root, expected_manifest_sha256=expected_manifest_sha256
    )
    errors = verify_bundle_checksums(root, manifest) if verify_checksums else []
    checksums_ok: bool | None = (not errors) if verify_checksums else None
    versions, counts = (
        read_sqlite_stats(root / bm.SQLITE_FILENAME)
        if include_counts and checksums_ok is not False
        else ([], None)
    )
    return build_bundle_inspect_report(
        root,
        manifest=manifest,
        manifest_sha256=manifest_sha256,
        versions=versions,
        counts=counts,
        checksums_ok=checksums_ok,
        checksum_errors=errors,
    )
