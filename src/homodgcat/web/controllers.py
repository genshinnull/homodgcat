from __future__ import annotations

import gzip
import os
import stat
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable, Sequence
from pathlib import Path
from typing import Literal, NoReturn, TypedDict
from urllib.parse import quote, urlencode

import anyio
import msgspec
from litestar import MediaType, Request, Response, Router, get, route
from litestar.datastructures import State
from litestar.di import NamedDependency
from litestar.enums import HttpMethod
from litestar.exceptions import NotFoundException, ValidationException
from litestar.params import FromPath, FromQuery
from litestar.response import Stream
from litestar.types import ControllerRouterHandler
from litestar_vite.inertia import once, share

from homodgcat.core import types as ct
from homodgcat.core.tokenize import MAX_EXACT_TERMS, MAX_SEARCH_QUERY_CHARS
from homodgcat.query import MAX_AUTOCOMPLETE_QUERY_CHARS
from homodgcat.query import models as qm
from homodgcat.web import codec
from homodgcat.web import models as wm
from homodgcat.web.state import WebRuntime
from homodgcat.web.voice import LOCAL_VOICE_BASE_URL, etag_matches, parse_byte_range

type _Req = Request[object, object, State]
type _StatusItem = (
    qm.ChapterSummary
    | qm.ActivitySummary
    | qm.QuestTagSummary
    | qm.QuestSeriesSummary
    | qm.CollectionSummary
)

_KEY_ENC = msgspec.json.Encoder(order="deterministic")
_JSON_ENC = msgspec.json.Encoder()
_IMMUTABLE_CC = "public, max-age=604800, immutable"
_DAY_CC = "public, max-age=86400"
_NO_STORE = "no-store"
_VOICE_IMMUTABLE_CC = "public, max-age=31536000, immutable"
_MAX_SQLITE_INT = (1 << 63) - 1
_POOL_KINDS: tuple[ct.CollectionKind, ...] = ("talk_type", "global_dialog", "reminder")
_MODE_KINDS: tuple[ct.CollectionKind, ...] = ("homeworld", "gcg", "role_combat")
_BOUNDED_PREFIXES = tuple(f"{k}:" for k in sorted(ct.BOUNDED_COLLECTION_KINDS))
_VOICE_HDRS = {
    "Accept-Ranges": "bytes",
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Expose-Headers": "Content-Length, Content-Range, ETag",
}


class _CollArgs(TypedDict):
    channel: ct.Channel
    locale: ct.Locale
    secondary_locale: ct.Locale | None


class _ClFilter(TypedDict):
    channel: ct.Channel
    kind: ct.CollectionKind | None
    quest_family: ct.QuestFamily | None
    quest_tag: str | None


def normalize_robots_asset_prefix(asset_url: str) -> str | None:
    return f"/{s}/" if asset_url.startswith("/") and (s := asset_url.strip("/")) else None


def render_robots_txt(asset_url: str) -> str:
    pfx = normalize_robots_asset_prefix(asset_url)
    lines = [
        "# This website is optimized for human browsing only.",
        "# For programmatic or agentic access, download the source code",
        f"# ({wm.GITHUB_REPO_URL}) and the pre-built data bundle",
        f"# ({wm.BUNDLE_DOWNLOAD_URL}), or build your own locally.",
        "",
        "User-agent: *",
        "Allow: /$",
        *([f"Allow: {pfx}"] if pfx is not None else []),
        "Disallow: /",
    ]
    return "\n".join(lines) + "\n"


def _render_page(
    request: _Req, rt: WebRuntime, props: dict[str, object], *parts: str, title: str | None = None
) -> dict[str, object]:
    t = title or (" — ".join((*parts, wm.DEFAULT_SITE_TITLE)) if parts else wm.DEFAULT_SITE_TITLE)
    wm.set_page_meta(request, title=t)
    share(request, "bundle", once("bundle", lambda: rt.bundle_info))
    share(request, "supported_locales", once("supported_locales", lambda: list(ct.LOCALES)))
    share(request, "versions", once("versions", lambda: rt.versions))
    return props


def _bi(ch: ct.Channel, loc: ct.Locale, sec: ct.Locale | None) -> _CollArgs:
    return {"channel": ch, "locale": loc, "secondary_locale": sec}


def _not_found(msg: str, reason: wm.NotFoundReason, rid: str | None, ch: ct.Channel) -> NoReturn:
    raise wm.PageNotFoundError(msg, reason=reason, resource_id=rid, channel=ch)


def _text_limits(rt: WebRuntime) -> dict[str, object]:
    lim = rt.searcher.limits
    return {
        "max_exact_terms": MAX_EXACT_TERMS,
        "max_query_chars": MAX_SEARCH_QUERY_CHARS,
        "max_search_offset": lim.max_search_offset,
        "max_doc_keys_offset": lim.max_doc_keys_offset,
    }


def _cache_key(rt: WebRuntime, ns: str, payload: object) -> tuple[str, str, bytes]:
    return (rt.bundle_info.manifest_sha256, ns, _KEY_ENC.encode(payload))


async def _c[**P, T](rt: WebRuntime, fn: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs) -> T:
    ns = str(getattr(fn, "__qualname__", fn))
    return await rt.cache.run_cached(
        _cache_key(rt, ns, (args, kwargs)), lambda: fn(*args, **kwargs)
    )


async def _hc[**P, T](
    rt: WebRuntime, fn: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs
) -> T:
    try:
        return await _c(rt, fn, *args, **kwargs)
    except ValueError as exc:
        raise ValidationException(str(exc)) from exc


def _key_err(exc: KeyError) -> str:
    return exc.args[0] if len(exc.args) == 1 and isinstance(exc.args[0], str) else str(exc)


def _is_strict_excel_name(raw: str) -> bool:
    return (
        bool(raw)
        and len(raw) <= MAX_SEARCH_QUERY_CHARS
        and raw == raw.strip()
        and not raw.lower().endswith(".json")
    )


def _channel_match(
    info: wm.BundleInfo,
    other: ct.Channel,
    path: str,
    loc: ct.Locale,
    sec: ct.Locale | None = None,
    *,
    is_diff: bool = False,
) -> wm.NotFoundChannelMatch:
    params = [
        *((("channel", "BETA"),) if other == "BETA" else ()),
        *((("locale", "EN"),) if loc == "EN" else ()),
        *((("secondary", "1"),) if sec is not None else ()),
    ]
    url = f"{path}?{urlencode(params)}" if params else path
    ver = info.latest_beta if other == "BETA" else info.latest_rel
    return wm.NotFoundChannelMatch(channel=other, version=ver, url=url, is_diff=is_diff)


async def _excel_meta_raw(
    rt: WebRuntime, filename: str, ch: ct.Channel, loc: ct.Locale
) -> qm.ExcelFileResponse:
    return await _c(
        rt, rt.searcher.excel.get_file, filename, channel=ch, locale=loc, start_line=1, limit=0
    )


def _to_excel_meta(raw: qm.ExcelFileResponse, sec: ct.Locale | None) -> wm.ExcelFileMeta:
    return msgspec.structs.replace(
        msgspec.convert(raw, wm.ExcelFileMeta, from_attributes=True), secondary_locale=sec
    )


async def _raise_excel_404(
    rt: WebRuntime,
    filename: str,
    st: wm.ExcelFileQueryState | wm.ExcelDiffQueryState,
    exc: KeyError,
    *,
    for_diff: bool,
) -> NoReturn:
    info, match = rt.bundle_info, None
    if info.has_beta:
        other: ct.Channel = "BETA" if st.channel == "REL" else "REL"
        try:
            meta = await _excel_meta_raw(rt, filename, other, st.locale)
        except KeyError:
            meta = None
        if meta is not None:
            use_diff, t_loc = for_diff and meta.diff is not None, st.locale
            if for_diff and not use_diff:
                alt: ct.Locale = "EN" if st.locale == "CHS" else "CHS"
                try:
                    alt_m = await _excel_meta_raw(rt, filename, other, alt)
                except KeyError:
                    alt_m = None
                if alt_m is not None and alt_m.diff is not None:
                    use_diff, t_loc = True, alt
            enc = quote(meta.filename, safe="")
            path = f"/excel/{enc}/diff" if use_diff else f"/excel/{enc}"
            match = _channel_match(info, other, path, t_loc, st.secondary_locale, is_diff=use_diff)
    raise wm.PageNotFoundError(
        _key_err(exc),
        reason="excel_diff" if for_diff else "excel_file",
        resource_id=filename,
        channel=st.channel,
        other_channel_match=match,
    ) from exc


async def _load_dlg[T](
    rt: WebRuntime,
    ch: ct.Channel,
    loc: ct.Locale,
    reason: wm.NotFoundReason,
    rid: str | None,
    loader: Callable[[ct.Channel], Awaitable[T]],
    other_path: str | Callable[[T], str],
    sec: ct.Locale | None = None,
) -> T:
    try:
        return await loader(ch)
    except KeyError as exc:
        info, match = rt.bundle_info, None
        other: ct.Channel = "BETA" if ch == "REL" else "REL"
        if info.has_dialogue(other):
            try:
                other_data = await loader(other)
            except KeyError:
                other_data = None
            if other_data is not None:
                path = other_path if isinstance(other_path, str) else other_path(other_data)
                match = _channel_match(info, other, path, loc, sec)
        raise wm.PageNotFoundError(
            _key_err(exc), reason=reason, resource_id=rid, channel=ch, other_channel_match=match
        ) from exc


def _count_statuses(items: Sequence[_StatusItem]) -> qm.DialogueChangeFilterCounts:
    return qm.DialogueChangeFilterCounts(
        all=len(items),
        changed=sum(1 for i in items if i.changelog_status is not None),
        new=sum(1 for i in items if i.changelog_status == "new"),
    )


def _helper_headers(rt: WebRuntime, v: str | None) -> dict[str, str]:
    cc = _IMMUTABLE_CC if v is not None and v == rt.bundle_info.short_sha else _NO_STORE
    return {"Cache-Control": cc, "Vary": "Accept-Encoding"}


def _helper_resp[T](request: _Req, rt: WebRuntime, content: T) -> Response[T]:
    return Response(content, headers=_helper_headers(rt, request.query_params.get("v")))


def _accepts_gzip(request: _Req) -> bool:
    for item in request.headers.get("accept-encoding", "").split(","):
        parts = item.split(";")
        if parts[0].strip().lower() == "gzip":
            return codec.parse_q_value(parts[1:]) > 0.0
    return False


def _resolve_container_label(rt: WebRuntime, st: wm.TextSearchQueryState) -> str | None:
    if not rt.bundle_info.has_dialogue(st.channel):
        return None
    dlg, ch, loc = rt.searcher.dialogue, st.channel, st.locale
    try:
        if st.collection_id is not None:
            r = dlg.get_collection(st.collection_id, channel=ch, locale=loc, include_speakers=False)
            return r.collection.title or st.collection_id
        if st.chapter_id is not None:
            c = dlg.get_chapter(st.chapter_id, channel=ch, locale=loc).chapter
            return " · ".join(p for p in (c.num, c.title) if p) or f"Chapter {st.chapter_id}"
        if st.activity_id is not None:
            return (
                dlg.get_activity(st.activity_id, channel=ch, locale=loc).title
                or f"Activity {st.activity_id}"
            )
    except KeyError, ValueError:
        return None
    return None


async def _execute_text_search(
    rt: WebRuntime, request: _Req, *, changelog_mode: bool
) -> tuple[wm.TextSearchQueryState, qm.SearchResponse | None, str | None, str | None]:
    info = rt.bundle_info
    dec = codec.decode_text_search(
        request.query_params.multi_items(),
        has_beta=info.has_beta,
        limits=rt.searcher.limits,
        has_rel_dialogue=info.has_rel_dialogue,
        has_beta_dialogue=info.has_beta_dialogue,
        changelog_mode=changelog_mode,
    )
    st = dec.state
    if dec.error is not None:
        return st, None, dec.error, None
    label: str | None = None
    if (
        st.mode != "key"
        and info.has_dialogue(st.channel)
        and any(v is not None for v in (st.collection_id, st.chapter_id, st.activity_id))
    ):
        ck = _cache_key(
            rt,
            "container_label",
            (st.locale, st.channel, st.collection_id, st.chapter_id, st.activity_id),
        )
        label = await rt.cache.run_cached(
            ck, lambda: _resolve_container_label(rt, st), cache_none=False
        )
    try:
        if (lk := dec.key_lookup) is not None:
            resp = await _c(
                rt,
                rt.searcher.text.lookup_key,
                lk.text_key,
                locale=lk.locale,
                text_source=lk.text_source,
                channel=lk.channel,
                include_history=lk.include_history,
                secondary_locale=lk.secondary_locale,
            )
            return st, resp, None, label
        if dec.search_request is not None:
            return st, await _c(rt, rt.searcher.text.search, dec.search_request), None, label
    except ValueError as exc:
        return st, None, str(exc), label
    return st, None, None, label


def _search_title_parts(st: wm.TextSearchQueryState, *, changelog_mode: bool) -> tuple[str, ...]:
    sec = "Changelog" if changelog_mode else "Text Search"
    if st.mode == "fuzzy" and st.q.strip():
        return (" ".join(st.q.split())[:48], sec)
    if st.mode == "key" and st.key.strip():
        return (f"#{' '.join(st.key.split())[:48]}", sec)
    return (sec,)


def _iter_stems(items: Sequence[qm.ConversationView | qm.RedactedTalkView]) -> Iterable[str]:
    return (v.source_file for item in items for line in item.lines for v in line.voices)


def _collection_stems(
    bounded: qm.BoundedCollectionContent | None,
    pool_page: qm.PoolPageResponse | None,
    pool_window: qm.PoolWindowResponse | None,
    redacted_page: qm.RedactedTalksPageResponse | None,
) -> Iterable[str]:
    groups: list[Sequence[qm.ConversationView | qm.RedactedTalkView]] = []
    if isinstance(bounded, qm.QuestCollectionContent):
        for sub in bounded.subquests:
            groups.extend((sub.conversations, sub.redacted_talks))
        groups.extend((bounded.unattached_conversations, bounded.unattached_redacted_talks))
    elif isinstance(bounded, qm.FlatCollectionContent):
        groups.extend((bounded.conversations, bounded.redacted_talks))
    if pool_page:
        groups.extend((pool_page.conversations, pool_page.redacted_talks))
    if pool_window:
        groups.append(pool_window.conversations)
    if redacted_page:
        groups.append(redacted_page.talks)
    return (s for g in groups for s in _iter_stems(g))


async def _resolve_voice(
    rt: WebRuntime, ns: str, key: tuple[object, ...], stems: Callable[[], Iterable[str]]
) -> tuple[wm.VoiceConfigView | None, dict[str, dict[str, str]]]:
    if (snap := rt.voice_snapshot()) is None:
        return None, {}
    audio = await rt.cache.run_cached(
        _cache_key(rt, ns, (*key, snap.revision)), lambda: snap.index.resolve_stems(stems())
    )
    return snap.config, audio


class _VoicePlan(msgspec.Struct, frozen=True):
    status: int
    size: int
    etag: str
    start: int = 0
    length: int = 0
    body: bytes | None = None


def _prepare_voice(
    path: Path, rng: str | None, inm: str | None, ifr: str | None, *, head: bool
) -> _VoicePlan | None:
    try:
        with path.open("rb") as fh:
            st = os.fstat(fh.fileno())
            if not stat.S_ISREG(st.st_mode):
                return None
            size, etag = st.st_size, f'"{st.st_size:x}-{st.st_mtime_ns:x}"'
            if etag_matches(inm, etag):
                return _VoicePlan(304, size, etag)
            eff = None if (rng and ifr and not etag_matches(ifr, etag)) else rng
            start, length, status = 0, size, 200
            if eff:
                parsed = parse_byte_range(eff, size)
                if parsed == "unsatisfiable":
                    return _VoicePlan(416, size, etag)
                if parsed != "ignore":
                    start, length, status = parsed.start, parsed.end - parsed.start + 1, 206
            body: bytes | None = None
            if head or length == 0:
                body = b""
            elif length <= 512 * 1024:
                if start > 0:
                    fh.seek(start)
                body = fh.read(length)
            return _VoicePlan(status, size, etag, start, length, body)
    except OSError:
        return None


async def _stream_voice(path: Path, start: int, length: int) -> AsyncGenerator[bytes]:
    fh = await anyio.to_thread.run_sync(lambda: path.open("rb"))
    try:
        if start > 0:
            await anyio.to_thread.run_sync(fh.seek, start)
        rem = length
        while rem > 0 and (chunk := await anyio.to_thread.run_sync(fh.read, min(65_536, rem))):
            rem -= len(chunk)
            yield chunk
    finally:
        with anyio.CancelScope(shield=True):
            await anyio.to_thread.run_sync(fh.close)


@get("/health", name="health", include_in_schema=False)
async def _health(runtime: NamedDependency[WebRuntime]) -> Response[dict[str, object]]:
    s, info, snap = runtime.cache.stats(), runtime.bundle_info, runtime.voice_snapshot()
    body: dict[str, object] = {
        "status": "ok",
        "bundle_short_sha": info.short_sha,
        "latest_rel": info.latest_rel,
        "latest_beta": info.latest_beta,
        "cache_hits": s.hits,
        "cache_misses": s.misses,
        "cache_coalesced": s.coalesced,
        "cache_size": s.size,
        "voice_enabled": snap is not None,
        "voice_revision": snap.revision if snap else None,
    }
    return Response(body, headers={"Cache-Control": _NO_STORE})


@get("/robots.txt", name="robots_txt", include_in_schema=False)
async def _robots(runtime: NamedDependency[WebRuntime]) -> Response[str]:
    return Response(
        render_robots_txt(runtime.asset_url),
        media_type=MediaType.TEXT,
        headers={"Cache-Control": _DAY_CC},
    )


@get("/favicon.ico", name="favicon_ico", include_in_schema=False)
async def _favicon(runtime: NamedDependency[WebRuntime]) -> Response[bytes]:
    if runtime.favicon_ico is None:
        raise NotFoundException("Favicon not found")
    return Response(
        runtime.favicon_ico, media_type="image/x-icon", headers={"Cache-Control": _DAY_CC}
    )


@route(
    f"{LOCAL_VOICE_BASE_URL}/{{lang:str}}/{{audio_path:path}}",
    http_method=[HttpMethod.GET, HttpMethod.HEAD],
    name="local_voice_audio",
    include_in_schema=False,
)
async def _serve_voice(
    request: Request[object, object, State],
    runtime: NamedDependency[WebRuntime],
    lang: FromPath[str],
    audio_path: FromPath[str],
    v: FromQuery[str | None] = None,
) -> Response[bytes] | Stream:
    voice = runtime.voice
    if voice is None or voice.local_dir is None:
        raise NotFoundException("Voice audio not available")
    resolved = await anyio.to_thread.run_sync(
        voice.resolve_local_file, lang, audio_path.removeprefix("/")
    )
    if resolved is None:
        raise NotFoundException("Voice audio file not found")
    path, mime = resolved
    h = request.headers
    plan = await anyio.to_thread.run_sync(
        lambda: _prepare_voice(
            path,
            h.get("range"),
            h.get("if-none-match"),
            h.get("if-range"),
            head=request.method == "HEAD",
        )
    )
    if plan is None:
        raise NotFoundException("Voice audio file not found")
    cc = _VOICE_IMMUTABLE_CC if v and v.strip() else "no-cache"
    if plan.status == 304:
        return Response(
            b"", status_code=304, headers=_VOICE_HDRS | {"ETag": plan.etag, "Cache-Control": cc}
        )
    if plan.status == 416:
        hdrs = _VOICE_HDRS | {"Content-Range": f"bytes */{plan.size}", "Cache-Control": _NO_STORE}
        return Response(b"", status_code=416, media_type=MediaType.TEXT, headers=hdrs)
    hdrs = _VOICE_HDRS | {
        "Content-Length": str(plan.length),
        "ETag": plan.etag,
        "Cache-Control": cc,
    }
    if plan.status == 206:
        hdrs["Content-Range"] = f"bytes {plan.start}-{plan.start + plan.length - 1}/{plan.size}"
    if plan.body is not None:
        return Response(plan.body, status_code=plan.status, media_type=mime, headers=hdrs)
    return Stream(
        _stream_voice(path, plan.start, plan.length),
        status_code=plan.status,
        media_type=mime,
        headers=hdrs,
    )


def _dlg_ch_loc(request: _Req, rt: WebRuntime) -> tuple[ct.Channel, ct.Locale]:
    info = rt.bundle_info
    ch = codec.parse_page_channel(
        request.query_params.getall("channel", []),
        has_beta=info.has_beta_dialogue,
        has_rel=info.has_rel_dialogue,
    )
    return ch, codec.parse_locale(request.query_params.get("locale"))


@get("/", name="home", component="Home")
async def _home(
    request: Request[object, object, State], runtime: NamedDependency[WebRuntime]
) -> dict[str, object]:
    info = runtime.bundle_info
    ch = codec.parse_page_channel(
        request.query_params.getall("channel", []), has_beta=info.has_beta
    )
    parts = [
        *([f"REL {info.latest_rel}"] if info.latest_rel else []),
        *([f"BETA {info.latest_beta}"] if info.latest_beta else []),
    ]
    props: dict[str, object] = {
        "channel": ch,
        "archive_stats": runtime.archive_stats,
        "patch_summary": runtime.patch_summary(ch),
    }
    title = f"{wm.DEFAULT_SITE_TITLE} — {' / '.join(parts)}" if parts else wm.DEFAULT_SITE_TITLE
    return _render_page(request, runtime, props, title=title)


@get("/text", name="text_search", component="TextSearch")
async def _text_search(
    request: Request[object, object, State], runtime: NamedDependency[WebRuntime]
) -> dict[str, object]:
    st, resp, err, lbl = await _execute_text_search(runtime, request, changelog_mode=False)
    props: dict[str, object] = {
        **_text_limits(runtime),
        "state": st,
        "response": resp,
        "error": err,
        "active_container_label": lbl,
    }
    return _render_page(request, runtime, props, *_search_title_parts(st, changelog_mode=False))


@get("/dialogue", name="dialogue_index", component="DialogueIndex")
async def _dialogue_index(
    request: Request[object, object, State], runtime: NamedDependency[WebRuntime]
) -> dict[str, object]:
    info, dlg = runtime.bundle_info, runtime.searcher.dialogue
    st = codec.decode_dialogue_index(
        request.query_params.multi_items(),
        limits=runtime.searcher.limits,
        has_beta=info.has_beta_dialogue,
        has_rel=info.has_rel_dialogue,
    )
    ch, loc = st.channel, st.locale
    props: dict[str, object] = {
        "state": st,
        "counts": await _c(runtime, dlg.browse_counts, channel=ch),
        "filter_counts": None,
        "quests_page": None,
        "collections_page": None,
        "quest_tags": [],
        "chapters": [],
        "quest_series": [],
        "activities": [],
        "anecdotes": [],
        "collections": [],
        "pools": [],
    }
    if st.tab == "quests" and st.quests_view != "series":
        qp = await _c(
            runtime,
            dlg.list_quests,
            channel=ch,
            locale=loc,
            quest_family=st.quest_family,
            query=st.q or None,
            include_empty=True,
            change_filter=st.change,
            limit=st.limit,
            offset=(st.page - 1) * st.limit,
        )
        props["filter_counts"], props["quests_page"] = qp.filter_counts, qp
    elif st.tab == "npc":
        cp = await _c(
            runtime,
            dlg.list_collections_page,
            "npc",
            channel=ch,
            locale=loc,
            query=st.q or None,
            change=st.change,
            page=st.page,
            limit=st.limit,
        )
        props["filter_counts"], props["collections_page"] = cp.change_counts, cp
    else:
        tab_key = "series" if st.tab == "quests" else st.tab
        simple: dict[str, tuple[str, Callable[..., Sequence[_StatusItem]]]] = {
            "chapters": ("chapters", dlg.list_chapters),
            "series": ("quest_series", dlg.list_quest_series),
            "tags": ("quest_tags", dlg.list_quest_tags),
            "events": ("activities", dlg.list_activities),
        }
        if tab_key in simple:
            field, fn = simple[tab_key]
            rows: Sequence[_StatusItem] = await _c(runtime, fn, channel=ch, locale=loc)
        else:
            kind_tabs: dict[str, tuple[str, tuple[ct.CollectionKind, ...], bool]] = {
                "anecdotes": ("anecdotes", ("anecdote",), False),
                "modes": ("collections", _MODE_KINDS, False),
                "pools": ("pools", _POOL_KINDS, True),
            }
            field, kinds, sort_pools = kind_tabs[tab_key]

            def _load_kinds() -> list[qm.CollectionSummary]:
                items = [
                    c for k in kinds for c in dlg.list_collections(channel=ch, locale=loc, kind=k)
                ]
                if sort_pools:
                    items.sort(
                        key=lambda i: (-i.line_count, -i.redacted_line_count, i.collection_id)
                    )
                return items

            rows = await runtime.cache.run_cached(
                _cache_key(runtime, f"dialogue_{tab_key}", (ch, loc)), _load_kinds
            )
        props["filter_counts"], props[field] = _count_statuses(rows), rows
    return _render_page(request, runtime, props, "Dialogue")


def _int_dlg_route(
    seg: str,
    comp: str,
    reason: wm.NotFoundReason,
    prop: Literal["chapter", "series", "activity"],
    label: str,
    min_id: int,
) -> ControllerRouterHandler:
    @get(f"/dialogue/{seg}/{{entity_id:int}}", name=reason, component=comp)
    async def _handler(
        request: Request[object, object, State],
        runtime: NamedDependency[WebRuntime],
        entity_id: FromPath[int],
    ) -> dict[str, object]:
        ch, loc = _dlg_ch_loc(request, runtime)
        if entity_id < min_id or entity_id > _MAX_SQLITE_INT:
            _not_found(f"{label} not found: {entity_id}", reason, str(entity_id), ch)
        dlg = runtime.searcher.dialogue

        def _fetch(c: ct.Channel) -> Awaitable[object]:
            if prop == "chapter":
                return _c(runtime, dlg.get_chapter, entity_id, channel=c, locale=loc)
            if prop == "series":
                return _c(runtime, dlg.get_quest_series, entity_id, channel=c, locale=loc)
            return _c(runtime, dlg.get_activity, entity_id, channel=c, locale=loc)

        data = await _load_dlg(
            runtime, ch, loc, reason, str(entity_id), _fetch, f"/dialogue/{seg}/{entity_id}"
        )
        if isinstance(data, qm.ChapterResponse):
            heading = (
                " ".join(p for p in (data.chapter.num, data.chapter.title) if p)
                or f"Chapter {entity_id}"
            )
        elif isinstance(data, qm.QuestSeriesResponse):
            heading = data.series.title or f"Series {entity_id}"
        else:
            assert isinstance(data, qm.ActivityResponse)
            heading = data.title or f"Activity {entity_id}"
        return _render_page(
            request, runtime, {"channel": ch, "locale": loc, prop: data}, heading, "Dialogue"
        )

    return _handler


@get("/dialogue/tags/{tag:str}", name="dialogue_tag", component="DialogueTag")
async def _dialogue_tag(
    request: Request[object, object, State],
    runtime: NamedDependency[WebRuntime],
    tag: FromPath[str],
) -> dict[str, object]:
    ch, loc = _dlg_ch_loc(request, runtime)
    if len(tag) > MAX_SEARCH_QUERY_CHARS:
        _not_found(f"Quest tag not found: {tag}", "dialogue_tag", tag.strip() or None, ch)
    dlg = runtime.searcher.dialogue
    tag_data = await _load_dlg(
        runtime,
        ch,
        loc,
        "dialogue_tag",
        tag.strip() or None,
        lambda c: _c(runtime, dlg.get_quest_tag, tag, channel=c, locale=loc),
        lambda d: f"/dialogue/tags/{quote(d.tag, safe=':')}",
    )
    all_tags = await _c(runtime, dlg.list_quest_tags, channel=ch, locale=loc)
    return _render_page(
        request,
        runtime,
        {"channel": ch, "locale": loc, "tag_data": tag_data, "all_tags": all_tags},
        tag_data.tag,
        "Dialogue",
    )


@get(
    "/dialogue/collections/{collection_id:str}",
    name="dialogue_collection",
    component="DialogueCollection",
)
async def _dialogue_collection(
    request: Request[object, object, State],
    runtime: NamedDependency[WebRuntime],
    collection_id: FromPath[str],
) -> dict[str, object]:
    info, dlg = runtime.bundle_info, runtime.searcher.dialogue
    st, error = codec.decode_dialogue_collection(
        request.query_params.multi_items(),
        limits=runtime.searcher.limits,
        has_beta=info.has_beta_dialogue,
        has_rel=info.has_rel_dialogue,
    )
    if len(collection_id) > MAX_SEARCH_QUERY_CHARS:
        _not_found(
            f"Dialogue collection not found: {collection_id}",
            "dialogue_collection",
            collection_id.strip() or None,
            st.channel,
        )
    exp_bnd = collection_id.startswith(_BOUNDED_PREFIXES)
    ctx = _bi(st.channel, st.locale, st.secondary_locale)

    def _det(c: ct.Channel, spk: bool) -> Awaitable[qm.CollectionDetail]:
        return _c(
            runtime,
            dlg.get_collection,
            collection_id,
            **_bi(c, st.locale, st.secondary_locale),
            include_speakers=spk,
        )

    detail = await _load_dlg(
        runtime,
        st.channel,
        st.locale,
        "dialogue_collection",
        collection_id.strip() or None,
        lambda c: _det(c, exp_bnd),
        f"/dialogue/collections/{quote(collection_id, safe=':')}",
        st.secondary_locale,
    )
    if detail.is_bounded and not exp_bnd:
        detail = await _det(st.channel, True)

    is_redacted = (
        not detail.is_bounded
        and st.view == "redacted"
        and detail.collection.redacted_line_count > 0
    )
    if not is_redacted and st.view != "conversations":
        st = msgspec.structs.replace(st, view="conversations")
    bounded: qm.BoundedCollectionContent | None = None
    pool_page: qm.PoolPageResponse | None = None
    pool_window: qm.PoolWindowResponse | None = None
    redacted_page: qm.RedactedTalksPageResponse | None = None
    offset = (st.page - 1) * st.limit
    if detail.is_bounded:
        bounded = await _c(
            runtime, dlg.get_collection_content, collection_id, **ctx, include_changes=st.changes
        )
    elif is_redacted:
        redacted_page = await _c(
            runtime,
            dlg.get_redacted_talks_page,
            collection_id,
            **ctx,
            limit=st.limit,
            offset=offset,
        )
    else:
        if st.node is not None:
            try:
                pool_window = await _c(
                    runtime,
                    dlg.get_pool_window,
                    collection_id,
                    st.node,
                    **ctx,
                    radius=st.radius,
                    include_changes=st.changes,
                )
            except KeyError:
                error = f"Dialog node #{st.node} not found in {collection_id}"
        if pool_window is None:
            pool_page = await _c(
                runtime,
                dlg.get_pool_page,
                collection_id,
                **ctx,
                limit=st.limit,
                offset=offset,
                changes_only=st.changes,
            )

    v_key = (collection_id, msgspec.structs.replace(st, speaker=None, cue=None, conv=None))
    v_cfg, v_audio = await _resolve_voice(
        runtime,
        "dialogue_collection_voice",
        v_key,
        lambda: _collection_stems(bounded, pool_page, pool_window, redacted_page),
    )
    props: dict[str, object] = {
        "state": st,
        "detail": detail,
        "bounded_content": bounded,
        "pool_page": pool_page,
        "pool_window": pool_window,
        "redacted_page": redacted_page,
        "error": error,
        "voice_config": v_cfg,
        "voice_audio": v_audio,
    }
    return _render_page(
        request, runtime, props, detail.collection.title or collection_id, "Dialogue"
    )


@get(
    "/dialogue/conversations/{conversation_key:path}",
    name="dialogue_conversation",
    component="DialogueConversation",
)
async def _dialogue_conversation(
    request: Request[object, object, State],
    runtime: NamedDependency[WebRuntime],
    conversation_key: FromPath[str],
) -> dict[str, object]:
    ch, loc = _dlg_ch_loc(request, runtime)
    sec = codec.parse_secondary_locale(request.query_params.get("secondary"), loc)
    key = conversation_key.lstrip("/")
    if len(key) > MAX_SEARCH_QUERY_CHARS:
        _not_found(
            f"Conversation not found: {key}", "dialogue_conversation", key.strip() or None, ch
        )
    enc = "/".join(quote(p, safe=":") for p in key.split("/"))
    data = await _load_dlg(
        runtime,
        ch,
        loc,
        "dialogue_conversation",
        key.strip() or None,
        lambda c: _c(runtime, runtime.searcher.dialogue.get_conversation, key, **_bi(c, loc, sec)),
        f"/dialogue/conversations/{enc}",
        sec,
    )
    v_cfg, v_audio = await _resolve_voice(
        runtime,
        "dialogue_conversation_voice",
        (key, ch, loc, sec),
        lambda: _iter_stems((data.conversation,)),
    )
    props: dict[str, object] = {
        **_bi(ch, loc, sec),
        "data": data,
        "voice_config": v_cfg,
        "voice_audio": v_audio,
    }
    return _render_page(request, runtime, props, data.collection_title or key, "Dialogue")


@get("/excel", name="excel_index", component="ExcelIndex")
async def _excel_index(
    request: Request[object, object, State], runtime: NamedDependency[WebRuntime]
) -> dict[str, object]:
    st = codec.decode_excel_index(
        request.query_params.multi_items(), has_beta=runtime.bundle_info.has_beta
    )
    data = await _c(
        runtime, runtime.searcher.excel.list_files, channel=st.channel, locale=st.locale
    )
    return _render_page(request, runtime, {"state": st, "data": data}, "Excel Tables")


@get("/excel/{filename:str}", name="excel_file", component="ExcelFile")
async def _excel_file(
    request: Request[object, object, State],
    runtime: NamedDependency[WebRuntime],
    filename: FromPath[str],
) -> dict[str, object]:
    st, error = codec.decode_excel_file(
        request.query_params.multi_items(), has_beta=runtime.bundle_info.has_beta
    )
    if not _is_strict_excel_name(filename):
        _not_found(
            f"Excel file not found: {filename}", "excel_file", filename.strip() or None, st.channel
        )
    ex, ctx = runtime.searcher.excel, _bi(st.channel, st.locale, st.secondary_locale)
    records: qm.ExcelRecordsResponse | None = None
    file_meta: wm.ExcelFileMeta | None = None
    try:
        if st.view == "records":
            if error is None:
                try:
                    records = await _c(
                        runtime,
                        ex.get_records,
                        filename,
                        **ctx,
                        query=st.q or None,
                        scope="text",
                        around_line=st.line,
                        record_id=st.record,
                        page=st.page,
                        limit=st.limit,
                    )
                except KeyError as exc:
                    if st.record is None or _key_err(exc).startswith("Excel file not found:"):
                        raise
                    error = f"Record #{st.record} not found in {filename}"
                except ValueError as exc:
                    error = str(exc)
            if records is None:
                records = await _c(
                    runtime, ex.get_records, filename, **ctx, scope="text", page=1, limit=st.limit
                )
        else:
            file_meta = _to_excel_meta(
                await _excel_meta_raw(runtime, filename, st.channel, st.locale), st.secondary_locale
            )
    except KeyError as exc:
        await _raise_excel_404(runtime, filename, st, exc, for_diff=False)

    name = records.filename if records else file_meta.filename if file_meta else filename
    props: dict[str, object] = {
        "filename": name,
        "state": st,
        "records_data": records,
        "file_meta": file_meta,
        "error": error,
    }
    return _render_page(request, runtime, props, name, "Excel")


@get("/excel/{filename:str}/diff", name="excel_diff", component="ExcelDiff")
async def _excel_diff(
    request: Request[object, object, State],
    runtime: NamedDependency[WebRuntime],
    filename: FromPath[str],
) -> dict[str, object]:
    st, error = codec.decode_excel_diff(
        request.query_params.multi_items(), has_beta=runtime.bundle_info.has_beta
    )
    if not _is_strict_excel_name(filename):
        _not_found(
            f"Excel file not found: {filename}", "excel_diff", filename.strip() or None, st.channel
        )
    try:
        raw_meta = await _excel_meta_raw(runtime, filename, st.channel, st.locale)
    except KeyError as exc:
        await _raise_excel_404(runtime, filename, st, exc, for_diff=True)
    file_meta = _to_excel_meta(raw_meta, st.secondary_locale)
    diff: qm.ExcelDiffResponse | None = None
    counterpart: qm.ExcelDiffCounts | None = None
    if file_meta.diff is not None:
        ex, ctx = runtime.searcher.excel, _bi(st.channel, st.locale, st.secondary_locale)
        if error is None:
            try:
                diff = await _c(
                    runtime,
                    ex.get_diff,
                    filename,
                    **ctx,
                    change_kind=st.kind,
                    field=st.field,
                    query=st.q or None,
                    limit=st.limit,
                    offset=(st.page - 1) * st.limit,
                )
            except ValueError as exc:
                error = str(exc)
        if diff is None:
            diff = await _c(runtime, ex.get_diff, filename, **ctx, limit=st.limit, offset=0)
    else:
        alt: ct.Locale = "EN" if st.locale == "CHS" else "CHS"
        counterpart = (await _excel_meta_raw(runtime, filename, st.channel, alt)).diff

    props: dict[str, object] = {
        "filename": file_meta.filename,
        "state": st,
        "diff": diff,
        "file_meta": file_meta,
        "counterpart_diff": counterpart,
        "error": error,
    }
    return _render_page(request, runtime, props, f"{file_meta.filename} Diff", "Excel")


@get(
    ["/changelog", "/changelog/text", "/changelog/excel", "/changelog/dialogue"],
    name="changelog",
    component="Changelog",
)
async def _changelog(
    request: Request[object, object, State], runtime: NamedDependency[WebRuntime]
) -> dict[str, object]:
    path, info = request.url.path.rstrip("/"), runtime.bundle_info
    tab: wm.ChangelogTab = (
        "excel"
        if path == "/changelog/excel"
        else "dialogue"
        if path == "/changelog/dialogue"
        else "text"
    )
    props: dict[str, object] = {
        **_text_limits(runtime),
        "active_tab": tab,
        "response": None,
        "error": None,
        "active_container_label": None,
        "dialogue_state": None,
        "dialogue_changelog": None,
        "dialogue_added_speakers": [],
        "dialogue_redacted_voice_cues": [],
        "dialogue_has_redacted_voice_cues": False,
        "dialogue_quest_tags": [],
        "excel_state": None,
        "excel_changelog": None,
    }
    if tab == "text":
        st, resp, err, lbl = await _execute_text_search(runtime, request, changelog_mode=True)
        props |= {
            "patch_summary": runtime.patch_summary(st.channel),
            "state": st,
            "response": resp,
            "error": err,
            "active_container_label": lbl,
        }
        return _render_page(request, runtime, props, *_search_title_parts(st, changelog_mode=True))
    if tab == "excel":
        es = codec.decode_excel_changelog(
            request.query_params.multi_items(), has_beta=info.has_beta
        )
        ch, title = es.channel, "Excel Changelog"
        props["excel_state"] = es
        props["excel_changelog"] = await _c(
            runtime, runtime.searcher.excel.changelog, channel=es.channel, locale=es.locale
        )
    else:
        ds = codec.decode_dialogue_changelog(
            request.query_params.multi_items(),
            has_beta=info.has_beta_dialogue,
            has_rel=info.has_rel_dialogue,
        )
        if info.has_dialogue(ds.channel):
            dlg = runtime.searcher.dialogue
            cf: _ClFilter = {
                "channel": ds.channel,
                "kind": ds.kind,
                "quest_family": ds.quest_family,
                "quest_tag": ds.quest_tag,
            }
            props["dialogue_changelog"] = await _c(runtime, dlg.changelog, **cf, locale=ds.locale)
            props["dialogue_added_speakers"] = await _c(
                runtime, dlg.changelog_added_speakers, **cf, locale=ds.locale
            )
            has_cues = await _c(runtime, dlg.has_changelog_redacted_voice_cues, channel=ds.channel)
            props["dialogue_has_redacted_voice_cues"] = has_cues
            if has_cues:
                props["dialogue_redacted_voice_cues"] = await _c(
                    runtime, dlg.changelog_redacted_voice_cues, **cf
                )
            elif ds.view == "redacted_voice":
                ds = msgspec.structs.replace(ds, view="collections")
            props["dialogue_quest_tags"] = await _c(
                runtime,
                dlg.changelog_quest_tags,
                channel=ds.channel,
                locale=ds.locale,
                quest_family=ds.quest_family,
            )
        ch, title = ds.channel, "Dialogue Changelog"
        props["dialogue_state"] = ds
    props |= {
        "patch_summary": runtime.patch_summary(ch),
        "state": wm.TextSearchQueryState.default(channel=ch, changelog="all"),
    }
    return _render_page(request, runtime, props, title)


def _helper_ch_loc(
    request: _Req, rt: WebRuntime, errors: list[str], *, dialogue: bool = False
) -> tuple[ct.Channel, ct.Locale]:
    info = rt.bundle_info
    ch = codec.parse_channel(
        request.query_params.getall("channel", []),
        has_beta=info.has_beta_dialogue if dialogue else info.has_beta,
        has_rel=info.has_rel_dialogue if dialogue else True,
        errors=errors,
    )
    return ch, codec.parse_locale(request.query_params.get("locale"), errors)


def _req_str(value: str | None, name: str, errors: list[str], *, strip: bool = True) -> str:
    raw = "" if value is None else (value.strip() if strip else value)
    if not raw.strip():
        errors.append(f"{name} must not be empty")
    elif len(raw) > MAX_SEARCH_QUERY_CHARS:
        errors.append(f"{name} cannot exceed {MAX_SEARCH_QUERY_CHARS} characters")
    return raw


@get(["/autocomplete/speakers", "/autocomplete/collections", "/autocomplete/excel-files"])
async def _autocomplete(
    request: Request[object, object, State],
    runtime: NamedDependency[WebRuntime],
    q: FromQuery[str] = "",
    limit: FromQuery[int] = 10,
) -> Response[dict[str, object]]:
    kind, errors = request.url.path.rsplit("/", 1)[-1], list[str]()
    if kind == "excel-files":
        ch = codec.parse_channel(
            request.query_params.getall("channel", []),
            has_beta=runtime.bundle_info.has_beta,
            errors=errors,
        )
        loc: ct.Locale = "CHS"
    else:
        ch, loc = _helper_ch_loc(request, runtime, errors, dialogue=True)
    raw_inc = (request.query_params.get("include_series") or "").strip().lower()
    if kind == "collections" and raw_inc not in {"", "1", "true", "0", "false"}:
        errors.append("Invalid include_series parameter.")
    if errors:
        raise ValidationException(errors[0])
    max_lim = runtime.searcher.limits.max_autocomplete_limit
    if limit < 0 or (max_lim is not None and limit > max_lim):
        raise ValidationException(
            "limit must be non-negative" if limit < 0 else f"limit cannot exceed {max_lim}"
        )
    if len(cq := q.strip()) > MAX_AUTOCOMPLETE_QUERY_CHARS:
        raise ValidationException(f"query cannot exceed {MAX_AUTOCOMPLETE_QUERY_CHARS} characters")
    items: object = []
    if cq:
        dlg, ex = runtime.searcher.dialogue, runtime.searcher.excel
        if kind == "speakers":
            items = await _hc(
                runtime, dlg.autocomplete_speakers, cq, channel=ch, locale=loc, limit=limit
            )
        elif kind == "collections":
            items = await _hc(
                runtime,
                dlg.autocomplete_collections,
                cq,
                channel=ch,
                locale=loc,
                limit=limit,
                include_series=raw_inc not in {"0", "false"},
            )
        else:
            items = await _hc(runtime, ex.autocomplete_files, cq, channel=ch, limit=limit)
    return _helper_resp(request, runtime, {"items": items})


@get("/text/doc-keys")
async def _doc_keys(
    request: Request[object, object, State], runtime: NamedDependency[WebRuntime]
) -> Response[qm.DocKeysResponse]:
    info = runtime.bundle_info
    try:
        req = codec.decode_doc_keys_request(
            request.query_params.multi_items(),
            has_beta=info.has_beta,
            limits=runtime.searcher.limits,
            has_rel_dialogue=info.has_rel_dialogue,
            has_beta_dialogue=info.has_beta_dialogue,
        )
    except ValueError as exc:
        raise ValidationException(str(exc)) from exc
    return _helper_resp(request, runtime, await _hc(runtime, runtime.searcher.text.doc_keys, req))


@get("/text/key-history")
async def _key_history(
    request: Request[object, object, State], runtime: NamedDependency[WebRuntime]
) -> Response[qm.KeyHistoryResponse]:
    qp, errors = request.query_params, list[str]()
    ch, loc = _helper_ch_loc(request, runtime, errors)
    sec = codec.parse_secondary_locale(qp.get("secondary"), loc, errors)
    raw_src = qp.get("text_source")
    src = codec.parse_text_source(raw_src, errors)
    if src is None and (raw_src is None or not raw_src.strip()):
        errors.append(f"Invalid text_source: {raw_src!r}")
    key = _req_str(qp.get("text_key"), "text_key", errors)
    if errors:
        raise ValidationException(errors[0])
    assert src is not None
    body = await _hc(
        runtime,
        runtime.searcher.text.history,
        locale=loc,
        text_source=src,
        text_key=key,
        channel=ch,
        secondary_locale=sec,
    )
    return _helper_resp(request, runtime, body)


@get("/dialogue/collection-speakers")
async def _collection_speakers(
    request: Request[object, object, State], runtime: NamedDependency[WebRuntime]
) -> Response[wm.CollectionSpeakersResponse]:
    qp, errors = request.query_params, list[str]()
    ch, loc = _helper_ch_loc(request, runtime, errors, dialogue=True)
    coll = _req_str(qp.get("collection"), "collection", errors, strip=False)
    if errors:
        raise ValidationException(errors[0])
    if coll != coll.strip():
        raise NotFoundException(f"Dialogue collection not found: {coll}")
    try:
        items = await _hc(
            runtime, runtime.searcher.dialogue.get_collection_speakers, coll, channel=ch, locale=loc
        )
    except KeyError as exc:
        raise NotFoundException(_key_err(exc)) from exc
    return _helper_resp(
        request,
        runtime,
        wm.CollectionSpeakersResponse(collection_id=coll, channel=ch, locale=loc, items=items),
    )


@get(["/dialogue/changelog-speaker-collections", "/dialogue/changelog-redacted-voice-collections"])
async def _cl_collections(
    request: Request[object, object, State], runtime: NamedDependency[WebRuntime]
) -> Response[dict[str, object]]:
    qp, errors = request.query_params, list[str]()
    ch, loc = _helper_ch_loc(request, runtime, errors, dialogue=True)
    rk = codec.parse_collection_kind(qp.get("kind"), errors)
    rf = codec.parse_quest_family(qp.get("family"), errors)
    rt_tag: str | None = None
    if (raw_tag := qp.get("tag")) is not None and (ctag := str(raw_tag).strip()):
        if len(ctag) > MAX_SEARCH_QUERY_CHARS:
            errors.append(f"tag cannot exceed {MAX_SEARCH_QUERY_CHARS} characters")
        else:
            rt_tag = ctag
    if rk is not None and rk != "quest":
        rf = rt_tag = None
    cf: _ClFilter = {"channel": ch, "kind": rk, "quest_family": rf, "quest_tag": rt_tag}
    dlg = runtime.searcher.dialogue
    if request.url.path.endswith("speaker-collections"):
        spk = _req_str(qp.get("speaker"), "speaker", errors)
        if errors:
            raise ValidationException(errors[0])
        items: object = await _hc(runtime, dlg.changelog_speaker_collections, spk, **cf, locale=loc)
        extra: dict[str, object] = {"speaker": spk}
    else:
        c_dir, c_tok = (qp.get("voice_dir") or "").strip(), (qp.get("voice_token") or "").strip()
        if not c_dir and not c_tok:
            errors.append("voice_dir or voice_token must not be empty")
        elif len(c_dir) > MAX_SEARCH_QUERY_CHARS or len(c_tok) > MAX_SEARCH_QUERY_CHARS:
            errors.append(f"voice cue cannot exceed {MAX_SEARCH_QUERY_CHARS} characters")
        if errors:
            raise ValidationException(errors[0])
        items = await _hc(
            runtime, dlg.changelog_redacted_voice_collections, c_dir, c_tok, **cf, locale=loc
        )
        extra = {"voice_dir": c_dir, "voice_token": c_tok}
    return _helper_resp(request, runtime, {**extra, "channel": ch, "locale": loc, "items": items})


@get(["/excel/content", "/excel/annotations"])
async def _excel_blob(
    request: Request[object, object, State], runtime: NamedDependency[WebRuntime]
) -> Response[bytes]:
    is_ann = request.url.path.endswith("/annotations")
    qp, errors = request.query_params, list[str]()
    ch = codec.parse_channel(
        qp.getall("channel", []), has_beta=runtime.bundle_info.has_beta, errors=errors
    )
    loc: ct.Locale = codec.parse_locale(qp.get("locale"), errors) if is_ann else "CHS"
    file = _req_str(qp.get("file"), "file", errors, strip=False)
    if errors:
        raise ValidationException(errors[0])
    if not _is_strict_excel_name(file):
        raise NotFoundException(f"Excel file not found: {file}")
    want_gz = _accepts_gzip(request)

    def _load() -> tuple[bytes, bool]:
        if is_ann:
            name, lines, keys, texts = runtime.searcher.excel.get_file_annotations(
                file, channel=ch, locale=loc
            )
            raw = _JSON_ENC.encode(
                wm.ExcelFileAnnotationsResponse(
                    filename=name, channel=ch, locale=loc, lines=lines, keys=keys, texts=texts
                )
            )
        else:
            raw = runtime.searcher.excel.get_raw_content(file, channel=ch)[1]
        return (
            (gzip.compress(raw, compresslevel=5), True)
            if want_gz and len(raw) >= 1024
            else (raw, False)
        )

    ns = "excel_annotations" if is_ann else "excel_raw_content"
    kp = (file, ch, loc, want_gz) if is_ann else (file, ch, want_gz)
    try:
        payload, is_gz = await runtime.cache.run_uncached(_cache_key(runtime, ns, kp), _load)
    except KeyError as exc:
        raise NotFoundException(_key_err(exc)) from exc
    except ValueError as exc:
        raise ValidationException(str(exc)) from exc
    hdrs = _helper_headers(runtime, qp.get("v")) | ({"Content-Encoding": "gzip"} if is_gz else {})
    return Response(payload, media_type=MediaType.JSON if is_ann else MediaType.TEXT, headers=hdrs)


def get_route_handlers(*, include_voice: bool) -> list[ControllerRouterHandler]:
    internal = Router(
        "/_internal",
        route_handlers=[
            _autocomplete,
            _doc_keys,
            _key_history,
            _collection_speakers,
            _cl_collections,
            _excel_blob,
        ],
        include_in_schema=False,
    )
    return [
        _health,
        _robots,
        _favicon,
        _home,
        _text_search,
        _dialogue_index,
        _int_dlg_route("chapters", "DialogueChapter", "dialogue_chapter", "chapter", "Chapter", 0),
        _int_dlg_route("series", "DialogueSeries", "dialogue_series", "series", "Quest series", 1),
        _int_dlg_route(
            "activities", "DialogueActivity", "dialogue_activity", "activity", "Activity", 0
        ),
        _dialogue_tag,
        _dialogue_collection,
        _dialogue_conversation,
        _excel_index,
        _excel_file,
        _excel_diff,
        _changelog,
        internal,
        *([_serve_voice] if include_voice else []),
    ]
