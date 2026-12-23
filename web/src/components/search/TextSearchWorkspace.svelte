<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import ChevronDown from "@lucide/svelte/icons/chevron-down";
  import CircleQuestionMark from "@lucide/svelte/icons/circle-question-mark";
  import CircleX from "@lucide/svelte/icons/circle-x";
  import Hash from "@lucide/svelte/icons/hash";
  import Search from "@lucide/svelte/icons/search";
  import SearchX from "@lucide/svelte/icons/search-x";
  import X from "@lucide/svelte/icons/x";
  import { untrack } from "svelte";

  import DocKeysDrawer, { type DocKeysTarget } from "@/components/search/DocKeysDrawer.svelte";
  import ExactQueryBuilder from "@/components/search/ExactQueryBuilder.svelte";
  import FilterStrip from "@/components/search/FilterStrip.svelte";
  import HitCard from "@/components/search/HitCard.svelte";
  import KeyHistoryDrawer, {
    type HistoryTarget,
  } from "@/components/search/KeyHistoryDrawer.svelte";
  import PaginationBar from "@/components/search/PaginationBar.svelte";
  import { AppLink, PageSizeSelector, SearchInput } from "@/components/shared";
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
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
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

  const serverQ = $derived(queryState.q);
  const serverOp = $derived<TextSearchQueryState["operator"]>(queryState.operator);
  const serverKey = $derived(queryState.key);
  const serverExactKey = $derived(
    queryState.exact === null ? "" : JSON.stringify(queryState.exact),
  );
  const serverLocale = $derived(queryState.locale);
  const serverCaseSensitive = $derived(queryState.case_sensitive);

  let qDraft = $derived(serverQ);
  let opDraft = $derived<TextSearchQueryState["operator"]>(serverOp);
  let keyDraft = $derived(serverKey);
  let exactDraft = $derived.by<ExactBuilderState>(() => {
    void serverExactKey;
    return exactExprToBuilderState(untrack(() => queryState.exact));
  });
  let caseSensitiveDraft = $derived.by(() => {
    void serverLocale;
    return serverCaseSensitive;
  });
  const hasChannelDialogue = $derived(channelHasDialogue(bundle, queryState.channel));
  const resultKeyPrefix = $derived(
    buildTextSearchUrl(queryState, { changelogMode, hasChannelDialogue }),
  );

  let keysTarget = $derived.by<DocKeysTarget | null>(() => {
    void resultKeyPrefix;
    return null;
  });
  let historyTarget = $derived.by<HistoryTarget | null>(() => {
    void resultKeyPrefix;
    return null;
  });

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const numberFormatter = $derived(new Intl.NumberFormat(uiLang));
  const uid = $props.id();
  const helpPopoverId = `search-help-${uid}`;
  let helpOpen = $state(false);
  let helpTriggerEl: HTMLButtonElement | null = null;
  let helpPopoverEl: HTMLDivElement | null = null;
  const otherLocale = $derived<Locale>(queryState.locale === "CHS" ? "EN" : "CHS");
  const fuzzyPlaceholder = $derived(
    formatMessage(changelogMode ? t.search.fuzzyChangelogPlaceholder : t.search.fuzzyPlaceholder, {
      locale: queryState.locale,
    }),
  );
  const keyPlaceholder = $derived(
    formatMessage(t.search.keyPlaceholder, { locale: queryState.locale }),
  );
  const keyEmptyPrompt = $derived(
    formatMessage(t.search.keyEmptyPrompt, { locale: queryState.locale }),
  );
  const helpTitle = $derived(
    formatMessage(
      queryState.mode === "fuzzy"
        ? t.search.syntaxHelp.fuzzyTitle
        : queryState.mode === "exact"
          ? t.search.syntaxHelp.exactTitle
          : t.search.syntaxHelp.keyTitle,
      { locale: queryState.locale },
    ),
  );

  const TEXT_PAGE_SIZE_OPTIONS: readonly number[] = [25, 50, 100];

  const availableModes = $derived<readonly SearchMode[]>(
    changelogMode ? ["fuzzy", "exact"] : ["fuzzy", "exact", "key"],
  );
  const formAction = $derived(changelogMode ? "/changelog/text" : "/text");
  const queryActive = $derived(hasActiveQuery(queryState));
  const activeFilterCount = $derived(countActiveAdvancedFilters(queryState));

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
  const isTruncatedByCap = $derived(
    queryState.mode !== "key" && maxSearchOffset !== null && totalResults > maxSearchOffset,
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
  const rangeStart = $derived(
    response !== null && totalResults > 0 && shownHits.length > 0 ? response.offset + 1 : 0,
  );
  const rangeEnd = $derived(
    response !== null && totalResults > 0 && shownHits.length > 0
      ? response.offset + shownHits.length
      : 0,
  );

  function navigateWith(next: TextSearchQueryState, preserveScroll = false): void {
    historyTarget = null;
    keysTarget = null;
    router.get(
      buildTextSearchUrl(next, {
        changelogMode,
        hasChannelDialogue: channelHasDialogue(bundle, next.channel),
      }),
      undefined,
      {
        preserveState: true,
        preserveScroll,
      },
    );
  }

  function handleModeSwitch(nextMode: SearchMode): void {
    if (nextMode === queryState.mode) {
      return;
    }
    navigateWith({
      ...queryState,
      mode: nextMode,
      text_sources:
        nextMode === "key" ? queryState.text_sources.slice(0, 1) : queryState.text_sources,
      page: 1,
    });
  }

  function handleExactChange(next: ExactBuilderState): void {
    exactDraft = next;
  }

  function handleCaseSensitiveChange(next: boolean): void {
    caseSensitiveDraft = next;
  }

  function submitExactSearch(): void {
    const code = validateExactBuilder(
      exactDraft,
      queryState.locale,
      caseSensitiveDraft,
      maxExactTerms,
      maxQueryChars,
    );
    if (code !== null) {
      return;
    }
    const nextExpr = builderStateToExactExpr(exactDraft);
    navigateWith({
      ...queryState,
      exact: nextExpr,
      case_sensitive: queryState.locale === "EN" ? caseSensitiveDraft : false,
      sort: nextExpr === null && queryState.sort === "relevance" ? null : queryState.sort,
      page: 1,
    });
  }

  function handleSubmit(event: SubmitEvent): void {
    event.preventDefault();
    if (queryState.mode === "fuzzy") {
      const hasTerms = qDraft.trim().length > 0;
      navigateWith({
        ...queryState,
        q: qDraft,
        operator: opDraft,
        sort: !hasTerms && queryState.sort === "relevance" ? null : queryState.sort,
        page: 1,
      });
      return;
    }
    if (queryState.mode === "exact") {
      submitExactSearch();
      return;
    }
    navigateWith({
      ...queryState,
      key: keyDraft.trim(),
      page: 1,
    });
  }

  function handleClearFilters(): void {
    navigateWith({
      ...queryState,
      text_sources: [],
      ref_kinds: [],
      first_seen_kind: "value",
      first_seen_min: null,
      first_seen_max: null,
      speaker_name: null,
      talk_role_id: null,
      collection_id: null,
      chapter_id: null,
      activity_id: null,
      excel_filename: null,
      page: 1,
    });
  }

  function buildPageUrl(targetPage: number): string {
    return buildTextSearchUrl(
      { ...queryState, page: targetPage },
      { changelogMode, hasChannelDialogue },
    );
  }

  function handleLimitChange(nextLimit: number): void {
    navigateWith({
      ...queryState,
      limit: nextLimit,
      page: 1,
    });
  }

  function handleHelpFocusOut(event: FocusEvent): void {
    if (!helpOpen || helpPopoverEl === null || !(event.relatedTarget instanceof Node)) {
      return;
    }
    if (!helpPopoverEl.contains(event.relatedTarget) && event.relatedTarget !== helpTriggerEl) {
      helpPopoverEl.hidePopover();
    }
  }
</script>

<div class="flex flex-col gap-4">
  <section class="flex flex-col gap-3 rounded-xl border border-border bg-card p-4">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div
        role="group"
        aria-label={t.search.modeAriaLabel}
        class="inline-flex h-8 items-center gap-0.5 rounded-lg border border-border bg-surface-subtle p-0.5"
      >
        {#each availableModes as modeOption (modeOption)}
          <button
            type="button"
            aria-pressed={queryState.mode === modeOption}
            onclick={() => handleModeSwitch(modeOption)}
            class={cn(
              "inline-flex h-full items-center rounded-md px-3 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
              queryState.mode === modeOption
                ? "bg-primary font-semibold text-primary-foreground"
                : "text-muted-foreground hover:bg-muted hover:text-foreground",
            )}
          >
            {t.search.modes[modeOption]}
          </button>
        {/each}
      </div>

      <button
        bind:this={helpTriggerEl}
        type="button"
        popovertarget={helpPopoverId}
        aria-expanded={helpOpen}
        aria-controls={helpPopoverId}
        onfocusout={handleHelpFocusOut}
        class="inline-flex h-8 items-center gap-1.5 rounded-lg border border-border bg-surface-subtle px-2.5 text-xs font-medium text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
      >
        <CircleQuestionMark class="size-3.5 shrink-0" aria-hidden="true" />
        <span>{t.search.syntaxHelp.buttonLabel}</span>
      </button>

      <div
        bind:this={helpPopoverEl}
        id={helpPopoverId}
        popover="auto"
        role="dialog"
        aria-labelledby={`${helpPopoverId}-title`}
        ontoggle={(event) => {
          helpOpen = event.newState === "open";
        }}
        onfocusout={handleHelpFocusOut}
        class="search-help-popover w-80 max-w-[calc(100vw-2rem)] rounded-xl border border-border bg-popover p-3.5 text-xs text-popover-foreground shadow-lg sm:w-88"
      >
        <div class="flex items-center justify-between gap-2 border-b border-border-subtle pb-2">
          <span id={`${helpPopoverId}-title`} class="font-semibold text-foreground">
            {helpTitle}
          </span>
          <button
            type="button"
            popovertarget={helpPopoverId}
            popovertargetaction="hide"
            aria-label={t.search.syntaxHelp.close}
            title={t.search.syntaxHelp.close}
            class="inline-flex size-6 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
          >
            <X class="size-3.5" aria-hidden="true" />
          </button>
        </div>

        <ul
          class="mt-2.5 flex list-disc flex-col gap-1.5 pl-4 leading-relaxed text-muted-foreground"
        >
          {#if queryState.mode === "fuzzy"}
            <li>
              {formatMessage(t.search.syntaxHelp.fuzzyScope, {
                locale: queryState.locale,
                otherLocale,
              })}
            </li>
            <li>{t.search.syntaxHelp.fuzzyWhitespace}</li>
            <li>{t.search.syntaxHelp.fuzzyQuotes}</li>
            <li>
              {changelogMode
                ? t.search.syntaxHelp.fuzzyBrowseChangelog
                : t.search.syntaxHelp.fuzzyBrowse}
            </li>
          {:else if queryState.mode === "exact"}
            <li>
              {formatMessage(t.search.syntaxHelp.exactScope, {
                locale: queryState.locale,
                otherLocale,
              })}
            </li>
            <li>{t.search.syntaxHelp.exactLogic}</li>
            <li>
              {changelogMode
                ? t.search.syntaxHelp.exactBrowseChangelog
                : t.search.syntaxHelp.exactBrowse}
            </li>
          {:else}
            <li>
              {formatMessage(t.search.syntaxHelp.keyScope, {
                locale: queryState.locale,
              })}
            </li>
            <li>{t.search.syntaxHelp.keyTextMap}</li>
            <li>{t.search.syntaxHelp.keyReadable}</li>
            <li>{t.search.syntaxHelp.keySubtitle}</li>
            <li>{t.search.syntaxHelp.keyHistoryTip}</li>
          {/if}
        </ul>
      </div>
    </div>

    <search>
      <form action={formAction} method="GET" onsubmit={handleSubmit} class="flex flex-col gap-3">
        {#if queryState.channel !== "REL"}
          <input type="hidden" name="channel" value={queryState.channel} />
        {/if}
        {#if queryState.locale !== "CHS"}
          <input type="hidden" name="locale" value={queryState.locale} />
        {/if}
        {#if queryState.secondary_locale !== null}
          <input type="hidden" name="secondary" value="1" />
        {/if}
        {#if queryState.mode !== "fuzzy"}
          <input type="hidden" name="mode" value={queryState.mode} />
        {/if}
        {#if changelogMode && queryState.changelog !== null && queryState.changelog !== "all"}
          <input type="hidden" name="change" value={queryState.changelog} />
        {:else if !changelogMode && queryState.include_history}
          <input type="hidden" name="history" value="1" />
        {/if}

        {#if queryState.mode === "fuzzy"}
          <div class="flex flex-col gap-2 sm:flex-row sm:items-center">
            <SearchInput
              name="q"
              bind:value={qDraft}
              maxlength={maxQueryChars}
              ariaLabel={t.search.fuzzyInputLabel}
              placeholder={fuzzyPlaceholder}
              class="min-w-0 flex-1"
            />
            <div class="relative inline-flex shrink-0 items-center">
              <select
                name="op"
                aria-label={`${t.search.fuzzyOpAnd} / ${t.search.fuzzyOpOr}`}
                bind:value={opDraft}
                class="archival-select h-8 w-full rounded-lg border border-input bg-card pr-7 pl-2.5 text-xs font-medium text-foreground transition-colors outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50"
              >
                <option value="and">{t.search.fuzzyOpAnd}</option>
                <option value="or">{t.search.fuzzyOpOr}</option>
              </select>
              <ChevronDown
                class="pointer-events-none absolute right-2 size-3.5 text-muted-foreground"
                aria-hidden="true"
              />
            </div>
            <Button type="submit" class="shrink-0">
              <Search class="size-4" aria-hidden="true" />
              <span>{t.search.submit}</span>
            </Button>
          </div>
        {:else if queryState.mode === "exact"}
          <ExactQueryBuilder
            builder={exactDraft}
            locale={queryState.locale}
            caseSensitive={caseSensitiveDraft}
            maxTerms={maxExactTerms}
            maxChars={maxQueryChars}
            onchange={handleExactChange}
            onCaseSensitiveChange={handleCaseSensitiveChange}
            onSubmit={submitExactSearch}
          />
          <div class="flex justify-end">
            <Button type="submit" class="shrink-0">
              <Search class="size-4" aria-hidden="true" />
              <span>{t.search.submit}</span>
            </Button>
          </div>
        {:else}
          <div class="flex flex-col gap-2 sm:flex-row sm:items-center">
            <SearchInput
              name="key"
              bind:value={keyDraft}
              maxlength={maxQueryChars}
              ariaLabel={t.search.keyInputLabel}
              placeholder={keyPlaceholder}
              class="min-w-0 flex-1"
            />
            <Button type="submit" class="shrink-0">
              <Search class="size-4" aria-hidden="true" />
              <span>{t.search.submit}</span>
            </Button>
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
        hasQuery={queryActive}
        onNavigate={(next) => navigateWith(next, true)}
      />
    </div>
  </section>

  {#if isCapOverflowError && maxSearchOffset !== null && maxBrowsablePages !== null}
    <div
      role="alert"
      class="flex flex-col items-center justify-center gap-3 rounded-xl border border-dashed border-border bg-card/50 px-6 py-10 text-center"
    >
      <CircleX class="size-6 text-diff-del-foreground" aria-hidden="true" />
      <div class="flex flex-col gap-1">
        <p class="text-sm font-semibold text-foreground">
          {formatMessage(t.search.results.capOverflowTitle, {
            page: numberFormatter.format(queryState.page),
            cap: numberFormatter.format(maxSearchOffset),
          })}
        </p>
        <p class="max-w-lg text-xs leading-relaxed text-muted-foreground">
          {formatMessage(t.search.results.capOverflowBody, {
            limit: numberFormatter.format(queryState.limit),
            maxPage: numberFormatter.format(maxBrowsablePages),
          })}
        </p>
      </div>
      <div class="flex flex-wrap items-center justify-center gap-2">
        {#if maxBrowsablePages > 1}
          <AppLink
            href={buildPageUrl(maxBrowsablePages)}
            prefetch
            class="inline-flex min-h-10 items-center rounded-md bg-primary px-3.5 text-xs font-semibold text-primary-foreground transition-colors hover:bg-primary/90 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring sm:min-h-8"
          >
            {formatMessage(t.search.results.goToLastBrowsablePage, {
              page: numberFormatter.format(maxBrowsablePages),
            })}
          </AppLink>
        {/if}
        <AppLink
          href={buildPageUrl(1)}
          prefetch
          class={cn(
            "inline-flex min-h-10 items-center rounded-md px-3.5 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring sm:min-h-8",
            maxBrowsablePages > 1
              ? "border border-border bg-card font-medium text-foreground hover:bg-muted"
              : "bg-primary font-semibold text-primary-foreground hover:bg-primary/90",
          )}
        >
          {t.search.results.backToFirstPage}
        </AppLink>
      </div>
    </div>
  {:else if error !== null}
    <div
      role="alert"
      class="flex items-start gap-2.5 rounded-xl border border-diff-del-border bg-diff-del px-4 py-3 text-sm text-diff-del-foreground"
    >
      <CircleX class="mt-0.5 size-4 shrink-0" aria-hidden="true" />
      <p class="min-w-0 flex-1">{error}</p>
    </div>
  {/if}

  {#if error === null && response === null && queryState.mode === "key"}
    <div
      class="flex flex-col items-center justify-center gap-2 rounded-xl border border-dashed border-border bg-card/50 px-6 py-10 text-center"
    >
      <Hash class="size-6 text-muted-foreground" aria-hidden="true" />
      <p class="max-w-md text-sm text-muted-foreground">{keyEmptyPrompt}</p>
    </div>
  {:else if response !== null}
    <div class="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
      <span class="font-mono">
        {#if totalResults === 0}
          {t.search.results.summaryZero}
        {:else if shownHits.length === 0}
          {formatMessage(t.search.results.summaryTotal, {
            total: numberFormatter.format(totalResults),
          })}
        {:else if isTruncatedByCap && maxSearchOffset !== null}
          {formatMessage(t.search.results.summaryRangeCapped, {
            start: numberFormatter.format(rangeStart),
            end: numberFormatter.format(rangeEnd),
            total: numberFormatter.format(totalResults),
            cap: numberFormatter.format(maxSearchOffset),
          })}
        {:else}
          {formatMessage(t.search.results.summaryRange, {
            start: numberFormatter.format(rangeStart),
            end: numberFormatter.format(rangeEnd),
            total: numberFormatter.format(totalResults),
          })}
        {/if}
      </span>

      {#if queryState.mode !== "key" && totalResults > 0}
        <PageSizeSelector
          value={queryState.limit}
          options={TEXT_PAGE_SIZE_OPTIONS}
          ariaLabel={t.search.results.pageSizeLabel}
          formatOption={(count) => formatMessage(t.search.results.pageSizeOption, { count })}
          onSelect={handleLimitChange}
        />
      {/if}
    </div>

    {#if shownHits.length === 0}
      <div
        class="flex flex-col items-center justify-center gap-3 rounded-xl border border-dashed border-border bg-card/50 px-6 py-10 text-center"
      >
        <SearchX class="size-6 text-muted-foreground" aria-hidden="true" />
        {#if isOutOfRangePage}
          <div class="flex flex-col gap-1">
            <p class="text-sm font-semibold text-foreground">
              {formatMessage(t.search.results.pageOutOfRangeTitle, {
                page: numberFormatter.format(queryState.page),
              })}
            </p>
            <p class="max-w-md text-xs text-muted-foreground">
              {#if matchedTotalPages === 1}
                {formatMessage(t.search.results.pageOutOfRangeBodySingle, {
                  total: numberFormatter.format(totalResults),
                  limit: numberFormatter.format(queryState.limit),
                })}
              {:else}
                {formatMessage(t.search.results.pageOutOfRangeBody, {
                  total: numberFormatter.format(totalResults),
                  maxPage: numberFormatter.format(matchedTotalPages),
                  limit: numberFormatter.format(queryState.limit),
                })}
              {/if}
            </p>
          </div>
          <div class="flex flex-wrap items-center justify-center gap-2">
            {#if matchedTotalPages > 1}
              <AppLink
                href={buildPageUrl(matchedTotalPages)}
                prefetch
                class="inline-flex min-h-10 items-center rounded-md bg-primary px-3.5 text-xs font-semibold text-primary-foreground transition-colors hover:bg-primary/90 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring sm:min-h-8"
              >
                {formatMessage(t.search.results.goToLastBrowsablePage, {
                  page: numberFormatter.format(matchedTotalPages),
                })}
              </AppLink>
            {/if}
            <AppLink
              href={buildPageUrl(1)}
              prefetch
              class={cn(
                "inline-flex min-h-10 items-center rounded-md px-3.5 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring sm:min-h-8",
                matchedTotalPages > 1
                  ? "border border-border bg-card font-medium text-foreground hover:bg-muted"
                  : "bg-primary font-semibold text-primary-foreground hover:bg-primary/90",
              )}
            >
              {t.search.results.backToFirstPage}
            </AppLink>
          </div>
        {:else}
          <div class="flex flex-col gap-1">
            <p class="text-sm font-semibold text-foreground">{t.search.results.emptyTitle}</p>
            <p class="max-w-md text-xs text-muted-foreground">{t.search.results.emptyHint}</p>
          </div>
          {#if activeFilterCount > 0}
            <Button variant="outline" size="sm" onclick={handleClearFilters}>
              {t.search.clearAllFilters}
            </Button>
          {/if}
        {/if}
      </div>
    {:else}
      <div class="flex flex-col gap-3">
        {#each shownHits as hit, idx (`${resultKeyPrefix}:${hit.doc_id}:${hit.change?.kind === "modified" ? hit.change.old_doc_id : "0"}`)}
          <HitCard
            {hit}
            state={queryState}
            deferred={idx >= 8}
            onOpenHistory={(target) => {
              historyTarget = target;
            }}
            onOpenKeys={(target) => {
              keysTarget = target;
            }}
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
  onClose={() => {
    keysTarget = null;
  }}
  onOpenHistory={(target) => {
    historyTarget = target;
  }}
/>

<KeyHistoryDrawer
  target={historyTarget}
  {versions}
  shortSha={bundle.short_sha}
  stacked={keysTarget !== null}
  onClose={() => {
    historyTarget = null;
  }}
/>
