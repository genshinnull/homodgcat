<script lang="ts" module>
  import type { Channel, Locale, TextSource } from "@/lib/search-url.ts";

  export interface HistoryTarget {
    readonly textKey: string;
    readonly textSource: TextSource;
    readonly locale: Locale;
    readonly secondaryLocale: Locale | null;
    readonly channel: Channel;
  }

  export { channelBadge };
</script>

<script lang="ts">
  import Clock from "@lucide/svelte/icons/clock";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import X from "@lucide/svelte/icons/x";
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
    ErrorAlert,
    SecondaryLocaleToggle,
    StatusBadge,
    type DiffViewMode,
  } from "@/components/shared";
  import { Badge } from "@/components/ui/badge";
  import { Button } from "@/components/ui/button";
  import type {
    KeyHistoryEntry,
    KeyHistoryResponse,
    SecondaryText,
    VersionOption,
  } from "@/generated/types";
  import { buildHistoryTimelineBands, type AlignedHistoryBand } from "@/lib/history-timeline.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import { buildHelperUrl } from "@/lib/search-url.ts";
  import { buildRubyChanges, type DiffBlock } from "@/lib/text-render.ts";
  import { AsyncResource, ClipboardCopy } from "@/lib/ui.svelte.ts";
  import { cn } from "@/lib/utils.ts";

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
  const resolvedSecondaryLocale = $derived<Locale>(
    activeData?.secondary_locale ?? counterpartLocale ?? "EN",
  );
  const timelineBands = $derived(
    isBilingualReady && activeData !== null
      ? buildHistoryTimelineBands(
          activeData.entries,
          activeData.secondary_entries ?? [],
          versions,
          activeData.channel,
        )
      : [],
  );

  function resolveEntryDiff(
    entry: KeyHistoryEntry,
    prev: KeyHistoryEntry | null,
  ): { readonly hasDiff: boolean; readonly blocks: readonly DiffBlock[] } {
    const raw = entry.diff_from_prev ?? [];
    const baseTextChanged = raw.some((b) => b.kind !== "equal");
    const hasRubyDiff =
      prev !== null &&
      buildRubyChanges(prev.rubies, entry.rubies, {
        oldText: prev.text,
        newText: entry.text,
        baseTextChanged,
      }).length > 0;
    const blocks =
      raw.length > 0
        ? raw
        : hasRubyDiff
          ? entry.text.split("\n").map((text) => ({ kind: "equal" as const, text }))
          : [];
    return { hasDiff: baseTextChanged || hasRubyDiff, blocks };
  }

  const toSecondaryText = (e: KeyHistoryEntry): SecondaryText => ({
    doc_id: e.doc_id,
    text: e.text,
    rubies: e.rubies,
    version_spans: e.version_spans,
    pair_first_seen: e.pair_first_seen,
  });

  const hasAnyVisibleDiff = $derived.by(() => {
    if (activeData === null) return false;
    const lists = isBilingualReady
      ? [activeData.entries, activeData.secondary_entries ?? []]
      : [activeData.entries];
    return lists.some((list) =>
      list.some((e, i) => resolveEntryDiff(e, list[i + 1] ?? null).hasDiff),
    );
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

  const resetScrollOnOpen: Attachment<HTMLDivElement> = (el) => {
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
  <div class="flex flex-wrap items-center gap-2">
    {#if localeBadge !== null}
      <span lang="en" class="font-mono text-xs font-medium text-muted-foreground">
        {localeBadge}
      </span>
    {/if}
    {#if entry.value_first_seen && entry.value_first_seen !== entry.pair_first_seen}
      <span
        class="inline-flex items-center gap-1 rounded-md border border-primary/30 bg-accent/50 px-1.5 py-px font-mono text-xs font-semibold text-accent-foreground"
      >
        {i18n.fmt(d.textFirstSeen, { version: entry.value_first_seen })}
      </span>
      <span class="inline-flex items-center gap-1 font-mono text-xs text-muted-foreground">
        <Clock class="size-3" aria-hidden="true" />
        <span>{i18n.fmt(d.keyFirstSeen, { version: entry.pair_first_seen })}</span>
      </span>
    {:else}
      <span class="inline-flex items-center gap-1 font-mono text-xs font-semibold text-foreground">
        <Clock class="size-3 text-muted-foreground" aria-hidden="true" />
        <span>{entry.pair_first_seen}</span>
      </span>
    {/if}
    {#if entry.version_spans.trim() && entry.version_spans !== entry.pair_first_seen}
      <span class="font-mono text-xs text-muted-foreground">
        {i18n.fmt(d.spansLabel, { spans: entry.version_spans })}
      </span>
    {/if}
  </div>
{/snippet}

{#snippet latestBadges(entry: KeyHistoryEntry)}
  {#if entry.in_latest_rel}<Badge variant="secondary">{d.latestRel}</Badge>{/if}
  {#if entry.in_latest_beta}
    <StatusBadge tone="beta" class="py-0.5 text-xs">{d.latestBeta}</StatusBadge>
  {/if}
{/snippet}

{#snippet notPresentNotice(locale: Locale, compact = false)}
  <div
    class={cn(
      "min-w-0 rounded-lg border border-dashed border-border-subtle bg-surface-subtle/50 text-center text-xs text-muted-foreground italic",
      compact ? "px-3.5 py-2.5" : "px-4 py-6",
    )}
  >
    {i18n.fmt(d.notPresentInLocale, { locale })}
  </div>
{/snippet}

{#snippet timelineEntry(
  entry: KeyHistoryEntry,
  prev: KeyHistoryEntry | null,
  locale: Locale,
  copyId: string,
  showLocale: boolean,
)}
  {const diffInfo = $derived(resolveEntryDiff(entry, prev))}
  {const lang = $derived(locale === "CHS" ? "zh-Hans" : "en")}
  <article
    class="flex flex-col gap-2.5 rounded-lg border border-border-subtle bg-surface-subtle p-3.5"
  >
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

{#snippet alignedBand(band: AlignedHistoryBand, primaryLocale: Locale, secondaryLocale: Locale)}
  {const exact = $derived(
    band.exactSpanMatch &&
      (band.primary.value_first_seen ?? null) === (band.secondary.value_first_seen ?? null),
  )}
  {const pDiff = $derived(resolveEntryDiff(band.primary, band.primaryPrev))}
  {const sDiff = $derived(resolveEntryDiff(band.secondary, band.secondaryPrev))}
  {const sides = $derived([
    [band.primary, band.primaryPrev, primaryLocale, "primary", false],
    [band.secondary, band.secondaryPrev, secondaryLocale, "secondary", true],
  ] as const)}
  {const sharedProps = $derived({
    primaryLocale,
    primaryText: band.primary.text,
    primaryRubies: band.primary.rubies,
    secondaryLocale,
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
      "rounded-lg border border-border-subtle bg-surface-subtle p-4",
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
              {@render latestBadges(entry)}
              {@render copyBtn(`${band.id}:${slot}`, loc, entry.text)}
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
      {#each sides as [entry, prev, loc, slot] (slot)}
        {@render timelineEntry(entry, prev, loc, `${band.id}:m:${slot}`, true)}
      {/each}
    </div>
  {/if}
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

  <div class="flex flex-wrap items-start justify-between gap-3 border-b border-border px-5 py-4">
    <div class="flex min-w-0 flex-col gap-1.5">
      <h2 id="key-history-drawer-title" class="text-base font-semibold tracking-tight">
        {d.title}
      </h2>
      {#if target !== null}
        <div class="flex flex-wrap items-center gap-1.5">
          <Badge variant="secondary" class="font-mono" lang="en">{target.textSource}</Badge>
          <Badge variant="outline" class="font-mono" lang="en">{target.locale}</Badge>
          {@render channelBadge(target.channel)}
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
      {#if hasAnyVisibleDiff}
        <DiffViewToggle
          value={viewMode}
          latestLabel={d.snapshotText}
          onchange={(next) => (viewMode = next)}
        />
      {/if}
      <form method="dialog" class="shrink-0">
        <Button type="submit" variant="ghost" size="icon" aria-label={d.close} title={d.close}>
          <X class="size-4" aria-hidden="true" />
        </Button>
      </form>
    </div>
  </div>

  <div
    {@attach attachHistory}
    {@attach resetScrollOnOpen}
    class="min-h-0 flex-1 [scrollbar-gutter:stable] overflow-y-auto px-5 py-4"
  >
    {#if isLoading && activeData === null}
      <div class="flex items-center gap-2 py-8 text-sm text-muted-foreground">
        <LoaderCircle class="size-4 animate-spin" aria-hidden="true" />
        <span>{d.loading}</span>
      </div>
    {:else if isError && activeData === null}
      <ErrorAlert message={d.error} onRetry={history.retry} />
    {:else if activeData !== null}
      {#if isError}
        <ErrorAlert compact message={d.error} onRetry={history.retry} class="mb-3" />
      {/if}
      {#if isBilingualReady ? timelineBands.length === 0 : activeData.entries.length === 0}
        <p class="py-8 text-sm text-muted-foreground">{d.empty}</p>
      {:else if isBilingualReady}
        <div class="flex flex-col gap-3">
          {#each timelineBands as band (band.id)}
            {#if band.kind === "aligned"}
              {@render alignedBand(band, activeData.locale, resolvedSecondaryLocale)}
            {:else}
              <div class="hidden md:grid md:grid-cols-2 md:items-start md:gap-3">
                {#each [[band.primaryItems, band.secondaryItems.length, activeData.locale, "p"], [band.secondaryItems, band.primaryItems.length, resolvedSecondaryLocale, "s"]] as const as [items, otherCount, loc, tag] (tag)}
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
                    item.side === "primary" ? activeData.locale : resolvedSecondaryLocale,
                    `${band.id}:m:${item.side}:${item.sourceIndex}`,
                    true,
                  )}
                {/each}
                {#if band.primaryItems.length === 0 || band.secondaryItems.length === 0}
                  {@render notPresentNotice(
                    band.primaryItems.length === 0 ? activeData.locale : resolvedSecondaryLocale,
                    true,
                  )}
                {/if}
              </div>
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
