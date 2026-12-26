from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager, closing
from dataclasses import dataclass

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


@dataclass(slots=True)
class WebRuntime:
    searcher: BundleSearcher
    cache: QueryCache
    bundle_info: BundleInfo
    versions: list[VersionOption]
    archive_stats: ArchiveStats
    patch_summaries: dict[Channel, PatchSummary]
    asset_url: str = "/static/"
    favicon_ico: bytes | None = None
    voice: VoiceManager | None = None

    def voice_snapshot(self) -> VoiceSnapshot | None:
        return self.voice.snapshot() if self.voice is not None else None

    @property
    def voice_enabled(self) -> bool:
        return self.voice_snapshot() is not None

    @property
    def voice_revision(self) -> str | None:
        return snap.revision if (snap := self.voice_snapshot()) is not None else None

    def patch_summary(self, channel: Channel) -> PatchSummary:
        return self.patch_summaries.get(channel, self.patch_summaries["REL"])

    def close(self) -> None:
        self.cache.clear()
        self.searcher.close()


def _open_runtime(s: WebSettings) -> WebRuntime:
    searcher = BundleSearcher(
        s.bundle_dir, manifest_sha256=s.manifest_sha256, verify_checksums=s.verify_checksums
    )
    try:
        sqlite_path = searcher.bundle_dir / SQLITE_FILENAME
        version_rows, counts = read_sqlite_stats(sqlite_path)
        with closing(open_readonly_sqlite(sqlite_path)) as conn:
            row = conn.execute(
                "SELECT (SELECT COUNT(DISTINCT collection_id) FROM dialogue_collections), "
                "(SELECT COUNT(*) FROM speakers WHERE in_rel = 1 OR in_beta = 1)"
            ).fetchone()
            assert row is not None
        m, dlg = searcher.manifest, searcher.dialogue
        info = BundleInfo(
            manifest_sha256=searcher.manifest_sha256,
            short_sha=searcher.manifest_sha256[:8],
            built_at_utc=m.built_at_utc,
            latest_rel=m.latest_rel,
            previous_rel=m.previous_rel,
            latest_beta=m.latest_beta,
            previous_beta_base=m.previous_beta_base,
            effective_latest=m.effective_latest,
            has_beta=m.latest_beta is not None,
            has_rel_dialogue=dlg.has_dialogue("REL"),
            has_beta_dialogue=dlg.has_dialogue("BETA"),
            dev_mode=s.dev_mode,
        )
        stats = ArchiveStats(
            version_count=counts.versions,
            earliest_version=version_rows[0].label if version_rows else None,
            distinct_texts=counts.distinct_texts,
            excel_files=counts.excel_files,
            dialogue_collections=int(row[0]),
            dialogue_speakers=int(row[1]),
        )
        channels: tuple[Channel, ...] = ("REL", "BETA") if m.latest_beta else ("REL",)
        dlg_counts = counts.dialogue or {}
        patches = {
            ch: PatchSummary.from_bundle_stats(
                m,
                counts,
                ch,
                dialogue_cl_counts=dlg.changelog_summary_counts(channel=ch)
                if ch in dlg_counts
                else None,
            )
            for ch in channels
        }
        voice: VoiceManager | None = None
        if s.voice_dir is not None:
            voice = VoiceManager.from_local_dir(s.voice_dir)
        elif s.voice_url is not None:
            voice = VoiceManager.for_remote_url(
                s.voice_url, refresh_seconds=s.voice_refresh_seconds
            )
            voice.refresh_once()
    except Exception:
        searcher.close()
        raise
    fav_pair = (s.web_root / "public" / "favicon.ico", s.bundle_output_dir / "favicon.ico")
    fav = next(
        (p.read_bytes() for p in (fav_pair if s.dev_mode else reversed(fav_pair)) if p.is_file()),
        None,
    )
    return WebRuntime(
        searcher=searcher,
        cache=QueryCache(max_entries=s.cache_max_entries, max_concurrency=s.max_concurrency),
        bundle_info=info,
        versions=[VersionOption(label=r.label, channel=r.channel) for r in version_rows],
        archive_stats=stats,
        patch_summaries=patches,
        asset_url=s.asset_url,
        favicon_ico=fav,
        voice=voice,
    )


def build_runtime_lifespan(
    settings: WebSettings, *, sync_types: bool = False
) -> Callable[[Litestar], AbstractAsyncContextManager[None]]:
    @asynccontextmanager
    async def _lifespan(app: Litestar) -> AsyncGenerator[None]:
        if sync_types and (settings.web_root / "src").is_dir():
            await anyio.to_thread.run_sync(
                sync_typescript_types, settings.web_root / "src" / "generated" / "types.ts"
            )
        runtime = await anyio.to_thread.run_sync(_open_runtime, settings)
        app.state[RUNTIME_STATE_KEY] = runtime
        try:
            loader = app.plugins.get(VitePlugin).asset_loader
        except KeyError:
            loader = None
        if loader is not None and not loader.version_id.endswith(
            suffix := f":{runtime.bundle_info.short_sha}"
        ):
            loader.__dict__["version_id"] = f"{loader.version_id}{suffix}"
        try:
            async with anyio.create_task_group() as tg:
                if runtime.voice is not None and runtime.voice.should_poll:
                    tg.start_soon(runtime.voice.run_refresh_loop)
                try:
                    yield
                finally:
                    tg.cancel_scope.cancel()
        finally:
            app.state.pop(RUNTIME_STATE_KEY, None)
            with anyio.CancelScope(shield=True):
                await anyio.to_thread.run_sync(runtime.close)

    return _lifespan


async def provide_runtime(state: State) -> WebRuntime:
    if (runtime := state.get(RUNTIME_STATE_KEY)) is None:
        raise RuntimeError("WebRuntime is not initialized in application state")
    if not isinstance(runtime, WebRuntime):
        raise TypeError(f"Expected WebRuntime in application state, got {type(runtime).__name__}")
    return runtime
