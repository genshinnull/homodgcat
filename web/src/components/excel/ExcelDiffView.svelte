<script lang="ts">
  import { Link, router } from "@inertiajs/svelte";
  import ArrowRight from "@lucide/svelte/icons/arrow-right";
  import ArrowUpRight from "@lucide/svelte/icons/arrow-up-right";
  import CircleX from "@lucide/svelte/icons/circle-x";
  import Clock from "@lucide/svelte/icons/clock";
  import LayoutList from "@lucide/svelte/icons/layout-list";
  import Search from "@lucide/svelte/icons/search";
  import X from "@lucide/svelte/icons/x";

  import BilingualDiff from "@/components/search/BilingualDiff.svelte";
  import BilingualText from "@/components/search/BilingualText.svelte";
  import DiffView from "@/components/search/DiffView.svelte";
  import PaginationBar from "@/components/search/PaginationBar.svelte";
  import { Button } from "@/components/ui/button";
  import { Input } from "@/components/ui/input";
  import type {
    AddedExcelField,
    ExcelDiffCounts,
    ExcelDiffQueryState,
    ExcelDiffRecord,
    ExcelDiffResponse,
    ExcelFileResponse,
    ModifiedExcelField,
    PatchSummary,
    RemovedExcelField,
    SecondaryText,
    UnchangedExcelField,
  } from "@/generated/types";
  import { reconstructTextFromDiffBlocks } from "@/lib/excel-json.ts";
  import { buildExcelDiffUrl, buildExcelFileUrl, type ExcelChangeKind } from "@/lib/excel-url.ts";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import type { Locale } from "@/lib/search-url.ts";
  import type { DiffBlock } from "@/lib/text-render.ts";
  import { cn } from "@/lib/utils.ts";

  type AnyDiffField =
    | UnchangedExcelField
    | AddedExcelField
    | RemovedExcelField
    | ModifiedExcelField;

  interface Props {
    filename: string;
    state: ExcelDiffQueryState;
    patchSummary: PatchSummary;
    diff: ExcelDiffResponse | null;
    fileMeta: ExcelFileResponse | null;
    counterpartDiff: ExcelDiffCounts | null;
    error: string | null;
    onOpenHistory: (textKey: string) => void;
  }

  let {
    filename,
    state: queryState,
    patchSummary,
    diff,
    fileMeta,
    counterpartDiff,
    error,
    onOpenHistory,
  }: Props = $props();

  let searchInput = $derived(queryState.q);
  let viewMode = $state<"diff" | "latest">("diff");

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const numberFormatter = $derived(new Intl.NumberFormat(uiLang));
  const primaryLang = $derived(queryState.locale === "CHS" ? "zh-Hans" : "en");
  const secondaryLocale = $derived<Locale | null>(
    diff?.secondary_locale ?? queryState.secondary_locale,
  );
  const secondaryLang = $derived(secondaryLocale === "CHS" ? "zh-Hans" : "en");
  const counterpartLocale = $derived<Locale>(queryState.locale === "CHS" ? "EN" : "CHS");
  const fromVersion = $derived(diff?.from_version ?? patchSummary.from_version);
  const toVersion = $derived(diff?.to_version ?? patchSummary.to_version);
  const records = $derived(diff?.records ?? []);
  const fieldSummaries = $derived(diff?.field_summaries ?? []);
  const totalRecords = $derived(diff?.total_records ?? records.length);
  const fileExists = $derived(diff !== null ? (diff.file_exists ?? true) : fileMeta !== null);
  const idFieldLabel = $derived(diff?.id_field ?? "id");
  const totalUnfilteredCount = $derived(
    diff !== null
      ? diff.counts.added_records + diff.counts.modified_records + diff.counts.removed_records
      : 0,
  );
  const hasAnyModified = $derived(
    records.some((rec) =>
      (rec.fields ?? []).some((f) => f.kind === "modified" || f.secondary?.kind === "modified"),
    ),
  );
  const hasActiveFilters = $derived(
    queryState.kind !== null || queryState.field !== null || queryState.q.trim().length > 0,
  );
  const isOutOfRangePage = $derived(
    records.length === 0 && totalRecords > 0 && queryState.page > 1,
  );
  const rangeStart = $derived(
    records.length > 0 ? (queryState.page - 1) * queryState.limit + 1 : 0,
  );
  const rangeEnd = $derived(records.length > 0 ? rangeStart + records.length - 1 : 0);

  function formatCount(value: number): string {
    return numberFormatter.format(value);
  }

  function navigateDiff(overrides: Partial<ExcelDiffQueryState>): void {
    const next = { ...queryState, ...overrides };
    router.get(
      buildExcelDiffUrl(filename, {
        channel: next.channel,
        locale: next.locale,
        secondaryLocale: next.secondary_locale,
        kind: next.kind,
        field: next.field,
        q: next.q,
        page: next.page,
        limit: next.limit,
      }),
    );
  }

  function submitFilter(event: SubmitEvent): void {
    event.preventDefault();
    navigateDiff({ q: searchInput.trim(), page: 1 });
  }

  function clearAllFilters(): void {
    searchInput = "";
    navigateDiff({ kind: null, field: null, q: "", page: 1 });
  }

  function buildPageUrl(targetPage: number): string {
    return buildExcelDiffUrl(filename, {
      channel: queryState.channel,
      locale: queryState.locale,
      secondaryLocale: queryState.secondary_locale,
      kind: queryState.kind,
      field: queryState.field,
      q: queryState.q,
      page: targetPage,
      limit: queryState.limit,
    });
  }

  function buildRecordHref(line: number): string {
    return buildExcelFileUrl(filename, {
      channel: queryState.channel,
      locale: queryState.locale,
      secondaryLocale: queryState.secondary_locale,
      view: "records",
      line,
    });
  }

  function buildJsonHref(line: number): string {
    return buildExcelFileUrl(filename, {
      channel: queryState.channel,
      locale: queryState.locale,
      secondaryLocale: queryState.secondary_locale,
      view: "json",
      line,
    });
  }

  function splitRecordFields(rec: ExcelDiffRecord): {
    readonly contextFields: readonly UnchangedExcelField[];
    readonly changedFields: readonly (AddedExcelField | RemovedExcelField | ModifiedExcelField)[];
  } {
    const contextFields: UnchangedExcelField[] = [];
    const changedFields: (AddedExcelField | RemovedExcelField | ModifiedExcelField)[] = [];
    for (const fld of rec.fields ?? []) {
      if (fld.kind === "unchanged") {
        contextFields.push(fld);
      } else {
        changedFields.push(fld);
      }
    }
    return { contextFields, changedFields };
  }

  function extractSecondaryPayload(fld: AnyDiffField): {
    readonly secondaryText: SecondaryText | null;
    readonly secondaryDiff: readonly DiffBlock[];
    readonly secondaryRemoved: boolean;
  } {
    const sec = fld.secondary;
    if (sec === null || sec === undefined) {
      return { secondaryText: null, secondaryDiff: [], secondaryRemoved: false };
    }
    if (sec.kind === "modified") {
      return {
        secondaryText: {
          doc_id: 0,
          text: reconstructTextFromDiffBlocks(sec.diff, "new"),
          rubies: [],
          version_spans: "",
          pair_first_seen: "",
        },
        secondaryDiff: sec.diff,
        secondaryRemoved: false,
      };
    }
    if (sec.kind === "removed") {
      return {
        secondaryText: {
          doc_id: 0,
          text: "",
          rubies: [],
          version_spans: "",
          pair_first_seen: "",
        },
        secondaryDiff: [{ kind: "delete", text: sec.text }],
        secondaryRemoved: true,
      };
    }
    return {
      secondaryText: {
        doc_id: 0,
        text: sec.text,
        rubies: [],
        version_spans: "",
        pair_first_seen: "",
        change: sec.kind === "added" ? { kind: "added" } : null,
      },
      secondaryDiff: [],
      secondaryRemoved: false,
    };
  }

  function recordKindBadgeLabel(kind: ExcelChangeKind): string {
    if (kind === "added") {
      return t.excel.file.statusAdded;
    }
    if (kind === "removed") {
      return t.excel.file.statusRemoved;
    }
    return t.excel.file.statusModified;
  }

  function recordKindBadgeClass(kind: ExcelChangeKind): string {
    if (kind === "added") {
      return "border-diff-add-border bg-diff-add text-diff-add-foreground";
    }
    if (kind === "removed") {
      return "border-diff-del-border bg-diff-del text-diff-del-foreground";
    }
    return "border-diff-mod-border bg-diff-mod text-diff-mod-foreground";
  }

  const counterpartDiffHref = $derived(
    buildExcelDiffUrl(filename, {
      channel: queryState.channel,
      locale: counterpartLocale,
      secondaryLocale: queryState.secondary_locale !== null ? queryState.locale : null,
    }),
  );

  const browseRecordsHref = $derived(
    buildExcelFileUrl(filename, {
      channel: queryState.channel,
      locale: queryState.locale,
      secondaryLocale: queryState.secondary_locale,
      view: "records",
    }),
  );
</script>

<div class="flex flex-col gap-4">
  <div class="flex flex-wrap items-center justify-between gap-2">
    <p class="text-sm text-muted-foreground">
      {#if fromVersion !== null && toVersion !== null}
        {formatMessage(t.excel.diff.subtitle, { from: fromVersion, to: toVersion })}
      {:else}
        {t.excel.diff.subtitleNoWindow}
      {/if}
    </p>

    {#if hasAnyModified}
      <div
        role="group"
        aria-label={t.search.results.diffViewLabel}
        class="inline-flex shrink-0 items-center gap-0.5 rounded-lg border border-border bg-surface-subtle p-0.5"
      >
        <button
          type="button"
          aria-pressed={viewMode === "diff"}
          onclick={() => {
            viewMode = "diff";
          }}
          class={cn(
            "inline-flex h-6 items-center rounded-md px-2.5 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
            viewMode === "diff"
              ? "bg-primary font-semibold text-primary-foreground"
              : "text-muted-foreground hover:bg-muted hover:text-foreground",
          )}
        >
          {t.search.results.diffViewInline}
        </button>
        <button
          type="button"
          aria-pressed={viewMode === "latest"}
          onclick={() => {
            viewMode = "latest";
          }}
          class={cn(
            "inline-flex h-6 items-center rounded-md px-2.5 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
            viewMode === "latest"
              ? "bg-primary font-semibold text-primary-foreground"
              : "text-muted-foreground hover:bg-muted hover:text-foreground",
          )}
        >
          {t.search.results.diffViewLatest}
        </button>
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

  {#if diff === null}
    {#if error === null}
      <div
        class="flex flex-col items-center gap-3 rounded-xl border border-dashed border-border bg-card px-6 py-10 text-center"
      >
        <h2 class="text-base font-semibold text-foreground">
          {#if fromVersion !== null && toVersion !== null}
            {formatMessage(t.excel.diff.emptyNoChangesTitle, {
              locale: queryState.locale,
              from: fromVersion,
              to: toVersion,
            })}
          {:else}
            {formatMessage(t.excel.diff.emptyNoChangesNoWindow, { locale: queryState.locale })}
          {/if}
        </h2>
        <p class="max-w-lg text-sm text-muted-foreground">{t.excel.diff.emptyNoChangesBody}</p>
        <div class="flex flex-wrap items-center justify-center gap-2 pt-1">
          {#if counterpartDiff !== null}
            <Link
              href={counterpartDiffHref}
              prefetch
              class="inline-flex h-8 items-center gap-1.5 rounded-lg bg-primary px-3 text-xs font-medium text-primary-foreground transition-colors hover:bg-primary/90 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
            >
              <span>
                {formatMessage(t.excel.diff.switchCounterpart, {
                  locale: counterpartLocale,
                  added: formatCount(counterpartDiff.added_records),
                  modified: formatCount(counterpartDiff.modified_records),
                  removed: formatCount(counterpartDiff.removed_records),
                })}
              </span>
              <ArrowRight class="size-3.5" aria-hidden="true" />
            </Link>
          {/if}
          {#if fileMeta !== null}
            <Link
              href={browseRecordsHref}
              prefetch
              class="inline-flex h-8 items-center gap-1.5 rounded-lg border border-border bg-surface-subtle px-3 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
            >
              <LayoutList class="size-3.5" aria-hidden="true" />
              <span>{t.excel.diff.browseRecordsCta}</span>
            </Link>
          {/if}
        </div>
      </div>
    {/if}
  {:else}
    {#if !fileExists && toVersion !== null}
      <div
        class="rounded-lg border border-diff-del-border bg-diff-del/60 px-3.5 py-2.5 text-xs font-medium text-diff-del-foreground"
      >
        {formatMessage(t.excel.diff.removedFileBanner, { to: toVersion })}
      </div>
    {/if}

    <div class="flex flex-col gap-3 rounded-xl border border-border bg-card p-3.5">
      <div class="flex flex-col gap-2.5 lg:flex-row lg:items-center lg:justify-between">
        <div
          role="group"
          aria-label={t.excel.diff.kindGroupLabel}
          class="flex flex-wrap items-center gap-1.5"
        >
          <button
            type="button"
            aria-pressed={queryState.kind === null}
            onclick={() => navigateDiff({ kind: null, page: 1 })}
            class={cn(
              "inline-flex h-7 items-center rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
              queryState.kind === null
                ? "border-primary bg-primary text-primary-foreground"
                : "border-border bg-surface-subtle text-foreground hover:bg-muted",
            )}
          >
            {formatMessage(t.excel.diff.kindAll, { count: formatCount(totalUnfilteredCount) })}
          </button>

          {#if diff.counts.modified_records > 0 || queryState.kind === "modified"}
            <button
              type="button"
              aria-pressed={queryState.kind === "modified"}
              onclick={() => navigateDiff({ kind: "modified", page: 1 })}
              class={cn(
                "inline-flex h-7 items-center rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                queryState.kind === "modified"
                  ? "border-diff-mod-border bg-diff-mod font-semibold text-diff-mod-foreground"
                  : "border-border bg-surface-subtle text-foreground hover:bg-muted",
              )}
            >
              {formatMessage(t.excel.diff.kindModified, {
                count: formatCount(diff.counts.modified_records),
              })}
            </button>
          {/if}

          {#if diff.counts.added_records > 0 || queryState.kind === "added"}
            <button
              type="button"
              aria-pressed={queryState.kind === "added"}
              onclick={() => navigateDiff({ kind: "added", page: 1 })}
              class={cn(
                "inline-flex h-7 items-center rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                queryState.kind === "added"
                  ? "border-diff-add-border bg-diff-add font-semibold text-diff-add-foreground"
                  : "border-border bg-surface-subtle text-foreground hover:bg-muted",
              )}
            >
              {formatMessage(t.excel.diff.kindAdded, {
                count: formatCount(diff.counts.added_records),
              })}
            </button>
          {/if}

          {#if diff.counts.removed_records > 0 || queryState.kind === "removed"}
            <button
              type="button"
              aria-pressed={queryState.kind === "removed"}
              onclick={() => navigateDiff({ kind: "removed", page: 1 })}
              class={cn(
                "inline-flex h-7 items-center rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                queryState.kind === "removed"
                  ? "border-diff-del-border bg-diff-del font-semibold text-diff-del-foreground"
                  : "border-border bg-surface-subtle text-foreground hover:bg-muted",
              )}
            >
              {formatMessage(t.excel.diff.kindRemoved, {
                count: formatCount(diff.counts.removed_records),
              })}
            </button>
          {/if}
        </div>

        <search class="w-full lg:w-80">
          <form onsubmit={submitFilter} class="flex items-center gap-1.5">
            <Input
              type="search"
              bind:value={searchInput}
              aria-label={t.excel.diff.filterLabel}
              placeholder={t.excel.diff.filterPlaceholder}
              enterkeyhint="search"
              class="min-w-0 flex-1"
            />
            <Button type="submit" size="sm">
              <Search class="size-3.5" aria-hidden="true" />
              <span>{t.excel.file.filterSubmit}</span>
            </Button>
            {#if hasActiveFilters}
              <Button
                type="button"
                variant="outline"
                size="sm"
                onclick={clearAllFilters}
                aria-label={t.excel.diff.clearDiffFilters}
                title={t.excel.diff.clearDiffFilters}
              >
                <X class="size-3.5" aria-hidden="true" />
              </Button>
            {/if}
          </form>
        </search>
      </div>

      {#if fieldSummaries.length > 0}
        <div
          class="flex flex-wrap items-center gap-1.5 border-t border-border-subtle pt-2.5 text-xs"
        >
          <span class="font-medium text-muted-foreground">{t.excel.diff.fieldsLabel}</span>
          <button
            type="button"
            aria-pressed={queryState.field === null}
            onclick={() => navigateDiff({ field: null, page: 1 })}
            class={cn(
              "inline-flex h-6 items-center rounded-md border px-2 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
              queryState.field === null
                ? "border-primary bg-accent font-semibold text-accent-foreground"
                : "border-border-subtle bg-surface-subtle text-muted-foreground hover:bg-muted hover:text-foreground",
            )}
          >
            {t.excel.diff.allFields}
          </button>
          {#each fieldSummaries as fs (fs.field)}
            {@const isSelected = queryState.field === fs.field}
            <button
              type="button"
              aria-pressed={isSelected}
              onclick={() => navigateDiff({ field: isSelected ? null : fs.field, page: 1 })}
              class={cn(
                "inline-flex h-6 items-center gap-1.5 rounded-md border px-2 font-mono text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                isSelected
                  ? "border-primary bg-accent font-semibold text-accent-foreground"
                  : "border-border-subtle bg-surface-subtle text-foreground hover:bg-muted",
              )}
            >
              <span lang="en">{fs.field}</span>
              <span class="inline-flex items-center gap-1 text-[11px] tabular-nums">
                {#if (fs.modified ?? 0) > 0}
                  <span class="text-diff-mod-foreground">~{fs.modified}</span>
                {/if}
                {#if (fs.added ?? 0) > 0}
                  <span class="text-diff-add-foreground">+{fs.added}</span>
                {/if}
                {#if (fs.removed ?? 0) > 0}
                  <span class="text-diff-del-foreground">-{fs.removed}</span>
                {/if}
              </span>
            </button>
          {/each}
        </div>
      {/if}

      {#if records.length > 0}
        <div class="border-t border-border-subtle pt-2 text-xs text-muted-foreground">
          {formatMessage(t.excel.diff.resultsCount, {
            start: formatCount(rangeStart),
            end: formatCount(rangeEnd),
            total: formatCount(totalRecords),
          })}
        </div>
      {/if}
    </div>

    {#if records.length === 0}
      <div
        class="flex flex-col items-center gap-2 rounded-xl border border-dashed border-border bg-card px-6 py-10 text-center"
      >
        {#if isOutOfRangePage}
          <h2 class="text-base font-semibold text-foreground">
            {formatMessage(t.excel.file.pageOutOfRangeTitle, {
              page: formatCount(queryState.page),
            })}
          </h2>
          <p class="max-w-md text-sm text-muted-foreground">
            {formatMessage(t.excel.file.pageOutOfRangeBody, {
              total: formatCount(totalRecords),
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
          <h2 class="text-base font-semibold text-foreground">{t.excel.diff.emptyFilteredTitle}</h2>
          <Button variant="outline" size="sm" onclick={clearAllFilters}>
            {t.excel.diff.clearDiffFilters}
          </Button>
        {/if}
      </div>
    {:else}
      <div class="flex flex-col gap-3">
        {#each records as rec, idx (`diff-rec-${idx}-${rec.record_id ?? "none"}-${rec.new_line ?? "none"}`)}
          {@const { contextFields, changedFields } = splitRecordFields(rec)}
          <article
            class={cn(
              "flex flex-col overflow-hidden rounded-xl border border-border bg-card",
              idx >= 8 && "deferred-excel-card",
            )}
          >
            <div
              class="flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle bg-surface-subtle px-4 py-2.5"
            >
              <div class="flex flex-wrap items-center gap-2">
                <span
                  class={cn(
                    "inline-flex items-center rounded-full border px-2 py-0.5 text-xs font-medium",
                    recordKindBadgeClass(rec.change_kind),
                  )}
                >
                  {recordKindBadgeLabel(rec.change_kind)}
                </span>

                {#if rec.record_id !== null && rec.record_id !== undefined}
                  <span class="inline-flex items-baseline gap-1 font-mono text-sm">
                    <span lang="en" class="text-xs text-muted-foreground">
                      {formatMessage(t.excel.file.recordIdPrefix, { field: idFieldLabel })}
                    </span>
                    <span lang="en" class="font-semibold text-foreground">{rec.record_id}</span>
                  </span>
                {:else}
                  <span class="font-mono text-sm font-semibold text-foreground">
                    {formatMessage(t.excel.file.recordFallbackTitle, {
                      index: formatCount(rangeStart + idx),
                    })}
                  </span>
                {/if}
              </div>

              {#if fileExists && rec.new_line !== null && rec.new_line !== undefined}
                <div class="flex flex-wrap items-center gap-1.5 text-xs">
                  <Link
                    href={buildRecordHref(rec.new_line)}
                    prefetch
                    class="inline-flex h-7 items-center gap-1 rounded-md border border-border-subtle bg-card px-2 font-medium text-foreground transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                  >
                    <LayoutList class="size-3.5" aria-hidden="true" />
                    <span>{t.excel.diff.openRecord}</span>
                  </Link>
                  <Link
                    href={buildJsonHref(rec.new_line)}
                    prefetch
                    class="inline-flex h-7 items-center gap-1 rounded-md border border-border-subtle bg-card px-2 font-mono text-muted-foreground transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                  >
                    <span>
                      {formatMessage(t.excel.file.openSingleLineInJson, {
                        line: formatCount(rec.new_line),
                      })}
                    </span>
                    <ArrowUpRight class="size-3" aria-hidden="true" />
                  </Link>
                </div>
              {/if}
            </div>

            {#if contextFields.length > 0}
              <div
                class="flex flex-col gap-1.5 border-b border-border-subtle bg-surface-subtle/50 px-4 py-2 text-xs"
              >
                <span class="font-medium text-muted-foreground"
                  >{t.excel.diff.contextStripLabel}</span
                >
                <div class="flex flex-col gap-1">
                  {#each contextFields as ctx (`ctx-${idx}-${ctx.field}-${ctx.text_key}`)}
                    {@const secInfo = extractSecondaryPayload(ctx)}
                    <div class="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
                      <code lang="en" class="font-mono text-[11px] text-muted-foreground">
                        {ctx.field}
                      </code>
                      <span lang={primaryLang} class="font-medium text-foreground">
                        {ctx.text}
                      </span>
                      {#if secondaryLocale !== null && secInfo.secondaryText !== null}
                        <span class="text-border" aria-hidden="true">|</span>
                        <span lang={secondaryLang} class="text-muted-foreground">
                          {secInfo.secondaryText.text}
                        </span>
                      {/if}
                      <button
                        type="button"
                        onclick={() => onOpenHistory(ctx.text_key)}
                        class="font-mono text-[11px] text-muted-foreground hover:text-primary hover:underline"
                      >
                        <span lang="en">#{ctx.text_key}</span>
                      </button>
                    </div>
                  {/each}
                </div>
              </div>
            {/if}

            <div class="flex flex-col divide-y divide-border-subtle">
              {#each changedFields as fld, fIdx (`ch-${idx}-${fIdx}-${fld.field}`)}
                {@const historyKey = fld.kind === "modified" ? fld.new_text_key : fld.text_key}
                {@const secInfo = extractSecondaryPayload(fld)}
                <div class="flex flex-col gap-2 px-4 py-3">
                  <div class="flex flex-wrap items-center justify-between gap-2">
                    <div class="flex min-w-0 flex-wrap items-center gap-1.5">
                      <code
                        lang="en"
                        class="rounded-md border border-border-subtle bg-surface-subtle px-1.5 py-0.5 font-mono text-xs font-medium text-code-key"
                      >
                        {fld.field}
                      </code>
                      {#if rec.change_kind === "modified"}
                        <span
                          class={cn(
                            "inline-flex items-center rounded-full border px-1.5 py-px text-[11px] font-medium",
                            recordKindBadgeClass(fld.kind),
                          )}
                        >
                          {recordKindBadgeLabel(fld.kind)}
                        </span>
                      {/if}
                      {#if fld.kind === "modified" && fld.old_text_key !== fld.new_text_key}
                        <span lang="en" class="font-mono text-xs text-muted-foreground">
                          #{fld.old_text_key} → #{fld.new_text_key}
                        </span>
                      {:else}
                        <span lang="en" class="font-mono text-xs text-muted-foreground">
                          #{historyKey}
                        </span>
                      {/if}
                    </div>

                    <Button variant="outline" size="xs" onclick={() => onOpenHistory(historyKey)}>
                      <Clock class="size-3" aria-hidden="true" />
                      <span>{t.search.results.historyButton}</span>
                    </Button>
                  </div>

                  {#if fld.kind === "modified"}
                    {@const latestPrimary = reconstructTextFromDiffBlocks(fld.diff, "new")}
                    {#if viewMode === "latest"}
                      {#if secondaryLocale !== null}
                        {#if secInfo.secondaryRemoved}
                          <div class="grid gap-3 md:grid-cols-2 md:gap-0">
                            <div class="flex min-w-0 flex-col gap-1 md:pr-4">
                              <span
                                lang="en"
                                class="font-mono text-xs font-medium text-muted-foreground"
                              >
                                {queryState.locale}
                              </span>
                              <div
                                lang={primaryLang}
                                class="text-sm leading-relaxed break-words whitespace-pre-wrap text-foreground"
                              >
                                {latestPrimary}
                              </div>
                            </div>
                            <div
                              class="flex min-w-0 flex-col gap-1 border-t border-border-subtle pt-2 md:border-t-0 md:border-l md:pt-0 md:pl-4"
                            >
                              <span
                                lang="en"
                                class="font-mono text-xs font-medium text-muted-foreground"
                              >
                                {secondaryLocale}
                              </span>
                              <p class="text-xs text-muted-foreground italic">
                                {formatMessage(t.excel.diff.removedSecondaryNotice, {
                                  locale: secondaryLocale,
                                })}
                              </p>
                            </div>
                          </div>
                        {:else}
                          <BilingualText
                            primaryLocale={queryState.locale}
                            primaryText={latestPrimary}
                            primaryRubies={[]}
                            {secondaryLocale}
                            secondary={secInfo.secondaryText}
                            showLocaleHeaders={true}
                            collapsible={false}
                          />
                        {/if}
                      {:else}
                        <div
                          lang={primaryLang}
                          class="text-sm leading-relaxed break-words whitespace-pre-wrap text-foreground"
                        >
                          {latestPrimary}
                        </div>
                      {/if}
                    {:else if secondaryLocale !== null}
                      <BilingualDiff
                        primaryLocale={queryState.locale}
                        primaryText={latestPrimary}
                        primaryDiff={fld.diff}
                        {secondaryLocale}
                        secondary={secInfo.secondaryText}
                        secondaryDiffOverride={secInfo.secondaryDiff}
                        showLocaleHeaders={true}
                      />
                    {:else}
                      <DiffView blocks={fld.diff} text={latestPrimary} lang={primaryLang} />
                    {/if}
                  {:else}
                    <div
                      class={cn(
                        "rounded-lg border px-3 py-2",
                        fld.kind === "added"
                          ? "border-diff-add-border/70 bg-diff-add/35"
                          : "border-diff-del-border/70 bg-diff-del/35",
                      )}
                    >
                      {#if secondaryLocale !== null}
                        <div class="grid gap-3 md:grid-cols-2 md:gap-0">
                          <div class="flex min-w-0 flex-col gap-1 md:pr-4">
                            <span
                              lang="en"
                              class="font-mono text-xs font-medium text-muted-foreground"
                            >
                              {queryState.locale}
                            </span>
                            <div
                              lang={primaryLang}
                              class="text-sm leading-relaxed break-words whitespace-pre-wrap text-foreground"
                            >
                              {fld.text}
                            </div>
                          </div>
                          <div
                            class="flex min-w-0 flex-col gap-1 border-t border-border-subtle pt-2 md:border-t-0 md:border-l md:pt-0 md:pl-4"
                          >
                            <span
                              lang="en"
                              class="font-mono text-xs font-medium text-muted-foreground"
                            >
                              {secondaryLocale}
                            </span>
                            {#if secInfo.secondaryDiff.length > 0 && (viewMode === "diff" || (fld.kind === "removed" && secInfo.secondaryRemoved))}
                              <DiffView
                                blocks={secInfo.secondaryDiff}
                                text={secInfo.secondaryText?.text}
                                lang={secondaryLang}
                              />
                            {:else if secInfo.secondaryRemoved}
                              <p class="text-xs text-muted-foreground italic">
                                {formatMessage(t.excel.diff.removedSecondaryNotice, {
                                  locale: secondaryLocale,
                                })}
                              </p>
                            {:else if secInfo.secondaryText !== null}
                              <div
                                lang={secondaryLang}
                                class="text-sm leading-relaxed break-words whitespace-pre-wrap text-foreground"
                              >
                                {secInfo.secondaryText.text}
                              </div>
                            {:else}
                              <p class="text-xs text-muted-foreground italic">
                                {formatMessage(t.search.results.noSecondary, {
                                  locale: secondaryLocale,
                                })}
                              </p>
                            {/if}
                          </div>
                        </div>
                      {:else}
                        <div
                          lang={primaryLang}
                          class="text-sm leading-relaxed break-words whitespace-pre-wrap text-foreground"
                        >
                          {fld.text}
                        </div>
                      {/if}
                    </div>
                  {/if}
                </div>
              {/each}
            </div>
          </article>
        {/each}
      </div>
    {/if}

    {#if totalRecords > queryState.limit}
      <PaginationBar
        page={queryState.page}
        total={totalRecords}
        limit={queryState.limit}
        {buildPageUrl}
      />
    {/if}
  {/if}
</div>
