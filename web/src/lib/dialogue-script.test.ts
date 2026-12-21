import { describe, expect, it } from "vitest";

import type {
  CollectionSpeakerBreakdown,
  DialogueChangelogEntry,
  DialogueLineView,
  QuestCollectionContent,
} from "@/generated/types";
import {
  assignSpeakerColors,
  buildMinimapModel,
  buildSpeakerSparklines,
  computeSpeakerVoicedBarPercents,
  flattenBoundedScript,
  formatVoiceCueLabel,
  groupChangelogEntries,
  groupConversationLines,
  matchesSpeakerQuery,
  NEUTRAL_MINIMAP_BAND_COLOR,
  orderVoiceRefs,
  parseVoiceCueToken,
  prepareConversationLines,
  redactedTalkMatchesVoiceCue,
  shouldAutoExpandRedactedTalk,
  shouldInitiallyExpandRedactedTalk,
  splitVoicePath,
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
    expect(parseVoiceCueToken("VO_LQ\\VO_kinich\\vo_KLQ001_1_kinich_01.wem")).toEqual([
      "VO_kinich",
      "kinich",
    ]);
    expect(parseVoiceCueToken("VO_WQ/VO_NPC/NPC_natlan/vo_WQ001_1_nervousthin_02a.wem")).toEqual([
      "VO_NPC",
      "nervousthin",
    ]);
    expect(parseVoiceCueToken("VO_AQ\\VO_CS\\vo_AQ001_paimon_modal_01.wem")).toEqual([
      "VO_CS",
      "paimon",
    ]);
    expect(parseVoiceCueToken("VO_COOP\\vo_noelle_01.wem")).toEqual(["VO_COOP", "noelle"]);
    expect(parseVoiceCueToken("standalone_hero_03.wem")).toEqual(["", "hero"]);
    expect(parseVoiceCueToken("")).toEqual(["", ""]);

    const talk = {
      lines: [
        {
          seq_idx: 0,
          source_ns: 0,
          dialog_node_id: 1001,
          text_key: "1001",
          voices: [{ source_file: "VO_LQ\\VO_kinich\\vo_KLQ001_1_kinich_01.wem" }],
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
    const single = [{ source_file: "VO_AQ\\VO_paimon\\vo_01.wem", gender: 0 }];
    expect(orderVoiceRefs(single)).toEqual(single);

    const reversedSibling = [
      { source_file: "VO_AQ\\VO_hero\\vo_ZDAQ7037_27_aether_01.wem", gender: 1 },
      { source_file: "VO_AQ\\VO_heroine\\vo_ZDAQ7037_27_lumine_01.wem", gender: 2 },
    ];
    expect(orderVoiceRefs(reversedSibling)).toEqual([
      { source_file: "VO_AQ\\VO_heroine\\vo_ZDAQ7037_27_lumine_01.wem", gender: 2 },
      { source_file: "VO_AQ\\VO_hero\\vo_ZDAQ7037_27_aether_01.wem", gender: 1 },
    ]);

    const untaggedTakes = [
      { source_file: "VO_AQ\\VO_npc\\take_b.wem", gender: 0 },
      { source_file: "VO_AQ\\VO_npc\\take_a.wem", gender: 0 },
    ];
    expect(orderVoiceRefs(untaggedTakes)).toEqual(untaggedTakes);

    expect(splitVoicePath("VO_AQ\\VO_hero\\vo_ZDAQ7037_27_hero_01.wem")).toEqual({
      dir: "VO_AQ\\VO_hero\\",
      filename: "vo_ZDAQ7037_27_hero_01.wem",
    });
    expect(splitVoicePath("VO_WQ/VO_NPC/vo_test_01.wem")).toEqual({
      dir: "VO_WQ/VO_NPC/",
      filename: "vo_test_01.wem",
    });
    expect(splitVoicePath("standalone.wem")).toEqual({
      dir: "",
      filename: "standalone.wem",
    });
  });
});
