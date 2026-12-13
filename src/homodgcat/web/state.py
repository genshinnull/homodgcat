from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path

import anyio
from litestar import Litestar
from litestar.datastructures import State
from litestar_vite import VitePlugin

from homodgcat.bundle.manifest import read_sqlite_stats
from homodgcat.bundle.models import SQLITE_FILENAME
from homodgcat.core.types import Channel
from homodgcat.query import BundleSearcher, QueryLimits
from homodgcat.web.cache import QueryCache
from homodgcat.web.models import ArchiveStats, BundleInfo, PatchSummary, VersionOption
from homodgcat.web.settings import WebSettings

RUNTIME_STATE_KEY = "web_runtime"
WEB_EXCEL_WINDOW_LIMIT = 1_000
WEB_EXCEL_FULL_THRESHOLD = 2_000


class WebRuntime:
    __slots__ = (
        "archive_stats",
        "asset_url",
        "bundle_info",
        "cache",
        "favicon_ico",
        "patch_summaries",
        "searcher",
        "versions",
    )

    def __init__(
        self,
        searcher: BundleSearcher,
        cache: QueryCache,
        *,
        versions: list[VersionOption],
        archive_stats: ArchiveStats,
        patch_summaries: dict[Channel, PatchSummary],
        dev_mode: bool = False,
        asset_url: str = "/static/",
        favicon_ico: bytes | None = None,
    ) -> None:
        self.searcher = searcher
        self.cache = cache
        self.bundle_info = BundleInfo.from_manifest(
            searcher.manifest,
            searcher.manifest_sha256,
            dev_mode=dev_mode,
        )
        self.versions = versions
        self.archive_stats = archive_stats
        self.patch_summaries = patch_summaries
        self.asset_url = asset_url
        self.favicon_ico = favicon_ico

    def patch_summary(self, channel: Channel) -> PatchSummary:
        if channel in self.patch_summaries:
            return self.patch_summaries[channel]
        return self.patch_summaries["REL"]

    def close(self) -> None:
        self.cache.clear()
        self.searcher.close()


def _load_favicon_ico(settings: WebSettings) -> bytes | None:
    candidates: tuple[Path, Path] = (
        (
            settings.web_root / "public" / "favicon.ico",
            settings.bundle_output_dir / "favicon.ico",
        )
        if settings.dev_mode
        else (
            settings.bundle_output_dir / "favicon.ico",
            settings.web_root / "public" / "favicon.ico",
        )
    )
    for path in candidates:
        if path.is_file():
            return path.read_bytes()
    return None


def _open_runtime(settings: WebSettings) -> WebRuntime:
    searcher = BundleSearcher(
        settings.bundle_dir,
        manifest_sha256=settings.manifest_sha256,
        verify_checksums=settings.verify_checksums,
        limits=QueryLimits(
            max_excel_limit=WEB_EXCEL_WINDOW_LIMIT,
            excel_full_threshold=WEB_EXCEL_FULL_THRESHOLD,
        ),
    )
    try:
        version_rows, counts = read_sqlite_stats(searcher.bundle_dir / SQLITE_FILENAME)
        versions = [VersionOption(label=row.label, channel=row.channel) for row in version_rows]
        archive_stats = ArchiveStats.from_bundle_stats(version_rows, counts)
        dialogue_cl_counts = (
            searcher.dialogue.changelog_summary_counts() if counts.dialogue is not None else None
        )
        patch_summaries: dict[Channel, PatchSummary] = {
            "REL": PatchSummary.from_bundle_stats(
                searcher.manifest,
                counts,
                "REL",
                dialogue_cl_counts=dialogue_cl_counts,
            ),
        }
        if searcher.manifest.latest_beta is not None:
            patch_summaries["BETA"] = PatchSummary.from_bundle_stats(
                searcher.manifest, counts, "BETA"
            )
    except Exception:
        searcher.close()
        raise
    cache = QueryCache(
        max_entries=settings.cache_max_entries,
        max_concurrency=settings.max_concurrency,
    )
    return WebRuntime(
        searcher=searcher,
        cache=cache,
        versions=versions,
        archive_stats=archive_stats,
        patch_summaries=patch_summaries,
        dev_mode=settings.dev_mode,
        asset_url=settings.asset_url,
        favicon_ico=_load_favicon_ico(settings),
    )


def build_runtime_lifespan(
    settings: WebSettings,
) -> Callable[[Litestar], AbstractAsyncContextManager[None]]:
    @asynccontextmanager
    async def _lifespan(app: Litestar) -> AsyncGenerator[None]:
        runtime = await anyio.to_thread.run_sync(_open_runtime, settings)
        app.state[RUNTIME_STATE_KEY] = runtime
        try:
            vite_plugin = app.plugins.get(VitePlugin)
        except KeyError:
            vite_plugin = None
        if vite_plugin is not None:
            loader = vite_plugin.asset_loader
            base_version = loader.version_id
            suffix = f":{runtime.bundle_info.short_sha}"
            if not base_version.endswith(suffix):
                loader.__dict__["version_id"] = f"{base_version}{suffix}"
        try:
            yield
        finally:
            app.state.pop(RUNTIME_STATE_KEY, None)
            with anyio.CancelScope(shield=True):
                await anyio.to_thread.run_sync(runtime.close)

    return _lifespan


async def provide_runtime(state: State) -> WebRuntime:
    runtime = state.get(RUNTIME_STATE_KEY)
    if runtime is None:
        msg = "WebRuntime is not initialized in application state"
        raise RuntimeError(msg)
    if not isinstance(runtime, WebRuntime):
        msg = f"Expected WebRuntime in application state, got {type(runtime).__name__}"
        raise TypeError(msg)
    return runtime
