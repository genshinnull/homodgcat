from __future__ import annotations

from homodgcat.bundle.models import unbounded_pool_collection_sql

_CHANNEL_COL = "TEXT NOT NULL CHECK (channel IN ('REL', 'BETA'))"
_LOCALE_COL = "INTEGER NOT NULL CHECK (locale IN (0, 1))"
_TEXT_SOURCE_COL = "INTEGER NOT NULL CHECK (text_source IN (0, 1, 2))"
_QUEST_FAMILY_COL = "TEXT CHECK (quest_family IN ('AQ', 'LQ', 'EQ', 'WQ', 'IQ'))"
_TEXT_EMPTY_COL = "TEXT NOT NULL DEFAULT ''"
_INT_NOT_NULL = "INTEGER NOT NULL"
_INT_DEFAULT_ZERO = "INTEGER NOT NULL DEFAULT 0"
_FK_DISTINCT_TEXT = "REFERENCES distinct_texts(doc_id)"
_FK_COLLECTION = (
    "FOREIGN KEY (channel, collection_id) REFERENCES dialogue_collections(channel, collection_id)"
)
_FK_SPEAKER = "REFERENCES speakers(speaker_id)"
_NAME_SEARCH_COLS = (
    f"name_chs TEXT NOT NULL, name_en TEXT NOT NULL, "
    f"name_chs_norm {_TEXT_EMPTY_COL}, name_en_norm {_TEXT_EMPTY_COL}"
)
_TITLE_SEARCH_COLS = (
    f"title_chs {_TEXT_EMPTY_COL}, title_en {_TEXT_EMPTY_COL}, "
    f"title_chs_norm {_TEXT_EMPTY_COL}, title_en_norm {_TEXT_EMPTY_COL}"
)
_SPEAKER_VARIANT_COLS = (
    f"override_variants_json {_TEXT_EMPTY_COL}, title_variants_json {_TEXT_EMPTY_COL}"
)

TEXT_TABLES_DDL: tuple[str, ...] = (
    f"""CREATE TABLE versions (code INTEGER PRIMARY KEY, label TEXT NOT NULL UNIQUE,
        channel {_CHANNEL_COL}, seq_idx INTEGER NOT NULL UNIQUE,
        has_textmap {_INT_NOT_NULL}, has_readable {_INT_NOT_NULL}, has_subtitle {_INT_NOT_NULL})""",
    f"""CREATE TABLE distinct_texts (doc_id INTEGER PRIMARY KEY, locale {_LOCALE_COL},
        text_source {_TEXT_SOURCE_COL}, text TEXT NOT NULL, ruby_json {_TEXT_EMPTY_COL},
        value_first_seen_code {_INT_NOT_NULL}, in_latest_rel {_INT_NOT_NULL},
        in_latest_beta {_INT_NOT_NULL}, has_rel {_INT_NOT_NULL})""",
    """CREATE TABLE version_spans (span_id INTEGER PRIMARY KEY,
        spans_rel TEXT NOT NULL, spans_all TEXT NOT NULL,
        UNIQUE (spans_rel, spans_all))""",
    f"""CREATE TABLE text_records (doc_id {_INT_NOT_NULL} {_FK_DISTINCT_TEXT}, locale {_LOCALE_COL},
        text_source {_TEXT_SOURCE_COL}, text_key TEXT NOT NULL,
        pair_first_seen_code {_INT_NOT_NULL},
        span_id {_INT_NOT_NULL} REFERENCES version_spans(span_id),
        in_latest_rel {_INT_NOT_NULL}, in_latest_beta {_INT_NOT_NULL}, has_rel {_INT_NOT_NULL},
        ref_kind_rel {_INT_DEFAULT_ZERO}, ref_kind_beta {_INT_DEFAULT_ZERO},
        PRIMARY KEY (doc_id, text_key)) WITHOUT ROWID""",
    f"""CREATE TABLE readable_titles (text_key TEXT NOT NULL, locale {_LOCALE_COL}, title_rel TEXT,
        title_beta TEXT, in_rel {_INT_NOT_NULL}, in_beta {_INT_NOT_NULL},
        PRIMARY KEY (text_key, locale)) WITHOUT ROWID""",
    f"""CREATE TABLE excel_files (file_id INTEGER PRIMARY KEY, filename TEXT NOT NULL UNIQUE,
        filename_lower {_TEXT_EMPTY_COL}, first_seen_code {_INT_DEFAULT_ZERO},
        in_rel {_INT_NOT_NULL}, in_beta {_INT_NOT_NULL},
        line_count_rel {_INT_DEFAULT_ZERO}, line_count_beta {_INT_DEFAULT_ZERO},
        hash_count_rel {_INT_DEFAULT_ZERO}, hash_count_beta {_INT_DEFAULT_ZERO},
        record_count_rel {_INT_DEFAULT_ZERO}, record_count_beta {_INT_DEFAULT_ZERO},
        byte_size_rel {_INT_DEFAULT_ZERO}, byte_size_beta {_INT_DEFAULT_ZERO})""",
    f"""CREATE TABLE text_excel_refs (text_key TEXT NOT NULL,
        file_id {_INT_NOT_NULL} REFERENCES excel_files(file_id),
        in_rel {_INT_NOT_NULL}, in_beta {_INT_NOT_NULL},
        first_line_rel {_INT_DEFAULT_ZERO}, match_count_rel {_INT_DEFAULT_ZERO},
        first_line_beta {_INT_DEFAULT_ZERO}, match_count_beta {_INT_DEFAULT_ZERO},
        PRIMARY KEY (text_key, file_id)) WITHOUT ROWID""",
    f"""CREATE TABLE excel_file_contents (file_id {_INT_NOT_NULL} REFERENCES excel_files(file_id),
        channel {_CHANNEL_COL}, content_zstd BLOB NOT NULL, line_hashes_zstd BLOB NOT NULL,
        PRIMARY KEY (file_id, channel))""",
    f"""CREATE TABLE excel_changelogs (channel {_CHANNEL_COL}, locale {_LOCALE_COL},
        filename TEXT NOT NULL,
        change_kind TEXT NOT NULL CHECK (change_kind IN ('added', 'modified')),
        added_records {_INT_DEFAULT_ZERO}, removed_records {_INT_DEFAULT_ZERO},
        modified_records {_INT_DEFAULT_ZERO}, diff_zstd BLOB NOT NULL DEFAULT X'',
        PRIMARY KEY (channel, locale, filename))""",
    f"""CREATE TABLE changelog_entries (channel {_CHANNEL_COL}, locale {_LOCALE_COL},
        text_source {_TEXT_SOURCE_COL}, text_key TEXT NOT NULL,
        change_kind TEXT NOT NULL CHECK (change_kind IN ('added', 'modified')),
        old_doc_id INTEGER {_FK_DISTINCT_TEXT}, new_doc_id {_INT_NOT_NULL} {_FK_DISTINCT_TEXT},
        diff_json {_TEXT_EMPTY_COL},
        PRIMARY KEY (channel, locale, text_source, text_key)) WITHOUT ROWID""",
)

DIALOGUE_TABLES_DDL: tuple[str, ...] = (
    f"""CREATE TABLE speakers (speaker_id INTEGER PRIMARY KEY, {_NAME_SEARCH_COLS},
        in_rel {_INT_DEFAULT_ZERO}, in_beta {_INT_DEFAULT_ZERO},
        talk_role_types_rel_json TEXT NOT NULL DEFAULT '[]',
        talk_role_types_beta_json TEXT NOT NULL DEFAULT '[]',
        talk_role_ids_rel_json TEXT NOT NULL DEFAULT '[]',
        talk_role_ids_beta_json TEXT NOT NULL DEFAULT '[]',
        line_count_rel {_INT_DEFAULT_ZERO}, line_count_beta {_INT_DEFAULT_ZERO},
        override_line_count_rel {_INT_DEFAULT_ZERO}, override_line_count_beta {_INT_DEFAULT_ZERO},
        title_line_count_rel {_INT_DEFAULT_ZERO}, title_line_count_beta {_INT_DEFAULT_ZERO},
        UNIQUE (name_chs, name_en))""",
    f"""CREATE TABLE activities (channel {_CHANNEL_COL}, activity_id {_INT_NOT_NULL},
        {_NAME_SEARCH_COLS}, is_new {_INT_DEFAULT_ZERO},
        PRIMARY KEY (channel, activity_id)) WITHOUT ROWID""",
    f"""CREATE TABLE chapters (channel {_CHANNEL_COL}, chapter_id {_INT_NOT_NULL},
        quest_family TEXT NOT NULL CHECK (quest_family IN ('AQ', 'LQ', 'EQ', 'WQ', 'IQ')),
        chapter_style TEXT, group_id INTEGER,
        image_title_chs {_TEXT_EMPTY_COL}, image_title_en {_TEXT_EMPTY_COL},
        image_title_chs_norm {_TEXT_EMPTY_COL}, image_title_en_norm {_TEXT_EMPTY_COL},
        num_chs {_TEXT_EMPTY_COL}, num_en {_TEXT_EMPTY_COL},
        num_chs_norm {_TEXT_EMPTY_COL}, num_en_norm {_TEXT_EMPTY_COL},
        {_TITLE_SEARCH_COLS}, quest_count {_INT_NOT_NULL},
        conversation_count {_INT_NOT_NULL}, line_count {_INT_NOT_NULL},
        redacted_line_count {_INT_DEFAULT_ZERO},
        is_new {_INT_DEFAULT_ZERO},
        PRIMARY KEY (channel, chapter_id)) WITHOUT ROWID""",
    f"""CREATE TABLE dialogue_collections (channel {_CHANNEL_COL}, collection_id TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('quest', 'anecdote', 'activity_talk',
        'homeworld', 'gcg', 'role_combat', 'npc',
        'talk_type', 'global_dialog', 'reminder')), quest_family {_QUEST_FAMILY_COL},
        sort_order {_INT_NOT_NULL}, source_id INTEGER,
        {_TITLE_SEARCH_COLS},
        desc_chs {_TEXT_EMPTY_COL}, desc_en {_TEXT_EMPTY_COL},
        line_count {_INT_NOT_NULL}, conversation_count {_INT_NOT_NULL},
        redacted_line_count {_INT_DEFAULT_ZERO},
        voiced_line_count {_INT_DEFAULT_ZERO},
        PRIMARY KEY (channel, collection_id)) WITHOUT ROWID""",
    f"""CREATE TABLE activity_links (channel {_CHANNEL_COL}, activity_id {_INT_NOT_NULL},
        target_kind TEXT NOT NULL CHECK (target_kind IN ('chapter', 'quest', 'activity_talk')),
        target_id TEXT NOT NULL,
        PRIMARY KEY (channel, activity_id, target_kind, target_id),
        FOREIGN KEY (channel, activity_id) REFERENCES activities(channel, activity_id))
        WITHOUT ROWID""",
    f"""CREATE TABLE quests (channel {_CHANNEL_COL}, quest_id {_INT_NOT_NULL},
        collection_id TEXT NOT NULL, chapter_id INTEGER,
        chapter_seq_idx {_INT_DEFAULT_ZERO}, series INTEGER, quest_tag TEXT,
        activity_id INTEGER,
        PRIMARY KEY (channel, quest_id),
        UNIQUE (channel, collection_id),
        {_FK_COLLECTION},
        FOREIGN KEY (channel, chapter_id) REFERENCES chapters(channel, chapter_id),
        FOREIGN KEY (channel, activity_id) REFERENCES activities(channel, activity_id))
        WITHOUT ROWID""",
    f"""CREATE TABLE subquests (channel {_CHANNEL_COL}, subquest_id {_INT_NOT_NULL},
        quest_id {_INT_NOT_NULL}, sub_order {_INT_NOT_NULL},
        desc_chs {_TEXT_EMPTY_COL}, desc_en {_TEXT_EMPTY_COL},
        step_desc_chs {_TEXT_EMPTY_COL}, step_desc_en {_TEXT_EMPTY_COL},
        PRIMARY KEY (channel, subquest_id),
        FOREIGN KEY (channel, quest_id) REFERENCES quests(channel, quest_id)) WITHOUT ROWID""",
    f"""CREATE TABLE quest_subtitles (channel {_CHANNEL_COL}, quest_id {_INT_NOT_NULL},
        subquest_id INTEGER,
        cutscene_id {_INT_NOT_NULL}, subtitle_key TEXT NOT NULL, seq_idx {_INT_NOT_NULL},
        doc_id_chs INTEGER {_FK_DISTINCT_TEXT}, doc_id_en INTEGER {_FK_DISTINCT_TEXT},
        after_conv_seq_idx INTEGER,
        PRIMARY KEY (channel, quest_id, cutscene_id, subtitle_key),
        FOREIGN KEY (channel, quest_id) REFERENCES quests(channel, quest_id),
        FOREIGN KEY (channel, subquest_id) REFERENCES subquests(channel, subquest_id))
        WITHOUT ROWID""",
    f"""CREATE TABLE conversations (conversation_id INTEGER PRIMARY KEY,
        conv_key TEXT NOT NULL,
        collection_id TEXT NOT NULL,
        subquest_id INTEGER,
        source_kind TEXT NOT NULL CHECK (source_kind IN (
        'talk', 'quest_dialog', 'global_dialog', 'reminder')),
        talk_id INTEGER, talk_type TEXT, seq_idx {_INT_NOT_NULL},
        line_count {_INT_NOT_NULL},
        in_rel {_INT_DEFAULT_ZERO}, in_beta {_INT_DEFAULT_ZERO},
        origin_kind TEXT CHECK (origin_kind IS NULL OR origin_kind IN (
        'narrator', 'quest_optional', 'quest_followup', 'npc_other', 'blossom', 'gift_set')),
        origin_label_chs {_TEXT_EMPTY_COL},
        origin_label_en {_TEXT_EMPTY_COL},
        has_dialog_chains {_INT_DEFAULT_ZERO},
        conds_json {_TEXT_EMPTY_COL})""",
    """CREATE TABLE talk_role_types (talk_role_type_id INTEGER PRIMARY KEY,
        name TEXT NOT NULL UNIQUE)""",
    f"""CREATE TABLE dialogue_lines (line_id INTEGER PRIMARY KEY,
        conversation_id {_INT_NOT_NULL} REFERENCES conversations(conversation_id),
        collection_id TEXT NOT NULL, seq_idx {_INT_NOT_NULL},
        dialog_node_id {_INT_NOT_NULL}, text_key TEXT NOT NULL,
        doc_id_chs INTEGER {_FK_DISTINCT_TEXT}, doc_id_en INTEGER {_FK_DISTINCT_TEXT},
        speaker_id INTEGER {_FK_SPEAKER}, override_speaker_id INTEGER {_FK_SPEAKER},
        title_speaker_id INTEGER {_FK_SPEAKER},
        talk_role_type_id INTEGER REFERENCES talk_role_types(talk_role_type_id),
        talk_role_id TEXT,
        is_choice {_INT_DEFAULT_ZERO}, next_dialog_ids_json {_TEXT_EMPTY_COL},
        in_rel {_INT_DEFAULT_ZERO}, in_beta {_INT_DEFAULT_ZERO})""",
    f"""CREATE TABLE collection_speaker_counts (channel {_CHANNEL_COL},
        collection_id TEXT NOT NULL,
        speaker_id {_INT_NOT_NULL} {_FK_SPEAKER}, line_count {_INT_NOT_NULL},
        voiced_line_count {_INT_DEFAULT_ZERO},
        is_metadata_fallback {_INT_DEFAULT_ZERO},
        {_SPEAKER_VARIANT_COLS},
        PRIMARY KEY (channel, collection_id, speaker_id),
        {_FK_COLLECTION}) WITHOUT ROWID""",
    f"""CREATE TABLE dialogue_changelog_lines (channel {_CHANNEL_COL},
        line_id {_INT_NOT_NULL} REFERENCES dialogue_lines(line_id),
        change_kind_chs TEXT CHECK (change_kind_chs IN ('added', 'modified')),
        change_kind_en TEXT CHECK (change_kind_en IN ('added', 'modified')),
        old_doc_id_chs INTEGER {_FK_DISTINCT_TEXT},
        old_doc_id_en INTEGER {_FK_DISTINCT_TEXT},
        PRIMARY KEY (channel, line_id)) WITHOUT ROWID""",
    f"""CREATE TABLE dialogue_changelog_collections (channel {_CHANNEL_COL},
        collection_id TEXT NOT NULL,
        is_new_collection {_INT_NOT_NULL},
        new_line_count_chs {_INT_DEFAULT_ZERO},
        new_line_count_en {_INT_DEFAULT_ZERO},
        modified_line_count_chs {_INT_DEFAULT_ZERO},
        modified_line_count_en {_INT_DEFAULT_ZERO},
        redacted_line_count {_INT_DEFAULT_ZERO},
        PRIMARY KEY (channel, collection_id),
        {_FK_COLLECTION}) WITHOUT ROWID""",
    f"""CREATE TABLE dialogue_changelog_speakers (channel {_CHANNEL_COL},
        collection_id TEXT NOT NULL,
        speaker_id {_INT_NOT_NULL} {_FK_SPEAKER},
        new_line_count_chs {_INT_DEFAULT_ZERO},
        new_line_count_en {_INT_DEFAULT_ZERO},
        new_voiced_line_count_chs {_INT_DEFAULT_ZERO},
        new_voiced_line_count_en {_INT_DEFAULT_ZERO},
        modified_line_count_chs {_INT_DEFAULT_ZERO},
        modified_line_count_en {_INT_DEFAULT_ZERO},
        is_metadata_fallback {_INT_DEFAULT_ZERO},
        {_SPEAKER_VARIANT_COLS},
        PRIMARY KEY (channel, collection_id, speaker_id),
        {_FK_COLLECTION}) WITHOUT ROWID""",
    f"""CREATE TABLE dialogue_voice_refs (
        source_ns {_INT_NOT_NULL} CHECK (source_ns IN (0, 1)),
        dialog_node_id {_INT_NOT_NULL},
        take_idx {_INT_NOT_NULL},
        source_file TEXT NOT NULL,
        gender {_INT_DEFAULT_ZERO} CHECK (gender IN (0, 1, 2)),
        in_rel {_INT_DEFAULT_ZERO},
        in_beta {_INT_DEFAULT_ZERO},
        PRIMARY KEY (source_ns, dialog_node_id, take_idx)) WITHOUT ROWID""",
    f"""CREATE TABLE redacted_collection_voice_cues (
        channel {_CHANNEL_COL},
        collection_id TEXT NOT NULL,
        seq_idx {_INT_NOT_NULL},
        voice_dir {_TEXT_EMPTY_COL},
        voice_token {_TEXT_EMPTY_COL},
        voiced_line_count {_INT_NOT_NULL},
        sample_file TEXT NOT NULL,
        PRIMARY KEY (channel, collection_id, seq_idx),
        {_FK_COLLECTION}) WITHOUT ROWID""",
    f"""CREATE TABLE redacted_talks (
        redacted_talk_id INTEGER PRIMARY KEY,
        channel {_CHANNEL_COL},
        collection_id TEXT NOT NULL,
        seq_idx {_INT_NOT_NULL},
        subquest_id INTEGER,
        source_kind TEXT NOT NULL CHECK (source_kind IN (
        'talk', 'quest_dialog', 'global_dialog', 'reminder')),
        talk_id INTEGER,
        line_count {_INT_NOT_NULL},
        voiced_line_count {_INT_DEFAULT_ZERO},
        has_unredacted_speakers {_INT_DEFAULT_ZERO},
        metadata_speakers_chs_json {_TEXT_EMPTY_COL},
        metadata_speakers_en_json {_TEXT_EMPTY_COL},
        {_FK_COLLECTION})""",
    f"""CREATE TABLE redacted_lines (
        redacted_talk_id {_INT_NOT_NULL} REFERENCES redacted_talks(redacted_talk_id),
        seq_idx {_INT_NOT_NULL},
        source_ns {_INT_NOT_NULL} CHECK (source_ns IN (0, 1)),
        dialog_node_id {_INT_NOT_NULL},
        text_key TEXT NOT NULL,
        next_dialog_ids_json {_TEXT_EMPTY_COL},
        speaker_chs {_TEXT_EMPTY_COL},
        speaker_en {_TEXT_EMPTY_COL},
        PRIMARY KEY (redacted_talk_id, seq_idx)) WITHOUT ROWID""",
)

TABLES_DDL: tuple[str, ...] = (*TEXT_TABLES_DDL, *DIALOGUE_TABLES_DDL)


INDEXES_DDL: tuple[str, ...] = (
    *(
        f"CREATE INDEX idx_{spec}"
        for spec in (
            "text_records_cross_locale ON text_records (text_source, text_key, locale)",
            (
                "changelog_entries_group ON changelog_entries "
                "(channel, locale, change_kind, new_doc_id, old_doc_id, text_key)"
            ),
            (
                "changelog_entries_old_doc ON changelog_entries "
                "(channel, locale, old_doc_id, new_doc_id) WHERE old_doc_id IS NOT NULL"
            ),
            "excel_changelogs_list ON excel_changelogs (channel, locale, change_kind, filename)",
            (
                "dialogue_collections_browse ON dialogue_collections "
                "(channel, kind, quest_family, sort_order, collection_id)"
            ),
            "chapters_browse ON chapters (channel, quest_family, chapter_id)",
            (
                "chapters_group ON chapters (channel, group_id, chapter_id) "
                "WHERE group_id IS NOT NULL"
            ),
            "activity_links_target ON activity_links (channel, target_kind, target_id)",
            (
                "quests_chapter ON quests (channel, chapter_id, chapter_seq_idx, quest_id) "
                "WHERE chapter_id IS NOT NULL"
            ),
            ("quests_series ON quests (channel, series, quest_id) WHERE series IS NOT NULL"),
            "quests_tag ON quests (channel, quest_tag, quest_id) WHERE quest_tag IS NOT NULL",
            "subquests_quest ON subquests (channel, quest_id, sub_order, subquest_id)",
            "quest_subtitles_key ON quest_subtitles (channel, subtitle_key)",
            "quest_subtitles_quest ON quest_subtitles (channel, quest_id, seq_idx)",
            "conversations_collection ON conversations (collection_id, seq_idx, in_rel, in_beta)",
            "dialogue_lines_conversation ON dialogue_lines (conversation_id, seq_idx)",
            "dialogue_lines_text_key ON dialogue_lines (text_key, in_rel, in_beta)",
            (
                "dialogue_lines_pool_node ON dialogue_lines "
                "(collection_id, dialog_node_id, in_rel, in_beta) "
                f"WHERE {unbounded_pool_collection_sql()}"
            ),
            "redacted_talks_collection ON redacted_talks (channel, collection_id, seq_idx)",
        )
    ),
    *(
        f"CREATE UNIQUE INDEX idx_{spec}"
        for spec in (
            "conversations_key_rel ON conversations (conv_key) WHERE in_rel = 1",
            "conversations_key_beta ON conversations (conv_key) WHERE in_beta = 1",
        )
    ),
)
