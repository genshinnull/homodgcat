from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager, closing
from pathlib import Path

import anyio
from litestar import Litestar
from litestar.datastructures import State
from litestar_vite import VitePlugin

from homodgcat.bundle.connection import open_readonly_sqlite
from homodgcat.bundle.manifest import read_sqlite_stats
from homodgcat.bundle.models import SQLITE_FILENAME
from homodgcat.core.types import Channel
from homodgcat.query import BundleSearcher
from homodgcat.web.cache import QueryCache
from homodgcat.web.models import ArchiveStats, BundleInfo, PatchSummary, VersionOption
from homodgcat.web.settings import WebSettings
from homodgcat.web.typegen import sync_typescript_types
from homodgcat.web.voice import VoiceManager, VoiceSnapshot

RUNTIME_STATE_KEY = "web_runtime"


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
        "voice",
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
        voice: VoiceManager | None = None,
    ) -> None:
        self.searcher = searcher
        self.cache = cache
        self.bundle_info = BundleInfo.from_manifest(
            searcher.manifest,
            searcher.manifest_sha256,
            has_rel_dialogue=searcher.dialogue.has_dialogue("REL"),
            has_beta_dialogue=searcher.dialogue.has_dialogue("BETA"),
            dev_mode=dev_mode,
        )
        self.versions = versions
        self.archive_stats = archive_stats
        self.patch_summaries = patch_summaries
        self.asset_url = asset_url
        self.favicon_ico = favicon_ico
        self.voice = voice

    def voice_snapshot(self) -> VoiceSnapshot | None:
        return self.voice.snapshot() if self.voice is not None else None

    @property
    def voice_enabled(self) -> bool:
        return self.voice_snapshot() is not None

    @property
    def voice_revision(self) -> str | None:
        snap = self.voice_snapshot()
        return snap.revision if snap is not None else None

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


def _read_archive_dialogue_stats(sqlite_path: Path) -> tuple[int, int]:
    with closing(open_readonly_sqlite(sqlite_path)) as conn:
        row = conn.execute(
            "SELECT (SELECT COUNT(DISTINCT collection_id) FROM dialogue_collections), "
            "(SELECT COUNT(*) FROM speakers WHERE in_rel = 1 OR in_beta = 1)"
        ).fetchone()
        assert row is not None
        return int(row[0]), int(row[1])


def _open_runtime(settings: WebSettings) -> WebRuntime:
    searcher = BundleSearcher(
        settings.bundle_dir,
        manifest_sha256=settings.manifest_sha256,
        verify_checksums=settings.verify_checksums,
    )
    try:
        sqlite_path = searcher.bundle_dir / SQLITE_FILENAME
        version_rows, counts = read_sqlite_stats(sqlite_path)
        dialogue_collections, dialogue_speakers = _read_archive_dialogue_stats(sqlite_path)
        versions = [VersionOption(label=row.label, channel=row.channel) for row in version_rows]
        archive_stats = ArchiveStats.from_bundle_stats(
            version_rows,
            counts,
            dialogue_collections=dialogue_collections,
            dialogue_speakers=dialogue_speakers,
        )
        active_channels: tuple[Channel, ...] = (
            ("REL", "BETA") if searcher.manifest.latest_beta is not None else ("REL",)
        )
        dialogue_counts = counts.dialogue or {}
        patch_summaries: dict[Channel, PatchSummary] = {
            ch: PatchSummary.from_bundle_stats(
                searcher.manifest,
                counts,
                ch,
                dialogue_cl_counts=(
                    searcher.dialogue.changelog_summary_counts(channel=ch)
                    if ch in dialogue_counts
                    else None
                ),
            )
            for ch in active_channels
        }
        voice: VoiceManager | None = None
        if settings.voice_dir is not None:
            voice = VoiceManager.from_local_dir(settings.voice_dir)
        elif settings.voice_url is not None:
            voice = VoiceManager.for_remote_url(
                settings.voice_url,
                refresh_seconds=settings.voice_refresh_seconds,
            )
            voice.refresh_once()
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
        voice=voice,
    )


def build_runtime_lifespan(
    settings: WebSettings,
    *,
    sync_types: bool = False,
) -> Callable[[Litestar], AbstractAsyncContextManager[None]]:
    @asynccontextmanager
    async def _lifespan(app: Litestar) -> AsyncGenerator[None]:
        if sync_types and (settings.web_root / "src").is_dir():
            await anyio.to_thread.run_sync(
                sync_typescript_types,
                settings.web_root / "src" / "generated" / "types.ts",
            )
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
            async with anyio.create_task_group() as task_group:
                if runtime.voice is not None and runtime.voice.should_poll:
                    task_group.start_soon(runtime.voice.run_refresh_loop)
                try:
                    yield
                finally:
                    task_group.cancel_scope.cancel()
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
