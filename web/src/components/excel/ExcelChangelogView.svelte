<script lang="ts">
  import { Link, router } from "@inertiajs/svelte";
  import ArrowUpRight from "@lucide/svelte/icons/arrow-up-right";
  import ChevronDown from "@lucide/svelte/icons/chevron-down";
  import X from "@lucide/svelte/icons/x";

  import { Button } from "@/components/ui/button";
  import { Input } from "@/components/ui/input";
  import type {
    ExcelChangelogEntry,
    ExcelChangelogQueryState,
    ExcelChangelogResponse,
  } from "@/generated/types";
  import {
    getExcelGlossaryLabel,
    matchesExcelDirectoryQuery,
    splitExcelFilename,
  } from "@/lib/excel-glossary.ts";
  import {
    buildExcelChangelogUrl,
    buildExcelDiffUrl,
    buildExcelFileUrl,
    type ExcelChangeKind,
  } from "@/lib/excel-url.ts";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import { buildTextSearchUrl, createDefaultSearchState, type Locale } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  type ChangelogSortKey = "total" | "modified" | "alpha";

  interface Props {
    supportedLocales: readonly Locale[];
    state: ExcelChangelogQueryState;
    changelog: ExcelChangelogResponse;
  }

  let { supportedLocales, state: queryState, changelog }: Props = $props();

  let filterText = $state("");
  let kindFilter = $derived.by<"all" | ExcelChangeKind>(() => {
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
  const totalTables = $derived(
    (summary.added_files ?? 0) + (summary.modified_files ?? 0) + (summary.removed_files ?? 0),
  );
  const effectiveKindFilter = $derived.by<"all" | ExcelChangeKind>(() => {
    if (kindFilter === "added" && (summary.added_files ?? 0) === 0) return "all";
    if (kindFilter === "modified" && (summary.modified_files ?? 0) === 0) return "all";
    if (kindFilter === "removed" && (summary.removed_files ?? 0) === 0) return "all";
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
      if (query.length > 0 && !matchesExcelDirectoryQuery(entry.filename, query)) {
        return false;
      }
      return true;
    });
    return matched.toSorted(compareEntries);
  });

  const addedEntries = $derived(filteredEntries.filter((e) => e.change_kind === "added"));
  const modifiedEntries = $derived(filteredEntries.filter((e) => e.change_kind === "modified"));
  const removedEntries = $derived(filteredEntries.filter((e) => e.change_kind === "removed"));

  function formatCount(value: number): string {
    return numberFormatter.format(value);
  }

  function handleLocaleSwitch(nextLocale: Locale): void {
    if (nextLocale === queryState.locale) {
      return;
    }
    router.get(buildExcelChangelogUrl({ channel: queryState.channel, locale: nextLocale }));
  }

  function buildTextChangelogHref(filename: string): string {
    return buildTextSearchUrl(
      createDefaultSearchState({
        channel: queryState.channel,
        locale: queryState.locale,
        changelog: "all",
        excel_filename: filename,
      }),
      { changelogMode: true },
    );
  }
</script>

{#snippet sectionTable(
  sectionId: string,
  heading: string,
  rows: readonly ExcelChangelogEntry[],
  badgeVariant: ExcelChangeKind,
)}
  <section aria-labelledby={sectionId} class="flex flex-col gap-2">
    <div class="flex items-center gap-2">
      <h2 id={sectionId} class="text-sm font-semibold tracking-tight text-foreground">
        {heading}
      </h2>
      <span
        class={cn(
          "inline-flex size-2 rounded-full",
          badgeVariant === "added"
            ? "bg-diff-add-foreground"
            : badgeVariant === "removed"
              ? "bg-diff-del-foreground"
              : "bg-diff-mod-foreground",
        )}
        aria-hidden="true"
      ></span>
    </div>

    <div class="overflow-x-auto rounded-xl border border-border bg-card">
      <table class="w-full border-collapse text-left text-sm">
        <caption class="sr-only">{heading}</caption>
        <thead>
          <tr
            class="border-b border-border bg-surface-subtle text-xs font-medium text-muted-foreground"
          >
            <th scope="col" class="px-4 py-2.5">{t.excel.changelog.colTable}</th>
            <th scope="col" class="px-3 py-2.5 text-right font-mono"
              >{t.excel.changelog.colAdded}</th
            >
            <th scope="col" class="px-3 py-2.5 text-right font-mono"
              >{t.excel.changelog.colModified}</th
            >
            <th scope="col" class="px-3 py-2.5 text-right font-mono"
              >{t.excel.changelog.colRemoved}</th
            >
            <th scope="col" class="px-4 py-2.5 text-right">{t.excel.changelog.colLinks}</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-border-subtle">
          {#each rows as entry, idx (entry.filename)}
            {@const [stem, suffix] = splitExcelFilename(entry.filename)}
            {@const subtitle = getExcelGlossaryLabel(entry.filename, uiLang)}
            {@const diffHref = buildExcelDiffUrl(entry.filename, {
              channel: queryState.channel,
              locale: queryState.locale,
            })}
            {@const fileHref = buildExcelFileUrl(entry.filename, {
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
                <Link
                  href={diffHref}
                  prefetch
                  class="group flex flex-col gap-0.5 focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
                >
                  <span lang="en" class="font-mono text-sm font-medium group-hover:text-primary">
                    <span class="text-foreground group-hover:text-primary">{stem}</span
                    >{#if suffix}<span class="font-normal text-muted-foreground">{suffix}</span
                      >{/if}
                  </span>
                  {#if subtitle !== null}
                    <span class="text-xs text-muted-foreground">{subtitle}</span>
                  {/if}
                </Link>
              </td>
              <td class="px-3 py-2.5 text-right font-mono text-xs tabular-nums">
                {#if entry.added_records > 0}
                  <span class="font-medium text-diff-add-foreground">
                    +{formatCount(entry.added_records)}
                  </span>
                {:else}
                  <span class="text-muted-foreground/50">0</span>
                {/if}
              </td>
              <td class="px-3 py-2.5 text-right font-mono text-xs tabular-nums">
                {#if entry.modified_records > 0}
                  <span class="font-medium text-diff-mod-foreground">
                    ~{formatCount(entry.modified_records)}
                  </span>
                {:else}
                  <span class="text-muted-foreground/50">0</span>
                {/if}
              </td>
              <td class="px-3 py-2.5 text-right font-mono text-xs tabular-nums">
                {#if entry.removed_records > 0}
                  <span class="font-medium text-diff-del-foreground">
                    -{formatCount(entry.removed_records)}
                  </span>
                {:else}
                  <span class="text-muted-foreground/50">0</span>
                {/if}
              </td>
              <td class="px-4 py-2.5 text-right">
                <div class="inline-flex items-center justify-end gap-1.5 text-xs">
                  <Link
                    href={diffHref}
                    prefetch
                    class="inline-flex h-7 items-center rounded-md border border-border bg-surface-subtle px-2 font-medium text-foreground transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                  >
                    {t.excel.changelog.viewDiff}
                  </Link>
                  {#if entry.change_kind !== "removed"}
                    <Link
                      href={fileHref}
                      prefetch
                      class="inline-flex h-7 items-center rounded-md border border-border-subtle bg-card px-2 text-muted-foreground transition-colors hover:border-primary/50 hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                    >
                      {t.excel.changelog.browseFile}
                    </Link>
                    <Link
                      href={buildTextChangelogHref(entry.filename)}
                      prefetch
                      class="inline-flex h-7 items-center gap-0.5 rounded-md border border-border-subtle bg-card px-2 text-muted-foreground transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                    >
                      <span>{t.excel.changelog.textChangelogLink}</span>
                      <ArrowUpRight class="size-3" aria-hidden="true" />
                    </Link>
                  {/if}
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
  <div class="flex flex-wrap items-center justify-between gap-2">
    <p class="text-sm text-muted-foreground">
      {#if changelog.from_version !== null && changelog.to_version !== null}
        {formatMessage(t.excel.changelog.subtitle, {
          from: changelog.from_version,
          to: changelog.to_version,
        })}
      {:else}
        {t.excel.diff.subtitleNoWindow}
      {/if}
    </p>

    <div
      role="group"
      aria-label={t.search.dataLocaleLabel}
      class="inline-flex items-center gap-0.5 rounded-lg border border-border bg-surface-subtle p-0.5"
    >
      {#each supportedLocales as loc (loc)}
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
          removed: formatCount(summary.removed_files ?? 0),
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
      class="rounded-xl border border-dashed border-border bg-card px-6 py-10 text-center text-sm text-muted-foreground"
    >
      {formatMessage(t.excel.changelog.emptyNoEntries, { locale: queryState.locale })}
    </div>
  {:else}
    <div
      class="flex flex-col gap-2.5 rounded-xl border border-border bg-card p-3.5 lg:flex-row lg:items-center lg:justify-between"
    >
      <div class="relative flex min-w-0 flex-1 items-center gap-2">
        <Input
          type="search"
          bind:value={filterText}
          aria-label={t.excel.changelog.filterLabel}
          placeholder={t.excel.changelog.filterPlaceholder}
          class="min-w-0 flex-1"
        />
        {#if filterText.trim().length > 0}
          <button
            type="button"
            onclick={() => {
              filterText = "";
            }}
            aria-label={t.controls.clearInput}
            class="inline-flex size-7 shrink-0 items-center justify-center rounded-md border border-border-subtle bg-surface-subtle text-muted-foreground hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
          >
            <X class="size-3.5" aria-hidden="true" />
          </button>
        {/if}
      </div>

      <div class="flex flex-wrap items-center gap-2">
        <div
          role="group"
          aria-label={t.excel.changelog.kindGroupLabel}
          class="flex flex-wrap items-center gap-1"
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

          {#if (summary.removed_files ?? 0) > 0}
            <button
              type="button"
              aria-pressed={effectiveKindFilter === "removed"}
              onclick={() => {
                kindFilter = "removed";
              }}
              class={cn(
                "inline-flex h-7 items-center rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                effectiveKindFilter === "removed"
                  ? "border-diff-del-border bg-diff-del font-semibold text-diff-del-foreground"
                  : "border-border bg-surface-subtle text-foreground hover:bg-muted",
              )}
            >
              {formatMessage(t.excel.changelog.kindRemoved, {
                count: formatCount(summary.removed_files ?? 0),
              })}
            </button>
          {/if}
        </div>

        <div class="relative inline-flex items-center">
          <select
            aria-label={t.excel.changelog.sortLabel}
            bind:value={sortKey}
            class="archival-select h-8 rounded-md border border-input bg-card pr-7 pl-2.5 text-xs font-medium text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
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
      </div>
    </div>

    {#if filteredEntries.length === 0}
      <div
        class="flex flex-col items-center gap-2 rounded-xl border border-dashed border-border bg-card px-6 py-10 text-center text-sm text-muted-foreground"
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
            formatMessage(t.excel.changelog.sectionModified, {
              count: formatCount(modifiedEntries.length),
            }),
            modifiedEntries,
            "modified",
          )}
        {/if}

        {#if removedEntries.length > 0}
          {@render sectionTable(
            "excel-cl-removed-heading",
            formatMessage(t.excel.changelog.sectionRemoved, {
              count: formatCount(removedEntries.length),
            }),
            removedEntries,
            "removed",
          )}
        {/if}
      </div>
    {/if}
  {/if}
</div>
