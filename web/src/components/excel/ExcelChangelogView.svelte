<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import ChevronDown from "@lucide/svelte/icons/chevron-down";
  import FileDiff from "@lucide/svelte/icons/file-diff";
  import Sparkles from "@lucide/svelte/icons/sparkles";
  import Table2 from "@lucide/svelte/icons/table-2";

  import { AppLink, LocaleSwitcher, SearchInput } from "@/components/shared";
  import { Badge } from "@/components/ui/badge";
  import { Button } from "@/components/ui/button";
  import type {
    ExcelChangelogEntry,
    ExcelChangelogQueryState,
    ExcelChangelogResponse,
  } from "@/generated/types";
  import { matchesExcelFilenameQuery, splitExcelFilename } from "@/lib/excel-format.ts";
  import { buildExcelChangelogUrl, buildExcelDiffUrl, buildExcelFileUrl } from "@/lib/excel-url.ts";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import type { Locale } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  type ChangelogSortKey = "total" | "modified" | "alpha";
  type TableChangeKind = ExcelChangelogEntry["change_kind"];

  interface Props {
    supportedLocales: readonly Locale[];
    state: ExcelChangelogQueryState;
    changelog: ExcelChangelogResponse;
  }

  let { supportedLocales, state: queryState, changelog }: Props = $props();

  let filterText = $state("");
  let kindFilter = $derived.by<"all" | TableChangeKind>(() => {
    void queryState.channel;
    void queryState.locale;
    return "all";
  });
  let sortKey = $state<ChangelogSortKey>("total");

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const numberFormatter = $derived(new Intl.NumberFormat(uiLang));
  const allEntries = $derived(changelog.entries ?? []);
  const summary = $derived(changelog.summary);
  const totalTables = $derived((summary.added_files ?? 0) + (summary.modified_files ?? 0));
  const effectiveKindFilter = $derived.by<"all" | TableChangeKind>(() => {
    if (kindFilter === "added" && (summary.added_files ?? 0) === 0) return "all";
    if (kindFilter === "modified" && (summary.modified_files ?? 0) === 0) return "all";
    return kindFilter;
  });

  function entryTotal(entry: ExcelChangelogEntry): number {
    return entry.added_records + entry.modified_records + entry.removed_records;
  }

  function compareEntries(a: ExcelChangelogEntry, b: ExcelChangelogEntry): number {
    if (sortKey === "alpha") {
      return a.filename.localeCompare(b.filename);
    }
    if (sortKey === "modified") {
      const modDiff = b.modified_records - a.modified_records;
      if (modDiff !== 0) {
        return modDiff;
      }
    }
    const totDiff = entryTotal(b) - entryTotal(a);
    if (totDiff !== 0) {
      return totDiff;
    }
    return a.filename.localeCompare(b.filename);
  }

  const filteredEntries = $derived.by<readonly ExcelChangelogEntry[]>(() => {
    const query = filterText.trim();
    const matched = allEntries.filter((entry) => {
      if (effectiveKindFilter !== "all" && entry.change_kind !== effectiveKindFilter) {
        return false;
      }
      if (query.length > 0 && !matchesExcelFilenameQuery(entry.filename, query)) {
        return false;
      }
      return true;
    });
    return matched.toSorted(compareEntries);
  });

  const addedEntries = $derived(filteredEntries.filter((e) => e.change_kind === "added"));
  const modifiedEntries = $derived(filteredEntries.filter((e) => e.change_kind === "modified"));

  function formatCount(value: number): string {
    return numberFormatter.format(value);
  }

  function stripCountSuffix(template: string): string {
    return template.replace(/\s*[（(]\{count\}[）)]$/, "");
  }

  function handleLocaleSwitch(nextLocale: Locale): void {
    if (nextLocale === queryState.locale) {
      return;
    }
    router.get(buildExcelChangelogUrl({ channel: queryState.channel, locale: nextLocale }));
  }
</script>

{#snippet sectionTable(
  sectionId: string,
  heading: string,
  caption: string,
  rows: readonly ExcelChangelogEntry[],
  badgeVariant: TableChangeKind,
)}
  <section class="flex flex-col gap-3">
    <div class="flex items-center gap-2">
      {#if badgeVariant === "added"}
        <Sparkles class="size-4 text-diff-add-foreground" aria-hidden="true" />
      {:else}
        <FileDiff class="size-4 text-diff-mod-foreground" aria-hidden="true" />
      {/if}
      <h2 id={sectionId} class="text-base font-semibold tracking-tight text-foreground">
        {heading}
      </h2>
      <Badge variant="secondary" class="font-mono">
        {formatCount(rows.length)}
      </Badge>
    </div>

    <div
      role="region"
      aria-labelledby={sectionId}
      class="overflow-x-auto rounded-xl border border-border bg-card"
    >
      <table class="w-full border-collapse text-left text-sm">
        <caption class="sr-only">{caption}</caption>
        <thead>
          <tr
            class="border-b border-border bg-surface-subtle text-xs font-medium text-muted-foreground"
          >
            <th scope="col" class="px-4 py-2.5 whitespace-nowrap">{t.excel.changelog.colTable}</th>
            <th scope="col" class="px-3 py-2.5 text-right font-mono whitespace-nowrap">
              {t.excel.changelog.colAdded}
            </th>
            <th scope="col" class="px-3 py-2.5 text-right font-mono whitespace-nowrap">
              {t.excel.changelog.colModified}
            </th>
            <th scope="col" class="px-3 py-2.5 text-right font-mono whitespace-nowrap">
              {t.excel.changelog.colRemoved}
            </th>
            <th scope="col" class="py-2.5 pr-3 pl-2 text-right whitespace-nowrap sm:pr-4">
              {t.excel.changelog.colLinks}
            </th>
          </tr>
        </thead>
        <tbody class="divide-y divide-border-subtle">
          {#each rows as entry, idx (entry.filename)}
            {const [stem, suffix] = $derived(splitExcelFilename(entry.filename))}
            {const diffHref = $derived(
              buildExcelDiffUrl(entry.filename, {
                channel: queryState.channel,
                locale: queryState.locale,
              }),
            )}
            {const fileHref = $derived(
              buildExcelFileUrl(entry.filename, {
                channel: queryState.channel,
                locale: queryState.locale,
              }),
            )}
            <tr
              class={cn(
                "transition-colors hover:bg-surface-subtle/70",
                idx >= 25 && "deferred-excel-row",
              )}
            >
              <td class="px-4 py-2.5">
                <AppLink
                  href={diffHref}
                  prefetch
                  class="group font-mono text-sm font-medium focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
                >
                  <span lang="en" class="text-foreground group-hover:text-primary">
                    {stem}
                  </span>{#if suffix}<span lang="en" class="font-normal text-muted-foreground">
                      {suffix}
                    </span>{/if}
                </AppLink>
              </td>
              <td class="px-3 py-2.5 text-right font-mono text-xs whitespace-nowrap tabular-nums">
                {#if entry.added_records > 0}
                  <span class="font-medium text-diff-add-foreground">
                    +{formatCount(entry.added_records)}
                  </span>
                {:else}
                  <span class="text-muted-foreground">0</span>
                {/if}
              </td>
              <td class="px-3 py-2.5 text-right font-mono text-xs whitespace-nowrap tabular-nums">
                {#if entry.modified_records > 0}
                  <span class="font-medium text-diff-mod-foreground">
                    ~{formatCount(entry.modified_records)}
                  </span>
                {:else}
                  <span class="text-muted-foreground">0</span>
                {/if}
              </td>
              <td class="px-3 py-2.5 text-right font-mono text-xs whitespace-nowrap tabular-nums">
                {#if entry.removed_records > 0}
                  <span class="font-medium text-diff-del-foreground">
                    -{formatCount(entry.removed_records)}
                  </span>
                {:else}
                  <span class="text-muted-foreground">0</span>
                {/if}
              </td>
              <td class="py-2.5 pr-3 pl-2 text-right whitespace-nowrap sm:pr-4">
                <div class="inline-flex items-center justify-end gap-1.5 text-xs">
                  <AppLink
                    href={diffHref}
                    prefetch
                    aria-label={`${t.excel.changelog.viewDiff} — ${entry.filename}`}
                    title={`${t.excel.changelog.viewDiff} — ${entry.filename}`}
                    class="inline-flex h-7 w-7 items-center justify-center gap-1 rounded-md border border-border bg-surface-subtle font-medium whitespace-nowrap text-foreground transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring sm:w-auto sm:px-2"
                  >
                    <FileDiff class="size-3.5 shrink-0" aria-hidden="true" />
                    <span class="hidden sm:inline">{t.excel.changelog.viewDiff}</span>
                  </AppLink>
                  <AppLink
                    href={fileHref}
                    prefetch
                    aria-label={`${t.excel.changelog.browseFile} — ${entry.filename}`}
                    title={`${t.excel.changelog.browseFile} — ${entry.filename}`}
                    class="inline-flex h-7 w-7 items-center justify-center gap-1 rounded-md border border-border-subtle bg-card font-medium whitespace-nowrap text-muted-foreground transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring sm:w-auto sm:px-2"
                  >
                    <Table2 class="size-3.5 shrink-0" aria-hidden="true" />
                    <span class="hidden sm:inline">{t.excel.changelog.browseFile}</span>
                  </AppLink>
                </div>
              </td>
            </tr>
          {/each}
        </tbody>
      </table>
    </div>
  </section>
{/snippet}

<div class="flex flex-col gap-4">
  <div class="grid grid-cols-2 gap-3 sm:grid-cols-4">
    <div class="flex flex-col gap-1 rounded-xl border border-border bg-card p-3.5">
      <span class="text-xs font-medium text-muted-foreground">
        {t.excel.changelog.kpiChangedTables}
      </span>
      <span class="font-mono text-xl font-semibold text-foreground tabular-nums">
        {formatCount(totalTables)}
      </span>
      <span class="font-mono text-[11px] text-muted-foreground tabular-nums">
        {formatMessage(t.excel.changelog.kpiTableBreakdown, {
          added: formatCount(summary.added_files ?? 0),
          modified: formatCount(summary.modified_files ?? 0),
        })}
      </span>
    </div>
    <div class="flex flex-col gap-1 rounded-xl border border-border bg-card p-3.5">
      <span class="text-xs font-medium text-muted-foreground">
        {t.excel.changelog.kpiAddedRecords}
      </span>
      <span class="font-mono text-xl font-semibold text-diff-add-foreground tabular-nums">
        +{formatCount(summary.added_records ?? 0)}
      </span>
    </div>
    <div class="flex flex-col gap-1 rounded-xl border border-border bg-card p-3.5">
      <span class="text-xs font-medium text-muted-foreground">
        {t.excel.changelog.kpiModifiedRecords}
      </span>
      <span class="font-mono text-xl font-semibold text-diff-mod-foreground tabular-nums">
        ~{formatCount(summary.modified_records ?? 0)}
      </span>
    </div>
    <div class="flex flex-col gap-1 rounded-xl border border-border bg-card p-3.5">
      <span class="text-xs font-medium text-muted-foreground">
        {t.excel.changelog.kpiRemovedRecords}
      </span>
      <span class="font-mono text-xl font-semibold text-diff-del-foreground tabular-nums">
        -{formatCount(summary.removed_records ?? 0)}
      </span>
    </div>
  </div>

  {#if allEntries.length === 0}
    <div
      class="flex flex-col items-center gap-3 rounded-xl border border-dashed border-border bg-card/50 px-6 py-10 text-center text-sm text-muted-foreground"
    >
      <p>{formatMessage(t.excel.changelog.emptyNoEntries, { locale: queryState.locale })}</p>
      <LocaleSwitcher
        locales={supportedLocales}
        value={queryState.locale}
        onSelect={handleLocaleSwitch}
      />
    </div>
  {:else}
    <div
      class="flex flex-col gap-2.5 rounded-xl border border-border bg-card p-3.5 lg:flex-row lg:items-center lg:justify-between"
    >
      <search class="min-w-0 flex-1">
        <SearchInput
          bind:value={filterText}
          ariaLabel={t.excel.changelog.filterLabel}
          placeholder={t.excel.changelog.filterPlaceholder}
          class="w-full"
        />
      </search>

      <div class="flex flex-wrap items-center gap-2">
        <div
          role="group"
          aria-label={t.excel.changelog.kindGroupLabel}
          class="flex flex-wrap items-center gap-1.5"
        >
          <button
            type="button"
            aria-pressed={effectiveKindFilter === "all"}
            onclick={() => {
              kindFilter = "all";
            }}
            class={cn(
              "inline-flex h-7 items-center rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
              effectiveKindFilter === "all"
                ? "border-primary bg-primary text-primary-foreground"
                : "border-border bg-surface-subtle text-foreground hover:bg-muted",
            )}
          >
            {formatMessage(t.excel.changelog.kindAll, { count: formatCount(totalTables) })}
          </button>

          {#if (summary.added_files ?? 0) > 0}
            <button
              type="button"
              aria-pressed={effectiveKindFilter === "added"}
              onclick={() => {
                kindFilter = "added";
              }}
              class={cn(
                "inline-flex h-7 items-center rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                effectiveKindFilter === "added"
                  ? "border-diff-add-border bg-diff-add font-semibold text-diff-add-foreground"
                  : "border-border bg-surface-subtle text-foreground hover:bg-muted",
              )}
            >
              {formatMessage(t.excel.changelog.kindAdded, {
                count: formatCount(summary.added_files ?? 0),
              })}
            </button>
          {/if}

          {#if (summary.modified_files ?? 0) > 0}
            <button
              type="button"
              aria-pressed={effectiveKindFilter === "modified"}
              onclick={() => {
                kindFilter = "modified";
              }}
              class={cn(
                "inline-flex h-7 items-center rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                effectiveKindFilter === "modified"
                  ? "border-diff-mod-border bg-diff-mod font-semibold text-diff-mod-foreground"
                  : "border-border bg-surface-subtle text-foreground hover:bg-muted",
              )}
            >
              {formatMessage(t.excel.changelog.kindModified, {
                count: formatCount(summary.modified_files ?? 0),
              })}
            </button>
          {/if}
        </div>

        <div class="relative inline-flex items-center">
          <select
            aria-label={t.excel.changelog.sortLabel}
            bind:value={sortKey}
            class="archival-select h-8 rounded-lg border border-input bg-card pr-7 pl-2.5 text-xs font-medium text-foreground transition-colors outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50"
          >
            <option value="total">{t.excel.changelog.sortOptions.total}</option>
            <option value="modified">{t.excel.changelog.sortOptions.modified}</option>
            <option value="alpha">{t.excel.changelog.sortOptions.alpha}</option>
          </select>
          <ChevronDown
            class="pointer-events-none absolute right-2 size-3.5 text-muted-foreground"
            aria-hidden="true"
          />
        </div>

        <LocaleSwitcher
          locales={supportedLocales}
          value={queryState.locale}
          onSelect={handleLocaleSwitch}
        />
      </div>
    </div>

    {#if filteredEntries.length === 0}
      <div
        class="flex flex-col items-center gap-2 rounded-xl border border-dashed border-border bg-card/50 px-6 py-10 text-center text-sm text-muted-foreground"
      >
        <p>{t.excel.changelog.emptyFiltered}</p>
        <Button
          variant="outline"
          size="sm"
          onclick={() => {
            filterText = "";
            kindFilter = "all";
          }}
        >
          {t.search.clearAllFilters}
        </Button>
      </div>
    {:else}
      <div class="flex flex-col gap-5">
        {#if addedEntries.length > 0}
          {@render sectionTable(
            "excel-cl-added-heading",
            stripCountSuffix(t.excel.changelog.sectionNew),
            formatMessage(t.excel.changelog.sectionNew, {
              count: formatCount(addedEntries.length),
            }),
            addedEntries,
            "added",
          )}
        {/if}

        {#if modifiedEntries.length > 0}
          {@render sectionTable(
            "excel-cl-modified-heading",
            stripCountSuffix(t.excel.changelog.sectionModified),
            formatMessage(t.excel.changelog.sectionModified, {
              count: formatCount(modifiedEntries.length),
            }),
            modifiedEntries,
            "modified",
          )}
        {/if}
      </div>
    {/if}
  {/if}
</div>
