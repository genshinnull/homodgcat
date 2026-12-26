<script lang="ts">
  import ChevronDown from "@lucide/svelte/icons/chevron-down";
  import ChevronUp from "@lucide/svelte/icons/chevron-up";

  import AnnotatedText from "@/components/search/AnnotatedText.svelte";
  import { CopyButton, StatusBadge } from "@/components/shared";
  import type {
    HighlightSpan,
    RubyAnnotation,
    RubyHighlight,
    SecondaryText,
  } from "@/generated/types";
  import { createBilingualGridAttachment } from "@/lib/bilingual-grid.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Locale } from "@/lib/search-url.ts";
  import {
    buildBilingualAlignment,
    buildExcerptWindow,
    buildMatchedLineExcerpt,
    type ExcerptWindow,
  } from "@/lib/text-render.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    primaryLocale: Locale;
    primaryText: string;
    primaryRubies: readonly RubyAnnotation[];
    primaryHighlights?: readonly HighlightSpan[];
    primaryRubyHighlights?: readonly RubyHighlight[];
    secondaryLocale: Locale | null;
    secondary: SecondaryText | null;
    showLocaleHeaders?: boolean;
    collapsible?: boolean;
    copiedSlot?: "primary" | "secondary" | null;
    onCopyText?: (slot: "primary" | "secondary", text: string) => void;
  }

  let {
    primaryLocale,
    primaryText,
    primaryRubies,
    primaryHighlights = [],
    primaryRubyHighlights = [],
    secondaryLocale,
    secondary,
    showLocaleHeaders = true,
    collapsible = true,
    copiedSlot = null,
    onCopyText,
  }: Props = $props();

  let expanded = $state(false);
  const r = $derived(i18n.t.search.results);
  const primaryLang = $derived(primaryLocale === "CHS" ? "zh-Hans" : "en");
  const secondaryLang = $derived(secondaryLocale === "CHS" ? "zh-Hans" : "en");
  const secondaryAddedBadge = $derived(secondary?.change?.kind === "added" ? r.changeAdded : null);
  const primaryExcerpt = $derived(
    buildExcerptWindow(primaryText, primaryRubies, primaryHighlights, primaryRubyHighlights),
  );
  const secondaryExcerpt = $derived.by(() => {
    if (secondary === null) return null;
    const base = buildExcerptWindow(secondary.text, secondary.rubies);
    return primaryExcerpt.mode === "lines" && base.fullLineCount === primaryExcerpt.fullLineCount
      ? buildMatchedLineExcerpt(
          secondary.text,
          secondary.rubies,
          primaryExcerpt.startLine,
          primaryExcerpt.endLine,
        )
      : base;
  });
  const showCollapsed = $derived(collapsible && !expanded && primaryExcerpt.isCollapsible);
  const alignment = $derived.by(() => {
    if (secondaryLocale === null || secondary === null) return null;
    if (showCollapsed && (primaryExcerpt.mode !== "lines" || secondaryExcerpt?.mode !== "lines")) {
      return null;
    }
    const useEx = showCollapsed && secondaryExcerpt !== null;
    return buildBilingualAlignment(
      useEx ? primaryExcerpt.excerptText : primaryText,
      useEx ? primaryExcerpt.excerptRubies : primaryRubies,
      useEx ? primaryExcerpt.excerptHighlights : primaryHighlights,
      useEx ? primaryExcerpt.excerptRubyHighlights : primaryRubyHighlights,
      useEx ? secondaryExcerpt.excerptText : secondary.text,
      useEx ? secondaryExcerpt.excerptRubies : secondary.rubies,
    );
  });

  let hoveredRow = $derived.by<number | null>(() => (void alignment, null));
  let pinnedRow = $derived.by<number | null>(() => (void alignment, null));
  const attachAlignedGrid = createBilingualGridAttachment({
    onHover: (row) => (hoveredRow = row),
    onTogglePin: (row) => (pinnedRow = pinnedRow === row ? null : row),
  });
</script>

{#snippet localeHeader(
  locale: Locale,
  slot: "primary" | "secondary",
  textToCopy: string | null,
  badgeText: string | null = null,
)}
  <div class="flex items-center gap-1.5">
    <span lang="en" class="font-mono text-xs font-medium text-muted-foreground">{locale}</span>
    {#if badgeText !== null}<StatusBadge tone="add" class="px-1.5">{badgeText}</StatusBadge>{/if}
    {#if textToCopy !== null && onCopyText !== undefined}
      {const copyFn = $derived(onCopyText)}
      {const copyVal = $derived(textToCopy)}
      <CopyButton
        copied={copiedSlot === slot}
        onclick={() => copyFn(slot, copyVal)}
        label={i18n.fmt(r.copyLocaleText, { locale })}
        copiedLabel={r.copiedText}
        variant="ghost"
        class="rounded-sm"
      />
    {/if}
  </div>
{/snippet}

{#snippet clipped(kind: "before" | "after", excerpt: ExcerptWindow)}
  {#if excerpt.mode === "lines"}
    {const count = $derived(kind === "before" ? excerpt.clippedBefore : excerpt.clippedAfter)}
    {#if count > 0}
      <p class="font-mono text-xs text-muted-foreground">
        {i18n.fmt(kind === "before" ? r.clippedBefore : r.clippedAfter, { count })}
      </p>
    {/if}
  {/if}
{/snippet}

{#snippet clippedGridRow(kind: "before" | "after")}
  {#if showCollapsed && secondaryExcerpt !== null && ((kind === "before" ? primaryExcerpt.clippedBefore : primaryExcerpt.clippedAfter) > 0 || (kind === "before" ? secondaryExcerpt.clippedBefore : secondaryExcerpt.clippedAfter) > 0)}
    {const pad = $derived(kind === "before" ? "pb-0.5" : "pt-0.5")}
    <div class={cn(pad, "pr-4 pl-2")}>{@render clipped(kind, primaryExcerpt)}</div>
    <div class={cn(pad, "border-l border-border-subtle pl-4")}>
      {@render clipped(kind, secondaryExcerpt)}
    </div>
  {/if}
{/snippet}

{#snippet primaryBody()}
  {#if showCollapsed}{@render clipped("before", primaryExcerpt)}{/if}
  <div lang={primaryLang}>
    <AnnotatedText
      text={showCollapsed ? primaryExcerpt.excerptText : primaryText}
      rubies={showCollapsed ? primaryExcerpt.excerptRubies : primaryRubies}
      highlights={showCollapsed ? primaryExcerpt.excerptHighlights : primaryHighlights}
      rubyHighlights={showCollapsed ? primaryExcerpt.excerptRubyHighlights : primaryRubyHighlights}
    />
  </div>
  {#if showCollapsed}{@render clipped("after", primaryExcerpt)}{/if}
{/snippet}

{#snippet unalignedPair(secLocale: Locale, mobileOnly: boolean)}
  <div class={mobileOnly ? "flex flex-col gap-3 md:hidden" : "grid gap-3 md:grid-cols-2 md:gap-0"}>
    <div class={cn("flex min-w-0 flex-col gap-1.5", !mobileOnly && "md:pr-4 md:pl-2")}>
      {#if showLocaleHeaders}{@render localeHeader(primaryLocale, "primary", primaryText)}{/if}
      {@render primaryBody()}
    </div>
    <div
      class={cn(
        "flex min-w-0 flex-col gap-1.5 rounded-lg border border-border-subtle bg-card/80 p-3",
        !mobileOnly &&
          "md:rounded-none md:border-0 md:border-l md:bg-transparent md:p-0 md:pr-2 md:pl-4",
      )}
    >
      {#if showLocaleHeaders}
        {@render localeHeader(secLocale, "secondary", secondary?.text ?? null, secondaryAddedBadge)}
      {/if}
      {#if secondary !== null}
        {const useEx = $derived(showCollapsed && secondaryExcerpt !== null)}
        {#if useEx && secondaryExcerpt !== null}{@render clipped("before", secondaryExcerpt)}{/if}
        <div lang={secondaryLang}>
          <AnnotatedText
            text={useEx && secondaryExcerpt !== null
              ? secondaryExcerpt.excerptText
              : secondary.text}
            rubies={useEx && secondaryExcerpt !== null
              ? secondaryExcerpt.excerptRubies
              : secondary.rubies}
          />
        </div>
        {#if useEx && secondaryExcerpt !== null}{@render clipped("after", secondaryExcerpt)}{/if}
      {:else}
        <p class="text-xs text-muted-foreground italic">
          {i18n.fmt(r.noSecondary, { locale: secLocale })}
        </p>
      {/if}
    </div>
  </div>
{/snippet}

<div class="flex flex-col gap-2 text-sm leading-relaxed text-foreground">
  {#if secondaryLocale === null}
    {@render primaryBody()}
  {:else if alignment?.aligned && secondary !== null}
    <div {@attach attachAlignedGrid} class="hidden md:grid md:grid-cols-2 md:gap-x-0 md:gap-y-0.5">
      {#if showLocaleHeaders}
        <div class="pr-4 pb-1 pl-2">
          {@render localeHeader(primaryLocale, "primary", primaryText)}
        </div>
        <div class="border-l border-border-subtle pb-1 pl-4">
          {@render localeHeader(secondaryLocale, "secondary", secondary.text, secondaryAddedBadge)}
        </div>
      {/if}
      {@render clippedGridRow("before")}
      {#each alignment.rows as row (row.index)}
        {const isBlank = $derived(!row.primaryText && !row.secondaryText)}
        {const isPinned = $derived(!isBlank && pinnedRow === row.index)}
        {const isHovered = $derived(!isBlank && !isPinned && hoveredRow === row.index)}
        {const hl = $derived(isPinned ? "bg-accent/65" : isHovered ? "bg-accent/35" : "")}
        {#each [true, false] as isPrimary (isPrimary)}
          {const txt = $derived(isPrimary ? row.primaryText : row.secondaryText)}
          <div
            lang={isPrimary ? primaryLang : secondaryLang}
            data-bilingual-row={isBlank ? undefined : row.index}
            data-pinned={isPinned ? "true" : undefined}
            class={cn(
              "min-w-0 py-1 transition-colors",
              isPrimary
                ? cn(
                    "rounded-l-md border-l-2 pr-4 pl-2",
                    isPinned ? "border-l-primary" : "border-l-transparent",
                  )
                : "rounded-r-md border-l border-border-subtle pr-2 pl-4",
              hl,
            )}
          >
            {#if txt.length > 0}
              <AnnotatedText
                text={txt}
                rubies={isPrimary ? row.primaryRubies : row.secondaryRubies}
                highlights={isPrimary ? row.primaryHighlights : []}
                rubyHighlights={isPrimary ? row.primaryRubyHighlights : []}
              />
            {:else}
              <span class="block min-h-4" aria-hidden="true">&nbsp;</span>
            {/if}
          </div>
        {/each}
      {/each}
      {@render clippedGridRow("after")}
    </div>
    {@render unalignedPair(secondaryLocale, true)}
  {:else}
    {@render unalignedPair(secondaryLocale, false)}
  {/if}

  {#if collapsible && primaryExcerpt.isCollapsible}
    <div class="pt-1">
      <button
        type="button"
        aria-expanded={expanded}
        onclick={() => (expanded = !expanded)}
        class="inline-flex items-center gap-1 rounded-md border border-border-subtle bg-surface-subtle px-2.5 py-1 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-offset-2"
      >
        {#if expanded}
          <ChevronUp class="size-3.5" aria-hidden="true" /><span>{r.collapseText}</span>
        {:else}
          <ChevronDown class="size-3.5" aria-hidden="true" />
          <span>
            {i18n.fmt(r.expandFullText, {
              lines: primaryExcerpt.fullLineCount,
              chars: primaryExcerpt.fullCharCount,
            })}
          </span>
        {/if}
      </button>
    </div>
  {/if}
</div>
