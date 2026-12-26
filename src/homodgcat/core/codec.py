from __future__ import annotations

import os
import threading
import uuid
from compression import zstd
from pathlib import Path

import msgspec

_MSGPACK_ENCODER = msgspec.msgpack.Encoder()
zstd_decompress = zstd.decompress
encode_msgpack = _MSGPACK_ENCODER.encode


class _ZstdLocal(threading.local):
    def __init__(self) -> None:
        self.compressors: dict[int, zstd.ZstdCompressor] = {}


_zstd_local = _ZstdLocal()


def _zstd_compressor(level: int) -> zstd.ZstdCompressor:
    compressors = _zstd_local.compressors
    if (compressor := compressors.get(level)) is None:
        compressor = compressors[level] = zstd.ZstdCompressor(level=level)
    return compressor


def zstd_compress(raw: bytes, *, level: int = 9) -> bytes:
    return _zstd_compressor(level).compress(raw, zstd.ZstdCompressor.FLUSH_FRAME)


def decode_msgpack[T](raw: bytes, target_type: type[T]) -> T:
    return msgspec.msgpack.decode(raw, type=target_type)


def encode_zstd_msgpack(obj: object, *, level: int = 9) -> bytes:
    return zstd_compress(_MSGPACK_ENCODER.encode(obj), level=level)


def decode_zstd_msgpack[T](raw: bytes, target_type: type[T]) -> T:
    return msgspec.msgpack.decode(zstd.decompress(raw), type=target_type)


def dump_msgpack(path: Path | str, obj: object) -> str:
    file_path = Path(path)
    file_path.write_bytes(_MSGPACK_ENCODER.encode(obj))
    return str(file_path)


def load_msgpack[T](path: Path | str, target_type: type[T], *, unlink: bool = False) -> T:
    file_path = Path(path)
    decoded = msgspec.msgpack.decode(file_path.read_bytes(), type=target_type)
    if unlink:
        file_path.unlink(missing_ok=True)
    return decoded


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
