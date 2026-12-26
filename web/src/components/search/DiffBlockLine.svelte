<script lang="ts">
  import AnnotatedText from "@/components/search/AnnotatedText.svelte";
  import type { HighlightSpan, RubyAnnotation, RubyHighlight } from "@/generated/types";
  import type { AnnotatedDiffBlock } from "@/lib/text-render.ts";

  interface Props {
    block: AnnotatedDiffBlock;
  }

  let { block }: Props = $props();
</script>

{#snippet blockText(
  text: string,
  rubies: readonly RubyAnnotation[],
  highlights: readonly HighlightSpan[],
  rubyHighlights: readonly RubyHighlight[] = [],
)}
  {#if text.length > 0}
    <AnnotatedText {text} {rubies} {highlights} {rubyHighlights} />
  {:else}
    <span class="block min-h-4" aria-hidden="true">&nbsp;</span>
  {/if}
{/snippet}

{#if block.kind === "equal"}
  {@render blockText(block.text, block.rubies, block.highlights, block.rubyHighlights)}
{:else if block.kind === "insert"}
  <ins
    class="block rounded-md border border-diff-add-border bg-diff-add px-2 py-0.5 text-diff-add-foreground no-underline"
  >
    {@render blockText(block.text, block.rubies, block.highlights, block.rubyHighlights)}
  </ins>
{:else if block.kind === "delete"}
  <del
    class="block rounded-md border border-diff-del-border bg-diff-del px-2 py-0.5 break-words whitespace-pre-wrap text-diff-del-foreground line-through"
  >
    {#if block.text.length === 0}<span class="block min-h-4" aria-hidden="true">
        &nbsp;
      </span>{:else if block.highlights.length > 0}<AnnotatedText
        text={block.text}
        rubies={[]}
        highlights={block.highlights}
      />{:else}{block.text}{/if}
  </del>
{:else}
  <span class="break-words whitespace-pre-wrap">
    {#each block.segments as segment, segIndex (segIndex)}{#if segment.op === "delete"}<del
          class="rounded-xs border border-diff-del-border bg-diff-del px-0.5 text-diff-del-foreground line-through"
        >
          {#if segment.highlights.length > 0}<AnnotatedText
              text={segment.text}
              rubies={[]}
              highlights={segment.highlights}
            />{:else}{segment.text}{/if}
        </del>{:else if segment.op === "insert"}<ins
          class="rounded-xs border border-diff-add-border bg-diff-add px-0.5 text-diff-add-foreground no-underline"
        >
          {#if segment.rubies.length > 0 || segment.highlights.length > 0 || segment.rubyHighlights.length > 0}<AnnotatedText
              text={segment.text}
              rubies={segment.rubies}
              highlights={segment.highlights}
              rubyHighlights={segment.rubyHighlights}
            />{:else}{segment.text}{/if}
        </ins>{:else}<AnnotatedText
          text={segment.text}
          rubies={segment.rubies}
          highlights={segment.highlights}
          rubyHighlights={segment.rubyHighlights}
        />{/if}{/each}
  </span>
{/if}
