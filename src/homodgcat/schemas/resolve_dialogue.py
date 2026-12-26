from __future__ import annotations

import operator
from collections import Counter
from collections.abc import Callable, Sequence
from typing import Literal, Unpack

from homodgcat.core.types import QUEST_FAMILIES, is_ascii_int
from homodgcat.schemas import helpers as hp
from homodgcat.schemas import models as sm
from homodgcat.schemas import solver as sv
from homodgcat.schemas.helpers import Doc, Rows, col_vals, ids_where, is_strict_int, str_vals
from homodgcat.schemas.solver import FkOpts, ResolverEnv, SourceScope, dominant_leader

_TALK_TYPES: frozenset[str] = frozenset(
    {"FREE", "NARRATOR", "COOP", "ACTIVITY", "GADGET", "BLOSSOM", "SCENERY", "QUEST", "FURNITURE"}
)
_ANECDOTE_COND, _CODEX_GENDER = "QUEST_COND_ANECDOTE_STATE_EQUALS", "SingleDialogGender"
_CODEX_SPK_TYPES: frozenset[str] = frozenset({"SpeakerPlayer", "SpeakerKnown"})
_VOICE_GENDERS: frozenset[int] = frozenset({0, 1, 2})
_IS_QD = operator.methodcaller("startswith", "QuestDialogue/")


def _is_usm(val: object) -> bool:
    return isinstance(val, str) and (val.endswith(".usm") or val.lower().endswith(".usm"))


def _is_wem(val: object) -> bool:
    return isinstance(val, str) and (val.endswith(".wem") or val[-4:].lower() == ".wem")


def _has_nested_usm(d: Doc) -> bool:
    return any(
        isinstance(nv, dict)
        and any(
            isinstance(vv, dict) and any(_is_usm(fv) for fv in vv.values()) for vv in nv.values()
        )
        for nv in d.values()
    )


def _begin_cond(s: SourceScope, pfx: str = "", *, highest: bool = False, opt: bool = False) -> None:
    s.resolve_cond(
        f"{pfx}beginCond",
        "QUEST_COND_",
        "str_list",
        comb=f"{pfx}beginCondComb",
        highest=highest,
        opt=opt,
    )


def _rank_pos_fk(
    s: SourceScope,
    targets: set[int],
    *,
    filt: Callable[[str], bool] | None = None,
    min_val: int = 0,
) -> list[str]:
    c = [k for k in s.pos_ints(0.80) if filt is None or filt(k)]
    if len(c) > 1 and targets:
        c = s.fk_cands(targets, rate=0.0, rank="hits", filt=set(c).__contains__) or c
    if len(c) > 1 and min_val:
        c = [k for k in c if any(type(v) is int and v >= min_val for v in col_vals(s.rows, k))] or c
    return s.rank_unique(c)


def _resolve_dialog_list_fields(
    s: SourceScope, *, title_mode: Literal["required", "optional", "skip"], opt_icon: bool
) -> set[int]:
    rs = s.enter("dialogList.talkRole", *s.find_nested_by_prefix("dict", "TALK_ROLE_"))
    rt = rs.pfx("dialogList.talkRole.type", "TALK_ROLE_")
    rids = [k for k in rs.keys("str") if k != rt]
    if len(rids) > 1:
        rids = [
            k for k in rids if any(is_ascii_int(v.strip()) for v in str_vals(rs.rows, k))
        ] or rids
    rs.resolve("dialogList.talkRole.id", rids)
    s.pfx("dialogList.talkShowType", "TALK_SHOW_")
    if (oc := s.pfx_cands("UI_Icon_")) or not opt_icon:
        s.resolve("dialogList.optionIcon", oc)
    tm_s = [(k, h) for k, h, _ in s.tm_stats()]
    dids_c = s.pos_ints(0.90, ex={k for k, _ in tm_s})
    if len(dids_c) > 1:
        dids_c = [
            k for k in dids_c if s.fk_cands(s.ids(k, pos=True), lst=True, rate=0.50)
        ] or dids_c
    dids = s.ids(s.resolve("dialogList.id", dids_c), pos=True)
    s.fk("dialogList.nextDialogs", dids, lst=True, rate=0.50)
    rcnt = s.resolve("dialogList.talkContentTextMapHash", dominant_leader(tm_s, 2))
    rem = [(k, h) for k, h in tm_s if k != rcnt]
    min_th = s.cfg.min_talk_title_hits if len(s.rows) >= 500 else 1
    rn_c = dominant_leader([x for x in rem if x[1] >= min_th] or rem, 2)
    rrn = s.resolve("dialogList.talkRoleNameTextMapHash", rn_c)
    if title_mode != "skip":
        tc = dominant_leader([x for x in rem if x[0] != rrn and x[1] >= min_th], 5)
        if tc or title_mode == "required":
            s.resolve("dialogList.talkTitleTextMapHash", tc)
    return dids


def _classify_quest(
    qs: SourceScope, quest_ids: set[int]
) -> tuple[list[str], list[str], list[str], dict[str, list[Doc]]]:
    subs, talks, dlgs, bk = list[str](), list[str](), list[str](), dict[str, list[Doc]]()
    for k in qs.keys("dict_list"):
        if not (it := qs.env.cache.nested_rows(qs.rows, k)):
            continue
        bk[k], sub = it, qs.with_rows(it)
        if sub.fk_cands(quest_ids, div=100):
            subs.append(k)
        if sub.find_nested_by_prefix("dict_list", "QUEST_COND_")[0]:
            talks.append(k)
        if sub.find_nested_by_prefix("dict", "TALK_ROLE_")[0]:
            dlgs.append(k)
    return subs, talks, dlgs, bk


def _select_quest_cluster(
    env: ResolverEnv, quest_ids: set[int]
) -> tuple[SourceScope, str, list[str], list[str], list[str], dict[str, list[Doc]]]:
    grp = sm.BINOUTPUT_QUEST_GROUP
    raw_docs = env.cache.binoutput_group_values(grp)
    docs, dom_k = hp.select_dominant_binoutput_docs(raw_docs)
    qs = env.scope(grp, docs)
    subs, talks, dlgs, bk = _classify_quest(qs, quest_ids)
    if not subs:
        cands = [
            (not s.find_nested_by_prefix("dict_list", "QUEST_COND_")[0], len(cd), k, cd)
            for k, cd in hp.group_dict_list_docs(raw_docs).items()
            if (it := hp.extract_nested_rows(cd, k, kind_mask=32))
            and (s := qs.with_rows(it)).fk_cands(quest_ids, div=100)
        ]
        if cands:
            _, _, dom_k, docs = min(cands, key=lambda x: (not x[0], -x[1], x[2]))
            qs = env.scope(grp, docs)
            subs, talks, dlgs, bk = _classify_quest(qs, quest_ids)
    if req := hp.detect_required_element_keys(docs, dom_k):
        flt = [d for d in docs if hp.doc_matches_required_element_keys(d, dom_k, req)]
        shrank = len(flt) < len(docs)
        qs = env.scope(grp, flt if shrank else docs, req_keys=req)
        if shrank:
            subs, talks, dlgs, bk = _classify_quest(qs, quest_ids)
    return qs, dom_k, subs, talks, dlgs, bk


def _find_ia_pair(doc: Doc, hint: tuple[str, str] | None) -> tuple[str, str] | None:
    is_dll = hp.is_strict_dict_list_list
    if (
        hint
        and (hv := doc.get(hint[0]))
        and is_dll(hv)
        and any(a.get(hint[1]) == "DIALOG" for g in hv for a in g)
    ):
        return hint
    for k, v in doc.items():
        if v and is_dll(v):
            for g in v:
                for a in g:
                    if "DIALOG" in a.values():
                        return k, next(ak for ak, av in a.items() if av == "DIALOG")
    return None


def _resolve_interaction_schema(
    env: ResolverEnv, *, dialog_ids: set[int], talk_ids: set[int], cs_stems: set[int]
) -> None:
    grp = sm.BINOUTPUT_INTERACTION_GROUP
    clusters, hint = dict[tuple[str, str], list[Doc]](), None
    for doc in env.cache.binoutput_group_values(grp, max_files=env.cfg.talk_sample_size):
        if (pair := _find_ia_pair(doc, hint)) is not None:
            hint = pair
            clusters.setdefault(pair, []).append(doc)
    if not clusters:
        return
    dom = min(clusters, key=lambda p: (-len(clusters[p]), p))
    ia = env.scope(grp, clusters[dom])
    raw_grp = ia.resolve("group", [dom[0]])
    grp_ids, gid_sc = set[int](), list[tuple[str, float, list[str], list[Doc]]]()
    for k in ia.keys("dict_list"):
        if not (pd := [v for d in ia.rows if isinstance(v := d.get(k), list) and v]):
            continue
        flat = [r for lst in pd for r in lst]
        if len(iks := env.cache.source_profile(flat).keys_of_kind("int")) < 2:
            continue
        fkt: list[str] = []
        for k1 in iks:
            pos_r = sum(type(v) is int and v > 0 for v in col_vals(flat, k1)) / len(flat)
            if pos_r < 0.98 or not (v1 := hp.collect_int_ids(flat, k1, positive_only=True)):
                continue
            uniq_r = sum(
                len({v for r in lst if type(v := r.get(k1)) is int}) == len(lst) for lst in pd
            ) / len(pd)
            if uniq_r >= 0.98 and any(
                k2 != k1
                and (st := hp.int_hit_stats(flat, k2, v1, strict_int=True))[1] > 0
                and st[2] >= 0.80
                for k2 in iks
            ):
                fkt.append(k1)
        if fkt:
            gid_sc.append((k, float(len(pd)), fkt, flat))
    if gid_sc:
        rgc = ia.resolve("groupId", dominant_leader(((k, c) for k, c, _, _ in gid_sc), strict=True))
        mg = next(x for x in gid_sc if x[0] == rgc)
        gs = ia.nested(rgc, {rgc: mg[3]})
        grp_ids = gs.ids(gs.resolve("groupId.grpId", mg[2]), pos=True)

    acts, kc = env.cache.nested_rows(ia.rows, raw_grp), dict[tuple[str, sm.FieldKind], bool]()

    def _ok(k: str, kind: sm.FieldKind) -> bool:
        if (ok := kc.get((k, kind))) is None:
            ok = kc[(k, kind)] = hp.field_matches_kind(acts, k, kind)
            env.cache.record_field_kind(acts, k, kind, ok)
        return ok

    def _ia_fk(rows: Rows, tgts: set[int], **kw: Unpack[FkOpts]) -> list[str]:
        kind: sm.FieldKind = "int_list" if kw.get("lst") else "int"
        kw["rank"], kw["filt"] = "hits", lambda k: _ok(k, kind)
        return ia.with_rows(rows).fk_cands(tgts, **kw)

    found_tks = list(
        dict.fromkeys(
            ak
            for r in acts
            if r.get(dom[1]) == "DIALOG" or "DIALOG" in r.values()
            for ak, av in r.items()
            if av == "DIALOG"
        )
    )
    raw_type = ia.resolve("group.type", [k for k in found_tks if _ok(k, "str")])
    dlg_r, oth_r, bs_r, sel_r, cs_r = hp.partition_interaction_actions(acts, raw_type)
    dlg_s = ia.with_rows(dlg_r)
    did_c = _rank_pos_fk(dlg_s, dialog_ids, filt=lambda k: _ok(k, "int"))
    raw_did, raw_oth = ia.resolve("group.dialogID", did_c), None
    if dialog_ids:
        if oth_r and (oth := _ia_fk(oth_r, dialog_ids, rate=0.0)) and oth != [raw_did]:
            raw_oth = ia.resolve("group.dialogIDOther", [k for k in oth if k != raw_did])
        if bs_r:
            bs_ex = {raw_did, *dlg_s.profile.keys, *([raw_oth] if raw_oth else ())}
            aud = _ia_fk(bs_r, dialog_ids, rate=0.02, ex=bs_ex)
            if not aud and (t100 := {t for t in talk_ids if t >= 100}):
                aud = _ia_fk(bs_r, t100, rate=0.50, div=100, ex=bs_ex)
            ia.opt("group.audioDialogID", aud)
        if sel_r:
            raw_dl = ia.opt("group.dialogIDList", _ia_fk(sel_r, dialog_ids, lst=True, rate=0.0))
            if grp_ids:
                dl_ex = {raw_dl} if raw_dl else None
                ia.opt("group.grpIDList", _ia_fk(sel_r, grp_ids, lst=True, rate=0.80, ex=dl_ex))
    if cs_stems and cs_r:
        ia.opt("group.cutsceneIndex", _ia_fk(cs_r, cs_stems, rate=0.50))
    env.finish(ia)


def _resolve_story_schema(env: ResolverEnv, *, quest_ids: set[int], free_ids: set[int]) -> None:
    grp, is_dl = sm.BINOUTPUT_STORY_GROUP, hp.is_strict_dict_list
    try:
        raw_docs = env.cache.binoutput_group_values(grp)
    except sm.SchemaError:
        return
    if not raw_docs or not quest_ids:
        return
    mq_tot, mq_hit = Counter[tuple[str, str]](), Counter[tuple[str, str]]()
    for d in raw_docs:
        for k, v in d.items():
            if isinstance(v, dict):
                for sk, val in v.items():
                    if is_strict_int(val) and val > 0:
                        mq_tot[(k, sk)] += 1
                        mq_hit[(k, sk)] += val in quest_ids
    if not (mq_c := [p for p, h in mq_hit.items() if h > 0 and h / mq_tot[p] >= 0.90]):
        return
    mq_k, mq_id_k = min(mq_c, key=lambda p: (-mq_hit[p], p))
    mq_docs = [
        d
        for d in raw_docs
        if isinstance(c := d.get(mq_k), dict) and is_strict_int(q := c.get(mq_id_k)) and q > 0
    ]
    gc_hits = Counter(
        (gk, grk, ik)
        for d in mq_docs
        for gk, gv in d.items()
        if isinstance(gv, dict)
        for grk, grv in gv.items()
        if is_dl(grv) and grv
        for g in grv
        for ik, iv in g.items()
        if is_dl(iv) and iv and any(is_strict_int(it.get("id")) for it in iv)
    )
    if not gc_hits:
        return
    gc_k, gr_k, it_k = min(gc_hits, key=lambda t: (-gc_hits[t], t))
    active = [
        d
        for d in mq_docs
        if isinstance(gv := d.get(gc_k), dict)
        and is_dl(grv := gv.get(gr_k))
        and any(is_dl(it := g.get(it_k)) and bool(it) for g in grv)
    ]
    if not active:
        return
    st = env.scope(grp, active)
    st.enter("mainQuestContainer", [mq_k]).fk(
        "mainQuestContainer.mainQuestId", quest_ids, rate=0.90
    )
    gr_s = st.enter("graphContainer", [gc_k]).enter("graphContainer.graphs", [gr_k])
    raw_it = gr_s.resolve("graphContainer.graphs.items", [it_k])
    it_s = gr_s.nested(raw_it)
    all_items = hp.flatten_story_items(it_s.rows, raw_it)
    if p_cnt := Counter(
        k for it in all_items for k, v in it.items() if hp.is_story_narrator_payload(v)
    ):
        p = "graphContainer.graphs.items.payload"
        p_top = dominant_leader(((k, float(c)) for k, c in p_cnt.items()), strict=True)
        p_cands = [k for k in p_top if it_s.profile.matches_kind(k, "dict")]
        if (raw_p := it_s.opt(p, p_cands)) and (
            narr := [v for it in all_items if hp.is_story_narrator_payload(v := it.get(raw_p))]
        ):
            ps = it_s.nested(raw_p)
            ns = ps.with_rows(narr)
            ns.fk_opt(
                f"{p}.narratorTalkId",
                free_ids,
                ex={"priority"},
                rate=0.50,
                rank="hits",
                filt=lambda k: ps.profile.matches_kind(k, "int"),
            )
            nt_c = [
                k
                for k in ns.pfx_cands(hp.STORY_NARRATOR_PREFIX)
                if ps.profile.matches_kind(k, "str")
            ]
            ps.opt(f"{p}.narratorType", nt_c)
    env.finish(st)


def _resolve_voice_items_schema(env: ResolverEnv, *, target_ids: set[int]) -> None:
    grp, triggers = sm.BINOUTPUT_VOICE_ITEMS_GROUP, hp.VOICE_TRIGGERS
    clusters: dict[tuple[str, str], list[Doc]] = {}
    hint_t = hint_s = hint_w = None

    def _has_wem(val: object) -> bool:
        nonlocal hint_w
        if not val or not hp.is_strict_dict_list(val):
            return False
        for it in val:
            if hint_w and _is_wem(it.get(hint_w)):
                return True
            for fk, fv in it.items():
                if _is_wem(fv):
                    hint_w = fk
                    return True
        return False

    for entry in env.cache.binoutput_group_values(grp):
        if (
            hint_t
            and hint_s
            and isinstance(tv := entry.get(hint_t), str)
            and tv in triggers
            and _has_wem(entry.get(hint_s))
        ):
            clusters[(hint_t, hint_s)].append(entry)
            continue
        tk = next((k for k, v in entry.items() if isinstance(v, str) and v in triggers), None)
        if tk is not None and (sk := next((k for k, v in entry.items() if _has_wem(v)), None)):
            hint_t, hint_s = tk, sk
            clusters.setdefault((tk, sk), []).append(entry)
    if not clusters:
        return
    dom = min(clusters, key=lambda p: (-len(clusters[p]), p))
    vs = env.scope(grp, clusters[dom])
    vs.resolve("gameTrigger", vs.str_match(triggers.__contains__))
    src_c, src_bk = vs.nested_matching(
        "dict_list", lambda nr: float(any(_is_wem(fv) for it in nr for fv in it.values()))
    )
    ss = vs.enter("sourceNames", src_c, src_bk)
    vs.resolve("gameTriggerArgs", _rank_pos_fk(vs, target_ids, min_val=100))
    ss.resolve("sourceNames.sourceFileName", ss.str_match(_is_wem))
    raw_av = ss.opt("sourceNames.avatarName", ss.pfx_cands("Switch_"))
    g_pool = [
        (k, vs_)
        for k in ss.keys("int")
        if (vs_ := set(col_vals(ss.rows, k)) - {None}) and vs_ <= _VOICE_GENDERS and (vs_ & {1, 2})
    ]
    g_cands = [k for k, vs_ in g_pool if 2 in vs_ or 0 in vs_]
    if not g_cands and raw_av is not None:
        g_cands = [
            k
            for k, _ in g_pool
            if any(r.get(raw_av) == "Switch_heroine" and r.get(k) == 1 for r in ss.rows)
            and any(r.get(k) is None for r in ss.rows)
        ]
    ss.opt("sourceNames.gender", g_cands)
    env.finish(vs)


def _resolve_gadget_top(s: SourceScope) -> None:
    if not (tot := len(s.rows)):
        return

    def _by_range(ks: Sequence[str], lo: int, hi: int | None) -> list[str]:
        return [
            k
            for k in ks
            if sum(
                type(v) is int and v >= lo and (hi is None or v < hi) for v in col_vals(s.rows, k)
            )
            / tot
            >= 0.80
        ]

    rg = s.opt("groupId", _by_range(s.keys("int"), 10_000_000, None))
    s.opt("configId", _by_range(s.pos_ints(ex={rg} if rg else None), 1, 10_000_000))


def _resolve_id_and_name(
    env: ResolverEnv, tbl: str, id_f: str, *, min_tm: float | None = None
) -> set[int]:
    if not env.cache.has_excel_table(tbl):
        return set()
    s = env.excel(tbl)
    tm = s.tm_cands(min_tm)
    raw_id = s.unique_id(id_f, ex=set(tm))
    s.resolve("nameTextMapHash", tm)
    env.finish(s, ordered=True)
    return s.ids(raw_id)


def _resolve_name_and_opt_desc(
    env: ResolverEnv, tbl: str, id_f: str, name_f: str, desc_f: str
) -> set[int]:
    if not env.cache.has_excel_table(tbl):
        return set()
    s = env.excel(tbl)
    ranked = s.tm_stats()
    raw_id = s.unique_id(id_f, ex={k for k, _, _ in ranked})
    desc = s.tm_len_desc(s.tm_high(ranked))
    if len(desc) == 2:
        dc, nc = sv.split_pair_by_ratio(desc, 2.0)
    elif len(desc) > 2:
        asc = sorted(desc, key=lambda x: (x[1] if x[1] > 0 else float("inf"), x[0]))
        nc, dc = sv.shortest_leader(asc, 2.0), dominant_leader(desc, 2.0, pos2=True)
    else:
        nc, dc = [k for k, _ in desc], []
    rn = s.resolve(name_f, nc)
    s.opt(desc_f, [k for k in dc if k != rn])
    env.finish(s)
    return s.ids(raw_id)


def _scenery_id_cands(qps: SourceScope, exclude: str) -> list[str]:
    ri, n, out = [k for k in qps.keys("int") if k != exclude], len(qps.rows), list[str]()
    for k1 in ri:
        for k2 in ri:
            if k2 == k1:
                continue
            ps = [
                (v1, v2)
                for r in qps.rows
                if type(v1 := r.get(k1)) is int and type(v2 := r.get(k2)) is int
            ]
            if (
                len(ps) == n
                and ps
                and any(v1 > 0 for v1, _ in ps)
                and all(v2 // 100 == v1 for v1, v2 in ps)
            ):
                out.append(k1)
                break
    return out


def resolve_dialogue_schemas(env: ResolverEnv) -> None:
    cache = env.cache
    has_xl, has_bo = cache.has_excel_table, cache.has_binoutput_group
    cache.preload_excel_tables(sm.DIALOGUE_EXCEL_TABLES)

    npc_s = env.excel(sm.NPC_TABLE)
    npc_tm = npc_s.tm_cands()
    raw_npc_id = npc_s.unique_id("id", ex=set(npc_tm))
    npc_s.resolve("nameTextMapHash", npc_tm)
    npc_ids = npc_s.ids(raw_npc_id)

    avatar_ids: set[int] = set()
    if has_xl(sm.AVATAR_TABLE):
        av = env.excel(sm.AVATAR_TABLE)
        raw_av = av.unique_id("id", ex=set(av.tm_cands(0.50)))
        av.resolve("nameTextMapHash", sv.shortest_leader(av.tm_top_by_rate(0.50), 1.5))
        env.finish(av, ordered=True)
        avatar_ids = av.ids(raw_av)

    furniture_ids = _resolve_name_and_opt_desc(
        env, sm.HOMEWORLD_FURNITURE_TABLE, "id", "nameTextMapHash", "descTextMapHash"
    )
    suite_ids = _resolve_name_and_opt_desc(
        env, sm.FURNITURE_SUITE_TABLE, "suiteID", "suiteNameTextMapHash", "suiteDescTextMapHash"
    )

    hw_npc_s, hw_npc_ids = None, set[int]()
    if has_xl(sm.HOMEWORLD_NPC_TABLE):
        hw_npc_s = env.excel(sm.HOMEWORLD_NPC_TABLE)
        raw_hw = hw_npc_s.fk("npcID", npc_ids)
        hw_npc_ids, hw_u = hw_npc_s.ids(raw_hw), {raw_hw}
        for f, tids in (("avatarID", avatar_ids), ("furnitureID", furniture_ids)):
            if rk := hw_npc_s.fk_opt(f, tids, ex=hw_u):
                hw_u.add(rk)

    _resolve_id_and_name(env, sm.GADGET_TABLE, "id", min_tm=0.01)
    activity_ids = _resolve_id_and_name(env, sm.NEW_ACTIVITY_TABLE, "activityId")

    ch_state: tuple[SourceScope, list[tuple[str, float, float]], str] | None = None
    ch_ids: set[int] = set()
    if has_xl(sm.CHAPTER_TABLE):
        ch_s = env.excel(sm.CHAPTER_TABLE)
        ch_ranked = ch_s.tm_stats()
        raw_ch = ch_s.unique_id(ex={k for k, _, _ in ch_ranked})
        ch_ids, ch_state = ch_s.ids(raw_ch), (ch_s, ch_ranked, raw_ch)

    mq = env.excel(sm.MAIN_QUEST_TABLE)
    mq_r = mq.tm_stats()
    mq_tm = [k for k, _, _ in mq_r]
    raw_mq = mq.unique_id(ex=set(mq_tm))
    quest_ids, mq_u = mq.ids(raw_mq), {raw_mq, *mq_tm}
    for f, tids in (("chapterId", ch_ids), ("activityId", activity_ids)):
        mq_u.add(mq.fk(f, tids, ex=mq_u) if tids else mq.resolve(f, mq.pos_ints(ex=mq_u)))
    mq_type_c = [
        k
        for k in mq.keys("str")
        if (vs := set(str_vals(mq.rows, k))) and vs.issubset(QUEST_FAMILIES)
    ]
    mq.resolve("type", mq_type_c)
    mq.pfx("mainQuestTag", "MAINQUEST_TAG_")
    mq.resolve("series", mq.pos_ints(ex=mq_u))
    mq.fk("suggestTrackMainQuestList", quest_ids, lst=True)
    mq_hi = mq.tm_high(mq_r)
    mq_dc, mq_tc = (
        sv.split_pair_by_ratio(mq.tm_len_desc(mq_hi), 1.5) if len(mq_hi) == 2 else (mq_hi, mq_hi)
    )
    mq.resolve("titleTextMapHash", mq_tc)
    mq.resolve("descTextMapHash", mq_dc)
    mq.str_opt("showType", "QUEST_HIDDEN".__eq__, rank="dominant")
    env.finish(mq)

    if ch_state is not None:
        ch_s, ch_ranked, raw_ch = ch_state
        ch_ex = {raw_ch, *(k for k, _, _ in ch_ranked)}
        ch_sub = ch_s.fk_cands(quest_ids, div=100, ex=ch_ex)
        for f in ("beginQuestId", "endQuestId"):
            ch_s.resolve(f, ch_sub)
        ch_s.pfx("style", "CHAPTER_STYLE_TYPE_")
        ch_hi = ch_s.tm_high(ch_ranked)
        ch_s.resolve("chapterTitleTextMapHash", ch_hi)
        ch_s.resolve("chapterNumTextMapHash", ch_hi)
        ch_s.fk_opt("groupId", ch_ids, ex=ch_ex, rank="hits")
        img_c = [k for k in ch_s.tm_cands(0.05) if k not in ch_s.resolved.values()]
        ch_s.opt("chapterImageTitleTextMapHash", img_c)
        env.finish(ch_s)

    if has_xl(sm.QUEST_CODEX_TABLE) and ch_ids:
        qc = env.excel(sm.QUEST_CODEX_TABLE)
        qc_ids, rc = qc.unique_id_cands(), qc.fk("chapterId", ch_ids)
        rp = qc.fk("parentQuestId", quest_ids, ex={rc})
        qc.resolve("sortOrder", qc.pos_ints(ex={rc, rp, *(qc_ids if len(qc_ids) == 1 else ())}))
        qc.opt("isDisuse", qc.keys("bool"))
        env.finish(qc)

    if has_xl(sm.MAIN_QUEST_FMT_RELATE_TABLE) and quest_ids:
        fmt = env.excel(sm.MAIN_QUEST_FMT_RELATE_TABLE)
        ffk = fmt.fk_cands(quest_ids, rate=0.90)
        fmt.resolve("mainQuestID", [k for k in fmt.unique_id_cands() if k in set(ffk)] or ffk)
        fmt.fk("preMainQuestIds", quest_ids, lst=True, rank="hits")
        env.finish(fmt, ordered=True)

    if has_xl(sm.NEW_ACTIVITY_MAIN_QUEST_TABLE) and activity_ids:
        aq = env.excel(sm.NEW_ACTIVITY_MAIN_QUEST_TABLE)
        aq.fk("activityType", activity_ids)
        aq.fk("questIdList", quest_ids, lst=True)
        env.finish(aq, ordered=True)

    te = env.excel(sm.TALK_EXCEL_TABLE)
    te_tm = set(te.tm_cands())
    raw_te_lt, raw_te_id = te.pfx("loadType", "TALK_"), te.unique_id(ex=te_tm)
    te_pos = te.pos_ints(ex=te_tm | {raw_te_id})
    raw_te_qid, raw_te_init = te.resolve("questId", te_pos), te.resolve("initDialog", te_pos)
    talk_ids, talk_inits = te.ids(raw_te_id, pos=True), te.ids(raw_te_init, pos=True)
    raw_te_npc = te.fk_opt("npcId", npc_ids, lst=True, rank="hits")
    te_ex = {raw_te_npc} if raw_te_npc else None
    te.fk_opt("nextTalks", talk_ids, lst=True, ex=te_ex, rate=0.50, rank="hits")
    te.str_opt("performCfg", lambda v: "Dialogue/" in v, rank="dominant")
    bc_c, bc_bk = te.nested_matching(
        "dict_list",
        lambda nr: float(
            any(_ANECDOTE_COND in r.values() for r in nr)
            and bool(te.with_rows(nr).str_match(_ANECDOTE_COND.__eq__))
        ),
    )
    if bc_c:
        bcs = te.enter("beginCond", bc_c, bc_bk)
        bcs.resolve("beginCond.type", bcs.str_match(_ANECDOTE_COND.__eq__))
        bcs.opt("beginCond.param", bcs.keys("str_list"))
    env.finish(te)

    talk_sb_qids = ids_where(te.rows, raw_te_qid, raw_te_lt, "TALK_STORYBOARD", pos=True)

    def _talks_block(
        ts: SourceScope,
        *,
        min_cov: float = 0.80,
        fb_qids: set[int] | None = None,
        nested_fk: tuple[str, set[int]] | None = None,
        meta: Literal["none", "perf", "no_npc", "full", "quest"] = "none",
    ) -> None:
        if nested_fk is not None:
            ts.fk(*nested_fk)
        pos = ts.pos_ints(min_cov)
        ps = set(pos)
        idc = [k for k in ts.fk_cands(talk_ids, rate=0.50) if k in ps]
        if not idc and fb_qids:
            idc = [k for k in ts.fk_cands(fb_qids, div=100, rate=0.50) if k in ps]
        tid = ts.resolve("talks.id", idc or pos)
        init_c = [k for k in ts.fk_cands(talk_inits, ex={tid}, rate=0.50) if k in ps]
        ts.resolve("talks.initDialog", init_c or pos)
        if meta in ("no_npc", "full", "quest"):
            t_ids = ts.ids(tid, pos=True)
            rn = (
                ts.fk("talks.nextTalks", t_ids, lst=True, rate=0.50, rank="non_empty")
                if meta == "quest"
                else ts.fk_opt(
                    "talks.nextTalks", t_ids | talk_ids, lst=True, rate=0.50, rank="non_empty"
                )
            )
            if meta in ("full", "quest"):
                ts.fk_opt("talks.npcId", npc_ids, lst=True, ex={rn} if rn else None, rank="hits")
            _begin_cond(ts, "talks.", highest=meta != "quest", opt=meta != "quest")
        if meta != "none":
            ts.str_opt("talks.performCfg", _IS_QD, rank="dominant")

    def _talk_group(
        grp: str,
        *,
        top_fk: tuple[str, set[int]] | None = None,
        nested_fk: tuple[str, set[int]] | None = None,
        min_cov: float = 0.80,
        allow_empty: bool = False,
        filter_npc: bool = False,
        extra_top: Callable[[SourceScope], None] | None = None,
        meta: Literal["none", "perf", "no_npc", "full"] = "none",
    ) -> None:
        if not has_bo(grp):
            return
        try:
            s, tk = env.binoutput(grp)
        except sm.SchemaError:
            if allow_empty:
                return
            raise
        if filter_npc:
            docs = [d for d in s.rows if any(is_strict_int(v) and v in npc_ids for v in d.values())]
            if not docs:
                return
            s = env.scope(grp, docs, req_keys=s.required_element_keys)
        ts = s.enter("talks", [tk])
        if top_fk is not None:
            s.fk(*top_fk)
        if extra_top is not None:
            extra_top(s)
        _talks_block(ts, min_cov=min_cov, nested_fk=nested_fk, meta=meta)
        env.finish(s)

    sb_g = sm.BINOUTPUT_STORYBOARD_GROUP
    sb_stems = cache.int_stems(sb_g) if has_bo(sb_g) else set()
    _talk_group(sb_g, nested_fk=("talks.questId", sb_stems | quest_ids), min_cov=0.90, meta="perf")

    if has_xl(sm.ANECDOTE_TABLE):
        an = env.excel(sm.ANECDOTE_TABLE)
        if sb_tgt := sb_stems or talk_sb_qids:
            an.fk("storyboardIds", sb_tgt, lst=True)
        else:
            ex = set(an.fk_cands(npc_ids, lst=True)) | set(an.fk_cands(env.textmap_keys, lst=True))
            ils = list(an.keys("int_list"))
            an.resolve("storyboardIds", [k for k in ils if k not in ex] or ils)
        an_tm, an_top = an.tm_cands(), an.tm_top_by_rate()
        rt = an.resolve("titleTextMapHash", sv.shortest_leader(an_top, 1.5))
        an.resolve(
            "descTextMapHash",
            dominant_leader(((k, ln) for k, ln in an_top if k != rt), 1.5, pos2=True),
        )
        an.unique_id(ex=set(an_tm))
        env.finish(an, ordered=True)

    reminder_ids: set[int] = set()
    if has_xl(sm.REMINDER_TABLE):
        rem = env.excel(sm.REMINDER_TABLE)
        rem_tm = rem.tm_cands()
        raw_rem = rem.unique_id(ex=set(rem_tm))
        reminder_ids = rem.ids(raw_rem)
        rem.fk(
            "nextReminderId",
            reminder_ids,
            ex={raw_rem, *rem_tm},
            rank="hits",
            factor=5.0,
            pos2=True,
        )
        rc, rs = sv.split_pair_by_ratio(rem.tm_len_desc(rem_tm), 2)
        rem.resolve("contentTextMapHash", rc)
        rem.resolve("speakerTextMapHash", rs)
        env.finish(rem, ordered=True)

    dialog_ids, raw_tg_tid = set[int](), "talkId"
    talk_specs: tuple[
        tuple[str, int | None, Literal["required", "optional", "skip"], bool, bool], ...
    ] = (
        (sm.BINOUTPUT_TALK_GROUP, env.cfg.talk_sample_size, "required", False, True),
        (sm.BINOUTPUT_TALK_COOP_GROUP, None, "skip", True, False),
    )
    for tg, mf, tm_mode, opt_ic, req_g in talk_specs:
        if not req_g and not has_bo(tg):
            continue
        ts, dl_k = env.binoutput(tg, max_files=mf)
        dl_s, rtid = ts.enter("dialogList", [dl_k]), ts.resolve("talkId", ts.pos_ints(0.90))
        if tg == sm.BINOUTPUT_TALK_GROUP:
            raw_tg_tid = rtid
            ts.resolve("type", ts.str_match(_TALK_TYPES.__contains__))
        dialog_ids.update(_resolve_dialog_list_fields(dl_s, title_mode=tm_mode, opt_icon=opt_ic))
        env.finish(ts)

    if hw_npc_s is not None:
        hw_npc_s.fk_opt("talkIDs", talk_ids, lst=True, rate=0.50)
        env.finish(hw_npc_s)

    readable_npc_ids = (
        ids_where(npc_s.rows, raw_npc_id, rjn, "ReadableNPC")
        if (rjn := npc_s.str_opt("jsonName", "ReadableNPC".__eq__))
        else set()
    )
    npc_other_ids = cache.npc_other_talk_ids(raw_tg_tid)
    if bks := npc_s.keys("bool"):
        bt = {k: ids_where(npc_s.rows, raw_npc_id, k, True) for k in bks}

        def _bc(tgt: set[int], thr: float, forbid: set[int]) -> list[str]:
            return [
                k
                for k, ids in bt.items()
                if not (ids & forbid) and len(ids & tgt) / len(tgt) >= thr
            ]

        if readable_npc_ids:
            npc_s.opt("invisiable", _bc(readable_npc_ids, 0.70, hw_npc_ids | npc_other_ids))
        if npc_other_ids:
            npc_s.opt("isDaily", _bc(npc_other_ids, 0.50, hw_npc_ids))
        ad_c = [
            k
            for k, ids in bt.items()
            if ids and not (ids & hw_npc_ids) and k not in npc_s.resolved.values()
        ]
        if sv.tier3_disambiguate(
            canonical_field="isActivityDailyNpc", candidates=ad_c, channel=env.channel
        )[0]:
            npc_s.resolve("isActivityDailyNpc", ad_c)
    env.finish(npc_s)

    if has_xl(sm.HOMEWORLD_EVENT_TABLE) and avatar_ids and suite_ids:
        he = env.excel(sm.HOMEWORLD_EVENT_TABLE)
        he.pfx("eventType", "HOME_AVATAR_")
        ra = he.fk("avatarID", avatar_ids)
        rsu = he.fk("furnitureSuitID", suite_ids, ex={ra})
        eu = {ra, rsu}
        if rt := he.fk_opt("talkID", talk_ids, ex=eu, rate=0.50):
            eu.add(rt)
        he.unique_id("eventID", ex=eu)
        env.finish(he)

    scenery_ids: set[int] = set()
    if has_xl(sm.QUEST_PRIMARY_SCENERY_TABLE) and activity_ids and quest_ids:
        qps = env.excel(sm.QUEST_PRIMARY_SCENERY_TABLE)
        ra = qps.fk("activityCondId", activity_ids, div=1000)
        qps.fk("questIdList", quest_ids, lst=True)
        scenery_ids = qps.ids(qps.resolve("sceneryId", _scenery_id_cands(qps, ra)), pos=True)
        env.finish(qps, ordered=True)

    qb, dom_sq, sub_c, talk_c, dlg_c, nbk = _select_quest_cluster(env, quest_ids)
    qb.fk("id", quest_ids)
    sq_c = [k for k in sub_c if k not in set(talk_c)] or sub_c or ([dom_sq] if dom_sq else [])
    sub_s = qb.enter("subQuests", sq_c, nbk)
    sub_r = [(k, h) for k, h, _ in sub_s.tm_stats()]
    sub_tm = {k for k, _ in sub_r}
    r_sid = sub_s.fk("subQuests.subId", quest_ids, div=100, ex=sub_tm)
    ord_c = sub_s.pos_ints(ex=sub_tm | {r_sid})
    if len(ord_c) > 1 and sub_s.rows:
        ord_c = [
            k
            for k in ord_c
            if (pv := [v for v in col_vals(sub_s.rows, k) if type(v) is int and v > 0])
            and len(pv) / len(sub_s.rows) > 0.7
            and max(pv) < 500
        ] or ord_c
    sub_s.resolve("subQuests.order", ord_c)
    r_sd = sub_s.resolve("subQuests.descTextMapHash", dominant_leader(sub_r, 2))
    sub_s.resolve(
        "subQuests.stepDescTextMapHash", dominant_leader([x for x in sub_r if x[0] != r_sd], 2)
    )
    sub_s.str_opt("subQuests.showType", "QUEST_HIDDEN".__eq__, rank="dominant")
    sub_s.fk_opt("subQuests.exclusiveNpcList", npc_ids, lst=True, rank="hits")
    sub_s.resolve_cond("subQuests.finishCond", "QUEST_CONTENT_", "int_list", highest=True)
    _talks_block(qb.enter("talks", talk_c, nbk), fb_qids=quest_ids, meta="quest")
    if npc_ids:
        fs_c = [
            k
            for k in qb.keys("dict")
            if hp.freestyle_dic_ok(qb.rows, k, npc_ids, env.cfg.min_fk_join_rate)
        ]
        qb.opt("freeStyleDic", fs_c)
    qd_s = qb.enter("dialogList", dlg_c, nbk)
    dialog_ids.update(_resolve_dialog_list_fields(qd_s, title_mode="optional", opt_icon=True))
    env.finish(qb)

    if activity_ids:
        _talk_group(sm.BINOUTPUT_ACTIVITY_GROUP, top_fk=("activityId", activity_ids), meta="full")
    _talk_group(
        sm.BINOUTPUT_GADGET_GROUP,
        nested_fk=("talks.questId", quest_ids),
        extra_top=_resolve_gadget_top,
        meta="no_npc",
    )
    _talk_group(sm.BINOUTPUT_NPC_GROUP, top_fk=("npcId", npc_ids), filter_npc=True, meta="full")
    bl_g = sm.BINOUTPUT_BLOSSOM_GROUP
    if has_bo(bl_g) and (
        b_docs := [d for d in cache.binoutput_group_values(bl_g) if "TALK_BLOSSOM" in d.values()]
    ):
        bl = env.scope(bl_g, b_docs)
        bl.resolve("loadType", bl.str_match("TALK_BLOSSOM".__eq__))
        bl.fk("npcId", npc_ids, lst=True, rank="hits")
        rbid = bl.fk("id", talk_ids, rate=0.50)
        bl.fk("initDialog", talk_inits, ex={rbid}, rate=0.50)
        _begin_cond(bl, highest=True, opt=True)
        env.finish(bl)
    for grp, f_name, tids, meta_m in (
        (sm.BINOUTPUT_FURNITURE_GROUP, "furnitureId", furniture_ids, "none"),
        (sm.BINOUTPUT_SCENERY_GROUP, "sceneryId", scenery_ids, "full"),
    ):
        if tids:
            _talk_group(
                grp,
                top_fk=(f_name, tids),
                nested_fk=("talks.questId", tids),
                allow_empty=True,
                meta="full" if meta_m == "full" else "none",
            )

    has_cs = has_bo(sm.BINOUTPUT_CUTSCENE_GROUP)
    cs_stems = cache.int_stems(sm.BINOUTPUT_CUTSCENE_GROUP) if has_cs else set()

    if has_bo(sm.BINOUTPUT_CODEX_QUEST_GROUP):
        cx, cx_sk = env.binoutput(sm.BINOUTPUT_CODEX_QUEST_GROUP)
        csub = cx.enter("subQuests", [cx_sk])
        cx.fk("mainQuestId", quest_ids)
        ct_c, ct_bk = csub.nested_matching(
            "dict", lambda nr: float(bool(csub.with_rows(nr).tm_cands()))
        )
        ct = csub.enter("subQuests.subQuestTitle", ct_c, ct_bk)
        ct.resolve("subQuests.subQuestTitle.textId", ct.tm_cands())
        p = "subQuests.items"
        ci = csub.enter(p, csub.keys("dict_list"))
        r_ciid = ci.resolve(f"{p}.itemId", ci.pos_ints(0.90))
        ci_ids = ci.ids(r_ciid, pos=True)
        r_cnxt = ci.fk(f"{p}.nextItemId", ci_ids, ex={r_ciid}, rate=0.50)
        ci.fk_opt(f"{p}.nextItemIdList", ci_ids, lst=True, rate=0.50)
        ci.fk_opt(f"{p}.cutsceneIndex", cs_stems, ex={r_ciid, r_cnxt}, rate=0.50)
        ci.str_opt(f"{p}.itemType", _CODEX_GENDER.__eq__)

        def _score_spk(sr: list[Doc]) -> float:
            if not any(v in _CODEX_SPK_TYPES for r in sr for v in r.values()):
                return 0.0
            ks = cache.source_profile(sr).keys_of_kind("str_or_int")
            return float(
                max((sum(v in _CODEX_SPK_TYPES for v in col_vals(sr, sk)) for sk in ks), default=0)
            )

        spk_c, spk_bk = ci.nested_matching("dict", _score_spk, rank="dominant")
        if r_cspk := ci.opt(f"{p}.speakerText", spk_c):
            csp = ci.nested(r_cspk, spk_bk)
            tt_c = [
                k
                for k in csp.keys("str_or_int")
                if any(v in _CODEX_SPK_TYPES for v in col_vals(csp.rows, k))
            ]
            csp.opt(f"{p}.speakerText.textType", tt_c)

        def _score_cdlg(its: list[Doc]) -> float:
            sub = ci.with_rows(its)
            ok = sub.pos_ints(0.90) and any(sub.nested(dk).tm_cands() for dk in sub.keys("dict"))
            return float(len(its)) if ok else 0.0

        cd = ci.enter(
            f"{p}.dialogs", *ci.nested_matching("dict_list", _score_cdlg, rank="dominant")
        )
        r_dn = cd.fk_opt(f"{p}.dialogs.nextItemId", ci_ids, rate=0.50)
        cd.resolve(f"{p}.dialogs.soundId", cd.pos_ints(0.90, ex={r_dn} if r_dn else None))
        cd.str_opt(f"{p}.dialogs.soundType", "Reminder".__eq__)
        env.finish(cx)

    if has_cs:
        loc_t, cs_g = sm.LOCALIZATION_TABLE, sm.BINOUTPUT_CUTSCENE_GROUP
        loc_ids = hp.collect_int_ids(
            cache.excel_rows(loc_t), env.sources_out[loc_t].fields["id"], positive_only=True
        )
        cs_all = cache.binoutput_group_values(cs_g)
        cs = env.scope(cs_g, [d for d in cs_all if _has_nested_usm(d)] or cs_all)
        cn = cs.enter("normal", cs.keys("dict"))
        p = "normal.videoConfig"
        vc = cn.enter(
            p,
            *cn.nested_matching(
                "dict", lambda nr: float(any(_is_usm(v) for r in nr for v in r.values()))
            ),
        )
        usm_all = vc.str_match(_is_usm)
        rvn = vc.resolve(f"{p}.videoName", vc.str_match(_is_usm, rank="strict"))
        vc.opt(f"{p}.videoNameOther", [k for k in usm_all if k != rvn])
        sub_c_ = vc.fk_cands(loc_ids, rate=0.50)
        rsid = vc.fk(f"{p}.subtitleId", loc_ids, rate=0.50, rank="strict")
        vc.opt(f"{p}.subtitleIdOther", [k for k in sub_c_ if k != rsid])
        env.finish(cs)

    if has_bo(sm.BINOUTPUT_INTERACTION_GROUP):
        _resolve_interaction_schema(
            env, dialog_ids=dialog_ids | talk_inits, talk_ids=talk_ids, cs_stems=cs_stems
        )
    if has_bo(sm.BINOUTPUT_STORY_GROUP):
        fg = cache.int_stems(
            sm.BINOUTPUT_TALK_GROUP, prefix="BinOutput/Talk/FreeGroup/", min_val=1000
        )
        _resolve_story_schema(env, quest_ids=quest_ids, free_ids=fg)
    if has_bo(sm.BINOUTPUT_VOICE_ITEMS_GROUP):
        _resolve_voice_items_schema(env, target_ids=dialog_ids | talk_inits | reminder_ids)
