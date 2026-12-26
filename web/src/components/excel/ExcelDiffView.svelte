<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import ArrowRight from "@lucide/svelte/icons/arrow-right";
  import ArrowUpRight from "@lucide/svelte/icons/arrow-up-right";
  import Clock from "@lucide/svelte/icons/clock";
  import LayoutList from "@lucide/svelte/icons/layout-list";
  import Search from "@lucide/svelte/icons/search";
  import X from "@lucide/svelte/icons/x";

  import BilingualDiff from "@/components/search/BilingualDiff.svelte";
  import BilingualText from "@/components/search/BilingualText.svelte";
  import DiffView from "@/components/search/DiffView.svelte";
  import PaginationBar from "@/components/search/PaginationBar.svelte";
  import {
    AppLink,
    DiffViewToggle,
    EmptyState,
    ErrorAlert,
    FilterPillBar,
    SearchInput,
    SegmentedToggle,
    StatusBadge,
    type DiffViewMode,
    type FilterPillOption,
    type StatusTone,
  } from "@/components/shared";
  import { Button } from "@/components/ui/button";
  import type {
    AddedExcelField,
    BundleInfo,
    ExcelDiffCounts,
    ExcelDiffQueryState,
    ExcelDiffRecord,
    ExcelDiffResponse,
    ModifiedExcelField,
    RemovedExcelField,
    SecondaryText,
    UnchangedExcelField,
  } from "@/generated/types";
  import { reconstructTextFromDiffBlocks } from "@/lib/excel-json.ts";
  import {
    buildExcelDiffUrl,
    buildExcelFileUrl,
    resolveExcelDiffFromVersion,
    type ExcelChangeKind,
  } from "@/lib/excel-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Locale } from "@/lib/search-url.ts";
  import type { DiffBlock } from "@/lib/text-render.ts";
  import { cn } from "@/lib/utils.ts";

  type AnyDiffField =
    | UnchangedExcelField
    | AddedExcelField
    | RemovedExcelField
    | ModifiedExcelField;

  interface Props {
    bundle: BundleInfo;
    filename: string;
    state: ExcelDiffQueryState;
    diff: ExcelDiffResponse | null;
    counterpartDiff: ExcelDiffCounts | null;
    error: string | null;
    onOpenHistory: (textKey: string) => void;
  }

  const KIND_TONES: Readonly<Record<ExcelChangeKind, StatusTone>> = {
    added: "add",
    modified: "mod",
    removed: "del",
  };

  let {
    bundle,
    filename,
    state: queryState,
    diff,
    counterpartDiff,
    error,
    onOpenHistory,
  }: Props = $props();

  let searchInput = $derived(queryState.q);
  let viewMode = $state<DiffViewMode>("diff");

  const d = $derived(i18n.t.excel.diff);
  const f = $derived(i18n.t.excel.file);
  const primaryLang = $derived(queryState.locale === "CHS" ? "zh-Hans" : "en");
  const secondaryLocale = $derived<Locale | null>(
    diff?.secondary_locale ?? queryState.secondary_locale,
  );
  const secondaryLang = $derived(secondaryLocale === "CHS" ? "zh-Hans" : "en");
  const counterpartLocale = $derived<Locale>(queryState.locale === "CHS" ? "EN" : "CHS");
  const fromVersion = $derived(
    resolveExcelDiffFromVersion(queryState.channel, diff?.from_version, bundle),
  );
  const toVersion = $derived(
    diff?.to_version ?? (queryState.channel === "BETA" ? bundle.latest_beta : bundle.latest_rel),
  );
  const records = $derived(diff?.records ?? []);
  const fieldSummaries = $derived(diff?.field_summaries ?? []);
  const totalRecords = $derived(diff?.total_records ?? records.length);
  const idFieldLabel = $derived(diff?.id_field ?? "id");
  const hasAnyModified = $derived(
    records.some((rec) =>
      (rec.fields ?? []).some((fl) => fl.kind === "modified" || fl.secondary?.kind === "modified"),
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

  const kindOptions = $derived<readonly FilterPillOption<ExcelChangeKind | null>[]>(
    diff === null
      ? []
      : [
          {
            value: null,
            label: i18n.count(
              d.kindAll,
              diff.counts.added_records +
                diff.counts.modified_records +
                diff.counts.removed_records,
            ),
          },
          ...(
            [
              ["modified", d.kindModified, diff.counts.modified_records, "mod"],
              ["added", d.kindAdded, diff.counts.added_records, "add"],
              ["removed", d.kindRemoved, diff.counts.removed_records, "del"],
            ] as const
          )
            .filter(([k, , n]) => n > 0 || queryState.kind === k)
            .map(([value, tpl, n, tone]) => ({ value, label: i18n.count(tpl, n), tone })),
        ],
  );
  const pageSizeOptions = $derived(
    [25, 50, 100].map((value) => ({ value, label: i18n.fmt(f.pageSizeOption, { count: value }) })),
  );

  const buildDiffHref = (overrides: Partial<ExcelDiffQueryState> = {}): string => {
    const { secondary_locale: secondaryLocale, ...rest } = { ...queryState, ...overrides };
    return buildExcelDiffUrl(filename, { ...rest, secondaryLocale });
  };
  const navigateDiff = (overrides: Partial<ExcelDiffQueryState>): void =>
    void router.get(buildDiffHref(overrides));
  const buildFileHref = (view: "records" | "json", line?: number): string =>
    buildExcelFileUrl(filename, {
      channel: queryState.channel,
      locale: queryState.locale,
      secondaryLocale: queryState.secondary_locale,
      view,
      line,
    });
  const clearAllFilters = (): void => {
    searchInput = "";
    navigateDiff({ kind: null, field: null, q: "", page: 1 });
  };
  const kindLabel = (kind: ExcelChangeKind): string =>
    kind === "added" ? f.statusAdded : kind === "removed" ? f.statusRemoved : f.statusModified;

  const splitRecordFields = (rec: ExcelDiffRecord) => {
    const fields = rec.fields ?? [];
    return {
      contextFields: fields.filter((fl): fl is UnchangedExcelField => fl.kind === "unchanged"),
      changedFields: fields.filter(
        (fl): fl is AddedExcelField | RemovedExcelField | ModifiedExcelField =>
          fl.kind !== "unchanged",
      ),
    };
  };

  function extractSecondaryPayload(fld: AnyDiffField): {
    readonly secondaryText: SecondaryText | null;
    readonly secondaryDiff: readonly DiffBlock[];
    readonly secondaryRemoved: boolean;
  } {
    const sec = fld.secondary;
    if (!sec) return { secondaryText: null, secondaryDiff: [], secondaryRemoved: false };
    const text =
      sec.kind === "modified"
        ? reconstructTextFromDiffBlocks(sec.diff, "new")
        : sec.kind === "removed"
          ? ""
          : sec.text;
    const secondaryDiff: readonly DiffBlock[] =
      sec.kind === "modified"
        ? sec.diff
        : sec.kind === "removed"
          ? [{ kind: "delete", text: sec.text }]
          : [];
    return {
      secondaryText: {
        doc_id: 0,
        text,
        rubies: [],
        version_spans: "",
        pair_first_seen: "",
        ...(sec.kind === "added" ? { change: { kind: "added" } } : {}),
      },
      secondaryDiff,
      secondaryRemoved: sec.kind === "removed",
    };
  }
</script>

{#snippet plainText(text: string, lang: string)}
  <div {lang} class="text-sm leading-relaxed break-words whitespace-pre-wrap text-foreground">
    {text}
  </div>
{/snippet}

{#snippet twoColText(
  primaryText: string,
  secLocale: Locale,
  secInfo: ReturnType<typeof extractSecondaryPayload>,
  showSecDiff: boolean,
)}
  <div class="grid gap-3 md:grid-cols-2 md:gap-0">
    <div class="flex min-w-0 flex-col gap-1 md:pr-4">
      <span lang="en" class="font-mono text-xs font-medium text-muted-foreground">
        {queryState.locale}
      </span>
      {@render plainText(primaryText, primaryLang)}
    </div>
    <div
      class="flex min-w-0 flex-col gap-1 border-t border-border-subtle pt-2 md:border-t-0 md:border-l md:pt-0 md:pl-4"
    >
      <span lang="en" class="font-mono text-xs font-medium text-muted-foreground">{secLocale}</span>
      {#if showSecDiff}
        <DiffView
          blocks={secInfo.secondaryDiff}
          text={secInfo.secondaryText?.text}
          lang={secondaryLang}
        />
      {:else if secInfo.secondaryRemoved}
        <p class="text-xs text-muted-foreground italic">
          {i18n.fmt(d.removedSecondaryNotice, { locale: secLocale })}
        </p>
      {:else if secInfo.secondaryText !== null}
        {@render plainText(secInfo.secondaryText.text, secondaryLang)}
      {:else}
        <p class="text-xs text-muted-foreground italic">
          {i18n.fmt(i18n.t.search.results.noSecondary, { locale: secLocale })}
        </p>
      {/if}
    </div>
  </div>
{/snippet}

<div class="flex flex-col gap-4">
  <div class="flex flex-wrap items-center justify-between gap-2">
    <p class="text-sm text-muted-foreground">
      {fromVersion !== null && toVersion !== null
        ? i18n.fmt(d.subtitle, { from: fromVersion, to: toVersion })
        : d.subtitleNoWindow}
    </p>
    {#if hasAnyModified}
      <DiffViewToggle value={viewMode} onchange={(next) => (viewMode = next)} />
    {/if}
  </div>

  {#if error !== null}
    <ErrorAlert message={error} />
  {/if}

  {#if diff === null}
    <EmptyState
      title={fromVersion !== null && toVersion !== null
        ? i18n.fmt(d.emptyNoChangesTitle, {
            locale: queryState.locale,
            from: fromVersion,
            to: toVersion,
          })
        : i18n.fmt(d.emptyNoChangesNoWindow, { locale: queryState.locale })}
      message={d.emptyNoChangesBody}
    >
      <div class="flex flex-wrap items-center justify-center gap-2 pt-1">
        {#if counterpartDiff !== null}
          <AppLink
            href={buildExcelDiffUrl(filename, {
              channel: queryState.channel,
              locale: counterpartLocale,
              secondaryLocale: queryState.secondary_locale !== null ? queryState.locale : null,
            })}
            prefetch
            class="inline-flex h-8 items-center gap-1.5 rounded-lg bg-primary px-3 text-xs font-medium text-primary-foreground transition-colors hover:bg-primary/90 focus-visible:outline-offset-2"
          >
            <span>
              {i18n.fmt(d.switchCounterpart, {
                locale: counterpartLocale,
                added: i18n.num(counterpartDiff.added_records),
                modified: i18n.num(counterpartDiff.modified_records),
                removed: i18n.num(counterpartDiff.removed_records),
              })}
            </span>
            <ArrowRight class="size-3.5" aria-hidden="true" />
          </AppLink>
        {/if}
        <AppLink
          href={buildFileHref("records")}
          prefetch
          class="inline-flex h-8 items-center gap-1.5 rounded-lg border border-border bg-surface-subtle px-3 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-offset-2"
        >
          <LayoutList class="size-3.5" aria-hidden="true" />
          <span>{d.browseRecordsCta}</span>
        </AppLink>
      </div>
    </EmptyState>
  {:else}
    <div class="flex flex-col gap-3 rounded-xl border border-border bg-card p-3.5">
      <div class="flex flex-col gap-2.5 lg:flex-row lg:items-center lg:justify-between">
        <FilterPillBar
          options={kindOptions}
          value={queryState.kind}
          onSelect={(kind) => navigateDiff({ kind, page: 1 })}
          ariaLabel={d.kindGroupLabel}
        />

        <search class="w-full lg:w-80">
          <form
            onsubmit={(e) => {
              e.preventDefault();
              navigateDiff({ q: searchInput.trim(), page: 1 });
            }}
            class="flex items-center gap-1.5"
          >
            <SearchInput
              bind:value={searchInput}
              ariaLabel={d.filterLabel}
              placeholder={i18n.fmt(d.filterPlaceholder, {
                locale:
                  secondaryLocale !== null
                    ? `${queryState.locale}/${secondaryLocale}`
                    : queryState.locale,
              })}
              class="min-w-0 flex-1"
            />
            <Button type="submit">
              <Search class="size-3.5" aria-hidden="true" /><span>{f.filterSubmit}</span>
            </Button>
            {#if hasActiveFilters}
              <Button
                type="button"
                variant="outline"
                size="icon"
                onclick={clearAllFilters}
                aria-label={d.clearDiffFilters}
                title={d.clearDiffFilters}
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
          <span class="font-medium text-muted-foreground">{d.fieldsLabel}</span>
          <button
            type="button"
            aria-pressed={queryState.field === null}
            onclick={() => navigateDiff({ field: null, page: 1 })}
            class={cn(
              "inline-flex h-6 items-center rounded-md border px-2 text-xs transition-colors",
              queryState.field === null
                ? "border-primary bg-accent font-semibold text-accent-foreground"
                : "border-border-subtle bg-surface-subtle text-muted-foreground hover:bg-muted hover:text-foreground",
            )}
          >
            {d.allFields}
          </button>
          {#each fieldSummaries as fs (fs.field)}
            {const isSelected = $derived(queryState.field === fs.field)}
            <button
              type="button"
              aria-pressed={isSelected}
              onclick={() => navigateDiff({ field: isSelected ? null : fs.field, page: 1 })}
              class={cn(
                "inline-flex h-6 items-center gap-1.5 rounded-md border px-2 font-mono text-xs transition-colors",
                isSelected
                  ? "border-primary bg-accent font-semibold text-accent-foreground"
                  : "border-border-subtle bg-surface-subtle text-foreground hover:bg-muted",
              )}
            >
              <span lang="en">{fs.field}</span>
              <span class="inline-flex items-center gap-1 text-[11px] tabular-nums">
                {#each [["~", fs.modified ?? 0, "text-diff-mod-foreground"], ["+", fs.added ?? 0, "text-diff-add-foreground"], ["-", fs.removed ?? 0, "text-diff-del-foreground"]] as const as [pfx, n, cls] (pfx)}
                  {#if n > 0}<span class={cls}>{pfx}{n}</span>{/if}
                {/each}
              </span>
            </button>
          {/each}
        </div>
      {/if}

      {#if records.length > 0}
        <div
          class="flex flex-wrap items-center justify-between gap-2 border-t border-border-subtle pt-2 text-xs text-muted-foreground"
        >
          <span>
            {i18n.fmt(d.resultsCount, {
              start: i18n.num(rangeStart),
              end: i18n.num(rangeEnd),
              total: i18n.num(totalRecords),
            })}
          </span>
          <SegmentedToggle
            options={pageSizeOptions}
            value={queryState.limit}
            onSelect={(limit) => navigateDiff({ limit, page: 1 })}
            ariaLabel={f.pageSizeLabel}
            size="responsive"
            mono
          />
        </div>
      {/if}
    </div>

    {#if records.length === 0}
      <EmptyState
        title={isOutOfRangePage
          ? i18n.fmt(f.pageOutOfRangeTitle, { page: i18n.num(queryState.page) })
          : d.emptyFilteredTitle}
        message={isOutOfRangePage
          ? i18n.fmt(f.pageOutOfRangeBody, { total: i18n.num(totalRecords) })
          : undefined}
        actionLabel={isOutOfRangePage ? f.backToFirstPage : d.clearDiffFilters}
        actionHref={isOutOfRangePage ? buildDiffHref({ page: 1 }) : undefined}
        onAction={isOutOfRangePage ? undefined : clearAllFilters}
      />
    {:else}
      <div class="flex flex-col gap-3">
        {#each records as rec, idx (`diff-rec-${idx}-${rec.record_id ?? "none"}-${rec.new_line ?? "none"}`)}
          {const { contextFields, changedFields } = $derived(splitRecordFields(rec))}
          <article
            class={cn(
              "flex flex-col overflow-hidden rounded-xl border border-border bg-card",
              idx >= 8 && "deferred-card",
            )}
          >
            <div
              class="flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle bg-surface-subtle px-4 py-2.5"
            >
              <div class="flex min-w-0 flex-wrap items-center gap-2">
                <StatusBadge tone={KIND_TONES[rec.change_kind]} class="py-0.5 text-xs">
                  {kindLabel(rec.change_kind)}
                </StatusBadge>
                {#if rec.record_id != null}
                  <span
                    class="inline-flex min-w-0 flex-wrap items-baseline gap-1 font-mono text-sm"
                  >
                    <span lang="en" class="shrink-0 text-xs text-muted-foreground">
                      {i18n.fmt(f.recordIdPrefix, { field: idFieldLabel })}
                    </span>
                    <span lang="en" class="font-semibold break-all text-foreground">
                      {rec.record_id}
                    </span>
                  </span>
                {:else}
                  <span class="font-mono text-sm font-semibold text-foreground">
                    {i18n.fmt(f.recordFallbackTitle, { index: i18n.num(rangeStart + idx) })}
                  </span>
                {/if}
              </div>

              {#if rec.new_line != null}
                <div class="flex flex-wrap items-center gap-1.5 text-xs">
                  <AppLink
                    href={buildFileHref("records", rec.new_line)}
                    prefetch
                    class="inline-flex h-7 items-center gap-1 rounded-md border border-border-subtle bg-card px-2 font-medium text-foreground transition-colors hover:border-primary/50 hover:text-primary"
                  >
                    <LayoutList class="size-3.5" aria-hidden="true" /><span>{d.openRecord}</span>
                  </AppLink>
                  <AppLink
                    href={buildFileHref("json", rec.new_line)}
                    prefetch
                    class="inline-flex h-7 items-center gap-1 rounded-md border border-border-subtle bg-card px-2 font-mono text-muted-foreground transition-colors hover:border-primary/50 hover:text-primary"
                  >
                    <span>
                      {i18n.fmt(f.openSingleLineInJson, { line: i18n.num(rec.new_line) })}
                    </span>
                    <ArrowUpRight class="size-3" aria-hidden="true" />
                  </AppLink>
                </div>
              {/if}
            </div>

            {#if contextFields.length > 0}
              <div
                class="flex flex-col gap-1.5 border-b border-border-subtle bg-surface-subtle/50 px-4 py-2 text-xs"
              >
                <span class="font-medium text-muted-foreground">{d.contextStripLabel}</span>
                <div class="flex flex-col gap-1">
                  {#each contextFields as ctx (`ctx-${idx}-${ctx.field}-${ctx.text_key}`)}
                    {const secInfo = $derived(extractSecondaryPayload(ctx))}
                    {const historyLabel = $derived(
                      i18n.fmt(f.jsonOpenHashHistory, { hash: ctx.text_key }),
                    )}
                    <div class="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
                      <code lang="en" class="font-mono text-[11px] text-muted-foreground">
                        {ctx.field}
                      </code>
                      <span lang={primaryLang} class="font-medium text-foreground">{ctx.text}</span>
                      {#if secondaryLocale !== null && secInfo.secondaryText !== null}
                        <span class="text-border" aria-hidden="true">|</span>
                        <span lang={secondaryLang} class="text-muted-foreground">
                          {secInfo.secondaryText.text}
                        </span>
                      {/if}
                      <button
                        type="button"
                        onclick={() => onOpenHistory(ctx.text_key)}
                        aria-label={historyLabel}
                        title={historyLabel}
                        class="font-mono text-[11px] text-muted-foreground hover:text-primary hover:underline focus-visible:rounded-sm"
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
                {const historyKey = $derived(
                  fld.kind === "modified" ? fld.new_text_key : fld.text_key,
                )}
                {const secInfo = $derived(extractSecondaryPayload(fld))}
                <div class="flex flex-col gap-2 px-4 py-3">
                  <div class="flex flex-wrap items-center justify-between gap-2">
                    <div class="flex min-w-0 flex-wrap items-center gap-1.5">
                      <code
                        lang="en"
                        class="rounded-md border border-border-subtle bg-surface-subtle px-1.5 py-0.5 font-mono text-xs font-medium break-all text-code-key"
                      >
                        {fld.field}
                      </code>
                      {#if rec.change_kind === "modified"}
                        <StatusBadge tone={KIND_TONES[fld.kind]} class="px-1.5">
                          {kindLabel(fld.kind)}
                        </StatusBadge>
                      {/if}
                      <span lang="en" class="font-mono text-xs break-all text-muted-foreground">
                        {fld.kind === "modified" && fld.old_text_key !== fld.new_text_key
                          ? `#${fld.old_text_key} → #${fld.new_text_key}`
                          : `#${historyKey}`}
                      </span>
                    </div>
                    <Button variant="outline" size="xs" onclick={() => onOpenHistory(historyKey)}>
                      <Clock class="size-3" aria-hidden="true" />
                      <span>{i18n.t.search.results.historyButton}</span>
                    </Button>
                  </div>

                  {#if fld.kind === "modified"}
                    {const latestPrimary = $derived(reconstructTextFromDiffBlocks(fld.diff, "new"))}
                    {#if viewMode === "latest"}
                      {#if secondaryLocale !== null}
                        {#if secInfo.secondaryRemoved}
                          {@render twoColText(latestPrimary, secondaryLocale, secInfo, false)}
                        {:else}
                          <BilingualText
                            primaryLocale={queryState.locale}
                            primaryText={latestPrimary}
                            primaryRubies={[]}
                            {secondaryLocale}
                            secondary={secInfo.secondaryText}
                            showLocaleHeaders
                            collapsible={false}
                          />
                        {/if}
                      {:else}
                        {@render plainText(latestPrimary, primaryLang)}
                      {/if}
                    {:else if secondaryLocale !== null}
                      <BilingualDiff
                        primaryLocale={queryState.locale}
                        primaryText={latestPrimary}
                        primaryDiff={fld.diff}
                        {secondaryLocale}
                        secondary={secInfo.secondaryText}
                        secondaryDiffOverride={secInfo.secondaryDiff}
                        showLocaleHeaders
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
                        {@render twoColText(
                          fld.text,
                          secondaryLocale,
                          secInfo,
                          secInfo.secondaryDiff.length > 0 &&
                            (viewMode === "diff" ||
                              (fld.kind === "removed" && secInfo.secondaryRemoved)),
                        )}
                      {:else}
                        {@render plainText(fld.text, primaryLang)}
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
        buildPageUrl={(page) => buildDiffHref({ page })}
      />
    {/if}
  {/if}
</div>
