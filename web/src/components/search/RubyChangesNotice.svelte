<script lang="ts">
  import { getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import type { RubyChangeEntry } from "@/lib/text-render.ts";

  interface Props {
    changes: readonly RubyChangeEntry[];
    lang?: string;
  }

  let { changes, lang }: Props = $props();

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
</script>

{#if changes.length > 0}
  <div
    class="mt-1.5 flex flex-wrap items-center gap-x-1.5 gap-y-1 text-xs leading-snug text-muted-foreground"
  >
    <span class="shrink-0 font-medium">{t.search.results.rubyChangesLabel}</span>
    {#each changes as change, idx (`${change.kind}-${idx}`)}
      {#if idx > 0}
        <span class="text-border" aria-hidden="true">·</span>
      {/if}
      {#if change.kind === "added"}
        <ins
          {lang}
          class="inline-flex items-center rounded-xs border border-diff-add-border bg-diff-add px-1 py-px text-diff-add-foreground no-underline"
        >
          {change.text}
        </ins>
      {:else if change.kind === "deleted"}
        <del
          {lang}
          class="inline-flex items-center rounded-xs border border-diff-del-border bg-diff-del px-1 py-px text-diff-del-foreground line-through"
        >
          {change.text}
        </del>
      {:else if change.kind === "modified"}
        <span class="inline-flex flex-wrap items-center gap-1">
          {#each change.oldTexts as oldText, oldIdx (oldIdx)}
            <del
              {lang}
              class="inline-flex items-center rounded-xs border border-diff-del-border bg-diff-del px-1 py-px text-diff-del-foreground line-through"
            >
              {oldText}
            </del>
          {/each}
          <span aria-hidden="true">→</span>
          {#each change.newTexts as newText, newIdx (newIdx)}
            <ins
              {lang}
              class="inline-flex items-center rounded-xs border border-diff-add-border bg-diff-add px-1 py-px text-diff-add-foreground no-underline"
            >
              {newText}
            </ins>
          {/each}
        </span>
      {:else}
        <span class="inline-flex flex-wrap items-center gap-1">
          <span {lang} class="font-medium text-ruby-foreground">{change.text}</span>
          {#if change.oldAnchor !== null && change.newAnchor !== null && change.oldAnchor !== change.newAnchor}
            <del
              {lang}
              class="inline-flex items-center rounded-xs border border-diff-del-border bg-diff-del px-1 py-px text-diff-del-foreground line-through"
            >
              {change.oldAnchor}
            </del>
            <span aria-hidden="true">→</span>
            <ins
              {lang}
              class="inline-flex items-center rounded-xs border border-diff-add-border bg-diff-add px-1 py-px text-diff-add-foreground no-underline"
            >
              {change.newAnchor}
            </ins>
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
