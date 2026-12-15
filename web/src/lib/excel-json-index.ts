import type { LineMatchSpan } from "@/lib/excel-json.ts";

export type ExcelJsonFilterMode = "all" | "records" | "lines";

export interface ExcelRecordSpans {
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

export interface ExcelJsonSearchOptions {
  readonly caseSensitive: boolean;
  readonly regex: boolean;
}

export interface ExcelJsonSearchResult {
  readonly query: string;
  readonly caseSensitive: boolean;
  readonly regex: boolean;
  readonly error: string | null;
  readonly totalMatches: number;
  readonly matchesCapped: boolean;
  readonly matchLines: Int32Array;
  readonly matchCols: Uint32Array;
  readonly matchLens: Uint32Array;
  readonly uniqueMatchedLines: Int32Array;
  readonly matchedRecordCount: number;
}

export interface ExcelDisplayProjection {
  readonly mode: ExcelJsonFilterMode;
  readonly rowCount: number;
  readonly rows: Int32Array | null;
}

export const MAX_TRACKED_MATCHES = 100_000;

const EXPLICIT_HASH_SUFFIXES: readonly string[] = [
  "TextMapHash",
  "TextMapHashs",
  "TextMapHashes",
  "TextMapHashList",
  "TextMapHashVec",
  "_text_map_hash",
  "_text_map_hashes",
  "_text_map_hash_list",
];

function isExplicitHashField(fieldName: string): boolean {
  for (const suffix of EXPLICIT_HASH_SUFFIXES) {
    if (fieldName.endsWith(suffix)) {
      return true;
    }
  }
  return false;
}

export function buildExcelJsonIndex(content: string): ExcelJsonIndex {
  if (content.length === 0) {
    return {
      content,
      lineStarts: new Uint32Array(0),
      lineCount: 0,
      rawLower: null,
      recordSpans: null,
      idFieldResolved: false,
      idFieldWithHashes: false,
      idField: null,
    };
  }
  const effectiveLen =
    content.charCodeAt(content.length - 1) === 10 ? content.length - 1 : content.length;
  let lineCount = 1;
  let pos = content.indexOf("\n", 0);
  while (pos !== -1 && pos < effectiveLen) {
    lineCount += 1;
    pos = content.indexOf("\n", pos + 1);
  }
  const lineStarts = new Uint32Array(lineCount + 1);
  lineStarts[0] = 0;
  let idx = 1;
  pos = content.indexOf("\n", 0);
  while (pos !== -1 && pos < effectiveLen) {
    lineStarts[idx] = pos + 1;
    idx += 1;
    pos = content.indexOf("\n", pos + 1);
  }
  lineStarts[lineCount] = effectiveLen + 1;
  return {
    content,
    lineStarts,
    lineCount,
    rawLower: null,
    recordSpans: null,
    idFieldResolved: false,
    idFieldWithHashes: false,
    idField: null,
  };
}

export function getExcelLine(index: ExcelJsonIndex, lineIdx0: number): string {
  if (lineIdx0 < 0 || lineIdx0 >= index.lineCount) {
    return "";
  }
  const start = index.lineStarts[lineIdx0] ?? 0;
  let end = (index.lineStarts[lineIdx0 + 1] ?? start + 1) - 1;
  if (end > start && index.content.charCodeAt(end - 1) === 13) {
    end -= 1;
  }
  return index.content.slice(start, end);
}

export function getRawLower(index: ExcelJsonIndex): string {
  if (index.rawLower === null) {
    index.rawLower = index.content.toLowerCase();
  }
  return index.rawLower;
}

function isCanonicalDictOfDicts(index: ExcelJsonIndex): boolean {
  if (index.lineCount < 3 || getExcelLine(index, 0) !== "{") {
    return false;
  }
  let foundTopProp = false;
  for (let i = 1; i < index.lineCount - 1; i += 1) {
    const line = getExcelLine(index, i);
    if (line.startsWith('  "')) {
      foundTopProp = true;
      if (!line.endsWith(": {") && !line.endsWith(": {}") && !line.endsWith(": {},")) {
        return false;
      }
    }
  }
  return foundTopProp;
}

export function getRecordSpans(index: ExcelJsonIndex): ExcelRecordSpans {
  if (index.recordSpans !== null) {
    return index.recordSpans;
  }
  const lineCount = index.lineCount;
  if (lineCount === 0) {
    const empty: ExcelRecordSpans = {
      isDictOfDicts: false,
      starts: new Uint32Array(0),
      ends: new Uint32Array(0),
      count: 0,
    };
    index.recordSpans = empty;
    return empty;
  }
  const firstLine = getExcelLine(index, 0);
  if (firstLine !== "[" && firstLine !== "{") {
    const empty: ExcelRecordSpans = {
      isDictOfDicts: false,
      starts: new Uint32Array(0),
      ends: new Uint32Array(0),
      count: 0,
    };
    index.recordSpans = empty;
    return empty;
  }
  const isDictOfDicts = firstLine === "{" && isCanonicalDictOfDicts(index);
  if (firstLine === "{" && !isDictOfDicts) {
    const single: ExcelRecordSpans = {
      isDictOfDicts: false,
      starts: new Uint32Array([0]),
      ends: new Uint32Array([lineCount - 1]),
      count: 1,
    };
    index.recordSpans = single;
    return single;
  }

  const startsList: number[] = [];
  const endsList: number[] = [];
  const isList = firstLine === "[";
  const end = lineCount - 1;
  let idx = 1;
  while (idx < end) {
    const line = getExcelLine(index, idx);
    let closeA: string | null = null;
    let closeB: string | null = null;
    if (isList ? line === "  {" : line.startsWith('  "') && line.endsWith(": {")) {
      closeA = "  }";
      closeB = "  },";
    } else if (isList && line === "  [") {
      closeA = "  ]";
      closeB = "  ],";
    }
    if (closeA !== null && closeB !== null) {
      let closeIdx = end;
      for (let pos = idx + 1; pos < end; pos += 1) {
        const cand = getExcelLine(index, pos);
        if (cand === closeA || cand === closeB) {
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

  const spans: ExcelRecordSpans = {
    isDictOfDicts,
    starts: Uint32Array.from(startsList),
    ends: Uint32Array.from(endsList),
    count: startsList.length,
  };
  index.recordSpans = spans;
  return spans;
}

export function findRecordIndexForLine(spans: ExcelRecordSpans, lineIdx0: number): number {
  if (spans.count === 0) {
    return -1;
  }
  let lo = 0;
  let hi = spans.count;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if ((spans.starts[mid] ?? 0) <= lineIdx0) {
      lo = mid + 1;
    } else {
      hi = mid;
    }
  }
  const cand = lo - 1;
  if (cand >= 0 && lineIdx0 >= (spans.starts[cand] ?? 0) && lineIdx0 <= (spans.ends[cand] ?? -1)) {
    return cand;
  }
  return -1;
}

interface TopLevelScalar {
  readonly value: string;
  readonly isInt: boolean;
}

type SampledRecord = ReadonlyMap<string, TopLevelScalar | null>;

function anchorPriority(fieldName: string, hashRoots: ReadonlySet<string>): number {
  const isHash = hashRoots.has(fieldName) || isExplicitHashField(fieldName) ? 1 : 0;
  const lower = fieldName.toLowerCase();
  const tier =
    lower === "id"
      ? 0
      : lower.endsWith("id") || lower.endsWith("_id")
        ? 1
        : lower.endsWith("hash")
          ? 3
          : 2;
  return isHash * 10 + tier;
}

function compareAnchorFields(a: string, b: string, hashRoots: ReadonlySet<string>): number {
  const diff = anchorPriority(a, hashRoots) - anchorPriority(b, hashRoots);
  if (diff !== 0) {
    return diff;
  }
  return a < b ? -1 : a > b ? 1 : 0;
}

function isUniqueScalarColumn(rows: readonly SampledRecord[], column: string): boolean {
  const total = rows.length;
  const needed = 0.95 * total;
  const seen = new Set<string>();
  let missingCount = 0;
  let allPositiveInt = true;
  let hasOne = false;
  let missingIsAbsent = true;
  for (let i = 0; i < total; i += 1) {
    const row = rows[i]!;
    if (!row.has(column)) {
      missingCount += 1;
      if (missingCount > 1 && total - missingCount < needed) {
        return false;
      }
      continue;
    }
    const raw = row.get(column) ?? null;
    if (raw === null) {
      missingIsAbsent = false;
      missingCount += 1;
      if (missingCount > 1 && total - missingCount < needed) {
        return false;
      }
      continue;
    }
    if (!raw.isInt || !/^[1-9]\d*$/.test(raw.value)) {
      allPositiveInt = false;
    } else if (raw.value === "1") {
      hasOne = true;
    }
    if (seen.has(raw.value)) {
      return false;
    }
    seen.add(raw.value);
  }
  if (missingCount === 1 && missingIsAbsent && allPositiveInt && hasOne && seen.size >= 2) {
    seen.add("0");
  }
  return seen.size >= needed;
}

function isUniqueCompositeColumns(
  rows: readonly SampledRecord[],
  cols: readonly string[],
): boolean {
  const total = rows.length;
  const needed = 0.95 * total;
  const seen = new Set<string>();
  let missing = 0;
  for (let i = 0; i < total; i += 1) {
    const row = rows[i]!;
    const parts: string[] = [];
    let valid = true;
    for (const col of cols) {
      const val = row.get(col) ?? null;
      if (val === null) {
        valid = false;
        break;
      }
      parts.push(val.value);
    }
    if (!valid) {
      missing += 1;
      if (total - missing < needed) {
        return false;
      }
      continue;
    }
    const key = parts.join("\u0000");
    if (seen.has(key)) {
      return false;
    }
    seen.add(key);
  }
  return seen.size >= needed;
}

function extractHashRootFields(
  index: ExcelJsonIndex,
  hashLineNumbers: Int32Array | null,
): Set<string> {
  const roots = new Set<string>();
  if (hashLineNumbers === null || hashLineNumbers.length === 0 || index.lineCount === 0) {
    return roots;
  }
  for (let i = 0; i < hashLineNumbers.length; i += 1) {
    let idx = (hashLineNumbers[i] ?? 1) - 1;
    if (idx < 0 || idx >= index.lineCount) {
      continue;
    }
    while (idx >= 0) {
      const ln = getExcelLine(index, idx);
      if (ln.startsWith('    "')) {
        const endQuote = ln.indexOf('": ', 5);
        if (endQuote !== -1) {
          roots.add(ln.slice(5, endQuote));
        }
        break;
      }
      if (ln.startsWith("  ") && !ln.startsWith("    ")) {
        break;
      }
      idx -= 1;
    }
  }
  return roots;
}

function parseTopLevelFieldLine(
  line: string,
): { readonly key: string; readonly scalar: TopLevelScalar | null } | null {
  if (!line.startsWith('    "')) {
    return null;
  }
  let key: string;
  let rawVal: string;
  const fastSep = line.indexOf('": ', 5);
  if (
    fastSep !== -1 &&
    !line.slice(5, fastSep).includes("\\") &&
    !line.slice(5, fastSep).includes('"')
  ) {
    key = line.slice(5, fastSep);
    rawVal = line.slice(fastSep + 3);
  } else {
    let closeQuote = -1;
    for (let i = 5; i < line.length; i += 1) {
      const ch = line.charCodeAt(i);
      if (ch === 92) {
        i += 1;
        continue;
      }
      if (ch === 34) {
        closeQuote = i;
        break;
      }
    }
    if (closeQuote === -1 || !line.startsWith(": ", closeQuote + 1)) {
      return null;
    }
    try {
      const parsed: unknown = JSON.parse(line.slice(4, closeQuote + 1));
      if (typeof parsed !== "string") {
        return null;
      }
      key = parsed;
    } catch {
      return null;
    }
    rawVal = line.slice(closeQuote + 3);
  }
  return { key, scalar: extractTopLevelScalar(rawVal) };
}

function parseRecordTopLevelScalars(
  index: ExcelJsonIndex,
  startLine0: number,
  endLine0: number,
): SampledRecord | null {
  const firstLine = getExcelLine(index, startLine0);
  if (firstLine === "  {}" || firstLine === "  {},") {
    return new Map<string, TopLevelScalar | null>();
  }
  if (firstLine !== "  {") {
    return null;
  }
  const fields = new Map<string, TopLevelScalar | null>();
  for (let ln = startLine0 + 1; ln < endLine0; ln += 1) {
    const line = getExcelLine(index, ln);
    if (!line.startsWith('    "')) {
      continue;
    }
    const parsed = parseTopLevelFieldLine(line);
    if (parsed !== null) {
      fields.set(parsed.key, parsed.scalar);
    }
  }
  return fields;
}

function resolveIdField(
  index: ExcelJsonIndex,
  spans: ExcelRecordSpans,
  hashLineNumbers: Int32Array | null,
): string | null {
  const hasHashes = hashLineNumbers !== null && hashLineNumbers.length > 0;
  if (index.idFieldResolved && (!hasHashes || index.idFieldWithHashes)) {
    return index.idField;
  }
  index.idFieldResolved = true;
  index.idFieldWithHashes = hasHashes;
  if (spans.isDictOfDicts || spans.count === 0 || getExcelLine(index, 0) !== "[") {
    index.idField = null;
    return null;
  }
  const sampleIndices: number[] = [];
  if (spans.count <= 512) {
    for (let i = 0; i < spans.count; i += 1) {
      sampleIndices.push(i);
    }
  } else {
    for (let i = 0; i < 256; i += 1) {
      sampleIndices.push(i);
    }
    for (let i = spans.count - 256; i < spans.count; i += 1) {
      sampleIndices.push(i);
    }
  }
  const rows: SampledRecord[] = [];
  for (const recIdx of sampleIndices) {
    const obj = parseRecordTopLevelScalars(
      index,
      spans.starts[recIdx] ?? 0,
      spans.ends[recIdx] ?? 0,
    );
    if (obj !== null) {
      rows.push(obj);
    }
  }
  if (rows.length === 0) {
    index.idField = null;
    return null;
  }
  const hashRoots = extractHashRootFields(index, hashLineNumbers);
  const keySet = new Set<string>();
  for (const row of rows) {
    for (const key of row.keys()) {
      keySet.add(key);
    }
  }
  const orderedKeys = [...keySet].toSorted((a, b) => compareAnchorFields(a, b, hashRoots));
  const nonUnique: string[] = [];
  for (const key of orderedKeys) {
    if (hashRoots.has(key) || isExplicitHashField(key)) {
      continue;
    }
    if (isUniqueScalarColumn(rows, key)) {
      index.idField = key;
      return key;
    }
    nonUnique.push(key);
  }
  if (rows.length >= 2 && spans.count <= 5_000) {
    const minCov = 0.95 * rows.length;
    const ranked: Array<{ uniq: number; key: string }> = [];
    for (const key of nonUnique) {
      let cov = 0;
      const uniq = new Set<string>();
      for (const row of rows) {
        const val = row.get(key) ?? null;
        if (val !== null) {
          cov += 1;
          uniq.add(val.value);
        }
      }
      if (cov >= minCov && uniq.size > 1) {
        ranked.push({ uniq: uniq.size, key });
      }
    }
    ranked.sort((a, b) => {
      if (b.uniq !== a.uniq) {
        return b.uniq - a.uniq;
      }
      return compareAnchorFields(a.key, b.key, hashRoots);
    });
    const pool = ranked.slice(0, 10).map((item) => item.key);
    for (let i = 0; i < pool.length; i += 1) {
      for (let j = i + 1; j < pool.length; j += 1) {
        const cols = [pool[i]!, pool[j]!];
        if (isUniqueCompositeColumns(rows, cols)) {
          index.idField = cols.join(", ");
          return index.idField;
        }
      }
    }
    const pool3 = pool.slice(0, 6);
    for (let i = 0; i < pool3.length; i += 1) {
      for (let j = i + 1; j < pool3.length; j += 1) {
        for (let k = j + 1; k < pool3.length; k += 1) {
          const cols = [pool3[i]!, pool3[j]!, pool3[k]!];
          if (isUniqueCompositeColumns(rows, cols)) {
            index.idField = cols.join(", ");
            return index.idField;
          }
        }
      }
    }
  }
  index.idField = null;
  return null;
}

function extractDictOfDictsKey(firstLine: string): string | null {
  const trimmed = firstLine.trimStart();
  if (!trimmed.startsWith('"')) {
    return null;
  }
  const sep = trimmed.indexOf('": ', 1);
  if (sep === -1) {
    return null;
  }
  const rawKey = trimmed.slice(0, sep + 1);
  if (!rawKey.includes("\\")) {
    return rawKey.slice(1, -1);
  }
  try {
    const parsed: unknown = JSON.parse(rawKey);
    return typeof parsed === "string" ? parsed : null;
  } catch {
    return null;
  }
}

function extractTopLevelScalar(rawValueToken: string): TopLevelScalar | null {
  const token = rawValueToken.endsWith(",") ? rawValueToken.slice(0, -1) : rawValueToken;
  if (token.startsWith('"') && token.endsWith('"') && token.length >= 2) {
    if (!token.includes("\\")) {
      const inner = token.slice(1, -1);
      return inner.length > 0 ? { value: inner, isInt: false } : null;
    }
    try {
      const parsed: unknown = JSON.parse(token);
      return typeof parsed === "string" && parsed.length > 0
        ? { value: parsed, isInt: false }
        : null;
    } catch {
      return null;
    }
  }
  if (/^-?\d+$/.test(token)) {
    return { value: token === "-0" ? "0" : token, isInt: true };
  }
  return null;
}

export function resolveRecordStartLine(
  index: ExcelJsonIndex,
  rawRecordId: string,
  hashLineNumbers: Int32Array | null = null,
): number | null {
  const target = rawRecordId.trim().replace(/^#/, "").trim();
  if (target.length === 0 || index.lineCount === 0) {
    return null;
  }
  const spans = getRecordSpans(index);
  if (spans.count === 0) {
    return null;
  }
  if (spans.isDictOfDicts) {
    for (let i = 0; i < spans.count; i += 1) {
      const startLine0 = spans.starts[i] ?? 0;
      const key = extractDictOfDictsKey(getExcelLine(index, startLine0));
      if (key === target) {
        return startLine0 + 1;
      }
    }
    return null;
  }
  const idField = resolveIdField(index, spans, hashLineNumbers);
  if (idField === null) {
    return null;
  }
  const cols = idField.includes(", ") ? idField.split(", ") : [idField];
  if (cols.length === 1) {
    const prefix = `    ${JSON.stringify(cols[0])}: `;
    let missingIdx = -1;
    let missingCount = 0;
    let missingIsAbsent = true;
    let seenCount = 0;
    let hasOne = false;
    let allPositiveInt = true;
    for (let r = 0; r < spans.count; r += 1) {
      const s = spans.starts[r] ?? 0;
      const e = spans.ends[r] ?? s;
      let foundPresent = false;
      let foundScalar: TopLevelScalar | null = null;
      for (let ln = s + 1; ln < e; ln += 1) {
        const line = getExcelLine(index, ln);
        if (line.startsWith(prefix)) {
          foundPresent = true;
          foundScalar = extractTopLevelScalar(line.slice(prefix.length));
          break;
        }
      }
      if (foundScalar !== null && foundScalar.value === target) {
        return s + 1;
      }
      if (target === "0") {
        if (!foundPresent) {
          missingIdx = r;
          missingCount += 1;
        } else if (foundScalar === null) {
          missingIsAbsent = false;
          missingCount += 1;
        } else {
          seenCount += 1;
          if (!foundScalar.isInt || !/^[1-9]\d*$/.test(foundScalar.value)) {
            allPositiveInt = false;
          } else if (foundScalar.value === "1") {
            hasOne = true;
          }
        }
      }
    }
    if (
      target === "0" &&
      missingCount === 1 &&
      missingIsAbsent &&
      missingIdx >= 0 &&
      allPositiveInt &&
      hasOne &&
      seenCount >= 2
    ) {
      return (spans.starts[missingIdx] ?? 0) + 1;
    }
    return null;
  }

  const prefixes = cols.map((col) => `    ${JSON.stringify(col)}: `);
  for (let r = 0; r < spans.count; r += 1) {
    const s = spans.starts[r] ?? 0;
    const e = spans.ends[r] ?? s;
    const found = new Array<string | null>(cols.length).fill(null);
    let remaining = cols.length;
    for (let ln = s + 1; ln < e && remaining > 0; ln += 1) {
      const line = getExcelLine(index, ln);
      if (!line.startsWith('    "')) {
        continue;
      }
      for (let c = 0; c < prefixes.length; c += 1) {
        const p = prefixes[c]!;
        if (found[c] === null && line.startsWith(p)) {
          const scalar = extractTopLevelScalar(line.slice(p.length));
          found[c] = scalar !== null ? scalar.value : null;
          remaining -= 1;
          break;
        }
      }
    }
    if (found.every((part) => part !== null) && (found as string[]).join(", ") === target) {
      return s + 1;
    }
  }
  return null;
}

function advanceLineCursor(
  lineStarts: Uint32Array,
  lineCount: number,
  cursor: number,
  offset: number,
): number {
  let next = cursor;
  while (next + 1 < lineCount && (lineStarts[next + 1] ?? 0) <= offset) {
    next += 1;
  }
  return next;
}

function emptySearchResult(
  query: string,
  options: ExcelJsonSearchOptions,
  error: string | null = null,
): ExcelJsonSearchResult {
  return {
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
  };
}

function countMatchedRecords(index: ExcelJsonIndex, uniqueMatchedLines: Int32Array): number {
  if (uniqueMatchedLines.length === 0) {
    return 0;
  }
  const spans = getRecordSpans(index);
  if (spans.count === 0) {
    return 0;
  }
  let count = 0;
  let lastRec = -2;
  let spanCursor = 0;
  for (let i = 0; i < uniqueMatchedLines.length; i += 1) {
    const ln = uniqueMatchedLines[i] ?? 0;
    while (spanCursor < spans.count && (spans.ends[spanCursor] ?? 0) < ln) {
      spanCursor += 1;
    }
    if (
      spanCursor < spans.count &&
      ln >= (spans.starts[spanCursor] ?? 0) &&
      ln <= (spans.ends[spanCursor] ?? 0)
    ) {
      if (spanCursor !== lastRec) {
        count += 1;
        lastRec = spanCursor;
      }
    }
  }
  return count;
}

export function searchExcelJson(
  index: ExcelJsonIndex,
  query: string,
  options: ExcelJsonSearchOptions,
): ExcelJsonSearchResult {
  if (query.length === 0 || index.lineCount === 0) {
    return emptySearchResult(query, options);
  }

  const lineStarts = index.lineStarts;
  const lineCount = index.lineCount;
  const matchLinesList: number[] = [];
  const matchColsList: number[] = [];
  const matchLensList: number[] = [];
  const uniqueLinesList: number[] = [];
  let matchesCapped = false;
  let lastUniqueLine = -1;
  let lineCursor = 0;

  if (options.regex) {
    let re: RegExp;
    try {
      re = new RegExp(query, options.caseSensitive ? "gm" : "gim");
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Invalid regular expression";
      return emptySearchResult(query, options, msg);
    }
    const content = index.content;
    const contentLen = content.length;
    const effectiveLen = (lineStarts[lineCount] ?? contentLen + 1) - 1;
    let m: RegExpExecArray | null;
    while ((m = re.exec(content)) !== null) {
      const hitPos = m.index;
      const rawMatchLen = m[0].length;
      if (hitPos > effectiveLen || (hitPos === effectiveLen && rawMatchLen > 0)) {
        break;
      }
      lineCursor = advanceLineCursor(lineStarts, lineCount, lineCursor, hitPos);
      const lineStart = lineStarts[lineCursor] ?? 0;
      const lineEnd = (lineStarts[lineCursor + 1] ?? contentLen + 1) - 1;
      const clampedLen = Math.max(0, Math.min(rawMatchLen, lineEnd - hitPos));

      if (lineCursor !== lastUniqueLine) {
        uniqueLinesList.push(lineCursor);
        lastUniqueLine = lineCursor;
      }

      if (!matchesCapped) {
        if (matchLinesList.length >= MAX_TRACKED_MATCHES) {
          matchesCapped = true;
          if (hitPos === effectiveLen) {
            break;
          }
          const nextLineStart = lineStarts[lineCursor + 1] ?? contentLen + 1;
          re.lastIndex = Math.max(re.lastIndex, nextLineStart);
          continue;
        }
        matchLinesList.push(lineCursor);
        matchColsList.push(hitPos - lineStart);
        matchLensList.push(clampedLen);
      } else {
        if (hitPos === effectiveLen) {
          break;
        }
        const nextLineStart = lineStarts[lineCursor + 1] ?? contentLen + 1;
        re.lastIndex = Math.max(re.lastIndex, nextLineStart);
        continue;
      }

      if (hitPos === effectiveLen) {
        break;
      }
      if (rawMatchLen === 0) {
        re.lastIndex = hitPos + 1;
        if (re.lastIndex > effectiveLen) {
          break;
        }
      }
    }
  } else {
    const haystack = options.caseSensitive ? index.content : getRawLower(index);
    const needle = options.caseSensitive ? query : query.toLowerCase();
    const needleLen = needle.length;
    const contentEnd = (lineStarts[lineCount] ?? haystack.length + 1) - 1;
    let pos = haystack.indexOf(needle, 0);
    while (pos !== -1 && pos < contentEnd) {
      lineCursor = advanceLineCursor(lineStarts, lineCount, lineCursor, pos);
      const lineStart = lineStarts[lineCursor] ?? 0;
      const lineEnd = (lineStarts[lineCursor + 1] ?? contentEnd + 1) - 1;
      const clampedLen = Math.max(1, Math.min(needleLen, lineEnd - pos));

      if (lineCursor !== lastUniqueLine) {
        uniqueLinesList.push(lineCursor);
        lastUniqueLine = lineCursor;
      }

      if (!matchesCapped) {
        if (matchLinesList.length >= MAX_TRACKED_MATCHES) {
          matchesCapped = true;
          pos = haystack.indexOf(needle, lineEnd + 1);
          continue;
        }
        matchLinesList.push(lineCursor);
        matchColsList.push(pos - lineStart);
        matchLensList.push(clampedLen);
        pos = haystack.indexOf(needle, pos + needleLen);
      } else {
        pos = haystack.indexOf(needle, lineEnd + 1);
      }
    }
  }

  const uniqueMatchedLines = Int32Array.from(uniqueLinesList);
  const matchedRecordCount = countMatchedRecords(index, uniqueMatchedLines);
  return {
    query,
    caseSensitive: options.caseSensitive,
    regex: options.regex,
    error: null,
    totalMatches: matchLinesList.length,
    matchesCapped,
    matchLines: Int32Array.from(matchLinesList),
    matchCols: Uint32Array.from(matchColsList),
    matchLens: Uint32Array.from(matchLensList),
    uniqueMatchedLines,
    matchedRecordCount,
  };
}

function lowerBoundInt32(arr: Int32Array, target: number): number {
  let lo = 0;
  let hi = arr.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if ((arr[mid] ?? 0) < target) {
      lo = mid + 1;
    } else {
      hi = mid;
    }
  }
  return lo;
}

export function getLineMatchSpans(
  lineText: string,
  lineIdx0: number,
  search: ExcelJsonSearchResult | null,
  activeMatchIdx: number,
): readonly LineMatchSpan[] {
  if (search === null || search.query.length === 0 || search.error !== null) {
    return [];
  }
  const matchLines = search.matchLines;
  const startIdx = lowerBoundInt32(matchLines, lineIdx0);
  if (startIdx < matchLines.length && matchLines[startIdx] === lineIdx0) {
    const spans: LineMatchSpan[] = [];
    for (let i = startIdx; i < matchLines.length && matchLines[i] === lineIdx0; i += 1) {
      const col = search.matchCols[i] ?? 0;
      const len = search.matchLens[i] ?? 0;
      if (len > 0) {
        spans.push({
          start: col,
          end: col + len,
          active: i === activeMatchIdx,
        });
      }
    }
    return spans;
  }
  if (!search.matchesCapped) {
    return [];
  }
  const spans: LineMatchSpan[] = [];
  if (search.regex) {
    try {
      const re = new RegExp(search.query, search.caseSensitive ? "g" : "gi");
      let m: RegExpExecArray | null;
      while ((m = re.exec(lineText)) !== null && spans.length < 64) {
        if (m[0].length > 0) {
          spans.push({ start: m.index, end: m.index + m[0].length, active: false });
        } else {
          re.lastIndex = m.index + 1;
          if (re.lastIndex > lineText.length) {
            break;
          }
        }
      }
    } catch {
      return [];
    }
  } else {
    const hay = search.caseSensitive ? lineText : lineText.toLowerCase();
    const needle = search.caseSensitive ? search.query : search.query.toLowerCase();
    let pos = hay.indexOf(needle, 0);
    while (pos !== -1 && spans.length < 64) {
      spans.push({ start: pos, end: pos + needle.length, active: false });
      pos = hay.indexOf(needle, pos + needle.length);
    }
  }
  return spans;
}

export function buildDisplayProjection(
  index: ExcelJsonIndex,
  search: ExcelJsonSearchResult | null,
  mode: ExcelJsonFilterMode,
): ExcelDisplayProjection {
  if (mode === "all" || search === null || search.query.length === 0 || search.error !== null) {
    return {
      mode: "all",
      rowCount: index.lineCount,
      rows: null,
    };
  }
  if (mode === "lines") {
    return {
      mode: "lines",
      rowCount: search.uniqueMatchedLines.length,
      rows: search.uniqueMatchedLines,
    };
  }

  const matched = search.uniqueMatchedLines;
  if (matched.length === 0) {
    return {
      mode: "records",
      rowCount: 0,
      rows: new Int32Array(0),
    };
  }
  const spans = getRecordSpans(index);
  const ranges: Array<{ start: number; end: number }> = [];
  let spanCursor = 0;
  for (let i = 0; i < matched.length; i += 1) {
    const ln = matched[i] ?? 0;
    while (spanCursor < spans.count && (spans.ends[spanCursor] ?? 0) < ln) {
      spanCursor += 1;
    }
    if (
      spanCursor >= spans.count ||
      ln < (spans.starts[spanCursor] ?? 0) ||
      ln > (spans.ends[spanCursor] ?? 0)
    ) {
      continue;
    }
    const segStart = spans.starts[spanCursor] ?? ln;
    const segEnd = spans.ends[spanCursor] ?? ln;
    const prev = ranges[ranges.length - 1];
    if (prev !== undefined && segStart <= prev.end + 1) {
      if (segEnd > prev.end) {
        prev.end = segEnd;
      }
    } else {
      ranges.push({ start: segStart, end: segEnd });
    }
  }

  let totalRows = 0;
  for (let i = 0; i < ranges.length; i += 1) {
    const range = ranges[i]!;
    if (i > 0) {
      totalRows += 1;
    }
    totalRows += range.end - range.start + 1;
  }
  const out = new Int32Array(totalRows);
  let outPos = 0;
  for (let i = 0; i < ranges.length; i += 1) {
    const range = ranges[i]!;
    if (i > 0) {
      const prev = ranges[i - 1]!;
      out[outPos] = -(range.start - prev.end - 1);
      outPos += 1;
    }
    for (let ln = range.start; ln <= range.end; ln += 1) {
      out[outPos] = ln;
      outPos += 1;
    }
  }
  return {
    mode: "records",
    rowCount: out.length,
    rows: out,
  };
}

export function findDisplayRowForLine(
  projection: ExcelDisplayProjection,
  lineIdx0: number,
): number {
  if (projection.rows === null) {
    return lineIdx0 >= 0 && lineIdx0 < projection.rowCount ? lineIdx0 : -1;
  }
  const rows = projection.rows;
  let lo = 0;
  let hi = rows.length - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >>> 1;
    let probe = mid;
    let val = rows[probe] ?? -1;
    if (val < 0) {
      if (probe + 1 <= hi) {
        probe += 1;
        val = rows[probe] ?? -1;
      } else if (probe - 1 >= lo) {
        probe -= 1;
        val = rows[probe] ?? -1;
      } else {
        return -1;
      }
    }
    if (val === lineIdx0) {
      return probe;
    }
    if (val < lineIdx0) {
      lo = probe + 1;
    } else {
      hi = probe - 1;
    }
  }
  return -1;
}
