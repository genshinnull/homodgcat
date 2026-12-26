<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import ArrowRight from "@lucide/svelte/icons/arrow-right";
  import ArrowUpRight from "@lucide/svelte/icons/arrow-up-right";
  import LayoutList from "@lucide/svelte/icons/layout-list";
  import Search from "@lucide/svelte/icons/search";
  import X from "@lucide/svelte/icons/x";

  import {
    diffCountRow,
    historyBtn,
    recordHeading,
  } from "@/components/excel/ExcelFileHeader.svelte";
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

  type AnyField = UnchangedExcelField | AddedExcelField | RemovedExcelField | ModifiedExcelField;
  type ChangedField = AddedExcelField | RemovedExcelField | ModifiedExcelField;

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

  let p: Props = $props();
  const qs = $derived(p.state);
  let searchInput = $derived(qs.q);
  let viewMode = $state<DiffViewMode>("diff");

  const d = $derived(i18n.t.excel.diff);
  const f = $derived(i18n.t.excel.file);
  const priLang = $derived(qs.locale === "CHS" ? "zh-Hans" : "en");
  const secLocale = $derived<Locale | null>(p.diff?.secondary_locale ?? qs.secondary_locale);
  const secLang = $derived(secLocale === "CHS" ? "zh-Hans" : "en");
  const counterpartLocale = $derived<Locale>(qs.locale === "CHS" ? "EN" : "CHS");
  const fromVersion = $derived(
    resolveExcelDiffFromVersion(qs.channel, p.diff?.from_version, p.bundle),
  );
  const toVersion = $derived(
    p.diff?.to_version ?? (qs.channel === "BETA" ? p.bundle.latest_beta : p.bundle.latest_rel),
  );
  const records = $derived(p.diff?.records ?? []);
  const fieldSummaries = $derived(p.diff?.field_summaries ?? []);
  const totalRecords = $derived(p.diff?.total_records ?? records.length);
  const idField = $derived(p.diff?.id_field ?? "id");
  const hasAnyMod = $derived(
    records.some((rec) =>
      (rec.fields ?? []).some((fl) => fl.kind === "modified" || fl.secondary?.kind === "modified"),
    ),
  );
  const hasFilters = $derived(qs.kind !== null || qs.field !== null || qs.q.trim().length > 0);
  const isOutOfRange = $derived(records.length === 0 && totalRecords > 0 && qs.page > 1);
  const rangeStart = $derived(records.length > 0 ? (qs.page - 1) * qs.limit + 1 : 0);
  const rangeEnd = $derived(records.length > 0 ? rangeStart + records.length - 1 : 0);

  const kindOptions = $derived<readonly FilterPillOption<ExcelChangeKind | null>[]>(
    p.diff === null
      ? []
      : [
          {
            value: null,
            label: i18n.count(
              d.kindAll,
              p.diff.counts.added_records +
                p.diff.counts.modified_records +
                p.diff.counts.removed_records,
            ),
          },
          ...(
            [
              ["modified", d.kindModified, p.diff.counts.modified_records, "mod"],
              ["added", d.kindAdded, p.diff.counts.added_records, "add"],
              ["removed", d.kindRemoved, p.diff.counts.removed_records, "del"],
            ] as const
          )
            .filter(([k, , n]) => n > 0 || qs.kind === k)
            .map(([value, tpl, n, tone]) => ({ value, label: i18n.count(tpl, n), tone })),
        ],
  );
  const pageSizeOptions = $derived(
    [25, 50, 100].map((value) => ({ value, label: i18n.fmt(f.pageSizeOption, { count: value }) })),
  );

  const buildDiffHref = (overrides: Partial<ExcelDiffQueryState> = {}): string => {
    const { secondary_locale: secondaryLocale, ...rest } = { ...qs, ...overrides };
    return buildExcelDiffUrl(p.filename, { ...rest, secondaryLocale });
  };
  const navigateDiff = (overrides: Partial<ExcelDiffQueryState>) =>
    void router.get(buildDiffHref(overrides));
  const buildFileHref = (view: "records" | "json", line?: number) =>
    buildExcelFileUrl(p.filename, {
      channel: qs.channel,
      locale: qs.locale,
      secondaryLocale: qs.secondary_locale,
      view,
      line,
    });
  const clearFilters = () => {
    searchInput = "";
    navigateDiff({ kind: null, field: null, q: "", page: 1 });
  };
  const kindLabel = (k: ExcelChangeKind) =>
    k === "added" ? f.statusAdded : k === "removed" ? f.statusRemoved : f.statusModified;

  function extractSecondary(fld: AnyField): {
    readonly text: SecondaryText | null;
    readonly diff: readonly DiffBlock[];
    readonly removed: boolean;
  } {
    const sec = fld.secondary;
    if (!sec) return { text: null, diff: [], removed: false };
    const text =
      sec.kind === "modified"
        ? reconstructTextFromDiffBlocks(sec.diff, "new")
        : sec.kind === "removed"
          ? ""
          : sec.text;
    const diff: readonly DiffBlock[] =
      sec.kind === "modified"
        ? sec.diff
        : sec.kind === "removed"
          ? [{ kind: "delete", text: sec.text }]
          : [];
    return {
      text: {
        doc_id: 0,
        text,
        rubies: [],
        version_spans: "",
        pair_first_seen: "",
        ...(sec.kind === "added" ? { change: { kind: "added" } } : {}),
      },
      diff,
      removed: sec.kind === "removed",
    };
  }
</script>

{#snippet twoColText(
  primaryText: string,
  secLoc: Locale,
  secInfo: ReturnType<typeof extractSecondary>,
  showSecDiff: boolean,
)}
  <div class="grid gap-3 md:grid-cols-2 md:gap-0">
    <div class="flex min-w-0 flex-col gap-1 md:pr-4">
      <span lang="en" class="ui-meta font-medium">{qs.locale}</span>
      <div lang={priLang} class="ui-prose">{primaryText}</div>
    </div>
    <div
      class="flex min-w-0 flex-col gap-1 border-t border-border-subtle pt-2 md:border-t-0 md:border-l md:pt-0 md:pl-4"
    >
      <span lang="en" class="ui-meta font-medium">{secLoc}</span>
      {#if showSecDiff}
        <DiffView blocks={secInfo.diff} text={secInfo.text?.text} lang={secLang} />
      {:else if secInfo.removed}
        <p class="text-xs text-muted-foreground italic">
          {i18n.fmt(d.removedSecondaryNotice, { locale: secLoc })}
        </p>
      {:else if secInfo.text !== null}
        <div lang={secLang} class="ui-prose">{secInfo.text.text}</div>
      {:else}
        <p class="text-xs text-muted-foreground italic">
          {i18n.fmt(i18n.t.search.results.noSecondary, { locale: secLoc })}
        </p>
      {/if}
    </div>
  </div>
{/snippet}

{#snippet changedFieldRow(rec: ExcelDiffRecord, fld: ChangedField)}
  {const historyKey = $derived(fld.kind === "modified" ? fld.new_text_key : fld.text_key)}
  {const secInfo = $derived(extractSecondary(fld))}
  <div class="flex flex-col gap-2 px-4 py-3">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div class="flex min-w-0 flex-wrap items-center gap-1.5">
        <code
          lang="en"
          class="archival-code rounded-md py-0.5 text-xs font-medium break-all text-code-key"
        >
          {fld.field}
        </code>
        {#if rec.change_kind === "modified"}
          <StatusBadge tone={KIND_TONES[fld.kind]} class="px-1.5">
            {kindLabel(fld.kind)}
          </StatusBadge>
        {/if}
        <span lang="en" class="ui-meta break-all">
          {fld.kind === "modified" && fld.old_text_key !== fld.new_text_key
            ? `#${fld.old_text_key} → #${fld.new_text_key}`
            : `#${historyKey}`}
        </span>
      </div>
      {@render historyBtn(() => p.onOpenHistory(historyKey))}
    </div>

    {#if fld.kind === "modified"}
      {const latest = $derived(reconstructTextFromDiffBlocks(fld.diff, "new"))}
      {#if viewMode === "latest"}
        {#if secLocale !== null}
          {#if secInfo.removed}
            {@render twoColText(latest, secLocale, secInfo, false)}
          {:else}
            <BilingualText
              primaryLocale={qs.locale}
              primaryText={latest}
              primaryRubies={[]}
              secondaryLocale={secLocale}
              secondary={secInfo.text}
              showLocaleHeaders
              collapsible={false}
            />
          {/if}
        {:else}
          <div lang={priLang} class="ui-prose">{latest}</div>
        {/if}
      {:else if secLocale !== null}
        <BilingualDiff
          primaryLocale={qs.locale}
          primaryText={latest}
          primaryDiff={fld.diff}
          secondaryLocale={secLocale}
          secondary={secInfo.text}
          secondaryDiffOverride={secInfo.diff}
          showLocaleHeaders
        />
      {:else}
        <DiffView blocks={fld.diff} text={latest} lang={priLang} />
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
        {#if secLocale !== null}
          {@render twoColText(
            fld.text,
            secLocale,
            secInfo,
            secInfo.diff.length > 0 &&
              (viewMode === "diff" || (fld.kind === "removed" && secInfo.removed)),
          )}
        {:else}
          <div lang={priLang} class="ui-prose">{fld.text}</div>
        {/if}
      </div>
    {/if}
  </div>
{/snippet}

{#snippet diffCard(rec: ExcelDiffRecord, idx: number)}
  {const fields = $derived(rec.fields ?? [])}
  {const contextFields = $derived(
    fields.filter((fl): fl is UnchangedExcelField => fl.kind === "unchanged"),
  )}
  {const changedFields = $derived(
    fields.filter((fl): fl is ChangedField => fl.kind !== "unchanged"),
  )}
  <article class={cn("ui-card", idx >= 8 && "deferred-card")}>
    <div class="ui-card-hdr">
      <div class="flex min-w-0 flex-wrap items-center gap-2">
        <StatusBadge tone={KIND_TONES[rec.change_kind]} class="py-0.5 text-xs">
          {kindLabel(rec.change_kind)}
        </StatusBadge>
        {@render recordHeading(rec.record_id, idField, rangeStart + idx)}
      </div>
      {#if rec.new_line != null}
        <div class="flex flex-wrap items-center gap-1.5">
          <AppLink
            href={buildFileHref("records", rec.new_line)}
            prefetch
            class="archival-action border-border-subtle"
          >
            <LayoutList class="size-3.5" aria-hidden="true" /><span>{d.openRecord}</span>
          </AppLink>
          <AppLink
            href={buildFileHref("json", rec.new_line)}
            prefetch
            class="archival-action border-border-subtle font-mono font-normal text-muted-foreground"
          >
            <span>{i18n.fmt(f.openSingleLineInJson, { line: i18n.num(rec.new_line) })}</span>
            <ArrowUpRight class="size-3" aria-hidden="true" />
          </AppLink>
        </div>
      {/if}
    </div>

    {#if contextFields.length > 0}
      <div
        class="flex flex-col gap-1.5 border-b border-border-subtle bg-surface-subtle/50 px-4 py-2 text-xs"
      >
        <span class="ui-kicker">{d.contextStripLabel}</span>
        <div class="flex flex-col gap-1">
          {#each contextFields as ctx (`ctx-${idx}-${ctx.field}-${ctx.text_key}`)}
            {const secInfo = $derived(extractSecondary(ctx))}
            {const label = $derived(i18n.fmt(f.jsonOpenHashHistory, { hash: ctx.text_key }))}
            <div class="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
              <code lang="en" class="ui-meta-xs">{ctx.field}</code>
              <span lang={priLang} class="font-medium text-foreground">{ctx.text}</span>
              {#if secLocale !== null && secInfo.text !== null}
                <span class="text-border" aria-hidden="true">|</span>
                <span lang={secLang} class="text-muted-foreground">{secInfo.text.text}</span>
              {/if}
              <button
                type="button"
                onclick={() => p.onOpenHistory(ctx.text_key)}
                aria-label={label}
                title={label}
                class="ui-link ui-meta-xs"
              >
                <span lang="en">#{ctx.text_key}</span>
              </button>
            </div>
          {/each}
        </div>
      </div>
    {/if}

    <div class="flex flex-col divide-y divide-border-subtle">
      {#each changedFields as fld, fIdx (`ch-${idx}-${fIdx}-${fld.field}`)}{@render changedFieldRow(
          rec,
          fld,
        )}{/each}
    </div>
  </article>
{/snippet}

<div class="flex flex-col gap-4">
  <div class="flex flex-wrap items-center justify-between gap-2">
    <p class="text-sm text-muted-foreground">
      {fromVersion !== null && toVersion !== null
        ? i18n.fmt(d.subtitle, { from: fromVersion, to: toVersion })
        : d.subtitleNoWindow}
    </p>
    {#if hasAnyMod}<DiffViewToggle value={viewMode} onchange={(next) => (viewMode = next)} />{/if}
  </div>

  {#if p.error !== null}<ErrorAlert message={p.error} />{/if}

  {#if p.diff === null}
    <EmptyState
      title={fromVersion !== null && toVersion !== null
        ? i18n.fmt(d.emptyNoChangesTitle, { locale: qs.locale, from: fromVersion, to: toVersion })
        : i18n.fmt(d.emptyNoChangesNoWindow, { locale: qs.locale })}
      message={d.emptyNoChangesBody}
    >
      <div class="flex flex-wrap items-center justify-center gap-2 pt-1">
        {#if p.counterpartDiff !== null}
          <AppLink
            href={buildExcelDiffUrl(p.filename, {
              channel: qs.channel,
              locale: counterpartLocale,
              secondaryLocale: qs.secondary_locale !== null ? qs.locale : null,
            })}
            prefetch
            data-variant="primary"
            class="ui-btn px-3"
          >
            <span>
              {i18n.fmt(d.switchCounterpart, {
                locale: counterpartLocale,
                added: i18n.num(p.counterpartDiff.added_records),
                modified: i18n.num(p.counterpartDiff.modified_records),
                removed: i18n.num(p.counterpartDiff.removed_records),
              })}
            </span>
            <ArrowRight class="size-3.5" aria-hidden="true" />
          </AppLink>
        {/if}
        <AppLink
          href={buildFileHref("records")}
          prefetch
          data-variant="subtle"
          class="ui-btn border-border px-3"
        >
          <LayoutList class="size-3.5" aria-hidden="true" /><span>{d.browseRecordsCta}</span>
        </AppLink>
      </div>
    </EmptyState>
  {:else}
    <div class="ui-panel">
      <div class="flex flex-col gap-2.5 lg:flex-row lg:items-center lg:justify-between">
        <FilterPillBar
          options={kindOptions}
          value={qs.kind}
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
                locale: secLocale !== null ? `${qs.locale}/${secLocale}` : qs.locale,
              })}
              class="min-w-0 flex-1"
            />
            <button type="submit" data-variant="primary" class="ui-btn">
              <Search class="size-3.5" aria-hidden="true" /><span>{f.filterSubmit}</span>
            </button>
            {#if hasFilters}
              <button
                type="button"
                onclick={clearFilters}
                aria-label={d.clearDiffFilters}
                title={d.clearDiffFilters}
                data-variant="outline"
                class="ui-icon-btn size-8 rounded-lg"
              >
                <X class="size-3.5" aria-hidden="true" />
              </button>
            {/if}
          </form>
        </search>
      </div>

      {#if fieldSummaries.length > 0}
        <div
          class="flex flex-wrap items-center gap-1.5 border-t border-border-subtle pt-2.5 text-xs"
        >
          <span class="ui-kicker">{d.fieldsLabel}</span>
          <button
            type="button"
            aria-pressed={qs.field === null}
            data-active={qs.field === null ? "accent" : undefined}
            onclick={() => navigateDiff({ field: null, page: 1 })}
            class="ui-toggle-chip h-6 border-border-subtle bg-surface-subtle px-2 text-muted-foreground hover:text-foreground"
          >
            {d.allFields}
          </button>
          {#each fieldSummaries as fs (fs.field)}
            {const selected = $derived(qs.field === fs.field)}
            <button
              type="button"
              aria-pressed={selected}
              data-active={selected ? "accent" : undefined}
              onclick={() => navigateDiff({ field: selected ? null : fs.field, page: 1 })}
              class="ui-toggle-chip h-6 border-border-subtle bg-surface-subtle px-2 font-mono"
            >
              <span lang="en">{fs.field}</span>
              {@render diffCountRow(
                [
                  ["~", fs.modified ?? 0, "text-diff-mod-foreground"],
                  ["+", fs.added ?? 0, "text-diff-add-foreground"],
                  ["-", fs.removed ?? 0, "text-diff-del-foreground"],
                ],
                "text-[11px]",
                false,
              )}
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
            value={qs.limit}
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
        title={isOutOfRange
          ? i18n.fmt(f.pageOutOfRangeTitle, { page: i18n.num(qs.page) })
          : d.emptyFilteredTitle}
        message={isOutOfRange
          ? i18n.fmt(f.pageOutOfRangeBody, { total: i18n.num(totalRecords) })
          : undefined}
        actionLabel={isOutOfRange ? f.backToFirstPage : d.clearDiffFilters}
        actionHref={isOutOfRange ? buildDiffHref({ page: 1 }) : undefined}
        onAction={isOutOfRange ? undefined : clearFilters}
      />
    {:else}
      <div class="flex flex-col gap-3">
        {#each records as rec, idx (`diff-rec-${idx}-${rec.record_id ?? "none"}-${rec.new_line ?? "none"}`)}
          {@render diffCard(rec, idx)}
        {/each}
      </div>
    {/if}

    {#if totalRecords > qs.limit}
      <PaginationBar
        page={qs.page}
        total={totalRecords}
        limit={qs.limit}
        buildPageUrl={(page) => buildDiffHref({ page })}
      />
    {/if}
  {/if}
</div>
