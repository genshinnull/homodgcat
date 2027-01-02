import type { KeyHistoryEntry, VersionOption, VersionSpanRange } from "@/generated/types";
import type { Channel } from "@/lib/search-url.ts";
import { pushMap } from "@/lib/utils.ts";

type HistoryBand = ReturnType<typeof buildHistoryTimelineBands>[number];
export type AlignedHistoryBand = Extract<HistoryBand, { readonly kind: "aligned" }>;
export type StaggeredHistoryBand = Extract<HistoryBand, { readonly kind: "staggered" }>;
type Rank = readonly [number, number, number];
const EXACT_SPAN_KEYS = [
  "pair_first_seen",
  "version_spans",
  "in_latest_rel",
  "in_latest_beta",
] as const;

const rangesEqual = (a: readonly VersionSpanRange[], b: readonly VersionSpanRange[]) =>
  a.length === b.length &&
  a.every((r, i) => r.start_seq === b[i]?.start_seq && r.end_seq === b[i]?.end_seq);

function buildSeqIndexMap(
  versions: readonly VersionOption[],
  channel: Channel,
): ReadonlyMap<number, number> {
  const active = channel === "REL" ? versions.filter((v) => v.channel === "REL") : versions;
  return new Map(active.map((v, i) => [v.seq_idx, i]));
}

export const resolveSpanIntervals = (
  entry: Pick<KeyHistoryEntry, "span_ranges">,
  seqMap?: ReadonlyMap<number, number>,
) =>
  entry.span_ranges
    .map(({ start_seq, end_seq }) => {
      const a = seqMap?.get(start_seq) ?? start_seq;
      const b = seqMap?.get(end_seq) ?? end_seq;
      return {
        startSeq: Math.min(start_seq, end_seq),
        endSeq: Math.max(start_seq, end_seq),
        startIdx: Math.min(a, b),
        endIdx: Math.max(a, b),
      };
    })
    .toSorted((a, b) => a.startIdx - b.startIdx || a.endIdx - b.endIdx);

export function buildHistoryTimelineBands(
  primaryEntries: readonly KeyHistoryEntry[],
  secondaryEntries: readonly KeyHistoryEntry[],
  versions: readonly VersionOption[],
  channel: Channel,
) {
  const seqMap = buildSeqIndexMap(versions, channel);
  const tagSide = (side: "primary" | "secondary", list: readonly KeyHistoryEntry[]) =>
    list.map((entry, sourceIndex) => {
      const intervals = resolveSpanIntervals(entry, seqMap);
      const first = intervals[0];
      const last = intervals.at(-1);
      return {
        side,
        entry,
        prevEntry: list[sourceIndex + 1] ?? null,
        intervals,
        startIdx: first?.startIdx ?? -1,
        endIdx: first?.endIdx ?? -1,
        maxEndIdx: last?.endIdx ?? -1,
        sourceIndex,
      };
    });
  const tagged = [...tagSide("primary", primaryEntries), ...tagSide("secondary", secondaryEntries)];
  type Tagged = (typeof tagged)[number];
  const rankOf = (g: readonly Tagged[]): Rank => [
    Math.max(...g.map((i) => i.endIdx)),
    Math.max(...g.map((i) => i.startIdx)),
    Math.max(...g.map((i) => i.maxEndIdx)),
  ];
  const cmpRank = (a: Rank, b: Rank) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2];
  const oneSide = (g: readonly Tagged[]) =>
    g[0] && g.every((i) => i.side === g[0]!.side) ? g[0].side : null;
  const parent = tagged.map((_, i) => i);
  const find = (x: number): number => (parent[x] === x ? x : (parent[x] = find(parent[x]!)));
  for (let i = 0; i < tagged.length; i += 1) {
    for (let j = i + 1; j < tagged.length; j += 1) {
      if (
        tagged[i]!.intervals.some((a) =>
          tagged[j]!.intervals.some((b) => a.startIdx <= b.endIdx && b.startIdx <= a.endIdx),
        )
      )
        parent[find(j)] = find(i);
    }
  }
  const comps = new Map<number, Tagged[]>();
  tagged.forEach((item, i) => pushMap(comps, find(i), item));
  const merged: Tagged[][] = [];
  for (const g of [...comps.values()].toSorted((a, b) => cmpRank(rankOf(a), rankOf(b)))) {
    const [prev, side] = [merged.at(-1), oneSide(g)];
    if (prev && side !== null && oneSide(prev) === side) prev.push(...g);
    else merged.push([...g]);
  }
  merged.sort((a, b) => cmpRank(rankOf(b), rankOf(a)));
  const keyOf = (xs: readonly Tagged[]) =>
    xs.map((i) => `${i.sourceIndex}:${i.entry.doc_id}`).join(",");
  return merged.map((group) => {
    const bySide = (s: "primary" | "secondary") =>
      group.filter((i) => i.side === s).toSorted((a, b) => a.sourceIndex - b.sourceIndex);
    const [pItems, sItems] = [bySide("primary"), bySide("secondary")];
    if (pItems.length === 1 && sItems.length === 1) {
      const [p, s] = [pItems[0]!, sItems[0]!];
      const [pe, se] = [p.entry, s.entry];
      return {
        kind: "aligned" as const,
        id: `aligned-${p.sourceIndex}-${pe.doc_id}-${s.sourceIndex}-${se.doc_id}`,
        exactSpanMatch:
          EXACT_SPAN_KEYS.every((k) => pe[k] === se[k]) &&
          rangesEqual(pe.span_ranges, se.span_ranges),
        primary: pe,
        primaryPrev: p.prevEntry,
        secondary: se,
        secondaryPrev: s.prevEntry,
      };
    }
    return {
      kind: "staggered" as const,
      id: `staggered-${keyOf(pItems)}|${keyOf(sItems)}`,
      primaryItems: pItems as readonly Tagged[],
      secondaryItems: sItems as readonly Tagged[],
      chronological: group.toSorted(
        (a, b) =>
          b.maxEndIdx - a.maxEndIdx ||
          b.startIdx - a.startIdx ||
          (a.side === b.side ? a.sourceIndex - b.sourceIndex : a.side === "primary" ? -1 : 1),
      ) as readonly Tagged[],
    };
  });
}
