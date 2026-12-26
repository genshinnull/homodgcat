<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import ArrowUpRight from "@lucide/svelte/icons/arrow-up-right";
  import Braces from "@lucide/svelte/icons/braces";
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import Search from "@lucide/svelte/icons/search";
  import X from "@lucide/svelte/icons/x";
  import { onDestroy } from "svelte";
  import type { Attachment } from "svelte/attachments";

  import { historyBtn, jumpBar, recordHeading } from "@/components/excel/ExcelFileHeader.svelte";
  import BilingualText from "@/components/search/BilingualText.svelte";
  import PaginationBar from "@/components/search/PaginationBar.svelte";
  import {
    AppLink,
    CopyButton,
    EmptyState,
    ErrorAlert,
    SearchInput,
    SegmentedToggle,
    StatusBadge,
  } from "@/components/shared";
  import type {
    ExcelFileQueryState,
    ExcelRecordTextField,
    ExcelRecordView,
    ExcelRecordsResponse,
    SecondaryText,
  } from "@/generated/types";
  import { valueColorClass } from "@/lib/excel-format.ts";
  import { parseCanonicalJsonLine } from "@/lib/excel-json.ts";
  import { buildExcelFileUrl, parseJumpInput } from "@/lib/excel-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import { ClipboardCopy } from "@/lib/ui.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    filename: string;
    state: ExcelFileQueryState;
    data: ExcelRecordsResponse;
    error: string | null;
    onOpenHistory: (textKey: string) => void;
  }

  let { filename, state: qs, data, error, onOpenHistory }: Props = $props();
  const clipboard = new ClipboardCopy();
  onDestroy(clipboard.dispose);

  const f = $derived(i18n.t.excel.file);
  const r = $derived(i18n.t.search.results);
  let filterInput = $derived(qs.q);
  let jumpInput = $derived(
    qs.record !== null ? `#${qs.record}` : qs.line !== null ? `L${qs.line}` : "",
  );
  let expandedRaw = $derived.by<Record<string, boolean>>(
    () => (void filename, void data.page, void data.query, {}),
  );

  const priLang = $derived(data.locale === "CHS" ? "zh-Hans" : "en");
  const secLocale = $derived(data.secondary_locale ?? null);
  const records = $derived(data.records ?? []);
  const idField = $derived(data.id_field ?? "id");
  const curPage = $derived(data.page ?? qs.page);
  const curLimit = $derived(data.limit ?? qs.limit);
  const isFiltered = $derived((data.query ?? "").trim().length > 0);
  const isOutOfRange = $derived(records.length === 0 && data.matched_total > 0 && curPage > 1);
  const isTextlessJump = $derived(
    !isFiltered &&
      data.highlight_record_index != null &&
      data.matched_total === 1 &&
      records.length === 1 &&
      !(records[0]?.text_fields?.length ?? 0),
  );
  const targetRecIdx = $derived(
    data.highlight_record_index != null
      ? records.findIndex((rec) => rec.record_index === data.highlight_record_index)
      : -1,
  );
  const summaryText = $derived.by(() => {
    const start = records.length > 0 ? (curPage - 1) * curLimit + 1 : 0;
    const range = {
      start: i18n.num(start),
      end: i18n.num(records.length > 0 ? start + records.length - 1 : 0),
    };
    const matched = i18n.num(data.matched_total);
    if (isFiltered) {
      return data.matched_capped
        ? i18n.fmt(f.matchedCappedSummary, { matched })
        : i18n.fmt(f.matchedSummary, { ...range, matched });
    }
    if (records.length === 0) return "";
    return !isTextlessJump && data.matched_total < data.total_records
      ? i18n.fmt(f.resultsSummaryLocalized, {
          ...range,
          localized: matched,
          total: i18n.num(data.total_records),
        })
      : i18n.fmt(f.resultsSummary, { ...range, total: matched });
  });
  const pageSizeOptions = $derived(
    [25, 50].map((value) => ({ value, label: i18n.fmt(f.pageSizeOption, { count: value }) })),
  );

  const buildUrl = (overrides: Parameters<typeof buildExcelFileUrl>[1] = {}): string =>
    buildExcelFileUrl(filename, {
      channel: qs.channel,
      locale: qs.locale,
      secondaryLocale: qs.secondary_locale,
      view: "records",
      limit: qs.limit,
      ...overrides,
    });
  const buildPageUrl = (page: number) => buildUrl({ q: qs.q, page });
  const buildJsonHref = (line: number) => buildUrl({ view: "json", line, limit: undefined });
  const toSecondaryText = (fld: ExcelRecordTextField): SecondaryText | null =>
    fld.secondary_text == null
      ? null
      : {
          doc_id: fld.secondary_doc_id ?? 0,
          text: fld.secondary_text,
          rubies: [],
          version_spans: "",
          pair_first_seen: "",
        };
  const clearFilter = () => {
    filterInput = "";
    router.get(buildUrl());
  };

  function submitJump(e: SubmitEvent): void {
    e.preventDefault();
    const target = parseJumpInput(jumpInput, { defaultBare: "record" });
    if (target === null) return;
    router.get(
      buildUrl({
        line: target.kind === "line" ? target.line : null,
        record: target.kind === "record" ? target.recordId : null,
      }),
    );
  }

  const scrollTarget: Attachment<HTMLElement> = (node) => {
    void data.highlight_line;
    void data.highlight_record_index;
    if (typeof window === "undefined") return;
    let f2 = 0;
    const f1 = window.requestAnimationFrame(() => {
      f2 = window.requestAnimationFrame(() =>
        node.scrollIntoView({ block: "center", behavior: "auto" }),
      );
    });
    return () => {
      window.cancelAnimationFrame(f1);
      window.cancelAnimationFrame(f2);
    };
  };
</script>

{#snippet textOrUnresolved(text: string | null | undefined, lang: string, locale: string)}
  {#if text != null}
    <div {lang} class="ui-prose">{text}</div>
  {:else}
    <p class="text-xs text-muted-foreground italic">{i18n.fmt(f.unresolvedHash, { locale })}</p>
  {/if}
{/snippet}

{#snippet fieldRow(rec: ExcelRecordView, fld: ExcelRecordTextField)}
  {const isTarget = $derived(data.highlight_line === fld.line)}
  {const scope = $derived(`${rec.record_index}:${fld.line}:${fld.text_key}`)}
  <div
    {@attach isTarget ? scrollTarget : undefined}
    class={cn(
      "flex flex-col gap-2 px-4 py-3",
      isTarget && "border-l-2 border-l-primary bg-excel-highlight/55",
    )}
  >
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div class="flex min-w-0 flex-wrap items-center gap-1.5">
        <code lang="en" class="archival-code rounded-md py-0.5 text-xs font-medium text-code-key">
          {fld.field}
        </code>
        <button
          type="button"
          onclick={() => onOpenHistory(fld.text_key)}
          title={i18n.fmt(f.jsonOpenHashHistory, { hash: fld.text_key })}
          class="archival-code rounded-md bg-card py-0.5 text-xs transition-colors hover:border-primary/50 hover:text-primary"
        >
          <span lang="en">#{fld.text_key}</span>
        </button>
        <CopyButton
          copied={clipboard.isCopied(`hash:${scope}`)}
          onclick={() => void clipboard.copy(`hash:${scope}`, fld.text_key, 1600)}
          label={r.copyKey}
          copiedLabel={r.copiedKey}
          variant="ghost"
          class="rounded-sm"
        />
        <AppLink
          href={buildJsonHref(fld.line)}
          prefetch
          aria-label={`L${fld.line} — ${f.tabJson}`}
          title={`L${fld.line} — ${f.tabJson}`}
          class="ui-link ui-meta"
        >
          L{fld.line}
        </AppLink>
      </div>

      <div class="flex shrink-0 items-center gap-1.5">
        {#if secLocale === null && fld.text != null}
          <CopyButton
            copied={clipboard.isCopied(`txt:${scope}`)}
            onclick={() => void clipboard.copy(`txt:${scope}`, fld.text ?? "", 1600)}
            label={i18n.fmt(r.copyLocaleText, { locale: data.locale })}
            copiedLabel={r.copiedText}
            variant="ghost"
            class="rounded-sm"
          />
        {/if}
        {@render historyBtn(() => onOpenHistory(fld.text_key))}
      </div>
    </div>

    {#if secLocale !== null && fld.text != null}
      <BilingualText
        primaryLocale={data.locale}
        primaryText={fld.text}
        primaryRubies={[]}
        secondaryLocale={secLocale}
        secondary={toSecondaryText(fld)}
        showLocaleHeaders
        collapsible
        copiedSlot={clipboard.isCopied(`txt:${scope}:primary`)
          ? "primary"
          : clipboard.isCopied(`txt:${scope}:secondary`)
            ? "secondary"
            : null}
        onCopyText={(slot, txt) => void clipboard.copy(`txt:${scope}:${slot}`, txt, 1600)}
      />
    {:else if secLocale !== null}
      <div class="grid gap-3 md:grid-cols-2">
        {#each [[data.locale, priLang, null, false], [secLocale, secLocale === "CHS" ? "zh-Hans" : "en", fld.secondary_text, true]] as const as [loc, lang, txt, isSec] (loc)}
          <div
            class={cn(
              "flex min-w-0 flex-col gap-1",
              isSec && "md:border-l md:border-border-subtle md:pl-4",
            )}
          >
            <span lang="en" class="ui-meta font-medium">{loc}</span>
            {@render textOrUnresolved(txt, lang, loc)}
          </div>
        {/each}
      </div>
    {:else}
      {@render textOrUnresolved(fld.text, priLang, data.locale)}
    {/if}
  </div>
{/snippet}

{#snippet rawJsonPanel(rec: ExcelRecordView)}
  {const rawKey = $derived(`raw-${rec.record_index}-${rec.start_line}`)}
  {const isOpen = $derived(Boolean(expandedRaw[rawKey]))}
  {const copyKey = $derived(`raw-json:${rec.record_index}`)}
  <details
    open={isOpen}
    ontoggle={(e) => {
      const open = e.currentTarget.open;
      if (Boolean(expandedRaw[rawKey]) !== open) expandedRaw = { ...expandedRaw, [rawKey]: open };
    }}
    class="details-disclosure border-t border-border-subtle bg-surface-subtle/60"
  >
    <summary
      class="flex cursor-pointer items-center justify-between gap-2 px-4 py-2 text-xs font-medium text-muted-foreground transition-colors hover:bg-muted/60 hover:text-foreground focus-visible:-outline-offset-2"
    >
      <span class="inline-flex items-center gap-1.5">
        <ChevronRight class="details-disclosure-chevron size-3.5 shrink-0" aria-hidden="true" />
        <Braces class="size-3.5 shrink-0" aria-hidden="true" />
        <span>
          {(rec.other_field_count ?? 0) > 0
            ? i18n.count(f.rawJsonToggle, rec.other_field_count ?? 0)
            : f.rawJsonTogglePlain}
        </span>
      </span>
    </summary>
    {#if isOpen}
      {const rawLines = $derived((rec.raw_json ?? "").split("\n"))}
      <div class="relative border-t border-border-subtle bg-card">
        <div
          class="flex justify-end border-b border-border-subtle bg-surface-subtle/50 px-3 py-1.5"
        >
          <CopyButton
            copied={clipboard.isCopied(copyKey)}
            onclick={() => void clipboard.copy(copyKey, rec.raw_json ?? "", 1600)}
            label={f.copyJson}
            copiedLabel={f.copiedJson}
            displayText={f.copyJson}
            copiedDisplayText={f.copiedJson}
            size="xs"
            class="px-2 text-xs font-medium"
          />
        </div>
        <div class="overflow-x-auto px-3 py-2.5">
          <pre
            lang="en"
            class="font-mono text-xs leading-relaxed">{#each rawLines as rawLine, off (`raw-${rec.record_index}-${off}`)}{const p =
                $derived(parseCanonicalJsonLine(rawLine))}<span class="block"
                ><span
                  class="mr-3 inline-block w-14 text-right text-muted-foreground/60 tabular-nums select-none"
                  >{rec.start_line + off}</span
                ><span>{p.indent}</span>{#if p.keyToken !== null}<span class="text-code-key"
                    >{p.keyToken}</span
                  ><span class="text-muted-foreground">{p.colon}</span>{/if}<span
                  class={valueColorClass(p.valueKind)}>{p.valueToken}</span
                ><span class="text-muted-foreground">{p.trailingComma}</span></span
              >{/each}</pre>
        </div>
      </div>
    {/if}
  </details>
{/snippet}

{#snippet recordCard(rec: ExcelRecordView, idx: number)}
  {const isTarget = $derived(data.highlight_record_index === rec.record_index)}
  {const fields = $derived(rec.text_fields ?? [])}
  {const hasTargetField = $derived(
    isTarget && fields.some((fld) => data.highlight_line === fld.line),
  )}
  <article
    {@attach isTarget && !hasTargetField ? scrollTarget : undefined}
    class={cn(
      "ui-card",
      isTarget && "border-primary ring-2 ring-ring/35",
      idx >= 8 && (targetRecIdx < 0 || idx > targetRecIdx) && "deferred-card",
    )}
  >
    <div class={cn("ui-card-hdr", isTarget && "bg-excel-highlight")}>
      <div class="flex flex-wrap items-center gap-2">
        {@render recordHeading(rec.record_id, idField, rec.record_index, true)}
        {#if rec.change_kind === "added" || rec.change_kind === "modified"}
          <StatusBadge tone={rec.change_kind === "added" ? "add" : "mod"} class="py-0.5 text-xs">
            {rec.change_kind === "added" ? f.statusAdded : f.statusModified}
          </StatusBadge>
        {/if}
      </div>

      <div class="flex flex-wrap items-center gap-1.5">
        {#if isFiltered}
          <AppLink
            href={buildUrl({ line: rec.start_line })}
            prefetch
            class="archival-action border-border-subtle font-mono font-normal text-muted-foreground"
          >
            {i18n.fmt(f.inFullTableLink, { line: i18n.num(rec.start_line) })}
          </AppLink>
        {/if}
        <AppLink
          href={buildJsonHref(rec.start_line)}
          prefetch
          class="archival-action border-border-subtle font-mono font-normal text-muted-foreground"
        >
          <span>
            {i18n.fmt(f.openLineInJson, {
              start: i18n.num(rec.start_line),
              end: i18n.num(rec.end_line),
            })}
          </span>
          <ArrowUpRight class="size-3" aria-hidden="true" />
        </AppLink>
      </div>
    </div>

    <div class="flex flex-col divide-y divide-border-subtle">
      {#if fields.length === 0}
        <p class="px-4 py-3 text-xs text-muted-foreground italic">{f.noLocalizedFields}</p>
      {:else}
        {#each fields as fld (`fld-${rec.record_index}-${fld.line}-${fld.text_key}`)}{@render fieldRow(
            rec,
            fld,
          )}{/each}
      {/if}
    </div>
    {@render rawJsonPanel(rec)}
  </article>
{/snippet}

<div class="flex flex-col gap-4">
  <div class="ui-panel">
    <div class="flex flex-col gap-2.5 lg:flex-row lg:items-center">
      <search class="min-w-0 flex-1">
        <form
          onsubmit={(e) => {
            e.preventDefault();
            router.get(buildUrl({ q: filterInput.trim(), page: 1 }));
          }}
          class="flex flex-col gap-2 sm:flex-row sm:items-center"
        >
          <SearchInput
            bind:value={filterInput}
            ariaLabel={f.filterLabel}
            placeholder={i18n.fmt(f.filterPlaceholderText, {
              locale: secLocale !== null ? `${data.locale}/${secLocale}` : data.locale,
            })}
            class="min-w-0 flex-1"
          />
          <div class="flex shrink-0 items-center gap-1.5">
            <button type="submit" data-variant="primary" class="ui-btn">
              <Search class="size-3.5" aria-hidden="true" /><span>{f.filterSubmit}</span>
            </button>
            {#if isFiltered}
              <button type="button" onclick={clearFilter} class="ui-btn">
                <X class="size-3.5" aria-hidden="true" /><span>{f.filterClear}</span>
              </button>
            {/if}
          </div>
        </form>
      </search>
      <div class="hidden h-6 w-px shrink-0 bg-border lg:block" aria-hidden="true"></div>
      {@render jumpBar(jumpInput, f.jumpPlaceholderRecords, (v) => (jumpInput = v), submitJump)}
    </div>

    <div
      class="flex flex-wrap items-center justify-between gap-2 border-t border-border-subtle pt-2.5 text-xs"
    >
      <div class="flex flex-wrap items-center gap-2 text-muted-foreground">
        {#if summaryText}<span class={isFiltered ? "font-medium text-foreground" : undefined}>
            {summaryText}
          </span>{/if}
        {#if data.highlight_record_index != null && data.highlight_line != null}
          <StatusBadge
            tone="primary"
            mono
            class="border-primary/35 bg-accent py-0.5 text-xs text-accent-foreground"
          >
            {i18n.fmt(f.jumpedToRecord, {
              index: i18n.num(data.highlight_record_index),
              line: i18n.num(data.highlight_line),
            })}
          </StatusBadge>
        {/if}
      </div>
      <SegmentedToggle
        options={pageSizeOptions}
        value={qs.limit}
        onSelect={(limit) =>
          router.get(buildUrl({ q: qs.q, line: qs.line, record: qs.record, page: 1, limit }))}
        ariaLabel={f.pageSizeLabel}
        size="responsive"
        mono
      />
    </div>
  </div>

  {#if error !== null}<ErrorAlert message={error} />{/if}

  {#if records.length === 0}
    <EmptyState
      title={isOutOfRange
        ? i18n.fmt(f.pageOutOfRangeTitle, { page: i18n.num(curPage) })
        : f.emptyRecordsTitle}
      message={isOutOfRange
        ? i18n.fmt(f.pageOutOfRangeBody, { total: i18n.num(data.matched_total) })
        : isFiltered
          ? f.emptyRecordsBody
          : data.total_records > 0
            ? f.emptyLocalizedTableBody
            : f.emptyTableBody}
      actionLabel={isOutOfRange ? f.backToFirstPage : isFiltered ? f.filterClear : undefined}
      actionHref={isOutOfRange ? buildPageUrl(1) : undefined}
      onAction={!isOutOfRange && isFiltered ? clearFilter : undefined}
    />
  {:else}
    <div class="flex flex-col gap-3">
      {#each records as rec, idx (`rec-${filename}-${rec.record_index}-${rec.start_line}`)}
        {@render recordCard(rec, idx)}
      {/each}
    </div>
  {/if}

  {#if data.matched_total > curLimit}
    <PaginationBar page={curPage} total={data.matched_total} limit={curLimit} {buildPageUrl} />
  {/if}
</div>
