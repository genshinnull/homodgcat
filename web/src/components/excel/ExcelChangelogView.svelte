<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import FileDiff from "@lucide/svelte/icons/file-diff";
  import Sparkles from "@lucide/svelte/icons/sparkles";
  import Table2 from "@lucide/svelte/icons/table-2";

  import { splitName } from "@/components/excel/ExcelFileHeader.svelte";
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
  import { matchesExcelFilenameQuery } from "@/lib/excel-format.ts";
  import { buildExcelChangelogUrl, buildExcelDiffUrl, buildExcelFileUrl } from "@/lib/excel-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Locale } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  type SortKey = "total" | "modified" | "alpha";
  type ChangeKind = ExcelChangelogEntry["change_kind"];

  interface Props {
    supportedLocales: readonly Locale[];
    state: ExcelChangelogQueryState;
    changelog: ExcelChangelogResponse;
  }

  let { supportedLocales, state: qs, changelog }: Props = $props();
  let filterText = $state("");
  let kindFilter = $derived.by<"all" | ChangeKind>(() => (void qs.channel, void qs.locale, "all"));
  let sortKey = $state<SortKey>("total");

  const c = $derived(i18n.t.excel.changelog);
  const allEntries = $derived(changelog.entries ?? []);
  const s = $derived(changelog.summary);
  const totalTables = $derived((s.added_files ?? 0) + (s.modified_files ?? 0));
  const effKind = $derived<"all" | ChangeKind>(
    (kindFilter === "added" && !(s.added_files ?? 0)) ||
      (kindFilter === "modified" && !(s.modified_files ?? 0))
      ? "all"
      : kindFilter,
  );
  const totalOf = (e: ExcelChangelogEntry) =>
    e.added_records + e.modified_records + e.removed_records;
  const filtered = $derived.by(() => {
    const q = filterText.trim();
    return allEntries
      .filter(
        (e) =>
          (effKind === "all" || e.change_kind === effKind) &&
          (!q || matchesExcelFilenameQuery(e.filename, q)),
      )
      .toSorted((a, b) =>
        sortKey === "alpha"
          ? a.filename.localeCompare(b.filename)
          : (sortKey === "modified" ? b.modified_records - a.modified_records : 0) ||
            totalOf(b) - totalOf(a) ||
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
          [id, tpl, filtered.filter((e) => e.change_kind === kind), kind] as const,
      )
      .filter(([, , rows]) => rows.length > 0),
  );
  const kpis = $derived<readonly (readonly [string, string, string, string?])[]>([
    [
      c.kpiChangedTables,
      i18n.num(totalTables),
      "text-foreground",
      i18n.fmt(c.kpiTableBreakdown, {
        added: i18n.num(s.added_files ?? 0),
        modified: i18n.num(s.modified_files ?? 0),
      }),
    ],
    [c.kpiAddedRecords, `+${i18n.num(s.added_records ?? 0)}`, "text-diff-add-foreground"],
    [c.kpiModifiedRecords, `~${i18n.num(s.modified_records ?? 0)}`, "text-diff-mod-foreground"],
    [c.kpiRemovedRecords, `-${i18n.num(s.removed_records ?? 0)}`, "text-diff-del-foreground"],
  ]);
  const kindOptions = $derived<readonly FilterPillOption<"all" | ChangeKind>[]>([
    { value: "all", label: i18n.count(c.kindAll, totalTables) },
    ...(
      [
        ["added", c.kindAdded, s.added_files ?? 0, "add"],
        ["modified", c.kindModified, s.modified_files ?? 0, "mod"],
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
  const switchLocale = (locale: Locale): void => {
    if (locale !== qs.locale) router.get(buildExcelChangelogUrl({ channel: qs.channel, locale }));
  };
</script>

{#snippet tableRow(entry: ExcelChangelogEntry, idx: number)}
  {const opts = $derived({ channel: qs.channel, locale: qs.locale })}
  {const diffHref = $derived(buildExcelDiffUrl(entry.filename, opts))}
  {const fileHref = $derived(buildExcelFileUrl(entry.filename, opts))}
  <tr class={cn("transition-colors hover:bg-surface-subtle/70", idx >= 25 && "deferred-excel-row")}>
    <td class="px-4 py-2.5">
      <AppLink
        href={diffHref}
        prefetch
        class="group font-mono text-sm font-medium focus-visible:rounded-sm"
      >
        {@render splitName(entry.filename, true)}
      </AppLink>
    </td>
    {#each [[entry.added_records, "+", "text-diff-add-foreground"], [entry.modified_records, "~", "text-diff-mod-foreground"], [entry.removed_records, "-", "text-diff-del-foreground"]] as const as [n, pfx, tone] (pfx)}
      <td class="ui-meta px-3 py-2.5 text-right whitespace-nowrap">
        {#if n > 0}<span class={cn("font-medium", tone)}>{pfx}{i18n.num(n)}</span>{:else}<span>
            0
          </span>{/if}
      </td>
    {/each}
    <td class="py-2.5 pr-3 pl-2 text-right whitespace-nowrap sm:pr-4">
      <div class="inline-flex items-center justify-end gap-1.5">
        {#each [[diffHref, c.viewDiff, FileDiff, true], [fileHref, c.browseFile, Table2, false]] as const as [href, label, Icon, pri] (label)}
          <AppLink
            {href}
            prefetch
            data-size="sm"
            data-variant={pri ? "subtle" : undefined}
            aria-label={`${label} — ${entry.filename}`}
            title={`${label} — ${entry.filename}`}
            class={cn(
              "ui-btn w-7 px-0 hover:border-primary/50 hover:text-primary sm:w-auto sm:px-2",
              pri ? "border-border" : "border-border-subtle text-muted-foreground",
            )}
          >
            <Icon class="size-3.5 shrink-0" aria-hidden="true" />
            <span class="hidden sm:inline">{label}</span>
          </AppLink>
        {/each}
      </div>
    </td>
  </tr>
{/snippet}

<div class="flex flex-col gap-4">
  <div class="grid grid-cols-2 gap-3 sm:grid-cols-4">
    {#each kpis as [label, value, tone, sub] (label)}
      <div class="ui-panel gap-1">
        <span class="ui-kicker">{label}</span>
        <span class={cn("font-mono text-xl font-semibold tabular-nums", tone)}>{value}</span>
        {#if sub}<span class="ui-meta-xs">{sub}</span>{/if}
      </div>
    {/each}
  </div>

  {#if allEntries.length === 0}
    <EmptyState message={i18n.fmt(c.emptyNoEntries, { locale: qs.locale })}>
      <LocaleSwitcher locales={supportedLocales} value={qs.locale} onSelect={switchLocale} />
    </EmptyState>
  {:else}
    <div class="ui-panel gap-2.5 lg:flex-row lg:items-center lg:justify-between">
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
          value={effKind}
          onSelect={(next) => (kindFilter = next)}
          ariaLabel={c.kindGroupLabel}
        />
        <SelectField
          value={sortKey}
          options={sortOptions}
          ariaLabel={c.sortLabel}
          onchange={(v) => (sortKey = v as SortKey)}
        />
        <LocaleSwitcher locales={supportedLocales} value={qs.locale} onSelect={switchLocale} />
      </div>
    </div>

    {#if filtered.length === 0}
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
            <div role="region" aria-labelledby={sectionId} class="archival-card overflow-x-auto">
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
                  {#each rows as entry, idx (entry.filename)}{@render tableRow(entry, idx)}{/each}
                </tbody>
              </table>
            </div>
          </section>
        {/each}
      </div>
    {/if}
  {/if}
</div>
