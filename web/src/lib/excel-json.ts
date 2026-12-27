import type { JsonValueKind } from "@/lib/excel-format.ts";
import type { DiffBlock } from "@/lib/text-render.ts";

export type LineMatchSpan = Readonly<{ start: number; end: number; active: boolean }>;
const LINE_RE = /^(\s*)(?:("(?:[^"\\]|\\.)*")(: ))?(.*?)(,?)$/;
const NUM_RE = /^-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?$/;
const classify = (tok: string): JsonValueKind =>
  tok.startsWith('"') && tok.endsWith('"') && tok.length >= 2
    ? "string"
    : NUM_RE.test(tok)
      ? "number"
      : tok === "true" || tok === "false" || tok === "null"
        ? "keyword"
        : "punct";

export function parseCanonicalJsonLine(line: string) {
  const [, indent = "", keyToken = null, colon = "", valueToken = "", trailingComma = ""] =
    LINE_RE.exec(line) ?? [];
  return { indent, keyToken, colon, valueToken, valueKind: classify(valueToken), trailingComma };
}

function visualCols(text: string): number {
  let cols = 0;
  for (let i = 0; i < text.length; i += 1) {
    const c = text.charCodeAt(i);
    cols +=
      (c >= 0x1100 && c <= 0x115f) ||
      (c >= 0x2e80 && c <= 0xa4cf) ||
      (c >= 0xac00 && c <= 0xd7a3) ||
      (c >= 0xf900 && c <= 0xfaff) ||
      (c >= 0xfe10 && c <= 0xfe6f) ||
      (c >= 0xff01 && c <= 0xff60) ||
      (c >= 0xffe0 && c <= 0xffe6)
        ? 2
        : 1;
  }
  return cols;
}

const inlineLen = (t?: string | null) => (t == null ? 24 : t.includes("\n") ? null : t.length);
const inlineCols = (t?: string | null) =>
  t == null ? 24 : t.includes("\n") ? null : visualCols(t);
export function shouldInlineAnnotation(
  p?: string | null,
  s?: string | null,
  hasSec = false,
  vpWidth?: number,
  lineChars = 24,
  gutterChars = 3,
) {
  const [pl, sl] = [inlineLen(p), hasSec ? inlineLen(s) : 0];
  if (pl === null || sl === null || pl + sl > (hasSec ? 72 : 64)) return false;
  if (vpWidth === undefined) return true;
  const [pc, sc] = [inlineCols(p), hasSec ? inlineCols(s) : 0];
  if (pc === null || sc === null) return false;
  const gutterPx = (Math.max(2, gutterChars) + 0.25) * 7.2;
  const linePx = Math.max(0, lineChars) * 7.2;
  const annPx = (pc + sc + (hasSec ? 10 : 0)) * 6.5;
  return gutterPx + linePx + annPx + 30 <= vpWidth;
}

export function splitTokenWithHighlights(
  token: string,
  startCol: number,
  matches: readonly LineMatchSpan[],
) {
  const endCol = startCol + token.length;
  if (!token || !matches.some((m) => m.end > startCol && m.start < endCol))
    return [{ text: token, hit: false, active: false }];
  const out: Array<Readonly<{ text: string; hit: boolean; active: boolean }>> = [];
  const seg = (a: number, b: number, hit: boolean, active = false) =>
    b > a && out.push({ text: token.slice(a - startCol, b - startCol), hit, active });
  let cur = startCol;
  for (const m of matches) {
    if (m.end <= cur) continue;
    if (m.start >= endCol) break;
    const [s, e] = [Math.max(cur, m.start), Math.min(endCol, m.end)];
    seg(cur, s, false);
    if (seg(s, e, true, m.active)) cur = e;
  }
  seg(cur, endCol, false);
  return out;
}

export function reconstructTextFromDiffBlocks(
  blocks: readonly DiffBlock[],
  side: "new" | "old" = "new",
): string {
  const keep = side === "new" ? "insert" : "delete";
  return blocks
    .flatMap((b) =>
      b.kind === "equal" || b.kind === keep
        ? [b.text]
        : b.kind === "replace"
          ? [
              b.segments
                .filter((s) => s.op === "equal" || s.op === keep)
                .map((s) => s.text)
                .join(""),
            ]
          : [],
    )
    .join("\n");
}
