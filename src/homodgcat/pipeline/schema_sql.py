from __future__ import annotations

from homodgcat.bundle.models import unbounded_pool_collection_sql

_CH = "TEXT NOT NULL CHECK (channel IN ('REL', 'BETA'))"
_LOC = "INTEGER NOT NULL CHECK (locale IN (0, 1))"
_SRC = "INTEGER NOT NULL CHECK (text_source IN (0, 1, 2))"
_QF = "TEXT CHECK (quest_family IN ('AQ', 'LQ', 'EQ', 'WQ', 'IQ'))"
_TE = "TEXT NOT NULL DEFAULT ''"
_JA = "TEXT NOT NULL DEFAULT '[]'"
_IN = "INTEGER NOT NULL"
_IZ = "INTEGER NOT NULL DEFAULT 0"
_RBN = f"in_rel {_IN}, in_beta {_IN}"
_RBZ = f"in_rel {_IZ}, in_beta {_IZ}"
_FKD = "REFERENCES distinct_texts(doc_id)"
_FKC = (
    "FOREIGN KEY (channel, collection_id) REFERENCES dialogue_collections(channel, collection_id)"
)
_FKS = "REFERENCES speakers(speaker_id)"
_SK = (
    "source_kind TEXT NOT NULL CHECK (source_kind IN (\n"
    "        'talk', 'quest_dialog', 'global_dialog', 'reminder'))"
)
_NL = ",\n        "


def _zp(name: str) -> str:
    return f"{name}_rel {_IZ}, {name}_beta {_IZ}"


def _ep(name: str, suf: str = "") -> str:
    return f"{name}_chs{suf} {_TE}, {name}_en{suf} {_TE}"


def _zbl(name: str) -> str:
    return f"{name}_chs {_IZ}{_NL}{name}_en {_IZ}"


def _ebl(name: str) -> str:
    return f"{name}_chs {_TE}{_NL}{name}_en {_TE}"


_NAMES = f"name_chs TEXT NOT NULL, name_en TEXT NOT NULL, {_ep('name', '_norm')}"
_TITLES = f"{_ep('title')}, {_ep('title', '_norm')}"
_VARIANTS = f"override_variants_json {_TE}, title_variants_json {_TE}"
_EXCEL_METRICS = _NL.join(_zp(m) for m in ("line_count", "hash_count", "record_count", "byte_size"))
_SPK_JSONS = _NL.join(
    f"talk_role_{k}_{ch}_json {_JA}" for k in ("types", "ids") for ch in ("rel", "beta")
)
_SPK_COUNTS = _NL.join(_zp(m) for m in ("line_count", "override_line_count", "title_line_count"))
_CH_TEXTS = _NL.join(_ep(n, s) for n in ("image_title", "num") for s in ("", "_norm"))

TEXT_TABLES_DDL: tuple[str, ...] = (
    f"""CREATE TABLE versions (code INTEGER PRIMARY KEY, label TEXT NOT NULL UNIQUE,
        channel {_CH}, seq_idx INTEGER NOT NULL UNIQUE,
        has_textmap {_IN}, has_readable {_IN}, has_subtitle {_IN})""",
    f"""CREATE TABLE distinct_texts (doc_id INTEGER PRIMARY KEY, locale {_LOC},
        text_source {_SRC}, text TEXT NOT NULL, ruby_json {_TE},
        value_first_seen_code {_IN}, in_latest_rel {_IN},
        in_latest_beta {_IN}, has_rel {_IN})""",
    """CREATE TABLE version_spans (span_id INTEGER PRIMARY KEY,
        spans_rel TEXT NOT NULL, spans_all TEXT NOT NULL,
        UNIQUE (spans_rel, spans_all))""",
    f"""CREATE TABLE text_records (doc_id {_IN} {_FKD}, locale {_LOC},
        text_source {_SRC}, text_key TEXT NOT NULL,
        pair_first_seen_code {_IN},
        span_id {_IN} REFERENCES version_spans(span_id),
        in_latest_rel {_IN}, in_latest_beta {_IN}, has_rel {_IN},
        {_zp("ref_kind")},
        PRIMARY KEY (doc_id, text_key)) WITHOUT ROWID""",
    f"""CREATE TABLE readable_titles (text_key TEXT NOT NULL, locale {_LOC}, title_rel TEXT,
        title_beta TEXT, {_RBN},
        PRIMARY KEY (text_key, locale)) WITHOUT ROWID""",
    f"""CREATE TABLE excel_files (file_id INTEGER PRIMARY KEY, filename TEXT NOT NULL UNIQUE,
        filename_lower {_TE}, first_seen_code {_IZ},
        {_RBN}{_NL}{_EXCEL_METRICS})""",
    f"""CREATE TABLE text_excel_refs (text_key TEXT NOT NULL,
        file_id {_IN} REFERENCES excel_files(file_id),
        {_RBN},
        first_line_rel {_IZ}, match_count_rel {_IZ},
        first_line_beta {_IZ}, match_count_beta {_IZ},
        PRIMARY KEY (text_key, file_id)) WITHOUT ROWID""",
    f"""CREATE TABLE excel_file_contents (file_id {_IN} REFERENCES excel_files(file_id),
        channel {_CH}, content_zstd BLOB NOT NULL, line_hashes_zstd BLOB NOT NULL,
        PRIMARY KEY (file_id, channel))""",
    f"""CREATE TABLE excel_changelogs (channel {_CH}, locale {_LOC},
        filename TEXT NOT NULL,
        change_kind TEXT NOT NULL CHECK (change_kind IN ('added', 'modified')),
        added_records {_IZ}, removed_records {_IZ},
        modified_records {_IZ}, diff_zstd BLOB NOT NULL DEFAULT X'',
        PRIMARY KEY (channel, locale, filename))""",
    f"""CREATE TABLE changelog_entries (channel {_CH}, locale {_LOC},
        text_source {_SRC}, text_key TEXT NOT NULL,
        change_kind TEXT NOT NULL CHECK (change_kind IN ('added', 'modified')),
        old_doc_id INTEGER {_FKD}, new_doc_id {_IN} {_FKD},
        diff_json {_TE},
        PRIMARY KEY (channel, locale, text_source, text_key)) WITHOUT ROWID""",
)

DIALOGUE_TABLES_DDL: tuple[str, ...] = (
    f"""CREATE TABLE speakers (speaker_id INTEGER PRIMARY KEY, {_NAMES},
        {_RBZ}{_NL}{_SPK_JSONS}{_NL}{_SPK_COUNTS},
        UNIQUE (name_chs, name_en))""",
    f"""CREATE TABLE activities (channel {_CH}, activity_id {_IN},
        {_NAMES}, is_new {_IZ},
        PRIMARY KEY (channel, activity_id)) WITHOUT ROWID""",
    f"""CREATE TABLE chapters (channel {_CH}, chapter_id {_IN},
        quest_family TEXT NOT NULL CHECK (quest_family IN ('AQ', 'LQ', 'EQ', 'WQ', 'IQ')),
        chapter_style TEXT, group_id INTEGER{_NL}{_CH_TEXTS},
        {_TITLES}, quest_count {_IN},
        conversation_count {_IN}, line_count {_IN}{_NL}redacted_line_count {_IZ}{_NL}is_new {_IZ},
        PRIMARY KEY (channel, chapter_id)) WITHOUT ROWID""",
    f"""CREATE TABLE dialogue_collections (channel {_CH}, collection_id TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('quest', 'anecdote', 'activity_talk',
        'homeworld', 'gcg', 'role_combat', 'npc',
        'talk_type', 'global_dialog', 'reminder')), quest_family {_QF},
        sort_order {_IN}, source_id INTEGER{_NL}{_TITLES}{_NL}{_ep("desc")},
        line_count {_IN}, conversation_count {_IN}{_NL}redacted_line_count {_IZ},
        voiced_line_count {_IZ},
        PRIMARY KEY (channel, collection_id)) WITHOUT ROWID""",
    f"""CREATE TABLE activity_links (channel {_CH}, activity_id {_IN},
        target_kind TEXT NOT NULL CHECK (target_kind IN ('chapter', 'quest', 'activity_talk')),
        target_id TEXT NOT NULL,
        PRIMARY KEY (channel, activity_id, target_kind, target_id),
        FOREIGN KEY (channel, activity_id) REFERENCES activities(channel, activity_id))
        WITHOUT ROWID""",
    f"""CREATE TABLE quests (channel {_CH}, quest_id {_IN},
        collection_id TEXT NOT NULL, chapter_id INTEGER,
        chapter_seq_idx {_IZ}, series INTEGER, quest_tag TEXT,
        activity_id INTEGER,
        PRIMARY KEY (channel, quest_id),
        UNIQUE (channel, collection_id),
        {_FKC},
        FOREIGN KEY (channel, chapter_id) REFERENCES chapters(channel, chapter_id),
        FOREIGN KEY (channel, activity_id) REFERENCES activities(channel, activity_id))
        WITHOUT ROWID""",
    f"""CREATE TABLE subquests (channel {_CH}, subquest_id {_IN},
        quest_id {_IN}, sub_order {_IN}{_NL}{_ep("desc")}{_NL}{_ep("step_desc")},
        PRIMARY KEY (channel, subquest_id),
        FOREIGN KEY (channel, quest_id) REFERENCES quests(channel, quest_id)) WITHOUT ROWID""",
    f"""CREATE TABLE quest_subtitles (channel {_CH}, quest_id {_IN},
        subquest_id INTEGER,
        cutscene_id {_IN}, subtitle_key TEXT NOT NULL, seq_idx {_IN},
        doc_id_chs INTEGER {_FKD}, doc_id_en INTEGER {_FKD},
        after_conv_seq_idx INTEGER,
        PRIMARY KEY (channel, quest_id, cutscene_id, subtitle_key),
        FOREIGN KEY (channel, quest_id) REFERENCES quests(channel, quest_id),
        FOREIGN KEY (channel, subquest_id) REFERENCES subquests(channel, subquest_id))
        WITHOUT ROWID""",
    (
        f"CREATE TABLE conversations (conversation_id INTEGER PRIMARY KEY"
        f"{_NL}conv_key TEXT NOT NULL{_NL}collection_id TEXT NOT NULL{_NL}subquest_id INTEGER"
        f"{_NL}{_SK},\n"
        f"        talk_id INTEGER, talk_type TEXT, seq_idx {_IN}{_NL}line_count {_IN}{_NL}{_RBZ},\n"
        "        origin_kind TEXT CHECK (origin_kind IS NULL OR origin_kind IN (\n"
        "        'narrator', 'quest_optional', 'quest_followup', 'npc_other', 'blossom', "
        f"'gift_set')){_NL}{_ebl('origin_label')}{_NL}has_dialog_chains {_IZ}{_NL}conds_json {_TE})"
    ),
    """CREATE TABLE talk_role_types (talk_role_type_id INTEGER PRIMARY KEY,
        name TEXT NOT NULL UNIQUE)""",
    f"""CREATE TABLE dialogue_lines (line_id INTEGER PRIMARY KEY,
        conversation_id {_IN} REFERENCES conversations(conversation_id),
        collection_id TEXT NOT NULL, seq_idx {_IN},
        dialog_node_id {_IN}, text_key TEXT NOT NULL,
        doc_id_chs INTEGER {_FKD}, doc_id_en INTEGER {_FKD},
        speaker_id INTEGER {_FKS}, override_speaker_id INTEGER {_FKS},
        title_speaker_id INTEGER {_FKS},
        talk_role_type_id INTEGER REFERENCES talk_role_types(talk_role_type_id),
        talk_role_id TEXT,
        is_choice {_IZ}, next_dialog_ids_json {_TE},
        {_RBZ})""",
    (
        f"CREATE TABLE collection_speaker_counts (channel {_CH},\n"
        f"        collection_id TEXT NOT NULL,\n"
        f"        speaker_id {_IN} {_FKS}, line_count {_IN}{_NL}voiced_line_count {_IZ}"
        f"{_NL}is_metadata_fallback {_IZ}{_NL}{_VARIANTS},\n"
        f"        PRIMARY KEY (channel, collection_id, speaker_id),\n"
        f"        {_FKC}) WITHOUT ROWID"
    ),
    f"""CREATE TABLE dialogue_changelog_lines (channel {_CH},
        line_id {_IN} REFERENCES dialogue_lines(line_id),
        change_kind_chs TEXT CHECK (change_kind_chs IN ('added', 'modified')),
        change_kind_en TEXT CHECK (change_kind_en IN ('added', 'modified')),
        old_doc_id_chs INTEGER {_FKD}{_NL}old_doc_id_en INTEGER {_FKD},
        PRIMARY KEY (channel, line_id)) WITHOUT ROWID""",
    (
        f"CREATE TABLE dialogue_changelog_collections (channel {_CH},\n"
        f"        collection_id TEXT NOT NULL{_NL}is_new_collection {_IN}"
        f"{_NL}{_zbl('new_line_count')}{_NL}{_zbl('modified_line_count')}"
        f"{_NL}redacted_line_count {_IZ},\n"
        f"        PRIMARY KEY (channel, collection_id),\n"
        f"        {_FKC}) WITHOUT ROWID"
    ),
    (
        f"CREATE TABLE dialogue_changelog_speakers (channel {_CH},\n"
        f"        collection_id TEXT NOT NULL,\n"
        f"        speaker_id {_IN} {_FKS}{_NL}{_zbl('new_line_count')}"
        f"{_NL}{_zbl('new_voiced_line_count')}{_NL}{_zbl('modified_line_count')}"
        f"{_NL}is_metadata_fallback {_IZ}{_NL}{_VARIANTS},\n"
        f"        PRIMARY KEY (channel, collection_id, speaker_id),\n"
        f"        {_FKC}) WITHOUT ROWID"
    ),
    (
        f"CREATE TABLE dialogue_voice_refs (\n"
        f"        source_ns {_IN} CHECK (source_ns IN (0, 1)){_NL}dialog_node_id {_IN}"
        f"{_NL}take_idx {_IN}{_NL}source_file TEXT NOT NULL"
        f"{_NL}gender {_IZ} CHECK (gender IN (0, 1, 2)){_NL}in_rel {_IZ}{_NL}in_beta {_IZ},\n"
        "        PRIMARY KEY (source_ns, dialog_node_id, take_idx)) WITHOUT ROWID"
    ),
    (
        f"CREATE TABLE redacted_collection_voice_cues (\n"
        f"        channel {_CH}{_NL}collection_id TEXT NOT NULL{_NL}seq_idx {_IN}"
        f"{_NL}voice_dir {_TE}{_NL}voice_token {_TE}{_NL}voiced_line_count {_IN}"
        f"{_NL}sample_file TEXT NOT NULL,\n"
        f"        PRIMARY KEY (channel, collection_id, seq_idx),\n"
        f"        {_FKC}) WITHOUT ROWID"
    ),
    (
        f"CREATE TABLE redacted_talks (\n"
        f"        redacted_talk_id INTEGER PRIMARY KEY{_NL}channel {_CH}"
        f"{_NL}collection_id TEXT NOT NULL{_NL}seq_idx {_IN}{_NL}subquest_id INTEGER{_NL}{_SK}"
        f"{_NL}talk_id INTEGER{_NL}line_count {_IN}{_NL}voiced_line_count {_IZ}"
        f"{_NL}has_unredacted_speakers {_IZ}{_NL}metadata_speakers_chs_json {_TE}"
        f"{_NL}metadata_speakers_en_json {_TE}{_NL}{_FKC})"
    ),
    (
        f"CREATE TABLE redacted_lines (\n"
        f"        redacted_talk_id {_IN} REFERENCES redacted_talks(redacted_talk_id)"
        f"{_NL}seq_idx {_IN}{_NL}source_ns {_IN} CHECK (source_ns IN (0, 1))"
        f"{_NL}dialog_node_id {_IN}{_NL}text_key TEXT NOT NULL{_NL}next_dialog_ids_json {_TE}"
        f"{_NL}{_ebl('speaker')},\n"
        "        PRIMARY KEY (redacted_talk_id, seq_idx)) WITHOUT ROWID"
    ),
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
            "chapters_group ON chapters (channel, group_id, chapter_id) WHERE group_id IS NOT NULL",
            "activity_links_target ON activity_links (channel, target_kind, target_id)",
            (
                "quests_chapter ON quests (channel, chapter_id, chapter_seq_idx, quest_id) "
                "WHERE chapter_id IS NOT NULL"
            ),
            "quests_series ON quests (channel, series, quest_id) WHERE series IS NOT NULL",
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
