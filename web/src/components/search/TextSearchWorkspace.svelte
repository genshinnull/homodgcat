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

  let p: Props = $props();
  const uid = $props.id();
  const helpId = `search-help-${uid}`;
  let helpOpen = $state(false);
  let helpTriggerEl: HTMLButtonElement | null = null;
  let helpPopoverEl: HTMLDivElement | null = null;

  const qs = $derived(p.state);
  const s = $derived(i18n.t.search);
  const r = $derived(s.results);
  const serverExactKey = $derived(qs.exact === null ? "" : JSON.stringify(qs.exact));
  let qDraft = $derived(qs.q);
  let opDraft = $derived<TextSearchQueryState["operator"]>(qs.operator);
  let keyDraft = $derived(qs.key);
  let exactDraft = $derived.by<ExactBuilderState>(
    () => (void serverExactKey, exactExprToBuilderState(untrack(() => qs.exact))),
  );
  let csDraft = $derived.by(() => (void qs.locale, qs.case_sensitive));

  const hasChannelDialogue = $derived(channelHasDialogue(p.bundle, qs.channel));
  const resultKeyPrefix = $derived(
    buildTextSearchUrl(qs, { changelogMode: p.changelogMode, hasChannelDialogue }),
  );
  let keysTarget = $derived.by<DocKeysTarget | null>(() => (void resultKeyPrefix, null));
  let historyTarget = $derived.by<HistoryTarget | null>(() => (void resultKeyPrefix, null));

  const otherLocale = $derived<Locale>(qs.locale === "CHS" ? "EN" : "CHS");
  const modeOptions = $derived(
    (p.changelogMode ? (["fuzzy", "exact"] as const) : (["fuzzy", "exact", "key"] as const)).map(
      (value) => ({
        value,
        label: s.modes[value],
      }),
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
    ...(qs.channel !== "REL" ? ([["channel", qs.channel]] as const) : []),
    ...(qs.locale !== "CHS" ? ([["locale", qs.locale]] as const) : []),
    ...(qs.secondary_locale !== null ? ([["secondary", "1"]] as const) : []),
    ...(qs.mode !== "fuzzy" ? ([["mode", qs.mode]] as const) : []),
    ...(p.changelogMode && qs.changelog !== null && qs.changelog !== "all"
      ? ([["change", qs.changelog]] as const)
      : !p.changelogMode && qs.include_history
        ? ([["history", "1"]] as const)
        : []),
  ]);
  const help = $derived.by(() => {
    const h = s.syntaxHelp;
    const vars = { locale: qs.locale, otherLocale };
    const map: Record<SearchMode, { title: string; items: readonly string[] }> = {
      fuzzy: {
        title: i18n.fmt(h.fuzzyTitle, vars),
        items: [
          i18n.fmt(h.fuzzyScope, vars),
          h.fuzzyWhitespace,
          h.fuzzyQuotes,
          p.changelogMode ? h.fuzzyBrowseChangelog : h.fuzzyBrowse,
        ],
      },
      exact: {
        title: i18n.fmt(h.exactTitle, vars),
        items: [
          i18n.fmt(h.exactScope, vars),
          h.exactLogic,
          p.changelogMode ? h.exactBrowseChangelog : h.exactBrowse,
        ],
      },
      key: {
        title: i18n.fmt(h.keyTitle, vars),
        items: [
          i18n.fmt(h.keyScope, vars),
          h.keyTextMap,
          h.keyReadable,
          h.keySubtitle,
          h.keyHistoryTip,
        ],
      },
    };
    return map[qs.mode];
  });

  const shownHits = $derived(p.response?.hits ?? []);
  const totalResults = $derived(p.response?.total ?? 0);
  const maxPages = $derived(
    p.maxSearchOffset !== null && qs.limit > 0
      ? Math.max(1, Math.ceil(p.maxSearchOffset / qs.limit))
      : null,
  );
  const isCapOverflow = $derived(
    p.error !== null && qs.mode !== "key" && maxPages !== null && qs.page > maxPages,
  );
  const matchedPages = $derived(qs.limit > 0 ? Math.max(1, Math.ceil(totalResults / qs.limit)) : 1);
  const isOutOfRange = $derived(
    qs.mode !== "key" &&
      p.response !== null &&
      shownHits.length === 0 &&
      totalResults > 0 &&
      qs.page > 1,
  );
  const summaryText = $derived.by(() => {
    if (totalResults === 0) return r.summaryZero;
    if (shownHits.length === 0 || p.response === null)
      return i18n.fmt(r.summaryTotal, { total: i18n.num(totalResults) });
    const vars = {
      start: i18n.num(p.response.offset + 1),
      end: i18n.num(p.response.offset + shownHits.length),
      total: i18n.num(totalResults),
    };
    return qs.mode !== "key" && p.maxSearchOffset !== null && totalResults > p.maxSearchOffset
      ? i18n.fmt(r.summaryRangeCapped, { ...vars, cap: i18n.num(p.maxSearchOffset) })
      : i18n.fmt(r.summaryRange, vars);
  });

  function navigateWith(next: TextSearchQueryState, preserveScroll = false): void {
    historyTarget = keysTarget = null;
    router.get(
      buildTextSearchUrl(next, {
        changelogMode: p.changelogMode,
        hasChannelDialogue: channelHasDialogue(p.bundle, next.channel),
      }),
      undefined,
      { preserveState: true, preserveScroll },
    );
  }
  const patch = (overrides: Partial<TextSearchQueryState>, preserveScroll = false) =>
    navigateWith({ ...qs, page: 1, ...overrides }, preserveScroll);

  function submitExact(): void {
    if (
      validateExactBuilder(exactDraft, qs.locale, csDraft, p.maxExactTerms, p.maxQueryChars) !==
      null
    )
      return;
    const exact = builderStateToExactExpr(exactDraft);
    patch({
      exact,
      case_sensitive: qs.locale === "EN" ? csDraft : false,
      sort: exact === null && qs.sort === "relevance" ? null : qs.sort,
    });
  }

  function handleSubmit(e: SubmitEvent): void {
    e.preventDefault();
    if (qs.mode === "fuzzy")
      patch({
        q: qDraft,
        operator: opDraft,
        sort: !qDraft.trim() && qs.sort === "relevance" ? null : qs.sort,
      });
    else if (qs.mode === "exact") submitExact();
    else patch({ key: keyDraft.trim() });
  }

  const buildPageUrl = (page: number) =>
    buildTextSearchUrl({ ...qs, page }, { changelogMode: p.changelogMode, hasChannelDialogue });
  const handleHelpFocusOut = (e: FocusEvent) => {
    if (
      helpOpen &&
      helpPopoverEl !== null &&
      e.relatedTarget instanceof Node &&
      !helpPopoverEl.contains(e.relatedTarget) &&
      e.relatedTarget !== helpTriggerEl
    ) {
      helpPopoverEl.hidePopover();
    }
  };
</script>

{#snippet submitBtn()}
  <button type="submit" data-variant="primary" class="ui-btn h-8 px-3">
    <Search class="size-4" aria-hidden="true" /><span>{s.submit}</span>
  </button>
{/snippet}

{#snippet helpPopover()}
  <div
    bind:this={helpPopoverEl}
    id={helpId}
    popover="auto"
    role="dialog"
    aria-labelledby={`${helpId}-title`}
    ontoggle={(ev) => (helpOpen = ev.newState === "open")}
    onfocusout={handleHelpFocusOut}
    class="search-help-popover w-80 max-w-[calc(100vw-2rem)] rounded-xl border border-border bg-popover p-3.5 text-xs text-popover-foreground shadow-lg sm:w-88"
  >
    <div class="flex items-center justify-between gap-2 border-b border-border-subtle pb-2">
      <span id={`${helpId}-title`} class="font-semibold text-foreground">{help.title}</span>
      <button
        type="button"
        popovertarget={helpId}
        popovertargetaction="hide"
        aria-label={s.syntaxHelp.close}
        title={s.syntaxHelp.close}
        data-variant="ghost"
        class="ui-icon-btn"
      >
        <X class="size-3.5" aria-hidden="true" />
      </button>
    </div>
    <ul class="mt-2.5 flex list-disc flex-col gap-1.5 pl-4 leading-relaxed text-muted-foreground">
      {#each help.items as item, idx (idx)}<li>{item}</li>{/each}
    </ul>
  </div>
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
          data-variant="primary"
          class="ui-btn h-auto min-h-10 rounded-md px-3.5 font-semibold sm:min-h-8"
        >
          {i18n.fmt(r.goToLastBrowsablePage, { page: i18n.num(lastPage) })}
        </AppLink>
      {/if}
      <AppLink
        href={buildPageUrl(1)}
        prefetch
        data-variant={lastPage > 1 ? undefined : "primary"}
        class="ui-btn h-auto min-h-10 rounded-md px-3.5 sm:min-h-8"
      >
        {r.backToFirstPage}
      </AppLink>
    </div>
  </EmptyState>
{/snippet}

<div class="flex flex-col gap-4">
  <section class="ui-panel p-4">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <SegmentedToggle
        options={modeOptions}
        value={qs.mode}
        onSelect={(mode: SearchMode) =>
          patch({
            mode,
            text_sources: mode === "key" ? qs.text_sources.slice(0, 1) : qs.text_sources,
          })}
        ariaLabel={s.modeAriaLabel}
        size="md"
        buttonClass="px-3"
      />
      <button
        bind:this={helpTriggerEl}
        type="button"
        popovertarget={helpId}
        aria-expanded={helpOpen}
        aria-controls={helpId}
        onfocusout={handleHelpFocusOut}
        data-variant="subtle"
        class="ui-btn border-border text-muted-foreground hover:text-foreground"
      >
        <CircleQuestionMark class="size-3.5 shrink-0" aria-hidden="true" /><span>
          {s.syntaxHelp.buttonLabel}
        </span>
      </button>
      {@render helpPopover()}
    </div>

    <search>
      <form
        action={p.changelogMode ? "/changelog/text" : "/text"}
        method="GET"
        onsubmit={handleSubmit}
        class="flex flex-col gap-3"
      >
        {#each hiddenInputs as [name, value] (name)}<input type="hidden" {name} {value} />{/each}
        {#if qs.mode === "exact"}
          <ExactQueryBuilder
            builder={exactDraft}
            locale={qs.locale}
            caseSensitive={csDraft}
            maxTerms={p.maxExactTerms}
            maxChars={p.maxQueryChars}
            onchange={(next) => (exactDraft = next)}
            onCaseSensitiveChange={(next) => (csDraft = next)}
            onSubmit={submitExact}
          />
          <div class="flex justify-end">{@render submitBtn()}</div>
        {:else}
          {const isFuzzy = $derived(qs.mode === "fuzzy")}
          <div class="flex flex-col gap-2 sm:flex-row sm:items-center">
            <SearchInput
              name={isFuzzy ? "q" : "key"}
              value={isFuzzy ? qDraft : keyDraft}
              oninput={(ev) =>
                isFuzzy ? (qDraft = ev.currentTarget.value) : (keyDraft = ev.currentTarget.value)}
              onclear={() => (isFuzzy ? (qDraft = "") : (keyDraft = ""))}
              maxlength={p.maxQueryChars}
              ariaLabel={isFuzzy ? s.fuzzyInputLabel : s.keyInputLabel}
              placeholder={i18n.fmt(
                isFuzzy
                  ? p.changelogMode
                    ? s.fuzzyChangelogPlaceholder
                    : s.fuzzyPlaceholder
                  : s.keyPlaceholder,
                { locale: qs.locale },
              )}
              class="min-w-0 flex-1"
            />
            {#if isFuzzy}
              <SelectField
                name="op"
                value={opDraft}
                options={opOptions}
                ariaLabel={`${s.fuzzyOpAnd} / ${s.fuzzyOpOr}`}
                class="shrink-0"
                onchange={(v) => (opDraft = v as TextSearchQueryState["operator"])}
              />
            {/if}
            {@render submitBtn()}
          </div>
        {/if}
      </form>
    </search>

    <div class="border-t border-border-subtle pt-3">
      <FilterStrip
        state={qs}
        versions={p.versions}
        bundle={p.bundle}
        changelogMode={p.changelogMode}
        activeContainerLabel={p.activeContainerLabel}
        hasQuery={hasActiveQuery(qs)}
        onNavigate={(next) => navigateWith(next, true)}
      />
    </div>
  </section>

  {#if isCapOverflow && p.maxSearchOffset !== null && maxPages !== null}
    {@render pageRangeEmpty(
      i18n.fmt(r.capOverflowTitle, { page: i18n.num(qs.page), cap: i18n.num(p.maxSearchOffset) }),
      i18n.fmt(r.capOverflowBody, { limit: i18n.num(qs.limit), maxPage: i18n.num(maxPages) }),
      maxPages,
      true,
    )}
  {:else if p.error !== null}
    <ErrorAlert message={p.error} class="rounded-xl px-4 py-3" />
  {/if}

  {#if p.error === null && p.response === null && qs.mode === "key"}
    <EmptyState message={i18n.fmt(s.keyEmptyPrompt, { locale: qs.locale })}>
      <Hash class="order-first size-6 text-muted-foreground" aria-hidden="true" />
    </EmptyState>
  {:else if p.response !== null}
    <div class="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
      <span class="ui-meta">{summaryText}</span>
      {#if qs.mode !== "key" && totalResults > 0}
        <SegmentedToggle
          options={pageSizeOptions}
          value={qs.limit}
          onSelect={(limit) => patch({ limit })}
          ariaLabel={r.pageSizeLabel}
          size="responsive"
          mono
        />
      {/if}
    </div>

    {#if shownHits.length === 0}
      {#if isOutOfRange}
        {@render pageRangeEmpty(
          i18n.fmt(r.pageOutOfRangeTitle, { page: i18n.num(qs.page) }),
          i18n.fmt(matchedPages === 1 ? r.pageOutOfRangeBodySingle : r.pageOutOfRangeBody, {
            total: i18n.num(totalResults),
            maxPage: i18n.num(matchedPages),
            limit: i18n.num(qs.limit),
          }),
          matchedPages,
          false,
        )}
      {:else}
        <EmptyState
          title={r.emptyTitle}
          message={r.emptyHint}
          actionLabel={countActiveAdvancedFilters(qs) > 0 ? s.clearAllFilters : undefined}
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
            state={qs}
            deferred={idx >= 8}
            onOpenHistory={(t) => (historyTarget = t)}
            onOpenKeys={(t) => (keysTarget = t)}
          />
        {/each}
      </div>
      {#if qs.mode !== "key" && totalResults > 0}
        <PaginationBar
          page={qs.page}
          total={totalResults}
          limit={qs.limit}
          maxOffset={p.maxSearchOffset}
          {buildPageUrl}
        />
      {/if}
    {/if}
  {/if}
</div>

<DocKeysDrawer
  target={keysTarget}
  shortSha={p.bundle.short_sha}
  {hasChannelDialogue}
  maxDocKeysOffset={p.maxDocKeysOffset}
  onClose={() => (keysTarget = null)}
  onOpenHistory={(t) => (historyTarget = t)}
/>
<KeyHistoryDrawer
  target={historyTarget}
  versions={p.versions}
  shortSha={p.bundle.short_sha}
  stacked={keysTarget !== null}
  onClose={() => (historyTarget = null)}
/>
