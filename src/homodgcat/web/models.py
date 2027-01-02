from __future__ import annotations

from typing import Literal

import msgspec
from litestar import Request
from litestar.datastructures import State
from litestar.exceptions import NotFoundException
from msgspec import Struct, field

from homodgcat.bundle.models import DEFAULT_BUNDLE_URL, BundleCounts, EffectiveLatest, Manifest
from homodgcat.core import types as ct
from homodgcat.query import models as qm

DEFAULT_SITE_TITLE = "HomoDGCat"
DEFAULT_SITE_DESCRIPTION = "Genshin Impact in-game text archive"
GITHUB_REPO_URL = "https://github.com/genshinnull/homodgcat"
BUNDLE_DOWNLOAD_URL = DEFAULT_BUNDLE_URL

type SearchInputMode = Literal["fuzzy", "exact", "key"]
type ChangelogTab = Literal["excel", "text", "dialogue"]
type DialogueTab = Literal[
    "chapters", "quests", "tags", "events", "anecdotes", "modes", "npc", "pools"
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


class BundleInfo(Struct, frozen=True, kw_only=True):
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

    def has_dialogue(self, channel: ct.Channel) -> bool:
        return self.has_beta_dialogue if channel == "BETA" else self.has_rel_dialogue


class VersionOption(Struct, frozen=True, gc=False):
    label: str
    channel: ct.Channel
    seq_idx: int


class ArchiveStats(Struct, frozen=True, gc=False):
    version_count: int
    earliest_version: str | None
    distinct_texts: int
    excel_files: int
    dialogue_collections: int
    dialogue_speakers: int


class PatchSummary(Struct, frozen=True, kw_only=True, gc=False):
    channel: ct.Channel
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
        channel: ct.Channel,
        *,
        dialogue_cl_counts: qm.DialogueChangelogSummaryCounts | None = None,
    ) -> PatchSummary:
        beta = channel == "BETA"
        t_from = manifest.previous_beta_base if beta else manifest.previous_rel
        rel_base = manifest.latest_rel if manifest.latest_rel and manifest.latest_beta else None
        o_from = rel_base if beta else manifest.previous_rel
        t_cl = counts.changelog.get(channel, {})
        e_cl = (counts.excel_changelogs or {}).get(channel, {})
        dlg = counts.dialogue.get(channel) if counts.dialogue is not None else None
        cl = dialogue_cl_counts if dlg is not None else None
        rc, rs = (dlg.changelog_collections, dlg.changelog_speakers) if dlg else (None, None)
        raw: dict[str, object] = {
            "channel": channel,
            "from_version": t_from,
            "to_version": manifest.latest_beta if beta else manifest.latest_rel,
            "text_from_version": t_from,
            "excel_from_version": o_from,
            "dialogue_from_version": o_from,
            "dialogue_collections": rc,
            "dialogue_speakers": rs,
            "dialogue_collections_chs": cl.collections_chs if cl else rc,
            "dialogue_collections_en": cl.collections_en if cl else rc,
            "dialogue_speakers_chs": cl.added_speakers_chs if cl else rs,
            "dialogue_speakers_en": cl.added_speakers_en if cl else rs,
        }
        for loc in ct.LOCALES:
            for kind in ("added", "modified"):
                raw[f"excel_{kind}_{loc.lower()}"] = e_cl.get(loc, {}).get(kind, 0)
                raw[f"text_{kind}_{loc.lower()}"] = sum(
                    p.groups for b in t_cl.get(loc, {}).values() if (p := b.get(kind))
                )
        return msgspec.convert(raw, cls)


class VoiceConfigView(Struct, frozen=True, gc=False):
    base_url: str
    ext: str
    mime_type: str
    languages: list[str]


class _PagePropsBase(Struct, frozen=True, kw_only=True):
    bundle: BundleInfo
    supported_locales: list[ct.Locale]
    versions: list[VersionOption]


class _DialogueItemPageBase(_PagePropsBase, frozen=True, kw_only=True):
    channel: ct.Channel
    locale: ct.Locale


class _ChannelLocaleQuery(Struct, frozen=True, kw_only=True, gc=False):
    channel: ct.Channel
    locale: ct.Locale


class _BilingualQuery(_ChannelLocaleQuery, frozen=True, kw_only=True):
    secondary_locale: ct.Locale | None


class HomePageProps(Struct, frozen=True, kw_only=True):
    bundle: BundleInfo
    channel: ct.Channel
    supported_locales: list[ct.Locale]
    versions: list[VersionOption]
    archive_stats: ArchiveStats
    patch_summary: PatchSummary


class TextSearchQueryState(Struct, frozen=True, kw_only=True):
    mode: SearchInputMode
    channel: ct.Channel
    locale: ct.Locale
    secondary_locale: ct.Locale | None
    q: str
    operator: qm.QueryOperator
    exact: qm.ExactExpr | None
    case_sensitive: bool
    key: str
    scope: ct.TextScope
    as_of_version: str | None
    changelog: ct.ChangelogFilter | None
    text_sources: list[ct.TextSource]
    ref_kinds: list[ct.RefKind]
    first_seen_kind: ct.FirstSeenKind
    first_seen_min: str | None
    first_seen_max: str | None
    last_seen_min: str | None
    last_seen_max: str | None
    speaker_name: str | None
    talk_role_id: str | None
    collection_id: str | None
    chapter_id: int | None
    activity_id: int | None
    excel_filename: str | None
    sort: ct.SearchSort | None
    page: int
    limit: int

    @classmethod
    def default(
        cls, *, channel: ct.Channel = "REL", changelog: ct.ChangelogFilter | None = None
    ) -> TextSearchQueryState:
        raw: dict[str, object] = {f.name: None for f in msgspec.structs.fields(cls)} | {
            "mode": "fuzzy",
            "channel": channel,
            "locale": "CHS",
            "q": "",
            "operator": "and",
            "case_sensitive": False,
            "key": "",
            "scope": "latest",
            "changelog": changelog,
            "text_sources": [],
            "ref_kinds": [],
            "first_seen_kind": "value",
            "page": 1,
            "limit": 50,
        }
        return msgspec.convert(raw, cls)


class TextSearchPageProps(_PagePropsBase, frozen=True, kw_only=True):
    state: TextSearchQueryState
    response: qm.SearchResponse | None
    error: str | None
    active_container_label: str | None
    max_exact_terms: int
    max_query_chars: int
    max_search_offset: int | None
    max_doc_keys_offset: int | None


class DialogueChangelogQueryState(_ChannelLocaleQuery, frozen=True, kw_only=True):
    view: DialogueChangelogSubView
    kind: ct.CollectionKind | None
    quest_family: ct.QuestFamily | None
    quest_tag: str | None = None


class DialogueChangelogTabCounts(Struct, frozen=True, kw_only=True, gc=False):
    collections: int
    speakers: int
    redacted_voice: int


class ExcelChangelogQueryState(_ChannelLocaleQuery, frozen=True, kw_only=True):
    pass


class ChangelogPageProps(_PagePropsBase, frozen=True, kw_only=True):
    active_tab: ChangelogTab
    patch_summary: PatchSummary
    state: TextSearchQueryState
    response: qm.SearchResponse | None
    error: str | None
    active_container_label: str | None
    max_exact_terms: int
    max_query_chars: int
    max_search_offset: int | None
    max_doc_keys_offset: int | None
    dialogue_state: DialogueChangelogQueryState | None = None
    dialogue_changelog: qm.DialogueChangelogResponse | None = None
    dialogue_added_speakers: list[qm.ChangelogSpeakerBreakdown] | None = None
    dialogue_redacted_voice_cues: list[qm.ChangelogRedactedVoiceCue] | None = None
    dialogue_has_redacted_voice_cues: bool = False
    dialogue_tab_counts: DialogueChangelogTabCounts | None = None
    dialogue_quest_tags: list[qm.QuestTagSummary] = field(default_factory=list)
    excel_state: ExcelChangelogQueryState | None = None
    excel_changelog: qm.ExcelChangelogResponse | None = None


class DialogueIndexQueryState(Struct, frozen=True, kw_only=True, gc=False):
    channel: ct.Channel
    tab: DialogueTab
    sub: DialogueModeSub | None = None
    quests_view: DialogueQuestsView = "quests"
    locale: ct.Locale
    quest_family: ct.QuestFamily | None
    chapter_style: str | None
    arc: str | None
    q: str
    change: ct.DialogueChangeFilter = "all"
    page: int
    limit: int


class DialogueIndexPageProps(_PagePropsBase, frozen=True, kw_only=True):
    state: DialogueIndexQueryState
    counts: qm.DialogueBrowseCounts
    filter_counts: qm.DialogueChangeFilterCounts | None = None
    quest_tags: list[qm.QuestTagSummary]
    chapters: list[qm.ChapterSummary]
    quests_page: qm.QuestListPage | None
    quest_series: list[qm.QuestSeriesSummary] = field(default_factory=list)
    activities: list[qm.ActivitySummary]
    anecdotes: list[qm.CollectionSummary]
    collections: list[qm.CollectionSummary] = field(default_factory=list)
    collections_page: qm.CollectionListPage | None = None
    pools: list[qm.CollectionSummary]


class DialogueChapterPageProps(_DialogueItemPageBase, frozen=True, kw_only=True):
    chapter: qm.ChapterResponse


class DialogueSeriesPageProps(_DialogueItemPageBase, frozen=True, kw_only=True):
    series: qm.QuestSeriesResponse


class DialogueActivityPageProps(_DialogueItemPageBase, frozen=True, kw_only=True):
    activity: qm.ActivityResponse


class DialogueTagPageProps(_DialogueItemPageBase, frozen=True, kw_only=True):
    tag_data: qm.QuestTagResponse
    all_tags: list[qm.QuestTagSummary]


class DialogueCollectionQueryState(_BilingualQuery, frozen=True, kw_only=True):
    view: DialogueCollectionView = "conversations"
    changes: bool
    speaker: str | None
    cue: str | None = None
    conv: str | None
    node: int | None
    radius: int
    page: int
    limit: int


class DialogueCollectionPageProps(_PagePropsBase, frozen=True, kw_only=True):
    state: DialogueCollectionQueryState
    detail: qm.CollectionDetail
    bounded_content: qm.BoundedCollectionContent | None
    pool_page: qm.PoolPageResponse | None
    pool_window: qm.PoolWindowResponse | None
    redacted_page: qm.RedactedTalksPageResponse | None = None
    error: str | None
    voice_config: VoiceConfigView | None = None
    voice_audio: dict[str, dict[str, str]] = field(default_factory=dict)


class DialogueConversationPageProps(_DialogueItemPageBase, frozen=True, kw_only=True):
    secondary_locale: ct.Locale | None
    data: qm.ConversationResponse
    voice_config: VoiceConfigView | None = None
    voice_audio: dict[str, dict[str, str]] = field(default_factory=dict)


class CollectionSpeakersResponse(Struct, frozen=True):
    collection_id: str
    channel: ct.Channel
    locale: ct.Locale
    items: list[qm.CollectionSpeakerBreakdown]


class ChangelogSpeakerCollectionsResponse(Struct, frozen=True, kw_only=True):
    speaker: str
    channel: ct.Channel
    locale: ct.Locale
    items: list[qm.ChangelogSpeakerCollection]


class ChangelogRedactedVoiceCollectionsResponse(Struct, frozen=True, kw_only=True):
    voice_dir: str
    voice_token: str
    channel: ct.Channel
    locale: ct.Locale
    items: list[qm.ChangelogRedactedVoiceCollection]


class SpeakerAutocompleteResponse(Struct, frozen=True, kw_only=True):
    items: list[qm.SpeakerSummary]


class CollectionAutocompleteResponse(Struct, frozen=True, kw_only=True):
    items: list[qm.CollectionSearchHit]


class ExcelFileAutocompleteResponse(Struct, frozen=True, kw_only=True):
    items: list[str]


class ExcelIndexQueryState(_ChannelLocaleQuery, frozen=True, kw_only=True):
    q: str


class ExcelIndexPageProps(_PagePropsBase, frozen=True, kw_only=True):
    state: ExcelIndexQueryState
    data: qm.ExcelFileListResponse


class ExcelFileMeta(Struct, frozen=True, kw_only=True):
    filename: str
    channel: ct.Channel
    locale: ct.Locale
    secondary_locale: ct.Locale | None = None
    first_seen: str | None = None
    first_seen_seq: int | None = None
    version_spans: str = ""
    span_ranges: list[qm.VersionSpanRange] = field(default_factory=list)
    total_lines: int
    hash_count: int = 0
    record_count: int = 0
    byte_size: int = 0
    diff: qm.ExcelDiffCounts | None = None


class ExcelFileAnnotationsResponse(Struct, frozen=True):
    filename: str
    channel: ct.Channel
    locale: ct.Locale
    lines: list[int]
    keys: list[str]
    texts: dict[str, str]
    value_first_seen_seqs: dict[str, int]


class ExcelFileQueryState(_BilingualQuery, frozen=True, kw_only=True):
    view: ExcelViewMode
    q: str
    cs: bool
    regex: bool
    line: int | None
    record: str | None
    page: int
    limit: int


class ExcelFilePageProps(_PagePropsBase, frozen=True, kw_only=True):
    filename: str
    state: ExcelFileQueryState
    records_data: qm.ExcelRecordsResponse | None
    file_meta: ExcelFileMeta | None
    error: str | None


class ExcelDiffQueryState(_BilingualQuery, frozen=True, kw_only=True):
    kind: ct.ExcelChangeKind | None
    field: str | None
    q: str
    page: int
    limit: int


class ExcelDiffPageProps(_PagePropsBase, frozen=True, kw_only=True):
    filename: str
    state: ExcelDiffQueryState
    diff: qm.ExcelDiffResponse | None
    file_meta: ExcelFileMeta
    counterpart_diff: qm.ExcelDiffCounts | None
    error: str | None


class NotFoundChannelMatch(Struct, frozen=True, gc=False):
    channel: ct.Channel
    version: str | None
    url: str
    is_diff: bool


class NotFoundPageProps(_PagePropsBase, frozen=True, kw_only=True):
    channel: ct.Channel
    locale: ct.Locale | None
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
        channel: ct.Channel | None = None,
        other_channel_match: NotFoundChannelMatch | None = None,
    ) -> None:
        super().__init__(detail=detail)
        self.reason, self.resource_id = reason, resource_id
        self.requested_channel, self.channel = requested_channel, channel
        self.other_channel_match = other_channel_match


_EX = (qm.CollectionListPage, qm.ConditionBadgeView, qm.DocKeysResponse, qm.KeyHistoryResponse)
_LOC = (
    v
    for k, v in list(globals().items())
    if not k.startswith("_")
    and isinstance(v, type)
    and issubclass(v, Struct)
    and v.__module__ == __name__
)
WEB_EXPORTED_TYPES: tuple[type[Struct], ...] = tuple(
    sorted((*_LOC, *_EX), key=lambda c: c.__name__)
)


def set_page_meta(
    request: Request[object, object, State], *, title: str, not_found: bool = False
) -> None:
    request.state.page_meta = {
        "title": title,
        "description": DEFAULT_SITE_DESCRIPTION,
        "og_type": "website",
        "not_found": not_found,
    }
