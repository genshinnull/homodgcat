from __future__ import annotations

import shutil
import tarfile
from compression import zstd
from pathlib import Path

from homodgcat.bundle import manifest as manifest_mod
from homodgcat.bundle.models import MANIFEST_FILENAME, SQLITE_FILENAME
from homodgcat.core.codec import staging_path
from homodgcat.core.resources import resolve_build_concurrency

_TAR_BUFSIZE = 1024 * 1024


def replace_dir(staging_dir: Path, target_dir: Path) -> None:
    if not target_dir.exists():
        staging_dir.replace(target_dir)
        return
    backup = staging_path(target_dir, "old")
    target_dir.replace(backup)
    try:
        staging_dir.replace(target_dir)
    except BaseException:
        backup.replace(target_dir)
        raise
    shutil.rmtree(backup, ignore_errors=True)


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
    if (
        not (bundle_dir / SQLITE_FILENAME).is_file()
        or not (bundle_dir / MANIFEST_FILENAME).is_file()
    ):
        raise FileNotFoundError(
            f"Bundle missing {SQLITE_FILENAME} or {MANIFEST_FILENAME}: {bundle_dir}"
        )
    archive_path = Path(archive_path)
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    staged_path = staging_path(archive_path)
    members = [
        (MANIFEST_FILENAME, bundle_dir / MANIFEST_FILENAME),
        *manifest_mod.iter_bundle_data_files(bundle_dir),
    ]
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
    target_dir = Path(target_dir).resolve()
    if target_dir.exists() and not overwrite:
        raise FileExistsError(f"Target directory already exists: {target_dir}")
    target_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = staging_path(target_dir, "unpack")
    staging.mkdir(parents=True, exist_ok=False)
    try:
        with (
            zstd.open(archive_path, mode="rb") as zstd_file,
            tarfile.open(fileobj=zstd_file, mode="r|", bufsize=_TAR_BUFSIZE) as tar_file,
        ):
            tar_file.extractall(path=staging, filter="data")
        if not (staging / MANIFEST_FILENAME).is_file() or not (staging / SQLITE_FILENAME).is_file():
            raise ValueError(
                f"Archive missing {MANIFEST_FILENAME} or {SQLITE_FILENAME}: {archive_path}"
            )
        manifest, _ = manifest_mod.read_manifest_with_sha256(
            staging, expected_manifest_sha256=expected_norm
        )
        if errors := manifest_mod.verify_bundle_checksums(staging, manifest):
            raise ValueError(
                f"Bundle archive checksum verification failed: {'; '.join(errors[:5])}"
            )
        replace_dir(staging, target_dir)
        return target_dir
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
