<script lang="ts">
  import { onDestroy } from "svelte";

  import BilingualDiff from "@/components/search/BilingualDiff.svelte";
  import BilingualText from "@/components/search/BilingualText.svelte";
  import DiffView from "@/components/search/DiffView.svelte";
  import type { DocKeysTarget } from "@/components/search/DocKeysDrawer.svelte";
  import type { HistoryTarget } from "@/components/search/KeyHistoryDrawer.svelte";
  import KeyRow from "@/components/search/KeyRow.svelte";
  import { CopyButton, DiffViewToggle, StatusBadge, type DiffViewMode } from "@/components/shared";
  import { Badge } from "@/components/ui/badge";
  import { Button } from "@/components/ui/button";
  import type { SearchHit, TextSearchQueryState } from "@/generated/types";
  import { buildDuplicateNodeRefKeys } from "@/lib/dialogue-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import { collectSharedSecondary } from "@/lib/text-render.ts";
  import { ClipboardCopy } from "@/lib/ui.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    hit: SearchHit;
    state: TextSearchQueryState;
    deferred?: boolean;
    onOpenHistory: (target: HistoryTarget) => void;
    onOpenKeys: (target: DocKeysTarget) => void;
  }

  let { hit, state: queryState, deferred = false, onOpenHistory, onOpenKeys }: Props = $props();

  let diffViewMode = $state<DiffViewMode>("diff");
  const clipboard = new ClipboardCopy();
  onDestroy(clipboard.dispose);

  const r = $derived(i18n.t.search.results);
  const primaryLang = $derived<"zh-Hans" | "en">(hit.locale === "CHS" ? "zh-Hans" : "en");
  const secondaryLang = $derived<"zh-Hans" | "en">(
    queryState.secondary_locale === "CHS" ? "zh-Hans" : "en",
  );
  const sec = $derived(collectSharedSecondary(hit.keys));
  const title = $derived(hit.keys[0]?.readable_title ?? null);
  const secTitle = $derived(
    queryState.secondary_locale !== null ? (sec.shared?.readable_title ?? null) : null,
  );
  const mod = $derived(hit.change?.kind === "modified" ? hit.change : null);
  const primaryDiff = $derived(mod?.diff ?? []);
  const hasMainDiff = $derived(
    primaryDiff.length > 0 ||
      (queryState.secondary_locale !== null &&
        sec.shared?.change?.kind === "modified" &&
        (sec.shared.change.diff?.length ?? 0) > 0),
  );
  const hasAnyModifiedDiff = $derived(
    hasMainDiff ||
      (queryState.secondary_locale !== null &&
        queryState.changelog !== null &&
        [...sec.differingByKey.values()].some(
          (alt) => alt.change?.kind === "modified" && (alt.change.diff?.length ?? 0) > 0,
        )),
  );
  const remainingKeys = $derived(Math.max(0, hit.total_key_count - hit.keys.length));
  const duplicateNodeKeys = $derived(
    buildDuplicateNodeRefKeys(hit.keys.flatMap((k) => k.dialogue_refs ?? [])),
  );
  const bilingualProps = $derived({
    primaryLocale: hit.locale,
    primaryText: hit.text,
    primaryRubies: hit.rubies,
    primaryHighlights: hit.text_highlights ?? [],
    primaryRubyHighlights: hit.ruby_highlights ?? [],
    secondary: sec.shared,
    copiedSlot: (clipboard.isCopied("text:primary")
      ? "primary"
      : clipboard.isCopied("text:secondary")
        ? "secondary"
        : null) as "primary" | "secondary" | null,
    onCopyText: (slot: "primary" | "secondary", text: string) =>
      void clipboard.copy(`text:${slot}`, text),
  });
</script>

<article
  class={cn(
    "flex flex-col gap-3 rounded-xl border border-border bg-card p-4",
    deferred && "deferred-card",
  )}
>
  <span class="sr-only" role="status" aria-live="polite">
    {clipboard.copiedId === null
      ? ""
      : clipboard.copiedId.startsWith("key:")
        ? r.copiedKey
        : r.copiedText}
  </span>
  <header class="flex flex-wrap items-center justify-between gap-2">
    <div class="flex min-w-0 flex-wrap items-center gap-2">
      <Badge variant="secondary" class="font-mono" lang="en">{hit.text_source}</Badge>
      {#if title}
        <span
          lang={primaryLang}
          {title}
          class="min-w-0 truncate text-sm font-semibold text-foreground"
        >
          {title}
        </span>
      {/if}
      {#if secTitle && secTitle !== title}
        {#if title}<span class="text-border" aria-hidden="true">/</span>{/if}
        <span
          lang={secondaryLang}
          title={secTitle}
          class="min-w-0 truncate text-sm text-muted-foreground"
        >
          {secTitle}
        </span>
      {/if}
      {#if hit.change?.kind === "added" || hit.change?.kind === "modified"}
        <StatusBadge tone={hit.change.kind === "added" ? "add" : "mod"} class="py-0.5 text-xs">
          {hit.change.kind === "added" ? r.changeAdded : r.changeModified}
        </StatusBadge>
      {/if}
      <Badge variant="outline" class="font-mono" title={r.firstSeenTooltip}>
        {i18n.fmt(r.firstSeen, { version: hit.value_first_seen })}
      </Badge>
    </div>

    {#if hasAnyModifiedDiff || queryState.secondary_locale === null}
      <div class="flex shrink-0 items-center gap-1.5">
        {#if hasAnyModifiedDiff}
          <DiffViewToggle value={diffViewMode} onchange={(next) => (diffViewMode = next)} />
        {/if}
        {#if queryState.secondary_locale === null}
          <CopyButton
            copied={clipboard.isCopied("text:primary")}
            onclick={() => void clipboard.copy("text:primary", hit.text)}
            label={r.copyText}
            copiedLabel={r.copiedText}
            size="md"
          />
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
          oldRubies={mod?.old_rubies}
          highlights={hit.text_highlights ?? []}
          rubyHighlights={hit.ruby_highlights ?? []}
          oldHighlights={mod?.old_text_highlights ?? []}
          lang={primaryLang}
        />
      {:else}
        <BilingualDiff
          {...bilingualProps}
          secondaryLocale={queryState.secondary_locale}
          primaryOldRubies={mod?.old_rubies}
          primaryOldHighlights={mod?.old_text_highlights ?? []}
          {primaryDiff}
        />
      {/if}
    {:else}
      <BilingualText {...bilingualProps} secondaryLocale={queryState.secondary_locale} />
    {/if}
  </div>

  {#if hit.keys.length > 0}
    <div class="flex flex-col gap-2 border-t border-border-subtle pt-3">
      {#if hit.total_key_count > 1}
        <div class="font-mono text-xs text-muted-foreground">
          {i18n.fmt(r.keysCount, {
            shown: i18n.num(hit.keys.length),
            total: i18n.num(hit.total_key_count),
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
            {duplicateNodeKeys}
            copiedId={clipboard.copiedId}
            onCopy={(id, value) => void clipboard.copy(id, value)}
            onOpenHistory={(textKey) =>
              onOpenHistory({
                textKey,
                textSource: hit.text_source,
                locale: hit.locale,
                secondaryLocale: queryState.secondary_locale,
                channel: queryState.channel,
              })}
            secondaryLocale={queryState.secondary_locale}
            {secondaryLang}
            altSecondary={sec.differingByKey.get(keyItem.text_key)}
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
            class="min-h-10 sm:min-h-8"
            onclick={() => onOpenKeys({ hit, state: queryState })}
          >
            {remainingKeys === 1
              ? r.browseKeysSingle
              : i18n.fmt(r.browseKeys, { remaining: i18n.num(remainingKeys) })}
          </Button>
        </div>
      {/if}
    </div>
  {/if}
</article>
