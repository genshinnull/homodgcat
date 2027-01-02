from __future__ import annotations

import logging
import re
from types import TracebackType
from typing import Literal, Self, cast, get_args

import msgspec

logger = logging.getLogger(__name__)

Locale = Literal["CHS", "EN"]
TextSource = Literal["TextMap", "Readable", "Subtitle"]
Channel = Literal["REL", "BETA"]
TextScope = Literal["latest", "all", "removed", "snapshot"]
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
    "talk_type",
    "global_dialog",
    "reminder",
]
ConversationOriginKind = Literal[
    "narrator", "quest_optional", "quest_followup", "npc_other", "blossom", "gift_set"
]
ConditionBadgeKind = Literal[
    "quest_complete", "quest_active", "time_day", "time_night", "fetter_level", "active_avatar"
]
ConversationSourceKind = Literal["talk", "quest_dialog", "global_dialog", "reminder"]
DialogueRefSourceKind = Literal["talk", "quest_dialog", "global_dialog", "reminder", "subtitle"]
ActivityTargetKind = Literal["chapter", "quest", "activity_talk"]

CHANNELS = cast("tuple[Channel, ...]", get_args(Channel))
LOCALES = cast("tuple[Locale, ...]", get_args(Locale))
TEXT_SOURCES = cast("tuple[TextSource, ...]", get_args(TextSource))
TEXT_SCOPES = cast("tuple[TextScope, ...]", get_args(TextScope))
TEXT_SOURCE_RANK: dict[TextSource, int] = {"Readable": 0, "Subtitle": 1, "TextMap": 2}
QUEST_FAMILIES = cast("tuple[QuestFamily, ...]", get_args(QuestFamily))
_COLLECTION_KINDS = cast("tuple[CollectionKind, ...]", get_args(CollectionKind))
BOUNDED_COLLECTION_KINDS: frozenset[CollectionKind] = frozenset(_COLLECTION_KINDS[:7])
COLLECTION_KIND_ORDER: dict[CollectionKind, int] = {k: i for i, k in enumerate(_COLLECTION_KINDS)}
QUEST_FAMILY_PRIORITY: dict[QuestFamily, int] = {f: i for i, f in enumerate(QUEST_FAMILIES)}
TALK_ROLE_PLAYER, UTF8_BOM_BYTES = "TALK_ROLE_PLAYER", b"\xef\xbb\xbf"
_ANY_JSON_DECODER = msgspec.json.Decoder()
TEXTMAP_FILE_RE = re.compile(
    r"^TextMap/(?:Text(?:Map)?(?:_Medium_?)?(?:CHS|EN)|Text(?:Map)?(?:CHS|EN)_Medium)(?:_\d+)?\.json$"
)


def normalize_excel_name(name: str) -> str:
    s = name.strip()
    return s[:-5] if s.lower().endswith(".json") else s


def decode_json_bytes(
    raw: bytes, *, context: str = "", version_label: str | None = None
) -> object | None:
    try:
        return _ANY_JSON_DECODER.decode(raw.removeprefix(UTF8_BOM_BYTES))
    except msgspec.DecodeError as exc:
        pfx = f"[{version_label}] " if version_label is not None else ""
        logger.warning("%sFailed to decode JSON %s: %s", pfx, context or "payload", exc)
        return None


def decode_json_rows(
    raw: bytes, *, context: str = "", version_label: str | None = None
) -> list[dict[str, object]]:
    p = decode_json_bytes(raw, context=context, version_label=version_label)
    items = p if isinstance(p, list) else p.values() if isinstance(p, dict) else ()
    return [row for row in items if isinstance(row, dict)]


def is_ascii_int(value: str, *, allow_negative: bool = False) -> bool:
    if not value or not value.isascii():
        return False
    d = value[1:] if allow_negative and value[0] == "-" else value
    return bool(d) and d.isdigit()


class CloseableMixin:
    def close(self) -> None:
        pass

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, et: type[BaseException] | None, ex: BaseException | None, tb: TracebackType | None
    ) -> None:
        self.close()
