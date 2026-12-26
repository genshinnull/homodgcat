from __future__ import annotations

import atexit
import fnmatch
import itertools
import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TypeGuard, cast, override

import msgspec

from homodgcat.core.types import (
    LOCALES,
    TEXTMAP_FILE_RE,
    UTF8_BOM_BYTES,
    CloseableMixin,
    Locale,
    is_ascii_int,
)
from homodgcat.schemas import models as schema_models
from homodgcat.sources.base import SnapshotReader, read_bytes_batch
from homodgcat.sources.git_reader import GitRepoSession
from homodgcat.sources.timeline import Snapshot

_ROWS_DECODER = msgspec.json.Decoder(list[dict[str, object]])
_DOC_DECODER = msgspec.json.Decoder(dict[str, object])
_VOICE_ITEMS_DECODER = msgspec.json.Decoder(dict[str, dict[str, object]])
_TEXTMAP_INT_STR_DECODER = msgspec.json.Decoder(dict[int, str])
_PROFILE_SLOW = object()
_PROFILE_LIST_INT = object()
_PROFILE_LIST_STR = object()
_PROFILE_LIST_DICT = object()
_PROFILE_LIST_EMPTY = object()
_REPEAT = itertools.repeat
_CHAIN_FROM_ITERABLE = itertools.chain.from_iterable
_DICT_GET = dict.get

_worker_git_sessions: dict[str, GitRepoSession] = {}
_worker_git_cleanup_flag: list[bool] = []


def _close_worker_git_sessions() -> None:
    for session in list(_worker_git_sessions.values()):
        session.close()
    _worker_git_sessions.clear()


def get_worker_git_session(repo_path: str) -> GitRepoSession:
    if not _worker_git_cleanup_flag:
        _worker_git_cleanup_flag.append(True)
        atexit.register(_close_worker_git_sessions)
    if (session := _worker_git_sessions.get(repo_path)) is None:
        session = _worker_git_sessions[repo_path] = GitRepoSession(repo_path)
    return session


_TEXTMAP_PRIMARY_RE: dict[Locale, re.Pattern[str]] = {
    "CHS": re.compile(r"^Text(?:Map)?CHS(?:_\d+)?\.json$"),
    "EN": re.compile(r"^Text(?:Map)?EN(?:_\d+)?\.json$"),
}
_TEXTMAP_MEDIUM_RE: dict[Locale, re.Pattern[str]] = {
    "CHS": re.compile(r"^(?:Text(?:Map)?_Medium_?CHS|Text(?:Map)?CHS_Medium)(?:_\d+)?\.json$"),
    "EN": re.compile(r"^(?:Text(?:Map)?_Medium_?EN|Text(?:Map)?EN_Medium)(?:_\d+)?\.json$"),
}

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

_EQUIP_TITLE_TABLES: tuple[tuple[str, str], ...] = (
    (schema_models.WEAPON_TABLE, "storyId"),
    (schema_models.RELIQUARY_TABLE, "storyId"),
    (schema_models.AVATAR_COSTUME_TABLE, "itemId"),
    (schema_models.AVATAR_FLYCLOAK_TABLE, "materialId"),
)


def is_strict_int(val: object) -> TypeGuard[int]:
    return type(val) is int or (isinstance(val, int) and not isinstance(val, bool))


def is_strict_dict_list(val: object) -> TypeGuard[list[dict[str, object]]]:
    if type(val) is not list and not isinstance(val, list):
        return False
    _type, _dict = type, dict
    for item in val:
        if _type(item) is _dict:
            continue
        if not isinstance(item, _dict):
            return False
    return True


def is_strict_dict_list_list(val: object) -> TypeGuard[list[list[dict[str, object]]]]:
    if type(val) is not list and not isinstance(val, list):
        return False
    _type, _list, _dict = type, list, dict
    for grp in val:
        if _type(grp) is not _list and not isinstance(grp, _list):
            return False
        for item in grp:
            if _type(item) is not _dict and not isinstance(item, _dict):
                return False
    return True


def collect_int_ids(
    rows: Sequence[Mapping[str, object]], key: str, *, positive_only: bool = False
) -> set[int]:
    if not rows:
        return set()
    _type, _int = type, int
    if _type(rows[0]) is dict:
        dict_rows = cast("Sequence[dict[str, object]]", rows)
        vals = set(map(_DICT_GET, dict_rows, _REPEAT(key), strict=False))
        vals.discard(None)
        if positive_only:
            return {
                val
                for val in vals
                if (_type(val) is _int or (isinstance(val, _int) and not isinstance(val, bool)))
                and val > 0
            }
        return {
            val
            for val in vals
            if _type(val) is _int or (isinstance(val, _int) and not isinstance(val, bool))
        }
    out: set[int] = set()
    add = out.add
    if positive_only:
        for row in rows:
            val = row.get(key)
            if _type(val) is _int:
                if val > 0:
                    add(val)
            elif isinstance(val, _int) and not isinstance(val, bool) and val > 0:
                add(val)
    else:
        for row in rows:
            val = row.get(key)
            if _type(val) is _int or (isinstance(val, _int) and not isinstance(val, bool)):
                add(val)
    return out


def has_prefix_values(rows: Sequence[Mapping[str, object]], key: str, prefix: str) -> bool:
    if not rows:
        return False
    _type, _str = type, str
    if _type(rows[0]) is dict:
        dict_rows = cast("Sequence[dict[str, object]]", rows)
        for val in filter(None, map(_DICT_GET, dict_rows, _REPEAT(key), strict=False)):
            if _type(val) is _str:
                if val.startswith(prefix):
                    return True
            elif isinstance(val, _str) and val.startswith(prefix):
                return True
        return False
    for row in rows:
        val = row.get(key)
        if _type(val) is _str:
            if val.startswith(prefix):
                return True
        elif isinstance(val, _str) and val.startswith(prefix):
            return True
    return False


def keys_with_prefix(
    rows: Sequence[Mapping[str, object]], keys: Sequence[str], prefix: str
) -> list[str]:
    if not keys or not rows:
        return []
    if len(keys) == 1:
        return [keys[0]] if has_prefix_values(rows, keys[0], prefix) else []
    _type, _str = type, str
    rem_list = list(keys)
    found: set[str] = set()
    for row in rows:
        if len(rem_list) == 1:
            k0 = rem_list[0]
            val = row.get(k0)
            if val is None:
                continue
            if _type(val) is _str:
                if val.startswith(prefix):
                    found.add(k0)
                    break
            elif isinstance(val, _str) and val.startswith(prefix):
                found.add(k0)
                break
            continue
        matched_any = False
        for k in rem_list:
            val = row.get(k)
            if val is None:
                continue
            if _type(val) is _str:
                if val.startswith(prefix):
                    found.add(k)
                    matched_any = True
            elif isinstance(val, _str) and val.startswith(prefix):
                found.add(k)
                matched_any = True
        if matched_any:
            rem_list = [k for k in rem_list if k not in found]
            if not rem_list:
                break
    return [key for key in keys if key in found]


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
    __slots__ = ("_en_loaded", "_en_loader", "_known_keys", "_maps")

    def __init__(
        self,
        maps: tuple[dict[int, str], ...] = (),
        *,
        en_loader: Callable[[], tuple[dict[int, str], ...]] | None = None,
        known_keys: set[int] | None = None,
    ) -> None:
        self._maps = maps
        self._en_loader = en_loader
        self._en_loaded = en_loader is None
        self._known_keys = known_keys

    def __bool__(self) -> bool:
        return bool(self._maps) or self._en_loader is not None

    def get(self, key: int) -> int | None:
        for textmap in self._maps:
            if (val := textmap.get(key)) is not None:
                return len(val)
        if not self._en_loaded:
            if self._known_keys is not None and key not in self._known_keys:
                return None
            self._en_loaded = True
            loader = self._en_loader
            self._en_loader = None
            if loader is not None and (extra := loader()):
                self._maps = self._maps + extra
                for textmap in extra:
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


def extract_nested_rows_for_kind(
    rows: Sequence[Mapping[str, object]], raw_key: str, kind_mask: int
) -> list[dict[str, object]]:
    if not rows or kind_mask == 300:
        return []
    is_dict_rows = type(rows[0]) is dict
    if kind_mask == 32:
        if is_dict_rows:
            dict_rows = cast("Sequence[dict[str, object]]", rows)
            return list(
                _CHAIN_FROM_ITERABLE(
                    cast(
                        "Sequence[list[dict[str, object]]]",
                        filter(None, map(_DICT_GET, dict_rows, _REPEAT(raw_key), strict=False)),
                    )
                )
            )
        out: list[dict[str, object]] = []
        extend = out.extend
        for row in rows:
            val = row.get(raw_key)
            if isinstance(val, list) and val:
                extend(val)
        return out
    if kind_mask == 256:
        if is_dict_rows:
            dict_rows = cast("Sequence[dict[str, object]]", rows)
            return list(
                _CHAIN_FROM_ITERABLE(
                    _CHAIN_FROM_ITERABLE(
                        cast(
                            "Sequence[list[list[dict[str, object]]]]",
                            filter(None, map(_DICT_GET, dict_rows, _REPEAT(raw_key), strict=False)),
                        )
                    )
                )
            )
        out = []
        extend = out.extend
        for row in rows:
            val = row.get(raw_key)
            if isinstance(val, list) and val:
                for sub in val:
                    if isinstance(sub, list) and sub:
                        extend(sub)
        return out
    if kind_mask == 16:
        if is_dict_rows:
            dict_rows = cast("Sequence[dict[str, object]]", rows)
            return [
                cast("dict[str, object]", val)
                for val in map(_DICT_GET, dict_rows, _REPEAT(raw_key), strict=False)
                if val is not None
            ]
        return [val for row in rows if isinstance(val := row.get(raw_key), dict)]
    return extract_nested_rows(rows, (raw_key,))


def extract_nested_rows(
    rows: Sequence[Mapping[str, object]], container_raw_keys: Sequence[str]
) -> list[dict[str, object]]:
    if not container_raw_keys:
        return [row if isinstance(row, dict) else dict(row) for row in rows]
    _list, _dict = list, dict
    current: Sequence[Mapping[str, object]] = rows
    result: list[dict[str, object]] = []
    for raw_key in container_raw_keys:
        next_rows: list[dict[str, object]] = []
        add_row = next_rows.append
        for row in current:
            if (val := row.get(raw_key)) is None:
                continue
            if isinstance(val, _list):
                for item in val:
                    if isinstance(item, _dict):
                        add_row(item)
                    elif isinstance(item, _list):
                        for sub_item in item:
                            if isinstance(sub_item, _dict):
                                add_row(sub_item)
            elif isinstance(val, _dict):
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
        for grp in groups:
            for action in grp:
                if action.get(type_key) == "DIALOG" and is_strict_int(action.get(dialog_key)):
                    return True
        return False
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


def filter_active_binoutput_docs(
    docs: Sequence[dict[str, object]],
    source_group: str,
    field_map: Mapping[str, str],
    required_element_keys: Sequence[str] = (),
) -> list[dict[str, object]]:
    _type, _int, _list, _dict = type, int, list, dict
    if source_group == schema_models.BINOUTPUT_VOICE_ITEMS_GROUP:
        trig_key = field_map.get("gameTrigger")
        arg_key = field_map.get("gameTriggerArgs")
        src_key = field_map.get("sourceNames")
        if not trig_key or not arg_key or not src_key:
            return []
        triggers = _VOICE_TRIGGERS
        out: list[dict[str, object]] = []
        add = out.append
        for doc in docs:
            if doc.get(trig_key) not in triggers:
                continue
            arg_val = doc.get(arg_key)
            if _type(arg_val) is _int:
                if arg_val <= 0:
                    continue
            elif not is_strict_int(arg_val) or arg_val <= 0:
                continue
            src_val = doc.get(src_key)
            if _type(src_val) is _list and src_val:
                ok = True
                for item in src_val:
                    if _type(item) is not _dict and not isinstance(item, _dict):
                        ok = False
                        break
                if ok:
                    add(doc)
            elif is_strict_dict_list(src_val) and src_val:
                add(doc)
        return out
    if source_group == schema_models.BINOUTPUT_INTERACTION_GROUP:
        group_key = field_map.get("group")
        type_key = field_map.get("group.type")
        dialog_key = field_map.get("group.dialogID")
        if not group_key or not type_key or not dialog_key:
            return []
        out = []
        add = out.append
        for doc in docs:
            groups = doc.get(group_key)
            if not groups or not is_strict_dict_list_list(groups):
                continue
            found_dialog = False
            for grp in groups:
                for action in grp:
                    if action.get(type_key) == "DIALOG":
                        dv = action.get(dialog_key)
                        if _type(dv) is _int or is_strict_int(dv):
                            found_dialog = True
                            break
                if found_dialog:
                    break
            if found_dialog:
                add(doc)
        return out
    if (rule := _ACTIVE_DOC_RULES.get(source_group)) is not None:
        int_field, list_field, require_non_empty = rule
        int_key = field_map.get(int_field) if int_field is not None else None
        list_key = field_map.get(list_field)
        if (int_field is not None and not int_key) or not list_key:
            return []
        req_keys = tuple(required_element_keys)
        out = []
        add = out.append
        for doc in docs:
            if int_key is not None:
                iv = doc.get(int_key)
                if _type(iv) is not _int and not is_strict_int(iv):
                    continue
            val = doc.get(list_key)
            if not is_strict_dict_list(val) or (require_non_empty and not val):
                continue
            if req_keys and val and not all(all(rk in item for rk in req_keys) for item in val):
                continue
            add(doc)
        return out
    return [
        doc
        for doc in docs
        if is_active_binoutput_doc(
            doc, source_group, field_map, required_element_keys=required_element_keys
        )
    ]


def select_dominant_binoutput_docs(
    docs: Sequence[dict[str, object]],
) -> tuple[list[dict[str, object]], str]:
    key_counts: Counter[str] = Counter()
    docs_by_key: dict[str, list[dict[str, object]]] = {}
    _type, _list = type, list
    for doc in docs:
        for key, val in doc.items():
            if val and (_type(val) is _list or isinstance(val, _list)) and is_strict_dict_list(val):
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
    if not rows:
        return 0, 0, 0.0
    non_zero = matched = 0
    _type, _int = type, int
    if strict_int and divisor == 1:
        if _type(rows[0]) is dict:
            dict_rows = cast("Sequence[dict[str, object]]", rows)
            nz = cast(
                "list[int]",
                list(filter(None, map(_DICT_GET, dict_rows, _REPEAT(key), strict=False))),
            )
            if not nz:
                return 0, 0, 0.0
            if positive_only and min(nz) <= 0:
                nz = [val for val in nz if val > 0]
                if not nz:
                    return 0, 0, 0.0
            non_zero = len(nz)
            matched = sum(map(target_ids.__contains__, nz))
            return non_zero, matched, matched / non_zero
        if positive_only:
            for row in rows:
                if (val := row.get(key)) and _type(val) is _int and val > 0:
                    non_zero += 1
                    if val in target_ids:
                        matched += 1
        else:
            for row in rows:
                if (val := row.get(key)) and _type(val) is _int:
                    non_zero += 1
                    if val in target_ids:
                        matched += 1
        return non_zero, matched, (matched / non_zero if non_zero else 0.0)
    if divisor == 1:
        if positive_only:
            for row in rows:
                val = row.get(key)
                if _type(val) is _int:
                    if val > 0:
                        non_zero += 1
                        if val in target_ids:
                            matched += 1
                elif (
                    isinstance(val, _int) and (strict_int or not isinstance(val, bool)) and val > 0
                ):
                    non_zero += 1
                    if val in target_ids:
                        matched += 1
        else:
            for row in rows:
                val = row.get(key)
                if _type(val) is _int:
                    if val:
                        non_zero += 1
                        if val in target_ids:
                            matched += 1
                elif isinstance(val, _int) and (strict_int or not isinstance(val, bool)) and val:
                    non_zero += 1
                    if val in target_ids:
                        matched += 1
        return non_zero, matched, (matched / non_zero if non_zero else 0.0)
    for row in rows:
        val = row.get(key)
        if _type(val) is not _int and (
            not isinstance(val, _int) or (not strict_int and isinstance(val, bool))
        ):
            continue
        if (val <= 0) if positive_only else (val == 0):
            continue
        non_zero += 1
        if (val // divisor) in target_ids:
            matched += 1
    return non_zero, matched, (matched / non_zero if non_zero else 0.0)


def int_list_fk_stats(
    rows: Sequence[Mapping[str, object]],
    key: str,
    target_ids: set[int],
    *,
    strict_int_list: bool = False,
) -> tuple[int, int, float]:
    if not rows:
        return 0, 0, 0.0
    non_empty = hits = 0
    _type, _list, _int = type, list, int
    if strict_int_list:
        if _type(rows[0]) is dict:
            dict_rows = cast("Sequence[dict[str, object]]", rows)
            lists = cast(
                "list[list[int]]",
                list(filter(None, map(_DICT_GET, dict_rows, _REPEAT(key), strict=False))),
            )
            if not lists:
                return 0, 0, 0.0
            non_empty = len(lists)
            hits = non_empty - sum(map(target_ids.isdisjoint, lists))
            return non_empty, hits, hits / non_empty
        for row in rows:
            if (val := row.get(key)) and isinstance(val, _list):
                non_empty += 1
                for item in val:
                    if item in target_ids:
                        hits += 1
                        break
        return non_empty, hits, (hits / non_empty if non_empty else 0.0)
    for row in rows:
        val = row.get(key)
        if _type(val) is not _list and not isinstance(val, _list):
            continue
        if not val:
            continue
        valid = True
        hit = False
        for item in val:
            if _type(item) is not _int and not is_strict_int(item):
                valid = False
                break
            if not hit and item in target_ids:
                hit = True
        if valid:
            non_empty += 1
            if hit:
                hits += 1
    return non_empty, hits, (hits / non_empty if non_empty else 0.0)


def textmap_avg_length(
    rows: Sequence[Mapping[str, object]], key: str, textmap_lengths: TextMapLengths
) -> float:
    total_len = count = 0
    lookup = textmap_lengths.get
    _type, _int = type, int
    for row in rows:
        val = row.get(key)
        if _type(val) is _int:
            if val != 0 and (length := lookup(val)) is not None:
                total_len += length
                count += 1
        elif is_strict_int(val) and val != 0 and (length := lookup(val)) is not None:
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


def snapshot_has_dialogue_excel_sources(snapshot: Snapshot) -> bool:
    return (
        snapshot_has_excel_table(snapshot, schema_models.NPC_TABLE)
        and snapshot_has_excel_table(snapshot, schema_models.MAIN_QUEST_TABLE)
        and snapshot_has_excel_table(snapshot, schema_models.TALK_EXCEL_TABLE)
    )


def snapshot_has_dialogue_sources(snapshot: Snapshot) -> bool:
    if not snapshot_has_dialogue_excel_sources(snapshot):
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


def _list_kind_mask(val: list[object]) -> int:
    if not val:
        return 300
    first = val[0]
    _type = type
    ft = _type(first)
    if ft is int:
        for item in val:
            if _type(item) is not int and not is_strict_int(item):
                return 0
        return 4
    if ft is str:
        for item in val:
            if _type(item) is not str and not isinstance(item, str):
                return 0
        return 8
    if ft is dict:
        for item in val:
            if _type(item) is not dict and not isinstance(item, dict):
                return 0
        return 32
    if ft is list:
        return 256 if is_strict_dict_list_list(val) else 0
    if is_strict_int(first):
        return 4 if _all_of(val, int) else 0
    if isinstance(first, str):
        return 8 if _all_of(val, str) else 0
    if isinstance(first, dict):
        return 32 if _all_of(val, dict) else 0
    if isinstance(first, list):
        return 256 if is_strict_dict_list_list(val) else 0
    return 0


def _value_kind_mask(val: object) -> int:
    t = type(val)
    if t is int:
        return 66
    if t is str:
        return 65
    if t is dict:
        return 16
    if isinstance(val, list):
        return _list_kind_mask(val)
    if t is bool:
        return 128
    if t is float:
        return 0
    if isinstance(val, bool):
        return 128
    if isinstance(val, int):
        return 66
    if isinstance(val, str):
        return 65
    if isinstance(val, dict):
        return 16
    return 0


class SourceProfile:
    __slots__ = ("_keys_by_kind", "keys", "kind_masks", "row_count")

    def __init__(self, rows: Sequence[Mapping[str, object]]) -> None:
        masks: dict[str, int] = {}
        fast: dict[str, object] = {}
        _type, _int, _str, _dict, _list, _bool, _float = type, int, str, dict, list, bool, float
        _slow = _PROFILE_SLOW
        _list_int = _PROFILE_LIST_INT
        _list_str = _PROFILE_LIST_STR
        _list_dict = _PROFILE_LIST_DICT
        _list_empty = _PROFILE_LIST_EMPTY
        for row in rows:
            for key, val in row.items():
                try:
                    exp = fast[key]
                except KeyError:
                    if val is None:
                        masks[key] = -1
                        fast[key] = _slow
                        continue
                    t = _type(val)
                    if t is _int:
                        masks[key] = 66
                        fast[key] = _int
                    elif t is _str:
                        masks[key] = 65
                        fast[key] = _str
                    elif t is _float:
                        masks[key] = 0
                        fast[key] = None
                    elif t is _dict:
                        masks[key] = 16
                        fast[key] = _dict
                    elif t is _bool:
                        masks[key] = 128
                        fast[key] = _bool
                    elif isinstance(val, _list):
                        mask = _list_kind_mask(val)
                        masks[key] = mask
                        if mask == 0:
                            fast[key] = None
                        elif mask == 4:
                            fast[key] = _list_int
                        elif mask == 8:
                            fast[key] = _list_str
                        elif mask == 32:
                            fast[key] = _list_dict
                        elif mask == 300:
                            fast[key] = _list_empty
                        else:
                            fast[key] = _slow
                    else:
                        mask = _value_kind_mask(val)
                        masks[key] = mask
                        fast[key] = None if mask == 0 else _slow
                    continue
                t = _type(val)
                if t is exp or exp is None or val is None:
                    continue
                if exp is _list_int:
                    if isinstance(val, _list):
                        if not val:
                            continue
                        for item in val:
                            if _type(item) is not _int and not is_strict_int(item):
                                masks[key] = 0
                                fast[key] = None
                                break
                    else:
                        masks[key] = 0
                        fast[key] = None
                    continue
                if exp is _list_str:
                    if isinstance(val, _list):
                        if not val:
                            continue
                        for item in val:
                            if _type(item) is not _str and not isinstance(item, _str):
                                masks[key] = 0
                                fast[key] = None
                                break
                    else:
                        masks[key] = 0
                        fast[key] = None
                    continue
                if exp is _list_dict:
                    if isinstance(val, _list):
                        if not val:
                            continue
                        for item in val:
                            if _type(item) is not _dict and not isinstance(item, _dict):
                                masks[key] = 0
                                fast[key] = None
                                break
                    else:
                        masks[key] = 0
                        fast[key] = None
                    continue
                if exp is _list_empty:
                    if isinstance(val, _list):
                        if not val:
                            continue
                        mask = 300 & _list_kind_mask(val)
                    else:
                        mask = 300 & _value_kind_mask(val)
                    masks[key] = mask
                    if mask == 0:
                        fast[key] = None
                    elif mask == 4:
                        fast[key] = _list_int
                    elif mask == 8:
                        fast[key] = _list_str
                    elif mask == 32:
                        fast[key] = _list_dict
                    else:
                        fast[key] = _slow
                    continue
                cur = masks[key]
                if cur == 66:
                    if t is _str or isinstance(val, _str):
                        masks[key] = 64
                        fast[key] = _slow
                    elif not is_strict_int(val):
                        masks[key] = 0
                        fast[key] = None
                elif cur == 65:
                    if t is _int or is_strict_int(val):
                        masks[key] = 64
                        fast[key] = _slow
                    elif not isinstance(val, _str):
                        masks[key] = 0
                        fast[key] = None
                elif cur == 128:
                    masks[key] = 0
                    fast[key] = None
                elif cur == 16:
                    if not isinstance(val, _dict):
                        masks[key] = 0
                        fast[key] = None
                elif cur == 64:
                    if (
                        t is not _str
                        and t is not _int
                        and not (isinstance(val, _str) or is_strict_int(val))
                    ):
                        masks[key] = 0
                        fast[key] = None
                elif cur == 256:
                    if not is_strict_dict_list_list(val):
                        masks[key] = 0
                        fast[key] = None
                elif cur == -1:
                    mask = _value_kind_mask(val)
                    masks[key] = mask
                    if mask == 66:
                        fast[key] = _int
                    elif mask == 65:
                        fast[key] = _str
                    elif mask == 16:
                        fast[key] = _dict
                    elif mask == 128:
                        fast[key] = _bool
                    elif mask == 0:
                        fast[key] = None
                    elif mask == 4:
                        fast[key] = _list_int
                    elif mask == 8:
                        fast[key] = _list_str
                    elif mask == 32:
                        fast[key] = _list_dict
                    elif mask == 300:
                        fast[key] = _list_empty
                    else:
                        fast[key] = _slow
                elif not (t is _list and not val):
                    mask = cur & _value_kind_mask(val)
                    masks[key] = mask
                    if mask == 0:
                        fast[key] = None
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
    if not rows:
        return False
    _type = type
    if _type(rows[0]) is dict:
        dict_rows = cast("Sequence[dict[str, object]]", rows)
        vals = map(_DICT_GET, dict_rows, _REPEAT(key), strict=False)
        seen = False
        if kind == "int":
            _int = int
            for val in vals:
                if val is None:
                    continue
                seen = True
                if _type(val) is not _int and not is_strict_int(val):
                    return False
            return seen
        if kind == "str":
            _str = str
            for val in vals:
                if val is None:
                    continue
                seen = True
                if _type(val) is not _str and not isinstance(val, _str):
                    return False
            return seen
        if kind == "dict":
            _dict = dict
            for val in vals:
                if val is None:
                    continue
                seen = True
                if _type(val) is not _dict and not isinstance(val, _dict):
                    return False
            return seen
        if kind == "bool":
            _bool = bool
            for val in vals:
                if val is None:
                    continue
                seen = True
                if _type(val) is not _bool:
                    return False
            return seen
        if kind == "int_list":
            _list, _int = list, int
            for val in vals:
                if val is None:
                    continue
                seen = True
                if _type(val) is _list:
                    for item in val:
                        if _type(item) is not _int and not is_strict_int(item):
                            return False
                elif not isinstance(val, _list) or (val and not _all_of(val, _int)):
                    return False
            return seen
        if kind == "str_list":
            _list, _str = list, str
            for val in vals:
                if val is None:
                    continue
                seen = True
                if _type(val) is _list:
                    for item in val:
                        if _type(item) is not _str and not isinstance(item, _str):
                            return False
                elif not isinstance(val, _list) or (val and not _all_of(val, _str)):
                    return False
            return seen
    seen = False
    if kind == "int":
        for row in rows:
            if (val := row.get(key)) is None:
                continue
            seen = True
            if _type(val) is not int and not is_strict_int(val):
                return False
        return seen
    if kind == "str":
        for row in rows:
            if (val := row.get(key)) is None:
                continue
            seen = True
            if _type(val) is not str and not isinstance(val, str):
                return False
        return seen
    if kind == "dict":
        for row in rows:
            if (val := row.get(key)) is None:
                continue
            seen = True
            if _type(val) is not dict and not isinstance(val, dict):
                return False
        return seen
    if kind == "bool":
        for row in rows:
            if (val := row.get(key)) is None:
                continue
            seen = True
            if _type(val) is not bool:
                return False
        return seen
    if kind == "dict_list":
        for row in rows:
            if (val := row.get(key)) is None:
                continue
            seen = True
            if not is_strict_dict_list(val):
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
            if (
                _type(val) is not str
                and _type(val) is not int
                and not (isinstance(val, str) or is_strict_int(val))
            ):
                return False
        return seen
    elem = _KIND_INFO[kind][1]
    for row in rows:
        if (val := row.get(key)) is None:
            continue
        seen = True
        if _type(val) is list:
            if val:
                for item in val:
                    if _type(item) is not elem and (
                        not isinstance(item, elem) or (elem is int and isinstance(item, bool))
                    ):
                        return False
        elif not isinstance(val, list) or (val and not _all_of(val, elem)):
            return False
    return seen


def fields_match_kinds(
    rows: Sequence[Mapping[str, object]],
    checks: Sequence[tuple[str, schema_models.FieldKind]],
) -> list[bool]:
    count = len(checks)
    if count == 0:
        return []
    if count == 1:
        raw_key, expected_kind = checks[0]
        return [field_matches_kind(rows, raw_key, expected_kind)]
    if rows and type(rows[0]) is dict and len(rows) >= 5000 and count <= 16:
        return [
            field_matches_kind(rows, raw_key, expected_kind) for raw_key, expected_kind in checks
        ]
    seen = [False] * count
    ok = [True] * count
    active: list[tuple[int, str, schema_models.FieldKind]] = [
        (idx, raw_key, expected_kind) for idx, (raw_key, expected_kind) in enumerate(checks)
    ]
    _type, _int, _str, _dict, _list, _bool = type, int, str, dict, list, bool
    for row in rows:
        if not active:
            break
        failed_any = False
        for idx, raw_key, expected_kind in active:
            if (val := row.get(raw_key)) is None:
                continue
            seen[idx] = True
            t = _type(val)
            if expected_kind == "int":
                matched = t is _int or (isinstance(val, _int) and not isinstance(val, _bool))
            elif expected_kind == "str":
                matched = t is _str or isinstance(val, _str)
            elif expected_kind == "dict":
                matched = t is _dict or isinstance(val, _dict)
            elif expected_kind == "bool":
                matched = t is _bool
            elif expected_kind == "int_list":
                if isinstance(val, _list):
                    matched = True
                    for item in val:
                        if _type(item) is not _int and not is_strict_int(item):
                            matched = False
                            break
                else:
                    matched = False
            elif expected_kind == "str_list":
                if isinstance(val, _list):
                    matched = True
                    for item in val:
                        if _type(item) is not _str and not isinstance(item, _str):
                            matched = False
                            break
                else:
                    matched = False
            elif expected_kind == "dict_list":
                matched = is_strict_dict_list(val)
            elif expected_kind == "dict_list_list":
                matched = is_strict_dict_list_list(val)
            else:
                matched = t is _str or t is _int or isinstance(val, _str) or is_strict_int(val)
            if not matched:
                ok[idx] = False
                failed_any = True
        if failed_any:
            active = [item for item in active if ok[item[0]]]
    return [seen[idx] and ok[idx] for idx in range(count)]


def _nonzero_int(val: object) -> int | None:
    return val if type(val) is int and val != 0 else None


class SnapshotDataCache(CloseableMixin):
    def __init__(
        self, snapshot: Snapshot, *, preloaded_textmap_keys: set[int] | None = None
    ) -> None:
        self.snapshot = snapshot
        self._textmap_keys: set[int] | None = preloaded_textmap_keys
        self._textmap_lengths: TextMapLengths | None = None
        self._locale_textmaps: dict[Locale, tuple[dict[int, str], ...]] | None = None
        self._excel_rows: dict[str, list[dict[str, object]]] = {}
        self._dialogue_reader: SnapshotReader | None = None
        self._binoutput_files: dict[str, tuple[str, ...]] = {}
        self._binoutput_docs: dict[tuple[str, int | None], list[tuple[str, dict[str, object]]]] = {}
        self._binoutput_values: dict[tuple[str, int | None], list[dict[str, object]]] = {}
        self._storyboard_stems: set[int] | None = None
        self._free_group_talk_ids: set[int] | None = None
        self._source_profiles: dict[int, tuple[Sequence[Mapping[str, object]], SourceProfile]] = {}
        self._nested_rows: dict[
            tuple[int, str], tuple[Sequence[Mapping[str, object]], list[dict[str, object]]]
        ] = {}
        self._source_rows: dict[str, list[Sequence[Mapping[str, object]]]] = {}
        self._source_row_ids: dict[int, tuple[Sequence[Mapping[str, object]], set[int]]] = {}
        self._superset_rows: dict[
            int, tuple[Sequence[Mapping[str, object]], Sequence[Mapping[str, object]]]
        ] = {}
        self._field_kinds: dict[
            tuple[int, str, schema_models.FieldKind],
            tuple[Sequence[Mapping[str, object]], bool],
        ] = {}

    @override
    def close(self) -> None:
        self._binoutput_docs.clear()
        self._binoutput_values.clear()
        self._source_profiles.clear()
        self._nested_rows.clear()
        self._source_rows.clear()
        self._source_row_ids.clear()
        self._superset_rows.clear()
        self._field_kinds.clear()
        self._excel_rows.clear()
        self._locale_textmaps = None
        self._textmap_lengths = None

    def record_field_kind(
        self,
        rows: Sequence[Mapping[str, object]],
        key: str,
        kind: schema_models.FieldKind,
        matched: bool,
    ) -> None:
        self._field_kinds[(id(rows), key, kind)] = (rows, matched)

    def cached_field_kind(
        self,
        rows: Sequence[Mapping[str, object]],
        key: str,
        kind: schema_models.FieldKind,
    ) -> bool | None:
        if (entry := self._field_kinds.get((id(rows), key, kind))) is not None and entry[0] is rows:
            return entry[1]
        return None

    def _decode_textmap_blobs(self, paths: Sequence[str]) -> list[dict[int, str]]:
        maps: list[dict[int, str]] = []
        decode_int = _TEXTMAP_INT_STR_DECODER.decode
        decode_doc = _DOC_DECODER.decode
        bom = UTF8_BOM_BYTES
        for blob in read_bytes_batch(self.snapshot.primary_reader, paths):
            raw = blob[3:] if blob.startswith(bom) else blob
            try:
                decoded = decode_int(raw)
            except msgspec.ValidationError:
                try:
                    fallback = decode_doc(raw)
                except msgspec.DecodeError:
                    continue
                decoded = {
                    int(key): val
                    for key, val in fallback.items()
                    if isinstance(val, str) and is_ascii_int(key, allow_negative=True)
                }
            except msgspec.DecodeError:
                continue
            if decoded:
                maps.append(decoded)
        return maps

    def textmap_keys_and_lengths(
        self, *, include_lengths: bool = True, retain_locale_maps: bool = False
    ) -> tuple[set[int], TextMapLengths]:
        need_locale_maps = retain_locale_maps and self._locale_textmaps is None
        if (
            self._textmap_keys is not None
            and include_lengths
            and self._textmap_lengths is None
            and not need_locale_maps
        ):
            textmap_files = [
                file_path
                for file_path in self.snapshot.list_files("TextMap")
                if TEXTMAP_FILE_RE.match(file_path)
            ]
            chs_paths = [file_path for file_path in textmap_files if "CHS" in file_path]
            en_paths = [file_path for file_path in textmap_files if "CHS" not in file_path]
            chs_maps = self._decode_textmap_blobs(chs_paths)
            en_loader = (
                (lambda paths=tuple(en_paths): tuple(self._decode_textmap_blobs(paths)))
                if en_paths
                else None
            )
            self._textmap_lengths = TextMapLengths(
                tuple(reversed(chs_maps)),
                en_loader=en_loader,
                known_keys=self._textmap_keys,
            )
            return self._textmap_keys, self._textmap_lengths
        if (
            self._textmap_keys is None
            or (include_lengths and self._textmap_lengths is None)
            or need_locale_maps
        ):
            keys: set[int] | None = None
            textmap_files = [
                file_path
                for file_path in self.snapshot.list_files("TextMap")
                if TEXTMAP_FILE_RE.match(file_path)
            ]
            chs_paths = [file_path for file_path in textmap_files if "CHS" in file_path]
            en_paths = [file_path for file_path in textmap_files if "CHS" not in file_path]
            all_paths = chs_paths + en_paths
            chs_maps, en_maps = list[dict[int, str]](), list[dict[int, str]]()
            chs_primary: list[dict[int, str]] = []
            chs_medium: list[dict[int, str]] = []
            en_primary: list[dict[int, str]] = []
            en_medium: list[dict[int, str]] = []
            for idx, (file_path, blob) in enumerate(
                zip(
                    all_paths,
                    read_bytes_batch(self.snapshot.primary_reader, all_paths),
                    strict=True,
                )
            ):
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
                if keys is None:
                    keys = set(decoded)
                else:
                    keys.update(decoded)
                is_chs = idx < len(chs_paths)
                if include_lengths and decoded:
                    (chs_maps if is_chs else en_maps).append(decoded)
                if retain_locale_maps and decoded:
                    filename = file_path.rsplit("/", 1)[-1]
                    if is_chs:
                        if _TEXTMAP_PRIMARY_RE["CHS"].match(filename):
                            chs_primary.append(decoded)
                        elif _TEXTMAP_MEDIUM_RE["CHS"].match(filename):
                            chs_medium.append(decoded)
                    elif _TEXTMAP_PRIMARY_RE["EN"].match(filename):
                        en_primary.append(decoded)
                    elif _TEXTMAP_MEDIUM_RE["EN"].match(filename):
                        en_medium.append(decoded)
            self._textmap_keys = keys if keys is not None else set()
            if include_lengths:
                self._textmap_lengths = TextMapLengths(tuple(reversed(chs_maps)) + tuple(en_maps))
            if retain_locale_maps:
                self._locale_textmaps = {
                    "CHS": tuple(chs_primary) + tuple(chs_medium),
                    "EN": tuple(en_primary) + tuple(en_medium),
                }
        return self._textmap_keys, self._textmap_lengths or _EMPTY_LENGTHS

    def extract_core_boot_data(
        self,
        mapping: schema_models.FieldMapping,
        report: schema_models.ResolutionReport,
    ) -> schema_models.CoreSchemaBootData:
        keys, _ = self.textmap_keys_and_lengths(include_lengths=False, retain_locale_maps=True)
        locale_maps = self._locale_textmaps or {"CHS": (), "EN": ()}

        def _lookup(locale: Locale, hash_int: int) -> str | None:
            for tm in locale_maps[locale]:
                if (val := tm.get(hash_int)) is not None:
                    return val
            return None

        manual_out: dict[Locale, dict[str, str]] = {"CHS": {}, "EN": {}}
        if schema_models.MANUAL_TEXTMAP_TABLE in mapping.sources:
            mtm_rows = self.excel_rows(schema_models.MANUAL_TEXTMAP_TABLE)
            id_key = mapping.raw_key(schema_models.MANUAL_TEXTMAP_TABLE, "textMapId")
            hash_key = mapping.raw_key(
                schema_models.MANUAL_TEXTMAP_TABLE, "textMapContentTextMapHash"
            )
            for row in mtm_rows:
                if (
                    isinstance(manual_id := row.get(id_key), str)
                    and manual_id
                    and (hash_val := _nonzero_int(row.get(hash_key))) is not None
                ):
                    for locale in LOCALES:
                        if text_value := _lookup(locale, hash_val):
                            manual_out[locale][manual_id] = text_value

        title_hashes: set[int] = set()
        if (
            schema_models.LOCALIZATION_TABLE in mapping.sources
            and schema_models.DOCUMENT_TABLE in mapping.sources
            and self.has_excel_table(schema_models.LOCALIZATION_TABLE)
            and self.has_excel_table(schema_models.DOCUMENT_TABLE)
        ):
            equip_hashes: dict[int, int] = {}
            for table_path, link_field in _EQUIP_TITLE_TABLES:
                if table_path in mapping.sources and self.has_excel_table(table_path):
                    link_key = mapping.raw_key(table_path, link_field)
                    name_key = mapping.raw_key(table_path, "nameTextMapHash")
                    for row in self.excel_rows(table_path):
                        if (doc_id := _nonzero_int(row.get(link_key))) is not None and (
                            name_hash := _nonzero_int(row.get(name_key))
                        ) is not None:
                            equip_hashes.setdefault(doc_id, name_hash)
            title_hashes.update(equip_hashes.values())
            title_hash_key = mapping.raw_key(schema_models.DOCUMENT_TABLE, "titleTextMapHash")
            for row in self.excel_rows(schema_models.DOCUMENT_TABLE):
                if (th := _nonzero_int(row.get(title_hash_key))) is not None:
                    title_hashes.add(th)

        title_textmaps: dict[Locale, dict[str, str]] = {"CHS": {}, "EN": {}}
        for locale in LOCALES:
            bucket = title_textmaps[locale]
            for h in title_hashes:
                if (val := _lookup(locale, h)) is not None:
                    bucket[str(h)] = val

        valid_hashes = tuple(h for h in keys if h != 0)
        return schema_models.CoreSchemaBootData(
            version=mapping.version,
            mapping=mapping,
            report=report,
            valid_hash_ints=valid_hashes,
            manual_textmap=manual_out,
            title_textmaps=title_textmaps,
        )

    def _decode_rows(self, raw_blob: bytes, path: str) -> list[dict[str, object]]:
        try:
            return _ROWS_DECODER.decode(raw_blob.removeprefix(UTF8_BOM_BYTES))
        except msgspec.DecodeError as exc:
            raise schema_models.SchemaError(
                f"Failed to decode {path!r} in snapshot {self.snapshot.version.label}: {exc}"
            ) from exc

    def preload_excel_tables(self, table_paths: Sequence[str]) -> None:
        exact_paths: list[str] = []
        glob_groups: list[tuple[str, list[str]]] = []
        excel_files: tuple[str, ...] | None = None
        for table_path in table_paths:
            if table_path in self._excel_rows:
                continue
            if "*" in table_path:
                if excel_files is None:
                    excel_files = self.snapshot.list_files("ExcelBinOutput")
                matched = [
                    file_path
                    for file_path in excel_files
                    if fnmatch.fnmatchcase(file_path, table_path)
                ]
                if matched:
                    glob_groups.append((table_path, matched))
            elif self.snapshot.has_file(table_path):
                exact_paths.append(table_path)
        all_paths = [*exact_paths, *(p for _, matched in glob_groups for p in matched)]
        if not all_paths:
            return
        blobs = read_bytes_batch(self.snapshot.primary_reader, all_paths)
        idx = 0
        for path in exact_paths:
            blob = blobs[idx]
            idx += 1
            try:
                if rows := _ROWS_DECODER.decode(blob.removeprefix(UTF8_BOM_BYTES)):
                    self._excel_rows[path] = rows
            except msgspec.DecodeError:
                continue
        for table_path, matched in glob_groups:
            merged_rows: list[dict[str, object]] = []
            ok = True
            for _ in matched:
                blob = blobs[idx]
                idx += 1
                try:
                    merged_rows.extend(_ROWS_DECODER.decode(blob.removeprefix(UTF8_BOM_BYTES)))
                except msgspec.DecodeError:
                    ok = False
                    break
            if ok and merged_rows:
                self._excel_rows[table_path] = merged_rows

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

    def record_source_rows(self, source: str, rows: Sequence[Mapping[str, object]]) -> None:
        bucket = self._source_rows.setdefault(source, [])
        if not any(existing is rows for existing in bucket):
            bucket.append(rows)

    def _row_id_set(self, rows: Sequence[Mapping[str, object]]) -> set[int]:
        row_id = id(rows)
        if (cached := self._source_row_ids.get(row_id)) is not None and cached[0] is rows:
            return cached[1]
        id_set = {id(row) for row in rows}
        self._source_row_ids[row_id] = (rows, id_set)
        return id_set

    def canonicalize_source_rows(
        self, source: str, rows: list[dict[str, object]]
    ) -> Sequence[Mapping[str, object]]:
        row_len = len(rows)
        candidates = self._source_rows.get(source)
        if not candidates:
            return rows
        for cached in candidates:
            if len(cached) == row_len and all(
                left is right for left, right in zip(rows, cached, strict=True)
            ):
                return cached
        for cached in candidates:
            if len(cached) > row_len:
                cached_ids = self._row_id_set(cached)
                if all(id(row) in cached_ids for row in rows):
                    self._superset_rows[id(rows)] = (rows, cached)
                    return rows
        return rows

    def superset_source_profile(self, rows: Sequence[Mapping[str, object]]) -> SourceProfile | None:
        if (entry := self._superset_rows.get(id(rows))) is not None and entry[0] is rows:
            sup_rows = entry[1]
            if self.has_source_profile(sup_rows):
                return self.source_profile(sup_rows)
        return None

    def nested_rows(
        self,
        rows: Sequence[Mapping[str, object]],
        raw_key: str,
        *,
        kind_mask: int | None = None,
        precomputed: list[dict[str, object]] | None = None,
    ) -> list[dict[str, object]]:
        cache_key = (id(rows), raw_key)
        if (cached := self._nested_rows.get(cache_key)) is not None and cached[0] is rows:
            return cached[1]
        if precomputed is not None:
            result = precomputed
        else:
            if kind_mask is None:
                if self.has_source_profile(rows):
                    kind_mask = self.source_profile(rows).kind_masks.get(raw_key, 0)
                elif (sup_profile := self.superset_source_profile(rows)) is not None:
                    kind_mask = sup_profile.kind_masks.get(raw_key, 0)
            result = (
                extract_nested_rows_for_kind(rows, raw_key, kind_mask)
                if kind_mask is not None
                else extract_nested_rows(rows, (raw_key,))
            )
        self._nested_rows[cache_key] = (rows, result)
        if (entry := self._superset_rows.get(id(rows))) is not None and entry[0] is rows:
            sup_rows = entry[1]
            if (
                sup_cached := self._nested_rows.get((id(sup_rows), raw_key))
            ) is not None and sup_cached[0] is sup_rows:
                self._superset_rows[id(result)] = (result, sup_cached[1])
        return result

    def has_binoutput_group(self, source_group: str) -> bool:
        return bool(self.binoutput_group_files(source_group))

    def binoutput_group_files(self, source_group: str) -> tuple[str, ...]:
        if source_group in self._binoutput_files:
            return self._binoutput_files[source_group]
        self._dialogue_reader = self._dialogue_reader or self.snapshot.open_dialogue_reader()
        files = list_binoutput_group_files(self._dialogue_reader, source_group)
        self._binoutput_files[source_group] = files
        return files

    def _take_raw_group_blobs(
        self, source_group: str, max_files: int | None
    ) -> tuple[list[str], list[bytes]]:
        if not (all_files := self.binoutput_group_files(source_group)):
            raise schema_models.SchemaError(f"No files found for BinOutput group {source_group!r}")
        selected_files = (
            [all_files[int(idx * len(all_files) / max_files)] for idx in range(max_files)]
            if max_files is not None and len(all_files) > max_files
            else list(all_files)
        )
        self._dialogue_reader = self._dialogue_reader or self.snapshot.open_dialogue_reader()
        return selected_files, read_bytes_batch(self._dialogue_reader, selected_files)

    def binoutput_group_values(
        self, source_group: str, *, max_files: int | None = None
    ) -> list[dict[str, object]]:
        key = (source_group, max_files)
        if key in self._binoutput_values:
            return self._binoutput_values[key]
        if key in self._binoutput_docs:
            values = [doc for _, doc in self._binoutput_docs[key]]
            self._binoutput_values[key] = values
            return values
        _, raw_blobs = self._take_raw_group_blobs(source_group, max_files)
        docs: list[dict[str, object]] = []
        append = docs.append
        extend = docs.extend
        decode_doc = _DOC_DECODER.decode
        bom = UTF8_BOM_BYTES
        if source_group == schema_models.BINOUTPUT_VOICE_ITEMS_GROUP:
            decode_voice = _VOICE_ITEMS_DECODER.decode
            _dict = dict
            filtered_voice = [
                raw for raw in raw_blobs if b'"Dialog"' in raw or b'"DungeonReminder"' in raw
            ]
            target_voice = filtered_voice or raw_blobs
            for raw in target_voice:
                payload = raw[3:] if raw.startswith(bom) else raw
                try:
                    extend(decode_voice(payload).values())
                except msgspec.ValidationError:
                    try:
                        fallback = decode_doc(payload)
                    except msgspec.DecodeError:
                        continue
                    for entry in fallback.values():
                        if isinstance(entry, _dict):
                            append(entry)
                except msgspec.DecodeError:
                    continue
        elif source_group == schema_models.BINOUTPUT_INTERACTION_GROUP:
            filtered_ia = [raw for raw in raw_blobs if b'"DIALOG"' in raw]
            target_ia = filtered_ia or raw_blobs
            for raw in target_ia:
                try:
                    append(decode_doc(raw[3:] if raw.startswith(bom) else raw))
                except msgspec.DecodeError:
                    continue
        else:
            for raw in raw_blobs:
                try:
                    append(decode_doc(raw[3:] if raw.startswith(bom) else raw))
                except msgspec.DecodeError:
                    continue
        if not docs:
            raise schema_models.SchemaError(
                f"No valid JSON object files decoded for BinOutput group {source_group!r}"
            )
        self._binoutput_values[key] = docs
        return docs

    def binoutput_group_docs(
        self, source_group: str, *, max_files: int | None = None
    ) -> list[tuple[str, dict[str, object]]]:
        key = (source_group, max_files)
        if key in self._binoutput_docs:
            return self._binoutput_docs[key]
        selected_files, raw_blobs = self._take_raw_group_blobs(source_group, max_files)
        docs: list[tuple[str, dict[str, object]]] = []
        append = docs.append
        decode_doc = _DOC_DECODER.decode
        bom = UTF8_BOM_BYTES
        is_voice_items = source_group == schema_models.BINOUTPUT_VOICE_ITEMS_GROUP
        _type, _dict = type, dict
        for path, raw in zip(selected_files, raw_blobs, strict=True):
            try:
                decoded = decode_doc(raw[3:] if raw.startswith(bom) else raw)
            except msgspec.DecodeError:
                continue
            if is_voice_items:
                for entry in decoded.values():
                    if isinstance(entry, _dict):
                        append((path, entry))
            else:
                append((path, decoded))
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
        self._dialogue_reader = self._dialogue_reader or self.snapshot.open_dialogue_reader()
        raw_blobs = read_bytes_batch(self._dialogue_reader, other_paths)
        ids: set[int] = set()
        decode_doc = _DOC_DECODER.decode
        bom = UTF8_BOM_BYTES
        for raw in raw_blobs:
            try:
                doc = decode_doc(raw[3:] if raw.startswith(bom) else raw)
            except msgspec.DecodeError:
                continue
            val = doc.get(talk_id_key)
            if not is_strict_int(val) and talk_id_key != "talkId":
                val = doc.get("talkId")
            if is_strict_int(val) and val > 0:
                ids.add(val)
        return ids
