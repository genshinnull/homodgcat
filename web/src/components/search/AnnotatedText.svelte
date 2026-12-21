<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import { onDestroy } from "svelte";

  import type { HighlightSpan, RubyAnnotation, RubyHighlight } from "@/generated/types";
  import { getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import { createRubyLayoutAttachment } from "@/lib/ruby-layout.ts";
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

  let copyTimer: ReturnType<typeof setTimeout> | null = null;
  let copySeq = 0;
  let destroyed = false;

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const runs = $derived(buildAnnotatedRuns(text, rubies, highlights, rubyHighlights));
  const hasRubies = $derived(runs.some((run) => run.kind === "ruby"));
  const attachRubyLayout = $derived(
    hasRubies ? createRubyLayoutAttachment(runs, className, uiLang) : undefined,
  );
  let copiedRunIndex = $derived.by<number | null>(() => {
    void runs;
    return null;
  });
  const copiedAnnouncement = $derived(copiedRunIndex !== null ? t.search.results.copiedRuby : "");

  onDestroy(() => {
    destroyed = true;
    if (copyTimer !== null) {
      clearTimeout(copyTimer);
      copyTimer = null;
    }
  });

  async function copyRubyText(runIndex: number, value: string): Promise<void> {
    if (typeof navigator === "undefined" || !navigator.clipboard?.writeText) {
      return;
    }
    const snapshot = runs;
    const seq = ++copySeq;
    try {
      await navigator.clipboard.writeText(value);
      if (destroyed || runs !== snapshot || seq !== copySeq) {
        return;
      }
      copiedRunIndex = runIndex;
      if (copyTimer !== null) {
        clearTimeout(copyTimer);
      }
      copyTimer = setTimeout(() => {
        if (!destroyed && runs === snapshot && seq === copySeq) {
          copiedRunIndex = null;
        }
        copyTimer = null;
      }, 1500);
    } catch {
      return;
    }
  }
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
  </span><span {@attach attachRubyLayout} class={cn("break-words whitespace-pre-wrap", className)}>
    {#each runs as run, runIndex (runIndex)}{#if run.kind === "text"}{@render renderSlices(
          run.slices,
        )}{:else}<span class="ruby-anchor-wrap" data-ruby-wrap>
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
            data-copied={copiedRunIndex === runIndex ? "true" : undefined}
            onclick={() => void copyRubyText(runIndex, run.rubyText)}
            aria-label={`${t.search.results.copyRuby}: ${run.rubyText}`}
            title={copiedRunIndex === runIndex
              ? t.search.results.copiedRuby
              : t.search.results.copyRuby}
          >
            {@render renderSlices(run.rubySlices)}<span
              class="ruby-copied-check"
              aria-hidden="true"
            >
              <Check class="size-2.5" />
            </span>
          </button>
        </span>{/if}{/each}
  </span>{:else}<span class={cn("break-words whitespace-pre-wrap", className)}>
    {#each runs as run, runIndex (runIndex)}{#if run.kind === "text"}{@render renderSlices(
          run.slices,
        )}{/if}{/each}
  </span>{/if}
