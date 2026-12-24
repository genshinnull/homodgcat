from __future__ import annotations

from typing import Literal

import msgspec
from litestar import Request
from litestar.datastructures import State
from litestar.exceptions import NotFoundException

from homodgcat.bundle.models import (
    DEFAULT_BUNDLE_URL,
    BundleCounts,
    EffectiveLatest,
    Manifest,
    VersionRow,
)
from homodgcat.core.types import (
    ChangelogFilter,
    Channel,
    CollectionKind,
    DialogueChangeFilter,
    ExcelChangeKind,
    FirstSeenKind,
    Locale,
    QuestFamily,
    RefKind,
    SearchSort,
    TextSource,
)
from homodgcat.query.models import (
    ActivityResponse,
    ActivitySummary,
    BoundedCollectionContent,
    ChangelogRedactedVoiceCollection,
    ChangelogRedactedVoiceCue,
    ChangelogSpeakerBreakdown,
    ChangelogSpeakerCollection,
    ChapterResponse,
    ChapterSummary,
    CollectionDetail,
    CollectionListPage,
    CollectionSearchHit,
    CollectionSpeakerBreakdown,
    CollectionSummary,
    ConditionBadgeView,
    ConversationResponse,
    DialogueBrowseCounts,
    DialogueChangeFilterCounts,
    DialogueChangelogResponse,
    DialogueChangelogSummaryCounts,
    DocKeysResponse,
    ExactExpr,
    ExcelChangelogResponse,
    ExcelDiffCounts,
    ExcelDiffResponse,
    ExcelFileListResponse,
    ExcelFileResponse,
    ExcelRecordsResponse,
    KeyHistoryResponse,
    PoolPageResponse,
    PoolWindowResponse,
    QueryOperator,
    QuestListPage,
    QuestSeriesResponse,
    QuestSeriesSummary,
    QuestTagResponse,
    QuestTagSummary,
    RedactedTalksPageResponse,
    SearchResponse,
    SpeakerSummary,
)

DEFAULT_SITE_TITLE = "HomoDGCat"
DEFAULT_SITE_DESCRIPTION = "Genshin Impact in-game text archive"
GITHUB_REPO_URL = "https://github.com/genshinnull/homodgcat"
BUNDLE_DOWNLOAD_URL = DEFAULT_BUNDLE_URL

type SearchInputMode = Literal["fuzzy", "exact", "key"]
type ChangelogTab = Literal["excel", "text", "dialogue"]
type DialogueTab = Literal[
    "chapters",
    "quests",
    "tags",
    "events",
    "anecdotes",
    "modes",
    "npc",
    "pools",
]
type DialogueModeSub = Literal["homeworld", "gcg", "role_combat"]
type DialogueQuestsView = Literal["quests", "series"]
type DialogueChangelogSubView = Literal["collections", "speakers", "redacted_voice"]
type DialogueCollectionView = Literal["conversations", "redacted"]
type ExcelViewMode = Literal["records", "json"]
type NotFoundReason = Literal[
    "page",
    "channel",
    "excel_file",
    "excel_diff",
    "dialogue_chapter",
    "dialogue_series",
    "dialogue_activity",
    "dialogue_tag",
    "dialogue_collection",
    "dialogue_conversation",
]
type NotFoundSection = Literal["excel", "text", "dialogue", "changelog"]


class PageMeta(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    title: str
    description: str
    og_type: str = "website"
    not_found: bool = False


class BundleInfo(msgspec.Struct, frozen=True, kw_only=True):
    manifest_sha256: str
    short_sha: str
    built_at_utc: str
    latest_rel: str | None
    previous_rel: str | None
    latest_beta: str | None
    previous_beta_base: str | None
    effective_latest: EffectiveLatest
    has_beta: bool
    has_rel_dialogue: bool
    has_beta_dialogue: bool
    dev_mode: bool

    def has_dialogue(self, channel: Channel) -> bool:
        return self.has_beta_dialogue if channel == "BETA" else self.has_rel_dialogue

    @classmethod
    def from_manifest(
        cls,
        manifest: Manifest,
        manifest_sha256: str,
        *,
        has_rel_dialogue: bool = False,
        has_beta_dialogue: bool = False,
        dev_mode: bool = False,
    ) -> BundleInfo:
        return cls(
            manifest_sha256=manifest_sha256,
            short_sha=manifest_sha256[:8],
            built_at_utc=manifest.built_at_utc,
            latest_rel=manifest.latest_rel,
            previous_rel=manifest.previous_rel,
            latest_beta=manifest.latest_beta,
            previous_beta_base=manifest.previous_beta_base,
            effective_latest=manifest.effective_latest,
            has_beta=manifest.latest_beta is not None,
            has_rel_dialogue=has_rel_dialogue,
            has_beta_dialogue=has_beta_dialogue,
            dev_mode=dev_mode,
        )


class VersionOption(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    label: str
    channel: Channel


class ArchiveStats(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    version_count: int
    earliest_version: str | None
    distinct_texts: int
    excel_files: int
    dialogue_collections: int
    dialogue_speakers: int

    @classmethod
    def from_bundle_stats(
        cls,
        versions: list[VersionRow],
        counts: BundleCounts,
        *,
        dialogue_collections: int | None = None,
        dialogue_speakers: int | None = None,
    ) -> ArchiveStats:
        dialogue = counts.dialogue
        fallback_collections = (
            max((entry.collections for entry in dialogue.values()), default=0)
            if dialogue is not None
            else 0
        )
        fallback_speakers = (
            max((entry.speakers for entry in dialogue.values()), default=0)
            if dialogue is not None
            else 0
        )
        return cls(
            version_count=counts.versions,
            earliest_version=versions[0].label if versions else None,
            distinct_texts=counts.distinct_texts,
            excel_files=counts.excel_files,
            dialogue_collections=(
                fallback_collections if dialogue_collections is None else dialogue_collections
            ),
            dialogue_speakers=(
                fallback_speakers if dialogue_speakers is None else dialogue_speakers
            ),
        )


class PatchSummary(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    channel: Channel
    from_version: str | None
    to_version: str | None
    text_from_version: str | None = None
    excel_from_version: str | None = None
    dialogue_from_version: str | None = None
    excel_added_chs: int
    excel_modified_chs: int
    excel_added_en: int
    excel_modified_en: int
    text_added_chs: int
    text_modified_chs: int
    text_added_en: int
    text_modified_en: int
    dialogue_collections: int | None
    dialogue_speakers: int | None
    dialogue_collections_chs: int | None = None
    dialogue_collections_en: int | None = None
    dialogue_speakers_chs: int | None = None
    dialogue_speakers_en: int | None = None

    @classmethod
    def from_bundle_stats(
        cls,
        manifest: Manifest,
        counts: BundleCounts,
        channel: Channel,
        *,
        dialogue_cl_counts: DialogueChangelogSummaryCounts | None = None,
    ) -> PatchSummary:
        to_version = manifest.latest_beta if channel == "BETA" else manifest.latest_rel
        text_from_version = (
            manifest.previous_beta_base if channel == "BETA" else manifest.previous_rel
        )
        beta_rel_base = (
            manifest.latest_rel
            if manifest.latest_rel is not None and manifest.latest_beta is not None
            else None
        )
        excel_from_version = beta_rel_base if channel == "BETA" else manifest.previous_rel
        dialogue_from_version = beta_rel_base if channel == "BETA" else manifest.previous_rel
        from_version = text_from_version

        def _text_totals(locale: Locale) -> tuple[int, int]:
            per_source = counts.changelog.get(channel, {}).get(locale, {})
            added = 0
            modified = 0
            for by_kind in per_source.values():
                if (add_pair := by_kind.get("added")) is not None:
                    added += add_pair.groups
                if (mod_pair := by_kind.get("modified")) is not None:
                    modified += mod_pair.groups
            return added, modified

        def _excel_totals(locale: Locale) -> tuple[int, int]:
            per_kind = (counts.excel_changelogs or {}).get(channel, {}).get(locale, {})
            return (
                per_kind.get("added", 0),
                per_kind.get("modified", 0),
            )

        text_added_chs, text_modified_chs = _text_totals("CHS")
        text_added_en, text_modified_en = _text_totals("EN")
        excel_added_chs, excel_modified_chs = _excel_totals("CHS")
        excel_added_en, excel_modified_en = _excel_totals("EN")
        dialogue = counts.dialogue.get(channel) if counts.dialogue is not None else None
        cl_counts = dialogue_cl_counts if dialogue is not None else None
        raw_colls = dialogue.changelog_collections if dialogue is not None else None
        raw_spks = dialogue.changelog_speakers if dialogue is not None else None
        return cls(
            channel=channel,
            from_version=from_version,
            to_version=to_version,
            text_from_version=text_from_version,
            excel_from_version=excel_from_version,
            dialogue_from_version=dialogue_from_version,
            excel_added_chs=excel_added_chs,
            excel_modified_chs=excel_modified_chs,
            excel_added_en=excel_added_en,
            excel_modified_en=excel_modified_en,
            text_added_chs=text_added_chs,
            text_modified_chs=text_modified_chs,
            text_added_en=text_added_en,
            text_modified_en=text_modified_en,
            dialogue_collections=raw_colls,
            dialogue_speakers=raw_spks,
            dialogue_collections_chs=(
                cl_counts.collections_chs if cl_counts is not None else raw_colls
            ),
            dialogue_collections_en=(
                cl_counts.collections_en if cl_counts is not None else raw_colls
            ),
            dialogue_speakers_chs=(
                cl_counts.added_speakers_chs if cl_counts is not None else raw_spks
            ),
            dialogue_speakers_en=(
                cl_counts.added_speakers_en if cl_counts is not None else raw_spks
            ),
        )


class VoiceConfigView(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    base_url: str
    ext: str
    mime_type: str
    languages: list[str]


class HealthResponse(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    status: Literal["ok"]
    bundle_short_sha: str
    latest_rel: str | None
    latest_beta: str | None
    cache_hits: int
    cache_misses: int
    cache_coalesced: int
    cache_size: int
    voice_enabled: bool = False
    voice_revision: str | None = None


class HomePageProps(msgspec.Struct, frozen=True, kw_only=True):
    bundle: BundleInfo
    channel: Channel
    supported_locales: list[Locale]
    versions: list[VersionOption]
    archive_stats: ArchiveStats
    patch_summary: PatchSummary


class TextSearchQueryState(msgspec.Struct, frozen=True, kw_only=True):
    mode: SearchInputMode
    channel: Channel
    locale: Locale
    secondary_locale: Locale | None
    q: str
    operator: QueryOperator
    exact: ExactExpr | None
    case_sensitive: bool
    key: str
    include_history: bool
    changelog: ChangelogFilter | None
    text_sources: list[TextSource]
    ref_kinds: list[RefKind]
    first_seen_kind: FirstSeenKind
    first_seen_min: str | None
    first_seen_max: str | None
    speaker_name: str | None
    talk_role_id: str | None
    collection_id: str | None
    chapter_id: int | None
    activity_id: int | None
    excel_filename: str | None
    sort: SearchSort | None
    page: int
    limit: int

    @classmethod
    def default(
        cls,
        *,
        channel: Channel = "REL",
        changelog: ChangelogFilter | None = None,
    ) -> TextSearchQueryState:
        return cls(
            mode="fuzzy",
            channel=channel,
            locale="CHS",
            secondary_locale=None,
            q="",
            operator="and",
            exact=None,
            case_sensitive=False,
            key="",
            include_history=False,
            changelog=changelog,
            text_sources=[],
            ref_kinds=[],
            first_seen_kind="value",
            first_seen_min=None,
            first_seen_max=None,
            speaker_name=None,
            talk_role_id=None,
            collection_id=None,
            chapter_id=None,
            activity_id=None,
            excel_filename=None,
            sort=None,
            page=1,
            limit=50,
        )


class TextSearchPageProps(msgspec.Struct, frozen=True, kw_only=True):
    bundle: BundleInfo
    supported_locales: list[Locale]
    versions: list[VersionOption]
    state: TextSearchQueryState
    response: SearchResponse | None
    error: str | None
    active_container_label: str | None
    max_exact_terms: int
    max_query_chars: int
    max_search_offset: int | None
    max_doc_keys_offset: int | None


class DialogueChangelogQueryState(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    channel: Channel
    locale: Locale
    view: DialogueChangelogSubView
    kind: CollectionKind | None
    quest_family: QuestFamily | None
    quest_tag: str | None = None


class ExcelChangelogQueryState(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    channel: Channel
    locale: Locale


class ChangelogPageProps(msgspec.Struct, frozen=True, kw_only=True):
    bundle: BundleInfo
    supported_locales: list[Locale]
    versions: list[VersionOption]
    active_tab: ChangelogTab
    patch_summary: PatchSummary
    state: TextSearchQueryState
    response: SearchResponse | None
    error: str | None
    active_container_label: str | None
    max_exact_terms: int
    max_query_chars: int
    max_search_offset: int | None
    max_doc_keys_offset: int | None
    dialogue_state: DialogueChangelogQueryState | None = None
    dialogue_changelog: DialogueChangelogResponse | None = None
    dialogue_added_speakers: list[ChangelogSpeakerBreakdown] = msgspec.field(default_factory=list)
    dialogue_redacted_voice_cues: list[ChangelogRedactedVoiceCue] = msgspec.field(
        default_factory=list
    )
    dialogue_has_redacted_voice_cues: bool = False
    dialogue_quest_tags: list[QuestTagSummary] = msgspec.field(default_factory=list)
    excel_state: ExcelChangelogQueryState | None = None
    excel_changelog: ExcelChangelogResponse | None = None


class DialogueIndexQueryState(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    channel: Channel
    tab: DialogueTab
    sub: DialogueModeSub | None = None
    quests_view: DialogueQuestsView = "quests"
    locale: Locale
    quest_family: QuestFamily | None
    chapter_style: str | None
    arc: str | None
    q: str
    change: DialogueChangeFilter = "all"
    page: int
    limit: int


class DialogueIndexPageProps(msgspec.Struct, frozen=True, kw_only=True):
    bundle: BundleInfo
    supported_locales: list[Locale]
    versions: list[VersionOption]
    state: DialogueIndexQueryState
    counts: DialogueBrowseCounts
    filter_counts: DialogueChangeFilterCounts | None = None
    quest_tags: list[QuestTagSummary]
    chapters: list[ChapterSummary]
    quests_page: QuestListPage | None
    quest_series: list[QuestSeriesSummary] = msgspec.field(default_factory=list)
    activities: list[ActivitySummary]
    anecdotes: list[CollectionSummary]
    collections: list[CollectionSummary] = msgspec.field(default_factory=list)
    collections_page: CollectionListPage | None = None
    pools: list[CollectionSummary]


class DialogueChapterPageProps(msgspec.Struct, frozen=True, kw_only=True):
    bundle: BundleInfo
    supported_locales: list[Locale]
    versions: list[VersionOption]
    channel: Channel
    locale: Locale
    chapter: ChapterResponse


class DialogueSeriesPageProps(msgspec.Struct, frozen=True, kw_only=True):
    bundle: BundleInfo
    supported_locales: list[Locale]
    versions: list[VersionOption]
    channel: Channel
    locale: Locale
    series: QuestSeriesResponse


class DialogueActivityPageProps(msgspec.Struct, frozen=True, kw_only=True):
    bundle: BundleInfo
    supported_locales: list[Locale]
    versions: list[VersionOption]
    channel: Channel
    locale: Locale
    activity: ActivityResponse


class DialogueTagPageProps(msgspec.Struct, frozen=True, kw_only=True):
    bundle: BundleInfo
    supported_locales: list[Locale]
    versions: list[VersionOption]
    channel: Channel
    locale: Locale
    tag_data: QuestTagResponse
    all_tags: list[QuestTagSummary]


class DialogueCollectionQueryState(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    channel: Channel
    locale: Locale
    secondary_locale: Locale | None
    view: DialogueCollectionView = "conversations"
    changes: bool
    speaker: str | None
    cue: str | None = None
    conv: str | None
    node: int | None
    radius: int
    page: int
    limit: int


class DialogueCollectionPageProps(msgspec.Struct, frozen=True, kw_only=True):
    bundle: BundleInfo
    supported_locales: list[Locale]
    versions: list[VersionOption]
    state: DialogueCollectionQueryState
    detail: CollectionDetail
    bounded_content: BoundedCollectionContent | None
    pool_page: PoolPageResponse | None
    pool_window: PoolWindowResponse | None
    redacted_page: RedactedTalksPageResponse | None = None
    error: str | None
    voice_config: VoiceConfigView | None = None
    voice_audio: dict[str, dict[str, str]] = msgspec.field(default_factory=dict)


class DialogueConversationPageProps(msgspec.Struct, frozen=True, kw_only=True):
    bundle: BundleInfo
    supported_locales: list[Locale]
    versions: list[VersionOption]
    channel: Channel
    locale: Locale
    secondary_locale: Locale | None
    data: ConversationResponse
    voice_config: VoiceConfigView | None = None
    voice_audio: dict[str, dict[str, str]] = msgspec.field(default_factory=dict)


class CollectionSpeakersResponse(msgspec.Struct, frozen=True, kw_only=True):
    collection_id: str
    channel: Channel
    locale: Locale
    items: list[CollectionSpeakerBreakdown]


class ChangelogSpeakerCollectionsResponse(msgspec.Struct, frozen=True, kw_only=True):
    speaker: str
    channel: Channel
    locale: Locale
    items: list[ChangelogSpeakerCollection]


class ChangelogRedactedVoiceCollectionsResponse(msgspec.Struct, frozen=True, kw_only=True):
    voice_dir: str
    voice_token: str
    channel: Channel
    locale: Locale
    items: list[ChangelogRedactedVoiceCollection]


class SpeakerAutocompleteResponse(msgspec.Struct, frozen=True, kw_only=True):
    items: list[SpeakerSummary]


class CollectionAutocompleteResponse(msgspec.Struct, frozen=True, kw_only=True):
    items: list[CollectionSearchHit]


class ExcelFileAutocompleteResponse(msgspec.Struct, frozen=True, kw_only=True):
    items: list[str]


class ExcelIndexQueryState(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    channel: Channel
    locale: Locale
    q: str


class ExcelIndexPageProps(msgspec.Struct, frozen=True, kw_only=True):
    bundle: BundleInfo
    supported_locales: list[Locale]
    versions: list[VersionOption]
    state: ExcelIndexQueryState
    data: ExcelFileListResponse


class ExcelFileMeta(msgspec.Struct, frozen=True, kw_only=True):
    filename: str
    channel: Channel
    locale: Locale
    secondary_locale: Locale | None = None
    first_seen: str | None = None
    total_lines: int
    hash_count: int = 0
    record_count: int = 0
    byte_size: int = 0
    diff: ExcelDiffCounts | None = None

    @classmethod
    def from_file_response(
        cls,
        resp: ExcelFileResponse,
        *,
        secondary_locale: Locale | None = None,
    ) -> ExcelFileMeta:
        return cls(
            filename=resp.filename,
            channel=resp.channel,
            locale=resp.locale,
            secondary_locale=secondary_locale,
            first_seen=resp.first_seen,
            total_lines=resp.total_lines,
            hash_count=resp.hash_count,
            record_count=resp.record_count,
            byte_size=resp.byte_size,
            diff=resp.diff,
        )


class ExcelFileAnnotationsResponse(msgspec.Struct, frozen=True, kw_only=True):
    filename: str
    channel: Channel
    locale: Locale
    lines: list[int]
    keys: list[str]
    texts: dict[str, str]


class ExcelFileQueryState(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    channel: Channel
    locale: Locale
    secondary_locale: Locale | None
    view: ExcelViewMode
    q: str
    cs: bool
    regex: bool
    line: int | None
    record: str | None
    page: int
    limit: int


class ExcelFilePageProps(msgspec.Struct, frozen=True, kw_only=True):
    bundle: BundleInfo
    supported_locales: list[Locale]
    versions: list[VersionOption]
    filename: str
    state: ExcelFileQueryState
    records_data: ExcelRecordsResponse | None
    file_meta: ExcelFileMeta | None
    error: str | None


class ExcelDiffQueryState(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    channel: Channel
    locale: Locale
    secondary_locale: Locale | None
    kind: ExcelChangeKind | None
    field: str | None
    q: str
    page: int
    limit: int


class ExcelDiffPageProps(msgspec.Struct, frozen=True, kw_only=True):
    bundle: BundleInfo
    supported_locales: list[Locale]
    versions: list[VersionOption]
    filename: str
    state: ExcelDiffQueryState
    diff: ExcelDiffResponse | None
    file_meta: ExcelFileMeta
    counterpart_diff: ExcelDiffCounts | None
    error: str | None


class NotFoundChannelMatch(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    channel: Channel
    version: str | None
    url: str
    is_diff: bool


class NotFoundPageProps(msgspec.Struct, frozen=True, kw_only=True):
    bundle: BundleInfo
    supported_locales: list[Locale]
    versions: list[VersionOption]
    channel: Channel
    locale: Locale | None
    reason: NotFoundReason
    requested_path: str
    resource_id: str | None
    requested_channel: str | None
    section: NotFoundSection | None
    other_channel_match: NotFoundChannelMatch | None


class PageNotFoundError(NotFoundException):
    def __init__(
        self,
        detail: str,
        *,
        reason: NotFoundReason = "page",
        resource_id: str | None = None,
        requested_channel: str | None = None,
        channel: Channel | None = None,
        other_channel_match: NotFoundChannelMatch | None = None,
    ) -> None:
        super().__init__(detail=detail)
        self.reason: NotFoundReason = reason
        self.resource_id: str | None = resource_id
        self.requested_channel: str | None = requested_channel
        self.channel: Channel | None = channel
        self.other_channel_match: NotFoundChannelMatch | None = other_channel_match


WEB_EXPORTED_TYPES: tuple[type[msgspec.Struct], ...] = (
    ArchiveStats,
    BundleInfo,
    ChangelogPageProps,
    ChangelogRedactedVoiceCollectionsResponse,
    ChangelogSpeakerCollectionsResponse,
    CollectionAutocompleteResponse,
    CollectionListPage,
    CollectionSpeakersResponse,
    ConditionBadgeView,
    DialogueActivityPageProps,
    DialogueChangelogQueryState,
    DialogueChapterPageProps,
    DialogueCollectionPageProps,
    DialogueCollectionQueryState,
    DialogueConversationPageProps,
    DialogueIndexPageProps,
    DialogueIndexQueryState,
    DialogueSeriesPageProps,
    DialogueTagPageProps,
    DocKeysResponse,
    ExcelChangelogQueryState,
    ExcelDiffPageProps,
    ExcelDiffQueryState,
    ExcelFileAnnotationsResponse,
    ExcelFileAutocompleteResponse,
    ExcelFileMeta,
    ExcelFilePageProps,
    ExcelFileQueryState,
    ExcelIndexPageProps,
    ExcelIndexQueryState,
    HomePageProps,
    KeyHistoryResponse,
    NotFoundChannelMatch,
    NotFoundPageProps,
    PatchSummary,
    SpeakerAutocompleteResponse,
    TextSearchPageProps,
    TextSearchQueryState,
    VersionOption,
    VoiceConfigView,
)


def set_page_meta(
    request: Request[object, object, State],
    *,
    title: str,
    description: str = DEFAULT_SITE_DESCRIPTION,
    og_type: str = "website",
    not_found: bool = False,
) -> None:
    request.state.page_meta = PageMeta(
        title=title,
        description=description,
        og_type=og_type,
        not_found=not_found,
    )
