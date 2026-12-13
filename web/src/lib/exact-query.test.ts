import { describe, expect, it } from "vitest";

import {
  builderStateToExactExpr,
  countBuilderTerms,
  createEmptyExactBuilderState,
  exactExprToBuilderState,
  validateExactBuilder,
  type ExactExpr,
} from "@/lib/exact-query";

describe("exact-query", () => {
  it("round-trips single term, single OR group, CNF, and DNF with exclusions", () => {
    const single: ExactExpr = { op: "term", text: "霜月" };
    expect(builderStateToExactExpr(exactExprToBuilderState(single))).toEqual(single);

    const singleOr: ExactExpr = {
      op: "or",
      clauses: [
        { op: "term", text: "霜月" },
        { op: "term", text: "旧月" },
      ],
    };
    const parsedSingleOr = exactExprToBuilderState(singleOr);
    expect(parsedSingleOr.outerOp).toBe("and");
    expect(parsedSingleOr.groups).toHaveLength(1);
    expect(parsedSingleOr.groups[0]?.terms).toEqual(["霜月", "旧月"]);
    expect(builderStateToExactExpr(parsedSingleOr)).toEqual(singleOr);

    const cnf: ExactExpr = {
      op: "and",
      clauses: [
        {
          op: "or",
          clauses: [
            { op: "term", text: "A" },
            { op: "term", text: "B" },
          ],
        },
        { op: "term", text: "C" },
      ],
      exclude: [{ op: "term", text: "D" }],
    };
    const parsedCnf = exactExprToBuilderState(cnf);
    expect(parsedCnf.outerOp).toBe("and");
    expect(parsedCnf.groups).toHaveLength(2);
    expect(parsedCnf.exclude).toEqual(["D"]);
    expect(builderStateToExactExpr(parsedCnf)).toEqual(cnf);

    const dnfWithExclude: ExactExpr = {
      op: "and",
      clauses: [
        {
          op: "or",
          clauses: [
            {
              op: "and",
              clauses: [
                { op: "term", text: "Hyperion" },
                { op: "term", text: "Helios" },
              ],
            },
            { op: "term", text: "Dainichi" },
          ],
        },
      ],
      exclude: [{ op: "term", text: "Test" }],
    };
    const parsedDnf = exactExprToBuilderState(dnfWithExclude);
    expect(parsedDnf.outerOp).toBe("or");
    expect(parsedDnf.groups).toHaveLength(2);
    expect(parsedDnf.exclude).toEqual(["Test"]);
    expect(builderStateToExactExpr(parsedDnf)).toEqual(dnfWithExclude);

    const singleGroupDnfWithExclude = builderStateToExactExpr({
      outerOp: "or",
      groups: [{ id: "g1", terms: ["Alpha", "Beta"] }],
      exclude: ["Skip"],
      unsupportedCustomExpr: null,
    });
    const reparsed = exactExprToBuilderState(singleGroupDnfWithExclude);
    expect(reparsed.unsupportedCustomExpr).toBeNull();
    expect(builderStateToExactExpr(reparsed)).toEqual(singleGroupDnfWithExclude);
  });

  it("preserves deeper custom ASTs as unsupportedCustomExpr without losing them", () => {
    const deep: ExactExpr = {
      op: "and",
      clauses: [
        {
          op: "or",
          clauses: [
            {
              op: "and",
              clauses: [
                { op: "term", text: "X" },
                {
                  op: "or",
                  clauses: [
                    { op: "term", text: "Y" },
                    { op: "term", text: "Z" },
                  ],
                },
              ],
            },
          ],
        },
      ],
    };
    const parsed = exactExprToBuilderState(deep);
    expect(parsed.unsupportedCustomExpr).toEqual(deep);
    expect(builderStateToExactExpr(parsed)).toEqual(deep);
  });

  it("validates exclusions without match, term limits, length limits, and CHS case sensitivity", () => {
    const empty = createEmptyExactBuilderState();
    expect(countBuilderTerms(empty)).toBe(0);
    expect(validateExactBuilder(empty, "CHS", false, 32, 256)).toBeNull();

    const onlyExclude = { ...empty, exclude: ["bad"] };
    expect(validateExactBuilder(onlyExclude, "EN", false, 32, 256)).toBe("exclude_without_match");

    const withTerm = {
      ...empty,
      groups: [{ id: "g1", terms: ["Alpha"] }],
    };
    expect(validateExactBuilder(withTerm, "CHS", true, 32, 256)).toBe("case_sensitive_chs");
    expect(validateExactBuilder(withTerm, "EN", true, 32, 256)).toBeNull();
    expect(validateExactBuilder(withTerm, "EN", false, 0, 256)).toBe("too_many_terms");
    expect(validateExactBuilder(withTerm, "EN", false, 32, 3)).toBe("term_too_long");
  });
});
