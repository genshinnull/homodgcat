from __future__ import annotations

import hashlib
import logging
import operator
import urllib.request as ur
from array import array
from bisect import bisect_left
from collections.abc import Iterable
from compression import zstd
from dataclasses import dataclass, field, replace
from http.client import HTTPException, HTTPMessage
from pathlib import Path
from typing import IO, Literal, override
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

import anyio
import msgspec
from msgspec import Struct

from homodgcat.web.models import VoiceConfigView
from homodgcat.web.settings import normalize_voice_url

VOICE_INDEX_FILENAME = "voice-index.tsv.zst"
LOCAL_VOICE_BASE_URL = "/_voice"
_MAX_COMPRESSED = 32 * 1024 * 1024
_LOGGER = logging.getLogger(__name__)
_FETCH_ERRORS = (OSError, URLError, HTTPException, ValueError, zstd.ZstdError, msgspec.MsgspecError)


class VoiceIndexMetadata(Struct, frozen=True):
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


class VoiceRefreshResult(Struct, frozen=True, gc=False):
    status: Literal["loaded", "updated", "not_modified", "error"]
    revision: str | None = None
    etag: str | None = None


class ByteRange(Struct, frozen=True, gc=False):
    start: int
    end: int


def _hash_stem(stem: str) -> int:
    return int.from_bytes(hashlib.blake2b(stem.encode("utf-8"), digest_size=8).digest(), "big")


def _bad_chars(value: str, slash: bool = False) -> bool:
    bad = {"/", "\\", "\x00"} if slash else set()
    return any(ch in bad or ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _parse_nonneg_int(raw: str | None) -> int | None:
    s = raw.strip() if raw is not None else ""
    return int(s) if s and s.isascii() and s.isdigit() else None


def _norm_etag(tag: str) -> str:
    s = tag.strip()
    return s[2:].strip() if s.startswith(("W/", "w/")) else s


def _validate_metadata(meta: VoiceIndexMetadata) -> None:
    if meta.schema_version != 1:
        raise ValueError(f"Unsupported voice index schema_version: {meta.schema_version}")
    ext = meta.ext
    if not ext.startswith(".") or len(ext) < 2 or ".." in ext or _bad_chars(ext, True):
        raise ValueError(f"Invalid voice index ext: {ext!r}")
    if not meta.mime_type.strip() or not meta.revision.strip() or not meta.languages:
        raise ValueError("Voice index mime_type, revision, and languages must not be empty")
    seen: set[str] = set()
    for lang in meta.languages:
        if not lang or lang.startswith(".") or _bad_chars(lang, True) or lang in seen:
            raise ValueError(f"Invalid or duplicate language code in voice index: {lang!r}")
        seen.add(lang)


def _decompress_bounded(raw_bytes: bytes, *, max_bytes: int) -> bytes:
    if not raw_bytes or len(raw_bytes) > _MAX_COMPRESSED:
        raise ValueError(f"Invalid voice index compressed size ({len(raw_bytes)} bytes)")
    chunks, total, rem = list[bytes](), 0, raw_bytes
    while rem:
        dec = zstd.ZstdDecompressor()
        out = dec.decompress(rem, max_length=max_bytes - total + 1)
        if (total := total + len(out)) > max_bytes:
            raise ValueError(f"Voice index decompressed size exceeds limit ({max_bytes} bytes)")
        if not dec.eof:
            raise zstd.ZstdError("Truncated or incomplete zstd voice index frame")
        chunks.append(out)
        rem = dec.unused_data
    return b"".join(chunks)


@dataclass(slots=True)
class VoiceIndex:
    hashes: array[int]
    rev_codes: array[int]
    rev_table: tuple[str, ...]
    languages: tuple[str, ...]
    revision: str
    ext: str
    mime_type: str
    stem_count: int

    @property
    def memory_bytes(self) -> int:
        return sum(a.buffer_info()[1] * a.itemsize for a in (self.hashes, self.rev_codes))

    def to_config_view(self, base_url: str) -> VoiceConfigView:
        return VoiceConfigView(base_url, self.ext, self.mime_type, list(self.languages))

    def lookup(self, stem: str) -> dict[str, str] | None:
        if not self.stem_count or not stem:
            return None
        target = _hash_stem(stem.lower())
        pos = bisect_left(self.hashes, target)
        if pos >= self.stem_count or self.hashes[pos] != target:
            return None
        base, codes, tbl = pos * len(self.languages), self.rev_codes, self.rev_table
        res = {lg: tbl[i] for n, lg in enumerate(self.languages) if (i := codes[base + n])}
        return res or None

    def resolve_stems(self, stems: Iterable[str]) -> dict[str, dict[str, str]]:
        if not self.stem_count:
            return {}
        seen = dict.fromkeys(s.lower() for s in stems if s)
        return {low: res for low in seen if (res := self.lookup(low)) is not None}

    @classmethod
    def from_zst_bytes(cls, data: bytes) -> VoiceIndex:
        lines = _decompress_bounded(data, max_bytes=128 * 1024 * 1024).decode("utf-8").splitlines()
        if len(lines) < 2 or not lines[0].startswith("# "):
            raise ValueError("Malformed voice index: missing metadata or TSV header")
        meta = msgspec.json.decode(lines[0][2:].encode("utf-8"), type=VoiceIndexMetadata)
        _validate_metadata(meta)
        langs = meta.languages
        if lines[1].split("\t") != ["stem", *langs]:
            raise ValueError(f"Voice index TSV header mismatch: got {lines[1]!r}")
        n_l, revs, rmap, pairs = len(langs), [""], {"": 0}, list[tuple[int, int]]()
        for line_no, raw_line in enumerate(lines[2:], start=3):
            if not raw_line:
                continue
            cols = raw_line.split("\t")
            if len(cols) != n_l + 1 or not (stem := cols[0].lower()).strip():
                raise ValueError(f"Malformed voice index row at line {line_no}")
            packed = 0
            for i, raw_rev in enumerate(cols[1:]):
                rev = raw_rev.strip()
                if (idx := rmap.get(rev)) is None:
                    if (idx := len(revs)) >= 65_536:
                        raise ValueError("Voice index exceeds maximum distinct revision count")
                    revs.append(rev)
                    rmap[rev] = idx
                packed |= idx << (i * 16)
            pairs.append((_hash_stem(stem), packed))
        pairs.sort(key=operator.itemgetter(0))
        if any(pairs[i][0] == pairs[i - 1][0] for i in range(1, len(pairs))):
            raise ValueError("Duplicate stem hash encountered in voice index")
        hashes: array[int] = array("Q", (h for h, _ in pairs))
        ct = "B" if len(revs) <= 256 else "H"
        gen = ((p >> (i * 16)) & 0xFFFF for _, p in pairs for i in range(n_l))
        codes: array[int] = array(ct, gen)
        rev, ext, mime = meta.revision, meta.ext, meta.mime_type
        return cls(hashes, codes, tuple(revs), tuple(langs), rev, ext, mime, len(hashes))

    @classmethod
    def from_zst_file(cls, path: Path) -> VoiceIndex:
        return cls.from_zst_bytes(path.read_bytes())


class _SafeVoiceRedirectHandler(ur.HTTPRedirectHandler):
    @override
    def redirect_request(
        self, req: ur.Request, fp: IO[bytes], code: int, msg: str, headers: HTTPMessage, newurl: str
    ) -> ur.Request | None:
        cleaned = newurl.strip()
        parsed = urlsplit(cleaned)
        scheme = parsed.scheme.lower()
        if _bad_chars(cleaned) or scheme not in {"http", "https"} or not parsed.netloc:
            raise URLError(f"Refusing redirect to unsupported URL: {newurl!r}")
        if urlsplit(req.full_url).scheme.lower() == "https" and scheme != "https":
            raise URLError(f"Refusing insecure redirect from HTTPS to HTTP: {cleaned!r}")
        return super().redirect_request(req, fp, code, msg, headers, cleaned)


def _fetch_remote_index(
    index_url: str, *, etag: str | None, timeout: float
) -> tuple[bytes | None, str | None, bool]:
    headers = {"User-Agent": "homodgcat"} | ({"If-None-Match": etag} if etag else {})
    opener = ur.OpenerDirector()
    for h in (ur.HTTPHandler(), ur.HTTPSHandler(), _SafeVoiceRedirectHandler()):
        opener.add_handler(h)
    for h in (ur.HTTPErrorProcessor(), ur.HTTPDefaultErrorHandler()):
        opener.add_handler(h)
    try:
        with opener.open(ur.Request(index_url, headers=headers), timeout=timeout) as resp:
            total = _parse_nonneg_int(resp.headers.get("Content-Length"))
            if total is not None and total > _MAX_COMPRESSED:
                raise ValueError(f"Remote voice index Content-Length exceeds limit ({total} bytes)")
            chunks, dl = list[bytes](), 0
            while chunk := resp.read(65_536):
                if (dl := dl + len(chunk)) > _MAX_COMPRESSED:
                    raise ValueError(f"Remote voice index exceeds size limit ({dl} bytes)")
                chunks.append(chunk)
            if total is not None and dl != total:
                raise EOFError(f"Incomplete download: expected {total} bytes, got {dl}")
            e = resp.headers.get("ETag")
            return b"".join(chunks), (e if isinstance(e, str) else None), False
    except HTTPError as exc:
        code, e = exc.code, (exc.headers.get("ETag") if exc.headers is not None else None)
        exc.close()
        if code == 304:
            return None, (e if isinstance(e, str) else None) or etag, True
        raise


def parse_byte_range(
    range_header: str, file_size: int
) -> ByteRange | Literal["ignore", "unsatisfiable"]:
    unit, sep, spec = range_header.strip().partition("=")
    if not sep or unit.strip().lower() != "bytes" or "," in spec:
        return "ignore"
    s_str, dash, e_str = (p.strip() for p in spec.strip().partition("-"))
    if not dash or file_size <= 0 or (not s_str and not e_str):
        return "unsatisfiable"
    if not s_str:
        n = _parse_nonneg_int(e_str)
        return ByteRange(max(0, file_size - n), file_size - 1) if n else "unsatisfiable"
    start = _parse_nonneg_int(s_str)
    end = file_size - 1 if not e_str else _parse_nonneg_int(e_str)
    if start is None or end is None or start >= file_size or start > end:
        return "unsatisfiable"
    return ByteRange(start, min(end, file_size - 1))


def etag_matches(header_value: str | None, current_etag: str) -> bool:
    if not header_value:
        return False
    target = _norm_etag(current_etag)
    return any((t := p.strip()) == "*" or _norm_etag(t) == target for p in header_value.split(","))


@dataclass(slots=True)
class VoiceManager:
    local_dir: Path | None = None
    remote_url: str | None = None
    refresh_seconds: int = 900
    fetch_timeout: float = 8.0
    initial_retry_seconds: float = 5.0
    max_retry_seconds: float = 300.0
    _snapshot: VoiceSnapshot | None = field(default=None, init=False, repr=False)

    @classmethod
    def from_local_dir(cls, voice_dir: Path) -> VoiceManager:
        resolved = voice_dir.expanduser().resolve()
        if not resolved.is_dir():
            raise FileNotFoundError(f"Voice directory does not exist: {resolved}")
        if not (index_path := resolved / VOICE_INDEX_FILENAME).is_file():
            raise FileNotFoundError(f"Voice index not found: {index_path}")
        idx = VoiceIndex.from_zst_file(index_path)
        mgr = cls(local_dir=resolved, refresh_seconds=0)
        mgr._snapshot = VoiceSnapshot(idx, idx.to_config_view(LOCAL_VOICE_BASE_URL), idx.revision)
        return mgr

    @classmethod
    def for_remote_url(
        cls,
        voice_url: str,
        *,
        refresh_seconds: int = 900,
        fetch_timeout: float = 8.0,
        initial_retry_seconds: float = 5.0,
        max_retry_seconds: float = 300.0,
    ) -> VoiceManager:
        if refresh_seconds < 0:
            raise ValueError(f"refresh_seconds must be >= 0, got {refresh_seconds}")
        u, rs, ft = normalize_voice_url(voice_url), refresh_seconds, fetch_timeout
        return cls(None, u, rs, ft, initial_retry_seconds, max_retry_seconds)

    @property
    def should_poll(self) -> bool:
        return self.remote_url is not None and self.refresh_seconds > 0

    @property
    def enabled(self) -> bool:
        return self._snapshot is not None

    @property
    def revision(self) -> str | None:
        return self._snapshot.revision if self._snapshot is not None else None

    def snapshot(self) -> VoiceSnapshot | None:
        return self._snapshot

    def refresh_once(self) -> VoiceRefreshResult:
        if self.remote_url is None:
            return VoiceRefreshResult("not_modified", self.revision)
        url = f"{self.remote_url}/{VOICE_INDEX_FILENAME}"
        prev, prev_etag = self._snapshot, (self._snapshot.etag if self._snapshot else None)
        try:
            raw, etag, not_mod = _fetch_remote_index(
                url, etag=prev_etag, timeout=self.fetch_timeout
            )
            if not_mod:
                if prev is not None and etag != prev.etag:
                    self._snapshot = replace(prev, etag=etag)
                return VoiceRefreshResult("not_modified", self.revision, etag)
            assert raw is not None
            idx = VoiceIndex.from_zst_bytes(raw)
        except _FETCH_ERRORS as exc:
            _LOGGER.warning("Failed to fetch remote voice index from %s: %s", url, exc)
            return VoiceRefreshResult("error", self.revision, prev_etag)
        self._snapshot = VoiceSnapshot(idx, idx.to_config_view(self.remote_url), idx.revision, etag)
        return VoiceRefreshResult("updated" if prev else "loaded", idx.revision, etag)

    async def run_refresh_loop(self) -> None:
        if not self.should_poll:
            return
        poll = float(self.refresh_seconds)
        base_r, max_r = min(self.initial_retry_seconds, poll), min(self.max_retry_seconds, poll)
        delay = base_r
        while True:
            unloaded = self._snapshot is None
            await anyio.sleep(delay if unloaded else poll)
            res = await anyio.to_thread.run_sync(self.refresh_once, abandon_on_cancel=True)
            if unloaded:
                delay = min(delay * 2.0, max_r) if res.status == "error" else base_r

    def resolve_local_file(self, lang: str, audio_path: str) -> tuple[Path, str] | None:
        root, snap = self.local_dir, self._snapshot
        if root is None or snap is None or lang not in snap.index.languages:
            return None
        ext, parts = snap.index.ext, audio_path.split("/")
        if not audio_path.endswith(ext) or "\x00" in audio_path or "\\" in audio_path:
            return None
        if any(not p or p.startswith(".") for p in parts):
            return None
        try:
            ldir = (root / lang).resolve(strict=True)
            if not ldir.is_dir() or not ldir.is_relative_to(root):
                return None
            tgt = ldir.joinpath(*parts).resolve(strict=True)
        except OSError:
            return None
        if tgt == ldir or not tgt.is_relative_to(ldir) or not tgt.name.endswith(ext):
            return None
        if any(p.startswith(".") for p in tgt.relative_to(ldir).parts):
            return None
        return tgt, snap.index.mime_type
