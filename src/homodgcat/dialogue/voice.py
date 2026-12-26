from __future__ import annotations

import operator
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from functools import lru_cache
from types import GenericAlias
from typing import TypeIs, cast

import msgspec

from homodgcat.core.types import UTF8_BOM_BYTES
from homodgcat.dialogue import extractors as ex
from homodgcat.dialogue import models as dm
from homodgcat.schemas import models as sm
from homodgcat.schemas.helpers import is_strict_dict_list, is_strict_int, list_binoutput_group_files
from homodgcat.sources.base import SnapshotReader

VOICE_NS_DIALOG = 0
VOICE_NS_REMINDER = 1
VOICE_GENDER_ANY = 0
VOICE_GENDER_FEMALE = 1
VOICE_GENDER_MALE = 2
VOICE_LUT_PATH = "BinOutput/Voice/Lut/Lut.json"
HERO_MERGED_VOICE_DIR = "VO_hero/heroine"
HERO_MERGED_VOICE_TOKEN = "hero/heroine"

_TRIGGER_TO_NS: dict[str, int] = {"Dialog": 0, "DungeonReminder": 1}
_VALID_GENDERS = frozenset({1, 2})
_ALLOWED_GENDERS = frozenset({0, 1, 2})
_AVATAR_GENDER: dict[str, int] = {"Switch_hero": 2, "Switch_heroine": 1}
_DOC_DECODER = msgspec.json.Decoder(dict[str, object])
_TAKE_SUFFIX_RE = re.compile(r"^(?:\d+[a-z]?|[a-z])$", re.IGNORECASE)
_GET_V_ENT = operator.attrgetter("t", "a", "s")
_GET_V_SRC = operator.attrgetter("f", "g", "a")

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
type VoiceIndex = dict[VoiceKey, tuple[VoiceRef, ...]]
type _VoiceKeys = tuple[str, str, str, str | None, str | None, str | None]
type _ParsedItems = tuple[tuple[VoiceKey, tuple[VoiceRef, ...]], ...]


def _is_wem_str(value: object) -> TypeIs[str]:
    return isinstance(value, str) and value.lower().endswith(".wem")


def _is_pos_int(value: object) -> TypeIs[int]:
    return is_strict_int(value) and value > 0


def _trig_ns(value: object) -> int | None:
    return _TRIGGER_TO_NS.get(value) if isinstance(value, str) else None


def _top_key(counts: Counter[str]) -> str | None:
    return min(counts, key=lambda k: (-counts[k], k)) if counts else None


def _active_keys(fm: sm.FieldMapping | None) -> _VoiceKeys | None:
    if fm is None or (e := fm.sources.get(sm.BINOUTPUT_VOICE_ITEMS_GROUP)) is None:
        return None
    g = e.fields.get
    tk, ak, sk = g("gameTrigger"), g("gameTriggerArgs"), g("sourceNames")
    if not (tk and ak and sk and (fk := g("sourceNames.sourceFileName"))):
        return None
    return (tk, ak, sk, fk, g("sourceNames.gender"), g("sourceNames.avatarName"))


def _build_refs(
    srcs: object, keys: tuple[str | None, str | None, str | None] | None = None
) -> tuple[VoiceRef, ...]:
    if not isinstance(srcs, list) or not srcs:
        return ()
    fk, gk, avk = keys if keys is not None else (None, None, None)
    refs: list[VoiceRef] = []
    for it in srcs:
        if keys is None:
            rf, rg, av = _GET_V_SRC(it)
        elif isinstance(it, dict):
            rf = it.get(fk) if fk else next((v for v in it.values() if _is_wem_str(v)), None)
            rg, av = (it.get(gk) if gk else None), (it.get(avk) if avk else None)
        else:
            continue
        if _is_wem_str(rf) and (sf := rf[:-4].replace("\\", "/")):
            av_g = _AVATAR_GENDER.get(av, 0) if isinstance(av, str) else 0
            refs.append(VoiceRef(sf, rg if type(rg) is int and rg in _VALID_GENDERS else av_g))
    return (refs[0],) if len(refs) == 1 else tuple(dict.fromkeys(refs))


def _infer_arg_key(entries: Sequence[Mapping[str, object]]) -> str | None:
    if any(_is_pos_int(e.get("gameTriggerArgs")) for e in entries):
        return "gameTriggerArgs"
    counts, uniqs = Counter[str](), dict[str, set[int]]()
    for e in entries:
        for k, v in e.items():
            if _is_pos_int(v):
                counts[k] += 1
                uniqs.setdefault(k, set()).add(v)
    if not counts:
        return None
    mv = {k: max(vs) for k, vs in uniqs.items()}
    pool = [k for k in counts if 100 <= mv[k] < 3_000_000_000] or [
        k for k in counts if mv[k] >= 100
    ]
    return min(pool or counts, key=lambda k: (-counts[k], -len(uniqs[k]), -mv[k], k))


def _infer_source_item_keys(
    ents: Sequence[Mapping[str, object]], sk: str
) -> tuple[str | None, str | None, str | None]:
    items = [
        it for e in ents if isinstance(rs := e.get(sk), list) for it in rs if isinstance(it, dict)
    ]
    if not items:
        return None, None, None
    file_c, av_c, iv, bad = Counter[str](), Counter[str](), dict[str, set[int]](), set[str]()
    for it in items:
        for k, v in it.items():
            if isinstance(v, str):
                if v.lower().endswith(".wem"):
                    file_c[k] += 1
                elif v.startswith("Switch_"):
                    av_c[k] += 1
                bad.add(k)
            elif is_strict_int(v):
                iv.setdefault(k, set()).add(v)
            elif v is not None:
                bad.add(k)
    fk, avk = _top_key(file_c), _top_key(av_c)
    if "gender" in iv and "gender" not in bad and iv["gender"] <= _ALLOWED_GENDERS:
        return fk, "gender", avk
    gpool = [
        (k, vs)
        for k, vs in sorted(iv.items())
        if k not in bad and vs <= _ALLOWED_GENDERS and (vs & _VALID_GENDERS)
    ]
    for k, vs in gpool:
        if 2 in vs or 0 in vs:
            return fk, k, avk
    for k, _ in gpool if avk is not None else ():
        if any(it.get(avk) == "Switch_heroine" and it.get(k) == 1 for it in items) and any(
            it.get(k) is None for it in items
        ):
            return fk, k, avk
    return fk, None, avk


@lru_cache(maxsize=16)
def _voice_doc_decoder(keys: _VoiceKeys) -> tuple[bytes, msgspec.json.Decoder[object]]:
    tk, ak, sk, fk, gk, avk = keys
    src_t = ex.compile_mapped_struct("_VSrc", (("f", fk), ("g", gk), ("a", avk)))
    ts = {"t": str | None, "s": GenericAlias(list, (src_t,)) | None}
    ent_t = ex.compile_mapped_struct("_VEnt", (("t", tk), ("a", ak), ("s", sk)), types=ts)
    return f'"{tk}"'.encode(), ex.make_json_decoder(GenericAlias(dict, (str, ent_t)))


def _parse_voice_blob(raw: bytes, active_keys: _VoiceKeys | None) -> _ParsedItems:
    body = raw.removeprefix(UTF8_BOM_BYTES)
    if active_keys is not None and (info := _voice_doc_decoder(active_keys))[0] in body:
        try:
            tout: VoiceIndex = {}
            for ent in cast("dict[str, object]", info[1].decode(body)).values():
                tv, av, srcs = _GET_V_ENT(ent)
                if tv is None:
                    break
                ns = _trig_ns(tv)
                if ns is not None and _is_pos_int(av) and (refs := _build_refs(srcs)):
                    tout.setdefault((ns, av), refs)
            else:
                return tuple(tout.items())
        except msgspec.ValidationError:
            pass
        except msgspec.DecodeError:
            return ()
    try:
        decoded = _DOC_DECODER.decode(body)
    except msgspec.DecodeError:
        return ()
    ents = [cast("dict[str, object]", e) for e in decoded.values() if isinstance(e, dict)]
    batches: list[tuple[Sequence[dict[str, object]], _VoiceKeys]] = []
    if active_keys is not None:
        tk0 = active_keys[0]
        batches.append(([e for e in ents if isinstance(e.get(tk0), str)], active_keys))
        fb = [e for e in ents if not isinstance(e.get(tk0), str)]
    else:
        fb = ents
    clusters: dict[tuple[str, str], list[dict[str, object]]] = {}
    for e in fb:
        if not (tk := next((k for k, v in e.items() if _trig_ns(v) is not None), None)):
            continue
        if sk := next(
            (
                k
                for k, v in e.items()
                if is_strict_dict_list(v) and any(_is_wem_str(x) for d in v for x in d.values())
            ),
            None,
        ):
            clusters.setdefault((tk, sk), []).append(e)
    for (tk, sk), cs in clusters.items():
        if (ak := _infer_arg_key(cs)) is not None:
            batches.append((cs, (tk, ak, sk, *_infer_source_item_keys(cs, sk))))
    out: VoiceIndex = {}
    for entries, (tk, ak, sk, fk, gk, avk) in batches:
        for e in entries:
            ns, av = _trig_ns(e.get(tk)), e.get(ak)
            if (
                ns is not None
                and _is_pos_int(av)
                and (refs := _build_refs(e.get(sk), (fk, gk, avk)))
            ):
                out.setdefault((ns, av), refs)
    return tuple(out.items())


def extract_voice_lut(
    dialogue_reader: SnapshotReader,
    item_stems: frozenset[str],
    field_mapping: sm.FieldMapping | None = None,
) -> dict[VoiceKey, str]:
    try:
        raw = dialogue_reader.read_bytes(VOICE_LUT_PATH).removeprefix(UTF8_BOM_BYTES)
        decoded = _DOC_DECODER.decode(raw)
    except FileNotFoundError, msgspec.DecodeError:
        return {}
    if not (entries := [v for v in decoded.values() if isinstance(v, dict)]):
        return {}
    trig_c, stem_hits, int_c = Counter[str](), Counter[str](), Counter[str]()
    for e in entries:
        for k, v in e.items():
            if _trig_ns(v) is not None:
                trig_c[k] += 1
            elif _is_pos_int(v):
                int_c[k] += 1
                if str(v) in item_stems:
                    stem_hits[k] += 1
    if not (trig_k := _top_key(trig_c)) or len(int_c) < 2:
        return {}
    ak = ks[1] if (ks := _active_keys(field_mapping)) is not None else None
    r = stem_hits.most_common(2)
    if r and (len(r) == 1 or r[0][1] > r[1][1]):
        fid_k = r[0][0]
    elif "fileID" in int_c:
        fid_k = "fileID"
    elif ak and len(others := [k for k in int_c if k != ak]) == 1:
        fid_k = others[0]
    else:
        return {}
    rem = [k for k in int_c if k != fid_k]
    arg_k = next(
        (k for k in (ak, "gameTriggerArgs") if k and k in rem),
        min(rem, key=lambda k: (-int_c[k], k)),
    )
    lut: dict[VoiceKey, str] = {}
    for e in entries:
        ns, av, fv = _trig_ns(e.get(trig_k)), e.get(arg_k), e.get(fid_k)
        if ns is not None and _is_pos_int(av) and _is_pos_int(fv):
            lut.setdefault((ns, av), str(fv))
    return lut


def extract_voice_index(
    dialogue_reader: SnapshotReader,
    field_mapping: sm.FieldMapping | None = None,
    *,
    blob_cache: ex.DialogueBlobCache | None = None,
) -> VoiceIndex:
    if not (files := list_binoutput_group_files(dialogue_reader, sm.BINOUTPUT_VOICE_ITEMS_GROUP)):
        return {}
    stems = frozenset(p.rsplit("/", 1)[-1].removesuffix(".json") for p in files)
    lut = extract_voice_lut(dialogue_reader, stems, field_mapping)
    ak, cache = _active_keys(field_mapping), blob_cache or ex.DialogueBlobCache()
    res: VoiceIndex = {}
    matched: set[VoiceKey] = set()
    for path, items in cache.iter_blobs(
        dialogue_reader, files, ("voice_items", ak), lambda _p, b: (_parse_voice_blob(b, ak), True)
    ):
        stem = path.rsplit("/", 1)[-1].removesuffix(".json")
        for key, refs in items:
            if key not in matched and ((hit := lut.get(key) == stem) or key not in res):
                res[key] = refs
                if hit:
                    matched.add(key)
    return res


def merge_voice_indexes(rel_voices: VoiceIndex, beta_voices: VoiceIndex | None) -> VoiceIndex:
    return dict(rel_voices) if beta_voices is None else {**rel_voices, **beta_voices}


def overlay_beta_voices(
    rel_voices: VoiceIndex, beta_voices: VoiceIndex | None = None
) -> list[VoiceRefRow]:
    eff = None if beta_voices is None else merge_voice_indexes(rel_voices, beta_voices)
    rows: list[VoiceRefRow] = []
    for ns, nid in sorted(rel_voices if eff is None else (rel_voices.keys() | eff.keys())):
        r = rel_voices.get((ns, nid), ())
        b = () if eff is None else eff.get((ns, nid), ())
        ordered = r if eff is None or r == b else tuple(dict.fromkeys((*b, *r)))
        rs, bs = set(r), set(b)
        rows.extend(
            VoiceRefRow(ns, nid, i, x.source_file, x.gender, x in rs, x in bs)
            for i, x in enumerate(ordered)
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
    if len(parts) == 2:
        toks = [t for t in stem.split("_") if t]
        return (parts[0], toks[1] if len(toks) >= 2 and toks[0].lower() == "vo" else stem)
    if len(parts) == 1:
        return ("", _extract_stem_token(stem))
    parent, pl = parts[-2], parts[-2].lower()
    if pl.startswith("vo_") and len(parent) > 3 and pl not in {"vo_npc", "vo_cs"}:
        return (parent, parent[3:])
    d = parts[-3] if pl.startswith("npc_") and parts[-3].lower() == "vo_npc" else parent
    return (d, _extract_stem_token(stem))


def extract_node_voice_cues(source_files: Sequence[str]) -> dict[tuple[str, str], str]:
    per_node: dict[tuple[str, str], str] = {}
    pairs: dict[str, tuple[set[tuple[str, str]], set[tuple[str, str]]]] = {}
    for sf in source_files:
        tk = parse_voice_cue_token(sf)
        per_node[tk] = min(per_node[tk], sf) if tk in per_node else sf
        dl, tl = tk[0].lower(), tk[1].lower()
        if tl in ("hero", "heroine"):
            g = "/" if dl == f"vo_{tl}" else dl
            pairs.setdefault(g, (set(), set()))[tl == "heroine"].add(tk)
    for gk, (hk, hek) in pairs.items():
        if hk and hek:
            comb = hk | hek
            sample = min(per_node.pop(k) for k in comb)
            tdir = HERO_MERGED_VOICE_DIR if gk == "/" else min(k[0] for k in comb)
            mk = (tdir, HERO_MERGED_VOICE_TOKEN)
            per_node[mk] = min(per_node[mk], sample) if mk in per_node else sample
    return per_node
