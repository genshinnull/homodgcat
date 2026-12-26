from __future__ import annotations

import os
import re
import threading
import uuid
from collections.abc import Callable, Sequence
from compression import zstd
from pathlib import Path

import msgspec

_MSGPACK_ENCODER = msgspec.msgpack.Encoder()
JSON_ENCODER = msgspec.json.Encoder()
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
zstd_decompress = zstd.decompress
encode_msgpack = _MSGPACK_ENCODER.encode


class _ZstdLocal(threading.local):
    def __init__(self) -> None:
        self.compressors: dict[int, zstd.ZstdCompressor] = {}


_zstd_local = _ZstdLocal()


def zstd_compress(raw: bytes, *, level: int = 9) -> bytes:
    if (comp := _zstd_local.compressors.get(level)) is None:
        comp = _zstd_local.compressors[level] = zstd.ZstdCompressor(level=level)
    return comp.compress(raw, zstd.ZstdCompressor.FLUSH_FRAME)


def decode_msgpack[T](raw: bytes, target_type: type[T]) -> T:
    return msgspec.msgpack.decode(raw, type=target_type)


def encode_zstd_msgpack(obj: object, *, level: int = 9) -> bytes:
    return zstd_compress(_MSGPACK_ENCODER.encode(obj), level=level)


def decode_zstd_msgpack[T](raw: bytes, target_type: type[T]) -> T:
    return msgspec.msgpack.decode(zstd.decompress(raw), type=target_type)


def encode_json_nonempty(values: Sequence[object]) -> str:
    return JSON_ENCODER.encode(values).decode("utf-8") if values else ""


def make_json_decoder[T](target_type: type[T], empty: Callable[[], T]) -> Callable[[str], T]:
    dec = msgspec.json.Decoder(target_type)
    return lambda raw: dec.decode(raw) if raw else empty()


def normalize_sha256_hex(
    digest: str, *, label: str = "manifest_sha256 digest", error_cls: type[Exception] = ValueError
) -> str:
    if _SHA256_RE.fullmatch(cleaned := digest.strip()) is None:
        raise error_cls(f"Invalid {label}: expected 64 hex characters, got {digest!r}")
    return cleaned.lower()


def dump_msgpack(path: Path | str, obj: object) -> str:
    p = Path(path)
    p.write_bytes(_MSGPACK_ENCODER.encode(obj))
    return str(p)


def load_msgpack[T](path: Path | str, target_type: type[T], *, unlink: bool = False) -> T:
    p = Path(path)
    out = msgspec.msgpack.decode(p.read_bytes(), type=target_type)
    if unlink:
        p.unlink(missing_ok=True)
    return out


def staging_path(target: Path, tag: str = "tmp") -> Path:
    return target.parent / f".{target.name}.{tag}.{os.getpid()}.{uuid.uuid4().hex}"


def atomic_write_bytes(target: Path, data: bytes, *, tag: str = "tmp") -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    staged = staging_path(target, tag)
    try:
        staged.write_bytes(data)
        staged.replace(target)
    except BaseException:
        staged.unlink(missing_ok=True)
        raise
    return target
