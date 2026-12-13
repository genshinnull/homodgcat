import { describe, expect, it } from "vitest";

import type { KeyHistoryEntry, VersionOption } from "@/generated/types";
import {
  buildHistoryTimelineBands,
  parseVersionCode,
  resolveSpanIntervals,
} from "@/lib/history-timeline";

const VERSIONS: readonly VersionOption[] = [
  { label: "1.5", channel: "REL" },
  { label: "1.6", channel: "REL" },
  { label: "2.0", channel: "REL" },
  { label: "2.4", channel: "REL" },
  { label: "2.5", channel: "REL" },
  { label: "2.6", channel: "REL" },
  { label: "2.7", channel: "REL" },
  { label: "2.8", channel: "REL" },
  { label: "3.2", channel: "REL" },
  { label: "3.3", channel: "REL" },
  { label: "3.4", channel: "REL" },
  { label: "3.5", channel: "REL" },
  { label: "3.7", channel: "REL" },
  { label: "3.8", channel: "REL" },
  { label: "4.0", channel: "REL" },
  { label: "4.2", channel: "REL" },
  { label: "4.4", channel: "REL" },
  { label: "4.5", channel: "REL" },
  { label: "4.6", channel: "REL" },
  { label: "4.7", channel: "REL" },
  { label: "4.8", channel: "REL" },
  { label: "5.0", channel: "REL" },
  { label: "5.3", channel: "REL" },
  { label: "5.4", channel: "REL" },
  { label: "6.1", channel: "REL" },
  { label: "6.4", channel: "REL" },
  { label: "6.6", channel: "REL" },
  { label: "6.7", channel: "REL" },
  { label: "7.0", channel: "REL" },
  { label: "7.1", channel: "REL" },
  { label: "7.2", channel: "REL" },
  { label: "7.2.50", channel: "BETA" },
  { label: "7.2.52", channel: "BETA" },
  { label: "7.2.54", channel: "BETA" },
];

function makeEntry(
  docId: number,
  pairFirstSeen: string,
  versionSpans: string,
  overrides: Partial<KeyHistoryEntry> = {},
): KeyHistoryEntry {
  return {
    doc_id: docId,
    text: `text-${docId}`,
    rubies: [],
    pair_first_seen: pairFirstSeen,
    version_spans: versionSpans,
    in_latest_rel: false,
    in_latest_beta: false,
    ...overrides,
  };
}

describe("history-timeline", () => {
  it("parses version codes and resolves span intervals including discontinuous entries", () => {
    expect(parseVersionCode("4.8")).toBe(40800);
    expect(parseVersionCode("5.0")).toBe(50000);
    expect(parseVersionCode("7.2.54")).toBe(70254);
    expect(parseVersionCode("invalid")).toBe(-1);

    const indexMap = new Map(VERSIONS.map((v, i) => [v.label, i]));
    const rotating = makeEntry(1, "3.7", "3.7, 4.2, 4.4");
    expect(resolveSpanIntervals(rotating, indexMap)).toEqual([
      {
        startLabel: "3.7",
        endLabel: "3.7",
        startIdx: indexMap.get("3.7"),
        endIdx: indexMap.get("3.7"),
      },
      {
        startLabel: "4.2",
        endLabel: "4.2",
        startIdx: indexMap.get("4.2"),
        endIdx: indexMap.get("4.2"),
      },
      {
        startLabel: "4.4",
        endLabel: "4.4",
        startIdx: indexMap.get("4.4"),
        endIdx: indexMap.get("4.4"),
      },
    ]);
  });

  it("aligns exact 1:1 multi-version timelines cleanly (3346531533 shape)", () => {
    const chs: KeyHistoryEntry[] = [
      makeEntry(4, "5.4", "5.4-7.2", { in_latest_rel: true, in_latest_beta: true }),
      makeEntry(3, "4.5", "4.5-5.3"),
      makeEntry(2, "2.8", "2.8-4.4"),
      makeEntry(1, "1.5", "1.5-2.7"),
    ];
    const en: KeyHistoryEntry[] = [
      makeEntry(14, "5.4", "5.4-7.2", { in_latest_rel: true, in_latest_beta: true }),
      makeEntry(13, "4.5", "4.5-5.3"),
      makeEntry(12, "2.8", "2.8-4.4"),
      makeEntry(11, "1.5", "1.5-2.7"),
    ];

    const bands = buildHistoryTimelineBands(chs, en, VERSIONS, "REL");
    expect(bands).toHaveLength(4);
    expect(bands.map((b) => b.kind)).toEqual(["aligned", "aligned", "aligned", "aligned"]);
    expect(bands.every((b) => b.kind === "aligned" && b.exactSpanMatch)).toBe(true);
    expect(bands.map((b) => (b.kind === "aligned" ? b.primary.pair_first_seen : ""))).toEqual([
      "5.4",
      "4.5",
      "2.8",
      "1.5",
    ]);
    if (bands[0]?.kind === "aligned") {
      expect(bands[0].primaryPrev?.doc_id).toBe(3);
      expect(bands[0].secondaryPrev?.doc_id).toBe(13);
    }
    if (bands[3]?.kind === "aligned") {
      expect(bands[3].primaryPrev).toBeNull();
      expect(bands[3].secondaryPrev).toBeNull();
    }
  });

  it("clusters subset timelines into staggered + aligned bands (3353906890 shape)", () => {
    const chs: KeyHistoryEntry[] = [
      makeEntry(3, "7.2", "7.2", { in_latest_rel: true, in_latest_beta: true }),
      makeEntry(2, "7.1", "7.1"),
      makeEntry(1, "7.0", "7.0"),
    ];
    const en: KeyHistoryEntry[] = [
      makeEntry(12, "7.1", "7.1-7.2", { in_latest_rel: true, in_latest_beta: true }),
      makeEntry(11, "7.0", "7.0"),
    ];

    const bands = buildHistoryTimelineBands(chs, en, VERSIONS, "REL");
    expect(bands).toHaveLength(2);
    expect(bands[0]?.kind).toBe("staggered");
    if (bands[0]?.kind === "staggered") {
      expect(bands[0].primaryItems.map((item) => item.entry.pair_first_seen)).toEqual([
        "7.2",
        "7.1",
      ]);
      expect(bands[0].secondaryItems.map((item) => item.entry.pair_first_seen)).toEqual(["7.1"]);
      expect(
        bands[0].chronological.map((item) => `${item.side}:${item.entry.pair_first_seen}`),
      ).toEqual(["primary:7.2", "secondary:7.1", "primary:7.1"]);
    }
    expect(bands[1]?.kind).toBe("aligned");
    if (bands[1]?.kind === "aligned") {
      expect(bands[1].exactSpanMatch).toBe(true);
      expect(bands[1].primary.pair_first_seen).toBe("7.0");
      expect(bands[1].secondary.pair_first_seen).toBe("7.0");
    }
  });

  it("cuts alternating 1:N and N:1 clusters at shared sync boundaries (1086121338 shape)", () => {
    const chs: KeyHistoryEntry[] = [
      makeEntry(3, "2.6", "2.6-6.6"),
      makeEntry(2, "2.5", "2.5"),
      makeEntry(1, "1.6", "1.6-2.4"),
    ];
    const en: KeyHistoryEntry[] = [
      makeEntry(13, "4.5", "4.5-6.6"),
      makeEntry(12, "2.6", "2.6-4.4"),
      makeEntry(11, "1.6", "1.6-2.5"),
    ];

    const bands = buildHistoryTimelineBands(chs, en, VERSIONS, "REL");
    expect(bands).toHaveLength(2);
    expect(bands[0]?.kind).toBe("staggered");
    expect(bands[1]?.kind).toBe("staggered");
    if (bands[0]?.kind === "staggered" && bands[1]?.kind === "staggered") {
      expect(bands[0].primaryItems).toHaveLength(1);
      expect(bands[0].secondaryItems).toHaveLength(2);
      expect(bands[1].primaryItems).toHaveLength(2);
      expect(bands[1].secondaryItems).toHaveLength(1);
    }
  });

  it("clusters crossing staircases into M:N while keeping separate 1:1 bands above (1158810936 shape)", () => {
    const chs: KeyHistoryEntry[] = [
      makeEntry(4, "4.6", "4.6-4.7"),
      makeEntry(3, "4.2", "4.2-4.4"),
      makeEntry(2, "3.5", "3.5-4.0"),
      makeEntry(1, "2.8", "2.8-3.4"),
    ];
    const en: KeyHistoryEntry[] = [
      makeEntry(14, "4.6", "4.6-4.7"),
      makeEntry(13, "4.2", "4.2-4.4"),
      makeEntry(12, "3.3", "3.3-4.0"),
      makeEntry(11, "2.8", "2.8-3.2"),
    ];

    const bands = buildHistoryTimelineBands(chs, en, VERSIONS, "REL");
    expect(bands).toHaveLength(3);
    expect(bands[0]?.kind).toBe("aligned");
    expect(bands[1]?.kind).toBe("aligned");
    expect(bands[2]?.kind).toBe("staggered");
    if (bands[2]?.kind === "staggered") {
      expect(bands[2].primaryItems).toHaveLength(2);
      expect(bands[2].secondaryItems).toHaveLength(2);
    }
  });

  it("coalesces consecutive one-sided BETA entries without losing 1:1 sync (1671872856 shape)", () => {
    const chs: KeyHistoryEntry[] = [
      makeEntry(3, "7.2.54", "7.2.54", { in_latest_beta: true }),
      makeEntry(2, "7.2.50", "7.2.50-7.2.52"),
      makeEntry(1, "7.0", "7.0-7.2"),
    ];
    const en: KeyHistoryEntry[] = [makeEntry(13, "7.2.54", "7.2.54", { in_latest_beta: true })];

    const bands = buildHistoryTimelineBands(chs, en, VERSIONS, "BETA");
    expect(bands).toHaveLength(2);
    expect(bands[0]?.kind).toBe("aligned");
    if (bands[0]?.kind === "aligned") {
      expect(bands[0].exactSpanMatch).toBe(true);
      expect(bands[0].primary.pair_first_seen).toBe("7.2.54");
    }
    expect(bands[1]?.kind).toBe("staggered");
    if (bands[1]?.kind === "staggered") {
      expect(bands[1].primaryItems.map((item) => item.entry.pair_first_seen)).toEqual([
        "7.2.50",
        "7.0",
      ]);
      expect(bands[1].secondaryItems).toHaveLength(0);
    }
  });

  it("marks mismatched 1:1 debut spans with exactSpanMatch false and keeps rotating keys at debut", () => {
    const mismatched = buildHistoryTimelineBands(
      [makeEntry(2, "4.8", "4.8-5.3")],
      [makeEntry(12, "5.0", "5.0-5.3")],
      VERSIONS,
      "REL",
    );
    expect(mismatched).toHaveLength(1);
    expect(mismatched[0]?.kind).toBe("aligned");
    if (mismatched[0]?.kind === "aligned") {
      expect(mismatched[0].exactSpanMatch).toBe(false);
    }

    const rotatingBands = buildHistoryTimelineBands(
      [makeEntry(2, "4.0", "4.0"), makeEntry(1, "3.7", "3.7, 4.2, 4.4")],
      [makeEntry(12, "4.0", "4.0"), makeEntry(11, "3.7", "3.7")],
      VERSIONS,
      "REL",
    );
    expect(rotatingBands).toHaveLength(2);
    expect(rotatingBands[0]?.kind).toBe("aligned");
    expect(rotatingBands[1]?.kind).toBe("aligned");
    if (rotatingBands[0]?.kind === "aligned" && rotatingBands[1]?.kind === "aligned") {
      expect(rotatingBands[0].exactSpanMatch).toBe(true);
      expect(rotatingBands[0].primary.pair_first_seen).toBe("4.0");
      expect(rotatingBands[1].exactSpanMatch).toBe(false);
      expect(rotatingBands[1].primary.version_spans).toBe("3.7, 4.2, 4.4");
    }
  });

  it("clusters discontinuous gap spans by exact multi-segment overlap (1018301078 and 11878236 shapes)", () => {
    const gapBands = buildHistoryTimelineBands(
      [makeEntry(2, "6.7", "6.7-7.2", { in_latest_rel: true }), makeEntry(1, "6.1", "6.1-6.4")],
      [makeEntry(11, "6.1", "6.1-6.4, 6.7-7.2", { in_latest_rel: true })],
      VERSIONS,
      "REL",
    );
    expect(gapBands).toHaveLength(1);
    expect(gapBands[0]?.kind).toBe("staggered");
    if (gapBands[0]?.kind === "staggered") {
      expect(gapBands[0].primaryItems.map((item) => item.entry.pair_first_seen)).toEqual([
        "6.7",
        "6.1",
      ]);
      expect(gapBands[0].secondaryItems.map((item) => item.entry.version_spans)).toEqual([
        "6.1-6.4, 6.7-7.2",
      ]);
    }

    const betaGapAligned = buildHistoryTimelineBands(
      [makeEntry(1, "5.0", "5.0-6.4, 6.7-7.2.54", { in_latest_beta: true })],
      [makeEntry(11, "7.2.50", "7.2.50-7.2.54", { in_latest_beta: true })],
      VERSIONS,
      "BETA",
    );
    expect(betaGapAligned).toHaveLength(1);
    expect(betaGapAligned[0]?.kind).toBe("aligned");
    if (betaGapAligned[0]?.kind === "aligned") {
      expect(betaGapAligned[0].exactSpanMatch).toBe(false);
    }
  });

  it("filters out BETA versions when indexing on REL channel vs BETA channel", () => {
    const interleavedVersions: readonly VersionOption[] = [
      { label: "6.4", channel: "REL" },
      { label: "6.4.50", channel: "BETA" },
      { label: "6.7", channel: "REL" },
    ];
    const relBands = buildHistoryTimelineBands(
      [makeEntry(1, "6.4", "6.4")],
      [makeEntry(11, "6.7", "6.7")],
      interleavedVersions,
      "REL",
    );
    const betaBands = buildHistoryTimelineBands(
      [makeEntry(1, "6.4", "6.4")],
      [makeEntry(11, "6.7", "6.7")],
      interleavedVersions,
      "BETA",
    );
    expect(relBands[0]?.kind).toBe("staggered");
    expect(relBands[1]?.kind).toBe("staggered");
    expect(betaBands[0]?.kind).toBe("staggered");
    expect(betaBands[1]?.kind).toBe("staggered");
    if (
      relBands[0]?.kind === "staggered" &&
      relBands[1]?.kind === "staggered" &&
      betaBands[0]?.kind === "staggered" &&
      betaBands[1]?.kind === "staggered"
    ) {
      expect(relBands[0].secondaryItems[0]?.maxEndIdx).toBe(1);
      expect(relBands[1].primaryItems[0]?.maxEndIdx).toBe(0);
      expect(betaBands[0].secondaryItems[0]?.maxEndIdx).toBe(2);
      expect(betaBands[1].primaryItems[0]?.maxEndIdx).toBe(0);
    }
  });
});
