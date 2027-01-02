import type { VersionSpanRange } from "@/generated/types";

const FILENAME_SUFFIXES = ["ExcelConfigData", "ExcelConifgData", "ConfigData", "Data"] as const;
const VALUE_COLOR_CLASSES = {
  string: "text-code-string",
  number: "text-code-number",
  keyword: "text-code-keyword",
  punct: "text-muted-foreground",
} as const;
export type JsonValueKind = keyof typeof VALUE_COLOR_CLASSES;
export const valueColorClass = (kind: JsonValueKind) => VALUE_COLOR_CLASSES[kind];
export function splitExcelFilename(filename: string): readonly [stem: string, suffix: string] {
  const s = FILENAME_SUFFIXES.find((x) => filename.endsWith(x) && filename.length > x.length);
  return s ? [filename.slice(0, -s.length), s] : [filename, ""];
}
export const splitCamelCaseSegments = (text: string): readonly string[] =>
  text
    ? text.split(/(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])|(?<=[/_-])(?=.)/).filter(Boolean)
    : [];
export const splitPathSegments = (text: string): readonly string[] =>
  text ? text.split(/(?<=[/_-])(?=.)/).filter(Boolean) : [];
export const matchesExcelFilenameQuery = (filename: string, rawQuery: string) => {
  const [q, hay] = [rawQuery.trim().toLowerCase(), filename.toLowerCase()];
  return !q || q.split(/\s+/).every((tok) => hay.includes(tok));
};
export function formatByteSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  const kb = bytes / 1024;
  const [val, unit] = kb < 1024 ? [kb, "KB"] : [kb / 1024, "MB"];
  return `${val >= 100 ? Math.round(val) : val.toFixed(1)} ${unit}`;
}
export function hasNonTrivialVersionSpans(
  firstSeen: string | null | undefined,
  versionSpans: string | null | undefined,
  spanRanges: readonly VersionSpanRange[] | null | undefined,
  latestVersion: string | null | undefined,
): boolean {
  if (!versionSpans) return false;
  if ((spanRanges?.length ?? 0) > 1) return true;
  if (!firstSeen || !latestVersion) return false;
  return versionSpans !== firstSeen && versionSpans !== `${firstSeen}-${latestVersion}`;
}
