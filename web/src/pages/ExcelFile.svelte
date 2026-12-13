<script lang="ts">
  import { router } from "@inertiajs/svelte";

  import AppShell from "@/components/AppShell.svelte";
  import ExcelFileHeader from "@/components/excel/ExcelFileHeader.svelte";
  import ExcelJsonView from "@/components/excel/ExcelJsonView.svelte";
  import ExcelRecordsView from "@/components/excel/ExcelRecordsView.svelte";
  import KeyHistoryDrawer, {
    type HistoryTarget,
  } from "@/components/search/KeyHistoryDrawer.svelte";
  import type { ExcelFilePageProps } from "@/generated/types";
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
    records_data,
    file_data,
    error,
  }: ExcelFilePageProps = $props();

  let historyTarget = $derived.by<HistoryTarget | null>(() => {
    void filename;
    return null;
  });

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));

  const firstSeen = $derived(records_data?.first_seen ?? file_data?.first_seen ?? null);
  const totalLines = $derived(records_data?.total_lines ?? file_data?.total_lines ?? null);
  const recordCount = $derived(records_data?.total_records ?? file_data?.record_count ?? null);
  const hashCount = $derived(records_data?.hash_count ?? file_data?.hash_count ?? null);
  const byteSize = $derived(records_data?.byte_size ?? file_data?.byte_size ?? null);
  const diffCounts = $derived(records_data?.diff ?? file_data?.diff ?? null);

  const activeHighlightLine = $derived(
    records_data?.highlight_line ?? file_data?.highlight_line ?? queryState.line,
  );

  const recordsHref = $derived(
    buildExcelFileUrl(filename, {
      channel: queryState.channel,
      locale: queryState.locale,
      secondaryLocale: queryState.secondary_locale,
      view: "records",
      line: queryState.view === "json" ? activeHighlightLine : null,
      limit: queryState.limit,
    }),
  );

  const jsonHref = $derived(
    buildExcelFileUrl(filename, {
      channel: queryState.channel,
      locale: queryState.locale,
      secondaryLocale: queryState.secondary_locale,
      view: "json",
      line: activeHighlightLine,
    }),
  );

  const diffHref = $derived(
    buildExcelDiffUrl(filename, {
      channel: queryState.channel,
      locale: queryState.locale,
      secondaryLocale: queryState.secondary_locale,
    }),
  );

  const pageTitle = $derived(`${filename} — ${t.nav.excel} — ${t.siteName}`);

  function handleChannelSwitch(nextChannel: Channel): void {
    router.get(
      buildExcelFileUrl(filename, {
        channel: nextChannel,
        locale: queryState.locale,
        secondaryLocale: queryState.secondary_locale,
        view: queryState.view,
        scope: queryState.scope,
        q: queryState.q,
        limit: queryState.limit,
      }),
    );
  }

  function handleLocaleSwitch(nextLocale: Locale): void {
    const nextSecondary: Locale | null =
      queryState.secondary_locale !== null ? (nextLocale === "CHS" ? "EN" : "CHS") : null;
    router.get(
      buildExcelFileUrl(filename, {
        channel: queryState.channel,
        locale: nextLocale,
        secondaryLocale: nextSecondary,
        view: queryState.view,
        scope: queryState.scope,
        q: queryState.q,
        line: queryState.line,
        record: queryState.record,
        start: queryState.start,
        page: queryState.q.trim().length > 0 ? 1 : queryState.page,
        limit: queryState.limit,
      }),
    );
  }

  function handleSecondaryToggle(): void {
    const nextSecondary: Locale | null =
      queryState.secondary_locale !== null ? null : queryState.locale === "CHS" ? "EN" : "CHS";
    router.get(
      buildExcelFileUrl(filename, {
        channel: queryState.channel,
        locale: queryState.locale,
        secondaryLocale: nextSecondary,
        view: queryState.view,
        scope: queryState.scope,
        q: queryState.q,
        line: queryState.line,
        record: queryState.record,
        start: queryState.start,
        page: queryState.q.trim().length > 0 ? 1 : queryState.page,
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
      activeTab={queryState.view === "json" ? "json" : "records"}
      fileExists={true}
      {firstSeen}
      {totalLines}
      {recordCount}
      {hashCount}
      {byteSize}
      {diffCounts}
      {recordsHref}
      {jsonHref}
      {diffHref}
      searchQuery={queryState.scope === "text" ? queryState.q : ""}
      onLocaleSwitch={handleLocaleSwitch}
      onSecondaryToggle={handleSecondaryToggle}
    />

    {#if queryState.view === "json" && file_data !== null}
      <ExcelJsonView
        {filename}
        state={queryState}
        data={file_data}
        {error}
        onOpenHistory={handleOpenHistory}
      />
    {:else if records_data !== null}
      <ExcelRecordsView
        {filename}
        state={queryState}
        data={records_data}
        {error}
        onOpenHistory={handleOpenHistory}
      />
    {/if}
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
