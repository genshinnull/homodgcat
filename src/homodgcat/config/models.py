from pathlib import Path
from typing import Annotated, Literal

import msgspec
from msgspec import Meta

from homodgcat.core.types import Channel, Locale
from homodgcat.core.version import Version

SourceKind = Literal["git", "directory"]

type NonEmptyStr = Annotated[str, Meta(min_length=1)]
type NonBlankStr = Annotated[str, Meta(pattern=r"\S")]
type RealnameId = Annotated[str, Meta(pattern=r"^\d+$")]
type CommitSha = Annotated[str, Meta(pattern=r"^[0-9a-fA-F]{7,40}$")]

DEFAULT_SOURCES_PATH = Path("sources.json")
DEFAULT_REGISTRY_PATH = Path("config/registry.json")
DEFAULT_SUBSTITUTIONS_PATH = Path("config/substitutions.json")
DEFAULT_MANIFEST_PIN_PATH = Path("config/manifest.sha256")

REL_CURRENT_SOURCE_ID = "rel-current"
BETA_READABLE_SOURCE_ID = "beta-readable"


class ConfigError(ValueError):
    pass


class DirectoryRegistryEntry(
    msgspec.Struct, tag="directory", tag_field="kind", frozen=True, forbid_unknown_fields=True
):
    channel: Channel
    version: NonEmptyStr


class GitRegistryEntry(
    msgspec.Struct, tag="git", tag_field="kind", frozen=True, forbid_unknown_fields=True
):
    channel: Channel
    commits: dict[str, CommitSha]


RegistryEntry = DirectoryRegistryEntry | GitRegistryEntry


class RegistrySource(msgspec.Struct, kw_only=True, frozen=True):
    id: str
    kind: SourceKind
    channel: Channel
    version: Version | None = None
    commits: dict[Version, str] = msgspec.field(default_factory=dict)


class SourceRegistry(msgspec.Struct, frozen=True):
    entries: dict[str, RegistrySource]


class ResolvedSourceConfig(RegistrySource, kw_only=True, frozen=True):
    path: Path


class SubstitutionEntry(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    chs: NonBlankStr = msgspec.field(name="CHS")
    en: NonBlankStr = msgspec.field(name="EN")

    def for_locale(self, locale: Locale) -> str:
        if locale == "CHS":
            return self.chs
        if locale == "EN":
            return self.en
        raise ValueError(f"Unsupported locale {locale!r}; expected 'CHS' or 'EN'")


class PlaceholderSubstitutions(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    nickname: SubstitutionEntry
    realnames: dict[RealnameId, SubstitutionEntry] = msgspec.field(default_factory=dict)


class TalkRoleSubstitutions(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    player: SubstitutionEntry = msgspec.field(name="TALK_ROLE_PLAYER")
    mate_avatar: SubstitutionEntry = msgspec.field(name="TALK_ROLE_MATE_AVATAR")


class SubstitutionTable(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    placeholders: PlaceholderSubstitutions
    talk_roles: TalkRoleSubstitutions

    def nickname(self, locale: Locale) -> str:
        return self.placeholders.nickname.for_locale(locale)

    def realname(self, realname_id: int | str, locale: Locale) -> str | None:
        entry = self.placeholders.realnames.get(str(realname_id))
        return entry.for_locale(locale) if entry is not None else None

    def talk_role(self, role_type: str, locale: Locale) -> str | None:
        if role_type == "TALK_ROLE_PLAYER":
            return self.talk_roles.player.for_locale(locale)
        if role_type == "TALK_ROLE_MATE_AVATAR":
            return self.talk_roles.mate_avatar.for_locale(locale)
        return None
