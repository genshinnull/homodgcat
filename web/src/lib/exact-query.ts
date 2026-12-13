import type { ExactAnd, ExactOr, ExactTerm } from "@/generated/types";
import type { Locale } from "@/lib/search-url";

export type ExactExpr = ExactTerm | ExactAnd | ExactOr;
export type ExactOuterOp = "and" | "or";

interface ExactBuilderGroup {
  readonly id: string;
  readonly terms: readonly string[];
}

export interface ExactBuilderState {
  readonly outerOp: ExactOuterOp;
  readonly groups: readonly ExactBuilderGroup[];
  readonly exclude: readonly string[];
  readonly unsupportedCustomExpr: ExactExpr | null;
}

let nextGroupCounter = 1;

export function createGroupId(): string {
  const id = `g-${nextGroupCounter}`;
  nextGroupCounter += 1;
  return id;
}

export function createEmptyExactBuilderState(): ExactBuilderState {
  return {
    outerOp: "and",
    groups: [{ id: createGroupId(), terms: [""] }],
    exclude: [],
    unsupportedCustomExpr: null,
  };
}

function extractFlatTerms(expr: ExactExpr, expectedOp: "and" | "or"): string[] | null {
  if (expr.op === "term") {
    return [expr.text];
  }
  if (expr.op !== expectedOp) {
    return null;
  }
  if (expr.op === "and" && (expr.exclude?.length ?? 0) > 0) {
    return null;
  }
  const out: string[] = [];
  for (const child of expr.clauses) {
    if (child.op !== "term") {
      return null;
    }
    out.push(child.text);
  }
  return out.length > 0 ? out : null;
}

function extractExcludeTerms(nodes: readonly ExactExpr[] | undefined): string[] | null {
  if (!nodes || nodes.length === 0) {
    return [];
  }
  const out: string[] = [];
  for (const node of nodes) {
    if (node.op !== "term") {
      return null;
    }
    out.push(node.text);
  }
  return out;
}

export function exactExprToBuilderState(expr: ExactExpr | null): ExactBuilderState {
  if (expr === null) {
    return createEmptyExactBuilderState();
  }

  if (expr.op === "term") {
    return {
      outerOp: "and",
      groups: [{ id: createGroupId(), terms: [expr.text] }],
      exclude: [],
      unsupportedCustomExpr: null,
    };
  }

  if (expr.op === "or") {
    const allPlainTerms = expr.clauses.every((c) => c.op === "term");
    if (allPlainTerms) {
      return {
        outerOp: "and",
        groups: [
          {
            id: createGroupId(),
            terms: expr.clauses.map((c) => (c as ExactTerm).text),
          },
        ],
        exclude: [],
        unsupportedCustomExpr: null,
      };
    }
    const groups: ExactBuilderGroup[] = [];
    for (const clause of expr.clauses) {
      const terms = extractFlatTerms(clause, "and");
      if (terms === null) {
        return {
          ...createEmptyExactBuilderState(),
          unsupportedCustomExpr: expr,
        };
      }
      groups.push({ id: createGroupId(), terms });
    }
    return {
      outerOp: "or",
      groups,
      exclude: [],
      unsupportedCustomExpr: null,
    };
  }

  const excludeTerms = extractExcludeTerms(expr.exclude);
  if (excludeTerms === null) {
    return {
      ...createEmptyExactBuilderState(),
      unsupportedCustomExpr: expr,
    };
  }

  if (
    expr.clauses.length === 1 &&
    expr.clauses[0]?.op === "or" &&
    expr.clauses[0].clauses.some((c) => c.op === "and")
  ) {
    const innerOr = expr.clauses[0];
    const groups: ExactBuilderGroup[] = [];
    for (const clause of innerOr.clauses) {
      const terms = extractFlatTerms(clause, "and");
      if (terms === null) {
        return {
          ...createEmptyExactBuilderState(),
          unsupportedCustomExpr: expr,
        };
      }
      groups.push({ id: createGroupId(), terms });
    }
    return {
      outerOp: "or",
      groups,
      exclude: excludeTerms,
      unsupportedCustomExpr: null,
    };
  }

  const groups: ExactBuilderGroup[] = [];
  for (const clause of expr.clauses) {
    const terms = extractFlatTerms(clause, "or");
    if (terms === null) {
      return {
        ...createEmptyExactBuilderState(),
        unsupportedCustomExpr: expr,
      };
    }
    groups.push({ id: createGroupId(), terms });
  }
  return {
    outerOp: "and",
    groups: groups.length > 0 ? groups : [{ id: createGroupId(), terms: [""] }],
    exclude: excludeTerms,
    unsupportedCustomExpr: null,
  };
}

function buildGroupExpr(terms: readonly string[], innerOp: "and" | "or"): ExactExpr {
  if (terms.length === 1) {
    return { op: "term", text: terms[0]! };
  }
  const children: ExactTerm[] = terms.map((text) => ({ op: "term", text }));
  if (innerOp === "or") {
    return { op: "or", clauses: children };
  }
  return { op: "and", clauses: children };
}

export function builderStateToExactExpr(state: ExactBuilderState): ExactExpr | null {
  if (state.unsupportedCustomExpr !== null) {
    return state.unsupportedCustomExpr;
  }

  const cleanedGroups = state.groups
    .map((g) => g.terms.map((t) => t.trim()).filter((t) => t.length > 0))
    .filter((terms) => terms.length > 0);
  const cleanedExclude = state.exclude.map((t) => t.trim()).filter((t) => t.length > 0);

  if (cleanedGroups.length === 0) {
    return null;
  }

  const innerOp: "and" | "or" = state.outerOp === "and" ? "or" : "and";
  const groupExprs = cleanedGroups.map((terms) => buildGroupExpr(terms, innerOp));
  const excludeExprs: ExactTerm[] = cleanedExclude.map((text) => ({ op: "term", text }));

  if (groupExprs.length === 1 && excludeExprs.length === 0) {
    return groupExprs[0]!;
  }

  if (state.outerOp === "and") {
    return excludeExprs.length > 0
      ? { op: "and", clauses: groupExprs, exclude: excludeExprs }
      : { op: "and", clauses: groupExprs };
  }

  const orExpr: ExactExpr =
    groupExprs.length === 1 ? groupExprs[0]! : { op: "or", clauses: groupExprs };
  if (excludeExprs.length > 0) {
    if (orExpr.op === "and") {
      return { op: "and", clauses: orExpr.clauses, exclude: excludeExprs };
    }
    return { op: "and", clauses: [orExpr], exclude: excludeExprs };
  }
  return orExpr;
}

export function countBuilderTerms(state: ExactBuilderState): number {
  let count = 0;
  for (const group of state.groups) {
    for (const term of group.terms) {
      if (term.trim().length > 0) {
        count += 1;
      }
    }
  }
  for (const term of state.exclude) {
    if (term.trim().length > 0) {
      count += 1;
    }
  }
  return count;
}

type ExactValidationCode =
  | "exclude_without_match"
  | "too_many_terms"
  | "term_too_long"
  | "case_sensitive_chs";

export function validateExactBuilder(
  state: ExactBuilderState,
  locale: Locale,
  caseSensitive: boolean,
  maxTerms: number,
  maxChars: number,
): ExactValidationCode | null {
  if (state.unsupportedCustomExpr !== null) {
    return null;
  }
  let positiveCount = 0;
  let totalCount = 0;
  for (const group of state.groups) {
    for (const raw of group.terms) {
      const trimmed = raw.trim();
      if (trimmed.length === 0) continue;
      if (trimmed.length > maxChars) {
        return "term_too_long";
      }
      positiveCount += 1;
      totalCount += 1;
    }
  }
  let excludeCount = 0;
  for (const raw of state.exclude) {
    const trimmed = raw.trim();
    if (trimmed.length === 0) continue;
    if (trimmed.length > maxChars) {
      return "term_too_long";
    }
    excludeCount += 1;
    totalCount += 1;
  }
  if (excludeCount > 0 && positiveCount === 0) {
    return "exclude_without_match";
  }
  if (totalCount > maxTerms) {
    return "too_many_terms";
  }
  if (caseSensitive && locale === "CHS" && positiveCount > 0) {
    return "case_sensitive_chs";
  }
  return null;
}
