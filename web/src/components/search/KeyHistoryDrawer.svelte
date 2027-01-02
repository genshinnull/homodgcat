<script lang="ts" module>
  import { MediaQuery } from "svelte/reactivity";

  import type * as T from "@/generated/types";

  const isMd = new MediaQuery("(min-width: 48rem)", false);

  export const isHistoryRetired = (
    entries: readonly T.KeyHistoryEntry[],
    channel: T.KeyHistoryResponse["channel"],
  ): boolean =>
    entries.length > 0 &&
    !entries.some((e) => (channel === "BETA" ? e.in_latest_beta : e.in_latest_rel));
</script>

<script lang="ts">
  import { onDestroy } from "svelte";
  import type { Attachment } from "svelte/attachments";

  import AnnotatedText from "@/components/search/AnnotatedText.svelte";
  import BilingualText, * as BT from "@/components/search/BilingualText.svelte";
  import DiffView, { computeRubyDiff } from "@/components/search/DiffView.svelte";
  import * as UI from "@/components/shared";
  import * as Ic from "@/components/shared/icons.ts";
  import {
    buildHistoryTimelineBands as buildBands,
    type AlignedHistoryBand as AlignedBand,
    type StaggeredHistoryBand as StaggeredBand,
  } from "@/lib/history-timeline.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import { buildHelperUrl, type Locale } from "@/lib/search-url.ts";
  import { AsyncResource, ClipboardCopy as Clip } from "@/lib/ui.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  type Entry = T.KeyHistoryEntry;
  const B_MD = { class: "ui-badge", "data-size": "md" } as const;
  const DEBUT_C =
    "ui-chip rounded-md border-primary/30 bg-accent/50 font-mono text-xs font-semibold text-accent-foreground";
  const TIME_C = "inline-flex items-center gap-1 font-mono text-xs";
  const LOAD_C = "flex items-center gap-2 py-8 text-sm text-muted-foreground";
  const BAND_EX = "ui-panel-subtle flex flex-col gap-2.5 p-4";
  const STAG_G = "grid grid-cols-2 items-start gap-3";
  const resolveDiff = (e: Entry, prev: Entry | null) => {
    const raw = e.diff_from_prev ?? [];
    const ruby =
      prev !== null && computeRubyDiff(prev.rubies, e.rubies, prev.text, e.text, raw).length > 0;
    const eq = ruby ? e.text.split("\n").map((text) => ({ kind: "equal" as const, text })) : [];
    return { hasDiff: raw.some((b) => b.kind !== "equal") || ruby, blocks: raw.length ? raw : eq };
  };

  let p: {
    target: UI.HistoryTarget | null;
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
  const tgtKey = $derived(
    tgt ? `${tgt.channel}:${tgt.textSource}:${tgt.locale}:${tgt.textKey}` : null,
  );
  let activeLocale = $derived.by<Locale>(() => (void tgtKey, tgt?.locale ?? "CHS"));
  let showSec = $derived.by(() => (void tgtKey, Boolean(tgt?.secondaryLocale)));
  const tKey = $derived(
    tgt ? `${tgt.channel}:${tgt.textSource}:${activeLocale}:${tgt.textKey}` : null,
  );
  const counterpart = $derived(tgt ? BT.flipLocale(activeLocale) : null);
  let viewMode = $derived.by<UI.DiffViewMode>(() => (void tgtKey, "diff"));
  const reqKey = $derived(tKey ? `${tKey}:${showSec ? "2" : "1"}` : null);
  const lk = $derived(history.loadedKey);
  const cached = $derived(!!tKey && (lk === `${tKey}:2` || (!showSec && lk === `${tKey}:1`)));
  const data = $derived(tKey && lk?.startsWith(`${tKey}:`) ? history.data : null);
  const secEntries = $derived(data?.secondary_entries ?? []);
  const priRetired = $derived(data ? isHistoryRetired(data.entries, data.channel) : false);
  const secRetired = $derived(data ? isHistoryRetired(secEntries, data.channel) : false);
  const biReady = $derived(!!(showSec && data && lk === `${tKey}:2`));
  const isError = $derived(!cached && reqKey !== null && history.isError(reqKey));
  const isLoading = $derived(!cached && reqKey !== null && !isError);
  const priLoc = $derived<Locale>(data?.locale ?? activeLocale);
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
    const { textKey: text_key, textSource: text_source, channel } = tgt;
    const q = {
      text_key,
      text_source,
      locale: activeLocale,
      channel,
      secondary: showSec ? "1" : undefined,
    };
    const url = buildHelperUrl("/_internal/text/key-history", q, p.shortSha);
    return { key: reqKey, fetch: (sig) => UI.fetchJson<T.KeyHistoryResponse>(url, sig) };
  });
  const resetScroll: Attachment<HTMLDivElement> = (el) =>
    void (tKey && ((el.scrollTop = 0), cb.reset()));
  const handleClose = () => {
    history.errorKey = null;
    history.abort();
    cb.reset();
    if (tgt) p.onClose();
  };
  const setLocale = (loc: Locale) => {
    if (loc === activeLocale) return;
    history.errorKey = null;
    activeLocale = loc;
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
    const priRet = priRetired && pr === data?.entries[0];
    const secRet = secRetired && sc === secEntries[0];
    const exact =
      b.exactSpanMatch &&
      (pr.value_first_seen ?? null) === (sc.value_first_seen ?? null) &&
      priRet === secRet;
    const [pD, sD] = [resolveDiff(pr, pp), resolveDiff(sc, sp)];
    const sides = [
      [pr, pp, priLoc, "primary", false, priRet],
      [sc, sp, secLoc, "secondary", true, secRet],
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
    return { exact, priRet, sides, bi };
  };
  const stagCols = (b: StaggeredBand) =>
    [
      [b.primaryItems, b.secondaryItems.length, priLoc, "p"],
      [b.secondaryItems, b.primaryItems.length, secLoc, "s"],
    ] as const;
  const colCls = (n: number, other: number) =>
    n === 1 && other > 1 ? "min-w-0 md:sticky md:top-0" : "flex min-w-0 flex-col gap-2.5";
  const dlgA = { onClose: handleClose, ariaLabelledBy: "key-history-drawer-title" };
  const dlgC = $derived(showSec ? "sm:max-w-5xl xl:max-w-6xl" : "sm:max-w-2xl");
</script>

{#snippet notPresent(loc: Locale, compact = false)}
  {@render UI.emptyState(emptyO(loc, compact))}
{/snippet}
{#snippet entryHdr(
  e: Entry,
  loc: Locale | null,
  cid?: string,
  cls?: string,
  showLoc = true,
  retired = false,
)}
  {const diff = $derived(!!(e.value_first_seen && e.value_first_seen !== e.pair_first_seen))}
  {const tc = $derived(
    cn(TIME_C, diff ? "text-muted-foreground" : "font-semibold text-foreground"),
  )}
  <div class={cn("ui-between", cls)}>
    <div class="ui-row">
      {#if loc && showLoc}<span lang="en" class="ui-meta font-medium">{loc}</span>{/if}
      {#if diff}
        <span class={DEBUT_C}>
          {fmt(cm.textDebut, { version: e.value_first_seen ?? "" })}
        </span>
      {/if}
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
      {#if retired}{@render UI.changeBadge("removed")}{/if}
      {#if cid && loc}{@render UI.copyBtn(BT.localeCopy(cb, cid, loc, e.text))}{/if}
    </div>
  </div>
{/snippet}
{#snippet card(
  e: Entry,
  prev: Entry | null,
  loc: Locale,
  cid: string,
  showLoc = true,
  retired = false,
)}
  {const { hasDiff, blocks } = $derived(resolveDiff(e, prev))}
  {const { text, rubies } = $derived(e)}
  {const lang = $derived(BT.localeLang(loc))}
  <article class="ui-panel-subtle flex flex-col gap-2.5 p-3.5">
    {@render entryHdr(e, loc, cid, undefined, showLoc, retired)}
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
  {#if m.exact || isMd.current}
    <article class={BAND_EX}>
      {#if m.exact}
        {@render entryHdr(b.primary, null, undefined, undefined, true, m.priRet)}
      {:else}
        <div class="grid grid-cols-2 border-b border-border-subtle pb-2.5">
          {#each m.sides as [e, , loc, slot, isSec, retired] (slot)}
            {@render entryHdr(e, loc, `${b.id}:${slot}`, hdrCls(isSec), true, retired)}
          {/each}
        </div>
      {/if}
      <BilingualText {...m.bi} />
    </article>
  {:else}
    <div class="flex flex-col gap-2.5">
      {#each m.sides as [e, prev, loc, slot, , retired] (slot)}
        {@render card(e, prev, loc, `${b.id}:m:${slot}`, true, retired)}
      {/each}
    </div>
  {/if}
{/snippet}
{#snippet staggeredBand(b: StaggeredBand)}
  {#if isMd.current}
    <div class={STAG_G}>
      {#each stagCols(b) as [items, other, loc, tag] (tag)}
        {#if !items.length}
          {@render notPresent(loc)}
        {:else}
          <div class={colCls(items.length, other)}>
            {#each items as it (`${tag}-${it.sourceIndex}-${it.entry.doc_id}`)}
              {@render card(
                it.entry,
                it.prevEntry,
                loc,
                `${b.id}:${tag}:${it.sourceIndex}`,
                true,
                (tag === "p" ? priRetired : secRetired) && it.sourceIndex === 0,
              )}
            {/each}
          </div>
        {/if}
      {/each}
    </div>
  {:else}
    <div class="flex flex-col gap-2.5">
      {#each b.chronological as it (`m-${it.side}-${it.sourceIndex}-${it.entry.doc_id}`)}
        {const loc = $derived(it.side === "primary" ? priLoc : secLoc)}
        {@render card(
          it.entry,
          it.prevEntry,
          loc,
          `${b.id}:m:${it.side}:${it.sourceIndex}`,
          true,
          (it.side === "primary" ? priRetired : secRetired) && it.sourceIndex === 0,
        )}
      {/each}
      {#if !b.primaryItems.length || !b.secondaryItems.length}
        {@render notPresent(!b.primaryItems.length ? priLoc : secLoc, true)}
      {/if}
    </div>
  {/if}
{/snippet}

<UI.DrawerDialog open={tgt !== null} {...dlgA} stacked={!!p.stacked} class={dlgC}>
  {@render UI.copyLive(cb)}
  <div
    class="ui-drawer-hdr grid grid-cols-[minmax(0,1fr)_auto] items-start gap-x-2 gap-y-2.5 pt-[calc(0.75rem+env(safe-area-inset-top,0px))] pr-[calc(1rem+env(safe-area-inset-right,0px))] pb-3 pl-[calc(1rem+env(safe-area-inset-left,0px))] sm:flex sm:flex-nowrap sm:items-start sm:justify-between sm:gap-3 sm:pt-[calc(1rem+env(safe-area-inset-top,0px))] sm:pr-[calc(1.25rem+env(safe-area-inset-right,0px))] sm:pb-4 sm:pl-[calc(1.25rem+env(safe-area-inset-left,0px))]"
  >
    <div class="flex min-w-0 flex-1 flex-col gap-1.5">
      <div class="flex items-center gap-1.5">
        {#if p.stacked}
          <button
            type="button"
            data-size="sm"
            data-variant="subtle"
            onclick={handleClose}
            class="ui-btn shrink-0 px-2"
          >
            <Ic.ArrowLeft class="size-3.5" />{cm.back}
          </button>
        {/if}
        <h2 id="key-history-drawer-title" tabindex="-1" class="ui-h2 min-w-0 truncate outline-none">
          {d.title}
        </h2>
      </div>
      {#if tgt}
        <div class="ui-row-sm">
          {@render UI.sourceBadges(tgt.textSource, activeLocale, tgt.channel)}
          <code lang="en" title={tgt.textKey} class="ui-meta min-w-0 truncate">{tgt.textKey}</code>
        </div>
      {/if}
    </div>
    <div class="col-start-2 row-start-1 shrink-0 sm:order-3">
      {@render UI.drawerCloseBtn(cm.close)}
    </div>
    {#if tgt || hasAnyDiff}
      <div class="ui-row col-span-2 row-start-2 sm:order-2 sm:shrink-0">
        {#if tgt}
          {@render UI.localeSwitcher(activeLocale, setLocale, undefined, {
            size: "sm",
            secondary: {
              active: showSec,
              onToggle: togSec,
              loading: showSec && isLoading && data !== null,
            },
          })}
        {/if}
        {#if hasAnyDiff}
          {@render UI.diffToggle(viewMode, setMode, {
            latestLabel: d.snapshotText,
          })}
        {/if}
      </div>
    {/if}
  </div>
  <div {@attach attachHistory} {@attach resetScroll} class="ui-drawer-body">
    {#if isLoading && !data}
      <div class={LOAD_C}><Ic.LoaderCircle class="size-4 animate-spin" />{cm.loading}</div>
    {:else if isError && !data}
      {@render UI.errorAlert(loadErr, { onRetry: history.retry })}
    {:else if data}
      {#if isError}
        {@render UI.errorAlert(loadErr, {
          compact: true,
          onRetry: history.retry,
          class: "mb-3",
        })}
      {/if}
      {#if biReady ? !bands.length : !data.entries.length}
        <p class="py-8 text-sm text-muted-foreground">{d.empty}</p>
      {:else}
        <div class="flex flex-col gap-3">
          {#if biReady}
            {#each bands as band (band.id)}
              {#if band.kind === "aligned"}
                {@render alignedBand(band)}
              {:else}
                {@render staggeredBand(band)}
              {/if}
            {/each}
          {:else}
            {#each data.entries as e, i (`${e.doc_id}-${i}`)}
              {@render card(
                e,
                prevAt(i),
                priLoc,
                `single:${i}:${e.doc_id}`,
                false,
                priRetired && i === 0,
              )}
            {/each}
          {/if}
        </div>
      {/if}
    {/if}
  </div>
</UI.DrawerDialog>
