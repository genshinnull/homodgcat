from __future__ import annotations

import msgspec

from homodgcat.core import codec
from homodgcat.core import types as ct

MANIFEST_FILENAME, SQLITE_FILENAME = "manifest.json", "data.sqlite"
TANTIVY_DIRNAME, SCHEMAS_DIRNAME = "tantivy", "schemas"
DEFAULT_BUNDLE_URL = "https://storage.homodgcat.wiki/bundle.tar.zst"
REF_KIND_OTHER, REF_KIND_NONE, REF_KIND_EXCEL, REF_KIND_DIALOGUE = 0, 1, 2, 3
REF_KIND_TO_CODE: dict[ct.RefKind, int] = {"none": 1, "excel": 2, "dialogue": 3}
CODE_TO_REF_KIND: dict[int, ct.RefKind] = {v: k for k, v in REF_KIND_TO_CODE.items()}
LOCALE_CHS, LOCALE_EN = 0, 1
LOCALE_TO_CODE: dict[ct.Locale, int] = {"CHS": 0, "EN": 1}
CODE_TO_LOCALE: dict[int, ct.Locale] = {v: k for k, v in LOCALE_TO_CODE.items()}
TEXT_SOURCE_TEXTMAP, TEXT_SOURCE_READABLE, TEXT_SOURCE_SUBTITLE = 0, 1, 2
TEXT_SOURCE_TO_CODE: dict[ct.TextSource, int] = {"TextMap": 0, "Readable": 1, "Subtitle": 2}
CODE_TO_TEXT_SOURCE: dict[int, ct.TextSource] = {v: k for k, v in TEXT_SOURCE_TO_CODE.items()}
VOICE_NS_DIALOG, VOICE_NS_REMINDER = 0, 1
REC_META_IN_LATEST_REL = 1 << 0
REC_META_IN_LATEST_BETA = 1 << 1
REC_META_HAS_REL = 1 << 2
REC_META_REF_KIND_REL_SHIFT = 3
REC_META_REF_KIND_BETA_SHIFT = 5
REC_META_REF_KIND_MASK = 3
REC_META_REF_KINDS_MASK: int = (REC_META_REF_KIND_MASK << REC_META_REF_KIND_REL_SHIFT) | (
    REC_META_REF_KIND_MASK << REC_META_REF_KIND_BETA_SHIFT
)
REC_META_FIRST_SEEN_SEQ_SHIFT = 7
SPAN_SRC_TEXTMAP = 1 << TEXT_SOURCE_TEXTMAP
SPAN_SRC_READABLE = 1 << TEXT_SOURCE_READABLE
SPAN_SRC_SUBTITLE = 1 << TEXT_SOURCE_SUBTITLE


def pack_record_meta(
    *,
    pair_first_seen_seq: int,
    in_latest_rel: bool,
    in_latest_beta: bool,
    has_rel: bool,
    ref_kind_rel: int = REF_KIND_OTHER,
    ref_kind_beta: int = REF_KIND_OTHER,
) -> int:
    if pair_first_seen_seq < 0:
        raise ValueError(f"pair_first_seen_seq must be non-negative, got {pair_first_seen_seq}")
    return (
        (pair_first_seen_seq << REC_META_FIRST_SEEN_SEQ_SHIFT)
        | ((ref_kind_beta & REC_META_REF_KIND_MASK) << REC_META_REF_KIND_BETA_SHIFT)
        | ((ref_kind_rel & REC_META_REF_KIND_MASK) << REC_META_REF_KIND_REL_SHIFT)
        | (REC_META_HAS_REL if has_rel else 0)
        | (REC_META_IN_LATEST_BETA if in_latest_beta else 0)
        | (REC_META_IN_LATEST_REL if in_latest_rel else 0)
    )


def unpack_record_meta(meta: int) -> tuple[int, bool, bool, bool, int, int]:
    return (
        meta >> REC_META_FIRST_SEEN_SEQ_SHIFT,
        bool(meta & REC_META_IN_LATEST_REL),
        bool(meta & REC_META_IN_LATEST_BETA),
        bool(meta & REC_META_HAS_REL),
        (meta >> REC_META_REF_KIND_REL_SHIFT) & REC_META_REF_KIND_MASK,
        (meta >> REC_META_REF_KIND_BETA_SHIFT) & REC_META_REF_KIND_MASK,
    )


def record_meta_first_seen_seq(meta: int) -> int:
    return meta >> REC_META_FIRST_SEEN_SEQ_SHIFT


def record_meta_in_latest_bit(channel: ct.Channel) -> int:
    return REC_META_IN_LATEST_BETA if channel == "BETA" else REC_META_IN_LATEST_REL


def record_meta_ref_kind_shift(channel: ct.Channel) -> int:
    return REC_META_REF_KIND_BETA_SHIFT if channel == "BETA" else REC_META_REF_KIND_REL_SHIFT


def record_meta_ref_kind(meta: int, channel: ct.Channel) -> int:
    return (meta >> record_meta_ref_kind_shift(channel)) & REC_META_REF_KIND_MASK


def record_meta_in_latest(meta: int, channel: ct.Channel) -> bool:
    return bool(meta & record_meta_in_latest_bit(channel))


def record_meta_has_rel(meta: int) -> bool:
    return bool(meta & REC_META_HAS_REL)


def version_mask_byte_len(version_count: int) -> int:
    return (version_count + 7) // 8


def encode_version_mask(mask: int, version_count: int) -> bytes:
    return mask.to_bytes(version_mask_byte_len(version_count), "little")


def decode_version_mask(blob: bytes) -> int:
    return int.from_bytes(blob, "little")


def mask_first_seen_seq(mask: int) -> int:
    return (mask & -mask).bit_length() - 1 if mask > 0 else -1


def mask_last_seen_seq(mask: int) -> int:
    return mask.bit_length() - 1 if mask > 0 else -1


def unbounded_pool_collection_sql(column: str = "collection_id") -> str:
    return " AND ".join(f"{column} NOT GLOB '{k}:*'" for k in sorted(ct.BOUNDED_COLLECTION_KINDS))


class VersionRow(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    seq_idx: int
    code: int
    label: str
    channel: ct.Channel
    has_textmap: bool
    has_readable: bool
    has_subtitle: bool


class SpanInfo(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    span_id: int
    mask: int
    first_seen_seq: int
    last_seen_seq: int
    last_seen_rel_seq: int
    has_rel: bool
    in_latest_rel_mask: int
    in_latest_beta_mask: int

    def in_latest(self, channel: ct.Channel, text_source_code: int) -> bool:
        bits = self.in_latest_beta_mask if channel == "BETA" else self.in_latest_rel_mask
        return bool((bits >> text_source_code) & 1)

    def in_latest_rel(self, text_source_code: int) -> bool:
        return bool((self.in_latest_rel_mask >> text_source_code) & 1)

    def in_latest_beta(self, text_source_code: int) -> bool:
        return bool((self.in_latest_beta_mask >> text_source_code) & 1)

    def last_seen_for(self, channel: ct.Channel) -> int:
        return self.last_seen_seq if channel == "BETA" else self.last_seen_rel_seq

    def has_seq(self, seq_idx: int) -> bool:
        return seq_idx >= 0 and bool((self.mask >> seq_idx) & 1)


class DistinctTextRow(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    doc_id: int
    locale: ct.Locale
    text_source: ct.TextSource
    text: str
    ruby_json: str = ""
    version_mask: int
    value_first_seen_seq: int
    in_latest_rel: bool
    in_latest_beta: bool
    has_rel: bool


class TextRecordRow(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    doc_id: int
    locale: ct.Locale
    text_source: ct.TextSource
    text_key: str
    version_mask: int
    pair_first_seen_seq: int
    in_latest_rel: bool
    in_latest_beta: bool
    has_rel: bool


class ReadableTitleRow(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    text_key: str
    locale: ct.Locale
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
    version_mask: int = 0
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
    channel: ct.Channel
    line_count: int
    byte_size: int
    content_zstd: bytes
    line_hashes_zstd: bytes


class ExcelDiffRow(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    channel: ct.Channel
    locale: ct.Locale
    filename: str
    change_kind: ct.ChangeKind
    added_records: int = 0
    removed_records: int = 0
    modified_records: int = 0
    diff_zstd: bytes = b""


class ChangelogEntryRow(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    channel: ct.Channel
    locale: ct.Locale
    text_source: ct.TextSource
    text_key: str
    change_kind: ct.ChangeKind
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
    kind: ct.ConditionBadgeKind
    quest_id: int | None = None
    level: int | None = None
    label_chs: str = ""
    label_en: str = ""


encode_speaker_variants = encode_condition_badges = encode_str_list = codec.encode_json_nonempty
decode_speaker_variants = codec.make_json_decoder(tuple[SpeakerVariantCount, ...], tuple)
decode_condition_badges = codec.make_json_decoder(tuple[StoredConditionBadge, ...], tuple)
decode_str_list = codec.make_json_decoder(list[str], list)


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
    dialogue: dict[ct.Channel, DialogueCounts] | None = None


class Manifest(msgspec.Struct, frozen=True, kw_only=True, forbid_unknown_fields=True):
    built_at_utc: str
    latest_rel: str | None
    previous_rel: str | None
    latest_beta: str | None
    previous_beta_base: str | None
    effective_latest: EffectiveLatest
    sha256: dict[str, str]


class _InspectReportBase(msgspec.Struct, frozen=True, kw_only=True):
    manifest: Manifest
    manifest_sha256: str
    schema_files: list[str] = msgspec.field(default_factory=list)
    checksums_ok: bool | None
    checksum_errors: list[str]


class BundleInspectReport(_InspectReportBase, frozen=True, kw_only=True):
    bundle_dir: str
    versions: list[VersionRow] = msgspec.field(default_factory=list)
    counts: BundleCounts | None = None
    total_size_bytes: int
    sqlite_size_bytes: int
    tantivy_chs_size_bytes: int
    tantivy_en_size_bytes: int
    schemas_size_bytes: int = 0


class ArchiveInspectReport(_InspectReportBase, frozen=True, kw_only=True):
    archive_path: str
    archive_size_bytes: int
