from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager, closing, suppress
from dataclasses import dataclass

import anyio
import msgspec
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


def get_runtime(state: State) -> WebRuntime:
    if (rt := state.get(RUNTIME_STATE_KEY)) is None:
        raise RuntimeError("WebRuntime is not initialized in application state")
    if not isinstance(rt, WebRuntime):
        raise TypeError(f"Expected WebRuntime in application state, got {type(rt).__name__}")
    return rt


def _open_runtime(s: WebSettings) -> WebRuntime:
    sha_pin, vfy = s.manifest_sha256, s.verify_checksums
    searcher = BundleSearcher(s.bundle_dir, manifest_sha256=sha_pin, verify_checksums=vfy)
    try:
        db = searcher.bundle_dir / SQLITE_FILENAME
        v_rows, c = read_sqlite_stats(db)
        with closing(open_readonly_sqlite(db)) as conn:
            row = conn.execute(
                "SELECT (SELECT COUNT(DISTINCT collection_id) FROM dialogue_collections), "
                "(SELECT COUNT(*) FROM speakers WHERE in_rel = 1 OR in_beta = 1)"
            ).fetchone()
            assert row is not None
        m, dlg, sha = searcher.manifest, searcher.dialogue, searcher.manifest_sha256
        raw_info: dict[str, object] = {
            **{f.name: getattr(m, f.name) for f in msgspec.structs.fields(type(m))},
            "manifest_sha256": sha,
            "short_sha": sha[:8],
            "has_beta": m.latest_beta is not None,
            "has_rel_dialogue": dlg.has_dialogue("REL"),
            "has_beta_dialogue": dlg.has_dialogue("BETA"),
            "dev_mode": s.dev_mode,
        }
        info = msgspec.convert(raw_info, BundleInfo)
        v0, r0, r1 = (v_rows[0].label if v_rows else None), int(row[0]), int(row[1])
        stats = ArchiveStats(c.versions, v0, c.distinct_texts, c.excel_files, r0, r1)
        chs: tuple[Channel, ...] = ("REL", "BETA") if m.latest_beta else ("REL",)
        dlg_c, patches = c.dialogue or {}, dict[Channel, PatchSummary]()
        for ch in chs:
            dc = dlg.changelog_summary_counts(channel=ch) if ch in dlg_c else None
            patches[ch] = PatchSummary.from_bundle_stats(m, c, ch, dialogue_cl_counts=dc)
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
    favs = (s.web_root / "public" / "favicon.ico", s.bundle_output_dir / "favicon.ico")
    order = favs if s.dev_mode else reversed(favs)
    fav = next((p.read_bytes() for p in order if p.is_file()), None)
    cache = QueryCache(max_entries=s.cache_max_entries, max_concurrency=s.max_concurrency)
    vers = [VersionOption(r.label, r.channel, r.seq_idx) for r in v_rows]
    return WebRuntime(searcher, cache, info, vers, stats, patches, s.asset_url, fav, voice)


def build_runtime_lifespan(
    settings: WebSettings, *, sync_types: bool = False
) -> Callable[[Litestar], AbstractAsyncContextManager[None]]:
    @asynccontextmanager
    async def _lifespan(app: Litestar) -> AsyncGenerator[None]:
        if sync_types and (settings.web_root / "src").is_dir():
            tp = settings.web_root / "src" / "generated" / "types.ts"
            await anyio.to_thread.run_sync(sync_typescript_types, tp)
        rt = await anyio.to_thread.run_sync(_open_runtime, settings)
        app.state[RUNTIME_STATE_KEY] = rt
        with suppress(KeyError):
            ldr = app.plugins.get(VitePlugin).asset_loader
            if not ldr.version_id.endswith(sfx := f":{rt.bundle_info.short_sha}"):
                ldr.__dict__["version_id"] = f"{ldr.version_id}{sfx}"
        try:
            async with anyio.create_task_group() as tg:
                if rt.voice is not None and rt.voice.should_poll:
                    tg.start_soon(rt.voice.run_refresh_loop)
                try:
                    yield
                finally:
                    tg.cancel_scope.cancel()
        finally:
            app.state.pop(RUNTIME_STATE_KEY, None)
            with anyio.CancelScope(shield=True):
                await anyio.to_thread.run_sync(rt.close)

    return _lifespan
