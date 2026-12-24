from __future__ import annotations

import hashlib
import logging
import operator
from array import array
from bisect import bisect_left
from collections.abc import Iterable
from compression import zstd
from dataclasses import dataclass
from http.client import HTTPException, HTTPMessage
from pathlib import Path
from typing import IO, Literal, override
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

import anyio
import msgspec

from homodgcat.web.models import VoiceConfigView
from homodgcat.web.settings import normalize_voice_url

VOICE_INDEX_FILENAME = "voice-index.tsv.zst"
LOCAL_VOICE_BASE_URL = "/_voice"
DEFAULT_VOICE_REFRESH_SECONDS = 900
DEFAULT_VOICE_FETCH_TIMEOUT_SECONDS = 8.0

_MAX_INDEX_COMPRESSED_BYTES = 32 * 1024 * 1024
_MAX_INDEX_DECOMPRESSED_BYTES = 128 * 1024 * 1024
_FETCH_CHUNK_BYTES = 65_536
_MAX_DISTINCT_REVS = 65_536
_HASH_DIGEST_SIZE = 8
_LOGGER = logging.getLogger(__name__)


class VoiceIndexMetadata(msgspec.Struct, frozen=True, kw_only=True):
    schema_version: int
    format: str
    ext: str
    mime_type: str
    languages: list[str]
    revision: str
    generated_at_utc: str


@dataclass(frozen=True, slots=True)
class VoiceSnapshot:
    index: VoiceIndex
    config: VoiceConfigView
    revision: str
    etag: str | None = None


class VoiceRefreshResult(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    status: Literal["loaded", "updated", "not_modified", "error"]
    revision: str | None = None
    etag: str | None = None


class ByteRange(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    start: int
    end: int


def _hash_stem(normalized_stem: str) -> int:
    digest = hashlib.blake2b(
        normalized_stem.encode("utf-8"),
        digest_size=_HASH_DIGEST_SIZE,
    ).digest()
    return int.from_bytes(digest, "big")


def _is_safe_segment(value: str) -> bool:
    if not value or value in {".", ".."} or value.startswith("."):
        return False
    return not any(ch in {"/", "\\", "\x00"} or ch.isspace() or ord(ch) < 32 for ch in value)


def _validate_metadata(metadata: VoiceIndexMetadata) -> None:
    if metadata.schema_version != 1:
        msg = f"Unsupported voice index schema_version: {metadata.schema_version}"
        raise ValueError(msg)
    if (
        not metadata.ext.startswith(".")
        or len(metadata.ext) < 2
        or any(ch in {"/", "\\", "\x00"} or ch.isspace() or ord(ch) < 32 for ch in metadata.ext)
        or ".." in metadata.ext
    ):
        msg = f"Invalid voice index ext: {metadata.ext!r}"
        raise ValueError(msg)
    if not metadata.mime_type.strip():
        msg = "Voice index mime_type must not be empty"
        raise ValueError(msg)
    if not metadata.revision.strip():
        msg = "Voice index revision must not be empty"
        raise ValueError(msg)
    if not metadata.languages:
        msg = "Voice index languages must not be empty"
        raise ValueError(msg)
    seen_langs: set[str] = set()
    for lang in metadata.languages:
        if not _is_safe_segment(lang):
            msg = f"Invalid language code in voice index: {lang!r}"
            raise ValueError(msg)
        if lang in seen_langs:
            msg = f"Duplicate language code in voice index: {lang!r}"
            raise ValueError(msg)
        seen_langs.add(lang)


def _decompress_bounded(raw_bytes: bytes, *, max_bytes: int) -> bytes:
    if len(raw_bytes) > _MAX_INDEX_COMPRESSED_BYTES:
        msg = f"Voice index compressed size exceeds limit ({len(raw_bytes)} bytes)"
        raise ValueError(msg)
    if not raw_bytes:
        msg = "Voice index payload is empty"
        raise ValueError(msg)
    chunks: list[bytes] = []
    total = 0
    remaining = raw_bytes
    while remaining:
        decompressor = zstd.ZstdDecompressor()
        out = decompressor.decompress(remaining, max_length=max_bytes - total + 1)
        total += len(out)
        if total > max_bytes:
            msg = f"Voice index decompressed size exceeds limit ({max_bytes} bytes)"
            raise ValueError(msg)
        chunks.append(out)
        if not decompressor.eof:
            msg = "Truncated or incomplete zstd voice index frame"
            raise zstd.ZstdError(msg)
        remaining = decompressor.unused_data
    return b"".join(chunks)


class VoiceIndex:
    __slots__ = (
        "_count",
        "_hashes",
        "_languages",
        "_metadata",
        "_num_langs",
        "_rev_codes",
        "_rev_table",
    )

    def __init__(
        self,
        metadata: VoiceIndexMetadata,
        *,
        hashes: array[int],
        rev_codes: array[int],
        rev_table: tuple[str, ...],
    ) -> None:
        self._metadata = metadata
        self._languages = tuple(metadata.languages)
        self._num_langs = len(self._languages)
        self._hashes = hashes
        self._rev_codes = rev_codes
        self._rev_table = rev_table
        self._count = len(hashes)

    @property
    def metadata(self) -> VoiceIndexMetadata:
        return self._metadata

    @property
    def revision(self) -> str:
        return self._metadata.revision

    @property
    def languages(self) -> tuple[str, ...]:
        return self._languages

    @property
    def ext(self) -> str:
        return self._metadata.ext

    @property
    def mime_type(self) -> str:
        return self._metadata.mime_type

    @property
    def stem_count(self) -> int:
        return self._count

    @property
    def memory_bytes(self) -> int:
        return (
            self._hashes.buffer_info()[1] * self._hashes.itemsize
            + self._rev_codes.buffer_info()[1] * self._rev_codes.itemsize
        )

    def to_config_view(self, base_url: str) -> VoiceConfigView:
        return VoiceConfigView(
            base_url=base_url,
            ext=self._metadata.ext,
            mime_type=self._metadata.mime_type,
            languages=list(self._languages),
        )

    def lookup(self, stem: str) -> dict[str, str] | None:
        if self._count == 0 or not stem:
            return None
        target = _hash_stem(stem.lower())
        pos = bisect_left(self._hashes, target)
        if pos >= self._count or self._hashes[pos] != target:
            return None
        base = pos * self._num_langs
        result: dict[str, str] = {}
        for lang_i, lang in enumerate(self._languages):
            rev_idx = self._rev_codes[base + lang_i]
            if rev_idx:
                result[lang] = self._rev_table[rev_idx]
        return result or None

    def resolve_stems(self, stems: Iterable[str]) -> dict[str, dict[str, str]]:
        if self._count == 0:
            return {}
        resolved: dict[str, dict[str, str]] = {}
        seen: set[str] = set()
        for raw_stem in stems:
            lower = raw_stem.lower()
            if not lower or lower in seen:
                continue
            seen.add(lower)
            langs = self.lookup(lower)
            if langs is not None:
                resolved[lower] = langs
        return resolved

    @classmethod
    def from_zst_bytes(cls, data: bytes) -> VoiceIndex:
        raw = _decompress_bounded(data, max_bytes=_MAX_INDEX_DECOMPRESSED_BYTES)
        text = raw.decode("utf-8")
        lines = text.splitlines()
        if len(lines) < 2 or not lines[0].startswith("# "):
            msg = "Malformed voice index: missing '# {...}' metadata header or TSV header"
            raise ValueError(msg)
        metadata = msgspec.json.decode(lines[0][2:].encode("utf-8"), type=VoiceIndexMetadata)
        _validate_metadata(metadata)
        expected_header = ["stem", *metadata.languages]
        actual_header = lines[1].split("\t")
        if actual_header != expected_header:
            msg = (
                f"Voice index TSV header mismatch: expected {expected_header!r}, "
                f"got {actual_header!r}"
            )
            raise ValueError(msg)
        num_langs = len(metadata.languages)
        rev_table: list[str] = [""]
        rev_to_idx: dict[str, int] = {"": 0}
        pairs: list[tuple[int, int]] = []
        for line_no, raw_line in enumerate(lines[2:], start=3):
            if not raw_line:
                continue
            cols = raw_line.split("\t")
            if len(cols) != num_langs + 1:
                msg = (
                    f"Malformed voice index row at line {line_no}: "
                    f"expected {num_langs + 1} columns, got {len(cols)}"
                )
                raise ValueError(msg)
            stem = cols[0].lower()
            if not stem.strip():
                msg = f"Empty stem in voice index at line {line_no}"
                raise ValueError(msg)
            packed = 0
            for lang_i, raw_rev in enumerate(cols[1:]):
                rev = raw_rev.strip()
                idx = rev_to_idx.get(rev)
                if idx is None:
                    idx = len(rev_table)
                    if idx >= _MAX_DISTINCT_REVS:
                        msg = "Voice index exceeds maximum distinct revision count"
                        raise ValueError(msg)
                    rev_table.append(rev)
                    rev_to_idx[rev] = idx
                packed |= idx << (lang_i * 16)
            pairs.append((_hash_stem(stem), packed))

        pairs.sort(key=operator.itemgetter(0))
        code_type = "B" if len(rev_table) <= 256 else "H"
        hashes: array[int] = array("Q")
        rev_codes: array[int] = array(code_type)
        prev_hash: int | None = None
        for h, packed in pairs:
            if prev_hash is not None and h == prev_hash:
                msg = "Duplicate stem hash encountered in voice index"
                raise ValueError(msg)
            prev_hash = h
            hashes.append(h)
            for lang_i in range(num_langs):
                rev_codes.append((packed >> (lang_i * 16)) & 0xFFFF)

        return cls(
            metadata,
            hashes=hashes,
            rev_codes=rev_codes,
            rev_table=tuple(rev_table),
        )

    @classmethod
    def from_zst_file(cls, path: Path) -> VoiceIndex:
        return cls.from_zst_bytes(path.read_bytes())


class _SafeVoiceRedirectHandler(HTTPRedirectHandler):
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
        cleaned = newurl.strip()
        if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
            raise URLError(f"Refusing redirect with invalid characters: {newurl!r}")
        parsed = urlsplit(cleaned)
        new_scheme = parsed.scheme.lower()
        if new_scheme not in {"http", "https"} or not parsed.netloc:
            raise URLError(f"Refusing redirect to unsupported URL: {newurl!r}")
        old_scheme = urlsplit(req.full_url).scheme.lower()
        if old_scheme == "https" and new_scheme != "https":
            raise URLError(f"Refusing insecure redirect from HTTPS to HTTP: {cleaned!r}")
        return super().redirect_request(req, fp, code, msg, headers, cleaned)


def _build_url_opener() -> OpenerDirector:
    opener = OpenerDirector()
    for handler in (
        HTTPHandler(),
        HTTPSHandler(),
        _SafeVoiceRedirectHandler(),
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


def _fetch_remote_index(
    index_url: str,
    *,
    etag: str | None,
    timeout: float,
) -> tuple[bytes | None, str | None, bool]:
    headers = {"User-Agent": "homodgcat"}
    if etag:
        headers["If-None-Match"] = etag
    request = Request(index_url, headers=headers)
    opener = _build_url_opener()
    try:
        with opener.open(request, timeout=timeout) as response:
            total_bytes = _parse_content_length(response.headers.get("Content-Length"))
            if total_bytes is not None and total_bytes > _MAX_INDEX_COMPRESSED_BYTES:
                msg = f"Remote voice index Content-Length exceeds limit ({total_bytes} bytes)"
                raise ValueError(msg)
            chunks: list[bytes] = []
            downloaded = 0
            while chunk := response.read(_FETCH_CHUNK_BYTES):
                downloaded += len(chunk)
                if downloaded > _MAX_INDEX_COMPRESSED_BYTES:
                    msg = f"Remote voice index exceeds size limit ({downloaded} bytes)"
                    raise ValueError(msg)
                chunks.append(chunk)
            if total_bytes is not None and downloaded != total_bytes:
                msg = (
                    f"Incomplete voice index download from {index_url}: "
                    f"expected {total_bytes} bytes, got {downloaded}"
                )
                raise EOFError(msg)
            raw_etag = response.headers.get("ETag")
            resp_etag = raw_etag if isinstance(raw_etag, str) else None
            return b"".join(chunks), resp_etag, False
    except HTTPError as exc:
        code = exc.code
        raw_err_etag = exc.headers.get("ETag") if exc.headers is not None else None
        resp_etag = raw_err_etag if isinstance(raw_err_etag, str) else None
        exc.close()
        if code == 304:
            return None, resp_etag or etag, True
        raise


def parse_byte_range(
    range_header: str,
    file_size: int,
) -> ByteRange | Literal["ignore", "unsatisfiable"]:
    cleaned = range_header.strip()
    if not cleaned:
        return "ignore"
    unit, sep, spec_list = cleaned.partition("=")
    if not sep or unit.strip().lower() != "bytes":
        return "ignore"
    if "," in spec_list:
        return "ignore"
    spec = spec_list.strip()
    start_str, dash, end_str = spec.partition("-")
    if not dash:
        return "unsatisfiable"
    if file_size <= 0:
        return "unsatisfiable"
    start_str = start_str.strip()
    end_str = end_str.strip()
    if not start_str and not end_str:
        return "unsatisfiable"
    if not start_str:
        if not end_str.isascii() or not end_str.isdigit():
            return "unsatisfiable"
        suffix_len = int(end_str)
        if suffix_len <= 0:
            return "unsatisfiable"
        start = max(0, file_size - suffix_len)
        return ByteRange(start=start, end=file_size - 1)
    if not start_str.isascii() or not start_str.isdigit():
        return "unsatisfiable"
    start = int(start_str)
    if start >= file_size:
        return "unsatisfiable"
    if not end_str:
        return ByteRange(start=start, end=file_size - 1)
    if not end_str.isascii() or not end_str.isdigit():
        return "unsatisfiable"
    end = int(end_str)
    if start > end:
        return "unsatisfiable"
    return ByteRange(start=start, end=min(end, file_size - 1))


def _strip_weak_prefix(tag: str) -> str:
    stripped = tag.strip()
    if stripped.startswith(("W/", "w/")):
        return stripped[2:].strip()
    return stripped


def etag_matches(header_value: str | None, current_etag: str) -> bool:
    if not header_value:
        return False
    target = _strip_weak_prefix(current_etag)
    for token in header_value.split(","):
        cleaned = token.strip()
        if cleaned == "*" or _strip_weak_prefix(cleaned) == target:
            return True
    return False


class VoiceManager:
    __slots__ = (
        "_fetch_timeout",
        "_initial_retry_seconds",
        "_local_dir",
        "_max_retry_seconds",
        "_refresh_seconds",
        "_remote_url",
        "_snapshot",
    )

    def __init__(
        self,
        *,
        local_dir: Path | None = None,
        remote_url: str | None = None,
        snapshot: VoiceSnapshot | None = None,
        refresh_seconds: int = DEFAULT_VOICE_REFRESH_SECONDS,
        fetch_timeout: float = DEFAULT_VOICE_FETCH_TIMEOUT_SECONDS,
        initial_retry_seconds: float = 5.0,
        max_retry_seconds: float = 300.0,
    ) -> None:
        self._local_dir = local_dir
        self._remote_url = remote_url
        self._snapshot = snapshot
        self._refresh_seconds = refresh_seconds
        self._fetch_timeout = fetch_timeout
        self._initial_retry_seconds = initial_retry_seconds
        self._max_retry_seconds = max_retry_seconds

    @classmethod
    def from_local_dir(cls, voice_dir: Path) -> VoiceManager:
        resolved_dir = voice_dir.expanduser().resolve()
        if not resolved_dir.is_dir():
            msg = f"Voice directory does not exist or is not a directory: {resolved_dir}"
            raise FileNotFoundError(msg)
        index_path = resolved_dir / VOICE_INDEX_FILENAME
        if not index_path.is_file():
            msg = f"Voice index not found in local voice directory: {index_path}"
            raise FileNotFoundError(msg)
        index = VoiceIndex.from_zst_file(index_path)
        config = index.to_config_view(LOCAL_VOICE_BASE_URL)
        snapshot = VoiceSnapshot(
            index=index,
            config=config,
            revision=index.revision,
            etag=None,
        )
        return cls(local_dir=resolved_dir, snapshot=snapshot, refresh_seconds=0)

    @classmethod
    def for_remote_url(
        cls,
        voice_url: str,
        *,
        refresh_seconds: int = DEFAULT_VOICE_REFRESH_SECONDS,
        fetch_timeout: float = DEFAULT_VOICE_FETCH_TIMEOUT_SECONDS,
        initial_retry_seconds: float = 5.0,
        max_retry_seconds: float = 300.0,
    ) -> VoiceManager:
        normalized_url = normalize_voice_url(voice_url)
        if refresh_seconds < 0:
            msg = f"refresh_seconds must be >= 0, got {refresh_seconds}"
            raise ValueError(msg)
        return cls(
            remote_url=normalized_url,
            snapshot=None,
            refresh_seconds=refresh_seconds,
            fetch_timeout=fetch_timeout,
            initial_retry_seconds=initial_retry_seconds,
            max_retry_seconds=max_retry_seconds,
        )

    @property
    def local_dir(self) -> Path | None:
        return self._local_dir

    @property
    def remote_url(self) -> str | None:
        return self._remote_url

    @property
    def refresh_seconds(self) -> int:
        return self._refresh_seconds

    @property
    def should_poll(self) -> bool:
        return self._remote_url is not None and self._refresh_seconds > 0

    @property
    def enabled(self) -> bool:
        return self._snapshot is not None

    @property
    def revision(self) -> str | None:
        snap = self._snapshot
        return snap.revision if snap is not None else None

    def snapshot(self) -> VoiceSnapshot | None:
        return self._snapshot

    def refresh_once(self) -> VoiceRefreshResult:
        if self._remote_url is None:
            return VoiceRefreshResult(status="not_modified", revision=self.revision)
        index_url = f"{self._remote_url}/{VOICE_INDEX_FILENAME}"
        prev_snap = self._snapshot
        prev_etag = prev_snap.etag if prev_snap is not None else None
        try:
            raw_bytes, next_etag, not_modified = _fetch_remote_index(
                index_url,
                etag=prev_etag,
                timeout=self._fetch_timeout,
            )
            if not_modified:
                if prev_snap is not None and next_etag != prev_snap.etag:
                    self._snapshot = VoiceSnapshot(
                        index=prev_snap.index,
                        config=prev_snap.config,
                        revision=prev_snap.revision,
                        etag=next_etag,
                    )
                return VoiceRefreshResult(
                    status="not_modified",
                    revision=self.revision,
                    etag=next_etag,
                )
            assert raw_bytes is not None
            index = VoiceIndex.from_zst_bytes(raw_bytes)
        except (
            OSError,
            URLError,
            HTTPException,
            ValueError,
            zstd.ZstdError,
            msgspec.DecodeError,
            msgspec.ValidationError,
        ) as exc:
            _LOGGER.warning("Failed to fetch remote voice index from %s: %s", index_url, exc)
            return VoiceRefreshResult(
                status="error",
                revision=self.revision,
                etag=prev_etag,
            )
        config = index.to_config_view(self._remote_url)
        next_snap = VoiceSnapshot(
            index=index,
            config=config,
            revision=index.revision,
            etag=next_etag,
        )
        was_loaded = prev_snap is not None
        self._snapshot = next_snap
        return VoiceRefreshResult(
            status="updated" if was_loaded else "loaded",
            revision=index.revision,
            etag=next_etag,
        )

    async def run_refresh_loop(self) -> None:
        if not self.should_poll:
            return
        poll_interval = float(self._refresh_seconds)
        base_retry = min(self._initial_retry_seconds, poll_interval)
        max_retry = min(self._max_retry_seconds, poll_interval)
        retry_delay = base_retry
        while True:
            if self._snapshot is None:
                await anyio.sleep(retry_delay)
                result = await anyio.to_thread.run_sync(
                    self.refresh_once,
                    abandon_on_cancel=True,
                )
                if result.status == "error":
                    retry_delay = min(retry_delay * 2.0, max_retry)
                else:
                    retry_delay = base_retry
            else:
                await anyio.sleep(poll_interval)
                await anyio.to_thread.run_sync(
                    self.refresh_once,
                    abandon_on_cancel=True,
                )

    def resolve_local_file(self, lang: str, audio_path: str) -> tuple[Path, str] | None:
        local_dir = self._local_dir
        snap = self._snapshot
        if local_dir is None or snap is None:
            return None
        if lang not in snap.index.languages:
            return None
        if not audio_path or "\x00" in audio_path or "\\" in audio_path:
            return None
        if audio_path.startswith("/") or audio_path.endswith("/"):
            return None
        ext = snap.index.ext
        if not audio_path.endswith(ext):
            return None
        parts = audio_path.split("/")
        if any(not part or part in {".", ".."} or part.startswith(".") for part in parts):
            return None
        lang_dir = local_dir / lang
        try:
            resolved_lang = lang_dir.resolve(strict=True)
        except OSError:
            return None
        if not resolved_lang.is_dir() or not resolved_lang.is_relative_to(local_dir):
            return None
        candidate = resolved_lang.joinpath(*parts)
        try:
            resolved_file = candidate.resolve(strict=True)
        except OSError:
            return None
        if resolved_file == resolved_lang or not resolved_file.is_relative_to(resolved_lang):
            return None
        rel_parts = resolved_file.relative_to(resolved_lang).parts
        if not rel_parts or any(part.startswith(".") for part in rel_parts):
            return None
        if not resolved_file.name.endswith(ext):
            return None
        return resolved_file, snap.index.mime_type
