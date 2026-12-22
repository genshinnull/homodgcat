<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import ChevronDown from "@lucide/svelte/icons/chevron-down";
  import ChevronUp from "@lucide/svelte/icons/chevron-up";
  import Copy from "@lucide/svelte/icons/copy";

  import AnnotatedText from "@/components/search/AnnotatedText.svelte";
  import type {
    HighlightSpan,
    RubyAnnotation,
    RubyHighlight,
    SecondaryText,
  } from "@/generated/types";
  import { createBilingualGridAttachment } from "@/lib/bilingual-grid.ts";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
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

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const primaryLang = $derived(primaryLocale === "CHS" ? "zh-Hans" : "en");
  const secondaryLang = $derived(secondaryLocale === "CHS" ? "zh-Hans" : "en");
  const secondaryAddedBadge = $derived(
    secondary?.change?.kind === "added" ? t.search.results.changeAdded : null,
  );

  const primaryExcerpt = $derived(
    buildExcerptWindow(primaryText, primaryRubies, primaryHighlights, primaryRubyHighlights),
  );

  const secondaryExcerpt = $derived.by(() => {
    if (secondary === null) {
      return null;
    }
    const base = buildExcerptWindow(secondary.text, secondary.rubies);
    if (primaryExcerpt.mode === "lines" && base.fullLineCount === primaryExcerpt.fullLineCount) {
      return buildMatchedLineExcerpt(
        secondary.text,
        secondary.rubies,
        primaryExcerpt.startLine,
        primaryExcerpt.endLine,
      );
    }
    return base;
  });

  const showCollapsed = $derived(collapsible && !expanded && primaryExcerpt.isCollapsible);

  const alignment = $derived.by(() => {
    if (secondaryLocale === null || secondary === null) {
      return null;
    }
    if (showCollapsed) {
      if (
        primaryExcerpt.mode !== "lines" ||
        secondaryExcerpt === null ||
        secondaryExcerpt.mode !== "lines"
      ) {
        return null;
      }
      return buildBilingualAlignment(
        primaryExcerpt.excerptText,
        primaryExcerpt.excerptRubies,
        primaryExcerpt.excerptHighlights,
        primaryExcerpt.excerptRubyHighlights,
        secondaryExcerpt.excerptText,
        secondaryExcerpt.excerptRubies,
      );
    }
    return buildBilingualAlignment(
      primaryText,
      primaryRubies,
      primaryHighlights,
      primaryRubyHighlights,
      secondary.text,
      secondary.rubies,
    );
  });

  let hoveredRow = $derived.by<number | null>(() => {
    void alignment;
    return null;
  });
  let pinnedRow = $derived.by<number | null>(() => {
    void alignment;
    return null;
  });

  const attachAlignedGrid = createBilingualGridAttachment({
    onHover: (row) => {
      hoveredRow = row;
    },
    onTogglePin: (row) => {
      pinnedRow = pinnedRow === row ? null : row;
    },
  });
</script>

{#snippet localeHeader(
  locale: Locale,
  slot: "primary" | "secondary",
  textToCopy: string | null,
  badgeText: string | null = null,
)}
  {const isCopied = $derived(copiedSlot === slot)}
  {const copyLabel = $derived(formatMessage(t.search.results.copyLocaleText, { locale }))}
  <div class="flex items-center gap-1.5">
    <span lang="en" class="font-mono text-xs font-medium text-muted-foreground">{locale}</span>
    {#if badgeText !== null}
      <span
        class="inline-flex items-center rounded-full border border-diff-add-border bg-diff-add px-1.5 py-px text-[11px] font-medium text-diff-add-foreground"
      >
        {badgeText}
      </span>
    {/if}
    {#if textToCopy !== null && onCopyText !== undefined}
      {const handleCopy = $derived(onCopyText)}
      {const copyValue = $derived(textToCopy)}
      <button
        type="button"
        onclick={() => handleCopy(slot, copyValue)}
        aria-label={copyLabel}
        title={isCopied ? t.search.results.copiedText : copyLabel}
        class="inline-flex size-6 items-center justify-center rounded-sm text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
      >
        {#if isCopied}
          <Check class="size-3 text-diff-add-foreground" aria-hidden="true" />
        {:else}
          <Copy class="size-3" aria-hidden="true" />
        {/if}
      </button>
    {/if}
  </div>
{/snippet}

{#snippet toggleButton()}
  {#if collapsible && primaryExcerpt.isCollapsible}
    <div class="pt-1">
      <button
        type="button"
        aria-expanded={expanded}
        onclick={() => {
          expanded = !expanded;
        }}
        class="inline-flex items-center gap-1 rounded-md border border-border-subtle bg-surface-subtle px-2.5 py-1 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
      >
        {#if expanded}
          <ChevronUp class="size-3.5" aria-hidden="true" />
          <span>{t.search.results.collapseText}</span>
        {:else}
          <ChevronDown class="size-3.5" aria-hidden="true" />
          <span>
            {formatMessage(t.search.results.expandFullText, {
              lines: primaryExcerpt.fullLineCount,
              chars: primaryExcerpt.fullCharCount,
            })}
          </span>
        {/if}
      </button>
    </div>
  {/if}
{/snippet}

{#snippet clippedNotice(kind: "before" | "after", excerpt: ExcerptWindow)}
  {#if excerpt.mode === "lines"}
    {#if kind === "before" && excerpt.clippedBefore > 0}
      <p class="font-mono text-xs text-muted-foreground">
        {formatMessage(t.search.results.clippedBefore, { count: excerpt.clippedBefore })}
      </p>
    {:else if kind === "after" && excerpt.clippedAfter > 0}
      <p class="font-mono text-xs text-muted-foreground">
        {formatMessage(t.search.results.clippedAfter, { count: excerpt.clippedAfter })}
      </p>
    {/if}
  {/if}
{/snippet}

<div class="flex flex-col gap-2 text-sm leading-relaxed text-foreground">
  {#if secondaryLocale === null}
    {#if showCollapsed}
      {@render clippedNotice("before", primaryExcerpt)}
      <div lang={primaryLang}>
        <AnnotatedText
          text={primaryExcerpt.excerptText}
          rubies={primaryExcerpt.excerptRubies}
          highlights={primaryExcerpt.excerptHighlights}
          rubyHighlights={primaryExcerpt.excerptRubyHighlights}
        />
      </div>
      {@render clippedNotice("after", primaryExcerpt)}
    {:else}
      <div lang={primaryLang}>
        <AnnotatedText
          text={primaryText}
          rubies={primaryRubies}
          highlights={primaryHighlights}
          rubyHighlights={primaryRubyHighlights}
        />
      </div>
    {/if}
    {@render toggleButton()}
  {:else if secondary === null}
    <div class="grid gap-3 md:grid-cols-2 md:gap-0">
      <div class="flex min-w-0 flex-col gap-1.5 md:pr-4 md:pl-2">
        {#if showLocaleHeaders}
          {@render localeHeader(primaryLocale, "primary", primaryText)}
        {/if}
        {#if showCollapsed}
          {@render clippedNotice("before", primaryExcerpt)}
          <div lang={primaryLang}>
            <AnnotatedText
              text={primaryExcerpt.excerptText}
              rubies={primaryExcerpt.excerptRubies}
              highlights={primaryExcerpt.excerptHighlights}
              rubyHighlights={primaryExcerpt.excerptRubyHighlights}
            />
          </div>
          {@render clippedNotice("after", primaryExcerpt)}
        {:else}
          <div lang={primaryLang}>
            <AnnotatedText
              text={primaryText}
              rubies={primaryRubies}
              highlights={primaryHighlights}
              rubyHighlights={primaryRubyHighlights}
            />
          </div>
        {/if}
      </div>
      <div
        class="flex min-w-0 flex-col gap-1.5 rounded-lg border border-border-subtle bg-card/80 p-3 md:rounded-none md:border-0 md:border-l md:bg-transparent md:p-0 md:pr-2 md:pl-4"
      >
        {#if showLocaleHeaders}
          {@render localeHeader(secondaryLocale, "secondary", null)}
        {/if}
        <p class="text-xs text-muted-foreground italic">
          {formatMessage(t.search.results.noSecondary, { locale: secondaryLocale })}
        </p>
      </div>
    </div>
    {@render toggleButton()}
  {:else if alignment !== null && alignment.aligned}
    <div {@attach attachAlignedGrid} class="hidden md:grid md:grid-cols-2 md:gap-x-0 md:gap-y-0.5">
      {#if showLocaleHeaders}
        <div class="pr-4 pb-1 pl-2">
          {@render localeHeader(primaryLocale, "primary", primaryText)}
        </div>
        <div class="border-l border-border-subtle pb-1 pl-4">
          {@render localeHeader(secondaryLocale, "secondary", secondary.text, secondaryAddedBadge)}
        </div>
      {/if}
      {#if showCollapsed && secondaryExcerpt !== null && (primaryExcerpt.clippedBefore > 0 || secondaryExcerpt.clippedBefore > 0)}
        <div class="pr-4 pb-0.5 pl-2">
          {@render clippedNotice("before", primaryExcerpt)}
        </div>
        <div class="border-l border-border-subtle pb-0.5 pl-4">
          {@render clippedNotice("before", secondaryExcerpt)}
        </div>
      {/if}
      {#each alignment.rows as row (row.index)}
        {const isBlank = $derived(row.primaryText.length === 0 && row.secondaryText.length === 0)}
        {const isPinned = $derived(!isBlank && pinnedRow === row.index)}
        {const isHovered = $derived(!isBlank && !isPinned && hoveredRow === row.index)}
        <div
          lang={primaryLang}
          data-bilingual-row={isBlank ? undefined : row.index}
          data-pinned={isPinned ? "true" : undefined}
          class={cn(
            "min-w-0 rounded-l-md border-l-2 py-1 pr-4 pl-2 transition-colors",
            isPinned ? "border-l-primary" : "border-l-transparent",
            isPinned ? "bg-accent/65" : isHovered ? "bg-accent/35" : "",
          )}
        >
          {#if row.primaryText.length > 0}
            <AnnotatedText
              text={row.primaryText}
              rubies={row.primaryRubies}
              highlights={row.primaryHighlights}
              rubyHighlights={row.primaryRubyHighlights}
            />
          {:else}
            <span class="block min-h-4" aria-hidden="true">&nbsp;</span>
          {/if}
        </div>
        <div
          lang={secondaryLang}
          data-bilingual-row={isBlank ? undefined : row.index}
          data-pinned={isPinned ? "true" : undefined}
          class={cn(
            "min-w-0 rounded-r-md border-l border-border-subtle py-1 pr-2 pl-4 transition-colors",
            isPinned ? "bg-accent/65" : isHovered ? "bg-accent/35" : "",
          )}
        >
          {#if row.secondaryText.length > 0}
            <AnnotatedText text={row.secondaryText} rubies={row.secondaryRubies} />
          {:else}
            <span class="block min-h-4" aria-hidden="true">&nbsp;</span>
          {/if}
        </div>
      {/each}
      {#if showCollapsed && secondaryExcerpt !== null && (primaryExcerpt.clippedAfter > 0 || secondaryExcerpt.clippedAfter > 0)}
        <div class="pt-0.5 pr-4 pl-2">
          {@render clippedNotice("after", primaryExcerpt)}
        </div>
        <div class="border-l border-border-subtle pt-0.5 pl-4">
          {@render clippedNotice("after", secondaryExcerpt)}
        </div>
      {/if}
    </div>

    <div class="flex flex-col gap-3 md:hidden">
      <div class="flex min-w-0 flex-col gap-1.5">
        {#if showLocaleHeaders}
          {@render localeHeader(primaryLocale, "primary", primaryText)}
        {/if}
        {#if showCollapsed}
          {@render clippedNotice("before", primaryExcerpt)}
          <div lang={primaryLang}>
            <AnnotatedText
              text={primaryExcerpt.excerptText}
              rubies={primaryExcerpt.excerptRubies}
              highlights={primaryExcerpt.excerptHighlights}
              rubyHighlights={primaryExcerpt.excerptRubyHighlights}
            />
          </div>
          {@render clippedNotice("after", primaryExcerpt)}
        {:else}
          <div lang={primaryLang}>
            <AnnotatedText
              text={primaryText}
              rubies={primaryRubies}
              highlights={primaryHighlights}
              rubyHighlights={primaryRubyHighlights}
            />
          </div>
        {/if}
      </div>
      <div
        class="flex min-w-0 flex-col gap-1.5 rounded-lg border border-border-subtle bg-card/80 p-3"
      >
        {#if showLocaleHeaders}
          {@render localeHeader(secondaryLocale, "secondary", secondary.text, secondaryAddedBadge)}
        {/if}
        {#if showCollapsed && secondaryExcerpt !== null}
          {@render clippedNotice("before", secondaryExcerpt)}
          <div lang={secondaryLang}>
            <AnnotatedText
              text={secondaryExcerpt.excerptText}
              rubies={secondaryExcerpt.excerptRubies}
            />
          </div>
          {@render clippedNotice("after", secondaryExcerpt)}
        {:else}
          <div lang={secondaryLang}>
            <AnnotatedText text={secondary.text} rubies={secondary.rubies} />
          </div>
        {/if}
      </div>
    </div>
    {@render toggleButton()}
  {:else}
    <div class="grid gap-3 md:grid-cols-2 md:gap-0">
      <div class="flex min-w-0 flex-col gap-1.5 md:pr-4 md:pl-2">
        {#if showLocaleHeaders}
          {@render localeHeader(primaryLocale, "primary", primaryText)}
        {/if}
        {#if showCollapsed}
          {@render clippedNotice("before", primaryExcerpt)}
          <div lang={primaryLang}>
            <AnnotatedText
              text={primaryExcerpt.excerptText}
              rubies={primaryExcerpt.excerptRubies}
              highlights={primaryExcerpt.excerptHighlights}
              rubyHighlights={primaryExcerpt.excerptRubyHighlights}
            />
          </div>
          {@render clippedNotice("after", primaryExcerpt)}
        {:else}
          <div lang={primaryLang}>
            <AnnotatedText
              text={primaryText}
              rubies={primaryRubies}
              highlights={primaryHighlights}
              rubyHighlights={primaryRubyHighlights}
            />
          </div>
        {/if}
      </div>
      <div
        class="flex min-w-0 flex-col gap-1.5 rounded-lg border border-border-subtle bg-card/80 p-3 md:rounded-none md:border-0 md:border-l md:bg-transparent md:p-0 md:pr-2 md:pl-4"
      >
        {#if showLocaleHeaders}
          {@render localeHeader(secondaryLocale, "secondary", secondary.text, secondaryAddedBadge)}
        {/if}
        {#if showCollapsed && secondaryExcerpt !== null}
          {@render clippedNotice("before", secondaryExcerpt)}
          <div lang={secondaryLang}>
            <AnnotatedText
              text={secondaryExcerpt.excerptText}
              rubies={secondaryExcerpt.excerptRubies}
            />
          </div>
          {@render clippedNotice("after", secondaryExcerpt)}
        {:else}
          <div lang={secondaryLang}>
            <AnnotatedText text={secondary.text} rubies={secondary.rubies} />
          </div>
        {/if}
      </div>
    </div>
    {@render toggleButton()}
  {/if}
</div>
