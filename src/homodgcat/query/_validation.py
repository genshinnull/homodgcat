from __future__ import annotations

from collections.abc import Sequence
from typing import cast

import msgspec

from homodgcat.core import types as ct
from homodgcat.query.models import QueryLimits, QueryOperator

DEFAULT_QUERY_LIMITS = QueryLimits()

_INT_LIST_DECODER = msgspec.json.Decoder(list[int])
_CHANGE_KINDS: tuple[ct.ChangeKind, ...] = ("added", "modified")
_DIALOGUE_CHANGE_FILTERS: tuple[ct.DialogueChangeFilter, ...] = ("all", "changed", "new")
_EXCEL_CHANGE_KINDS: tuple[ct.ExcelChangeKind, ...] = ("added", "modified", "removed")
_CHANGELOG_FILTERS: tuple[ct.ChangelogFilter, ...] = ("added", "modified", "all")
_FIRST_SEEN_KINDS: tuple[ct.FirstSeenKind, ...] = ("value", "pair")
_REF_KINDS: tuple[ct.RefKind, ...] = ("excel", "dialogue", "none")
_SEARCH_SORTS: tuple[ct.SearchSort, ...] = (
    "relevance",
    "newest",
    "oldest",
    "alpha_asc",
    "alpha_desc",
    "length_asc",
    "length_desc",
)
_COLLECTION_KINDS: tuple[ct.CollectionKind, ...] = tuple(ct.COLLECTION_KIND_ORDER)
_QUERY_OPERATORS: tuple[QueryOperator, ...] = ("and", "or")


def _validate_enum[T: str](value: object, allowed: tuple[T, ...], *, name: str) -> T:
    if value not in allowed:
        raise ValueError(f"Unsupported {name} {value!r}; expected one of {allowed}")
    return cast("T", value)


class _ResolvedTextFilter(msgspec.Struct, frozen=True):
    channel: ct.Channel
    include_history: bool
    text_sources: list[ct.TextSource]
    first_seen_kind: ct.FirstSeenKind
    first_seen_min_code: int | None
    first_seen_max_code: int | None
    ref_kinds: list[ct.RefKind]
    excel_filename: str | None
    speaker_name: str | None
    talk_role_id: str | None
    collection_id: str | None
    chapter_id: int | None
    activity_id: int | None
    secondary_locale: ct.Locale | None
    speaker_ids: tuple[int, ...] | None = None
    changelog_channel: ct.Channel | None = None
    changelog_kind: ct.ChangeKind | None = None
    changelog_old_doc_id: int | None = None


def validate_channel(value: object, *, has_beta: bool = True) -> ct.Channel:
    if value not in ("REL", "BETA"):
        raise ValueError(f"Unsupported channel {value!r}; expected 'REL' or 'BETA'")
    if value == "BETA" and not has_beta:
        raise ValueError("Bundle does not contain BETA channel data")
    return cast("ct.Channel", value)


def validate_locale(value: object) -> ct.Locale:
    if value in ("CHS", "EN"):
        return cast("ct.Locale", value)
    raise ValueError(f"Unsupported locale {value!r}; expected 'CHS' or 'EN'")


def validate_secondary_locale(
    value: object, primary_locale: ct.Locale | None = None
) -> ct.Locale | None:
    if value is None:
        return None
    resolved = validate_locale(value)
    if primary_locale is not None and resolved == primary_locale:
        raise ValueError(f"secondary_locale cannot equal locale ({primary_locale!r})")
    return resolved


def validate_text_source(value: object) -> ct.TextSource:
    return _validate_enum(value, ct.TEXT_SOURCES, name="text_source")


def validate_ref_kind(value: object) -> ct.RefKind:
    return _validate_enum(value, _REF_KINDS, name="ref_kind")


def validate_first_seen_kind(value: object) -> ct.FirstSeenKind:
    return _validate_enum(value, _FIRST_SEEN_KINDS, name="first_seen_kind")


def validate_changelog_filter(value: object) -> ct.ChangelogFilter:
    return _validate_enum(value, _CHANGELOG_FILTERS, name="changelog")


def validate_change_kind(value: object) -> ct.ChangeKind:
    return _validate_enum(value, _CHANGE_KINDS, name="change_kind")


def validate_dialogue_change_filter(value: object) -> ct.DialogueChangeFilter:
    return _validate_enum(value, _DIALOGUE_CHANGE_FILTERS, name="change_filter")


def validate_excel_change_kind(value: object) -> ct.ExcelChangeKind:
    return _validate_enum(value, _EXCEL_CHANGE_KINDS, name="change_kind")


def validate_search_sort(value: object) -> ct.SearchSort:
    return _validate_enum(value, _SEARCH_SORTS, name="sort")


def validate_query_operator(value: object) -> QueryOperator:
    return _validate_enum(value, _QUERY_OPERATORS, name="operator")


def validate_collection_kind(value: object) -> ct.CollectionKind:
    return _validate_enum(value, _COLLECTION_KINDS, name="kind")


def validate_quest_family(value: object) -> ct.QuestFamily:
    return _validate_enum(value, ct.QUEST_FAMILIES, name="quest_family")


def validate_bound(value: int, max_value: int | None, *, name: str) -> None:
    if value < 0:
        raise ValueError(f"{name} must be non-negative")
    if max_value is not None and value > max_value:
        raise ValueError(f"{name} cannot exceed {max_value}")


def validate_limit(value: int | None, max_value: int | None, *, name: str = "limit") -> None:
    if value is None:
        if max_value is not None:
            raise ValueError(f"{name} cannot be None when max is {max_value}")
        return
    validate_bound(value, max_value, name=name)


def as_int(value: object) -> int:
    return value if isinstance(value, int) else int(str(value))


def opt_int(value: object) -> int | None:
    return None if value is None else as_int(value)


def locale_suffix(locale: ct.Locale) -> str:
    validate_locale(locale)
    return "chs" if locale == "CHS" else "en"


def decode_int_list(raw: str) -> list[int]:
    return _INT_LIST_DECODER.decode(raw) if raw else []


def slice_page[T](items: Sequence[T], offset: int, limit: int | None) -> list[T]:
    return list(items[offset:] if limit is None else items[offset : offset + limit])
