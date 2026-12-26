from __future__ import annotations

from collections.abc import Iterator

import msgspec

from homodgcat.bundle.models import SpeakerVariantCount
from homodgcat.config.models import SourceKind
from homodgcat.core import types as ct

TALK_TYPE_SORT_ORDER: dict[str, int] = {
    "GADGET": 0,
    "FREE": 1,
    "NARRATOR": 2,
    "OTHER": 99,
}


class RawBeginCond(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    type: str
    param: tuple[str, ...] = ()


class RawFinishCond(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    type: str
    param: tuple[int, ...] = ()


class RawNpc(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    id: int
    name_hash: int | None = None
    json_name: str | None = None
    invisiable: bool = False
    is_daily: bool = False
    is_activity_daily_npc: bool = False


class RawAvatar(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    id: int
    name_hash: int | None = None


class RawHomeWorldNpc(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    npc_id: int
    avatar_id: int | None = None
    furniture_id: int | None = None
    talk_ids: tuple[int, ...] = ()


class RawHomeWorldEvent(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    event_id: int
    event_type: str
    avatar_id: int
    furniture_suit_id: int
    talk_id: int | None = None


class RawFurnitureSuite(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    suite_id: int
    name_hash: int | None = None
    desc_hash: int | None = None


class RawHomeWorldFurniture(
    msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True
):
    id: int
    name_hash: int | None = None
    desc_hash: int | None = None


class RawQuestPrimaryScenery(
    msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True
):
    scenery_id: int
    activity_cond_id: int
    quest_ids: tuple[int, ...] = ()


class RawGadget(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    id: int
    name_hash: int | None = None


class RawQuest(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    id: int
    chapter_id: int | None = None
    series: int | None = None
    quest_type: str | None = None
    quest_tag: str | None = None
    show_type: str | None = None
    activity_id: int | None = None
    suggest_track_quests: tuple[int, ...] = ()
    title_hash: int | None = None
    desc_hash: int | None = None


class RawChapter(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    id: int
    begin_quest_id: int | None = None
    end_quest_id: int | None = None
    style: str | None = None
    group_id: int | None = None
    image_title_hash: int | None = None
    title_hash: int | None = None
    num_hash: int | None = None


class RawActivity(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    activity_id: int
    name_hash: int | None = None


class RawActivityQuest(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    activity_id: int
    quest_ids: tuple[int, ...] = ()


class RawAnecdote(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    id: int
    storyboard_ids: tuple[int, ...] = ()
    title_hash: int | None = None
    desc_hash: int | None = None


class RawReminder(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    id: int
    next_reminder_id: int | None = None
    speaker_hash: int | None = None
    content_hash: int | None = None


class RawDialogNode(msgspec.Struct, frozen=True, gc=False, omit_defaults=True):
    id: int
    next_dialogs: tuple[int, ...] = ()
    talk_role_type: str | None = None
    talk_role_id: str | None = None
    content_hash: int | None = None
    role_name_hash: int | None = None
    title_hash: int | None = None
    talk_show_type: str | None = None
    option_icon: str | None = None


class RawTalk(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    talk_id: int
    source_path: str
    talk_type: str | None = None
    coop_sub_id: int | None = None
    dialog_list: tuple[RawDialogNode, ...] = ()


class RawSubquest(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    sub_id: int
    order: int = 0
    desc_hash: int | None = None
    step_desc_hash: int | None = None
    show_type: str | None = None
    finish_conds: tuple[RawFinishCond, ...] = ()
    exclusive_npc_ids: tuple[int, ...] = ()


class RawQuestTalkLink(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    talk_id: int
    init_dialog: int | None = None
    next_talks: tuple[int, ...] = ()
    begin_conds: tuple[RawBeginCond, ...] = ()
    begin_cond_comb: str | None = None
    npc_ids: tuple[int, ...] = ()
    perform_cfg: str | None = None


class RawQuestBinOutput(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    id: int
    subquests: tuple[RawSubquest, ...] = ()
    talks: tuple[RawQuestTalkLink, ...] = ()
    dialog_list: tuple[RawDialogNode, ...] = ()
    freestyle_npc_ids: tuple[int, ...] = ()


class RawTalkLink(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    talk_id: int
    init_dialog: int | None = None
    target_id: int | None = None
    load_type: str | None = None
    npc_ids: tuple[int, ...] = ()
    anecdote_cond_ids: tuple[int, ...] = ()
    next_talks: tuple[int, ...] = ()
    begin_conds: tuple[RawBeginCond, ...] = ()
    begin_cond_comb: str | None = None
    perform_cfg: str | None = None
    group_id: int | None = None
    config_id: int | None = None


class RawQuestCodexEntry(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    chapter_id: int
    quest_id: int
    sort_order: int


class RawCodexDialog(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    sound_id: int
    is_reminder: bool = False


class RawCodexItem(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    item_id: int
    next_item_ids: tuple[int, ...] = ()
    cutscene_index: int | None = None
    dialogs: tuple[RawCodexDialog, ...] = ()


class RawCodexSubquest(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    title_hash: int | None = None
    items: tuple[RawCodexItem, ...] = ()


class RawCodexQuest(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    quest_id: int
    subquests: tuple[RawCodexSubquest, ...] = ()
    has_player: bool = False
    has_mate: bool = False


class RawCutsceneConfig(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    cutscene_id: int
    subtitle_ids: tuple[int, ...] = ()
    video_stems: tuple[str, ...] = ()


class RawCutsceneSubtitle(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    cutscene_id: int
    subtitle_keys: tuple[str, ...] = ()


class RawInterActionInfo(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    groups: tuple[tuple[tuple[int, bool], ...], ...] = ()
    has_branch: bool = False
    qbin_dialog_ids: frozenset[int] = frozenset()
    cutscene_ids: tuple[int, ...] = ()


class RawStoryQuestData(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    fg_sub_orders: dict[int, tuple[tuple[int, int], ...]] = msgspec.field(default_factory=dict)
    fg_pair_edges: tuple[tuple[int, int], ...] = ()


class RawDialogueSnapshot(msgspec.Struct, kw_only=True, frozen=True, omit_defaults=True):
    version: str
    npcs: dict[int, RawNpc] = msgspec.field(default_factory=dict)
    avatars: dict[int, RawAvatar] = msgspec.field(default_factory=dict)
    homeworld_npcs: dict[int, RawHomeWorldNpc] = msgspec.field(default_factory=dict)
    homeworld_events: tuple[RawHomeWorldEvent, ...] = ()
    furniture_suites: dict[int, RawFurnitureSuite] = msgspec.field(default_factory=dict)
    homeworld_furniture: dict[int, RawHomeWorldFurniture] = msgspec.field(default_factory=dict)
    quest_primary_scenery: dict[int, RawQuestPrimaryScenery] = msgspec.field(default_factory=dict)
    gadgets: dict[int, RawGadget] = msgspec.field(default_factory=dict)
    quests: dict[int, RawQuest] = msgspec.field(default_factory=dict)
    chapters: dict[int, RawChapter] = msgspec.field(default_factory=dict)
    activities: dict[int, RawActivity] = msgspec.field(default_factory=dict)
    activity_quests: tuple[RawActivityQuest, ...] = ()
    anecdotes: dict[int, RawAnecdote] = msgspec.field(default_factory=dict)
    reminders: tuple[RawReminder, ...] = ()
    quest_codex: tuple[RawQuestCodexEntry, ...] = ()
    quest_pre_quests: dict[int, tuple[int, ...]] = msgspec.field(default_factory=dict)
    ordinary_talks: tuple[RawTalk, ...] = ()
    coop_talks: tuple[RawTalk, ...] = ()
    quest_binoutputs: dict[int, RawQuestBinOutput] = msgspec.field(default_factory=dict)
    codex_quests: dict[int, RawCodexQuest] = msgspec.field(default_factory=dict)
    story_quest_data: dict[int, RawStoryQuestData] = msgspec.field(default_factory=dict)
    cutscene_subtitles: dict[int, RawCutsceneSubtitle] = msgspec.field(default_factory=dict)
    global_dialog_nodes: tuple[RawDialogNode, ...] = ()
    activity_group_links: tuple[RawTalkLink, ...] = ()
    gadget_group_links: tuple[RawTalkLink, ...] = ()
    storyboard_group_links: tuple[RawTalkLink, ...] = ()
    npc_group_links: tuple[RawTalkLink, ...] = ()
    blossom_group_links: tuple[RawTalkLink, ...] = ()
    furniture_group_links: tuple[RawTalkLink, ...] = ()
    scenery_group_links: tuple[RawTalkLink, ...] = ()
    talk_excel_links: tuple[RawTalkLink, ...] = ()
    interaction_infos: dict[str, RawInterActionInfo] = msgspec.field(default_factory=dict)
    inactive_talk_ids: frozenset[int] = frozenset()
    inactive_talk_paths: frozenset[str] = frozenset()


class BetaProvenance(msgspec.Struct, kw_only=True, frozen=True):
    beta_only_quest_ids: frozenset[int] = frozenset()
    beta_only_talk_ids: frozenset[int] = frozenset()
    beta_only_node_ids: frozenset[int] = frozenset()
    beta_only_anecdote_ids: frozenset[int] = frozenset()
    beta_only_reminder_ids: frozenset[int] = frozenset()


class MergedBetaRawDialogue(msgspec.Struct, kw_only=True, frozen=True):
    raw: RawDialogueSnapshot
    provenance: BetaProvenance


class SpeakerRecord(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    speaker_id: int
    name_chs: str
    name_en: str
    talk_role_types: tuple[str, ...] = ()
    talk_role_ids: tuple[int, ...] = ()
    line_count: int = 0
    override_line_count: int = 0
    title_line_count: int = 0


class ActivityRecord(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    activity_id: int
    name_chs: str = ""
    name_en: str = ""
    is_new: bool = False


class ActivityLinkRecord(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    activity_id: int
    target_kind: ct.ActivityTargetKind
    target_id: str


class ChapterRecord(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    chapter_id: int
    quest_family: ct.QuestFamily
    chapter_style: str | None = None
    group_id: int | None = None
    image_title_chs: str = ""
    image_title_en: str = ""
    num_chs: str = ""
    num_en: str = ""
    title_chs: str = ""
    title_en: str = ""
    quest_count: int = 0
    conversation_count: int = 0
    line_count: int = 0
    redacted_line_count: int = 0
    is_new: bool = False


class DialogueCollectionRecord(
    msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True
):
    collection_id: str
    kind: ct.CollectionKind
    quest_family: ct.QuestFamily | None = None
    sort_order: int = 0
    source_id: int | None = None
    title_chs: str = ""
    title_en: str = ""
    desc_chs: str = ""
    desc_en: str = ""
    line_count: int = 0
    conversation_count: int = 0
    redacted_line_count: int = 0
    voiced_line_count: int = 0


class QuestRecord(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    quest_id: int
    collection_id: str
    chapter_id: int | None = None
    chapter_seq_idx: int = 0
    series: int | None = None
    quest_tag: str | None = None
    activity_id: int | None = None


class SubquestRecord(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    subquest_id: int
    quest_id: int
    sub_order: int
    desc_chs: str = ""
    desc_en: str = ""
    step_desc_chs: str = ""
    step_desc_en: str = ""


class QuestSubtitleRecord(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    quest_id: int
    subquest_id: int | None = None
    cutscene_id: int
    subtitle_key: str
    seq_idx: int = 0
    doc_id_chs: int | None = None
    doc_id_en: int | None = None
    after_conv_seq_idx: int | None = None


class ConversationRecord(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    conversation_id: int
    conv_key: str
    collection_id: str
    subquest_id: int | None = None
    source_kind: ct.ConversationSourceKind
    link_source: str = ""
    talk_id: int | None = None
    talk_type: str | None = None
    init_dialog_id: int | None = None
    seq_idx: int = 0
    line_count: int = 0
    origin_kind: ct.ConversationOriginKind | None = None
    origin_label_chs: str = ""
    origin_label_en: str = ""
    has_dialog_chains: bool = False
    conds_json: str = ""


class DialogueLineRecord(msgspec.Struct, frozen=False, gc=False, omit_defaults=True):
    line_id: int
    conversation_id: int
    collection_id: str
    seq_idx: int
    dialog_node_id: int
    text_key: str
    doc_id_chs: int | None = None
    doc_id_en: int | None = None
    speaker_id: int | None = None
    override_speaker_id: int | None = None
    title_speaker_id: int | None = None
    talk_role_type: str | None = None
    talk_role_id: str | None = None
    is_choice: bool = False
    next_dialog_ids_json: str = ""


class CollectionSpeakerCountRecord(
    msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True
):
    collection_id: str
    speaker_id: int
    line_count: int
    voiced_line_count: int = 0
    is_metadata_fallback: bool = False
    override_variants: tuple[SpeakerVariantCount, ...] = ()
    title_variants: tuple[SpeakerVariantCount, ...] = ()


class DialogueChangelogLineRecord(msgspec.Struct, frozen=True, gc=False, omit_defaults=True):
    line_id: int
    change_kind_chs: ct.ChangeKind | None = None
    change_kind_en: ct.ChangeKind | None = None
    old_doc_id_chs: int | None = None
    old_doc_id_en: int | None = None


class DialogueChangelogCollectionRecord(
    msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True
):
    collection_id: str
    is_new_collection: bool
    new_line_count_chs: int = 0
    new_line_count_en: int = 0
    modified_line_count_chs: int = 0
    modified_line_count_en: int = 0
    redacted_line_count: int = 0


class DialogueChangelogSpeakerRecord(
    msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True
):
    collection_id: str
    speaker_id: int
    new_line_count_chs: int = 0
    new_line_count_en: int = 0
    new_voiced_line_count_chs: int = 0
    new_voiced_line_count_en: int = 0
    modified_line_count_chs: int = 0
    modified_line_count_en: int = 0
    is_metadata_fallback: bool = False
    override_variants: tuple[SpeakerVariantCount, ...] = ()
    title_variants: tuple[SpeakerVariantCount, ...] = ()


class DialogueVoiceRefRecord(msgspec.Struct, frozen=True, gc=False, omit_defaults=True):
    source_file: str
    gender: int = 0


class DialogueVoiceEntry(msgspec.Struct, frozen=True, gc=False, omit_defaults=True):
    source_ns: int
    dialog_node_id: int
    refs: tuple[DialogueVoiceRefRecord, ...]


class RedactedVoiceCueRecord(
    msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True
):
    collection_id: str
    seq_idx: int
    voice_dir: str
    voice_token: str
    voiced_line_count: int
    sample_file: str


class RedactedTalkRecord(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    redacted_talk_id: int
    collection_id: str
    seq_idx: int
    subquest_id: int | None = None
    source_kind: ct.ConversationSourceKind
    talk_id: int | None = None
    line_count: int
    voiced_line_count: int = 0
    has_unredacted_speakers: bool = False
    metadata_speakers_chs_json: str = ""
    metadata_speakers_en_json: str = ""


class RedactedLineRecord(msgspec.Struct, kw_only=True, frozen=True, gc=False, omit_defaults=True):
    redacted_talk_id: int
    seq_idx: int
    source_ns: int
    dialog_node_id: int
    text_key: str
    next_dialog_ids_json: str = ""
    speaker_chs: str = ""
    speaker_en: str = ""


type BaselineLineKey = tuple[ct.ConversationSourceKind, int]


class DialogueBaselineSnapshot(msgspec.Struct, kw_only=True, frozen=True, omit_defaults=True):
    version: str
    bounded_collection_ids: frozenset[str]
    line_keys: frozenset[BaselineLineKey] = frozenset()
    dialog_text_keys: dict[int, str] = msgspec.field(default_factory=dict)
    reminder_text_keys: dict[int, str] = msgspec.field(default_factory=dict)
    chapter_ids: frozenset[int] = frozenset()
    activity_ids: frozenset[int] = frozenset()


class DialogueSnapshotSpec(msgspec.Struct, kw_only=True, frozen=True, gc=False):
    reader_kind: SourceKind
    path: str
    commit_sha: str = ""
    version_label: str


class MultiChannelDialogueSpecs(msgspec.Struct, kw_only=True, frozen=True, gc=False):
    rel_latest: DialogueSnapshotSpec | None = None
    rel_previous: DialogueSnapshotSpec | None = None
    beta_latest: DialogueSnapshotSpec | None = None


class DialogueExtractionState(msgspec.Struct, kw_only=True, frozen=True):
    raw_latest: RawDialogueSnapshot
    raw_textmap_chs: dict[str, str]
    raw_textmap_en: dict[str, str]
    manual_textmap_chs: dict[str, str]
    manual_textmap_en: dict[str, str]
    previous_baseline: DialogueBaselineSnapshot | None = None
    beta_provenance: BetaProvenance | None = None
    voice_entries: tuple[DialogueVoiceEntry, ...] = ()
    prebuilt_result: DialogueBuildResult | None = None
    preassembled_missing_keys: tuple[str, ...] = ()


class DialogueBuildResult(msgspec.Struct, kw_only=True, frozen=True, omit_defaults=True):
    version: str
    previous_version: str | None = None
    speakers: list[SpeakerRecord]
    activities: list[ActivityRecord]
    activity_links: list[ActivityLinkRecord]
    chapters: list[ChapterRecord] = msgspec.field(default_factory=list)
    collections: list[DialogueCollectionRecord]
    quests: list[QuestRecord]
    subquests: list[SubquestRecord]
    quest_subtitles: list[QuestSubtitleRecord] = msgspec.field(default_factory=list)
    conversations: list[ConversationRecord]
    dialogue_lines: list[DialogueLineRecord]
    collection_speaker_counts: list[CollectionSpeakerCountRecord]
    changelog_lines: list[DialogueChangelogLineRecord] = msgspec.field(default_factory=list)
    changelog_collections: list[DialogueChangelogCollectionRecord]
    changelog_speakers: list[DialogueChangelogSpeakerRecord]
    voice_entries: list[DialogueVoiceEntry] = msgspec.field(default_factory=list)
    redacted_voice_cues: list[RedactedVoiceCueRecord] = msgspec.field(default_factory=list)
    redacted_talks: list[RedactedTalkRecord] = msgspec.field(default_factory=list)
    redacted_lines: list[RedactedLineRecord] = msgspec.field(default_factory=list)


def iter_raw_dialog_nodes(raw: RawDialogueSnapshot) -> Iterator[RawDialogNode]:
    for talk in raw.ordinary_talks:
        yield from talk.dialog_list
    for talk in raw.coop_talks:
        yield from talk.dialog_list
    for quest_binoutput in raw.quest_binoutputs.values():
        yield from quest_binoutput.dialog_list
    yield from raw.global_dialog_nodes


def iter_raw_content_hashes(raw: RawDialogueSnapshot) -> Iterator[int]:
    for node in iter_raw_dialog_nodes(raw):
        if node.content_hash:
            yield node.content_hash
    for reminder in raw.reminders:
        if reminder.content_hash:
            yield reminder.content_hash
