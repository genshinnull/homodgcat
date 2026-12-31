<script lang="ts">
  import ListTree from "@lucide/svelte/icons/list-tree";
  import { onDestroy } from "svelte";
  import type { Attachment } from "svelte/attachments";
  import { SvelteSet } from "svelte/reactivity";

  import * as dui from "@/components/dialogue/dialogue-ui.svelte";
  import * as sh from "@/components/shared";
  import * as Ic from "@/components/shared/icons.ts";
  import type * as T from "@/generated/types";
  import * as ds from "@/lib/dialogue-script.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type * as su from "@/lib/search-url.ts";
  import { AsyncResource, ChunkedListController, DebouncedValue } from "@/lib/ui.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  type OutR = {
    lineCount: number;
    subtitleCount: number;
    redactedLineCount: number;
    addedCount: number;
    modifiedCount: number;
  };
  type Sp = T.CollectionSpeakerBreakdown;
  const ASIDE_C =
    "sticky top-[calc(var(--sticky-header-offset)+0.75rem)] hidden max-h-[calc(100dvh-var(--sticky-header-offset)-1.5rem)] w-72 shrink-0 flex-col overflow-hidden rounded-xl border border-border bg-card shadow-xs xl:flex";
  const CAST_BTN = "ui-row-btn flex-col items-stretch gap-1 py-2 hover:border-border-subtle";
  const POOL_ROW =
    "ui-row-btn group flex-col items-stretch gap-0.5 py-2 hover:border-border-subtle focus-visible:-outline-offset-2";
  const DOT_A = {
    class: "size-2 shrink-0 rounded-full bg-[var(--dot-color)] opacity-[var(--dot-op)]",
    "aria-hidden": "true",
  } as const;
  const SPARK_C =
    "mt-0.5 flex h-2.5 w-full items-end gap-px overflow-hidden rounded-xs bg-surface-subtle/90 px-0.5 pt-0.5";
  const BAR_C =
    "h-[var(--bar-h)] flex-1 rounded-t-[1px] bg-[var(--bar-bg)] opacity-[var(--bar-op)]";
  const V_CLS = "gap-0.5 text-[10px] text-muted-foreground/80";
  const RED_C =
    "inline-flex shrink-0 items-center gap-0.5 font-mono text-[11px] text-warning-foreground tabular-nums";
  const SEL_BAR =
    "flex items-center justify-between gap-2 rounded-lg border border-primary/25 bg-accent/35 px-2.5 py-1.5 text-xs";
  const CLR_BTN =
    "shrink-0 text-[11px] font-medium text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-offset-2";
  const POOL_N = "min-w-0 truncate text-xs font-medium text-foreground group-hover:text-primary";
  const MAX_VARIANTS = 5;
  const VAR_MORE_BTN =
    "ui-hit-expand ms-6 w-fit py-0.5 text-[10px] font-medium text-primary hover:underline";
  const POOL_VAR_BTN =
    "ui-hit-expand ms-2.5 w-fit py-0.5 text-[10px] font-medium text-primary hover:underline";
  let p: {
    locale: su.Locale;
    desktopOpen: boolean;
    mobileOpen: boolean;
    onCloseDesktop: () => void;
    onCloseMobile: () => void;
    pool?: {
      channel: su.Channel;
      collectionId: string;
      shortSha: string;
      totalSpeakerCount: number;
    };
    isCue?: boolean;
    changesMode?: boolean;
    speakers?: readonly Sp[];
    voiceCues?: readonly T.RedactedVoiceCueView[];
    outline?: readonly ds.SubquestOutlineItem[];
    unattachedSummary?: ds.UnattachedOutlineSummary | null;
    sparklines?: ReadonlyMap<string, readonly number[]>;
    colors?: ReadonlyMap<string, string>;
    selected?: readonly string[];
    onToggle?: (key: string, fromDrawer: boolean) => void;
    onClear?: (fromDrawer: boolean) => void;
    onHover?: (key: string | null) => void;
    onJumpToSubquest?: (subquestId: number) => void;
    onJumpToUnattached?: () => void;
  } = $props();
  const rt = $derived(i18n.t.dialogue.reader);
  const cm = $derived(i18n.t.common);
  const poolKey = $derived(p.pool ? `${p.pool.channel}:${p.pool.collectionId}:${p.locale}` : "");
  const scopeReset = $derived(p.pool ? poolKey : p.locale);
  let activeTab = $state<"cast" | "outline">("cast");
  let query = $derived.by(() => (void scopeReset, ""));
  let isWide = $state(false);
  const expVars = new SvelteSet<string>();
  const debouncedQ = new DebouncedValue("", 135);
  const poolChunk = new ChunkedListController(80, 80);
  const poolRes = new AsyncResource<readonly Sp[]>();
  $effect(() => {
    void scopeReset;
    debouncedQ.flush("");
    expVars.clear();
  });
  onDestroy(() => (poolRes.dispose(), debouncedQ.dispose(), poolChunk.dispose()));
  const togVar = (k: string) => (expVars.has(k) ? expVars.delete(k) : expVars.add(k));
  const effQ = $derived(debouncedQ.value);

  const isCue = $derived(Boolean(!p.pool && p.isCue));
  const speakers = $derived(p.speakers ?? []);
  const cues = $derived(p.voiceCues ?? []);
  const outline = $derived(p.outline ?? []);
  const selList = $derived(p.selected ?? []);
  const selSet = $derived(new Set(selList));
  const lang = $derived(dui.localeToHtmlLang(p.locale));
  const hasOutline = $derived(!p.pool && (outline.length > 0 || p.unattachedSummary != null));
  const hasCast = $derived((isCue ? cues : speakers).length > 0);
  const tab = $derived<"cast" | "outline">(
    p.pool ? "cast" : !hasCast && hasOutline ? "outline" : hasOutline ? activeTab : "cast",
  );
  const fallbacks = $derived(speakers.filter((sp) => Boolean(sp.is_metadata_fallback)));
  const fCues = $derived(isCue ? cues.filter((c) => dui.matchesVoiceCueQuery(c, effQ)) : []);
  const fSp = $derived(
    !p.pool && !isCue ? speakers.filter((sp) => ds.matchesSpeakerQuery(sp, effQ)) : [],
  );
  const tabOptions = $derived<readonly sh.SegmentedOption<"cast" | "outline">[]>([
    ...(hasCast || !hasOutline
      ? [
          {
            value: "cast" as const,
            label: sh.parenCount(
              isCue ? cm.voiceCues : cm.allSpeakers,
              (isCue ? cues : speakers).length,
            ),
            icon: isCue ? Ic.Volume2 : Ic.Users,
          },
        ]
      : []),
    ...(hasOutline ? [{ value: "outline" as const, label: rt.navTabOutline, icon: ListTree }] : []),
  ]);
  const ph = $derived(isCue ? rt.filterVoiceCuesPlaceholder : rt.filterSpeakersPlaceholder);
  const shouldLoadPool = $derived(Boolean(p.pool && (p.mobileOpen || (p.desktopOpen && isWide))));
  const poolLoaded = $derived(Boolean(p.pool && poolRes.isLoaded(poolKey)));
  const poolItems = $derived(poolLoaded ? (poolRes.data ?? []) : []);
  const selTotal = $derived(
    isCue
      ? cues.reduce((a, c) => a + (selSet.has(ds.voiceCueKey(c)) ? c.voiced_line_count : 0), 0)
      : (p.pool ? poolItems : speakers).reduce(
          (a, sp) => a + (selSet.has(sp.name) ? sp.line_count : 0),
          0,
        ),
  );
  const poolFiltered = $derived(poolItems.filter((sp) => ds.matchesSpeakerQuery(sp, effQ)));
  const poolVisible = $derived(poolChunk.slice(poolFiltered));
  const emptyList = $derived(p.pool ? !poolFiltered.length : isCue ? !fCues.length : !fSp.length);
  const syncPoolChunk = poolChunk.attach(
    () => (p.pool ? poolFiltered.length : 0),
    () => `${poolKey}:${effQ}`,
  );
  const syncWide: Attachment = () => {
    const mq = typeof window !== "undefined" ? window.matchMedia?.("(min-width: 1280px)") : null;
    if (!mq) return;
    isWide = mq.matches;
    const fn = (e: MediaQueryListEvent) => (isWide = e.matches);
    mq.addEventListener("change", fn);
    return () => mq.removeEventListener("change", fn);
  };
  const syncPool = poolRes.attach(() => {
    if (!shouldLoadPool || !p.pool) return null;
    const { channel, collectionId: collection, shortSha: sha } = p.pool;
    return {
      key: poolKey,
      fetch: (sig) =>
        dui.fetchJsonItems<Sp>(
          "/_internal/dialogue/collection-speakers",
          { collection, channel, locale: p.locale },
          sha,
          sig,
        ),
    };
  });
  const close = (d: boolean) => () => (
    p.onHover?.(null),
    d ? p.onCloseMobile() : p.onCloseDesktop()
  );
  const jump = (d: boolean, fn?: () => void) => () => (d && p.onCloseMobile(), fn?.());
  const barOp = (lv: number, sel: boolean, col: string | null) =>
    lv <= 0 ? "0" : sel ? "0.95" : col ? "0.75" : "0.42";
</script>

{#snippet castItem(k: string, lbl: string, n: number, d: boolean, title?: string, sp?: Sp)}
  {const col = $derived(p.colors?.get(k) ?? null)}
  {const bg = $derived(col ?? "var(--muted-foreground)")}
  {const bins = $derived(p.sparklines?.get(k) ?? [])}
  {#if sp?.is_metadata_fallback}
    <li
      title={rt.metadataFallbackTooltip}
      class="flex items-center justify-between gap-2 rounded-lg px-2.5 py-2"
    >
      <span class="flex min-w-0 items-center gap-1.5">
        <span class="size-2 shrink-0 rounded-full bg-muted-foreground/35" aria-hidden="true"></span>
        <span {lang} class="truncate text-xs font-medium text-foreground">{lbl}</span>
      </span>
      <sh.TouchHint
        label={cm.metadata}
        title={cm.metadata}
        text={rt.metadataFallbackTooltip}
        tone="warn"
        size="xs"
      />
    </li>
  {:else}
    {const sel = $derived(selSet.has(k))}
    {const vc = $derived(sp?.voiced_line_count ?? 0)}
    {const totalVars = $derived(
      dui.countSpeakerVariants(sp?.override_variants, sp?.title_variants),
    )}
    {const varExp = $derived(expVars.has(k))}
    <li class="flex flex-col">
      <button
        type="button"
        aria-pressed={sel}
        {title}
        data-active={sel ? "" : undefined}
        onclick={() => p.onToggle?.(k, d)}
        onpointerenter={(e) => e.pointerType === "mouse" && p.onHover?.(k)}
        onpointerleave={() => p.onHover?.(null)}
        class={CAST_BTN}
      >
        <div class="flex items-center justify-between gap-2">
          <span class="flex min-w-0 items-center gap-1.5">
            <span {...DOT_A} style:--dot-color={bg} style:--dot-op={col ? "1" : "0.4"}></span>
            <svelte:element
              this={isCue ? "code" : "span"}
              lang={isCue ? "en" : lang}
              class={cn("truncate text-xs font-medium text-foreground", isCue && "font-mono")}
            >
              {lbl}
            </svelte:element>
          </span>
          <span class="ui-meta-xs flex shrink-0 items-center gap-1.5">
            {#if isCue}<Ic.Volume2 class="size-2.5 shrink-0 opacity-80" />{/if}{i18n.num(n)}
            {#if vc > 0}{@render dui.voicedCount(vc, undefined, V_CLS, "size-2.5 shrink-0")}{/if}
          </span>
        </div>
        {@render dui.speakerVariants(p.locale, sp?.override_variants, sp?.title_variants, {
          class: "pl-3.5",
          maxItems: MAX_VARIANTS,
          query: effQ,
          expanded: varExp,
          hideOverflowLabel: true,
        })}
        {#if bins.length > 0}
          <div class={SPARK_C} aria-hidden="true">
            {#each bins as lv, bIdx (`${k}-${bIdx}`)}
              <span
                class={BAR_C}
                style:--bar-h={lv > 0 ? `${Math.round(lv * 100)}%` : "0%"}
                style:--bar-bg={bg}
                style:--bar-op={barOp(lv, sel, col)}
              ></span>
            {/each}
          </div>
        {/if}
      </button>
      {#if totalVars > MAX_VARIANTS}
        <button type="button" aria-expanded={varExp} onclick={() => togVar(k)} class={VAR_MORE_BTN}>
          {varExp ? cm.showFewer : i18n.count(cm.moreItems, totalVars - MAX_VARIANTS)}
        </button>
      {/if}
    </li>
  {/if}
{/snippet}
{#snippet outlineRow(label: string, r: OutR, onclick: () => void, idx?: number, muted = false)}
  {const showChg = $derived(Boolean(p.changesMode && (r.addedCount > 0 || r.modifiedCount > 0)))}
  {const hasCount = $derived(r.lineCount > 0 || r.subtitleCount > 0 || r.redactedLineCount > 0)}
  <button
    type="button"
    {onclick}
    class={cn("ui-row-btn items-start", muted ? "text-muted-foreground/75" : "text-foreground")}
  >
    <span class="flex min-w-0 items-start gap-1.5">
      {#if idx !== undefined}<span class={cn("ui-meta-xs shrink-0", muted && "opacity-65")}>
          {idx}.
        </span>{/if}
      <span
        lang={idx !== undefined ? lang : undefined}
        class={cn("min-w-0 break-words", idx === undefined && "font-medium")}
      >
        {label}
      </span>
    </span>
    {#if showChg || hasCount}
      <span class="flex shrink-0 items-center gap-1.5">
        {#if showChg}
          <span
            class="inline-flex items-center gap-1 font-mono text-[11px] font-medium tabular-nums"
          >
            {#if r.addedCount > 0}
              <span class="text-diff-add-foreground">+{i18n.num(r.addedCount)}</span>
            {/if}
            {#if r.modifiedCount > 0}
              <span class="text-diff-mod-foreground">~{i18n.num(r.modifiedCount)}</span>
            {/if}
          </span>
        {/if}
        {#if r.lineCount > 0}<span class="ui-meta-xs">{i18n.num(r.lineCount)}</span>
        {:else if r.subtitleCount > 0}<span class="ui-meta-xs">
            {i18n.fmt(i18n.t.dialogue.browse.subtitlesCount, { count: r.subtitleCount })}
          </span>
        {:else if r.redactedLineCount > 0}<span class={RED_C}>
            <Ic.EyeOff class="size-3 shrink-0" />{i18n.num(r.redactedLineCount)}
          </span>{/if}
      </span>
    {/if}
  </button>
{/snippet}
{#snippet castBody(isDrawer: boolean)}
  <div class="ui-stack-sm border-b border-border-subtle px-3 py-2.5">
    <sh.SearchInput
      bind:value={query}
      oninput={() => debouncedQ.set(query)}
      onclear={() => debouncedQ.flush("")}
      ariaLabel={ph}
      placeholder={ph}
    />
    {#if selList.length > 0}
      <div class={SEL_BAR}>
        {#if p.pool}
          <span class="flex min-w-0 items-baseline gap-1 font-medium text-foreground">
            <span {lang} class="truncate">{selList[0]}</span>
            {#if poolLoaded}
              <span class="ui-meta-xs shrink-0">
                · {i18n.count(i18n.t.search.filters.speakerLines, selTotal)}
              </span>
            {/if}
          </span>
        {:else}
          <span class="font-medium text-foreground">
            {i18n.fmt(isCue ? rt.selectedVoiceCuesCount : rt.selectedSpeakersCount, {
              count: selList.length,
              lines: i18n.num(selTotal),
            })}
          </span>
        {/if}
        <button type="button" onclick={() => p.onClear?.(isDrawer)} class={CLR_BTN}>
          {selList.length > 1
            ? sh.parenCount(rt.clearSpeakerSelection, selList.length)
            : rt.clearSpeakerSelection}
        </button>
      </div>
    {/if}
  </div>
  <div
    class={cn(
      "min-h-0 flex-1 overflow-y-auto px-2 py-2",
      isDrawer && "pb-[calc(0.75rem+env(safe-area-inset-bottom,0px))]",
    )}
  >
    {#if p.pool && shouldLoadPool && !poolLoaded && !poolRes.isError(poolKey)}
      <div class="flex items-center justify-center gap-2 py-8 text-xs text-muted-foreground">
        <Ic.LoaderCircle class="size-4 animate-spin" />{cm.loading}
      </div>
    {:else if p.pool && poolRes.isError(poolKey)}
      <div class="px-1 py-4">
        {@render sh.errorAlert(i18n.fmt(cm.loadError, { target: cm.allSpeakers }), {
          compact: true,
          onRetry: poolRes.retry,
        })}
      </div>
    {:else if emptyList}
      <p class="px-2 py-6 text-center text-xs text-muted-foreground">{cm.emptyFiltered}</p>
    {:else if p.pool}
      <ul {@attach syncPoolChunk} class="ui-stack-xs">
        {#each poolVisible as sp, idx (sp.name)}
          {const totalVars = $derived(
            dui.countSpeakerVariants(sp.override_variants, sp.title_variants),
          )}
          {const varExp = $derived(expVars.has(sp.name))}
          {const sel = $derived(selSet.has(sp.name))}
          {const col = $derived(sel ? (p.colors?.get(sp.name) ?? "var(--primary)") : null)}
          {const vc = $derived(sp.voiced_line_count ?? 0)}
          <li
            class={cn("flex flex-col", idx >= 16 && "deferred-row")}
            style:--deferred-h={idx >= 16 ? "52px" : undefined}
          >
            {#if sp.is_metadata_fallback}
              <div
                title={rt.metadataFallbackTooltip}
                class="flex items-center justify-between gap-2 rounded-lg px-2.5 py-2"
              >
                <span {lang} class="truncate text-xs font-medium text-foreground">{sp.name}</span>
                <sh.TouchHint
                  label={cm.metadata}
                  title={cm.metadata}
                  text={rt.metadataFallbackTooltip}
                  tone="warn"
                  size="xs"
                />
              </div>
            {:else}
              <button
                type="button"
                aria-pressed={sel}
                data-active={sel ? "" : undefined}
                onclick={() => p.onToggle?.(sp.name, isDrawer)}
                class={POOL_ROW}
              >
                <div class="flex items-center justify-between gap-2">
                  <span class="flex min-w-0 items-center gap-1.5">
                    {#if sel}
                      <span {...DOT_A} style:--dot-color={col} style:--dot-op="1"></span>
                    {/if}
                    <span {lang} class={POOL_N}>{sp.name}</span>
                  </span>
                  <span class="ui-meta-xs flex shrink-0 items-center gap-1.5">
                    {i18n.num(sp.line_count)}
                    {#if vc > 0}{@render dui.voicedCount(
                        vc,
                        undefined,
                        V_CLS,
                        "size-2.5 shrink-0",
                      )}{/if}
                  </span>
                </div>
                {@render dui.speakerVariants(p.locale, sp.override_variants, sp.title_variants, {
                  class: sel ? "pl-3.5" : undefined,
                  maxItems: MAX_VARIANTS,
                  query: effQ,
                  expanded: varExp,
                  hideOverflowLabel: true,
                })}
              </button>
              {#if totalVars > MAX_VARIANTS}
                <button
                  type="button"
                  aria-expanded={varExp}
                  onclick={() => togVar(sp.name)}
                  class={POOL_VAR_BTN}
                >
                  {varExp ? cm.showFewer : i18n.count(cm.moreItems, totalVars - MAX_VARIANTS)}
                </button>
              {/if}
            {/if}
          </li>
        {/each}
      </ul>
    {:else}
      <ul class="ui-stack-xs">
        {#if isCue}
          {#each fCues as c (ds.voiceCueKey(c))}
            {@render castItem(
              ds.voiceCueKey(c),
              ds.formatVoiceCueLabel(c),
              c.voiced_line_count,
              isDrawer,
              c.sample_file,
            )}
          {/each}
        {:else}
          {#each fSp as sp (sp.name)}{@render castItem(
              sp.name,
              sp.name,
              sp.line_count,
              isDrawer,
              undefined,
              sp,
            )}{/each}
        {/if}
      </ul>
    {/if}
    {#if isCue && fallbacks.length > 0}
      <div class="mt-3 border-t border-border-subtle px-1 pt-2.5">
        <div class="mb-1.5 flex items-center justify-between gap-2 px-1">
          <span
            class="inline-flex items-center gap-1 text-[11px] font-medium text-muted-foreground"
          >
            <span>{rt.metadataFallbackSection}</span>
            <sh.TouchHint variant="icon" title={cm.metadata} text={rt.metadataFallbackTooltip} />
          </span>
          <span class="ui-meta-xs text-[10px]">{i18n.num(fallbacks.length)}</span>
        </div>
        <div class="flex flex-wrap gap-1 px-1">
          {#each fallbacks as sp (sp.name)}
            <span
              data-tone="warn"
              {lang}
              title={rt.metadataFallbackTooltip}
              class="ui-badge font-normal"
            >
              {sp.name}
            </span>
          {/each}
        </div>
      </div>
    {/if}
  </div>
{/snippet}
{#snippet panelBody(isDrawer: boolean)}
  {const idPfx = $derived(isDrawer ? "bounded-drawer" : "bounded-aside")}
  <div class={cn("ui-subhdr", isDrawer && "pt-[calc(0.625rem+env(safe-area-inset-top,0px))]")}>
    {#if p.pool}
      <div
        data-drawer-focus={isDrawer ? "" : undefined}
        class="flex items-center gap-1.5 text-xs font-semibold text-foreground outline-none"
      >
        <Ic.Users class="size-3.5 text-primary" />
        {sh.parenCount(cm.allSpeakers, poolLoaded ? poolItems.length : p.pool.totalSpeakerCount)}
      </div>
    {:else}
      <div data-drawer-focus={isDrawer ? "" : undefined} class="min-w-0 outline-none">
        <sh.SegmentedToggle
          role="tablist"
          idPrefix={idPfx}
          options={tabOptions}
          value={tab}
          onSelect={(t) => (activeTab = t)}
          ariaLabel={rt.navPanelAriaLabel}
        />
      </div>
    {/if}
    {@render dui.panelCloseBtn(isDrawer, close(isDrawer), isDrawer ? "size-11" : "size-7")}
  </div>
  {#if p.pool}
    {@render castBody(isDrawer)}
  {:else}
    <div
      id={`${idPfx}-panel-${tab}`}
      role="tabpanel"
      aria-labelledby={`${idPfx}-tab-${tab}`}
      class={tab === "cast"
        ? "flex min-h-0 flex-1 flex-col"
        : "min-h-0 flex-1 overflow-y-auto px-2 py-2"}
    >
      {#if tab === "cast"}
        {@render castBody(isDrawer)}
      {:else}
        {#if outline.length > 0}
          <ol class="ui-stack-xs">
            {#each outline as st, idx (st.subquestId)}
              <li>
                {@render outlineRow(
                  st.label,
                  st,
                  jump(isDrawer, () => p.onJumpToSubquest?.(st.subquestId)),
                  idx + 1,
                  !st.hasDialogue,
                )}
              </li>
            {/each}
          </ol>
        {/if}
        {#if p.unattachedSummary != null && p.onJumpToUnattached !== undefined}
          <div class={cn(outline.length > 0 && "mt-1.5 border-t border-border-subtle pt-1.5")}>
            {@render outlineRow(
              rt.unattachedConversations,
              p.unattachedSummary,
              jump(isDrawer, p.onJumpToUnattached),
            )}
          </div>
        {/if}
      {/if}
    </div>
  {/if}
{/snippet}

<div {@attach syncWide} {@attach syncPool} class="contents">
  {#if p.desktopOpen}<aside aria-label={rt.navPanelAriaLabel} class={ASIDE_C}>
      {@render panelBody(false)}
    </aside>{/if}
  <sh.DrawerDialog
    open={p.mobileOpen}
    onClose={close(true)}
    ariaLabel={rt.navPanelAriaLabel}
    closeAboveMedia="(min-width: 1280px)"
    class="max-w-full sm:max-w-sm xl:hidden"
  >
    {@render panelBody(true)}
  </sh.DrawerDialog>
</div>
