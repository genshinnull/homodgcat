<script lang="ts" module>
  import Crosshair from "@lucide/svelte/icons/crosshair";

  import * as UI from "@/components/shared";
  import * as Ic from "@/components/shared/icons.ts";
  import type * as T from "@/generated/types";
  import { splitExcelFilename } from "@/lib/excel-format.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  type MetaF =
    | "first_seen"
    | "first_seen_seq"
    | "version_spans"
    | "span_ranges"
    | "total_lines"
    | "record_count"
    | "hash_count"
    | "byte_size"
    | "diff";
  export type ExcelPageMeta = Partial<
    Pick<T.ExcelFileMeta, MetaF> & Pick<T.ExcelRecordsResponse, "total_records">
  >;
  type DiffObj = Partial<T.ExcelDiffCounts & T.ExcelFieldDiffSummary>;
  type RecId = string | number | null | undefined;
  type StrFn = (v: string) => void;
  type SubFn = (e: SubmitEvent) => void;
  type Fn = () => void;
  const JUMP_A = {
    type: "text",
    class: "ui-input min-w-0 flex-1 bg-transparent sm:w-40 sm:flex-none dark:bg-input/30",
  } as const;
  const CLR_SM = {
    type: "button",
    "data-variant": "outline",
    class: "ui-icon-btn size-8 rounded-lg",
  } as const;
  const REC_WRAP = "inline-flex min-w-0 flex-wrap items-baseline gap-1 font-mono text-sm";
  const FORM_ROW = "flex items-center gap-1.5";
  const onVal = (fn: StrFn) => (e: Event & { currentTarget: HTMLInputElement }) =>
    fn(e.currentTarget.value);
  const siA = (ph: string) => ({ ariaLabel: ph, placeholder: ph, class: "min-w-0 flex-1" });
  const jLbl = () => i18n.t.excel.file.jumpLabel;
  export const diffCounts = (a: number, m: number, d: number, modFirst = false) => {
    const A = ["+", a, "text-diff-add-foreground"] as const;
    const M = ["~", m, "text-diff-mod-foreground"] as const;
    const D = ["-", d, "text-diff-del-foreground"] as const;
    return modFirst ? ([M, A, D] as const) : ([A, M, D] as const);
  };
  const fromDiff = (c: DiffObj, modFirst = false) =>
    diffCounts(
      c.added_records ?? c.added ?? 0,
      c.modified_records ?? c.modified ?? 0,
      c.removed_records ?? c.removed ?? 0,
      modFirst,
    );
  const clrA = (onclick: Fn, sm: boolean) => {
    const t = i18n.t.common.clearFilters;
    return sm
      ? { ...CLR_SM, onclick, "aria-label": t, title: t }
      : { type: "button" as const, onclick, "aria-label": t, title: t, class: "ui-btn" };
  };
  export { diffCountRow, excelFilterForm, jumpBar, recordHeading, splitName };
</script>

<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import { onDestroy, tick, type Snippet } from "svelte";

  import AppShell from "@/components/AppShell.svelte";
  import AutocompleteInput from "@/components/search/AutocompleteInput.svelte";
  import * as BT from "@/components/search/BilingualText.svelte";
  import { formatByteSize, hasNonTrivialVersionSpans } from "@/lib/excel-format.ts";
  import * as exUrl from "@/lib/excel-url.ts";
  import * as S from "@/lib/search-url.ts";
  import { ClipboardCopy } from "@/lib/ui.svelte.ts";

  type KeyHistoryDrawerComp = typeof import("@/components/search/KeyHistoryDrawer.svelte").default;
  const TITLE_C =
    "min-w-0 flex-1 font-mono text-lg leading-snug font-semibold tracking-tight break-words sm:flex-none sm:text-xl";
  const DEBUT_C = "archival-code rounded-md px-2 py-0.5 text-xs text-foreground";
  const SEARCH_C =
    "ui-btn gap-1 hover:border-primary/50 hover:bg-surface-subtle hover:text-primary";
  const AC_S = { id: "excel-file-switcher", value: "", optionLang: "en" } as const;

  let p: {
    page: Pick<T.ExcelFilePageProps, "bundle" | "versions" | "supported_locales" | "filename"> & {
      readonly state: Pick<T.ExcelFileQueryState, "channel" | "locale" | "secondary_locale">;
    };
    activeTab: "records" | "json" | "diff";
    meta: ExcelPageMeta | null;
    diffCounts?: T.ExcelDiffCounts | null;
    diffToVersion?: string | null;
    highlightLine?: number | null;
    recordsLimit?: number;
    searchQuery?: string;
    stacked?: boolean;
    onChannelSwitch: (nextChannel: S.Channel) => void;
    onLocaleSwitch: (nextLocale: S.Locale) => void;
    onSecondaryToggle: () => void;
    secondaryLoading?: boolean;
    children: Snippet<[openHistory: (textKey: string) => void, historyOpen: boolean]>;
  } = $props();
  const cb = new ClipboardCopy();
  onDestroy(cb.dispose);
  const { fmt, count } = i18n;
  const { bundle, filename, versions, supported_locales: locales, state: st } = $derived(p.page);
  const { channel, locale, secondary_locale: secLoc } = $derived(st);
  let hist = $derived.by<UI.HistoryTarget | null>(() => (void filename, null));
  let switcherOpen = $derived.by(() => (void filename, false));
  let DrawerComp = $state.raw<KeyHistoryDrawerComp | null>(null);
  let drawerReq: Promise<void> | null = null;
  const loadDrawer = () => {
    if (DrawerComp || drawerReq) return;
    drawerReq = import("@/components/search/KeyHistoryDrawer.svelte")
      .then((m) => {
        DrawerComp = m.default;
      })
      .catch(() => {
        drawerReq = null;
      });
  };
  const cm = $derived(i18n.t.common);
  const f = $derived(i18n.t.excel.file);
  const base = $derived({ channel, locale, secondaryLocale: secLoc });
  const diff = $derived(p.diffCounts !== undefined ? p.diffCounts : (p.meta?.diff ?? null));
  const toVer = $derived(
    p.diffToVersion ?? (channel === "BETA" ? bundle.latest_beta : bundle.latest_rel),
  );
  const hasComplexSpans = $derived(
    hasNonTrivialVersionSpans(
      p.meta?.first_seen,
      p.meta?.version_spans,
      p.meta?.span_ranges,
      toVer,
    ),
  );
  const debutTitle = $derived(
    hasComplexSpans && p.meta?.version_spans
      ? `${fmt(i18n.t.excel.directory.spansTooltip, { spans: p.meta.version_spans })} · ${i18n.t.excel.directory.debutTooltip}`
      : i18n.t.excel.directory.debutTooltip,
  );
  const hl = $derived(p.highlightLine ?? null);
  const fileUrl = (view: "records" | "json", line?: number | null, limit?: number) =>
    exUrl.buildExcelFileUrl(filename, { ...base, view, line, limit });
  const metaItems = $derived([
    [count(f.metaRecords, p.meta?.total_records ?? p.meta?.record_count ?? 0)],
    [count(f.metaHashes, p.meta?.hash_count ?? 0)],
    [count(f.metaLines, p.meta?.total_lines ?? 0)],
    ...((p.meta?.byte_size ?? 0) > 0 ? [[formatByteSize(p.meta!.byte_size!), "en"] as const] : []),
  ]);
  const recHref = $derived(fileUrl("records", p.activeTab === "json" ? hl : null, p.recordsLimit));
  const tabs = $derived([
    ["records", recHref, f.tabRecords, f.tabRecords, Ic.LayoutList, undefined] as const,
    ["json", fileUrl("json", hl), f.tabJson, "JSON", Ic.Braces, "en"] as const,
    ...(diff !== null || p.activeTab === "diff"
      ? [
          [
            "diff",
            exUrl.buildExcelDiffUrl(filename, base),
            f.tabDiff,
            cm.diff,
            Ic.FileDiff,
            undefined,
          ] as const,
        ]
      : []),
  ]);
  const searchHref = $derived.by(() => {
    const q = (p.searchQuery ?? "").trim();
    const s = S.createDefaultSearchState({
      ...base,
      secondary_locale: secLoc,
      excel_filename: filename,
      q,
    });
    return S.buildTextSearchUrl(s);
  });
  const openH = (textKey: string) => {
    loadDrawer();
    hist = { textKey, textSource: "TextMap", ...base };
  };
  const closeH = () => (hist = null);
  const toggleSwitcher = () => {
    switcherOpen = !switcherOpen;
    if (switcherOpen && typeof document !== "undefined")
      void tick().then(() => document.getElementById(AC_S.id)?.focus());
  };
  const fetchTables = (q: string, sig: AbortSignal) => {
    const qP = { q, channel: channel !== "REL" ? channel : undefined, limit: 12 };
    const u = S.buildHelperUrl("/_internal/autocomplete/excel-files", qP, bundle.short_sha);
    return UI.fetchJson<T.ExcelFileAutocompleteResponse>(u, sig).then((d) => d.items ?? []);
  };
  const selectTable = (picked: string) => {
    switcherOpen = false;
    if (picked === filename) return;
    const view = p.activeTab === "json" ? ("json" as const) : undefined;
    const url =
      p.activeTab === "diff"
        ? exUrl.buildExcelDiffUrl(picked, base)
        : exUrl.buildExcelFileUrl(picked, { ...base, view });
    router.get(url);
  };
  const pageTitle = $derived(
    `${p.activeTab === "diff" ? `${filename} ${f.tabDiff}` : filename} — ${i18n.t.nav.excel} — ${i18n.t.siteName}`,
  );
  const crumbs = $derived([
    { label: i18n.t.nav.excel, href: exUrl.buildExcelIndexUrl({ channel, locale }) },
    { label: filename, lang: "en", mono: true },
  ]);
  const nameCopy = $derived(
    BT.copyProps(cb, "name", filename, f.copyTableName, { size: "md", ms: 1600, class: "mt-0.5" }),
  );
  const acL = $derived({ label: f.switcherLabel, placeholder: f.switcherPlaceholder });
  const sha = $derived(bundle.short_sha);
  const actA = (act: boolean) => ({
    "aria-current": act ? ("page" as const) : undefined,
    "data-active": act ? "" : undefined,
  });
  const tabC = (id: string) =>
    cn(
      "ui-tab px-2 py-1.5 text-[0.8125rem] sm:px-3 sm:py-2 sm:text-sm",
      id === "diff" && "gap-1.5 sm:gap-2",
    );
</script>

{#snippet splitName(fn: string, hov = false)}
  <span lang="en" class={cn("text-foreground", hov && "group-hover:text-primary")}>
    {@render UI.camelWbr(splitExcelFilename(fn)[0])}
  </span>{#if splitExcelFilename(fn)[1]}
    <wbr /><span lang="en" class="font-normal text-muted-foreground">
      {@render UI.camelWbr(splitExcelFilename(fn)[1])}
    </span>
  {/if}
{/snippet}
{#snippet diffCountRow(c: DiffObj, cls = "text-xs", fmtN = true, modFirst = false)}
  {#if fromDiff(c, modFirst).some(([, n]) => n > 0)}
    <span class={cn("inline-flex items-center gap-1 font-mono tabular-nums", cls)}>
      {#each fromDiff(c, modFirst) as [pfx, n, t] (pfx)}
        {#if n > 0}<span class={t}>{pfx}{fmtN ? i18n.num(n) : n}</span>{/if}
      {/each}
    </span>
  {/if}
{/snippet}
{#snippet recordHeading(id: RecId, field: string, idx: number, showIdx = false)}
  {#if id != null}
    <span class={REC_WRAP}>
      <span lang="en" class="shrink-0 text-xs text-muted-foreground">
        {field}{i18n.lang === "zh-Hans" ? "：" : ":"}
      </span>
      <span lang="en" class="font-semibold break-all text-foreground">{id}</span>
    </span>
    {#if showIdx}<span lang="en" class="ui-meta">#{i18n.num(idx)}</span>{/if}
  {:else}
    <span class="font-mono text-sm font-semibold text-foreground">
      {i18n.fmt(i18n.t.excel.file.recordFallbackTitle, { index: i18n.num(idx) })}
    </span>
  {/if}
{/snippet}
{#snippet jumpBar(
  value: string,
  ph: string,
  onIn: StrFn,
  onsubmit: SubFn,
  disabled = false,
  inputId?: string,
)}
  <form {onsubmit} class="flex min-w-0 flex-1 items-center gap-1.5 sm:flex-none sm:shrink-0">
    <input
      id={inputId}
      {...JUMP_A}
      {value}
      oninput={onVal(onIn)}
      aria-label={jLbl()}
      placeholder={ph}
    />
    <button type="submit" {disabled} class="ui-btn">
      <Crosshair class="size-3.5" />{i18n.t.common.jump}
    </button>
  </form>
{/snippet}
{#snippet excelFilterForm(v: string, set: StrFn, ph: string, sub: Fn, clr: Fn | null, sm = false)}
  <search class={sm ? "w-full lg:w-80" : "min-w-0 flex-1"}>
    <form onsubmit={(e) => (e.preventDefault(), sub())} class={FORM_ROW}>
      <UI.SearchInput {...siA(ph)} value={v} oninput={onVal(set)} onclear={() => set("")} />
      <div class="flex shrink-0 items-center gap-1.5">
        <button type="submit" data-variant="primary" class="ui-btn">
          <Ic.Search class="size-3.5" />{i18n.t.excel.file.filterSubmit}
        </button>
        {#if clr}
          <button {...clrA(clr, sm)}>
            <Ic.X class="size-3.5" />{#if !sm}
              <span class="hidden sm:inline">
                {i18n.t.excel.file.filterClear}
              </span>
            {/if}
          </button>
        {/if}
      </div>
    </form>
  </search>
{/snippet}

<svelte:head>
  <title>{pageTitle}</title>
</svelte:head>
<AppShell {bundle} {channel} {locale} activeNav="excel" onChannelSwitch={p.onChannelSwitch}>
  <div class="flex flex-col gap-3 sm:gap-4">
    <header class="flex flex-col gap-2.5 border-b border-border sm:gap-4">
      <div class="flex min-w-0 flex-col gap-2 sm:flex-row sm:items-end sm:justify-between sm:gap-3">
        <div class="flex min-w-0 items-start justify-between gap-2">
          {@render UI.breadcrumbs(crumbs)}
          <button
            type="button"
            aria-expanded={switcherOpen}
            aria-controls="excel-file-switcher-panel"
            onclick={toggleSwitcher}
            data-size="sm"
            data-variant={switcherOpen ? "accent" : "subtle"}
            class="ui-btn shrink-0 sm:hidden"
          >
            <Ic.ArrowUpDown class="size-3.5" />{f.switchTable}
          </button>
        </div>
        <div
          id="excel-file-switcher-panel"
          class={cn("w-full sm:block sm:w-72", !switcherOpen && "hidden")}
        >
          {#key filename}
            <AutocompleteInput {...AC_S} {...acL} fetchItems={fetchTables} onSelect={selectTable} />
          {/key}
        </div>
      </div>
      <div class="flex flex-col gap-2.5 sm:gap-3 lg:flex-row lg:items-start lg:justify-between">
        <div class="flex min-w-0 flex-col gap-1 sm:gap-1.5">
          <div class="flex min-w-0 flex-nowrap items-start gap-2">
            <h1 lang="en" class={TITLE_C}>{@render splitName(filename)}</h1>
            {@render UI.copyBtn(nameCopy)}
          </div>
          <div class="ui-meta ui-row gap-y-1 font-sans">
            {#if diff?.change_kind === "added"}
              {@render UI.statusBadge("new", { size: "md", version: toVer })}
            {/if}
            {#if p.meta?.first_seen}
              <span
                title={debutTitle}
                class={cn(DEBUT_C, hasComplexSpans && "cursor-help border-dashed")}
              >
                {fmt(f.metaDebut, { version: p.meta.first_seen })}
              </span>
            {/if}
            {#each metaItems as [text, lang], i (i)}
              {#if i > 0}<span aria-hidden="true">·</span>{/if}<span
                {lang}
                class="font-mono tabular-nums"
              >
                {text}
              </span>
            {/each}
          </div>
        </div>
        <div class="ui-row shrink-0 gap-1.5 sm:gap-2">
          {@render UI.localeSwitcher(locale, p.onLocaleSwitch, locales, {
            secondary: {
              active: secLoc !== null,
              onToggle: p.onSecondaryToggle,
              loading: p.secondaryLoading,
            },
          })}
          <UI.AppLink href={searchHref} prefetch class={SEARCH_C}>
            <Ic.Search class="size-3.5" />{f.searchInTextSlice}<Ic.ArrowUpRight
              class="size-3.5 text-muted-foreground"
            />
          </UI.AppLink>
        </div>
      </div>
      <nav
        {@attach UI.tabBarScroll}
        aria-label={i18n.t.common.viewsAria}
        class="ui-tab-bar border-b-0"
      >
        {#each tabs as [id, href, label, shortLabel, Icon, shortLang] (id)}
          <UI.AppLink
            {href}
            prefetch
            title={shortLabel !== label ? label : undefined}
            {...actA(p.activeTab === id)}
            class={tabC(id)}
          >
            <Icon class="hidden size-4 sm:inline-block" />{#if shortLabel !== label}
              <span lang={shortLang} class="sm:hidden">
                {shortLabel}
              </span><span class="hidden sm:inline">
                {label}
              </span>
            {:else}
              {label}
            {/if}{#if id === "diff" && diff}
              {@render diffCountRow(diff, "text-[11px] sm:text-xs")}
            {/if}
          </UI.AppLink>
        {/each}
      </nav>
    </header>
    {@render p.children(openH, hist !== null)}
  </div>
  {#if DrawerComp}
    <DrawerComp target={hist} {versions} shortSha={sha} stacked={!!p.stacked} onClose={closeH} />
  {/if}
</AppShell>
