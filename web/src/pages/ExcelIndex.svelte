<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import { onDestroy } from "svelte";
  import type { Attachment } from "svelte/attachments";

  import AppShell from "@/components/AppShell.svelte";
  import * as EP from "@/components/excel/ExcelPageLayout.svelte";
  import * as UI from "@/components/shared";
  import * as Ic from "@/components/shared/icons.ts";
  import type { ExcelDiffCounts, ExcelFileSummary, ExcelIndexPageProps } from "@/generated/types";
  import * as ef from "@/lib/excel-format.ts";
  import * as exUrl from "@/lib/excel-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";
  import { ChunkedListController, DebouncedValue } from "@/lib/ui.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  type FilterPill = "all" | "changed" | "new";
  type SortCol = "file" | "debut" | "records" | "hashes" | "size" | "diff";
  type FS = ExcelFileSummary;
  const GRID =
    "md:grid md:grid-cols-[minmax(0,1fr)_7.25rem_5.25rem_8.75rem_11rem] md:items-center lg:grid-cols-[minmax(0,1fr)_6.75rem_5.75rem_7.25rem_5.25rem_8.75rem_11rem]";
  const HDR_C = `hidden border-b border-border bg-surface-subtle text-xs font-medium text-muted-foreground ${GRID}`;
  const ROW_C = `flex flex-col gap-2 px-3.5 py-3 transition-colors hover:bg-surface-subtle/70 md:gap-0 md:p-0 ${GRID}`;
  const NAME_C = "group min-w-0 font-mono text-sm font-medium break-words focus-visible:rounded-sm";
  const SORT_C = "inline-flex items-center gap-1 hover:text-foreground focus-visible:rounded-sm";
  const DIFF_C =
    "inline-flex items-center rounded-md px-1 py-0.5 transition-colors hover:bg-muted md:flex-wrap md:justify-end";
  const ACT_C = "archival-action justify-center hover:bg-card";
  const ACT_SEC = "border-border-subtle text-muted-foreground";
  const MET_LG =
    "inline-flex items-baseline gap-1 font-mono text-xs tabular-nums md:hidden lg:block lg:px-2.5 lg:py-2.5";
  const MET_MD =
    "inline-flex items-baseline gap-1 font-mono text-xs tabular-nums md:block md:px-2.5 md:py-2.5 md:text-right";
  const DIFF_TD =
    "font-mono text-xs whitespace-nowrap tabular-nums md:block md:px-2.5 md:py-2.5 md:text-right";
  const ACT_TD =
    "ml-auto inline-flex items-center justify-end gap-1.5 text-xs md:ml-0 md:py-2.5 md:pr-4 md:pl-2 md:whitespace-nowrap";
  const MOB_SORT_C =
    "ui-between border-t border-border-subtle pt-2 text-xs text-muted-foreground md:hidden";
  const R_COL = "px-2.5 py-2.5 text-right whitespace-nowrap";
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
      const [va, vb] = [a.first_seen_seq ?? null, b.first_seen_seq ?? null];
      return va === vb ? tie(a, b) : va === null ? 1 : vb === null ? -1 : (va - vb) * d;
    },
    diff: (a, b, d) =>
      (a.diff && b.diff ? (diffTot(a) - diffTot(b)) * d : +!!b.diff - +!!a.diff) || tie(a, b),
  };

  let p: ExcelIndexPageProps = $props();
  const { fmt, num } = i18n;
  const { channel, locale, q: initQ } = $derived(p.state);
  const scopeKey = $derived(`${channel}:${locale}`);
  let qIn = $derived(initQ);
  const debouncedQ = new DebouncedValue("", 135);
  const chunked = new ChunkedListController(80, 80);
  let syncedInitQ = $state<string | undefined>(undefined);
  const syncInitQ: Attachment = () => {
    const q = initQ;
    if (q !== syncedInitQ) {
      syncedInitQ = q;
      debouncedQ.flush(q);
    }
  };
  onDestroy(() => (debouncedQ.dispose(), chunked.dispose()));
  const activeQ = $derived(syncedInitQ === initQ ? debouncedQ.value : initQ);
  let activePill = $derived.by<FilterPill>(() => (void scopeKey, "all"));
  let sortCol = $state<SortCol>("hashes");
  let sortDir = $state<"asc" | "desc">("desc");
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
    const [q, dir] = [activeQ.trim(), sortDir === "asc" ? 1 : -1];
    const ok = (f: FS) =>
      (effPill !== "changed" || isChanged(f)) &&
      (effPill !== "new" || isNew(f)) &&
      (!q || ef.matchesExcelFilenameQuery(f.filename, q));
    return files.filter(ok).toSorted((a, b) => CMP[sortCol](a, b, dir));
  });
  const listResetKey = $derived(`${scopeKey}|${effPill}|${activeQ.trim()}|${sortCol}|${sortDir}`);
  const attachChunked = chunked.attach(
    () => filtered.length,
    () => listResetKey,
  );
  const visible = $derived(chunked.slice(filtered));
  const nav = (ch: Channel, loc: Locale) =>
    router.get(exUrl.buildExcelIndexUrl({ channel: ch, locale: loc, q: qIn.trim() }));
  const onCh = (next: Channel) => nav(next, locale);
  const onLoc = (next: Locale) => next !== locale && nav(channel, next);
  const setSort = (col: SortCol, toggle = true) => {
    const flip = sortDir === "asc" ? "desc" : "asc";
    [sortCol, sortDir] = [col, toggle && sortCol === col ? flip : col === "file" ? "asc" : "desc"];
  };
  const toggleSortDir = () => (sortDir = sortDir === "asc" ? "desc" : "asc");
  const navOpts = $derived({ channel, locale });
  const sz = (f: FS) => ef.formatByteSize(f.byte_size ?? 0);
  const rowActs = (f: FS, fh: string, dh: string) => [
    ...(f.diff != null ? [[dh, Ic.FileDiff, cm.diff, true] as const] : []),
    [fh, Ic.Table2, cm.browse, false] as const,
  ];
  const ac = (pri: boolean) => cn(ACT_C, pri ? "bg-surface-subtle" : ACT_SEC);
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
  const onQInput = (e: Event & { currentTarget: HTMLInputElement }) => {
    qIn = e.currentTarget.value;
    debouncedQ.set(qIn);
  };
  const onQClear = () => {
    qIn = "";
    debouncedQ.flush("");
  };
  const clearAll = () => ((qIn = ""), debouncedQ.flush(""), (activePill = "all"));
  const setPill = (v: FilterPill) => (activePill = v);
  const setMobSort = (v: string) => setSort(v as SortCol, false);
  const fpA = $derived({ options: fOpts, value: effPill, onSelect: setPill });
  const msO = $derived({ id: "excel-directory-sort", value: sortCol });
  const em1 = $derived({ title: cm.emptyTitle, message: dt.emptyBody });
  const mobDirLbl = $derived(sortDir === "asc" ? cm.sortDesc : cm.sortAsc);
  const mobDirTxt = $derived(sortDir === "asc" ? dt.sortAscending : dt.sortDescending);
</script>

{#snippet diffLink(d: ExcelDiffCounts, href: string)}
  <UI.AppLink {href} prefetch class={DIFF_C}>
    {@render EP.diffCountRow(d)}
  </UI.AppLink>
{/snippet}
{#snippet rowActions(file: FS, fh: string, dh: string)}
  <div class={ACT_TD}>
    {#each rowActs(file, fh, dh) as [href, Icon, label, pri] (label)}
      {const lbl = $derived(`${label} — ${file.filename}`)}
      <UI.AppLink {href} prefetch aria-label={lbl} title={lbl} class={ac(pri)}>
        <Icon class="size-3.5 shrink-0" />{label}
      </UI.AppLink>
    {/each}
  </div>
{/snippet}
{#snippet toolbar()}
  <div class="ui-panel">
    <div class="flex flex-col gap-2.5 lg:flex-row lg:items-center">
      <search class="min-w-0 flex-1">
        <UI.SearchInput
          value={qIn}
          oninput={onQInput}
          onclear={onQClear}
          ariaLabel={sph}
          placeholder={sph}
          class="w-full"
        />
      </search>
      <UI.FilterPillBar {...fpA} ariaLabel={cm.filters} class="shrink-0" />
    </div>
    <div class={MOB_SORT_C}>
      <label for="excel-directory-sort" class="ui-kicker">{cm.sortLabel}</label>
      <div class="flex items-center gap-1.5">
        {@render UI.selectField({ ...msO, options: sortOpts, onchange: setMobSort })}
        <button
          type="button"
          onclick={toggleSortDir}
          aria-label={mobDirLbl}
          title={mobDirLbl}
          class="ui-btn border-control-border px-2.5"
        >
          <Ic.ArrowUpDown class="size-3.5 shrink-0 text-primary" /><span>{mobDirTxt}</span>
        </button>
      </div>
    </div>
  </div>
{/snippet}
{#snippet sortHdr()}
  <div class={HDR_C}>
    {#each COLS as col (col)}
      {const act = $derived(sortCol === col)}
      {const SI = $derived(act ? (sortDir === "asc" ? Ic.ArrowUp : Ic.ArrowDown) : Ic.ArrowUpDown)}
      <div class={COL_C[col]}>
        <button {...colBtn(col)}>
          {colLabel(col)}{#if col === "debut"}
            <Ic.Info class="size-3 text-muted-foreground/70" />
          {/if}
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
  {const complexSpans = $derived(
    ef.hasNonTrivialVersionSpans(file.first_seen, file.version_spans, file.span_ranges, toVer),
  )}
  {const debutTitle = $derived(
    complexSpans && file.version_spans
      ? fmt(dt.spansTooltip, { spans: file.version_spans })
      : undefined,
  )}
  <li class={cn(ROW_C, idx >= 16 && "deferred-excel-row")}>
    <div class="min-w-0 md:px-4 md:py-2.5">
      <div class="ui-row-sm min-w-0">
        <UI.AppLink href={fh} prefetch class={NAME_C}>
          {@render EP.splitName(file.filename, true)}
        </UI.AppLink>
        {#if fresh}{@render UI.statusBadge("new")}{/if}
      </div>
    </div>
    <div class="ui-meta flex flex-wrap items-center gap-x-3 gap-y-1 md:contents">
      <div
        title={debutTitle}
        class={cn(
          MET_LG,
          sortCol === "debut" ? "font-medium text-foreground" : "text-muted-foreground",
        )}
      >
        <span class="font-sans text-muted-foreground/80 md:hidden">{dt.columns.debut}</span>
        <span
          class={cn(
            complexSpans && "cursor-help border-b border-dotted border-muted-foreground/60",
          )}
        >
          {file.first_seen ?? "—"}
        </span>
      </div>
      <div
        class={cn(
          MET_LG,
          "lg:text-right",
          sortCol === "records" ? "font-medium text-foreground" : "text-foreground",
        )}
      >
        <span>{num(file.record_count ?? 0)}</span>
        <span class="font-sans text-muted-foreground/80 md:hidden">{dt.columns.records}</span>
      </div>
      <div class={cn(MET_MD, "font-medium text-foreground")}>
        <span>{num(file.hash_count)}</span>
        <span class="font-sans font-normal text-muted-foreground/80 md:hidden">
          {dt.columns.hashes}
        </span>
      </div>
      <div
        lang="en"
        class={cn(
          MET_MD,
          sortCol === "size" ? "font-medium text-foreground" : "text-muted-foreground",
        )}
      >
        {sz(file)}
      </div>
    </div>
    <div class="flex flex-wrap items-center justify-between gap-2 md:contents">
      <div class={DIFF_TD}>
        {#if file.diff != null}
          {@render diffLink(file.diff, dh)}
        {:else}
          <span class="hidden text-muted-foreground md:inline">—</span>
        {/if}
      </div>
      {@render rowActions(file, fh, dh)}
    </div>
  </li>
{/snippet}

<svelte:head>
  <title>{cm.excelTables} — {i18n.t.siteName}</title>
</svelte:head>
<AppShell bundle={p.bundle} {...navOpts} activeNav="excel" onChannelSwitch={onCh}>
  <div {@attach syncInitQ} {@attach attachChunked} class="ui-stack">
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
    {/if}
  </div>
</AppShell>
