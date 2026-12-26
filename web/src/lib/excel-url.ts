import type { BundleInfo, ExcelRef } from "@/generated/types";
import type { Channel, Locale } from "@/lib/search-url.ts";
import * as u from "@/lib/url.ts";

export type ExcelChangeKind = "added" | "modified" | "removed";
type Paged = u.CommonUrlOpts & Readonly<{ q?: string; page?: number; limit?: number }>;
type FileOpts = Paged &
  Readonly<{
    view?: "records" | "json";
    cs?: boolean;
    regex?: boolean;
    line?: number | null;
    record?: string | null;
  }>;
type DiffOpts = Paged & Readonly<{ kind?: ExcelChangeKind | null; field?: string | null }>;

const EXPLICIT_LINE_RE = /^(?:[lL]:?|:|line\s*:?\s*)(\d+)$/;
const parseLine = (raw: string) => {
  const n = Number.parseInt(raw, 10);
  return Number.isSafeInteger(n) && n >= 1 ? ({ kind: "line", line: n } as const) : null;
};
export const resolveExcelDiffFromVersion = (
  ch: Channel,
  from: string | null | undefined,
  b: Pick<BundleInfo, "previous_rel" | "latest_rel">,
) => from ?? (ch === "BETA" ? b.latest_rel : b.previous_rel);
export const buildExcelIndexUrl = (p: u.CommonUrlOpts & { readonly q?: string } = {}) =>
  u.buildQueryUrl("/excel", { ...u.commonQueryParams(p), secondary: false, q: u.nonEmpty(p.q) });
export function buildExcelFileUrl(filename: string, p: FileOpts = {}): string {
  const [isJson, record] = [p.view === "json", u.nonEmpty(p.record)?.replace(/^#/, "")];
  return u.buildQueryUrl(`/excel/${encodeURIComponent(filename)}`, {
    ...u.commonQueryParams(p),
    view: isJson ? "json" : undefined,
    q: isJson ? p.q || undefined : u.nonEmpty(p.q),
    cs: isJson && Boolean(p.cs),
    regex: isJson && Boolean(p.regex),
    record,
    line: record === undefined && p.line != null && p.line >= 1 ? p.line : undefined,
    ...u.pageParams(p.page, p.limit, 25, !isJson),
  });
}
export const buildExcelDiffUrl = (filename: string, p: DiffOpts = {}) =>
  u.buildQueryUrl(`/excel/${encodeURIComponent(filename)}/diff`, {
    ...u.commonQueryParams(p),
    kind: p.kind ?? undefined,
    field: u.nonEmpty(p.field),
    q: u.nonEmpty(p.q),
    ...u.pageParams(p.page, p.limit),
  });
export const buildExcelChangelogUrl = (p: Readonly<{ channel?: Channel; locale?: Locale }> = {}) =>
  u.buildQueryUrl("/changelog/excel", u.commonQueryParams(p));
export const buildExcelRefUrl = (
  ref: Pick<ExcelRef, "filename" | "first_line">,
  o: u.CommonUrlOpts = {},
) => buildExcelFileUrl(ref.filename, { ...o, view: "records", line: ref.first_line });

export function parseJumpInput(
  raw: string,
  opts: Readonly<{ defaultBare?: "record" | "line" }> = {},
) {
  const s = raw.trim();
  if (!s) return null;
  const m = EXPLICIT_LINE_RE.exec(s);
  if (m) return parseLine(m[1] ?? "");
  if (s.startsWith("#")) {
    const recordId = s.slice(1).trim();
    return recordId ? ({ kind: "record", recordId } as const) : null;
  }
  return opts.defaultBare === "line" && /^\d+$/.test(s)
    ? parseLine(s)
    : ({ kind: "record", recordId: s } as const);
}
