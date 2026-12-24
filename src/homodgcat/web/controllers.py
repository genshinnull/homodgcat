from __future__ import annotations

import gzip
import os
import stat
from collections.abc import AsyncGenerator, Callable, Iterable, Sequence
from pathlib import Path
from typing import BinaryIO
from urllib.parse import quote, urlencode

import anyio
import msgspec
from litestar import Controller, MediaType, Request, Response, get, route
from litestar.datastructures import State
from litestar.di import NamedDependency
from litestar.enums import HttpMethod
from litestar.exceptions import NotFoundException, ValidationException
from litestar.params import FromPath, FromQuery
from litestar.response import Stream
from litestar_vite.inertia import once, share

from homodgcat.core.tokenize import MAX_EXACT_TERMS, MAX_SEARCH_QUERY_CHARS
from homodgcat.core.types import (
    BOUNDED_COLLECTION_KINDS,
    LOCALES,
    Channel,
    CollectionKind,
    Locale,
    TextSource,
)
from homodgcat.query.autocomplete import MAX_AUTOCOMPLETE_QUERY_CHARS
from homodgcat.query.models import (
    ActivitySummary,
    BoundedCollectionContent,
    ChangelogRedactedVoiceCue,
    ChangelogSpeakerBreakdown,
    ChapterSummary,
    CollectionListPage,
    CollectionSummary,
    ConversationView,
    DialogueChangeFilterCounts,
    DialogueChangelogResponse,
    DocKeysResponse,
    ExcelDiffCounts,
    ExcelDiffResponse,
    ExcelRecordsResponse,
    FlatCollectionContent,
    KeyHistoryResponse,
    PoolPageResponse,
    PoolWindowResponse,
    QuestCollectionContent,
    QuestListPage,
    QuestSeriesSummary,
    QuestTagSummary,
    RedactedTalksPageResponse,
    RedactedTalkView,
    SearchResponse,
)
from homodgcat.web.codec import (
    decode_dialogue_changelog,
    decode_dialogue_collection,
    decode_dialogue_index,
    decode_doc_keys_request,
    decode_excel_changelog,
    decode_excel_diff,
    decode_excel_file,
    decode_excel_index,
    decode_text_search,
    parse_channel,
    parse_collection_kind,
    parse_locale,
    parse_page_channel,
    parse_quest_family,
    parse_secondary_locale,
)
from homodgcat.web.models import (
    BUNDLE_DOWNLOAD_URL,
    DEFAULT_SITE_DESCRIPTION,
    DEFAULT_SITE_TITLE,
    GITHUB_REPO_URL,
    BundleInfo,
    ChangelogPageProps,
    ChangelogRedactedVoiceCollectionsResponse,
    ChangelogSpeakerCollectionsResponse,
    ChangelogTab,
    CollectionAutocompleteResponse,
    CollectionSpeakersResponse,
    DialogueActivityPageProps,
    DialogueChapterPageProps,
    DialogueCollectionPageProps,
    DialogueConversationPageProps,
    DialogueIndexPageProps,
    DialogueSeriesPageProps,
    DialogueTagPageProps,
    ExcelDiffPageProps,
    ExcelFileAnnotationsResponse,
    ExcelFileAutocompleteResponse,
    ExcelFileMeta,
    ExcelFilePageProps,
    ExcelIndexPageProps,
    HealthResponse,
    HomePageProps,
    NotFoundChannelMatch,
    PageNotFoundError,
    SpeakerAutocompleteResponse,
    TextSearchPageProps,
    TextSearchQueryState,
    VoiceConfigView,
    set_page_meta,
)
from homodgcat.web.state import WebRuntime
from homodgcat.web.voice import (
    LOCAL_VOICE_BASE_URL,
    VoiceIndex,
    etag_matches,
    parse_byte_range,
)

_TEXT_SOURCE_BY_LOWER: dict[str, TextSource] = {
    "textmap": "TextMap",
    "readable": "Readable",
    "subtitle": "Subtitle",
}
_CACHE_KEY_ENCODER = msgspec.json.Encoder(order="deterministic")
_EXCEL_ANNOTATIONS_ENCODER = msgspec.json.Encoder()
_EXCEL_GZIP_MIN_BYTES = 1024
_EXCEL_GZIP_LEVEL = 5
_IMMUTABLE_CACHE_CONTROL = "public, max-age=604800, immutable"
_ROBOTS_CACHE_CONTROL = "public, max-age=86400"
_FAVICON_CACHE_CONTROL = "public, max-age=86400"
_NO_STORE_CACHE_CONTROL = "no-store"
_VOICE_CACHE_IMMUTABLE = "public, max-age=31536000, immutable"
_VOICE_CACHE_REVALIDATE = "no-cache"
_VOICE_CORS_EXPOSE_HEADERS = "Content-Length, Content-Range, ETag"
_VOICE_READ_DIRECT_LIMIT = 512 * 1024
_VOICE_STREAM_CHUNK_BYTES = 65_536
_ONCE_PROP_KEYS: frozenset[str] = frozenset({"bundle", "supported_locales", "versions"})
_UNBOUNDED_POOL_KINDS: tuple[CollectionKind, ...] = ("talk_type", "global_dialog", "reminder")
_PERMANENT_MODE_KINDS: tuple[CollectionKind, ...] = ("homeworld", "gcg", "role_combat")
_BOUNDED_COLLECTION_PREFIXES: tuple[str, ...] = tuple(
    f"{kind}:" for kind in sorted(BOUNDED_COLLECTION_KINDS)
)


def normalize_robots_asset_prefix(asset_url: str) -> str | None:
    if not asset_url.startswith("/"):
        return None
    stripped = asset_url.strip("/")
    return f"/{stripped}/" if stripped else None


def render_robots_txt(asset_url: str) -> str:
    lines = [
        "# This website is optimized for human browsing only.",
        "# For programmatic or agentic access, download the source code",
        f"# ({GITHUB_REPO_URL}) and the pre-built data bundle",
        f"# ({BUNDLE_DOWNLOAD_URL}), or build your own locally.",
        "",
        "User-agent: *",
        "Allow: /$",
    ]
    if (asset_prefix := normalize_robots_asset_prefix(asset_url)) is not None:
        lines.append(f"Allow: {asset_prefix}")
    lines.append("Disallow: /")
    return "\n".join(lines) + "\n"


def inertia_page_content(
    request: Request[object, object, State],
    runtime: WebRuntime,
    page_props: msgspec.Struct,
) -> dict[str, object]:
    info = runtime.bundle_info
    share(request, "bundle", once("bundle", lambda: info))
    share(request, "supported_locales", once("supported_locales", lambda: list(LOCALES)))
    share(request, "versions", once("versions", lambda: runtime.versions))
    return {
        field_info.encode_name: getattr(page_props, field_info.name)
        for field_info in msgspec.structs.fields(type(page_props))
        if field_info.encode_name not in _ONCE_PROP_KEYS
    }


def _key_error_detail(exc: KeyError) -> str:
    if len(exc.args) == 1 and isinstance(exc.args[0], str):
        return exc.args[0]
    return str(exc)


def _is_strict_excel_filename(raw: str) -> bool:
    return (
        bool(raw)
        and len(raw) <= MAX_SEARCH_QUERY_CHARS
        and raw == raw.strip()
        and not raw.lower().endswith(".json")
    )


def _other_channel(channel: Channel) -> Channel:
    return "BETA" if channel == "REL" else "REL"


def _channel_version(info: BundleInfo, channel: Channel) -> str | None:
    return info.latest_beta if channel == "BETA" else info.latest_rel


def _build_match_url(
    base_path: str,
    *,
    channel: Channel,
    locale: Locale,
    secondary_locale: Locale | None = None,
) -> str:
    params: list[tuple[str, str]] = []
    if channel == "BETA":
        params.append(("channel", "BETA"))
    if locale == "EN":
        params.append(("locale", "EN"))
    if secondary_locale is not None:
        params.append(("secondary", "1"))
    if not params:
        return base_path
    return f"{base_path}?{urlencode(params)}"


async def _find_other_channel_excel_match(
    runtime: WebRuntime,
    filename: str,
    *,
    current_channel: Channel,
    locale: Locale,
    secondary_locale: Locale | None,
    for_diff: bool,
) -> NotFoundChannelMatch | None:
    info = runtime.bundle_info
    if not info.has_beta:
        return None
    other_channel = _other_channel(current_channel)
    try:
        other_meta = await runtime.cache.run_cached(
            _cache_key(runtime, "excel_file_meta", (filename, other_channel, locale)),
            lambda: runtime.searcher.excel.get_file(
                filename,
                channel=other_channel,
                locale=locale,
                start_line=1,
                limit=0,
            ),
        )
    except KeyError:
        return None
    use_diff = for_diff and other_meta.diff is not None
    target_locale: Locale = locale
    if for_diff and not use_diff:
        counterpart_locale: Locale = "EN" if locale == "CHS" else "CHS"
        try:
            counterpart_meta = await runtime.cache.run_cached(
                _cache_key(
                    runtime, "excel_file_meta", (filename, other_channel, counterpart_locale)
                ),
                lambda: runtime.searcher.excel.get_file(
                    filename,
                    channel=other_channel,
                    locale=counterpart_locale,
                    start_line=1,
                    limit=0,
                ),
            )
        except KeyError:
            counterpart_meta = None
        if counterpart_meta is not None and counterpart_meta.diff is not None:
            use_diff = True
            target_locale = counterpart_locale
    encoded_name = quote(other_meta.filename, safe="")
    base_path = f"/excel/{encoded_name}/diff" if use_diff else f"/excel/{encoded_name}"
    return NotFoundChannelMatch(
        channel=other_channel,
        version=_channel_version(info, other_channel),
        url=_build_match_url(
            base_path,
            channel=other_channel,
            locale=target_locale,
            secondary_locale=secondary_locale,
        ),
        is_diff=use_diff,
    )


async def _find_other_channel_chapter_match(
    runtime: WebRuntime,
    chapter_id: int,
    *,
    current_channel: Channel,
    locale: Locale,
) -> NotFoundChannelMatch | None:
    info = runtime.bundle_info
    other_channel = _other_channel(current_channel)
    if not info.has_dialogue(other_channel):
        return None
    try:
        await runtime.cache.run_cached(
            _cache_key(runtime, "dialogue_chapter", (chapter_id, other_channel, locale)),
            lambda: runtime.searcher.dialogue.get_chapter(
                chapter_id, channel=other_channel, locale=locale
            ),
        )
    except KeyError:
        return None
    return NotFoundChannelMatch(
        channel=other_channel,
        version=_channel_version(info, other_channel),
        url=_build_match_url(
            f"/dialogue/chapters/{chapter_id}",
            channel=other_channel,
            locale=locale,
        ),
        is_diff=False,
    )


async def _find_other_channel_series_match(
    runtime: WebRuntime,
    series_id: int,
    *,
    current_channel: Channel,
    locale: Locale,
) -> NotFoundChannelMatch | None:
    info = runtime.bundle_info
    other_channel = _other_channel(current_channel)
    if not info.has_dialogue(other_channel):
        return None
    try:
        await runtime.cache.run_cached(
            _cache_key(runtime, "dialogue_series", (series_id, other_channel, locale)),
            lambda: runtime.searcher.dialogue.get_quest_series(
                series_id, channel=other_channel, locale=locale
            ),
        )
    except KeyError:
        return None
    return NotFoundChannelMatch(
        channel=other_channel,
        version=_channel_version(info, other_channel),
        url=_build_match_url(
            f"/dialogue/series/{series_id}",
            channel=other_channel,
            locale=locale,
        ),
        is_diff=False,
    )


async def _find_other_channel_activity_match(
    runtime: WebRuntime,
    activity_id: int,
    *,
    current_channel: Channel,
    locale: Locale,
) -> NotFoundChannelMatch | None:
    info = runtime.bundle_info
    other_channel = _other_channel(current_channel)
    if not info.has_dialogue(other_channel):
        return None
    try:
        await runtime.cache.run_cached(
            _cache_key(runtime, "dialogue_activity", (activity_id, other_channel, locale)),
            lambda: runtime.searcher.dialogue.get_activity(
                activity_id, channel=other_channel, locale=locale
            ),
        )
    except KeyError:
        return None
    return NotFoundChannelMatch(
        channel=other_channel,
        version=_channel_version(info, other_channel),
        url=_build_match_url(
            f"/dialogue/activities/{activity_id}",
            channel=other_channel,
            locale=locale,
        ),
        is_diff=False,
    )


async def _find_other_channel_tag_match(
    runtime: WebRuntime,
    tag: str,
    *,
    current_channel: Channel,
    locale: Locale,
) -> NotFoundChannelMatch | None:
    info = runtime.bundle_info
    other_channel = _other_channel(current_channel)
    if not info.has_dialogue(other_channel):
        return None
    try:
        tag_data = await runtime.cache.run_cached(
            _cache_key(runtime, "dialogue_tag", (tag, other_channel, locale)),
            lambda: runtime.searcher.dialogue.get_quest_tag(
                tag, channel=other_channel, locale=locale
            ),
        )
    except KeyError:
        return None
    return NotFoundChannelMatch(
        channel=other_channel,
        version=_channel_version(info, other_channel),
        url=_build_match_url(
            f"/dialogue/tags/{quote(tag_data.tag, safe=':')}",
            channel=other_channel,
            locale=locale,
        ),
        is_diff=False,
    )


async def _find_other_channel_collection_match(
    runtime: WebRuntime,
    collection_id: str,
    *,
    current_channel: Channel,
    locale: Locale,
    secondary_locale: Locale | None,
) -> NotFoundChannelMatch | None:
    info = runtime.bundle_info
    other_channel = _other_channel(current_channel)
    if not info.has_dialogue(other_channel):
        return None
    include_speakers = collection_id.startswith(_BOUNDED_COLLECTION_PREFIXES)
    try:
        await runtime.cache.run_cached(
            _cache_key(
                runtime,
                "dialogue_collection_detail",
                (collection_id, other_channel, locale, secondary_locale, include_speakers),
            ),
            lambda: runtime.searcher.dialogue.get_collection(
                collection_id,
                channel=other_channel,
                locale=locale,
                secondary_locale=secondary_locale,
                include_speakers=include_speakers,
            ),
        )
    except KeyError:
        return None
    return NotFoundChannelMatch(
        channel=other_channel,
        version=_channel_version(info, other_channel),
        url=_build_match_url(
            f"/dialogue/collections/{quote(collection_id, safe=':')}",
            channel=other_channel,
            locale=locale,
            secondary_locale=secondary_locale,
        ),
        is_diff=False,
    )


async def _find_other_channel_conversation_match(
    runtime: WebRuntime,
    conversation_key: str,
    *,
    current_channel: Channel,
    locale: Locale,
    secondary_locale: Locale | None,
) -> NotFoundChannelMatch | None:
    info = runtime.bundle_info
    other_channel = _other_channel(current_channel)
    if not info.has_dialogue(other_channel) or not conversation_key:
        return None
    try:
        await runtime.cache.run_cached(
            _cache_key(
                runtime,
                "dialogue_conversation",
                (conversation_key, other_channel, locale, secondary_locale),
            ),
            lambda: runtime.searcher.dialogue.get_conversation(
                conversation_key,
                channel=other_channel,
                locale=locale,
                secondary_locale=secondary_locale,
            ),
        )
    except KeyError:
        return None
    encoded_path = "/".join(quote(part, safe=":") for part in conversation_key.split("/"))
    return NotFoundChannelMatch(
        channel=other_channel,
        version=_channel_version(info, other_channel),
        url=_build_match_url(
            f"/dialogue/conversations/{encoded_path}",
            channel=other_channel,
            locale=locale,
            secondary_locale=secondary_locale,
        ),
        is_diff=False,
    )


def _load_permanent_mode_collections(
    runtime: WebRuntime,
    channel: Channel,
    locale: Locale,
) -> list[CollectionSummary]:
    dialogue = runtime.searcher.dialogue
    items: list[CollectionSummary] = []
    for mode_kind in _PERMANENT_MODE_KINDS:
        items.extend(dialogue.list_collections(channel=channel, locale=locale, kind=mode_kind))
    return items


def _load_unbounded_pools(
    runtime: WebRuntime,
    channel: Channel,
    locale: Locale,
) -> list[CollectionSummary]:
    dialogue = runtime.searcher.dialogue
    pools: list[CollectionSummary] = []
    for pool_kind in _UNBOUNDED_POOL_KINDS:
        pools.extend(dialogue.list_collections(channel=channel, locale=locale, kind=pool_kind))
    pools.sort(key=lambda item: (-item.line_count, -item.redacted_line_count, item.collection_id))
    return pools


def _count_changelog_statuses(
    items: Sequence[
        ChapterSummary | ActivitySummary | QuestTagSummary | QuestSeriesSummary | CollectionSummary
    ],
) -> DialogueChangeFilterCounts:
    changed = 0
    new = 0
    for item in items:
        if item.changelog_status is not None:
            changed += 1
            if item.changelog_status == "new":
                new += 1
    return DialogueChangeFilterCounts(all=len(items), changed=changed, new=new)


def _cache_key(runtime: WebRuntime, namespace: str, payload: object) -> tuple[str, str, bytes]:
    return (runtime.bundle_info.manifest_sha256, namespace, _CACHE_KEY_ENCODER.encode(payload))


def _helper_headers(runtime: WebRuntime, version: str | None) -> dict[str, str]:
    cache_control = (
        _IMMUTABLE_CACHE_CONTROL
        if version is not None and version == runtime.bundle_info.short_sha
        else _NO_STORE_CACHE_CONTROL
    )
    return {"Cache-Control": cache_control, "Vary": "Accept-Encoding"}


def _accepts_gzip(request: Request[object, object, State]) -> bool:
    raw = request.headers.get("accept-encoding", "")
    if not raw:
        return False
    for item in raw.split(","):
        parts = item.split(";")
        coding = parts[0].strip().lower()
        if coding != "gzip":
            continue
        q_val = 1.0
        for param in parts[1:]:
            key, sep, val = param.partition("=")
            if sep and key.strip().lower() == "q":
                try:
                    q_val = float(val.strip())
                except ValueError:
                    q_val = 0.0
                break
        return q_val > 0.0
    return False


def _maybe_gzip(payload: bytes, *, want_gzip: bool) -> tuple[bytes, bool]:
    if want_gzip and len(payload) >= _EXCEL_GZIP_MIN_BYTES:
        return gzip.compress(payload, compresslevel=_EXCEL_GZIP_LEVEL), True
    return payload, False


def _resolve_container_label(runtime: WebRuntime, state: TextSearchQueryState) -> str | None:
    if not runtime.bundle_info.has_dialogue(state.channel):
        return None
    dialogue = runtime.searcher.dialogue
    try:
        if state.collection_id is not None:
            detail = dialogue.get_collection(
                state.collection_id,
                channel=state.channel,
                locale=state.locale,
                include_speakers=False,
            )
            return detail.collection.title or state.collection_id
        if state.chapter_id is not None:
            chapter = dialogue.get_chapter(
                state.chapter_id,
                channel=state.channel,
                locale=state.locale,
            ).chapter
            parts = [part for part in (chapter.num, chapter.title) if part]
            return " · ".join(parts) if parts else f"Chapter {state.chapter_id}"
        if state.activity_id is not None:
            activity = dialogue.get_activity(
                state.activity_id,
                channel=state.channel,
                locale=state.locale,
            )
            return activity.title or f"Activity {state.activity_id}"
    except KeyError, ValueError:
        return None
    return None


def _validate_autocomplete_params(
    q: str,
    limit: int,
    max_limit: int | None,
) -> str:
    if limit < 0:
        raise ValidationException("limit must be non-negative")
    if max_limit is not None and limit > max_limit:
        raise ValidationException(f"limit cannot exceed {max_limit}")
    cleaned_q = q.strip()
    if len(cleaned_q) > MAX_AUTOCOMPLETE_QUERY_CHARS:
        raise ValidationException(f"query cannot exceed {MAX_AUTOCOMPLETE_QUERY_CHARS} characters")
    return cleaned_q


async def _run_helper_cached[T](
    runtime: WebRuntime,
    key: tuple[str, str, bytes],
    loader: Callable[[], T],
) -> T:
    try:
        return await runtime.cache.run_cached(key, loader)
    except ValueError as exc:
        raise ValidationException(str(exc)) from exc


async def _execute_text_search(
    runtime: WebRuntime,
    request: Request[object, object, State],
    *,
    changelog_mode: bool,
) -> tuple[TextSearchQueryState, SearchResponse | None, str | None, str | None]:
    decoded = decode_text_search(
        request.query_params.multi_items(),
        has_beta=runtime.bundle_info.has_beta,
        limits=runtime.searcher.limits,
        has_rel_dialogue=runtime.bundle_info.has_rel_dialogue,
        has_beta_dialogue=runtime.bundle_info.has_beta_dialogue,
        changelog_mode=changelog_mode,
    )
    state = decoded.state
    if decoded.error is not None:
        return state, None, decoded.error, None

    active_label: str | None = None
    if (
        state.mode != "key"
        and runtime.bundle_info.has_dialogue(state.channel)
        and any(v is not None for v in (state.collection_id, state.chapter_id, state.activity_id))
    ):
        label_key = _cache_key(
            runtime,
            "container_label",
            (
                state.locale,
                state.channel,
                state.collection_id,
                state.chapter_id,
                state.activity_id,
            ),
        )
        active_label = await runtime.cache.run_cached(
            label_key,
            lambda: _resolve_container_label(runtime, state),
            cache_none=False,
        )

    if decoded.key_lookup is not None:
        lookup = decoded.key_lookup
        key = _cache_key(runtime, "lookup_key", lookup)
        try:
            response = await runtime.cache.run_cached(
                key,
                lambda: runtime.searcher.text.lookup_key(
                    lookup.text_key,
                    locale=lookup.locale,
                    text_source=lookup.text_source,
                    channel=lookup.channel,
                    include_history=lookup.include_history,
                    secondary_locale=lookup.secondary_locale,
                ),
            )
        except ValueError as exc:
            return state, None, str(exc), active_label
        return state, response, None, active_label

    if decoded.search_request is not None:
        search_req = decoded.search_request
        key = _cache_key(runtime, "text_search", search_req)
        try:
            response = await runtime.cache.run_cached(
                key,
                lambda: runtime.searcher.text.search(search_req),
            )
        except ValueError as exc:
            return state, None, str(exc), active_label
        return state, response, None, active_label

    return state, None, None, active_label


def _search_page_title(state: TextSearchQueryState, *, changelog_mode: bool) -> str:
    section = "Changelog" if changelog_mode else "Text Search"
    if state.mode == "fuzzy" and state.q.strip():
        snippet = " ".join(state.q.split())[:48]
        return f"{snippet} — {section} — {DEFAULT_SITE_TITLE}"
    if state.mode == "key" and state.key.strip():
        key_snippet = " ".join(state.key.split())[:48]
        return f"#{key_snippet} — {section} — {DEFAULT_SITE_TITLE}"
    return f"{section} — {DEFAULT_SITE_TITLE}"


def _iter_conversation_stems(conversations: Sequence[ConversationView]) -> Iterable[str]:
    for conv in conversations:
        for line in conv.lines:
            for voice in line.voices:
                yield voice.source_file


def _iter_redacted_talk_stems(talks: Sequence[RedactedTalkView]) -> Iterable[str]:
    for talk in talks:
        for line in talk.lines:
            for voice in line.voices:
                yield voice.source_file


def _resolve_collection_voice_audio(
    voice_index: VoiceIndex,
    *,
    bounded_content: BoundedCollectionContent | None,
    pool_page: PoolPageResponse | None,
    pool_window: PoolWindowResponse | None,
    redacted_page: RedactedTalksPageResponse | None,
) -> dict[str, dict[str, str]]:
    def _stems() -> Iterable[str]:
        if isinstance(bounded_content, QuestCollectionContent):
            for subquest in bounded_content.subquests:
                yield from _iter_conversation_stems(subquest.conversations)
                yield from _iter_redacted_talk_stems(subquest.redacted_talks)
            yield from _iter_conversation_stems(bounded_content.unattached_conversations)
            yield from _iter_redacted_talk_stems(bounded_content.unattached_redacted_talks)
        elif isinstance(bounded_content, FlatCollectionContent):
            yield from _iter_conversation_stems(bounded_content.conversations)
            yield from _iter_redacted_talk_stems(bounded_content.redacted_talks)
        if pool_page is not None:
            yield from _iter_conversation_stems(pool_page.conversations)
            yield from _iter_redacted_talk_stems(pool_page.redacted_talks)
        if pool_window is not None:
            yield from _iter_conversation_stems(pool_window.conversations)
        if redacted_page is not None:
            yield from _iter_redacted_talk_stems(redacted_page.talks)

    return voice_index.resolve_stems(_stems())


def _resolve_conversation_voice_audio(
    voice_index: VoiceIndex,
    conversation: ConversationView,
) -> dict[str, dict[str, str]]:
    return voice_index.resolve_stems(_iter_conversation_stems((conversation,)))


class _VoiceFilePlan(msgspec.Struct, frozen=True, kw_only=True):
    status_code: int
    file_size: int
    etag: str
    start: int = 0
    length: int = 0
    body: bytes | None = None


def _prepare_voice_file(
    resolved_file: Path,
    *,
    range_header: str | None,
    if_none_match: str | None,
    if_range: str | None,
    head_only: bool,
) -> _VoiceFilePlan | None:
    try:
        with resolved_file.open("rb") as fh:
            st = os.fstat(fh.fileno())
            if not stat.S_ISREG(st.st_mode):
                return None
            file_size = st.st_size
            etag = f'"{file_size:x}-{st.st_mtime_ns:x}"'
            if etag_matches(if_none_match, etag):
                return _VoiceFilePlan(status_code=304, file_size=file_size, etag=etag)
            effective_range = range_header
            if effective_range and if_range and not etag_matches(if_range, etag):
                effective_range = None
            start = 0
            length = file_size
            status_code = 200
            if effective_range:
                parsed = parse_byte_range(effective_range, file_size)
                if parsed == "unsatisfiable":
                    return _VoiceFilePlan(status_code=416, file_size=file_size, etag=etag)
                if parsed != "ignore":
                    start = parsed.start
                    length = parsed.end - parsed.start + 1
                    status_code = 206
            body: bytes | None = None
            if head_only or length == 0:
                body = b""
            elif length <= _VOICE_READ_DIRECT_LIMIT:
                if start > 0:
                    fh.seek(start)
                body = fh.read(length)
            return _VoiceFilePlan(
                status_code=status_code,
                file_size=file_size,
                etag=etag,
                start=start,
                length=length,
                body=body,
            )
    except OSError:
        return None


def _open_binary_file(path: Path) -> BinaryIO:
    return path.open("rb")


async def _stream_voice_file(
    resolved_file: Path,
    *,
    start: int,
    length: int,
) -> AsyncGenerator[bytes]:
    fh = await anyio.to_thread.run_sync(_open_binary_file, resolved_file)
    try:
        if start > 0:
            await anyio.to_thread.run_sync(fh.seek, start)
        remaining = length
        while remaining > 0:
            chunk = await anyio.to_thread.run_sync(
                fh.read,
                min(_VOICE_STREAM_CHUNK_BYTES, remaining),
            )
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk
    finally:
        with anyio.CancelScope(shield=True):
            await anyio.to_thread.run_sync(fh.close)


class HealthController(Controller):
    path = "/health"

    @get("", name="health", include_in_schema=False)
    async def health(self, runtime: NamedDependency[WebRuntime]) -> Response[HealthResponse]:
        stats = runtime.cache.stats()
        info = runtime.bundle_info
        voice_snapshot = runtime.voice_snapshot()
        return Response(
            content=HealthResponse(
                status="ok",
                bundle_short_sha=info.short_sha,
                latest_rel=info.latest_rel,
                latest_beta=info.latest_beta,
                cache_hits=stats.hits,
                cache_misses=stats.misses,
                cache_coalesced=stats.coalesced,
                cache_size=stats.size,
                voice_enabled=voice_snapshot is not None,
                voice_revision=voice_snapshot.revision if voice_snapshot is not None else None,
            ),
            headers={"Cache-Control": _NO_STORE_CACHE_CONTROL},
        )


class VoiceController(Controller):
    path = LOCAL_VOICE_BASE_URL
    include_in_schema = False

    @route(
        "/{lang:str}/{audio_path:path}",
        http_method=[HttpMethod.GET, HttpMethod.HEAD],
        name="local_voice_audio",
    )
    async def serve_audio(
        self,
        request: Request[object, object, State],
        runtime: NamedDependency[WebRuntime],
        lang: FromPath[str],
        audio_path: FromPath[str],
        v: FromQuery[str | None] = None,
    ) -> Response[bytes] | Stream:
        voice = runtime.voice
        if voice is None or voice.local_dir is None:
            raise NotFoundException("Voice audio not available")
        normalized_path = audio_path.removeprefix("/")
        resolved = await anyio.to_thread.run_sync(voice.resolve_local_file, lang, normalized_path)
        if resolved is None:
            raise NotFoundException("Voice audio file not found")
        resolved_file, mime_type = resolved
        head_only = request.method == "HEAD"
        plan = await anyio.to_thread.run_sync(
            lambda: _prepare_voice_file(
                resolved_file,
                range_header=request.headers.get("range"),
                if_none_match=request.headers.get("if-none-match"),
                if_range=request.headers.get("if-range"),
                head_only=head_only,
            )
        )
        if plan is None:
            raise NotFoundException("Voice audio file not found")
        cache_control = (
            _VOICE_CACHE_IMMUTABLE if v is not None and v.strip() else _VOICE_CACHE_REVALIDATE
        )
        cors_headers = {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Expose-Headers": _VOICE_CORS_EXPOSE_HEADERS,
        }
        if plan.status_code == 304:
            return Response(
                content=b"",
                status_code=304,
                headers={
                    "Accept-Ranges": "bytes",
                    "ETag": plan.etag,
                    "Cache-Control": cache_control,
                    **cors_headers,
                },
            )
        if plan.status_code == 416:
            return Response(
                content=b"",
                status_code=416,
                media_type=MediaType.TEXT,
                headers={
                    "Accept-Ranges": "bytes",
                    "Content-Range": f"bytes */{plan.file_size}",
                    "Cache-Control": _NO_STORE_CACHE_CONTROL,
                    **cors_headers,
                },
            )
        headers: dict[str, str] = {
            "Accept-Ranges": "bytes",
            "Content-Length": str(plan.length),
            "ETag": plan.etag,
            "Cache-Control": cache_control,
            **cors_headers,
        }
        if plan.status_code == 206:
            headers["Content-Range"] = (
                f"bytes {plan.start}-{plan.start + plan.length - 1}/{plan.file_size}"
            )
        if plan.body is not None:
            return Response(
                content=plan.body,
                status_code=plan.status_code,
                media_type=mime_type,
                headers=headers,
            )
        return Stream(
            _stream_voice_file(resolved_file, start=plan.start, length=plan.length),
            status_code=plan.status_code,
            media_type=mime_type,
            headers=headers,
        )


class RobotsController(Controller):
    path = "/robots.txt"

    @get("", name="robots_txt", include_in_schema=False)
    async def robots_txt(self, runtime: NamedDependency[WebRuntime]) -> Response[str]:
        return Response(
            content=render_robots_txt(runtime.asset_url),
            media_type=MediaType.TEXT,
            headers={"Cache-Control": _ROBOTS_CACHE_CONTROL},
        )


class FaviconController(Controller):
    path = "/favicon.ico"

    @get("", name="favicon_ico", include_in_schema=False)
    async def favicon_ico(self, runtime: NamedDependency[WebRuntime]) -> Response[bytes]:
        if runtime.favicon_ico is None:
            raise NotFoundException("Favicon not found")
        return Response(
            content=runtime.favicon_ico,
            media_type="image/x-icon",
            headers={"Cache-Control": _FAVICON_CACHE_CONTROL},
        )


class PageController(Controller):
    path = "/"

    @get("", name="home", component="Home")
    async def home(
        self,
        request: Request[object, object, State],
        runtime: NamedDependency[WebRuntime],
    ) -> dict[str, object]:
        info = runtime.bundle_info
        resolved_channel = parse_page_channel(
            request.query_params.getall("channel", []),
            has_beta=info.has_beta,
        )
        parts: list[str] = []
        if info.latest_rel is not None:
            parts.append(f"REL {info.latest_rel}")
        if info.latest_beta is not None:
            parts.append(f"BETA {info.latest_beta}")
        title = f"{DEFAULT_SITE_TITLE} — {' / '.join(parts)}" if parts else DEFAULT_SITE_TITLE
        set_page_meta(
            request,
            title=title,
            description=DEFAULT_SITE_DESCRIPTION,
        )
        return inertia_page_content(
            request,
            runtime,
            HomePageProps(
                bundle=info,
                channel=resolved_channel,
                supported_locales=list(LOCALES),
                versions=runtime.versions,
                archive_stats=runtime.archive_stats,
                patch_summary=runtime.patch_summary(resolved_channel),
            ),
        )

    @get("/text", name="text_search", component="TextSearch")
    async def text_search(
        self,
        request: Request[object, object, State],
        runtime: NamedDependency[WebRuntime],
    ) -> dict[str, object]:
        info = runtime.bundle_info
        state, response, error, active_label = await _execute_text_search(
            runtime,
            request,
            changelog_mode=False,
        )
        set_page_meta(
            request,
            title=_search_page_title(state, changelog_mode=False),
            description=DEFAULT_SITE_DESCRIPTION,
        )
        return inertia_page_content(
            request,
            runtime,
            TextSearchPageProps(
                bundle=info,
                supported_locales=list(LOCALES),
                versions=runtime.versions,
                state=state,
                response=response,
                error=error,
                active_container_label=active_label,
                max_exact_terms=MAX_EXACT_TERMS,
                max_query_chars=MAX_SEARCH_QUERY_CHARS,
                max_search_offset=runtime.searcher.limits.max_search_offset,
                max_doc_keys_offset=runtime.searcher.limits.max_doc_keys_offset,
            ),
        )

    @get("/dialogue", name="dialogue_index", component="DialogueIndex")
    async def dialogue_index(
        self,
        request: Request[object, object, State],
        runtime: NamedDependency[WebRuntime],
    ) -> dict[str, object]:
        info = runtime.bundle_info
        state = decode_dialogue_index(
            request.query_params.multi_items(),
            limits=runtime.searcher.limits,
            has_beta=info.has_beta_dialogue,
            has_rel=info.has_rel_dialogue,
        )
        dialogue = runtime.searcher.dialogue
        counts = await runtime.cache.run_cached(
            _cache_key(runtime, "dialogue_browse_counts", (state.channel,)),
            lambda: dialogue.browse_counts(channel=state.channel),
        )
        quest_tags: list[QuestTagSummary] = []
        chapters: list[ChapterSummary] = []
        quests_page: QuestListPage | None = None
        quest_series: list[QuestSeriesSummary] = []
        activities: list[ActivitySummary] = []
        anecdotes: list[CollectionSummary] = []
        collections: list[CollectionSummary] = []
        collections_page: CollectionListPage | None = None
        pools: list[CollectionSummary] = []
        filter_counts: DialogueChangeFilterCounts | None = None

        if state.tab == "chapters":
            chapters = await runtime.cache.run_cached(
                _cache_key(runtime, "dialogue_chapters", (state.channel, state.locale)),
                lambda: dialogue.list_chapters(channel=state.channel, locale=state.locale),
            )
            filter_counts = _count_changelog_statuses(chapters)
        elif state.tab == "quests":
            if state.quests_view == "series":
                quest_series = await runtime.cache.run_cached(
                    _cache_key(runtime, "dialogue_quest_series", (state.channel, state.locale)),
                    lambda: dialogue.list_quest_series(channel=state.channel, locale=state.locale),
                )
                filter_counts = _count_changelog_statuses(quest_series)
            else:
                offset = (state.page - 1) * state.limit
                quests_page = await runtime.cache.run_cached(
                    _cache_key(
                        runtime,
                        "dialogue_quests_page",
                        (
                            state.channel,
                            state.locale,
                            state.quest_family,
                            state.q,
                            state.change,
                            state.limit,
                            offset,
                        ),
                    ),
                    lambda: dialogue.list_quests(
                        channel=state.channel,
                        locale=state.locale,
                        quest_family=state.quest_family,
                        query=state.q or None,
                        include_empty=True,
                        change_filter=state.change,
                        limit=state.limit,
                        offset=offset,
                    ),
                )
                filter_counts = quests_page.filter_counts
        elif state.tab == "tags":
            quest_tags = await runtime.cache.run_cached(
                _cache_key(runtime, "dialogue_quest_tags", (state.channel, state.locale)),
                lambda: dialogue.list_quest_tags(channel=state.channel, locale=state.locale),
            )
            filter_counts = _count_changelog_statuses(quest_tags)
        elif state.tab == "events":
            activities = await runtime.cache.run_cached(
                _cache_key(runtime, "dialogue_activities", (state.channel, state.locale)),
                lambda: dialogue.list_activities(channel=state.channel, locale=state.locale),
            )
            filter_counts = _count_changelog_statuses(activities)
        elif state.tab == "anecdotes":
            anecdotes = await runtime.cache.run_cached(
                _cache_key(runtime, "dialogue_anecdotes", (state.channel, state.locale)),
                lambda: dialogue.list_collections(
                    channel=state.channel, locale=state.locale, kind="anecdote"
                ),
            )
            filter_counts = _count_changelog_statuses(anecdotes)
        elif state.tab == "modes":
            collections = await runtime.cache.run_cached(
                _cache_key(runtime, "dialogue_modes", (state.channel, state.locale)),
                lambda: _load_permanent_mode_collections(runtime, state.channel, state.locale),
            )
            filter_counts = _count_changelog_statuses(collections)
        elif state.tab == "npc":
            collections_page = await runtime.cache.run_cached(
                _cache_key(
                    runtime,
                    "dialogue_collections_page",
                    (
                        state.channel,
                        state.locale,
                        "npc",
                        state.q,
                        state.change,
                        state.page,
                        state.limit,
                    ),
                ),
                lambda: dialogue.list_collections_page(
                    "npc",
                    channel=state.channel,
                    locale=state.locale,
                    query=state.q or None,
                    change=state.change,
                    page=state.page,
                    limit=state.limit,
                ),
            )
            filter_counts = collections_page.change_counts
        elif state.tab == "pools":
            pools = await runtime.cache.run_cached(
                _cache_key(runtime, "dialogue_pools", (state.channel, state.locale)),
                lambda: _load_unbounded_pools(runtime, state.channel, state.locale),
            )
            filter_counts = _count_changelog_statuses(pools)

        set_page_meta(
            request,
            title=f"Dialogue — {DEFAULT_SITE_TITLE}",
            description=DEFAULT_SITE_DESCRIPTION,
        )
        return inertia_page_content(
            request,
            runtime,
            DialogueIndexPageProps(
                bundle=info,
                supported_locales=list(LOCALES),
                versions=runtime.versions,
                state=state,
                counts=counts,
                filter_counts=filter_counts,
                quest_tags=quest_tags,
                chapters=chapters,
                quests_page=quests_page,
                quest_series=quest_series,
                activities=activities,
                anecdotes=anecdotes,
                collections=collections,
                collections_page=collections_page,
                pools=pools,
            ),
        )

    @get(
        "/dialogue/chapters/{chapter_id:int}",
        name="dialogue_chapter",
        component="DialogueChapter",
    )
    async def dialogue_chapter(
        self,
        request: Request[object, object, State],
        runtime: NamedDependency[WebRuntime],
        chapter_id: FromPath[int],
    ) -> dict[str, object]:
        info = runtime.bundle_info
        resolved_channel = parse_page_channel(
            request.query_params.getall("channel", []),
            has_beta=info.has_beta_dialogue,
            has_rel=info.has_rel_dialogue,
        )
        resolved_locale = parse_locale(request.query_params.get("locale"))
        if chapter_id < 0 or chapter_id > (1 << 63) - 1:
            raise PageNotFoundError(
                f"Chapter not found: {chapter_id}",
                reason="dialogue_chapter",
                resource_id=str(chapter_id),
                channel=resolved_channel,
            )
        try:
            chapter_data = await runtime.cache.run_cached(
                _cache_key(
                    runtime, "dialogue_chapter", (chapter_id, resolved_channel, resolved_locale)
                ),
                lambda: runtime.searcher.dialogue.get_chapter(
                    chapter_id, channel=resolved_channel, locale=resolved_locale
                ),
            )
        except KeyError as exc:
            other_match = await _find_other_channel_chapter_match(
                runtime,
                chapter_id,
                current_channel=resolved_channel,
                locale=resolved_locale,
            )
            raise PageNotFoundError(
                _key_error_detail(exc),
                reason="dialogue_chapter",
                resource_id=str(chapter_id),
                channel=resolved_channel,
                other_channel_match=other_match,
            ) from exc
        ch = chapter_data.chapter
        heading = " ".join(part for part in (ch.num, ch.title) if part) or f"Chapter {chapter_id}"
        set_page_meta(
            request,
            title=f"{heading} — Dialogue — {DEFAULT_SITE_TITLE}",
            description=DEFAULT_SITE_DESCRIPTION,
        )
        return inertia_page_content(
            request,
            runtime,
            DialogueChapterPageProps(
                bundle=info,
                supported_locales=list(LOCALES),
                versions=runtime.versions,
                channel=resolved_channel,
                locale=resolved_locale,
                chapter=chapter_data,
            ),
        )

    @get(
        "/dialogue/series/{series_id:int}",
        name="dialogue_series",
        component="DialogueSeries",
    )
    async def dialogue_series(
        self,
        request: Request[object, object, State],
        runtime: NamedDependency[WebRuntime],
        series_id: FromPath[int],
    ) -> dict[str, object]:
        info = runtime.bundle_info
        resolved_channel = parse_page_channel(
            request.query_params.getall("channel", []),
            has_beta=info.has_beta_dialogue,
            has_rel=info.has_rel_dialogue,
        )
        resolved_locale = parse_locale(request.query_params.get("locale"))
        if series_id <= 0 or series_id > (1 << 63) - 1:
            raise PageNotFoundError(
                f"Quest series not found: {series_id}",
                reason="dialogue_series",
                resource_id=str(series_id),
                channel=resolved_channel,
            )
        try:
            series_data = await runtime.cache.run_cached(
                _cache_key(
                    runtime, "dialogue_series", (series_id, resolved_channel, resolved_locale)
                ),
                lambda: runtime.searcher.dialogue.get_quest_series(
                    series_id, channel=resolved_channel, locale=resolved_locale
                ),
            )
        except KeyError as exc:
            other_match = await _find_other_channel_series_match(
                runtime,
                series_id,
                current_channel=resolved_channel,
                locale=resolved_locale,
            )
            raise PageNotFoundError(
                _key_error_detail(exc),
                reason="dialogue_series",
                resource_id=str(series_id),
                channel=resolved_channel,
                other_channel_match=other_match,
            ) from exc
        heading = series_data.series.title or f"Series {series_id}"
        set_page_meta(
            request,
            title=f"{heading} — Dialogue — {DEFAULT_SITE_TITLE}",
            description=DEFAULT_SITE_DESCRIPTION,
        )
        return inertia_page_content(
            request,
            runtime,
            DialogueSeriesPageProps(
                bundle=info,
                supported_locales=list(LOCALES),
                versions=runtime.versions,
                channel=resolved_channel,
                locale=resolved_locale,
                series=series_data,
            ),
        )

    @get(
        "/dialogue/activities/{activity_id:int}",
        name="dialogue_activity",
        component="DialogueActivity",
    )
    async def dialogue_activity(
        self,
        request: Request[object, object, State],
        runtime: NamedDependency[WebRuntime],
        activity_id: FromPath[int],
    ) -> dict[str, object]:
        info = runtime.bundle_info
        resolved_channel = parse_page_channel(
            request.query_params.getall("channel", []),
            has_beta=info.has_beta_dialogue,
            has_rel=info.has_rel_dialogue,
        )
        resolved_locale = parse_locale(request.query_params.get("locale"))
        if activity_id < 0 or activity_id > (1 << 63) - 1:
            raise PageNotFoundError(
                f"Activity not found: {activity_id}",
                reason="dialogue_activity",
                resource_id=str(activity_id),
                channel=resolved_channel,
            )
        try:
            activity_data = await runtime.cache.run_cached(
                _cache_key(
                    runtime, "dialogue_activity", (activity_id, resolved_channel, resolved_locale)
                ),
                lambda: runtime.searcher.dialogue.get_activity(
                    activity_id, channel=resolved_channel, locale=resolved_locale
                ),
            )
        except KeyError as exc:
            other_match = await _find_other_channel_activity_match(
                runtime,
                activity_id,
                current_channel=resolved_channel,
                locale=resolved_locale,
            )
            raise PageNotFoundError(
                _key_error_detail(exc),
                reason="dialogue_activity",
                resource_id=str(activity_id),
                channel=resolved_channel,
                other_channel_match=other_match,
            ) from exc
        heading = activity_data.title or f"Activity {activity_id}"
        set_page_meta(
            request,
            title=f"{heading} — Dialogue — {DEFAULT_SITE_TITLE}",
            description=DEFAULT_SITE_DESCRIPTION,
        )
        return inertia_page_content(
            request,
            runtime,
            DialogueActivityPageProps(
                bundle=info,
                supported_locales=list(LOCALES),
                versions=runtime.versions,
                channel=resolved_channel,
                locale=resolved_locale,
                activity=activity_data,
            ),
        )

    @get("/dialogue/tags/{tag:str}", name="dialogue_tag", component="DialogueTag")
    async def dialogue_tag(
        self,
        request: Request[object, object, State],
        runtime: NamedDependency[WebRuntime],
        tag: FromPath[str],
    ) -> dict[str, object]:
        info = runtime.bundle_info
        resolved_channel = parse_page_channel(
            request.query_params.getall("channel", []),
            has_beta=info.has_beta_dialogue,
            has_rel=info.has_rel_dialogue,
        )
        resolved_locale = parse_locale(request.query_params.get("locale"))
        if len(tag) > MAX_SEARCH_QUERY_CHARS:
            raise PageNotFoundError(
                f"Quest tag not found: {tag}",
                reason="dialogue_tag",
                resource_id=tag.strip() or None,
                channel=resolved_channel,
            )
        dialogue = runtime.searcher.dialogue
        try:
            tag_data = await runtime.cache.run_cached(
                _cache_key(runtime, "dialogue_tag", (tag, resolved_channel, resolved_locale)),
                lambda: dialogue.get_quest_tag(
                    tag, channel=resolved_channel, locale=resolved_locale
                ),
            )
        except KeyError as exc:
            other_match = await _find_other_channel_tag_match(
                runtime,
                tag,
                current_channel=resolved_channel,
                locale=resolved_locale,
            )
            raise PageNotFoundError(
                _key_error_detail(exc),
                reason="dialogue_tag",
                resource_id=tag.strip() or None,
                channel=resolved_channel,
                other_channel_match=other_match,
            ) from exc
        all_tags = await runtime.cache.run_cached(
            _cache_key(runtime, "dialogue_quest_tags", (resolved_channel, resolved_locale)),
            lambda: dialogue.list_quest_tags(channel=resolved_channel, locale=resolved_locale),
        )
        set_page_meta(
            request,
            title=f"{tag_data.tag} — Dialogue — {DEFAULT_SITE_TITLE}",
            description=DEFAULT_SITE_DESCRIPTION,
        )
        return inertia_page_content(
            request,
            runtime,
            DialogueTagPageProps(
                bundle=info,
                supported_locales=list(LOCALES),
                versions=runtime.versions,
                channel=resolved_channel,
                locale=resolved_locale,
                tag_data=tag_data,
                all_tags=all_tags,
            ),
        )

    @get(
        "/dialogue/collections/{collection_id:str}",
        name="dialogue_collection",
        component="DialogueCollection",
    )
    async def dialogue_collection(
        self,
        request: Request[object, object, State],
        runtime: NamedDependency[WebRuntime],
        collection_id: FromPath[str],
    ) -> dict[str, object]:
        info = runtime.bundle_info
        state, error = decode_dialogue_collection(
            request.query_params.multi_items(),
            limits=runtime.searcher.limits,
            has_beta=info.has_beta_dialogue,
            has_rel=info.has_rel_dialogue,
        )
        if len(collection_id) > MAX_SEARCH_QUERY_CHARS:
            raise PageNotFoundError(
                f"Dialogue collection not found: {collection_id}",
                reason="dialogue_collection",
                resource_id=collection_id.strip() or None,
                channel=state.channel,
            )
        dialogue = runtime.searcher.dialogue
        expect_bounded = collection_id.startswith(_BOUNDED_COLLECTION_PREFIXES)
        try:
            detail = await runtime.cache.run_cached(
                _cache_key(
                    runtime,
                    "dialogue_collection_detail",
                    (
                        collection_id,
                        state.channel,
                        state.locale,
                        state.secondary_locale,
                        expect_bounded,
                    ),
                ),
                lambda: dialogue.get_collection(
                    collection_id,
                    channel=state.channel,
                    locale=state.locale,
                    secondary_locale=state.secondary_locale,
                    include_speakers=expect_bounded,
                ),
            )
        except KeyError as exc:
            other_match = await _find_other_channel_collection_match(
                runtime,
                collection_id,
                current_channel=state.channel,
                locale=state.locale,
                secondary_locale=state.secondary_locale,
            )
            raise PageNotFoundError(
                _key_error_detail(exc),
                reason="dialogue_collection",
                resource_id=collection_id.strip() or None,
                channel=state.channel,
                other_channel_match=other_match,
            ) from exc
        if detail.is_bounded and not expect_bounded:
            detail = await runtime.cache.run_cached(
                _cache_key(
                    runtime,
                    "dialogue_collection_detail",
                    (collection_id, state.channel, state.locale, state.secondary_locale, True),
                ),
                lambda: dialogue.get_collection(
                    collection_id,
                    channel=state.channel,
                    locale=state.locale,
                    secondary_locale=state.secondary_locale,
                    include_speakers=True,
                ),
            )

        bounded_content: BoundedCollectionContent | None = None
        pool_page: PoolPageResponse | None = None
        pool_window: PoolWindowResponse | None = None
        redacted_page: RedactedTalksPageResponse | None = None

        if detail.is_bounded:
            if state.view != "conversations":
                state = msgspec.structs.replace(state, view="conversations")
            bounded_content = await runtime.cache.run_cached(
                _cache_key(
                    runtime,
                    "dialogue_collection_content",
                    (
                        collection_id,
                        state.channel,
                        state.locale,
                        state.secondary_locale,
                        state.changes,
                    ),
                ),
                lambda: dialogue.get_collection_content(
                    collection_id,
                    channel=state.channel,
                    locale=state.locale,
                    secondary_locale=state.secondary_locale,
                    include_changes=state.changes,
                ),
            )
        elif state.view == "redacted" and detail.collection.redacted_line_count > 0:
            offset = (state.page - 1) * state.limit
            redacted_page = await runtime.cache.run_cached(
                _cache_key(
                    runtime,
                    "dialogue_redacted_talks_page",
                    (
                        collection_id,
                        state.channel,
                        state.locale,
                        state.secondary_locale,
                        state.limit,
                        offset,
                    ),
                ),
                lambda: dialogue.get_redacted_talks_page(
                    collection_id,
                    channel=state.channel,
                    locale=state.locale,
                    limit=state.limit,
                    offset=offset,
                    secondary_locale=state.secondary_locale,
                ),
            )
        else:
            if state.view != "conversations":
                state = msgspec.structs.replace(state, view="conversations")
            if state.node is not None:
                target_node = state.node
                try:
                    pool_window = await runtime.cache.run_cached(
                        _cache_key(
                            runtime,
                            "dialogue_pool_window",
                            (
                                collection_id,
                                state.channel,
                                target_node,
                                state.radius,
                                state.locale,
                                state.secondary_locale,
                                state.changes,
                            ),
                        ),
                        lambda: dialogue.get_pool_window(
                            collection_id,
                            target_node,
                            channel=state.channel,
                            radius=state.radius,
                            locale=state.locale,
                            secondary_locale=state.secondary_locale,
                            include_changes=state.changes,
                        ),
                    )
                except KeyError:
                    error = f"Dialog node #{target_node} not found in {collection_id}"
            if pool_window is None:
                offset = (state.page - 1) * state.limit
                pool_page = await runtime.cache.run_cached(
                    _cache_key(
                        runtime,
                        "dialogue_pool_page",
                        (
                            collection_id,
                            state.channel,
                            state.locale,
                            state.secondary_locale,
                            state.limit,
                            offset,
                            state.changes,
                        ),
                    ),
                    lambda: dialogue.get_pool_page(
                        collection_id,
                        channel=state.channel,
                        locale=state.locale,
                        limit=state.limit,
                        offset=offset,
                        secondary_locale=state.secondary_locale,
                        changes_only=state.changes,
                    ),
                )

        voice_snapshot = runtime.voice_snapshot()
        voice_config: VoiceConfigView | None = None
        voice_audio: dict[str, dict[str, str]] = {}
        if voice_snapshot is not None:
            voice_config = voice_snapshot.config
            voice_audio = await runtime.cache.run_cached(
                _cache_key(
                    runtime,
                    "dialogue_collection_voice",
                    (
                        collection_id,
                        state.channel,
                        state.locale,
                        state.secondary_locale,
                        state.view,
                        state.changes,
                        state.node,
                        state.radius,
                        state.page,
                        state.limit,
                        voice_snapshot.revision,
                    ),
                ),
                lambda: _resolve_collection_voice_audio(
                    voice_snapshot.index,
                    bounded_content=bounded_content,
                    pool_page=pool_page,
                    pool_window=pool_window,
                    redacted_page=redacted_page,
                ),
            )

        heading = detail.collection.title or collection_id
        set_page_meta(
            request,
            title=f"{heading} — Dialogue — {DEFAULT_SITE_TITLE}",
            description=DEFAULT_SITE_DESCRIPTION,
        )
        return inertia_page_content(
            request,
            runtime,
            DialogueCollectionPageProps(
                bundle=info,
                supported_locales=list(LOCALES),
                versions=runtime.versions,
                state=state,
                detail=detail,
                bounded_content=bounded_content,
                pool_page=pool_page,
                pool_window=pool_window,
                redacted_page=redacted_page,
                error=error,
                voice_config=voice_config,
                voice_audio=voice_audio,
            ),
        )

    @get(
        "/dialogue/conversations/{conversation_key:path}",
        name="dialogue_conversation",
        component="DialogueConversation",
    )
    async def dialogue_conversation(
        self,
        request: Request[object, object, State],
        runtime: NamedDependency[WebRuntime],
        conversation_key: FromPath[str],
    ) -> dict[str, object]:
        info = runtime.bundle_info
        resolved_channel = parse_page_channel(
            request.query_params.getall("channel", []),
            has_beta=info.has_beta_dialogue,
            has_rel=info.has_rel_dialogue,
        )
        resolved_locale = parse_locale(request.query_params.get("locale"))
        resolved_secondary = parse_secondary_locale(
            request.query_params.get("secondary"),
            resolved_locale,
        )
        normalized_key = conversation_key.lstrip("/")
        if len(normalized_key) > MAX_SEARCH_QUERY_CHARS:
            raise PageNotFoundError(
                f"Conversation not found: {normalized_key}",
                reason="dialogue_conversation",
                resource_id=normalized_key.strip() or None,
                channel=resolved_channel,
            )
        try:
            conv_data = await runtime.cache.run_cached(
                _cache_key(
                    runtime,
                    "dialogue_conversation",
                    (normalized_key, resolved_channel, resolved_locale, resolved_secondary),
                ),
                lambda: runtime.searcher.dialogue.get_conversation(
                    normalized_key,
                    channel=resolved_channel,
                    locale=resolved_locale,
                    secondary_locale=resolved_secondary,
                ),
            )
        except KeyError as exc:
            other_match = await _find_other_channel_conversation_match(
                runtime,
                normalized_key,
                current_channel=resolved_channel,
                locale=resolved_locale,
                secondary_locale=resolved_secondary,
            )
            raise PageNotFoundError(
                _key_error_detail(exc),
                reason="dialogue_conversation",
                resource_id=normalized_key.strip() or None,
                channel=resolved_channel,
                other_channel_match=other_match,
            ) from exc
        voice_snapshot = runtime.voice_snapshot()
        voice_config: VoiceConfigView | None = None
        voice_audio: dict[str, dict[str, str]] = {}
        if voice_snapshot is not None:
            voice_config = voice_snapshot.config
            voice_audio = await runtime.cache.run_cached(
                _cache_key(
                    runtime,
                    "dialogue_conversation_voice",
                    (
                        normalized_key,
                        resolved_channel,
                        resolved_locale,
                        resolved_secondary,
                        voice_snapshot.revision,
                    ),
                ),
                lambda: _resolve_conversation_voice_audio(
                    voice_snapshot.index,
                    conv_data.conversation,
                ),
            )

        heading = conv_data.collection_title or normalized_key
        set_page_meta(
            request,
            title=f"{heading} — Dialogue — {DEFAULT_SITE_TITLE}",
            description=DEFAULT_SITE_DESCRIPTION,
        )
        return inertia_page_content(
            request,
            runtime,
            DialogueConversationPageProps(
                bundle=info,
                supported_locales=list(LOCALES),
                versions=runtime.versions,
                channel=resolved_channel,
                locale=resolved_locale,
                secondary_locale=resolved_secondary,
                data=conv_data,
                voice_config=voice_config,
                voice_audio=voice_audio,
            ),
        )

    @get("/excel", name="excel_index", component="ExcelIndex")
    async def excel_index(
        self,
        request: Request[object, object, State],
        runtime: NamedDependency[WebRuntime],
    ) -> dict[str, object]:
        info = runtime.bundle_info
        state = decode_excel_index(
            request.query_params.multi_items(),
            has_beta=info.has_beta,
        )
        data = await runtime.cache.run_cached(
            _cache_key(runtime, "excel_files", (state.channel, state.locale)),
            lambda: runtime.searcher.excel.list_files(
                channel=state.channel,
                locale=state.locale,
            ),
        )
        set_page_meta(
            request,
            title=f"Excel Tables — {DEFAULT_SITE_TITLE}",
            description=DEFAULT_SITE_DESCRIPTION,
        )
        return inertia_page_content(
            request,
            runtime,
            ExcelIndexPageProps(
                bundle=info,
                supported_locales=list(LOCALES),
                versions=runtime.versions,
                state=state,
                data=data,
            ),
        )

    @get("/excel/{filename:str}", name="excel_file", component="ExcelFile")
    async def excel_file(
        self,
        request: Request[object, object, State],
        runtime: NamedDependency[WebRuntime],
        filename: FromPath[str],
    ) -> dict[str, object]:
        info = runtime.bundle_info
        state, error = decode_excel_file(
            request.query_params.multi_items(),
            has_beta=info.has_beta,
        )
        if not _is_strict_excel_filename(filename):
            raise PageNotFoundError(
                f"Excel file not found: {filename}",
                reason="excel_file",
                resource_id=filename.strip() or None,
                channel=state.channel,
            )
        excel = runtime.searcher.excel
        records_data: ExcelRecordsResponse | None = None
        file_meta: ExcelFileMeta | None = None

        if state.view == "records":
            if error is None:
                try:
                    records_data = await runtime.cache.run_cached(
                        _cache_key(
                            runtime,
                            "excel_records",
                            (
                                filename,
                                state.channel,
                                state.locale,
                                state.secondary_locale,
                                state.q,
                                state.line,
                                state.record,
                                state.page,
                                state.limit,
                            ),
                        ),
                        lambda: excel.get_records(
                            filename,
                            channel=state.channel,
                            locale=state.locale,
                            secondary_locale=state.secondary_locale,
                            query=state.q or None,
                            scope="text",
                            around_line=state.line,
                            record_id=state.record,
                            page=state.page,
                            limit=state.limit,
                        ),
                    )
                except KeyError as exc:
                    detail = _key_error_detail(exc)
                    if state.record is None or detail.startswith("Excel file not found:"):
                        other_match = await _find_other_channel_excel_match(
                            runtime,
                            filename,
                            current_channel=state.channel,
                            locale=state.locale,
                            secondary_locale=state.secondary_locale,
                            for_diff=False,
                        )
                        raise PageNotFoundError(
                            detail,
                            reason="excel_file",
                            resource_id=filename,
                            channel=state.channel,
                            other_channel_match=other_match,
                        ) from exc
                    error = f"Record #{state.record} not found in {filename}"
                except ValueError as exc:
                    error = str(exc)
            if records_data is None:
                try:
                    records_data = await runtime.cache.run_cached(
                        _cache_key(
                            runtime,
                            "excel_records",
                            (
                                filename,
                                state.channel,
                                state.locale,
                                state.secondary_locale,
                                "",
                                None,
                                None,
                                1,
                                state.limit,
                            ),
                        ),
                        lambda: excel.get_records(
                            filename,
                            channel=state.channel,
                            locale=state.locale,
                            secondary_locale=state.secondary_locale,
                            scope="text",
                            page=1,
                            limit=state.limit,
                        ),
                    )
                except KeyError as exc:
                    other_match = await _find_other_channel_excel_match(
                        runtime,
                        filename,
                        current_channel=state.channel,
                        locale=state.locale,
                        secondary_locale=state.secondary_locale,
                        for_diff=False,
                    )
                    raise PageNotFoundError(
                        _key_error_detail(exc),
                        reason="excel_file",
                        resource_id=filename,
                        channel=state.channel,
                        other_channel_match=other_match,
                    ) from exc
        else:
            try:
                raw_meta = await runtime.cache.run_cached(
                    _cache_key(
                        runtime,
                        "excel_file_meta",
                        (filename, state.channel, state.locale),
                    ),
                    lambda: excel.get_file(
                        filename,
                        channel=state.channel,
                        locale=state.locale,
                        start_line=1,
                        limit=0,
                    ),
                )
            except KeyError as exc:
                other_match = await _find_other_channel_excel_match(
                    runtime,
                    filename,
                    current_channel=state.channel,
                    locale=state.locale,
                    secondary_locale=state.secondary_locale,
                    for_diff=False,
                )
                raise PageNotFoundError(
                    _key_error_detail(exc),
                    reason="excel_file",
                    resource_id=filename,
                    channel=state.channel,
                    other_channel_match=other_match,
                ) from exc
            file_meta = ExcelFileMeta.from_file_response(
                raw_meta,
                secondary_locale=state.secondary_locale,
            )

        resolved_name = (
            records_data.filename
            if records_data is not None
            else file_meta.filename
            if file_meta is not None
            else filename
        )
        set_page_meta(
            request,
            title=f"{resolved_name} — Excel — {DEFAULT_SITE_TITLE}",
            description=DEFAULT_SITE_DESCRIPTION,
        )
        return inertia_page_content(
            request,
            runtime,
            ExcelFilePageProps(
                bundle=info,
                supported_locales=list(LOCALES),
                versions=runtime.versions,
                filename=resolved_name,
                state=state,
                records_data=records_data,
                file_meta=file_meta,
                error=error,
            ),
        )

    @get("/excel/{filename:str}/diff", name="excel_diff", component="ExcelDiff")
    async def excel_diff(
        self,
        request: Request[object, object, State],
        runtime: NamedDependency[WebRuntime],
        filename: FromPath[str],
    ) -> dict[str, object]:
        info = runtime.bundle_info
        state, error = decode_excel_diff(
            request.query_params.multi_items(),
            has_beta=info.has_beta,
        )
        if not _is_strict_excel_filename(filename):
            raise PageNotFoundError(
                f"Excel file not found: {filename}",
                reason="excel_diff",
                resource_id=filename.strip() or None,
                channel=state.channel,
            )
        excel = runtime.searcher.excel

        try:
            raw_meta = await runtime.cache.run_cached(
                _cache_key(
                    runtime,
                    "excel_file_meta",
                    (filename, state.channel, state.locale),
                ),
                lambda: excel.get_file(
                    filename,
                    channel=state.channel,
                    locale=state.locale,
                    start_line=1,
                    limit=0,
                ),
            )
        except KeyError as exc:
            other_match = await _find_other_channel_excel_match(
                runtime,
                filename,
                current_channel=state.channel,
                locale=state.locale,
                secondary_locale=state.secondary_locale,
                for_diff=True,
            )
            raise PageNotFoundError(
                _key_error_detail(exc),
                reason="excel_diff",
                resource_id=filename,
                channel=state.channel,
                other_channel_match=other_match,
            ) from exc

        file_meta = ExcelFileMeta.from_file_response(
            raw_meta,
            secondary_locale=state.secondary_locale,
        )

        diff: ExcelDiffResponse | None = None
        counterpart_diff: ExcelDiffCounts | None = None
        offset = (state.page - 1) * state.limit
        if file_meta.diff is not None:
            if error is None:
                try:
                    diff = await runtime.cache.run_cached(
                        _cache_key(
                            runtime,
                            "excel_diff",
                            (
                                filename,
                                state.channel,
                                state.locale,
                                state.secondary_locale,
                                state.kind,
                                state.field,
                                state.q,
                                state.limit,
                                offset,
                            ),
                        ),
                        lambda: excel.get_diff(
                            filename,
                            channel=state.channel,
                            locale=state.locale,
                            secondary_locale=state.secondary_locale,
                            change_kind=state.kind,
                            field=state.field,
                            query=state.q or None,
                            limit=state.limit,
                            offset=offset,
                        ),
                    )
                except ValueError as exc:
                    error = str(exc)

            if diff is None:
                diff = await runtime.cache.run_cached(
                    _cache_key(
                        runtime,
                        "excel_diff",
                        (
                            filename,
                            state.channel,
                            state.locale,
                            state.secondary_locale,
                            None,
                            None,
                            "",
                            state.limit,
                            0,
                        ),
                    ),
                    lambda: excel.get_diff(
                        filename,
                        channel=state.channel,
                        locale=state.locale,
                        secondary_locale=state.secondary_locale,
                        limit=state.limit,
                        offset=0,
                    ),
                )
        else:
            other_locale: Locale = "EN" if state.locale == "CHS" else "CHS"
            other_meta = await runtime.cache.run_cached(
                _cache_key(
                    runtime,
                    "excel_file_meta",
                    (filename, state.channel, other_locale),
                ),
                lambda: excel.get_file(
                    filename,
                    channel=state.channel,
                    locale=other_locale,
                    start_line=1,
                    limit=0,
                ),
            )
            counterpart_diff = other_meta.diff

        resolved_name = file_meta.filename
        set_page_meta(
            request,
            title=f"{resolved_name} Diff — Excel — {DEFAULT_SITE_TITLE}",
            description=DEFAULT_SITE_DESCRIPTION,
        )
        return inertia_page_content(
            request,
            runtime,
            ExcelDiffPageProps(
                bundle=info,
                supported_locales=list(LOCALES),
                versions=runtime.versions,
                filename=resolved_name,
                state=state,
                diff=diff,
                file_meta=file_meta,
                counterpart_diff=counterpart_diff,
                error=error,
            ),
        )

    @get("/changelog", name="changelog", component="Changelog")
    async def changelog_index(
        self,
        request: Request[object, object, State],
        runtime: NamedDependency[WebRuntime],
    ) -> dict[str, object]:
        return await self._render_changelog(request, runtime, "text")

    @get("/changelog/text", name="changelog_text", component="Changelog")
    async def changelog_text(
        self,
        request: Request[object, object, State],
        runtime: NamedDependency[WebRuntime],
    ) -> dict[str, object]:
        return await self._render_changelog(request, runtime, "text")

    @get("/changelog/excel", name="changelog_excel", component="Changelog")
    async def changelog_excel(
        self,
        request: Request[object, object, State],
        runtime: NamedDependency[WebRuntime],
    ) -> dict[str, object]:
        return await self._render_changelog(request, runtime, "excel")

    @get("/changelog/dialogue", name="changelog_dialogue", component="Changelog")
    async def changelog_dialogue(
        self,
        request: Request[object, object, State],
        runtime: NamedDependency[WebRuntime],
    ) -> dict[str, object]:
        return await self._render_changelog(request, runtime, "dialogue")

    async def _render_changelog(
        self,
        request: Request[object, object, State],
        runtime: NamedDependency[WebRuntime],
        active_tab: ChangelogTab,
    ) -> dict[str, object]:
        info = runtime.bundle_info
        if active_tab == "text":
            state, response, error, active_label = await _execute_text_search(
                runtime,
                request,
                changelog_mode=True,
            )
            set_page_meta(
                request,
                title=_search_page_title(state, changelog_mode=True),
                description=DEFAULT_SITE_DESCRIPTION,
            )
            return inertia_page_content(
                request,
                runtime,
                ChangelogPageProps(
                    bundle=info,
                    supported_locales=list(LOCALES),
                    versions=runtime.versions,
                    active_tab="text",
                    patch_summary=runtime.patch_summary(state.channel),
                    state=state,
                    response=response,
                    error=error,
                    active_container_label=active_label,
                    max_exact_terms=MAX_EXACT_TERMS,
                    max_query_chars=MAX_SEARCH_QUERY_CHARS,
                    max_search_offset=runtime.searcher.limits.max_search_offset,
                    max_doc_keys_offset=runtime.searcher.limits.max_doc_keys_offset,
                ),
            )

        if active_tab == "dialogue":
            dialogue_state = decode_dialogue_changelog(
                request.query_params.multi_items(),
                has_beta=info.has_beta_dialogue,
                has_rel=info.has_rel_dialogue,
            )
            dialogue = runtime.searcher.dialogue
            dialogue_changelog: DialogueChangelogResponse | None = None
            dialogue_speakers: list[ChangelogSpeakerBreakdown] = []
            dialogue_redacted_voice_cues: list[ChangelogRedactedVoiceCue] = []
            dialogue_has_redacted_voice_cues = False
            dialogue_quest_tags: list[QuestTagSummary] = []
            if info.has_dialogue(dialogue_state.channel):
                dialogue_changelog = await runtime.cache.run_cached(
                    _cache_key(
                        runtime,
                        "dialogue_changelog",
                        (
                            dialogue_state.channel,
                            dialogue_state.locale,
                            dialogue_state.kind,
                            dialogue_state.quest_family,
                            dialogue_state.quest_tag,
                        ),
                    ),
                    lambda: dialogue.changelog(
                        channel=dialogue_state.channel,
                        locale=dialogue_state.locale,
                        kind=dialogue_state.kind,
                        quest_family=dialogue_state.quest_family,
                        quest_tag=dialogue_state.quest_tag,
                    ),
                )
                dialogue_speakers = await runtime.cache.run_cached(
                    _cache_key(
                        runtime,
                        "dialogue_changelog_speakers",
                        (
                            dialogue_state.channel,
                            dialogue_state.locale,
                            dialogue_state.kind,
                            dialogue_state.quest_family,
                            dialogue_state.quest_tag,
                        ),
                    ),
                    lambda: dialogue.changelog_added_speakers(
                        channel=dialogue_state.channel,
                        locale=dialogue_state.locale,
                        kind=dialogue_state.kind,
                        quest_family=dialogue_state.quest_family,
                        quest_tag=dialogue_state.quest_tag,
                    ),
                )
                dialogue_has_redacted_voice_cues = await runtime.cache.run_cached(
                    _cache_key(
                        runtime,
                        "dialogue_changelog_has_redacted_voice",
                        (dialogue_state.channel,),
                    ),
                    lambda: dialogue.has_changelog_redacted_voice_cues(
                        channel=dialogue_state.channel,
                    ),
                )
                if dialogue_has_redacted_voice_cues:
                    dialogue_redacted_voice_cues = await runtime.cache.run_cached(
                        _cache_key(
                            runtime,
                            "dialogue_changelog_redacted_voice_cues",
                            (
                                dialogue_state.channel,
                                dialogue_state.kind,
                                dialogue_state.quest_family,
                                dialogue_state.quest_tag,
                            ),
                        ),
                        lambda: dialogue.changelog_redacted_voice_cues(
                            channel=dialogue_state.channel,
                            kind=dialogue_state.kind,
                            quest_family=dialogue_state.quest_family,
                            quest_tag=dialogue_state.quest_tag,
                        ),
                    )
                elif dialogue_state.view == "redacted_voice":
                    dialogue_state = msgspec.structs.replace(dialogue_state, view="collections")
                dialogue_quest_tags = await runtime.cache.run_cached(
                    _cache_key(
                        runtime,
                        "dialogue_changelog_quest_tags",
                        (
                            dialogue_state.channel,
                            dialogue_state.locale,
                            dialogue_state.quest_family,
                        ),
                    ),
                    lambda: dialogue.changelog_quest_tags(
                        channel=dialogue_state.channel,
                        locale=dialogue_state.locale,
                        quest_family=dialogue_state.quest_family,
                    ),
                )
            set_page_meta(
                request,
                title=f"Dialogue Changelog — {DEFAULT_SITE_TITLE}",
                description=DEFAULT_SITE_DESCRIPTION,
            )
            return inertia_page_content(
                request,
                runtime,
                ChangelogPageProps(
                    bundle=info,
                    supported_locales=list(LOCALES),
                    versions=runtime.versions,
                    active_tab="dialogue",
                    patch_summary=runtime.patch_summary(dialogue_state.channel),
                    state=TextSearchQueryState.default(
                        channel=dialogue_state.channel, changelog="all"
                    ),
                    response=None,
                    error=None,
                    active_container_label=None,
                    max_exact_terms=MAX_EXACT_TERMS,
                    max_query_chars=MAX_SEARCH_QUERY_CHARS,
                    max_search_offset=runtime.searcher.limits.max_search_offset,
                    max_doc_keys_offset=runtime.searcher.limits.max_doc_keys_offset,
                    dialogue_state=dialogue_state,
                    dialogue_changelog=dialogue_changelog,
                    dialogue_added_speakers=dialogue_speakers,
                    dialogue_redacted_voice_cues=dialogue_redacted_voice_cues,
                    dialogue_has_redacted_voice_cues=dialogue_has_redacted_voice_cues,
                    dialogue_quest_tags=dialogue_quest_tags,
                ),
            )

        excel_state = decode_excel_changelog(
            request.query_params.multi_items(),
            has_beta=info.has_beta,
        )
        excel_changelog = await runtime.cache.run_cached(
            _cache_key(runtime, "excel_changelog", (excel_state.channel, excel_state.locale)),
            lambda: runtime.searcher.excel.changelog(
                channel=excel_state.channel,
                locale=excel_state.locale,
            ),
        )
        set_page_meta(
            request,
            title=f"Excel Changelog — {DEFAULT_SITE_TITLE}",
            description=DEFAULT_SITE_DESCRIPTION,
        )
        return inertia_page_content(
            request,
            runtime,
            ChangelogPageProps(
                bundle=info,
                supported_locales=list(LOCALES),
                versions=runtime.versions,
                active_tab="excel",
                patch_summary=runtime.patch_summary(excel_state.channel),
                state=TextSearchQueryState.default(channel=excel_state.channel, changelog="all"),
                response=None,
                error=None,
                active_container_label=None,
                max_exact_terms=MAX_EXACT_TERMS,
                max_query_chars=MAX_SEARCH_QUERY_CHARS,
                max_search_offset=runtime.searcher.limits.max_search_offset,
                max_doc_keys_offset=runtime.searcher.limits.max_doc_keys_offset,
                excel_state=excel_state,
                excel_changelog=excel_changelog,
            ),
        )


class InternalHelperController(Controller):
    path = "/_internal"
    include_in_schema = False

    @get("/autocomplete/speakers", name="internal_autocomplete_speakers")
    async def autocomplete_speakers(
        self,
        request: Request[object, object, State],
        runtime: NamedDependency[WebRuntime],
        q: FromQuery[str] = "",
        limit: FromQuery[int] = 10,
        v: FromQuery[str | None] = None,
    ) -> Response[SpeakerAutocompleteResponse]:
        info = runtime.bundle_info
        errors: list[str] = []
        resolved_channel = parse_channel(
            request.query_params.getall("channel", []),
            has_beta=info.has_beta_dialogue,
            has_rel=info.has_rel_dialogue,
            errors=errors,
        )
        resolved_locale: Locale = parse_locale(request.query_params.get("locale"), errors)
        if errors:
            raise ValidationException(errors[0])
        cleaned_q = _validate_autocomplete_params(
            q, limit, runtime.searcher.limits.max_autocomplete_limit
        )
        if not cleaned_q:
            return Response(
                content=SpeakerAutocompleteResponse(items=[]),
                headers=_helper_headers(runtime, v),
            )
        key = _cache_key(
            runtime, "ac_speakers", (resolved_channel, resolved_locale, cleaned_q, limit)
        )
        items = await _run_helper_cached(
            runtime,
            key,
            lambda: runtime.searcher.dialogue.autocomplete_speakers(
                cleaned_q, channel=resolved_channel, locale=resolved_locale, limit=limit
            ),
        )
        return Response(
            content=SpeakerAutocompleteResponse(items=items),
            headers=_helper_headers(runtime, v),
        )

    @get("/autocomplete/collections", name="internal_autocomplete_collections")
    async def autocomplete_collections(
        self,
        request: Request[object, object, State],
        runtime: NamedDependency[WebRuntime],
        q: FromQuery[str] = "",
        limit: FromQuery[int] = 10,
        include_series: FromQuery[str | None] = None,
        v: FromQuery[str | None] = None,
    ) -> Response[CollectionAutocompleteResponse]:
        info = runtime.bundle_info
        errors: list[str] = []
        resolved_channel = parse_channel(
            request.query_params.getall("channel", []),
            has_beta=info.has_beta_dialogue,
            has_rel=info.has_rel_dialogue,
            errors=errors,
        )
        resolved_locale: Locale = parse_locale(request.query_params.get("locale"), errors)
        raw_include_series = (include_series or "").strip().lower()
        if raw_include_series in {"", "1", "true"}:
            resolved_include_series = True
        elif raw_include_series in {"0", "false"}:
            resolved_include_series = False
        else:
            errors.append("Invalid include_series parameter.")
            resolved_include_series = True
        if errors:
            raise ValidationException(errors[0])
        cleaned_q = _validate_autocomplete_params(
            q, limit, runtime.searcher.limits.max_autocomplete_limit
        )
        if not cleaned_q:
            return Response(
                content=CollectionAutocompleteResponse(items=[]),
                headers=_helper_headers(runtime, v),
            )
        key = _cache_key(
            runtime,
            "ac_collections",
            (resolved_channel, resolved_locale, cleaned_q, limit, resolved_include_series),
        )
        items = await _run_helper_cached(
            runtime,
            key,
            lambda: runtime.searcher.dialogue.autocomplete_collections(
                cleaned_q,
                channel=resolved_channel,
                locale=resolved_locale,
                limit=limit,
                include_series=resolved_include_series,
            ),
        )
        return Response(
            content=CollectionAutocompleteResponse(items=items),
            headers=_helper_headers(runtime, v),
        )

    @get("/autocomplete/excel-files", name="internal_autocomplete_excel_files")
    async def autocomplete_excel_files(
        self,
        request: Request[object, object, State],
        runtime: NamedDependency[WebRuntime],
        q: FromQuery[str] = "",
        limit: FromQuery[int] = 10,
        v: FromQuery[str | None] = None,
    ) -> Response[ExcelFileAutocompleteResponse]:
        errors: list[str] = []
        resolved_channel = parse_channel(
            request.query_params.getall("channel", []),
            has_beta=runtime.bundle_info.has_beta,
            errors=errors,
        )
        if errors:
            raise ValidationException(errors[0])
        cleaned_q = _validate_autocomplete_params(
            q, limit, runtime.searcher.limits.max_autocomplete_limit
        )
        if not cleaned_q:
            return Response(
                content=ExcelFileAutocompleteResponse(items=[]),
                headers=_helper_headers(runtime, v),
            )
        key = _cache_key(runtime, "ac_excel", (resolved_channel, cleaned_q, limit))
        items = await _run_helper_cached(
            runtime,
            key,
            lambda: runtime.searcher.excel.autocomplete_files(
                cleaned_q, channel=resolved_channel, limit=limit
            ),
        )
        return Response(
            content=ExcelFileAutocompleteResponse(items=items),
            headers=_helper_headers(runtime, v),
        )

    @get("/text/doc-keys", name="internal_text_doc_keys")
    async def doc_keys(
        self,
        request: Request[object, object, State],
        runtime: NamedDependency[WebRuntime],
        v: FromQuery[str | None] = None,
    ) -> Response[DocKeysResponse]:
        try:
            doc_req = decode_doc_keys_request(
                request.query_params.multi_items(),
                has_beta=runtime.bundle_info.has_beta,
                limits=runtime.searcher.limits,
                has_rel_dialogue=runtime.bundle_info.has_rel_dialogue,
                has_beta_dialogue=runtime.bundle_info.has_beta_dialogue,
            )
        except ValueError as exc:
            raise ValidationException(str(exc)) from exc
        key = _cache_key(runtime, "doc_keys", doc_req)
        payload = await _run_helper_cached(
            runtime,
            key,
            lambda: runtime.searcher.text.doc_keys(doc_req),
        )
        return Response(content=payload, headers=_helper_headers(runtime, v))

    @get("/text/key-history", name="internal_text_key_history")
    async def key_history(
        self,
        request: Request[object, object, State],
        runtime: NamedDependency[WebRuntime],
        text_key: FromQuery[str],
        text_source: FromQuery[str],
        v: FromQuery[str | None] = None,
    ) -> Response[KeyHistoryResponse]:
        errors: list[str] = []
        resolved_locale = parse_locale(request.query_params.get("locale"), errors)
        resolved_channel = parse_channel(
            request.query_params.getall("channel", []),
            has_beta=runtime.bundle_info.has_beta,
            errors=errors,
        )
        resolved_secondary = parse_secondary_locale(
            request.query_params.get("secondary"),
            resolved_locale,
            errors,
        )
        resolved_source = _TEXT_SOURCE_BY_LOWER.get(text_source.strip().lower())
        if resolved_source is None:
            errors.append(f"Invalid text_source: {text_source!r}")
        cleaned_key = text_key.strip()
        if not cleaned_key:
            errors.append("text_key must not be empty")
        elif len(cleaned_key) > MAX_SEARCH_QUERY_CHARS:
            errors.append(f"text_key cannot exceed {MAX_SEARCH_QUERY_CHARS} characters")
        if errors:
            raise ValidationException(errors[0])
        assert resolved_source is not None
        key = _cache_key(
            runtime,
            "key_history",
            (
                resolved_locale,
                resolved_secondary,
                resolved_source,
                cleaned_key,
                resolved_channel,
            ),
        )
        payload = await _run_helper_cached(
            runtime,
            key,
            lambda: runtime.searcher.text.history(
                locale=resolved_locale,
                text_source=resolved_source,
                text_key=cleaned_key,
                channel=resolved_channel,
                secondary_locale=resolved_secondary,
            ),
        )
        return Response(content=payload, headers=_helper_headers(runtime, v))

    @get("/dialogue/collection-speakers", name="internal_dialogue_collection_speakers")
    async def dialogue_collection_speakers(
        self,
        request: Request[object, object, State],
        runtime: NamedDependency[WebRuntime],
        collection: FromQuery[str],
        v: FromQuery[str | None] = None,
    ) -> Response[CollectionSpeakersResponse]:
        info = runtime.bundle_info
        errors: list[str] = []
        resolved_channel = parse_channel(
            request.query_params.getall("channel", []),
            has_beta=info.has_beta_dialogue,
            has_rel=info.has_rel_dialogue,
            errors=errors,
        )
        resolved_locale = parse_locale(request.query_params.get("locale"), errors)
        if not collection.strip():
            errors.append("collection must not be empty")
        elif len(collection) > MAX_SEARCH_QUERY_CHARS:
            errors.append(f"collection cannot exceed {MAX_SEARCH_QUERY_CHARS} characters")
        if errors:
            raise ValidationException(errors[0])
        if collection != collection.strip():
            raise NotFoundException(f"Dialogue collection not found: {collection}")
        key = _cache_key(
            runtime,
            "dialogue_collection_speakers",
            (collection, resolved_channel, resolved_locale),
        )
        try:
            items = await runtime.cache.run_cached(
                key,
                lambda: runtime.searcher.dialogue.get_collection_speakers(
                    collection,
                    channel=resolved_channel,
                    locale=resolved_locale,
                ),
            )
        except KeyError as exc:
            raise NotFoundException(_key_error_detail(exc)) from exc
        except ValueError as exc:
            raise ValidationException(str(exc)) from exc
        return Response(
            content=CollectionSpeakersResponse(
                collection_id=collection,
                channel=resolved_channel,
                locale=resolved_locale,
                items=items,
            ),
            headers=_helper_headers(runtime, v),
        )

    @get(
        "/dialogue/changelog-speaker-collections",
        name="internal_dialogue_changelog_speaker_collections",
    )
    async def dialogue_changelog_speaker_collections(
        self,
        request: Request[object, object, State],
        runtime: NamedDependency[WebRuntime],
        speaker: FromQuery[str],
        kind: FromQuery[str | None] = None,
        family: FromQuery[str | None] = None,
        tag: FromQuery[str | None] = None,
        v: FromQuery[str | None] = None,
    ) -> Response[ChangelogSpeakerCollectionsResponse]:
        info = runtime.bundle_info
        errors: list[str] = []
        resolved_channel = parse_channel(
            request.query_params.getall("channel", []),
            has_beta=info.has_beta_dialogue,
            has_rel=info.has_rel_dialogue,
            errors=errors,
        )
        resolved_locale = parse_locale(request.query_params.get("locale"), errors)
        resolved_kind = parse_collection_kind(kind, errors)
        resolved_family = parse_quest_family(family, errors)
        resolved_tag: str | None = None
        if tag is not None and tag.strip():
            cleaned_tag = tag.strip()
            if len(cleaned_tag) > MAX_SEARCH_QUERY_CHARS:
                errors.append(f"tag cannot exceed {MAX_SEARCH_QUERY_CHARS} characters")
            else:
                resolved_tag = cleaned_tag
        if resolved_kind is not None and resolved_kind != "quest":
            resolved_family = None
            resolved_tag = None
        cleaned_speaker = speaker.strip()
        if not cleaned_speaker:
            errors.append("speaker must not be empty")
        elif len(cleaned_speaker) > MAX_SEARCH_QUERY_CHARS:
            errors.append(f"speaker cannot exceed {MAX_SEARCH_QUERY_CHARS} characters")
        if errors:
            raise ValidationException(errors[0])
        key = _cache_key(
            runtime,
            "dialogue_cl_speaker_colls",
            (
                cleaned_speaker,
                resolved_channel,
                resolved_locale,
                resolved_kind,
                resolved_family,
                resolved_tag,
            ),
        )
        items = await _run_helper_cached(
            runtime,
            key,
            lambda: runtime.searcher.dialogue.changelog_speaker_collections(
                cleaned_speaker,
                channel=resolved_channel,
                locale=resolved_locale,
                kind=resolved_kind,
                quest_family=resolved_family,
                quest_tag=resolved_tag,
            ),
        )
        return Response(
            content=ChangelogSpeakerCollectionsResponse(
                speaker=cleaned_speaker,
                channel=resolved_channel,
                locale=resolved_locale,
                items=items,
            ),
            headers=_helper_headers(runtime, v),
        )

    @get(
        "/dialogue/changelog-redacted-voice-collections",
        name="internal_dialogue_changelog_redacted_voice_collections",
    )
    async def dialogue_changelog_redacted_voice_collections(
        self,
        request: Request[object, object, State],
        runtime: NamedDependency[WebRuntime],
        voice_dir: FromQuery[str] = "",
        voice_token: FromQuery[str] = "",
        kind: FromQuery[str | None] = None,
        family: FromQuery[str | None] = None,
        tag: FromQuery[str | None] = None,
        v: FromQuery[str | None] = None,
    ) -> Response[ChangelogRedactedVoiceCollectionsResponse]:
        info = runtime.bundle_info
        errors: list[str] = []
        resolved_channel = parse_channel(
            request.query_params.getall("channel", []),
            has_beta=info.has_beta_dialogue,
            has_rel=info.has_rel_dialogue,
            errors=errors,
        )
        resolved_locale = parse_locale(request.query_params.get("locale"), errors)
        resolved_kind = parse_collection_kind(kind, errors)
        resolved_family = parse_quest_family(family, errors)
        resolved_tag: str | None = None
        if tag is not None and tag.strip():
            cleaned_tag = tag.strip()
            if len(cleaned_tag) > MAX_SEARCH_QUERY_CHARS:
                errors.append(f"tag cannot exceed {MAX_SEARCH_QUERY_CHARS} characters")
            else:
                resolved_tag = cleaned_tag
        if resolved_kind is not None and resolved_kind != "quest":
            resolved_family = None
            resolved_tag = None
        cleaned_dir = voice_dir.strip()
        cleaned_token = voice_token.strip()
        if not cleaned_dir and not cleaned_token:
            errors.append("voice_dir or voice_token must not be empty")
        elif (
            len(cleaned_dir) > MAX_SEARCH_QUERY_CHARS or len(cleaned_token) > MAX_SEARCH_QUERY_CHARS
        ):
            errors.append(f"voice cue cannot exceed {MAX_SEARCH_QUERY_CHARS} characters")
        if errors:
            raise ValidationException(errors[0])
        key = _cache_key(
            runtime,
            "dialogue_cl_redacted_voice_colls",
            (
                cleaned_dir,
                cleaned_token,
                resolved_channel,
                resolved_locale,
                resolved_kind,
                resolved_family,
                resolved_tag,
            ),
        )
        items = await _run_helper_cached(
            runtime,
            key,
            lambda: runtime.searcher.dialogue.changelog_redacted_voice_collections(
                cleaned_dir,
                cleaned_token,
                channel=resolved_channel,
                locale=resolved_locale,
                kind=resolved_kind,
                quest_family=resolved_family,
                quest_tag=resolved_tag,
            ),
        )
        return Response(
            content=ChangelogRedactedVoiceCollectionsResponse(
                voice_dir=cleaned_dir,
                voice_token=cleaned_token,
                channel=resolved_channel,
                locale=resolved_locale,
                items=items,
            ),
            headers=_helper_headers(runtime, v),
        )

    @get("/excel/content", name="internal_excel_content")
    async def excel_content(
        self,
        request: Request[object, object, State],
        runtime: NamedDependency[WebRuntime],
        file: FromQuery[str],
        v: FromQuery[str | None] = None,
    ) -> Response[bytes]:
        errors: list[str] = []
        resolved_channel = parse_channel(
            request.query_params.getall("channel", []),
            has_beta=runtime.bundle_info.has_beta,
            errors=errors,
        )
        if not file.strip():
            errors.append("file must not be empty")
        elif len(file) > MAX_SEARCH_QUERY_CHARS:
            errors.append(f"file cannot exceed {MAX_SEARCH_QUERY_CHARS} characters")
        if errors:
            raise ValidationException(errors[0])
        if not _is_strict_excel_filename(file):
            raise NotFoundException(f"Excel file not found: {file}")
        want_gzip = _accepts_gzip(request)
        key = _cache_key(runtime, "excel_raw_content", (file, resolved_channel, want_gzip))

        def _load() -> tuple[bytes, bool]:
            _, raw_bytes = runtime.searcher.excel.get_raw_content(
                file,
                channel=resolved_channel,
            )
            return _maybe_gzip(raw_bytes, want_gzip=want_gzip)

        try:
            payload, is_gzipped = await runtime.cache.run_uncached(key, _load)
        except KeyError as exc:
            raise NotFoundException(_key_error_detail(exc)) from exc
        except ValueError as exc:
            raise ValidationException(str(exc)) from exc
        headers = _helper_headers(runtime, v)
        if is_gzipped:
            headers["Content-Encoding"] = "gzip"
        return Response(
            content=payload,
            media_type=MediaType.TEXT,
            headers=headers,
        )

    @get("/excel/annotations", name="internal_excel_annotations")
    async def excel_annotations(
        self,
        request: Request[object, object, State],
        runtime: NamedDependency[WebRuntime],
        file: FromQuery[str],
        v: FromQuery[str | None] = None,
    ) -> Response[bytes]:
        errors: list[str] = []
        resolved_channel = parse_channel(
            request.query_params.getall("channel", []),
            has_beta=runtime.bundle_info.has_beta,
            errors=errors,
        )
        resolved_locale = parse_locale(request.query_params.get("locale"), errors)
        if not file.strip():
            errors.append("file must not be empty")
        elif len(file) > MAX_SEARCH_QUERY_CHARS:
            errors.append(f"file cannot exceed {MAX_SEARCH_QUERY_CHARS} characters")
        if errors:
            raise ValidationException(errors[0])
        if not _is_strict_excel_filename(file):
            raise NotFoundException(f"Excel file not found: {file}")
        want_gzip = _accepts_gzip(request)
        key = _cache_key(
            runtime,
            "excel_annotations",
            (file, resolved_channel, resolved_locale, want_gzip),
        )

        def _load() -> tuple[bytes, bool]:
            norm_name, lines, keys, texts = runtime.searcher.excel.get_file_annotations(
                file,
                channel=resolved_channel,
                locale=resolved_locale,
            )
            encoded = _EXCEL_ANNOTATIONS_ENCODER.encode(
                ExcelFileAnnotationsResponse(
                    filename=norm_name,
                    channel=resolved_channel,
                    locale=resolved_locale,
                    lines=lines,
                    keys=keys,
                    texts=texts,
                )
            )
            return _maybe_gzip(encoded, want_gzip=want_gzip)

        try:
            payload, is_gzipped = await runtime.cache.run_uncached(key, _load)
        except KeyError as exc:
            raise NotFoundException(_key_error_detail(exc)) from exc
        except ValueError as exc:
            raise ValidationException(str(exc)) from exc
        headers = _helper_headers(runtime, v)
        if is_gzipped:
            headers["Content-Encoding"] = "gzip"
        return Response(
            content=payload,
            media_type=MediaType.JSON,
            headers=headers,
        )
