<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import ChevronsUpDown from "@lucide/svelte/icons/chevrons-up-down";
  import Copy from "@lucide/svelte/icons/copy";

  import AnnotatedText from "@/components/search/AnnotatedText.svelte";
  import BilingualText from "@/components/search/BilingualText.svelte";
  import DiffBlockLine from "@/components/search/DiffBlockLine.svelte";
  import DiffView from "@/components/search/DiffView.svelte";
  import RubyChangesNotice from "@/components/search/RubyChangesNotice.svelte";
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
    buildBilingualDiffAlignment,
    buildRubyChanges,
    collapseBilingualDiffRows,
    type BilingualDiffRow,
    type DiffBlock,
  } from "@/lib/text-render.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    primaryLocale: Locale;
    primaryText: string;
    primaryRubies?: readonly RubyAnnotation[];
    primaryOldRubies?: readonly RubyAnnotation[];
    primaryOldText?: string;
    primaryHighlights?: readonly HighlightSpan[];
    primaryRubyHighlights?: readonly RubyHighlight[];
    primaryOldHighlights?: readonly HighlightSpan[];
    primaryDiff: readonly DiffBlock[];
    secondaryLocale: Locale;
    secondary: SecondaryText | null;
    secondaryDiffOverride?: readonly DiffBlock[];
    secondaryOldRubies?: readonly RubyAnnotation[];
    secondaryOldText?: string;
    showLocaleHeaders?: boolean;
    copiedSlot?: "primary" | "secondary" | null;
    onCopyText?: (slot: "primary" | "secondary", text: string) => void;
  }

  let {
    primaryLocale,
    primaryText,
    primaryRubies = [],
    primaryOldRubies,
    primaryOldText,
    primaryHighlights = [],
    primaryRubyHighlights = [],
    primaryOldHighlights = [],
    primaryDiff,
    secondaryLocale,
    secondary,
    secondaryDiffOverride,
    secondaryOldRubies,
    secondaryOldText,
    showLocaleHeaders = true,
    copiedSlot = null,
    onCopyText,
  }: Props = $props();

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const primaryLang = $derived(primaryLocale === "CHS" ? "zh-Hans" : "en");
  const secondaryLang = $derived(secondaryLocale === "CHS" ? "zh-Hans" : "en");
  const effectiveSecondaryDiff = $derived<readonly DiffBlock[]>(
    secondaryDiffOverride ??
      (secondary?.change?.kind === "modified" ? (secondary.change.diff ?? []) : []),
  );
  const effectiveSecondaryOldRubies = $derived<readonly RubyAnnotation[] | undefined>(
    secondaryOldRubies ??
      (secondary?.change?.kind === "modified" ? secondary.change.old_rubies : undefined),
  );
  const effectiveSecondaryOldHighlights = $derived<readonly HighlightSpan[]>(
    secondary?.change?.kind === "modified" ? (secondary.change.old_text_highlights ?? []) : [],
  );
  const secondaryAddedBadge = $derived(
    secondary?.change?.kind === "added" ? t.search.results.changeAdded : null,
  );
  const primaryBaseTextChanged = $derived(primaryDiff.some((block) => block.kind !== "equal"));
  const secondaryBaseTextChanged = $derived(
    effectiveSecondaryDiff.some((block) => block.kind !== "equal"),
  );
  const primaryRubyChanges = $derived(
    primaryOldRubies !== undefined
      ? buildRubyChanges(primaryOldRubies, primaryRubies, {
          oldText: primaryOldText,
          newText: primaryText,
          baseTextChanged: primaryBaseTextChanged,
        })
      : [],
  );
  const secondaryRubyChanges = $derived(
    secondary !== null && effectiveSecondaryOldRubies !== undefined
      ? buildRubyChanges(effectiveSecondaryOldRubies, secondary.rubies, {
          oldText: secondaryOldText,
          newText: secondary.text,
          baseTextChanged: secondaryBaseTextChanged,
        })
      : [],
  );

  const alignment = $derived.by(() => {
    if (secondary === null) {
      return null;
    }
    return buildBilingualDiffAlignment(
      primaryDiff,
      secondary.text,
      secondary.rubies,
      effectiveSecondaryDiff,
      {
        text: primaryText,
        rubies: primaryRubies,
        highlights: primaryHighlights,
        rubyHighlights: primaryRubyHighlights,
        oldHighlights: primaryOldHighlights,
        secondaryOldHighlights: effectiveSecondaryOldHighlights,
      },
    );
  });

  const entries = $derived(
    alignment !== null && alignment.aligned ? collapseBilingualDiffRows(alignment.rows) : [],
  );

  let expandedChunks = $derived.by<Record<string, boolean>>(() => {
    void alignment;
    return {};
  });
  let hoveredRow = $derived.by<number | null>(() => {
    void alignment;
    return null;
  });
  let pinnedRow = $derived.by<number | null>(() => {
    void alignment;
    return null;
  });

  function expandChunk(id: string): void {
    expandedChunks = { ...expandedChunks, [id]: true };
  }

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
  badgeText: string | null,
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

{#snippet primaryUnalignedBody()}
  {#if primaryDiff.length > 0}
    <DiffView
      blocks={primaryDiff}
      text={primaryText}
      rubies={primaryRubies}
      oldRubies={primaryOldRubies}
      oldText={primaryOldText}
      highlights={primaryHighlights}
      rubyHighlights={primaryRubyHighlights}
      oldHighlights={primaryOldHighlights}
      lang={primaryLang}
    />
  {:else}
    <div class="flex flex-col">
      <BilingualText
        {primaryLocale}
        {primaryText}
        {primaryRubies}
        {primaryHighlights}
        {primaryRubyHighlights}
        secondaryLocale={null}
        secondary={null}
      />
      <RubyChangesNotice changes={primaryRubyChanges} lang={primaryLang} />
    </div>
  {/if}
{/snippet}

{#snippet secondaryUnalignedBody(sec: SecondaryText)}
  {#if effectiveSecondaryDiff.length > 0}
    <DiffView
      blocks={effectiveSecondaryDiff}
      text={sec.text}
      rubies={sec.rubies}
      oldRubies={effectiveSecondaryOldRubies}
      oldText={secondaryOldText}
      oldHighlights={effectiveSecondaryOldHighlights}
      lang={secondaryLang}
    />
  {:else}
    <div class="flex flex-col">
      <BilingualText
        primaryLocale={secondaryLocale}
        primaryText={sec.text}
        primaryRubies={sec.rubies}
        secondaryLocale={null}
        secondary={null}
      />
      <RubyChangesNotice changes={secondaryRubyChanges} lang={secondaryLang} />
    </div>
  {/if}
{/snippet}

{#snippet alignedRow(row: BilingualDiffRow)}
  {const isPinned = $derived(!row.isBlank && pinnedRow === row.index)}
  {const isHovered = $derived(!row.isBlank && !isPinned && hoveredRow === row.index)}
  <div
    lang={primaryLang}
    data-bilingual-row={row.isBlank ? undefined : row.index}
    data-pinned={isPinned ? "true" : undefined}
    class={cn(
      "flex min-w-0 flex-col gap-1 rounded-l-md border-l-2 py-1 pr-4 pl-2 transition-colors",
      isPinned ? "border-l-primary" : "border-l-transparent",
      isPinned ? "bg-accent/65" : isHovered ? "bg-accent/35" : "",
    )}
  >
    {#if row.primary.kind === "diff"}
      {#each row.primary.blocks as block, blockIndex (`p-${row.index}-${blockIndex}`)}
        <DiffBlockLine {block} />
      {/each}
    {:else if row.primary.text.length > 0}
      <AnnotatedText
        text={row.primary.text}
        rubies={row.primary.rubies}
        highlights={row.primary.highlights}
        rubyHighlights={row.primary.rubyHighlights}
      />
    {:else}
      <span class="block min-h-4" aria-hidden="true">&nbsp;</span>
    {/if}
  </div>
  <div
    lang={secondaryLang}
    data-bilingual-row={row.isBlank ? undefined : row.index}
    data-pinned={isPinned ? "true" : undefined}
    class={cn(
      "flex min-w-0 flex-col gap-1 rounded-r-md border-l border-border-subtle py-1 pr-2 pl-4 transition-colors",
      isPinned ? "bg-accent/65" : isHovered ? "bg-accent/35" : "",
    )}
  >
    {#if row.secondary.kind === "diff"}
      {#each row.secondary.blocks as block, blockIndex (`s-${row.index}-${blockIndex}`)}
        <DiffBlockLine {block} />
      {/each}
    {:else if row.secondary.text.length > 0}
      <AnnotatedText text={row.secondary.text} rubies={row.secondary.rubies} />
    {:else}
      <span class="block min-h-4" aria-hidden="true">&nbsp;</span>
    {/if}
  </div>
{/snippet}

{#if secondary === null}
  <div class="grid gap-3 md:grid-cols-2 md:gap-0">
    <div class="flex min-w-0 flex-col gap-1.5 md:pr-4 md:pl-2">
      {#if showLocaleHeaders}
        {@render localeHeader(primaryLocale, "primary", primaryText, null)}
      {/if}
      {@render primaryUnalignedBody()}
    </div>
    <div
      class="flex min-w-0 flex-col gap-1.5 rounded-lg border border-border-subtle bg-card/80 p-3 md:rounded-none md:border-0 md:border-l md:bg-transparent md:p-0 md:pr-2 md:pl-4"
    >
      {#if showLocaleHeaders}
        {@render localeHeader(secondaryLocale, "secondary", null, null)}
      {/if}
      <p class="text-xs text-muted-foreground italic">
        {formatMessage(t.search.results.noSecondary, { locale: secondaryLocale })}
      </p>
    </div>
  </div>
{:else if alignment !== null && alignment.aligned}
  <div
    {@attach attachAlignedGrid}
    class="hidden text-sm leading-relaxed text-foreground md:grid md:grid-cols-2 md:gap-x-0 md:gap-y-0.5"
  >
    {#if showLocaleHeaders}
      <div class="pr-4 pb-1 pl-2">
        {@render localeHeader(primaryLocale, "primary", primaryText, null)}
      </div>
      <div class="border-l border-border-subtle pb-1 pl-4">
        {@render localeHeader(secondaryLocale, "secondary", secondary.text, secondaryAddedBadge)}
      </div>
    {/if}

    {#each entries as entry (entry.kind === "collapsed" ? entry.id : `row-${entry.row.index}`)}
      {#if entry.kind === "collapsed"}
        {#if expandedChunks[entry.id]}
          {#each entry.rows as row (row.index)}
            {@render alignedRow(row)}
          {/each}
        {:else}
          <button
            type="button"
            onclick={() => expandChunk(entry.id)}
            class="col-span-2 my-1 flex w-full items-center justify-center gap-1.5 rounded-md border border-dashed border-border bg-card/70 px-3 py-1.5 text-xs font-medium text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring"
          >
            <ChevronsUpDown class="size-3.5" aria-hidden="true" />
            <span>
              {formatMessage(t.search.results.expandUnchangedDiff, { count: entry.count })}
            </span>
          </button>
        {/if}
      {:else}
        {@render alignedRow(entry.row)}
      {/if}
    {/each}

    {#if primaryRubyChanges.length > 0 || secondaryRubyChanges.length > 0}
      <div class="pr-4 pl-2">
        <RubyChangesNotice changes={primaryRubyChanges} lang={primaryLang} />
      </div>
      <div class="border-l border-border-subtle pr-2 pl-4">
        <RubyChangesNotice changes={secondaryRubyChanges} lang={secondaryLang} />
      </div>
    {/if}
  </div>

  <div class="flex flex-col gap-3 md:hidden">
    <div class="flex min-w-0 flex-col gap-1.5">
      {#if showLocaleHeaders}
        {@render localeHeader(primaryLocale, "primary", primaryText, null)}
      {/if}
      {@render primaryUnalignedBody()}
    </div>
    <div
      class="flex min-w-0 flex-col gap-1.5 rounded-lg border border-border-subtle bg-card/80 p-3"
    >
      {#if showLocaleHeaders}
        {@render localeHeader(secondaryLocale, "secondary", secondary.text, secondaryAddedBadge)}
      {/if}
      {@render secondaryUnalignedBody(secondary)}
    </div>
  </div>
{:else}
  <div class="grid gap-3 md:grid-cols-2 md:gap-0">
    <div class="flex min-w-0 flex-col gap-1.5 md:pr-4 md:pl-2">
      {#if showLocaleHeaders}
        {@render localeHeader(primaryLocale, "primary", primaryText, null)}
      {/if}
      {@render primaryUnalignedBody()}
    </div>
    <div
      class="flex min-w-0 flex-col gap-1.5 rounded-lg border border-border-subtle bg-card/80 p-3 md:rounded-none md:border-0 md:border-l md:bg-transparent md:p-0 md:pr-2 md:pl-4"
    >
      {#if showLocaleHeaders}
        {@render localeHeader(secondaryLocale, "secondary", secondary.text, secondaryAddedBadge)}
      {/if}
      {@render secondaryUnalignedBody(secondary)}
    </div>
  </div>
{/if}
