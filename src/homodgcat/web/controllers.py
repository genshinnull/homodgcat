from __future__ import annotations

import gzip
import os
import stat
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable, Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Literal, NoReturn, TypedDict
from urllib.parse import quote, urlencode

import anyio
import msgspec
from litestar import MediaType, Request, Response, Router, get, route
from litestar.datastructures import State
from litestar.enums import HttpMethod
from litestar.exceptions import NotFoundException, ValidationException
from litestar.response import Stream
from litestar.types import ControllerRouterHandler
from litestar_vite.inertia import once, share
from litestar_vite.inertia.request import InertiaDetails

from homodgcat.core import types as ct
from homodgcat.core.tokenize import MAX_EXACT_TERMS, MAX_SEARCH_QUERY_CHARS
from homodgcat.query import MAX_AUTOCOMPLETE_QUERY_CHARS
from homodgcat.query import models as qm
from homodgcat.web import codec
from homodgcat.web import models as wm
from homodgcat.web.state import WebRuntime, get_runtime
from homodgcat.web.voice import LOCAL_VOICE_BASE_URL, VoiceManager, etag_matches, parse_byte_range

type _Req = Request[object, object, State]
type _StatusItem = (
    qm.ChapterSummary
    | qm.ActivitySummary
    | qm.QuestTagSummary
    | qm.QuestSeriesSummary
    | qm.CollectionSummary
)
type _IntDlgProp = Literal["chapter", "series", "activity"]
type _IntDlgResp = qm.ChapterResponse | qm.QuestSeriesResponse | qm.ActivityResponse

_KEY_ENC, _JSON_ENC = msgspec.json.Encoder(order="deterministic"), msgspec.json.Encoder()
_DAY_CC = "public, max-age=86400"
_WEEK_CC = "public, max-age=604800, stale-while-revalidate=86400"
_NO_STORE, _MAX_SQLITE_INT = "no-store", (1 << 63) - 1
_BOUNDED_PREFIXES = tuple(f"{k}:" for k in sorted(ct.BOUNDED_COLLECTION_KINDS))
_KTABS: dict[str, tuple[str, tuple[ct.CollectionKind, ...], bool]] = {
    "anecdotes": ("anecdotes", ("anecdote",), False),
    "modes": ("collections", ("homeworld", "gcg", "role_combat"), False),
    "pools": ("pools", ("talk_type", "global_dialog", "reminder"), True),
}
_INT_DLG: dict[_IntDlgProp, tuple[str, wm.NotFoundReason, str, int]] = {
    "chapter": ("chapters", "dialogue_chapter", "Chapter", 0),
    "series": ("series", "dialogue_series", "Quest series", 1),
    "activity": ("activities", "dialogue_activity", "Activity", 0),
}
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


class _DlgFlags(TypedDict):
    has_beta: bool
    has_rel: bool


def normalize_robots_asset_prefix(asset_url: str) -> str | None:
    return f"/{s}/" if asset_url.startswith("/") and (s := asset_url.strip("/")) else None


def _page(
    request: _Req, rt: WebRuntime, props: dict[str, object], title: str = "", *, raw: bool = False
) -> dict[str, object]:
    full = (
        title if raw else (f"{title} — {wm.DEFAULT_SITE_TITLE}" if title else wm.DEFAULT_SITE_TITLE)
    )
    wm.set_page_meta(request, title=full)
    share(request, "bundle", once("bundle", lambda: rt.bundle_info))
    share(request, "supported_locales", once("supported_locales", lambda: list(ct.LOCALES)))
    share(request, "versions", once("versions", lambda: rt.versions))
    return props


def _bi(ch: ct.Channel, loc: ct.Locale, sec: ct.Locale | None) -> _CollArgs:
    return {"channel": ch, "locale": loc, "secondary_locale": sec}


def _dlg_flags(rt: WebRuntime) -> _DlgFlags:
    i = rt.bundle_info
    return {"has_beta": i.has_beta_dialogue, "has_rel": i.has_rel_dialogue}


def _not_found(msg: str, reason: wm.NotFoundReason, rid: str | None, ch: ct.Channel) -> NoReturn:
    res = (rid or "").strip() or None
    raise wm.PageNotFoundError(msg, reason=reason, resource_id=res, channel=ch)


def _check_len(val: str, label: str, reason: wm.NotFoundReason, ch: ct.Channel) -> None:
    if len(val) > MAX_SEARCH_QUERY_CHARS:
        _not_found(f"{label} not found: {val}", reason, val, ch)


def _ok(p: codec.Params) -> None:
    if p.errors:
        raise ValidationException(p.errors[0])


def _text_limits(rt: WebRuntime) -> dict[str, object]:
    lim = rt.searcher.limits
    return {
        "max_exact_terms": MAX_EXACT_TERMS,
        "max_query_chars": MAX_SEARCH_QUERY_CHARS,
        "max_search_offset": lim.max_search_offset,
        "max_doc_keys_offset": lim.max_doc_keys_offset,
    }


def _ck(rt: WebRuntime, ns: str, payload: object) -> tuple[str, str, bytes]:
    return (rt.bundle_info.manifest_sha256, ns, _KEY_ENC.encode(payload))


async def _c[**P, T](rt: WebRuntime, fn: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs) -> T:
    ns = str(getattr(fn, "__qualname__", fn))
    return await rt.cache.run_cached(_ck(rt, ns, (args, kwargs)), lambda: fn(*args, **kwargs))


async def _hc[**P, T](
    rt: WebRuntime, fn: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs
) -> T:
    try:
        return await _c(rt, fn, *args, **kwargs)
    except ValueError as exc:
        raise ValidationException(str(exc)) from exc


def _key_err(exc: KeyError) -> str:
    return exc.args[0] if len(exc.args) == 1 and isinstance(exc.args[0], str) else str(exc)


def _is_excel_name(raw: str) -> bool:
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
    ps = [
        *((("channel", "BETA"),) if other == "BETA" else ()),
        *((("locale", "EN"),) if loc == "EN" else ()),
        *((("secondary", "1"),) if sec is not None else ()),
    ]
    url = f"{path}?{urlencode(ps)}" if ps else path
    ver = info.latest_beta if other == "BETA" else info.latest_rel
    return wm.NotFoundChannelMatch(other, ver, url, is_diff)


async def _excel_meta(
    rt: WebRuntime, fn: str, ch: ct.Channel, loc: ct.Locale, sec: ct.Locale | None = None
) -> wm.ExcelFileMeta:
    raw = await _c(
        rt, rt.searcher.excel.get_file, fn, channel=ch, locale=loc, start_line=1, limit=0
    )
    meta = msgspec.convert(raw, wm.ExcelFileMeta, from_attributes=True)
    return msgspec.structs.replace(meta, secondary_locale=sec)


async def _raise_excel_404(
    rt: WebRuntime,
    fn: str,
    st: wm.ExcelFileQueryState | wm.ExcelDiffQueryState,
    exc: KeyError,
    for_diff: bool,
) -> NoReturn:
    async def _try(c: ct.Channel, loc: ct.Locale) -> wm.ExcelFileMeta | None:
        try:
            return await _excel_meta(rt, fn, c, loc)
        except KeyError:
            return None

    info, match = rt.bundle_info, None
    other: ct.Channel = "BETA" if st.channel == "REL" else "REL"
    if info.has_beta and (meta := await _try(other, st.locale)) is not None:
        use_diff, t_loc = for_diff and meta.diff is not None, st.locale
        if for_diff and not use_diff:
            alt: ct.Locale = "EN" if st.locale == "CHS" else "CHS"
            if (alt_m := await _try(other, alt)) and alt_m.diff is not None:
                use_diff, t_loc = True, alt
        path = f"/excel/{quote(meta.filename, safe='')}{'/diff' if use_diff else ''}"
        match = _channel_match(info, other, path, t_loc, st.secondary_locale, is_diff=use_diff)
    reason: wm.NotFoundReason = "excel_diff" if for_diff else "excel_file"
    raise wm.PageNotFoundError(
        _key_err(exc), reason=reason, resource_id=fn, channel=st.channel, other_channel_match=match
    ) from exc


async def _load_dlg[T](
    rt: WebRuntime,
    ch: ct.Channel,
    loc: ct.Locale,
    reason: wm.NotFoundReason,
    rid: str,
    loader: Callable[[ct.Channel], Awaitable[T]],
    other_path: str | Callable[[T], str],
    sec: ct.Locale | None = None,
) -> T:
    try:
        return await loader(ch)
    except KeyError as exc:
        info, match, other_data = rt.bundle_info, None, None
        other: ct.Channel = "BETA" if ch == "REL" else "REL"
        if info.has_dialogue(other):
            with suppress(KeyError):
                other_data = await loader(other)
        if other_data is not None:
            p = other_path if isinstance(other_path, str) else other_path(other_data)
            match = _channel_match(info, other, p, loc, sec)
        res = rid.strip() or None
        raise wm.PageNotFoundError(
            _key_err(exc), reason=reason, resource_id=res, channel=ch, other_channel_match=match
        ) from exc


def _helper_headers(rt: WebRuntime, v: str | None) -> dict[str, str]:
    cc = "public, max-age=604800, immutable" if v and v == rt.bundle_info.short_sha else _NO_STORE
    return {"Cache-Control": cc, "Vary": "Accept-Encoding"}


def _helper_ctx(request: _Req) -> tuple[WebRuntime, codec.Params]:
    qp = request.query_params.multi_items()
    return get_runtime(request.app.state), codec.Params(qp, strict=True)


def _helper_resp[T](request: _Req, rt: WebRuntime, content: T) -> Response[T]:
    return Response(content, headers=_helper_headers(rt, request.query_params.get("v")))


def _container_label(rt: WebRuntime, st: wm.TextSearchQueryState) -> str | None:
    dlg, ch, loc = rt.searcher.dialogue, st.channel, st.locale
    try:
        if st.collection_id is not None:
            r = dlg.get_collection(st.collection_id, channel=ch, locale=loc, include_speakers=False)
            return r.collection.title or st.collection_id
        if st.chapter_id is not None:
            c = dlg.get_chapter(st.chapter_id, channel=ch, locale=loc).chapter
            return " · ".join(p for p in (c.num, c.title) if p) or f"Chapter {st.chapter_id}"
        if st.activity_id is not None:
            a = dlg.get_activity(st.activity_id, channel=ch, locale=loc)
            return a.title or f"Activity {st.activity_id}"
    except KeyError, ValueError:
        return None
    return None


async def _render_text(
    request: _Req,
    rt: WebRuntime,
    *,
    changelog_mode: bool,
    base_props: dict[str, object] | None = None,
) -> dict[str, object]:
    i, lim, qp = rt.bundle_info, rt.searcher.limits, request.query_params.multi_items()
    hr, hbd = i.has_rel_dialogue, i.has_beta_dialogue
    dec = codec.decode_text_search(
        qp,
        has_beta=i.has_beta,
        limits=lim,
        has_rel_dialogue=hr,
        has_beta_dialogue=hbd,
        changelog_mode=changelog_mode,
    )
    st, err, resp, lbl = dec.state, dec.error, None, None
    if err is None:
        if st.mode != "key" and i.has_dialogue(st.channel):
            ids = (st.collection_id, st.chapter_id, st.activity_id)
            if any(v is not None for v in ids):
                ck = _ck(rt, "container_label", (st.locale, st.channel, *ids))
                lbl = await rt.cache.run_cached(
                    ck, lambda: _container_label(rt, st), cache_none=False
                )
        txt = rt.searcher.text
        try:
            if (lk := dec.key_lookup) is not None:
                bi, src = _bi(lk.channel, lk.locale, lk.secondary_locale), lk.text_source
                resp = await _c(
                    rt,
                    txt.lookup_key,
                    lk.text_key,
                    **bi,
                    text_source=src,
                    scope=lk.scope,
                    as_of_version=lk.as_of_version,
                )
            elif dec.search_request is not None:
                resp = await _c(rt, txt.search, dec.search_request)
        except ValueError as exc:
            err = str(exc)
    sec = "Changelog" if changelog_mode else "Text Search"
    pfx, txt_t = (
        ("", st.q) if st.mode == "fuzzy" else ("#", st.key) if st.mode == "key" else ("", "")
    )
    title = f"{pfx}{' '.join(txt_t.split())[:48]} — {sec}" if txt_t.strip() else sec
    props = _text_limits(rt) if base_props is None else dict(base_props)
    props |= {"state": st, "response": resp, "error": err, "active_container_label": lbl}
    if changelog_mode:
        props["patch_summary"] = rt.patch_summary(st.channel)
    return _page(request, rt, props, title)


def _stems(*groups: Sequence[qm.ConversationView | qm.RedactedTalkView]) -> Iterable[str]:
    return (v.source_file for g in groups for item in g for line in item.lines for v in line.voices)


async def _resolve_voice(
    rt: WebRuntime, ns: str, key: tuple[object, ...], stems: Callable[[], Iterable[str]]
) -> tuple[wm.VoiceConfigView | None, dict[str, dict[str, str]]]:
    if (snap := rt.voice_snapshot()) is None:
        return None, {}
    ck = _ck(rt, ns, (*key, snap.revision))
    audio = await rt.cache.run_cached(ck, lambda: snap.index.resolve_stems(stems()))
    return snap.config, audio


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


def _prepare_voice(
    voice: VoiceManager, lang: str, ap: str, headers: Mapping[str, str], v: str | None, head: bool
) -> Response[bytes] | Stream | None:
    if (resolved := voice.resolve_local_file(lang, ap.removeprefix("/"))) is None:
        return None
    path, mime = resolved
    cc = "public, max-age=31536000, immutable" if v and v.strip() else "no-cache"
    rng, inm, ifr = headers.get("range"), headers.get("if-none-match"), headers.get("if-range")

    def _r(
        code: int, body: bytes = b"", mt: str | MediaType | None = mime, /, **ex: str
    ) -> Response[bytes]:
        return Response(body, status_code=code, media_type=mt, headers=_VOICE_HDRS | ex)

    try:
        with path.open("rb") as fh:
            st = os.fstat(fh.fileno())
            if not stat.S_ISREG(st.st_mode):
                return None
            size, etag = st.st_size, f'"{st.st_size:x}-{st.st_mtime_ns:x}"'
            if etag_matches(inm, etag):
                return _r(304, b"", None, **{"ETag": etag, "Cache-Control": cc})
            eff = None if (rng and ifr and not etag_matches(ifr, etag)) else rng
            start, length, status = 0, size, 200
            if eff:
                parsed = parse_byte_range(eff, size)
                if parsed == "unsatisfiable":
                    h416 = {"Content-Range": f"bytes */{size}", "Cache-Control": _NO_STORE}
                    return _r(416, b"", MediaType.TEXT, **h416)
                if parsed != "ignore":
                    start, length, status = parsed.start, parsed.end - parsed.start + 1, 206
            hdrs = {"Content-Length": str(length), "ETag": etag, "Cache-Control": cc}
            if status == 206:
                hdrs["Content-Range"] = f"bytes {start}-{start + length - 1}/{size}"
            if head or length == 0:
                return _r(status, **hdrs)
            if length <= 512 * 1024:
                if start > 0:
                    fh.seek(start)
                return _r(status, fh.read(length), **hdrs)
            stream = _stream_voice(path, start, length)
            return Stream(stream, status_code=status, media_type=mime, headers=_VOICE_HDRS | hdrs)
    except OSError:
        return None


@route("/health", http_method=[HttpMethod.GET, HttpMethod.HEAD], include_in_schema=False)
async def _health(state: State) -> Response[dict[str, object]]:
    rt = get_runtime(state)
    s, i, snap = rt.cache.stats(), rt.bundle_info, rt.voice_snapshot()
    body: dict[str, object] = {
        "status": "ok",
        "bundle_short_sha": i.short_sha,
        "latest_rel": i.latest_rel,
        "latest_beta": i.latest_beta,
        "cache_hits": s.hits,
        "cache_misses": s.misses,
        "cache_coalesced": s.coalesced,
        "cache_size": s.size,
        "voice_enabled": snap is not None,
        "voice_revision": snap.revision if snap else None,
    }
    return Response(body, headers={"Cache-Control": _NO_STORE})


@route("/robots.txt", http_method=[HttpMethod.GET, HttpMethod.HEAD], include_in_schema=False)
async def _robots(state: State) -> Response[str]:
    pfx = normalize_robots_asset_prefix(get_runtime(state).asset_url)
    allow = f"Allow: {pfx}\n" if pfx is not None else ""
    txt = (
        "# This website is optimized for human browsing only.\n"
        "# For programmatic or agentic access, download the source code\n"
        f"# ({wm.GITHUB_REPO_URL}) and the pre-built data bundle\n"
        f"# ({wm.BUNDLE_DOWNLOAD_URL}), or build your own locally.\n\n"
        f"User-agent: *\nAllow: /$\n{allow}Disallow: /\n"
    )
    return Response(txt, media_type=MediaType.TEXT, headers={"Cache-Control": _DAY_CC})


@route("/favicon.ico", http_method=[HttpMethod.GET, HttpMethod.HEAD], include_in_schema=False)
async def _favicon(state: State) -> Response[bytes]:
    if (ico := get_runtime(state).favicon_ico) is None:
        raise NotFoundException("Favicon not found")
    return Response(ico, media_type="image/x-icon", headers={"Cache-Control": _WEEK_CC})


@route(
    f"{LOCAL_VOICE_BASE_URL}/{{lang:str}}/{{audio_path:path}}",
    http_method=[HttpMethod.GET, HttpMethod.HEAD],
    include_in_schema=False,
)
async def _serve_voice(request: Request[object, object, State]) -> Response[bytes] | Stream:
    voice = get_runtime(request.app.state).voice
    if voice is None or voice.local_dir is None:
        raise NotFoundException("Voice audio not available")
    lang, ap = str(request.path_params["lang"]), str(request.path_params["audio_path"])
    v, head = request.query_params.get("v"), request.method == "HEAD"
    resp = await anyio.to_thread.run_sync(_prepare_voice, voice, lang, ap, request.headers, v, head)
    if resp is None:
        raise NotFoundException("Voice audio file not found")
    return resp


def _dlg_ch_loc(request: _Req, rt: WebRuntime) -> tuple[ct.Channel, ct.Locale]:
    qp = request.query_params
    ch = codec.parse_page_channel(qp.getall("channel", []), **_dlg_flags(rt))
    return ch, codec.parse_locale(qp.get("locale"))


@get("/", component="Home")
async def _home(request: Request[object, object, State]) -> dict[str, object]:
    rt = get_runtime(request.app.state)
    i = rt.bundle_info
    ch = codec.parse_page_channel(request.query_params.getall("channel", []), has_beta=i.has_beta)
    rel, beta = (
        ([f"REL {i.latest_rel}"] if i.latest_rel else []),
        ([f"BETA {i.latest_beta}"] if i.latest_beta else []),
    )
    parts = [*rel, *beta]
    title = f"{wm.DEFAULT_SITE_TITLE} — {' / '.join(parts)}" if parts else wm.DEFAULT_SITE_TITLE
    props: dict[str, object] = {
        "channel": ch,
        "archive_stats": rt.archive_stats,
        "patch_summary": rt.patch_summary(ch),
    }
    return _page(request, rt, props, title, raw=True)


@get("/text", component="TextSearch")
async def _text_search(request: Request[object, object, State]) -> dict[str, object]:
    return await _render_text(request, get_runtime(request.app.state), changelog_mode=False)


@get("/dialogue", component="DialogueIndex")
async def _dialogue_index(request: Request[object, object, State]) -> dict[str, object]:
    rt, qp_items = get_runtime(request.app.state), request.query_params.multi_items()
    dlg = rt.searcher.dialogue
    st = codec.decode_dialogue_index(qp_items, limits=rt.searcher.limits, **_dlg_flags(rt))
    ch, loc, q, lim = st.channel, st.locale, st.q or None, st.limit
    props: dict[str, object] = {
        "state": st,
        "counts": await _c(rt, dlg.browse_counts, channel=ch),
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
        fn, fam, off, chg = dlg.list_quests, st.quest_family, (st.page - 1) * lim, st.change
        qp = await _c(
            rt,
            fn,
            channel=ch,
            locale=loc,
            quest_family=fam,
            query=q,
            include_empty=True,
            change_filter=chg,
            limit=lim,
            offset=off,
        )
        props["filter_counts"], props["quests_page"] = qp.filter_counts, qp
    elif st.tab == "npc":
        fn, pg, chg = dlg.list_collections_page, st.page, st.change
        cp = await _c(
            rt, fn, "npc", channel=ch, locale=loc, query=q, change=chg, page=pg, limit=lim
        )
        props["filter_counts"], props["collections_page"] = cp.change_counts, cp
    else:
        tk = "series" if st.tab == "quests" else st.tab
        if tk in _KTABS:
            field, kinds, sort_p = _KTABS[tk]

            def _load_k() -> list[qm.CollectionSummary]:
                xs = [
                    c for k in kinds for c in dlg.list_collections(channel=ch, locale=loc, kind=k)
                ]
                if sort_p:
                    xs.sort(key=lambda i: (-i.line_count, -i.redacted_line_count, i.collection_id))
                return xs

            ck = _ck(rt, f"dialogue_{tk}", (ch, loc))
            rows: Sequence[_StatusItem] = await rt.cache.run_cached(ck, _load_k)
        else:
            simple: dict[str, tuple[str, Callable[..., Sequence[_StatusItem]]]] = {
                "chapters": ("chapters", dlg.list_chapters),
                "series": ("quest_series", dlg.list_quest_series),
                "tags": ("quest_tags", dlg.list_quest_tags),
                "events": ("activities", dlg.list_activities),
            }
            field, fn_s = simple[tk]
            rows = await _c(rt, fn_s, channel=ch, locale=loc)
        changed = sum(1 for i in rows if i.changelog_status is not None)
        new = sum(1 for i in rows if i.changelog_status == "new")
        fc = qm.DialogueChangeFilterCounts(all=len(rows), changed=changed, new=new)
        props["filter_counts"], props[field] = fc, rows
    return _page(request, rt, props, "Dialogue")


def _int_dlg_route(prop: _IntDlgProp) -> ControllerRouterHandler:
    seg, reason, label, min_id = _INT_DLG[prop]

    @get(f"/dialogue/{seg}/{{eid:int}}", component=f"Dialogue{prop.title()}")
    async def _handler(request: Request[object, object, State]) -> dict[str, object]:
        rt, eid = get_runtime(request.app.state), int(request.path_params["eid"])
        ch, loc = _dlg_ch_loc(request, rt)
        if eid < min_id or eid > _MAX_SQLITE_INT:
            _not_found(f"{label} not found: {eid}", reason, str(eid), ch)
        dlg = rt.searcher.dialogue

        def _fetch(c: ct.Channel) -> Awaitable[_IntDlgResp]:
            if prop == "chapter":
                return _c(rt, dlg.get_chapter, eid, channel=c, locale=loc)
            if prop == "series":
                return _c(rt, dlg.get_quest_series, eid, channel=c, locale=loc)
            return _c(rt, dlg.get_activity, eid, channel=c, locale=loc)

        data = await _load_dlg(rt, ch, loc, reason, str(eid), _fetch, f"/dialogue/{seg}/{eid}")
        if isinstance(data, qm.ChapterResponse):
            c = data.chapter
            head = " ".join(p for p in (c.num, c.title) if p) or f"Chapter {eid}"
        elif isinstance(data, qm.QuestSeriesResponse):
            head = data.series.title or f"Series {eid}"
        else:
            head = data.title or f"Activity {eid}"
        return _page(request, rt, {"channel": ch, "locale": loc, prop: data}, f"{head} — Dialogue")

    return _handler


@get("/dialogue/tags/{tag:str}", component="DialogueTag")
async def _dialogue_tag(request: Request[object, object, State]) -> dict[str, object]:
    rt, tag = get_runtime(request.app.state), str(request.path_params["tag"])
    ch, loc = _dlg_ch_loc(request, rt)
    _check_len(tag, "Quest tag", "dialogue_tag", ch)
    dlg = rt.searcher.dialogue

    def _get(c: ct.Channel) -> Awaitable[qm.QuestTagResponse]:
        return _c(rt, dlg.get_quest_tag, tag, channel=c, locale=loc)

    td = await _load_dlg(
        rt, ch, loc, "dialogue_tag", tag, _get, lambda d: f"/dialogue/tags/{quote(d.tag, safe=':')}"
    )
    all_tags = await _c(rt, dlg.list_quest_tags, channel=ch, locale=loc)
    props: dict[str, object] = {"channel": ch, "locale": loc, "tag_data": td, "all_tags": all_tags}
    return _page(request, rt, props, f"{td.tag} — Dialogue")


@get("/dialogue/collections/{cid:str}", component="DialogueCollection")
async def _dialogue_collection(request: Request[object, object, State]) -> dict[str, object]:
    rt, cid = get_runtime(request.app.state), str(request.path_params["cid"])
    dlg, qp = rt.searcher.dialogue, request.query_params.multi_items()
    st, error = codec.decode_dialogue_collection(qp, limits=rt.searcher.limits, **_dlg_flags(rt))
    ch, loc, sec = st.channel, st.locale, st.secondary_locale
    _check_len(cid, "Dialogue collection", "dialogue_collection", ch)
    exp_bnd, ctx = cid.startswith(_BOUNDED_PREFIXES), _bi(ch, loc, sec)

    def _det(c: ct.Channel) -> Awaitable[qm.CollectionDetail]:
        return _c(rt, dlg.get_collection, cid, **_bi(c, loc, sec), include_speakers=exp_bnd)

    other_p = f"/dialogue/collections/{quote(cid, safe=':')}"
    detail = await _load_dlg(rt, ch, loc, "dialogue_collection", cid, _det, other_p, sec)
    if detail.is_bounded and not exp_bnd:
        detail = await _c(rt, dlg.get_collection, cid, **ctx, include_speakers=True)
    n_red = detail.collection.redacted_line_count
    is_red = not detail.is_bounded and st.view == "redacted" and n_red > 0
    if not is_red and st.view != "conversations":
        st = msgspec.structs.replace(st, view="conversations")
    props: dict[str, object] = {
        "state": st,
        "detail": detail,
        "bounded_content": None,
        "pool_page": None,
        "pool_window": None,
        "redacted_page": None,
    }
    groups: list[Sequence[qm.ConversationView | qm.RedactedTalkView]] = []
    lim, off, chg = st.limit, (st.page - 1) * st.limit, st.changes
    if detail.is_bounded:
        bnd = await _c(rt, dlg.get_collection_content, cid, **ctx, include_changes=chg)
        props["bounded_content"] = bnd
        if isinstance(bnd, qm.QuestCollectionContent):
            for s in bnd.subquests:
                groups.extend((s.conversations, s.redacted_talks))
            groups.extend((bnd.unattached_conversations, bnd.unattached_redacted_talks))
        else:
            groups.extend((bnd.conversations, bnd.redacted_talks))
    elif is_red:
        rp = await _c(rt, dlg.get_redacted_talks_page, cid, **ctx, limit=lim, offset=off)
        props["redacted_page"] = rp
        groups.append(rp.talks)
    else:
        pw = None
        if st.node is not None:
            try:
                fn_w, rad = dlg.get_pool_window, st.radius
                pw = await _c(rt, fn_w, cid, st.node, **ctx, radius=rad, include_changes=chg)
                props["pool_window"] = pw
                groups.append(pw.conversations)
            except KeyError:
                error = f"Dialog node #{st.node} not found in {cid}"
        if pw is None:
            fn_p, spk = dlg.get_pool_page, st.speaker
            pp = await _c(
                rt, fn_p, cid, **ctx, limit=lim, offset=off, changes_only=chg, speaker_name=spk
            )
            props["pool_page"] = pp
            groups.extend((pp.conversations, pp.redacted_talks))
    v_st = msgspec.structs.replace(
        st, speaker=None if detail.is_bounded else st.speaker, cue=None, conv=None
    )
    v_key = (cid, v_st)
    v_ns = "dialogue_collection_voice"
    v_cfg, v_audio = await _resolve_voice(rt, v_ns, v_key, lambda: _stems(*groups))
    props["error"], props["voice_config"], props["voice_audio"] = error, v_cfg, v_audio
    return _page(request, rt, props, f"{detail.collection.title or cid} — Dialogue")


@get("/dialogue/conversations/{key:path}", component="DialogueConversation")
async def _dialogue_conversation(request: Request[object, object, State]) -> dict[str, object]:
    rt, key = get_runtime(request.app.state), str(request.path_params["key"]).lstrip("/")
    ch, loc = _dlg_ch_loc(request, rt)
    sec = codec.parse_secondary_locale(request.query_params.get("secondary"), loc)
    _check_len(key, "Conversation", "dialogue_conversation", ch)
    enc, dlg = "/".join(quote(p, safe=":") for p in key.split("/")), rt.searcher.dialogue

    def _get(c: ct.Channel) -> Awaitable[qm.ConversationResponse]:
        return _c(rt, dlg.get_conversation, key, **_bi(c, loc, sec))

    other_p = f"/dialogue/conversations/{enc}"
    data = await _load_dlg(rt, ch, loc, "dialogue_conversation", key, _get, other_p, sec)
    v_cfg, v_audio = await _resolve_voice(
        rt, "dialogue_conversation_voice", (key, ch, loc, sec), lambda: _stems((data.conversation,))
    )
    bi = _bi(ch, loc, sec)
    props: dict[str, object] = {**bi, "data": data, "voice_config": v_cfg, "voice_audio": v_audio}
    return _page(request, rt, props, f"{data.collection_title or key} — Dialogue")


@get("/excel", component="ExcelIndex")
async def _excel_index(request: Request[object, object, State]) -> dict[str, object]:
    rt, qp = get_runtime(request.app.state), request.query_params.multi_items()
    st = codec.decode_excel_index(qp, has_beta=rt.bundle_info.has_beta)
    data = await _c(rt, rt.searcher.excel.list_files, channel=st.channel, locale=st.locale)
    return _page(request, rt, {"state": st, "data": data}, "Excel Tables")


@get("/excel/{fn:str}", component="ExcelFile")
async def _excel_file(request: Request[object, object, State]) -> dict[str, object]:
    rt, fn = get_runtime(request.app.state), str(request.path_params["fn"])
    st, error = codec.decode_excel_file(
        request.query_params.multi_items(), has_beta=rt.bundle_info.has_beta
    )
    if not _is_excel_name(fn):
        _not_found(f"Excel file not found: {fn}", "excel_file", fn, st.channel)
    ex, ctx = rt.searcher.excel, _bi(st.channel, st.locale, st.secondary_locale)
    q, lim, get_r = st.q or None, st.limit, ex.get_records
    rec: qm.ExcelRecordsResponse | None = None
    meta: wm.ExcelFileMeta | None = None
    try:
        if st.view == "records":
            if error is None:
                try:
                    ln, rid, pg = st.line, st.record, st.page
                    rec = await _c(
                        rt,
                        get_r,
                        fn,
                        **ctx,
                        query=q,
                        scope="text",
                        around_line=ln,
                        record_id=rid,
                        page=pg,
                        limit=lim,
                    )
                except KeyError as exc:
                    if st.record is None or _key_err(exc).startswith("Excel file not found:"):
                        raise
                    error = f"Record #{st.record} not found in {fn}"
                except ValueError as exc:
                    error = str(exc)
            if rec is None:
                rec = await _c(rt, get_r, fn, **ctx, scope="text", page=1, limit=lim)
        else:
            meta = await _excel_meta(rt, fn, st.channel, st.locale, st.secondary_locale)
    except KeyError as exc:
        await _raise_excel_404(rt, fn, st, exc, False)
    name = rec.filename if rec else meta.filename if meta else fn
    props: dict[str, object] = {
        "filename": name,
        "state": st,
        "records_data": rec,
        "file_meta": meta,
        "error": error,
    }
    return _page(request, rt, props, f"{name} — Excel")


@get("/excel/{fn:str}/diff", component="ExcelDiff")
async def _excel_diff(request: Request[object, object, State]) -> dict[str, object]:
    rt, fn = get_runtime(request.app.state), str(request.path_params["fn"])
    st, error = codec.decode_excel_diff(
        request.query_params.multi_items(), has_beta=rt.bundle_info.has_beta
    )
    if not _is_excel_name(fn):
        _not_found(f"Excel file not found: {fn}", "excel_diff", fn, st.channel)
    try:
        meta = await _excel_meta(rt, fn, st.channel, st.locale, st.secondary_locale)
    except KeyError as exc:
        await _raise_excel_404(rt, fn, st, exc, True)
    diff: qm.ExcelDiffResponse | None = None
    cp: qm.ExcelDiffCounts | None = None
    if meta.diff is not None:
        get_d, ctx = rt.searcher.excel.get_diff, _bi(st.channel, st.locale, st.secondary_locale)
        lim, off, q, ck, fld = st.limit, (st.page - 1) * st.limit, st.q or None, st.kind, st.field
        if error is None:
            try:
                diff = await _c(
                    rt, get_d, fn, **ctx, change_kind=ck, field=fld, query=q, limit=lim, offset=off
                )
            except ValueError as exc:
                error = str(exc)
        if diff is None:
            diff = await _c(rt, get_d, fn, **ctx, limit=lim, offset=0)
    else:
        alt: ct.Locale = "EN" if st.locale == "CHS" else "CHS"
        cp = (await _excel_meta(rt, fn, st.channel, alt)).diff
    props: dict[str, object] = {
        "filename": meta.filename,
        "state": st,
        "diff": diff,
        "file_meta": meta,
        "counterpart_diff": cp,
        "error": error,
    }
    return _page(request, rt, props, f"{meta.filename} Diff — Excel")


def _wants_prop(
    key: str, partial_keys: frozenset[str] | None, partial_except: frozenset[str], *, default: bool
) -> bool:
    if key in partial_except:
        return False
    return key in partial_keys if partial_keys is not None else default


@get(
    ["/changelog", "/changelog/text", "/changelog/excel", "/changelog/dialogue"],
    component="Changelog",
)
async def _changelog(request: Request[object, object, State]) -> dict[str, object]:
    rt, path = get_runtime(request.app.state), request.url.path.rstrip("/")
    info, qp = rt.bundle_info, request.query_params.multi_items()
    tab: wm.ChangelogTab = (
        "excel"
        if path == "/changelog/excel"
        else "dialogue"
        if path == "/changelog/dialogue"
        else "text"
    )
    props: dict[str, object] = {
        **_text_limits(rt),
        "active_tab": tab,
        "response": None,
        "error": None,
        "active_container_label": None,
        "dialogue_state": None,
        "dialogue_changelog": None,
        "dialogue_added_speakers": None,
        "dialogue_redacted_voice_cues": None,
        "dialogue_has_redacted_voice_cues": False,
        "dialogue_tab_counts": None,
        "dialogue_quest_tags": [],
        "excel_state": None,
        "excel_changelog": None,
    }
    if tab == "text":
        return await _render_text(request, rt, changelog_mode=True, base_props=props)
    if tab == "excel":
        es = codec.decode_excel_changelog(qp, has_beta=info.has_beta)
        ch, title = es.channel, "Excel Changelog"
        props["excel_state"] = es
        props["excel_changelog"] = await _c(
            rt, rt.searcher.excel.changelog, channel=ch, locale=es.locale
        )
    else:
        ds = codec.decode_dialogue_changelog(qp, **_dlg_flags(rt))
        ch, loc, fam = ds.channel, ds.locale, ds.quest_family
        if info.has_dialogue(ch):
            dlg = rt.searcher.dialogue
            cf: _ClFilter = {
                "channel": ch,
                "kind": ds.kind,
                "quest_family": fam,
                "quest_tag": ds.quest_tag,
            }
            has_cues = await _c(rt, dlg.has_changelog_redacted_voice_cues, channel=ch)
            props["dialogue_has_redacted_voice_cues"] = has_cues
            if not has_cues and ds.view == "redacted_voice":
                ds = msgspec.structs.replace(ds, view="collections")
            inet = InertiaDetails(request)
            pk = (
                frozenset(inet.partial_keys)
                if inet.is_partial_render and inet.partial_keys
                else None
            )
            pe: frozenset[str] = (
                frozenset(inet.partial_except_keys) if inet.is_partial_render else frozenset()
            )
            need_cl = _wants_prop("dialogue_changelog", pk, pe, default=ds.view == "collections")
            need_sp = _wants_prop("dialogue_added_speakers", pk, pe, default=ds.view == "speakers")
            need_vc = _wants_prop(
                "dialogue_redacted_voice_cues", pk, pe, default=ds.view == "redacted_voice"
            )
            need_cnt = _wants_prop("dialogue_tab_counts", pk, pe, default=True)
            need_tags = _wants_prop("dialogue_quest_tags", pk, pe, default=True)
            cl_v = await _c(rt, dlg.changelog, **cf, locale=loc) if need_cl or need_cnt else None
            sp_v = (
                await _c(rt, dlg.changelog_added_speakers, **cf, locale=loc)
                if need_sp or need_cnt
                else None
            )
            vc_v = (
                await _c(rt, dlg.changelog_redacted_voice_cues, **cf)
                if has_cues and (need_vc or need_cnt)
                else []
                if need_vc or need_cnt
                else None
            )
            if need_cl:
                props["dialogue_changelog"] = cl_v
            if need_sp:
                props["dialogue_added_speakers"] = sp_v
            if need_vc:
                props["dialogue_redacted_voice_cues"] = vc_v
            if need_cnt:
                assert cl_v is not None and sp_v is not None and vc_v is not None
                props["dialogue_tab_counts"] = wm.DialogueChangelogTabCounts(
                    collections=len(cl_v.entries),
                    speakers=len(sp_v),
                    redacted_voice=len(vc_v),
                )
            if need_tags:
                fn_t = dlg.changelog_quest_tags
                props["dialogue_quest_tags"] = await _c(
                    rt, fn_t, channel=ch, locale=loc, quest_family=fam
                )
        title = "Dialogue Changelog"
        props["dialogue_state"] = ds
    props["patch_summary"] = rt.patch_summary(ch)
    props["state"] = wm.TextSearchQueryState.default(channel=ch, changelog="all")
    return _page(request, rt, props, title)


@get(["/autocomplete/speakers", "/autocomplete/collections", "/autocomplete/excel-files"])
async def _autocomplete(request: Request[object, object, State]) -> Response[dict[str, object]]:
    rt, p = _helper_ctx(request)
    kind = request.url.path.rsplit("/", 1)[-1]
    is_ex = kind == "excel-files"
    ch = p.channel(has_beta=rt.bundle_info.has_beta) if is_ex else p.channel(**_dlg_flags(rt))
    loc: ct.Locale = "CHS" if is_ex else p.locale()
    raw_inc = (p.first("include_series") or "").strip().lower()
    if kind == "collections" and raw_inc not in {"", "1", "true", "0", "false"}:
        p.errors.append("Invalid include_series parameter.")
    lim = p.num("limit", 0, rt.searcher.limits.max_autocomplete_limit)
    if p.first("limit") is not None and lim is None and not p.errors:
        p.errors.append("Invalid limit parameter")
    _ok(p)
    if len(cq := (p.first("q") or "").strip()) > MAX_AUTOCOMPLETE_QUERY_CHARS:
        raise ValidationException(f"query cannot exceed {MAX_AUTOCOMPLETE_QUERY_CHARS} characters")
    limit = 10 if lim is None else lim
    items: object = []
    if cq:
        dlg = rt.searcher.dialogue
        if kind == "speakers":
            items = await _hc(
                rt, dlg.autocomplete_speakers, cq, channel=ch, locale=loc, limit=limit
            )
        elif kind == "collections":
            fn, inc = dlg.autocomplete_collections, raw_inc not in {"0", "false"}
            items = await _hc(rt, fn, cq, channel=ch, locale=loc, limit=limit, include_series=inc)
        else:
            items = await _hc(rt, rt.searcher.excel.autocomplete_files, cq, channel=ch, limit=limit)
    return _helper_resp(request, rt, {"items": items})


@get("/text/doc-keys")
async def _doc_keys(request: Request[object, object, State]) -> Response[qm.DocKeysResponse]:
    rt, qp = get_runtime(request.app.state), request.query_params.multi_items()
    i, lim = rt.bundle_info, rt.searcher.limits
    hr, hbd = i.has_rel_dialogue, i.has_beta_dialogue
    try:
        req = codec.decode_doc_keys_request(
            qp, has_beta=i.has_beta, limits=lim, has_rel_dialogue=hr, has_beta_dialogue=hbd
        )
    except ValueError as exc:
        raise ValidationException(str(exc)) from exc
    return _helper_resp(request, rt, await _hc(rt, rt.searcher.text.doc_keys, req))


@get("/text/key-history")
async def _key_history(request: Request[object, object, State]) -> Response[qm.KeyHistoryResponse]:
    rt, p = _helper_ctx(request)
    ch, loc = p.channel(has_beta=rt.bundle_info.has_beta), p.locale()
    sec, raw_src = p.secondary(loc), p.first("text_source")
    src: ct.TextSource | None = p.opt("text_source", ct.TextSource)
    if src is None and (raw_src is None or not raw_src.strip()):
        p.errors.append(f"Invalid text_source: {raw_src!r}")
    key = p.req("text_key")
    _ok(p)
    assert src is not None
    hist = rt.searcher.text.history
    body = await _hc(rt, hist, **_bi(ch, loc, sec), text_source=src, text_key=key)
    return _helper_resp(request, rt, body)


@get("/dialogue/collection-speakers")
async def _collection_speakers(
    request: Request[object, object, State],
) -> Response[wm.CollectionSpeakersResponse]:
    rt, p = _helper_ctx(request)
    ch, loc, coll = p.channel(**_dlg_flags(rt)), p.locale(), p.req("collection", strip=False)
    _ok(p)
    if coll != coll.strip():
        raise NotFoundException(f"Dialogue collection not found: {coll}")
    try:
        fn = rt.searcher.dialogue.get_collection_speakers
        items = await _hc(rt, fn, coll, channel=ch, locale=loc)
    except KeyError as exc:
        raise NotFoundException(_key_err(exc)) from exc
    return _helper_resp(request, rt, wm.CollectionSpeakersResponse(coll, ch, loc, items))


@get(["/dialogue/changelog-speaker-collections", "/dialogue/changelog-redacted-voice-collections"])
async def _cl_collections(request: Request[object, object, State]) -> Response[dict[str, object]]:
    rt, p = _helper_ctx(request)
    ch, loc = p.channel(**_dlg_flags(rt)), p.locale()
    rk: ct.CollectionKind | None = p.opt("kind", ct.CollectionKind, "collection kind")
    allow_q = rk in (None, "quest")
    rf: ct.QuestFamily | None = p.opt("family", ct.QuestFamily, "quest family") if allow_q else None
    tag = p.bounded("tag") if allow_q else None
    cf: _ClFilter = {"channel": ch, "kind": rk, "quest_family": rf, "quest_tag": tag}
    dlg = rt.searcher.dialogue
    if request.url.path.endswith("speaker-collections"):
        spk = p.req("speaker")
        _ok(p)
        items: object = await _hc(rt, dlg.changelog_speaker_collections, spk, **cf, locale=loc)
        extra: dict[str, object] = {"speaker": spk}
    else:
        c_dir, c_tok = (p.first("voice_dir") or "").strip(), (p.first("voice_token") or "").strip()
        if not c_dir and not c_tok:
            p.errors.append("voice_dir or voice_token must not be empty")
        elif len(c_dir) > MAX_SEARCH_QUERY_CHARS or len(c_tok) > MAX_SEARCH_QUERY_CHARS:
            p.errors.append(f"voice cue cannot exceed {MAX_SEARCH_QUERY_CHARS} characters")
        _ok(p)
        fn = dlg.changelog_redacted_voice_collections
        items = await _hc(rt, fn, c_dir, c_tok, **cf, locale=loc)
        extra = {"voice_dir": c_dir, "voice_token": c_tok}
    return _helper_resp(request, rt, {**extra, "channel": ch, "locale": loc, "items": items})


@get(["/excel/content", "/excel/annotations"])
async def _excel_blob(request: Request[object, object, State]) -> Response[bytes]:
    rt, p = _helper_ctx(request)
    is_ann = request.url.path.endswith("/annotations")
    ch, loc = p.channel(has_beta=rt.bundle_info.has_beta), (p.locale() if is_ann else "CHS")
    file = p.req("file", strip=False)
    _ok(p)
    if not _is_excel_name(file):
        raise NotFoundException(f"Excel file not found: {file}")
    want_gz = any(
        (ps := i.split(";"))[0].strip().lower() == "gzip" and codec.parse_q_value(ps[1:]) > 0.0
        for i in request.headers.get("accept-encoding", "").split(",")
    )
    ex = rt.searcher.excel

    def _load() -> tuple[bytes, bool]:
        if is_ann:
            name, lines, keys, texts, fs_seqs = ex.get_file_annotations(
                file, channel=ch, locale=loc
            )
            raw = _JSON_ENC.encode(
                wm.ExcelFileAnnotationsResponse(name, ch, loc, lines, keys, texts, fs_seqs)
            )
        else:
            raw = ex.get_raw_content(file, channel=ch)[1]
        return (
            (gzip.compress(raw, compresslevel=5), True)
            if want_gz and len(raw) >= 1024
            else (raw, False)
        )

    ns = "excel_annotations" if is_ann else "excel_raw_content"
    kp = (file, ch, loc, want_gz) if is_ann else (file, ch, want_gz)
    try:
        payload, is_gz = await rt.cache.run_uncached(_ck(rt, ns, kp), _load)
    except KeyError as exc:
        raise NotFoundException(_key_err(exc)) from exc
    except ValueError as exc:
        raise ValidationException(str(exc)) from exc
    hdrs = _helper_headers(rt, p.first("v")) | ({"Content-Encoding": "gzip"} if is_gz else {})
    return Response(payload, media_type=MediaType.JSON if is_ann else MediaType.TEXT, headers=hdrs)


def get_route_handlers(*, include_voice: bool) -> list[ControllerRouterHandler]:
    int_r: list[ControllerRouterHandler] = [_autocomplete, _doc_keys, _key_history]
    int_r += [_collection_speakers, _cl_collections, _excel_blob]
    rtr = Router("/_internal", route_handlers=int_r, include_in_schema=False)
    out: list[ControllerRouterHandler] = [_health, _robots, _favicon, _home, _text_search]
    out += [_dialogue_index, *(_int_dlg_route(p) for p in _INT_DLG), _dialogue_tag]
    out += [_dialogue_collection, _dialogue_conversation, _excel_index, _excel_file]
    out += [_excel_diff, _changelog, rtr]
    return [*out, _serve_voice] if include_voice else out
