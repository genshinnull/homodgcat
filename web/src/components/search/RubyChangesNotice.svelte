<script lang="ts">
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { RubyChangeEntry } from "@/lib/text-render.ts";

  interface Props {
    changes: readonly RubyChangeEntry[];
    lang?: string;
  }

  let { changes, lang }: Props = $props();
</script>

{#snippet insChip(value: string)}
  <ins
    {lang}
    class="inline-flex items-center rounded-xs border border-diff-add-border bg-diff-add px-1 py-px text-diff-add-foreground no-underline"
  >
    {value}
  </ins>
{/snippet}

{#snippet delChip(value: string)}
  <del
    {lang}
    class="inline-flex items-center rounded-xs border border-diff-del-border bg-diff-del px-1 py-px text-diff-del-foreground line-through"
  >
    {value}
  </del>
{/snippet}

{#if changes.length > 0}
  <div
    class="mt-1.5 flex flex-wrap items-center gap-x-1.5 gap-y-1 text-xs leading-snug text-muted-foreground"
  >
    <span class="shrink-0 font-medium">{i18n.t.search.results.rubyChangesLabel}</span>
    {#each changes as change, idx (`${change.kind}-${idx}`)}
      {#if idx > 0}
        <span class="text-border" aria-hidden="true">·</span>
      {/if}
      {#if change.kind === "added"}
        {@render insChip(change.text)}
      {:else if change.kind === "deleted"}
        {@render delChip(change.text)}
      {:else if change.kind === "modified"}
        <span class="inline-flex flex-wrap items-center gap-1">
          {#each change.oldTexts as oldText, oldIdx (oldIdx)}
            {@render delChip(oldText)}
          {/each}
          <span aria-hidden="true">→</span>
          {#each change.newTexts as newText, newIdx (newIdx)}
            {@render insChip(newText)}
          {/each}
        </span>
      {:else}
        <span class="inline-flex flex-wrap items-center gap-1">
          <span {lang} class="font-medium text-ruby-foreground">{change.text}</span>
          {#if change.oldAnchor !== null && change.newAnchor !== null && change.oldAnchor !== change.newAnchor}
            {@render delChip(change.oldAnchor)}
            <span aria-hidden="true">→</span>
            {@render insChip(change.newAnchor)}
          {:else}
            <span lang="en" class="font-mono text-[11px]">
              @{change.oldOffset} → @{change.newOffset}
            </span>
          {/if}
        </span>
      {/if}
    {/each}
  </div>
{/if}
