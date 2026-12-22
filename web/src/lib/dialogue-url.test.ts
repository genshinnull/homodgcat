import { describe, expect, it } from "vitest";

import type { CollectionDetail, DialogueLineRef } from "@/generated/types";
import {
  buildDialogueActivityUrl,
  buildDialogueChangelogUrl,
  buildDialogueChapterUrl,
  buildDialogueCollectionUrl,
  buildDialogueConversationUrl,
  buildDialogueIndexUrl,
  buildDialogueRefUrl,
  buildDialogueSeriesUrl,
  buildDialogueTagUrl,
  buildDuplicateNodeRefKeys,
  encodePathSegment,
  getCollectionDisplayTitle,
  getCollectionKindLabel,
  getKnownChapterStyleBadge,
  getParentTabForCollection,
  getPoolDescription,
  getPoolLabel,
  getQuestTagLabel,
  hasCollectionChangelogUpdates,
  matchesDialogueChangeFilter,
  resolveFullConvKey,
  resolvePoolEmptyState,
  shouldResetPoolPageOnViewSwitch,
  stripCollectionConvPrefix,
} from "@/lib/dialogue-url.ts";
import { getMessages } from "@/lib/i18n.svelte.ts";
import { buildChannelNavUrl } from "@/lib/search-url.ts";

function makeRef(overrides: Partial<DialogueLineRef>): DialogueLineRef {
  return {
    collection_id: "quest:306",
    collection_kind: "quest",
    jump_kind: "collection",
    source_kind: "talk",
    conversation_key: "quest:306/talk:30611:3061101:0",
    dialog_node_id: 3061101,
    ...overrides,
  };
}

describe("dialogue-url", () => {
  it("strips and resolves conversation key prefixes deterministically", () => {
    expect(stripCollectionConvPrefix("quest:306", "quest:306/talk:30611:3061101:0")).toBe(
      "talk:30611:3061101:0",
    );
    expect(stripCollectionConvPrefix("quest:306", "talk:30611:3061101:0")).toBe(
      "talk:30611:3061101:0",
    );
    expect(resolveFullConvKey("quest:306", "talk:30611:3061101:0")).toBe(
      "quest:306/talk:30611:3061101:0",
    );
    expect(resolveFullConvKey("quest:306", "quest:306/talk:30611:3061101:0")).toBe(
      "quest:306/talk:30611:3061101:0",
    );
    expect(resolveFullConvKey("quest:306", "  ")).toBeNull();
  });

  it("builds zero-synthetic-ID jump URLs for all dialogue_ref jump kinds", () => {
    expect(encodePathSegment("quest:306")).toBe("quest:306");
    expect(encodePathSegment("a/b?c#d")).toBe("a%2Fb%3Fc%23d");

    const simpleLine = makeRef({});
    expect(buildDialogueRefUrl(simpleLine, { locale: "CHS" })).toBe(
      "/dialogue/collections/quest:306#node-3061101",
    );

    const dupRefs: DialogueLineRef[] = [
      makeRef({
        collection_id: "activity_talk:2022",
        collection_kind: "activity_talk",
        conversation_key: "activity_talk:2022/talk:7053203:705320301:0",
        dialog_node_id: 705320302,
      }),
      makeRef({
        collection_id: "activity_talk:2022",
        collection_kind: "activity_talk",
        conversation_key: "activity_talk:2022/talk:7053208:705320302:0",
        dialog_node_id: 705320302,
      }),
    ];
    const dupKeys = buildDuplicateNodeRefKeys(dupRefs);
    expect(dupKeys.has("activity_talk:2022#705320302")).toBe(true);
    expect(
      buildDialogueRefUrl(dupRefs[1]!, {
        locale: "EN",
        secondaryLocale: "CHS",
        disambiguateConv: true,
      }),
    ).toBe(
      "/dialogue/collections/activity_talk:2022?locale=EN&secondary=1&conv=talk%3A7053208%3A705320302%3A0#node-705320302",
    );

    const subtitleRef = makeRef({
      collection_id: "quest:394",
      source_kind: "subtitle",
      dialog_node_id: null,
      conversation_key: null,
      cutscene_id: 1001,
    });
    expect(buildDialogueRefUrl(subtitleRef, { locale: "CHS", textKey: "SUB_KEY_1" })).toBe(
      "/dialogue/collections/quest:394#subtitle-1001-SUB_KEY_1",
    );

    const talkTypeRef = makeRef({
      collection_id: "talk_type:FREE",
      collection_kind: "talk_type",
      jump_kind: "conversation",
      conversation_key: "talk_type:FREE/talk:1:101:1",
      dialog_node_id: 101,
    });
    expect(buildDialogueRefUrl(talkTypeRef, { locale: "CHS", secondaryLocale: "EN" })).toBe(
      "/dialogue/conversations/talk_type:FREE/talk:1:101:1?secondary=1#node-101",
    );

    const windowRef = makeRef({
      collection_id: "reminder",
      collection_kind: "reminder",
      jump_kind: "window",
      conversation_key: "reminder/1003",
      dialog_node_id: 1003,
    });
    expect(buildDialogueRefUrl(windowRef, { locale: "EN" })).toBe(
      "/dialogue/collections/reminder?locale=EN&node=1003#node-1003",
    );
    expect(buildDialogueRefUrl(windowRef, { channel: "BETA", locale: "EN" })).toBe(
      "/dialogue/collections/reminder?channel=BETA&locale=EN&node=1003#node-1003",
    );
    expect(
      buildDialogueRefUrl(talkTypeRef, {
        channel: "BETA",
        locale: "CHS",
        secondaryLocale: "EN",
      }),
    ).toBe("/dialogue/conversations/talk_type:FREE/talk:1:101:1?channel=BETA&secondary=1#node-101");
  });

  it("serializes channel=BETA across all dialogue URL builders and omits channel for REL", () => {
    expect(buildChannelNavUrl("/dialogue", "BETA", "CHS")).toBe("/dialogue?channel=BETA");
    expect(buildChannelNavUrl("/dialogue", "BETA", "EN")).toBe("/dialogue?channel=BETA&locale=EN");
    expect(buildChannelNavUrl("/changelog/dialogue", "BETA", "EN")).toBe(
      "/changelog/dialogue?channel=BETA&locale=EN",
    );
    expect(buildChannelNavUrl("/dialogue", "BETA", "CHS", { allowBetaDialogue: false })).toBe(
      "/dialogue",
    );
    expect(buildChannelNavUrl("/dialogue", "BETA", "EN", { allowBetaDialogue: false })).toBe(
      "/dialogue?locale=EN",
    );
    expect(
      buildChannelNavUrl("/changelog/dialogue", "BETA", "EN", { allowBetaDialogue: false }),
    ).toBe("/changelog/dialogue?locale=EN");

    expect(
      buildDialogueIndexUrl({
        tab: "quests",
        locale: "EN",
        quest_family: "WQ",
      }),
    ).toBe("/dialogue?locale=EN&tab=quests&family=WQ");
    expect(
      buildDialogueIndexUrl({
        channel: "BETA",
        tab: "quests",
        locale: "EN",
        quest_family: "WQ",
      }),
    ).toBe("/dialogue?channel=BETA&locale=EN&tab=quests&family=WQ");
    expect(buildDialogueIndexUrl({ channel: "REL", tab: "tags", locale: "CHS" })).toBe(
      "/dialogue?tab=tags",
    );
    expect(buildDialogueIndexUrl({ tab: "chapters", change: "all" })).toBe("/dialogue");
    expect(buildDialogueIndexUrl({ tab: "chapters", change: "changed" })).toBe(
      "/dialogue?change=changed",
    );
    expect(
      buildDialogueIndexUrl({
        channel: "BETA",
        tab: "quests",
        locale: "EN",
        change: "new",
        page: 2,
      }),
    ).toBe("/dialogue?channel=BETA&locale=EN&tab=quests&change=new&page=2");
    expect(buildDialogueIndexUrl({ tab: "pools", change: "changed" })).toBe(
      "/dialogue?tab=pools&change=changed",
    );
    expect(buildDialogueIndexUrl({ tab: "modes" })).toBe("/dialogue?tab=modes");
    expect(buildDialogueIndexUrl({ tab: "modes", sub: null })).toBe("/dialogue?tab=modes");
    expect(buildDialogueIndexUrl({ tab: "modes", sub: "homeworld" })).toBe(
      "/dialogue?tab=modes&sub=homeworld",
    );
    expect(buildDialogueIndexUrl({ tab: "modes", sub: "gcg" })).toBe("/dialogue?tab=modes&sub=gcg");
    expect(buildDialogueIndexUrl({ tab: "modes", sub: "role_combat", locale: "EN" })).toBe(
      "/dialogue?locale=EN&tab=modes&sub=role_combat",
    );
    expect(buildDialogueIndexUrl({ tab: "npc" })).toBe("/dialogue?tab=npc");
    expect(buildDialogueIndexUrl({ tab: "npc", page: 2 })).toBe("/dialogue?tab=npc&page=2");
    expect(buildDialogueIndexUrl({ tab: "npc", sub: "homeworld" })).toBe("/dialogue?tab=npc");
    expect(buildDialogueIndexUrl({ tab: "chapters", sub: "gcg" })).toBe("/dialogue");

    expect(buildDialogueChapterUrl(10280, "CHS", "REL")).toBe("/dialogue/chapters/10280");
    expect(buildDialogueChapterUrl(10280, "EN", "BETA")).toBe(
      "/dialogue/chapters/10280?channel=BETA&locale=EN",
    );
    expect(buildDialogueSeriesUrl(77259, "CHS", "REL")).toBe("/dialogue/series/77259");
    expect(buildDialogueSeriesUrl(40258, "EN", "BETA")).toBe(
      "/dialogue/series/40258?channel=BETA&locale=EN",
    );
    expect(buildDialogueIndexUrl({ tab: "quests", quests_view: "series" })).toBe(
      "/dialogue?tab=quests&view=series",
    );
    expect(
      buildDialogueIndexUrl({ tab: "quests", quests_view: "series", page: 2, limit: 25 }),
    ).toBe("/dialogue?tab=quests&view=series");
    expect(
      buildDialogueIndexUrl({ tab: "quests", quests_view: "quests", page: 2, limit: 25 }),
    ).toBe("/dialogue?tab=quests&page=2&limit=25");
    expect(buildDialogueIndexUrl({ tab: "quests", quests_view: "quests" })).toBe(
      "/dialogue?tab=quests",
    );
    expect(buildDialogueIndexUrl({ tab: "chapters", quests_view: "series" })).toBe("/dialogue");
    expect(buildDialogueActivityUrl(2022, "CHS", "BETA")).toBe(
      "/dialogue/activities/2022?channel=BETA",
    );
    expect(buildDialogueTagUrl("MAINQUEST_TAG_GUIDE", "EN", "BETA")).toBe(
      "/dialogue/tags/MAINQUEST_TAG_GUIDE?channel=BETA&locale=EN",
    );

    expect(buildDialogueCollectionUrl("quest:77017", { changes: true, speaker: "派蒙" })).toBe(
      "/dialogue/collections/quest:77017?changes=1&speaker=%E6%B4%BE%E8%92%99",
    );
    expect(
      buildDialogueCollectionUrl("quest:40260", {
        channel: "BETA",
        cue: "VO_hero/heroine",
      }),
    ).toBe("/dialogue/collections/quest:40260?channel=BETA&cue=VO_hero%2Fheroine");
    expect(
      buildDialogueCollectionUrl("quest:77017", {
        channel: "BETA",
        locale: "EN",
        changes: true,
      }),
    ).toBe("/dialogue/collections/quest:77017?channel=BETA&locale=EN&changes=1");
    expect(
      buildDialogueCollectionUrl("talk_type:FREE", {
        channel: "BETA",
        view: "conversations",
      }),
    ).toBe("/dialogue/collections/talk_type:FREE?channel=BETA");
    expect(
      buildDialogueCollectionUrl("talk_type:FREE", {
        channel: "BETA",
        locale: "EN",
        secondaryLocale: "CHS",
        view: "redacted",
        page: 2,
        limit: 25,
      }),
    ).toBe(
      "/dialogue/collections/talk_type:FREE?channel=BETA&locale=EN&secondary=1&view=redacted&page=2&limit=25",
    );
    expect(
      buildDialogueConversationUrl("global_dialog/1000", { locale: "EN", hash: "node-1000" }),
    ).toBe("/dialogue/conversations/global_dialog/1000?locale=EN#node-1000");
    expect(
      buildDialogueConversationUrl("global_dialog/1000", {
        channel: "BETA",
        locale: "CHS",
        hash: "node-1000",
      }),
    ).toBe("/dialogue/conversations/global_dialog/1000?channel=BETA#node-1000");
    expect(buildDialogueChangelogUrl({})).toBe("/changelog/dialogue");
    expect(
      buildDialogueChangelogUrl({
        channel: "REL",
        locale: "CHS",
        view: "collections",
        kind: null,
        quest_family: null,
        quest_tag: null,
      }),
    ).toBe("/changelog/dialogue");
    expect(
      buildDialogueChangelogUrl({
        view: "speakers",
        kind: "anecdote",
        quest_family: "AQ",
        quest_tag: "MAINQUEST_TAG_GUIDE",
      }),
    ).toBe("/changelog/dialogue?view=speakers&kind=anecdote");
    expect(
      buildDialogueChangelogUrl({
        channel: "BETA",
        kind: "quest",
        quest_tag: "MAINQUEST_TAG_SNEZ_QUEEN",
      }),
    ).toBe("/changelog/dialogue?channel=BETA&kind=quest&tag=MAINQUEST_TAG_SNEZ_QUEEN");
    expect(
      buildDialogueChangelogUrl({
        channel: "BETA",
        view: "redacted_voice",
        quest_family: "EQ",
      }),
    ).toBe("/changelog/dialogue?channel=BETA&view=redacted_voice&family=EQ");
  });

  it("matches inclusive changed and subset new directory change filters", () => {
    expect(matchesDialogueChangeFilter("new", "all")).toBe(true);
    expect(matchesDialogueChangeFilter("changed", "all")).toBe(true);
    expect(matchesDialogueChangeFilter(null, "all")).toBe(true);
    expect(matchesDialogueChangeFilter(undefined, "all")).toBe(true);

    expect(matchesDialogueChangeFilter("new", "changed")).toBe(true);
    expect(matchesDialogueChangeFilter("changed", "changed")).toBe(true);
    expect(matchesDialogueChangeFilter(null, "changed")).toBe(false);
    expect(matchesDialogueChangeFilter(undefined, "changed")).toBe(false);

    expect(matchesDialogueChangeFilter("new", "new")).toBe(true);
    expect(matchesDialogueChangeFilter("changed", "new")).toBe(false);
    expect(matchesDialogueChangeFilter(null, "new")).toBe(false);
    expect(matchesDialogueChangeFilter(undefined, "new")).toBe(false);
  });

  it("detects bilingual secondary-only and pool changelog updates when requested", () => {
    const detail: CollectionDetail = {
      locale: "CHS",
      collection: { collection_id: "quest:7015", kind: "quest" },
      is_bounded: true,
      is_new_in_changelog: false,
      changelog_new_line_count: 0,
      changelog_modified_line_count: 0,
      secondary_changelog_modified_line_count: 3,
    };
    expect(hasCollectionChangelogUpdates(detail, false)).toBe(false);
    expect(hasCollectionChangelogUpdates(detail, true)).toBe(true);

    const secondaryAddedOnly: CollectionDetail = {
      locale: "CHS",
      collection: { collection_id: "quest:79080", kind: "quest" },
      is_bounded: true,
      is_new_in_changelog: false,
      changelog_new_line_count: 0,
      changelog_modified_line_count: 0,
      secondary_changelog_new_line_count: 6,
      secondary_changelog_modified_line_count: 0,
    };
    expect(hasCollectionChangelogUpdates(secondaryAddedOnly, false)).toBe(false);
    expect(hasCollectionChangelogUpdates(secondaryAddedOnly, true)).toBe(true);

    const updatedPool: CollectionDetail = {
      locale: "CHS",
      collection: { collection_id: "talk_type:FREE", kind: "talk_type" },
      is_bounded: false,
      is_new_in_changelog: false,
      changelog_new_line_count: 12,
      changelog_modified_line_count: 0,
    };
    expect(hasCollectionChangelogUpdates(updatedPool, false)).toBe(true);
  });

  it("resets unbounded pool page on locale or secondary switch only in paginated changes mode", () => {
    expect(shouldResetPoolPageOnViewSwitch(false, true, null)).toBe(true);
    expect(shouldResetPoolPageOnViewSwitch(false, true, 12345)).toBe(false);
    expect(shouldResetPoolPageOnViewSwitch(false, false, null)).toBe(false);
    expect(shouldResetPoolPageOnViewSwitch(true, true, null)).toBe(false);
  });

  it("distinguishes out-of-range pool pages from true zero-change and empty pools", () => {
    expect(
      resolvePoolEmptyState({
        visibleConversations: 0,
        poolPage: { total_conversations: 180, changes_only: true },
        hasPoolWindow: false,
        changes: true,
        page: 10,
      }),
    ).toBe("out_of_range");
    expect(
      resolvePoolEmptyState({
        visibleConversations: 0,
        poolPage: { total_conversations: 180, changes_only: false },
        hasPoolWindow: false,
        changes: false,
        page: 10,
      }),
    ).toBe("out_of_range");
    expect(
      resolvePoolEmptyState({
        visibleConversations: 0,
        poolPage: { total_conversations: 0, changes_only: true },
        hasPoolWindow: false,
        changes: true,
        page: 1,
      }),
    ).toBe("no_changes");
    expect(
      resolvePoolEmptyState({
        visibleConversations: 0,
        poolPage: { total_conversations: 0, changes_only: true },
        hasPoolWindow: false,
        changes: true,
        page: 10,
      }),
    ).toBe("no_changes");
    expect(
      resolvePoolEmptyState({
        visibleConversations: 0,
        poolPage: { total_conversations: 0, changes_only: false },
        hasPoolWindow: false,
        changes: false,
        page: 1,
      }),
    ).toBe("empty");
    expect(
      resolvePoolEmptyState({
        visibleConversations: 3,
        poolPage: { total_conversations: 180, changes_only: true },
        hasPoolWindow: false,
        changes: true,
        page: 1,
      }),
    ).toBe("non_empty");
  });

  it("resolves verified bilingual terminology with raw-ID fallback for unknown tags", () => {
    const zh = getMessages("zh-Hans");
    const en = getMessages("en");
    expect(zh.dialogue.tabs.anecdotes).toBe("逸闻");
    expect(en.dialogue.tabs.anecdotes).toBe("Travelers' Tales");
    expect(zh.dialogue.tabs.modes).toBe("常驻玩法");
    expect(zh.dialogue.tabs.npc).toBe("NPC");
    expect(en.dialogue.tabs.npc).toBe("NPC");
    expect(zh.dialogue.tabs.pools).toBe("对话池");
    expect(en.dialogue.tabs.pools).toBe("Dialogue Pools");
    expect(zh.dialogue.omniboxPoolsGroup).toBe("对话池");
    expect(en.dialogue.omniboxPoolsGroup).toBe("Dialogue Pools");
    expect(Object.keys(zh.dialogue.tabs)).toEqual([
      "chapters",
      "quests",
      "tags",
      "events",
      "anecdotes",
      "modes",
      "npc",
      "pools",
    ]);
    expect(getCollectionKindLabel("homeworld", zh)).toBe("尘歌壶");
    expect(getCollectionKindLabel("gcg", zh)).toBe("七圣召唤");
    expect(getCollectionKindLabel("role_combat", zh)).toBe("幻想真境剧诗");
    expect(getCollectionKindLabel("npc", zh)).toBe("大世界 NPC");
    expect(getQuestTagLabel("MAINQUEST_TAG_FLOWERLAND", zh)).toBe("伴月纪闻");
    expect(getQuestTagLabel("MAINQUEST_TAG_FLOWERLAND", en)).toBe("Selenic Chronicles");
    expect(getQuestTagLabel("MAINQUEST_TAG_FUTURE_UNKNOWN", zh)).toBe(
      "MAINQUEST_TAG_FUTURE_UNKNOWN",
    );
    expect(getPoolLabel("talk_type:GADGET", zh)).toBe("物件对话");
    expect(getPoolLabel("talk_type:GADGET", en)).toBe("Gadget Talks");
    expect(getPoolDescription("talk_type:GADGET", zh)).toBe("BinOutput/Talk/GadgetGroup");
    expect(getPoolDescription("talk_type:GADGET", en)).toBe("BinOutput/Talk/GadgetGroup");
    expect(getPoolLabel("talk_type:FREE", zh)).toBe("交互点对话");
    expect(getPoolLabel("talk_type:FREE", en)).toBe("World Trigger Talks");
    expect(getPoolDescription("talk_type:FREE", zh)).toBe("BinOutput/Talk/NpcGroup");
    expect(getPoolDescription("talk_type:FREE", en)).toBe("BinOutput/Talk/NpcGroup");
    expect(getPoolLabel("reminder", zh)).toBe("屏幕提示语音");
    expect(getPoolLabel("reminder", en)).toBe("Screen Reminders");
    expect(getPoolDescription("reminder", zh)).toBe("ExcelBinOutput/ReminderExcelConfigData");
    expect(getPoolLabel("global_dialog", zh)).toBe("全局独立节点");
    expect(getPoolLabel("global_dialog", en)).toBe("Global Dialog Nodes");
    expect(getPoolDescription("global_dialog", zh)).toBe("BinOutput/Talk/Quest/GlobalDialog.json");
    expect(getPoolLabel("talk_type:NARRATOR", zh)).toBe("未归属旁白");
    expect(getPoolLabel("talk_type:NARRATOR", en)).toBe("Unlinked Narrator");
    expect(getPoolDescription("talk_type:NARRATOR", zh)).toBe("BinOutput/Talk/FreeGroup");
    expect(getPoolLabel("talk_type:OTHER", zh)).toBe("其他对话");
    expect(getPoolLabel("talk_type:OTHER", en)).toBe("Other Talks");
    expect(getPoolDescription("talk_type:OTHER", zh)).toBe("BinOutput/Talk");
    expect(getPoolDescription("talk_type:UNKNOWN", zh)).toBeNull();
    for (const desc of Object.values(zh.dialogue.pools.descriptions)) {
      expect(desc.toLowerCase()).not.toContain("invisiable");
    }
    expect(zh.dialogue.reader.unattachedConversations).toBe("步骤外对话");
    expect(en.dialogue.reader.unattachedConversations).toBe("Outside Quest Steps");
    expect(zh.dialogue.reader.unattachedSubtitles).toBe("步骤外过场字幕");
    expect(en.dialogue.reader.unattachedSubtitles).toBe("Outside-Step Cutscene Subtitles");
    expect(zh.dialogue.redacted.unattachedRedactedHeading).toBe("步骤外隐藏对话");
    expect(en.dialogue.redacted.unattachedRedactedHeading).toBe("Outside-Step Redacted Talks");
    expect(getKnownChapterStyleBadge("CHAPTER_STYLE_TYPE_AQ", zh)).toBeNull();
    expect(getKnownChapterStyleBadge("CHAPTER_STYLE_TYPE_PERSONALLINE", zh)).toBe("传说任务");
    expect(getKnownChapterStyleBadge("CHAPTER_STYLE_TYPE_TRIBAL", en)).toBe("Tribal Chronicles");
    expect(getCollectionDisplayTitle({ collection_id: "quest:999", kind: "quest" }, en)).toBe(
      "Untitled (quest:999)",
    );
    expect(
      getCollectionDisplayTitle({ collection_id: "quest:999", kind: "quest", title: "  " }, zh),
    ).toBe("无标题（quest:999）");
    expect(
      getCollectionDisplayTitle(
        { collection_id: "quest:306", kind: "quest", title: "  A New Star Approaches  " },
        en,
      ),
    ).toBe("A New Star Approaches");
    expect(
      getCollectionDisplayTitle({ collection_id: "talk_type:NARRATOR", kind: "talk_type" }, zh),
    ).toBe("未归属旁白");
  });

  it("maps every collection kind to its exact parent browse tab and sub-switcher", () => {
    expect(getParentTabForCollection("quest:306", "quest")).toEqual({ tab: "quests", sub: null });
    expect(getParentTabForCollection("anecdote:101", "anecdote")).toEqual({
      tab: "anecdotes",
      sub: null,
    });
    expect(getParentTabForCollection("activity_talk:2045", "activity_talk")).toEqual({
      tab: "events",
      sub: null,
    });
    expect(getParentTabForCollection("homeworld:9047", "homeworld")).toEqual({
      tab: "modes",
      sub: "homeworld",
    });
    expect(getParentTabForCollection("gcg:9501", "gcg")).toEqual({
      tab: "modes",
      sub: "gcg",
    });
    expect(getParentTabForCollection("role_combat:9500", "role_combat")).toEqual({
      tab: "modes",
      sub: "role_combat",
    });
    expect(getParentTabForCollection("npc:1417", "npc")).toEqual({
      tab: "npc",
      sub: null,
    });
    expect(getParentTabForCollection("talk_type:GADGET", "talk_type")).toEqual({
      tab: "pools",
      sub: null,
    });
    expect(getParentTabForCollection("talk_type:NARRATOR", "talk_type")).toEqual({
      tab: "pools",
      sub: null,
    });
    expect(getParentTabForCollection("global_dialog", "global_dialog")).toEqual({
      tab: "pools",
      sub: null,
    });
    expect(getParentTabForCollection("reminder", "reminder")).toEqual({
      tab: "pools",
      sub: null,
    });

    const homeworldParent = getParentTabForCollection("homeworld:9047", "homeworld");
    expect(buildDialogueIndexUrl({ tab: homeworldParent.tab, sub: homeworldParent.sub })).toBe(
      "/dialogue?tab=modes&sub=homeworld",
    );
    const gcgParent = getParentTabForCollection("gcg:9501", "gcg");
    expect(buildDialogueIndexUrl({ tab: gcgParent.tab, sub: gcgParent.sub })).toBe(
      "/dialogue?tab=modes&sub=gcg",
    );
    const npcParent = getParentTabForCollection("npc:1417", "npc");
    expect(buildDialogueIndexUrl({ tab: npcParent.tab, sub: npcParent.sub })).toBe(
      "/dialogue?tab=npc",
    );
    const poolParent = getParentTabForCollection("reminder", "reminder");
    expect(buildDialogueIndexUrl({ tab: poolParent.tab, sub: poolParent.sub })).toBe(
      "/dialogue?tab=pools",
    );
  });
});
