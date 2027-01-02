from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from functools import cache
from typing import TypeAliasType, TypedDict, cast, get_args

import msgspec

from homodgcat.core import types as ct
from homodgcat.core.tokenize import MAX_EXACT_DEPTH, MAX_EXACT_TERMS, MAX_SEARCH_QUERY_CHARS
from homodgcat.core.version import encode_version, parse_version
from homodgcat.query import models as qm
from homodgcat.web import models as wm

_MAX_SQLITE_INT = (1 << 63) - 1
_TRUE_TOKENS = frozenset({"1", "true", "yes", "on"})
_FALSE_TOKENS = frozenset({"0", "false", "no", "off", ""})
_EXACT_DECODER = msgspec.json.Decoder(qm.ExactExpr)
_DLG_KEYS = ("speaker_name", "talk_role_id", "collection_id", "chapter_id", "activity_id")

type RawQueryInput = Iterable[tuple[str, str]] | Mapping[str, str]


@cache
def _enum_table(tp: object) -> dict[str, str]:
    raw = tp.__value__ if isinstance(tp, TypeAliasType) else tp
    return {str(v).lower(): str(v) for v in get_args(raw)}


class KeyLookupParams(msgspec.Struct, frozen=True, gc=False):
    text_key: str
    locale: ct.Locale
    text_source: ct.TextSource | None = None
    channel: ct.Channel = "REL"
    scope: ct.TextScope = "latest"
    as_of_version: str | None = None
    secondary_locale: ct.Locale | None = None


class DecodedTextSearch(msgspec.Struct, frozen=True):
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
    scope: ct.TextScope
    as_of_version: str | None
    changelog: ct.ChangelogFilter | None
    text_sources: list[ct.TextSource]
    ref_kinds: list[ct.RefKind]
    first_seen_kind: ct.FirstSeenKind
    first_seen_min: str | None
    first_seen_max: str | None
    last_seen_min: str | None
    last_seen_max: str | None
    speaker_name: str | None
    talk_role_id: str | None
    collection_id: str | None
    chapter_id: int | None
    activity_id: int | None
    excel_filename: str | None


def _err(errors: list[str] | None, msg: str) -> None:
    if errors is not None:
        errors.append(msg)


def _lookup[T: str](
    raw: str | None, tp: object, label: str, errors: list[str] | None = None
) -> T | None:
    if raw is None or not (cleaned := raw.strip()):
        return None
    if (resolved := _enum_table(tp).get(cleaned.lower())) is None:
        return _err(errors, f"Invalid {label}: {raw!r}")
    return cast("T", resolved)


class Params:
    __slots__ = ("data", "errors", "strict")

    def __init__(self, raw: RawQueryInput, *, strict: bool = False) -> None:
        d: dict[str, list[str]] = {}
        for k, v in raw.items() if isinstance(raw, Mapping) else raw:
            d.setdefault(str(k), []).append(str(v))
        self.data, self.errors, self.strict = d, list[str](), strict

    @property
    def err(self) -> str | None:
        return self.errors[0] if self.errors else None

    def _e(self, err: bool | None) -> list[str] | None:
        return self.errors if (self.strict if err is None else err) else None

    def first(self, key: str) -> str | None:
        return vals[0] if (vals := self.data.get(key)) else None

    def text(self, key: str) -> str | None:
        return s if (raw := self.first(key)) is not None and (s := raw.strip()) else None

    def bounded(self, key: str, *, strip: bool = True, err: bool | None = None) -> str | None:
        s = self.text(key) if strip else self.first(key)
        if s is not None and len(s) > MAX_SEARCH_QUERY_CHARS:
            return _err(self._e(err), f"{key} cannot exceed {MAX_SEARCH_QUERY_CHARS} characters")
        return s

    def req(self, key: str, *, strip: bool = True) -> str:
        raw = "" if (v := self.first(key)) is None else (v.strip() if strip else v)
        if not raw.strip():
            self.errors.append(f"{key} must not be empty")
        elif len(raw) > MAX_SEARCH_QUERY_CHARS:
            self.errors.append(f"{key} cannot exceed {MAX_SEARCH_QUERY_CHARS} characters")
        return raw

    def flag(self, key: str, *, err: bool | None = None) -> bool:
        if (raw := self.first(key)) is None or (norm := raw.strip().lower()) in _FALSE_TOKENS:
            return False
        if norm in _TRUE_TOKENS:
            return True
        _err(self._e(err), f"Invalid boolean value for {key}: {raw!r}")
        return False

    def num(
        self, key: str, lo: int | None = None, hi: int | None = None, *, err: bool | None = None
    ) -> int | None:
        if (raw := self.first(key)) is None or not (s := raw.strip()):
            return None
        try:
            v = int(s)
        except ValueError:
            return _err(self._e(err), f"Invalid integer for {key}: {raw!r}")
        if lo is not None and v < lo:
            return _err(self._e(err), f"{key} must be >= {lo}")
        if hi is not None and v > hi:
            return _err(self._e(err), f"{key} must be <= {hi}")
        return v

    def choice[T: str](self, key: str, tp: object, default: T) -> T:
        return _lookup(self.first(key), tp, key) or default

    def opt[T: str](
        self, key: str, tp: object, label: str = "", *, err: bool | None = None
    ) -> T | None:
        return _lookup(self.first(key), tp, label or key, self._e(err))

    def multi[T: str](
        self, key: str, tp: object, label: str = "", *, err: bool | None = None
    ) -> list[T]:
        tbl, errs, out = _enum_table(tp), self._e(err), list[T]()
        toks = (p.strip() for raw in self.data.get(key, ()) for p in raw.split(",") if p.strip())
        for tok in toks:
            if (res := tbl.get(tok.lower())) is None:
                _err(errs, f"Invalid {label}: {tok!r}")
            elif (typed := cast("T", res)) not in out:
                out.append(typed)
        return out

    def page_limit(
        self, default_lim: int, max_lim: int, *, err: bool | None = None
    ) -> tuple[int, int]:
        lim = self.num("limit", 1, max_lim, err=err) or min(default_lim, max_lim)
        max_p = (_MAX_SQLITE_INT // lim) + 1 if lim > 0 else 1
        return (self.num("page", 1, max_p, err=err) or 1), lim

    def channel(self, *, has_beta: bool, has_rel: bool = True) -> ct.Channel:
        return _ch(self.data.get("channel"), has_beta, has_rel, self._e(None), False)

    def locale(self) -> ct.Locale:
        return parse_locale(self.first("locale"), self._e(None))

    def secondary(self, primary: ct.Locale) -> ct.Locale | None:
        return parse_secondary_locale(self.first("secondary"), primary, self._e(None))

    def ch_loc(self, *, has_beta: bool, has_rel: bool = True) -> _ChLocCtx:
        ch = _ch(self.data.get("channel"), has_beta, has_rel, None, True)
        return {"channel": ch, "locale": parse_locale(self.first("locale"))}

    def bilingual(self, *, has_beta: bool, has_rel: bool = True) -> _BilingualCtx:
        b = self.ch_loc(has_beta=has_beta, has_rel=has_rel)
        sec = parse_secondary_locale(self.first("secondary"), b["locale"])
        return {**b, "secondary_locale": sec}


def parse_q_value(params: Sequence[str]) -> float:
    for param in params:
        k, sep, v = param.partition("=")
        if sep and k.strip().lower() == "q":
            try:
                return max(0.0, min(1.0, float(v.strip())))
            except ValueError:
                return 0.0
    return 1.0


def _ch(
    raw: str | Sequence[str] | None, hb: bool, hr: bool, errs: list[str] | None, strict: bool
) -> ct.Channel:
    fb: ct.Channel = "REL" if hr else ("BETA" if hb else "REL")
    vals: Sequence[str] = () if raw is None else (raw,) if isinstance(raw, str) else raw
    resolved, err0 = None, (len(errs) if errs is not None else 0)
    for item in vals:
        if not (cleaned := item.strip()):
            continue
        ch: ct.Channel | None = _lookup(cleaned, ct.Channel, "")
        if ch is not None:
            avail = hb if ch == "BETA" else hr
            if avail or strict:
                resolved = resolved or (ch if avail else fb)
            else:
                ctx = "in this bundle" if ch == "BETA" else "in this context"
                _err(errs, f"{ch} channel is not available {ctx}")
        elif strict:
            s = cleaned if len(cleaned) <= 64 else f"{cleaned[:64]}…"
            msg = f"Channel not found: {s}"
            raise wm.PageNotFoundError(msg, reason="channel", requested_channel=s, channel=fb)
        else:
            _err(errs, f"Invalid channel: {item!r}")
    if resolved is not None:
        return resolved
    if errs is not None and len(errs) == err0 and not hr:
        errs.append("REL channel is not available in this context")
    return fb


def parse_channel(
    raw: str | Sequence[str] | None,
    *,
    has_beta: bool,
    has_rel: bool = True,
    errors: list[str] | None = None,
) -> ct.Channel:
    return _ch(raw, has_beta, has_rel, errors, False)


def parse_page_channel(
    raw: str | Sequence[str] | None, *, has_beta: bool, has_rel: bool = True
) -> ct.Channel:
    return _ch(raw, has_beta, has_rel, None, True)


def parse_optional_locale(raw: str | None) -> ct.Locale | None:
    return _lookup(raw, ct.Locale, "")


def parse_locale(raw: str | None, errors: list[str] | None = None) -> ct.Locale:
    return _lookup(raw, ct.Locale, "locale", errors) or "CHS"


def parse_secondary_locale(
    raw: str | None, primary: ct.Locale, errors: list[str] | None = None
) -> ct.Locale | None:
    if raw is None or (norm := raw.strip().lower()) in _FALSE_TOKENS:
        return None
    if norm in _TRUE_TOKENS:
        return "EN" if primary == "CHS" else "CHS"
    sec: ct.Locale | None = _lookup(raw, ct.Locale, "secondary locale", errors)
    if sec == primary:
        return _err(errors, f"Secondary locale must differ from primary locale ({primary})")
    return sec


def parse_collection_kind(
    raw: str | None, errors: list[str] | None = None
) -> ct.CollectionKind | None:
    return _lookup(raw, ct.CollectionKind, "collection kind", errors)


def _decode_exact_expr(raw: str | None, errors: list[str]) -> qm.ExactExpr | None:
    if raw is None or not raw.strip():
        return None
    if len(raw) > 16_384:
        return _err(errors, "Exact query cannot exceed 16384 characters")
    try:
        expr = _EXACT_DECODER.decode(raw.encode("utf-8"))
    except msgspec.DecodeError, msgspec.ValidationError:
        return _err(errors, "Invalid exact query structure in URL")
    leaves, nodes, max_n = 0, 0, MAX_EXACT_TERMS * 4

    def _walk(node: qm.ExactExpr, depth: int) -> str | None:
        nonlocal leaves, nodes
        if (nodes := nodes + 1) > max_n:
            return f"Exact query cannot exceed {max_n} nodes"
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
        return next((e for c in kids if (e := _walk(c, depth + 1)) is not None), None)

    return _err(errors, err) if (err := _walk(expr, 1)) is not None else expr


def _parse_shared_filters(
    p: Params, ch: ct.Channel, has_ch_dlg: bool, changelog_mode: bool, check_dlg: bool
) -> tuple[_SharedTextFilters, bool]:
    if changelog_mode:
        cl: ct.ChangelogFilter | None = p.choice("change", ct.ChangelogFilter, "all")
        scope: ct.TextScope = "latest"
        as_of: str | None = None
        ls_min: str | None = None
        ls_max: str | None = None
    else:
        cl = p.opt("change", ct.ChangelogFilter, "changelog filter") if p.strict else None
        raw_scope: ct.TextScope | None = p.opt("scope", ct.TextScope, "scope")
        scope = raw_scope if raw_scope is not None else ("all" if p.flag("history") else "latest")
        as_of = p.bounded("as_of", err=True)
        ls_min = p.bounded("ls_min") if p.strict else p.text("ls_min")
        ls_max = p.bounded("ls_max") if p.strict else p.text("ls_max")
    shared: _SharedTextFilters = {
        "scope": scope,
        "as_of_version": as_of,
        "changelog": cl,
        "text_sources": p.multi("sources", ct.TextSource, "text source"),
        "ref_kinds": p.multi("refs", ct.RefKind, "reference kind"),
        "first_seen_kind": p.opt("fs_kind", ct.FirstSeenKind, "first-seen kind") or "value",
        "first_seen_min": p.bounded("fs_min") if p.strict else p.text("fs_min"),
        "first_seen_max": p.bounded("fs_max") if p.strict else p.text("fs_max"),
        "last_seen_min": ls_min,
        "last_seen_max": ls_max,
        "speaker_name": p.bounded("speaker", err=True),
        "talk_role_id": p.bounded("role_id", err=True),
        "collection_id": p.bounded("collection", err=True),
        "chapter_id": p.num("chapter", 0, _MAX_SQLITE_INT, err=True),
        "activity_id": p.num("activity", 0, _MAX_SQLITE_INT, err=True),
        "excel_filename": p.bounded("excel", err=True),
    }
    has_dlg = any(shared[k] is not None for k in _DLG_KEYS)
    if check_dlg and not has_ch_dlg and (has_dlg or "dialogue" in shared["ref_kinds"]):
        p.errors.append(f"Dialogue filters are not available on the {ch} channel")
    if cl is not None and scope != "latest":
        p.errors.append("Cannot combine changelog with non-latest scope")
    return shared, has_dlg


def _validate_version_bounds(
    lo: str | None, hi: str | None, kind_label: str, err: list[str]
) -> None:
    vc: list[int | None] = []
    for val, lbl in ((lo, "minimum"), (hi, "maximum")):
        try:
            vc.append(None if val is None else encode_version(val))
        except ValueError:
            err.append(f"Invalid {lbl} {kind_label}version: {val!r}")
            vc.append(None)
    if vc[0] is not None and vc[1] is not None and vc[0] > vc[1]:
        err.append(f"Minimum {kind_label}version cannot be greater than maximum version")


def _validate_scope_params(
    shared: _SharedTextFilters,
    ch: ct.Channel,
    has_dlg: bool,
    err: list[str],
    *,
    is_key_mode: bool = False,
) -> None:
    scope, as_of = shared["scope"], shared["as_of_version"]
    if scope == "snapshot":
        if as_of is None:
            err.append("as_of is required when scope is 'snapshot'")
        else:
            try:
                pv = parse_version(as_of)
            except ValueError:
                err.append(f"Invalid snapshot version: {as_of!r}")
            else:
                if ch == "REL" and pv.channel == "BETA":
                    err.append(f"Version {as_of!r} is not available on the REL channel")
    elif as_of is not None:
        err.append("as_of can only be used when scope is 'snapshot'")
    if is_key_mode:
        return
    ls_min, ls_max = shared["last_seen_min"], shared["last_seen_max"]
    if ls_min is not None or ls_max is not None:
        if scope not in ("all", "removed"):
            err.append("Last-seen filters are only available when scope is 'all' or 'removed'")
        else:
            _validate_version_bounds(ls_min, ls_max, "last-seen ", err)
    has_live_ref = bool(shared["ref_kinds"]) or shared["excel_filename"] is not None or has_dlg
    if scope in ("snapshot", "removed") and has_live_ref:
        err.append(f"Reference filters are not available when scope is {scope!r}")


def decode_text_search(
    raw: RawQueryInput,
    *,
    has_beta: bool,
    limits: qm.QueryLimits,
    has_rel_dialogue: bool = True,
    has_beta_dialogue: bool = False,
    changelog_mode: bool = False,
) -> DecodedTextSearch:
    p = Params(raw)
    err, bi, mc = p.errors.append, p.bilingual(has_beta=has_beta), MAX_SEARCH_QUERY_CHARS
    ch, loc = bi["channel"], bi["locale"]
    mode: wm.SearchInputMode = p.choice("mode", wm.SearchInputMode, "fuzzy")
    if mode == "key" and changelog_mode:
        err("Key lookup is not available in Changelog view")
        mode = "fuzzy"
    q_raw, key_raw = p.first("q") or "", (p.first("key") or "").strip()
    op: qm.QueryOperator = p.choice("op", qm.QueryOperator, "and")
    exact_expr, cs = _decode_exact_expr(p.first("exact"), p.errors), p.flag("cs")
    has_ch_dlg = has_beta_dialogue if ch == "BETA" else has_rel_dialogue
    shared, has_dlg = _parse_shared_filters(p, ch, has_ch_dlg, changelog_mode, mode != "key")
    _validate_version_bounds(
        shared["first_seen_min"], shared["first_seen_max"], "first-seen ", p.errors
    )
    _validate_scope_params(shared, ch, has_dlg, p.errors, is_key_mode=mode == "key")
    sort: ct.SearchSort | None = p.opt("sort", ct.SearchSort)
    page, limit = p.page_limit(50, limits.max_search_limit or 100, err=True)
    offset, eff_limit = (page - 1) * limit, limit
    if (max_off := limits.max_search_offset) is not None:
        if offset >= max_off and (max_off > 0 or offset > 0):
            err(f"Page exceeds maximum browsable results ({max_off:,})")
        elif max_off > 0:
            eff_limit = min(limit, max_off - offset)
    tq: qm.TextQuery | None = None
    if mode == "fuzzy" and q_raw.strip():
        if len(q_raw) > mc:
            err(f"Search query cannot exceed {mc} characters")
        else:
            tq = qm.FuzzyQuery(text=q_raw, operator=op)
    elif mode == "exact" and exact_expr is not None:
        if cs and loc == "CHS":
            err("Case-sensitive exact search is only supported for EN")
        else:
            tq = qm.ExactQuery(expr=exact_expr, case_sensitive=cs)
    if sort == "relevance" and tq is None:
        sort = None
    ref_set, ex = set(shared["ref_kinds"]), shared["excel_filename"]
    if mode != "key":
        if ex is not None and has_dlg:
            err("Cannot combine Excel filename filter with dialogue filters")
        if ex is not None and ref_set and ref_set != {"excel"}:
            err("Excel filename filter can only be combined with Excel reference kind")
        if has_dlg and ref_set and ref_set != {"dialogue"}:
            err("Dialogue filters can only be combined with Dialogue reference kind")
        if shared["speaker_name"] is not None and shared["talk_role_id"] is not None:
            err("Cannot combine speaker name and talk role ID filters")
        if sum(shared[k] is not None for k in ("collection_id", "chapter_id", "activity_id")) > 1:
            err("Specify at most one of collection, chapter, or activity filter")
    elif len(key_raw) > mc:
        err(f"Text key cannot exceed {mc} characters")
    elif len(shared["text_sources"]) > 1:
        err("Key lookup accepts at most one text source filter")
    q_val, k_val = ("" if len(q_raw) > mc else q_raw), ("" if len(key_raw) > mc else key_raw)
    state = wm.TextSearchQueryState(
        **bi,
        **shared,
        mode=mode,
        q=q_val,
        operator=op,
        exact=exact_expr,
        case_sensitive=cs,
        key=k_val,
        sort=sort,
        page=page,
        limit=limit,
    )
    if p.errors:
        return DecodedTextSearch(state, error=p.errors[0])
    if mode == "key":
        srcs, sec = shared["text_sources"], bi["secondary_locale"]
        lk = KeyLookupParams(
            key_raw,
            loc,
            srcs[0] if srcs else None,
            ch,
            shared["scope"],
            shared["as_of_version"],
            sec,
        )
        return DecodedTextSearch(state, key_lookup=lk if key_raw else None)
    kl = 5 if (mkl := limits.max_search_key_limit) is None else min(5, mkl)
    req = qm.SearchRequest(
        **bi, **shared, query=tq, sort=sort, limit=eff_limit, offset=offset, key_limit=kl
    )
    return DecodedTextSearch(state, search_request=req)


def decode_doc_keys_request(
    raw: RawQueryInput,
    *,
    has_beta: bool,
    limits: qm.QueryLimits,
    has_rel_dialogue: bool = True,
    has_beta_dialogue: bool = False,
) -> qm.DocKeysRequest:
    p = Params(raw, strict=True)
    if (doc_id := p.num("doc_id", 0, _MAX_SQLITE_INT)) is None:
        raise ValueError(p.err or "doc_id is required")
    ch = p.channel(has_beta=has_beta)
    loc = p.locale() if p.first("locale") is not None else None
    sec = p.secondary(loc) if loc is not None else p.opt("secondary", ct.Locale, "secondary locale")
    raw_ck = p.text("change_kind")
    ck = "added" if raw_ck == "added" else "modified" if raw_ck == "modified" else None
    if raw_ck is not None and ck is None:
        p.errors.append(f"Invalid change_kind: {raw_ck!r}")
    old_id = p.num("old_doc_id", 0, _MAX_SQLITE_INT)
    has_ch_dlg = has_beta_dialogue if ch == "BETA" else has_rel_dialogue
    shared, has_dlg = _parse_shared_filters(p, ch, has_ch_dlg, False, True)
    _validate_scope_params(shared, ch, has_dlg, p.errors)
    max_lim = 100 if limits.max_doc_keys_limit is None else limits.max_doc_keys_limit
    max_dk = limits.max_doc_keys_offset
    lim_cap = min(20, max_lim, max_dk) if max_dk and max_dk > 0 else min(20, max_lim)
    lim = p.num("limit", 1, max_lim) or lim_cap
    off = p.num("offset", 0, _MAX_SQLITE_INT if max_dk is None else max(0, max_dk - 1)) or 0
    if max_dk and max_dk > 0 and not p.errors and off + lim > max_dk:
        p.errors.append(f"offset + limit cannot exceed {max_dk}")
    if p.errors:
        raise ValueError(p.errors[0])
    return qm.DocKeysRequest(
        **shared,
        doc_id=doc_id,
        locale=loc,
        channel=ch,
        change_kind=ck,
        old_doc_id=old_id,
        secondary_locale=sec,
        limit=lim,
        offset=off,
    )


def decode_dialogue_index(
    raw: RawQueryInput, *, limits: qm.QueryLimits, has_beta: bool = False, has_rel: bool = True
) -> wm.DialogueIndexQueryState:
    p = Params(raw)
    tab: wm.DialogueTab = p.choice("tab", wm.DialogueTab, "chapters")
    page, limit = p.page_limit(50, limits.max_collection_limit or 50)
    qv = p.choice("view", wm.DialogueQuestsView, "quests") if tab == "quests" else "quests"
    sub = p.opt("sub", wm.DialogueModeSub) if tab == "modes" else None
    return wm.DialogueIndexQueryState(
        **p.ch_loc(has_beta=has_beta, has_rel=has_rel),
        tab=tab,
        sub=sub,
        quests_view=qv,
        quest_family=p.opt("family", ct.QuestFamily),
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
    p = Params(raw)
    max_rad = 25 if limits.max_pool_radius is None else limits.max_pool_radius
    rad = p.num("radius", 0, max_rad)
    page, limit = p.page_limit(50, limits.max_collection_limit or 50)
    st = wm.DialogueCollectionQueryState(
        **p.bilingual(has_beta=has_beta, has_rel=has_rel),
        view=p.choice("view", wm.DialogueCollectionView, "conversations"),
        changes=p.flag("changes"),
        speaker=p.bounded("speaker", err=True),
        cue=p.bounded("cue", err=True),
        conv=p.bounded("conv", err=True),
        node=p.num("node", 0, _MAX_SQLITE_INT),
        radius=min(25, max_rad) if rad is None else rad,
        page=page,
        limit=limit,
    )
    return st, p.err


def decode_dialogue_changelog(
    raw: RawQueryInput, *, has_beta: bool = False, has_rel: bool = True
) -> wm.DialogueChangelogQueryState:
    p = Params(raw)
    kind: ct.CollectionKind | None = p.opt("kind", ct.CollectionKind)
    allow_q = kind is None or kind == "quest"
    return wm.DialogueChangelogQueryState(
        **p.ch_loc(has_beta=has_beta, has_rel=has_rel),
        view=p.choice("view", wm.DialogueChangelogSubView, "collections"),
        kind=kind,
        quest_family=p.opt("family", ct.QuestFamily) if allow_q else None,
        quest_tag=p.bounded("tag") if allow_q else None,
    )


def decode_excel_index(raw: RawQueryInput, *, has_beta: bool) -> wm.ExcelIndexQueryState:
    p = Params(raw)
    return wm.ExcelIndexQueryState(**p.ch_loc(has_beta=has_beta), q=p.bounded("q") or "")


def decode_excel_file(
    raw: RawQueryInput, *, has_beta: bool
) -> tuple[wm.ExcelFileQueryState, str | None]:
    p = Params(raw)
    view: wm.ExcelViewMode = p.choice("view", wm.ExcelViewMode, "records")
    q = p.bounded("q", strip=view != "json", err=True) or ""
    record: str | None = None
    if (raw_rec := p.bounded("record", err=True)) is not None:
        if (stripped := raw_rec.removeprefix("#").strip()).startswith("#"):
            p.errors.append(f"Invalid record ID: {raw_rec!r}")
        elif stripped:
            record = stripped
    page, limit = p.page_limit(25, 50)
    st = wm.ExcelFileQueryState(
        **p.bilingual(has_beta=has_beta),
        view=view,
        q=q,
        cs=p.flag("cs"),
        regex=p.flag("regex"),
        line=p.num("line", 1, _MAX_SQLITE_INT),
        record=record,
        page=page,
        limit=limit,
    )
    return st, p.err


def decode_excel_diff(
    raw: RawQueryInput, *, has_beta: bool
) -> tuple[wm.ExcelDiffQueryState, str | None]:
    p = Params(raw)
    page, limit = p.page_limit(50, 100)
    st = wm.ExcelDiffQueryState(
        **p.bilingual(has_beta=has_beta),
        kind=p.opt("kind", ct.ExcelChangeKind),
        field=p.bounded("field", err=True),
        q=p.bounded("q", err=True) or "",
        page=page,
        limit=limit,
    )
    return st, p.err


def decode_excel_changelog(raw: RawQueryInput, *, has_beta: bool) -> wm.ExcelChangelogQueryState:
    return wm.ExcelChangelogQueryState(**Params(raw).ch_loc(has_beta=has_beta))
