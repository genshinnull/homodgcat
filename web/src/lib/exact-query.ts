import type { ExactAnd, ExactOr, ExactTerm } from "@/generated/types";
import type { Locale } from "@/lib/search-url";

export type ExactExpr = ExactTerm | ExactAnd | ExactOr;
export type ExactOuterOp = "and" | "or";
type ExactGroup = Readonly<{ id: string; terms: readonly string[] }>;
export type ExactBuilderState = Readonly<{
  outerOp: ExactOuterOp;
  groups: readonly ExactGroup[];
  exclude: readonly string[];
  unsupportedCustomExpr: ExactExpr | null;
}>;

let nextId = 1;
export const createGroupId = () => `g-${nextId++}`;
const mkGroup = (terms: readonly string[]): ExactGroup => ({ id: createGroupId(), terms });
const mkState = (
  outerOp: ExactOuterOp,
  groups: readonly ExactGroup[],
  exclude: readonly string[] = [],
  unsupportedCustomExpr: ExactExpr | null = null,
): ExactBuilderState => ({ outerOp, groups, exclude, unsupportedCustomExpr });
export const createEmptyExactBuilderState = () => mkState("and", [mkGroup([""])]);
const isTerm = (c: ExactExpr): c is ExactTerm => c.op === "term";
const trimAll = (xs: readonly string[]) => xs.map((t) => t.trim()).filter(Boolean);

function extractGroups(clauses: readonly ExactExpr[], innerOp: ExactOuterOp): ExactGroup[] | null {
  const groups: ExactGroup[] = [];
  for (const c of clauses) {
    if (c.op === "term") groups.push(mkGroup([c.text]));
    else if (
      c.op === innerOp &&
      !(c.op === "and" && c.exclude?.length) &&
      c.clauses.length &&
      c.clauses.every(isTerm)
    )
      groups.push(mkGroup(c.clauses.map((t) => t.text)));
    else return null;
  }
  return groups;
}

export function exactExprToBuilderState(expr: ExactExpr | null): ExactBuilderState {
  if (!expr) return createEmptyExactBuilderState();
  const unsup = () => ({ ...createEmptyExactBuilderState(), unsupportedCustomExpr: expr });
  if (expr.op === "term") return mkState("and", [mkGroup([expr.text])]);
  if (expr.op === "or") {
    if (expr.clauses.every(isTerm))
      return mkState("and", [mkGroup(expr.clauses.map((c) => c.text))]);
    const g = extractGroups(expr.clauses, "and");
    return g ? mkState("or", g) : unsup();
  }
  const rawEx = expr.exclude ?? [];
  if (!rawEx.every(isTerm)) return unsup();
  const ex = rawEx.map((n) => n.text);
  const first = expr.clauses[0];
  if (
    expr.clauses.length === 1 &&
    first?.op === "or" &&
    first.clauses.some((c) => c.op === "and")
  ) {
    const g = extractGroups(first.clauses, "and");
    return g ? mkState("or", g, ex) : unsup();
  }
  const g = extractGroups(expr.clauses, "or");
  return g ? mkState("and", g.length ? g : [mkGroup([""])], ex) : unsup();
}

export function builderStateToExactExpr(state: ExactBuilderState): ExactExpr | null {
  if (state.unsupportedCustomExpr) return state.unsupportedCustomExpr;
  const cleaned = state.groups.map((g) => trimAll(g.terms)).filter((t) => t.length > 0);
  if (!cleaned.length) return null;
  const innerOp: ExactOuterOp = state.outerOp === "and" ? "or" : "and";
  const exprs: ExactExpr[] = cleaned.map((ts) =>
    ts.length === 1
      ? { op: "term", text: ts[0]! }
      : { op: innerOp, clauses: ts.map((text) => ({ op: "term" as const, text })) },
  );
  const exclude: ExactTerm[] = trimAll(state.exclude).map((text) => ({ op: "term", text }));
  if (exprs.length === 1 && !exclude.length) return exprs[0]!;
  if (state.outerOp === "and")
    return exclude.length ? { op: "and", clauses: exprs, exclude } : { op: "and", clauses: exprs };
  const orExpr: ExactExpr = exprs.length === 1 ? exprs[0]! : { op: "or", clauses: exprs };
  return !exclude.length
    ? orExpr
    : { op: "and", clauses: orExpr.op === "and" ? orExpr.clauses : [orExpr], exclude };
}

export const countBuilderTerms = (s: ExactBuilderState) =>
  s.groups.reduce((n, g) => n + trimAll(g.terms).length, trimAll(s.exclude).length);
export function validateExactBuilder(
  s: ExactBuilderState,
  locale: Locale,
  caseSensitive: boolean,
  maxTerms: number,
  maxChars: number,
): "exclude_without_match" | "too_many_terms" | "term_too_long" | "case_sensitive_chs" | null {
  if (s.unsupportedCustomExpr) return null;
  const [pos, ex] = [s.groups.flatMap((g) => trimAll(g.terms)), trimAll(s.exclude)];
  if ([...pos, ...ex].some((t) => t.length > maxChars)) return "term_too_long";
  if (ex.length && !pos.length) return "exclude_without_match";
  if (pos.length + ex.length > maxTerms) return "too_many_terms";
  return caseSensitive && locale === "CHS" && pos.length ? "case_sensitive_chs" : null;
}
