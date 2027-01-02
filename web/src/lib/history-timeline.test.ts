import { expect, it } from "vitest";

import type { VersionOption, VersionSpanRange } from "@/generated/types";
import * as ht from "@/lib/history-timeline";
import { is, mkHist as mkE, mkVersions, same } from "@/test-helpers.ts";

const V = mkVersions(
  "1.5 1.6 2.0 2.4 2.5 2.6 2.7 2.8 3.2 3.3 3.4 3.5 3.7 3.8 4.0 4.2 4.4 4.5 4.6 4.7 4.8 5.0 5.3 5.4 6.1 6.4 6.6 6.7 7.0 7.1 7.2 7.2.50 7.2.52 7.2.54",
);
const seqOf = (v: readonly VersionOption[], label: string): number => {
  const hit = v.find((x) => x.label === label);
  if (!hit) throw new Error(`Unknown version: ${label}`);
  return hit.seq_idx;
};
const toRanges = (spec: string, v: readonly VersionOption[]): VersionSpanRange[] =>
  spec.split(",").map((raw) => {
    const [a, b] = raw.trim().split("-");
    const s = seqOf(v, a!.trim());
    return { start_seq: s, end_seq: b ? seqOf(v, b.trim()) : s };
  });
const parseE = (spec: string, off = 0, v = V) =>
  spec.split(";").map((s, i, a) => {
    const [sp, fl = ""] = s.split("@");
    const o = {
      span_ranges: toRanges(sp!, v),
      in_latest_rel: fl.includes("R"),
      in_latest_beta: fl.includes("B"),
    };
    return mkE(off + a.length - i, sp!.split(/[-,]/)[0]!.trim(), sp!, o);
  });
const run = (c: string, e: string, ch: "REL" | "BETA" = "REL", v = V) =>
  ht.buildHistoryTimelineBands(parseE(c, 0, v), parseE(e, 10, v), v, ch);
type Band = ReturnType<typeof run>[number];
const fmt1 = (b: Band) =>
  b.kind === "aligned"
    ? `A${b.exactSpanMatch ? "=" : "~"}${b.primary.pair_first_seen}`
    : `S:${b.primaryItems.length}x${b.secondaryItems.length}`;

it("resolves structured span_ranges directly using seq_idx without string parsing", () => {
  const seqMap = new Map(V.map((v, i) => [v.seq_idx, i]));
  const [s37, s42, s44] = [seqOf(V, "3.7"), seqOf(V, "4.2"), seqOf(V, "4.4")];
  const entry = mkE(1, "3.7", "3.7, 4.2, 4.4", {
    span_ranges: [
      { start_seq: s44, end_seq: s44 },
      { start_seq: s37, end_seq: s37 },
      { start_seq: s42, end_seq: s42 },
    ],
  });
  const got = ht.resolveSpanIntervals(entry, seqMap);
  same(
    got,
    [s37, s42, s44].map((seq) => ({ startSeq: seq, endSeq: seq, startIdx: seq, endIdx: seq })),
  );
  const rawGot = ht.resolveSpanIntervals(entry);
  same(rawGot, got);
});

const SHAPES =
  "1:1|5.4-7.2@RB;4.5-5.3;2.8-4.4;1.5-2.7|5.4-7.2@RB;4.5-5.3;2.8-4.4;1.5-2.7|REL|A=5.4 A=4.5 A=2.8 A=1.5\nsubset|7.2@RB;7.1;7.0|7.1-7.2@RB;7.0|REL|S:2x1 A=7.0\nalternating|2.6-6.6;2.5;1.6-2.4|4.5-6.6;2.6-4.4;1.6-2.5|REL|S:1x2 S:2x1\ncrossing|4.6-4.7;4.2-4.4;3.5-4.0;2.8-3.4|4.6-4.7;4.2-4.4;3.3-4.0;2.8-3.2|REL|A=4.6 A=4.2 S:2x2\nbetaOneSided|7.2.54@B;7.2.50-7.2.52;7.0-7.2|7.2.54@B|BETA|A=7.2.54 S:2x0\nmismatched|4.8-5.3|5.0-5.3|REL|A~4.8\nrotating|4.0;3.7, 4.2, 4.4|4.0;3.7|REL|A=4.0 A~3.7\ngapREL|6.7-7.2@R;6.1-6.4|6.1-6.4, 6.7-7.2@R|REL|S:2x1\ngapBETA|5.0-6.4, 6.7-7.2.54@B|7.2.50-7.2.54@B|BETA|A~5.0";
it.each(SHAPES.split("\n"))("clusters %s", (row) => {
  const [, c = "", e = "", ch = "REL", exp = ""] = row.split("|");
  is(
    run(c, e, ch as "REL" | "BETA")
      .map(fmt1)
      .join(" "),
    exp,
  );
});

it("checks prev links, chronological order, rotating spans, gap items, and REL vs BETA indexing", () => {
  const b1 = run("5.4-7.2@RB;4.5-5.3;2.8-4.4;1.5-2.7", "5.4-7.2@RB;4.5-5.3;2.8-4.4;1.5-2.7");
  if (b1[0]?.kind === "aligned" && b1[3]?.kind === "aligned") {
    same([b1[0].primaryPrev?.doc_id, b1[0].secondaryPrev?.doc_id], [3, 13]);
    same([b1[3].primaryPrev, b1[3].secondaryPrev], [null, null]);
  }
  const sub = run("7.2@RB;7.1;7.0", "7.1-7.2@RB;7.0");
  if (sub[0]?.kind === "staggered" && sub[1]?.kind === "aligned") {
    expect(sub[0].primaryItems.map((i) => i.entry.pair_first_seen)).toEqual(["7.2", "7.1"]);
    expect(sub[0].secondaryItems.map((i) => i.entry.pair_first_seen)).toEqual(["7.1"]);
    const ch = sub[0].chronological.map((i) => `${i.side}:${i.entry.pair_first_seen}`);
    same(ch, ["primary:7.2", "secondary:7.1", "primary:7.1"]);
    is(sub[1].secondary.pair_first_seen, "7.0");
  }
  const bOne = run("7.2.54@B;7.2.50-7.2.52;7.0-7.2", "7.2.54@B", "BETA");
  if (bOne[1]?.kind === "staggered") {
    expect(bOne[1].primaryItems.map((i) => i.entry.pair_first_seen)).toEqual(["7.2.50", "7.0"]);
  }
  const rot = run("4.0;3.7, 4.2, 4.4", "4.0;3.7");
  is(rot[1]?.kind === "aligned" && rot[1].primary.version_spans, "3.7, 4.2, 4.4");
  const gap = run("6.7-7.2@R;6.1-6.4", "6.1-6.4, 6.7-7.2@R");
  if (gap[0]?.kind === "staggered") {
    expect(gap[0].primaryItems.map((i) => i.entry.pair_first_seen)).toEqual(["6.7", "6.1"]);
    expect(gap[0].secondaryItems.map((i) => i.entry.version_spans)).toEqual(["6.1-6.4, 6.7-7.2"]);
  }
  const iv = mkVersions("6.4 6.4.50 6.7");
  const maxOf = (b: Band) =>
    b.kind === "staggered"
      ? (b.secondaryItems[0]?.maxEndIdx ?? b.primaryItems[0]?.maxEndIdx)
      : null;
  const ends = [...run("6.4", "6.7", "REL", iv), ...run("6.4", "6.7", "BETA", iv)].map(maxOf);
  same(ends, [1, 0, 2, 0]);
});
