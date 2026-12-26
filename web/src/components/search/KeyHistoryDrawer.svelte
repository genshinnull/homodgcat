<script lang="ts" module>
  import X from "@lucide/svelte/icons/x";

  import StatusBadge from "@/components/shared/StatusBadge.svelte";
  import { Badge } from "@/components/ui/badge";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Channel, Locale, TextSource } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  export interface HistoryTarget {
    readonly textKey: string;
    readonly textSource: TextSource;
    readonly locale: Locale;
    readonly secondaryLocale: Locale | null;
    readonly channel: Channel;
  }

  export { changeBadge, channelBadge, drawerCloseBtn, sourceBadges };
</script>

<script lang="ts">
  import Clock from "@lucide/svelte/icons/clock";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import { onDestroy } from "svelte";
  import type { Attachment } from "svelte/attachments";

  import AnnotatedText from "@/components/search/AnnotatedText.svelte";
  import BilingualDiff from "@/components/search/BilingualDiff.svelte";
  import BilingualText from "@/components/search/BilingualText.svelte";
  import DiffView from "@/components/search/DiffView.svelte";
  import {
    CopyButton,
    DiffViewToggle,
    DrawerDialog,
    EmptyState,
    ErrorAlert,
    SecondaryLocaleToggle,
    type DiffViewMode,
  } from "@/components/shared";
  import type {
    KeyHistoryEntry,
    KeyHistoryResponse,
    SecondaryText,
    VersionOption,
  } from "@/generated/types";
  import {
    buildHistoryTimelineBands,
    type AlignedHistoryBand,
    type StaggeredHistoryBand,
  } from "@/lib/history-timeline.ts";
  import { buildHelperUrl } from "@/lib/search-url.ts";
  import { buildRubyChanges, type DiffBlock } from "@/lib/text-render.ts";
  import { AsyncResource, ClipboardCopy } from "@/lib/ui.svelte.ts";

  interface Props {
    target: HistoryTarget | null;
    versions: readonly VersionOption[];
    shortSha: string;
    stacked?: boolean;
    onClose: () => void;
  }

  let { target, versions, shortSha, stacked = false, onClose }: Props = $props();
  const history = new AsyncResource<KeyHistoryResponse>();
  const clipboard = new ClipboardCopy();
  onDestroy(() => {
    history.dispose();
    clipboard.dispose();
  });

  const d = $derived(i18n.t.search.historyDrawer);
  const r = $derived(i18n.t.search.results);
  const targetKey = $derived(
    target === null
      ? null
      : `${target.channel}:${target.textSource}:${target.locale}:${target.textKey}`,
  );
  const counterpartLocale = $derived<Locale | null>(
    target === null ? null : target.locale === "CHS" ? "EN" : "CHS",
  );
  let showSecondary = $derived(target !== null && target.secondaryLocale !== null);
  let viewMode = $derived.by<DiffViewMode>(() => (void targetKey, "diff"));

  const reqKey = $derived(targetKey === null ? null : `${targetKey}:${showSecondary ? "2" : "1"}`);
  const cacheSatisfied = $derived(
    targetKey !== null &&
      (history.loadedKey === `${targetKey}:2` ||
        (!showSecondary && history.loadedKey === `${targetKey}:1`)),
  );
  const activeData = $derived(
    targetKey !== null && history.loadedKey?.startsWith(`${targetKey}:`) ? history.data : null,
  );
  const isBilingualReady = $derived(
    showSecondary && activeData !== null && history.loadedKey === `${targetKey}:2`,
  );
  const isError = $derived(!cacheSatisfied && reqKey !== null && history.isError(reqKey));
  const isLoading = $derived(!cacheSatisfied && reqKey !== null && !isError);
  const resolvedSecLocale = $derived<Locale>(
    activeData?.secondary_locale ?? counterpartLocale ?? "EN",
  );
  const bands = $derived(
    isBilingualReady && activeData !== null
      ? buildHistoryTimelineBands(
          activeData.entries,
          activeData.secondary_entries ?? [],
          versions,
          activeData.channel,
        )
      : [],
  );

  function resolveDiff(
    entry: KeyHistoryEntry,
    prev: KeyHistoryEntry | null,
  ): { readonly hasDiff: boolean; readonly blocks: readonly DiffBlock[] } {
    const raw = entry.diff_from_prev ?? [];
    const baseChanged = raw.some((b) => b.kind !== "equal");
    const hasRuby =
      prev !== null &&
      buildRubyChanges(prev.rubies, entry.rubies, {
        oldText: prev.text,
        newText: entry.text,
        baseTextChanged: baseChanged,
      }).length > 0;
    const blocks =
      raw.length > 0
        ? raw
        : hasRuby
          ? entry.text.split("\n").map((text) => ({ kind: "equal" as const, text }))
          : [];
    return { hasDiff: baseChanged || hasRuby, blocks };
  }

  const toSecondaryText = (e: KeyHistoryEntry): SecondaryText => ({
    doc_id: e.doc_id,
    text: e.text,
    rubies: e.rubies,
    version_spans: e.version_spans,
    pair_first_seen: e.pair_first_seen,
  });

  const hasAnyDiff = $derived.by(() => {
    if (activeData === null) return false;
    const lists = isBilingualReady
      ? [activeData.entries, activeData.secondary_entries ?? []]
      : [activeData.entries];
    return lists.some((list) => list.some((e, i) => resolveDiff(e, list[i + 1] ?? null).hasDiff));
  });

  const attachHistory = history.attach(() => {
    if (target === null || reqKey === null || cacheSatisfied) return null;
    const url = buildHelperUrl(
      "/_internal/text/key-history",
      {
        text_key: target.textKey,
        text_source: target.textSource,
        locale: target.locale,
        channel: target.channel,
        secondary: showSecondary ? "1" : undefined,
      },
      shortSha,
    );
    return {
      key: reqKey,
      fetch: async (signal) => {
        const res = await fetch(url, { headers: { Accept: "application/json" }, signal });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return (await res.json()) as KeyHistoryResponse;
      },
    };
  });

  const resetScroll: Attachment<HTMLDivElement> = (el) => {
    if (targetKey !== null) {
      el.scrollTop = 0;
      clipboard.reset();
    }
  };

  function handleClose(): void {
    history.errorKey = null;
    history.abort();
    clipboard.reset();
    if (target !== null) onClose();
  }
</script>

{#snippet channelBadge(channel: Channel)}
  {#if channel === "BETA"}
    <StatusBadge
      tone="beta"
      mono={i18n.lang === "en"}
      lang={i18n.lang === "en" ? "en" : undefined}
      class="py-0.5 text-xs"
    >
      {i18n.t.channels.BETA}
    </StatusBadge>
  {:else}
    <Badge
      variant="default"
      class={i18n.lang === "en" ? "font-mono" : undefined}
      lang={i18n.lang === "en" ? "en" : undefined}
    >
      {i18n.t.channels.REL}
    </Badge>
  {/if}
{/snippet}

{#snippet changeBadge(kind: string | undefined, className = "py-0.5 text-xs")}
  {#if kind === "added" || kind === "modified"}
    <StatusBadge tone={kind === "added" ? "add" : "mod"} class={className}>
      {kind === "added" ? i18n.t.search.results.changeAdded : i18n.t.search.results.changeModified}
    </StatusBadge>
  {/if}
{/snippet}

{#snippet sourceBadges(textSource: TextSource, locale: Locale, channel: Channel)}
  <Badge variant="secondary" class="font-mono" lang="en">{textSource}</Badge>
  <Badge variant="outline" class="font-mono" lang="en">{locale}</Badge>
  {@render channelBadge(channel)}
{/snippet}

{#snippet drawerCloseBtn(label: string, cls = "size-8")}
  <form method="dialog" class="shrink-0">
    <button
      type="submit"
      data-variant="ghost"
      aria-label={label}
      title={label}
      class={cn("ui-icon-btn", cls)}
    >
      <X class="size-4" aria-hidden="true" />
    </button>
  </form>
{/snippet}

{#snippet copyBtn(copyId: string, locale: Locale, textToCopy: string)}
  <CopyButton
    copied={clipboard.isCopied(copyId)}
    onclick={() => void clipboard.copy(copyId, textToCopy)}
    label={i18n.fmt(r.copyLocaleText, { locale })}
    copiedLabel={r.copiedText}
    variant="ghost"
    class="rounded-sm"
  />
{/snippet}

{#snippet versionMeta(entry: KeyHistoryEntry, localeBadge: Locale | null)}
  {const diffFirstSeen = $derived(
    Boolean(entry.value_first_seen && entry.value_first_seen !== entry.pair_first_seen),
  )}
  <div class="flex flex-wrap items-center gap-2">
    {#if localeBadge !== null}<span lang="en" class="ui-meta font-medium">{localeBadge}</span>{/if}
    {#if diffFirstSeen}
      <span
        class="ui-chip rounded-md border-primary/30 bg-accent/50 font-mono text-xs font-semibold text-accent-foreground"
      >
        {i18n.fmt(d.textFirstSeen, { version: entry.value_first_seen ?? "" })}
      </span>
    {/if}
    <span
      class={cn(
        "inline-flex items-center gap-1 font-mono text-xs",
        diffFirstSeen ? "text-muted-foreground" : "font-semibold text-foreground",
      )}
    >
      <Clock class={cn("size-3", !diffFirstSeen && "text-muted-foreground")} aria-hidden="true" />
      <span>
        {diffFirstSeen
          ? i18n.fmt(d.keyFirstSeen, { version: entry.pair_first_seen })
          : entry.pair_first_seen}
      </span>
    </span>
    {#if entry.version_spans.trim() && entry.version_spans !== entry.pair_first_seen}
      <span class="ui-meta">{i18n.fmt(d.spansLabel, { spans: entry.version_spans })}</span>
    {/if}
  </div>
{/snippet}

{#snippet latestBadges(entry: KeyHistoryEntry)}
  {#if entry.in_latest_rel}<Badge variant="secondary">{d.latestRel}</Badge>{/if}
  {#if entry.in_latest_beta}<StatusBadge tone="beta" class="py-0.5 text-xs">
      {d.latestBeta}
    </StatusBadge>{/if}
{/snippet}

{#snippet notPresentNotice(locale: Locale, compact = false)}
  <EmptyState
    compact
    message={i18n.fmt(d.notPresentInLocale, { locale })}
    class={cn("min-w-0 border-border-subtle italic", compact && "px-3.5 py-2.5")}
  />
{/snippet}

{#snippet timelineEntry(
  entry: KeyHistoryEntry,
  prev: KeyHistoryEntry | null,
  locale: Locale,
  copyId: string,
  showLocale: boolean,
)}
  {const diffInfo = $derived(resolveDiff(entry, prev))}
  {const lang = $derived(locale === "CHS" ? "zh-Hans" : "en")}
  <article class="ui-panel-subtle flex flex-col gap-2.5 p-3.5">
    <div class="flex flex-wrap items-center justify-between gap-2">
      {@render versionMeta(entry, showLocale ? locale : null)}
      <div class="flex flex-wrap items-center gap-1.5">
        {@render latestBadges(entry)}
        {@render copyBtn(copyId, locale, entry.text)}
      </div>
    </div>
    {#if viewMode === "diff" && diffInfo.hasDiff}
      <DiffView
        blocks={diffInfo.blocks}
        text={entry.text}
        rubies={entry.rubies}
        oldRubies={prev?.rubies}
        oldText={prev?.text}
        {lang}
      />
    {:else}
      <div {lang} class="text-sm leading-relaxed text-foreground">
        <AnnotatedText text={entry.text} rubies={entry.rubies} />
      </div>
    {/if}
  </article>
{/snippet}

{#snippet alignedBand(band: AlignedHistoryBand, priLoc: Locale, secLoc: Locale)}
  {const exact = $derived(
    band.exactSpanMatch &&
      (band.primary.value_first_seen ?? null) === (band.secondary.value_first_seen ?? null),
  )}
  {const pDiff = $derived(resolveDiff(band.primary, band.primaryPrev))}
  {const sDiff = $derived(resolveDiff(band.secondary, band.secondaryPrev))}
  {const sides = $derived([
    [band.primary, band.primaryPrev, priLoc, "primary", false],
    [band.secondary, band.secondaryPrev, secLoc, "secondary", true],
  ] as const)}
  {const sharedProps = $derived({
    primaryLocale: priLoc,
    primaryText: band.primary.text,
    primaryRubies: band.primary.rubies,
    secondaryLocale: secLoc,
    secondary: toSecondaryText(band.secondary),
    showLocaleHeaders: exact,
    copiedSlot: (clipboard.isCopied(`${band.id}:primary`)
      ? "primary"
      : clipboard.isCopied(`${band.id}:secondary`)
        ? "secondary"
        : null) as "primary" | "secondary" | null,
    onCopyText: (slot: "primary" | "secondary", text: string) =>
      void clipboard.copy(`${band.id}:${slot}`, text),
  })}
  <article
    class={cn(
      "ui-panel-subtle p-4",
      exact ? "flex flex-col gap-2.5" : "hidden md:flex md:flex-col md:gap-2.5",
    )}
  >
    {#if exact}
      <div class="flex flex-wrap items-center justify-between gap-2">
        {@render versionMeta(band.primary, null)}
        <div class="flex flex-wrap items-center gap-1.5">{@render latestBadges(band.primary)}</div>
      </div>
    {:else}
      <div class="grid grid-cols-2 border-b border-border-subtle pb-2.5">
        {#each sides as [entry, , loc, slot, isSec] (slot)}
          <div
            class={cn(
              "flex min-w-0 flex-wrap items-center justify-between gap-2",
              isSec ? "border-l border-border-subtle pl-4" : "pr-4 pl-2",
            )}
          >
            {@render versionMeta(entry, loc)}
            <div class="flex flex-wrap items-center gap-1.5">
              {@render latestBadges(entry)}{@render copyBtn(`${band.id}:${slot}`, loc, entry.text)}
            </div>
          </div>
        {/each}
      </div>
    {/if}
    {#if viewMode === "diff" && (pDiff.hasDiff || sDiff.hasDiff)}
      <BilingualDiff
        {...sharedProps}
        primaryOldRubies={band.primaryPrev?.rubies}
        primaryOldText={band.primaryPrev?.text}
        primaryDiff={pDiff.blocks}
        secondaryDiffOverride={sDiff.blocks}
        secondaryOldRubies={band.secondaryPrev?.rubies}
        secondaryOldText={band.secondaryPrev?.text}
      />
    {:else}
      <BilingualText {...sharedProps} collapsible={false} />
    {/if}
  </article>
  {#if !exact}
    <div class="flex flex-col gap-2.5 md:hidden">
      {#each sides as [entry, prev, loc, slot] (slot)}{@render timelineEntry(
          entry,
          prev,
          loc,
          `${band.id}:m:${slot}`,
          true,
        )}{/each}
    </div>
  {/if}
{/snippet}

{#snippet staggeredBand(band: StaggeredHistoryBand, priLoc: Locale, secLoc: Locale)}
  <div class="hidden md:grid md:grid-cols-2 md:items-start md:gap-3">
    {#each [[band.primaryItems, band.secondaryItems.length, priLoc, "p"], [band.secondaryItems, band.primaryItems.length, secLoc, "s"]] as const as [items, otherCount, loc, tag] (tag)}
      {#if items.length === 0}
        {@render notPresentNotice(loc)}
      {:else}
        <div
          class={items.length === 1 && otherCount > 1
            ? "min-w-0 md:sticky md:top-0"
            : "flex min-w-0 flex-col gap-2.5"}
        >
          {#each items as item (`${tag}-${item.sourceIndex}-${item.entry.doc_id}`)}
            {@render timelineEntry(
              item.entry,
              item.prevEntry,
              loc,
              `${band.id}:${tag}:${item.sourceIndex}`,
              true,
            )}
          {/each}
        </div>
      {/if}
    {/each}
  </div>
  <div class="flex flex-col gap-2.5 md:hidden">
    {#each band.chronological as item (`m-${item.side}-${item.sourceIndex}-${item.entry.doc_id}`)}
      {@render timelineEntry(
        item.entry,
        item.prevEntry,
        item.side === "primary" ? priLoc : secLoc,
        `${band.id}:m:${item.side}:${item.sourceIndex}`,
        true,
      )}
    {/each}
    {#if band.primaryItems.length === 0 || band.secondaryItems.length === 0}
      {@render notPresentNotice(band.primaryItems.length === 0 ? priLoc : secLoc, true)}
    {/if}
  </div>
{/snippet}

<DrawerDialog
  open={target !== null}
  onClose={handleClose}
  ariaLabelledBy="key-history-drawer-title"
  {stacked}
  class={showSecondary ? "max-w-5xl xl:max-w-6xl" : "max-w-2xl"}
>
  <span class="sr-only" role="status" aria-live="polite">
    {clipboard.copiedId !== null ? r.copiedText : ""}
  </span>

  <div class="ui-drawer-hdr">
    <div class="flex min-w-0 flex-col gap-1.5">
      <h2 id="key-history-drawer-title" class="text-base font-semibold tracking-tight">
        {d.title}
      </h2>
      {#if target !== null}
        <div class="flex flex-wrap items-center gap-1.5">
          {@render sourceBadges(target.textSource, target.locale, target.channel)}
          <code lang="en" title={target.textKey} class="ui-meta truncate">{target.textKey}</code>
        </div>
      {/if}
    </div>
    <div class="flex shrink-0 flex-wrap items-center gap-2">
      {#if counterpartLocale !== null}
        <SecondaryLocaleToggle
          {counterpartLocale}
          active={showSecondary}
          size="sm"
          loading={showSecondary && isLoading && activeData !== null}
          onclick={() => {
            history.errorKey = null;
            showSecondary = !showSecondary;
          }}
        />
      {/if}
      {#if hasAnyDiff}<DiffViewToggle
          value={viewMode}
          latestLabel={d.snapshotText}
          onchange={(next) => (viewMode = next)}
        />{/if}
      {@render drawerCloseBtn(d.close)}
    </div>
  </div>

  <div {@attach attachHistory} {@attach resetScroll} class="ui-drawer-body">
    {#if isLoading && activeData === null}
      <div class="flex items-center gap-2 py-8 text-sm text-muted-foreground">
        <LoaderCircle class="size-4 animate-spin" aria-hidden="true" /><span>{d.loading}</span>
      </div>
    {:else if isError && activeData === null}
      <ErrorAlert message={d.error} onRetry={history.retry} />
    {:else if activeData !== null}
      {#if isError}<ErrorAlert
          compact
          message={d.error}
          onRetry={history.retry}
          class="mb-3"
        />{/if}
      {#if isBilingualReady ? bands.length === 0 : activeData.entries.length === 0}
        <p class="py-8 text-sm text-muted-foreground">{d.empty}</p>
      {:else if isBilingualReady}
        <div class="flex flex-col gap-3">
          {#each bands as band (band.id)}
            {#if band.kind === "aligned"}
              {@render alignedBand(band, activeData.locale, resolvedSecLocale)}
            {:else}
              {@render staggeredBand(band, activeData.locale, resolvedSecLocale)}
            {/if}
          {/each}
        </div>
      {:else}
        <div class="flex flex-col gap-3">
          {#each activeData.entries as entry, idx (`${entry.doc_id}-${idx}`)}
            {@render timelineEntry(
              entry,
              activeData.entries[idx + 1] ?? null,
              activeData.locale,
              `single:${idx}:${entry.doc_id}`,
              false,
            )}
          {/each}
        </div>
      {/if}
    {/if}
  </div>
</DrawerDialog>
