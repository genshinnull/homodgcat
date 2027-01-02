from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Literal, Self, cast

from homodgcat.bundle import models as bm
from homodgcat.bundle.manifest import build_manifest, compute_file_sha256, write_manifest
from homodgcat.core.tokenize import normalize_for_search
from homodgcat.core.types import ChangeKind, Channel, CollectionKind, QuestFamily
from homodgcat.core.version import encode_version
from homodgcat.pipeline.schema_sql import INDEXES_DDL, TABLES_DDL
from homodgcat.pipeline.tantivy_writer import build_tantivy_indexes

type Ch = Channel
type CK = CollectionKind
type QF = QuestFamily
type OptS = str | None
type S2 = tuple[str, str]
type SqlVersionSpec = tuple[str, Ch] | tuple[str, Ch, int, int, int]
type ChangePair = ChangeKind | tuple[ChangeKind | None, ChangeKind | None]
type ClRow = tuple[Ch, int, int, str, ChangeKind, int | None, int]
type OptElc = bm.EffectiveLatestChannel | None

_ALIAS_S = (
    "roles_rel:talk_role_types_rel_json roles_beta:talk_role_types_beta_json "
    "role_ids_rel:talk_role_ids_rel_json role_ids_beta:talk_role_ids_beta_json "
    "lines_rel:line_count_rel lines_beta:line_count_beta fam:quest_family family:quest_family "
    "order:sort_order src_id:source_id lines:line_count convs:conversation_count "
    "redacted:redacted_line_count voiced:voiced_line_count quests:quest_count sub_id:subquest_id "
    "seq:seq_idx style:chapter_style series_id:series tag:quest_tag chs:doc_id_chs en:doc_id_en "
    "spk:speaker_id role_id:talk_role_id rt_id:talk_role_type_id role_type_id:talk_role_type_id "
    "ov_spk:override_speaker_id title_spk:title_speaker_id next_json:next_dialog_ids_json "
    "fallback:is_metadata_fallback new_chs:new_line_count_chs new_en:new_line_count_en "
    "mod_chs:modified_line_count_chs mod_en:modified_line_count_en old_chs:old_doc_id_chs "
    "old_en:old_doc_id_en unredacted:has_unredacted_speakers meta_chs:metadata_speakers_chs_json "
    "meta_en:metadata_speakers_en_json spk_chs:speaker_chs spk_en:speaker_en "
    "chains:has_dialog_chains ov_rel:override_line_count_rel ov_beta:override_line_count_beta "
    "title_rel:title_line_count_rel title_beta:title_line_count_beta "
    "new_v_chs:new_voiced_line_count_chs new_v_en:new_voiced_line_count_en "
    "ov:override_variants_json title_v:title_variants_json"
)
_ALIASES = {a: b for p in _ALIAS_S.split() for a, b in (p.split(":"),)}
_K_CH = "channel chapter_id quest_family quest_count conversation_count line_count"
_K_COL = "channel collection_id kind sort_order line_count conversation_count"
_K_QS = "channel quest_id subquest_id cutscene_id subtitle_key seq_idx"
_K_CV = (
    "conversation_id conv_key collection_id source_kind talk_type seq_idx line_count in_rel in_beta"
)
_K_LN = "line_id conversation_id collection_id seq_idx dialog_node_id text_key in_rel in_beta"
_K_RT = "redacted_talk_id channel collection_id seq_idx source_kind line_count"
_K_RL = "redacted_talk_id seq_idx source_ns dialog_node_id text_key"
_K_Q, _K_SC = "channel quest_id collection_id", "channel collection_id speaker_id line_count"
_K_CLL = "channel line_id change_kind_chs change_kind_en"
_K_CLC, _K_CLS = "channel collection_id is_new_collection", "channel collection_id speaker_id"
_T_K = ("src", "span_id", "in_rel", "in_beta", "has_rel", "rel_ref", "beta_ref")
_S_KS = "in_rel in_beta roles_rel roles_beta role_ids_rel role_ids_beta lines_rel lines_beta"
_BD_COLS = """\
W\tREL\tquest:100\t共享任务正式版\tShared Quest REL\t正式版描述\tREL desc\tAQ\t100\t2\t1\t0
Q\tREL\tquest:100\t正式服任务\tRel Quest\t正式服描述\tRel desc\tAQ\t100\t2\t1\t0
W\tREL\tquest:101\t正式服专属任务\tRel Only Quest\t专属描述\tRel only desc\tAQ\t101\t1\t1\t0
W\tREL\tanecdote:10\t正式服逸闻\tRel Anecdote\t\t\t\t10\t0\t0\t0
W\tBETA\tquest:100\t共享任务测试版\tShared Quest BETA\t测试版描述\tBETA desc\tAQ\t100\t1\t1\t0
A\tBETA\tquest:200\t测试服混合任务\tBeta Mixed Quest\t混合描述\tMixed desc\tAQ\t200\t2\t1\t3
A\tBETA\tquest:201\t测试服保密任务\tBeta Redacted Quest\t保密描述\tRedacted desc\tAQ\t201\t0\t0\t5
Q\tBETA\tquest:202\t测试服空白任务\tBeta Empty Quest\t\t\tAQ\t202\t0\t0\t0
W\tBETA\tanecdote:20\t测试服逸闻\tBeta Anecdote\t\t\t\t20\t0\t0\t4
Q\tBETA\tactivity_talk:600\t测试服活动直属对话\tBeta Event Direct Talks\t\t\t\t600\t0\t0\t0
A\tBETA\tglobal_dialog\t全局对话池\tGlobal Dialog\t\t\t\t999\t1\t1\t2
P\tBETA\treminder\tReminder\tReminder\t\t\t\t1000\t0\t0\t0
P\tBETA\tquest:300\t世界任务测试\tBeta World Quest\t\t\tWQ\t300\t0\t0\t2"""
_BD_QUESTS = """\
A\tREL\t100\t10\t0\t1\tRelTag\t500||W\tREL\t101\t10\t1\t1\tRelTag\t500
W\tBETA\t100\t10\t0\t1\tSharedBetaTag\t||A\tBETA\t200\t20\t0\t2\tBetaMixedTag\t600
A\tBETA\t201\t20\t1\t2\tBetaRedactedTag\t||Q\tBETA\t202\t20\t2\t2\t\t||P\tBETA\t300\t\t0\t\tBetaWorldTag\t"""
_BD_SUBQ = """\
W\tREL\t10001\t100\t正式步骤\tRel step\t正式目标\tRel obj
Q\tREL\t10001\t100\t步骤描述\tStep desc\t目标\tObjective
W\tREL\t10101\t101\t专属步骤\tRel only step\t专属目标\tRel only obj
W\tBETA\t10001\t100\t测试共享步骤\tBeta shared step\t目标\tObj
A\tBETA\t20001\t200\t测试步骤\tBeta step\t测试目标\tBeta obj"""
_BD_CONVS = """\
W\tREL\t1\ttalk:shared_conv\tquest:100\t10001\ttalk\tQUEST\t1001\t2
Q\tREL\t1\ttalk:1001\tquest:100\t10001\ttalk\tQUEST\t1001\t2
W\tREL\t2\ttalk:rel_only\tquest:101\t10101\ttalk\tQUEST\t1002\t1
W\tBETA\t10\ttalk:shared_conv\tquest:100\t10001\ttalk\tQUEST\t1001\t1
W\tBETA\t11\ttalk:beta_only\tquest:200\t20001\ttalk\tQUEST\t2001\t2
Q\tBETA\t2\ttalk:2001\tquest:200\t20001\ttalk\tQUEST\t2001\t2
W\tBETA\t12\tglobal:7001\tglobal_dialog\t\tglobal_dialog\t\t\t1
Q\tBETA\t3\tglobal:7001\tglobal_dialog\t\tglobal_dialog\t\t\t1"""
_BD_LINES = """\
W\tREL\t1\t1\tquest:100\t0\t100101\tk_shared\t1\t2\t3\t3003
Q\tREL\t1\t1\tquest:100\t0\t100101\tk_shared\t1\t2\t1\t1001
A\tREL\t2\t1\tquest:100\t1\t100102\tk_rel_only\t11\t12\t1\t1001
W\tREL\t3\t2\tquest:101\t0\t100201\tk_rel_only\t11\t12\t1\t1001
W\tBETA\t10\t10\tquest:100\t0\t100101\tk_shared\t1\t2\t3\t3003
W\tBETA\t11\t11\tquest:200\t0\t200101\tk_shared\t1\t2\t2\t2002
W\tBETA\t12\t11\tquest:200\t1\t200102\tk_beta_mod\t5\t6\t2\t2002
W\tBETA\t13\t12\tglobal_dialog\t0\t700101\tk_beta_pool\t7\t8\t2\t2002
Q\tBETA\t3\t2\tquest:200\t0\t200101\tk_shared\t1\t2\t2\t2002
Q\tBETA\t4\t2\tquest:200\t1\t200102\tk_beta_mod\t5\t6\t2\t2002
Q\tBETA\t5\t3\tglobal_dialog\t0\t700101\tk_beta_pool\t7\t8\t2\t2002"""
_BD_SC = """\
W\tREL\tquest:100\t1\t1\t0||W\tREL\tquest:100\t3\t1\t0||W\tREL\tquest:101\t1\t1\t0
Q\tREL\tquest:100\t1\t2\t0||W\tBETA\tquest:100\t3\t1\t0||A\tBETA\tquest:200\t2\t2\t0
W\tBETA\tquest:200\t4\t0\t1||Q\tBETA\tquest:200\t3\t0\t1||A\tBETA\tquest:201\t2\t0\t1
A\tBETA\tquest:201\t4\t0\t1||Q\tBETA\tquest:201\t3\t0\t1||A\tBETA\tglobal_dialog\t2\t1\t0"""


def open_sqlite_db(db_path: Path, *, init_schema: bool = True) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON")
    if init_schema:
        for ddl in (*TABLES_DDL, *INDEXES_DDL):
            conn.execute(ddl)
    return conn


def _d(keys: str, *vals: object) -> dict[str, object]:
    return dict(zip(keys.split(), vals, strict=True))


def _nc(pfx: str, c: str, e: str) -> dict[str, object]:
    k = f"{pfx}_chs {pfx}_en {pfx}_chs_norm {pfx}_en_norm"
    return _d(k, c, e, normalize_for_search(c), normalize_for_search(e))


def _pair(kw: dict[str, object], arg: str) -> S2:
    v = kw.pop(arg, ("", ""))
    assert isinstance(v, tuple) and len(v) == 2
    return str(v[0]), str(v[1])


def _oi(s: str) -> int | None:
    return int(s) if s else None


class SqliteBundleBuilder:
    def __init__(self, bundle_dir: Path, *, init_schema: bool = True) -> None:
        self.bundle_dir = bundle_dir
        self.bundle_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = bundle_dir / bm.SQLITE_FILENAME
        self.conn = open_sqlite_db(self.db_path, init_schema=init_schema)
        self._ver_rows: list[tuple[int, int, str, Ch, int, int, int]] = []
        self._code_to_seq: dict[int, int] = {}
        self._label_to_seq: dict[str, int] = {}

    def ins(self, tbl: str, vals: Sequence[object]) -> Self:
        self.conn.execute(f"INSERT INTO {tbl} VALUES ({','.join('?' * len(vals))})", vals)
        return self

    def insert(
        self, tbl: str, base: Mapping[str, object], kw: Mapping[str, object] | None = None
    ) -> Self:
        data = dict(base)
        for k, v in (kw or {}).items():
            data[_ALIASES.get(k, k)] = json.dumps(list(v)) if isinstance(v, (list, tuple)) else v
        cols, qs = ",".join(data), ",".join("?" * len(data))
        self.conn.execute(f"INSERT INTO {tbl} ({cols}) VALUES ({qs})", tuple(data.values()))
        return self

    def _many(self, tbl: str, ph: str, rows: Sequence[Sequence[object]]) -> Self:
        self.conn.executemany(f"INSERT INTO {tbl} VALUES ({ph})", rows)
        return self

    def versions(self, *specs: SqlVersionSpec) -> Self:
        for i, s in enumerate(specs):
            lbl, ch, tm, rd, sub = (s[0], s[1], 1, 1, 1) if len(s) == 2 else s
            code = encode_version(lbl)
            self._ver_rows.append((i, code, lbl, ch, tm, rd, sub))
            self._code_to_seq[code] = i
            self._label_to_seq[lbl] = i
            self.ins("versions", (i, code, lbl, ch, tm, rd, sub))
        return self

    def _mask_from_expr(self, expr: str) -> int:
        mask = 0
        all_seqs = [r[0] for r in self._ver_rows]
        for part in expr.split(","):
            tok = part.strip()
            if not tok:
                continue
            if "-" in tok:
                a, _, b = tok.partition("-")
                sa, sb = self._label_to_seq.get(a.strip()), self._label_to_seq.get(b.strip())
                if sa is not None and sb is not None:
                    for si in all_seqs:
                        if sa <= si <= sb:
                            mask |= 1 << si
            elif (si := self._label_to_seq.get(tok)) is not None:
                mask |= 1 << si
        return mask

    def _span_row(self, span_id: int, mask: int) -> tuple[object, ...]:
        vs = self._ver_rows
        n_vers = len(vs)
        rel_mask = sum(1 << r[0] for r in vs if r[3] == "REL")
        has_beta = any(r[3] == "BETA" for r in vs)
        irm = ibm = 0
        for sc, col in ((0, 4), (1, 5), (2, 6)):
            r_seq = next((r[0] for r in reversed(vs) if r[3] == "REL" and r[col]), None)
            b_seq = (
                next((r[0] for r in reversed(vs) if r[3] == "BETA" and r[col]), r_seq)
                if has_beta
                else None
            )
            if r_seq is not None and ((mask >> r_seq) & 1):
                irm |= 1 << sc
            if b_seq is not None and ((mask >> b_seq) & 1):
                ibm |= 1 << sc
        fs = bm.mask_first_seen_seq(mask)
        ls = bm.mask_last_seen_seq(mask)
        rm = mask & rel_mask
        hr = 1 if rm else 0
        lsr = bm.mask_last_seen_seq(rm) if rm else -1
        blob = bm.encode_version_mask(mask, n_vers)
        return (span_id, fs, ls, lsr, hr, irm, ibm, blob)

    def spans(self, *rows: tuple[int, str, str] | tuple[int, int]) -> Self:
        built: list[tuple[object, ...]] = []
        for item in rows:
            if len(item) == 2:
                sid, mask = item
            else:
                sid, sr, sa = item
                mask = self._mask_from_expr(sa or sr)
            built.append(self._span_row(sid, mask))
        return self._many("version_spans", "?,?,?,?,?,?,?,?", built)

    def text_one(self, did: int, loc: int, txt: str, ver: int, **kw: object) -> Self:
        g, key = kw.get, kw.get("key")
        src, ir, ib, hr = g("src", 0), g("in_rel", 1), g("in_beta", 1), g("has_rel", 1)
        sp = int(cast("int", g("span_id", 1)))
        self.ins("distinct_texts", (did, loc, src, txt, g("ruby_json", ""), sp))
        if key is not None:
            rr, br = int(cast("int", g("rel_ref", 1))), int(cast("int", g("beta_ref", 1)))
            vseq = self._code_to_seq.get(ver, ver if 0 <= ver < len(self._ver_rows) else 0)
            meta = bm.pack_record_meta(
                pair_first_seen_seq=vseq,
                in_latest_rel=bool(ir),
                in_latest_beta=bool(ib),
                has_rel=bool(hr),
                ref_kind_rel=rr,
                ref_kind_beta=br,
            )
            self.ins("text_records", (did, loc, src, key, sp, meta))
        return self

    def text_pair(self, c: int, e: int, ct: str, et: str, ver: int, **kw: object) -> Self:
        return self.text_one(c, 0, ct, ver, **kw).text_one(e, 1, et, ver, **kw)

    def changelog(self, *rows: ClRow) -> Self:
        return self._many("changelog_entries", "?,?,?,?,?,?,?,''", rows)

    def role_types(self, *rows: tuple[int, str]) -> Self:
        return self._many("talk_role_types", "?,?", rows)

    def speaker(self, sid: int, chs: str, en: str, **kw: object) -> Self:
        return self.insert("speakers", {"speaker_id": sid, **_nc("name", chs, en), "in_rel": 1}, kw)

    def activity(self, ch: Ch, aid: int, chs: str, en: str, *, is_new: int = 0) -> Self:
        d = {"channel": ch, "activity_id": aid, **_nc("name", chs, en), "is_new": is_new}
        return self.insert("activities", d)

    def chapter(self, ch: Ch, cid: int, fam: QF, **kw: object) -> Self:
        d = _d(_K_CH, ch, cid, fam, 1, 0, 0) | _nc("image_title", *_pair(kw, "img"))
        d |= _nc("num", *_pair(kw, "num")) | _nc("title", *_pair(kw, "title"))
        return self.insert("chapters", d, kw)

    def collection(self, ch: Ch, cid: str, kind: CK, title: S2 = ("", ""), **kw: object) -> Self:
        dc, de = _pair(kw, "desc")
        d = _d(_K_COL, ch, cid, kind, 0, 0, 0) | _nc("title", *title)
        return self.insert("dialogue_collections", d | {"desc_chs": dc, "desc_en": de}, kw)

    def activity_links(self, *rows: tuple[Ch, int, str, str]) -> Self:
        return self._many("activity_links", "?,?,?,?", rows)

    def quest(self, ch: Ch, qid: int, **kw: object) -> Self:
        if "seq" in kw:
            kw["chapter_seq_idx"] = kw.pop("seq")
        cid = kw.pop("cid", None)
        return self.insert("quests", _d(_K_Q, ch, qid, f"quest:{qid}" if cid is None else cid), kw)

    def subquest(
        self, ch: Ch, sid: int, qid: int, ord_: int, d: S2 = ("", ""), s: S2 = ("", "")
    ) -> Self:
        return self.ins("subquests", (ch, sid, qid, ord_, *d, *s))

    def quest_subtitle(
        self, ch: Ch, qid: int, sid: int | None, cs: int, key: str, **kw: object
    ) -> Self:
        return self.insert("quest_subtitles", _d(_K_QS, ch, qid, sid, cs, key, 0), kw)

    def conv(self, cid: int, key: str, coll: str, **kw: object) -> Self:
        oc, oe = _pair(kw, "origin_label")
        d = _d(_K_CV, cid, key, coll, "talk", "QUEST", 0, 1, 1, 0)
        return self.insert("conversations", d | {"origin_label_chs": oc, "origin_label_en": oe}, kw)

    def line(
        self, lid: int, cv: int, coll: str, seq: int, nid: int, key: str, **kw: object
    ) -> Self:
        return self.insert("dialogue_lines", _d(_K_LN, lid, cv, coll, seq, nid, key, 1, 0), kw)

    def speaker_count(self, ch: Ch, coll: str, sid: int, lines: int, **kw: object) -> Self:
        return self.insert("collection_speaker_counts", _d(_K_SC, ch, coll, sid, lines), kw)

    def cl_line(self, ch: Ch, lid: int, kind: ChangePair, **kw: object) -> Self:
        kc, ke = (kind, kind) if isinstance(kind, str) else kind
        return self.insert("dialogue_changelog_lines", _d(_K_CLL, ch, lid, kc, ke), kw)

    def cl_coll(self, ch: Ch, coll: str, is_new: int = 0, **kw: object) -> Self:
        return self.insert("dialogue_changelog_collections", _d(_K_CLC, ch, coll, is_new), kw)

    def cl_spk(self, ch: Ch, coll: str, sid: int, **kw: object) -> Self:
        return self.insert("dialogue_changelog_speakers", _d(_K_CLS, ch, coll, sid), kw)

    def voice_ref(self, nid: int, stem: str, **kw: object) -> Self:
        g = kw.get
        v = (g("ns", 0), nid, g("take", 0), stem, g("gender", 0), g("in_rel", 1), g("in_beta", 0))
        return self.ins("dialogue_voice_refs", v)

    def redacted_cue(self, ch: Ch, coll: str, seq: int, vd: str, tok: str, v: int, s: str) -> Self:
        return self.ins("redacted_collection_voice_cues", (ch, coll, seq, vd, tok, v, s))

    def redacted_talk(self, rtid: int, ch: Ch, coll: str, seq: int, **kw: object) -> Self:
        return self.insert("redacted_talks", _d(_K_RT, rtid, ch, coll, seq, "talk", 1), kw)

    def redacted_line(
        self, rtid: int, seq: int, nid: int, key: str, ns: int = 0, **kw: object
    ) -> Self:
        return self.insert("redacted_lines", _d(_K_RL, rtid, seq, ns, nid, key), kw)

    def commit_close(self) -> None:
        try:
            self.conn.commit()
            assert self.conn.execute("PRAGMA foreign_key_check").fetchall() == []
        finally:
            self.conn.close()

    def finalize(
        self,
        *,
        latest_rel: str,
        previous_rel: OptS = None,
        latest_beta: OptS = None,
        previous_beta_base: OptS = None,
        rel_effective: OptElc = None,
        beta_effective: OptElc = None,
        built_at_utc: str = "2026-12-15T00:00:00Z",
    ) -> tuple[Path, str]:
        self.commit_close()
        bd, db, elc = self.bundle_dir, self.db_path, bm.EffectiveLatestChannel
        build_tantivy_indexes(bd, db, heap_size=15_000_000, num_threads=1, max_workers=1)
        re_ = rel_effective or elc(textmap=latest_rel, dialogue=latest_rel)
        be_ = beta_effective or (
            elc(textmap=latest_beta, dialogue=latest_beta) if latest_beta else None
        )
        mf = build_manifest(
            bundle_dir=bd,
            latest_rel=latest_rel,
            previous_rel=previous_rel,
            latest_beta=latest_beta,
            previous_beta_base=previous_beta_base,
            effective_latest=bm.EffectiveLatest(rel=re_, beta=be_),
            built_at_utc=built_at_utc,
            max_workers=1,
        )
        write_manifest(bd, mf)
        return bd, compute_file_sha256(bd / bm.MANIFEST_FILENAME)


def build_beta_dialogue_bundle(
    bundle_dir: Path,
    *,
    variant: Literal["query", "web"] = "query",
    has_beta: bool = True,
    rel_dialogue: bool = True,
    beta_dialogue: bool = True,
    with_redacted_pool: bool = False,
) -> tuple[Path, str]:
    b, vr, vb = SqliteBundleBuilder(bundle_dir), encode_version("7.3"), encode_version("7.3.50")
    vs: list[SqlVersionSpec] = [("7.2", "REL"), ("7.3", "REL")]
    if has_beta:
        vs.append(("7.3.50", "BETA"))
    b.versions(*vs)
    if has_beta:
        b.spans(
            (1, "7.2-7.3", "7.2-7.3.50"),
            (2, "7.3", "7.3-7.3.50"),
            (3, "", "7.3.50"),
            (4, "7.3", "7.3"),
        )
        old_sp = 4
    else:
        b.spans((1, "7.2-7.3", "7.2-7.3"), (2, "7.3", "7.3"), (3, "", ""))
        old_sp = 2
    rr, br = 3 if rel_dialogue else 1, 3 if beta_dialogue else 1
    ib, web = int(has_beta), variant == "web"
    t_rows = (
        (1, 2, "共享星光台词", "Shared starlight line", vr, "k_shared", 0, 2, 1, ib, 1, rr, br),
        (3, 4, "旧版测试服台词", "Old beta line", vr, "k_beta_mod", 0, old_sp, 1, 0, 1, 1, 1),
        (5, 6, "新版测试服台词", "New beta line", vb, "k_beta_mod", 0, 3, 0, ib, 0, 1, br),
        (7, 8, "测试服新增池台词", "Beta pool line", vb, "k_beta_pool", 0, 3, 0, ib, 0, 1, br),
        (9, 10, "共享过场字幕", "Shared cutscene subtitle", vr, "sub_shared", 2, 2, 1, ib, 1, 1, 1),
        (11, 12, "正式服专属台词", "Rel exclusive line", vr, "k_rel_only", 0, 2, 1, ib, 1, rr, 1),
    )
    for c, e, ct, et, v, k, *rest in t_rows:
        b.text_pair(c, e, ct, et, v, key=k, **dict(zip(_T_K, rest, strict=True)))
    cls: tuple[ClRow, ...] = (
        ("REL", 0, 0, "k_rel_only", "added", None, 11),
        ("REL", 1, 0, "k_rel_only", "added", None, 12),
        ("BETA", 0, 0, "k_beta_mod", "modified", 3, 5),
        ("BETA", 1, 0, "k_beta_mod", "modified", 4, 6),
        ("BETA", 0, 0, "k_beta_pool", "added", None, 7),
        ("BETA", 1, 0, "k_beta_pool", "added", None, 8),
    )
    if web or has_beta:
        b.changelog(*(cls if has_beta else cls[:2]))
    tags = {"A", "W" if web else "Q"} | ({"P"} if with_redacted_pool else set())
    chs_on = ({"REL"} if rel_dialogue else set()) | ({"BETA"} if beta_dialogue else set())

    def _rows(spec: str) -> list[list[str]]:
        out = [p.split("\t") for line in spec.splitlines() for p in line.split("||")]
        return [r[1:] for r in out if r[0] in tags and r[1] in chs_on]

    if rel_dialogue or beta_dialogue:
        ir, idb, s_k = int(rel_dialogue), int(beta_dialogue), _S_KS.split()
        rt_r, rt_b = ("TALK_ROLE_NPC",) * ir, ("TALK_ROLE_NPC",) * idb
        i3r, i3b, z = (3003,) * ir, (3003,) * idb, (0, 0, (), (), (), (), 0, 0)
        b.role_types((1, "TALK_ROLE_NPC"))
        s3 = (3, "共享向导", "SharedGuide", ir, idb, rt_r, rt_b, i3r, i3b, ir, idb)
        m3, m4 = (3, "元数据幽灵", "MetaGhost", *z), (4, "元数据阿尔法", "AlphaMeta", *z)
        spks: list[tuple[object, ...]] = [
            (1, "正式服角色", "RelSpeaker", ir, 0, rt_r, (), (1001,) * ir, (), 2 * ir, 0),
            (2, "测试服主角", "BetaHero", 0, idb, (), rt_b, (), (2002,) * idb, 0, 3 * idb),
            *([s3, (4, "元数据幽灵", "MetaGhost", *z)] if web else [m3, m4]),
        ]
        for sid, sc, se, *rest in spks:
            assert isinstance(sid, int)
            b.speaker(sid, str(sc), str(se), **dict(zip(s_k, rest, strict=True)))
    n1, n2 = ("第一章", "Chapter I"), ("第二章", "Chapter II")
    if rel_dialogue:
        b.activity("REL", 500, "正式服活动", "Rel Event").activity_links(
            ("REL", 500, "chapter", "10")
        )
        qc, cc, lc = (2, 2, 3) if web else (1, 1, 2)
        t_rc = ("正式服章节", "Rel Chapter")
        b.chapter("REL", 10, "AQ", group_id=1, num=n1, title=t_rc, quests=qc, convs=cc, lines=lc)
    if beta_dialogue:
        b.activity("BETA", 600, "测试服活动", "Beta Event", is_new=1)
        lks: list[tuple[Ch, int, str, str]] = [
            ("BETA", 600, "chapter", "20"),
            ("BETA", 600, "quest", "200"),
        ]
        if web:
            t10 = ("测试服共享章节", "Beta Shared Chapter")
            b.chapter("BETA", 10, "AQ", group_id=1, num=n1, title=t10, quests=1, convs=1, lines=1)
        else:
            lks.append(("BETA", 600, "activity_talk", "activity_talk:600"))
        t20, q20, in20 = ("测试服章节", "Beta Chapter"), (2 if web else 3), (0 if web else 1)
        c20 = {"group_id": 2, "num": n2, "title": t20, "quests": q20, "convs": 1, "lines": 2}
        b.chapter("BETA", 20, "AQ", redacted=8, is_new=in20, **c20).activity_links(*lks)
    for ch, cid, tc, te, dc, de, fam, ord_, lns, cvs, red in _rows(_BD_COLS):
        kd, sep, num_s = cid.partition(":")
        ckw: dict[str, object] = {
            "desc": (dc, de),
            "fam": fam or None,
            "order": int(ord_),
            "src_id": int(num_s) if sep else None,
            "lines": int(lns),
            "convs": int(cvs),
        }
        b.collection(cast(Ch, ch), cid, cast(CK, kd), (tc, te), redacted=int(red), **ckw)
    for ch, qid, chid, sq, ser, tag, aid in _rows(_BD_QUESTS):
        qkw = {"chapter_id": _oi(chid), "seq": int(sq), "series": _oi(ser), "tag": tag or None}
        b.quest(cast(Ch, ch), int(qid), activity_id=_oi(aid), **qkw)
    for ch, sid, qid, dc, de, sc, se in _rows(_BD_SUBQ):
        b.subquest(cast(Ch, ch), int(sid), int(qid), 1, (dc, de), (sc, se))
    if rel_dialogue:
        b.quest_subtitle("REL", 100, 10001, 9001, "sub_shared", chs=9, en=10)
    if beta_dialogue:
        b.quest_subtitle("BETA", 200, 20001, 9002, "sub_shared", chs=9, en=10)
    for ch, cid, key, col, sq, sk, tt, tid, lns in _rows(_BD_CONVS):
        ir_, ib_ = (1, 0) if ch == "REL" else (0, 1)
        vkw = {"sub_id": _oi(sq), "source_kind": sk, "talk_type": tt or None, "talk_id": _oi(tid)}
        b.conv(int(cid), key, col, lines=int(lns), in_rel=ir_, in_beta=ib_, **vkw)
    for ch, lid, cv, col, sq, nid, tk, c, e, s, rid in _rows(_BD_LINES):
        ir_, ib_ = (1, 0) if ch == "REL" else (0, 1)
        lkw = {"chs": int(c), "en": int(e), "spk": int(s), "role_id": rid, "rt_id": 1}
        b.line(int(lid), int(cv), col, int(sq), int(nid), tk, in_rel=ir_, in_beta=ib_, **lkw)
    for ch, col, sid, cnt, fb in _rows(_BD_SC):
        b.speaker_count(cast(Ch, ch), col, int(sid), int(cnt), fallback=int(fb))
    if rel_dialogue:
        b.cl_line("REL", 2, "added").cl_coll("REL", "quest:100", 1, new_chs=2, new_en=2)
        b.cl_spk("REL", "quest:100", 1, new_chs=2, new_en=2)
    if beta_dialogue:
        ms, l2, l3 = (4 if web else 3), (12 if web else 4), (13 if web else 5)
        b.cl_line("BETA", l2, "modified", old_chs=3, old_en=4).cl_line("BETA", l3, "added")
        b.cl_coll("BETA", "quest:200", 0, new_chs=1, new_en=1, mod_chs=1, mod_en=1, redacted=2)
        b.cl_coll("BETA", "quest:201", 1, redacted=5)
        b.cl_coll("BETA", "global_dialog", 0, new_chs=1, new_en=1, redacted=2)
        b.cl_spk("BETA", "quest:200", 2, new_chs=1, new_en=1, mod_chs=1, mod_en=1)
        b.cl_spk("BETA", "global_dialog", 2, new_chs=1, new_en=1)
        fb_s = [("quest:200", ms), ("quest:201", 2), ("quest:201", ms)] + (
            [] if web else [("quest:201", 4)]
        )
        for col, sid in fb_s:
            b.cl_spk("BETA", col, sid, fallback=1)
        if with_redacted_pool:
            b.cl_coll("BETA", "quest:300", 1, redacted=2)
            for rt, sq, nid, tk, sc, se in (
                (1, 0, 910001, "rk_1", "测试服主角", "BetaHero"),
                (2, 1, 910002, "rk_2", "共享向导", "SharedGuide"),
            ):
                b.redacted_talk(
                    rt, "BETA", "global_dialog", sq, source_kind="global_dialog", unredacted=1
                )
                b.redacted_line(rt, 0, nid, tk, spk_chs=sc, spk_en=se)

    def _elc(v: str, has_d: bool) -> bm.EffectiveLatestChannel:
        return bm.EffectiveLatestChannel(
            textmap=v, readable=v, subtitle=v, dialogue=v if has_d else None
        )

    re_, be_ = _elc("7.3", rel_dialogue), _elc("7.3.50", beta_dialogue) if has_beta else None
    lb, pb = ("7.3.50", "7.3") if has_beta else (None, None)
    return b.finalize(
        latest_rel="7.3",
        previous_rel="7.2",
        latest_beta=lb,
        previous_beta_base=pb,
        rel_effective=re_,
        beta_effective=be_,
    )
