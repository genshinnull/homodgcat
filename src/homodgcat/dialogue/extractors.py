from __future__ import annotations

import fnmatch
import logging
import operator
from collections.abc import Callable, Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from functools import lru_cache, partial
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
_IGNORED_QUEST_TAGS = frozenset({"MAINQUEST_TAG_ANECDOTE"})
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
_DIALOG_NODE_KEYS = (
    "id nextDialogs talkRole talkRole.type talkRole.id talkContentTextMapHash "
    "talkRoleNameTextMapHash talkTitleTextMapHash talkShowType optionIcon"
)
_TALK_NODE_ATTRS = ("id", "nxt", "role", "ch", "rn", "ti", "st", "ic")
_IA_ACT_ATTRS = ("t", "d", "o", "dl", "gl", "a", "cs")
_GROUP_LINK_PREFIXES = (
    "activity",
    "gadget",
    "storyboard",
    "npc",
    "blossom",
    "furniture",
    "scenery",
)
_GET_TALK_DOC = operator.attrgetter("tid", "dlist", "tt")
_GET_TALK_NODE = operator.attrgetter(*_TALK_NODE_ATTRS)
_GET_TALK_ROLE = operator.attrgetter("t", "i")
_GET_IA_ACT = operator.attrgetter(*_IA_ACT_ATTRS)
_GET_IA_GROUPS = operator.attrgetter("groups")
_GET_Q_LINK = operator.attrgetter(
    "talk_id",
    "init_dialog",
    "next_talks",
    "begin_conds",
    "begin_cond_comb",
    "npc_ids",
    "perform_cfg",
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


def compile_mapped_struct(
    name: str,
    field_keys: Sequence[tuple[str, str | None]],
    *,
    types: Mapping[str, object] | None = None,
    required: AbstractSet[str] = frozenset(),
    extra_required: Sequence[str] = (),
) -> type[msgspec.Struct]:
    fields: list[tuple[str, object, object]] = []
    ns, used, tmap, mf = dict[str, object](), set[str](), types or {}, msgspec.field
    for attr, key in field_keys:
        if key and key not in used:
            used.add(key)
            fdef = mf(name=key) if key in required else mf(name=key, default=None)
            fields.append((attr, tmap.get(attr, object), fdef))
        else:
            ns[attr] = None
    for i, rk in enumerate(extra_required):
        if rk not in used:
            used.add(rk)
            fields.append((f"r{i}", object, mf(name=rk)))
    return msgspec.defstruct(
        name, fields, namespace=ns or None, frozen=True, gc=False, kw_only=True
    )


def make_json_decoder(target_type: object) -> msgspec.json.Decoder[object]:
    dec = cast("Callable[[object], msgspec.json.Decoder[object]]", msgspec.json.Decoder)
    return dec(target_type)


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
        oid_of = {p: reader.blob_oid(p) for p in paths}
        to_read, sched, uncached = list[str](), set[str](), dict[str, T]()
        for p in paths:
            if (oid := oid_of[p]) is None or (oid not in target and oid not in sched):
                to_read.append(p)
                if oid is not None:
                    sched.add(oid)
        for p, raw in iter_chunked_blobs(reader, to_read):
            parsed, ok = parse_blob(p, raw)
            if (oid := oid_of[p]) is not None and ok:
                target[oid] = parsed
            else:
                uncached[p] = parsed
        for p in paths:
            if (oid := oid_of[p]) is not None and oid in target:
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
    if not isinstance(v, list) or not v:
        return ()
    return tuple(dict.fromkeys(x for x in v if type(x) is int and x > 0))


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
    tag: object = None,
) -> Iterator[tuple[str, T]]:
    if (entry := ctx.mapping.sources.get(group)) is None:
        return iter(())
    fields, req = entry.fields, entry.required_element_keys

    def parse(path: str, raw: bytes) -> tuple[T, bool]:
        if (doc := decode_json_bytes(raw, context=path, version_label=ctx.version)) is None:
            return empty, False
        if not isinstance(doc, dict) or not is_active_binoutput_doc(
            doc, group, fields, required_element_keys=req
        ):
            return empty, True
        return build(doc, fields, path)

    files = list_binoutput_group_files(ctx.reader, group)
    return ctx.cache.iter_blobs(ctx.reader, files, (tag or group, _sm_key(entry)), parse)


def _parse_link(
    d: Mapping[str, object],
    ks: Sequence[str | None],
    *,
    tid_t: int | None = None,
    lt: str | None = None,
    anec: bool = False,
    gid: int | None = None,
    cid: int | None = None,
) -> dm.RawTalkLink | None:
    if (tid := _i(_g(d, ks[0]))) is None:
        return None
    raw_bc, tk, pk = _g(d, ks[4]), ks[5], ks[6]
    bcs: tuple[dm.RawBeginCond, ...] = ()
    if isinstance(raw_bc, list) and raw_bc and tk and pk:
        bcs = tuple(
            dm.RawBeginCond(
                ct,
                tuple(x if isinstance(x, str) else str(x) if type(x) is int else "" for x in pv)
                if isinstance(pv := c.get(pk), list) and pv
                else (),
            )
            for c in raw_bc
            if isinstance(c, dict) and (ct := _s(c.get(tk)))
        )
    aids: tuple[int, ...] = ()
    if anec and bcs:
        eq = "QUEST_COND_ANECDOTE_STATE_EQUALS"
        aids = tuple(
            dict.fromkeys(
                int(p0)
                for c in bcs
                if c.type == eq and c.param and is_ascii_int(p0 := c.param[0]) and int(p0) > 0
            )
        )
    init_d, npcs, nxts = _nz(_g(d, ks[1])), _pints(_g(d, ks[2])), _ints(_g(d, ks[3]))
    comb, pcfg = _s(_g(d, ks[7])), _s(_g(d, ks[8]))
    return dm.RawTalkLink(tid, init_d, tid_t, lt, npcs, aids, nxts, bcs, comb, pcfg, gid, cid)


def _build_dialog_nodes(
    raw_list: object, ks: Sequence[str | None] | None = None
) -> tuple[dm.RawDialogNode, ...]:
    if not isinstance(raw_list, list) or not raw_list or (ks is not None and ks[0] is None):
        return ()
    id_k, nd = ks[0] if ks is not None else None, dm.RawDialogNode
    nodes: list[dm.RawDialogNode] = []
    for el in raw_list:
        if ks is None:
            nid, nxt, role, ch, rn, ti, st, ic = _GET_TALK_NODE(el)
            if type(nid) is not int:
                continue
            rt, rid = _GET_TALK_ROLE(role) if role is not None else (None, None)
        elif isinstance(el, dict) and id_k is not None and type(nid := el.get(id_k)) is int:
            nxt, role = _g(el, ks[1]), _g(el, ks[2])
            rt, rid = (_g(role, ks[3]), _g(role, ks[4])) if isinstance(role, dict) else (None, None)
            ch, rn, ti, st, ic = (_g(el, k) for k in ks[5:])
        else:
            continue
        rid_s = rid if isinstance(rid, str) else str(rid) if type(rid) is int else None
        nodes.append(nd(nid, _ints(nxt), _s(rt), rid_s, _nz(ch), _nz(rn), _nz(ti), _s(st), _s(ic)))
    return tuple(nodes)


def _extract_talk_excel_links(ctx: _BinCtx) -> tuple[dm.RawTalkLink, ...]:
    tbl = sm.TALK_EXCEL_TABLE
    files = (
        sorted(p for p in ctx.reader.list_files("ExcelBinOutput") if fnmatch.fnmatchcase(p, tbl))
        if tbl in ctx.mapping.sources
        else []
    )
    if not files:
        return ()
    f, rk = ctx.mapping.get_fields(tbl), ctx.mapping.raw_key
    q_k, load_k, ks = rk(tbl, "questId"), rk(tbl, "loadType"), _fget(f, _TALK_LINK_KEYS)
    ks[0], ks[1], ks[7] = rk(tbl, "id"), rk(tbl, "initDialog"), None

    def parse_one(path: str, raw: bytes) -> tuple[tuple[dm.RawTalkLink, ...], bool]:
        out: list[dm.RawTalkLink] = []
        for row in decode_json_rows(raw, context=path, version_label=ctx.version):
            lk = _parse_link(row, ks, tid_t=_nz(row.get(q_k)), lt=_s(row.get(load_k)), anec=True)
            if lk is None:
                continue
            has_ref = lk.target_id or lk.npc_ids or lk.perform_cfg or lk.next_talks
            if has_ref or lk.begin_conds or lk.anecdote_cond_ids:
                out.append(lk)
        return tuple(out), True

    key = ("talk_excel", tuple(sorted(f.items())))
    return tuple(lk for _, b in ctx.cache.iter_blobs(ctx.reader, files, key, parse_one) for lk in b)


@lru_cache(maxsize=32)
def _talk_doc_decoder(
    tid_k: str, dlist_k: str, ttype_k: str | None, nks: tuple[str | None, ...], req: tuple[str, ...]
) -> msgspec.json.Decoder[object] | None:
    if (id_k := nks[0]) is None:
        return None
    cms = compile_mapped_struct
    role_t: object = cms("_TalkRole", (("t", nks[3]), ("i", nks[4]))) | None if nks[2] else object
    nf = tuple(zip(_TALK_NODE_ATTRS, (id_k, nks[1], nks[2], *nks[5:]), strict=True))
    nt = cms("_TalkNode", nf, types={"role": role_t}, required=frozenset(req), extra_required=req)
    df = (("tid", tid_k), ("dlist", dlist_k), ("tt", ttype_k))
    dt = {"tid": int, "dlist": GenericAlias(list, (nt,))}
    return make_json_decoder(cms("_TalkDoc", df, types=dt, required=frozenset((tid_k, dlist_k))))


def _extract_talks(
    ctx: _BinCtx, group: str, *, is_coop: bool, paths: Sequence[str] | None = None
) -> tuple[tuple[dm.RawTalk, ...], frozenset[int], frozenset[str]]:
    if (entry := ctx.mapping.sources.get(group)) is None:
        return (), frozenset(), frozenset()
    fields, req, sm_key = entry.fields, entry.required_element_keys, _sm_key(entry)
    tid_k, dlist_k = fields["talkId"], fields["dialogList"]
    ttype_k = None if is_coop else fields.get("type")
    fb_fields = {**fields, "talkId": "talkId"} if tid_k != "talkId" else None
    nks = tuple(_fget(fields, _DIALOG_NODE_KEYS, "dialogList."))
    tdec = _talk_doc_decoder(tid_k, dlist_k, ttype_k, nks, req)

    def parse(path: str, raw: bytes) -> tuple[_TalkBlobResult, bool]:
        if tdec is not None:
            try:
                tid, raw_dl, tt = _GET_TALK_DOC(tdec.decode(raw.removeprefix(UTF8_BOM_BYTES)))
                if raw_dl:
                    nodes = _build_dialog_nodes(raw_dl)
                    return ((cast("int", tid), _s(tt), nodes) if nodes else None), True
            except msgspec.DecodeError:
                pass
        if (doc := decode_json_bytes(raw, context=path, version_label=ctx.version)) is None:
            return None, False
        if not isinstance(doc, dict):
            return None, True
        active, eff_k = fields, tid_k
        if fb_fields and _i(doc.get(tid_k)) is None and _i(doc.get("talkId")) is not None:
            active, eff_k = fb_fields, "talkId"
        if not is_active_binoutput_doc(doc, group, active, required_element_keys=req):
            if is_active_binoutput_doc(doc, group, active, required_element_keys=()):
                return _RejectedTalk(_i(doc.get(eff_k))), True
            if any(k != "talks" and is_strict_dict_list(v) and v for k, v in doc.items()):
                return _RejectedTalk(_i(doc.get(tid_k)) or _i(doc.get("talkId"))), True
            return None, True
        tid_d, nodes_d = _i(doc.get(eff_k)), _build_dialog_nodes(doc.get(dlist_k), nks)
        res = (tid_d, _s(_g(doc, ttype_k)), nodes_d) if tid_d is not None and nodes_d else None
        return res, True

    all_p = list(paths if paths is not None else list_binoutput_group_files(ctx.reader, group))
    sub_ids = {
        p: int(ps[0])
        for p in (all_p if is_coop else ())
        if len(ps := p.rsplit("/", 1)[-1].removesuffix(".json").split("_")) == 2
        and all(map(is_ascii_int, ps))
    }
    talks, rej_ids, rej_paths = list[dm.RawTalk](), set[int](), set[str]()
    target_p = list(sub_ids) if is_coop else all_p
    for path, item in ctx.cache.iter_blobs(
        ctx.reader, target_p, ("coop", sm_key), parse, ordinary_key=None if is_coop else sm_key
    ):
        if isinstance(item, _RejectedTalk):
            rej_paths.add(path)
            if item.talk_id is not None:
                rej_ids.add(item.talk_id)
        elif item is not None:
            tt, cs = ("COOP", sub_ids[path]) if is_coop else (item[1], None)
            talks.append(dm.RawTalk(item[0], path, tt, cs, item[2]))
    return tuple(talks), frozenset(rej_ids), frozenset(rej_paths)


def _extract_quest_binoutputs(ctx: _BinCtx) -> dict[int, dm.RawQuestBinOutput]:
    sub_keys = (
        "subId order descTextMapHash stepDescTextMapHash showType "
        "finishCond finishCond.type finishCond.param exclusiveNpcList"
    )
    log_w, v = logger.warning, ctx.version

    def build(
        doc: dict[str, object], f: Mapping[str, str], path: str
    ) -> tuple[dm.RawQuestBinOutput | None, bool]:
        if (qid := _i(doc.get(f["id"]))) is None or not isinstance(
            raw_subs := doc.get(f["subQuests"]), list
        ):
            return None, True
        sid_k, ord_k, d_k, sd_k, st_k, fc_k, ft_k, fp_k, en_k = _fget(f, sub_keys, "subQuests.")
        subs, seen, had_dup = list[dm.RawSubquest](), set[int](), False
        for rs in raw_subs:
            if not isinstance(rs, dict) or (sid := _i(_g(rs, sid_k))) is None:
                continue
            if sid in seen:
                had_dup = True
                log_w("[%s] Duplicate subId %d in quest %d (%s); keeping first", v, sid, qid, path)
                continue
            seen.add(sid)
            fcs: tuple[dm.RawFinishCond, ...] = ()
            if isinstance(rfcs := _g(rs, fc_k), list) and rfcs:
                fcs = tuple(
                    dm.RawFinishCond(ct, _ints(_g(c, fp_k)))
                    for c in rfcs
                    if isinstance(c, dict) and (ct := _s(_g(c, ft_k)))
                )
            ov, d, sd = _g(rs, ord_k), _nz(_g(rs, d_k)), _nz(_g(rs, sd_k))
            st, en = _s(_g(rs, st_k)), _pints(_g(rs, en_k))
            subs.append(dm.RawSubquest(sid, ov if type(ov) is int else 0, d, sd, st, fcs, en))
        tks, raw_t = _fget(f, _TALK_LINK_KEYS, "talks."), _g(doc, f.get("talks"))
        qtalks = tuple(
            dm.RawQuestTalkLink(*_GET_Q_LINK(x))
            for rt in (raw_t if isinstance(raw_t, list) else ())
            if isinstance(rt, dict) and (x := _parse_link(rt, tks)) is not None
        )
        fs_npcs: tuple[int, ...] = ()
        if isinstance(rfs := _g(doc, f.get("freeStyleDic")), dict) and rfs:
            fs_npcs = tuple(
                dict.fromkeys(
                    int(k) for k in rfs if isinstance(k, str) and is_ascii_int(k) and int(k) > 0
                )
            )
        dl = _g(doc, f.get("dialogList"))
        nodes = _build_dialog_nodes(dl, _fget(f, _DIALOG_NODE_KEYS, "dialogList."))
        return dm.RawQuestBinOutput(qid, tuple(subs), qtalks, nodes, fs_npcs), not had_dup

    out: dict[int, dm.RawQuestBinOutput] = {}
    for path, qb in _iter_active_docs(ctx, sm.BINOUTPUT_QUEST_GROUP, build, None, "quests"):
        if qb is None:
            continue
        if qb.id in out:
            log_w("[%s] Duplicate quest id %d in %s; keeping earlier definition", v, qb.id, path)
        else:
            out[qb.id] = qb
    return out


def _extract_group_links(
    ctx: _BinCtx,
    group: str,
    doc_f: str | None = None,
    item_f: str | None = None,
    req_tgt: bool = True,
) -> tuple[dm.RawTalkLink, ...]:
    def build(
        doc: dict[str, object], f: Mapping[str, str], _p: str
    ) -> tuple[tuple[dm.RawTalkLink, ...], bool]:
        doc_tid = _nz(doc.get(f[doc_f])) if doc_f else None
        if (doc_f and doc_tid is None) or not isinstance(raw_t := doc.get(f["talks"]), list):
            return (), True
        gid, cid = _nz(_g(doc, f.get("groupId"))), _nz(_g(doc, f.get("configId")))
        ks, it_k = _fget(f, _TALK_LINK_KEYS, "talks."), f[item_f] if item_f else None
        return tuple(
            lk
            for rt in raw_t
            if isinstance(rt, dict)
            and ((tid_t := doc_tid if doc_f else _nz(_g(rt, it_k))) is not None or not req_tgt)
            and (lk := _parse_link(rt, ks, tid_t=tid_t, gid=gid, cid=cid))
        ), True

    batches = _iter_active_docs(ctx, group, build, (), ("group", group, req_tgt))
    return tuple(lk for _, batch in batches for lk in batch)


def _extract_blossom_links(ctx: _BinCtx) -> tuple[dm.RawTalkLink, ...]:
    def build(
        doc: dict[str, object], f: Mapping[str, str], _p: str
    ) -> tuple[dm.RawTalkLink | None, bool]:
        if doc.get(f["loadType"]) != "TALK_BLOSSOM":
            return None, True
        ks = _fget(f, _TALK_LINK_KEYS)
        ks[3] = ks[8] = None
        lk = _parse_link(doc, ks, lt="TALK_BLOSSOM")
        return (lk if lk is not None and lk.npc_ids else None), True

    docs = _iter_active_docs(ctx, sm.BINOUTPUT_BLOSSOM_GROUP, build, None, "blossom")
    return tuple(lk for _, lk in docs if lk)


def _extract_codex_quests(ctx: _BinCtx) -> dict[int, dm.RawCodexQuest]:
    ik_spec = (
        "itemId nextItemId nextItemIdList cutsceneIndex "
        "itemType speakerText speakerText.textType dialogs"
    )

    def build(
        doc: dict[str, object], f: Mapping[str, str], _p: str
    ) -> tuple[dm.RawCodexQuest | None, bool]:
        if (qid := _i(doc.get(f["mainQuestId"]))) is None or not isinstance(
            raw_subs := doc.get(f["subQuests"]), list
        ):
            return None, True
        st_k, st_id_k, items_k = _fget(f, "subQuestTitle subQuestTitle.textId items", "subQuests.")
        ik, nk, nlk, ck, itk, spk, stk, dk = _fget(f, ik_spec, "subQuests.items.")
        sk, dtk, dnk = _fget(f, "soundId soundType nextItemId", "subQuests.items.dialogs.")
        subs, has_p, has_m, rci = list[dm.RawCodexSubquest](), False, False, dm.RawCodexItem
        for rs in raw_subs:
            if not isinstance(rs, dict):
                continue
            thash = _nz(_g(td, st_id_k)) if isinstance(td := _g(rs, st_k), dict) else None
            items: list[dm.RawCodexItem] = []
            for ri in raw_it if isinstance(raw_it := _g(rs, items_k), list) else ():
                if not isinstance(ri, dict) or (iid := _i(_g(ri, ik))) is None:
                    continue
                has_m |= _g(ri, itk) == "SingleDialogGender"
                has_p |= isinstance(sp := _g(ri, spk), dict) and _g(sp, stk) == "SpeakerPlayer"
                nids = [n for n in (_nz(_g(ri, nk)), *_ints(_g(ri, nlk))) if n]
                dlgs: list[dm.RawCodexDialog] = []
                for rd in raw_dl if isinstance(raw_dl := _g(ri, dk), list) else ():
                    if isinstance(rd, dict) and (sid := _nz(_g(rd, sk))) is not None:
                        if (dn := _nz(_g(rd, dnk))) is not None:
                            nids.append(dn)
                        dlgs.append(dm.RawCodexDialog(sid, _g(rd, dtk) == "Reminder"))
                items.append(rci(iid, tuple(dict.fromkeys(nids)), _nz(_g(ri, ck)), tuple(dlgs)))
            subs.append(dm.RawCodexSubquest(thash, tuple(items)))
        return dm.RawCodexQuest(qid, tuple(subs), has_p, has_m), True

    out: dict[int, dm.RawCodexQuest] = {}
    docs = _iter_active_docs(ctx, sm.BINOUTPUT_CODEX_QUEST_GROUP, build, None, "codex_quests")
    for _, cq in docs:
        if cq is not None:
            out.setdefault(cq.quest_id, cq)
    return out


def _extract_cutscenes(ctx: _BinCtx) -> dict[int, CutsceneConfig]:
    def build(
        doc: dict[str, object], f: Mapping[str, str], path: str
    ) -> tuple[tuple[int, CutsceneConfig] | None, bool]:
        stem = path.rsplit("/", 1)[-1].removesuffix(".json")
        if not is_ascii_int(stem) or not isinstance(norm := doc.get(f["normal"]), dict):
            return None, True
        if not isinstance(vc := norm.get(f["normal.videoConfig"]), dict):
            return None, True
        ks = _fget(f, "subtitleId subtitleIdOther videoName videoNameOther", "normal.videoConfig.")
        sids = tuple(dict.fromkeys(sid for k in ks[:2] if (sid := _nz(_g(vc, k)))))
        stems = tuple(
            dict.fromkeys(
                s[:-4] if s.lower().endswith(".usm") else s
                for k in ks[2:]
                if isinstance(rn := _g(vc, k), str) and (s := rn.rsplit("/", 1)[-1])
            )
        )
        return ((int(stem), (sids, stems)) if sids or stems else None), True

    out: dict[int, CutsceneConfig] = {}
    for _, item in _iter_active_docs(ctx, sm.BINOUTPUT_CUTSCENE_GROUP, build, None, "cutscenes"):
        if item is not None:
            out.setdefault(item[0], item[1])
    return out


def _story_state2_subs(cond: object) -> list[int]:
    if not isinstance(cond, dict):
        return []
    q = cond.get("questId")
    ok = type(q) is int and cond.get("state") == 2 and "ACT_NOT_EQUAL" not in cond.values()
    out: list[int] = [q] if ok else []
    for sub in cl if isinstance(cl := cond.get("condList"), list) else ():
        out.extend(_story_state2_subs(sub))
    return out


def _walk_story_graph(
    items: Sequence[object],
    mqid: int,
    keys: tuple[str, str, str | None, str | None],
    sh: list[tuple[int, int, int]],
    ph: list[tuple[int, int]],
) -> list[int]:
    pay_k, ntid_k, ntype_k, items_k = keys
    nodes: dict[int, dict[str, object]] = {}
    out_e: dict[int, list[tuple[int, tuple[int, ...] | None]]] = {}
    node_fg, node_nested, all_fgs = dict[int, int](), dict[int, list[int]](), list[int]()
    for it in items:
        if not isinstance(it, dict):
            continue
        p, fg = it.get(pay_k), None
        if isinstance(p, dict) and _g(p, ntype_k) != "STORY_NARRATOR_TYPE_NPC":
            v = p.get(ntid_k)
            if type(v) is int and v >= 1000 and mqid in (v // 100, v // 1000, v // 10000):
                fg = v
                all_fgs.append(fg)
        nfgs: list[int] = []
        if isinstance(ns := _g(it, items_k), list):
            nfgs = _walk_story_graph(ns, mqid, keys, sh, ph)
            all_fgs.extend(nfgs)
        if type(src := it.get("source")) is int and type(tgt := it.get("target")) is int:
            c = it.get("condition")
            edge = (tgt, tuple(_story_state2_subs(c)) if isinstance(c, dict) else None)
            out_e.setdefault(src, []).append(edge)
        elif type(nid := it.get("id")) is int:
            nodes[nid] = it
            if fg is not None:
                node_fg[nid] = fg
            if nfgs:
                node_nested[nid] = nfgs
    mapped: set[int] = set()
    for elist in out_e.values() if node_fg or node_nested else ():
        for tid, subs in elist:
            for sub_id in subs or ():
                seen, queue, oidx = set[int](), [tid], 0
                for cur in queue:
                    if cur in seen:
                        continue
                    seen.add(cur)
                    for fg in ([node_fg[cur]] if cur in node_fg else []) + node_nested.get(cur, []):
                        sh.append((fg, sub_id, oidx))
                        mapped.add(fg)
                        oidx += 1
                    queue.extend(nt for nt, ns in out_e.get(cur, ()) if not ns or sub_id in ns)
    for node in nodes.values() if node_nested else ():
        if not any(isinstance(v, str) and v in _STORY_BOUNDARY_EFFECTORS for v in node.values()):
            continue
        rsubs = [
            sv
            for v in node.values()
            if isinstance(v, dict)
            for sv in v.values()
            if type(sv) is int and mqid in (sv // 100, sv // 1000)
        ]
        for k, rn in node.items() if rsubs else ():
            if k != "id" and type(rn) is int and rn in node_nested:
                for oidx, fg in enumerate(node_nested[rn]):
                    if fg not in mapped:
                        sh.extend((fg, sid, oidx) for sid in rsubs)
    uncond = {nid: [nt for nt, ns in es if ns is None] for nid, es in out_e.items()}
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


def _extract_story_quest_data(ctx: _BinCtx) -> dict[int, dm.RawStoryQuestData]:
    if (entry := ctx.mapping.sources.get(sm.BINOUTPUT_STORY_GROUP)) is None:
        return {}
    f = entry.fields
    pay_k, ntid_k, ntype_k = _fget(
        f, "payload payload.narratorTalkId payload.narratorType", "graphContainer.graphs.items."
    )
    if pay_k is None or ntid_k is None:
        return {}
    mq_k, mqid_k = _fget(f, "mainQuestContainer mainQuestContainer.mainQuestId")
    gc_k = f.get("graphContainer")
    g_k, items_k = _fget(f, "graphs graphs.items", "graphContainer.")
    wkeys = (pay_k, ntid_k, ntype_k, items_k)

    def build(
        doc: dict[str, object], _f: Mapping[str, str], _p: str
    ) -> tuple[_ParsedStoryBlob | None, bool]:
        m, gc = _g(doc, mq_k), _g(doc, gc_k)
        if not isinstance(m, dict) or (mqid := _i(_g(m, mqid_k))) is None or mqid <= 0:
            return None, True
        if not isinstance(gc, dict) or not isinstance(graphs := _g(gc, g_k), list):
            return None, True
        sh, ph = list[tuple[int, int, int]](), list[tuple[int, int]]()
        for g in graphs:
            if isinstance(g, dict) and isinstance(items := _g(g, items_k), list):
                _walk_story_graph(items, mqid, wkeys, sh, ph)
        return ((mqid, tuple(sh), tuple(ph)) if sh or ph else None), True

    sub_q: dict[int, dict[int, list[tuple[int, int]]]] = {}
    pair_q: dict[int, list[tuple[int, int]]] = {}
    for _, ps in _iter_active_docs(ctx, sm.BINOUTPUT_STORY_GROUP, build, None, "story"):
        if ps is None:
            continue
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
    grp_k: str, act_keys: tuple[str | None, ...]
) -> tuple[type[msgspec.Struct], msgspec.json.Decoder[object], tuple[tuple[str, str], ...]]:
    act_t = compile_mapped_struct("_IaAct", tuple(zip(_IA_ACT_ATTRS, act_keys, strict=True)))
    gt: object = GenericAlias(list, (GenericAlias(list, (act_t,)),)) | None
    doc_t = compile_mapped_struct("_IaDoc", (("groups", grp_k),), types={"groups": gt})
    kps = tuple((fi.name, fi.encode_name) for fi in msgspec.structs.fields(act_t))
    return act_t, make_json_decoder(doc_t), kps


def collect_interaction_paths(
    reader: SnapshotReader, raw: dm.RawDialogueSnapshot
) -> dict[str, list[str]]:
    ref_tids = {t.talk_id for t in raw.ordinary_talks} | {
        qt.talk_id for qb in raw.quest_binoutputs.values() for qt in qb.talks
    }
    p2c, seen = dict[str, list[str]](), set[str]()
    cfgs = (
        *(qt.perform_cfg for qb in raw.quest_binoutputs.values() for qt in qb.talks),
        *(lk.perform_cfg for a in _GROUP_LINK_PREFIXES for lk in getattr(raw, f"{a}_group_links")),
        *(lk.perform_cfg for lk in raw.talk_excel_links if lk.talk_id in ref_tids),
    )
    for cfg in cfgs:
        if cfg and cfg not in seen:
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
    oth_k = d_o if (d_o := f.get("group.dialogIDOther")) and d_o != did_k else None
    dlist_k, glist_k, aid_k, cs_k = _fget(
        f, "dialogIDList grpIDList audioDialogID cutsceneIndex", "group."
    )
    act_t, dec, kps = _ia_doc_decoder(grp_k, (type_k, did_k, oth_k, dlist_k, glist_k, aid_k, cs_k))

    def build_groups(raw_groups: Sequence[Sequence[object]]) -> dm.RawInterActionInfo | None:
        groups, has_branch = list[tuple[tuple[int, bool], ...]](), False
        qbin_ids, cs_ids = set[int](), dict[int, None]()
        for grp in raw_groups:
            entries: list[tuple[int, bool]] = []
            for act in grp:
                at, did, oth, dl, gl, aid, cs = _GET_IA_ACT(act)
                if at not in _IA_RELEVANT_TYPES:
                    continue
                is_oth = at in _IA_OTHER_DIALOG_TYPES
                if is_oth or at in _IA_DIALOG_TYPES:
                    eff = oth if is_oth and type(oth) is int and oth > 0 else did
                    for v in (eff, aid) if is_oth and aid != eff else (eff,):
                        if type(v) is int and v > 0:
                            entries.append((v, False))
                            qbin_ids.add(v)
                elif at in _IA_BRANCH_TYPES:
                    has_branch = True
                elif at == "DIALOG_SELECT" and dlist_k:
                    dids = [x for x in _ints(dl) if x > 0]
                    has_branch |= len(dids) > 1 or bool(glist_k and len(set(_ints(gl))) > 1)
                    entries.extend((d, True) for d in dids)
                    qbin_ids.update(dids)
                elif at == "CUTSCENE" and type(cs) is int and cs > 0:
                    cs_ids[cs] = None
            if entries:
                groups.append(tuple(entries))
        if not groups and not cs_ids:
            return None
        return dm.RawInterActionInfo(tuple(groups), has_branch, frozenset(qbin_ids), tuple(cs_ids))

    def parse(path: str, raw: bytes) -> tuple[dm.RawInterActionInfo | None, bool]:
        try:
            rg = _GET_IA_GROUPS(dec.decode(raw.removeprefix(UTF8_BOM_BYTES)))
            return (build_groups(cast("list[list[object]]", rg)) if rg else None), True
        except msgspec.DecodeError:
            parsed = decode_json_bytes(raw, context=path, version_label=version_label)
            if parsed is None:
                return None, False
            rg = parsed.get(grp_k) if isinstance(parsed, dict) else None
            if not is_strict_dict_list_list(rg):
                return None, True
            gs = [[act_t(**{a: ad.get(k) for a, k in kps}) for ad in g] for g in rg]
            return build_groups(gs), True

    cache = blob_cache or DialogueBlobCache()
    it = cache.iter_blobs(dialogue_reader, paths, ("interaction_v2", _sm_key(entry)), parse)
    return {p: info for p, info in it if info is not None}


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


def _load_global_nodes(ctx: _BinCtx) -> tuple[dm.RawDialogNode, ...]:
    p = sm.GLOBAL_DIALOG_PATH
    if (
        not ctx.reader.has_file(p)
        or (e := ctx.mapping.sources.get(sm.BINOUTPUT_TALK_GROUP)) is None
    ):
        return ()
    f, nks = e.fields, _fget(e.fields, _DIALOG_NODE_KEYS, "dialogList.")

    def load() -> tuple[dm.RawDialogNode, ...] | None:
        doc = decode_json_bytes(ctx.reader.read_bytes(p), context=p, version_label=ctx.version)
        if doc is None:
            return None
        return _build_dialog_nodes(doc.get(f["dialogList"]), nks) if isinstance(doc, dict) else ()

    return ctx.cache.get_or_load(ctx.reader, p, ("global_dialog", _sm_key(e)), load) or ()


def _extract_non_ordinary(ctx: _BinCtx, for_baseline: bool) -> RawNonOrdinaryBinOutput:
    coop, inact_ids, inact_paths = _extract_talks(ctx, sm.BINOUTPUT_TALK_COOP_GROUP, is_coop=True)
    gl = _extract_group_links
    return RawNonOrdinaryBinOutput(
        coop,
        _extract_quest_binoutputs(ctx),
        _extract_codex_quests(ctx),
        {} if for_baseline else _extract_story_quest_data(ctx),
        {} if for_baseline else _extract_cutscenes(ctx),
        _load_global_nodes(ctx),
        gl(ctx, sm.BINOUTPUT_ACTIVITY_GROUP, "activityId"),
        gl(ctx, sm.BINOUTPUT_GADGET_GROUP, None, "talks.questId", False),
        gl(ctx, sm.BINOUTPUT_STORYBOARD_GROUP, None, "talks.questId"),
        gl(ctx, sm.BINOUTPUT_NPC_GROUP, "npcId"),
        _extract_blossom_links(ctx),
        gl(ctx, sm.BINOUTPUT_FURNITURE_GROUP, "furnitureId"),
        gl(ctx, sm.BINOUTPUT_SCENERY_GROUP, "sceneryId"),
        tuple(sorted(inact_ids)),
        tuple(sorted(inact_paths)),
    )


def extract_non_ordinary_binoutput(
    dialogue_reader: SnapshotReader,
    field_mapping: sm.FieldMapping,
    *,
    version_label: str,
    blob_cache: DialogueBlobCache | None = None,
    for_baseline: bool = False,
) -> RawNonOrdinaryBinOutput:
    ctx = _BinCtx(dialogue_reader, field_mapping, version_label, blob_cache or DialogueBlobCache())
    return _extract_non_ordinary(ctx, for_baseline)


def _load_excel(
    ctx: _BinCtx,
    tbl: str,
    spec: str,
    ctor: Callable[..., object] | None = None,
    *,
    req: bool = True,
    n: int = 0,
    skip_disuse: bool = False,
) -> object:
    empty: object = () if n else {}
    if tbl not in ctx.mapping.sources or not ctx.reader.has_file(tbl):
        return empty
    fm = ctx.mapping.get_fields(tbl)
    ps = [
        (fm.get(c[:-1]) if c.endswith("?") else ctx.mapping.raw_key(tbl, c), _COERCERS[t])
        for x in spec.split()
        for c, t in (x.split(":"),)
    ]

    def parse() -> object:
        rows = decode_json_rows(ctx.reader.read_bytes(tbl), context=tbl, version_label=ctx.version)
        vals = (tuple(fn(_g(r, k)) for k, fn in ps) for r in rows)
        if ctor is None:
            return {r[0]: r[1] for r in vals if type(r[0]) is int and r[1]}
        if n:
            return tuple(
                ctor(*(r[:-1] if skip_disuse else r))
                for r in vals
                if (not skip_disuse or not r[-1])
                and all(v is not None and (type(v) is not tuple or bool(v)) for v in r[:n])
            )
        return {r[0]: ctor(*r) for r in vals if type(r[0]) is int}

    key = ("excel", tbl, tuple(k for k, _ in ps))
    res = ctx.cache.get_or_load(ctx.reader, tbl, key, parse, cached=req)
    return empty if res is None else res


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
    pr, dr, fm = primary_reader, dialogue_reader, field_mapping
    cache = blob_cache or DialogueBlobCache()
    pctx, dctx = _BinCtx(pr, fm, version_label, cache), _BinCtx(dr, fm, version_label, cache)
    ld = partial(_load_excel, pctx)
    kw: dict[str, object] = {}
    if include_speaker_tables or for_baseline:
        s = "id:i nameTextMapHash:nz jsonName?:s invisiable?:b isDaily?:b isActivityDailyNpc?:b"
        kw["npcs"] = ld(sm.NPC_TABLE, s, dm.RawNpc, req=False)
    if include_speaker_tables:
        kw["avatars"] = ld(sm.AVATAR_TABLE, "id:i nameTextMapHash:nz", dm.RawAvatar, req=False)
        s = "eventID:i eventType:s avatarID:nz furnitureSuitID:nz talkID?:nz"
        kw["homeworld_events"] = ld(sm.HOMEWORLD_EVENT_TABLE, s, dm.RawHomeWorldEvent, n=4)
        s = "suiteID:i suiteNameTextMapHash:nz suiteDescTextMapHash?:nz"
        kw["furniture_suites"] = ld(sm.FURNITURE_SUITE_TABLE, s, dm.RawFurnitureSuite)
        kw["gadgets"] = ld(sm.GADGET_TABLE, "id:i nameTextMapHash:nz", dm.RawGadget, req=False)
    s = "npcID:i avatarID?:nz furnitureID?:nz talkIDs?:pi"
    kw["homeworld_npcs"] = ld(sm.HOMEWORLD_NPC_TABLE, s, dm.RawHomeWorldNpc)
    s = "id:i nameTextMapHash:nz descTextMapHash?:nz"
    kw["homeworld_furniture"] = ld(sm.HOMEWORLD_FURNITURE_TABLE, s, dm.RawHomeWorldFurniture)
    s = "sceneryId:i activityCondId:i0 questIdList:it"
    kw["quest_primary_scenery"] = ld(sm.QUEST_PRIMARY_SCENERY_TABLE, s, dm.RawQuestPrimaryScenery)
    s = (
        "id:i chapterId:nz series:nz type:s mainQuestTag:tag showType?:s activityId:nz "
        "suggestTrackMainQuestList:it titleTextMapHash:nz descTextMapHash:nz"
    )
    kw["quests"] = ld(sm.MAIN_QUEST_TABLE, s, dm.RawQuest)
    s = (
        "id:i beginQuestId:nz endQuestId:nz style:s groupId?:nz "
        "chapterImageTitleTextMapHash?:nz chapterTitleTextMapHash:nz chapterNumTextMapHash:nz"
    )
    kw["chapters"] = ld(sm.CHAPTER_TABLE, s, dm.RawChapter)
    kw["activities"] = ld(sm.NEW_ACTIVITY_TABLE, "activityId:i nameTextMapHash:nz", dm.RawActivity)
    s = "activityType:nz questIdList:it"
    kw["activity_quests"] = ld(sm.NEW_ACTIVITY_MAIN_QUEST_TABLE, s, dm.RawActivityQuest, n=2)
    s = "id:i storyboardIds:it titleTextMapHash:nz descTextMapHash:nz"
    kw["anecdotes"] = ld(sm.ANECDOTE_TABLE, s, dm.RawAnecdote)
    s = "id:i nextReminderId:nz speakerTextMapHash:nz contentTextMapHash:nz"
    kw["reminders"] = ld(sm.REMINDER_TABLE, s, dm.RawReminder, n=1)
    s = "chapterId:nz parentQuestId:nz sortOrder:i isDisuse?:b"
    kw["quest_codex"] = ld(sm.QUEST_CODEX_TABLE, s, dm.RawQuestCodexEntry, n=3, skip_disuse=True)
    kw["quest_pre_quests"] = ld(sm.MAIN_QUEST_FMT_RELATE_TABLE, "mainQuestID:nz preMainQuestIds:pi")
    if include_ordinary_talks:
        ord_talks, inact_ids, inact_paths = _extract_talks(
            dctx, sm.BINOUTPUT_TALK_GROUP, is_coop=False
        )
    else:
        ord_talks, inact_ids, inact_paths = (), frozenset(), frozenset()
    other = _extract_non_ordinary(dctx, for_baseline)
    loc_subs = {} if for_baseline else extract_localization_subtitle_map(pr, fm)
    skip = {"cutscenes", "inactive_coop_talk_ids", "inactive_coop_talk_paths"}
    nf = RawNonOrdinaryBinOutput.__struct_fields__
    kw.update((a, getattr(other, a)) for a in nf if a not in skip)
    cs_subs = {
        cid: dm.RawCutsceneSubtitle(cid, ks)
        for cid, (sids, stems) in other.cutscenes.items()
        if (ks := tuple(dict.fromkeys(loc_subs[i] for i in sids if i in loc_subs)) or stems)
    }
    kw.update(
        ordinary_talks=ord_talks,
        cutscene_subtitles=cs_subs,
        talk_excel_links=_extract_talk_excel_links(pctx),
        inactive_talk_ids=frozenset((*inact_ids, *other.inactive_coop_talk_ids)),
        inactive_talk_paths=frozenset((*inact_paths, *other.inactive_coop_talk_paths)),
    )
    ctor = cast("Callable[..., dm.RawDialogueSnapshot]", dm.RawDialogueSnapshot)
    snap = ctor(version=version_label, **kw)
    if (
        include_interaction_orders
        and not for_baseline
        and sm.BINOUTPUT_INTERACTION_GROUP in fm.sources
        and (p2c := collect_interaction_paths(dr, snap))
    ):
        by_path = extract_interaction_infos_for_paths(
            dr, fm, sorted(p2c), version_label=version_label, blob_cache=cache
        )
        if ia := {cfg: info for p, info in by_path.items() for cfg in p2c[p]}:
            return msgspec.structs.replace(snap, interaction_infos=ia)
    return snap
