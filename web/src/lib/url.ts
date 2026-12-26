import type { Channel, Locale } from "@/lib/search-url.ts";

type QueryValue = string | number | boolean | null | undefined;
export type CommonUrlOpts = Readonly<{
  channel?: Channel;
  locale?: Locale;
  secondaryLocale?: Locale | null;
}>;

export const encodePathSegment = (segment: string) =>
  encodeURIComponent(segment).replaceAll("%3A", ":");
export const channelQuery = (channel?: Channel): "BETA" | undefined =>
  channel === "BETA" ? "BETA" : undefined;
export const nonEmpty = (value: string | null | undefined) => value?.trim() || undefined;
export const commonQueryParams = (opts: CommonUrlOpts) => ({
  channel: channelQuery(opts.channel),
  locale: opts.locale === "EN" ? "EN" : undefined,
  secondary: Boolean(opts.secondaryLocale),
});
export const pageParams = (
  page?: number | null,
  limit?: number | null,
  def = 50,
  enabled = true,
) => ({
  page: enabled && page != null && page > 1 ? page : undefined,
  limit: enabled && limit != null && limit !== def ? limit : undefined,
});
export function buildQueryUrl(
  path: string,
  params?: Readonly<Record<string, QueryValue>>,
  hash?: string | null,
): string {
  const [pathname = path, existingQuery = ""] = path.split("?", 2);
  const search = new URLSearchParams(existingQuery);
  for (const [k, v] of Object.entries(params ?? {})) {
    if (v == null || v === false) continue;
    const str = v === true ? "1" : String(v);
    if (str) search.set(k, str);
  }
  const qs = search.toString();
  return `${pathname}${qs ? `?${qs}` : ""}${hash ? `#${hash.replace(/^#/, "")}` : ""}`;
}
