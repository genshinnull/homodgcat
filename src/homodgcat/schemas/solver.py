from __future__ import annotations

import operator
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, TypedDict, Unpack, cast

from homodgcat.core.types import Channel
from homodgcat.schemas import helpers as hp
from homodgcat.schemas import models as sm
from homodgcat.schemas.helpers import Doc, Rows

_CAMEL_1, _CAMEL_2 = re.compile(r"(.)([A-Z][a-z]+)"), re.compile(r"([a-z0-9])([A-Z])")
type FkRank = Literal["hits", "strict", "non_empty"]
type _Rank = Literal["dominant", "strict"] | None


class FkOpts(TypedDict, total=False):
    lst: bool
    div: int
    ex: set[str] | None
    rate: float | None
    n: int
    rank: FkRank | None
    factor: float
    pos2: bool
    filt: Callable[[str], bool] | None


def tier3_disambiguate(
    *, canonical_field: str, candidates: Sequence[str], channel: Channel
) -> tuple[str | None, str]:
    leaf = canonical_field.rpartition(".")[2]
    if leaf in candidates:
        return leaf, "exact canonical key"
    if channel == "BETA":
        snake = _CAMEL_2.sub(r"\1_\2", _CAMEL_1.sub(r"\1_\2", leaf)).lower()
        if snake != leaf and snake in candidates:
            return snake, f"beta snake_case key ({snake})"
    return None, ""


def finalize_field(
    *,
    table_path: str,
    canonical_field: str,
    tier1_candidates: Sequence[str],
    resolved_so_far: dict[str, str],
    channel: Channel,
    detail_note: str = "",
) -> tuple[str, sm.FieldDiagnostic]:
    pfx = canonical_field.rpartition(".")[0]
    used = {raw for c, raw in resolved_so_far.items() if c.rpartition(".")[0] == pfx}
    if not (cands := [c for c in tier1_candidates if c not in used]):
        raise sm.SchemaResolutionError(
            f"Failed to resolve {table_path}.{canonical_field}: 0 Tier 1 candidates"
        )
    if len(cands) == 1:
        raw, tier, detail = cands[0], "tier1", detail_note or "unique structural candidate"
    else:
        t3_k, t3_d = tier3_disambiguate(
            canonical_field=canonical_field, candidates=cands, channel=channel
        )
        if not t3_k:
            raise sm.SchemaResolutionError(
                f"Ambiguous resolution for {table_path}.{canonical_field}: {cands!r}"
            )
        raw, tier, detail = t3_k, "tier3", t3_d
    t = cast("sm.ResolutionTier", tier)
    return raw, sm.FieldDiagnostic(
        source=table_path, canonical_field=canonical_field, raw_key=raw, tier=t, detail=detail
    )


def dominant_leader(
    pairs: Iterable[tuple[str, float]],
    factor: float = 2.0,
    *,
    pos2: bool = False,
    strict: bool = False,
) -> list[str]:
    sc = sorted(pairs, key=lambda x: (-x[1], x[0]))
    if strict:
        return [k for k, v in sc if v == sc[0][1]] if sc else []
    if len(sc) >= 2 and (not pos2 or sc[1][1] > 0) and sc[0][1] >= sc[1][1] * factor:
        return [sc[0][0]]
    return [k for k, _ in sc]


def shortest_leader(asc: Sequence[tuple[str, float]], factor: float) -> list[str]:
    if len(asc) >= 2 and asc[0][1] > 0 and asc[1][1] >= asc[0][1] * factor:
        return [asc[0][0]]
    return [k for k, _ in asc]


def split_pair_by_ratio(
    desc: Sequence[tuple[str, float]], factor: float
) -> tuple[list[str], list[str]]:
    if len(desc) == 2 and desc[1][1] > 0 and desc[0][1] >= desc[1][1] * factor:
        return [desc[0][0]], [desc[1][0]]
    keys = [k for k, _ in desc]
    return keys, keys


@dataclass(slots=True)
class ResolverEnv:
    cache: hp.SnapshotDataCache
    textmap_keys: set[int]
    textmap_lengths: hp.TextMapLengths
    channel: Channel
    cfg: sm.ResolverConfig
    sources_out: dict[str, sm.SourceFieldMapping] = field(default_factory=dict)
    diagnostics: list[sm.FieldDiagnostic] = field(default_factory=list)

    def scope(self, source: str, rows: Rows, *, req_keys: tuple[str, ...] = ()) -> SourceScope:
        return SourceScope(self, source, rows, {}, req_keys)

    def excel(self, table_path: str) -> SourceScope:
        return self.scope(table_path, self.cache.excel_rows(table_path))

    def binoutput(self, group: str, *, max_files: int | None = None) -> tuple[SourceScope, str]:
        docs = self.cache.binoutput_group_values(group, max_files=max_files)
        dom, dk = hp.select_dominant_binoutput_docs(docs)
        if req := hp.detect_required_element_keys(dom, dk):
            dom = [d for d in dom if hp.doc_matches_required_element_keys(d, dk, req)]
        return self.scope(group, dom, req_keys=req), dk

    def finish(self, s: SourceScope, *, ordered: bool = False) -> None:
        ks = sm.ALL_SCHEMA_SOURCES[s.source_path]
        fields = {k: s.resolved[k] for k in ks} if ordered else dict(s.resolved)
        self.sources_out[s.source_path] = sm.SourceFieldMapping(fields, s.required_element_keys)


@dataclass(slots=True)
class SourceScope:
    env: ResolverEnv
    source_path: str
    rows: Rows
    resolved: dict[str, str]
    required_element_keys: tuple[str, ...] = ()
    cfg: sm.ResolverConfig = field(init=False)
    profile: hp.SourceProfile = field(init=False)

    def __post_init__(self) -> None:
        self.cfg, self.profile = self.env.cfg, self.env.cache.source_profile(self.rows)
        self.env.cache.record_source_rows(self.source_path, self.rows)

    def with_rows(self, rows: Rows) -> SourceScope:
        return SourceScope(
            self.env, self.source_path, rows, self.resolved, self.required_element_keys
        )

    def keys(self, kind: sm.FieldKind) -> tuple[str, ...]:
        return self.profile.keys_of_kind(kind)

    def ids(self, raw_key: str, *, pos: bool = False) -> set[int]:
        return hp.collect_int_ids(self.rows, raw_key, positive_only=pos)

    def nested(self, raw_key: str, pre: Mapping[str, list[Doc]] | None = None) -> SourceScope:
        pc = pre.get(raw_key) if pre else None
        return self.with_rows(self.env.cache.nested_rows(self.rows, raw_key, precomputed=pc))

    def enter(
        self, field_name: str, cands: Sequence[str], pre: Mapping[str, list[Doc]] | None = None
    ) -> SourceScope:
        return self.nested(self.resolve(field_name, cands), pre)

    def resolve(self, field_name: str, candidates: Sequence[str]) -> str:
        raw, diag = finalize_field(
            table_path=self.source_path,
            canonical_field=field_name,
            tier1_candidates=candidates,
            resolved_so_far=self.resolved,
            channel=self.env.channel,
        )
        self.resolved[field_name] = raw
        self.env.diagnostics.append(diag)
        return raw

    def opt(self, field_name: str, candidates: Sequence[str]) -> str | None:
        return self.resolve(field_name, candidates) if candidates else None

    def unique_id_cands(self, *, ex: set[str] | None = None) -> list[str]:
        if not (tot := len(self.rows)):
            return []
        out: list[str] = []
        for k in self.keys("int"):
            if ex and k in ex:
                continue
            vals = list(hp.col_vals(self.rows, k))
            present = tot - (missing := vals.count(None))
            if present and present / tot >= self.cfg.min_id_coverage:
                uniq: set[object] = set(vals)
                if missing:
                    uniq.discard(None)
                if len(uniq) == present and min(cast("Iterable[int]", uniq)) > 0:
                    out.append(k)
        return out

    def unique_id(self, field_name: str = "id", *, ex: set[str] | None = None) -> str:
        return self.resolve(field_name, self.unique_id_cands(ex=ex))

    def pos_ints(self, cov: float = 0.0, *, ex: set[str] | None = None) -> list[str]:
        if not (tot := len(self.rows)):
            return []
        out: list[str] = []
        for k in self.keys("int"):
            if ex and k in ex:
                continue
            if not (nz := list(cast("Iterable[int]", filter(None, hp.col_vals(self.rows, k))))):
                continue
            if (
                max(nz) > 0
                if cov <= 0.0
                else (len(nz) / tot >= cov and (min(nz) > 0 or sum(v > 0 for v in nz) / tot >= cov))
            ):
                out.append(k)
        return out

    def rank_unique(self, cands: Sequence[str]) -> list[str]:
        if len(cands) <= 1:
            return list(cands)
        return dominant_leader((k, float(len(self.ids(k, pos=True)))) for k in cands)

    def tm_stats(self, rate: float | None = None) -> list[tuple[str, float, float]]:
        thr, tm = self.cfg.min_textmap_hit_rate if rate is None else rate, self.env.textmap_keys
        res = [
            (k, float(st[1]), st[2])
            for k in self.keys("int")
            if (st := hp.int_hit_stats(self.rows, k, tm, positive_only=False, strict_int=True))[1]
            >= self.cfg.min_textmap_matches
            and st[2] >= thr
        ]
        res.sort(key=lambda x: x[1], reverse=True)
        return res

    def tm_cands(self, rate: float | None = None) -> list[str]:
        return [k for k, _, _ in self.tm_stats(rate)]

    def tm_high(self, ranked: Sequence[tuple[str, float, float]]) -> list[str]:
        cut = (ranked[0][1] if ranked else 0.0) * 0.5
        return [k for k, h, _ in ranked if h >= cut] or [k for k, _, _ in ranked]

    def tm_len_desc(self, keys: Sequence[str]) -> list[tuple[str, float]]:
        al, tl = hp.textmap_avg_length, self.env.textmap_lengths
        return sorted(((k, al(self.rows, k, tl)) for k in keys), key=lambda x: (-x[1], x[0]))

    def tm_top_by_rate(self, rate: float | None = None) -> list[tuple[str, float]]:
        al, tl = hp.textmap_avg_length, self.env.textmap_lengths
        scored = [(k, r, al(self.rows, k, tl)) for k, _, r in self.tm_stats(rate)]
        cut = max(0.90, max((r for _, r, _ in scored), default=0.0) - 0.05)
        top = sorted(
            [x for x in scored if x[1] >= cut] or scored,
            key=lambda x: (x[2] if x[2] > 0 else float("inf"), x[0]),
        )
        return [(k, ln) for k, _, ln in top]

    def fk_cands(self, targets: set[int], **kw: Unpack[FkOpts]) -> list[str]:
        if not targets:
            return []
        lst, div, ex = kw.get("lst", False), kw.get("div", 1), kw.get("ex")
        rate, n, rank = kw.get("rate"), kw.get("n", 1), kw.get("rank")
        factor, pos2, filt = kw.get("factor", 2.0), kw.get("pos2", False), kw.get("filt")
        thr, s_idx = (
            self.cfg.min_fk_join_rate if rate is None else rate,
            0 if rank == "non_empty" else 1,
        )
        out: list[tuple[str, float]] = []
        for k in self.keys("int_list" if lst else "int"):
            if (ex and k in ex) or (filt is not None and not filt(k)):
                continue
            st = (
                hp.int_list_fk_stats(self.rows, k, targets, strict_int_list=True)
                if lst
                else hp.int_hit_stats(self.rows, k, targets, divisor=div, strict_int=True)
            )
            if st[1] >= n and st[2] >= thr:
                out.append((k, float(st[s_idx])))
        if rank is None:
            return [k for k, _ in out]
        return dominant_leader(out, factor, pos2=pos2, strict=rank in ("strict", "non_empty"))

    def fk(self, field_name: str, targets: set[int], **kw: Unpack[FkOpts]) -> str:
        return self.resolve(field_name, self.fk_cands(targets, **kw))

    def fk_opt(self, field_name: str, targets: set[int], **kw: Unpack[FkOpts]) -> str | None:
        return self.opt(field_name, self.fk_cands(targets, **kw))

    def pfx_cands(self, prefix: str) -> list[str]:
        return self.str_match(operator.methodcaller("startswith", prefix))

    def pfx(self, field_name: str, prefix: str) -> str:
        return self.resolve(field_name, self.pfx_cands(prefix))

    def str_match(self, pred: Callable[[str], bool], *, rank: _Rank = None) -> list[str]:
        ks = self.keys("str")
        if rank is None:
            return [k for k in ks if any(map(pred, hp.str_vals(self.rows, k)))]
        scored = [(k, float(h)) for k in ks if (h := sum(map(pred, hp.str_vals(self.rows, k)))) > 0]
        return dominant_leader(scored, strict=rank == "strict")

    def str_opt(
        self, field_name: str, pred: Callable[[str], bool], *, rank: _Rank = None
    ) -> str | None:
        return self.opt(field_name, self.str_match(pred, rank=rank))

    def nested_matching(
        self, kind: sm.FieldKind, scorer: Callable[[list[Doc]], float], *, rank: _Rank = None
    ) -> tuple[list[str], dict[str, list[Doc]]]:
        by_key, scored = dict[str, list[Doc]](), list[tuple[str, float]]()
        for k in self.keys(kind):
            if (nr := self.env.cache.nested_rows(self.rows, k)) and (sc := scorer(nr)) > 0:
                by_key[k] = nr
                scored.append((k, sc))
        res = list(by_key) if rank is None else dominant_leader(scored, strict=rank == "strict")
        return res, by_key

    def find_nested_by_prefix(
        self, kind: sm.FieldKind, prefix: str
    ) -> tuple[list[str], dict[str, list[Doc]]]:
        def _sc(nr: list[Doc]) -> float:
            ok = any(isinstance(v, str) and v.startswith(prefix) for r in nr for v in r.values())
            return float(len(nr)) if ok and self.with_rows(nr).pfx_cands(prefix) else 0.0

        return self.nested_matching(kind, _sc)

    def resolve_cond(
        self,
        field_name: str,
        prefix: str,
        param_kind: sm.FieldKind,
        *,
        comb: str | None = None,
        highest: bool = False,
        opt: bool = False,
    ) -> None:
        cands, by_key = self.find_nested_by_prefix("dict_list", prefix)
        if not cands and opt:
            return
        if highest and len(cands) > 1:
            cands = dominant_leader(((k, float(len(by_key[k]))) for k in cands), strict=True)
        cs = self.enter(field_name, cands, by_key)
        if comb is not None and (not opt or self.pfx_cands("LOGIC_")):
            self.pfx(comb, "LOGIC_")
        cs.pfx(f"{field_name}.type", prefix)
        cs.resolve(f"{field_name}.param", cs.keys(param_kind))
