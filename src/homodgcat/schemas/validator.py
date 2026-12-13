from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from homodgcat.core.types import QUEST_FAMILIES
from homodgcat.schemas import helpers
from homodgcat.schemas import models as schema_models
from homodgcat.sources.timeline import Snapshot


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

    for canon, is_required in (
        *((field_name, True) for field_name in required_fields),
        *((field_name, False) for field_name in optional_fields),
    ):
        if not (raw_key := field_map.get(canon)):
            if is_required:
                errors.append(f"Missing mapping for {source_path}.{canon}")
            elif raw_key is not None:
                errors.append(
                    f"Empty raw key mapping for optional {source_path}.{canon}; "
                    "omit absent optional fields instead"
                )
            continue

        parent_prefix = canon.rpartition(".")[0]
        dedup_key = (parent_prefix, raw_key)
        if dedup_key in seen_raw:
            errors.append(
                f"Duplicate raw key {raw_key!r} mapped to both "
                f"{source_path}.{seen_raw[dedup_key]} and {source_path}.{canon}"
            )
        else:
            seen_raw[dedup_key] = canon

        target_rows = rows
        if parent_prefix:
            parts = canon.split(".")
            ancestors = [".".join(parts[:idx]) for idx in range(1, len(parts))]
            if all(field_map.get(anc) for anc in ancestors):
                if parent_prefix not in local_nested:
                    local_nested[parent_prefix] = helpers.extract_nested_rows(
                        rows, [field_map[anc] for anc in ancestors]
                    )
                target_rows = local_nested[parent_prefix]
            elif any(anc in declared_fields for anc in ancestors):
                continue

        expected_kind = field_kinds[(source_path, canon)]
        if not (
            cache.source_profile(target_rows).matches_kind(raw_key, expected_kind)
            if cache is not None and cache.has_source_profile(target_rows)
            else helpers.field_matches_kind(target_rows, raw_key, expected_kind)
        ):
            errors.append(
                f"{source_path}.{canon} -> {raw_key!r}: column missing or fails "
                f"expected JSON type {expected_kind!r}"
            )
            continue
        diagnostics.append(
            schema_models.FieldDiagnostic(
                source=source_path,
                canonical_field=canon,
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
        loader: Callable[[str, Mapping[str, str]], list[dict[str, object]] | None] | None = None,
        track_nested: bool = False,
    ) -> None:
        for source_path in sources:
            if source_path not in self.mapping.sources:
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
                optional_fields=schema_models.REL_DIALOGUE_OPTIONAL_FIELDS.get(source_path, ()),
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
        if (cached := self.bin_nested[source_path].get(key)) is not None:
            return cached
        base_rows = self.loaded[source_path] if parent_rows is None else parent_rows
        return helpers.extract_nested_rows(base_rows, [self.mapping.get_fields(source_path)[key]])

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
            helpers.int_list_fk_stats(target_rows, raw_key, target_ids)
            if is_list
            else helpers.int_hit_stats(target_rows, raw_key, target_ids, divisor=divisor)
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


def _validate_rel_dialogue_sources(
    validator: _Validator, textmap_lengths: helpers.TextMapLengths
) -> None:
    struct_errors: list[str] = []
    validator.load_batch(schema_models.DIALOGUE_EXCEL_TABLES, struct_errors)
    storyboard_stems: set[int] = set()

    def _load_bin(source_path: str, field_map: Mapping[str, str]) -> list[dict[str, object]] | None:
        nonlocal storyboard_stems
        limit = (
            validator.cfg.talk_sample_size
            if source_path == schema_models.BINOUTPUT_TALK_GROUP
            else None
        )
        raw_pairs = validator.cache.binoutput_group_docs(source_path, max_files=limit)
        if source_path == schema_models.BINOUTPUT_STORYBOARD_GROUP:
            storyboard_stems = validator.cache.storyboard_stems()
        active = [
            doc
            for _, doc in raw_pairs
            if helpers.is_active_binoutput_doc(doc, source_path, field_map)
        ]
        if not active:
            struct_errors.append(
                f"{source_path}: 0 active files matched FieldMapping after stale-file exclusion"
            )
            return None
        return active

    validator.load_batch(
        schema_models.DIALOGUE_BINOUTPUT_GROUPS, struct_errors, loader=_load_bin, track_nested=True
    )
    if struct_errors:
        validator.errors.extend(struct_errors)
        return

    npc_ids = validator.ids(schema_models.NPC_TABLE)
    activity_ids = validator.ids(schema_models.NEW_ACTIVITY_TABLE, "activityId")
    chapter_ids = validator.ids(schema_models.CHAPTER_TABLE)
    quest_ids = validator.ids(schema_models.MAIN_QUEST_TABLE)
    reminder_ids = validator.ids(schema_models.REMINDER_TABLE)

    validator.tm(schema_models.GADGET_TABLE, "nameTextMapHash", min_rate=0.01)
    for table_path, column_name in (
        (schema_models.NPC_TABLE, "nameTextMapHash"),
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
        validator.tm(table_path, column_name)
    validator.tm(
        schema_models.CHAPTER_TABLE,
        "chapterImageTitleTextMapHash",
        min_rate=0.05,
        optional=True,
    )

    quest_fields = validator.mapping.get_fields(schema_models.MAIN_QUEST_TABLE)
    if not any(
        row.get(quest_fields["type"]) in QUEST_FAMILIES
        for row in validator.loaded[schema_models.MAIN_QUEST_TABLE]
    ):
        validator.errors.append(
            f"{schema_models.MAIN_QUEST_TABLE}.type: no AQ/LQ/EQ/WQ/IQ values found"
        )

    storyboard_talks = validator.nested(schema_models.BINOUTPUT_STORYBOARD_GROUP, "talks")
    storyboard_npc_key = validator.mapping.get_fields(schema_models.BINOUTPUT_STORYBOARD_GROUP)[
        "talks.npcId"
    ]
    storyboard_npc_ids = {
        npc_id
        for talk in storyboard_talks
        if isinstance(val := talk.get(storyboard_npc_key), list)
        for npc_id in val
        if helpers.is_strict_int(npc_id)
    }
    if textmap_lengths:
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
    gadget_talks = validator.nested(schema_models.BINOUTPUT_GADGET_GROUP, "talks")
    codex_sub_rows = validator.nested(schema_models.BINOUTPUT_CODEX_QUEST_GROUP, "subQuests")
    codex_title_rows = validator.nested(
        schema_models.BINOUTPUT_CODEX_QUEST_GROUP, "subQuests.subQuestTitle", codex_sub_rows
    )
    codex_item_rows = validator.nested(
        schema_models.BINOUTPUT_CODEX_QUEST_GROUP, "subQuests.items", codex_sub_rows
    )
    codex_dialog_rows = validator.nested(
        schema_models.BINOUTPUT_CODEX_QUEST_GROUP, "subQuests.items.dialogs", codex_item_rows
    )
    codex_dialog_text_rows = validator.nested(
        schema_models.BINOUTPUT_CODEX_QUEST_GROUP,
        "subQuests.items.dialogs.text",
        codex_dialog_rows,
    )
    cutscene_normal_rows = validator.nested(schema_models.BINOUTPUT_CUTSCENE_GROUP, "normal")
    cutscene_vc_rows = validator.nested(
        schema_models.BINOUTPUT_CUTSCENE_GROUP, "normal.videoConfig", cutscene_normal_rows
    )
    loc_ids = validator.ids(schema_models.LOCALIZATION_TABLE)

    for source_path, field_name, target_ids, rows, divisor, is_list in (
        (schema_models.MAIN_QUEST_TABLE, "chapterId", chapter_ids, None, 1, False),
        (schema_models.MAIN_QUEST_TABLE, "activityId", activity_ids, None, 1, False),
        (schema_models.MAIN_QUEST_TABLE, "suggestTrackMainQuestList", quest_ids, None, 1, True),
        (schema_models.CHAPTER_TABLE, "beginQuestId", quest_ids, None, 100, False),
        (schema_models.CHAPTER_TABLE, "endQuestId", quest_ids, None, 100, False),
        (schema_models.QUEST_CODEX_TABLE, "chapterId", chapter_ids, None, 1, False),
        (schema_models.QUEST_CODEX_TABLE, "parentQuestId", quest_ids, None, 1, False),
        (schema_models.NEW_ACTIVITY_MAIN_QUEST_TABLE, "activityType", activity_ids, None, 1, False),
        (schema_models.NEW_ACTIVITY_MAIN_QUEST_TABLE, "questIdList", quest_ids, None, 1, True),
        (schema_models.ANECDOTE_TABLE, "storyboardIds", storyboard_stems, None, 1, True),
        (schema_models.ANECDOTE_TABLE, "npcId", npc_ids & storyboard_npc_ids, None, 1, False),
        (schema_models.REMINDER_TABLE, "nextReminderId", reminder_ids, None, 1, False),
        (schema_models.BINOUTPUT_QUEST_GROUP, "id", quest_ids, None, 1, False),
        (
            schema_models.BINOUTPUT_QUEST_GROUP,
            "subQuests.subId",
            quest_ids,
            subquest_rows,
            100,
            False,
        ),
        (schema_models.BINOUTPUT_CODEX_QUEST_GROUP, "mainQuestId", quest_ids, None, 1, False),
        (
            schema_models.BINOUTPUT_CUTSCENE_GROUP,
            "normal.videoConfig.subtitleId",
            loc_ids,
            cutscene_vc_rows,
            1,
            False,
        ),
        (schema_models.BINOUTPUT_ACTIVITY_GROUP, "activityId", activity_ids, None, 1, False),
        (schema_models.BINOUTPUT_GADGET_GROUP, "talks.questId", quest_ids, gadget_talks, 1, False),
        (schema_models.BINOUTPUT_STORYBOARD_GROUP, "groupId", storyboard_stems, None, 1, False),
        (
            schema_models.BINOUTPUT_STORYBOARD_GROUP,
            "talks.questId",
            storyboard_stems | quest_ids,
            storyboard_talks,
            1,
            False,
        ),
        (
            schema_models.BINOUTPUT_STORYBOARD_GROUP,
            "talks.npcId",
            npc_ids,
            storyboard_talks,
            1,
            True,
        ),
    ):
        validator.fk(
            source_path, field_name, target_ids, rows=rows, divisor=divisor, is_list=is_list
        )
    if "groupId" in validator.mapping.get_fields(schema_models.CHAPTER_TABLE):
        validator.fk(schema_models.CHAPTER_TABLE, "groupId", chapter_ids)
    validator.tm(
        schema_models.BINOUTPUT_CODEX_QUEST_GROUP,
        "subQuests.subQuestTitle.textId",
        rows=codex_title_rows,
    )
    validator.tm(
        schema_models.BINOUTPUT_CODEX_QUEST_GROUP,
        "subQuests.items.dialogs.text.textId",
        rows=codex_dialog_text_rows,
    )

    for source_path, field_name, prefix, rows in (
        (schema_models.MAIN_QUEST_TABLE, "mainQuestTag", "MAINQUEST_TAG_", None),
        (schema_models.CHAPTER_TABLE, "style", "CHAPTER_STYLE_TYPE_", None),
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
    ):
        validator.prefix(source_path, field_name, prefix, rows=rows)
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
) -> schema_models.ValidationReport:
    cfg = config if config is not None else schema_models.ResolverConfig()
    data_cache = cache if cache is not None else helpers.SnapshotDataCache(snapshot)
    should_validate_dialogue = (
        include_dialogue
        if include_dialogue is not None
        else (
            snapshot.version.channel == "REL"
            and (
                any(
                    source_path in mapping.sources
                    for source_path in schema_models.REL_DIALOGUE_SOURCES
                )
                or helpers.snapshot_has_dialogue_sources(snapshot)
            )
        )
    )
    textmap_keys, textmap_lengths = data_cache.textmap_keys_and_lengths(
        include_lengths=should_validate_dialogue
    )
    validator = _Validator(data_cache, mapping, textmap_keys, cfg)
    if not textmap_keys:
        validator.errors.append(f"Snapshot {snapshot.version.label}: no numeric TextMap keys found")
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
        _validate_rel_dialogue_sources(validator, textmap_lengths)

    validator.raise_if_errors(snapshot)
    return schema_models.ValidationReport(
        version=snapshot.version.label, ok=True, diagnostics=tuple(validator.diagnostics)
    )
