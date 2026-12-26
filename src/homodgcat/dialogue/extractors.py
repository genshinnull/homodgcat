from __future__ import annotations

import fnmatch
import logging
import operator
from collections.abc import Callable, Iterator, Mapping, Sequence
from functools import lru_cache
from types import GenericAlias
from typing import Protocol, cast, runtime_checkable

import msgspec

from homodgcat.core.types import UTF8_BOM_BYTES, decode_json_bytes, decode_json_rows, is_ascii_int
from homodgcat.dialogue import models as dm
from homodgcat.schemas import models as sm
from homodgcat.schemas.helpers import (
    is_active_binoutput_doc,
    is_strict_dict_list,
    is_strict_dict_list_list,
    list_binoutput_group_files,
)
from homodgcat.sources.base import SnapshotReader, read_bytes_batch
from homodgcat.text.metadata import extract_localization_subtitle_map

logger = logging.getLogger(__name__)

_BINOUTPUT_CHUNK_SIZE = 512
_ANECDOTE_COND_TYPE = "QUEST_COND_ANECDOTE_STATE_EQUALS"
_CODEX_GENDER_ITEM_TYPE = "SingleDialogGender"
_CODEX_PLAYER_TEXT_TYPE = "SpeakerPlayer"
_IGNORED_QUEST_TAGS = frozenset({"MAINQUEST_TAG_ANECDOTE"})
_STORY_NARRATOR_NPC = "STORY_NARRATOR_TYPE_NPC"
_STORY_BOUNDARY_EFFECTORS = frozenset({"ACT_BOUNDARY_EFFECTOR_CANCEL", "ACT_BOUNDARY_EFFECTOR_END"})
_IA_BRANCH_TYPES = frozenset({"CONDITION_JUMP_GROUP", "RANDOM_JUMP_GROUP"})
_IA_DIALOG_TYPES = frozenset({"DIALOG", "DIALOG_CLEAR"})
_IA_OTHER_DIALOG_TYPES = frozenset({"BLACK_SCREEN", "SIMPLE_BLACK_SCREEN", "SPEECH_BUBBLE"})
_IA_RELEVANT_TYPES = _IA_BRANCH_TYPES.union(
    _IA_DIALOG_TYPES, _IA_OTHER_DIALOG_TYPES, ("DIALOG_SELECT", "CUTSCENE")
)
_TALK_LINK_KEYS = (
    "id initDialog npcId nextTalks beginCond "
    "beginCond.type beginCond.param beginCondComb performCfg"
)
_SKIP_NON_ORD_FIELDS = frozenset(
    {"cutscenes", "inactive_coop_talk_ids", "inactive_coop_talk_paths"}
)
_GROUP_LINK_ATTRS = (
    "activity_group_links",
    "gadget_group_links",
    "storyboard_group_links",
    "npc_group_links",
    "blossom_group_links",
    "furniture_group_links",
    "scenery_group_links",
)

type _SourceMappingKey = tuple[tuple[tuple[str, str], ...], tuple[str, ...]]
type _TalkPayload = tuple[int, str | None, tuple[dm.RawDialogNode, ...]]
type CutsceneConfig = tuple[tuple[int, ...], tuple[str, ...]]
type _ParsedStoryBlob = tuple[int, tuple[tuple[int, int, int], ...], tuple[tuple[int, int], ...]]
type _TalkBlobResult = _TalkPayload | _RejectedTalk | None


class _RejectedTalk(msgspec.Struct, frozen=True, gc=False):
    talk_id: int | None = None


class _BinCtx(msgspec.Struct, frozen=True, gc=False):
    reader: SnapshotReader
    mapping: sm.FieldMapping
    version: str
    cache: DialogueBlobCache


@runtime_checkable
class _OidSnapshotReader(Protocol):
    def blob_oid(self, path: str) -> str | None: ...


class RawNonOrdinaryBinOutput(msgspec.Struct, frozen=True, omit_defaults=True):
    coop_talks: tuple[dm.RawTalk, ...]
    quest_binoutputs: dict[int, dm.RawQuestBinOutput]
    codex_quests: dict[int, dm.RawCodexQuest] = msgspec.field(default_factory=dict)
    story_quest_data: dict[int, dm.RawStoryQuestData] = msgspec.field(default_factory=dict)
    cutscenes: dict[int, CutsceneConfig] = msgspec.field(default_factory=dict)
    global_dialog_nodes: tuple[dm.RawDialogNode, ...] = ()
    activity_group_links: tuple[dm.RawTalkLink, ...] = ()
    gadget_group_links: tuple[dm.RawTalkLink, ...] = ()
    storyboard_group_links: tuple[dm.RawTalkLink, ...] = ()
    npc_group_links: tuple[dm.RawTalkLink, ...] = ()
    blossom_group_links: tuple[dm.RawTalkLink, ...] = ()
    furniture_group_links: tuple[dm.RawTalkLink, ...] = ()
    scenery_group_links: tuple[dm.RawTalkLink, ...] = ()
    inactive_coop_talk_ids: tuple[int, ...] = ()
    inactive_coop_talk_paths: tuple[str, ...] = ()


def iter_chunked_blobs(reader: SnapshotReader, paths: Sequence[str]) -> Iterator[tuple[str, bytes]]:
    for off in range(0, len(paths), _BINOUTPUT_CHUNK_SIZE):
        chunk = paths[off : off + _BINOUTPUT_CHUNK_SIZE]
        yield from zip(chunk, read_bytes_batch(reader, chunk), strict=True)


class DialogueBlobCache:
    __slots__ = ("_buckets", "ordinary_talks")

    def __init__(self) -> None:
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
        if oid is not None and (hit := self.bucket(cache_key).get(oid)) is not None:
            return cast("T", hit)
        val = load_fn()
        if oid is not None and val is not None:
            self.bucket(cache_key)[oid] = val
        return val

    def iter_blobs[T](
        self,
        reader: SnapshotReader,
        paths: Sequence[str],
        cache_key: object,
        parse_blob: Callable[[str, bytes], tuple[T, bool]],
        *,
        ordinary_key: _SourceMappingKey | None = None,
    ) -> Iterator[tuple[str, T]]:
        if not paths:
            return
        if not isinstance(reader, _OidSnapshotReader):
            for p, raw in iter_chunked_blobs(reader, paths):
                yield p, parse_blob(p, raw)[0]
            return
        target: dict[str, T] = (
            cast("dict[str, T]", self.ordinary_talks.setdefault(ordinary_key, {}))
            if ordinary_key is not None
            else self.bucket(cache_key)
        )
        poids = [reader.blob_oid(p) for p in paths]
        to_read, sched, uncached = list[tuple[str, str | None]](), set[str](), dict[str, T]()
        for p, oid in zip(paths, poids, strict=True):
            if oid is None or (oid not in target and oid not in sched):
                if oid is not None:
                    sched.add(oid)
                to_read.append((p, oid))
        for off in range(0, len(to_read), _BINOUTPUT_CHUNK_SIZE):
            pairs = to_read[off : off + _BINOUTPUT_CHUNK_SIZE]
            for (p, oid), raw in zip(
                pairs, read_bytes_batch(reader, [x for x, _ in pairs]), strict=True
            ):
                parsed, ok = parse_blob(p, raw)
                if oid is not None and ok:
                    target[oid] = parsed
                else:
                    uncached[p] = parsed
        for p, oid in zip(paths, poids, strict=True):
            if oid is not None and oid in target:
                yield p, target[oid]
            else:
                yield p, uncached[p] if p in uncached else parse_blob(p, reader.read_bytes(p))[0]


def _i(v: object) -> int | None:
    return v if type(v) is int else None


def _nz(v: object) -> int | None:
    return v if type(v) is int and v != 0 else None


def _s(v: object) -> str | None:
    return v if isinstance(v, str) and v else None


def _ints(v: object) -> tuple[int, ...]:
    return tuple(x for x in v if type(x) is int) if isinstance(v, list) and v else ()


def _pints(v: object) -> tuple[int, ...]:
    xs = _ints(v)
    if len(xs) <= 1:
        return xs if xs and xs[0] > 0 else ()
    return tuple(dict.fromkeys(x for x in xs if x > 0))


def _strs(v: object) -> tuple[str, ...]:
    if not isinstance(v, list) or not v:
        return ()
    return tuple(x if isinstance(x, str) else str(x) if type(x) is int else "" for x in v)


def _g(d: Mapping[str, object], k: str | None) -> object:
    return d.get(k) if k is not None else None


def _fget(f: Mapping[str, str], keys: str, pfx: str = "") -> list[str | None]:
    return [f.get(f"{pfx}{k}") for k in keys.split()]


_COERCERS: dict[str, Callable[[object], object]] = {
    "i": _i,
    "i0": lambda v: v if type(v) is int else 0,
    "nz": _nz,
    "s": _s,
    "tag": lambda v: s if (s := _s(v)) and s not in _IGNORED_QUEST_TAGS else None,
    "b": lambda v: v is True,
    "it": _ints,
    "pi": _pints,
}


def _sm_key(entry: sm.SourceFieldMapping) -> _SourceMappingKey:
    return (tuple(sorted(entry.fields.items())), entry.required_element_keys)


def _iter_active_docs[T](
    ctx: _BinCtx,
    group: str,
    build: Callable[[dict[str, object], Mapping[str, str], str], tuple[T, bool]],
    empty: T,
    *,
    tag: object = None,
    check_active: bool = True,
    paths: Sequence[str] | None = None,
) -> Iterator[tuple[str, T]]:
    if (entry := ctx.mapping.sources.get(group)) is None:
        return iter(())
    fields, req = entry.fields, entry.required_element_keys

    def parse(path: str, raw: bytes) -> tuple[T, bool]:
        if (doc := decode_json_bytes(raw, context=path, version_label=ctx.version)) is None:
            return empty, False
        if not isinstance(doc, dict) or (
            check_active
            and not is_active_binoutput_doc(doc, group, fields, required_element_keys=req)
        ):
            return empty, True
        return build(doc, fields, path)

    target = list(paths) if paths is not None else list_binoutput_group_files(ctx.reader, group)
    return ctx.cache.iter_blobs(ctx.reader, target, (tag or group, _sm_key(entry)), parse)


def _parse_link(
    d: Mapping[str, object],
    ks: Sequence[str | None],
    *,
    target_id: int | None = None,
    load_type: str | None = None,
    with_anec: bool = False,
    gid: int | None = None,
    cid: int | None = None,
) -> dm.RawTalkLink | None:
    if (tid := _i(_g(d, ks[0]))) is None:
        return None
    raw_bc, tk, pk = _g(d, ks[4]), ks[5], ks[6]
    bcs = (
        tuple(
            dm.RawBeginCond(ct, _strs(c.get(pk)))
            for c in raw_bc
            if isinstance(c, dict) and (ct := _s(c.get(tk)))
        )
        if isinstance(raw_bc, list) and raw_bc and tk and pk
        else ()
    )
    aids = (
        tuple(
            dict.fromkeys(
                int(c.param[0])
                for c in bcs
                if c.type == _ANECDOTE_COND_TYPE
                and c.param
                and is_ascii_int(c.param[0])
                and int(c.param[0]) > 0
            )
        )
        if with_anec and bcs
        else ()
    )
    return dm.RawTalkLink(
        tid,
        _nz(_g(d, ks[1])),
        target_id,
        load_type,
        _pints(_g(d, ks[2])),
        aids,
        _ints(_g(d, ks[3])),
        bcs,
        _s(_g(d, ks[7])),
        _s(_g(d, ks[8])),
        gid,
        cid,
    )


def _extract_dialog_nodes(raw_list: object, f: Mapping[str, str]) -> tuple[dm.RawDialogNode, ...]:
    if not isinstance(raw_list, list) or not raw_list:
        return ()
    ks = _fget(
        f,
        "id nextDialogs talkRole talkRole.type talkRole.id talkContentTextMapHash "
        "talkRoleNameTextMapHash talkTitleTextMapHash talkShowType optionIcon",
        "dialogList.",
    )
    if (id_k := ks[0]) is None:
        return ()
    nodes: list[dm.RawDialogNode] = []
    for el in raw_list:
        if not isinstance(el, dict) or type(nid := el.get(id_k)) is not int:
            continue
        role = _g(el, ks[2])
        rt, rid = (_g(role, ks[3]), _g(role, ks[4])) if isinstance(role, dict) else (None, None)
        rid_s = rid if isinstance(rid, str) else str(rid) if type(rid) is int else None
        nodes.append(
            dm.RawDialogNode(
                nid,
                _ints(_g(el, ks[1])),
                _s(rt),
                rid_s,
                _nz(_g(el, ks[5])),
                _nz(_g(el, ks[6])),
                _nz(_g(el, ks[7])),
                _s(_g(el, ks[8])),
                _s(_g(el, ks[9])),
            )
        )
    return tuple(nodes)


def _extract_talk_excel_links(ctx: _BinCtx) -> tuple[dm.RawTalkLink, ...]:
    if sm.TALK_EXCEL_TABLE not in ctx.mapping.sources:
        return ()
    files = sorted(
        p
        for p in ctx.reader.list_files("ExcelBinOutput")
        if fnmatch.fnmatchcase(p, sm.TALK_EXCEL_TABLE)
    )
    if not files:
        return ()
    f, rk = ctx.mapping.get_fields(sm.TALK_EXCEL_TABLE), ctx.mapping.raw_key
    q_k, load_k = rk(sm.TALK_EXCEL_TABLE, "questId"), rk(sm.TALK_EXCEL_TABLE, "loadType")
    ks = _fget(f, _TALK_LINK_KEYS)
    ks[0], ks[1], ks[7] = rk(sm.TALK_EXCEL_TABLE, "id"), rk(sm.TALK_EXCEL_TABLE, "initDialog"), None

    def parse_one(path: str, raw: bytes) -> tuple[tuple[dm.RawTalkLink, ...], bool]:
        out: list[dm.RawTalkLink] = []
        for row in decode_json_rows(raw, context=path, version_label=ctx.version):
            lk = _parse_link(
                row, ks, target_id=_nz(row.get(q_k)), load_type=_s(row.get(load_k)), with_anec=True
            )
            if lk is not None and any(
                (
                    lk.target_id is not None,
                    lk.npc_ids,
                    lk.anecdote_cond_ids,
                    lk.begin_conds,
                    lk.next_talks,
                    lk.perform_cfg,
                )
            ):
                out.append(lk)
        return tuple(out), True

    batches = ctx.cache.iter_blobs(
        ctx.reader, files, ("talk_excel", tuple(sorted(f.items()))), parse_one
    )
    return tuple(lk for _, batch in batches for lk in batch)


_GET_TALK_NODE = operator.attrgetter("id", "nxt", "role", "ch", "rn", "ti", "st", "ic")
_GET_TALK_ROLE = operator.attrgetter("t", "i")


@lru_cache(maxsize=32)
def _talk_doc_decoder(
    tid_k: str,
    dlist_k: str,
    ttype_k: str | None,
    node_keys: tuple[str | None, ...],
    req_keys: tuple[str, ...],
) -> msgspec.json.Decoder[object] | None:
    if (id_k := node_keys[0]) is None:
        return None
    req_set = set(req_keys)
    role_t: object = object
    if node_keys[2] is not None:
        rf, rns, rused = list[tuple[str, object, object]](), dict[str, object](), set[str]()
        for a, k in (("t", node_keys[3]), ("i", node_keys[4])):
            if k and k not in rused:
                rused.add(k)
                rf.append((a, object, msgspec.field(name=k, default=None)))
            else:
                rns[a] = None
        if rf:
            role_t = (
                msgspec.defstruct("_TalkRole", rf, namespace=rns or None, frozen=True, gc=False)
                | None
            )
    nf, nns, nused = list[tuple[str, object, object]](), dict[str, object](), set[str]()
    for a, tp, k in (
        ("id", object, id_k),
        ("nxt", object, node_keys[1]),
        ("role", role_t, node_keys[2]),
        ("ch", object, node_keys[5]),
        ("rn", object, node_keys[6]),
        ("ti", object, node_keys[7]),
        ("st", object, node_keys[8]),
        ("ic", object, node_keys[9]),
    ):
        if k and k not in nused:
            nused.add(k)
            fdef = msgspec.field(name=k) if k in req_set else msgspec.field(name=k, default=None)
            nf.append((a, tp, fdef))
        else:
            nns[a] = None
    for i, rk in enumerate(req_keys):
        if rk not in nused:
            nused.add(rk)
            nf.append((f"r{i}", object, msgspec.field(name=rk)))
    node_t = msgspec.defstruct(
        "_TalkNode", nf, namespace=nns or None, frozen=True, gc=False, kw_only=True
    )
    df: list[tuple[str, object, object]] = [
        ("tid", int, msgspec.field(name=tid_k)),
        ("dlist", GenericAlias(list, (node_t,)), msgspec.field(name=dlist_k)),
    ]
    dns: dict[str, object] = {}
    if ttype_k and ttype_k not in (tid_k, dlist_k):
        df.append(("tt", object, msgspec.field(name=ttype_k, default=None)))
    else:
        dns["tt"] = None
    doc_t = msgspec.defstruct("_TalkDoc", df, namespace=dns or None, frozen=True, gc=False)
    return msgspec.json.Decoder(doc_t)


def _extract_talks(
    ctx: _BinCtx, group: str, *, is_coop: bool, paths: Sequence[str] | None = None
) -> tuple[tuple[dm.RawTalk, ...], frozenset[int], frozenset[str]]:
    if (entry := ctx.mapping.sources.get(group)) is None:
        return (), frozenset(), frozenset()
    fields, req, sm_key = entry.fields, entry.required_element_keys, _sm_key(entry)
    tid_k, dlist_k = fields["talkId"], fields["dialogList"]
    ttype_k = None if is_coop else fields.get("type")
    fb_fields = {**fields, "talkId": "talkId"} if tid_k != "talkId" else None
    nks = tuple(
        _fget(
            fields,
            "id nextDialogs talkRole talkRole.type talkRole.id talkContentTextMapHash "
            "talkRoleNameTextMapHash talkTitleTextMapHash talkShowType optionIcon",
            "dialogList.",
        )
    )
    tdec = _talk_doc_decoder(tid_k, dlist_k, ttype_k, nks, req)

    def parse(path: str, raw: bytes) -> tuple[_TalkBlobResult, bool]:
        if tdec is not None:
            try:
                tdoc = tdec.decode(raw.removeprefix(UTF8_BOM_BYTES))
                if raw_dl := cast("list[object] | None", getattr(tdoc, "dlist", None)):
                    nodes: list[dm.RawDialogNode] = []
                    for el in raw_dl:
                        nid, nxt, role, ch, rn, ti, st, ic = _GET_TALK_NODE(el)
                        if type(nid) is not int:
                            continue
                        rt, rid = _GET_TALK_ROLE(role) if role is not None else (None, None)
                        rid_s = (
                            rid if isinstance(rid, str) else str(rid) if type(rid) is int else None
                        )
                        nodes.append(
                            dm.RawDialogNode(
                                nid,
                                _ints(nxt),
                                _s(rt),
                                rid_s,
                                _nz(ch),
                                _nz(rn),
                                _nz(ti),
                                _s(st),
                                _s(ic),
                            )
                        )
                    tid = cast("int", getattr(tdoc, "tid", 0))
                    return (
                        (tid, _s(getattr(tdoc, "tt", None)), tuple(nodes)) if nodes else None
                    ), True
            except msgspec.ValidationError:
                pass
            except msgspec.DecodeError:
                decode_json_bytes(raw, context=path, version_label=ctx.version)
                return None, False
        if (doc := decode_json_bytes(raw, context=path, version_label=ctx.version)) is None:
            return None, False
        if not isinstance(doc, dict):
            return None, True
        use_fb = (
            fb_fields is not None
            and _i(doc.get(tid_k)) is None
            and _i(doc.get("talkId")) is not None
        )
        active = fb_fields if (use_fb and fb_fields is not None) else fields
        eff_k = "talkId" if use_fb else tid_k
        if not is_active_binoutput_doc(doc, group, active, required_element_keys=req):
            if is_active_binoutput_doc(doc, group, active, required_element_keys=()):
                return _RejectedTalk(_i(doc.get(eff_k))), True
            if any(k != "talks" and is_strict_dict_list(v) and v for k, v in doc.items()):
                return _RejectedTalk(_i(doc.get(tid_k)) or _i(doc.get("talkId"))), True
            return None, True
        if (tid := _i(doc.get(eff_k))) is None or not (
            nodes_d := _extract_dialog_nodes(doc.get(dlist_k), fields)
        ):
            return None, True
        return (tid, _s(_g(doc, ttype_k)), nodes_d), True

    all_p = list(paths if paths is not None else list_binoutput_group_files(ctx.reader, group))
    sub_ids = {
        p: int(ps[0])
        for p in (all_p if is_coop else ())
        if len(ps := p.rsplit("/", 1)[-1].removesuffix(".json").split("_")) == 2
        and all(is_ascii_int(x) for x in ps)
    }
    talks, rej_ids, rej_paths = list[dm.RawTalk](), set[int](), set[str]()
    stream = ctx.cache.iter_blobs(
        ctx.reader,
        list(sub_ids) if is_coop else all_p,
        ("coop", sm_key),
        parse,
        ordinary_key=None if is_coop else sm_key,
    )
    for path, item in stream:
        if item is None:
            continue
        if isinstance(item, _RejectedTalk):
            rej_paths.add(path)
            if item.talk_id is not None:
                rej_ids.add(item.talk_id)
        else:
            ttype, csub = ("COOP", sub_ids[path]) if is_coop else (item[1], None)
            talks.append(dm.RawTalk(item[0], path, ttype, csub, item[2]))
    return tuple(talks), frozenset(rej_ids), frozenset(rej_paths)


def _extract_global_dialog_nodes(ctx: _BinCtx) -> tuple[dm.RawDialogNode, ...]:
    if not ctx.reader.has_file(sm.GLOBAL_DIALOG_PATH):
        return ()
    docs = _iter_active_docs(
        ctx,
        sm.BINOUTPUT_TALK_GROUP,
        lambda d, f, _p: (_extract_dialog_nodes(d.get(f["dialogList"]), f), True),
        (),
        tag="global_dialog",
        check_active=False,
        paths=(sm.GLOBAL_DIALOG_PATH,),
    )
    return next((nodes for _, nodes in docs), ())


def _extract_quest_binoutputs(ctx: _BinCtx) -> dict[int, dm.RawQuestBinOutput]:
    def build(
        doc: dict[str, object], f: Mapping[str, str], path: str
    ) -> tuple[dm.RawQuestBinOutput | None, bool]:
        if (qid := _i(doc.get(f["id"]))) is None or not isinstance(
            raw_subs := doc.get(f["subQuests"]), list
        ):
            return None, True
        sk = _fget(
            f,
            "subId order descTextMapHash stepDescTextMapHash showType "
            "finishCond finishCond.type finishCond.param exclusiveNpcList",
            "subQuests.",
        )
        subs, seen, had_dup = list[dm.RawSubquest](), set[int](), False
        for rs in raw_subs:
            if not isinstance(rs, dict) or (sid := _i(_g(rs, sk[0]))) is None:
                continue
            if sid in seen:
                had_dup = True
                logger.warning(
                    "[%s] Duplicate subId %d in quest %d (%s); keeping first",
                    ctx.version,
                    sid,
                    qid,
                    path,
                )
                continue
            seen.add(sid)
            rfcs, ov = _g(rs, sk[5]), _g(rs, sk[1])
            fcs = (
                tuple(
                    dm.RawFinishCond(ct, _ints(_g(c, sk[7])))
                    for c in rfcs
                    if isinstance(c, dict) and (ct := _s(_g(c, sk[6])))
                )
                if isinstance(rfcs, list) and rfcs
                else ()
            )
            subs.append(
                dm.RawSubquest(
                    sid,
                    ov if type(ov) is int else 0,
                    _nz(_g(rs, sk[2])),
                    _nz(_g(rs, sk[3])),
                    _s(_g(rs, sk[4])),
                    fcs,
                    _pints(_g(rs, sk[8])),
                )
            )
        tks, raw_t = _fget(f, _TALK_LINK_KEYS, "talks."), _g(doc, f.get("talks"))
        qtalks = [
            dm.RawQuestTalkLink(
                lk.talk_id,
                lk.init_dialog,
                lk.next_talks,
                lk.begin_conds,
                lk.begin_cond_comb,
                lk.npc_ids,
                lk.perform_cfg,
            )
            for rt in (raw_t if isinstance(raw_t, list) else ())
            if isinstance(rt, dict) and (lk := _parse_link(rt, tks)) is not None
        ]
        rfs = _g(doc, f.get("freeStyleDic"))
        fs_npcs = (
            tuple(
                dict.fromkeys(
                    int(k) for k in rfs if isinstance(k, str) and is_ascii_int(k) and int(k) > 0
                )
            )
            if isinstance(rfs, dict) and rfs
            else ()
        )
        return dm.RawQuestBinOutput(
            qid,
            tuple(subs),
            tuple(qtalks),
            _extract_dialog_nodes(_g(doc, f.get("dialogList")), f),
            fs_npcs,
        ), not had_dup

    out: dict[int, dm.RawQuestBinOutput] = {}
    for path, qb in _iter_active_docs(ctx, sm.BINOUTPUT_QUEST_GROUP, build, None, tag="quests"):
        if qb is None:
            continue
        if qb.id in out:
            logger.warning(
                "[%s] Duplicate quest id %d in %s; keeping earlier definition",
                ctx.version,
                qb.id,
                path,
            )
        else:
            out[qb.id] = qb
    return out


def _extract_group_links(
    ctx: _BinCtx, group: str, doc_f: str | None, item_f: str | None, *, require_target: bool = True
) -> tuple[dm.RawTalkLink, ...]:
    def build(
        doc: dict[str, object], f: Mapping[str, str], _p: str
    ) -> tuple[tuple[dm.RawTalkLink, ...], bool]:
        doc_tid = _nz(doc.get(f[doc_f])) if doc_f else None
        if (
            (doc_f and doc_tid is None)
            or not isinstance(raw_t := doc.get(f["talks"]), list)
            or not raw_t
        ):
            return (), True
        gid, cid = _nz(_g(doc, f.get("groupId"))), _nz(_g(doc, f.get("configId")))
        ks, it_k = _fget(f, _TALK_LINK_KEYS, "talks."), f[item_f] if item_f else None
        out = [
            lk
            for rt in raw_t
            if isinstance(rt, dict)
            and (
                (tid_t := doc_tid if doc_f else _nz(_g(rt, it_k))) is not None or not require_target
            )
            and (lk := _parse_link(rt, ks, target_id=tid_t, gid=gid, cid=cid))
        ]
        return tuple(out), True

    batches = _iter_active_docs(ctx, group, build, (), tag=("group", group, require_target))
    return tuple(lk for _, batch in batches for lk in batch)


def _extract_blossom_group_links(ctx: _BinCtx) -> tuple[dm.RawTalkLink, ...]:
    def build(
        doc: dict[str, object], f: Mapping[str, str], _p: str
    ) -> tuple[dm.RawTalkLink | None, bool]:
        if doc.get(f["loadType"]) != "TALK_BLOSSOM":
            return None, True
        ks = _fget(f, _TALK_LINK_KEYS)
        ks[3] = ks[8] = None
        lk = _parse_link(doc, ks, load_type="TALK_BLOSSOM")
        return (lk if lk is not None and lk.npc_ids else None), True

    docs = _iter_active_docs(ctx, sm.BINOUTPUT_BLOSSOM_GROUP, build, None, tag="blossom")
    return tuple(lk for _, lk in docs if lk)


def _extract_codex_quests(ctx: _BinCtx) -> dict[int, dm.RawCodexQuest]:
    def build(
        doc: dict[str, object], f: Mapping[str, str], _p: str
    ) -> tuple[dm.RawCodexQuest | None, bool]:
        if (qid := _i(doc.get(f["mainQuestId"]))) is None or not isinstance(
            raw_subs := doc.get(f["subQuests"]), list
        ):
            return None, True
        st_k, st_id_k, items_k = _fget(f, "subQuestTitle subQuestTitle.textId items", "subQuests.")
        ik = _fget(
            f,
            "itemId nextItemId nextItemIdList cutsceneIndex itemType"
            " speakerText speakerText.textType dialogs",
            "subQuests.items.",
        )
        sid_k, stype_k, dnxt_k = _fget(
            f, "soundId soundType nextItemId", "subQuests.items.dialogs."
        )
        subs, has_player, has_mate = list[dm.RawCodexSubquest](), False, False
        for rs in raw_subs:
            if not isinstance(rs, dict):
                continue
            thash = _nz(_g(td, st_id_k)) if isinstance(td := _g(rs, st_k), dict) else None
            items: list[dm.RawCodexItem] = []
            for ri in raw_it if isinstance(raw_it := _g(rs, items_k), list) else ():
                if not isinstance(ri, dict) or (iid := _i(_g(ri, ik[0]))) is None:
                    continue
                has_mate = has_mate or _g(ri, ik[4]) == _CODEX_GENDER_ITEM_TYPE
                has_player = has_player or (
                    isinstance(sp := _g(ri, ik[5]), dict)
                    and _g(sp, ik[6]) == _CODEX_PLAYER_TEXT_TYPE
                )
                nids = [n for n in (_nz(_g(ri, ik[1])), *_ints(_g(ri, ik[2]))) if n]
                dlgs: list[dm.RawCodexDialog] = []
                for rd in raw_dl if isinstance(raw_dl := _g(ri, ik[7]), list) else ():
                    if not isinstance(rd, dict) or (sid := _nz(_g(rd, sid_k))) is None:
                        continue
                    if (dn := _nz(_g(rd, dnxt_k))) is not None:
                        nids.append(dn)
                    dlgs.append(dm.RawCodexDialog(sid, _g(rd, stype_k) == "Reminder"))
                items.append(
                    dm.RawCodexItem(
                        iid, tuple(dict.fromkeys(nids)), _nz(_g(ri, ik[3])), tuple(dlgs)
                    )
                )
            subs.append(dm.RawCodexSubquest(thash, tuple(items)))
        return dm.RawCodexQuest(qid, tuple(subs), has_player, has_mate), True

    out: dict[int, dm.RawCodexQuest] = {}
    for _, cq in _iter_active_docs(
        ctx, sm.BINOUTPUT_CODEX_QUEST_GROUP, build, None, tag="codex_quests"
    ):
        if cq is not None:
            out.setdefault(cq.quest_id, cq)
    return out


def _extract_cutscenes(ctx: _BinCtx) -> dict[int, CutsceneConfig]:
    def build(
        doc: dict[str, object], f: Mapping[str, str], path: str
    ) -> tuple[tuple[int, CutsceneConfig] | None, bool]:
        stem = path.rsplit("/", 1)[-1].removesuffix(".json")
        if (
            not is_ascii_int(stem)
            or not isinstance(norm := doc.get(f["normal"]), dict)
            or not isinstance(vc := norm.get(f["normal.videoConfig"]), dict)
        ):
            return None, True
        sids = tuple(
            dict.fromkeys(
                sid
                for k in ("subtitleId", "subtitleIdOther")
                if (sid := _nz(_g(vc, f.get(f"normal.videoConfig.{k}"))))
            )
        )
        stems: list[str] = []
        for k in ("videoName", "videoNameOther"):
            if isinstance(rn := _g(vc, f.get(f"normal.videoConfig.{k}")), str) and rn:
                s = rn.rsplit("/", 1)[-1]
                s2s = s[:-4] if s.lower().endswith(".usm") else s
                if s2s and s2s not in stems:
                    stems.append(s2s)
        return ((int(stem), (sids, tuple(stems))) if sids or stems else None), True

    out: dict[int, CutsceneConfig] = {}
    for _, item in _iter_active_docs(
        ctx, sm.BINOUTPUT_CUTSCENE_GROUP, build, None, tag="cutscenes"
    ):
        if item is not None:
            out.setdefault(item[0], item[1])
    return out


def _story_state2_subs(cond: object) -> list[int]:
    if not isinstance(cond, dict):
        return []
    out: list[int] = (
        [q]
        if type(q := cond.get("questId")) is int
        and cond.get("state") == 2
        and "ACT_NOT_EQUAL" not in cond.values()
        else []
    )
    if isinstance(cl := cond.get("condList"), list):
        for sub in cl:
            out.extend(_story_state2_subs(sub))
    return out


def _extract_story_quest_data(ctx: _BinCtx) -> dict[int, dm.RawStoryQuestData]:
    if (entry := ctx.mapping.sources.get(sm.BINOUTPUT_STORY_GROUP)) is None:
        return {}
    f = entry.fields
    pay_k, ntid_k, ntype_k = _fget(
        f, "payload payload.narratorTalkId payload.narratorType", "graphContainer.graphs.items."
    )
    if pay_k is None or ntid_k is None:
        return {}
    mq_k, mqid_k, gc_k, g_k, items_k = (
        f[k]
        for k in (
            "mainQuestContainer",
            "mainQuestContainer.mainQuestId",
            "graphContainer",
            "graphContainer.graphs",
            "graphContainer.graphs.items",
        )
    )

    def walk(
        items: Sequence[object],
        mqid: int,
        sh: list[tuple[int, int, int]],
        ph: list[tuple[int, int]],
    ) -> list[int]:
        nodes: dict[int, dict[str, object]] = {}
        out_e: dict[int, list[dict[str, object]]] = {}
        node_fg, node_nested, all_fgs = dict[int, int](), dict[int, list[int]](), list[int]()
        for it in items:
            if not isinstance(it, dict):
                continue
            p = it.get(pay_k)
            fg = (
                v
                if isinstance(p, dict)
                and _g(p, ntype_k) != _STORY_NARRATOR_NPC
                and type(v := p.get(ntid_k)) is int
                and v >= 1000
                and mqid in (v // 100, v // 1000, v // 10000)
                else None
            )
            if fg is not None:
                all_fgs.append(fg)
            nfgs = walk(nested, mqid, sh, ph) if isinstance(nested := it.get(items_k), list) else []
            all_fgs.extend(nfgs)
            if type(src := it.get("source")) is int and type(it.get("target")) is int:
                out_e.setdefault(src, []).append(it)
            elif type(nid := it.get("id")) is int:
                nodes[nid] = it
                if fg is not None:
                    node_fg[nid] = fg
                if nfgs:
                    node_nested[nid] = nfgs

        mapped: set[int] = set()
        cond_edges = [
            (edge["condition"], tid)
            for elist in (out_e.values() if node_fg or node_nested else ())
            for edge in elist
            if isinstance(edge.get("condition"), dict) and type(tid := edge.get("target")) is int
        ]
        for cond, tid in cond_edges:
            for sub_id in _story_state2_subs(cond):
                seen, queue, oidx = set[int](), [tid], 0
                for cur in queue:
                    if cur in seen:
                        continue
                    seen.add(cur)
                    fgs = [node_fg[cur]] if cur in node_fg else []
                    fgs.extend(node_nested.get(cur, ()))
                    for fg in fgs:
                        sh.append((fg, sub_id, oidx))
                        mapped.add(fg)
                        oidx += 1
                    for ne in out_e.get(cur, ()):
                        nc = ne.get("condition")
                        other = _story_state2_subs(nc) if isinstance(nc, dict) else ()
                        if (not other or sub_id in other) and type(nt := ne.get("target")) is int:
                            queue.append(nt)
        for node in nodes.values() if node_nested else ():
            if not any(
                isinstance(v, str) and v in _STORY_BOUNDARY_EFFECTORS for v in node.values()
            ):
                continue
            rsubs = [
                sv
                for v in node.values()
                if isinstance(v, dict)
                for sv in v.values()
                if type(sv) is int and mqid in (sv // 100, sv // 1000)
            ]
            if not rsubs:
                continue
            for k, rn in node.items():
                if k != "id" and type(rn) is int and rn in node_nested:
                    for oidx, fg in enumerate(node_nested[rn]):
                        if fg not in mapped:
                            sh.extend((fg, sid, oidx) for sid in rsubs)
        uncond = {
            nid: [
                nt
                for e in es
                if not isinstance(e.get("condition"), dict) and type(nt := e.get("target")) is int
            ]
            for nid, es in out_e.items()
        }
        for src_nid, fg_a in node_fg.items():
            seen_p, queue_p = {src_nid}, list(uncond.get(src_nid, ()))
            for cur in queue_p:
                if cur in seen_p:
                    continue
                seen_p.add(cur)
                if (fg_b := node_fg.get(cur)) is not None and fg_b != fg_a:
                    ph.append((fg_a, fg_b))
                else:
                    queue_p.extend(uncond.get(cur, ()))
        return all_fgs

    def build(
        doc: dict[str, object], _f: Mapping[str, str], _p: str
    ) -> tuple[_ParsedStoryBlob | None, bool]:
        if (
            not isinstance(mq_c := doc.get(mq_k), dict)
            or not isinstance(gc := doc.get(gc_k), dict)
            or (mqid := _i(mq_c.get(mqid_k))) is None
            or mqid <= 0
            or not isinstance(graphs := gc.get(g_k), list)
        ):
            return None, True
        sh, ph = list[tuple[int, int, int]](), list[tuple[int, int]]()
        for g in graphs:
            if isinstance(g, dict) and isinstance(items := g.get(items_k), list):
                walk(items, mqid, sh, ph)
        return ((mqid, tuple(sh), tuple(ph)) if sh or ph else None), True

    sub_q: dict[int, dict[int, list[tuple[int, int]]]] = {}
    pair_q: dict[int, list[tuple[int, int]]] = {}
    for _, ps in _iter_active_docs(ctx, sm.BINOUTPUT_STORY_GROUP, build, None, tag="story"):
        if ps is not None:
            mqid, sh, ph = ps
            for fg, sid, oidx in sh:
                sub_q.setdefault(mqid, {}).setdefault(fg, []).append((sid, oidx))
            if ph:
                pair_q.setdefault(mqid, []).extend(ph)
    return {
        mqid: dm.RawStoryQuestData(
            {fg: tuple(dict.fromkeys(h)) for fg, h in sorted(sub_q.get(mqid, {}).items())},
            tuple(dict.fromkeys(pair_q.get(mqid, ()))),
        )
        for mqid in sorted(sub_q.keys() | pair_q.keys())
    }


@lru_cache(maxsize=16)
def _ia_doc_decoder(
    grp_k: str,
    type_k: str,
    did_k: str,
    did_oth_k: str | None,
    dlist_k: str | None,
    glist_k: str | None,
    aid_k: str | None,
    cs_k: str | None,
) -> tuple[type[msgspec.Struct], msgspec.json.Decoder[object], tuple[tuple[str, str], ...]]:
    used: set[str] = set()
    af: list[tuple[str, object, object]] = []
    kp: list[tuple[str, str]] = []
    for attr, key in (
        ("t", type_k),
        ("d", did_k),
        ("o", did_oth_k),
        ("dl", dlist_k),
        ("gl", glist_k),
        ("a", aid_k),
        ("cs", cs_k),
    ):
        if key and key not in used:
            used.add(key)
            kp.append((attr, key))
            af.append((attr, object, msgspec.field(name=key, default=None)))
    act_t = msgspec.defstruct("_IaAct", af, frozen=True, gc=False)
    groups_t: object = GenericAlias(list, (GenericAlias(list, (act_t,)),)) | None
    doc_t = msgspec.defstruct(
        "_IaDoc",
        [("groups", groups_t, msgspec.field(name=grp_k, default=None))],
        frozen=True,
        gc=False,
    )
    return act_t, msgspec.json.Decoder(doc_t), tuple(kp)


def collect_interaction_paths(
    reader: SnapshotReader, raw: dm.RawDialogueSnapshot
) -> dict[str, list[str]]:
    ref_tids = {t.talk_id for t in raw.ordinary_talks} | {
        qt.talk_id for qb in raw.quest_binoutputs.values() for qt in qb.talks
    }
    p2c, seen = dict[str, list[str]](), set[str]()
    cfgs = (
        *(qt.perform_cfg for qb in raw.quest_binoutputs.values() for qt in qb.talks),
        *(lk.perform_cfg for attr in _GROUP_LINK_ATTRS for lk in getattr(raw, attr)),
        *(lk.perform_cfg for lk in raw.talk_excel_links if lk.talk_id in ref_tids),
    )
    for cfg in cfgs:
        if not cfg or cfg in seen:
            continue
        seen.add(cfg)
        if norm := cfg.strip().replace("\\", "/").lstrip("/"):
            ia_p = f"BinOutput/InterAction/{norm if norm.endswith('.json') else f'{norm}.json'}"
            if reader.has_file(ia_p):
                p2c.setdefault(ia_p, []).append(cfg)
    return p2c


def extract_interaction_infos_for_paths(
    dialogue_reader: SnapshotReader,
    field_mapping: sm.FieldMapping,
    paths: Sequence[str],
    *,
    version_label: str,
    blob_cache: DialogueBlobCache | None = None,
) -> dict[str, dm.RawInterActionInfo]:
    if not paths or (entry := field_mapping.sources.get(sm.BINOUTPUT_INTERACTION_GROUP)) is None:
        return {}
    f = entry.fields
    grp_k, type_k, did_k = f["group"], f["group.type"], f["group.dialogID"]
    did_oth_k = f.get("group.dialogIDOther")
    oth_k = did_oth_k if did_oth_k and did_oth_k != did_k else None
    dlist_k, glist_k, aid_k, cs_k = _fget(
        f, "dialogIDList grpIDList audioDialogID cutsceneIndex", "group."
    )
    act_t, dec, key_pairs = _ia_doc_decoder(
        grp_k, type_k, did_k, oth_k, dlist_k, glist_k, aid_k, cs_k
    )

    def build_groups(raw_groups: Sequence[Sequence[object]]) -> dm.RawInterActionInfo | None:
        groups: list[tuple[tuple[int, bool], ...]] = []
        has_branch, qbin_ids, seen_cs, cs_ids = False, set[int](), set[int](), list[int]()
        for grp in raw_groups:
            entries: list[tuple[int, bool]] = []
            for act in grp:
                if (at := getattr(act, "t", None)) not in _IA_RELEVANT_TYPES:
                    continue
                if at in _IA_DIALOG_TYPES:
                    if type(did := getattr(act, "d", None)) is int and did > 0:
                        entries.append((did, False))
                        qbin_ids.add(did)
                elif at in _IA_OTHER_DIALOG_TYPES:
                    did = getattr(act, "d", None)
                    oth = getattr(act, "o", None) if oth_k else None
                    eff = oth if (oth_k and type(oth) is int and oth > 0) else did
                    for v in (eff, getattr(act, "a", None) if aid_k else None):
                        if type(v) is int and v > 0 and (v is eff or v != eff):
                            entries.append((v, False))
                            qbin_ids.add(v)
                elif at in _IA_BRANCH_TYPES:
                    has_branch = True
                elif at == "DIALOG_SELECT" and dlist_k:
                    dids = [x for x in _ints(getattr(act, "dl", None)) if x > 0]
                    if len(dids) > 1 or (glist_k and len(set(_ints(getattr(act, "gl", None)))) > 1):
                        has_branch = True
                    entries.extend((d, True) for d in dids)
                    qbin_ids.update(dids)
                elif (
                    at == "CUTSCENE"
                    and cs_k
                    and type(cs := getattr(act, "cs", None)) is int
                    and cs > 0
                    and cs not in seen_cs
                ):
                    seen_cs.add(cs)
                    cs_ids.append(cs)
            if entries:
                groups.append(tuple(entries))
        return (
            dm.RawInterActionInfo(tuple(groups), has_branch, frozenset(qbin_ids), tuple(cs_ids))
            if groups or cs_ids
            else None
        )

    def parse(path: str, raw: bytes) -> tuple[dm.RawInterActionInfo | None, bool]:
        try:
            doc = dec.decode(raw.removeprefix(UTF8_BOM_BYTES))
        except msgspec.ValidationError:
            parsed = decode_json_bytes(raw, context=path, version_label=version_label)
            if parsed is None:
                return None, False
            if not isinstance(parsed, dict) or not is_strict_dict_list_list(
                rg := parsed.get(grp_k)
            ):
                return None, True
            proj = [[act_t(**{a: ad.get(k) for a, k in key_pairs}) for ad in grp] for grp in rg]
            return (build_groups(proj) if proj else None), True
        except msgspec.DecodeError:
            decode_json_bytes(raw, context=path, version_label=version_label)
            return None, False
        rg_t = cast("list[list[object]] | None", getattr(doc, "groups", None))
        return (build_groups(rg_t) if rg_t else None), True

    cache = blob_cache or DialogueBlobCache()
    return {
        p: info
        for p, info in cache.iter_blobs(
            dialogue_reader, paths, ("interaction_v2", _sm_key(entry)), parse
        )
        if info is not None
    }


def _extract_interaction_infos(
    ctx: _BinCtx, raw: dm.RawDialogueSnapshot
) -> dict[str, dm.RawInterActionInfo]:
    if sm.BINOUTPUT_INTERACTION_GROUP not in ctx.mapping.sources:
        return {}
    if not (p2c := collect_interaction_paths(ctx.reader, raw)):
        return {}
    by_path = extract_interaction_infos_for_paths(
        ctx.reader, ctx.mapping, sorted(p2c), version_label=ctx.version, blob_cache=ctx.cache
    )
    return {cfg: info for p, info in by_path.items() for cfg in p2c[p]}


def extract_ordinary_talks_with_inactive(
    dialogue_reader: SnapshotReader,
    field_mapping: sm.FieldMapping,
    paths: Sequence[str],
    *,
    version_label: str,
    blob_cache: DialogueBlobCache | None = None,
) -> tuple[tuple[dm.RawTalk, ...], frozenset[int], frozenset[str]]:
    ctx = _BinCtx(dialogue_reader, field_mapping, version_label, blob_cache or DialogueBlobCache())
    return _extract_talks(ctx, sm.BINOUTPUT_TALK_GROUP, is_coop=False, paths=paths)


def extract_ordinary_talks_subset(
    dialogue_reader: SnapshotReader,
    field_mapping: sm.FieldMapping,
    paths: Sequence[str],
    *,
    version_label: str,
    blob_cache: DialogueBlobCache | None = None,
) -> tuple[dm.RawTalk, ...]:
    return extract_ordinary_talks_with_inactive(
        dialogue_reader, field_mapping, paths, version_label=version_label, blob_cache=blob_cache
    )[0]


def extract_non_ordinary_binoutput(
    dialogue_reader: SnapshotReader,
    field_mapping: sm.FieldMapping,
    *,
    version_label: str,
    blob_cache: DialogueBlobCache | None = None,
    for_baseline: bool = False,
) -> RawNonOrdinaryBinOutput:
    ctx = _BinCtx(dialogue_reader, field_mapping, version_label, blob_cache or DialogueBlobCache())
    coop, inact_ids, inact_paths = _extract_talks(ctx, sm.BINOUTPUT_TALK_COOP_GROUP, is_coop=True)
    return RawNonOrdinaryBinOutput(
        coop,
        _extract_quest_binoutputs(ctx),
        _extract_codex_quests(ctx),
        {} if for_baseline else _extract_story_quest_data(ctx),
        {} if for_baseline else _extract_cutscenes(ctx),
        _extract_global_dialog_nodes(ctx),
        _extract_group_links(ctx, sm.BINOUTPUT_ACTIVITY_GROUP, "activityId", None),
        _extract_group_links(
            ctx, sm.BINOUTPUT_GADGET_GROUP, None, "talks.questId", require_target=False
        ),
        _extract_group_links(ctx, sm.BINOUTPUT_STORYBOARD_GROUP, None, "talks.questId"),
        _extract_group_links(ctx, sm.BINOUTPUT_NPC_GROUP, "npcId", None),
        _extract_blossom_group_links(ctx),
        _extract_group_links(ctx, sm.BINOUTPUT_FURNITURE_GROUP, "furnitureId", None),
        _extract_group_links(ctx, sm.BINOUTPUT_SCENERY_GROUP, "sceneryId", None),
        tuple(sorted(inact_ids)),
        tuple(sorted(inact_paths)),
    )


def _load_excel[T](
    ctx: _BinCtx,
    table: str,
    spec: str,
    transform: Callable[[list[tuple[object, ...]]], T],
    empty: T,
    *,
    req: bool = True,
) -> T:
    if table not in ctx.mapping.sources or not ctx.reader.has_file(table):
        return empty
    fmap = ctx.mapping.get_fields(table)
    rkeys = tuple(
        fmap.get(c[:-1]) if c.endswith("?") else ctx.mapping.raw_key(table, c)
        for item in spec.split()
        for c, _ in (item.split(":"),)
    )

    def parse() -> T:
        rows = decode_json_rows(
            ctx.reader.read_bytes(table), context=table, version_label=ctx.version
        )
        return transform([tuple(_g(r, k) for k in rkeys) for r in rows])

    res = ctx.cache.get_or_load(ctx.reader, table, ("excel", table, rkeys), parse, cached=req)
    return empty if res is None else res


def _load_tbl(
    ctx: _BinCtx,
    table: str,
    ctor: Callable[..., object],
    spec: str,
    *,
    req: bool = True,
    req_n: int = 0,
) -> object:
    cs = tuple(_COERCERS[item.split(":")[1]] for item in spec.split())
    if req_n:
        return _load_excel(
            ctx,
            table,
            spec,
            lambda rs: tuple(
                ctor(*vs)
                for r in rs
                if (vs := tuple(fn(x) for fn, x in zip(cs, r, strict=True)))
                and all(v is not None and (type(v) is not tuple or bool(v)) for v in vs[:req_n])
            ),
            (),
            req=req,
        )

    def to_dict(rs: list[tuple[object, ...]]) -> dict[int, object]:
        out: dict[int, object] = {}
        for r in rs:
            if type(k := cs[0](r[0])) is int:
                out[k] = ctor(k, *(fn(x) for fn, x in zip(cs[1:], r[1:], strict=True)))
        return out

    return _load_excel(ctx, table, spec, to_dict, {}, req=req)


def extract_raw_dialogue_snapshot(
    primary_reader: SnapshotReader,
    dialogue_reader: SnapshotReader,
    field_mapping: sm.FieldMapping,
    *,
    version_label: str,
    include_speaker_tables: bool = True,
    include_interaction_orders: bool = True,
    include_ordinary_talks: bool = True,
    for_baseline: bool = False,
    blob_cache: DialogueBlobCache | None = None,
) -> dm.RawDialogueSnapshot:
    cache = blob_cache or DialogueBlobCache()
    pctx = _BinCtx(primary_reader, field_mapping, version_label, cache)
    dctx = _BinCtx(dialogue_reader, field_mapping, version_label, cache)
    kw: dict[str, object] = {}

    def add(
        key: str,
        tbl: str,
        ctor: Callable[..., object],
        spec: str,
        *,
        req: bool = True,
        req_n: int = 0,
    ) -> None:
        kw[key] = _load_tbl(pctx, tbl, ctor, spec, req=req, req_n=req_n)

    if include_speaker_tables or for_baseline:
        s = "id:i nameTextMapHash:nz jsonName?:s invisiable?:b isDaily?:b isActivityDailyNpc?:b"
        add("npcs", sm.NPC_TABLE, dm.RawNpc, s, req=False)
    if include_speaker_tables:
        add("avatars", sm.AVATAR_TABLE, dm.RawAvatar, "id:i nameTextMapHash:nz", req=False)
        s = "eventID:i eventType:s avatarID:nz furnitureSuitID:nz talkID?:nz"
        add("homeworld_events", sm.HOMEWORLD_EVENT_TABLE, dm.RawHomeWorldEvent, s, req_n=4)
        s = "suiteID:i suiteNameTextMapHash:nz suiteDescTextMapHash?:nz"
        add("furniture_suites", sm.FURNITURE_SUITE_TABLE, dm.RawFurnitureSuite, s)
        add("gadgets", sm.GADGET_TABLE, dm.RawGadget, "id:i nameTextMapHash:nz", req=False)
    s = "npcID:i avatarID?:nz furnitureID?:nz talkIDs?:pi"
    add("homeworld_npcs", sm.HOMEWORLD_NPC_TABLE, dm.RawHomeWorldNpc, s)
    s = "id:i nameTextMapHash:nz descTextMapHash?:nz"
    add("homeworld_furniture", sm.HOMEWORLD_FURNITURE_TABLE, dm.RawHomeWorldFurniture, s)
    s = "sceneryId:i activityCondId:i0 questIdList:it"
    add("quest_primary_scenery", sm.QUEST_PRIMARY_SCENERY_TABLE, dm.RawQuestPrimaryScenery, s)
    s = (
        "id:i chapterId:nz series:nz type:s mainQuestTag:tag showType?:s activityId:nz "
        "suggestTrackMainQuestList:it titleTextMapHash:nz descTextMapHash:nz"
    )
    add("quests", sm.MAIN_QUEST_TABLE, dm.RawQuest, s)
    s = (
        "id:i beginQuestId:nz endQuestId:nz style:s groupId?:nz "
        "chapterImageTitleTextMapHash?:nz chapterTitleTextMapHash:nz chapterNumTextMapHash:nz"
    )
    add("chapters", sm.CHAPTER_TABLE, dm.RawChapter, s)
    add("activities", sm.NEW_ACTIVITY_TABLE, dm.RawActivity, "activityId:i nameTextMapHash:nz")
    s = "activityType:nz questIdList:it"
    add("activity_quests", sm.NEW_ACTIVITY_MAIN_QUEST_TABLE, dm.RawActivityQuest, s, req_n=2)
    s = "id:i storyboardIds:it titleTextMapHash:nz descTextMapHash:nz"
    add("anecdotes", sm.ANECDOTE_TABLE, dm.RawAnecdote, s)
    s = "id:i nextReminderId:nz speakerTextMapHash:nz contentTextMapHash:nz"
    add("reminders", sm.REMINDER_TABLE, dm.RawReminder, s, req_n=1)
    kw["quest_codex"] = _load_excel(
        pctx,
        sm.QUEST_CODEX_TABLE,
        "chapterId:i parentQuestId:i sortOrder:i isDisuse?:b",
        lambda rs: tuple(
            dm.RawQuestCodexEntry(c, q, s)
            for r in rs
            if r[3] is not True
            and (c := _nz(r[0]))
            and (q := _nz(r[1]))
            and (s := _i(r[2])) is not None
        ),
        (),
    )
    kw["quest_pre_quests"] = _load_excel(
        pctx,
        sm.MAIN_QUEST_FMT_RELATE_TABLE,
        "mainQuestID:i preMainQuestIds:it",
        lambda rs: {q: pre for r in rs if (q := _nz(r[0])) is not None and (pre := _pints(r[1]))},
        {},
    )

    ord_talks, inact_ids, inact_paths = (
        _extract_talks(dctx, sm.BINOUTPUT_TALK_GROUP, is_coop=False)
        if include_ordinary_talks
        else ((), frozenset[int](), frozenset[str]())
    )
    other = extract_non_ordinary_binoutput(
        dialogue_reader,
        field_mapping,
        version_label=version_label,
        blob_cache=cache,
        for_baseline=for_baseline,
    )
    loc_subs = (
        extract_localization_subtitle_map(primary_reader, field_mapping) if not for_baseline else {}
    )
    for attr in RawNonOrdinaryBinOutput.__struct_fields__:
        if attr not in _SKIP_NON_ORD_FIELDS:
            kw[attr] = getattr(other, attr)
    kw["ordinary_talks"] = ord_talks
    kw["cutscene_subtitles"] = {
        cs_id: dm.RawCutsceneSubtitle(cs_id, keys)
        for cs_id, (sids, stems) in other.cutscenes.items()
        if (
            keys := tuple(dict.fromkeys(k for sid in sids if (k := loc_subs.get(sid)) is not None))
            or tuple(dict.fromkeys(stems))
        )
    }
    kw["talk_excel_links"] = _extract_talk_excel_links(pctx)
    kw["inactive_talk_ids"] = frozenset((*inact_ids, *other.inactive_coop_talk_ids))
    kw["inactive_talk_paths"] = frozenset((*inact_paths, *other.inactive_coop_talk_paths))
    snap = cast("Callable[..., dm.RawDialogueSnapshot]", dm.RawDialogueSnapshot)(
        version=version_label, **kw
    )
    if (
        include_interaction_orders
        and not for_baseline
        and (ia := _extract_interaction_infos(dctx, snap))
    ):
        return msgspec.structs.replace(snap, interaction_infos=ia)
    return snap
