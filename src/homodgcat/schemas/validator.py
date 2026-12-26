from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from homodgcat.core.types import QUEST_FAMILIES, is_ascii_int
from homodgcat.schemas import helpers
from homodgcat.schemas import models as schema_models
from homodgcat.sources.timeline import Snapshot

_ANECDOTE_COND_TYPE = "QUEST_COND_ANECDOTE_STATE_EQUALS"
_CODEX_GENDER_ITEM_TYPE = "SingleDialogGender"
_CODEX_SPEAKER_TEXT_TYPES: frozenset[str] = frozenset({"SpeakerPlayer", "SpeakerKnown"})
_INTERACTION_OTHER_DIALOG_TYPES: frozenset[str] = frozenset(
    {"BLACK_SCREEN", "SIMPLE_BLACK_SCREEN", "SPEECH_BUBBLE"}
)
_STORY_NARRATOR_PREFIX = "STORY_NARRATOR_TYPE_"


def validate_source_fields(
    source_path: str,
    rows: Sequence[Mapping[str, object]],
    field_map: Mapping[str, str],
    *,
    required_fields: Sequence[str],
    field_kinds: Mapping[tuple[str, str], schema_models.FieldKind],
    optional_fields: Sequence[str] = (),
    cache: helpers.SnapshotDataCache | None = None,
    nested_cache: dict[str, Sequence[Mapping[str, object]]] | None = None,
) -> tuple[list[schema_models.FieldDiagnostic], list[str]]:
    diagnostics, errors, seen_raw = (
        list[schema_models.FieldDiagnostic](),
        list[str](),
        dict[tuple[str, str], str](),
    )
    local_nested = nested_cache if nested_cache is not None else {}
    local_nested[""] = rows
    declared_fields = set(required_fields) | set(optional_fields)

    pending_events: list[tuple[str, str, str, schema_models.FieldKind | None]] = []
    checks_by_prefix: dict[str, list[tuple[int, str, schema_models.FieldKind]]] = {}
    prefix_order: list[str] = []

    for canon, is_required in (
        *((field_name, True) for field_name in required_fields),
        *((field_name, False) for field_name in optional_fields),
    ):
        if not (raw_key := field_map.get(canon)):
            if is_required:
                pending_events.append(
                    ("err", f"Missing mapping for {source_path}.{canon}", "", None)
                )
            elif raw_key is not None:
                pending_events.append(
                    (
                        "err",
                        (
                            f"Empty raw key mapping for optional {source_path}.{canon}; "
                            "omit absent optional fields instead"
                        ),
                        "",
                        None,
                    )
                )
            continue

        parent_prefix = canon.rpartition(".")[0]
        dedup_key = (parent_prefix, raw_key)
        if dedup_key in seen_raw:
            pending_events.append(
                (
                    "err",
                    (
                        f"Duplicate raw key {raw_key!r} mapped to both "
                        f"{source_path}.{seen_raw[dedup_key]} and {source_path}.{canon}"
                    ),
                    "",
                    None,
                )
            )
        else:
            seen_raw[dedup_key] = canon

        if parent_prefix:
            parts = canon.split(".")
            ancestors = [".".join(parts[:idx]) for idx in range(1, len(parts))]
            if all(field_map.get(anc) for anc in ancestors):
                if parent_prefix not in local_nested:
                    cur_rows: Sequence[Mapping[str, object]] = rows
                    for anc in ancestors:
                        if anc in local_nested:
                            cur_rows = local_nested[anc]
                        else:
                            raw_anc = field_map[anc]
                            cur_rows = (
                                cache.nested_rows(cur_rows, raw_anc)
                                if cache is not None
                                else helpers.extract_nested_rows(cur_rows, [raw_anc])
                            )
                            local_nested[anc] = cur_rows
                    local_nested[parent_prefix] = cur_rows
            elif any(anc in declared_fields for anc in ancestors):
                continue
            else:
                parent_prefix = ""

        expected_kind = field_kinds[(source_path, canon)]
        event_idx = len(pending_events)
        pending_events.append(("check", canon, raw_key, expected_kind))
        if parent_prefix not in checks_by_prefix:
            checks_by_prefix[parent_prefix] = []
            prefix_order.append(parent_prefix)
        checks_by_prefix[parent_prefix].append((event_idx, raw_key, expected_kind))

    check_results: dict[int, bool] = {}
    for parent_prefix in prefix_order:
        target_rows = local_nested[parent_prefix]
        group_checks = checks_by_prefix[parent_prefix]
        if cache is not None and cache.has_source_profile(target_rows):
            profile = cache.source_profile(target_rows)
            for event_idx, raw_key, expected_kind in group_checks:
                check_results[event_idx] = profile.matches_kind(raw_key, expected_kind)
        elif (
            cache is not None
            and (sup_profile := cache.superset_source_profile(target_rows)) is not None
        ):
            fallback_checks: list[tuple[int, str, schema_models.FieldKind]] = []
            for event_idx, raw_key, expected_kind in group_checks:
                if sup_profile.matches_kind(raw_key, expected_kind):
                    check_results[event_idx] = any(
                        row.get(raw_key) is not None for row in target_rows
                    )
                else:
                    fallback_checks.append((event_idx, raw_key, expected_kind))
            if fallback_checks:
                results = helpers.fields_match_kinds(
                    target_rows,
                    [(raw_key, expected_kind) for _, raw_key, expected_kind in fallback_checks],
                )
                for (event_idx, _, _), matched in zip(fallback_checks, results, strict=True):
                    check_results[event_idx] = matched
        else:
            uncached_checks: list[tuple[int, str, schema_models.FieldKind]] = []
            for event_idx, raw_key, expected_kind in group_checks:
                if (
                    cache is not None
                    and (
                        cached_match := cache.cached_field_kind(target_rows, raw_key, expected_kind)
                    )
                    is not None
                ):
                    check_results[event_idx] = cached_match
                else:
                    uncached_checks.append((event_idx, raw_key, expected_kind))
            if uncached_checks:
                results = helpers.fields_match_kinds(
                    target_rows,
                    [(raw_key, expected_kind) for _, raw_key, expected_kind in uncached_checks],
                )
                for (event_idx, _, _), matched in zip(uncached_checks, results, strict=True):
                    check_results[event_idx] = matched

    for event_idx, (ev_type, canon_or_msg, raw_key, expected_kind) in enumerate(pending_events):
        if ev_type == "err":
            errors.append(canon_or_msg)
            continue
        assert expected_kind is not None
        if not check_results[event_idx]:
            errors.append(
                f"{source_path}.{canon_or_msg} -> {raw_key!r}: column missing or fails "
                f"expected JSON type {expected_kind!r}"
            )
            continue
        diagnostics.append(
            schema_models.FieldDiagnostic(
                source=source_path,
                canonical_field=canon_or_msg,
                raw_key=raw_key,
                detail=f"type={expected_kind} ok",
            )
        )
    return diagnostics, errors


class _Validator:
    __slots__ = (
        "bin_nested",
        "cache",
        "cfg",
        "diagnostics",
        "errors",
        "loaded",
        "mapping",
        "textmap_keys",
    )

    def __init__(
        self,
        cache: helpers.SnapshotDataCache,
        mapping: schema_models.FieldMapping,
        textmap_keys: set[int],
        cfg: schema_models.ResolverConfig,
    ) -> None:
        self.cache, self.mapping, self.textmap_keys, self.cfg = cache, mapping, textmap_keys, cfg
        self.diagnostics, self.errors = list[schema_models.FieldDiagnostic](), list[str]()
        self.loaded: dict[str, Sequence[Mapping[str, object]]] = {}
        self.bin_nested: dict[str, dict[str, Sequence[Mapping[str, object]]]] = {}

    def load_batch(
        self,
        sources: Sequence[str],
        errors_out: list[str],
        *,
        loader: Callable[[str, Mapping[str, str]], Sequence[Mapping[str, object]] | None]
        | None = None,
        track_nested: bool = False,
        optional_sources: frozenset[str] = frozenset(),
    ) -> None:
        for source_path in sources:
            if source_path not in self.mapping.sources:
                if source_path in optional_sources:
                    continue
                errors_out.append(
                    f"Missing source {source_path!r} in FieldMapping {self.mapping.version!r}"
                )
                continue
            field_map = self.mapping.sources[source_path].fields
            try:
                rows = (
                    self.cache.excel_rows(source_path)
                    if loader is None
                    else loader(source_path, field_map)
                )
            except schema_models.SchemaError as exc:
                errors_out.append(str(exc))
                continue
            if rows is None:
                continue
            self.loaded[source_path] = rows
            group_nested: dict[str, Sequence[Mapping[str, object]]] | None = (
                {} if track_nested else None
            )
            if group_nested is not None:
                self.bin_nested[source_path] = group_nested
            diagnostics, errors = validate_source_fields(
                source_path,
                rows,
                field_map,
                required_fields=schema_models.ALL_SCHEMA_SOURCES[source_path],
                optional_fields=schema_models.DIALOGUE_OPTIONAL_FIELDS.get(source_path, ()),
                field_kinds=schema_models.ALL_FIELD_KINDS,
                cache=self.cache,
                nested_cache=group_nested,
            )
            self.diagnostics.extend(diagnostics)
            errors_out.extend(errors)

    def nested(
        self,
        source_path: str,
        key: str,
        parent_rows: Sequence[Mapping[str, object]] | None = None,
    ) -> Sequence[Mapping[str, object]]:
        if (cached := self.bin_nested.get(source_path, {}).get(key)) is not None:
            return cached
        base_rows = self.loaded[source_path] if parent_rows is None else parent_rows
        return self.cache.nested_rows(base_rows, self.mapping.get_fields(source_path)[key])

    def ids(self, source_path: str, field_name: str = "id") -> set[int]:
        return helpers.collect_int_ids(
            self.loaded[source_path], self.mapping.get_fields(source_path)[field_name]
        )

    def _raw_key(self, source_path: str, field_name: str, *, optional: bool = False) -> str | None:
        if raw_key := self.mapping.get_fields(source_path).get(field_name):
            return raw_key
        if not optional:
            self.errors.append(f"Missing mapping for {source_path}.{field_name}")
        return None

    def tm(
        self,
        source_path: str,
        field_name: str,
        *,
        rows: Sequence[Mapping[str, object]] | None = None,
        min_rate: float | None = None,
        require_nonzero: bool = False,
        optional: bool = False,
    ) -> None:
        if (raw_key := self._raw_key(source_path, field_name, optional=optional)) is None:
            return
        threshold = self.cfg.min_textmap_hit_rate if min_rate is None else min_rate
        non_zero, hits, rate = helpers.int_hit_stats(
            self.loaded[source_path] if rows is None else rows,
            raw_key,
            self.textmap_keys,
            positive_only=False,
            strict_int=True,
        )
        if (
            (require_nonzero and non_zero == 0)
            or hits < self.cfg.min_textmap_matches
            or rate < threshold
        ):
            self.errors.append(
                f"{source_path}.{field_name} -> {raw_key!r}: TextMap hit rate {rate:.1%} "
                f"({hits} matches) below threshold"
            )

    def fk(
        self,
        source_path: str,
        field_name: str,
        target_ids: set[int],
        *,
        rows: Sequence[Mapping[str, object]] | None = None,
        min_rate: float | None = None,
        min_matches: int = 1,
        divisor: int = 1,
        is_list: bool = False,
    ) -> None:
        raw_key = self.mapping.get_fields(source_path)[field_name]
        target_rows = self.loaded[source_path] if rows is None else rows
        threshold = self.cfg.min_fk_join_rate if min_rate is None else min_rate
        _, hits, rate = (
            helpers.int_list_fk_stats(target_rows, raw_key, target_ids, strict_int_list=True)
            if is_list
            else helpers.int_hit_stats(
                target_rows, raw_key, target_ids, divisor=divisor, strict_int=True
            )
        )
        if hits < min_matches or rate < threshold:
            self.errors.append(
                f"{source_path}.{field_name} -> {raw_key!r}: join rate {rate:.1%} "
                f"({hits} matches) too low"
            )

    def prefix(
        self,
        source_path: str,
        field_name: str,
        prefix: str,
        *,
        rows: Sequence[Mapping[str, object]] | None = None,
        optional: bool = False,
    ) -> None:
        if (raw_key := self._raw_key(source_path, field_name, optional=optional)) is None:
            return
        if not helpers.has_prefix_values(
            self.loaded[source_path] if rows is None else rows, raw_key, prefix
        ):
            self.errors.append(
                f"{source_path}.{field_name} -> {raw_key!r}: no {prefix}* values found"
            )

    def raise_if_errors(self, snapshot: Snapshot) -> None:
        if self.errors:
            raise schema_models.SchemaValidationError(
                f"Schema validation failed for snapshot {snapshot.version.label} "
                f"(mapping {self.mapping.version!r}):\n- " + "\n- ".join(self.errors)
            )


def _validate_freestyle_dic(validator: _Validator, npc_ids: set[int]) -> None:
    raw_key = validator.mapping.get_fields(schema_models.BINOUTPUT_QUEST_GROUP).get("freeStyleDic")
    if not raw_key:
        return
    total_entries = 0
    list_int_entries = 0
    key_npc_hits = 0
    non_empty_val_lists = 0
    val_npc_hits = 0
    for doc in validator.loaded[schema_models.BINOUTPUT_QUEST_GROUP]:
        val = doc.get(raw_key)
        if not isinstance(val, dict) or not val:
            continue
        for entry_key, entry_val in val.items():
            total_entries += 1
            if isinstance(entry_val, list) and all(
                helpers.is_strict_int(item) for item in entry_val
            ):
                list_int_entries += 1
                if is_ascii_int(entry_key) and int(entry_key) in npc_ids:
                    key_npc_hits += 1
                if entry_val:
                    non_empty_val_lists += 1
                    if any(item in npc_ids for item in entry_val):
                        val_npc_hits += 1
    key_rate = key_npc_hits / total_entries if total_entries else 0.0
    val_rate = val_npc_hits / non_empty_val_lists if non_empty_val_lists else 0.0
    if (
        total_entries == 0
        or list_int_entries != total_entries
        or max(key_rate, val_rate) < validator.cfg.min_fk_join_rate
    ):
        validator.errors.append(
            f"{schema_models.BINOUTPUT_QUEST_GROUP}.freeStyleDic -> {raw_key!r}: "
            "dict values must be int lists referencing NPC IDs"
        )


def _validate_dialogue_sources(
    validator: _Validator, textmap_lengths: helpers.TextMapLengths
) -> None:
    struct_errors: list[str] = []
    validator.load_batch(
        schema_models.DIALOGUE_EXCEL_TABLES,
        struct_errors,
        optional_sources=schema_models.OPTIONAL_DIALOGUE_SOURCES,
    )
    storyboard_stems: set[int] = set()

    def _load_bin(
        source_path: str, field_map: Mapping[str, str]
    ) -> Sequence[Mapping[str, object]] | None:
        nonlocal storyboard_stems
        limit = (
            validator.cfg.talk_sample_size
            if source_path
            in (schema_models.BINOUTPUT_TALK_GROUP, schema_models.BINOUTPUT_INTERACTION_GROUP)
            else None
        )
        raw_docs = validator.cache.binoutput_group_values(source_path, max_files=limit)
        if source_path == schema_models.BINOUTPUT_STORYBOARD_GROUP:
            storyboard_stems = validator.cache.storyboard_stems()
        required_element_keys = validator.mapping.sources[source_path].required_element_keys
        active = helpers.filter_active_binoutput_docs(
            raw_docs, source_path, field_map, required_element_keys=required_element_keys
        )
        if not active:
            struct_errors.append(
                f"{source_path}: 0 active files matched FieldMapping after stale-file exclusion"
            )
            return None
        return validator.cache.canonicalize_source_rows(source_path, active)

    validator.load_batch(
        schema_models.DIALOGUE_BINOUTPUT_GROUPS,
        struct_errors,
        loader=_load_bin,
        track_nested=True,
        optional_sources=schema_models.OPTIONAL_DIALOGUE_SOURCES,
    )
    if struct_errors:
        validator.errors.extend(struct_errors)
        return

    npc_ids = validator.ids(schema_models.NPC_TABLE)
    quest_ids = validator.ids(schema_models.MAIN_QUEST_TABLE)
    avatar_ids = (
        validator.ids(schema_models.AVATAR_TABLE)
        if schema_models.AVATAR_TABLE in validator.loaded
        else set()
    )
    furniture_ids = (
        validator.ids(schema_models.HOMEWORLD_FURNITURE_TABLE)
        if schema_models.HOMEWORLD_FURNITURE_TABLE in validator.loaded
        else set()
    )
    furniture_suite_ids = (
        validator.ids(schema_models.FURNITURE_SUITE_TABLE, "suiteID")
        if schema_models.FURNITURE_SUITE_TABLE in validator.loaded
        else set()
    )
    homeworld_npc_ids = (
        validator.ids(schema_models.HOMEWORLD_NPC_TABLE, "npcID")
        if schema_models.HOMEWORLD_NPC_TABLE in validator.loaded
        else set()
    )
    scenery_ids = (
        validator.ids(schema_models.QUEST_PRIMARY_SCENERY_TABLE, "sceneryId")
        if schema_models.QUEST_PRIMARY_SCENERY_TABLE in validator.loaded
        else set()
    )
    activity_ids = (
        validator.ids(schema_models.NEW_ACTIVITY_TABLE, "activityId")
        if schema_models.NEW_ACTIVITY_TABLE in validator.loaded
        else set()
    )
    chapter_ids = (
        validator.ids(schema_models.CHAPTER_TABLE)
        if schema_models.CHAPTER_TABLE in validator.loaded
        else set()
    )
    reminder_ids = (
        validator.ids(schema_models.REMINDER_TABLE)
        if schema_models.REMINDER_TABLE in validator.loaded
        else set()
    )

    if schema_models.GADGET_TABLE in validator.loaded:
        validator.tm(schema_models.GADGET_TABLE, "nameTextMapHash", min_rate=0.01)
    for table_path, column_name in (
        (schema_models.NPC_TABLE, "nameTextMapHash"),
        (schema_models.AVATAR_TABLE, "nameTextMapHash"),
        (schema_models.FURNITURE_SUITE_TABLE, "suiteNameTextMapHash"),
        (schema_models.HOMEWORLD_FURNITURE_TABLE, "nameTextMapHash"),
        (schema_models.NEW_ACTIVITY_TABLE, "nameTextMapHash"),
        (schema_models.MAIN_QUEST_TABLE, "titleTextMapHash"),
        (schema_models.MAIN_QUEST_TABLE, "descTextMapHash"),
        (schema_models.CHAPTER_TABLE, "chapterTitleTextMapHash"),
        (schema_models.CHAPTER_TABLE, "chapterNumTextMapHash"),
        (schema_models.ANECDOTE_TABLE, "titleTextMapHash"),
        (schema_models.ANECDOTE_TABLE, "descTextMapHash"),
        (schema_models.REMINDER_TABLE, "contentTextMapHash"),
        (schema_models.REMINDER_TABLE, "speakerTextMapHash"),
    ):
        if table_path in validator.loaded:
            validator.tm(table_path, column_name)
    if schema_models.FURNITURE_SUITE_TABLE in validator.loaded:
        validator.tm(schema_models.FURNITURE_SUITE_TABLE, "suiteDescTextMapHash", optional=True)
    if schema_models.HOMEWORLD_FURNITURE_TABLE in validator.loaded:
        validator.tm(schema_models.HOMEWORLD_FURNITURE_TABLE, "descTextMapHash", optional=True)
    if schema_models.CHAPTER_TABLE in validator.loaded:
        validator.tm(
            schema_models.CHAPTER_TABLE,
            "chapterImageTitleTextMapHash",
            min_rate=0.05,
            optional=True,
        )

    npc_fields = validator.mapping.get_fields(schema_models.NPC_TABLE)
    if (json_name_key := npc_fields.get("jsonName")) is not None and not any(
        row.get(json_name_key) == "ReadableNPC" for row in validator.loaded[schema_models.NPC_TABLE]
    ):
        validator.errors.append(
            f"{schema_models.NPC_TABLE}.jsonName -> {json_name_key!r}: "
            "no 'ReadableNPC' values found"
        )
    if (is_daily_key := npc_fields.get("isDaily")) is not None and homeworld_npc_ids:
        npc_id_key = npc_fields["id"]
        daily_true_ids = {
            nid
            for row in validator.loaded[schema_models.NPC_TABLE]
            if row.get(is_daily_key) is True and helpers.is_strict_int(nid := row.get(npc_id_key))
        }
        if overlap := daily_true_ids & homeworld_npc_ids:
            validator.errors.append(
                f"{schema_models.NPC_TABLE}.isDaily -> {is_daily_key!r}: "
                f"{len(overlap)} HomeWorldNPC IDs marked isDaily=True"
            )
    if (act_daily_key := npc_fields.get("isActivityDailyNpc")) is not None and homeworld_npc_ids:
        npc_id_key = npc_fields["id"]
        act_daily_true_ids = {
            nid
            for row in validator.loaded[schema_models.NPC_TABLE]
            if row.get(act_daily_key) is True and helpers.is_strict_int(nid := row.get(npc_id_key))
        }
        if overlap := act_daily_true_ids & homeworld_npc_ids:
            validator.errors.append(
                f"{schema_models.NPC_TABLE}.isActivityDailyNpc -> {act_daily_key!r}: "
                f"{len(overlap)} HomeWorldNPC IDs marked isActivityDailyNpc=True"
            )

    quest_fields = validator.mapping.get_fields(schema_models.MAIN_QUEST_TABLE)
    if not any(
        row.get(quest_fields["type"]) in QUEST_FAMILIES
        for row in validator.loaded[schema_models.MAIN_QUEST_TABLE]
    ):
        validator.errors.append(
            f"{schema_models.MAIN_QUEST_TABLE}.type: no AQ/LQ/EQ/WQ/IQ values found"
        )

    talk_excel_fields = validator.mapping.get_fields(schema_models.TALK_EXCEL_TABLE)
    talk_storyboard_quest_ids = {
        qid
        for row in validator.loaded[schema_models.TALK_EXCEL_TABLE]
        if row.get(talk_excel_fields["loadType"]) == "TALK_STORYBOARD"
        and helpers.is_strict_int(qid := row.get(talk_excel_fields["questId"]))
        and qid > 0
    }
    storyboard_targets = storyboard_stems or talk_storyboard_quest_ids

    if textmap_lengths and schema_models.ANECDOTE_TABLE in validator.loaded:
        anecdote_rows = validator.loaded[schema_models.ANECDOTE_TABLE]
        anecdote_fields = validator.mapping.get_fields(schema_models.ANECDOTE_TABLE)
        title_avg_len = helpers.textmap_avg_length(
            anecdote_rows, anecdote_fields["titleTextMapHash"], textmap_lengths
        )
        desc_avg_len = helpers.textmap_avg_length(
            anecdote_rows, anecdote_fields["descTextMapHash"], textmap_lengths
        )
        if title_avg_len > 0 and desc_avg_len > 0 and title_avg_len >= desc_avg_len:
            validator.errors.append(
                f"{schema_models.ANECDOTE_TABLE}: titleTextMapHash avg length "
                f"({title_avg_len:.1f}) must be shorter than descTextMapHash "
                f"({desc_avg_len:.1f})"
            )

    subquest_rows = validator.nested(schema_models.BINOUTPUT_QUEST_GROUP, "subQuests")
    finish_cond_rows = validator.nested(
        schema_models.BINOUTPUT_QUEST_GROUP, "subQuests.finishCond", subquest_rows
    )
    quest_talk_rows = validator.nested(schema_models.BINOUTPUT_QUEST_GROUP, "talks")
    begin_cond_rows = validator.nested(
        schema_models.BINOUTPUT_QUEST_GROUP, "talks.beginCond", quest_talk_rows
    )
    loc_ids = validator.ids(schema_models.LOCALIZATION_TABLE)

    fk_checks: list[tuple[str, str, set[int], Sequence[Mapping[str, object]] | None, int, bool]] = [
        (schema_models.MAIN_QUEST_TABLE, "suggestTrackMainQuestList", quest_ids, None, 1, True),
        (schema_models.BINOUTPUT_QUEST_GROUP, "id", quest_ids, None, 1, False),
        (
            schema_models.BINOUTPUT_QUEST_GROUP,
            "subQuests.subId",
            quest_ids,
            subquest_rows,
            100,
            False,
        ),
    ]
    if chapter_ids:
        fk_checks.extend(
            (
                (schema_models.MAIN_QUEST_TABLE, "chapterId", chapter_ids, None, 1, False),
                (schema_models.CHAPTER_TABLE, "beginQuestId", quest_ids, None, 100, False),
                (schema_models.CHAPTER_TABLE, "endQuestId", quest_ids, None, 100, False),
            )
        )
    if activity_ids:
        fk_checks.append(
            (schema_models.MAIN_QUEST_TABLE, "activityId", activity_ids, None, 1, False)
        )
    if schema_models.QUEST_CODEX_TABLE in validator.loaded:
        if chapter_ids:
            fk_checks.append(
                (schema_models.QUEST_CODEX_TABLE, "chapterId", chapter_ids, None, 1, False)
            )
        fk_checks.append(
            (schema_models.QUEST_CODEX_TABLE, "parentQuestId", quest_ids, None, 1, False)
        )
    if schema_models.MAIN_QUEST_FMT_RELATE_TABLE in validator.loaded:
        fk_checks.append(
            (schema_models.MAIN_QUEST_FMT_RELATE_TABLE, "mainQuestID", quest_ids, None, 1, False)
        )
        fk_checks.append(
            (
                schema_models.MAIN_QUEST_FMT_RELATE_TABLE,
                "preMainQuestIds",
                quest_ids,
                None,
                1,
                True,
            )
        )
    if schema_models.NEW_ACTIVITY_MAIN_QUEST_TABLE in validator.loaded:
        if activity_ids:
            fk_checks.append(
                (
                    schema_models.NEW_ACTIVITY_MAIN_QUEST_TABLE,
                    "activityType",
                    activity_ids,
                    None,
                    1,
                    False,
                )
            )
        fk_checks.append(
            (schema_models.NEW_ACTIVITY_MAIN_QUEST_TABLE, "questIdList", quest_ids, None, 1, True)
        )
    if schema_models.ANECDOTE_TABLE in validator.loaded and storyboard_targets:
        fk_checks.append(
            (schema_models.ANECDOTE_TABLE, "storyboardIds", storyboard_targets, None, 1, True)
        )
    if schema_models.REMINDER_TABLE in validator.loaded:
        fk_checks.append(
            (schema_models.REMINDER_TABLE, "nextReminderId", reminder_ids, None, 1, False)
        )
    if schema_models.HOMEWORLD_NPC_TABLE in validator.loaded:
        fk_checks.append((schema_models.HOMEWORLD_NPC_TABLE, "npcID", npc_ids, None, 1, False))
        hw_npc_fields = validator.mapping.get_fields(schema_models.HOMEWORLD_NPC_TABLE)
        if "avatarID" in hw_npc_fields and avatar_ids:
            fk_checks.append(
                (schema_models.HOMEWORLD_NPC_TABLE, "avatarID", avatar_ids, None, 1, False)
            )
        if "furnitureID" in hw_npc_fields and furniture_ids:
            fk_checks.append(
                (schema_models.HOMEWORLD_NPC_TABLE, "furnitureID", furniture_ids, None, 1, False)
            )
    if schema_models.HOMEWORLD_EVENT_TABLE in validator.loaded:
        if avatar_ids:
            fk_checks.append(
                (schema_models.HOMEWORLD_EVENT_TABLE, "avatarID", avatar_ids, None, 1, False)
            )
        if furniture_suite_ids:
            fk_checks.append(
                (
                    schema_models.HOMEWORLD_EVENT_TABLE,
                    "furnitureSuitID",
                    furniture_suite_ids,
                    None,
                    1,
                    False,
                )
            )
    if schema_models.QUEST_PRIMARY_SCENERY_TABLE in validator.loaded:
        if activity_ids:
            fk_checks.append(
                (
                    schema_models.QUEST_PRIMARY_SCENERY_TABLE,
                    "activityCondId",
                    activity_ids,
                    None,
                    1000,
                    False,
                )
            )
        fk_checks.append(
            (schema_models.QUEST_PRIMARY_SCENERY_TABLE, "questIdList", quest_ids, None, 1, True)
        )
    if schema_models.BINOUTPUT_ACTIVITY_GROUP in validator.loaded and activity_ids:
        fk_checks.append(
            (schema_models.BINOUTPUT_ACTIVITY_GROUP, "activityId", activity_ids, None, 1, False)
        )
        act_fields = validator.mapping.get_fields(schema_models.BINOUTPUT_ACTIVITY_GROUP)
        if "talks.npcId" in act_fields:
            act_talks = validator.nested(schema_models.BINOUTPUT_ACTIVITY_GROUP, "talks")
            fk_checks.append(
                (schema_models.BINOUTPUT_ACTIVITY_GROUP, "talks.npcId", npc_ids, act_talks, 1, True)
            )
    if schema_models.BINOUTPUT_NPC_GROUP in validator.loaded:
        fk_checks.append((schema_models.BINOUTPUT_NPC_GROUP, "npcId", npc_ids, None, 1, False))
        npc_grp_fields = validator.mapping.get_fields(schema_models.BINOUTPUT_NPC_GROUP)
        if "talks.npcId" in npc_grp_fields:
            npc_grp_talks = validator.nested(schema_models.BINOUTPUT_NPC_GROUP, "talks")
            fk_checks.append(
                (schema_models.BINOUTPUT_NPC_GROUP, "talks.npcId", npc_ids, npc_grp_talks, 1, True)
            )
    if schema_models.BINOUTPUT_BLOSSOM_GROUP in validator.loaded:
        fk_checks.append((schema_models.BINOUTPUT_BLOSSOM_GROUP, "npcId", npc_ids, None, 1, True))
        blossom_load_key = validator.mapping.get_fields(schema_models.BINOUTPUT_BLOSSOM_GROUP)[
            "loadType"
        ]
        if not any(
            row.get(blossom_load_key) == "TALK_BLOSSOM"
            for row in validator.loaded[schema_models.BINOUTPUT_BLOSSOM_GROUP]
        ):
            validator.errors.append(
                f"{schema_models.BINOUTPUT_BLOSSOM_GROUP}.loadType -> {blossom_load_key!r}: "
                "no 'TALK_BLOSSOM' values found"
            )
    if schema_models.BINOUTPUT_FURNITURE_GROUP in validator.loaded and furniture_ids:
        furn_talks = validator.nested(schema_models.BINOUTPUT_FURNITURE_GROUP, "talks")
        fk_checks.append(
            (schema_models.BINOUTPUT_FURNITURE_GROUP, "furnitureId", furniture_ids, None, 1, False)
        )
        fk_checks.append(
            (
                schema_models.BINOUTPUT_FURNITURE_GROUP,
                "talks.questId",
                furniture_ids,
                furn_talks,
                1,
                False,
            )
        )
    if schema_models.BINOUTPUT_SCENERY_GROUP in validator.loaded and scenery_ids:
        scenery_talks = validator.nested(schema_models.BINOUTPUT_SCENERY_GROUP, "talks")
        fk_checks.append(
            (schema_models.BINOUTPUT_SCENERY_GROUP, "sceneryId", scenery_ids, None, 1, False)
        )
        fk_checks.append(
            (
                schema_models.BINOUTPUT_SCENERY_GROUP,
                "talks.questId",
                scenery_ids,
                scenery_talks,
                1,
                False,
            )
        )
    if schema_models.BINOUTPUT_GADGET_GROUP in validator.loaded:
        gadget_talks = validator.nested(schema_models.BINOUTPUT_GADGET_GROUP, "talks")
        fk_checks.append(
            (
                schema_models.BINOUTPUT_GADGET_GROUP,
                "talks.questId",
                quest_ids,
                gadget_talks,
                1,
                False,
            )
        )
    if schema_models.BINOUTPUT_STORYBOARD_GROUP in validator.loaded:
        storyboard_talks = validator.nested(schema_models.BINOUTPUT_STORYBOARD_GROUP, "talks")
        fk_checks.append(
            (
                schema_models.BINOUTPUT_STORYBOARD_GROUP,
                "talks.questId",
                storyboard_stems | quest_ids,
                storyboard_talks,
                1,
                False,
            )
        )
    if schema_models.BINOUTPUT_CODEX_QUEST_GROUP in validator.loaded:
        fk_checks.append(
            (schema_models.BINOUTPUT_CODEX_QUEST_GROUP, "mainQuestId", quest_ids, None, 1, False)
        )
    if schema_models.BINOUTPUT_INTERACTION_GROUP in validator.loaded:
        ia_fields = validator.mapping.get_fields(schema_models.BINOUTPUT_INTERACTION_GROUP)
        ia_action_rows = validator.nested(schema_models.BINOUTPUT_INTERACTION_GROUP, "group")
        ia_type_key = ia_fields["group.type"]
        ia_dialog_rows: list[Mapping[str, object]] = []
        ia_other_rows: list[Mapping[str, object]] = []
        ia_bs_rows: list[Mapping[str, object]] = []
        ia_select_rows: list[Mapping[str, object]] = []
        ia_cs_rows: list[Mapping[str, object]] = []
        for row in ia_action_rows:
            rt = row.get(ia_type_key)
            if rt == "DIALOG":
                ia_dialog_rows.append(row)
            elif rt == "BLACK_SCREEN":
                ia_other_rows.append(row)
                ia_bs_rows.append(row)
            elif rt in _INTERACTION_OTHER_DIALOG_TYPES:
                ia_other_rows.append(row)
            elif rt == "DIALOG_SELECT":
                ia_select_rows.append(row)
            elif rt == "CUTSCENE":
                ia_cs_rows.append(row)
        known_dialog_ids = validator.ids(schema_models.TALK_EXCEL_TABLE, "initDialog")
        for src_grp in (schema_models.BINOUTPUT_TALK_GROUP, schema_models.BINOUTPUT_QUEST_GROUP):
            if src_grp in validator.loaded:
                dlg_id_key = validator.mapping.get_fields(src_grp)["dialogList.id"]
                known_dialog_ids.update(
                    helpers.collect_int_ids(
                        validator.nested(src_grp, "dialogList"), dlg_id_key, positive_only=True
                    )
                )
        if not ia_dialog_rows:
            validator.errors.append(
                f"{schema_models.BINOUTPUT_INTERACTION_GROUP}.group.type -> {ia_type_key!r}: "
                "no 'DIALOG' action values found"
            )
        else:
            validator.fk(
                schema_models.BINOUTPUT_INTERACTION_GROUP,
                "group.dialogID",
                known_dialog_ids,
                rows=ia_dialog_rows,
                min_rate=0.02,
                min_matches=1,
            )
        if "group.dialogIDOther" in ia_fields:
            validator.fk(
                schema_models.BINOUTPUT_INTERACTION_GROUP,
                "group.dialogIDOther",
                known_dialog_ids,
                rows=ia_other_rows,
                min_rate=0.02,
                min_matches=1,
            )
        if "group.audioDialogID" in ia_fields:
            audio_key = ia_fields["group.audioDialogID"]
            if any(audio_key in row for row in ia_dialog_rows):
                validator.errors.append(
                    f"{schema_models.BINOUTPUT_INTERACTION_GROUP}.group.audioDialogID "
                    f"({audio_key!r}): unexpectedly present on DIALOG actions"
                )
            _, audio_hits, audio_rate = helpers.int_hit_stats(
                ia_bs_rows, audio_key, known_dialog_ids, strict_int=True
            )
            if audio_hits < 1 or audio_rate < 0.02:
                talk_ids_ge100 = {
                    tid for tid in validator.ids(schema_models.TALK_EXCEL_TABLE) if tid >= 100
                }
                validator.fk(
                    schema_models.BINOUTPUT_INTERACTION_GROUP,
                    "group.audioDialogID",
                    talk_ids_ge100,
                    rows=ia_bs_rows,
                    divisor=100,
                    min_rate=0.50,
                    min_matches=1,
                )
        if "group.dialogIDList" in ia_fields:
            validator.fk(
                schema_models.BINOUTPUT_INTERACTION_GROUP,
                "group.dialogIDList",
                known_dialog_ids,
                rows=ia_select_rows,
                min_rate=0.02,
                min_matches=1,
                is_list=True,
            )
            if (
                "group.grpIDList" in ia_fields
                and "groupId" in ia_fields
                and "groupId.grpId" in ia_fields
            ):
                grp_id_rows = validator.nested(schema_models.BINOUTPUT_INTERACTION_GROUP, "groupId")
                ia_grp_ids = helpers.collect_int_ids(
                    grp_id_rows, ia_fields["groupId.grpId"], positive_only=True
                )
                if ia_grp_ids:
                    validator.fk(
                        schema_models.BINOUTPUT_INTERACTION_GROUP,
                        "group.grpIDList",
                        ia_grp_ids,
                        rows=ia_select_rows,
                        min_rate=0.50,
                        min_matches=1,
                        is_list=True,
                    )
        if "group.cutsceneIndex" in ia_fields and validator.cache.has_binoutput_group(
            schema_models.BINOUTPUT_CUTSCENE_GROUP
        ):
            cutscene_stems = {
                int(stem)
                for path in validator.cache.binoutput_group_files(
                    schema_models.BINOUTPUT_CUTSCENE_GROUP
                )
                if is_ascii_int(stem := path.rsplit("/", 1)[-1].removesuffix(".json"))
            }
            if cutscene_stems:
                validator.fk(
                    schema_models.BINOUTPUT_INTERACTION_GROUP,
                    "group.cutsceneIndex",
                    cutscene_stems,
                    rows=ia_cs_rows,
                    min_rate=0.50,
                    min_matches=1,
                )

    if schema_models.BINOUTPUT_STORY_GROUP in validator.loaded:
        story_fields = validator.mapping.get_fields(schema_models.BINOUTPUT_STORY_GROUP)
        story_mq_rows = validator.nested(schema_models.BINOUTPUT_STORY_GROUP, "mainQuestContainer")
        validator.fk(
            schema_models.BINOUTPUT_STORY_GROUP,
            "mainQuestContainer.mainQuestId",
            quest_ids,
            rows=story_mq_rows,
            min_rate=0.90,
        )
        if "graphContainer.graphs.items.payload" in story_fields:
            story_gc_rows = validator.nested(schema_models.BINOUTPUT_STORY_GROUP, "graphContainer")
            story_graph_rows = validator.nested(
                schema_models.BINOUTPUT_STORY_GROUP, "graphContainer.graphs", story_gc_rows
            )
            story_item_rows = validator.nested(
                schema_models.BINOUTPUT_STORY_GROUP,
                "graphContainer.graphs.items",
                story_graph_rows,
            )
            raw_items_key = story_fields["graphContainer.graphs.items"]
            raw_payload_key = story_fields["graphContainer.graphs.items.payload"]
            all_story_items = list(story_item_rows)
            item_stack = list(story_item_rows)
            while item_stack:
                cur_item = item_stack.pop()
                if helpers.is_strict_dict_list(nested_items := cur_item.get(raw_items_key)):
                    all_story_items.extend(nested_items)
                    item_stack.extend(nested_items)
            narr_payload_rows = [
                val
                for item in all_story_items
                if isinstance(val := item.get(raw_payload_key), dict)
                and (
                    "priority" in val
                    or any(
                        isinstance(vv, str) and vv.startswith(_STORY_NARRATOR_PREFIX)
                        for vv in val.values()
                    )
                )
            ]
            if "graphContainer.graphs.items.payload.narratorTalkId" in story_fields:
                fg_ids = validator.cache.free_group_talk_ids()
                if fg_ids and narr_payload_rows:
                    validator.fk(
                        schema_models.BINOUTPUT_STORY_GROUP,
                        "graphContainer.graphs.items.payload.narratorTalkId",
                        fg_ids,
                        rows=narr_payload_rows,
                        min_rate=0.50,
                        min_matches=1,
                    )
            if "graphContainer.graphs.items.payload.narratorType" in story_fields:
                validator.prefix(
                    schema_models.BINOUTPUT_STORY_GROUP,
                    "graphContainer.graphs.items.payload.narratorType",
                    _STORY_NARRATOR_PREFIX,
                    rows=narr_payload_rows,
                )

    if schema_models.BINOUTPUT_CUTSCENE_GROUP in validator.loaded:
        cutscene_normal_rows = validator.nested(schema_models.BINOUTPUT_CUTSCENE_GROUP, "normal")
        cutscene_vc_rows = validator.nested(
            schema_models.BINOUTPUT_CUTSCENE_GROUP, "normal.videoConfig", cutscene_normal_rows
        )
        fk_checks.append(
            (
                schema_models.BINOUTPUT_CUTSCENE_GROUP,
                "normal.videoConfig.subtitleId",
                loc_ids,
                cutscene_vc_rows,
                1,
                False,
            )
        )

    for source_path, field_name, target_ids, rows, divisor, is_list in fk_checks:
        validator.fk(
            source_path, field_name, target_ids, rows=rows, divisor=divisor, is_list=is_list
        )

    if (
        schema_models.CHAPTER_TABLE in validator.loaded
        and "groupId" in validator.mapping.get_fields(schema_models.CHAPTER_TABLE)
    ):
        validator.fk(schema_models.CHAPTER_TABLE, "groupId", chapter_ids)

    if "npcId" in talk_excel_fields:
        validator.fk(schema_models.TALK_EXCEL_TABLE, "npcId", npc_ids, is_list=True)
    if "nextTalks" in talk_excel_fields:
        talk_excel_ids = validator.ids(schema_models.TALK_EXCEL_TABLE)
        validator.fk(
            schema_models.TALK_EXCEL_TABLE,
            "nextTalks",
            talk_excel_ids,
            min_rate=0.50,
            is_list=True,
        )
    if (perf_cfg_key := talk_excel_fields.get("performCfg")) is not None and not any(
        isinstance(val := row.get(perf_cfg_key), str) and "Dialogue/" in val
        for row in validator.loaded[schema_models.TALK_EXCEL_TABLE]
    ):
        validator.errors.append(
            f"{schema_models.TALK_EXCEL_TABLE}.performCfg -> {perf_cfg_key!r}: "
            "no 'Dialogue/' values found"
        )
    if "beginCond.type" in talk_excel_fields and "beginCond" in talk_excel_fields:
        talk_bc_rows = validator.nested(schema_models.TALK_EXCEL_TABLE, "beginCond")
        bc_type_key = talk_excel_fields["beginCond.type"]
        if not any(row.get(bc_type_key) == _ANECDOTE_COND_TYPE for row in talk_bc_rows):
            validator.errors.append(
                f"{schema_models.TALK_EXCEL_TABLE}.beginCond.type -> {bc_type_key!r}: "
                f"no {_ANECDOTE_COND_TYPE} values found"
            )

    quest_bin_fields = validator.mapping.get_fields(schema_models.BINOUTPUT_QUEST_GROUP)
    if "subQuests.exclusiveNpcList" in quest_bin_fields:
        validator.fk(
            schema_models.BINOUTPUT_QUEST_GROUP,
            "subQuests.exclusiveNpcList",
            npc_ids,
            rows=subquest_rows,
            is_list=True,
        )
    if "talks.npcId" in quest_bin_fields:
        validator.fk(
            schema_models.BINOUTPUT_QUEST_GROUP,
            "talks.npcId",
            npc_ids,
            rows=quest_talk_rows,
            is_list=True,
        )
    _validate_freestyle_dic(validator, npc_ids)

    if schema_models.BINOUTPUT_CODEX_QUEST_GROUP in validator.loaded:
        codex_sub_rows = validator.nested(schema_models.BINOUTPUT_CODEX_QUEST_GROUP, "subQuests")
        codex_title_rows = validator.nested(
            schema_models.BINOUTPUT_CODEX_QUEST_GROUP, "subQuests.subQuestTitle", codex_sub_rows
        )
        validator.tm(
            schema_models.BINOUTPUT_CODEX_QUEST_GROUP,
            "subQuests.subQuestTitle.textId",
            rows=codex_title_rows,
        )
        codex_fields = validator.mapping.get_fields(schema_models.BINOUTPUT_CODEX_QUEST_GROUP)
        codex_item_rows = validator.nested(
            schema_models.BINOUTPUT_CODEX_QUEST_GROUP, "subQuests.items", codex_sub_rows
        )
        if "subQuests.items.itemType" in codex_fields:
            item_type_key = codex_fields["subQuests.items.itemType"]
            if not any(
                row.get(item_type_key) == _CODEX_GENDER_ITEM_TYPE for row in codex_item_rows
            ):
                validator.errors.append(
                    f"{schema_models.BINOUTPUT_CODEX_QUEST_GROUP}.subQuests.items.itemType -> "
                    f"{item_type_key!r}: no {_CODEX_GENDER_ITEM_TYPE} values found"
                )
        if (
            "subQuests.items.speakerText" in codex_fields
            and "subQuests.items.speakerText.textType" in codex_fields
        ):
            codex_speaker_rows = validator.nested(
                schema_models.BINOUTPUT_CODEX_QUEST_GROUP,
                "subQuests.items.speakerText",
                codex_item_rows,
            )
            speaker_type_key = codex_fields["subQuests.items.speakerText.textType"]
            if not any(
                row.get(speaker_type_key) in _CODEX_SPEAKER_TEXT_TYPES for row in codex_speaker_rows
            ):
                validator.errors.append(
                    f"{schema_models.BINOUTPUT_CODEX_QUEST_GROUP}."
                    f"subQuests.items.speakerText.textType -> {speaker_type_key!r}: "
                    "no SpeakerPlayer/SpeakerKnown values found"
                )

    prefix_checks: list[tuple[str, str, str, Sequence[Mapping[str, object]] | None]] = [
        (schema_models.MAIN_QUEST_TABLE, "mainQuestTag", "MAINQUEST_TAG_", None),
        (schema_models.TALK_EXCEL_TABLE, "loadType", "TALK_", None),
        (
            schema_models.BINOUTPUT_QUEST_GROUP,
            "subQuests.finishCond.type",
            "QUEST_CONTENT_",
            finish_cond_rows,
        ),
        (
            schema_models.BINOUTPUT_QUEST_GROUP,
            "talks.beginCond.type",
            "QUEST_COND_",
            begin_cond_rows,
        ),
        (schema_models.BINOUTPUT_QUEST_GROUP, "talks.beginCondComb", "LOGIC_", quest_talk_rows),
    ]
    if schema_models.CHAPTER_TABLE in validator.loaded:
        prefix_checks.append((schema_models.CHAPTER_TABLE, "style", "CHAPTER_STYLE_TYPE_", None))
    if schema_models.HOMEWORLD_EVENT_TABLE in validator.loaded:
        prefix_checks.append(
            (schema_models.HOMEWORLD_EVENT_TABLE, "eventType", "HOME_AVATAR_", None)
        )
    for source_path, field_name, prefix, rows in prefix_checks:
        validator.prefix(source_path, field_name, prefix, rows=rows)
    validator.prefix(
        schema_models.MAIN_QUEST_TABLE,
        "showType",
        "QUEST_HIDDEN",
        optional=True,
    )
    validator.prefix(
        schema_models.BINOUTPUT_QUEST_GROUP,
        "subQuests.showType",
        "QUEST_HIDDEN",
        rows=subquest_rows,
        optional=True,
    )

    for source_group in (
        schema_models.BINOUTPUT_TALK_GROUP,
        schema_models.BINOUTPUT_TALK_COOP_GROUP,
        schema_models.BINOUTPUT_QUEST_GROUP,
    ):
        if source_group not in validator.loaded:
            continue
        dialog_rows = validator.nested(source_group, "dialogList")
        validator.tm(source_group, "dialogList.talkContentTextMapHash", rows=dialog_rows)
        validator.tm(
            source_group,
            "dialogList.talkRoleNameTextMapHash",
            rows=dialog_rows,
            require_nonzero=True,
        )
        validator.tm(
            source_group,
            "dialogList.talkTitleTextMapHash",
            rows=dialog_rows,
            require_nonzero=True,
            optional=True,
        )
        validator.prefix(source_group, "dialogList.talkShowType", "TALK_SHOW_", rows=dialog_rows)
        validator.prefix(
            source_group, "dialogList.optionIcon", "UI_Icon_", rows=dialog_rows, optional=True
        )
        validator.prefix(
            source_group,
            "dialogList.talkRole.type",
            "TALK_ROLE_",
            rows=validator.nested(source_group, "dialogList.talkRole", dialog_rows),
        )


def validate_snapshot_schema(
    snapshot: Snapshot,
    mapping: schema_models.FieldMapping,
    *,
    config: schema_models.ResolverConfig | None = None,
    include_dialogue: bool | None = None,
    cache: helpers.SnapshotDataCache | None = None,
    skip_core_validation: bool = False,
) -> schema_models.ValidationReport:
    cfg = config if config is not None else schema_models.ResolverConfig()
    data_cache = cache if cache is not None else helpers.SnapshotDataCache(snapshot)
    should_validate_dialogue = (
        include_dialogue
        if include_dialogue is not None
        else (
            any(source_path in mapping.sources for source_path in schema_models.DIALOGUE_SOURCES)
            or helpers.snapshot_has_dialogue_sources(snapshot)
        )
    )
    textmap_keys, textmap_lengths = data_cache.textmap_keys_and_lengths(
        include_lengths=should_validate_dialogue
    )
    validator = _Validator(data_cache, mapping, textmap_keys, cfg)
    if not textmap_keys:
        validator.errors.append(f"Snapshot {snapshot.version.label}: no numeric TextMap keys found")
    if skip_core_validation:
        if should_validate_dialogue:
            validator.loaded[schema_models.LOCALIZATION_TABLE] = data_cache.excel_rows(
                schema_models.LOCALIZATION_TABLE
            )
    else:
        if cache is None:
            data_cache.preload_excel_tables(tuple(schema_models.CORE_TEXT_TABLES))

        validator.load_batch(tuple(schema_models.CORE_TEXT_TABLES), validator.errors)
        validator.raise_if_errors(snapshot)

        validator.tm(schema_models.MANUAL_TEXTMAP_TABLE, "textMapContentTextMapHash")
        loc_rows = validator.loaded[schema_models.LOCALIZATION_TABLE]
        loc_fields = mapping.get_fields(schema_models.LOCALIZATION_TABLE)
        sc_key, en_key = loc_fields["scPath"], loc_fields["enPath"]
        for column_name, key, predicate, tag in (
            ("scPath", sc_key, helpers.is_readable_chs_path, "CHS"),
            ("enPath", en_key, helpers.is_readable_en_path, "EN"),
        ):
            count = sum(
                1 for row in loc_rows if isinstance(val := row.get(key), str) and predicate(val)
            )
            if count < cfg.min_readable_rows:
                validator.errors.append(
                    f"{schema_models.LOCALIZATION_TABLE}.{column_name} -> {key!r}: "
                    f"only {count} {tag} Readable paths (required >= {cfg.min_readable_rows})"
                )

        readable_lids = helpers.readable_loc_ids(
            loc_rows, id_key=loc_fields["id"], sc_key=sc_key, en_key=en_key
        )
        validator.fk(
            schema_models.DOCUMENT_TABLE,
            "contentLocalizedIds",
            readable_lids,
            min_rate=0.50,
            min_matches=cfg.min_readable_rows,
            is_list=True,
        )
        validator.tm(schema_models.DOCUMENT_TABLE, "titleTextMapHash")
        doc_ids = validator.ids(schema_models.DOCUMENT_TABLE)
        for table_path, fk_field in (
            (schema_models.WEAPON_TABLE, "storyId"),
            (schema_models.RELIQUARY_TABLE, "storyId"),
            (schema_models.AVATAR_COSTUME_TABLE, "itemId"),
            (schema_models.AVATAR_FLYCLOAK_TABLE, "materialId"),
        ):
            validator.fk(
                table_path,
                fk_field,
                doc_ids,
                min_rate=cfg.min_doc_join_rate,
                min_matches=cfg.min_doc_join_matches,
            )
            validator.tm(table_path, "nameTextMapHash")

    if should_validate_dialogue:
        _validate_dialogue_sources(validator, textmap_lengths)

    validator.raise_if_errors(snapshot)
    return schema_models.ValidationReport(
        version=snapshot.version.label, ok=True, diagnostics=tuple(validator.diagnostics)
    )
