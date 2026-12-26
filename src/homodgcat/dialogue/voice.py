from __future__ import annotations

import operator
import re
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from functools import lru_cache
from types import GenericAlias
from typing import Final, cast

import msgspec

from homodgcat.core.types import UTF8_BOM_BYTES
from homodgcat.dialogue import models as dm
from homodgcat.dialogue.extractors import DialogueBlobCache, iter_chunked_blobs
from homodgcat.schemas import models as sm
from homodgcat.schemas.helpers import is_strict_dict_list, is_strict_int, list_binoutput_group_files
from homodgcat.sources.base import SnapshotReader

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
_ALLOWED_GENDERS: Final[frozenset[int]] = frozenset(
    {VOICE_GENDER_ANY, VOICE_GENDER_FEMALE, VOICE_GENDER_MALE}
)
_AVATAR_GENDER: Final[dict[str, int]] = {
    "Switch_hero": VOICE_GENDER_MALE,
    "Switch_heroine": VOICE_GENDER_FEMALE,
}
_MAX_PLAUSIBLE_TRIGGER_ARG: Final[int] = 3_000_000_000
_DOC_DECODER = msgspec.json.Decoder(dict[str, object])
_TAKE_SUFFIX_RE = re.compile(r"^(?:\d+[a-z]?|[a-z])$", re.IGNORECASE)

VoiceRef = dm.DialogueVoiceRefRecord


class VoiceRefRow(msgspec.Struct, frozen=True, gc=False):
    source_ns: int
    dialog_node_id: int
    take_idx: int
    source_file: str
    gender: int
    in_rel: bool
    in_beta: bool


type VoiceKey = tuple[int, int]
type VoiceIndex = dict[VoiceKey, tuple[dm.DialogueVoiceRefRecord, ...]]
type _VoiceSchemaKeys = tuple[str, str, str, str | None, str | None, str | None]
type _ParsedVoiceItems = tuple[tuple[VoiceKey, tuple[dm.DialogueVoiceRefRecord, ...]], ...]


def _is_wem_str(value: object) -> bool:
    return isinstance(value, str) and value.lower().endswith(".wem")


def _active_voice_schema_keys(fm: sm.FieldMapping | None) -> _VoiceSchemaKeys | None:
    if fm is None or (entry := fm.sources.get(sm.BINOUTPUT_VOICE_ITEMS_GROUP)) is None:
        return None
    f = entry.fields
    trig, arg, srcs, fk = (
        f.get(k)
        for k in ("gameTrigger", "gameTriggerArgs", "sourceNames", "sourceNames.sourceFileName")
    )
    return (
        (trig, arg, srcs, fk, f.get("sourceNames.gender"), f.get("sourceNames.avatarName"))
        if trig and arg and srcs and fk
        else None
    )


def _normalize_voice_ref(
    raw_file: object, raw_gender: object, avatar_val: object
) -> dm.DialogueVoiceRefRecord | None:
    if not _is_wem_str(raw_file):
        return None
    assert isinstance(raw_file, str)
    if not (sf := raw_file[:-4].replace("\\", "/")):
        return None
    gender = (
        raw_gender
        if type(raw_gender) is int and raw_gender in _VALID_GENDERS
        else _AVATAR_GENDER.get(avatar_val, VOICE_GENDER_ANY)
        if isinstance(avatar_val, str)
        else VOICE_GENDER_ANY
    )
    return dm.DialogueVoiceRefRecord(sf, gender)


def _extract_dict_refs(
    raw_sources: object, fk: str | None, gk: str | None, avk: str | None
) -> tuple[dm.DialogueVoiceRefRecord, ...]:
    if not isinstance(raw_sources, list) or not raw_sources:
        return ()
    refs: list[dm.DialogueVoiceRefRecord] = []
    for it in raw_sources:
        if not isinstance(it, dict):
            continue
        rf = (
            it.get(fk) if fk is not None else next((v for v in it.values() if _is_wem_str(v)), None)
        )
        rg = it.get(gk) if gk is not None else None
        av = it.get(avk) if avk is not None else None
        if (ref := _normalize_voice_ref(rf, rg, av)) is not None:
            refs.append(ref)
    return (refs[0],) if len(refs) == 1 else tuple(dict.fromkeys(refs))


def _infer_arg_key(entries: Sequence[Mapping[str, object]]) -> str | None:
    if any(is_strict_int(v := e.get("gameTriggerArgs")) and v > 0 for e in entries):
        return "gameTriggerArgs"
    counts, uniques, max_v = Counter[str](), dict[str, set[int]](), dict[str, int]()
    for e in entries:
        for k, v in e.items():
            if is_strict_int(v) and v > 0:
                counts[k] += 1
                uniques.setdefault(k, set()).add(v)
                max_v[k] = max(max_v.get(k, 0), v)
    if not counts:
        return None
    pool = (
        [k for k in counts if 100 <= max_v[k] < _MAX_PLAUSIBLE_TRIGGER_ARG]
        or [k for k in counts if max_v[k] >= 100]
        or list(counts)
    )
    return min(pool, key=lambda k: (-counts[k], -len(uniques[k]), -max_v[k], k))


def _infer_source_item_keys(
    entries: Sequence[Mapping[str, object]], sources_key: str
) -> tuple[str | None, str | None, str | None]:
    if not (
        items := [
            it
            for e in entries
            if isinstance(rs := e.get(sources_key), list)
            for it in rs
            if isinstance(it, dict)
        ]
    ):
        return None, None, None
    file_c, av_c = Counter[str](), Counter[str]()
    int_vals, non_int = dict[str, set[int]](), set[str]()
    for it in items:
        for k, v in it.items():
            if isinstance(v, str):
                if v.lower().endswith(".wem"):
                    file_c[k] += 1
                elif v.startswith("Switch_"):
                    av_c[k] += 1
                if k in int_vals:
                    non_int.add(k)
            elif is_strict_int(v):
                int_vals.setdefault(k, set()).add(v)
            elif v is not None:
                non_int.add(k)
    fk = min(file_c, key=lambda k: (-file_c[k], k)) if file_c else None
    avk = min(av_c, key=lambda k: (-av_c[k], k)) if av_c else None
    if "gender" in int_vals and "gender" not in non_int and int_vals["gender"] <= _ALLOWED_GENDERS:
        return fk, "gender", avk
    gpool = [
        (k, vs)
        for k, vs in sorted(int_vals.items())
        if k not in non_int and vs <= _ALLOWED_GENDERS and (vs & _VALID_GENDERS)
    ]
    if pref := [k for k, vs in gpool if VOICE_GENDER_MALE in vs or 0 in vs]:
        return fk, pref[0], avk
    if avk is not None:
        for k, _ in gpool:
            if any(
                it.get(avk) == "Switch_heroine" and it.get(k) == VOICE_GENDER_FEMALE for it in items
            ) and any(it.get(k) is None for it in items):
                return fk, k, avk
    return fk, None, avk


_GET_V_ENT = operator.attrgetter("t", "a", "s")
_GET_V_SRC = operator.attrgetter("f", "g", "a")


@lru_cache(maxsize=16)
def _voice_doc_decoder(keys: _VoiceSchemaKeys) -> tuple[bytes, msgspec.json.Decoder[object]]:
    tk, ak, sk, fk, gk, avk = keys
    sf, sns, used = list[tuple[str, object, object]](), dict[str, object](), set[str]()
    for a, k in (("f", fk), ("g", gk), ("a", avk)):
        if k and k not in used:
            used.add(k)
            sf.append((a, object, msgspec.field(name=k, default=None)))
        else:
            sns[a] = None
    src_t = msgspec.defstruct("_VSrc", sf, namespace=sns or None, frozen=True, gc=False)
    ent_t = msgspec.defstruct(
        "_VEnt",
        [
            ("t", str | None, msgspec.field(name=tk, default=None)),
            ("a", object, msgspec.field(name=ak, default=None)),
            ("s", GenericAlias(list, (src_t,)) | None, msgspec.field(name=sk, default=None)),
        ],
        frozen=True,
        gc=False,
    )
    dec_ctor = cast("Callable[[object], msgspec.json.Decoder[object]]", msgspec.json.Decoder)
    return f'"{tk}"'.encode(), dec_ctor(GenericAlias(dict, (str, ent_t)))


def _parse_voice_file_blob(raw: bytes, active_keys: _VoiceSchemaKeys | None) -> _ParsedVoiceItems:
    body = raw.removeprefix(UTF8_BOM_BYTES)
    if active_keys is not None:
        trig_b, tdec = _voice_doc_decoder(active_keys)
        if trig_b in body:
            try:
                tdoc = cast("dict[str, object]", tdec.decode(body))
                tout: dict[VoiceKey, tuple[dm.DialogueVoiceRefRecord, ...]] = {}
                ok = True
                for ent in tdoc.values():
                    tv, av, srcs = _GET_V_ENT(ent)
                    if tv is None:
                        ok = False
                        break
                    if (
                        (ns := _TRIGGER_TO_NS.get(tv)) is not None
                        and is_strict_int(av)
                        and av > 0
                        and srcs
                    ):
                        refs = [
                            ref
                            for it in srcs
                            if (ref := _normalize_voice_ref(*_GET_V_SRC(it))) is not None
                        ]
                        if refs:
                            tout.setdefault(
                                (ns, av),
                                (refs[0],) if len(refs) == 1 else tuple(dict.fromkeys(refs)),
                            )
                if ok:
                    return tuple(tout.items())
            except msgspec.ValidationError:
                pass
            except msgspec.DecodeError:
                return ()
    try:
        decoded = _DOC_DECODER.decode(body)
    except msgspec.DecodeError:
        return ()
    out, fb_entries = (
        dict[VoiceKey, tuple[dm.DialogueVoiceRefRecord, ...]](),
        list[dict[str, object]](),
    )

    def ingest(
        entries: Sequence[dict[str, object]], keys: _VoiceSchemaKeys, *, collect: bool = False
    ) -> None:
        tk, ak, sk, fk, gk, avk = keys
        for e in entries:
            if not isinstance(tv := e.get(tk), str):
                if collect:
                    fb_entries.append(e)
            elif (
                (ns := _TRIGGER_TO_NS.get(tv)) is not None
                and is_strict_int(av := e.get(ak))
                and av > 0
                and (refs := _extract_dict_refs(e.get(sk), fk, gk, avk))
            ):
                out.setdefault((ns, av), refs)

    dict_entries = [cast("dict[str, object]", e) for e in decoded.values() if isinstance(e, dict)]
    if active_keys is not None:
        ingest(dict_entries, active_keys, collect=True)
    else:
        fb_entries = dict_entries
    if fb_entries:
        clusters: dict[tuple[str, str], list[dict[str, object]]] = {}
        for e in fb_entries:
            tk = next((k for k, v in e.items() if isinstance(v, str) and v in _TRIGGER_TO_NS), None)
            sk = next(
                (
                    k
                    for k, v in e.items()
                    if is_strict_dict_list(v)
                    and v
                    and any(_is_wem_str(fv) for it in v for fv in it.values())
                ),
                None,
            )
            if tk is not None and sk is not None:
                clusters.setdefault((tk, sk), []).append(e)
        for (tk, sk), centries in clusters.items():
            if (ak := _infer_arg_key(centries)) is not None:
                ingest(centries, (tk, ak, sk, *_infer_source_item_keys(centries, sk)))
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
    if not (entries := [v for v in decoded.values() if isinstance(v, dict)]):
        return {}
    trig_c, stem_hits, int_c = Counter[str](), Counter[str](), Counter[str]()
    for e in entries:
        for k, v in e.items():
            if isinstance(v, str) and v in _TRIGGER_TO_NS:
                trig_c[k] += 1
            elif is_strict_int(v) and v > 0:
                int_c[k] += 1
                if str(v) in item_stems:
                    stem_hits[k] += 1
    if not trig_c or len(int_c) < 2:
        return {}
    trig_k = min(trig_c, key=lambda k: (-trig_c[k], k))
    active_arg_k = ak[1] if (ak := _active_voice_schema_keys(field_mapping)) is not None else None
    file_id_k: str | None = None
    if stem_hits:
        ranked = sorted(stem_hits.items(), key=lambda it: (-it[1], it[0]))
        if len(ranked) == 1 or ranked[0][1] > ranked[1][1]:
            file_id_k = ranked[0][0]
    if file_id_k is None:
        if "fileID" in int_c:
            file_id_k = "fileID"
        elif (
            active_arg_k is not None and len(others := [k for k in int_c if k != active_arg_k]) == 1
        ):
            file_id_k = others[0]
        else:
            return {}
    rem = [k for k in int_c if k != file_id_k]
    arg_k = (
        active_arg_k
        if active_arg_k in rem
        else "gameTriggerArgs"
        if "gameTriggerArgs" in rem
        else min(rem, key=lambda k: (-int_c[k], k))
        if rem
        else None
    )
    if arg_k is None:
        return {}
    lut: dict[VoiceKey, str] = {}
    for e in entries:
        tv, av, fv = e.get(trig_k), e.get(arg_k), e.get(file_id_k)
        if (
            isinstance(tv, str)
            and (ns := _TRIGGER_TO_NS.get(tv)) is not None
            and is_strict_int(av)
            and av > 0
            and is_strict_int(fv)
            and fv > 0
        ):
            lut.setdefault((ns, av), str(fv))
    return lut


def extract_voice_index(
    dialogue_reader: SnapshotReader,
    field_mapping: sm.FieldMapping | None = None,
    *,
    blob_cache: DialogueBlobCache | None = None,
) -> VoiceIndex:
    if not (files := list_binoutput_group_files(dialogue_reader, sm.BINOUTPUT_VOICE_ITEMS_GROUP)):
        return {}
    stems = frozenset(p.rsplit("/", 1)[-1].removesuffix(".json") for p in files)
    lut, akeys = (
        extract_voice_lut(dialogue_reader, stems, field_mapping),
        _active_voice_schema_keys(field_mapping),
    )
    stream: Iterator[tuple[str, _ParsedVoiceItems]] = (
        blob_cache.iter_blobs(
            dialogue_reader,
            files,
            ("voice_items", akeys),
            lambda _p, raw: (_parse_voice_file_blob(raw, akeys), True),
        )
        if blob_cache is not None
        else (
            (p, _parse_voice_file_blob(raw, akeys))
            for p, raw in iter_chunked_blobs(dialogue_reader, files)
        )
    )
    result, lut_matched = dict[VoiceKey, tuple[dm.DialogueVoiceRefRecord, ...]](), set[VoiceKey]()
    for path, items in stream:
        if not items:
            continue
        stem = path.rsplit("/", 1)[-1].removesuffix(".json")
        for key, refs in items:
            if key in lut_matched:
                continue
            if lut.get(key) == stem:
                result[key] = refs
                lut_matched.add(key)
            elif key not in result:
                result[key] = refs
    return result


def merge_voice_indexes(rel_voices: VoiceIndex, beta_voices: VoiceIndex | None) -> VoiceIndex:
    return dict(rel_voices) if beta_voices is None else {**rel_voices, **beta_voices}


def overlay_beta_voices(
    rel_voices: VoiceIndex, beta_voices: VoiceIndex | None = None
) -> list[VoiceRefRow]:
    eff = None if beta_voices is None else merge_voice_indexes(rel_voices, beta_voices)
    rows: list[VoiceRefRow] = []
    for ns, nid in sorted(rel_voices if eff is None else (rel_voices.keys() | eff.keys())):
        r_refs, b_refs = (
            rel_voices.get((ns, nid), ()),
            () if eff is None else eff.get((ns, nid), ()),
        )
        ordered = (
            r_refs if eff is None or r_refs == b_refs else tuple(dict.fromkeys((*b_refs, *r_refs)))
        )
        r_set, b_set = set(r_refs), set(b_refs)
        rows.extend(
            VoiceRefRow(ns, nid, i, r.source_file, r.gender, r in r_set, r in b_set)
            for i, r in enumerate(ordered)
        )
    return rows


def _extract_stem_token(stem: str) -> str:
    if not (toks := [t for t in stem.split("_") if t]):
        return ""
    idx = len(toks) - 1
    while idx > 0 and _TAKE_SUFFIX_RE.match(toks[idx]):
        idx -= 1
    return toks[idx - 1] if idx > 0 and toks[idx].lower() == "modal" else toks[idx]


def parse_voice_cue_token(source_file: str) -> tuple[str, str]:
    if not (parts := [p for p in source_file.split("/") if p]):
        return ("", "")
    stem = parts[-1]
    if len(parts) == 1:
        return ("", _extract_stem_token(stem))
    if len(parts) == 2:
        toks = [t for t in stem.split("_") if t]
        return (parts[0], toks[1] if len(toks) >= 2 and toks[0].lower() == "vo" else stem)
    parent, pl = parts[-2], parts[-2].lower()
    if pl in {"vo_npc", "vo_cs"}:
        return (parent, _extract_stem_token(stem))
    if pl.startswith("npc_"):
        return (parts[-3] if parts[-3].lower() == "vo_npc" else parent, _extract_stem_token(stem))
    return (
        (parent, parent[3:])
        if pl.startswith("vo_") and len(parent) > 3
        else (parent, _extract_stem_token(stem))
    )


def extract_node_voice_cues(source_files: Sequence[str]) -> dict[tuple[str, str], str]:
    per_node: dict[tuple[str, str], str] = {}
    hero_k, heroine_k = list[tuple[str, str]](), list[tuple[str, str]]()
    dir_h, dir_he = dict[str, list[tuple[str, str]]](), dict[str, list[tuple[str, str]]]()
    for sf in source_files:
        tk = parse_voice_cue_token(sf)
        if tk not in per_node or sf < per_node[tk]:
            per_node[tk] = sf
        dl, tl = tk[0].lower(), tk[1].lower()
        if dl == "vo_hero" and tl == "hero":
            hero_k.append(tk)
        elif dl == "vo_heroine" and tl == "heroine":
            heroine_k.append(tk)
        elif tl == "hero":
            dir_h.setdefault(dl, []).append(tk)
        elif tl == "heroine":
            dir_he.setdefault(dl, []).append(tk)

    def merge_pair(comb: set[tuple[str, str]], target_dir: str) -> None:
        sample = min(per_node[k] for k in comb)
        for k in comb:
            per_node.pop(k, None)
        mk = (target_dir, HERO_MERGED_VOICE_TOKEN)
        if mk not in per_node or sample < per_node[mk]:
            per_node[mk] = sample

    if hero_k and heroine_k:
        merge_pair({*hero_k, *heroine_k}, HERO_MERGED_VOICE_DIR)
    for dl, hk in dir_h.items():
        if hek := dir_he.get(dl):
            comb = {*hk, *hek}
            merge_pair(comb, min(k[0] for k in comb))
    return per_node
