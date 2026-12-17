from __future__ import annotations

import hashlib
import posixpath
import shutil
import tarfile
from compression import zstd
from pathlib import Path

from homodgcat.bundle import manifest as manifest_mod
from homodgcat.bundle.models import MANIFEST_FILENAME, SQLITE_FILENAME, ArchiveInspectReport
from homodgcat.core.codec import staging_path
from homodgcat.core.resources import resolve_build_concurrency

_TAR_BUFSIZE = 1024 * 1024


def _remove_path(path: Path) -> None:
    if path.is_symlink() or not path.is_dir():
        path.unlink(missing_ok=True)
    else:
        shutil.rmtree(path, ignore_errors=True)


def replace_dir(staging_dir: Path, target_dir: Path) -> None:
    if not target_dir.exists() and not target_dir.is_symlink():
        staging_dir.replace(target_dir)
        return
    backup = staging_path(target_dir, "old")
    target_dir.replace(backup)
    try:
        staging_dir.replace(target_dir)
    except BaseException:
        backup.replace(target_dir)
        raise
    _remove_path(backup)


def _normalize_tarinfo(info: tarfile.TarInfo) -> tarfile.TarInfo:
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    info.mtime = 0
    info.mode = 0o755 if info.isdir() else 0o644
    info.pax_headers = {}
    return info


def _max_zstd_workers() -> int:
    try:
        return max(0, zstd.CompressionParameter.nb_workers.bounds()[1])
    except zstd.ZstdError:
        return 0


def stage_bundle_archive(
    bundle_dir: str | Path,
    archive_path: str | Path,
    *,
    level: int = 9,
    nb_workers: int | None = None,
) -> Path:
    bundle_dir = Path(bundle_dir).resolve()
    resolved_archive = Path(archive_path).resolve()
    if resolved_archive == bundle_dir or resolved_archive.is_relative_to(bundle_dir):
        raise ValueError(f"Archive path cannot be inside bundle directory: {resolved_archive}")
    if (
        not (bundle_dir / SQLITE_FILENAME).is_file()
        or not (bundle_dir / MANIFEST_FILENAME).is_file()
    ):
        raise FileNotFoundError(
            f"Bundle missing {SQLITE_FILENAME} or {MANIFEST_FILENAME}: {bundle_dir}"
        )
    manifest_mod.read_manifest_with_sha256(bundle_dir)
    archive_path = Path(archive_path)
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    staged_path = staging_path(archive_path)
    members = [
        (MANIFEST_FILENAME, bundle_dir / MANIFEST_FILENAME),
        *manifest_mod.iter_bundle_data_files(bundle_dir),
    ]
    for arcname, file_path in members:
        if file_path.is_symlink() or file_path.resolve() != file_path:
            raise ValueError(f"Symlink not allowed in bundle: {arcname}")
    if nb_workers is not None and nb_workers < 0:
        raise ValueError("nb_workers must be >= 0")
    workers = resolve_build_concurrency().archive_workers if nb_workers is None else nb_workers
    workers = min(workers, _max_zstd_workers())
    options: dict[int, int] = {zstd.CompressionParameter.compression_level: level}
    if workers > 1:
        options[zstd.CompressionParameter.nb_workers] = workers

    def _write_tar(compression_options: dict[int, int]) -> None:
        with (
            zstd.open(staged_path, mode="wb", options=compression_options) as zstd_file,
            tarfile.open(
                fileobj=zstd_file, mode="w|", bufsize=_TAR_BUFSIZE, format=tarfile.PAX_FORMAT
            ) as tar_file,
        ):
            for arcname, file_path in members:
                tar_file.add(file_path, arcname=arcname, recursive=False, filter=_normalize_tarinfo)

    try:
        try:
            _write_tar(options)
        except zstd.ZstdError, ValueError:
            if zstd.CompressionParameter.nb_workers not in options:
                raise
            options.pop(zstd.CompressionParameter.nb_workers, None)
            _write_tar(options)
        return staged_path
    except BaseException:
        staged_path.unlink(missing_ok=True)
        raise


def pack_bundle(
    bundle_dir: str | Path,
    archive_path: str | Path,
    *,
    level: int = 9,
    nb_workers: int | None = None,
    verify_checksums: bool = False,
) -> Path:
    resolved_bundle = Path(bundle_dir).resolve()
    resolved_archive = Path(archive_path).resolve()
    if resolved_archive == resolved_bundle or resolved_archive.is_relative_to(resolved_bundle):
        raise ValueError(f"Archive path cannot be inside bundle directory: {resolved_archive}")
    if verify_checksums:
        bundle_manifest, _ = manifest_mod.read_manifest_with_sha256(resolved_bundle)
        if errors := manifest_mod.verify_bundle_checksums(resolved_bundle, bundle_manifest):
            raise ValueError(f"Bundle checksum verification failed: {'; '.join(errors[:5])}")
    staged = stage_bundle_archive(
        resolved_bundle,
        resolved_archive,
        level=level,
        nb_workers=nb_workers,
    )
    try:
        staged.replace(resolved_archive)
    except BaseException:
        staged.unlink(missing_ok=True)
        raise
    return resolved_archive


def _normalize_archive_member(name: str) -> str | None:
    if not name or "\x00" in name or name.startswith("/") or "\\" in name:
        return None
    if ".." in name.split("/"):
        return None
    normalized = posixpath.normpath(name)
    if normalized in ("", ".", "..") or normalized.startswith("../"):
        return None
    return normalized


def _resolve_target_path(path: str | Path) -> Path:
    raw = Path(path)
    if raw.is_symlink():
        return raw.parent.resolve() / raw.name
    return raw.resolve()


def unpack_bundle(
    archive_path: str | Path,
    target_dir: str | Path,
    *,
    overwrite: bool = False,
    expected_manifest_sha256: str | None = None,
) -> Path:
    expected_norm = (
        manifest_mod.normalize_sha256(expected_manifest_sha256)
        if expected_manifest_sha256 is not None
        else None
    )
    archive_path = Path(archive_path).resolve()
    if not archive_path.is_file():
        raise FileNotFoundError(f"Bundle archive not found: {archive_path}")
    target_dir = _resolve_target_path(target_dir)
    if (target_dir.exists() or target_dir.is_symlink()) and not overwrite:
        raise FileExistsError(f"Target directory already exists: {target_dir}")
    target_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = staging_path(target_dir, "unpack")
    staging.mkdir(parents=True, exist_ok=False)
    try:
        with (
            zstd.open(archive_path, mode="rb") as zstd_file,
            tarfile.open(fileobj=zstd_file, mode="r|", bufsize=_TAR_BUFSIZE) as tar_file,
        ):
            first = tar_file.next()
            if first is None or not first.isfile() or first.name != MANIFEST_FILENAME:
                got = first.name if first is not None else None
                raise ValueError(
                    f"Expected {MANIFEST_FILENAME} as first archive member, "
                    f"got {got!r}: {archive_path}"
                )
            manifest_fh = tar_file.extractfile(first)
            if manifest_fh is None:
                raise ValueError(f"Failed to read {MANIFEST_FILENAME} from archive: {archive_path}")
            manifest_bytes = manifest_fh.read()
            manifest, _ = manifest_mod.decode_manifest_with_sha256(
                manifest_bytes, expected_manifest_sha256=expected_norm
            )
            if SQLITE_FILENAME not in manifest.sha256:
                raise ValueError(
                    f"Bundle archive checksum verification failed: "
                    f"missing required manifest entry: {SQLITE_FILENAME}"
                )
            (staging / MANIFEST_FILENAME).write_bytes(manifest_bytes)
            seen: set[str] = set()
            while (member := tar_file.next()) is not None:
                if member.isdir() and member.name in (".", "./"):
                    continue
                rel_path = _normalize_archive_member(member.name)
                if rel_path is None:
                    raise ValueError(f"Archive member path escapes bundle archive: {member.name}")
                if member.isdir():
                    continue
                if not member.isfile():
                    raise ValueError(f"Unsupported archive member: {rel_path}")
                if rel_path in seen or rel_path == MANIFEST_FILENAME:
                    raise ValueError(f"Duplicate archive member: {rel_path}")
                if rel_path not in manifest.sha256:
                    raise ValueError(f"Unexpected archive member: {rel_path}")
                member_fh = tar_file.extractfile(member)
                if member_fh is None:
                    raise ValueError(f"Unreadable archive member: {rel_path}")
                dest = staging / rel_path
                dest.parent.mkdir(parents=True, exist_ok=True)
                hasher = hashlib.sha256()
                with dest.open("wb") as out_fh:
                    while chunk := member_fh.read(262_144):
                        out_fh.write(chunk)
                        hasher.update(chunk)
                actual = hasher.hexdigest()
                expected = manifest.sha256[rel_path]
                if actual != expected:
                    raise ValueError(
                        "Bundle archive checksum verification failed: "
                        f"sha256 mismatch for {rel_path}: expected {expected}, got {actual}"
                    )
                seen.add(rel_path)
        missing = [
            f"missing file: {rel_path}"
            for rel_path in sorted(manifest.sha256)
            if rel_path not in seen
        ]
        if missing:
            raise ValueError(
                f"Bundle archive checksum verification failed: {'; '.join(missing[:5])}"
            )
        replace_dir(staging, target_dir)
        return target_dir
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def inspect_archive(
    archive_path: str | Path,
    *,
    verify_checksums: bool = True,
    expected_manifest_sha256: str | None = None,
) -> ArchiveInspectReport:
    expected_norm = (
        manifest_mod.normalize_sha256(expected_manifest_sha256)
        if expected_manifest_sha256 is not None
        else None
    )
    resolved = Path(archive_path).resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"Bundle archive not found: {resolved}")
    archive_size = resolved.stat().st_size
    with (
        zstd.open(resolved, mode="rb") as zstd_file,
        tarfile.open(fileobj=zstd_file, mode="r|", bufsize=_TAR_BUFSIZE) as tar_file,
    ):
        first = tar_file.next()
        if first is None or not first.isfile() or first.name != MANIFEST_FILENAME:
            got = first.name if first is not None else None
            raise ValueError(
                f"Expected {MANIFEST_FILENAME} as first archive member, got {got!r}: {resolved}"
            )
        manifest_fh = tar_file.extractfile(first)
        if manifest_fh is None:
            raise ValueError(f"Failed to read {MANIFEST_FILENAME} from archive: {resolved}")
        manifest, manifest_sha256 = manifest_mod.decode_manifest_with_sha256(
            manifest_fh.read(), expected_manifest_sha256=expected_norm
        )
        schema_files = manifest_mod.manifest_schema_files(manifest)
        if not verify_checksums:
            return ArchiveInspectReport(
                archive_path=str(resolved),
                manifest=manifest,
                manifest_sha256=manifest_sha256,
                schema_files=schema_files,
                archive_size_bytes=archive_size,
                checksums_ok=None,
                checksum_errors=[],
            )
        errors: list[str] = []
        if SQLITE_FILENAME not in manifest.sha256:
            errors.append(f"missing required manifest entry: {SQLITE_FILENAME}")
        seen: set[str] = set()
        while (member := tar_file.next()) is not None:
            if member.isdir() and member.name in (".", "./"):
                continue
            rel_path = _normalize_archive_member(member.name)
            if rel_path is None:
                errors.append(f"path escapes bundle archive: {member.name}")
                continue
            if member.isdir():
                continue
            if not member.isfile():
                errors.append(f"unsupported archive member: {rel_path}")
                continue
            if rel_path in seen or rel_path == MANIFEST_FILENAME:
                errors.append(f"duplicate archive member: {rel_path}")
                continue
            seen.add(rel_path)
            if rel_path not in manifest.sha256:
                errors.append(f"unexpected file: {rel_path}")
                continue
            member_fh = tar_file.extractfile(member)
            if member_fh is None:
                errors.append(f"unreadable archive member: {rel_path}")
                continue
            hasher = hashlib.sha256()
            while chunk := member_fh.read(262_144):
                hasher.update(chunk)
            actual = hasher.hexdigest()
            expected = manifest.sha256[rel_path]
            if actual != expected:
                errors.append(f"sha256 mismatch for {rel_path}: expected {expected}, got {actual}")
        errors.extend(
            f"missing file: {rel_path}"
            for rel_path in sorted(manifest.sha256)
            if rel_path not in seen
        )
    return ArchiveInspectReport(
        archive_path=str(resolved),
        manifest=manifest,
        manifest_sha256=manifest_sha256,
        schema_files=schema_files,
        archive_size_bytes=archive_size,
        checksums_ok=not errors,
        checksum_errors=errors,
    )
