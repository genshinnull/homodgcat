<script lang="ts">
  import { Link, router } from "@inertiajs/svelte";
  import Check from "@lucide/svelte/icons/check";
  import ChevronLeft from "@lucide/svelte/icons/chevron-left";
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import ChevronsLeft from "@lucide/svelte/icons/chevrons-left";
  import CircleX from "@lucide/svelte/icons/circle-x";
  import Copy from "@lucide/svelte/icons/copy";
  import Crosshair from "@lucide/svelte/icons/crosshair";
  import LayoutList from "@lucide/svelte/icons/layout-list";
  import MessageSquareText from "@lucide/svelte/icons/message-square-text";
  import { onDestroy } from "svelte";
  import type { Attachment } from "svelte/attachments";

  import { Button } from "@/components/ui/button";
  import { Input } from "@/components/ui/input";
  import type {
    ExcelFileQueryState,
    ExcelFileResponse,
    ExcelLineAnnotation,
  } from "@/generated/types";
  import { parseCanonicalJsonLine, shouldInlineAnnotation } from "@/lib/excel-json.ts";
  import { buildExcelFileUrl, parseJumpInput } from "@/lib/excel-url.ts";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    filename: string;
    state: ExcelFileQueryState;
    data: ExcelFileResponse;
    error: string | null;
    onOpenHistory: (textKey: string) => void;
  }

  interface JsonLineChunk {
    readonly id: string;
    readonly startOffset: number;
    readonly lines: readonly string[];
    readonly hasHighlight: boolean;
  }

  const WINDOW_STEP = 1_000;
  const CHUNK_SIZE = 32;

  let { filename, state: queryState, data, error, onOpenHistory }: Props = $props();

  let showAnnotations = $state(true);
  let jumpInput = $derived(
    queryState.record !== null
      ? `#${queryState.record}`
      : queryState.line !== null
        ? `L${queryState.line}`
        : "",
  );
  let copiedWindow = $state(false);
  let copyTimer: ReturnType<typeof setTimeout> | null = null;

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const numberFormatter = $derived(new Intl.NumberFormat(uiLang));
  const primaryLang = $derived(data.locale === "CHS" ? "zh-Hans" : "en");
  const secondaryLocale = $derived(data.secondary_locale ?? null);
  const secondaryLang = $derived(secondaryLocale === "CHS" ? "zh-Hans" : "en");
  const hasSecondary = $derived(secondaryLocale !== null);
  const highlightLine = $derived(data.highlight_line ?? null);

  const annotationsByLine = $derived.by<Readonly<Record<number, ExcelLineAnnotation>>>(() => {
    const map: Record<number, ExcelLineAnnotation> = {};
    for (const ann of data.annotations ?? []) {
      map[ann.line] = ann;
    }
    return map;
  });

  const chunks = $derived.by<readonly JsonLineChunk[]>(() => {
    const rawContent = data.content ?? "";
    if (rawContent.length === 0) {
      return [];
    }
    const allLines = rawContent.split("\n");
    const out: JsonLineChunk[] = [];
    for (let offset = 0; offset < allLines.length; offset += CHUNK_SIZE) {
      const slice = allLines.slice(offset, offset + CHUNK_SIZE);
      const chunkStartLine = data.start_line + offset;
      const chunkEndLine = chunkStartLine + slice.length - 1;
      const hasHighlight =
        highlightLine !== null && highlightLine >= chunkStartLine && highlightLine <= chunkEndLine;
      out.push({
        id: `chunk-${chunkStartLine}`,
        startOffset: offset,
        lines: slice,
        hasHighlight,
      });
    }
    return out;
  });

  const highlightChunkIdx = $derived(chunks.findIndex((chunk) => chunk.hasHighlight));
  const hasPrevWindow = $derived(data.is_windowed && data.start_line > 1);
  const hasNextWindow = $derived(data.is_windowed && data.end_line < data.total_lines);

  const firstWindowHref = $derived(
    buildExcelFileUrl(filename, {
      channel: queryState.channel,
      locale: queryState.locale,
      secondaryLocale: queryState.secondary_locale,
      view: "json",
      start: 1,
    }),
  );
  const prevWindowHref = $derived(
    buildExcelFileUrl(filename, {
      channel: queryState.channel,
      locale: queryState.locale,
      secondaryLocale: queryState.secondary_locale,
      view: "json",
      start: Math.max(1, data.start_line - WINDOW_STEP),
    }),
  );
  const nextWindowHref = $derived(
    buildExcelFileUrl(filename, {
      channel: queryState.channel,
      locale: queryState.locale,
      secondaryLocale: queryState.secondary_locale,
      view: "json",
      start: Math.min(data.total_lines, data.end_line + 1),
    }),
  );

  onDestroy(() => {
    if (copyTimer !== null) {
      clearTimeout(copyTimer);
      copyTimer = null;
    }
  });

  function formatCount(value: number): string {
    return numberFormatter.format(value);
  }

  async function copyContent(): Promise<void> {
    if (typeof navigator === "undefined" || !navigator.clipboard?.writeText) {
      return;
    }
    try {
      await navigator.clipboard.writeText(data.content ?? "");
      copiedWindow = true;
      if (copyTimer !== null) {
        clearTimeout(copyTimer);
      }
      copyTimer = setTimeout(() => {
        copiedWindow = false;
        copyTimer = null;
      }, 1600);
    } catch {
      return;
    }
  }

  function submitJump(event: SubmitEvent): void {
    event.preventDefault();
    const target = parseJumpInput(jumpInput, { defaultBare: "line" });
    if (target === null) {
      return;
    }
    router.get(
      buildExcelFileUrl(filename, {
        channel: queryState.channel,
        locale: queryState.locale,
        secondaryLocale: queryState.secondary_locale,
        view: "json",
        line: target.kind === "line" ? target.line : null,
        record: target.kind === "record" ? target.recordId : null,
      }),
    );
  }

  function buildRecordViewLineHref(line: number): string {
    return buildExcelFileUrl(filename, {
      channel: queryState.channel,
      locale: queryState.locale,
      secondaryLocale: queryState.secondary_locale,
      view: "records",
      line,
    });
  }

  function buildLineAnchorHref(line: number): string {
    return buildExcelFileUrl(filename, {
      channel: queryState.channel,
      locale: queryState.locale,
      secondaryLocale: queryState.secondary_locale,
      view: "json",
      line,
    });
  }

  function valueColorClass(kind: "string" | "number" | "keyword" | "punct"): string {
    if (kind === "string") {
      return "text-code-string";
    }
    if (kind === "number") {
      return "text-code-number";
    }
    if (kind === "keyword") {
      return "text-code-keyword";
    }
    return "text-muted-foreground";
  }

  const scrollLineIntoView: Attachment<HTMLElement> = (node) => {
    void highlightLine;
    if (typeof window === "undefined") {
      return;
    }
    let frame1 = 0;
    let frame2 = 0;
    frame1 = window.requestAnimationFrame(() => {
      frame2 = window.requestAnimationFrame(() => {
        node.scrollIntoView({ block: "center", behavior: "auto" });
      });
    });
    return () => {
      window.cancelAnimationFrame(frame1);
      window.cancelAnimationFrame(frame2);
    };
  };
</script>

{#snippet inlineAnnotationValue(
  text: string | null | undefined,
  lang: string,
  locale: string,
  toneClass: string,
)}
  {#if text !== null && text !== undefined}
    <span {lang} class={toneClass}>{text}</span>
  {:else}
    <span lang={uiLang} class="text-muted-foreground italic">
      {formatMessage(t.excel.file.unresolvedHash, { locale })}
    </span>
  {/if}
{/snippet}

{#snippet blockAnnotationValue(text: string | null | undefined, lang: string, locale: string)}
  {#if text !== null && text !== undefined}
    <div {lang} class="text-xs leading-snug break-words whitespace-pre-wrap text-foreground">
      {text}
    </div>
  {:else}
    <span lang={uiLang} class="text-xs text-muted-foreground italic">
      {formatMessage(t.excel.file.unresolvedHash, { locale })}
    </span>
  {/if}
{/snippet}

<div class="flex flex-col gap-2.5">
  <div class="flex flex-col gap-2 rounded-xl border border-border bg-card p-2.5">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div class="flex flex-wrap items-center gap-2 text-xs">
        <span class="font-mono font-medium text-foreground tabular-nums">
          {#if data.is_windowed}
            {formatMessage(t.excel.file.jsonWindowRange, {
              start: formatCount(data.start_line),
              end: formatCount(data.end_line),
              total: formatCount(data.total_lines),
            })}
          {:else}
            {formatMessage(t.excel.file.jsonFullLoaded, {
              total: formatCount(data.total_lines),
            })}
          {/if}
        </span>

        {#if data.is_windowed}
          <div class="flex items-center gap-1">
            {#if hasPrevWindow}
              <Link
                href={firstWindowHref}
                prefetch
                aria-label={t.excel.file.jsonFirstWindow}
                title={t.excel.file.jsonFirstWindow}
                class="inline-flex h-7 items-center gap-1 rounded-md border border-border bg-surface-subtle px-2 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
              >
                <ChevronsLeft class="size-3.5" aria-hidden="true" />
                <span>{t.excel.file.jsonFirstWindow}</span>
              </Link>
              <Link
                href={prevWindowHref}
                prefetch
                class="inline-flex h-7 items-center gap-1 rounded-md border border-border bg-surface-subtle px-2 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
              >
                <ChevronLeft class="size-3.5" aria-hidden="true" />
                <span>{t.excel.file.jsonPrevWindow}</span>
              </Link>
            {/if}
            {#if hasNextWindow}
              <Link
                href={nextWindowHref}
                prefetch
                class="inline-flex h-7 items-center gap-1 rounded-md border border-border bg-surface-subtle px-2 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
              >
                <span>{t.excel.file.jsonNextWindow}</span>
                <ChevronRight class="size-3.5" aria-hidden="true" />
              </Link>
            {/if}
          </div>
        {/if}
      </div>

      <div class="flex flex-wrap items-center gap-2">
        <form onsubmit={submitJump} class="flex items-center gap-1.5">
          <Input
            type="text"
            bind:value={jumpInput}
            aria-label={t.excel.file.jumpLabel}
            placeholder={t.excel.file.jumpPlaceholderJson}
            class="w-36"
          />
          <Button type="submit" variant="outline" size="sm">
            <Crosshair class="size-3.5" aria-hidden="true" />
            <span>{t.excel.file.jumpSubmit}</span>
          </Button>
        </form>

        <button
          type="button"
          aria-pressed={showAnnotations}
          onclick={() => {
            showAnnotations = !showAnnotations;
          }}
          class={cn(
            "inline-flex h-8 items-center gap-1.5 rounded-lg border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
            showAnnotations
              ? "border-primary bg-primary text-primary-foreground"
              : "border-border bg-surface-subtle text-foreground hover:bg-muted",
          )}
        >
          <MessageSquareText class="size-3.5" aria-hidden="true" />
          <span>{t.excel.file.jsonAnnotationsToggle}</span>
        </button>

        <Button type="button" variant="outline" size="sm" onclick={() => void copyContent()}>
          {#if copiedWindow}
            <Check class="size-3.5 text-diff-add-foreground" aria-hidden="true" />
            <span>{t.excel.file.copiedJson}</span>
          {:else}
            <Copy class="size-3.5" aria-hidden="true" />
            <span>{data.is_windowed ? t.excel.file.jsonCopyWindow : t.excel.file.jsonCopyFull}</span
            >
          {/if}
        </Button>
      </div>
    </div>

    {#if highlightLine !== null}
      <div
        class="flex flex-wrap items-center justify-between gap-2 border-t border-border-subtle pt-2 text-xs"
      >
        <span
          class="inline-flex items-center gap-1 rounded-full border border-primary/35 bg-accent px-2 py-0.5 font-mono text-accent-foreground"
        >
          {formatMessage(t.excel.file.jumpedToLine, { line: formatCount(highlightLine) })}
        </span>
        <Link
          href={buildRecordViewLineHref(highlightLine)}
          prefetch
          class="inline-flex items-center gap-1 font-medium text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        >
          <LayoutList class="size-3.5" aria-hidden="true" />
          <span>{t.excel.file.jsonOpenRecordView}</span>
        </Link>
      </div>
    {/if}
  </div>

  {#if error !== null}
    <div
      role="alert"
      class="flex items-start gap-2 rounded-lg border border-diff-del-border bg-diff-del px-3.5 py-2.5 text-sm text-diff-del-foreground"
    >
      <CircleX class="mt-0.5 size-4 shrink-0" aria-hidden="true" />
      <span>{error}</span>
    </div>
  {/if}

  <div class="overflow-x-auto rounded-xl border border-border bg-card py-1">
    {#each chunks as chunk, chunkIdx (chunk.id)}
      <div
        class={cn(
          chunkIdx >= 3 &&
            (highlightChunkIdx < 0 || chunkIdx > highlightChunkIdx) &&
            "deferred-json-chunk",
        )}
      >
        {#each chunk.lines as rawLine, lineOffset (`ln-${data.start_line + chunk.startOffset + lineOffset}`)}
          {@const lineNo = data.start_line + chunk.startOffset + lineOffset}
          {@const parsed = parseCanonicalJsonLine(rawLine)}
          {@const ann = annotationsByLine[lineNo]}
          {@const isTarget = highlightLine === lineNo}
          {@const inlineAnn =
            showAnnotations &&
            ann !== undefined &&
            shouldInlineAnnotation(ann.text, ann.secondary_text, hasSecondary)}
          <div
            {@attach isTarget ? scrollLineIntoView : undefined}
            class={cn(
              "flex flex-col border-l-2 transition-colors",
              isTarget
                ? "border-l-primary bg-excel-highlight"
                : "border-l-transparent hover:bg-surface-subtle/60",
            )}
          >
            <div
              class={cn(
                "flex items-baseline gap-2.5 px-2.5 font-mono text-xs leading-snug",
                inlineAnn ? "py-0.5" : "py-px",
              )}
            >
              <Link
                href={buildLineAnchorHref(lineNo)}
                prefetch
                class="w-12 shrink-0 text-right text-[0.6875rem] text-muted-foreground/65 tabular-nums select-none hover:text-primary"
              >
                {lineNo}
              </Link>

              <div class="min-w-0 flex-1 whitespace-pre">
                <span lang="en">{parsed.indent}</span>{#if parsed.keyToken !== null}<span
                    lang="en"
                    class="text-code-key">{parsed.keyToken}</span
                  ><span lang="en" class="text-muted-foreground">{parsed.colon}</span
                  >{/if}{#if ann !== undefined}<button
                    type="button"
                    onclick={() => onOpenHistory(ann.text_key)}
                    title={formatMessage(t.excel.file.jsonOpenHashHistory, { hash: ann.text_key })}
                    class="rounded-sm bg-accent/70 px-0.5 font-mono font-medium text-accent-foreground underline decoration-primary/40 underline-offset-2 transition-colors hover:bg-accent hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                  >
                    <span lang="en">{parsed.valueToken}</span>
                  </button>{:else}<span lang="en" class={valueColorClass(parsed.valueKind)}
                    >{parsed.valueToken}</span
                  >{/if}<span lang="en" class="text-muted-foreground">{parsed.trailingComma}</span
                >{#if inlineAnn && ann !== undefined}<span
                    class="ml-2.5 inline-flex items-baseline gap-x-1.5 rounded-md border border-border-subtle bg-surface-subtle px-2 py-0.5 align-baseline font-sans text-xs leading-snug whitespace-nowrap"
                  >
                    {#if hasSecondary && secondaryLocale !== null}
                      <span class="inline-flex items-baseline gap-1">
                        <span
                          lang="en"
                          class="font-mono text-[0.6875rem] font-medium text-muted-foreground/80"
                        >
                          {data.locale}
                        </span>
                        {@render inlineAnnotationValue(
                          ann.text,
                          primaryLang,
                          data.locale,
                          "text-foreground",
                        )}
                      </span>
                      <span class="text-border" aria-hidden="true">|</span>
                      <span class="inline-flex items-baseline gap-1">
                        <span
                          lang="en"
                          class="font-mono text-[0.6875rem] font-medium text-muted-foreground/80"
                        >
                          {secondaryLocale}
                        </span>
                        {@render inlineAnnotationValue(
                          ann.secondary_text,
                          secondaryLang,
                          secondaryLocale,
                          "text-muted-foreground",
                        )}
                      </span>
                    {:else}
                      {@render inlineAnnotationValue(
                        ann.text,
                        primaryLang,
                        data.locale,
                        "text-foreground",
                      )}
                    {/if}
                  </span>{/if}
              </div>
            </div>

            {#if showAnnotations && ann !== undefined && !inlineAnn}
              <div
                class="mr-3 mb-1 ml-16 rounded-md border border-border-subtle bg-surface-subtle px-2.5 py-1.5"
              >
                {#if hasSecondary && secondaryLocale !== null}
                  <div class="grid gap-1.5 md:grid-cols-2 md:gap-3">
                    <div class="flex min-w-0 flex-col gap-0.5">
                      <span
                        lang="en"
                        class="font-mono text-[0.6875rem] font-medium text-muted-foreground"
                      >
                        {data.locale}
                      </span>
                      {@render blockAnnotationValue(ann.text, primaryLang, data.locale)}
                    </div>
                    <div
                      class="flex min-w-0 flex-col gap-0.5 border-t border-border-subtle pt-1.5 md:border-t-0 md:border-l md:pt-0 md:pl-3"
                    >
                      <span
                        lang="en"
                        class="font-mono text-[0.6875rem] font-medium text-muted-foreground"
                      >
                        {secondaryLocale}
                      </span>
                      {@render blockAnnotationValue(
                        ann.secondary_text,
                        secondaryLang,
                        secondaryLocale,
                      )}
                    </div>
                  </div>
                {:else}
                  {@render blockAnnotationValue(ann.text, primaryLang, data.locale)}
                {/if}
              </div>
            {/if}
          </div>
        {/each}
      </div>
    {/each}
  </div>

  {#if data.is_windowed}
    <div class="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
      <span class="font-mono tabular-nums">
        {formatMessage(t.excel.file.jsonWindowRange, {
          start: formatCount(data.start_line),
          end: formatCount(data.end_line),
          total: formatCount(data.total_lines),
        })}
      </span>
      <div class="flex items-center gap-1.5">
        {#if hasPrevWindow}
          <Link
            href={prevWindowHref}
            prefetch
            class="inline-flex h-8 items-center gap-1 rounded-md border border-border bg-card px-2.5 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
          >
            <ChevronLeft class="size-4" aria-hidden="true" />
            <span>{t.excel.file.jsonPrevWindow}</span>
          </Link>
        {/if}
        {#if hasNextWindow}
          <Link
            href={nextWindowHref}
            prefetch
            class="inline-flex h-8 items-center gap-1 rounded-md border border-border bg-card px-2.5 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
          >
            <span>{t.excel.file.jsonNextWindow}</span>
            <ChevronRight class="size-4" aria-hidden="true" />
          </Link>
        {/if}
      </div>
    </div>
  {/if}
</div>
