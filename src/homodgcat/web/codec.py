from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence

import msgspec

from homodgcat.core.tokenize import MAX_EXACT_DEPTH, MAX_EXACT_TERMS, MAX_SEARCH_QUERY_CHARS
from homodgcat.core.types import (
    ChangelogFilter,
    Channel,
    CollectionKind,
    DialogueChangeFilter,
    ExcelChangeKind,
    FirstSeenKind,
    Locale,
    QuestFamily,
    RefKind,
    SearchSort,
    TextSource,
)
from homodgcat.core.version import encode_version
from homodgcat.query.models import (
    DocKeysRequest,
    ExactExpr,
    ExactOr,
    ExactQuery,
    ExactTerm,
    FuzzyQuery,
    QueryLimits,
    QueryOperator,
    SearchRequest,
    TextQuery,
)
from homodgcat.web.models import (
    DialogueChangelogQueryState,
    DialogueChangelogSubView,
    DialogueCollectionQueryState,
    DialogueCollectionView,
    DialogueIndexQueryState,
    DialogueModeSub,
    DialogueQuestsView,
    DialogueTab,
    ExcelChangelogQueryState,
    ExcelDiffQueryState,
    ExcelFileQueryState,
    ExcelIndexQueryState,
    ExcelViewMode,
    PageNotFoundError,
    SearchInputMode,
    TextSearchQueryState,
)

DEFAULT_PAGE_SIZE = 50
DEFAULT_DIALOGUE_PAGE_SIZE = 50
DEFAULT_EXCEL_RECORDS_PAGE_SIZE = 25
MAX_EXCEL_RECORDS_PAGE_SIZE = 50
DEFAULT_EXCEL_DIFF_PAGE_SIZE = 50
MAX_EXCEL_DIFF_PAGE_SIZE = 100
DEFAULT_POOL_RADIUS = 25
DEFAULT_KEY_LIMIT = 5
MAX_EXACT_JSON_CHARS = 16_384
_MAX_EXACT_AST_NODES = MAX_EXACT_TERMS * 4
_MAX_SQLITE_INT = (1 << 63) - 1
_MAX_REQUESTED_CHANNEL_CHARS = 64

_TRUE_TOKENS: frozenset[str] = frozenset({"1", "true", "yes", "on"})
_FALSE_TOKENS: frozenset[str] = frozenset({"0", "false", "no", "off", ""})
_DIALOGUE_CHANGE_FILTER_LOOKUP: dict[str, DialogueChangeFilter] = {
    "all": "all",
    "changed": "changed",
    "new": "new",
}
_TEXT_SOURCE_LOOKUP: dict[str, TextSource] = {
    "textmap": "TextMap",
    "readable": "Readable",
    "subtitle": "Subtitle",
}
_REF_KIND_LOOKUP: dict[str, RefKind] = {
    "dialogue": "dialogue",
    "excel": "excel",
    "none": "none",
}
_SORT_LOOKUP: dict[str, SearchSort] = {
    "relevance": "relevance",
    "newest": "newest",
    "oldest": "oldest",
    "alpha_asc": "alpha_asc",
    "alpha_desc": "alpha_desc",
    "length_asc": "length_asc",
    "length_desc": "length_desc",
}
_CHANGELOG_LOOKUP: dict[str, ChangelogFilter] = {
    "all": "all",
    "added": "added",
    "modified": "modified",
}
_COLLECTION_KIND_LOOKUP: dict[str, CollectionKind] = {
    "quest": "quest",
    "anecdote": "anecdote",
    "activity_talk": "activity_talk",
    "homeworld": "homeworld",
    "gcg": "gcg",
    "role_combat": "role_combat",
    "npc": "npc",
    "talk_type": "talk_type",
    "global_dialog": "global_dialog",
    "reminder": "reminder",
}
_QUEST_FAMILY_LOOKUP: dict[str, QuestFamily] = {
    "AQ": "AQ",
    "LQ": "LQ",
    "EQ": "EQ",
    "WQ": "WQ",
    "IQ": "IQ",
}
_DIALOGUE_TAB_LOOKUP: dict[str, DialogueTab] = {
    "chapters": "chapters",
    "quests": "quests",
    "tags": "tags",
    "events": "events",
    "anecdotes": "anecdotes",
    "modes": "modes",
    "npc": "npc",
    "pools": "pools",
}
_DIALOGUE_MODE_SUB_LOOKUP: dict[str, DialogueModeSub] = {
    "homeworld": "homeworld",
    "gcg": "gcg",
    "role_combat": "role_combat",
}
_DIALOGUE_QUESTS_VIEW_LOOKUP: dict[str, DialogueQuestsView] = {
    "quests": "quests",
    "series": "series",
}
_DIALOGUE_CL_VIEW_LOOKUP: dict[str, DialogueChangelogSubView] = {
    "collections": "collections",
    "speakers": "speakers",
    "redacted_voice": "redacted_voice",
}
_DIALOGUE_COLLECTION_VIEW_LOOKUP: dict[str, DialogueCollectionView] = {
    "conversations": "conversations",
    "redacted": "redacted",
}
_EXCEL_VIEW_LOOKUP: dict[str, ExcelViewMode] = {
    "records": "records",
    "json": "json",
}
_EXCEL_CHANGE_KIND_LOOKUP: dict[str, ExcelChangeKind] = {
    "added": "added",
    "modified": "modified",
    "removed": "removed",
}
_EXACT_DECODER = msgspec.json.Decoder(ExactExpr)


type RawQueryInput = Iterable[tuple[str, str]] | Mapping[str, str]


class KeyLookupParams(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    text_key: str
    locale: Locale
    text_source: TextSource | None = None
    channel: Channel = "REL"
    include_history: bool = False
    secondary_locale: Locale | None = None


class DecodedTextSearch(msgspec.Struct, frozen=True, kw_only=True):
    state: TextSearchQueryState
    search_request: SearchRequest | None = None
    key_lookup: KeyLookupParams | None = None
    error: str | None = None


def _collect_params(raw: RawQueryInput) -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = {}
    if isinstance(raw, Mapping):
        for key, value in raw.items():
            grouped.setdefault(str(key), []).append(str(value))
    else:
        for key, value in raw:
            grouped.setdefault(str(key), []).append(str(value))
    return grouped


def _first_param(params: dict[str, list[str]], key: str) -> str | None:
    values = params.get(key)
    return values[0] if values else None


def _split_tokens(params: dict[str, list[str]], key: str) -> list[str]:
    out: list[str] = []
    for raw in params.get(key, ()):
        for part in raw.split(","):
            cleaned = part.strip()
            if cleaned:
                out.append(cleaned)
    return out


def _parse_bool(raw: str | None, name: str, errors: list[str] | None = None) -> bool:
    if raw is None:
        return False
    norm = raw.strip().lower()
    if norm in _TRUE_TOKENS:
        return True
    if norm in _FALSE_TOKENS:
        return False
    if errors is not None:
        errors.append(f"Invalid boolean value for {name}: {raw!r}")
    return False


def _parse_optional_int(
    raw: str | None,
    name: str,
    errors: list[str] | None = None,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int | None:
    if raw is None or not raw.strip():
        return None
    try:
        value = int(raw.strip())
    except ValueError:
        if errors is not None:
            errors.append(f"Invalid integer for {name}: {raw!r}")
        return None
    if minimum is not None and value < minimum:
        if errors is not None:
            errors.append(f"{name} must be >= {minimum}")
        return None
    if maximum is not None and value > maximum:
        if errors is not None:
            errors.append(f"{name} must be <= {maximum}")
        return None
    return value


def parse_channel(
    raw: str | Sequence[str] | None,
    *,
    has_beta: bool,
    has_rel: bool = True,
    errors: list[str] | None = None,
) -> Channel:
    fallback: Channel = "REL" if has_rel else ("BETA" if has_beta else "REL")
    values: Sequence[str] = () if raw is None else (raw,) if isinstance(raw, str) else raw
    resolved: Channel | None = None
    initial_error_count = len(errors) if errors is not None else 0
    for item in values:
        cleaned = item.strip()
        if not cleaned:
            continue
        norm = cleaned.upper()
        if norm == "REL":
            if has_rel:
                if resolved is None:
                    resolved = "REL"
            elif errors is not None:
                errors.append("REL channel is not available in this context")
            continue
        if norm == "BETA":
            if has_beta:
                if resolved is None:
                    resolved = "BETA"
            elif errors is not None:
                errors.append("BETA channel is not available in this bundle")
            continue
        if errors is not None:
            errors.append(f"Invalid channel: {item!r}")
    if resolved is not None:
        return resolved
    if errors is not None and len(errors) == initial_error_count and not has_rel:
        errors.append("REL channel is not available in this context")
    return fallback


def parse_page_channel(
    raw: str | Sequence[str] | None,
    *,
    has_beta: bool,
    has_rel: bool = True,
) -> Channel:
    fallback: Channel = "REL" if has_rel else ("BETA" if has_beta else "REL")
    values: Sequence[str] = () if raw is None else (raw,) if isinstance(raw, str) else raw
    resolved: Channel | None = None
    for item in values:
        cleaned = item.strip()
        if not cleaned:
            continue
        norm = cleaned.upper()
        if norm == "REL":
            if resolved is None:
                resolved = "REL" if has_rel else fallback
            continue
        if norm == "BETA":
            if resolved is None:
                resolved = "BETA" if has_beta else fallback
            continue
        shown = (
            cleaned
            if len(cleaned) <= _MAX_REQUESTED_CHANNEL_CHARS
            else f"{cleaned[:_MAX_REQUESTED_CHANNEL_CHARS]}…"
        )
        raise PageNotFoundError(
            f"Channel not found: {shown}",
            reason="channel",
            requested_channel=shown,
            channel=fallback,
        )
    return fallback if resolved is None else resolved


def parse_optional_locale(raw: str | None) -> Locale | None:
    if raw is None or not raw.strip():
        return None
    norm = raw.strip().upper()
    if norm == "CHS":
        return "CHS"
    if norm == "EN":
        return "EN"
    return None


def parse_locale(raw: str | None, errors: list[str] | None = None) -> Locale:
    if raw is None or not raw.strip():
        return "CHS"
    norm = raw.strip().upper()
    if norm == "CHS":
        return "CHS"
    if norm == "EN":
        return "EN"
    if errors is not None:
        errors.append(f"Invalid locale: {raw!r}")
    return "CHS"


def parse_secondary_locale(
    raw: str | None,
    primary: Locale,
    errors: list[str] | None = None,
) -> Locale | None:
    if raw is None:
        return None
    norm = raw.strip().lower()
    if norm in _FALSE_TOKENS:
        return None
    if norm in _TRUE_TOKENS:
        return "EN" if primary == "CHS" else "CHS"
    upper = norm.upper()
    if upper in {"CHS", "EN"}:
        sec: Locale = "CHS" if upper == "CHS" else "EN"
        if sec == primary:
            if errors is not None:
                errors.append(f"Secondary locale must differ from primary locale ({primary})")
            return None
        return sec
    if errors is not None:
        errors.append(f"Invalid secondary locale: {raw!r}")
    return None


def _validate_exact_expr(expr: ExactExpr, errors: list[str]) -> None:
    leaves = 0
    nodes = 0
    initial_error_count = len(errors)

    def _walk(node: ExactExpr, depth: int) -> None:
        nonlocal leaves, nodes
        if len(errors) > initial_error_count:
            return
        nodes += 1
        if nodes > _MAX_EXACT_AST_NODES:
            errors.append(f"Exact query cannot exceed {_MAX_EXACT_AST_NODES} nodes")
            return
        if depth > MAX_EXACT_DEPTH:
            errors.append(f"Exact query nesting depth cannot exceed {MAX_EXACT_DEPTH}")
            return
        if isinstance(node, ExactTerm):
            if not node.text.strip():
                errors.append("Exact query terms cannot be blank")
                return
            if len(node.text) > MAX_SEARCH_QUERY_CHARS:
                errors.append(f"Exact query term cannot exceed {MAX_SEARCH_QUERY_CHARS} characters")
                return
            leaves += 1
            if leaves > MAX_EXACT_TERMS:
                errors.append(f"Exact query cannot exceed {MAX_EXACT_TERMS} terms")
            return
        if not node.clauses:
            errors.append("Exact query group cannot be empty")
            return
        children: tuple[ExactExpr, ...] = (
            tuple(node.clauses) if isinstance(node, ExactOr) else (*node.clauses, *node.exclude)
        )
        for child in children:
            _walk(child, depth + 1)
            if len(errors) > initial_error_count:
                return

    _walk(expr, 1)


def _decode_exact_expr(raw: str | None, errors: list[str]) -> ExactExpr | None:
    if raw is None or not raw.strip():
        return None
    if len(raw) > MAX_EXACT_JSON_CHARS:
        errors.append(f"Exact query cannot exceed {MAX_EXACT_JSON_CHARS} characters")
        return None
    try:
        expr = _EXACT_DECODER.decode(raw.encode("utf-8"))
    except msgspec.DecodeError, msgspec.ValidationError:
        errors.append("Invalid exact query structure in URL")
        return None
    error_count_before = len(errors)
    _validate_exact_expr(expr, errors)
    if len(errors) > error_count_before:
        return None
    return expr


def _parse_text_sources(
    params: dict[str, list[str]], errors: list[str] | None = None
) -> list[TextSource]:
    out: list[TextSource] = []
    for token in _split_tokens(params, "sources"):
        resolved = _TEXT_SOURCE_LOOKUP.get(token.lower())
        if resolved is None:
            if errors is not None:
                errors.append(f"Invalid text source: {token!r}")
        elif resolved not in out:
            out.append(resolved)
    return out


def _parse_ref_kinds(
    params: dict[str, list[str]], errors: list[str] | None = None
) -> list[RefKind]:
    out: list[RefKind] = []
    for token in _split_tokens(params, "refs"):
        resolved = _REF_KIND_LOOKUP.get(token.lower())
        if resolved is None:
            if errors is not None:
                errors.append(f"Invalid reference kind: {token!r}")
        elif resolved not in out:
            out.append(resolved)
    return out


def _parse_optional_str(raw: str | None) -> str | None:
    if raw is None:
        return None
    cleaned = raw.strip()
    return cleaned or None


def _parse_bounded_str(
    raw: str | None,
    name: str,
    errors: list[str] | None = None,
    *,
    max_length: int = MAX_SEARCH_QUERY_CHARS,
) -> str | None:
    cleaned = _parse_optional_str(raw)
    if cleaned is None:
        return None
    if len(cleaned) > max_length:
        if errors is not None:
            errors.append(f"{name} cannot exceed {max_length} characters")
        return None
    return cleaned


def decode_text_search(
    raw: RawQueryInput,
    *,
    has_beta: bool,
    limits: QueryLimits,
    has_rel_dialogue: bool = True,
    has_beta_dialogue: bool = False,
    changelog_mode: bool = False,
) -> DecodedTextSearch:
    params = _collect_params(raw)
    errors: list[str] = []

    channel = parse_page_channel(params.get("channel"), has_beta=has_beta)
    locale = parse_locale(_first_param(params, "locale"))
    secondary_locale = parse_secondary_locale(_first_param(params, "secondary"), locale)

    raw_mode = (_first_param(params, "mode") or "fuzzy").strip().lower()
    mode: SearchInputMode = "fuzzy"
    if raw_mode == "exact":
        mode = "exact"
    elif raw_mode == "key":
        if changelog_mode:
            errors.append("Key lookup is not available in Changelog view")
        else:
            mode = "key"

    q_raw = _first_param(params, "q") or ""
    raw_op = (_first_param(params, "op") or "and").strip().lower()
    operator: QueryOperator = "or" if raw_op == "or" else "and"

    exact_expr = _decode_exact_expr(_first_param(params, "exact"), errors)
    case_sensitive = _parse_bool(_first_param(params, "cs"), "cs")
    key_raw = (_first_param(params, "key") or "").strip()

    include_history = (
        False if changelog_mode else _parse_bool(_first_param(params, "history"), "history")
    )
    changelog: ChangelogFilter | None = None
    if changelog_mode:
        raw_change = (_first_param(params, "change") or "all").strip().lower()
        changelog = _CHANGELOG_LOOKUP.get(raw_change, "all")

    text_sources = _parse_text_sources(params)
    ref_kinds = _parse_ref_kinds(params)

    raw_fs_kind = (_first_param(params, "fs_kind") or "value").strip().lower()
    first_seen_kind: FirstSeenKind = "pair" if raw_fs_kind == "pair" else "value"

    first_seen_min = _parse_optional_str(_first_param(params, "fs_min"))
    first_seen_max = _parse_optional_str(_first_param(params, "fs_max"))
    min_code: int | None = None
    max_code: int | None = None
    if first_seen_min is not None:
        try:
            min_code = encode_version(first_seen_min)
        except ValueError:
            errors.append(f"Invalid minimum version: {first_seen_min!r}")
    if first_seen_max is not None:
        try:
            max_code = encode_version(first_seen_max)
        except ValueError:
            errors.append(f"Invalid maximum version: {first_seen_max!r}")
    if min_code is not None and max_code is not None and min_code > max_code:
        errors.append("Minimum first-seen version cannot be greater than maximum version")

    speaker_name = _parse_bounded_str(_first_param(params, "speaker"), "speaker", errors)
    talk_role_id = _parse_bounded_str(_first_param(params, "role_id"), "role_id", errors)
    collection_id = _parse_bounded_str(_first_param(params, "collection"), "collection", errors)
    chapter_id = _parse_optional_int(
        _first_param(params, "chapter"), "chapter", errors, minimum=0, maximum=_MAX_SQLITE_INT
    )
    activity_id = _parse_optional_int(
        _first_param(params, "activity"), "activity", errors, minimum=0, maximum=_MAX_SQLITE_INT
    )
    excel_filename = _parse_bounded_str(_first_param(params, "excel"), "excel", errors)

    raw_sort = _parse_optional_str(_first_param(params, "sort"))
    sort: SearchSort | None = _SORT_LOOKUP.get(raw_sort.lower()) if raw_sort is not None else None

    max_limit = limits.max_search_limit if limits.max_search_limit is not None else 100
    parsed_limit = _parse_optional_int(
        _first_param(params, "limit"), "limit", errors, minimum=1, maximum=max_limit
    )
    limit = min(DEFAULT_PAGE_SIZE, max_limit) if parsed_limit is None else parsed_limit

    max_page = (_MAX_SQLITE_INT // limit) + 1 if limit > 0 else 1
    parsed_page = _parse_optional_int(
        _first_param(params, "page"), "page", errors, minimum=1, maximum=max_page
    )
    page = 1 if parsed_page is None else parsed_page
    offset = (page - 1) * limit
    effective_limit = limit
    if limits.max_search_offset is not None:
        max_items = limits.max_search_offset
        if max_items == 0:
            if offset > 0:
                errors.append("Page exceeds maximum browsable results (0)")
        elif offset >= max_items:
            errors.append(f"Page exceeds maximum browsable results ({max_items:,})")
        else:
            effective_limit = min(limit, max_items - offset)

    text_query: TextQuery | None = None
    q_state = "" if len(q_raw) > MAX_SEARCH_QUERY_CHARS else q_raw
    key_state = "" if len(key_raw) > MAX_SEARCH_QUERY_CHARS else key_raw
    if mode == "fuzzy":
        if q_raw.strip():
            if len(q_raw) > MAX_SEARCH_QUERY_CHARS:
                errors.append(f"Search query cannot exceed {MAX_SEARCH_QUERY_CHARS} characters")
            else:
                text_query = FuzzyQuery(text=q_raw, operator=operator)
    elif mode == "exact" and exact_expr is not None:
        if case_sensitive and locale == "CHS":
            errors.append("Case-sensitive exact search is only supported for EN")
        else:
            text_query = ExactQuery(expr=exact_expr, case_sensitive=case_sensitive)

    if sort == "relevance" and text_query is None:
        sort = None

    has_dialogue_filter = any(
        value is not None
        for value in (speaker_name, talk_role_id, collection_id, chapter_id, activity_id)
    )
    has_dialogue_for_channel = has_beta_dialogue if channel == "BETA" else has_rel_dialogue
    if mode != "key":
        if not has_dialogue_for_channel and (has_dialogue_filter or "dialogue" in ref_kinds):
            errors.append(f"Dialogue filters are not available on the {channel} channel")
        if excel_filename is not None and has_dialogue_filter:
            errors.append("Cannot combine Excel filename filter with dialogue filters")
        if excel_filename is not None and ref_kinds and set(ref_kinds) != {"excel"}:
            errors.append("Excel filename filter can only be combined with Excel reference kind")
        if has_dialogue_filter and ref_kinds and set(ref_kinds) != {"dialogue"}:
            errors.append("Dialogue filters can only be combined with Dialogue reference kind")
        if speaker_name is not None and talk_role_id is not None:
            errors.append("Cannot combine speaker name and talk role ID filters")
        if sum(v is not None for v in (collection_id, chapter_id, activity_id)) > 1:
            errors.append("Specify at most one of collection, chapter, or activity filter")
    elif mode == "key" and len(key_raw) > MAX_SEARCH_QUERY_CHARS:
        errors.append(f"Text key cannot exceed {MAX_SEARCH_QUERY_CHARS} characters")
    elif len(text_sources) > 1:
        errors.append("Key lookup accepts at most one text source filter")

    state = TextSearchQueryState(
        mode=mode,
        channel=channel,
        locale=locale,
        secondary_locale=secondary_locale,
        q=q_state,
        operator=operator,
        exact=exact_expr,
        case_sensitive=case_sensitive,
        key=key_state,
        include_history=include_history,
        changelog=changelog,
        text_sources=text_sources,
        ref_kinds=ref_kinds,
        first_seen_kind=first_seen_kind,
        first_seen_min=first_seen_min,
        first_seen_max=first_seen_max,
        speaker_name=speaker_name,
        talk_role_id=talk_role_id,
        collection_id=collection_id,
        chapter_id=chapter_id,
        activity_id=activity_id,
        excel_filename=excel_filename,
        sort=sort,
        page=page,
        limit=limit,
    )

    if errors:
        return DecodedTextSearch(state=state, error=errors[0])

    if mode == "key":
        if not key_raw:
            return DecodedTextSearch(state=state)
        return DecodedTextSearch(
            state=state,
            key_lookup=KeyLookupParams(
                text_key=key_raw,
                locale=locale,
                text_source=text_sources[0] if text_sources else None,
                channel=channel,
                include_history=include_history,
                secondary_locale=secondary_locale,
            ),
        )

    key_limit = (
        DEFAULT_KEY_LIMIT
        if limits.max_search_key_limit is None
        else min(DEFAULT_KEY_LIMIT, limits.max_search_key_limit)
    )
    request = SearchRequest(
        query=text_query,
        locale=locale,
        channel=channel,
        include_history=include_history,
        changelog=changelog,
        text_sources=text_sources,
        first_seen_kind=first_seen_kind,
        first_seen_min=first_seen_min,
        first_seen_max=first_seen_max,
        ref_kinds=ref_kinds,
        excel_filename=excel_filename,
        speaker_name=speaker_name,
        talk_role_id=talk_role_id,
        collection_id=collection_id,
        chapter_id=chapter_id,
        activity_id=activity_id,
        secondary_locale=secondary_locale,
        sort=sort,
        limit=effective_limit,
        offset=offset,
        key_limit=key_limit,
    )
    return DecodedTextSearch(state=state, search_request=request)


def decode_doc_keys_request(
    raw: RawQueryInput,
    *,
    has_beta: bool,
    limits: QueryLimits,
    has_rel_dialogue: bool = True,
    has_beta_dialogue: bool = False,
) -> DocKeysRequest:
    params = _collect_params(raw)
    errors: list[str] = []

    doc_id = _parse_optional_int(
        _first_param(params, "doc_id"), "doc_id", errors, minimum=0, maximum=_MAX_SQLITE_INT
    )
    if doc_id is None:
        raise ValueError(errors[0] if errors else "doc_id is required")

    channel = parse_channel(params.get("channel"), has_beta=has_beta, errors=errors)
    raw_locale = _first_param(params, "locale")
    locale: Locale | None = parse_locale(raw_locale, errors) if raw_locale is not None else None
    secondary_locale: Locale | None = None
    if locale is not None:
        secondary_locale = parse_secondary_locale(_first_param(params, "secondary"), locale, errors)
    elif (raw_sec := _parse_optional_str(_first_param(params, "secondary"))) is not None:
        upper_sec = raw_sec.upper()
        if upper_sec == "CHS":
            secondary_locale = "CHS"
        elif upper_sec == "EN":
            secondary_locale = "EN"
        else:
            errors.append(f"Invalid secondary locale: {raw_sec!r}")

    include_history = _parse_bool(_first_param(params, "history"), "history", errors)
    raw_changelog = _parse_optional_str(_first_param(params, "change"))
    changelog: ChangelogFilter | None = None
    if raw_changelog is not None:
        resolved_cl = _CHANGELOG_LOOKUP.get(raw_changelog.lower())
        if resolved_cl is None:
            errors.append(f"Invalid changelog filter: {raw_changelog!r}")
        else:
            changelog = resolved_cl

    raw_change_kind = _parse_optional_str(_first_param(params, "change_kind"))
    change_kind = (
        "added"
        if raw_change_kind == "added"
        else "modified"
        if raw_change_kind == "modified"
        else None
    )
    if raw_change_kind is not None and change_kind is None:
        errors.append(f"Invalid change_kind: {raw_change_kind!r}")

    old_doc_id = _parse_optional_int(
        _first_param(params, "old_doc_id"),
        "old_doc_id",
        errors,
        minimum=0,
        maximum=_MAX_SQLITE_INT,
    )
    text_sources = _parse_text_sources(params, errors)
    ref_kinds = _parse_ref_kinds(params, errors)

    raw_fs_kind = (_first_param(params, "fs_kind") or "value").strip().lower()
    first_seen_kind: FirstSeenKind = "pair" if raw_fs_kind == "pair" else "value"
    if raw_fs_kind not in {"value", "pair"}:
        errors.append(f"Invalid first-seen kind: {raw_fs_kind!r}")

    max_limit = limits.max_doc_keys_limit if limits.max_doc_keys_limit is not None else 100
    limit = _parse_optional_int(
        _first_param(params, "limit"), "limit", errors, minimum=1, maximum=max_limit
    )
    default_limit = min(20, max_limit)
    if limits.max_doc_keys_offset is not None and limits.max_doc_keys_offset > 0:
        default_limit = min(default_limit, limits.max_doc_keys_offset)
    resolved_limit = default_limit if limit is None else limit
    max_offset = (
        _MAX_SQLITE_INT
        if limits.max_doc_keys_offset is None
        else max(0, limits.max_doc_keys_offset - 1)
    )
    offset = _parse_optional_int(
        _first_param(params, "offset"), "offset", errors, minimum=0, maximum=max_offset
    )
    resolved_offset = 0 if offset is None else offset
    if (
        limits.max_doc_keys_offset is not None
        and limits.max_doc_keys_offset > 0
        and not errors
        and resolved_offset + resolved_limit > limits.max_doc_keys_offset
    ):
        errors.append(f"offset + limit cannot exceed {limits.max_doc_keys_offset}")

    chapter_id = _parse_optional_int(
        _first_param(params, "chapter"), "chapter", errors, minimum=0, maximum=_MAX_SQLITE_INT
    )
    activity_id = _parse_optional_int(
        _first_param(params, "activity"), "activity", errors, minimum=0, maximum=_MAX_SQLITE_INT
    )
    first_seen_min = _parse_bounded_str(_first_param(params, "fs_min"), "fs_min", errors)
    first_seen_max = _parse_bounded_str(_first_param(params, "fs_max"), "fs_max", errors)
    excel_filename = _parse_bounded_str(_first_param(params, "excel"), "excel", errors)
    speaker_name = _parse_bounded_str(_first_param(params, "speaker"), "speaker", errors)
    talk_role_id = _parse_bounded_str(_first_param(params, "role_id"), "role_id", errors)
    collection_id = _parse_bounded_str(_first_param(params, "collection"), "collection", errors)

    has_dialogue_filter = any(
        value is not None
        for value in (speaker_name, talk_role_id, collection_id, chapter_id, activity_id)
    )
    has_dialogue_for_channel = has_beta_dialogue if channel == "BETA" else has_rel_dialogue
    if not has_dialogue_for_channel and (has_dialogue_filter or "dialogue" in ref_kinds):
        errors.append(f"Dialogue filters are not available on the {channel} channel")

    if errors:
        raise ValueError(errors[0])

    return DocKeysRequest(
        doc_id=doc_id,
        locale=locale,
        channel=channel,
        include_history=include_history,
        changelog=changelog,
        change_kind=change_kind,
        old_doc_id=old_doc_id,
        text_sources=text_sources,
        first_seen_kind=first_seen_kind,
        first_seen_min=first_seen_min,
        first_seen_max=first_seen_max,
        ref_kinds=ref_kinds,
        excel_filename=excel_filename,
        speaker_name=speaker_name,
        talk_role_id=talk_role_id,
        collection_id=collection_id,
        chapter_id=chapter_id,
        activity_id=activity_id,
        secondary_locale=secondary_locale,
        limit=resolved_limit,
        offset=resolved_offset,
    )


def parse_collection_kind(
    raw: str | None, errors: list[str] | None = None
) -> CollectionKind | None:
    cleaned = _parse_optional_str(raw)
    if cleaned is None:
        return None
    resolved = _COLLECTION_KIND_LOOKUP.get(cleaned.lower())
    if resolved is None and errors is not None:
        errors.append(f"Invalid collection kind: {raw!r}")
    return resolved


def parse_quest_family(raw: str | None, errors: list[str] | None = None) -> QuestFamily | None:
    cleaned = _parse_optional_str(raw)
    if cleaned is None:
        return None
    resolved = _QUEST_FAMILY_LOOKUP.get(cleaned.upper())
    if resolved is None and errors is not None:
        errors.append(f"Invalid quest family: {raw!r}")
    return resolved


def decode_dialogue_index(
    raw: RawQueryInput,
    *,
    limits: QueryLimits,
    has_beta: bool = False,
    has_rel: bool = True,
) -> DialogueIndexQueryState:
    params = _collect_params(raw)
    channel = parse_page_channel(params.get("channel"), has_beta=has_beta, has_rel=has_rel)
    raw_tab = (_first_param(params, "tab") or "chapters").strip().lower()
    tab: DialogueTab = _DIALOGUE_TAB_LOOKUP.get(raw_tab, "chapters")
    raw_sub = (_first_param(params, "sub") or "").strip().lower()
    sub: DialogueModeSub | None = _DIALOGUE_MODE_SUB_LOOKUP.get(raw_sub) if tab == "modes" else None
    raw_quests_view = (_first_param(params, "view") or "quests").strip().lower()
    quests_view: DialogueQuestsView = (
        _DIALOGUE_QUESTS_VIEW_LOOKUP.get(raw_quests_view, "quests") if tab == "quests" else "quests"
    )
    locale = parse_locale(_first_param(params, "locale"))
    quest_family = parse_quest_family(_first_param(params, "family"))
    chapter_style = _parse_bounded_str(_first_param(params, "style"), "style")
    arc = _parse_bounded_str(_first_param(params, "arc"), "arc")
    q = _parse_bounded_str(_first_param(params, "q"), "q") or ""
    raw_change = (_first_param(params, "change") or "all").strip().lower()
    change: DialogueChangeFilter = _DIALOGUE_CHANGE_FILTER_LOOKUP.get(raw_change, "all")
    max_limit = (
        limits.max_collection_limit
        if limits.max_collection_limit is not None
        else DEFAULT_DIALOGUE_PAGE_SIZE
    )
    parsed_limit = _parse_optional_int(
        _first_param(params, "limit"), "limit", minimum=1, maximum=max_limit
    )
    limit = min(DEFAULT_DIALOGUE_PAGE_SIZE, max_limit) if parsed_limit is None else parsed_limit
    max_page = (_MAX_SQLITE_INT // limit) + 1
    parsed_page = _parse_optional_int(
        _first_param(params, "page"), "page", minimum=1, maximum=max_page
    )
    page = 1 if parsed_page is None else parsed_page
    return DialogueIndexQueryState(
        channel=channel,
        tab=tab,
        sub=sub,
        quests_view=quests_view,
        locale=locale,
        quest_family=quest_family,
        chapter_style=chapter_style,
        arc=arc,
        q=q,
        change=change,
        page=page,
        limit=limit,
    )


def decode_dialogue_collection(
    raw: RawQueryInput,
    *,
    limits: QueryLimits,
    has_beta: bool = False,
    has_rel: bool = True,
) -> tuple[DialogueCollectionQueryState, str | None]:
    params = _collect_params(raw)
    errors: list[str] = []
    channel = parse_page_channel(params.get("channel"), has_beta=has_beta, has_rel=has_rel)
    locale = parse_locale(_first_param(params, "locale"))
    secondary_locale = parse_secondary_locale(_first_param(params, "secondary"), locale)
    raw_view = (_first_param(params, "view") or "conversations").strip().lower()
    view: DialogueCollectionView = _DIALOGUE_COLLECTION_VIEW_LOOKUP.get(raw_view, "conversations")
    changes = _parse_bool(_first_param(params, "changes"), "changes")
    speaker = _parse_bounded_str(_first_param(params, "speaker"), "speaker", errors)
    cue = _parse_bounded_str(_first_param(params, "cue"), "cue", errors)
    conv = _parse_bounded_str(_first_param(params, "conv"), "conv", errors)
    node = _parse_optional_int(
        _first_param(params, "node"), "node", minimum=0, maximum=_MAX_SQLITE_INT
    )
    max_radius = (
        limits.max_pool_radius if limits.max_pool_radius is not None else DEFAULT_POOL_RADIUS
    )
    parsed_radius = _parse_optional_int(
        _first_param(params, "radius"), "radius", minimum=0, maximum=max_radius
    )
    radius = min(DEFAULT_POOL_RADIUS, max_radius) if parsed_radius is None else parsed_radius
    max_limit = (
        limits.max_collection_limit
        if limits.max_collection_limit is not None
        else DEFAULT_DIALOGUE_PAGE_SIZE
    )
    parsed_limit = _parse_optional_int(
        _first_param(params, "limit"), "limit", minimum=1, maximum=max_limit
    )
    limit = min(DEFAULT_DIALOGUE_PAGE_SIZE, max_limit) if parsed_limit is None else parsed_limit
    max_page = (_MAX_SQLITE_INT // limit) + 1
    parsed_page = _parse_optional_int(
        _first_param(params, "page"), "page", minimum=1, maximum=max_page
    )
    page = 1 if parsed_page is None else parsed_page
    state = DialogueCollectionQueryState(
        channel=channel,
        locale=locale,
        secondary_locale=secondary_locale,
        view=view,
        changes=changes,
        speaker=speaker,
        cue=cue,
        conv=conv,
        node=node,
        radius=radius,
        page=page,
        limit=limit,
    )
    return state, (errors[0] if errors else None)


def decode_dialogue_changelog(
    raw: RawQueryInput,
    *,
    has_beta: bool = False,
    has_rel: bool = True,
) -> DialogueChangelogQueryState:
    params = _collect_params(raw)
    channel = parse_page_channel(params.get("channel"), has_beta=has_beta, has_rel=has_rel)
    locale = parse_locale(_first_param(params, "locale"))
    raw_view = (_first_param(params, "view") or "collections").strip().lower()
    view: DialogueChangelogSubView = _DIALOGUE_CL_VIEW_LOOKUP.get(raw_view, "collections")
    kind = parse_collection_kind(_first_param(params, "kind"))
    quest_family = parse_quest_family(_first_param(params, "family"))
    quest_tag = _parse_bounded_str(_first_param(params, "tag"), "tag")
    if kind is not None and kind != "quest":
        quest_family = None
        quest_tag = None
    return DialogueChangelogQueryState(
        channel=channel,
        locale=locale,
        view=view,
        kind=kind,
        quest_family=quest_family,
        quest_tag=quest_tag,
    )


def decode_excel_index(
    raw: RawQueryInput,
    *,
    has_beta: bool,
) -> ExcelIndexQueryState:
    params = _collect_params(raw)
    channel = parse_page_channel(params.get("channel"), has_beta=has_beta)
    locale = parse_locale(_first_param(params, "locale"))
    q = _parse_bounded_str(_first_param(params, "q"), "q") or ""
    return ExcelIndexQueryState(
        channel=channel,
        locale=locale,
        q=q,
    )


def decode_excel_file(
    raw: RawQueryInput,
    *,
    has_beta: bool,
) -> tuple[ExcelFileQueryState, str | None]:
    params = _collect_params(raw)
    errors: list[str] = []
    channel = parse_page_channel(params.get("channel"), has_beta=has_beta)
    locale = parse_locale(_first_param(params, "locale"))
    secondary_locale = parse_secondary_locale(_first_param(params, "secondary"), locale)
    raw_view = (_first_param(params, "view") or "records").strip().lower()
    view: ExcelViewMode = _EXCEL_VIEW_LOOKUP.get(raw_view, "records")
    raw_q = _first_param(params, "q")
    if view == "json":
        if raw_q is None:
            q = ""
        elif len(raw_q) > MAX_SEARCH_QUERY_CHARS:
            errors.append(f"q cannot exceed {MAX_SEARCH_QUERY_CHARS} characters")
            q = ""
        else:
            q = raw_q
    else:
        q = _parse_bounded_str(raw_q, "q", errors) or ""
    cs = _parse_bool(_first_param(params, "cs"), "cs")
    regex = _parse_bool(_first_param(params, "regex"), "regex")
    line = _parse_optional_int(
        _first_param(params, "line"), "line", minimum=1, maximum=_MAX_SQLITE_INT
    )
    raw_record = _parse_bounded_str(_first_param(params, "record"), "record", errors)
    record: str | None = None
    if raw_record is not None:
        stripped_record = raw_record.removeprefix("#").strip()
        if stripped_record.startswith("#"):
            errors.append(f"Invalid record ID: {raw_record!r}")
        elif stripped_record:
            record = stripped_record
    parsed_limit = _parse_optional_int(
        _first_param(params, "limit"),
        "limit",
        minimum=1,
        maximum=MAX_EXCEL_RECORDS_PAGE_SIZE,
    )
    limit = DEFAULT_EXCEL_RECORDS_PAGE_SIZE if parsed_limit is None else parsed_limit
    max_page = (_MAX_SQLITE_INT // limit) + 1
    parsed_page = _parse_optional_int(
        _first_param(params, "page"), "page", minimum=1, maximum=max_page
    )
    page = 1 if parsed_page is None else parsed_page
    state = ExcelFileQueryState(
        channel=channel,
        locale=locale,
        secondary_locale=secondary_locale,
        view=view,
        q=q,
        cs=cs,
        regex=regex,
        line=line,
        record=record,
        page=page,
        limit=limit,
    )
    return state, (errors[0] if errors else None)


def decode_excel_diff(
    raw: RawQueryInput,
    *,
    has_beta: bool,
) -> tuple[ExcelDiffQueryState, str | None]:
    params = _collect_params(raw)
    errors: list[str] = []
    channel = parse_page_channel(params.get("channel"), has_beta=has_beta)
    locale = parse_locale(_first_param(params, "locale"))
    secondary_locale = parse_secondary_locale(_first_param(params, "secondary"), locale)
    raw_kind = _parse_optional_str(_first_param(params, "kind"))
    kind: ExcelChangeKind | None = (
        _EXCEL_CHANGE_KIND_LOOKUP.get(raw_kind.lower()) if raw_kind is not None else None
    )
    field = _parse_bounded_str(_first_param(params, "field"), "field", errors)
    q = _parse_bounded_str(_first_param(params, "q"), "q", errors) or ""
    parsed_limit = _parse_optional_int(
        _first_param(params, "limit"),
        "limit",
        minimum=1,
        maximum=MAX_EXCEL_DIFF_PAGE_SIZE,
    )
    limit = DEFAULT_EXCEL_DIFF_PAGE_SIZE if parsed_limit is None else parsed_limit
    max_page = (_MAX_SQLITE_INT // limit) + 1
    parsed_page = _parse_optional_int(
        _first_param(params, "page"), "page", minimum=1, maximum=max_page
    )
    page = 1 if parsed_page is None else parsed_page
    state = ExcelDiffQueryState(
        channel=channel,
        locale=locale,
        secondary_locale=secondary_locale,
        kind=kind,
        field=field,
        q=q,
        page=page,
        limit=limit,
    )
    return state, (errors[0] if errors else None)


def decode_excel_changelog(
    raw: RawQueryInput,
    *,
    has_beta: bool,
) -> ExcelChangelogQueryState:
    params = _collect_params(raw)
    channel = parse_page_channel(params.get("channel"), has_beta=has_beta)
    locale = parse_locale(_first_param(params, "locale"))
    return ExcelChangelogQueryState(channel=channel, locale=locale)
