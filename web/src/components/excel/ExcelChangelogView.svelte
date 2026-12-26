<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import FileDiff from "@lucide/svelte/icons/file-diff";
  import Sparkles from "@lucide/svelte/icons/sparkles";
  import Table2 from "@lucide/svelte/icons/table-2";

  import {
    AppLink,
    EmptyState,
    FilterPillBar,
    LocaleSwitcher,
    SearchInput,
    SelectField,
    type FilterPillOption,
  } from "@/components/shared";
  import { Badge } from "@/components/ui/badge";
  import type {
    ExcelChangelogEntry,
    ExcelChangelogQueryState,
    ExcelChangelogResponse,
  } from "@/generated/types";
  import { matchesExcelFilenameQuery, splitExcelFilename } from "@/lib/excel-format.ts";
  import { buildExcelChangelogUrl, buildExcelDiffUrl, buildExcelFileUrl } from "@/lib/excel-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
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
  let kindFilter = $derived.by<"all" | TableChangeKind>(
    () => (void queryState.channel, void queryState.locale, "all"),
  );
  let sortKey = $state<ChangelogSortKey>("total");

  const c = $derived(i18n.t.excel.changelog);
  const allEntries = $derived(changelog.entries ?? []);
  const summary = $derived(changelog.summary);
  const totalTables = $derived((summary.added_files ?? 0) + (summary.modified_files ?? 0));
  const effectiveKindFilter = $derived<"all" | TableChangeKind>(
    (kindFilter === "added" && (summary.added_files ?? 0) === 0) ||
      (kindFilter === "modified" && (summary.modified_files ?? 0) === 0)
      ? "all"
      : kindFilter,
  );

  const entryTotal = (e: ExcelChangelogEntry): number =>
    e.added_records + e.modified_records + e.removed_records;

  const filteredEntries = $derived.by<readonly ExcelChangelogEntry[]>(() => {
    const q = filterText.trim();
    return allEntries
      .filter(
        (e) =>
          (effectiveKindFilter === "all" || e.change_kind === effectiveKindFilter) &&
          (!q || matchesExcelFilenameQuery(e.filename, q)),
      )
      .toSorted((a, b) =>
        sortKey === "alpha"
          ? a.filename.localeCompare(b.filename)
          : (sortKey === "modified" ? b.modified_records - a.modified_records : 0) ||
            entryTotal(b) - entryTotal(a) ||
            a.filename.localeCompare(b.filename),
      );
  });

  const sections = $derived(
    (
      [
        ["excel-cl-added-heading", c.sectionNew, "added"],
        ["excel-cl-modified-heading", c.sectionModified, "modified"],
      ] as const
    )
      .map(
        ([id, tpl, kind]) =>
          [id, tpl, filteredEntries.filter((e) => e.change_kind === kind), kind] as const,
      )
      .filter(([, , rows]) => rows.length > 0),
  );

  const kpis = $derived([
    [
      c.kpiChangedTables,
      i18n.num(totalTables),
      "text-foreground",
      i18n.fmt(c.kpiTableBreakdown, {
        added: i18n.num(summary.added_files ?? 0),
        modified: i18n.num(summary.modified_files ?? 0),
      }),
    ],
    [c.kpiAddedRecords, `+${i18n.num(summary.added_records ?? 0)}`, "text-diff-add-foreground"],
    [
      c.kpiModifiedRecords,
      `~${i18n.num(summary.modified_records ?? 0)}`,
      "text-diff-mod-foreground",
    ],
    [c.kpiRemovedRecords, `-${i18n.num(summary.removed_records ?? 0)}`, "text-diff-del-foreground"],
  ] as readonly (readonly [string, string, string, string?])[]);

  const kindOptions = $derived<readonly FilterPillOption<"all" | TableChangeKind>[]>([
    { value: "all", label: i18n.count(c.kindAll, totalTables) },
    ...(
      [
        ["added", c.kindAdded, summary.added_files ?? 0, "add"],
        ["modified", c.kindModified, summary.modified_files ?? 0, "mod"],
      ] as const
    )
      .filter(([, , n]) => n > 0)
      .map(([value, tpl, n, tone]) => ({ value, label: i18n.count(tpl, n), tone })),
  ]);

  const sortOptions = $derived(
    (["total", "modified", "alpha"] as const).map((value) => ({
      value,
      label: c.sortOptions[value],
    })),
  );

  const handleLocaleSwitch = (locale: Locale): void => {
    if (locale !== queryState.locale) {
      router.get(buildExcelChangelogUrl({ channel: queryState.channel, locale }));
    }
  };
</script>

<div class="flex flex-col gap-4">
  <div class="grid grid-cols-2 gap-3 sm:grid-cols-4">
    {#each kpis as [label, value, tone, sub] (label)}
      <div class="flex flex-col gap-1 rounded-xl border border-border bg-card p-3.5">
        <span class="text-xs font-medium text-muted-foreground">{label}</span>
        <span class={cn("font-mono text-xl font-semibold tabular-nums", tone)}>{value}</span>
        {#if sub}
          <span class="font-mono text-[11px] text-muted-foreground tabular-nums">{sub}</span>
        {/if}
      </div>
    {/each}
  </div>

  {#if allEntries.length === 0}
    <EmptyState message={i18n.fmt(c.emptyNoEntries, { locale: queryState.locale })}>
      <LocaleSwitcher
        locales={supportedLocales}
        value={queryState.locale}
        onSelect={handleLocaleSwitch}
      />
    </EmptyState>
  {:else}
    <div
      class="flex flex-col gap-2.5 rounded-xl border border-border bg-card p-3.5 lg:flex-row lg:items-center lg:justify-between"
    >
      <search class="min-w-0 flex-1">
        <SearchInput
          bind:value={filterText}
          ariaLabel={c.filterLabel}
          placeholder={c.filterPlaceholder}
          class="w-full"
        />
      </search>

      <div class="flex flex-wrap items-center gap-2">
        <FilterPillBar
          options={kindOptions}
          value={effectiveKindFilter}
          onSelect={(next) => (kindFilter = next)}
          ariaLabel={c.kindGroupLabel}
        />
        <SelectField
          value={sortKey}
          options={sortOptions}
          ariaLabel={c.sortLabel}
          onchange={(v) => (sortKey = v as ChangelogSortKey)}
        />
        <LocaleSwitcher
          locales={supportedLocales}
          value={queryState.locale}
          onSelect={handleLocaleSwitch}
        />
      </div>
    </div>

    {#if filteredEntries.length === 0}
      <EmptyState
        message={c.emptyFiltered}
        actionLabel={i18n.t.search.clearAllFilters}
        onAction={() => {
          filterText = "";
          kindFilter = "all";
        }}
      />
    {:else}
      <div class="flex flex-col gap-5">
        {#each sections as [sectionId, template, rows, kind] (sectionId)}
          <section class="flex flex-col gap-3">
            <div class="flex items-center gap-2">
              {#if kind === "added"}
                <Sparkles class="size-4 text-diff-add-foreground" aria-hidden="true" />
              {:else}
                <FileDiff class="size-4 text-diff-mod-foreground" aria-hidden="true" />
              {/if}
              <h2 id={sectionId} class="text-base font-semibold tracking-tight text-foreground">
                {template.replace(/\s*[（(]\{count\}[）)]$/, "")}
              </h2>
              <Badge variant="secondary" class="font-mono">{i18n.num(rows.length)}</Badge>
            </div>

            <div
              role="region"
              aria-labelledby={sectionId}
              class="overflow-x-auto rounded-xl border border-border bg-card"
            >
              <table class="w-full border-collapse text-left text-sm">
                <caption class="sr-only">{i18n.count(template, rows.length)}</caption>
                <thead>
                  <tr
                    class="border-b border-border bg-surface-subtle text-xs font-medium text-muted-foreground"
                  >
                    <th scope="col" class="px-4 py-2.5 whitespace-nowrap">{c.colTable}</th>
                    {#each [c.colAdded, c.colModified, c.colRemoved] as col (col)}
                      <th scope="col" class="px-3 py-2.5 text-right font-mono whitespace-nowrap">
                        {col}
                      </th>
                    {/each}
                    <th scope="col" class="py-2.5 pr-3 pl-2 text-right whitespace-nowrap sm:pr-4">
                      {c.colLinks}
                    </th>
                  </tr>
                </thead>
                <tbody class="divide-y divide-border-subtle">
                  {#each rows as entry, idx (entry.filename)}
                    {const [stem, suffix] = $derived(splitExcelFilename(entry.filename))}
                    {const opts = $derived({
                      channel: queryState.channel,
                      locale: queryState.locale,
                    })}
                    {const diffHref = $derived(buildExcelDiffUrl(entry.filename, opts))}
                    {const fileHref = $derived(buildExcelFileUrl(entry.filename, opts))}
                    <tr
                      style:--deferred-h={idx >= 25 ? "56px" : undefined}
                      class={cn(
                        "transition-colors hover:bg-surface-subtle/70",
                        idx >= 25 && "deferred-row",
                      )}
                    >
                      <td class="px-4 py-2.5">
                        <AppLink
                          href={diffHref}
                          prefetch
                          class="group font-mono text-sm font-medium focus-visible:rounded-sm focus-visible:outline-offset-2"
                        >
                          <span lang="en" class="text-foreground group-hover:text-primary">
                            {stem}
                          </span>{#if suffix}<span
                              lang="en"
                              class="font-normal text-muted-foreground"
                            >
                              {suffix}
                            </span>{/if}
                        </AppLink>
                      </td>
                      {#each [[entry.added_records, "+", "text-diff-add-foreground"], [entry.modified_records, "~", "text-diff-mod-foreground"], [entry.removed_records, "-", "text-diff-del-foreground"]] as const as [n, pfx, tone] (pfx)}
                        <td
                          class="px-3 py-2.5 text-right font-mono text-xs whitespace-nowrap tabular-nums"
                        >
                          {#if n > 0}
                            <span class={cn("font-medium", tone)}>{pfx}{i18n.num(n)}</span>
                          {:else}
                            <span class="text-muted-foreground">0</span>
                          {/if}
                        </td>
                      {/each}
                      <td class="py-2.5 pr-3 pl-2 text-right whitespace-nowrap sm:pr-4">
                        <div class="inline-flex items-center justify-end gap-1.5 text-xs">
                          {#each [[diffHref, c.viewDiff, FileDiff, true], [fileHref, c.browseFile, Table2, false]] as const as [href, label, Icon, primary] (label)}
                            <AppLink
                              {href}
                              prefetch
                              aria-label={`${label} — ${entry.filename}`}
                              title={`${label} — ${entry.filename}`}
                              class={cn(
                                "inline-flex h-7 w-7 items-center justify-center gap-1 rounded-md border font-medium whitespace-nowrap transition-colors hover:border-primary/50 hover:text-primary sm:w-auto sm:px-2",
                                primary
                                  ? "border-border bg-surface-subtle text-foreground"
                                  : "border-border-subtle bg-card text-muted-foreground",
                              )}
                            >
                              <Icon class="size-3.5 shrink-0" aria-hidden="true" />
                              <span class="hidden sm:inline">{label}</span>
                            </AppLink>
                          {/each}
                        </div>
                      </td>
                    </tr>
                  {/each}
                </tbody>
              </table>
            </div>
          </section>
        {/each}
      </div>
    {/if}
  {/if}
</div>
