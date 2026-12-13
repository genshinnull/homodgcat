<script lang="ts">
  import { Link, router } from "@inertiajs/svelte";
  import ArrowUpRight from "@lucide/svelte/icons/arrow-up-right";
  import Braces from "@lucide/svelte/icons/braces";
  import Check from "@lucide/svelte/icons/check";
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import Copy from "@lucide/svelte/icons/copy";
  import FileDiff from "@lucide/svelte/icons/file-diff";
  import LayoutList from "@lucide/svelte/icons/layout-list";
  import Search from "@lucide/svelte/icons/search";
  import { onDestroy } from "svelte";

  import AutocompleteInput from "@/components/search/AutocompleteInput.svelte";
  import type {
    ExcelDiffCounts,
    ExcelFileAutocompleteResponse,
    PatchSummary,
  } from "@/generated/types";
  import {
    formatByteSize,
    getExcelGlossaryLabel,
    splitExcelFilename,
  } from "@/lib/excel-glossary.ts";
  import { buildExcelDiffUrl, buildExcelFileUrl, buildExcelIndexUrl } from "@/lib/excel-url.ts";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import {
    buildHelperUrl,
    buildTextSearchUrl,
    createDefaultSearchState,
    type Channel,
    type Locale,
  } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    filename: string;
    channel: Channel;
    locale: Locale;
    secondaryLocale: Locale | null;
    supportedLocales: readonly Locale[];
    shortSha: string;
    patchSummary: PatchSummary;
    activeTab: "records" | "json" | "diff";
    fileExists: boolean;
    firstSeen: string | null;
    totalLines: number | null;
    recordCount: number | null;
    hashCount: number | null;
    byteSize: number | null;
    diffCounts: ExcelDiffCounts | null;
    recordsHref: string;
    jsonHref: string;
    diffHref: string;
    searchQuery?: string;
    onLocaleSwitch: (nextLocale: Locale) => void;
    onSecondaryToggle: () => void;
  }

  let {
    filename,
    channel,
    locale,
    secondaryLocale,
    supportedLocales,
    shortSha,
    patchSummary,
    activeTab,
    fileExists,
    firstSeen,
    totalLines,
    recordCount,
    hashCount,
    byteSize,
    diffCounts,
    recordsHref,
    jsonHref,
    diffHref,
    searchQuery = "",
    onLocaleSwitch,
    onSecondaryToggle,
  }: Props = $props();

  let copiedName = $state(false);
  let copyTimer: ReturnType<typeof setTimeout> | null = null;

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const numberFormatter = $derived(new Intl.NumberFormat(uiLang));
  const [nameStem, nameSuffix] = $derived(splitExcelFilename(filename));
  const glossaryLabel = $derived(getExcelGlossaryLabel(filename, uiLang));
  const counterpartLocale = $derived<Locale>(locale === "CHS" ? "EN" : "CHS");
  const directoryHref = $derived(buildExcelIndexUrl({ channel, locale }));
  const searchInTextHref = $derived(
    buildTextSearchUrl(
      createDefaultSearchState({
        channel,
        locale,
        secondary_locale: secondaryLocale,
        excel_filename: filename,
        q: searchQuery.trim(),
      }),
    ),
  );
  const removedTooltip = $derived(
    formatMessage(t.excel.file.removedDisabledNote, {
      to: patchSummary.to_version ?? "",
    }).trim(),
  );

  onDestroy(() => {
    if (copyTimer !== null) {
      clearTimeout(copyTimer);
      copyTimer = null;
    }
  });

  async function copyFilename(): Promise<void> {
    if (typeof navigator === "undefined" || !navigator.clipboard?.writeText) {
      return;
    }
    try {
      await navigator.clipboard.writeText(filename);
      copiedName = true;
      if (copyTimer !== null) {
        clearTimeout(copyTimer);
      }
      copyTimer = setTimeout(() => {
        copiedName = false;
        copyTimer = null;
      }, 1600);
    } catch {
      return;
    }
  }

  async function fetchExcelSuggestions(
    query: string,
    signal: AbortSignal,
  ): Promise<readonly string[]> {
    const url = buildHelperUrl(
      "/_internal/autocomplete/excel-files",
      {
        q: query,
        channel: channel !== "REL" ? channel : undefined,
        limit: 12,
      },
      shortSha,
    );
    const resp = await fetch(url, {
      headers: { Accept: "application/json" },
      signal,
    });
    if (!resp.ok) {
      return [];
    }
    const payload = (await resp.json()) as ExcelFileAutocompleteResponse;
    return payload.items ?? [];
  }

  function handleSelectTable(picked: string): void {
    if (picked === filename) {
      return;
    }
    const targetUrl =
      activeTab === "json"
        ? buildExcelFileUrl(picked, { channel, locale, secondaryLocale, view: "json" })
        : activeTab === "diff"
          ? buildExcelDiffUrl(picked, { channel, locale, secondaryLocale })
          : buildExcelFileUrl(picked, { channel, locale, secondaryLocale });
    router.get(targetUrl);
  }

  function formatCount(value: number): string {
    return numberFormatter.format(value);
  }
</script>

<header class="flex flex-col gap-4 border-b border-border">
  <div class="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
    <nav
      aria-label={t.excel.file.breadcrumbAriaLabel}
      class="flex flex-wrap items-center gap-1 text-xs"
    >
      <Link
        href={directoryHref}
        prefetch
        class="font-medium text-muted-foreground transition-colors hover:text-primary focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
      >
        {t.excel.file.breadcrumbRoot}
      </Link>
      <ChevronRight class="size-3.5 text-muted-foreground" aria-hidden="true" />
      <span lang="en" class="font-mono font-medium text-foreground">{filename}</span>
    </nav>

    <div class="w-full sm:w-72">
      {#key filename}
        <AutocompleteInput
          id="excel-file-switcher"
          label={t.excel.file.switcherLabel}
          placeholder={t.excel.file.switcherPlaceholder}
          value=""
          optionLang="en"
          fetchItems={fetchExcelSuggestions}
          getItemKey={(item) => item}
          getItemLabel={(item) => item}
          getItemMeta={(item) => getExcelGlossaryLabel(item, uiLang) ?? ""}
          onSelect={handleSelectTable}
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
          <span class="text-foreground">{nameStem}</span>{#if nameSuffix}<span
              class="font-normal text-muted-foreground">{nameSuffix}</span
            >{/if}
        </h1>
        <button
          type="button"
          onclick={() => void copyFilename()}
          aria-label={t.excel.file.copyTableName}
          title={copiedName ? t.excel.file.copiedTableName : t.excel.file.copyTableName}
          class="inline-flex size-7 shrink-0 items-center justify-center rounded-md border border-border-subtle bg-card text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
        >
          {#if copiedName}
            <Check class="size-3.5 text-diff-add-foreground" aria-hidden="true" />
          {:else}
            <Copy class="size-3.5" aria-hidden="true" />
          {/if}
        </button>
      </div>

      {#if glossaryLabel !== null}
        <p class="text-sm text-muted-foreground">{glossaryLabel}</p>
      {/if}

      <div class="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
        {#if firstSeen !== null}
          <span
            title={t.excel.directory.debutTooltip}
            class="inline-flex items-center rounded-md border border-border-subtle bg-surface-subtle px-2 py-0.5 font-mono text-foreground"
          >
            {formatMessage(t.excel.file.metaDebut, { version: firstSeen })}
          </span>
        {/if}
        {#if !fileExists}
          <span
            class="inline-flex items-center rounded-full border border-diff-del-border bg-diff-del px-2 py-0.5 font-medium text-diff-del-foreground"
          >
            {removedTooltip}
          </span>
        {:else}
          {#if recordCount !== null}
            <span class="font-mono tabular-nums">
              {formatMessage(t.excel.file.metaRecords, { count: formatCount(recordCount) })}
            </span>
          {/if}
          {#if hashCount !== null}
            <span aria-hidden="true">·</span>
            <span class="font-mono tabular-nums">
              {formatMessage(t.excel.file.metaHashes, { count: formatCount(hashCount) })}
            </span>
          {/if}
          {#if totalLines !== null}
            <span aria-hidden="true">·</span>
            <span class="font-mono tabular-nums">
              {formatMessage(t.excel.file.metaLines, { count: formatCount(totalLines) })}
            </span>
          {/if}
          {#if byteSize !== null && byteSize > 0}
            <span aria-hidden="true">·</span>
            <span lang="en" class="font-mono tabular-nums">{formatByteSize(byteSize)}</span>
          {/if}
        {/if}
      </div>
    </div>

    <div class="flex shrink-0 flex-wrap items-center gap-2">
      <div
        role="group"
        aria-label={t.search.dataLocaleLabel}
        class="inline-flex items-center gap-0.5 rounded-lg border border-border bg-surface-subtle p-0.5"
      >
        {#each supportedLocales as loc (loc)}
          <button
            type="button"
            aria-pressed={locale === loc}
            onclick={() => {
              if (locale !== loc) {
                onLocaleSwitch(loc);
              }
            }}
            class={cn(
              "inline-flex h-7 items-center rounded-md px-2.5 font-mono text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
              locale === loc
                ? "bg-primary font-semibold text-primary-foreground"
                : "text-muted-foreground hover:bg-muted hover:text-foreground",
            )}
          >
            <span lang="en">{loc}</span>
          </button>
        {/each}
      </div>

      <button
        type="button"
        aria-pressed={secondaryLocale !== null}
        onclick={onSecondaryToggle}
        class={cn(
          "inline-flex h-8 items-center rounded-lg border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
          secondaryLocale !== null
            ? "border-primary bg-primary text-primary-foreground"
            : "border-border bg-surface-subtle text-foreground hover:bg-muted",
        )}
      >
        {formatMessage(t.search.secondaryToggle, { locale: counterpartLocale })}
      </button>

      {#if fileExists}
        <Link
          href={searchInTextHref}
          prefetch
          class="inline-flex h-8 items-center gap-1 rounded-lg border border-border bg-card px-2.5 text-xs font-medium text-foreground transition-colors hover:border-primary/50 hover:bg-surface-subtle hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        >
          <Search class="size-3.5" aria-hidden="true" />
          <span>{t.excel.file.searchInTextSlice}</span>
          <ArrowUpRight class="size-3.5 text-muted-foreground" aria-hidden="true" />
        </Link>
      {/if}
    </div>
  </div>

  <nav
    aria-label={t.excel.file.tabsAriaLabel}
    class="-mb-px flex items-center gap-1 overflow-x-auto"
  >
    {#if fileExists}
      <Link
        href={recordsHref}
        prefetch
        aria-current={activeTab === "records" ? "page" : undefined}
        class={cn(
          "inline-flex shrink-0 items-center gap-1.5 border-b-2 px-3 py-2 text-sm transition-colors focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring",
          activeTab === "records"
            ? "border-primary font-semibold text-foreground"
            : "border-transparent font-medium text-muted-foreground hover:text-foreground",
        )}
      >
        <LayoutList class="size-4" aria-hidden="true" />
        <span>{t.excel.file.tabRecords}</span>
      </Link>

      <Link
        href={jsonHref}
        prefetch
        aria-current={activeTab === "json" ? "page" : undefined}
        class={cn(
          "inline-flex shrink-0 items-center gap-1.5 border-b-2 px-3 py-2 text-sm transition-colors focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring",
          activeTab === "json"
            ? "border-primary font-semibold text-foreground"
            : "border-transparent font-medium text-muted-foreground hover:text-foreground",
        )}
      >
        <Braces class="size-4" aria-hidden="true" />
        <span>{t.excel.file.tabJson}</span>
      </Link>
    {:else}
      <a
        role="link"
        aria-disabled="true"
        title={removedTooltip}
        class="inline-flex shrink-0 items-center gap-1.5 border-b-2 border-transparent px-3 py-2 text-sm font-medium text-muted-foreground/60 select-none"
      >
        <LayoutList class="size-4" aria-hidden="true" />
        <span>{t.excel.file.tabRecords}</span>
      </a>
      <a
        role="link"
        aria-disabled="true"
        title={removedTooltip}
        class="inline-flex shrink-0 items-center gap-1.5 border-b-2 border-transparent px-3 py-2 text-sm font-medium text-muted-foreground/60 select-none"
      >
        <Braces class="size-4" aria-hidden="true" />
        <span>{t.excel.file.tabJson}</span>
      </a>
    {/if}

    {#if diffCounts !== null || activeTab === "diff"}
      <Link
        href={diffHref}
        prefetch
        aria-current={activeTab === "diff" ? "page" : undefined}
        class={cn(
          "inline-flex shrink-0 items-center gap-2 border-b-2 px-3 py-2 text-sm transition-colors focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring",
          activeTab === "diff"
            ? "border-primary font-semibold text-foreground"
            : "border-transparent font-medium text-muted-foreground hover:text-foreground",
        )}
      >
        <FileDiff class="size-4" aria-hidden="true" />
        <span>{t.excel.file.tabDiff}</span>
        {#if diffCounts !== null}
          <span class="inline-flex items-center gap-1 font-mono text-xs tabular-nums">
            {#if diffCounts.added_records > 0}
              <span class="text-diff-add-foreground">+{formatCount(diffCounts.added_records)}</span>
            {/if}
            {#if diffCounts.modified_records > 0}
              <span class="text-diff-mod-foreground"
                >~{formatCount(diffCounts.modified_records)}</span
              >
            {/if}
            {#if diffCounts.removed_records > 0}
              <span class="text-diff-del-foreground"
                >-{formatCount(diffCounts.removed_records)}</span
              >
            {/if}
          </span>
        {/if}
      </Link>
    {/if}
  </nav>
</header>
