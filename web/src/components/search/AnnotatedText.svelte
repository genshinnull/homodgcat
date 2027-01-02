<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import { onDestroy } from "svelte";

  import type * as T from "@/generated/types";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import { createRubyLayoutAttachment } from "@/lib/ruby-layout.ts";
  import { buildAnnotatedRuns, type HighlightSlice } from "@/lib/text-render.ts";
  import { ClipboardCopy } from "@/lib/ui.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  const CLIP = ["rounded-xs px-0.5", "rounded-r-xs pr-0.5", "rounded-l-xs pl-0.5", ""] as const;
  const markCls = (s: HighlightSlice) =>
    cn("bg-mark text-mark-foreground", CLIP[(s.clipLeft ? 1 : 0) + (s.clipRight ? 2 : 0)]);

  let p: {
    text: string;
    rubies: readonly T.RubyAnnotation[];
    highlights?: readonly T.HighlightSpan[];
    rubyHighlights?: readonly T.RubyHighlight[];
    class?: string;
  } = $props();
  const cb = new ClipboardCopy();
  onDestroy(cb.dispose);
  const runs = $derived(
    buildAnnotatedRuns(p.text, p.rubies, p.highlights ?? [], p.rubyHighlights ?? []),
  );
  const hasRubies = $derived(runs.some((r) => r.kind === "ruby"));
  const attachRuby = $derived(
    hasRubies ? createRubyLayoutAttachment(runs, p.class, i18n.lang) : undefined,
  );
  const scope = $derived(`${p.text}\0${p.rubies.length}\0`);
</script>

{#snippet rs(slices: readonly HighlightSlice[])}
  {#each slices as s, i (i)}
    {#if s.highlighted}
      <mark class={markCls(s)}>
        {s.text}
      </mark>
    {:else}
      {s.text}
    {/if}
  {/each}
{/snippet}

{#if hasRubies}
  <span class="sr-only select-none" role="status" aria-live="polite">
    {cb.copiedId?.startsWith(scope) ? i18n.t.common.copied : ""}
  </span>
{/if}<span {@attach attachRuby} class={cn("break-words whitespace-pre-wrap", p.class)}>
  {#each runs as run, idx (idx)}
    {#if run.kind === "text"}
      {@render rs(run.slices)}
    {:else}
      {const id = $derived(`${scope}${idx}`)}{const ok = $derived(cb.isCopied(id))}
      <span class="ruby-unit" data-ruby-wrap>
        <span class="ruby-strut" data-ruby-strut aria-hidden="true"></span
        ><span class="ruby-anchor-wrap">
          {#if run.prefixSlices.length}
            <span data-ruby-prefix>
              {@render rs(run.prefixSlices)}
            </span>
          {/if}{#if run.anchorMode === "single"}
            <span data-ruby-anchor="single">
              {@render rs(run.baseSlices)}
            </span>
          {/if}{#if run.suffixSlices.length}
            <span data-ruby-suffix>
              {@render rs(run.suffixSlices)}
            </span>
          {/if}<button
            type="button"
            class="ruby-float"
            data-ruby-float
            data-copied={ok ? "true" : undefined}
            onclick={() => void cb.copy(id, run.rubyText, 1500)}
            aria-label={`${i18n.t.search.results.copyRuby}: ${run.rubyText}`}
            title={ok ? i18n.t.common.copied : i18n.t.search.results.copyRuby}
          >
            {@render rs(run.rubySlices)}<span class="ruby-copied-check" aria-hidden="true">
              <Check class="size-2.5" />
            </span>
          </button>
        </span>
      </span>
    {/if}
  {/each}
</span>
