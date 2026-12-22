from __future__ import annotations

import logging
import re
from types import TracebackType
from typing import Literal, Self

import msgspec

logger = logging.getLogger(__name__)

Locale = Literal["CHS", "EN"]
TextSource = Literal["TextMap", "Readable", "Subtitle"]
Channel = Literal["REL", "BETA"]
ChangeKind = Literal["added", "modified"]
DialogueChangeFilter = Literal["all", "changed", "new"]
DialogueChangelogStatus = Literal["changed", "new"]
ExcelChangeKind = Literal["added", "modified", "removed"]
ExcelSearchScope = Literal["text", "raw"]
ChangelogFilter = Literal["added", "modified", "all"]
SearchSort = Literal[
    "relevance", "newest", "oldest", "alpha_asc", "alpha_desc", "length_asc", "length_desc"
]
FirstSeenKind = Literal["value", "pair"]
RefKind = Literal["excel", "dialogue", "none"]
JumpKind = Literal["collection", "conversation", "window"]
QuestFamily = Literal["AQ", "LQ", "EQ", "WQ", "IQ"]
CollectionKind = Literal[
    "quest",
    "anecdote",
    "activity_talk",
    "homeworld",
    "gcg",
    "role_combat",
    "npc",
    "interactable",
    "talk_type",
    "global_dialog",
    "reminder",
]
ConversationOriginKind = Literal[
    "narrator",
    "quest_optional",
    "quest_followup",
    "npc_other",
    "blossom",
    "gift_set",
]
ConditionBadgeKind = Literal[
    "quest_complete",
    "quest_active",
    "time_day",
    "time_night",
    "fetter_level",
    "active_avatar",
]
ConversationSourceKind = Literal["talk", "quest_dialog", "global_dialog", "reminder"]
DialogueRefSourceKind = Literal["talk", "quest_dialog", "global_dialog", "reminder", "subtitle"]
ActivityTargetKind = Literal["chapter", "quest", "activity_talk"]

CHANNELS: tuple[Channel, ...] = ("REL", "BETA")
LOCALES: tuple[Locale, ...] = ("CHS", "EN")
TEXT_SOURCES: tuple[TextSource, ...] = ("TextMap", "Readable", "Subtitle")
TEXT_SOURCE_RANK: dict[TextSource, int] = {"Readable": 0, "Subtitle": 1, "TextMap": 2}
QUEST_FAMILIES: tuple[QuestFamily, ...] = ("AQ", "LQ", "EQ", "WQ", "IQ")
BOUNDED_COLLECTION_KINDS: frozenset[CollectionKind] = frozenset(
    {
        "quest",
        "anecdote",
        "activity_talk",
        "homeworld",
        "gcg",
        "role_combat",
        "npc",
        "interactable",
    }
)
COLLECTION_KIND_ORDER: dict[CollectionKind, int] = {
    "quest": 0,
    "anecdote": 1,
    "activity_talk": 2,
    "homeworld": 3,
    "gcg": 4,
    "role_combat": 5,
    "npc": 6,
    "interactable": 7,
    "talk_type": 8,
    "global_dialog": 9,
    "reminder": 10,
}
QUEST_FAMILY_PRIORITY: dict[QuestFamily, int] = {
    family: idx for idx, family in enumerate(QUEST_FAMILIES)
}
TALK_ROLE_PLAYER = "TALK_ROLE_PLAYER"
UTF8_BOM_BYTES = b"\xef\xbb\xbf"
_ANY_JSON_DECODER = msgspec.json.Decoder()
TEXTMAP_FILE_RE = re.compile(
    r"^TextMap/(?:Text(?:Map)?(?:_Medium_?)?(?:CHS|EN)|Text(?:Map)?(?:CHS|EN)_Medium)(?:_\d+)?\.json$"
)


def normalize_excel_name(name: str) -> str:
    cleaned = name.strip()
    return cleaned[:-5] if cleaned.lower().endswith(".json") else cleaned


def decode_json_bytes(
    raw: bytes, *, context: str = "", version_label: str | None = None
) -> object | None:
    try:
        return _ANY_JSON_DECODER.decode(raw.removeprefix(UTF8_BOM_BYTES))
    except msgspec.DecodeError as exc:
        prefix = f"[{version_label}] " if version_label is not None else ""
        logger.warning("%sFailed to decode JSON %s: %s", prefix, context or "payload", exc)
        return None


def decode_json_rows(
    raw: bytes, *, context: str = "", version_label: str | None = None
) -> list[dict[str, object]]:
    parsed = decode_json_bytes(raw, context=context, version_label=version_label)
    items = (
        parsed if isinstance(parsed, list) else parsed.values() if isinstance(parsed, dict) else ()
    )
    return [row for row in items if isinstance(row, dict)]


def is_ascii_int(value: str, *, allow_negative: bool = False) -> bool:
    if not value or not value.isascii():
        return False
    digits = value[1:] if allow_negative and value[0] == "-" else value
    return bool(digits) and digits.isdigit()


class CloseableMixin:
    def close(self) -> None:
        pass

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()
