<script lang="ts" module>
  import type { Component } from "svelte";

  import * as Ic from "@/components/shared/icons.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Channel, Locale, TextSource } from "@/lib/search-url.ts";
  import type { ClipboardCopy } from "@/lib/ui.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  export type IconComp = Component<{ class?: string; "aria-hidden"?: "true" | boolean }>;
  type Fn = () => void;
  export interface HistoryTarget {
    readonly textKey: string;
    readonly textSource: TextSource;
    readonly locale: Locale;
    readonly secondaryLocale: Locale | null;
    readonly channel: Channel;
  }
  export async function fetchJson<R>(url: string, signal: AbortSignal): Promise<R> {
    const r = await fetch(url, { headers: { Accept: "application/json" }, signal });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    return (await r.json()) as R;
  }
  const B_MD = { class: "ui-badge", "data-size": "md" } as const;
  const B_MONO = { class: "ui-badge font-mono", "data-size": "md" } as const;
  const GHOST_B = { type: "button", "data-variant": "ghost" } as const;
  const GHOST_S = { type: "submit", "data-variant": "ghost" } as const;
  const ibA = (l: string, cls: string, size?: "md") => ({
    ...GHOST_B,
    "aria-label": l,
    title: l,
    "data-size": size,
    class: cn("ui-icon-btn", cls),
  });
  export {
    changeBadge,
    channelBadge,
    copyLive,
    drawerCloseBtn,
    firstSeenBadge,
    historyBtn,
    iconBtn,
    sourceBadges,
  };
</script>

<script lang="ts">
  import { onDestroy } from "svelte";
  import type { Attachment } from "svelte/attachments";

  import AnnotatedText from "@/components/search/AnnotatedText.svelte";
  import BilingualText, * as BT from "@/components/search/BilingualText.svelte";
  import DiffView, { computeRubyDiff } from "@/components/search/DiffView.svelte";
  import * as UI from "@/components/shared";
  import type * as T from "@/generated/types";
  import {
    buildHistoryTimelineBands as buildBands,
    type AlignedHistoryBand as AlignedBand,
    type StaggeredHistoryBand as StaggeredBand,
  } from "@/lib/history-timeline.ts";
  import { buildHelperUrl } from "@/lib/search-url.ts";
  import { AsyncResource, ClipboardCopy as Clip } from "@/lib/ui.svelte.ts";

  type Entry = T.KeyHistoryEntry;
  const DEBUT_C =
    "ui-chip rounded-md border-primary/30 bg-accent/50 font-mono text-xs font-semibold text-accent-foreground";
  const TIME_C = "inline-flex items-center gap-1 font-mono text-xs";
  const LOAD_C = "flex items-center gap-2 py-8 text-sm text-muted-foreground";
  const BAND_EX = "ui-panel-subtle flex flex-col gap-2.5 p-4";
  const BAND_SP = "ui-panel-subtle hidden p-4 md:flex md:flex-col md:gap-2.5";
  const STAG_G = "hidden md:grid md:grid-cols-2 md:items-start md:gap-3";
  const resolveDiff = (e: Entry, prev: Entry | null) => {
    const raw = e.diff_from_prev ?? [];
    const ruby =
      prev !== null && computeRubyDiff(prev.rubies, e.rubies, prev.text, e.text, raw).length > 0;
    const eq = ruby ? e.text.split("\n").map((text) => ({ kind: "equal" as const, text })) : [];
    return { hasDiff: raw.some((b) => b.kind !== "equal") || ruby, blocks: raw.length ? raw : eq };
  };

  let p: {
    target: HistoryTarget | null;
    versions: readonly T.VersionOption[];
    shortSha: string;
    stacked?: boolean;
    onClose: () => void;
  } = $props();
  const history = new AsyncResource<T.KeyHistoryResponse>();
  const cb = new Clip();
  onDestroy(() => (history.dispose(), cb.dispose()));
  const { fmt } = i18n;
  const cm = $derived(i18n.t.common);
  const d = $derived(i18n.t.search.historyDrawer);
  const tgt = $derived(p.target);
  const tKey = $derived(
    tgt ? `${tgt.channel}:${tgt.textSource}:${tgt.locale}:${tgt.textKey}` : null,
  );
  const counterpart = $derived(tgt ? BT.flipLocale(tgt.locale) : null);
  let showSec = $derived(Boolean(tgt?.secondaryLocale));
  let viewMode = $derived.by<UI.DiffViewMode>(() => (void tKey, "diff"));
  const reqKey = $derived(tKey ? `${tKey}:${showSec ? "2" : "1"}` : null);
  const lk = $derived(history.loadedKey);
  const cached = $derived(!!tKey && (lk === `${tKey}:2` || (!showSec && lk === `${tKey}:1`)));
  const data = $derived(tKey && lk?.startsWith(`${tKey}:`) ? history.data : null);
  const secEntries = $derived(data?.secondary_entries ?? []);
  const biReady = $derived(!!(showSec && data && lk === `${tKey}:2`));
  const isError = $derived(!cached && reqKey !== null && history.isError(reqKey));
  const isLoading = $derived(!cached && reqKey !== null && !isError);
  const priLoc = $derived<Locale>(data?.locale ?? tgt?.locale ?? "CHS");
  const secLoc = $derived<Locale>(data?.secondary_locale ?? counterpart ?? "EN");
  const bands = $derived(
    biReady && data ? buildBands(data.entries, secEntries, p.versions, data.channel) : [],
  );
  const hasAnyDiff = $derived(
    !!data &&
      (biReady ? [data.entries, secEntries] : [data.entries]).some((ls) =>
        ls.some((e, i) => resolveDiff(e, ls[i + 1] ?? null).hasDiff),
      ),
  );
  const loadErr = $derived(fmt(cm.loadError, { target: d.title }));
  const attachHistory = history.attach(() => {
    if (!tgt || !reqKey || cached) return null;
    const { textKey: text_key, textSource: text_source, locale, channel } = tgt;
    const q = { text_key, text_source, locale, channel, secondary: showSec ? "1" : undefined };
    const url = buildHelperUrl("/_internal/text/key-history", q, p.shortSha);
    return { key: reqKey, fetch: (sig) => fetchJson<T.KeyHistoryResponse>(url, sig) };
  });
  const resetScroll: Attachment<HTMLDivElement> = (el) =>
    void (tKey && ((el.scrollTop = 0), cb.reset()));
  const handleClose = () => {
    history.errorKey = null;
    history.abort();
    cb.reset();
    if (tgt) p.onClose();
  };
  const togSec = () => ((history.errorKey = null), (showSec = !showSec));
  const setMode = (v: UI.DiffViewMode) => (viewMode = v);
  const prevAt = (i: number) => data?.entries[i + 1] ?? null;
  const emptyO = (loc: Locale, compact: boolean) => ({
    compact: true,
    message: fmt(d.notPresentInLocale, { locale: loc }),
    class: cn("min-w-0 border-border-subtle italic", compact && "px-3.5 py-2.5"),
  });
  const hdrCls = (isSec: boolean) =>
    cn("min-w-0", isSec ? "border-l border-border-subtle pl-4" : "pr-4 pl-2");
  const alignedMeta = (b: AlignedBand) => {
    const { primary: pr, secondary: sc, primaryPrev: pp, secondaryPrev: sp } = b;
    const exact =
      b.exactSpanMatch && (pr.value_first_seen ?? null) === (sc.value_first_seen ?? null);
    const [pD, sD] = [resolveDiff(pr, pp), resolveDiff(sc, sp)];
    const sides = [
      [pr, pp, priLoc, "primary", false],
      [sc, sp, secLoc, "secondary", true],
    ] as const;
    const a = { primaryLocale: priLoc, primaryText: pr.text, primaryRubies: pr.rubies };
    const s2 = { secondaryLocale: secLoc, secondary: BT.makeSecondary(sc.text, sc) };
    const c = { showLocaleHeaders: exact, copy: [cb, b.id] as const };
    const diffOn = viewMode === "diff" && (pD.hasDiff || sD.hasDiff);
    const d1 = { primaryOldRubies: pp?.rubies, primaryOldText: pp?.text, primaryDiff: pD.blocks };
    const [secondaryOldRubies, secondaryOldText] = [sp?.rubies, sp?.text];
    const d2 = { secondaryDiffOverride: sD.blocks, secondaryOldRubies, secondaryOldText };
    const bi = diffOn
      ? { ...a, ...s2, ...c, ...d1, ...d2 }
      : { ...a, ...s2, ...c, collapsible: false };
    return { exact, sides, bi };
  };
  const stagCols = (b: StaggeredBand) =>
    [
      [b.primaryItems, b.secondaryItems.length, priLoc, "p"],
      [b.secondaryItems, b.primaryItems.length, secLoc, "s"],
    ] as const;
  const colCls = (n: number, other: number) =>
    n === 1 && other > 1 ? "min-w-0 md:sticky md:top-0" : "flex min-w-0 flex-col gap-2.5";
  const dlgA = { onClose: handleClose, ariaLabelledBy: "key-history-drawer-title" };
  const dlgC = $derived(showSec ? "max-w-5xl xl:max-w-6xl" : "max-w-2xl");
</script>

{#snippet channelBadge(ch: Channel)}
  <span
    {...B_MD}
    class={cn("ui-badge", i18n.lang === "en" && "font-mono")}
    data-tone={ch === "BETA" ? "beta" : "solid"}
    lang={i18n.lang === "en" ? "en" : undefined}
  >
    {i18n.t.channels[ch]}
  </span>
{/snippet}
{#snippet changeBadge(k: string | null | undefined, cls?: string)}
  {#if k === "added" || k === "modified"}
    <span
      class={cn("ui-badge", cls)}
      data-tone={k === "added" ? "add" : "mod"}
      data-size={cls ? undefined : "md"}
    >
      {i18n.t.common[k]}
    </span>
  {/if}
{/snippet}
{#snippet sourceBadges(src: TextSource, loc: Locale, ch: Channel)}
  <span {...B_MONO} data-tone="sec" lang="en">{src}</span>
  <span {...B_MONO} data-tone="outline" lang="en">{loc}</span>
  {@render channelBadge(ch)}
{/snippet}
{#snippet firstSeenBadge(version: string)}
  <span {...B_MONO} data-tone="outline" title={i18n.t.search.results.firstSeenTooltip}>
    {i18n.fmt(i18n.t.common.textDebut, { version })}
  </span>
{/snippet}
{#snippet copyLive(c: ClipboardCopy)}
  <span class="sr-only" role="status" aria-live="polite">
    {c.copiedId !== null ? i18n.t.common.copied : ""}
  </span>
{/snippet}
{#snippet historyBtn(onclick: Fn)}
  <button type="button" data-size="xs" {onclick} class="ui-btn">
    <Ic.Clock class="size-3" />{i18n.t.search.results.historyButton}
  </button>
{/snippet}
{#snippet iconBtn(I: IconComp, lbl: string, onclick: Fn, cls = "", disabled = false, size?: "md")}
  <button {...ibA(lbl, cls, size)} {disabled} {onclick}><I class="size-3.5" /></button>
{/snippet}
{#snippet drawerCloseBtn(lbl: string, cls = "size-8")}
  <form method="dialog" class="shrink-0">
    <button {...GHOST_S} aria-label={lbl} title={lbl} class={cn("ui-icon-btn", cls)}>
      <Ic.X class="size-4" />
    </button>
  </form>
{/snippet}
{#snippet notPresent(loc: Locale, compact = false)}{@render UI.emptyState(
    emptyO(loc, compact),
  )}{/snippet}
{#snippet entryHdr(e: Entry, loc: Locale | null, cid?: string, cls?: string, showLoc = true)}
  {const diff = $derived(!!(e.value_first_seen && e.value_first_seen !== e.pair_first_seen))}
  {const tc = $derived(
    cn(TIME_C, diff ? "text-muted-foreground" : "font-semibold text-foreground"),
  )}
  <div class={cn("ui-between", cls)}>
    <div class="ui-row">
      {#if loc && showLoc}<span lang="en" class="ui-meta font-medium">{loc}</span>{/if}
      {#if diff}<span class={DEBUT_C}>
          {fmt(cm.textDebut, { version: e.value_first_seen ?? "" })}
        </span>{/if}
      <span class={tc}>
        <Ic.Clock class={cn("size-3", !diff && "text-muted-foreground")} />
        {diff ? fmt(d.keyFirstSeen, { version: e.pair_first_seen }) : e.pair_first_seen}
      </span>
      {#if e.version_spans.trim() && e.version_spans !== e.pair_first_seen}
        <span class="ui-meta">{fmt(d.spansLabel, { spans: e.version_spans })}</span>
      {/if}
    </div>
    <div class="ui-row-sm">
      {#if e.in_latest_rel}<span {...B_MD} data-tone="sec">{d.latestRel}</span>{/if}
      {#if e.in_latest_beta}<span {...B_MD} data-tone="beta">{d.latestBeta}</span>{/if}
      {#if cid && loc}{@render UI.copyBtn(BT.localeCopy(cb, cid, loc, e.text))}{/if}
    </div>
  </div>
{/snippet}
{#snippet card(e: Entry, prev: Entry | null, loc: Locale, cid: string, showLoc = true)}
  {const { hasDiff, blocks } = $derived(resolveDiff(e, prev))}
  {const { text, rubies } = $derived(e)}
  {const lang = $derived(BT.localeLang(loc))}
  <article class="ui-panel-subtle flex flex-col gap-2.5 p-3.5">
    {@render entryHdr(e, loc, cid, undefined, showLoc)}
    {#if viewMode === "diff" && hasDiff}
      <DiffView {blocks} {text} {rubies} oldRubies={prev?.rubies} oldText={prev?.text} {lang} />
    {:else}
      <div {lang} class="text-sm leading-relaxed text-foreground">
        <AnnotatedText {text} {rubies} />
      </div>
    {/if}
  </article>
{/snippet}
{#snippet alignedBand(b: AlignedBand)}
  {const m = $derived(alignedMeta(b))}
  <article class={m.exact ? BAND_EX : BAND_SP}>
    {#if m.exact}
      {@render entryHdr(b.primary, null)}
    {:else}
      <div class="grid grid-cols-2 border-b border-border-subtle pb-2.5">
        {#each m.sides as [e, , loc, slot, isSec] (slot)}
          {@render entryHdr(e, loc, `${b.id}:${slot}`, hdrCls(isSec))}
        {/each}
      </div>
    {/if}
    <BilingualText {...m.bi} />
  </article>
  {#if !m.exact}
    <div class="flex flex-col gap-2.5 md:hidden">
      {#each m.sides as [e, prev, loc, slot] (slot)}
        {@render card(e, prev, loc, `${b.id}:m:${slot}`)}
      {/each}
    </div>
  {/if}
{/snippet}
{#snippet staggeredBand(b: StaggeredBand)}
  <div class={STAG_G}>
    {#each stagCols(b) as [items, other, loc, tag] (tag)}
      {#if !items.length}
        {@render notPresent(loc)}
      {:else}
        <div class={colCls(items.length, other)}>
          {#each items as it (`${tag}-${it.sourceIndex}-${it.entry.doc_id}`)}
            {@render card(it.entry, it.prevEntry, loc, `${b.id}:${tag}:${it.sourceIndex}`)}
          {/each}
        </div>
      {/if}
    {/each}
  </div>
  <div class="flex flex-col gap-2.5 md:hidden">
    {#each b.chronological as it (`m-${it.side}-${it.sourceIndex}-${it.entry.doc_id}`)}
      {const loc = $derived(it.side === "primary" ? priLoc : secLoc)}
      {@render card(it.entry, it.prevEntry, loc, `${b.id}:m:${it.side}:${it.sourceIndex}`)}
    {/each}
    {#if !b.primaryItems.length || !b.secondaryItems.length}
      {@render notPresent(!b.primaryItems.length ? priLoc : secLoc, true)}
    {/if}
  </div>
{/snippet}

<UI.DrawerDialog open={tgt !== null} {...dlgA} stacked={!!p.stacked} class={dlgC}>
  {@render copyLive(cb)}
  <div class="ui-drawer-hdr">
    <div class="flex min-w-0 flex-col gap-1.5">
      <h2 id="key-history-drawer-title" class="ui-h2">{d.title}</h2>
      {#if tgt}
        <div class="ui-row-sm">
          {@render sourceBadges(tgt.textSource, tgt.locale, tgt.channel)}
          <code lang="en" title={tgt.textKey} class="ui-meta truncate">{tgt.textKey}</code>
        </div>
      {/if}
    </div>
    <div class="ui-row shrink-0">
      {#if counterpart}
        {const secO = $derived({
          size: "sm" as const,
          loading: showSec && isLoading && data !== null,
        })}
        {@render UI.secondaryToggle(counterpart, showSec, togSec, secO)}
      {/if}
      {#if hasAnyDiff}{@render UI.diffToggle(viewMode, setMode, {
          latestLabel: d.snapshotText,
        })}{/if}
      {@render drawerCloseBtn(cm.close)}
    </div>
  </div>
  <div {@attach attachHistory} {@attach resetScroll} class="ui-drawer-body">
    {#if isLoading && !data}
      <div class={LOAD_C}><Ic.LoaderCircle class="size-4 animate-spin" />{cm.loading}</div>
    {:else if isError && !data}
      {@render UI.errorAlert(loadErr, { onRetry: history.retry })}
    {:else if data}
      {#if isError}{@render UI.errorAlert(loadErr, {
          compact: true,
          onRetry: history.retry,
          class: "mb-3",
        })}{/if}
      {#if biReady ? !bands.length : !data.entries.length}
        <p class="py-8 text-sm text-muted-foreground">{d.empty}</p>
      {:else}
        <div class="flex flex-col gap-3">
          {#if biReady}
            {#each bands as band (band.id)}
              {#if band.kind === "aligned"}{@render alignedBand(band)}{:else}{@render staggeredBand(
                  band,
                )}{/if}
            {/each}
          {:else}
            {#each data.entries as e, i (`${e.doc_id}-${i}`)}
              {@render card(e, prevAt(i), priLoc, `single:${i}:${e.doc_id}`, false)}
            {/each}
          {/if}
        </div>
      {/if}
    {/if}
  </div>
</UI.DrawerDialog>
