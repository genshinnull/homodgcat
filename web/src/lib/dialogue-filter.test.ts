import { expect, it } from "vitest";

import * as df from "@/lib/dialogue-filter.ts";
import { loadMessages } from "@/lib/i18n.svelte.ts";
import { is, no, ok, rows, same } from "@/test-helpers.ts";

const c = <T>(fn: (x: T, q: string) => boolean, item: T, hits: string, misses = "") => {
  for (const q of hits ? hits.split("|") : []) ok(fn(item, q), `hit:${q}`);
  for (const q of misses ? misses.split("|") : []) no(fn(item, q), `miss:${q}`);
};

it("normalizes case, fullwidth NFKC characters, diacritics, and punctuation", () => {
  is(df.MAX_AUTOCOMPLETE_QUERY_CHARS, 128);
  const norm = ["  ＡＢＣ１２３  ", "Lépine-Pauline", "Act Ⅳ"].map(df.normalizeFilterText);
  same(norm, ["abc123", "lepine-pauline", "act iv"]);
  const spec =
    "Travelers' Tales|travelers tales|1;Travelers’ Tales|travelers tales|1;Khaenri'ah|khaenriah|1;Lépine-Pauline|lepine pauline|1;Lépine-Pauline|lepinepauline|1;Mérope|MEROPE|1;「虚空鼓动，劫火高扬」|虚空鼓动劫火高扬|1;「虚空鼓动，劫火高扬」|虚空鼓动 劫火高扬|1;Act IV: A Twilight|act ⅳ a twilight|1;Act IV: A Twilight|vat|0;Chapter I|!!!|0;Wait... what?!|?!|1;Chapter I|   |1";
  for (const row of rows(spec)) {
    const [f = "", q = "", flag] = row.split("|");
    is(df.matchesNormalizedFields([f], q), flag === "1", row);
  }
});

it("matches chapters, series, activities, anecdotes, tagged quests, and change counts", () => {
  const ch = (s: string, qts: string[], sids: number[] = []) => {
    const [id, num = "", title = "", image_title = ""] = s.split("|");
    return { chapter_id: +id!, num, title, image_title, quest_titles: qts, series_ids: sids };
  };
  const s10 = "10|Chapter IV: Act V|Masquerade of the Guilty|Fontaine";
  const ch10 = ch(s10, ["Deluge of Wrathful Waters", "Finale"], [4010]);
  const s100 = "100|Prologue: Act I|The Outlander Who Caught the Wind|Mondstadt";
  const ch100 = ch(s100, ["Wind-Riding Knight"]);
  const h10 =
    "chapter:10|CHAPTER: 10|ｃｈａｐｔｅｒ：１０|chapter iv act v masquerade|fontaine|wrathful waters|series:4010";
  c(df.matchesChapterQuery, ch10, h10, "activity:10|natlan");
  c(df.matchesChapterQuery, ch100, "10", "chapter:10|series:4010");
  const qs = ["宫廷女仆的自我修养·其一", "宫廷女仆的自我修养·其二"];
  const ser = { series_id: 77259, title: "宫廷女仆的自我修养", quest_titles: qs };
  const sH = "series:77259|SERIES：77259|77259|其二";
  c(df.matchesQuestSeriesQuery, ser, sH, "chapter:77259|蒙德");
  const act = { activity_id: 2001, title: "Roses and Muskets" };
  const act2 = { activity_id: 20010, title: "Summertide Scales and Tales" };
  const aH = "activity:2001|ACTIVITY：2001|2001|muskets";
  c(df.matchesActivityQuery, act, aH, "chapter:2001|lantern");
  no(df.matchesActivityQuery(act2, "activity:2001"));
  const an = { collection_id: "anecdote:123", source_id: 123, title: "Kazuha: Autumn Breeze" };
  const an2 = { collection_id: "anecdote:1234", source_id: 1234, title: "Zhongli: Tea Time" };
  const nH = "anecdote:123|ANECDOTE: 123|123|kazuha autumn";
  c(df.matchesAnecdoteQuery, an, nH, "quest:123|zhongli");
  no(df.matchesAnecdoteQuery(an2, "anecdote:123"));
  const tq = (s: string) => {
    const [id, title = "", chapter_num = "", chapter_title = ""] = s.split("|");
    return { quest_id: +id!, collection_id: `quest:${id}`, title, chapter_num, chapter_title };
  };
  const q1 = tq("1001|A New Star Approaches|Chapter I: Act III|Liyue Finale");
  const q2 = tq("10012|Another Quest|Chapter II|Inazuma");
  const prep = df.prepareFilterQuery("quest:1001");
  same([df.matchesTagQuestQuery(q1, prep), df.matchesTagQuestQuery(q2, prep)], [true, false]);
  c(df.matchesTagQuestQuery, q1, "QUEST：1001|1001|chapter i act iii|liyue finale", "inazuma");
  const rN = { changelog_status: "new" as const };
  const rC = { changelog_status: "changed" as const };
  same(df.countDialogueChanges([rN, rC, { changelog_status: null }, {}]), { changed: 2, new: 1 });
  same(df.countDialogueChanges([]), { changed: 0, new: 0 });
});

it("matches mode/npc collections, filters mode sub-categories, and matches quick-jump tags/pools", async () => {
  type MK = "homeworld" | "gcg" | "role_combat" | "npc";
  const mc = <K extends MK>(
    kind: K,
    sid: number,
    title: string,
    cs: "changed" | "new" | null = null,
  ) =>
    Object.assign({
      collection_id: `${kind}:${sid}`,
      kind,
      source_id: sid,
      title,
      changelog_status: cs,
    });
  const teapot = mc("homeworld", 9047, "Kaedehara Kazuha", "changed");
  const gcg = mc("gcg", 9501, "Prince", "new");
  const rc = mc("role_combat", 9500, "Wolfy");
  const npc = mc("npc", 1417, "Wagner");
  c(df.matchesCollectionQuery, teapot, "homeworld:9047|9047|kazuha", "gcg:9047");
  ok(df.matchesCollectionQuery(gcg, "gcg:9501"));
  ok(df.matchesCollectionQuery(rc, "role_combat:9500"));
  c(df.matchesCollectionQuery, npc, "npc:1417|wagner");
  const modes = [teapot, gcg, rc];
  type Sub = "homeworld" | "gcg" | "role_combat" | null;
  type Ch = "changed" | "new" | undefined;
  const mRows =
    "|||homeworld:9047 gcg:9501 role_combat:9500;homeworld|||homeworld:9047;gcg|||gcg:9501;role_combat|||role_combat:9500;|950||gcg:9501 role_combat:9500;||changed|homeworld:9047 gcg:9501;||new|gcg:9501;homeworld||new|";
  for (const row of rows(mRows)) {
    const [sub = "", q = "", ch = "", exp = ""] = row.split("|");
    const got = df.filterModeCollections(modes, (sub || null) as Sub, q, (ch || undefined) as Ch);
    is(got.map((i) => i.collection_id).join(" "), exp);
  }
  const [en, zh] = await Promise.all([loadMessages("en"), loadMessages("zh-Hans")]);
  const pools =
    "talk_type:GADGET talk_type:FREE reminder global_dialog talk_type:NARRATOR talk_type:OTHER";
  is(df.KNOWN_POOL_IDS.join(" "), pools);
  ok((["talk_type", "global_dialog", "reminder"] as const).every(df.isPoolCollectionKind));
  const nonPool = ["quest", "homeworld", "gcg", "role_combat", "npc"] as const;
  no(nonPool.some(df.isPoolCollectionKind));
  for (const q of ["", "travelers tales", "MAINQUEST_TAG_ANECDOTE"])
    same(df.matchQuickJumpTags(q, en), []);
  const nat = df.matchQuickJumpTags("tribal chronicles", en);
  expect(nat.map((m) => m.tag)).toContain("MAINQUEST_TAG_NATLAN_TRIBAL");
  const fl = df.matchQuickJumpTags("伴月纪闻", zh);
  same(fl, [{ tag: "MAINQUEST_TAG_FLOWERLAND", label: "伴月纪闻" }]);
  is(df.matchQuickJumpTags("MAINQUEST_TAG_GUIDE", zh)[0]?.tag, "MAINQUEST_TAG_GUIDE");
  const cust = df.matchQuickJumpTags("custom_future", en, ["MAINQUEST_TAG_CUSTOM_FUTURE"]);
  expect(cust.map((m) => m.tag)).toEqual(["MAINQUEST_TAG_CUSTOM_FUTURE"]);
  same(df.matchQuickJumpPools("", zh), []);
  same(df.matchQuickJumpPools("NARRATOR", en, new Set(["talk_type:NARRATOR"])), []);
  const pRows =
    "物件对话|talk_type:GADGET|物件对话;交互点对话|talk_type:FREE|交互点对话;未归属旁白|talk_type:NARRATOR|未归属旁白;reminder|reminder|屏幕提示语音;全局独立节点|global_dialog|全局独立节点";
  for (const row of rows(pRows)) {
    const [q = "", collectionId = "", label = ""] = row.split("|");
    same(df.matchQuickJumpPools(q, zh), [{ collectionId, label }]);
  }
  const enIds = ["GADGET", "FREE", "NARRATOR"].map(
    (q) => df.matchQuickJumpPools(q, en)[0]?.collectionId,
  );
  same(enIds, ["talk_type:GADGET", "talk_type:FREE", "talk_type:NARRATOR"]);
  const idx = df.createNormalizedSearchIndex<{ id: number; title: string }>(
    (it) => [it.title],
    (it, q) => q.digitsOnly === String(it.id),
  );
  const rowsData = [
    { id: 10, title: "Lépine-Pauline" },
    { id: 20, title: "「虚空鼓动」" },
  ];
  same(
    idx.filter(rowsData, "lepine pauline").map((x) => x.id),
    [10],
  );
  same(
    idx.filter(rowsData, "20").map((x) => x.id),
    [20],
  );
  same(
    idx.filter(rowsData, "   ").map((x) => x.id),
    [10, 20],
  );
});
