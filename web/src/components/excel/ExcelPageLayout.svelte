<script lang="ts" module>
  import type { ExcelDiffCounts } from "@/generated/types";

  export interface ExcelPageMeta {
    readonly first_seen?: string | null;
    readonly total_lines?: number;
    readonly record_count?: number;
    readonly total_records?: number;
    readonly hash_count?: number;
    readonly byte_size?: number;
    readonly diff?: ExcelDiffCounts | null;
  }
</script>

<script lang="ts">
  import type { Snippet } from "svelte";

  import AppShell from "@/components/AppShell.svelte";
  import ExcelFileHeader from "@/components/excel/ExcelFileHeader.svelte";
  import KeyHistoryDrawer, {
    type HistoryTarget,
  } from "@/components/search/KeyHistoryDrawer.svelte";
  import type { BundleInfo, VersionOption } from "@/generated/types";
  import { buildExcelDiffUrl, buildExcelFileUrl } from "@/lib/excel-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";

  interface Props {
    bundle: BundleInfo;
    versions: readonly VersionOption[];
    supportedLocales: readonly Locale[];
    filename: string;
    channel: Channel;
    locale: Locale;
    secondaryLocale: Locale | null;
    activeTab: "records" | "json" | "diff";
    meta: ExcelPageMeta | null;
    diffCounts?: ExcelDiffCounts | null;
    highlightLine?: number | null;
    recordsLimit?: number;
    searchQuery?: string;
    stacked?: boolean;
    onChannelSwitch: (nextChannel: Channel) => void;
    onLocaleSwitch: (nextLocale: Locale) => void;
    onSecondaryToggle: () => void;
    children: Snippet<[openHistory: (textKey: string) => void, historyOpen: boolean]>;
  }

  let {
    bundle,
    versions,
    supportedLocales,
    filename,
    channel,
    locale,
    secondaryLocale,
    activeTab,
    meta,
    diffCounts,
    highlightLine = null,
    recordsLimit,
    searchQuery = "",
    stacked = false,
    onChannelSwitch,
    onLocaleSwitch,
    onSecondaryToggle,
    children,
  }: Props = $props();

  let historyTarget = $derived.by<HistoryTarget | null>(() => (void filename, null));
  const base = $derived({ channel, locale, secondaryLocale });
  const pageTitle = $derived(
    `${activeTab === "diff" ? `${filename} ${i18n.t.excel.file.tabDiff}` : filename} — ${i18n.t.nav.excel} — ${i18n.t.siteName}`,
  );
  const openHistory = (textKey: string): void => {
    historyTarget = { textKey, textSource: "TextMap", locale, secondaryLocale, channel };
  };
</script>

<svelte:head>
  <title>{pageTitle}</title>
</svelte:head>

<AppShell {bundle} {channel} {locale} activeNav="excel" {onChannelSwitch}>
  <div class="flex flex-col gap-4">
    <ExcelFileHeader
      {filename}
      {channel}
      {locale}
      {secondaryLocale}
      {supportedLocales}
      shortSha={bundle.short_sha}
      {activeTab}
      firstSeen={meta?.first_seen ?? null}
      totalLines={meta?.total_lines ?? 0}
      recordCount={meta?.total_records ?? meta?.record_count ?? 0}
      hashCount={meta?.hash_count ?? 0}
      byteSize={meta?.byte_size ?? 0}
      diffCounts={diffCounts !== undefined ? diffCounts : (meta?.diff ?? null)}
      recordsHref={buildExcelFileUrl(filename, {
        ...base,
        view: "records",
        line: activeTab === "json" ? highlightLine : null,
        limit: recordsLimit,
      })}
      jsonHref={buildExcelFileUrl(filename, { ...base, view: "json", line: highlightLine })}
      diffHref={buildExcelDiffUrl(filename, base)}
      {searchQuery}
      {onLocaleSwitch}
      {onSecondaryToggle}
    />
    {@render children(openHistory, historyTarget !== null)}
  </div>

  <KeyHistoryDrawer
    target={historyTarget}
    {versions}
    shortSha={bundle.short_sha}
    {stacked}
    onClose={() => (historyTarget = null)}
  />
</AppShell>
