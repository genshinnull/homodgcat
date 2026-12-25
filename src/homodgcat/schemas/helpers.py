from __future__ import annotations

import fnmatch
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TypeGuard

import msgspec

from homodgcat.core.types import TEXTMAP_FILE_RE, UTF8_BOM_BYTES, is_ascii_int
from homodgcat.schemas import models as schema_models
from homodgcat.sources.base import SnapshotReader, read_bytes_batch
from homodgcat.sources.timeline import Snapshot

_ROWS_DECODER = msgspec.json.Decoder(list[dict[str, object]])
_DOC_DECODER = msgspec.json.Decoder(dict[str, object])
_TEXTMAP_INT_STR_DECODER = msgspec.json.Decoder(dict[int, str])

_KIND_INFO: dict[schema_models.FieldKind, tuple[int, type, bool]] = {
    "str": (1, str, False),
    "int": (2, int, False),
    "int_list": (4, int, True),
    "str_list": (8, str, True),
    "dict": (16, dict, False),
    "dict_list": (32, dict, True),
    "str_or_int": (64, object, False),
    "bool": (128, bool, False),
    "dict_list_list": (256, list, True),
}

_BINOUTPUT_GROUP_DIRS: dict[str, tuple[str, int]] = {
    schema_models.BINOUTPUT_TALK_COOP_GROUP: ("BinOutput/Talk/Coop", 3),
    schema_models.BINOUTPUT_QUEST_GROUP: ("BinOutput/Quest", 2),
    schema_models.BINOUTPUT_CODEX_QUEST_GROUP: ("BinOutput/CodexQuest", 2),
    schema_models.BINOUTPUT_CUTSCENE_GROUP: ("BinOutput/Cutscene", 2),
    schema_models.BINOUTPUT_STORY_GROUP: ("BinOutput/Story", 2),
    schema_models.BINOUTPUT_ACTIVITY_GROUP: ("BinOutput/Talk/ActivityGroup", 3),
    schema_models.BINOUTPUT_GADGET_GROUP: ("BinOutput/Talk/GadgetGroup", 3),
    schema_models.BINOUTPUT_STORYBOARD_GROUP: ("BinOutput/Talk/StoryboardGroup", 3),
    schema_models.BINOUTPUT_NPC_GROUP: ("BinOutput/Talk/NpcGroup", 3),
    schema_models.BINOUTPUT_BLOSSOM_GROUP: ("BinOutput/Talk/BlossomGroup", 3),
    schema_models.BINOUTPUT_FURNITURE_GROUP: ("BinOutput/Talk/FurnitureGroup", 3),
    schema_models.BINOUTPUT_SCENERY_GROUP: ("BinOutput/Talk/SceneryGroup", 3),
    schema_models.BINOUTPUT_VOICE_ITEMS_GROUP: ("BinOutput/Voice/Items", 3),
}

_VOICE_TRIGGERS: frozenset[str] = frozenset({"Dialog", "DungeonReminder"})

_ACTIVE_DOC_RULES: dict[str, tuple[str | None, str, bool]] = {
    schema_models.BINOUTPUT_TALK_GROUP: ("talkId", "dialogList", True),
    schema_models.BINOUTPUT_TALK_COOP_GROUP: ("talkId", "dialogList", True),
    schema_models.BINOUTPUT_QUEST_GROUP: ("id", "subQuests", False),
    schema_models.BINOUTPUT_CODEX_QUEST_GROUP: ("mainQuestId", "subQuests", False),
    schema_models.BINOUTPUT_ACTIVITY_GROUP: ("activityId", "talks", True),
    schema_models.BINOUTPUT_GADGET_GROUP: (None, "talks", True),
    schema_models.BINOUTPUT_STORYBOARD_GROUP: (None, "talks", True),
    schema_models.BINOUTPUT_NPC_GROUP: ("npcId", "talks", True),
    schema_models.BINOUTPUT_FURNITURE_GROUP: ("furnitureId", "talks", True),
    schema_models.BINOUTPUT_SCENERY_GROUP: ("sceneryId", "talks", True),
}


def is_strict_int(val: object) -> TypeGuard[int]:
    return isinstance(val, int) and not isinstance(val, bool)


def is_strict_dict_list(val: object) -> TypeGuard[list[dict[str, object]]]:
    return isinstance(val, list) and _all_of(val, dict)


def is_strict_dict_list_list(val: object) -> TypeGuard[list[list[dict[str, object]]]]:
    return isinstance(val, list) and all(is_strict_dict_list(item) for item in val)


def collect_int_ids(
    rows: Sequence[Mapping[str, object]], key: str, *, positive_only: bool = False
) -> set[int]:
    return {
        val for row in rows if is_strict_int(val := row.get(key)) and (not positive_only or val > 0)
    }


def has_prefix_values(rows: Sequence[Mapping[str, object]], key: str, prefix: str) -> bool:
    for row in rows:
        val = row.get(key)
        if val is not None and isinstance(val, str) and val.startswith(prefix):
            return True
    return False


def is_readable_chs_path(value: str) -> bool:
    return "ART/UI/Readable/CHS/" in value or value.endswith("_CHS")


def is_readable_en_path(value: str) -> bool:
    return "ART/UI/Readable/EN/" in value or value.endswith("_EN")


def readable_loc_ids(
    loc_rows: Sequence[Mapping[str, object]], *, id_key: str, sc_key: str, en_key: str
) -> set[int]:
    return {
        loc_id
        for row in loc_rows
        if is_strict_int(loc_id := row.get(id_key))
        and any(
            isinstance(path_val := row.get(col_key), str) and "ART/UI/Readable/" in path_val
            for col_key in (sc_key, en_key)
        )
    }


class TextMapLengths:
    __slots__ = ("_maps",)

    def __init__(self, maps: tuple[dict[int, str], ...] = ()) -> None:
        self._maps = maps

    def __bool__(self) -> bool:
        return bool(self._maps)

    def get(self, key: int) -> int | None:
        for textmap in self._maps:
            if (val := textmap.get(key)) is not None:
                return len(val)
        return None


_EMPTY_LENGTHS = TextMapLengths()


def is_ordinary_talk_path(path: str) -> bool:
    return (
        path.startswith("BinOutput/Talk/")
        and path.endswith(".json")
        and path != schema_models.GLOBAL_DIALOG_PATH
        and not path.startswith(schema_models.ORDINARY_TALK_EXCLUDED_DIRS)
    )


def list_binoutput_group_files(reader: SnapshotReader, source_group: str) -> tuple[str, ...]:
    if source_group == schema_models.BINOUTPUT_TALK_GROUP:
        return tuple(
            file_path
            for file_path in reader.list_files("BinOutput/Talk")
            if is_ordinary_talk_path(file_path)
        )
    if source_group == schema_models.BINOUTPUT_INTERACTION_GROUP:
        return tuple(
            file_path
            for file_path in reader.list_files("BinOutput/InterAction")
            if file_path.endswith(".json")
        )
    if (spec := _BINOUTPUT_GROUP_DIRS.get(source_group)) is None:
        raise schema_models.SchemaError(f"Unknown BinOutput source group: {source_group!r}")
    prefix, depth = spec
    return tuple(
        file_path
        for file_path in reader.list_files(prefix)
        if file_path.endswith(".json") and file_path.count("/") == depth
    )


def extract_nested_rows(
    rows: Sequence[Mapping[str, object]], container_raw_keys: Sequence[str]
) -> list[dict[str, object]]:
    if not container_raw_keys:
        return [row if isinstance(row, dict) else dict(row) for row in rows]
    current: Sequence[Mapping[str, object]] = rows
    result: list[dict[str, object]] = []
    for raw_key in container_raw_keys:
        next_rows: list[dict[str, object]] = []
        add_row = next_rows.append
        for row in current:
            if (val := row.get(raw_key)) is None:
                continue
            if isinstance(val, list):
                for item in val:
                    if isinstance(item, dict):
                        add_row(item)
                    elif isinstance(item, list):
                        for sub_item in item:
                            if isinstance(sub_item, dict):
                                add_row(sub_item)
            elif isinstance(val, dict):
                add_row(val)
        current = result = next_rows
    return result


def doc_matches_required_element_keys(
    doc: Mapping[str, object], list_key: str, required_element_keys: Sequence[str]
) -> bool:
    if not required_element_keys:
        return True
    val = doc.get(list_key)
    if not is_strict_dict_list(val) or not val:
        return False
    return all(all(req_key in item for req_key in required_element_keys) for item in val)


def detect_required_element_keys(
    docs: Sequence[Mapping[str, object]], list_key: str
) -> tuple[str, ...]:
    doc_intersections: list[frozenset[str]] = []
    doc_unions: list[frozenset[str]] = []
    for doc in docs:
        val = doc.get(list_key)
        if not is_strict_dict_list(val) or not val:
            continue
        doc_intersections.append(frozenset(val[0]).intersection(*val[1:]))
        doc_unions.append(frozenset(val[0]).union(*val[1:]))
    total = len(doc_intersections)
    if total < 2:
        return ()
    freq = Counter(key for keys in doc_intersections for key in keys)
    discriminators: list[str] = []
    for key, count in sorted(freq.items()):
        if not (0.75 * total <= count < total):
            continue
        if any(
            key in union and key not in inter
            for inter, union in zip(doc_intersections, doc_unions, strict=True)
        ):
            continue
        missing_inter = [inter for inter in doc_intersections if key not in inter]
        present_union = set[str]().union(
            *(
                union
                for inter, union in zip(doc_intersections, doc_unions, strict=True)
                if key in inter
            )
        )
        alt_counts = Counter(
            alt_key for inter in missing_inter for alt_key in inter if alt_key not in present_union
        )
        if alt_counts and max(alt_counts.values()) >= 0.9 * len(missing_inter):
            discriminators.append(key)
    return tuple(discriminators)


def is_active_binoutput_doc(
    doc: Mapping[str, object],
    source_group: str,
    field_map: Mapping[str, str],
    required_element_keys: Sequence[str] = (),
) -> bool:
    if source_group == schema_models.BINOUTPUT_CUTSCENE_GROUP:
        normal_key = field_map.get("normal")
        vc_key = field_map.get("normal.videoConfig")
        if not normal_key or not vc_key:
            return False
        normal_val = doc.get(normal_key)
        return isinstance(normal_val, dict) and isinstance(normal_val.get(vc_key), dict)
    if source_group == schema_models.BINOUTPUT_INTERACTION_GROUP:
        group_key = field_map.get("group")
        type_key = field_map.get("group.type")
        dialog_key = field_map.get("group.dialogID")
        if not group_key or not type_key or not dialog_key:
            return False
        groups = doc.get(group_key)
        if not is_strict_dict_list_list(groups) or not groups:
            return False
        return any(
            action.get(type_key) == "DIALOG" and is_strict_int(action.get(dialog_key))
            for grp in groups
            for action in grp
        )
    if source_group == schema_models.BINOUTPUT_STORY_GROUP:
        mq_cont_key = field_map.get("mainQuestContainer")
        mq_id_key = field_map.get("mainQuestContainer.mainQuestId")
        gc_key = field_map.get("graphContainer")
        graphs_key = field_map.get("graphContainer.graphs")
        items_key = field_map.get("graphContainer.graphs.items")
        if not mq_cont_key or not mq_id_key or not gc_key or not graphs_key or not items_key:
            return False
        mq_cont = doc.get(mq_cont_key)
        gc_val = doc.get(gc_key)
        if not isinstance(mq_cont, dict) or not isinstance(gc_val, dict):
            return False
        if not is_strict_int(mq_id := mq_cont.get(mq_id_key)) or mq_id <= 0:
            return False
        graphs = gc_val.get(graphs_key)
        if not is_strict_dict_list(graphs) or not graphs:
            return False
        return any(
            is_strict_dict_list(items := graph.get(items_key)) and bool(items) for graph in graphs
        )
    if source_group == schema_models.BINOUTPUT_VOICE_ITEMS_GROUP:
        trig_key = field_map.get("gameTrigger")
        arg_key = field_map.get("gameTriggerArgs")
        src_key = field_map.get("sourceNames")
        if not trig_key or not arg_key or not src_key:
            return False
        if doc.get(trig_key) not in _VOICE_TRIGGERS:
            return False
        if not is_strict_int(arg_val := doc.get(arg_key)) or arg_val <= 0:
            return False
        src_val = doc.get(src_key)
        return is_strict_dict_list(src_val) and bool(src_val)
    if source_group == schema_models.BINOUTPUT_BLOSSOM_GROUP:
        id_key = field_map.get("id")
        npc_key = field_map.get("npcId")
        load_key = field_map.get("loadType")
        if not id_key or not npc_key or not load_key:
            return False
        return (
            is_strict_int(doc.get(id_key))
            and doc.get(load_key) == "TALK_BLOSSOM"
            and isinstance(npc_val := doc.get(npc_key), list)
            and bool(npc_val)
            and _all_of(npc_val, int)
        )
    if (rule := _ACTIVE_DOC_RULES.get(source_group)) is None:
        return True
    int_field, list_field, require_non_empty = rule
    if int_field is not None:
        int_key = field_map.get(int_field)
        if not int_key or not is_strict_int(doc.get(int_key)):
            return False
    list_key = field_map.get(list_field)
    if not (
        bool(list_key)
        and is_strict_dict_list(val := doc.get(list_key))
        and (bool(val) or not require_non_empty)
    ):
        return False
    if required_element_keys and val:
        return all(all(req_key in item for req_key in required_element_keys) for item in val)
    return True


def select_dominant_binoutput_docs(
    docs: Sequence[dict[str, object]],
) -> tuple[list[dict[str, object]], str]:
    key_counts: Counter[str] = Counter()
    docs_by_key: dict[str, list[dict[str, object]]] = {}
    for doc in docs:
        for key, val in doc.items():
            if val and is_strict_dict_list(val):
                key_counts[key] += 1
                docs_by_key.setdefault(key, []).append(doc)
    if not key_counts:
        raise schema_models.SchemaError(
            "No non-empty list[dict] container key found in BinOutput sample"
        )
    dominant_key = min(key_counts, key=lambda key: (-key_counts[key], key))
    return docs_by_key[dominant_key], dominant_key


def int_hit_stats(
    rows: Sequence[Mapping[str, object]],
    key: str,
    target_ids: set[int],
    *,
    divisor: int = 1,
    positive_only: bool = True,
    strict_int: bool = False,
) -> tuple[int, int, float]:
    non_zero = matched = 0
    if strict_int and divisor == 1:
        for row in rows:
            val = row.get(key)
            if type(val) is int and (val > 0 if positive_only else val):
                non_zero += 1
                matched += val in target_ids
        return non_zero, matched, (matched / non_zero if non_zero else 0.0)
    for row in rows:
        val = row.get(key)
        if not isinstance(val, int) or (not strict_int and isinstance(val, bool)):
            continue
        if (val <= 0) if positive_only else (val == 0):
            continue
        non_zero += 1
        if (val // divisor if divisor > 1 else val) in target_ids:
            matched += 1
    return non_zero, matched, (matched / non_zero if non_zero else 0.0)


def int_list_fk_stats(
    rows: Sequence[Mapping[str, object]],
    key: str,
    target_ids: set[int],
    *,
    strict_int_list: bool = False,
) -> tuple[int, int, float]:
    non_empty = hits = 0
    for row in rows:
        val = row.get(key)
        if not isinstance(val, list) or not val:
            continue
        if not strict_int_list and not all(is_strict_int(item) for item in val):
            continue
        non_empty += 1
        if any(item in target_ids for item in val):
            hits += 1
    return non_empty, hits, (hits / non_empty if non_empty else 0.0)


def textmap_avg_length(
    rows: Sequence[Mapping[str, object]], key: str, textmap_lengths: TextMapLengths
) -> float:
    total_len = count = 0
    lookup = textmap_lengths.get
    for row in rows:
        val = row.get(key)
        if is_strict_int(val) and val != 0 and (length := lookup(val)) is not None:
            total_len += length
            count += 1
    return (total_len / count) if count else 0.0


def snapshot_has_excel_table(snapshot: Snapshot, table_path: str) -> bool:
    if "*" in table_path:
        return any(
            fnmatch.fnmatchcase(file_path, table_path)
            for file_path in snapshot.list_files("ExcelBinOutput")
        )
    return snapshot.has_file(table_path)


def snapshot_has_dialogue_sources(snapshot: Snapshot) -> bool:
    if not (
        snapshot_has_excel_table(snapshot, schema_models.NPC_TABLE)
        and snapshot_has_excel_table(snapshot, schema_models.MAIN_QUEST_TABLE)
        and snapshot_has_excel_table(snapshot, schema_models.TALK_EXCEL_TABLE)
    ):
        return False
    dialogue_reader = snapshot.open_dialogue_reader()
    return bool(
        list_binoutput_group_files(dialogue_reader, schema_models.BINOUTPUT_TALK_GROUP)
        and list_binoutput_group_files(dialogue_reader, schema_models.BINOUTPUT_QUEST_GROUP)
    )


def _all_of(items: Sequence[object], elem: type) -> bool:
    _type, no_bool = type, elem is int
    for item in items:
        if _type(item) is not elem and (
            not isinstance(item, elem) or (no_bool and isinstance(item, bool))
        ):
            return False
    return True


def _value_kind_mask(val: object) -> int:
    if isinstance(val, bool):
        return 128
    if isinstance(val, int):
        return 66
    if isinstance(val, str):
        return 65
    if isinstance(val, dict):
        return 16
    if not isinstance(val, list):
        return 0
    if not val:
        return 300
    first = val[0]
    if is_strict_int(first):
        return 4 if _all_of(val, int) else 0
    if isinstance(first, str):
        return 8 if _all_of(val, str) else 0
    if isinstance(first, dict):
        return 32 if _all_of(val, dict) else 0
    if isinstance(first, list):
        return 256 if all(is_strict_dict_list(item) for item in val) else 0
    return 0


class SourceProfile:
    __slots__ = ("_keys_by_kind", "keys", "kind_masks", "row_count")

    def __init__(self, rows: Sequence[Mapping[str, object]]) -> None:
        masks: dict[str, int] = {}
        _type, _int, _str, _dict, _list, _bool = type, int, str, dict, list, bool
        for row in rows:
            for key, val in row.items():
                cur = masks.get(key)
                if cur is None:
                    masks[key] = -1 if val is None else _value_kind_mask(val)
                elif cur == 0 or val is None:
                    continue
                elif cur == 128:
                    if _type(val) is not _bool:
                        masks[key] = 0
                elif cur == 66:
                    if _type(val) is _int or is_strict_int(val):
                        continue
                    masks[key] = 64 if isinstance(val, _str) else 0
                elif cur == 65:
                    if _type(val) is _str or isinstance(val, _str):
                        continue
                    masks[key] = 64 if is_strict_int(val) else 0
                elif cur == 64:
                    if not (isinstance(val, _str) or is_strict_int(val)):
                        masks[key] = 0
                elif cur == 16:
                    if _type(val) is not _dict and not isinstance(val, _dict):
                        masks[key] = 0
                elif cur == 256:
                    if not is_strict_dict_list_list(val):
                        masks[key] = 0
                elif cur in (4, 8, 32):
                    if not isinstance(val, _list) or (
                        val and not _all_of(val, _int if cur == 4 else _str if cur == 8 else _dict)
                    ):
                        masks[key] = 0
                elif cur == -1:
                    masks[key] = _value_kind_mask(val)
                elif not (_type(val) is _list and not val):
                    masks[key] = cur & _value_kind_mask(val)
        self.kind_masks = {key: (0 if mask == -1 else mask) for key, mask in masks.items()}
        self.keys, self.row_count = tuple(self.kind_masks), len(rows)
        self._keys_by_kind: dict[schema_models.FieldKind, tuple[str, ...]] = {}

    def matches_kind(self, key: str, kind: schema_models.FieldKind) -> bool:
        return bool(self.kind_masks.get(key, 0) & _KIND_INFO[kind][0])

    def keys_of_kind(self, kind: schema_models.FieldKind) -> tuple[str, ...]:
        if (cached := self._keys_by_kind.get(kind)) is None:
            bit = _KIND_INFO[kind][0]
            cached = self._keys_by_kind[kind] = tuple(
                key for key in self.keys if self.kind_masks[key] & bit
            )
        return cached


def field_matches_kind(
    rows: Sequence[Mapping[str, object]], key: str, kind: schema_models.FieldKind
) -> bool:
    seen, (_, elem, is_list) = False, _KIND_INFO[kind]
    if kind == "bool":
        for row in rows:
            if (val := row.get(key)) is None:
                continue
            seen = True
            if type(val) is not bool:
                return False
        return seen
    if kind == "dict_list_list":
        for row in rows:
            if (val := row.get(key)) is None:
                continue
            seen = True
            if not is_strict_dict_list_list(val):
                return False
        return seen
    if kind == "str_or_int":
        for row in rows:
            if (val := row.get(key)) is None:
                continue
            seen = True
            if not (isinstance(val, str) or is_strict_int(val)):
                return False
        return seen
    no_bool = elem is int
    for row in rows:
        if (val := row.get(key)) is None:
            continue
        seen = True
        if is_list:
            if not isinstance(val, list) or (val and not _all_of(val, elem)):
                return False
        elif type(val) is not elem and (
            not isinstance(val, elem) or (no_bool and isinstance(val, bool))
        ):
            return False
    return seen


class SnapshotDataCache:
    def __init__(self, snapshot: Snapshot) -> None:
        self.snapshot = snapshot
        self._textmap_keys: set[int] | None = None
        self._textmap_lengths: TextMapLengths | None = None
        self._excel_rows: dict[str, list[dict[str, object]]] = {}
        self._dialogue_reader: SnapshotReader | None = None
        self._binoutput_files: dict[str, tuple[str, ...]] = {}
        self._binoutput_docs: dict[tuple[str, int | None], list[tuple[str, dict[str, object]]]] = {}
        self._storyboard_stems: set[int] | None = None
        self._free_group_talk_ids: set[int] | None = None
        self._source_profiles: dict[int, tuple[Sequence[Mapping[str, object]], SourceProfile]] = {}

    def textmap_keys_and_lengths(
        self, *, include_lengths: bool = True
    ) -> tuple[set[int], TextMapLengths]:
        if self._textmap_keys is None or (include_lengths and self._textmap_lengths is None):
            keys: set[int] = set()
            textmap_files = [
                file_path
                for file_path in self.snapshot.list_files("TextMap")
                if TEXTMAP_FILE_RE.match(file_path)
            ]
            chs_paths = [file_path for file_path in textmap_files if "CHS" in file_path]
            all_paths = chs_paths + [
                file_path for file_path in textmap_files if "CHS" not in file_path
            ]
            chs_maps, en_maps = list[dict[int, str]](), list[dict[int, str]]()
            for idx, blob in enumerate(read_bytes_batch(self.snapshot.primary_reader, all_paths)):
                raw = blob.removeprefix(UTF8_BOM_BYTES)
                try:
                    decoded = _TEXTMAP_INT_STR_DECODER.decode(raw)
                except msgspec.ValidationError:
                    try:
                        fallback = _DOC_DECODER.decode(raw)
                    except msgspec.DecodeError:
                        continue
                    decoded = {
                        int(key): val
                        for key, val in fallback.items()
                        if isinstance(val, str) and is_ascii_int(key, allow_negative=True)
                    }
                except msgspec.DecodeError:
                    continue
                keys.update(decoded)
                if include_lengths and decoded:
                    (chs_maps if idx < len(chs_paths) else en_maps).append(decoded)
            self._textmap_keys = keys
            if include_lengths:
                self._textmap_lengths = TextMapLengths(tuple(reversed(chs_maps)) + tuple(en_maps))
        return self._textmap_keys, self._textmap_lengths or _EMPTY_LENGTHS

    def _decode_rows(self, raw_blob: bytes, path: str) -> list[dict[str, object]]:
        try:
            return _ROWS_DECODER.decode(raw_blob.removeprefix(UTF8_BOM_BYTES))
        except msgspec.DecodeError as exc:
            raise schema_models.SchemaError(
                f"Failed to decode {path!r} in snapshot {self.snapshot.version.label}: {exc}"
            ) from exc

    def preload_excel_tables(self, table_paths: Sequence[str]) -> None:
        to_load = [
            table_path
            for table_path in table_paths
            if "*" not in table_path
            and table_path not in self._excel_rows
            and self.snapshot.has_file(table_path)
        ]
        for path, blob in zip(
            to_load, read_bytes_batch(self.snapshot.primary_reader, to_load), strict=True
        ):
            try:
                if rows := _ROWS_DECODER.decode(blob.removeprefix(UTF8_BOM_BYTES)):
                    self._excel_rows[path] = rows
            except msgspec.DecodeError:
                continue

    def has_excel_table(self, table_path: str) -> bool:
        return table_path in self._excel_rows or snapshot_has_excel_table(self.snapshot, table_path)

    def excel_rows(self, table_path: str) -> list[dict[str, object]]:
        if table_path in self._excel_rows:
            return self._excel_rows[table_path]
        version_label = self.snapshot.version.label
        if "*" in table_path:
            matched = [
                file_path
                for file_path in self.snapshot.list_files("ExcelBinOutput")
                if fnmatch.fnmatchcase(file_path, table_path)
            ]
            if not matched:
                raise schema_models.SchemaError(
                    f"No Excel tables matching {table_path!r} in snapshot {version_label}"
                )
            rows = [
                row
                for file_path, blob in zip(
                    matched, read_bytes_batch(self.snapshot.primary_reader, matched), strict=True
                )
                for row in self._decode_rows(blob, file_path)
            ]
        else:
            if not self.snapshot.has_file(table_path):
                raise schema_models.SchemaError(
                    f"Table {table_path!r} missing in snapshot {version_label}"
                )
            rows = self._decode_rows(self.snapshot.read_bytes(table_path), table_path)
        if not rows:
            raise schema_models.SchemaError(
                f"Table {table_path!r} is empty in snapshot {version_label}"
            )
        self._excel_rows[table_path] = rows
        return rows

    def has_source_profile(self, rows: Sequence[Mapping[str, object]]) -> bool:
        cached = self._source_profiles.get(id(rows))
        return cached is not None and cached[0] is rows

    def source_profile(self, rows: Sequence[Mapping[str, object]]) -> SourceProfile:
        if (cached := self._source_profiles.get(id(rows))) is not None and cached[0] is rows:
            return cached[1]
        profile = SourceProfile(rows)
        self._source_profiles[id(rows)] = (rows, profile)
        return profile

    def has_binoutput_group(self, source_group: str) -> bool:
        return bool(self.binoutput_group_files(source_group))

    def binoutput_group_files(self, source_group: str) -> tuple[str, ...]:
        if source_group not in self._binoutput_files:
            self._dialogue_reader = self._dialogue_reader or self.snapshot.open_dialogue_reader()
            self._binoutput_files[source_group] = list_binoutput_group_files(
                self._dialogue_reader, source_group
            )
        return self._binoutput_files[source_group]

    def binoutput_group_docs(
        self, source_group: str, *, max_files: int | None = None
    ) -> list[tuple[str, dict[str, object]]]:
        key = (source_group, max_files)
        if key in self._binoutput_docs:
            return self._binoutput_docs[key]
        if not (all_files := self.binoutput_group_files(source_group)):
            raise schema_models.SchemaError(f"No files found for BinOutput group {source_group!r}")
        selected_files = (
            [all_files[int(idx * len(all_files) / max_files)] for idx in range(max_files)]
            if max_files is not None and len(all_files) > max_files
            else list(all_files)
        )
        assert self._dialogue_reader is not None
        docs: list[tuple[str, dict[str, object]]] = []
        is_voice_items = source_group == schema_models.BINOUTPUT_VOICE_ITEMS_GROUP
        for path, raw in zip(
            selected_files,
            read_bytes_batch(self._dialogue_reader, selected_files),
            strict=True,
        ):
            try:
                decoded = _DOC_DECODER.decode(raw.removeprefix(UTF8_BOM_BYTES))
            except msgspec.DecodeError:
                continue
            if is_voice_items:
                for entry in decoded.values():
                    if isinstance(entry, dict):
                        docs.append((path, entry))
            else:
                docs.append((path, decoded))
        if not docs:
            raise schema_models.SchemaError(
                f"No valid JSON object files decoded for BinOutput group {source_group!r}"
            )
        self._binoutput_docs[key] = docs
        return docs

    def storyboard_stems(self) -> set[int]:
        if self._storyboard_stems is None:
            self._storyboard_stems = {
                int(stem)
                for path in self.binoutput_group_files(schema_models.BINOUTPUT_STORYBOARD_GROUP)
                if is_ascii_int(stem := Path(path).stem)
            }
        return self._storyboard_stems

    def free_group_talk_ids(self) -> set[int]:
        if self._free_group_talk_ids is None:
            self._free_group_talk_ids = {
                tid
                for path in self.binoutput_group_files(schema_models.BINOUTPUT_TALK_GROUP)
                if path.startswith("BinOutput/Talk/FreeGroup/")
                and is_ascii_int(stem := Path(path).stem)
                and (tid := int(stem)) >= 1000
            }
        return self._free_group_talk_ids

    def npc_other_talk_ids(self, talk_id_key: str) -> set[int]:
        other_paths = [
            path
            for path in self.binoutput_group_files(schema_models.BINOUTPUT_TALK_GROUP)
            if path.startswith("BinOutput/Talk/NpcOther/")
        ]
        if not other_paths:
            return set()
        assert self._dialogue_reader is not None
        ids: set[int] = set()
        for raw in read_bytes_batch(self._dialogue_reader, other_paths):
            try:
                doc = _DOC_DECODER.decode(raw.removeprefix(UTF8_BOM_BYTES))
            except msgspec.DecodeError:
                continue
            val = doc.get(talk_id_key)
            if not is_strict_int(val) and talk_id_key != "talkId":
                val = doc.get("talkId")
            if is_strict_int(val) and val > 0:
                ids.add(val)
        return ids
