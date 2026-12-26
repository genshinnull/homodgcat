<script lang="ts" module>
  import type { Snippet } from "svelte";

  import { CopyButton, StatusBadge } from "@/components/shared";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Locale } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  export interface BilingualCopyOpts {
    readonly slot: "primary" | "secondary" | null;
    readonly fn?: (slot: "primary" | "secondary", text: string) => void;
  }

  export { bilingualPair, localeHeader };
</script>

<script lang="ts">
  import ChevronDown from "@lucide/svelte/icons/chevron-down";
  import ChevronUp from "@lucide/svelte/icons/chevron-up";

  import AnnotatedText from "@/components/search/AnnotatedText.svelte";
  import type {
    HighlightSpan,
    RubyAnnotation,
    RubyHighlight,
    SecondaryText,
  } from "@/generated/types";
  import { createBilingualGridAttachment } from "@/lib/bilingual-grid.ts";
  import {
    buildBilingualAlignment,
    buildExcerptWindow,
    buildMatchedLineExcerpt,
    type ExcerptWindow,
  } from "@/lib/text-render.ts";

  interface Props {
    primaryLocale: Locale;
    primaryText: string;
    primaryRubies: readonly RubyAnnotation[];
    primaryHighlights?: readonly HighlightSpan[];
    primaryRubyHighlights?: readonly RubyHighlight[];
    secondaryLocale: Locale | null;
    secondary: SecondaryText | null;
    showLocaleHeaders?: boolean;
    collapsible?: boolean;
    copiedSlot?: "primary" | "secondary" | null;
    onCopyText?: (slot: "primary" | "secondary", text: string) => void;
  }

  let p: Props = $props();
  let expanded = $state(false);

  const r = $derived(i18n.t.search.results);
  const showHdr = $derived(p.showLocaleHeaders ?? true);
  const canCollapse = $derived(p.collapsible ?? true);
  const priLang = $derived(p.primaryLocale === "CHS" ? "zh-Hans" : "en");
  const secLang = $derived(p.secondaryLocale === "CHS" ? "zh-Hans" : "en");
  const secAdded = $derived(p.secondary?.change?.kind === "added" ? r.changeAdded : null);
  const copy = $derived<BilingualCopyOpts>({ slot: p.copiedSlot ?? null, fn: p.onCopyText });
  const pHl = $derived(p.primaryHighlights ?? []);
  const pRubyHl = $derived(p.primaryRubyHighlights ?? []);
  const priEx = $derived(buildExcerptWindow(p.primaryText, p.primaryRubies, pHl, pRubyHl));
  const secEx = $derived.by(() => {
    if (p.secondary === null) return null;
    const base = buildExcerptWindow(p.secondary.text, p.secondary.rubies);
    return priEx.mode === "lines" && base.fullLineCount === priEx.fullLineCount
      ? buildMatchedLineExcerpt(
          p.secondary.text,
          p.secondary.rubies,
          priEx.startLine,
          priEx.endLine,
        )
      : base;
  });
  const collapsed = $derived(canCollapse && !expanded && priEx.isCollapsible);
  const alignment = $derived.by(() => {
    if (p.secondaryLocale === null || p.secondary === null) return null;
    if (collapsed && (priEx.mode !== "lines" || secEx?.mode !== "lines")) return null;
    const ex = collapsed && secEx !== null;
    return buildBilingualAlignment(
      ex ? priEx.excerptText : p.primaryText,
      ex ? priEx.excerptRubies : p.primaryRubies,
      ex ? priEx.excerptHighlights : pHl,
      ex ? priEx.excerptRubyHighlights : pRubyHl,
      ex ? secEx.excerptText : p.secondary.text,
      ex ? secEx.excerptRubies : p.secondary.rubies,
    );
  });

  let hoveredRow = $derived.by<number | null>(() => (void alignment, null));
  let pinnedRow = $derived.by<number | null>(() => (void alignment, null));
  const attachGrid = createBilingualGridAttachment({
    onHover: (row) => (hoveredRow = row),
    onTogglePin: (row) => (pinnedRow = pinnedRow === row ? null : row),
  });
</script>

{#snippet localeHeader(
  locale: Locale,
  slot: "primary" | "secondary",
  text: string | null,
  copyOpts: BilingualCopyOpts,
  badge: string | null = null,
)}
  <div class="flex items-center gap-1.5">
    <span lang="en" class="ui-meta font-medium">{locale}</span>
    {#if badge !== null}<StatusBadge tone="add" class="px-1.5">{badge}</StatusBadge>{/if}
    {#if text !== null && copyOpts.fn !== undefined}
      <CopyButton
        copied={copyOpts.slot === slot}
        onclick={() => copyOpts.fn?.(slot, text)}
        label={i18n.fmt(i18n.t.search.results.copyLocaleText, { locale })}
        copiedLabel={i18n.t.search.results.copiedText}
        variant="ghost"
        class="rounded-sm"
      />
    {/if}
  </div>
{/snippet}

{#snippet bilingualPair(
  mobileOnly: boolean,
  showHeaders: boolean,
  priLoc: Locale,
  priText: string,
  secLoc: Locale,
  secText: string | null,
  secBadge: string | null,
  copyOpts: BilingualCopyOpts,
  priBody: Snippet,
  secBody: Snippet,
)}
  <div class={mobileOnly ? "flex flex-col gap-3 md:hidden" : "grid gap-3 md:grid-cols-2 md:gap-0"}>
    <div class={cn("flex min-w-0 flex-col gap-1.5", !mobileOnly && "md:pr-4 md:pl-2")}>
      {#if showHeaders}{@render localeHeader(priLoc, "primary", priText, copyOpts)}{/if}
      {@render priBody()}
    </div>
    <div
      class={cn(
        "ui-panel-subtle flex min-w-0 flex-col gap-1.5 bg-card/80 p-3",
        !mobileOnly &&
          "md:rounded-none md:border-0 md:border-l md:bg-transparent md:p-0 md:pr-2 md:pl-4",
      )}
    >
      {#if showHeaders}{@render localeHeader(secLoc, "secondary", secText, copyOpts, secBadge)}{/if}
      {#if secText === null}
        <p class="text-xs text-muted-foreground italic">
          {i18n.fmt(i18n.t.search.results.noSecondary, { locale: secLoc })}
        </p>
      {:else}
        {@render secBody()}
      {/if}
    </div>
  </div>
{/snippet}

{#snippet clipped(kind: "before" | "after", ex: ExcerptWindow)}
  {#if ex.mode === "lines"}
    {const count = $derived(kind === "before" ? ex.clippedBefore : ex.clippedAfter)}
    {#if count > 0}<p class="ui-meta">
        {i18n.fmt(kind === "before" ? r.clippedBefore : r.clippedAfter, { count })}
      </p>{/if}
  {/if}
{/snippet}

{#snippet clippedRow(kind: "before" | "after")}
  {#if collapsed && secEx !== null && ((kind === "before" ? priEx.clippedBefore : priEx.clippedAfter) > 0 || (kind === "before" ? secEx.clippedBefore : secEx.clippedAfter) > 0)}
    {const pad = $derived(kind === "before" ? "pb-0.5" : "pt-0.5")}
    <div class={cn(pad, "pr-4 pl-2")}>{@render clipped(kind, priEx)}</div>
    <div class={cn(pad, "border-l border-border-subtle pl-4")}>{@render clipped(kind, secEx)}</div>
  {/if}
{/snippet}

{#snippet primaryBody()}
  {#if collapsed}{@render clipped("before", priEx)}{/if}
  <div lang={priLang}>
    <AnnotatedText
      text={collapsed ? priEx.excerptText : p.primaryText}
      rubies={collapsed ? priEx.excerptRubies : p.primaryRubies}
      highlights={collapsed ? priEx.excerptHighlights : pHl}
      rubyHighlights={collapsed ? priEx.excerptRubyHighlights : pRubyHl}
    />
  </div>
  {#if collapsed}{@render clipped("after", priEx)}{/if}
{/snippet}

{#snippet secondaryBody()}
  {#if p.secondary !== null}
    {const ex = $derived(collapsed ? secEx : null)}
    {#if ex}{@render clipped("before", ex)}{/if}
    <div lang={secLang}>
      <AnnotatedText
        text={ex ? ex.excerptText : p.secondary.text}
        rubies={ex ? ex.excerptRubies : p.secondary.rubies}
      />
    </div>
    {#if ex}{@render clipped("after", ex)}{/if}
  {/if}
{/snippet}

<div class="flex flex-col gap-2 text-sm leading-relaxed text-foreground">
  {#if p.secondaryLocale === null}
    {@render primaryBody()}
  {:else if alignment?.aligned && p.secondary !== null}
    <div {@attach attachGrid} class="hidden md:grid md:grid-cols-2 md:gap-x-0 md:gap-y-0.5">
      {#if showHdr}
        <div class="pr-4 pb-1 pl-2">
          {@render localeHeader(p.primaryLocale, "primary", p.primaryText, copy)}
        </div>
        <div class="border-l border-border-subtle pb-1 pl-4">
          {@render localeHeader(p.secondaryLocale, "secondary", p.secondary.text, copy, secAdded)}
        </div>
      {/if}
      {@render clippedRow("before")}
      {#each alignment.rows as row (row.index)}
        {const isBlank = $derived(!row.primaryText && !row.secondaryText)}
        {const isPinned = $derived(!isBlank && pinnedRow === row.index)}
        {const isHovered = $derived(!isBlank && !isPinned && hoveredRow === row.index)}
        {#each [true, false] as isPri (isPri)}
          {const txt = $derived(isPri ? row.primaryText : row.secondaryText)}
          <div
            lang={isPri ? priLang : secLang}
            data-side={isPri ? "primary" : "secondary"}
            data-bilingual-row={isBlank ? undefined : row.index}
            data-hovered={isHovered ? "" : undefined}
            data-pinned={isPinned ? "true" : undefined}
            class="ui-bilingual-cell"
          >
            {#if txt.length > 0}
              <AnnotatedText
                text={txt}
                rubies={isPri ? row.primaryRubies : row.secondaryRubies}
                highlights={isPri ? row.primaryHighlights : []}
                rubyHighlights={isPri ? row.primaryRubyHighlights : []}
              />
            {:else}
              <span class="block min-h-4" aria-hidden="true">&nbsp;</span>
            {/if}
          </div>
        {/each}
      {/each}
      {@render clippedRow("after")}
    </div>
    {@render bilingualPair(
      true,
      showHdr,
      p.primaryLocale,
      p.primaryText,
      p.secondaryLocale,
      p.secondary.text,
      secAdded,
      copy,
      primaryBody,
      secondaryBody,
    )}
  {:else}
    {@render bilingualPair(
      false,
      showHdr,
      p.primaryLocale,
      p.primaryText,
      p.secondaryLocale,
      p.secondary?.text ?? null,
      secAdded,
      copy,
      primaryBody,
      secondaryBody,
    )}
  {/if}

  {#if canCollapse && priEx.isCollapsible}
    <div class="pt-1">
      <button
        type="button"
        aria-expanded={expanded}
        data-size="sm"
        data-variant="subtle"
        onclick={() => (expanded = !expanded)}
        class="ui-btn px-2.5"
      >
        {#if expanded}
          <ChevronUp class="size-3.5" aria-hidden="true" /><span>{r.collapseText}</span>
        {:else}
          <ChevronDown class="size-3.5" aria-hidden="true" />
          <span>
            {i18n.fmt(r.expandFullText, { lines: priEx.fullLineCount, chars: priEx.fullCharCount })}
          </span>
        {/if}
      </button>
    </div>
  {/if}
</div>
