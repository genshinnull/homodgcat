from __future__ import annotations

from collections.abc import Sequence

from homodgcat.core.types import QUEST_FAMILIES, is_ascii_int
from homodgcat.schemas import helpers
from homodgcat.schemas import models as schema_models
from homodgcat.schemas.solver import ResolverEnv, SourceScope, dominant_leader, split_pair_by_ratio

_TALK_TYPES: frozenset[str] = frozenset(
    {"FREE", "NARRATOR", "COOP", "ACTIVITY", "GADGET", "BLOSSOM", "SCENERY", "QUEST", "FURNITURE"}
)


def _resolve_dialog_list_fields(
    dialog_scope: SourceScope, *, optional_title: bool, optional_option_icon: bool
) -> None:
    role_cands, role_by_key = dialog_scope.find_nested_by_prefix("dict", "TALK_ROLE_")
    role_scope = dialog_scope.nested(
        dialog_scope.resolve("dialogList.talkRole", role_cands, "TALK_ROLE_* dict"),
        precomputed=role_by_key,
    )
    raw_role_type = role_scope.str_prefix("dialogList.talkRole.type", "TALK_ROLE_")
    role_id_cands = [key for key in role_scope.profile.keys_of_kind("str") if key != raw_role_type]
    if len(role_id_cands) > 1:
        role_id_cands = [
            key
            for key in role_id_cands
            if any(
                isinstance(val := row.get(key), str) and is_ascii_int(val.strip())
                for row in role_scope.rows
            )
        ] or role_id_cands
    role_scope.resolve("dialogList.talkRole.id", role_id_cands, "talkRole string ID")

    dialog_scope.str_prefix("dialogList.talkShowType", "TALK_SHOW_")
    option_cands = dialog_scope.str_prefix_cands("UI_Icon_")
    if (
        option_cands
        or dialog_scope.has_override("dialogList.optionIcon")
        or not optional_option_icon
    ):
        dialog_scope.resolve("dialogList.optionIcon", option_cands, "UI_Icon_* option icon")

    textmap_scored = dialog_scope.tm_ranked()
    dialog_id_cands = dialog_scope.pos_int_cands(
        min_coverage=0.90, exclude={key for key, _ in textmap_scored}
    )
    if len(dialog_id_cands) > 1:
        dialog_id_cands = [
            key
            for key in dialog_id_cands
            if dialog_scope.fk_cands(
                helpers.collect_int_ids(dialog_scope.rows, key, positive_only=True),
                is_list=True,
                min_rate=0.50,
            )
        ] or dialog_id_cands
    raw_dialog_id = dialog_scope.resolve("dialogList.id", dialog_id_cands, "dialog node ID")
    dialog_scope.fk(
        "dialogList.nextDialogs",
        helpers.collect_int_ids(dialog_scope.rows, raw_dialog_id, positive_only=True),
        is_list=True,
        min_rate=0.50,
    )

    raw_content = dialog_scope.resolve(
        "dialogList.talkContentTextMapHash",
        dominant_leader(textmap_scored, 2),
        "content TextMap hash",
    )
    remaining = [(key, hits) for key, hits in textmap_scored if key != raw_content]
    min_title_hits = dialog_scope.cfg.min_talk_title_hits if len(dialog_scope.rows) >= 500 else 1
    role_name_pool = [item for item in remaining if item[1] >= min_title_hits] or remaining
    raw_role_name = dialog_scope.resolve(
        "dialogList.talkRoleNameTextMapHash",
        dominant_leader(role_name_pool, 2),
        "speaker override TextMap hash",
    )
    title_cands = dominant_leader(
        [item for item in remaining if item[0] != raw_role_name and item[1] >= min_title_hits], 5
    )
    if (
        title_cands
        or dialog_scope.has_override("dialogList.talkTitleTextMapHash")
        or not optional_title
    ):
        dialog_scope.resolve(
            "dialogList.talkTitleTextMapHash", title_cands, "speaker title TextMap hash"
        )


def _classify_quest_containers(
    quest_scope: SourceScope, quest_ids: set[int]
) -> tuple[list[str], list[str], list[str], dict[str, list[dict[str, object]]]]:
    subquest_cands, talks_cands, dialog_cands = list[str](), list[str](), list[str]()
    nested_by_key: dict[str, list[dict[str, object]]] = {}
    for key in quest_scope.profile.keys_of_kind("dict_list"):
        if not (items := helpers.extract_nested_rows(quest_scope.rows, [key])):
            continue
        nested_by_key[key] = items
        sub_scope = quest_scope.with_rows(items)
        if sub_scope.fk_cands(quest_ids, divisor=100):
            subquest_cands.append(key)
        if sub_scope.find_nested_by_prefix("dict_list", "QUEST_COND_")[0]:
            talks_cands.append(key)
        if sub_scope.find_nested_by_prefix("dict", "TALK_ROLE_")[0]:
            dialog_cands.append(key)
    return subquest_cands, talks_cands, dialog_cands, nested_by_key


def _select_quest_docs_cluster(
    env: ResolverEnv, quest_ids: set[int]
) -> tuple[SourceScope, str, list[str], list[str], list[str], dict[str, list[dict[str, object]]]]:
    quest_raw_docs = [
        doc for _, doc in env.cache.binoutput_group_docs(schema_models.BINOUTPUT_QUEST_GROUP)
    ]
    override_subquests = env.override_raw_key(schema_models.BINOUTPUT_QUEST_GROUP, "subQuests")
    quest_docs, dom_subquest_key = helpers.select_dominant_binoutput_docs(
        quest_raw_docs, preferred_key=override_subquests
    )
    quest_scope = env.scope(schema_models.BINOUTPUT_QUEST_GROUP, quest_docs)
    subquest_cands, talks_cands, dialog_cands, nested_by_key = _classify_quest_containers(
        quest_scope, quest_ids
    )
    if not subquest_cands and override_subquests is None:
        docs_by_key: dict[str, list[dict[str, object]]] = {}
        for doc in quest_raw_docs:
            for key, val in doc.items():
                if val and helpers.is_strict_dict_list(val):
                    docs_by_key.setdefault(key, []).append(doc)
        valid_clusters = [
            (len(cluster_docs), key, cluster_docs)
            for key, cluster_docs in docs_by_key.items()
            if (items := helpers.extract_nested_rows(cluster_docs, [key]))
            and quest_scope.with_rows(items).fk_cands(quest_ids, divisor=100)
        ]
        if valid_clusters:
            valid_clusters.sort(key=lambda item: (-item[0], item[1]))
            _, dom_subquest_key, quest_docs = valid_clusters[0]
            quest_scope = env.scope(schema_models.BINOUTPUT_QUEST_GROUP, quest_docs)
            subquest_cands, talks_cands, dialog_cands, nested_by_key = _classify_quest_containers(
                quest_scope, quest_ids
            )
    return quest_scope, dom_subquest_key, subquest_cands, talks_cands, dialog_cands, nested_by_key


def resolve_rel_dialogue_schemas(env: ResolverEnv) -> None:
    def _finish(scope: SourceScope, *, ordered: bool = True) -> None:
        env.finish(
            scope, schema_models.REL_DIALOGUE_SOURCES[scope.source_path] if ordered else None
        )

    def _resolve_id_and_name(
        table_path: str, id_field: str, *, min_tm_rate: float | None = None
    ) -> set[int]:
        scope = env.excel(table_path)
        textmap_cands = scope.tm_cands(min_rate=min_tm_rate)
        raw_id = scope.unique_id(id_field, exclude=set(textmap_cands))
        scope.resolve("nameTextMapHash", textmap_cands, "TextMap hash lookup")
        _finish(scope)
        return helpers.collect_int_ids(scope.rows, raw_id)

    env.cache.preload_excel_tables(
        [table_path for table_path in schema_models.DIALOGUE_EXCEL_TABLES if "*" not in table_path]
    )

    npc_ids = _resolve_id_and_name(schema_models.NPC_TABLE, "id")
    _resolve_id_and_name(schema_models.GADGET_TABLE, "id", min_tm_rate=0.01)
    activity_ids = _resolve_id_and_name(schema_models.NEW_ACTIVITY_TABLE, "activityId")

    chapter_scope = env.excel(schema_models.CHAPTER_TABLE)
    chapter_ranked = chapter_scope.tm_ranked()
    chapter_textmap = [key for key, _ in chapter_ranked]
    raw_chapter_id = chapter_scope.unique_id(exclude=set(chapter_textmap))
    chapter_ids = helpers.collect_int_ids(chapter_scope.rows, raw_chapter_id)

    quest_excel = env.excel(schema_models.MAIN_QUEST_TABLE)
    quest_ranked = quest_excel.tm_ranked()
    quest_textmap = [key for key, _ in quest_ranked]
    raw_quest_id = quest_excel.unique_id(exclude=set(quest_textmap))
    quest_ids = helpers.collect_int_ids(quest_excel.rows, raw_quest_id)
    raw_quest_chapter = quest_excel.fk(
        "chapterId", chapter_ids, exclude={raw_quest_id, *quest_textmap}
    )
    raw_quest_activity = quest_excel.fk(
        "activityId", activity_ids, exclude={raw_quest_id, raw_quest_chapter, *quest_textmap}
    )
    quest_type_cands = [
        key
        for key in quest_excel.profile.keys_of_kind("str")
        if (
            vals := {
                val for row in quest_excel.rows if isinstance(val := row.get(key), str) and val
            }
        )
        and vals.issubset(QUEST_FAMILIES)
    ]
    quest_excel.resolve("type", quest_type_cands, "quest family enum")
    quest_excel.str_prefix("mainQuestTag", "MAINQUEST_TAG_")
    quest_excel.resolve(
        "series",
        quest_excel.pos_int_cands(
            exclude={raw_quest_id, raw_quest_chapter, raw_quest_activity, *quest_textmap}
        ),
        "series",
    )
    quest_excel.fk("suggestTrackMainQuestList", quest_ids, is_list=True)
    max_quest_hits = quest_ranked[0][1] if quest_ranked else 0.0
    quest_high = [key for key, hits in quest_ranked if hits >= max_quest_hits * 0.5]
    if len(quest_high) == 2:
        quest_by_len = sorted(
            (
                (key, helpers.textmap_avg_length(quest_excel.rows, key, env.textmap_lengths))
                for key in quest_high
            ),
            key=lambda item: item[1],
            reverse=True,
        )
        quest_desc_cands, quest_title_cands = split_pair_by_ratio(
            quest_by_len, 1.5, require_positive=True
        )
    else:
        quest_title_cands = quest_desc_cands = quest_high or quest_textmap
    quest_excel.resolve("titleTextMapHash", quest_title_cands, "shorter MainQuest TextMap hash")
    quest_excel.resolve("descTextMapHash", quest_desc_cands, "longer MainQuest TextMap hash")
    _finish(quest_excel)

    chapter_sub_cands = chapter_scope.fk_cands(
        quest_ids, divisor=100, exclude={raw_chapter_id, *chapter_textmap}
    )
    for field_name in ("beginQuestId", "endQuestId"):
        chapter_scope.resolve(field_name, chapter_sub_cands, "SubQuest subId")
    chapter_scope.str_prefix("style", "CHAPTER_STYLE_TYPE_")
    max_chapter_hits = chapter_ranked[0][1] if chapter_ranked else 0.0
    chapter_tm_high = [
        key for key, hits in chapter_ranked if hits >= max_chapter_hits * 0.5
    ] or chapter_textmap
    chapter_scope.resolve("chapterTitleTextMapHash", chapter_tm_high, "Chapter title TextMap hash")
    chapter_scope.resolve("chapterNumTextMapHash", chapter_tm_high, "Chapter number TextMap hash")
    chapter_group_cands = chapter_scope.fk_cands(
        chapter_ids, exclude={raw_chapter_id, *chapter_textmap}
    )
    if len(chapter_group_cands) > 1:
        chapter_group_scored = sorted(
            (
                (key, helpers.int_hit_stats(chapter_scope.rows, key, chapter_ids)[1])
                for key in chapter_group_cands
            ),
            key=lambda item: (-item[1], item[0]),
        )
        chapter_group_cands = dominant_leader(
            [(key, float(hits)) for key, hits in chapter_group_scored], 2
        )
    if chapter_group_cands or chapter_scope.has_override("groupId"):
        chapter_scope.resolve("groupId", chapter_group_cands, "Chapter group ID")
    chapter_image_cands = [
        key
        for key in chapter_scope.tm_cands(min_rate=0.05)
        if key not in chapter_scope.resolved.values()
    ]
    if chapter_image_cands or chapter_scope.has_override("chapterImageTitleTextMapHash"):
        chapter_scope.resolve(
            "chapterImageTitleTextMapHash",
            chapter_image_cands,
            "Chapter image title TextMap hash",
        )
    _finish(chapter_scope, ordered=False)

    quest_codex_scope = env.excel(schema_models.QUEST_CODEX_TABLE)
    raw_codex_id_cands = quest_codex_scope.unique_id_cands()
    raw_codex_chapter = quest_codex_scope.fk("chapterId", chapter_ids)
    raw_codex_quest = quest_codex_scope.fk("parentQuestId", quest_ids, exclude={raw_codex_chapter})
    codex_exclude = {raw_codex_chapter, raw_codex_quest}
    if len(raw_codex_id_cands) == 1 and raw_codex_id_cands[0] not in codex_exclude:
        codex_exclude.add(raw_codex_id_cands[0])
    codex_sort_cands = quest_codex_scope.pos_int_cands(exclude=codex_exclude)
    if len(codex_sort_cands) > 1:
        codex_sort_cands = [
            key for key in codex_sort_cands if key not in raw_codex_id_cands
        ] or codex_sort_cands
    quest_codex_scope.resolve("sortOrder", codex_sort_cands, "QuestCodex sortOrder")
    _finish(quest_codex_scope)

    activity_quest_scope = env.excel(schema_models.NEW_ACTIVITY_MAIN_QUEST_TABLE)
    activity_quest_scope.fk("activityType", activity_ids)
    activity_quest_scope.fk("questIdList", quest_ids, is_list=True)
    _finish(activity_quest_scope)

    def _resolve_talk_group(
        source_group: str,
        top_fk: tuple[str, set[int]] | None,
        nested_fks: Sequence[tuple[str, set[int], bool]],
        min_cov: float,
    ) -> tuple[SourceScope, dict[str, str]]:
        scope, talks_key = env.binoutput(source_group, "talks")
        raw_talks = scope.resolve("talks", [talks_key], "dominant dict_list container")
        if top_fk is not None:
            scope.fk(top_fk[0], top_fk[1])
        talks_scope = scope.nested(raw_talks)
        raw_fks = {
            name: talks_scope.fk(name, ids, is_list=is_list) for name, ids, is_list in nested_fks
        }
        pos_cands = talks_scope.pos_int_cands(min_coverage=min_cov)
        talks_scope.resolve("talks.id", pos_cands, "talk ID")
        talks_scope.resolve("talks.initDialog", pos_cands, "initDialog")
        _finish(scope)
        return talks_scope, raw_fks

    storyboard_stems = env.cache.storyboard_stems()
    storyboard_talks, storyboard_fks = _resolve_talk_group(
        schema_models.BINOUTPUT_STORYBOARD_GROUP,
        ("groupId", storyboard_stems),
        (("talks.npcId", npc_ids, True), ("talks.questId", storyboard_stems | quest_ids, False)),
        0.90,
    )
    raw_storyboard_npc = storyboard_fks["talks.npcId"]
    storyboard_npc_ids = {
        npc_id
        for talk in storyboard_talks.rows
        if isinstance(npc_val := talk.get(raw_storyboard_npc), list)
        for npc_id in npc_val
        if helpers.is_strict_int(npc_id)
    }
    storyboard_cond_ints = {
        int(item) if isinstance(item, str) else item
        for talk in storyboard_talks.rows
        for field_val in talk.values()
        if helpers.is_strict_dict_list(field_val)
        for cond in field_val
        for cond_val in cond.values()
        if isinstance(cond_val, list)
        for item in cond_val
        if (isinstance(item, str) and is_ascii_int(item)) or helpers.is_strict_int(item)
    }

    anecdote_scope = env.excel(schema_models.ANECDOTE_TABLE)
    anecdote_scope.fk("storyboardIds", storyboard_stems, is_list=True)
    anecdote_scope.fk("npcId", npc_ids & storyboard_npc_ids)
    anecdote_textmap = anecdote_scope.tm_cands()
    anecdote_rows = anecdote_scope.rows
    anecdote_scored = [
        (
            key,
            helpers.int_hit_stats(
                anecdote_rows, key, env.textmap_keys, positive_only=False, strict_int=True
            )[2],
            helpers.textmap_avg_length(anecdote_rows, key, env.textmap_lengths),
        )
        for key in anecdote_textmap
    ]
    max_anecdote_rate = max((rate for _, rate, _ in anecdote_scored), default=0.0)
    anecdote_full = sorted(
        [item for item in anecdote_scored if item[1] >= max(0.90, max_anecdote_rate - 0.05)]
        or anecdote_scored,
        key=lambda item: item[2],
    )
    anecdote_title_cands = (
        [anecdote_full[0][0]]
        if len(anecdote_full) >= 2
        and anecdote_full[0][2] > 0
        and anecdote_full[1][2] >= anecdote_full[0][2] * 1.5
        else [key for key, _, _ in anecdote_full]
    )
    raw_anecdote_title = anecdote_scope.resolve(
        "titleTextMapHash", anecdote_title_cands, "Anecdote title hash"
    )
    desc_pool = sorted(
        ((key, avg_len) for key, _, avg_len in anecdote_full if key != raw_anecdote_title),
        key=lambda item: item[1],
        reverse=True,
    )
    anecdote_scope.resolve(
        "descTextMapHash",
        dominant_leader(desc_pool, 1.5, require_positive_second=True),
        "Anecdote desc hash",
    )
    anecdote_ids = anecdote_scope.unique_id_cands(exclude=set(anecdote_textmap))
    if len(anecdote_ids) > 1 and storyboard_cond_ints:
        anecdote_ids = [
            key
            for key in anecdote_ids
            if helpers.int_hit_stats(anecdote_rows, key, storyboard_cond_ints)[2]
            >= env.cfg.min_fk_join_rate
        ] or anecdote_ids
    anecdote_scope.resolve("id", anecdote_ids, "Anecdote ID")
    _finish(anecdote_scope)

    reminder_scope = env.excel(schema_models.REMINDER_TABLE)
    reminder_textmap = reminder_scope.tm_cands()
    raw_reminder_id = reminder_scope.unique_id(exclude=set(reminder_textmap))
    reminder_scope.fk(
        "nextReminderId",
        helpers.collect_int_ids(reminder_scope.rows, raw_reminder_id),
        exclude={raw_reminder_id, *reminder_textmap},
    )
    reminder_cardinality = sorted(
        (
            (
                key,
                float(
                    len(
                        {
                            val
                            for row in reminder_scope.rows
                            if helpers.is_strict_int(val := row.get(key)) and val != 0
                        }
                    )
                ),
            )
            for key in reminder_textmap
        ),
        key=lambda item: item[1],
        reverse=True,
    )
    reminder_content, reminder_speaker = split_pair_by_ratio(
        reminder_cardinality, 2, require_positive=True
    )
    reminder_scope.resolve("contentTextMapHash", reminder_content, "Reminder content hash")
    reminder_scope.resolve("speakerTextMapHash", reminder_speaker, "Reminder speaker hash")
    _finish(reminder_scope)

    talk_excel_scope = env.excel(schema_models.TALK_EXCEL_TABLE)
    talk_excel_tm = set(talk_excel_scope.tm_cands())
    talk_excel_scope.str_prefix("loadType", "TALK_")
    raw_talk_excel_id = talk_excel_scope.unique_id(exclude=talk_excel_tm)
    talk_excel_pos = talk_excel_scope.pos_int_cands(exclude=talk_excel_tm | {raw_talk_excel_id})
    talk_excel_scope.resolve("questId", talk_excel_pos, "quest/activity ID")
    talk_excel_scope.resolve("initDialog", talk_excel_pos, "initDialog node ID")
    _finish(talk_excel_scope)

    for talk_group, max_files, optional_title, optional_icon in (
        (schema_models.BINOUTPUT_TALK_GROUP, env.cfg.talk_sample_size, False, False),
        (schema_models.BINOUTPUT_TALK_COOP_GROUP, None, True, True),
    ):
        talk_scope, dialog_list_key = env.binoutput(talk_group, "dialogList", max_files=max_files)
        raw_dialog_list = talk_scope.resolve(
            "dialogList", [dialog_list_key], "dominant dialogList container"
        )
        talk_scope.resolve("talkId", talk_scope.pos_int_cands(min_coverage=0.90), "talkId")
        type_cands = [
            key
            for key in talk_scope.profile.keys_of_kind("str")
            if {val for row in talk_scope.rows if isinstance(val := row.get(key), str) and val}
            & _TALK_TYPES
        ]
        talk_scope.resolve("type", type_cands, "Talk type enum")
        _resolve_dialog_list_fields(
            talk_scope.nested(raw_dialog_list),
            optional_title=optional_title,
            optional_option_icon=optional_icon,
        )
        _finish(talk_scope, ordered=False)

    (
        quest_bin_scope,
        dom_subquest_key,
        subquest_cands,
        talks_cands,
        dialog_cands,
        nested_by_key,
    ) = _select_quest_docs_cluster(env, quest_ids)
    quest_bin_scope.fk("id", quest_ids)
    raw_subquests = quest_bin_scope.resolve(
        "subQuests",
        subquest_cands or ([dom_subquest_key] if dom_subquest_key else []),
        "subQuests container",
    )
    subquest_scope = quest_bin_scope.nested(raw_subquests, precomputed=nested_by_key)
    subquest_ranked = subquest_scope.tm_ranked()
    subquest_textmap = [key for key, _ in subquest_ranked]
    raw_subquest_id = subquest_scope.fk(
        "subQuests.subId", quest_ids, divisor=100, exclude=set(subquest_textmap)
    )
    subquest_scope.resolve(
        "subQuests.order",
        subquest_scope.pos_int_cands(exclude=set(subquest_textmap) | {raw_subquest_id}),
        "subquest order",
    )
    subquest_desc, subquest_step = split_pair_by_ratio(subquest_ranked, 2)
    subquest_scope.resolve("subQuests.descTextMapHash", subquest_desc, "subquest desc hash")
    subquest_scope.resolve("subQuests.stepDescTextMapHash", subquest_step, "subquest stepDesc hash")
    show_type_scored = sorted(
        (
            (key, float(hits))
            for key in subquest_scope.profile.keys_of_kind("str")
            if (hits := sum(1 for row in subquest_scope.rows if row.get(key) == "QUEST_HIDDEN")) > 0
        ),
        key=lambda item: (-item[1], item[0]),
    )
    show_type_cands = dominant_leader(show_type_scored, 2)
    if show_type_cands or subquest_scope.has_override("subQuests.showType"):
        subquest_scope.resolve("subQuests.showType", show_type_cands, "QUEST_HIDDEN showType enum")

    def _resolve_cond(
        parent: SourceScope,
        field_name: str,
        prefix: str,
        param_kind: schema_models.FieldKind,
        *,
        comb_field: str | None = None,
    ) -> None:
        cands, by_key = parent.find_nested_by_prefix("dict_list", prefix)
        raw_cond = parent.resolve(field_name, cands, f"{field_name} container")
        if comb_field is not None:
            parent.str_prefix(comb_field, "LOGIC_")
        cond_scope = parent.nested(raw_cond, precomputed=by_key)
        cond_scope.str_prefix(f"{field_name}.type", prefix)
        cond_scope.resolve(
            f"{field_name}.param",
            cond_scope.profile.keys_of_kind(param_kind),
            f"{field_name} param",
        )

    _resolve_cond(subquest_scope, "subQuests.finishCond", "QUEST_CONTENT_", "int_list")

    quest_talks_scope = quest_bin_scope.nested(
        quest_bin_scope.resolve("talks", talks_cands, "talks container"), precomputed=nested_by_key
    )
    quest_talks_pos = quest_talks_scope.pos_int_cands(min_coverage=0.80)
    raw_quest_talk_id = quest_talks_scope.resolve("talks.id", quest_talks_pos, "Quest talk ID")
    quest_talks_scope.resolve("talks.initDialog", quest_talks_pos, "Quest talk initDialog")
    quest_talks_scope.fk(
        "talks.nextTalks",
        helpers.collect_int_ids(quest_talks_scope.rows, raw_quest_talk_id, positive_only=True),
        is_list=True,
        min_rate=0.50,
    )
    _resolve_cond(
        quest_talks_scope,
        "talks.beginCond",
        "QUEST_COND_",
        "str_list",
        comb_field="talks.beginCondComb",
    )

    raw_quest_dialogs = quest_bin_scope.resolve(
        "dialogList", dialog_cands, "Quest dialogList container"
    )
    _resolve_dialog_list_fields(
        quest_bin_scope.nested(raw_quest_dialogs, precomputed=nested_by_key),
        optional_title=True,
        optional_option_icon=True,
    )
    _finish(quest_bin_scope, ordered=False)

    _resolve_talk_group(
        schema_models.BINOUTPUT_ACTIVITY_GROUP, ("activityId", activity_ids), (), 0.80
    )
    _resolve_talk_group(
        schema_models.BINOUTPUT_GADGET_GROUP, None, (("talks.questId", quest_ids, False),), 0.80
    )

    codex_scope, codex_subquests_key = env.binoutput(
        schema_models.BINOUTPUT_CODEX_QUEST_GROUP, "subQuests"
    )
    raw_codex_subquests = codex_scope.resolve(
        "subQuests", [codex_subquests_key], "CodexQuest subQuests container"
    )
    codex_scope.fk("mainQuestId", quest_ids)
    codex_sub_scope = codex_scope.nested(raw_codex_subquests)
    codex_title_dict_cands = [
        key
        for key in codex_sub_scope.profile.keys_of_kind("dict")
        if codex_sub_scope.with_rows(
            helpers.extract_nested_rows(codex_sub_scope.rows, [key])
        ).tm_cands()
    ]
    raw_codex_title = codex_sub_scope.resolve(
        "subQuests.subQuestTitle", codex_title_dict_cands, "CodexQuest subQuestTitle dict"
    )
    codex_title_scope = codex_sub_scope.nested(raw_codex_title)
    codex_title_scope.resolve(
        "subQuests.subQuestTitle.textId",
        codex_title_scope.tm_cands(),
        "CodexQuest subQuestTitle textId",
    )
    raw_codex_items = codex_sub_scope.resolve(
        "subQuests.items",
        list(codex_sub_scope.profile.keys_of_kind("dict_list")),
        "CodexQuest items container",
    )
    codex_item_scope = codex_sub_scope.nested(raw_codex_items)
    raw_codex_item_id = codex_item_scope.resolve(
        "subQuests.items.itemId",
        codex_item_scope.pos_int_cands(min_coverage=0.90),
        "Codex itemId",
    )
    codex_item_ids = helpers.collect_int_ids(
        codex_item_scope.rows, raw_codex_item_id, positive_only=True
    )
    raw_codex_next_item = codex_item_scope.fk(
        "subQuests.items.nextItemId",
        codex_item_ids,
        exclude={raw_codex_item_id},
        min_rate=0.50,
    )
    codex_next_list_cands = codex_item_scope.fk_cands(codex_item_ids, is_list=True, min_rate=0.50)
    if codex_next_list_cands or codex_item_scope.has_override("subQuests.items.nextItemIdList"):
        codex_item_scope.resolve(
            "subQuests.items.nextItemIdList", codex_next_list_cands, "Codex nextItemIdList"
        )
    cutscene_raw_docs = env.cache.binoutput_group_docs(schema_models.BINOUTPUT_CUTSCENE_GROUP)
    cutscene_stems = {
        int(stem)
        for path, _ in cutscene_raw_docs
        if is_ascii_int(stem := path.rsplit("/", 1)[-1].removesuffix(".json"))
    }
    codex_cutscene_cands = codex_item_scope.fk_cands(
        cutscene_stems,
        exclude={raw_codex_item_id, raw_codex_next_item},
        min_rate=0.50,
    )
    if codex_cutscene_cands or codex_item_scope.has_override("subQuests.items.cutsceneIndex"):
        codex_item_scope.resolve(
            "subQuests.items.cutsceneIndex", codex_cutscene_cands, "Codex cutsceneIndex"
        )
    codex_dialog_scored: list[tuple[str, float]] = []
    for key in codex_item_scope.profile.keys_of_kind("dict_list"):
        if not (items := helpers.extract_nested_rows(codex_item_scope.rows, [key])):
            continue
        sub_scope = codex_item_scope.with_rows(items)
        if not sub_scope.pos_int_cands(min_coverage=0.90):
            continue
        if any(
            sub_scope.with_rows(helpers.extract_nested_rows(items, [dkey])).tm_cands()
            for dkey in sub_scope.profile.keys_of_kind("dict")
        ):
            codex_dialog_scored.append((key, float(len(items))))
    codex_dialog_list_cands = dominant_leader(codex_dialog_scored, 2)
    raw_codex_dialogs = codex_item_scope.resolve(
        "subQuests.items.dialogs", codex_dialog_list_cands, "Codex dialogs container"
    )
    codex_dialog_scope = codex_item_scope.nested(raw_codex_dialogs)
    codex_dialog_next_cands = codex_dialog_scope.fk_cands(codex_item_ids, min_rate=0.50)
    codex_sound_exclude: set[str] = set()
    if codex_dialog_next_cands or codex_dialog_scope.has_override(
        "subQuests.items.dialogs.nextItemId"
    ):
        raw_dialog_next = codex_dialog_scope.resolve(
            "subQuests.items.dialogs.nextItemId",
            codex_dialog_next_cands,
            "Codex dialog nextItemId",
        )
        codex_sound_exclude.add(raw_dialog_next)
    codex_dialog_scope.resolve(
        "subQuests.items.dialogs.soundId",
        codex_dialog_scope.pos_int_cands(min_coverage=0.90, exclude=codex_sound_exclude),
        "Codex dialog soundId",
    )
    codex_sound_type_cands = [
        key
        for key in codex_dialog_scope.profile.keys_of_kind("str")
        if any(row.get(key) == "Reminder" for row in codex_dialog_scope.rows)
    ]
    if codex_sound_type_cands or codex_dialog_scope.has_override(
        "subQuests.items.dialogs.soundType"
    ):
        codex_dialog_scope.resolve(
            "subQuests.items.dialogs.soundType",
            codex_sound_type_cands,
            "Codex dialog soundType",
        )
    codex_dialog_text_cands = [
        key
        for key in codex_dialog_scope.profile.keys_of_kind("dict")
        if codex_dialog_scope.with_rows(
            helpers.extract_nested_rows(codex_dialog_scope.rows, [key])
        ).tm_cands()
    ]
    raw_codex_dialog_text = codex_dialog_scope.resolve(
        "subQuests.items.dialogs.text", codex_dialog_text_cands, "Codex dialog text dict"
    )
    codex_dialog_text_scope = codex_dialog_scope.nested(raw_codex_dialog_text)
    codex_dialog_text_scope.resolve(
        "subQuests.items.dialogs.text.textId",
        codex_dialog_text_scope.tm_cands(),
        "Codex dialog textId",
    )
    _finish(codex_scope, ordered=False)

    loc_rows = env.cache.excel_rows(schema_models.LOCALIZATION_TABLE)
    loc_id_key = env.sources_out[schema_models.LOCALIZATION_TABLE].fields["id"]
    loc_ids = helpers.collect_int_ids(loc_rows, loc_id_key, positive_only=True)
    cutscene_docs_all = [doc for _, doc in cutscene_raw_docs]
    cutscene_video_docs = [
        doc
        for doc in cutscene_docs_all
        if any(
            isinstance(norm_val, dict)
            and any(
                isinstance(vc_val, dict)
                and any(
                    isinstance(field_val, str) and field_val.lower().endswith(".usm")
                    for field_val in vc_val.values()
                )
                for vc_val in norm_val.values()
            )
            for norm_val in doc.values()
        )
    ]
    cutscene_scope = env.scope(
        schema_models.BINOUTPUT_CUTSCENE_GROUP, cutscene_video_docs or cutscene_docs_all
    )
    raw_cutscene_normal = cutscene_scope.resolve(
        "normal",
        list(cutscene_scope.profile.keys_of_kind("dict")),
        "Cutscene normal dict",
    )
    cutscene_normal_scope = cutscene_scope.nested(raw_cutscene_normal)
    vc_cands = [
        key
        for key in cutscene_normal_scope.profile.keys_of_kind("dict")
        if any(
            isinstance(val, str) and val.lower().endswith(".usm")
            for vc_row in helpers.extract_nested_rows(cutscene_normal_scope.rows, [key])
            for val in vc_row.values()
        )
    ]
    raw_vc = cutscene_normal_scope.resolve(
        "normal.videoConfig", vc_cands, "Cutscene videoConfig dict"
    )
    vc_scope = cutscene_normal_scope.nested(raw_vc)
    usm_str_scored = sorted(
        (
            (
                key,
                sum(
                    1
                    for row in vc_scope.rows
                    if isinstance(val := row.get(key), str) and val.lower().endswith(".usm")
                ),
            )
            for key in vc_scope.profile.keys_of_kind("str")
        ),
        key=lambda item: (-item[1], item[0]),
    )
    usm_str_scored = [(key, cnt) for key, cnt in usm_str_scored if cnt > 0]
    usm_str_cands = [key for key, _ in usm_str_scored]
    primary_video_cands = (
        [usm_str_scored[0][0]]
        if len(usm_str_scored) >= 2 and usm_str_scored[0][1] > usm_str_scored[1][1]
        else usm_str_cands
    )
    raw_video_name = vc_scope.resolve(
        "normal.videoConfig.videoName", primary_video_cands, "Cutscene videoName"
    )
    other_video_cands = [key for key in usm_str_cands if key != raw_video_name]
    if other_video_cands or vc_scope.has_override("normal.videoConfig.videoNameOther"):
        vc_scope.resolve(
            "normal.videoConfig.videoNameOther", other_video_cands, "Cutscene videoNameOther"
        )
    sub_id_cands = vc_scope.fk_cands(loc_ids, min_rate=0.50)
    sub_id_scored = sorted(
        ((key, helpers.int_hit_stats(vc_scope.rows, key, loc_ids)[1]) for key in sub_id_cands),
        key=lambda item: (-item[1], item[0]),
    )
    primary_sub_cands = (
        [sub_id_scored[0][0]]
        if len(sub_id_scored) >= 2 and sub_id_scored[0][1] > sub_id_scored[1][1]
        else sub_id_cands
    )
    raw_sub_id = vc_scope.resolve(
        "normal.videoConfig.subtitleId", primary_sub_cands, "Cutscene subtitleId"
    )
    other_sub_cands = [key for key in sub_id_cands if key != raw_sub_id]
    if other_sub_cands or vc_scope.has_override("normal.videoConfig.subtitleIdOther"):
        vc_scope.resolve(
            "normal.videoConfig.subtitleIdOther", other_sub_cands, "Cutscene subtitleIdOther"
        )
    _finish(cutscene_scope, ordered=False)
