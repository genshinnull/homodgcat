<script lang="ts">
  import { onDestroy } from "svelte";

  import BilingualDiff from "@/components/search/BilingualDiff.svelte";
  import BilingualText from "@/components/search/BilingualText.svelte";
  import DiffView from "@/components/search/DiffView.svelte";
  import type { DocKeysTarget } from "@/components/search/DocKeysDrawer.svelte";
  import { changeBadge, type HistoryTarget } from "@/components/search/KeyHistoryDrawer.svelte";
  import KeyRow from "@/components/search/KeyRow.svelte";
  import { CopyButton, DiffViewToggle, type DiffViewMode } from "@/components/shared";
  import { Badge } from "@/components/ui/badge";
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

  let { hit, state: qs, deferred = false, onOpenHistory, onOpenKeys }: Props = $props();
  let diffViewMode = $state<DiffViewMode>("diff");
  const clipboard = new ClipboardCopy();
  onDestroy(clipboard.dispose);

  const r = $derived(i18n.t.search.results);
  const priLang = $derived<"zh-Hans" | "en">(hit.locale === "CHS" ? "zh-Hans" : "en");
  const secLang = $derived<"zh-Hans" | "en">(qs.secondary_locale === "CHS" ? "zh-Hans" : "en");
  const sec = $derived(collectSharedSecondary(hit.keys));
  const title = $derived(hit.keys[0]?.readable_title ?? null);
  const secTitle = $derived(
    qs.secondary_locale !== null ? (sec.shared?.readable_title ?? null) : null,
  );
  const mod = $derived(hit.change?.kind === "modified" ? hit.change : null);
  const priDiff = $derived(mod?.diff ?? []);
  const hasModDiff = (c: { kind: string; diff?: readonly unknown[] } | null | undefined) =>
    c?.kind === "modified" && (c.diff?.length ?? 0) > 0;
  const hasMainDiff = $derived(
    priDiff.length > 0 || (qs.secondary_locale !== null && hasModDiff(sec.shared?.change)),
  );
  const hasAnyDiff = $derived(
    hasMainDiff ||
      (qs.secondary_locale !== null &&
        qs.changelog !== null &&
        [...sec.differingByKey.values()].some((alt) => hasModDiff(alt.change))),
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

<article class={cn("ui-panel p-4", deferred && "deferred-card")}>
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
      {#if title}<span
          lang={priLang}
          {title}
          class="min-w-0 truncate text-sm font-semibold text-foreground"
        >
          {title}
        </span>{/if}
      {#if secTitle && secTitle !== title}
        {#if title}<span class="text-border" aria-hidden="true">/</span>{/if}
        <span
          lang={secLang}
          title={secTitle}
          class="min-w-0 truncate text-sm text-muted-foreground"
        >
          {secTitle}
        </span>
      {/if}
      {@render changeBadge(hit.change?.kind)}
      <Badge variant="outline" class="font-mono" title={r.firstSeenTooltip}>
        {i18n.fmt(r.firstSeen, { version: hit.value_first_seen })}
      </Badge>
    </div>

    {#if hasAnyDiff || qs.secondary_locale === null}
      <div class="flex shrink-0 items-center gap-1.5">
        {#if hasAnyDiff}<DiffViewToggle
            value={diffViewMode}
            onchange={(next) => (diffViewMode = next)}
          />{/if}
        {#if qs.secondary_locale === null}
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
      {#if qs.secondary_locale === null}
        <DiffView
          blocks={priDiff}
          text={hit.text}
          rubies={hit.rubies}
          oldRubies={mod?.old_rubies}
          highlights={hit.text_highlights ?? []}
          rubyHighlights={hit.ruby_highlights ?? []}
          oldHighlights={mod?.old_text_highlights ?? []}
          lang={priLang}
        />
      {:else}
        <BilingualDiff
          {...bilingualProps}
          secondaryLocale={qs.secondary_locale}
          primaryOldRubies={mod?.old_rubies}
          primaryOldHighlights={mod?.old_text_highlights ?? []}
          primaryDiff={priDiff}
        />
      {/if}
    {:else}
      <BilingualText {...bilingualProps} secondaryLocale={qs.secondary_locale} />
    {/if}
  </div>

  {#if hit.keys.length > 0}
    <div class="flex flex-col gap-2 border-t border-border-subtle pt-3">
      {#if hit.total_key_count > 1}
        <div class="ui-meta">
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
            channel={qs.channel}
            locale={hit.locale}
            valueFirstSeen={hit.value_first_seen}
            primaryLang={priLang}
            {duplicateNodeKeys}
            copiedId={clipboard.copiedId}
            onCopy={(id, value) => void clipboard.copy(id, value)}
            onOpenHistory={(textKey) =>
              onOpenHistory({
                textKey,
                textSource: hit.text_source,
                locale: hit.locale,
                secondaryLocale: qs.secondary_locale,
                channel: qs.channel,
              })}
            secondaryLocale={qs.secondary_locale}
            secondaryLang={secLang}
            altSecondary={sec.differingByKey.get(keyItem.text_key)}
            changelog={qs.changelog}
            {diffViewMode}
          />
        {/each}
      </ul>
      {#if remainingKeys > 0}
        <div>
          <button
            type="button"
            onclick={() => onOpenKeys({ hit, state: qs })}
            class="ui-btn h-auto min-h-10 sm:min-h-8"
          >
            {remainingKeys === 1
              ? r.browseKeysSingle
              : i18n.fmt(r.browseKeys, { remaining: i18n.num(remainingKeys) })}
          </button>
        </div>
      {/if}
    </div>
  {/if}
</article>
