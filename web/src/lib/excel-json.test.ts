import { it } from "vitest";

import * as ej from "@/lib/excel-json.ts";
import { del, eq, ins, is, rep, rows, same } from "@/test-helpers.ts";

const LN =
  '    "nameTextMapHash": 2361005188,|    |"nameTextMapHash"|: |2361005188|number|,;    "icon": "UI_ItemIcon_220033",|    |"icon"|: |"UI_ItemIcon_220033"|string|,;    "closeBagAfterUsed": true,|    |"closeBagAfterUsed"|: |true|keyword|,;    "itemUse": [|    |"itemUse"|: |[|punct|;  },|  |||}|punct|,;      1604684216,|      |||1604684216|number|,';
it.each(rows(LN))("parses line #%#", (row) => {
  const [line = "", indent = "", k, colon = "", val = "", kind = "", comma = ""] = row.split("|");
  const g = ej.parseCanonicalJsonLine(line);
  const got = [g.indent, g.keyToken, g.colon, g.valueToken, g.valueKind, g.trailingComma];
  same(got, [indent, k || null, colon, val, kind, comma]);
});

const INL = `化种匣|Seed Dispensary|1|1;化种匣||0|1;化种匣||1|1;|Seed Dispensary|1|1;||1|1;||0|1;Line 1\nLine 2||0|0;Line 1\nLine 2||1|0;|Line 1\nLine 2|1|0;${"A".repeat(70)}||0|0;${"A".repeat(55)}||1|0;Short|${"B".repeat(75)}|1|0`;
it.each(rows(INL))("shouldInlineAnnotation #%#", (row) => {
  const [p, s, bi, exp] = row.split("|");
  is(ej.shouldInlineAnnotation(p || null, s || null, bi === "1"), exp === "1");
});

it("inlines short CJK/ASCII annotations that fit viewport and stacks overflowing or bilingual ones", () => {
  is(ej.shouldInlineAnnotation("聪慧的", null, false, 406, 30, 4), true);
  is(ej.shouldInlineAnnotation("聪慧的", null, false, 356, 30, 4), true);
  is(ej.shouldInlineAnnotation("聪慧的", null, false, 326, 30, 4), true);
  is(ej.shouldInlineAnnotation("聪慧的旅人", null, false, 326, 30, 4), false);
  is(ej.shouldInlineAnnotation("聪慧的旅人", null, false, 406, 30, 4), true);
  is(ej.shouldInlineAnnotation("聪慧的", null, false, 360), true);
  is(
    ej.shouldInlineAnnotation(
      "在靖妖傩舞状态下，魈造成的所有伤害提高5%。",
      null,
      false,
      406,
      30,
      4,
    ),
    false,
  );
  is(ej.shouldInlineAnnotation("化种匣", "Seed Dispensary", true, 360, 24, 3), false);
  is(ej.shouldInlineAnnotation("化种匣", "Seed Dispensary", true, 406, 24, 3), false);
  is(ej.shouldInlineAnnotation("空", "Aether", true, 406, 17, 3), true);
  is(ej.shouldInlineAnnotation("化种匣", "Seed Dispensary", true, 640, 24, 3), true);
  is(ej.shouldInlineAnnotation("化种匣", null, false, 1024, 30, 4), true);
});

it("reconstructs diff text and splits syntax tokens against match spans", () => {
  const r = rep(["equal", "ATK +"], ["delete", "10%"], ["insert", "15%"]);
  const blks = [eq("Line 1"), r, del("Removed line"), ins("Added line")];
  is(ej.reconstructTextFromDiffBlocks(blks, "new"), "Line 1\nATK +15%\nAdded line");
  is(ej.reconstructTextFromDiffBlocks(blks, "old"), "Line 1\nATK +10%\nRemoved line");
  const spans = [
    { start: 6, end: 10, active: false },
    { start: 18, end: 24, active: true },
  ];
  const tk = (text: string, h: number, a: number) => ({ text, hit: !!h, active: !!a });
  const sp = ej.splitTokenWithHighlights;
  const t1 = [tk('"n', 0, 0), tk("ameT", 1, 0), tk("extMapHa", 0, 0), tk('sh"', 1, 1)];
  same(sp('"nameTextMapHash"', 4, spans), t1);
  same(sp("2361005188", 23, spans), [tk("2", 1, 1), tk("361005188", 0, 0)]);
  same(sp(",", 33, spans), [tk(",", 0, 0)]);
});
