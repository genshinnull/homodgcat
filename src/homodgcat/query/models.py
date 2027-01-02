from __future__ import annotations

from typing import Literal

import msgspec
from msgspec import Struct, field

from homodgcat.core.diff import (
    DiffBlock,
    DiffDeleteBlock,
    DiffEqualBlock,
    DiffInsertBlock,
    DiffOp,
    DiffReplaceBlock,
    InlineDiffSegment,
)
from homodgcat.core.excel_localize import (
    AddedExcelField,
    AddedExcelFieldSecondary,
    ExcelDiffField,
    ExcelDiffFieldSecondary,
    ExcelDiffRecord,
    ExcelFieldDiffSummary,
    ModifiedExcelField,
    ModifiedExcelFieldSecondary,
    RemovedExcelField,
    RemovedExcelFieldSecondary,
    UnchangedExcelField,
    UnchangedExcelFieldSecondary,
)
from homodgcat.core.ruby import RubyAnnotation, RubyKind
from homodgcat.core.types import (
    ChangeKind,
    ChangelogFilter,
    Channel,
    CollectionKind,
    ConditionBadgeKind,
    ConversationOriginKind,
    ConversationSourceKind,
    DialogueChangeFilter,
    DialogueChangelogStatus,
    DialogueRefSourceKind,
    ExcelChangeKind,
    ExcelSearchScope,
    FirstSeenKind,
    JumpKind,
    Locale,
    QuestFamily,
    RefKind,
    SearchSort,
    TextScope,
    TextSource,
)

QueryOperator = Literal["and", "or"]


class _Strict(Struct, frozen=True, kw_only=True, forbid_unknown_fields=True):
    pass


class _DR(Struct, frozen=True, kw_only=True):
    channel: Channel = "REL"
    locale: Locale


class _BR(_DR, frozen=True, kw_only=True):
    secondary_locale: Locale | None = None


class _CV(_BR, frozen=True, kw_only=True):
    collection_id: str


class _ChapterBase(Struct, frozen=True, kw_only=True):
    chapter_id: int
    quest_family: QuestFamily
    chapter_style: str | None = None
    group_id: int | None = None
    image_title: str = ""
    num: str = ""
    title: str = ""
    quest_count: int = 0


class _QuestBase(Struct, frozen=True, kw_only=True):
    quest_id: int
    collection_id: str
    seq_idx: int = 0
    quest_family: QuestFamily
    title: str = ""
    desc: str = ""


class _ChangelogCollBase(Struct, frozen=True, kw_only=True):
    collection_id: str
    kind: CollectionKind
    is_bounded: bool
    quest_family: QuestFamily | None = None
    title: str = ""
    chapter_id: int | None = None
    chapter_num: str | None = None
    chapter_title: str | None = None
    is_new_collection: bool = False


class _ExcelFileBase(Struct, frozen=True, kw_only=True):
    filename: str
    channel: Channel
    locale: Locale
    secondary_locale: Locale | None = None


class _ExcelViewBase(_ExcelFileBase, frozen=True, kw_only=True):
    first_seen: str | None = None
    first_seen_seq: int | None = None
    version_spans: str = ""
    span_ranges: list[VersionSpanRange] = field(default_factory=list)
    total_lines: int


class VersionSpanRange(Struct, frozen=True, kw_only=True, gc=False):
    start_seq: int
    end_seq: int


class ExactTerm(_Strict, frozen=True, kw_only=True, gc=False, tag="term", tag_field="op"):
    text: str


class ExactAnd(_Strict, frozen=True, kw_only=True, tag="and", tag_field="op"):
    clauses: list[ExactExpr]
    exclude: list[ExactExpr] = field(default_factory=list)


class ExactOr(_Strict, frozen=True, kw_only=True, tag="or", tag_field="op"):
    clauses: list[ExactExpr]


ExactExpr = ExactTerm | ExactAnd | ExactOr


class FuzzyQuery(_Strict, frozen=True, kw_only=True, gc=False, tag="fuzzy", tag_field="mode"):
    text: str
    operator: QueryOperator = "and"


class ExactQuery(_Strict, frozen=True, kw_only=True, tag="exact", tag_field="mode"):
    expr: ExactExpr
    case_sensitive: bool = False


TextQuery = FuzzyQuery | ExactQuery


class HighlightSpan(Struct, frozen=True, kw_only=True, gc=False):
    start: int
    end: int


class RubyHighlight(Struct, frozen=True, kw_only=True):
    ruby_index: int
    spans: list[HighlightSpan]


class SecondaryText(Struct, frozen=True, kw_only=True):
    doc_id: int
    text: str
    rubies: list[RubyAnnotation]
    version_spans: str
    span_ranges: list[VersionSpanRange]
    pair_first_seen: str
    readable_title: str | None = None
    change: HitChange | None = None


class ExcelRef(Struct, frozen=True, kw_only=True, gc=False):
    filename: str
    first_line: int
    match_count: int = 1


class DialogueLineRef(Struct, frozen=True, kw_only=True):
    collection_id: str
    collection_kind: CollectionKind
    source_id: int | None = None
    jump_kind: JumpKind
    source_kind: DialogueRefSourceKind = "talk"
    conversation_key: str | None = None
    dialog_node_id: int | None = None
    cutscene_id: int | None = None
    subquest_id: int | None = None
    talk_id: int | None = None
    talk_type: str | None = None
    quest_family: QuestFamily | None = None
    collection_title: str = ""
    chapter_id: int | None = None
    chapter_num: str | None = None
    chapter_title: str | None = None
    activity_id: int | None = None
    activity_title: str | None = None
    speaker_name: str | None = None
    override_speaker_name: str | None = None
    title_speaker_name: str | None = None
    talk_role_type: str | None = None
    talk_role_id: str | None = None


class HydratedKey(Struct, frozen=True, kw_only=True):
    text_key: str
    pair_first_seen: str
    version_spans: str
    span_ranges: list[VersionSpanRange]
    in_latest_rel: bool
    in_latest_beta: bool
    readable_title: str | None = None
    excel_refs: list[ExcelRef] = field(default_factory=list)
    secondary: SecondaryText | None = None
    dialogue_refs: list[DialogueLineRef] = field(default_factory=list)


class AddedChange(Struct, frozen=True, kw_only=True, gc=False, tag="added", tag_field="kind"):
    pass


class ModifiedChange(Struct, frozen=True, kw_only=True, tag="modified", tag_field="kind"):
    old_doc_id: int
    old_rubies: list[RubyAnnotation] = field(default_factory=list)
    diff: list[DiffBlock] = field(default_factory=list)
    old_text_highlights: list[HighlightSpan] = field(default_factory=list)
    old_ruby_highlights: list[RubyHighlight] = field(default_factory=list)


HitChange = AddedChange | ModifiedChange


class SearchHit(Struct, frozen=True, kw_only=True):
    doc_id: int
    locale: Locale
    text_source: TextSource
    text: str
    rubies: list[RubyAnnotation]
    score: float
    value_first_seen: str
    value_last_seen: str
    value_span_ranges: list[VersionSpanRange]
    in_latest_rel: bool
    in_latest_beta: bool
    total_key_count: int
    keys: list[HydratedKey]
    text_highlights: list[HighlightSpan] = field(default_factory=list)
    ruby_highlights: list[RubyHighlight] = field(default_factory=list)
    change: HitChange | None = None


class TextFilterBase(_Strict, frozen=True, kw_only=True):
    channel: Channel = "REL"
    scope: TextScope = "latest"
    as_of_version: str | None = None
    changelog: ChangelogFilter | None = None
    text_sources: list[TextSource] = field(default_factory=list)
    first_seen_kind: FirstSeenKind = "value"
    first_seen_min: str | None = None
    first_seen_max: str | None = None
    last_seen_min: str | None = None
    last_seen_max: str | None = None
    ref_kinds: list[RefKind] = field(default_factory=list)
    excel_filename: str | None = None
    speaker_name: str | None = None
    talk_role_id: str | None = None
    collection_id: str | None = None
    chapter_id: int | None = None
    activity_id: int | None = None
    secondary_locale: Locale | None = None


class QueryLimits(_Strict, frozen=True, kw_only=True):
    max_search_limit: int | None = 100
    max_search_offset: int | None = 50_000
    max_search_key_limit: int | None = 5
    max_doc_keys_limit: int | None = 100
    max_doc_keys_offset: int | None = 500
    max_collection_limit: int | None = 50
    max_pool_radius: int | None = 25
    max_excel_limit: int | None = 500
    excel_full_threshold: int = 5_000
    max_autocomplete_limit: int | None = 20

    def __post_init__(self) -> None:
        for name in self.__struct_fields__:
            if (value := getattr(self, name)) is not None and value < 0:
                raise ValueError(f"{name} must be non-negative")

    @classmethod
    def unbounded(cls, *, excel_full_threshold: int = 5_000) -> QueryLimits:
        k = "excel_full_threshold"
        return msgspec.convert(
            {f: excel_full_threshold if f == k else None for f in cls.__struct_fields__}, cls
        )


class SearchRequest(TextFilterBase, frozen=True, kw_only=True):
    query: TextQuery | None = None
    locale: Locale
    sort: SearchSort | None = None
    limit: int | None = 20
    offset: int = 0
    key_limit: int | None = 5


class SearchResponse(Struct, frozen=True, kw_only=True):
    query: TextQuery | None
    locale: Locale
    secondary_locale: Locale | None = None
    channel: Channel
    scope: TextScope
    as_of_version: str | None = None
    changelog: ChangelogFilter | None
    sort: SearchSort
    limit: int | None
    offset: int
    key_limit: int | None
    total: int
    hits: list[SearchHit]


class DocKeysRequest(TextFilterBase, frozen=True, kw_only=True):
    doc_id: int
    locale: Locale | None = None
    change_kind: ChangeKind | None = None
    old_doc_id: int | None = None
    limit: int | None = 50
    offset: int = 0


class DocKeysResponse(Struct, frozen=True, kw_only=True):
    doc_id: int
    secondary_locale: Locale | None = None
    limit: int | None
    offset: int
    total: int
    keys: list[HydratedKey]


class KeyHistoryEntry(Struct, frozen=True, kw_only=True):
    doc_id: int
    text: str
    rubies: list[RubyAnnotation]
    pair_first_seen: str
    value_first_seen: str | None = None
    version_spans: str
    span_ranges: list[VersionSpanRange]
    value_span_ranges: list[VersionSpanRange] = field(default_factory=list)
    in_latest_rel: bool
    in_latest_beta: bool
    diff_from_prev: list[DiffBlock] = field(default_factory=list)


class KeyHistoryResponse(Struct, frozen=True, kw_only=True):
    locale: Locale
    secondary_locale: Locale | None = None
    text_source: TextSource
    text_key: str
    channel: Channel
    entries: list[KeyHistoryEntry]
    secondary_entries: list[KeyHistoryEntry] = field(default_factory=list)


class ResolvedSpeakerVariant(Struct, frozen=True, kw_only=True, gc=False):
    name: str
    line_count: int


class SpeakerLineCount(ResolvedSpeakerVariant, frozen=True, kw_only=True, gc=False):
    is_metadata_fallback: bool = False


class SpeakerSummary(Struct, frozen=True, kw_only=True):
    name: str
    talk_role_types: list[str] = field(default_factory=list)
    talk_role_ids: list[int] = field(default_factory=list)
    line_count: int = 0
    override_line_count: int = 0
    title_line_count: int = 0


class CollectionSpeakerBreakdown(ResolvedSpeakerVariant, frozen=True, kw_only=True):
    voiced_line_count: int = 0
    is_metadata_fallback: bool = False
    override_variants: list[ResolvedSpeakerVariant] = field(default_factory=list)
    title_variants: list[ResolvedSpeakerVariant] = field(default_factory=list)


class ChangelogSpeakerBreakdown(Struct, frozen=True, kw_only=True):
    name: str
    new_line_count: int
    new_voiced_line_count: int = 0
    is_metadata_fallback: bool = False
    override_variants: list[ResolvedSpeakerVariant] = field(default_factory=list)
    title_variants: list[ResolvedSpeakerVariant] = field(default_factory=list)


class DialogueVoiceRefView(Struct, frozen=True, kw_only=True, gc=False):
    source_file: str
    gender: int = 0


class RedactedVoiceCueView(Struct, frozen=True, kw_only=True, gc=False):
    voice_dir: str
    voice_token: str
    voiced_line_count: int
    sample_file: str


class RedactedLineView(Struct, frozen=True, kw_only=True):
    seq_idx: int
    source_ns: int
    dialog_node_id: int
    text_key: str
    next_dialog_ids: list[int] = field(default_factory=list)
    branch_depth: int = 0
    back_edge_ids: list[int] = field(default_factory=list)
    speaker_name: str | None = None
    secondary_speaker_name: str | None = None
    voices: list[DialogueVoiceRefView] = field(default_factory=list)


class RedactedTalkView(Struct, frozen=True, kw_only=True):
    redacted_talk_id: int
    collection_id: str
    seq_idx: int = 0
    subquest_id: int | None = None
    source_kind: ConversationSourceKind
    talk_id: int | None = None
    line_count: int = 0
    voiced_line_count: int = 0
    has_unredacted_speakers: bool = False
    metadata_speakers: list[str] = field(default_factory=list)
    lines: list[RedactedLineView] = field(default_factory=list)


class DialogueChangeFilterCounts(Struct, frozen=True, kw_only=True, gc=False):
    all: int = 0
    changed: int = 0
    new: int = 0


class DialogueLineSecondary(Struct, frozen=True, kw_only=True):
    doc_id: int | None = None
    text: str = ""
    rubies: list[RubyAnnotation] = field(default_factory=list)
    speaker_name: str | None = None
    override_speaker_name: str | None = None
    title_speaker_name: str | None = None
    change: HitChange | None = None


class DialogueLineView(Struct, frozen=True, kw_only=True):
    conversation_key: str
    collection_id: str
    seq_idx: int
    dialog_node_id: int
    text_key: str
    doc_id: int | None = None
    text: str = ""
    rubies: list[RubyAnnotation] = field(default_factory=list)
    speaker_name: str | None = None
    override_speaker_name: str | None = None
    title_speaker_name: str | None = None
    talk_role_type: str | None = None
    talk_role_id: str | None = None
    is_choice: bool = False
    next_dialog_ids: list[int] = field(default_factory=list)
    branch_depth: int = 0
    back_edge_ids: list[int] = field(default_factory=list)
    voices: list[DialogueVoiceRefView] = field(default_factory=list)
    secondary: DialogueLineSecondary | None = None
    change: HitChange | None = None


class ConditionBadgeView(Struct, frozen=True, kw_only=True, gc=False):
    kind: ConditionBadgeKind
    quest_id: int | None = None
    quest_title: str | None = None
    level: int | None = None
    label: str | None = None


class ConversationView(Struct, frozen=True, kw_only=True):
    conversation_key: str
    collection_id: str
    subquest_id: int | None = None
    source_kind: ConversationSourceKind
    talk_id: int | None = None
    talk_type: str | None = None
    seq_idx: int = 0
    line_count: int = 0
    lines: list[DialogueLineView] = field(default_factory=list)
    origin_kind: ConversationOriginKind | None = None
    origin_label: str | None = None
    has_dialog_chains: bool = False
    conditions: list[ConditionBadgeView] = field(default_factory=list)


class SubtitleSecondary(Struct, frozen=True, kw_only=True):
    doc_id: int | None = None
    text: str = ""
    change: HitChange | None = None


class SubtitleView(Struct, frozen=True, kw_only=True):
    cutscene_id: int
    subquest_id: int | None = None
    text_key: str
    doc_id: int | None = None
    text: str = ""
    after_conv_seq_idx: int | None = None
    secondary: SubtitleSecondary | None = None
    change: HitChange | None = None


class ConversationContextSecondary(Struct, frozen=True, kw_only=True, gc=False):
    collection_title: str = ""
    subquest_desc: str | None = None
    subquest_step_desc: str | None = None
    chapter_num: str | None = None
    chapter_title: str | None = None
    activity_title: str | None = None


class ConversationResponse(_BR, frozen=True, kw_only=True):
    conversation: ConversationView
    collection_kind: CollectionKind
    source_id: int | None = None
    collection_title: str = ""
    quest_family: QuestFamily | None = None
    subquest_desc: str | None = None
    subquest_step_desc: str | None = None
    chapter_id: int | None = None
    chapter_num: str | None = None
    chapter_title: str | None = None
    activity_id: int | None = None
    activity_title: str | None = None
    secondary: ConversationContextSecondary | None = None


class SubquestSecondary(Struct, frozen=True, kw_only=True, gc=False):
    desc: str = ""
    step_desc: str = ""


class SubquestView(Struct, frozen=True, kw_only=True):
    subquest_id: int
    quest_id: int
    sub_order: int
    desc: str = ""
    step_desc: str = ""
    conversations: list[ConversationView] = field(default_factory=list)
    subtitles: list[SubtitleView] = field(default_factory=list)
    redacted_talks: list[RedactedTalkView] = field(default_factory=list)
    secondary: SubquestSecondary | None = None


class SeriesRef(Struct, frozen=True, kw_only=True):
    series_id: int
    title: str = ""
    quest_count: int = 0
    seq_idx: int = 0
    prev_quest_id: int | None = None
    next_quest_id: int | None = None


class ChapterSiblingRef(Struct, frozen=True, kw_only=True):
    chapter_id: int
    quest_family: QuestFamily
    num: str = ""
    title: str = ""
    primary_quest_title: str = ""
    quest_count: int = 0
    line_count: int = 0
    redacted_line_count: int = 0
    redacted_voiced_line_count: int = 0
    changelog_status: DialogueChangelogStatus | None = None


class ChapterRef(_ChapterBase, frozen=True, kw_only=True):
    seq_idx: int = 0
    prev_quest_id: int | None = None
    next_quest_id: int | None = None


class ChapterSummary(_ChapterBase, frozen=True, kw_only=True):
    conversation_count: int = 0
    line_count: int = 0
    redacted_line_count: int = 0
    redacted_voiced_line_count: int = 0
    quest_titles: list[str] = field(default_factory=list)
    series_ids: list[int] = field(default_factory=list)
    changelog_status: DialogueChangelogStatus | None = None


class ChapterQuestSummary(_QuestBase, frozen=True, kw_only=True):
    quest_tag: str | None = None
    series: int | None = None
    series_quest_count: int = 0
    activity_id: int | None = None
    activity_title: str | None = None
    line_count: int = 0
    conversation_count: int = 0
    subtitle_count: int = 0
    redacted_line_count: int = 0
    redacted_voiced_line_count: int = 0
    redacted_voice_cues: list[RedactedVoiceCueView] = field(default_factory=list)
    changelog_status: DialogueChangelogStatus | None = None


class ActivitySummary(Struct, frozen=True, kw_only=True):
    activity_id: int
    title: str = ""
    link_count: int = 0
    changelog_status: DialogueChangelogStatus | None = None


class ChapterResponse(_DR, frozen=True, kw_only=True):
    chapter: ChapterSummary
    quests: list[ChapterQuestSummary] = field(default_factory=list)
    speakers: list[CollectionSpeakerBreakdown] = field(default_factory=list)
    activities: list[ActivitySummary] = field(default_factory=list)
    redacted_voiced_line_count: int = 0
    redacted_voice_cues: list[RedactedVoiceCueView] = field(default_factory=list)
    sibling_chapters: list[ChapterSiblingRef] = field(default_factory=list)
    sibling_relation: Literal["group", "series"] | None = None
    sibling_group_id: int | None = None
    series_ids: list[int] = field(default_factory=list)


class QuestSeriesSummary(Struct, frozen=True, kw_only=True):
    series_id: int
    title: str = ""
    quest_families: list[QuestFamily] = field(default_factory=list)
    quest_count: int = 0
    chapter_count: int = 0
    line_count: int = 0
    conversation_count: int = 0
    redacted_line_count: int = 0
    redacted_voiced_line_count: int = 0
    quest_titles: list[str] = field(default_factory=list)
    changelog_status: DialogueChangelogStatus | None = None


class QuestSeriesQuest(_QuestBase, frozen=True, kw_only=True):
    chapter_id: int | None = None
    chapter_num: str | None = None
    chapter_title: str | None = None
    quest_tag: str | None = None
    activity_id: int | None = None
    activity_title: str | None = None
    line_count: int = 0
    conversation_count: int = 0
    subtitle_count: int = 0
    redacted_line_count: int = 0
    redacted_voiced_line_count: int = 0
    redacted_voice_cues: list[RedactedVoiceCueView] = field(default_factory=list)
    changelog_status: DialogueChangelogStatus | None = None


class QuestSeriesResponse(_DR, frozen=True, kw_only=True):
    series: QuestSeriesSummary
    quests: list[QuestSeriesQuest] = field(default_factory=list)
    speakers: list[CollectionSpeakerBreakdown] = field(default_factory=list)
    redacted_voice_cues: list[RedactedVoiceCueView] = field(default_factory=list)
    activities: list[ActivitySummary] = field(default_factory=list)


class CollectionSummary(Struct, frozen=True, kw_only=True):
    collection_id: str
    kind: CollectionKind
    quest_family: QuestFamily | None = None
    sort_order: int = 0
    source_id: int | None = None
    title: str = ""
    desc: str = ""
    chapter_id: int | None = None
    chapter_num: str | None = None
    chapter_title: str | None = None
    quest_tag: str | None = None
    series: int | None = None
    series_quest_count: int = 0
    line_count: int = 0
    conversation_count: int = 0
    subtitle_count: int = 0
    redacted_line_count: int = 0
    changelog_status: DialogueChangelogStatus | None = None


class CollectionDetail(_DR, frozen=True, kw_only=True):
    collection: CollectionSummary
    is_bounded: bool
    series: int | None = None
    series_ref: SeriesRef | None = None
    chapter: ChapterRef | None = None
    activities: list[ActivitySummary] = field(default_factory=list)
    subtitle_count: int = 0
    speaker_count: int = 0
    voiced_line_count: int = 0
    redacted_talk_count: int = 0
    redacted_voiced_line_count: int = 0
    changelog_new_line_count: int = 0
    changelog_modified_line_count: int = 0
    secondary_changelog_new_line_count: int = 0
    secondary_changelog_modified_line_count: int = 0
    counterpart_locale: Locale | None = None
    counterpart_changelog_new_line_count: int = 0
    counterpart_changelog_modified_line_count: int = 0
    other_channel_has_changelog: bool = False
    changelog_redacted_line_count: int = 0
    is_new_in_changelog: bool = False
    secondary_title: str | None = None
    secondary_desc: str | None = None
    secondary_chapter_num: str | None = None
    secondary_chapter_title: str | None = None
    speakers: list[CollectionSpeakerBreakdown] = field(default_factory=list)
    redacted_voice_cues: list[RedactedVoiceCueView] = field(default_factory=list)


class DialogueBrowseCounts(Struct, frozen=True, kw_only=True, gc=False):
    chapters: int
    quests: int
    non_empty_quests: int
    quest_series: int = 0
    quest_tags: int = 0
    activities: int
    anecdotes: int
    pools: int
    homeworld: int = 0
    gcg: int = 0
    role_combat: int = 0
    npc: int = 0


class CollectionListPage(Struct, frozen=True, kw_only=True):
    kind: CollectionKind
    items: list[CollectionSummary] = field(default_factory=list)
    total: int
    page: int
    limit: int
    change_counts: DialogueChangeFilterCounts | None = None


class QuestListPage(_DR, frozen=True, kw_only=True):
    total: int
    limit: int | None
    offset: int
    quests: list[CollectionSummary] = field(default_factory=list)
    filter_counts: DialogueChangeFilterCounts | None = None


class QuestCollectionContent(_CV, frozen=True, kw_only=True, tag="quest", tag_field="content_kind"):
    quest_id: int
    subquests: list[SubquestView] = field(default_factory=list)
    unattached_conversations: list[ConversationView] = field(default_factory=list)
    unattached_subtitles: list[SubtitleView] = field(default_factory=list)
    unattached_redacted_talks: list[RedactedTalkView] = field(default_factory=list)
    redacted_voice_cues: list[RedactedVoiceCueView] = field(default_factory=list)


class FlatCollectionContent(_CV, frozen=True, kw_only=True, tag="flat", tag_field="content_kind"):
    kind: CollectionKind
    conversations: list[ConversationView] = field(default_factory=list)
    redacted_talks: list[RedactedTalkView] = field(default_factory=list)
    redacted_voice_cues: list[RedactedVoiceCueView] = field(default_factory=list)


BoundedCollectionContent = QuestCollectionContent | FlatCollectionContent


class PoolPageResponse(_CV, frozen=True, kw_only=True):
    total_conversations: int
    limit: int | None = None
    offset: int = 0
    changes_only: bool = False
    speaker_name: str | None = None
    conversations: list[ConversationView] = field(default_factory=list)
    redacted_talks: list[RedactedTalkView] = field(default_factory=list)
    redacted_voice_cues: list[RedactedVoiceCueView] = field(default_factory=list)


class PoolWindowResponse(Struct, frozen=True, kw_only=True):
    channel: Channel = "REL"
    collection_id: str
    locale: Locale
    secondary_locale: Locale | None = None
    target_dialog_node_id: int
    target_conversation_key: str
    radius: int
    start_seq_idx: int
    end_seq_idx: int
    total_conversations: int
    conversations: list[ConversationView] = field(default_factory=list)


class RedactedTalksPageResponse(_CV, frozen=True, kw_only=True):
    total_talks: int
    limit: int | None = None
    offset: int = 0
    talks: list[RedactedTalkView] = field(default_factory=list)


class ActivityResponse(Struct, frozen=True, kw_only=True):
    channel: Channel = "REL"
    activity_id: int
    locale: Locale
    title: str = ""
    chapters: list[ChapterSummary] = field(default_factory=list)
    quests: list[CollectionSummary] = field(default_factory=list)
    direct_talks: CollectionSummary | None = None
    changelog_status: DialogueChangelogStatus | None = None


class QuestTagSummary(Struct, frozen=True, kw_only=True):
    tag: str
    quest_count: int
    line_count: int = 0
    quest_families: list[QuestFamily] = field(default_factory=list)
    changed_quest_count: int = 0
    new_quest_count: int = 0
    changelog_status: DialogueChangelogStatus | None = None


class QuestTagQuest(Struct, frozen=True, kw_only=True):
    quest_id: int
    collection_id: str
    quest_family: QuestFamily
    title: str = ""
    chapter_id: int | None = None
    chapter_num: str | None = None
    chapter_title: str | None = None
    line_count: int = 0
    conversation_count: int = 0
    subtitle_count: int = 0
    redacted_line_count: int = 0
    changelog_status: DialogueChangelogStatus | None = None


class QuestTagResponse(Struct, frozen=True, kw_only=True):
    channel: Channel = "REL"
    tag: str
    locale: Locale
    quests: list[QuestTagQuest] = field(default_factory=list)
    changelog_status: DialogueChangelogStatus | None = None


class CollectionSearchHit(Struct, frozen=True, kw_only=True):
    match_kind: Literal["collection", "chapter", "activity", "series"]
    collection_id: str | None = None
    collection_kind: CollectionKind | None = None
    source_id: int | None = None
    chapter_id: int | None = None
    activity_id: int | None = None
    series_id: int | None = None
    quest_family: QuestFamily | None = None
    num: str = ""
    title: str = ""
    parent_title: str = ""
    direct_collection_id: str | None = None
    sort_order: int = 0


class DialogueChangelogEntry(Struct, frozen=True, kw_only=True):
    collection: CollectionSummary
    is_bounded: bool
    is_new_collection: bool
    activity_id: int | None = None
    activity_title: str | None = None
    new_line_count: int
    modified_line_count: int
    redacted_line_count: int = 0
    redacted_voiced_line_count: int = 0
    redacted_voice_cues: list[RedactedVoiceCueView] = field(default_factory=list)
    added_speakers: list[SpeakerLineCount] = field(default_factory=list)
    modified_speakers: list[SpeakerLineCount] = field(default_factory=list)


class ChangelogRedactedVoiceCue(Struct, frozen=True, kw_only=True):
    voice_dir: str
    voice_token: str
    voiced_line_count: int
    collection_count: int
    sample_file: str = ""


class ChangelogRedactedVoiceCollection(_ChangelogCollBase, frozen=True, kw_only=True):
    voiced_line_count: int = 0
    redacted_line_count: int = 0


class ChangelogSpeakerCollection(_ChangelogCollBase, frozen=True, kw_only=True):
    new_line_count: int = 0
    new_voiced_line_count: int = 0
    modified_line_count: int = 0
    redacted_line_count: int = 0


class DialogueChangelogSummaryCounts(Struct, frozen=True, kw_only=True, gc=False):
    collections_chs: int
    collections_en: int
    added_speakers_chs: int
    added_speakers_en: int


class DialogueChangelogResponse(_DR, frozen=True, kw_only=True):
    from_version: str | None
    to_version: str | None
    kind: CollectionKind | None = None
    quest_family: QuestFamily | None = None
    quest_tag: str | None = None
    change_kind: ChangeKind | None = None
    entries: list[DialogueChangelogEntry] = field(default_factory=list)


class ExcelDiffCounts(Struct, frozen=True, kw_only=True, gc=False):
    change_kind: ChangeKind
    added_records: int
    removed_records: int
    modified_records: int


class ExcelChangelogEntry(Struct, frozen=True, kw_only=True, gc=False):
    filename: str
    change_kind: ChangeKind
    added_records: int
    removed_records: int
    modified_records: int


class ExcelFileSummary(Struct, frozen=True, kw_only=True):
    filename: str
    in_rel: bool
    in_beta: bool
    first_seen: str | None = None
    first_seen_seq: int | None = None
    version_spans: str = ""
    span_ranges: list[VersionSpanRange] = field(default_factory=list)
    line_count: int
    hash_count: int
    record_count: int = 0
    byte_size: int = 0
    diff: ExcelDiffCounts | None = None


class ExcelFileListResponse(Struct, frozen=True, kw_only=True):
    channel: Channel
    locale: Locale
    files: list[ExcelFileSummary]


class ExcelLineAnnotation(Struct, frozen=True, kw_only=True, gc=False):
    line: int
    text_key: str
    doc_id: int | None = None
    text: str | None = None
    secondary_doc_id: int | None = None
    secondary_text: str | None = None


class ExcelFileResponse(_ExcelViewBase, frozen=True, kw_only=True):
    start_line: int
    end_line: int
    is_windowed: bool
    highlight_line: int | None = None
    hash_count: int = 0
    record_count: int = 0
    byte_size: int = 0
    id_field: str | None = None
    content: str = ""
    annotations: list[ExcelLineAnnotation] = field(default_factory=list)
    diff: ExcelDiffCounts | None = None


class ExcelRecordTextField(Struct, frozen=True, kw_only=True, gc=False):
    field: str
    line: int
    text_key: str
    doc_id: int | None = None
    text: str | None = None
    secondary_doc_id: int | None = None
    secondary_text: str | None = None
    change_kind: ChangeKind | None = None


class ExcelRecordMatchedLine(Struct, frozen=True, kw_only=True, gc=False):
    line: int
    content: str


class ExcelRecordView(Struct, frozen=True, kw_only=True):
    record_index: int
    record_id: str | None = None
    start_line: int
    end_line: int
    other_field_count: int = 0
    change_kind: ChangeKind | None = None
    text_fields: list[ExcelRecordTextField] = field(default_factory=list)
    matched_raw_lines: list[ExcelRecordMatchedLine] = field(default_factory=list)
    raw_json: str = ""


class ExcelRecordsResponse(_ExcelViewBase, frozen=True, kw_only=True):
    total_records: int
    hash_count: int = 0
    byte_size: int = 0
    id_field: str | None = None
    query: str | None = None
    scope: ExcelSearchScope = "text"
    matched_total: int
    matched_capped: bool = False
    page: int = 1
    limit: int = 25
    highlight_record_index: int | None = None
    highlight_line: int | None = None
    diff: ExcelDiffCounts | None = None
    records: list[ExcelRecordView] = field(default_factory=list)


class ExcelDiffResponse(_ExcelFileBase, frozen=True, kw_only=True):
    from_version: str | None
    to_version: str | None
    first_seen: str | None = None
    first_seen_seq: int | None = None
    version_spans: str = ""
    span_ranges: list[VersionSpanRange] = field(default_factory=list)
    counts: ExcelDiffCounts
    id_field: str | None
    total_records: int = 0
    limit: int | None = None
    offset: int = 0
    field_summaries: list[ExcelFieldDiffSummary] = field(default_factory=list)
    records: list[ExcelDiffRecord] = field(default_factory=list)


class ExcelChangelogSummary(Struct, frozen=True, kw_only=True, gc=False):
    added_files: int = 0
    modified_files: int = 0
    added_records: int = 0
    modified_records: int = 0
    removed_records: int = 0


class ExcelChangelogResponse(Struct, frozen=True, kw_only=True):
    channel: Channel
    locale: Locale
    from_version: str | None
    to_version: str | None
    summary: ExcelChangelogSummary
    entries: list[ExcelChangelogEntry] = field(default_factory=list)


__all__ = [
    "ActivityResponse",
    "ActivitySummary",
    "AddedChange",
    "AddedExcelField",
    "AddedExcelFieldSecondary",
    "BoundedCollectionContent",
    "ChangeKind",
    "ChangelogFilter",
    "ChangelogRedactedVoiceCollection",
    "ChangelogRedactedVoiceCue",
    "ChangelogSpeakerBreakdown",
    "ChangelogSpeakerCollection",
    "Channel",
    "ChapterQuestSummary",
    "ChapterRef",
    "ChapterResponse",
    "ChapterSiblingRef",
    "ChapterSummary",
    "CollectionDetail",
    "CollectionKind",
    "CollectionListPage",
    "CollectionSearchHit",
    "CollectionSpeakerBreakdown",
    "CollectionSummary",
    "ConditionBadgeKind",
    "ConditionBadgeView",
    "ConversationContextSecondary",
    "ConversationOriginKind",
    "ConversationResponse",
    "ConversationSourceKind",
    "ConversationView",
    "DialogueBrowseCounts",
    "DialogueChangeFilter",
    "DialogueChangeFilterCounts",
    "DialogueChangelogEntry",
    "DialogueChangelogResponse",
    "DialogueChangelogStatus",
    "DialogueChangelogSummaryCounts",
    "DialogueLineRef",
    "DialogueLineSecondary",
    "DialogueLineView",
    "DialogueRefSourceKind",
    "DialogueVoiceRefView",
    "DiffBlock",
    "DiffDeleteBlock",
    "DiffEqualBlock",
    "DiffInsertBlock",
    "DiffOp",
    "DiffReplaceBlock",
    "DocKeysRequest",
    "DocKeysResponse",
    "ExactAnd",
    "ExactExpr",
    "ExactOr",
    "ExactQuery",
    "ExactTerm",
    "ExcelChangeKind",
    "ExcelChangelogEntry",
    "ExcelChangelogResponse",
    "ExcelChangelogSummary",
    "ExcelDiffCounts",
    "ExcelDiffField",
    "ExcelDiffFieldSecondary",
    "ExcelDiffRecord",
    "ExcelDiffResponse",
    "ExcelFieldDiffSummary",
    "ExcelFileListResponse",
    "ExcelFileResponse",
    "ExcelFileSummary",
    "ExcelLineAnnotation",
    "ExcelRecordMatchedLine",
    "ExcelRecordTextField",
    "ExcelRecordView",
    "ExcelRecordsResponse",
    "ExcelRef",
    "ExcelSearchScope",
    "FirstSeenKind",
    "FlatCollectionContent",
    "FuzzyQuery",
    "HighlightSpan",
    "HitChange",
    "HydratedKey",
    "InlineDiffSegment",
    "JumpKind",
    "KeyHistoryEntry",
    "KeyHistoryResponse",
    "Locale",
    "ModifiedChange",
    "ModifiedExcelField",
    "ModifiedExcelFieldSecondary",
    "PoolPageResponse",
    "PoolWindowResponse",
    "QueryLimits",
    "QueryOperator",
    "QuestCollectionContent",
    "QuestFamily",
    "QuestListPage",
    "QuestSeriesQuest",
    "QuestSeriesResponse",
    "QuestSeriesSummary",
    "QuestTagQuest",
    "QuestTagResponse",
    "QuestTagSummary",
    "RedactedLineView",
    "RedactedTalkView",
    "RedactedTalksPageResponse",
    "RedactedVoiceCueView",
    "RefKind",
    "RemovedExcelField",
    "RemovedExcelFieldSecondary",
    "ResolvedSpeakerVariant",
    "RubyAnnotation",
    "RubyHighlight",
    "RubyKind",
    "SearchHit",
    "SearchRequest",
    "SearchResponse",
    "SearchSort",
    "SecondaryText",
    "SeriesRef",
    "SpeakerLineCount",
    "SpeakerSummary",
    "SubquestSecondary",
    "SubquestView",
    "SubtitleSecondary",
    "SubtitleView",
    "TextFilterBase",
    "TextQuery",
    "TextScope",
    "TextSource",
    "UnchangedExcelField",
    "UnchangedExcelFieldSecondary",
    "VersionSpanRange",
]
