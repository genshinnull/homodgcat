import type { ExactAnd, ExactOr, ExactTerm } from "@/generated/types";
import type { Locale } from "@/lib/search-url";

export type ExactExpr = ExactTerm | ExactAnd | ExactOr;
export type ExactOuterOp = "and" | "or";

export interface ExactBuilderState {
  readonly outerOp: ExactOuterOp;
  readonly groups: readonly { readonly id: string; readonly terms: readonly string[] }[];
  readonly exclude: readonly string[];
  readonly unsupportedCustomExpr: ExactExpr | null;
}

let nextGroupCounter = 1;
export const createGroupId = (): string => `g-${nextGroupCounter++}`;

const mkState = (
  outerOp: ExactOuterOp,
  groups: readonly { readonly id: string; readonly terms: readonly string[] }[],
  exclude: readonly string[] = [],
  unsupportedCustomExpr: ExactExpr | null = null,
): ExactBuilderState => ({ outerOp, groups, exclude, unsupportedCustomExpr });

export const createEmptyExactBuilderState = (): ExactBuilderState =>
  mkState("and", [{ id: createGroupId(), terms: [""] }]);

function extractGroups(clauses: readonly ExactExpr[], innerOp: ExactOuterOp) {
  const groups: Array<{ readonly id: string; readonly terms: readonly string[] }> = [];
  for (const clause of clauses) {
    if (clause.op === "term") {
      groups.push({ id: createGroupId(), terms: [clause.text] });
    } else if (
      clause.op === innerOp &&
      !(clause.op === "and" && (clause.exclude?.length ?? 0) > 0) &&
      clause.clauses.length > 0 &&
      clause.clauses.every((c): c is ExactTerm => c.op === "term")
    ) {
      groups.push({ id: createGroupId(), terms: clause.clauses.map((c) => c.text) });
    } else {
      return null;
    }
  }
  return groups;
}

export function exactExprToBuilderState(expr: ExactExpr | null): ExactBuilderState {
  if (expr === null) return createEmptyExactBuilderState();
  const unsupported = () => ({ ...createEmptyExactBuilderState(), unsupportedCustomExpr: expr });
  if (expr.op === "term") return mkState("and", [{ id: createGroupId(), terms: [expr.text] }]);
  if (expr.op === "or") {
    if (expr.clauses.every((c): c is ExactTerm => c.op === "term")) {
      return mkState("and", [{ id: createGroupId(), terms: expr.clauses.map((c) => c.text) }]);
    }
    const groups = extractGroups(expr.clauses, "and");
    return groups ? mkState("or", groups) : unsupported();
  }
  const rawExclude = expr.exclude ?? [];
  if (!rawExclude.every((n): n is ExactTerm => n.op === "term")) return unsupported();
  const exclude = rawExclude.map((n) => n.text);
  const first = expr.clauses[0];
  if (
    expr.clauses.length === 1 &&
    first?.op === "or" &&
    first.clauses.some((c) => c.op === "and")
  ) {
    const groups = extractGroups(first.clauses, "and");
    return groups ? mkState("or", groups, exclude) : unsupported();
  }
  const groups = extractGroups(expr.clauses, "or");
  if (!groups) return unsupported();
  return mkState("and", groups.length ? groups : [{ id: createGroupId(), terms: [""] }], exclude);
}

const trimAll = (terms: readonly string[]): string[] => terms.map((t) => t.trim()).filter(Boolean);

export function builderStateToExactExpr(state: ExactBuilderState): ExactExpr | null {
  if (state.unsupportedCustomExpr !== null) return state.unsupportedCustomExpr;
  const cleanedGroups = state.groups.map((g) => trimAll(g.terms)).filter((t) => t.length > 0);
  if (!cleanedGroups.length) return null;
  const innerOp: ExactOuterOp = state.outerOp === "and" ? "or" : "and";
  const groupExprs: ExactExpr[] = cleanedGroups.map((terms) =>
    terms.length === 1
      ? { op: "term", text: terms[0]! }
      : { op: innerOp, clauses: terms.map((text) => ({ op: "term" as const, text })) },
  );
  const exclude: ExactTerm[] = trimAll(state.exclude).map((text) => ({ op: "term", text }));
  if (groupExprs.length === 1 && !exclude.length) return groupExprs[0]!;
  if (state.outerOp === "and") {
    return exclude.length
      ? { op: "and", clauses: groupExprs, exclude }
      : { op: "and", clauses: groupExprs };
  }
  const orExpr: ExactExpr =
    groupExprs.length === 1 ? groupExprs[0]! : { op: "or", clauses: groupExprs };
  if (!exclude.length) return orExpr;
  return orExpr.op === "and"
    ? { op: "and", clauses: orExpr.clauses, exclude }
    : { op: "and", clauses: [orExpr], exclude };
}

export const countBuilderTerms = (state: ExactBuilderState): number =>
  state.groups.reduce((sum, g) => sum + trimAll(g.terms).length, 0) + trimAll(state.exclude).length;

export function validateExactBuilder(
  state: ExactBuilderState,
  locale: Locale,
  caseSensitive: boolean,
  maxTerms: number,
  maxChars: number,
): "exclude_without_match" | "too_many_terms" | "term_too_long" | "case_sensitive_chs" | null {
  if (state.unsupportedCustomExpr !== null) return null;
  const positives = state.groups.flatMap((g) => trimAll(g.terms));
  const excludes = trimAll(state.exclude);
  if ([...positives, ...excludes].some((t) => t.length > maxChars)) return "term_too_long";
  if (excludes.length > 0 && positives.length === 0) return "exclude_without_match";
  if (positives.length + excludes.length > maxTerms) return "too_many_terms";
  if (caseSensitive && locale === "CHS" && positives.length > 0) return "case_sensitive_chs";
  return null;
}
