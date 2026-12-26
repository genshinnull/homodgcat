from __future__ import annotations

import contextlib
import urllib.request as urlreq
from collections.abc import Callable
from http.client import HTTPMessage
from pathlib import Path
from typing import IO, override
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

import msgspec

from homodgcat.bundle import archive as arc
from homodgcat.bundle import manifest as mf
from homodgcat.bundle.models import DEFAULT_BUNDLE_URL, BundleInspectReport
from homodgcat.core.codec import staging_path
from homodgcat.core.types import is_ascii_int

_DEFAULT_TIMEOUT = 60.0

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


def _validate_url(url: str) -> str:
    s = url.strip()
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in s):
        raise ValueError(f"Unsupported bundle download URL (invalid characters): {url!r}")
    if (p := urlsplit(s)).scheme.lower() not in ("http", "https") or not p.netloc:
        raise ValueError(f"Unsupported bundle download URL (expected http/https): {url!r}")
    return s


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
        v = _validate_url(newurl)
        if req.full_url.lower().startswith("https:") and not v.lower().startswith("https:"):
            raise URLError(f"Refusing insecure redirect from HTTPS to HTTP: {v!r}")
        return super().redirect_request(req, fp, code, msg, headers, v)


_HANDLERS = (
    urlreq.HTTPHandler,
    urlreq.HTTPSHandler,
    _SafeRedirectHandler,
    urlreq.HTTPErrorProcessor,
    urlreq.HTTPDefaultErrorHandler,
)


def fetch_bundle(
    target_dir: str | Path,
    *,
    url: str = DEFAULT_BUNDLE_URL,
    expected_manifest_sha256: str | None = None,
    overwrite: bool = False,
    force: bool = False,
    keep_archive_path: str | Path | None = None,
    timeout: float = _DEFAULT_TIMEOUT,
    on_download_start: Callable[[], None] | None = None,
    on_progress: DownloadProgressCallback | None = None,
) -> FetchResult:
    resolved_url = _validate_url(url)
    exp = mf.normalize_optional_sha256(expected_manifest_sha256)
    target = arc.resolve_target_path(target_dir)
    keep = Path(keep_archive_path).resolve() if keep_archive_path is not None else None
    if keep is not None:
        msg = "Keep-archive path cannot be inside or equal to target directory"
        arc.ensure_outside_dir(target, keep, msg)
        if keep.is_dir():
            raise IsADirectoryError(f"Keep-archive path is a directory: {keep}")
    report: BundleInspectReport | None = None
    if not force and exp and keep is None and target.is_dir() and not target.is_symlink():
        with contextlib.suppress(OSError, ValueError, msgspec.ValidationError, msgspec.DecodeError):
            cand = mf.inspect_bundle(
                target, verify_checksums=True, include_counts=False, expected_manifest_sha256=exp
            )
            if cand.checksums_ok is True:
                report = cand
    downloaded, saved_arc, saved_sz = False, None, None
    if report is None:
        if not overwrite and not force and (target.exists() or target.is_symlink()):
            raise FileExistsError(
                f"Target directory already exists: {target} (pass --overwrite to replace)"
            )
        anchor = keep or target
        anchor.parent.mkdir(parents=True, exist_ok=True)
        staged = staging_path(anchor, "fetch.tar.zst")
        try:
            if on_download_start is not None:
                on_download_start()
            opener = urlreq.OpenerDirector()
            for cls in _HANDLERS:
                opener.add_handler(cls())
            req, got = urlreq.Request(resolved_url, headers={"User-Agent": "homodgcat"}), 0
            try:
                with opener.open(req, timeout=timeout) as resp, staged.open("wb") as out:
                    cl = resp.headers.get("Content-Length")
                    total = int(s) if cl is not None and is_ascii_int(s := cl.strip()) else None
                    while chunk := resp.read(262_144):
                        out.write(chunk)
                        got += len(chunk)
                        if on_progress is not None:
                            on_progress(got, total)
                    if total is not None and got != total:
                        raise EOFError(
                            f"Incomplete download from {resolved_url}: expected {total}, got {got}"
                        )
            except HTTPError as exc:
                exc.close()
                raise
            target = arc.unpack_bundle(
                staged, target, overwrite=overwrite or force, expected_manifest_sha256=exp
            )
            report = mf.inspect_bundle(
                target, verify_checksums=False, include_counts=False, expected_manifest_sha256=exp
            )
            if keep is not None:
                keep.parent.mkdir(parents=True, exist_ok=True)
                staged.replace(keep)
                saved_arc, saved_sz = str(keep), got
            else:
                staged.unlink(missing_ok=True)
            downloaded = True
        except BaseException:
            arc.remove_path(staged)
            raise
    return FetchResult(
        url=resolved_url,
        target_dir=str(target),
        manifest_sha256=report.manifest_sha256,
        latest_rel=report.manifest.latest_rel,
        latest_beta=report.manifest.latest_beta,
        schema_files=report.schema_files,
        files_verified=len(report.manifest.sha256),
        total_size_bytes=report.total_size_bytes,
        downloaded=downloaded,
        archive_path=saved_arc,
        archive_size_bytes=saved_sz,
    )
