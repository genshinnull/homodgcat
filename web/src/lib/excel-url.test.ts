import { it } from "vitest";

import * as eu from "@/lib/excel-url";
import { is, rows, same } from "@/test-helpers.ts";

const MAT = "MaterialExcelConfigData";
const E = `/excel/${MAT}`;

it("builds minimal canonical URLs for directory, file, diff, changelog, and ExcelRef", () => {
  const f = eu.buildExcelFileUrl;
  const EN = { locale: "EN" as const, secondaryLocale: "CHS" as const };
  const B = { channel: "BETA" as const };
  is(eu.buildExcelIndexUrl(), "/excel");
  const iB = eu.buildExcelIndexUrl({ ...B, locale: "EN", q: "Material" });
  is(iB, "/excel?channel=BETA&locale=EN&q=Material");
  is(f(MAT), E);
  const f1 = f(MAT, { ...B, ...EN, q: "Seed", page: 2, limit: 50 });
  is(f1, `${E}?channel=BETA&locale=EN&secondary=1&q=Seed&page=2&limit=50`);
  const f2 = f(MAT, { view: "json", q: "ITEM_USE", cs: true, regex: true, line: 1200 });
  is(f2, `${E}?view=json&q=ITEM_USE&cs=1&regex=1&line=1200`);
  is(f(MAT, { view: "json", record: "#220033" }), `${E}?view=json&record=220033`);
  const dO = { ...EN, kind: "modified" as const, field: "nameTextMapHash", q: "220033", page: 2 };
  const dU = eu.buildExcelDiffUrl(MAT, dO);
  is(dU, `${E}/diff?locale=EN&secondary=1&kind=modified&field=nameTextMapHash&q=220033&page=2`);
  is(eu.buildExcelChangelogUrl({ ...B, locale: "EN" }), "/changelog/excel?channel=BETA&locale=EN");
  const r1 = eu.buildExcelRefUrl({ filename: MAT, first_line: 280529 }, { ...B, ...EN });
  is(r1, `${E}?channel=BETA&locale=EN&secondary=1&line=280529`);
});

const J_ROWS =
  "L280498||l:280498;l42||l:42;:15||l:15;#220033||r:220033;220033||r:220033;280498|1|l:280498;#220033|1|r:220033;L0||;   ||";
it.each(rows(J_ROWS))("parses jump %s", (r) => {
  const [input = "", def, exp = ""] = r.split("|");
  const got = eu.parseJumpInput(input, def ? { defaultBare: "line" } : undefined);
  const [k, v = ""] = exp.split(":");
  same(
    got,
    k === "l" ? { kind: "line", line: +v } : k === "r" ? { kind: "record", recordId: v } : null,
  );
});

const B_ROWS = "BETA|null|7.3;BETA||7.3;REL|null|7.2;BETA|7.3|7.3;REL|7.1|7.1";
it.each(rows(B_ROWS))("diff baseline %s", (r) => {
  const [ch, from, exp] = r.split("|");
  const b = { previous_rel: "7.2", latest_rel: "7.3", previous_beta_base: "7.3.50" };
  is(
    eu.resolveExcelDiffFromVersion(
      ch as "REL" | "BETA",
      from === "null" ? null : from || undefined,
      b,
    ),
    exp,
  );
});
