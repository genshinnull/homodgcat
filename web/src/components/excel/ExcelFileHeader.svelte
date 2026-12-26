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
  import { formatByteSize, splitExcelFilename } from "@/lib/excel-format.ts";
  import { buildExcelDiffUrl, buildExcelFileUrl, buildExcelIndexUrl } from "@/lib/excel-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import {
    buildHelperUrl,
    buildTextSearchUrl,
    createDefaultSearchState,
    type Channel,
    type Locale,
  } from "@/lib/search-url.ts";
  import { ClipboardCopy } from "@/lib/ui.svelte.ts";
  import { cn } from "@/lib/utils.ts";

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

  let {
    filename,
    channel,
    locale,
    secondaryLocale,
    supportedLocales,
    shortSha,
    activeTab,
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

  const clipboard = new ClipboardCopy();
  onDestroy(clipboard.dispose);

  const f = $derived(i18n.t.excel.file);
  const [nameStem, nameSuffix] = $derived(splitExcelFilename(filename));
  const counterpartLocale = $derived<Locale>(locale === "CHS" ? "EN" : "CHS");
  const metaItems = $derived([
    { text: i18n.count(f.metaRecords, recordCount) },
    { text: i18n.count(f.metaHashes, hashCount) },
    { text: i18n.count(f.metaLines, totalLines) },
    ...(byteSize > 0 ? [{ text: formatByteSize(byteSize), lang: "en" as const }] : []),
  ]);
  const tabs = $derived([
    { id: "records" as const, href: recordsHref, label: f.tabRecords, icon: LayoutList },
    { id: "json" as const, href: jsonHref, label: f.tabJson, icon: Braces },
    ...(diffCounts !== null || activeTab === "diff"
      ? [{ id: "diff" as const, href: diffHref, label: f.tabDiff, icon: FileDiff }]
      : []),
  ]);
  const diffBadges = $derived(
    diffCounts === null
      ? []
      : (
          [
            ["+", diffCounts.added_records, "text-diff-add-foreground"],
            ["~", diffCounts.modified_records, "text-diff-mod-foreground"],
            ["-", diffCounts.removed_records, "text-diff-del-foreground"],
          ] as const
        ).filter(([, n]) => n > 0),
  );

  async function fetchExcelSuggestions(q: string, signal: AbortSignal): Promise<readonly string[]> {
    const url = buildHelperUrl(
      "/_internal/autocomplete/excel-files",
      { q, channel: channel !== "REL" ? channel : undefined, limit: 12 },
      shortSha,
    );
    const resp = await fetch(url, { headers: { Accept: "application/json" }, signal });
    return resp.ok ? (((await resp.json()) as ExcelFileAutocompleteResponse).items ?? []) : [];
  }

  function handleSelectTable(picked: string): void {
    if (picked === filename) return;
    const base = { channel, locale, secondaryLocale };
    router.get(
      activeTab === "diff"
        ? buildExcelDiffUrl(picked, base)
        : buildExcelFileUrl(picked, { ...base, view: activeTab === "json" ? "json" : undefined }),
    );
  }
</script>

<header class="flex flex-col gap-4 border-b border-border">
  <div class="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
    <BreadcrumbNav
      items={[
        { label: f.breadcrumbRoot, href: buildExcelIndexUrl({ channel, locale }) },
        { label: filename, lang: "en", mono: true },
      ]}
      ariaLabel={f.breadcrumbAriaLabel}
    />
    <div class="w-full sm:w-72">
      {#key filename}
        <AutocompleteInput
          id="excel-file-switcher"
          label={f.switcherLabel}
          placeholder={f.switcherPlaceholder}
          value=""
          optionLang="en"
          fetchItems={fetchExcelSuggestions}
          getItemKey={(it) => it}
          getItemLabel={(it) => it}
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
              class="font-normal text-muted-foreground"
            >
              {nameSuffix}
            </span>{/if}
        </h1>
        <CopyButton
          copied={clipboard.isCopied("name")}
          onclick={() => void clipboard.copy("name", filename, 1600)}
          label={f.copyTableName}
          copiedLabel={f.copiedTableName}
          size="md"
        />
      </div>

      <div class="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
        {#if firstSeen !== null}
          <span
            title={i18n.t.excel.directory.debutTooltip}
            class="inline-flex items-center rounded-md border border-border-subtle bg-surface-subtle px-2 py-0.5 font-mono text-foreground"
          >
            {i18n.fmt(f.metaDebut, { version: firstSeen })}
          </span>
        {/if}
        {#each metaItems as item, idx (idx)}
          {#if idx > 0}<span aria-hidden="true">·</span>{/if}
          <span lang={item.lang} class="font-mono tabular-nums">{item.text}</span>
        {/each}
      </div>
    </div>

    <div class="flex shrink-0 flex-wrap items-center gap-2">
      <LocaleSwitcher locales={supportedLocales} value={locale} onSelect={onLocaleSwitch} />
      <SecondaryLocaleToggle
        {counterpartLocale}
        active={secondaryLocale !== null}
        onclick={onSecondaryToggle}
      />
      <AppLink
        href={buildTextSearchUrl(
          createDefaultSearchState({
            channel,
            locale,
            secondary_locale: secondaryLocale,
            excel_filename: filename,
            q: searchQuery.trim(),
          }),
        )}
        prefetch
        class="inline-flex h-8 items-center gap-1 rounded-lg border border-border bg-card px-2.5 text-xs font-medium text-foreground transition-colors hover:border-primary/50 hover:bg-surface-subtle hover:text-primary focus-visible:outline-offset-2"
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
        aria-current={activeTab === tab.id ? "page" : undefined}
        class={cn(
          "inline-flex shrink-0 items-center border-b-2 px-3 py-2 text-sm transition-colors focus-visible:rounded-sm focus-visible:outline-offset-2",
          tab.id === "diff" ? "gap-2" : "gap-1.5",
          activeTab === tab.id
            ? "border-primary font-semibold text-foreground"
            : "border-transparent font-medium text-muted-foreground hover:text-foreground",
        )}
      >
        <Icon class="size-4" aria-hidden="true" />
        <span>{tab.label}</span>
        {#if tab.id === "diff" && diffBadges.length > 0}
          <span class="inline-flex items-center gap-1 font-mono text-xs tabular-nums">
            {#each diffBadges as [prefix, n, cls] (prefix)}
              <span class={cls}>{prefix}{i18n.num(n)}</span>
            {/each}
          </span>
        {/if}
      </AppLink>
    {/each}
  </nav>
</header>
