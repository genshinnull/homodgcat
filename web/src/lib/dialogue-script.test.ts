import { expect, it } from "vitest";

import type * as T from "@/generated/types";
import * as ds from "@/lib/dialogue-script.ts";
import * as h from "@/test-helpers.ts";

const { is, no, ok, rows, same } = h;
const nd = (s: number, id: number, o: Partial<T.DialogueLineView> = {}) =>
  h.mkLine({ seq_idx: s, dialog_node_id: id, ...o });
const sqC = (q: number, id: number, spk = "派蒙") => {
  const k = `quest:${q}/talk:${id}:${id}01:0`;
  const o = { conversation_key: k, collection_id: `quest:${q}`, dialog_node_id: id * 100 + 1 };
  return h.mkConv(`quest:${q}`, id, [h.mkLine({ ...o, speaker_name: spk })], { subquest_id: id });
};
type LSpec = readonly [number, string, T.DialogueLineView["change"]?];
const cOf = (cid: string, tid: number, r: number, ...rs: LSpec[]) => {
  const k = `${cid}/talk:${tid}:${r}:0`;
  const b = { conversation_key: k, collection_id: cid };
  const mk = ([id, s, ch]: LSpec) =>
    h.mkLine({ ...b, dialog_node_id: id, speaker_name: s, change: ch });
  return h.mkConv(cid, tid, rs.map(mk), { conversation_key: k });
};
const sp = (name: string, line_count: number, fb?: boolean) =>
  Object.assign({ name, line_count }, fb === undefined ? {} : { is_metadata_fallback: fb });

it("groups lines by 3-signal speaker tuple and flow boundaries", () => {
  const ov = { override_speaker_name: "更为平静的赫塔", title_speaker_name: "骑士团后勤" };
  const o1 = { override_speaker_name: "似乎更为平静的赫塔" };
  const o2 = { override_speaker_name: "更为平静的赫塔" };
  const d1 = { ...ov, branch_depth: 1 };
  const a = [nd(0, 1, o1), nd(1, 2, o1), nd(2, 3, o2), nd(3, 4, ov)];
  const b = [
    nd(4, 5, { ...ov, is_choice: true }),
    nd(5, 6, d1),
    nd(6, 7, { ...d1, back_edge_ids: [1] }),
    nd(7, 8, d1),
  ];
  const gr = ds.groupConversationLines([...a, ...b], false);
  is(gr.map((x) => x.lines.map((l) => l.dialog_node_id).join(",")).join("|"), "1,2|3|4|5|6,7|8");
  const s1 = { speaker_name: "Hertha", override_speaker_name: "Calmer Hertha", text: "A" };
  const s2 = { speaker_name: "Hertha", override_speaker_name: "Even Calmer Hertha", text: "B" };
  const bi = [nd(0, 10, { secondary: s1 }), nd(1, 11, { secondary: s2 })];
  same(
    [ds.groupConversationLines(bi, false).length, ds.groupConversationLines(bi, true).length],
    [1, 2],
  );
});

it("pairs single-parent exit choices inline and attaches hints for shared exit sinks", () => {
  const mkP = (row: string, i: number) => {
    const [id, text, nx, fl = "", s] = row.split("|");
    const next_dialog_ids = nx ? nx.split(",").map(Number) : [];
    const b = { text: text || "Hello", next_dialog_ids, is_choice: fl.includes("c") };
    const ex = { branch_depth: fl.includes("1") ? 1 : 0, ...(s ? { secondary: { text: s } } : {}) };
    return nd(i, +id!, { ...b, ...ex });
  };
  const prep = (spec: string) => ds.prepareConversationLines(rows(spec).map(mkP));
  const st = prep(
    "1|留言一|2,3;2|继续阅读…|4|c;4|留言二|5,6;5|继续阅读…|7|c;7|留言三|;6|离开||c1;3|离开||c1",
  );
  expect(st.map((p) => p.line.dialog_node_id)).toEqual([1, 2, 3, 4, 5, 6, 7]);
  expect(st.map((p) => +p.isPairedExit)).toEqual([0, 0, 1, 0, 0, 1, 0]);
  ok(st.every((p) => p.displayDepth === 0));
  const sSh =
    "10|公告一|11,99;11|继续阅读…|12|c;12|公告二|13,99;13|继续阅读…|14|c;14|公告三|;99|离开||c|Leave";
  const sh = prep(sSh);
  const hint = [{ targetNodeId: 99, text: "离开", secondaryText: "Leave" }];
  expect(sh.map((p) => p.line.dialog_node_id)).toEqual([10, 11, 12, 13, 14, 99]);
  same([sh[1]!.exitHints, sh[3]!.exitHints], [hint, hint]);
  const dup = prep("201||203,204|c;202||203,204|c;203||205|c;204|就这个动作吧。||c;205||");
  same(dup[2]!.exitHints, [{ targetNodeId: 204, text: "就这个动作吧。", secondaryText: null }]);
  const npc = prep("300||301,302;301|||c;302||");
  expect(npc.map((p) => p.line.dialog_node_id)).toEqual([300, 301, 302]);
  ok(npc.every((p) => !p.isPairedExit && p.exitHints.length === 0));
});

it("flattens quest content, detects duplicate nodes, and builds sparklines and minimap", () => {
  const add = { kind: "added" as const };
  const mod = (old_doc_id: number) => ({ kind: "modified" as const, old_doc_id, diff: [] });
  const c1 = cOf("quest:1", 1, 100, [500, "派蒙", add], [501, "旅行者", mod(1)]);
  const c2 = cOf("quest:1", 2, 500, [500, "派蒙"]);
  const sub = h.mkSub(99, "SUB_CHANGED", { text: "字幕变动", change: mod(2) });
  const sq1 = h.mkSq(1, 10, 1, "与派蒙交谈", { conversations: [c1] });
  const sq3 = h.mkSq(1, 30, 3, "回报", { conversations: [c2] });
  const q1 = h.mkQuest(1, [sq1, h.mkSq(1, 20, 2, "击败魔物"), sq3], {
    unattached_subtitles: [sub],
  });
  const flat = ds.flattenBoundedScript(q1);
  same([flat.lines.length, flat.addedCount, flat.modifiedCount], [3, 1, 2]);
  same([flat.duplicateNodeIds.has(500), flat.duplicateNodeIds.has(501)], [true, false]);
  expect(flat.changedSubtitles.map((s) => s.domId)).toEqual(["subtitle-99-SUB_CHANGED"]);
  expect(flat.outline.map((o) => o.hasDialogue)).toEqual([true, false, true]);
  const vars = { override_variants: [sp("最好的伙伴", 1)], title_variants: [sp("应急食品", 1)] };
  const paimon: T.CollectionSpeakerBreakdown = { ...sp("派蒙", 2), ...vars };
  const mq = (q: string) => ds.matchesSpeakerQuery(paimon, q);
  same(["最好的伙伴", "应急食品", "不存在"].map(mq), [true, true, false]);
  is(ds.buildSpeakerSparklines(3, flat.speakerLineIndices, 6).get("派蒙")?.length, 6);
  const cols = ds.assignSpeakerColors([paimon, sp("旅行者", 1)], ["派蒙"]);
  const mm = ds.buildMinimapModel(flat.lines, cols, new Set(["派蒙"]), null, true);
  same([mm.totalVisibleLines, mm.changeTicks.length, mm.dividers.length], [3, 2, 1]);
  const many = h.seq(15, (i) => sp(`角色${i + 1}`, 50 - i));
  const base = ds.assignSpeakerColors(many, []);
  const b1 = base.get("角色1");
  same([base.size, base.has("角色12"), base.has("角色13")], [12, true, false]);
  const fb = ds.assignSpeakerColors([sp("元数据角色", 0, true), ...many], []);
  same([fb.has("元数据角色"), fb.get("角色1"), fb.has("角色12")], [false, b1, true]);
  const top = ds.assignSpeakerColors(many, ["角色8"]);
  same([top.get("角色1"), top.get("角色8"), top.has("角色13")], [b1, base.get("角色8"), false]);
  const ov = ds.assignSpeakerColors(many, ["角色1", "角色13"], "角色14");
  const [o13, o14] = [ov.get("角色13"), ov.get("角色14")];
  same([ov.get("角色1"), ov.has("角色15"), Boolean(o13), Boolean(o14)], [b1, false, true, true]);
  ok(o13 !== ov.get("角色1") && o14 !== o13);
  const empty = new Map<string, string>();
  const m0 = ds.buildMinimapModel(flat.lines, empty, new Set(), null, false);
  const mH = ds.buildMinimapModel(flat.lines, empty, new Set(), "派蒙", false);
  ok(m0.bands.every((b) => b.color === ds.NEUTRAL_MINIMAP_BAND_COLOR));
  ok(mH.bands.some((b) => b.color === "var(--primary)"));
});

it("groups dialogue changelog entries into updated, chapter, tag, standalone, and pools", () => {
  const ch = { chapter_id: 10280, chapter_num: "终章", chapter_title: "映向仇雠的镜影" };
  const tag = { quest_tag: "MAINQUEST_TAG_SNEZ_QUEEN" };
  type CK = T.CollectionSummary["kind"];
  const mkE = (row: string): T.DialogueChangelogEntry => {
    const [id = "", title = "", b, n, nl, ml, rl, k = ""] = row.split("|");
    const kind = (k === "a" ? "anecdote" : k === "p" ? "talk_type" : "quest") as CK;
    const ex = k === "c" ? ch : k === "t" ? tag : {};
    const qf = kind === "quest" ? { quest_family: "WQ" as const } : {};
    const c: T.CollectionSummary = { collection_id: id, kind, title, ...qf, ...ex };
    const e0 = { collection: c, is_bounded: b === "1", is_new_collection: n === "1" };
    return Object.assign(
      e0,
      { new_line_count: +nl!, modified_line_count: +ml! },
      rl ? { redacted_line_count: +rl } : {},
    );
  };
  const spec =
    "quest:3029|旧任务|1|0|0|1||;quest:77114|新任务一|1|1|100|0||c;quest:77115|新任务二|1|1|50|0|14|c;quest:77501|冰宫任务一|1|1|40|0||t;quest:77502|冰宫任务二|1|1|60|0||t;anecdote:108201|旅闻|1|1|20|0||a;talk_type:FREE|FREE|0|0|300|2||p";
  const g = ds.groupChangelogEntries(rows(spec).map(mkE));
  const gN = [g.updatedBounded.length, g.newChapterGroups.length, g.newTagGroups.length];
  same([...gN, g.newStandalone.length, g.unboundedPools.length], [1, 1, 1, 1, 1]);
  const [cg, tg] = [g.newChapterGroups[0]!, g.newTagGroups[0]!];
  same([cg.entries.length, cg.totalNewLines, cg.totalRedactedLines], [2, 150, 14]);
  same([tg.tag, tg.entries.length, tg.totalNewLines], ["MAINQUEST_TAG_SNEZ_QUEEN", 2, 100]);
  is(tg.totalRedactedLines, 0);
});

const CUE_FMT =
  "VO_kinich|kinich|VO_kinich;VO_NPC|nervousthin|VO_NPC/nervousthin;VO_npc|nervousthin|VO_npc/nervousthin;VO_Tower|mualani|VO_Tower/mualani;VO_CS|paimon|VO_CS/paimon;|standalone|standalone;VO_hero||VO_hero;VO_hero/heroine|hero/heroine|VO_hero/heroine";
it.each(rows(CUE_FMT))("formats voice cue %s", (row) => {
  const [voice_dir = "", voice_token = "", exp] = row.split("|");
  is(ds.formatVoiceCueLabel({ voice_dir, voice_token }), exp);
});
const CUE_PARSE =
  "VO_LQ/VO_kinich/vo_KLQ001_1_kinich_01|VO_kinich|kinich;VO_WQ/VO_NPC/NPC_natlan/vo_WQ001_1_nervousthin_02a|VO_NPC|nervousthin;VO_AQ/VO_CS/vo_AQ001_paimon_modal_01|VO_CS|paimon;VO_COOP/vo_noelle_01|VO_COOP|noelle;standalone_hero_03||hero;||";
it.each(rows(CUE_PARSE))("parses voice cue %s", (row) => {
  const [stem = "", d = "", t = ""] = row.split("|");
  same(ds.parseVoiceCueToken(stem), [d, t]);
});
const VBAR = "0,0,100,0,0;50,0,100,50,0;50,25,100,50,50;100,100,100,100,100;500,1,1000,50,2";
it.each(rows(VBAR))("voiced bar %s", (r) => {
  const [l = 0, v = 0, m = 0, totalPct = 0, voicedOfBarPct = 0] = r.split(",").map(Number);
  same(ds.computeSpeakerVoicedBarPercents(l, v, m), { totalPct, voicedOfBarPct });
});

it("handles redacted expand, redacted outline, voice ordering, and path splitting", () => {
  const r = (v: number, u: boolean) => ({ voiced_line_count: v, has_unredacted_speakers: u });
  const auto = [r(93, false), r(0, true), r(0, false), {}].map(ds.shouldAutoExpandRedactedTalk);
  same(auto, [true, true, false, false]);
  const si = ds.shouldInitiallyExpandRedactedTalk;
  same([si(r(10, false), 3), si(r(10, true), 4), si(r(0, false), 2)], [true, false, false]);
  const rl = h.mkRLine(0, 1001, [{ source_file: "VO_LQ/VO_kinich/vo_KLQ001_1_kinich_01" }]);
  const mc = ds.redactedTalkMatchesVoiceCue;
  ok(mc({ lines: [rl] }, { voice_dir: "VO_kinich", voice_token: "kinich" }));
  no(mc({ lines: [rl] }, { voice_dir: "VO_NPC", voice_token: "nervousthin" }));
  const rt = h.mkRTalk(1, "quest:77015", { talk_id: 7701501, line_count: 14, ...r(0, true) });
  const q7 = h.mkQuest(77015, [h.mkSq(77015, 7701501, 1, "隐藏步骤", { redacted_talks: [rt] })]);
  const o7 = ds.flattenBoundedScript(q7).outline;
  expect(o7.map((o) => `${o.hasDialogue}:${o.redactedLineCount}`)).toEqual(["true:14"]);
  const v = h.vref;
  const s1 = [v("VO_AQ/VO_paimon/vo_01")];
  const a1 = v("VO_AQ/VO_hero/vo_ZDAQ7037_27_aether_01", 1);
  const rev = [a1, v("VO_AQ/VO_heroine/vo_ZDAQ7037_27_lumine_01", 2)];
  const unt = [v("VO_AQ/VO_npc/take_b"), v("VO_AQ/VO_npc/take_a")];
  same([ds.orderVoiceRefs(undefined), ds.orderVoiceRefs([]), ds.orderVoiceRefs(s1)], [[], [], s1]);
  same([ds.orderVoiceRefs(rev), ds.orderVoiceRefs(unt)], [[rev[1], rev[0]], unt]);
  const vp =
    "VO_AQ/VO_hero/vo_ZDAQ7037_27_hero_01|VO_AQ/VO_hero/|vo_ZDAQ7037_27_hero_01;VO_WQ/VO_NPC/vo_test_01|VO_WQ/VO_NPC/|vo_test_01;standalone||standalone";
  for (const row of rows(vp)) {
    const [p = "", dir = "", filename = ""] = row.split("|");
    same(ds.splitVoicePath(p), { dir, filename });
  }
});

it("coalesces subquests, drops unlabeled empty steps, trims step_desc, and tracks anchors", () => {
  const mkSq1 = (q: number, row: string) => {
    const [id, ord, desc = "", fl = "", sd, ss] = row.split("|");
    const n = +id!;
    const o: Partial<T.SubquestView> = {};
    if (fl === "c" || fl === "n") o.conversations = [sqC(q, n, fl === "n" ? "纳西妲" : "派蒙")];
    else if (fl.startsWith("s:"))
      o.subtitles = [h.mkSub(+fl.slice(2), `CS_${fl.slice(2)}`, { subquest_id: n, text: "字幕" })];
    else if (fl.startsWith("sa:"))
      o.subtitles = [
        h.mkSub(+fl.slice(3), `CS_${n}`, {
          subquest_id: n,
          text: "石碑动画",
          change: { kind: "added" },
        }),
      ];
    else if (fl.startsWith("r:")) {
      const [, rid, cnt] = fl.split(":");
      o.redacted_talks = [h.mkRTalk(+rid!, `quest:${q}`, { subquest_id: n, line_count: +cnt! })];
    } else if (fl.startsWith("d:")) o.step_desc = fl.slice(2);
    if (sd !== undefined) o.secondary = { desc: sd, step_desc: ss ?? "" };
    return h.mkSq(q, n, +ord!, desc, o);
  };
  const mkSqs = (q: number, spec: string) => rows(spec).map((r) => mkSq1(q, r));
  type Step = ReturnType<typeof ds.coalesceQuestSubquests>[number];
  const f1S = (s: Step, sec: boolean) =>
    `${s.subquestId}|${s.subquestIds.join(",")}|${s.label}${sec ? `|${s.secondaryLabel}` : ""}|${s.hasContent}`;
  const fmtS = (xs: readonly Step[], sec = false) => xs.map((s) => f1S(s, sec)).join(";");
  const boss = "击败永恒超验统辖矩阵";
  const tr = "继续搭乘「海上列车」，前往世界尽头";
  const coalCases = [
    `7037~703701|1|进行「决战」前的准备;703730|5|${boss}|c;703740|6|${boss};703704|10|${boss};703705|11|${boss};703706|12|${boss};703780|13|${boss}|c;703707|14|${boss};703713|15|${boss};703716|22|与血亲对话;703711|23|与血亲对话|c;703722|26|与派蒙对话|c;703723|27|与派蒙对话~703701|703701|进行「决战」前的准备|false;703730|703730|${boss}|true;703780|703740,703704,703705,703706,703780,703707,703713|${boss}|true;703711|703716,703711|与血亲对话|true;703722|703722,703723|与派蒙对话|true`,
    "3029~302905|6|与散兵对话;302906|7|与散兵对话|c;302917|8|与散兵对话;302907|9|与散兵对话|c~302906|302905,302906|与散兵对话|true;302907|302917,302907|与散兵对话|true",
    `40164~4016455|9|${tr};4016440|10|${tr};4016447|11|${tr};4016407|12|与众人对话|c;4016458|13|${tr}~4016455|4016455,4016440,4016447|${tr}|false;4016407|4016407|与众人对话|true;4016458|4016458|${tr}|false`,
    "99~1|1|;2|2|   ~",
  ];
  for (const row of coalCases) {
    const [q, spec = "", exp = ""] = row.split("~");
    is(fmtS(ds.coalesceQuestSubquests(mkSqs(+q!, spec), false)), exp);
  }
  const bEn = "Defeat the Everlasting Lord of Arcane Wisdom";
  const s3028 = `302808|9|击败「七叶寂照秘密主」|s:30280901|${bEn};302825|10|||(test)$HIDDEN;302809|11|;302810|12|击败「七叶寂照秘密主」|s:30281101|${bEn};302820|22|与纳西妲对话||Talk to Nahida;302821|23|与纳西妲对话|n|Talk to Nahida;302898|24||n;302899|25||r:1:3`;
  const f1 = ds.flattenBoundedScript(
    h.mkQuest(3028, mkSqs(3028, s3028), { secondary_locale: "EN" }),
  );
  const e1 =
    "302808|302808|击败「七叶寂照秘密主」|true;302810|302810|击败「七叶寂照秘密主」|true;302821|302820,302821|与纳西妲对话|true;302898|302898|#24|true;302899|302899|#25|true";
  is(fmtS(f1.steps), e1);
  expect(f1.outline.map((o) => o.subquestId)).toEqual([302808, 302810, 302821, 302898, 302899]);
  const a1 = f1.subquestIdToAnchorId;
  same([a1.get(302820), a1.get(302821), a1.has(302825)], [302821, 302821, false]);
  const sDiv =
    "703421|1|确认民众集结的原因||Find out why the crowd has gathered;703410|2|确认民众集结的原因|n|Find out why the people have assembled";
  const div = mkSqs(7034, sDiv);
  const cIds = (bi: boolean) =>
    ds.coalesceQuestSubquests(div, bi).map((s) => s.subquestIds.join(","));
  same([cIds(false).join(";"), cIds(true).join(";")], ["703421,703410", "703421;703410"]);
  const s9001 =
    "900101|1|  探索遗迹  ||Explore the ruins;900102|2|;900103|3|   |d:探索遗迹|Different EN ignored in mono;900104|4|查看石碑;900105|5|;900106|6|查看石碑|sa:90010601;900107|7|查看石碑;900108|8|隐藏过场;900109|9|隐藏过场|r:11:4;900110|10||c;900111|11|尾声|c";
  const f2 = ds.flattenBoundedScript(
    h.mkQuest(9001, mkSqs(9001, s9001), { secondary_locale: null }),
  );
  const e2 =
    "900101|900101,900103|探索遗迹|null|false;900106|900104,900106,900107|查看石碑|null|true;900109|900108,900109|隐藏过场|null|true;900110|900110|#10|null|true;900111|900111|尾声|null|true";
  is(fmtS(f2.steps, true), e2);
  const a2 = f2.subquestIdToAnchorId;
  const gA2 = [900101, 900103, 900102, 900104, 900107, 900108].map((id) => a2.get(id) ?? null);
  same(gA2, [900101, 900101, null, 900106, 900106, 900109]);
  const csExp = { domId: "subtitle-90010601-CS_900106", subquestId: 900106, changeKind: "added" };
  same(f2.changedSubtitles, [csExp]);
  const o2 = f2.outline.map((o) => `${o.subquestId}:${o.hasDialogue}:${o.redactedLineCount}`);
  is(o2.join(";"), "900101:false:0;900106:true:0;900109:true:4;900110:true:0;900111:true:0");
  const d2 = ds.buildMinimapModel(f2.lines, new Map(), new Set(), null, false).dividers;
  same(d2, [{ posFrac: 0.5, label: "尾声", subquestId: 900111 }]);
  const sOne =
    "1|1|击败敌人||  |Defeat the foe;2|2|击败敌人|c|;3|3|击败敌人||Defeat the foe;4|4|击败敌人|||  Defeat the foe  ";
  const one = ds.coalesceQuestSubquests(mkSqs(1, sOne), true);
  const o1s = one.map((s) => `${s.subquestIds.join(",")}|${s.secondaryLabel}`).join(";");
  is(o1s, "1|Defeat the foe;2|null;3,4|Defeat the foe");
});

const flatNar = [110220401, 110220402, 110220403].map((id, i) =>
  nd(i, id, { next_dialog_ids: [] }),
);
const nL = (s: number, id: number, nx: number[] = []) => nd(s, id, { next_dialog_ids: nx });
const chNar = [nL(0, 10, [11]), nL(1, 11), nL(2, 20, [21, 20]), nL(3, 21), nL(4, 30)];
const NAR = "narrator|0|0|;narrator|1|1|20,30;quest_optional|1|1|;|1|1|";
it.each(rows(NAR))("narrator dividers %s", (r) => {
  const [ok0, ch, useCh, exp] = r.split("|");
  const origin_kind = (ok0 || null) as T.ConversationView["origin_kind"];
  const lines = useCh === "1" ? chNar : flatNar;
  const got = ds.findNarratorDividerNodeIds({ origin_kind, has_dialog_chains: ch === "1", lines });
  is(Array.from(got).join(","), exp);
});

it("handles unattached lines, meta strip, redacted cast, hero/heroine cues, and speaker chips", () => {
  const c1 = cOf("quest:700", 1, 100, [100, "派蒙"], [101, "旅行者"]);
  const c9 = cOf("quest:700", 9, 900, [900, "菈乌玛"], [901, "派蒙"]);
  const rt = h.mkRTalk(1, "quest:700", { talk_id: 999, line_count: 3, lines: [] });
  const sq7 = h.mkSq(700, 70001, 1, "步骤一", { conversations: [c1] });
  const uOpts = { unattached_conversations: [c9], unattached_redacted_talks: [rt] };
  const flat = ds.flattenBoundedScript(h.mkQuest(700, [sq7], uOpts));
  expect(flat.lines.map((i) => i.isUnattached)).toEqual([false, false, true, true]);
  same(Object.values(flat.unattachedSummary ?? {}), [1, 2, 0, 1, 3, 0, 0]);
  const frac = (ls: typeof flat.lines) =>
    ds.buildMinimapModel(ls, new Map(), new Set(), null, false).unattachedStartFrac;
  const un = flat.lines.filter((i) => i.isUnattached);
  const st = flat.lines.filter((i) => !i.isUnattached);
  same([frac(flat.lines), frac(un), frac(st), frac([])], [0.5, 0, null, null]);
  const npc0 = { content_kind: "flat" as const, locale: "CHS" as const, collection_id: "npc:1417" };
  const npcC = [cOf("npc:1417", 1, 10, [10, "瓦格纳"])];
  const npc = ds.flattenBoundedScript({ ...npc0, kind: "npc", conversations: npcC });
  ok(npc.lines.every((i) => !i.isUnattached));
  same([npc.unattachedSummary, frac(npc.lines)], [null, null]);
  const hm = ds.hasConversationMetaStrip;
  same([hm({}), hm({ origin_kind: null, origin_label: "  ", conditions: [] })], [false, false]);
  const mY = [hm({ origin_kind: "blossom" }), hm({ origin_kind: null, origin_label: "七天神像" })];
  same(
    [...mY, hm({ origin_kind: null, conditions: [{ kind: "time_night" }] })],
    [true, true, true],
  );
  const cast = "迪奥娜 班尼特 菲谢尔 米卡 莉奈娅 娜秋申卡 塞琉斯".split(" ");
  const rc = ds.getRedactedMetadataCast;
  is(rc({ has_unredacted_speakers: true, metadata_speakers: cast.slice(0, 2) }), null);
  is(rc({ has_unredacted_speakers: false, metadata_speakers: [] }), null);
  const gotC = rc({ has_unredacted_speakers: false, metadata_speakers: cast });
  same(gotC, { visible: cast.slice(0, 5), overflowCount: 2 });
  const hh = { voice_dir: "VO_hero/heroine", voice_token: "hero/heroine" };
  const aq = (p: string, g: number) => h.vref(`VO_AQ/${p}`, g);
  const cuesOf = (...vs: T.DialogueVoiceRefView[]) => ds.extractNodeVoiceCues(vs);
  const [aH, aF] = [aq("VO_hero/vo_AQ001_1_hero_01", 2), aq("VO_heroine/vo_AQ001_1_heroine_01", 1)];
  same(cuesOf(aH, aF), [{ ...hh, key: "VO_hero/heroine:hero/heroine", label: "VO_hero/heroine" }]);
  expect(cuesOf(aq("VO_hero/vo_AQ001_2_hero_01", 2)).map((c) => c.label)).toEqual(["VO_hero"]);
  const fOnly = cuesOf(aq("VO_heroine/vo_AQ001_2_heroine_01", 1));
  expect(fOnly.map((c) => c.label)).toEqual(["VO_heroine"]);
  const mF = aq("VO_CS/vo_AQ001_heroine_modal_01", 1);
  const mM = aq("VO_CS/vo_AQ001_hero_modal_01", 2);
  const csK = { voice_dir: "VO_CS", voice_token: "hero/heroine", key: "VO_CS:hero/heroine" };
  same(cuesOf(mF, mM), [{ ...csK, label: "VO_CS/hero/heroine" }]);
  expect(cuesOf(mM).map((c) => c.label)).toEqual(["VO_CS/hero"]);
  const eq = (p: string, g = 0) => h.vref(`VO_EQ/${p}`, g);
  const eH = [eq("VO_hero/vo_EQ001_hero_01", 2), eq("VO_heroine/vo_EQ001_heroine_01", 1)];
  const r1 = h.mkRLine(1, 1002, [eq("VO_paimon/vo_EQ001_paimon_01")]);
  const rls = [h.mkRLine(0, 1001, eH), r1, h.mkRLine(2, 1003)];
  const talk = h.mkRTalk(10, "quest:40260", { line_count: 3, voiced_line_count: 2, lines: rls });
  ok(ds.redactedTalkMatchesVoiceCue(talk, hh));
  no(ds.redactedTalkMatchesVoiceCue(talk, { voice_dir: "VO_hero", voice_token: "hero" }));
  ok(ds.redactedTalkMatchesAnyVoiceCue(talk, new Set(["VO_paimon:paimon"])));
  no(ds.redactedTalkMatchesAnyVoiceCue(talk, new Set(["VO_pingmo:pingmo"])));
  const tc = ds.getRedactedTalkVoiceCues(talk);
  expect(tc.map((c) => `${c.label}:${c.count}`)).toEqual(["VO_hero/heroine:1", "VO_paimon:1"]);
  const c0a = { voice_dir: "VO_paimon", voice_token: "paimon", voiced_line_count: 10 };
  const c0 = { ...c0a, sample_file: "VO_EQ/VO_paimon/vo_EQ001_paimon_01" };
  const cues = [c0, { ...hh, voiced_line_count: 5, sample_file: "VO_EQ/VO_hero/vo_EQ001_hero_01" }];
  const rC = ["VO_paimon", "vo_hero/heroine", "VO_unknown"].map((p) =>
    ds.resolveVoiceCueParam(cues, p),
  );
  same(rC, ["VO_paimon:paimon", "VO_hero/heroine:hero/heroine", null]);
  const cc = ds.assignVoiceCueColors(cues, ["VO_paimon:paimon"], null);
  ok(Boolean(cc.get("VO_paimon:paimon")) && Boolean(cc.get("VO_hero/heroine:hero/heroine")));
  is(ds.voiceCueKey(c0), "VO_paimon:paimon");
  const l11 = [h.mkRLine(0, 2001, [eq("VO_paimon/vo_EQ001_paimon_02")])];
  const t11 = h.mkRTalk(11, "quest:40260", { line_count: 1, voiced_line_count: 1, lines: l11 });
  const sq4 = h.mkSq(40260, 4026001, 1, "Step 1", { redacted_talks: [talk] });
  const qc = h.mkQuest(40260, [sq4], { unattached_redacted_talks: [t11] });
  const fr = ds.flattenRedactedScript(qc, ds.flattenBoundedScript(qc).steps);
  same([fr.allTalkIds, fr.lines.length], [[10, 11], 4]);
  same(fr.cueLineIndices.get("VO_hero/heroine:hero/heroine"), [0]);
  same(fr.cueLineIndices.get("VO_paimon:paimon"), [1, 3]);
  const mm = ds.buildRedactedMinimapModel(fr.lines, cc, new Set(), null);
  is(mm.totalVisibleLines, 4);
  expect(mm.unattachedStartFrac).toBeCloseTo(0.75);
  ok(mm.bands.some((b) => b.color === ds.NEUTRAL_MINIMAP_BAND_COLOR));
  ok(mm.bands.some((b) => b.speakerName === "VO_hero/heroine"));
  const pSp1 = (x: string) => {
    const [n = "", c = "0", f] = x.split(":");
    return sp(n, +c, f === "1");
  };
  const pSp = (s: string) => s.split(" ").map(pSp1);
  const aS = pSp("薇斯纳:22 派蒙:11 旅行者:11 「剑灵」:2 隐藏角色:0:1");
  const mS = pSp("薇斯纳:2 「体修」:1 「剑灵」:10 隐藏角色:0:1");
  const chips = ds.mergeEntrySpeakerChips({ added_speakers: aS, modified_speakers: mS });
  const cFmt = chips.map(
    (c) => `${c.name}:${c.addedCount}:${c.modifiedCount}:${c.isMetadataFallback}`,
  );
  const cExp =
    "薇斯纳:22:2:false;「剑灵」:2:10:false;旅行者:11:0:false;派蒙:11:0:false;「体修」:0:1:false;隐藏角色:0:0:true";
  is(cFmt.join(";"), cExp);
  const oneC = ds.mergeEntrySpeakerChips({
    added_speakers: pSp("角色甲:0:1"),
    modified_speakers: pSp("角色甲:3"),
  });
  same(oneC, [{ name: "角色甲", addedCount: 0, modifiedCount: 3, isMetadataFallback: false }]);
  same(ds.mergeEntrySpeakerChips({ added_speakers: [], modified_speakers: [] }), []);
});

const mkC1 = (q: number, x: string) => {
  const [id, sq] = x.split(":");
  return h.mkConv(`quest:${q}`, +id!, undefined, sq ? { seq_idx: +sq } : {});
};
const mkS1 = (x: string) => {
  const [c, k, a] = x.split(":");
  return h.mkSub(+c!, k!, a ? { after_conv_seq_idx: a === "n" ? null : +a } : {});
};
const mkC = (q: number, s: string) => (s ? s.split(" ").map((x) => mkC1(q, x)) : []);
const mkS = (s: string) => (s ? s.split(" ").map(mkS1) : []);
const expK = (q: number, s: string) =>
  s
    ? s
        .split(" ")
        .map((x) =>
          x.startsWith("c") ? `conv:quest:${q}/talk:${x.slice(1)}:${x.slice(1)}01:0` : `sub:${x}`,
        )
    : [];

const INT_ROWS = [
  "empty|7017|||;opening|7017|701714:14 701715:15|70171401:CS_70171401_01:-1 70171401:CS_70171401_02:-1|70171401:CS_70171401_01 70171401:CS_70171401_02 c701714 c701715;end|6020|602008:8 602009:9|602009:CS_602009_01:n 602009:CS_602009_02|c602008 c602009 602009:CS_602009_01 602009:CS_602009_02",
  "omittedZero|1|101 102:1|1001:CS_AFTER_0:0|c101 1001:CS_AFTER_0 c102;multiSlot|7017|1:2 2:3 3:4|10:OPEN_A:-1 11:OPEN_B:-1 20:AFTER_2_LINE_1:2 20:AFTER_2_LINE_2:2 21:AFTER_2_SECOND_CS:2 30:AFTER_3:3 40:END_NULL:n 41:END_UNDEF|10:OPEN_A 11:OPEN_B c1 20:AFTER_2_LINE_1 20:AFTER_2_LINE_2 21:AFTER_2_SECOND_CS c2 30:AFTER_3 c3 40:END_NULL 41:END_UNDEF",
  "filteredMid|7017|1:2 4:6|31:AFTER_5_FILTERED:5 30:AFTER_3_FILTERED_A:3 30:AFTER_3_FILTERED_B:3 40:END_AFTER_ALL:n|c1 30:AFTER_3_FILTERED_A 30:AFTER_3_FILTERED_B 31:AFTER_5_FILTERED c4 40:END_AFTER_ALL;filteredEarly|7017|3:5 4:6|22:AFTER_2_NO_EARLIER:2 10:OPENING:-1 40:END:n|10:OPENING 22:AFTER_2_NO_EARLIER c3 c4 40:END;subsOnly|7017||40:END:n 30:MID_3:3 10:OPEN:-1|10:OPEN 30:MID_3 40:END;convsOnly|7017|701714:14 701715:15||c701714 c701715",
].flatMap(rows);
it.each(INT_ROWS)("interleaves %s", (row) => {
  const [, q, cs = "", ss = "", exp = ""] = row.split("|");
  const got = ds.interleaveSubquestContent(mkC(+q!, cs), mkS(ss)).map((i) => i.key);
  same(got, expK(+q!, exp));
});

it("coalesces subquest and preserves mid-step cutscene interleaving on flatten", () => {
  const sOpen = h.mkSub(70171401, "CS_OPEN", { after_conv_seq_idx: -1, change: { kind: "added" } });
  const subs = [sOpen, ...mkS("70171402:CS_MID:14 70171403:CS_END:n")];
  const convs = mkC(7017, "701714:14 701715:15");
  const s14 = h.mkSq(7017, 701714, 14, "见证仪式", { conversations: convs, subtitles: subs });
  const q17 = h.mkQuest(7017, [h.mkSq(7017, 701713, 13, "见证仪式"), s14]);
  const flat = ds.flattenBoundedScript(q17);
  same([flat.steps.length, flat.steps[0]!.subquestIds], [1, [701713, 701714]]);
  is(flat.outline[0]?.subtitleCount, 3);
  expect(flat.lines.map((l) => l.globalIndex)).toEqual([0, 1]);
  const csExp = { domId: "subtitle-70171401-CS_OPEN", subquestId: 701714, changeKind: "added" };
  same(flat.changedSubtitles, [csExp]);
  const tl = ds.interleaveSubquestContent(flat.steps[0]!.conversations, flat.steps[0]!.subtitles);
  const exp = expK(7017, "70171401:CS_OPEN c701714 70171402:CS_MID c701715 70171403:CS_END");
  expect(tl.map((i) => i.key)).toEqual(exp);
});

it("computes per-step and unattached added/modified counts without bilingual double-counting", () => {
  const add = { kind: "added" as const };
  const mod = (old_doc_id: number) => ({ kind: "modified" as const, old_doc_id, diff: [] });
  const biBothAdd = h.mkLine({
    conversation_key: "quest:5/talk:1:101:0",
    collection_id: "quest:5",
    dialog_node_id: 101,
    seq_idx: 0,
    change: add,
    secondary: { text: "EN add", change: add },
  });
  const biDiv = h.mkLine({
    conversation_key: "quest:5/talk:1:101:0",
    collection_id: "quest:5",
    dialog_node_id: 102,
    seq_idx: 1,
    change: add,
    secondary: { text: "EN mod", change: mod(10) },
  });
  const biSecOnlyAdd = h.mkLine({
    conversation_key: "quest:5/talk:1:101:0",
    collection_id: "quest:5",
    dialog_node_id: 103,
    seq_idx: 2,
    change: null,
    secondary: { text: "EN only", change: add },
  });
  const unch = h.mkLine({
    conversation_key: "quest:5/talk:1:101:0",
    collection_id: "quest:5",
    dialog_node_id: 104,
    seq_idx: 3,
  });
  const c1 = h.mkConv("quest:5", 1, [biBothAdd, biDiv, biSecOnlyAdd, unch]);
  const s1Sub = h.mkSub(501, "CS_501", {
    text: "字幕",
    change: mod(20),
    secondary: { text: "Sub EN", change: mod(21) },
  });
  const cUn = h.mkConv("quest:5", 9, [
    h.mkLine({
      conversation_key: "quest:5/talk:9:901:0",
      collection_id: "quest:5",
      dialog_node_id: 901,
      change: add,
    }),
  ]);
  const unSub = h.mkSub(502, "CS_502", { text: "外置字幕", change: mod(30) });
  const q = h.mkQuest(
    5,
    [
      h.mkSq(5, 501, 1, "步骤一", { conversations: [c1], subtitles: [s1Sub] }),
      h.mkSq(5, 502, 2, "步骤二"),
    ],
    {
      secondary_locale: "EN",
      unattached_conversations: [cUn],
      unattached_subtitles: [unSub],
    },
  );
  const flat = ds.flattenBoundedScript(q);
  same(
    flat.outline.map((o) => [o.addedCount, o.modifiedCount]),
    [
      [2, 2],
      [0, 0],
    ],
  );
  same([flat.unattachedSummary?.addedCount, flat.unattachedSummary?.modifiedCount], [1, 1]);
  same([flat.addedCount, flat.modifiedCount], [3, 3]);
});

it("resolves inline change badges for single-locale, matching bilingual, and divergent bilingual", () => {
  same(ds.resolveInlineChangeBadges(null, null, "CHS", null), []);
  same(ds.resolveInlineChangeBadges("added", null, "CHS", null), [
    { kind: "added", tone: "add", localePrefix: null },
  ]);
  same(ds.resolveInlineChangeBadges("modified", "added", "CHS", null), [
    { kind: "modified", tone: "mod", localePrefix: null },
  ]);
  same(ds.resolveInlineChangeBadges("added", "added", "CHS", "EN"), [
    { kind: "added", tone: "add", localePrefix: null },
  ]);
  same(ds.resolveInlineChangeBadges("modified", "modified", "CHS", "EN"), [
    { kind: "modified", tone: "mod", localePrefix: null },
  ]);
  same(ds.resolveInlineChangeBadges("modified", null, "CHS", "EN"), [
    { kind: "modified", tone: "mod", localePrefix: "CHS" },
  ]);
  same(ds.resolveInlineChangeBadges(null, "added", "CHS", "EN"), [
    { kind: "added", tone: "add", localePrefix: "EN" },
  ]);
  same(ds.resolveInlineChangeBadges("modified", "added", "CHS", "EN"), [
    { kind: "modified", tone: "mod", localePrefix: "CHS" },
    { kind: "added", tone: "add", localePrefix: "EN" },
  ]);
});
