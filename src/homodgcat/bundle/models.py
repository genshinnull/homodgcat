from __future__ import annotations

from collections.abc import Sequence

import msgspec

from homodgcat.core import types as core_types

MANIFEST_FILENAME = "manifest.json"
SQLITE_FILENAME = "data.sqlite"
TANTIVY_DIRNAME = "tantivy"
SCHEMAS_DIRNAME = "schemas"
DEFAULT_BUNDLE_URL = "https://storage.homodgcat.wiki/bundle.tar.zst"

REF_KIND_OTHER = 0
REF_KIND_NONE = 1
REF_KIND_EXCEL = 2
REF_KIND_DIALOGUE = 3

REF_KIND_TO_CODE: dict[core_types.RefKind, int] = {
    "none": REF_KIND_NONE,
    "excel": REF_KIND_EXCEL,
    "dialogue": REF_KIND_DIALOGUE,
}
CODE_TO_REF_KIND: dict[int, core_types.RefKind] = {
    code: kind for kind, code in REF_KIND_TO_CODE.items()
}

LOCALE_CHS = 0
LOCALE_EN = 1

LOCALE_TO_CODE: dict[core_types.Locale, int] = {
    "CHS": LOCALE_CHS,
    "EN": LOCALE_EN,
}
CODE_TO_LOCALE: dict[int, core_types.Locale] = {
    code: locale for locale, code in LOCALE_TO_CODE.items()
}

TEXT_SOURCE_TEXTMAP = 0
TEXT_SOURCE_READABLE = 1
TEXT_SOURCE_SUBTITLE = 2

VOICE_NS_DIALOG = 0
VOICE_NS_REMINDER = 1
VOICE_GENDER_ANY = 0
VOICE_GENDER_FEMALE = 1
VOICE_GENDER_MALE = 2

TEXT_SOURCE_TO_CODE: dict[core_types.TextSource, int] = {
    "TextMap": TEXT_SOURCE_TEXTMAP,
    "Readable": TEXT_SOURCE_READABLE,
    "Subtitle": TEXT_SOURCE_SUBTITLE,
}
CODE_TO_TEXT_SOURCE: dict[int, core_types.TextSource] = {
    code: source for source, code in TEXT_SOURCE_TO_CODE.items()
}


def unbounded_pool_collection_sql(column: str = "collection_id") -> str:
    return " AND ".join(
        f"{column} NOT GLOB '{kind}:*'" for kind in sorted(core_types.BOUNDED_COLLECTION_KINDS)
    )


class VersionRow(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    code: int
    label: str
    channel: core_types.Channel
    seq_idx: int
    has_textmap: bool
    has_readable: bool
    has_subtitle: bool


class DistinctTextRow(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    doc_id: int
    locale: core_types.Locale
    text_source: core_types.TextSource
    text: str
    ruby_json: str = ""
    value_first_seen_code: int
    in_latest_rel: bool
    in_latest_beta: bool
    has_rel: bool


class TextRecordRow(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    doc_id: int
    locale: core_types.Locale
    text_source: core_types.TextSource
    text_key: str
    pair_first_seen_code: int
    spans_rel: str
    spans_all: str
    in_latest_rel: bool
    in_latest_beta: bool
    has_rel: bool


class ReadableTitleRow(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    text_key: str
    locale: core_types.Locale
    title_rel: str | None = None
    title_beta: str | None = None
    source_kind: str = ""
    in_rel: bool
    in_beta: bool


class ExcelFileRow(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    file_id: int
    filename: str
    in_rel: bool
    in_beta: bool
    line_count_rel: int = 0
    line_count_beta: int = 0
    hash_count_rel: int = 0
    hash_count_beta: int = 0
    first_seen_code: int = 0
    record_count_rel: int = 0
    record_count_beta: int = 0
    byte_size_rel: int = 0
    byte_size_beta: int = 0


class ExcelRefRow(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    text_key: str
    filename: str
    in_rel: bool
    in_beta: bool
    first_line_rel: int = 0
    match_count_rel: int = 0
    first_line_beta: int = 0
    match_count_beta: int = 0


class ExcelFileContentRow(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    filename: str
    channel: core_types.Channel
    line_count: int
    byte_size: int
    content_zstd: bytes
    line_hashes_zstd: bytes


class ExcelDiffRow(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    channel: core_types.Channel
    locale: core_types.Locale
    filename: str
    change_kind: core_types.ChangeKind
    added_records: int = 0
    removed_records: int = 0
    modified_records: int = 0
    diff_zstd: bytes = b""


class ChangelogEntryRow(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    channel: core_types.Channel
    locale: core_types.Locale
    text_source: core_types.TextSource
    text_key: str
    change_kind: core_types.ChangeKind
    old_doc_id: int | None
    new_doc_id: int
    diff_json: str = ""


class ChangelogCountPair(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    groups: int
    keys: int


class SpeakerVariantCount(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    speaker_id: int
    line_count: int


class StoredConditionBadge(msgspec.Struct, frozen=True, kw_only=True, gc=False, omit_defaults=True):
    kind: core_types.ConditionBadgeKind
    quest_id: int | None = None
    level: int | None = None
    label_chs: str = ""
    label_en: str = ""


_JSON_ENCODER = msgspec.json.Encoder()
_VARIANT_DECODER = msgspec.json.Decoder(tuple[SpeakerVariantCount, ...])
_CONDITION_BADGES_DECODER = msgspec.json.Decoder(tuple[StoredConditionBadge, ...])
_INT_LIST_DECODER = msgspec.json.Decoder(list[int])
_STR_LIST_DECODER = msgspec.json.Decoder(list[str])


def encode_speaker_variants(variants: Sequence[SpeakerVariantCount]) -> str:
    return _JSON_ENCODER.encode(variants).decode("utf-8") if variants else ""


def decode_speaker_variants(raw_json: str) -> tuple[SpeakerVariantCount, ...]:
    return _VARIANT_DECODER.decode(raw_json) if raw_json else ()


def encode_condition_badges(badges: Sequence[StoredConditionBadge]) -> str:
    return _JSON_ENCODER.encode(badges).decode("utf-8") if badges else ""


def decode_condition_badges(raw_json: str) -> tuple[StoredConditionBadge, ...]:
    return _CONDITION_BADGES_DECODER.decode(raw_json) if raw_json else ()


def encode_int_list(values: Sequence[int]) -> str:
    return _JSON_ENCODER.encode(values).decode("utf-8") if values else ""


def decode_int_list(raw_json: str) -> list[int]:
    return _INT_LIST_DECODER.decode(raw_json) if raw_json else []


def encode_str_list(values: Sequence[str]) -> str:
    return _JSON_ENCODER.encode(values).decode("utf-8") if values else ""


def decode_str_list(raw_json: str) -> list[str]:
    return _STR_LIST_DECODER.decode(raw_json) if raw_json else []


class EffectiveLatestChannel(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    textmap: str | None = None
    readable: str | None = None
    subtitle: str | None = None
    dialogue: str | None = None


class EffectiveLatest(msgspec.Struct, frozen=True, kw_only=True):
    rel: EffectiveLatestChannel
    beta: EffectiveLatestChannel | None = None


class DialogueCounts(msgspec.Struct, frozen=True, kw_only=True):
    collections: int
    collections_by_kind: dict[str, int]
    chapters: int
    quests: int
    subquests: int
    quest_subtitles: int
    conversations: int
    lines: int
    speakers: int
    activities: int
    changelog_collections: int
    changelog_speakers: int
    redacted_collections: int = 0
    redacted_lines: int = 0


class BundleCounts(msgspec.Struct, frozen=True, kw_only=True):
    versions: int
    distinct_texts: int
    distinct_texts_by_locale: dict[str, int]
    text_records: int
    text_records_by_locale: dict[str, int]
    readable_titles: int
    excel_files: int
    text_excel_refs: int
    changelog: dict[str, dict[str, dict[str, dict[str, ChangelogCountPair]]]]
    excel_changelogs: dict[str, dict[str, dict[str, int]]] | None = None
    dialogue: dict[core_types.Channel, DialogueCounts] | None = None


class Manifest(msgspec.Struct, frozen=True, kw_only=True, forbid_unknown_fields=True):
    built_at_utc: str
    latest_rel: str | None
    previous_rel: str | None
    latest_beta: str | None
    previous_beta_base: str | None
    effective_latest: EffectiveLatest
    sha256: dict[str, str]


class BundleInspectReport(msgspec.Struct, frozen=True, kw_only=True):
    bundle_dir: str
    manifest: Manifest
    manifest_sha256: str
    versions: list[VersionRow] = msgspec.field(default_factory=list)
    counts: BundleCounts | None = None
    schema_files: list[str] = msgspec.field(default_factory=list)
    total_size_bytes: int
    sqlite_size_bytes: int
    tantivy_chs_size_bytes: int
    tantivy_en_size_bytes: int
    schemas_size_bytes: int = 0
    checksums_ok: bool | None
    checksum_errors: list[str]


class ArchiveInspectReport(msgspec.Struct, frozen=True, kw_only=True):
    archive_path: str
    manifest: Manifest
    manifest_sha256: str
    schema_files: list[str] = msgspec.field(default_factory=list)
    archive_size_bytes: int
    checksums_ok: bool | None
    checksum_errors: list[str]
