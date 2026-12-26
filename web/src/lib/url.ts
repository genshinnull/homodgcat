import type { Channel, Locale } from "@/lib/search-url.ts";

export type QueryValue = string | number | boolean | null | undefined;
export type QueryParams =
  | Readonly<Record<string, QueryValue>>
  | Iterable<readonly [string, QueryValue]>;

export interface CommonUrlOpts {
  readonly channel?: Channel;
  readonly locale?: Locale;
  readonly secondaryLocale?: Locale | null;
}

export const encodePathSegment = (segment: string): string =>
  encodeURIComponent(segment).replaceAll("%3A", ":");

export const channelQuery = (channel?: Channel): "BETA" | undefined =>
  channel === "BETA" ? "BETA" : undefined;

export const nonEmpty = (value: string | null | undefined): string | undefined => {
  const trimmed = value?.trim();
  return trimmed || undefined;
};

export const commonQueryParams = (opts: CommonUrlOpts) => ({
  channel: channelQuery(opts.channel),
  locale: opts.locale === "EN" ? "EN" : undefined,
  secondary: Boolean(opts.secondaryLocale),
});

export function buildQueryUrl(path: string, params?: QueryParams, hash?: string | null): string {
  const [pathname = path, existingQuery = ""] = path.split("?", 2);
  const search = new URLSearchParams(existingQuery);
  if (params !== undefined) {
    const entries: Iterable<readonly [string, QueryValue]> =
      Symbol.iterator in params
        ? (params as Iterable<readonly [string, QueryValue]>)
        : Object.entries(params);
    for (const [key, value] of entries) {
      if (value === undefined || value === null || value === false) continue;
      const str = value === true ? "1" : String(value);
      if (str.length > 0) search.set(key, str);
    }
  }
  const qs = search.toString();
  const suffix = hash ? `#${hash.replace(/^#/, "")}` : "";
  return `${pathname}${qs ? `?${qs}` : ""}${suffix}`;
}
