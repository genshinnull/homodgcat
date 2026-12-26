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

from homodgcat.bundle import models as bundle_models
from homodgcat.bundle.connection import open_readonly_sqlite
from homodgcat.core.codec import staging_path
from homodgcat.core.resources import resolve_build_concurrency
from homodgcat.core.types import CHANNELS, Channel

_MANIFEST_ENCODER = msgspec.json.Encoder(order="deterministic")
_MANIFEST_DECODER = msgspec.json.Decoder(bundle_models.Manifest)
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_STATS_SQLITE_CACHE_KB = -65_536
_STATS_SQLITE_MMAP_BYTES = 536_870_912
_BASE_COUNT_SQL = (
    "SELECT (SELECT COUNT(*) FROM readable_titles), "
    "(SELECT COUNT(*) FROM excel_files), "
    "(SELECT COUNT(*) FROM text_excel_refs)"
)


def is_ignored_bundle_file(path: Path) -> bool:
    name = path.name
    return (
        name == ".DS_Store"
        or name.startswith("._")
        or (name.startswith(".tantivy-") and name.endswith(".lock"))
    )


def compute_file_sha256(path: str | Path) -> str:
    with Path(path).open("rb") as file_handle:
        return hashlib.file_digest(file_handle, "sha256").hexdigest()


def _hash_files(paths: Sequence[Path], *, max_workers: int | None = None) -> list[str]:
    if max_workers is not None and max_workers < 1:
        raise ValueError("max_workers must be >= 1")
    worker_cap = (
        resolve_build_concurrency().manifest_workers if max_workers is None else max_workers
    )
    if len(paths) <= 1 or worker_cap <= 1:
        return [compute_file_sha256(path) for path in paths]
    with ThreadPoolExecutor(max_workers=min(len(paths), worker_cap, 8)) as pool:
        return list(pool.map(compute_file_sha256, paths))


def iter_bundle_data_files(bundle_dir: str | Path) -> list[tuple[str, Path]]:
    root = Path(bundle_dir)
    files = [sqlite_file] if (sqlite_file := root / bundle_models.SQLITE_FILENAME).is_file() else []
    for subdir_name in (bundle_models.TANTIVY_DIRNAME, bundle_models.SCHEMAS_DIRNAME):
        if (subdir := root / subdir_name).is_dir():
            files.extend(
                child
                for child in subdir.rglob("*")
                if child.is_file() and not is_ignored_bundle_file(child)
            )
    return sorted(
        ((file_path.relative_to(root).as_posix(), file_path) for file_path in files),
        key=lambda item: item[0],
    )


def manifest_schema_files(manifest: bundle_models.Manifest) -> list[str]:
    prefix = f"{bundle_models.SCHEMAS_DIRNAME}/"
    return sorted(key.removeprefix(prefix) for key in manifest.sha256 if key.startswith(prefix))


def collect_bundle_checksums(
    bundle_dir: str | Path,
    *,
    precomputed_sha256: Mapping[str, str] | None = None,
    max_workers: int | None = None,
) -> dict[str, str]:
    entries = iter_bundle_data_files(Path(bundle_dir))
    computed = dict(precomputed_sha256 or {})
    pending = [(rel_path, file_path) for rel_path, file_path in entries if rel_path not in computed]
    for (rel_path, _), digest in zip(
        pending,
        _hash_files([file_path for _, file_path in pending], max_workers=max_workers),
        strict=True,
    ):
        computed[rel_path] = digest
    return {rel_path: computed[rel_path] for rel_path, _ in entries}


def build_manifest(
    *,
    bundle_dir: str | Path,
    latest_rel: str | None,
    previous_rel: str | None,
    latest_beta: str | None,
    previous_beta_base: str | None,
    effective_latest: bundle_models.EffectiveLatest,
    built_at_utc: str | None = None,
    precomputed_sha256: Mapping[str, str] | None = None,
    max_workers: int | None = None,
) -> bundle_models.Manifest:
    return bundle_models.Manifest(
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


def write_manifest(bundle_dir: str | Path, manifest: bundle_models.Manifest) -> Path:
    resolved_dir = Path(bundle_dir)
    resolved_dir.mkdir(parents=True, exist_ok=True)
    target = resolved_dir / bundle_models.MANIFEST_FILENAME
    staged = staging_path(target)
    try:
        staged.write_bytes(
            msgspec.json.format(_MANIFEST_ENCODER.encode(manifest), indent=2) + b"\n"
        )
        staged.replace(target)
    except BaseException:
        staged.unlink(missing_ok=True)
        raise
    return target


def normalize_sha256(digest: str) -> str:
    cleaned = digest.strip()
    if _SHA256_RE.fullmatch(cleaned) is None:
        raise ValueError(
            f"Invalid manifest_sha256 digest: expected 64 hex characters, got {digest!r}"
        )
    return cleaned.lower()


def verify_manifest_sha256(actual: str, expected: str) -> None:
    expected_norm = normalize_sha256(expected)
    actual_norm = normalize_sha256(actual)
    if actual_norm != expected_norm:
        raise ValueError(
            f"Bundle manifest sha256 mismatch: expected {expected_norm}, got {actual_norm}"
        )


def decode_manifest_with_sha256(
    raw: bytes, *, expected_manifest_sha256: str | None = None
) -> tuple[bundle_models.Manifest, str]:
    expected_norm = (
        normalize_sha256(expected_manifest_sha256) if expected_manifest_sha256 is not None else None
    )
    actual_sha256 = hashlib.sha256(raw).hexdigest()
    if expected_norm is not None:
        verify_manifest_sha256(actual_sha256, expected_norm)
    return _MANIFEST_DECODER.decode(raw), actual_sha256


def read_manifest_with_sha256(
    bundle_dir: str | Path, *, expected_manifest_sha256: str | None = None
) -> tuple[bundle_models.Manifest, str]:
    expected_norm = (
        normalize_sha256(expected_manifest_sha256) if expected_manifest_sha256 is not None else None
    )
    path = Path(bundle_dir) / bundle_models.MANIFEST_FILENAME
    if not path.is_file():
        raise FileNotFoundError(f"Bundle manifest not found: {path}")
    return decode_manifest_with_sha256(path.read_bytes(), expected_manifest_sha256=expected_norm)


def verify_bundle_checksums(bundle_dir: str | Path, manifest: bundle_models.Manifest) -> list[str]:
    root = Path(bundle_dir).resolve()
    errors: list[str] = []
    if bundle_models.SQLITE_FILENAME not in manifest.sha256:
        errors.append(f"missing required manifest entry: {bundle_models.SQLITE_FILENAME}")
    reported_symlinks: set[str] = set()
    pending: list[tuple[str, str, Path]] = []
    for rel_path, expected in sorted(manifest.sha256.items()):
        rel_obj = Path(rel_path)
        if rel_obj.is_absolute() or ".." in rel_obj.parts:
            errors.append(f"path escapes bundle directory: {rel_path}")
            continue
        raw_path = root / rel_obj
        if raw_path.is_symlink():
            errors.append(f"symlink not allowed in bundle: {rel_path}")
            reported_symlinks.add(rel_path)
            continue
        file_path = raw_path.resolve()
        if not file_path.is_relative_to(root):
            errors.append(f"path escapes bundle directory: {rel_path}")
        elif not file_path.is_file():
            errors.append(f"missing file: {rel_path}")
        elif file_path != raw_path:
            errors.append(f"symlink not allowed in bundle: {rel_path}")
            reported_symlinks.add(rel_path)
        else:
            pending.append((rel_path, expected, file_path))
    for (rel_path, expected, _), actual in zip(
        pending, _hash_files([file_path for _, _, file_path in pending]), strict=True
    ):
        if actual != expected:
            errors.append(f"sha256 mismatch for {rel_path}: expected {expected}, got {actual}")
    if root.is_dir():
        known = set(manifest.sha256) | {bundle_models.MANIFEST_FILENAME}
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
    return (
        path.stat().st_size
        if path.is_file()
        else sum(
            child.stat().st_size
            for child in path.rglob("*")
            if child.is_file() and not is_ignored_bundle_file(child)
        )
    )


def _locale_group_counts(conn: sqlite3.Connection, table: str) -> dict[str, int]:
    return {
        bundle_models.CODE_TO_LOCALE[int(key)]: int(count)
        for key, count in conn.execute(
            f"SELECT locale, COUNT(*) FROM {table} GROUP BY 1 ORDER BY 1"
        )
    }


def _read_dialogue_channel_counts(
    conn: sqlite3.Connection,
    channel: Channel,
    shared_counts: tuple[int, int, int],
) -> bundle_models.DialogueCounts | None:
    conversation_count, line_count, speaker_count = shared_counts
    collections_by_kind = {
        str(key): int(count)
        for key, count in conn.execute(
            "SELECT kind, COUNT(*) FROM dialogue_collections "
            "WHERE channel = ? GROUP BY 1 ORDER BY 1",
            (channel,),
        )
    }
    row = conn.execute(
        "SELECT (SELECT COUNT(*) FROM chapters WHERE channel = :channel), "
        "(SELECT COUNT(*) FROM quests WHERE channel = :channel), "
        "(SELECT COUNT(*) FROM subquests WHERE channel = :channel), "
        "(SELECT COUNT(*) FROM quest_subtitles WHERE channel = :channel), "
        "(SELECT COUNT(*) FROM activities WHERE channel = :channel), "
        "(SELECT COUNT(*) FROM dialogue_changelog_collections WHERE channel = :channel), "
        "(SELECT COUNT(*) FROM dialogue_changelog_speakers WHERE channel = :channel), "
        "(SELECT COUNT(*) FROM dialogue_collections "
        "WHERE channel = :channel AND redacted_line_count > 0), "
        "(SELECT COALESCE(SUM(redacted_line_count), 0) "
        "FROM dialogue_collections WHERE channel = :channel)",
        {"channel": channel},
    ).fetchone()
    assert row is not None
    (
        chapter_count,
        quest_count,
        subquest_count,
        quest_subtitle_count,
        activity_count,
        changelog_collection_count,
        changelog_speaker_count,
        redacted_collection_count,
        redacted_line_count,
    ) = map(int, row)
    total_collections = sum(collections_by_kind.values())
    if not (
        total_collections
        or chapter_count
        or quest_count
        or quest_subtitle_count
        or conversation_count
        or line_count
        or speaker_count
        or activity_count
    ):
        return None
    return bundle_models.DialogueCounts(
        collections=total_collections,
        collections_by_kind=collections_by_kind,
        chapters=chapter_count,
        quests=quest_count,
        subquests=subquest_count,
        quest_subtitles=quest_subtitle_count,
        conversations=conversation_count,
        lines=line_count,
        speakers=speaker_count,
        activities=activity_count,
        changelog_collections=changelog_collection_count,
        changelog_speakers=changelog_speaker_count,
        redacted_collections=redacted_collection_count,
        redacted_lines=redacted_line_count,
    )


def read_sqlite_stats(
    sqlite_path: str | Path,
) -> tuple[list[bundle_models.VersionRow], bundle_models.BundleCounts]:
    with closing(
        open_readonly_sqlite(
            sqlite_path,
            cache_size=_STATS_SQLITE_CACHE_KB,
            mmap_size=_STATS_SQLITE_MMAP_BYTES,
        )
    ) as conn:
        versions: list[bundle_models.VersionRow] = []
        for code, label, raw_channel, seq_idx, has_tm, has_rd, has_sub in conn.execute(
            "SELECT code, label, channel, seq_idx, has_textmap, has_readable, has_subtitle "
            "FROM versions ORDER BY seq_idx ASC"
        ):
            if raw_channel not in ("BETA", "REL"):
                raise ValueError(
                    f"Invalid version channel in {Path(sqlite_path).name}: {raw_channel!r}"
                )
            channel: Channel = "BETA" if raw_channel == "BETA" else "REL"
            versions.append(
                bundle_models.VersionRow(
                    code=int(code),
                    label=str(label),
                    channel=channel,
                    seq_idx=int(seq_idx),
                    has_textmap=bool(has_tm),
                    has_readable=bool(has_rd),
                    has_subtitle=bool(has_sub),
                )
            )
        distinct_by_locale = _locale_group_counts(conn, "distinct_texts")
        records_by_locale = _locale_group_counts(conn, "text_records")
        row = conn.execute(_BASE_COUNT_SQL).fetchone()
        assert row is not None
        readable_title_count, excel_file_count, excel_ref_count = map(int, row)
        changelog_counts: dict[
            str, dict[str, dict[str, dict[str, bundle_models.ChangelogCountPair]]]
        ] = {}
        for channel_str, locale, source, change_kind, key_count, group_count in conn.execute(
            "SELECT channel, locale, text_source, change_kind, SUM(kc), COUNT(*) FROM ("
            "SELECT channel, locale, text_source, change_kind, COUNT(*) AS kc "
            "FROM changelog_entries GROUP BY 1, 2, 3, 4, old_doc_id, new_doc_id) "
            "GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3, 4"
        ):
            locale_str = bundle_models.CODE_TO_LOCALE[int(locale)]
            source_str = bundle_models.CODE_TO_TEXT_SOURCE[int(source)]
            changelog_counts.setdefault(str(channel_str), {}).setdefault(locale_str, {}).setdefault(
                source_str, {}
            )[str(change_kind)] = bundle_models.ChangelogCountPair(
                groups=int(group_count), keys=int(key_count)
            )
        excel_changelogs: dict[str, dict[str, dict[str, int]]] = {}
        for channel_str, locale, change_kind, count in conn.execute(
            "SELECT channel, locale, change_kind, COUNT(*) FROM excel_changelogs "
            "GROUP BY 1, 2, 3 ORDER BY 1, 2, 3"
        ):
            locale_str = bundle_models.CODE_TO_LOCALE[int(locale)]
            excel_changelogs.setdefault(str(channel_str), {}).setdefault(locale_str, {})[
                str(change_kind)
            ] = int(count)
        conv_row = conn.execute(
            "SELECT COALESCE(SUM(in_rel), 0), COALESCE(SUM(in_beta), 0) FROM conversations"
        ).fetchone()
        line_row = conn.execute(
            "SELECT COALESCE(SUM(in_rel), 0), COALESCE(SUM(in_beta), 0) FROM dialogue_lines"
        ).fetchone()
        spk_row = conn.execute(
            "SELECT COALESCE(SUM(in_rel), 0), COALESCE(SUM(in_beta), 0) FROM speakers"
        ).fetchone()
        assert conv_row is not None and line_row is not None and spk_row is not None
        shared_by_channel: dict[Channel, tuple[int, int, int]] = {
            "REL": (int(conv_row[0]), int(line_row[0]), int(spk_row[0])),
            "BETA": (int(conv_row[1]), int(line_row[1]), int(spk_row[1])),
        }
        dialogue_by_channel: dict[Channel, bundle_models.DialogueCounts] = {}
        for ch in CHANNELS:
            if (
                ch_counts := _read_dialogue_channel_counts(conn, ch, shared_by_channel[ch])
            ) is not None:
                dialogue_by_channel[ch] = ch_counts
        return versions, bundle_models.BundleCounts(
            versions=len(versions),
            distinct_texts=sum(distinct_by_locale.values()),
            distinct_texts_by_locale=distinct_by_locale,
            text_records=sum(records_by_locale.values()),
            text_records_by_locale=records_by_locale,
            readable_titles=readable_title_count,
            excel_files=excel_file_count,
            text_excel_refs=excel_ref_count,
            changelog=changelog_counts,
            excel_changelogs=excel_changelogs or None,
            dialogue=dialogue_by_channel or None,
        )


def build_bundle_inspect_report(
    bundle_dir: str | Path,
    *,
    manifest: bundle_models.Manifest,
    manifest_sha256: str,
    versions: list[bundle_models.VersionRow],
    counts: bundle_models.BundleCounts | None,
    checksums_ok: bool | None,
    checksum_errors: list[str],
) -> bundle_models.BundleInspectReport:
    resolved_dir = Path(bundle_dir).resolve()
    sqlite_size, tantivy_chs_size, tantivy_en_size, schemas_size = (
        _dir_size(path)
        for path in (
            resolved_dir / bundle_models.SQLITE_FILENAME,
            resolved_dir / bundle_models.TANTIVY_DIRNAME / "chs",
            resolved_dir / bundle_models.TANTIVY_DIRNAME / "en",
            resolved_dir / bundle_models.SCHEMAS_DIRNAME,
        )
    )
    return bundle_models.BundleInspectReport(
        bundle_dir=str(resolved_dir),
        manifest=manifest,
        manifest_sha256=manifest_sha256,
        versions=versions,
        counts=counts,
        schema_files=manifest_schema_files(manifest),
        total_size_bytes=(
            sqlite_size
            + tantivy_chs_size
            + tantivy_en_size
            + schemas_size
            + _dir_size(resolved_dir / bundle_models.MANIFEST_FILENAME)
        ),
        sqlite_size_bytes=sqlite_size,
        tantivy_chs_size_bytes=tantivy_chs_size,
        tantivy_en_size_bytes=tantivy_en_size,
        schemas_size_bytes=schemas_size,
        checksums_ok=checksums_ok,
        checksum_errors=checksum_errors,
    )


def inspect_bundle(
    bundle_dir: str | Path,
    *,
    verify_checksums: bool = True,
    include_counts: bool = True,
    expected_manifest_sha256: str | None = None,
) -> bundle_models.BundleInspectReport:
    resolved_dir = Path(bundle_dir).resolve()
    manifest, manifest_sha256 = read_manifest_with_sha256(
        resolved_dir, expected_manifest_sha256=expected_manifest_sha256
    )
    checksum_errors = verify_bundle_checksums(resolved_dir, manifest) if verify_checksums else []
    checksums_ok: bool | None = (not checksum_errors) if verify_checksums else None
    versions, counts = (
        read_sqlite_stats(resolved_dir / bundle_models.SQLITE_FILENAME)
        if (include_counts and checksums_ok is not False)
        else ([], None)
    )
    return build_bundle_inspect_report(
        resolved_dir,
        manifest=manifest,
        manifest_sha256=manifest_sha256,
        versions=versions,
        counts=counts,
        checksums_ok=checksums_ok,
        checksum_errors=checksum_errors,
    )
