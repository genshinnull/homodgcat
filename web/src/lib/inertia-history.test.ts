import { it } from "vitest";

import { buildInertiaHistoryState } from "@/lib/inertia-history.ts";
import { is, same } from "@/test-helpers.ts";

it("updates Inertia v3 page envelope and passes through non-object/encrypted states", () => {
  const st = { view: "json", q: "", cs: false, regex: false, line: null, record: null };
  const fn = "AvatarExcelConfigData";
  const p0 = { component: "ExcelFile", url: `/excel/${fn}?view=json`, version: "abc12345" };
  const page = { ...p0, props: { filename: fn, state: st } };
  const prev = {
    page,
    scrollRegions: [{ top: 10, left: 0 }],
    documentScrollPosition: { top: 42, left: 0 },
  };
  const nextSt = { ...st, q: "HYDRO", cs: true, line: 12 };
  const nextUrl = `/excel/${fn}?view=json&q=HYDRO&cs=1&line=12`;
  const nextPage = { ...page, url: nextUrl, props: { filename: fn, state: nextSt } };
  same(buildInertiaHistoryState(prev, nextUrl, nextSt), { ...prev, page: nextPage });
  is(buildInertiaHistoryState(null, "/x", {}), null);
  const enc = { page: new ArrayBuffer(8), scrollRegions: [] };
  is(buildInertiaHistoryState(enc, "/x", {}), enc);
});
