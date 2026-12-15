const FILENAME_SUFFIXES: readonly string[] = [
  "ExcelConfigData",
  "ExcelConifgData",
  "ConfigData",
  "Data",
];

export function splitExcelFilename(filename: string): readonly [stem: string, suffix: string] {
  for (const suffix of FILENAME_SUFFIXES) {
    if (filename.endsWith(suffix) && filename.length > suffix.length) {
      return [filename.slice(0, -suffix.length), suffix];
    }
  }
  return [filename, ""];
}

export function matchesExcelFilenameQuery(filename: string, rawQuery: string): boolean {
  const trimmed = rawQuery.trim();
  if (trimmed.length === 0) {
    return true;
  }
  const haystack = filename.toLowerCase();
  return trimmed
    .toLowerCase()
    .split(/\s+/)
    .every((token) => haystack.includes(token));
}

export function formatByteSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) {
    return "0 B";
  }
  if (bytes < 1024) {
    return `${Math.round(bytes)} B`;
  }
  const kb = bytes / 1024;
  if (kb < 1024) {
    return kb >= 100 ? `${Math.round(kb)} KB` : `${kb.toFixed(1)} KB`;
  }
  const mb = kb / 1024;
  return mb >= 100 ? `${Math.round(mb)} MB` : `${mb.toFixed(1)} MB`;
}

export function versionSortKey(version: string | null | undefined): number {
  if (!version) {
    return -1;
  }
  const parts = version.split(".");
  const major = Number.parseInt(parts[0] ?? "0", 10);
  const minor = Number.parseInt(parts[1] ?? "0", 10);
  const patch = parts.length >= 3 ? Number.parseInt(parts[2] ?? "0", 10) : 0;
  if (!Number.isFinite(major) || !Number.isFinite(minor) || !Number.isFinite(patch)) {
    return -1;
  }
  return major * 10_000 + minor * 100 + patch;
}
