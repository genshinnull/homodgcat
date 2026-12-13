<script lang="ts" module>
  import type { Channel, Locale, TextSource } from "@/lib/search-url.ts";

  export interface HistoryTarget {
    readonly textKey: string;
    readonly textSource: TextSource;
    readonly locale: Locale;
    readonly secondaryLocale: Locale | null;
    readonly channel: Channel;
  }
</script>

<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import CircleX from "@lucide/svelte/icons/circle-x";
  import Clock from "@lucide/svelte/icons/clock";
  import Copy from "@lucide/svelte/icons/copy";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import X from "@lucide/svelte/icons/x";
  import { onDestroy } from "svelte";
  import type { Attachment } from "svelte/attachments";

  import AnnotatedText from "@/components/search/AnnotatedText.svelte";
  import BilingualDiff from "@/components/search/BilingualDiff.svelte";
  import BilingualText from "@/components/search/BilingualText.svelte";
  import DiffView from "@/components/search/DiffView.svelte";
  import { Badge } from "@/components/ui/badge";
  import { Button } from "@/components/ui/button";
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
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import { buildHelperUrl } from "@/lib/search-url.ts";
  import { buildRubyChanges, type DiffBlock, type RubyChangeEntry } from "@/lib/text-render.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    target: HistoryTarget | null;
    versions: readonly VersionOption[];
    shortSha: string;
    stacked?: boolean;
    onClose: () => void;
  }

  interface HistoryCacheEntry {
    readonly key: string;
    readonly includesSecondary: boolean;
    readonly data: KeyHistoryResponse;
  }

  let { target, versions, shortSha, stacked = false, onClose }: Props = $props();

  let pointerDownOutside = false;
  let historyCache = $state<HistoryCacheEntry | null>(null);
  let fetchErrorUrl = $state<string | null>(null);
  let retryCounter = $state(0);
  let copyTimer: ReturnType<typeof setTimeout> | null = null;
  let scrollContainer: HTMLDivElement | null = null;
  let destroyed = false;

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));

  const targetKey = $derived(
    target === null
      ? null
      : `${target.channel}:${target.textSource}:${target.locale}:${target.textKey}`,
  );
  const counterpartLocale = $derived<Locale | null>(
    target === null ? null : target.locale === "CHS" ? "EN" : "CHS",
  );

  let showSecondary = $derived(target !== null && target.secondaryLocale !== null);
  let viewMode = $derived.by<"diff" | "latest">(() => {
    void targetKey;
    return "diff";
  });
  let copiedId = $derived.by<string | null>(() => {
    void targetKey;
    return null;
  });

  const activeFetchRequest = $derived.by(() => {
    void retryCounter;
    if (target === null || targetKey === null) {
      return null;
    }
    const cacheSatisfied =
      historyCache !== null &&
      historyCache.key === targetKey &&
      (!showSecondary || historyCache.includesSecondary);
    if (cacheSatisfied) {
      return null;
    }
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
    return { url, key: targetKey, includesSecondary: showSecondary };
  });

  const activeData = $derived(
    targetKey !== null && historyCache !== null && historyCache.key === targetKey
      ? historyCache.data
      : null,
  );
  const isBilingualReady = $derived(
    showSecondary &&
      activeData !== null &&
      historyCache !== null &&
      historyCache.key === targetKey &&
      historyCache.includesSecondary,
  );
  const isError = $derived(activeFetchRequest !== null && fetchErrorUrl === activeFetchRequest.url);
  const isLoading = $derived(activeFetchRequest !== null && !isError);

  const resolvedSecondaryLocale = $derived<Locale>(
    activeData?.secondary_locale ?? counterpartLocale ?? "EN",
  );

  const timelineBands = $derived.by(() => {
    if (!isBilingualReady || activeData === null) {
      return [];
    }
    return buildHistoryTimelineBands(
      activeData.entries,
      activeData.secondary_entries ?? [],
      versions,
      activeData.channel,
    );
  });

  const hasAnyVisibleDiff = $derived.by(() => {
    if (activeData === null) {
      return false;
    }
    for (let i = 0; i < activeData.entries.length; i += 1) {
      if (entryHasAnyDiff(activeData.entries[i]!, activeData.entries[i + 1] ?? null)) {
        return true;
      }
    }
    if (isBilingualReady) {
      const secEntries = activeData.secondary_entries ?? [];
      for (let i = 0; i < secEntries.length; i += 1) {
        if (entryHasAnyDiff(secEntries[i]!, secEntries[i + 1] ?? null)) {
          return true;
        }
      }
    }
    return false;
  });

  onDestroy(() => {
    destroyed = true;
    if (copyTimer !== null) {
      clearTimeout(copyTimer);
      copyTimer = null;
    }
  });

  function entryHasTextDiff(entry: KeyHistoryEntry): boolean {
    return (entry.diff_from_prev ?? []).some((block) => block.kind !== "equal");
  }

  function getEntryRubyChanges(
    entry: KeyHistoryEntry,
    prevEntry: KeyHistoryEntry | null,
  ): readonly RubyChangeEntry[] {
    if (prevEntry === null) {
      return [];
    }
    return buildRubyChanges(prevEntry.rubies, entry.rubies, {
      oldText: prevEntry.text,
      newText: entry.text,
      baseTextChanged: entryHasTextDiff(entry),
    });
  }

  function entryHasAnyDiff(entry: KeyHistoryEntry, prevEntry: KeyHistoryEntry | null): boolean {
    return entryHasTextDiff(entry) || getEntryRubyChanges(entry, prevEntry).length > 0;
  }

  function resolveEntryDiffBlocks(
    entry: KeyHistoryEntry,
    prevEntry: KeyHistoryEntry | null,
  ): readonly DiffBlock[] {
    const raw = entry.diff_from_prev ?? [];
    if (raw.length > 0) {
      return raw;
    }
    if (prevEntry !== null && getEntryRubyChanges(entry, prevEntry).length > 0) {
      return entry.text.split("\n").map((line) => ({ kind: "equal" as const, text: line }));
    }
    return [];
  }

  function toSecondaryText(entry: KeyHistoryEntry): SecondaryText {
    return {
      doc_id: entry.doc_id,
      text: entry.text,
      rubies: entry.rubies,
      version_spans: entry.version_spans,
      pair_first_seen: entry.pair_first_seen,
    };
  }

  async function copyToClipboard(id: string, value: string): Promise<void> {
    if (typeof navigator === "undefined" || !navigator.clipboard?.writeText) {
      return;
    }
    try {
      await navigator.clipboard.writeText(value);
      if (destroyed) {
        return;
      }
      copiedId = id;
      if (copyTimer !== null) {
        clearTimeout(copyTimer);
      }
      copyTimer = setTimeout(() => {
        copiedId = null;
        copyTimer = null;
      }, 1800);
    } catch {
      return;
    }
  }

  const syncHistoryFetch: Attachment<HTMLDialogElement> = () => {
    const req = activeFetchRequest;
    if (req === null) {
      return;
    }
    const controller = new AbortController();
    void fetch(req.url, {
      headers: { Accept: "application/json" },
      signal: controller.signal,
    })
      .then(async (response) => {
        if (!response.ok) {
          throw new Error(`HTTP ${response.status}`);
        }
        return (await response.json()) as KeyHistoryResponse;
      })
      .then((data) => {
        if (!controller.signal.aborted) {
          fetchErrorUrl = null;
          historyCache = {
            key: req.key,
            includesSecondary: req.includesSecondary,
            data,
          };
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          fetchErrorUrl = req.url;
        }
      });
    return () => {
      controller.abort();
    };
  };

  const syncDialogModal: Attachment<HTMLDialogElement> = (dialog) => {
    if (target !== null) {
      if (!dialog.open) {
        dialog.showModal();
        if (scrollContainer !== null) {
          scrollContainer.scrollTop = 0;
        }
      }
    } else if (dialog.open) {
      dialog.close();
    }
  };

  function isPointOutsideRect(clientX: number, clientY: number, rect: DOMRect): boolean {
    return (
      clientX < rect.left || clientX > rect.right || clientY < rect.top || clientY > rect.bottom
    );
  }

  function handleDialogClose(event: Event & { currentTarget: HTMLDialogElement }): void {
    event.currentTarget.returnValue = "";
    fetchErrorUrl = null;
    copiedId = null;
    if (copyTimer !== null) {
      clearTimeout(copyTimer);
      copyTimer = null;
    }
    if (target !== null) {
      onClose();
    }
  }

  function handleRetry(): void {
    fetchErrorUrl = null;
    retryCounter += 1;
  }

  function handleBackdropPointerDown(
    event: PointerEvent & { currentTarget: HTMLDialogElement },
  ): void {
    if ("closedBy" in HTMLDialogElement.prototype) {
      pointerDownOutside = false;
      return;
    }
    const dialog = event.currentTarget;
    pointerDownOutside =
      event.target === dialog &&
      isPointOutsideRect(event.clientX, event.clientY, dialog.getBoundingClientRect());
  }

  function handleBackdropPointerUp(
    event: PointerEvent & { currentTarget: HTMLDialogElement },
  ): void {
    if (!pointerDownOutside || "closedBy" in HTMLDialogElement.prototype) {
      pointerDownOutside = false;
      return;
    }
    const dialog = event.currentTarget;
    const outside =
      event.target === dialog &&
      isPointOutsideRect(event.clientX, event.clientY, dialog.getBoundingClientRect());
    pointerDownOutside = false;
    if (outside && dialog.open) {
      dialog.close();
    }
  }
</script>

{#snippet renderCopyButton(copyId: string, locale: Locale, textToCopy: string)}
  {@const isCopied = copiedId === copyId}
  {@const copyLabel = formatMessage(t.search.results.copyLocaleText, { locale })}
  <button
    type="button"
    onclick={() => void copyToClipboard(copyId, textToCopy)}
    aria-label={copyLabel}
    title={isCopied ? t.search.results.copiedText : copyLabel}
    class="inline-flex size-6 shrink-0 items-center justify-center rounded-sm text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
  >
    {#if isCopied}
      <Check class="size-3 text-diff-add-foreground" aria-hidden="true" />
    {:else}
      <Copy class="size-3" aria-hidden="true" />
    {/if}
  </button>
{/snippet}

{#snippet renderVersionMeta(entry: KeyHistoryEntry, localeBadge: Locale | null)}
  {@const hasDistinctValueDebut =
    Boolean(entry.value_first_seen) && entry.value_first_seen !== entry.pair_first_seen}
  <div class="flex flex-wrap items-center gap-2">
    {#if localeBadge !== null}
      <span lang="en" class="font-mono text-xs font-medium text-muted-foreground">
        {localeBadge}
      </span>
    {/if}
    {#if hasDistinctValueDebut && entry.value_first_seen}
      <span
        class="inline-flex items-center gap-1 rounded-md border border-primary/30 bg-accent/50 px-1.5 py-px font-mono text-xs font-semibold text-accent-foreground"
      >
        {formatMessage(t.search.historyDrawer.textFirstSeen, { version: entry.value_first_seen })}
      </span>
      <span class="inline-flex items-center gap-1 font-mono text-xs text-muted-foreground">
        <Clock class="size-3" aria-hidden="true" />
        <span>
          {formatMessage(t.search.historyDrawer.keyFirstSeen, { version: entry.pair_first_seen })}
        </span>
      </span>
    {:else}
      <span class="inline-flex items-center gap-1 font-mono text-xs font-semibold text-foreground">
        <Clock class="size-3 text-muted-foreground" aria-hidden="true" />
        <span>{entry.pair_first_seen}</span>
      </span>
    {/if}
    {#if entry.version_spans.trim().length > 0 && entry.version_spans !== entry.pair_first_seen}
      <span class="font-mono text-xs text-muted-foreground">
        {formatMessage(t.search.historyDrawer.spansLabel, { spans: entry.version_spans })}
      </span>
    {/if}
  </div>
{/snippet}

{#snippet renderLatestBadges(entry: KeyHistoryEntry)}
  {#if entry.in_latest_rel}
    <Badge variant="secondary">{t.search.historyDrawer.latestRel}</Badge>
  {/if}
  {#if entry.in_latest_beta}
    <span
      class="inline-flex items-center rounded-full border border-beta-channel-border bg-beta-channel px-2 py-0.5 text-xs font-medium text-beta-channel-foreground"
    >
      {t.search.historyDrawer.latestBeta}
    </span>
  {/if}
{/snippet}

{#snippet renderTimelineEntry(
  entry: KeyHistoryEntry,
  prevEntry: KeyHistoryEntry | null,
  entryLocale: Locale,
  copyId: string,
  showLocaleBadge: boolean,
)}
  {@const hasDiff = entryHasAnyDiff(entry, prevEntry)}
  {@const diffBlocks = resolveEntryDiffBlocks(entry, prevEntry)}
  {@const entryLang = entryLocale === "CHS" ? "zh-Hans" : "en"}
  <article
    class="flex flex-col gap-2.5 rounded-lg border border-border-subtle bg-surface-subtle p-3.5"
  >
    <div class="flex flex-wrap items-center justify-between gap-2">
      {@render renderVersionMeta(entry, showLocaleBadge ? entryLocale : null)}
      <div class="flex flex-wrap items-center gap-1.5">
        {@render renderLatestBadges(entry)}
        {@render renderCopyButton(copyId, entryLocale, entry.text)}
      </div>
    </div>

    {#if viewMode === "diff" && hasDiff}
      <DiffView
        blocks={diffBlocks}
        text={entry.text}
        rubies={entry.rubies}
        oldRubies={prevEntry?.rubies}
        oldText={prevEntry?.text}
        lang={entryLang}
      />
    {:else}
      <div lang={entryLang} class="text-sm leading-relaxed text-foreground">
        <AnnotatedText text={entry.text} rubies={entry.rubies} />
      </div>
    {/if}
  </article>
{/snippet}

{#snippet renderAlignedBand(
  band: AlignedHistoryBand,
  primaryLocale: Locale,
  secondaryLocale: Locale,
)}
  {@const primaryHasDiff = entryHasAnyDiff(band.primary, band.primaryPrev)}
  {@const secondaryHasDiff = entryHasAnyDiff(band.secondary, band.secondaryPrev)}
  {@const bandHasDiff = primaryHasDiff || secondaryHasDiff}
  {@const primaryDiffBlocks = resolveEntryDiffBlocks(band.primary, band.primaryPrev)}
  {@const secondaryDiffBlocks = resolveEntryDiffBlocks(band.secondary, band.secondaryPrev)}
  {@const primaryCopyId = `${band.id}:primary`}
  {@const secondaryCopyId = `${band.id}:secondary`}
  {@const activeCopiedSlot =
    copiedId === primaryCopyId ? "primary" : copiedId === secondaryCopyId ? "secondary" : null}
  {#if band.exactSpanMatch && (band.primary.value_first_seen ?? null) === (band.secondary.value_first_seen ?? null)}
    <article
      class="flex flex-col gap-2.5 rounded-lg border border-border-subtle bg-surface-subtle p-4"
    >
      <div class="flex flex-wrap items-center justify-between gap-2">
        {@render renderVersionMeta(band.primary, null)}
        <div class="flex flex-wrap items-center gap-1.5">
          {@render renderLatestBadges(band.primary)}
        </div>
      </div>

      {#if viewMode === "diff" && bandHasDiff}
        <BilingualDiff
          {primaryLocale}
          primaryText={band.primary.text}
          primaryRubies={band.primary.rubies}
          primaryOldRubies={band.primaryPrev?.rubies}
          primaryOldText={band.primaryPrev?.text}
          primaryDiff={primaryDiffBlocks}
          {secondaryLocale}
          secondary={toSecondaryText(band.secondary)}
          secondaryDiffOverride={secondaryDiffBlocks}
          secondaryOldRubies={band.secondaryPrev?.rubies}
          secondaryOldText={band.secondaryPrev?.text}
          showLocaleHeaders={true}
          copiedSlot={activeCopiedSlot}
          onCopyText={(slot, text) => void copyToClipboard(`${band.id}:${slot}`, text)}
        />
      {:else}
        <BilingualText
          {primaryLocale}
          primaryText={band.primary.text}
          primaryRubies={band.primary.rubies}
          {secondaryLocale}
          secondary={toSecondaryText(band.secondary)}
          showLocaleHeaders={true}
          collapsible={false}
          copiedSlot={activeCopiedSlot}
          onCopyText={(slot, text) => void copyToClipboard(`${band.id}:${slot}`, text)}
        />
      {/if}
    </article>
  {:else}
    <article
      class="hidden rounded-lg border border-border-subtle bg-surface-subtle p-4 md:flex md:flex-col md:gap-2.5"
    >
      <div class="grid grid-cols-2 border-b border-border-subtle pb-2.5">
        <div class="flex min-w-0 flex-wrap items-center justify-between gap-2 pr-4 pl-2">
          {@render renderVersionMeta(band.primary, primaryLocale)}
          <div class="flex flex-wrap items-center gap-1.5">
            {@render renderLatestBadges(band.primary)}
            {@render renderCopyButton(primaryCopyId, primaryLocale, band.primary.text)}
          </div>
        </div>
        <div
          class="flex min-w-0 flex-wrap items-center justify-between gap-2 border-l border-border-subtle pl-4"
        >
          {@render renderVersionMeta(band.secondary, secondaryLocale)}
          <div class="flex flex-wrap items-center gap-1.5">
            {@render renderLatestBadges(band.secondary)}
            {@render renderCopyButton(secondaryCopyId, secondaryLocale, band.secondary.text)}
          </div>
        </div>
      </div>

      {#if viewMode === "diff" && bandHasDiff}
        <BilingualDiff
          {primaryLocale}
          primaryText={band.primary.text}
          primaryRubies={band.primary.rubies}
          primaryOldRubies={band.primaryPrev?.rubies}
          primaryOldText={band.primaryPrev?.text}
          primaryDiff={primaryDiffBlocks}
          {secondaryLocale}
          secondary={toSecondaryText(band.secondary)}
          secondaryDiffOverride={secondaryDiffBlocks}
          secondaryOldRubies={band.secondaryPrev?.rubies}
          secondaryOldText={band.secondaryPrev?.text}
          showLocaleHeaders={false}
          copiedSlot={activeCopiedSlot}
          onCopyText={(slot, text) => void copyToClipboard(`${band.id}:${slot}`, text)}
        />
      {:else}
        <BilingualText
          {primaryLocale}
          primaryText={band.primary.text}
          primaryRubies={band.primary.rubies}
          {secondaryLocale}
          secondary={toSecondaryText(band.secondary)}
          showLocaleHeaders={false}
          collapsible={false}
          copiedSlot={activeCopiedSlot}
          onCopyText={(slot, text) => void copyToClipboard(`${band.id}:${slot}`, text)}
        />
      {/if}
    </article>

    <div class="flex flex-col gap-2.5 md:hidden">
      {@render renderTimelineEntry(
        band.primary,
        band.primaryPrev,
        primaryLocale,
        `${band.id}:m:primary`,
        true,
      )}
      {@render renderTimelineEntry(
        band.secondary,
        band.secondaryPrev,
        secondaryLocale,
        `${band.id}:m:secondary`,
        true,
      )}
    </div>
  {/if}
{/snippet}

{#snippet renderStaggeredBand(
  band: StaggeredHistoryBand,
  primaryLocale: Locale,
  secondaryLocale: Locale,
)}
  <div class="hidden md:grid md:grid-cols-2 md:items-start md:gap-3">
    {#if band.primaryItems.length === 0}
      <div
        class="min-w-0 rounded-lg border border-dashed border-border-subtle bg-surface-subtle/50 px-4 py-6 text-center text-xs text-muted-foreground italic"
      >
        {formatMessage(t.search.historyDrawer.notPresentInLocale, { locale: primaryLocale })}
      </div>
    {:else if band.primaryItems.length === 1 && band.secondaryItems.length > 1}
      {@const item = band.primaryItems[0]!}
      <div class="min-w-0 md:sticky md:top-0">
        {@render renderTimelineEntry(
          item.entry,
          item.prevEntry,
          primaryLocale,
          `${band.id}:p:${item.sourceIndex}`,
          true,
        )}
      </div>
    {:else}
      <div class="flex min-w-0 flex-col gap-2.5">
        {#each band.primaryItems as item (`p-${item.sourceIndex}-${item.entry.doc_id}`)}
          {@render renderTimelineEntry(
            item.entry,
            item.prevEntry,
            primaryLocale,
            `${band.id}:p:${item.sourceIndex}`,
            true,
          )}
        {/each}
      </div>
    {/if}

    {#if band.secondaryItems.length === 0}
      <div
        class="min-w-0 rounded-lg border border-dashed border-border-subtle bg-surface-subtle/50 px-4 py-6 text-center text-xs text-muted-foreground italic"
      >
        {formatMessage(t.search.historyDrawer.notPresentInLocale, { locale: secondaryLocale })}
      </div>
    {:else if band.secondaryItems.length === 1 && band.primaryItems.length > 1}
      {@const item = band.secondaryItems[0]!}
      <div class="min-w-0 md:sticky md:top-0">
        {@render renderTimelineEntry(
          item.entry,
          item.prevEntry,
          secondaryLocale,
          `${band.id}:s:${item.sourceIndex}`,
          true,
        )}
      </div>
    {:else}
      <div class="flex min-w-0 flex-col gap-2.5">
        {#each band.secondaryItems as item (`s-${item.sourceIndex}-${item.entry.doc_id}`)}
          {@render renderTimelineEntry(
            item.entry,
            item.prevEntry,
            secondaryLocale,
            `${band.id}:s:${item.sourceIndex}`,
            true,
          )}
        {/each}
      </div>
    {/if}
  </div>

  <div class="flex flex-col gap-2.5 md:hidden">
    {#each band.chronological as item (`m-${item.side}-${item.sourceIndex}-${item.entry.doc_id}`)}
      {@const itemLocale = item.side === "primary" ? primaryLocale : secondaryLocale}
      {@render renderTimelineEntry(
        item.entry,
        item.prevEntry,
        itemLocale,
        `${band.id}:m:${item.side}:${item.sourceIndex}`,
        true,
      )}
    {/each}
    {#if band.primaryItems.length === 0}
      <div
        class="rounded-lg border border-dashed border-border-subtle bg-surface-subtle/50 px-3.5 py-2.5 text-center text-xs text-muted-foreground italic"
      >
        {formatMessage(t.search.historyDrawer.notPresentInLocale, { locale: primaryLocale })}
      </div>
    {:else if band.secondaryItems.length === 0}
      <div
        class="rounded-lg border border-dashed border-border-subtle bg-surface-subtle/50 px-3.5 py-2.5 text-center text-xs text-muted-foreground italic"
      >
        {formatMessage(t.search.historyDrawer.notPresentInLocale, { locale: secondaryLocale })}
      </div>
    {/if}
  </div>
{/snippet}

<dialog
  {@attach syncDialogModal}
  {@attach syncHistoryFetch}
  aria-labelledby="key-history-drawer-title"
  closedby="any"
  onclose={handleDialogClose}
  onpointerdown={handleBackdropPointerDown}
  onpointerup={handleBackdropPointerUp}
  class={cn(
    "m-0 ml-auto h-dvh max-h-dvh w-full flex-col overflow-hidden border-l border-border bg-card p-0 text-foreground open:flex",
    showSecondary ? "max-w-5xl xl:max-w-6xl" : "max-w-2xl",
    stacked && "drawer-stacked",
  )}
>
  <span class="sr-only" role="status" aria-live="polite">
    {copiedId !== null ? t.search.results.copiedText : ""}
  </span>

  <div class="flex flex-wrap items-start justify-between gap-3 border-b border-border px-5 py-4">
    <div class="flex min-w-0 flex-col gap-1.5">
      <h1 id="key-history-drawer-title" class="text-base font-semibold tracking-tight">
        {t.search.historyDrawer.title}
      </h1>
      {#if target !== null}
        <div class="flex flex-wrap items-center gap-1.5">
          <Badge variant="secondary" class="font-mono" lang="en">{target.textSource}</Badge>
          <Badge variant="outline" class="font-mono" lang="en">{target.locale}</Badge>
          {#if target.channel === "BETA"}
            <span
              lang={uiLang === "en" ? "en" : undefined}
              class={uiLang === "en"
                ? "inline-flex items-center rounded-full border border-beta-channel-border bg-beta-channel px-2 py-0.5 font-mono text-xs font-medium text-beta-channel-foreground"
                : "inline-flex items-center rounded-full border border-beta-channel-border bg-beta-channel px-2 py-0.5 text-xs font-medium text-beta-channel-foreground"}
            >
              {t.channels.BETA}
            </span>
          {:else if uiLang === "en"}
            <Badge variant="default" class="font-mono" lang="en">{t.channels.REL}</Badge>
          {:else}
            <Badge variant="default">{t.channels.REL}</Badge>
          {/if}
          <code
            lang="en"
            title={target.textKey}
            class="truncate font-mono text-xs text-muted-foreground"
          >
            {target.textKey}
          </code>
        </div>
      {/if}
    </div>

    <div class="flex shrink-0 flex-wrap items-center gap-2">
      {#if counterpartLocale !== null}
        <button
          type="button"
          aria-pressed={showSecondary}
          onclick={() => {
            fetchErrorUrl = null;
            showSecondary = !showSecondary;
          }}
          class={cn(
            "inline-flex h-7 items-center gap-1.5 rounded-lg border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
            showSecondary
              ? "border-primary bg-primary text-primary-foreground"
              : "border-border bg-surface-subtle text-foreground hover:bg-muted",
          )}
        >
          {#if showSecondary && isLoading && activeData !== null}
            <LoaderCircle class="size-3 animate-spin" aria-hidden="true" />
          {/if}
          <span>{formatMessage(t.search.secondaryToggle, { locale: counterpartLocale })}</span>
        </button>
      {/if}

      {#if hasAnyVisibleDiff}
        <div
          role="group"
          aria-label={t.search.results.diffViewLabel}
          class="inline-flex shrink-0 items-center gap-0.5 rounded-lg border border-border bg-surface-subtle p-0.5"
        >
          <button
            type="button"
            aria-pressed={viewMode === "diff"}
            onclick={() => {
              viewMode = "diff";
            }}
            class={cn(
              "inline-flex h-6 items-center rounded-md px-2 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
              viewMode === "diff"
                ? "bg-primary font-semibold text-primary-foreground"
                : "text-muted-foreground hover:bg-muted hover:text-foreground",
            )}
          >
            {t.search.results.diffViewInline}
          </button>
          <button
            type="button"
            aria-pressed={viewMode === "latest"}
            onclick={() => {
              viewMode = "latest";
            }}
            class={cn(
              "inline-flex h-6 items-center rounded-md px-2 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
              viewMode === "latest"
                ? "bg-primary font-semibold text-primary-foreground"
                : "text-muted-foreground hover:bg-muted hover:text-foreground",
            )}
          >
            {t.search.historyDrawer.snapshotText}
          </button>
        </div>
      {/if}

      <form method="dialog" class="shrink-0">
        <Button
          type="submit"
          variant="ghost"
          size="icon"
          aria-label={t.search.historyDrawer.close}
          title={t.search.historyDrawer.close}
        >
          <X class="size-4" aria-hidden="true" />
        </Button>
      </form>
    </div>
  </div>

  <div
    bind:this={scrollContainer}
    class="min-h-0 flex-1 [scrollbar-gutter:stable] overflow-y-auto px-5 py-4"
  >
    {#if isLoading && activeData === null}
      <div class="flex items-center gap-2 py-8 text-sm text-muted-foreground">
        <LoaderCircle class="size-4 animate-spin" aria-hidden="true" />
        <span>{t.search.historyDrawer.loading}</span>
      </div>
    {:else if isError && activeData === null}
      <div
        role="alert"
        class="flex items-center justify-between gap-3 rounded-lg border border-diff-del-border bg-diff-del px-3.5 py-3 text-sm text-diff-del-foreground"
      >
        <div class="flex min-w-0 items-center gap-2">
          <CircleX class="size-4 shrink-0" aria-hidden="true" />
          <span class="min-w-0">{t.search.historyDrawer.error}</span>
        </div>
        <Button type="button" variant="outline" size="xs" onclick={handleRetry}>
          {t.search.historyDrawer.retry}
        </Button>
      </div>
    {:else if activeData !== null}
      {#if isError}
        <div
          role="alert"
          class="mb-3 flex items-center justify-between gap-3 rounded-lg border border-diff-del-border bg-diff-del px-3.5 py-2.5 text-xs text-diff-del-foreground"
        >
          <div class="flex min-w-0 items-center gap-2">
            <CircleX class="size-4 shrink-0" aria-hidden="true" />
            <span class="min-w-0">{t.search.historyDrawer.error}</span>
          </div>
          <Button type="button" variant="outline" size="xs" onclick={handleRetry}>
            {t.search.historyDrawer.retry}
          </Button>
        </div>
      {/if}

      {#if isBilingualReady}
        {#if timelineBands.length === 0}
          <p class="py-8 text-sm text-muted-foreground">{t.search.historyDrawer.empty}</p>
        {:else}
          <div class="flex flex-col gap-3">
            {#each timelineBands as band (band.id)}
              {#if band.kind === "aligned"}
                {@render renderAlignedBand(band, activeData.locale, resolvedSecondaryLocale)}
              {:else}
                {@render renderStaggeredBand(band, activeData.locale, resolvedSecondaryLocale)}
              {/if}
            {/each}
          </div>
        {/if}
      {:else if activeData.entries.length === 0}
        <p class="py-8 text-sm text-muted-foreground">{t.search.historyDrawer.empty}</p>
      {:else}
        <div class="flex flex-col gap-3">
          {#each activeData.entries as entry, idx (`${entry.doc_id}-${idx}`)}
            {@render renderTimelineEntry(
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
</dialog>
