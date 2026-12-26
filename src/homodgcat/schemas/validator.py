from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from homodgcat.core.types import Locale
from homodgcat.schemas import helpers as hp
from homodgcat.schemas import models as sm
from homodgcat.schemas.helpers import Rows, col_vals, collect_int_ids, ids_where
from homodgcat.sources.timeline import Snapshot

_ID_SPECS: tuple[tuple[str, str, str], ...] = (
    ("npc", sm.NPC_TABLE, "id"),
    ("quest", sm.MAIN_QUEST_TABLE, "id"),
    ("avatar", sm.AVATAR_TABLE, "id"),
    ("furniture", sm.HOMEWORLD_FURNITURE_TABLE, "id"),
    ("furniture_suite", sm.FURNITURE_SUITE_TABLE, "suiteID"),
    ("homeworld_npc", sm.HOMEWORLD_NPC_TABLE, "npcID"),
    ("scenery", sm.QUEST_PRIMARY_SCENERY_TABLE, "sceneryId"),
    ("activity", sm.NEW_ACTIVITY_TABLE, "activityId"),
    ("chapter", sm.CHAPTER_TABLE, "id"),
    ("reminder", sm.REMINDER_TABLE, "id"),
    ("loc", sm.LOCALIZATION_TABLE, "id"),
    ("talk_excel", sm.TALK_EXCEL_TABLE, "id"),
)
_CORE_TM_RULES: tuple[tuple[str, str], ...] = (
    (sm.MANUAL_TEXTMAP_TABLE, "textMapContentTextMapHash"),
    (sm.DOCUMENT_TABLE, "titleTextMapHash"),
    *((tbl, "nameTextMapHash") for tbl, _ in hp.EQUIP_TITLE_TABLES),
)
_DL_RULES = (
    "dialogList.talkContentTextMapHash dialogList.talkRoleNameTextMapHash! "
    "dialogList.talkTitleTextMapHash! dialogList.talkShowType^TALK_SHOW_ "
    "dialogList.optionIcon^UI_Icon_ dialogList.talkRole.type^TALK_ROLE_"
)
_DIALOGUE_RULES: tuple[tuple[str, str], ...] = (
    (sm.GADGET_TABLE, "nameTextMapHash@0.01"),
    (sm.NPC_TABLE, "nameTextMapHash jsonName=ReadableNPC"),
    (sm.AVATAR_TABLE, "nameTextMapHash"),
    (sm.FURNITURE_SUITE_TABLE, "suiteNameTextMapHash suiteDescTextMapHash"),
    (sm.HOMEWORLD_FURNITURE_TABLE, "nameTextMapHash descTextMapHash"),
    (sm.NEW_ACTIVITY_TABLE, "nameTextMapHash"),
    (
        sm.MAIN_QUEST_TABLE,
        (
            "titleTextMapHash descTextMapHash suggestTrackMainQuestList:quest chapterId:chapter "
            "activityId:activity mainQuestTag^MAINQUEST_TAG_ showType^QUEST_HIDDEN "
            "type=AQ|LQ|EQ|WQ|IQ"
        ),
    ),
    (
        sm.CHAPTER_TABLE,
        (
            "chapterTitleTextMapHash chapterNumTextMapHash chapterImageTitleTextMapHash@0.05 "
            "beginQuestId:quest/100 endQuestId:quest/100 groupId:chapter style^CHAPTER_STYLE_TYPE_"
        ),
    ),
    (sm.ANECDOTE_TABLE, "titleTextMapHash descTextMapHash storyboardIds:storyboard"),
    (sm.REMINDER_TABLE, "contentTextMapHash speakerTextMapHash nextReminderId:reminder"),
    (sm.QUEST_CODEX_TABLE, "chapterId:chapter parentQuestId:quest"),
    (sm.MAIN_QUEST_FMT_RELATE_TABLE, "mainQuestID:quest preMainQuestIds:quest"),
    (sm.NEW_ACTIVITY_MAIN_QUEST_TABLE, "activityType:activity questIdList:quest"),
    (sm.HOMEWORLD_NPC_TABLE, "npcID:npc avatarID:avatar furnitureID:furniture"),
    (
        sm.HOMEWORLD_EVENT_TABLE,
        "avatarID:avatar furnitureSuitID:furniture_suite eventType^HOME_AVATAR_",
    ),
    (sm.QUEST_PRIMARY_SCENERY_TABLE, "activityCondId:activity/1000 questIdList:quest"),
    (
        sm.TALK_EXCEL_TABLE,
        (
            "npcId:npc nextTalks:talk_excel@0.5 loadType^TALK_ performCfg~Dialogue/ "
            "beginCond.type=QUEST_COND_ANECDOTE_STATE_EQUALS"
        ),
    ),
    (sm.BINOUTPUT_TALK_GROUP, _DL_RULES),
    (sm.BINOUTPUT_TALK_COOP_GROUP, _DL_RULES),
    (
        sm.BINOUTPUT_QUEST_GROUP,
        (
            f"{_DL_RULES} id:quest subQuests.subId:quest/100 subQuests.exclusiveNpcList:npc "
            "talks.npcId:npc subQuests.finishCond.type^QUEST_CONTENT_ "
            "subQuests.showType^QUEST_HIDDEN talks.beginCond.type^QUEST_COND_ "
            "talks.beginCondComb^LOGIC_"
        ),
    ),
    (sm.BINOUTPUT_ACTIVITY_GROUP, "activityId:activity talks.npcId:npc"),
    (sm.BINOUTPUT_NPC_GROUP, "npcId:npc talks.npcId:npc"),
    (sm.BINOUTPUT_BLOSSOM_GROUP, "npcId:npc loadType=TALK_BLOSSOM"),
    (sm.BINOUTPUT_FURNITURE_GROUP, "furnitureId:furniture talks.questId:furniture"),
    (sm.BINOUTPUT_SCENERY_GROUP, "sceneryId:scenery talks.questId:scenery"),
    (sm.BINOUTPUT_GADGET_GROUP, "talks.questId:quest"),
    (sm.BINOUTPUT_STORYBOARD_GROUP, "talks.questId:storyboard_or_quest"),
    (
        sm.BINOUTPUT_CODEX_QUEST_GROUP,
        (
            "subQuests.subQuestTitle.textId mainQuestId:quest "
            "subQuests.items.itemType=SingleDialogGender "
            "subQuests.items.speakerText.textType=SpeakerPlayer|SpeakerKnown"
        ),
    ),
    (sm.BINOUTPUT_STORY_GROUP, "mainQuestContainer.mainQuestId:quest@0.9"),
    (sm.BINOUTPUT_CUTSCENE_GROUP, "normal.videoConfig.subtitleId:loc"),
)


def _walk_nested(
    root: Rows,
    path: str,
    fmap: Mapping[str, str],
    bucket: dict[str, Rows],
    cache: hp.SnapshotDataCache | None,
) -> Rows:
    if path in bucket:
        return bucket[path]
    cur, parts = root, path.split(".")
    for i in range(1, len(parts) + 1):
        pfx = ".".join(parts[:i])
        if pfx not in bucket:
            k = fmap[pfx]
            bucket[pfx] = (
                cache.nested_rows(cur, k) if cache is not None else hp.extract_nested_rows(cur, k)
            )
        cur = bucket[pfx]
    return cur


def _field_ok(rows: Rows, raw: str, kind: sm.FieldKind, cache: hp.SnapshotDataCache | None) -> bool:
    if cache is not None:
        if cache.has_source_profile(rows):
            return cache.source_profile(rows).matches_kind(raw, kind)
        if (sup := cache.superset_source_profile(rows)) is not None and sup.matches_kind(raw, kind):
            return any(row.get(raw) is not None for row in rows)
        if (cached := cache.cached_field_kind(rows, raw, kind)) is not None:
            return cached
    return hp.field_matches_kind(rows, raw, kind)


def validate_source_fields(
    source_path: str,
    rows: Rows,
    field_map: Mapping[str, str],
    *,
    required_fields: Sequence[str],
    field_kinds: Mapping[tuple[str, str], sm.FieldKind],
    optional_fields: Sequence[str] = (),
    cache: hp.SnapshotDataCache | None = None,
    nested_cache: dict[str, Rows] | None = None,
) -> tuple[list[sm.FieldDiagnostic], list[str]]:
    diags, errs, seen = list[sm.FieldDiagnostic](), list[str](), dict[tuple[str, str], str]()
    nested = nested_cache if nested_cache is not None else {}
    nested[""], declared = rows, set(required_fields) | set(optional_fields)
    items = (*((f, True) for f in required_fields), *((f, False) for f in optional_fields))
    for canon, is_req in items:
        if not (raw := field_map.get(canon)):
            if is_req:
                errs.append(f"Missing mapping for {source_path}.{canon}")
            elif raw is not None:
                errs.append(f"Empty raw key mapping for optional {source_path}.{canon}")
            continue
        parent = canon.rpartition(".")[0]
        if (dk := (parent, raw)) in seen:
            errs.append(f"Duplicate raw key {raw!r} mapped to {source_path}.{seen[dk]} and {canon}")
        else:
            seen[dk] = canon
        if parent:
            parts = canon.split(".")
            ancs = [".".join(parts[:i]) for i in range(1, len(parts))]
            if all(field_map.get(a) for a in ancs):
                _walk_nested(rows, parent, field_map, nested, cache)
            elif any(a in declared for a in ancs):
                continue
            else:
                parent = ""
        kind = field_kinds[(source_path, canon)]
        if not _field_ok(nested[parent], raw, kind, cache):
            errs.append(
                f"{source_path}.{canon} -> {raw!r}: "
                f"column missing or fails expected JSON type {kind!r}"
            )
            continue
        diags.append(
            sm.FieldDiagnostic(
                source=source_path, canonical_field=canon, raw_key=raw, detail=f"type={kind} ok"
            )
        )
    return diags, errs


@dataclass(slots=True)
class _Validator:
    cache: hp.SnapshotDataCache
    mapping: sm.FieldMapping
    textmap_keys: set[int]
    cfg: sm.ResolverConfig
    diagnostics: list[sm.FieldDiagnostic] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    loaded: dict[str, Rows] = field(default_factory=dict)
    bin_nested: dict[str, dict[str, Rows]] = field(default_factory=dict)

    def load_batch(
        self,
        sources: Sequence[str],
        errs_out: list[str],
        *,
        loader: Callable[[str, Mapping[str, str]], Rows | None] | None = None,
        opt: frozenset[str] = frozenset(),
    ) -> None:
        for src in sources:
            if src not in self.mapping.sources:
                if src not in opt:
                    errs_out.append(
                        f"Missing source {src!r} in FieldMapping {self.mapping.version!r}"
                    )
                continue
            fmap = self.mapping.sources[src].fields
            try:
                rows = self.cache.excel_rows(src) if loader is None else loader(src, fmap)
            except sm.SchemaError as exc:
                errs_out.append(str(exc))
                continue
            if rows is None:
                continue
            self.loaded[src] = rows
            gn = self.bin_nested.setdefault(src, {}) if loader is not None else None
            diags, errs = validate_source_fields(
                src,
                rows,
                fmap,
                required_fields=sm.ALL_SCHEMA_SOURCES[src],
                optional_fields=sm.DIALOGUE_OPTIONAL_FIELDS.get(src, ()),
                field_kinds=sm.ALL_FIELD_KINDS,
                cache=self.cache,
                nested_cache=gn,
            )
            self.diagnostics.extend(diags)
            errs_out.extend(errs)

    def nested(self, src: str, path: str) -> Rows:
        fmap, bucket = self.mapping.get_fields(src), self.bin_nested.setdefault(src, {})
        return _walk_nested(self.loaded[src], path, fmap, bucket, self.cache)

    def target(self, src: str, fld: str, rows: Rows | None = None) -> tuple[str, Rows] | None:
        if src not in self.loaded:
            return None
        fmap, parent = self.mapping.get_fields(src), fld.rpartition(".")[0]
        if not (raw := fmap.get(fld)) or (rows is None and parent and parent not in fmap):
            return None
        out_r = (
            rows if rows is not None else (self.nested(src, parent) if parent else self.loaded[src])
        )
        return raw, out_r

    def ids(self, src: str, fld: str = "id") -> set[int]:
        return collect_int_ids(self.loaded[src], self.mapping.get_fields(src)[fld])

    def fk(
        self,
        src: str,
        fld: str,
        tgts: set[int],
        *,
        rows: Rows | None = None,
        rate: float | None = None,
        n: int = 1,
        div: int = 1,
    ) -> None:
        if (tgt := self.target(src, fld, rows)) is None:
            return
        raw, t_rows = tgt
        thr = self.cfg.min_fk_join_rate if rate is None else rate
        _, hits, r = (
            hp.int_list_fk_stats(t_rows, raw, tgts, strict_int_list=True)
            if sm.ALL_FIELD_KINDS.get((src, fld)) == "int_list"
            else hp.int_hit_stats(t_rows, raw, tgts, divisor=div, strict_int=True)
        )
        if hits < n or r < thr:
            self.errors.append(f"{src}.{fld} -> {raw!r}: join rate {r:.1%} ({hits}) too low")

    def prefix(self, src: str, fld: str, pfx: str, *, rows: Rows | None = None) -> None:
        if (tgt := self.target(src, fld, rows)) is not None and not hp.has_prefix_values(
            tgt[1], tgt[0], pfx
        ):
            self.errors.append(f"{src}.{fld} -> {tgt[0]!r}: no {pfx}* values found")

    def apply_rules(
        self, rules: Sequence[tuple[str, str]], ids: Mapping[str, set[int]] | None = None
    ) -> None:
        id_map = ids or {}
        for src, spec in rules:
            for tok in spec.split():
                if "^" in tok:
                    fld, _, pfx = tok.partition("^")
                    self.prefix(src, fld, pfx)
                elif "=" in tok or "~" in tok:
                    sep = "=" if "=" in tok else "~"
                    fld, _, val = tok.partition(sep)
                    if (tgt := self.target(src, fld)) is not None:
                        raw, rows = tgt
                        vals = frozenset(val.split("|")) if sep == "=" else None
                        ok = bool(rows) and any(
                            isinstance(x, str) and (x in vals if vals is not None else val in x)
                            for x in col_vals(rows, raw)
                        )
                        if not ok:
                            self.errors.append(f"{src}.{fld} -> {raw!r}: no {val!r} values found")
                elif ":" in tok:
                    fld, _, rhs = tok.partition(":")
                    tgt_div, _, rate_s = rhs.partition("@")
                    t_name, _, div_s = tgt_div.partition("/")
                    if tgts := id_map.get(t_name):
                        div, rate = int(div_s) if div_s else 1, float(rate_s) if rate_s else None
                        self.fk(src, fld, tgts, div=div, rate=rate)
                else:
                    fld, _, rate_s = tok.removesuffix("!").partition("@")
                    if (tgt := self.target(src, fld)) is not None:
                        raw, rows = tgt
                        thr = float(rate_s) if rate_s else self.cfg.min_textmap_hit_rate
                        nz, hits, r = hp.int_hit_stats(
                            rows, raw, self.textmap_keys, positive_only=False, strict_int=True
                        )
                        if (
                            (tok.endswith("!") and not nz)
                            or hits < self.cfg.min_textmap_matches
                            or r < thr
                        ):
                            self.errors.append(
                                f"{src}.{fld} -> {raw!r}: TextMap hit rate {r:.1%} ({hits}) too low"
                            )

    def raise_if_errors(self, snapshot: Snapshot) -> None:
        if self.errors:
            ver = f"{snapshot.version.label} (mapping {self.mapping.version!r})"
            raise sm.SchemaValidationError(
                f"Schema validation failed for snapshot {ver}:\n- " + "\n- ".join(self.errors)
            )


def _validate_interaction(v: _Validator, ids: Mapping[str, set[int]]) -> None:
    if (ia := sm.BINOUTPUT_INTERACTION_GROUP) not in v.loaded:
        return
    ia_f = v.mapping.get_fields(ia)
    tk = ia_f["group.type"]
    dlg_r, oth_r, bs_r, sel_r, cs_r = hp.partition_interaction_actions(v.nested(ia, "group"), tk)
    known = v.ids(sm.TALK_EXCEL_TABLE, "initDialog")
    for sg in (sm.BINOUTPUT_TALK_GROUP, sm.BINOUTPUT_QUEST_GROUP):
        if sg in v.loaded:
            dl_k = v.mapping.get_fields(sg)["dialogList.id"]
            known.update(collect_int_ids(v.nested(sg, "dialogList"), dl_k, positive_only=True))
    if not dlg_r:
        v.errors.append(f"{ia}.group.type -> {tk!r}: no 'DIALOG' action values found")
    else:
        v.fk(ia, "group.dialogID", known, rows=dlg_r, rate=0.02)
    if ak := ia_f.get("group.audioDialogID"):
        if any(ak in r for r in dlg_r):
            v.errors.append(
                f"{ia}.group.audioDialogID ({ak!r}): unexpectedly present on DIALOG actions"
            )
        _, ah, ar = hp.int_hit_stats(bs_r, ak, known, strict_int=True)
        if ah < 1 or ar < 0.02:
            t100 = {t for t in ids["talk_excel"] if t >= 100}
            v.fk(ia, "group.audioDialogID", t100, rows=bs_r, div=100, rate=0.50)
    ia_grp_ids = (
        collect_int_ids(v.nested(ia, "groupId"), ia_f["groupId.grpId"], positive_only=True)
        if {"group.dialogIDList", "group.grpIDList", "groupId", "groupId.grpId"} <= ia_f.keys()
        else set()
    )
    cs_g = sm.BINOUTPUT_CUTSCENE_GROUP
    cs_stems = v.cache.int_stems(cs_g) if v.cache.has_binoutput_group(cs_g) else set()
    for fld, rows, tgts, mr in (
        ("group.dialogIDOther", oth_r, known, 0.02),
        ("group.dialogIDList", sel_r, known, 0.02),
        ("group.grpIDList", sel_r, ia_grp_ids, 0.50),
        ("group.cutsceneIndex", cs_r, cs_stems, 0.50),
    ):
        if tgts:
            v.fk(ia, fld, tgts, rows=rows, rate=mr)


def _validate_dialogue_sources(v: _Validator, textmap_lengths: hp.TextMapLengths) -> None:
    struct_errs: list[str] = []
    v.load_batch(sm.DIALOGUE_EXCEL_TABLES, struct_errs, opt=sm.OPTIONAL_DIALOGUE_SOURCES)
    sb_stems: set[int] = set()

    def _load_bin(src: str, fmap: Mapping[str, str]) -> Rows | None:
        nonlocal sb_stems
        sampled = src in (sm.BINOUTPUT_TALK_GROUP, sm.BINOUTPUT_INTERACTION_GROUP)
        raw_docs = v.cache.binoutput_group_values(
            src, max_files=v.cfg.talk_sample_size if sampled else None
        )
        if src == sm.BINOUTPUT_STORYBOARD_GROUP:
            sb_stems = v.cache.int_stems(sm.BINOUTPUT_STORYBOARD_GROUP)
        req_k = v.mapping.sources[src].required_element_keys
        if not (active := hp.filter_active_binoutput_docs(raw_docs, src, fmap, req_k)):
            struct_errs.append(
                f"{src}: 0 active files matched FieldMapping after stale-file exclusion"
            )
            return None
        return v.cache.canonicalize_source_rows(src, active)

    v.load_batch(
        sm.DIALOGUE_BINOUTPUT_GROUPS,
        struct_errs,
        loader=_load_bin,
        opt=sm.OPTIONAL_DIALOGUE_SOURCES,
    )
    if struct_errs:
        v.errors.extend(struct_errs)
        return

    ids = {name: v.ids(src, fld) if src in v.loaded else set() for name, src, fld in _ID_SPECS}
    te_t, npc_t = sm.TALK_EXCEL_TABLE, sm.NPC_TABLE
    te_f = v.mapping.get_fields(te_t)
    sb_q = ids_where(v.loaded[te_t], te_f["questId"], te_f["loadType"], "TALK_STORYBOARD", pos=True)
    ids["storyboard"], ids["storyboard_or_quest"] = sb_stems or sb_q, sb_stems | ids["quest"]
    v.apply_rules(_DIALOGUE_RULES, ids)

    npc_f = v.mapping.get_fields(npc_t)
    if ids["homeworld_npc"]:
        for bf in ("isDaily", "isActivityDailyNpc"):
            if (bk := npc_f.get(bf)) and (
                ov := ids_where(v.loaded[npc_t], npc_f["id"], bk, True) & ids["homeworld_npc"]
            ):
                v.errors.append(
                    f"{npc_t}.{bf} -> {bk!r}: {len(ov)} HomeWorldNPC IDs marked {bf}=True"
                )

    if textmap_lengths and (an_t := sm.ANECDOTE_TABLE) in v.loaded:
        ar, af = v.loaded[an_t], v.mapping.get_fields(an_t)
        tl = hp.textmap_avg_length(ar, af["titleTextMapHash"], textmap_lengths)
        dl = hp.textmap_avg_length(ar, af["descTextMapHash"], textmap_lengths)
        if tl > 0 and dl > 0 and tl >= dl:
            v.errors.append(f"{an_t}: titleTextMapHash ({tl:.1f}) >= descTextMapHash ({dl:.1f})")

    _validate_interaction(v, ids)

    st_g, p, it_p = (
        sm.BINOUTPUT_STORY_GROUP,
        "graphContainer.graphs.items.payload",
        "graphContainer.graphs.items",
    )
    if st_g in v.loaded and p in (sf := v.mapping.get_fields(st_g)):
        flat = hp.flatten_story_items(v.nested(st_g, it_p), sf[it_p])
        narr = [val for it in flat if hp.is_story_narrator_payload(val := it.get(sf[p]))]
        fg = v.cache.int_stems(
            sm.BINOUTPUT_TALK_GROUP, prefix="BinOutput/Talk/FreeGroup/", min_val=1000
        )
        if narr and fg:
            v.fk(st_g, f"{p}.narratorTalkId", fg, rows=narr, rate=0.50)
        v.prefix(st_g, f"{p}.narratorType", hp.STORY_NARRATOR_PREFIX, rows=narr)

    bq = sm.BINOUTPUT_QUEST_GROUP
    if (fs_k := v.mapping.get_fields(bq).get("freeStyleDic")) and not hp.freestyle_dic_ok(
        v.loaded[bq], fs_k, ids["npc"], v.cfg.min_fk_join_rate
    ):
        v.errors.append(f"{bq}.freeStyleDic -> {fs_k!r}: invalid NPC dict")


def validate_snapshot_schema(
    snapshot: Snapshot,
    mapping: sm.FieldMapping,
    *,
    config: sm.ResolverConfig | None = None,
    include_dialogue: bool | None = None,
    cache: hp.SnapshotDataCache | None = None,
    skip_core_validation: bool = False,
) -> sm.ValidationReport:
    cfg = config or sm.ResolverConfig()
    dc = cache if cache is not None else hp.SnapshotDataCache(snapshot)
    want_dlg = (
        include_dialogue
        if include_dialogue is not None
        else (
            any(s in mapping.sources for s in sm.DIALOGUE_SOURCES)
            or hp.snapshot_has_dialogue_sources(snapshot)
        )
    )
    tm_keys, tm_lens = dc.textmap_keys_and_lengths(include_lengths=want_dlg)
    v = _Validator(dc, mapping, tm_keys, cfg)
    if not tm_keys:
        v.errors.append(f"Snapshot {snapshot.version.label}: no numeric TextMap keys found")
    loc_t, doc_t = sm.LOCALIZATION_TABLE, sm.DOCUMENT_TABLE
    if skip_core_validation:
        if want_dlg:
            v.loaded[loc_t] = dc.excel_rows(loc_t)
    else:
        if cache is None:
            dc.preload_excel_tables(tuple(sm.CORE_TEXT_TABLES))
        v.load_batch(tuple(sm.CORE_TEXT_TABLES), v.errors)
        v.raise_if_errors(snapshot)
        v.apply_rules(_CORE_TM_RULES)
        loc_rows, loc_f = v.loaded[loc_t], mapping.get_fields(loc_t)
        sc_k, en_k = loc_f["scPath"], loc_f["enPath"]
        checks: tuple[tuple[str, str, Locale], ...] = (
            ("scPath", sc_k, "CHS"),
            ("enPath", en_k, "EN"),
        )
        for col, k, loc in checks:
            cnt = sum(
                isinstance(x, str) and hp.is_readable_path(x, loc) for x in col_vals(loc_rows, k)
            )
            if cnt < cfg.min_readable_rows:
                v.errors.append(f"{loc_t}.{col} -> {k!r}: only {cnt} {loc} Readable paths")
        lids = hp.readable_loc_ids(loc_rows, id_key=loc_f["id"], sc_key=sc_k, en_key=en_k)
        v.fk(doc_t, "contentLocalizedIds", lids, rate=0.50, n=cfg.min_readable_rows)
        doc_ids = v.ids(doc_t)
        for tbl, fk_f in hp.EQUIP_TITLE_TABLES:
            v.fk(tbl, fk_f, doc_ids, rate=cfg.min_doc_join_rate, n=cfg.min_doc_join_matches)
    if want_dlg:
        _validate_dialogue_sources(v, tm_lens)
    v.raise_if_errors(snapshot)
    return sm.ValidationReport(
        version=snapshot.version.label, ok=True, diagnostics=tuple(v.diagnostics)
    )
