import type { KeyHistoryEntry, VersionOption } from "@/generated/types";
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

export function parseVersionCode(label: string): number {
  const [maj, min = 0, pat = 0] = label
    .trim()
    .split(".")
    .map((p) => Number.parseInt(p, 10));
  return Number.isNaN(maj ?? Number.NaN)
    ? -1
    : maj! * 10000 + (Number.isNaN(min) ? 0 : min) * 100 + (Number.isNaN(pat) ? 0 : pat);
}

function extractSpanPairs(entry: KeyHistoryEntry): Array<readonly [string, string]> {
  const fb = entry.pair_first_seen.trim();
  const pairs = entry.version_spans.split(",").flatMap((raw) => {
    const seg = raw.trim();
    if (!seg) return [];
    const dash = seg.indexOf("-");
    if (dash === -1) return [[seg, seg] as const];
    const s = seg.slice(0, dash).trim() || fb;
    return [[s, seg.slice(dash + 1).trim() || s] as const];
  });
  return pairs.length ? pairs : [[fb, fb]];
}

export const resolveSpanIntervals = (entry: KeyHistoryEntry, vMap: ReadonlyMap<string, number>) =>
  extractSpanPairs(entry)
    .map(([startLabel, endLabel]) => {
      const [sm, em] = [vMap.get(startLabel), vMap.get(endLabel)];
      const [a, b] =
        sm !== undefined && em !== undefined
          ? [sm, em]
          : [parseVersionCode(startLabel), parseVersionCode(endLabel)];
      return { startLabel, endLabel, startIdx: Math.min(a, b), endIdx: Math.max(a, b) };
    })
    .toSorted((a, b) => a.startIdx - b.startIdx || a.endIdx - b.endIdx);

function buildVersionIndexMap(
  versions: readonly VersionOption[],
  channel: Channel,
  entries: readonly KeyHistoryEntry[],
) {
  const items = new Map<string, { code: number; order: number }>();
  const add = (l: string, order: number) =>
    Boolean(l && !items.has(l) && items.set(l, { code: parseVersionCode(l), order }));
  (channel === "REL" ? versions.filter((v) => v.channel === "REL") : versions).forEach((v, i) =>
    add(v.label, i),
  );
  let unseen = false;
  for (const e of entries)
    for (const pair of extractSpanPairs(e))
      for (const v of pair) if (add(v, Infinity)) unseen = true;
  const rows = [...items];
  if (unseen)
    rows.sort(([al, a], [bl, b]) => a.code - b.code || a.order - b.order || al.localeCompare(bl));
  return new Map(rows.map(([l], i) => [l, i]));
}

export function buildHistoryTimelineBands(
  primaryEntries: readonly KeyHistoryEntry[],
  secondaryEntries: readonly KeyHistoryEntry[],
  versions: readonly VersionOption[],
  channel: Channel,
) {
  const vMap = buildVersionIndexMap(versions, channel, [...primaryEntries, ...secondaryEntries]);
  const tagSide = (side: "primary" | "secondary", list: readonly KeyHistoryEntry[]) =>
    list.map((entry, sourceIndex) => {
      const intervals = resolveSpanIntervals(entry, vMap);
      return {
        side,
        entry,
        prevEntry: list[sourceIndex + 1] ?? null,
        intervals,
        startIdx: intervals[0]!.startIdx,
        endIdx: intervals[0]!.endIdx,
        maxEndIdx: intervals.at(-1)!.endIdx,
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
        exactSpanMatch: EXACT_SPAN_KEYS.every((k) => pe[k] === se[k]),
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
