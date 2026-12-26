import type { KeyHistoryEntry, VersionOption } from "@/generated/types";
import type { Channel } from "@/lib/search-url.ts";

type HistoryBand = ReturnType<typeof buildHistoryTimelineBands>[number];
export type AlignedHistoryBand = Extract<HistoryBand, { readonly kind: "aligned" }>;
export type StaggeredHistoryBand = Extract<HistoryBand, { readonly kind: "staggered" }>;

export function parseVersionCode(label: string): number {
  const [p0 = "", p1 = "0", p2 = "0"] = label.trim().split(".");
  const major = Number.parseInt(p0, 10);
  if (Number.isNaN(major)) return -1;
  const minor = Number.parseInt(p1, 10);
  const patch = Number.parseInt(p2, 10);
  return (
    major * 10000 + (Number.isNaN(minor) ? 0 : minor) * 100 + (Number.isNaN(patch) ? 0 : patch)
  );
}

function extractSpanLabelPairs(entry: KeyHistoryEntry): Array<readonly [string, string]> {
  const fallback = entry.pair_first_seen.trim();
  const pairs = entry.version_spans
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean)
    .map((seg): readonly [string, string] => {
      const dash = seg.indexOf("-");
      if (dash === -1) return [seg, seg];
      const start = seg.slice(0, dash).trim() || fallback;
      return [start, seg.slice(dash + 1).trim() || start];
    });
  return pairs.length ? pairs : [[fallback, fallback]];
}

export function resolveSpanIntervals(
  entry: KeyHistoryEntry,
  versionIndexMap: ReadonlyMap<string, number>,
) {
  return extractSpanLabelPairs(entry)
    .map(([startLabel, endLabel]) => {
      const sm = versionIndexMap.get(startLabel);
      const em = versionIndexMap.get(endLabel);
      const [a, b] =
        sm !== undefined && em !== undefined
          ? [sm, em]
          : [parseVersionCode(startLabel), parseVersionCode(endLabel)];
      return { startLabel, endLabel, startIdx: Math.min(a, b), endIdx: Math.max(a, b) };
    })
    .toSorted((a, b) => a.startIdx - b.startIdx || a.endIdx - b.endIdx);
}

function buildVersionIndexMap(
  versions: readonly VersionOption[],
  channel: Channel,
  entries: readonly KeyHistoryEntry[],
): Map<string, number> {
  const known = new Set<string>();
  const ordered: Array<{ label: string; code: number; baseOrder: number }> = [];
  const add = (label: string, baseOrder: number): boolean => {
    if (!label || known.has(label)) return false;
    known.add(label);
    ordered.push({ label, code: parseVersionCode(label), baseOrder });
    return true;
  };
  (channel === "REL" ? versions.filter((v) => v.channel === "REL") : versions).forEach((v, i) =>
    add(v.label, i),
  );
  let hasUnseen = false;
  for (const e of entries) {
    for (const pair of extractSpanLabelPairs(e)) {
      for (const label of pair) if (add(label, Number.MAX_SAFE_INTEGER)) hasUnseen = true;
    }
  }
  if (hasUnseen) {
    ordered.sort(
      (a, b) => a.code - b.code || a.baseOrder - b.baseOrder || a.label.localeCompare(b.label),
    );
  }
  return new Map(ordered.map((item, idx) => [item.label, idx]));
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
  const groupRank = (g: readonly Tagged[]) => ({
    dEnd: Math.max(...g.map((i) => i.endIdx)),
    dStart: Math.max(...g.map((i) => i.startIdx)),
    mEnd: Math.max(...g.map((i) => i.maxEndIdx)),
  });
  const cmpRank = (a: ReturnType<typeof groupRank>, b: ReturnType<typeof groupRank>) =>
    a.dEnd - b.dEnd || a.dStart - b.dStart || a.mEnd - b.mEnd;
  const oneSide = (g: readonly Tagged[]) =>
    g[0] && g.every((i) => i.side === g[0]!.side) ? g[0].side : null;

  const parent = tagged.map((_, i) => i);
  const find = (x: number): number => {
    while (parent[x] !== x) x = parent[x] = parent[parent[x]!]!;
    return x;
  };
  for (let i = 0; i < tagged.length; i += 1) {
    for (let j = i + 1; j < tagged.length; j += 1) {
      if (
        tagged[i]!.intervals.some((a) =>
          tagged[j]!.intervals.some((b) => a.startIdx <= b.endIdx && b.startIdx <= a.endIdx),
        )
      ) {
        const [ra, rb] = [find(i), find(j)];
        if (ra !== rb) parent[rb] = ra;
      }
    }
  }

  const comps = new Map<number, Tagged[]>();
  tagged.forEach((item, i) => {
    const r = find(i);
    const list = comps.get(r);
    if (list) list.push(item);
    else comps.set(r, [item]);
  });

  const merged: Tagged[][] = [];
  for (const g of [...comps.values()].toSorted((a, b) => cmpRank(groupRank(a), groupRank(b)))) {
    const prev = merged.at(-1);
    const side = oneSide(g);
    if (prev && side !== null && oneSide(prev) === side) prev.push(...g);
    else merged.push([...g]);
  }

  return merged
    .map((group) => {
      const pItems = group
        .filter((i) => i.side === "primary")
        .toSorted((a, b) => a.sourceIndex - b.sourceIndex);
      const sItems = group
        .filter((i) => i.side === "secondary")
        .toSorted((a, b) => a.sourceIndex - b.sourceIndex);
      const rank = groupRank(group);
      if (pItems.length === 1 && sItems.length === 1) {
        const [p, s] = [pItems[0]!, sItems[0]!];
        return {
          rank,
          band: {
            kind: "aligned" as const,
            id: `aligned-${p.sourceIndex}-${p.entry.doc_id}-${s.sourceIndex}-${s.entry.doc_id}`,
            exactSpanMatch:
              p.entry.pair_first_seen === s.entry.pair_first_seen &&
              p.entry.version_spans === s.entry.version_spans &&
              p.entry.in_latest_rel === s.entry.in_latest_rel &&
              p.entry.in_latest_beta === s.entry.in_latest_beta,
            primary: p.entry,
            primaryPrev: p.prevEntry,
            secondary: s.entry,
            secondaryPrev: s.prevEntry,
          },
        };
      }
      const keyOf = (xs: readonly Tagged[]) =>
        xs.map((i) => `${i.sourceIndex}:${i.entry.doc_id}`).join(",");
      return {
        rank,
        band: {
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
        },
      };
    })
    .toSorted((a, b) => cmpRank(b.rank, a.rank))
    .map((x) => x.band);
}
