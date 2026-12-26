<script lang="ts" module>
  import ChevronsUpDown from "@lucide/svelte/icons/chevrons-up-down";

  import { i18n } from "@/lib/i18n.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  export { expandDiffBtn };
</script>

<script lang="ts">
  import DiffBlockLine from "@/components/search/DiffBlockLine.svelte";
  import RubyChangesNotice from "@/components/search/RubyChangesNotice.svelte";
  import type { HighlightSpan, RubyAnnotation, RubyHighlight } from "@/generated/types";
  import {
    annotateDiffBlocks,
    buildRubyChanges,
    collapseDiffBlocks,
    type DiffBlock,
  } from "@/lib/text-render.ts";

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

  let p: Props = $props();
  const rubies = $derived(p.rubies ?? []);
  const entries = $derived(
    collapseDiffBlocks(
      annotateDiffBlocks(
        p.blocks,
        p.text,
        rubies,
        p.highlights ?? [],
        p.rubyHighlights ?? [],
        p.oldHighlights ?? [],
      ),
    ),
  );
  const rubyChanges = $derived(
    p.oldRubies !== undefined
      ? buildRubyChanges(p.oldRubies, rubies, {
          oldText: p.oldText,
          newText: p.text,
          baseTextChanged: p.blocks.some((b) => b.kind !== "equal"),
        })
      : [],
  );
  let expanded = $derived.by<Record<string, boolean>>(() => (void p.blocks, {}));
</script>

{#snippet expandDiffBtn(count: number, onclick: () => void, extraClass = "")}
  <button
    type="button"
    {onclick}
    class={cn(
      "ui-btn my-1 w-full border-dashed bg-card/70 text-muted-foreground hover:text-foreground",
      extraClass,
    )}
  >
    <ChevronsUpDown class="size-3.5" aria-hidden="true" />
    <span>{i18n.count(i18n.t.search.results.expandUnchangedDiff, count)}</span>
  </button>
{/snippet}

<div
  class={cn(
    "flex flex-col gap-1 leading-relaxed text-foreground",
    p.textSize === "xs" ? "text-xs" : "text-sm",
  )}
>
  {#each entries as entry (entry.kind === "collapsed" ? entry.id : `block-${entry.index}`)}
    {#if entry.kind === "collapsed"}
      {#if expanded[entry.id]}
        {#each entry.blocks as eqBlock, i (`${entry.id}-${i}`)}
          <div lang={p.lang}><DiffBlockLine block={eqBlock} /></div>
        {/each}
      {:else}
        {@render expandDiffBtn(entry.count, () => (expanded = { ...expanded, [entry.id]: true }))}
      {/if}
    {:else}
      <div lang={p.lang}><DiffBlockLine block={entry.block} /></div>
    {/if}
  {/each}
  <RubyChangesNotice changes={rubyChanges} lang={p.lang} />
</div>
