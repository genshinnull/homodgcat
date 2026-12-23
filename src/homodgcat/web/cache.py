from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable, Hashable
from typing import cast

import anyio
import msgspec

_MISSING = object()


class CacheStats(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    hits: int
    misses: int
    coalesced: int
    size: int


class _InflightCall:
    __slots__ = ("cancelled", "error", "event", "value")

    def __init__(self) -> None:
        self.event = anyio.Event()
        self.value: object = _MISSING
        self.error: Exception | None = None
        self.cancelled = False


class QueryCache:
    __slots__ = (
        "_coalesced",
        "_entries",
        "_hits",
        "_inflight",
        "_limiter",
        "_lock",
        "_max_entries",
        "_misses",
    )

    def __init__(
        self,
        *,
        max_entries: int = 512,
        max_concurrency: int | None = None,
    ) -> None:
        if max_entries < 0:
            msg = f"max_entries must be non-negative, got {max_entries}"
            raise ValueError(msg)
        if max_concurrency is not None and max_concurrency < 1:
            msg = f"max_concurrency must be >= 1, got {max_concurrency}"
            raise ValueError(msg)
        self._max_entries = max_entries
        self._limiter = (
            anyio.CapacityLimiter(max_concurrency) if max_concurrency is not None else None
        )
        self._entries: OrderedDict[Hashable, object] = OrderedDict()
        self._inflight: dict[Hashable, _InflightCall] = {}
        self._lock = threading.Lock()
        self._hits = 0
        self._misses = 0
        self._coalesced = 0

    def get(self, key: Hashable) -> object:
        if self._max_entries == 0:
            with self._lock:
                self._misses += 1
            return _MISSING
        with self._lock:
            value = self._entries.get(key, _MISSING)
            if value is _MISSING:
                self._misses += 1
                return _MISSING
            self._entries.move_to_end(key)
            self._hits += 1
            return value

    def set(self, key: Hashable, value: object) -> None:
        if self._max_entries == 0:
            return
        with self._lock:
            if key in self._entries:
                self._entries.move_to_end(key)
            self._entries[key] = value
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def stats(self) -> CacheStats:
        with self._lock:
            return CacheStats(
                hits=self._hits,
                misses=self._misses,
                coalesced=self._coalesced,
                size=len(self._entries),
            )

    async def _run_inflight[T](
        self,
        key: Hashable,
        loader: Callable[[], T],
        *,
        store: bool,
        cache_none: bool,
    ) -> T:
        while True:
            if store:
                cached = self.get(key)
                if cached is not _MISSING:
                    return cast("T", cached)
            existing = self._inflight.get(key)
            if existing is not None:
                with self._lock:
                    self._coalesced += 1
                await existing.event.wait()
                if existing.cancelled:
                    continue
                if existing.error is not None:
                    raise existing.error
                return cast("T", existing.value)
            entry = _InflightCall()
            self._inflight[key] = entry
            try:
                value = await anyio.to_thread.run_sync(loader, limiter=self._limiter)
                if store and (cache_none or value is not None):
                    self.set(key, value)
                entry.value = value
                return value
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
        return await self._run_inflight(key, loader, store=False, cache_none=False)

    async def run_cached[T](
        self,
        key: Hashable,
        loader: Callable[[], T],
        *,
        cache_none: bool = True,
    ) -> T:
        return await self._run_inflight(key, loader, store=True, cache_none=cache_none)
