import { describe, expect, it } from "vitest";

import type { FlatScriptLine } from "@/lib/dialogue-script.ts";
import {
  resolveSpeakerChangeLandingTarget,
  resolveSpeakerMatchIndex,
  resolveSpeakerToggleTransition,
  type ChangeJumpTarget,
} from "@/pages/DialogueCollection.svelte";

describe("dialogue speaker highlight transitions", () => {
  it("auto-scrolls on 0 -> 1 from cast sidebar without closing mobile drawer", () => {
    expect(resolveSpeakerToggleTransition([], "派蒙", "cast-sidebar")).toEqual({
      nextSpeakers: ["派蒙"],
      isFirstHighlight: true,
      shouldAutoScroll: true,
      shouldCloseMobileDrawer: false,
      shouldSyncMatchToAnchor: false,
      removedSpeaker: null,
    });
  });

  it("auto-scrolls and auto-closes mobile drawer on 0 -> 1 from cast drawer", () => {
    expect(resolveSpeakerToggleTransition([], "派蒙", "cast-drawer")).toEqual({
      nextSpeakers: ["派蒙"],
      isFirstHighlight: true,
      shouldAutoScroll: true,
      shouldCloseMobileDrawer: true,
      shouldSyncMatchToAnchor: false,
      removedSpeaker: null,
    });
  });

  it("does not scroll or close drawer on 1 -> 2 multi-select or deselect", () => {
    expect(resolveSpeakerToggleTransition(["派蒙"], "旅行者", "cast-sidebar")).toEqual({
      nextSpeakers: ["派蒙", "旅行者"],
      isFirstHighlight: false,
      shouldAutoScroll: false,
      shouldCloseMobileDrawer: false,
      shouldSyncMatchToAnchor: false,
      removedSpeaker: null,
    });

    expect(resolveSpeakerToggleTransition(["派蒙"], "旅行者", "cast-drawer")).toEqual({
      nextSpeakers: ["派蒙", "旅行者"],
      isFirstHighlight: false,
      shouldAutoScroll: false,
      shouldCloseMobileDrawer: false,
      shouldSyncMatchToAnchor: false,
      removedSpeaker: null,
    });

    const afterRemove = resolveSpeakerToggleTransition(["派蒙", "旅行者"], "派蒙", "cast-drawer");
    expect(afterRemove).toEqual({
      nextSpeakers: ["旅行者"],
      isFirstHighlight: false,
      shouldAutoScroll: false,
      shouldCloseMobileDrawer: false,
      shouldSyncMatchToAnchor: false,
      removedSpeaker: "派蒙",
    });

    const cleared = resolveSpeakerToggleTransition(afterRemove.nextSpeakers, "旅行者", "chip");
    expect(cleared).toEqual({
      nextSpeakers: [],
      isFirstHighlight: false,
      shouldAutoScroll: false,
      shouldCloseMobileDrawer: false,
      shouldSyncMatchToAnchor: false,
      removedSpeaker: "旅行者",
    });

    expect(resolveSpeakerToggleTransition(cleared.nextSpeakers, "派蒙", "cast-drawer")).toEqual({
      nextSpeakers: ["派蒙"],
      isFirstHighlight: true,
      shouldAutoScroll: true,
      shouldCloseMobileDrawer: true,
      shouldSyncMatchToAnchor: false,
      removedSpeaker: null,
    });
  });

  it("syncs match index without scrolling on 0 -> 1 from inline popover only", () => {
    expect(resolveSpeakerToggleTransition([], "派蒙", "inline-popover")).toEqual({
      nextSpeakers: ["派蒙"],
      isFirstHighlight: true,
      shouldAutoScroll: false,
      shouldCloseMobileDrawer: false,
      shouldSyncMatchToAnchor: true,
      removedSpeaker: null,
    });

    expect(resolveSpeakerToggleTransition(["派蒙"], "旅行者", "inline-popover")).toEqual({
      nextSpeakers: ["派蒙", "旅行者"],
      isFirstHighlight: false,
      shouldAutoScroll: false,
      shouldCloseMobileDrawer: false,
      shouldSyncMatchToAnchor: false,
      removedSpeaker: null,
    });

    expect(resolveSpeakerToggleTransition(["派蒙"], "派蒙", "inline-popover")).toEqual({
      nextSpeakers: [],
      isFirstHighlight: false,
      shouldAutoScroll: false,
      shouldCloseMobileDrawer: false,
      shouldSyncMatchToAnchor: false,
      removedSpeaker: "派蒙",
    });
  });

  it("resolves exact convKey and nodeId index in visible matches with 0 fallback", () => {
    const matches = [
      { convKey: "quest:1/talk:1:100:0", nodeId: 500 },
      { convKey: "quest:1/talk:1:100:0", nodeId: 501 },
      { convKey: "quest:1/talk:2:500:0", nodeId: 500 },
      { convKey: "quest:1/talk:2:500:0", nodeId: 502 },
    ];

    expect(
      resolveSpeakerMatchIndex(matches, { convKey: "quest:1/talk:1:100:0", nodeId: 500 }),
    ).toBe(0);
    expect(
      resolveSpeakerMatchIndex(matches, { convKey: "quest:1/talk:2:500:0", nodeId: 500 }),
    ).toBe(2);
    expect(
      resolveSpeakerMatchIndex(matches, { convKey: "quest:1/talk:2:500:0", nodeId: 502 }),
    ).toBe(3);
    expect(
      resolveSpeakerMatchIndex(matches, { convKey: "quest:1/talk:3:999:0", nodeId: 500 }),
    ).toBe(0);
    expect(
      resolveSpeakerMatchIndex(matches, { convKey: "quest:1/talk:1:100:0", nodeId: 999 }),
    ).toBe(0);
    expect(resolveSpeakerMatchIndex(matches, null)).toBe(0);
    expect(resolveSpeakerMatchIndex(matches, undefined)).toBe(0);
    expect(resolveSpeakerMatchIndex([], { convKey: "quest:1/talk:1:100:0", nodeId: 500 })).toBe(0);
  });

  it("lands on the speaker's first changed line and syncs change index when changes=1 and speaker are combined", () => {
    const makeFlat = (
      globalIndex: number,
      convKey: string,
      nodeId: number,
      changeKind: "added" | "modified" | null,
    ): FlatScriptLine => ({
      globalIndex,
      convKey,
      nodeId,
      line: {
        conversation_key: convKey,
        collection_id: "quest:70100",
        seq_idx: globalIndex,
        dialog_node_id: nodeId,
        text_key: String(nodeId),
        text: "text",
        speaker_name: "薇斯纳",
      },
      subquestId: null,
      subquestLabel: null,
      isUnattached: false,
      changeKind,
    });

    const speakerMatches: readonly FlatScriptLine[] = [
      makeFlat(0, "quest:70100/talk:1:100:0", 100, null),
      makeFlat(3, "quest:70100/talk:1:100:0", 103, null),
      makeFlat(10, "quest:70100/talk:2:100:0", 100, "added"),
      makeFlat(12, "quest:70100/talk:2:100:0", 102, "modified"),
    ];
    const changeTargets: readonly ChangeJumpTarget[] = [
      { kind: "line", convKey: "quest:70100/talk:1:100:0", nodeId: 100 },
      { kind: "line", convKey: "quest:70100/talk:1:100:0", nodeId: 101 },
      { kind: "line", convKey: "quest:70100/talk:2:100:0", nodeId: 100 },
      { kind: "line", convKey: "quest:70100/talk:2:100:0", nodeId: 102 },
      { kind: "subtitle", domId: "subtitle-1-999" },
    ];

    const landed = resolveSpeakerChangeLandingTarget(speakerMatches, changeTargets);
    expect(landed).toEqual({
      matchIdx: 2,
      changeIdx: 2,
      match: speakerMatches[2],
    });

    const unchangedMatches: readonly FlatScriptLine[] = [
      makeFlat(0, "quest:70100/talk:1:100:0", 100, null),
      makeFlat(1, "quest:70100/talk:1:100:0", 101, null),
    ];
    expect(resolveSpeakerChangeLandingTarget(unchangedMatches, changeTargets)).toEqual({
      matchIdx: 0,
      changeIdx: null,
      match: unchangedMatches[0],
    });

    expect(resolveSpeakerChangeLandingTarget([], changeTargets)).toBeNull();
  });
});
