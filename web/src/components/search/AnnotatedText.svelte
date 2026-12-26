<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import { onDestroy } from "svelte";

  import type { HighlightSpan, RubyAnnotation, RubyHighlight } from "@/generated/types";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import { createRubyLayoutAttachment } from "@/lib/ruby-layout.ts";
  import { buildAnnotatedRuns, type HighlightSlice } from "@/lib/text-render.ts";
  import { ClipboardCopy } from "@/lib/ui.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    text: string;
    rubies: readonly RubyAnnotation[];
    highlights?: readonly HighlightSpan[];
    rubyHighlights?: readonly RubyHighlight[];
    class?: string;
  }

  let { text, rubies, highlights = [], rubyHighlights = [], class: className }: Props = $props();

  const clipboard = new ClipboardCopy();
  onDestroy(clipboard.dispose);

  const runs = $derived(buildAnnotatedRuns(text, rubies, highlights, rubyHighlights));
  const hasRubies = $derived(runs.some((run) => run.kind === "ruby"));
  const attachRubyLayout = $derived(
    hasRubies ? createRubyLayoutAttachment(runs, className, i18n.lang) : undefined,
  );
  const copyScope = $derived(`${text}\0${rubies.length}\0`);
  const copiedAnnouncement = $derived(
    clipboard.copiedId !== null && clipboard.copiedId.startsWith(copyScope)
      ? i18n.t.search.results.copiedRuby
      : "",
  );
</script>

{#snippet renderSlices(
  slices: readonly HighlightSlice[],
)}{#each slices as slice, sliceIndex (sliceIndex)}{#if slice.highlighted}<mark
        class={cn(
          "bg-mark text-mark-foreground",
          slice.clipLeft && slice.clipRight
            ? ""
            : slice.clipLeft
              ? "rounded-r-xs pr-0.5"
              : slice.clipRight
                ? "rounded-l-xs pl-0.5"
                : "rounded-xs px-0.5",
        )}
      >
        {slice.text}
      </mark>{:else}{slice.text}{/if}{/each}{/snippet}

{#if hasRubies}<span class="sr-only select-none" role="status" aria-live="polite">
    {copiedAnnouncement}
  </span>{/if}<span
  {@attach attachRubyLayout}
  class={cn("break-words whitespace-pre-wrap", className)}
>
  {#each runs as run, runIndex (runIndex)}{#if run.kind === "text"}{@render renderSlices(
        run.slices,
      )}{:else}{const copyId = $derived(`${copyScope}${runIndex}`)}{const isCopied = $derived(
        clipboard.isCopied(copyId),
      )}<span class="ruby-anchor-wrap" data-ruby-wrap>
        <span class="ruby-strut" data-ruby-strut aria-hidden="true"
        ></span>{#if run.prefixSlices.length > 0}<span data-ruby-prefix>
            {@render renderSlices(run.prefixSlices)}
          </span>{/if}{#if run.anchorMode === "single"}<span data-ruby-anchor="single">
            {@render renderSlices(run.baseSlices)}
          </span>{/if}{#if run.suffixSlices.length > 0}<span data-ruby-suffix>
            {@render renderSlices(run.suffixSlices)}
          </span>{/if}<button
          type="button"
          class="ruby-float"
          data-ruby-float
          data-copied={isCopied ? "true" : undefined}
          onclick={() => void clipboard.copy(copyId, run.rubyText, 1500)}
          aria-label={`${i18n.t.search.results.copyRuby}: ${run.rubyText}`}
          title={isCopied ? i18n.t.search.results.copiedRuby : i18n.t.search.results.copyRuby}
        >
          {@render renderSlices(run.rubySlices)}<span class="ruby-copied-check" aria-hidden="true">
            <Check class="size-2.5" />
          </span>
        </button>
      </span>{/if}{/each}
</span>
