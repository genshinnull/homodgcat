import type {
  DiffDeleteBlock,
  DiffEqualBlock,
  DiffInsertBlock,
  DiffReplaceBlock,
  HighlightSpan,
  HydratedKey,
  RubyAnnotation,
  RubyHighlight,
  SecondaryText,
} from "@/generated/types";

export type DiffBlock = DiffEqualBlock | DiffDeleteBlock | DiffInsertBlock | DiffReplaceBlock;

export interface HighlightSlice {
  readonly text: string;
  readonly highlighted: boolean;
  readonly clipLeft?: boolean;
  readonly clipRight?: boolean;
}

interface AnnotatedTextPayload {
  readonly text: string;
  readonly rubies: readonly RubyAnnotation[];
  readonly highlights: readonly HighlightSpan[];
  readonly rubyHighlights: readonly RubyHighlight[];
}

type AnnotatedReplaceSegment =
  | { readonly op: "delete"; readonly text: string; readonly highlights: readonly HighlightSpan[] }
  | (AnnotatedTextPayload & { readonly op: "equal" | "insert" });

export type AnnotatedDiffBlock =
  | (AnnotatedTextPayload & { readonly kind: "equal" })
  | (AnnotatedTextPayload & { readonly kind: "insert" })
  | {
      readonly kind: "delete";
      readonly text: string;
      readonly highlights: readonly HighlightSpan[];
    }
  | { readonly kind: "replace"; readonly segments: readonly AnnotatedReplaceSegment[] };

type AnyDiffBlock = DiffBlock | AnnotatedDiffBlock;

export type RubyChangeEntry =
  | { readonly kind: "added"; readonly text: string }
  | { readonly kind: "deleted"; readonly text: string }
  | {
      readonly kind: "modified";
      readonly oldTexts: readonly string[];
      readonly newTexts: readonly string[];
    }
  | {
      readonly kind: "repositioned";
      readonly text: string;
      readonly oldAnchor: string | null;
      readonly newAnchor: string | null;
      readonly oldOffset: number;
      readonly newOffset: number;
    };

type BilingualDiffCell =
  | {
      readonly kind: "diff";
      readonly blocks: readonly AnnotatedDiffBlock[];
      readonly changed: boolean;
      readonly isBlank: boolean;
    }
  | (AnnotatedTextPayload & {
      readonly kind: "plain";
      readonly changed: false;
      readonly isBlank: boolean;
    });

export type ExcerptWindow = ReturnType<typeof buildExcerptWindow>;
export type BilingualDiffRow = ReturnType<typeof buildBilingualDiffAlignment>["rows"][number];
export type FormattedSpeakerSignals = NonNullable<ReturnType<typeof formatDialogueSpeaker>>;

const INNER_QUOTE_PAIRS: readonly (readonly [string, string])[] = [
  ["『", "』"],
  ["「", "」"],
  ["《", "》"],
  ["〈", "〉"],
  ["“", "”"],
  ['"', '"'],
];
const ASCII_WORD_RE = /^[A-Za-z0-9'\u2019-]$/;
const CJK_STOP_RE = /^[\s，。！？、；：（）()【】[\]「」『』《》〈〉""''…—,.!?;:\n\r]$/;
const QUOTE_STOP_RE = /[，。！？、；：…,.!?;:\n\r]/;
const EMPTY_ANNOTATIONS = { rubies: [], highlights: [], rubyHighlights: [] } as const;

const isAscii = (ch: string | undefined): boolean => ch !== undefined && ASCII_WORD_RE.test(ch);
const isCjkWord = (ch: string | undefined): boolean => !CJK_STOP_RE.test(ch ?? "");
const sortIndexedRubies = (rubies: readonly RubyAnnotation[]) =>
  rubies
    .map((ruby, index) => ({ ruby, index }))
    .toSorted((a, b) => a.ruby.offset - b.ruby.offset || a.index - b.index);

function sliceCodepoints(
  chars: readonly string[],
  start: number,
  end: number,
  highlights: readonly HighlightSpan[],
): HighlightSlice[] {
  const merged: HighlightSpan[] = [];
  for (const s of highlights
    .map((h) => ({
      start: Math.max(0, Math.min(chars.length, h.start)),
      end: Math.max(0, Math.min(chars.length, h.end)),
    }))
    .filter((h) => h.end > h.start)
    .toSorted((a, b) => a.start - b.start || a.end - b.end)) {
    const prev = merged.at(-1);
    if (prev && s.start <= prev.end) prev.end = Math.max(prev.end, s.end);
    else merged.push({ ...s });
  }
  const slices: HighlightSlice[] = [];
  let cursor = start;
  for (const span of merged) {
    if (span.end <= start) continue;
    if (span.start >= end) break;
    const [hlS, hlE] = [Math.max(start, span.start), Math.min(end, span.end)];
    if (hlS > cursor) slices.push({ text: chars.slice(cursor, hlS).join(""), highlighted: false });
    if (hlE > hlS) {
      slices.push({
        text: chars.slice(hlS, hlE).join(""),
        highlighted: true,
        ...(hlS > span.start ? { clipLeft: true } : {}),
        ...(hlE < span.end ? { clipRight: true } : {}),
      });
    }
    cursor = hlE;
  }
  if (cursor < end) slices.push({ text: chars.slice(cursor, end).join(""), highlighted: false });
  return slices;
}

function projectHighlightSpans(
  startOffset: number,
  endOffset: number,
  highlights: readonly HighlightSpan[],
): HighlightSpan[] {
  if (!highlights.length || endOffset <= startOffset) return [];
  const len = endOffset - startOffset;
  return highlights.flatMap((s) =>
    s.end <= startOffset || s.start >= endOffset
      ? []
      : [{ start: Math.max(0, s.start - startOffset), end: Math.min(len, s.end - startOffset) }],
  );
}

function findTightQuoteRange(
  chars: readonly string[],
  offset: number,
): readonly [number, number] | null {
  for (const [open, close] of INNER_QUOTE_PAIRS) {
    if (open === close) {
      let ls = offset;
      while (ls > 0 && chars[ls - 1] !== "\n") ls -= 1;
      let count = 0;
      for (let k = ls; k < offset; k += 1) if (chars[k] === open) count += 1;
      if (count % 2 === 0 && chars[offset] !== open) continue;
    }
    let [left, right] = [-1, -1];
    for (let i = Math.min(offset, chars.length - 1); i >= Math.max(0, offset - 12); i -= 1) {
      if (chars[i] === "\n" || (i < offset && chars[i] === close && open !== close)) break;
      if (chars[i] === open) {
        left = i;
        break;
      }
    }
    if (left === -1) continue;
    for (let j = Math.max(offset, left + 1); j <= Math.min(chars.length - 1, left + 13); j += 1) {
      if (chars[j] === "\n" || (chars[j] === open && open !== close)) break;
      if (chars[j] === close) {
        right = j;
        break;
      }
    }
    if (
      right > left + 1 &&
      offset > left &&
      offset <= right &&
      !QUOTE_STOP_RE.test(chars.slice(left + 1, right).join(""))
    ) {
      return [left + 1, right];
    }
  }
  return null;
}

function expandAscii(chars: readonly string[], start: number, end: number, lo: number, hi: number) {
  while (start > lo && isAscii(chars[start - 1])) start -= 1;
  while (end < hi && isAscii(chars[end])) end += 1;
  return [start, end] as const;
}

const expandCjkOne = (
  chars: readonly string[],
  start: number,
  end: number,
  lo: number,
  hi: number,
) =>
  [
    start > lo && isCjkWord(chars[start - 1]) ? start - 1 : start,
    end < hi && isCjkWord(chars[end]) ? end + 1 : end,
  ] as const;

function extractRubyAnchorLabel(chars: readonly string[], ruby: RubyAnnotation): string | null {
  if (!chars.length) return null;
  const offset = Math.max(0, Math.min(chars.length, ruby.offset));
  const quoted = findTightQuoteRange(chars, offset);
  if (quoted && quoted[1] > quoted[0]) return chars.slice(quoted[0], quoted[1]).join("");
  const probe =
    ruby.kind === "S" && offset > 0 && !isAscii(chars[offset])
      ? offset - 1
      : offset < chars.length && isAscii(chars[offset])
        ? offset
        : offset > 0 && isAscii(chars[offset - 1])
          ? offset - 1
          : Math.min(chars.length - 1, offset);
  if (isAscii(chars[probe])) {
    const [l, r] = expandAscii(chars, probe, probe + 1, 0, chars.length);
    return chars.slice(l, r).join("");
  }
  const [start, end] = expandCjkOne(
    chars,
    ruby.kind === "S" && offset > 0 ? offset - 1 : offset,
    offset,
    0,
    chars.length,
  );
  return end > start
    ? chars.slice(start, end).join("")
    : (chars[Math.min(chars.length - 1, offset)] ?? null);
}

export function buildAnnotatedRuns(
  text: string,
  rubies: readonly RubyAnnotation[],
  textHighlights: readonly HighlightSpan[] = [],
  rubyHighlights: readonly RubyHighlight[] = [],
) {
  const chars = Array.from(text);
  if (!chars.length) return [];
  const plainRun = (s: number, e: number) => ({
    kind: "text" as const,
    slices: sliceCodepoints(chars, s, e, textHighlights),
  });
  if (!rubies.length) return [plainRun(0, chars.length)];

  const rubyHlMap = new Map(rubyHighlights.map((rh) => [rh.ruby_index, rh.spans]));
  let coreCursor = 0;
  const positioned = sortIndexedRubies(rubies).flatMap(({ ruby, index }) => {
    const trimmed = Array.from(ruby.text.trim());
    if (!trimmed.length) return [];
    const ts = Array.from(ruby.text).length - Array.from(ruby.text.trimStart()).length;
    const clamped = Math.max(0, Math.min(chars.length, ruby.offset));
    const isSingle = ruby.kind === "S" && clamped > 0 && clamped - 1 >= coreCursor;
    const coreStart = isSingle ? clamped - 1 : Math.max(coreCursor, clamped);
    const coreEnd = isSingle ? clamped : coreStart;
    coreCursor = coreEnd;
    return [
      {
        anchorMode: (isSingle ? "single" : "boundary") as "single" | "boundary",
        coreStart,
        coreEnd,
        rubyText: trimmed.join(""),
        rubySlices: sliceCodepoints(
          trimmed,
          0,
          trimmed.length,
          projectHighlightSpans(ts, ts + trimmed.length, rubyHlMap.get(index) ?? []),
        ),
      },
    ];
  });
  if (!positioned.length) return [plainRun(0, chars.length)];

  let pos = 0;
  const sliceIf = (s: number, e: number) =>
    s < e ? sliceCodepoints(chars, s, e, textHighlights) : [];
  const runs = positioned.flatMap((curr, i) => {
    const nextCore = positioned[i + 1]?.coreStart ?? chars.length;
    let [ws, we] = [curr.coreStart, curr.coreEnd];
    const touchAscii =
      curr.anchorMode === "single"
        ? isAscii(chars[curr.coreStart])
        : (ws > pos && isAscii(chars[ws - 1])) || (we < nextCore && isAscii(chars[we]));
    if (touchAscii) {
      [ws, we] = expandAscii(chars, ws, we, pos, nextCore);
    } else if (curr.anchorMode === "boundary" || isCjkWord(chars[curr.coreStart])) {
      [ws, we] = expandCjkOne(chars, ws, we, pos, nextCore);
      if (curr.anchorMode === "boundary" && ws === curr.coreStart && we === curr.coreEnd) {
        if (ws > pos && chars[ws - 1] !== "\n") ws -= 1;
        else if (we < nextCore && chars[we] !== "\n") we += 1;
      }
    }
    const rubyRun = {
      kind: "ruby" as const,
      anchorMode: curr.anchorMode,
      rubyText: curr.rubyText,
      prefixSlices: sliceIf(ws, curr.coreStart),
      baseSlices: sliceIf(curr.coreStart, curr.coreEnd),
      suffixSlices: sliceIf(curr.coreEnd, we),
      rubySlices: curr.rubySlices,
    };
    const out = ws > pos ? [plainRun(pos, ws), rubyRun] : [rubyRun];
    pos = we;
    return out;
  });
  return pos < chars.length ? [...runs, plainRun(pos, chars.length)] : runs;
}

function splitBySeparator(text: string, separator: "\n" | "\n\n" = "\n") {
  let offset = 0;
  return text.split(separator).map((part) => {
    const len = Array.from(part).length;
    const range = { text: part, start: offset, end: offset + len };
    offset += len + separator.length;
    return range;
  });
}

function projectSliceAnnotations(
  startOffset: number,
  endOffset: number,
  rubies: readonly RubyAnnotation[],
  highlights: readonly HighlightSpan[],
  rubyHighlights: readonly RubyHighlight[],
  exclusiveStartSingle = false,
) {
  const rubyIndexMap = new Map<number, number>();
  const projectedRubies: RubyAnnotation[] = [];
  const items = exclusiveStartSingle
    ? sortIndexedRubies(rubies)
    : rubies.map((ruby, index) => ({ ruby, index }));
  for (const { ruby, index } of items) {
    const owned =
      ruby.kind === "S" && ruby.offset > 0
        ? (exclusiveStartSingle ? ruby.offset > startOffset : ruby.offset >= startOffset) &&
          ruby.offset <= endOffset
        : ruby.offset >= startOffset && ruby.offset < endOffset;
    if (!owned) continue;
    rubyIndexMap.set(index, projectedRubies.length);
    projectedRubies.push({ offset: ruby.offset - startOffset, text: ruby.text, kind: ruby.kind });
  }
  return {
    rubies: projectedRubies,
    highlights: projectHighlightSpans(startOffset, endOffset, highlights),
    rubyHighlights: rubyHighlights.flatMap((rh) => {
      const mapped = rubyIndexMap.get(rh.ruby_index);
      return mapped !== undefined ? [{ ruby_index: mapped, spans: rh.spans }] : [];
    }),
  };
}

const makeExcerpt = <M extends "full" | "lines" | "chars">(
  mode: M,
  fullLineCount: number,
  fullCharCount: number,
  excerptText: string,
  ann: {
    readonly rubies: readonly RubyAnnotation[];
    readonly highlights: readonly HighlightSpan[];
    readonly rubyHighlights: readonly RubyHighlight[];
  },
  win: {
    readonly startLine?: number;
    readonly endLine?: number;
    readonly clippedBefore?: number;
    readonly clippedAfter?: number;
  } = {},
) => ({
  mode,
  isCollapsible: mode !== "full",
  fullLineCount,
  fullCharCount,
  startLine: win.startLine ?? 0,
  endLine: win.endLine ?? fullLineCount,
  clippedBefore: win.clippedBefore ?? 0,
  clippedAfter: win.clippedAfter ?? 0,
  excerptText,
  excerptRubies: ann.rubies,
  excerptHighlights: ann.highlights,
  excerptRubyHighlights: ann.rubyHighlights,
});

function buildLineExcerptWindow(
  lineRanges: ReturnType<typeof splitBySeparator>,
  fullCharCount: number,
  startLine: number,
  endLine: number,
  rubies: readonly RubyAnnotation[],
  highlights: readonly HighlightSpan[],
  rubyHighlights: readonly RubyHighlight[],
) {
  return makeExcerpt(
    "lines",
    lineRanges.length,
    fullCharCount,
    lineRanges
      .slice(startLine, endLine)
      .map((lr) => lr.text)
      .join("\n"),
    projectSliceAnnotations(
      lineRanges[startLine]!.start,
      lineRanges[endLine - 1]!.end,
      rubies,
      highlights,
      rubyHighlights,
    ),
    { startLine, endLine, clippedBefore: startLine, clippedAfter: lineRanges.length - endLine },
  );
}

export function buildExcerptWindow(
  text: string,
  rubies: readonly RubyAnnotation[],
  highlights: readonly HighlightSpan[] = [],
  rubyHighlights: readonly RubyHighlight[] = [],
) {
  const chars = Array.from(text);
  const lineRanges = splitBySeparator(text);
  const [fullCharCount, fullLineCount] = [chars.length, lineRanges.length];
  if (fullCharCount <= 600 && fullLineCount <= 8) {
    return makeExcerpt("full", fullLineCount, fullCharCount, text, {
      rubies,
      highlights,
      rubyHighlights,
    });
  }
  const anchorOffsets = highlights.length
    ? highlights.map((s) => s.start)
    : rubyHighlights.flatMap((rh) => {
        const off = rubies[rh.ruby_index]?.offset;
        return off !== undefined ? [off] : [];
      });
  const anchorOffset = anchorOffsets.length ? Math.min(...anchorOffsets) : null;

  const charWindow = () => {
    const rawStart =
      anchorOffset === null ? 0 : Math.max(0, Math.min(fullCharCount - 480, anchorOffset - 120));
    const rawEnd = Math.min(fullCharCount, rawStart + 480);
    const p = projectSliceAnnotations(rawStart, rawEnd, rubies, highlights, rubyHighlights);
    const [prefix, suffix] = [rawStart > 0 ? "…" : "", rawEnd < fullCharCount ? "…" : ""];
    const shift = prefix.length;
    return makeExcerpt(
      "chars",
      fullLineCount,
      fullCharCount,
      `${prefix}${chars.slice(rawStart, rawEnd).join("")}${suffix}`,
      {
        rubies: p.rubies.map((r) => ({ ...r, offset: r.offset + shift })),
        highlights: p.highlights.map((h) => ({ start: h.start + shift, end: h.end + shift })),
        rubyHighlights: p.rubyHighlights,
      },
      { clippedBefore: rawStart > 0 ? 1 : 0, clippedAfter: rawEnd < fullCharCount ? 1 : 0 },
    );
  };
  if (fullLineCount === 1) return charWindow();

  const found =
    anchorOffset === null
      ? -1
      : lineRanges.findIndex((lr) => anchorOffset >= lr.start && anchorOffset <= lr.end);
  const startLine = Math.max(0, (found === -1 ? 0 : found) - 1);
  let endLine = Math.min(fullLineCount, startLine + 1);
  let acc = lineRanges[startLine]!.end - lineRanges[startLine]!.start;
  while (endLine < fullLineCount && endLine - startLine < 6 && acc < 500) {
    acc += lineRanges[endLine]!.end - lineRanges[endLine]!.start + 1;
    endLine += 1;
  }
  return startLine === 0 && endLine === fullLineCount
    ? charWindow()
    : buildLineExcerptWindow(
        lineRanges,
        fullCharCount,
        startLine,
        endLine,
        rubies,
        highlights,
        rubyHighlights,
      );
}

export function buildMatchedLineExcerpt(
  text: string,
  rubies: readonly RubyAnnotation[],
  startLine: number,
  endLine: number,
): ExcerptWindow {
  const lineRanges = splitBySeparator(text);
  const safeStart = Math.max(0, Math.min(lineRanges.length - 1, startLine));
  return buildLineExcerptWindow(
    lineRanges,
    Array.from(text).length,
    safeStart,
    Math.max(safeStart + 1, Math.min(lineRanges.length, endLine)),
    rubies,
    [],
    [],
  );
}

export function annotateDiffBlocks(
  blocks: readonly DiffBlock[],
  text?: string,
  rubies: readonly RubyAnnotation[] = [],
  highlights: readonly HighlightSpan[] = [],
  rubyHighlights: readonly RubyHighlight[] = [],
  oldHighlights: readonly HighlightSpan[] = [],
): AnnotatedDiffBlock[] {
  const lineRanges = text !== undefined ? splitBySeparator(text) : null;
  let [lineCursor, oldOffset] = [0, 0];
  return blocks.map((block): AnnotatedDiffBlock => {
    if (block.kind === "delete") {
      const len = Array.from(block.text).length;
      const delHighlights = projectHighlightSpans(oldOffset, oldOffset + len, oldHighlights);
      oldOffset += len + 1;
      return { kind: "delete", text: block.text, highlights: delHighlights };
    }
    const lineRange = lineRanges?.[lineCursor++];
    if (block.kind === "replace") {
      const reconstructed = block.segments
        .filter((s) => s.op !== "delete")
        .map((s) => s.text)
        .join("");
      const lineProj =
        lineRange && reconstructed === lineRange.text
          ? projectSliceAnnotations(
              lineRange.start,
              lineRange.end,
              rubies,
              highlights,
              rubyHighlights,
            )
          : null;
      let segCursor = 0;
      const segments: AnnotatedReplaceSegment[] = block.segments.map((seg) => {
        const segLen = Array.from(seg.text).length;
        if (seg.op === "delete") {
          const segHl = projectHighlightSpans(oldOffset, oldOffset + segLen, oldHighlights);
          oldOffset += segLen;
          return { op: "delete", text: seg.text, highlights: segHl };
        }
        if (seg.op === "equal") oldOffset += segLen;
        if (!lineProj) return { op: seg.op, text: seg.text, ...EMPTY_ANNOTATIONS };
        const [segStart, segEnd] = [segCursor, (segCursor += segLen)];
        return {
          op: seg.op,
          text: seg.text,
          ...projectSliceAnnotations(
            segStart,
            segEnd,
            lineProj.rubies,
            lineProj.highlights,
            lineProj.rubyHighlights,
            true,
          ),
        };
      });
      oldOffset += 1;
      return { kind: "replace", segments };
    }
    if (block.kind === "equal") oldOffset += Array.from(block.text).length + 1;
    const projected =
      lineRange && lineRange.text === block.text
        ? projectSliceAnnotations(
            lineRange.start,
            lineRange.end,
            rubies,
            highlights,
            rubyHighlights,
          )
        : EMPTY_ANNOTATIONS;
    return block.kind === "equal"
      ? { kind: "equal", text: block.text, ...projected }
      : { kind: "insert", text: block.text, ...projected };
  });
}

export function buildRubyChanges(
  oldRubies: readonly RubyAnnotation[],
  newRubies: readonly RubyAnnotation[],
  options?: {
    readonly oldText?: string;
    readonly newText?: string;
    readonly baseTextChanged?: boolean;
  },
): RubyChangeEntry[] {
  if (!oldRubies.length && !newRubies.length) return [];
  const sortedOld = sortIndexedRubies(oldRubies).map((i) => i.ruby);
  const sortedNew = sortIndexedRubies(newRubies).map((i) => i.ruby);
  const [oldTexts, newTexts] = [sortedOld.map((r) => r.text), sortedNew.map((r) => r.text)];
  const [m, n] = [oldTexts.length, newTexts.length];
  const dp = Array.from({ length: m + 1 }, () => Array<number>(n + 1).fill(0));
  for (let i = m - 1; i >= 0; i -= 1) {
    for (let j = n - 1; j >= 0; j -= 1) {
      dp[i]![j] =
        oldTexts[i] === newTexts[j]
          ? dp[i + 1]![j + 1]! + 1
          : Math.max(dp[i + 1]![j]!, dp[i]![j + 1]!);
    }
  }
  const sentinels: Array<readonly [number, number]> = [];
  for (let i = 0, j = 0; i < m && j < n;) {
    if (oldTexts[i] === newTexts[j]) sentinels.push([i++, j++]);
    else if (dp[i + 1]![j]! >= dp[i]![j + 1]!) i += 1;
    else j += 1;
  }
  sentinels.push([m, n]);

  const changes: RubyChangeEntry[] = [];
  let [prevOld, prevNew] = [0, 0];
  for (const [mOld, mNew] of sentinels) {
    const removed = oldTexts.slice(prevOld, mOld);
    const added = newTexts.slice(prevNew, mNew);
    if (!removed.length) added.forEach((text) => changes.push({ kind: "added", text }));
    else if (!added.length) removed.forEach((text) => changes.push({ kind: "deleted", text }));
    else if (removed.length === 1 || added.length === 1) {
      changes.push({ kind: "modified", oldTexts: removed, newTexts: added });
    } else {
      const pairs = Math.min(removed.length, added.length);
      for (let k = 0; k < pairs; k += 1) {
        changes.push({ kind: "modified", oldTexts: [removed[k]!], newTexts: [added[k]!] });
      }
      removed.slice(pairs).forEach((text) => changes.push({ kind: "deleted", text }));
      added.slice(pairs).forEach((text) => changes.push({ kind: "added", text }));
    }
    [prevOld, prevNew] = [mOld + 1, mNew + 1];
  }
  if (changes.length) return changes;

  const baseChanged =
    options?.baseTextChanged ??
    (options?.oldText !== undefined &&
      options?.newText !== undefined &&
      options.oldText !== options.newText);
  if (baseChanged || m !== n) return [];

  const anchorFor = (text: string | undefined, list: readonly RubyAnnotation[]) => {
    const chars = text ? Array.from(text) : [];
    return chars.length ? list.map((r) => extractRubyAnchorLabel(chars, r)) : list.map(() => null);
  };
  const oldAnchors = anchorFor(options?.oldText ?? options?.newText, sortedOld);
  const newAnchors = anchorFor(options?.newText, sortedNew);
  sortedOld.forEach((prev, i) => {
    const curr = sortedNew[i]!;
    if (prev.offset !== curr.offset) {
      changes.push({
        kind: "repositioned",
        text: curr.text,
        oldAnchor: oldAnchors[i] ?? null,
        newAnchor: newAnchors[i] ?? null,
        oldOffset: prev.offset,
        newOffset: curr.offset,
      });
    }
  });
  return changes;
}

type CollapsedChunkBase = {
  readonly kind: "collapsed";
  readonly id: string;
  readonly startIndex: number;
  readonly count: number;
};

function collapseEqualRuns<T, R>(
  items: readonly T[],
  isAnchor: (item: T) => boolean,
  contextLines: number,
  makeItem: (item: T, index: number) => R,
  makeCollapsed: (base: CollapsedChunkBase, slice: readonly T[]) => R,
  prefix: string,
): R[] {
  if (items.length <= contextLines * 2 + 3 || !items.some(isAnchor)) return items.map(makeItem);
  const entries: R[] = [];
  for (let i = 0; i < items.length;) {
    if (isAnchor(items[i]!)) {
      entries.push(makeItem(items[i]!, i++));
      continue;
    }
    const runStart = i;
    while (i < items.length && !isAnchor(items[i]!)) i += 1;
    const [ks, ke] = [runStart === 0 ? 0 : contextLines, i === items.length ? 0 : contextLines];
    if (i - runStart - ks - ke <= 2) {
      for (let j = runStart; j < i; j += 1) entries.push(makeItem(items[j]!, j));
      continue;
    }
    const [midStart, midEnd] = [runStart + ks, i - ke];
    for (let j = runStart; j < midStart; j += 1) entries.push(makeItem(items[j]!, j));
    entries.push(
      makeCollapsed(
        {
          kind: "collapsed",
          id: `${prefix}-${midStart}-${midEnd}`,
          startIndex: midStart,
          count: midEnd - midStart,
        },
        items.slice(midStart, midEnd),
      ),
    );
    for (let j = midEnd; j < i; j += 1) entries.push(makeItem(items[j]!, j));
  }
  return entries;
}

export const collapseDiffBlocks = <T extends AnyDiffBlock>(
  blocks: readonly T[],
  contextLines = 2,
) =>
  collapseEqualRuns<
    T,
    | { readonly kind: "block"; readonly index: number; readonly block: T }
    | (CollapsedChunkBase & { readonly blocks: readonly Extract<T, { readonly kind: "equal" }>[] })
  >(
    blocks,
    (b) =>
      b.kind !== "equal" ||
      ("highlights" in b && b.highlights.length > 0) ||
      ("rubyHighlights" in b && b.rubyHighlights.length > 0),
    contextLines,
    (block, index) => ({ kind: "block", index, block }),
    (base, slice) => ({ ...base, blocks: slice as Extract<T, { readonly kind: "equal" }>[] }),
    "diff-collapse",
  );

export function buildBilingualAlignment(
  primaryText: string,
  primaryRubies: readonly RubyAnnotation[],
  primaryHighlights: readonly HighlightSpan[],
  primaryRubyHighlights: readonly RubyHighlight[],
  secondaryText: string,
  secondaryRubies: readonly RubyAnnotation[],
) {
  for (const separator of ["\n", "\n\n"] as const) {
    const pParts = splitBySeparator(primaryText, separator);
    const sParts = splitBySeparator(secondaryText, separator);
    if (pParts.length > 1 && pParts.length === sParts.length) {
      return {
        aligned: true,
        separator,
        rows: pParts.map((p, index) => {
          const s = sParts[index]!;
          const pp = projectSliceAnnotations(
            p.start,
            p.end,
            primaryRubies,
            primaryHighlights,
            primaryRubyHighlights,
          );
          const sp = projectSliceAnnotations(s.start, s.end, secondaryRubies, [], []);
          return {
            index,
            primaryText: p.text,
            primaryRubies: pp.rubies,
            primaryHighlights: pp.highlights,
            primaryRubyHighlights: pp.rubyHighlights,
            secondaryText: s.text,
            secondaryRubies: sp.rubies,
          };
        }),
      };
    }
  }
  return { aligned: false, separator: null, rows: [] };
}

function buildSideCells(
  blocks: readonly DiffBlock[],
  side: {
    readonly text?: string;
    readonly rubies?: readonly RubyAnnotation[];
    readonly highlights?: readonly HighlightSpan[];
    readonly rubyHighlights?: readonly RubyHighlight[];
    readonly oldHighlights?: readonly HighlightSpan[];
  },
  allowPlain: boolean,
): BilingualDiffCell[] {
  const { text, rubies = [], highlights = [], rubyHighlights = [], oldHighlights = [] } = side;
  if (blocks.length) {
    const slots: AnnotatedDiffBlock[][] = [];
    let pending: Extract<AnnotatedDiffBlock, { readonly kind: "delete" }>[] = [];
    for (const b of annotateDiffBlocks(
      blocks,
      text,
      rubies,
      highlights,
      rubyHighlights,
      oldHighlights,
    )) {
      if (b.kind === "delete") pending.push(b);
      else {
        slots.push([...pending, b]);
        pending = [];
      }
    }
    if (pending.length) {
      const last = slots.at(-1);
      if (!last) return [];
      last.push(...pending);
    }
    return slots.map((slotBlocks) => ({
      kind: "diff",
      blocks: slotBlocks,
      changed: slotBlocks.some((b) => b.kind !== "equal"),
      isBlank:
        slotBlocks.length === 1 && slotBlocks[0]?.kind === "equal" && !slotBlocks[0].text.length,
    }));
  }
  if (!allowPlain || text === undefined) return [];
  return splitBySeparator(text).map((part) => ({
    kind: "plain",
    text: part.text,
    ...projectSliceAnnotations(part.start, part.end, rubies, highlights, rubyHighlights),
    changed: false,
    isBlank: !part.text.length,
  }));
}

export function buildBilingualDiffAlignment(
  primaryBlocks: readonly DiffBlock[],
  secondaryText: string,
  secondaryRubies: readonly RubyAnnotation[],
  secondaryBlocks: readonly DiffBlock[] = [],
  opt?: {
    readonly text?: string;
    readonly rubies?: readonly RubyAnnotation[];
    readonly highlights?: readonly HighlightSpan[];
    readonly rubyHighlights?: readonly RubyHighlight[];
    readonly oldHighlights?: readonly HighlightSpan[];
    readonly secondaryOldHighlights?: readonly HighlightSpan[];
  },
) {
  const pCells = buildSideCells(primaryBlocks, opt ?? {}, secondaryBlocks.length > 0);
  if (pCells.length <= 1) return { aligned: false, rows: [] };
  const sCells = buildSideCells(
    secondaryBlocks,
    { text: secondaryText, rubies: secondaryRubies, oldHighlights: opt?.secondaryOldHighlights },
    true,
  );
  if (pCells.length !== sCells.length) return { aligned: false, rows: [] };
  return {
    aligned: true,
    rows: pCells.map((primary, index) => {
      const secondary = sCells[index]!;
      return {
        index,
        primary,
        secondary,
        changed: primary.changed || secondary.changed,
        isBlank: primary.isBlank && secondary.isBlank,
      };
    }),
  };
}

const cellHasHighlight = (c: BilingualDiffCell): boolean =>
  c.kind === "plain"
    ? c.highlights.length > 0 || c.rubyHighlights.length > 0
    : c.blocks.some(
        (b) => b.kind === "equal" && (b.highlights.length > 0 || b.rubyHighlights.length > 0),
      );

export const collapseBilingualDiffRows = (rows: readonly BilingualDiffRow[], contextLines = 2) =>
  collapseEqualRuns<
    BilingualDiffRow,
    | { readonly kind: "row"; readonly row: BilingualDiffRow }
    | (CollapsedChunkBase & { readonly rows: readonly BilingualDiffRow[] })
  >(
    rows,
    (r) => r.changed || cellHasHighlight(r.primary) || cellHasHighlight(r.secondary),
    contextLines,
    (row) => ({ kind: "row", row }),
    (base, slice) => ({ ...base, rows: slice }),
    "bilingual-diff-collapse",
  );

export function collectSharedSecondary(keys: readonly HydratedKey[]): {
  readonly shared: SecondaryText | null;
  readonly differingByKey: ReadonlyMap<string, SecondaryText>;
} {
  const withSec = keys.filter(
    (k): k is HydratedKey & { secondary: SecondaryText } => k.secondary != null,
  );
  if (!withSec.length) return { shared: null, differingByKey: new Map() };
  const primary = withSec[0]!.secondary;
  const isSame = (a: SecondaryText, b: SecondaryText) => {
    if (a.doc_id !== b.doc_id) return false;
    const [ac, bc] = [a.change ?? null, b.change ?? null];
    if (!ac || !bc) return ac === bc;
    return (
      ac.kind === bc.kind &&
      (ac.kind !== "modified" || (bc.kind === "modified" && ac.old_doc_id === bc.old_doc_id))
    );
  };
  return {
    shared: primary,
    differingByKey: new Map(
      withSec
        .slice(1)
        .filter((k) => !isSame(k.secondary, primary))
        .map((k) => [k.text_key, k.secondary]),
    ),
  };
}

export function formatDialogueSpeaker(input: {
  readonly speaker_name?: string | null;
  readonly override_speaker_name?: string | null;
  readonly title_speaker_name?: string | null;
}) {
  const clean = (v: string | null | undefined) => (typeof v === "string" ? v.trim() || null : null);
  const [primary, rawOverride, rawTitle] = [
    clean(input.speaker_name),
    clean(input.override_speaker_name),
    clean(input.title_speaker_name),
  ];
  const override = rawOverride !== primary ? rawOverride : null;
  const title = rawTitle !== primary && rawTitle !== override ? rawTitle : null;
  const displayName = override ?? primary ?? rawTitle;
  return displayName === null
    ? null
    : {
        rolePrefix: override !== null ? primary : null,
        displayName,
        title: override !== null || primary !== null ? title : null,
        primary,
        override,
      };
}

export const shouldShowKeyVersionSpan = (
  key: Pick<HydratedKey, "version_spans" | "in_latest_rel" | "in_latest_beta">,
  valueFirstSeen: string,
  channel: "BETA" | "REL",
): boolean =>
  Boolean(key.version_spans.trim()) &&
  !(
    (channel === "BETA" ? key.in_latest_beta : key.in_latest_rel) &&
    key.version_spans === valueFirstSeen
  );
