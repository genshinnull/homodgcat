from __future__ import annotations

import itertools
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import cast

from homodgcat.core.types import Channel
from homodgcat.schemas import helpers
from homodgcat.schemas import models as schema_models

_CAMEL_1 = re.compile(r"(.)([A-Z][a-z]+)")
_CAMEL_2 = re.compile(r"([a-z0-9])([A-Z])")
_DICT_GET = dict.get
_REPEAT = itertools.repeat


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
) -> tuple[str, schema_models.FieldDiagnostic]:
    def _diag(
        raw_key: str, tier: schema_models.ResolutionTier, detail: str
    ) -> tuple[str, schema_models.FieldDiagnostic]:
        return raw_key, schema_models.FieldDiagnostic(
            source=table_path,
            canonical_field=canonical_field,
            raw_key=raw_key,
            tier=tier,
            detail=detail,
        )

    parent_prefix = canonical_field.rpartition(".")[0]
    used = {
        raw for canon, raw in resolved_so_far.items() if canon.rpartition(".")[0] == parent_prefix
    }
    if not (candidates := [cand for cand in tier1_candidates if cand not in used]):
        raise schema_models.SchemaResolutionError(
            f"Failed to resolve {table_path}.{canonical_field}: "
            f"0 Tier 1 candidates ({detail_note or 'no matching column'})"
        )
    if len(candidates) == 1:
        return _diag(candidates[0], "tier1", detail_note or "unique structural candidate")
    tier3_winner, tier3_detail = tier3_disambiguate(
        canonical_field=canonical_field, candidates=candidates, channel=channel
    )
    if tier3_winner is not None:
        return _diag(tier3_winner, "tier3", tier3_detail)
    raise schema_models.SchemaResolutionError(
        f"Ambiguous resolution for {table_path}.{canonical_field}: "
        f"{len(candidates)} candidates remain {candidates!r}"
    )


def dominant_leader(
    scored: Sequence[tuple[str, float]], factor: float, *, require_positive_second: bool = False
) -> list[str]:
    if (
        len(scored) >= 2
        and (not require_positive_second or scored[1][1] > 0)
        and scored[0][1] >= scored[1][1] * factor
    ):
        return [scored[0][0]]
    return [key for key, _ in scored]


def split_pair_by_ratio(
    scored_desc: Sequence[tuple[str, float]], factor: float, *, require_positive: bool = False
) -> tuple[list[str], list[str]]:
    if (
        len(scored_desc) == 2
        and (not require_positive or (scored_desc[0][1] > 0 and scored_desc[1][1] > 0))
        and scored_desc[0][1] >= scored_desc[1][1] * factor
    ):
        return [scored_desc[0][0]], [scored_desc[1][0]]
    all_keys = [key for key, _ in scored_desc]
    return all_keys, all_keys


@dataclass(slots=True)
class ResolverEnv:
    cache: helpers.SnapshotDataCache
    textmap_keys: set[int]
    textmap_lengths: helpers.TextMapLengths
    channel: Channel
    cfg: schema_models.ResolverConfig
    sources_out: dict[str, schema_models.SourceFieldMapping] = field(default_factory=dict)
    diagnostics: list[schema_models.FieldDiagnostic] = field(default_factory=list)

    def scope(
        self,
        source: str,
        rows: Sequence[Mapping[str, object]],
        *,
        required_element_keys: tuple[str, ...] = (),
    ) -> SourceScope:
        return SourceScope(self, source, rows, {}, required_element_keys=required_element_keys)

    def excel(self, table_path: str) -> SourceScope:
        return self.scope(table_path, self.cache.excel_rows(table_path))

    def binoutput(
        self, source_group: str, *, max_files: int | None = None
    ) -> tuple[SourceScope, str]:
        docs = self.cache.binoutput_group_values(source_group, max_files=max_files)
        dom_docs, dom_key = helpers.select_dominant_binoutput_docs(docs)
        required_element_keys = helpers.detect_required_element_keys(dom_docs, dom_key)
        if required_element_keys:
            dom_docs = [
                doc
                for doc in dom_docs
                if helpers.doc_matches_required_element_keys(doc, dom_key, required_element_keys)
            ]
        return self.scope(
            source_group, dom_docs, required_element_keys=required_element_keys
        ), dom_key

    def finish(self, scope: SourceScope, order: Sequence[str] | None = None) -> None:
        fields = (
            {key: scope.resolved[key] for key in order}
            if order is not None
            else dict(scope.resolved)
        )
        self.sources_out[scope.source_path] = schema_models.SourceFieldMapping(
            fields=fields,
            required_element_keys=scope.required_element_keys,
        )


class SourceScope:
    __slots__ = (
        "cfg",
        "env",
        "profile",
        "required_element_keys",
        "resolved",
        "rows",
        "source_path",
    )

    def __init__(
        self,
        env: ResolverEnv,
        source_path: str,
        rows: Sequence[Mapping[str, object]],
        resolved: dict[str, str],
        *,
        required_element_keys: tuple[str, ...] = (),
    ) -> None:
        self.env, self.cfg, self.source_path = env, env.cfg, source_path
        self.rows, self.resolved, self.profile = rows, resolved, env.cache.source_profile(rows)
        env.cache.record_source_rows(source_path, rows)
        self.required_element_keys = required_element_keys

    def with_rows(self, rows: Sequence[Mapping[str, object]]) -> SourceScope:
        return SourceScope(
            self.env,
            self.source_path,
            rows,
            self.resolved,
            required_element_keys=self.required_element_keys,
        )

    def nested(
        self, raw_key: str, *, precomputed: Mapping[str, list[dict[str, object]]] | None = None
    ) -> SourceScope:
        nested_rows = self.env.cache.nested_rows(
            self.rows,
            raw_key,
            kind_mask=self.profile.kind_masks.get(raw_key, 0),
            precomputed=precomputed[raw_key]
            if precomputed is not None and raw_key in precomputed
            else None,
        )
        return self.with_rows(nested_rows)

    def resolve(self, field_name: str, candidates: Sequence[str], detail: str = "") -> str:
        raw_key, diag = finalize_field(
            table_path=self.source_path,
            canonical_field=field_name,
            tier1_candidates=candidates,
            resolved_so_far=self.resolved,
            channel=self.env.channel,
            detail_note=detail,
        )
        self.resolved[field_name] = raw_key
        self.env.diagnostics.append(diag)
        return raw_key

    def unique_id_cands(self, *, exclude: set[str] | None = None) -> list[str]:
        total = len(self.rows)
        if not total:
            return []
        min_cov = self.cfg.min_id_coverage
        _type, _int = type, int
        is_dict_rows = _type(self.rows[0]) is dict
        matches: list[str] = []
        if is_dict_rows:
            dict_rows = cast("Sequence[dict[str, object]]", self.rows)
            for key in self.profile.keys_of_kind("int"):
                if exclude and key in exclude:
                    continue
                vals = list(map(_DICT_GET, dict_rows, _REPEAT(key), strict=False))
                missing = vals.count(None)
                present = total - missing
                if present == 0 or (present / total) < min_cov:
                    continue
                uniq: set[object] = set(vals)
                if missing:
                    uniq.discard(None)
                if len(uniq) == present and min(cast("Iterable[int]", uniq)) > 0:
                    matches.append(key)
            return matches
        for key in self.profile.keys_of_kind("int"):
            if exclude and key in exclude:
                continue
            seen: set[int] = set()
            seen_add = seen.add
            valid = True
            missing = 0
            for row in self.rows:
                val = row.get(key)
                if val is None:
                    missing += 1
                    if (total - missing) / total < min_cov:
                        valid = False
                        break
                    continue
                if _type(val) is _int or helpers.is_strict_int(val):
                    int_val = val
                else:
                    valid = False
                    break
                if int_val <= 0 or int_val in seen:
                    valid = False
                    break
                seen_add(int_val)
            if valid and seen and (len(seen) / total) >= min_cov:
                matches.append(key)
        return matches

    def unique_id(self, field_name: str = "id", *, exclude: set[str] | None = None) -> str:
        return self.resolve(
            field_name, self.unique_id_cands(exclude=exclude), "unique positive int primary key"
        )

    def pos_int_cands(
        self, *, min_coverage: float = 0.0, exclude: set[str] | None = None
    ) -> list[str]:
        total = len(self.rows)
        if not total:
            return []
        _type, _int = type, int
        rows = self.rows
        matches: list[str] = []
        if _type(rows[0]) is dict:
            dict_rows = cast("Sequence[dict[str, object]]", rows)
            if min_coverage <= 0.0:
                for key in self.profile.keys_of_kind("int"):
                    if exclude and key in exclude:
                        continue
                    nz = cast(
                        "list[int]",
                        list(filter(None, map(_DICT_GET, dict_rows, _REPEAT(key), strict=False))),
                    )
                    if nz and max(nz) > 0:
                        matches.append(key)
                return matches
            for key in self.profile.keys_of_kind("int"):
                if exclude and key in exclude:
                    continue
                nz = cast(
                    "list[int]",
                    list(filter(None, map(_DICT_GET, dict_rows, _REPEAT(key), strict=False))),
                )
                if not nz or (len(nz) / total) < min_coverage:
                    continue
                if min(nz) > 0 or (sum(1 for val in nz if val > 0) / total) >= min_coverage:
                    matches.append(key)
            return matches
        if min_coverage <= 0.0:
            for key in self.profile.keys_of_kind("int"):
                if exclude and key in exclude:
                    continue
                for row in rows:
                    if (
                        (val := row.get(key))
                        and (_type(val) is _int or helpers.is_strict_int(val))
                        and val > 0
                    ):
                        matches.append(key)
                        break
            return matches
        for key in self.profile.keys_of_kind("int"):
            if exclude and key in exclude:
                continue
            hits = 0
            misses = 0
            for row in rows:
                if (
                    (val := row.get(key))
                    and (_type(val) is _int or helpers.is_strict_int(val))
                    and val > 0
                ):
                    hits += 1
                    if hits / total >= min_coverage:
                        matches.append(key)
                        break
                else:
                    misses += 1
                    if (total - misses) / total < min_coverage:
                        break
        return matches

    def tm_ranked(self, *, min_rate: float | None = None) -> list[tuple[str, float]]:
        threshold = self.cfg.min_textmap_hit_rate if min_rate is None else min_rate
        scored = [
            (key, float(stats[1]))
            for key in self.profile.keys_of_kind("int")
            if (
                stats := helpers.int_hit_stats(
                    self.rows,
                    key,
                    self.env.textmap_keys,
                    positive_only=False,
                    strict_int=True,
                )
            )[1]
            >= self.cfg.min_textmap_matches
            and stats[2] >= threshold
        ]
        scored.sort(key=lambda item: item[1], reverse=True)
        return scored

    def tm_cands(self, *, min_rate: float | None = None) -> list[str]:
        return [key for key, _ in self.tm_ranked(min_rate=min_rate)]

    def fk_cands(
        self,
        target_ids: set[int],
        *,
        is_list: bool = False,
        divisor: int = 1,
        exclude: set[str] | None = None,
        min_rate: float | None = None,
        min_matches: int = 1,
    ) -> list[str]:
        threshold = self.cfg.min_fk_join_rate if min_rate is None else min_rate
        kind: schema_models.FieldKind = "int_list" if is_list else "int"
        return [
            key
            for key in self.profile.keys_of_kind(kind)
            if (not exclude or key not in exclude)
            and (
                stats := (
                    helpers.int_list_fk_stats(self.rows, key, target_ids, strict_int_list=True)
                    if is_list
                    else helpers.int_hit_stats(
                        self.rows, key, target_ids, divisor=divisor, strict_int=True
                    )
                )
            )[1]
            >= min_matches
            and stats[2] >= threshold
        ]

    def fk(
        self,
        field_name: str,
        target_ids: set[int],
        *,
        is_list: bool = False,
        divisor: int = 1,
        exclude: set[str] | None = None,
        min_rate: float | None = None,
        min_matches: int = 1,
    ) -> str:
        candidates = self.fk_cands(
            target_ids,
            is_list=is_list,
            divisor=divisor,
            exclude=exclude,
            min_rate=min_rate,
            min_matches=min_matches,
        )
        return self.resolve(field_name, candidates, "int_list FK" if is_list else "int FK")

    def str_prefix_cands(self, prefix: str) -> list[str]:
        return helpers.keys_with_prefix(self.rows, self.profile.keys_of_kind("str"), prefix)

    def str_prefix(self, field_name: str, prefix: str) -> str:
        return self.resolve(field_name, self.str_prefix_cands(prefix), f"{prefix}* enum")

    def find_nested_by_prefix(
        self, kind: schema_models.FieldKind, prefix: str
    ) -> tuple[list[str], dict[str, list[dict[str, object]]]]:
        kind_masks = self.profile.kind_masks
        rows_by_key: dict[str, list[dict[str, object]]] = {}
        _type, _str = type, str
        for key in self.profile.keys_of_kind(kind):
            nested_rows = self.env.cache.nested_rows(
                self.rows, key, kind_mask=kind_masks.get(key, 0)
            )
            if not nested_rows:
                continue
            has_any = False
            for row in nested_rows:
                for val in row.values():
                    if (_type(val) is _str or isinstance(val, _str)) and val.startswith(prefix):
                        has_any = True
                        break
                if has_any:
                    break
            if has_any and self.with_rows(nested_rows).str_prefix_cands(prefix):
                rows_by_key[key] = nested_rows
        return list(rows_by_key), rows_by_key
