import { describe, expect, it } from "vitest";

import type { VersionOption } from "@/generated/types";
import type { ExcelLocaleAnnotations } from "@/lib/excel-client-cache.ts";
import * as era from "@/lib/excel-era.ts";
import {
  buildExcelJsonIndex,
  findDisplayRowForLine,
  searchExcelJson,
} from "@/lib/excel-json-index.ts";
import { is, no, ok, same } from "@/test-helpers.ts";

const VERSIONS: readonly VersionOption[] = [
  { label: "0.9", channel: "REL", seq_idx: 0 },
  { label: "1.4", channel: "REL", seq_idx: 1 },
  { label: "2.4", channel: "REL", seq_idx: 2 },
  { label: "2.8", channel: "REL", seq_idx: 3 },
  { label: "6.5", channel: "REL", seq_idx: 4 },
  { label: "6.7", channel: "REL", seq_idx: 5 },
  { label: "7.3", channel: "REL", seq_idx: 6 },
  { label: "7.3.52", channel: "BETA", seq_idx: 7 },
];

const SAMPLE_JSON = [
  "[",
  "  {",
  '    "id": 1001,',
  '    "nameTextMapHash": 101,',
  '    "descTextMapHash": 102',
  "  },",
  "  {",
  '    "id": 1002,',
  '    "nameTextMapHash": 201',
  "  },",
  "  {",
  '    "id": 1003,',
  '    "flag": true',
  "  },",
  "  {",
  '    "id": 1004,',
  '    "nameTextMapHash": 401,',
  '    "descTextMapHash": 402',
  "  }",
  "]",
].join("\n");

function mkAnnotations(
  entries: readonly (readonly [line: number, key: string, text: string, seq?: number])[],
): ExcelLocaleAnnotations {
  const lines = Int32Array.from(entries.map(([ln]) => ln));
  const keys = entries.map(([, k]) => k);
  const texts: Record<string, string> = {};
  const valueFirstSeenSeqs: Record<string, number> = {};
  for (const [, k, t, s] of entries) {
    texts[k] = t;
    if (s !== undefined) valueFirstSeenSeqs[k] = s;
  }
  return {
    key: "sha:REL:Test:CHS",
    filename: "TestExcelConfigData",
    channel: "REL",
    locale: "CHS",
    lines,
    keys,
    texts,
    valueFirstSeenSeqs,
    lineToIndex: new Map(entries.map(([ln], i) => [ln, i])),
  };
}

describe("excel-era helpers", () => {
  it("parses major versions, computes 5-stop color segments, age ratios, and sqrt bar scaling", () => {
    same(["0.9", "1.4", "2.8", "7.3.52", "bad"].map(era.majorEraFromLabel), [0, 1, 2, 7, -1]);
    is(era.computeAgeRatio(2, 2, 7), 0);
    is(era.computeAgeRatio(7, 2, 7), 1);
    is(era.computeAgeRatio(1, 2, 7), 0);
    is(era.computeAgeRatio(9, 2, 7), 1);
    is(era.computeAgeRatio(5, 5, 5), 1);
    is(era.computeAgeRatio(5, null, null), 1);
    expect(era.computeAgeRatio(4, 2, 6)).toBeCloseTo(0.5);

    same(era.debutColorStop(-0.2), { seg: 0, mixPct: 0 });
    same(era.debutColorStop(0), { seg: 0, mixPct: 0 });
    same(era.debutColorStop(0.125), { seg: 0, mixPct: 50 });
    same(era.debutColorStop(0.25), { seg: 1, mixPct: 0 });
    same(era.debutColorStop(0.5), { seg: 2, mixPct: 0 });
    same(era.debutColorStop(0.6), { seg: 2, mixPct: 40 });
    same(era.debutColorStop(0.75), { seg: 3, mixPct: 0 });
    same(era.debutColorStop(1), { seg: 3, mixPct: 100 });
    same(era.debutColorStop(1.5), { seg: 3, mixPct: 100 });

    is(era.computeEraBarHeightPct(0, 100), 0);
    is(era.computeEraBarHeightPct(10, 0), 0);
    is(era.computeEraBarHeightPct(11209, 11209), 100);
    is(era.computeEraBarHeightPct(200, 11209), 14);
    is(era.computeEraBarHeightPct(1300, 11209), 34);
    is(era.computeEraBarHeightPct(2500, 10000), 50);
  });

  it("computes max value_first_seen_seq per record, populated span, histogram buckets, and axis ticks", () => {
    const index = buildExcelJsonIndex(SAMPLE_JSON);
    const ann = mkAnnotations([
      [4, "101", "Alpha", 1],
      [5, "102", "Alpha desc", 2],
      [9, "201", "Beta", 5],
      [17, "401", "Delta", 7],
      [18, "402", "Delta desc", 2],
    ]);

    const relEra = era.computeExcelEraIndex(index, ann, VERSIONS, "REL");
    same([...relEra.recordEraSeqs], [2, 5, -1, 7]);
    is(relEra.totalRecords, 4);
    is(relEra.localizedRecords, 3);
    is(relEra.unlocalizedRecords, 1);
    is(relEra.populatedPatchCount, 3);
    is(relEra.minPopulatedSeq, 2);
    is(relEra.maxPopulatedSeq, 7);
    is(relEra.singlePatchLabel, null);
    is(relEra.maxBucketCount, 1);
    same(
      relEra.buckets.map((b) => [b.label, b.count]),
      [
        ["0.9", 0],
        ["1.4", 0],
        ["2.4", 1],
        ["2.8", 0],
        ["6.5", 0],
        ["6.7", 1],
        ["7.3", 0],
        ["7.3.52", 1],
      ],
    );
    is(relEra.buckets[0]!.ageRatio, 0);
    is(relEra.buckets[2]!.colorSeg, 0);
    is(relEra.buckets[2]!.colorMixPct, 0);
    expect(relEra.buckets[5]!.ageRatio).toBeCloseTo(0.6);
    is(relEra.buckets[5]!.colorSeg, 2);
    is(relEra.buckets[5]!.colorMixPct, 40);
    is(relEra.buckets[7]!.colorSeg, 3);
    is(relEra.buckets[7]!.colorMixPct, 100);
    same(
      relEra.majorGroups.map((g) => [g.label, g.minSeq, g.maxSeq, g.count]),
      [
        ["2.x", 2, 3, 1],
        ["6.x", 4, 5, 1],
        ["7.x", 6, 7, 1],
      ],
    );
    is(relEra.axisTicks[0]!.label, "0.9");
    is(relEra.axisTicks[0]!.pct, 0);
    is(relEra.axisTicks.at(-1)!.label, "7.3.52");
    is(relEra.axisTicks.at(-1)!.pct, 100);
    ok(relEra.axisTicks.length >= 3);

    const relOnlyAnn = mkAnnotations([
      [4, "101", "Alpha", 2],
      [9, "201", "Beta", 2],
    ]);
    const singlePatch = era.computeExcelEraIndex(index, relOnlyAnn, VERSIONS, "REL");
    is(singlePatch.populatedPatchCount, 1);
    is(singlePatch.singlePatchLabel, "2.4");
    is(era.ageRatioForSeq(singlePatch, 2), 1);
    expect(singlePatch.buckets.some((b) => b.isBeta)).toBe(false);
    const betaView = era.computeExcelEraIndex(index, relOnlyAnn, VERSIONS, "BETA");
    expect(betaView.buckets.some((b) => b.isBeta)).toBe(true);
  });

  it("supports single-patch toggle, shift-click range selection, major pill, and unlocalized filter", () => {
    let state = era.selectPatchBar(null, null, 2, false);
    same(state, { filter: { kind: "range", minSeq: 2, maxSeq: 2 }, anchorSeq: 2 });

    state = era.selectPatchBar(state.filter, state.anchorSeq, 5, true);
    same(state, { filter: { kind: "range", minSeq: 2, maxSeq: 5 }, anchorSeq: 2 });

    state = era.selectPatchBar(state.filter, state.anchorSeq, 1, true);
    same(state, { filter: { kind: "range", minSeq: 1, maxSeq: 2 }, anchorSeq: 2 });

    state = era.selectPatchBar(state.filter, state.anchorSeq, 4, false);
    same(state, { filter: { kind: "range", minSeq: 4, maxSeq: 4 }, anchorSeq: 4 });
    state = era.selectPatchBar(state.filter, state.anchorSeq, 4, false);
    same(state, { filter: null, anchorSeq: null });

    const group: era.MajorEraGroup = {
      major: 2,
      label: "2.x",
      minSeq: 2,
      maxSeq: 3,
      count: 1,
    };
    const mOn = era.toggleMajorEraFilter(null, group);
    same(mOn.filter, { kind: "range", minSeq: 2, maxSeq: 3, major: 2 });
    const mOff = era.toggleMajorEraFilter(mOn.filter, group);
    is(mOff.filter, null);

    const uOn = era.toggleUnlocalizedEraFilter(null);
    same(uOn.filter, { kind: "unlocalized" });
    const uOff = era.toggleUnlocalizedEraFilter(uOn.filter);
    is(uOff.filter, null);
  });

  it("projects folded records with GAP_ROWs and composes cleanly with text search", () => {
    const index = buildExcelJsonIndex(SAMPLE_JSON);
    const ann = mkAnnotations([
      [4, "101", "Alpha", 2],
      [9, "201", "Beta", 5],
      [17, "401", "Delta", 2],
    ]);
    const eraIdx = era.computeExcelEraIndex(index, ann, VERSIONS, "REL");

    const f24: era.EraFilter = { kind: "range", minSeq: 2, maxSeq: 2 };
    is(era.countEraFilterMatches(eraIdx, f24), 2);
    const pOnly = era.buildEraDisplayProjection(index, null, "all", eraIdx, f24);
    is(pOnly.mode, "records");
    same([...(pOnly.rows ?? [])], [1, 2, 3, 4, 5, -8, 14, 15, 16, 17, 18]);
    is(findDisplayRowForLine(pOnly, 14), 6);
    is(findDisplayRowForLine(pOnly, 7), -1);

    const fUnloc: era.EraFilter = { kind: "unlocalized" };
    is(era.countEraFilterMatches(eraIdx, fUnloc), 1);
    const pUnloc = era.buildEraDisplayProjection(index, null, "all", eraIdx, fUnloc);
    same([...(pUnloc.rows ?? [])], [10, 11, 12, 13]);

    const search = searchExcelJson(index, "nameTextMapHash", { caseSensitive: true, regex: false });
    const pRecs = era.buildEraDisplayProjection(index, search, "records", eraIdx, f24);
    same([...(pRecs.rows ?? [])], [1, 2, 3, 4, 5, -8, 14, 15, 16, 17, 18]);

    const pLines = era.buildEraDisplayProjection(index, search, "lines", eraIdx, f24);
    is(pLines.mode, "lines");
    same([...(pLines.rows ?? [])], [3, 16]);

    const pNoMatch = era.buildEraDisplayProjection(index, search, "records", eraIdx, fUnloc);
    is(pNoMatch.rowCount, 0);
  });

  it("resolves record-level line debuts strictly on record spans and looks up hash debut labels", () => {
    const index = buildExcelJsonIndex(SAMPLE_JSON);
    const ann = mkAnnotations([
      [4, "101", "Alpha", 1],
      [5, "102", "Alpha desc", 2],
      [9, "201", "Beta", 6],
    ]);
    const eraIdx = era.computeExcelEraIndex(index, ann, VERSIONS, "REL");

    is(era.resolveRecordLineDebut(index, eraIdx, 0), null);
    same(era.resolveRecordLineDebut(index, eraIdx, 1), {
      kind: "localized",
      seqIdx: 2,
      label: "2.4",
      colorSeg: 0,
      colorMixPct: 0,
      isOpening: true,
    });
    same(era.resolveRecordLineDebut(index, eraIdx, 3), {
      kind: "localized",
      seqIdx: 2,
      label: "2.4",
      colorSeg: 0,
      colorMixPct: 0,
      isOpening: false,
    });
    same(era.resolveRecordLineDebut(index, eraIdx, 6), {
      kind: "localized",
      seqIdx: 6,
      label: "7.3",
      colorSeg: 3,
      colorMixPct: 100,
      isOpening: true,
    });
    same(era.resolveRecordLineDebut(index, eraIdx, 10), {
      kind: "unlocalized",
      isOpening: true,
    });
    same(era.resolveRecordLineDebut(index, eraIdx, 11), {
      kind: "unlocalized",
      isOpening: false,
    });

    const seqToLabel = new Map(VERSIONS.map((v) => [v.seq_idx, v.label]));
    is(era.lookupHashDebutLabel(ann, seqToLabel, "101"), "1.4");
    is(era.lookupHashDebutLabel(ann, seqToLabel, "102"), "2.4");
    is(era.lookupHashDebutLabel(ann, seqToLabel, "999"), null);
    is(era.lookupHashDebutLabel(null, seqToLabel, "101"), null);

    ok(era.matchesEraFilter(2, { kind: "range", minSeq: 1, maxSeq: 3 }));
    no(era.matchesEraFilter(-1, { kind: "range", minSeq: 0, maxSeq: 7 }));
    ok(era.matchesEraFilter(-1, { kind: "unlocalized" }));
  });

  it("handles dict-of-dicts JSON, unresolved hashes, empty files, and 52-version REL ticks", () => {
    const dictJson = [
      "{",
      '  "A": {',
      '    "nameTextMapHash": 501,',
      '    "missingHash": 502',
      "  },",
      '  "B": {',
      '    "missingOnly": 503',
      "  }",
      "}",
    ].join("\n");
    const dictIdx = buildExcelJsonIndex(dictJson);
    const dictAnn = mkAnnotations([
      [3, "501", "Rehashed old text", 2],
      [4, "502", "Unresolved seq"],
      [7, "503", "Missing seq"],
    ]);
    const dictEra = era.computeExcelEraIndex(dictIdx, dictAnn, VERSIONS, "REL");
    same([...dictEra.recordEraSeqs], [2, -1]);
    is(dictEra.localizedRecords, 1);
    is(dictEra.unlocalizedRecords, 1);
    is(dictEra.populatedPatchCount, 1);
    is(dictEra.singlePatchLabel, "2.4");
    same(era.resolveRecordLineDebut(dictIdx, dictEra, 1), {
      kind: "localized",
      seqIdx: 2,
      label: "2.4",
      colorSeg: 3,
      colorMixPct: 100,
      isOpening: true,
    });
    same(era.resolveRecordLineDebut(dictIdx, dictEra, 5), {
      kind: "unlocalized",
      isOpening: true,
    });

    const majorFilter: era.EraFilter = { kind: "range", minSeq: 2, maxSeq: 3, major: 2 };
    const narrowed = era.selectPatchBar(majorFilter, 2, 2, false);
    same(narrowed, { filter: { kind: "range", minSeq: 2, maxSeq: 2 }, anchorSeq: 2 });

    const emptyIdx = buildExcelJsonIndex("[]");
    const emptyEra = era.computeExcelEraIndex(emptyIdx, mkAnnotations([]), VERSIONS, "REL");
    is(emptyEra.totalRecords, 0);
    is(emptyEra.populatedPatchCount, 0);
    is(emptyEra.singlePatchLabel, null);
    is(emptyEra.maxBucketCount, 0);
    is(emptyEra.majorGroups.length, 0);
    const fallbackProj = era.buildEraDisplayProjection(emptyIdx, null, "all", emptyEra, null);
    is(fallbackProj.mode, "all");
    is(fallbackProj.rowCount, 1);

    const fullLabels = [
      "0.9",
      "1.4",
      "1.5",
      "1.6",
      "2.0",
      "2.1",
      "2.2",
      "2.3",
      "2.4",
      "2.5",
      "2.6",
      "2.7",
      "2.8",
      "3.0",
      "3.1",
      "3.2",
      "3.3",
      "3.4",
      "3.5",
      "3.6",
      "3.7",
      "3.8",
      "4.0",
      "4.1",
      "4.2",
      "4.3",
      "4.4",
      "4.5",
      "4.6",
      "4.7",
      "4.8",
      "5.0",
      "5.1",
      "5.2",
      "5.3",
      "5.4",
      "5.5",
      "5.6",
      "5.7",
      "5.8",
      "6.0",
      "6.1",
      "6.2",
      "6.3",
      "6.4",
      "6.5",
      "6.6",
      "6.7",
      "7.0",
      "7.1",
      "7.2",
      "7.3",
    ];
    const fullVersions: VersionOption[] = fullLabels.map((label, seq_idx) => ({
      label,
      channel: "REL",
      seq_idx,
    }));
    const fullEra = era.computeExcelEraIndex(emptyIdx, mkAnnotations([]), fullVersions, "REL");
    same(
      fullEra.axisTicks.map((t) => t.label),
      ["0.9", "2.0", "3.0", "4.0", "5.0", "6.0", "7.3"],
    );
  });
});
