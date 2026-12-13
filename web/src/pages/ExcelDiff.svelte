<script lang="ts">
  import { router } from "@inertiajs/svelte";

  import AppShell from "@/components/AppShell.svelte";
  import ExcelDiffView from "@/components/excel/ExcelDiffView.svelte";
  import ExcelFileHeader from "@/components/excel/ExcelFileHeader.svelte";
  import KeyHistoryDrawer, {
    type HistoryTarget,
  } from "@/components/search/KeyHistoryDrawer.svelte";
  import type { ExcelDiffPageProps } from "@/generated/types";
  import { buildExcelDiffUrl, buildExcelFileUrl } from "@/lib/excel-url.ts";
  import { getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";

  let {
    bundle,
    supported_locales,
    versions,
    filename,
    state: queryState,
    patch_summary,
    diff,
    file_meta,
    counterpart_diff,
    error,
  }: ExcelDiffPageProps = $props();

  let historyTarget = $derived.by<HistoryTarget | null>(() => {
    void filename;
    return null;
  });

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));

  const fileExists = $derived(diff !== null ? (diff.file_exists ?? true) : file_meta !== null);
  const firstSeen = $derived(file_meta?.first_seen ?? diff?.first_seen ?? null);
  const totalLines = $derived(file_meta?.total_lines ?? null);
  const recordCount = $derived(file_meta?.record_count ?? null);
  const hashCount = $derived(file_meta?.hash_count ?? null);
  const byteSize = $derived(file_meta?.byte_size ?? null);
  const diffCounts = $derived(diff?.counts ?? file_meta?.diff ?? null);

  const recordsHref = $derived(
    buildExcelFileUrl(filename, {
      channel: queryState.channel,
      locale: queryState.locale,
      secondaryLocale: queryState.secondary_locale,
      view: "records",
    }),
  );

  const jsonHref = $derived(
    buildExcelFileUrl(filename, {
      channel: queryState.channel,
      locale: queryState.locale,
      secondaryLocale: queryState.secondary_locale,
      view: "json",
    }),
  );

  const diffHref = $derived(
    buildExcelDiffUrl(filename, {
      channel: queryState.channel,
      locale: queryState.locale,
      secondaryLocale: queryState.secondary_locale,
    }),
  );

  const pageTitle = $derived(
    `${filename} ${t.excel.file.tabDiff} — ${t.nav.excel} — ${t.siteName}`,
  );

  function handleChannelSwitch(nextChannel: Channel): void {
    router.get(
      buildExcelDiffUrl(filename, {
        channel: nextChannel,
        locale: queryState.locale,
        secondaryLocale: queryState.secondary_locale,
      }),
    );
  }

  function handleLocaleSwitch(nextLocale: Locale): void {
    const nextSecondary: Locale | null =
      queryState.secondary_locale !== null ? (nextLocale === "CHS" ? "EN" : "CHS") : null;
    router.get(
      buildExcelDiffUrl(filename, {
        channel: queryState.channel,
        locale: nextLocale,
        secondaryLocale: nextSecondary,
        kind: queryState.kind,
        field: queryState.field,
        q: queryState.q,
        page: 1,
        limit: queryState.limit,
      }),
    );
  }

  function handleSecondaryToggle(): void {
    const nextSecondary: Locale | null =
      queryState.secondary_locale !== null ? null : queryState.locale === "CHS" ? "EN" : "CHS";
    router.get(
      buildExcelDiffUrl(filename, {
        channel: queryState.channel,
        locale: queryState.locale,
        secondaryLocale: nextSecondary,
        kind: queryState.kind,
        field: queryState.field,
        q: queryState.q,
        page: queryState.page,
        limit: queryState.limit,
      }),
    );
  }

  function handleOpenHistory(textKey: string): void {
    historyTarget = {
      textKey,
      textSource: "TextMap",
      locale: queryState.locale,
      secondaryLocale: queryState.secondary_locale,
      channel: queryState.channel,
    };
  }
</script>

<svelte:head>
  <title>{pageTitle}</title>
</svelte:head>

<AppShell
  {bundle}
  channel={queryState.channel}
  locale={queryState.locale}
  activeNav="excel"
  onChannelSwitch={handleChannelSwitch}
>
  <div class="flex flex-col gap-4">
    <ExcelFileHeader
      {filename}
      channel={queryState.channel}
      locale={queryState.locale}
      secondaryLocale={queryState.secondary_locale}
      supportedLocales={supported_locales}
      shortSha={bundle.short_sha}
      patchSummary={patch_summary}
      activeTab="diff"
      {fileExists}
      {firstSeen}
      {totalLines}
      {recordCount}
      {hashCount}
      {byteSize}
      {diffCounts}
      {recordsHref}
      {jsonHref}
      {diffHref}
      onLocaleSwitch={handleLocaleSwitch}
      onSecondaryToggle={handleSecondaryToggle}
    />

    <ExcelDiffView
      {filename}
      state={queryState}
      patchSummary={patch_summary}
      {diff}
      fileMeta={file_meta}
      counterpartDiff={counterpart_diff}
      {error}
      onOpenHistory={handleOpenHistory}
    />
  </div>

  <KeyHistoryDrawer
    target={historyTarget}
    {versions}
    shortSha={bundle.short_sha}
    onClose={() => {
      historyTarget = null;
    }}
  />
</AppShell>
