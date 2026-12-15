import type {
  DiffDeleteBlock,
  DiffEqualBlock,
  DiffInsertBlock,
  DiffReplaceBlock,
} from "@/generated/types";

type ExcelDiffBlock = DiffEqualBlock | DiffDeleteBlock | DiffInsertBlock | DiffReplaceBlock;

interface CanonicalJsonLineParts {
  readonly indent: string;
  readonly keyToken: string | null;
  readonly colon: string;
  readonly valueToken: string;
  readonly valueKind: "string" | "number" | "keyword" | "punct";
  readonly trailingComma: string;
}

const KEY_LINE_RE = /^(\s*)("(?:[^"\\]|\\.)*")(: )(.*)$/;
const PURE_INDENT_RE = /^(\s*)(.*)$/;
const NUMBER_TOKEN_RE = /^-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?$/;

function classifyJsonValue(token: string): CanonicalJsonLineParts["valueKind"] {
  if (token.startsWith('"') && token.endsWith('"') && token.length >= 2) {
    return "string";
  }
  if (NUMBER_TOKEN_RE.test(token)) {
    return "number";
  }
  if (token === "true" || token === "false" || token === "null") {
    return "keyword";
  }
  return "punct";
}

export function parseCanonicalJsonLine(line: string): CanonicalJsonLineParts {
  const keyMatch = KEY_LINE_RE.exec(line);
  if (keyMatch !== null) {
    const indent = keyMatch[1] ?? "";
    const keyToken = keyMatch[2] ?? "";
    const colon = keyMatch[3] ?? ": ";
    const rawValue = keyMatch[4] ?? "";
    const hasComma = rawValue.endsWith(",");
    const valueToken = hasComma ? rawValue.slice(0, -1) : rawValue;
    return {
      indent,
      keyToken,
      colon,
      valueToken,
      valueKind: classifyJsonValue(valueToken),
      trailingComma: hasComma ? "," : "",
    };
  }
  const plainMatch = PURE_INDENT_RE.exec(line);
  const indent = plainMatch?.[1] ?? "";
  const rest = plainMatch?.[2] ?? line;
  const hasComma = rest.endsWith(",");
  const valueToken = hasComma ? rest.slice(0, -1) : rest;
  return {
    indent,
    keyToken: null,
    colon: "",
    valueToken,
    valueKind: classifyJsonValue(valueToken),
    trailingComma: hasComma ? "," : "",
  };
}

const MAX_INLINE_SINGLE_LENGTH = 64;
const MAX_INLINE_BILINGUAL_LENGTH = 72;
const UNRESOLVED_PLACEHOLDER_LENGTH = 24;

function inlineSegmentLength(text: string | null | undefined): number | null {
  if (text === null || text === undefined) {
    return UNRESOLVED_PLACEHOLDER_LENGTH;
  }
  if (text.includes("\n")) {
    return null;
  }
  return text.length;
}

export function shouldInlineAnnotation(
  primaryText: string | null | undefined,
  secondaryText: string | null | undefined,
  hasSecondary: boolean,
): boolean {
  const primaryLen = inlineSegmentLength(primaryText);
  if (primaryLen === null) {
    return false;
  }
  if (hasSecondary) {
    const secondaryLen = inlineSegmentLength(secondaryText);
    if (secondaryLen === null) {
      return false;
    }
    return primaryLen + secondaryLen <= MAX_INLINE_BILINGUAL_LENGTH;
  }
  return primaryLen <= MAX_INLINE_SINGLE_LENGTH;
}

export interface LineMatchSpan {
  readonly start: number;
  readonly end: number;
  readonly active: boolean;
}

export interface HighlightedSegment {
  readonly text: string;
  readonly hit: boolean;
  readonly active: boolean;
}

export function splitTokenWithHighlights(
  token: string,
  tokenStartCol: number,
  matches: readonly LineMatchSpan[],
): readonly HighlightedSegment[] {
  if (token.length === 0 || matches.length === 0) {
    return [{ text: token, hit: false, active: false }];
  }
  const tokenEndCol = tokenStartCol + token.length;
  let hasOverlap = false;
  for (const m of matches) {
    if (m.end > tokenStartCol && m.start < tokenEndCol) {
      hasOverlap = true;
      break;
    }
  }
  if (!hasOverlap) {
    return [{ text: token, hit: false, active: false }];
  }
  const out: HighlightedSegment[] = [];
  let cursor = tokenStartCol;
  for (const m of matches) {
    if (m.end <= cursor) {
      continue;
    }
    if (m.start >= tokenEndCol) {
      break;
    }
    const segStart = Math.max(cursor, m.start);
    const segEnd = Math.min(tokenEndCol, m.end);
    if (segStart > cursor) {
      out.push({
        text: token.slice(cursor - tokenStartCol, segStart - tokenStartCol),
        hit: false,
        active: false,
      });
    }
    if (segEnd > segStart) {
      out.push({
        text: token.slice(segStart - tokenStartCol, segEnd - tokenStartCol),
        hit: true,
        active: m.active,
      });
      cursor = segEnd;
    }
  }
  if (cursor < tokenEndCol) {
    out.push({
      text: token.slice(cursor - tokenStartCol),
      hit: false,
      active: false,
    });
  }
  return out;
}

export function reconstructTextFromDiffBlocks(
  blocks: readonly ExcelDiffBlock[],
  side: "new" | "old" = "new",
): string {
  const lines: string[] = [];
  for (const block of blocks) {
    if (block.kind === "equal") {
      lines.push(block.text);
    } else if (block.kind === "insert") {
      if (side === "new") {
        lines.push(block.text);
      }
    } else if (block.kind === "delete") {
      if (side === "old") {
        lines.push(block.text);
      }
    } else {
      let line = "";
      for (const seg of block.segments) {
        if (seg.op === "equal") {
          line += seg.text;
        } else if (seg.op === "insert" && side === "new") {
          line += seg.text;
        } else if (seg.op === "delete" && side === "old") {
          line += seg.text;
        }
      }
      lines.push(line);
    }
  }
  return lines.join("\n");
}
