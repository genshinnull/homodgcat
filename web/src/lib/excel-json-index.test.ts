import { expect, it } from "vitest";

import * as eji from "@/lib/excel-json-index.ts";
import { is, same } from "@/test-helpers.ts";

const j2 = (v: unknown) => JSON.stringify(v, null, 2);
const LIST = j2([
  { id: 10000089, nameTextMapHash: 3691581018, skillDepotId: 8901, tags: ["HYDRO", "FONTAINE"] },
  { id: 10000046, nameTextMapHash: 1940919994, skillDepotId: 4601, tags: ["PYRO", "LIYUE"] },
  { id: 10000005, nameTextMapHash: 1111111111, skillDepotId: 504 },
]);
const DOD = j2({
  AVATAR_FURINA: { nameTextMapHash: 3691581018, element: "Hydro" },
  AVATAR_HUTAO: { nameTextMapHash: 1940919994, element: "Pyro" },
});
type Idx = ReturnType<typeof eji.buildExcelJsonIndex>;
const srch = (i: Idx, q: string, cs = false, re = false) =>
  eji.searchExcelJson(i, q, { caseSensitive: cs, regex: re });
const res = (i: Idx, qs: string[], h?: Int32Array) =>
  qs.map((q) => eji.resolveRecordStartLine(i, q, h));

it("indexes lines without split allocation, handling CRLF, trailing newline, and empty input", () => {
  const idx = eji.buildExcelJsonIndex('[\r\n  {\r\n    "id": 1\r\n  }\r\n]\n');
  is(idx.lineCount, 5);
  const got = [0, 1, 2, 3, 4, 5].map((n) => eji.getExcelLine(idx, n));
  same(got, ["[", "  {", '    "id": 1', "  }", "]", ""]);
  const empty = eji.buildExcelJsonIndex("");
  same([empty.lineCount, eji.getExcelLine(empty, 0)], [0, ""]);
});

it("extracts spans and resolves list, dict-of-dicts, composite, and hash-first IDs", () => {
  const lIdx = eji.buildExcelJsonIndex(LIST);
  const sp = eji.getRecordSpans(lIdx);
  same([sp.isDictOfDicts, sp.count], [false, 3]);
  same(Array.from(sp.starts), [1, 10, 19]);
  same(Array.from(sp.ends), [9, 18, 23]);
  expect([0, 4, 14, 24].map((l) => eji.findRecordIndexForLine(sp, l))).toEqual([-1, 0, 1, -1]);
  same(res(lIdx, ["10000089", "#10000046", "10000005", "99999999"]), [2, 11, 20, null]);
  const dIdx = eji.buildExcelJsonIndex(DOD);
  const dsp = eji.getRecordSpans(dIdx);
  same([dsp.isDictOfDicts, dsp.count], [true, 2]);
  same(res(dIdx, ["AVATAR_FURINA", "AVATAR_HUTAO", "MISSING"]), [2, 6, null]);
  const cr = (g: number, l: number, h: number) => ({ groupId: g, level: l, nameTextMapHash: h });
  const cIdx = eji.buildExcelJsonIndex(j2([cr(10, 1, 1001), cr(10, 2, 1002), cr(20, 1, 1003)]));
  same(res(cIdx, ["10, 2", "20, 1", "1002"], new Int32Array([5, 10, 15])), [7, 12, null]);
  const hr = (t: number, code: string, rank: number, weight: number) =>
    Object.assign({ titleId: t, code, rank, weight });
  const hfJson = j2([hr(9001, "A, 1", 1, 1), hr(9002, "A, 1", 2, 2), hr(9003, "B, 2", 1, 3)]);
  const hfIdx = eji.buildExcelJsonIndex(hfJson.replace(/"weight": (\d+)/g, '"weight": $1.0'));
  is(eji.resolveRecordStartLine(hfIdx, "# 9002"), 8);
  same(res(hfIdx, ["A, 1, 2", "B, 2, 1", "2.0"], new Int32Array([3, 9, 15])), [8, 14, null]);
});

it("searches case-insensitively, case-sensitively, with regexes, EOF anchors, and projections", () => {
  const idx = eji.buildExcelJsonIndex(LIST);
  const ci = srch(idx, "hydro");
  same([ci.error, ci.totalMatches, ci.matchedRecordCount], [null, 1, 1]);
  same(Array.from(ci.matchLines), [6]);
  same([srch(idx, "hydro", true).totalMatches, srch(idx, "HYDRO", true).totalMatches], [0, 1]);
  const re = srch(idx, "100000(89|05)", false, true);
  same([re.error, re.totalMatches, re.matchedRecordCount], [null, 2, 2]);
  same(Array.from(re.uniqueMatchedLines), [2, 20]);
  const sp20 = eji.getLineMatchSpans(eji.getExcelLine(idx, 20), 20, re, 1);
  same(sp20, [{ start: 10, end: 18, active: true }]);
  const bad = srch(idx, "[unterminated", false, true);
  same([bad.error !== null, bad.totalMatches], [true, 0]);
  const zero = srch(idx, "^", false, true);
  same([zero.error, zero.uniqueMatchedLines.length], [null, idx.lineCount]);
  const t1 = srch(idx, '"tags"', true, true).totalMatches;
  same([t1, srch(idx, '"TAGS"', true, true).totalMatches], [2, 0]);
  const fRow = eji.findDisplayRowForLine;
  const allP = eji.buildDisplayProjection(idx, re, "all");
  same([allP.rowCount, allP.rows, fRow(allP, 20)], [idx.lineCount, null, 20]);
  const linP = eji.buildDisplayProjection(idx, re, "lines");
  same([linP.rowCount, Array.from(linP.rows ?? [])], [2, [2, 20]]);
  same([fRow(linP, 20), fRow(linP, 11)], [1, -1]);
  const recP = eji.buildDisplayProjection(idx, re, "records");
  same(Array.from(recP.rows ?? []), [1, 2, 3, 4, 5, 6, 7, 8, 9, -9, 19, 20, 21, 22, 23]);
  expect([2, 20, 12].map((l) => fRow(recP, l))).toEqual([1, 11, -1]);
  const outer = srch(idx, "^\\[$", false, true);
  same([outer.totalMatches, outer.matchedRecordCount], [1, 0]);
  is(eji.buildDisplayProjection(idx, outer, "records").rowCount, 0);
  for (const raw of ['[\n  {"id": 1}\n]', '[\n  {"id": 1}\n]\n']) {
    const ml = srch(eji.buildExcelJsonIndex(raw), "$", false, true).uniqueMatchedLines;
    same(Array.from(ml), [0, 1, 2]);
  }
});
