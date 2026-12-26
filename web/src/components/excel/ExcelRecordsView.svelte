<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import ArrowUpRight from "@lucide/svelte/icons/arrow-up-right";
  import Braces from "@lucide/svelte/icons/braces";
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import Clock from "@lucide/svelte/icons/clock";
  import Crosshair from "@lucide/svelte/icons/crosshair";
  import Search from "@lucide/svelte/icons/search";
  import X from "@lucide/svelte/icons/x";
  import { onDestroy } from "svelte";
  import type { Attachment } from "svelte/attachments";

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
  import { Button } from "@/components/ui/button";
  import type {
    ExcelFileQueryState,
    ExcelRecordTextField,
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

  let { filename, state: queryState, data, error, onOpenHistory }: Props = $props();

  const clipboard = new ClipboardCopy();
  onDestroy(clipboard.dispose);

  const f = $derived(i18n.t.excel.file);
  const r = $derived(i18n.t.search.results);
  let filterInput = $derived(queryState.q);
  let jumpInput = $derived(
    queryState.record !== null
      ? `#${queryState.record}`
      : queryState.line !== null
        ? `L${queryState.line}`
        : "",
  );
  let expandedRawJson = $derived.by<Record<string, boolean>>(
    () => (void filename, void data.page, void data.query, {}),
  );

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
      data.highlight_record_index != null &&
      data.matched_total === 1 &&
      records.length === 1 &&
      (records[0]?.text_fields?.length ?? 0) === 0,
  );
  const targetRecordIdx = $derived(
    data.highlight_record_index != null
      ? records.findIndex((rec) => rec.record_index === data.highlight_record_index)
      : -1,
  );
  const summaryText = $derived.by(() => {
    const start = records.length > 0 ? (currentPage - 1) * currentLimit + 1 : 0;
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
    return !isSingleTextlessJump && data.matched_total < data.total_records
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
      channel: queryState.channel,
      locale: queryState.locale,
      secondaryLocale: queryState.secondary_locale,
      view: "records",
      limit: queryState.limit,
      ...overrides,
    });
  const buildPageUrl = (page: number): string => buildUrl({ q: queryState.q, page });
  const buildJsonLineHref = (line: number): string =>
    buildUrl({ view: "json", line, limit: undefined });

  const toSecondaryText = (field: ExcelRecordTextField): SecondaryText | null =>
    field.secondary_text == null
      ? null
      : {
          doc_id: field.secondary_doc_id ?? 0,
          text: field.secondary_text,
          rubies: [],
          version_spans: "",
          pair_first_seen: "",
        };

  function handleClearFilter(): void {
    filterInput = "";
    router.get(buildUrl());
  }

  function submitJump(event: SubmitEvent): void {
    event.preventDefault();
    const target = parseJumpInput(jumpInput, { defaultBare: "record" });
    if (target === null) return;
    router.get(
      buildUrl({
        line: target.kind === "line" ? target.line : null,
        record: target.kind === "record" ? target.recordId : null,
      }),
    );
  }

  const scrollTargetIntoView: Attachment<HTMLElement> = (node) => {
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
    <div {lang} class="text-sm leading-relaxed break-words whitespace-pre-wrap text-foreground">
      {text}
    </div>
  {:else}
    <p class="text-xs text-muted-foreground italic">{i18n.fmt(f.unresolvedHash, { locale })}</p>
  {/if}
{/snippet}

<div class="flex flex-col gap-4">
  <div class="flex flex-col gap-3 rounded-xl border border-border bg-card p-3.5">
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
              locale: secondaryLocale !== null ? `${data.locale}/${secondaryLocale}` : data.locale,
            })}
            class="min-w-0 flex-1"
          />
          <div class="flex shrink-0 items-center gap-1.5">
            <Button type="submit">
              <Search class="size-3.5" aria-hidden="true" /><span>{f.filterSubmit}</span>
            </Button>
            {#if isFiltered}
              <Button type="button" variant="outline" onclick={handleClearFilter}>
                <X class="size-3.5" aria-hidden="true" /><span>{f.filterClear}</span>
              </Button>
            {/if}
          </div>
        </form>
      </search>

      <div class="hidden h-6 w-px shrink-0 bg-border lg:block" aria-hidden="true"></div>

      <form onsubmit={submitJump} class="flex shrink-0 items-center gap-1.5">
        <input
          type="text"
          bind:value={jumpInput}
          aria-label={f.jumpLabel}
          placeholder={f.jumpPlaceholderRecords}
          class="h-8 w-40 min-w-0 rounded-lg border border-input bg-transparent px-2.5 py-1 text-base transition-colors outline-none placeholder:text-xs placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 md:text-sm md:placeholder:text-sm dark:bg-input/30"
        />
        <Button type="submit" variant="outline">
          <Crosshair class="size-3.5" aria-hidden="true" /><span>{f.jumpSubmit}</span>
        </Button>
      </form>
    </div>

    <div
      class="flex flex-wrap items-center justify-between gap-2 border-t border-border-subtle pt-2.5 text-xs"
    >
      <div class="flex flex-wrap items-center gap-2 text-muted-foreground">
        {#if summaryText}
          <span class={isFiltered ? "font-medium text-foreground" : undefined}>{summaryText}</span>
        {/if}
        {#if data.highlight_record_index != null && data.highlight_line != null}
          <span
            class="inline-flex items-center gap-1 rounded-full border border-primary/35 bg-accent px-2 py-0.5 font-mono text-accent-foreground"
          >
            {i18n.fmt(f.jumpedToRecord, {
              index: i18n.num(data.highlight_record_index),
              line: i18n.num(data.highlight_line),
            })}
          </span>
        {/if}
      </div>

      <SegmentedToggle
        options={pageSizeOptions}
        value={queryState.limit}
        onSelect={(limit) =>
          router.get(
            buildUrl({
              q: queryState.q,
              line: queryState.line,
              record: queryState.record,
              page: 1,
              limit,
            }),
          )}
        ariaLabel={f.pageSizeLabel}
        size="responsive"
        mono
      />
    </div>
  </div>

  {#if error !== null}
    <ErrorAlert message={error} />
  {/if}

  {#if records.length === 0}
    <EmptyState
      title={isOutOfRangePage
        ? i18n.fmt(f.pageOutOfRangeTitle, { page: i18n.num(currentPage) })
        : f.emptyRecordsTitle}
      message={isOutOfRangePage
        ? i18n.fmt(f.pageOutOfRangeBody, { total: i18n.num(data.matched_total) })
        : isFiltered
          ? f.emptyRecordsBody
          : data.total_records > 0
            ? f.emptyLocalizedTableBody
            : f.emptyTableBody}
      actionLabel={isOutOfRangePage ? f.backToFirstPage : isFiltered ? f.filterClear : undefined}
      actionHref={isOutOfRangePage ? buildPageUrl(1) : undefined}
      onAction={!isOutOfRangePage && isFiltered ? handleClearFilter : undefined}
    />
  {:else}
    <div class="flex flex-col gap-3">
      {#each records as rec, idx (`rec-${filename}-${rec.record_index}-${rec.start_line}`)}
        {const isTargetRecord = $derived(data.highlight_record_index === rec.record_index)}
        {const textFields = $derived(rec.text_fields ?? [])}
        {const hasTargetField = $derived(
          isTargetRecord && textFields.some((fld) => data.highlight_line === fld.line),
        )}
        {const rawKey = $derived(`raw-${rec.record_index}-${rec.start_line}`)}
        {const isRawOpen = $derived(Boolean(expandedRawJson[rawKey]))}
        {const jsonCopyKey = $derived(`raw-json:${rec.record_index}`)}
        <article
          {@attach isTargetRecord && !hasTargetField ? scrollTargetIntoView : undefined}
          class={cn(
            "flex flex-col overflow-hidden rounded-xl border bg-card",
            isTargetRecord ? "border-primary ring-2 ring-ring/35" : "border-border",
            idx >= 8 && (targetRecordIdx < 0 || idx > targetRecordIdx) && "deferred-card",
          )}
        >
          <div
            class={cn(
              "flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle px-4 py-2.5",
              isTargetRecord ? "bg-excel-highlight" : "bg-surface-subtle",
            )}
          >
            <div class="flex flex-wrap items-center gap-2">
              {#if rec.record_id != null}
                <span class="inline-flex items-baseline gap-1 font-mono text-sm">
                  <span lang="en" class="text-xs text-muted-foreground">
                    {i18n.fmt(f.recordIdPrefix, { field: idFieldLabel })}
                  </span>
                  <span lang="en" class="font-semibold text-foreground">{rec.record_id}</span>
                </span>
                <span lang="en" class="font-mono text-xs text-muted-foreground">
                  #{i18n.num(rec.record_index)}
                </span>
              {:else}
                <span class="font-mono text-sm font-semibold text-foreground">
                  {i18n.fmt(f.recordFallbackTitle, { index: i18n.num(rec.record_index) })}
                </span>
              {/if}

              {#if rec.change_kind === "added" || rec.change_kind === "modified"}
                <StatusBadge
                  tone={rec.change_kind === "added" ? "add" : "mod"}
                  class="py-0.5 text-xs"
                >
                  {rec.change_kind === "added" ? f.statusAdded : f.statusModified}
                </StatusBadge>
              {/if}
            </div>

            <div class="flex flex-wrap items-center gap-1.5 text-xs">
              {#if isFiltered}
                <AppLink
                  href={buildUrl({ line: rec.start_line })}
                  prefetch
                  class="inline-flex h-7 items-center gap-1 rounded-md border border-border-subtle bg-card px-2 font-mono text-muted-foreground transition-colors hover:border-primary/50 hover:text-primary"
                >
                  {i18n.fmt(f.inFullTableLink, { line: i18n.num(rec.start_line) })}
                </AppLink>
              {/if}
              <AppLink
                href={buildJsonLineHref(rec.start_line)}
                prefetch
                class="inline-flex h-7 items-center gap-1 rounded-md border border-border-subtle bg-card px-2 font-mono text-muted-foreground transition-colors hover:border-primary/50 hover:text-primary"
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
            {#if textFields.length === 0}
              <p class="px-4 py-3 text-xs text-muted-foreground italic">{f.noLocalizedFields}</p>
            {:else}
              {#each textFields as fld (`fld-${rec.record_index}-${fld.line}-${fld.text_key}`)}
                {const isTargetField = $derived(data.highlight_line === fld.line)}
                {const fieldScope = $derived(`${rec.record_index}:${fld.line}:${fld.text_key}`)}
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
                        title={i18n.fmt(f.jsonOpenHashHistory, { hash: fld.text_key })}
                        class="inline-flex items-center rounded-md border border-border-subtle bg-card px-1.5 py-0.5 font-mono text-xs text-muted-foreground transition-colors hover:border-primary/50 hover:text-primary"
                      >
                        <span lang="en">#{fld.text_key}</span>
                      </button>
                      <CopyButton
                        copied={clipboard.isCopied(`hash:${fieldScope}`)}
                        onclick={() =>
                          void clipboard.copy(`hash:${fieldScope}`, fld.text_key, 1600)}
                        label={r.copyKey}
                        copiedLabel={r.copiedKey}
                        variant="ghost"
                        class="rounded-sm"
                      />
                      <AppLink
                        href={buildJsonLineHref(fld.line)}
                        prefetch
                        aria-label={`L${fld.line} — ${f.tabJson}`}
                        title={`L${fld.line} — ${f.tabJson}`}
                        class="font-mono text-xs text-muted-foreground transition-colors hover:text-primary hover:underline focus-visible:rounded-sm"
                      >
                        L{fld.line}
                      </AppLink>
                    </div>

                    <div class="flex shrink-0 items-center gap-1.5">
                      {#if secondaryLocale === null && fld.text != null}
                        <CopyButton
                          copied={clipboard.isCopied(`txt:${fieldScope}`)}
                          onclick={() =>
                            void clipboard.copy(`txt:${fieldScope}`, fld.text ?? "", 1600)}
                          label={i18n.fmt(r.copyLocaleText, { locale: data.locale })}
                          copiedLabel={r.copiedText}
                          variant="ghost"
                          class="rounded-sm"
                        />
                      {/if}
                      <Button
                        variant="outline"
                        size="xs"
                        onclick={() => onOpenHistory(fld.text_key)}
                      >
                        <Clock class="size-3" aria-hidden="true" /><span>{r.historyButton}</span>
                      </Button>
                    </div>
                  </div>

                  {#if secondaryLocale !== null && fld.text != null}
                    <BilingualText
                      primaryLocale={data.locale}
                      primaryText={fld.text}
                      primaryRubies={[]}
                      {secondaryLocale}
                      secondary={toSecondaryText(fld)}
                      showLocaleHeaders
                      collapsible
                      copiedSlot={clipboard.isCopied(`txt:${fieldScope}:primary`)
                        ? "primary"
                        : clipboard.isCopied(`txt:${fieldScope}:secondary`)
                          ? "secondary"
                          : null}
                      onCopyText={(slot, txt) =>
                        void clipboard.copy(`txt:${fieldScope}:${slot}`, txt, 1600)}
                    />
                  {:else if secondaryLocale !== null}
                    <div class="grid gap-3 md:grid-cols-2">
                      {#each [[data.locale, primaryLang, null, false], [secondaryLocale, secondaryLocale === "CHS" ? "zh-Hans" : "en", fld.secondary_text, true]] as const as [loc, lang, txt, isSec] (loc)}
                        <div
                          class={cn(
                            "flex min-w-0 flex-col gap-1",
                            isSec && "md:border-l md:border-border-subtle md:pl-4",
                          )}
                        >
                          <span
                            lang="en"
                            class="font-mono text-xs font-medium text-muted-foreground"
                          >
                            {loc}
                          </span>
                          {@render textOrUnresolved(txt, lang, loc)}
                        </div>
                      {/each}
                    </div>
                  {:else}
                    {@render textOrUnresolved(fld.text, primaryLang, data.locale)}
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
            class="details-disclosure border-t border-border-subtle bg-surface-subtle/60"
          >
            <summary
              class="flex cursor-pointer items-center justify-between gap-2 px-4 py-2 text-xs font-medium text-muted-foreground transition-colors hover:bg-muted/60 hover:text-foreground focus-visible:-outline-offset-2"
            >
              <span class="inline-flex items-center gap-1.5">
                <ChevronRight
                  class="details-disclosure-chevron size-3.5 shrink-0 text-muted-foreground"
                  aria-hidden="true"
                />
                <Braces class="size-3.5 shrink-0" aria-hidden="true" />
                <span>
                  {(rec.other_field_count ?? 0) > 0
                    ? i18n.count(f.rawJsonToggle, rec.other_field_count ?? 0)
                    : f.rawJsonTogglePlain}
                </span>
              </span>
            </summary>

            {#if isRawOpen}
              {const rawJsonLines = $derived((rec.raw_json ?? "").split("\n"))}
              <div class="relative border-t border-border-subtle bg-card">
                <div
                  class="flex justify-end border-b border-border-subtle bg-surface-subtle/50 px-3 py-1.5"
                >
                  <CopyButton
                    copied={clipboard.isCopied(jsonCopyKey)}
                    onclick={() => void clipboard.copy(jsonCopyKey, rec.raw_json ?? "", 1600)}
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
                    class="font-mono text-xs leading-relaxed">{#each rawJsonLines as rawLine, lineOffset (`raw-${rec.record_index}-${lineOffset}`)}{const parsed =
                        $derived(parseCanonicalJsonLine(rawLine))}<span class="block"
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
