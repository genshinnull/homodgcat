export interface ActivityResponse {
  channel?: "BETA" | "REL";
  activity_id: number;
  locale: "CHS" | "EN";
  title?: string;
  chapters?: ChapterSummary[];
  quests?: CollectionSummary[];
  direct_talks?: CollectionSummary | null;
}

export interface ActivitySummary {
  activity_id: number;
  title?: string;
  link_count?: number;
}

export interface AddedChange {
  kind: "added";
}

export interface AddedExcelField {
  kind: "added";
  field: string;
  text_key: string;
  text: string;
  new_line?: number | null;
  secondary?: UnchangedExcelFieldSecondary | AddedExcelFieldSecondary | RemovedExcelFieldSecondary | ModifiedExcelFieldSecondary | null;
}

export interface AddedExcelFieldSecondary {
  kind: "added";
  text: string;
}

export interface ArchiveStats {
  version_count: number;
  earliest_version: string | null;
  distinct_texts: number;
  excel_files: number;
  dialogue_collections: number;
  dialogue_speakers: number;
}

export interface BundleInfo {
  manifest_sha256: string;
  short_sha: string;
  built_at_utc: string;
  latest_rel: string | null;
  previous_rel: string | null;
  latest_beta: string | null;
  previous_beta_base: string | null;
  effective_latest: EffectiveLatest;
  has_beta: boolean;
  has_rel_dialogue: boolean;
  has_beta_dialogue: boolean;
  dev_mode: boolean;
}

export interface ChangelogPageProps {
  bundle: BundleInfo;
  supported_locales: ("CHS" | "EN")[];
  versions: VersionOption[];
  active_tab: "dialogue" | "excel" | "text";
  patch_summary: PatchSummary;
  state: TextSearchQueryState;
  response: SearchResponse | null;
  error: string | null;
  active_container_label: string | null;
  max_exact_terms: number;
  max_query_chars: number;
  max_search_offset: number | null;
  max_doc_keys_offset: number | null;
  dialogue_state?: DialogueChangelogQueryState | null;
  dialogue_changelog?: DialogueChangelogResponse | null;
  dialogue_added_speakers?: ChangelogSpeakerBreakdown[];
  dialogue_quest_tags?: QuestTagSummary[];
  excel_state?: ExcelChangelogQueryState | null;
  excel_changelog?: ExcelChangelogResponse | null;
}

export interface ChangelogSpeakerBreakdown {
  name: string;
  new_line_count: number;
  is_metadata_fallback?: boolean;
  override_variants?: ResolvedSpeakerVariant[];
  title_variants?: ResolvedSpeakerVariant[];
}

export interface ChangelogSpeakerCollection {
  collection_id: string;
  kind: "activity_talk" | "anecdote" | "global_dialog" | "quest" | "reminder" | "talk_type";
  is_bounded: boolean;
  quest_family?: "AQ" | "EQ" | "IQ" | "LQ" | "WQ" | null;
  title?: string;
  chapter_id?: number | null;
  chapter_num?: string | null;
  chapter_title?: string | null;
  is_new_collection?: boolean;
  new_line_count?: number;
  modified_line_count?: number;
  redacted_line_count?: number;
}

export interface ChangelogSpeakerCollectionsResponse {
  speaker: string;
  channel: "BETA" | "REL";
  locale: "CHS" | "EN";
  items: ChangelogSpeakerCollection[];
}

export interface ChapterQuestSummary {
  quest_id: number;
  collection_id: string;
  seq_idx?: number;
  quest_family: "AQ" | "EQ" | "IQ" | "LQ" | "WQ";
  title?: string;
  desc?: string;
  quest_tag?: string | null;
  activity_id?: number | null;
  activity_title?: string | null;
  line_count?: number;
  conversation_count?: number;
  subtitle_count?: number;
  redacted_line_count?: number;
}

export interface ChapterRef {
  chapter_id: number;
  quest_family: "AQ" | "EQ" | "IQ" | "LQ" | "WQ";
  chapter_style?: string | null;
  group_id?: number | null;
  image_title?: string;
  num?: string;
  title?: string;
  quest_count?: number;
  seq_idx?: number;
  prev_quest_id?: number | null;
  next_quest_id?: number | null;
}

export interface ChapterResponse {
  channel?: "BETA" | "REL";
  locale: "CHS" | "EN";
  chapter: ChapterSummary;
  quests?: ChapterQuestSummary[];
  speakers?: CollectionSpeakerBreakdown[];
  activities?: ActivitySummary[];
}

export interface ChapterSummary {
  chapter_id: number;
  quest_family: "AQ" | "EQ" | "IQ" | "LQ" | "WQ";
  chapter_style?: string | null;
  group_id?: number | null;
  image_title?: string;
  num?: string;
  title?: string;
  quest_count?: number;
  conversation_count?: number;
  line_count?: number;
  redacted_line_count?: number;
}

export interface CollectionAutocompleteResponse {
  items: CollectionSearchHit[];
}

export interface CollectionDetail {
  channel?: "BETA" | "REL";
  locale: "CHS" | "EN";
  collection: CollectionSummary;
  is_bounded: boolean;
  series?: number | null;
  chapter?: ChapterRef | null;
  activities?: ActivitySummary[];
  subtitle_count?: number;
  speaker_count?: number;
  changelog_new_line_count?: number;
  changelog_modified_line_count?: number;
  secondary_changelog_modified_line_count?: number;
  changelog_redacted_line_count?: number;
  is_new_in_changelog?: boolean;
  secondary_title?: string | null;
  secondary_desc?: string | null;
  secondary_chapter_num?: string | null;
  secondary_chapter_title?: string | null;
  speakers?: CollectionSpeakerBreakdown[];
}

export interface CollectionSearchHit {
  match_kind: "activity" | "chapter" | "collection";
  collection_id?: string | null;
  collection_kind?: "activity_talk" | "anecdote" | "global_dialog" | "quest" | "reminder" | "talk_type" | null;
  source_id?: number | null;
  chapter_id?: number | null;
  activity_id?: number | null;
  quest_family?: "AQ" | "EQ" | "IQ" | "LQ" | "WQ" | null;
  num?: string;
  title?: string;
  parent_title?: string;
  direct_collection_id?: string | null;
  sort_order?: number;
}

export interface CollectionSpeakerBreakdown {
  name: string;
  line_count: number;
  is_metadata_fallback?: boolean;
  override_variants?: ResolvedSpeakerVariant[];
  title_variants?: ResolvedSpeakerVariant[];
}

export interface CollectionSpeakersResponse {
  collection_id: string;
  channel: "BETA" | "REL";
  locale: "CHS" | "EN";
  items: CollectionSpeakerBreakdown[];
}

export interface CollectionSummary {
  collection_id: string;
  kind: "activity_talk" | "anecdote" | "global_dialog" | "quest" | "reminder" | "talk_type";
  quest_family?: "AQ" | "EQ" | "IQ" | "LQ" | "WQ" | null;
  sort_order?: number;
  source_id?: number | null;
  title?: string;
  desc?: string;
  chapter_id?: number | null;
  chapter_num?: string | null;
  chapter_title?: string | null;
  quest_tag?: string | null;
  line_count?: number;
  conversation_count?: number;
  subtitle_count?: number;
  redacted_line_count?: number;
}

export interface ConversationContextSecondary {
  collection_title?: string;
  subquest_desc?: string | null;
  subquest_step_desc?: string | null;
  chapter_num?: string | null;
  chapter_title?: string | null;
  activity_title?: string | null;
}

export interface ConversationResponse {
  channel?: "BETA" | "REL";
  locale: "CHS" | "EN";
  secondary_locale?: "CHS" | "EN" | null;
  conversation: ConversationView;
  collection_kind: "activity_talk" | "anecdote" | "global_dialog" | "quest" | "reminder" | "talk_type";
  source_id?: number | null;
  collection_title?: string;
  quest_family?: "AQ" | "EQ" | "IQ" | "LQ" | "WQ" | null;
  subquest_desc?: string | null;
  subquest_step_desc?: string | null;
  chapter_id?: number | null;
  chapter_num?: string | null;
  chapter_title?: string | null;
  activity_id?: number | null;
  activity_title?: string | null;
  secondary?: ConversationContextSecondary | null;
}

export interface ConversationView {
  conversation_key: string;
  collection_id: string;
  subquest_id?: number | null;
  source_kind: "global_dialog" | "quest_dialog" | "reminder" | "talk";
  talk_id?: number | null;
  talk_type?: string | null;
  seq_idx?: number;
  line_count?: number;
  lines?: DialogueLineView[];
}

export interface DialogueActivityPageProps {
  bundle: BundleInfo;
  supported_locales: ("CHS" | "EN")[];
  versions: VersionOption[];
  channel: "BETA" | "REL";
  locale: "CHS" | "EN";
  activity: ActivityResponse;
}

export interface DialogueBrowseCounts {
  chapters: number;
  quests: number;
  non_empty_quests: number;
  quest_tags?: number;
  activities: number;
  anecdotes: number;
  pools: number;
}

export interface DialogueChangelogEntry {
  collection: CollectionSummary;
  is_bounded: boolean;
  is_new_collection: boolean;
  activity_id?: number | null;
  activity_title?: string | null;
  new_line_count: number;
  modified_line_count: number;
  redacted_line_count?: number;
  added_speakers?: SpeakerLineCount[];
  modified_speakers?: SpeakerLineCount[];
}

export interface DialogueChangelogQueryState {
  channel: "BETA" | "REL";
  locale: "CHS" | "EN";
  view: "collections" | "speakers";
  kind: "activity_talk" | "anecdote" | "global_dialog" | "quest" | "reminder" | "talk_type" | null;
  quest_family: "AQ" | "EQ" | "IQ" | "LQ" | "WQ" | null;
  quest_tag?: string | null;
  change_kind: "added" | "modified" | null;
}

export interface DialogueChangelogResponse {
  channel?: "BETA" | "REL";
  locale: "CHS" | "EN";
  from_version: string | null;
  to_version: string | null;
  kind?: "activity_talk" | "anecdote" | "global_dialog" | "quest" | "reminder" | "talk_type" | null;
  quest_family?: "AQ" | "EQ" | "IQ" | "LQ" | "WQ" | null;
  quest_tag?: string | null;
  change_kind?: "added" | "modified" | null;
  entries?: DialogueChangelogEntry[];
}

export interface DialogueChapterPageProps {
  bundle: BundleInfo;
  supported_locales: ("CHS" | "EN")[];
  versions: VersionOption[];
  channel: "BETA" | "REL";
  locale: "CHS" | "EN";
  chapter: ChapterResponse;
}

export interface DialogueCollectionPageProps {
  bundle: BundleInfo;
  supported_locales: ("CHS" | "EN")[];
  versions: VersionOption[];
  state: DialogueCollectionQueryState;
  detail: CollectionDetail;
  bounded_content: QuestCollectionContent | FlatCollectionContent | null;
  pool_page: PoolPageResponse | null;
  pool_window: PoolWindowResponse | null;
  error: string | null;
}

export interface DialogueCollectionQueryState {
  channel: "BETA" | "REL";
  locale: "CHS" | "EN";
  secondary_locale: "CHS" | "EN" | null;
  changes: boolean;
  speaker: string | null;
  conv: string | null;
  node: number | null;
  radius: number;
  page: number;
  limit: number;
}

export interface DialogueConversationPageProps {
  bundle: BundleInfo;
  supported_locales: ("CHS" | "EN")[];
  versions: VersionOption[];
  channel: "BETA" | "REL";
  locale: "CHS" | "EN";
  secondary_locale: "CHS" | "EN" | null;
  data: ConversationResponse;
}

export interface DialogueIndexPageProps {
  bundle: BundleInfo;
  supported_locales: ("CHS" | "EN")[];
  versions: VersionOption[];
  state: DialogueIndexQueryState;
  counts: DialogueBrowseCounts;
  quest_tags: QuestTagSummary[];
  chapters: ChapterSummary[];
  quests_page: QuestListPage | null;
  activities: ActivitySummary[];
  anecdotes: CollectionSummary[];
  pools: CollectionSummary[];
}

export interface DialogueIndexQueryState {
  channel: "BETA" | "REL";
  tab: "anecdotes" | "chapters" | "events" | "pools" | "quests" | "tags";
  locale: "CHS" | "EN";
  quest_family: "AQ" | "EQ" | "IQ" | "LQ" | "WQ" | null;
  chapter_style: string | null;
  arc: string | null;
  q: string;
  page: number;
  limit: number;
}

export interface DialogueLineRef {
  collection_id: string;
  collection_kind: "activity_talk" | "anecdote" | "global_dialog" | "quest" | "reminder" | "talk_type";
  source_id?: number | null;
  jump_kind: "collection" | "conversation" | "window";
  source_kind?: "global_dialog" | "quest_dialog" | "reminder" | "subtitle" | "talk";
  conversation_key?: string | null;
  dialog_node_id?: number | null;
  cutscene_id?: number | null;
  subquest_id?: number | null;
  talk_id?: number | null;
  talk_type?: string | null;
  quest_family?: "AQ" | "EQ" | "IQ" | "LQ" | "WQ" | null;
  collection_title?: string;
  chapter_id?: number | null;
  chapter_num?: string | null;
  chapter_title?: string | null;
  activity_id?: number | null;
  activity_title?: string | null;
  speaker_name?: string | null;
  override_speaker_name?: string | null;
  title_speaker_name?: string | null;
  talk_role_type?: string | null;
  talk_role_id?: string | null;
}

export interface DialogueLineSecondary {
  doc_id?: number | null;
  text?: string;
  rubies?: RubyAnnotation[];
  speaker_name?: string | null;
  override_speaker_name?: string | null;
  title_speaker_name?: string | null;
  change?: AddedChange | ModifiedChange | null;
}

export interface DialogueLineView {
  conversation_key: string;
  collection_id: string;
  seq_idx: number;
  dialog_node_id: number;
  text_key: string;
  doc_id?: number | null;
  text?: string;
  rubies?: RubyAnnotation[];
  speaker_name?: string | null;
  override_speaker_name?: string | null;
  title_speaker_name?: string | null;
  talk_role_type?: string | null;
  talk_role_id?: string | null;
  is_choice?: boolean;
  next_dialog_ids?: number[];
  branch_depth?: number;
  back_edge_ids?: number[];
  secondary?: DialogueLineSecondary | null;
  change?: AddedChange | ModifiedChange | null;
}

export interface DialogueTagPageProps {
  bundle: BundleInfo;
  supported_locales: ("CHS" | "EN")[];
  versions: VersionOption[];
  channel: "BETA" | "REL";
  locale: "CHS" | "EN";
  tag_data: QuestTagResponse;
  all_tags: QuestTagSummary[];
}

export interface DiffDeleteBlock {
  kind: "delete";
  text: string;
}

export interface DiffEqualBlock {
  kind: "equal";
  text: string;
}

export interface DiffInsertBlock {
  kind: "insert";
  text: string;
}

export interface DiffReplaceBlock {
  kind: "replace";
  segments: InlineDiffSegment[];
}

export interface DocKeysResponse {
  doc_id: number;
  secondary_locale?: "CHS" | "EN" | null;
  limit: number | null;
  offset: number;
  total: number;
  keys: HydratedKey[];
}

export interface EffectiveLatest {
  rel: EffectiveLatestChannel;
  beta?: EffectiveLatestChannel | null;
}

export interface EffectiveLatestChannel {
  textmap?: string | null;
  readable?: string | null;
  subtitle?: string | null;
  dialogue?: string | null;
}

export interface ExactAnd {
  op: "and";
  clauses: (ExactTerm | ExactAnd | ExactOr)[];
  exclude?: (ExactTerm | ExactAnd | ExactOr)[];
}

export interface ExactOr {
  op: "or";
  clauses: (ExactTerm | ExactAnd | ExactOr)[];
}

export interface ExactQuery {
  mode: "exact";
  expr: ExactTerm | ExactAnd | ExactOr;
  case_sensitive?: boolean;
}

export interface ExactTerm {
  op: "term";
  text: string;
}

export interface ExcelChangelogEntry {
  filename: string;
  change_kind: "added" | "modified";
  added_records: number;
  removed_records: number;
  modified_records: number;
}

export interface ExcelChangelogQueryState {
  channel: "BETA" | "REL";
  locale: "CHS" | "EN";
}

export interface ExcelChangelogResponse {
  channel: "BETA" | "REL";
  locale: "CHS" | "EN";
  from_version: string | null;
  to_version: string | null;
  summary: ExcelChangelogSummary;
  entries?: ExcelChangelogEntry[];
}

export interface ExcelChangelogSummary {
  added_files?: number;
  modified_files?: number;
  added_records?: number;
  modified_records?: number;
  removed_records?: number;
}

export interface ExcelDiffCounts {
  change_kind: "added" | "modified";
  added_records: number;
  removed_records: number;
  modified_records: number;
}

export interface ExcelDiffPageProps {
  bundle: BundleInfo;
  supported_locales: ("CHS" | "EN")[];
  versions: VersionOption[];
  filename: string;
  state: ExcelDiffQueryState;
  diff: ExcelDiffResponse | null;
  file_meta: ExcelFileMeta;
  counterpart_diff: ExcelDiffCounts | null;
  error: string | null;
}

export interface ExcelDiffQueryState {
  channel: "BETA" | "REL";
  locale: "CHS" | "EN";
  secondary_locale: "CHS" | "EN" | null;
  kind: "added" | "modified" | "removed" | null;
  field: string | null;
  q: string;
  page: number;
  limit: number;
}

export interface ExcelDiffRecord {
  change_kind: "added" | "modified" | "removed";
  record_id?: string | null;
  new_line?: number | null;
  fields?: (UnchangedExcelField | AddedExcelField | RemovedExcelField | ModifiedExcelField)[];
}

export interface ExcelDiffResponse {
  filename: string;
  channel: "BETA" | "REL";
  locale: "CHS" | "EN";
  secondary_locale?: "CHS" | "EN" | null;
  from_version: string | null;
  to_version: string | null;
  first_seen?: string | null;
  counts: ExcelDiffCounts;
  id_field: string | null;
  total_records?: number;
  limit?: number | null;
  offset?: number;
  field_summaries?: ExcelFieldDiffSummary[];
  records?: ExcelDiffRecord[];
}

export interface ExcelFieldDiffSummary {
  field: string;
  added?: number;
  modified?: number;
  removed?: number;
}

export interface ExcelFileAnnotationsResponse {
  filename: string;
  channel: "BETA" | "REL";
  locale: "CHS" | "EN";
  lines: number[];
  keys: string[];
  texts: Record<string, string>;
}

export interface ExcelFileAutocompleteResponse {
  items: string[];
}

export interface ExcelFileListResponse {
  channel: "BETA" | "REL";
  locale: "CHS" | "EN";
  files: ExcelFileSummary[];
}

export interface ExcelFileMeta {
  filename: string;
  channel: "BETA" | "REL";
  locale: "CHS" | "EN";
  secondary_locale?: "CHS" | "EN" | null;
  first_seen?: string | null;
  total_lines: number;
  hash_count?: number;
  record_count?: number;
  byte_size?: number;
  diff?: ExcelDiffCounts | null;
}

export interface ExcelFilePageProps {
  bundle: BundleInfo;
  supported_locales: ("CHS" | "EN")[];
  versions: VersionOption[];
  filename: string;
  state: ExcelFileQueryState;
  records_data: ExcelRecordsResponse | null;
  file_meta: ExcelFileMeta | null;
  error: string | null;
}

export interface ExcelFileQueryState {
  channel: "BETA" | "REL";
  locale: "CHS" | "EN";
  secondary_locale: "CHS" | "EN" | null;
  view: "json" | "records";
  q: string;
  cs: boolean;
  regex: boolean;
  line: number | null;
  record: string | null;
  page: number;
  limit: number;
}

export interface ExcelFileSummary {
  filename: string;
  in_rel: boolean;
  in_beta: boolean;
  first_seen?: string | null;
  line_count: number;
  hash_count: number;
  record_count?: number;
  byte_size?: number;
  diff?: ExcelDiffCounts | null;
}

export interface ExcelIndexPageProps {
  bundle: BundleInfo;
  supported_locales: ("CHS" | "EN")[];
  versions: VersionOption[];
  state: ExcelIndexQueryState;
  data: ExcelFileListResponse;
}

export interface ExcelIndexQueryState {
  channel: "BETA" | "REL";
  locale: "CHS" | "EN";
  q: string;
}

export interface ExcelRecordMatchedLine {
  line: number;
  content: string;
}

export interface ExcelRecordTextField {
  field: string;
  line: number;
  text_key: string;
  doc_id?: number | null;
  text?: string | null;
  secondary_doc_id?: number | null;
  secondary_text?: string | null;
}

export interface ExcelRecordView {
  record_index: number;
  record_id?: string | null;
  start_line: number;
  end_line: number;
  other_field_count?: number;
  change_kind?: "added" | "modified" | null;
  text_fields?: ExcelRecordTextField[];
  matched_raw_lines?: ExcelRecordMatchedLine[];
  raw_json?: string;
}

export interface ExcelRecordsResponse {
  filename: string;
  channel: "BETA" | "REL";
  locale: "CHS" | "EN";
  secondary_locale?: "CHS" | "EN" | null;
  first_seen?: string | null;
  total_lines: number;
  total_records: number;
  hash_count?: number;
  byte_size?: number;
  id_field?: string | null;
  query?: string | null;
  scope?: "raw" | "text";
  matched_total: number;
  matched_capped?: boolean;
  page?: number;
  limit?: number;
  highlight_record_index?: number | null;
  highlight_line?: number | null;
  diff?: ExcelDiffCounts | null;
  records?: ExcelRecordView[];
}

export interface ExcelRef {
  filename: string;
  first_line: number;
  match_count?: number;
}

export interface FlatCollectionContent {
  content_kind: "flat";
  channel?: "BETA" | "REL";
  locale: "CHS" | "EN";
  secondary_locale?: "CHS" | "EN" | null;
  collection_id: string;
  kind: "activity_talk" | "anecdote" | "global_dialog" | "quest" | "reminder" | "talk_type";
  conversations?: ConversationView[];
}

export interface FuzzyQuery {
  mode: "fuzzy";
  text: string;
  operator?: "and" | "or";
}

export interface HighlightSpan {
  start: number;
  end: number;
}

export interface HomePageProps {
  bundle: BundleInfo;
  channel: "BETA" | "REL";
  supported_locales: ("CHS" | "EN")[];
  versions: VersionOption[];
  archive_stats: ArchiveStats;
  patch_summary: PatchSummary;
}

export interface HydratedKey {
  text_key: string;
  pair_first_seen: string;
  version_spans: string;
  in_latest_rel: boolean;
  in_latest_beta: boolean;
  readable_title?: string | null;
  excel_refs?: ExcelRef[];
  secondary?: SecondaryText | null;
  dialogue_refs?: DialogueLineRef[];
}

export interface InlineDiffSegment {
  op: "delete" | "equal" | "insert";
  text: string;
}

export interface KeyHistoryEntry {
  doc_id: number;
  text: string;
  rubies: RubyAnnotation[];
  pair_first_seen: string;
  value_first_seen?: string | null;
  version_spans: string;
  in_latest_rel: boolean;
  in_latest_beta: boolean;
  diff_from_prev?: (DiffEqualBlock | DiffDeleteBlock | DiffInsertBlock | DiffReplaceBlock)[];
}

export interface KeyHistoryResponse {
  locale: "CHS" | "EN";
  secondary_locale?: "CHS" | "EN" | null;
  text_source: "Readable" | "Subtitle" | "TextMap";
  text_key: string;
  channel: "BETA" | "REL";
  entries: KeyHistoryEntry[];
  secondary_entries?: KeyHistoryEntry[];
}

export interface ModifiedChange {
  kind: "modified";
  old_doc_id: number;
  old_rubies?: RubyAnnotation[];
  diff?: (DiffEqualBlock | DiffDeleteBlock | DiffInsertBlock | DiffReplaceBlock)[];
  old_text_highlights?: HighlightSpan[];
  old_ruby_highlights?: RubyHighlight[];
}

export interface ModifiedExcelField {
  kind: "modified";
  field: string;
  old_text_key: string;
  new_text_key: string;
  diff: (DiffEqualBlock | DiffDeleteBlock | DiffInsertBlock | DiffReplaceBlock)[];
  new_line?: number | null;
  secondary?: UnchangedExcelFieldSecondary | AddedExcelFieldSecondary | RemovedExcelFieldSecondary | ModifiedExcelFieldSecondary | null;
}

export interface ModifiedExcelFieldSecondary {
  kind: "modified";
  diff: (DiffEqualBlock | DiffDeleteBlock | DiffInsertBlock | DiffReplaceBlock)[];
}

export interface PatchSummary {
  channel: "BETA" | "REL";
  from_version: string | null;
  to_version: string | null;
  excel_added_chs: number;
  excel_modified_chs: number;
  excel_added_en: number;
  excel_modified_en: number;
  text_added_chs: number;
  text_modified_chs: number;
  text_added_en: number;
  text_modified_en: number;
  dialogue_collections: number | null;
  dialogue_speakers: number | null;
  dialogue_collections_chs?: number | null;
  dialogue_collections_en?: number | null;
  dialogue_speakers_chs?: number | null;
  dialogue_speakers_en?: number | null;
}

export interface PoolPageResponse {
  channel?: "BETA" | "REL";
  locale: "CHS" | "EN";
  secondary_locale?: "CHS" | "EN" | null;
  collection_id: string;
  total_conversations: number;
  limit?: number | null;
  offset?: number;
  conversations?: ConversationView[];
}

export interface PoolWindowResponse {
  channel?: "BETA" | "REL";
  collection_id: string;
  locale: "CHS" | "EN";
  secondary_locale?: "CHS" | "EN" | null;
  target_dialog_node_id: number;
  target_conversation_key: string;
  radius: number;
  start_seq_idx: number;
  end_seq_idx: number;
  total_conversations: number;
  conversations?: ConversationView[];
}

export interface QuestCollectionContent {
  content_kind: "quest";
  channel?: "BETA" | "REL";
  locale: "CHS" | "EN";
  secondary_locale?: "CHS" | "EN" | null;
  collection_id: string;
  quest_id: number;
  subquests?: SubquestView[];
  unattached_conversations?: ConversationView[];
  unattached_subtitles?: SubtitleView[];
}

export interface QuestListPage {
  channel?: "BETA" | "REL";
  locale: "CHS" | "EN";
  total: number;
  limit: number | null;
  offset: number;
  quests?: CollectionSummary[];
}

export interface QuestTagQuest {
  quest_id: number;
  collection_id: string;
  quest_family: "AQ" | "EQ" | "IQ" | "LQ" | "WQ";
  title?: string;
  chapter_id?: number | null;
  chapter_num?: string | null;
  chapter_title?: string | null;
  line_count?: number;
  conversation_count?: number;
  subtitle_count?: number;
  redacted_line_count?: number;
}

export interface QuestTagResponse {
  channel?: "BETA" | "REL";
  tag: string;
  locale: "CHS" | "EN";
  quests?: QuestTagQuest[];
}

export interface QuestTagSummary {
  tag: string;
  quest_count: number;
  line_count?: number;
  quest_families?: ("AQ" | "EQ" | "IQ" | "LQ" | "WQ")[];
}

export interface RemovedExcelField {
  kind: "removed";
  field: string;
  text_key: string;
  text: string;
  secondary?: UnchangedExcelFieldSecondary | AddedExcelFieldSecondary | RemovedExcelFieldSecondary | ModifiedExcelFieldSecondary | null;
}

export interface RemovedExcelFieldSecondary {
  kind: "removed";
  text: string;
}

export interface ResolvedSpeakerVariant {
  name: string;
  line_count: number;
}

export interface RubyAnnotation {
  offset: number;
  text: string;
  kind?: "D" | "S" | null;
}

export interface RubyHighlight {
  ruby_index: number;
  spans: HighlightSpan[];
}

export interface SearchHit {
  doc_id: number;
  locale: "CHS" | "EN";
  text_source: "Readable" | "Subtitle" | "TextMap";
  text: string;
  rubies: RubyAnnotation[];
  score: number;
  value_first_seen: string;
  in_latest_rel: boolean;
  in_latest_beta: boolean;
  total_key_count: number;
  keys: HydratedKey[];
  text_highlights?: HighlightSpan[];
  ruby_highlights?: RubyHighlight[];
  change?: AddedChange | ModifiedChange | null;
}

export interface SearchResponse {
  query: FuzzyQuery | ExactQuery | null;
  locale: "CHS" | "EN";
  secondary_locale?: "CHS" | "EN" | null;
  channel: "BETA" | "REL";
  include_history: boolean;
  changelog: "added" | "all" | "modified" | null;
  sort: "alpha_asc" | "alpha_desc" | "length_asc" | "length_desc" | "newest" | "oldest" | "relevance";
  limit: number | null;
  offset: number;
  key_limit: number | null;
  total: number;
  hits: SearchHit[];
}

export interface SecondaryText {
  doc_id: number;
  text: string;
  rubies: RubyAnnotation[];
  version_spans: string;
  pair_first_seen: string;
  readable_title?: string | null;
  change?: AddedChange | ModifiedChange | null;
}

export interface SpeakerAutocompleteResponse {
  items: SpeakerSummary[];
}

export interface SpeakerLineCount {
  name: string;
  line_count: number;
  is_metadata_fallback?: boolean;
}

export interface SpeakerSummary {
  name: string;
  talk_role_types?: string[];
  talk_role_ids?: number[];
  line_count?: number;
  override_line_count?: number;
  title_line_count?: number;
}

export interface SubquestSecondary {
  desc?: string;
  step_desc?: string;
}

export interface SubquestView {
  subquest_id: number;
  quest_id: number;
  sub_order: number;
  desc?: string;
  step_desc?: string;
  conversations?: ConversationView[];
  subtitles?: SubtitleView[];
  secondary?: SubquestSecondary | null;
}

export interface SubtitleSecondary {
  doc_id?: number | null;
  text?: string;
  change?: AddedChange | ModifiedChange | null;
}

export interface SubtitleView {
  cutscene_id: number;
  subquest_id?: number | null;
  text_key: string;
  doc_id?: number | null;
  text?: string;
  secondary?: SubtitleSecondary | null;
  change?: AddedChange | ModifiedChange | null;
}

export interface TextSearchPageProps {
  bundle: BundleInfo;
  supported_locales: ("CHS" | "EN")[];
  versions: VersionOption[];
  state: TextSearchQueryState;
  response: SearchResponse | null;
  error: string | null;
  active_container_label: string | null;
  max_exact_terms: number;
  max_query_chars: number;
  max_search_offset: number | null;
  max_doc_keys_offset: number | null;
}

export interface TextSearchQueryState {
  mode: "exact" | "fuzzy" | "key";
  channel: "BETA" | "REL";
  locale: "CHS" | "EN";
  secondary_locale: "CHS" | "EN" | null;
  q: string;
  operator: "and" | "or";
  exact: ExactTerm | ExactAnd | ExactOr | null;
  case_sensitive: boolean;
  key: string;
  include_history: boolean;
  changelog: "added" | "all" | "modified" | null;
  text_sources: ("Readable" | "Subtitle" | "TextMap")[];
  ref_kinds: ("dialogue" | "excel" | "none")[];
  first_seen_kind: "pair" | "value";
  first_seen_min: string | null;
  first_seen_max: string | null;
  speaker_name: string | null;
  talk_role_id: string | null;
  collection_id: string | null;
  chapter_id: number | null;
  activity_id: number | null;
  excel_filename: string | null;
  sort: "alpha_asc" | "alpha_desc" | "length_asc" | "length_desc" | "newest" | "oldest" | "relevance" | null;
  page: number;
  limit: number;
}

export interface UnchangedExcelField {
  kind: "unchanged";
  field: string;
  text_key: string;
  text: string;
  new_line?: number | null;
  secondary?: UnchangedExcelFieldSecondary | AddedExcelFieldSecondary | RemovedExcelFieldSecondary | ModifiedExcelFieldSecondary | null;
}

export interface UnchangedExcelFieldSecondary {
  kind: "unchanged";
  text: string;
}

export interface VersionOption {
  label: string;
  channel: "BETA" | "REL";
}
