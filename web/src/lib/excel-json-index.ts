import type { LineMatchSpan } from "@/lib/excel-json.ts";

export type ExcelJsonFilterMode = "all" | "records" | "lines";

interface ExcelRecordSpans {
  readonly isDictOfDicts: boolean;
  readonly starts: Uint32Array;
  readonly ends: Uint32Array;
  readonly count: number;
}

export interface ExcelJsonIndex {
  readonly content: string;
  readonly lineStarts: Uint32Array;
  readonly lineCount: number;
  rawLower: string | null;
  recordSpans: ExcelRecordSpans | null;
  idFieldResolved: boolean;
  idFieldWithHashes: boolean;
  idField: string | null;
}

export type ExcelJsonSearchResult = ReturnType<typeof searchExcelJson>;
export type ExcelDisplayProjection = ReturnType<typeof buildDisplayProjection>;

interface TopLevelScalar {
  readonly value: string;
  readonly isInt: boolean;
}
type SampledRecord = ReadonlyMap<string, TopLevelScalar | null>;

const MAX_TRACKED_MATCHES = 100_000;
const EXPLICIT_HASH_SUFFIXES = [
  "TextMapHash",
  "TextMapHashs",
  "TextMapHashes",
  "TextMapHashList",
  "TextMapHashVec",
  "_text_map_hash",
  "_text_map_hashes",
  "_text_map_hash_list",
] as const;

const isExplicitHashField = (name: string): boolean =>
  EXPLICIT_HASH_SUFFIXES.some((s) => name.endsWith(s));

function parseJsonStringToken(token: string): string | null {
  if (!token.startsWith('"') || !token.endsWith('"') || token.length < 2) return null;
  if (!token.includes("\\")) return token.slice(1, -1);
  try {
    const parsed: unknown = JSON.parse(token);
    return typeof parsed === "string" ? parsed : null;
  } catch {
    return null;
  }
}

export function buildExcelJsonIndex(content: string): ExcelJsonIndex {
  const starts: number[] = [];
  if (content.length) {
    const eff = content.charCodeAt(content.length - 1) === 10 ? content.length - 1 : content.length;
    starts.push(0);
    for (let pos = content.indexOf("\n", 0); pos !== -1 && pos < eff;) {
      starts.push(pos + 1);
      pos = content.indexOf("\n", pos + 1);
    }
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

export function getExcelLine(index: ExcelJsonIndex, lineIdx0: number): string {
  if (lineIdx0 < 0 || lineIdx0 >= index.lineCount) return "";
  const start = index.lineStarts[lineIdx0] ?? 0;
  let end = (index.lineStarts[lineIdx0 + 1] ?? start + 1) - 1;
  if (end > start && index.content.charCodeAt(end - 1) === 13) end -= 1;
  return index.content.slice(start, end);
}

function isCanonicalDictOfDicts(index: ExcelJsonIndex): boolean {
  if (index.lineCount < 3 || getExcelLine(index, 0) !== "{") return false;
  let found = false;
  for (let i = 1; i < index.lineCount - 1; i += 1) {
    const line = getExcelLine(index, i);
    if (line.startsWith('  "')) {
      found = true;
      if (!line.endsWith(": {") && !line.endsWith(": {}") && !line.endsWith(": {},")) return false;
    }
  }
  return found;
}

export function getRecordSpans(index: ExcelJsonIndex): ExcelRecordSpans {
  if (index.recordSpans) return index.recordSpans;
  const { lineCount } = index;
  const firstLine = lineCount > 0 ? getExcelLine(index, 0) : "";
  if (firstLine !== "[" && firstLine !== "{") {
    return (index.recordSpans = {
      isDictOfDicts: false,
      starts: new Uint32Array(0),
      ends: new Uint32Array(0),
      count: 0,
    });
  }
  const isDictOfDicts = firstLine === "{" && isCanonicalDictOfDicts(index);
  if (firstLine === "{" && !isDictOfDicts) {
    return (index.recordSpans = {
      isDictOfDicts: false,
      starts: new Uint32Array([0]),
      ends: new Uint32Array([lineCount - 1]),
      count: 1,
    });
  }
  const startsList: number[] = [];
  const endsList: number[] = [];
  const isList = firstLine === "[";
  const end = lineCount - 1;
  for (let idx = 1; idx < end;) {
    const line = getExcelLine(index, idx);
    const closes: readonly [string, string] | null = (
      isList ? line === "  {" : line.startsWith('  "') && line.endsWith(": {")
    )
      ? ["  }", "  },"]
      : isList && line === "  ["
        ? ["  ]", "  ],"]
        : null;
    if (closes) {
      let closeIdx = end;
      for (let pos = idx + 1; pos < end; pos += 1) {
        const cand = getExcelLine(index, pos);
        if (cand === closes[0] || cand === closes[1]) {
          closeIdx = pos;
          break;
        }
      }
      startsList.push(idx);
      endsList.push(Math.min(closeIdx, end));
      idx = closeIdx + 1;
    } else {
      if (isList || line.startsWith('  "')) {
        startsList.push(idx);
        endsList.push(idx);
      }
      idx += 1;
    }
  }
  return (index.recordSpans = {
    isDictOfDicts,
    starts: Uint32Array.from(startsList),
    ends: Uint32Array.from(endsList),
    count: startsList.length,
  });
}

export function findRecordIndexForLine(spans: ExcelRecordSpans, lineIdx0: number): number {
  let [lo, hi] = [0, spans.count];
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if ((spans.starts[mid] ?? 0) <= lineIdx0) lo = mid + 1;
    else hi = mid;
  }
  const c = lo - 1;
  return c >= 0 && lineIdx0 >= (spans.starts[c] ?? 0) && lineIdx0 <= (spans.ends[c] ?? -1) ? c : -1;
}

const compareAnchorFields = (a: string, b: string, hashRoots: ReadonlySet<string>): number => {
  const prio = (name: string) => {
    const low = name.toLowerCase();
    return (
      (hashRoots.has(name) || isExplicitHashField(name) ? 10 : 0) +
      (low === "id"
        ? 0
        : low.endsWith("id") || low.endsWith("_id")
          ? 1
          : low.endsWith("hash")
            ? 3
            : 2)
    );
  };
  return prio(a) - prio(b) || (a < b ? -1 : a > b ? 1 : 0);
};

class ZeroGapTracker {
  missingCount = 0;
  missingIdx = -1;
  #missingIsAbsent = true;
  #allPositiveInt = true;
  #hasOne = false;
  #seenCount = 0;

  record(idx: number, present: boolean, scalar: TopLevelScalar | null): void {
    if (!present) {
      this.missingIdx = idx;
      this.missingCount += 1;
    } else if (!scalar) {
      this.#missingIsAbsent = false;
      this.missingCount += 1;
    } else {
      this.#seenCount += 1;
      if (!scalar.isInt || !/^[1-9]\d*$/.test(scalar.value)) this.#allPositiveInt = false;
      else if (scalar.value === "1") this.#hasOne = true;
    }
  }

  canInferZero(minSeen = this.#seenCount): boolean {
    return (
      this.missingCount === 1 &&
      this.#missingIsAbsent &&
      this.#allPositiveInt &&
      this.#hasOne &&
      minSeen >= 2
    );
  }
}

function isUniqueScalarColumn(rows: readonly SampledRecord[], col: string): boolean {
  const needed = 0.95 * rows.length;
  const seen = new Set<string>();
  const zero = new ZeroGapTracker();
  for (let i = 0; i < rows.length; i += 1) {
    const row = rows[i]!;
    const present = row.has(col);
    const raw = present ? (row.get(col) ?? null) : null;
    zero.record(i, present, raw);
    if (!raw) {
      if (zero.missingCount > 1 && rows.length - zero.missingCount < needed) return false;
      continue;
    }
    if (seen.has(raw.value)) return false;
    seen.add(raw.value);
  }
  if (zero.canInferZero(seen.size)) seen.add("0");
  return seen.size >= needed;
}

function isUniqueCompositeColumns(
  rows: readonly SampledRecord[],
  cols: readonly string[],
): boolean {
  const needed = 0.95 * rows.length;
  const seen = new Set<string>();
  let missing = 0;
  for (const row of rows) {
    const vals = cols.map((c) => row.get(c)?.value ?? null);
    if (vals.includes(null)) {
      if (rows.length - ++missing < needed) return false;
      continue;
    }
    const key = vals.join("\u0000");
    if (seen.has(key)) return false;
    seen.add(key);
  }
  return seen.size >= needed;
}

function extractTopLevelScalar(rawToken: string): TopLevelScalar | null {
  const tok = rawToken.endsWith(",") ? rawToken.slice(0, -1) : rawToken;
  const str = parseJsonStringToken(tok);
  if (str !== null) return str ? { value: str, isInt: false } : null;
  return /^-?\d+$/.test(tok) ? { value: tok === "-0" ? "0" : tok, isInt: true } : null;
}

const TOP_FIELD_RE = /^ {4}("(?:[^"\\]|\\.)*"): (.*)$/;

function findUniqueComposite(
  rows: readonly SampledRecord[],
  pool: readonly string[],
  size: number,
  start = 0,
  acc: readonly string[] = [],
): string | null {
  if (acc.length === size) return isUniqueCompositeColumns(rows, acc) ? acc.join(", ") : null;
  for (let i = start; i <= pool.length - (size - acc.length); i += 1) {
    const hit = findUniqueComposite(rows, pool, size, i + 1, [...acc, pool[i]!]);
    if (hit !== null) return hit;
  }
  return null;
}

function resolveIdField(
  index: ExcelJsonIndex,
  spans: ExcelRecordSpans,
  hashLines: Int32Array | null,
): string | null {
  const hasHashes = (hashLines?.length ?? 0) > 0;
  if (index.idFieldResolved && (!hasHashes || index.idFieldWithHashes)) return index.idField;
  index.idFieldResolved = true;
  index.idFieldWithHashes = hasHashes;
  if (spans.isDictOfDicts || !spans.count || getExcelLine(index, 0) !== "[") {
    return (index.idField = null);
  }
  const sampleIndices =
    spans.count <= 512
      ? Array.from({ length: spans.count }, (_, i) => i)
      : [
          ...Array.from({ length: 256 }, (_, i) => i),
          ...Array.from({ length: 256 }, (_, i) => spans.count - 256 + i),
        ];
  const rows: SampledRecord[] = [];
  for (const r of sampleIndices) {
    const [s, e] = [spans.starts[r] ?? 0, spans.ends[r] ?? 0];
    const first = getExcelLine(index, s);
    if (first === "  {}" || first === "  {},") {
      rows.push(new Map());
    } else if (first === "  {") {
      const fields = new Map<string, TopLevelScalar | null>();
      for (let ln = s + 1; ln < e; ln += 1) {
        const m = TOP_FIELD_RE.exec(getExcelLine(index, ln));
        const key = m ? parseJsonStringToken(m[1]!) : null;
        if (key !== null) fields.set(key, extractTopLevelScalar(m![2]!));
      }
      rows.push(fields);
    }
  }
  if (!rows.length) return (index.idField = null);

  const hashRoots = new Set<string>();
  for (let i = 0; i < (hashLines?.length ?? 0); i += 1) {
    for (let idx = (hashLines![i] ?? 1) - 1; idx >= 0 && idx < index.lineCount; idx -= 1) {
      const ln = getExcelLine(index, idx);
      if (ln.startsWith('    "')) {
        const endQ = ln.indexOf('": ', 5);
        if (endQ !== -1) hashRoots.add(ln.slice(5, endQ));
        break;
      }
      if (ln.startsWith("  ") && !ln.startsWith("    ")) break;
    }
  }

  const orderedKeys = [...new Set(rows.flatMap((r) => [...r.keys()]))].toSorted((a, b) =>
    compareAnchorFields(a, b, hashRoots),
  );
  const nonUnique: string[] = [];
  for (const key of orderedKeys) {
    if (hashRoots.has(key) || isExplicitHashField(key)) continue;
    if (isUniqueScalarColumn(rows, key)) return (index.idField = key);
    nonUnique.push(key);
  }
  if (rows.length >= 2 && spans.count <= 5_000) {
    const minCov = 0.95 * rows.length;
    const pool = nonUnique
      .flatMap((key) => {
        const vals = rows.flatMap((r) => (r.get(key) ? [r.get(key)!.value] : []));
        const uniq = new Set(vals).size;
        return vals.length >= minCov && uniq > 1 ? [{ key, uniq }] : [];
      })
      .toSorted((a, b) => b.uniq - a.uniq || compareAnchorFields(a.key, b.key, hashRoots))
      .slice(0, 10)
      .map((x) => x.key);
    const hit =
      findUniqueComposite(rows, pool, 2) ?? findUniqueComposite(rows, pool.slice(0, 6), 3);
    if (hit !== null) return (index.idField = hit);
  }
  return (index.idField = null);
}

export function resolveRecordStartLine(
  index: ExcelJsonIndex,
  rawRecordId: string,
  hashLineNumbers: Int32Array | null = null,
): number | null {
  const target = rawRecordId.trim().replace(/^#/, "").trim();
  const spans = target && index.lineCount ? getRecordSpans(index) : null;
  if (!spans?.count) return null;
  if (spans.isDictOfDicts) {
    for (let i = 0; i < spans.count; i += 1) {
      const s = spans.starts[i] ?? 0;
      const trimmed = getExcelLine(index, s).trimStart();
      const sep = trimmed.startsWith('"') ? trimmed.indexOf('": ', 1) : -1;
      if (sep !== -1 && parseJsonStringToken(trimmed.slice(0, sep + 1)) === target) return s + 1;
    }
    return null;
  }
  const idField = resolveIdField(index, spans, hashLineNumbers);
  if (!idField) return null;
  const cols = idField.split(", ");
  const prefixes = cols.map((col) => `    ${JSON.stringify(col)}: `);
  const zero = new ZeroGapTracker();

  for (let r = 0; r < spans.count; r += 1) {
    const [s, e] = [spans.starts[r] ?? 0, spans.ends[r] ?? 0];
    const present = new Array<boolean>(cols.length).fill(false);
    const scalars = new Array<TopLevelScalar | null>(cols.length).fill(null);
    let remaining = cols.length;
    for (let ln = s + 1; ln < e && remaining > 0; ln += 1) {
      const line = getExcelLine(index, ln);
      if (!line.startsWith('    "')) continue;
      for (let c = 0; c < prefixes.length; c += 1) {
        if (!present[c] && line.startsWith(prefixes[c]!)) {
          present[c] = true;
          scalars[c] = extractTopLevelScalar(line.slice(prefixes[c]!.length));
          remaining -= 1;
          break;
        }
      }
    }
    if (
      scalars.every((sc) => sc !== null) &&
      scalars.map((sc) => sc!.value).join(", ") === target
    ) {
      return s + 1;
    }
    if (cols.length === 1 && target === "0") zero.record(r, present[0]!, scalars[0] ?? null);
  }
  return cols.length === 1 && target === "0" && zero.missingIdx >= 0 && zero.canInferZero()
    ? (spans.starts[zero.missingIdx] ?? 0) + 1
    : null;
}

function scanTextMatches(
  text: string,
  effectiveLen: number,
  query: string,
  opts: { readonly caseSensitive: boolean; readonly regex: boolean; readonly flags?: string },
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
      const [hitPos, rawLen] = [m.index, m[0].length];
      if (hitPos > effectiveLen || (hitPos === effectiveLen && rawLen > 0)) break;
      const action = onHit(hitPos, rawLen);
      if (action === "stop" || hitPos === effectiveLen) break;
      if (action !== null) {
        re.lastIndex = Math.max(re.lastIndex, action);
      } else if (rawLen === 0) {
        re.lastIndex = hitPos + 1;
        if (re.lastIndex > effectiveLen) break;
      }
    }
    return null;
  }
  const hay = opts.caseSensitive ? text : getLower();
  const needle = opts.caseSensitive ? query : query.toLowerCase();
  for (let pos = hay.indexOf(needle, 0); pos !== -1 && pos < effectiveLen;) {
    const action = onHit(pos, needle.length);
    if (action === "stop") break;
    pos = hay.indexOf(needle, action ?? pos + needle.length);
  }
  return null;
}

function forEachMatchedRecordSpan(
  spans: ExcelRecordSpans,
  lines: Int32Array,
  cb: (spanIdx: number, start: number, end: number) => void,
): void {
  for (let i = 0, cursor = 0; i < lines.length; i += 1) {
    const ln = lines[i] ?? 0;
    while (cursor < spans.count && (spans.ends[cursor] ?? 0) < ln) cursor += 1;
    if (
      cursor < spans.count &&
      ln >= (spans.starts[cursor] ?? 0) &&
      ln <= (spans.ends[cursor] ?? 0)
    ) {
      cb(cursor, spans.starts[cursor] ?? ln, spans.ends[cursor] ?? ln);
    }
  }
}

export function searchExcelJson(
  index: ExcelJsonIndex,
  query: string,
  options: { readonly caseSensitive: boolean; readonly regex: boolean },
) {
  const empty = (error: string | null = null) => ({
    query,
    caseSensitive: options.caseSensitive,
    regex: options.regex,
    error,
    totalMatches: 0,
    matchesCapped: false,
    matchLines: new Int32Array(0),
    matchCols: new Uint32Array(0),
    matchLens: new Uint32Array(0),
    uniqueMatchedLines: new Int32Array(0),
    matchedRecordCount: 0,
  });
  if (!query.length || !index.lineCount) return empty();

  const { lineStarts, lineCount } = index;
  const effectiveLen = (lineStarts[lineCount] ?? index.content.length + 1) - 1;
  const matchLines: number[] = [];
  const matchCols: number[] = [];
  const matchLens: number[] = [];
  const uniqueLines: number[] = [];
  let [matchesCapped, lastUniqueLine, lineCursor] = [false, -1, 0];

  const err = scanTextMatches(
    index.content,
    effectiveLen,
    query,
    options,
    () => (index.rawLower ??= index.content.toLowerCase()),
    (pos, rawLen) => {
      while (lineCursor + 1 < lineCount && (lineStarts[lineCursor + 1] ?? 0) <= pos)
        lineCursor += 1;
      const lineStart = lineStarts[lineCursor] ?? 0;
      const lineEnd = (lineStarts[lineCursor + 1] ?? effectiveLen + 1) - 1;
      if (lineCursor !== lastUniqueLine) {
        uniqueLines.push(lineCursor);
        lastUniqueLine = lineCursor;
      }
      if (matchesCapped || matchLines.length >= MAX_TRACKED_MATCHES) {
        matchesCapped = true;
        return lineEnd + 1;
      }
      matchLines.push(lineCursor);
      matchCols.push(pos - lineStart);
      matchLens.push(Math.max(options.regex ? 0 : 1, Math.min(rawLen, lineEnd - pos)));
      return null;
    },
  );
  if (err !== null) return empty(err);

  const uniqueMatchedLines = Int32Array.from(uniqueLines);
  let [matchedRecordCount, lastRec] = [0, -2];
  if (uniqueMatchedLines.length) {
    forEachMatchedRecordSpan(getRecordSpans(index), uniqueMatchedLines, (spanIdx) => {
      if (spanIdx !== lastRec) {
        matchedRecordCount += 1;
        lastRec = spanIdx;
      }
    });
  }
  return {
    ...empty(),
    totalMatches: matchLines.length,
    matchesCapped,
    matchLines: Int32Array.from(matchLines),
    matchCols: Uint32Array.from(matchCols),
    matchLens: Uint32Array.from(matchLens),
    uniqueMatchedLines,
    matchedRecordCount,
  };
}

export function getLineMatchSpans(
  lineText: string,
  lineIdx0: number,
  search: ExcelJsonSearchResult | null,
  activeMatchIdx: number,
): readonly LineMatchSpan[] {
  if (!search?.query.length || search.error !== null) return [];
  const { matchLines } = search;
  let [lo, hi] = [0, matchLines.length];
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if ((matchLines[mid] ?? 0) < lineIdx0) lo = mid + 1;
    else hi = mid;
  }
  if (lo < matchLines.length && matchLines[lo] === lineIdx0) {
    const spans: LineMatchSpan[] = [];
    for (let i = lo; i < matchLines.length && matchLines[i] === lineIdx0; i += 1) {
      const [col, len] = [search.matchCols[i] ?? 0, search.matchLens[i] ?? 0];
      if (len > 0) spans.push({ start: col, end: col + len, active: i === activeMatchIdx });
    }
    return spans;
  }
  if (!search.matchesCapped) return [];
  const spans: LineMatchSpan[] = [];
  scanTextMatches(
    lineText,
    lineText.length,
    search.query,
    {
      caseSensitive: search.caseSensitive,
      regex: search.regex,
      flags: search.caseSensitive ? "g" : "gi",
    },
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
): {
  readonly mode: ExcelJsonFilterMode;
  readonly rowCount: number;
  readonly rows: Int32Array | null;
} {
  if (mode === "all" || !search?.query.length || search.error !== null) {
    return { mode: "all", rowCount: index.lineCount, rows: null };
  }
  if (mode === "lines") {
    return {
      mode: "lines",
      rowCount: search.uniqueMatchedLines.length,
      rows: search.uniqueMatchedLines,
    };
  }
  const matched = search.uniqueMatchedLines;
  if (!matched.length) return { mode: "records", rowCount: 0, rows: new Int32Array(0) };

  const ranges: Array<{ start: number; end: number }> = [];
  forEachMatchedRecordSpan(getRecordSpans(index), matched, (_idx, segStart, segEnd) => {
    const prev = ranges.at(-1);
    if (prev && segStart <= prev.end + 1) prev.end = Math.max(prev.end, segEnd);
    else ranges.push({ start: segStart, end: segEnd });
  });
  const out = new Int32Array(
    ranges.reduce((sum, r, i) => sum + (i > 0 ? 1 : 0) + (r.end - r.start + 1), 0),
  );
  let p = 0;
  ranges.forEach((range, i) => {
    if (i > 0) out[p++] = -(range.start - ranges[i - 1]!.end - 1);
    for (let ln = range.start; ln <= range.end; ln += 1) out[p++] = ln;
  });
  return { mode: "records", rowCount: out.length, rows: out };
}

export function findDisplayRowForLine(
  projection: ExcelDisplayProjection,
  lineIdx0: number,
): number {
  const { rows } = projection;
  if (rows === null) return lineIdx0 >= 0 && lineIdx0 < projection.rowCount ? lineIdx0 : -1;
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
