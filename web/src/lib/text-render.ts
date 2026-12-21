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

interface PlainRun {
  readonly kind: "text";
  readonly slices: readonly HighlightSlice[];
}

interface RubyRun {
  readonly kind: "ruby";
  readonly anchorMode: "single" | "boundary";
  readonly rubyText: string;
  readonly prefixSlices: readonly HighlightSlice[];
  readonly baseSlices: readonly HighlightSlice[];
  readonly suffixSlices: readonly HighlightSlice[];
  readonly rubySlices: readonly HighlightSlice[];
}

type AnnotatedRun = PlainRun | RubyRun;

export interface ExcerptWindow {
  readonly mode: "full" | "lines" | "chars";
  readonly isCollapsible: boolean;
  readonly fullLineCount: number;
  readonly fullCharCount: number;
  readonly startLine: number;
  readonly endLine: number;
  readonly clippedBefore: number;
  readonly clippedAfter: number;
  readonly excerptText: string;
  readonly excerptRubies: readonly RubyAnnotation[];
  readonly excerptHighlights: readonly HighlightSpan[];
  readonly excerptRubyHighlights: readonly RubyHighlight[];
}

interface AnnotatedDiffEqualBlock {
  readonly kind: "equal";
  readonly text: string;
  readonly rubies: readonly RubyAnnotation[];
  readonly highlights: readonly HighlightSpan[];
  readonly rubyHighlights: readonly RubyHighlight[];
}

interface AnnotatedDiffInsertBlock {
  readonly kind: "insert";
  readonly text: string;
  readonly rubies: readonly RubyAnnotation[];
  readonly highlights: readonly HighlightSpan[];
  readonly rubyHighlights: readonly RubyHighlight[];
}

interface AnnotatedDiffDeleteBlock {
  readonly kind: "delete";
  readonly text: string;
  readonly highlights: readonly HighlightSpan[];
}

type AnnotatedReplaceSegment =
  | {
      readonly op: "delete";
      readonly text: string;
      readonly highlights: readonly HighlightSpan[];
    }
  | {
      readonly op: "equal" | "insert";
      readonly text: string;
      readonly rubies: readonly RubyAnnotation[];
      readonly highlights: readonly HighlightSpan[];
      readonly rubyHighlights: readonly RubyHighlight[];
    };

interface AnnotatedDiffReplaceBlock {
  readonly kind: "replace";
  readonly segments: readonly AnnotatedReplaceSegment[];
}

export type AnnotatedDiffBlock =
  | AnnotatedDiffEqualBlock
  | AnnotatedDiffInsertBlock
  | AnnotatedDiffDeleteBlock
  | AnnotatedDiffReplaceBlock;

type AnyDiffBlock = DiffBlock | AnnotatedDiffBlock;

export type RubyChangeEntry =
  | {
      readonly kind: "added";
      readonly text: string;
    }
  | {
      readonly kind: "deleted";
      readonly text: string;
    }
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

interface BuildRubyChangesOptions {
  readonly oldText?: string;
  readonly newText?: string;
  readonly baseTextChanged?: boolean;
}

interface PrimaryDiffAnnotationOptions {
  readonly text?: string;
  readonly rubies?: readonly RubyAnnotation[];
  readonly highlights?: readonly HighlightSpan[];
  readonly rubyHighlights?: readonly RubyHighlight[];
  readonly oldHighlights?: readonly HighlightSpan[];
  readonly secondaryOldHighlights?: readonly HighlightSpan[];
}

interface DiffDisplayBlock<T extends AnyDiffBlock = DiffBlock> {
  readonly kind: "block";
  readonly index: number;
  readonly block: T;
}

interface DiffCollapsedChunk<T extends AnyDiffBlock = DiffBlock> {
  readonly kind: "collapsed";
  readonly id: string;
  readonly startIndex: number;
  readonly count: number;
  readonly blocks: readonly Extract<T, { readonly kind: "equal" }>[];
}

type DiffDisplayEntry<T extends AnyDiffBlock = DiffBlock> =
  | DiffDisplayBlock<T>
  | DiffCollapsedChunk<T>;

interface BilingualRow {
  readonly index: number;
  readonly primaryText: string;
  readonly primaryRubies: readonly RubyAnnotation[];
  readonly primaryHighlights: readonly HighlightSpan[];
  readonly primaryRubyHighlights: readonly RubyHighlight[];
  readonly secondaryText: string;
  readonly secondaryRubies: readonly RubyAnnotation[];
}

interface BilingualAlignment {
  readonly aligned: boolean;
  readonly separator: "\n" | "\n\n" | null;
  readonly rows: readonly BilingualRow[];
}

type BilingualDiffCell =
  | {
      readonly kind: "diff";
      readonly blocks: readonly AnnotatedDiffBlock[];
      readonly changed: boolean;
      readonly isBlank: boolean;
    }
  | {
      readonly kind: "plain";
      readonly text: string;
      readonly rubies: readonly RubyAnnotation[];
      readonly highlights: readonly HighlightSpan[];
      readonly rubyHighlights: readonly RubyHighlight[];
      readonly changed: false;
      readonly isBlank: boolean;
    };

export interface BilingualDiffRow {
  readonly index: number;
  readonly primary: BilingualDiffCell;
  readonly secondary: BilingualDiffCell;
  readonly changed: boolean;
  readonly isBlank: boolean;
}

interface BilingualDiffAlignment {
  readonly aligned: boolean;
  readonly rows: readonly BilingualDiffRow[];
}

interface BilingualDiffDisplayRow {
  readonly kind: "row";
  readonly row: BilingualDiffRow;
}

interface BilingualDiffCollapsedChunk {
  readonly kind: "collapsed";
  readonly id: string;
  readonly startIndex: number;
  readonly count: number;
  readonly rows: readonly BilingualDiffRow[];
}

type BilingualDiffDisplayEntry = BilingualDiffDisplayRow | BilingualDiffCollapsedChunk;

interface SharedSecondarySummary {
  readonly shared: SecondaryText | null;
  readonly differingByKey: ReadonlyMap<string, SecondaryText>;
}

interface SpeakerSignalsInput {
  readonly speaker_name?: string | null;
  readonly override_speaker_name?: string | null;
  readonly title_speaker_name?: string | null;
}

export interface FormattedSpeakerSignals {
  readonly rolePrefix: string | null;
  readonly displayName: string;
  readonly title: string | null;
  readonly primary: string | null;
  readonly override: string | null;
}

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
const QUOTE_SENTENCE_STOP_RE = /[，。！？、；：…,.!?;:\n\r]/;
const WHITESPACE_CHAR_RE = /^\s$/;

const MAX_INLINE_CHARS = 600;
const MAX_INLINE_LINES = 8;

function normalizeSpans(spans: readonly HighlightSpan[], length: number): HighlightSpan[] {
  const clamped = spans
    .map((span) => ({
      start: Math.max(0, Math.min(length, span.start)),
      end: Math.max(0, Math.min(length, span.end)),
    }))
    .filter((span) => span.end > span.start)
    .toSorted((a, b) => a.start - b.start || a.end - b.end);

  const merged: HighlightSpan[] = [];
  for (const span of clamped) {
    const prev = merged.at(-1);
    if (prev && span.start <= prev.end) {
      prev.end = Math.max(prev.end, span.end);
    } else {
      merged.push({ start: span.start, end: span.end });
    }
  }
  return merged;
}

function sliceCodepoints(
  chars: readonly string[],
  start: number,
  end: number,
  highlights: readonly HighlightSpan[],
): HighlightSlice[] {
  const merged = normalizeSpans(highlights, chars.length);
  const slices: HighlightSlice[] = [];
  let cursor = start;

  for (const span of merged) {
    if (span.end <= start) continue;
    if (span.start >= end) break;
    const hlStart = Math.max(start, span.start);
    const hlEnd = Math.min(end, span.end);
    if (hlStart > cursor) {
      slices.push({ text: chars.slice(cursor, hlStart).join(""), highlighted: false });
    }
    if (hlEnd > hlStart) {
      slices.push({
        text: chars.slice(hlStart, hlEnd).join(""),
        highlighted: true,
        ...(hlStart > span.start ? { clipLeft: true } : {}),
        ...(hlEnd < span.end ? { clipRight: true } : {}),
      });
    }
    cursor = hlEnd;
  }

  if (cursor < end) {
    slices.push({ text: chars.slice(cursor, end).join(""), highlighted: false });
  }
  return slices;
}

function findTightQuoteRange(
  chars: readonly string[],
  offset: number,
): readonly [number, number] | null {
  const maxInner = 12;
  for (const [open, close] of INNER_QUOTE_PAIRS) {
    if (open === close) {
      let lineStart = offset;
      while (lineStart > 0 && chars[lineStart - 1] !== "\n") {
        lineStart -= 1;
      }
      let quotesBefore = 0;
      for (let k = lineStart; k < offset; k += 1) {
        if (chars[k] === open) {
          quotesBefore += 1;
        }
      }
      if (quotesBefore % 2 === 0 && chars[offset] !== open) {
        continue;
      }
    }
    let left = -1;
    const minLeft = Math.max(0, offset - maxInner);
    for (let i = Math.min(offset, chars.length - 1); i >= minLeft; i -= 1) {
      if (chars[i] === "\n") break;
      if (chars[i] === open) {
        left = i;
        break;
      }
      if (i < offset && chars[i] === close && open !== close) {
        break;
      }
    }
    if (left === -1) continue;
    let right = -1;
    const maxRight = Math.min(chars.length - 1, left + maxInner + 1);
    for (let j = Math.max(offset, left + 1); j <= maxRight; j += 1) {
      if (chars[j] === "\n") break;
      if (chars[j] === close) {
        right = j;
        break;
      }
      if (chars[j] === open && open !== close) {
        break;
      }
    }
    if (right > left + 1 && offset > left && offset <= right) {
      const inner = chars.slice(left + 1, right).join("");
      if (!QUOTE_SENTENCE_STOP_RE.test(inner)) {
        return [left + 1, right];
      }
    }
  }
  return null;
}

function isAsciiWordChar(ch: string | undefined): boolean {
  return ch !== undefined && ASCII_WORD_RE.test(ch);
}

function trimRubyTextAndHighlights(
  text: string,
  spans: readonly HighlightSpan[],
): { readonly text: string; readonly slices: readonly HighlightSlice[] } | null {
  const chars = Array.from(text);
  let trimStart = 0;
  while (trimStart < chars.length && WHITESPACE_CHAR_RE.test(chars[trimStart] ?? "")) {
    trimStart += 1;
  }
  let trimEnd = chars.length;
  while (trimEnd > trimStart && WHITESPACE_CHAR_RE.test(chars[trimEnd - 1] ?? "")) {
    trimEnd -= 1;
  }
  if (trimStart >= trimEnd) {
    return null;
  }
  const trimmedChars = chars.slice(trimStart, trimEnd);
  const shiftedSpans: HighlightSpan[] = [];
  for (const span of spans) {
    const start = Math.max(0, span.start - trimStart);
    const end = Math.min(trimmedChars.length, span.end - trimStart);
    if (end > start) {
      shiftedSpans.push({ start, end });
    }
  }
  return {
    text: trimmedChars.join(""),
    slices: sliceCodepoints(trimmedChars, 0, trimmedChars.length, shiftedSpans),
  };
}

function extractRubyAnchorLabel(chars: readonly string[], ruby: RubyAnnotation): string | null {
  if (chars.length === 0) {
    return null;
  }
  const offset = Math.max(0, Math.min(chars.length, ruby.offset));
  const quoted = findTightQuoteRange(chars, offset);
  if (quoted !== null && quoted[1] > quoted[0]) {
    return chars.slice(quoted[0], quoted[1]).join("");
  }

  const probeIdx =
    ruby.kind === "S" && offset > 0 && !isAsciiWordChar(chars[offset])
      ? offset - 1
      : offset < chars.length && isAsciiWordChar(chars[offset])
        ? offset
        : offset > 0 && isAsciiWordChar(chars[offset - 1])
          ? offset - 1
          : Math.min(chars.length - 1, offset);

  if (isAsciiWordChar(chars[probeIdx])) {
    let left = probeIdx;
    while (left > 0 && isAsciiWordChar(chars[left - 1])) {
      left -= 1;
    }
    let right = probeIdx + 1;
    while (right < chars.length && isAsciiWordChar(chars[right])) {
      right += 1;
    }
    return chars.slice(left, right).join("");
  }

  if (ruby.kind === "S" && offset > 0) {
    const center = offset - 1;
    let start = center;
    let end = center + 1;
    if (start > 0 && !CJK_STOP_RE.test(chars[start - 1] ?? "")) {
      start -= 1;
    }
    if (end < chars.length && !CJK_STOP_RE.test(chars[end] ?? "")) {
      end += 1;
    }
    return chars.slice(start, end).join("");
  }

  let start = offset;
  let end = offset;
  if (start > 0 && !CJK_STOP_RE.test(chars[start - 1] ?? "")) {
    start -= 1;
  }
  if (end < chars.length && !CJK_STOP_RE.test(chars[end] ?? "")) {
    end += 1;
  }
  if (end <= start) {
    const clamped = Math.min(chars.length - 1, offset);
    return chars[clamped] ?? null;
  }
  return chars.slice(start, end).join("");
}

export function buildAnnotatedRuns(
  text: string,
  rubies: readonly RubyAnnotation[],
  textHighlights: readonly HighlightSpan[] = [],
  rubyHighlights: readonly RubyHighlight[] = [],
): AnnotatedRun[] {
  const chars = Array.from(text);
  if (chars.length === 0) {
    return [];
  }
  if (rubies.length === 0) {
    return [{ kind: "text", slices: sliceCodepoints(chars, 0, chars.length, textHighlights) }];
  }

  const rubyHighlightMap = new Map<number, readonly HighlightSpan[]>();
  for (const rh of rubyHighlights) {
    rubyHighlightMap.set(rh.ruby_index, rh.spans);
  }

  const indexedRubies = rubies
    .map((ruby, index) => ({ ruby, index }))
    .toSorted((a, b) => a.ruby.offset - b.ruby.offset || a.index - b.index);

  const positioned: Array<{
    anchorMode: "single" | "boundary";
    coreStart: number;
    coreEnd: number;
    rubyText: string;
    rubySlices: readonly HighlightSlice[];
  }> = [];

  let coreCursor = 0;
  for (const item of indexedRubies) {
    const trimmed = trimRubyTextAndHighlights(
      item.ruby.text,
      rubyHighlightMap.get(item.index) ?? [],
    );
    if (trimmed === null) {
      continue;
    }
    const clampedOffset = Math.max(0, Math.min(chars.length, item.ruby.offset));
    if (item.ruby.kind === "S" && clampedOffset > 0 && clampedOffset - 1 >= coreCursor) {
      const anchorIdx = clampedOffset - 1;
      positioned.push({
        anchorMode: "single",
        coreStart: anchorIdx,
        coreEnd: anchorIdx + 1,
        rubyText: trimmed.text,
        rubySlices: trimmed.slices,
      });
      coreCursor = anchorIdx + 1;
    } else {
      const boundary = Math.max(coreCursor, clampedOffset);
      positioned.push({
        anchorMode: "boundary",
        coreStart: boundary,
        coreEnd: boundary,
        rubyText: trimmed.text,
        rubySlices: trimmed.slices,
      });
      coreCursor = boundary;
    }
  }

  if (positioned.length === 0) {
    return [{ kind: "text", slices: sliceCodepoints(chars, 0, chars.length, textHighlights) }];
  }

  const runs: AnnotatedRun[] = [];
  let pos = 0;

  for (let i = 0; i < positioned.length; i += 1) {
    const curr = positioned[i]!;
    const nextCoreStart = positioned[i + 1]?.coreStart ?? chars.length;

    let wrapStart = curr.coreStart;
    let wrapEnd = curr.coreEnd;

    if (curr.anchorMode === "single") {
      if (isAsciiWordChar(chars[curr.coreStart])) {
        while (wrapStart > pos && isAsciiWordChar(chars[wrapStart - 1])) {
          wrapStart -= 1;
        }
        while (wrapEnd < nextCoreStart && isAsciiWordChar(chars[wrapEnd])) {
          wrapEnd += 1;
        }
      } else if (!CJK_STOP_RE.test(chars[curr.coreStart] ?? "")) {
        if (wrapStart > pos && !CJK_STOP_RE.test(chars[wrapStart - 1] ?? "")) {
          wrapStart -= 1;
        }
        if (wrapEnd < nextCoreStart && !CJK_STOP_RE.test(chars[wrapEnd] ?? "")) {
          wrapEnd += 1;
        }
      }
    } else {
      const prevAscii = wrapStart > pos && isAsciiWordChar(chars[wrapStart - 1]);
      const nextAscii = wrapEnd < nextCoreStart && isAsciiWordChar(chars[wrapEnd]);
      if (prevAscii || nextAscii) {
        if (prevAscii) {
          while (wrapStart > pos && isAsciiWordChar(chars[wrapStart - 1])) {
            wrapStart -= 1;
          }
        }
        if (nextAscii) {
          while (wrapEnd < nextCoreStart && isAsciiWordChar(chars[wrapEnd])) {
            wrapEnd += 1;
          }
        }
      } else {
        if (wrapStart > pos && !CJK_STOP_RE.test(chars[wrapStart - 1] ?? "")) {
          wrapStart -= 1;
        }
        if (wrapEnd < nextCoreStart && !CJK_STOP_RE.test(chars[wrapEnd] ?? "")) {
          wrapEnd += 1;
        }
        if (wrapStart === curr.coreStart && wrapEnd === curr.coreEnd) {
          if (wrapStart > pos && chars[wrapStart - 1] !== "\n") {
            wrapStart -= 1;
          } else if (wrapEnd < nextCoreStart && chars[wrapEnd] !== "\n") {
            wrapEnd += 1;
          }
        }
      }
    }

    if (wrapStart > pos) {
      runs.push({
        kind: "text",
        slices: sliceCodepoints(chars, pos, wrapStart, textHighlights),
      });
    }

    runs.push({
      kind: "ruby",
      anchorMode: curr.anchorMode,
      rubyText: curr.rubyText,
      prefixSlices:
        wrapStart < curr.coreStart
          ? sliceCodepoints(chars, wrapStart, curr.coreStart, textHighlights)
          : [],
      baseSlices:
        curr.coreStart < curr.coreEnd
          ? sliceCodepoints(chars, curr.coreStart, curr.coreEnd, textHighlights)
          : [],
      suffixSlices:
        curr.coreEnd < wrapEnd ? sliceCodepoints(chars, curr.coreEnd, wrapEnd, textHighlights) : [],
      rubySlices: curr.rubySlices,
    });
    pos = wrapEnd;
  }

  if (pos < chars.length) {
    runs.push({
      kind: "text",
      slices: sliceCodepoints(chars, pos, chars.length, textHighlights),
    });
  }
  return runs;
}

interface LineRange {
  readonly lineIndex: number;
  readonly start: number;
  readonly end: number;
  readonly text: string;
}

function splitLineRanges(text: string): LineRange[] {
  const lines = text.split("\n");
  const out: LineRange[] = [];
  let offset = 0;
  for (let i = 0; i < lines.length; i += 1) {
    const lineText = lines[i]!;
    const len = Array.from(lineText).length;
    out.push({ lineIndex: i, start: offset, end: offset + len, text: lineText });
    offset += len + 1;
  }
  return out;
}

function projectSliceAnnotations(
  startOffset: number,
  endOffset: number,
  rubies: readonly RubyAnnotation[],
  highlights: readonly HighlightSpan[],
  rubyHighlights: readonly RubyHighlight[],
): {
  rubies: RubyAnnotation[];
  highlights: HighlightSpan[];
  rubyHighlights: RubyHighlight[];
} {
  const sliceLen = Math.max(0, endOffset - startOffset);
  const projectedHighlights: HighlightSpan[] = [];
  for (const span of highlights) {
    if (span.end <= startOffset || span.start >= endOffset) continue;
    projectedHighlights.push({
      start: Math.max(0, span.start - startOffset),
      end: Math.min(sliceLen, span.end - startOffset),
    });
  }

  const rubyIndexMap = new Map<number, number>();
  const projectedRubies: RubyAnnotation[] = [];
  for (let i = 0; i < rubies.length; i += 1) {
    const ruby = rubies[i]!;
    const includeEnd = ruby.kind === "S" && ruby.offset > startOffset && ruby.offset === endOffset;
    if (ruby.offset < startOffset || (ruby.offset >= endOffset && !includeEnd)) continue;
    rubyIndexMap.set(i, projectedRubies.length);
    projectedRubies.push({
      offset: ruby.offset - startOffset,
      text: ruby.text,
      kind: ruby.kind,
    });
  }

  const projectedRubyHighlights: RubyHighlight[] = [];
  for (const rh of rubyHighlights) {
    const mapped = rubyIndexMap.get(rh.ruby_index);
    if (mapped !== undefined) {
      projectedRubyHighlights.push({ ruby_index: mapped, spans: rh.spans });
    }
  }

  return {
    rubies: projectedRubies,
    highlights: projectedHighlights,
    rubyHighlights: projectedRubyHighlights,
  };
}

export function buildExcerptWindow(
  text: string,
  rubies: readonly RubyAnnotation[],
  highlights: readonly HighlightSpan[] = [],
  rubyHighlights: readonly RubyHighlight[] = [],
): ExcerptWindow {
  const chars = Array.from(text);
  const lineRanges = splitLineRanges(text);
  const fullCharCount = chars.length;
  const fullLineCount = lineRanges.length;

  if (fullCharCount <= MAX_INLINE_CHARS && fullLineCount <= MAX_INLINE_LINES) {
    return {
      mode: "full",
      isCollapsible: false,
      fullLineCount,
      fullCharCount,
      startLine: 0,
      endLine: fullLineCount,
      clippedBefore: 0,
      clippedAfter: 0,
      excerptText: text,
      excerptRubies: rubies,
      excerptHighlights: highlights,
      excerptRubyHighlights: rubyHighlights,
    };
  }

  let anchorOffset: number | null = null;
  if (highlights.length > 0) {
    anchorOffset = Math.min(...highlights.map((s) => s.start));
  } else if (rubyHighlights.length > 0) {
    const offsets = rubyHighlights
      .map((rh) => rubies[rh.ruby_index]?.offset)
      .filter((off): off is number => off !== undefined);
    if (offsets.length > 0) {
      anchorOffset = Math.min(...offsets);
    }
  }

  if (fullLineCount === 1) {
    const windowSize = 480;
    const rawStart =
      anchorOffset === null
        ? 0
        : Math.max(0, Math.min(fullCharCount - windowSize, anchorOffset - 120));
    const rawEnd = Math.min(fullCharCount, rawStart + windowSize);
    const projected = projectSliceAnnotations(rawStart, rawEnd, rubies, highlights, rubyHighlights);
    const prefix = rawStart > 0 ? "…" : "";
    const suffix = rawEnd < fullCharCount ? "…" : "";
    const shift = prefix.length;
    return {
      mode: "chars",
      isCollapsible: true,
      fullLineCount,
      fullCharCount,
      startLine: 0,
      endLine: 1,
      clippedBefore: rawStart > 0 ? 1 : 0,
      clippedAfter: rawEnd < fullCharCount ? 1 : 0,
      excerptText: `${prefix}${chars.slice(rawStart, rawEnd).join("")}${suffix}`,
      excerptRubies: projected.rubies.map((r) => ({ ...r, offset: r.offset + shift })),
      excerptHighlights: projected.highlights.map((h) => ({
        start: h.start + shift,
        end: h.end + shift,
      })),
      excerptRubyHighlights: projected.rubyHighlights,
    };
  }

  let anchorLine = 0;
  if (anchorOffset !== null) {
    const found = lineRanges.findIndex((lr) => anchorOffset >= lr.start && anchorOffset <= lr.end);
    if (found !== -1) {
      anchorLine = found;
    }
  }

  const startLine = Math.max(0, anchorLine - 1);
  let endLine = Math.min(fullLineCount, startLine + 1);
  let accChars = lineRanges[startLine]!.end - lineRanges[startLine]!.start;
  while (endLine < fullLineCount && endLine - startLine < 6 && accChars < 500) {
    accChars += lineRanges[endLine]!.end - lineRanges[endLine]!.start + 1;
    endLine += 1;
  }

  const sliceStart = lineRanges[startLine]!.start;
  const sliceEnd = lineRanges[endLine - 1]!.end;
  if (startLine === 0 && endLine === fullLineCount) {
    const windowSize = 480;
    const rawStart =
      anchorOffset === null
        ? 0
        : Math.max(0, Math.min(fullCharCount - windowSize, anchorOffset - 120));
    const rawEnd = Math.min(fullCharCount, rawStart + windowSize);
    const projected = projectSliceAnnotations(rawStart, rawEnd, rubies, highlights, rubyHighlights);
    const prefix = rawStart > 0 ? "…" : "";
    const suffix = rawEnd < fullCharCount ? "…" : "";
    const shift = prefix.length;
    return {
      mode: "chars",
      isCollapsible: true,
      fullLineCount,
      fullCharCount,
      startLine: 0,
      endLine: fullLineCount,
      clippedBefore: rawStart > 0 ? 1 : 0,
      clippedAfter: rawEnd < fullCharCount ? 1 : 0,
      excerptText: `${prefix}${chars.slice(rawStart, rawEnd).join("")}${suffix}`,
      excerptRubies: projected.rubies.map((r) => ({ ...r, offset: r.offset + shift })),
      excerptHighlights: projected.highlights.map((h) => ({
        start: h.start + shift,
        end: h.end + shift,
      })),
      excerptRubyHighlights: projected.rubyHighlights,
    };
  }
  const excerptText = lineRanges
    .slice(startLine, endLine)
    .map((lr) => lr.text)
    .join("\n");
  const projected = projectSliceAnnotations(
    sliceStart,
    sliceEnd,
    rubies,
    highlights,
    rubyHighlights,
  );

  return {
    mode: "lines",
    isCollapsible: true,
    fullLineCount,
    fullCharCount,
    startLine,
    endLine,
    clippedBefore: startLine,
    clippedAfter: fullLineCount - endLine,
    excerptText,
    excerptRubies: projected.rubies,
    excerptHighlights: projected.highlights,
    excerptRubyHighlights: projected.rubyHighlights,
  };
}

export function buildMatchedLineExcerpt(
  text: string,
  rubies: readonly RubyAnnotation[],
  startLine: number,
  endLine: number,
): ExcerptWindow {
  const lineRanges = splitLineRanges(text);
  const fullLineCount = lineRanges.length;
  const fullCharCount = Array.from(text).length;
  const safeStart = Math.max(0, Math.min(fullLineCount - 1, startLine));
  const safeEnd = Math.max(safeStart + 1, Math.min(fullLineCount, endLine));
  const sliceStart = lineRanges[safeStart]!.start;
  const sliceEnd = lineRanges[safeEnd - 1]!.end;
  const projected = projectSliceAnnotations(sliceStart, sliceEnd, rubies, [], []);
  return {
    mode: "lines",
    isCollapsible: true,
    fullLineCount,
    fullCharCount,
    startLine: safeStart,
    endLine: safeEnd,
    clippedBefore: safeStart,
    clippedAfter: fullLineCount - safeEnd,
    excerptText: lineRanges
      .slice(safeStart, safeEnd)
      .map((lr) => lr.text)
      .join("\n"),
    excerptRubies: projected.rubies,
    excerptHighlights: [],
    excerptRubyHighlights: [],
  };
}

interface PositionedLineRuby {
  readonly ruby: RubyAnnotation;
  readonly spans: readonly HighlightSpan[];
}

function collectLineRubies(
  rubies: readonly RubyAnnotation[],
  rubyHighlights: readonly RubyHighlight[] = [],
): PositionedLineRuby[] {
  if (rubies.length === 0) {
    return [];
  }
  const rubyHighlightMap = new Map<number, readonly HighlightSpan[]>();
  for (const rh of rubyHighlights) {
    rubyHighlightMap.set(rh.ruby_index, rh.spans);
  }
  return rubies
    .map((ruby, index) => ({ ruby, index }))
    .toSorted((a, b) => a.ruby.offset - b.ruby.offset || a.index - b.index)
    .map((item) => ({
      ruby: item.ruby,
      spans: rubyHighlightMap.get(item.index) ?? [],
    }));
}

function projectHighlightSpans(
  startOffset: number,
  endOffset: number,
  highlights: readonly HighlightSpan[],
): HighlightSpan[] {
  if (highlights.length === 0 || endOffset <= startOffset) {
    return [];
  }
  const sliceLen = endOffset - startOffset;
  const out: HighlightSpan[] = [];
  for (const span of highlights) {
    if (span.end <= startOffset || span.start >= endOffset) continue;
    out.push({
      start: Math.max(0, span.start - startOffset),
      end: Math.min(sliceLen, span.end - startOffset),
    });
  }
  return out;
}

function wrapPlainReplaceBlock(
  block: DiffReplaceBlock,
  oldLineStart: number,
  oldHighlights: readonly HighlightSpan[],
): { block: AnnotatedDiffReplaceBlock; oldLineEnd: number } {
  let oldCursor = oldLineStart;
  const segments: AnnotatedReplaceSegment[] = block.segments.map((segment) => {
    if (segment.op === "delete") {
      const segLen = Array.from(segment.text).length;
      const segHighlights = projectHighlightSpans(oldCursor, oldCursor + segLen, oldHighlights);
      oldCursor += segLen;
      return { op: "delete", text: segment.text, highlights: segHighlights };
    }
    if (segment.op === "equal") {
      oldCursor += Array.from(segment.text).length;
    }
    return {
      op: segment.op,
      text: segment.text,
      rubies: [],
      highlights: [],
      rubyHighlights: [],
    };
  });
  return {
    block: { kind: "replace", segments },
    oldLineEnd: oldCursor,
  };
}

function annotateReplaceBlock(
  block: DiffReplaceBlock,
  lineRange: LineRange | undefined,
  rubies: readonly RubyAnnotation[],
  highlights: readonly HighlightSpan[],
  rubyHighlights: readonly RubyHighlight[],
  oldLineStart: number,
  oldHighlights: readonly HighlightSpan[],
): { block: AnnotatedDiffReplaceBlock; oldLineEnd: number } {
  if (lineRange === undefined) {
    return wrapPlainReplaceBlock(block, oldLineStart, oldHighlights);
  }
  const reconstructed = block.segments
    .filter((segment) => segment.op !== "delete")
    .map((segment) => segment.text)
    .join("");
  if (reconstructed !== lineRange.text) {
    return wrapPlainReplaceBlock(block, oldLineStart, oldHighlights);
  }

  const lineProj = projectSliceAnnotations(
    lineRange.start,
    lineRange.end,
    rubies,
    highlights,
    rubyHighlights,
  );
  const lineRubies = collectLineRubies(lineProj.rubies, lineProj.rubyHighlights);

  let segCursor = 0;
  let oldCursor = oldLineStart;
  const annotatedSegments: AnnotatedReplaceSegment[] = [];
  for (const segment of block.segments) {
    const segChars = Array.from(segment.text);
    if (segment.op === "delete") {
      const segHighlights = projectHighlightSpans(
        oldCursor,
        oldCursor + segChars.length,
        oldHighlights,
      );
      oldCursor += segChars.length;
      annotatedSegments.push({ op: "delete", text: segment.text, highlights: segHighlights });
      continue;
    }

    if (segment.op === "equal") {
      oldCursor += segChars.length;
    }

    const segStart = segCursor;
    const segEnd = segStart + segChars.length;
    segCursor = segEnd;

    const segHighlights = projectHighlightSpans(segStart, segEnd, lineProj.highlights);

    const segRubies: RubyAnnotation[] = [];
    const segRubyHighlights: RubyHighlight[] = [];
    for (const item of lineRubies) {
      const off = item.ruby.offset;
      const owned =
        item.ruby.kind === "S" && off > 0
          ? off > segStart && off <= segEnd
          : off >= segStart && off < segEnd;
      if (!owned) {
        continue;
      }
      const nextIndex = segRubies.length;
      segRubies.push({
        offset: off - segStart,
        text: item.ruby.text,
        kind: item.ruby.kind,
      });
      if (item.spans.length > 0) {
        segRubyHighlights.push({ ruby_index: nextIndex, spans: [...item.spans] });
      }
    }

    annotatedSegments.push({
      op: segment.op,
      text: segment.text,
      rubies: segRubies,
      highlights: segHighlights,
      rubyHighlights: segRubyHighlights,
    });
  }

  return {
    block: { kind: "replace", segments: annotatedSegments },
    oldLineEnd: oldCursor,
  };
}

export function annotateDiffBlocks(
  blocks: readonly DiffBlock[],
  text?: string,
  rubies: readonly RubyAnnotation[] = [],
  highlights: readonly HighlightSpan[] = [],
  rubyHighlights: readonly RubyHighlight[] = [],
  oldHighlights: readonly HighlightSpan[] = [],
): AnnotatedDiffBlock[] {
  const lineRanges = text !== undefined ? splitLineRanges(text) : null;
  let lineCursor = 0;
  let oldOffset = 0;
  const out: AnnotatedDiffBlock[] = [];

  for (const block of blocks) {
    if (block.kind === "delete") {
      const len = Array.from(block.text).length;
      const delHighlights = projectHighlightSpans(oldOffset, oldOffset + len, oldHighlights);
      oldOffset += len + 1;
      out.push({ kind: "delete", text: block.text, highlights: delHighlights });
      continue;
    }

    const lineRange = lineRanges !== null ? lineRanges[lineCursor] : undefined;
    lineCursor += 1;

    if (block.kind === "replace") {
      const result = annotateReplaceBlock(
        block,
        lineRange,
        rubies,
        highlights,
        rubyHighlights,
        oldOffset,
        oldHighlights,
      );
      oldOffset = result.oldLineEnd + 1;
      out.push(result.block);
      continue;
    }

    if (block.kind === "equal") {
      oldOffset += Array.from(block.text).length + 1;
    }

    if (lineRange !== undefined && lineRange.text === block.text) {
      const projected = projectSliceAnnotations(
        lineRange.start,
        lineRange.end,
        rubies,
        highlights,
        rubyHighlights,
      );
      out.push({
        kind: block.kind,
        text: block.text,
        rubies: projected.rubies,
        highlights: projected.highlights,
        rubyHighlights: projected.rubyHighlights,
      });
    } else {
      out.push({
        kind: block.kind,
        text: block.text,
        rubies: [],
        highlights: [],
        rubyHighlights: [],
      });
    }
  }

  return out;
}

function extractAnchoredTextsBySortedIndex(
  text: string | undefined,
  sortedRubies: readonly RubyAnnotation[],
): readonly (string | null)[] {
  if (text === undefined || sortedRubies.length === 0) {
    return sortedRubies.map(() => null);
  }
  const chars = Array.from(text);
  if (chars.length === 0) {
    return sortedRubies.map(() => null);
  }
  return sortedRubies.map((ruby) => extractRubyAnchorLabel(chars, ruby));
}

function computeLcsMatches(
  left: readonly string[],
  right: readonly string[],
): Array<readonly [number, number]> {
  const m = left.length;
  const n = right.length;
  const dp: number[][] = Array.from({ length: m + 1 }, () => Array<number>(n + 1).fill(0));
  for (let i = m - 1; i >= 0; i -= 1) {
    const row = dp[i]!;
    const nextRow = dp[i + 1]!;
    for (let j = n - 1; j >= 0; j -= 1) {
      if (left[i] === right[j]) {
        row[j] = nextRow[j + 1]! + 1;
      } else {
        row[j] = Math.max(nextRow[j]!, row[j + 1]!);
      }
    }
  }
  const matches: Array<readonly [number, number]> = [];
  let i = 0;
  let j = 0;
  while (i < m && j < n) {
    if (left[i] === right[j]) {
      matches.push([i, j]);
      i += 1;
      j += 1;
    } else if (dp[i + 1]![j]! >= dp[i]![j + 1]!) {
      i += 1;
    } else {
      j += 1;
    }
  }
  return matches;
}

export function buildRubyChanges(
  oldRubies: readonly RubyAnnotation[],
  newRubies: readonly RubyAnnotation[],
  options?: BuildRubyChangesOptions,
): RubyChangeEntry[] {
  if (oldRubies.length === 0 && newRubies.length === 0) {
    return [];
  }

  const sortedOld = oldRubies
    .map((ruby, index) => ({ ruby, index }))
    .toSorted((a, b) => a.ruby.offset - b.ruby.offset || a.index - b.index)
    .map((item) => item.ruby);
  const sortedNew = newRubies
    .map((ruby, index) => ({ ruby, index }))
    .toSorted((a, b) => a.ruby.offset - b.ruby.offset || a.index - b.index)
    .map((item) => item.ruby);

  const oldTexts = sortedOld.map((r) => r.text);
  const newTexts = sortedNew.map((r) => r.text);
  const matches = computeLcsMatches(oldTexts, newTexts);
  const sentinels: Array<readonly [number, number]> = [
    ...matches,
    [oldTexts.length, newTexts.length],
  ];

  const changes: RubyChangeEntry[] = [];
  let prevOld = 0;
  let prevNew = 0;
  for (const [matchOld, matchNew] of sentinels) {
    const removed = oldTexts.slice(prevOld, matchOld);
    const added = newTexts.slice(prevNew, matchNew);
    if (removed.length === 0 && added.length > 0) {
      for (const text of added) {
        changes.push({ kind: "added", text });
      }
    } else if (added.length === 0 && removed.length > 0) {
      for (const text of removed) {
        changes.push({ kind: "deleted", text });
      }
    } else if (removed.length > 0 && added.length > 0) {
      if (removed.length === 1 || added.length === 1) {
        changes.push({ kind: "modified", oldTexts: removed, newTexts: added });
      } else {
        const pairCount = Math.min(removed.length, added.length);
        for (let k = 0; k < pairCount; k += 1) {
          changes.push({ kind: "modified", oldTexts: [removed[k]!], newTexts: [added[k]!] });
        }
        for (let k = pairCount; k < removed.length; k += 1) {
          changes.push({ kind: "deleted", text: removed[k]! });
        }
        for (let k = pairCount; k < added.length; k += 1) {
          changes.push({ kind: "added", text: added[k]! });
        }
      }
    }
    prevOld = matchOld + 1;
    prevNew = matchNew + 1;
  }

  if (changes.length > 0) {
    return changes;
  }

  const baseTextChanged =
    options?.baseTextChanged ??
    (options?.oldText !== undefined &&
      options?.newText !== undefined &&
      options.oldText !== options.newText);
  if (baseTextChanged || sortedOld.length !== sortedNew.length) {
    return [];
  }

  const effectiveOldText = options?.oldText ?? options?.newText;
  const oldAnchors = extractAnchoredTextsBySortedIndex(effectiveOldText, sortedOld);
  const newAnchors = extractAnchoredTextsBySortedIndex(options?.newText, sortedNew);

  for (let i = 0; i < sortedOld.length; i += 1) {
    const prev = sortedOld[i]!;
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
  }
  return changes;
}

function isDiffBlockAnchor(block: AnyDiffBlock): boolean {
  if (block.kind !== "equal") {
    return true;
  }
  return (
    ("highlights" in block && block.highlights.length > 0) ||
    ("rubyHighlights" in block && block.rubyHighlights.length > 0)
  );
}

export function collapseDiffBlocks<T extends AnyDiffBlock>(
  blocks: readonly T[],
  contextLines = 2,
): DiffDisplayEntry<T>[] {
  if (blocks.length <= contextLines * 2 + 3 || !blocks.some((block) => isDiffBlockAnchor(block))) {
    return blocks.map((block, index) => ({ kind: "block", index, block }));
  }

  const entries: DiffDisplayEntry<T>[] = [];
  let i = 0;
  while (i < blocks.length) {
    if (isDiffBlockAnchor(blocks[i]!)) {
      entries.push({ kind: "block", index: i, block: blocks[i]! });
      i += 1;
      continue;
    }
    const runStart = i;
    while (i < blocks.length && !isDiffBlockAnchor(blocks[i]!)) {
      i += 1;
    }
    const runEnd = i;
    const isLeading = runStart === 0;
    const isTrailing = runEnd === blocks.length;
    const keepStart = isLeading ? 0 : contextLines;
    const keepEnd = isTrailing ? 0 : contextLines;
    const collapsibleCount = runEnd - runStart - keepStart - keepEnd;

    if (collapsibleCount <= 2) {
      for (let j = runStart; j < runEnd; j += 1) {
        entries.push({ kind: "block", index: j, block: blocks[j]! });
      }
      continue;
    }

    for (let j = runStart; j < runStart + keepStart; j += 1) {
      entries.push({ kind: "block", index: j, block: blocks[j]! });
    }
    const midStart = runStart + keepStart;
    const midEnd = runEnd - keepEnd;
    entries.push({
      kind: "collapsed",
      id: `diff-collapse-${midStart}-${midEnd}`,
      startIndex: midStart,
      count: midEnd - midStart,
      blocks: blocks.slice(midStart, midEnd) as Extract<T, { readonly kind: "equal" }>[],
    });
    for (let j = midEnd; j < runEnd; j += 1) {
      entries.push({ kind: "block", index: j, block: blocks[j]! });
    }
  }
  return entries;
}

function splitBySeparator(
  text: string,
  separator: "\n" | "\n\n",
): Array<{ text: string; start: number; end: number }> {
  const parts = text.split(separator);
  const sepLen = separator.length;
  const out: Array<{ text: string; start: number; end: number }> = [];
  let offset = 0;
  for (const part of parts) {
    const len = Array.from(part).length;
    out.push({ text: part, start: offset, end: offset + len });
    offset += len + sepLen;
  }
  return out;
}

export function buildBilingualAlignment(
  primaryText: string,
  primaryRubies: readonly RubyAnnotation[],
  primaryHighlights: readonly HighlightSpan[],
  primaryRubyHighlights: readonly RubyHighlight[],
  secondaryText: string,
  secondaryRubies: readonly RubyAnnotation[],
): BilingualAlignment {
  for (const separator of ["\n", "\n\n"] as const) {
    const primaryParts = splitBySeparator(primaryText, separator);
    const secondaryParts = splitBySeparator(secondaryText, separator);
    if (primaryParts.length > 1 && primaryParts.length === secondaryParts.length) {
      const rows: BilingualRow[] = primaryParts.map((pPart, index) => {
        const sPart = secondaryParts[index]!;
        const pProj = projectSliceAnnotations(
          pPart.start,
          pPart.end,
          primaryRubies,
          primaryHighlights,
          primaryRubyHighlights,
        );
        const sProj = projectSliceAnnotations(sPart.start, sPart.end, secondaryRubies, [], []);
        return {
          index,
          primaryText: pPart.text,
          primaryRubies: pProj.rubies,
          primaryHighlights: pProj.highlights,
          primaryRubyHighlights: pProj.rubyHighlights,
          secondaryText: sPart.text,
          secondaryRubies: sProj.rubies,
        };
      });
      return { aligned: true, separator, rows };
    }
  }
  return { aligned: false, separator: null, rows: [] };
}

function groupDiffBlocksToCells(blocks: readonly AnnotatedDiffBlock[]): BilingualDiffCell[] {
  const slots: Array<AnnotatedDiffBlock[]> = [];
  let pendingDeletes: AnnotatedDiffDeleteBlock[] = [];
  for (const block of blocks) {
    if (block.kind === "delete") {
      pendingDeletes.push(block);
      continue;
    }
    slots.push([...pendingDeletes, block]);
    pendingDeletes = [];
  }
  if (pendingDeletes.length > 0) {
    const last = slots.at(-1);
    if (last === undefined) {
      return [];
    }
    last.push(...pendingDeletes);
  }
  return slots.map((slotBlocks) => {
    const changed = slotBlocks.some((b) => b.kind !== "equal");
    const first = slotBlocks[0];
    const isBlank =
      slotBlocks.length === 1 &&
      first !== undefined &&
      first.kind === "equal" &&
      first.text.length === 0;
    return {
      kind: "diff",
      blocks: slotBlocks,
      changed,
      isBlank,
    };
  });
}

function splitPlainTextToCells(
  text: string,
  rubies: readonly RubyAnnotation[],
  highlights: readonly HighlightSpan[] = [],
  rubyHighlights: readonly RubyHighlight[] = [],
): BilingualDiffCell[] {
  const parts = splitBySeparator(text, "\n");
  return parts.map((part) => {
    const projected = projectSliceAnnotations(
      part.start,
      part.end,
      rubies,
      highlights,
      rubyHighlights,
    );
    return {
      kind: "plain",
      text: part.text,
      rubies: projected.rubies,
      highlights: projected.highlights,
      rubyHighlights: projected.rubyHighlights,
      changed: false,
      isBlank: part.text.length === 0,
    };
  });
}

export function buildBilingualDiffAlignment(
  primaryBlocks: readonly DiffBlock[],
  secondaryText: string,
  secondaryRubies: readonly RubyAnnotation[],
  secondaryBlocks: readonly DiffBlock[] = [],
  primaryOptions?: PrimaryDiffAnnotationOptions,
): BilingualDiffAlignment {
  let primaryCells: BilingualDiffCell[];
  if (primaryBlocks.length > 0) {
    const annotatedPrimary = annotateDiffBlocks(
      primaryBlocks,
      primaryOptions?.text,
      primaryOptions?.rubies ?? [],
      primaryOptions?.highlights ?? [],
      primaryOptions?.rubyHighlights ?? [],
      primaryOptions?.oldHighlights ?? [],
    );
    primaryCells = groupDiffBlocksToCells(annotatedPrimary);
  } else if (primaryOptions?.text !== undefined && secondaryBlocks.length > 0) {
    primaryCells = splitPlainTextToCells(
      primaryOptions.text,
      primaryOptions.rubies ?? [],
      primaryOptions.highlights ?? [],
      primaryOptions.rubyHighlights ?? [],
    );
  } else {
    primaryCells = [];
  }

  if (primaryCells.length <= 1) {
    return { aligned: false, rows: [] };
  }

  let secondaryCells: BilingualDiffCell[];
  if (secondaryBlocks.length > 0) {
    const annotatedSecondary = annotateDiffBlocks(
      secondaryBlocks,
      secondaryText,
      secondaryRubies,
      [],
      [],
      primaryOptions?.secondaryOldHighlights ?? [],
    );
    secondaryCells = groupDiffBlocksToCells(annotatedSecondary);
  } else {
    secondaryCells = splitPlainTextToCells(secondaryText, secondaryRubies);
  }

  if (primaryCells.length !== secondaryCells.length) {
    return { aligned: false, rows: [] };
  }

  const rows: BilingualDiffRow[] = primaryCells.map((primary, index) => {
    const secondary = secondaryCells[index]!;
    return {
      index,
      primary,
      secondary,
      changed: primary.changed || secondary.changed,
      isBlank: primary.isBlank && secondary.isBlank,
    };
  });
  return { aligned: true, rows };
}

function isBilingualDiffCellHighlighted(cell: BilingualDiffCell): boolean {
  if (cell.kind === "plain") {
    return cell.highlights.length > 0 || cell.rubyHighlights.length > 0;
  }
  return cell.blocks.some(
    (block) =>
      block.kind === "equal" && (block.highlights.length > 0 || block.rubyHighlights.length > 0),
  );
}

function isBilingualDiffRowAnchor(row: BilingualDiffRow): boolean {
  return (
    row.changed ||
    isBilingualDiffCellHighlighted(row.primary) ||
    isBilingualDiffCellHighlighted(row.secondary)
  );
}

export function collapseBilingualDiffRows(
  rows: readonly BilingualDiffRow[],
  contextLines = 2,
): BilingualDiffDisplayEntry[] {
  if (rows.length <= contextLines * 2 + 3 || !rows.some((row) => isBilingualDiffRowAnchor(row))) {
    return rows.map((row) => ({ kind: "row", row }));
  }

  const entries: BilingualDiffDisplayEntry[] = [];
  let i = 0;
  while (i < rows.length) {
    if (isBilingualDiffRowAnchor(rows[i]!)) {
      entries.push({ kind: "row", row: rows[i]! });
      i += 1;
      continue;
    }
    const runStart = i;
    while (i < rows.length && !isBilingualDiffRowAnchor(rows[i]!)) {
      i += 1;
    }
    const runEnd = i;
    const isLeading = runStart === 0;
    const isTrailing = runEnd === rows.length;
    const keepStart = isLeading ? 0 : contextLines;
    const keepEnd = isTrailing ? 0 : contextLines;
    const collapsibleCount = runEnd - runStart - keepStart - keepEnd;

    if (collapsibleCount <= 2) {
      for (let j = runStart; j < runEnd; j += 1) {
        entries.push({ kind: "row", row: rows[j]! });
      }
      continue;
    }

    for (let j = runStart; j < runStart + keepStart; j += 1) {
      entries.push({ kind: "row", row: rows[j]! });
    }
    const midStart = runStart + keepStart;
    const midEnd = runEnd - keepEnd;
    entries.push({
      kind: "collapsed",
      id: `bilingual-diff-collapse-${midStart}-${midEnd}`,
      startIndex: midStart,
      count: midEnd - midStart,
      rows: rows.slice(midStart, midEnd),
    });
    for (let j = midEnd; j < runEnd; j += 1) {
      entries.push({ kind: "row", row: rows[j]! });
    }
  }
  return entries;
}

function isSameSecondary(a: SecondaryText, b: SecondaryText): boolean {
  if (a.doc_id !== b.doc_id) {
    return false;
  }
  const aChange = a.change ?? null;
  const bChange = b.change ?? null;
  if (aChange === null && bChange === null) {
    return true;
  }
  if (aChange === null || bChange === null || aChange.kind !== bChange.kind) {
    return false;
  }
  if (aChange.kind === "modified" && bChange.kind === "modified") {
    return aChange.old_doc_id === bChange.old_doc_id;
  }
  return true;
}

export function collectSharedSecondary(keys: readonly HydratedKey[]): SharedSecondarySummary {
  const withSecondary = keys.filter(
    (k): k is HydratedKey & { secondary: SecondaryText } =>
      k.secondary !== undefined && k.secondary !== null,
  );
  if (withSecondary.length === 0) {
    return { shared: null, differingByKey: new Map() };
  }
  const primary = withSecondary[0]!.secondary;
  const differing = new Map<string, SecondaryText>();
  for (const key of withSecondary.slice(1)) {
    if (!isSameSecondary(key.secondary, primary)) {
      differing.set(key.text_key, key.secondary);
    }
  }
  return { shared: primary, differingByKey: differing };
}

function normalizeSpeakerSignal(value: string | null | undefined): string | null {
  if (typeof value !== "string") {
    return null;
  }
  const trimmed = value.trim();
  return trimmed.length > 0 ? trimmed : null;
}

export function formatDialogueSpeaker(input: SpeakerSignalsInput): FormattedSpeakerSignals | null {
  const primary = normalizeSpeakerSignal(input.speaker_name);
  const rawOverride = normalizeSpeakerSignal(input.override_speaker_name);
  const rawTitle = normalizeSpeakerSignal(input.title_speaker_name);
  const effectiveOverride = rawOverride !== null && rawOverride !== primary ? rawOverride : null;
  const effectiveTitle =
    rawTitle !== null && rawTitle !== primary && rawTitle !== effectiveOverride ? rawTitle : null;

  if (effectiveOverride !== null) {
    return {
      rolePrefix: primary,
      displayName: effectiveOverride,
      title: effectiveTitle,
      primary,
      override: effectiveOverride,
    };
  }
  if (primary !== null) {
    return {
      rolePrefix: null,
      displayName: primary,
      title: effectiveTitle,
      primary,
      override: null,
    };
  }
  if (rawTitle !== null) {
    return {
      rolePrefix: null,
      displayName: rawTitle,
      title: null,
      primary: null,
      override: null,
    };
  }
  return null;
}

export function shouldShowKeyVersionSpan(
  key: Pick<HydratedKey, "version_spans" | "in_latest_rel" | "in_latest_beta">,
  valueFirstSeen: string,
  channel: "BETA" | "REL",
): boolean {
  if (key.version_spans.trim().length === 0) {
    return false;
  }
  const inLatest = channel === "BETA" ? key.in_latest_beta : key.in_latest_rel;
  return !(inLatest && key.version_spans === valueFirstSeen);
}
