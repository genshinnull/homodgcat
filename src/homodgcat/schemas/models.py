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

_XL, _BO = "ExcelBinOutput/", "BinOutput/"
MANUAL_TEXTMAP_TABLE = f"{_XL}ManualTextMapConfigData.json"
LOCALIZATION_TABLE = f"{_XL}LocalizationExcelConfigData.json"
DOCUMENT_TABLE = f"{_XL}DocumentExcelConfigData.json"
WEAPON_TABLE = f"{_XL}WeaponExcelConfigData.json"
RELIQUARY_TABLE = f"{_XL}ReliquaryExcelConfigData.json"
AVATAR_COSTUME_TABLE = f"{_XL}AvatarCostumeExcelConfigData.json"
AVATAR_FLYCLOAK_TABLE = f"{_XL}AvatarFlycloakExcelConfigData.json"
NPC_TABLE = f"{_XL}NpcExcelConfigData.json"
AVATAR_TABLE = f"{_XL}AvatarExcelConfigData.json"
HOMEWORLD_NPC_TABLE = f"{_XL}HomeWorldNPCExcelConfigData.json"
HOMEWORLD_EVENT_TABLE = f"{_XL}HomeWorldEventExcelConfigData.json"
FURNITURE_SUITE_TABLE = f"{_XL}FurnitureSuiteExcelConfigData.json"
HOMEWORLD_FURNITURE_TABLE = f"{_XL}HomeWorldFurnitureExcelConfigData.json"
QUEST_PRIMARY_SCENERY_TABLE = f"{_XL}QuestPrimarySceneryExcelConfigData.json"
GADGET_TABLE = f"{_XL}GadgetExcelConfigData.json"
MAIN_QUEST_TABLE = f"{_XL}MainQuestExcelConfigData.json"
CHAPTER_TABLE = f"{_XL}ChapterExcelConfigData.json"
NEW_ACTIVITY_TABLE = f"{_XL}NewActivityExcelConfigData.json"
NEW_ACTIVITY_MAIN_QUEST_TABLE = f"{_XL}NewActivityMainQuestDataExcelConfigData.json"
ANECDOTE_TABLE = f"{_XL}AnecdoteExcelConfigData.json"
REMINDER_TABLE = f"{_XL}ReminderExcelConfigData.json"
QUEST_CODEX_TABLE = f"{_XL}QuestCodexExcelConfigData.json"
MAIN_QUEST_FMT_RELATE_TABLE = f"{_XL}MainQuestFmtQuestRelateExcelConfigData.json"
TALK_EXCEL_TABLE = f"{_XL}TalkExcelConfigData*.json"

BINOUTPUT_TALK_GROUP = f"{_BO}Talk/**/*.json"
BINOUTPUT_TALK_COOP_GROUP = f"{_BO}Talk/Coop/*.json"
BINOUTPUT_QUEST_GROUP = f"{_BO}Quest/*.json"
BINOUTPUT_CODEX_QUEST_GROUP = f"{_BO}CodexQuest/*.json"
BINOUTPUT_CUTSCENE_GROUP = f"{_BO}Cutscene/*.json"
BINOUTPUT_INTERACTION_GROUP = f"{_BO}InterAction/**/*.json"
BINOUTPUT_STORY_GROUP = f"{_BO}Story/*.json"
BINOUTPUT_ACTIVITY_GROUP = f"{_BO}Talk/ActivityGroup/*.json"
BINOUTPUT_GADGET_GROUP = f"{_BO}Talk/GadgetGroup/*.json"
BINOUTPUT_STORYBOARD_GROUP = f"{_BO}Talk/StoryboardGroup/*.json"
BINOUTPUT_NPC_GROUP = f"{_BO}Talk/NpcGroup/*.json"
BINOUTPUT_BLOSSOM_GROUP = f"{_BO}Talk/BlossomGroup/*.json"
BINOUTPUT_FURNITURE_GROUP = f"{_BO}Talk/FurnitureGroup/*.json"
BINOUTPUT_SCENERY_GROUP = f"{_BO}Talk/SceneryGroup/*.json"
BINOUTPUT_VOICE_ITEMS_GROUP = f"{_BO}Voice/Items/*.json"
GLOBAL_DIALOG_PATH = f"{_BO}Talk/Quest/GlobalDialog.json"
_EXCL_TALK_NAMES = (
    "ActivityGroup",
    "BlossomGroup",
    "Coop",
    "FurnitureGroup",
    "GadgetGroup",
    "NpcGroup",
    "SceneryGroup",
    "StoryboardGroup",
)
ORDINARY_TALK_EXCLUDED_DIRS: tuple[str, ...] = tuple(f"{_BO}Talk/{d}/" for d in _EXCL_TALK_NAMES)

_K: dict[str, FieldKind] = {
    "s": "str",
    "i": "int",
    "I": "int_list",
    "S": "str_list",
    "d": "dict",
    "D": "dict_list",
    "L": "dict_list_list",
    "x": "str_or_int",
    "b": "bool",
}


def _p(prefix: str, spec: str) -> str:
    return " ".join(f"{prefix}.{t}" for t in spec.split())


def _spec(s: str) -> dict[str, FieldKind]:
    return {n: _K[k] for tok in s.split() for n, k in (tok.split(":", 1),)}


_DL_REQ = "dialogList:D " + _p(
    "dialogList",
    "id:i nextDialogs:I talkRole:d talkRole.type:s talkRole.id:s "
    "talkContentTextMapHash:i talkRoleNameTextMapHash:i talkShowType:s",
)
_DL_OPT = "dialogList.talkTitleTextMapHash:i dialogList.optionIcon:s"
_ID_NAME = "id:i nameTextMapHash:i"
_TK = "talks:D talks.id:i talks.initDialog:i"
_TK_Q = "talks:D talks.id:i talks.questId:i talks.initDialog:i"
_BC = "beginCond:D beginCondComb:s beginCond.type:s beginCond.param:S"
_TG_C = _p("talks", f"nextTalks:I {_BC} performCfg:s")
_TG_O = f"talks.npcId:I {_TG_C}"
_SQ = "subQuests:D " + _p(
    "subQuests",
    "subId:i order:i descTextMapHash:i stepDescTextMapHash:i "
    "finishCond:D finishCond.type:s finishCond.param:I",
)

_CORE_RAW: dict[str, str] = {
    MANUAL_TEXTMAP_TABLE: "textMapId:s textMapContentTextMapHash:i",
    LOCALIZATION_TABLE: "id:i scPath:s enPath:s",
    DOCUMENT_TABLE: "id:i contentLocalizedIds:I titleTextMapHash:i",
    WEAPON_TABLE: "nameTextMapHash:i storyId:i",
    RELIQUARY_TABLE: "nameTextMapHash:i storyId:i",
    AVATAR_COSTUME_TABLE: "nameTextMapHash:i itemId:i",
    AVATAR_FLYCLOAK_TABLE: "nameTextMapHash:i materialId:i",
}

_DLG_RAW: dict[str, tuple[str, str]] = {
    NPC_TABLE: (_ID_NAME, "jsonName:s invisiable:b isDaily:b isActivityDailyNpc:b"),
    AVATAR_TABLE: (_ID_NAME, ""),
    HOMEWORLD_NPC_TABLE: ("npcID:i", "avatarID:i furnitureID:i talkIDs:I"),
    HOMEWORLD_EVENT_TABLE: ("eventID:i eventType:s avatarID:i furnitureSuitID:i", "talkID:i"),
    FURNITURE_SUITE_TABLE: ("suiteID:i suiteNameTextMapHash:i", "suiteDescTextMapHash:i"),
    HOMEWORLD_FURNITURE_TABLE: (_ID_NAME, "descTextMapHash:i"),
    QUEST_PRIMARY_SCENERY_TABLE: ("sceneryId:i activityCondId:i questIdList:I", ""),
    GADGET_TABLE: (_ID_NAME, ""),
    MAIN_QUEST_TABLE: (
        (
            "id:i chapterId:i series:i type:s mainQuestTag:s activityId:i "
            "suggestTrackMainQuestList:I titleTextMapHash:i descTextMapHash:i"
        ),
        "showType:s",
    ),
    CHAPTER_TABLE: (
        (
            "id:i beginQuestId:i endQuestId:i style:s "
            "chapterTitleTextMapHash:i chapterNumTextMapHash:i"
        ),
        "groupId:i chapterImageTitleTextMapHash:i",
    ),
    NEW_ACTIVITY_TABLE: ("activityId:i nameTextMapHash:i", ""),
    NEW_ACTIVITY_MAIN_QUEST_TABLE: ("activityType:i questIdList:I", ""),
    ANECDOTE_TABLE: ("id:i storyboardIds:I titleTextMapHash:i descTextMapHash:i", ""),
    REMINDER_TABLE: ("id:i nextReminderId:i speakerTextMapHash:i contentTextMapHash:i", ""),
    QUEST_CODEX_TABLE: ("chapterId:i parentQuestId:i sortOrder:i", "isDisuse:b"),
    MAIN_QUEST_FMT_RELATE_TABLE: ("mainQuestID:i preMainQuestIds:I", ""),
    TALK_EXCEL_TABLE: (
        "id:i questId:i initDialog:i loadType:s",
        "npcId:I beginCond:D beginCond.type:s beginCond.param:S nextTalks:I performCfg:s",
    ),
    BINOUTPUT_TALK_GROUP: (f"talkId:i type:s {_DL_REQ} {_DL_OPT}", ""),
    BINOUTPUT_TALK_COOP_GROUP: (f"talkId:i {_DL_REQ}", "dialogList.optionIcon:s"),
    BINOUTPUT_QUEST_GROUP: (
        f"id:i {_SQ} {_TK} {_p('talks', f'nextTalks:I {_BC}')} {_DL_REQ}",
        (
            f"{_DL_OPT} subQuests.showType:s subQuests.exclusiveNpcList:I "
            "talks.npcId:I talks.performCfg:s freeStyleDic:d"
        ),
    ),
    BINOUTPUT_ACTIVITY_GROUP: (f"activityId:i {_TK}", _TG_O),
    BINOUTPUT_GADGET_GROUP: (_TK_Q, f"groupId:i configId:i {_TG_C}"),
    BINOUTPUT_STORYBOARD_GROUP: (_TK_Q, "talks.performCfg:s"),
    BINOUTPUT_NPC_GROUP: (f"npcId:i {_TK}", _TG_O),
    BINOUTPUT_BLOSSOM_GROUP: ("id:i initDialog:i npcId:I loadType:s", _BC),
    BINOUTPUT_FURNITURE_GROUP: (f"furnitureId:i {_TK} talks.questId:i", ""),
    BINOUTPUT_SCENERY_GROUP: (f"sceneryId:i {_TK} talks.questId:i", _TG_O),
    BINOUTPUT_CODEX_QUEST_GROUP: (
        "mainQuestId:i subQuests:D "
        + _p(
            "subQuests",
            "subQuestTitle:d subQuestTitle.textId:i items:D items.itemId:i "
            "items.nextItemId:i items.dialogs:D items.dialogs.soundId:i",
        ),
        _p(
            "subQuests.items",
            "nextItemIdList:I cutsceneIndex:i itemType:s speakerText:d "
            "speakerText.textType:x dialogs.soundType:s dialogs.nextItemId:i",
        ),
    ),
    BINOUTPUT_CUTSCENE_GROUP: (
        "normal:d normal.videoConfig:d " + _p("normal.videoConfig", "subtitleId:i videoName:s"),
        _p("normal.videoConfig", "subtitleIdOther:i videoNameOther:s"),
    ),
    BINOUTPUT_INTERACTION_GROUP: (
        "group:L group.type:s group.dialogID:i",
        "groupId:D groupId.grpId:i "
        + _p("group", "dialogIDOther:i dialogIDList:I grpIDList:I audioDialogID:i cutsceneIndex:i"),
    ),
    BINOUTPUT_STORY_GROUP: (
        (
            "mainQuestContainer:d mainQuestContainer.mainQuestId:i graphContainer:d "
            "graphContainer.graphs:D graphContainer.graphs.items:D"
        ),
        "graphContainer.graphs.items.payload:d "
        + _p("graphContainer.graphs.items.payload", "narratorTalkId:i narratorType:s"),
    ),
    BINOUTPUT_VOICE_ITEMS_GROUP: (
        "gameTrigger:s gameTriggerArgs:i sourceNames:D sourceNames.sourceFileName:s",
        "sourceNames.gender:i sourceNames.avatarName:s",
    ),
}

_CORE_TEXT_SPEC = {p: _spec(s) for p, s in _CORE_RAW.items()}
_DIALOGUE_SPEC = {p: _spec(req) for p, (req, _) in _DLG_RAW.items()}
_DIALOGUE_OPT_SPEC = {p: _spec(opt) for p, (_, opt) in _DLG_RAW.items() if opt}

CORE_TEXT_TABLES = {p: tuple(s) for p, s in _CORE_TEXT_SPEC.items()}
DIALOGUE_SOURCES = {p: tuple(s) for p, s in _DIALOGUE_SPEC.items()}
REQUIRED_DIALOGUE_SOURCES: frozenset[str] = frozenset(
    {NPC_TABLE, MAIN_QUEST_TABLE, TALK_EXCEL_TABLE, BINOUTPUT_TALK_GROUP, BINOUTPUT_QUEST_GROUP}
)
OPTIONAL_DIALOGUE_SOURCES: frozenset[str] = frozenset(DIALOGUE_SOURCES) - REQUIRED_DIALOGUE_SOURCES
DIALOGUE_EXCEL_TABLES = tuple(p for p in DIALOGUE_SOURCES if p.startswith(_XL))
DIALOGUE_BINOUTPUT_GROUPS = tuple(p for p in DIALOGUE_SOURCES if p.startswith(_BO))
ALL_SCHEMA_SOURCES = {**CORE_TEXT_TABLES, **DIALOGUE_SOURCES}
DIALOGUE_OPTIONAL_FIELDS = {p: tuple(s) for p, s in _DIALOGUE_OPT_SPEC.items()}
ALL_FIELD_KINDS = {
    (p, f): k
    for spec in (_CORE_TEXT_SPEC, _DIALOGUE_SPEC, _DIALOGUE_OPT_SPEC)
    for p, fields in spec.items()
    for f, k in fields.items()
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
            raise KeyError(f"Source {source_path!r} not found in FieldMapping {self.version!r}")
        return entry.fields

    def raw_key(self, source_path: str, canonical_field: str) -> str:
        fields = self.get_fields(source_path)
        if canonical_field not in fields:
            raise KeyError(
                f"Field {canonical_field!r} not mapped for {source_path!r} in {self.version!r}"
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
