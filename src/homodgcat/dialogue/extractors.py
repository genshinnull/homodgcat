from __future__ import annotations

import fnmatch
import functools
import logging
import operator
import threading
import types
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from typing import Protocol, cast, runtime_checkable

import msgspec

from homodgcat.core.types import UTF8_BOM_BYTES, decode_json_bytes, decode_json_rows, is_ascii_int
from homodgcat.dialogue import models as dm
from homodgcat.schemas import models as sm
from homodgcat.schemas.helpers import (
    is_active_binoutput_doc,
    is_strict_dict_list,
    is_strict_dict_list_list,
    is_strict_int,
    list_binoutput_group_files,
)
from homodgcat.sources.base import SnapshotReader, read_bytes_batch
from homodgcat.text.metadata import extract_localization_subtitle_map

logger = logging.getLogger(__name__)

_BINOUTPUT_CHUNK_SIZE = 512
_ANECDOTE_COND_TYPE = "QUEST_COND_ANECDOTE_STATE_EQUALS"
_CODEX_GENDER_ITEM_TYPE = "SingleDialogGender"
_CODEX_PLAYER_TEXT_TYPE = "SpeakerPlayer"
_IGNORED_QUEST_TAGS: frozenset[str] = frozenset({"MAINQUEST_TAG_ANECDOTE"})
type _SourceMappingKey = tuple[tuple[tuple[str, str], ...], tuple[str, ...]]
type _TalkPayload = tuple[int, str | None, tuple[dm.RawDialogNode, ...]]


class _RejectedTalk(msgspec.Struct, frozen=True, gc=False):
    talk_id: int | None = None


type _TalkBlobResult = _TalkPayload | _RejectedTalk | None


@runtime_checkable
class _OidSnapshotReader(Protocol):
    def blob_oid(self, path: str) -> str | None: ...


class DialogueBlobCache:
    __slots__ = ("_buckets", "_lock", "ordinary_talks")

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.ordinary_talks: dict[_SourceMappingKey, dict[str, _TalkBlobResult]] = {}
        self._buckets: dict[object, dict[str, object]] = {}

    def bucket[T](self, key: object) -> dict[str, T]:
        return cast("dict[str, T]", self._buckets.setdefault(key, {}))

    def get_or_load[T](
        self,
        reader: SnapshotReader,
        path: str,
        cache_key: object,
        load_fn: Callable[[], T | None],
        *,
        cached: bool = True,
    ) -> T | None:
        oid = reader.blob_oid(path) if cached and isinstance(reader, _OidSnapshotReader) else None
        if oid is not None:
            with self._lock:
                if (hit := self.bucket(cache_key).get(oid)) is not None:
                    return cast("T", hit)
        value = load_fn()
        if oid is not None and value is not None:
            with self._lock:
                self.bucket(cache_key)[oid] = value
        return value

    def iter_blobs[T](
        self,
        reader: SnapshotReader,
        paths: Sequence[str],
        cache_key: object,
        parse_blob: Callable[[str, bytes], tuple[T, bool]],
        *,
        ordinary_key: _SourceMappingKey | None = None,
    ) -> Iterator[tuple[str, T]]:
        with self._lock:
            target_bucket = (
                cast("dict[str, T]", self.ordinary_talks.setdefault(ordinary_key, {}))
                if ordinary_key is not None
                else self.bucket(cache_key)
            )
        return _iter_cached_blobs(reader, paths, target_bucket, self._lock, parse_blob)


_OPT_INT_TYPE: object = int | None
_OPT_STR_TYPE: object = str | None
_OPT_BOOL_TYPE: object = bool | None
_OPT_INT_TUPLE_TYPE: object = tuple[int, ...] | None
_GET_DECODED_NODE = operator.attrgetter(
    "node_id",
    "next_dialogs",
    "talk_role",
    "content_hash",
    "role_name_hash",
    "title_hash",
    "talk_show_type",
    "option_icon",
)
_GET_DECODED_ROLE = operator.attrgetter("role_type", "role_id")
_GET_DECODED_TALK = operator.attrgetter("talk_id", "fallback_talk_id", "talk_type", "dialog_list")
_GET_IA_GROUP = operator.attrgetter("group")
_GET_IA_ACT_TYPE = operator.attrgetter("act_type")
_GET_IA_DIALOG_ID = operator.attrgetter("dialog_id")
_GET_IA_OTHER_DIALOG = operator.attrgetter("dialog_id", "dialog_id_other", "audio_dialog_id")
_GET_IA_SELECT = operator.attrgetter("dialog_id_list", "grp_id_list")
_GET_IA_CUTSCENE = operator.attrgetter("cutscene_index")
_GET_QUEST_DOC = operator.attrgetter(
    "quest_id", "subquests", "talks", "dialog_list", "freestyle_dic"
)
_GET_QUEST_SUB = operator.attrgetter(
    "sub_id",
    "order",
    "desc_hash",
    "step_desc_hash",
    "show_type",
    "finish_conds",
    "exclusive_npc_ids",
)
_GET_FINISH_COND = operator.attrgetter("cond_type", "param")
_GET_BEGIN_COND = operator.attrgetter("cond_type", "param")
_GET_QUEST_TALK = operator.attrgetter(
    "talk_id",
    "init_dialog",
    "next_talks",
    "begin_conds",
    "begin_cond_comb",
    "npc_ids",
    "perform_cfg",
)
_GET_GROUP_DOC = operator.attrgetter("doc_target", "group_id", "config_id", "talks")
_GET_GROUP_TALK = operator.attrgetter(
    "talk_id",
    "init_dialog",
    "item_target",
    "npc_ids",
    "next_talks",
    "begin_conds",
    "begin_cond_comb",
    "perform_cfg",
)
_GET_CODEX_DOC = operator.attrgetter("quest_id", "subquests")
_GET_CODEX_SUB = operator.attrgetter("title_dict", "items")
_GET_CODEX_ITEM = operator.attrgetter(
    "item_id",
    "next_item_id",
    "next_item_ids",
    "cutscene_index",
    "item_type",
    "speaker_text",
    "dialogs",
)
_GET_CODEX_DLG = operator.attrgetter("sound_id", "sound_type", "next_item_id")
_GET_CUTSCENE_VC = operator.attrgetter("sub_id", "sub_other", "video_name", "video_other")
_STORY_NARRATOR_NPC = "STORY_NARRATOR_TYPE_NPC"
_STORY_BOUNDARY_EFFECTOR_TYPES: frozenset[str] = frozenset(
    {"ACT_BOUNDARY_EFFECTOR_CANCEL", "ACT_BOUNDARY_EFFECTOR_END"}
)
_IA_BRANCH_ACTION_TYPES: frozenset[str] = frozenset({"CONDITION_JUMP_GROUP", "RANDOM_JUMP_GROUP"})
_INTERACTION_DIALOG_TYPES: frozenset[str] = frozenset({"DIALOG", "DIALOG_CLEAR"})
_INTERACTION_OTHER_DIALOG_TYPES: frozenset[str] = frozenset(
    {"BLACK_SCREEN", "SIMPLE_BLACK_SCREEN", "SPEECH_BUBBLE"}
)
_RELEVANT_IA_ACTION_TYPES: frozenset[str] = (
    _IA_BRANCH_ACTION_TYPES
    | _INTERACTION_DIALOG_TYPES
    | _INTERACTION_OTHER_DIALOG_TYPES
    | frozenset({"DIALOG_SELECT", "CUTSCENE"})
)
_DIALOG_NODE_SPECS: tuple[tuple[str, object, str], ...] = (
    ("node_id", _OPT_INT_TYPE, "id"),
    ("next_dialogs", _OPT_INT_TUPLE_TYPE, "nextDialogs"),
    ("content_hash", _OPT_INT_TYPE, "talkContentTextMapHash"),
    ("role_name_hash", _OPT_INT_TYPE, "talkRoleNameTextMapHash"),
    ("title_hash", _OPT_INT_TYPE, "talkTitleTextMapHash"),
    ("talk_show_type", _OPT_STR_TYPE, "talkShowType"),
    ("option_icon", _OPT_STR_TYPE, "optionIcon"),
)


class _TypedDecoder[T](Protocol):
    def decode(self, buf: bytes) -> T: ...


def _define_dynamic_struct(
    name: str,
    specs: Sequence[tuple[str, object, str | None]],
    *,
    required_keys: frozenset[str] = frozenset(),
) -> type[msgspec.Struct] | None:
    required_fields: list[tuple[str, object, object]] = []
    optional_fields: list[tuple[str, object, object]] = []
    namespace: dict[str, object] = {}
    seen_keys: set[str] = set()
    for attr_name, field_type, raw_key in specs:
        if raw_key is None:
            namespace[attr_name] = None
        elif raw_key in seen_keys:
            return None
        else:
            seen_keys.add(raw_key)
            if raw_key in required_keys:
                required_fields.append((attr_name, field_type, msgspec.field(name=raw_key)))
            else:
                optional_fields.append(
                    (attr_name, field_type, msgspec.field(name=raw_key, default=None))
                )
    for idx, req_key in enumerate(sorted(required_keys - seen_keys)):
        required_fields.append((f"_req_{idx}", object, msgspec.field(name=req_key)))
    return msgspec.defstruct(
        name, required_fields + optional_fields, namespace=namespace or None, frozen=True, gc=False
    )


def _build_dialog_node_struct(
    get_raw_key: Callable[[str], str | None],
    *,
    required_keys: frozenset[str] = frozenset(),
) -> type[msgspec.Struct] | None:
    role_key = get_raw_key("dialogList.talkRole")
    role_struct = (
        _define_dynamic_struct(
            "_DecodedTalkRole",
            (
                ("role_type", _OPT_STR_TYPE, get_raw_key("dialogList.talkRole.type")),
                ("role_id", str | int | None, get_raw_key("dialogList.talkRole.id")),
            ),
        )
        if role_key
        else None
    )
    if role_key and not role_struct:
        return None
    node_specs = [
        *(
            (attr_name, field_type, get_raw_key(f"dialogList.{field_key}"))
            for attr_name, field_type, field_key in _DIALOG_NODE_SPECS
        ),
        ("talk_role", operator.or_(role_struct, None) if role_struct else None, role_key),
    ]
    return _define_dynamic_struct("_DecodedDialogNode", node_specs, required_keys=required_keys)


@functools.lru_cache(maxsize=64)
def _talk_doc_decoder(
    source_key: _SourceMappingKey,
    talk_id_key: str,
    talk_type_key: str | None,
    dialog_list_key: str,
) -> _TypedDecoder[msgspec.Struct] | None:
    field_map_items, required_element_keys = source_key
    get_raw_key = dict(field_map_items).get
    if (
        node_struct := _build_dialog_node_struct(
            get_raw_key, required_keys=frozenset(required_element_keys)
        )
    ) is None:
        return None
    dialog_list_type = operator.or_(types.GenericAlias(list, (node_struct,)), None)
    fallback_talk_id_key = (
        "talkId"
        if talk_id_key != "talkId" and "talkId" not in {talk_type_key, dialog_list_key}
        else None
    )
    doc_struct = _define_dynamic_struct(
        "_DecodedTalkDoc",
        (
            ("talk_id", _OPT_INT_TYPE, talk_id_key),
            ("fallback_talk_id", _OPT_INT_TYPE, fallback_talk_id_key),
            ("talk_type", _OPT_STR_TYPE, talk_type_key),
            ("dialog_list", dialog_list_type, dialog_list_key),
        ),
    )
    return (
        cast("_TypedDecoder[msgspec.Struct]", msgspec.json.Decoder(doc_struct))
        if doc_struct
        else None
    )


@functools.lru_cache(maxsize=64)
def _quest_doc_decoder(source_key: _SourceMappingKey) -> _TypedDecoder[msgspec.Struct] | None:
    field_map_items, required_element_keys = source_key
    fields = dict(field_map_items)
    get_key = fields.get
    fc_struct = _define_dynamic_struct(
        "_DecodedFinishCond",
        (
            ("cond_type", _OPT_STR_TYPE, fields["subQuests.finishCond.type"]),
            ("param", _OPT_INT_TUPLE_TYPE, fields["subQuests.finishCond.param"]),
        ),
    )
    if fc_struct is None:
        return None
    sub_struct = _define_dynamic_struct(
        "_DecodedQuestSub",
        (
            ("sub_id", _OPT_INT_TYPE, fields["subQuests.subId"]),
            ("order", _OPT_INT_TYPE, fields["subQuests.order"]),
            ("desc_hash", _OPT_INT_TYPE, fields["subQuests.descTextMapHash"]),
            ("step_desc_hash", _OPT_INT_TYPE, fields["subQuests.stepDescTextMapHash"]),
            ("show_type", _OPT_STR_TYPE, get_key("subQuests.showType")),
            (
                "finish_conds",
                operator.or_(types.GenericAlias(list, (fc_struct,)), None),
                fields["subQuests.finishCond"],
            ),
            ("exclusive_npc_ids", _OPT_INT_TUPLE_TYPE, get_key("subQuests.exclusiveNpcList")),
        ),
        required_keys=frozenset(required_element_keys),
    )
    bc_struct = _define_dynamic_struct(
        "_DecodedBeginCond",
        (
            ("cond_type", _OPT_STR_TYPE, fields["talks.beginCond.type"]),
            ("param", list[str | int] | None, fields["talks.beginCond.param"]),
        ),
    )
    if sub_struct is None or bc_struct is None:
        return None
    talk_struct = _define_dynamic_struct(
        "_DecodedQuestTalk",
        (
            ("talk_id", _OPT_INT_TYPE, fields["talks.id"]),
            ("init_dialog", _OPT_INT_TYPE, fields["talks.initDialog"]),
            ("next_talks", _OPT_INT_TUPLE_TYPE, fields["talks.nextTalks"]),
            (
                "begin_conds",
                operator.or_(types.GenericAlias(list, (bc_struct,)), None),
                fields["talks.beginCond"],
            ),
            ("begin_cond_comb", _OPT_STR_TYPE, fields["talks.beginCondComb"]),
            ("npc_ids", _OPT_INT_TUPLE_TYPE, get_key("talks.npcId")),
            ("perform_cfg", _OPT_STR_TYPE, get_key("talks.performCfg")),
        ),
    )
    node_struct = _build_dialog_node_struct(get_key)
    if talk_struct is None or node_struct is None:
        return None
    doc_struct = _define_dynamic_struct(
        "_DecodedQuestDoc",
        (
            ("quest_id", _OPT_INT_TYPE, fields["id"]),
            (
                "subquests",
                operator.or_(types.GenericAlias(list, (sub_struct,)), None),
                fields["subQuests"],
            ),
            (
                "talks",
                operator.or_(types.GenericAlias(list, (talk_struct,)), None),
                fields["talks"],
            ),
            (
                "dialog_list",
                operator.or_(types.GenericAlias(list, (node_struct,)), None),
                fields["dialogList"],
            ),
            ("freestyle_dic", dict[str, object] | None, get_key("freeStyleDic")),
        ),
    )
    return (
        cast("_TypedDecoder[msgspec.Struct]", msgspec.json.Decoder(doc_struct))
        if doc_struct
        else None
    )


@functools.lru_cache(maxsize=64)
def _group_links_doc_decoder(
    source_key: _SourceMappingKey,
    doc_target_field: str | None,
    item_target_field: str | None,
) -> _TypedDecoder[msgspec.Struct] | None:
    field_map_items, required_element_keys = source_key
    fields = dict(field_map_items)
    get_key = fields.get
    bc_key = get_key("talks.beginCond")
    bc_type_key = get_key("talks.beginCond.type")
    bc_param_key = get_key("talks.beginCond.param")
    bc_struct = (
        _define_dynamic_struct(
            "_DecodedGroupBeginCond",
            (
                ("cond_type", _OPT_STR_TYPE, bc_type_key),
                ("param", list[str | int] | None, bc_param_key),
            ),
        )
        if bc_key and bc_type_key and bc_param_key
        else None
    )
    if bc_key and bc_type_key and bc_param_key and bc_struct is None:
        return None
    talk_struct = _define_dynamic_struct(
        "_DecodedGroupTalk",
        (
            ("talk_id", _OPT_INT_TYPE, fields["talks.id"]),
            ("init_dialog", _OPT_INT_TYPE, fields["talks.initDialog"]),
            (
                "item_target",
                _OPT_INT_TYPE,
                fields[item_target_field] if item_target_field else None,
            ),
            ("npc_ids", _OPT_INT_TUPLE_TYPE, get_key("talks.npcId")),
            ("next_talks", _OPT_INT_TUPLE_TYPE, get_key("talks.nextTalks")),
            (
                "begin_conds",
                operator.or_(types.GenericAlias(list, (bc_struct,)), None) if bc_struct else None,
                bc_key if bc_struct else None,
            ),
            ("begin_cond_comb", _OPT_STR_TYPE, get_key("talks.beginCondComb")),
            ("perform_cfg", _OPT_STR_TYPE, get_key("talks.performCfg")),
        ),
        required_keys=frozenset(required_element_keys),
    )
    if talk_struct is None:
        return None
    doc_struct = _define_dynamic_struct(
        "_DecodedGroupDoc",
        (
            ("doc_target", _OPT_INT_TYPE, fields[doc_target_field] if doc_target_field else None),
            ("group_id", _OPT_INT_TYPE, get_key("groupId")),
            ("config_id", _OPT_INT_TYPE, get_key("configId")),
            (
                "talks",
                operator.or_(types.GenericAlias(list, (talk_struct,)), None),
                fields["talks"],
            ),
        ),
    )
    return (
        cast("_TypedDecoder[msgspec.Struct]", msgspec.json.Decoder(doc_struct))
        if doc_struct
        else None
    )


@functools.lru_cache(maxsize=64)
def _codex_quest_doc_decoder(source_key: _SourceMappingKey) -> _TypedDecoder[msgspec.Struct] | None:
    field_map_items, required_element_keys = source_key
    fields = dict(field_map_items)
    get_key = fields.get
    title_struct = _define_dynamic_struct(
        "_DecodedCodexTitle",
        (("text_id", _OPT_INT_TYPE, fields["subQuests.subQuestTitle.textId"]),),
    )
    spk_key = get_key("subQuests.items.speakerText")
    spk_type_key = get_key("subQuests.items.speakerText.textType")
    spk_struct = (
        _define_dynamic_struct(
            "_DecodedCodexSpeakerText",
            (("text_type", _OPT_STR_TYPE, spk_type_key),),
        )
        if spk_key and spk_type_key
        else None
    )
    dlg_struct = _define_dynamic_struct(
        "_DecodedCodexDialog",
        (
            ("sound_id", _OPT_INT_TYPE, fields["subQuests.items.dialogs.soundId"]),
            ("sound_type", _OPT_STR_TYPE, get_key("subQuests.items.dialogs.soundType")),
            ("next_item_id", _OPT_INT_TYPE, get_key("subQuests.items.dialogs.nextItemId")),
        ),
    )
    if (
        title_struct is None
        or dlg_struct is None
        or (spk_key and spk_type_key and spk_struct is None)
    ):
        return None
    item_struct = _define_dynamic_struct(
        "_DecodedCodexItem",
        (
            ("item_id", _OPT_INT_TYPE, fields["subQuests.items.itemId"]),
            ("next_item_id", _OPT_INT_TYPE, fields["subQuests.items.nextItemId"]),
            ("next_item_ids", _OPT_INT_TUPLE_TYPE, get_key("subQuests.items.nextItemIdList")),
            ("cutscene_index", _OPT_INT_TYPE, get_key("subQuests.items.cutsceneIndex")),
            ("item_type", _OPT_STR_TYPE, get_key("subQuests.items.itemType")),
            (
                "speaker_text",
                operator.or_(spk_struct, None) if spk_struct else None,
                spk_key if spk_struct else None,
            ),
            (
                "dialogs",
                operator.or_(types.GenericAlias(list, (dlg_struct,)), None),
                fields["subQuests.items.dialogs"],
            ),
        ),
    )
    if item_struct is None:
        return None
    sub_struct = _define_dynamic_struct(
        "_DecodedCodexSub",
        (
            ("title_dict", operator.or_(title_struct, None), fields["subQuests.subQuestTitle"]),
            (
                "items",
                operator.or_(types.GenericAlias(list, (item_struct,)), None),
                fields["subQuests.items"],
            ),
        ),
        required_keys=frozenset(required_element_keys),
    )
    if sub_struct is None:
        return None
    doc_struct = _define_dynamic_struct(
        "_DecodedCodexDoc",
        (
            ("quest_id", _OPT_INT_TYPE, fields["mainQuestId"]),
            (
                "subquests",
                operator.or_(types.GenericAlias(list, (sub_struct,)), None),
                fields["subQuests"],
            ),
        ),
    )
    return (
        cast("_TypedDecoder[msgspec.Struct]", msgspec.json.Decoder(doc_struct))
        if doc_struct
        else None
    )


@functools.lru_cache(maxsize=64)
def _cutscene_doc_decoder(source_key: _SourceMappingKey) -> _TypedDecoder[msgspec.Struct] | None:
    field_map_items, _ = source_key
    fields = dict(field_map_items)
    get_key = fields.get
    vc_struct = _define_dynamic_struct(
        "_DecodedCutsceneVC",
        (
            ("sub_id", _OPT_INT_TYPE, fields["normal.videoConfig.subtitleId"]),
            ("sub_other", _OPT_INT_TYPE, get_key("normal.videoConfig.subtitleIdOther")),
            ("video_name", _OPT_STR_TYPE, fields["normal.videoConfig.videoName"]),
            ("video_other", _OPT_STR_TYPE, get_key("normal.videoConfig.videoNameOther")),
        ),
    )
    if vc_struct is None:
        return None
    normal_struct = _define_dynamic_struct(
        "_DecodedCutsceneNormal",
        (("video_config", operator.or_(vc_struct, None), fields["normal.videoConfig"]),),
    )
    if normal_struct is None:
        return None
    doc_struct = _define_dynamic_struct(
        "_DecodedCutsceneDoc",
        (("normal", operator.or_(normal_struct, None), fields["normal"]),),
    )
    return (
        cast("_TypedDecoder[msgspec.Struct]", msgspec.json.Decoder(doc_struct))
        if doc_struct
        else None
    )


@functools.lru_cache(maxsize=64)
def _interaction_doc_decoder(
    group_key: str,
    type_key: str,
    dialog_key: str,
    dialog_other_key: str | None,
    dialog_list_key: str | None,
    grp_list_key: str | None,
    audio_dialog_key: str | None,
    cutscene_key: str | None,
) -> _TypedDecoder[msgspec.Struct] | None:
    effective_other = dialog_other_key if dialog_other_key != dialog_key else None
    action_struct = _define_dynamic_struct(
        "_DecodedIAAction",
        (
            ("act_type", _OPT_STR_TYPE, type_key),
            ("dialog_id", _OPT_INT_TYPE, dialog_key),
            ("dialog_id_other", _OPT_INT_TYPE, effective_other),
            ("dialog_id_list", _OPT_INT_TUPLE_TYPE, dialog_list_key),
            ("grp_id_list", _OPT_INT_TUPLE_TYPE, grp_list_key),
            ("audio_dialog_id", _OPT_INT_TYPE, audio_dialog_key),
            ("cutscene_index", _OPT_INT_TYPE, cutscene_key),
        ),
    )
    if action_struct is None:
        return None
    inner_list = types.GenericAlias(list, (action_struct,))
    group_type = operator.or_(types.GenericAlias(list, (inner_list,)), None)
    doc_struct = _define_dynamic_struct(
        "_DecodedIADoc",
        (("group", group_type, group_key),),
    )
    return (
        cast("_TypedDecoder[msgspec.Struct]", msgspec.json.Decoder(doc_struct))
        if doc_struct
        else None
    )


@functools.lru_cache(maxsize=64)
def _row_list_decoder(
    keys: tuple[str, ...], field_types: tuple[object, ...]
) -> _TypedDecoder[list[msgspec.Struct]] | None:
    row_struct = _define_dynamic_struct(
        "_DecodedExcelRow",
        [
            (f"col_{idx}", field_type, key)
            for idx, (field_type, key) in enumerate(zip(field_types, keys, strict=True))
        ],
    )
    if row_struct is None:
        return None
    decoder_factory = cast(
        "Callable[[object], _TypedDecoder[list[msgspec.Struct]]]",
        msgspec.json.Decoder,
    )
    return decoder_factory(types.GenericAlias(list, (row_struct,)))


def _decode_typed_rows(
    raw: bytes,
    keys: tuple[str, ...],
    field_types: tuple[object, ...],
    *,
    context: str,
    version_label: str,
) -> list[tuple[object, ...]]:
    if (decoder := _row_list_decoder(keys, field_types)) is not None:
        try:
            body = raw[3:] if raw.startswith(UTF8_BOM_BYTES) else raw
            return [msgspec.structs.astuple(row) for row in decoder.decode(body)]
        except msgspec.ValidationError:
            pass
        except msgspec.DecodeError:
            decode_json_rows(raw, context=context, version_label=version_label)
            return []
    return [
        tuple(row.get(key) for key in keys)
        for row in decode_json_rows(raw, context=context, version_label=version_label)
    ]


def _source_mapping_key(entry: sm.SourceFieldMapping) -> _SourceMappingKey:
    return (tuple(sorted(entry.fields.items())), entry.required_element_keys)


def _as_int(value: object) -> int | None:
    return value if type(value) is int else None


def _nonzero_int(value: object) -> int | None:
    return value if type(value) is int and value != 0 else None


def _as_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _as_bool(value: object) -> bool:
    return value is True


def _quest_tag(value: object) -> str | None:
    tag = _as_str(value)
    return None if tag is None or tag in _IGNORED_QUEST_TAGS else tag


def _as_ints(value: object) -> tuple[int, ...]:
    if type(value) is tuple:
        return cast("tuple[int, ...]", value)
    return (
        tuple(item for item in value if type(item) is int)
        if isinstance(value, list) and value
        else ()
    )


@functools.lru_cache(maxsize=64)
def _begin_cond_struct(type_key: str, param_key: str) -> type[msgspec.Struct] | None:
    return _define_dynamic_struct(
        "_DecodedExcelBeginCond",
        (
            ("cond_type", _OPT_STR_TYPE, type_key),
            ("param", list[str | int] | None, param_key),
        ),
    )


def _positive_unique_ints(value: object) -> tuple[int, ...]:
    raw_ints = _as_ints(value)
    if not raw_ints:
        return ()
    if len(raw_ints) == 1:
        item = raw_ints[0]
        return (item,) if item > 0 else ()
    return tuple(dict.fromkeys(item for item in raw_ints if item > 0))


def _extract_freestyle_npc_ids(value: object) -> tuple[int, ...]:
    if not isinstance(value, dict) or not value:
        return ()
    ids: list[int] = []
    seen: set[int] = set()
    for raw_key in value:
        if isinstance(raw_key, str) and is_ascii_int(raw_key):
            npc_id = int(raw_key)
            if npc_id > 0 and npc_id not in seen:
                seen.add(npc_id)
                ids.append(npc_id)
    return tuple(ids)


def _extract_begin_conds(
    raw_conds: object, type_key: str | None, param_key: str | None
) -> tuple[dm.RawBeginCond, ...]:
    if not isinstance(raw_conds, list) or not raw_conds or not type_key or not param_key:
        return ()
    first = raw_conds[0]
    if isinstance(first, msgspec.Struct):
        get_bc = _GET_BEGIN_COND
        return tuple(
            dm.RawBeginCond(type=cond_type, param=_as_strs(bc_param))
            for cond in raw_conds
            for cond_type, bc_param in (get_bc(cond),)
            if isinstance(cond_type, str) and cond_type
        )
    return tuple(
        dm.RawBeginCond(type=cond_type, param=_as_strs(cond.get(param_key)))
        for cond in raw_conds
        if isinstance(cond, dict) and (cond_type := _as_str(cond.get(type_key)))
    )


def _extract_anecdote_cond_ids(begin_conds: Sequence[dm.RawBeginCond]) -> tuple[int, ...]:
    if not begin_conds:
        return ()
    ids: list[int] = []
    seen: set[int] = set()
    for cond in begin_conds:
        if cond.type == _ANECDOTE_COND_TYPE and cond.param and is_ascii_int(cond.param[0]):
            anecdote_id = int(cond.param[0])
            if anecdote_id > 0 and anecdote_id not in seen:
                seen.add(anecdote_id)
                ids.append(anecdote_id)
    return tuple(ids)


def _as_strs(value: object) -> tuple[str, ...]:
    return (
        tuple(
            item if isinstance(item, str) else str(item) if type(item) is int else ""
            for item in value
        )
        if isinstance(value, list) and value
        else ()
    )


def _field_keys(fields: Mapping[str, str], keys: str) -> tuple[str, ...]:
    return tuple(fields[key] for key in keys.split())


def _iter_cached_blobs[T](
    reader: SnapshotReader,
    paths: Sequence[str],
    group_cache: dict[str, T],
    cache_lock: threading.Lock,
    parse_blob: Callable[[str, bytes], tuple[T, bool]],
) -> Iterator[tuple[str, T]]:
    if not paths:
        return
    if not isinstance(reader, _OidSnapshotReader):
        for offset in range(0, len(paths), _BINOUTPUT_CHUNK_SIZE):
            chunk = paths[offset : offset + _BINOUTPUT_CHUNK_SIZE]
            for path, raw in zip(chunk, read_bytes_batch(reader, chunk), strict=True):
                yield path, parse_blob(path, raw)[0]
        return
    path_oids = [reader.blob_oid(path) for path in paths]
    resolved: dict[str, T] = {}
    new_entries: dict[str, T] = {}
    first_pass: dict[str, T] = {}
    to_read: list[tuple[str, str | None]] = []
    scheduled: set[str] = set()
    with cache_lock:
        for path, oid in zip(paths, path_oids, strict=True):
            if oid is None:
                to_read.append((path, None))
            elif oid in group_cache:
                resolved[oid] = group_cache[oid]
            elif oid not in scheduled:
                scheduled.add(oid)
                to_read.append((path, oid))
    for offset in range(0, len(to_read), _BINOUTPUT_CHUNK_SIZE):
        pairs = to_read[offset : offset + _BINOUTPUT_CHUNK_SIZE]
        for (path, oid), raw in zip(
            pairs, read_bytes_batch(reader, [pair_path for pair_path, _ in pairs]), strict=True
        ):
            parsed, cacheable = parse_blob(path, raw)
            if oid is not None and cacheable:
                resolved[oid] = new_entries[oid] = parsed
            else:
                first_pass[path] = parsed
    if new_entries:
        with cache_lock:
            group_cache.update(new_entries)
    for path, oid in zip(paths, path_oids, strict=True):
        yield (
            path,
            resolved[oid]
            if oid is not None and oid in resolved
            else first_pass[path]
            if path in first_pass
            else parse_blob(path, reader.read_bytes(path))[0],
        )


def _extract_dialog_nodes(
    raw_list: Sequence[object], fields: Mapping[str, str], *, typed: bool = False
) -> tuple[dm.RawDialogNode, ...]:
    node_cls = dm.RawDialogNode
    if typed:
        nodes: list[dm.RawDialogNode] = []
        append = nodes.append
        get_node = _GET_DECODED_NODE
        get_role = _GET_DECODED_ROLE
        for item in raw_list:
            (
                node_id,
                next_dialogs,
                role,
                content_hash,
                role_name_hash,
                title_hash,
                show_type,
                option_icon,
            ) = get_node(item)
            if type(node_id) is not int:
                continue
            role_type, role_id = (
                get_role(role) if isinstance(role, msgspec.Struct) else (None, None)
            )
            append(
                node_cls(
                    node_id,
                    cast("tuple[int, ...]", next_dialogs) if type(next_dialogs) is tuple else (),
                    role_type if isinstance(role_type, str) and role_type else None,
                    role_id
                    if isinstance(role_id, str)
                    else str(role_id)
                    if type(role_id) is int
                    else None,
                    content_hash if type(content_hash) is int and content_hash else None,
                    role_name_hash if type(role_name_hash) is int and role_name_hash else None,
                    title_hash if type(title_hash) is int and title_hash else None,
                    show_type if isinstance(show_type, str) and show_type else None,
                    option_icon if isinstance(option_icon, str) and option_icon else None,
                )
            )
        return tuple(nodes)
    id_key, next_key, *rest_keys = (
        fields.get(f"dialogList.{key}") for _, _, key in _DIALOG_NODE_SPECS
    )
    role_key, role_type_key, role_id_key = (
        fields.get(f"dialogList.{key}") for key in ("talkRole", "talkRole.type", "talkRole.id")
    )
    assert id_key is not None
    return tuple(
        node_cls(
            id=node_id,
            next_dialogs=_as_ints(item.get(next_key)) if next_key else (),
            talk_role_type=(
                _as_str(role.get(role_type_key))
                if isinstance(role, dict) and role_type_key
                else None
            ),
            talk_role_id=(
                role_id
                if isinstance(role_id, str)
                else str(role_id)
                if type(role_id) is int
                else None
            ),
            content_hash=_nonzero_int(item.get(rest_keys[0])) if rest_keys[0] else None,
            role_name_hash=_nonzero_int(item.get(rest_keys[1])) if rest_keys[1] else None,
            title_hash=_nonzero_int(item.get(rest_keys[2])) if rest_keys[2] else None,
            talk_show_type=_as_str(item.get(rest_keys[3])) if rest_keys[3] else None,
            option_icon=_as_str(item.get(rest_keys[4])) if rest_keys[4] else None,
        )
        for item in raw_list
        if isinstance(item, dict) and (node_id := _as_int(item.get(id_key))) is not None
        for role in (item.get(role_key) if role_key else None,)
        for role_id in (role.get(role_id_key) if isinstance(role, dict) and role_id_key else None,)
    )


def _extract_talk_excel_links(
    reader: SnapshotReader,
    field_mapping: sm.FieldMapping,
    *,
    version_label: str,
    blob_cache: DialogueBlobCache,
) -> tuple[dm.RawTalkLink, ...]:
    if sm.TALK_EXCEL_TABLE not in field_mapping.sources:
        return ()
    excel_files = sorted(
        path
        for path in reader.list_files("ExcelBinOutput")
        if fnmatch.fnmatchcase(path, sm.TALK_EXCEL_TABLE)
    )
    if not excel_files:
        return ()
    fields = field_mapping.get_fields(sm.TALK_EXCEL_TABLE)
    key_list: list[str] = [
        field_mapping.raw_key(sm.TALK_EXCEL_TABLE, field)
        for field in ("id", "questId", "initDialog", "loadType")
    ]
    type_list: list[object] = [_OPT_INT_TYPE, _OPT_INT_TYPE, _OPT_INT_TYPE, _OPT_STR_TYPE]
    npc_id_key = fields.get("npcId")
    npc_idx: int | None = None
    if npc_id_key is not None:
        npc_idx = len(key_list)
        key_list.append(npc_id_key)
        type_list.append(_OPT_INT_TUPLE_TYPE)
    bc_key = fields.get("beginCond")
    bc_type_key = fields.get("beginCond.type")
    bc_param_key = fields.get("beginCond.param")
    bc_idx: int | None = None
    if bc_key is not None and bc_type_key is not None and bc_param_key is not None:
        bc_idx = len(key_list)
        key_list.append(bc_key)
        bc_struct = _begin_cond_struct(bc_type_key, bc_param_key)
        type_list.append(
            operator.or_(types.GenericAlias(list, (bc_struct,)), None)
            if bc_struct is not None
            else object
        )
    next_talks_key = fields.get("nextTalks")
    next_idx: int | None = None
    if next_talks_key is not None:
        next_idx = len(key_list)
        key_list.append(next_talks_key)
        type_list.append(_OPT_INT_TUPLE_TYPE)
    perf_cfg_key = fields.get("performCfg")
    perf_idx: int | None = None
    if perf_cfg_key is not None:
        perf_idx = len(key_list)
        key_list.append(perf_cfg_key)
        type_list.append(_OPT_STR_TYPE)
    keys = tuple(key_list)
    row_types = tuple(type_list)

    def parse_one(path: str, raw: bytes) -> tuple[tuple[dm.RawTalkLink, ...], bool]:
        links: list[dm.RawTalkLink] = []
        for row in _decode_typed_rows(
            raw, keys, row_types, context=path, version_label=version_label
        ):
            if (talk_id := _as_int(row[0])) is None:
                continue
            quest_id = _nonzero_int(row[1])
            npc_ids = _positive_unique_ints(row[npc_idx]) if npc_idx is not None else ()
            begin_conds = (
                _extract_begin_conds(row[bc_idx], bc_type_key, bc_param_key)
                if bc_idx is not None
                else ()
            )
            anecdote_cond_ids = _extract_anecdote_cond_ids(begin_conds)
            next_talks = _as_ints(row[next_idx]) if next_idx is not None else ()
            perform_cfg = _as_str(row[perf_idx]) if perf_idx is not None else None
            if (
                quest_id is None
                and not npc_ids
                and not anecdote_cond_ids
                and not begin_conds
                and not next_talks
                and perform_cfg is None
            ):
                continue
            links.append(
                dm.RawTalkLink(
                    talk_id=talk_id,
                    init_dialog=_nonzero_int(row[2]),
                    target_id=quest_id,
                    load_type=_as_str(row[3]),
                    npc_ids=npc_ids,
                    anecdote_cond_ids=anecdote_cond_ids,
                    next_talks=next_talks,
                    begin_conds=begin_conds,
                    perform_cfg=perform_cfg,
                )
            )
        return tuple(links), True

    return tuple(
        talk_link
        for _, batch in blob_cache.iter_blobs(
            reader, excel_files, ("talk_excel", keys, bc_type_key, bc_param_key), parse_one
        )
        for talk_link in batch
    )


def _extract_talks(
    dialogue_reader: SnapshotReader,
    field_mapping: sm.FieldMapping,
    *,
    source_group: str,
    version_label: str,
    blob_cache: DialogueBlobCache,
    is_coop: bool,
    paths: Sequence[str] | None = None,
) -> tuple[tuple[dm.RawTalk, ...], frozenset[int], frozenset[str]]:
    if (source_entry := field_mapping.sources.get(source_group)) is None:
        return (), frozenset(), frozenset()
    fields = source_entry.fields
    required_element_keys = source_entry.required_element_keys
    sm_key = _source_mapping_key(source_entry)
    talk_id_key = fields["talkId"]
    talk_type_key = None if is_coop else fields.get("type")
    dialog_list_key = fields["dialogList"]
    decoder = _talk_doc_decoder(sm_key, talk_id_key, talk_type_key, dialog_list_key)
    fallback_fields = {**fields, "talkId": "talkId"} if talk_id_key != "talkId" else None

    def parse_blob(path: str, raw: bytes) -> tuple[_TalkBlobResult, bool]:
        if decoder is not None:
            try:
                talk_id, fallback_talk_id, talk_type, dialog_list = _GET_DECODED_TALK(
                    decoder.decode(raw.removeprefix(UTF8_BOM_BYTES))
                )
                resolved_talk_id = talk_id if type(talk_id) is int else fallback_talk_id
                if type(resolved_talk_id) is int:
                    if not isinstance(dialog_list, list) or not dialog_list:
                        return None, True
                    nodes = _extract_dialog_nodes(dialog_list, fields, typed=True)
                    return (
                        (
                            (
                                resolved_talk_id,
                                _as_str(talk_type) if talk_type_key else None,
                                nodes,
                            ),
                            True,
                        )
                        if nodes
                        else (None, True)
                    )
            except msgspec.ValidationError:
                pass
            except msgspec.DecodeError:
                decode_json_bytes(raw, context=path, version_label=version_label)
                return None, False
        if (parsed := decode_json_bytes(raw, context=path, version_label=version_label)) is None:
            return None, False
        if not isinstance(parsed, dict):
            return None, True
        use_fallback = (
            fallback_fields is not None
            and _as_int(parsed.get(talk_id_key)) is None
            and _as_int(parsed.get("talkId")) is not None
        )
        active_fields = (
            fallback_fields if (use_fallback and fallback_fields is not None) else fields
        )
        if not is_active_binoutput_doc(
            parsed, source_group, active_fields, required_element_keys=required_element_keys
        ):
            if is_active_binoutput_doc(
                parsed, source_group, active_fields, required_element_keys=()
            ):
                rej_talk_id = _as_int(parsed.get("talkId" if use_fallback else talk_id_key))
                return _RejectedTalk(rej_talk_id), True
            if any(
                key != "talks" and is_strict_dict_list(val) and val for key, val in parsed.items()
            ):
                rej_talk_id = _as_int(parsed.get(talk_id_key)) or _as_int(parsed.get("talkId"))
                return _RejectedTalk(rej_talk_id), True
            return None, True
        talk_id = _as_int(parsed.get("talkId" if use_fallback else talk_id_key))
        raw_dialogs = parsed.get(dialog_list_key)
        nodes = (
            _extract_dialog_nodes(raw_dialogs, fields)
            if talk_id is not None and isinstance(raw_dialogs, list)
            else ()
        )
        if not nodes or talk_id is None:
            return None, True
        return (talk_id, _as_str(parsed.get(talk_type_key)) if talk_type_key else None, nodes), True

    all_paths = list(
        paths if paths is not None else list_binoutput_group_files(dialogue_reader, source_group)
    )
    sub_ids = {
        path: int(parts[0])
        for path in (all_paths if is_coop else ())
        if len(parts := path.rsplit("/", 1)[-1].removesuffix(".json").split("_")) == 2
        and all(is_ascii_int(part) for part in parts)
    }
    target_paths = list(sub_ids) if is_coop else all_paths

    talks: list[dm.RawTalk] = []
    rejected_ids: set[int] = set()
    rejected_paths: set[str] = set()
    for path, item in blob_cache.iter_blobs(
        dialogue_reader,
        target_paths,
        ("coop", sm_key),
        parse_blob,
        ordinary_key=None if is_coop else sm_key,
    ):
        if item is None:
            continue
        if isinstance(item, _RejectedTalk):
            rejected_paths.add(path)
            if item.talk_id is not None:
                rejected_ids.add(item.talk_id)
            continue
        talks.append(
            dm.RawTalk(
                talk_id=item[0],
                source_path=path,
                talk_type="COOP" if is_coop else item[1],
                coop_sub_id=sub_ids[path] if is_coop else None,
                dialog_list=item[2],
            )
        )
    return tuple(talks), frozenset(rejected_ids), frozenset(rejected_paths)


def _extract_global_dialog_nodes(
    dialogue_reader: SnapshotReader,
    field_mapping: sm.FieldMapping,
    *,
    version_label: str,
    blob_cache: DialogueBlobCache,
) -> tuple[dm.RawDialogNode, ...]:
    if (
        source_entry := field_mapping.sources.get(sm.BINOUTPUT_TALK_GROUP)
    ) is None or not dialogue_reader.has_file(sm.GLOBAL_DIALOG_PATH):
        return ()
    fields = source_entry.fields
    global_path = sm.GLOBAL_DIALOG_PATH

    def _load() -> tuple[dm.RawDialogNode, ...] | None:
        parsed = decode_json_bytes(
            dialogue_reader.read_bytes(global_path),
            context=global_path,
            version_label=version_label,
        )
        if not isinstance(parsed, dict):
            return None
        raw_dialogs = parsed.get(fields["dialogList"])
        return (
            _extract_dialog_nodes(raw_dialogs, fields)
            if isinstance(raw_dialogs, list) and raw_dialogs
            else ()
        )

    return (
        blob_cache.get_or_load(
            dialogue_reader,
            global_path,
            ("global_dialog", _source_mapping_key(source_entry)),
            _load,
        )
        or ()
    )


def _extract_quest_binoutputs(
    dialogue_reader: SnapshotReader,
    field_mapping: sm.FieldMapping,
    *,
    version_label: str,
    blob_cache: DialogueBlobCache,
) -> dict[int, dm.RawQuestBinOutput]:
    if (source_entry := field_mapping.sources.get(sm.BINOUTPUT_QUEST_GROUP)) is None:
        return {}
    fields = source_entry.fields
    required_element_keys = source_entry.required_element_keys
    id_key, subquests_key, talks_key, dialog_list_key = _field_keys(
        fields, "id subQuests talks dialogList"
    )
    sub_id_key, sub_order_key, sub_desc_key, sub_step_key, fc_key, fc_type_key, fc_param_key = (
        _field_keys(
            fields,
            "subQuests.subId subQuests.order subQuests.descTextMapHash "
            "subQuests.stepDescTextMapHash subQuests.finishCond subQuests.finishCond.type "
            "subQuests.finishCond.param",
        )
    )
    sub_show_key = fields.get("subQuests.showType")
    sub_excl_npc_key = fields.get("subQuests.exclusiveNpcList")
    talk_id_key, talk_init_key, talk_next_key, bc_key, bc_comb_key, bc_type_key, bc_param_key = (
        _field_keys(
            fields,
            "talks.id talks.initDialog talks.nextTalks talks.beginCond talks.beginCondComb "
            "talks.beginCond.type talks.beginCond.param",
        )
    )
    talk_npc_key = fields.get("talks.npcId")
    talk_perf_key = fields.get("talks.performCfg")
    freestyle_key = fields.get("freeStyleDic")
    sm_key = _source_mapping_key(source_entry)
    decoder = _quest_doc_decoder(sm_key)
    get_doc = _GET_QUEST_DOC
    get_sub = _GET_QUEST_SUB
    get_fc = _GET_FINISH_COND
    get_bc = _GET_BEGIN_COND
    get_qtalk = _GET_QUEST_TALK

    def parse_blob(path: str, raw: bytes) -> tuple[dm.RawQuestBinOutput | None, bool]:
        if decoder is not None:
            try:
                quest_id, raw_subquests, raw_talks, raw_dialogs, raw_freestyle = get_doc(
                    decoder.decode(raw.removeprefix(UTF8_BOM_BYTES))
                )
                if type(quest_id) is not int or not isinstance(raw_subquests, list):
                    return None, True
                dialog_nodes = (
                    _extract_dialog_nodes(raw_dialogs, fields, typed=True)
                    if isinstance(raw_dialogs, list) and raw_dialogs
                    else ()
                )
                subquests: list[dm.RawSubquest] = []
                seen_subs: set[int] = set()
                had_duplicate = False
                for raw_sub in raw_subquests:
                    sub_id, sub_order, desc_h, step_h, show_t, raw_fcs, excl_npcs = get_sub(raw_sub)
                    if type(sub_id) is not int:
                        continue
                    if sub_id in seen_subs:
                        had_duplicate = True
                        logger.warning(
                            "[%s] Duplicate subId %d in quest %d (%s); keeping first",
                            version_label,
                            sub_id,
                            quest_id,
                            path,
                        )
                        continue
                    seen_subs.add(sub_id)
                    finish_conds = (
                        tuple(
                            dm.RawFinishCond(
                                type=cond_type,
                                param=cast("tuple[int, ...]", fc_param)
                                if type(fc_param) is tuple
                                else (),
                            )
                            for cond in raw_fcs
                            for cond_type, fc_param in (get_fc(cond),)
                            if isinstance(cond_type, str) and cond_type
                        )
                        if isinstance(raw_fcs, list) and raw_fcs
                        else ()
                    )
                    subquests.append(
                        dm.RawSubquest(
                            sub_id=sub_id,
                            order=sub_order if type(sub_order) is int else 0,
                            desc_hash=desc_h if type(desc_h) is int and desc_h else None,
                            step_desc_hash=step_h if type(step_h) is int and step_h else None,
                            show_type=show_t if isinstance(show_t, str) and show_t else None,
                            finish_conds=finish_conds,
                            exclusive_npc_ids=_positive_unique_ints(excl_npcs) if excl_npcs else (),
                        )
                    )
                typed_talks: list[dm.RawQuestTalkLink] = []
                for raw_talk in raw_talks if isinstance(raw_talks, list) else ():
                    t_id, t_init, t_next, raw_bcs, t_comb, t_npcs, t_perf = get_qtalk(raw_talk)
                    if type(t_id) is not int:
                        continue
                    begin_conds = (
                        tuple(
                            dm.RawBeginCond(type=cond_type, param=_as_strs(bc_param))
                            for cond in raw_bcs
                            for cond_type, bc_param in (get_bc(cond),)
                            if isinstance(cond_type, str) and cond_type
                        )
                        if isinstance(raw_bcs, list) and raw_bcs
                        else ()
                    )
                    typed_talks.append(
                        dm.RawQuestTalkLink(
                            talk_id=t_id,
                            init_dialog=t_init if type(t_init) is int and t_init else None,
                            next_talks=cast("tuple[int, ...]", t_next)
                            if type(t_next) is tuple
                            else (),
                            begin_conds=begin_conds,
                            begin_cond_comb=t_comb if isinstance(t_comb, str) and t_comb else None,
                            npc_ids=_positive_unique_ints(t_npcs) if t_npcs else (),
                            perform_cfg=t_perf if isinstance(t_perf, str) and t_perf else None,
                        )
                    )
                return (
                    dm.RawQuestBinOutput(
                        id=quest_id,
                        subquests=tuple(subquests),
                        talks=tuple(typed_talks),
                        dialog_list=dialog_nodes,
                        freestyle_npc_ids=_extract_freestyle_npc_ids(raw_freestyle)
                        if raw_freestyle
                        else (),
                    ),
                    not had_duplicate,
                )
            except msgspec.ValidationError:
                pass
            except msgspec.DecodeError:
                decode_json_bytes(raw, context=path, version_label=version_label)
                return None, False
        if (parsed := decode_json_bytes(raw, context=path, version_label=version_label)) is None:
            return None, False
        if (
            not isinstance(parsed, dict)
            or not is_active_binoutput_doc(
                parsed,
                sm.BINOUTPUT_QUEST_GROUP,
                fields,
                required_element_keys=required_element_keys,
            )
            or (quest_id := _as_int(parsed.get(id_key))) is None
        ):
            return None, True
        raw_subquests = parsed.get(subquests_key)
        raw_talks = parsed.get(talks_key)
        raw_dialogs = parsed.get(dialog_list_key)
        dialog_nodes = (
            _extract_dialog_nodes(raw_dialogs, fields)
            if isinstance(raw_dialogs, list) and raw_dialogs
            else ()
        )
        subquests: list[dm.RawSubquest] = []
        seen_subs: set[int] = set()
        had_duplicate = False
        for raw_sub in raw_subquests if isinstance(raw_subquests, list) else ():
            if (
                not isinstance(raw_sub, dict)
                or (sub_id := _as_int(raw_sub.get(sub_id_key))) is None
            ):
                continue
            if sub_id in seen_subs:
                had_duplicate = True
                logger.warning(
                    "[%s] Duplicate subId %d in quest %d (%s); keeping first",
                    version_label,
                    sub_id,
                    quest_id,
                    path,
                )
                continue
            seen_subs.add(sub_id)
            finish_conds = (
                tuple(
                    dm.RawFinishCond(type=cond_type, param=_as_ints(cond.get(fc_param_key)))
                    for cond in raw_fcs
                    if isinstance(cond, dict) and (cond_type := _as_str(cond.get(fc_type_key)))
                )
                if isinstance(raw_fcs := raw_sub.get(fc_key), list)
                else ()
            )
            subquests.append(
                dm.RawSubquest(
                    sub_id=sub_id,
                    order=_as_int(raw_sub.get(sub_order_key)) or 0,
                    desc_hash=_nonzero_int(raw_sub.get(sub_desc_key)),
                    step_desc_hash=_nonzero_int(raw_sub.get(sub_step_key)),
                    show_type=_as_str(raw_sub.get(sub_show_key)) if sub_show_key else None,
                    finish_conds=finish_conds,
                    exclusive_npc_ids=(
                        _positive_unique_ints(raw_sub.get(sub_excl_npc_key))
                        if sub_excl_npc_key
                        else ()
                    ),
                )
            )
        quest_talks = tuple(
            dm.RawQuestTalkLink(
                talk_id=talk_id,
                init_dialog=_nonzero_int(raw_talk.get(talk_init_key)),
                next_talks=_as_ints(raw_talk.get(talk_next_key)),
                begin_conds=(
                    tuple(
                        dm.RawBeginCond(type=cond_type, param=_as_strs(cond.get(bc_param_key)))
                        for cond in raw_bcs
                        if isinstance(cond, dict) and (cond_type := _as_str(cond.get(bc_type_key)))
                    )
                    if isinstance(raw_bcs := raw_talk.get(bc_key), list)
                    else ()
                ),
                begin_cond_comb=_as_str(raw_talk.get(bc_comb_key)),
                npc_ids=(_positive_unique_ints(raw_talk.get(talk_npc_key)) if talk_npc_key else ()),
                perform_cfg=_as_str(raw_talk.get(talk_perf_key)) if talk_perf_key else None,
            )
            for raw_talk in (raw_talks if isinstance(raw_talks, list) else ())
            if isinstance(raw_talk, dict)
            and (talk_id := _as_int(raw_talk.get(talk_id_key))) is not None
        )
        freestyle_npc_ids = (
            _extract_freestyle_npc_ids(parsed.get(freestyle_key)) if freestyle_key else ()
        )
        return (
            dm.RawQuestBinOutput(
                id=quest_id,
                subquests=tuple(subquests),
                talks=quest_talks,
                dialog_list=dialog_nodes,
                freestyle_npc_ids=freestyle_npc_ids,
            ),
            not had_duplicate,
        )

    quest_binoutputs: dict[int, dm.RawQuestBinOutput] = {}
    quest_files = list_binoutput_group_files(dialogue_reader, sm.BINOUTPUT_QUEST_GROUP)
    for path, quest_binoutput in blob_cache.iter_blobs(
        dialogue_reader, quest_files, ("quests", _source_mapping_key(source_entry)), parse_blob
    ):
        if quest_binoutput is None:
            continue
        if quest_binoutput.id in quest_binoutputs:
            logger.warning(
                "[%s] Duplicate quest id %d in %s; keeping earlier definition",
                version_label,
                quest_binoutput.id,
                path,
            )
        else:
            quest_binoutputs[quest_binoutput.id] = quest_binoutput
    return quest_binoutputs


def _extract_group_links(
    dialogue_reader: SnapshotReader,
    field_mapping: sm.FieldMapping,
    source_group: str,
    doc_target_field: str | None,
    item_target_field: str | None,
    blob_cache: DialogueBlobCache,
    version_label: str,
    *,
    require_target: bool = True,
) -> tuple[dm.RawTalkLink, ...]:
    if (source_entry := field_mapping.sources.get(source_group)) is None:
        return ()
    fields = source_entry.fields
    required_element_keys = source_entry.required_element_keys
    doc_target_key = fields[doc_target_field] if doc_target_field else None
    item_target_key = fields[item_target_field] if item_target_field else None
    talks_key, talk_id_key, init_key = (
        fields["talks"],
        fields["talks.id"],
        fields["talks.initDialog"],
    )
    group_id_key = fields.get("groupId")
    config_id_key = fields.get("configId")
    npc_key = fields.get("talks.npcId")
    next_key = fields.get("talks.nextTalks")
    bc_key = fields.get("talks.beginCond")
    bc_comb_key = fields.get("talks.beginCondComb")
    bc_type_key = fields.get("talks.beginCond.type")
    bc_param_key = fields.get("talks.beginCond.param")
    perf_key = fields.get("talks.performCfg")
    sm_key = _source_mapping_key(source_entry)
    decoder = _group_links_doc_decoder(sm_key, doc_target_field, item_target_field)
    get_doc = _GET_GROUP_DOC
    get_talk = _GET_GROUP_TALK
    get_bc = _GET_BEGIN_COND

    def parse_blob(path: str, raw: bytes) -> tuple[tuple[dm.RawTalkLink, ...], bool]:
        if decoder is not None:
            try:
                raw_doc_target, raw_group_id, raw_config_id, raw_talks = get_doc(
                    decoder.decode(raw.removeprefix(UTF8_BOM_BYTES))
                )
                doc_target_id = (
                    raw_doc_target
                    if (doc_target_key and type(raw_doc_target) is int and raw_doc_target != 0)
                    else None
                )
                if (
                    (doc_target_key and doc_target_id is None)
                    or not isinstance(raw_talks, list)
                    or not raw_talks
                ):
                    return (), True
                doc_group_id = (
                    raw_group_id if type(raw_group_id) is int and raw_group_id != 0 else None
                )
                doc_config_id = (
                    raw_config_id if type(raw_config_id) is int and raw_config_id != 0 else None
                )
                out: list[dm.RawTalkLink] = []
                for raw_talk in raw_talks:
                    (
                        talk_id,
                        raw_init,
                        raw_item_target,
                        raw_npcs,
                        raw_next,
                        raw_bcs,
                        raw_comb,
                        raw_perf,
                    ) = get_talk(raw_talk)
                    if type(talk_id) is not int:
                        continue
                    target_id = (
                        doc_target_id
                        if doc_target_key
                        else (
                            raw_item_target
                            if (
                                item_target_key
                                and type(raw_item_target) is int
                                and raw_item_target != 0
                            )
                            else None
                        )
                    )
                    if require_target and target_id is None:
                        continue
                    begin_conds = (
                        tuple(
                            dm.RawBeginCond(type=cond_type, param=_as_strs(bc_param))
                            for cond in raw_bcs
                            for cond_type, bc_param in (get_bc(cond),)
                            if isinstance(cond_type, str) and cond_type
                        )
                        if isinstance(raw_bcs, list) and raw_bcs
                        else ()
                    )
                    out.append(
                        dm.RawTalkLink(
                            talk_id=talk_id,
                            init_dialog=raw_init
                            if type(raw_init) is int and raw_init != 0
                            else None,
                            target_id=target_id,
                            npc_ids=_positive_unique_ints(raw_npcs) if raw_npcs else (),
                            next_talks=cast("tuple[int, ...]", raw_next)
                            if type(raw_next) is tuple
                            else (),
                            begin_conds=begin_conds,
                            begin_cond_comb=raw_comb
                            if isinstance(raw_comb, str) and raw_comb
                            else None,
                            perform_cfg=raw_perf
                            if isinstance(raw_perf, str) and raw_perf
                            else None,
                            group_id=doc_group_id,
                            config_id=doc_config_id,
                        )
                    )
                return tuple(out), True
            except msgspec.ValidationError:
                pass
            except msgspec.DecodeError:
                decode_json_bytes(raw, context=path, version_label=version_label)
                return (), False
        if (parsed := decode_json_bytes(raw, context=path, version_label=version_label)) is None:
            return (), False
        if not isinstance(parsed, dict) or not is_active_binoutput_doc(
            parsed, source_group, fields, required_element_keys=required_element_keys
        ):
            return (), True
        doc_target_id = _nonzero_int(parsed.get(doc_target_key)) if doc_target_key else None
        if (doc_target_key and doc_target_id is None) or not isinstance(
            raw_talks := parsed.get(talks_key), list
        ):
            return (), True
        doc_group_id = _nonzero_int(parsed.get(group_id_key)) if group_id_key else None
        doc_config_id = _nonzero_int(parsed.get(config_id_key)) if config_id_key else None
        out: list[dm.RawTalkLink] = []
        for raw_talk in raw_talks:
            if not isinstance(raw_talk, dict):
                continue
            if (talk_id := _as_int(raw_talk.get(talk_id_key))) is None:
                continue
            target_id = (
                doc_target_id
                if doc_target_key
                else (_nonzero_int(raw_talk.get(item_target_key)) if item_target_key else None)
            )
            if require_target and target_id is None:
                continue
            out.append(
                dm.RawTalkLink(
                    talk_id=talk_id,
                    init_dialog=_nonzero_int(raw_talk.get(init_key)),
                    target_id=target_id,
                    npc_ids=_positive_unique_ints(raw_talk.get(npc_key)) if npc_key else (),
                    next_talks=_as_ints(raw_talk.get(next_key)) if next_key else (),
                    begin_conds=(
                        _extract_begin_conds(raw_talk.get(bc_key), bc_type_key, bc_param_key)
                        if bc_key
                        else ()
                    ),
                    begin_cond_comb=_as_str(raw_talk.get(bc_comb_key)) if bc_comb_key else None,
                    perform_cfg=_as_str(raw_talk.get(perf_key)) if perf_key else None,
                    group_id=doc_group_id,
                    config_id=doc_config_id,
                )
            )
        return tuple(out), True

    files = list_binoutput_group_files(dialogue_reader, source_group)
    blobs = blob_cache.iter_blobs(
        dialogue_reader,
        files,
        ("group", source_group, _source_mapping_key(source_entry), require_target),
        parse_blob,
    )
    return tuple(talk_link for _, doc_links in blobs for talk_link in doc_links)


def _extract_blossom_group_links(
    dialogue_reader: SnapshotReader,
    field_mapping: sm.FieldMapping,
    blob_cache: DialogueBlobCache,
    version_label: str,
) -> tuple[dm.RawTalkLink, ...]:
    source_group = sm.BINOUTPUT_BLOSSOM_GROUP
    if (source_entry := field_mapping.sources.get(source_group)) is None:
        return ()
    fields = source_entry.fields
    id_key, init_key, npc_key, load_key = _field_keys(fields, "id initDialog npcId loadType")
    bc_key = fields.get("beginCond")
    bc_comb_key = fields.get("beginCondComb")
    bc_type_key = fields.get("beginCond.type")
    bc_param_key = fields.get("beginCond.param")

    def parse_blob(path: str, raw: bytes) -> tuple[dm.RawTalkLink | None, bool]:
        if (parsed := decode_json_bytes(raw, context=path, version_label=version_label)) is None:
            return None, False
        if not isinstance(parsed, dict) or not is_active_binoutput_doc(
            parsed, source_group, fields
        ):
            return None, True
        if (talk_id := _as_int(parsed.get(id_key))) is None:
            return None, True
        npc_ids = _positive_unique_ints(parsed.get(npc_key))
        if not npc_ids:
            return None, True
        return (
            dm.RawTalkLink(
                talk_id=talk_id,
                init_dialog=_nonzero_int(parsed.get(init_key)),
                load_type=_as_str(parsed.get(load_key)),
                npc_ids=npc_ids,
                begin_conds=(
                    _extract_begin_conds(parsed.get(bc_key), bc_type_key, bc_param_key)
                    if bc_key
                    else ()
                ),
                begin_cond_comb=_as_str(parsed.get(bc_comb_key)) if bc_comb_key else None,
            ),
            True,
        )

    files = list_binoutput_group_files(dialogue_reader, source_group)
    blobs = blob_cache.iter_blobs(
        dialogue_reader,
        files,
        ("blossom", _source_mapping_key(source_entry)),
        parse_blob,
    )
    return tuple(link for _, link in blobs if link is not None)


def _extract_codex_quests(
    dialogue_reader: SnapshotReader,
    field_mapping: sm.FieldMapping,
    *,
    version_label: str,
    blob_cache: DialogueBlobCache,
) -> dict[int, dm.RawCodexQuest]:
    if (source_entry := field_mapping.sources.get(sm.BINOUTPUT_CODEX_QUEST_GROUP)) is None:
        return {}
    fields = source_entry.fields
    required_element_keys = source_entry.required_element_keys
    main_quest_key, subquests_key, title_dict_key, title_text_key, items_key = _field_keys(
        fields,
        "mainQuestId subQuests subQuests.subQuestTitle subQuests.subQuestTitle.textId "
        "subQuests.items",
    )
    item_id_key, next_item_key, dialogs_key = _field_keys(
        fields,
        "subQuests.items.itemId subQuests.items.nextItemId subQuests.items.dialogs",
    )
    next_list_key = fields.get("subQuests.items.nextItemIdList")
    cutscene_key = fields.get("subQuests.items.cutsceneIndex")
    item_type_key = fields.get("subQuests.items.itemType")
    speaker_text_key = fields.get("subQuests.items.speakerText")
    speaker_text_type_key = fields.get("subQuests.items.speakerText.textType")
    sound_id_key = fields["subQuests.items.dialogs.soundId"]
    sound_type_key = fields.get("subQuests.items.dialogs.soundType")
    dialog_next_key = fields.get("subQuests.items.dialogs.nextItemId")
    sm_key = _source_mapping_key(source_entry)
    decoder = _codex_quest_doc_decoder(sm_key)
    get_doc = _GET_CODEX_DOC
    get_sub = _GET_CODEX_SUB
    get_item = _GET_CODEX_ITEM
    get_dlg = _GET_CODEX_DLG
    get_title_id = operator.attrgetter("text_id")
    get_spk_type = operator.attrgetter("text_type")

    def parse_blob(path: str, raw: bytes) -> tuple[dm.RawCodexQuest | None, bool]:
        if decoder is not None:
            try:
                quest_id, raw_subquests = get_doc(decoder.decode(raw.removeprefix(UTF8_BOM_BYTES)))
                if type(quest_id) is not int or not isinstance(raw_subquests, list):
                    return None, True
                subquests: list[dm.RawCodexSubquest] = []
                has_player = False
                has_mate = False
                for raw_sub in raw_subquests:
                    title_dict, raw_items = get_sub(raw_sub)
                    title_raw = get_title_id(title_dict) if title_dict is not None else None
                    title_hash = title_raw if type(title_raw) is int and title_raw != 0 else None
                    items: list[dm.RawCodexItem] = []
                    for raw_item in raw_items if isinstance(raw_items, list) else ():
                        (
                            item_id,
                            single_next,
                            next_list,
                            cs_idx,
                            item_type,
                            speaker_text,
                            raw_dlgs,
                        ) = get_item(raw_item)
                        if type(item_id) is not int:
                            continue
                        if item_type == _CODEX_GENDER_ITEM_TYPE:
                            has_mate = True
                        if (
                            speaker_text is not None
                            and get_spk_type(speaker_text) == _CODEX_PLAYER_TEXT_TYPE
                        ):
                            has_player = True
                        next_ids: list[int] = []
                        if type(single_next) is int and single_next != 0:
                            next_ids.append(single_next)
                        if type(next_list) is tuple:
                            for nxt in next_list:
                                if nxt != 0 and nxt not in next_ids:
                                    next_ids.append(nxt)
                        dialogs: list[dm.RawCodexDialog] = []
                        for raw_dlg in raw_dlgs if isinstance(raw_dlgs, list) else ():
                            sound_id, sound_type, dlg_next = get_dlg(raw_dlg)
                            if type(sound_id) is not int or sound_id == 0:
                                continue
                            if type(dlg_next) is int and dlg_next != 0 and dlg_next not in next_ids:
                                next_ids.append(dlg_next)
                            dialogs.append(
                                dm.RawCodexDialog(
                                    sound_id=sound_id, is_reminder=sound_type == "Reminder"
                                )
                            )
                        items.append(
                            dm.RawCodexItem(
                                item_id=item_id,
                                next_item_ids=tuple(next_ids),
                                cutscene_index=cs_idx
                                if type(cs_idx) is int and cs_idx != 0
                                else None,
                                dialogs=tuple(dialogs),
                            )
                        )
                    subquests.append(dm.RawCodexSubquest(title_hash=title_hash, items=tuple(items)))
                return (
                    dm.RawCodexQuest(
                        quest_id=quest_id,
                        subquests=tuple(subquests),
                        has_player=has_player,
                        has_mate=has_mate,
                    ),
                    True,
                )
            except msgspec.ValidationError:
                pass
            except msgspec.DecodeError:
                decode_json_bytes(raw, context=path, version_label=version_label)
                return None, False
        if (parsed := decode_json_bytes(raw, context=path, version_label=version_label)) is None:
            return None, False
        if (
            not isinstance(parsed, dict)
            or not is_active_binoutput_doc(
                parsed,
                sm.BINOUTPUT_CODEX_QUEST_GROUP,
                fields,
                required_element_keys=required_element_keys,
            )
            or (quest_id := _as_int(parsed.get(main_quest_key))) is None
        ):
            return None, True
        raw_subquests = parsed.get(subquests_key)
        subquests: list[dm.RawCodexSubquest] = []
        has_player = False
        has_mate = False
        for raw_sub in raw_subquests if isinstance(raw_subquests, list) else ():
            if not isinstance(raw_sub, dict):
                continue
            title_dict = raw_sub.get(title_dict_key)
            title_hash = (
                _nonzero_int(title_dict.get(title_text_key))
                if isinstance(title_dict, dict)
                else None
            )
            items: list[dm.RawCodexItem] = []
            for raw_item in (
                raw_items if isinstance(raw_items := raw_sub.get(items_key), list) else ()
            ):
                if (
                    not isinstance(raw_item, dict)
                    or (item_id := _as_int(raw_item.get(item_id_key))) is None
                ):
                    continue
                if (
                    item_type_key
                    and _as_str(raw_item.get(item_type_key)) == _CODEX_GENDER_ITEM_TYPE
                ):
                    has_mate = True
                if (
                    speaker_text_key
                    and speaker_text_type_key
                    and isinstance(speaker_text := raw_item.get(speaker_text_key), dict)
                ):
                    raw_text_type = speaker_text.get(speaker_text_type_key)
                    if isinstance(raw_text_type, str) and raw_text_type == _CODEX_PLAYER_TEXT_TYPE:
                        has_player = True
                next_ids: list[int] = []
                if (single_next := _nonzero_int(raw_item.get(next_item_key))) is not None:
                    next_ids.append(single_next)
                if next_list_key:
                    for nxt in _as_ints(raw_item.get(next_list_key)):
                        if nxt != 0 and nxt not in next_ids:
                            next_ids.append(nxt)
                dialogs: list[dm.RawCodexDialog] = []
                for raw_dlg in (
                    raw_dlgs if isinstance(raw_dlgs := raw_item.get(dialogs_key), list) else ()
                ):
                    if (
                        not isinstance(raw_dlg, dict)
                        or (sound_id := _nonzero_int(raw_dlg.get(sound_id_key))) is None
                    ):
                        continue
                    dlg_next = (
                        _nonzero_int(raw_dlg.get(dialog_next_key)) if dialog_next_key else None
                    )
                    if dlg_next is not None and dlg_next not in next_ids:
                        next_ids.append(dlg_next)
                    is_rem = bool(
                        sound_type_key and _as_str(raw_dlg.get(sound_type_key)) == "Reminder"
                    )
                    dialogs.append(dm.RawCodexDialog(sound_id=sound_id, is_reminder=is_rem))
                items.append(
                    dm.RawCodexItem(
                        item_id=item_id,
                        next_item_ids=tuple(next_ids),
                        cutscene_index=(
                            _nonzero_int(raw_item.get(cutscene_key)) if cutscene_key else None
                        ),
                        dialogs=tuple(dialogs),
                    )
                )
            subquests.append(dm.RawCodexSubquest(title_hash=title_hash, items=tuple(items)))
        return (
            dm.RawCodexQuest(
                quest_id=quest_id,
                subquests=tuple(subquests),
                has_player=has_player,
                has_mate=has_mate,
            ),
            True,
        )

    codex_quests: dict[int, dm.RawCodexQuest] = {}
    files = list_binoutput_group_files(dialogue_reader, sm.BINOUTPUT_CODEX_QUEST_GROUP)
    for _, codex_quest in blob_cache.iter_blobs(
        dialogue_reader, files, ("codex_quests", _source_mapping_key(source_entry)), parse_blob
    ):
        if codex_quest is not None and codex_quest.quest_id not in codex_quests:
            codex_quests[codex_quest.quest_id] = codex_quest
    return codex_quests


def _extract_cutscenes(
    dialogue_reader: SnapshotReader,
    field_mapping: sm.FieldMapping,
    *,
    version_label: str,
    blob_cache: DialogueBlobCache,
) -> dict[int, dm.RawCutsceneConfig]:
    if (source_entry := field_mapping.sources.get(sm.BINOUTPUT_CUTSCENE_GROUP)) is None:
        return {}
    fields = source_entry.fields
    normal_key, vc_key, sub_id_key, video_name_key = _field_keys(
        fields,
        "normal normal.videoConfig normal.videoConfig.subtitleId normal.videoConfig.videoName",
    )
    sub_other_key = fields.get("normal.videoConfig.subtitleIdOther")
    video_other_key = fields.get("normal.videoConfig.videoNameOther")
    sm_key = _source_mapping_key(source_entry)
    decoder = _cutscene_doc_decoder(sm_key)
    get_normal = operator.attrgetter("normal")
    get_vc_attr = operator.attrgetter("video_config")
    get_vc = _GET_CUTSCENE_VC

    def parse_blob(path: str, raw: bytes) -> tuple[dm.RawCutsceneConfig | None, bool]:
        stem = path.rsplit("/", 1)[-1].removesuffix(".json")
        if not is_ascii_int(stem):
            return None, True
        if decoder is not None:
            try:
                normal_obj = get_normal(decoder.decode(raw.removeprefix(UTF8_BOM_BYTES)))
                if normal_obj is None or (vc_obj := get_vc_attr(normal_obj)) is None:
                    return None, True
                raw_sub_id, raw_sub_other, raw_vname, raw_vother = get_vc(vc_obj)
                sub_ids: list[int] = []
                for sid in (raw_sub_id, raw_sub_other):
                    if type(sid) is int and sid != 0 and sid not in sub_ids:
                        sub_ids.append(sid)
                stems: list[str] = []
                for raw_name in (raw_vname, raw_vother):
                    if isinstance(raw_name, str) and raw_name:
                        vstem = raw_name.rsplit("/", 1)[-1]
                        if vstem.lower().endswith(".usm"):
                            vstem = vstem[:-4]
                        if vstem and vstem not in stems:
                            stems.append(vstem)
                if not sub_ids and not stems:
                    return None, True
                return (
                    dm.RawCutsceneConfig(
                        cutscene_id=int(stem),
                        subtitle_ids=tuple(sub_ids),
                        video_stems=tuple(stems),
                    ),
                    True,
                )
            except msgspec.ValidationError:
                pass
            except msgspec.DecodeError:
                decode_json_bytes(raw, context=path, version_label=version_label)
                return None, False
        if (parsed := decode_json_bytes(raw, context=path, version_label=version_label)) is None:
            return None, False
        if not isinstance(parsed, dict) or not is_active_binoutput_doc(
            parsed, sm.BINOUTPUT_CUTSCENE_GROUP, fields
        ):
            return None, True
        normal_val = parsed.get(normal_key)
        if not isinstance(normal_val, dict) or not isinstance(
            vc_val := normal_val.get(vc_key), dict
        ):
            return None, True
        sub_ids: list[int] = []
        for key in (sub_id_key, sub_other_key):
            if key and (sid := _nonzero_int(vc_val.get(key))) is not None and sid not in sub_ids:
                sub_ids.append(sid)
        stems: list[str] = []
        for key in (video_name_key, video_other_key):
            if key and (raw_name := _as_str(vc_val.get(key))):
                vstem = raw_name.rsplit("/", 1)[-1]
                if vstem.lower().endswith(".usm"):
                    vstem = vstem[:-4]
                if vstem and vstem not in stems:
                    stems.append(vstem)
        if not sub_ids and not stems:
            return None, True
        return (
            dm.RawCutsceneConfig(
                cutscene_id=int(stem), subtitle_ids=tuple(sub_ids), video_stems=tuple(stems)
            ),
            True,
        )

    cutscenes: dict[int, dm.RawCutsceneConfig] = {}
    files = list_binoutput_group_files(dialogue_reader, sm.BINOUTPUT_CUTSCENE_GROUP)
    for _, cfg in blob_cache.iter_blobs(
        dialogue_reader, files, ("cutscenes", _source_mapping_key(source_entry)), parse_blob
    ):
        if cfg is not None and cfg.cutscene_id not in cutscenes:
            cutscenes[cfg.cutscene_id] = cfg
    return cutscenes


def _extract_story_state2_subquests(cond: object) -> list[int]:
    if not isinstance(cond, dict):
        return []
    out: list[int] = []
    if (
        type(qid := cond.get("questId")) is int
        and cond.get("state") == 2
        and not any(vv == "ACT_NOT_EQUAL" for vv in cond.values())
    ):
        out.append(qid)
    if isinstance(cond_list := cond.get("condList"), list):
        for sub_cond in cond_list:
            if isinstance(sub_cond, dict):
                out.extend(_extract_story_state2_subquests(sub_cond))
    return out


type _ParsedStoryBlob = tuple[int, tuple[tuple[int, int, int], ...], tuple[tuple[int, int], ...]]


def _extract_story_quest_data(
    dialogue_reader: SnapshotReader,
    field_mapping: sm.FieldMapping,
    *,
    version_label: str,
    blob_cache: DialogueBlobCache,
) -> dict[int, dm.RawStoryQuestData]:
    if (source_entry := field_mapping.sources.get(sm.BINOUTPUT_STORY_GROUP)) is None:
        return {}
    fields = source_entry.fields
    mq_cont_key, mq_id_key, gc_key, graphs_key, items_key = _field_keys(
        fields,
        "mainQuestContainer mainQuestContainer.mainQuestId "
        "graphContainer graphContainer.graphs graphContainer.graphs.items",
    )
    payload_key = fields.get("graphContainer.graphs.items.payload")
    narr_tid_key = fields.get("graphContainer.graphs.items.payload.narratorTalkId")
    narr_type_key = fields.get("graphContainer.graphs.items.payload.narratorType")
    if payload_key is None or narr_tid_key is None:
        return {}

    def extract_node_fg(item: Mapping[str, object], main_qid: int) -> int | None:
        if not isinstance(payload := item.get(payload_key), dict):
            return None
        if narr_type_key is not None and payload.get(narr_type_key) == _STORY_NARRATOR_NPC:
            return None
        val = payload.get(narr_tid_key)
        if (
            type(val) is int
            and val >= 1000
            and (val // 100 == main_qid or val // 1000 == main_qid or val // 10000 == main_qid)
        ):
            return val
        return None

    def collect_nested_fgs(item: Mapping[str, object], main_qid: int) -> list[int]:
        if not isinstance(nested := item.get(items_key), list):
            return []
        found: list[int] = []
        for sub_item in nested:
            if not isinstance(sub_item, dict):
                continue
            if (fg_id := extract_node_fg(sub_item, main_qid)) is not None:
                found.append(fg_id)
            if items_key in sub_item:
                found.extend(collect_nested_fgs(sub_item, main_qid))
        return found

    def process_items(
        items: Sequence[object],
        main_qid: int,
        sub_hits: list[tuple[int, int, int]],
        pair_hits: list[tuple[int, int]],
    ) -> None:
        nodes: dict[int, dict[str, object]] = {}
        edges: list[dict[str, object]] = []
        out_edges: dict[int, list[dict[str, object]]] = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            if type(src := item.get("source")) is int and type(item.get("target")) is int:
                edges.append(item)
                out_edges.setdefault(src, []).append(item)
            elif type(nid := item.get("id")) is int:
                nodes[nid] = item

        node_fg: dict[int, int] = {}
        node_nested_fgs: dict[int, list[int]] = {}
        for nid, node in nodes.items():
            if (fg_id := extract_node_fg(node, main_qid)) is not None:
                node_fg[nid] = fg_id
            if isinstance(nested := node.get(items_key), list):
                process_items(nested, main_qid, sub_hits, pair_hits)
                if nested_fgs := collect_nested_fgs(node, main_qid):
                    node_nested_fgs[nid] = nested_fgs

        edge_mapped_fgs: set[int] = set()
        if node_fg or node_nested_fgs:
            for edge in edges:
                cond = edge.get("condition")
                if not isinstance(cond, dict):
                    continue
                s2_subs = _extract_story_state2_subquests(cond)
                if not s2_subs:
                    continue
                target_id = edge.get("target")
                if type(target_id) is not int:
                    continue
                for sub_id in s2_subs:
                    seen: set[int] = set()
                    queue: list[int] = [target_id]
                    head = 0
                    order_idx = 0
                    while head < len(queue):
                        cur = queue[head]
                        head += 1
                        if cur in seen:
                            continue
                        seen.add(cur)
                        if (fg_tid := node_fg.get(cur)) is not None:
                            sub_hits.append((fg_tid, sub_id, order_idx))
                            edge_mapped_fgs.add(fg_tid)
                            order_idx += 1
                        if nested_list := node_nested_fgs.get(cur):
                            for fg_tid in nested_list:
                                sub_hits.append((fg_tid, sub_id, order_idx))
                                edge_mapped_fgs.add(fg_tid)
                                order_idx += 1
                        for nxt_edge in out_edges.get(cur, ()):
                            nxt_cond = nxt_edge.get("condition")
                            if isinstance(nxt_cond, dict):
                                other_subs = _extract_story_state2_subquests(nxt_cond)
                                if other_subs and sub_id not in other_subs:
                                    continue
                            if type(nxt_target := nxt_edge.get("target")) is int:
                                queue.append(nxt_target)

        if node_nested_fgs:
            for node in nodes.values():
                if not any(
                    isinstance(val, str) and val in _STORY_BOUNDARY_EFFECTOR_TYPES
                    for val in node.values()
                ):
                    continue
                ref_nids: list[int] = []
                ref_subs: list[int] = []
                for key, val in node.items():
                    if key != "id" and type(val) is int and val in node_nested_fgs:
                        ref_nids.append(val)
                    elif isinstance(val, dict):
                        for sub_val in val.values():
                            if type(sub_val) is int and (
                                sub_val // 100 == main_qid or sub_val // 1000 == main_qid
                            ):
                                ref_subs.append(sub_val)
                if not ref_nids or not ref_subs:
                    continue
                for ref_nid in ref_nids:
                    for oidx, fg_tid in enumerate(node_nested_fgs[ref_nid]):
                        if fg_tid not in edge_mapped_fgs:
                            for sub_id in ref_subs:
                                sub_hits.append((fg_tid, sub_id, oidx))

        for src_nid, fg_a in node_fg.items():
            seen_p: set[int] = {src_nid}
            queue_p: list[int] = [
                nxt_target
                for nxt_edge in out_edges.get(src_nid, ())
                if not isinstance(nxt_edge.get("condition"), dict)
                and type(nxt_target := nxt_edge.get("target")) is int
            ]
            head_p = 0
            while head_p < len(queue_p):
                cur = queue_p[head_p]
                head_p += 1
                if cur in seen_p:
                    continue
                seen_p.add(cur)
                if (fg_b := node_fg.get(cur)) is not None and fg_b != fg_a:
                    pair_hits.append((fg_a, fg_b))
                    continue
                for nxt_edge in out_edges.get(cur, ()):
                    if (
                        not isinstance(nxt_edge.get("condition"), dict)
                        and type(nxt_target := nxt_edge.get("target")) is int
                    ):
                        queue_p.append(nxt_target)

    def parse_blob(path: str, raw: bytes) -> tuple[_ParsedStoryBlob | None, bool]:
        if (parsed := decode_json_bytes(raw, context=path, version_label=version_label)) is None:
            return None, False
        if not isinstance(parsed, dict) or not is_active_binoutput_doc(
            parsed, sm.BINOUTPUT_STORY_GROUP, fields
        ):
            return None, True
        mq_cont = parsed.get(mq_cont_key)
        gc_val = parsed.get(gc_key)
        if not isinstance(mq_cont, dict) or not isinstance(gc_val, dict):
            return None, True
        main_qid = _as_int(mq_cont.get(mq_id_key))
        if main_qid is None or main_qid <= 0:
            return None, True
        graphs = gc_val.get(graphs_key)
        if not isinstance(graphs, list):
            return None, True
        sub_hits: list[tuple[int, int, int]] = []
        pair_hits: list[tuple[int, int]] = []
        for graph in graphs:
            if isinstance(graph, dict) and isinstance(items := graph.get(items_key), list):
                process_items(items, main_qid, sub_hits, pair_hits)
        if not sub_hits and not pair_hits:
            return None, True
        return (main_qid, tuple(sub_hits), tuple(pair_hits)), True

    sub_by_q: dict[int, dict[int, list[tuple[int, int]]]] = {}
    pairs_by_q: dict[int, list[tuple[int, int]]] = {}
    files = list_binoutput_group_files(dialogue_reader, sm.BINOUTPUT_STORY_GROUP)
    for _, parsed_story in blob_cache.iter_blobs(
        dialogue_reader, files, ("story", _source_mapping_key(source_entry)), parse_blob
    ):
        if parsed_story is None:
            continue
        main_qid, sub_hits, pair_hits = parsed_story
        for fg_tid, sub_id, oidx in sub_hits:
            sub_by_q.setdefault(main_qid, {}).setdefault(fg_tid, []).append((sub_id, oidx))
        for fg_a, fg_b in pair_hits:
            pairs_by_q.setdefault(main_qid, []).append((fg_a, fg_b))

    story_data: dict[int, dm.RawStoryQuestData] = {}
    for main_qid in sorted(sub_by_q.keys() | pairs_by_q.keys()):
        fg_orders = {
            fg_tid: tuple(dict.fromkeys(hits))
            for fg_tid, hits in sorted(sub_by_q.get(main_qid, {}).items())
        }
        fg_pairs = tuple(dict.fromkeys(pairs_by_q.get(main_qid, ())))
        if fg_orders or fg_pairs:
            story_data[main_qid] = dm.RawStoryQuestData(
                fg_sub_orders=fg_orders,
                fg_pair_edges=fg_pairs,
            )
    return story_data


class RawExcelTables(msgspec.Struct, kw_only=True, frozen=True, omit_defaults=True):
    npcs: dict[int, dm.RawNpc]
    avatars: dict[int, dm.RawAvatar] = msgspec.field(default_factory=dict)
    homeworld_npcs: dict[int, dm.RawHomeWorldNpc] = msgspec.field(default_factory=dict)
    homeworld_events: tuple[dm.RawHomeWorldEvent, ...] = ()
    furniture_suites: dict[int, dm.RawFurnitureSuite] = msgspec.field(default_factory=dict)
    homeworld_furniture: dict[int, dm.RawHomeWorldFurniture] = msgspec.field(default_factory=dict)
    quest_primary_scenery: dict[int, dm.RawQuestPrimaryScenery] = msgspec.field(
        default_factory=dict
    )
    gadgets: dict[int, dm.RawGadget]
    quests: dict[int, dm.RawQuest]
    chapters: dict[int, dm.RawChapter]
    activities: dict[int, dm.RawActivity]
    activity_quests: tuple[dm.RawActivityQuest, ...]
    anecdotes: dict[int, dm.RawAnecdote]
    reminders: tuple[dm.RawReminder, ...]
    quest_codex: tuple[dm.RawQuestCodexEntry, ...] = ()
    quest_pre_quests: dict[int, tuple[int, ...]] = msgspec.field(default_factory=dict)
    localization_subtitles: dict[int, str] = msgspec.field(default_factory=dict)
    talk_excel_links: tuple[dm.RawTalkLink, ...]


class RawNonOrdinaryBinOutput(msgspec.Struct, kw_only=True, frozen=True, omit_defaults=True):
    coop_talks: tuple[dm.RawTalk, ...]
    quest_binoutputs: dict[int, dm.RawQuestBinOutput]
    codex_quests: dict[int, dm.RawCodexQuest] = msgspec.field(default_factory=dict)
    story_quest_data: dict[int, dm.RawStoryQuestData] = msgspec.field(default_factory=dict)
    cutscenes: dict[int, dm.RawCutsceneConfig] = msgspec.field(default_factory=dict)
    global_dialog_nodes: tuple[dm.RawDialogNode, ...]
    activity_group_links: tuple[dm.RawTalkLink, ...]
    gadget_group_links: tuple[dm.RawTalkLink, ...]
    storyboard_group_links: tuple[dm.RawTalkLink, ...]
    npc_group_links: tuple[dm.RawTalkLink, ...] = ()
    blossom_group_links: tuple[dm.RawTalkLink, ...] = ()
    furniture_group_links: tuple[dm.RawTalkLink, ...] = ()
    scenery_group_links: tuple[dm.RawTalkLink, ...] = ()
    inactive_coop_talk_ids: tuple[int, ...] = ()
    inactive_coop_talk_paths: tuple[str, ...] = ()


def assemble_raw_dialogue_snapshot(
    version_label: str,
    excel: RawExcelTables,
    ordinary_talks: tuple[dm.RawTalk, ...],
    other: RawNonOrdinaryBinOutput,
    *,
    inactive_talk_ids: Iterable[int] = (),
    inactive_talk_paths: Iterable[str] = (),
) -> dm.RawDialogueSnapshot:
    loc_subs = excel.localization_subtitles
    cutscene_subtitles: dict[int, dm.RawCutsceneSubtitle] = {}
    for cs_id, cfg in other.cutscenes.items():
        resolved_keys: list[str] = []
        for sid in cfg.subtitle_ids:
            if (key := loc_subs.get(sid)) is not None and key not in resolved_keys:
                resolved_keys.append(key)
        if not resolved_keys:
            for vstem in cfg.video_stems:
                if vstem not in resolved_keys:
                    resolved_keys.append(vstem)
        if resolved_keys:
            cutscene_subtitles[cs_id] = dm.RawCutsceneSubtitle(
                cutscene_id=cs_id, subtitle_keys=tuple(resolved_keys)
            )
    return dm.RawDialogueSnapshot(
        version=version_label,
        npcs=excel.npcs,
        avatars=excel.avatars,
        homeworld_npcs=excel.homeworld_npcs,
        homeworld_events=excel.homeworld_events,
        furniture_suites=excel.furniture_suites,
        homeworld_furniture=excel.homeworld_furniture,
        quest_primary_scenery=excel.quest_primary_scenery,
        gadgets=excel.gadgets,
        quests=excel.quests,
        chapters=excel.chapters,
        activities=excel.activities,
        activity_quests=excel.activity_quests,
        anecdotes=excel.anecdotes,
        reminders=excel.reminders,
        quest_codex=excel.quest_codex,
        quest_pre_quests=excel.quest_pre_quests,
        ordinary_talks=ordinary_talks,
        coop_talks=other.coop_talks,
        quest_binoutputs=other.quest_binoutputs,
        codex_quests=other.codex_quests,
        story_quest_data=other.story_quest_data,
        cutscene_subtitles=cutscene_subtitles,
        global_dialog_nodes=other.global_dialog_nodes,
        activity_group_links=other.activity_group_links,
        gadget_group_links=other.gadget_group_links,
        storyboard_group_links=other.storyboard_group_links,
        npc_group_links=other.npc_group_links,
        blossom_group_links=other.blossom_group_links,
        furniture_group_links=other.furniture_group_links,
        scenery_group_links=other.scenery_group_links,
        talk_excel_links=excel.talk_excel_links,
        inactive_talk_ids=frozenset((*inactive_talk_ids, *other.inactive_coop_talk_ids)),
        inactive_talk_paths=frozenset((*inactive_talk_paths, *other.inactive_coop_talk_paths)),
    )


def extract_ordinary_talks_with_inactive(
    dialogue_reader: SnapshotReader,
    field_mapping: sm.FieldMapping,
    paths: Sequence[str],
    *,
    version_label: str,
    blob_cache: DialogueBlobCache | None = None,
) -> tuple[tuple[dm.RawTalk, ...], frozenset[int], frozenset[str]]:
    cache = blob_cache if blob_cache is not None else DialogueBlobCache()
    return _extract_talks(
        dialogue_reader,
        field_mapping,
        source_group=sm.BINOUTPUT_TALK_GROUP,
        version_label=version_label,
        blob_cache=cache,
        is_coop=False,
        paths=paths,
    )


def extract_ordinary_talks_subset(
    dialogue_reader: SnapshotReader,
    field_mapping: sm.FieldMapping,
    paths: Sequence[str],
    *,
    version_label: str,
    blob_cache: DialogueBlobCache | None = None,
) -> tuple[dm.RawTalk, ...]:
    talks, _, _ = extract_ordinary_talks_with_inactive(
        dialogue_reader,
        field_mapping,
        paths,
        version_label=version_label,
        blob_cache=blob_cache,
    )
    return talks


def extract_excel_tables(
    primary_reader: SnapshotReader,
    field_mapping: sm.FieldMapping,
    *,
    version_label: str,
    include_speaker_tables: bool = True,
    blob_cache: DialogueBlobCache | None = None,
    for_baseline: bool = False,
) -> RawExcelTables:
    cache = blob_cache if blob_cache is not None else DialogueBlobCache()

    def load_table[OutT](
        table_path: str,
        field_names: str,
        field_types: tuple[object, ...],
        parse_rows: Callable[[Sequence[tuple[object, ...]]], OutT],
        empty: OutT,
        *,
        cached: bool = True,
    ) -> OutT:
        if table_path not in field_mapping.sources:
            return empty
        keys = tuple(field_mapping.raw_key(table_path, name) for name in field_names.split())

        def _load() -> OutT | None:
            try:
                raw = primary_reader.read_bytes(table_path)
            except FileNotFoundError, KeyError:
                logger.warning("[%s] Missing Excel file %s; skipping", version_label, table_path)
                return None
            return parse_rows(
                _decode_typed_rows(
                    raw, keys, field_types, context=table_path, version_label=version_label
                )
            )

        loaded = cache.get_or_load(
            primary_reader, table_path, ("excel", table_path, keys), _load, cached=cached
        )
        return empty if loaded is None else loaded

    def load_by_id[T](
        table_path: str,
        field_names: str,
        field_types: tuple[object, ...],
        build_row: Callable[[int, tuple[object, ...]], T],
        *,
        cached: bool = True,
    ) -> dict[int, T]:
        return load_table(
            table_path,
            field_names,
            field_types,
            lambda rows: {
                row_id: build_row(row_id, row)
                for row in rows
                if (row_id := _as_int(row[0])) is not None
            },
            {},
            cached=cached,
        )

    def load_id_and_name[T](
        table_path: str,
        id_field: str,
        build_row: Callable[[int, int | None], T],
        *,
        cached: bool = True,
    ) -> dict[int, T]:
        return load_by_id(
            table_path,
            f"{id_field} nameTextMapHash",
            (_OPT_INT_TYPE, _OPT_INT_TYPE),
            lambda row_id, row: build_row(row_id, _nonzero_int(row[1])),
            cached=cached,
        )

    chapter_fields = (
        field_mapping.get_fields(sm.CHAPTER_TABLE)
        if sm.CHAPTER_TABLE in field_mapping.sources
        else {}
    )
    chapter_has_group = "groupId" in chapter_fields
    chapter_has_img = "chapterImageTitleTextMapHash" in chapter_fields
    chapter_field_names = (
        "id beginQuestId endQuestId style chapterTitleTextMapHash chapterNumTextMapHash"
    )
    chapter_field_types: list[object] = [
        _OPT_INT_TYPE,
        _OPT_INT_TYPE,
        _OPT_INT_TYPE,
        _OPT_STR_TYPE,
        _OPT_INT_TYPE,
        _OPT_INT_TYPE,
    ]
    if chapter_has_group:
        chapter_field_names += " groupId"
        chapter_field_types.append(_OPT_INT_TYPE)
    if chapter_has_img:
        chapter_field_names += " chapterImageTitleTextMapHash"
        chapter_field_types.append(_OPT_INT_TYPE)

    def _build_chapter(chapter_id: int, row: tuple[object, ...]) -> dm.RawChapter:
        idx = 6
        group_id = _nonzero_int(row[idx]) if chapter_has_group else None
        if chapter_has_group:
            idx += 1
        img_hash = _nonzero_int(row[idx]) if chapter_has_img else None
        return dm.RawChapter(
            id=chapter_id,
            begin_quest_id=_nonzero_int(row[1]),
            end_quest_id=_nonzero_int(row[2]),
            style=_as_str(row[3]),
            group_id=group_id,
            image_title_hash=img_hash,
            title_hash=_nonzero_int(row[4]),
            num_hash=_nonzero_int(row[5]),
        )

    npc_fields = (
        field_mapping.get_fields(sm.NPC_TABLE) if sm.NPC_TABLE in field_mapping.sources else {}
    )
    npc_has_json = "jsonName" in npc_fields
    npc_has_inv = "invisiable" in npc_fields
    npc_has_daily = "isDaily" in npc_fields
    npc_has_act_daily = "isActivityDailyNpc" in npc_fields
    npc_field_names = "id nameTextMapHash"
    npc_field_types: list[object] = [_OPT_INT_TYPE, _OPT_INT_TYPE]
    if npc_has_json:
        npc_field_names += " jsonName"
        npc_field_types.append(_OPT_STR_TYPE)
    if npc_has_inv:
        npc_field_names += " invisiable"
        npc_field_types.append(_OPT_BOOL_TYPE)
    if npc_has_daily:
        npc_field_names += " isDaily"
        npc_field_types.append(_OPT_BOOL_TYPE)
    if npc_has_act_daily:
        npc_field_names += " isActivityDailyNpc"
        npc_field_types.append(_OPT_BOOL_TYPE)

    def _build_npc(npc_id: int, row: tuple[object, ...]) -> dm.RawNpc:
        idx = 2
        json_name = _as_str(row[idx]) if npc_has_json else None
        if npc_has_json:
            idx += 1
        invisiable = _as_bool(row[idx]) if npc_has_inv else False
        if npc_has_inv:
            idx += 1
        is_daily = _as_bool(row[idx]) if npc_has_daily else False
        if npc_has_daily:
            idx += 1
        is_activity_daily_npc = _as_bool(row[idx]) if npc_has_act_daily else False
        return dm.RawNpc(
            id=npc_id,
            name_hash=_nonzero_int(row[1]),
            json_name=json_name,
            invisiable=invisiable,
            is_daily=is_daily,
            is_activity_daily_npc=is_activity_daily_npc,
        )

    hw_npc_fields = (
        field_mapping.get_fields(sm.HOMEWORLD_NPC_TABLE)
        if sm.HOMEWORLD_NPC_TABLE in field_mapping.sources
        else {}
    )
    hw_npc_has_avatar = "avatarID" in hw_npc_fields
    hw_npc_has_furn = "furnitureID" in hw_npc_fields
    hw_npc_has_talks = "talkIDs" in hw_npc_fields
    hw_npc_names = "npcID"
    hw_npc_types: list[object] = [_OPT_INT_TYPE]
    if hw_npc_has_avatar:
        hw_npc_names += " avatarID"
        hw_npc_types.append(_OPT_INT_TYPE)
    if hw_npc_has_furn:
        hw_npc_names += " furnitureID"
        hw_npc_types.append(_OPT_INT_TYPE)
    if hw_npc_has_talks:
        hw_npc_names += " talkIDs"
        hw_npc_types.append(_OPT_INT_TUPLE_TYPE)

    def _build_hw_npc(npc_id: int, row: tuple[object, ...]) -> dm.RawHomeWorldNpc:
        idx = 1
        avatar_id = _nonzero_int(row[idx]) if hw_npc_has_avatar else None
        if hw_npc_has_avatar:
            idx += 1
        furniture_id = _nonzero_int(row[idx]) if hw_npc_has_furn else None
        if hw_npc_has_furn:
            idx += 1
        talk_ids = _positive_unique_ints(row[idx]) if hw_npc_has_talks else ()
        return dm.RawHomeWorldNpc(
            npc_id=npc_id,
            avatar_id=avatar_id,
            furniture_id=furniture_id,
            talk_ids=talk_ids,
        )

    hw_evt_fields = (
        field_mapping.get_fields(sm.HOMEWORLD_EVENT_TABLE)
        if sm.HOMEWORLD_EVENT_TABLE in field_mapping.sources
        else {}
    )
    hw_evt_has_talk = "talkID" in hw_evt_fields
    hw_evt_names = "eventID eventType avatarID furnitureSuitID" + (
        " talkID" if hw_evt_has_talk else ""
    )
    hw_evt_types: tuple[object, ...] = (
        _OPT_INT_TYPE,
        _OPT_STR_TYPE,
        _OPT_INT_TYPE,
        _OPT_INT_TYPE,
        *((_OPT_INT_TYPE,) if hw_evt_has_talk else ()),
    )

    def _parse_hw_events(rows: Sequence[tuple[object, ...]]) -> tuple[dm.RawHomeWorldEvent, ...]:
        out: list[dm.RawHomeWorldEvent] = []
        for row in rows:
            if (
                (event_id := _as_int(row[0])) is None
                or (event_type := _as_str(row[1])) is None
                or (avatar_id := _nonzero_int(row[2])) is None
                or (suite_id := _nonzero_int(row[3])) is None
            ):
                continue
            out.append(
                dm.RawHomeWorldEvent(
                    event_id=event_id,
                    event_type=event_type,
                    avatar_id=avatar_id,
                    furniture_suit_id=suite_id,
                    talk_id=_nonzero_int(row[4]) if hw_evt_has_talk else None,
                )
            )
        return tuple(out)

    suite_fields = (
        field_mapping.get_fields(sm.FURNITURE_SUITE_TABLE)
        if sm.FURNITURE_SUITE_TABLE in field_mapping.sources
        else {}
    )
    suite_has_desc = "suiteDescTextMapHash" in suite_fields
    suite_names = "suiteID suiteNameTextMapHash" + (
        " suiteDescTextMapHash" if suite_has_desc else ""
    )
    suite_types: tuple[object, ...] = (
        _OPT_INT_TYPE,
        _OPT_INT_TYPE,
        *((_OPT_INT_TYPE,) if suite_has_desc else ()),
    )

    furn_fields = (
        field_mapping.get_fields(sm.HOMEWORLD_FURNITURE_TABLE)
        if sm.HOMEWORLD_FURNITURE_TABLE in field_mapping.sources
        else {}
    )
    furn_has_desc = "descTextMapHash" in furn_fields
    furn_names = "id nameTextMapHash" + (" descTextMapHash" if furn_has_desc else "")
    furn_types: tuple[object, ...] = (
        _OPT_INT_TYPE,
        _OPT_INT_TYPE,
        *((_OPT_INT_TYPE,) if furn_has_desc else ()),
    )

    mq_fields = (
        field_mapping.get_fields(sm.MAIN_QUEST_TABLE)
        if sm.MAIN_QUEST_TABLE in field_mapping.sources
        else {}
    )
    mq_has_show = "showType" in mq_fields
    mq_names = (
        "id chapterId series type mainQuestTag activityId titleTextMapHash descTextMapHash "
        "suggestTrackMainQuestList" + (" showType" if mq_has_show else "")
    )
    mq_types: tuple[object, ...] = (
        _OPT_INT_TYPE,
        _OPT_INT_TYPE,
        _OPT_INT_TYPE,
        _OPT_STR_TYPE,
        _OPT_STR_TYPE,
        _OPT_INT_TYPE,
        _OPT_INT_TYPE,
        _OPT_INT_TYPE,
        _OPT_INT_TUPLE_TYPE,
        *((_OPT_STR_TYPE,) if mq_has_show else ()),
    )

    qc_fields = (
        field_mapping.get_fields(sm.QUEST_CODEX_TABLE)
        if sm.QUEST_CODEX_TABLE in field_mapping.sources
        else {}
    )
    qc_has_disuse = "isDisuse" in qc_fields
    qc_names = "chapterId parentQuestId sortOrder" + (" isDisuse" if qc_has_disuse else "")
    qc_types: tuple[object, ...] = (
        _OPT_INT_TYPE,
        _OPT_INT_TYPE,
        _OPT_INT_TYPE,
        *((_OPT_BOOL_TYPE,) if qc_has_disuse else ()),
    )

    return RawExcelTables(
        npcs=load_by_id(
            sm.NPC_TABLE,
            npc_field_names,
            tuple(npc_field_types),
            _build_npc,
            cached=False,
        )
        if (include_speaker_tables or for_baseline)
        else {},
        avatars=load_id_and_name(
            sm.AVATAR_TABLE,
            "id",
            lambda avatar_id, name_hash: dm.RawAvatar(id=avatar_id, name_hash=name_hash),
            cached=False,
        )
        if include_speaker_tables
        else {},
        homeworld_npcs=load_by_id(
            sm.HOMEWORLD_NPC_TABLE,
            hw_npc_names,
            tuple(hw_npc_types),
            _build_hw_npc,
        ),
        homeworld_events=load_table(
            sm.HOMEWORLD_EVENT_TABLE,
            hw_evt_names,
            hw_evt_types,
            _parse_hw_events,
            (),
        )
        if include_speaker_tables
        else (),
        furniture_suites=load_by_id(
            sm.FURNITURE_SUITE_TABLE,
            suite_names,
            suite_types,
            lambda suite_id, row: dm.RawFurnitureSuite(
                suite_id=suite_id,
                name_hash=_nonzero_int(row[1]),
                desc_hash=_nonzero_int(row[2]) if suite_has_desc else None,
            ),
        )
        if include_speaker_tables
        else {},
        homeworld_furniture=load_by_id(
            sm.HOMEWORLD_FURNITURE_TABLE,
            furn_names,
            furn_types,
            lambda furn_id, row: dm.RawHomeWorldFurniture(
                id=furn_id,
                name_hash=_nonzero_int(row[1]),
                desc_hash=_nonzero_int(row[2]) if furn_has_desc else None,
            ),
        ),
        quest_primary_scenery=load_by_id(
            sm.QUEST_PRIMARY_SCENERY_TABLE,
            "sceneryId activityCondId questIdList",
            (_OPT_INT_TYPE, _OPT_INT_TYPE, _OPT_INT_TUPLE_TYPE),
            lambda scenery_id, row: dm.RawQuestPrimaryScenery(
                scenery_id=scenery_id,
                activity_cond_id=_as_int(row[1]) or 0,
                quest_ids=_as_ints(row[2]),
            ),
        ),
        gadgets=load_id_and_name(
            sm.GADGET_TABLE,
            "id",
            lambda gadget_id, name_hash: dm.RawGadget(id=gadget_id, name_hash=name_hash),
            cached=False,
        )
        if include_speaker_tables
        else {},
        quests=load_by_id(
            sm.MAIN_QUEST_TABLE,
            mq_names,
            mq_types,
            lambda quest_id, row: dm.RawQuest(
                id=quest_id,
                chapter_id=_nonzero_int(row[1]),
                series=_nonzero_int(row[2]),
                quest_type=_as_str(row[3]),
                quest_tag=_quest_tag(row[4]),
                show_type=_as_str(row[9]) if mq_has_show else None,
                activity_id=_nonzero_int(row[5]),
                suggest_track_quests=_as_ints(row[8]),
                title_hash=_nonzero_int(row[6]),
                desc_hash=_nonzero_int(row[7]),
            ),
        ),
        chapters=load_by_id(
            sm.CHAPTER_TABLE,
            chapter_field_names,
            tuple(chapter_field_types),
            _build_chapter,
        ),
        activities=load_id_and_name(
            sm.NEW_ACTIVITY_TABLE,
            "activityId",
            lambda activity_id, name_hash: dm.RawActivity(
                activity_id=activity_id, name_hash=name_hash
            ),
        ),
        activity_quests=load_table(
            sm.NEW_ACTIVITY_MAIN_QUEST_TABLE,
            "activityType questIdList",
            (_OPT_INT_TYPE, _OPT_INT_TUPLE_TYPE),
            lambda rows: tuple(
                dm.RawActivityQuest(activity_id=activity_id, quest_ids=quest_ids)
                for row in rows
                if (activity_id := _nonzero_int(row[0])) is not None
                and (quest_ids := _as_ints(row[1]))
            ),
            (),
        ),
        anecdotes=load_by_id(
            sm.ANECDOTE_TABLE,
            "id storyboardIds titleTextMapHash descTextMapHash",
            (_OPT_INT_TYPE, _OPT_INT_TUPLE_TYPE, _OPT_INT_TYPE, _OPT_INT_TYPE),
            lambda anecdote_id, row: dm.RawAnecdote(
                id=anecdote_id,
                storyboard_ids=_as_ints(row[1]),
                title_hash=_nonzero_int(row[2]),
                desc_hash=_nonzero_int(row[3]),
            ),
        ),
        reminders=load_table(
            sm.REMINDER_TABLE,
            "id nextReminderId speakerTextMapHash contentTextMapHash",
            (_OPT_INT_TYPE, _OPT_INT_TYPE, _OPT_INT_TYPE, _OPT_INT_TYPE),
            lambda rows: tuple(
                dm.RawReminder(
                    id=reminder_id,
                    next_reminder_id=_nonzero_int(row[1]),
                    speaker_hash=_nonzero_int(row[2]),
                    content_hash=_nonzero_int(row[3]),
                )
                for row in rows
                if (reminder_id := _as_int(row[0])) is not None
            ),
            (),
        ),
        quest_codex=load_table(
            sm.QUEST_CODEX_TABLE,
            qc_names,
            qc_types,
            lambda rows: tuple(
                dm.RawQuestCodexEntry(
                    chapter_id=cid,
                    quest_id=qid,
                    sort_order=sort_ord,
                )
                for row in rows
                if not (qc_has_disuse and _as_bool(row[3]))
                and (cid := _nonzero_int(row[0])) is not None
                and (qid := _nonzero_int(row[1])) is not None
                and (sort_ord := _as_int(row[2])) is not None
            ),
            (),
        ),
        quest_pre_quests=load_table(
            sm.MAIN_QUEST_FMT_RELATE_TABLE,
            "mainQuestID preMainQuestIds",
            (_OPT_INT_TYPE, _OPT_INT_TUPLE_TYPE),
            lambda rows: {
                qid: pre_ids
                for row in rows
                if (qid := _nonzero_int(row[0])) is not None
                and (pre_ids := _positive_unique_ints(row[1]))
            },
            {},
        ),
        localization_subtitles=(
            extract_localization_subtitle_map(primary_reader, field_mapping)
            if not for_baseline
            else {}
        ),
        talk_excel_links=_extract_talk_excel_links(
            primary_reader, field_mapping, version_label=version_label, blob_cache=cache
        ),
    )


def extract_non_ordinary_binoutput(
    dialogue_reader: SnapshotReader,
    field_mapping: sm.FieldMapping,
    *,
    version_label: str,
    blob_cache: DialogueBlobCache | None = None,
    for_baseline: bool = False,
) -> RawNonOrdinaryBinOutput:
    cache = blob_cache if blob_cache is not None else DialogueBlobCache()

    def group_links(
        source_group: str,
        doc_field: str | None,
        item_field: str | None,
        *,
        require_target: bool = True,
    ) -> tuple[dm.RawTalkLink, ...]:
        return _extract_group_links(
            dialogue_reader,
            field_mapping,
            source_group,
            doc_field,
            item_field,
            cache,
            version_label,
            require_target=require_target,
        )

    coop_talks, inactive_coop_ids, inactive_coop_paths = _extract_talks(
        dialogue_reader,
        field_mapping,
        source_group=sm.BINOUTPUT_TALK_COOP_GROUP,
        version_label=version_label,
        blob_cache=cache,
        is_coop=True,
    )
    return RawNonOrdinaryBinOutput(
        coop_talks=coop_talks,
        quest_binoutputs=_extract_quest_binoutputs(
            dialogue_reader, field_mapping, version_label=version_label, blob_cache=cache
        ),
        codex_quests=_extract_codex_quests(
            dialogue_reader, field_mapping, version_label=version_label, blob_cache=cache
        ),
        story_quest_data={}
        if for_baseline
        else _extract_story_quest_data(
            dialogue_reader, field_mapping, version_label=version_label, blob_cache=cache
        ),
        cutscenes={}
        if for_baseline
        else _extract_cutscenes(
            dialogue_reader, field_mapping, version_label=version_label, blob_cache=cache
        ),
        global_dialog_nodes=_extract_global_dialog_nodes(
            dialogue_reader, field_mapping, version_label=version_label, blob_cache=cache
        ),
        activity_group_links=group_links(sm.BINOUTPUT_ACTIVITY_GROUP, "activityId", None),
        gadget_group_links=group_links(
            sm.BINOUTPUT_GADGET_GROUP, None, "talks.questId", require_target=False
        ),
        storyboard_group_links=group_links(sm.BINOUTPUT_STORYBOARD_GROUP, None, "talks.questId"),
        npc_group_links=group_links(sm.BINOUTPUT_NPC_GROUP, "npcId", None),
        blossom_group_links=_extract_blossom_group_links(
            dialogue_reader, field_mapping, cache, version_label
        ),
        furniture_group_links=group_links(sm.BINOUTPUT_FURNITURE_GROUP, "furnitureId", None),
        scenery_group_links=group_links(sm.BINOUTPUT_SCENERY_GROUP, "sceneryId", None),
        inactive_coop_talk_ids=tuple(sorted(inactive_coop_ids)),
        inactive_coop_talk_paths=tuple(sorted(inactive_coop_paths)),
    )


def _perform_cfg_to_interaction_path(perform_cfg: str) -> str | None:
    norm = perform_cfg.strip().replace("\\", "/").lstrip("/")
    if not norm:
        return None
    if not norm.endswith(".json"):
        norm = f"{norm}.json"
    return f"BinOutput/InterAction/{norm}"


def collect_interaction_paths(
    dialogue_reader: SnapshotReader,
    field_mapping: sm.FieldMapping,
    raw: dm.RawDialogueSnapshot,
) -> dict[str, list[str]]:
    if sm.BINOUTPUT_INTERACTION_GROUP not in field_mapping.sources:
        return {}
    referenced_talk_ids = {talk.talk_id for talk in raw.ordinary_talks} | {
        qtalk.talk_id for qbin in raw.quest_binoutputs.values() for qtalk in qbin.talks
    }
    path_to_cfgs: dict[str, list[str]] = {}
    seen_cfgs: set[str] = set()
    has_file = dialogue_reader.has_file

    def register_cfg(perform_cfg: str | None) -> None:
        if not perform_cfg or perform_cfg in seen_cfgs:
            return
        seen_cfgs.add(perform_cfg)
        if (ia_path := _perform_cfg_to_interaction_path(perform_cfg)) is None:
            return
        if has_file(ia_path):
            path_to_cfgs.setdefault(ia_path, []).append(perform_cfg)

    for qbin in raw.quest_binoutputs.values():
        for qtalk in qbin.talks:
            register_cfg(qtalk.perform_cfg)
    for link_batch in (
        raw.activity_group_links,
        raw.gadget_group_links,
        raw.storyboard_group_links,
        raw.npc_group_links,
        raw.blossom_group_links,
        raw.furniture_group_links,
        raw.scenery_group_links,
    ):
        for talk_link in link_batch:
            register_cfg(talk_link.perform_cfg)
    for talk_link in raw.talk_excel_links:
        if talk_link.perform_cfg and talk_link.talk_id in referenced_talk_ids:
            register_cfg(talk_link.perform_cfg)
    return path_to_cfgs


def extract_interaction_infos_for_paths(
    dialogue_reader: SnapshotReader,
    field_mapping: sm.FieldMapping,
    paths: Sequence[str],
    *,
    version_label: str,
    blob_cache: DialogueBlobCache | None = None,
) -> dict[str, dm.RawInterActionInfo]:
    if (
        not paths
        or (source_entry := field_mapping.sources.get(sm.BINOUTPUT_INTERACTION_GROUP)) is None
    ):
        return {}
    fields = source_entry.fields
    group_key, type_key, dialog_key = _field_keys(fields, "group group.type group.dialogID")
    dialog_other_key = fields.get("group.dialogIDOther") or dialog_key
    has_distinct_other = dialog_other_key != dialog_key
    dialog_list_key = fields.get("group.dialogIDList")
    grp_list_key = fields.get("group.grpIDList")
    audio_dialog_key = fields.get("group.audioDialogID")
    cutscene_key = fields.get("group.cutsceneIndex")
    decoder = _interaction_doc_decoder(
        group_key,
        type_key,
        dialog_key,
        dialog_other_key,
        dialog_list_key,
        grp_list_key,
        audio_dialog_key,
        cutscene_key,
    )
    cache = blob_cache if blob_cache is not None else DialogueBlobCache()
    get_type = _GET_IA_ACT_TYPE
    get_did = _GET_IA_DIALOG_ID
    get_other = _GET_IA_OTHER_DIALOG
    get_select = _GET_IA_SELECT
    get_cs = _GET_IA_CUTSCENE
    relevant_types = _RELEVANT_IA_ACTION_TYPES
    dialog_types = _INTERACTION_DIALOG_TYPES
    other_dialog_types = _INTERACTION_OTHER_DIALOG_TYPES
    branch_types = _IA_BRANCH_ACTION_TYPES

    def build_info_from_typed(
        raw_groups: Sequence[Sequence[object]],
    ) -> dm.RawInterActionInfo | None:
        groups: list[tuple[tuple[int, bool], ...]] = []
        has_branch = False
        qbin_ids: set[int] = set()
        cutscene_ids: list[int] = []
        seen_cs: set[int] = set()
        for grp in raw_groups:
            entries: list[tuple[int, bool]] = []
            for action in grp:
                at = get_type(action)
                if at not in relevant_types:
                    continue
                if at in dialog_types:
                    did = get_did(action)
                    if type(did) is int and did > 0:
                        entries.append((did, False))
                        qbin_ids.add(did)
                elif at in other_dialog_types:
                    did, did_other, aid = get_other(action)
                    eff_did = (
                        did_other
                        if (has_distinct_other and type(did_other) is int and did_other > 0)
                        else did
                    )
                    if type(eff_did) is int and eff_did > 0:
                        entries.append((eff_did, False))
                        qbin_ids.add(eff_did)
                    if type(aid) is int and aid > 0 and aid != eff_did:
                        entries.append((aid, False))
                        qbin_ids.add(aid)
                elif at in branch_types:
                    has_branch = True
                elif at == "DIALOG_SELECT":
                    did_list, gid_list = get_select(action)
                    dids = [
                        x
                        for x in (did_list if type(did_list) is tuple else ())
                        if type(x) is int and x > 0
                    ]
                    if len(dids) > 1 or (type(gid_list) is tuple and len(set(gid_list)) > 1):
                        has_branch = True
                    for item_did in dids:
                        entries.append((item_did, True))
                        qbin_ids.add(item_did)
                elif at == "CUTSCENE":
                    cs_id = get_cs(action)
                    if type(cs_id) is int and cs_id > 0 and cs_id not in seen_cs:
                        seen_cs.add(cs_id)
                        cutscene_ids.append(cs_id)
            if entries:
                groups.append(tuple(entries))
        if not groups and not cutscene_ids:
            return None
        return dm.RawInterActionInfo(
            groups=tuple(groups),
            has_branch=has_branch,
            qbin_dialog_ids=frozenset(qbin_ids),
            cutscene_ids=tuple(cutscene_ids),
        )

    def build_info_from_dict(parsed: Mapping[str, object]) -> dm.RawInterActionInfo | None:
        raw_groups = parsed.get(group_key)
        if not is_strict_dict_list_list(raw_groups) or not raw_groups:
            return None
        groups: list[tuple[tuple[int, bool], ...]] = []
        has_branch = False
        qbin_ids: set[int] = set()
        cutscene_ids: list[int] = []
        seen_cs: set[int] = set()
        for grp in raw_groups:
            entries: list[tuple[int, bool]] = []
            for action in grp:
                at = action.get(type_key)
                if at in branch_types:
                    has_branch = True
                elif at in dialog_types:
                    did = action.get(dialog_key)
                    if is_strict_int(did) and did > 0:
                        entries.append((did, False))
                        qbin_ids.add(did)
                elif at in other_dialog_types:
                    did = action.get(dialog_other_key)
                    if not (is_strict_int(did) and did > 0) and has_distinct_other:
                        did = action.get(dialog_key)
                    if is_strict_int(did) and did > 0:
                        entries.append((did, False))
                        qbin_ids.add(did)
                    if audio_dialog_key:
                        aid = action.get(audio_dialog_key)
                        if is_strict_int(aid) and aid > 0 and aid != did:
                            entries.append((aid, False))
                            qbin_ids.add(aid)
                elif at == "DIALOG_SELECT" and dialog_list_key:
                    raw_ids = action.get(dialog_list_key)
                    dids = (
                        [x for x in raw_ids if is_strict_int(x) and x > 0]
                        if isinstance(raw_ids, list)
                        else []
                    )
                    raw_gids = action.get(grp_list_key) if grp_list_key else None
                    gids = (
                        [x for x in raw_gids if is_strict_int(x)]
                        if isinstance(raw_gids, list)
                        else []
                    )
                    if len(dids) > 1 or len(set(gids)) > 1:
                        has_branch = True
                    for item_did in dids:
                        entries.append((item_did, True))
                        qbin_ids.add(item_did)
                elif at == "CUTSCENE" and cutscene_key:
                    cs_id = action.get(cutscene_key)
                    if is_strict_int(cs_id) and cs_id > 0 and cs_id not in seen_cs:
                        seen_cs.add(cs_id)
                        cutscene_ids.append(cs_id)
            if entries:
                groups.append(tuple(entries))
        if not groups and not cutscene_ids:
            return None
        return dm.RawInterActionInfo(
            groups=tuple(groups),
            has_branch=has_branch,
            qbin_dialog_ids=frozenset(qbin_ids),
            cutscene_ids=tuple(cutscene_ids),
        )

    get_group = _GET_IA_GROUP
    bom = UTF8_BOM_BYTES

    def parse_blob(path: str, blob: bytes) -> tuple[dm.RawInterActionInfo | None, bool]:
        if decoder is not None:
            try:
                decoded = decoder.decode(blob[3:] if blob.startswith(bom) else blob)
                raw_groups = get_group(decoded)
                if type(raw_groups) is list and raw_groups:
                    return build_info_from_typed(raw_groups), True
                return None, True
            except msgspec.ValidationError:
                pass
            except msgspec.DecodeError:
                decode_json_bytes(blob, context=path, version_label=version_label)
                return None, False
        if (parsed := decode_json_bytes(blob, context=path, version_label=version_label)) is None:
            return None, False
        if not isinstance(parsed, dict):
            return None, True
        return build_info_from_dict(parsed), True

    return {
        path: ia_info
        for path, ia_info in cache.iter_blobs(
            dialogue_reader,
            paths,
            ("interaction_v2", _source_mapping_key(source_entry)),
            parse_blob,
        )
        if ia_info is not None
    }


def extract_interaction_infos(
    dialogue_reader: SnapshotReader,
    field_mapping: sm.FieldMapping,
    raw: dm.RawDialogueSnapshot,
    *,
    version_label: str,
    blob_cache: DialogueBlobCache | None = None,
) -> dict[str, dm.RawInterActionInfo]:
    path_to_cfgs = collect_interaction_paths(dialogue_reader, field_mapping, raw)
    if not path_to_cfgs:
        return {}
    by_path = extract_interaction_infos_for_paths(
        dialogue_reader,
        field_mapping,
        sorted(path_to_cfgs),
        version_label=version_label,
        blob_cache=blob_cache,
    )
    infos: dict[str, dm.RawInterActionInfo] = {}
    for path, ia_info in by_path.items():
        for perform_cfg in path_to_cfgs[path]:
            infos[perform_cfg] = ia_info
    return infos


def extract_raw_dialogue_snapshot(
    primary_reader: SnapshotReader,
    dialogue_reader: SnapshotReader,
    field_mapping: sm.FieldMapping,
    *,
    version_label: str,
    include_speaker_tables: bool = True,
    include_interaction_orders: bool = True,
    blob_cache: DialogueBlobCache | None = None,
) -> dm.RawDialogueSnapshot:
    cache = blob_cache if blob_cache is not None else DialogueBlobCache()
    ordinary_talks, inactive_ord_ids, inactive_ord_paths = _extract_talks(
        dialogue_reader,
        field_mapping,
        source_group=sm.BINOUTPUT_TALK_GROUP,
        version_label=version_label,
        blob_cache=cache,
        is_coop=False,
    )
    snapshot = assemble_raw_dialogue_snapshot(
        version_label,
        extract_excel_tables(
            primary_reader,
            field_mapping,
            version_label=version_label,
            include_speaker_tables=include_speaker_tables,
            blob_cache=cache,
        ),
        ordinary_talks,
        extract_non_ordinary_binoutput(
            dialogue_reader, field_mapping, version_label=version_label, blob_cache=cache
        ),
        inactive_talk_ids=inactive_ord_ids,
        inactive_talk_paths=inactive_ord_paths,
    )
    if include_interaction_orders:
        ia_infos = extract_interaction_infos(
            dialogue_reader,
            field_mapping,
            snapshot,
            version_label=version_label,
            blob_cache=cache,
        )
        if ia_infos:
            snapshot = msgspec.structs.replace(snapshot, interaction_infos=ia_infos)
    return snapshot
