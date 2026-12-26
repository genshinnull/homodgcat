from __future__ import annotations

import functools
import operator
import re
import types
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Final, Protocol, cast

import msgspec

from homodgcat.core.types import UTF8_BOM_BYTES
from homodgcat.dialogue.extractors import DialogueBlobCache
from homodgcat.schemas import models as sm
from homodgcat.schemas.helpers import is_strict_dict_list, is_strict_int, list_binoutput_group_files
from homodgcat.sources.base import SnapshotReader, read_bytes_batch

VOICE_NS_DIALOG: Final[int] = 0
VOICE_NS_REMINDER: Final[int] = 1
VOICE_GENDER_ANY: Final[int] = 0
VOICE_GENDER_FEMALE: Final[int] = 1
VOICE_GENDER_MALE: Final[int] = 2
VOICE_LUT_PATH: Final[str] = "BinOutput/Voice/Lut/Lut.json"
HERO_MERGED_VOICE_DIR: Final[str] = "VO_hero/heroine"
HERO_MERGED_VOICE_TOKEN: Final[str] = "hero/heroine"

_TRIGGER_TO_NS: Final[dict[str, int]] = {
    "Dialog": VOICE_NS_DIALOG,
    "DungeonReminder": VOICE_NS_REMINDER,
}
_VALID_GENDERS: Final[frozenset[int]] = frozenset({VOICE_GENDER_FEMALE, VOICE_GENDER_MALE})
_ALLOWED_GENDER_VALUES: Final[frozenset[int]] = frozenset(
    {VOICE_GENDER_ANY, VOICE_GENDER_FEMALE, VOICE_GENDER_MALE}
)
_MAX_PLAUSIBLE_TRIGGER_ARG: Final[int] = 3_000_000_000
_BINOUTPUT_CHUNK_SIZE: Final[int] = 512
_DOC_DECODER = msgspec.json.Decoder(dict[str, object])
_TAKE_SUFFIX_RE = re.compile(r"^(?:\d+[a-z]?|[a-z])$", re.IGNORECASE)
_GET_VOICE_ENTRY = operator.attrgetter("trig", "arg", "sources")
_GET_VOICE_SRC = operator.attrgetter("source_file", "gender", "avatar")


class _TypedDecoder[T](Protocol):
    def decode(self, buf: bytes) -> T: ...


@functools.lru_cache(maxsize=64)
def _voice_doc_decoder(
    active_keys: _VoiceSchemaKeys,
) -> tuple[_TypedDecoder[dict[str, msgspec.Struct]], bytes] | None:
    trig_key, arg_key, sources_key, file_key, gender_key, avatar_key = active_keys
    if len({trig_key, arg_key, sources_key}) != 3:
        return None
    src_fields: list[tuple[str, object, object]] = [
        ("source_file", str | None, msgspec.field(name=file_key, default=None))
    ]
    src_ns: dict[str, object] = {}
    seen_src = {file_key}
    if gender_key is not None:
        if gender_key in seen_src:
            return None
        seen_src.add(gender_key)
        src_fields.append(("gender", int | None, msgspec.field(name=gender_key, default=None)))
    else:
        src_ns["gender"] = None
    if avatar_key is not None:
        if avatar_key in seen_src:
            return None
        seen_src.add(avatar_key)
        src_fields.append(("avatar", str | None, msgspec.field(name=avatar_key, default=None)))
    else:
        src_ns["avatar"] = None
    src_struct = msgspec.defstruct(
        "_DecodedVoiceSource", src_fields, namespace=src_ns or None, frozen=True, gc=False
    )
    entry_struct = msgspec.defstruct(
        "_DecodedVoiceEntry",
        [
            ("trig", str | None, msgspec.field(name=trig_key, default=None)),
            ("arg", int | None, msgspec.field(name=arg_key, default=None)),
            (
                "sources",
                operator.or_(types.GenericAlias(list, (src_struct,)), None),
                msgspec.field(name=sources_key, default=None),
            ),
        ],
        frozen=True,
        gc=False,
    )
    decoder_factory = cast(
        "Callable[[object], _TypedDecoder[dict[str, msgspec.Struct]]]",
        msgspec.json.Decoder,
    )
    decoder = decoder_factory(types.GenericAlias(dict, (str, entry_struct)))
    return decoder, f'"{trig_key}"'.encode()


class VoiceRef(msgspec.Struct, frozen=True, gc=False):
    source_file: str
    gender: int = VOICE_GENDER_ANY


class VoiceRefRow(msgspec.Struct, kw_only=True, frozen=True, gc=False):
    source_ns: int
    dialog_node_id: int
    take_idx: int
    source_file: str
    gender: int
    in_rel: bool
    in_beta: bool


type VoiceKey = tuple[int, int]
type VoiceIndex = dict[VoiceKey, tuple[VoiceRef, ...]]
type _VoiceSchemaKeys = tuple[str, str, str, str, str | None, str | None]
type _ParsedVoiceItems = tuple[tuple[VoiceKey, tuple[VoiceRef, ...]], ...]


def _is_wem_str(value: object) -> bool:
    return isinstance(value, str) and (value.endswith(".wem") or value.lower().endswith(".wem"))


def _has_wem_dict_list(value: object) -> bool:
    if not is_strict_dict_list(value) or not value:
        return False
    return any(_is_wem_str(field_val) for item in value for field_val in item.values())


def _active_voice_schema_keys(field_mapping: sm.FieldMapping | None) -> _VoiceSchemaKeys | None:
    if field_mapping is None:
        return None
    entry = field_mapping.sources.get(sm.BINOUTPUT_VOICE_ITEMS_GROUP)
    if entry is None:
        return None
    fields = entry.fields
    trig_key = fields.get("gameTrigger")
    arg_key = fields.get("gameTriggerArgs")
    sources_key = fields.get("sourceNames")
    file_key = fields.get("sourceNames.sourceFileName")
    if not trig_key or not arg_key or not sources_key or not file_key:
        return None
    return (
        trig_key,
        arg_key,
        sources_key,
        file_key,
        fields.get("sourceNames.gender"),
        fields.get("sourceNames.avatarName"),
    )


def _extract_refs(
    raw_sources: object,
    *,
    file_key: str | None,
    gender_key: str | None,
    avatar_key: str | None,
) -> tuple[VoiceRef, ...]:
    if not isinstance(raw_sources, list) or not raw_sources:
        return ()
    refs: list[VoiceRef] = []
    for item in raw_sources:
        if not isinstance(item, dict):
            continue
        raw_file = (
            item.get(file_key)
            if file_key is not None
            else next((val for val in item.values() if _is_wem_str(val)), None)
        )
        if not isinstance(raw_file, str) or not (
            raw_file.endswith(".wem") or raw_file.lower().endswith(".wem")
        ):
            continue
        source_file = raw_file[:-4].replace("\\", "/")
        if not source_file:
            continue
        gender = VOICE_GENDER_ANY
        if gender_key is not None:
            raw_gender = item.get(gender_key)
            if is_strict_int(raw_gender) and raw_gender in _VALID_GENDERS:
                gender = raw_gender
        if gender == VOICE_GENDER_ANY and avatar_key is not None:
            avatar_val = item.get(avatar_key)
            if avatar_val == "Switch_hero":
                gender = VOICE_GENDER_MALE
            elif avatar_val == "Switch_heroine":
                gender = VOICE_GENDER_FEMALE
        refs.append(VoiceRef(source_file, gender))
    if not refs:
        return ()
    if len(refs) == 1:
        return (refs[0],)
    return tuple(dict.fromkeys(refs))


def _infer_arg_key(entries: Sequence[Mapping[str, object]]) -> str | None:
    if any(is_strict_int(val := entry.get("gameTriggerArgs")) and val > 0 for entry in entries):
        return "gameTriggerArgs"
    counts: Counter[str] = Counter()
    uniques: dict[str, set[int]] = {}
    max_vals: dict[str, int] = {}
    for entry in entries:
        for key, val in entry.items():
            if is_strict_int(val) and val > 0:
                counts[key] += 1
                uniques.setdefault(key, set()).add(val)
                prev_max = max_vals.get(key, 0)
                if val > prev_max:
                    max_vals[key] = val
    if not counts:
        return None
    plausible = [key for key in counts if 100 <= max_vals[key] < _MAX_PLAUSIBLE_TRIGGER_ARG]
    if not plausible:
        plausible = [key for key in counts if max_vals[key] >= 100]
    if not plausible:
        plausible = list(counts)
    return min(
        plausible,
        key=lambda key: (-counts[key], -len(uniques[key]), -max_vals[key], key),
    )


def _infer_source_item_keys(
    entries: Sequence[Mapping[str, object]], sources_key: str
) -> tuple[str | None, str | None, str | None]:
    items: list[dict[str, object]] = []
    for entry in entries:
        raw_sources = entry.get(sources_key)
        if isinstance(raw_sources, list):
            for item in raw_sources:
                if isinstance(item, dict):
                    items.append(item)
    if not items:
        return None, None, None

    file_counts: Counter[str] = Counter()
    avatar_counts: Counter[str] = Counter()
    int_vals: dict[str, set[int]] = {}
    int_non_int: set[str] = set()
    for item in items:
        for key, val in item.items():
            if isinstance(val, str):
                if val.lower().endswith(".wem"):
                    file_counts[key] += 1
                elif val.startswith("Switch_"):
                    avatar_counts[key] += 1
                if key in int_vals:
                    int_non_int.add(key)
            elif is_strict_int(val):
                int_vals.setdefault(key, set()).add(val)
            elif val is not None:
                int_non_int.add(key)

    file_key = min(file_counts, key=lambda key: (-file_counts[key], key)) if file_counts else None
    avatar_key = (
        min(avatar_counts, key=lambda key: (-avatar_counts[key], key)) if avatar_counts else None
    )

    if (
        "gender" in int_vals
        and "gender" not in int_non_int
        and int_vals["gender"] <= _ALLOWED_GENDER_VALUES
    ):
        return file_key, "gender", avatar_key

    gender_pool = [
        (key, vals)
        for key, vals in sorted(int_vals.items())
        if key not in int_non_int and vals <= _ALLOWED_GENDER_VALUES and (vals & _VALID_GENDERS)
    ]
    preferred = [key for key, vals in gender_pool if VOICE_GENDER_MALE in vals or 0 in vals]
    if preferred:
        return file_key, preferred[0], avatar_key
    if avatar_key is not None and gender_pool:
        correlated = [
            key
            for key, _ in gender_pool
            if any(
                item.get(avatar_key) == "Switch_heroine" and item.get(key) == VOICE_GENDER_FEMALE
                for item in items
            )
            and any(item.get(key) is None for item in items)
        ]
        if correlated:
            return file_key, correlated[0], avatar_key
    return file_key, None, avatar_key


def _parse_voice_file_blob(raw: bytes, active_keys: _VoiceSchemaKeys | None) -> _ParsedVoiceItems:
    body = raw.removeprefix(UTF8_BOM_BYTES)
    if active_keys is not None and (typed := _voice_doc_decoder(active_keys)) is not None:
        decoder, trig_token = typed
        if trig_token in body:
            try:
                typed_doc = decoder.decode(body)
            except msgspec.ValidationError:
                pass
            except msgspec.DecodeError:
                return ()
            else:
                out_typed: dict[VoiceKey, tuple[VoiceRef, ...]] = {}
                need_fallback = False
                get_entry = _GET_VOICE_ENTRY
                get_src = _GET_VOICE_SRC
                trig_get = _TRIGGER_TO_NS.get
                valid_genders = _VALID_GENDERS
                voice_ref_cls = VoiceRef
                for entry in typed_doc.values():
                    trig_val, arg_val, raw_sources = get_entry(entry)
                    if trig_val is None:
                        need_fallback = True
                        break
                    if (ns := trig_get(trig_val)) is None:
                        continue
                    if type(arg_val) is not int or arg_val <= 0 or not raw_sources:
                        continue
                    typed_refs: list[VoiceRef] = []
                    for src_item in raw_sources:
                        raw_file, raw_gender, avatar_val = get_src(src_item)
                        if raw_file is None or not (
                            raw_file.endswith(".wem") or raw_file.lower().endswith(".wem")
                        ):
                            continue
                        source_file = raw_file[:-4].replace("\\", "/")
                        if not source_file:
                            continue
                        if type(raw_gender) is int and raw_gender in valid_genders:
                            gender = raw_gender
                        elif avatar_val == "Switch_hero":
                            gender = VOICE_GENDER_MALE
                        elif avatar_val == "Switch_heroine":
                            gender = VOICE_GENDER_FEMALE
                        else:
                            gender = VOICE_GENDER_ANY
                        typed_refs.append(voice_ref_cls(source_file, gender))
                    if typed_refs:
                        key = (ns, arg_val)
                        if key not in out_typed:
                            out_typed[key] = (
                                (typed_refs[0],)
                                if len(typed_refs) == 1
                                else tuple(dict.fromkeys(typed_refs))
                            )
                if not need_fallback:
                    return tuple(out_typed.items())

    try:
        decoded = _DOC_DECODER.decode(body)
    except msgspec.DecodeError:
        return ()

    out: dict[VoiceKey, tuple[VoiceRef, ...]] = {}
    fallback_entries: list[dict[str, object]] = []

    if active_keys is not None:
        trig_key, arg_key, sources_key, file_key, gender_key, avatar_key = active_keys
        for entry in decoded.values():
            if not isinstance(entry, dict):
                continue
            trig_val = entry.get(trig_key)
            if isinstance(trig_val, str):
                if (ns := _TRIGGER_TO_NS.get(trig_val)) is None:
                    continue
                arg_val = entry.get(arg_key)
                if not is_strict_int(arg_val) or arg_val <= 0:
                    continue
                refs = _extract_refs(
                    entry.get(sources_key),
                    file_key=file_key,
                    gender_key=gender_key,
                    avatar_key=avatar_key,
                )
                if refs:
                    out.setdefault((ns, arg_val), refs)
            else:
                fallback_entries.append(entry)
    else:
        for entry in decoded.values():
            if isinstance(entry, dict):
                fallback_entries.append(entry)

    if fallback_entries:
        clusters: dict[tuple[str, str], list[dict[str, object]]] = {}
        for entry in fallback_entries:
            fb_trig_key = next(
                (
                    key
                    for key, val in entry.items()
                    if isinstance(val, str) and val in _TRIGGER_TO_NS
                ),
                None,
            )
            if fb_trig_key is None:
                continue
            fb_sources_key = next(
                (key for key, val in entry.items() if _has_wem_dict_list(val)),
                None,
            )
            if fb_sources_key is None:
                continue
            clusters.setdefault((fb_trig_key, fb_sources_key), []).append(entry)

        for (fb_trig_key, fb_sources_key), cluster_entries in clusters.items():
            fb_arg_key = _infer_arg_key(cluster_entries)
            if fb_arg_key is None:
                continue
            fb_file_key, fb_gender_key, fb_avatar_key = _infer_source_item_keys(
                cluster_entries, fb_sources_key
            )
            for entry in cluster_entries:
                trig_val = entry.get(fb_trig_key)
                if not isinstance(trig_val, str) or (ns := _TRIGGER_TO_NS.get(trig_val)) is None:
                    continue
                arg_val = entry.get(fb_arg_key)
                if not is_strict_int(arg_val) or arg_val <= 0:
                    continue
                refs = _extract_refs(
                    entry.get(fb_sources_key),
                    file_key=fb_file_key,
                    gender_key=fb_gender_key,
                    avatar_key=fb_avatar_key,
                )
                if refs:
                    out.setdefault((ns, arg_val), refs)

    return tuple(out.items())


def extract_voice_lut(
    dialogue_reader: SnapshotReader,
    item_stems: frozenset[str],
    field_mapping: sm.FieldMapping | None = None,
) -> dict[VoiceKey, str]:
    if not dialogue_reader.has_file(VOICE_LUT_PATH):
        return {}
    try:
        decoded = _DOC_DECODER.decode(
            dialogue_reader.read_bytes(VOICE_LUT_PATH).removeprefix(UTF8_BOM_BYTES)
        )
    except FileNotFoundError, msgspec.DecodeError:
        return {}

    entries = [val for val in decoded.values() if isinstance(val, dict)]
    if not entries:
        return {}

    trig_counts: Counter[str] = Counter()
    stem_hits: Counter[str] = Counter()
    int_counts: Counter[str] = Counter()
    for entry in entries:
        for key, val in entry.items():
            if isinstance(val, str) and val in _TRIGGER_TO_NS:
                trig_counts[key] += 1
            elif is_strict_int(val) and val > 0:
                int_counts[key] += 1
                if str(val) in item_stems:
                    stem_hits[key] += 1

    if not trig_counts or len(int_counts) < 2:
        return {}

    trig_key = min(trig_counts, key=lambda key: (-trig_counts[key], key))
    active_keys = _active_voice_schema_keys(field_mapping)
    active_arg_key = active_keys[1] if active_keys is not None else None

    file_id_key: str | None = None
    if stem_hits:
        ranked_hits = sorted(stem_hits.items(), key=lambda item: (-item[1], item[0]))
        if len(ranked_hits) == 1 or ranked_hits[0][1] > ranked_hits[1][1]:
            file_id_key = ranked_hits[0][0]
    if file_id_key is None:
        if "fileID" in int_counts:
            file_id_key = "fileID"
        elif active_arg_key is not None:
            others = [key for key in int_counts if key != active_arg_key]
            if len(others) == 1:
                file_id_key = others[0]
    if file_id_key is None:
        return {}

    arg_key: str | None = None
    remaining_ints = [key for key in int_counts if key != file_id_key]
    if active_arg_key is not None and active_arg_key in remaining_ints:
        arg_key = active_arg_key
    elif "gameTriggerArgs" in remaining_ints:
        arg_key = "gameTriggerArgs"
    elif remaining_ints:
        arg_key = min(remaining_ints, key=lambda key: (-int_counts[key], key))
    if arg_key is None:
        return {}

    lut: dict[VoiceKey, str] = {}
    for entry in entries:
        trig_val = entry.get(trig_key)
        if not isinstance(trig_val, str) or (ns := _TRIGGER_TO_NS.get(trig_val)) is None:
            continue
        arg_val = entry.get(arg_key)
        file_id_val = entry.get(file_id_key)
        if (
            is_strict_int(arg_val)
            and arg_val > 0
            and is_strict_int(file_id_val)
            and file_id_val > 0
        ):
            lut.setdefault((ns, arg_val), str(file_id_val))
    return lut


def _iter_uncached_voice_blobs(
    dialogue_reader: SnapshotReader,
    files: Sequence[str],
    active_keys: _VoiceSchemaKeys | None,
) -> Iterator[tuple[str, _ParsedVoiceItems]]:
    for offset in range(0, len(files), _BINOUTPUT_CHUNK_SIZE):
        chunk = files[offset : offset + _BINOUTPUT_CHUNK_SIZE]
        for path, raw in zip(chunk, read_bytes_batch(dialogue_reader, chunk), strict=True):
            yield path, _parse_voice_file_blob(raw, active_keys)


def extract_voice_index(
    dialogue_reader: SnapshotReader,
    field_mapping: sm.FieldMapping | None = None,
    *,
    blob_cache: DialogueBlobCache | None = None,
) -> VoiceIndex:
    files = list_binoutput_group_files(dialogue_reader, sm.BINOUTPUT_VOICE_ITEMS_GROUP)
    if not files:
        return {}

    item_stems = frozenset(path.rsplit("/", 1)[-1].removesuffix(".json") for path in files)
    lut = extract_voice_lut(dialogue_reader, item_stems, field_mapping)
    active_keys = _active_voice_schema_keys(field_mapping)

    def _parse_blob(_path: str, raw: bytes) -> tuple[_ParsedVoiceItems, bool]:
        return _parse_voice_file_blob(raw, active_keys), True

    result: VoiceIndex = {}
    lut_matched: set[VoiceKey] = set()

    if blob_cache is not None:
        cache_key = ("voice_items", active_keys)
        stream: Iterator[tuple[str, _ParsedVoiceItems]] = blob_cache.iter_blobs(
            dialogue_reader, files, cache_key, _parse_blob
        )
    else:
        stream = _iter_uncached_voice_blobs(dialogue_reader, files, active_keys)

    for path, parsed_items in stream:
        if not parsed_items:
            continue
        stem = path.rsplit("/", 1)[-1].removesuffix(".json")
        for key, refs in parsed_items:
            if key in lut_matched:
                continue
            preferred_stem = lut.get(key)
            if preferred_stem is not None and stem == preferred_stem:
                result[key] = refs
                lut_matched.add(key)
            elif key not in result:
                result[key] = refs

    return result


def merge_voice_indexes(rel_voices: VoiceIndex, beta_voices: VoiceIndex | None) -> VoiceIndex:
    if beta_voices is None:
        return dict(rel_voices)
    return {**rel_voices, **beta_voices}


def overlay_beta_voices(
    rel_voices: VoiceIndex, beta_voices: VoiceIndex | None = None
) -> list[VoiceRefRow]:
    rows: list[VoiceRefRow] = []
    if beta_voices is None:
        for source_ns, dialog_node_id in sorted(rel_voices):
            for take_idx, ref in enumerate(rel_voices[(source_ns, dialog_node_id)]):
                rows.append(
                    VoiceRefRow(
                        source_ns=source_ns,
                        dialog_node_id=dialog_node_id,
                        take_idx=take_idx,
                        source_file=ref.source_file,
                        gender=ref.gender,
                        in_rel=True,
                        in_beta=False,
                    )
                )
        return rows

    effective_beta = merge_voice_indexes(rel_voices, beta_voices)
    for key in sorted(set(rel_voices) | set(effective_beta)):
        source_ns, dialog_node_id = key
        rel_refs = rel_voices.get(key, ())
        beta_refs = effective_beta.get(key, ())
        if rel_refs == beta_refs:
            for take_idx, ref in enumerate(rel_refs):
                rows.append(
                    VoiceRefRow(
                        source_ns=source_ns,
                        dialog_node_id=dialog_node_id,
                        take_idx=take_idx,
                        source_file=ref.source_file,
                        gender=ref.gender,
                        in_rel=True,
                        in_beta=True,
                    )
                )
            continue
        rel_set = set(rel_refs)
        beta_set = set(beta_refs)
        ordered = tuple(dict.fromkeys((*beta_refs, *rel_refs)))
        for take_idx, ref in enumerate(ordered):
            rows.append(
                VoiceRefRow(
                    source_ns=source_ns,
                    dialog_node_id=dialog_node_id,
                    take_idx=take_idx,
                    source_file=ref.source_file,
                    gender=ref.gender,
                    in_rel=ref in rel_set,
                    in_beta=ref in beta_set,
                )
            )
    return rows


def _extract_stem_token(stem: str) -> str:
    tokens = [tok for tok in stem.split("_") if tok]
    if not tokens:
        return ""
    idx = len(tokens) - 1
    while idx > 0 and _TAKE_SUFFIX_RE.match(tokens[idx]):
        idx -= 1
    if idx > 0 and tokens[idx].lower() == "modal":
        idx -= 1
    return tokens[idx]


def parse_voice_cue_token(source_file: str) -> tuple[str, str]:
    parts = [part for part in source_file.split("/") if part]
    if not parts:
        return ("", "")
    stem = parts[-1]
    if len(parts) == 1:
        return ("", _extract_stem_token(stem))
    if len(parts) == 2:
        voice_dir = parts[0]
        tokens = [tok for tok in stem.split("_") if tok]
        if len(tokens) >= 2 and tokens[0].lower() == "vo":
            return (voice_dir, tokens[1])
        return (voice_dir, stem)
    parent = parts[-2]
    parent_lower = parent.lower()
    if parent_lower == "vo_npc":
        return (parent, _extract_stem_token(stem))
    if parent_lower.startswith("npc_"):
        voice_dir = parts[-3] if parts[-3].lower() == "vo_npc" else parent
        return (voice_dir, _extract_stem_token(stem))
    if parent_lower == "vo_cs":
        return (parent, _extract_stem_token(stem))
    if parent_lower.startswith("vo_") and len(parent) > 3:
        return (parent, parent[3:])
    return (parent, _extract_stem_token(stem))


def extract_node_voice_cues(source_files: Sequence[str]) -> dict[tuple[str, str], str]:
    per_node: dict[tuple[str, str], str] = {}
    hero_keys: list[tuple[str, str]] = []
    heroine_keys: list[tuple[str, str]] = []
    dir_hero_keys: dict[str, list[tuple[str, str]]] = {}
    dir_heroine_keys: dict[str, list[tuple[str, str]]] = {}
    for source_file in source_files:
        token_key = parse_voice_cue_token(source_file)
        if token_key not in per_node or source_file < per_node[token_key]:
            per_node[token_key] = source_file
        dir_lower = token_key[0].lower()
        tok_lower = token_key[1].lower()
        if dir_lower == "vo_hero" and tok_lower == "hero":
            hero_keys.append(token_key)
        elif dir_lower == "vo_heroine" and tok_lower == "heroine":
            heroine_keys.append(token_key)
        elif tok_lower == "hero":
            dir_hero_keys.setdefault(dir_lower, []).append(token_key)
        elif tok_lower == "heroine":
            dir_heroine_keys.setdefault(dir_lower, []).append(token_key)
    if hero_keys and heroine_keys:
        merged_sample = min(per_node[k] for k in (*hero_keys, *heroine_keys))
        for key in set(hero_keys) | set(heroine_keys):
            per_node.pop(key, None)
        merged_key = (HERO_MERGED_VOICE_DIR, HERO_MERGED_VOICE_TOKEN)
        if merged_key not in per_node or merged_sample < per_node[merged_key]:
            per_node[merged_key] = merged_sample
    for dir_lower, h_keys in dir_hero_keys.items():
        he_keys = dir_heroine_keys.get(dir_lower)
        if not he_keys:
            continue
        combined = set(h_keys) | set(he_keys)
        merged_sample = min(per_node[k] for k in combined)
        canonical_dir = min(k[0] for k in combined)
        for key in combined:
            per_node.pop(key, None)
        merged_key = (canonical_dir, HERO_MERGED_VOICE_TOKEN)
        if merged_key not in per_node or merged_sample < per_node[merged_key]:
            per_node[merged_key] = merged_sample
    return per_node
