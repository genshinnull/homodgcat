<script lang="ts" module>
  import ChevronsUpDown from "@lucide/svelte/icons/chevrons-up-down";

  import AnnotatedText from "@/components/search/AnnotatedText.svelte";
  import type * as T from "@/generated/types";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import * as TR from "@/lib/text-render.ts";
  import { cn } from "@/lib/utils.ts";

  type Rich = {
    readonly text: string;
    readonly rubies?: readonly T.RubyAnnotation[];
    readonly highlights: readonly T.HighlightSpan[];
    readonly rubyHighlights?: readonly T.RubyHighlight[];
  };
  const TONE = [
    "border-diff-del-border bg-diff-del text-diff-del-foreground line-through",
    "border-diff-add-border bg-diff-add text-diff-add-foreground no-underline",
  ] as const;
  export const computeRubyDiff = (
    oldR: readonly T.RubyAnnotation[] | undefined,
    rubies: readonly T.RubyAnnotation[],
    oldText: string | undefined,
    newText: string | undefined,
    blocks: readonly TR.DiffBlock[],
  ) =>
    oldR
      ? TR.buildRubyChanges(oldR, rubies, {
          oldText,
          newText,
          baseTextChanged: blocks.some((b) => b.kind !== "equal"),
        })
      : [];
  export { diffBlockLine, expandDiffBtn, rubyChangesNotice };
</script>

<script lang="ts">
  let p: {
    blocks: readonly TR.DiffBlock[];
    text?: string;
    rubies?: readonly T.RubyAnnotation[];
    oldRubies?: readonly T.RubyAnnotation[];
    oldText?: string;
    highlights?: readonly T.HighlightSpan[];
    rubyHighlights?: readonly T.RubyHighlight[];
    oldHighlights?: readonly T.HighlightSpan[];
    lang?: string;
    textSize?: "sm" | "xs";
  } = $props();
  const rubies = $derived(p.rubies ?? []);
  const entries = $derived(
    TR.collapseDiffBlocks(
      TR.annotateDiffBlocks(
        p.blocks,
        p.text,
        rubies,
        p.highlights ?? [],
        p.rubyHighlights ?? [],
        p.oldHighlights ?? [],
      ),
    ),
  );
  const rubyChanges = $derived(computeRubyDiff(p.oldRubies, rubies, p.oldText, p.text, p.blocks));
  let expanded = $derived.by<Record<string, boolean>>(() => (void p.blocks, {}));
</script>

{#snippet rich(it: Rich, force = false)}
  {#if !it.text}
    <span class="block min-h-4" aria-hidden="true">&nbsp;</span>
  {:else if force || it.rubies?.length || it.highlights.length || it.rubyHighlights?.length}
    <AnnotatedText
      text={it.text}
      rubies={it.rubies ?? []}
      highlights={it.highlights}
      rubyHighlights={it.rubyHighlights ?? []}
    />
  {:else}
    {it.text}
  {/if}
{/snippet}
{#snippet diffBlockLine(b: TR.AnnotatedDiffBlock)}
  {#if b.kind === "equal"}
    {@render rich(b, true)}
  {:else if b.kind === "replace"}
    <span class="break-words whitespace-pre-wrap">
      {#each b.segments as s, i (i)}
        {#if s.op === "equal"}
          {@render rich(s, true)}
        {:else}
          <svelte:element
            this={s.op === "insert" ? "ins" : "del"}
            class={cn("rounded-xs border px-0.5", TONE[+(s.op === "insert")])}
          >
            {@render rich(s)}
          </svelte:element>
        {/if}
      {/each}
    </span>
  {:else}
    <svelte:element
      this={b.kind === "insert" ? "ins" : "del"}
      class={cn(
        "block rounded-md border px-2 py-0.5",
        b.kind === "delete" && "break-words whitespace-pre-wrap",
        TONE[+(b.kind === "insert")],
      )}
    >
      {@render rich(b, b.kind === "insert")}
    </svelte:element>
  {/if}
{/snippet}
{#snippet chip(v: string, lang: string | undefined, add: boolean)}
  <svelte:element
    this={add ? "ins" : "del"}
    {lang}
    class={cn("inline-flex items-center rounded-xs border px-1 py-px", TONE[+add])}
  >
    {v}
  </svelte:element>
{/snippet}
{#snippet rubyChangesNotice(changes: readonly TR.RubyChangeEntry[], lang?: string)}
  {#if changes.length}
    <div class="ui-row-sm mt-1.5 gap-y-1 text-xs leading-snug text-muted-foreground">
      <span class="shrink-0 font-medium">{i18n.t.search.results.rubyChangesLabel}</span>
      {#each changes as c, idx (`${c.kind}-${idx}`)}
        {#if idx}<span class="text-border" aria-hidden="true">·</span>{/if}
        {#if c.kind === "added" || c.kind === "deleted"}
          {@render chip(c.text, lang, c.kind === "added")}
        {:else}
          <span class="inline-flex flex-wrap items-center gap-1">
            {#if c.kind === "modified"}
              {#each c.oldTexts as t, i (i)}{@render chip(t, lang, false)}{/each}<span
                aria-hidden="true"
              >
                →
              </span>{#each c.newTexts as t, i (i)}{@render chip(t, lang, true)}{/each}
            {:else}
              <span {lang} class="font-medium text-ruby-foreground">{c.text}</span>
              {#if c.oldAnchor !== null && c.newAnchor !== null && c.oldAnchor !== c.newAnchor}
                {@render chip(c.oldAnchor, lang, false)}<span aria-hidden="true">
                  →
                </span>{@render chip(c.newAnchor, lang, true)}
              {:else}
                <span lang="en" class="ui-meta-xs">@{c.oldOffset} → @{c.newOffset}</span>
              {/if}
            {/if}
          </span>
        {/if}
      {/each}
    </div>
  {/if}
{/snippet}
{#snippet expandDiffBtn(count: number, onclick: () => void, extra = "")}
  <button
    type="button"
    {onclick}
    class={cn(
      "ui-btn my-1 w-full border-dashed bg-card/70 text-muted-foreground hover:text-foreground",
      extra,
    )}
  >
    <ChevronsUpDown class="size-3.5" /><span>
      {i18n.count(i18n.t.search.results.expandUnchangedDiff, count)}
    </span>
  </button>
{/snippet}

<div class={cn("ui-stack-xs leading-relaxed", p.textSize === "xs" ? "text-xs" : "text-sm")}>
  {#each entries as e (e.kind === "collapsed" ? e.id : `b-${e.index}`)}
    {#if e.kind === "collapsed" && !expanded[e.id]}
      {@render expandDiffBtn(e.count, () => (expanded = { ...expanded, [e.id]: true }))}
    {:else}
      {#each
        e.kind === "collapsed"
          ? e.blocks
          : [e.block] as blk, i (`${e.kind === "collapsed" ? e.id : e.index}-${i}`)
      }
        <div lang={p.lang}>{@render diffBlockLine(blk)}</div>
      {/each}
    {/if}
  {/each}
  {@render rubyChangesNotice(rubyChanges, p.lang)}
</div>
