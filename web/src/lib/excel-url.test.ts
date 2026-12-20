import { describe, expect, it } from "vitest";

import {
  buildExcelChangelogUrl,
  buildExcelDiffUrl,
  buildExcelFileUrl,
  buildExcelIndexUrl,
  buildExcelRefUrl,
  parseJumpInput,
  resolveExcelDiffFromVersion,
} from "@/lib/excel-url";

describe("excel-url", () => {
  it("builds minimal canonical URLs for directory, file, diff, and changelog", () => {
    expect(buildExcelIndexUrl()).toBe("/excel");
    expect(buildExcelIndexUrl({ channel: "BETA", locale: "EN", q: "Material" })).toBe(
      "/excel?channel=BETA&locale=EN&q=Material",
    );

    expect(buildExcelFileUrl("MaterialExcelConfigData")).toBe("/excel/MaterialExcelConfigData");
    expect(
      buildExcelFileUrl("MaterialExcelConfigData", {
        channel: "BETA",
        locale: "EN",
        secondaryLocale: "CHS",
        q: "Seed",
        page: 2,
        limit: 50,
      }),
    ).toBe(
      "/excel/MaterialExcelConfigData?channel=BETA&locale=EN&secondary=1&q=Seed&page=2&limit=50",
    );

    expect(
      buildExcelFileUrl("MaterialExcelConfigData", {
        view: "json",
        q: "ITEM_USE",
        cs: true,
        regex: true,
        line: 1200,
      }),
    ).toBe("/excel/MaterialExcelConfigData?view=json&q=ITEM_USE&cs=1&regex=1&line=1200");

    expect(
      buildExcelFileUrl("MaterialExcelConfigData", {
        view: "json",
        record: "#220033",
      }),
    ).toBe("/excel/MaterialExcelConfigData?view=json&record=220033");

    expect(
      buildExcelDiffUrl("MaterialExcelConfigData", {
        locale: "EN",
        secondaryLocale: "CHS",
        kind: "modified",
        field: "nameTextMapHash",
        q: "220033",
        page: 2,
      }),
    ).toBe(
      "/excel/MaterialExcelConfigData/diff?locale=EN&secondary=1&kind=modified&field=nameTextMapHash&q=220033&page=2",
    );

    expect(buildExcelChangelogUrl({ channel: "BETA", locale: "EN" })).toBe(
      "/changelog/excel?channel=BETA&locale=EN",
    );
  });

  it("builds ExcelRef deep-link URLs preserving channel, locale, and bilingual mode", () => {
    expect(
      buildExcelRefUrl(
        { filename: "MaterialExcelConfigData", first_line: 280529 },
        { channel: "BETA", locale: "EN", secondaryLocale: "CHS" },
      ),
    ).toBe("/excel/MaterialExcelConfigData?channel=BETA&locale=EN&secondary=1&line=280529");
  });

  it("parses L#, :#, #ID, and bare jump targets", () => {
    expect(parseJumpInput("L280498")).toEqual({ kind: "line", line: 280498 });
    expect(parseJumpInput("l42")).toEqual({ kind: "line", line: 42 });
    expect(parseJumpInput(":15")).toEqual({ kind: "line", line: 15 });
    expect(parseJumpInput("#220033")).toEqual({ kind: "record", recordId: "220033" });
    expect(parseJumpInput("220033")).toEqual({ kind: "record", recordId: "220033" });
    expect(parseJumpInput("280498", { defaultBare: "line" })).toEqual({
      kind: "line",
      line: 280498,
    });
    expect(parseJumpInput("#220033", { defaultBare: "line" })).toEqual({
      kind: "record",
      recordId: "220033",
    });
    expect(parseJumpInput("L0")).toBeNull();
    expect(parseJumpInput("   ")).toBeNull();
  });

  it("resolves BETA Excel diff fallback baseline from latest_rel rather than previous_beta_base", () => {
    const multiBetaBundle = {
      previous_rel: "7.2",
      latest_rel: "7.3",
      previous_beta_base: "7.3.50",
    };
    expect(resolveExcelDiffFromVersion("BETA", null, multiBetaBundle)).toBe("7.3");
    expect(resolveExcelDiffFromVersion("BETA", undefined, multiBetaBundle)).toBe("7.3");
    expect(resolveExcelDiffFromVersion("REL", null, multiBetaBundle)).toBe("7.2");
    expect(resolveExcelDiffFromVersion("BETA", "7.3", multiBetaBundle)).toBe("7.3");
    expect(resolveExcelDiffFromVersion("REL", "7.1", multiBetaBundle)).toBe("7.1");
  });
});
