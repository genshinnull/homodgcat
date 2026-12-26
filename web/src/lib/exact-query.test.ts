import { it } from "vitest";

import * as eq from "@/lib/exact-query";
import { is, same } from "@/test-helpers.ts";

const t = (text: string): eq.ExactExpr => ({ op: "term", text });
const or = (...clauses: eq.ExactExpr[]): eq.ExactExpr => ({ op: "or", clauses });
const and = (clauses: eq.ExactExpr[], exclude?: eq.ExactExpr[]): eq.ExactExpr =>
  exclude ? { op: "and", clauses, exclude } : { op: "and", clauses };

const dnf = and([or(and([t("Hyperion"), t("Helios")]), t("Dainichi"))], [t("Test")]);
it.each([
  ["single", t("霜月"), "and", 1, []],
  ["singleOr", or(t("霜月"), t("旧月")), "and", 1, []],
  ["cnf", and([or(t("A"), t("B")), t("C")], [t("D")]), "and", 2, ["D"]],
  ["dnf", dnf, "or", 2, ["Test"]],
] as const)("round-trips %s", (_l, expr, outerOp, n, exclude) => {
  const p = eq.exactExprToBuilderState(expr);
  same([p.outerOp, p.groups.length, p.exclude], [outerOp, n, exclude]);
  same(eq.builderStateToExactExpr(p), expr);
});

it("preserves OR terms, single-group DNF, deep custom ASTs, and validates constraints", () => {
  same(eq.exactExprToBuilderState(or(t("霜月"), t("旧月"))).groups[0]?.terms, ["霜月", "旧月"]);
  const sg0 = { outerOp: "or" as const, groups: [{ id: "g1", terms: ["Alpha", "Beta"] }] };
  const sg = eq.builderStateToExactExpr({ ...sg0, exclude: ["Skip"], unsupportedCustomExpr: null });
  const reparsed = eq.exactExprToBuilderState(sg);
  is(reparsed.unsupportedCustomExpr, null);
  same(eq.builderStateToExactExpr(reparsed), sg);
  const deep = and([or(and([t("X"), or(t("Y"), t("Z"))]))]);
  const pDeep = eq.exactExprToBuilderState(deep);
  same([pDeep.unsupportedCustomExpr, eq.builderStateToExactExpr(pDeep)], [deep, deep]);
  const empty = eq.createEmptyExactBuilderState();
  is(eq.countBuilderTerms(empty), 0);
  const withT = { ...empty, groups: [{ id: "g1", terms: ["Alpha"] }] };
  const v = eq.validateExactBuilder;
  same(
    [v(empty, "CHS", false, 32, 256), v({ ...empty, exclude: ["bad"] }, "EN", false, 32, 256)],
    [null, "exclude_without_match"],
  );
  same(
    [v(withT, "CHS", true, 32, 256), v(withT, "EN", true, 32, 256)],
    ["case_sensitive_chs", null],
  );
  same(
    [v(withT, "EN", false, 0, 256), v(withT, "EN", false, 32, 3)],
    ["too_many_terms", "term_too_long"],
  );
});
