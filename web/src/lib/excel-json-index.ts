import type { LineMatchSpan } from "@/lib/excel-json.ts";

export type ExcelJsonFilterMode = "all" | "records" | "lines";
type RecordSpans = Readonly<{
  isDictOfDicts: boolean;
  starts: Uint32Array;
  ends: Uint32Array;
  count: number;
}>;
export interface ExcelJsonIndex {
  readonly content: string;
  readonly lineStarts: Uint32Array;
  readonly lineCount: number;
  rawLower: string | null;
  recordSpans: RecordSpans | null;
  idFieldResolved: boolean;
  idFieldWithHashes: boolean;
  idField: string | null;
}
export type ExcelJsonSearchResult = ReturnType<typeof searchExcelJson>;
export type ExcelDisplayProjection = Readonly<{
  mode: ExcelJsonFilterMode;
  rowCount: number;
  rows: Int32Array | null;
}>;
type Scalar = Readonly<{ value: string; isInt: boolean }>;
type SampleRow = ReadonlyMap<string, Scalar | null>;

const MAX_MATCHES = 100_000;
const EMPTY_I32 = new Int32Array(0);
const EMPTY_U32 = new Uint32Array(0);
const EXPLICIT_HASH_RE = /(?:TextMapHash(?:es|s|List|Vec)?|_text_map_hash(?:es|_list)?)$/;
const TOP_FIELD_RE = /^ {4}("(?:[^"\\]|\\.)*"): (.*)$/;

function lowerBound(arr: ArrayLike<number>, len: number, target: number, upper = false): number {
  let [lo, hi] = [0, len];
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (upper ? arr[mid]! <= target : arr[mid]! < target) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

function parseJsonStr(tok: string): string | null {
  if (!tok.startsWith('"') || !tok.endsWith('"') || tok.length < 2) return null;
  if (!tok.includes("\\")) return tok.slice(1, -1);
  try {
    const v: unknown = JSON.parse(tok);
    return typeof v === "string" ? v : null;
  } catch {
    return null;
  }
}

export function buildExcelJsonIndex(content: string): ExcelJsonIndex {
  const starts: number[] = [];
  if (content.length) {
    const eff = content.charCodeAt(content.length - 1) === 10 ? content.length - 1 : content.length;
    starts.push(0);
    for (let p = content.indexOf("\n", 0); p !== -1 && p < eff; p = content.indexOf("\n", p + 1))
      starts.push(p + 1);
    starts.push(eff + 1);
  }
  return {
    content,
    lineStarts: Uint32Array.from(starts),
    lineCount: Math.max(0, starts.length - 1),
    rawLower: null,
    recordSpans: null,
    idFieldResolved: false,
    idFieldWithHashes: false,
    idField: null,
  };
}

export function getExcelLine(index: ExcelJsonIndex, i: number): string {
  if (i < 0 || i >= index.lineCount) return "";
  const s = index.lineStarts[i] ?? 0;
  let e = (index.lineStarts[i + 1] ?? s + 1) - 1;
  if (e > s && index.content.charCodeAt(e - 1) === 13) e -= 1;
  return index.content.slice(s, e);
}

export function getRecordSpans(index: ExcelJsonIndex): RecordSpans {
  if (index.recordSpans) return index.recordSpans;
  const save = (isDictOfDicts: boolean, s: readonly number[], e: readonly number[]) =>
    (index.recordSpans = {
      isDictOfDicts,
      starts: Uint32Array.from(s),
      ends: Uint32Array.from(e),
      count: s.length,
    });
  const n = index.lineCount;
  const first = n ? getExcelLine(index, 0) : "";
  if (first !== "[" && first !== "{") return save(false, [], []);
  if (first === "{") {
    let saw = false;
    for (let i = 1; i < n - 1; i += 1) {
      const ln = getExcelLine(index, i);
      if (!ln.startsWith('  "')) continue;
      if (!/: \{(?:\},?)?$/.test(ln)) return save(false, [0], [n - 1]);
      saw = true;
    }
    if (!saw) return save(false, [0], [n - 1]);
  }
  const [starts, ends]: [number[], number[]] = [[], []];
  const [isList, end] = [first === "[", n - 1];
  for (let idx = 1; idx < end;) {
    const ln = getExcelLine(index, idx);
    const ch = (isList ? ln === "  {" : ln.startsWith('  "') && ln.endsWith(": {"))
      ? "}"
      : isList && ln === "  ["
        ? "]"
        : null;
    let close = ch ? -1 : idx;
    if (ch) {
      for (let p = idx + 1; close < 0 && p < end; p += 1) {
        const c = getExcelLine(index, p);
        if (c === `  ${ch}` || c === `  ${ch},`) close = p;
      }
      if (close < 0) close = end;
    }
    if (ch || isList || ln.startsWith('  "')) {
      starts.push(idx);
      ends.push(Math.min(close, end));
    }
    idx = close + 1;
  }
  return save(!isList, starts, ends);
}

export function findRecordIndexForLine(spans: RecordSpans, lineIdx0: number): number {
  const c = lowerBound(spans.starts, spans.count, lineIdx0, true) - 1;
  return c >= 0 && lineIdx0 >= (spans.starts[c] ?? 0) && lineIdx0 <= (spans.ends[c] ?? -1) ? c : -1;
}

const anchorPrio = (s: string) => {
  const l = s.toLowerCase();
  return l === "id" ? 0 : l.endsWith("id") ? 1 : l.endsWith("hash") ? 3 : 2;
};
const cmpAnchor = (a: string, b: string) =>
  anchorPrio(a) - anchorPrio(b) || (a < b ? -1 : a > b ? 1 : 0);

function createZeroGap() {
  let [missing, seen, absent, posInt, hasOne] = [0, 0, true, true, false];
  const z = {
    missingIdx: -1,
    record(idx: number, present: boolean, sc: Scalar | null) {
      if (!present) [z.missingIdx, missing] = [idx, missing + 1];
      else if (!sc) [absent, missing] = [false, missing + 1];
      else {
        seen += 1;
        if (!sc.isInt || !/^[1-9]\d*$/.test(sc.value)) posInt = false;
        else if (sc.value === "1") hasOne = true;
      }
    },
    canInfer: (minSeen = seen) => missing === 1 && absent && posInt && hasOne && minSeen >= 2,
  };
  return z;
}

function isUniqueCols(rows: readonly SampleRow[], cols: readonly string[]): boolean {
  const [needed, seen, single] = [0.95 * rows.length, new Set<string>(), cols.length === 1];
  const zero = single ? createZeroGap() : null;
  let missing = 0;
  for (let i = 0; i < rows.length; i += 1) {
    const row = rows[i]!;
    const vals = cols.map((c) => row.get(c) ?? null);
    if (zero) zero.record(i, row.has(cols[0]!), vals[0]!);
    if (vals.includes(null)) {
      if (++missing > Number(single) && rows.length - missing < needed) return false;
      continue;
    }
    const key = single ? vals[0]!.value : vals.map((v) => v!.value).join("\0");
    if (seen.has(key)) return false;
    seen.add(key);
  }
  if (zero?.canInfer(seen.size)) seen.add("0");
  return seen.size >= needed;
}

function extractScalar(raw: string): Scalar | null {
  const tok = raw.endsWith(",") ? raw.slice(0, -1) : raw;
  const str = parseJsonStr(tok);
  if (str !== null) return str ? { value: str, isInt: false } : null;
  return /^-?\d+$/.test(tok) ? { value: tok === "-0" ? "0" : tok, isInt: true } : null;
}

function findComposite(
  rows: readonly SampleRow[],
  pool: readonly string[],
  size: number,
  start = 0,
  acc: readonly string[] = [],
): string | null {
  if (acc.length === size) return isUniqueCols(rows, acc) ? acc.join(", ") : null;
  for (let i = start; i <= pool.length - (size - acc.length); i += 1) {
    const hit = findComposite(rows, pool, size, i + 1, [...acc, pool[i]!]);
    if (hit !== null) return hit;
  }
  return null;
}

function resolveIdField(index: ExcelJsonIndex, spans: RecordSpans, hashLines: Int32Array | null) {
  const hasHashes = (hashLines?.length ?? 0) > 0;
  if (index.idFieldResolved && (!hasHashes || index.idFieldWithHashes)) return index.idField;
  index.idFieldResolved = true;
  index.idFieldWithHashes = hasHashes;
  if (spans.isDictOfDicts || !spans.count || getExcelLine(index, 0) !== "[")
    return (index.idField = null);
  const rows: SampleRow[] = [];
  for (let r = 0; r < spans.count; r += 1) {
    if (spans.count > 512 && r === 256) r = spans.count - 256;
    const [s, e] = [spans.starts[r] ?? 0, spans.ends[r] ?? 0];
    const first = getExcelLine(index, s);
    if (first === "  {}" || first === "  {},") rows.push(new Map());
    else if (first === "  {") {
      const fields = new Map<string, Scalar | null>();
      for (let ln = s + 1; ln < e; ln += 1) {
        const m = TOP_FIELD_RE.exec(getExcelLine(index, ln));
        const key = m ? parseJsonStr(m[1]!) : null;
        if (key !== null) fields.set(key, extractScalar(m![2]!));
      }
      rows.push(fields);
    }
  }
  if (!rows.length) return (index.idField = null);
  const hashRoots = new Set<string>();
  for (const rawLn of hashLines ?? []) {
    for (let i = rawLn - 1; i >= 0 && i < index.lineCount; i -= 1) {
      const ln = getExcelLine(index, i);
      if (ln.startsWith('    "')) {
        const q = ln.indexOf('": ', 5);
        if (q !== -1) hashRoots.add(ln.slice(5, q));
        break;
      }
      if (ln.startsWith("  ") && !ln.startsWith("    ")) break;
    }
  }
  const cands = [...new Set(rows.flatMap((r) => [...r.keys()]))]
    .filter((k) => !hashRoots.has(k) && !EXPLICIT_HASH_RE.test(k))
    .toSorted(cmpAnchor);
  const single = cands.find((k) => isUniqueCols(rows, [k]));
  if (single) return (index.idField = single);
  if (rows.length >= 2 && spans.count <= 5_000) {
    const minCov = 0.95 * rows.length;
    const pool = cands
      .flatMap((key) => {
        const vals = rows.flatMap((r) => (r.get(key) ? [r.get(key)!.value] : []));
        const uniq = new Set(vals).size;
        return vals.length >= minCov && uniq > 1 ? [{ key, uniq }] : [];
      })
      .toSorted((a, b) => b.uniq - a.uniq || cmpAnchor(a.key, b.key))
      .slice(0, 10)
      .map((x) => x.key);
    return (index.idField =
      findComposite(rows, pool, 2) ?? findComposite(rows, pool.slice(0, 6), 3));
  }
  return (index.idField = null);
}

export function resolveRecordStartLine(
  index: ExcelJsonIndex,
  rawId: string,
  hashLines: Int32Array | null = null,
): number | null {
  const target = rawId.trim().replace(/^#/, "").trim();
  const spans = target && index.lineCount ? getRecordSpans(index) : null;
  if (!spans?.count) return null;
  if (spans.isDictOfDicts) {
    for (let i = 0; i < spans.count; i += 1) {
      const s = spans.starts[i] ?? 0;
      const trimmed = getExcelLine(index, s).trimStart();
      const sep = trimmed.startsWith('"') ? trimmed.indexOf('": ', 1) : -1;
      if (sep !== -1 && parseJsonStr(trimmed.slice(0, sep + 1)) === target) return s + 1;
    }
    return null;
  }
  const idField = resolveIdField(index, spans, hashLines);
  if (!idField) return null;
  const cols = idField.split(", ");
  const prefixes = cols.map((c) => `    ${JSON.stringify(c)}: `);
  const zero = createZeroGap();
  for (let r = 0; r < spans.count; r += 1) {
    const [s, e] = [spans.starts[r] ?? 0, spans.ends[r] ?? 0];
    const found = new Map<number, Scalar | null>();
    for (let ln = s + 1; ln < e && found.size < cols.length; ln += 1) {
      const line = getExcelLine(index, ln);
      if (!line.startsWith('    "')) continue;
      const c = prefixes.findIndex((p, idx) => !found.has(idx) && line.startsWith(p));
      if (c !== -1) found.set(c, extractScalar(line.slice(prefixes[c]!.length)));
    }
    const vals = cols.map((_, c) => found.get(c) ?? null);
    if (vals.every((sc) => sc !== null) && vals.map((sc) => sc!.value).join(", ") === target)
      return s + 1;
    if (cols.length === 1 && target === "0") zero.record(r, found.has(0), vals[0] ?? null);
  }
  return cols.length === 1 && target === "0" && zero.missingIdx >= 0 && zero.canInfer()
    ? (spans.starts[zero.missingIdx] ?? 0) + 1
    : null;
}

function scanMatches(
  text: string,
  effLen: number,
  query: string,
  opts: Readonly<{ caseSensitive: boolean; regex: boolean; flags?: string }>,
  getLower: () => string,
  onHit: (pos: number, len: number) => number | "stop" | null,
): string | null {
  if (opts.regex) {
    let re: RegExp;
    try {
      re = new RegExp(query, opts.flags ?? (opts.caseSensitive ? "gm" : "gim"));
    } catch (err) {
      return err instanceof Error ? err.message : "Invalid regular expression";
    }
    for (let m = re.exec(text); m !== null; m = re.exec(text)) {
      const [pos, len] = [m.index, m[0].length];
      if (pos > effLen || (pos === effLen && len > 0)) break;
      const act = onHit(pos, len);
      if (act === "stop" || pos === effLen) break;
      if (act !== null) re.lastIndex = Math.max(re.lastIndex, act);
      else if (len === 0 && (re.lastIndex = pos + 1) > effLen) break;
    }
    return null;
  }
  const [hay, needle] = opts.caseSensitive ? [text, query] : [getLower(), query.toLowerCase()];
  for (let p = hay.indexOf(needle, 0); p !== -1 && p < effLen;) {
    const act = onHit(p, needle.length);
    if (act === "stop") break;
    p = hay.indexOf(needle, act ?? p + needle.length);
  }
  return null;
}

function forEachMatchedSpan(
  spans: RecordSpans,
  lines: Int32Array,
  cb: (i: number, s: number, e: number) => void,
): void {
  for (let i = 0, c = 0; i < lines.length; i += 1) {
    const ln = lines[i] ?? 0;
    while (c < spans.count && (spans.ends[c] ?? 0) < ln) c += 1;
    if (c < spans.count && ln >= (spans.starts[c] ?? 0) && ln <= (spans.ends[c] ?? 0))
      cb(c, spans.starts[c] ?? ln, spans.ends[c] ?? ln);
  }
}

export function searchExcelJson(
  index: ExcelJsonIndex,
  query: string,
  opts: Readonly<{ caseSensitive: boolean; regex: boolean }>,
) {
  const base = {
    query,
    caseSensitive: opts.caseSensitive,
    regex: opts.regex,
    error: null as string | null,
    totalMatches: 0,
    matchesCapped: false,
    matchLines: EMPTY_I32,
    matchCols: EMPTY_U32,
    matchLens: EMPTY_U32,
    uniqueMatchedLines: EMPTY_I32,
    matchedRecordCount: 0,
  };
  if (!query.length || !index.lineCount) return base;
  const { lineStarts, lineCount } = index;
  const effLen = (lineStarts[lineCount] ?? index.content.length + 1) - 1;
  const [mLines, mCols, mLens, uLines]: [number[], number[], number[], number[]] = [[], [], [], []];
  let [capped, lastU, cur] = [false, -1, 0];
  const err = scanMatches(
    index.content,
    effLen,
    query,
    opts,
    () => (index.rawLower ??= index.content.toLowerCase()),
    (pos, rawLen) => {
      while (cur + 1 < lineCount && (lineStarts[cur + 1] ?? 0) <= pos) cur += 1;
      const [ls, le] = [lineStarts[cur] ?? 0, (lineStarts[cur + 1] ?? effLen + 1) - 1];
      if (cur !== lastU) uLines.push((lastU = cur));
      if (capped || mLines.length >= MAX_MATCHES) return ((capped = true), le + 1);
      mLines.push(cur);
      mCols.push(pos - ls);
      mLens.push(Math.max(opts.regex ? 0 : 1, Math.min(rawLen, le - pos)));
      return null;
    },
  );
  if (err !== null) return { ...base, error: err };
  const uniqueMatchedLines = Int32Array.from(uLines);
  let [matchedRecordCount, lastRec] = [0, -2];
  forEachMatchedSpan(getRecordSpans(index), uniqueMatchedLines, (spanIdx) => {
    if (spanIdx !== lastRec) [matchedRecordCount, lastRec] = [matchedRecordCount + 1, spanIdx];
  });
  return {
    ...base,
    totalMatches: mLines.length,
    matchesCapped: capped,
    matchLines: Int32Array.from(mLines),
    matchCols: Uint32Array.from(mCols),
    matchLens: Uint32Array.from(mLens),
    uniqueMatchedLines,
    matchedRecordCount,
  };
}

export function getLineMatchSpans(
  lineText: string,
  lineIdx0: number,
  search: ExcelJsonSearchResult | null,
  activeIdx: number,
): readonly LineMatchSpan[] {
  if (!search?.query.length || search.error !== null) return [];
  const { matchLines } = search;
  const lo = lowerBound(matchLines, matchLines.length, lineIdx0);
  const spans: LineMatchSpan[] = [];
  if (lo < matchLines.length && matchLines[lo] === lineIdx0) {
    for (let i = lo; i < matchLines.length && matchLines[i] === lineIdx0; i += 1) {
      const [col, len] = [search.matchCols[i] ?? 0, search.matchLens[i] ?? 0];
      if (len > 0) spans.push({ start: col, end: col + len, active: i === activeIdx });
    }
    return spans;
  }
  if (!search.matchesCapped) return spans;
  const opts = {
    caseSensitive: search.caseSensitive,
    regex: search.regex,
    flags: search.caseSensitive ? "g" : "gi",
  };
  scanMatches(
    lineText,
    lineText.length,
    search.query,
    opts,
    () => lineText.toLowerCase(),
    (pos, len) => {
      if (len > 0) spans.push({ start: pos, end: pos + len, active: false });
      return spans.length >= 64 ? "stop" : null;
    },
  );
  return spans;
}

export function buildDisplayProjection(
  index: ExcelJsonIndex,
  search: ExcelJsonSearchResult | null,
  mode: ExcelJsonFilterMode,
): ExcelDisplayProjection {
  if (mode === "all" || !search?.query.length || search.error !== null)
    return { mode: "all", rowCount: index.lineCount, rows: null };
  const matched = search.uniqueMatchedLines;
  if (mode === "lines") return { mode: "lines", rowCount: matched.length, rows: matched };
  if (!matched.length) return { mode: "records", rowCount: 0, rows: EMPTY_I32 };
  const ranges: [number, number][] = [];
  forEachMatchedSpan(getRecordSpans(index), matched, (_i, s, e) => {
    const prev = ranges.at(-1);
    if (prev && s <= prev[1] + 1) prev[1] = Math.max(prev[1], e);
    else ranges.push([s, e]);
  });
  const total = ranges.reduce((sum, [s, e], i) => sum + Number(i > 0) + (e - s + 1), 0);
  const out = new Int32Array(total);
  let p = 0;
  ranges.forEach(([s, e], i) => {
    if (i > 0) out[p++] = -(s - ranges[i - 1]![1] - 1);
    for (let ln = s; ln <= e; ln += 1) out[p++] = ln;
  });
  return { mode: "records", rowCount: out.length, rows: out };
}

export function findDisplayRowForLine(proj: ExcelDisplayProjection, lineIdx0: number): number {
  const { rows } = proj;
  if (rows === null) return lineIdx0 >= 0 && lineIdx0 < proj.rowCount ? lineIdx0 : -1;
  for (let lo = 0, hi = rows.length - 1; lo <= hi;) {
    let probe = (lo + hi) >>> 1;
    let val = rows[probe] ?? -1;
    if (val < 0) {
      if (probe + 1 <= hi) val = rows[++probe] ?? -1;
      else if (probe - 1 >= lo) val = rows[--probe] ?? -1;
      else return -1;
    }
    if (val === lineIdx0) return probe;
    if (val < lineIdx0) lo = probe + 1;
    else hi = probe - 1;
  }
  return -1;
}
