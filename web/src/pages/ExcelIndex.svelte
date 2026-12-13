<script lang="ts">
  import { Link, router } from "@inertiajs/svelte";
  import ArrowDown from "@lucide/svelte/icons/arrow-down";
  import ArrowUp from "@lucide/svelte/icons/arrow-up";
  import ArrowUpDown from "@lucide/svelte/icons/arrow-up-down";
  import FileDiff from "@lucide/svelte/icons/file-diff";
  import Info from "@lucide/svelte/icons/info";
  import Search from "@lucide/svelte/icons/search";
  import X from "@lucide/svelte/icons/x";

  import AppShell from "@/components/AppShell.svelte";
  import { Button } from "@/components/ui/button";
  import { Input } from "@/components/ui/input";
  import type { ExcelFileSummary, ExcelIndexPageProps } from "@/generated/types";
  import {
    formatByteSize,
    getExcelGlossaryLabel,
    matchesExcelDirectoryQuery,
    splitExcelFilename,
    versionSortKey,
  } from "@/lib/excel-glossary.ts";
  import { buildExcelDiffUrl, buildExcelFileUrl, buildExcelIndexUrl } from "@/lib/excel-url.ts";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import {
    buildTextSearchUrl,
    createDefaultSearchState,
    type Channel,
    type Locale,
  } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  type DirectoryFilterPill = "all" | "changed" | "new" | "betaOnly";
  type DirectorySortColumn = "file" | "debut" | "records" | "hashes" | "size" | "diff";
  type SortDirection = "asc" | "desc";

  const INITIAL_VISIBLE_LIMIT = 100;

  let {
    bundle,
    supported_locales,
    state: queryState,
    patch_summary,
    data,
  }: ExcelIndexPageProps = $props();

  let searchInput = $derived(queryState.q);
  let activePill = $derived.by<DirectoryFilterPill>(() => {
    void queryState.channel;
    void queryState.locale;
    return "all";
  });
  let sortColumn = $state<DirectorySortColumn>("hashes");
  let sortDir = $state<SortDirection>("desc");
  let showAllRows = $derived.by(() => {
    void queryState.channel;
    void queryState.locale;
    return false;
  });

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const numberFormatter = $derived(new Intl.NumberFormat(uiLang));
  const files = $derived(data.files ?? []);
  const toVersion = $derived(patch_summary.to_version);

  const changedCount = $derived(
    files.filter((f) => f.diff !== null && f.diff !== undefined).length,
  );
  const newCount = $derived(files.filter((f) => f.diff?.change_kind === "added").length);
  const betaOnlyCount = $derived(files.filter((f) => f.in_beta && !f.in_rel).length);
  const effectivePill = $derived.by<DirectoryFilterPill>(() => {
    if (activePill === "changed" && (toVersion === null || changedCount === 0)) {
      return "all";
    }
    if (activePill === "new" && (toVersion === null || newCount === 0)) {
      return "all";
    }
    if (activePill === "betaOnly" && (queryState.channel !== "BETA" || betaOnlyCount === 0)) {
      return "all";
    }
    return activePill;
  });

  function diffTotal(file: ExcelFileSummary): number {
    const d = file.diff;
    if (d === null || d === undefined) {
      return 0;
    }
    return d.added_records + d.modified_records + d.removed_records;
  }

  function compareFiles(a: ExcelFileSummary, b: ExcelFileSummary): number {
    const dir = sortDir === "asc" ? 1 : -1;
    if (sortColumn === "file") {
      return a.filename.localeCompare(b.filename) * dir;
    }
    if (sortColumn === "diff") {
      const aHas = a.diff !== null && a.diff !== undefined;
      const bHas = b.diff !== null && b.diff !== undefined;
      if (aHas !== bHas) {
        return aHas ? -1 : 1;
      }
      if (aHas && bHas) {
        const diffDelta = diffTotal(a) - diffTotal(b);
        if (diffDelta !== 0) {
          return diffDelta * dir;
        }
      }
      const hashDelta = b.hash_count - a.hash_count;
      if (hashDelta !== 0) {
        return hashDelta;
      }
      return a.filename.localeCompare(b.filename);
    }
    if (sortColumn === "records") {
      const recDelta = (a.record_count ?? 0) - (b.record_count ?? 0);
      if (recDelta !== 0) {
        return recDelta * dir;
      }
      return a.filename.localeCompare(b.filename);
    }
    if (sortColumn === "size") {
      const sizeDelta = (a.byte_size ?? 0) - (b.byte_size ?? 0);
      if (sizeDelta !== 0) {
        return sizeDelta * dir;
      }
      return a.filename.localeCompare(b.filename);
    }
    if (sortColumn === "debut") {
      const va = versionSortKey(a.first_seen);
      const vb = versionSortKey(b.first_seen);
      if (va !== vb) {
        if (va < 0) return 1;
        if (vb < 0) return -1;
        return (va - vb) * dir;
      }
      const hashDelta = b.hash_count - a.hash_count;
      if (hashDelta !== 0) {
        return hashDelta;
      }
      return a.filename.localeCompare(b.filename);
    }
    const hashDelta = a.hash_count - b.hash_count;
    if (hashDelta !== 0) {
      return hashDelta * dir;
    }
    return a.filename.localeCompare(b.filename);
  }

  const filteredFiles = $derived.by<readonly ExcelFileSummary[]>(() => {
    const q = searchInput.trim();
    const out = files.filter((file) => {
      if (effectivePill === "changed" && (file.diff === null || file.diff === undefined)) {
        return false;
      }
      if (effectivePill === "new" && file.diff?.change_kind !== "added") {
        return false;
      }
      if (effectivePill === "betaOnly" && !(file.in_beta && !file.in_rel)) {
        return false;
      }
      if (q.length > 0 && !matchesExcelDirectoryQuery(file.filename, q)) {
        return false;
      }
      return true;
    });
    return out.toSorted(compareFiles);
  });

  const visibleFiles = $derived(
    showAllRows || searchInput.trim().length > 0
      ? filteredFiles
      : filteredFiles.slice(0, INITIAL_VISIBLE_LIMIT),
  );
  const hiddenRemaining = $derived(Math.max(0, filteredFiles.length - visibleFiles.length));

  const pageTitle = $derived(`${t.excel.pageTitle} — ${t.siteName}`);

  function formatCount(value: number): string {
    return numberFormatter.format(value);
  }

  function handleChannelSwitch(nextChannel: Channel): void {
    activePill = "all";
    router.get(
      buildExcelIndexUrl({
        channel: nextChannel,
        locale: queryState.locale,
        q: searchInput.trim(),
      }),
    );
  }

  function handleLocaleSwitch(nextLocale: Locale): void {
    if (nextLocale === queryState.locale) {
      return;
    }
    router.get(
      buildExcelIndexUrl({
        channel: queryState.channel,
        locale: nextLocale,
        q: searchInput.trim(),
      }),
    );
  }

  function toggleColumnSort(column: DirectorySortColumn): void {
    if (sortColumn === column) {
      sortDir = sortDir === "asc" ? "desc" : "asc";
    } else {
      sortColumn = column;
      sortDir = column === "file" ? "asc" : "desc";
    }
  }

  function columnAriaSort(column: DirectorySortColumn): "ascending" | "descending" | undefined {
    if (sortColumn !== column) {
      return undefined;
    }
    return sortDir === "asc" ? "ascending" : "descending";
  }

  function resetAllFilters(): void {
    searchInput = "";
    activePill = "all";
  }

  function buildSearchInTextHref(filename: string): string {
    return buildTextSearchUrl(
      createDefaultSearchState({
        channel: queryState.channel,
        locale: queryState.locale,
        excel_filename: filename,
      }),
    );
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
    <div class="flex min-h-8.5 flex-wrap items-center justify-between gap-3">
      <div class="flex flex-wrap items-baseline gap-x-2.5 gap-y-0.5">
        <h1 id="excel-directory-heading" class="text-xl font-semibold tracking-tight">
          {t.excel.directory.heading}
        </h1>
        <p class="text-xs text-muted-foreground">
          {#if toVersion !== null}
            {formatMessage(t.excel.directory.summary, {
              total: formatCount(files.length),
              changed: formatCount(changedCount),
              to: toVersion,
            })}
          {:else}
            {formatMessage(t.excel.directory.summaryNoDiff, {
              total: formatCount(files.length),
              channel: t.channels[queryState.channel],
            })}
          {/if}
        </p>
      </div>

      <div
        role="group"
        aria-label={t.search.dataLocaleLabel}
        class="inline-flex items-center gap-0.5 rounded-lg border border-border bg-surface-subtle p-0.5"
      >
        {#each supported_locales as loc (loc)}
          <button
            type="button"
            aria-pressed={queryState.locale === loc}
            onclick={() => handleLocaleSwitch(loc)}
            class={cn(
              "inline-flex h-7 items-center rounded-md px-2.5 font-mono text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
              queryState.locale === loc
                ? "bg-primary font-semibold text-primary-foreground"
                : "text-muted-foreground hover:bg-muted hover:text-foreground",
            )}
          >
            <span lang="en">{loc}</span>
          </button>
        {/each}
      </div>
    </div>

    <div class="flex flex-col gap-3 rounded-xl border border-border bg-card p-3.5">
      <div class="flex flex-col gap-2.5 lg:flex-row lg:items-center">
        <search class="flex min-w-0 flex-1 items-center gap-2">
          <Input
            type="search"
            bind:value={searchInput}
            aria-label={t.excel.directory.searchLabel}
            placeholder={t.excel.directory.searchPlaceholder}
            class="min-w-0 flex-1"
          />
          {#if searchInput.trim().length > 0}
            <button
              type="button"
              onclick={() => {
                searchInput = "";
              }}
              aria-label={t.controls.clearInput}
              class="inline-flex size-7 shrink-0 items-center justify-center rounded-md border border-border-subtle bg-surface-subtle text-muted-foreground hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
            >
              <X class="size-3.5" aria-hidden="true" />
            </button>
          {/if}
        </search>

        <div class="flex shrink-0 flex-wrap items-center gap-2">
          <div
            role="group"
            aria-label={t.excel.directory.filterGroupLabel}
            class="flex flex-wrap items-center gap-1"
          >
            <button
              type="button"
              aria-pressed={effectivePill === "all"}
              onclick={() => {
                activePill = "all";
              }}
              class={cn(
                "inline-flex h-7 items-center rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                effectivePill === "all"
                  ? "border-primary bg-primary text-primary-foreground"
                  : "border-border bg-surface-subtle text-foreground hover:bg-muted",
              )}
            >
              {t.excel.directory.filterAll}
            </button>

            {#if toVersion !== null && changedCount > 0}
              <button
                type="button"
                aria-pressed={effectivePill === "changed"}
                onclick={() => {
                  activePill = "changed";
                }}
                class={cn(
                  "inline-flex h-7 items-center rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                  effectivePill === "changed"
                    ? "border-diff-mod-border bg-diff-mod font-semibold text-diff-mod-foreground"
                    : "border-border bg-surface-subtle text-foreground hover:bg-muted",
                )}
              >
                {formatMessage(t.excel.directory.filterChanged, { to: toVersion })}
              </button>
            {/if}

            {#if toVersion !== null && newCount > 0}
              <button
                type="button"
                aria-pressed={effectivePill === "new"}
                onclick={() => {
                  activePill = "new";
                }}
                class={cn(
                  "inline-flex h-7 items-center rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                  effectivePill === "new"
                    ? "border-diff-add-border bg-diff-add font-semibold text-diff-add-foreground"
                    : "border-border bg-surface-subtle text-foreground hover:bg-muted",
                )}
              >
                {formatMessage(t.excel.directory.filterNew, { to: toVersion })}
              </button>
            {/if}

            {#if queryState.channel === "BETA" && betaOnlyCount > 0}
              <button
                type="button"
                aria-pressed={effectivePill === "betaOnly"}
                onclick={() => {
                  activePill = "betaOnly";
                }}
                class={cn(
                  "inline-flex h-7 items-center rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                  effectivePill === "betaOnly"
                    ? "border-beta-channel-border bg-beta-channel font-semibold text-beta-channel-foreground"
                    : "border-border bg-surface-subtle text-foreground hover:bg-muted",
                )}
              >
                {t.excel.directory.filterBetaOnly}
              </button>
            {/if}
          </div>
        </div>
      </div>

      <div
        class="flex flex-wrap items-center justify-between gap-2 border-t border-border-subtle pt-2 text-xs text-muted-foreground"
      >
        <span>
          {formatMessage(t.excel.directory.showingCount, {
            shown: formatCount(filteredFiles.length),
            total: formatCount(files.length),
          })}
        </span>
      </div>
    </div>

    {#if filteredFiles.length === 0}
      <div
        class="flex flex-col items-center gap-2 rounded-xl border border-dashed border-border bg-card px-6 py-10 text-center"
      >
        <h2 class="text-base font-semibold text-foreground">{t.excel.directory.emptyTitle}</h2>
        <p class="max-w-md text-sm text-muted-foreground">{t.excel.directory.emptyBody}</p>
        <Button variant="outline" size="sm" onclick={resetAllFilters}>
          {t.search.clearAllFilters}
        </Button>
      </div>
    {:else}
      <div
        role="region"
        aria-labelledby="excel-directory-heading"
        class="overflow-hidden rounded-xl border border-border bg-card"
      >
        <table class="w-full table-fixed border-collapse text-left text-sm">
          <caption class="sr-only">
            {formatMessage(t.excel.directory.tableCaption, {
              channel: t.channels[queryState.channel],
              locale: queryState.locale,
            })}
          </caption>
          <colgroup>
            <col class="w-auto" />
            <col class="hidden w-24 md:table-column" />
            <col class="hidden w-20 md:table-column" />
            <col class="w-24" />
            <col class="hidden w-20 sm:table-column" />
            <col class="w-32 sm:w-36" />
            <col class="w-22 sm:w-24" />
          </colgroup>
          <thead>
            <tr
              class="border-b border-border bg-surface-subtle text-xs font-medium text-muted-foreground"
            >
              <th scope="col" aria-sort={columnAriaSort("file")} class="px-4 py-2.5">
                <button
                  type="button"
                  onclick={() => toggleColumnSort("file")}
                  class="inline-flex items-center gap-1 hover:text-foreground focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
                >
                  <span>{t.excel.directory.columns.file}</span>
                  {#if sortColumn === "file" && sortDir === "asc"}
                    <ArrowUp class="size-3.5 text-primary" aria-hidden="true" />
                  {:else if sortColumn === "file" && sortDir === "desc"}
                    <ArrowDown class="size-3.5 text-primary" aria-hidden="true" />
                  {:else}
                    <ArrowUpDown class="size-3 text-muted-foreground/60" aria-hidden="true" />
                  {/if}
                </button>
              </th>

              <th
                scope="col"
                aria-sort={columnAriaSort("debut")}
                class="hidden px-2.5 py-2.5 whitespace-nowrap md:table-cell"
              >
                <button
                  type="button"
                  onclick={() => toggleColumnSort("debut")}
                  title={t.excel.directory.debutTooltip}
                  class="inline-flex items-center gap-1 hover:text-foreground focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
                >
                  <span>{t.excel.directory.columns.debut}</span>
                  <Info class="size-3 text-muted-foreground/70" aria-hidden="true" />
                  {#if sortColumn === "debut" && sortDir === "desc"}
                    <ArrowDown class="size-3.5 text-primary" aria-hidden="true" />
                  {:else if sortColumn === "debut" && sortDir === "asc"}
                    <ArrowUp class="size-3.5 text-primary" aria-hidden="true" />
                  {:else}
                    <ArrowUpDown class="size-3 text-muted-foreground/60" aria-hidden="true" />
                  {/if}
                </button>
              </th>

              <th
                scope="col"
                aria-sort={columnAriaSort("records")}
                class="hidden px-2.5 py-2.5 text-right whitespace-nowrap md:table-cell"
              >
                <button
                  type="button"
                  onclick={() => toggleColumnSort("records")}
                  class="inline-flex items-center justify-end gap-1 hover:text-foreground focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
                >
                  <span>{t.excel.directory.columns.records}</span>
                  {#if sortColumn === "records" && sortDir === "desc"}
                    <ArrowDown class="size-3.5 text-primary" aria-hidden="true" />
                  {:else if sortColumn === "records" && sortDir === "asc"}
                    <ArrowUp class="size-3.5 text-primary" aria-hidden="true" />
                  {:else}
                    <ArrowUpDown class="size-3 text-muted-foreground/60" aria-hidden="true" />
                  {/if}
                </button>
              </th>

              <th
                scope="col"
                aria-sort={columnAriaSort("hashes")}
                class="px-2.5 py-2.5 text-right whitespace-nowrap"
              >
                <button
                  type="button"
                  onclick={() => toggleColumnSort("hashes")}
                  class="inline-flex items-center justify-end gap-1 hover:text-foreground focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
                >
                  <span>{t.excel.directory.columns.hashes}</span>
                  {#if sortColumn === "hashes" && sortDir === "desc"}
                    <ArrowDown class="size-3.5 text-primary" aria-hidden="true" />
                  {:else if sortColumn === "hashes" && sortDir === "asc"}
                    <ArrowUp class="size-3.5 text-primary" aria-hidden="true" />
                  {:else}
                    <ArrowUpDown class="size-3 text-muted-foreground/60" aria-hidden="true" />
                  {/if}
                </button>
              </th>

              <th
                scope="col"
                aria-sort={columnAriaSort("size")}
                class="hidden px-2.5 py-2.5 text-right whitespace-nowrap sm:table-cell"
              >
                <button
                  type="button"
                  onclick={() => toggleColumnSort("size")}
                  class="inline-flex items-center justify-end gap-1 hover:text-foreground focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
                >
                  <span>{t.excel.directory.columns.size}</span>
                  {#if sortColumn === "size" && sortDir === "desc"}
                    <ArrowDown class="size-3.5 text-primary" aria-hidden="true" />
                  {:else if sortColumn === "size" && sortDir === "asc"}
                    <ArrowUp class="size-3.5 text-primary" aria-hidden="true" />
                  {:else}
                    <ArrowUpDown class="size-3 text-muted-foreground/60" aria-hidden="true" />
                  {/if}
                </button>
              </th>

              <th
                scope="col"
                aria-sort={columnAriaSort("diff")}
                class="px-2.5 py-2.5 text-right whitespace-nowrap"
              >
                <button
                  type="button"
                  onclick={() => toggleColumnSort("diff")}
                  class="inline-flex items-center justify-end gap-1 hover:text-foreground focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
                >
                  <span>{t.excel.directory.columns.diff}</span>
                  {#if sortColumn === "diff" && sortDir === "desc"}
                    <ArrowDown class="size-3.5 text-primary" aria-hidden="true" />
                  {:else if sortColumn === "diff" && sortDir === "asc"}
                    <ArrowUp class="size-3.5 text-primary" aria-hidden="true" />
                  {:else}
                    <ArrowUpDown class="size-3 text-muted-foreground/60" aria-hidden="true" />
                  {/if}
                </button>
              </th>

              <th scope="col" class="px-3 py-2.5 text-right whitespace-nowrap sm:px-4">
                {t.excel.directory.columns.actions}
              </th>
            </tr>
          </thead>
          <tbody class="divide-y divide-border-subtle">
            {#each visibleFiles as file, idx (file.filename)}
              {@const [stem, suffix] = splitExcelFilename(file.filename)}
              {@const subtitle = getExcelGlossaryLabel(file.filename, uiLang)}
              {@const fileHref = buildExcelFileUrl(file.filename, {
                channel: queryState.channel,
                locale: queryState.locale,
              })}
              {@const diffHref = buildExcelDiffUrl(file.filename, {
                channel: queryState.channel,
                locale: queryState.locale,
              })}
              <tr
                class={cn(
                  "transition-colors hover:bg-surface-subtle/70",
                  idx >= 25 && "deferred-excel-row",
                )}
              >
                <td class="px-4 py-2.5">
                  <div class="flex min-w-0 flex-col gap-0.5">
                    <div class="flex min-w-0 flex-wrap items-center gap-1.5">
                      <Link
                        href={fileHref}
                        prefetch
                        class="group min-w-0 font-mono text-sm font-medium break-all focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
                      >
                        <span lang="en" class="text-foreground group-hover:text-primary"
                          >{stem}</span
                        >{#if suffix}<span lang="en" class="font-normal text-muted-foreground"
                            >{suffix}</span
                          >{/if}
                      </Link>
                      {#if file.diff?.change_kind === "added"}
                        <span
                          class="inline-flex shrink-0 items-center rounded-full border border-diff-add-border bg-diff-add px-1.5 py-px text-[10px] font-medium text-diff-add-foreground"
                        >
                          {t.excel.directory.newTableBadge}
                        </span>
                      {/if}
                      {#if file.in_beta && !file.in_rel}
                        <span
                          class="inline-flex shrink-0 items-center rounded-full border border-beta-channel-border bg-beta-channel px-1.5 py-px text-[10px] font-medium text-beta-channel-foreground"
                        >
                          {t.excel.directory.betaOnlyBadge}
                        </span>
                      {/if}
                    </div>
                    {#if subtitle !== null}
                      <span class="text-xs break-words text-muted-foreground">{subtitle}</span>
                    {/if}
                  </div>
                </td>

                <td
                  class="hidden px-2.5 py-2.5 font-mono text-xs text-muted-foreground tabular-nums md:table-cell"
                >
                  {file.first_seen ?? t.excel.directory.noChangesDash}
                </td>

                <td
                  class="hidden px-2.5 py-2.5 text-right font-mono text-xs text-foreground tabular-nums md:table-cell"
                >
                  {formatCount(file.record_count ?? 0)}
                </td>

                <td
                  class="px-2.5 py-2.5 text-right font-mono text-xs font-medium text-foreground tabular-nums"
                >
                  {formatCount(file.hash_count)}
                </td>

                <td
                  lang="en"
                  class="hidden px-2.5 py-2.5 text-right font-mono text-xs text-muted-foreground tabular-nums sm:table-cell"
                >
                  {formatByteSize(file.byte_size ?? 0)}
                </td>

                <td
                  class="px-2.5 py-2.5 text-right font-mono text-xs whitespace-nowrap tabular-nums"
                >
                  {#if file.diff !== null && file.diff !== undefined}
                    <Link
                      href={diffHref}
                      prefetch
                      class="inline-flex flex-wrap items-center justify-end gap-1 rounded-md px-1 py-0.5 transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                    >
                      {#if file.diff.added_records > 0}
                        <span class="text-diff-add-foreground">
                          +{formatCount(file.diff.added_records)}
                        </span>
                      {/if}
                      {#if file.diff.modified_records > 0}
                        <span class="text-diff-mod-foreground">
                          ~{formatCount(file.diff.modified_records)}
                        </span>
                      {/if}
                      {#if file.diff.removed_records > 0}
                        <span class="text-diff-del-foreground">
                          -{formatCount(file.diff.removed_records)}
                        </span>
                      {/if}
                    </Link>
                  {:else}
                    <span class="text-muted-foreground/50">{t.excel.directory.noChangesDash}</span>
                  {/if}
                </td>

                <td class="px-3 py-2.5 text-right whitespace-nowrap sm:px-4">
                  <div class="inline-flex items-center justify-end gap-1.5">
                    {#if file.diff !== null && file.diff !== undefined}
                      <Link
                        href={diffHref}
                        prefetch
                        aria-label={t.excel.directory.openDiff}
                        title={t.excel.directory.openDiff}
                        class="inline-flex size-7 items-center justify-center rounded-md border border-border bg-surface-subtle text-foreground transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                      >
                        <FileDiff class="size-3.5" aria-hidden="true" />
                      </Link>
                    {/if}
                    <Link
                      href={buildSearchInTextHref(file.filename)}
                      prefetch
                      aria-label={t.excel.file.searchInTextSlice}
                      title={t.excel.file.searchInTextSlice}
                      class="inline-flex size-7 items-center justify-center rounded-md border border-border-subtle bg-card text-muted-foreground transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                    >
                      <Search class="size-3.5" aria-hidden="true" />
                    </Link>
                  </div>
                </td>
              </tr>
            {/each}
          </tbody>
        </table>
      </div>

      {#if hiddenRemaining > 0}
        <div class="flex justify-center pt-1">
          <Button
            variant="outline"
            size="sm"
            onclick={() => {
              showAllRows = true;
            }}
          >
            {formatMessage(t.excel.directory.showMore, { count: formatCount(hiddenRemaining) })}
          </Button>
        </div>
      {/if}
    {/if}
  </div>
</AppShell>
