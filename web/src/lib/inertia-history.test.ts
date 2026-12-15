import { describe, expect, it } from "vitest";

import { buildInertiaHistoryState } from "@/lib/inertia-history.ts";

describe("inertia-history", () => {
  it("updates Inertia v3 page envelope while preserving scroll metadata and sibling props", () => {
    const prev = {
      page: {
        component: "ExcelFile",
        url: "/excel/AvatarExcelConfigData?view=json",
        version: "abc12345",
        props: {
          filename: "AvatarExcelConfigData",
          state: { view: "json", q: "", cs: false, regex: false, line: null, record: null },
        },
      },
      scrollRegions: [{ top: 10, left: 0 }],
      documentScrollPosition: { top: 42, left: 0 },
    };

    const nextState = {
      view: "json",
      q: "HYDRO",
      cs: true,
      regex: false,
      line: 12,
      record: null,
    };
    const nextUrl = "/excel/AvatarExcelConfigData?view=json&q=HYDRO&cs=1&line=12";
    const result = buildInertiaHistoryState(prev, nextUrl, nextState) as {
      page: { component: string; url: string; version: string; props: Record<string, unknown> };
      scrollRegions: unknown[];
      documentScrollPosition: { top: number; left: number };
    };

    expect(result.page.component).toBe("ExcelFile");
    expect(result.page.url).toBe(nextUrl);
    expect(result.page.version).toBe("abc12345");
    expect(result.page.props.filename).toBe("AvatarExcelConfigData");
    expect(result.page.props.state).toEqual(nextState);
    expect(result.scrollRegions).toEqual(prev.scrollRegions);
    expect(result.documentScrollPosition).toEqual(prev.documentScrollPosition);
  });

  it("passes through non-object or encrypted history state unchanged", () => {
    expect(buildInertiaHistoryState(null, "/x", {})).toBeNull();
    const encrypted = { page: new ArrayBuffer(8), scrollRegions: [] };
    expect(buildInertiaHistoryState(encrypted, "/x", {})).toBe(encrypted);
  });
});
