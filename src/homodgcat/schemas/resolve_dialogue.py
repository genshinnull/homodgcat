from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from homodgcat.core.types import QUEST_FAMILIES, is_ascii_int
from homodgcat.schemas import helpers
from homodgcat.schemas import models as schema_models
from homodgcat.schemas.solver import ResolverEnv, SourceScope, dominant_leader, split_pair_by_ratio

_TALK_TYPES: frozenset[str] = frozenset(
    {"FREE", "NARRATOR", "COOP", "ACTIVITY", "GADGET", "BLOSSOM", "SCENERY", "QUEST", "FURNITURE"}
)
_ANECDOTE_COND_TYPE = "QUEST_COND_ANECDOTE_STATE_EQUALS"
_CODEX_GENDER_ITEM_TYPE = "SingleDialogGender"
_CODEX_SPEAKER_TEXT_TYPES: frozenset[str] = frozenset({"SpeakerPlayer", "SpeakerKnown"})
_VOICE_TRIGGERS: frozenset[str] = frozenset({"Dialog", "DungeonReminder"})
_VOICE_GENDERS: frozenset[int] = frozenset({0, 1, 2})


def _dominant_npc_list_cands(
    scope: SourceScope, npc_ids: set[int], *, exclude: set[str] | None = None
) -> list[str]:
    if not npc_ids:
        return []
    cands = scope.fk_cands(npc_ids, is_list=True, exclude=exclude)
    if len(cands) <= 1:
        return cands
    scored = sorted(
        (
            (
                key,
                float(helpers.int_list_fk_stats(scope.rows, key, npc_ids, strict_int_list=True)[1]),
            )
            for key in cands
        ),
        key=lambda item: (-item[1], item[0]),
    )
    return dominant_leader(scored, 2)


def _freestyle_dic_cands(scope: SourceScope, npc_ids: set[int], min_rate: float) -> list[str]:
    if not npc_ids:
        return []
    cands: list[str] = []
    for key in scope.profile.keys_of_kind("dict"):
        total_entries = 0
        list_int_entries = 0
        key_npc_hits = 0
        non_empty_val_lists = 0
        val_npc_hits = 0
        for doc in scope.rows:
            val = doc.get(key)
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
        if total_entries > 0 and list_int_entries == total_entries:
            key_rate = key_npc_hits / total_entries
            val_rate = val_npc_hits / non_empty_val_lists if non_empty_val_lists else 0.0
            if key_rate >= min_rate or val_rate >= min_rate:
                cands.append(key)
    return cands


def _resolve_dialog_list_fields(
    dialog_scope: SourceScope,
    *,
    title_mode: Literal["required", "optional", "skip"],
    optional_option_icon: bool,
) -> set[int]:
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
    if option_cands or not optional_option_icon:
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
    dialog_ids = helpers.collect_int_ids(dialog_scope.rows, raw_dialog_id, positive_only=True)
    dialog_scope.fk(
        "dialogList.nextDialogs",
        dialog_ids,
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
    if title_mode != "skip":
        title_cands = dominant_leader(
            [item for item in remaining if item[0] != raw_role_name and item[1] >= min_title_hits],
            5,
        )
        if title_cands or title_mode == "required":
            dialog_scope.resolve(
                "dialogList.talkTitleTextMapHash", title_cands, "speaker title TextMap hash"
            )
    return dialog_ids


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
    quest_docs, dom_subquest_key = helpers.select_dominant_binoutput_docs(quest_raw_docs)
    quest_scope = env.scope(schema_models.BINOUTPUT_QUEST_GROUP, quest_docs)
    subquest_cands, talks_cands, dialog_cands, nested_by_key = _classify_quest_containers(
        quest_scope, quest_ids
    )
    if not subquest_cands:
        docs_by_key: dict[str, list[dict[str, object]]] = {}
        for doc in quest_raw_docs:
            for key, val in doc.items():
                if val and helpers.is_strict_dict_list(val):
                    docs_by_key.setdefault(key, []).append(doc)
        valid_clusters = [
            (
                not bool(item_scope.find_nested_by_prefix("dict_list", "QUEST_COND_")[0]),
                len(cluster_docs),
                key,
                cluster_docs,
            )
            for key, cluster_docs in docs_by_key.items()
            if (items := helpers.extract_nested_rows(cluster_docs, [key]))
            and (item_scope := quest_scope.with_rows(items)).fk_cands(quest_ids, divisor=100)
        ]
        if valid_clusters:
            valid_clusters.sort(key=lambda item: (not item[0], -item[1], item[2]))
            _, _, dom_subquest_key, quest_docs = valid_clusters[0]
            quest_scope = env.scope(schema_models.BINOUTPUT_QUEST_GROUP, quest_docs)
            subquest_cands, talks_cands, dialog_cands, nested_by_key = _classify_quest_containers(
                quest_scope, quest_ids
            )
    required_element_keys = helpers.detect_required_element_keys(quest_docs, dom_subquest_key)
    if required_element_keys:
        quest_docs = [
            doc
            for doc in quest_docs
            if helpers.doc_matches_required_element_keys(
                doc, dom_subquest_key, required_element_keys
            )
        ]
        quest_scope = env.scope(
            schema_models.BINOUTPUT_QUEST_GROUP,
            quest_docs,
            required_element_keys=required_element_keys,
        )
        subquest_cands, talks_cands, dialog_cands, nested_by_key = _classify_quest_containers(
            quest_scope, quest_ids
        )
    return quest_scope, dom_subquest_key, subquest_cands, talks_cands, dialog_cands, nested_by_key


def _has_wem_dict_list(val: object) -> bool:
    if not helpers.is_strict_dict_list(val) or not val:
        return False
    return any(
        isinstance(field_val, str) and field_val.lower().endswith(".wem")
        for item in val
        for field_val in item.values()
    )


def _resolve_voice_items_schema(env: ResolverEnv, *, voice_target_ids: set[int]) -> None:
    raw_entries = [
        doc for _, doc in env.cache.binoutput_group_docs(schema_models.BINOUTPUT_VOICE_ITEMS_GROUP)
    ]
    clusters: dict[tuple[str, str], list[dict[str, object]]] = {}
    for entry in raw_entries:
        trig_key = next(
            (key for key, val in entry.items() if isinstance(val, str) and val in _VOICE_TRIGGERS),
            None,
        )
        if trig_key is None:
            continue
        sources_key = next(
            (key for key, val in entry.items() if _has_wem_dict_list(val)),
            None,
        )
        if sources_key is None:
            continue
        clusters.setdefault((trig_key, sources_key), []).append(entry)
    if not clusters:
        return

    dom_pair = min(clusters, key=lambda pair: (-len(clusters[pair]), pair))
    voice_docs = clusters[dom_pair]
    voice_scope = env.scope(schema_models.BINOUTPUT_VOICE_ITEMS_GROUP, voice_docs)

    trig_cands = [
        key
        for key in voice_scope.profile.keys_of_kind("str")
        if any(row.get(key) in _VOICE_TRIGGERS for row in voice_scope.rows)
    ]
    voice_scope.resolve("gameTrigger", trig_cands, "Dialog/DungeonReminder trigger enum")

    sources_cands = [
        key
        for key in voice_scope.profile.keys_of_kind("dict_list")
        if any(
            isinstance(field_val, str) and field_val.lower().endswith(".wem")
            for item in helpers.extract_nested_rows(voice_scope.rows, [key])
            for field_val in item.values()
        )
    ]
    raw_sources = voice_scope.resolve("sourceNames", sources_cands, ".wem sourceNames container")

    arg_cands = voice_scope.pos_int_cands(min_coverage=0.80)
    if len(arg_cands) > 1 and voice_target_ids:
        fk_scored = sorted(
            (
                (key, float(hits))
                for key in arg_cands
                if (
                    hits := helpers.int_hit_stats(
                        voice_scope.rows, key, voice_target_ids, strict_int=True
                    )[1]
                )
                > 0
            ),
            key=lambda item: (-item[1], item[0]),
        )
        if fk_scored:
            arg_cands = dominant_leader(fk_scored, 2)
    if len(arg_cands) > 1:
        large_int_cands = [
            key
            for key in arg_cands
            if any(
                helpers.is_strict_int(val := row.get(key)) and val >= 100
                for row in voice_scope.rows
            )
        ]
        if large_int_cands:
            arg_cands = large_int_cands
    if len(arg_cands) > 1:
        uniq_scored = sorted(
            (
                (
                    key,
                    float(len(helpers.collect_int_ids(voice_scope.rows, key, positive_only=True))),
                )
                for key in arg_cands
            ),
            key=lambda item: (-item[1], item[0]),
        )
        arg_cands = dominant_leader(uniq_scored, 2)
    voice_scope.resolve("gameTriggerArgs", arg_cands, "voice dialog/reminder ID")

    sources_scope = voice_scope.nested(raw_sources)
    wem_cands = [
        key
        for key in sources_scope.profile.keys_of_kind("str")
        if any(
            isinstance(val := row.get(key), str) and val.lower().endswith(".wem")
            for row in sources_scope.rows
        )
    ]
    sources_scope.resolve("sourceNames.sourceFileName", wem_cands, ".wem sourceFileName")

    avatar_cands = sources_scope.str_prefix_cands("Switch_")
    raw_avatar = (
        sources_scope.resolve("sourceNames.avatarName", avatar_cands, "Switch_* avatarName")
        if avatar_cands
        else None
    )

    gender_pool: list[tuple[str, set[int]]] = []
    for key in sources_scope.profile.keys_of_kind("int"):
        vals = {val for row in sources_scope.rows if helpers.is_strict_int(val := row.get(key))}
        if vals and vals <= _VOICE_GENDERS and (vals & {1, 2}):
            gender_pool.append((key, vals))
    gender_cands = [key for key, vals in gender_pool if 2 in vals or 0 in vals]
    if not gender_cands and raw_avatar is not None:
        gender_cands = [
            key
            for key, _ in gender_pool
            if any(
                row.get(raw_avatar) == "Switch_heroine" and row.get(key) == 1
                for row in sources_scope.rows
            )
            and any(row.get(key) is None for row in sources_scope.rows)
        ]
    if gender_cands:
        sources_scope.resolve("sourceNames.gender", gender_cands, "Switch_hero/heroine gender int")

    env.finish(voice_scope)


def resolve_dialogue_schemas(env: ResolverEnv) -> None:
    def _finish(scope: SourceScope, *, ordered: bool = True) -> None:
        env.finish(scope, schema_models.DIALOGUE_SOURCES[scope.source_path] if ordered else None)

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
    if env.cache.has_excel_table(schema_models.GADGET_TABLE):
        _resolve_id_and_name(schema_models.GADGET_TABLE, "id", min_tm_rate=0.01)
    activity_ids: set[int] = (
        _resolve_id_and_name(schema_models.NEW_ACTIVITY_TABLE, "activityId")
        if env.cache.has_excel_table(schema_models.NEW_ACTIVITY_TABLE)
        else set()
    )

    chapter_scope: SourceScope | None = None
    chapter_ranked: list[tuple[str, float]] = []
    chapter_textmap: list[str] = []
    raw_chapter_id = ""
    chapter_ids: set[int] = set()
    if env.cache.has_excel_table(schema_models.CHAPTER_TABLE):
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
    if chapter_ids:
        raw_quest_chapter = quest_excel.fk(
            "chapterId", chapter_ids, exclude={raw_quest_id, *quest_textmap}
        )
    else:
        raw_quest_chapter = quest_excel.resolve(
            "chapterId",
            quest_excel.pos_int_cands(exclude={raw_quest_id, *quest_textmap}),
            "chapterId",
        )
    if activity_ids:
        raw_quest_activity = quest_excel.fk(
            "activityId", activity_ids, exclude={raw_quest_id, raw_quest_chapter, *quest_textmap}
        )
    else:
        raw_quest_activity = quest_excel.resolve(
            "activityId",
            quest_excel.pos_int_cands(exclude={raw_quest_id, raw_quest_chapter, *quest_textmap}),
            "activityId",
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

    if chapter_scope is not None:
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
        chapter_scope.resolve(
            "chapterTitleTextMapHash", chapter_tm_high, "Chapter title TextMap hash"
        )
        chapter_scope.resolve(
            "chapterNumTextMapHash", chapter_tm_high, "Chapter number TextMap hash"
        )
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
        if chapter_group_cands:
            chapter_scope.resolve("groupId", chapter_group_cands, "Chapter group ID")
        chapter_image_cands = [
            key
            for key in chapter_scope.tm_cands(min_rate=0.05)
            if key not in chapter_scope.resolved.values()
        ]
        if chapter_image_cands:
            chapter_scope.resolve(
                "chapterImageTitleTextMapHash",
                chapter_image_cands,
                "Chapter image title TextMap hash",
            )
        _finish(chapter_scope, ordered=False)

    if env.cache.has_excel_table(schema_models.QUEST_CODEX_TABLE) and chapter_ids:
        quest_codex_scope = env.excel(schema_models.QUEST_CODEX_TABLE)
        raw_codex_id_cands = quest_codex_scope.unique_id_cands()
        raw_codex_chapter = quest_codex_scope.fk("chapterId", chapter_ids)
        raw_codex_quest = quest_codex_scope.fk(
            "parentQuestId", quest_ids, exclude={raw_codex_chapter}
        )
        codex_exclude = {raw_codex_chapter, raw_codex_quest}
        if len(raw_codex_id_cands) == 1 and raw_codex_id_cands[0] not in codex_exclude:
            codex_exclude.add(raw_codex_id_cands[0])
        codex_sort_cands = quest_codex_scope.pos_int_cands(exclude=codex_exclude)
        quest_codex_scope.resolve("sortOrder", codex_sort_cands, "QuestCodex sortOrder")
        _finish(quest_codex_scope)

    if env.cache.has_excel_table(schema_models.NEW_ACTIVITY_MAIN_QUEST_TABLE) and activity_ids:
        activity_quest_scope = env.excel(schema_models.NEW_ACTIVITY_MAIN_QUEST_TABLE)
        activity_quest_scope.fk("activityType", activity_ids)
        activity_quest_scope.fk("questIdList", quest_ids, is_list=True)
        _finish(activity_quest_scope)

    talk_excel_scope = env.excel(schema_models.TALK_EXCEL_TABLE)
    talk_excel_tm = set(talk_excel_scope.tm_cands())
    raw_talk_load_type = talk_excel_scope.str_prefix("loadType", "TALK_")
    raw_talk_excel_id = talk_excel_scope.unique_id(exclude=talk_excel_tm)
    talk_excel_pos = talk_excel_scope.pos_int_cands(exclude=talk_excel_tm | {raw_talk_excel_id})
    raw_talk_quest_id = talk_excel_scope.resolve("questId", talk_excel_pos, "quest/activity ID")
    raw_talk_init_dialog = talk_excel_scope.resolve(
        "initDialog", talk_excel_pos, "initDialog node ID"
    )
    talk_excel_ids = helpers.collect_int_ids(
        talk_excel_scope.rows, raw_talk_excel_id, positive_only=True
    )
    talk_excel_init_dialogs = helpers.collect_int_ids(
        talk_excel_scope.rows, raw_talk_init_dialog, positive_only=True
    )
    talk_npc_cands = _dominant_npc_list_cands(talk_excel_scope, npc_ids)
    if talk_npc_cands:
        talk_excel_scope.resolve("npcId", talk_npc_cands, "TalkExcel npcId")
    talk_bc_by_key: dict[str, list[dict[str, object]]] = {}
    for key in talk_excel_scope.profile.keys_of_kind("dict_list"):
        if not (cond_rows := helpers.extract_nested_rows(talk_excel_scope.rows, [key])):
            continue
        cond_profile = env.cache.source_profile(cond_rows)
        if any(
            any(row.get(sk) == _ANECDOTE_COND_TYPE for row in cond_rows)
            for sk in cond_profile.keys_of_kind("str")
        ):
            talk_bc_by_key[key] = cond_rows
    if talk_bc_by_key:
        raw_talk_bc = talk_excel_scope.resolve(
            "beginCond", list(talk_bc_by_key), "TalkExcel beginCond container"
        )
        talk_bc_scope = talk_excel_scope.nested(raw_talk_bc, precomputed=talk_bc_by_key)
        talk_bc_type_cands = [
            key
            for key in talk_bc_scope.profile.keys_of_kind("str")
            if any(row.get(key) == _ANECDOTE_COND_TYPE for row in talk_bc_scope.rows)
        ]
        talk_bc_scope.resolve("beginCond.type", talk_bc_type_cands, "TalkExcel beginCond type")
        talk_bc_param_cands = list(talk_bc_scope.profile.keys_of_kind("str_list"))
        if talk_bc_param_cands:
            talk_bc_scope.resolve(
                "beginCond.param", talk_bc_param_cands, "TalkExcel beginCond param"
            )
    _finish(talk_excel_scope, ordered=False)

    talk_storyboard_quest_ids = {
        qid
        for row in talk_excel_scope.rows
        if row.get(raw_talk_load_type) == "TALK_STORYBOARD"
        and helpers.is_strict_int(qid := row.get(raw_talk_quest_id))
        and qid > 0
    }

    def _resolve_talk_id_and_init(
        talks_scope: SourceScope,
        pos_cands: Sequence[str],
        *,
        fallback_quest_ids: set[int] | None = None,
    ) -> str:
        pos_set = set(pos_cands)
        id_cands = [
            key for key in talks_scope.fk_cands(talk_excel_ids, min_rate=0.50) if key in pos_set
        ]
        if not id_cands and fallback_quest_ids:
            id_cands = [
                key
                for key in talks_scope.fk_cands(fallback_quest_ids, divisor=100, min_rate=0.50)
                if key in pos_set
            ]
        raw_tid = talks_scope.resolve("talks.id", id_cands or pos_cands, "talk ID")
        init_cands = [
            key
            for key in talks_scope.fk_cands(
                talk_excel_init_dialogs, exclude={raw_tid}, min_rate=0.50
            )
            if key in pos_set
        ]
        talks_scope.resolve("talks.initDialog", init_cands or pos_cands, "initDialog")
        return raw_tid

    def _resolve_talk_group(
        source_group: str,
        top_fk: tuple[str, set[int]] | None,
        nested_fks: Sequence[tuple[str, set[int], bool]],
        min_cov: float,
    ) -> None:
        scope, talks_key = env.binoutput(source_group)
        raw_talks = scope.resolve("talks", [talks_key], "dominant dict_list container")
        if top_fk is not None:
            scope.fk(top_fk[0], top_fk[1])
        talks_scope = scope.nested(raw_talks)
        for name, ids, is_list in nested_fks:
            talks_scope.fk(name, ids, is_list=is_list)
        pos_cands = talks_scope.pos_int_cands(min_coverage=min_cov)
        _resolve_talk_id_and_init(talks_scope, pos_cands)
        _finish(scope)

    storyboard_stems: set[int] = set()
    if env.cache.has_binoutput_group(schema_models.BINOUTPUT_STORYBOARD_GROUP):
        storyboard_stems = env.cache.storyboard_stems()
        _resolve_talk_group(
            schema_models.BINOUTPUT_STORYBOARD_GROUP,
            None,
            (("talks.questId", storyboard_stems | quest_ids, False),),
            0.90,
        )

    if env.cache.has_excel_table(schema_models.ANECDOTE_TABLE):
        anecdote_scope = env.excel(schema_models.ANECDOTE_TABLE)
        storyboard_targets = storyboard_stems or talk_storyboard_quest_ids
        if storyboard_targets:
            anecdote_scope.fk("storyboardIds", storyboard_targets, is_list=True)
        else:
            anecdote_sb_exclude = set(anecdote_scope.fk_cands(npc_ids, is_list=True)) | set(
                anecdote_scope.fk_cands(env.textmap_keys, is_list=True)
            )
            anecdote_sb_cands = [
                key
                for key in anecdote_scope.profile.keys_of_kind("int_list")
                if key not in anecdote_sb_exclude
            ] or list(anecdote_scope.profile.keys_of_kind("int_list"))
            anecdote_scope.resolve("storyboardIds", anecdote_sb_cands, "Anecdote storyboardIds")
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
        anecdote_scope.unique_id(exclude=set(anecdote_textmap))
        _finish(anecdote_scope)

    reminder_ids: set[int] = set()
    if env.cache.has_excel_table(schema_models.REMINDER_TABLE):
        reminder_scope = env.excel(schema_models.REMINDER_TABLE)
        reminder_textmap = reminder_scope.tm_cands()
        raw_reminder_id = reminder_scope.unique_id(exclude=set(reminder_textmap))
        reminder_ids = helpers.collect_int_ids(reminder_scope.rows, raw_reminder_id)
        next_rem_cands = reminder_scope.fk_cands(
            reminder_ids,
            exclude={raw_reminder_id, *reminder_textmap},
        )
        if len(next_rem_cands) > 1:
            next_rem_scored = sorted(
                (
                    (
                        key,
                        float(
                            helpers.int_hit_stats(
                                reminder_scope.rows, key, reminder_ids, strict_int=True
                            )[1]
                        ),
                    )
                    for key in next_rem_cands
                ),
                key=lambda item: item[1],
                reverse=True,
            )
            next_rem_cands = dominant_leader(next_rem_scored, 5, require_positive_second=True)
        reminder_scope.resolve("nextReminderId", next_rem_cands, "int FK")
        reminder_by_len = sorted(
            (
                (key, helpers.textmap_avg_length(reminder_scope.rows, key, env.textmap_lengths))
                for key in reminder_textmap
            ),
            key=lambda item: item[1],
            reverse=True,
        )
        reminder_content, reminder_speaker = split_pair_by_ratio(
            reminder_by_len, 2, require_positive=True
        )
        reminder_scope.resolve("contentTextMapHash", reminder_content, "Reminder content hash")
        reminder_scope.resolve("speakerTextMapHash", reminder_speaker, "Reminder speaker hash")
        _finish(reminder_scope)

    talk_specs: tuple[
        tuple[str, int | None, Literal["required", "optional", "skip"], bool, bool], ...
    ] = (
        (schema_models.BINOUTPUT_TALK_GROUP, env.cfg.talk_sample_size, "required", False, True),
        (schema_models.BINOUTPUT_TALK_COOP_GROUP, None, "skip", True, False),
    )
    dialog_node_ids: set[int] = set()
    for talk_group, max_files, title_mode, optional_icon, required_group in talk_specs:
        if not required_group and not env.cache.has_binoutput_group(talk_group):
            continue
        talk_scope, dialog_list_key = env.binoutput(talk_group, max_files=max_files)
        raw_dialog_list = talk_scope.resolve(
            "dialogList", [dialog_list_key], "dominant dialogList container"
        )
        talk_scope.resolve("talkId", talk_scope.pos_int_cands(min_coverage=0.90), "talkId")
        if talk_group == schema_models.BINOUTPUT_TALK_GROUP:
            type_cands = [
                key
                for key in talk_scope.profile.keys_of_kind("str")
                if {val for row in talk_scope.rows if isinstance(val := row.get(key), str) and val}
                & _TALK_TYPES
            ]
            talk_scope.resolve("type", type_cands, "Talk type enum")
        dialog_node_ids.update(
            _resolve_dialog_list_fields(
                talk_scope.nested(raw_dialog_list),
                title_mode=title_mode,
                optional_option_icon=optional_icon,
            )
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
    talks_cand_set = set(talks_cands)
    filtered_subquest_cands = [
        key for key in subquest_cands if key not in talks_cand_set
    ] or subquest_cands
    raw_subquests = quest_bin_scope.resolve(
        "subQuests",
        filtered_subquest_cands or ([dom_subquest_key] if dom_subquest_key else []),
        "subQuests container",
    )
    subquest_scope = quest_bin_scope.nested(raw_subquests, precomputed=nested_by_key)
    subquest_ranked = subquest_scope.tm_ranked()
    subquest_textmap = [key for key, _ in subquest_ranked]
    raw_subquest_id = subquest_scope.fk(
        "subQuests.subId", quest_ids, divisor=100, exclude=set(subquest_textmap)
    )
    order_cands = subquest_scope.pos_int_cands(exclude=set(subquest_textmap) | {raw_subquest_id})
    if len(order_cands) > 1 and subquest_scope.rows:
        total_subquests = len(subquest_scope.rows)
        preferred_order: list[str] = []
        for key in order_cands:
            pos_vals = [
                val
                for row in subquest_scope.rows
                if helpers.is_strict_int(val := row.get(key)) and val > 0
            ]
            if pos_vals and (len(pos_vals) / total_subquests) > 0.7 and max(pos_vals) < 500:
                preferred_order.append(key)
        if preferred_order:
            order_cands = preferred_order
    subquest_scope.resolve("subQuests.order", order_cands, "subquest order")
    raw_subquest_desc = subquest_scope.resolve(
        "subQuests.descTextMapHash",
        dominant_leader(subquest_ranked, 2),
        "subquest desc hash",
    )
    subquest_step_pool = [item for item in subquest_ranked if item[0] != raw_subquest_desc]
    subquest_scope.resolve(
        "subQuests.stepDescTextMapHash",
        dominant_leader(subquest_step_pool, 2),
        "subquest stepDesc hash",
    )
    show_type_scored = sorted(
        (
            (key, float(hits))
            for key in subquest_scope.profile.keys_of_kind("str")
            if (hits := sum(1 for row in subquest_scope.rows if row.get(key) == "QUEST_HIDDEN")) > 0
        ),
        key=lambda item: (-item[1], item[0]),
    )
    show_type_cands = dominant_leader(show_type_scored, 2)
    if show_type_cands:
        subquest_scope.resolve("subQuests.showType", show_type_cands, "QUEST_HIDDEN showType enum")
    subquest_npc_cands = _dominant_npc_list_cands(subquest_scope, npc_ids)
    if subquest_npc_cands:
        subquest_scope.resolve(
            "subQuests.exclusiveNpcList", subquest_npc_cands, "subquest exclusiveNpcList"
        )

    def _resolve_cond(
        parent: SourceScope,
        field_name: str,
        prefix: str,
        param_kind: schema_models.FieldKind,
        *,
        comb_field: str | None = None,
        prefer_highest_rows: bool = False,
    ) -> None:
        cands, by_key = parent.find_nested_by_prefix("dict_list", prefix)
        if prefer_highest_rows and len(cands) > 1:
            scored = sorted(
                ((key, len(by_key[key])) for key in cands),
                key=lambda item: (-item[1], item[0]),
            )
            if scored[0][1] > scored[1][1]:
                cands = [scored[0][0]]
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

    _resolve_cond(
        subquest_scope,
        "subQuests.finishCond",
        "QUEST_CONTENT_",
        "int_list",
        prefer_highest_rows=True,
    )

    quest_talks_scope = quest_bin_scope.nested(
        quest_bin_scope.resolve("talks", talks_cands, "talks container"), precomputed=nested_by_key
    )
    quest_talks_pos = quest_talks_scope.pos_int_cands(min_coverage=0.80)
    raw_quest_talk_id = _resolve_talk_id_and_init(
        quest_talks_scope, quest_talks_pos, fallback_quest_ids=quest_ids
    )
    quest_talk_ids = helpers.collect_int_ids(
        quest_talks_scope.rows, raw_quest_talk_id, positive_only=True
    )
    next_talk_cands = quest_talks_scope.fk_cands(quest_talk_ids, is_list=True, min_rate=0.50)
    if len(next_talk_cands) > 1:
        next_talk_scored = sorted(
            (
                (
                    key,
                    helpers.int_list_fk_stats(
                        quest_talks_scope.rows, key, quest_talk_ids, strict_int_list=True
                    )[0],
                )
                for key in next_talk_cands
            ),
            key=lambda item: (-item[1], item[0]),
        )
        if next_talk_scored[0][1] > next_talk_scored[1][1]:
            next_talk_cands = [next_talk_scored[0][0]]
    raw_next_talks = quest_talks_scope.resolve("talks.nextTalks", next_talk_cands, "int_list FK")
    quest_talk_npc_cands = _dominant_npc_list_cands(
        quest_talks_scope, npc_ids, exclude={raw_next_talks}
    )
    if quest_talk_npc_cands:
        quest_talks_scope.resolve("talks.npcId", quest_talk_npc_cands, "Quest talk npcId")
    _resolve_cond(
        quest_talks_scope,
        "talks.beginCond",
        "QUEST_COND_",
        "str_list",
        comb_field="talks.beginCondComb",
    )

    freestyle_cands = _freestyle_dic_cands(quest_bin_scope, npc_ids, env.cfg.min_fk_join_rate)
    if freestyle_cands:
        quest_bin_scope.resolve("freeStyleDic", freestyle_cands, "Quest freeStyleDic dict")

    raw_quest_dialogs = quest_bin_scope.resolve(
        "dialogList", dialog_cands, "Quest dialogList container"
    )
    dialog_node_ids.update(
        _resolve_dialog_list_fields(
            quest_bin_scope.nested(raw_quest_dialogs, precomputed=nested_by_key),
            title_mode="optional",
            optional_option_icon=True,
        )
    )
    _finish(quest_bin_scope, ordered=False)

    if env.cache.has_binoutput_group(schema_models.BINOUTPUT_ACTIVITY_GROUP) and activity_ids:
        _resolve_talk_group(
            schema_models.BINOUTPUT_ACTIVITY_GROUP, ("activityId", activity_ids), (), 0.80
        )
    if env.cache.has_binoutput_group(schema_models.BINOUTPUT_GADGET_GROUP):
        _resolve_talk_group(
            schema_models.BINOUTPUT_GADGET_GROUP, None, (("talks.questId", quest_ids, False),), 0.80
        )

    cutscene_raw_docs = (
        env.cache.binoutput_group_docs(schema_models.BINOUTPUT_CUTSCENE_GROUP)
        if env.cache.has_binoutput_group(schema_models.BINOUTPUT_CUTSCENE_GROUP)
        else []
    )

    if env.cache.has_binoutput_group(schema_models.BINOUTPUT_CODEX_QUEST_GROUP):
        codex_scope, codex_subquests_key = env.binoutput(schema_models.BINOUTPUT_CODEX_QUEST_GROUP)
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
        codex_next_list_cands = codex_item_scope.fk_cands(
            codex_item_ids, is_list=True, min_rate=0.50
        )
        if codex_next_list_cands:
            codex_item_scope.resolve(
                "subQuests.items.nextItemIdList", codex_next_list_cands, "Codex nextItemIdList"
            )
        if cutscene_raw_docs:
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
            if codex_cutscene_cands:
                codex_item_scope.resolve(
                    "subQuests.items.cutsceneIndex", codex_cutscene_cands, "Codex cutsceneIndex"
                )
        codex_item_type_cands = [
            key
            for key in codex_item_scope.profile.keys_of_kind("str")
            if any(row.get(key) == _CODEX_GENDER_ITEM_TYPE for row in codex_item_scope.rows)
        ]
        if codex_item_type_cands:
            codex_item_scope.resolve(
                "subQuests.items.itemType", codex_item_type_cands, "Codex itemType enum"
            )
        codex_speaker_scored: list[tuple[str, float]] = []
        codex_speaker_by_key: dict[str, list[dict[str, object]]] = {}
        for key in codex_item_scope.profile.keys_of_kind("dict"):
            if not (speaker_rows := helpers.extract_nested_rows(codex_item_scope.rows, [key])):
                continue
            speaker_profile = env.cache.source_profile(speaker_rows)
            speaker_hits = max(
                (
                    sum(1 for row in speaker_rows if row.get(sk) in _CODEX_SPEAKER_TEXT_TYPES)
                    for sk in speaker_profile.keys_of_kind("str_or_int")
                ),
                default=0,
            )
            if speaker_hits > 0:
                codex_speaker_by_key[key] = speaker_rows
                codex_speaker_scored.append((key, float(speaker_hits)))
        codex_speaker_scored.sort(key=lambda item: (-item[1], item[0]))
        codex_speaker_cands = dominant_leader(codex_speaker_scored, 2)
        if codex_speaker_cands:
            raw_codex_speaker = codex_item_scope.resolve(
                "subQuests.items.speakerText",
                codex_speaker_cands,
                "Codex speakerText dict",
            )
            codex_speaker_scope = codex_item_scope.nested(
                raw_codex_speaker, precomputed=codex_speaker_by_key
            )
            speaker_type_cands = [
                key
                for key in codex_speaker_scope.profile.keys_of_kind("str_or_int")
                if any(
                    row.get(key) in _CODEX_SPEAKER_TEXT_TYPES for row in codex_speaker_scope.rows
                )
            ]
            if speaker_type_cands:
                codex_speaker_scope.resolve(
                    "subQuests.items.speakerText.textType",
                    speaker_type_cands,
                    "Codex speakerText textType enum",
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
        if codex_dialog_next_cands:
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
        if codex_sound_type_cands:
            codex_dialog_scope.resolve(
                "subQuests.items.dialogs.soundType",
                codex_sound_type_cands,
                "Codex dialog soundType",
            )
        _finish(codex_scope, ordered=False)

    if cutscene_raw_docs:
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
        if other_video_cands:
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
        if other_sub_cands:
            vc_scope.resolve(
                "normal.videoConfig.subtitleIdOther", other_sub_cands, "Cutscene subtitleIdOther"
            )
        _finish(cutscene_scope, ordered=False)

    if env.cache.has_binoutput_group(schema_models.BINOUTPUT_VOICE_ITEMS_GROUP):
        _resolve_voice_items_schema(
            env,
            voice_target_ids=dialog_node_ids | talk_excel_init_dialogs | reminder_ids,
        )
