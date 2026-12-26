<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import ArrowDown from "@lucide/svelte/icons/arrow-down";
  import ArrowUp from "@lucide/svelte/icons/arrow-up";
  import ArrowUpDown from "@lucide/svelte/icons/arrow-up-down";
  import FileDiff from "@lucide/svelte/icons/file-diff";
  import Info from "@lucide/svelte/icons/info";
  import Table2 from "@lucide/svelte/icons/table-2";

  import AppShell from "@/components/AppShell.svelte";
  import {
    AppLink,
    EmptyState,
    FilterPillBar,
    LocaleSwitcher,
    SearchInput,
    SelectField,
    StatusBadge,
    type FilterPillOption,
  } from "@/components/shared";
  import { Button } from "@/components/ui/button";
  import type { ExcelDiffCounts, ExcelFileSummary, ExcelIndexPageProps } from "@/generated/types";
  import * as exFmt from "@/lib/excel-format.ts";
  import * as exUrl from "@/lib/excel-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  type FilterPill = "all" | "changed" | "new";
  type SortCol = "file" | "debut" | "records" | "hashes" | "size" | "diff";

  const INITIAL_LIMIT = 100;
  const GRID_COLS =
    "md:grid md:grid-cols-[minmax(0,1fr)_7.25rem_5.25rem_8.75rem_11rem] md:items-center lg:grid-cols-[minmax(0,1fr)_6.75rem_5.75rem_7.25rem_5.25rem_8.75rem_11rem]";
  const CELL = "hidden px-2.5 py-2.5 font-mono text-xs tabular-nums";
  const MOBILE_SORT: readonly SortCol[] = ["hashes", "diff", "records", "size", "debut", "file"];
  const COLUMNS: readonly (readonly [SortCol, string, boolean?])[] = [
    ["file", "px-4 py-2.5"],
    ["debut", "hidden px-2.5 py-2.5 whitespace-nowrap lg:block", true],
    ["records", "hidden px-2.5 py-2.5 text-right whitespace-nowrap lg:block"],
    ["hashes", "px-2.5 py-2.5 text-right whitespace-nowrap"],
    ["size", "px-2.5 py-2.5 text-right whitespace-nowrap"],
    ["diff", "px-2.5 py-2.5 text-right whitespace-nowrap"],
  ];

  const byName = (a: ExcelFileSummary, b: ExcelFileSummary) => a.filename.localeCompare(b.filename);
  const diffTotal = (f: ExcelFileSummary) =>
    f.diff ? f.diff.added_records + f.diff.modified_records + f.diff.removed_records : 0;
  const COMPARATORS: Readonly<
    Record<SortCol, (a: ExcelFileSummary, b: ExcelFileSummary, d: number) => number>
  > = {
    file: (a, b, d) => byName(a, b) * d,
    records: (a, b, d) => ((a.record_count ?? 0) - (b.record_count ?? 0)) * d || byName(a, b),
    size: (a, b, d) => ((a.byte_size ?? 0) - (b.byte_size ?? 0)) * d || byName(a, b),
    hashes: (a, b, d) => (a.hash_count - b.hash_count) * d || byName(a, b),
    debut: (a, b, d) => {
      const [va, vb] = [exFmt.versionSortKey(a.first_seen), exFmt.versionSortKey(b.first_seen)];
      return va !== vb
        ? va < 0
          ? 1
          : vb < 0
            ? -1
            : (va - vb) * d
        : b.hash_count - a.hash_count || byName(a, b);
    },
    diff: (a, b, d) => {
      const [ah, bh] = [a.diff != null, b.diff != null];
      return ah !== bh
        ? ah
          ? -1
          : 1
        : (ah ? (diffTotal(a) - diffTotal(b)) * d : 0) ||
            b.hash_count - a.hash_count ||
            byName(a, b);
    },
  };

  let p: ExcelIndexPageProps = $props();
  const s = $derived(p.state);
  const scopeKey = $derived(`${s.channel}:${s.locale}`);
  let searchInput = $derived(s.q);
  let activePill = $derived.by<FilterPill>(() => (void scopeKey, "all"));
  let sortCol = $state<SortCol>("hashes");
  let sortDir = $state<"asc" | "desc">("desc");
  let showAllRows = $derived.by(() => (void scopeKey, false));

  const dt = $derived(i18n.t.excel.directory);
  const files = $derived(p.data.files ?? []);
  const toVer = $derived(s.channel === "BETA" ? p.bundle.latest_beta : p.bundle.latest_rel);
  const isBetaOnly = (f: ExcelFileSummary) => s.channel === "BETA" && f.in_beta && !f.in_rel;
  const isNew = (f: ExcelFileSummary) => f.diff?.change_kind === "added" || isBetaOnly(f);
  const isChanged = (f: ExcelFileSummary) => f.diff != null || isBetaOnly(f);
  const changedCount = $derived(files.filter(isChanged).length);
  const newCount = $derived(files.filter(isNew).length);
  const effectivePill = $derived<FilterPill>(
    (activePill === "changed" && (!toVer || !changedCount)) ||
      (activePill === "new" && (!toVer || !newCount))
      ? "all"
      : activePill,
  );
  const summaryText = $derived.by(() => {
    const total = i18n.num(files.length);
    if (!toVer) return i18n.fmt(dt.summaryNoDiff, { total, channel: i18n.t.channels[s.channel] });
    const changed = i18n.num(changedCount);
    return s.channel === "BETA"
      ? i18n.fmt(dt.summaryBeta, { total, changed })
      : i18n.fmt(dt.summary, { total, changed, to: toVer });
  });

  const filterOptions = $derived.by<readonly FilterPillOption<FilterPill>[]>(() => {
    const opt = (
      value: "changed" | "new",
      n: number,
      beta: string,
      rel: string,
      tone: "mod" | "add",
    ): FilterPillOption<FilterPill>[] =>
      toVer && n > 0
        ? [
            {
              value,
              label: s.channel === "BETA" ? beta : i18n.fmt(rel, { to: toVer }),
              count: i18n.num(n),
              tone,
            },
          ]
        : [];
    return [
      { value: "all", label: dt.filterAll, count: i18n.num(files.length) },
      ...opt("changed", changedCount, dt.filterBetaChanged, dt.filterChanged, "mod"),
      ...opt("new", newCount, dt.filterBetaNew, dt.filterNew, "add"),
    ];
  });

  const filtered = $derived.by(() => {
    const q = searchInput.trim();
    const dir = sortDir === "asc" ? 1 : -1;
    return files
      .filter(
        (f) =>
          (effectivePill !== "changed" || isChanged(f)) &&
          (effectivePill !== "new" || isNew(f)) &&
          (!q || exFmt.matchesExcelFilenameQuery(f.filename, q)),
      )
      .toSorted((a, b) => COMPARATORS[sortCol](a, b, dir));
  });
  const visible = $derived(
    showAllRows || searchInput.trim() ? filtered : filtered.slice(0, INITIAL_LIMIT),
  );
  const hiddenRemaining = $derived(Math.max(0, filtered.length - visible.length));

  const navigate = (channel: Channel, locale: Locale) =>
    router.get(exUrl.buildExcelIndexUrl({ channel, locale, q: searchInput.trim() }));
  const setSort = (col: SortCol, toggle = true) => {
    sortDir =
      toggle && sortCol === col
        ? sortDir === "asc"
          ? "desc"
          : "asc"
        : col === "file"
          ? "asc"
          : "desc";
    sortCol = col;
  };
  const sortAria = (col: SortCol, label: string) =>
    sortCol === col
      ? i18n.fmt(dt.sortActiveLabel, {
          column: label,
          direction: sortDir === "asc" ? dt.sortAscending : dt.sortDescending,
        })
      : label;
</script>

{#snippet diffLink(diff: ExcelDiffCounts, href: string, desktop: boolean)}
  <AppLink
    {href}
    prefetch
    class={cn(
      "inline-flex items-center gap-1 rounded-md px-1 py-0.5 hover:bg-muted",
      desktop && "flex-wrap justify-end transition-colors",
    )}
  >
    {#if diff.added_records > 0}<span class="text-diff-add-foreground">
        +{i18n.num(diff.added_records)}
      </span>{/if}
    {#if diff.modified_records > 0}<span class="text-diff-mod-foreground">
        ~{i18n.num(diff.modified_records)}
      </span>{/if}
    {#if diff.removed_records > 0}<span class="text-diff-del-foreground">
        -{i18n.num(diff.removed_records)}
      </span>{/if}
  </AppLink>
{/snippet}

{#snippet rowActions(file: ExcelFileSummary, fileHref: string, diffHref: string, mobile: boolean)}
  {const items = $derived([
    ...(file.diff != null ? [[diffHref, FileDiff, dt.openDiff, true] as const] : []),
    [fileHref, Table2, dt.browseFile, false] as const,
  ])}
  <div class={cn("inline-flex items-center gap-1.5 text-xs", !mobile && "justify-end")}>
    {#each items as [href, Icon, label, primary] (label)}
      <AppLink
        {href}
        prefetch
        aria-label={`${label} — ${file.filename}`}
        title={mobile ? undefined : `${label} — ${file.filename}`}
        class={cn(
          "archival-action justify-center hover:bg-card",
          primary ? "bg-surface-subtle" : "border-border-subtle text-muted-foreground",
          mobile && "min-h-9",
        )}
      >
        <Icon class="size-3.5 shrink-0" aria-hidden="true" />
        <span>{label}</span>
      </AppLink>
    {/each}
  </div>
{/snippet}

<svelte:head><title>{i18n.t.excel.pageTitle} — {i18n.t.siteName}</title></svelte:head>

<AppShell
  bundle={p.bundle}
  channel={s.channel}
  locale={s.locale}
  activeNav="excel"
  onChannelSwitch={(next) => navigate(next, s.locale)}
>
  <div class="flex flex-col gap-4">
    <div class="flex min-h-8.5 flex-wrap items-center justify-between gap-3">
      <div class="flex flex-wrap items-baseline gap-x-2.5 gap-y-0.5">
        <h1 id="excel-directory-heading" class="text-xl font-semibold tracking-tight">
          {dt.heading}
        </h1>
        <p class="text-xs text-muted-foreground">{summaryText}</p>
      </div>
      <LocaleSwitcher
        locales={p.supported_locales}
        value={s.locale}
        onSelect={(next) => {
          if (next !== s.locale) navigate(s.channel, next);
        }}
      />
    </div>

    <div class="archival-card flex flex-col gap-3 p-3.5">
      <div class="flex flex-col gap-2.5 lg:flex-row lg:items-center">
        <search class="min-w-0 flex-1">
          <SearchInput
            bind:value={searchInput}
            ariaLabel={dt.searchLabel}
            placeholder={dt.searchPlaceholder}
            class="w-full"
          />
        </search>
        <FilterPillBar
          options={filterOptions}
          value={effectivePill}
          onSelect={(next) => (activePill = next)}
          ariaLabel={dt.filterGroupLabel}
          class="shrink-0"
        />
      </div>
      <div
        class="flex items-center justify-between gap-2 border-t border-border-subtle pt-2 text-xs text-muted-foreground md:hidden"
      >
        <label for="excel-directory-sort" class="font-medium text-muted-foreground">
          {dt.sortLabel}
        </label>
        <SelectField
          id="excel-directory-sort"
          size="md"
          value={sortCol}
          options={MOBILE_SORT.map((value) => ({ value, label: dt.columns[value] }))}
          onchange={(next) => setSort(next as SortCol, false)}
        />
      </div>
    </div>

    {#if !filtered.length}
      <EmptyState
        title={dt.emptyTitle}
        message={dt.emptyBody}
        actionLabel={i18n.t.search.clearAllFilters}
        onAction={() => ((searchInput = ""), (activePill = "all"))}
      />
    {:else}
      <div role="region" aria-labelledby="excel-directory-heading" class="archival-card">
        <div
          class={cn(
            "hidden border-b border-border bg-surface-subtle text-xs font-medium text-muted-foreground",
            GRID_COLS,
          )}
        >
          {#each COLUMNS as [col, cellCls, hasInfo] (col)}
            {const label = $derived(dt.columns[col])}
            {const active = $derived(sortCol === col)}
            {const SortIcon = $derived(
              active ? (sortDir === "asc" ? ArrowUp : ArrowDown) : ArrowUpDown,
            )}
            <div class={cellCls}>
              <button
                type="button"
                aria-pressed={active}
                aria-label={sortAria(col, label)}
                title={hasInfo ? dt.debutTooltip : undefined}
                onclick={() => setSort(col)}
                class={cn(
                  "inline-flex items-center gap-1 hover:text-foreground focus-visible:rounded-sm",
                  col !== "file" && col !== "debut" && "justify-end",
                )}
              >
                <span>{label}</span>
                {#if hasInfo}<Info
                    class="size-3 text-muted-foreground/70"
                    aria-hidden="true"
                  />{/if}
                <SortIcon
                  class={active ? "size-3.5 text-primary" : "size-3 text-muted-foreground/60"}
                  aria-hidden="true"
                />
              </button>
            </div>
          {/each}
          <div class="py-2.5 pr-4 pl-2 text-right whitespace-nowrap">{dt.columns.actions}</div>
        </div>

        <ul class="divide-y divide-border-subtle">
          {#each visible as file, idx (file.filename)}
            {const [stem, suffix] = $derived(exFmt.splitExcelFilename(file.filename))}
            {const navOpts = $derived({ channel: s.channel, locale: s.locale })}
            {const fileHref = $derived(exUrl.buildExcelFileUrl(file.filename, navOpts))}
            {const diffHref = $derived(exUrl.buildExcelDiffUrl(file.filename, navOpts))}
            {const cells = $derived([
              [file.first_seen ?? dt.noChangesDash, "text-muted-foreground lg:block", undefined],
              [i18n.num(file.record_count ?? 0), "text-right text-foreground lg:block", undefined],
              [
                i18n.num(file.hash_count),
                "text-right font-medium text-foreground md:block",
                undefined,
              ],
              [
                exFmt.formatByteSize(file.byte_size ?? 0),
                "text-right text-muted-foreground md:block",
                "en",
              ],
            ] as const)}
            <li
              class={cn(
                "flex flex-col gap-2 px-3.5 py-3 transition-colors hover:bg-surface-subtle/70 md:gap-0 md:p-0",
                GRID_COLS,
                idx >= 25 && "deferred-excel-row",
              )}
            >
              <div class="min-w-0 md:px-4 md:py-2.5">
                <div class="flex min-w-0 flex-wrap items-center gap-1.5">
                  <AppLink
                    href={fileHref}
                    prefetch
                    class="group min-w-0 font-mono text-sm font-medium break-words focus-visible:rounded-sm"
                  >
                    <span lang="en" class="text-foreground group-hover:text-primary">
                      {stem}
                    </span>{#if suffix}<span lang="en" class="font-normal text-muted-foreground">
                        {suffix}
                      </span>{/if}
                  </AppLink>
                  {#if isNew(file)}
                    <StatusBadge tone="add" size="xs">{dt.newTableBadge}</StatusBadge>
                  {:else if file.diff != null}
                    <StatusBadge tone="mod" size="xs">{dt.modifiedTableBadge}</StatusBadge>
                  {/if}
                </div>
              </div>
              {#each cells as [val, cls, lang], cIdx (cIdx)}
                <div {lang} class={cn(CELL, cls)}>{val}</div>
              {/each}
              <div class={cn(CELL, "text-right whitespace-nowrap md:block")}>
                {#if file.diff != null}
                  {@render diffLink(file.diff, diffHref, true)}
                {:else}
                  <span class="text-muted-foreground">{dt.noChangesDash}</span>
                {/if}
              </div>
              <div class="hidden py-2.5 pr-4 pl-2 text-right whitespace-nowrap md:block">
                {@render rowActions(file, fileHref, diffHref, false)}
              </div>
              <div class="flex flex-wrap items-center justify-between gap-2 md:hidden">
                <div
                  class="flex flex-wrap items-center gap-x-2.5 gap-y-1 font-mono text-xs text-muted-foreground tabular-nums"
                >
                  <span>{i18n.num(file.hash_count)} {dt.columns.hashes}</span>
                  <span lang="en">{exFmt.formatByteSize(file.byte_size ?? 0)}</span>
                  {#if file.diff != null}{@render diffLink(file.diff, diffHref, false)}{/if}
                </div>
                {@render rowActions(file, fileHref, diffHref, true)}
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
            onclick={() => (showAllRows = true)}
          >
            {i18n.count(dt.showMore, hiddenRemaining)}
          </Button>
        </div>
      {/if}
    {/if}
  </div>
</AppShell>
