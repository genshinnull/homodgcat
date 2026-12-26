from __future__ import annotations

import urllib.request as urlreq
from collections.abc import Callable
from http.client import HTTPMessage
from pathlib import Path
from typing import IO, override
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

import msgspec

from homodgcat.bundle import archive as archive_mod
from homodgcat.bundle import manifest as manifest_mod
from homodgcat.bundle.models import DEFAULT_BUNDLE_URL, BundleInspectReport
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


class _SafeRedirectHandler(urlreq.HTTPRedirectHandler):
    @override
    def redirect_request(
        self,
        req: urlreq.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> urlreq.Request | None:
        validated = _validate_download_url(newurl)
        if (
            urlsplit(req.full_url).scheme.lower() == "https"
            and urlsplit(validated).scheme.lower() != "https"
        ):
            raise URLError(f"Refusing insecure redirect from HTTPS to HTTP: {validated!r}")
        return super().redirect_request(req, fp, code, msg, headers, validated)


def _download_to_file(
    url: str,
    dest_path: Path,
    *,
    timeout: float = _DEFAULT_TIMEOUT_SECONDS,
    on_progress: DownloadProgressCallback | None = None,
) -> int:
    opener = urlreq.OpenerDirector()
    for handler in (
        urlreq.HTTPHandler(),
        urlreq.HTTPSHandler(),
        _SafeRedirectHandler(),
        urlreq.HTTPErrorProcessor(),
        urlreq.HTTPDefaultErrorHandler(),
    ):
        opener.add_handler(handler)
    downloaded = 0
    try:
        with (
            opener.open(
                urlreq.Request(url, headers={"User-Agent": "homodgcat"}), timeout=timeout
            ) as resp,
            dest_path.open("wb") as out_fh,
        ):
            raw_len = resp.headers.get("Content-Length")
            total = (
                int(s)
                if raw_len is not None and (s := raw_len.strip()).isascii() and s.isdigit()
                else None
            )
            while chunk := resp.read(_DOWNLOAD_CHUNK_BYTES):
                out_fh.write(chunk)
                downloaded += len(chunk)
                if on_progress is not None:
                    on_progress(downloaded, total)
            if total is not None and downloaded != total:
                raise EOFError(
                    f"Incomplete download from {url}: expected {total}, got {downloaded}"
                )
    except HTTPError as exc:
        exc.close()
        raise
    return downloaded


def _result_from_report(
    url: str,
    target_dir: Path,
    report: BundleInspectReport,
    *,
    downloaded: bool,
    archive_path: str | None = None,
    archive_size_bytes: int | None = None,
) -> FetchResult:
    return FetchResult(
        url=url,
        target_dir=str(target_dir),
        manifest_sha256=report.manifest_sha256,
        latest_rel=report.manifest.latest_rel,
        latest_beta=report.manifest.latest_beta,
        schema_files=report.schema_files,
        files_verified=len(report.manifest.sha256),
        total_size_bytes=report.total_size_bytes,
        downloaded=downloaded,
        archive_path=archive_path,
        archive_size_bytes=archive_size_bytes,
    )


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
    expected_norm = manifest_mod.normalize_optional_sha256(expected_manifest_sha256)
    resolved_target = archive_mod.resolve_target_path(target_dir)
    resolved_archive = Path(keep_archive_path).resolve() if keep_archive_path is not None else None
    if resolved_archive is not None:
        if resolved_archive == resolved_target or resolved_archive.is_relative_to(resolved_target):
            raise ValueError(
                "Keep-archive path cannot be inside or equal to target directory: "
                f"{resolved_archive}"
            )
        if resolved_archive.is_dir():
            raise IsADirectoryError(f"Keep-archive path is a directory: {resolved_archive}")
    if resolved_target.exists() or resolved_target.is_symlink():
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
                return _result_from_report(
                    resolved_url, resolved_target, existing, downloaded=False
                )
        if not overwrite and not force:
            raise FileExistsError(
                f"Target directory already exists: {resolved_target} (pass --overwrite to replace)"
            )
    stage_anchor = resolved_archive or resolved_target
    stage_anchor.parent.mkdir(parents=True, exist_ok=True)
    staged_archive = staging_path(stage_anchor, "fetch.tar.zst")
    try:
        if on_download_start is not None:
            on_download_start()
        archive_size = _download_to_file(
            resolved_url, staged_archive, timeout=timeout, on_progress=on_progress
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
        saved_archive: str | None = None
        if resolved_archive is not None:
            resolved_archive.parent.mkdir(parents=True, exist_ok=True)
            staged_archive.replace(resolved_archive)
            saved_archive = str(resolved_archive)
        else:
            staged_archive.unlink(missing_ok=True)
        return _result_from_report(
            resolved_url,
            extracted_dir,
            report,
            downloaded=True,
            archive_path=saved_archive,
            archive_size_bytes=archive_size if saved_archive is not None else None,
        )
    except BaseException:
        archive_mod.remove_path(staged_archive)
        raise
