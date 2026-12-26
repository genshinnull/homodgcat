import type { BundleInfo, ExcelRef } from "@/generated/types";
import type { Channel, Locale } from "@/lib/search-url.ts";
import { buildQueryUrl, commonQueryParams, nonEmpty, type CommonUrlOpts } from "@/lib/url.ts";

export type ExcelChangeKind = "added" | "modified" | "removed";

const EXPLICIT_LINE_RE = /^(?:[lL]:?|:|line\s*:?\s*)(\d+)$/;
const parsePositiveInt = (raw: string): number | null => {
  const n = Number.parseInt(raw, 10);
  return Number.isSafeInteger(n) && n >= 1 ? n : null;
};

export const resolveExcelDiffFromVersion = (
  channel: Channel,
  diffFromVersion: string | null | undefined,
  bundle: Pick<BundleInfo, "previous_rel" | "latest_rel">,
): string | null =>
  diffFromVersion ?? (channel === "BETA" ? bundle.latest_rel : bundle.previous_rel);

export const buildExcelIndexUrl = (params: CommonUrlOpts & { readonly q?: string } = {}): string =>
  buildQueryUrl("/excel", {
    ...commonQueryParams(params),
    secondary: false,
    q: nonEmpty(params.q),
  });

export function buildExcelFileUrl(
  filename: string,
  params: CommonUrlOpts & {
    readonly view?: "records" | "json";
    readonly q?: string;
    readonly cs?: boolean;
    readonly regex?: boolean;
    readonly line?: number | null;
    readonly record?: string | null;
    readonly page?: number;
    readonly limit?: number;
  } = {},
): string {
  const isJson = params.view === "json";
  const record = nonEmpty(params.record)?.replace(/^#/, "");
  return buildQueryUrl(`/excel/${encodeURIComponent(filename)}`, {
    ...commonQueryParams(params),
    view: isJson ? "json" : undefined,
    q: isJson ? params.q || undefined : nonEmpty(params.q),
    cs: isJson && Boolean(params.cs),
    regex: isJson && Boolean(params.regex),
    record,
    line: record === undefined && params.line != null && params.line >= 1 ? params.line : undefined,
    page: !isJson && params.page != null && params.page > 1 ? params.page : undefined,
    limit: !isJson && params.limit != null && params.limit !== 25 ? params.limit : undefined,
  });
}

export const buildExcelDiffUrl = (
  filename: string,
  params: CommonUrlOpts & {
    readonly kind?: ExcelChangeKind | null;
    readonly field?: string | null;
    readonly q?: string;
    readonly page?: number;
    readonly limit?: number;
  } = {},
): string =>
  buildQueryUrl(`/excel/${encodeURIComponent(filename)}/diff`, {
    ...commonQueryParams(params),
    kind: params.kind ?? undefined,
    field: nonEmpty(params.field),
    q: nonEmpty(params.q),
    page: params.page != null && params.page > 1 ? params.page : undefined,
    limit: params.limit != null && params.limit !== 50 ? params.limit : undefined,
  });

export const buildExcelChangelogUrl = (
  params: { readonly channel?: Channel; readonly locale?: Locale } = {},
): string => buildQueryUrl("/changelog/excel", commonQueryParams(params));

export const buildExcelRefUrl = (
  ref: Pick<ExcelRef, "filename" | "first_line">,
  options: CommonUrlOpts = {},
): string => buildExcelFileUrl(ref.filename, { ...options, view: "records", line: ref.first_line });

export function parseJumpInput(
  raw: string,
  options: { readonly defaultBare?: "record" | "line" } = {},
) {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const lineMatch = EXPLICIT_LINE_RE.exec(trimmed);
  if (lineMatch) {
    const line = parsePositiveInt(lineMatch[1] ?? "");
    return line !== null ? ({ kind: "line", line } as const) : null;
  }
  if (trimmed.startsWith("#")) {
    const recordId = trimmed.slice(1).trim();
    return recordId ? ({ kind: "record", recordId } as const) : null;
  }
  if (options.defaultBare === "line" && /^\d+$/.test(trimmed)) {
    const line = parsePositiveInt(trimmed);
    return line !== null ? ({ kind: "line", line } as const) : null;
  }
  return { kind: "record", recordId: trimmed } as const;
}
