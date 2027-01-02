import type { VersionOption } from "@/generated/types";
import type { ExcelLocaleAnnotations } from "@/lib/excel-client-cache.ts";
import {
  buildDisplayProjection,
  findRecordIndexForLine,
  getRecordSpans,
  type ExcelDisplayProjection,
  type ExcelJsonFilterMode,
  type ExcelJsonIndex,
  type ExcelJsonSearchResult,
} from "@/lib/excel-json-index.ts";
import type { Channel } from "@/lib/search-url.ts";

export type DebutColorSeg = 0 | 1 | 2 | 3;

export type DebutColorStop = Readonly<{
  seg: DebutColorSeg;
  mixPct: number;
}>;

export type EraFilter =
  | Readonly<{ kind: "range"; minSeq: number; maxSeq: number; major?: number }>
  | Readonly<{ kind: "unlocalized" }>;

export interface PatchEraBucket {
  readonly seqIdx: number;
  readonly label: string;
  readonly major: number;
  readonly ageRatio: number;
  readonly colorSeg: DebutColorSeg;
  readonly colorMixPct: number;
  readonly count: number;
  readonly isBeta: boolean;
}

export interface MajorEraGroup {
  readonly major: number;
  readonly label: string;
  readonly minSeq: number;
  readonly maxSeq: number;
  readonly count: number;
}

export interface EraAxisTick {
  readonly index: number;
  readonly label: string;
  readonly pct: number;
}

export type RecordLineDebutInfo =
  | Readonly<{
      kind: "localized";
      seqIdx: number;
      label: string;
      colorSeg: DebutColorSeg;
      colorMixPct: number;
      isOpening: boolean;
    }>
  | Readonly<{
      kind: "unlocalized";
      isOpening: boolean;
    }>;

export interface ExcelEraIndex {
  readonly recordEraSeqs: Int32Array;
  readonly seqToVersion: ReadonlyMap<number, VersionOption>;
  readonly buckets: readonly PatchEraBucket[];
  readonly majorGroups: readonly MajorEraGroup[];
  readonly axisTicks: readonly EraAxisTick[];
  readonly minPopulatedSeq: number | null;
  readonly maxPopulatedSeq: number | null;
  readonly populatedPatchCount: number;
  readonly singlePatchLabel: string | null;
  readonly totalRecords: number;
  readonly localizedRecords: number;
  readonly unlocalizedRecords: number;
  readonly maxBucketCount: number;
}

const EMPTY_I32 = new Int32Array(0);
const MIN_TICK_GAP_PCT = 8;

export function majorEraFromLabel(label: string): number {
  const dot = label.indexOf(".");
  const head = (dot === -1 ? label : label.slice(0, dot)).trim();
  if (!/^\d+$/.test(head)) return -1;
  return Number.parseInt(head, 10);
}

export function computeAgeRatio(
  seqIdx: number,
  minPopulatedSeq: number | null,
  maxPopulatedSeq: number | null,
): number {
  if (minPopulatedSeq === null || maxPopulatedSeq === null || minPopulatedSeq >= maxPopulatedSeq) {
    return 1;
  }
  const raw = (seqIdx - minPopulatedSeq) / (maxPopulatedSeq - minPopulatedSeq);
  return Math.min(1, Math.max(0, raw));
}

export function ageRatioForSeq(era: ExcelEraIndex, seqIdx: number): number {
  return computeAgeRatio(seqIdx, era.minPopulatedSeq, era.maxPopulatedSeq);
}

export function debutColorStop(ageRatio: number): DebutColorStop {
  const clamped = Number.isFinite(ageRatio) ? Math.min(1, Math.max(0, ageRatio)) : 1;
  if (clamped >= 1) return { seg: 3, mixPct: 100 };
  const scaled = clamped * 4;
  const seg = Math.min(3, Math.floor(scaled)) as DebutColorSeg;
  return { seg, mixPct: Math.round((scaled - seg) * 100) };
}

export function computeEraBarHeightPct(count: number, maxCount: number): number {
  if (count <= 0 || maxCount <= 0) return 0;
  return Math.max(14, Math.round(Math.sqrt(count / maxCount) * 100));
}

function computeAxisTicks(buckets: readonly PatchEraBucket[]): readonly EraAxisTick[] {
  const n = buckets.length;
  if (n === 0) return [];
  if (n === 1) return [{ index: 0, label: buckets[0]!.label, pct: 50 }];
  const pctOf = (i: number) => (i === 0 ? 0 : i === n - 1 ? 100 : ((i + 0.5) / n) * 100);
  const ticks: EraAxisTick[] = [{ index: 0, label: buckets[0]!.label, pct: 0 }];
  let lastPct = 0;
  for (let i = 1; i < n - 1; i += 1) {
    const cur = buckets[i]!;
    const prev = buckets[i - 1]!;
    if (cur.major < 0 || cur.major === prev.major) continue;
    const pct = pctOf(i);
    if (pct - lastPct >= MIN_TICK_GAP_PCT && 100 - pct >= MIN_TICK_GAP_PCT) {
      ticks.push({ index: i, label: cur.label, pct });
      lastPct = pct;
    }
  }
  if (ticks.length === 1 && n >= 6) {
    const mid = Math.floor((n - 1) / 2);
    ticks.push({ index: mid, label: buckets[mid]!.label, pct: pctOf(mid) });
  }
  ticks.push({ index: n - 1, label: buckets[n - 1]!.label, pct: 100 });
  return ticks;
}

export function computeExcelEraIndex(
  index: ExcelJsonIndex,
  annotations: ExcelLocaleAnnotations,
  versions: readonly VersionOption[],
  channel: Channel,
): ExcelEraIndex {
  const seqToVersion = new Map<number, VersionOption>();
  for (const ver of versions) seqToVersion.set(ver.seq_idx, ver);

  const spans = getRecordSpans(index);
  const recordEraSeqs = new Int32Array(spans.count).fill(-1);
  const { lines, keys, valueFirstSeenSeqs } = annotations;

  let cursor = 0;
  let prevLine = -1;
  for (let i = 0; i < lines.length; i += 1) {
    const lineNo = lines[i];
    const key = keys[i];
    if (lineNo === undefined || key === undefined || !Object.hasOwn(valueFirstSeenSeqs, key))
      continue;
    const seq = valueFirstSeenSeqs[key];
    if (seq === undefined || seq < 0) continue;
    const lineIdx0 = lineNo - 1;
    let recIdx = -1;
    if (lineIdx0 >= prevLine) {
      while (cursor < spans.count && (spans.ends[cursor] ?? 0) < lineIdx0) cursor += 1;
      if (
        cursor < spans.count &&
        lineIdx0 >= (spans.starts[cursor] ?? 0) &&
        lineIdx0 <= (spans.ends[cursor] ?? -1)
      )
        recIdx = cursor;
    } else {
      recIdx = findRecordIndexForLine(spans, lineIdx0);
    }
    prevLine = lineIdx0;
    if (recIdx >= 0 && seq > (recordEraSeqs[recIdx] ?? -1)) recordEraSeqs[recIdx] = seq;
  }

  const seqCounts = new Map<number, number>();
  let localizedRecords = 0;
  let unlocalizedRecords = 0;
  for (let r = 0; r < spans.count; r += 1) {
    const seq = recordEraSeqs[r] ?? -1;
    if (seq < 0) {
      unlocalizedRecords += 1;
    } else {
      localizedRecords += 1;
      seqCounts.set(seq, (seqCounts.get(seq) ?? 0) + 1);
    }
  }

  let minPopulatedSeq: number | null = null;
  let maxPopulatedSeq: number | null = null;
  let populatedPatchCount = 0;
  for (const [seq, count] of seqCounts) {
    if (count <= 0) continue;
    populatedPatchCount += 1;
    if (minPopulatedSeq === null || seq < minPopulatedSeq) minPopulatedSeq = seq;
    if (maxPopulatedSeq === null || seq > maxPopulatedSeq) maxPopulatedSeq = seq;
  }
  const singlePatchLabel =
    populatedPatchCount === 1 && minPopulatedSeq !== null
      ? (seqToVersion.get(minPopulatedSeq)?.label ?? null)
      : null;

  const bucketVersions = new Map<number, VersionOption>();
  for (const ver of versions) {
    if (channel === "BETA" || ver.channel === "REL") bucketVersions.set(ver.seq_idx, ver);
  }
  for (const seq of seqCounts.keys()) {
    const ver = seqToVersion.get(seq);
    if (ver) bucketVersions.set(seq, ver);
  }

  const sortedVersions = [...bucketVersions.values()].toSorted((a, b) => a.seq_idx - b.seq_idx);
  const buckets: PatchEraBucket[] = [];
  let maxBucketCount = 0;
  const majorAcc = new Map<number, { minSeq: number; maxSeq: number; count: number }>();

  for (const ver of sortedVersions) {
    const major = majorEraFromLabel(ver.label);
    const count = seqCounts.get(ver.seq_idx) ?? 0;
    if (count > maxBucketCount) maxBucketCount = count;
    const ageRatio = computeAgeRatio(ver.seq_idx, minPopulatedSeq, maxPopulatedSeq);
    const stop = debutColorStop(ageRatio);
    buckets.push({
      seqIdx: ver.seq_idx,
      label: ver.label,
      major,
      ageRatio,
      colorSeg: stop.seg,
      colorMixPct: stop.mixPct,
      count,
      isBeta: ver.channel === "BETA",
    });
    if (major >= 0) {
      const prev = majorAcc.get(major);
      if (prev) {
        prev.minSeq = Math.min(prev.minSeq, ver.seq_idx);
        prev.maxSeq = Math.max(prev.maxSeq, ver.seq_idx);
        prev.count += count;
      } else {
        majorAcc.set(major, { minSeq: ver.seq_idx, maxSeq: ver.seq_idx, count });
      }
    }
  }

  const majorGroups: MajorEraGroup[] = [...majorAcc.entries()]
    .filter(([, g]) => g.count > 0)
    .toSorted(([a], [b]) => a - b)
    .map(([major, g]) => ({
      major,
      label: `${major}.x`,
      minSeq: g.minSeq,
      maxSeq: g.maxSeq,
      count: g.count,
    }));

  const axisTicks = computeAxisTicks(buckets);

  return {
    recordEraSeqs,
    seqToVersion,
    buckets,
    majorGroups,
    axisTicks,
    minPopulatedSeq,
    maxPopulatedSeq,
    populatedPatchCount,
    singlePatchLabel,
    totalRecords: spans.count,
    localizedRecords,
    unlocalizedRecords,
    maxBucketCount,
  };
}

export function matchesEraFilter(recordSeq: number, filter: EraFilter | null): boolean {
  if (!filter) return true;
  if (filter.kind === "unlocalized") return recordSeq < 0;
  return recordSeq >= filter.minSeq && recordSeq <= filter.maxSeq;
}

export function countEraFilterMatches(era: ExcelEraIndex, filter: EraFilter | null): number {
  if (!filter) return era.totalRecords;
  if (filter.kind === "unlocalized") return era.unlocalizedRecords;
  let total = 0;
  for (let i = 0; i < era.recordEraSeqs.length; i += 1) {
    if (matchesEraFilter(era.recordEraSeqs[i] ?? -1, filter)) total += 1;
  }
  return total;
}

export function selectPatchBar(
  current: EraFilter | null,
  anchorSeq: number | null,
  clickedSeq: number,
  shiftKey: boolean,
): { readonly filter: EraFilter | null; readonly anchorSeq: number | null } {
  if (shiftKey && anchorSeq !== null) {
    return {
      filter: {
        kind: "range",
        minSeq: Math.min(anchorSeq, clickedSeq),
        maxSeq: Math.max(anchorSeq, clickedSeq),
      },
      anchorSeq,
    };
  }
  if (
    current?.kind === "range" &&
    current.major === undefined &&
    current.minSeq === clickedSeq &&
    current.maxSeq === clickedSeq
  ) {
    return { filter: null, anchorSeq: null };
  }
  return {
    filter: { kind: "range", minSeq: clickedSeq, maxSeq: clickedSeq },
    anchorSeq: clickedSeq,
  };
}

export function toggleMajorEraFilter(
  current: EraFilter | null,
  group: MajorEraGroup,
): { readonly filter: EraFilter | null; readonly anchorSeq: number | null } {
  if (
    current?.kind === "range" &&
    current.major === group.major &&
    current.minSeq === group.minSeq &&
    current.maxSeq === group.maxSeq
  ) {
    return { filter: null, anchorSeq: null };
  }
  return {
    filter: { kind: "range", minSeq: group.minSeq, maxSeq: group.maxSeq, major: group.major },
    anchorSeq: group.minSeq,
  };
}

export function toggleUnlocalizedEraFilter(current: EraFilter | null): {
  readonly filter: EraFilter | null;
  readonly anchorSeq: number | null;
} {
  if (current?.kind === "unlocalized") return { filter: null, anchorSeq: null };
  return { filter: { kind: "unlocalized" }, anchorSeq: null };
}

function packRecordRanges(ranges: readonly (readonly [number, number])[]): ExcelDisplayProjection {
  if (!ranges.length) return { mode: "records", rowCount: 0, rows: EMPTY_I32 };
  const total = ranges.reduce((sum, [s, e], i) => sum + Number(i > 0) + (e - s + 1), 0);
  const out = new Int32Array(total);
  let pos = 0;
  for (let i = 0; i < ranges.length; i += 1) {
    const [s, e] = ranges[i]!;
    if (i > 0) out[pos++] = -(s - ranges[i - 1]![1] - 1);
    for (let ln = s; ln <= e; ln += 1) out[pos++] = ln;
  }
  return { mode: "records", rowCount: out.length, rows: out };
}

export function buildEraDisplayProjection(
  index: ExcelJsonIndex,
  search: ExcelJsonSearchResult | null,
  mode: ExcelJsonFilterMode,
  era: ExcelEraIndex | null,
  filter: EraFilter | null,
): ExcelDisplayProjection {
  if (!era || !filter) return buildDisplayProjection(index, search, mode);

  const spans = getRecordSpans(index);
  const hasSearch = Boolean(search?.query.length && search.error === null);

  if (hasSearch && mode === "lines") {
    const matched = search!.uniqueMatchedLines;
    const kept: number[] = [];
    let c = 0;
    for (let i = 0; i < matched.length; i += 1) {
      const ln = matched[i] ?? 0;
      while (c < spans.count && (spans.ends[c] ?? 0) < ln) c += 1;
      if (
        c < spans.count &&
        ln >= (spans.starts[c] ?? 0) &&
        ln <= (spans.ends[c] ?? -1) &&
        matchesEraFilter(era.recordEraSeqs[c] ?? -1, filter)
      ) {
        kept.push(ln);
      }
    }
    const rows = Int32Array.from(kept);
    return { mode: "lines", rowCount: rows.length, rows };
  }

  const ranges: [number, number][] = [];
  const pushSpan = (r: number) => {
    const s = spans.starts[r] ?? 0;
    const e = spans.ends[r] ?? s;
    const prev = ranges.at(-1);
    if (prev && s <= prev[1] + 1) prev[1] = Math.max(prev[1], e);
    else ranges.push([s, e]);
  };

  if (hasSearch && mode === "records") {
    const matched = search!.uniqueMatchedLines;
    let c = 0;
    let lastRec = -1;
    for (let i = 0; i < matched.length; i += 1) {
      const ln = matched[i] ?? 0;
      while (c < spans.count && (spans.ends[c] ?? 0) < ln) c += 1;
      if (
        c !== lastRec &&
        c < spans.count &&
        ln >= (spans.starts[c] ?? 0) &&
        ln <= (spans.ends[c] ?? -1)
      ) {
        lastRec = c;
        if (matchesEraFilter(era.recordEraSeqs[c] ?? -1, filter)) pushSpan(c);
      }
    }
    return packRecordRanges(ranges);
  }

  for (let r = 0; r < spans.count; r += 1) {
    if (matchesEraFilter(era.recordEraSeqs[r] ?? -1, filter)) pushSpan(r);
  }
  return packRecordRanges(ranges);
}

export function resolveRecordLineDebut(
  index: ExcelJsonIndex,
  era: ExcelEraIndex,
  lineIdx0: number,
): RecordLineDebutInfo | null {
  const spans = getRecordSpans(index);
  const recIdx = findRecordIndexForLine(spans, lineIdx0);
  if (recIdx < 0) return null;
  const isOpening = (spans.starts[recIdx] ?? -1) === lineIdx0;
  const seqIdx = era.recordEraSeqs[recIdx] ?? -1;
  if (seqIdx < 0) return { kind: "unlocalized", isOpening };
  const ver = era.seqToVersion.get(seqIdx);
  if (!ver) return { kind: "unlocalized", isOpening };
  const stop = debutColorStop(ageRatioForSeq(era, seqIdx));
  return {
    kind: "localized",
    seqIdx,
    label: ver.label,
    colorSeg: stop.seg,
    colorMixPct: stop.mixPct,
    isOpening,
  };
}

export function lookupHashDebutLabel(
  annotations: ExcelLocaleAnnotations | null,
  seqToLabel: ReadonlyMap<number, string>,
  key: string,
): string | null {
  if (!annotations || !Object.hasOwn(annotations.valueFirstSeenSeqs, key)) return null;
  const seq = annotations.valueFirstSeenSeqs[key];
  if (seq === undefined || seq < 0) return null;
  return seqToLabel.get(seq) ?? null;
}
