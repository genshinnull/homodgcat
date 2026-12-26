from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from functools import cache
from typing import TypeAliasType, TypedDict, cast, get_args

import msgspec

from homodgcat.core import types as ct
from homodgcat.core.tokenize import MAX_EXACT_DEPTH, MAX_EXACT_TERMS, MAX_SEARCH_QUERY_CHARS
from homodgcat.core.version import encode_version
from homodgcat.query import models as qm
from homodgcat.web import models as wm

_MAX_SQLITE_INT = (1 << 63) - 1
_TRUE_TOKENS = frozenset({"1", "true", "yes", "on"})
_FALSE_TOKENS = frozenset({"0", "false", "no", "off", ""})
_EXACT_DECODER = msgspec.json.Decoder(qm.ExactExpr)

type RawQueryInput = Iterable[tuple[str, str]] | Mapping[str, str]


@cache
def _enum_table(tp: object) -> dict[str, str]:
    raw = tp.__value__ if isinstance(tp, TypeAliasType) else tp
    return {str(v).lower(): str(v) for v in get_args(raw)}


class KeyLookupParams(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    text_key: str
    locale: ct.Locale
    text_source: ct.TextSource | None = None
    channel: ct.Channel = "REL"
    include_history: bool = False
    secondary_locale: ct.Locale | None = None


class DecodedTextSearch(msgspec.Struct, frozen=True, kw_only=True):
    state: wm.TextSearchQueryState
    search_request: qm.SearchRequest | None = None
    key_lookup: KeyLookupParams | None = None
    error: str | None = None


class _ChLocCtx(TypedDict):
    channel: ct.Channel
    locale: ct.Locale


class _BilingualCtx(_ChLocCtx):
    secondary_locale: ct.Locale | None


class _SharedTextFilters(TypedDict):
    include_history: bool
    changelog: ct.ChangelogFilter | None
    text_sources: list[ct.TextSource]
    ref_kinds: list[ct.RefKind]
    first_seen_kind: ct.FirstSeenKind
    first_seen_min: str | None
    first_seen_max: str | None
    speaker_name: str | None
    talk_role_id: str | None
    collection_id: str | None
    chapter_id: int | None
    activity_id: int | None
    excel_filename: str | None


def _err(errors: list[str] | None, msg: str) -> None:
    if errors is not None:
        errors.append(msg)


def _lookup_val[T: str](
    raw: str | None, tp: object, label: str, errors: list[str] | None = None
) -> T | None:
    if raw is None or not (cleaned := raw.strip()):
        return None
    if (resolved := _enum_table(tp).get(cleaned.lower())) is None:
        _err(errors, f"Invalid {label}: {raw!r}")
        return None
    return cast("T", resolved)


class _Params:
    __slots__ = ("_data",)

    def __init__(self, raw: RawQueryInput) -> None:
        data: dict[str, list[str]] = {}
        for k, v in raw.items() if isinstance(raw, Mapping) else raw:
            data.setdefault(str(k), []).append(str(v))
        self._data = data

    def all(self, key: str) -> list[str] | None:
        return self._data.get(key)

    def first(self, key: str) -> str | None:
        return vals[0] if (vals := self._data.get(key)) else None

    def text(self, key: str) -> str | None:
        return s if (raw := self.first(key)) is not None and (s := raw.strip()) else None

    def bounded(self, key: str, errors: list[str] | None = None) -> str | None:
        if (s := self.text(key)) is None:
            return None
        if len(s) > MAX_SEARCH_QUERY_CHARS:
            _err(errors, f"{key} cannot exceed {MAX_SEARCH_QUERY_CHARS} characters")
            return None
        return s

    def flag(self, key: str, errors: list[str] | None = None) -> bool:
        if (raw := self.first(key)) is None:
            return False
        if (norm := raw.strip().lower()) in _TRUE_TOKENS:
            return True
        if norm not in _FALSE_TOKENS:
            _err(errors, f"Invalid boolean value for {key}: {raw!r}")
        return False

    def num(
        self,
        key: str,
        errors: list[str] | None = None,
        *,
        lo: int | None = None,
        hi: int | None = None,
    ) -> int | None:
        if (raw := self.first(key)) is None or not (s := raw.strip()):
            return None
        try:
            val = int(s)
        except ValueError:
            _err(errors, f"Invalid integer for {key}: {raw!r}")
            return None
        if lo is not None and val < lo:
            _err(errors, f"{key} must be >= {lo}")
        elif hi is not None and val > hi:
            _err(errors, f"{key} must be <= {hi}")
        else:
            return val
        return None

    def choice[T: str](self, key: str, tp: object, default: T) -> T:
        val = _lookup_val(self.first(key), tp, key)
        return default if val is None else cast("T", val)

    def opt[T: str](
        self, key: str, tp: object, errors: list[str] | None = None, *, label: str | None = None
    ) -> T | None:
        return _lookup_val(self.first(key), tp, label or key, errors)

    def multi[T: str](
        self, key: str, tp: object, errors: list[str] | None = None, *, label: str = ""
    ) -> list[T]:
        table, out = _enum_table(tp), list[T]()
        for raw in self._data.get(key, ()):
            for part in raw.split(","):
                if not (tok := part.strip()):
                    continue
                if (resolved := table.get(tok.lower())) is None:
                    _err(errors, f"Invalid {label}: {tok!r}")
                elif (typed := cast("T", resolved)) not in out:
                    out.append(typed)
        return out

    def page_limit(
        self, default_lim: int, max_lim: int, errors: list[str] | None = None
    ) -> tuple[int, int]:
        parsed = self.num("limit", errors, lo=1, hi=max_lim)
        limit = min(default_lim, max_lim) if parsed is None else parsed
        max_page = (_MAX_SQLITE_INT // limit) + 1 if limit > 0 else 1
        return (self.num("page", errors, lo=1, hi=max_page) or 1), limit

    def ch_loc(self, *, has_beta: bool, has_rel: bool = True) -> _ChLocCtx:
        return {
            "channel": parse_page_channel(self.all("channel"), has_beta=has_beta, has_rel=has_rel),
            "locale": parse_locale(self.first("locale")),
        }

    def bilingual(self, *, has_beta: bool, has_rel: bool = True) -> _BilingualCtx:
        base = self.ch_loc(has_beta=has_beta, has_rel=has_rel)
        return {
            **base,
            "secondary_locale": parse_secondary_locale(self.first("secondary"), base["locale"]),
        }


def parse_q_value(params: Sequence[str]) -> float:
    for param in params:
        key, sep, val = param.partition("=")
        if sep and key.strip().lower() == "q":
            try:
                return max(0.0, min(1.0, float(val.strip())))
            except ValueError:
                return 0.0
    return 1.0


def _parse_channel_core(
    raw: str | Sequence[str] | None,
    *,
    has_beta: bool,
    has_rel: bool,
    errors: list[str] | None,
    strict: bool,
) -> ct.Channel:
    fallback: ct.Channel = "REL" if has_rel else ("BETA" if has_beta else "REL")
    values: Sequence[str] = () if raw is None else (raw,) if isinstance(raw, str) else raw
    resolved: ct.Channel | None = None
    err0 = len(errors) if errors is not None else 0
    for item in values:
        if not (cleaned := item.strip()):
            continue
        if (norm := cleaned.upper()) in {"REL", "BETA"}:
            ch: ct.Channel = "REL" if norm == "REL" else "BETA"
            if has_rel if ch == "REL" else has_beta:
                resolved = resolved or ch
            elif strict:
                resolved = resolved or fallback
            else:
                _err(
                    errors,
                    "REL channel is not available in this context"
                    if ch == "REL"
                    else "BETA channel is not available in this bundle",
                )
        elif strict:
            shown = cleaned if len(cleaned) <= 64 else f"{cleaned[:64]}…"
            raise wm.PageNotFoundError(
                f"Channel not found: {shown}",
                reason="channel",
                requested_channel=shown,
                channel=fallback,
            )
        else:
            _err(errors, f"Invalid channel: {item!r}")
    if resolved is not None:
        return resolved
    if errors is not None and len(errors) == err0 and not has_rel:
        errors.append("REL channel is not available in this context")
    return fallback


def parse_channel(
    raw: str | Sequence[str] | None,
    *,
    has_beta: bool,
    has_rel: bool = True,
    errors: list[str] | None = None,
) -> ct.Channel:
    return _parse_channel_core(raw, has_beta=has_beta, has_rel=has_rel, errors=errors, strict=False)


def parse_page_channel(
    raw: str | Sequence[str] | None, *, has_beta: bool, has_rel: bool = True
) -> ct.Channel:
    return _parse_channel_core(raw, has_beta=has_beta, has_rel=has_rel, errors=None, strict=True)


def parse_optional_locale(raw: str | None) -> ct.Locale | None:
    norm = raw.strip().upper() if raw is not None else ""
    return "CHS" if norm == "CHS" else "EN" if norm == "EN" else None


def parse_locale(raw: str | None, errors: list[str] | None = None) -> ct.Locale:
    if raw is None or not raw.strip():
        return "CHS"
    if (resolved := parse_optional_locale(raw)) is not None:
        return resolved
    _err(errors, f"Invalid locale: {raw!r}")
    return "CHS"


def parse_secondary_locale(
    raw: str | None, primary: ct.Locale, errors: list[str] | None = None
) -> ct.Locale | None:
    if raw is None or (norm := raw.strip().lower()) in _FALSE_TOKENS:
        return None
    if norm in _TRUE_TOKENS:
        return "EN" if primary == "CHS" else "CHS"
    if (sec := parse_optional_locale(raw)) is None:
        _err(errors, f"Invalid secondary locale: {raw!r}")
        return None
    if sec == primary:
        _err(errors, f"Secondary locale must differ from primary locale ({primary})")
        return None
    return sec


def parse_collection_kind(
    raw: str | None, errors: list[str] | None = None
) -> ct.CollectionKind | None:
    return _lookup_val(raw, ct.CollectionKind, "collection kind", errors)


def parse_quest_family(raw: str | None, errors: list[str] | None = None) -> ct.QuestFamily | None:
    return _lookup_val(raw, ct.QuestFamily, "quest family", errors)


def parse_text_source(raw: str | None, errors: list[str] | None = None) -> ct.TextSource | None:
    return _lookup_val(raw, ct.TextSource, "text_source", errors)


def _decode_exact_expr(raw: str | None, errors: list[str]) -> qm.ExactExpr | None:
    if raw is None or not raw.strip():
        return None
    if len(raw) > 16_384:
        errors.append("Exact query cannot exceed 16384 characters")
        return None
    try:
        expr = _EXACT_DECODER.decode(raw.encode("utf-8"))
    except msgspec.DecodeError, msgspec.ValidationError:
        errors.append("Invalid exact query structure in URL")
        return None
    leaves, nodes, max_nodes = 0, 0, MAX_EXACT_TERMS * 4

    def _walk(node: qm.ExactExpr, depth: int) -> str | None:
        nonlocal leaves, nodes
        if (nodes := nodes + 1) > max_nodes:
            return f"Exact query cannot exceed {max_nodes} nodes"
        if depth > MAX_EXACT_DEPTH:
            return f"Exact query nesting depth cannot exceed {MAX_EXACT_DEPTH}"
        if isinstance(node, qm.ExactTerm):
            if not node.text.strip():
                return "Exact query terms cannot be blank"
            if len(node.text) > MAX_SEARCH_QUERY_CHARS:
                return f"Exact query term cannot exceed {MAX_SEARCH_QUERY_CHARS} characters"
            if (leaves := leaves + 1) > MAX_EXACT_TERMS:
                return f"Exact query cannot exceed {MAX_EXACT_TERMS} terms"
            return None
        if not node.clauses:
            return "Exact query group cannot be empty"
        kids = node.clauses if isinstance(node, qm.ExactOr) else (*node.clauses, *node.exclude)
        return next((err for c in kids if (err := _walk(c, depth + 1)) is not None), None)

    if (err := _walk(expr, 1)) is not None:
        errors.append(err)
        return None
    return expr


def _parse_shared_text_filters(
    p: _Params,
    errors: list[str],
    *,
    changelog_mode: bool,
    strict: bool,
) -> tuple[_SharedTextFilters, bool]:
    se = errors if strict else None
    cl: ct.ChangelogFilter | None = (
        p.choice("change", ct.ChangelogFilter, "all")
        if changelog_mode
        else p.opt("change", ct.ChangelogFilter, errors, label="changelog filter")
        if strict
        else None
    )
    fs_kind: ct.FirstSeenKind = (
        p.opt("fs_kind", ct.FirstSeenKind, se, label="first-seen kind") or "value"
    )
    fs_min = p.bounded("fs_min", errors) if strict else p.text("fs_min")
    fs_max = p.bounded("fs_max", errors) if strict else p.text("fs_max")
    shared: _SharedTextFilters = {
        "include_history": False if changelog_mode else p.flag("history", se),
        "changelog": cl,
        "text_sources": p.multi("sources", ct.TextSource, se, label="text source"),
        "ref_kinds": p.multi("refs", ct.RefKind, se, label="reference kind"),
        "first_seen_kind": fs_kind,
        "first_seen_min": fs_min,
        "first_seen_max": fs_max,
        "speaker_name": p.bounded("speaker", errors),
        "talk_role_id": p.bounded("role_id", errors),
        "collection_id": p.bounded("collection", errors),
        "chapter_id": p.num("chapter", errors, lo=0, hi=_MAX_SQLITE_INT),
        "activity_id": p.num("activity", errors, lo=0, hi=_MAX_SQLITE_INT),
        "excel_filename": p.bounded("excel", errors),
    }
    has_dlg = any(
        shared[k] is not None
        for k in ("speaker_name", "talk_role_id", "collection_id", "chapter_id", "activity_id")
    )
    return shared, has_dlg


def decode_text_search(
    raw: RawQueryInput,
    *,
    has_beta: bool,
    limits: qm.QueryLimits,
    has_rel_dialogue: bool = True,
    has_beta_dialogue: bool = False,
    changelog_mode: bool = False,
) -> DecodedTextSearch:
    p, errors = _Params(raw), list[str]()
    bi = p.bilingual(has_beta=has_beta)
    ch, loc = bi["channel"], bi["locale"]
    raw_mode = (p.first("mode") or "fuzzy").strip().lower()
    mode: wm.SearchInputMode = "exact" if raw_mode == "exact" else "fuzzy"
    if raw_mode == "key":
        if changelog_mode:
            errors.append("Key lookup is not available in Changelog view")
        else:
            mode = "key"
    q_raw, key_raw = p.first("q") or "", (p.first("key") or "").strip()
    operator: qm.QueryOperator = "or" if (p.first("op") or "").strip().lower() == "or" else "and"
    exact_expr, cs = _decode_exact_expr(p.first("exact"), errors), p.flag("cs")
    shared, has_dlg = _parse_shared_text_filters(
        p, errors, changelog_mode=changelog_mode, strict=False
    )
    codes: list[int | None] = [None, None]
    for i, (val, lbl) in enumerate(
        ((shared["first_seen_min"], "minimum"), (shared["first_seen_max"], "maximum"))
    ):
        if val is not None:
            try:
                codes[i] = encode_version(val)
            except ValueError:
                errors.append(f"Invalid {lbl} version: {val!r}")
    if codes[0] is not None and codes[1] is not None and codes[0] > codes[1]:
        errors.append("Minimum first-seen version cannot be greater than maximum version")

    sort: ct.SearchSort | None = p.opt("sort", ct.SearchSort)
    page, limit = p.page_limit(50, limits.max_search_limit or 100, errors)
    offset, eff_limit = (page - 1) * limit, limit
    if (max_items := limits.max_search_offset) is not None:
        if max_items == 0 and offset > 0:
            errors.append("Page exceeds maximum browsable results (0)")
        elif max_items > 0 and offset >= max_items:
            errors.append(f"Page exceeds maximum browsable results ({max_items:,})")
        elif max_items > 0:
            eff_limit = min(limit, max_items - offset)

    text_query: qm.TextQuery | None = None
    if mode == "fuzzy" and q_raw.strip():
        if len(q_raw) > MAX_SEARCH_QUERY_CHARS:
            errors.append(f"Search query cannot exceed {MAX_SEARCH_QUERY_CHARS} characters")
        else:
            text_query = qm.FuzzyQuery(text=q_raw, operator=operator)
    elif mode == "exact" and exact_expr is not None:
        if cs and loc == "CHS":
            errors.append("Case-sensitive exact search is only supported for EN")
        else:
            text_query = qm.ExactQuery(expr=exact_expr, case_sensitive=cs)
    if sort == "relevance" and text_query is None:
        sort = None

    ref_set, has_ch_dlg = (
        set(shared["ref_kinds"]),
        (has_beta_dialogue if ch == "BETA" else has_rel_dialogue),
    )
    if mode != "key":
        if not has_ch_dlg and (has_dlg or "dialogue" in ref_set):
            errors.append(f"Dialogue filters are not available on the {ch} channel")
        if shared["excel_filename"] is not None and has_dlg:
            errors.append("Cannot combine Excel filename filter with dialogue filters")
        if shared["excel_filename"] is not None and ref_set and ref_set != {"excel"}:
            errors.append("Excel filename filter can only be combined with Excel reference kind")
        if has_dlg and ref_set and ref_set != {"dialogue"}:
            errors.append("Dialogue filters can only be combined with Dialogue reference kind")
        if shared["speaker_name"] is not None and shared["talk_role_id"] is not None:
            errors.append("Cannot combine speaker name and talk role ID filters")
        if sum(shared[k] is not None for k in ("collection_id", "chapter_id", "activity_id")) > 1:
            errors.append("Specify at most one of collection, chapter, or activity filter")
    elif len(key_raw) > MAX_SEARCH_QUERY_CHARS:
        errors.append(f"Text key cannot exceed {MAX_SEARCH_QUERY_CHARS} characters")
    elif len(shared["text_sources"]) > 1:
        errors.append("Key lookup accepts at most one text source filter")

    state = wm.TextSearchQueryState(
        **bi,
        **shared,
        mode=mode,
        q="" if len(q_raw) > MAX_SEARCH_QUERY_CHARS else q_raw,
        operator=operator,
        exact=exact_expr,
        case_sensitive=cs,
        key="" if len(key_raw) > MAX_SEARCH_QUERY_CHARS else key_raw,
        sort=sort,
        page=page,
        limit=limit,
    )
    if errors:
        return DecodedTextSearch(state=state, error=errors[0])
    if mode == "key":
        sources = shared["text_sources"]
        lk = (
            KeyLookupParams(
                text_key=key_raw,
                locale=loc,
                text_source=sources[0] if sources else None,
                channel=ch,
                include_history=shared["include_history"],
                secondary_locale=bi["secondary_locale"],
            )
            if key_raw
            else None
        )
        return DecodedTextSearch(state=state, key_lookup=lk)
    max_kl = limits.max_search_key_limit
    req = qm.SearchRequest(
        **bi,
        **shared,
        query=text_query,
        sort=sort,
        limit=eff_limit,
        offset=offset,
        key_limit=5 if max_kl is None else min(5, max_kl),
    )
    return DecodedTextSearch(state=state, search_request=req)


def decode_doc_keys_request(
    raw: RawQueryInput,
    *,
    has_beta: bool,
    limits: qm.QueryLimits,
    has_rel_dialogue: bool = True,
    has_beta_dialogue: bool = False,
) -> qm.DocKeysRequest:
    p, errors = _Params(raw), list[str]()
    if (doc_id := p.num("doc_id", errors, lo=0, hi=_MAX_SQLITE_INT)) is None:
        raise ValueError(errors[0] if errors else "doc_id is required")
    ch = parse_channel(p.all("channel"), has_beta=has_beta, errors=errors)
    raw_loc = p.first("locale")
    loc: ct.Locale | None = parse_locale(raw_loc, errors) if raw_loc is not None else None
    sec: ct.Locale | None = None
    if loc is not None:
        sec = parse_secondary_locale(p.first("secondary"), loc, errors)
    elif (raw_sec := p.text("secondary")) is not None and (
        sec := parse_optional_locale(raw_sec)
    ) is None:
        errors.append(f"Invalid secondary locale: {raw_sec!r}")
    raw_ck = p.text("change_kind")
    ck = "added" if raw_ck == "added" else "modified" if raw_ck == "modified" else None
    if raw_ck is not None and ck is None:
        errors.append(f"Invalid change_kind: {raw_ck!r}")
    old_doc_id = p.num("old_doc_id", errors, lo=0, hi=_MAX_SQLITE_INT)
    shared, has_dlg = _parse_shared_text_filters(p, errors, changelog_mode=False, strict=True)
    max_lim = limits.max_doc_keys_limit if limits.max_doc_keys_limit is not None else 100
    max_dk = limits.max_doc_keys_offset
    def_lim = min(20, max_lim, max_dk) if max_dk and max_dk > 0 else min(20, max_lim)
    parsed_lim = p.num("limit", errors, lo=1, hi=max_lim)
    res_lim = def_lim if parsed_lim is None else parsed_lim
    res_off = (
        p.num("offset", errors, lo=0, hi=_MAX_SQLITE_INT if max_dk is None else max(0, max_dk - 1))
        or 0
    )
    if max_dk and max_dk > 0 and not errors and res_off + res_lim > max_dk:
        errors.append(f"offset + limit cannot exceed {max_dk}")
    if not (has_beta_dialogue if ch == "BETA" else has_rel_dialogue) and (
        has_dlg or "dialogue" in shared["ref_kinds"]
    ):
        errors.append(f"Dialogue filters are not available on the {ch} channel")
    if errors:
        raise ValueError(errors[0])
    return qm.DocKeysRequest(
        **shared,
        doc_id=doc_id,
        locale=loc,
        channel=ch,
        change_kind=ck,
        old_doc_id=old_doc_id,
        secondary_locale=sec,
        limit=res_lim,
        offset=res_off,
    )


def decode_dialogue_index(
    raw: RawQueryInput, *, limits: qm.QueryLimits, has_beta: bool = False, has_rel: bool = True
) -> wm.DialogueIndexQueryState:
    p = _Params(raw)
    tab: wm.DialogueTab = p.choice("tab", wm.DialogueTab, "chapters")
    page, limit = p.page_limit(50, limits.max_collection_limit or 50)
    return wm.DialogueIndexQueryState(
        **p.ch_loc(has_beta=has_beta, has_rel=has_rel),
        tab=tab,
        sub=p.opt("sub", wm.DialogueModeSub) if tab == "modes" else None,
        quests_view=p.choice("view", wm.DialogueQuestsView, "quests")
        if tab == "quests"
        else "quests",
        quest_family=parse_quest_family(p.first("family")),
        chapter_style=p.bounded("style"),
        arc=p.bounded("arc"),
        q=p.bounded("q") or "",
        change=p.choice("change", ct.DialogueChangeFilter, "all"),
        page=page,
        limit=limit,
    )


def decode_dialogue_collection(
    raw: RawQueryInput, *, limits: qm.QueryLimits, has_beta: bool = False, has_rel: bool = True
) -> tuple[wm.DialogueCollectionQueryState, str | None]:
    p, errors = _Params(raw), list[str]()
    max_rad = limits.max_pool_radius if limits.max_pool_radius is not None else 25
    rad = p.num("radius", lo=0, hi=max_rad)
    page, limit = p.page_limit(50, limits.max_collection_limit or 50)
    state = wm.DialogueCollectionQueryState(
        **p.bilingual(has_beta=has_beta, has_rel=has_rel),
        view=p.choice("view", wm.DialogueCollectionView, "conversations"),
        changes=p.flag("changes"),
        speaker=p.bounded("speaker", errors),
        cue=p.bounded("cue", errors),
        conv=p.bounded("conv", errors),
        node=p.num("node", lo=0, hi=_MAX_SQLITE_INT),
        radius=min(25, max_rad) if rad is None else rad,
        page=page,
        limit=limit,
    )
    return state, (errors[0] if errors else None)


def decode_dialogue_changelog(
    raw: RawQueryInput, *, has_beta: bool = False, has_rel: bool = True
) -> wm.DialogueChangelogQueryState:
    p = _Params(raw)
    kind = parse_collection_kind(p.first("kind"))
    allow_q = kind is None or kind == "quest"
    return wm.DialogueChangelogQueryState(
        **p.ch_loc(has_beta=has_beta, has_rel=has_rel),
        view=p.choice("view", wm.DialogueChangelogSubView, "collections"),
        kind=kind,
        quest_family=parse_quest_family(p.first("family")) if allow_q else None,
        quest_tag=p.bounded("tag") if allow_q else None,
    )


def decode_excel_index(raw: RawQueryInput, *, has_beta: bool) -> wm.ExcelIndexQueryState:
    p = _Params(raw)
    return wm.ExcelIndexQueryState(**p.ch_loc(has_beta=has_beta), q=p.bounded("q") or "")


def decode_excel_file(
    raw: RawQueryInput, *, has_beta: bool
) -> tuple[wm.ExcelFileQueryState, str | None]:
    p, errors = _Params(raw), list[str]()
    view: wm.ExcelViewMode = p.choice("view", wm.ExcelViewMode, "records")
    if view == "json":
        raw_q = p.first("q") or ""
        if len(raw_q) > MAX_SEARCH_QUERY_CHARS:
            errors.append(f"q cannot exceed {MAX_SEARCH_QUERY_CHARS} characters")
            q = ""
        else:
            q = raw_q
    else:
        q = p.bounded("q", errors) or ""
    record: str | None = None
    if (raw_rec := p.bounded("record", errors)) is not None:
        if (stripped := raw_rec.removeprefix("#").strip()).startswith("#"):
            errors.append(f"Invalid record ID: {raw_rec!r}")
        elif stripped:
            record = stripped
    page, limit = p.page_limit(25, 50)
    state = wm.ExcelFileQueryState(
        **p.bilingual(has_beta=has_beta),
        view=view,
        q=q,
        cs=p.flag("cs"),
        regex=p.flag("regex"),
        line=p.num("line", lo=1, hi=_MAX_SQLITE_INT),
        record=record,
        page=page,
        limit=limit,
    )
    return state, (errors[0] if errors else None)


def decode_excel_diff(
    raw: RawQueryInput, *, has_beta: bool
) -> tuple[wm.ExcelDiffQueryState, str | None]:
    p, errors = _Params(raw), list[str]()
    page, limit = p.page_limit(50, 100)
    state = wm.ExcelDiffQueryState(
        **p.bilingual(has_beta=has_beta),
        kind=p.opt("kind", ct.ExcelChangeKind),
        field=p.bounded("field", errors),
        q=p.bounded("q", errors) or "",
        page=page,
        limit=limit,
    )
    return state, (errors[0] if errors else None)


def decode_excel_changelog(raw: RawQueryInput, *, has_beta: bool) -> wm.ExcelChangelogQueryState:
    return wm.ExcelChangelogQueryState(**_Params(raw).ch_loc(has_beta=has_beta))
