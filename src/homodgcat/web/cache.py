from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable, Hashable
from dataclasses import dataclass, field
from typing import cast

import anyio
import msgspec

_MISSING = object()


class CacheStats(msgspec.Struct, frozen=True, gc=False):
    hits: int
    misses: int
    coalesced: int
    size: int


@dataclass(slots=True)
class _InflightCall:
    event: anyio.Event = field(default_factory=anyio.Event)
    value: object = _MISSING
    error: Exception | None = None
    cancelled: bool = False


class QueryCache:
    __slots__ = ("_counts", "_entries", "_inflight", "_limiter", "_lock", "_max_entries")

    def __init__(self, *, max_entries: int = 512, max_concurrency: int | None = None) -> None:
        if max_entries < 0:
            raise ValueError(f"max_entries must be non-negative, got {max_entries}")
        if max_concurrency is not None and max_concurrency < 1:
            raise ValueError(f"max_concurrency must be >= 1, got {max_concurrency}")
        self._max_entries = max_entries
        self._limiter = anyio.CapacityLimiter(max_concurrency) if max_concurrency else None
        self._entries: OrderedDict[Hashable, object] = OrderedDict()
        self._inflight: dict[Hashable, _InflightCall] = {}
        self._lock, self._counts = threading.Lock(), [0, 0, 0]

    def get(self, key: Hashable) -> object:
        with self._lock:
            if not self._max_entries or (val := self._entries.get(key, _MISSING)) is _MISSING:
                self._counts[1] += 1
                return _MISSING
            self._entries.move_to_end(key)
            self._counts[0] += 1
            return val

    def set(self, key: Hashable, value: object) -> None:
        if not self._max_entries:
            return
        with self._lock:
            self._entries[key] = value
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def stats(self) -> CacheStats:
        with self._lock:
            return CacheStats(self._counts[0], self._counts[1], self._counts[2], len(self._entries))

    async def _run[T](
        self, key: Hashable, loader: Callable[[], T], *, store: bool, cache_none: bool
    ) -> T:
        while True:
            if store and (cached := self.get(key)) is not _MISSING:
                return cast("T", cached)
            if (cur := self._inflight.get(key)) is not None:
                with self._lock:
                    self._counts[2] += 1
                await cur.event.wait()
                if cur.cancelled:
                    continue
                if cur.error is not None:
                    raise cur.error
                return cast("T", cur.value)
            entry = self._inflight[key] = _InflightCall()
            try:
                val = await anyio.to_thread.run_sync(loader, limiter=self._limiter)
                if store and (cache_none or val is not None):
                    self.set(key, val)
                entry.value = val
                return val
            except Exception as exc:
                entry.error = exc
                raise
            except BaseException:
                entry.cancelled = True
                raise
            finally:
                if self._inflight.get(key) is entry:
                    self._inflight.pop(key, None)
                entry.event.set()

    async def run_uncached[T](self, key: Hashable, loader: Callable[[], T]) -> T:
        return await self._run(key, loader, store=False, cache_none=False)

    async def run_cached[T](
        self, key: Hashable, loader: Callable[[], T], *, cache_none: bool = True
    ) -> T:
        return await self._run(key, loader, store=True, cache_none=cache_none)
