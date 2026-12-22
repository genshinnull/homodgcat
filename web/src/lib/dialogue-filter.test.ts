import { describe, expect, it } from "vitest";

import {
  countDialogueChanges,
  filterModeCollections,
  isPoolCollectionKind,
  KNOWN_POOL_IDS,
  matchesActivityQuery,
  matchesAnecdoteQuery,
  matchesChapterQuery,
  matchesCollectionQuery,
  matchesNormalizedFields,
  matchesQuestSeriesQuery,
  matchesTagQuestQuery,
  matchQuickJumpPools,
  matchQuickJumpTags,
  MAX_AUTOCOMPLETE_QUERY_CHARS,
  normalizeFilterText,
  prepareFilterQuery,
} from "@/lib/dialogue-filter.ts";
import { getMessages } from "@/lib/i18n.svelte.ts";

describe("dialogue-filter", () => {
  it("normalizes case, fullwidth NFKC characters, diacritics, and punctuation", () => {
    expect(MAX_AUTOCOMPLETE_QUERY_CHARS).toBe(128);
    expect(normalizeFilterText("  ＡＢＣ１２３  ")).toBe("abc123");
    expect(normalizeFilterText("Lépine-Pauline")).toBe("lepine-pauline");
    expect(normalizeFilterText("Act Ⅳ")).toBe("act iv");

    expect(matchesNormalizedFields(["Travelers' Tales"], "travelers tales")).toBe(true);
    expect(matchesNormalizedFields(["Travelers’ Tales"], "travelers tales")).toBe(true);
    expect(matchesNormalizedFields(["Khaenri'ah"], "khaenriah")).toBe(true);
    expect(matchesNormalizedFields(["Lépine-Pauline"], "lepine pauline")).toBe(true);
    expect(matchesNormalizedFields(["Lépine-Pauline"], "lepinepauline")).toBe(true);
    expect(matchesNormalizedFields(["Mérope"], "MEROPE")).toBe(true);
    expect(matchesNormalizedFields(["「虚空鼓动，劫火高扬」"], "虚空鼓动劫火高扬")).toBe(true);
    expect(matchesNormalizedFields(["「虚空鼓动，劫火高扬」"], "虚空鼓动 劫火高扬")).toBe(true);
    expect(matchesNormalizedFields(["Act IV: A Twilight"], "act ⅳ a twilight")).toBe(true);
    expect(matchesNormalizedFields(["Act IV: A Twilight"], "vat")).toBe(false);
    expect(matchesNormalizedFields(["Chapter I"], "!!!")).toBe(false);
    expect(matchesNormalizedFields(["Wait... what?!"], "?!")).toBe(true);
    expect(matchesNormalizedFields(["Chapter I"], "   ")).toBe(true);
  });

  it("matches chapters by prefixed ID, numeric ID, and normalized text fields", () => {
    const ch10 = {
      chapter_id: 10,
      num: "Chapter IV: Act V",
      title: "Masquerade of the Guilty",
      image_title: "Fontaine",
      quest_titles: ["Deluge of Wrathful Waters", "Finale"],
      series_ids: [4010],
    };
    const ch100 = {
      chapter_id: 100,
      num: "Prologue: Act I",
      title: "The Outlander Who Caught the Wind",
      image_title: "Mondstadt",
      quest_titles: ["Wind-Riding Knight"],
      series_ids: [],
    };

    expect(matchesChapterQuery(ch10, "chapter:10")).toBe(true);
    expect(matchesChapterQuery(ch10, "CHAPTER: 10")).toBe(true);
    expect(matchesChapterQuery(ch10, "ｃｈａｐｔｅｒ：１０")).toBe(true);
    expect(matchesChapterQuery(ch100, "chapter:10")).toBe(false);
    expect(matchesChapterQuery(ch10, "activity:10")).toBe(false);
    expect(matchesChapterQuery(ch100, "10")).toBe(true);
    expect(matchesChapterQuery(ch10, "chapter iv act v masquerade")).toBe(true);
    expect(matchesChapterQuery(ch10, "fontaine")).toBe(true);
    expect(matchesChapterQuery(ch10, "wrathful waters")).toBe(true);
    expect(matchesChapterQuery(ch10, "series:4010")).toBe(true);
    expect(matchesChapterQuery(ch100, "series:4010")).toBe(false);
    expect(matchesChapterQuery(ch10, "natlan")).toBe(false);

    const series77259 = {
      series_id: 77259,
      title: "宫廷女仆的自我修养",
      quest_titles: ["宫廷女仆的自我修养·其一", "宫廷女仆的自我修养·其二"],
    };
    expect(matchesQuestSeriesQuery(series77259, "series:77259")).toBe(true);
    expect(matchesQuestSeriesQuery(series77259, "SERIES：77259")).toBe(true);
    expect(matchesQuestSeriesQuery(series77259, "chapter:77259")).toBe(false);
    expect(matchesQuestSeriesQuery(series77259, "77259")).toBe(true);
    expect(matchesQuestSeriesQuery(series77259, "其二")).toBe(true);
    expect(matchesQuestSeriesQuery(series77259, "蒙德")).toBe(false);
  });

  it("matches activities by prefixed ID, numeric ID, and normalized title", () => {
    const act2001 = { activity_id: 2001, title: "Roses and Muskets" };
    const act20010 = { activity_id: 20010, title: "Summertide Scales and Tales" };

    expect(matchesActivityQuery(act2001, "activity:2001")).toBe(true);
    expect(matchesActivityQuery(act2001, "ACTIVITY：2001")).toBe(true);
    expect(matchesActivityQuery(act20010, "activity:2001")).toBe(false);
    expect(matchesActivityQuery(act2001, "chapter:2001")).toBe(false);
    expect(matchesActivityQuery(act2001, "2001")).toBe(true);
    expect(matchesActivityQuery(act2001, "muskets")).toBe(true);
    expect(matchesActivityQuery(act2001, "lantern")).toBe(false);
  });

  it("matches anecdotes by prefixed ID, numeric source ID, and normalized title", () => {
    const anec123 = {
      collection_id: "anecdote:123",
      source_id: 123,
      title: "Kazuha: Autumn Breeze",
    };
    const anec1234 = {
      collection_id: "anecdote:1234",
      source_id: 1234,
      title: "Zhongli: Tea Time",
    };

    expect(matchesAnecdoteQuery(anec123, "anecdote:123")).toBe(true);
    expect(matchesAnecdoteQuery(anec123, "ANECDOTE: 123")).toBe(true);
    expect(matchesAnecdoteQuery(anec1234, "anecdote:123")).toBe(false);
    expect(matchesAnecdoteQuery(anec123, "quest:123")).toBe(false);
    expect(matchesAnecdoteQuery(anec123, "123")).toBe(true);
    expect(matchesAnecdoteQuery(anec123, "kazuha autumn")).toBe(true);
    expect(matchesAnecdoteQuery(anec123, "zhongli")).toBe(false);
  });

  it("matches tagged quests by quest:ID, numeric ID, title, and chapter metadata", () => {
    const q1001 = {
      quest_id: 1001,
      collection_id: "quest:1001",
      title: "A New Star Approaches",
      chapter_num: "Chapter I: Act III",
      chapter_title: "Liyue Finale",
    };
    const q10012 = {
      quest_id: 10012,
      collection_id: "quest:10012",
      title: "Another Quest",
      chapter_num: "Chapter II",
      chapter_title: "Inazuma",
    };

    const prepared = prepareFilterQuery("quest:1001");
    expect(matchesTagQuestQuery(q1001, prepared)).toBe(true);
    expect(matchesTagQuestQuery(q10012, prepared)).toBe(false);
    expect(matchesTagQuestQuery(q1001, "QUEST：1001")).toBe(true);
    expect(matchesTagQuestQuery(q1001, "1001")).toBe(true);
    expect(matchesTagQuestQuery(q1001, "chapter i act iii")).toBe(true);
    expect(matchesTagQuestQuery(q1001, "liyue finale")).toBe(true);
    expect(matchesTagQuestQuery(q1001, "inazuma")).toBe(false);
  });

  it("counts inclusive changed and subset new items accurately", () => {
    expect(
      countDialogueChanges([
        { changelog_status: "new" },
        { changelog_status: "changed" },
        { changelog_status: null },
        {},
      ]),
    ).toEqual({ changed: 2, new: 1 });
    expect(countDialogueChanges([])).toEqual({ changed: 0, new: 0 });
  });

  it("matches bounded mode and npc collections and filters mode sub-categories including all", () => {
    const teapot = {
      collection_id: "homeworld:9047",
      kind: "homeworld" as const,
      source_id: 9047,
      title: "Kaedehara Kazuha",
      changelog_status: "changed" as const,
    };
    const gcg = {
      collection_id: "gcg:9501",
      kind: "gcg" as const,
      source_id: 9501,
      title: "Prince",
      changelog_status: "new" as const,
    };
    const rc = {
      collection_id: "role_combat:9500",
      kind: "role_combat" as const,
      source_id: 9500,
      title: "Wolfy",
      changelog_status: null,
    };
    const npc = {
      collection_id: "npc:1417",
      kind: "npc" as const,
      source_id: 1417,
      title: "Wagner",
      changelog_status: null,
    };

    expect(matchesCollectionQuery(teapot, "homeworld:9047")).toBe(true);
    expect(matchesCollectionQuery(teapot, "9047")).toBe(true);
    expect(matchesCollectionQuery(teapot, "kazuha")).toBe(true);
    expect(matchesCollectionQuery(teapot, "gcg:9047")).toBe(false);
    expect(matchesCollectionQuery(gcg, "gcg:9501")).toBe(true);
    expect(matchesCollectionQuery(rc, "role_combat:9500")).toBe(true);
    expect(matchesCollectionQuery(npc, "npc:1417")).toBe(true);
    expect(matchesCollectionQuery(npc, "wagner")).toBe(true);

    const allModes = [teapot, gcg, rc];
    expect(filterModeCollections(allModes, null, "").map((item) => item.collection_id)).toEqual([
      "homeworld:9047",
      "gcg:9501",
      "role_combat:9500",
    ]);
    expect(
      filterModeCollections(allModes, "homeworld", "").map((item) => item.collection_id),
    ).toEqual(["homeworld:9047"]);
    expect(filterModeCollections(allModes, "gcg", "").map((item) => item.collection_id)).toEqual([
      "gcg:9501",
    ]);
    expect(
      filterModeCollections(allModes, "role_combat", "").map((item) => item.collection_id),
    ).toEqual(["role_combat:9500"]);
    expect(filterModeCollections(allModes, null, "950").map((item) => item.collection_id)).toEqual([
      "gcg:9501",
      "role_combat:9500",
    ]);
    expect(
      filterModeCollections(allModes, null, "", "changed").map((item) => item.collection_id),
    ).toEqual(["homeworld:9047", "gcg:9501"]);
    expect(
      filterModeCollections(allModes, null, "", "new").map((item) => item.collection_id),
    ).toEqual(["gcg:9501"]);
    expect(
      filterModeCollections(allModes, "homeworld", "", "new").map((item) => item.collection_id),
    ).toEqual([]);
  });

  it("matches quick-jump quest tags and native dialogue pool labels with deduplication", () => {
    const en = getMessages("en");
    const zh = getMessages("zh-Hans");

    expect(KNOWN_POOL_IDS).toEqual([
      "talk_type:GADGET",
      "talk_type:FREE",
      "reminder",
      "global_dialog",
      "talk_type:NARRATOR",
      "talk_type:OTHER",
    ]);
    expect(isPoolCollectionKind("talk_type")).toBe(true);
    expect(isPoolCollectionKind("global_dialog")).toBe(true);
    expect(isPoolCollectionKind("reminder")).toBe(true);
    expect(isPoolCollectionKind("quest")).toBe(false);
    expect(isPoolCollectionKind("homeworld")).toBe(false);
    expect(isPoolCollectionKind("gcg")).toBe(false);
    expect(isPoolCollectionKind("role_combat")).toBe(false);
    expect(isPoolCollectionKind("npc")).toBe(false);

    expect(matchQuickJumpTags("", en)).toEqual([]);
    expect(matchQuickJumpTags("tribal chronicles", en).map((m) => m.tag)).toContain(
      "MAINQUEST_TAG_NATLAN_TRIBAL",
    );
    expect(matchQuickJumpTags("travelers tales", en)).toEqual([]);
    expect(matchQuickJumpTags("MAINQUEST_TAG_ANECDOTE", en)).toEqual([]);
    expect(matchQuickJumpTags("伴月纪闻", zh)).toEqual([
      { tag: "MAINQUEST_TAG_FLOWERLAND", label: "伴月纪闻" },
    ]);
    expect(matchQuickJumpTags("MAINQUEST_TAG_GUIDE", zh)[0]?.tag).toBe("MAINQUEST_TAG_GUIDE");
    expect(
      matchQuickJumpTags("custom_future", en, ["MAINQUEST_TAG_CUSTOM_FUTURE"]).map((m) => m.tag),
    ).toEqual(["MAINQUEST_TAG_CUSTOM_FUTURE"]);

    expect(matchQuickJumpPools("", zh)).toEqual([]);
    expect(matchQuickJumpPools("物件对话", zh)).toEqual([
      { collectionId: "talk_type:GADGET", label: "物件对话" },
    ]);
    expect(matchQuickJumpPools("GADGET", en)[0]?.collectionId).toBe("talk_type:GADGET");
    expect(matchQuickJumpPools("交互点对话", zh)).toEqual([
      { collectionId: "talk_type:FREE", label: "交互点对话" },
    ]);
    expect(matchQuickJumpPools("FREE", en)[0]?.collectionId).toBe("talk_type:FREE");
    expect(matchQuickJumpPools("未归属旁白", zh)).toEqual([
      { collectionId: "talk_type:NARRATOR", label: "未归属旁白" },
    ]);
    expect(matchQuickJumpPools("NARRATOR", en)[0]?.collectionId).toBe("talk_type:NARRATOR");
    expect(matchQuickJumpPools("NARRATOR", en, new Set(["talk_type:NARRATOR"]))).toEqual([]);
    expect(matchQuickJumpPools("reminder", zh)).toEqual([
      { collectionId: "reminder", label: "屏幕提示语音" },
    ]);
    expect(matchQuickJumpPools("全局独立节点", zh)).toEqual([
      { collectionId: "global_dialog", label: "全局独立节点" },
    ]);
  });
});
