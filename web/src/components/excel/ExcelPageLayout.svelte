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

  let p: Props = $props();
  let historyTarget = $derived.by<HistoryTarget | null>(() => (void p.filename, null));
  const base = $derived({
    channel: p.channel,
    locale: p.locale,
    secondaryLocale: p.secondaryLocale,
  });
  const hl = $derived(p.highlightLine ?? null);
  const tabUrl = (view: "records" | "json", extra?: { line?: number | null; limit?: number }) =>
    buildExcelFileUrl(p.filename, { ...base, view, ...extra });
  const pageTitle = $derived(
    `${p.activeTab === "diff" ? `${p.filename} ${i18n.t.excel.file.tabDiff}` : p.filename} — ${i18n.t.nav.excel} — ${i18n.t.siteName}`,
  );
  const openHistory = (textKey: string): void => {
    historyTarget = { textKey, textSource: "TextMap", ...base };
  };
</script>

<svelte:head><title>{pageTitle}</title></svelte:head>

<AppShell
  bundle={p.bundle}
  channel={p.channel}
  locale={p.locale}
  activeNav="excel"
  onChannelSwitch={p.onChannelSwitch}
>
  <div class="flex flex-col gap-4">
    <ExcelFileHeader
      filename={p.filename}
      {...base}
      supportedLocales={p.supportedLocales}
      shortSha={p.bundle.short_sha}
      activeTab={p.activeTab}
      firstSeen={p.meta?.first_seen ?? null}
      totalLines={p.meta?.total_lines ?? 0}
      recordCount={p.meta?.total_records ?? p.meta?.record_count ?? 0}
      hashCount={p.meta?.hash_count ?? 0}
      byteSize={p.meta?.byte_size ?? 0}
      diffCounts={p.diffCounts !== undefined ? p.diffCounts : (p.meta?.diff ?? null)}
      recordsHref={tabUrl("records", {
        line: p.activeTab === "json" ? hl : null,
        limit: p.recordsLimit,
      })}
      jsonHref={tabUrl("json", { line: hl })}
      diffHref={buildExcelDiffUrl(p.filename, base)}
      searchQuery={p.searchQuery ?? ""}
      onLocaleSwitch={p.onLocaleSwitch}
      onSecondaryToggle={p.onSecondaryToggle}
    />
    {@render p.children(openHistory, historyTarget !== null)}
  </div>
  <KeyHistoryDrawer
    target={historyTarget}
    versions={p.versions}
    shortSha={p.bundle.short_sha}
    stacked={p.stacked ?? false}
    onClose={() => (historyTarget = null)}
  />
</AppShell>
