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
_FK_COLLECTION = "REFERENCES dialogue_collections(collection_id)"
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
        change_kind TEXT NOT NULL CHECK (change_kind IN ('added', 'modified', 'removed')),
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
        talk_role_types_json TEXT NOT NULL DEFAULT '[]',
        talk_role_ids_json TEXT NOT NULL DEFAULT '[]', line_count {_INT_NOT_NULL},
        override_line_count {_INT_DEFAULT_ZERO}, title_line_count {_INT_DEFAULT_ZERO},
        UNIQUE (name_chs, name_en))""",
    f"CREATE TABLE activities (activity_id INTEGER PRIMARY KEY, {_NAME_SEARCH_COLS})",
    f"""CREATE TABLE chapters (chapter_id INTEGER PRIMARY KEY,
        quest_family TEXT NOT NULL CHECK (quest_family IN ('AQ', 'LQ', 'EQ', 'WQ', 'IQ')),
        chapter_style TEXT, group_id INTEGER,
        image_title_chs {_TEXT_EMPTY_COL}, image_title_en {_TEXT_EMPTY_COL},
        image_title_chs_norm {_TEXT_EMPTY_COL}, image_title_en_norm {_TEXT_EMPTY_COL},
        num_chs {_TEXT_EMPTY_COL}, num_en {_TEXT_EMPTY_COL},
        num_chs_norm {_TEXT_EMPTY_COL}, num_en_norm {_TEXT_EMPTY_COL},
        {_TITLE_SEARCH_COLS}, quest_count {_INT_NOT_NULL},
        conversation_count {_INT_NOT_NULL}, line_count {_INT_NOT_NULL})""",
    f"""CREATE TABLE dialogue_collections (collection_id TEXT PRIMARY KEY,
        kind TEXT NOT NULL CHECK (kind IN ('quest', 'anecdote', 'activity_talk',
        'talk_type', 'global_dialog', 'reminder')), quest_family {_QUEST_FAMILY_COL},
        sort_order {_INT_NOT_NULL}, source_id INTEGER,
        {_TITLE_SEARCH_COLS},
        desc_chs {_TEXT_EMPTY_COL}, desc_en {_TEXT_EMPTY_COL},
        line_count {_INT_NOT_NULL}, conversation_count {_INT_NOT_NULL}) WITHOUT ROWID""",
    f"""CREATE TABLE activity_links (activity_id {_INT_NOT_NULL} REFERENCES activities(activity_id),
        target_kind TEXT NOT NULL CHECK (target_kind IN ('chapter', 'quest', 'activity_talk')),
        target_id TEXT NOT NULL,
        PRIMARY KEY (activity_id, target_kind, target_id)) WITHOUT ROWID""",
    f"""CREATE TABLE quests (quest_id INTEGER PRIMARY KEY,
        collection_id TEXT NOT NULL UNIQUE {_FK_COLLECTION},
        chapter_id INTEGER REFERENCES chapters(chapter_id),
        chapter_seq_idx {_INT_DEFAULT_ZERO}, series INTEGER, quest_tag TEXT,
        activity_id INTEGER REFERENCES activities(activity_id))""",
    f"""CREATE TABLE subquests (subquest_id INTEGER PRIMARY KEY,
        quest_id {_INT_NOT_NULL} REFERENCES quests(quest_id), sub_order {_INT_NOT_NULL},
        desc_chs {_TEXT_EMPTY_COL}, desc_en {_TEXT_EMPTY_COL},
        step_desc_chs {_TEXT_EMPTY_COL}, step_desc_en {_TEXT_EMPTY_COL})""",
    f"""CREATE TABLE quest_subtitles (quest_id {_INT_NOT_NULL} REFERENCES quests(quest_id),
        subquest_id INTEGER REFERENCES subquests(subquest_id),
        cutscene_id {_INT_NOT_NULL}, subtitle_key TEXT NOT NULL, seq_idx {_INT_NOT_NULL},
        doc_id_chs INTEGER {_FK_DISTINCT_TEXT}, doc_id_en INTEGER {_FK_DISTINCT_TEXT},
        PRIMARY KEY (quest_id, cutscene_id, subtitle_key)) WITHOUT ROWID""",
    f"""CREATE TABLE conversations (conversation_id INTEGER PRIMARY KEY,
        conv_key TEXT NOT NULL UNIQUE,
        collection_id TEXT NOT NULL {_FK_COLLECTION},
        subquest_id INTEGER REFERENCES subquests(subquest_id),
        source_kind TEXT NOT NULL CHECK (source_kind IN (
        'talk', 'quest_dialog', 'global_dialog', 'reminder')),
        talk_id INTEGER, talk_type TEXT, seq_idx {_INT_NOT_NULL},
        line_count {_INT_NOT_NULL})""",
    """CREATE TABLE talk_role_types (talk_role_type_id INTEGER PRIMARY KEY,
        name TEXT NOT NULL UNIQUE)""",
    f"""CREATE TABLE dialogue_lines (line_id INTEGER PRIMARY KEY,
        conversation_id {_INT_NOT_NULL} REFERENCES conversations(conversation_id),
        collection_id TEXT NOT NULL {_FK_COLLECTION}, seq_idx {_INT_NOT_NULL},
        dialog_node_id {_INT_NOT_NULL}, text_key TEXT NOT NULL,
        doc_id_chs INTEGER {_FK_DISTINCT_TEXT}, doc_id_en INTEGER {_FK_DISTINCT_TEXT},
        speaker_id INTEGER {_FK_SPEAKER}, override_speaker_id INTEGER {_FK_SPEAKER},
        title_speaker_id INTEGER {_FK_SPEAKER},
        talk_role_type_id INTEGER REFERENCES talk_role_types(talk_role_type_id),
        talk_role_id TEXT,
        is_choice {_INT_DEFAULT_ZERO}, next_dialog_ids_json {_TEXT_EMPTY_COL})""",
    f"""CREATE TABLE collection_speaker_counts (collection_id TEXT NOT NULL {_FK_COLLECTION},
        speaker_id {_INT_NOT_NULL} {_FK_SPEAKER}, line_count {_INT_NOT_NULL},
        {_SPEAKER_VARIANT_COLS}, PRIMARY KEY (collection_id, speaker_id)) WITHOUT ROWID""",
    f"""CREATE TABLE dialogue_changelog_collections (
        collection_id TEXT PRIMARY KEY {_FK_COLLECTION},
        is_new_collection {_INT_NOT_NULL}, new_line_count {_INT_NOT_NULL},
        modified_line_count_chs {_INT_DEFAULT_ZERO},
        modified_line_count_en {_INT_DEFAULT_ZERO}) WITHOUT ROWID""",
    f"""CREATE TABLE dialogue_changelog_speakers (
        collection_id TEXT NOT NULL {_FK_COLLECTION},
        speaker_id {_INT_NOT_NULL} {_FK_SPEAKER}, new_line_count {_INT_NOT_NULL},
        modified_line_count_chs {_INT_DEFAULT_ZERO},
        modified_line_count_en {_INT_DEFAULT_ZERO}, {_SPEAKER_VARIANT_COLS},
        PRIMARY KEY (collection_id, speaker_id)) WITHOUT ROWID""",
)

TABLES_DDL: tuple[str, ...] = (*TEXT_TABLES_DDL, *DIALOGUE_TABLES_DDL)


INDEXES_DDL: tuple[str, ...] = tuple(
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
            "(kind, quest_family, sort_order, collection_id)"
        ),
        "chapters_browse ON chapters (quest_family, chapter_id)",
        "activity_links_target ON activity_links (target_kind, target_id)",
        (
            "quests_chapter ON quests (chapter_id, chapter_seq_idx, quest_id) "
            "WHERE chapter_id IS NOT NULL"
        ),
        "quests_tag ON quests (quest_tag, quest_id) WHERE quest_tag IS NOT NULL",
        "subquests_quest ON subquests (quest_id, sub_order, subquest_id)",
        "quest_subtitles_key ON quest_subtitles (subtitle_key)",
        "quest_subtitles_quest ON quest_subtitles (quest_id, seq_idx)",
        "conversations_collection ON conversations (collection_id, seq_idx)",
        "dialogue_lines_conversation ON dialogue_lines (conversation_id, seq_idx)",
        "dialogue_lines_text_key ON dialogue_lines (text_key)",
        (
            "dialogue_lines_pool_node ON dialogue_lines (collection_id, dialog_node_id) "
            f"WHERE {unbounded_pool_collection_sql()}"
        ),
    )
)
