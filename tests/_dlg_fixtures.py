from __future__ import annotations

from collections.abc import Mapping, Sequence

import msgspec

from homodgcat.bundle import models as bm
from homodgcat.config import models as cm
from homodgcat.core import types as ct
from homodgcat.dialogue import assembler as asm
from homodgcat.dialogue import models as dm
from homodgcat.dialogue import ordering as do

type NpcSpec = tuple[int, int] | tuple[int, int, Mapping[str, object]]
type VoiceRefSpec = str | tuple[str, int]
type ChangePair = ct.ChangeKind | tuple[ct.ChangeKind | None, ct.ChangeKind | None]
type OptDocPair = tuple[Mapping[str, int] | None, Mapping[str, int] | None]
type OptStrPair = tuple[Mapping[str, str] | None, Mapping[str, str] | None]
type KeySeq = Sequence[int | str] | None
type StrMap = Mapping[str, str] | None
type IntT = tuple[int, ...]
type RN = dm.RawDialogNode
type CK = ct.CollectionKind
type QF = ct.QuestFamily
type VE = dm.DialogueVoiceEntry
type Coll = dm.DialogueCollectionRecord
type ClC = dm.DialogueChangelogCollectionRecord
type DL = dm.DialogueLineRecord

_SKIP = {"version", "previous_version"}
_EMPTY: dict[str, object] = {
    f.name: [] for f in msgspec.structs.fields(dm.DialogueBuildResult) if f.name not in _SKIP
}
_PAIRS = frozenset({"title", "desc", "num", "img", "image_title"})
_ALIAS_S = (
    "role_id:talk_role_id role_type:talk_role_type show_type:talk_show_type lines:line_count "
    "ov:override_line_count roles:talk_role_types role_ids:talk_role_ids family:quest_family "
    "fam:quest_family convs:conversation_count redacted:redacted_line_count "
    "voiced:voiced_line_count seq:seq_idx chs:doc_id_chs en:doc_id_en spk_id:speaker_id "
    "ov_id:override_speaker_id title_id:title_speaker_id next_json:next_dialog_ids_json "
    "quests:quest_count style:chapter_style fallback:is_metadata_fallback "
    "new_chs:new_line_count_chs new_en:new_line_count_en mod_chs:modified_line_count_chs "
    "mod_en:modified_line_count_en old_chs:old_doc_id_chs old_en:old_doc_id_en "
    "new_v_chs:new_voiced_line_count_chs new_v_en:new_voiced_line_count_en"
)
_ALIAS = {a: b for p in _ALIAS_S.split() for a, b in (p.split(":"),)}
_KN = "id content_hash next_dialogs talk_role_id talk_role_type"
_KC = "collection_id kind title_chs title_en line_count conversation_count"
_KV = "conversation_id conv_key collection_id source_kind line_count"
_KL = "line_id conversation_id collection_id seq_idx dialog_node_id text_key"
_KH = "chapter_id quest_family title_chs title_en quest_count conversation_count line_count"
_K_CSC, _K_CLC = "collection_id speaker_id line_count", "collection_id is_new_collection"
_K_CLS, _K_CLL = "collection_id speaker_id", "line_id change_kind_chs change_kind_en"


def _mk[T](cls: type[T], keys: str, vals: Sequence[object], kw: Mapping[str, object]) -> T:
    d = dict(zip(keys.split(), vals, strict=True)) if keys else {}
    for k, v in kw.items():
        if k in _PAIRS and isinstance(v, tuple) and len(v) == 2:
            p = "image_title" if k == "img" else k
            d[f"{p}_chs"], d[f"{p}_en"] = v
        elif k == "title" and isinstance(v, int):
            d["title_line_count"] = v
        else:
            d[_ALIAS.get(k, k)] = v
    return msgspec.convert(d, cls)


def node(nid: int, ch: int | None = None, nxt: IntT = (), **kw: object) -> RN:
    return _mk(dm.RawDialogNode, _KN, (nid, ch, nxt, "1001", "TALK_ROLE_NPC"), kw)


def graph(edges: Mapping[int, IntT], *, chash_self: bool = False) -> list[RN]:
    return [node(nid, nid if chash_self else None, nxt) for nid, nxt in edges.items()]


def talk(tid: int, rel: str, nodes: Sequence[RN], **kw: object) -> dm.RawTalk:
    p = rel if rel.startswith("BinOutput/") else f"BinOutput/Talk/{rel}"
    return _mk(dm.RawTalk, "talk_id source_path dialog_list", (tid, p, tuple(nodes)), kw)


def sub(sid: int, order: int = 1, **kw: object) -> dm.RawSubquest:
    fc, ct_t = dm.RawFinishCond, do.QUEST_CONTENT_COMPLETE_TALK
    ct_s, ct_p = do.QUEST_CONTENT_QUEST_STATE_EQUAL, "QUEST_CONTENT_FINISH_PLOT"
    ft, fs = kw.pop("finish_talks", ()), kw.pop("finish_sub_states", ())
    fp = kw.pop("finish_plots", ())
    assert isinstance(ft, Sequence) and isinstance(fs, Sequence) and isinstance(fp, Sequence)
    fcs = (
        *(fc(type=ct_t, param=(int(t),)) for t in ft if isinstance(t, int)),
        *(fc(type=ct_s, param=p) for p in fs if isinstance(p, tuple)),
        *(fc(type=ct_p, param=(int(c),)) for c in fp if isinstance(c, int)),
    )
    return _mk(dm.RawSubquest, "sub_id order finish_conds", (sid, order, fcs), kw)


def bc(
    sid: int | str, st: str = "2", cond_type: str = do.QUEST_COND_STATE_EQUAL
) -> dm.RawBeginCond:
    return dm.RawBeginCond(type=cond_type, param=(str(sid), st))


def qlink(tid: int, init_d: int | None = None, **kw: object) -> dm.RawQuestTalkLink:
    return _mk(dm.RawQuestTalkLink, "talk_id init_dialog", (tid, init_d), kw)


def qbin(qid: int, **kw: object) -> dm.RawQuestBinOutput:
    return _mk(dm.RawQuestBinOutput, "id", (qid,), kw)


def tlink(tid: int, target: int | None = None, **kw: object) -> dm.RawTalkLink:
    return _mk(dm.RawTalkLink, "talk_id target_id", (tid, target), kw)


def npcs(*specs: NpcSpec) -> dict[int, dm.RawNpc]:
    return {s[0]: _mk(dm.RawNpc, "id name_hash", s[:2], s[2] if len(s) == 3 else {}) for s in specs}


def dual_tm(
    pairs: Mapping[int | str, tuple[str, str]], *, auto_range: range | None = None
) -> tuple[dict[str, str], dict[str, str]]:
    chs = {str(k): f"行{k}" for k in auto_range or ()} | {str(k): v[0] for k, v in pairs.items()}
    en = {str(k): f"Line {k}" for k in auto_range or ()} | {str(k): v[1] for k, v in pairs.items()}
    return chs, en


def voice_entry(nid: int, *refs: VoiceRefSpec, ns: int = bm.VOICE_NS_DIALOG) -> VE:
    vr = dm.DialogueVoiceRefRecord
    items = tuple(vr(r, 0) if isinstance(r, str) else vr(r[0], r[1]) for r in refs)
    return dm.DialogueVoiceEntry(source_ns=ns, dialog_node_id=nid, refs=items)


def raw_snap(version: str = "7.3", **fields: object) -> dm.RawDialogueSnapshot:
    return _mk(dm.RawDialogueSnapshot, "version", (version,), fields)


def assemble(
    raw: dm.RawDialogueSnapshot,
    tm_chs: StrMap = None,
    tm_en: StrMap = None,
    *,
    doc_keys: KeySeq = None,
    doc_keys_chs: KeySeq = None,
    doc_keys_en: KeySeq = None,
    en_id_offset: int = 100_000,
    sub_ids: OptDocPair = (None, None),
    mtm: OptStrPair = (None, None),
    substitutions: cm.SubstitutionTable | None = None,
    previous_baseline: dm.DialogueBaselineSnapshot | None = None,
    base_ids: OptDocPair = (None, None),
    beta_provenance: dm.BetaProvenance | None = None,
    voice_entries: Sequence[VE] = (),
) -> dm.DialogueBuildResult:
    rc = dict(tm_chs) if tm_chs is not None else {str(k): f"t{k}" for k in (doc_keys or ())}
    re_ = dict(tm_en) if tm_en is not None else dict(rc)

    def _km(ks: KeySeq, tm: Mapping[str, str], off: int) -> dict[str, int]:
        src = ks if ks is not None else (doc_keys if doc_keys is not None else sorted(tm))
        return {str(k): i + off for i, k in enumerate(src, 1) if ks is not None or str(k) in tm}

    kc, ke = _km(doc_keys_chs, rc, 0), _km(doc_keys_en, re_, en_id_offset)
    sb, pb, bp, ve = substitutions, previous_baseline, beta_provenance, voice_entries
    return asm.build_dialogue_snapshot(
        raw, kc, ke, *sub_ids, rc, re_, *mtm, sb, pb, *base_ids, bp, ve
    )


def dlg_result(version: str = "7.2", **fields: object) -> dm.DialogueBuildResult:
    return msgspec.convert(_EMPTY | {"version": version} | fields, dm.DialogueBuildResult)


def spk(sid: int, chs: str, en: str, **kw: object) -> dm.SpeakerRecord:
    return _mk(dm.SpeakerRecord, "speaker_id name_chs name_en", (sid, chs, en), kw)


def coll(cid: str, kind: CK, chs: str = "", en: str = "", **kw: object) -> Coll:
    return _mk(dm.DialogueCollectionRecord, _KC, (cid, kind, chs, en, 1, 1), kw)


def conv(cid: int, key: str, coll_id: str, **kw: object) -> dm.ConversationRecord:
    return _mk(dm.ConversationRecord, _KV, (cid, key, coll_id, "talk", 1), kw)


def dline(
    lid: int, cv: int, col: str, seq: int, nid: int, key: str, *pos: int | None, **kw: object
) -> DL:
    p_map = dict(zip(("doc_id_chs", "doc_id_en", "speaker_id"), pos, strict=False))
    return _mk(dm.DialogueLineRecord, _KL, (lid, cv, col, seq, nid, key), p_map | kw)


def chap(cid: int, fam: QF, chs: str = "", en: str = "", **kw: object) -> dm.ChapterRecord:
    return _mk(dm.ChapterRecord, _KH, (cid, fam, chs, en, 1, 1, 1), kw)


def csc(coll_id: str, sid: int, lines: int, **kw: object) -> dm.CollectionSpeakerCountRecord:
    return _mk(dm.CollectionSpeakerCountRecord, _K_CSC, (coll_id, sid, lines), kw)


def cl_coll(coll_id: str, is_new: bool = False, **kw: object) -> ClC:
    return _mk(dm.DialogueChangelogCollectionRecord, _K_CLC, (coll_id, is_new), kw)


def cl_spk(coll_id: str, sid: int, **kw: object) -> dm.DialogueChangelogSpeakerRecord:
    return _mk(dm.DialogueChangelogSpeakerRecord, _K_CLS, (coll_id, sid), kw)


def cl_line(lid: int, kind: ChangePair, **kw: object) -> dm.DialogueChangelogLineRecord:
    kc, ke = (kind, kind) if isinstance(kind, str) else kind
    return _mk(dm.DialogueChangelogLineRecord, _K_CLL, (lid, kc, ke), kw)
