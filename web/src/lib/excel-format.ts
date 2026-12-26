const FILENAME_SUFFIXES = ["ExcelConfigData", "ExcelConifgData", "ConfigData", "Data"] as const;
const VALUE_COLOR_CLASSES = {
  string: "text-code-string",
  number: "text-code-number",
  keyword: "text-code-keyword",
  punct: "text-muted-foreground",
} as const;

export type JsonValueKind = keyof typeof VALUE_COLOR_CLASSES;
export const valueColorClass = (kind: JsonValueKind): string => VALUE_COLOR_CLASSES[kind];

export function splitExcelFilename(filename: string): readonly [stem: string, suffix: string] {
  const suffix = FILENAME_SUFFIXES.find((s) => filename.endsWith(s) && filename.length > s.length);
  return suffix ? [filename.slice(0, -suffix.length), suffix] : [filename, ""];
}

export function matchesExcelFilenameQuery(filename: string, rawQuery: string): boolean {
  const trimmed = rawQuery.trim().toLowerCase();
  if (!trimmed) return true;
  const hay = filename.toLowerCase();
  return trimmed.split(/\s+/).every((tok) => hay.includes(tok));
}

export function formatByteSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  const kb = bytes / 1024;
  const [val, unit] = kb < 1024 ? [kb, "KB"] : [kb / 1024, "MB"];
  return `${val >= 100 ? Math.round(val) : val.toFixed(1)} ${unit}`;
}

export function versionSortKey(version: string | null | undefined): number {
  if (!version) return -1;
  const [a = "0", b = "0", c] = version.split(".");
  const [maj, min, pat] = [
    Number.parseInt(a, 10),
    Number.parseInt(b, 10),
    c ? Number.parseInt(c, 10) : 0,
  ];
  return Number.isFinite(maj) && Number.isFinite(min) && Number.isFinite(pat)
    ? maj * 10_000 + min * 100 + pat
    : -1;
}
