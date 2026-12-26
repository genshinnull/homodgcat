<script lang="ts" module>
  import Clock from "@lucide/svelte/icons/clock";
  import Crosshair from "@lucide/svelte/icons/crosshair";

  import { splitExcelFilename } from "@/lib/excel-format.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  export { diffCountRow, historyBtn, jumpBar, recordHeading, splitName };
</script>

<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import ArrowUpRight from "@lucide/svelte/icons/arrow-up-right";
  import Braces from "@lucide/svelte/icons/braces";
  import FileDiff from "@lucide/svelte/icons/file-diff";
  import LayoutList from "@lucide/svelte/icons/layout-list";
  import Search from "@lucide/svelte/icons/search";
  import { onDestroy } from "svelte";

  import AutocompleteInput from "@/components/search/AutocompleteInput.svelte";
  import {
    AppLink,
    BreadcrumbNav,
    CopyButton,
    LocaleSwitcher,
    SecondaryLocaleToggle,
  } from "@/components/shared";
  import type { ExcelDiffCounts, ExcelFileAutocompleteResponse } from "@/generated/types";
  import { formatByteSize } from "@/lib/excel-format.ts";
  import { buildExcelDiffUrl, buildExcelFileUrl, buildExcelIndexUrl } from "@/lib/excel-url.ts";
  import {
    buildHelperUrl,
    buildTextSearchUrl,
    createDefaultSearchState,
    type Channel,
    type Locale,
  } from "@/lib/search-url.ts";
  import { ClipboardCopy } from "@/lib/ui.svelte.ts";

  interface Props {
    filename: string;
    channel: Channel;
    locale: Locale;
    secondaryLocale: Locale | null;
    supportedLocales: readonly Locale[];
    shortSha: string;
    activeTab: "records" | "json" | "diff";
    firstSeen: string | null;
    totalLines: number;
    recordCount: number;
    hashCount: number;
    byteSize: number;
    diffCounts: ExcelDiffCounts | null;
    recordsHref: string;
    jsonHref: string;
    diffHref: string;
    searchQuery?: string;
    onLocaleSwitch: (nextLocale: Locale) => void;
    onSecondaryToggle: () => void;
  }

  let p: Props = $props();
  const clipboard = new ClipboardCopy();
  onDestroy(clipboard.dispose);

  const f = $derived(i18n.t.excel.file);
  const counterpartLocale = $derived<Locale>(p.locale === "CHS" ? "EN" : "CHS");
  const breadcrumbs = $derived([
    { label: f.breadcrumbRoot, href: buildExcelIndexUrl({ channel: p.channel, locale: p.locale }) },
    { label: p.filename, lang: "en", mono: true },
  ]);
  const metaItems = $derived([
    { text: i18n.count(f.metaRecords, p.recordCount) },
    { text: i18n.count(f.metaHashes, p.hashCount) },
    { text: i18n.count(f.metaLines, p.totalLines) },
    ...(p.byteSize > 0 ? [{ text: formatByteSize(p.byteSize), lang: "en" as const }] : []),
  ]);
  const tabs = $derived([
    { id: "records" as const, href: p.recordsHref, label: f.tabRecords, icon: LayoutList },
    { id: "json" as const, href: p.jsonHref, label: f.tabJson, icon: Braces },
    ...(p.diffCounts !== null || p.activeTab === "diff"
      ? [{ id: "diff" as const, href: p.diffHref, label: f.tabDiff, icon: FileDiff }]
      : []),
  ]);
  const searchHref = $derived(
    buildTextSearchUrl(
      createDefaultSearchState({
        channel: p.channel,
        locale: p.locale,
        secondary_locale: p.secondaryLocale,
        excel_filename: p.filename,
        q: (p.searchQuery ?? "").trim(),
      }),
    ),
  );

  async function fetchTables(q: string, signal: AbortSignal): Promise<readonly string[]> {
    const url = buildHelperUrl(
      "/_internal/autocomplete/excel-files",
      { q, channel: p.channel !== "REL" ? p.channel : undefined, limit: 12 },
      p.shortSha,
    );
    const res = await fetch(url, { headers: { Accept: "application/json" }, signal });
    return res.ok ? (((await res.json()) as ExcelFileAutocompleteResponse).items ?? []) : [];
  }

  function selectTable(picked: string): void {
    if (picked === p.filename) return;
    const base = { channel: p.channel, locale: p.locale, secondaryLocale: p.secondaryLocale };
    router.get(
      p.activeTab === "diff"
        ? buildExcelDiffUrl(picked, base)
        : buildExcelFileUrl(picked, { ...base, view: p.activeTab === "json" ? "json" : undefined }),
    );
  }
</script>

{#snippet splitName(filename: string, hoverPrimary = false)}
  <span
    lang="en"
    class={hoverPrimary ? "text-foreground group-hover:text-primary" : "text-foreground"}
  >
    {splitExcelFilename(filename)[0]}
  </span>{#if splitExcelFilename(filename)[1]}<span
      lang="en"
      class="font-normal text-muted-foreground"
    >
      {splitExcelFilename(filename)[1]}
    </span>{/if}
{/snippet}

{#snippet diffCountRow(
  items: readonly (readonly [string, number, string])[],
  cls = "text-xs",
  formatNum = true,
)}
  {#if items.some(([, n]) => n > 0)}
    <span class={cn("inline-flex items-center gap-1 font-mono tabular-nums", cls)}>
      {#each items as [pfx, n, tone] (pfx)}
        {#if n > 0}<span class={tone}>{pfx}{formatNum ? i18n.num(n) : n}</span>{/if}
      {/each}
    </span>
  {/if}
{/snippet}

{#snippet recordHeading(
  recordId: string | number | null | undefined,
  idField: string,
  index: number,
  showIndex = false,
)}
  {#if recordId != null}
    <span class="inline-flex min-w-0 flex-wrap items-baseline gap-1 font-mono text-sm">
      <span lang="en" class="shrink-0 text-xs text-muted-foreground">
        {i18n.fmt(i18n.t.excel.file.recordIdPrefix, { field: idField })}
      </span>
      <span lang="en" class="font-semibold break-all text-foreground">{recordId}</span>
    </span>
    {#if showIndex}<span lang="en" class="ui-meta">#{i18n.num(index)}</span>{/if}
  {:else}
    <span class="font-mono text-sm font-semibold text-foreground">
      {i18n.fmt(i18n.t.excel.file.recordFallbackTitle, { index: i18n.num(index) })}
    </span>
  {/if}
{/snippet}

{#snippet historyBtn(onclick: () => void)}
  <button type="button" data-size="xs" {onclick} class="ui-btn">
    <Clock class="size-3" aria-hidden="true" /><span>{i18n.t.search.results.historyButton}</span>
  </button>
{/snippet}

{#snippet jumpBar(
  value: string,
  placeholder: string,
  onInput: (next: string) => void,
  onsubmit: (e: SubmitEvent) => void,
  disabled = false,
)}
  <form {onsubmit} class="flex shrink-0 items-center gap-1.5">
    <input
      type="text"
      {value}
      oninput={(e) => onInput(e.currentTarget.value)}
      aria-label={i18n.t.excel.file.jumpLabel}
      {placeholder}
      class="ui-input w-40 bg-transparent dark:bg-input/30"
    />
    <button type="submit" {disabled} class="ui-btn">
      <Crosshair class="size-3.5" aria-hidden="true" /><span>{i18n.t.excel.file.jumpSubmit}</span>
    </button>
  </form>
{/snippet}

<header class="flex flex-col gap-4 border-b border-border">
  <div class="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
    <BreadcrumbNav items={breadcrumbs} ariaLabel={f.breadcrumbAriaLabel} />
    <div class="w-full sm:w-72">
      {#key p.filename}
        <AutocompleteInput
          id="excel-file-switcher"
          label={f.switcherLabel}
          placeholder={f.switcherPlaceholder}
          value=""
          optionLang="en"
          fetchItems={fetchTables}
          getItemKey={(it) => it}
          getItemLabel={(it) => it}
          onSelect={selectTable}
          onClear={() => {}}
        />
      {/key}
    </div>
  </div>

  <div class="flex flex-col gap-3 lg:flex-row lg:items-start lg:justify-between">
    <div class="flex min-w-0 flex-col gap-1.5">
      <div class="flex flex-wrap items-center gap-2">
        <h1
          lang="en"
          class="min-w-0 font-mono text-lg font-semibold tracking-tight break-all sm:text-xl"
        >
          {@render splitName(p.filename)}
        </h1>
        <CopyButton
          copied={clipboard.isCopied("name")}
          onclick={() => void clipboard.copy("name", p.filename, 1600)}
          label={f.copyTableName}
          copiedLabel={f.copiedTableName}
          size="md"
        />
      </div>

      <div class="ui-meta flex flex-wrap items-center gap-x-2 gap-y-1 font-sans">
        {#if p.firstSeen !== null}
          <span
            title={i18n.t.excel.directory.debutTooltip}
            class="archival-code rounded-md px-2 py-0.5 text-xs text-foreground"
          >
            {i18n.fmt(f.metaDebut, { version: p.firstSeen })}
          </span>
        {/if}
        {#each metaItems as item, idx (idx)}
          {#if idx > 0}<span aria-hidden="true">·</span>{/if}
          <span lang={item.lang} class="font-mono tabular-nums">{item.text}</span>
        {/each}
      </div>
    </div>

    <div class="flex shrink-0 flex-wrap items-center gap-2">
      <LocaleSwitcher locales={p.supportedLocales} value={p.locale} onSelect={p.onLocaleSwitch} />
      <SecondaryLocaleToggle
        {counterpartLocale}
        active={p.secondaryLocale !== null}
        onclick={p.onSecondaryToggle}
      />
      <AppLink
        href={searchHref}
        prefetch
        class="ui-btn gap-1 hover:border-primary/50 hover:bg-surface-subtle hover:text-primary"
      >
        <Search class="size-3.5" aria-hidden="true" />
        <span>{f.searchInTextSlice}</span>
        <ArrowUpRight class="size-3.5 text-muted-foreground" aria-hidden="true" />
      </AppLink>
    </div>
  </div>

  <nav aria-label={f.tabsAriaLabel} class="-mb-px flex items-center gap-1 overflow-x-auto">
    {#each tabs as tab (tab.id)}
      {const Icon = $derived(tab.icon)}
      <AppLink
        href={tab.href}
        prefetch
        aria-current={p.activeTab === tab.id ? "page" : undefined}
        data-active={p.activeTab === tab.id ? "" : undefined}
        class={tab.id === "diff" ? "ui-tab gap-2 px-3 py-2" : "ui-tab px-3 py-2"}
      >
        <Icon class="size-4" aria-hidden="true" />
        <span>{tab.label}</span>
        {#if tab.id === "diff" && p.diffCounts !== null}
          {@render diffCountRow([
            ["+", p.diffCounts.added_records, "text-diff-add-foreground"],
            ["~", p.diffCounts.modified_records, "text-diff-mod-foreground"],
            ["-", p.diffCounts.removed_records, "text-diff-del-foreground"],
          ])}
        {/if}
      </AppLink>
    {/each}
  </nav>
</header>
