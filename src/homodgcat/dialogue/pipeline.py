from __future__ import annotations

import gc
import sqlite3
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import msgspec

from homodgcat.bundle.models import CODE_TO_LOCALE
from homodgcat.config.models import SubstitutionTable
from homodgcat.core.codec import decode_msgpack, encode_msgpack
from homodgcat.core.logging import spawn_executor
from homodgcat.core.resources import resolve_build_concurrency
from homodgcat.core.types import LOCALES, Channel, Locale
from homodgcat.core.version import parse_version
from homodgcat.dialogue import assembler as asm
from homodgcat.dialogue import dedup_link as dl
from homodgcat.dialogue import extractors as ex
from homodgcat.dialogue import models as dm
from homodgcat.dialogue import voice as dv
from homodgcat.schemas.helpers import list_binoutput_group_files, snapshot_has_dialogue_sources
from homodgcat.schemas.loader import resolve_field_mapping
from homodgcat.schemas.models import BINOUTPUT_TALK_GROUP, FieldMapping
from homodgcat.sources import timeline as tl
from homodgcat.sources.base import DIALOGUE_TREE_PATHS, SnapshotReader
from homodgcat.sources.git_reader import GitRepoSession
from homodgcat.text.extractors import extract_textmap
from homodgcat.text.metadata import extract_manual_textmap_for_snapshot
from homodgcat.text.normalize import normalize_text

type SchemasInput = Path | str | Mapping[int, FieldMapping] | Mapping[str, FieldMapping]

_PRIMARY_TREES: tuple[str, ...] = ("TextMap", "ExcelBinOutput", "Subtitle")
_MIN_PARALLEL_TALKS = 500
_TALK_SHARDS = 3
_STRIP_LEAD_CHARS = frozenset("{<#\\\r\n\t \u00a0\ufeff\u200b\u200c\u200d\u2060")


class _WorkerSpec(msgspec.Struct, frozen=True):
    spec: tl.SnapshotReaderSpec
    version_label: str
    field_mapping: FieldMapping


class _TalkShardPayload(msgspec.Struct, frozen=True):
    latest_talks: tuple[dm.RawTalk, ...]
    prev_talks: tuple[dm.RawTalk, ...] = ()
    prev_reuse_idxs: tuple[int, ...] = ()
    latest_inactive_ids: tuple[int, ...] = ()
    latest_inactive_paths: tuple[str, ...] = ()


class _OtherPayload(msgspec.Struct, frozen=True):
    latest_other: ex.RawNonOrdinaryBinOutput
    latest_voice_entries: tuple[dm.DialogueVoiceEntry, ...] = ()
    prev_other: ex.RawNonOrdinaryBinOutput | None = None
    prev_excel: ex.RawExcelTables | None = None
    prev_quest_reuse: tuple[int, ...] = ()
    prev_codex_reuse: tuple[int, ...] = ()
    prev_story_reuse: tuple[int, ...] = ()
    prev_cutscene_reuse: tuple[int, ...] = ()


@dataclass(slots=True, frozen=True)
class _Side:
    primary: SnapshotReader
    dialogue: SnapshotReader
    version_label: str
    field_mapping: FieldMapping
    git: _WorkerSpec | None


@dataclass(slots=True, frozen=True)
class _StageOptions:
    substitutions: SubstitutionTable
    preassemble: bool = False
    max_workers: int | None = None


def read_channel_doc_ids(
    conn: sqlite3.Connection,
    channel: Channel,
    text_source: int,
) -> dict[Locale, dict[str, int]]:
    flag_col = "in_latest_beta" if channel == "BETA" else "in_latest_rel"
    doc_ids: dict[Locale, dict[str, int]] = {"CHS": {}, "EN": {}}
    for locale_raw, text_key, doc_id in conn.execute(
        "SELECT locale, text_key, doc_id FROM text_records "
        f"WHERE text_source = ? AND {flag_col} = 1",
        (text_source,),
    ):
        if (locale := CODE_TO_LOCALE.get(int(locale_raw))) is not None:
            doc_ids[locale][str(text_key)] = int(doc_id)
    return doc_ids


def _resolve_doc_ids(
    *,
    textmap_doc_ids: Mapping[Locale, Mapping[str, int]] | None,
    latest_rel_textmap_doc_ids: Mapping[Locale, Mapping[str, int]] | None,
    doc_chs: Mapping[str, int] | None,
    doc_en: Mapping[str, int] | None,
    caller: str,
) -> tuple[Mapping[str, int], Mapping[str, int]]:
    source_map = textmap_doc_ids if textmap_doc_ids is not None else latest_rel_textmap_doc_ids
    if source_map is not None:
        doc_chs = source_map["CHS"] if doc_chs is None else doc_chs
        doc_en = source_map["EN"] if doc_en is None else doc_en
    if doc_chs is None or doc_en is None:
        raise ValueError(
            f"{caller} requires textmap_doc_ids, or both doc_id_by_key_chs and doc_id_by_key_en"
        )
    return doc_chs, doc_en


def _load_latest_textmaps(
    latest: _Side,
) -> tuple[Mapping[str, str], Mapping[str, str], dict[str, str], dict[str, str]]:
    raw_textmaps = {
        locale: extract_textmap(latest.primary, locale, version_label=latest.version_label)
        for locale in LOCALES
    }
    manual_textmaps = extract_manual_textmap_for_snapshot(
        latest.primary, latest.field_mapping, raw_textmaps
    )
    return (
        raw_textmaps["CHS"],
        raw_textmaps["EN"],
        manual_textmaps["CHS"],
        manual_textmaps["EN"],
    )


def _collect_metadata_hashes(raw: dm.RawDialogueSnapshot) -> set[int]:
    return {
        text_hash
        for text_hash in (
            *(npc.name_hash for npc in raw.npcs.values()),
            *(avatar.name_hash for avatar in raw.avatars.values()),
            *(
                hash_val
                for suite in raw.furniture_suites.values()
                for hash_val in (suite.name_hash, suite.desc_hash)
            ),
            *(
                hash_val
                for furn in raw.homeworld_furniture.values()
                for hash_val in (furn.name_hash, furn.desc_hash)
            ),
            *(gadget.name_hash for gadget in raw.gadgets.values()),
            *(activity.name_hash for activity in raw.activities.values()),
            *(reminder.speaker_hash for reminder in raw.reminders),
            *(
                hash_val
                for quest in raw.quests.values()
                for hash_val in (quest.title_hash, quest.desc_hash)
            ),
            *(
                hash_val
                for chapter in raw.chapters.values()
                for hash_val in (chapter.title_hash, chapter.num_hash, chapter.image_title_hash)
            ),
            *(
                hash_val
                for anecdote in raw.anecdotes.values()
                for hash_val in (anecdote.title_hash, anecdote.desc_hash)
            ),
            *(
                hash_val
                for quest_binoutput in raw.quest_binoutputs.values()
                for subquest in quest_binoutput.subquests
                for hash_val in (subquest.desc_hash, subquest.step_desc_hash)
            ),
            *(
                hash_val
                for node in dm.iter_raw_dialog_nodes(raw)
                for hash_val in (node.role_name_hash, node.title_hash)
            ),
        )
        if text_hash
    }


def _has_valid_text(
    raw_value: str | None,
    locale: Locale,
    manual_textmap: Mapping[str, str],
    substitutions: SubstitutionTable | None,
) -> bool:
    if not raw_value:
        return False
    first_char = raw_value[0]
    return (first_char not in _STRIP_LEAD_CHARS and not first_char.isspace()) or (
        normalize_text(
            raw_value, locale=locale, manual_textmap=manual_textmap, substitutions=substitutions
        )
        is not None
    )


def _partition_hashes(
    raw: dm.RawDialogueSnapshot,
    raw_chs: Mapping[str, str],
    raw_en: Mapping[str, str],
    manual_chs: Mapping[str, str],
    manual_en: Mapping[str, str],
    substitutions: SubstitutionTable | None,
) -> tuple[set[int], tuple[str, ...]]:
    valid: set[int] = set()
    missing: list[str] = []
    get_chs = raw_chs.get
    get_en = raw_en.get
    for text_hash in set(dm.iter_raw_content_hashes(raw)):
        key = str(text_hash)
        if _has_valid_text(get_chs(key), "CHS", manual_chs, substitutions) or _has_valid_text(
            get_en(key), "EN", manual_en, substitutions
        ):
            valid.add(text_hash)
        else:
            missing.append(key)
    return valid, tuple(missing)


def snapshot_to_dialogue_spec(snapshot: tl.Snapshot) -> dm.DialogueSnapshotSpec | None:
    if (spec := tl.reader_to_spec(snapshot.primary_reader)) is None:
        return None
    return dm.DialogueSnapshotSpec(
        reader_kind=spec.kind,
        path=spec.path,
        commit_sha=spec.commit_sha,
        version_label=snapshot.version.label,
    )


def _shard_paths(paths: Sequence[str], shard_count: int) -> list[list[str]]:
    buckets: list[list[str]] = [[] for _ in range(shard_count)]
    for path in paths:
        buckets[zlib.crc32(path.encode("utf-8")) % shard_count].append(path)
    return buckets


def _open_pair(
    spec: tl.SnapshotReaderSpec, sessions: dict[str, GitRepoSession]
) -> tuple[SnapshotReader, SnapshotReader]:
    primary = tl.open_reader_from_spec(spec, sessions, tree_paths=_PRIMARY_TREES)
    return primary, tl.narrow_reader(primary, DIALOGUE_TREE_PATHS)


def _voice_index_to_entries(voice_index: dv.VoiceIndex) -> tuple[dm.DialogueVoiceEntry, ...]:
    return tuple(
        dm.DialogueVoiceEntry(
            source_ns=source_ns,
            dialog_node_id=node_id,
            refs=tuple(
                dm.DialogueVoiceRefRecord(source_file=ref.source_file, gender=ref.gender)
                for ref in refs
            ),
        )
        for (source_ns, node_id), refs in sorted(voice_index.items())
        if refs
    )


def _voice_entries_to_index(entries: Sequence[dm.DialogueVoiceEntry]) -> dv.VoiceIndex:
    return {
        (entry.source_ns, entry.dialog_node_id): tuple(
            dv.VoiceRef(source_file=ref.source_file, gender=ref.gender) for ref in entry.refs
        )
        for entry in entries
    }


def _worker_talks_shard(
    latest: _WorkerSpec,
    latest_paths: Sequence[str],
    previous: _WorkerSpec | None = None,
    previous_paths: Sequence[str] = (),
) -> bytes:
    cache = ex.DialogueBlobCache()
    with tl.git_sessions() as sessions:
        latest_talks, latest_inactive_ids, latest_inactive_paths = (
            ex.extract_ordinary_talks_with_inactive(
                _open_pair(latest.spec, sessions)[1],
                latest.field_mapping,
                latest_paths,
                version_label=latest.version_label,
                blob_cache=cache,
            )
        )
        prev_reuse: list[int] = []
        prev_extra: list[dm.RawTalk] = []
        if previous is not None:
            latest_index = {
                (talk.talk_id, talk.source_path, talk.talk_type, id(talk.dialog_list)): idx
                for idx, talk in enumerate(latest_talks)
            }
            for prev_talk in ex.extract_ordinary_talks_subset(
                _open_pair(previous.spec, sessions)[1],
                previous.field_mapping,
                previous_paths,
                version_label=previous.version_label,
                blob_cache=cache,
            ):
                key = (
                    prev_talk.talk_id,
                    prev_talk.source_path,
                    prev_talk.talk_type,
                    id(prev_talk.dialog_list),
                )
                if key in latest_index:
                    prev_reuse.append(latest_index[key])
                else:
                    prev_extra.append(prev_talk)
        return encode_msgpack(
            _TalkShardPayload(
                latest_talks,
                tuple(prev_extra),
                tuple(prev_reuse),
                tuple(sorted(latest_inactive_ids)),
                tuple(sorted(latest_inactive_paths)),
            )
        )


def _worker_other(
    latest: _WorkerSpec,
    previous: _WorkerSpec | None = None,
) -> bytes:
    cache = ex.DialogueBlobCache()
    with tl.git_sessions() as sessions:
        latest_dialogue = _open_pair(latest.spec, sessions)[1]
        latest_other = ex.extract_non_ordinary_binoutput(
            latest_dialogue,
            latest.field_mapping,
            version_label=latest.version_label,
            blob_cache=cache,
        )
        latest_voice_entries = _voice_index_to_entries(
            dv.extract_voice_index(latest_dialogue, latest.field_mapping, blob_cache=cache)
        )
        prev_other: ex.RawNonOrdinaryBinOutput | None = None
        prev_excel: ex.RawExcelTables | None = None
        prev_quest_reuse: list[int] = []
        prev_codex_reuse: list[int] = []
        prev_story_reuse: list[int] = []
        prev_cutscene_reuse: list[int] = []
        if previous is not None:
            prev_primary, prev_dialogue = _open_pair(previous.spec, sessions)
            raw_prev_other = ex.extract_non_ordinary_binoutput(
                prev_dialogue,
                previous.field_mapping,
                version_label=previous.version_label,
                blob_cache=cache,
            )
            prev_quest_reuse = [
                quest_id
                for quest_id, quest_bin in raw_prev_other.quest_binoutputs.items()
                if latest_other.quest_binoutputs.get(quest_id) is quest_bin
            ]
            prev_unique_quests = {
                quest_id: quest_bin
                for quest_id, quest_bin in raw_prev_other.quest_binoutputs.items()
                if latest_other.quest_binoutputs.get(quest_id) is not quest_bin
            }
            prev_codex_reuse = [
                quest_id
                for quest_id, codex_q in raw_prev_other.codex_quests.items()
                if latest_other.codex_quests.get(quest_id) is codex_q
            ]
            prev_unique_codex = {
                quest_id: codex_q
                for quest_id, codex_q in raw_prev_other.codex_quests.items()
                if latest_other.codex_quests.get(quest_id) is not codex_q
            }
            prev_story_reuse = [
                quest_id
                for quest_id, story_q in raw_prev_other.story_quest_data.items()
                if latest_other.story_quest_data.get(quest_id) is story_q
            ]
            prev_unique_story = {
                quest_id: story_q
                for quest_id, story_q in raw_prev_other.story_quest_data.items()
                if latest_other.story_quest_data.get(quest_id) is not story_q
            }
            prev_cutscene_reuse = [
                cs_id
                for cs_id, cfg in raw_prev_other.cutscenes.items()
                if latest_other.cutscenes.get(cs_id) is cfg
            ]
            prev_unique_cutscenes = {
                cs_id: cfg
                for cs_id, cfg in raw_prev_other.cutscenes.items()
                if latest_other.cutscenes.get(cs_id) is not cfg
            }
            prev_other = msgspec.structs.replace(
                raw_prev_other,
                quest_binoutputs=prev_unique_quests,
                codex_quests=prev_unique_codex,
                story_quest_data=prev_unique_story,
                cutscenes=prev_unique_cutscenes,
            )
            prev_excel = ex.extract_excel_tables(
                prev_primary,
                previous.field_mapping,
                version_label=previous.version_label,
                include_speaker_tables=False,
                blob_cache=cache,
                for_baseline=True,
            )
    return encode_msgpack(
        _OtherPayload(
            latest_other,
            latest_voice_entries,
            prev_other,
            prev_excel,
            tuple(prev_quest_reuse),
            tuple(prev_codex_reuse),
            tuple(prev_story_reuse),
            tuple(prev_cutscene_reuse),
        )
    )


def _extract_raw_pair_parallel(
    latest: _Side,
    previous: _Side | None,
    max_workers: int,
) -> tuple[
    dm.RawDialogueSnapshot,
    dm.RawDialogueSnapshot | None,
    Mapping[str, str],
    Mapping[str, str],
    dict[str, str],
    dict[str, str],
    dv.VoiceIndex,
]:
    assert latest.git is not None
    shard_count = min(_TALK_SHARDS, max(1, max_workers - 1))

    def _shards(side: _Side | None) -> list[list[str]]:
        if side is None:
            return [[] for _ in range(shard_count)]
        return _shard_paths(
            list_binoutput_group_files(side.dialogue, BINOUTPUT_TALK_GROUP), shard_count
        )

    latest_shards = _shards(latest)
    prev_shards = _shards(previous)
    prev_git = previous.git if previous is not None else None
    pool = spawn_executor(min(max_workers, shard_count + 1))
    failed = False
    try:
        shard_futures = [
            pool.submit(
                _worker_talks_shard, latest.git, latest_shards[idx], prev_git, prev_shards[idx]
            )
            for idx in range(shard_count)
        ]
        other_future = pool.submit(_worker_other, latest.git, prev_git)
        raw_chs, raw_en, manual_chs, manual_en = _load_latest_textmaps(latest)
        latest_excel = ex.extract_excel_tables(
            latest.primary,
            latest.field_mapping,
            version_label=latest.version_label,
            include_speaker_tables=True,
        )
        latest_talks: list[dm.RawTalk] = []
        prev_talks: list[dm.RawTalk] = []
        latest_inactive_ids: set[int] = set()
        latest_inactive_paths: set[str] = set()
        for future in shard_futures:
            shard_payload = decode_msgpack(future.result(), _TalkShardPayload)
            latest_talks.extend(shard_payload.latest_talks)
            prev_talks.extend(
                shard_payload.latest_talks[idx] for idx in shard_payload.prev_reuse_idxs
            )
            prev_talks.extend(shard_payload.prev_talks)
            latest_inactive_ids.update(shard_payload.latest_inactive_ids)
            latest_inactive_paths.update(shard_payload.latest_inactive_paths)
        other_payload = decode_msgpack(other_future.result(), _OtherPayload)
    except BaseException:
        failed = True
        raise
    finally:
        pool.shutdown(wait=not failed, cancel_futures=failed)

    raw_latest = ex.assemble_raw_dialogue_snapshot(
        latest.version_label,
        latest_excel,
        tuple(latest_talks),
        other_payload.latest_other,
        inactive_talk_ids=latest_inactive_ids,
        inactive_talk_paths=latest_inactive_paths,
    )
    if ia_infos := ex.extract_interaction_infos(
        latest.dialogue,
        latest.field_mapping,
        raw_latest,
        version_label=latest.version_label,
    ):
        raw_latest = msgspec.structs.replace(raw_latest, interaction_infos=ia_infos)
    latest_voice_index = _voice_entries_to_index(other_payload.latest_voice_entries)
    raw_prev: dm.RawDialogueSnapshot | None = None
    if previous is not None:
        assert other_payload.prev_excel is not None and other_payload.prev_other is not None
        prev_quest_binoutputs = {
            **other_payload.prev_other.quest_binoutputs,
            **{
                quest_id: other_payload.latest_other.quest_binoutputs[quest_id]
                for quest_id in other_payload.prev_quest_reuse
            },
        }
        prev_codex_quests = {
            **other_payload.prev_other.codex_quests,
            **{
                quest_id: other_payload.latest_other.codex_quests[quest_id]
                for quest_id in other_payload.prev_codex_reuse
            },
        }
        prev_story_data = {
            **other_payload.prev_other.story_quest_data,
            **{
                quest_id: other_payload.latest_other.story_quest_data[quest_id]
                for quest_id in other_payload.prev_story_reuse
            },
        }
        prev_cutscenes = {
            **other_payload.prev_other.cutscenes,
            **{
                cs_id: other_payload.latest_other.cutscenes[cs_id]
                for cs_id in other_payload.prev_cutscene_reuse
            },
        }
        raw_prev = ex.assemble_raw_dialogue_snapshot(
            previous.version_label,
            other_payload.prev_excel,
            tuple(prev_talks),
            msgspec.structs.replace(
                other_payload.prev_other,
                quest_binoutputs=prev_quest_binoutputs,
                codex_quests=prev_codex_quests,
                story_quest_data=prev_story_data,
                cutscenes=prev_cutscenes,
            ),
        )
    return raw_latest, raw_prev, raw_chs, raw_en, manual_chs, manual_en, latest_voice_index


def _prev_valid_hashes(
    previous: _Side, raw_prev: dm.RawDialogueSnapshot, substitutions: SubstitutionTable | None
) -> set[int]:
    prev_chs = extract_textmap(previous.primary, "CHS", version_label=previous.version_label)
    prev_manual_chs = extract_manual_textmap_for_snapshot(
        previous.primary, previous.field_mapping, {"CHS": prev_chs}
    )["CHS"]
    get_chs = prev_chs.get
    valid: set[int] = set()
    remaining: list[int] = []
    for text_hash in set(dm.iter_raw_content_hashes(raw_prev)):
        if _has_valid_text(get_chs(str(text_hash)), "CHS", prev_manual_chs, substitutions):
            valid.add(text_hash)
        else:
            remaining.append(text_hash)
    del prev_chs, prev_manual_chs
    if remaining:
        prev_en = extract_textmap(previous.primary, "EN", version_label=previous.version_label)
        get_en = prev_en.get
        prev_manual_en: dict[str, str] | None = None
        for text_hash in remaining:
            if not (value := get_en(str(text_hash))):
                continue
            if value[0] not in _STRIP_LEAD_CHARS and not value[0].isspace():
                valid.add(text_hash)
            else:
                if prev_manual_en is None:
                    prev_manual_en = extract_manual_textmap_for_snapshot(
                        previous.primary, previous.field_mapping, {"EN": prev_en}
                    )["EN"]
                if normalize_text(
                    value, locale="EN", manual_textmap=prev_manual_en, substitutions=substitutions
                ):
                    valid.add(text_hash)
    return valid


def _extract_raw_pair(
    latest: _Side,
    previous: _Side | None,
    workers: int,
    blob_cache: ex.DialogueBlobCache,
) -> tuple[
    dm.RawDialogueSnapshot,
    dm.RawDialogueSnapshot | None,
    Mapping[str, str],
    Mapping[str, str],
    dict[str, str],
    dict[str, str],
    dv.VoiceIndex,
]:
    can_parallel = (
        workers > 1
        and latest.git is not None
        and (previous is None or previous.git is not None)
        and len(list_binoutput_group_files(latest.dialogue, BINOUTPUT_TALK_GROUP))
        >= _MIN_PARALLEL_TALKS
    )
    if can_parallel:
        return _extract_raw_pair_parallel(latest, previous, workers)

    def _extract_side(
        side: _Side, include_speaker_tables: bool, *, include_interaction_orders: bool
    ) -> dm.RawDialogueSnapshot:
        return ex.extract_raw_dialogue_snapshot(
            side.primary,
            side.dialogue,
            side.field_mapping,
            version_label=side.version_label,
            include_speaker_tables=include_speaker_tables,
            include_interaction_orders=include_interaction_orders,
            blob_cache=blob_cache,
        )

    raw_latest = _extract_side(latest, True, include_interaction_orders=True)
    latest_voice_index = dv.extract_voice_index(
        latest.dialogue, latest.field_mapping, blob_cache=blob_cache
    )
    raw_chs, raw_en, manual_chs, manual_en = _load_latest_textmaps(latest)
    raw_prev = (
        _extract_side(previous, True, include_interaction_orders=False)
        if previous is not None
        else None
    )
    return raw_latest, raw_prev, raw_chs, raw_en, manual_chs, manual_en, latest_voice_index


def _build_channel_extraction_state(
    raw_latest: dm.RawDialogueSnapshot,
    *,
    raw_chs: Mapping[str, str],
    raw_en: Mapping[str, str],
    manual_chs: dict[str, str],
    manual_en: dict[str, str],
    prev_baseline: dm.DialogueBaselineSnapshot | None,
    beta_provenance: dm.BetaProvenance | None,
    voice_entries: tuple[dm.DialogueVoiceEntry, ...],
    options: _StageOptions,
    need_valid_hashes: bool = False,
) -> tuple[dm.DialogueExtractionState, set[int]]:
    metadata_keys = [str(text_hash) for text_hash in _collect_metadata_hashes(raw_latest)]
    filtered_chs = {key: value for key in metadata_keys if (value := raw_chs.get(key)) is not None}
    filtered_en = {key: value for key in metadata_keys if (value := raw_en.get(key)) is not None}
    valid_hashes, missing_keys = (
        _partition_hashes(raw_latest, raw_chs, raw_en, manual_chs, manual_en, options.substitutions)
        if options.preassemble or need_valid_hashes
        else (set[int](), ())
    )
    prebuilt: dm.DialogueBuildResult | None = None
    if options.preassemble:
        valid_subtitle_keys = {
            key for cfg in raw_latest.cutscene_subtitles.values() for key in cfg.subtitle_keys
        }
        gc.collect()
        prebuilt = asm.build_preassembled_dialogue_snapshot(
            raw_latest,
            valid_text_hashes=valid_hashes,
            valid_subtitle_keys=valid_subtitle_keys,
            raw_textmap_chs=filtered_chs,
            raw_textmap_en=filtered_en,
            manual_textmap_chs=manual_chs,
            manual_textmap_en=manual_en,
            substitutions=options.substitutions,
            previous_baseline=prev_baseline,
            beta_provenance=beta_provenance,
            voice_entries=voice_entries,
        )
    return (
        dm.DialogueExtractionState(
            raw_latest=raw_latest,
            raw_textmap_chs=filtered_chs,
            raw_textmap_en=filtered_en,
            manual_textmap_chs=manual_chs,
            manual_textmap_en=manual_en,
            previous_baseline=prev_baseline,
            beta_provenance=beta_provenance,
            voice_entries=voice_entries,
            prebuilt_result=prebuilt,
            preassembled_missing_keys=missing_keys,
        ),
        valid_hashes,
    )


def _extract_all_stages_impl(
    *,
    rel_latest: _Side | None,
    rel_previous: _Side | None,
    beta_latest: _Side | None,
    options: _StageOptions,
) -> dict[Channel, dm.DialogueExtractionState]:
    if options.max_workers is not None and options.max_workers < 1:
        raise ValueError("max_workers must be >= 1")
    workers = (
        resolve_build_concurrency().dialogue_workers
        if options.max_workers is None
        else options.max_workers
    )
    blob_cache = ex.DialogueBlobCache()
    stages: dict[Channel, dm.DialogueExtractionState] = {}
    rel_raw_latest: dm.RawDialogueSnapshot | None = None
    latest_rel_baseline: dm.DialogueBaselineSnapshot | None = None
    rel_voice_index: dv.VoiceIndex = {}

    if rel_latest is not None:
        (
            rel_raw_latest,
            rel_raw_prev,
            raw_chs,
            raw_en,
            manual_chs,
            manual_en,
            rel_voice_index,
        ) = _extract_raw_pair(rel_latest, rel_previous, workers, blob_cache)
        rel_prev_baseline: dm.DialogueBaselineSnapshot | None = None
        if rel_previous is not None and rel_raw_prev is not None:
            rel_prev_baseline = dl.build_dialogue_baseline(
                rel_raw_prev,
                valid_text_hashes=_prev_valid_hashes(
                    rel_previous, rel_raw_prev, options.substitutions
                ),
            )
        del rel_raw_prev
        need_rel_valid = beta_latest is not None
        rel_state, rel_valid_hashes = _build_channel_extraction_state(
            rel_raw_latest,
            raw_chs=raw_chs,
            raw_en=raw_en,
            manual_chs=manual_chs,
            manual_en=manual_en,
            prev_baseline=rel_prev_baseline,
            beta_provenance=None,
            voice_entries=_voice_index_to_entries(rel_voice_index),
            options=options,
            need_valid_hashes=need_rel_valid,
        )
        del raw_chs, raw_en
        stages["REL"] = rel_state
        if need_rel_valid:
            latest_rel_baseline = dl.build_dialogue_baseline(
                rel_raw_latest, valid_text_hashes=rel_valid_hashes
            )
        del rel_valid_hashes

    if beta_latest is not None:
        (
            beta_raw_unmerged,
            _,
            raw_chs,
            raw_en,
            manual_chs,
            manual_en,
            beta_voice_index,
        ) = _extract_raw_pair(beta_latest, None, workers, blob_cache)
        merged_latest = dl.merge_rel_and_beta_raw_dialogue(rel_raw_latest, beta_raw_unmerged)
        del beta_raw_unmerged
        merged_voice_index = dv.merge_voice_indexes(rel_voice_index, beta_voice_index)
        beta_state, _ = _build_channel_extraction_state(
            merged_latest.raw,
            raw_chs=raw_chs,
            raw_en=raw_en,
            manual_chs=manual_chs,
            manual_en=manual_en,
            prev_baseline=latest_rel_baseline,
            beta_provenance=merged_latest.provenance,
            voice_entries=_voice_index_to_entries(merged_voice_index),
            options=options,
        )
        del raw_chs, raw_en
        stages["BETA"] = beta_state

    return stages


def _side_from_snapshot(snapshot: tl.Snapshot, schemas: SchemasInput) -> _Side:
    field_mapping = resolve_field_mapping(schemas, snapshot.version)
    spec = tl.reader_to_spec(snapshot.primary_reader)
    git = (
        _WorkerSpec(spec, snapshot.version.label, field_mapping)
        if spec is not None and spec.kind == "git"
        else None
    )
    return _Side(
        snapshot.primary_reader,
        snapshot.open_dialogue_reader(),
        snapshot.version.label,
        field_mapping,
        git,
    )


def _side_from_spec(
    spec: dm.DialogueSnapshotSpec, schemas: SchemasInput, sessions: dict[str, GitRepoSession]
) -> _Side:
    field_mapping = resolve_field_mapping(schemas, parse_version(spec.version_label))
    reader_spec = tl.SnapshotReaderSpec(spec.reader_kind, spec.path, spec.commit_sha)
    primary, dialogue = _open_pair(reader_spec, sessions)
    git = (
        _WorkerSpec(reader_spec, spec.version_label, field_mapping)
        if spec.reader_kind == "git"
        else None
    )
    return _Side(primary, dialogue, spec.version_label, field_mapping, git)


def resolve_dialogue_channel_specs(
    timeline: tl.SnapshotTimeline,
) -> dm.MultiChannelDialogueSpecs:
    rel_has_dlg = snapshot_has_dialogue_sources(timeline.latest_rel)
    rel_latest = snapshot_to_dialogue_spec(timeline.latest_rel) if rel_has_dlg else None
    rel_previous = (
        snapshot_to_dialogue_spec(timeline.previous_rel)
        if rel_has_dlg
        and timeline.previous_rel is not None
        and snapshot_has_dialogue_sources(timeline.previous_rel)
        else None
    )
    beta_has_dlg = timeline.latest_beta is not None and snapshot_has_dialogue_sources(
        timeline.latest_beta
    )
    beta_latest = (
        snapshot_to_dialogue_spec(timeline.latest_beta)
        if beta_has_dlg and timeline.latest_beta is not None
        else None
    )
    return dm.MultiChannelDialogueSpecs(
        rel_latest=rel_latest,
        rel_previous=rel_previous,
        beta_latest=beta_latest,
    )


def extract_all_dialogue_stages(
    timeline: tl.SnapshotTimeline,
    *,
    schemas: SchemasInput,
    substitutions: SubstitutionTable,
    preassemble: bool = False,
    max_workers: int | None = None,
) -> dict[Channel, dm.DialogueExtractionState]:
    options = _StageOptions(substitutions, preassemble, max_workers)
    rel_has_dlg = snapshot_has_dialogue_sources(timeline.latest_rel)
    rel_latest = _side_from_snapshot(timeline.latest_rel, schemas) if rel_has_dlg else None
    rel_previous = (
        _side_from_snapshot(timeline.previous_rel, schemas)
        if rel_has_dlg
        and timeline.previous_rel is not None
        and snapshot_has_dialogue_sources(timeline.previous_rel)
        else None
    )
    beta_has_dlg = timeline.latest_beta is not None and snapshot_has_dialogue_sources(
        timeline.latest_beta
    )
    beta_latest = (
        _side_from_snapshot(timeline.latest_beta, schemas)
        if beta_has_dlg and timeline.latest_beta is not None
        else None
    )
    return _extract_all_stages_impl(
        rel_latest=rel_latest,
        rel_previous=rel_previous,
        beta_latest=beta_latest,
        options=options,
    )


def extract_all_dialogue_stages_from_specs(
    specs: dm.MultiChannelDialogueSpecs,
    *,
    schemas: SchemasInput,
    substitutions: SubstitutionTable,
    preassemble: bool = False,
    max_workers: int | None = None,
) -> dict[Channel, dm.DialogueExtractionState]:
    options = _StageOptions(substitutions, preassemble, max_workers)
    with tl.git_sessions() as sessions:
        return _extract_all_stages_impl(
            rel_latest=(
                _side_from_spec(specs.rel_latest, schemas, sessions)
                if specs.rel_latest is not None
                else None
            ),
            rel_previous=(
                _side_from_spec(specs.rel_previous, schemas, sessions)
                if specs.rel_previous is not None
                else None
            ),
            beta_latest=(
                _side_from_spec(specs.beta_latest, schemas, sessions)
                if specs.beta_latest is not None
                else None
            ),
            options=options,
        )


def extract_dialogue_stage(
    timeline: tl.SnapshotTimeline,
    *,
    schemas: SchemasInput,
    substitutions: SubstitutionTable,
    preassemble: bool = False,
    max_workers: int | None = None,
) -> dm.DialogueExtractionState:
    options = _StageOptions(substitutions, preassemble, max_workers)
    return _extract_all_stages_impl(
        rel_latest=_side_from_snapshot(timeline.latest_rel, schemas),
        rel_previous=(
            _side_from_snapshot(timeline.previous_rel, schemas) if timeline.previous_rel else None
        ),
        beta_latest=None,
        options=options,
    )["REL"]


def extract_dialogue_stage_from_specs(
    latest_rel_spec: dm.DialogueSnapshotSpec,
    previous_rel_spec: dm.DialogueSnapshotSpec | None,
    *,
    schemas: SchemasInput,
    substitutions: SubstitutionTable,
    preassemble: bool = False,
    max_workers: int | None = None,
) -> dm.DialogueExtractionState:
    return extract_all_dialogue_stages_from_specs(
        dm.MultiChannelDialogueSpecs(
            rel_latest=latest_rel_spec,
            rel_previous=previous_rel_spec,
        ),
        schemas=schemas,
        substitutions=substitutions,
        preassemble=preassemble,
        max_workers=max_workers,
    )["REL"]


def assemble_dialogue_stage(
    state: dm.DialogueExtractionState,
    *,
    substitutions: SubstitutionTable,
    textmap_doc_ids: Mapping[Locale, Mapping[str, int]] | None = None,
    subtitle_doc_ids: Mapping[Locale, Mapping[str, int]] | None = None,
    baseline_textmap_doc_ids: Mapping[Locale, Mapping[str, int]] | None = None,
    latest_rel_textmap_doc_ids: Mapping[Locale, Mapping[str, int]] | None = None,
    latest_rel_subtitle_doc_ids: Mapping[Locale, Mapping[str, int]] | None = None,
    doc_id_by_key_chs: Mapping[str, int] | None = None,
    doc_id_by_key_en: Mapping[str, int] | None = None,
    subtitle_doc_id_by_key_chs: Mapping[str, int] | None = None,
    subtitle_doc_id_by_key_en: Mapping[str, int] | None = None,
    baseline_doc_id_by_key_chs: Mapping[str, int] | None = None,
    baseline_doc_id_by_key_en: Mapping[str, int] | None = None,
) -> dm.DialogueBuildResult:
    doc_chs, doc_en = _resolve_doc_ids(
        textmap_doc_ids=textmap_doc_ids,
        latest_rel_textmap_doc_ids=latest_rel_textmap_doc_ids,
        doc_chs=doc_id_by_key_chs,
        doc_en=doc_id_by_key_en,
        caller="assemble_dialogue_stage",
    )
    sub_map = subtitle_doc_ids if subtitle_doc_ids is not None else latest_rel_subtitle_doc_ids
    if sub_map is not None:
        sub_chs = (
            sub_map["CHS"] if subtitle_doc_id_by_key_chs is None else subtitle_doc_id_by_key_chs
        )
        sub_en = sub_map["EN"] if subtitle_doc_id_by_key_en is None else subtitle_doc_id_by_key_en
    else:
        sub_chs = subtitle_doc_id_by_key_chs or {}
        sub_en = subtitle_doc_id_by_key_en or {}
    base_chs = (
        baseline_doc_id_by_key_chs
        if baseline_doc_id_by_key_chs is not None
        else (baseline_textmap_doc_ids["CHS"] if baseline_textmap_doc_ids is not None else None)
    )
    base_en = (
        baseline_doc_id_by_key_en
        if baseline_doc_id_by_key_en is not None
        else (baseline_textmap_doc_ids["EN"] if baseline_textmap_doc_ids is not None else None)
    )
    prev_baseline = state.previous_baseline

    if state.prebuilt_result is not None:
        patched = asm.patch_preassembled_dialogue_result(
            state.prebuilt_result,
            missing_keys=state.preassembled_missing_keys,
            doc_id_by_key_chs=doc_chs,
            doc_id_by_key_en=doc_en,
            subtitle_doc_id_by_key_chs=sub_chs,
            subtitle_doc_id_by_key_en=sub_en,
            previous_baseline=prev_baseline,
            baseline_doc_id_by_key_chs=base_chs,
            baseline_doc_id_by_key_en=base_en,
        )
        if patched is not None:
            return patched

    return asm.build_dialogue_snapshot(
        state.raw_latest,
        doc_id_by_key_chs=doc_chs,
        doc_id_by_key_en=doc_en,
        subtitle_doc_id_by_key_chs=sub_chs,
        subtitle_doc_id_by_key_en=sub_en,
        raw_textmap_chs=state.raw_textmap_chs,
        raw_textmap_en=state.raw_textmap_en,
        manual_textmap_chs=state.manual_textmap_chs,
        manual_textmap_en=state.manual_textmap_en,
        substitutions=substitutions,
        previous_baseline=prev_baseline,
        baseline_doc_id_by_key_chs=base_chs,
        baseline_doc_id_by_key_en=base_en,
        beta_provenance=state.beta_provenance,
        voice_entries=state.voice_entries,
    )


def run_all_dialogue_pipelines(
    timeline: tl.SnapshotTimeline,
    *,
    schemas: SchemasInput,
    substitutions: SubstitutionTable,
    textmap_doc_ids_by_channel: Mapping[Channel, Mapping[Locale, Mapping[str, int]]],
    subtitle_doc_ids_by_channel: Mapping[Channel, Mapping[Locale, Mapping[str, int]]] | None = None,
    previous_rel_textmap_doc_ids: Mapping[Locale, Mapping[str, int]] | None = None,
    max_workers: int | None = None,
) -> dict[Channel, dm.DialogueBuildResult]:
    stages = extract_all_dialogue_stages(
        timeline,
        schemas=schemas,
        substitutions=substitutions,
        max_workers=max_workers,
    )
    results: dict[Channel, dm.DialogueBuildResult] = {}
    for channel, state in stages.items():
        if (tm_doc_ids := textmap_doc_ids_by_channel.get(channel)) is None:
            raise ValueError(f"Missing textmap_doc_ids for active dialogue channel {channel!r}")
        sub_doc_ids = (
            subtitle_doc_ids_by_channel.get(channel)
            if subtitle_doc_ids_by_channel is not None
            else None
        )
        baseline_tm_doc_ids = (
            previous_rel_textmap_doc_ids
            if channel == "REL"
            else textmap_doc_ids_by_channel.get("REL")
        )
        results[channel] = assemble_dialogue_stage(
            state,
            substitutions=substitutions,
            textmap_doc_ids=tm_doc_ids,
            subtitle_doc_ids=sub_doc_ids,
            baseline_textmap_doc_ids=baseline_tm_doc_ids,
        )
    return results


def run_dialogue_pipeline(
    timeline: tl.SnapshotTimeline,
    *,
    schemas: SchemasInput,
    substitutions: SubstitutionTable,
    latest_rel_textmap_doc_ids: Mapping[Locale, Mapping[str, int]] | None = None,
    latest_rel_subtitle_doc_ids: Mapping[Locale, Mapping[str, int]] | None = None,
    previous_rel_textmap_doc_ids: Mapping[Locale, Mapping[str, int]] | None = None,
    doc_id_by_key_chs: Mapping[str, int] | None = None,
    doc_id_by_key_en: Mapping[str, int] | None = None,
    subtitle_doc_id_by_key_chs: Mapping[str, int] | None = None,
    subtitle_doc_id_by_key_en: Mapping[str, int] | None = None,
    max_workers: int | None = None,
) -> dm.DialogueBuildResult:
    doc_chs, doc_en = _resolve_doc_ids(
        textmap_doc_ids=None,
        latest_rel_textmap_doc_ids=latest_rel_textmap_doc_ids,
        doc_chs=doc_id_by_key_chs,
        doc_en=doc_id_by_key_en,
        caller="run_dialogue_pipeline",
    )
    state = extract_dialogue_stage(
        timeline,
        schemas=schemas,
        substitutions=substitutions,
        max_workers=max_workers,
    )
    return assemble_dialogue_stage(
        state,
        substitutions=substitutions,
        latest_rel_subtitle_doc_ids=latest_rel_subtitle_doc_ids,
        baseline_textmap_doc_ids=previous_rel_textmap_doc_ids,
        doc_id_by_key_chs=doc_chs,
        doc_id_by_key_en=doc_en,
        subtitle_doc_id_by_key_chs=subtitle_doc_id_by_key_chs,
        subtitle_doc_id_by_key_en=subtitle_doc_id_by_key_en,
    )
