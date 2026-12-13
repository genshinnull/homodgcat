from typing import Literal

import msgspec

FieldKind = Literal["str", "int", "int_list", "str_list", "dict", "dict_list"]
ResolutionTier = Literal["override", "tier1", "tier1+identical_twin", "tier3"]

MANUAL_TEXTMAP_TABLE = "ExcelBinOutput/ManualTextMapConfigData.json"
LOCALIZATION_TABLE = "ExcelBinOutput/LocalizationExcelConfigData.json"
DOCUMENT_TABLE = "ExcelBinOutput/DocumentExcelConfigData.json"
WEAPON_TABLE = "ExcelBinOutput/WeaponExcelConfigData.json"
RELIQUARY_TABLE = "ExcelBinOutput/ReliquaryExcelConfigData.json"
AVATAR_COSTUME_TABLE = "ExcelBinOutput/AvatarCostumeExcelConfigData.json"
AVATAR_FLYCLOAK_TABLE = "ExcelBinOutput/AvatarFlycloakExcelConfigData.json"

NPC_TABLE = "ExcelBinOutput/NpcExcelConfigData.json"
GADGET_TABLE = "ExcelBinOutput/GadgetExcelConfigData.json"
MAIN_QUEST_TABLE = "ExcelBinOutput/MainQuestExcelConfigData.json"
CHAPTER_TABLE = "ExcelBinOutput/ChapterExcelConfigData.json"
NEW_ACTIVITY_TABLE = "ExcelBinOutput/NewActivityExcelConfigData.json"
NEW_ACTIVITY_MAIN_QUEST_TABLE = "ExcelBinOutput/NewActivityMainQuestDataExcelConfigData.json"
ANECDOTE_TABLE = "ExcelBinOutput/AnecdoteExcelConfigData.json"
REMINDER_TABLE = "ExcelBinOutput/ReminderExcelConfigData.json"
QUEST_CODEX_TABLE = "ExcelBinOutput/QuestCodexExcelConfigData.json"
TALK_EXCEL_TABLE = "ExcelBinOutput/TalkExcelConfigData_*.json"

BINOUTPUT_TALK_GROUP = "BinOutput/Talk/**/*.json"
BINOUTPUT_TALK_COOP_GROUP = "BinOutput/Talk/Coop/*.json"
BINOUTPUT_QUEST_GROUP = "BinOutput/Quest/*.json"
BINOUTPUT_CODEX_QUEST_GROUP = "BinOutput/CodexQuest/*.json"
BINOUTPUT_CUTSCENE_GROUP = "BinOutput/Cutscene/*.json"
BINOUTPUT_ACTIVITY_GROUP = "BinOutput/Talk/ActivityGroup/*.json"
BINOUTPUT_GADGET_GROUP = "BinOutput/Talk/GadgetGroup/*.json"
BINOUTPUT_STORYBOARD_GROUP = "BinOutput/Talk/StoryboardGroup/*.json"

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
        "StoryboardGroup",
    )
)

_FIELD_KINDS: tuple[FieldKind, ...] = ("str", "int", "int_list", "str_list", "dict", "dict_list")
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
    WEAPON_TABLE: _spec("id:int nameTextMapHash:int storyId:int"),
    RELIQUARY_TABLE: _spec("id:int nameTextMapHash:int storyId:int"),
    AVATAR_COSTUME_TABLE: _spec("skinId:int nameTextMapHash:int itemId:int"),
    AVATAR_FLYCLOAK_TABLE: _spec("flycloakId:int nameTextMapHash:int materialId:int"),
}

_REL_DIALOGUE_SPEC: dict[str, dict[str, FieldKind]] = {
    NPC_TABLE: _spec("id:int nameTextMapHash:int"),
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
    ANECDOTE_TABLE: _spec(
        "id:int npcId:int storyboardIds:int_list titleTextMapHash:int descTextMapHash:int"
    ),
    REMINDER_TABLE: _spec(
        "id:int nextReminderId:int speakerTextMapHash:int contentTextMapHash:int"
    ),
    QUEST_CODEX_TABLE: _spec("chapterId:int parentQuestId:int sortOrder:int"),
    TALK_EXCEL_TABLE: _spec("id:int questId:int initDialog:int loadType:str"),
    BINOUTPUT_TALK_GROUP: {
        **_spec("talkId:int type:str"),
        **_DIALOG_LIST_REQUIRED,
        **_DIALOG_LIST_OPTIONAL,
    },
    BINOUTPUT_TALK_COOP_GROUP: {**_spec("talkId:int type:str"), **_DIALOG_LIST_REQUIRED},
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
        "groupId:int talks:dict_list talks.id:int talks.questId:int "
        "talks.initDialog:int talks.npcId:int_list"
    ),
    BINOUTPUT_CODEX_QUEST_GROUP: _spec(
        "mainQuestId:int subQuests:dict_list subQuests.subQuestTitle:dict "
        "subQuests.subQuestTitle.textId:int subQuests.items:dict_list "
        "subQuests.items.itemId:int subQuests.items.nextItemId:int "
        "subQuests.items.dialogs:dict_list subQuests.items.dialogs.soundId:int "
        "subQuests.items.dialogs.text:dict subQuests.items.dialogs.text.textId:int"
    ),
    BINOUTPUT_CUTSCENE_GROUP: _spec(
        "normal:dict normal.videoConfig:dict normal.videoConfig.subtitleId:int "
        "normal.videoConfig.videoName:str"
    ),
}

_REL_DIALOGUE_OPTIONAL_SPEC: dict[str, dict[str, FieldKind]] = {
    CHAPTER_TABLE: _spec("groupId:int chapterImageTitleTextMapHash:int"),
    BINOUTPUT_TALK_COOP_GROUP: _DIALOG_LIST_OPTIONAL,
    BINOUTPUT_QUEST_GROUP: {**_DIALOG_LIST_OPTIONAL, **_spec("subQuests.showType:str")},
    BINOUTPUT_CODEX_QUEST_GROUP: _spec(
        "subQuests.items.nextItemIdList:int_list subQuests.items.cutsceneIndex:int "
        "subQuests.items.dialogs.soundType:str subQuests.items.dialogs.nextItemId:int"
    ),
    BINOUTPUT_CUTSCENE_GROUP: _spec(
        "normal.videoConfig.subtitleIdOther:int normal.videoConfig.videoNameOther:str"
    ),
}

CORE_TEXT_TABLES = {
    source_path: tuple(fields_spec) for source_path, fields_spec in _CORE_TEXT_SPEC.items()
}
REL_DIALOGUE_SOURCES = {
    source_path: tuple(fields_spec) for source_path, fields_spec in _REL_DIALOGUE_SPEC.items()
}
DIALOGUE_EXCEL_TABLES = tuple(
    source_path for source_path in REL_DIALOGUE_SOURCES if source_path.startswith("ExcelBinOutput/")
)
DIALOGUE_BINOUTPUT_GROUPS = tuple(
    source_path for source_path in REL_DIALOGUE_SOURCES if source_path.startswith("BinOutput/")
)
ALL_SCHEMA_SOURCES = {**CORE_TEXT_TABLES, **REL_DIALOGUE_SOURCES}
REL_DIALOGUE_OPTIONAL_FIELDS = {
    source_path: tuple(fields_spec)
    for source_path, fields_spec in _REL_DIALOGUE_OPTIONAL_SPEC.items()
}
CORE_TEXT_FIELD_KINDS = {
    (source_path, field_name): kind
    for source_path, fields_spec in _CORE_TEXT_SPEC.items()
    for field_name, kind in fields_spec.items()
}
REL_DIALOGUE_FIELD_KINDS = {
    (source_path, field_name): kind
    for spec in (_REL_DIALOGUE_SPEC, _REL_DIALOGUE_OPTIONAL_SPEC)
    for source_path, fields_spec in spec.items()
    for field_name, kind in fields_spec.items()
}
ALL_FIELD_KINDS = {**CORE_TEXT_FIELD_KINDS, **REL_DIALOGUE_FIELD_KINDS}


class SchemaError(RuntimeError):
    pass


class SchemaResolutionError(SchemaError):
    pass


class SchemaValidationError(SchemaError):
    pass


class SourceFieldMapping(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    fields: dict[str, str]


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
