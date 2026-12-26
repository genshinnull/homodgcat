from __future__ import annotations

import atexit
import fnmatch
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from itertools import chain, repeat
from operator import is_
from pathlib import Path
from typing import TypeGuard, cast, override

import msgspec

from homodgcat.core import types as ct
from homodgcat.schemas import models as sm
from homodgcat.sources.base import SnapshotReader, read_bytes_batch
from homodgcat.sources.git_reader import GitRepoSession
from homodgcat.sources.timeline import Snapshot

type Row = Mapping[str, object]
type Rows = Sequence[Row]
type Doc = dict[str, object]
type _TmMap = dict[int, str]

_ROWS_DEC, _DOC_DEC = msgspec.json.Decoder(list[Doc]), msgspec.json.Decoder(Doc)
_VOICE_DEC, _TM_DEC = msgspec.json.Decoder(dict[str, Doc]), msgspec.json.Decoder(_TmMap)
_SLOW, _L_INT, _L_STR, _L_DICT, _L_EMPTY = (object() for _ in range(5))
_MASK_TO_FAST: dict[int, object] = {
    0: None,
    4: _L_INT,
    8: _L_STR,
    16: dict,
    32: _L_DICT,
    65: str,
    66: int,
    128: bool,
    300: _L_EMPTY,
}
_LIST_FAST_ELEM: dict[object, type] = {_L_INT: int, _L_STR: str, _L_DICT: dict}
_CHAIN, _DICT_GET = chain.from_iterable, dict.get

STORY_NARRATOR_PREFIX = "STORY_NARRATOR_TYPE_"
_IA_DIRECT: frozenset[str] = frozenset({"DIALOG", "BLACK_SCREEN", "DIALOG_SELECT", "CUTSCENE"})
_IA_OTHER: frozenset[str] = frozenset({"BLACK_SCREEN", "SIMPLE_BLACK_SCREEN", "SPEECH_BUBBLE"})
VOICE_TRIGGERS: frozenset[str] = frozenset({"Dialog", "DungeonReminder"})
_worker_git_sessions: dict[str, GitRepoSession] = {}
_worker_git_cleanup_flag: list[bool] = []

_TM_PRIMARY_RE: dict[ct.Locale, re.Pattern[str]] = {
    loc: re.compile(rf"^Text(?:Map)?{loc}(?:_\d+)?\.json$") for loc in ct.LOCALES
}
_TM_MEDIUM_RE: dict[ct.Locale, re.Pattern[str]] = {
    loc: re.compile(rf"^(?:Text(?:Map)?_Medium_?{loc}|Text(?:Map)?{loc}_Medium)(?:_\d+)?\.json$")
    for loc in ct.LOCALES
}
_KIND_INFO: dict[sm.FieldKind, tuple[int, type]] = {
    "str": (1, str),
    "int": (2, int),
    "int_list": (4, int),
    "str_list": (8, str),
    "dict": (16, dict),
    "dict_list": (32, dict),
    "str_or_int": (64, object),
    "bool": (128, bool),
    "dict_list_list": (256, list),
}
_ACTIVE_DOC_RULES: dict[str, tuple[str | None, str, bool]] = {
    sm.BINOUTPUT_TALK_GROUP: ("talkId", "dialogList", True),
    sm.BINOUTPUT_TALK_COOP_GROUP: ("talkId", "dialogList", True),
    sm.BINOUTPUT_QUEST_GROUP: ("id", "subQuests", False),
    sm.BINOUTPUT_CODEX_QUEST_GROUP: ("mainQuestId", "subQuests", False),
    sm.BINOUTPUT_ACTIVITY_GROUP: ("activityId", "talks", True),
    sm.BINOUTPUT_GADGET_GROUP: (None, "talks", True),
    sm.BINOUTPUT_STORYBOARD_GROUP: (None, "talks", True),
    sm.BINOUTPUT_NPC_GROUP: ("npcId", "talks", True),
    sm.BINOUTPUT_FURNITURE_GROUP: ("furnitureId", "talks", True),
    sm.BINOUTPUT_SCENERY_GROUP: ("sceneryId", "talks", True),
}
_CUSTOM_DOC_KEYS: dict[str, str] = {
    sm.BINOUTPUT_CUTSCENE_GROUP: "normal normal.videoConfig",
    sm.BINOUTPUT_INTERACTION_GROUP: "group group.type group.dialogID",
    sm.BINOUTPUT_STORY_GROUP: (
        "mainQuestContainer mainQuestContainer.mainQuestId "
        "graphContainer graphContainer.graphs graphContainer.graphs.items"
    ),
    sm.BINOUTPUT_VOICE_ITEMS_GROUP: "gameTrigger gameTriggerArgs sourceNames",
    sm.BINOUTPUT_BLOSSOM_GROUP: "id npcId loadType",
}
EQUIP_TITLE_TABLES: tuple[tuple[str, str], ...] = (
    (sm.WEAPON_TABLE, "storyId"),
    (sm.RELIQUARY_TABLE, "storyId"),
    (sm.AVATAR_COSTUME_TABLE, "itemId"),
    (sm.AVATAR_FLYCLOAK_TABLE, "materialId"),
)


def _close_worker_git_sessions() -> None:
    for s in list(_worker_git_sessions.values()):
        s.close()
    _worker_git_sessions.clear()


def get_worker_git_session(repo_path: str) -> GitRepoSession:
    if not _worker_git_cleanup_flag:
        _worker_git_cleanup_flag.append(True)
        atexit.register(_close_worker_git_sessions)
    if (session := _worker_git_sessions.get(repo_path)) is None:
        session = _worker_git_sessions[repo_path] = GitRepoSession(repo_path)
    return session


def is_strict_int(val: object) -> TypeGuard[int]:
    return type(val) is int or (isinstance(val, int) and not isinstance(val, bool))


def _all_of(items: Sequence[object], elem: type) -> bool:
    if elem is int:
        return all(map(is_, map(type, items), repeat(int), strict=False)) or all(
            map(is_strict_int, items)
        )
    return all(map(isinstance, items, repeat(elem), strict=False))


def is_strict_dict_list(val: object) -> TypeGuard[list[Doc]]:
    return isinstance(val, list) and (
        not val
        or (len(val) == 1 and type(val[0]) is dict)
        or all(map(isinstance, val, repeat(dict), strict=False))
    )


def is_strict_dict_list_list(val: object) -> TypeGuard[list[list[Doc]]]:
    return isinstance(val, list) and all(map(is_strict_dict_list, val))


def col_vals(rows: Rows, key: str) -> Iterable[object]:
    if type(rows[0]) is dict:
        return map(_DICT_GET, cast("Sequence[Doc]", rows), repeat(key), strict=False)
    return (row.get(key) for row in rows)


def str_vals(rows: Rows, key: str) -> Iterable[str]:
    return cast("Iterable[str]", filter(None, col_vals(rows, key)))


def collect_int_ids(rows: Rows, key: str, *, positive_only: bool = False) -> set[int]:
    if not rows:
        return set()
    vals = set(col_vals(rows, key))
    vals.discard(None)
    return {v for v in vals if is_strict_int(v) and (not positive_only or v > 0)}


def ids_where(rows: Rows, id_k: str, k: str, val: object, *, pos: bool = False) -> set[int]:
    return {
        nid
        for r in rows
        if (r.get(k) is True if val is True else r.get(k) == val)
        and is_strict_int(nid := r.get(id_k))
        and (not pos or nid > 0)
    }


def has_prefix_values(rows: Rows, key: str, prefix: str) -> bool:
    return bool(rows) and any(
        isinstance(v, str) and v.startswith(prefix) for v in filter(None, col_vals(rows, key))
    )


def keys_with_prefix(rows: Rows, keys: Sequence[str], prefix: str) -> list[str]:
    return [k for k in keys if has_prefix_values(rows, k, prefix)] if rows else []


def is_readable_path(value: str, locale: ct.Locale) -> bool:
    return f"ART/UI/Readable/{locale}/" in value or value.endswith(f"_{locale}")


def readable_loc_ids(loc_rows: Rows, *, id_key: str, sc_key: str, en_key: str) -> set[int]:
    return {
        lid
        for r in loc_rows
        if is_strict_int(lid := r.get(id_key))
        and any(
            isinstance(p := r.get(k), str) and "ART/UI/Readable/" in p for k in (sc_key, en_key)
        )
    }


def freestyle_dic_ok(rows: Rows, key: str, npc_ids: set[int], min_rate: float) -> bool:
    tot = ok_l = k_h = ne = v_h = 0
    for doc in rows:
        if isinstance(val := doc.get(key), dict) and val:
            for ek, ev in val.items():
                tot += 1
                if isinstance(ev, list) and _all_of(ev, int):
                    ok_l += 1
                    k_h += isinstance(ek, str) and ct.is_ascii_int(ek) and int(ek) in npc_ids
                    if ev:
                        ne += 1
                        v_h += not npc_ids.isdisjoint(ev)
    return bool(tot) and ok_l == tot and max(k_h / tot, v_h / ne if ne else 0.0) >= min_rate


def partition_interaction_actions(
    rows: Rows, type_key: str
) -> tuple[list[Row], list[Row], list[Row], list[Row], list[Row]]:
    b: dict[str, list[Row]] = {k: [] for k in (*_IA_DIRECT, "_O")}
    for row in rows:
        if isinstance(rt := row.get(type_key), str):
            if rt in _IA_DIRECT:
                b[rt].append(row)
            if rt in _IA_OTHER:
                b["_O"].append(row)
    return b["DIALOG"], b["_O"], b["BLACK_SCREEN"], b["DIALOG_SELECT"], b["CUTSCENE"]


def flatten_story_items(item_rows: Rows, items_key: str) -> list[Row]:
    out, stack = list(item_rows), list(item_rows)
    while stack:
        if is_strict_dict_list(nested := stack.pop().get(items_key)):
            out.extend(nested)
            stack.extend(nested)
    return out


def is_story_narrator_payload(val: object) -> TypeGuard[Doc]:
    return isinstance(val, dict) and (
        "priority" in val
        or any(isinstance(v, str) and v.startswith(STORY_NARRATOR_PREFIX) for v in val.values())
    )


class TextMapLengths:
    __slots__ = ("_known", "_loader", "_maps")

    def __init__(
        self,
        maps: tuple[_TmMap, ...] = (),
        en_loader: Callable[[], tuple[_TmMap, ...]] | None = None,
        known_keys: set[int] | None = None,
    ) -> None:
        self._maps, self._loader, self._known = maps, en_loader, known_keys

    def __bool__(self) -> bool:
        return bool(self._maps) or self._loader is not None

    def get(self, key: int) -> int | None:
        for tm in self._maps:
            if (val := tm.get(key)) is not None:
                return len(val)
        if self._loader is None or (self._known is not None and key not in self._known):
            return None
        extra, self._loader = self._loader(), None
        if not extra:
            return None
        self._maps += extra
        return next((len(val) for tm in extra if (val := tm.get(key)) is not None), None)


_EMPTY_LENGTHS = TextMapLengths()


def is_ordinary_talk_path(path: str) -> bool:
    return (
        path.startswith("BinOutput/Talk/")
        and path.endswith(".json")
        and path != sm.GLOBAL_DIALOG_PATH
        and not path.startswith(sm.ORDINARY_TALK_EXCLUDED_DIRS)
    )


def list_binoutput_group_files(reader: SnapshotReader, source_group: str) -> tuple[str, ...]:
    if source_group == sm.BINOUTPUT_TALK_GROUP:
        return tuple(p for p in reader.list_files("BinOutput/Talk") if is_ordinary_talk_path(p))
    if source_group == sm.BINOUTPUT_INTERACTION_GROUP:
        return tuple(p for p in reader.list_files("BinOutput/InterAction") if p.endswith(".json"))
    if source_group not in sm.DIALOGUE_BINOUTPUT_GROUPS:
        raise sm.SchemaError(f"Unknown BinOutput source group: {source_group!r}")
    pfx, depth = source_group.removesuffix("/*.json"), source_group.count("/")
    return tuple(p for p in reader.list_files(pfx) if p.endswith(".json") and p.count("/") == depth)


def extract_nested_rows(rows: Rows, raw_key: str, *, kind_mask: int | None = None) -> list[Doc]:
    if not rows or kind_mask == 300:
        return []
    vals = filter(None, col_vals(rows, raw_key))
    if kind_mask == 32:
        return list(_CHAIN(cast("Iterable[list[Doc]]", vals)))
    if kind_mask == 256:
        return list(_CHAIN(_CHAIN(cast("Iterable[list[list[Doc]]]", vals))))
    if kind_mask == 16:
        return [cast("Doc", v) for v in col_vals(rows, raw_key) if v is not None]
    out: list[Doc] = []
    for val in vals:
        if isinstance(val, list):
            for it in val:
                if isinstance(it, dict):
                    out.append(it)
                elif isinstance(it, list):
                    out.extend(sub for sub in it if isinstance(sub, dict))
        elif isinstance(val, dict):
            out.append(val)
    return out


def doc_matches_required_element_keys(doc: Row, list_key: str, req_keys: Sequence[str]) -> bool:
    return not req_keys or (
        is_strict_dict_list(v := doc.get(list_key))
        and bool(v)
        and all(all(rk in it for rk in req_keys) for it in v)
    )


def detect_required_element_keys(docs: Rows, list_key: str) -> tuple[str, ...]:
    pairs = [
        (frozenset(v[0]).intersection(*v[1:]), frozenset(v[0]).union(*v[1:]))
        for doc in docs
        if is_strict_dict_list(v := doc.get(list_key)) and v
    ]
    if (total := len(pairs)) < 2:
        return ()
    out: list[str] = []
    for key, count in sorted(Counter(k for i, _ in pairs for k in i).items()):
        if not (0.75 * total <= count < total) or any(key in u and key not in i for i, u in pairs):
            continue
        missing = [i for i, _ in pairs if key not in i]
        present_u = set[str]().union(*(u for i, u in pairs if key in i))
        alts = Counter(a for i in missing for a in i if a not in present_u)
        if alts and max(alts.values()) >= 0.9 * len(missing):
            out.append(key)
    return tuple(out)


def _binoutput_doc_predicate(
    sg: str, fm: Mapping[str, str], req_keys: Sequence[str] = ()
) -> Callable[[Row], bool] | None:
    is_i, is_dl, is_dll = is_strict_int, is_strict_dict_list, is_strict_dict_list_list
    if (spec := _CUSTOM_DOC_KEYS.get(sg)) is not None:
        raw_ks = tuple(fm.get(n) for n in spec.split())
        if not all(raw_ks):
            return None
        ks = cast("tuple[str, ...]", raw_ks)
        if sg == sm.BINOUTPUT_CUTSCENE_GROUP:
            return lambda d: (
                isinstance(nv := d.get(ks[0]), dict) and isinstance(nv.get(ks[1]), dict)
            )
        if sg == sm.BINOUTPUT_INTERACTION_GROUP:
            return lambda d: (
                bool(gs := d.get(ks[0]))
                and is_dll(gs)
                and any(a.get(ks[1]) == "DIALOG" and is_i(a.get(ks[2])) for g in gs for a in g)
            )
        if sg == sm.BINOUTPUT_STORY_GROUP:
            return lambda d: (
                isinstance(mq := d.get(ks[0]), dict)
                and isinstance(gc := d.get(ks[2]), dict)
                and is_i(q := mq.get(ks[1]))
                and q > 0
                and is_dl(gs := gc.get(ks[3]))
                and bool(gs)
                and any(is_dl(it := g.get(ks[4])) and bool(it) for g in gs)
            )
        if sg == sm.BINOUTPUT_VOICE_ITEMS_GROUP:
            return lambda d: (
                d.get(ks[0]) in VOICE_TRIGGERS
                and is_i(a := d.get(ks[1]))
                and a > 0
                and is_dl(sv := d.get(ks[2]))
                and bool(sv)
            )
        return lambda d: (
            is_i(d.get(ks[0]))
            and d.get(ks[2]) == "TALK_BLOSSOM"
            and isinstance(nv := d.get(ks[1]), list)
            and bool(nv)
            and _all_of(nv, int)
        )
    if (rule := _ACTIVE_DOC_RULES.get(sg)) is None:
        return lambda _: True
    int_f, list_f, req_ne = rule
    ik, lk = fm.get(int_f) if int_f else None, fm.get(list_f)
    if (int_f and not ik) or not lk:
        return None
    req = tuple(req_keys)
    return lambda d: (
        (ik is None or is_i(d.get(ik)))
        and is_dl(v := d.get(lk))
        and (bool(v) or not req_ne)
        and (not (req and v) or all(all(rk in it for rk in req) for it in v))
    )


def is_active_binoutput_doc(
    doc: Row,
    source_group: str,
    field_map: Mapping[str, str],
    required_element_keys: Sequence[str] = (),
) -> bool:
    pred = _binoutput_doc_predicate(source_group, field_map, required_element_keys)
    return pred is not None and pred(doc)


def filter_active_binoutput_docs(
    docs: Sequence[Doc],
    source_group: str,
    field_map: Mapping[str, str],
    required_element_keys: Sequence[str] = (),
) -> list[Doc]:
    pred = _binoutput_doc_predicate(source_group, field_map, required_element_keys)
    return list(filter(pred, docs)) if pred is not None else []


def group_dict_list_docs(docs: Sequence[Doc]) -> dict[str, list[Doc]]:
    by_key: dict[str, list[Doc]] = {}
    for doc in docs:
        for k, v in doc.items():
            if v and is_strict_dict_list(v):
                by_key.setdefault(k, []).append(doc)
    return by_key


def select_dominant_binoutput_docs(docs: Sequence[Doc]) -> tuple[list[Doc], str]:
    if not (by_key := group_dict_list_docs(docs)):
        raise sm.SchemaError("No non-empty list[dict] container key found in BinOutput sample")
    dom = min(by_key, key=lambda k: (-len(by_key[k]), k))
    return by_key[dom], dom


def int_hit_stats(
    rows: Rows,
    key: str,
    target_ids: set[int],
    *,
    divisor: int = 1,
    positive_only: bool = True,
    strict_int: bool = False,
) -> tuple[int, int, float]:
    if not rows:
        return 0, 0, 0.0
    vals = filter(None, col_vals(rows, key))
    nz = list(cast("Iterable[int]", vals)) if strict_int else [v for v in vals if is_strict_int(v)]
    if not nz or (positive_only and min(nz) <= 0 and not (nz := [v for v in nz if v > 0])):
        return 0, 0, 0.0
    hits = (
        sum(map(target_ids.__contains__, nz))
        if divisor == 1
        else sum((v // divisor) in target_ids for v in nz)
    )
    return len(nz), hits, hits / len(nz)


def int_list_fk_stats(
    rows: Rows, key: str, target_ids: set[int], *, strict_int_list: bool = False
) -> tuple[int, int, float]:
    if not rows:
        return 0, 0, 0.0
    vals = filter(None, col_vals(rows, key))
    lists = (
        list(cast("Iterable[list[int]]", vals))
        if strict_int_list
        else [cast("list[int]", v) for v in vals if isinstance(v, list) and _all_of(v, int)]
    )
    if not lists:
        return 0, 0, 0.0
    hits = len(lists) - sum(map(target_ids.isdisjoint, lists))
    return len(lists), hits, hits / len(lists)


def textmap_avg_length(rows: Rows, key: str, textmap_lengths: TextMapLengths) -> float:
    if not rows:
        return 0.0
    lu = textmap_lengths.get
    lens = [
        ln
        for v in filter(None, col_vals(rows, key))
        if is_strict_int(v) and (ln := lu(v)) is not None
    ]
    return (sum(lens) / len(lens)) if lens else 0.0


def _match_excel_paths(
    snapshot: Snapshot, tp: str, xl_files: tuple[str, ...] | None = None
) -> list[str]:
    if "*" in tp:
        files = snapshot.list_files("ExcelBinOutput") if xl_files is None else xl_files
        return [p for p in files if fnmatch.fnmatchcase(p, tp)]
    return [tp] if snapshot.has_file(tp) else []


def snapshot_has_dialogue_excel_sources(snapshot: Snapshot) -> bool:
    return all(
        _match_excel_paths(snapshot, t)
        for t in (sm.NPC_TABLE, sm.MAIN_QUEST_TABLE, sm.TALK_EXCEL_TABLE)
    )


def snapshot_has_dialogue_sources(snapshot: Snapshot) -> bool:
    if not snapshot_has_dialogue_excel_sources(snapshot):
        return False
    rdr = snapshot.open_dialogue_reader()
    return bool(
        list_binoutput_group_files(rdr, sm.BINOUTPUT_TALK_GROUP)
        and list_binoutput_group_files(rdr, sm.BINOUTPUT_QUEST_GROUP)
    )


def _value_kind_mask(val: object) -> int:
    if type(val) is int:
        return 66
    if isinstance(val, str):
        return 65
    if isinstance(val, dict):
        return 16
    if isinstance(val, list):
        if not val:
            return 300
        f = val[0]
        if is_strict_int(f):
            return 4 if _all_of(val, int) else 0
        if isinstance(f, str):
            return 8 if _all_of(val, str) else 0
        if isinstance(f, dict):
            return 32 if _all_of(val, dict) else 0
        return 256 if isinstance(f, list) and is_strict_dict_list_list(val) else 0
    return 128 if type(val) is bool else (66 if isinstance(val, int) else 0)


class SourceProfile:
    __slots__ = ("_keys_by_kind", "keys", "kind_masks", "row_count")

    def __init__(self, rows: Rows) -> None:
        masks, fast, _type, _list, _len = dict[str, int](), dict[str, object](), type, list, len
        m2f, l_elem, slow, l_empty = _MASK_TO_FAST.get, _LIST_FAST_ELEM.get, _SLOW, _L_EMPTY
        vmask = _value_kind_mask
        for row in rows:
            for k, v in row.items():
                try:
                    exp = fast[k]
                except KeyError:
                    m = -1 if v is None else vmask(v)
                    masks[k], fast[k] = m, slow if m == -1 else m2f(m, slow)
                    continue
                if _type(v) is exp or exp is None or v is None:
                    continue
                if exp is l_empty and isinstance(v, _list) and not v:
                    continue
                if (elem := l_elem(exp)) is not None:
                    if not (
                        isinstance(v, _list)
                        and (not v or (_len(v) == 1 and _type(v[0]) is elem) or _all_of(v, elem))
                    ):
                        masks[k], fast[k] = 0, None
                    continue
                cur = masks[k]
                m = vmask(v) if cur == -1 else (cur & vmask(v))
                masks[k], fast[k] = m, m2f(m, slow)
        self.kind_masks = {k: (0 if m == -1 else m) for k, m in masks.items()}
        self.keys, self.row_count = tuple(self.kind_masks), len(rows)
        self._keys_by_kind: dict[sm.FieldKind, tuple[str, ...]] = {}

    def matches_kind(self, key: str, kind: sm.FieldKind) -> bool:
        return bool(self.kind_masks.get(key, 0) & _KIND_INFO[kind][0])

    def keys_of_kind(self, kind: sm.FieldKind) -> tuple[str, ...]:
        if (cached := self._keys_by_kind.get(kind)) is None:
            bit = _KIND_INFO[kind][0]
            cached = self._keys_by_kind[kind] = tuple(
                k for k in self.keys if self.kind_masks[k] & bit
            )
        return cached


def field_matches_kind(rows: Rows, key: str, kind: sm.FieldKind) -> bool:
    if not rows or not (vals := [v for v in col_vals(rows, key) if v is not None]):
        return False
    if kind == "int":
        return _all_of(vals, int)
    if kind in ("str", "dict", "bool"):
        return all(map(isinstance, vals, repeat(_KIND_INFO[kind][1]), strict=False))
    if kind in ("int_list", "str_list", "dict_list"):
        elem = _KIND_INFO[kind][1]
        return all(isinstance(v, list) and (not v or _all_of(v, elem)) for v in vals)
    if kind == "dict_list_list":
        return all(map(is_strict_dict_list_list, vals))
    return all(isinstance(v, str) or is_strict_int(v) for v in vals)


def fields_match_kinds(rows: Rows, checks: Sequence[tuple[str, sm.FieldKind]]) -> list[bool]:
    return [field_matches_kind(rows, k, kind) for k, kind in checks]


def _decode_doc(blob: bytes) -> Doc | None:
    try:
        return _DOC_DEC.decode(blob.removeprefix(ct.UTF8_BOM_BYTES))
    except msgspec.DecodeError:
        return None


def _decode_tm(blob: bytes) -> _TmMap | None:
    raw = blob.removeprefix(ct.UTF8_BOM_BYTES)
    try:
        return _TM_DEC.decode(raw)
    except msgspec.ValidationError:
        if (fb := _decode_doc(raw)) is None:
            return None
        return {
            int(k): v
            for k, v in fb.items()
            if isinstance(v, str) and ct.is_ascii_int(k, allow_negative=True)
        }
    except msgspec.DecodeError:
        return None


def _decode_tms(rdr: SnapshotReader, paths: Sequence[str]) -> tuple[_TmMap, ...]:
    return tuple(d for b in read_bytes_batch(rdr, paths) if (d := _decode_tm(b)))


class SnapshotDataCache(ct.CloseableMixin):
    def __init__(
        self, snapshot: Snapshot, *, preloaded_textmap_keys: set[int] | None = None
    ) -> None:
        self.snapshot = snapshot
        self._tm_keys, self._tm_lens = preloaded_textmap_keys, cast("TextMapLengths | None", None)
        self._loc_tms: dict[ct.Locale, tuple[_TmMap, ...]] | None = None
        self._dlg_rdr: SnapshotReader | None = None
        self._excel: dict[str, list[Doc]] = {}
        self._bo_files: dict[str, tuple[str, ...]] = {}
        self._bo_vals: dict[tuple[str, int | None], list[Doc]] = {}
        self._stems: dict[str, set[int]] = {}
        self._src_rows: dict[str, list[Rows]] = {}
        self._rc: dict[tuple[object, ...], tuple[Rows, object]] = {}

    @override
    def close(self) -> None:
        self._bo_vals.clear()
        self._src_rows.clear()
        self._rc.clear()
        self._excel.clear()
        self._loc_tms = self._tm_lens = None

    def _rget[T](self, tag: str, rows: Rows, *extra: object) -> T | None:
        e = self._rc.get((tag, id(rows), *extra))
        return cast("T", e[1]) if e is not None and e[0] is rows else None

    def _rset(self, tag: str, rows: Rows, val: object, *extra: object) -> None:
        self._rc[(tag, id(rows), *extra)] = (rows, val)

    def record_field_kind(self, rows: Rows, key: str, kind: sm.FieldKind, matched: bool) -> None:
        self._rset("fk", rows, matched, key, kind)

    def cached_field_kind(self, rows: Rows, key: str, kind: sm.FieldKind) -> bool | None:
        return self._rget("fk", rows, key, kind)

    def textmap_keys_and_lengths(
        self, *, include_lengths: bool = True, retain_locale_maps: bool = False
    ) -> tuple[set[int], TextMapLengths]:
        need_loc = retain_locale_maps and self._loc_tms is None
        need_len = include_lengths and self._tm_lens is None
        if self._tm_keys is not None and not need_len and not need_loc:
            return self._tm_keys, self._tm_lens or _EMPTY_LENGTHS
        rdr = self.snapshot.primary_reader
        files = [p for p in self.snapshot.list_files("TextMap") if ct.TEXTMAP_FILE_RE.match(p)]
        chs_p, en_p = [p for p in files if "CHS" in p], [p for p in files if "CHS" not in p]
        if self._tm_keys is not None and need_len and not need_loc:
            en_l = (lambda: _decode_tms(rdr, en_p)) if en_p else None
            chs_m = tuple(reversed(_decode_tms(rdr, chs_p)))
            self._tm_lens = TextMapLengths(chs_m, en_l, self._tm_keys)
            return self._tm_keys, self._tm_lens
        keys, all_p = set[int](), chs_p + en_p
        bks: dict[ct.Locale, tuple[list[_TmMap], list[_TmMap], list[_TmMap]]] = {
            loc: ([], [], []) for loc in ct.LOCALES
        }
        for i, (fp, blob) in enumerate(zip(all_p, read_bytes_batch(rdr, all_p), strict=True)):
            if not (dec := _decode_tm(blob)):
                continue
            keys.update(dec)
            loc: ct.Locale = "CHS" if i < len(chs_p) else "EN"
            b_all, b_pri, b_med = bks[loc]
            if include_lengths:
                b_all.append(dec)
            if retain_locale_maps:
                fn = fp.rsplit("/", 1)[-1]
                if _TM_PRIMARY_RE[loc].match(fn):
                    b_pri.append(dec)
                elif _TM_MEDIUM_RE[loc].match(fn):
                    b_med.append(dec)
        self._tm_keys = keys
        if include_lengths:
            self._tm_lens = TextMapLengths(tuple(reversed(bks["CHS"][0])) + tuple(bks["EN"][0]))
        if retain_locale_maps:
            self._loc_tms = {loc: tuple(bks[loc][1]) + tuple(bks[loc][2]) for loc in ct.LOCALES}
        return self._tm_keys, self._tm_lens or _EMPTY_LENGTHS

    def extract_core_boot_data(
        self, mapping: sm.FieldMapping, report: sm.ResolutionReport
    ) -> sm.CoreSchemaBootData:
        keys, _ = self.textmap_keys_and_lengths(include_lengths=False, retain_locale_maps=True)
        loc_maps = self._loc_tms or {"CHS": (), "EN": ()}

        def _lu(loc: ct.Locale, h: int) -> str | None:
            return next((v for tm in loc_maps[loc] if (v := tm.get(h)) is not None), None)

        def _has(tbl: str) -> bool:
            return tbl in mapping.sources and self.has_excel_table(tbl)

        manual: dict[ct.Locale, dict[str, str]] = {"CHS": {}, "EN": {}}
        if (mt := sm.MANUAL_TEXTMAP_TABLE) in mapping.sources:
            ik, hk = (
                mapping.raw_key(mt, "textMapId"),
                mapping.raw_key(mt, "textMapContentTextMapHash"),
            )
            for r in self.excel_rows(mt):
                mid, hv = r.get(ik), r.get(hk)
                if isinstance(mid, str) and mid and type(hv) is int and hv:
                    for loc in ct.LOCALES:
                        if tv := _lu(loc, hv):
                            manual[loc][mid] = tv
        title_h: set[int] = set()
        if _has(sm.LOCALIZATION_TABLE) and _has(dt := sm.DOCUMENT_TABLE):
            eq_h: dict[int, int] = {}
            for tbl, lf in EQUIP_TITLE_TABLES:
                if _has(tbl):
                    lk, nk = mapping.raw_key(tbl, lf), mapping.raw_key(tbl, "nameTextMapHash")
                    for r in self.excel_rows(tbl):
                        did, nh = r.get(lk), r.get(nk)
                        if type(did) is int and did and type(nh) is int and nh:
                            eq_h.setdefault(did, nh)
            title_h.update(eq_h.values())
            title_h.update(
                collect_int_ids(self.excel_rows(dt), mapping.raw_key(dt, "titleTextMapHash")) - {0}
            )
        titles = {
            loc: {str(h): v for h in title_h if (v := _lu(loc, h)) is not None}
            for loc in ct.LOCALES
        }
        return sm.CoreSchemaBootData(
            version=mapping.version,
            mapping=mapping,
            report=report,
            valid_hash_ints=tuple(h for h in keys if h != 0),
            manual_textmap=manual,
            title_textmaps=titles,
        )

    def _decode_excel(
        self, paths: Sequence[str], blobs: Iterable[bytes], ver: str | None = None
    ) -> list[Doc] | None:
        rows: list[Doc] = []
        for fp, blob in zip(paths, blobs, strict=False):
            try:
                rows.extend(_ROWS_DEC.decode(blob.removeprefix(ct.UTF8_BOM_BYTES)))
            except msgspec.DecodeError as exc:
                if ver is not None:
                    raise sm.SchemaError(
                        f"Failed to decode {fp!r} in snapshot {ver}: {exc}"
                    ) from exc
                return None
        return rows

    def preload_excel_tables(self, table_paths: Sequence[str]) -> None:
        xl_files: tuple[str, ...] | None = None
        groups: list[tuple[str, list[str]]] = []
        for tp in table_paths:
            if tp in self._excel:
                continue
            if "*" in tp and xl_files is None:
                xl_files = self.snapshot.list_files("ExcelBinOutput")
            if m := _match_excel_paths(self.snapshot, tp, xl_files):
                groups.append((tp, m))
        if all_p := [p for _, m in groups for p in m]:
            blobs = iter(read_bytes_batch(self.snapshot.primary_reader, all_p))
            for tp, m in groups:
                if rows := self._decode_excel(m, blobs):
                    self._excel[tp] = rows

    def has_excel_table(self, table_path: str) -> bool:
        return table_path in self._excel or bool(_match_excel_paths(self.snapshot, table_path))

    def excel_rows(self, table_path: str) -> list[Doc]:
        if table_path in self._excel:
            return self._excel[table_path]
        ver = self.snapshot.version.label
        if not (m := _match_excel_paths(self.snapshot, table_path)):
            raise sm.SchemaError(f"Missing Excel table {table_path!r} in snapshot {ver}")
        blobs = read_bytes_batch(self.snapshot.primary_reader, m)
        if not (rows := self._decode_excel(m, blobs, ver)):
            raise sm.SchemaError(f"Table {table_path!r} is empty in snapshot {ver}")
        self._excel[table_path] = rows
        return rows

    def has_source_profile(self, rows: Rows) -> bool:
        return self._rget("p", rows) is not None

    def source_profile(self, rows: Rows) -> SourceProfile:
        if (c := self._rget("p", rows)) is None:
            c = SourceProfile(rows)
            self._rset("p", rows, c)
        return cast("SourceProfile", c)

    def record_source_rows(self, source: str, rows: Rows) -> None:
        bucket = self._src_rows.setdefault(source, [])
        if not any(x is rows for x in bucket):
            bucket.append(rows)

    def canonicalize_source_rows(self, source: str, rows: list[Doc]) -> Rows:
        if not (cands := self._src_rows.get(source)):
            return rows
        n = len(rows)
        for c in cands:
            if len(c) == n and all(a is b for a, b in zip(rows, c, strict=True)):
                return c
        for c in cands:
            if len(c) > n:
                if (id_set := self._rget("ids", c)) is None:
                    id_set = {id(r) for r in c}
                    self._rset("ids", c, id_set)
                if all(id(r) in cast("set[int]", id_set) for r in rows):
                    self._rset("sup", rows, c)
                    return rows
        return rows

    def superset_source_profile(self, rows: Rows) -> SourceProfile | None:
        sup = self._rget("sup", rows)
        return self._rget("p", cast("Rows", sup)) if sup is not None else None

    def nested_rows(
        self,
        rows: Rows,
        raw_key: str,
        *,
        kind_mask: int | None = None,
        precomputed: list[Doc] | None = None,
    ) -> list[Doc]:
        if (c := self._rget("n", rows, raw_key)) is not None:
            return cast("list[Doc]", c)
        if precomputed is not None:
            res = precomputed
        else:
            if kind_mask is None and (
                p := self._rget("p", rows) or self.superset_source_profile(rows)
            ):
                kind_mask = cast("SourceProfile", p).kind_masks.get(raw_key, 0)
            res = extract_nested_rows(rows, raw_key, kind_mask=kind_mask)
        self._rset("n", rows, res, raw_key)
        if (sup := self._rget("sup", rows)) is not None and (
            sup_n := self._rget("n", cast("Rows", sup), raw_key)
        ) is not None:
            self._rset("sup", res, sup_n)
        return res

    def _dlg_reader(self) -> SnapshotReader:
        if self._dlg_rdr is None:
            self._dlg_rdr = self.snapshot.open_dialogue_reader()
        return self._dlg_rdr

    def has_binoutput_group(self, source_group: str) -> bool:
        return bool(self.binoutput_group_files(source_group))

    def binoutput_group_files(self, source_group: str) -> tuple[str, ...]:
        if source_group not in self._bo_files:
            self._bo_files[source_group] = list_binoutput_group_files(
                self._dlg_reader(), source_group
            )
        return self._bo_files[source_group]

    def binoutput_group_values(
        self, source_group: str, *, max_files: int | None = None
    ) -> list[Doc]:
        key = (source_group, max_files)
        if key in self._bo_vals:
            return self._bo_vals[key]
        if not (all_f := self.binoutput_group_files(source_group)):
            raise sm.SchemaError(f"No files found for BinOutput group {source_group!r}")
        sel = (
            [all_f[int(i * len(all_f) / max_files)] for i in range(max_files)]
            if max_files and len(all_f) > max_files
            else list(all_f)
        )
        blobs = read_bytes_batch(self._dlg_reader(), sel)
        docs: list[Doc] = []
        if source_group == sm.BINOUTPUT_VOICE_ITEMS_GROUP:
            for raw in [r for r in blobs if b'"Dialog"' in r or b'"DungeonReminder"' in r] or blobs:
                pl = raw.removeprefix(ct.UTF8_BOM_BYTES)
                try:
                    docs.extend(_VOICE_DEC.decode(pl).values())
                except msgspec.ValidationError:
                    if fb := _decode_doc(pl):
                        docs.extend(v for v in fb.values() if isinstance(v, dict))
                except msgspec.DecodeError:
                    continue
        else:
            if source_group == sm.BINOUTPUT_INTERACTION_GROUP:
                blobs = [r for r in blobs if b'"DIALOG"' in r] or blobs
            docs = [d for r in blobs if (d := _decode_doc(r)) is not None]
        if not docs:
            raise sm.SchemaError(
                f"No valid JSON object files decoded for BinOutput group {source_group!r}"
            )
        self._bo_vals[key] = docs
        return docs

    def int_stems(self, source_group: str, *, prefix: str = "", min_val: int = 0) -> set[int]:
        ck = f"{source_group}|{prefix}|{min_val}"
        if ck not in self._stems:
            self._stems[ck] = {
                v
                for p in self.binoutput_group_files(source_group)
                if (not prefix or p.startswith(prefix))
                and ct.is_ascii_int(s := Path(p).stem)
                and (v := int(s)) >= min_val
            }
        return self._stems[ck]

    def npc_other_talk_ids(self, talk_id_key: str) -> set[int]:
        paths = [
            p
            for p in self.binoutput_group_files(sm.BINOUTPUT_TALK_GROUP)
            if p.startswith("BinOutput/Talk/NpcOther/")
        ]
        out: set[int] = set()
        for raw in read_bytes_batch(self._dlg_reader(), paths):
            if d := _decode_doc(raw):
                v = d.get(talk_id_key)
                v = v if is_strict_int(v) else d.get("talkId")
                if is_strict_int(v) and v > 0:
                    out.add(v)
        return out
