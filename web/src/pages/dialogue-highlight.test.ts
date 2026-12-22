import { describe, expect, it } from "vitest";

import {
  resolveSpeakerMatchIndex,
  resolveSpeakerToggleTransition,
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
});
