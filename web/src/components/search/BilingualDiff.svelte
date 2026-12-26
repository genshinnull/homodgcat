<script lang="ts">
  import AnnotatedText from "@/components/search/AnnotatedText.svelte";
  import BilingualText, {
    bilingualPair,
    localeHeader,
    type BilingualCopyOpts,
  } from "@/components/search/BilingualText.svelte";
  import DiffBlockLine from "@/components/search/DiffBlockLine.svelte";
  import DiffView, { expandDiffBtn } from "@/components/search/DiffView.svelte";
  import RubyChangesNotice from "@/components/search/RubyChangesNotice.svelte";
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

  let p: Props = $props();
  const showHdr = $derived(p.showLocaleHeaders ?? true);
  const pRubies = $derived(p.primaryRubies ?? []);
  const pHl = $derived(p.primaryHighlights ?? []);
  const pRubyHl = $derived(p.primaryRubyHighlights ?? []);
  const pOldHl = $derived(p.primaryOldHighlights ?? []);
  const priLang = $derived(p.primaryLocale === "CHS" ? "zh-Hans" : "en");
  const secLang = $derived(p.secondaryLocale === "CHS" ? "zh-Hans" : "en");
  const secMod = $derived(p.secondary?.change?.kind === "modified" ? p.secondary.change : null);
  const secDiff = $derived<readonly DiffBlock[]>(p.secondaryDiffOverride ?? secMod?.diff ?? []);
  const secOldRubies = $derived(p.secondaryOldRubies ?? secMod?.old_rubies);
  const secOldHl = $derived(secMod?.old_text_highlights ?? []);
  const secAdded = $derived(
    p.secondary?.change?.kind === "added" ? i18n.t.search.results.changeAdded : null,
  );
  const copy = $derived<BilingualCopyOpts>({ slot: p.copiedSlot ?? null, fn: p.onCopyText });

  const rubyDiff = (
    oldR: readonly RubyAnnotation[] | undefined,
    rubies: readonly RubyAnnotation[],
    oldText: string | undefined,
    newText: string,
    diff: readonly DiffBlock[],
  ) =>
    oldR !== undefined
      ? buildRubyChanges(oldR, rubies, {
          oldText,
          newText,
          baseTextChanged: diff.some((b) => b.kind !== "equal"),
        })
      : [];

  const priRubyChanges = $derived(
    rubyDiff(p.primaryOldRubies, pRubies, p.primaryOldText, p.primaryText, p.primaryDiff),
  );
  const secRubyChanges = $derived(
    p.secondary !== null
      ? rubyDiff(secOldRubies, p.secondary.rubies, p.secondaryOldText, p.secondary.text, secDiff)
      : [],
  );
  const alignment = $derived(
    p.secondary === null
      ? null
      : buildBilingualDiffAlignment(p.primaryDiff, p.secondary.text, p.secondary.rubies, secDiff, {
          text: p.primaryText,
          rubies: pRubies,
          highlights: pHl,
          rubyHighlights: pRubyHl,
          oldHighlights: pOldHl,
          secondaryOldHighlights: secOldHl,
        }),
  );
  const entries = $derived(alignment?.aligned ? collapseBilingualDiffRows(alignment.rows) : []);

  let expanded = $derived.by<Record<string, boolean>>(() => (void alignment, {}));
  let hoveredRow = $derived.by<number | null>(() => (void alignment, null));
  let pinnedRow = $derived.by<number | null>(() => (void alignment, null));
  const attachGrid = createBilingualGridAttachment({
    onHover: (row) => (hoveredRow = row),
    onTogglePin: (row) => (pinnedRow = pinnedRow === row ? null : row),
  });
</script>

{#snippet alignedRow(row: BilingualDiffRow)}
  {const isPinned = $derived(!row.isBlank && pinnedRow === row.index)}
  {const isHovered = $derived(!row.isBlank && !isPinned && hoveredRow === row.index)}
  {#each [true, false] as isPri (isPri)}
    {const cell = $derived(isPri ? row.primary : row.secondary)}
    <div
      lang={isPri ? priLang : secLang}
      data-side={isPri ? "primary" : "secondary"}
      data-bilingual-row={row.isBlank ? undefined : row.index}
      data-hovered={isHovered ? "" : undefined}
      data-pinned={isPinned ? "true" : undefined}
      class="ui-bilingual-cell"
    >
      {#if cell.kind === "diff"}
        {#each cell.blocks as block, idx (`${isPri ? "p" : "s"}-${row.index}-${idx}`)}
          <DiffBlockLine {block} />
        {/each}
      {:else if cell.text.length > 0}
        <AnnotatedText
          text={cell.text}
          rubies={cell.rubies}
          highlights={isPri && row.primary.kind === "plain" ? row.primary.highlights : []}
          rubyHighlights={isPri && row.primary.kind === "plain" ? row.primary.rubyHighlights : []}
        />
      {:else}
        <span class="block min-h-4" aria-hidden="true">&nbsp;</span>
      {/if}
    </div>
  {/each}
{/snippet}

{#snippet primarySide()}
  {#if p.primaryDiff.length > 0}
    <DiffView
      blocks={p.primaryDiff}
      text={p.primaryText}
      rubies={pRubies}
      oldRubies={p.primaryOldRubies}
      oldText={p.primaryOldText}
      highlights={pHl}
      rubyHighlights={pRubyHl}
      oldHighlights={pOldHl}
      lang={priLang}
    />
  {:else}
    <div class="flex flex-col">
      <BilingualText
        primaryLocale={p.primaryLocale}
        primaryText={p.primaryText}
        primaryRubies={pRubies}
        primaryHighlights={pHl}
        primaryRubyHighlights={pRubyHl}
        secondaryLocale={null}
        secondary={null}
      />
      <RubyChangesNotice changes={priRubyChanges} lang={priLang} />
    </div>
  {/if}
{/snippet}

{#snippet secondarySide()}
  {#if p.secondary !== null}
    {#if secDiff.length > 0}
      <DiffView
        blocks={secDiff}
        text={p.secondary.text}
        rubies={p.secondary.rubies}
        oldRubies={secOldRubies}
        oldText={p.secondaryOldText}
        oldHighlights={secOldHl}
        lang={secLang}
      />
    {:else}
      <div class="flex flex-col">
        <BilingualText
          primaryLocale={p.secondaryLocale}
          primaryText={p.secondary.text}
          primaryRubies={p.secondary.rubies}
          secondaryLocale={null}
          secondary={null}
        />
        <RubyChangesNotice changes={secRubyChanges} lang={secLang} />
      </div>
    {/if}
  {/if}
{/snippet}

{#if alignment?.aligned && p.secondary !== null}
  <div
    {@attach attachGrid}
    class="hidden text-sm leading-relaxed text-foreground md:grid md:grid-cols-2 md:gap-x-0 md:gap-y-0.5"
  >
    {#if showHdr}
      <div class="pr-4 pb-1 pl-2">
        {@render localeHeader(p.primaryLocale, "primary", p.primaryText, copy)}
      </div>
      <div class="border-l border-border-subtle pb-1 pl-4">
        {@render localeHeader(p.secondaryLocale, "secondary", p.secondary.text, copy, secAdded)}
      </div>
    {/if}
    {#each entries as entry (entry.kind === "collapsed" ? entry.id : `row-${entry.row.index}`)}
      {#if entry.kind === "collapsed"}
        {#if expanded[entry.id]}
          {#each entry.rows as row (row.index)}{@render alignedRow(row)}{/each}
        {:else}
          {@render expandDiffBtn(
            entry.count,
            () => (expanded = { ...expanded, [entry.id]: true }),
            "col-span-2",
          )}
        {/if}
      {:else}
        {@render alignedRow(entry.row)}
      {/if}
    {/each}
    {#if priRubyChanges.length > 0 || secRubyChanges.length > 0}
      <div class="pr-4 pl-2"><RubyChangesNotice changes={priRubyChanges} lang={priLang} /></div>
      <div class="border-l border-border-subtle pr-2 pl-4">
        <RubyChangesNotice changes={secRubyChanges} lang={secLang} />
      </div>
    {/if}
  </div>
  {@render bilingualPair(
    true,
    showHdr,
    p.primaryLocale,
    p.primaryText,
    p.secondaryLocale,
    p.secondary.text,
    secAdded,
    copy,
    primarySide,
    secondarySide,
  )}
{:else}
  {@render bilingualPair(
    false,
    showHdr,
    p.primaryLocale,
    p.primaryText,
    p.secondaryLocale,
    p.secondary?.text ?? null,
    secAdded,
    copy,
    primarySide,
    secondarySide,
  )}
{/if}
