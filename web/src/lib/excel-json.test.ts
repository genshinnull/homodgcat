import { describe, expect, it } from "vitest";

import {
  parseCanonicalJsonLine,
  reconstructTextFromDiffBlocks,
  shouldInlineAnnotation,
  splitTokenWithHighlights,
} from "@/lib/excel-json.ts";

describe("excel-json", () => {
  it("parses key-value lines with numbers, strings, booleans, and punctuation", () => {
    expect(parseCanonicalJsonLine('    "nameTextMapHash": 2361005188,')).toEqual({
      indent: "    ",
      keyToken: '"nameTextMapHash"',
      colon: ": ",
      valueToken: "2361005188",
      valueKind: "number",
      trailingComma: ",",
    });

    expect(parseCanonicalJsonLine('    "icon": "UI_ItemIcon_220033",')).toEqual({
      indent: "    ",
      keyToken: '"icon"',
      colon: ": ",
      valueToken: '"UI_ItemIcon_220033"',
      valueKind: "string",
      trailingComma: ",",
    });

    expect(parseCanonicalJsonLine('    "closeBagAfterUsed": true,')).toEqual({
      indent: "    ",
      keyToken: '"closeBagAfterUsed"',
      colon: ": ",
      valueToken: "true",
      valueKind: "keyword",
      trailingComma: ",",
    });

    expect(parseCanonicalJsonLine('    "itemUse": [')).toEqual({
      indent: "    ",
      keyToken: '"itemUse"',
      colon: ": ",
      valueToken: "[",
      valueKind: "punct",
      trailingComma: "",
    });
  });

  it("parses standalone array items and braces", () => {
    expect(parseCanonicalJsonLine("  },")).toEqual({
      indent: "  ",
      keyToken: null,
      colon: "",
      valueToken: "}",
      valueKind: "punct",
      trailingComma: ",",
    });

    expect(parseCanonicalJsonLine("      1604684216,")).toEqual({
      indent: "      ",
      keyToken: null,
      colon: "",
      valueToken: "1604684216",
      valueKind: "number",
      trailingComma: ",",
    });
  });

  it("inlines short single-line and unresolved annotations while expanding long or multiline ones", () => {
    expect(shouldInlineAnnotation("化种匣", "Seed Dispensary", true)).toBe(true);
    expect(shouldInlineAnnotation("化种匣", null, false)).toBe(true);
    expect(shouldInlineAnnotation("化种匣", null, true)).toBe(true);
    expect(shouldInlineAnnotation(null, "Seed Dispensary", true)).toBe(true);
    expect(shouldInlineAnnotation(null, null, true)).toBe(true);
    expect(shouldInlineAnnotation(null, null, false)).toBe(true);
    expect(shouldInlineAnnotation("Line 1\nLine 2", null, false)).toBe(false);
    expect(shouldInlineAnnotation("Line 1\nLine 2", null, true)).toBe(false);
    expect(shouldInlineAnnotation(null, "Line 1\nLine 2", true)).toBe(false);
    expect(shouldInlineAnnotation("A".repeat(70), null, false)).toBe(false);
    expect(shouldInlineAnnotation("A".repeat(55), null, true)).toBe(false);
    expect(shouldInlineAnnotation("Short", "B".repeat(75), true)).toBe(false);
  });

  it("reconstructs new and old text from diff blocks", () => {
    const blocks = [
      { kind: "equal" as const, text: "Line 1" },
      {
        kind: "replace" as const,
        segments: [
          { op: "equal" as const, text: "ATK +" },
          { op: "delete" as const, text: "10%" },
          { op: "insert" as const, text: "15%" },
        ],
      },
      { kind: "delete" as const, text: "Removed line" },
      { kind: "insert" as const, text: "Added line" },
    ];
    expect(reconstructTextFromDiffBlocks(blocks, "new")).toBe("Line 1\nATK +15%\nAdded line");
    expect(reconstructTextFromDiffBlocks(blocks, "old")).toBe("Line 1\nATK +10%\nRemoved line");
  });

  it("splits syntax tokens against line-level match spans preserving active state", () => {
    const spans = [
      { start: 6, end: 10, active: false },
      { start: 18, end: 24, active: true },
    ];
    expect(splitTokenWithHighlights('"nameTextMapHash"', 4, spans)).toEqual([
      { text: '"n', hit: false, active: false },
      { text: "ameT", hit: true, active: false },
      { text: "extMapHa", hit: false, active: false },
      { text: 'sh"', hit: true, active: true },
    ]);
    expect(splitTokenWithHighlights("2361005188", 23, spans)).toEqual([
      { text: "2", hit: true, active: true },
      { text: "361005188", hit: false, active: false },
    ]);
    expect(splitTokenWithHighlights(",", 33, spans)).toEqual([
      { text: ",", hit: false, active: false },
    ]);
  });
});
