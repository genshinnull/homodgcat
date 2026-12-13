<script lang="ts">
  import { Link, router } from "@inertiajs/svelte";
  import ArrowUpRight from "@lucide/svelte/icons/arrow-up-right";
  import Braces from "@lucide/svelte/icons/braces";
  import Check from "@lucide/svelte/icons/check";
  import CircleX from "@lucide/svelte/icons/circle-x";
  import Clock from "@lucide/svelte/icons/clock";
  import Copy from "@lucide/svelte/icons/copy";
  import Crosshair from "@lucide/svelte/icons/crosshair";
  import Search from "@lucide/svelte/icons/search";
  import X from "@lucide/svelte/icons/x";
  import { onDestroy } from "svelte";
  import type { Attachment } from "svelte/attachments";

  import BilingualText from "@/components/search/BilingualText.svelte";
  import PaginationBar from "@/components/search/PaginationBar.svelte";
  import { Button } from "@/components/ui/button";
  import { Input } from "@/components/ui/input";
  import type {
    ExcelFileQueryState,
    ExcelRecordTextField,
    ExcelRecordView,
    ExcelRecordsResponse,
    SecondaryText,
  } from "@/generated/types";
  import { parseCanonicalJsonLine } from "@/lib/excel-json.ts";
  import { buildExcelFileUrl, parseJumpInput, type ExcelSearchScope } from "@/lib/excel-url.ts";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    filename: string;
    state: ExcelFileQueryState;
    data: ExcelRecordsResponse;
    error: string | null;
    onOpenHistory: (textKey: string) => void;
  }

  let { filename, state: queryState, data, error, onOpenHistory }: Props = $props();

  let filterInput = $derived(queryState.q);
  let filterScope = $derived<ExcelSearchScope>(queryState.scope);
  let jumpInput = $derived(
    queryState.record !== null
      ? `#${queryState.record}`
      : queryState.line !== null
        ? `L${queryState.line}`
        : "",
  );
  let copiedId = $state<string | null>(null);
  let copyTimer: ReturnType<typeof setTimeout> | null = null;
  let expandedRawJson = $derived.by<Record<string, boolean>>(() => {
    void filename;
    void data.page;
    void data.query;
    return {};
  });

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const numberFormatter = $derived(new Intl.NumberFormat(uiLang));
  const primaryLang = $derived(data.locale === "CHS" ? "zh-Hans" : "en");
  const secondaryLocale = $derived(data.secondary_locale ?? null);
  const records = $derived(data.records ?? []);
  const idFieldLabel = $derived(data.id_field ?? "id");
  const currentPage = $derived(data.page ?? queryState.page);
  const currentLimit = $derived(data.limit ?? queryState.limit);
  const isFiltered = $derived((data.query ?? "").trim().length > 0);
  const isOutOfRangePage = $derived(
    records.length === 0 && data.matched_total > 0 && currentPage > 1,
  );
  const isSingleTextlessJump = $derived(
    !isFiltered &&
      data.highlight_record_index !== null &&
      data.highlight_record_index !== undefined &&
      data.matched_total === 1 &&
      records.length === 1 &&
      (records[0]?.text_fields?.length ?? 0) === 0,
  );
  const targetRecordIdx = $derived(
    data.highlight_record_index !== null && data.highlight_record_index !== undefined
      ? records.findIndex((rec) => rec.record_index === data.highlight_record_index)
      : -1,
  );
  const rangeStart = $derived(records.length > 0 ? (currentPage - 1) * currentLimit + 1 : 0);
  const rangeEnd = $derived(records.length > 0 ? rangeStart + records.length - 1 : 0);

  onDestroy(() => {
    if (copyTimer !== null) {
      clearTimeout(copyTimer);
      copyTimer = null;
    }
  });

  function formatCount(value: number): string {
    return numberFormatter.format(value);
  }

  async function copyValue(id: string, value: string): Promise<void> {
    if (typeof navigator === "undefined" || !navigator.clipboard?.writeText) {
      return;
    }
    try {
      await navigator.clipboard.writeText(value);
      copiedId = id;
      if (copyTimer !== null) {
        clearTimeout(copyTimer);
      }
      copyTimer = setTimeout(() => {
        copiedId = null;
        copyTimer = null;
      }, 1600);
    } catch {
      return;
    }
  }

  function submitFilter(event: SubmitEvent): void {
    event.preventDefault();
    const cleaned = filterInput.trim();
    router.get(
      buildExcelFileUrl(filename, {
        channel: queryState.channel,
        locale: queryState.locale,
        secondaryLocale: queryState.secondary_locale,
        view: "records",
        scope: filterScope,
        q: cleaned,
        page: 1,
        limit: queryState.limit,
      }),
    );
  }

  function handleScopeSelect(nextScope: ExcelSearchScope): void {
    filterScope = nextScope;
    const cleaned = filterInput.trim();
    if (cleaned.length === 0) {
      return;
    }
    if (nextScope === "raw" && cleaned.length < 2) {
      return;
    }
    router.get(
      buildExcelFileUrl(filename, {
        channel: queryState.channel,
        locale: queryState.locale,
        secondaryLocale: queryState.secondary_locale,
        view: "records",
        scope: nextScope,
        q: cleaned,
        page: 1,
        limit: queryState.limit,
      }),
    );
  }

  function handleClearFilter(): void {
    filterInput = "";
    router.get(
      buildExcelFileUrl(filename, {
        channel: queryState.channel,
        locale: queryState.locale,
        secondaryLocale: queryState.secondary_locale,
        view: "records",
        limit: queryState.limit,
      }),
    );
  }

  function submitJump(event: SubmitEvent): void {
    event.preventDefault();
    const target = parseJumpInput(jumpInput, { defaultBare: "record" });
    if (target === null) {
      return;
    }
    router.get(
      buildExcelFileUrl(filename, {
        channel: queryState.channel,
        locale: queryState.locale,
        secondaryLocale: queryState.secondary_locale,
        view: "records",
        line: target.kind === "line" ? target.line : null,
        record: target.kind === "record" ? target.recordId : null,
        limit: queryState.limit,
      }),
    );
  }

  function handleLimitChange(nextLimit: number): void {
    if (nextLimit === queryState.limit) {
      return;
    }
    router.get(
      buildExcelFileUrl(filename, {
        channel: queryState.channel,
        locale: queryState.locale,
        secondaryLocale: queryState.secondary_locale,
        view: "records",
        scope: queryState.scope,
        q: queryState.q,
        line: queryState.line,
        record: queryState.record,
        page: 1,
        limit: nextLimit,
      }),
    );
  }

  function buildPageUrl(targetPage: number): string {
    return buildExcelFileUrl(filename, {
      channel: queryState.channel,
      locale: queryState.locale,
      secondaryLocale: queryState.secondary_locale,
      view: "records",
      scope: queryState.scope,
      q: queryState.q,
      page: targetPage,
      limit: queryState.limit,
    });
  }

  function buildJsonLineHref(line: number): string {
    return buildExcelFileUrl(filename, {
      channel: queryState.channel,
      locale: queryState.locale,
      secondaryLocale: queryState.secondary_locale,
      view: "json",
      line,
    });
  }

  function buildFullTableRecordHref(line: number): string {
    return buildExcelFileUrl(filename, {
      channel: queryState.channel,
      locale: queryState.locale,
      secondaryLocale: queryState.secondary_locale,
      view: "records",
      line,
      limit: queryState.limit,
    });
  }

  function toSecondaryText(field: ExcelRecordTextField): SecondaryText | null {
    if (field.secondary_text === null || field.secondary_text === undefined) {
      return null;
    }
    return {
      doc_id: field.secondary_doc_id ?? 0,
      text: field.secondary_text,
      rubies: [],
      version_spans: "",
      pair_first_seen: "",
    };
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

  const scrollTargetIntoView: Attachment<HTMLElement> = (node) => {
    void data.highlight_line;
    void data.highlight_record_index;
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

  function statusBadgeLabel(kind: ExcelRecordView["change_kind"]): string | null {
    if (kind === "added") {
      return t.excel.file.statusAdded;
    }
    if (kind === "modified") {
      return t.excel.file.statusModified;
    }
    if (kind === "removed") {
      return t.excel.file.statusRemoved;
    }
    return null;
  }
</script>

<div class="flex flex-col gap-4">
  <div class="flex flex-col gap-3 rounded-xl border border-border bg-card p-3.5">
    <div class="flex flex-col gap-2.5 lg:flex-row lg:items-center">
      <search class="min-w-0 flex-1">
        <form onsubmit={submitFilter} class="flex flex-col gap-2 sm:flex-row sm:items-center">
          <div
            role="group"
            aria-label={t.excel.file.filterScopeAriaLabel}
            class="inline-flex shrink-0 items-center gap-0.5 self-start rounded-lg border border-border bg-surface-subtle p-0.5 sm:self-auto"
          >
            <button
              type="button"
              aria-pressed={filterScope === "text"}
              onclick={() => handleScopeSelect("text")}
              class={cn(
                "inline-flex h-7 items-center rounded-md px-2.5 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                filterScope === "text"
                  ? "bg-primary font-semibold text-primary-foreground"
                  : "text-muted-foreground hover:bg-muted hover:text-foreground",
              )}
            >
              {t.excel.file.scopeText}
            </button>
            <button
              type="button"
              aria-pressed={filterScope === "raw"}
              onclick={() => handleScopeSelect("raw")}
              class={cn(
                "inline-flex h-7 items-center rounded-md px-2.5 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                filterScope === "raw"
                  ? "bg-primary font-semibold text-primary-foreground"
                  : "text-muted-foreground hover:bg-muted hover:text-foreground",
              )}
            >
              {t.excel.file.scopeRaw}
            </button>
          </div>

          <div class="relative flex min-w-0 flex-1 items-center">
            <Input
              type="search"
              bind:value={filterInput}
              aria-label={t.excel.file.filterLabel}
              placeholder={filterScope === "raw"
                ? t.excel.file.filterPlaceholderRaw
                : t.excel.file.filterPlaceholderText}
              enterkeyhint="search"
              class="min-w-0 flex-1"
            />
          </div>

          <div class="flex shrink-0 items-center gap-1.5">
            <Button type="submit" size="sm">
              <Search class="size-3.5" aria-hidden="true" />
              <span>{t.excel.file.filterSubmit}</span>
            </Button>
            {#if isFiltered || filterInput.trim().length > 0}
              <Button type="button" variant="outline" size="sm" onclick={handleClearFilter}>
                <X class="size-3.5" aria-hidden="true" />
                <span>{t.excel.file.filterClear}</span>
              </Button>
            {/if}
          </div>
        </form>
      </search>

      <div class="hidden h-6 w-px shrink-0 bg-border lg:block" aria-hidden="true"></div>

      <form onsubmit={submitJump} class="flex shrink-0 items-center gap-1.5">
        <Input
          type="text"
          bind:value={jumpInput}
          aria-label={t.excel.file.jumpLabel}
          placeholder={t.excel.file.jumpPlaceholderRecords}
          class="w-40"
        />
        <Button type="submit" variant="outline" size="sm">
          <Crosshair class="size-3.5" aria-hidden="true" />
          <span>{t.excel.file.jumpSubmit}</span>
        </Button>
      </form>
    </div>

    <div
      class="flex flex-wrap items-center justify-between gap-2 border-t border-border-subtle pt-2.5 text-xs"
    >
      <div class="flex flex-wrap items-center gap-2 text-muted-foreground">
        {#if isFiltered}
          {#if data.matched_capped}
            <span class="font-medium text-foreground">
              {formatMessage(t.excel.file.matchedCappedSummary, {
                matched: formatCount(data.matched_total),
              })}
            </span>
          {:else}
            <span class="font-medium text-foreground">
              {formatMessage(t.excel.file.matchedSummary, {
                matched: formatCount(data.matched_total),
                start: formatCount(rangeStart),
                end: formatCount(rangeEnd),
              })}
            </span>
          {/if}
        {:else if records.length > 0}
          <span>
            {#if !isSingleTextlessJump && data.matched_total < data.total_records}
              {formatMessage(t.excel.file.resultsSummaryLocalized, {
                start: formatCount(rangeStart),
                end: formatCount(rangeEnd),
                localized: formatCount(data.matched_total),
                total: formatCount(data.total_records),
              })}
            {:else}
              {formatMessage(t.excel.file.resultsSummary, {
                start: formatCount(rangeStart),
                end: formatCount(rangeEnd),
                total: formatCount(data.matched_total),
              })}
            {/if}
          </span>
        {/if}

        {#if data.highlight_record_index !== null && data.highlight_record_index !== undefined && data.highlight_line !== null && data.highlight_line !== undefined}
          <span
            class="inline-flex items-center gap-1 rounded-full border border-primary/35 bg-accent px-2 py-0.5 font-mono text-accent-foreground"
          >
            {formatMessage(t.excel.file.jumpedToRecord, {
              index: formatCount(data.highlight_record_index),
              line: formatCount(data.highlight_line),
            })}
          </span>
        {/if}
      </div>

      <div
        role="group"
        aria-label={t.excel.file.pageSizeLabel}
        class="inline-flex items-center gap-0.5 rounded-lg border border-border bg-surface-subtle p-0.5"
      >
        {#each [25, 50] as sizeOpt (sizeOpt)}
          <button
            type="button"
            aria-pressed={queryState.limit === sizeOpt}
            onclick={() => handleLimitChange(sizeOpt)}
            class={cn(
              "inline-flex h-6 items-center rounded-md px-2 font-mono text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
              queryState.limit === sizeOpt
                ? "bg-primary font-semibold text-primary-foreground"
                : "text-muted-foreground hover:bg-muted hover:text-foreground",
            )}
          >
            {formatMessage(t.excel.file.pageSizeOption, { count: sizeOpt })}
          </button>
        {/each}
      </div>
    </div>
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

  {#if records.length === 0}
    <div
      class="flex flex-col items-center gap-2 rounded-xl border border-dashed border-border bg-card px-6 py-10 text-center"
    >
      {#if isOutOfRangePage}
        <h2 class="text-base font-semibold text-foreground">
          {formatMessage(t.excel.file.pageOutOfRangeTitle, { page: formatCount(currentPage) })}
        </h2>
        <p class="max-w-md text-sm text-muted-foreground">
          {formatMessage(t.excel.file.pageOutOfRangeBody, {
            total: formatCount(data.matched_total),
          })}
        </p>
        <Link
          href={buildPageUrl(1)}
          prefetch
          class="inline-flex h-8 items-center rounded-md border border-border bg-surface-subtle px-3 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        >
          {t.excel.file.backToFirstPage}
        </Link>
      {:else}
        <h2 class="text-base font-semibold text-foreground">{t.excel.file.emptyRecordsTitle}</h2>
        <p class="max-w-md text-sm text-muted-foreground">
          {#if isFiltered}
            {t.excel.file.emptyRecordsBody}
          {:else if data.total_records > 0}
            {t.excel.file.emptyLocalizedTableBody}
          {:else}
            {t.excel.file.emptyTableBody}
          {/if}
        </p>
        {#if isFiltered}
          <Button variant="outline" size="sm" onclick={handleClearFilter}>
            {t.excel.file.filterClear}
          </Button>
        {/if}
      {/if}
    </div>
  {:else}
    <div class="flex flex-col gap-3">
      {#each records as rec, idx (`rec-${filename}-${rec.record_index}-${rec.start_line}`)}
        {@const isTargetRecord = data.highlight_record_index === rec.record_index}
        {@const statusLabel = statusBadgeLabel(rec.change_kind)}
        {@const textFields = rec.text_fields ?? []}
        {@const hasTargetField =
          isTargetRecord && textFields.some((fld) => data.highlight_line === fld.line)}
        {@const matchedRawLines = rec.matched_raw_lines ?? []}
        {@const rawKey = `raw-${rec.record_index}-${rec.start_line}`}
        {@const isRawOpen = Boolean(expandedRawJson[rawKey])}
        {@const jsonCopyKey = `raw-json:${rec.record_index}`}
        <article
          {@attach isTargetRecord && !hasTargetField ? scrollTargetIntoView : undefined}
          class={cn(
            "flex flex-col overflow-hidden rounded-xl border bg-card",
            isTargetRecord ? "border-primary ring-2 ring-ring/35" : "border-border",
            idx >= 8 && (targetRecordIdx < 0 || idx > targetRecordIdx) && "deferred-excel-card",
          )}
        >
          <div
            class={cn(
              "flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle px-4 py-2.5",
              isTargetRecord ? "bg-excel-highlight" : "bg-surface-subtle",
            )}
          >
            <div class="flex flex-wrap items-center gap-2">
              {#if rec.record_id !== null && rec.record_id !== undefined}
                <span class="inline-flex items-baseline gap-1 font-mono text-sm">
                  <span lang="en" class="text-xs text-muted-foreground">
                    {formatMessage(t.excel.file.recordIdPrefix, { field: idFieldLabel })}
                  </span>
                  <span lang="en" class="font-semibold text-foreground">{rec.record_id}</span>
                </span>
                <span lang="en" class="font-mono text-xs text-muted-foreground">
                  #{formatCount(rec.record_index)}
                </span>
              {:else}
                <span class="font-mono text-sm font-semibold text-foreground">
                  {formatMessage(t.excel.file.recordFallbackTitle, {
                    index: formatCount(rec.record_index),
                  })}
                </span>
              {/if}

              {#if statusLabel !== null}
                <span
                  class={cn(
                    "inline-flex items-center rounded-full border px-2 py-0.5 text-xs font-medium",
                    rec.change_kind === "added"
                      ? "border-diff-add-border bg-diff-add text-diff-add-foreground"
                      : rec.change_kind === "removed"
                        ? "border-diff-del-border bg-diff-del text-diff-del-foreground"
                        : "border-diff-mod-border bg-diff-mod text-diff-mod-foreground",
                  )}
                >
                  {statusLabel}
                </span>
              {/if}
            </div>

            <div class="flex flex-wrap items-center gap-1.5 text-xs">
              {#if isFiltered}
                <Link
                  href={buildFullTableRecordHref(rec.start_line)}
                  prefetch
                  class="inline-flex h-7 items-center gap-1 rounded-md border border-border-subtle bg-card px-2 font-mono text-muted-foreground transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                >
                  <span>
                    {formatMessage(t.excel.file.inFullTableLink, {
                      line: formatCount(rec.start_line),
                    })}
                  </span>
                </Link>
              {/if}

              <Link
                href={buildJsonLineHref(rec.start_line)}
                prefetch
                class="inline-flex h-7 items-center gap-1 rounded-md border border-border-subtle bg-card px-2 font-mono text-muted-foreground transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
              >
                <span>
                  {formatMessage(t.excel.file.openLineInJson, {
                    start: formatCount(rec.start_line),
                    end: formatCount(rec.end_line),
                  })}
                </span>
                <ArrowUpRight class="size-3" aria-hidden="true" />
              </Link>
            </div>
          </div>

          {#if matchedRawLines.length > 0}
            <div
              class="flex flex-col gap-1 border-b border-border-subtle bg-mark/25 px-4 py-2 text-xs"
            >
              <span class="font-medium text-muted-foreground">
                {t.excel.file.matchedRawLinesLabel}
              </span>
              <div class="flex flex-col gap-1">
                {#each matchedRawLines as hit (`hit-${rec.record_index}-${hit.line}`)}
                  <div class="flex items-baseline gap-2 font-mono">
                    <Link
                      href={buildJsonLineHref(hit.line)}
                      prefetch
                      class="shrink-0 text-primary hover:underline"
                    >
                      L{hit.line}
                    </Link>
                    <code lang="en" class="min-w-0 break-all text-foreground">{hit.content}</code>
                  </div>
                {/each}
              </div>
            </div>
          {/if}

          <div class="flex flex-col divide-y divide-border-subtle">
            {#if textFields.length === 0}
              <p class="px-4 py-3 text-xs text-muted-foreground italic">
                {t.excel.file.noLocalizedFields}
              </p>
            {:else}
              {#each textFields as fld (`fld-${rec.record_index}-${fld.line}-${fld.text_key}`)}
                {@const isTargetField = data.highlight_line === fld.line}
                {@const hashCopyKey = `hash:${rec.record_index}:${fld.line}:${fld.text_key}`}
                {@const textCopyKey = `txt:${rec.record_index}:${fld.line}:${fld.text_key}`}
                {@const secObj = toSecondaryText(fld)}
                <div
                  {@attach isTargetField ? scrollTargetIntoView : undefined}
                  class={cn(
                    "flex flex-col gap-2 px-4 py-3",
                    isTargetField && "border-l-2 border-l-primary bg-excel-highlight/55",
                  )}
                >
                  <div class="flex flex-wrap items-center justify-between gap-2">
                    <div class="flex min-w-0 flex-wrap items-center gap-1.5">
                      <code
                        lang="en"
                        class="rounded-md border border-border-subtle bg-surface-subtle px-1.5 py-0.5 font-mono text-xs font-medium text-code-key"
                      >
                        {fld.field}
                      </code>
                      <button
                        type="button"
                        onclick={() => onOpenHistory(fld.text_key)}
                        title={formatMessage(t.excel.file.jsonOpenHashHistory, {
                          hash: fld.text_key,
                        })}
                        class="inline-flex items-center rounded-md border border-border-subtle bg-card px-1.5 py-0.5 font-mono text-xs text-muted-foreground transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                      >
                        <span lang="en">#{fld.text_key}</span>
                      </button>
                      <button
                        type="button"
                        onclick={() => void copyValue(hashCopyKey, fld.text_key)}
                        aria-label={t.search.results.copyKey}
                        title={copiedId === hashCopyKey
                          ? t.search.results.copiedKey
                          : t.search.results.copyKey}
                        class="inline-flex size-6 items-center justify-center rounded-sm text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                      >
                        {#if copiedId === hashCopyKey}
                          <Check class="size-3 text-diff-add-foreground" aria-hidden="true" />
                        {:else}
                          <Copy class="size-3" aria-hidden="true" />
                        {/if}
                      </button>
                      <Link
                        href={buildJsonLineHref(fld.line)}
                        prefetch
                        class="font-mono text-xs text-muted-foreground transition-colors hover:text-primary hover:underline"
                      >
                        L{fld.line}
                      </Link>
                    </div>

                    <div class="flex shrink-0 items-center gap-1.5">
                      {#if secondaryLocale === null && fld.text !== null && fld.text !== undefined}
                        <button
                          type="button"
                          onclick={() => void copyValue(textCopyKey, fld.text ?? "")}
                          aria-label={formatMessage(t.search.results.copyLocaleText, {
                            locale: data.locale,
                          })}
                          title={copiedId === textCopyKey
                            ? t.search.results.copiedText
                            : formatMessage(t.search.results.copyLocaleText, {
                                locale: data.locale,
                              })}
                          class="inline-flex size-6 items-center justify-center rounded-sm text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                        >
                          {#if copiedId === textCopyKey}
                            <Check class="size-3 text-diff-add-foreground" aria-hidden="true" />
                          {:else}
                            <Copy class="size-3" aria-hidden="true" />
                          {/if}
                        </button>
                      {/if}
                      <Button
                        variant="outline"
                        size="xs"
                        onclick={() => onOpenHistory(fld.text_key)}
                      >
                        <Clock class="size-3" aria-hidden="true" />
                        <span>{t.search.results.historyButton}</span>
                      </Button>
                    </div>
                  </div>

                  {#if secondaryLocale !== null}
                    {#if fld.text !== null && fld.text !== undefined}
                      <BilingualText
                        primaryLocale={data.locale}
                        primaryText={fld.text}
                        primaryRubies={[]}
                        {secondaryLocale}
                        secondary={secObj}
                        showLocaleHeaders={true}
                        collapsible={true}
                        copiedSlot={copiedId === `${textCopyKey}:primary`
                          ? "primary"
                          : copiedId === `${textCopyKey}:secondary`
                            ? "secondary"
                            : null}
                        onCopyText={(slot, txt) => void copyValue(`${textCopyKey}:${slot}`, txt)}
                      />
                    {:else}
                      <div class="grid gap-3 md:grid-cols-2">
                        <div class="flex min-w-0 flex-col gap-1">
                          <span
                            lang="en"
                            class="font-mono text-xs font-medium text-muted-foreground"
                          >
                            {data.locale}
                          </span>
                          <p class="text-xs text-muted-foreground italic">
                            {formatMessage(t.excel.file.unresolvedHash, { locale: data.locale })}
                          </p>
                        </div>
                        <div
                          class="flex min-w-0 flex-col gap-1 md:border-l md:border-border-subtle md:pl-4"
                        >
                          <span
                            lang="en"
                            class="font-mono text-xs font-medium text-muted-foreground"
                          >
                            {secondaryLocale}
                          </span>
                          {#if fld.secondary_text !== null && fld.secondary_text !== undefined}
                            <div
                              lang={secondaryLocale === "CHS" ? "zh-Hans" : "en"}
                              class="text-sm leading-relaxed break-words whitespace-pre-wrap text-foreground"
                            >
                              {fld.secondary_text}
                            </div>
                          {:else}
                            <p class="text-xs text-muted-foreground italic">
                              {formatMessage(t.excel.file.unresolvedHash, {
                                locale: secondaryLocale,
                              })}
                            </p>
                          {/if}
                        </div>
                      </div>
                    {/if}
                  {:else if fld.text !== null && fld.text !== undefined}
                    <div
                      lang={primaryLang}
                      class="text-sm leading-relaxed break-words whitespace-pre-wrap text-foreground"
                    >
                      {fld.text}
                    </div>
                  {:else}
                    <p class="text-xs text-muted-foreground italic">
                      {formatMessage(t.excel.file.unresolvedHash, { locale: data.locale })}
                    </p>
                  {/if}
                </div>
              {/each}
            {/if}
          </div>

          <details
            open={isRawOpen}
            ontoggle={(event) => {
              const nextOpen = event.currentTarget.open;
              if (Boolean(expandedRawJson[rawKey]) !== nextOpen) {
                expandedRawJson = { ...expandedRawJson, [rawKey]: nextOpen };
              }
            }}
            class="group border-t border-border-subtle bg-surface-subtle/60"
          >
            <summary
              class="flex cursor-pointer list-none items-center justify-between gap-2 px-4 py-2 text-xs font-medium text-muted-foreground transition-colors hover:bg-muted/60 hover:text-foreground focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring"
            >
              <span class="inline-flex items-center gap-1.5">
                <Braces class="size-3.5" aria-hidden="true" />
                <span>
                  {#if (rec.other_field_count ?? 0) > 0}
                    {formatMessage(t.excel.file.rawJsonToggle, {
                      count: formatCount(rec.other_field_count ?? 0),
                    })}
                  {:else}
                    {t.excel.file.rawJsonTogglePlain}
                  {/if}
                </span>
              </span>
            </summary>

            {#if isRawOpen}
              {@const rawJsonLines = (rec.raw_json ?? "").split("\n")}
              <div class="relative border-t border-border-subtle bg-card">
                <div
                  class="flex justify-end border-b border-border-subtle bg-surface-subtle/50 px-3 py-1.5"
                >
                  <button
                    type="button"
                    onclick={() => void copyValue(jsonCopyKey, rec.raw_json ?? "")}
                    class="inline-flex h-6 items-center gap-1 rounded-md border border-border-subtle bg-card px-2 text-xs font-medium text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                  >
                    {#if copiedId === jsonCopyKey}
                      <Check class="size-3 text-diff-add-foreground" aria-hidden="true" />
                      <span>{t.excel.file.copiedJson}</span>
                    {:else}
                      <Copy class="size-3" aria-hidden="true" />
                      <span>{t.excel.file.copyJson}</span>
                    {/if}
                  </button>
                </div>
                <div class="overflow-x-auto px-3 py-2.5">
                  <pre
                    lang="en"
                    class="font-mono text-xs leading-relaxed">{#each rawJsonLines as rawLine, lineOffset (`raw-${rec.record_index}-${lineOffset}`)}{@const parsed =
                        parseCanonicalJsonLine(rawLine)}<span class="block"
                        ><span
                          class="mr-3 inline-block w-14 text-right text-muted-foreground/60 tabular-nums select-none"
                          >{rec.start_line + lineOffset}</span
                        ><span>{parsed.indent}</span>{#if parsed.keyToken !== null}<span
                            class="text-code-key">{parsed.keyToken}</span
                          ><span class="text-muted-foreground">{parsed.colon}</span>{/if}<span
                          class={valueColorClass(parsed.valueKind)}>{parsed.valueToken}</span
                        ><span class="text-muted-foreground">{parsed.trailingComma}</span></span
                      >{/each}</pre>
                </div>
              </div>
            {/if}
          </details>
        </article>
      {/each}
    </div>
  {/if}

  {#if data.matched_total > currentLimit}
    <PaginationBar
      page={currentPage}
      total={data.matched_total}
      limit={currentLimit}
      {buildPageUrl}
    />
  {/if}
</div>
