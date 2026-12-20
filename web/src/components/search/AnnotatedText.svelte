<script lang="ts">
  import type { HighlightSpan, RubyAnnotation, RubyHighlight } from "@/generated/types";
  import { buildAnnotatedRuns, type HighlightSlice } from "@/lib/text-render.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    text: string;
    rubies: readonly RubyAnnotation[];
    highlights?: readonly HighlightSpan[];
    rubyHighlights?: readonly RubyHighlight[];
    class?: string;
  }

  let { text, rubies, highlights = [], rubyHighlights = [], class: className }: Props = $props();

  const runs = $derived(buildAnnotatedRuns(text, rubies, highlights, rubyHighlights));
</script>

{#snippet renderSlices(
  slices: readonly HighlightSlice[],
)}{#each slices as slice, sliceIndex (sliceIndex)}{#if slice.highlighted}<mark
        class="rounded-xs bg-mark px-0.5 text-mark-foreground"
      >
        {slice.text}
      </mark>{:else}{slice.text}{/if}{/each}{/snippet}

<span class={cn("break-words whitespace-pre-wrap", className)}>
  {#each runs as run, runIndex (runIndex)}{#if run.kind === "text"}{@render renderSlices(
        run.slices,
      )}{:else}<ruby>
        {@render renderSlices(run.baseSlices)}<rt>{@render renderSlices(run.rubySlices)}</rt>
      </ruby>{/if}{/each}
</span>
