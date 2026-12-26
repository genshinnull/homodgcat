from __future__ import annotations

import contextlib
import hashlib
import posixpath
import shutil
import tarfile
from compression import zstd
from pathlib import Path

from homodgcat.bundle import manifest as manifest_mod
from homodgcat.bundle import models as bm
from homodgcat.core.codec import staging_path
from homodgcat.core.resources import resolve_build_concurrency

_TAR_BUFSIZE = 1024 * 1024


def remove_path(path: Path) -> None:
    if path.is_symlink() or not path.is_dir():
        path.unlink(missing_ok=True)
    else:
        shutil.rmtree(path, ignore_errors=True)


def resolve_target_path(path: str | Path) -> Path:
    raw = Path(path)
    return raw.parent.resolve() / raw.name if raw.is_symlink() else raw.resolve()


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
    remove_path(backup)


def _normalize_tarinfo(info: tarfile.TarInfo) -> tarfile.TarInfo:
    info.uid = info.gid = info.mtime = 0
    info.uname = info.gname = ""
    info.mode = 0o755 if info.isdir() else 0o644
    info.pax_headers = {}
    return info


def _ensure_outside_bundle(bundle_dir: Path, archive_path: Path) -> None:
    if archive_path == bundle_dir or archive_path.is_relative_to(bundle_dir):
        raise ValueError(f"Archive path cannot be inside bundle directory: {archive_path}")


def stage_bundle_archive(
    bundle_dir: str | Path,
    archive_path: str | Path,
    *,
    level: int = 9,
    nb_workers: int | None = None,
) -> Path:
    resolved_bundle, resolved_archive = Path(bundle_dir).resolve(), Path(archive_path).resolve()
    _ensure_outside_bundle(resolved_bundle, resolved_archive)
    if not all(
        (resolved_bundle / fn).is_file() for fn in (bm.SQLITE_FILENAME, bm.MANIFEST_FILENAME)
    ):
        raise FileNotFoundError(
            f"Bundle missing {bm.SQLITE_FILENAME} or {bm.MANIFEST_FILENAME}: {resolved_bundle}"
        )
    manifest_mod.read_manifest_with_sha256(resolved_bundle)
    out_path = Path(archive_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    staged_path = staging_path(out_path)
    members = [
        (bm.MANIFEST_FILENAME, resolved_bundle / bm.MANIFEST_FILENAME),
        *manifest_mod.iter_bundle_data_files(resolved_bundle),
    ]
    for arcname, file_path in members:
        if file_path.is_symlink() or file_path.resolve() != file_path:
            raise ValueError(f"Symlink not allowed in bundle: {arcname}")
    if nb_workers is not None and nb_workers < 0:
        raise ValueError("nb_workers must be >= 0")
    try:
        max_workers = max(0, zstd.CompressionParameter.nb_workers.bounds()[1])
    except zstd.ZstdError:
        max_workers = 0
    workers = min(
        resolve_build_concurrency().archive_workers if nb_workers is None else nb_workers,
        max_workers,
    )
    options: dict[int, int] = {zstd.CompressionParameter.compression_level: level}
    if workers > 1:
        options[zstd.CompressionParameter.nb_workers] = workers

    def _write_tar(opts: dict[int, int]) -> None:
        with (
            zstd.open(staged_path, mode="wb", options=opts) as zf,
            tarfile.open(
                fileobj=zf, mode="w|", bufsize=_TAR_BUFSIZE, format=tarfile.PAX_FORMAT
            ) as tf,
        ):
            for arcname, file_path in members:
                tf.add(file_path, arcname=arcname, recursive=False, filter=_normalize_tarinfo)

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
    resolved_bundle, resolved_archive = Path(bundle_dir).resolve(), Path(archive_path).resolve()
    _ensure_outside_bundle(resolved_bundle, resolved_archive)
    if verify_checksums:
        bundle_manifest, _ = manifest_mod.read_manifest_with_sha256(resolved_bundle)
        if errors := manifest_mod.verify_bundle_checksums(resolved_bundle, bundle_manifest):
            raise ValueError(f"Bundle checksum verification failed: {'; '.join(errors[:5])}")
    staged = stage_bundle_archive(
        resolved_bundle, resolved_archive, level=level, nb_workers=nb_workers
    )
    try:
        staged.replace(resolved_archive)
    except BaseException:
        staged.unlink(missing_ok=True)
        raise
    return resolved_archive


def _normalize_archive_member(name: str) -> str | None:
    if (
        not name
        or "\x00" in name
        or name.startswith("/")
        or "\\" in name
        or ".." in name.split("/")
    ):
        return None
    norm = posixpath.normpath(name)
    return None if norm in ("", ".", "..") or norm.startswith("../") else norm


def _prepare_archive_input(
    archive_path: str | Path, expected_manifest_sha256: str | None
) -> tuple[Path, str | None]:
    expected_norm = manifest_mod.normalize_optional_sha256(expected_manifest_sha256)
    resolved = Path(archive_path).resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"Bundle archive not found: {resolved}")
    return resolved, expected_norm


def _scan_archive(
    resolved: Path,
    *,
    extract_dir: Path | None,
    verify_checksums: bool,
    expected_norm: str | None,
) -> tuple[bm.Manifest, str, list[str]]:
    errors: list[str] = []

    def _fail(msg: str, *, checksum: bool = False) -> None:
        if extract_dir is not None:
            prefix = "Bundle archive checksum verification failed: " if checksum else ""
            raise ValueError(f"{prefix}{msg}")
        errors.append(msg)

    with (
        zstd.open(resolved, mode="rb") as zf,
        tarfile.open(fileobj=zf, mode="r|", bufsize=_TAR_BUFSIZE) as tf,
    ):
        first = tf.next()
        if first is None or not first.isfile() or first.name != bm.MANIFEST_FILENAME:
            got = first.name if first is not None else None
            raise ValueError(
                f"Expected {bm.MANIFEST_FILENAME} as first archive member, got {got!r}: {resolved}"
            )
        if (manifest_fh := tf.extractfile(first)) is None:
            raise ValueError(f"Failed to read {bm.MANIFEST_FILENAME} from archive: {resolved}")
        manifest_bytes = manifest_fh.read()
        manifest, manifest_sha256 = manifest_mod.decode_manifest_with_sha256(
            manifest_bytes, expected_manifest_sha256=expected_norm
        )
        if not verify_checksums:
            return manifest, manifest_sha256, errors
        if bm.SQLITE_FILENAME not in manifest.sha256:
            _fail(f"missing required manifest entry: {bm.SQLITE_FILENAME}", checksum=True)
        if extract_dir is not None:
            (extract_dir / bm.MANIFEST_FILENAME).write_bytes(manifest_bytes)
        seen: set[str] = set()
        while (member := tf.next()) is not None:
            if member.isdir() and member.name in (".", "./"):
                continue
            if (rel_path := _normalize_archive_member(member.name)) is None:
                _fail(f"path escapes bundle archive: {member.name}")
                continue
            if member.isdir():
                continue
            if not member.isfile():
                _fail(f"Unsupported archive member: {rel_path}")
            elif rel_path in seen or rel_path == bm.MANIFEST_FILENAME:
                _fail(f"Duplicate archive member: {rel_path}")
            else:
                seen.add(rel_path)
                if rel_path not in manifest.sha256:
                    _fail(f"Unexpected archive member: {rel_path}")
                elif (member_fh := tf.extractfile(member)) is None:
                    _fail(f"Unreadable archive member: {rel_path}")
                else:
                    hasher = hashlib.sha256()
                    with contextlib.ExitStack() as stack:
                        out_fh = None
                        if extract_dir is not None:
                            dest = extract_dir / rel_path
                            dest.parent.mkdir(parents=True, exist_ok=True)
                            out_fh = stack.enter_context(dest.open("wb"))
                        while chunk := member_fh.read(262_144):
                            if out_fh is not None:
                                out_fh.write(chunk)
                            hasher.update(chunk)
                    actual, expected = hasher.hexdigest(), manifest.sha256[rel_path]
                    if actual != expected:
                        _fail(
                            f"sha256 mismatch for {rel_path}: expected {expected}, got {actual}",
                            checksum=True,
                        )
    if missing := [f"missing file: {p}" for p in sorted(manifest.sha256) if p not in seen]:
        if extract_dir is not None:
            raise ValueError(
                f"Bundle archive checksum verification failed: {'; '.join(missing[:5])}"
            )
        errors.extend(missing)
    return manifest, manifest_sha256, errors


def unpack_bundle(
    archive_path: str | Path,
    target_dir: str | Path,
    *,
    overwrite: bool = False,
    expected_manifest_sha256: str | None = None,
) -> Path:
    resolved_archive, expected_norm = _prepare_archive_input(archive_path, expected_manifest_sha256)
    resolved_target = resolve_target_path(target_dir)
    if (resolved_target.exists() or resolved_target.is_symlink()) and not overwrite:
        raise FileExistsError(f"Target directory already exists: {resolved_target}")
    resolved_target.parent.mkdir(parents=True, exist_ok=True)
    staging = staging_path(resolved_target, "unpack")
    staging.mkdir(parents=True, exist_ok=False)
    try:
        _scan_archive(
            resolved_archive,
            extract_dir=staging,
            verify_checksums=True,
            expected_norm=expected_norm,
        )
        replace_dir(staging, resolved_target)
        return resolved_target
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def inspect_archive(
    archive_path: str | Path,
    *,
    verify_checksums: bool = True,
    expected_manifest_sha256: str | None = None,
) -> bm.ArchiveInspectReport:
    resolved, expected_norm = _prepare_archive_input(archive_path, expected_manifest_sha256)
    manifest, manifest_sha256, errors = _scan_archive(
        resolved, extract_dir=None, verify_checksums=verify_checksums, expected_norm=expected_norm
    )
    return bm.ArchiveInspectReport(
        archive_path=str(resolved),
        manifest=manifest,
        manifest_sha256=manifest_sha256,
        schema_files=manifest_mod.manifest_schema_files(manifest),
        archive_size_bytes=resolved.stat().st_size,
        checksums_ok=(not errors) if verify_checksums else None,
        checksum_errors=errors,
    )
