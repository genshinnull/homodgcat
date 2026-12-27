<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import ArrowUpDown from "@lucide/svelte/icons/arrow-up-down";

  import AppShell from "@/components/AppShell.svelte";
  import * as EP from "@/components/excel/ExcelPageLayout.svelte";
  import * as UI from "@/components/shared";
  import * as Ic from "@/components/shared/icons.ts";
  import type { ExcelDiffCounts, ExcelFileSummary, ExcelIndexPageProps } from "@/generated/types";
  import * as ef from "@/lib/excel-format.ts";
  import * as exUrl from "@/lib/excel-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  type FilterPill = "all" | "changed" | "new";
  type SortCol = "file" | "debut" | "records" | "hashes" | "size" | "diff";
  type FS = ExcelFileSummary;
  const GRID =
    "md:grid md:grid-cols-[minmax(0,1fr)_7.25rem_5.25rem_8.75rem_11rem] md:items-center lg:grid-cols-[minmax(0,1fr)_6.75rem_5.75rem_7.25rem_5.25rem_8.75rem_11rem]";
  const CELL = "hidden px-2.5 py-2.5 font-mono text-xs tabular-nums";
  const DIFF_TD = `${CELL} text-right whitespace-nowrap md:block`;
  const HDR_C = `hidden border-b border-border bg-surface-subtle text-xs font-medium text-muted-foreground ${GRID}`;
  const ROW_C = `flex flex-col gap-2 px-3.5 py-3 transition-colors hover:bg-surface-subtle/70 md:gap-0 md:p-0 ${GRID}`;
  const NAME_C = "group min-w-0 font-mono text-sm font-medium break-words focus-visible:rounded-sm";
  const SORT_C = "inline-flex items-center gap-1 hover:text-foreground focus-visible:rounded-sm";
  const DIFF_C = "inline-flex items-center rounded-md px-1 py-0.5 hover:bg-muted";
  const DIFF_D = `${DIFF_C} flex-wrap justify-end transition-colors`;
  const ACT_C = "archival-action justify-center hover:bg-card";
  const ACT_SEC = "border-border-subtle text-muted-foreground";
  const ACT_TD = "hidden py-2.5 pr-4 pl-2 text-right whitespace-nowrap md:block";
  const MORE_B = "ui-btn min-h-11 w-full sm:min-h-9 sm:w-auto";
  const MOB_SORT_C =
    "ui-between border-t border-border-subtle pt-2 text-xs text-muted-foreground md:hidden";
  const R_COL = "px-2.5 py-2.5 text-right whitespace-nowrap";
  const B_XS = { class: "ui-badge", "data-size": "xs" } as const;
  const COL_C: Record<SortCol, string> = {
    file: "px-4 py-2.5",
    debut: "hidden px-2.5 py-2.5 whitespace-nowrap lg:block",
    records: `hidden ${R_COL} lg:block`,
    hashes: R_COL,
    size: R_COL,
    diff: R_COL,
  };
  const COLS: readonly SortCol[] = ["file", "debut", "records", "hashes", "size", "diff"];
  const MOBILE_SORT: readonly SortCol[] = ["hashes", "diff", "records", "size", "debut", "file"];
  const byName = (a: FS, b: FS) => a.filename.localeCompare(b.filename);
  const tie = (a: FS, b: FS) => b.hash_count - a.hash_count || byName(a, b);
  const diffTot = (f: FS) =>
    f.diff ? f.diff.added_records + f.diff.modified_records + f.diff.removed_records : 0;
  const numCmp = (fn: (f: FS) => number) => (a: FS, b: FS, d: number) =>
    (fn(a) - fn(b)) * d || byName(a, b);
  const CMP: Record<SortCol, (a: FS, b: FS, d: number) => number> = {
    file: (a, b, d) => byName(a, b) * d,
    records: numCmp((f) => f.record_count ?? 0),
    size: numCmp((f) => f.byte_size ?? 0),
    hashes: numCmp((f) => f.hash_count),
    debut: (a, b, d) => {
      const [va, vb] = [ef.versionSortKey(a.first_seen), ef.versionSortKey(b.first_seen)];
      return va === vb ? tie(a, b) : va < 0 ? 1 : vb < 0 ? -1 : (va - vb) * d;
    },
    diff: (a, b, d) =>
      (a.diff && b.diff ? (diffTot(a) - diffTot(b)) * d : +!!b.diff - +!!a.diff) || tie(a, b),
  };

  let p: ExcelIndexPageProps = $props();
  const { fmt, num, count } = i18n;
  const { channel, locale, q: initQ } = $derived(p.state);
  const scopeKey = $derived(`${channel}:${locale}`);
  let qIn = $derived(initQ);
  let activePill = $derived.by<FilterPill>(() => (void scopeKey, "all"));
  let sortCol = $state<SortCol>("hashes");
  let sortDir = $state<"asc" | "desc">("desc");
  let showAllRows = $derived.by(() => (void scopeKey, false));
  const cm = $derived(i18n.t.common);
  const dt = $derived(i18n.t.excel.directory);
  const colLabel = (col: SortCol) => (col === "file" ? cm.table : dt.columns[col]);
  const files = $derived(p.data.files ?? []);
  const toVer = $derived(channel === "BETA" ? p.bundle.latest_beta : p.bundle.latest_rel);
  const isBetaOnly = (f: FS) => channel === "BETA" && f.in_beta && !f.in_rel;
  const isNew = (f: FS) => f.diff?.change_kind === "added" || isBetaOnly(f);
  const isChanged = (f: FS) => f.diff != null || isBetaOnly(f);
  const changedN = $derived(files.filter(isChanged).length);
  const newN = $derived(files.filter(isNew).length);
  const effPill = $derived<FilterPill>(
    !toVer || (activePill === "changed" && !changedN) || (activePill === "new" && !newN)
      ? "all"
      : activePill,
  );
  const summaryText = $derived.by(() => {
    const [total, changed] = [num(files.length), num(changedN)];
    if (!toVer) return fmt(dt.summaryNoDiff, { total, channel: i18n.t.channels[channel] });
    return channel === "BETA"
      ? fmt(dt.summaryBeta, { total, changed })
      : fmt(dt.summary, { total, changed, to: toVer });
  });
  const mkPill = (value: FilterPill, n: number, b: string, r: string, tone: "mod" | "add") =>
    toVer && n
      ? [{ value, label: channel === "BETA" ? b : fmt(r, { to: toVer }), count: num(n), tone }]
      : [];
  const fOpts = $derived<readonly UI.FilterPillOption<FilterPill>[]>([
    { value: "all", label: i18n.t.dialogue.families.all, count: num(files.length) },
    ...mkPill("changed", changedN, cm.filterBetaChanged, cm.filterChanged, "mod"),
    ...mkPill("new", newN, cm.filterBetaNew, cm.filterNew, "add"),
  ]);
  const filtered = $derived.by(() => {
    const [q, dir] = [qIn.trim(), sortDir === "asc" ? 1 : -1];
    const ok = (f: FS) =>
      (effPill !== "changed" || isChanged(f)) &&
      (effPill !== "new" || isNew(f)) &&
      (!q || ef.matchesExcelFilenameQuery(f.filename, q));
    return files.filter(ok).toSorted((a, b) => CMP[sortCol](a, b, dir));
  });
  const visible = $derived(showAllRows || qIn.trim() ? filtered : filtered.slice(0, 100));
  const nav = (ch: Channel, loc: Locale) =>
    router.get(exUrl.buildExcelIndexUrl({ channel: ch, locale: loc, q: qIn.trim() }));
  const onCh = (next: Channel) => nav(next, locale);
  const onLoc = (next: Locale) => next !== locale && nav(channel, next);
  const setSort = (col: SortCol, toggle = true) => {
    const flip = sortDir === "asc" ? "desc" : "asc";
    [sortCol, sortDir] = [col, toggle && sortCol === col ? flip : col === "file" ? "asc" : "desc"];
  };
  const navOpts = $derived({ channel, locale });
  const sz = (f: FS) => ef.formatByteSize(f.byte_size ?? 0);
  const rowCells = (f: FS) =>
    [
      [f.first_seen ?? "—", `${CELL} text-muted-foreground lg:block`],
      [num(f.record_count ?? 0), `${CELL} text-right text-foreground lg:block`],
      [num(f.hash_count), `${CELL} text-right font-medium text-foreground md:block`],
      [sz(f), `${CELL} text-right text-muted-foreground md:block`, "en"],
    ] as const;
  const rowActs = (f: FS, fh: string, dh: string) => [
    ...(f.diff != null ? [[dh, Ic.FileDiff, cm.diff, true] as const] : []),
    [fh, Ic.Table2, cm.browse, false] as const,
  ];
  const ac = (pri: boolean, mob: boolean) =>
    cn(ACT_C, pri ? "bg-surface-subtle" : ACT_SEC, mob && "min-h-9");
  const colBtn = (col: SortCol) => {
    const [lbl, act, info] = [colLabel(col), sortCol === col, col === "debut"];
    const dir = sortDir === "asc" ? dt.sortAscending : dt.sortDescending;
    return {
      type: "button" as const,
      "aria-pressed": act,
      "aria-label": act ? UI.paren(lbl, dir) : lbl,
      title: info ? dt.debutTooltip : undefined,
      onclick: () => setSort(col),
      class: cn(SORT_C, col !== "file" && !info && "justify-end"),
    };
  };
  const siC = (act: boolean) => (act ? "size-3.5 text-primary" : "size-3 text-muted-foreground/60");
  const sph = $derived(dt.searchPlaceholder);
  const sortOpts = $derived(MOBILE_SORT.map((v) => ({ value: v, label: colLabel(v) })));
  const clearAll = () => ((qIn = ""), (activePill = "all"));
  const setPill = (v: FilterPill) => (activePill = v);
  const setMobSort = (v: string) => setSort(v as SortCol, false);
  const fpA = $derived({ options: fOpts, value: effPill, onSelect: setPill });
  const msO = $derived({ id: "excel-directory-sort", size: "md" as const, value: sortCol });
  const em1 = $derived({ title: cm.emptyTitle, message: dt.emptyBody });
</script>

{#snippet diffLink(d: ExcelDiffCounts, href: string, desk: boolean)}
  <UI.AppLink {href} prefetch class={desk ? DIFF_D : DIFF_C}>
    {@render EP.diffCountRow(d)}
  </UI.AppLink>
{/snippet}
{#snippet rowActions(file: FS, fh: string, dh: string, mob: boolean)}
  <div class={cn("inline-flex items-center gap-1.5 text-xs", !mob && "justify-end")}>
    {#each rowActs(file, fh, dh) as [href, Icon, label, pri] (label)}
      {const lbl = $derived(`${label} — ${file.filename}`)}
      {const tip = $derived(mob ? undefined : lbl)}
      <UI.AppLink {href} prefetch aria-label={lbl} title={tip} class={ac(pri, mob)}>
        <Icon class="size-3.5 shrink-0" />{label}
      </UI.AppLink>
    {/each}
  </div>
{/snippet}
{#snippet toolbar()}
  <div class="ui-panel">
    <div class="flex flex-col gap-2.5 lg:flex-row lg:items-center">
      <search class="min-w-0 flex-1">
        <UI.SearchInput bind:value={qIn} ariaLabel={sph} placeholder={sph} class="w-full" />
      </search>
      <UI.FilterPillBar {...fpA} ariaLabel={cm.filters} class="shrink-0" />
    </div>
    <div class={MOB_SORT_C}>
      <label for="excel-directory-sort" class="ui-kicker">{cm.sortLabel}</label>
      {@render UI.selectField({ ...msO, options: sortOpts, onchange: setMobSort })}
    </div>
  </div>
{/snippet}
{#snippet sortHdr()}
  <div class={HDR_C}>
    {#each COLS as col (col)}
      {const act = $derived(sortCol === col)}
      {const SI = $derived(act ? (sortDir === "asc" ? Ic.ArrowUp : Ic.ArrowDown) : ArrowUpDown)}
      <div class={COL_C[col]}>
        <button {...colBtn(col)}>
          {colLabel(col)}{#if col === "debut"}<Ic.Info
              class="size-3 text-muted-foreground/70"
            />{/if}
          <SI class={siC(act)} />
        </button>
      </div>
    {/each}
    <div class="py-2.5 pr-4 pl-2 text-right whitespace-nowrap">{cm.actions}</div>
  </div>
{/snippet}
{#snippet fileRow(file: FS, idx: number)}
  {const fh = $derived(exUrl.buildExcelFileUrl(file.filename, navOpts))}
  {const dh = $derived(exUrl.buildExcelDiffUrl(file.filename, navOpts))}
  {const fresh = $derived(isNew(file))}
  <li class={cn(ROW_C, idx >= 25 && "deferred-excel-row")}>
    <div class="min-w-0 md:px-4 md:py-2.5">
      <div class="ui-row-sm min-w-0">
        <UI.AppLink href={fh} prefetch class={NAME_C}>
          {@render EP.splitName(file.filename, true)}
        </UI.AppLink>
        {#if fresh || file.diff != null}
          <span {...B_XS} data-tone={fresh ? "add" : "mod"}>
            {fresh ? cm.newBadge : cm.modified}
          </span>
        {/if}
      </div>
    </div>
    {#each rowCells(file) as [val, cls, lang], c (c)}
      <div {lang} class={cls}>{val}</div>
    {/each}
    <div class={DIFF_TD}>
      {#if file.diff != null}
        {@render diffLink(file.diff, dh, true)}
      {:else}
        <span class="text-muted-foreground">—</span>
      {/if}
    </div>
    <div class={ACT_TD}>{@render rowActions(file, fh, dh, false)}</div>
    <div class="ui-between md:hidden">
      <div class="ui-meta flex flex-wrap items-center gap-x-2.5 gap-y-1">
        <span>{num(file.hash_count)} {dt.columns.hashes}</span>
        <span lang="en">{sz(file)}</span>
        {#if file.diff != null}{@render diffLink(file.diff, dh, false)}{/if}
      </div>
      {@render rowActions(file, fh, dh, true)}
    </div>
  </li>
{/snippet}

<svelte:head><title>{cm.excelTables} — {i18n.t.siteName}</title></svelte:head>
<AppShell bundle={p.bundle} {...navOpts} activeNav="excel" onChannelSwitch={onCh}>
  <div class="ui-stack">
    <div class="ui-between min-h-8.5 gap-3">
      <div class="flex flex-wrap items-baseline gap-x-2.5 gap-y-0.5">
        <h1 id="excel-directory-heading" class="ui-h1">{cm.excelTables}</h1>
        <p class="text-xs text-muted-foreground">{summaryText}</p>
      </div>
      {@render UI.localeSwitcher(locale, onLoc, p.supported_locales)}
    </div>
    {@render toolbar()}
    {#if !filtered.length}
      {@render UI.emptyState({ ...em1, actionLabel: cm.clearFilters, onAction: clearAll })}
    {:else}
      <div role="region" aria-labelledby="excel-directory-heading" class="archival-card">
        {@render sortHdr()}
        <ul class="divide-y divide-border-subtle">
          {#each visible as file, idx (file.filename)}{@render fileRow(file, idx)}{/each}
        </ul>
      </div>
      {#if filtered.length > visible.length}
        <div class="flex justify-center pt-1">
          <button type="button" data-size="sm" class={MORE_B} onclick={() => (showAllRows = true)}>
            {count(dt.showMore, filtered.length - visible.length)}
          </button>
        </div>
      {/if}
    {/if}
  </div>
</AppShell>
