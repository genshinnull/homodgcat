from __future__ import annotations

import itertools
import operator
import re
import sqlite3
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import Future, ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path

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
from homodgcat.schemas.helpers import (
    get_worker_git_session,
    list_binoutput_group_files,
    snapshot_has_dialogue_sources,
)
from homodgcat.schemas.loader import mapping_version_label, resolve_field_mapping
from homodgcat.schemas.models import (
    BINOUTPUT_INTERACTION_GROUP,
    BINOUTPUT_TALK_GROUP,
    MANUAL_TEXTMAP_TABLE,
    CoreSchemaBootData,
    FieldMapping,
)
from homodgcat.sources import timeline as tl
from homodgcat.sources.base import DIALOGUE_TREE_PATHS, SnapshotReader, read_bytes_batch
from homodgcat.sources.git_reader import GitRepoSession, GitSnapshotReader
from homodgcat.text.normalize import normalize_text

type SchemasInput = Path | str | Mapping[int, FieldMapping] | Mapping[str, FieldMapping]
type PreloadedBootInput = Mapping[Channel, CoreSchemaBootData] | Mapping[str, CoreSchemaBootData]
type _IntTextMaps = tuple[dict[int, str], ...]
type _TextBundle = tuple[_IntTextMaps, _IntTextMaps, dict[str, str], dict[str, str]]
type _MetaInputs = tuple[
    dict[str, str], dict[str, str], dict[str, str], dict[str, str], tuple[str, ...]
]
type _DocIds = Mapping[Locale, Mapping[str, int]]

_TEXTMAP_INT_STR_DECODER = msgspec.json.Decoder(dict[int, str])
_DOC_DECODER = msgspec.json.Decoder(dict[str, object])
_ROWS_DECODER = msgspec.json.Decoder(list[dict[str, object]])
_TM_PRIMARY_RE: dict[Locale, re.Pattern[str]] = {
    "CHS": re.compile(r"^Text(?:Map)?CHS(?:_\d+)?\.json$"),
    "EN": re.compile(r"^Text(?:Map)?EN(?:_\d+)?\.json$"),
}
_TM_MEDIUM_RE: dict[Locale, re.Pattern[str]] = {
    "CHS": re.compile(r"^(?:Text(?:Map)?_Medium_?CHS|Text(?:Map)?CHS_Medium)(?:_\d+)?\.json$"),
    "EN": re.compile(r"^(?:Text(?:Map)?_Medium_?EN|Text(?:Map)?EN_Medium)(?:_\d+)?\.json$"),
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
    field_mapping: FieldMapping


class _ExtractedSide(msgspec.Struct, frozen=True, array_like=True, omit_defaults=True):
    raw: dm.RawDialogueSnapshot
    voice: tuple[dm.DialogueVoiceEntry, ...] = ()


class _OrdTalksRes(msgspec.Struct, frozen=True, array_like=True, omit_defaults=True):
    talks: tuple[dm.RawTalk, ...]
    inact_ids: frozenset[int]
    inact_paths: frozenset[str]


class _PreasmRelTask(msgspec.Struct, frozen=True, array_like=True, omit_defaults=True):
    raw: dm.RawDialogueSnapshot
    valid: frozenset[int]
    meta: _MetaInputs
    subs: SubstitutionTable
    prev_base: dm.DialogueBaselineSnapshot | None
    voice: tuple[dm.DialogueVoiceEntry, ...]


class _PreasmRelRes(msgspec.Struct, frozen=True, array_like=True, omit_defaults=True):
    prebuilt: dm.DialogueBuildResult
    derived: dm.DialogueBaselineSnapshot


@dataclass(slots=True, frozen=True)
class _Side:
    primary: SnapshotReader
    dialogue: SnapshotReader
    version_label: str
    field_mapping: FieldMapping
    git: _WorkerSpec | None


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
    primary: _DocIds | None,
    legacy: _DocIds | None,
    chs: Mapping[str, int] | None,
    en: Mapping[str, int] | None,
) -> tuple[Mapping[str, int] | None, Mapping[str, int] | None]:
    if (src := primary if primary is not None else legacy) is None:
        return chs, en
    return (src["CHS"] if chs is None else chs, src["EN"] if en is None else en)


def _require_docs(
    primary: _DocIds | None,
    legacy: _DocIds | None,
    chs: Mapping[str, int] | None,
    en: Mapping[str, int] | None,
    caller: str,
) -> tuple[Mapping[str, int], Mapping[str, int]]:
    dc, de = _resolve_docs(primary, legacy, chs, en)
    if dc is None or de is None:
        raise ValueError(
            f"{caller} requires textmap_doc_ids, or both doc_id_by_key_chs and doc_id_by_key_en"
        )
    return dc, de


def _list_tm_paths(reader: SnapshotReader, locale: Locale) -> list[str]:
    pre, mre = _TM_PRIMARY_RE[locale], _TM_MEDIUM_RE[locale]
    prim, med = list[str](), list[str]()
    for path in sorted(reader.list_files("TextMap")):
        parts = path.split("/")
        if len(parts) >= 2 and parts[0] == "TextMap":
            if pre.match(parts[-1]):
                prim.append(path)
            elif mre.match(parts[-1]):
                med.append(path)
    return [*prim, *med]


def _decode_tm_blob(raw: bytes) -> dict[int, str]:
    body = raw.removeprefix(UTF8_BOM_BYTES)
    try:
        return _TEXTMAP_INT_STR_DECODER.decode(body)
    except msgspec.ValidationError:
        try:
            fb = _DOC_DECODER.decode(body)
        except msgspec.DecodeError:
            return {}
        return {
            int(k): v
            for k, v in fb.items()
            if isinstance(v, str) and is_ascii_int(k, allow_negative=True)
        }
    except msgspec.DecodeError:
        return {}


def _load_tm_maps(reader: SnapshotReader, locale: Locale) -> _IntTextMaps:
    paths = _list_tm_paths(reader, locale)
    return (
        tuple(d for b in read_bytes_batch(reader, paths) if (d := _decode_tm_blob(b)))
        if paths
        else ()
    )


def _lookup_chain(maps: _IntTextMaps) -> Callable[[int], str | None]:
    if not maps:
        return lambda _k: None
    if len(maps) == 1:
        return maps[0].get
    if len(maps) == 2:
        g0, g1 = maps[0].get, maps[1].get
        return lambda k: v if (v := g0(k)) is not None else g1(k)

    def lookup(key: int) -> str | None:
        for m in maps:
            if (v := m.get(key)) is not None:
                return v
        return None

    return lookup


def _extract_manual(
    primary: SnapshotReader, fm: FieldMapping, chs_m: _IntTextMaps, en_m: _IntTextMaps
) -> tuple[dict[str, str], dict[str, str]]:
    if MANUAL_TEXTMAP_TABLE not in fm.sources or not primary.has_file(MANUAL_TEXTMAP_TABLE):
        return {}, {}
    try:
        rows = _ROWS_DECODER.decode(
            primary.read_bytes(MANUAL_TEXTMAP_TABLE).removeprefix(UTF8_BOM_BYTES)
        )
    except msgspec.DecodeError:
        return {}, {}
    id_k = fm.raw_key(MANUAL_TEXTMAP_TABLE, "textMapId")
    h_k = fm.raw_key(MANUAL_TEXTMAP_TABLE, "textMapContentTextMapHash")
    g_chs, g_en = _lookup_chain(chs_m), _lookup_chain(en_m)
    m_chs, m_en = dict[str, str](), dict[str, str]()
    for row in rows:
        mid, hv = row.get(id_k), row.get(h_k)
        if isinstance(mid, str) and mid and type(hv) is int and hv != 0:
            if t := g_chs(hv):
                m_chs[mid] = t
            if t := g_en(hv):
                m_en[mid] = t
    return m_chs, m_en


def _load_side_textmaps(
    side: _Side, channel: Channel, preloaded_boot: PreloadedBootInput | None
) -> _TextBundle:
    cp, ep = _list_tm_paths(side.primary, "CHS"), _list_tm_paths(side.primary, "EN")
    cl, el = list[dict[int, str]](), list[dict[int, str]]()
    if all_p := [*cp, *ep]:
        n_c = len(cp)
        for i, blob in enumerate(read_bytes_batch(side.primary, all_p)):
            if dec := _decode_tm_blob(blob):
                (cl if i < n_c else el).append(dec)
    cm, em = tuple(cl), tuple(el)
    boot: CoreSchemaBootData | None = None
    if preloaded_boot is not None:
        tgts = (side.version_label, mapping_version_label(parse_version(side.version_label)))
        boot = preloaded_boot.get(channel) or next(
            (v for k, v in preloaded_boot.items() if k in tgts), None
        )
    if boot is not None and boot.manual_textmap:
        return (
            cm,
            em,
            dict(boot.manual_textmap.get("CHS", {})),
            dict(boot.manual_textmap.get("EN", {})),
        )
    return cm, em, *_extract_manual(side.primary, side.field_mapping, cm, em)


def _collect_metadata_hashes(raw: dm.RawDialogueSnapshot) -> set[int]:
    hashes: set[int | None] = set()
    for objs, attrs in (
        (raw.npcs.values(), ("name_hash",)),
        (raw.avatars.values(), ("name_hash",)),
        (raw.gadgets.values(), ("name_hash",)),
        (raw.activities.values(), ("name_hash",)),
        (raw.reminders, ("speaker_hash",)),
        (raw.furniture_suites.values(), ("name_hash", "desc_hash")),
        (raw.homeworld_furniture.values(), ("name_hash", "desc_hash")),
        (raw.quests.values(), ("title_hash", "desc_hash")),
        (raw.chapters.values(), ("title_hash", "num_hash", "image_title_hash")),
        (raw.anecdotes.values(), ("title_hash", "desc_hash")),
    ):
        for attr in attrs:
            hashes.update(map(operator.attrgetter(attr), objs))
    for qb in raw.quest_binoutputs.values():
        for s in qb.subquests:
            hashes.add(s.desc_hash)
            hashes.add(s.step_desc_hash)
    for n in dm.iter_raw_dialog_nodes(raw):
        hashes.add(n.role_name_hash)
        hashes.add(n.title_hash)
    return {h for h in hashes if h}


def _collect_content_hashes(raw: dm.RawDialogueSnapshot) -> set[int]:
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
            if (
                normalize_text(val, locale=locale, manual_textmap=manual, substitutions=subs)
                is not None
            ):
                add(h)
                continue
        rem.append(h)
    return rem


def _prepare_text_inputs(
    raw: dm.RawDialogueSnapshot, tb: _TextBundle, subs: SubstitutionTable, *, need_valid: bool
) -> tuple[_MetaInputs, set[int]]:
    cm, em, mc, me = tb
    meta = _collect_metadata_hashes(raw)
    gc, ge = _lookup_chain(cm), _lookup_chain(em)
    fc = {str(h): v for h in meta if (v := gc(h)) is not None} if cm else {}
    fe = {str(h): v for h in meta if (v := ge(h)) is not None} if em else {}
    valid, missing = set[int](), ()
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
    include_ia: bool = True,
    include_ord: bool = True,
) -> _ExtractedSide:
    raw = ex.extract_raw_dialogue_snapshot(
        side.primary,
        side.dialogue,
        side.field_mapping,
        version_label=side.version_label,
        include_interaction_orders=include_ia,
        include_ordinary_talks=include_ord,
        blob_cache=cache,
    )
    vidx = dv.extract_voice_index(side.dialogue, side.field_mapping, blob_cache=cache)
    voice = tuple(
        dm.DialogueVoiceEntry(ns, nid, refs) for (ns, nid), refs in sorted(vidx.items()) if refs
    )
    return _ExtractedSide(raw, voice)


def _extract_prev_baseline_local(
    side: _Side, subs: SubstitutionTable | None, cache: ex.DialogueBlobCache
) -> dm.DialogueBaselineSnapshot:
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
    valid, rem = set[int](), list(_collect_content_hashes(raw_prev))
    for loc, idx in (("CHS", 0), ("EN", 1)):
        if not rem:
            break
        maps = _load_tm_maps(prim, loc)
        rem = _partition_hashes(
            rem,
            maps,
            loc,
            lambda m=maps, i=idx: _extract_manual(
                prim, fm, m if i == 0 else (), m if i == 1 else ()
            )[i],
            subs,
            valid,
        )
    return dl.build_dialogue_baseline(raw_prev, valid_text_hashes=valid)


def _preassemble_raw(
    raw: dm.RawDialogueSnapshot,
    valid: set[int] | frozenset[int],
    meta: _MetaInputs,
    subs: SubstitutionTable,
    prev_base: dm.DialogueBaselineSnapshot | None,
    voice: tuple[dm.DialogueVoiceEntry, ...],
    beta_prov: dm.BetaProvenance | None = None,
) -> tuple[dm.DialogueBuildResult, dm.DialogueBaselineSnapshot]:
    fc, fe, mc, me, _ = meta
    sks = {k for cfg in raw.cutscene_subtitles.values() for k in cfg.subtitle_keys}
    return asm.build_preassembled_dialogue_snapshot_with_baseline(
        raw,
        valid_text_hashes=valid,
        valid_subtitle_keys=sks,
        raw_textmap_chs=fc,
        raw_textmap_en=fe,
        manual_textmap_chs=mc,
        manual_textmap_en=me,
        substitutions=subs,
        previous_baseline=prev_base,
        beta_provenance=beta_prov,
        voice_entries=voice,
    )


def _build_extraction_state(
    raw: dm.RawDialogueSnapshot,
    tb: _TextBundle,
    voice: tuple[dm.DialogueVoiceEntry, ...],
    subs: SubstitutionTable,
    prev_base: dm.DialogueBaselineSnapshot | None,
    *,
    preassemble: bool,
    derive_base: bool = False,
    beta_prov: dm.BetaProvenance | None = None,
) -> tuple[dm.DialogueExtractionState, dm.DialogueBaselineSnapshot | None]:
    meta, valid = _prepare_text_inputs(raw, tb, subs, need_valid=preassemble or derive_base)
    prebuilt: dm.DialogueBuildResult | None = None
    derived: dm.DialogueBaselineSnapshot | None = None
    if preassemble:
        prebuilt, raw_base = _preassemble_raw(raw, valid, meta, subs, prev_base, voice, beta_prov)
        derived = raw_base if derive_base else None
    elif derive_base:
        derived = dl.build_dialogue_baseline(raw, valid_text_hashes=valid)
    fc, fe, mc, me, missing = meta
    st = dm.DialogueExtractionState(
        raw, fc, fe, mc, me, prev_base, beta_prov, voice, prebuilt, missing
    )
    return st, derived


def snapshot_to_dialogue_spec(snapshot: tl.Snapshot) -> dm.DialogueSnapshotSpec | None:
    if (spec := tl.reader_to_spec(snapshot.primary_reader)) is None:
        return None
    return dm.DialogueSnapshotSpec(
        reader_kind=spec.kind,
        path=spec.path,
        commit_sha=spec.commit_sha,
        version_label=snapshot.version.label,
    )


def _open_worker_git(ws: _WorkerSpec, trees: tuple[str, ...]) -> GitSnapshotReader:
    sess = get_worker_git_session(ws.spec.path)
    return GitSnapshotReader(
        ws.spec.path, ws.spec.commit_sha, tree_paths=trees, session=sess, verify=False
    )


def _worker_side(ws: _WorkerSpec, prim_trees: tuple[str, ...]) -> _Side:
    prim = _open_worker_git(ws, prim_trees)
    dlg = _open_worker_git(ws, DIALOGUE_TREE_PATHS)
    return _Side(prim, dlg, ws.version_label, ws.field_mapping, ws)


def _merge_voice_entries(
    rel_e: Sequence[dm.DialogueVoiceEntry], beta_e: Sequence[dm.DialogueVoiceEntry] | None
) -> tuple[dm.DialogueVoiceEntry, ...]:
    if not beta_e or not rel_e:
        return tuple(rel_e or beta_e or ())
    merged = {(e.source_ns, e.dialog_node_id): e for e in (*rel_e, *beta_e)}
    return tuple(e for _, e in sorted(merged.items(), key=operator.itemgetter(0)))


def _worker_extract_side(ws: _WorkerSpec, out_path: str, *, include_ord: bool = True) -> str:
    with dm.suspend_gc():
        side = _worker_side(ws, _PRIMARY_TREES)
        return dump_msgpack(
            out_path,
            _extract_side_local(
                side, ex.DialogueBlobCache(), include_ia=False, include_ord=include_ord
            ),
        )


def _worker_ord_talks(ws: _WorkerSpec, out_path: str) -> str:
    with dm.suspend_gc():
        dlg = _open_worker_git(ws, DIALOGUE_TREE_PATHS)
        paths = list_binoutput_group_files(dlg, BINOUTPUT_TALK_GROUP)
        talks, i_ids, i_paths = ex.extract_ordinary_talks_with_inactive(
            dlg, ws.field_mapping, paths, version_label=ws.version_label
        )
        return dump_msgpack(out_path, _OrdTalksRes(talks, i_ids, i_paths))


def _worker_prev_baseline(ws: _WorkerSpec, subs: SubstitutionTable | None, out_path: str) -> str:
    with dm.suspend_gc():
        side = _worker_side(ws, _TEXTMAP_ONLY_TREES)
        return dump_msgpack(
            out_path, _extract_prev_baseline_local(side, subs, ex.DialogueBlobCache())
        )


def _worker_ia_chunk(ws: _WorkerSpec, paths: list[str], out_path: str) -> str:
    with dm.suspend_gc():
        dlg = _open_worker_git(ws, DIALOGUE_TREE_PATHS)
        infos = ex.extract_interaction_infos_for_paths(
            dlg, ws.field_mapping, paths, version_label=ws.version_label
        )
        return dump_msgpack(out_path, infos)


def _worker_preasm_rel(task_path: str, out_path: str) -> str:
    with dm.suspend_gc():
        t = load_msgpack(task_path, _PreasmRelTask, unlink=True)
        res, base = _preassemble_raw(t.raw, t.valid, t.meta, t.subs, t.prev_base, t.voice)
        return dump_msgpack(out_path, _PreasmRelRes(res, base))


def _extract_ia_parallel(
    side: _Side,
    paths: list[str],
    pool: ProcessPoolExecutor,
    shards: int,
    ipc_root: Path,
    submitted: list[Future[str]],
    tag: str,
) -> dict[str, dm.RawInterActionInfo]:
    if not paths:
        return {}
    k = min(shards, len(paths))
    if k <= 1 or side.git is None or len(paths) < _MIN_PARALLEL_TALKS:
        return ex.extract_interaction_infos_for_paths(
            side.dialogue, side.field_mapping, paths, version_label=side.version_label
        )
    futs = [
        pool.submit(_worker_ia_chunk, side.git, paths[i::k], str(ipc_root / f"ia_{tag}_{i}.mp"))
        for i in range(k - 1)
    ]
    submitted.extend(futs)
    out = ex.extract_interaction_infos_for_paths(
        side.dialogue, side.field_mapping, paths[k - 1 :: k], version_label=side.version_label
    )
    for fut in futs:
        out.update(load_msgpack(fut.result(), dict[str, dm.RawInterActionInfo], unlink=True))
    return out


def _attach_ord_talks(raw: dm.RawDialogueSnapshot, res: _OrdTalksRes) -> dm.RawDialogueSnapshot:
    return msgspec.structs.replace(
        raw,
        ordinary_talks=res.talks,
        inactive_talk_ids=raw.inactive_talk_ids | res.inact_ids,
        inactive_talk_paths=raw.inactive_talk_paths | res.inact_paths,
    )


def _extract_all_stages_impl(
    rel_latest: _Side | None,
    rel_previous: _Side | None,
    beta_latest: _Side | None,
    subs: SubstitutionTable,
    preassemble: bool,
    max_workers: int | None,
    executor: ProcessPoolExecutor | None,
    preloaded_boot: PreloadedBootInput | None,
) -> dict[Channel, dm.DialogueExtractionState]:
    if max_workers is not None and max_workers < 1:
        raise ValueError("max_workers must be >= 1")
    workers = resolve_build_concurrency().dialogue_workers if max_workers is None else max_workers
    sides = [s for s in (rel_latest, rel_previous, beta_latest) if s is not None]
    max_talks = max(
        (
            len(list_binoutput_group_files(s.dialogue, BINOUTPUT_TALK_GROUP))
            for s in (rel_latest, beta_latest)
            if s
        ),
        default=0,
    )
    use_par = (
        workers > 1
        and len(sides) >= 2
        and all(s.git and isinstance(s.dialogue, GitSnapshotReader) for s in sides)
        and max_talks >= _MIN_PARALLEL_TALKS
    )
    owns_pool = use_par and executor is None
    pool = spawn_executor(min(workers, 4)) if owns_pool else (executor if use_par else None)
    submitted, failed = list[Future[str]](), False
    with (
        dm.suspend_gc(),
        tempfile.TemporaryDirectory(prefix="homodgcat_dlg_ipc_", ignore_cleanup_errors=True) as ipc,
    ):
        ipc_root, cache = Path(ipc), ex.DialogueBlobCache()
        try:
            can_bg = pool is not None and rel_latest is not None and rel_latest.git is not None
            stages: dict[Channel, dm.DialogueExtractionState] = {}
            rel_ex: _ExtractedSide | None = None
            beta_ex: _ExtractedSide | None = None
            rel_tb: _TextBundle | None = None
            beta_tb: _TextBundle | None = None
            rel_prev_base: dm.DialogueBaselineSnapshot | None = None
            prev_fut: Future[str] | None = None
            rel_pfut: Future[str] | None = None
            rel_meta: _MetaInputs | None = None
            latest_rel_base: dm.DialogueBaselineSnapshot | None = None

            if (
                can_bg
                and pool is not None
                and rel_latest is not None
                and rel_latest.git is not None
            ):
                b_git = beta_latest.git if beta_latest is not None else None
                rt_fut = pool.submit(_worker_ord_talks, rel_latest.git, str(ipc_root / "rt.mp"))
                rs_fut = pool.submit(
                    _worker_extract_side,
                    rel_latest.git,
                    str(ipc_root / "rel.mp"),
                    include_ord=False,
                )
                bt_fut = (
                    pool.submit(_worker_ord_talks, b_git, str(ipc_root / "bt.mp"))
                    if b_git is not None
                    else None
                )
                bs_fut = (
                    pool.submit(
                        _worker_extract_side, b_git, str(ipc_root / "beta.mp"), include_ord=False
                    )
                    if b_git is not None
                    else None
                )
                submitted.extend(f for f in (rt_fut, rs_fut, bt_fut, bs_fut) if f is not None)
                rel_tb = _load_side_textmaps(rel_latest, "REL", preloaded_boot)
                if beta_latest is not None:
                    beta_tb = _load_side_textmaps(beta_latest, "BETA", preloaded_boot)
                rel_ex = load_msgpack(rs_fut.result(), _ExtractedSide, unlink=True)
                rel_raw = _attach_ord_talks(
                    rel_ex.raw, load_msgpack(rt_fut.result(), _OrdTalksRes, unlink=True)
                )
                rel_p2c = (
                    ex.collect_interaction_paths(rel_latest.dialogue, rel_raw)
                    if BINOUTPUT_INTERACTION_GROUP in rel_latest.field_mapping.sources
                    else {}
                )
                rel_ia = _extract_ia_parallel(
                    rel_latest, sorted(rel_p2c), pool, min(workers, 4), ipc_root, submitted, "rel"
                )
                if rel_ia:
                    ia_m = {cfg: info for p, info in rel_ia.items() for cfg in rel_p2c[p]}
                    rel_raw = msgspec.structs.replace(rel_raw, interaction_infos=ia_m)
                rel_ex = _ExtractedSide(rel_raw, rel_ex.voice)

                beta_p2c: dict[str, list[str]] = {}
                beta_ia: dict[str, dm.RawInterActionInfo] = {}
                beta_ia_futs: list[Future[str]] = []
                beta_raw: dm.RawDialogueSnapshot | None = None
                if beta_latest is not None and bs_fut is not None and bt_fut is not None:
                    beta_ex = load_msgpack(bs_fut.result(), _ExtractedSide, unlink=True)
                    beta_raw = _attach_ord_talks(
                        beta_ex.raw, load_msgpack(bt_fut.result(), _OrdTalksRes, unlink=True)
                    )
                    if BINOUTPUT_INTERACTION_GROUP in beta_latest.field_mapping.sources and (
                        beta_p2c := ex.collect_interaction_paths(beta_latest.dialogue, beta_raw)
                    ):
                        rdlg, bdlg = rel_latest.dialogue, beta_latest.dialogue
                        can_oid = (
                            rel_latest.field_mapping.sources.get(BINOUTPUT_INTERACTION_GROUP)
                            == beta_latest.field_mapping.sources.get(BINOUTPUT_INTERACTION_GROUP)
                            and isinstance(rdlg, GitSnapshotReader)
                            and isinstance(bdlg, GitSnapshotReader)
                        )
                        miss: list[str] = []
                        for p in sorted(beta_p2c):
                            if (
                                can_oid
                                and (info := rel_ia.get(p)) is not None
                                and bdlg.blob_oid(p) == rdlg.blob_oid(p)
                            ):
                                beta_ia[p] = info
                            else:
                                miss.append(p)
                        if miss:
                            if (
                                beta_latest.git is not None
                                and len(miss) >= _MIN_PARALLEL_TALKS
                                and workers >= 2
                            ):
                                k = min(workers - 1 if preassemble else workers, 3, len(miss))
                                beta_ia_futs = [
                                    pool.submit(
                                        _worker_ia_chunk,
                                        beta_latest.git,
                                        miss[i::k],
                                        str(ipc_root / f"ia_beta_{i}.mp"),
                                    )
                                    for i in range(k)
                                ]
                                submitted.extend(beta_ia_futs)
                            else:
                                beta_ia.update(
                                    ex.extract_interaction_infos_for_paths(
                                        bdlg,
                                        beta_latest.field_mapping,
                                        miss,
                                        version_label=beta_latest.version_label,
                                    )
                                )

                if preassemble and beta_latest is not None:
                    rel_meta, valid = _prepare_text_inputs(rel_raw, rel_tb, subs, need_valid=True)
                    del rel_tb
                    rel_tb = None
                    task = _PreasmRelTask(
                        rel_raw, frozenset(valid), rel_meta, subs, None, rel_ex.voice
                    )
                    tpath = dump_msgpack(ipc_root / "preasm_rel_task.mp", task)
                    rel_pfut = pool.submit(
                        _worker_preasm_rel, tpath, str(ipc_root / "preasm_rel.mp")
                    )
                    submitted.append(rel_pfut)

                if beta_ex is not None and beta_raw is not None:
                    for fut in beta_ia_futs:
                        beta_ia.update(
                            load_msgpack(
                                fut.result(), dict[str, dm.RawInterActionInfo], unlink=True
                            )
                        )
                    if beta_ia:
                        ia_m = {cfg: info for p, info in beta_ia.items() for cfg in beta_p2c[p]}
                        beta_raw = msgspec.structs.replace(beta_raw, interaction_infos=ia_m)
                    beta_ex = _ExtractedSide(beta_raw, beta_ex.voice)

                if rel_previous is not None and rel_previous.git is not None:
                    prev_fut = pool.submit(
                        _worker_prev_baseline,
                        rel_previous.git,
                        subs,
                        str(ipc_root / "prev_base.mp"),
                    )
                    submitted.append(prev_fut)
            elif rel_latest is not None:
                rel_ex = _extract_side_local(rel_latest, cache)
                rel_tb = _load_side_textmaps(rel_latest, "REL", preloaded_boot)
                if rel_previous is not None:
                    rel_prev_base = _extract_prev_baseline_local(rel_previous, subs, cache)

            if rel_pfut is None and rel_ex is not None and rel_tb is not None:
                stages["REL"], latest_rel_base = _build_extraction_state(
                    rel_ex.raw,
                    rel_tb,
                    rel_ex.voice,
                    subs,
                    rel_prev_base,
                    preassemble=preassemble,
                    derive_base=beta_latest is not None,
                )
                del rel_tb

            if beta_latest is not None:
                if beta_tb is None:
                    beta_tb = _load_side_textmaps(beta_latest, "BETA", preloaded_boot)
                if beta_ex is None:
                    beta_ex = _extract_side_local(beta_latest, cache)
                merged = dl.merge_rel_and_beta_raw_dialogue(
                    rel_ex.raw if rel_ex else None, beta_ex.raw
                )
                stages["BETA"], _ = _build_extraction_state(
                    merged.raw,
                    beta_tb,
                    _merge_voice_entries(rel_ex.voice if rel_ex else (), beta_ex.voice),
                    subs,
                    latest_rel_base,
                    preassemble=preassemble,
                    beta_prov=merged.provenance,
                )
                del beta_tb

            if prev_fut is not None:
                rel_prev_base = load_msgpack(
                    prev_fut.result(), dm.DialogueBaselineSnapshot, unlink=True
                )
            if rel_pfut is not None and rel_ex is not None and rel_meta is not None:
                fc, fe, mc, me, missing = rel_meta
                rel_pres = load_msgpack(rel_pfut.result(), _PreasmRelRes, unlink=True)
                rel_pb = (
                    asm.patch_preassembled_baseline_flags(rel_pres.prebuilt, rel_prev_base)
                    if rel_prev_base is not None
                    else rel_pres.prebuilt
                )
                stages["REL"] = dm.DialogueExtractionState(
                    rel_ex.raw, fc, fe, mc, me, rel_prev_base, None, rel_ex.voice, rel_pb, missing
                )
                bs_st = stages["BETA"]
                assert bs_st.prebuilt_result is not None
                stages["BETA"] = msgspec.structs.replace(
                    bs_st,
                    previous_baseline=rel_pres.derived,
                    prebuilt_result=asm.patch_preassembled_baseline_flags(
                        bs_st.prebuilt_result, rel_pres.derived
                    ),
                )
            elif rel_prev_base is not None and "REL" in stages:
                rs_st = stages["REL"]
                stages["REL"] = msgspec.structs.replace(
                    rs_st,
                    previous_baseline=rel_prev_base,
                    prebuilt_result=(
                        asm.patch_preassembled_baseline_flags(rs_st.prebuilt_result, rel_prev_base)
                        if rs_st.prebuilt_result is not None
                        else None
                    ),
                )
            return stages
        except BaseException:
            failed = True
            raise
        finally:
            if owns_pool and pool is not None:
                pool.shutdown(wait=not failed, cancel_futures=failed)
            elif failed:
                for fut in submitted:
                    fut.cancel()


def _side_from_snapshot(snap: tl.Snapshot | None, schemas: SchemasInput) -> _Side | None:
    if snap is None:
        return None
    fm, spec = resolve_field_mapping(schemas, snap.version), tl.reader_to_spec(snap.primary_reader)
    git = (
        _WorkerSpec(spec, snap.version.label, fm)
        if spec is not None and spec.kind == "git"
        else None
    )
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
    rel_ok = snapshot_has_dialogue_sources(timeline.latest_rel)
    prev = (
        timeline.previous_rel
        if rel_ok and timeline.previous_rel and snapshot_has_dialogue_sources(timeline.previous_rel)
        else None
    )
    beta = (
        timeline.latest_beta
        if timeline.latest_beta and snapshot_has_dialogue_sources(timeline.latest_beta)
        else None
    )
    return (timeline.latest_rel if rel_ok else None, prev, beta)


def resolve_dialogue_channel_specs(timeline: tl.SnapshotTimeline) -> dm.MultiChannelDialogueSpecs:
    r, p, b = _select_dialogue_snapshots(timeline)
    return dm.MultiChannelDialogueSpecs(
        snapshot_to_dialogue_spec(r) if r else None,
        snapshot_to_dialogue_spec(p) if p else None,
        snapshot_to_dialogue_spec(b) if b else None,
    )


def extract_all_dialogue_stages(
    timeline: tl.SnapshotTimeline,
    *,
    schemas: SchemasInput,
    substitutions: SubstitutionTable,
    preassemble: bool = False,
    max_workers: int | None = None,
    executor: ProcessPoolExecutor | None = None,
    preloaded_boot: PreloadedBootInput | None = None,
) -> dict[Channel, dm.DialogueExtractionState]:
    r, p, b = _select_dialogue_snapshots(timeline)
    return _extract_all_stages_impl(
        _side_from_snapshot(r, schemas),
        _side_from_snapshot(p, schemas),
        _side_from_snapshot(b, schemas),
        substitutions,
        preassemble,
        max_workers,
        executor,
        preloaded_boot,
    )


def extract_all_dialogue_stages_from_specs(
    specs: dm.MultiChannelDialogueSpecs,
    *,
    schemas: SchemasInput,
    substitutions: SubstitutionTable,
    preassemble: bool = False,
    max_workers: int | None = None,
    executor: ProcessPoolExecutor | None = None,
    preloaded_boot: PreloadedBootInput | None = None,
) -> dict[Channel, dm.DialogueExtractionState]:
    with tl.git_sessions() as sessions:
        return _extract_all_stages_impl(
            _side_from_spec(specs.rel_latest, schemas, sessions),
            _side_from_spec(specs.rel_previous, schemas, sessions),
            _side_from_spec(specs.beta_latest, schemas, sessions),
            substitutions,
            preassemble,
            max_workers,
            executor,
            preloaded_boot,
        )


def assemble_dialogue_stage(
    state: dm.DialogueExtractionState,
    *,
    substitutions: SubstitutionTable,
    textmap_doc_ids: _DocIds | None = None,
    subtitle_doc_ids: _DocIds | None = None,
    baseline_textmap_doc_ids: _DocIds | None = None,
    latest_rel_textmap_doc_ids: _DocIds | None = None,
    latest_rel_subtitle_doc_ids: _DocIds | None = None,
    doc_id_by_key_chs: Mapping[str, int] | None = None,
    doc_id_by_key_en: Mapping[str, int] | None = None,
    subtitle_doc_id_by_key_chs: Mapping[str, int] | None = None,
    subtitle_doc_id_by_key_en: Mapping[str, int] | None = None,
    baseline_doc_id_by_key_chs: Mapping[str, int] | None = None,
    baseline_doc_id_by_key_en: Mapping[str, int] | None = None,
) -> dm.DialogueBuildResult:
    dc, de = _require_docs(
        textmap_doc_ids,
        latest_rel_textmap_doc_ids,
        doc_id_by_key_chs,
        doc_id_by_key_en,
        "assemble_dialogue_stage",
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
    sub_c, sub_e = sc or {}, se or {}
    if state.prebuilt_result is not None and (
        patched := asm.patch_preassembled_dialogue_result(
            state.prebuilt_result,
            missing_keys=state.preassembled_missing_keys,
            doc_id_by_key_chs=dc,
            doc_id_by_key_en=de,
            subtitle_doc_id_by_key_chs=sub_c,
            subtitle_doc_id_by_key_en=sub_e,
            previous_baseline=state.previous_baseline,
            baseline_doc_id_by_key_chs=bc,
            baseline_doc_id_by_key_en=be,
        )
    ):
        return patched
    return asm.build_dialogue_snapshot(
        state.raw_latest,
        doc_id_by_key_chs=dc,
        doc_id_by_key_en=de,
        subtitle_doc_id_by_key_chs=sub_c,
        subtitle_doc_id_by_key_en=sub_e,
        raw_textmap_chs=state.raw_textmap_chs,
        raw_textmap_en=state.raw_textmap_en,
        manual_textmap_chs=state.manual_textmap_chs,
        manual_textmap_en=state.manual_textmap_en,
        substitutions=substitutions,
        previous_baseline=state.previous_baseline,
        baseline_doc_id_by_key_chs=bc,
        baseline_doc_id_by_key_en=be,
        beta_provenance=state.beta_provenance,
        voice_entries=state.voice_entries,
    )


def extract_dialogue_stage(
    timeline: tl.SnapshotTimeline,
    *,
    schemas: SchemasInput,
    substitutions: SubstitutionTable,
    preassemble: bool = False,
    max_workers: int | None = None,
    executor: ProcessPoolExecutor | None = None,
    preloaded_boot: PreloadedBootInput | None = None,
) -> dm.DialogueExtractionState:
    return _extract_all_stages_impl(
        _side_from_snapshot(timeline.latest_rel, schemas),
        _side_from_snapshot(timeline.previous_rel, schemas),
        None,
        substitutions,
        preassemble,
        max_workers,
        executor,
        preloaded_boot,
    )["REL"]


def extract_dialogue_stage_from_specs(
    latest_rel_spec: dm.DialogueSnapshotSpec,
    previous_rel_spec: dm.DialogueSnapshotSpec | None,
    *,
    schemas: SchemasInput,
    substitutions: SubstitutionTable,
    preassemble: bool = False,
    max_workers: int | None = None,
    executor: ProcessPoolExecutor | None = None,
    preloaded_boot: PreloadedBootInput | None = None,
) -> dm.DialogueExtractionState:
    return extract_all_dialogue_stages_from_specs(
        dm.MultiChannelDialogueSpecs(latest_rel_spec, previous_rel_spec),
        schemas=schemas,
        substitutions=substitutions,
        preassemble=preassemble,
        max_workers=max_workers,
        executor=executor,
        preloaded_boot=preloaded_boot,
    )["REL"]


def run_all_dialogue_pipelines(
    timeline: tl.SnapshotTimeline,
    *,
    schemas: SchemasInput,
    substitutions: SubstitutionTable,
    textmap_doc_ids_by_channel: Mapping[Channel, _DocIds],
    subtitle_doc_ids_by_channel: Mapping[Channel, _DocIds] | None = None,
    previous_rel_textmap_doc_ids: _DocIds | None = None,
    max_workers: int | None = None,
) -> dict[Channel, dm.DialogueBuildResult]:
    stages = extract_all_dialogue_stages(
        timeline, schemas=schemas, substitutions=substitutions, max_workers=max_workers
    )
    results: dict[Channel, dm.DialogueBuildResult] = {}
    for ch, state in stages.items():
        if (tm_ids := textmap_doc_ids_by_channel.get(ch)) is None:
            raise ValueError(f"Missing textmap_doc_ids for active dialogue channel {ch!r}")
        results[ch] = assemble_dialogue_stage(
            state,
            substitutions=substitutions,
            textmap_doc_ids=tm_ids,
            subtitle_doc_ids=subtitle_doc_ids_by_channel.get(ch)
            if subtitle_doc_ids_by_channel
            else None,
            baseline_textmap_doc_ids=previous_rel_textmap_doc_ids
            if ch == "REL"
            else textmap_doc_ids_by_channel.get("REL"),
        )
    return results


def run_dialogue_pipeline(
    timeline: tl.SnapshotTimeline,
    *,
    schemas: SchemasInput,
    substitutions: SubstitutionTable,
    latest_rel_textmap_doc_ids: _DocIds | None = None,
    latest_rel_subtitle_doc_ids: _DocIds | None = None,
    previous_rel_textmap_doc_ids: _DocIds | None = None,
    doc_id_by_key_chs: Mapping[str, int] | None = None,
    doc_id_by_key_en: Mapping[str, int] | None = None,
    subtitle_doc_id_by_key_chs: Mapping[str, int] | None = None,
    subtitle_doc_id_by_key_en: Mapping[str, int] | None = None,
    max_workers: int | None = None,
) -> dm.DialogueBuildResult:
    dc, de = _require_docs(
        None,
        latest_rel_textmap_doc_ids,
        doc_id_by_key_chs,
        doc_id_by_key_en,
        "run_dialogue_pipeline",
    )
    st = extract_dialogue_stage(
        timeline, schemas=schemas, substitutions=substitutions, max_workers=max_workers
    )
    return assemble_dialogue_stage(
        st,
        substitutions=substitutions,
        latest_rel_subtitle_doc_ids=latest_rel_subtitle_doc_ids,
        baseline_textmap_doc_ids=previous_rel_textmap_doc_ids,
        doc_id_by_key_chs=dc,
        doc_id_by_key_en=de,
        subtitle_doc_id_by_key_chs=subtitle_doc_id_by_key_chs,
        subtitle_doc_id_by_key_en=subtitle_doc_id_by_key_en,
    )
