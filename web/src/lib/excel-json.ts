import type {
  DiffDeleteBlock,
  DiffEqualBlock,
  DiffInsertBlock,
  DiffReplaceBlock,
} from "@/generated/types";
import type { JsonValueKind } from "@/lib/excel-format.ts";

type ExcelDiffBlock = DiffEqualBlock | DiffDeleteBlock | DiffInsertBlock | DiffReplaceBlock;

export interface LineMatchSpan {
  readonly start: number;
  readonly end: number;
  readonly active: boolean;
}

const KEY_LINE_RE = /^(\s*)("(?:[^"\\]|\\.)*")(: )(.*)$/;
const NUMBER_TOKEN_RE = /^-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?$/;

function classifyJsonValue(token: string): JsonValueKind {
  if (token.startsWith('"') && token.endsWith('"') && token.length >= 2) return "string";
  if (NUMBER_TOKEN_RE.test(token)) return "number";
  if (token === "true" || token === "false" || token === "null") return "keyword";
  return "punct";
}

export function parseCanonicalJsonLine(line: string) {
  const km = KEY_LINE_RE.exec(line);
  const pm = km ? null : /^(\s*)(.*)$/.exec(line);
  const raw = km ? (km[4] ?? "") : (pm?.[2] ?? line);
  const hasComma = raw.endsWith(",");
  const valueToken = hasComma ? raw.slice(0, -1) : raw;
  return {
    indent: km ? (km[1] ?? "") : (pm?.[1] ?? ""),
    keyToken: km ? (km[2] ?? "") : null,
    colon: km ? (km[3] ?? ": ") : "",
    valueToken,
    valueKind: classifyJsonValue(valueToken),
    trailingComma: hasComma ? "," : "",
  };
}

const inlineLen = (text: string | null | undefined): number | null =>
  text == null ? 24 : text.includes("\n") ? null : text.length;

export function shouldInlineAnnotation(
  primaryText: string | null | undefined,
  secondaryText: string | null | undefined,
  hasSecondary: boolean,
): boolean {
  const pLen = inlineLen(primaryText);
  if (pLen === null) return false;
  if (!hasSecondary) return pLen <= 64;
  const sLen = inlineLen(secondaryText);
  return sLen !== null && pLen + sLen <= 72;
}

export function splitTokenWithHighlights(
  token: string,
  tokenStartCol: number,
  matches: readonly LineMatchSpan[],
) {
  const endCol = tokenStartCol + token.length;
  if (!token || !matches.some((m) => m.end > tokenStartCol && m.start < endCol)) {
    return [{ text: token, hit: false, active: false }];
  }
  const out: Array<{ readonly text: string; readonly hit: boolean; readonly active: boolean }> = [];
  let cursor = tokenStartCol;
  for (const m of matches) {
    if (m.end <= cursor) continue;
    if (m.start >= endCol) break;
    const s = Math.max(cursor, m.start);
    const e = Math.min(endCol, m.end);
    if (s > cursor)
      out.push({
        text: token.slice(cursor - tokenStartCol, s - tokenStartCol),
        hit: false,
        active: false,
      });
    if (e > s) {
      out.push({
        text: token.slice(s - tokenStartCol, e - tokenStartCol),
        hit: true,
        active: m.active,
      });
      cursor = e;
    }
  }
  if (cursor < endCol)
    out.push({ text: token.slice(cursor - tokenStartCol), hit: false, active: false });
  return out;
}

export function reconstructTextFromDiffBlocks(
  blocks: readonly ExcelDiffBlock[],
  side: "new" | "old" = "new",
): string {
  const keepOp = side === "new" ? "insert" : "delete";
  return blocks
    .flatMap((b) =>
      b.kind === "equal" || b.kind === keepOp
        ? [b.text]
        : b.kind === "replace"
          ? [
              b.segments
                .filter((s) => s.op === "equal" || s.op === keepOp)
                .map((s) => s.text)
                .join(""),
            ]
          : [],
    )
    .join("\n");
}
