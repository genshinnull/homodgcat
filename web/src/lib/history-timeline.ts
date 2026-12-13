import type { KeyHistoryEntry, VersionOption } from "@/generated/types";
import type { Channel } from "@/lib/search-url.ts";

interface SpanBounds {
  readonly startLabel: string;
  readonly endLabel: string;
  readonly startIdx: number;
  readonly endIdx: number;
}

interface TaggedHistoryEntry {
  readonly side: "primary" | "secondary";
  readonly entry: KeyHistoryEntry;
  readonly prevEntry: KeyHistoryEntry | null;
  readonly intervals: readonly SpanBounds[];
  readonly startIdx: number;
  readonly endIdx: number;
  readonly maxEndIdx: number;
  readonly sourceIndex: number;
}

export interface AlignedHistoryBand {
  readonly kind: "aligned";
  readonly id: string;
  readonly exactSpanMatch: boolean;
  readonly primary: KeyHistoryEntry;
  readonly primaryPrev: KeyHistoryEntry | null;
  readonly secondary: KeyHistoryEntry;
  readonly secondaryPrev: KeyHistoryEntry | null;
}

export interface StaggeredHistoryBand {
  readonly kind: "staggered";
  readonly id: string;
  readonly primaryItems: readonly TaggedHistoryEntry[];
  readonly secondaryItems: readonly TaggedHistoryEntry[];
  readonly chronological: readonly TaggedHistoryEntry[];
}

type HistoryTimelineBand = AlignedHistoryBand | StaggeredHistoryBand;

export function parseVersionCode(label: string): number {
  const parts = label.trim().split(".");
  const major = Number.parseInt(parts[0] ?? "", 10);
  if (Number.isNaN(major)) {
    return -1;
  }
  const minor = Number.parseInt(parts[1] ?? "0", 10);
  const patch = Number.parseInt(parts[2] ?? "0", 10);
  return (
    major * 10000 + (Number.isNaN(minor) ? 0 : minor) * 100 + (Number.isNaN(patch) ? 0 : patch)
  );
}

function extractSpanLabelPairs(entry: KeyHistoryEntry): Array<readonly [string, string]> {
  const fallback = entry.pair_first_seen.trim();
  const rawSpans = entry.version_spans.trim();
  if (rawSpans.length === 0) {
    return [[fallback, fallback]];
  }
  const pairs: Array<readonly [string, string]> = [];
  for (const rawSegment of rawSpans.split(",")) {
    const segment = rawSegment.trim();
    if (segment.length === 0) {
      continue;
    }
    const dashIdx = segment.indexOf("-");
    if (dashIdx === -1) {
      pairs.push([segment, segment]);
    } else {
      const startLabel = segment.slice(0, dashIdx).trim();
      const endLabel = segment.slice(dashIdx + 1).trim();
      const safeStart = startLabel.length > 0 ? startLabel : fallback;
      const safeEnd = endLabel.length > 0 ? endLabel : safeStart;
      pairs.push([safeStart, safeEnd]);
    }
  }
  return pairs.length > 0 ? pairs : [[fallback, fallback]];
}

export function resolveSpanIntervals(
  entry: KeyHistoryEntry,
  versionIndexMap: ReadonlyMap<string, number>,
): SpanBounds[] {
  const pairs = extractSpanLabelPairs(entry);
  return pairs
    .map(([startLabel, endLabel]) => {
      const startMapped = versionIndexMap.get(startLabel);
      const endMapped = versionIndexMap.get(endLabel);
      if (startMapped !== undefined && endMapped !== undefined) {
        return {
          startLabel,
          endLabel,
          startIdx: Math.min(startMapped, endMapped),
          endIdx: Math.max(startMapped, endMapped),
        };
      }
      const startCode = parseVersionCode(startLabel);
      const endCode = parseVersionCode(endLabel);
      return {
        startLabel,
        endLabel,
        startIdx: Math.min(startCode, endCode),
        endIdx: Math.max(startCode, endCode),
      };
    })
    .toSorted((a, b) => a.startIdx - b.startIdx || a.endIdx - b.endIdx);
}

function buildVersionIndexMap(
  versions: readonly VersionOption[],
  channel: Channel,
  entries: readonly KeyHistoryEntry[],
): Map<string, number> {
  const filtered = channel === "REL" ? versions.filter((v) => v.channel === "REL") : versions;
  const known = new Set<string>();
  const orderedLabels: Array<{ label: string; code: number; baseOrder: number }> = [];

  for (let i = 0; i < filtered.length; i += 1) {
    const label = filtered[i]!.label;
    if (known.has(label)) {
      continue;
    }
    known.add(label);
    orderedLabels.push({ label, code: parseVersionCode(label), baseOrder: i });
  }

  let hasUnseen = false;
  for (const entry of entries) {
    for (const [startLabel, endLabel] of extractSpanLabelPairs(entry)) {
      for (const label of [startLabel, endLabel]) {
        if (label.length === 0 || known.has(label)) {
          continue;
        }
        known.add(label);
        hasUnseen = true;
        orderedLabels.push({
          label,
          code: parseVersionCode(label),
          baseOrder: Number.MAX_SAFE_INTEGER,
        });
      }
    }
  }

  if (hasUnseen) {
    orderedLabels.sort(
      (a, b) => a.code - b.code || a.baseOrder - b.baseOrder || a.label.localeCompare(b.label),
    );
  }

  const indexMap = new Map<string, number>();
  for (let i = 0; i < orderedLabels.length; i += 1) {
    indexMap.set(orderedLabels[i]!.label, i);
  }
  return indexMap;
}

function intervalsOverlap(left: readonly SpanBounds[], right: readonly SpanBounds[]): boolean {
  for (const a of left) {
    for (const b of right) {
      if (a.startIdx <= b.endIdx && b.startIdx <= a.endIdx) {
        return true;
      }
    }
  }
  return false;
}

function compareChronological(a: TaggedHistoryEntry, b: TaggedHistoryEntry): number {
  if (a.maxEndIdx !== b.maxEndIdx) {
    return b.maxEndIdx - a.maxEndIdx;
  }
  if (a.startIdx !== b.startIdx) {
    return b.startIdx - a.startIdx;
  }
  if (a.side !== b.side) {
    return a.side === "primary" ? -1 : 1;
  }
  return a.sourceIndex - b.sourceIndex;
}

function getOneSidedKind(group: readonly TaggedHistoryEntry[]): "primary" | "secondary" | null {
  let hasPrimary = false;
  let hasSecondary = false;
  for (const item of group) {
    if (item.side === "primary") {
      hasPrimary = true;
    } else {
      hasSecondary = true;
    }
    if (hasPrimary && hasSecondary) {
      return null;
    }
  }
  if (hasPrimary) {
    return "primary";
  }
  if (hasSecondary) {
    return "secondary";
  }
  return null;
}

export function buildHistoryTimelineBands(
  primaryEntries: readonly KeyHistoryEntry[],
  secondaryEntries: readonly KeyHistoryEntry[],
  versions: readonly VersionOption[],
  channel: Channel,
): HistoryTimelineBand[] {
  if (primaryEntries.length === 0 && secondaryEntries.length === 0) {
    return [];
  }

  const versionIndexMap = buildVersionIndexMap(versions, channel, [
    ...primaryEntries,
    ...secondaryEntries,
  ]);

  const tagged: TaggedHistoryEntry[] = [];
  for (let i = 0; i < primaryEntries.length; i += 1) {
    const entry = primaryEntries[i]!;
    const intervals = resolveSpanIntervals(entry, versionIndexMap);
    const debut = intervals[0]!;
    const last = intervals.at(-1)!;
    tagged.push({
      side: "primary",
      entry,
      prevEntry: primaryEntries[i + 1] ?? null,
      intervals,
      startIdx: debut.startIdx,
      endIdx: debut.endIdx,
      maxEndIdx: last.endIdx,
      sourceIndex: i,
    });
  }
  for (let i = 0; i < secondaryEntries.length; i += 1) {
    const entry = secondaryEntries[i]!;
    const intervals = resolveSpanIntervals(entry, versionIndexMap);
    const debut = intervals[0]!;
    const last = intervals.at(-1)!;
    tagged.push({
      side: "secondary",
      entry,
      prevEntry: secondaryEntries[i + 1] ?? null,
      intervals,
      startIdx: debut.startIdx,
      endIdx: debut.endIdx,
      maxEndIdx: last.endIdx,
      sourceIndex: i,
    });
  }

  const parent = Array.from({ length: tagged.length }, (_, idx) => idx);
  const find = (x: number): number => {
    let curr = x;
    while (parent[curr] !== curr) {
      parent[curr] = parent[parent[curr]!]!;
      curr = parent[curr]!;
    }
    return curr;
  };
  const union = (a: number, b: number): void => {
    const ra = find(a);
    const rb = find(b);
    if (ra !== rb) {
      parent[rb] = ra;
    }
  };

  for (let i = 0; i < tagged.length; i += 1) {
    for (let j = i + 1; j < tagged.length; j += 1) {
      if (intervalsOverlap(tagged[i]!.intervals, tagged[j]!.intervals)) {
        union(i, j);
      }
    }
  }

  const componentMap = new Map<number, TaggedHistoryEntry[]>();
  for (let i = 0; i < tagged.length; i += 1) {
    const root = find(i);
    const bucket = componentMap.get(root);
    if (bucket !== undefined) {
      bucket.push(tagged[i]!);
    } else {
      componentMap.set(root, [tagged[i]!]);
    }
  }

  const orderedComponents = [...componentMap.values()].toSorted((a, b) => {
    const aDebutEnd = Math.max(...a.map((item) => item.endIdx));
    const bDebutEnd = Math.max(...b.map((item) => item.endIdx));
    if (aDebutEnd !== bDebutEnd) {
      return aDebutEnd - bDebutEnd;
    }
    const aDebutStart = Math.max(...a.map((item) => item.startIdx));
    const bDebutStart = Math.max(...b.map((item) => item.startIdx));
    if (aDebutStart !== bDebutStart) {
      return aDebutStart - bDebutStart;
    }
    return (
      Math.max(...a.map((item) => item.maxEndIdx)) - Math.max(...b.map((item) => item.maxEndIdx))
    );
  });

  const mergedGroups: TaggedHistoryEntry[][] = [];
  for (const group of orderedComponents) {
    const prev = mergedGroups.at(-1);
    const prevOneSided = prev !== undefined ? getOneSidedKind(prev) : null;
    const currOneSided = getOneSidedKind(group);
    if (prev !== undefined && prevOneSided !== null && prevOneSided === currOneSided) {
      prev.push(...group);
    } else {
      mergedGroups.push([...group]);
    }
  }

  interface RankedBand {
    readonly band: HistoryTimelineBand;
    readonly sortDebutEnd: number;
    readonly sortDebutStart: number;
    readonly sortMaxEnd: number;
  }

  const ranked: RankedBand[] = mergedGroups.map((group) => {
    const primaryItems = group
      .filter((item) => item.side === "primary")
      .toSorted((a, b) => a.sourceIndex - b.sourceIndex);
    const secondaryItems = group
      .filter((item) => item.side === "secondary")
      .toSorted((a, b) => a.sourceIndex - b.sourceIndex);
    const chronological = group.toSorted(compareChronological);
    const maxEndIdx = Math.max(...group.map((item) => item.maxEndIdx));
    const sortDebutEnd = Math.max(...group.map((item) => item.endIdx));
    const sortDebutStart = Math.max(...group.map((item) => item.startIdx));

    if (primaryItems.length === 1 && secondaryItems.length === 1) {
      const p = primaryItems[0]!;
      const s = secondaryItems[0]!;
      const exactSpanMatch =
        p.entry.pair_first_seen === s.entry.pair_first_seen &&
        p.entry.version_spans === s.entry.version_spans &&
        p.entry.in_latest_rel === s.entry.in_latest_rel &&
        p.entry.in_latest_beta === s.entry.in_latest_beta;
      return {
        band: {
          kind: "aligned",
          id: `aligned-${p.sourceIndex}-${p.entry.doc_id}-${s.sourceIndex}-${s.entry.doc_id}`,
          exactSpanMatch,
          primary: p.entry,
          primaryPrev: p.prevEntry,
          secondary: s.entry,
          secondaryPrev: s.prevEntry,
        },
        sortDebutEnd,
        sortDebutStart,
        sortMaxEnd: maxEndIdx,
      };
    }

    const pKey = primaryItems.map((item) => `${item.sourceIndex}:${item.entry.doc_id}`).join(",");
    const sKey = secondaryItems.map((item) => `${item.sourceIndex}:${item.entry.doc_id}`).join(",");
    return {
      band: {
        kind: "staggered",
        id: `staggered-${pKey}|${sKey}`,
        primaryItems,
        secondaryItems,
        chronological,
      },
      sortDebutEnd,
      sortDebutStart,
      sortMaxEnd: maxEndIdx,
    };
  });

  return ranked
    .toSorted(
      (a, b) =>
        b.sortDebutEnd - a.sortDebutEnd ||
        b.sortDebutStart - a.sortDebutStart ||
        b.sortMaxEnd - a.sortMaxEnd,
    )
    .map((item) => item.band);
}
