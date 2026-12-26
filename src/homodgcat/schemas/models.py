from typing import Literal

import msgspec

from homodgcat.core.types import Locale

FieldKind = Literal[
    "str",
    "int",
    "int_list",
    "str_list",
    "dict",
    "dict_list",
    "dict_list_list",
    "str_or_int",
    "bool",
]
ResolutionTier = Literal["tier1", "tier1+identical_twin", "tier3"]

MANUAL_TEXTMAP_TABLE = "ExcelBinOutput/ManualTextMapConfigData.json"
LOCALIZATION_TABLE = "ExcelBinOutput/LocalizationExcelConfigData.json"
DOCUMENT_TABLE = "ExcelBinOutput/DocumentExcelConfigData.json"
WEAPON_TABLE = "ExcelBinOutput/WeaponExcelConfigData.json"
RELIQUARY_TABLE = "ExcelBinOutput/ReliquaryExcelConfigData.json"
AVATAR_COSTUME_TABLE = "ExcelBinOutput/AvatarCostumeExcelConfigData.json"
AVATAR_FLYCLOAK_TABLE = "ExcelBinOutput/AvatarFlycloakExcelConfigData.json"

NPC_TABLE = "ExcelBinOutput/NpcExcelConfigData.json"
AVATAR_TABLE = "ExcelBinOutput/AvatarExcelConfigData.json"
HOMEWORLD_NPC_TABLE = "ExcelBinOutput/HomeWorldNPCExcelConfigData.json"
HOMEWORLD_EVENT_TABLE = "ExcelBinOutput/HomeWorldEventExcelConfigData.json"
FURNITURE_SUITE_TABLE = "ExcelBinOutput/FurnitureSuiteExcelConfigData.json"
HOMEWORLD_FURNITURE_TABLE = "ExcelBinOutput/HomeWorldFurnitureExcelConfigData.json"
QUEST_PRIMARY_SCENERY_TABLE = "ExcelBinOutput/QuestPrimarySceneryExcelConfigData.json"
GADGET_TABLE = "ExcelBinOutput/GadgetExcelConfigData.json"
MAIN_QUEST_TABLE = "ExcelBinOutput/MainQuestExcelConfigData.json"
CHAPTER_TABLE = "ExcelBinOutput/ChapterExcelConfigData.json"
NEW_ACTIVITY_TABLE = "ExcelBinOutput/NewActivityExcelConfigData.json"
NEW_ACTIVITY_MAIN_QUEST_TABLE = "ExcelBinOutput/NewActivityMainQuestDataExcelConfigData.json"
ANECDOTE_TABLE = "ExcelBinOutput/AnecdoteExcelConfigData.json"
REMINDER_TABLE = "ExcelBinOutput/ReminderExcelConfigData.json"
QUEST_CODEX_TABLE = "ExcelBinOutput/QuestCodexExcelConfigData.json"
MAIN_QUEST_FMT_RELATE_TABLE = "ExcelBinOutput/MainQuestFmtQuestRelateExcelConfigData.json"
TALK_EXCEL_TABLE = "ExcelBinOutput/TalkExcelConfigData*.json"

BINOUTPUT_TALK_GROUP = "BinOutput/Talk/**/*.json"
BINOUTPUT_TALK_COOP_GROUP = "BinOutput/Talk/Coop/*.json"
BINOUTPUT_QUEST_GROUP = "BinOutput/Quest/*.json"
BINOUTPUT_CODEX_QUEST_GROUP = "BinOutput/CodexQuest/*.json"
BINOUTPUT_CUTSCENE_GROUP = "BinOutput/Cutscene/*.json"
BINOUTPUT_INTERACTION_GROUP = "BinOutput/InterAction/**/*.json"
BINOUTPUT_STORY_GROUP = "BinOutput/Story/*.json"
BINOUTPUT_ACTIVITY_GROUP = "BinOutput/Talk/ActivityGroup/*.json"
BINOUTPUT_GADGET_GROUP = "BinOutput/Talk/GadgetGroup/*.json"
BINOUTPUT_STORYBOARD_GROUP = "BinOutput/Talk/StoryboardGroup/*.json"
BINOUTPUT_NPC_GROUP = "BinOutput/Talk/NpcGroup/*.json"
BINOUTPUT_BLOSSOM_GROUP = "BinOutput/Talk/BlossomGroup/*.json"
BINOUTPUT_FURNITURE_GROUP = "BinOutput/Talk/FurnitureGroup/*.json"
BINOUTPUT_SCENERY_GROUP = "BinOutput/Talk/SceneryGroup/*.json"
BINOUTPUT_VOICE_ITEMS_GROUP = "BinOutput/Voice/Items/*.json"

GLOBAL_DIALOG_PATH = "BinOutput/Talk/Quest/GlobalDialog.json"

ORDINARY_TALK_EXCLUDED_DIRS: tuple[str, ...] = tuple(
    f"BinOutput/Talk/{dirname}/"
    for dirname in (
        "ActivityGroup",
        "BlossomGroup",
        "Coop",
        "FurnitureGroup",
        "GadgetGroup",
        "NpcGroup",
        "SceneryGroup",
        "StoryboardGroup",
    )
)

_FIELD_KINDS: tuple[FieldKind, ...] = (
    "str",
    "int",
    "int_list",
    "str_list",
    "dict",
    "dict_list",
    "dict_list_list",
    "str_or_int",
    "bool",
)
_KIND_MAP: dict[str, FieldKind] = {kind: kind for kind in _FIELD_KINDS}


def _spec(fields_def: str) -> dict[str, FieldKind]:
    return {
        name: _KIND_MAP[kind]
        for token in fields_def.split()
        for name, kind in (token.split(":", 1),)
    }


_DIALOG_LIST_REQUIRED = _spec(
    "dialogList:dict_list dialogList.id:int dialogList.nextDialogs:int_list "
    "dialogList.talkRole:dict dialogList.talkRole.type:str dialogList.talkRole.id:str "
    "dialogList.talkContentTextMapHash:int dialogList.talkRoleNameTextMapHash:int "
    "dialogList.talkShowType:str"
)
_DIALOG_LIST_OPTIONAL = _spec("dialogList.talkTitleTextMapHash:int dialogList.optionIcon:str")

_CORE_TEXT_SPEC: dict[str, dict[str, FieldKind]] = {
    MANUAL_TEXTMAP_TABLE: _spec("textMapId:str textMapContentTextMapHash:int"),
    LOCALIZATION_TABLE: _spec("id:int scPath:str enPath:str"),
    DOCUMENT_TABLE: _spec("id:int contentLocalizedIds:int_list titleTextMapHash:int"),
    WEAPON_TABLE: _spec("nameTextMapHash:int storyId:int"),
    RELIQUARY_TABLE: _spec("nameTextMapHash:int storyId:int"),
    AVATAR_COSTUME_TABLE: _spec("nameTextMapHash:int itemId:int"),
    AVATAR_FLYCLOAK_TABLE: _spec("nameTextMapHash:int materialId:int"),
}

_DIALOGUE_SPEC: dict[str, dict[str, FieldKind]] = {
    NPC_TABLE: _spec("id:int nameTextMapHash:int"),
    AVATAR_TABLE: _spec("id:int nameTextMapHash:int"),
    HOMEWORLD_NPC_TABLE: _spec("npcID:int"),
    HOMEWORLD_EVENT_TABLE: _spec("eventID:int eventType:str avatarID:int furnitureSuitID:int"),
    FURNITURE_SUITE_TABLE: _spec("suiteID:int suiteNameTextMapHash:int"),
    HOMEWORLD_FURNITURE_TABLE: _spec("id:int nameTextMapHash:int"),
    QUEST_PRIMARY_SCENERY_TABLE: _spec("sceneryId:int activityCondId:int questIdList:int_list"),
    GADGET_TABLE: _spec("id:int nameTextMapHash:int"),
    MAIN_QUEST_TABLE: _spec(
        "id:int chapterId:int series:int type:str mainQuestTag:str "
        "activityId:int suggestTrackMainQuestList:int_list "
        "titleTextMapHash:int descTextMapHash:int"
    ),
    CHAPTER_TABLE: _spec(
        "id:int beginQuestId:int endQuestId:int style:str "
        "chapterTitleTextMapHash:int chapterNumTextMapHash:int"
    ),
    NEW_ACTIVITY_TABLE: _spec("activityId:int nameTextMapHash:int"),
    NEW_ACTIVITY_MAIN_QUEST_TABLE: _spec("activityType:int questIdList:int_list"),
    ANECDOTE_TABLE: _spec("id:int storyboardIds:int_list titleTextMapHash:int descTextMapHash:int"),
    REMINDER_TABLE: _spec(
        "id:int nextReminderId:int speakerTextMapHash:int contentTextMapHash:int"
    ),
    QUEST_CODEX_TABLE: _spec("chapterId:int parentQuestId:int sortOrder:int"),
    MAIN_QUEST_FMT_RELATE_TABLE: _spec("mainQuestID:int preMainQuestIds:int_list"),
    TALK_EXCEL_TABLE: _spec("id:int questId:int initDialog:int loadType:str"),
    BINOUTPUT_TALK_GROUP: {
        **_spec("talkId:int type:str"),
        **_DIALOG_LIST_REQUIRED,
        **_DIALOG_LIST_OPTIONAL,
    },
    BINOUTPUT_TALK_COOP_GROUP: {**_spec("talkId:int"), **_DIALOG_LIST_REQUIRED},
    BINOUTPUT_QUEST_GROUP: {
        **_spec(
            "id:int subQuests:dict_list subQuests.subId:int subQuests.order:int "
            "subQuests.descTextMapHash:int subQuests.stepDescTextMapHash:int "
            "subQuests.finishCond:dict_list subQuests.finishCond.type:str "
            "subQuests.finishCond.param:int_list talks:dict_list talks.id:int "
            "talks.initDialog:int talks.nextTalks:int_list talks.beginCond:dict_list "
            "talks.beginCondComb:str talks.beginCond.type:str talks.beginCond.param:str_list"
        ),
        **_DIALOG_LIST_REQUIRED,
    },
    BINOUTPUT_ACTIVITY_GROUP: _spec(
        "activityId:int talks:dict_list talks.id:int talks.initDialog:int"
    ),
    BINOUTPUT_GADGET_GROUP: _spec(
        "talks:dict_list talks.id:int talks.questId:int talks.initDialog:int"
    ),
    BINOUTPUT_STORYBOARD_GROUP: _spec(
        "talks:dict_list talks.id:int talks.questId:int talks.initDialog:int"
    ),
    BINOUTPUT_NPC_GROUP: _spec("npcId:int talks:dict_list talks.id:int talks.initDialog:int"),
    BINOUTPUT_BLOSSOM_GROUP: _spec("id:int initDialog:int npcId:int_list loadType:str"),
    BINOUTPUT_FURNITURE_GROUP: _spec(
        "furnitureId:int talks:dict_list talks.id:int talks.initDialog:int talks.questId:int"
    ),
    BINOUTPUT_SCENERY_GROUP: _spec(
        "sceneryId:int talks:dict_list talks.id:int talks.initDialog:int talks.questId:int"
    ),
    BINOUTPUT_CODEX_QUEST_GROUP: _spec(
        "mainQuestId:int subQuests:dict_list subQuests.subQuestTitle:dict "
        "subQuests.subQuestTitle.textId:int subQuests.items:dict_list "
        "subQuests.items.itemId:int subQuests.items.nextItemId:int "
        "subQuests.items.dialogs:dict_list subQuests.items.dialogs.soundId:int"
    ),
    BINOUTPUT_CUTSCENE_GROUP: _spec(
        "normal:dict normal.videoConfig:dict normal.videoConfig.subtitleId:int "
        "normal.videoConfig.videoName:str"
    ),
    BINOUTPUT_INTERACTION_GROUP: _spec("group:dict_list_list group.type:str group.dialogID:int"),
    BINOUTPUT_STORY_GROUP: _spec(
        "mainQuestContainer:dict mainQuestContainer.mainQuestId:int "
        "graphContainer:dict graphContainer.graphs:dict_list "
        "graphContainer.graphs.items:dict_list"
    ),
    BINOUTPUT_VOICE_ITEMS_GROUP: _spec(
        "gameTrigger:str gameTriggerArgs:int sourceNames:dict_list sourceNames.sourceFileName:str"
    ),
}

_DIALOGUE_OPTIONAL_SPEC: dict[str, dict[str, FieldKind]] = {
    NPC_TABLE: _spec("jsonName:str invisiable:bool isDaily:bool isActivityDailyNpc:bool"),
    HOMEWORLD_NPC_TABLE: _spec("avatarID:int furnitureID:int talkIDs:int_list"),
    HOMEWORLD_EVENT_TABLE: _spec("talkID:int"),
    FURNITURE_SUITE_TABLE: _spec("suiteDescTextMapHash:int"),
    HOMEWORLD_FURNITURE_TABLE: _spec("descTextMapHash:int"),
    MAIN_QUEST_TABLE: _spec("showType:str"),
    CHAPTER_TABLE: _spec("groupId:int chapterImageTitleTextMapHash:int"),
    QUEST_CODEX_TABLE: _spec("isDisuse:bool"),
    TALK_EXCEL_TABLE: _spec(
        "npcId:int_list beginCond:dict_list beginCond.type:str beginCond.param:str_list "
        "nextTalks:int_list performCfg:str"
    ),
    BINOUTPUT_TALK_COOP_GROUP: _spec("dialogList.optionIcon:str"),
    BINOUTPUT_QUEST_GROUP: {
        **_DIALOG_LIST_OPTIONAL,
        **_spec(
            "subQuests.showType:str subQuests.exclusiveNpcList:int_list "
            "talks.npcId:int_list talks.performCfg:str freeStyleDic:dict"
        ),
    },
    BINOUTPUT_ACTIVITY_GROUP: _spec(
        "talks.npcId:int_list talks.nextTalks:int_list talks.beginCond:dict_list "
        "talks.beginCondComb:str talks.beginCond.type:str talks.beginCond.param:str_list "
        "talks.performCfg:str"
    ),
    BINOUTPUT_GADGET_GROUP: _spec(
        "groupId:int configId:int talks.nextTalks:int_list talks.beginCond:dict_list "
        "talks.beginCondComb:str talks.beginCond.type:str talks.beginCond.param:str_list "
        "talks.performCfg:str"
    ),
    BINOUTPUT_STORYBOARD_GROUP: _spec("talks.performCfg:str"),
    BINOUTPUT_NPC_GROUP: _spec(
        "talks.npcId:int_list talks.nextTalks:int_list talks.beginCond:dict_list "
        "talks.beginCondComb:str talks.beginCond.type:str talks.beginCond.param:str_list "
        "talks.performCfg:str"
    ),
    BINOUTPUT_BLOSSOM_GROUP: _spec(
        "beginCond:dict_list beginCondComb:str beginCond.type:str beginCond.param:str_list"
    ),
    BINOUTPUT_SCENERY_GROUP: _spec(
        "talks.npcId:int_list talks.nextTalks:int_list talks.beginCond:dict_list "
        "talks.beginCondComb:str talks.beginCond.type:str talks.beginCond.param:str_list "
        "talks.performCfg:str"
    ),
    BINOUTPUT_CODEX_QUEST_GROUP: _spec(
        "subQuests.items.nextItemIdList:int_list subQuests.items.cutsceneIndex:int "
        "subQuests.items.itemType:str "
        "subQuests.items.speakerText:dict subQuests.items.speakerText.textType:str_or_int "
        "subQuests.items.dialogs.soundType:str subQuests.items.dialogs.nextItemId:int"
    ),
    BINOUTPUT_CUTSCENE_GROUP: _spec(
        "normal.videoConfig.subtitleIdOther:int normal.videoConfig.videoNameOther:str"
    ),
    BINOUTPUT_INTERACTION_GROUP: _spec(
        "groupId:dict_list groupId.grpId:int group.dialogIDOther:int "
        "group.dialogIDList:int_list group.grpIDList:int_list "
        "group.audioDialogID:int group.cutsceneIndex:int"
    ),
    BINOUTPUT_STORY_GROUP: _spec(
        "graphContainer.graphs.items.payload:dict "
        "graphContainer.graphs.items.payload.narratorTalkId:int "
        "graphContainer.graphs.items.payload.narratorType:str"
    ),
    BINOUTPUT_VOICE_ITEMS_GROUP: _spec("sourceNames.gender:int sourceNames.avatarName:str"),
}

CORE_TEXT_TABLES = {
    source_path: tuple(fields_spec) for source_path, fields_spec in _CORE_TEXT_SPEC.items()
}
DIALOGUE_SOURCES = {
    source_path: tuple(fields_spec) for source_path, fields_spec in _DIALOGUE_SPEC.items()
}
REQUIRED_DIALOGUE_SOURCES: frozenset[str] = frozenset(
    {
        NPC_TABLE,
        MAIN_QUEST_TABLE,
        TALK_EXCEL_TABLE,
        BINOUTPUT_TALK_GROUP,
        BINOUTPUT_QUEST_GROUP,
    }
)
OPTIONAL_DIALOGUE_SOURCES: frozenset[str] = frozenset(DIALOGUE_SOURCES) - REQUIRED_DIALOGUE_SOURCES
DIALOGUE_EXCEL_TABLES = tuple(
    source_path for source_path in DIALOGUE_SOURCES if source_path.startswith("ExcelBinOutput/")
)
DIALOGUE_BINOUTPUT_GROUPS = tuple(
    source_path for source_path in DIALOGUE_SOURCES if source_path.startswith("BinOutput/")
)
ALL_SCHEMA_SOURCES = {**CORE_TEXT_TABLES, **DIALOGUE_SOURCES}
DIALOGUE_OPTIONAL_FIELDS = {
    source_path: tuple(fields_spec) for source_path, fields_spec in _DIALOGUE_OPTIONAL_SPEC.items()
}
ALL_FIELD_KINDS = {
    (source_path, field_name): kind
    for spec in (_CORE_TEXT_SPEC, _DIALOGUE_SPEC, _DIALOGUE_OPTIONAL_SPEC)
    for source_path, fields_spec in spec.items()
    for field_name, kind in fields_spec.items()
}


class SchemaError(RuntimeError):
    pass


class SchemaResolutionError(SchemaError):
    pass


class SchemaValidationError(SchemaError):
    pass


class SourceFieldMapping(
    msgspec.Struct, frozen=True, forbid_unknown_fields=True, omit_defaults=True
):
    fields: dict[str, str]
    required_element_keys: tuple[str, ...] = ()


class FieldMapping(msgspec.Struct, kw_only=True, frozen=True, forbid_unknown_fields=True):
    version: str
    sources: dict[str, SourceFieldMapping]

    def get_fields(self, source_path: str) -> dict[str, str]:
        if (entry := self.sources.get(source_path)) is None:
            raise KeyError(
                f"Source {source_path!r} not found in FieldMapping for version {self.version!r}"
            )
        return entry.fields

    def raw_key(self, source_path: str, canonical_field: str) -> str:
        fields = self.get_fields(source_path)
        if canonical_field not in fields:
            raise KeyError(
                f"Canonical field {canonical_field!r} not mapped for {source_path!r} "
                f"in version {self.version!r}"
            )
        return fields[canonical_field]


class ResolverConfig(msgspec.Struct, kw_only=True, frozen=True):
    min_readable_rows: int = 100
    min_doc_join_rate: float = 0.80
    min_doc_join_matches: int = 1
    min_textmap_hit_rate: float = 0.50
    min_textmap_matches: int = 1
    min_id_coverage: float = 0.99
    min_str_id_coverage: float = 0.90
    min_str_id_uniqueness: float = 0.95
    min_fk_join_rate: float = 0.70
    talk_sample_size: int = 2500
    min_talk_title_hits: int = 15


class FieldDiagnostic(msgspec.Struct, kw_only=True, frozen=True):
    source: str
    canonical_field: str
    raw_key: str
    tier: ResolutionTier | None = None
    detail: str = ""


class ResolutionReport(msgspec.Struct, kw_only=True, frozen=True):
    version: str
    diagnostics: tuple[FieldDiagnostic, ...]


class ValidationReport(msgspec.Struct, kw_only=True, frozen=True):
    version: str
    ok: bool
    diagnostics: tuple[FieldDiagnostic, ...]


class SchemaCheckItem(msgspec.Struct, kw_only=True, frozen=True):
    snapshot_version: str
    mapping_version: str
    ok: bool
    tables: int = 0
    fields: int = 0
    tiers: dict[str, int] = msgspec.field(default_factory=dict)
    diagnostics: tuple[FieldDiagnostic, ...] = ()
    error: str | None = None


class SchemaCheckReport(msgspec.Struct, kw_only=True, frozen=True):
    ok: bool
    snapshots: tuple[SchemaCheckItem, ...]


class CoreSchemaBootData(msgspec.Struct, kw_only=True, frozen=True):
    version: str
    mapping: FieldMapping
    report: ResolutionReport
    valid_hash_ints: tuple[int, ...] = ()
    manual_textmap: dict[Locale, dict[str, str]] = msgspec.field(default_factory=dict)
    title_textmaps: dict[Locale, dict[str, str]] = msgspec.field(default_factory=dict)
