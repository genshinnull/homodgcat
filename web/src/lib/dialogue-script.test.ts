import { describe, expect, it } from "vitest";

import type {
  CollectionSpeakerBreakdown,
  ConversationView,
  DialogueChangelogEntry,
  DialogueLineView,
  QuestCollectionContent,
  SubquestView,
  SubtitleView,
} from "@/generated/types";
import {
  assignSpeakerColors,
  assignVoiceCueColors,
  buildMinimapModel,
  buildRedactedMinimapModel,
  buildSpeakerSparklines,
  coalesceQuestSubquests,
  computeSpeakerVoicedBarPercents,
  extractNodeVoiceCues,
  findNarratorDividerNodeIds,
  flattenBoundedScript,
  flattenRedactedScript,
  formatVoiceCueLabel,
  getRedactedMetadataCast,
  getRedactedTalkVoiceCues,
  groupChangelogEntries,
  groupConversationLines,
  hasConversationMetaStrip,
  interleaveSubquestContent,
  matchesSpeakerQuery,
  mergeEntrySpeakerChips,
  NEUTRAL_MINIMAP_BAND_COLOR,
  orderVoiceRefs,
  parseVoiceCueToken,
  prepareConversationLines,
  redactedTalkMatchesAnyVoiceCue,
  redactedTalkMatchesVoiceCue,
  resolvePoolSpeakerChangelogFilter,
  resolveVoiceCueParam,
  shouldAutoExpandRedactedTalk,
  shouldInitiallyExpandRedactedTalk,
  splitVoicePath,
  voiceCueKey,
} from "@/lib/dialogue-script.ts";

function makeLine(overrides: Partial<DialogueLineView>): DialogueLineView {
  return {
    conversation_key: "quest:1/talk:1:100:0",
    collection_id: "quest:1",
    seq_idx: 0,
    dialog_node_id: 100,
    text_key: "100",
    text: "Hello",
    speaker_name: "赫塔",
    override_speaker_name: null,
    title_speaker_name: null,
    is_choice: false,
    branch_depth: 0,
    back_edge_ids: [],
    ...overrides,
  };
}

describe("dialogue-script", () => {
  it("groups consecutive lines strictly by full 3-signal speaker tuple and flow boundaries", () => {
    const lines: DialogueLineView[] = [
      makeLine({ seq_idx: 0, dialog_node_id: 1, override_speaker_name: "似乎更为平静的赫塔" }),
      makeLine({ seq_idx: 1, dialog_node_id: 2, override_speaker_name: "似乎更为平静的赫塔" }),
      makeLine({ seq_idx: 2, dialog_node_id: 3, override_speaker_name: "更为平静的赫塔" }),
      makeLine({
        seq_idx: 3,
        dialog_node_id: 4,
        override_speaker_name: "更为平静的赫塔",
        title_speaker_name: "骑士团后勤",
      }),
      makeLine({
        seq_idx: 4,
        dialog_node_id: 5,
        override_speaker_name: "更为平静的赫塔",
        title_speaker_name: "骑士团后勤",
        is_choice: true,
      }),
      makeLine({
        seq_idx: 5,
        dialog_node_id: 6,
        override_speaker_name: "更为平静的赫塔",
        title_speaker_name: "骑士团后勤",
        branch_depth: 1,
      }),
      makeLine({
        seq_idx: 6,
        dialog_node_id: 7,
        override_speaker_name: "更为平静的赫塔",
        title_speaker_name: "骑士团后勤",
        branch_depth: 1,
        back_edge_ids: [1],
      }),
      makeLine({
        seq_idx: 7,
        dialog_node_id: 8,
        override_speaker_name: "更为平静的赫塔",
        title_speaker_name: "骑士团后勤",
        branch_depth: 1,
      }),
    ];

    const groups = groupConversationLines(lines, false);
    expect(groups.map((g) => g.lines.map((l) => l.dialog_node_id))).toEqual([
      [1, 2],
      [3],
      [4],
      [5],
      [6, 7],
      [8],
    ]);

    const bilingualLines: DialogueLineView[] = [
      makeLine({
        seq_idx: 0,
        dialog_node_id: 10,
        secondary: { speaker_name: "Hertha", override_speaker_name: "Calmer Hertha", text: "A" },
      }),
      makeLine({
        seq_idx: 1,
        dialog_node_id: 11,
        secondary: {
          speaker_name: "Hertha",
          override_speaker_name: "Even Calmer Hertha",
          text: "B",
        },
      }),
    ];
    expect(groupConversationLines(bilingualLines, false)).toHaveLength(1);
    expect(groupConversationLines(bilingualLines, true)).toHaveLength(2);
  });

  it("pairs single-parent exit choices inline and attaches hints for shared exit sinks", () => {
    const staircase: DialogueLineView[] = [
      makeLine({ seq_idx: 0, dialog_node_id: 1, text: "留言一", next_dialog_ids: [2, 3] }),
      makeLine({
        seq_idx: 1,
        dialog_node_id: 2,
        text: "继续阅读…",
        is_choice: true,
        branch_depth: 0,
        next_dialog_ids: [4],
      }),
      makeLine({ seq_idx: 2, dialog_node_id: 4, text: "留言二", next_dialog_ids: [5, 6] }),
      makeLine({
        seq_idx: 3,
        dialog_node_id: 5,
        text: "继续阅读…",
        is_choice: true,
        branch_depth: 0,
        next_dialog_ids: [7],
      }),
      makeLine({ seq_idx: 4, dialog_node_id: 7, text: "留言三", next_dialog_ids: [] }),
      makeLine({
        seq_idx: 5,
        dialog_node_id: 6,
        text: "离开",
        is_choice: true,
        branch_depth: 1,
        next_dialog_ids: [],
      }),
      makeLine({
        seq_idx: 6,
        dialog_node_id: 3,
        text: "离开",
        is_choice: true,
        branch_depth: 1,
        next_dialog_ids: [],
      }),
    ];
    const preparedStaircase = prepareConversationLines(staircase);
    expect(preparedStaircase.map((p) => p.line.dialog_node_id)).toEqual([1, 2, 3, 4, 5, 6, 7]);
    expect(preparedStaircase.map((p) => p.isPairedExit)).toEqual([
      false,
      false,
      true,
      false,
      false,
      true,
      false,
    ]);
    expect(preparedStaircase.every((p) => p.displayDepth === 0)).toBe(true);

    const sharedSink: DialogueLineView[] = [
      makeLine({ seq_idx: 0, dialog_node_id: 10, text: "公告一", next_dialog_ids: [11, 99] }),
      makeLine({
        seq_idx: 1,
        dialog_node_id: 11,
        text: "继续阅读…",
        is_choice: true,
        branch_depth: 0,
        next_dialog_ids: [12],
      }),
      makeLine({ seq_idx: 2, dialog_node_id: 12, text: "公告二", next_dialog_ids: [13, 99] }),
      makeLine({
        seq_idx: 3,
        dialog_node_id: 13,
        text: "继续阅读…",
        is_choice: true,
        branch_depth: 0,
        next_dialog_ids: [14],
      }),
      makeLine({ seq_idx: 4, dialog_node_id: 14, text: "公告三", next_dialog_ids: [] }),
      makeLine({
        seq_idx: 5,
        dialog_node_id: 99,
        text: "离开",
        secondary: { text: "Leave" },
        is_choice: true,
        branch_depth: 0,
        next_dialog_ids: [],
      }),
    ];
    const preparedShared = prepareConversationLines(sharedSink);
    expect(preparedShared.map((p) => p.line.dialog_node_id)).toEqual([10, 11, 12, 13, 14, 99]);
    expect(preparedShared[1]!.exitHints).toEqual([
      { targetNodeId: 99, text: "离开", secondaryText: "Leave" },
    ]);
    expect(preparedShared[3]!.exitHints).toEqual([
      { targetNodeId: 99, text: "离开", secondaryText: "Leave" },
    ]);

    const dupSharedSink: DialogueLineView[] = [
      makeLine({ seq_idx: 0, dialog_node_id: 201, is_choice: true, next_dialog_ids: [203, 204] }),
      makeLine({ seq_idx: 1, dialog_node_id: 202, is_choice: true, next_dialog_ids: [203, 204] }),
      makeLine({ seq_idx: 2, dialog_node_id: 203, is_choice: true, next_dialog_ids: [205] }),
      makeLine({
        seq_idx: 3,
        dialog_node_id: 204,
        text: "就这个动作吧。",
        is_choice: true,
        next_dialog_ids: [],
      }),
      makeLine({ seq_idx: 4, dialog_node_id: 205, next_dialog_ids: [] }),
    ];
    const preparedDup = prepareConversationLines(dupSharedSink);
    expect(preparedDup[2]!.exitHints).toEqual([
      { targetNodeId: 204, text: "就这个动作吧。", secondaryText: null },
    ]);

    const npcContWithChoiceSinks: DialogueLineView[] = [
      makeLine({ seq_idx: 0, dialog_node_id: 300, is_choice: false, next_dialog_ids: [301, 302] }),
      makeLine({ seq_idx: 1, dialog_node_id: 301, is_choice: true, next_dialog_ids: [] }),
      makeLine({ seq_idx: 2, dialog_node_id: 302, is_choice: false, next_dialog_ids: [] }),
    ];
    const preparedNpcCont = prepareConversationLines(npcContWithChoiceSinks);
    expect(preparedNpcCont.map((p) => p.line.dialog_node_id)).toEqual([300, 301, 302]);
    expect(preparedNpcCont.every((p) => !p.isPairedExit && p.exitHints.length === 0)).toBe(true);
  });

  it("flattens bounded quest content, detects duplicate nodes, and builds sparklines and minimap", () => {
    const content: QuestCollectionContent = {
      content_kind: "quest",
      locale: "CHS",
      collection_id: "quest:1",
      quest_id: 1,
      subquests: [
        {
          subquest_id: 10,
          quest_id: 1,
          sub_order: 1,
          desc: "与派蒙交谈",
          step_desc: "",
          conversations: [
            {
              conversation_key: "quest:1/talk:1:100:0",
              collection_id: "quest:1",
              source_kind: "talk",
              lines: [
                makeLine({
                  conversation_key: "quest:1/talk:1:100:0",
                  dialog_node_id: 500,
                  speaker_name: "派蒙",
                  change: { kind: "added" },
                }),
                makeLine({
                  conversation_key: "quest:1/talk:1:100:0",
                  dialog_node_id: 501,
                  speaker_name: "旅行者",
                  change: { kind: "modified", old_doc_id: 1, diff: [] },
                }),
              ],
            },
          ],
          subtitles: [],
        },
        {
          subquest_id: 20,
          quest_id: 1,
          sub_order: 2,
          desc: "击败魔物",
          step_desc: "",
          conversations: [],
          subtitles: [],
        },
        {
          subquest_id: 30,
          quest_id: 1,
          sub_order: 3,
          desc: "回报",
          step_desc: "",
          conversations: [
            {
              conversation_key: "quest:1/talk:2:500:0",
              collection_id: "quest:1",
              source_kind: "talk",
              lines: [
                makeLine({
                  conversation_key: "quest:1/talk:2:500:0",
                  dialog_node_id: 500,
                  speaker_name: "派蒙",
                }),
              ],
            },
          ],
          subtitles: [],
        },
      ],
      unattached_conversations: [],
      unattached_subtitles: [
        {
          cutscene_id: 99,
          text_key: "SUB_CHANGED",
          text: "字幕变动",
          change: { kind: "modified", old_doc_id: 2, diff: [] },
        },
      ],
    };

    const flat = flattenBoundedScript(content);
    expect(flat.lines).toHaveLength(3);
    expect(flat.duplicateNodeIds.has(500)).toBe(true);
    expect(flat.duplicateNodeIds.has(501)).toBe(false);
    expect(flat.addedCount).toBe(1);
    expect(flat.modifiedCount).toBe(2);
    expect(flat.changedSubtitles).toHaveLength(1);
    expect(flat.changedSubtitles[0]?.domId).toBe("subtitle-99-SUB_CHANGED");
    expect(flat.outline.map((o) => o.hasDialogue)).toEqual([true, false, true]);

    const speakers: CollectionSpeakerBreakdown[] = [
      {
        name: "派蒙",
        line_count: 2,
        override_variants: [{ name: "最好的伙伴", line_count: 1 }],
        title_variants: [{ name: "应急食品", line_count: 1 }],
      },
      { name: "旅行者", line_count: 1 },
    ];
    expect(matchesSpeakerQuery(speakers[0]!, "最好的伙伴")).toBe(true);
    expect(matchesSpeakerQuery(speakers[0]!, "应急食品")).toBe(true);
    expect(matchesSpeakerQuery(speakers[0]!, "不存在")).toBe(false);

    const sparklines = buildSpeakerSparklines(flat.lines.length, flat.speakerLineIndices, 6);
    expect(sparklines.get("派蒙")?.length).toBe(6);

    const colors = assignSpeakerColors(speakers, ["派蒙"]);
    const minimap = buildMinimapModel(flat.lines, colors, new Set(["派蒙"]), null, true);
    expect(minimap.totalVisibleLines).toBe(3);
    expect(minimap.changeTicks).toHaveLength(2);
    expect(minimap.dividers).toHaveLength(1);

    const manySpeakers: CollectionSpeakerBreakdown[] = Array.from({ length: 15 }, (_, i) => ({
      name: `角色${i + 1}`,
      line_count: 50 - i,
    }));
    const baseColors = assignSpeakerColors(manySpeakers, []);
    expect(baseColors.size).toBe(12);
    expect(baseColors.has("角色12")).toBe(true);
    expect(baseColors.has("角色13")).toBe(false);

    const withMetadataFallback: CollectionSpeakerBreakdown[] = [
      { name: "元数据角色", line_count: 0, is_metadata_fallback: true },
      ...manySpeakers,
    ];
    const fallbackColors = assignSpeakerColors(withMetadataFallback, []);
    expect(fallbackColors.has("元数据角色")).toBe(false);
    expect(fallbackColors.get("角色1")).toBe(baseColors.get("角色1"));
    expect(fallbackColors.has("角色12")).toBe(true);

    const withSelectedTop = assignSpeakerColors(manySpeakers, ["角色8"]);
    expect(withSelectedTop.get("角色1")).toBe(baseColors.get("角色1"));
    expect(withSelectedTop.get("角色8")).toBe(baseColors.get("角色8"));
    expect(withSelectedTop.has("角色13")).toBe(false);

    const withOverflowSelected = assignSpeakerColors(manySpeakers, ["角色1", "角色13"], "角色14");
    expect(withOverflowSelected.get("角色1")).toBe(baseColors.get("角色1"));
    expect(withOverflowSelected.get("角色13")).toBeDefined();
    expect(withOverflowSelected.get("角色13")).not.toBe(withOverflowSelected.get("角色1"));
    expect(withOverflowSelected.get("角色14")).toBeDefined();
    expect(withOverflowSelected.get("角色14")).not.toBe(withOverflowSelected.get("角色13"));
    expect(withOverflowSelected.has("角色15")).toBe(false);

    const minorMap = new Map<string, string>();
    const neutralMinimap = buildMinimapModel(flat.lines, minorMap, new Set(), null, false);
    expect(neutralMinimap.bands.every((b) => b.color === NEUTRAL_MINIMAP_BAND_COLOR)).toBe(true);
    const hoverMinor = buildMinimapModel(flat.lines, minorMap, new Set(), "派蒙", false);
    expect(hoverMinor.bands.some((b) => b.color === "var(--primary)")).toBe(true);
  });

  it("groups dialogue changelog entries into updated, chapter-nested new, standalone, and pools", () => {
    const entries: DialogueChangelogEntry[] = [
      {
        collection: {
          collection_id: "quest:3029",
          kind: "quest",
          quest_family: "WQ",
          title: "旧任务",
        },
        is_bounded: true,
        is_new_collection: false,
        new_line_count: 0,
        modified_line_count: 1,
      },
      {
        collection: {
          collection_id: "quest:77114",
          kind: "quest",
          quest_family: "WQ",
          title: "新任务一",
          chapter_id: 10280,
          chapter_num: "终章",
          chapter_title: "映向仇雠的镜影",
        },
        is_bounded: true,
        is_new_collection: true,
        new_line_count: 100,
        modified_line_count: 0,
      },
      {
        collection: {
          collection_id: "quest:77115",
          kind: "quest",
          quest_family: "WQ",
          title: "新任务二",
          chapter_id: 10280,
          chapter_num: "终章",
          chapter_title: "映向仇雠的镜影",
        },
        is_bounded: true,
        is_new_collection: true,
        new_line_count: 50,
        modified_line_count: 0,
        redacted_line_count: 14,
      },
      {
        collection: {
          collection_id: "quest:77501",
          kind: "quest",
          quest_family: "WQ",
          title: "冰宫任务一",
          quest_tag: "MAINQUEST_TAG_SNEZ_QUEEN",
        },
        is_bounded: true,
        is_new_collection: true,
        new_line_count: 40,
        modified_line_count: 0,
      },
      {
        collection: {
          collection_id: "quest:77502",
          kind: "quest",
          quest_family: "WQ",
          title: "冰宫任务二",
          quest_tag: "MAINQUEST_TAG_SNEZ_QUEEN",
        },
        is_bounded: true,
        is_new_collection: true,
        new_line_count: 60,
        modified_line_count: 0,
      },
      {
        collection: { collection_id: "anecdote:108201", kind: "anecdote", title: "旅闻" },
        is_bounded: true,
        is_new_collection: true,
        new_line_count: 20,
        modified_line_count: 0,
      },
      {
        collection: { collection_id: "talk_type:FREE", kind: "talk_type", title: "FREE" },
        is_bounded: false,
        is_new_collection: false,
        new_line_count: 300,
        modified_line_count: 2,
      },
    ];

    const grouped = groupChangelogEntries(entries);
    expect(grouped.updatedBounded).toHaveLength(1);
    expect(grouped.newChapterGroups).toHaveLength(1);
    expect(grouped.newChapterGroups[0]!.entries).toHaveLength(2);
    expect(grouped.newChapterGroups[0]!.totalNewLines).toBe(150);
    expect(grouped.newChapterGroups[0]!.totalRedactedLines).toBe(14);
    expect(grouped.newTagGroups).toHaveLength(1);
    expect(grouped.newTagGroups[0]!.tag).toBe("MAINQUEST_TAG_SNEZ_QUEEN");
    expect(grouped.newTagGroups[0]!.entries).toHaveLength(2);
    expect(grouped.newTagGroups[0]!.totalNewLines).toBe(100);
    expect(grouped.newTagGroups[0]!.totalRedactedLines).toBe(0);
    expect(grouped.newStandalone).toHaveLength(1);
    expect(grouped.unboundedPools).toHaveLength(1);
  });

  it("formats raw voice cue tokens without heuristic character mapping", () => {
    expect(formatVoiceCueLabel({ voice_dir: "VO_kinich", voice_token: "kinich" })).toBe(
      "VO_kinich",
    );
    expect(formatVoiceCueLabel({ voice_dir: "VO_NPC", voice_token: "nervousthin" })).toBe(
      "VO_NPC/nervousthin",
    );
    expect(formatVoiceCueLabel({ voice_dir: "VO_npc", voice_token: "nervousthin" })).toBe(
      "VO_npc/nervousthin",
    );
    expect(formatVoiceCueLabel({ voice_dir: "VO_Tower", voice_token: "mualani" })).toBe(
      "VO_Tower/mualani",
    );
    expect(formatVoiceCueLabel({ voice_dir: "VO_CS", voice_token: "paimon" })).toBe("VO_CS/paimon");
    expect(formatVoiceCueLabel({ voice_dir: "", voice_token: "standalone" })).toBe("standalone");
    expect(formatVoiceCueLabel({ voice_dir: "VO_hero", voice_token: "" })).toBe("VO_hero");
  });

  it("applies hybrid auto-expand rule for redacted talks and two-tone voiced bar percents", () => {
    expect(
      shouldAutoExpandRedactedTalk({ voiced_line_count: 93, has_unredacted_speakers: false }),
    ).toBe(true);
    expect(
      shouldAutoExpandRedactedTalk({ voiced_line_count: 0, has_unredacted_speakers: true }),
    ).toBe(true);
    expect(
      shouldAutoExpandRedactedTalk({ voiced_line_count: 0, has_unredacted_speakers: false }),
    ).toBe(false);
    expect(shouldAutoExpandRedactedTalk({})).toBe(false);

    expect(computeSpeakerVoicedBarPercents(0, 0, 100)).toEqual({
      totalPct: 0,
      voicedOfBarPct: 0,
    });
    expect(computeSpeakerVoicedBarPercents(50, 0, 100)).toEqual({
      totalPct: 50,
      voicedOfBarPct: 0,
    });
    expect(computeSpeakerVoicedBarPercents(50, 25, 100)).toEqual({
      totalPct: 50,
      voicedOfBarPct: 50,
    });
    expect(computeSpeakerVoicedBarPercents(100, 100, 100)).toEqual({
      totalPct: 100,
      voicedOfBarPct: 100,
    });
    expect(computeSpeakerVoicedBarPercents(500, 1, 1000)).toEqual({
      totalPct: 50,
      voicedOfBarPct: 2,
    });
  });

  it("parses voice cue tokens and filters redacted talks accurately", () => {
    expect(parseVoiceCueToken("VO_LQ/VO_kinich/vo_KLQ001_1_kinich_01")).toEqual([
      "VO_kinich",
      "kinich",
    ]);
    expect(parseVoiceCueToken("VO_WQ/VO_NPC/NPC_natlan/vo_WQ001_1_nervousthin_02a")).toEqual([
      "VO_NPC",
      "nervousthin",
    ]);
    expect(parseVoiceCueToken("VO_AQ/VO_CS/vo_AQ001_paimon_modal_01")).toEqual(["VO_CS", "paimon"]);
    expect(parseVoiceCueToken("VO_COOP/vo_noelle_01")).toEqual(["VO_COOP", "noelle"]);
    expect(parseVoiceCueToken("standalone_hero_03")).toEqual(["", "hero"]);
    expect(parseVoiceCueToken("")).toEqual(["", ""]);

    const talk = {
      lines: [
        {
          seq_idx: 0,
          source_ns: 0,
          dialog_node_id: 1001,
          text_key: "1001",
          voices: [{ source_file: "VO_LQ/VO_kinich/vo_KLQ001_1_kinich_01" }],
        },
      ],
    };
    expect(
      redactedTalkMatchesVoiceCue(talk, { voice_dir: "VO_kinich", voice_token: "kinich" }),
    ).toBe(true);
    expect(
      redactedTalkMatchesVoiceCue(talk, { voice_dir: "VO_NPC", voice_token: "nervousthin" }),
    ).toBe(false);
  });

  it("applies smart collapse threshold on redacted talks when there are more than 3 talks", () => {
    expect(
      shouldInitiallyExpandRedactedTalk(
        { voiced_line_count: 10, has_unredacted_speakers: false },
        3,
      ),
    ).toBe(true);
    expect(
      shouldInitiallyExpandRedactedTalk(
        { voiced_line_count: 10, has_unredacted_speakers: true },
        4,
      ),
    ).toBe(false);
    expect(
      shouldInitiallyExpandRedactedTalk(
        { voiced_line_count: 0, has_unredacted_speakers: false },
        2,
      ),
    ).toBe(false);
  });

  it("marks subquests containing only redacted talks as active in the outline", () => {
    const content: QuestCollectionContent = {
      content_kind: "quest",
      locale: "CHS",
      collection_id: "quest:77015",
      quest_id: 77015,
      subquests: [
        {
          subquest_id: 7701501,
          quest_id: 77015,
          sub_order: 1,
          desc: "隐藏步骤",
          step_desc: "",
          conversations: [],
          subtitles: [],
          redacted_talks: [
            {
              redacted_talk_id: 1,
              collection_id: "quest:77015",
              source_kind: "talk",
              talk_id: 7701501,
              line_count: 14,
              voiced_line_count: 0,
              has_unredacted_speakers: true,
            },
          ],
        },
      ],
    };
    const flat = flattenBoundedScript(content);
    expect(flat.outline).toHaveLength(1);
    expect(flat.outline[0]?.hasDialogue).toBe(true);
    expect(flat.outline[0]?.redactedLineCount).toBe(14);
  });

  it("orders dual-traveler voice refs Aether-first and splits voice directory and filename", () => {
    expect(orderVoiceRefs(undefined)).toEqual([]);
    expect(orderVoiceRefs([])).toEqual([]);
    const single = [{ source_file: "VO_AQ/VO_paimon/vo_01", gender: 0 }];
    expect(orderVoiceRefs(single)).toEqual(single);

    const reversedSibling = [
      { source_file: "VO_AQ/VO_hero/vo_ZDAQ7037_27_aether_01", gender: 1 },
      { source_file: "VO_AQ/VO_heroine/vo_ZDAQ7037_27_lumine_01", gender: 2 },
    ];
    expect(orderVoiceRefs(reversedSibling)).toEqual([
      { source_file: "VO_AQ/VO_heroine/vo_ZDAQ7037_27_lumine_01", gender: 2 },
      { source_file: "VO_AQ/VO_hero/vo_ZDAQ7037_27_aether_01", gender: 1 },
    ]);

    const untaggedTakes = [
      { source_file: "VO_AQ/VO_npc/take_b", gender: 0 },
      { source_file: "VO_AQ/VO_npc/take_a", gender: 0 },
    ];
    expect(orderVoiceRefs(untaggedTakes)).toEqual(untaggedTakes);

    expect(splitVoicePath("VO_AQ/VO_hero/vo_ZDAQ7037_27_hero_01")).toEqual({
      dir: "VO_AQ/VO_hero/",
      filename: "vo_ZDAQ7037_27_hero_01",
    });
    expect(splitVoicePath("VO_WQ/VO_NPC/vo_test_01")).toEqual({
      dir: "VO_WQ/VO_NPC/",
      filename: "vo_test_01",
    });
    expect(splitVoicePath("standalone")).toEqual({
      dir: "",
      filename: "standalone",
    });
  });

  it("coalesces empty duplicate subquests with forward-preferred folding while preserving content steps", () => {
    const makeConv = (id: number) => ({
      conversation_key: `quest:7037/talk:${id}:${id}01:0`,
      collection_id: "quest:7037",
      subquest_id: id,
      source_kind: "talk" as const,
      lines: [
        makeLine({
          conversation_key: `quest:7037/talk:${id}:${id}01:0`,
          collection_id: "quest:7037",
          dialog_node_id: id * 100 + 1,
          speaker_name: "派蒙",
        }),
      ],
    });
    const makeSq = (
      subquest_id: number,
      sub_order: number,
      desc: string,
      overrides: Partial<SubquestView> = {},
    ): SubquestView => ({
      subquest_id,
      quest_id: 7037,
      sub_order,
      desc,
      step_desc: "",
      conversations: [],
      subtitles: [],
      redacted_talks: [],
      ...overrides,
    });

    const bossRun: SubquestView[] = [
      makeSq(703701, 1, "进行「决战」前的准备"),
      makeSq(703730, 5, "击败永恒超验统辖矩阵", { conversations: [makeConv(703730)] }),
      makeSq(703740, 6, "击败永恒超验统辖矩阵"),
      makeSq(703704, 10, "击败永恒超验统辖矩阵"),
      makeSq(703705, 11, "击败永恒超验统辖矩阵"),
      makeSq(703706, 12, "击败永恒超验统辖矩阵"),
      makeSq(703780, 13, "击败永恒超验统辖矩阵", { conversations: [makeConv(703780)] }),
      makeSq(703707, 14, "击败永恒超验统辖矩阵"),
      makeSq(703713, 15, "击败永恒超验统辖矩阵"),
      makeSq(703716, 22, "与血亲对话"),
      makeSq(703711, 23, "与血亲对话", { conversations: [makeConv(703711)] }),
      makeSq(703722, 26, "与派蒙对话", { conversations: [makeConv(703722)] }),
      makeSq(703723, 27, "与派蒙对话"),
    ];

    const steps = coalesceQuestSubquests(bossRun, false);
    expect(
      steps.map((s) => ({
        id: s.subquestId,
        ids: s.subquestIds,
        label: s.label,
        hasContent: s.hasContent,
      })),
    ).toEqual([
      { id: 703701, ids: [703701], label: "进行「决战」前的准备", hasContent: false },
      { id: 703730, ids: [703730], label: "击败永恒超验统辖矩阵", hasContent: true },
      {
        id: 703780,
        ids: [703740, 703704, 703705, 703706, 703780, 703707, 703713],
        label: "击败永恒超验统辖矩阵",
        hasContent: true,
      },
      { id: 703711, ids: [703716, 703711], label: "与血亲对话", hasContent: true },
      { id: 703722, ids: [703722, 703723], label: "与派蒙对话", hasContent: true },
    ]);

    const symmetricLeadIn: SubquestView[] = [
      makeSq(302905, 6, "与散兵对话"),
      makeSq(302906, 7, "与散兵对话", { conversations: [makeConv(302906)] }),
      makeSq(302917, 8, "与散兵对话"),
      makeSq(302907, 9, "与散兵对话", { conversations: [makeConv(302907)] }),
    ];
    expect(coalesceQuestSubquests(symmetricLeadIn, false).map((s) => s.subquestIds)).toEqual([
      [302905, 302906],
      [302917, 302907],
    ]);

    const allEmptyAndNonAdjacent: SubquestView[] = [
      makeSq(4016455, 9, "继续搭乘「海上列车」，前往世界尽头"),
      makeSq(4016440, 10, "继续搭乘「海上列车」，前往世界尽头"),
      makeSq(4016447, 11, "继续搭乘「海上列车」，前往世界尽头"),
      makeSq(4016407, 12, "与众人对话", { conversations: [makeConv(4016407)] }),
      makeSq(4016458, 13, "继续搭乘「海上列车」，前往世界尽头"),
    ];
    expect(
      coalesceQuestSubquests(allEmptyAndNonAdjacent, false).map((s) => ({
        id: s.subquestId,
        ids: s.subquestIds,
        hasContent: s.hasContent,
      })),
    ).toEqual([
      { id: 4016455, ids: [4016455, 4016440, 4016447], hasContent: false },
      { id: 4016407, ids: [4016407], hasContent: true },
      { id: 4016458, ids: [4016458], hasContent: false },
    ]);
  });

  it("drops unlabeled zero-content subquests, preserves unlabeled content steps, and respects bilingual boundaries", () => {
    const makeConv = (id: number) => ({
      conversation_key: `quest:3028/talk:${id}:${id}01:0`,
      collection_id: "quest:3028",
      subquest_id: id,
      source_kind: "talk" as const,
      lines: [
        makeLine({
          conversation_key: `quest:3028/talk:${id}:${id}01:0`,
          collection_id: "quest:3028",
          dialog_node_id: id * 100 + 1,
          speaker_name: "纳西妲",
        }),
      ],
    });
    const makeSub = (subquestId: number, cutsceneId: number) => ({
      cutscene_id: cutsceneId,
      subquest_id: subquestId,
      text_key: `CS_${cutsceneId}`,
      text: "字幕",
    });

    const content: QuestCollectionContent = {
      content_kind: "quest",
      locale: "CHS",
      secondary_locale: "EN",
      collection_id: "quest:3028",
      quest_id: 3028,
      subquests: [
        {
          subquest_id: 302808,
          quest_id: 3028,
          sub_order: 9,
          desc: "击败「七叶寂照秘密主」",
          step_desc: "",
          subtitles: [makeSub(302808, 30280901)],
          secondary: { desc: "Defeat the Everlasting Lord of Arcane Wisdom", step_desc: "" },
        },
        {
          subquest_id: 302825,
          quest_id: 3028,
          sub_order: 10,
          desc: "",
          step_desc: "",
          secondary: { desc: "(test)$HIDDEN", step_desc: "" },
        },
        {
          subquest_id: 302809,
          quest_id: 3028,
          sub_order: 11,
          desc: "",
          step_desc: "",
        },
        {
          subquest_id: 302810,
          quest_id: 3028,
          sub_order: 12,
          desc: "击败「七叶寂照秘密主」",
          step_desc: "",
          subtitles: [makeSub(302810, 30281101)],
          secondary: { desc: "Defeat the Everlasting Lord of Arcane Wisdom", step_desc: "" },
        },
        {
          subquest_id: 302820,
          quest_id: 3028,
          sub_order: 22,
          desc: "与纳西妲对话",
          step_desc: "",
          secondary: { desc: "Talk to Nahida", step_desc: "" },
        },
        {
          subquest_id: 302821,
          quest_id: 3028,
          sub_order: 23,
          desc: "与纳西妲对话",
          step_desc: "",
          conversations: [makeConv(302821)],
          secondary: { desc: "Talk to Nahida", step_desc: "" },
        },
        {
          subquest_id: 302898,
          quest_id: 3028,
          sub_order: 24,
          desc: "",
          step_desc: "",
          conversations: [makeConv(302898)],
        },
        {
          subquest_id: 302899,
          quest_id: 3028,
          sub_order: 25,
          desc: "",
          step_desc: "",
          redacted_talks: [
            {
              redacted_talk_id: 1,
              collection_id: "quest:3028",
              subquest_id: 302899,
              source_kind: "talk",
              line_count: 3,
            },
          ],
        },
      ],
    };

    const flat = flattenBoundedScript(content);
    expect(
      flat.steps.map((s) => ({ id: s.subquestId, ids: s.subquestIds, label: s.label })),
    ).toEqual([
      { id: 302808, ids: [302808], label: "击败「七叶寂照秘密主」" },
      { id: 302810, ids: [302810], label: "击败「七叶寂照秘密主」" },
      { id: 302821, ids: [302820, 302821], label: "与纳西妲对话" },
      { id: 302898, ids: [302898], label: "#24" },
      { id: 302899, ids: [302899], label: "#25" },
    ]);
    expect(flat.outline.map((o) => o.subquestId)).toEqual([302808, 302810, 302821, 302898, 302899]);
    expect(flat.subquestIdToAnchorId.get(302820)).toBe(302821);
    expect(flat.subquestIdToAnchorId.get(302821)).toBe(302821);
    expect(flat.subquestIdToAnchorId.has(302825)).toBe(false);

    const bilingualDivergent: SubquestView[] = [
      {
        subquest_id: 703421,
        quest_id: 7034,
        sub_order: 1,
        desc: "确认民众集结的原因",
        step_desc: "",
        secondary: { desc: "Find out why the crowd has gathered", step_desc: "" },
      },
      {
        subquest_id: 703410,
        quest_id: 7034,
        sub_order: 2,
        desc: "确认民众集结的原因",
        step_desc: "",
        conversations: [makeConv(703410)],
        secondary: { desc: "Find out why the people have assembled", step_desc: "" },
      },
    ];
    expect(coalesceQuestSubquests(bilingualDivergent, false).map((s) => s.subquestIds)).toEqual([
      [703421, 703410],
    ]);
    expect(coalesceQuestSubquests(bilingualDivergent, true).map((s) => s.subquestIds)).toEqual([
      [703421],
      [703410],
    ]);

    const onlyUnlabeledEmpty: SubquestView[] = [
      { subquest_id: 1, quest_id: 99, sub_order: 1, desc: "", step_desc: "" },
      { subquest_id: 2, quest_id: 99, sub_order: 2, desc: "   ", step_desc: "" },
    ];
    expect(coalesceQuestSubquests(onlyUnlabeledEmpty, false)).toEqual([]);
  });

  it("bridges over dropped unlabeled empty steps, handles step_desc trimming, one-sided bilingual labels, and subtitle/redacted anchors", () => {
    const makeConv = (id: number) => ({
      conversation_key: `quest:9001/talk:${id}:${id}01:0`,
      collection_id: "quest:9001",
      subquest_id: id,
      source_kind: "talk" as const,
      lines: [
        makeLine({
          conversation_key: `quest:9001/talk:${id}:${id}01:0`,
          collection_id: "quest:9001",
          dialog_node_id: id * 100 + 1,
          speaker_name: "派蒙",
        }),
      ],
    });

    const bridgedAndTrimmed: QuestCollectionContent = {
      content_kind: "quest",
      locale: "CHS",
      secondary_locale: null,
      collection_id: "quest:9001",
      quest_id: 9001,
      subquests: [
        {
          subquest_id: 900101,
          quest_id: 9001,
          sub_order: 1,
          desc: "  探索遗迹  ",
          step_desc: "",
          secondary: { desc: "Explore the ruins", step_desc: "" },
        },
        { subquest_id: 900102, quest_id: 9001, sub_order: 2, desc: "", step_desc: "" },
        {
          subquest_id: 900103,
          quest_id: 9001,
          sub_order: 3,
          desc: "   ",
          step_desc: "探索遗迹",
          secondary: { desc: "Different EN ignored in mono", step_desc: "" },
        },
        {
          subquest_id: 900104,
          quest_id: 9001,
          sub_order: 4,
          desc: "查看石碑",
          step_desc: "",
        },
        { subquest_id: 900105, quest_id: 9001, sub_order: 5, desc: "", step_desc: "" },
        {
          subquest_id: 900106,
          quest_id: 9001,
          sub_order: 6,
          desc: "查看石碑",
          step_desc: "",
          subtitles: [
            {
              cutscene_id: 90010601,
              subquest_id: 900106,
              text_key: "CS_900106",
              text: "石碑动画",
              change: { kind: "added" },
            },
          ],
        },
        {
          subquest_id: 900107,
          quest_id: 9001,
          sub_order: 7,
          desc: "查看石碑",
          step_desc: "",
        },
        {
          subquest_id: 900108,
          quest_id: 9001,
          sub_order: 8,
          desc: "隐藏过场",
          step_desc: "",
        },
        {
          subquest_id: 900109,
          quest_id: 9001,
          sub_order: 9,
          desc: "隐藏过场",
          step_desc: "",
          redacted_talks: [
            {
              redacted_talk_id: 11,
              collection_id: "quest:9001",
              subquest_id: 900109,
              source_kind: "talk",
              line_count: 4,
            },
          ],
        },
        {
          subquest_id: 900110,
          quest_id: 9001,
          sub_order: 10,
          desc: "",
          step_desc: "",
          conversations: [makeConv(900110)],
        },
        {
          subquest_id: 900111,
          quest_id: 9001,
          sub_order: 11,
          desc: "尾声",
          step_desc: "",
          conversations: [makeConv(900111)],
        },
      ],
    };

    const flat = flattenBoundedScript(bridgedAndTrimmed);
    expect(
      flat.steps.map((s) => ({
        id: s.subquestId,
        ids: s.subquestIds,
        label: s.label,
        secondary: s.secondaryLabel,
        hasContent: s.hasContent,
      })),
    ).toEqual([
      {
        id: 900101,
        ids: [900101, 900103],
        label: "探索遗迹",
        secondary: null,
        hasContent: false,
      },
      {
        id: 900106,
        ids: [900104, 900106, 900107],
        label: "查看石碑",
        secondary: null,
        hasContent: true,
      },
      {
        id: 900109,
        ids: [900108, 900109],
        label: "隐藏过场",
        secondary: null,
        hasContent: true,
      },
      {
        id: 900110,
        ids: [900110],
        label: "#10",
        secondary: null,
        hasContent: true,
      },
      {
        id: 900111,
        ids: [900111],
        label: "尾声",
        secondary: null,
        hasContent: true,
      },
    ]);

    expect(flat.subquestIdToAnchorId.get(900101)).toBe(900101);
    expect(flat.subquestIdToAnchorId.get(900103)).toBe(900101);
    expect(flat.subquestIdToAnchorId.has(900102)).toBe(false);
    expect(flat.subquestIdToAnchorId.get(900104)).toBe(900106);
    expect(flat.subquestIdToAnchorId.get(900107)).toBe(900106);
    expect(flat.subquestIdToAnchorId.get(900108)).toBe(900109);
    expect(flat.changedSubtitles).toEqual([
      { domId: "subtitle-90010601-CS_900106", subquestId: 900106, changeKind: "added" },
    ]);
    expect(flat.outline.map((o) => [o.subquestId, o.hasDialogue, o.redactedLineCount])).toEqual([
      [900101, false, 0],
      [900106, true, 0],
      [900109, true, 4],
      [900110, true, 0],
      [900111, true, 0],
    ]);

    const minimap = buildMinimapModel(flat.lines, new Map(), new Set(), null, false);
    expect(minimap.dividers).toEqual([{ posFrac: 0.5, label: "尾声", subquestId: 900111 }]);

    const oneSidedSecondary: SubquestView[] = [
      {
        subquest_id: 1,
        quest_id: 1,
        sub_order: 1,
        desc: "击败敌人",
        step_desc: "",
        secondary: { desc: "  ", step_desc: "Defeat the foe" },
      },
      {
        subquest_id: 2,
        quest_id: 1,
        sub_order: 2,
        desc: "击败敌人",
        step_desc: "",
        conversations: [makeConv(2)],
        secondary: { desc: "", step_desc: "" },
      },
      {
        subquest_id: 3,
        quest_id: 1,
        sub_order: 3,
        desc: "击败敌人",
        step_desc: "",
        secondary: { desc: "Defeat the foe", step_desc: "" },
      },
      {
        subquest_id: 4,
        quest_id: 1,
        sub_order: 4,
        desc: "击败敌人",
        step_desc: "",
        secondary: { desc: "", step_desc: "  Defeat the foe  " },
      },
    ];
    expect(
      coalesceQuestSubquests(oneSidedSecondary, true).map((s) => ({
        ids: s.subquestIds,
        sec: s.secondaryLabel,
      })),
    ).toEqual([
      { ids: [1], sec: "Defeat the foe" },
      { ids: [2], sec: null },
      { ids: [3, 4], sec: "Defeat the foe" },
    ]);
  });

  it("places narrator dashed dividers only on in-degree-0 chain starts when has_dialog_chains is true", () => {
    const flatNarratorLines = [
      makeLine({ seq_idx: 0, dialog_node_id: 110220401, next_dialog_ids: [] }),
      makeLine({ seq_idx: 1, dialog_node_id: 110220402, next_dialog_ids: [] }),
      makeLine({ seq_idx: 2, dialog_node_id: 110220403, next_dialog_ids: [] }),
    ];
    expect(
      Array.from(
        findNarratorDividerNodeIds({
          origin_kind: "narrator",
          has_dialog_chains: false,
          lines: flatNarratorLines,
        }),
      ),
    ).toEqual([]);

    const chainedNarratorLines = [
      makeLine({ seq_idx: 0, dialog_node_id: 10, next_dialog_ids: [11] }),
      makeLine({ seq_idx: 1, dialog_node_id: 11, next_dialog_ids: [] }),
      makeLine({ seq_idx: 2, dialog_node_id: 20, next_dialog_ids: [21, 20] }),
      makeLine({ seq_idx: 3, dialog_node_id: 21, next_dialog_ids: [] }),
      makeLine({ seq_idx: 4, dialog_node_id: 30, next_dialog_ids: [] }),
    ];
    expect(
      Array.from(
        findNarratorDividerNodeIds({
          origin_kind: "narrator",
          has_dialog_chains: true,
          lines: chainedNarratorLines,
        }),
      ),
    ).toEqual([20, 30]);

    expect(
      Array.from(
        findNarratorDividerNodeIds({
          origin_kind: "quest_optional",
          has_dialog_chains: true,
          lines: chainedNarratorLines,
        }),
      ),
    ).toEqual([]);
    expect(
      Array.from(
        findNarratorDividerNodeIds({
          origin_kind: null,
          has_dialog_chains: true,
          lines: chainedNarratorLines,
        }),
      ),
    ).toEqual([]);
  });

  it("marks unattached quest lines and computes minimap unattachedStartFrac and outline summary", () => {
    const mixedQuest: QuestCollectionContent = {
      content_kind: "quest",
      locale: "CHS",
      collection_id: "quest:700",
      quest_id: 700,
      subquests: [
        {
          subquest_id: 70001,
          quest_id: 700,
          sub_order: 1,
          desc: "步骤一",
          conversations: [
            {
              conversation_key: "quest:700/talk:1:100:0",
              collection_id: "quest:700",
              source_kind: "talk",
              lines: [
                makeLine({
                  conversation_key: "quest:700/talk:1:100:0",
                  dialog_node_id: 100,
                  speaker_name: "派蒙",
                }),
                makeLine({
                  conversation_key: "quest:700/talk:1:100:0",
                  dialog_node_id: 101,
                  speaker_name: "旅行者",
                }),
              ],
            },
          ],
          subtitles: [],
        },
      ],
      unattached_conversations: [
        {
          conversation_key: "quest:700/talk:9:900:0",
          collection_id: "quest:700",
          source_kind: "talk",
          lines: [
            makeLine({
              conversation_key: "quest:700/talk:9:900:0",
              dialog_node_id: 900,
              speaker_name: "菈乌玛",
            }),
            makeLine({
              conversation_key: "quest:700/talk:9:900:0",
              dialog_node_id: 901,
              speaker_name: "派蒙",
            }),
          ],
        },
      ],
      unattached_subtitles: [],
      unattached_redacted_talks: [
        {
          redacted_talk_id: 1,
          collection_id: "quest:700",
          source_kind: "talk",
          talk_id: 999,
          line_count: 3,
          lines: [],
        },
      ],
    };

    const flatMixed = flattenBoundedScript(mixedQuest);
    expect(flatMixed.lines.map((item) => item.isUnattached)).toEqual([false, false, true, true]);
    expect(flatMixed.unattachedSummary).toEqual({
      convCount: 1,
      lineCount: 2,
      subtitleCount: 0,
      redactedTalkCount: 1,
      redactedLineCount: 3,
    });
    const mixedMinimap = buildMinimapModel(flatMixed.lines, new Map(), new Set(), null, false);
    expect(mixedMinimap.unattachedStartFrac).toBe(0.5);

    const onlyUnattachedVisible = flatMixed.lines.filter((item) => item.isUnattached);
    const onlyUnattachedMinimap = buildMinimapModel(
      onlyUnattachedVisible,
      new Map(),
      new Set(),
      null,
      false,
    );
    expect(onlyUnattachedMinimap.unattachedStartFrac).toBe(0);

    const onlyStepVisible = flatMixed.lines.filter((item) => !item.isUnattached);
    const onlyStepMinimap = buildMinimapModel(onlyStepVisible, new Map(), new Set(), null, false);
    expect(onlyStepMinimap.unattachedStartFrac).toBeNull();

    const emptyMinimap = buildMinimapModel([], new Map(), new Set(), null, false);
    expect(emptyMinimap.unattachedStartFrac).toBeNull();

    const flatCollection = flattenBoundedScript({
      content_kind: "flat",
      locale: "CHS",
      collection_id: "npc:1417",
      kind: "npc",
      conversations: [
        {
          conversation_key: "npc:1417/talk:1:10:0",
          collection_id: "npc:1417",
          source_kind: "talk",
          lines: [
            makeLine({
              conversation_key: "npc:1417/talk:1:10:0",
              dialog_node_id: 10,
              speaker_name: "瓦格纳",
            }),
          ],
        },
      ],
    });
    expect(flatCollection.lines.every((item) => !item.isUnattached)).toBe(true);
    expect(flatCollection.unattachedSummary).toBeNull();
    expect(
      buildMinimapModel(flatCollection.lines, new Map(), new Set(), null, false)
        .unattachedStartFrac,
    ).toBeNull();
  });

  it("checks meta strip presence and redacted metadata cast", () => {
    expect(hasConversationMetaStrip({})).toBe(false);
    expect(
      hasConversationMetaStrip({ origin_kind: null, origin_label: "  ", conditions: [] }),
    ).toBe(false);
    expect(hasConversationMetaStrip({ origin_kind: "blossom" })).toBe(true);
    expect(hasConversationMetaStrip({ origin_kind: null, origin_label: "七天神像" })).toBe(true);
    expect(
      hasConversationMetaStrip({
        origin_kind: null,
        conditions: [{ kind: "time_night" }],
      }),
    ).toBe(true);

    expect(
      getRedactedMetadataCast({
        has_unredacted_speakers: true,
        metadata_speakers: ["迪奥娜", "班尼特"],
      }),
    ).toBeNull();
    expect(
      getRedactedMetadataCast({
        has_unredacted_speakers: false,
        metadata_speakers: [],
      }),
    ).toBeNull();
    expect(
      getRedactedMetadataCast({
        has_unredacted_speakers: false,
        metadata_speakers: ["迪奥娜", "班尼特", "菲谢尔", "米卡", "莉奈娅", "娜秋申卡", "塞琉斯"],
      }),
    ).toEqual({
      visible: ["迪奥娜", "班尼特", "菲谢尔", "米卡", "莉奈娅"],
      overflowCount: 2,
    });
  });

  it("merges same-node Traveler hero/heroine cues while preserving solo cues and building redacted minimap", () => {
    const merged = extractNodeVoiceCues([
      { source_file: "VO_AQ/VO_hero/vo_AQ001_1_hero_01", gender: 2 },
      { source_file: "VO_AQ/VO_heroine/vo_AQ001_1_heroine_01", gender: 1 },
    ]);
    expect(merged).toEqual([
      {
        voice_dir: "VO_hero/heroine",
        voice_token: "hero/heroine",
        key: "VO_hero/heroine:hero/heroine",
        label: "VO_hero/heroine",
      },
    ]);
    expect(formatVoiceCueLabel({ voice_dir: "VO_hero/heroine", voice_token: "hero/heroine" })).toBe(
      "VO_hero/heroine",
    );

    const soloHero = extractNodeVoiceCues([
      { source_file: "VO_AQ/VO_hero/vo_AQ001_2_hero_01", gender: 2 },
    ]);
    expect(soloHero.map((c) => c.label)).toEqual(["VO_hero"]);

    const soloHeroine = extractNodeVoiceCues([
      { source_file: "VO_AQ/VO_heroine/vo_AQ001_2_heroine_01", gender: 1 },
    ]);
    expect(soloHeroine.map((c) => c.label)).toEqual(["VO_heroine"]);

    const csPaired = extractNodeVoiceCues([
      { source_file: "VO_AQ/VO_CS/vo_AQ001_heroine_modal_01", gender: 1 },
      { source_file: "VO_AQ/VO_CS/vo_AQ001_hero_modal_01", gender: 2 },
    ]);
    expect(csPaired).toEqual([
      {
        voice_dir: "VO_CS",
        voice_token: "hero/heroine",
        key: "VO_CS:hero/heroine",
        label: "VO_CS/hero/heroine",
      },
    ]);

    const soloCsHero = extractNodeVoiceCues([
      { source_file: "VO_AQ/VO_CS/vo_AQ001_hero_modal_01", gender: 2 },
    ]);
    expect(soloCsHero.map((c) => c.label)).toEqual(["VO_CS/hero"]);

    const talk = {
      redacted_talk_id: 10,
      collection_id: "quest:40260",
      source_kind: "talk" as const,
      line_count: 3,
      voiced_line_count: 2,
      lines: [
        {
          seq_idx: 0,
          source_ns: 0,
          dialog_node_id: 1001,
          text_key: "1001",
          voices: [
            { source_file: "VO_EQ/VO_hero/vo_EQ001_hero_01", gender: 2 },
            { source_file: "VO_EQ/VO_heroine/vo_EQ001_heroine_01", gender: 1 },
          ],
        },
        {
          seq_idx: 1,
          source_ns: 0,
          dialog_node_id: 1002,
          text_key: "1002",
          voices: [{ source_file: "VO_EQ/VO_paimon/vo_EQ001_paimon_01", gender: 0 }],
        },
        {
          seq_idx: 2,
          source_ns: 0,
          dialog_node_id: 1003,
          text_key: "1003",
          voices: [],
        },
      ],
    };

    expect(
      redactedTalkMatchesVoiceCue(talk, {
        voice_dir: "VO_hero/heroine",
        voice_token: "hero/heroine",
      }),
    ).toBe(true);
    expect(redactedTalkMatchesVoiceCue(talk, { voice_dir: "VO_hero", voice_token: "hero" })).toBe(
      false,
    );
    expect(redactedTalkMatchesAnyVoiceCue(talk, new Set(["VO_paimon:paimon"]))).toBe(true);
    expect(redactedTalkMatchesAnyVoiceCue(talk, new Set(["VO_pingmo:pingmo"]))).toBe(false);

    const talkCues = getRedactedTalkVoiceCues(talk);
    expect(talkCues.map((c) => [c.label, c.count])).toEqual([
      ["VO_hero/heroine", 1],
      ["VO_paimon", 1],
    ]);

    const cues = [
      {
        voice_dir: "VO_paimon",
        voice_token: "paimon",
        voiced_line_count: 10,
        sample_file: "VO_EQ/VO_paimon/vo_EQ001_paimon_01",
      },
      {
        voice_dir: "VO_hero/heroine",
        voice_token: "hero/heroine",
        voiced_line_count: 5,
        sample_file: "VO_EQ/VO_hero/vo_EQ001_hero_01",
      },
    ];
    expect(resolveVoiceCueParam(cues, "VO_paimon")).toBe("VO_paimon:paimon");
    expect(resolveVoiceCueParam(cues, "vo_hero/heroine")).toBe("VO_hero/heroine:hero/heroine");
    expect(resolveVoiceCueParam(cues, "VO_unknown")).toBeNull();

    const cueColors = assignVoiceCueColors(cues, ["VO_paimon:paimon"], null);
    expect(cueColors.get("VO_paimon:paimon")).toBeDefined();
    expect(cueColors.get("VO_hero/heroine:hero/heroine")).toBeDefined();
    expect(voiceCueKey(cues[0]!)).toBe("VO_paimon:paimon");

    const questContent: QuestCollectionContent = {
      content_kind: "quest",
      locale: "CHS",
      collection_id: "quest:40260",
      quest_id: 40260,
      subquests: [
        {
          subquest_id: 4026001,
          quest_id: 40260,
          sub_order: 1,
          desc: "Step 1",
          step_desc: "",
          conversations: [],
          subtitles: [],
          redacted_talks: [talk],
        },
      ],
      unattached_redacted_talks: [
        {
          redacted_talk_id: 11,
          collection_id: "quest:40260",
          source_kind: "talk",
          line_count: 1,
          voiced_line_count: 1,
          lines: [
            {
              seq_idx: 0,
              source_ns: 0,
              dialog_node_id: 2001,
              text_key: "2001",
              voices: [{ source_file: "VO_EQ/VO_paimon/vo_EQ001_paimon_02", gender: 0 }],
            },
          ],
        },
      ],
    };
    const baseFlat = flattenBoundedScript(questContent);
    const flatRedacted = flattenRedactedScript(questContent, baseFlat.steps);
    expect(flatRedacted.allTalkIds).toEqual([10, 11]);
    expect(flatRedacted.lines).toHaveLength(4);
    expect(flatRedacted.cueLineIndices.get("VO_hero/heroine:hero/heroine")).toEqual([0]);
    expect(flatRedacted.cueLineIndices.get("VO_paimon:paimon")).toEqual([1, 3]);

    const minimap = buildRedactedMinimapModel(flatRedacted.lines, cueColors, new Set(), null);
    expect(minimap.totalVisibleLines).toBe(4);
    expect(minimap.unattachedStartFrac).toBeCloseTo(0.75);
    expect(minimap.bands.some((b) => b.color === NEUTRAL_MINIMAP_BAND_COLOR)).toBe(true);
    expect(minimap.bands.some((b) => b.speakerName === "VO_hero/heroine")).toBe(true);
  });

  it("merges per-speaker changelog chips and resolves pool text changelog filters", () => {
    const merged = mergeEntrySpeakerChips({
      added_speakers: [
        { name: "薇斯纳", line_count: 22, is_metadata_fallback: false },
        { name: "派蒙", line_count: 11, is_metadata_fallback: false },
        { name: "旅行者", line_count: 11, is_metadata_fallback: false },
        { name: "「剑灵」", line_count: 2, is_metadata_fallback: false },
        { name: "隐藏角色", line_count: 0, is_metadata_fallback: true },
      ],
      modified_speakers: [
        { name: "薇斯纳", line_count: 2, is_metadata_fallback: false },
        { name: "「体修」", line_count: 1, is_metadata_fallback: false },
        { name: "「剑灵」", line_count: 10, is_metadata_fallback: false },
        { name: "隐藏角色", line_count: 0, is_metadata_fallback: true },
      ],
    });

    expect(merged).toEqual([
      { name: "薇斯纳", addedCount: 22, modifiedCount: 2, isMetadataFallback: false },
      { name: "「剑灵」", addedCount: 2, modifiedCount: 10, isMetadataFallback: false },
      { name: "旅行者", addedCount: 11, modifiedCount: 0, isMetadataFallback: false },
      { name: "派蒙", addedCount: 11, modifiedCount: 0, isMetadataFallback: false },
      { name: "「体修」", addedCount: 0, modifiedCount: 1, isMetadataFallback: false },
      { name: "隐藏角色", addedCount: 0, modifiedCount: 0, isMetadataFallback: true },
    ]);

    expect(
      mergeEntrySpeakerChips({
        added_speakers: [{ name: "角色甲", line_count: 0, is_metadata_fallback: true }],
        modified_speakers: [{ name: "角色甲", line_count: 3, is_metadata_fallback: false }],
      }),
    ).toEqual([{ name: "角色甲", addedCount: 0, modifiedCount: 3, isMetadataFallback: false }]);

    expect(mergeEntrySpeakerChips({ added_speakers: [], modified_speakers: [] })).toEqual([]);

    expect(resolvePoolSpeakerChangelogFilter(47, 0)).toBe("added");
    expect(resolvePoolSpeakerChangelogFilter(0, 2)).toBe("modified");
    expect(resolvePoolSpeakerChangelogFilter(6, 6)).toBe("all");
    expect(resolvePoolSpeakerChangelogFilter(0, 0)).toBe("all");
  });

  it("interleaves subquest cutscene subtitles chronologically for opening, mid-step, filtered, and end-of-step slots", () => {
    const makeConv = (collectionId: string, talkId: number, seqIdx?: number): ConversationView => ({
      conversation_key: `${collectionId}/talk:${talkId}:${talkId}01:0`,
      collection_id: collectionId,
      source_kind: "talk",
      ...(seqIdx !== undefined ? { seq_idx: seqIdx } : {}),
      lines: [
        makeLine({
          conversation_key: `${collectionId}/talk:${talkId}:${talkId}01:0`,
          collection_id: collectionId,
          dialog_node_id: talkId * 100 + 1,
          speaker_name: "派蒙",
        }),
      ],
    });
    const makeSub = (
      cutsceneId: number,
      textKey: string,
      afterConvSeqIdx?: number | null,
      overrides: Partial<SubtitleView> = {},
    ): SubtitleView => ({
      cutscene_id: cutsceneId,
      text_key: textKey,
      text: textKey,
      ...(afterConvSeqIdx !== undefined ? { after_conv_seq_idx: afterConvSeqIdx } : {}),
      ...overrides,
    });
    const timelineKeys = (
      convs: readonly ConversationView[],
      subs: readonly SubtitleView[],
    ): string[] => interleaveSubquestContent(convs, subs).map((item) => item.key);

    expect(interleaveSubquestContent([], [])).toEqual([]);

    const openingConvs = [makeConv("quest:7017", 701714, 14), makeConv("quest:7017", 701715, 15)];
    const openingSubs = [
      makeSub(70171401, "CS_70171401_01", -1),
      makeSub(70171401, "CS_70171401_02", -1),
    ];
    expect(timelineKeys(openingConvs, openingSubs)).toEqual([
      "sub:70171401:CS_70171401_01",
      "sub:70171401:CS_70171401_02",
      "conv:quest:7017/talk:701714:70171401:0",
      "conv:quest:7017/talk:701715:70171501:0",
    ]);

    const endConvs = [makeConv("quest:6020", 602008, 8), makeConv("quest:6020", 602009, 9)];
    const endSubs = [
      makeSub(602009, "CS_602009_01", null),
      makeSub(602009, "CS_602009_02", undefined),
    ];
    expect(timelineKeys(endConvs, endSubs)).toEqual([
      "conv:quest:6020/talk:602008:60200801:0",
      "conv:quest:6020/talk:602009:60200901:0",
      "sub:602009:CS_602009_01",
      "sub:602009:CS_602009_02",
    ]);

    const omittedZeroConvs = [makeConv("quest:1", 101), makeConv("quest:1", 102, 1)];
    expect(timelineKeys(omittedZeroConvs, [makeSub(1001, "CS_AFTER_0", 0)])).toEqual([
      "conv:quest:1/talk:101:10101:0",
      "sub:1001:CS_AFTER_0",
      "conv:quest:1/talk:102:10201:0",
    ]);

    const multiSlotConvs = [
      makeConv("quest:7017", 1, 2),
      makeConv("quest:7017", 2, 3),
      makeConv("quest:7017", 3, 4),
    ];
    const multiSlotSubs = [
      makeSub(10, "OPEN_A", -1),
      makeSub(11, "OPEN_B", -1),
      makeSub(20, "AFTER_2_LINE_1", 2),
      makeSub(20, "AFTER_2_LINE_2", 2),
      makeSub(21, "AFTER_2_SECOND_CS", 2),
      makeSub(30, "AFTER_3", 3),
      makeSub(40, "END_NULL", null),
      makeSub(41, "END_UNDEF"),
    ];
    expect(timelineKeys(multiSlotConvs, multiSlotSubs)).toEqual([
      "sub:10:OPEN_A",
      "sub:11:OPEN_B",
      "conv:quest:7017/talk:1:101:0",
      "sub:20:AFTER_2_LINE_1",
      "sub:20:AFTER_2_LINE_2",
      "sub:21:AFTER_2_SECOND_CS",
      "conv:quest:7017/talk:2:201:0",
      "sub:30:AFTER_3",
      "conv:quest:7017/talk:3:301:0",
      "sub:40:END_NULL",
      "sub:41:END_UNDEF",
    ]);

    const filteredMidConvs = [makeConv("quest:7017", 1, 2), makeConv("quest:7017", 4, 6)];
    const filteredMidSubs = [
      makeSub(31, "AFTER_5_FILTERED", 5),
      makeSub(30, "AFTER_3_FILTERED_A", 3),
      makeSub(30, "AFTER_3_FILTERED_B", 3),
      makeSub(40, "END_AFTER_ALL", null),
    ];
    expect(timelineKeys(filteredMidConvs, filteredMidSubs)).toEqual([
      "conv:quest:7017/talk:1:101:0",
      "sub:30:AFTER_3_FILTERED_A",
      "sub:30:AFTER_3_FILTERED_B",
      "sub:31:AFTER_5_FILTERED",
      "conv:quest:7017/talk:4:401:0",
      "sub:40:END_AFTER_ALL",
    ]);

    const filteredEarlyConvs = [makeConv("quest:7017", 3, 5), makeConv("quest:7017", 4, 6)];
    const filteredEarlySubs = [
      makeSub(22, "AFTER_2_NO_EARLIER", 2),
      makeSub(10, "OPENING", -1),
      makeSub(40, "END", null),
    ];
    expect(timelineKeys(filteredEarlyConvs, filteredEarlySubs)).toEqual([
      "sub:10:OPENING",
      "sub:22:AFTER_2_NO_EARLIER",
      "conv:quest:7017/talk:3:301:0",
      "conv:quest:7017/talk:4:401:0",
      "sub:40:END",
    ]);

    expect(
      timelineKeys(
        [],
        [makeSub(40, "END", null), makeSub(30, "MID_3", 3), makeSub(10, "OPEN", -1)],
      ),
    ).toEqual(["sub:10:OPEN", "sub:30:MID_3", "sub:40:END"]);

    expect(timelineKeys(openingConvs, [])).toEqual([
      "conv:quest:7017/talk:701714:70171401:0",
      "conv:quest:7017/talk:701715:70171501:0",
    ]);

    const questWithMidCutscene: QuestCollectionContent = {
      content_kind: "quest",
      locale: "CHS",
      collection_id: "quest:7017",
      quest_id: 7017,
      subquests: [
        {
          subquest_id: 701713,
          quest_id: 7017,
          sub_order: 13,
          desc: "见证仪式",
          step_desc: "",
          conversations: [],
          subtitles: [],
        },
        {
          subquest_id: 701714,
          quest_id: 7017,
          sub_order: 14,
          desc: "见证仪式",
          step_desc: "",
          conversations: openingConvs,
          subtitles: [
            makeSub(70171401, "CS_OPEN", -1, { change: { kind: "added" } }),
            makeSub(70171402, "CS_MID", 14),
            makeSub(70171403, "CS_END", null),
          ],
        },
      ],
    };
    const flat = flattenBoundedScript(questWithMidCutscene);
    expect(flat.steps).toHaveLength(1);
    expect(flat.steps[0]!.subquestIds).toEqual([701713, 701714]);
    expect(flat.lines.map((line) => line.globalIndex)).toEqual([0, 1]);
    expect(flat.outline[0]?.subtitleCount).toBe(3);
    expect(flat.changedSubtitles).toEqual([
      { domId: "subtitle-70171401-CS_OPEN", subquestId: 701714, changeKind: "added" },
    ]);
    const stepTimeline = interleaveSubquestContent(
      flat.steps[0]!.conversations,
      flat.steps[0]!.subtitles,
    );
    expect(stepTimeline.map((item) => item.key)).toEqual([
      "sub:70171401:CS_OPEN",
      "conv:quest:7017/talk:701714:70171401:0",
      "sub:70171402:CS_MID",
      "conv:quest:7017/talk:701715:70171501:0",
      "sub:70171403:CS_END",
    ]);
  });
});
