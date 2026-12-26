from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Literal

from homodgcat.core.types import QUEST_FAMILIES, is_ascii_int
from homodgcat.schemas import helpers
from homodgcat.schemas import models as schema_models
from homodgcat.schemas.solver import (
    ResolverEnv,
    SourceScope,
    dominant_leader,
    split_pair_by_ratio,
    tier3_disambiguate,
)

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
    kind_masks = quest_scope.profile.kind_masks
    for key in quest_scope.profile.keys_of_kind("dict_list"):
        if not (
            items := quest_scope.env.cache.nested_rows(
                quest_scope.rows, key, kind_mask=kind_masks.get(key, 0)
            )
        ):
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
    quest_raw_docs = env.cache.binoutput_group_values(schema_models.BINOUTPUT_QUEST_GROUP)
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
            if (items := helpers.extract_nested_rows_for_kind(cluster_docs, key, 32))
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
        filtered_docs = [
            doc
            for doc in quest_docs
            if helpers.doc_matches_required_element_keys(
                doc, dom_subquest_key, required_element_keys
            )
        ]
        if len(filtered_docs) < len(quest_docs):
            quest_docs = filtered_docs
            quest_scope = env.scope(
                schema_models.BINOUTPUT_QUEST_GROUP,
                quest_docs,
                required_element_keys=required_element_keys,
            )
            subquest_cands, talks_cands, dialog_cands, nested_by_key = _classify_quest_containers(
                quest_scope, quest_ids
            )
        else:
            quest_scope = env.scope(
                schema_models.BINOUTPUT_QUEST_GROUP,
                quest_docs,
                required_element_keys=required_element_keys,
            )
    return quest_scope, dom_subquest_key, subquest_cands, talks_cands, dialog_cands, nested_by_key


def _resolve_perform_cfg_field(talks_scope: SourceScope) -> None:
    perf_scored = sorted(
        (
            (key, float(hits))
            for key in talks_scope.profile.keys_of_kind("str")
            if (
                hits := sum(
                    1
                    for row in talks_scope.rows
                    if isinstance(val := row.get(key), str) and val.startswith("QuestDialogue/")
                )
            )
            > 0
        ),
        key=lambda item: (-item[1], item[0]),
    )
    if perf_scored:
        talks_scope.resolve(
            "talks.performCfg",
            dominant_leader(perf_scored, 2),
            "QuestDialogue/* performCfg",
        )


def _find_interaction_group_and_type(
    doc: dict[str, object], hint: tuple[str, str] | None = None
) -> tuple[str, str] | None:
    _type, _list = type, list
    if hint is not None:
        h_grp, h_type = hint
        h_val = doc.get(h_grp)
        if (
            h_val
            and (_type(h_val) is _list or isinstance(h_val, _list))
            and (_type(h_val[0]) is _list or isinstance(h_val[0], _list))
            and helpers.is_strict_dict_list_list(h_val)
        ):
            for grp in h_val:
                for action in grp:
                    if action.get(h_type) == "DIALOG":
                        return hint
    for key, val in doc.items():
        if not val or (_type(val) is not _list and not isinstance(val, _list)):
            continue
        if _type(val[0]) is not _list and not isinstance(val[0], _list):
            continue
        if not helpers.is_strict_dict_list_list(val):
            continue
        for grp in val:
            for action in grp:
                if "DIALOG" in action.values():
                    for act_key, act_val in action.items():
                        if act_val == "DIALOG":
                            return key, act_key
    return None


_INTERACTION_OTHER_DIALOG_TYPES: frozenset[str] = frozenset(
    {"BLACK_SCREEN", "SIMPLE_BLACK_SCREEN", "SPEECH_BUBBLE"}
)
_STORY_NARRATOR_PREFIX = "STORY_NARRATOR_TYPE_"


def _resolve_interaction_schema(
    env: ResolverEnv,
    *,
    dialog_node_ids: set[int],
    talk_excel_ids: set[int],
    cutscene_stems: set[int],
) -> None:
    raw_docs = env.cache.binoutput_group_values(
        schema_models.BINOUTPUT_INTERACTION_GROUP, max_files=env.cfg.talk_sample_size
    )
    clusters: dict[tuple[str, str], list[dict[str, object]]] = {}
    hint: tuple[str, str] | None = None
    for doc in raw_docs:
        if (pair := _find_interaction_group_and_type(doc, hint)) is not None:
            hint = pair
            clusters.setdefault(pair, []).append(doc)
    if not clusters:
        return

    dom_pair = min(clusters, key=lambda pair: (-len(clusters[pair]), pair))
    ia_scope = env.scope(schema_models.BINOUTPUT_INTERACTION_GROUP, clusters[dom_pair])
    raw_group = ia_scope.resolve("group", [dom_pair[0]], "InterAction group action lists")
    grp_ids: set[int] = set()
    gid_scored: list[tuple[str, float, list[str], list[dict[str, object]]]] = []
    for key in ia_scope.profile.keys_of_kind("dict_list"):
        per_doc_lists = [
            val for doc in ia_scope.rows if isinstance(val := doc.get(key), list) and val
        ]
        if not per_doc_lists:
            continue
        flat_rows = [row for lst in per_doc_lists for row in lst]
        gid_prof = env.cache.source_profile(flat_rows)
        int_keys = gid_prof.keys_of_kind("int")
        if len(int_keys) < 2:
            continue
        fk_targets: list[str] = []
        for k1 in int_keys:
            vals1 = helpers.collect_int_ids(flat_rows, k1, positive_only=True)
            if not vals1:
                continue
            if not any(
                k2 != k1
                and (k2_stats := helpers.int_hit_stats(flat_rows, k2, vals1, strict_int=True))[1]
                > 0
                and k2_stats[2] >= 0.80
                for k2 in int_keys
            ):
                continue
            pos_cov = sum(1 for row in flat_rows if type(v := row.get(k1)) is int and v > 0) / len(
                flat_rows
            )
            uniq_rate = sum(
                1
                for lst in per_doc_lists
                if len({v for row in lst if type(v := row.get(k1)) is int}) == len(lst)
            ) / len(per_doc_lists)
            if pos_cov >= 0.98 and uniq_rate >= 0.98:
                fk_targets.append(k1)
        if fk_targets:
            gid_scored.append((key, float(len(per_doc_lists)), fk_targets, flat_rows))
    if gid_scored:
        gid_scored.sort(key=lambda item: (-item[1], item[0]))
        gid_cands = dominant_leader([(k, cnt) for k, cnt, _, _ in gid_scored], 2)
        raw_gid_cont = ia_scope.resolve("groupId", gid_cands, "InterAction groupId list")
        matched_gid = next(item for item in gid_scored if item[0] == raw_gid_cont)
        gid_scope = ia_scope.nested(raw_gid_cont, precomputed={raw_gid_cont: matched_gid[3]})
        raw_grp_id = gid_scope.resolve("groupId.grpId", matched_gid[2], "InterAction groupId.grpId")
        grp_ids = helpers.collect_int_ids(gid_scope.rows, raw_grp_id, positive_only=True)

    action_rows = env.cache.nested_rows(
        ia_scope.rows,
        raw_group,
        kind_mask=ia_scope.profile.kind_masks.get(raw_group, 0),
    )
    dom_type_key = dom_pair[1]
    found_type_keys: list[str] = []
    seen_type_keys: set[str] = set()
    for row in action_rows:
        if row.get(dom_type_key) == "DIALOG":
            if dom_type_key not in seen_type_keys:
                seen_type_keys.add(dom_type_key)
                found_type_keys.append(dom_type_key)
            for act_key, act_val in row.items():
                if act_val == "DIALOG" and act_key not in seen_type_keys:
                    seen_type_keys.add(act_key)
                    found_type_keys.append(act_key)
        elif "DIALOG" in row.values():
            for act_key, act_val in row.items():
                if act_val == "DIALOG" and act_key not in seen_type_keys:
                    seen_type_keys.add(act_key)
                    found_type_keys.append(act_key)
    type_kind_ok = helpers.fields_match_kinds(action_rows, [(k, "str") for k in found_type_keys])
    for k, ok in zip(found_type_keys, type_kind_ok, strict=True):
        env.cache.record_field_kind(action_rows, k, "str", ok)
    type_cands = [k for k, ok in zip(found_type_keys, type_kind_ok, strict=True) if ok]
    raw_type = ia_scope.resolve("group.type", type_cands, "InterAction DIALOG type")

    dialog_rows: list[Mapping[str, object]] = []
    other_rows: list[Mapping[str, object]] = []
    bs_rows: list[Mapping[str, object]] = []
    select_rows: list[Mapping[str, object]] = []
    cs_rows: list[Mapping[str, object]] = []
    other_types = _INTERACTION_OTHER_DIALOG_TYPES
    add_dialog = dialog_rows.append
    add_other = other_rows.append
    add_bs = bs_rows.append
    add_select = select_rows.append
    add_cs = cs_rows.append
    for row in action_rows:
        row_type = row.get(raw_type)
        if row_type == "DIALOG":
            add_dialog(row)
        elif row_type == "BLACK_SCREEN":
            add_other(row)
            add_bs(row)
        elif row_type in other_types:
            add_other(row)
        elif row_type == "DIALOG_SELECT":
            add_select(row)
        elif row_type == "CUTSCENE":
            add_cs(row)

    action_kind_cache: dict[tuple[str, schema_models.FieldKind], bool] = {}

    def _action_matches(key: str, kind: schema_models.FieldKind) -> bool:
        ck = (key, kind)
        if (cached := action_kind_cache.get(ck)) is None:
            cached = action_kind_cache[ck] = helpers.field_matches_kind(action_rows, key, kind)
            env.cache.record_field_kind(action_rows, key, kind, cached)
        return cached

    dialog_action_scope = ia_scope.with_rows(dialog_rows)
    id_cands = [
        key
        for key in dialog_action_scope.pos_int_cands(min_coverage=0.80)
        if _action_matches(key, "int")
    ]
    if len(id_cands) > 1 and dialog_node_ids:
        fk_scored = sorted(
            (
                (key, float(hits))
                for key in id_cands
                if (
                    hits := helpers.int_hit_stats(
                        dialog_rows, key, dialog_node_ids, strict_int=True
                    )[1]
                )
                > 0
            ),
            key=lambda item: (-item[1], item[0]),
        )
        if fk_scored:
            id_cands = dominant_leader(fk_scored, 2)
    if len(id_cands) > 1:
        uniq_scored = sorted(
            (
                (key, float(len(helpers.collect_int_ids(dialog_rows, key, positive_only=True))))
                for key in id_cands
            ),
            key=lambda item: (-item[1], item[0]),
        )
        id_cands = dominant_leader(uniq_scored, 2)
    raw_dialog_id = ia_scope.resolve("group.dialogID", id_cands, "InterAction DIALOG dialogID")
    raw_dialog_other: str | None = None
    raw_dialog_list: str | None = None
    if dialog_node_ids:
        if other_rows:
            other_scope = ia_scope.with_rows(other_rows)
            other_scored = sorted(
                (
                    (key, float(hits))
                    for key in other_scope.profile.keys_of_kind("int")
                    if (
                        hits := helpers.int_hit_stats(
                            other_rows, key, dialog_node_ids, strict_int=True
                        )[1]
                    )
                    > 0
                    and _action_matches(key, "int")
                ),
                key=lambda item: (-item[1], item[0]),
            )
            if (
                other_scored
                and (other_leader := dominant_leader(other_scored, 2))
                and other_leader != [raw_dialog_id]
            ):
                raw_dialog_other = ia_scope.resolve(
                    "group.dialogIDOther",
                    [key for key in other_leader if key != raw_dialog_id],
                    "InterAction BLACK_SCREEN dialogID",
                )
        if bs_rows:
            bs_exclude = {raw_dialog_id, *dialog_action_scope.profile.keys}
            if raw_dialog_other is not None:
                bs_exclude.add(raw_dialog_other)
            bs_scope = ia_scope.with_rows(bs_rows)
            audio_scored = sorted(
                (
                    (key, float(stats[1]))
                    for key in bs_scope.profile.keys_of_kind("int")
                    if key not in bs_exclude
                    and (
                        stats := helpers.int_hit_stats(
                            bs_rows, key, dialog_node_ids, strict_int=True
                        )
                    )[1]
                    > 0
                    and stats[2] >= 0.02
                    and _action_matches(key, "int")
                ),
                key=lambda item: (-item[1], item[0]),
            )
            talk_ids_ge100 = {tid for tid in talk_excel_ids if tid >= 100}
            if not audio_scored and talk_ids_ge100:
                audio_scored = sorted(
                    (
                        (key, float(stats[1]))
                        for key in bs_scope.profile.keys_of_kind("int")
                        if key not in bs_exclude
                        and (
                            stats := helpers.int_hit_stats(
                                bs_rows, key, talk_ids_ge100, divisor=100, strict_int=True
                            )
                        )[1]
                        > 0
                        and stats[2] >= 0.50
                        and _action_matches(key, "int")
                    ),
                    key=lambda item: (-item[1], item[0]),
                )
            if audio_scored:
                ia_scope.resolve(
                    "group.audioDialogID",
                    dominant_leader(audio_scored, 2),
                    "InterAction BLACK_SCREEN audioDialogID",
                )
        if select_rows:
            select_scope = ia_scope.with_rows(select_rows)
            select_scored = sorted(
                (
                    (key, float(hits))
                    for key in select_scope.profile.keys_of_kind("int_list")
                    if (
                        hits := helpers.int_list_fk_stats(
                            select_rows, key, dialog_node_ids, strict_int_list=True
                        )[1]
                    )
                    > 0
                    and _action_matches(key, "int_list")
                ),
                key=lambda item: (-item[1], item[0]),
            )
            if select_scored:
                raw_dialog_list = ia_scope.resolve(
                    "group.dialogIDList",
                    dominant_leader(select_scored, 2),
                    "InterAction DIALOG_SELECT dialogIDList",
                )
            if grp_ids:
                grp_list_scored = sorted(
                    (
                        (key, float(stats[1]))
                        for key in select_scope.profile.keys_of_kind("int_list")
                        if key != raw_dialog_list
                        and (
                            stats := helpers.int_list_fk_stats(
                                select_rows, key, grp_ids, strict_int_list=True
                            )
                        )[1]
                        > 0
                        and stats[2] >= 0.80
                        and _action_matches(key, "int_list")
                    ),
                    key=lambda item: (-item[1], item[0]),
                )
                if grp_list_scored:
                    ia_scope.resolve(
                        "group.grpIDList",
                        dominant_leader(grp_list_scored, 2),
                        "InterAction DIALOG_SELECT grpIDList",
                    )
    if cutscene_stems and cs_rows:
        cs_scope = ia_scope.with_rows(cs_rows)
        cs_scored = sorted(
            (
                (key, float(stats[1]))
                for key in cs_scope.profile.keys_of_kind("int")
                if (stats := helpers.int_hit_stats(cs_rows, key, cutscene_stems, strict_int=True))[
                    1
                ]
                > 0
                and stats[2] >= 0.50
                and _action_matches(key, "int")
            ),
            key=lambda item: (-item[1], item[0]),
        )
        if cs_scored:
            ia_scope.resolve(
                "group.cutsceneIndex",
                dominant_leader(cs_scored, 2),
                "InterAction CUTSCENE cutsceneIndex",
            )
    env.sources_out[schema_models.BINOUTPUT_INTERACTION_GROUP] = schema_models.SourceFieldMapping(
        fields=dict(ia_scope.resolved)
    )


def _resolve_story_schema(
    env: ResolverEnv,
    *,
    quest_ids: set[int],
    free_group_talk_ids: set[int],
) -> None:
    try:
        raw_docs = env.cache.binoutput_group_values(schema_models.BINOUTPUT_STORY_GROUP)
    except schema_models.SchemaError:
        return
    if not raw_docs or not quest_ids:
        return

    mq_totals: dict[tuple[str, str], int] = {}
    mq_hits: dict[tuple[str, str], int] = {}
    for doc in raw_docs:
        for key, val in doc.items():
            if not isinstance(val, dict):
                continue
            for sub_key, sub_val in val.items():
                if helpers.is_strict_int(sub_val) and sub_val > 0:
                    pair = (key, sub_key)
                    mq_totals[pair] = mq_totals.get(pair, 0) + 1
                    if sub_val in quest_ids:
                        mq_hits[pair] = mq_hits.get(pair, 0) + 1
    mq_cands = [
        (pair, float(hits))
        for pair, hits in mq_hits.items()
        if hits > 0 and (hits / mq_totals[pair]) >= 0.90
    ]
    if not mq_cands:
        return
    mq_cands.sort(key=lambda item: (-item[1], item[0]))
    mq_cont_key, mq_id_key = mq_cands[0][0]

    mq_docs = [
        doc
        for doc in raw_docs
        if isinstance(cont := doc.get(mq_cont_key), dict)
        and helpers.is_strict_int(qid := cont.get(mq_id_key))
        and qid > 0
    ]
    gc_hits: dict[tuple[str, str, str], int] = {}
    for doc in mq_docs:
        for gc_k, gc_v in doc.items():
            if not isinstance(gc_v, dict):
                continue
            for g_k, g_v in gc_v.items():
                if not helpers.is_strict_dict_list(g_v) or not g_v:
                    continue
                for graph in g_v:
                    for i_k, i_v in graph.items():
                        if (
                            helpers.is_strict_dict_list(i_v)
                            and i_v
                            and any(helpers.is_strict_int(item.get("id")) for item in i_v)
                        ):
                            triple = (gc_k, g_k, i_k)
                            gc_hits[triple] = gc_hits.get(triple, 0) + 1
    if not gc_hits:
        return
    gc_key, graphs_key, items_key = min(gc_hits, key=lambda triple: (-gc_hits[triple], triple))

    active_docs = [
        doc
        for doc in mq_docs
        if isinstance(gc_v := doc.get(gc_key), dict)
        and helpers.is_strict_dict_list(g_v := gc_v.get(graphs_key))
        and any(helpers.is_strict_dict_list(it := g.get(items_key)) and bool(it) for g in g_v)
    ]
    if not active_docs:
        return

    story_scope = env.scope(schema_models.BINOUTPUT_STORY_GROUP, active_docs)
    raw_mq_cont = story_scope.resolve("mainQuestContainer", [mq_cont_key], "Story mainQuest dict")
    mq_scope = story_scope.nested(raw_mq_cont)
    mq_scope.fk("mainQuestContainer.mainQuestId", quest_ids, min_rate=0.90)

    raw_gc = story_scope.resolve("graphContainer", [gc_key], "Story graphContainer dict")
    gc_scope = story_scope.nested(raw_gc)
    raw_graphs = gc_scope.resolve("graphContainer.graphs", [graphs_key], "Story graphs dict_list")
    graphs_scope = gc_scope.nested(raw_graphs)
    raw_items = graphs_scope.resolve(
        "graphContainer.graphs.items", [items_key], "Story graph items dict_list"
    )
    items_scope = graphs_scope.nested(raw_items)

    all_items: list[Mapping[str, object]] = list(items_scope.rows)
    stack = list(items_scope.rows)
    while stack:
        cur = stack.pop()
        if helpers.is_strict_dict_list(nested := cur.get(raw_items)):
            all_items.extend(nested)
            stack.extend(nested)

    payload_counts: dict[str, int] = {}
    for item in all_items:
        for key, val in item.items():
            if not isinstance(val, dict):
                continue
            if "priority" in val or any(
                isinstance(vv, str) and vv.startswith(_STORY_NARRATOR_PREFIX) for vv in val.values()
            ):
                payload_counts[key] = payload_counts.get(key, 0) + 1
    if payload_counts:
        payload_scored = sorted(
            ((key, float(cnt)) for key, cnt in payload_counts.items()),
            key=lambda item: (-item[1], item[0]),
        )
        payload_cands = [
            key
            for key in dominant_leader(payload_scored, 2)
            if items_scope.profile.matches_kind(key, "dict")
        ]
        if payload_cands:
            raw_payload = items_scope.resolve(
                "graphContainer.graphs.items.payload",
                payload_cands,
                "Story node payload dict",
            )
            payload_scope = items_scope.nested(raw_payload)
            all_payloads = [
                val for item in all_items if isinstance(val := item.get(raw_payload), dict)
            ]
            narr_payloads = [
                row
                for row in all_payloads
                if "priority" in row
                or any(
                    isinstance(vv, str) and vv.startswith(_STORY_NARRATOR_PREFIX)
                    for vv in row.values()
                )
            ]
            if narr_payloads:
                narr_scope = payload_scope.with_rows(narr_payloads)
                if free_group_talk_ids:
                    tid_scored = sorted(
                        (
                            (key, float(stats[1]))
                            for key in narr_scope.profile.keys_of_kind("int")
                            if key != "priority"
                            and payload_scope.profile.matches_kind(key, "int")
                            and (
                                stats := helpers.int_hit_stats(
                                    narr_payloads, key, free_group_talk_ids, strict_int=True
                                )
                            )[1]
                            > 0
                            and stats[2] >= 0.50
                        ),
                        key=lambda item: (-item[1], item[0]),
                    )
                    if tid_scored:
                        payload_scope.resolve(
                            "graphContainer.graphs.items.payload.narratorTalkId",
                            dominant_leader(tid_scored, 2),
                            "Story narrator FreeGroup talkId",
                        )
                nt_cands = [
                    key
                    for key in narr_scope.str_prefix_cands(_STORY_NARRATOR_PREFIX)
                    if payload_scope.profile.matches_kind(key, "str")
                ]
                if nt_cands:
                    payload_scope.resolve(
                        "graphContainer.graphs.items.payload.narratorType",
                        nt_cands,
                        "Story narratorType enum",
                    )

    env.finish(story_scope)


def _resolve_voice_items_schema(env: ResolverEnv, *, voice_target_ids: set[int]) -> None:
    raw_entries = env.cache.binoutput_group_values(schema_models.BINOUTPUT_VOICE_ITEMS_GROUP)
    clusters: dict[tuple[str, str], list[dict[str, object]]] = {}
    triggers = _VOICE_TRIGGERS
    _type, _str, _list, _dict, _int = type, str, list, dict, int
    hint_trig: str | None = None
    hint_sources: str | None = None
    hint_wem: str | None = None
    for entry in raw_entries:
        if (
            hint_trig is not None
            and hint_sources is not None
            and (tv := entry.get(hint_trig)) is not None
            and (_type(tv) is _str or isinstance(tv, _str))
            and tv in triggers
            and (sv := entry.get(hint_sources))
            and _type(sv) is _list
        ):
            has_wem = False
            valid_list = True
            for item in sv:
                if _type(item) is not _dict and not isinstance(item, _dict):
                    valid_list = False
                    break
                if not has_wem:
                    if (
                        hint_wem is not None
                        and (fv := item.get(hint_wem)) is not None
                        and _type(fv) is _str
                        and (fv.endswith(".wem") or (len(fv) >= 4 and fv[-4:].lower() == ".wem"))
                    ):
                        has_wem = True
                    else:
                        for fk, field_val in item.items():
                            if _type(field_val) is _str:
                                if field_val.endswith(".wem") or (
                                    len(field_val) >= 4 and field_val[-4:].lower() == ".wem"
                                ):
                                    has_wem = True
                                    if isinstance(fk, str):
                                        hint_wem = fk
                                    break
                            elif isinstance(field_val, _str) and field_val.lower().endswith(".wem"):
                                has_wem = True
                                if isinstance(fk, str):
                                    hint_wem = fk
                                break
            if valid_list and has_wem:
                clusters[(hint_trig, hint_sources)].append(entry)
                continue
        trig_key: str | None = None
        for key, val in entry.items():
            if (_type(val) is _str or isinstance(val, _str)) and val in triggers:
                trig_key = key
                break
        if trig_key is None:
            continue
        sources_key: str | None = None
        for key, val in entry.items():
            if not val or not isinstance(val, _list):
                continue
            has_wem = False
            valid_list = True
            for item in val:
                if not isinstance(item, _dict):
                    valid_list = False
                    break
                if not has_wem:
                    for fk, field_val in item.items():
                        if _type(field_val) is _str:
                            if field_val.endswith(".wem") or (
                                len(field_val) >= 4 and field_val[-4:].lower() == ".wem"
                            ):
                                has_wem = True
                                if isinstance(fk, str):
                                    hint_wem = fk
                                break
                        elif isinstance(field_val, _str) and field_val.lower().endswith(".wem"):
                            has_wem = True
                            if isinstance(fk, str):
                                hint_wem = fk
                            break
            if valid_list and has_wem:
                sources_key = key
                break
        if sources_key is None:
            continue
        hint_trig, hint_sources = trig_key, sources_key
        clusters.setdefault((trig_key, sources_key), []).append(entry)
    if not clusters:
        return

    dom_pair = min(clusters, key=lambda pair: (-len(clusters[pair]), pair))
    voice_docs = clusters[dom_pair]
    voice_scope = env.scope(schema_models.BINOUTPUT_VOICE_ITEMS_GROUP, voice_docs)

    voice_str_keys = voice_scope.profile.keys_of_kind("str")
    trig_cands = [
        key for key in voice_str_keys if any(row.get(key) in triggers for row in voice_scope.rows)
    ]
    voice_scope.resolve("gameTrigger", trig_cands, "Dialog/DungeonReminder trigger enum")

    sources_cands: list[str] = []
    for key in voice_scope.profile.keys_of_kind("dict_list"):
        matched_wem = False
        for row in voice_scope.rows:
            if not isinstance(items := row.get(key), _list) or not items:
                continue
            for item in items:
                if not isinstance(item, _dict):
                    continue
                for field_val in item.values():
                    if _type(field_val) is _str:
                        if field_val.endswith(".wem") or (
                            len(field_val) >= 4 and field_val[-4:].lower() == ".wem"
                        ):
                            matched_wem = True
                            break
                    elif isinstance(field_val, _str) and field_val.lower().endswith(".wem"):
                        matched_wem = True
                        break
                if matched_wem:
                    break
            if matched_wem:
                break
        if matched_wem:
            sources_cands.append(key)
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
                (val := row.get(key)) and _type(val) is _int and val >= 100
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
    src_str_keys = sources_scope.profile.keys_of_kind("str")
    src_int_keys = sources_scope.profile.keys_of_kind("int")
    rem_wem = list(src_str_keys)
    found_wem: set[str] = set()
    rem_avatar = list(src_str_keys)
    found_avatar: set[str] = set()
    active_gender: dict[str, set[int]] = {key: set() for key in src_int_keys}
    gender_keys = list(src_int_keys)
    voice_genders = _VOICE_GENDERS
    for row in sources_scope.rows:
        if rem_wem:
            wem_hit = False
            for key in rem_wem:
                val = row.get(key)
                if val is None:
                    continue
                if _type(val) is _str:
                    if val.endswith(".wem") or (len(val) >= 4 and val[-4:].lower() == ".wem"):
                        found_wem.add(key)
                        wem_hit = True
                elif isinstance(val, _str) and val.lower().endswith(".wem"):
                    found_wem.add(key)
                    wem_hit = True
            if wem_hit:
                rem_wem = [key for key in rem_wem if key not in found_wem]
        if rem_avatar:
            av_hit = False
            for key in rem_avatar:
                val = row.get(key)
                if val is None:
                    continue
                if _type(val) is _str:
                    if val.startswith("Switch_"):
                        found_avatar.add(key)
                        av_hit = True
                elif isinstance(val, _str) and val.startswith("Switch_"):
                    found_avatar.add(key)
                    av_hit = True
            if av_hit:
                rem_avatar = [key for key in rem_avatar if key not in found_avatar]
        if gender_keys:
            drop_any = False
            for key in gender_keys:
                val = row.get(key)
                if val is None:
                    continue
                if _type(val) is _int or helpers.is_strict_int(val):
                    iv = val
                else:
                    continue
                if iv in voice_genders:
                    active_gender[key].add(iv)
                else:
                    del active_gender[key]
                    drop_any = True
            if drop_any:
                gender_keys = [key for key in gender_keys if key in active_gender]
        if not rem_wem and not rem_avatar and not gender_keys:
            break

    wem_cands = [key for key in src_str_keys if key in found_wem]
    sources_scope.resolve("sourceNames.sourceFileName", wem_cands, ".wem sourceFileName")

    avatar_cands = [key for key in src_str_keys if key in found_avatar]
    raw_avatar = (
        sources_scope.resolve("sourceNames.avatarName", avatar_cands, "Switch_* avatarName")
        if avatar_cands
        else None
    )

    gender_pool: list[tuple[str, set[int]]] = [
        (key, vals) for key, vals in active_gender.items() if vals and (vals & {1, 2})
    ]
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

    env.cache.preload_excel_tables(schema_models.DIALOGUE_EXCEL_TABLES)

    npc_scope = env.excel(schema_models.NPC_TABLE)
    npc_tm_cands = npc_scope.tm_cands()
    raw_npc_id = npc_scope.unique_id("id", exclude=set(npc_tm_cands))
    npc_scope.resolve("nameTextMapHash", npc_tm_cands, "TextMap hash lookup")
    npc_ids = helpers.collect_int_ids(npc_scope.rows, raw_npc_id)

    avatar_ids: set[int] = set()
    if env.cache.has_excel_table(schema_models.AVATAR_TABLE):
        avatar_scope = env.excel(schema_models.AVATAR_TABLE)
        avatar_tm_cands = avatar_scope.tm_cands(min_rate=0.50)
        raw_avatar_id = avatar_scope.unique_id("id", exclude=set(avatar_tm_cands))
        avatar_tm_scored = [
            (
                key,
                helpers.int_hit_stats(
                    avatar_scope.rows, key, env.textmap_keys, positive_only=False, strict_int=True
                )[2],
                helpers.textmap_avg_length(avatar_scope.rows, key, env.textmap_lengths),
            )
            for key in avatar_tm_cands
        ]
        max_avatar_rate = max((rate for _, rate, _ in avatar_tm_scored), default=0.0)
        avatar_top = [
            item for item in avatar_tm_scored if item[1] >= max(0.90, max_avatar_rate - 0.05)
        ] or avatar_tm_scored
        avatar_top.sort(key=lambda item: (item[2] if item[2] > 0 else float("inf"), item[0]))
        avatar_name_cands = (
            [avatar_top[0][0]]
            if len(avatar_top) >= 2
            and avatar_top[0][2] > 0
            and avatar_top[1][2] >= avatar_top[0][2] * 1.5
            else [key for key, _, _ in avatar_top]
        )
        avatar_scope.resolve("nameTextMapHash", avatar_name_cands, "Avatar name TextMap hash")
        _finish(avatar_scope)
        avatar_ids = helpers.collect_int_ids(avatar_scope.rows, raw_avatar_id)

    def _resolve_name_and_optional_desc_table(
        table_path: str, id_field: str, name_field: str, desc_field: str
    ) -> set[int]:
        scope = env.excel(table_path)
        tm_ranked = scope.tm_ranked()
        tm_all = [key for key, _ in tm_ranked]
        raw_id = scope.unique_id(id_field, exclude=set(tm_all))
        max_hits = tm_ranked[0][1] if tm_ranked else 0.0
        tm_high = [key for key, hits in tm_ranked if hits >= max_hits * 0.5] or tm_all
        by_len_desc = sorted(
            (
                (key, helpers.textmap_avg_length(scope.rows, key, env.textmap_lengths))
                for key in tm_high
            ),
            key=lambda item: (-item[1], item[0]),
        )
        if len(by_len_desc) == 2:
            desc_cands, name_cands = split_pair_by_ratio(by_len_desc, 2.0, require_positive=True)
        elif len(by_len_desc) > 2:
            by_len_asc = sorted(
                by_len_desc,
                key=lambda item: (item[1] if item[1] > 0 else float("inf"), item[0]),
            )
            name_cands = (
                [by_len_asc[0][0]]
                if by_len_asc[0][1] > 0 and by_len_asc[1][1] >= by_len_asc[0][1] * 2.0
                else [key for key, _ in by_len_asc]
            )
            desc_cands = dominant_leader(by_len_desc, 2.0, require_positive_second=True)
        else:
            name_cands = [key for key, _ in by_len_desc]
            desc_cands = []
        raw_name = scope.resolve(name_field, name_cands, f"{name_field} TextMap hash")
        rem_desc = [key for key in desc_cands if key != raw_name]
        if rem_desc:
            scope.resolve(desc_field, rem_desc, f"{desc_field} TextMap hash")
        _finish(scope, ordered=False)
        return helpers.collect_int_ids(scope.rows, raw_id)

    furniture_ids: set[int] = (
        _resolve_name_and_optional_desc_table(
            schema_models.HOMEWORLD_FURNITURE_TABLE, "id", "nameTextMapHash", "descTextMapHash"
        )
        if env.cache.has_excel_table(schema_models.HOMEWORLD_FURNITURE_TABLE)
        else set()
    )
    furniture_suite_ids: set[int] = (
        _resolve_name_and_optional_desc_table(
            schema_models.FURNITURE_SUITE_TABLE,
            "suiteID",
            "suiteNameTextMapHash",
            "suiteDescTextMapHash",
        )
        if env.cache.has_excel_table(schema_models.FURNITURE_SUITE_TABLE)
        else set()
    )

    hw_npc_scope: SourceScope | None = None
    homeworld_npc_ids: set[int] = set()
    if env.cache.has_excel_table(schema_models.HOMEWORLD_NPC_TABLE):
        hw_npc_scope = env.excel(schema_models.HOMEWORLD_NPC_TABLE)
        raw_hw_npc_id = hw_npc_scope.fk("npcID", npc_ids)
        homeworld_npc_ids = helpers.collect_int_ids(hw_npc_scope.rows, raw_hw_npc_id)
        hw_used: set[str] = {raw_hw_npc_id}
        if avatar_ids and (hw_av_cands := hw_npc_scope.fk_cands(avatar_ids, exclude=hw_used)):
            hw_used.add(hw_npc_scope.resolve("avatarID", hw_av_cands, "HomeWorldNPC avatarID"))
        if furniture_ids and (
            hw_furn_cands := hw_npc_scope.fk_cands(furniture_ids, exclude=hw_used)
        ):
            hw_used.add(
                hw_npc_scope.resolve("furnitureID", hw_furn_cands, "HomeWorldNPC furnitureID")
            )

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
    mq_show_scored = sorted(
        (
            (key, float(hits))
            for key in quest_excel.profile.keys_of_kind("str")
            if (hits := sum(1 for row in quest_excel.rows if row.get(key) == "QUEST_HIDDEN")) > 0
        ),
        key=lambda item: (-item[1], item[0]),
    )
    if mq_show_cands := dominant_leader(mq_show_scored, 2):
        quest_excel.resolve("showType", mq_show_cands, "MainQuest QUEST_HIDDEN showType")
    _finish(quest_excel, ordered=False)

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
        if disuse_cands := quest_codex_scope.profile.keys_of_kind("bool"):
            quest_codex_scope.resolve("isDisuse", disuse_cands, "QuestCodex isDisuse bool")
        _finish(quest_codex_scope, ordered=False)

    if env.cache.has_excel_table(schema_models.MAIN_QUEST_FMT_RELATE_TABLE) and quest_ids:
        fmt_scope = env.excel(schema_models.MAIN_QUEST_FMT_RELATE_TABLE)
        fmt_fk_cands = fmt_scope.fk_cands(quest_ids, min_rate=0.90)
        fmt_id_cands = [
            key for key in fmt_scope.unique_id_cands() if key in set(fmt_fk_cands)
        ] or fmt_fk_cands
        fmt_scope.resolve("mainQuestID", fmt_id_cands, "MainQuestFmtQuestRelate mainQuestID")
        pre_scored = sorted(
            (
                (
                    key,
                    float(
                        helpers.int_list_fk_stats(
                            fmt_scope.rows, key, quest_ids, strict_int_list=True
                        )[1]
                    ),
                )
                for key in fmt_scope.fk_cands(quest_ids, is_list=True)
            ),
            key=lambda item: (-item[1], item[0]),
        )
        fmt_scope.resolve(
            "preMainQuestIds",
            dominant_leader(pre_scored, 2),
            "MainQuestFmtQuestRelate preMainQuestIds",
        )
        _finish(fmt_scope)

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
    raw_talk_npc = (
        talk_excel_scope.resolve("npcId", talk_npc_cands, "TalkExcel npcId")
        if talk_npc_cands
        else None
    )
    talk_nt_exclude = {raw_talk_npc} if raw_talk_npc is not None else None
    talk_nt_scored = sorted(
        (
            (
                key,
                float(
                    helpers.int_list_fk_stats(
                        talk_excel_scope.rows, key, talk_excel_ids, strict_int_list=True
                    )[1]
                ),
            )
            for key in talk_excel_scope.fk_cands(
                talk_excel_ids, is_list=True, exclude=talk_nt_exclude, min_rate=0.50
            )
        ),
        key=lambda item: (-item[1], item[0]),
    )
    if talk_nt_scored:
        talk_excel_scope.resolve(
            "nextTalks", dominant_leader(talk_nt_scored, 2), "TalkExcel nextTalks"
        )
    talk_perf_scored = sorted(
        (
            (key, float(hits))
            for key in talk_excel_scope.profile.keys_of_kind("str")
            if (
                hits := sum(
                    1
                    for row in talk_excel_scope.rows
                    if isinstance(val := row.get(key), str) and "Dialogue/" in val
                )
            )
            > 0
        ),
        key=lambda item: (-item[1], item[0]),
    )
    if talk_perf_scored:
        talk_excel_scope.resolve(
            "performCfg", dominant_leader(talk_perf_scored, 2), "TalkExcel performCfg"
        )
    talk_bc_by_key: dict[str, list[dict[str, object]]] = {}
    talk_bc_masks = talk_excel_scope.profile.kind_masks
    for key in talk_excel_scope.profile.keys_of_kind("dict_list"):
        if not (
            cond_rows := env.cache.nested_rows(
                talk_excel_scope.rows, key, kind_mask=talk_bc_masks.get(key, 0)
            )
        ):
            continue
        if not any(_ANECDOTE_COND_TYPE in row.values() for row in cond_rows):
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
        *,
        resolve_perform_cfg: bool = False,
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
        if resolve_perform_cfg:
            _resolve_perform_cfg_field(talks_scope)
        _finish(scope, ordered=not resolve_perform_cfg)

    storyboard_stems: set[int] = set()
    if env.cache.has_binoutput_group(schema_models.BINOUTPUT_STORYBOARD_GROUP):
        storyboard_stems = env.cache.storyboard_stems()
        _resolve_talk_group(
            schema_models.BINOUTPUT_STORYBOARD_GROUP,
            None,
            (("talks.questId", storyboard_stems | quest_ids, False),),
            0.90,
            resolve_perform_cfg=True,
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
    raw_talk_group_talk_id = "talkId"
    for talk_group, max_files, title_mode, optional_icon, required_group in talk_specs:
        if not required_group and not env.cache.has_binoutput_group(talk_group):
            continue
        talk_scope, dialog_list_key = env.binoutput(talk_group, max_files=max_files)
        raw_dialog_list = talk_scope.resolve(
            "dialogList", [dialog_list_key], "dominant dialogList container"
        )
        raw_tg_tid = talk_scope.resolve(
            "talkId", talk_scope.pos_int_cands(min_coverage=0.90), "talkId"
        )
        if talk_group == schema_models.BINOUTPUT_TALK_GROUP:
            raw_talk_group_talk_id = raw_tg_tid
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

    if hw_npc_scope is not None:
        if talk_excel_ids and (
            hw_talk_cands := hw_npc_scope.fk_cands(talk_excel_ids, is_list=True, min_rate=0.50)
        ):
            hw_npc_scope.resolve("talkIDs", hw_talk_cands, "HomeWorldNPC talkIDs")
        _finish(hw_npc_scope, ordered=False)

    json_name_cands = [
        key
        for key in npc_scope.profile.keys_of_kind("str")
        if any(row.get(key) == "ReadableNPC" for row in npc_scope.rows)
    ]
    readable_npc_ids: set[int] = set()
    if json_name_cands:
        raw_json_name = npc_scope.resolve("jsonName", json_name_cands, "ReadableNPC jsonName")
        readable_npc_ids = {
            nid
            for row in npc_scope.rows
            if row.get(raw_json_name) == "ReadableNPC"
            and helpers.is_strict_int(nid := row.get(raw_npc_id))
        }
    npc_other_ids = env.cache.npc_other_talk_ids(raw_talk_group_talk_id)
    if bool_keys := npc_scope.profile.keys_of_kind("bool"):
        bool_true_ids = {
            key: {
                nid
                for row in npc_scope.rows
                if row.get(key) is True and helpers.is_strict_int(nid := row.get(raw_npc_id))
            }
            for key in bool_keys
        }
        if readable_npc_ids:
            invis_cands = [
                key
                for key, true_ids in bool_true_ids.items()
                if not (true_ids & homeworld_npc_ids)
                and not (true_ids & npc_other_ids)
                and (len(true_ids & readable_npc_ids) / len(readable_npc_ids)) >= 0.70
            ]
            if invis_cands:
                npc_scope.resolve("invisiable", invis_cands, "NpcExcel invisiable bool")
        if npc_other_ids:
            daily_cands = [
                key
                for key, true_ids in bool_true_ids.items()
                if not (true_ids & homeworld_npc_ids)
                and (len(true_ids & npc_other_ids) / len(npc_other_ids)) >= 0.50
            ]
            if daily_cands:
                npc_scope.resolve("isDaily", daily_cands, "NpcExcel isDaily bool")
        act_daily_cands = [
            key
            for key, true_ids in bool_true_ids.items()
            if true_ids
            and not (true_ids & homeworld_npc_ids)
            and key not in npc_scope.resolved.values()
        ]
        if (
            tier3_disambiguate(
                canonical_field="isActivityDailyNpc",
                candidates=act_daily_cands,
                channel=env.channel,
            )[0]
            is not None
        ):
            npc_scope.resolve(
                "isActivityDailyNpc", act_daily_cands, "NpcExcel isActivityDailyNpc bool"
            )
    _finish(npc_scope, ordered=False)

    if (
        env.cache.has_excel_table(schema_models.HOMEWORLD_EVENT_TABLE)
        and avatar_ids
        and furniture_suite_ids
    ):
        hw_ev_scope = env.excel(schema_models.HOMEWORLD_EVENT_TABLE)
        hw_ev_scope.str_prefix("eventType", "HOME_AVATAR_")
        raw_ev_avatar = hw_ev_scope.fk("avatarID", avatar_ids)
        raw_ev_suite = hw_ev_scope.fk(
            "furnitureSuitID", furniture_suite_ids, exclude={raw_ev_avatar}
        )
        ev_used = {raw_ev_avatar, raw_ev_suite}
        if talk_excel_ids and (
            ev_talk_cands := hw_ev_scope.fk_cands(talk_excel_ids, exclude=ev_used, min_rate=0.50)
        ):
            ev_used.add(hw_ev_scope.resolve("talkID", ev_talk_cands, "HomeWorldEvent talkID"))
        hw_ev_scope.unique_id("eventID", exclude=ev_used)
        _finish(hw_ev_scope, ordered=False)

    scenery_ids: set[int] = set()
    if (
        env.cache.has_excel_table(schema_models.QUEST_PRIMARY_SCENERY_TABLE)
        and activity_ids
        and quest_ids
    ):
        qps_scope = env.excel(schema_models.QUEST_PRIMARY_SCENERY_TABLE)
        raw_qps_act = qps_scope.fk("activityCondId", activity_ids, divisor=1000)
        qps_scope.fk("questIdList", quest_ids, is_list=True)
        rem_int_keys = [key for key in qps_scope.profile.keys_of_kind("int") if key != raw_qps_act]
        scenery_cands: list[str] = []
        for key1 in rem_int_keys:
            for key2 in rem_int_keys:
                if key2 == key1:
                    continue
                pairs = [
                    (v1, v2)
                    for row in qps_scope.rows
                    if helpers.is_strict_int(v1 := row.get(key1))
                    and helpers.is_strict_int(v2 := row.get(key2))
                ]
                if (
                    pairs
                    and len(pairs) == len(qps_scope.rows)
                    and any(v1 > 0 for v1, _ in pairs)
                    and all(v2 // 100 == v1 for v1, v2 in pairs)
                ):
                    scenery_cands.append(key1)
                    break
        raw_qps_scenery = qps_scope.resolve(
            "sceneryId", scenery_cands, "QuestPrimaryScenery sceneryId"
        )
        _finish(qps_scope)
        scenery_ids = helpers.collect_int_ids(qps_scope.rows, raw_qps_scenery, positive_only=True)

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
        precomputed_cond: tuple[list[str], dict[str, list[dict[str, object]]]] | None = None,
    ) -> None:
        cands, by_key = (
            precomputed_cond
            if precomputed_cond is not None
            else parent.find_nested_by_prefix("dict_list", prefix)
        )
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
    _resolve_perform_cfg_field(quest_talks_scope)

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

    def _resolve_talk_group_optional_meta(
        talks_scope: SourceScope, raw_tid: str, *, resolve_npc_id: bool
    ) -> None:
        group_talk_ids = helpers.collect_int_ids(talks_scope.rows, raw_tid, positive_only=True)
        next_targets = group_talk_ids | talk_excel_ids
        next_cands = talks_scope.fk_cands(next_targets, is_list=True, min_rate=0.50)
        if len(next_cands) > 1:
            next_scored = sorted(
                (
                    (
                        key,
                        helpers.int_list_fk_stats(
                            talks_scope.rows, key, next_targets, strict_int_list=True
                        )[0],
                    )
                    for key in next_cands
                ),
                key=lambda item: (-item[1], item[0]),
            )
            if next_scored[0][1] > next_scored[1][1]:
                next_cands = [next_scored[0][0]]
        raw_next = (
            talks_scope.resolve("talks.nextTalks", next_cands, "int_list FK")
            if next_cands
            else None
        )
        if resolve_npc_id:
            npc_exclude = {raw_next} if raw_next is not None else None
            if group_npc_cands := _dominant_npc_list_cands(
                talks_scope, npc_ids, exclude=npc_exclude
            ):
                talks_scope.resolve("talks.npcId", group_npc_cands, "group talk npcId")
        cond_result = talks_scope.find_nested_by_prefix("dict_list", "QUEST_COND_")
        if cond_result[0]:
            comb_field = "talks.beginCondComb" if talks_scope.str_prefix_cands("LOGIC_") else None
            _resolve_cond(
                talks_scope,
                "talks.beginCond",
                "QUEST_COND_",
                "str_list",
                comb_field=comb_field,
                prefer_highest_rows=True,
                precomputed_cond=cond_result,
            )
        _resolve_perform_cfg_field(talks_scope)

    if env.cache.has_binoutput_group(schema_models.BINOUTPUT_ACTIVITY_GROUP) and activity_ids:
        act_scope, act_talks_key = env.binoutput(schema_models.BINOUTPUT_ACTIVITY_GROUP)
        raw_act_talks = act_scope.resolve("talks", [act_talks_key], "dominant dict_list container")
        act_scope.fk("activityId", activity_ids)
        act_talks_scope = act_scope.nested(raw_act_talks)
        raw_act_tid = _resolve_talk_id_and_init(
            act_talks_scope, act_talks_scope.pos_int_cands(min_coverage=0.80)
        )
        _resolve_talk_group_optional_meta(act_talks_scope, raw_act_tid, resolve_npc_id=True)
        _finish(act_scope, ordered=False)

    if env.cache.has_binoutput_group(schema_models.BINOUTPUT_GADGET_GROUP):
        gad_scope, gad_talks_key = env.binoutput(schema_models.BINOUTPUT_GADGET_GROUP)
        raw_gad_talks = gad_scope.resolve("talks", [gad_talks_key], "dominant dict_list container")
        if total_gad := len(gad_scope.rows):
            gid_cands = [
                key
                for key in gad_scope.profile.keys_of_kind("int")
                if sum(
                    1
                    for row in gad_scope.rows
                    if helpers.is_strict_int(val := row.get(key)) and val >= 10_000_000
                )
                / total_gad
                >= 0.80
            ]
            raw_gid = (
                gad_scope.resolve("groupId", gid_cands, "GadgetGroup groupId")
                if gid_cands
                else None
            )
            cid_exclude = {raw_gid} if raw_gid is not None else None
            cid_cands = [
                key
                for key in gad_scope.pos_int_cands(exclude=cid_exclude)
                if sum(
                    1
                    for row in gad_scope.rows
                    if helpers.is_strict_int(val := row.get(key)) and 0 < val < 10_000_000
                )
                / total_gad
                >= 0.80
            ]
            if cid_cands:
                gad_scope.resolve("configId", cid_cands, "GadgetGroup configId")
        gad_talks_scope = gad_scope.nested(raw_gad_talks)
        gad_talks_scope.fk("talks.questId", quest_ids)
        raw_gad_tid = _resolve_talk_id_and_init(
            gad_talks_scope, gad_talks_scope.pos_int_cands(min_coverage=0.80)
        )
        _resolve_talk_group_optional_meta(gad_talks_scope, raw_gad_tid, resolve_npc_id=False)
        _finish(gad_scope, ordered=False)

    if env.cache.has_binoutput_group(schema_models.BINOUTPUT_NPC_GROUP):
        npc_grp_scope, npc_talks_key = env.binoutput(schema_models.BINOUTPUT_NPC_GROUP)
        npc_grp_docs = [
            doc
            for doc in npc_grp_scope.rows
            if any(helpers.is_strict_int(val) and val in npc_ids for val in doc.values())
        ]
        if npc_grp_docs:
            npc_grp_scope = env.scope(
                schema_models.BINOUTPUT_NPC_GROUP,
                npc_grp_docs,
                required_element_keys=npc_grp_scope.required_element_keys,
            )
            raw_npc_talks = npc_grp_scope.resolve(
                "talks", [npc_talks_key], "dominant dict_list container"
            )
            npc_grp_scope.fk("npcId", npc_ids)
            npc_talks_scope = npc_grp_scope.nested(raw_npc_talks)
            raw_npc_tid = _resolve_talk_id_and_init(
                npc_talks_scope, npc_talks_scope.pos_int_cands(min_coverage=0.80)
            )
            _resolve_talk_group_optional_meta(npc_talks_scope, raw_npc_tid, resolve_npc_id=True)
            _finish(npc_grp_scope, ordered=False)

    if env.cache.has_binoutput_group(schema_models.BINOUTPUT_BLOSSOM_GROUP):
        blossom_docs = [
            doc
            for doc in env.cache.binoutput_group_values(schema_models.BINOUTPUT_BLOSSOM_GROUP)
            if "TALK_BLOSSOM" in doc.values()
        ]
        if blossom_docs:
            blossom_scope = env.scope(schema_models.BINOUTPUT_BLOSSOM_GROUP, blossom_docs)
            blossom_load_cands = [
                key
                for key in blossom_scope.profile.keys_of_kind("str")
                if any(row.get(key) == "TALK_BLOSSOM" for row in blossom_scope.rows)
            ]
            blossom_scope.resolve("loadType", blossom_load_cands, "TALK_BLOSSOM loadType")
            blossom_scope.resolve(
                "npcId", _dominant_npc_list_cands(blossom_scope, npc_ids), "BlossomGroup npcId"
            )
            raw_blossom_id = blossom_scope.fk("id", talk_excel_ids, min_rate=0.50)
            blossom_scope.fk(
                "initDialog", talk_excel_init_dialogs, exclude={raw_blossom_id}, min_rate=0.50
            )
            blossom_cond = blossom_scope.find_nested_by_prefix("dict_list", "QUEST_COND_")
            if blossom_cond[0]:
                comb_field = "beginCondComb" if blossom_scope.str_prefix_cands("LOGIC_") else None
                _resolve_cond(
                    blossom_scope,
                    "beginCond",
                    "QUEST_COND_",
                    "str_list",
                    comb_field=comb_field,
                    prefer_highest_rows=True,
                    precomputed_cond=blossom_cond,
                )
            _finish(blossom_scope, ordered=False)

    if env.cache.has_binoutput_group(schema_models.BINOUTPUT_FURNITURE_GROUP) and furniture_ids:
        active_furn_docs = [
            doc
            for doc in env.cache.binoutput_group_values(schema_models.BINOUTPUT_FURNITURE_GROUP)
            if any(val and helpers.is_strict_dict_list(val) for val in doc.values())
        ]
        if active_furn_docs:
            dom_furn_docs, dom_furn_key = helpers.select_dominant_binoutput_docs(active_furn_docs)
            furn_req_keys = helpers.detect_required_element_keys(dom_furn_docs, dom_furn_key)
            if furn_req_keys:
                dom_furn_docs = [
                    doc
                    for doc in dom_furn_docs
                    if helpers.doc_matches_required_element_keys(doc, dom_furn_key, furn_req_keys)
                ]
            furn_grp_scope = env.scope(
                schema_models.BINOUTPUT_FURNITURE_GROUP,
                dom_furn_docs,
                required_element_keys=furn_req_keys,
            )
            raw_furn_talks = furn_grp_scope.resolve(
                "talks", [dom_furn_key], "dominant dict_list container"
            )
            furn_grp_scope.fk("furnitureId", furniture_ids)
            furn_talks_scope = furn_grp_scope.nested(raw_furn_talks)
            furn_talks_scope.fk("talks.questId", furniture_ids)
            _resolve_talk_id_and_init(
                furn_talks_scope, furn_talks_scope.pos_int_cands(min_coverage=0.80)
            )
            _finish(furn_grp_scope, ordered=False)

    if env.cache.has_binoutput_group(schema_models.BINOUTPUT_SCENERY_GROUP) and scenery_ids:
        active_scenery_docs = [
            doc
            for doc in env.cache.binoutput_group_values(schema_models.BINOUTPUT_SCENERY_GROUP)
            if any(val and helpers.is_strict_dict_list(val) for val in doc.values())
        ]
        if active_scenery_docs:
            dom_sc_docs, dom_sc_key = helpers.select_dominant_binoutput_docs(active_scenery_docs)
            sc_req_keys = helpers.detect_required_element_keys(dom_sc_docs, dom_sc_key)
            if sc_req_keys:
                dom_sc_docs = [
                    doc
                    for doc in dom_sc_docs
                    if helpers.doc_matches_required_element_keys(doc, dom_sc_key, sc_req_keys)
                ]
            scenery_scope = env.scope(
                schema_models.BINOUTPUT_SCENERY_GROUP,
                dom_sc_docs,
                required_element_keys=sc_req_keys,
            )
            raw_sc_talks = scenery_scope.resolve(
                "talks", [dom_sc_key], "dominant dict_list container"
            )
            scenery_scope.fk("sceneryId", scenery_ids)
            sc_talks_scope = scenery_scope.nested(raw_sc_talks)
            sc_talks_scope.fk("talks.questId", scenery_ids)
            raw_sc_tid = _resolve_talk_id_and_init(
                sc_talks_scope, sc_talks_scope.pos_int_cands(min_coverage=0.80)
            )
            _resolve_talk_group_optional_meta(sc_talks_scope, raw_sc_tid, resolve_npc_id=True)
            _finish(scenery_scope, ordered=False)

    cutscene_raw_docs = (
        env.cache.binoutput_group_docs(schema_models.BINOUTPUT_CUTSCENE_GROUP)
        if env.cache.has_binoutput_group(schema_models.BINOUTPUT_CUTSCENE_GROUP)
        else []
    )
    cutscene_stems = {
        int(stem)
        for path, _ in cutscene_raw_docs
        if is_ascii_int(stem := path.rsplit("/", 1)[-1].removesuffix(".json"))
    }

    if env.cache.has_binoutput_group(schema_models.BINOUTPUT_CODEX_QUEST_GROUP):
        codex_scope, codex_subquests_key = env.binoutput(schema_models.BINOUTPUT_CODEX_QUEST_GROUP)
        raw_codex_subquests = codex_scope.resolve(
            "subQuests", [codex_subquests_key], "CodexQuest subQuests container"
        )
        codex_scope.fk("mainQuestId", quest_ids)
        codex_sub_scope = codex_scope.nested(raw_codex_subquests)
        codex_title_by_key: dict[str, list[dict[str, object]]] = {}
        codex_title_dict_cands: list[str] = []
        codex_sub_masks = codex_sub_scope.profile.kind_masks
        for key in codex_sub_scope.profile.keys_of_kind("dict"):
            title_rows = env.cache.nested_rows(
                codex_sub_scope.rows, key, kind_mask=codex_sub_masks.get(key, 0)
            )
            if codex_sub_scope.with_rows(title_rows).tm_cands():
                codex_title_by_key[key] = title_rows
                codex_title_dict_cands.append(key)
        raw_codex_title = codex_sub_scope.resolve(
            "subQuests.subQuestTitle", codex_title_dict_cands, "CodexQuest subQuestTitle dict"
        )
        codex_title_scope = codex_sub_scope.nested(raw_codex_title, precomputed=codex_title_by_key)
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
        if cutscene_stems:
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
        codex_item_masks = codex_item_scope.profile.kind_masks
        for key in codex_item_scope.profile.keys_of_kind("dict"):
            if not (
                speaker_rows := env.cache.nested_rows(
                    codex_item_scope.rows, key, kind_mask=codex_item_masks.get(key, 0)
                )
            ):
                continue
            if not any(
                val in _CODEX_SPEAKER_TEXT_TYPES for row in speaker_rows for val in row.values()
            ):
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
        codex_dialog_by_key: dict[str, list[dict[str, object]]] = {}
        for key in codex_item_scope.profile.keys_of_kind("dict_list"):
            if not (
                items := env.cache.nested_rows(
                    codex_item_scope.rows, key, kind_mask=codex_item_masks.get(key, 0)
                )
            ):
                continue
            sub_scope = codex_item_scope.with_rows(items)
            if not sub_scope.pos_int_cands(min_coverage=0.90):
                continue
            sub_masks = sub_scope.profile.kind_masks
            if any(
                sub_scope.with_rows(
                    env.cache.nested_rows(items, dkey, kind_mask=sub_masks.get(dkey, 0))
                ).tm_cands()
                for dkey in sub_scope.profile.keys_of_kind("dict")
            ):
                codex_dialog_by_key[key] = items
                codex_dialog_scored.append((key, float(len(items))))
        codex_dialog_list_cands = dominant_leader(codex_dialog_scored, 2)
        raw_codex_dialogs = codex_item_scope.resolve(
            "subQuests.items.dialogs", codex_dialog_list_cands, "Codex dialogs container"
        )
        codex_dialog_scope = codex_item_scope.nested(
            raw_codex_dialogs, precomputed=codex_dialog_by_key
        )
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

    if env.cache.has_binoutput_group(schema_models.BINOUTPUT_INTERACTION_GROUP):
        _resolve_interaction_schema(
            env,
            dialog_node_ids=dialog_node_ids | talk_excel_init_dialogs,
            talk_excel_ids=talk_excel_ids,
            cutscene_stems=cutscene_stems,
        )

    if env.cache.has_binoutput_group(schema_models.BINOUTPUT_STORY_GROUP):
        _resolve_story_schema(
            env,
            quest_ids=quest_ids,
            free_group_talk_ids=env.cache.free_group_talk_ids(),
        )

    if env.cache.has_binoutput_group(schema_models.BINOUTPUT_VOICE_ITEMS_GROUP):
        _resolve_voice_items_schema(
            env,
            voice_target_ids=dialog_node_ids | talk_excel_init_dialogs | reminder_ids,
        )
