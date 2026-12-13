<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import Copy from "@lucide/svelte/icons/copy";
  import { onDestroy } from "svelte";

  import BilingualDiff from "@/components/search/BilingualDiff.svelte";
  import BilingualText from "@/components/search/BilingualText.svelte";
  import DiffView from "@/components/search/DiffView.svelte";
  import type { DocKeysTarget } from "@/components/search/DocKeysDrawer.svelte";
  import type { HistoryTarget } from "@/components/search/KeyHistoryDrawer.svelte";
  import KeyRow from "@/components/search/KeyRow.svelte";
  import { Badge } from "@/components/ui/badge";
  import { Button } from "@/components/ui/button";
  import type { SearchHit, TextSearchQueryState } from "@/generated/types";
  import { buildDuplicateNodeRefKeys } from "@/lib/dialogue-url.ts";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import { collectSharedSecondary } from "@/lib/text-render.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    hit: SearchHit;
    state: TextSearchQueryState;
    onOpenHistory: (target: HistoryTarget) => void;
    onOpenKeys: (target: DocKeysTarget) => void;
  }

  let { hit, state: queryState, onOpenHistory, onOpenKeys }: Props = $props();

  let diffViewMode = $state<"diff" | "latest">("diff");
  let copiedId = $state<string | null>(null);
  let copyTimer: ReturnType<typeof setTimeout> | null = null;
  let destroyed = false;

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const numberFormatter = $derived(new Intl.NumberFormat(uiLang));
  const primaryLang = $derived<"zh-Hans" | "en">(hit.locale === "CHS" ? "zh-Hans" : "en");
  const secondaryLang = $derived<"zh-Hans" | "en">(
    queryState.secondary_locale === "CHS" ? "zh-Hans" : "en",
  );
  const copiedAnnouncement = $derived(
    copiedId === null
      ? ""
      : copiedId.startsWith("key:")
        ? t.search.results.copiedKey
        : t.search.results.copiedText,
  );

  const secondarySummary = $derived(collectSharedSecondary(hit.keys));
  const readableTitle = $derived(hit.keys[0]?.readable_title ?? null);
  const secondaryReadableTitle = $derived(
    queryState.secondary_locale !== null ? (secondarySummary.shared?.readable_title ?? null) : null,
  );
  const primaryDiff = $derived(hit.change?.kind === "modified" ? (hit.change.diff ?? []) : []);
  const primaryOldRubies = $derived(
    hit.change?.kind === "modified" ? hit.change.old_rubies : undefined,
  );
  const primaryOldHighlights = $derived(
    hit.change?.kind === "modified" ? (hit.change.old_text_highlights ?? []) : [],
  );
  const hasSharedSecondaryDiff = $derived(
    queryState.secondary_locale !== null &&
      secondarySummary.shared?.change?.kind === "modified" &&
      (secondarySummary.shared.change.diff?.length ?? 0) > 0,
  );
  const hasAltSecondaryDiff = $derived.by(() => {
    if (queryState.secondary_locale === null || queryState.changelog === null) {
      return false;
    }
    for (const alt of secondarySummary.differingByKey.values()) {
      if (alt.change?.kind === "modified" && (alt.change.diff?.length ?? 0) > 0) {
        return true;
      }
    }
    return false;
  });
  const hasMainDiff = $derived(primaryDiff.length > 0 || hasSharedSecondaryDiff);
  const hasAnyModifiedDiff = $derived(hasMainDiff || hasAltSecondaryDiff);
  const remainingKeys = $derived(Math.max(0, hit.total_key_count - hit.keys.length));

  onDestroy(() => {
    destroyed = true;
    if (copyTimer !== null) {
      clearTimeout(copyTimer);
      copyTimer = null;
    }
  });

  const allDuplicateNodeKeys = $derived(
    buildDuplicateNodeRefKeys(hit.keys.flatMap((k) => k.dialogue_refs ?? [])),
  );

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

  function handleOpenKeyHistory(textKey: string): void {
    onOpenHistory({
      textKey,
      textSource: hit.text_source,
      locale: hit.locale,
      secondaryLocale: queryState.secondary_locale,
      channel: queryState.channel,
    });
  }
</script>

<article class="flex flex-col gap-3 rounded-xl border border-border bg-card p-4">
  <span class="sr-only" role="status" aria-live="polite">{copiedAnnouncement}</span>
  <header class="flex flex-wrap items-center justify-between gap-2">
    <div class="flex min-w-0 flex-wrap items-center gap-2">
      <Badge variant="secondary" class="font-mono" lang="en">{hit.text_source}</Badge>

      {#if readableTitle}
        <span
          lang={primaryLang}
          title={readableTitle}
          class="min-w-0 truncate text-sm font-semibold text-foreground"
        >
          {readableTitle}
        </span>
      {/if}

      {#if secondaryReadableTitle && secondaryReadableTitle !== readableTitle}
        {#if readableTitle}
          <span class="text-border" aria-hidden="true">/</span>
        {/if}
        <span
          lang={secondaryLang}
          title={secondaryReadableTitle}
          class="min-w-0 truncate text-sm text-muted-foreground"
        >
          {secondaryReadableTitle}
        </span>
      {/if}

      {#if hit.change?.kind === "added"}
        <span
          class="inline-flex items-center rounded-full border border-diff-add-border bg-diff-add px-2 py-0.5 text-xs font-medium text-diff-add-foreground"
        >
          {t.search.results.changeAdded}
        </span>
      {:else if hit.change?.kind === "modified"}
        <span
          class="inline-flex items-center rounded-full border border-diff-mod-border bg-diff-mod px-2 py-0.5 text-xs font-medium text-diff-mod-foreground"
        >
          {t.search.results.changeModified}
        </span>
      {/if}

      <Badge variant="outline" class="font-mono" title={t.search.results.firstSeenTooltip}>
        {formatMessage(t.search.results.firstSeen, { version: hit.value_first_seen })}
      </Badge>
    </div>

    {#if hasAnyModifiedDiff || queryState.secondary_locale === null}
      <div class="flex shrink-0 items-center gap-1.5">
        {#if hasAnyModifiedDiff}
          <div
            role="group"
            aria-label={t.search.results.diffViewLabel}
            class="inline-flex shrink-0 items-center gap-0.5 rounded-lg border border-border bg-surface-subtle p-0.5"
          >
            <button
              type="button"
              aria-pressed={diffViewMode === "diff"}
              onclick={() => {
                diffViewMode = "diff";
              }}
              class={cn(
                "inline-flex h-6 items-center rounded-md px-2 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                diffViewMode === "diff"
                  ? "bg-primary font-semibold text-primary-foreground"
                  : "text-muted-foreground hover:bg-muted hover:text-foreground",
              )}
            >
              {t.search.results.diffViewInline}
            </button>
            <button
              type="button"
              aria-pressed={diffViewMode === "latest"}
              onclick={() => {
                diffViewMode = "latest";
              }}
              class={cn(
                "inline-flex h-6 items-center rounded-md px-2 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                diffViewMode === "latest"
                  ? "bg-primary font-semibold text-primary-foreground"
                  : "text-muted-foreground hover:bg-muted hover:text-foreground",
              )}
            >
              {t.search.results.diffViewLatest}
            </button>
          </div>
        {/if}

        {#if queryState.secondary_locale === null}
          <button
            type="button"
            onclick={() => void copyToClipboard("text:primary", hit.text)}
            aria-label={t.search.results.copyText}
            title={copiedId === "text:primary"
              ? t.search.results.copiedText
              : t.search.results.copyText}
            class="inline-flex size-6 items-center justify-center rounded-md border border-border-subtle bg-card text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
          >
            {#if copiedId === "text:primary"}
              <Check class="size-3 text-diff-add-foreground" aria-hidden="true" />
            {:else}
              <Copy class="size-3" aria-hidden="true" />
            {/if}
          </button>
        {/if}
      </div>
    {/if}
  </header>

  <div>
    {#if hasMainDiff && diffViewMode === "diff"}
      {#if queryState.secondary_locale === null}
        <DiffView
          blocks={primaryDiff}
          text={hit.text}
          rubies={hit.rubies}
          oldRubies={primaryOldRubies}
          highlights={hit.text_highlights ?? []}
          rubyHighlights={hit.ruby_highlights ?? []}
          oldHighlights={primaryOldHighlights}
          lang={primaryLang}
        />
      {:else}
        <BilingualDiff
          primaryLocale={hit.locale}
          primaryText={hit.text}
          primaryRubies={hit.rubies}
          {primaryOldRubies}
          primaryHighlights={hit.text_highlights ?? []}
          primaryRubyHighlights={hit.ruby_highlights ?? []}
          {primaryOldHighlights}
          {primaryDiff}
          secondaryLocale={queryState.secondary_locale}
          secondary={secondarySummary.shared}
          copiedSlot={copiedId === "text:primary"
            ? "primary"
            : copiedId === "text:secondary"
              ? "secondary"
              : null}
          onCopyText={(slot, text) => void copyToClipboard(`text:${slot}`, text)}
        />
      {/if}
    {:else}
      <BilingualText
        primaryLocale={hit.locale}
        primaryText={hit.text}
        primaryRubies={hit.rubies}
        primaryHighlights={hit.text_highlights ?? []}
        primaryRubyHighlights={hit.ruby_highlights ?? []}
        secondaryLocale={queryState.secondary_locale}
        secondary={secondarySummary.shared}
        copiedSlot={copiedId === "text:primary"
          ? "primary"
          : copiedId === "text:secondary"
            ? "secondary"
            : null}
        onCopyText={(slot, text) => void copyToClipboard(`text:${slot}`, text)}
      />
    {/if}
  </div>

  {#if hit.keys.length > 0}
    <div class="flex flex-col gap-2 border-t border-border-subtle pt-3">
      {#if hit.total_key_count > 1}
        <div class="font-mono text-xs text-muted-foreground">
          {formatMessage(t.search.results.keysCount, {
            shown: numberFormatter.format(hit.keys.length),
            total: numberFormatter.format(hit.total_key_count),
          })}
        </div>
      {/if}

      <ul class="flex flex-col gap-2">
        {#each hit.keys as keyItem (keyItem.text_key)}
          <KeyRow
            {keyItem}
            channel={queryState.channel}
            locale={hit.locale}
            valueFirstSeen={hit.value_first_seen}
            {primaryLang}
            duplicateNodeKeys={allDuplicateNodeKeys}
            {copiedId}
            onCopy={(id, value) => void copyToClipboard(id, value)}
            onOpenHistory={handleOpenKeyHistory}
            secondaryLocale={queryState.secondary_locale}
            {secondaryLang}
            altSecondary={secondarySummary.differingByKey.get(keyItem.text_key)}
            changelog={queryState.changelog}
            {diffViewMode}
          />
        {/each}
      </ul>

      {#if remainingKeys > 0}
        <div>
          <Button
            variant="outline"
            size="sm"
            onclick={() => onOpenKeys({ hit, state: queryState })}
          >
            <span>
              {#if remainingKeys === 1}
                {t.search.results.browseKeysSingle}
              {:else}
                {formatMessage(t.search.results.browseKeys, {
                  remaining: numberFormatter.format(remainingKeys),
                })}
              {/if}
            </span>
          </Button>
        </div>
      {/if}
    </div>
  {/if}
</article>
