<script lang="ts" module>
  import type { Snippet } from "svelte";
  import { MediaQuery } from "svelte/reactivity";

  import { copyBtn } from "@/components/shared";
  import type * as T from "@/generated/types";
  import { createBilingualGridAttachment } from "@/lib/bilingual-grid.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Locale } from "@/lib/search-url.ts";
  import type { ClipboardCopy } from "@/lib/ui.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  export interface BilingualBaseProps {
    readonly primaryLocale: Locale;
    readonly primaryText: string;
    readonly secondaryLocale: Locale | null;
    readonly secondary: T.SecondaryText | null;
    readonly showLocaleHeaders?: boolean;
    readonly copy?: readonly [ClipboardCopy, string, number?];
  }
  export type CopyExtra = Omit<Parameters<typeof copyBtn>[0], "copied" | "onclick" | "label"> & {
    ms?: number;
  };
  const isMd = new MediaQuery("(min-width: 48rem)", false);
  const SEC_UNALIGNED =
    "md:rounded-none md:border-0 md:border-l md:bg-transparent md:p-0 md:pr-2 md:pl-4";
  const TEXT_GRID_C = "grid grid-cols-2 gap-x-0 gap-y-0.5 text-sm leading-relaxed text-foreground";
  const DIFF_GRID_C =
    "flex flex-col gap-2 text-sm leading-relaxed text-foreground md:grid md:grid-cols-2 md:gap-x-0 md:gap-y-0.5";
  const DIFF_PRI_CELL = "px-1 py-0.5 md:py-1 md:pr-4 md:pl-2";
  const DIFF_SEC_CELL =
    "rounded-md border border-border-subtle bg-surface-subtle/75 px-2.5 py-1.5 md:rounded-none md:rounded-r-md md:border-0 md:border-l md:bg-transparent md:py-1 md:pr-2 md:pl-4";
  export const localeLang = (loc: Locale | null): "zh-Hans" | "en" =>
    loc === "CHS" ? "zh-Hans" : "en";
  export const flipLocale = (loc: Locale): Locale => (loc === "CHS" ? "EN" : "CHS");
  export const makeSecondary = (
    text: string,
    extra?: Partial<T.SecondaryText>,
  ): T.SecondaryText => ({
    doc_id: 0,
    text,
    rubies: [],
    version_spans: "",
    pair_first_seen: "",
    ...extra,
  });
  export const copyProps = (
    cb: ClipboardCopy,
    id: string,
    text: string,
    label: string,
    x?: CopyExtra,
  ) => ({
    copied: cb.isCopied(id),
    onclick: () => void cb.copy(id, text, x?.ms),
    label,
    copiedLabel: i18n.t.common.copied,
    ...x,
  });
  export const localeCopy = (
    cb: ClipboardCopy,
    id: string,
    loc: Locale,
    text: string,
    x?: CopyExtra,
  ) =>
    copyProps(cb, id, text, i18n.fmt(i18n.t.search.results.copyLocaleText, { locale: loc }), {
      variant: "ghost",
      class: "rounded-sm",
      ...x,
    });
  export class RowSync {
    h = $state<number | null>(null);
    p = $state<number | null>(null);
    attach = createBilingualGridAttachment({
      onHover: (r) => (this.h = r),
      onTogglePin: (r) => (this.p = this.p === r ? null : r),
    });
    cell(pri: boolean, lang: string, i: number | null, extra?: string) {
      return {
        lang,
        "data-side": pri ? "primary" : "secondary",
        "data-bilingual-row": i ?? undefined,
        "data-hovered": i !== null && this.p !== i && this.h === i ? "" : undefined,
        "data-pinned": i !== null && this.p === i ? "true" : undefined,
        class: cn("ui-bilingual-cell", extra),
      };
    }
  }
  const hdrCopy = (b: BilingualBaseProps, pri: boolean) => {
    const loc = pri ? b.primaryLocale : b.secondaryLocale;
    const txt = pri ? b.primaryText : (b.secondary?.text ?? null);
    return b.copy && loc && txt !== null
      ? localeCopy(b.copy[0], `${b.copy[1]}:${pri ? "primary" : "secondary"}`, loc, txt, {
          ms: b.copy[2],
        })
      : null;
  };
</script>

<script lang="ts">
  import AnnotatedText from "@/components/search/AnnotatedText.svelte";
  import DiffView, * as DV from "@/components/search/DiffView.svelte";
  import * as Ic from "@/components/shared/icons.ts";
  import * as TR from "@/lib/text-render.ts";

  let p: BilingualBaseProps & {
    primaryRubies?: readonly T.RubyAnnotation[];
    primaryHighlights?: readonly T.HighlightSpan[];
    primaryRubyHighlights?: readonly T.RubyHighlight[];
    collapsible?: boolean;
    primaryDiff?: readonly TR.DiffBlock[];
    primaryOldRubies?: readonly T.RubyAnnotation[];
    primaryOldText?: string;
    primaryOldHighlights?: readonly T.HighlightSpan[];
    secondaryDiffOverride?: readonly TR.DiffBlock[];
    secondaryOldRubies?: readonly T.RubyAnnotation[];
    secondaryOldText?: string;
  } = $props();
  let expanded = $state(false);
  const r = $derived(i18n.t.search.results);
  const isDiff = $derived(p.primaryDiff !== undefined && p.secondaryLocale !== null);
  const pRubies = $derived(p.primaryRubies ?? []);
  const priLang = $derived(localeLang(p.primaryLocale));
  const secLang = $derived(localeLang(p.secondaryLocale));
  const pHl = $derived(p.primaryHighlights ?? []);
  const pRubyHl = $derived(p.primaryRubyHighlights ?? []);
  const priEx = $derived(
    isDiff ? null : TR.buildExcerptWindow(p.primaryText, pRubies, pHl, pRubyHl),
  );
  const secEx = $derived.by(() => {
    if (isDiff || !p.secondary || !priEx) return null;
    const base = TR.buildExcerptWindow(p.secondary.text, p.secondary.rubies);
    return priEx.mode === "lines" && base.fullLineCount === priEx.fullLineCount
      ? TR.buildMatchedLineExcerpt(
          p.secondary.text,
          p.secondary.rubies,
          priEx.startLine,
          priEx.endLine,
        )
      : base;
  });
  const collapsed = $derived(
    !isDiff && (p.collapsible ?? true) && !expanded && Boolean(priEx?.isCollapsible),
  );
  const textAlign = $derived.by(() => {
    const s = p.secondary;
    if (
      isDiff ||
      !p.secondaryLocale ||
      !s ||
      !priEx ||
      (collapsed && (priEx.mode !== "lines" || secEx?.mode !== "lines"))
    )
      return null;
    const e = collapsed && secEx !== null;
    return TR.buildBilingualAlignment(
      e ? priEx.excerptText : p.primaryText,
      e ? priEx.excerptRubies : pRubies,
      e ? priEx.excerptHighlights : pHl,
      e ? priEx.excerptRubyHighlights : pRubyHl,
      e ? secEx.excerptText : s.text,
      e ? secEx.excerptRubies : s.rubies,
    );
  });
  const secMod = $derived(p.secondary?.change?.kind === "modified" ? p.secondary.change : null);
  const secDiff = $derived<readonly TR.DiffBlock[]>(p.secondaryDiffOverride ?? secMod?.diff ?? []);
  const secOldR = $derived(p.secondaryOldRubies ?? secMod?.old_rubies);
  const secOldHl = $derived(secMod?.old_text_highlights ?? []);
  const priRC = $derived(
    isDiff
      ? DV.computeRubyDiff(
          p.primaryOldRubies,
          pRubies,
          p.primaryOldText,
          p.primaryText,
          p.primaryDiff!,
        )
      : [],
  );
  const secRC = $derived(
    isDiff && p.secondary
      ? DV.computeRubyDiff(
          secOldR,
          p.secondary.rubies,
          p.secondaryOldText,
          p.secondary.text,
          secDiff,
        )
      : [],
  );
  const diffAlign = $derived(
    isDiff && p.secondary
      ? TR.buildBilingualDiffAlignment(
          p.primaryDiff!,
          p.secondary.text,
          p.secondary.rubies,
          secDiff,
          {
            text: p.primaryText,
            rubies: pRubies,
            highlights: pHl,
            rubyHighlights: pRubyHl,
            oldHighlights: p.primaryOldHighlights ?? [],
            secondaryOldHighlights: secOldHl,
          },
        )
      : null,
  );
  const diffEntries = $derived(
    diffAlign?.aligned ? TR.collapseBilingualDiffRows(diffAlign.rows) : [],
  );
  let expDiff = $derived.by<Record<string, boolean>>(() => (void diffAlign, {}));
  const aligned = $derived(
    Boolean((isDiff ? diffAlign?.aligned : textAlign?.aligned) && p.secondary),
  );
  const sync = $derived.by(() => (void textAlign, void diffAlign, new RowSync()));
  const clipMsg = (before: boolean, ex: TR.ExcerptWindow | null) => {
    const n = ex?.mode === "lines" ? (before ? ex.clippedBefore : ex.clippedAfter) : 0;
    return n > 0 ? i18n.fmt(before ? r.clippedBefore : r.clippedAfter, { count: n }) : "";
  };
  const sideCls = (pri: boolean) =>
    cn(
      "flex min-w-0 flex-col gap-1.5",
      !pri && "ui-panel-subtle bg-card/80 p-3",
      !aligned && (pri ? "md:pr-4 md:pl-2" : SEC_UNALIGNED),
    );
  const textSideProps = (pri: boolean) => {
    const ex = collapsed ? (pri ? priEx : secEx) : null;
    return {
      m1: clipMsg(true, ex),
      m2: clipMsg(false, ex),
      lang: pri ? priLang : secLang,
      ann: {
        text: ex ? ex.excerptText : pri ? p.primaryText : p.secondary!.text,
        rubies: ex ? ex.excerptRubies : pri ? pRubies : p.secondary!.rubies,
        highlights: ex ? ex.excerptHighlights : pri ? pHl : [],
        rubyHighlights: ex ? ex.excerptRubyHighlights : pri ? pRubyHl : [],
      },
    };
  };
  const diffSideProps = (pri: boolean) => ({
    blocks: pri ? p.primaryDiff! : secDiff,
    text: pri ? p.primaryText : p.secondary!.text,
    rubies: pri ? pRubies : p.secondary!.rubies,
    oldRubies: pri ? p.primaryOldRubies : secOldR,
    oldText: pri ? p.primaryOldText : p.secondaryOldText,
    highlights: pri ? p.primaryHighlights : undefined,
    rubyHighlights: pri ? p.primaryRubyHighlights : undefined,
    oldHighlights: pri ? p.primaryOldHighlights : secOldHl,
    lang: pri ? priLang : secLang,
  });
</script>

{#snippet hdr(pri: boolean)}
  {const loc = $derived(pri ? p.primaryLocale : p.secondaryLocale)}
  {#if loc}
    <div class="flex items-center gap-1.5">
      <span lang="en" class="ui-meta font-medium">{loc}</span>
      {#if !pri && p.secondary?.change?.kind === "added"}<span
          class="ui-badge px-1.5"
          data-tone="add"
        >
          {i18n.t.common.added}
        </span>{/if}
      {#if hdrCopy(p, pri)}{@render copyBtn(hdrCopy(p, pri)!)}{/if}
    </div>
  {/if}
{/snippet}
{#snippet layout(sideFn: Snippet<[pri: boolean]>, gridFn: Snippet, interleaveMobile = false)}
  {#if !p.secondaryLocale}
    {@render sideFn(true)}
  {:else if aligned && (interleaveMobile || isMd.current)}
    <div {@attach sync.attach} class={interleaveMobile ? DIFF_GRID_C : TEXT_GRID_C}>
      {#if p.showLocaleHeaders ?? true}
        {#if interleaveMobile}
          <div
            class="flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle pb-1.5 md:contents"
          >
            <div class="md:pr-4 md:pb-1 md:pl-2">{@render hdr(true)}</div>
            <div class="md:border-l md:border-border-subtle md:pb-1 md:pl-4">
              {@render hdr(false)}
            </div>
          </div>
        {:else}
          <div class="pr-4 pb-1 pl-2">{@render hdr(true)}</div>
          <div class="border-l border-border-subtle pb-1 pl-4">{@render hdr(false)}</div>
        {/if}
      {/if}
      {@render gridFn()}
    </div>
  {:else}
    <div class="grid gap-3 md:grid-cols-2 md:gap-0">
      {#each [true, false] as pri (pri)}
        <div class={sideCls(pri)}>
          {#if p.showLocaleHeaders ?? true}{@render hdr(pri)}{/if}
          {#if !pri && !p.secondary}
            <p class="ui-italic-note">{i18n.fmt(r.noSecondary, { locale: p.secondaryLocale })}</p>
          {:else}{@render sideFn(pri)}{/if}
        </div>
      {/each}
    </div>
  {/if}
{/snippet}
{#snippet clipRow(before: boolean)}
  {const [m1, m2] = $derived(
    collapsed && secEx ? [clipMsg(before, priEx), clipMsg(before, secEx)] : ["", ""],
  )}
  {#if m1 || m2}
    <div class={before ? "pr-4 pb-0.5 pl-2" : "pt-0.5 pr-4 pl-2"}>
      {#if m1}<p class="ui-meta">{m1}</p>{/if}
    </div>
    <div class={cn("border-l border-border-subtle pl-4", before ? "pb-0.5" : "pt-0.5")}>
      {#if m2}<p class="ui-meta">{m2}</p>{/if}
    </div>
  {/if}
{/snippet}
{#snippet textSide(pri: boolean)}
  {#if pri || p.secondary}
    {const sp = $derived(textSideProps(pri))}
    {#if sp.m1}<p class="ui-meta">{sp.m1}</p>{/if}
    <div lang={sp.lang}><AnnotatedText {...sp.ann} /></div>
    {#if sp.m2}<p class="ui-meta">{sp.m2}</p>{/if}
  {/if}
{/snippet}
{#snippet textGrid()}
  {@render clipRow(true)}
  {#each textAlign?.rows ?? [] as row (row.index)}
    {const idx = $derived(!row.primaryText && !row.secondaryText ? null : row.index)}
    {#each [true, false] as pri (pri)}
      {const txt = $derived(pri ? row.primaryText : row.secondaryText)}
      <div {...sync.cell(pri, pri ? priLang : secLang, idx)}>
        {#if txt}
          <AnnotatedText
            text={txt}
            rubies={pri ? row.primaryRubies : row.secondaryRubies}
            highlights={pri ? row.primaryHighlights : []}
            rubyHighlights={pri ? row.primaryRubyHighlights : []}
          />
        {:else}<span class="block min-h-4" aria-hidden="true">&nbsp;</span>{/if}
      </div>
    {/each}
  {/each}
  {@render clipRow(false)}
{/snippet}
{#snippet diffSide(pri: boolean)}
  {#if pri || p.secondary}
    {const dp = $derived(diffSideProps(pri))}
    {#if dp.blocks.length}
      <DiffView {...dp} />
    {:else}
      <div class="flex flex-col">
        <div lang={dp.lang}>
          <AnnotatedText
            text={dp.text}
            rubies={dp.rubies}
            highlights={pri ? pHl : []}
            rubyHighlights={pri ? pRubyHl : []}
          />
        </div>
        {@render DV.rubyChangesNotice(pri ? priRC : secRC, dp.lang)}
      </div>
    {/if}
  {/if}
{/snippet}
{#snippet diffGrid()}
  {#each diffEntries as e (e.kind === "collapsed" ? e.id : `row-${e.row.index}`)}
    {#if e.kind === "collapsed" && !expDiff[e.id]}
      {@render DV.expandDiffBtn(
        e.count,
        () => (expDiff = { ...expDiff, [e.id]: true }),
        "md:col-span-2",
      )}
    {:else}
      {#each e.kind === "collapsed" ? e.rows : [e.row] as row (row.index)}
        <div
          class={row.isBlank
            ? "hidden md:contents"
            : "flex flex-col gap-1 border-b border-border-subtle/60 pb-2 last:border-b-0 last:pb-0 md:contents"}
        >
          {#each [true, false] as pri (pri)}
            {const cell = $derived(pri ? row.primary : row.secondary)}
            {const hasContent = $derived(
              cell.kind === "diff" ? cell.blocks.length > 0 : Boolean(cell.text),
            )}
            {const cellLoc = $derived(pri ? p.primaryLocale : p.secondaryLocale)}
            {const cellExtra = $derived(
              cn(pri ? DIFF_PRI_CELL : DIFF_SEC_CELL, !hasContent && "hidden md:flex"),
            )}
            <div
              {...sync.cell(
                pri,
                pri ? priLang : secLang,
                row.isBlank ? null : row.index,
                cellExtra,
              )}
            >
              {#if hasContent && cellLoc}
                <span lang="en" class="ui-meta-xs font-medium md:hidden">{cellLoc}</span>
              {/if}
              {#if cell.kind === "diff"}
                {#each cell.blocks as block, idx (`${pri ? "p" : "s"}-${row.index}-${idx}`)}{@render DV.diffBlockLine(
                    block,
                  )}{/each}
              {:else if cell.text}
                <AnnotatedText
                  text={cell.text}
                  rubies={cell.rubies}
                  highlights={pri && row.primary.kind === "plain" ? row.primary.highlights : []}
                  rubyHighlights={pri && row.primary.kind === "plain"
                    ? row.primary.rubyHighlights
                    : []}
                />
              {:else}<span class="block min-h-4" aria-hidden="true">&nbsp;</span>{/if}
            </div>
          {/each}
        </div>
      {/each}
    {/if}
  {/each}
  {#if priRC.length || secRC.length}
    <div class="flex flex-col gap-1.5 md:contents">
      <div class={cn("md:pr-4 md:pl-2", !priRC.length && "hidden md:block")}>
        {@render DV.rubyChangesNotice(priRC, priLang)}
      </div>
      <div
        class={cn(
          "md:border-l md:border-border-subtle md:pr-2 md:pl-4",
          !secRC.length && "hidden md:block",
        )}
      >
        {@render DV.rubyChangesNotice(secRC, secLang)}
      </div>
    </div>
  {/if}
{/snippet}

{#if isDiff}
  {@render layout(diffSide, diffGrid, true)}
{:else}
  <div class="ui-stack-sm text-sm leading-relaxed text-foreground">
    {@render layout(textSide, textGrid)}
    {#if (p.collapsible ?? true) && priEx?.isCollapsible}
      {const ExpIcon = $derived(expanded ? Ic.ChevronUp : Ic.ChevronDown)}
      <div class="pt-1">
        <button
          type="button"
          aria-expanded={expanded}
          data-size="sm"
          data-variant="subtle"
          onclick={() => (expanded = !expanded)}
          class="ui-btn px-2.5"
        >
          <ExpIcon class="size-3.5" />{expanded
            ? r.collapseText
            : i18n.fmt(r.expandFullText, {
                lines: priEx.fullLineCount,
                chars: priEx.fullCharCount,
              })}
        </button>
      </div>
    {/if}
  </div>
{/if}
