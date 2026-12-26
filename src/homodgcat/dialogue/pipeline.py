from __future__ import annotations

import contextlib
import gc
import operator
import re
import sqlite3
import tempfile
import zlib
from collections.abc import Generator, Mapping, Sequence
from concurrent.futures import Future, ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Self

import msgspec

from homodgcat.bundle.models import CODE_TO_LOCALE
from homodgcat.config.models import SubstitutionTable
from homodgcat.core.codec import decode_msgpack, dump_msgpack, encode_msgpack, load_msgpack
from homodgcat.core.logging import spawn_executor
from homodgcat.core.resources import resolve_build_concurrency
from homodgcat.core.types import UTF8_BOM_BYTES, Channel, Locale, is_ascii_int
from homodgcat.core.version import parse_version
from homodgcat.dialogue import assembler as asm
from homodgcat.dialogue import dedup_link as dl
from homodgcat.dialogue import extractors as ex
from homodgcat.dialogue import models as dm
from homodgcat.dialogue import voice as dv
from homodgcat.schemas.helpers import (
    get_worker_git_session,
    list_binoutput_group_files,
    snapshot_has_dialogue_sources,
)
from homodgcat.schemas.loader import mapping_version_label, resolve_field_mapping
from homodgcat.schemas.models import (
    BINOUTPUT_TALK_GROUP,
    GLOBAL_DIALOG_PATH,
    MANUAL_TEXTMAP_TABLE,
    CoreSchemaBootData,
    FieldMapping,
)
from homodgcat.sources import timeline as tl
from homodgcat.sources.base import (
    DIALOGUE_TREE_PATHS,
    SnapshotReader,
    filter_files_by_prefix,
    read_bytes_batch,
)
from homodgcat.sources.git_reader import GitRepoSession, GitSnapshotReader
from homodgcat.text.normalize import normalize_text

type SchemasInput = Path | str | Mapping[int, FieldMapping] | Mapping[str, FieldMapping]
type PreloadedBootInput = Mapping[Channel, CoreSchemaBootData] | Mapping[str, CoreSchemaBootData]
type _PathOidPair = tuple[str, str]
type _IntTextMaps = tuple[dict[int, str], ...]

_TEXTMAP_INT_STR_DECODER = msgspec.json.Decoder(dict[int, str])
_DOC_DECODER = msgspec.json.Decoder(dict[str, object])
_ROWS_DECODER = msgspec.json.Decoder(list[dict[str, object]])
_TEXTMAP_PRIMARY_RE: dict[Locale, re.Pattern[str]] = {
    "CHS": re.compile(r"^Text(?:Map)?CHS(?:_\d+)?\.json$"),
    "EN": re.compile(r"^Text(?:Map)?EN(?:_\d+)?\.json$"),
}
_TEXTMAP_MEDIUM_RE: dict[Locale, re.Pattern[str]] = {
    "CHS": re.compile(r"^(?:Text(?:Map)?_Medium_?CHS|Text(?:Map)?CHS_Medium)(?:_\d+)?\.json$"),
    "EN": re.compile(r"^(?:Text(?:Map)?_Medium_?EN|Text(?:Map)?EN_Medium)(?:_\d+)?\.json$"),
}

_PRIMARY_TREES: tuple[str, ...] = ("TextMap", "ExcelBinOutput", "Subtitle")
_TEXTMAP_ONLY_TREES: tuple[str, ...] = ("TextMap", "ExcelBinOutput")
_VOICE_TREES: tuple[str, ...] = ("BinOutput/Voice/Items", "BinOutput/Voice/Lut")
_NON_ORDINARY_BASELINE_TREES: tuple[str, ...] = (
    "BinOutput/Talk/Coop",
    GLOBAL_DIALOG_PATH,
    "BinOutput/Talk/ActivityGroup",
    "BinOutput/Talk/GadgetGroup",
    "BinOutput/Talk/StoryboardGroup",
    "BinOutput/Talk/NpcGroup",
    "BinOutput/Talk/BlossomGroup",
    "BinOutput/Talk/FurnitureGroup",
    "BinOutput/Talk/SceneryGroup",
    "BinOutput/Quest",
    "BinOutput/CodexQuest",
)
_NON_ORDINARY_TREES: tuple[str, ...] = (
    *_NON_ORDINARY_BASELINE_TREES,
    "BinOutput/Cutscene",
    "BinOutput/Story",
)
_MIN_PARALLEL_TALKS = 500
_STRIP_LEAD_CHARS = frozenset("{<#\\\r\n\t \u00a0\ufeff\u200b\u200c\u200d\u2060\u3000")
_STRIP_TRAIL_CHARS = frozenset("}>\r\n\t \u00a0\ufeff\u200b\u200c\u200d\u2060\u3000")
_GET_CONTENT_HASH = operator.attrgetter("content_hash")


def _is_fast_nonempty_text(value: str, *, is_chs: bool) -> bool:
    lead = value[0]
    if is_chs and "\u4e00" <= lead <= "\u9fff":
        return True
    if lead not in _STRIP_LEAD_CHARS and not lead.isspace():
        return True
    if len(value) >= 2:
        if lead == "#" and value[1] not in _STRIP_LEAD_CHARS and not value[1].isspace():
            return True
        tail = value[-1]
        if (
            tail not in _STRIP_TRAIL_CHARS
            and not tail.isspace()
            and (tail != "n" or value[-2] != "\\")
        ):
            return True
    return False


@contextlib.contextmanager
def _suspend_gc() -> Generator[None]:
    if was_enabled := gc.isenabled():
        gc.disable()
    try:
        yield
    finally:
        if was_enabled:
            gc.enable()


def _get_worker_session(repo_path: str) -> GitRepoSession:
    return get_worker_git_session(repo_path)


class _PreindexedGitReader:
    __slots__ = ("_blobs", "_session", "_sorted_files")

    def __init__(self, session: GitRepoSession, pairs: Sequence[_PathOidPair]) -> None:
        self._session = session
        self._blobs = dict(pairs)
        self._sorted_files = tuple(sorted(self._blobs))

    def list_files(self, prefix: str | None = None) -> tuple[str, ...]:
        return filter_files_by_prefix(self._sorted_files, prefix)

    def has_file(self, path: str) -> bool:
        return path in self._blobs

    def blob_oid(self, path: str) -> str | None:
        return self._blobs.get(path)

    def read_bytes(self, path: str) -> bytes:
        return self._session.read_blobs((self._blobs[path],), path_hints=(path,))[0]

    def read_bytes_batch(self, paths: Sequence[str]) -> list[bytes]:
        if not paths:
            return []
        blobs = self._blobs
        return self._session.read_blobs([blobs[p] for p in paths], path_hints=paths)

    def close(self) -> None:
        return None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
        /,
    ) -> None:
        return None


class _WorkerSpec(msgspec.Struct, frozen=True):
    spec: tl.SnapshotReaderSpec
    version_label: str
    field_mapping: FieldMapping


class _MultiTalkShardPayload(msgspec.Struct, frozen=True, array_like=True, omit_defaults=True):
    rel_talks: tuple[dm.RawTalk, ...] = ()
    rel_inactive_ids: tuple[int, ...] = ()
    rel_inactive_paths: tuple[str, ...] = ()
    prev_talks: tuple[dm.RawTalk, ...] = ()
    prev_reuse_idxs: tuple[int, ...] = ()
    beta_talks: tuple[dm.RawTalk, ...] = ()
    beta_reuse_idxs: tuple[int, ...] = ()
    beta_inactive_ids: tuple[int, ...] = ()
    beta_inactive_paths: tuple[str, ...] = ()


class _NonOrdinaryPayload(msgspec.Struct, frozen=True, array_like=True, omit_defaults=True):
    latest_other: ex.RawNonOrdinaryBinOutput
    latest_excel: ex.RawExcelTables


class _PrevNonOrdinaryPayload(msgspec.Struct, frozen=True, array_like=True, omit_defaults=True):
    prev_other: ex.RawNonOrdinaryBinOutput
    prev_excel: ex.RawExcelTables


class _VoicePayload(msgspec.Struct, frozen=True, array_like=True, omit_defaults=True):
    entries: tuple[dm.DialogueVoiceEntry, ...] = ()


class _InterActionSinglePayload(msgspec.Struct, frozen=True, array_like=True, omit_defaults=True):
    infos: dict[str, dm.RawInterActionInfo] = msgspec.field(default_factory=dict)


class _PreassembleRelTask(msgspec.Struct, frozen=True, array_like=True, omit_defaults=True):
    raw: dm.RawDialogueSnapshot
    valid_text_hashes: tuple[int, ...]
    valid_subtitle_keys: tuple[str, ...]
    raw_textmap_chs: dict[str, str]
    raw_textmap_en: dict[str, str]
    manual_textmap_chs: dict[str, str]
    manual_textmap_en: dict[str, str]
    substitutions: SubstitutionTable
    previous_baseline: dm.DialogueBaselineSnapshot | None
    voice_entries: tuple[dm.DialogueVoiceEntry, ...]


class _PreassembleRelResult(msgspec.Struct, frozen=True, array_like=True, omit_defaults=True):
    prebuilt: dm.DialogueBuildResult
    baseline: dm.DialogueBaselineSnapshot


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
    executor: ProcessPoolExecutor | None = None
    preloaded_boot: PreloadedBootInput | None = None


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


def _resolve_boot_for_side(
    preloaded_boot: PreloadedBootInput | None,
    channel: Channel,
    version_label: str,
) -> CoreSchemaBootData | None:
    if preloaded_boot is None:
        return None
    if (boot := preloaded_boot.get(channel)) is not None:
        return boot
    target_labels = (version_label, mapping_version_label(parse_version(version_label)))
    for key, val in preloaded_boot.items():
        if key in target_labels:
            return val
    return None


def _list_textmap_paths_for_locale(
    reader: SnapshotReader, locale: Locale
) -> tuple[list[str], list[str]]:
    primary_re, medium_re = _TEXTMAP_PRIMARY_RE[locale], _TEXTMAP_MEDIUM_RE[locale]
    primary_paths: list[str] = []
    medium_paths: list[str] = []
    for path in sorted(reader.list_files("TextMap")):
        parts = path.split("/")
        if len(parts) < 2 or parts[0] != "TextMap":
            continue
        if primary_re.match(parts[-1]):
            primary_paths.append(path)
        elif medium_re.match(parts[-1]):
            medium_paths.append(path)
    return primary_paths, medium_paths


def _decode_textmap_int_blob(raw: bytes) -> dict[int, str]:
    body = raw[3:] if raw.startswith(UTF8_BOM_BYTES) else raw
    try:
        return _TEXTMAP_INT_STR_DECODER.decode(body)
    except msgspec.ValidationError:
        try:
            fallback = _DOC_DECODER.decode(body)
        except msgspec.DecodeError:
            return {}
        return {
            int(key): val
            for key, val in fallback.items()
            if isinstance(val, str) and is_ascii_int(key, allow_negative=True)
        }
    except msgspec.DecodeError:
        return {}


def _load_textmap_int_maps(reader: SnapshotReader, locale: Locale) -> _IntTextMaps:
    primary_paths, medium_paths = _list_textmap_paths_for_locale(reader, locale)
    all_paths = [*primary_paths, *medium_paths]
    if not all_paths:
        return ()
    maps = [
        decoded
        for blob in read_bytes_batch(reader, all_paths)
        if (decoded := _decode_textmap_int_blob(blob))
    ]
    return tuple(maps)


def _lookup_int_maps(maps: _IntTextMaps, key: int) -> str | None:
    for mapping in maps:
        if (val := mapping.get(key)) is not None:
            return val
    return None


def _extract_manual_from_int_maps(
    primary: SnapshotReader,
    field_mapping: FieldMapping,
    chs_maps: _IntTextMaps,
    en_maps: _IntTextMaps,
) -> tuple[dict[str, str], dict[str, str]]:
    if MANUAL_TEXTMAP_TABLE not in field_mapping.sources or not primary.has_file(
        MANUAL_TEXTMAP_TABLE
    ):
        return {}, {}
    raw = primary.read_bytes(MANUAL_TEXTMAP_TABLE)
    body = raw[3:] if raw.startswith(UTF8_BOM_BYTES) else raw
    try:
        rows = _ROWS_DECODER.decode(body)
    except msgspec.DecodeError:
        return {}, {}
    id_key = field_mapping.raw_key(MANUAL_TEXTMAP_TABLE, "textMapId")
    hash_key = field_mapping.raw_key(MANUAL_TEXTMAP_TABLE, "textMapContentTextMapHash")
    manual_chs: dict[str, str] = {}
    manual_en: dict[str, str] = {}
    for row in rows:
        if (
            isinstance(manual_id := row.get(id_key), str)
            and manual_id
            and type(hash_val := row.get(hash_key)) is int
            and hash_val != 0
        ):
            if text_chs := _lookup_int_maps(chs_maps, hash_val):
                manual_chs[manual_id] = text_chs
            if text_en := _lookup_int_maps(en_maps, hash_val):
                manual_en[manual_id] = text_en
    return manual_chs, manual_en


def _load_latest_textmaps_int(
    latest: _Side,
    *,
    boot: CoreSchemaBootData | None = None,
) -> tuple[_IntTextMaps, _IntTextMaps, dict[str, str], dict[str, str]]:
    chs_primary, chs_medium = _list_textmap_paths_for_locale(latest.primary, "CHS")
    en_primary, en_medium = _list_textmap_paths_for_locale(latest.primary, "EN")
    chs_paths = [*chs_primary, *chs_medium]
    en_paths = [*en_primary, *en_medium]
    all_paths = [*chs_paths, *en_paths]
    chs_maps_list: list[dict[int, str]] = []
    en_maps_list: list[dict[int, str]] = []
    if all_paths:
        chs_count = len(chs_paths)
        for idx, blob in enumerate(read_bytes_batch(latest.primary, all_paths)):
            if decoded := _decode_textmap_int_blob(blob):
                (chs_maps_list if idx < chs_count else en_maps_list).append(decoded)
    chs_maps = tuple(chs_maps_list)
    en_maps = tuple(en_maps_list)
    if boot is not None and boot.manual_textmap:
        manual_chs = dict(boot.manual_textmap.get("CHS", {}))
        manual_en = dict(boot.manual_textmap.get("EN", {}))
    else:
        manual_chs, manual_en = _extract_manual_from_int_maps(
            latest.primary, latest.field_mapping, chs_maps, en_maps
        )
    return chs_maps, en_maps, manual_chs, manual_en


def _collect_metadata_hashes(raw: dm.RawDialogueSnapshot) -> set[int]:
    hashes: set[int] = set()
    add = hashes.add
    for npc in raw.npcs.values():
        if npc.name_hash:
            add(npc.name_hash)
    for avatar in raw.avatars.values():
        if avatar.name_hash:
            add(avatar.name_hash)
    for suite in raw.furniture_suites.values():
        if suite.name_hash:
            add(suite.name_hash)
        if suite.desc_hash:
            add(suite.desc_hash)
    for furn in raw.homeworld_furniture.values():
        if furn.name_hash:
            add(furn.name_hash)
        if furn.desc_hash:
            add(furn.desc_hash)
    for gadget in raw.gadgets.values():
        if gadget.name_hash:
            add(gadget.name_hash)
    for activity in raw.activities.values():
        if activity.name_hash:
            add(activity.name_hash)
    for reminder in raw.reminders:
        if reminder.speaker_hash:
            add(reminder.speaker_hash)
    for quest in raw.quests.values():
        if quest.title_hash:
            add(quest.title_hash)
        if quest.desc_hash:
            add(quest.desc_hash)
    for chapter in raw.chapters.values():
        if chapter.title_hash:
            add(chapter.title_hash)
        if chapter.num_hash:
            add(chapter.num_hash)
        if chapter.image_title_hash:
            add(chapter.image_title_hash)
    for anecdote in raw.anecdotes.values():
        if anecdote.title_hash:
            add(anecdote.title_hash)
        if anecdote.desc_hash:
            add(anecdote.desc_hash)
    for quest_binoutput in raw.quest_binoutputs.values():
        for subquest in quest_binoutput.subquests:
            if subquest.desc_hash:
                add(subquest.desc_hash)
            if subquest.step_desc_hash:
                add(subquest.step_desc_hash)
        for node in quest_binoutput.dialog_list:
            if node.role_name_hash:
                add(node.role_name_hash)
            if node.title_hash:
                add(node.title_hash)
    for talk in raw.ordinary_talks:
        for node in talk.dialog_list:
            if node.role_name_hash:
                add(node.role_name_hash)
            if node.title_hash:
                add(node.title_hash)
    for talk in raw.coop_talks:
        for node in talk.dialog_list:
            if node.role_name_hash:
                add(node.role_name_hash)
            if node.title_hash:
                add(node.title_hash)
    for node in raw.global_dialog_nodes:
        if node.role_name_hash:
            add(node.role_name_hash)
        if node.title_hash:
            add(node.title_hash)
    return hashes


def _collect_content_hashes(raw: dm.RawDialogueSnapshot) -> set[int]:
    get_hash = _GET_CONTENT_HASH
    hashes: set[int | None] = set()
    update = hashes.update
    for talk in raw.ordinary_talks:
        if talk.dialog_list:
            update(map(get_hash, talk.dialog_list))
    for talk in raw.coop_talks:
        if talk.dialog_list:
            update(map(get_hash, talk.dialog_list))
    for quest_binoutput in raw.quest_binoutputs.values():
        if quest_binoutput.dialog_list:
            update(map(get_hash, quest_binoutput.dialog_list))
    if raw.global_dialog_nodes:
        update(map(get_hash, raw.global_dialog_nodes))
    if raw.reminders:
        update(map(get_hash, raw.reminders))
    hashes.discard(None)
    hashes.discard(0)
    return {h for h in hashes if h is not None}


def _partition_hashes_int(
    raw: dm.RawDialogueSnapshot,
    chs_maps: _IntTextMaps,
    en_maps: _IntTextMaps,
    manual_chs: Mapping[str, str],
    manual_en: Mapping[str, str],
    substitutions: SubstitutionTable | None,
) -> tuple[set[int], tuple[str, ...]]:
    hashes = _collect_content_hashes(raw)
    valid: set[int] = set()
    missing: list[str] = []
    strip_lead = _STRIP_LEAD_CHARS
    strip_trail = _STRIP_TRAIL_CHARS
    add_valid = valid.add
    append_missing = missing.append
    n_chs = len(chs_maps)
    n_en = len(en_maps)
    if n_chs == 2 and n_en == 2:
        c0, c1 = chs_maps[0].get, chs_maps[1].get
        e0, e1 = en_maps[0].get, en_maps[1].get
        for text_hash in hashes:
            val_chs = c0(text_hash)
            if val_chs is None:
                val_chs = c1(text_hash)
            if val_chs:
                lead = val_chs[0]
                if (
                    ("\u4e00" <= lead <= "\u9fff")
                    or (lead not in strip_lead and not lead.isspace())
                    or (
                        len(val_chs) >= 2
                        and (
                            (
                                lead == "#"
                                and val_chs[1] not in strip_lead
                                and not val_chs[1].isspace()
                            )
                            or (
                                (tail := val_chs[-1]) not in strip_trail
                                and not tail.isspace()
                                and (tail != "n" or val_chs[-2] != "\\")
                            )
                        )
                    )
                    or normalize_text(
                        val_chs,
                        locale="CHS",
                        manual_textmap=manual_chs,
                        substitutions=substitutions,
                    )
                    is not None
                ):
                    add_valid(text_hash)
                    continue
            val_en = e0(text_hash)
            if val_en is None:
                val_en = e1(text_hash)
            if val_en and (
                _is_fast_nonempty_text(val_en, is_chs=False)
                or normalize_text(
                    val_en, locale="EN", manual_textmap=manual_en, substitutions=substitutions
                )
                is not None
            ):
                add_valid(text_hash)
            else:
                append_missing(str(text_hash))
        return valid, tuple(missing)
    if n_chs == 1 and n_en == 1:
        c0 = chs_maps[0].get
        e0 = en_maps[0].get
        for text_hash in hashes:
            if (val_chs := c0(text_hash)) and (
                _is_fast_nonempty_text(val_chs, is_chs=True)
                or normalize_text(
                    val_chs,
                    locale="CHS",
                    manual_textmap=manual_chs,
                    substitutions=substitutions,
                )
                is not None
            ):
                add_valid(text_hash)
                continue
            if (val_en := e0(text_hash)) and (
                _is_fast_nonempty_text(val_en, is_chs=False)
                or normalize_text(
                    val_en, locale="EN", manual_textmap=manual_en, substitutions=substitutions
                )
                is not None
            ):
                add_valid(text_hash)
            else:
                append_missing(str(text_hash))
        return valid, tuple(missing)
    for text_hash in hashes:
        if (val_chs := _lookup_int_maps(chs_maps, text_hash)) and (
            _is_fast_nonempty_text(val_chs, is_chs=True)
            or normalize_text(
                val_chs, locale="CHS", manual_textmap=manual_chs, substitutions=substitutions
            )
            is not None
        ):
            add_valid(text_hash)
            continue
        if (val_en := _lookup_int_maps(en_maps, text_hash)) and (
            _is_fast_nonempty_text(val_en, is_chs=False)
            or normalize_text(
                val_en, locale="EN", manual_textmap=manual_en, substitutions=substitutions
            )
            is not None
        ):
            add_valid(text_hash)
        else:
            append_missing(str(text_hash))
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


def _shard_pairs(pairs: Sequence[_PathOidPair], shard_count: int) -> list[list[_PathOidPair]]:
    buckets: list[list[_PathOidPair]] = [[] for _ in range(shard_count)]
    for pair in pairs:
        buckets[zlib.crc32(pair[0].encode("utf-8")) % shard_count].append(pair)
    return buckets


def _collect_path_oid_pairs(reader: SnapshotReader, paths: Sequence[str]) -> list[_PathOidPair]:
    assert isinstance(reader, GitSnapshotReader)
    pairs: list[_PathOidPair] = []
    for path in paths:
        if (oid := reader.blob_oid(path)) is not None:
            pairs.append((path, oid))
    return pairs


def _open_pair(
    spec: tl.SnapshotReaderSpec, sessions: dict[str, GitRepoSession]
) -> tuple[SnapshotReader, SnapshotReader]:
    primary = tl.open_reader_from_spec(spec, sessions, tree_paths=_PRIMARY_TREES)
    return primary, tl.narrow_reader(primary, DIALOGUE_TREE_PATHS)


def _open_worker_reader(worker_spec: _WorkerSpec, tree_paths: tuple[str, ...]) -> GitSnapshotReader:
    session = _get_worker_session(worker_spec.spec.path)
    return GitSnapshotReader(
        worker_spec.spec.path,
        worker_spec.spec.commit_sha,
        tree_paths=tree_paths,
        session=session,
        verify=False,
    )


def _voice_index_to_entries(voice_index: dv.VoiceIndex) -> tuple[dm.DialogueVoiceEntry, ...]:
    entry_cls = dm.DialogueVoiceEntry
    ref_cls = dm.DialogueVoiceRefRecord
    return tuple(
        entry_cls(
            source_ns,
            node_id,
            tuple(ref_cls(ref.source_file, ref.gender) for ref in refs),
        )
        for (source_ns, node_id), refs in sorted(voice_index.items())
        if refs
    )


def _merge_voice_entries(
    rel_entries: Sequence[dm.DialogueVoiceEntry],
    beta_entries: Sequence[dm.DialogueVoiceEntry] | None,
) -> tuple[dm.DialogueVoiceEntry, ...]:
    if not beta_entries:
        return tuple(rel_entries)
    if not rel_entries:
        return tuple(beta_entries)
    merged: dict[tuple[int, int], dm.DialogueVoiceEntry] = {
        (entry.source_ns, entry.dialog_node_id): entry for entry in rel_entries
    }
    for entry in beta_entries:
        merged[(entry.source_ns, entry.dialog_node_id)] = entry
    return tuple(entry for _, entry in sorted(merged.items(), key=operator.itemgetter(0)))


def _worker_talks_shard_multi(
    rel_spec: _WorkerSpec | None,
    rel_pairs: Sequence[_PathOidPair],
    prev_spec: _WorkerSpec | None,
    prev_pairs: Sequence[_PathOidPair],
    beta_spec: _WorkerSpec | None,
    beta_pairs: Sequence[_PathOidPair],
    out_path: str,
) -> str:
    with _suspend_gc():
        cache = ex.DialogueBlobCache()
        rel_talks: tuple[dm.RawTalk, ...] = ()
        rel_inactive_ids: frozenset[int] = frozenset()
        rel_inactive_paths: frozenset[str] = frozenset()
        rel_by_id_path: dict[tuple[int, str], int] = {}

        if rel_spec is not None and rel_pairs:
            rel_reader = _PreindexedGitReader(_get_worker_session(rel_spec.spec.path), rel_pairs)
            rel_talks, rel_inactive_ids, rel_inactive_paths = (
                ex.extract_ordinary_talks_with_inactive(
                    rel_reader,
                    rel_spec.field_mapping,
                    [p for p, _ in rel_pairs],
                    version_label=rel_spec.version_label,
                    blob_cache=cache,
                )
            )
            if prev_spec is not None or beta_spec is not None:
                rel_by_id_path = {
                    (talk.talk_id, talk.source_path): idx for idx, talk in enumerate(rel_talks)
                }

        prev_reuse: list[int] = []
        prev_extra: list[dm.RawTalk] = []
        if prev_spec is not None and prev_pairs:
            prev_reader = _PreindexedGitReader(_get_worker_session(prev_spec.spec.path), prev_pairs)
            for prev_talk in ex.extract_ordinary_talks_subset(
                prev_reader,
                prev_spec.field_mapping,
                [p for p, _ in prev_pairs],
                version_label=prev_spec.version_label,
                blob_cache=cache,
            ):
                if (idx := rel_by_id_path.get((prev_talk.talk_id, prev_talk.source_path))) is not (
                    None
                ) and (
                    (rel_talk := rel_talks[idx]).talk_type == prev_talk.talk_type
                    and rel_talk.dialog_list == prev_talk.dialog_list
                ):
                    prev_reuse.append(idx)
                else:
                    prev_extra.append(prev_talk)

        beta_reuse: list[int] = []
        beta_extra: list[dm.RawTalk] = []
        beta_inactive_ids: frozenset[int] = frozenset()
        beta_inactive_paths: frozenset[str] = frozenset()
        if beta_spec is not None and beta_pairs:
            beta_reader = _PreindexedGitReader(_get_worker_session(beta_spec.spec.path), beta_pairs)
            beta_talks_all, beta_inactive_ids, beta_inactive_paths = (
                ex.extract_ordinary_talks_with_inactive(
                    beta_reader,
                    beta_spec.field_mapping,
                    [p for p, _ in beta_pairs],
                    version_label=beta_spec.version_label,
                    blob_cache=cache,
                )
            )
            if rel_by_id_path:
                for beta_talk in beta_talks_all:
                    if (
                        idx := rel_by_id_path.get((beta_talk.talk_id, beta_talk.source_path))
                    ) is not None and (
                        (rel_talk := rel_talks[idx]).talk_type == beta_talk.talk_type
                        and rel_talk.dialog_list == beta_talk.dialog_list
                    ):
                        beta_reuse.append(idx)
                    else:
                        beta_extra.append(beta_talk)
            else:
                beta_extra.extend(beta_talks_all)

        return dump_msgpack(
            out_path,
            _MultiTalkShardPayload(
                rel_talks=rel_talks,
                rel_inactive_ids=tuple(sorted(rel_inactive_ids)),
                rel_inactive_paths=tuple(sorted(rel_inactive_paths)),
                prev_talks=tuple(prev_extra),
                prev_reuse_idxs=tuple(prev_reuse),
                beta_talks=tuple(beta_extra),
                beta_reuse_idxs=tuple(beta_reuse),
                beta_inactive_ids=tuple(sorted(beta_inactive_ids)),
                beta_inactive_paths=tuple(sorted(beta_inactive_paths)),
            ),
        )


def _worker_non_ordinary(latest: _WorkerSpec, out_path: str) -> str:
    with _suspend_gc():
        cache = ex.DialogueBlobCache()
        latest_dialogue = _open_worker_reader(latest, _NON_ORDINARY_TREES)
        latest_other = ex.extract_non_ordinary_binoutput(
            latest_dialogue,
            latest.field_mapping,
            version_label=latest.version_label,
            blob_cache=cache,
        )
        latest_primary = _open_worker_reader(latest, _TEXTMAP_ONLY_TREES)
        latest_excel = ex.extract_excel_tables(
            latest_primary,
            latest.field_mapping,
            version_label=latest.version_label,
            include_speaker_tables=True,
            blob_cache=cache,
        )
        return dump_msgpack(
            out_path,
            _NonOrdinaryPayload(latest_other=latest_other, latest_excel=latest_excel),
        )


def _worker_non_ordinary_prev(previous: _WorkerSpec, out_path: str) -> str:
    with _suspend_gc():
        cache = ex.DialogueBlobCache()
        prev_dialogue = _open_worker_reader(previous, _NON_ORDINARY_BASELINE_TREES)
        prev_other = ex.extract_non_ordinary_binoutput(
            prev_dialogue,
            previous.field_mapping,
            version_label=previous.version_label,
            blob_cache=cache,
            for_baseline=True,
        )
        prev_primary = _open_worker_reader(previous, _TEXTMAP_ONLY_TREES)
        prev_excel = ex.extract_excel_tables(
            prev_primary,
            previous.field_mapping,
            version_label=previous.version_label,
            include_speaker_tables=False,
            blob_cache=cache,
            for_baseline=True,
        )
        return dump_msgpack(
            out_path,
            _PrevNonOrdinaryPayload(prev_other=prev_other, prev_excel=prev_excel),
        )


def _worker_voice(side: _WorkerSpec, out_path: str) -> str:
    with _suspend_gc():
        dialogue = _open_worker_reader(side, _VOICE_TREES)
        entries = _voice_index_to_entries(
            dv.extract_voice_index(dialogue, side.field_mapping, blob_cache=None)
        )
        return dump_msgpack(out_path, _VoicePayload(entries=entries))


def _worker_interaction_single_shard(
    side_spec: _WorkerSpec,
    pairs: Sequence[_PathOidPair],
) -> bytes:
    if not pairs:
        return encode_msgpack(_InterActionSinglePayload())
    with _suspend_gc():
        reader = _PreindexedGitReader(_get_worker_session(side_spec.spec.path), pairs)
        infos = ex.extract_interaction_infos_for_paths(
            reader,
            side_spec.field_mapping,
            [p for p, _ in pairs],
            version_label=side_spec.version_label,
            blob_cache=ex.DialogueBlobCache(),
        )
        return encode_msgpack(_InterActionSinglePayload(infos=infos))


def _valid_hashes_for_reader(
    primary: SnapshotReader,
    field_mapping: FieldMapping,
    content_hashes: Sequence[int] | set[int],
    substitutions: SubstitutionTable | None,
) -> set[int]:
    chs_maps = _load_textmap_int_maps(primary, "CHS")
    prev_manual_chs: dict[str, str] | None = None
    strip_lead = _STRIP_LEAD_CHARS
    strip_trail = _STRIP_TRAIL_CHARS
    valid: set[int] = set()
    add_valid = valid.add
    remaining: list[int] = []
    append_rem = remaining.append
    n_chs = len(chs_maps)
    if n_chs == 2:
        c0, c1 = chs_maps[0].get, chs_maps[1].get
        for text_hash in content_hashes:
            val_chs = c0(text_hash)
            if val_chs is None:
                val_chs = c1(text_hash)
            if val_chs:
                lead = val_chs[0]
                if (
                    ("\u4e00" <= lead <= "\u9fff")
                    or (lead not in strip_lead and not lead.isspace())
                    or (
                        len(val_chs) >= 2
                        and (
                            (
                                lead == "#"
                                and val_chs[1] not in strip_lead
                                and not val_chs[1].isspace()
                            )
                            or (
                                (tail := val_chs[-1]) not in strip_trail
                                and not tail.isspace()
                                and (tail != "n" or val_chs[-2] != "\\")
                            )
                        )
                    )
                ):
                    add_valid(text_hash)
                    continue
                if prev_manual_chs is None:
                    prev_manual_chs, _ = _extract_manual_from_int_maps(
                        primary, field_mapping, chs_maps, ()
                    )
                if (
                    normalize_text(
                        val_chs,
                        locale="CHS",
                        manual_textmap=prev_manual_chs,
                        substitutions=substitutions,
                    )
                    is not None
                ):
                    add_valid(text_hash)
                    continue
            append_rem(text_hash)
    elif n_chs == 1:
        c0 = chs_maps[0].get
        for text_hash in content_hashes:
            if val_chs := c0(text_hash):
                if _is_fast_nonempty_text(val_chs, is_chs=True):
                    add_valid(text_hash)
                    continue
                if prev_manual_chs is None:
                    prev_manual_chs, _ = _extract_manual_from_int_maps(
                        primary, field_mapping, chs_maps, ()
                    )
                if (
                    normalize_text(
                        val_chs,
                        locale="CHS",
                        manual_textmap=prev_manual_chs,
                        substitutions=substitutions,
                    )
                    is not None
                ):
                    add_valid(text_hash)
                    continue
            append_rem(text_hash)
    else:
        for text_hash in content_hashes:
            if val_chs := _lookup_int_maps(chs_maps, text_hash):
                if _is_fast_nonempty_text(val_chs, is_chs=True):
                    add_valid(text_hash)
                    continue
                if prev_manual_chs is None:
                    prev_manual_chs, _ = _extract_manual_from_int_maps(
                        primary, field_mapping, chs_maps, ()
                    )
                if (
                    normalize_text(
                        val_chs,
                        locale="CHS",
                        manual_textmap=prev_manual_chs,
                        substitutions=substitutions,
                    )
                    is not None
                ):
                    add_valid(text_hash)
                    continue
            append_rem(text_hash)
    del chs_maps, prev_manual_chs
    if remaining:
        en_maps = _load_textmap_int_maps(primary, "EN")
        prev_manual_en: dict[str, str] | None = None
        for text_hash in remaining:
            if not (value := _lookup_int_maps(en_maps, text_hash)):
                continue
            if _is_fast_nonempty_text(value, is_chs=False):
                add_valid(text_hash)
            else:
                if prev_manual_en is None:
                    _, prev_manual_en = _extract_manual_from_int_maps(
                        primary, field_mapping, (), en_maps
                    )
                if normalize_text(
                    value, locale="EN", manual_textmap=prev_manual_en, substitutions=substitutions
                ):
                    add_valid(text_hash)
    return valid


def _worker_prev_baseline(
    previous: _WorkerSpec,
    raw_prev_path: str,
    substitutions: SubstitutionTable | None,
    out_path: str,
) -> str:
    with _suspend_gc():
        raw_prev = load_msgpack(raw_prev_path, dm.RawDialogueSnapshot, unlink=True)
        prev_primary = _open_worker_reader(previous, _TEXTMAP_ONLY_TREES)
        valid = _valid_hashes_for_reader(
            prev_primary,
            previous.field_mapping,
            _collect_content_hashes(raw_prev),
            substitutions,
        )
        baseline = dl.build_dialogue_baseline(raw_prev, valid_text_hashes=valid)
        return dump_msgpack(out_path, baseline)


def _worker_preassemble_rel_with_baseline(task_path: str, out_path: str) -> str:
    with _suspend_gc():
        task = load_msgpack(task_path, _PreassembleRelTask, unlink=True)
        prebuilt, baseline = asm.build_preassembled_dialogue_snapshot_with_baseline(
            task.raw,
            valid_text_hashes=set(task.valid_text_hashes),
            valid_subtitle_keys=set(task.valid_subtitle_keys),
            raw_textmap_chs=task.raw_textmap_chs,
            raw_textmap_en=task.raw_textmap_en,
            manual_textmap_chs=task.manual_textmap_chs,
            manual_textmap_en=task.manual_textmap_en,
            substitutions=task.substitutions,
            previous_baseline=task.previous_baseline,
            beta_provenance=None,
            voice_entries=task.voice_entries,
        )
        return dump_msgpack(out_path, _PreassembleRelResult(prebuilt=prebuilt, baseline=baseline))


def _prev_valid_hashes(
    previous: _Side, raw_prev: dm.RawDialogueSnapshot, substitutions: SubstitutionTable | None
) -> set[int]:
    return _valid_hashes_for_reader(
        previous.primary,
        previous.field_mapping,
        _collect_content_hashes(raw_prev),
        substitutions,
    )


def _expand_ia_by_path(
    by_path: Mapping[str, dm.RawInterActionInfo], path_to_cfgs: Mapping[str, Sequence[str]]
) -> dict[str, dm.RawInterActionInfo]:
    infos: dict[str, dm.RawInterActionInfo] = {}
    for path, ia_info in by_path.items():
        for perform_cfg in path_to_cfgs[path]:
            infos[perform_cfg] = ia_info
    return infos


def _filter_metadata_textmaps_int(
    raw: dm.RawDialogueSnapshot,
    chs_maps: _IntTextMaps,
    en_maps: _IntTextMaps,
) -> tuple[dict[str, str], dict[str, str]]:
    meta_hashes = _collect_metadata_hashes(raw)
    filtered_chs: dict[str, str] = {}
    filtered_en: dict[str, str] = {}
    n_chs = len(chs_maps)
    if n_chs == 2:
        c0, c1 = chs_maps[0].get, chs_maps[1].get
        for h in meta_hashes:
            val = c0(h)
            if val is None:
                val = c1(h)
            if val is not None:
                filtered_chs[str(h)] = val
    elif n_chs == 1:
        c0 = chs_maps[0].get
        for h in meta_hashes:
            if (val := c0(h)) is not None:
                filtered_chs[str(h)] = val
    elif n_chs > 2:
        for h in meta_hashes:
            if (val := _lookup_int_maps(chs_maps, h)) is not None:
                filtered_chs[str(h)] = val

    n_en = len(en_maps)
    if n_en == 2:
        e0, e1 = en_maps[0].get, en_maps[1].get
        for h in meta_hashes:
            val = e0(h)
            if val is None:
                val = e1(h)
            if val is not None:
                filtered_en[str(h)] = val
    elif n_en == 1:
        e0 = en_maps[0].get
        for h in meta_hashes:
            if (val := e0(h)) is not None:
                filtered_en[str(h)] = val
    elif n_en > 2:
        for h in meta_hashes:
            if (val := _lookup_int_maps(en_maps, h)) is not None:
                filtered_en[str(h)] = val
    return filtered_chs, filtered_en


def _can_use_unified_pool(
    *,
    rel_latest: _Side | None,
    rel_previous: _Side | None,
    beta_latest: _Side | None,
    workers: int,
) -> bool:
    if workers <= 1:
        return False
    sides = [side for side in (rel_latest, rel_previous, beta_latest) if side is not None]
    return bool(sides) and not any(
        side.git is None or not isinstance(side.dialogue, GitSnapshotReader) for side in sides
    )


def _collect_talk_pairs_for_side(side: _Side) -> list[_PathOidPair]:
    return _collect_path_oid_pairs(
        side.dialogue,
        list_binoutput_group_files(side.dialogue, BINOUTPUT_TALK_GROUP),
    )


def _collect_all_talk_pairs(
    *,
    rel_latest: _Side | None,
    rel_previous: _Side | None,
    beta_latest: _Side | None,
) -> tuple[list[_PathOidPair], list[_PathOidPair], list[_PathOidPair]]:
    with ThreadPoolExecutor(max_workers=3) as index_pool:
        rel_idx_fut = (
            index_pool.submit(_collect_talk_pairs_for_side, rel_latest)
            if rel_latest is not None
            else None
        )
        prev_idx_fut = (
            index_pool.submit(_collect_talk_pairs_for_side, rel_previous)
            if rel_previous is not None
            else None
        )
        beta_idx_fut = (
            index_pool.submit(_collect_talk_pairs_for_side, beta_latest)
            if beta_latest is not None
            else None
        )
        return (
            rel_idx_fut.result() if rel_idx_fut is not None else [],
            prev_idx_fut.result() if prev_idx_fut is not None else [],
            beta_idx_fut.result() if beta_idx_fut is not None else [],
        )


def _extract_all_stages_parallel(
    *,
    rel_latest: _Side | None,
    rel_previous: _Side | None,
    beta_latest: _Side | None,
    rel_talk_pairs: Sequence[_PathOidPair],
    prev_talk_pairs: Sequence[_PathOidPair],
    beta_talk_pairs: Sequence[_PathOidPair],
    options: _StageOptions,
    workers: int,
) -> dict[Channel, dm.DialogueExtractionState]:
    talk_shard_count = max(4, workers) if (rel_latest and beta_latest) else max(2, workers)
    rel_talk_shards = _shard_pairs(rel_talk_pairs, talk_shard_count)
    prev_talk_shards = _shard_pairs(prev_talk_pairs, talk_shard_count)
    beta_talk_shards = _shard_pairs(beta_talk_pairs, talk_shard_count)
    rel_git = rel_latest.git if rel_latest is not None else None
    prev_git = rel_previous.git if rel_previous is not None else None
    beta_git = beta_latest.git if beta_latest is not None else None
    run_voice_rel_on_pool = workers >= 3
    run_voice_beta_on_pool = workers >= 5 or rel_git is None

    owns_pool = options.executor is None
    pool = spawn_executor(workers) if options.executor is None else options.executor
    submitted: list[Future[str] | Future[bytes]] = []
    failed = False
    with (
        _suspend_gc(),
        tempfile.TemporaryDirectory(
            prefix="homodgcat_dlg_ipc_", ignore_cleanup_errors=True
        ) as ipc_tmp,
    ):
        ipc_root = Path(ipc_tmp)
        try:
            non_ord_beta_future: Future[str] | None = (
                pool.submit(_worker_non_ordinary, beta_git, str(ipc_root / "non_ord_beta.mp"))
                if beta_git is not None
                else None
            )
            non_ord_rel_future: Future[str] | None = (
                pool.submit(_worker_non_ordinary, rel_git, str(ipc_root / "non_ord_rel.mp"))
                if rel_git is not None
                else None
            )
            non_ord_prev_future: Future[str] | None = (
                pool.submit(_worker_non_ordinary_prev, prev_git, str(ipc_root / "non_ord_prev.mp"))
                if prev_git is not None
                else None
            )
            talk_futures: list[Future[str]] = [
                pool.submit(
                    _worker_talks_shard_multi,
                    rel_git,
                    rel_talk_shards[idx],
                    prev_git,
                    prev_talk_shards[idx],
                    beta_git,
                    beta_talk_shards[idx],
                    str(ipc_root / f"talks_{idx}.mp"),
                )
                for idx in range(talk_shard_count)
            ]
            voice_rel_future: Future[str] | None = (
                pool.submit(_worker_voice, rel_git, str(ipc_root / "voice_rel.mp"))
                if run_voice_rel_on_pool and rel_git is not None
                else None
            )
            voice_beta_future: Future[str] | None = (
                pool.submit(_worker_voice, beta_git, str(ipc_root / "voice_beta.mp"))
                if run_voice_beta_on_pool and beta_git is not None
                else None
            )
            for fut in (
                non_ord_beta_future,
                non_ord_rel_future,
                non_ord_prev_future,
                *talk_futures,
                voice_rel_future,
                voice_beta_future,
            ):
                if fut is not None:
                    submitted.append(fut)

            rel_chs_maps: _IntTextMaps = ()
            rel_en_maps: _IntTextMaps = ()
            rel_manual_chs: dict[str, str] = {}
            rel_manual_en: dict[str, str] = {}
            if rel_latest is not None:
                rel_boot = _resolve_boot_for_side(
                    options.preloaded_boot, "REL", rel_latest.version_label
                )
                rel_chs_maps, rel_en_maps, rel_manual_chs, rel_manual_en = (
                    _load_latest_textmaps_int(rel_latest, boot=rel_boot)
                )

            beta_chs_maps: _IntTextMaps = ()
            beta_en_maps: _IntTextMaps = ()
            beta_manual_chs: dict[str, str] = {}
            beta_manual_en: dict[str, str] = {}
            if beta_latest is not None:
                beta_boot = _resolve_boot_for_side(
                    options.preloaded_boot, "BETA", beta_latest.version_label
                )
                beta_chs_maps, beta_en_maps, beta_manual_chs, beta_manual_en = (
                    _load_latest_textmaps_int(beta_latest, boot=beta_boot)
                )

            rel_voice_entries: tuple[dm.DialogueVoiceEntry, ...] = ()
            beta_voice_entries: tuple[dm.DialogueVoiceEntry, ...] = ()
            if not run_voice_rel_on_pool and rel_latest is not None:
                rel_voice_entries = _voice_index_to_entries(
                    dv.extract_voice_index(
                        rel_latest.dialogue, rel_latest.field_mapping, blob_cache=None
                    )
                )
            if not run_voice_beta_on_pool and beta_latest is not None:
                beta_voice_entries = _voice_index_to_entries(
                    dv.extract_voice_index(
                        beta_latest.dialogue, beta_latest.field_mapping, blob_cache=None
                    )
                )

            rel_talks: list[dm.RawTalk] = []
            rel_inactive_ids: set[int] = set()
            rel_inactive_paths: set[str] = set()
            prev_talks: list[dm.RawTalk] = []
            beta_talks: list[dm.RawTalk] = []
            beta_inactive_ids: set[int] = set()
            beta_inactive_paths: set[str] = set()
            for talk_fut in talk_futures:
                shard = load_msgpack(talk_fut.result(), _MultiTalkShardPayload, unlink=True)
                rel_talks.extend(shard.rel_talks)
                rel_inactive_ids.update(shard.rel_inactive_ids)
                rel_inactive_paths.update(shard.rel_inactive_paths)
                prev_talks.extend(shard.rel_talks[idx] for idx in shard.prev_reuse_idxs)
                prev_talks.extend(shard.prev_talks)
                beta_talks.extend(shard.rel_talks[idx] for idx in shard.beta_reuse_idxs)
                beta_talks.extend(shard.beta_talks)
                beta_inactive_ids.update(shard.beta_inactive_ids)
                beta_inactive_paths.update(shard.beta_inactive_paths)

            rel_raw_latest: dm.RawDialogueSnapshot | None = None
            if rel_latest is not None:
                assert non_ord_rel_future is not None
                non_ord_rel = load_msgpack(
                    non_ord_rel_future.result(), _NonOrdinaryPayload, unlink=True
                )
                rel_raw_latest = ex.assemble_raw_dialogue_snapshot(
                    rel_latest.version_label,
                    non_ord_rel.latest_excel,
                    tuple(rel_talks),
                    non_ord_rel.latest_other,
                    inactive_talk_ids=rel_inactive_ids,
                    inactive_talk_paths=rel_inactive_paths,
                )
            del rel_talks

            rel_ia_path_to_cfgs = (
                ex.collect_interaction_paths(
                    rel_latest.dialogue, rel_latest.field_mapping, rel_raw_latest
                )
                if rel_latest is not None and rel_raw_latest is not None
                else {}
            )
            rel_ia_pairs = (
                _collect_path_oid_pairs(rel_latest.dialogue, sorted(rel_ia_path_to_cfgs))
                if rel_latest is not None and rel_ia_path_to_cfgs
                else []
            )

            overlap_rel_preassemble = (
                options.preassemble and rel_raw_latest is not None and beta_latest is not None
            )

            coord_rel_ia_pairs: list[_PathOidPair] = []
            rel_ia_futures: list[Future[bytes]] = []
            if rel_git is not None and rel_ia_pairs:
                if workers == 2:
                    rel_ia_buckets = _shard_pairs(rel_ia_pairs, 5)
                    coord_rel_ia_pairs = rel_ia_buckets[4]
                    pool_rel_buckets = rel_ia_buckets[:4]
                else:
                    rel_total_shards = workers * 2 + 1
                    rel_ia_buckets = _shard_pairs(rel_ia_pairs, rel_total_shards)
                    coord_rel_ia_pairs = rel_ia_buckets[-1]
                    pool_rel_buckets = rel_ia_buckets[:-1]
                rel_ia_futures = [
                    pool.submit(_worker_interaction_single_shard, rel_git, bucket)
                    for bucket in pool_rel_buckets
                    if bucket
                ]
                submitted.extend(rel_ia_futures)

            rel_raw_prev: dm.RawDialogueSnapshot | None = None
            if rel_latest is not None and rel_previous is not None:
                assert non_ord_prev_future is not None
                non_ord_prev = load_msgpack(
                    non_ord_prev_future.result(), _PrevNonOrdinaryPayload, unlink=True
                )
                rel_raw_prev = ex.assemble_raw_dialogue_snapshot(
                    rel_previous.version_label,
                    non_ord_prev.prev_excel,
                    tuple(prev_talks),
                    non_ord_prev.prev_other,
                )
            del prev_talks

            def submit_prev_baseline(
                raw_prev: dm.RawDialogueSnapshot | None,
            ) -> Future[str] | None:
                if rel_previous is not None and raw_prev is not None and prev_git is not None:
                    prev_in = dump_msgpack(ipc_root / "prev_raw.mp", raw_prev)
                    fut = pool.submit(
                        _worker_prev_baseline,
                        prev_git,
                        prev_in,
                        options.substitutions,
                        str(ipc_root / "prev_base.mp"),
                    )
                    submitted.append(fut)
                    return fut
                return None

            prev_baseline_future: Future[str] | None = None
            if not overlap_rel_preassemble and rel_raw_prev is not None:
                prev_baseline_future = submit_prev_baseline(rel_raw_prev)
                rel_raw_prev = None

            beta_raw_unmerged: dm.RawDialogueSnapshot | None = None
            if beta_latest is not None:
                assert non_ord_beta_future is not None
                non_ord_beta = load_msgpack(
                    non_ord_beta_future.result(), _NonOrdinaryPayload, unlink=True
                )
                beta_raw_unmerged = ex.assemble_raw_dialogue_snapshot(
                    beta_latest.version_label,
                    non_ord_beta.latest_excel,
                    tuple(beta_talks),
                    non_ord_beta.latest_other,
                    inactive_talk_ids=beta_inactive_ids,
                    inactive_talk_paths=beta_inactive_paths,
                )
            del beta_talks

            beta_ia_path_to_cfgs = (
                ex.collect_interaction_paths(
                    beta_latest.dialogue, beta_latest.field_mapping, beta_raw_unmerged
                )
                if beta_latest is not None and beta_raw_unmerged is not None
                else {}
            )
            beta_ia_pairs = (
                _collect_path_oid_pairs(beta_latest.dialogue, sorted(beta_ia_path_to_cfgs))
                if beta_latest is not None and beta_ia_path_to_cfgs
                else []
            )

            coord_beta_ia_pairs: list[_PathOidPair] = []
            beta_ia_futures: list[Future[bytes]] = []

            def submit_beta_ia() -> None:
                if beta_git is None or not beta_ia_pairs:
                    return
                if workers == 2:
                    beta_ia_buckets = _shard_pairs(beta_ia_pairs, 3)
                    coord_beta_ia_pairs.extend(beta_ia_buckets[2])
                    pool_beta_buckets = beta_ia_buckets[:2]
                elif overlap_rel_preassemble and workers <= 4:
                    beta_ia_buckets = _shard_pairs(beta_ia_pairs, 9)
                    coord_beta_ia_pairs.extend(beta_ia_buckets[6])
                    coord_beta_ia_pairs.extend(beta_ia_buckets[7])
                    coord_beta_ia_pairs.extend(beta_ia_buckets[8])
                    pool_beta_buckets = beta_ia_buckets[:6]
                else:
                    beta_total_shards = max(workers * 2, 6)
                    beta_ia_buckets = _shard_pairs(beta_ia_pairs, beta_total_shards)
                    coord_beta_ia_pairs.extend(beta_ia_buckets[-1])
                    pool_beta_buckets = beta_ia_buckets[:-1]
                for bucket in pool_beta_buckets:
                    if bucket:
                        fut = pool.submit(_worker_interaction_single_shard, beta_git, bucket)
                        beta_ia_futures.append(fut)
                        submitted.append(fut)

            if not overlap_rel_preassemble:
                submit_beta_ia()

            rel_filtered_chs: dict[str, str] = {}
            rel_filtered_en: dict[str, str] = {}
            rel_valid_hashes: set[int] = set()
            rel_missing_keys: tuple[str, ...] = ()
            need_rel_valid = rel_raw_latest is not None and (
                options.preassemble or beta_latest is not None
            )
            if rel_raw_latest is not None:
                rel_filtered_chs, rel_filtered_en = _filter_metadata_textmaps_int(
                    rel_raw_latest, rel_chs_maps, rel_en_maps
                )
                if need_rel_valid:
                    rel_valid_hashes, rel_missing_keys = _partition_hashes_int(
                        rel_raw_latest,
                        rel_chs_maps,
                        rel_en_maps,
                        rel_manual_chs,
                        rel_manual_en,
                        options.substitutions,
                    )
            del rel_chs_maps, rel_en_maps

            rel_ia_by_path: dict[str, dm.RawInterActionInfo] = {}
            if rel_latest is not None and coord_rel_ia_pairs:
                rel_ia_by_path.update(
                    ex.extract_interaction_infos_for_paths(
                        rel_latest.dialogue,
                        rel_latest.field_mapping,
                        [p for p, _ in coord_rel_ia_pairs],
                        version_label=rel_latest.version_label,
                        blob_cache=ex.DialogueBlobCache(),
                    )
                )
            for ia_future in rel_ia_futures:
                rel_ia_by_path.update(
                    decode_msgpack(ia_future.result(), _InterActionSinglePayload).infos
                )
            if rel_raw_latest is not None and rel_ia_by_path:
                rel_raw_latest = msgspec.structs.replace(
                    rel_raw_latest,
                    interaction_infos=_expand_ia_by_path(rel_ia_by_path, rel_ia_path_to_cfgs),
                )
            del rel_ia_by_path

            if voice_rel_future is not None:
                rel_voice_entries = load_msgpack(
                    voice_rel_future.result(), _VoicePayload, unlink=True
                ).entries

            rel_preassemble_future: Future[str] | None = None
            if overlap_rel_preassemble and rel_raw_latest is not None:
                rel_sub_keys = tuple(
                    {
                        key
                        for cfg in rel_raw_latest.cutscene_subtitles.values()
                        for key in cfg.subtitle_keys
                    }
                )
                rel_task_path = dump_msgpack(
                    ipc_root / "rel_pre_task.mp",
                    _PreassembleRelTask(
                        raw=rel_raw_latest,
                        valid_text_hashes=tuple(rel_valid_hashes),
                        valid_subtitle_keys=rel_sub_keys,
                        raw_textmap_chs=rel_filtered_chs,
                        raw_textmap_en=rel_filtered_en,
                        manual_textmap_chs=rel_manual_chs,
                        manual_textmap_en=rel_manual_en,
                        substitutions=options.substitutions,
                        previous_baseline=None,
                        voice_entries=rel_voice_entries,
                    ),
                )
                rel_preassemble_future = pool.submit(
                    _worker_preassemble_rel_with_baseline,
                    rel_task_path,
                    str(ipc_root / "rel_pre_res.mp"),
                )
                submitted.append(rel_preassemble_future)
                if rel_raw_prev is not None:
                    prev_baseline_future = submit_prev_baseline(rel_raw_prev)
                    rel_raw_prev = None
                submit_beta_ia()

            beta_ia_by_path: dict[str, dm.RawInterActionInfo] = {}
            if beta_latest is not None and coord_beta_ia_pairs:
                beta_ia_by_path.update(
                    ex.extract_interaction_infos_for_paths(
                        beta_latest.dialogue,
                        beta_latest.field_mapping,
                        [p for p, _ in coord_beta_ia_pairs],
                        version_label=beta_latest.version_label,
                        blob_cache=ex.DialogueBlobCache(),
                    )
                )

            for ia_future in beta_ia_futures:
                beta_ia_by_path.update(
                    decode_msgpack(ia_future.result(), _InterActionSinglePayload).infos
                )
            if beta_raw_unmerged is not None and beta_ia_by_path:
                beta_raw_unmerged = msgspec.structs.replace(
                    beta_raw_unmerged,
                    interaction_infos=_expand_ia_by_path(beta_ia_by_path, beta_ia_path_to_cfgs),
                )
            del beta_ia_by_path

            if voice_beta_future is not None:
                beta_voice_entries = load_msgpack(
                    voice_beta_future.result(), _VoicePayload, unlink=True
                ).entries

            merged_latest: dm.MergedBetaRawDialogue | None = None
            merged_voice_entries: tuple[dm.DialogueVoiceEntry, ...] = ()
            beta_filtered_chs: dict[str, str] = {}
            beta_filtered_en: dict[str, str] = {}
            beta_valid_hashes: set[int] = set()
            beta_missing_keys: tuple[str, ...] = ()
            if beta_raw_unmerged is not None:
                merged_latest = dl.merge_rel_and_beta_raw_dialogue(
                    rel_raw_latest, beta_raw_unmerged
                )
                del beta_raw_unmerged
                merged_voice_entries = _merge_voice_entries(rel_voice_entries, beta_voice_entries)
                beta_filtered_chs, beta_filtered_en = _filter_metadata_textmaps_int(
                    merged_latest.raw, beta_chs_maps, beta_en_maps
                )
                if options.preassemble:
                    beta_valid_hashes, beta_missing_keys = _partition_hashes_int(
                        merged_latest.raw,
                        beta_chs_maps,
                        beta_en_maps,
                        beta_manual_chs,
                        beta_manual_en,
                        options.substitutions,
                    )
            del beta_chs_maps, beta_en_maps

            stages: dict[Channel, dm.DialogueExtractionState] = {}
            latest_rel_baseline: dm.DialogueBaselineSnapshot | None = None

            if (
                rel_preassemble_future is not None
                and rel_raw_latest is not None
                and merged_latest is not None
            ):
                beta_sub_keys_set = {
                    key
                    for cfg in merged_latest.raw.cutscene_subtitles.values()
                    for key in cfg.subtitle_keys
                }
                beta_prebuilt = asm.build_preassembled_dialogue_snapshot(
                    merged_latest.raw,
                    valid_text_hashes=beta_valid_hashes,
                    valid_subtitle_keys=beta_sub_keys_set,
                    raw_textmap_chs=beta_filtered_chs,
                    raw_textmap_en=beta_filtered_en,
                    manual_textmap_chs=beta_manual_chs,
                    manual_textmap_en=beta_manual_en,
                    substitutions=options.substitutions,
                    previous_baseline=None,
                    beta_provenance=merged_latest.provenance,
                    voice_entries=merged_voice_entries,
                )
                rel_prev_baseline: dm.DialogueBaselineSnapshot | None = (
                    load_msgpack(
                        prev_baseline_future.result(), dm.DialogueBaselineSnapshot, unlink=True
                    )
                    if prev_baseline_future is not None
                    else None
                )
                rel_pre_res = load_msgpack(
                    rel_preassemble_future.result(), _PreassembleRelResult, unlink=True
                )
                rel_prebuilt = (
                    asm.patch_preassembled_baseline_flags(rel_pre_res.prebuilt, rel_prev_baseline)
                    if rel_prev_baseline is not None
                    else rel_pre_res.prebuilt
                )
                latest_rel_baseline = rel_pre_res.baseline
                beta_prebuilt = asm.patch_preassembled_baseline_flags(
                    beta_prebuilt, latest_rel_baseline
                )
                stages["REL"] = dm.DialogueExtractionState(
                    raw_latest=rel_raw_latest,
                    raw_textmap_chs=rel_filtered_chs,
                    raw_textmap_en=rel_filtered_en,
                    manual_textmap_chs=rel_manual_chs,
                    manual_textmap_en=rel_manual_en,
                    previous_baseline=rel_prev_baseline,
                    beta_provenance=None,
                    voice_entries=rel_voice_entries,
                    prebuilt_result=rel_prebuilt,
                    preassembled_missing_keys=rel_missing_keys,
                )
                stages["BETA"] = dm.DialogueExtractionState(
                    raw_latest=merged_latest.raw,
                    raw_textmap_chs=beta_filtered_chs,
                    raw_textmap_en=beta_filtered_en,
                    manual_textmap_chs=beta_manual_chs,
                    manual_textmap_en=beta_manual_en,
                    previous_baseline=latest_rel_baseline,
                    beta_provenance=merged_latest.provenance,
                    voice_entries=merged_voice_entries,
                    prebuilt_result=beta_prebuilt,
                    preassembled_missing_keys=beta_missing_keys,
                )
                return stages

            rel_prev_baseline = (
                load_msgpack(
                    prev_baseline_future.result(), dm.DialogueBaselineSnapshot, unlink=True
                )
                if prev_baseline_future is not None
                else None
            )

            if rel_raw_latest is not None:
                rel_prebuilt_opt: dm.DialogueBuildResult | None = None
                if options.preassemble:
                    rel_sub_keys = {
                        key
                        for cfg in rel_raw_latest.cutscene_subtitles.values()
                        for key in cfg.subtitle_keys
                    }
                    if merged_latest is not None:
                        rel_prebuilt_opt, latest_rel_baseline = (
                            asm.build_preassembled_dialogue_snapshot_with_baseline(
                                rel_raw_latest,
                                valid_text_hashes=rel_valid_hashes,
                                valid_subtitle_keys=rel_sub_keys,
                                raw_textmap_chs=rel_filtered_chs,
                                raw_textmap_en=rel_filtered_en,
                                manual_textmap_chs=rel_manual_chs,
                                manual_textmap_en=rel_manual_en,
                                substitutions=options.substitutions,
                                previous_baseline=rel_prev_baseline,
                                beta_provenance=None,
                                voice_entries=rel_voice_entries,
                            )
                        )
                    else:
                        rel_prebuilt_opt = asm.build_preassembled_dialogue_snapshot(
                            rel_raw_latest,
                            valid_text_hashes=rel_valid_hashes,
                            valid_subtitle_keys=rel_sub_keys,
                            raw_textmap_chs=rel_filtered_chs,
                            raw_textmap_en=rel_filtered_en,
                            manual_textmap_chs=rel_manual_chs,
                            manual_textmap_en=rel_manual_en,
                            substitutions=options.substitutions,
                            previous_baseline=rel_prev_baseline,
                            beta_provenance=None,
                            voice_entries=rel_voice_entries,
                        )
                elif merged_latest is not None:
                    latest_rel_baseline = dl.build_dialogue_baseline(
                        rel_raw_latest, valid_text_hashes=rel_valid_hashes
                    )
                stages["REL"] = dm.DialogueExtractionState(
                    raw_latest=rel_raw_latest,
                    raw_textmap_chs=rel_filtered_chs,
                    raw_textmap_en=rel_filtered_en,
                    manual_textmap_chs=rel_manual_chs,
                    manual_textmap_en=rel_manual_en,
                    previous_baseline=rel_prev_baseline,
                    beta_provenance=None,
                    voice_entries=rel_voice_entries,
                    prebuilt_result=rel_prebuilt_opt,
                    preassembled_missing_keys=rel_missing_keys,
                )

            if merged_latest is not None:
                beta_prebuilt_opt: dm.DialogueBuildResult | None = None
                if options.preassemble:
                    beta_sub_keys_set = {
                        key
                        for cfg in merged_latest.raw.cutscene_subtitles.values()
                        for key in cfg.subtitle_keys
                    }
                    beta_prebuilt_opt = asm.build_preassembled_dialogue_snapshot(
                        merged_latest.raw,
                        valid_text_hashes=beta_valid_hashes,
                        valid_subtitle_keys=beta_sub_keys_set,
                        raw_textmap_chs=beta_filtered_chs,
                        raw_textmap_en=beta_filtered_en,
                        manual_textmap_chs=beta_manual_chs,
                        manual_textmap_en=beta_manual_en,
                        substitutions=options.substitutions,
                        previous_baseline=latest_rel_baseline,
                        beta_provenance=merged_latest.provenance,
                        voice_entries=merged_voice_entries,
                    )
                stages["BETA"] = dm.DialogueExtractionState(
                    raw_latest=merged_latest.raw,
                    raw_textmap_chs=beta_filtered_chs,
                    raw_textmap_en=beta_filtered_en,
                    manual_textmap_chs=beta_manual_chs,
                    manual_textmap_en=beta_manual_en,
                    previous_baseline=latest_rel_baseline,
                    beta_provenance=merged_latest.provenance,
                    voice_entries=merged_voice_entries,
                    prebuilt_result=beta_prebuilt_opt,
                    preassembled_missing_keys=beta_missing_keys,
                )

            return stages
        except BaseException:
            failed = True
            raise
        finally:
            if owns_pool:
                pool.shutdown(wait=not failed, cancel_futures=failed)
            elif failed:
                for fut in submitted:
                    fut.cancel()


def _extract_side_single(
    side: _Side,
    *,
    include_speaker_tables: bool,
    include_interaction_orders: bool,
    for_baseline: bool,
    blob_cache: ex.DialogueBlobCache,
) -> dm.RawDialogueSnapshot:
    ordinary_talks, inactive_ord_ids, inactive_ord_paths = ex.extract_ordinary_talks_with_inactive(
        side.dialogue,
        side.field_mapping,
        list_binoutput_group_files(side.dialogue, BINOUTPUT_TALK_GROUP),
        version_label=side.version_label,
        blob_cache=blob_cache,
    )
    snapshot = ex.assemble_raw_dialogue_snapshot(
        side.version_label,
        ex.extract_excel_tables(
            side.primary,
            side.field_mapping,
            version_label=side.version_label,
            include_speaker_tables=include_speaker_tables,
            blob_cache=blob_cache,
            for_baseline=for_baseline,
        ),
        ordinary_talks,
        ex.extract_non_ordinary_binoutput(
            side.dialogue,
            side.field_mapping,
            version_label=side.version_label,
            blob_cache=blob_cache,
            for_baseline=for_baseline,
        ),
        inactive_talk_ids=inactive_ord_ids,
        inactive_talk_paths=inactive_ord_paths,
    )
    if include_interaction_orders and (
        ia_infos := ex.extract_interaction_infos(
            side.dialogue,
            side.field_mapping,
            snapshot,
            version_label=side.version_label,
            blob_cache=blob_cache,
        )
    ):
        snapshot = msgspec.structs.replace(snapshot, interaction_infos=ia_infos)
    return snapshot


def _build_channel_extraction_state(
    raw_latest: dm.RawDialogueSnapshot,
    *,
    chs_maps: _IntTextMaps,
    en_maps: _IntTextMaps,
    manual_chs: dict[str, str],
    manual_en: dict[str, str],
    prev_baseline: dm.DialogueBaselineSnapshot | None,
    beta_provenance: dm.BetaProvenance | None,
    voice_entries: tuple[dm.DialogueVoiceEntry, ...],
    options: _StageOptions,
    need_valid_hashes: bool = False,
    derive_baseline: bool = False,
) -> tuple[dm.DialogueExtractionState, set[int], dm.DialogueBaselineSnapshot | None]:
    filtered_chs, filtered_en = _filter_metadata_textmaps_int(raw_latest, chs_maps, en_maps)
    valid_hashes, missing_keys = (
        _partition_hashes_int(
            raw_latest, chs_maps, en_maps, manual_chs, manual_en, options.substitutions
        )
        if options.preassemble or need_valid_hashes
        else (set[int](), ())
    )
    prebuilt: dm.DialogueBuildResult | None = None
    derived_baseline: dm.DialogueBaselineSnapshot | None = None
    if options.preassemble:
        valid_subtitle_keys = {
            key for cfg in raw_latest.cutscene_subtitles.values() for key in cfg.subtitle_keys
        }
        if derive_baseline:
            prebuilt, derived_baseline = asm.build_preassembled_dialogue_snapshot_with_baseline(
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
        else:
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
        derived_baseline,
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
    if _can_use_unified_pool(
        rel_latest=rel_latest,
        rel_previous=rel_previous,
        beta_latest=beta_latest,
        workers=workers,
    ):
        rel_talk_pairs, prev_talk_pairs, beta_talk_pairs = _collect_all_talk_pairs(
            rel_latest=rel_latest,
            rel_previous=rel_previous,
            beta_latest=beta_latest,
        )
        if max(len(rel_talk_pairs), len(beta_talk_pairs)) >= _MIN_PARALLEL_TALKS:
            return _extract_all_stages_parallel(
                rel_latest=rel_latest,
                rel_previous=rel_previous,
                beta_latest=beta_latest,
                rel_talk_pairs=rel_talk_pairs,
                prev_talk_pairs=prev_talk_pairs,
                beta_talk_pairs=beta_talk_pairs,
                options=options,
                workers=workers,
            )

    with _suspend_gc():
        blob_cache = ex.DialogueBlobCache()
        stages: dict[Channel, dm.DialogueExtractionState] = {}
        rel_raw_latest: dm.RawDialogueSnapshot | None = None
        latest_rel_baseline: dm.DialogueBaselineSnapshot | None = None
        rel_voice_entries: tuple[dm.DialogueVoiceEntry, ...] = ()

        if rel_latest is not None:
            rel_raw_latest = _extract_side_single(
                rel_latest,
                include_speaker_tables=True,
                include_interaction_orders=True,
                for_baseline=False,
                blob_cache=blob_cache,
            )
            rel_voice_entries = _voice_index_to_entries(
                dv.extract_voice_index(
                    rel_latest.dialogue, rel_latest.field_mapping, blob_cache=blob_cache
                )
            )
            rel_boot = _resolve_boot_for_side(
                options.preloaded_boot, "REL", rel_latest.version_label
            )
            chs_maps, en_maps, manual_chs, manual_en = _load_latest_textmaps_int(
                rel_latest, boot=rel_boot
            )
            rel_prev_baseline: dm.DialogueBaselineSnapshot | None = None
            if rel_previous is not None:
                rel_raw_prev = _extract_side_single(
                    rel_previous,
                    include_speaker_tables=False,
                    include_interaction_orders=False,
                    for_baseline=True,
                    blob_cache=blob_cache,
                )
                rel_prev_baseline = dl.build_dialogue_baseline(
                    rel_raw_prev,
                    valid_text_hashes=_prev_valid_hashes(
                        rel_previous, rel_raw_prev, options.substitutions
                    ),
                )
                del rel_raw_prev
            need_rel_valid = beta_latest is not None
            rel_state, rel_valid_hashes, derived_baseline = _build_channel_extraction_state(
                rel_raw_latest,
                chs_maps=chs_maps,
                en_maps=en_maps,
                manual_chs=manual_chs,
                manual_en=manual_en,
                prev_baseline=rel_prev_baseline,
                beta_provenance=None,
                voice_entries=rel_voice_entries,
                options=options,
                need_valid_hashes=need_rel_valid,
                derive_baseline=need_rel_valid,
            )
            del chs_maps, en_maps
            stages["REL"] = rel_state
            if need_rel_valid:
                latest_rel_baseline = (
                    derived_baseline
                    if derived_baseline is not None
                    else dl.build_dialogue_baseline(
                        rel_raw_latest, valid_text_hashes=rel_valid_hashes
                    )
                )
            del rel_valid_hashes

        if beta_latest is not None:
            beta_raw_unmerged = _extract_side_single(
                beta_latest,
                include_speaker_tables=True,
                include_interaction_orders=True,
                for_baseline=False,
                blob_cache=blob_cache,
            )
            beta_voice_entries = _voice_index_to_entries(
                dv.extract_voice_index(
                    beta_latest.dialogue, beta_latest.field_mapping, blob_cache=blob_cache
                )
            )
            beta_boot = _resolve_boot_for_side(
                options.preloaded_boot, "BETA", beta_latest.version_label
            )
            chs_maps, en_maps, manual_chs, manual_en = _load_latest_textmaps_int(
                beta_latest, boot=beta_boot
            )
            merged_latest = dl.merge_rel_and_beta_raw_dialogue(rel_raw_latest, beta_raw_unmerged)
            del beta_raw_unmerged
            merged_voice_entries = _merge_voice_entries(rel_voice_entries, beta_voice_entries)
            beta_state, _, _ = _build_channel_extraction_state(
                merged_latest.raw,
                chs_maps=chs_maps,
                en_maps=en_maps,
                manual_chs=manual_chs,
                manual_en=manual_en,
                prev_baseline=latest_rel_baseline,
                beta_provenance=merged_latest.provenance,
                voice_entries=merged_voice_entries,
                options=options,
            )
            del chs_maps, en_maps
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
    executor: ProcessPoolExecutor | None = None,
    preloaded_boot: PreloadedBootInput | None = None,
) -> dict[Channel, dm.DialogueExtractionState]:
    options = _StageOptions(substitutions, preassemble, max_workers, executor, preloaded_boot)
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
    executor: ProcessPoolExecutor | None = None,
    preloaded_boot: PreloadedBootInput | None = None,
) -> dict[Channel, dm.DialogueExtractionState]:
    options = _StageOptions(substitutions, preassemble, max_workers, executor, preloaded_boot)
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
    executor: ProcessPoolExecutor | None = None,
    preloaded_boot: PreloadedBootInput | None = None,
) -> dm.DialogueExtractionState:
    options = _StageOptions(substitutions, preassemble, max_workers, executor, preloaded_boot)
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
    executor: ProcessPoolExecutor | None = None,
    preloaded_boot: PreloadedBootInput | None = None,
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
        executor=executor,
        preloaded_boot=preloaded_boot,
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
