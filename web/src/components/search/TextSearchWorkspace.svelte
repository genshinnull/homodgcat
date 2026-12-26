<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import CircleQuestionMark from "@lucide/svelte/icons/circle-question-mark";
  import CircleX from "@lucide/svelte/icons/circle-x";
  import Hash from "@lucide/svelte/icons/hash";
  import Search from "@lucide/svelte/icons/search";
  import SearchX from "@lucide/svelte/icons/search-x";
  import X from "@lucide/svelte/icons/x";
  import { untrack } from "svelte";

  import DocKeysDrawer, { type DocKeysTarget } from "@/components/search/DocKeysDrawer.svelte";
  import ExactQueryBuilder from "@/components/search/ExactQueryBuilder.svelte";
  import FilterStrip, { CLEAR_TEXT_FILTERS } from "@/components/search/FilterStrip.svelte";
  import HitCard from "@/components/search/HitCard.svelte";
  import KeyHistoryDrawer, {
    type HistoryTarget,
  } from "@/components/search/KeyHistoryDrawer.svelte";
  import PaginationBar from "@/components/search/PaginationBar.svelte";
  import {
    AppLink,
    EmptyState,
    ErrorAlert,
    SearchInput,
    SegmentedToggle,
    SelectField,
  } from "@/components/shared";
  import { Button } from "@/components/ui/button";
  import type {
    BundleInfo,
    SearchResponse,
    TextSearchQueryState,
    VersionOption,
  } from "@/generated/types";
  import {
    builderStateToExactExpr,
    exactExprToBuilderState,
    validateExactBuilder,
    type ExactBuilderState,
  } from "@/lib/exact-query.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import {
    buildTextSearchUrl,
    channelHasDialogue,
    countActiveAdvancedFilters,
    hasActiveQuery,
    type Locale,
    type SearchMode,
  } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    bundle: BundleInfo;
    versions: readonly VersionOption[];
    state: TextSearchQueryState;
    response: SearchResponse | null;
    error: string | null;
    activeContainerLabel: string | null;
    maxExactTerms: number;
    maxQueryChars: number;
    maxSearchOffset: number | null;
    maxDocKeysOffset: number | null;
    changelogMode: boolean;
  }

  let {
    bundle,
    versions,
    state: queryState,
    response,
    error,
    activeContainerLabel,
    maxExactTerms,
    maxQueryChars,
    maxSearchOffset,
    maxDocKeysOffset,
    changelogMode,
  }: Props = $props();

  const uid = $props.id();
  const helpPopoverId = `search-help-${uid}`;
  let helpOpen = $state(false);
  let helpTriggerEl: HTMLButtonElement | null = null;
  let helpPopoverEl: HTMLDivElement | null = null;

  const s = $derived(i18n.t.search);
  const r = $derived(s.results);
  const serverExactKey = $derived(
    queryState.exact === null ? "" : JSON.stringify(queryState.exact),
  );
  let qDraft = $derived(queryState.q);
  let opDraft = $derived<TextSearchQueryState["operator"]>(queryState.operator);
  let keyDraft = $derived(queryState.key);
  let exactDraft = $derived.by<ExactBuilderState>(
    () => (void serverExactKey, exactExprToBuilderState(untrack(() => queryState.exact))),
  );
  let caseSensitiveDraft = $derived.by(() => (void queryState.locale, queryState.case_sensitive));

  const hasChannelDialogue = $derived(channelHasDialogue(bundle, queryState.channel));
  const resultKeyPrefix = $derived(
    buildTextSearchUrl(queryState, { changelogMode, hasChannelDialogue }),
  );
  let keysTarget = $derived.by<DocKeysTarget | null>(() => (void resultKeyPrefix, null));
  let historyTarget = $derived.by<HistoryTarget | null>(() => (void resultKeyPrefix, null));

  const otherLocale = $derived<Locale>(queryState.locale === "CHS" ? "EN" : "CHS");
  const modeOptions = $derived(
    (changelogMode ? (["fuzzy", "exact"] as const) : (["fuzzy", "exact", "key"] as const)).map(
      (value) => ({ value, label: s.modes[value] }),
    ),
  );
  const pageSizeOptions = $derived(
    [25, 50, 100].map((value) => ({ value, label: i18n.fmt(r.pageSizeOption, { count: value }) })),
  );
  const opOptions = $derived([
    { value: "and", label: s.fuzzyOpAnd },
    { value: "or", label: s.fuzzyOpOr },
  ]);
  const hiddenInputs = $derived<readonly (readonly [string, string])[]>([
    ...(queryState.channel !== "REL" ? ([["channel", queryState.channel]] as const) : []),
    ...(queryState.locale !== "CHS" ? ([["locale", queryState.locale]] as const) : []),
    ...(queryState.secondary_locale !== null ? ([["secondary", "1"]] as const) : []),
    ...(queryState.mode !== "fuzzy" ? ([["mode", queryState.mode]] as const) : []),
    ...(changelogMode && queryState.changelog !== null && queryState.changelog !== "all"
      ? ([["change", queryState.changelog]] as const)
      : !changelogMode && queryState.include_history
        ? ([["history", "1"]] as const)
        : []),
  ]);
  const help = $derived.by(() => {
    const h = s.syntaxHelp;
    const vars = { locale: queryState.locale, otherLocale };
    if (queryState.mode === "fuzzy") {
      return {
        title: i18n.fmt(h.fuzzyTitle, vars),
        items: [
          i18n.fmt(h.fuzzyScope, vars),
          h.fuzzyWhitespace,
          h.fuzzyQuotes,
          changelogMode ? h.fuzzyBrowseChangelog : h.fuzzyBrowse,
        ],
      };
    }
    if (queryState.mode === "exact") {
      return {
        title: i18n.fmt(h.exactTitle, vars),
        items: [
          i18n.fmt(h.exactScope, vars),
          h.exactLogic,
          changelogMode ? h.exactBrowseChangelog : h.exactBrowse,
        ],
      };
    }
    return {
      title: i18n.fmt(h.keyTitle, vars),
      items: [
        i18n.fmt(h.keyScope, vars),
        h.keyTextMap,
        h.keyReadable,
        h.keySubtitle,
        h.keyHistoryTip,
      ],
    };
  });

  const shownHits = $derived(response?.hits ?? []);
  const totalResults = $derived(response?.total ?? 0);
  const maxBrowsablePages = $derived(
    maxSearchOffset !== null && queryState.limit > 0
      ? maxSearchOffset === 0
        ? 1
        : Math.max(1, Math.ceil(maxSearchOffset / queryState.limit))
      : null,
  );
  const isCapOverflowError = $derived(
    error !== null &&
      queryState.mode !== "key" &&
      maxBrowsablePages !== null &&
      queryState.page > maxBrowsablePages,
  );
  const matchedTotalPages = $derived(
    queryState.limit > 0 ? Math.max(1, Math.ceil(totalResults / queryState.limit)) : 1,
  );
  const isOutOfRangePage = $derived(
    queryState.mode !== "key" &&
      response !== null &&
      shownHits.length === 0 &&
      totalResults > 0 &&
      queryState.page > 1,
  );
  const summaryText = $derived.by(() => {
    if (totalResults === 0) return r.summaryZero;
    if (shownHits.length === 0 || response === null) {
      return i18n.fmt(r.summaryTotal, { total: i18n.num(totalResults) });
    }
    const vars = {
      start: i18n.num(response.offset + 1),
      end: i18n.num(response.offset + shownHits.length),
      total: i18n.num(totalResults),
    };
    return queryState.mode !== "key" && maxSearchOffset !== null && totalResults > maxSearchOffset
      ? i18n.fmt(r.summaryRangeCapped, { ...vars, cap: i18n.num(maxSearchOffset) })
      : i18n.fmt(r.summaryRange, vars);
  });

  function navigateWith(next: TextSearchQueryState, preserveScroll = false): void {
    historyTarget = null;
    keysTarget = null;
    router.get(
      buildTextSearchUrl(next, {
        changelogMode,
        hasChannelDialogue: channelHasDialogue(bundle, next.channel),
      }),
      undefined,
      { preserveState: true, preserveScroll },
    );
  }

  const patch = (overrides: Partial<TextSearchQueryState>, preserveScroll = false): void =>
    navigateWith({ ...queryState, page: 1, ...overrides }, preserveScroll);

  function submitExactSearch(): void {
    if (
      validateExactBuilder(
        exactDraft,
        queryState.locale,
        caseSensitiveDraft,
        maxExactTerms,
        maxQueryChars,
      ) !== null
    ) {
      return;
    }
    const exact = builderStateToExactExpr(exactDraft);
    patch({
      exact,
      case_sensitive: queryState.locale === "EN" ? caseSensitiveDraft : false,
      sort: exact === null && queryState.sort === "relevance" ? null : queryState.sort,
    });
  }

  function handleSubmit(event: SubmitEvent): void {
    event.preventDefault();
    if (queryState.mode === "fuzzy") {
      patch({
        q: qDraft,
        operator: opDraft,
        sort: !qDraft.trim() && queryState.sort === "relevance" ? null : queryState.sort,
      });
    } else if (queryState.mode === "exact") {
      submitExactSearch();
    } else {
      patch({ key: keyDraft.trim() });
    }
  }

  const buildPageUrl = (page: number): string =>
    buildTextSearchUrl({ ...queryState, page }, { changelogMode, hasChannelDialogue });

  function handleHelpFocusOut(event: FocusEvent): void {
    if (
      helpOpen &&
      helpPopoverEl !== null &&
      event.relatedTarget instanceof Node &&
      !helpPopoverEl.contains(event.relatedTarget) &&
      event.relatedTarget !== helpTriggerEl
    ) {
      helpPopoverEl.hidePopover();
    }
  }
</script>

{#snippet submitBtn()}
  <Button type="submit" class="shrink-0">
    <Search class="size-4" aria-hidden="true" /><span>{s.submit}</span>
  </Button>
{/snippet}

{#snippet pageRangeEmpty(title: string, message: string, lastPage: number, isAlert: boolean)}
  <EmptyState role={isAlert ? "alert" : undefined} {title} {message}>
    {#if isAlert}
      <CircleX class="order-first size-6 text-diff-del-foreground" aria-hidden="true" />
    {:else}
      <SearchX class="order-first size-6 text-muted-foreground" aria-hidden="true" />
    {/if}
    <div class="flex flex-wrap items-center justify-center gap-2">
      {#if lastPage > 1}
        <AppLink
          href={buildPageUrl(lastPage)}
          prefetch
          class="inline-flex min-h-10 items-center rounded-md bg-primary px-3.5 text-xs font-semibold text-primary-foreground transition-colors hover:bg-primary/90 focus-visible:outline-offset-2 sm:min-h-8"
        >
          {i18n.fmt(r.goToLastBrowsablePage, { page: i18n.num(lastPage) })}
        </AppLink>
      {/if}
      <AppLink
        href={buildPageUrl(1)}
        prefetch
        class={cn(
          "inline-flex min-h-10 items-center rounded-md px-3.5 text-xs transition-colors focus-visible:outline-offset-2 sm:min-h-8",
          lastPage > 1
            ? "border border-border bg-card font-medium text-foreground hover:bg-muted"
            : "bg-primary font-semibold text-primary-foreground hover:bg-primary/90",
        )}
      >
        {r.backToFirstPage}
      </AppLink>
    </div>
  </EmptyState>
{/snippet}

<div class="flex flex-col gap-4">
  <section class="flex flex-col gap-3 rounded-xl border border-border bg-card p-4">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <SegmentedToggle
        options={modeOptions}
        value={queryState.mode}
        onSelect={(mode: SearchMode) =>
          patch({
            mode,
            text_sources:
              mode === "key" ? queryState.text_sources.slice(0, 1) : queryState.text_sources,
          })}
        ariaLabel={s.modeAriaLabel}
        size="md"
        buttonClass="px-3"
      />

      <button
        bind:this={helpTriggerEl}
        type="button"
        popovertarget={helpPopoverId}
        aria-expanded={helpOpen}
        aria-controls={helpPopoverId}
        onfocusout={handleHelpFocusOut}
        class="inline-flex h-8 items-center gap-1.5 rounded-lg border border-border bg-surface-subtle px-2.5 text-xs font-medium text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
      >
        <CircleQuestionMark class="size-3.5 shrink-0" aria-hidden="true" />
        <span>{s.syntaxHelp.buttonLabel}</span>
      </button>

      <div
        bind:this={helpPopoverEl}
        id={helpPopoverId}
        popover="auto"
        role="dialog"
        aria-labelledby={`${helpPopoverId}-title`}
        ontoggle={(event) => (helpOpen = event.newState === "open")}
        onfocusout={handleHelpFocusOut}
        class="search-help-popover w-80 max-w-[calc(100vw-2rem)] rounded-xl border border-border bg-popover p-3.5 text-xs text-popover-foreground shadow-lg sm:w-88"
      >
        <div class="flex items-center justify-between gap-2 border-b border-border-subtle pb-2">
          <span id={`${helpPopoverId}-title`} class="font-semibold text-foreground">
            {help.title}
          </span>
          <button
            type="button"
            popovertarget={helpPopoverId}
            popovertargetaction="hide"
            aria-label={s.syntaxHelp.close}
            title={s.syntaxHelp.close}
            class="inline-flex size-6 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
          >
            <X class="size-3.5" aria-hidden="true" />
          </button>
        </div>
        <ul
          class="mt-2.5 flex list-disc flex-col gap-1.5 pl-4 leading-relaxed text-muted-foreground"
        >
          {#each help.items as item, idx (idx)}
            <li>{item}</li>
          {/each}
        </ul>
      </div>
    </div>

    <search>
      <form
        action={changelogMode ? "/changelog/text" : "/text"}
        method="GET"
        onsubmit={handleSubmit}
        class="flex flex-col gap-3"
      >
        {#each hiddenInputs as [name, value] (name)}
          <input type="hidden" {name} {value} />
        {/each}

        {#if queryState.mode === "exact"}
          <ExactQueryBuilder
            builder={exactDraft}
            locale={queryState.locale}
            caseSensitive={caseSensitiveDraft}
            maxTerms={maxExactTerms}
            maxChars={maxQueryChars}
            onchange={(next) => (exactDraft = next)}
            onCaseSensitiveChange={(next) => (caseSensitiveDraft = next)}
            onSubmit={submitExactSearch}
          />
          <div class="flex justify-end">{@render submitBtn()}</div>
        {:else}
          <div class="flex flex-col gap-2 sm:flex-row sm:items-center">
            {#if queryState.mode === "fuzzy"}
              <SearchInput
                name="q"
                bind:value={qDraft}
                maxlength={maxQueryChars}
                ariaLabel={s.fuzzyInputLabel}
                placeholder={i18n.fmt(
                  changelogMode ? s.fuzzyChangelogPlaceholder : s.fuzzyPlaceholder,
                  { locale: queryState.locale },
                )}
                class="min-w-0 flex-1"
              />
              <SelectField
                name="op"
                value={opDraft}
                options={opOptions}
                ariaLabel={`${s.fuzzyOpAnd} / ${s.fuzzyOpOr}`}
                class="shrink-0"
                onchange={(v) => (opDraft = v as TextSearchQueryState["operator"])}
              />
            {:else}
              <SearchInput
                name="key"
                bind:value={keyDraft}
                maxlength={maxQueryChars}
                ariaLabel={s.keyInputLabel}
                placeholder={i18n.fmt(s.keyPlaceholder, { locale: queryState.locale })}
                class="min-w-0 flex-1"
              />
            {/if}
            {@render submitBtn()}
          </div>
        {/if}
      </form>
    </search>

    <div class="border-t border-border-subtle pt-3">
      <FilterStrip
        state={queryState}
        {versions}
        {bundle}
        {changelogMode}
        {activeContainerLabel}
        hasQuery={hasActiveQuery(queryState)}
        onNavigate={(next) => navigateWith(next, true)}
      />
    </div>
  </section>

  {#if isCapOverflowError && maxSearchOffset !== null && maxBrowsablePages !== null}
    {@render pageRangeEmpty(
      i18n.fmt(r.capOverflowTitle, {
        page: i18n.num(queryState.page),
        cap: i18n.num(maxSearchOffset),
      }),
      i18n.fmt(r.capOverflowBody, {
        limit: i18n.num(queryState.limit),
        maxPage: i18n.num(maxBrowsablePages),
      }),
      maxBrowsablePages,
      true,
    )}
  {:else if error !== null}
    <ErrorAlert message={error} class="rounded-xl px-4 py-3" />
  {/if}

  {#if error === null && response === null && queryState.mode === "key"}
    <EmptyState message={i18n.fmt(s.keyEmptyPrompt, { locale: queryState.locale })}>
      <Hash class="order-first size-6 text-muted-foreground" aria-hidden="true" />
    </EmptyState>
  {:else if response !== null}
    <div class="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
      <span class="font-mono">{summaryText}</span>
      {#if queryState.mode !== "key" && totalResults > 0}
        <SegmentedToggle
          options={pageSizeOptions}
          value={queryState.limit}
          onSelect={(limit) => patch({ limit })}
          ariaLabel={r.pageSizeLabel}
          size="responsive"
          mono
        />
      {/if}
    </div>

    {#if shownHits.length === 0}
      {#if isOutOfRangePage}
        {@render pageRangeEmpty(
          i18n.fmt(r.pageOutOfRangeTitle, { page: i18n.num(queryState.page) }),
          i18n.fmt(matchedTotalPages === 1 ? r.pageOutOfRangeBodySingle : r.pageOutOfRangeBody, {
            total: i18n.num(totalResults),
            maxPage: i18n.num(matchedTotalPages),
            limit: i18n.num(queryState.limit),
          }),
          matchedTotalPages,
          false,
        )}
      {:else}
        <EmptyState
          title={r.emptyTitle}
          message={r.emptyHint}
          actionLabel={countActiveAdvancedFilters(queryState) > 0 ? s.clearAllFilters : undefined}
          onAction={() => patch(CLEAR_TEXT_FILTERS)}
        >
          <SearchX class="order-first size-6 text-muted-foreground" aria-hidden="true" />
        </EmptyState>
      {/if}
    {:else}
      <div class="flex flex-col gap-3">
        {#each shownHits as hit, idx (`${resultKeyPrefix}:${hit.doc_id}:${hit.change?.kind === "modified" ? hit.change.old_doc_id : "0"}`)}
          <HitCard
            {hit}
            state={queryState}
            deferred={idx >= 8}
            onOpenHistory={(target) => (historyTarget = target)}
            onOpenKeys={(target) => (keysTarget = target)}
          />
        {/each}
      </div>

      {#if queryState.mode !== "key" && totalResults > 0}
        <PaginationBar
          page={queryState.page}
          total={totalResults}
          limit={queryState.limit}
          maxOffset={maxSearchOffset}
          {buildPageUrl}
        />
      {/if}
    {/if}
  {/if}
</div>

<DocKeysDrawer
  target={keysTarget}
  shortSha={bundle.short_sha}
  {hasChannelDialogue}
  {maxDocKeysOffset}
  onClose={() => (keysTarget = null)}
  onOpenHistory={(target) => (historyTarget = target)}
/>

<KeyHistoryDrawer
  target={historyTarget}
  {versions}
  shortSha={bundle.short_sha}
  stacked={keysTarget !== null}
  onClose={() => (historyTarget = null)}
/>
