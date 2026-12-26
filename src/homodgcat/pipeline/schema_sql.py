from __future__ import annotations

from homodgcat.bundle.models import unbounded_pool_collection_sql

_CH = "TEXT NOT NULL CHECK (channel IN ('REL', 'BETA'))"
_LOC = "INTEGER NOT NULL CHECK (locale IN (0, 1))"
_SRC = "INTEGER NOT NULL CHECK (text_source IN (0, 1, 2))"
_QFC = "CHECK (quest_family IN ('AQ', 'LQ', 'EQ', 'WQ', 'IQ'))"
_CKC = "CHECK (change_kind IN ('added', 'modified'))"
_TE, _JA, _TN = "TEXT NOT NULL DEFAULT ''", "TEXT NOT NULL DEFAULT '[]'", "TEXT NOT NULL"
_IN, _IZ, _PK = "INTEGER NOT NULL", "INTEGER NOT NULL DEFAULT 0", "INTEGER PRIMARY KEY"
_RBN, _RBZ = f"in_rel {_IN}, in_beta {_IN}", f"in_rel {_IZ}, in_beta {_IZ}"
_SNS = f"source_ns {_IN} CHECK (source_ns IN (0, 1))"
_FKD, _FKS = "REFERENCES distinct_texts(doc_id)", "REFERENCES speakers(speaker_id)"
_FKC = (
    "FOREIGN KEY (channel, collection_id) REFERENCES dialogue_collections(channel, collection_id)"
)
_FKQ = "FOREIGN KEY (channel, quest_id) REFERENCES quests(channel, quest_id)"
_FKA = "FOREIGN KEY (channel, activity_id) REFERENCES activities(channel, activity_id)"
_SK = (
    "source_kind TEXT NOT NULL CHECK (source_kind IN (\n"
    "        'talk', 'quest_dialog', 'global_dialog', 'reminder'))"
)
_NL, _WR = ",\n        ", ") WITHOUT ROWID"
_CC = f"channel {_CH}, collection_id {_TN}"
_DOC_PAIR = f"doc_id_chs INTEGER {_FKD}, doc_id_en INTEGER {_FKD}"
_PKC = "PRIMARY KEY (channel, collection_id"


def _zp(name: str) -> str:
    return f"{name}_rel {_IZ}, {name}_beta {_IZ}"


def _ep(name: str, suf: str = "") -> str:
    return f"{name}_chs{suf} {_TE}, {name}_en{suf} {_TE}"


def _bl(name: str, t: str) -> str:
    return f"{name}_chs {t}{_NL}{name}_en {t}"


_NAMES = f"name_chs {_TN}, name_en {_TN}, {_ep('name', '_norm')}"
_TITLES = f"{_ep('title')}, {_ep('title', '_norm')}"
_VARIANTS = f"override_variants_json {_TE}, title_variants_json {_TE}"
_EXCEL_METRICS = _NL.join(_zp(m) for m in ("line_count", "hash_count", "record_count", "byte_size"))
_SPK_JSONS = _NL.join(
    f"talk_role_{k}_{ch}_json {_JA}" for k in ("types", "ids") for ch in ("rel", "beta")
)
_SPK_COUNTS = _NL.join(_zp(m) for m in ("line_count", "override_line_count", "title_line_count"))
_CH_TEXTS = _NL.join(_ep(n, s) for n in ("image_title", "num") for s in ("", "_norm"))

TEXT_TABLES_DDL: tuple[str, ...] = (
    f"""CREATE TABLE versions (code {_PK}, label {_TN} UNIQUE,
        channel {_CH}, seq_idx {_IN} UNIQUE,
        has_textmap {_IN}, has_readable {_IN}, has_subtitle {_IN})""",
    f"""CREATE TABLE distinct_texts (doc_id {_PK}, locale {_LOC},
        text_source {_SRC}, text {_TN}, ruby_json {_TE},
        value_first_seen_code {_IN}, in_latest_rel {_IN},
        in_latest_beta {_IN}, has_rel {_IN})""",
    f"""CREATE TABLE version_spans (span_id {_PK},
        spans_rel {_TN}, spans_all {_TN}{_NL}UNIQUE (spans_rel, spans_all))""",
    f"""CREATE TABLE text_records (doc_id {_IN} {_FKD}, locale {_LOC},
        text_source {_SRC}, text_key {_TN}{_NL}pair_first_seen_code {_IN},
        span_id {_IN} REFERENCES version_spans(span_id),
        in_latest_rel {_IN}, in_latest_beta {_IN}, has_rel {_IN},
        {_zp("ref_kind")}{_NL}PRIMARY KEY (doc_id, text_key){_WR}""",
    f"""CREATE TABLE readable_titles (text_key {_TN}, locale {_LOC}, title_rel TEXT,
        title_beta TEXT, {_RBN}{_NL}PRIMARY KEY (text_key, locale){_WR}""",
    f"""CREATE TABLE excel_files (file_id {_PK}, filename {_TN} UNIQUE,
        filename_lower {_TE}, first_seen_code {_IZ}{_NL}{_RBN}{_NL}{_EXCEL_METRICS})""",
    f"""CREATE TABLE text_excel_refs (text_key {_TN},
        file_id {_IN} REFERENCES excel_files(file_id){_NL}{_RBN},
        first_line_rel {_IZ}, match_count_rel {_IZ},
        first_line_beta {_IZ}, match_count_beta {_IZ}{_NL}PRIMARY KEY (text_key, file_id){_WR}""",
    f"""CREATE TABLE excel_file_contents (file_id {_IN} REFERENCES excel_files(file_id),
        channel {_CH}, content_zstd BLOB NOT NULL, line_hashes_zstd BLOB NOT NULL,
        PRIMARY KEY (file_id, channel))""",
    f"""CREATE TABLE excel_changelogs (channel {_CH}, locale {_LOC}{_NL}filename {_TN},
        change_kind {_TN} {_CKC}{_NL}added_records {_IZ}, removed_records {_IZ},
        modified_records {_IZ}, diff_zstd BLOB NOT NULL DEFAULT X'',
        PRIMARY KEY (channel, locale, filename))""",
    f"""CREATE TABLE changelog_entries (channel {_CH}, locale {_LOC},
        text_source {_SRC}, text_key {_TN}{_NL}change_kind {_TN} {_CKC},
        old_doc_id INTEGER {_FKD}, new_doc_id {_IN} {_FKD}{_NL}diff_json {_TE},
        PRIMARY KEY (channel, locale, text_source, text_key){_WR}""",
)

DIALOGUE_TABLES_DDL: tuple[str, ...] = (
    f"""CREATE TABLE speakers (speaker_id {_PK}, {_NAMES},
        {_RBZ}{_NL}{_SPK_JSONS}{_NL}{_SPK_COUNTS}{_NL}UNIQUE (name_chs, name_en))""",
    f"""CREATE TABLE activities (channel {_CH}, activity_id {_IN},
        {_NAMES}, is_new {_IZ}{_NL}PRIMARY KEY (channel, activity_id){_WR}""",
    f"""CREATE TABLE chapters (channel {_CH}, chapter_id {_IN}{_NL}quest_family {_TN} {_QFC},
        chapter_style TEXT, group_id INTEGER{_NL}{_CH_TEXTS}{_NL}{_TITLES}, quest_count {_IN},
        conversation_count {_IN}, line_count {_IN}{_NL}redacted_line_count {_IZ}{_NL}is_new {_IZ},
        PRIMARY KEY (channel, chapter_id){_WR}""",
    f"""CREATE TABLE dialogue_collections ({_CC},
        kind {_TN} CHECK (kind IN ('quest', 'anecdote', 'activity_talk',
        'homeworld', 'gcg', 'role_combat', 'npc',
        'talk_type', 'global_dialog', 'reminder')), quest_family TEXT {_QFC},
        sort_order {_IN}, source_id INTEGER{_NL}{_TITLES}{_NL}{_ep("desc")},
        line_count {_IN}, conversation_count {_IN}{_NL}redacted_line_count {_IZ},
        voiced_line_count {_IZ}{_NL}{_PKC}){_WR}""",
    f"""CREATE TABLE activity_links (channel {_CH}, activity_id {_IN},
        target_kind {_TN} CHECK (target_kind IN ('chapter', 'quest', 'activity_talk')),
        target_id {_TN}{_NL}PRIMARY KEY (channel, activity_id, target_kind, target_id),
        {_FKA})
        WITHOUT ROWID""",
    f"""CREATE TABLE quests (channel {_CH}, quest_id {_IN},
        collection_id {_TN}, chapter_id INTEGER,
        chapter_seq_idx {_IZ}, series INTEGER, quest_tag TEXT,
        activity_id INTEGER{_NL}PRIMARY KEY (channel, quest_id){_NL}UNIQUE (channel, collection_id),
        {_FKC},
        FOREIGN KEY (channel, chapter_id) REFERENCES chapters(channel, chapter_id){_NL}{_FKA})
        WITHOUT ROWID""",
    f"""CREATE TABLE subquests (channel {_CH}, subquest_id {_IN},
        quest_id {_IN}, sub_order {_IN}{_NL}{_ep("desc")}{_NL}{_ep("step_desc")},
        PRIMARY KEY (channel, subquest_id){_NL}{_FKQ}{_WR}""",
    f"""CREATE TABLE quest_subtitles (channel {_CH}, quest_id {_IN}{_NL}subquest_id INTEGER,
        cutscene_id {_IN}, subtitle_key {_TN}, seq_idx {_IN}{_NL}{_DOC_PAIR},
        after_conv_seq_idx INTEGER{_NL}PRIMARY KEY (channel, quest_id, cutscene_id, subtitle_key),
        {_FKQ},
        FOREIGN KEY (channel, subquest_id) REFERENCES subquests(channel, subquest_id))
        WITHOUT ROWID""",
    f"""CREATE TABLE conversations (conversation_id {_PK}{_NL}conv_key {_TN},
        collection_id {_TN}{_NL}subquest_id INTEGER{_NL}{_SK},
        talk_id INTEGER, talk_type TEXT, seq_idx {_IN}{_NL}line_count {_IN}{_NL}{_RBZ},
        origin_kind TEXT CHECK (origin_kind IS NULL OR origin_kind IN (
        'narrator', 'quest_optional', 'quest_followup', 'npc_other', 'blossom', 'gift_set')),
        {_bl("origin_label", _TE)}{_NL}has_dialog_chains {_IZ}{_NL}conds_json {_TE})""",
    f"CREATE TABLE talk_role_types (talk_role_type_id {_PK}{_NL}name {_TN} UNIQUE)",
    f"""CREATE TABLE dialogue_lines (line_id {_PK},
        conversation_id {_IN} REFERENCES conversations(conversation_id),
        collection_id {_TN}, seq_idx {_IN}{_NL}dialog_node_id {_IN}, text_key {_TN}{_NL}{_DOC_PAIR},
        speaker_id INTEGER {_FKS}, override_speaker_id INTEGER {_FKS},
        title_speaker_id INTEGER {_FKS},
        talk_role_type_id INTEGER REFERENCES talk_role_types(talk_role_type_id),
        talk_role_id TEXT,
        is_choice {_IZ}, next_dialog_ids_json {_TE}{_NL}{_RBZ})""",
    f"""CREATE TABLE collection_speaker_counts (channel {_CH}{_NL}collection_id {_TN},
        speaker_id {_IN} {_FKS}, line_count {_IN}{_NL}voiced_line_count {_IZ},
        is_metadata_fallback {_IZ}{_NL}{_VARIANTS}{_NL}{_PKC}, speaker_id){_NL}{_FKC}{_WR}""",
    f"""CREATE TABLE dialogue_changelog_lines (channel {_CH},
        line_id {_IN} REFERENCES dialogue_lines(line_id),
        change_kind_chs TEXT CHECK (change_kind_chs IN ('added', 'modified')),
        change_kind_en TEXT CHECK (change_kind_en IN ('added', 'modified')),
        old_doc_id_chs INTEGER {_FKD}{_NL}old_doc_id_en INTEGER {_FKD},
        PRIMARY KEY (channel, line_id){_WR}""",
    f"""CREATE TABLE dialogue_changelog_collections (channel {_CH}{_NL}collection_id {_TN},
        is_new_collection {_IN}{_NL}{_bl("new_line_count", _IZ)},
        {_bl("modified_line_count", _IZ)}{_NL}redacted_line_count {_IZ},
        {_PKC}){_NL}{_FKC}{_WR}""",
    f"""CREATE TABLE dialogue_changelog_speakers (channel {_CH}{_NL}collection_id {_TN},
        speaker_id {_IN} {_FKS}{_NL}{_bl("new_line_count", _IZ)},
        {_bl("new_voiced_line_count", _IZ)}{_NL}{_bl("modified_line_count", _IZ)},
        is_metadata_fallback {_IZ}{_NL}{_VARIANTS}{_NL}{_PKC}, speaker_id){_NL}{_FKC}{_WR}""",
    f"""CREATE TABLE dialogue_voice_refs (
        {_SNS}{_NL}dialog_node_id {_IN}{_NL}take_idx {_IN}{_NL}source_file {_TN},
        gender {_IZ} CHECK (gender IN (0, 1, 2)){_NL}in_rel {_IZ}{_NL}in_beta {_IZ},
        PRIMARY KEY (source_ns, dialog_node_id, take_idx){_WR}""",
    f"""CREATE TABLE redacted_collection_voice_cues (
        channel {_CH}{_NL}collection_id {_TN}{_NL}seq_idx {_IN}{_NL}voice_dir {_TE},
        voice_token {_TE}{_NL}voiced_line_count {_IN}{_NL}sample_file {_TN},
        {_PKC}, seq_idx){_NL}{_FKC}{_WR}""",
    f"""CREATE TABLE redacted_talks (
        redacted_talk_id {_PK}{_NL}channel {_CH}{_NL}collection_id {_TN}{_NL}seq_idx {_IN},
        subquest_id INTEGER{_NL}{_SK}{_NL}talk_id INTEGER{_NL}line_count {_IN},
        voiced_line_count {_IZ}{_NL}has_unredacted_speakers {_IZ},
        metadata_speakers_chs_json {_TE}{_NL}metadata_speakers_en_json {_TE}{_NL}{_FKC})""",
    f"""CREATE TABLE redacted_lines (
        redacted_talk_id {_IN} REFERENCES redacted_talks(redacted_talk_id){_NL}seq_idx {_IN},
        {_SNS}{_NL}dialog_node_id {_IN}{_NL}text_key {_TN}{_NL}next_dialog_ids_json {_TE},
        {_bl("speaker", _TE)}{_NL}PRIMARY KEY (redacted_talk_id, seq_idx){_WR}""",
)

TABLES_DDL: tuple[str, ...] = (*TEXT_TABLES_DDL, *DIALOGUE_TABLES_DDL)

_CLE, _QST, _DL = (
    "ON changelog_entries (channel, locale,",
    "ON quests (channel,",
    "ON dialogue_lines (",
)
_DCB = "(channel, kind, quest_family, sort_order, collection_id)"
_PW = unbounded_pool_collection_sql()
_IDX_SPECS = (
    "text_records_cross_locale ON text_records (text_source, text_key, locale)",
    f"changelog_entries_group {_CLE} change_kind, new_doc_id, old_doc_id, text_key)",
    f"changelog_entries_old_doc {_CLE} old_doc_id, new_doc_id) WHERE old_doc_id IS NOT NULL",
    "excel_changelogs_list ON excel_changelogs (channel, locale, change_kind, filename)",
    f"dialogue_collections_browse ON dialogue_collections {_DCB}",
    "chapters_browse ON chapters (channel, quest_family, chapter_id)",
    "chapters_group ON chapters (channel, group_id, chapter_id) WHERE group_id IS NOT NULL",
    "activity_links_target ON activity_links (channel, target_kind, target_id)",
    f"quests_chapter {_QST} chapter_id, chapter_seq_idx, quest_id) WHERE chapter_id IS NOT NULL",
    f"quests_series {_QST} series, quest_id) WHERE series IS NOT NULL",
    f"quests_tag {_QST} quest_tag, quest_id) WHERE quest_tag IS NOT NULL",
    "subquests_quest ON subquests (channel, quest_id, sub_order, subquest_id)",
    "quest_subtitles_key ON quest_subtitles (channel, subtitle_key)",
    "quest_subtitles_quest ON quest_subtitles (channel, quest_id, seq_idx)",
    "conversations_collection ON conversations (collection_id, seq_idx, in_rel, in_beta)",
    f"dialogue_lines_conversation {_DL}conversation_id, seq_idx)",
    f"dialogue_lines_text_key {_DL}text_key, in_rel, in_beta)",
    f"dialogue_lines_pool_node {_DL}collection_id, dialog_node_id, in_rel, in_beta) WHERE {_PW}",
    "redacted_talks_collection ON redacted_talks (channel, collection_id, seq_idx)",
)
INDEXES_DDL: tuple[str, ...] = (
    *(f"CREATE INDEX idx_{s}" for s in _IDX_SPECS),
    *(
        f"CREATE UNIQUE INDEX idx_conversations_key_{s} ON conversations (conv_key) "
        f"WHERE in_{s} = 1"
        for s in ("rel", "beta")
    ),
)
