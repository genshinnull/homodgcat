from __future__ import annotations

import contextlib
import hashlib
import posixpath
import shutil
import tarfile
from compression import zstd
from pathlib import Path

from homodgcat.bundle import manifest as mf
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


def ensure_outside_dir(root: Path, target: Path, msg: str) -> None:
    if target == root or target.is_relative_to(root):
        raise ValueError(f"{msg}: {target}")


def replace_dir(staging_dir: Path, target_dir: Path) -> None:
    if not target_dir.exists() and not target_dir.is_symlink():
        staging_dir.replace(target_dir)
        return
    target_dir.replace(backup := staging_path(target_dir, "old"))
    try:
        staging_dir.replace(target_dir)
    except BaseException:
        backup.replace(target_dir)
        raise
    remove_path(backup)


def _normalize_tarinfo(info: tarfile.TarInfo) -> tarfile.TarInfo:
    info.uid = info.gid = info.mtime = 0
    info.uname = info.gname = ""
    info.mode, info.pax_headers = 0o755 if info.isdir() else 0o644, {}
    return info


def stage_bundle_archive(
    bundle_dir: str | Path,
    archive_path: str | Path,
    *,
    level: int = 9,
    nb_workers: int | None = None,
) -> Path:
    out = Path(archive_path)
    bundle, archive = Path(bundle_dir).resolve(), out.resolve()
    ensure_outside_dir(bundle, archive, "Archive path cannot be inside bundle directory")
    if not (bundle / bm.SQLITE_FILENAME).is_file():
        raise FileNotFoundError(f"Bundle missing {bm.SQLITE_FILENAME}: {bundle}")
    mf.read_manifest_with_sha256(bundle)
    out.parent.mkdir(parents=True, exist_ok=True)
    staged, mfn = staging_path(out), bm.MANIFEST_FILENAME
    members = [(mfn, bundle / mfn), *mf.iter_bundle_data_files(bundle)]
    if bad := next((a for a, fp in members if fp.is_symlink() or fp.resolve() != fp), None):
        raise ValueError(f"Symlink not allowed in bundle: {bad}")
    if nb_workers is not None and nb_workers < 0:
        raise ValueError("nb_workers must be >= 0")
    cp = zstd.CompressionParameter
    opts: dict[int, int] = {cp.compression_level: level}
    req_w = resolve_build_concurrency().archive_workers if nb_workers is None else nb_workers
    with contextlib.suppress(zstd.ZstdError):
        if (w := min(req_w, cp.nb_workers.bounds()[1])) > 1:
            opts[cp.nb_workers] = w
    fmt = tarfile.PAX_FORMAT
    try:
        while True:
            try:
                with (
                    zstd.open(staged, mode="wb", options=opts) as zf,
                    tarfile.open(fileobj=zf, mode="w|", bufsize=_TAR_BUFSIZE, format=fmt) as tf,
                ):
                    for arcname, fp in members:
                        tf.add(fp, arcname=arcname, recursive=False, filter=_normalize_tarinfo)
                return staged
            except zstd.ZstdError, ValueError:
                if opts.pop(cp.nb_workers, None) is None:
                    raise
    except BaseException:
        staged.unlink(missing_ok=True)
        raise


def pack_bundle(
    bundle_dir: str | Path,
    archive_path: str | Path,
    *,
    level: int = 9,
    nb_workers: int | None = None,
    verify_checksums: bool = False,
) -> Path:
    bundle, archive = Path(bundle_dir).resolve(), Path(archive_path).resolve()
    ensure_outside_dir(bundle, archive, "Archive path cannot be inside bundle directory")
    if verify_checksums and (
        errs := mf.verify_bundle_checksums(bundle, mf.read_manifest_with_sha256(bundle)[0])
    ):
        raise ValueError(f"Bundle checksum verification failed: {'; '.join(errs[:5])}")
    staged = stage_bundle_archive(bundle, archive, level=level, nb_workers=nb_workers)
    try:
        return staged.replace(archive)
    except BaseException:
        staged.unlink(missing_ok=True)
        raise


def _scan_archive(
    resolved: Path, extract_dir: Path | None, verify_checksums: bool, expected_norm: str | None
) -> tuple[bm.Manifest, str, list[str]]:
    errors, mfn = list[str](), bm.MANIFEST_FILENAME

    def _fail(msg: str, *, checksum: bool = False) -> None:
        if extract_dir is not None:
            pfx = "Bundle archive checksum verification failed: " if checksum else ""
            raise ValueError(f"{pfx}{msg}")
        errors.append(msg)

    with (
        zstd.open(resolved, mode="rb") as zf,
        tarfile.open(fileobj=zf, mode="r|", bufsize=_TAR_BUFSIZE) as tf,
    ):
        first = tf.next()
        if first is None or not first.isfile() or first.name != mfn:
            got = first.name if first else None
            raise ValueError(f"Expected {mfn} as first archive member, got {got!r}: {resolved}")
        if (mf_fh := tf.extractfile(first)) is None:
            raise ValueError(f"Failed to read {mfn} from archive: {resolved}")
        mf_bytes = mf_fh.read()
        manifest, mf_sha = mf.decode_manifest_with_sha256(
            mf_bytes, expected_manifest_sha256=expected_norm
        )
        if not verify_checksums:
            return manifest, mf_sha, errors
        sha_map = manifest.sha256
        if bm.SQLITE_FILENAME not in sha_map:
            _fail(f"missing required manifest entry: {bm.SQLITE_FILENAME}", checksum=True)
        if extract_dir is not None:
            (extract_dir / mfn).write_bytes(mf_bytes)
        seen: set[str] = set()
        while (m := tf.next()) is not None:
            nm = m.name
            if m.isdir() and nm in (".", "./"):
                continue
            bad = not nm or nm[0] == "/" or "\x00" in nm or "\\" in nm or ".." in nm.split("/")
            rel = "" if bad else posixpath.normpath(nm)
            if rel in ("", ".", "..") or rel.startswith("../"):
                _fail(f"path escapes bundle archive: {nm}")
            elif m.isdir():
                continue
            elif not m.isfile() or rel in seen or rel == mfn:
                _fail(f"{'Unsupported' if not m.isfile() else 'Duplicate'} archive member: {rel}")
            else:
                seen.add(rel)
                if rel not in sha_map or (fh := tf.extractfile(m)) is None:
                    kind = "Unexpected" if rel not in sha_map else "Unreadable"
                    _fail(f"{kind} archive member: {rel}")
                    continue
                dest = (extract_dir / rel) if extract_dir is not None else None
                if dest is not None:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                h = hashlib.sha256()
                with dest.open("wb") if dest is not None else contextlib.nullcontext() as out:
                    while chunk := fh.read(262_144):
                        if out is not None:
                            out.write(chunk)
                        h.update(chunk)
                if (act := h.hexdigest()) != (exp := sha_map[rel]):
                    _fail(f"sha256 mismatch for {rel}: expected {exp}, got {act}", checksum=True)
    if missing := [f"missing file: {p}" for p in sorted(sha_map) if p not in seen]:
        if extract_dir is not None:
            _fail("; ".join(missing[:5]), checksum=True)
        errors.extend(missing)
    return manifest, mf_sha, errors


def _open_archive_input(archive_path: str | Path, expected: str | None) -> tuple[Path, str | None]:
    exp = mf.normalize_optional_sha256(expected)
    if not (resolved := Path(archive_path).resolve()).is_file():
        raise FileNotFoundError(f"Bundle archive not found: {resolved}")
    return resolved, exp


def unpack_bundle(
    archive_path: str | Path,
    target_dir: str | Path,
    *,
    overwrite: bool = False,
    expected_manifest_sha256: str | None = None,
) -> Path:
    resolved, exp = _open_archive_input(archive_path, expected_manifest_sha256)
    target = resolve_target_path(target_dir)
    if (target.exists() or target.is_symlink()) and not overwrite:
        raise FileExistsError(f"Target directory already exists: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    (staging := staging_path(target, "unpack")).mkdir(parents=True, exist_ok=False)
    try:
        _scan_archive(resolved, staging, True, exp)
        replace_dir(staging, target)
        return target
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def inspect_archive(
    archive_path: str | Path,
    *,
    verify_checksums: bool = True,
    expected_manifest_sha256: str | None = None,
) -> bm.ArchiveInspectReport:
    resolved, exp = _open_archive_input(archive_path, expected_manifest_sha256)
    manifest, mf_sha, errs = _scan_archive(resolved, None, verify_checksums, exp)
    return bm.ArchiveInspectReport(
        archive_path=str(resolved),
        manifest=manifest,
        manifest_sha256=mf_sha,
        schema_files=mf.manifest_schema_files(manifest),
        archive_size_bytes=resolved.stat().st_size,
        checksums_ok=(not errs) if verify_checksums else None,
        checksum_errors=errs,
    )
