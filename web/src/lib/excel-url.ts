import type { BundleInfo, ExcelRef } from "@/generated/types";
import type { Channel, Locale } from "@/lib/search-url.ts";

type ExcelViewMode = "records" | "json";
export type ExcelChangeKind = "added" | "modified" | "removed";

const DEFAULT_EXCEL_RECORDS_LIMIT = 25;
const DEFAULT_EXCEL_DIFF_LIMIT = 50;

interface ExcelIndexUrlParams {
  readonly channel?: Channel;
  readonly locale?: Locale;
  readonly q?: string;
}

interface ExcelFileUrlParams {
  readonly channel?: Channel;
  readonly locale?: Locale;
  readonly secondaryLocale?: Locale | null;
  readonly view?: ExcelViewMode;
  readonly q?: string;
  readonly cs?: boolean;
  readonly regex?: boolean;
  readonly line?: number | null;
  readonly record?: string | null;
  readonly page?: number;
  readonly limit?: number;
}

interface ExcelDiffUrlParams {
  readonly channel?: Channel;
  readonly locale?: Locale;
  readonly secondaryLocale?: Locale | null;
  readonly kind?: ExcelChangeKind | null;
  readonly field?: string | null;
  readonly q?: string;
  readonly page?: number;
  readonly limit?: number;
}

type ParsedJumpTarget =
  | { readonly kind: "line"; readonly line: number }
  | { readonly kind: "record"; readonly recordId: string };

const EXPLICIT_LINE_RE = /^(?:[lL]:?|:|line\s*:?\s*)(\d+)$/;
const POSITIVE_INT_RE = /^\d+$/;

function encodePathSegment(filename: string): string {
  return encodeURIComponent(filename);
}

export function resolveExcelDiffFromVersion(
  channel: Channel,
  diffFromVersion: string | null | undefined,
  bundle: Pick<BundleInfo, "previous_rel" | "latest_rel">,
): string | null {
  return diffFromVersion ?? (channel === "BETA" ? bundle.latest_rel : bundle.previous_rel);
}

export function buildExcelIndexUrl(params: ExcelIndexUrlParams = {}): string {
  const qs = new URLSearchParams();
  if (params.channel && params.channel !== "REL") {
    qs.set("channel", params.channel);
  }
  if (params.locale && params.locale !== "CHS") {
    qs.set("locale", params.locale);
  }
  const trimmedQ = params.q?.trim() ?? "";
  if (trimmedQ.length > 0) {
    qs.set("q", trimmedQ);
  }
  const encoded = qs.toString();
  return encoded ? `/excel?${encoded}` : "/excel";
}

export function buildExcelFileUrl(filename: string, params: ExcelFileUrlParams = {}): string {
  const basePath = `/excel/${encodePathSegment(filename)}`;
  const qs = new URLSearchParams();
  if (params.channel && params.channel !== "REL") {
    qs.set("channel", params.channel);
  }
  if (params.locale && params.locale !== "CHS") {
    qs.set("locale", params.locale);
  }
  if (params.secondaryLocale) {
    qs.set("secondary", "1");
  }
  const view: ExcelViewMode = params.view ?? "records";
  if (view !== "records") {
    qs.set("view", view);
  }
  if (view === "records") {
    const trimmedQ = params.q?.trim() ?? "";
    if (trimmedQ.length > 0) {
      qs.set("q", trimmedQ);
    }
    if (params.record && params.record.trim().length > 0) {
      qs.set("record", params.record.trim().replace(/^#/, ""));
    } else if (params.line !== undefined && params.line !== null && params.line >= 1) {
      qs.set("line", String(params.line));
    }
    if (params.page !== undefined && params.page > 1) {
      qs.set("page", String(params.page));
    }
    if (params.limit !== undefined && params.limit !== DEFAULT_EXCEL_RECORDS_LIMIT) {
      qs.set("limit", String(params.limit));
    }
  } else {
    const rawQ = params.q ?? "";
    if (rawQ.length > 0) {
      qs.set("q", rawQ);
    }
    if (params.cs) {
      qs.set("cs", "1");
    }
    if (params.regex) {
      qs.set("regex", "1");
    }
    if (params.record && params.record.trim().length > 0) {
      qs.set("record", params.record.trim().replace(/^#/, ""));
    } else if (params.line !== undefined && params.line !== null && params.line >= 1) {
      qs.set("line", String(params.line));
    }
  }
  const encoded = qs.toString();
  return encoded ? `${basePath}?${encoded}` : basePath;
}

export function buildExcelDiffUrl(filename: string, params: ExcelDiffUrlParams = {}): string {
  const basePath = `/excel/${encodePathSegment(filename)}/diff`;
  const qs = new URLSearchParams();
  if (params.channel && params.channel !== "REL") {
    qs.set("channel", params.channel);
  }
  if (params.locale && params.locale !== "CHS") {
    qs.set("locale", params.locale);
  }
  if (params.secondaryLocale) {
    qs.set("secondary", "1");
  }
  if (params.kind) {
    qs.set("kind", params.kind);
  }
  if (params.field && params.field.trim().length > 0) {
    qs.set("field", params.field.trim());
  }
  const trimmedQ = params.q?.trim() ?? "";
  if (trimmedQ.length > 0) {
    qs.set("q", trimmedQ);
  }
  if (params.page !== undefined && params.page > 1) {
    qs.set("page", String(params.page));
  }
  if (params.limit !== undefined && params.limit !== DEFAULT_EXCEL_DIFF_LIMIT) {
    qs.set("limit", String(params.limit));
  }
  const encoded = qs.toString();
  return encoded ? `${basePath}?${encoded}` : basePath;
}

export function buildExcelChangelogUrl(
  params: { readonly channel?: Channel; readonly locale?: Locale } = {},
): string {
  const qs = new URLSearchParams();
  if (params.channel && params.channel !== "REL") {
    qs.set("channel", params.channel);
  }
  if (params.locale && params.locale !== "CHS") {
    qs.set("locale", params.locale);
  }
  const encoded = qs.toString();
  return encoded ? `/changelog/excel?${encoded}` : "/changelog/excel";
}

export function buildExcelRefUrl(
  ref: Pick<ExcelRef, "filename" | "first_line">,
  options: {
    readonly channel?: Channel;
    readonly locale?: Locale;
    readonly secondaryLocale?: Locale | null;
  } = {},
): string {
  return buildExcelFileUrl(ref.filename, {
    channel: options.channel,
    locale: options.locale,
    secondaryLocale: options.secondaryLocale,
    view: "records",
    line: ref.first_line,
  });
}

export function parseJumpInput(
  raw: string,
  options: { readonly defaultBare?: "record" | "line" } = {},
): ParsedJumpTarget | null {
  const trimmed = raw.trim();
  if (trimmed.length === 0) {
    return null;
  }
  const lineMatch = EXPLICIT_LINE_RE.exec(trimmed);
  if (lineMatch !== null) {
    const parsed = Number.parseInt(lineMatch[1] ?? "", 10);
    if (Number.isSafeInteger(parsed) && parsed >= 1) {
      return { kind: "line", line: parsed };
    }
    return null;
  }
  if (trimmed.startsWith("#")) {
    const recordId = trimmed.slice(1).trim();
    return recordId.length > 0 ? { kind: "record", recordId } : null;
  }
  if (options.defaultBare === "line" && POSITIVE_INT_RE.test(trimmed)) {
    const parsed = Number.parseInt(trimmed, 10);
    if (Number.isSafeInteger(parsed) && parsed >= 1) {
      return { kind: "line", line: parsed };
    }
    return null;
  }
  return { kind: "record", recordId: trimmed };
}
