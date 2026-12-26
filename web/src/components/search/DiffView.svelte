<script lang="ts">
  import ChevronsUpDown from "@lucide/svelte/icons/chevrons-up-down";

  import DiffBlockLine from "@/components/search/DiffBlockLine.svelte";
  import RubyChangesNotice from "@/components/search/RubyChangesNotice.svelte";
  import type { HighlightSpan, RubyAnnotation, RubyHighlight } from "@/generated/types";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import {
    annotateDiffBlocks,
    buildRubyChanges,
    collapseDiffBlocks,
    type DiffBlock,
  } from "@/lib/text-render.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    blocks: readonly DiffBlock[];
    text?: string;
    rubies?: readonly RubyAnnotation[];
    oldRubies?: readonly RubyAnnotation[];
    oldText?: string;
    highlights?: readonly HighlightSpan[];
    rubyHighlights?: readonly RubyHighlight[];
    oldHighlights?: readonly HighlightSpan[];
    lang?: string;
    textSize?: "sm" | "xs";
  }

  let {
    blocks,
    text,
    rubies = [],
    oldRubies,
    oldText,
    highlights = [],
    rubyHighlights = [],
    oldHighlights = [],
    lang,
    textSize = "sm",
  }: Props = $props();

  const entries = $derived(
    collapseDiffBlocks(
      annotateDiffBlocks(blocks, text, rubies, highlights, rubyHighlights, oldHighlights),
    ),
  );
  const rubyChanges = $derived(
    oldRubies !== undefined
      ? buildRubyChanges(oldRubies, rubies, {
          oldText,
          newText: text,
          baseTextChanged: blocks.some((block) => block.kind !== "equal"),
        })
      : [],
  );
  let expandedChunks = $derived.by<Record<string, boolean>>(() => (void blocks, {}));
</script>

<div
  class={cn(
    "flex flex-col gap-1 leading-relaxed text-foreground",
    textSize === "xs" ? "text-xs" : "text-sm",
  )}
>
  {#each entries as entry (entry.kind === "collapsed" ? entry.id : `block-${entry.index}`)}
    {#if entry.kind === "collapsed"}
      {#if expandedChunks[entry.id]}
        {#each entry.blocks as eqBlock, offset (`${entry.id}-${offset}`)}
          <div {lang}><DiffBlockLine block={eqBlock} /></div>
        {/each}
      {:else}
        <button
          type="button"
          onclick={() => {
            expandedChunks = { ...expandedChunks, [entry.id]: true };
          }}
          class="my-1 flex w-full items-center justify-center gap-1.5 rounded-md border border-dashed border-border bg-card/70 px-3 py-1.5 text-xs font-medium text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:-outline-offset-2"
        >
          <ChevronsUpDown class="size-3.5" aria-hidden="true" />
          <span>{i18n.count(i18n.t.search.results.expandUnchangedDiff, entry.count)}</span>
        </button>
      {/if}
    {:else}
      <div {lang}><DiffBlockLine block={entry.block} /></div>
    {/if}
  {/each}

  <RubyChangesNotice changes={rubyChanges} {lang} />
</div>
