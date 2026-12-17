from __future__ import annotations

import shutil
from collections.abc import Callable
from http.client import HTTPMessage
from pathlib import Path
from typing import IO, override
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import (
    HTTPDefaultErrorHandler,
    HTTPErrorProcessor,
    HTTPHandler,
    HTTPRedirectHandler,
    HTTPSHandler,
    OpenerDirector,
    Request,
)

import msgspec

from homodgcat.bundle import archive as archive_mod
from homodgcat.bundle import manifest as manifest_mod
from homodgcat.bundle.models import DEFAULT_BUNDLE_URL
from homodgcat.core.codec import staging_path

_DOWNLOAD_CHUNK_BYTES = 262_144
_DEFAULT_TIMEOUT_SECONDS = 60.0
_ALLOWED_SCHEMES: frozenset[str] = frozenset({"http", "https"})

type DownloadProgressCallback = Callable[[int, int | None], None]


class FetchResult(msgspec.Struct, frozen=True, kw_only=True):
    url: str
    target_dir: str
    manifest_sha256: str
    latest_rel: str | None
    latest_beta: str | None
    schema_files: list[str] = msgspec.field(default_factory=list)
    files_verified: int
    total_size_bytes: int
    downloaded: bool
    archive_path: str | None = None
    archive_size_bytes: int | None = None


def _validate_download_url(url: str) -> str:
    cleaned = url.strip()
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError(f"Unsupported bundle download URL (invalid characters): {url!r}")
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() not in _ALLOWED_SCHEMES or not parsed.netloc:
        raise ValueError(f"Unsupported bundle download URL (expected http/https): {url!r}")
    return cleaned


class _SafeRedirectHandler(HTTPRedirectHandler):
    @override
    def redirect_request(
        self,
        req: Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> Request | None:
        validated = _validate_download_url(newurl)
        old_scheme = urlsplit(req.full_url).scheme.lower()
        new_scheme = urlsplit(validated).scheme.lower()
        if old_scheme == "https" and new_scheme != "https":
            raise URLError(f"Refusing insecure redirect from HTTPS to HTTP: {validated!r}")
        return super().redirect_request(req, fp, code, msg, headers, validated)


def _build_url_opener() -> OpenerDirector:
    opener = OpenerDirector()
    for handler in (
        HTTPHandler(),
        HTTPSHandler(),
        _SafeRedirectHandler(),
        HTTPErrorProcessor(),
        HTTPDefaultErrorHandler(),
    ):
        opener.add_handler(handler)
    return opener


def _parse_content_length(raw: str | None) -> int | None:
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned or not cleaned.isascii() or not cleaned.isdigit():
        return None
    return int(cleaned)


def _download_to_file(
    url: str,
    dest_path: Path,
    *,
    timeout: float = _DEFAULT_TIMEOUT_SECONDS,
    on_progress: DownloadProgressCallback | None = None,
) -> int:
    request = Request(url, headers={"User-Agent": "homodgcat"})
    downloaded = 0
    opener = _build_url_opener()
    try:
        with opener.open(request, timeout=timeout) as response, dest_path.open("wb") as out_fh:
            total_bytes = _parse_content_length(response.headers.get("Content-Length"))
            while chunk := response.read(_DOWNLOAD_CHUNK_BYTES):
                out_fh.write(chunk)
                downloaded += len(chunk)
                if on_progress is not None:
                    on_progress(downloaded, total_bytes)
            if total_bytes is not None and downloaded != total_bytes:
                raise EOFError(
                    f"Incomplete download from {url}: "
                    f"expected {total_bytes} bytes, got {downloaded}"
                )
    except HTTPError as exc:
        exc.close()
        raise
    return downloaded


def fetch_bundle(
    target_dir: str | Path,
    *,
    url: str = DEFAULT_BUNDLE_URL,
    expected_manifest_sha256: str | None = None,
    overwrite: bool = False,
    force: bool = False,
    keep_archive_path: str | Path | None = None,
    timeout: float = _DEFAULT_TIMEOUT_SECONDS,
    on_download_start: Callable[[], None] | None = None,
    on_progress: DownloadProgressCallback | None = None,
) -> FetchResult:
    resolved_url = _validate_download_url(url)
    expected_norm = (
        manifest_mod.normalize_sha256(expected_manifest_sha256)
        if expected_manifest_sha256 is not None
        else None
    )
    raw_target = Path(target_dir)
    resolved_target = (
        raw_target.parent.resolve() / raw_target.name
        if raw_target.is_symlink()
        else raw_target.resolve()
    )
    resolved_archive = Path(keep_archive_path).resolve() if keep_archive_path is not None else None
    if resolved_archive is not None:
        if resolved_archive == resolved_target or resolved_archive.is_relative_to(resolved_target):
            raise ValueError(
                f"Keep-archive path cannot be inside or equal to target directory: "
                f"{resolved_archive}"
            )
        if resolved_archive.is_dir():
            raise IsADirectoryError(f"Keep-archive path is a directory: {resolved_archive}")

    target_exists = resolved_target.exists() or resolved_target.is_symlink()
    if target_exists:
        if (
            not force
            and expected_norm is not None
            and resolved_archive is None
            and resolved_target.is_dir()
            and not resolved_target.is_symlink()
        ):
            try:
                existing = manifest_mod.inspect_bundle(
                    resolved_target,
                    verify_checksums=True,
                    include_counts=False,
                    expected_manifest_sha256=expected_norm,
                )
            except OSError, ValueError, msgspec.ValidationError, msgspec.DecodeError:
                existing = None
            if existing is not None and existing.checksums_ok is True:
                return FetchResult(
                    url=resolved_url,
                    target_dir=str(resolved_target),
                    manifest_sha256=existing.manifest_sha256,
                    latest_rel=existing.manifest.latest_rel,
                    latest_beta=existing.manifest.latest_beta,
                    schema_files=existing.schema_files,
                    files_verified=len(existing.manifest.sha256),
                    total_size_bytes=existing.total_size_bytes,
                    downloaded=False,
                )
        if not overwrite and not force:
            raise FileExistsError(
                f"Target directory already exists: {resolved_target} (pass --overwrite to replace)"
            )

    stage_anchor = resolved_archive if resolved_archive is not None else resolved_target
    stage_anchor.parent.mkdir(parents=True, exist_ok=True)
    staged_archive = staging_path(stage_anchor, "fetch.tar.zst")
    try:
        if on_download_start is not None:
            on_download_start()
        archive_size = _download_to_file(
            resolved_url,
            staged_archive,
            timeout=timeout,
            on_progress=on_progress,
        )
        extracted_dir = archive_mod.unpack_bundle(
            staged_archive,
            resolved_target,
            overwrite=overwrite or force,
            expected_manifest_sha256=expected_norm,
        )
        report = manifest_mod.inspect_bundle(
            extracted_dir,
            verify_checksums=False,
            include_counts=False,
            expected_manifest_sha256=expected_norm,
        )
        saved_archive_str: str | None = None
        if resolved_archive is not None:
            resolved_archive.parent.mkdir(parents=True, exist_ok=True)
            staged_archive.replace(resolved_archive)
            saved_archive_str = str(resolved_archive)
        else:
            staged_archive.unlink(missing_ok=True)
        return FetchResult(
            url=resolved_url,
            target_dir=str(extracted_dir),
            manifest_sha256=report.manifest_sha256,
            latest_rel=report.manifest.latest_rel,
            latest_beta=report.manifest.latest_beta,
            schema_files=report.schema_files,
            files_verified=len(report.manifest.sha256),
            total_size_bytes=report.total_size_bytes,
            downloaded=True,
            archive_path=saved_archive_str,
            archive_size_bytes=archive_size if saved_archive_str is not None else None,
        )
    except BaseException:
        if staged_archive.is_dir():
            shutil.rmtree(staged_archive, ignore_errors=True)
        else:
            staged_archive.unlink(missing_ok=True)
        raise
