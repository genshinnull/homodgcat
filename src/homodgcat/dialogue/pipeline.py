from __future__ import annotations

import itertools
import operator
import re
import sqlite3
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import Future, ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import msgspec

from homodgcat.bundle.models import CODE_TO_LOCALE
from homodgcat.config.models import SubstitutionTable
from homodgcat.core.codec import dump_msgpack, load_msgpack
from homodgcat.core.logging import spawn_executor
from homodgcat.core.resources import resolve_build_concurrency
from homodgcat.core.types import UTF8_BOM_BYTES, Channel, Locale, is_ascii_int
from homodgcat.core.version import parse_version
from homodgcat.dialogue import assembler as asm
from homodgcat.dialogue import dedup_link as dl
from homodgcat.dialogue import extractors as ex
from homodgcat.dialogue import models as dm
from homodgcat.dialogue import voice as dv
from homodgcat.schemas import helpers as sh
from homodgcat.schemas import models as sm
from homodgcat.schemas.loader import mapping_version_label, resolve_field_mapping
from homodgcat.sources import timeline as tl
from homodgcat.sources.base import DIALOGUE_TREE_PATHS, SnapshotReader, read_bytes_batch
from homodgcat.sources.git_reader import GitRepoSession, GitSnapshotReader
from homodgcat.text.normalize import normalize_text

type SchemasInput = Path | str | Mapping[int, sm.FieldMapping] | Mapping[str, sm.FieldMapping]
type PreloadedBootInput = (
    Mapping[Channel, sm.CoreSchemaBootData] | Mapping[str, sm.CoreSchemaBootData]
)
type _IntTextMaps = tuple[dict[int, str], ...]
type _TextBundle = tuple[_IntTextMaps, _IntTextMaps, dict[str, str], dict[str, str]]
type _MetaInputs = tuple[
    dict[str, str], dict[str, str], dict[str, str], dict[str, str], tuple[str, ...]
]
type _DocMap = Mapping[str, int]
type _DocIds = Mapping[Locale, _DocMap]
type _WorkKind = Literal["side", "ord", "voice", "prev", "ia", "preasm"]
type _WorkArg = list[str] | SubstitutionTable | str | None
type _IaWork = tuple[dict[str, list[str]], list[str], list[Future[str]]]
type _Raw = dm.RawDialogueSnapshot
type _Base = dm.DialogueBaselineSnapshot
type _Res = dm.DialogueBuildResult
type _State = dm.DialogueExtractionState
type _Voice = tuple[dm.DialogueVoiceEntry, ...]

_TM_INT_DEC = msgspec.json.Decoder(dict[int, str])
_DOC_DEC = msgspec.json.Decoder(dict[str, object])
_ROWS_DEC = msgspec.json.Decoder(list[dict[str, object]])
_TM_RES: dict[Locale, tuple[re.Pattern[str], re.Pattern[str]]] = {
    loc: (
        re.compile(rf"^Text(?:Map)?{loc}(?:_\d+)?\.json$"),
        re.compile(rf"^(?:Text(?:Map)?_Medium_?{loc}|Text(?:Map)?{loc}_Medium)(?:_\d+)?\.json$"),
    )
    for loc in ("CHS", "EN")
}
_PRIMARY_TREES = ("TextMap", "ExcelBinOutput", "Subtitle")
_TEXTMAP_ONLY_TREES = ("TextMap", "ExcelBinOutput")
_MIN_PARALLEL_TALKS = 500
_STRIP_LEAD = frozenset("{<#\\\r\n\t \u00a0\ufeff\u200b\u200c\u200d\u2060\u3000")
_STRIP_TRAIL = frozenset("}>\r\n\t \u00a0\ufeff\u200b\u200c\u200d\u2060\u3000")
_GET_CONTENT_HASH = operator.attrgetter("content_hash")


def _is_fast_nonempty_text(value: str, *, is_chs: bool) -> bool:
    lead = value[0]
    if (is_chs and "\u4e00" <= lead <= "\u9fff") or (
        lead not in _STRIP_LEAD and not lead.isspace()
    ):
        return True
    if len(value) < 2:
        return False
    if lead == "#" and value[1] not in _STRIP_LEAD and not value[1].isspace():
        return True
    tail = value[-1]
    return tail not in _STRIP_TRAIL and not tail.isspace() and (tail != "n" or value[-2] != "\\")


class _WorkerSpec(msgspec.Struct, frozen=True):
    spec: tl.SnapshotReaderSpec
    version_label: str
    field_mapping: sm.FieldMapping


class _ExtractedSide(msgspec.Struct, frozen=True, array_like=True, omit_defaults=True):
    raw: _Raw
    voice: _Voice = ()


class _OrdTalksRes(msgspec.Struct, frozen=True, array_like=True, omit_defaults=True):
    talks: tuple[dm.RawTalk, ...]
    inact_ids: frozenset[int]
    inact_paths: frozenset[str]


class _PreasmRelTask(msgspec.Struct, frozen=True, array_like=True, omit_defaults=True):
    raw: _Raw
    valid: frozenset[int]
    meta: _MetaInputs
    subs: SubstitutionTable
    voice: _Voice


class _PreasmRelRes(msgspec.Struct, frozen=True, array_like=True, omit_defaults=True):
    prebuilt: _Res
    derived: _Base


@dataclass(slots=True, frozen=True)
class _Side:
    primary: SnapshotReader
    dialogue: SnapshotReader
    version_label: str
    field_mapping: sm.FieldMapping
    git: _WorkerSpec | None


@dataclass(slots=True, frozen=True)
class _RunOpts:
    subs: SubstitutionTable
    preassemble: bool
    max_workers: int | None
    executor: ProcessPoolExecutor | None
    preloaded_boot: PreloadedBootInput | None


def read_channel_doc_ids(
    conn: sqlite3.Connection, channel: Channel, text_source: int
) -> dict[Locale, dict[str, int]]:
    flag = "in_latest_beta" if channel == "BETA" else "in_latest_rel"
    out: dict[Locale, dict[str, int]] = {"CHS": {}, "EN": {}}
    sql = f"SELECT locale, text_key, doc_id FROM text_records WHERE text_source = ? AND {flag} = 1"
    for loc_raw, tk, doc_id in conn.execute(sql, (text_source,)):
        if (loc := CODE_TO_LOCALE.get(int(loc_raw))) is not None:
            out[loc][str(tk)] = int(doc_id)
    return out


def _resolve_docs(
    prim: _DocIds | None, leg: _DocIds | None, chs: _DocMap | None, en: _DocMap | None
) -> tuple[_DocMap | None, _DocMap | None]:
    if (src := prim if prim is not None else leg) is None:
        return chs, en
    return (src["CHS"] if chs is None else chs), (src["EN"] if en is None else en)


def _require_docs(
    caller: str, prim: _DocIds | None, leg: _DocIds | None, chs: _DocMap | None, en: _DocMap | None
) -> tuple[_DocMap, _DocMap]:
    dc, de = _resolve_docs(prim, leg, chs, en)
    if dc is None or de is None:
        raise ValueError(
            f"{caller} requires textmap_doc_ids, or both doc_id_by_key_chs and doc_id_by_key_en"
        )
    return dc, de


def _list_tm_paths(reader: SnapshotReader, locale: Locale) -> list[str]:
    files = [p for p in sorted(reader.list_files("TextMap")) if p.startswith("TextMap/")]
    return [p for pat in _TM_RES[locale] for p in files if pat.match(p.rsplit("/", 1)[-1])]


def _decode_tm_blob(raw: bytes) -> dict[int, str]:
    body = raw.removeprefix(UTF8_BOM_BYTES)
    try:
        return _TM_INT_DEC.decode(body)
    except msgspec.ValidationError:
        try:
            fb = _DOC_DEC.decode(body)
        except msgspec.DecodeError:
            return {}
        return {
            int(k): v
            for k, v in fb.items()
            if isinstance(v, str) and is_ascii_int(k, allow_negative=True)
        }
    except msgspec.DecodeError:
        return {}


def _lookup_chain(maps: _IntTextMaps) -> Callable[[int], str | None]:
    if len(maps) <= 1:
        return maps[0].get if maps else (lambda _k: None)
    if len(maps) == 2:
        g0, g1 = maps[0].get, maps[1].get
        return lambda k: v if (v := g0(k)) is not None else g1(k)

    def lookup(key: int) -> str | None:
        return next((v for m in maps if (v := m.get(key)) is not None), None)

    return lookup


def _extract_manual(
    primary: SnapshotReader, fm: sm.FieldMapping, cm: _IntTextMaps, em: _IntTextMaps
) -> tuple[dict[str, str], dict[str, str]]:
    tbl = sm.MANUAL_TEXTMAP_TABLE
    if tbl not in fm.sources or not primary.has_file(tbl):
        return {}, {}
    try:
        rows = _ROWS_DEC.decode(primary.read_bytes(tbl).removeprefix(UTF8_BOM_BYTES))
    except msgspec.DecodeError:
        return {}, {}
    id_k, h_k = fm.raw_key(tbl, "textMapId"), fm.raw_key(tbl, "textMapContentTextMapHash")
    gc, ge = _lookup_chain(cm), _lookup_chain(em)
    mc: dict[str, str] = {}
    me: dict[str, str] = {}
    for row in rows:
        mid, hv = row.get(id_k), row.get(h_k)
        if isinstance(mid, str) and mid and type(hv) is int and hv != 0:
            if t := gc(hv):
                mc[mid] = t
            if t := ge(hv):
                me[mid] = t
    return mc, me


def _load_side_textmaps(
    side: _Side, channel: Channel, preloaded_boot: PreloadedBootInput | None
) -> _TextBundle:
    cp, ep = _list_tm_paths(side.primary, "CHS"), _list_tm_paths(side.primary, "EN")
    cl: list[dict[int, str]] = []
    el: list[dict[int, str]] = []
    for i, blob in enumerate(read_bytes_batch(side.primary, [*cp, *ep])):
        if dec := _decode_tm_blob(blob):
            (cl if i < len(cp) else el).append(dec)
    cm, em = tuple(cl), tuple(el)
    if preloaded_boot is not None:
        tgts = (side.version_label, mapping_version_label(parse_version(side.version_label)))
        boot = preloaded_boot.get(channel) or next(
            (v for k, v in preloaded_boot.items() if k in tgts), None
        )
        if boot is not None and boot.manual_textmap:
            mt = boot.manual_textmap
            return cm, em, dict(mt.get("CHS", {})), dict(mt.get("EN", {}))
    return cm, em, *_extract_manual(side.primary, side.field_mapping, cm, em)


def _collect_metadata_hashes(raw: _Raw) -> set[int]:
    h: set[int | None] = {r.speaker_hash for r in raw.reminders}
    for n in itertools.chain(
        raw.npcs.values(), raw.avatars.values(), raw.gadgets.values(), raw.activities.values()
    ):
        h.add(n.name_hash)
    for f in itertools.chain(raw.furniture_suites.values(), raw.homeworld_furniture.values()):
        h.update((f.name_hash, f.desc_hash))
    for q in itertools.chain(raw.quests.values(), raw.anecdotes.values()):
        h.update((q.title_hash, q.desc_hash))
    for c in raw.chapters.values():
        h.update((c.title_hash, c.num_hash, c.image_title_hash))
    for qb in raw.quest_binoutputs.values():
        for s in qb.subquests:
            h.update((s.desc_hash, s.step_desc_hash))
    for dn in dm.iter_raw_dialog_nodes(raw):
        if dn.role_name_hash:
            h.add(dn.role_name_hash)
        if dn.title_hash:
            h.add(dn.title_hash)
    return {x for x in h if x}


def _collect_content_hashes(raw: _Raw) -> set[int]:
    hashes: set[int | None] = set()
    for seq in itertools.chain(
        (t.dialog_list for t in itertools.chain(raw.ordinary_talks, raw.coop_talks)),
        (qb.dialog_list for qb in raw.quest_binoutputs.values()),
        (raw.global_dialog_nodes, raw.reminders),
    ):
        if seq:
            hashes.update(map(_GET_CONTENT_HASH, seq))
    return {h for h in hashes if h}


def _partition_hashes(
    hashes: Iterable[int],
    maps: _IntTextMaps,
    locale: Locale,
    get_manual: Callable[[], Mapping[str, str]],
    subs: SubstitutionTable | None,
    valid: set[int],
) -> list[int]:
    if not maps:
        return list(hashes)
    lookup, is_chs, add = _lookup_chain(maps), locale == "CHS", valid.add
    manual: Mapping[str, str] | None = None
    rem: list[int] = []
    for h in hashes:
        if val := lookup(h):
            if _is_fast_nonempty_text(val, is_chs=is_chs):
                add(h)
                continue
            if manual is None:
                manual = get_manual()
            if normalize_text(val, locale=locale, manual_textmap=manual, substitutions=subs):
                add(h)
                continue
        rem.append(h)
    return rem


def _extract_voice_entries(
    dialogue_reader: SnapshotReader, fm: sm.FieldMapping, cache: ex.DialogueBlobCache | None
) -> _Voice:
    vidx = dv.extract_voice_index(dialogue_reader, fm, blob_cache=cache)
    return tuple(
        dm.DialogueVoiceEntry(ns, nid, refs) for (ns, nid), refs in sorted(vidx.items()) if refs
    )


def _prepare_text_inputs(
    raw: _Raw, tb: _TextBundle, subs: SubstitutionTable, *, need_valid: bool
) -> tuple[_MetaInputs, set[int]]:
    cm, em, mc, me = tb
    meta = _collect_metadata_hashes(raw)
    gc, ge = _lookup_chain(cm), _lookup_chain(em)
    fc = {str(h): v for h in meta if (v := gc(h)) is not None} if cm else {}
    fe = {str(h): v for h in meta if (v := ge(h)) is not None} if em else {}
    valid: set[int] = set()
    missing: tuple[str, ...] = ()
    if need_valid:
        rem = _partition_hashes(_collect_content_hashes(raw), cm, "CHS", lambda: mc, subs, valid)
        if rem:
            rem = _partition_hashes(rem, em, "EN", lambda: me, subs, valid)
        missing = tuple(map(str, rem))
    return (fc, fe, mc, me, missing), valid


def _extract_side_local(
    side: _Side,
    cache: ex.DialogueBlobCache,
    *,
    ia: bool = True,
    ord_t: bool = True,
    voice: bool = True,
) -> _ExtractedSide:
    raw = ex.extract_raw_dialogue_snapshot(
        side.primary,
        side.dialogue,
        side.field_mapping,
        version_label=side.version_label,
        include_interaction_orders=ia,
        include_ordinary_talks=ord_t,
        blob_cache=cache,
    )
    ve = _extract_voice_entries(side.dialogue, side.field_mapping, cache) if voice else ()
    return _ExtractedSide(raw, ve)


def _extract_prev_baseline_local(
    side: _Side, subs: SubstitutionTable | None, cache: ex.DialogueBlobCache
) -> _Base:
    prim, fm = side.primary, side.field_mapping
    raw_prev = ex.extract_raw_dialogue_snapshot(
        prim,
        side.dialogue,
        fm,
        version_label=side.version_label,
        include_speaker_tables=False,
        include_interaction_orders=False,
        for_baseline=True,
        blob_cache=cache,
    )
    valid: set[int] = set()
    rem = list(_collect_content_hashes(raw_prev))
    for loc, idx in (("CHS", 0), ("EN", 1)):
        if not rem:
            break
        maps = tuple(
            d
            for b in read_bytes_batch(prim, _list_tm_paths(prim, loc))
            if (d := _decode_tm_blob(b))
        )

        def get_m(m: _IntTextMaps = maps, i: int = idx) -> dict[str, str]:
            return _extract_manual(prim, fm, m if i == 0 else (), m if i == 1 else ())[i]

        rem = _partition_hashes(rem, maps, loc, get_m, subs, valid)
    return dl.build_dialogue_baseline(raw_prev, valid_text_hashes=valid)


def _preassemble(
    raw: _Raw,
    valid: set[int] | frozenset[int],
    meta: _MetaInputs,
    subs: SubstitutionTable,
    prev: _Base | None,
    voice: _Voice,
    beta: dm.BetaProvenance | None = None,
) -> tuple[_Res, _Base]:
    norm = asm.make_normalizer(*meta[:4], subs)
    sks = {k for cfg in raw.cutscene_subtitles.values() for k in cfg.subtitle_keys}
    res, base = asm.assemble_core(raw, valid, sks, norm, prev, beta, voice, derive_base=True)
    assert base is not None
    return res, base


def snapshot_to_dialogue_spec(snapshot: tl.Snapshot) -> dm.DialogueSnapshotSpec | None:
    if (spec := tl.reader_to_spec(snapshot.primary_reader)) is None:
        return None
    v = snapshot.version.label
    return dm.DialogueSnapshotSpec(
        reader_kind=spec.kind, path=spec.path, commit_sha=spec.commit_sha, version_label=v
    )


def _merge_voice_entries(
    rel_e: Sequence[dm.DialogueVoiceEntry], beta_e: Sequence[dm.DialogueVoiceEntry] | None
) -> _Voice:
    if not beta_e or not rel_e:
        return tuple(rel_e or beta_e or ())
    merged = {(e.source_ns, e.dialog_node_id): e for e in (*rel_e, *beta_e)}
    return tuple(e for _, e in sorted(merged.items(), key=operator.itemgetter(0)))


def _worker_run(
    kind: _WorkKind, out_path: str, ws: _WorkerSpec | None = None, arg: _WorkArg = None
) -> str:
    def open_git(w: _WorkerSpec, trees: tuple[str, ...]) -> GitSnapshotReader:
        s = sh.get_worker_git_session(w.spec.path)
        return GitSnapshotReader(
            w.spec.path, w.spec.commit_sha, tree_paths=trees, session=s, verify=False
        )

    with dm.suspend_gc():
        if kind == "preasm":
            assert isinstance(arg, str)
            t = load_msgpack(arg, _PreasmRelTask, unlink=True)
            res: object = _PreasmRelRes(
                *_preassemble(t.raw, t.valid, t.meta, t.subs, None, t.voice)
            )
        else:
            assert ws is not None
            dlg, fm, ver = open_git(ws, DIALOGUE_TREE_PATHS), ws.field_mapping, ws.version_label
            if kind == "ord":
                tp = sh.list_binoutput_group_files(dlg, sm.BINOUTPUT_TALK_GROUP)
                res = _OrdTalksRes(
                    *ex.extract_ordinary_talks_with_inactive(dlg, fm, tp, version_label=ver)
                )
            elif kind == "voice":
                res = _extract_voice_entries(dlg, fm, None)
            elif kind == "ia":
                assert isinstance(arg, list)
                res = ex.extract_interaction_infos_for_paths(dlg, fm, arg, version_label=ver)
            else:
                trees = _PRIMARY_TREES if kind == "side" else _TEXTMAP_ONLY_TREES
                side, cache = _Side(open_git(ws, trees), dlg, ver, fm, ws), ex.DialogueBlobCache()
                if kind == "side":
                    res = _extract_side_local(side, cache, ia=False, ord_t=False, voice=False)
                else:
                    assert arg is None or isinstance(arg, SubstitutionTable)
                    res = _extract_prev_baseline_local(side, arg, cache)
        return dump_msgpack(out_path, res)


def _patch_state_base(st: _State, base: _Base) -> _State:
    pb = (
        asm.patch_preassembled_baseline_flags(st.prebuilt_result, base)
        if st.prebuilt_result
        else None
    )
    return msgspec.structs.replace(st, previous_baseline=base, prebuilt_result=pb)


@dataclass(slots=True)
class _StageRunner:
    pool: ProcessPoolExecutor | None
    workers: int
    ipc_root: Path
    opts: _RunOpts
    submitted: list[Future[str]] = field(default_factory=list)
    cache: ex.DialogueBlobCache = field(default_factory=ex.DialogueBlobCache)

    def submit(
        self, kind: _WorkKind, name: str, ws: _WorkerSpec | None = None, arg: _WorkArg = None
    ) -> Future[str]:
        assert self.pool is not None
        fut = self.pool.submit(_worker_run, kind, str(self.ipc_root / name), ws, arg)
        self.submitted.append(fut)
        return fut

    def join_side(self, sf: Future[str], of: Future[str]) -> _ExtractedSide:
        es = load_msgpack(sf.result(), _ExtractedSide, unlink=True)
        ot = load_msgpack(of.result(), _OrdTalksRes, unlink=True)
        raw = msgspec.structs.replace(
            es.raw,
            ordinary_talks=ot.talks,
            inactive_talk_ids=es.raw.inactive_talk_ids | ot.inact_ids,
            inactive_talk_paths=es.raw.inactive_talk_paths | ot.inact_paths,
        )
        return _ExtractedSide(raw, es.voice)

    def start_ia(
        self, side: _Side, raw: _Raw, shards: int, tag: str, *, run_coord: bool
    ) -> _IaWork:
        fm = side.field_mapping
        if sm.BINOUTPUT_INTERACTION_GROUP not in fm.sources or not (
            p2c := ex.collect_interaction_paths(side.dialogue, raw)
        ):
            return {}, [], []
        paths = sorted(p2c)
        k = min(shards, len(paths))
        par = k > 1 and side.git is not None and len(paths) >= _MIN_PARALLEL_TALKS
        nw = (k - 1 if run_coord else k) if par else 0
        futs = [self.submit("ia", f"ia_{tag}_{i}.mp", side.git, paths[i::k]) for i in range(nw)]
        coord = paths[k - 1 :: k] if (par and run_coord) else ([] if par else paths)
        return p2c, coord, futs

    def finish_ia(self, side: _Side, raw: _Raw, work: _IaWork) -> _Raw:
        p2c, coord, futs = work
        ia = (
            ex.extract_interaction_infos_for_paths(
                side.dialogue, side.field_mapping, coord, version_label=side.version_label
            )
            if coord
            else {}
        )
        for fut in futs:
            ia.update(load_msgpack(fut.result(), dict[str, dm.RawInterActionInfo], unlink=True))
        if not ia:
            return raw
        return msgspec.structs.replace(
            raw, interaction_infos={cfg: info for p, info in ia.items() for cfg in p2c[p]}
        )

    def build_state(
        self,
        raw: _Raw,
        tb: _TextBundle,
        voice: _Voice,
        prev: _Base | None,
        *,
        derive: bool = False,
        beta: dm.BetaProvenance | None = None,
    ) -> tuple[_State, _Base | None]:
        pre, subs = self.opts.preassemble, self.opts.subs
        meta, valid = _prepare_text_inputs(raw, tb, subs, need_valid=pre or derive)
        pb: _Res | None = None
        der: _Base | None = None
        if pre:
            pb, raw_base = _preassemble(raw, valid, meta, subs, prev, voice, beta)
            der = raw_base if derive else None
        elif derive:
            der = dl.build_dialogue_baseline(raw, valid_text_hashes=valid)
        return dm.DialogueExtractionState(raw, *meta[:4], prev, beta, voice, pb, meta[4]), der

    def run(
        self,
        rel_latest: _Side | None,
        rel_previous: _Side | None,
        beta_latest: _Side | None,
    ) -> dict[Channel, _State]:
        boot, subs, pre = self.opts.preloaded_boot, self.opts.subs, self.opts.preassemble
        stages: dict[Channel, _State] = {}
        rel_ex = beta_ex = rel_tb = beta_tb = rel_prev_base = latest_rel_base = None
        prev_fut = rel_pfut = rel_meta = None

        if self.pool is not None and rel_latest is not None and rel_latest.git is not None:
            b_git = beta_latest.git if beta_latest is not None else None
            rt_fut = self.submit("ord", "rt.mp", rel_latest.git)
            rs_fut = self.submit("side", "rel.mp", rel_latest.git)
            bt_fut = self.submit("ord", "bt.mp", b_git) if b_git else None
            bs_fut = self.submit("side", "beta.mp", b_git) if b_git else None
            vr_fut = self.submit("voice", "vrel.mp", rel_latest.git)
            vb_fut = self.submit("voice", "vbeta.mp", b_git) if b_git else None
            rel_tb = _load_side_textmaps(rel_latest, "REL", boot)
            if beta_latest is not None:
                beta_tb = _load_side_textmaps(beta_latest, "BETA", boot)
            rel_ex = self.join_side(rs_fut, rt_fut)
            ia_w = self.start_ia(
                rel_latest, rel_ex.raw, min(self.workers, 4), "rel", run_coord=True
            )
            beta_ia: _IaWork | None = None
            if beta_latest is not None and bs_fut is not None and bt_fut is not None:
                beta_ex = self.join_side(bs_fut, bt_fut)
                beta_ia = self.start_ia(
                    beta_latest, beta_ex.raw, min(self.workers, 3), "beta", run_coord=False
                )
            rel_valid: set[int] = set()
            if pre and beta_latest is not None:
                rel_meta, rel_valid = _prepare_text_inputs(
                    rel_ex.raw, rel_tb, subs, need_valid=True
                )
                rel_tb = None
            v_type = tuple[dm.DialogueVoiceEntry, ...]
            rel_raw = self.finish_ia(rel_latest, rel_ex.raw, ia_w)
            rel_voice = load_msgpack(vr_fut.result(), v_type, unlink=True)
            rel_ex = _ExtractedSide(rel_raw, rel_voice)
            if pre and beta_latest is not None and rel_meta is not None:
                task = _PreasmRelTask(rel_raw, frozenset(rel_valid), rel_meta, subs, rel_voice)
                tpath = dump_msgpack(self.ipc_root / "preasm_rel_task.mp", task)
                rel_pfut = self.submit("preasm", "preasm_rel.mp", arg=tpath)
            if rel_previous is not None and rel_previous.git is not None:
                prev_fut = self.submit("prev", "prev_base.mp", rel_previous.git, subs)
            if beta_latest is not None and beta_ex is not None and beta_ia is not None:
                beta_raw = self.finish_ia(beta_latest, beta_ex.raw, beta_ia)
                beta_voice = load_msgpack(vb_fut.result(), v_type, unlink=True) if vb_fut else ()
                beta_ex = _ExtractedSide(beta_raw, beta_voice)
        elif rel_latest is not None:
            rel_ex = _extract_side_local(rel_latest, self.cache)
            rel_tb = _load_side_textmaps(rel_latest, "REL", boot)
            if rel_previous is not None:
                rel_prev_base = _extract_prev_baseline_local(rel_previous, subs, self.cache)

        if rel_pfut is None and rel_ex is not None and rel_tb is not None:
            stages["REL"], latest_rel_base = self.build_state(
                rel_ex.raw, rel_tb, rel_ex.voice, rel_prev_base, derive=beta_latest is not None
            )
            rel_tb = None

        if beta_latest is not None:
            beta_tb = beta_tb or _load_side_textmaps(beta_latest, "BETA", boot)
            beta_ex = beta_ex or _extract_side_local(beta_latest, self.cache)
            merged = dl.merge_rel_and_beta_raw_dialogue(rel_ex.raw if rel_ex else None, beta_ex.raw)
            v_all = _merge_voice_entries(rel_ex.voice if rel_ex else (), beta_ex.voice)
            stages["BETA"], _ = self.build_state(
                merged.raw, beta_tb, v_all, latest_rel_base, beta=merged.provenance
            )

        if prev_fut is not None:
            rel_prev_base = load_msgpack(
                prev_fut.result(), dm.DialogueBaselineSnapshot, unlink=True
            )
        if rel_pfut is not None and rel_ex is not None and rel_meta is not None:
            rpres = load_msgpack(rel_pfut.result(), _PreasmRelRes, unlink=True)
            stages["REL"] = dm.DialogueExtractionState(
                rel_ex.raw, *rel_meta[:4], None, None, rel_ex.voice, rpres.prebuilt, rel_meta[4]
            )
            stages["BETA"] = _patch_state_base(stages["BETA"], rpres.derived)
        if (
            rel_prev_base is not None
            and "REL" in stages
            and stages["REL"].previous_baseline is None
        ):
            stages["REL"] = _patch_state_base(stages["REL"], rel_prev_base)
        return stages


def _extract_all_stages_impl(
    rel: _Side | None, prev: _Side | None, beta: _Side | None, opts: _RunOpts
) -> dict[Channel, _State]:
    if opts.max_workers is not None and opts.max_workers < 1:
        raise ValueError("max_workers must be >= 1")
    workers = opts.max_workers or resolve_build_concurrency().dialogue_workers
    sides = [s for s in (rel, prev, beta) if s is not None]
    n_talks = [
        len(sh.list_binoutput_group_files(s.dialogue, sm.BINOUTPUT_TALK_GROUP))
        for s in (rel, beta)
        if s
    ]
    use_par = (
        workers > 1
        and len(sides) >= 2
        and all(s.git and isinstance(s.dialogue, GitSnapshotReader) for s in sides)
        and max(n_talks, default=0) >= _MIN_PARALLEL_TALKS
    )
    owns_pool = use_par and opts.executor is None
    pool = spawn_executor(min(workers, 4)) if owns_pool else (opts.executor if use_par else None)
    failed = False
    with (
        dm.suspend_gc(),
        tempfile.TemporaryDirectory(prefix="homodgcat_dlg_ipc_", ignore_cleanup_errors=True) as ipc,
    ):
        runner = _StageRunner(pool, workers, Path(ipc), opts)
        try:
            return runner.run(rel, prev, beta)
        except BaseException:
            failed = True
            raise
        finally:
            if owns_pool and pool is not None:
                pool.shutdown(wait=not failed, cancel_futures=failed)
            elif failed:
                for fut in runner.submitted:
                    fut.cancel()


def _side_from_snapshot(snap: tl.Snapshot | None, schemas: SchemasInput) -> _Side | None:
    if snap is None:
        return None
    fm, spec = resolve_field_mapping(schemas, snap.version), tl.reader_to_spec(snap.primary_reader)
    git = _WorkerSpec(spec, snap.version.label, fm) if spec and spec.kind == "git" else None
    return _Side(snap.primary_reader, snap.open_dialogue_reader(), snap.version.label, fm, git)


def _side_from_spec(
    spec: dm.DialogueSnapshotSpec | None, schemas: SchemasInput, sessions: dict[str, GitRepoSession]
) -> _Side | None:
    if spec is None:
        return None
    fm = resolve_field_mapping(schemas, parse_version(spec.version_label))
    rspec = tl.SnapshotReaderSpec(spec.reader_kind, spec.path, spec.commit_sha)
    prim = tl.open_reader_from_spec(rspec, sessions, tree_paths=_PRIMARY_TREES)
    git = _WorkerSpec(rspec, spec.version_label, fm) if spec.reader_kind == "git" else None
    return _Side(prim, tl.narrow_reader(prim, DIALOGUE_TREE_PATHS), spec.version_label, fm, git)


def _select_dialogue_snapshots(
    timeline: tl.SnapshotTimeline,
) -> tuple[tl.Snapshot | None, tl.Snapshot | None, tl.Snapshot | None]:
    has = sh.snapshot_has_dialogue_sources
    r = timeline.latest_rel if has(timeline.latest_rel) else None
    pr, lb = timeline.previous_rel, timeline.latest_beta
    return r, (pr if r and pr and has(pr) else None), (lb if lb and has(lb) else None)


def resolve_dialogue_channel_specs(timeline: tl.SnapshotTimeline) -> dm.MultiChannelDialogueSpecs:
    snaps = _select_dialogue_snapshots(timeline)
    return dm.MultiChannelDialogueSpecs(
        *(snapshot_to_dialogue_spec(s) if s else None for s in snaps)
    )


def extract_all_dialogue_stages(
    timeline: tl.SnapshotTimeline,
    schemas: SchemasInput,
    substitutions: SubstitutionTable,
    preassemble: bool = False,
    max_workers: int | None = None,
    executor: ProcessPoolExecutor | None = None,
    preloaded_boot: PreloadedBootInput | None = None,
) -> dict[Channel, _State]:
    r, p, b = (_side_from_snapshot(s, schemas) for s in _select_dialogue_snapshots(timeline))
    opts = _RunOpts(substitutions, preassemble, max_workers, executor, preloaded_boot)
    return _extract_all_stages_impl(r, p, b, opts)


def extract_all_dialogue_stages_from_specs(
    specs: dm.MultiChannelDialogueSpecs,
    schemas: SchemasInput,
    substitutions: SubstitutionTable,
    preassemble: bool = False,
    max_workers: int | None = None,
    executor: ProcessPoolExecutor | None = None,
    preloaded_boot: PreloadedBootInput | None = None,
) -> dict[Channel, _State]:
    opts = _RunOpts(substitutions, preassemble, max_workers, executor, preloaded_boot)
    with tl.git_sessions() as sessions:
        sides = (specs.rel_latest, specs.rel_previous, specs.beta_latest)
        r, p, b = (_side_from_spec(s, schemas, sessions) for s in sides)
        return _extract_all_stages_impl(r, p, b, opts)


def assemble_dialogue_stage(
    state: _State,
    substitutions: SubstitutionTable,
    textmap_doc_ids: _DocIds | None = None,
    subtitle_doc_ids: _DocIds | None = None,
    baseline_textmap_doc_ids: _DocIds | None = None,
    latest_rel_textmap_doc_ids: _DocIds | None = None,
    latest_rel_subtitle_doc_ids: _DocIds | None = None,
    doc_id_by_key_chs: _DocMap | None = None,
    doc_id_by_key_en: _DocMap | None = None,
    subtitle_doc_id_by_key_chs: _DocMap | None = None,
    subtitle_doc_id_by_key_en: _DocMap | None = None,
    baseline_doc_id_by_key_chs: _DocMap | None = None,
    baseline_doc_id_by_key_en: _DocMap | None = None,
) -> _Res:
    dc, de = _require_docs(
        "assemble_dialogue_stage",
        textmap_doc_ids,
        latest_rel_textmap_doc_ids,
        doc_id_by_key_chs,
        doc_id_by_key_en,
    )
    sc, se = _resolve_docs(
        subtitle_doc_ids,
        latest_rel_subtitle_doc_ids,
        subtitle_doc_id_by_key_chs,
        subtitle_doc_id_by_key_en,
    )
    bc, be = _resolve_docs(
        baseline_textmap_doc_ids, None, baseline_doc_id_by_key_chs, baseline_doc_id_by_key_en
    )
    pb, mk, prev = state.prebuilt_result, state.preassembled_missing_keys, state.previous_baseline
    patch = asm.patch_preassembled_dialogue_result
    if pb is not None and (res := patch(pb, mk, dc, de, sc, se, prev, bc, be)):
        return res
    tm = (
        state.raw_textmap_chs,
        state.raw_textmap_en,
        state.manual_textmap_chs,
        state.manual_textmap_en,
    )
    tail = (substitutions, prev, bc, be, state.beta_provenance, state.voice_entries)
    return asm.build_dialogue_snapshot(state.raw_latest, dc, de, sc, se, *tm, *tail)


def extract_dialogue_stage(
    timeline: tl.SnapshotTimeline,
    schemas: SchemasInput,
    substitutions: SubstitutionTable,
    preassemble: bool = False,
    max_workers: int | None = None,
    executor: ProcessPoolExecutor | None = None,
    preloaded_boot: PreloadedBootInput | None = None,
) -> _State:
    opts = _RunOpts(substitutions, preassemble, max_workers, executor, preloaded_boot)
    r = _side_from_snapshot(timeline.latest_rel, schemas)
    p = _side_from_snapshot(timeline.previous_rel, schemas)
    return _extract_all_stages_impl(r, p, None, opts)["REL"]


def extract_dialogue_stage_from_specs(
    latest_rel_spec: dm.DialogueSnapshotSpec,
    previous_rel_spec: dm.DialogueSnapshotSpec | None,
    schemas: SchemasInput,
    substitutions: SubstitutionTable,
    preassemble: bool = False,
    max_workers: int | None = None,
    executor: ProcessPoolExecutor | None = None,
    preloaded_boot: PreloadedBootInput | None = None,
) -> _State:
    specs = dm.MultiChannelDialogueSpecs(latest_rel_spec, previous_rel_spec)
    a = (schemas, substitutions, preassemble, max_workers, executor, preloaded_boot)
    return extract_all_dialogue_stages_from_specs(specs, *a)["REL"]


def run_all_dialogue_pipelines(
    timeline: tl.SnapshotTimeline,
    *,
    schemas: SchemasInput,
    substitutions: SubstitutionTable,
    textmap_doc_ids_by_channel: Mapping[Channel, _DocIds],
    subtitle_doc_ids_by_channel: Mapping[Channel, _DocIds] | None = None,
    previous_rel_textmap_doc_ids: _DocIds | None = None,
    max_workers: int | None = None,
) -> dict[Channel, _Res]:
    stages = extract_all_dialogue_stages(timeline, schemas, substitutions, max_workers=max_workers)
    results: dict[Channel, _Res] = {}
    for ch, state in stages.items():
        if (tm_ids := textmap_doc_ids_by_channel.get(ch)) is None:
            raise ValueError(f"Missing textmap_doc_ids for active dialogue channel {ch!r}")
        sub_ids = subtitle_doc_ids_by_channel.get(ch) if subtitle_doc_ids_by_channel else None
        base_ids = (
            previous_rel_textmap_doc_ids if ch == "REL" else textmap_doc_ids_by_channel.get("REL")
        )
        results[ch] = assemble_dialogue_stage(state, substitutions, tm_ids, sub_ids, base_ids)
    return results


def run_dialogue_pipeline(
    timeline: tl.SnapshotTimeline,
    *,
    schemas: SchemasInput,
    substitutions: SubstitutionTable,
    latest_rel_textmap_doc_ids: _DocIds | None = None,
    latest_rel_subtitle_doc_ids: _DocIds | None = None,
    previous_rel_textmap_doc_ids: _DocIds | None = None,
    doc_id_by_key_chs: _DocMap | None = None,
    doc_id_by_key_en: _DocMap | None = None,
    subtitle_doc_id_by_key_chs: _DocMap | None = None,
    subtitle_doc_id_by_key_en: _DocMap | None = None,
    max_workers: int | None = None,
) -> _Res:
    dc, de = _require_docs(
        "run_dialogue_pipeline",
        None,
        latest_rel_textmap_doc_ids,
        doc_id_by_key_chs,
        doc_id_by_key_en,
    )
    st = extract_dialogue_stage(timeline, schemas, substitutions, max_workers=max_workers)
    sc, se = subtitle_doc_id_by_key_chs, subtitle_doc_id_by_key_en
    bl, sub = previous_rel_textmap_doc_ids, latest_rel_subtitle_doc_ids
    return assemble_dialogue_stage(st, substitutions, None, None, bl, None, sub, dc, de, sc, se)
