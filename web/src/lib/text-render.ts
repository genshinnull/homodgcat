import type * as G from "@/generated/types";
import { clamp } from "@/lib/utils.ts";

type Ruby = G.RubyAnnotation;
type Span = G.HighlightSpan;
type RubyHl = G.RubyHighlight;
export type DiffBlock =
  | G.DiffEqualBlock
  | G.DiffDeleteBlock
  | G.DiffInsertBlock
  | G.DiffReplaceBlock;
export type HighlightSlice = Readonly<{
  text: string;
  highlighted: boolean;
  clipLeft?: boolean;
  clipRight?: boolean;
}>;
export type SpeakerFields = Readonly<{
  speaker_name?: string | null;
  override_speaker_name?: string | null;
  title_speaker_name?: string | null;
}>;
type AnnBundle = Readonly<{
  rubies: readonly Ruby[];
  highlights: readonly Span[];
  rubyHighlights: readonly RubyHl[];
}>;
type AnnText = AnnBundle & { readonly text: string };
type DelPayload = Readonly<{ text: string; highlights: readonly Span[] }>;
type AnnReplaceSeg =
  | (DelPayload & { readonly op: "delete" })
  | (AnnText & { readonly op: "equal" | "insert" });
export type AnnotatedDiffBlock =
  | (AnnText & { readonly kind: "equal" })
  | (AnnText & { readonly kind: "insert" })
  | (DelPayload & { readonly kind: "delete" })
  | Readonly<{ kind: "replace"; segments: readonly AnnReplaceSeg[] }>;
export type RubyChangeEntry =
  | Readonly<{ kind: "added"; text: string }>
  | Readonly<{ kind: "deleted"; text: string }>
  | Readonly<{ kind: "modified"; oldTexts: readonly string[]; newTexts: readonly string[] }>
  | Readonly<{
      kind: "repositioned";
      text: string;
      oldAnchor: string | null;
      newAnchor: string | null;
      oldOffset: number;
      newOffset: number;
    }>;
type BilingualDiffCell =
  | Readonly<{
      kind: "diff";
      blocks: readonly AnnotatedDiffBlock[];
      changed: boolean;
      isBlank: boolean;
    }>
  | (AnnText & Readonly<{ kind: "plain"; changed: false; isBlank: boolean }>);
export type ExcerptWindow = ReturnType<typeof buildExcerptWindow>;
export type BilingualDiffRow = ReturnType<typeof buildBilingualDiffAlignment>["rows"][number];
export type FormattedSpeakerSignals = NonNullable<ReturnType<typeof formatDialogueSpeaker>>;

const QUOTE_PAIRS = ["『』", "「」", "《》", "〈〉", "“”", '""'] as const;
const ASCII_RE = /^[A-Za-z0-9'\u2019-]$/;
const CJK_STOP_RE = /^[\s，。！？、；：（）()【】[\]「」『』《》〈〉""''…—,.!?;:\n\r]$/;
const QUOTE_STOP_RE = /[，。！？、；：…,.!?;:\n\r]/;
const EMPTY_ANN: AnnBundle = { rubies: [], highlights: [], rubyHighlights: [] };

const cpLen = (s: string) => Array.from(s).length;
const isAscii = (ch?: string) => ch !== undefined && ASCII_RE.test(ch);
const isCjkWord = (ch?: string) => !CJK_STOP_RE.test(ch ?? "");
const sortRubies = (rubies: readonly Ruby[]) =>
  rubies
    .map((ruby, index) => ({ ruby, index }))
    .toSorted((a, b) => a.ruby.offset - b.ruby.offset || a.index - b.index);

function sliceCodepoints(
  chars: readonly string[],
  start: number,
  end: number,
  hls: readonly Span[],
) {
  const merged: Span[] = [];
  const norm = hls
    .map((h) => ({ start: clamp(h.start, 0, chars.length), end: clamp(h.end, 0, chars.length) }))
    .filter((h) => h.end > h.start)
    .toSorted((a, b) => a.start - b.start || a.end - b.end);
  for (const s of norm) {
    const prev = merged.at(-1);
    if (prev && s.start <= prev.end) prev.end = Math.max(prev.end, s.end);
    else merged.push({ ...s });
  }
  const out: HighlightSlice[] = [];
  let cur = start;
  const plain = (a: number, b: number) =>
    b > a && out.push({ text: chars.slice(a, b).join(""), highlighted: false });
  for (const sp of merged) {
    if (sp.end <= start) continue;
    if (sp.start >= end) break;
    const [s, e] = [Math.max(start, sp.start), Math.min(end, sp.end)];
    plain(cur, s);
    if (e > s)
      out.push({
        text: chars.slice(s, e).join(""),
        highlighted: true,
        ...(s > sp.start && { clipLeft: true }),
        ...(e < sp.end && { clipRight: true }),
      });
    cur = e;
  }
  plain(cur, end);
  return out;
}

const projectSpans = (start: number, end: number, hls: readonly Span[]): Span[] =>
  !hls.length || end <= start
    ? []
    : hls.flatMap((s) =>
        s.end <= start || s.start >= end
          ? []
          : [{ start: Math.max(0, s.start - start), end: Math.min(end - start, s.end - start) }],
      );

function findTightQuoteRange(
  chars: readonly string[],
  off: number,
): readonly [number, number] | null {
  const last = chars.length - 1;
  for (const [open, close] of QUOTE_PAIRS) {
    const diff = open !== close;
    if (!diff && chars[off] !== open) {
      const ls = off > 0 ? chars.lastIndexOf("\n", off - 1) + 1 : 0;
      if (chars.slice(ls, off).filter((c) => c === open).length % 2 === 0) continue;
    }
    let [left, right] = [-1, -1];
    for (let i = Math.min(off, last); left < 0 && i >= Math.max(0, off - 12); i -= 1) {
      if (chars[i] === "\n" || (diff && i < off && chars[i] === close)) break;
      if (chars[i] === open) left = i;
    }
    if (left < 0) continue;
    for (let j = Math.max(off, left + 1); right < 0 && j <= Math.min(last, left + 13); j += 1) {
      if (chars[j] === "\n" || (diff && chars[j] === open)) break;
      if (chars[j] === close) right = j;
    }
    if (
      right > left + 1 &&
      off > left &&
      off <= right &&
      !QUOTE_STOP_RE.test(chars.slice(left + 1, right).join(""))
    )
      return [left + 1, right];
  }
  return null;
}

function expandAscii(chars: readonly string[], s: number, e: number, lo: number, hi: number) {
  while (s > lo && isAscii(chars[s - 1])) s -= 1;
  while (e < hi && isAscii(chars[e])) e += 1;
  return [s, e] as const;
}
const expandCjk = (chars: readonly string[], s: number, e: number, lo: number, hi: number) =>
  [
    s > lo && isCjkWord(chars[s - 1]) ? s - 1 : s,
    e < hi && isCjkWord(chars[e]) ? e + 1 : e,
  ] as const;

function extractRubyAnchor(chars: readonly string[], ruby: Ruby): string | null {
  if (!chars.length) return null;
  const off = clamp(ruby.offset, 0, chars.length);
  const quoted = findTightQuoteRange(chars, off);
  if (quoted && quoted[1] > quoted[0]) return chars.slice(quoted[0], quoted[1]).join("");
  const probe =
    off > 0 && !isAscii(chars[off]) && (ruby.kind === "S" || isAscii(chars[off - 1]))
      ? off - 1
      : Math.min(chars.length - 1, off);
  const [l, r] = isAscii(chars[probe])
    ? expandAscii(chars, probe, probe + 1, 0, chars.length)
    : expandCjk(chars, ruby.kind === "S" && off > 0 ? off - 1 : off, off, 0, chars.length);
  return r > l ? chars.slice(l, r).join("") : (chars[Math.min(chars.length - 1, off)] ?? null);
}

export function buildAnnotatedRuns(
  text: string,
  rubies: readonly Ruby[],
  textHls: readonly Span[] = [],
  rubyHls: readonly RubyHl[] = [],
) {
  const chars = Array.from(text);
  if (!chars.length) return [];
  const plain = (s: number, e: number) => ({
    kind: "text" as const,
    slices: sliceCodepoints(chars, s, e, textHls),
  });
  const hlMap = new Map(rubyHls.map((rh) => [rh.ruby_index, rh.spans]));
  let coreCur = 0;
  const positioned = sortRubies(rubies).flatMap(({ ruby, index }) => {
    const trimmed = Array.from(ruby.text.trim());
    if (!trimmed.length) return [];
    const ts = cpLen(ruby.text) - cpLen(ruby.text.trimStart());
    const clamped = clamp(ruby.offset, 0, chars.length);
    const single = ruby.kind === "S" && clamped > 0 && clamped - 1 >= coreCur;
    const s = single ? clamped - 1 : Math.max(coreCur, clamped);
    const e = (coreCur = single ? clamped : s);
    const spans = projectSpans(ts, ts + trimmed.length, hlMap.get(index) ?? []);
    const mode: "single" | "boundary" = single ? "single" : "boundary";
    return [
      {
        mode,
        s,
        e,
        text: trimmed.join(""),
        slices: sliceCodepoints(trimmed, 0, trimmed.length, spans),
      },
    ];
  });
  let pos = 0;
  const sl = (s: number, e: number) => (s < e ? sliceCodepoints(chars, s, e, textHls) : []);
  const runs = positioned.flatMap((c, i) => {
    const next = positioned[i + 1]?.s ?? chars.length;
    let [ws, we] = [c.s, c.e];
    const touchAscii =
      c.mode === "single"
        ? isAscii(chars[c.s])
        : (ws > pos && isAscii(chars[ws - 1])) || (we < next && isAscii(chars[we]));
    if (touchAscii) [ws, we] = expandAscii(chars, ws, we, pos, next);
    else if (c.mode === "boundary" || isCjkWord(chars[c.s])) {
      [ws, we] = expandCjk(chars, ws, we, pos, next);
      if (c.mode === "boundary" && ws === c.s && we === c.e) {
        if (ws > pos && chars[ws - 1] !== "\n") ws -= 1;
        else if (we < next && chars[we] !== "\n") we += 1;
      }
    }
    const r = {
      kind: "ruby" as const,
      anchorMode: c.mode,
      rubyText: c.text,
      prefixSlices: sl(ws, c.s),
      baseSlices: sl(c.s, c.e),
      suffixSlices: sl(c.e, we),
      rubySlices: c.slices,
    };
    const out = ws > pos ? [plain(pos, ws), r] : [r];
    pos = we;
    return out;
  });
  return pos < chars.length ? [...runs, plain(pos, chars.length)] : runs;
}

function splitSep(text: string, sep: "\n" | "\n\n" = "\n") {
  let off = 0;
  return text.split(sep).map((part) => {
    const len = cpLen(part);
    const r = { text: part, start: off, end: off + len };
    off += len + sep.length;
    return r;
  });
}

function projectAnn(start: number, end: number, ann: AnnBundle, exclS = false): AnnBundle {
  const [rMap, rubies] = [new Map<number, number>(), [] as Ruby[]];
  const items = exclS ? sortRubies(ann.rubies) : ann.rubies.map((ruby, index) => ({ ruby, index }));
  for (const { ruby, index } of items) {
    const ok =
      ruby.kind === "S" && ruby.offset > 0
        ? (exclS ? ruby.offset > start : ruby.offset >= start) && ruby.offset <= end
        : ruby.offset >= start && ruby.offset < end;
    if (!ok) continue;
    rMap.set(index, rubies.length);
    rubies.push({ offset: ruby.offset - start, text: ruby.text, kind: ruby.kind });
  }
  const rubyHighlights = ann.rubyHighlights.flatMap((rh) => {
    const m = rMap.get(rh.ruby_index);
    return m !== undefined ? [{ ruby_index: m, spans: rh.spans }] : [];
  });
  return { rubies, highlights: projectSpans(start, end, ann.highlights), rubyHighlights };
}

type Bounds4 = readonly [number, number, number, number];
const makeExcerpt = <M extends "full" | "lines" | "chars">(
  mode: M,
  fullLineCount: number,
  fullCharCount: number,
  excerptText: string,
  ann: AnnBundle,
  [startLine, endLine, clippedBefore, clippedAfter]: Bounds4 = [0, fullLineCount, 0, 0],
) => ({
  mode,
  isCollapsible: mode !== "full",
  fullLineCount,
  fullCharCount,
  startLine,
  endLine,
  clippedBefore,
  clippedAfter,
  excerptText,
  excerptRubies: ann.rubies,
  excerptHighlights: ann.highlights,
  excerptRubyHighlights: ann.rubyHighlights,
});
const lineExcerpt = (
  ranges: ReturnType<typeof splitSep>,
  nChars: number,
  s: number,
  e: number,
  ann: AnnBundle,
) => {
  const txt = ranges
    .slice(s, e)
    .map((lr) => lr.text)
    .join("\n");
  const proj = projectAnn(ranges[s]!.start, ranges[e - 1]!.end, ann);
  return makeExcerpt("lines", ranges.length, nChars, txt, proj, [s, e, s, ranges.length - e]);
};

export function buildExcerptWindow(
  text: string,
  rubies: readonly Ruby[],
  highlights: readonly Span[] = [],
  rubyHighlights: readonly RubyHl[] = [],
) {
  const ann: AnnBundle = { rubies, highlights, rubyHighlights };
  const [chars, ranges] = [Array.from(text), splitSep(text)];
  const [nChars, nLines] = [chars.length, ranges.length];
  if (nChars <= 600 && nLines <= 8) return makeExcerpt("full", nLines, nChars, text, ann);
  const anchors = highlights.length
    ? highlights.map((s) => s.start)
    : rubyHighlights.flatMap((rh) =>
        rubies[rh.ruby_index] ? [rubies[rh.ruby_index]!.offset] : [],
      );
  const anchor = anchors.length ? Math.min(...anchors) : null;
  const charWin = () => {
    const s = anchor === null ? 0 : clamp(anchor - 120, 0, Math.max(0, nChars - 480));
    const e = Math.min(nChars, s + 480);
    const [p, sh] = [projectAnn(s, e, ann), Number(s > 0)];
    const shifted: AnnBundle = sh
      ? {
          rubies: p.rubies.map((r) => ({ ...r, offset: r.offset + sh })),
          highlights: p.highlights.map((h) => ({ start: h.start + sh, end: h.end + sh })),
          rubyHighlights: p.rubyHighlights,
        }
      : p;
    const txt = `${s > 0 ? "…" : ""}${chars.slice(s, e).join("")}${e < nChars ? "…" : ""}`;
    return makeExcerpt("chars", nLines, nChars, txt, shifted, [0, nLines, sh, Number(e < nChars)]);
  };
  if (nLines === 1) return charWin();
  const hit =
    anchor === null ? -1 : ranges.findIndex((lr) => anchor >= lr.start && anchor <= lr.end);
  const sLine = Math.max(0, (hit === -1 ? 0 : hit) - 1);
  let [eLine, acc] = [Math.min(nLines, sLine + 1), ranges[sLine]!.end - ranges[sLine]!.start];
  while (eLine < nLines && eLine - sLine < 6 && acc < 500)
    acc += ranges[eLine]!.end - ranges[eLine++]!.start + 1;
  return sLine === 0 && eLine === nLines
    ? charWin()
    : lineExcerpt(ranges, nChars, sLine, eLine, ann);
}

export function buildMatchedLineExcerpt(
  text: string,
  rubies: readonly Ruby[],
  startLine: number,
  endLine: number,
): ExcerptWindow {
  const ranges = splitSep(text);
  const s = clamp(startLine, 0, ranges.length - 1);
  return lineExcerpt(ranges, cpLen(text), s, clamp(endLine, s + 1, ranges.length), {
    ...EMPTY_ANN,
    rubies,
  });
}

export function annotateDiffBlocks(
  blocks: readonly DiffBlock[],
  text?: string,
  rubies: readonly Ruby[] = [],
  highlights: readonly Span[] = [],
  rubyHighlights: readonly RubyHl[] = [],
  oldHls: readonly Span[] = [],
): AnnotatedDiffBlock[] {
  const ann: AnnBundle = { rubies, highlights, rubyHighlights };
  const ranges = text !== undefined ? splitSep(text) : null;
  let [lineCur, oldOff] = [0, 0];
  const projDel = (t: string, nl = 0) => {
    const len = cpLen(t);
    const hl = projectSpans(oldOff, oldOff + len, oldHls);
    oldOff += len + nl;
    return hl;
  };
  return blocks.map((b): AnnotatedDiffBlock => {
    if (b.kind === "delete")
      return { kind: "delete", text: b.text, highlights: projDel(b.text, 1) };
    const lr = ranges?.[lineCur++];
    const projLine = (t: string) =>
      lr && lr.text === t ? projectAnn(lr.start, lr.end, ann) : null;
    if (b.kind === "replace") {
      const lineProj = projLine(
        b.segments
          .filter((s) => s.op !== "delete")
          .map((s) => s.text)
          .join(""),
      );
      let segCur = 0;
      const segments: AnnReplaceSeg[] = b.segments.map((seg) => {
        if (seg.op === "delete")
          return { op: "delete", text: seg.text, highlights: projDel(seg.text) };
        const len = cpLen(seg.text);
        if (seg.op === "equal") oldOff += len;
        return {
          op: seg.op,
          text: seg.text,
          ...(lineProj ? projectAnn(segCur, (segCur += len), lineProj, true) : EMPTY_ANN),
        };
      });
      oldOff += 1;
      return { kind: "replace", segments };
    }
    if (b.kind === "equal") oldOff += cpLen(b.text) + 1;
    const p = projLine(b.text) ?? EMPTY_ANN;
    return b.kind === "equal"
      ? { kind: "equal", text: b.text, ...p }
      : { kind: "insert", text: b.text, ...p };
  });
}

export function buildRubyChanges(
  oldRubies: readonly Ruby[],
  newRubies: readonly Ruby[],
  opts?: Readonly<{ oldText?: string; newText?: string; baseTextChanged?: boolean }>,
): RubyChangeEntry[] {
  if (!oldRubies.length && !newRubies.length) return [];
  const [sOld, sNew] = [
    sortRubies(oldRubies).map((i) => i.ruby),
    sortRubies(newRubies).map((i) => i.ruby),
  ];
  const [oTxt, nTxt] = [sOld.map((r) => r.text), sNew.map((r) => r.text)];
  const [m, n] = [oTxt.length, nTxt.length];
  const dp = Array.from({ length: m + 1 }, () => new Int32Array(n + 1));
  for (let i = m; i--;)
    for (let j = n; j--;)
      dp[i]![j] =
        oTxt[i] === nTxt[j] ? dp[i + 1]![j + 1]! + 1 : Math.max(dp[i + 1]![j]!, dp[i]![j + 1]!);
  const changes: RubyChangeEntry[] = [];
  let [pOld, pNew, i, j] = [0, 0, 0, 0];
  const flush = (mOld: number, mNew: number) => {
    const [rem, add] = [oTxt.slice(pOld, mOld), nTxt.slice(pNew, mNew)];
    if (rem.length && add.length && (rem.length === 1 || add.length === 1))
      changes.push({ kind: "modified", oldTexts: rem, newTexts: add });
    else {
      const pairs = Math.min(rem.length, add.length);
      for (let k = 0; k < pairs; k += 1)
        changes.push({ kind: "modified", oldTexts: [rem[k]!], newTexts: [add[k]!] });
      for (const text of rem.slice(pairs)) changes.push({ kind: "deleted", text });
      for (const text of add.slice(pairs)) changes.push({ kind: "added", text });
    }
    [pOld, pNew] = [mOld + 1, mNew + 1];
  };
  while (i < m && j < n) {
    if (oTxt[i] === nTxt[j]) flush(i++, j++);
    else if (dp[i + 1]![j]! >= dp[i]![j + 1]!) i += 1;
    else j += 1;
  }
  flush(m, n);
  if (changes.length || m !== n) return changes;
  const baseChanged =
    opts?.baseTextChanged ??
    (opts?.oldText !== undefined && opts?.newText !== undefined && opts.oldText !== opts.newText);
  if (baseChanged) return [];
  const [oCh, nCh] = [
    Array.from(opts?.oldText ?? opts?.newText ?? ""),
    Array.from(opts?.newText ?? ""),
  ];
  const anc = (cs: string[], r: Ruby) => (cs.length ? extractRubyAnchor(cs, r) : null);
  return sOld.flatMap((prev, k) => {
    const cur = sNew[k]!;
    if (prev.offset === cur.offset) return [];
    return [
      {
        kind: "repositioned" as const,
        text: cur.text,
        oldAnchor: anc(oCh, prev),
        newAnchor: anc(nCh, cur),
        oldOffset: prev.offset,
        newOffset: cur.offset,
      },
    ];
  });
}

type RunEntry<T> =
  | { kind: "item"; item: T; index: number }
  | { kind: "collapsed"; id: string; startIndex: number; count: number; slice: readonly T[] };

function collapseRuns<T>(
  items: readonly T[],
  isAnchor: (x: T) => boolean,
  ctx: number,
  prefix: string,
) {
  if (items.length <= ctx * 2 + 3 || !items.some(isAnchor))
    return items.map((item, index): RunEntry<T> => ({ kind: "item", item, index }));
  const out: RunEntry<T>[] = [];
  const push = (a: number, b: number) => {
    for (let j = a; j < b; j += 1) out.push({ kind: "item", item: items[j]!, index: j });
  };
  for (let i = 0; i < items.length;) {
    if (isAnchor(items[i]!)) out.push({ kind: "item", item: items[i]!, index: i++ });
    else {
      const start = i;
      while (i < items.length && !isAnchor(items[i]!)) i += 1;
      const [ks, ke] = [start === 0 ? 0 : ctx, i === items.length ? 0 : ctx];
      if (i - start - ks - ke <= 2) push(start, i);
      else {
        const [ms, me] = [start + ks, i - ke];
        push(start, ms);
        out.push({
          kind: "collapsed",
          id: `${prefix}-${ms}-${me}`,
          startIndex: ms,
          count: me - ms,
          slice: items.slice(ms, me),
        });
        push(me, i);
      }
    }
  }
  return out;
}

export function collapseDiffBlocks<T extends DiffBlock | AnnotatedDiffBlock>(
  blocks: readonly T[],
  ctx = 2,
) {
  type Eq = Extract<T, { readonly kind: "equal" }>;
  const isAnchor = (b: T) =>
    b.kind !== "equal" ||
    ("highlights" in b && b.highlights.length > 0) ||
    ("rubyHighlights" in b && b.rubyHighlights.length > 0);
  return collapseRuns(blocks, isAnchor, ctx, "diff-collapse").map((e) => {
    if (e.kind === "item") return { kind: "block" as const, index: e.index, block: e.item };
    const { slice, ...rest } = e;
    return { ...rest, kind: "collapsed" as const, blocks: slice as readonly Eq[] };
  });
}

export function buildBilingualAlignment(
  pText: string,
  pRubies: readonly Ruby[],
  pHls: readonly Span[],
  pRubyHls: readonly RubyHl[],
  sText: string,
  sRubies: readonly Ruby[],
) {
  const pAnn: AnnBundle = { rubies: pRubies, highlights: pHls, rubyHighlights: pRubyHls };
  const sAnn: AnnBundle = { ...EMPTY_ANN, rubies: sRubies };
  for (const separator of ["\n", "\n\n"] as const) {
    const [pParts, sParts] = [splitSep(pText, separator), splitSep(sText, separator)];
    if (pParts.length <= 1 || pParts.length !== sParts.length) continue;
    const rows = pParts.map((p, index) => {
      const [s, pp] = [sParts[index]!, projectAnn(p.start, p.end, pAnn)];
      return {
        index,
        primaryText: p.text,
        primaryRubies: pp.rubies,
        primaryHighlights: pp.highlights,
        primaryRubyHighlights: pp.rubyHighlights,
        secondaryText: s.text,
        secondaryRubies: projectAnn(s.start, s.end, sAnn).rubies,
      };
    });
    return { aligned: true, separator, rows };
  }
  return { aligned: false, separator: null, rows: [] };
}

type SideOpts = Partial<AnnBundle> & Readonly<{ text?: string; oldHighlights?: readonly Span[] }>;
function buildSideCells(
  blocks: readonly DiffBlock[],
  side: SideOpts,
  allowPlain: boolean,
): BilingualDiffCell[] {
  const { text, rubies = [], highlights = [], rubyHighlights = [], oldHighlights = [] } = side;
  if (blocks.length) {
    const slots: AnnotatedDiffBlock[][] = [];
    const pend: Extract<AnnotatedDiffBlock, { readonly kind: "delete" }>[] = [];
    for (const b of annotateDiffBlocks(
      blocks,
      text,
      rubies,
      highlights,
      rubyHighlights,
      oldHighlights,
    )) {
      if (b.kind === "delete") pend.push(b);
      else slots.push([...pend.splice(0), b]);
    }
    if (pend.length) {
      if (!slots.length) return [];
      slots.at(-1)!.push(...pend);
    }
    return slots.map((bs) => ({
      kind: "diff",
      blocks: bs,
      changed: bs.some((b) => b.kind !== "equal"),
      isBlank: bs.length === 1 && bs[0]?.kind === "equal" && !bs[0].text.length,
    }));
  }
  if (!allowPlain || text === undefined) return [];
  const ann: AnnBundle = { rubies, highlights, rubyHighlights };
  return splitSep(text).map((p) => ({
    kind: "plain",
    text: p.text,
    ...projectAnn(p.start, p.end, ann),
    changed: false,
    isBlank: !p.text.length,
  }));
}

export function buildBilingualDiffAlignment(
  pBlocks: readonly DiffBlock[],
  sText: string,
  sRubies: readonly Ruby[],
  sBlocks: readonly DiffBlock[] = [],
  opt?: SideOpts & { readonly secondaryOldHighlights?: readonly Span[] },
) {
  const pCells = buildSideCells(pBlocks, opt ?? {}, sBlocks.length > 0);
  if (pCells.length <= 1) return { aligned: false, rows: [] };
  const sCells = buildSideCells(
    sBlocks,
    { text: sText, rubies: sRubies, oldHighlights: opt?.secondaryOldHighlights },
    true,
  );
  if (pCells.length !== sCells.length) return { aligned: false, rows: [] };
  const rows = pCells.map((primary, index) => {
    const secondary = sCells[index]!;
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

const cellHasHl = (c: BilingualDiffCell) =>
  c.kind === "plain"
    ? c.highlights.length > 0 || c.rubyHighlights.length > 0
    : c.blocks.some(
        (b) => b.kind === "equal" && (b.highlights.length > 0 || b.rubyHighlights.length > 0),
      );
export const collapseBilingualDiffRows = (rows: readonly BilingualDiffRow[], ctx = 2) =>
  collapseRuns(
    rows,
    (r) => r.changed || cellHasHl(r.primary) || cellHasHl(r.secondary),
    ctx,
    "bilingual-diff-collapse",
  ).map((e) => {
    if (e.kind === "item") return { kind: "row" as const, row: e.item };
    const { slice, ...rest } = e;
    return { ...rest, kind: "collapsed" as const, rows: slice };
  });

export function collectSharedSecondary(keys: readonly G.HydratedKey[]): Readonly<{
  shared: G.SecondaryText | null;
  differingByKey: ReadonlyMap<string, G.SecondaryText>;
}> {
  const withSec = keys.filter(
    (k): k is G.HydratedKey & { secondary: G.SecondaryText } => k.secondary != null,
  );
  if (!withSec.length) return { shared: null, differingByKey: new Map() };
  const shared = withSec[0]!.secondary;
  const sig = (s: G.SecondaryText) =>
    `${s.doc_id}:${s.change?.kind ?? ""}:${s.change?.kind === "modified" ? s.change.old_doc_id : ""}`;
  const pSig = sig(shared);
  return {
    shared,
    differingByKey: new Map(
      withSec
        .slice(1)
        .filter((k) => sig(k.secondary) !== pSig)
        .map((k) => [k.text_key, k.secondary]),
    ),
  };
}

export function formatDialogueSpeaker(input: SpeakerFields) {
  const clean = (v?: string | null) => v?.trim() || null;
  const [primary, rawO, rawT] = [
    clean(input.speaker_name),
    clean(input.override_speaker_name),
    clean(input.title_speaker_name),
  ];
  const override = rawO !== primary ? rawO : null;
  const title = rawT !== primary && rawT !== override ? rawT : null;
  const displayName = override ?? primary ?? rawT;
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
  key: Pick<G.HydratedKey, "version_spans" | "in_latest_rel" | "in_latest_beta">,
  valueFirstSeen: string,
  channel: "BETA" | "REL",
): boolean =>
  Boolean(key.version_spans.trim()) &&
  !(
    (channel === "BETA" ? key.in_latest_beta : key.in_latest_rel) &&
    key.version_spans === valueFirstSeen
  );
