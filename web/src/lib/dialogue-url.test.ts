import { it } from "vitest";

import type { CollectionDetail, DialogueLineRef } from "@/generated/types";
import * as du from "@/lib/dialogue-url.ts";
import { loadMessages } from "@/lib/i18n.svelte.ts";
import { buildChannelNavUrl } from "@/lib/search-url.ts";
import { is, mkRef, ok, rows, same } from "@/test-helpers.ts";

const B = { channel: "BETA" as const };
const EN = { locale: "EN" as const };
const BI = { locale: "CHS" as const, secondaryLocale: "EN" as const };

it("strips/resolves conv prefixes and builds jump URLs for all dialogue_ref jump kinds", () => {
  const [full, bare] = ["quest:306/talk:30611:3061101:0", "talk:30611:3061101:0"];
  const { stripCollectionConvPrefix: sc, resolveFullConvKey: rc, encodePathSegment: ep } = du;
  same([sc("quest:306", full), sc("quest:306", bare)], [bare, bare]);
  same([rc("quest:306", bare), rc("quest:306", full), rc("quest:306", "  ")], [full, full, null]);
  same([ep("quest:306"), ep("a/b?c#d")], ["quest:306", "a%2Fb%3Fc%23d"]);
  const mkR = (spec: string, o: Partial<DialogueLineRef> = {}) => {
    const [cid = "", k = "", j = "", ck = "", n = ""] = spec.split("|");
    const b = { collection_id: cid, collection_kind: k as DialogueLineRef["collection_kind"] };
    const c = { jump_kind: j as DialogueLineRef["jump_kind"], conversation_key: ck || null };
    return mkRef({ ...b, ...c, dialog_node_id: n ? +n : null, ...o });
  };
  const d1 = mkR(
    "activity_talk:2022|activity_talk|collection|activity_talk:2022/talk:7053203:705320301:0|705320302",
  );
  const d2 = mkR(
    "activity_talk:2022|activity_talk|collection|activity_talk:2022/talk:7053208:705320302:0|705320302",
  );
  ok(du.buildDuplicateNodeRefKeys([d1, d2]).has("activity_talk:2022#705320302"));
  const sub = mkR("quest:394|quest|collection||", { source_kind: "subtitle", cutscene_id: 1001 });
  const conv = mkR("talk_type:FREE|talk_type|conversation|talk_type:FREE/talk:1:101:1|101");
  const win = mkR("reminder|reminder|window|reminder/1003|1003");
  const uC = du.buildDialogueRefUrl;
  const [DC, DV] = ["/dialogue/collections/", "/dialogue/conversations/"];
  is(uC(mkRef(), { locale: "CHS" }), `${DC}quest:306#node-3061101`);
  const dOpt = { ...EN, secondaryLocale: "CHS" as const, disambiguateConv: true };
  const dExp = `${DC}activity_talk:2022?locale=EN&secondary=1&conv=talk%3A7053208%3A705320302%3A0#node-705320302`;
  is(uC(d2, dOpt), dExp);
  is(uC(sub, { locale: "CHS", textKey: "SUB_KEY_1" }), `${DC}quest:394#subtitle-1001-SUB_KEY_1`);
  is(uC(conv, BI), `${DV}talk_type:FREE/talk:1:101:1?secondary=1#node-101`);
  const cvB = uC(conv, { ...B, ...BI });
  is(cvB, `${DV}talk_type:FREE/talk:1:101:1?channel=BETA&secondary=1#node-101`);
  is(uC(win, EN), `${DC}reminder?locale=EN&node=1003#node-1003`);
  is(uC(win, { ...B, ...EN }), `${DC}reminder?channel=BETA&locale=EN&node=1003#node-1003`);
});

type IdxO = Parameters<typeof du.buildDialogueIndexUrl>[0];
const IDX_SPEC =
  "tab=quests,locale=EN,quest_family=WQ|?locale=EN&tab=quests&family=WQ;channel=BETA,tab=quests,locale=EN,quest_family=WQ|?channel=BETA&locale=EN&tab=quests&family=WQ;channel=REL,tab=tags,locale=CHS|?tab=tags;tab=chapters,change=all|;tab=chapters,change=changed|?change=changed;channel=BETA,tab=quests,locale=EN,change=new,page=2|?channel=BETA&locale=EN&tab=quests&change=new&page=2;tab=pools,change=changed|?tab=pools&change=changed;tab=modes|?tab=modes;tab=modes,sub=null|?tab=modes;tab=modes,sub=homeworld|?tab=modes&sub=homeworld;tab=modes,sub=gcg|?tab=modes&sub=gcg;tab=modes,sub=role_combat,locale=EN|?locale=EN&tab=modes&sub=role_combat;tab=npc|?tab=npc;tab=npc,page=2|?tab=npc&page=2;tab=npc,sub=homeworld|?tab=npc;tab=chapters,sub=gcg|;tab=quests,quests_view=series|?tab=quests&view=series;tab=quests,quests_view=series,page=2,limit=25|?tab=quests&view=series;tab=quests,quests_view=quests,page=2,limit=25|?tab=quests&page=2&limit=25;tab=quests,quests_view=quests|?tab=quests;tab=chapters,quests_view=series|";
it.each(rows(IDX_SPEC))("index URL %s", (row) => {
  const [spec = "", suffix = ""] = row.split("|");
  const opts: Record<string, unknown> = {};
  for (const kv of spec.split(",")) {
    const [k = "", v = ""] = kv.split("=");
    opts[k] = v === "null" ? null : /^\d+$/.test(v) ? +v : v;
  }
  is(du.buildDialogueIndexUrl(opts as IdxO), `/dialogue${suffix}`);
});

it("serializes nav, collection, changelog, chapter, series, activity, tag, and conv URLs", () => {
  const nav =
    "/dialogue|CHS||/dialogue?channel=BETA;/dialogue|EN||/dialogue?channel=BETA&locale=EN;/changelog/dialogue|EN||/changelog/dialogue?channel=BETA&locale=EN;/dialogue|CHS|0|/dialogue;/dialogue|EN|0|/dialogue?locale=EN;/changelog/dialogue|EN|0|/changelog/dialogue?locale=EN";
  for (const row of rows(nav)) {
    const [p = "", loc, a, exp] = row.split("|");
    const opt = a ? { allowBetaDialogue: false } : undefined;
    is(buildChannelNavUrl(p, "BETA", loc as "CHS" | "EN", opt), exp);
  }
  const [DC, CL, D] = ["/dialogue/collections/", "/changelog/dialogue", "/dialogue/"];
  const col = du.buildDialogueCollectionUrl;
  const c1 = col("quest:77017", { changes: true, speaker: "派蒙" });
  is(c1, `${DC}quest:77017?changes=1&speaker=%E6%B4%BE%E8%92%99`);
  const c2 = col("quest:40260", { ...B, cue: "VO_hero/heroine" });
  is(c2, `${DC}quest:40260?channel=BETA&cue=VO_hero%2Fheroine`);
  const c3 = col("quest:77017", { ...B, ...EN, changes: true });
  is(c3, `${DC}quest:77017?channel=BETA&locale=EN&changes=1`);
  is(col("talk_type:FREE", { ...B, view: "conversations" }), `${DC}talk_type:FREE?channel=BETA`);
  const r0 = { ...B, ...EN, secondaryLocale: "CHS" as const, view: "redacted" as const };
  const rU = col("talk_type:FREE", { ...r0, page: 2, limit: 25 });
  is(rU, `${DC}talk_type:FREE?channel=BETA&locale=EN&secondary=1&view=redacted&page=2&limit=25`);
  const cl = du.buildDialogueChangelogUrl;
  is(cl({}), CL);
  const cDef = { channel: "REL" as const, locale: "CHS" as const, view: "collections" as const };
  is(cl({ ...cDef, kind: null, quest_family: null, quest_tag: null }), CL);
  const cSp = { view: "speakers" as const, kind: "anecdote" as const, quest_family: "AQ" as const };
  is(cl({ ...cSp, quest_tag: "MAINQUEST_TAG_GUIDE" }), `${CL}?view=speakers&kind=anecdote`);
  const cQ = cl({ ...B, kind: "quest", quest_tag: "MAINQUEST_TAG_SNEZ_QUEEN" });
  is(cQ, `${CL}?channel=BETA&kind=quest&tag=MAINQUEST_TAG_SNEZ_QUEEN`);
  const cV = cl({ ...B, view: "redacted_voice", quest_family: "EQ" });
  is(cV, `${CL}?channel=BETA&view=redacted_voice&family=EQ`);
  is(du.buildDialogueChapterUrl(10280, "CHS", "REL"), `${D}chapters/10280`);
  is(du.buildDialogueChapterUrl(10280, "EN", "BETA"), `${D}chapters/10280?channel=BETA&locale=EN`);
  is(du.buildDialogueSeriesUrl(77259, "CHS", "REL"), `${D}series/77259`);
  is(du.buildDialogueSeriesUrl(40258, "EN", "BETA"), `${D}series/40258?channel=BETA&locale=EN`);
  is(du.buildDialogueActivityUrl(2022, "CHS", "BETA"), `${D}activities/2022?channel=BETA`);
  const tU = du.buildDialogueTagUrl("MAINQUEST_TAG_GUIDE", "EN", "BETA");
  is(tU, `${D}tags/MAINQUEST_TAG_GUIDE?channel=BETA&locale=EN`);
  const cv = du.buildDialogueConversationUrl;
  const g1 = cv("global_dialog/1000", { ...EN, hash: "node-1000" });
  const g2 = cv("global_dialog/1000", { ...B, locale: "CHS", hash: "node-1000" });
  is(g1, `${D}conversations/global_dialog/1000?locale=EN#node-1000`);
  is(g2, `${D}conversations/global_dialog/1000?channel=BETA#node-1000`);
});

it("checks change filters, bilingual updates, pool reset, empty states, and terminology", async () => {
  const ss = ["new", "changed", null, undefined] as const;
  const cf = (f: "all" | "changed" | "new") =>
    ss.map((s) => +du.matchesDialogueChangeFilter(s, f)).join("");
  same([cf("all"), cf("changed"), cf("new")], ["1111", "1100", "1000"]);
  const bd0 = { locale: "CHS" as const, is_bounded: true, is_new_in_changelog: false };
  const bd = { ...bd0, changelog_new_line_count: 0, changelog_modified_line_count: 0 };
  type CK = CollectionDetail["collection"]["kind"];
  const mkD = (id: string, kind: CK, o: Partial<CollectionDetail>) =>
    Object.assign({ ...bd, collection: { collection_id: id, kind } }, o) as CollectionDetail;
  const d1 = mkD("quest:7015", "quest", { secondary_changelog_modified_line_count: 3 });
  const d2 = mkD("quest:79080", "quest", { secondary_changelog_new_line_count: 6 });
  const d3o = { is_bounded: false, changelog_new_line_count: 12 };
  const d3 = mkD("talk_type:FREE", "talk_type", d3o);
  const [upd, rst] = [du.hasCollectionChangelogUpdates, du.shouldResetPoolPageOnViewSwitch];
  same([upd(d1, false), upd(d1, true), upd(d2, false)], [false, true, false]);
  same([upd(d2, true), upd(d3, false)], [true, true]);
  same([rst(false, true, null), rst(false, true, 12345)], [true, false]);
  same([rst(false, false, null), rst(true, true, null)], [false, false]);
  const emp =
    "0,180,1,1,10,|out_of_range;0,180,0,0,10,|out_of_range;0,180,0,0,10,派蒙|out_of_range;0,180,1,1,5,派蒙|out_of_range;0,0,1,1,1,派蒙|no_speaker_changes;0,0,1,1,5,派蒙|no_speaker_changes;0,0,0,0,1,派蒙|no_speaker;0,0,1,1,1,|no_changes;0,0,1,1,10,|no_changes;0,0,0,0,1,|empty;3,180,1,1,1,派蒙|non_empty";
  for (const row of rows(emp)) {
    const [head = "", exp] = row.split("|");
    const [vis = "0", tot = "0", co = "0", ch = "0", page = "1", spk = ""] = head.split(",");
    const speaker = spk || null;
    const poolPage = { total_conversations: +tot, changes_only: !!+co, speaker_name: speaker };
    const st = {
      visibleConversations: +vis,
      poolPage,
      hasPoolWindow: false,
      changes: !!+ch,
      speaker,
      page: +page,
    };
    is(du.resolvePoolEmptyState(st), exp);
  }
  const [zh, en] = await Promise.all([loadMessages("zh-Hans"), loadMessages("en")]);
  const [zt, et] = [zh.dialogue.tabs, en.dialogue.tabs];
  is(Object.keys(zt).join(" "), "chapters quests tags events anecdotes modes npc pools");
  const zL = [zt.anecdotes, et.anecdotes, zt.modes, zt.npc, et.npc, zt.pools, et.pools];
  const pG = [...zL, zh.dialogue.omniboxPoolsGroup, en.dialogue.omniboxPoolsGroup].join("|");
  is(pG, "逸闻|Travelers' Tales|常驻玩法|NPC|NPC|对话池|Dialogue Pools|对话池|Dialogue Pools");
  const ks = ["homeworld", "gcg", "role_combat", "npc"] as const;
  const kL = ks.map((k) => du.getCollectionKindLabel(k, zh)).join("|");
  is(kL, "尘歌壶|七圣召唤|幻想真境剧诗|大世界 NPC");
  const qt = du.getQuestTagLabel;
  const qts = [qt("MAINQUEST_TAG_FLOWERLAND", zh), qt("MAINQUEST_TAG_FLOWERLAND", en)];
  const qtExp = ["伴月纪闻", "Selenic Chronicles", "MAINQUEST_TAG_FUTURE_UNKNOWN"];
  same([...qts, qt("MAINQUEST_TAG_FUTURE_UNKNOWN", zh)], qtExp);
  const pools =
    "talk_type:GADGET|物件对话|Gadget Talks|BinOutput/Talk/GadgetGroup;talk_type:FREE|交互点对话|World Trigger Talks|BinOutput/Talk/NpcGroup;reminder|屏幕提示语音|Screen Reminders|ExcelBinOutput/ReminderExcelConfigData;global_dialog|全局独立节点|Global Dialog Nodes|BinOutput/Talk/Quest/GlobalDialog.json;talk_type:NARRATOR|未归属旁白|Unlinked Narrator|BinOutput/Talk/FreeGroup;talk_type:OTHER|其他对话|Other Talks|BinOutput/Talk";
  for (const row of rows(pools)) {
    const [id = "", zl = "", el = "", d = ""] = row.split("|");
    const got = [du.getPoolLabel(id, zh), du.getPoolLabel(id, en), du.getPoolDescription(id, zh)];
    is([...got, du.getPoolDescription(id, en)].join("|"), `${zl}|${el}|${d}|${d}`);
  }
  is(du.getPoolDescription("talk_type:UNKNOWN", zh), null);
  const descs = Object.values(zh.dialogue.pools.descriptions);
  ok(descs.every((d) => !d.toLowerCase().includes("invisiable")));
  const [zr, er] = [zh.dialogue.reader, en.dialogue.reader];
  const h1 = [zr.unattachedConversations, er.unattachedConversations, zr.unattachedSubtitles];
  const h2 = [er.unattachedSubtitles, zh.dialogue.redacted.unattachedRedactedHeading];
  const hAll = [...h1, ...h2, en.dialogue.redacted.unattachedRedactedHeading].join("|");
  const hExp =
    "步骤外对话|Outside Quest Steps|步骤外过场字幕|Outside-Step Cutscene Subtitles|步骤外隐藏对话|Outside-Step Redacted Talks";
  is(hAll, hExp);
  const cs = du.getKnownChapterStyleBadge;
  const b0 = [cs("CHAPTER_STYLE_TYPE_AQ", zh), cs("CHAPTER_STYLE_TYPE_PERSONALLINE", zh)];
  same([...b0, cs("CHAPTER_STYLE_TYPE_TRIBAL", en)], [null, "传说任务", "Tribal Chronicles"]);
  const dt = du.getCollectionDisplayTitle;
  is(dt({ collection_id: "quest:999", kind: "quest" }, en), "Untitled (quest:999)");
  is(dt({ collection_id: "quest:999", kind: "quest", title: "  " }, zh), "无标题（quest:999）");
  const q3 = {
    collection_id: "quest:306",
    kind: "quest" as const,
    title: "  A New Star Approaches  ",
  };
  is(dt(q3, en), "A New Star Approaches");
  is(dt({ collection_id: "talk_type:NARRATOR", kind: "talk_type" }, zh), "未归属旁白");
});

const PARENT_SPEC =
  "quest:306|quest|quests||;anecdote:101|anecdote|anecdotes||;activity_talk:2045|activity_talk|events||;homeworld:9047|homeworld|modes|homeworld|/dialogue?tab=modes&sub=homeworld;gcg:9501|gcg|modes|gcg|/dialogue?tab=modes&sub=gcg;role_combat:9500|role_combat|modes|role_combat|;npc:1417|npc|npc||/dialogue?tab=npc;talk_type:GADGET|talk_type|pools||;talk_type:NARRATOR|talk_type|pools||;global_dialog|global_dialog|pools||;reminder|reminder|pools||/dialogue?tab=pools";
it.each(rows(PARENT_SPEC))("parent tab %s", (row) => {
  const [id = "", kind = "", tab = "", sub = "", url = ""] = row.split("|");
  const p = du.getParentTabForCollection(id, kind as CollectionDetail["collection"]["kind"]);
  same(p, { tab, sub: sub || null });
  if (url) is(du.buildDialogueIndexUrl({ tab: p.tab, sub: p.sub }), url);
});
