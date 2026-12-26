<script lang="ts">
  import { router } from "@inertiajs/svelte";

  import ExcelJsonView from "@/components/excel/ExcelJsonView.svelte";
  import ExcelPageLayout from "@/components/excel/ExcelPageLayout.svelte";
  import ExcelRecordsView from "@/components/excel/ExcelRecordsView.svelte";
  import type { ExcelFilePageProps } from "@/generated/types";
  import { buildExcelFileUrl } from "@/lib/excel-url.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";

  let p: ExcelFilePageProps = $props();
  const s = $derived(p.state);
  const isJson = $derived(s.view === "json");
  const jsonScope = $derived(`${p.filename}:${s.channel}`);
  let live = $derived.by(
    () => (
      void jsonScope,
      isJson
        ? { line: s.line, q: s.q, cs: s.cs, regex: s.regex }
        : { line: null as number | null, q: "", cs: false, regex: false }
    ),
  );
  let isJsonExpanded = $derived.by(() => (void p.filename, void s.view, false));
  const activeLine = $derived(
    isJson ? (live.line ?? s.line) : (p.records_data?.highlight_line ?? s.line),
  );
  const flip = (l: Locale): Locale => (l === "CHS" ? "EN" : "CHS");

  function navigate(
    opts: { channel?: Channel; locale?: Locale; secondaryLocale?: Locale | null },
    preserve = true,
  ): void {
    router.get(
      buildExcelFileUrl(p.filename, {
        channel: opts.channel ?? s.channel,
        locale: opts.locale ?? s.locale,
        secondaryLocale:
          opts.secondaryLocale !== undefined ? opts.secondaryLocale : s.secondary_locale,
        view: s.view,
        q: isJson ? live.q : s.q,
        cs: isJson ? live.cs : false,
        regex: isJson ? live.regex : false,
        ...(preserve
          ? {
              line: isJson ? activeLine : s.line,
              record: isJson && activeLine !== null ? null : s.record,
              page: s.q.trim() ? 1 : s.page,
            }
          : {}),
        limit: s.limit,
      }),
    );
  }
</script>

<ExcelPageLayout
  bundle={p.bundle}
  versions={p.versions}
  supportedLocales={p.supported_locales}
  filename={p.filename}
  channel={s.channel}
  locale={s.locale}
  secondaryLocale={s.secondary_locale}
  activeTab={s.view}
  meta={p.records_data ?? p.file_meta}
  highlightLine={activeLine}
  recordsLimit={s.limit}
  searchQuery={s.view === "records" ? s.q : ""}
  stacked={isJsonExpanded}
  onChannelSwitch={(channel) => navigate({ channel }, false)}
  onLocaleSwitch={(locale) =>
    navigate({ locale, secondaryLocale: s.secondary_locale ? flip(locale) : null })}
  onSecondaryToggle={() =>
    navigate({ secondaryLocale: s.secondary_locale ? null : flip(s.locale) })}
>
  {#snippet children(openHistory, historyOpen)}
    {#if isJson && p.file_meta !== null}
      <ExcelJsonView
        filename={p.filename}
        shortSha={p.bundle.short_sha}
        state={s}
        meta={p.file_meta}
        error={p.error}
        {historyOpen}
        onOpenHistory={openHistory}
        onHighlightLineChange={(line) => (live = { ...live, line })}
        onSearchStateChange={(q, cs, regex) => (live = { ...live, q, cs, regex })}
        onExpandedChange={(expanded) => (isJsonExpanded = expanded)}
      />
    {:else if p.records_data !== null}
      <ExcelRecordsView
        filename={p.filename}
        state={s}
        data={p.records_data}
        error={p.error}
        onOpenHistory={openHistory}
      />
    {/if}
  {/snippet}
</ExcelPageLayout>
