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
    records_data,
    file_meta,
    error,
  }: ExcelFilePageProps = $props();

  let historyTarget = $derived.by<HistoryTarget | null>(() => {
    void filename;
    return null;
  });

  let liveJsonLine = $derived.by<number | null>(() => {
    void filename;
    void queryState.channel;
    return queryState.view === "json" ? queryState.line : null;
  });

  let liveJsonQuery = $derived.by<string>(() => {
    void filename;
    void queryState.channel;
    return queryState.view === "json" ? queryState.q : "";
  });

  let liveJsonCs = $derived.by<boolean>(() => {
    void filename;
    void queryState.channel;
    return queryState.view === "json" ? queryState.cs : false;
  });

  let liveJsonRegex = $derived.by<boolean>(() => {
    void filename;
    void queryState.channel;
    return queryState.view === "json" ? queryState.regex : false;
  });

  let isJsonExpanded = $derived.by<boolean>(() => {
    void filename;
    void queryState.view;
    return false;
  });

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));

  const firstSeen = $derived(records_data?.first_seen ?? file_meta?.first_seen ?? null);
  const totalLines = $derived(records_data?.total_lines ?? file_meta?.total_lines ?? 0);
  const recordCount = $derived(records_data?.total_records ?? file_meta?.record_count ?? 0);
  const hashCount = $derived(records_data?.hash_count ?? file_meta?.hash_count ?? 0);
  const byteSize = $derived(records_data?.byte_size ?? file_meta?.byte_size ?? 0);
  const diffCounts = $derived(records_data?.diff ?? file_meta?.diff ?? null);

  const activeHighlightLine = $derived(
    queryState.view === "json"
      ? (liveJsonLine ?? queryState.line)
      : (records_data?.highlight_line ?? queryState.line),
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
        q: queryState.view === "json" ? liveJsonQuery : queryState.q,
        cs: queryState.view === "json" ? liveJsonCs : false,
        regex: queryState.view === "json" ? liveJsonRegex : false,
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
        q: queryState.view === "json" ? liveJsonQuery : queryState.q,
        cs: queryState.view === "json" ? liveJsonCs : false,
        regex: queryState.view === "json" ? liveJsonRegex : false,
        line: queryState.view === "json" ? activeHighlightLine : queryState.line,
        record:
          queryState.view === "json"
            ? activeHighlightLine === null
              ? queryState.record
              : null
            : queryState.record,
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
        q: queryState.view === "json" ? liveJsonQuery : queryState.q,
        cs: queryState.view === "json" ? liveJsonCs : false,
        regex: queryState.view === "json" ? liveJsonRegex : false,
        line: queryState.view === "json" ? activeHighlightLine : queryState.line,
        record:
          queryState.view === "json"
            ? activeHighlightLine === null
              ? queryState.record
              : null
            : queryState.record,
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
      activeTab={queryState.view}
      {firstSeen}
      {totalLines}
      {recordCount}
      {hashCount}
      {byteSize}
      {diffCounts}
      {recordsHref}
      {jsonHref}
      {diffHref}
      searchQuery={queryState.view === "records" ? queryState.q : ""}
      onLocaleSwitch={handleLocaleSwitch}
      onSecondaryToggle={handleSecondaryToggle}
    />

    {#if queryState.view === "json" && file_meta !== null}
      <ExcelJsonView
        {filename}
        shortSha={bundle.short_sha}
        state={queryState}
        meta={file_meta}
        {error}
        historyOpen={historyTarget !== null}
        onOpenHistory={handleOpenHistory}
        onHighlightLineChange={(line) => {
          liveJsonLine = line;
        }}
        onSearchStateChange={(nextQ, nextCs, nextRegex) => {
          liveJsonQuery = nextQ;
          liveJsonCs = nextCs;
          liveJsonRegex = nextRegex;
        }}
        onExpandedChange={(expanded) => {
          isJsonExpanded = expanded;
        }}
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
    stacked={isJsonExpanded}
    onClose={() => {
      historyTarget = null;
    }}
  />
</AppShell>
