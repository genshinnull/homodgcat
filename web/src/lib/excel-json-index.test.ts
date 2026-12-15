import { describe, expect, it } from "vitest";

import {
  buildDisplayProjection,
  buildExcelJsonIndex,
  findDisplayRowForLine,
  findRecordIndexForLine,
  getExcelLine,
  getLineMatchSpans,
  getRecordSpans,
  resolveRecordStartLine,
  searchExcelJson,
} from "@/lib/excel-json-index.ts";

const SAMPLE_LIST_JSON = [
  "[",
  "  {",
  '    "id": 10000089,',
  '    "nameTextMapHash": 3691581018,',
  '    "skillDepotId": 8901,',
  '    "tags": [',
  '      "HYDRO",',
  '      "FONTAINE"',
  "    ]",
  "  },",
  "  {",
  '    "id": 10000046,',
  '    "nameTextMapHash": 1940919994,',
  '    "skillDepotId": 4601,',
  '    "tags": [',
  '      "PYRO",',
  '      "LIYUE"',
  "    ]",
  "  },",
  "  {",
  '    "id": 10000005,',
  '    "nameTextMapHash": 1111111111,',
  '    "skillDepotId": 504',
  "  }",
  "]",
].join("\n");

const SAMPLE_DICT_OF_DICTS_JSON = [
  "{",
  '  "AVATAR_FURINA": {',
  '    "nameTextMapHash": 3691581018,',
  '    "element": "Hydro"',
  "  },",
  '  "AVATAR_HUTAO": {',
  '    "nameTextMapHash": 1940919994,',
  '    "element": "Pyro"',
  "  }",
  "}",
].join("\n");

describe("excel-json-index", () => {
  it("indexes lines without split allocation and handles trailing newlines and CRLF", () => {
    const idx = buildExcelJsonIndex('[\r\n  {\r\n    "id": 1\r\n  }\r\n]\n');
    expect(idx.lineCount).toBe(5);
    expect(getExcelLine(idx, 0)).toBe("[");
    expect(getExcelLine(idx, 1)).toBe("  {");
    expect(getExcelLine(idx, 2)).toBe('    "id": 1');
    expect(getExcelLine(idx, 3)).toBe("  }");
    expect(getExcelLine(idx, 4)).toBe("]");
    expect(getExcelLine(idx, 5)).toBe("");

    const empty = buildExcelJsonIndex("");
    expect(empty.lineCount).toBe(0);
    expect(getExcelLine(empty, 0)).toBe("");
  });

  it("extracts record spans and resolves record IDs for lists and dicts of dicts", () => {
    const listIdx = buildExcelJsonIndex(SAMPLE_LIST_JSON);
    const spans = getRecordSpans(listIdx);
    expect(spans.isDictOfDicts).toBe(false);
    expect(spans.count).toBe(3);
    expect(Array.from(spans.starts)).toEqual([1, 10, 19]);
    expect(Array.from(spans.ends)).toEqual([9, 18, 23]);
    expect(findRecordIndexForLine(spans, 0)).toBe(-1);
    expect(findRecordIndexForLine(spans, 4)).toBe(0);
    expect(findRecordIndexForLine(spans, 14)).toBe(1);
    expect(findRecordIndexForLine(spans, 24)).toBe(-1);

    expect(resolveRecordStartLine(listIdx, "10000089")).toBe(2);
    expect(resolveRecordStartLine(listIdx, "#10000046")).toBe(11);
    expect(resolveRecordStartLine(listIdx, "10000005")).toBe(20);
    expect(resolveRecordStartLine(listIdx, "99999999")).toBeNull();

    const dodIdx = buildExcelJsonIndex(SAMPLE_DICT_OF_DICTS_JSON);
    const dodSpans = getRecordSpans(dodIdx);
    expect(dodSpans.isDictOfDicts).toBe(true);
    expect(dodSpans.count).toBe(2);
    expect(resolveRecordStartLine(dodIdx, "AVATAR_FURINA")).toBe(2);
    expect(resolveRecordStartLine(dodIdx, "AVATAR_HUTAO")).toBe(6);
    expect(resolveRecordStartLine(dodIdx, "MISSING")).toBeNull();
  });

  it("resolves composite record IDs and excludes hash root columns", () => {
    const compositeJson = [
      "[",
      "  {",
      '    "groupId": 10,',
      '    "level": 1,',
      '    "nameTextMapHash": 1001',
      "  },",
      "  {",
      '    "groupId": 10,',
      '    "level": 2,',
      '    "nameTextMapHash": 1002',
      "  },",
      "  {",
      '    "groupId": 20,',
      '    "level": 1,',
      '    "nameTextMapHash": 1003',
      "  }",
      "]",
    ].join("\n");
    const idx = buildExcelJsonIndex(compositeJson);
    expect(resolveRecordStartLine(idx, "10, 2", new Int32Array([5, 10, 15]))).toBe(7);
    expect(resolveRecordStartLine(idx, "20, 1", new Int32Array([5, 10, 15]))).toBe(12);
    expect(resolveRecordStartLine(idx, "1002", new Int32Array([5, 10, 15]))).toBeNull();
  });

  it("searches case-insensitively, case-sensitively, and with regexes", () => {
    const idx = buildExcelJsonIndex(SAMPLE_LIST_JSON);
    const ci = searchExcelJson(idx, "hydro", { caseSensitive: false, regex: false });
    expect(ci.error).toBeNull();
    expect(ci.totalMatches).toBe(1);
    expect(Array.from(ci.matchLines)).toEqual([6]);
    expect(ci.matchedRecordCount).toBe(1);

    const cs = searchExcelJson(idx, "hydro", { caseSensitive: true, regex: false });
    expect(cs.totalMatches).toBe(0);

    const csHit = searchExcelJson(idx, "HYDRO", { caseSensitive: true, regex: false });
    expect(csHit.totalMatches).toBe(1);

    const re = searchExcelJson(idx, "100000(89|05)", { caseSensitive: false, regex: true });
    expect(re.error).toBeNull();
    expect(re.totalMatches).toBe(2);
    expect(Array.from(re.uniqueMatchedLines)).toEqual([2, 20]);
    expect(re.matchedRecordCount).toBe(2);

    const spans = getLineMatchSpans(getExcelLine(idx, 20), 20, re, 1);
    expect(spans).toEqual([{ start: 10, end: 18, active: true }]);

    const badRe = searchExcelJson(idx, "[unterminated", { caseSensitive: false, regex: true });
    expect(badRe.error).not.toBeNull();
    expect(badRe.totalMatches).toBe(0);

    const zeroLenRe = searchExcelJson(idx, "^", { caseSensitive: false, regex: true });
    expect(zeroLenRe.error).toBeNull();
    expect(zeroLenRe.uniqueMatchedLines.length).toBe(idx.lineCount);

    const csRegex = searchExcelJson(idx, '"tags"', { caseSensitive: true, regex: true });
    expect(csRegex.totalMatches).toBe(2);
    const csRegexMiss = searchExcelJson(idx, '"TAGS"', { caseSensitive: true, regex: true });
    expect(csRegexMiss.totalMatches).toBe(0);
  });

  it("builds All, Lines, and Records display projections with gap dividers", () => {
    const idx = buildExcelJsonIndex(SAMPLE_LIST_JSON);
    const re = searchExcelJson(idx, "100000(89|05)", { caseSensitive: false, regex: true });

    const allProj = buildDisplayProjection(idx, re, "all");
    expect(allProj.rowCount).toBe(idx.lineCount);
    expect(allProj.rows).toBeNull();
    expect(findDisplayRowForLine(allProj, 20)).toBe(20);

    const linesProj = buildDisplayProjection(idx, re, "lines");
    expect(linesProj.rowCount).toBe(2);
    expect(Array.from(linesProj.rows ?? [])).toEqual([2, 20]);
    expect(findDisplayRowForLine(linesProj, 20)).toBe(1);
    expect(findDisplayRowForLine(linesProj, 11)).toBe(-1);

    const recProj = buildDisplayProjection(idx, re, "records");
    expect(recProj.rows).not.toBeNull();
    const arr = Array.from(recProj.rows ?? []);
    expect(arr.slice(0, 9)).toEqual([1, 2, 3, 4, 5, 6, 7, 8, 9]);
    expect(arr[9]).toBe(-9);
    expect(arr.slice(10)).toEqual([19, 20, 21, 22, 23]);
    expect(findDisplayRowForLine(recProj, 2)).toBe(1);
    expect(findDisplayRowForLine(recProj, 20)).toBe(11);
    expect(findDisplayRowForLine(recProj, 12)).toBe(-1);

    const outerBracketOnly = searchExcelJson(idx, "^\\[$", { caseSensitive: false, regex: true });
    expect(outerBracketOnly.totalMatches).toBe(1);
    expect(outerBracketOnly.matchedRecordCount).toBe(0);
    const emptyRecProj = buildDisplayProjection(idx, outerBracketOnly, "records");
    expect(emptyRecProj.rowCount).toBe(0);
  });

  it("recomputes idField when hashes arrive, skips float columns, handles comma composite IDs, and matches EOF anchors", () => {
    const hashFirstJson = [
      "[",
      "  {",
      '    "titleId": 9001,',
      '    "code": "A, 1",',
      '    "rank": 1,',
      '    "weight": 1.0',
      "  },",
      "  {",
      '    "titleId": 9002,',
      '    "code": "A, 1",',
      '    "rank": 2,',
      '    "weight": 2.0',
      "  },",
      "  {",
      '    "titleId": 9003,',
      '    "code": "B, 2",',
      '    "rank": 1,',
      '    "weight": 3.0',
      "  }",
      "]",
    ].join("\n");
    const idx = buildExcelJsonIndex(hashFirstJson);
    expect(resolveRecordStartLine(idx, "# 9002")).toBe(8);
    expect(resolveRecordStartLine(idx, "A, 1, 2", new Int32Array([3, 9, 15]))).toBe(8);
    expect(resolveRecordStartLine(idx, "B, 2, 1", new Int32Array([3, 9, 15]))).toBe(14);
    expect(resolveRecordStartLine(idx, "2.0", new Int32Array([3, 9, 15]))).toBeNull();

    const noTrail = buildExcelJsonIndex('[\n  {"id": 1}\n]');
    const dollarNoTrail = searchExcelJson(noTrail, "$", { caseSensitive: false, regex: true });
    expect(Array.from(dollarNoTrail.uniqueMatchedLines)).toEqual([0, 1, 2]);

    const withTrail = buildExcelJsonIndex('[\n  {"id": 1}\n]\n');
    const dollarTrail = searchExcelJson(withTrail, "$", { caseSensitive: false, regex: true });
    expect(Array.from(dollarTrail.uniqueMatchedLines)).toEqual([0, 1, 2]);
  });
});
