<script lang="ts">
  import ChevronsUpDown from "@lucide/svelte/icons/chevrons-up-down";

  import AnnotatedText from "@/components/search/AnnotatedText.svelte";
  import BilingualText from "@/components/search/BilingualText.svelte";
  import DiffBlockLine from "@/components/search/DiffBlockLine.svelte";
  import DiffView from "@/components/search/DiffView.svelte";
  import RubyChangesNotice from "@/components/search/RubyChangesNotice.svelte";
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

  const r = $derived(i18n.t.search.results);
  const primaryLang = $derived(primaryLocale === "CHS" ? "zh-Hans" : "en");
  const secondaryLang = $derived(secondaryLocale === "CHS" ? "zh-Hans" : "en");
  const secMod = $derived(secondary?.change?.kind === "modified" ? secondary.change : null);
  const secDiff = $derived<readonly DiffBlock[]>(secondaryDiffOverride ?? secMod?.diff ?? []);
  const secOldRubies = $derived(secondaryOldRubies ?? secMod?.old_rubies);
  const secOldHighlights = $derived(secMod?.old_text_highlights ?? []);
  const secondaryAddedBadge = $derived(secondary?.change?.kind === "added" ? r.changeAdded : null);

  const rubyChangesFor = (
    oldRubies: readonly RubyAnnotation[] | undefined,
    rubies: readonly RubyAnnotation[],
    oldText: string | undefined,
    newText: string,
    diff: readonly DiffBlock[],
  ) =>
    oldRubies !== undefined
      ? buildRubyChanges(oldRubies, rubies, {
          oldText,
          newText,
          baseTextChanged: diff.some((b) => b.kind !== "equal"),
        })
      : [];

  const primaryRubyChanges = $derived(
    rubyChangesFor(primaryOldRubies, primaryRubies, primaryOldText, primaryText, primaryDiff),
  );
  const secondaryRubyChanges = $derived(
    secondary !== null
      ? rubyChangesFor(secOldRubies, secondary.rubies, secondaryOldText, secondary.text, secDiff)
      : [],
  );
  const alignment = $derived(
    secondary === null
      ? null
      : buildBilingualDiffAlignment(primaryDiff, secondary.text, secondary.rubies, secDiff, {
          text: primaryText,
          rubies: primaryRubies,
          highlights: primaryHighlights,
          rubyHighlights: primaryRubyHighlights,
          oldHighlights: primaryOldHighlights,
          secondaryOldHighlights: secOldHighlights,
        }),
  );
  const entries = $derived(alignment?.aligned ? collapseBilingualDiffRows(alignment.rows) : []);

  let expandedChunks = $derived.by<Record<string, boolean>>(() => (void alignment, {}));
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

{#snippet alignedRow(row: BilingualDiffRow)}
  {const isPinned = $derived(!row.isBlank && pinnedRow === row.index)}
  {const isHovered = $derived(!row.isBlank && !isPinned && hoveredRow === row.index)}
  {const hl = $derived(isPinned ? "bg-accent/65" : isHovered ? "bg-accent/35" : "")}
  {#each [true, false] as isPrimary (isPrimary)}
    {const cell = $derived(isPrimary ? row.primary : row.secondary)}
    <div
      lang={isPrimary ? primaryLang : secondaryLang}
      data-bilingual-row={row.isBlank ? undefined : row.index}
      data-pinned={isPinned ? "true" : undefined}
      class={cn(
        "flex min-w-0 flex-col gap-1 py-1 transition-colors",
        isPrimary
          ? cn(
              "rounded-l-md border-l-2 pr-4 pl-2",
              isPinned ? "border-l-primary" : "border-l-transparent",
            )
          : "rounded-r-md border-l border-border-subtle pr-2 pl-4",
        hl,
      )}
    >
      {#if cell.kind === "diff"}
        {#each cell.blocks as block, idx (`${isPrimary ? "p" : "s"}-${row.index}-${idx}`)}
          <DiffBlockLine {block} />
        {/each}
      {:else if cell.text.length > 0}
        <AnnotatedText
          text={cell.text}
          rubies={cell.rubies}
          highlights={isPrimary && row.primary.kind === "plain" ? row.primary.highlights : []}
          rubyHighlights={isPrimary && row.primary.kind === "plain"
            ? row.primary.rubyHighlights
            : []}
        />
      {:else}
        <span class="block min-h-4" aria-hidden="true">&nbsp;</span>
      {/if}
    </div>
  {/each}
{/snippet}

{#snippet unalignedPair(mobileOnly: boolean)}
  <div class={mobileOnly ? "flex flex-col gap-3 md:hidden" : "grid gap-3 md:grid-cols-2 md:gap-0"}>
    <div class={cn("flex min-w-0 flex-col gap-1.5", !mobileOnly && "md:pr-4 md:pl-2")}>
      {#if showLocaleHeaders}{@render localeHeader(primaryLocale, "primary", primaryText)}{/if}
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
    </div>
    <div
      class={cn(
        "flex min-w-0 flex-col gap-1.5 rounded-lg border border-border-subtle bg-card/80 p-3",
        !mobileOnly &&
          "md:rounded-none md:border-0 md:border-l md:bg-transparent md:p-0 md:pr-2 md:pl-4",
      )}
    >
      {#if showLocaleHeaders}
        {@render localeHeader(
          secondaryLocale,
          "secondary",
          secondary?.text ?? null,
          secondaryAddedBadge,
        )}
      {/if}
      {#if secondary === null}
        <p class="text-xs text-muted-foreground italic">
          {i18n.fmt(r.noSecondary, { locale: secondaryLocale })}
        </p>
      {:else if secDiff.length > 0}
        <DiffView
          blocks={secDiff}
          text={secondary.text}
          rubies={secondary.rubies}
          oldRubies={secOldRubies}
          oldText={secondaryOldText}
          oldHighlights={secOldHighlights}
          lang={secondaryLang}
        />
      {:else}
        <div class="flex flex-col">
          <BilingualText
            primaryLocale={secondaryLocale}
            primaryText={secondary.text}
            primaryRubies={secondary.rubies}
            secondaryLocale={null}
            secondary={null}
          />
          <RubyChangesNotice changes={secondaryRubyChanges} lang={secondaryLang} />
        </div>
      {/if}
    </div>
  </div>
{/snippet}

{#if alignment?.aligned && secondary !== null}
  <div
    {@attach attachAlignedGrid}
    class="hidden text-sm leading-relaxed text-foreground md:grid md:grid-cols-2 md:gap-x-0 md:gap-y-0.5"
  >
    {#if showLocaleHeaders}
      <div class="pr-4 pb-1 pl-2">
        {@render localeHeader(primaryLocale, "primary", primaryText)}
      </div>
      <div class="border-l border-border-subtle pb-1 pl-4">
        {@render localeHeader(secondaryLocale, "secondary", secondary.text, secondaryAddedBadge)}
      </div>
    {/if}

    {#each entries as entry (entry.kind === "collapsed" ? entry.id : `row-${entry.row.index}`)}
      {#if entry.kind === "collapsed"}
        {#if expandedChunks[entry.id]}
          {#each entry.rows as row (row.index)}{@render alignedRow(row)}{/each}
        {:else}
          <button
            type="button"
            onclick={() => (expandedChunks = { ...expandedChunks, [entry.id]: true })}
            class="col-span-2 my-1 flex w-full items-center justify-center gap-1.5 rounded-md border border-dashed border-border bg-card/70 px-3 py-1.5 text-xs font-medium text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:-outline-offset-2"
          >
            <ChevronsUpDown class="size-3.5" aria-hidden="true" />
            <span>{i18n.count(r.expandUnchangedDiff, entry.count)}</span>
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
  {@render unalignedPair(true)}
{:else}
  {@render unalignedPair(false)}
{/if}
