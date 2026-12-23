<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import ArrowDown from "@lucide/svelte/icons/arrow-down";
  import ArrowUp from "@lucide/svelte/icons/arrow-up";
  import ArrowUpDown from "@lucide/svelte/icons/arrow-up-down";
  import ChevronDown from "@lucide/svelte/icons/chevron-down";
  import FileDiff from "@lucide/svelte/icons/file-diff";
  import Info from "@lucide/svelte/icons/info";
  import Table2 from "@lucide/svelte/icons/table-2";

  import AppShell from "@/components/AppShell.svelte";
  import { AppLink, LocaleSwitcher, SearchInput } from "@/components/shared";
  import { Button } from "@/components/ui/button";
  import type { ExcelFileSummary, ExcelIndexPageProps } from "@/generated/types";
  import {
    formatByteSize,
    matchesExcelFilenameQuery,
    splitExcelFilename,
    versionSortKey,
  } from "@/lib/excel-format.ts";
  import { buildExcelDiffUrl, buildExcelFileUrl, buildExcelIndexUrl } from "@/lib/excel-url.ts";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  type DirectoryFilterPill = "all" | "changed" | "new";
  type DirectorySortColumn = "file" | "debut" | "records" | "hashes" | "size" | "diff";
  type SortDirection = "asc" | "desc";

  const INITIAL_VISIBLE_LIMIT = 100;

  let { bundle, supported_locales, state: queryState, data }: ExcelIndexPageProps = $props();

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
  const toVersion = $derived(
    queryState.channel === "BETA" ? bundle.latest_beta : bundle.latest_rel,
  );

  function isNewFile(file: ExcelFileSummary): boolean {
    return (
      file.diff?.change_kind === "added" ||
      (queryState.channel === "BETA" && file.in_beta && !file.in_rel)
    );
  }

  function isChangedFile(file: ExcelFileSummary): boolean {
    return (
      (file.diff !== null && file.diff !== undefined) ||
      (queryState.channel === "BETA" && file.in_beta && !file.in_rel)
    );
  }

  const changedCount = $derived(files.filter(isChangedFile).length);
  const newCount = $derived(files.filter(isNewFile).length);
  const effectivePill = $derived.by<DirectoryFilterPill>(() => {
    if (activePill === "changed" && (toVersion === null || changedCount === 0)) {
      return "all";
    }
    if (activePill === "new" && (toVersion === null || newCount === 0)) {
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
      if (effectivePill === "changed" && !isChangedFile(file)) {
        return false;
      }
      if (effectivePill === "new" && !isNewFile(file)) {
        return false;
      }
      if (q.length > 0 && !matchesExcelFilenameQuery(file.filename, q)) {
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

  function sortButtonAriaLabel(column: DirectorySortColumn, label: string): string {
    if (sortColumn !== column) {
      return label;
    }
    const direction =
      sortDir === "asc" ? t.excel.directory.sortAscending : t.excel.directory.sortDescending;
    return formatMessage(t.excel.directory.sortActiveLabel, { column: label, direction });
  }

  function resetAllFilters(): void {
    searchInput = "";
    activePill = "all";
  }

  function handleMobileSortSelect(
    event: Event & { currentTarget: EventTarget & HTMLSelectElement },
  ): void {
    const next = event.currentTarget.value as DirectorySortColumn;
    sortColumn = next;
    sortDir = next === "file" ? "asc" : "desc";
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
            {#if queryState.channel === "BETA"}
              {formatMessage(t.excel.directory.summaryBeta, {
                total: formatCount(files.length),
                changed: formatCount(changedCount),
              })}
            {:else}
              {formatMessage(t.excel.directory.summary, {
                total: formatCount(files.length),
                changed: formatCount(changedCount),
                to: toVersion,
              })}
            {/if}
          {:else}
            {formatMessage(t.excel.directory.summaryNoDiff, {
              total: formatCount(files.length),
              channel: t.channels[queryState.channel],
            })}
          {/if}
        </p>
      </div>

      <LocaleSwitcher
        locales={supported_locales}
        value={queryState.locale}
        onSelect={handleLocaleSwitch}
      />
    </div>

    <div class="flex flex-col gap-3 rounded-xl border border-border bg-card p-3.5">
      <div class="flex flex-col gap-2.5 lg:flex-row lg:items-center">
        <search class="min-w-0 flex-1">
          <SearchInput
            bind:value={searchInput}
            ariaLabel={t.excel.directory.searchLabel}
            placeholder={t.excel.directory.searchPlaceholder}
            class="w-full"
          />
        </search>

        <div
          role="group"
          aria-label={t.excel.directory.filterGroupLabel}
          class="flex shrink-0 flex-wrap items-center gap-1.5"
        >
          <button
            type="button"
            aria-pressed={effectivePill === "all"}
            onclick={() => {
              activePill = "all";
            }}
            class={cn(
              "inline-flex h-7 items-center gap-1.5 rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
              effectivePill === "all"
                ? "border-primary bg-primary text-primary-foreground"
                : "border-border bg-surface-subtle text-foreground hover:bg-muted",
            )}
          >
            <span>{t.excel.directory.filterAll}</span>
            <span class="font-mono text-[11px] tabular-nums opacity-80">
              {formatCount(files.length)}
            </span>
          </button>

          {#if toVersion !== null && changedCount > 0}
            <button
              type="button"
              aria-pressed={effectivePill === "changed"}
              onclick={() => {
                activePill = "changed";
              }}
              class={cn(
                "inline-flex h-7 items-center gap-1.5 rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                effectivePill === "changed"
                  ? "border-diff-mod-border bg-diff-mod font-semibold text-diff-mod-foreground"
                  : "border-border bg-surface-subtle text-foreground hover:bg-muted",
              )}
            >
              <span>
                {queryState.channel === "BETA"
                  ? t.excel.directory.filterBetaChanged
                  : formatMessage(t.excel.directory.filterChanged, { to: toVersion })}
              </span>
              <span class="font-mono text-[11px] tabular-nums opacity-80">
                {formatCount(changedCount)}
              </span>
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
                "inline-flex h-7 items-center gap-1.5 rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                effectivePill === "new"
                  ? "border-diff-add-border bg-diff-add font-semibold text-diff-add-foreground"
                  : "border-border bg-surface-subtle text-foreground hover:bg-muted",
              )}
            >
              <span>
                {queryState.channel === "BETA"
                  ? t.excel.directory.filterBetaNew
                  : formatMessage(t.excel.directory.filterNew, { to: toVersion })}
              </span>
              <span class="font-mono text-[11px] tabular-nums opacity-80">
                {formatCount(newCount)}
              </span>
            </button>
          {/if}
        </div>
      </div>

      <div
        class="flex items-center justify-between gap-2 border-t border-border-subtle pt-2 text-xs text-muted-foreground md:hidden"
      >
        <label for="excel-directory-sort" class="font-medium text-muted-foreground">
          {t.excel.directory.sortLabel}
        </label>
        <div class="relative inline-flex items-center">
          <select
            id="excel-directory-sort"
            value={sortColumn}
            onchange={handleMobileSortSelect}
            class="archival-select h-9 rounded-lg border border-input bg-card pr-7 pl-2.5 text-xs font-medium text-foreground outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50"
          >
            <option value="hashes">{t.excel.directory.columns.hashes}</option>
            <option value="diff">{t.excel.directory.columns.diff}</option>
            <option value="records">{t.excel.directory.columns.records}</option>
            <option value="size">{t.excel.directory.columns.size}</option>
            <option value="debut">{t.excel.directory.columns.debut}</option>
            <option value="file">{t.excel.directory.columns.file}</option>
          </select>
          <ChevronDown
            class="pointer-events-none absolute right-2 size-3.5 text-muted-foreground"
            aria-hidden="true"
          />
        </div>
      </div>
    </div>

    {#if filteredFiles.length === 0}
      <div
        class="flex flex-col items-center gap-2 rounded-xl border border-dashed border-border bg-card/50 px-6 py-10 text-center"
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
        <div
          class="hidden border-b border-border bg-surface-subtle text-xs font-medium text-muted-foreground md:grid md:grid-cols-[minmax(0,1fr)_7.25rem_5.25rem_8.75rem_11rem] md:items-center lg:grid-cols-[minmax(0,1fr)_6.75rem_5.75rem_7.25rem_5.25rem_8.75rem_11rem]"
        >
          <div class="px-4 py-2.5">
            <button
              type="button"
              aria-pressed={sortColumn === "file"}
              aria-label={sortButtonAriaLabel("file", t.excel.directory.columns.file)}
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
          </div>

          <div class="hidden px-2.5 py-2.5 whitespace-nowrap lg:block">
            <button
              type="button"
              aria-pressed={sortColumn === "debut"}
              aria-label={sortButtonAriaLabel("debut", t.excel.directory.columns.debut)}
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
          </div>

          <div class="hidden px-2.5 py-2.5 text-right whitespace-nowrap lg:block">
            <button
              type="button"
              aria-pressed={sortColumn === "records"}
              aria-label={sortButtonAriaLabel("records", t.excel.directory.columns.records)}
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
          </div>

          <div class="px-2.5 py-2.5 text-right whitespace-nowrap">
            <button
              type="button"
              aria-pressed={sortColumn === "hashes"}
              aria-label={sortButtonAriaLabel("hashes", t.excel.directory.columns.hashes)}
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
          </div>

          <div class="px-2.5 py-2.5 text-right whitespace-nowrap">
            <button
              type="button"
              aria-pressed={sortColumn === "size"}
              aria-label={sortButtonAriaLabel("size", t.excel.directory.columns.size)}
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
          </div>

          <div class="px-2.5 py-2.5 text-right whitespace-nowrap">
            <button
              type="button"
              aria-pressed={sortColumn === "diff"}
              aria-label={sortButtonAriaLabel("diff", t.excel.directory.columns.diff)}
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
          </div>

          <div class="py-2.5 pr-4 pl-2 text-right whitespace-nowrap">
            {t.excel.directory.columns.actions}
          </div>
        </div>

        <ul class="divide-y divide-border-subtle">
          {#each visibleFiles as file, idx (file.filename)}
            {const [stem, suffix] = $derived(splitExcelFilename(file.filename))}
            {const fileHref = $derived(
              buildExcelFileUrl(file.filename, {
                channel: queryState.channel,
                locale: queryState.locale,
              }),
            )}
            {const diffHref = $derived(
              buildExcelDiffUrl(file.filename, {
                channel: queryState.channel,
                locale: queryState.locale,
              }),
            )}
            <li
              class={cn(
                "flex flex-col gap-2 px-3.5 py-3 transition-colors hover:bg-surface-subtle/70 md:grid md:grid-cols-[minmax(0,1fr)_7.25rem_5.25rem_8.75rem_11rem] md:items-center md:gap-0 md:p-0 lg:grid-cols-[minmax(0,1fr)_6.75rem_5.75rem_7.25rem_5.25rem_8.75rem_11rem]",
                idx >= 25 && "deferred-excel-row",
              )}
            >
              <div class="min-w-0 md:px-4 md:py-2.5">
                <div class="flex min-w-0 flex-wrap items-center gap-1.5">
                  <AppLink
                    href={fileHref}
                    prefetch
                    class="group min-w-0 font-mono text-sm font-medium break-words focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
                  >
                    <span lang="en" class="text-foreground group-hover:text-primary">
                      {stem}
                    </span>{#if suffix}<span lang="en" class="font-normal text-muted-foreground">
                        {suffix}
                      </span>{/if}
                  </AppLink>
                  {#if isNewFile(file)}
                    <span
                      class="inline-flex shrink-0 items-center rounded-full border border-diff-add-border bg-diff-add px-1.5 py-px text-[10px] font-medium text-diff-add-foreground"
                    >
                      {t.excel.directory.newTableBadge}
                    </span>
                  {:else if file.diff !== null && file.diff !== undefined}
                    <span
                      class="inline-flex shrink-0 items-center rounded-full border border-diff-mod-border bg-diff-mod px-1.5 py-px text-[10px] font-medium text-diff-mod-foreground"
                    >
                      {t.excel.directory.modifiedTableBadge}
                    </span>
                  {/if}
                </div>
              </div>

              <div
                class="hidden px-2.5 py-2.5 font-mono text-xs text-muted-foreground tabular-nums lg:block"
              >
                {file.first_seen ?? t.excel.directory.noChangesDash}
              </div>

              <div
                class="hidden px-2.5 py-2.5 text-right font-mono text-xs text-foreground tabular-nums lg:block"
              >
                {formatCount(file.record_count ?? 0)}
              </div>

              <div
                class="hidden px-2.5 py-2.5 text-right font-mono text-xs font-medium text-foreground tabular-nums md:block"
              >
                {formatCount(file.hash_count)}
              </div>

              <div
                lang="en"
                class="hidden px-2.5 py-2.5 text-right font-mono text-xs text-muted-foreground tabular-nums md:block"
              >
                {formatByteSize(file.byte_size ?? 0)}
              </div>

              <div
                class="hidden px-2.5 py-2.5 text-right font-mono text-xs whitespace-nowrap tabular-nums md:block"
              >
                {#if file.diff !== null && file.diff !== undefined}
                  <AppLink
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
                  </AppLink>
                {:else}
                  <span class="text-muted-foreground">{t.excel.directory.noChangesDash}</span>
                {/if}
              </div>

              <div class="hidden py-2.5 pr-4 pl-2 text-right whitespace-nowrap md:block">
                <div class="inline-flex items-center justify-end gap-1.5 text-xs">
                  {#if file.diff !== null && file.diff !== undefined}
                    <AppLink
                      href={diffHref}
                      prefetch
                      aria-label={`${t.excel.directory.openDiff} — ${file.filename}`}
                      title={`${t.excel.directory.openDiff} — ${file.filename}`}
                      class="inline-flex h-7 items-center justify-center gap-1 rounded-md border border-border bg-surface-subtle px-2 font-medium whitespace-nowrap text-foreground transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                    >
                      <FileDiff class="size-3.5 shrink-0" aria-hidden="true" />
                      <span>{t.excel.directory.openDiff}</span>
                    </AppLink>
                  {/if}
                  <AppLink
                    href={fileHref}
                    prefetch
                    aria-label={`${t.excel.directory.browseFile} — ${file.filename}`}
                    title={`${t.excel.directory.browseFile} — ${file.filename}`}
                    class="inline-flex h-7 items-center justify-center gap-1 rounded-md border border-border-subtle bg-card px-2 font-medium whitespace-nowrap text-muted-foreground transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                  >
                    <Table2 class="size-3.5 shrink-0" aria-hidden="true" />
                    <span>{t.excel.directory.browseFile}</span>
                  </AppLink>
                </div>
              </div>

              <div class="flex flex-wrap items-center justify-between gap-2 md:hidden">
                <div
                  class="flex flex-wrap items-center gap-x-2.5 gap-y-1 font-mono text-xs text-muted-foreground tabular-nums"
                >
                  <span>
                    {formatCount(file.hash_count)}
                    {t.excel.directory.columns.hashes}
                  </span>
                  <span lang="en">{formatByteSize(file.byte_size ?? 0)}</span>
                  {#if file.diff !== null && file.diff !== undefined}
                    <AppLink
                      href={diffHref}
                      prefetch
                      class="inline-flex items-center gap-1 rounded-md px-1 py-0.5 hover:bg-muted"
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
                    </AppLink>
                  {/if}
                </div>

                <div class="inline-flex items-center gap-1.5 text-xs">
                  {#if file.diff !== null && file.diff !== undefined}
                    <AppLink
                      href={diffHref}
                      prefetch
                      aria-label={`${t.excel.directory.openDiff} — ${file.filename}`}
                      class="inline-flex min-h-9 items-center gap-1 rounded-md border border-border bg-surface-subtle px-2.5 font-medium text-foreground transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                    >
                      <FileDiff class="size-3.5 shrink-0" aria-hidden="true" />
                      <span>{t.excel.directory.openDiff}</span>
                    </AppLink>
                  {/if}
                  <AppLink
                    href={fileHref}
                    prefetch
                    aria-label={`${t.excel.directory.browseFile} — ${file.filename}`}
                    class="inline-flex min-h-9 items-center gap-1 rounded-md border border-border-subtle bg-card px-2.5 font-medium text-muted-foreground transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                  >
                    <Table2 class="size-3.5 shrink-0" aria-hidden="true" />
                    <span>{t.excel.directory.browseFile}</span>
                  </AppLink>
                </div>
              </div>
            </li>
          {/each}
        </ul>
      </div>

      {#if hiddenRemaining > 0}
        <div class="flex justify-center pt-1">
          <Button
            variant="outline"
            size="sm"
            class="min-h-11 w-full sm:min-h-9 sm:w-auto"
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
