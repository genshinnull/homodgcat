<script lang="ts" module>
  import type { TextSearchQueryState } from "@/generated/types";

  export const CLEAR_TEXT_FILTERS: Partial<TextSearchQueryState> = {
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
  };
</script>

<script lang="ts">
  import FileDiff from "@lucide/svelte/icons/file-diff";
  import Search from "@lucide/svelte/icons/search";
  import SlidersHorizontal from "@lucide/svelte/icons/sliders-horizontal";
  import TriangleAlert from "@lucide/svelte/icons/triangle-alert";
  import X from "@lucide/svelte/icons/x";

  import AutocompleteInput from "@/components/search/AutocompleteInput.svelte";
  import {
    AppLink,
    LocaleSwitcher,
    SecondaryLocaleToggle,
    SegmentedToggle,
    SelectField,
    StatusBadge,
  } from "@/components/shared";
  import { Button } from "@/components/ui/button";
  import type {
    BundleInfo,
    CollectionSearchHit,
    SpeakerSummary,
    VersionOption,
  } from "@/generated/types";
  import {
    formatSpeakerCountMeta,
    isPoolCollectionId,
    mapCollectionHit,
  } from "@/lib/dialogue-filter.ts";
  import { getPoolLabel } from "@/lib/dialogue-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import {
    buildHelperUrl,
    buildTextSearchUrl,
    channelHasDialogue,
    countActiveAdvancedFilters,
    hasDialogueFilters,
    type ChangelogFilter,
    type Locale,
    type RefKind,
    type SearchSort,
    type TextSource,
  } from "@/lib/search-url.ts";
  import { formatLaggingTextSource, laggingTextSources } from "@/lib/sources.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    state: TextSearchQueryState;
    versions: readonly VersionOption[];
    bundle: BundleInfo;
    changelogMode: boolean;
    activeContainerLabel: string | null;
    hasQuery: boolean;
    onNavigate: (next: TextSearchQueryState) => void;
  }

  interface FilterChip {
    readonly id: string;
    readonly prefix: string;
    readonly value: string;
    readonly valueLang?: string;
    readonly clear: Partial<TextSearchQueryState>;
  }

  const CHANGELOG_OPTIONS: readonly ChangelogFilter[] = ["all", "added", "modified"];
  const TEXT_SOURCES: readonly TextSource[] = ["TextMap", "Readable", "Subtitle"];
  const REF_KINDS: readonly RefKind[] = ["dialogue", "excel", "none"];
  const BASE_SORTS: readonly SearchSort[] = [
    "newest",
    "oldest",
    "alpha_asc",
    "alpha_desc",
    "length_asc",
    "length_desc",
  ];
  const QUERY_SORTS: readonly SearchSort[] = ["relevance", ...BASE_SORTS];

  let {
    state: queryState,
    versions,
    bundle,
    changelogMode,
    activeContainerLabel,
    hasQuery,
    onNavigate,
  }: Props = $props();

  let trayOpen = $state(false);
  const s = $derived(i18n.t.search);
  const f = $derived(s.filters);
  const dataLang = $derived(queryState.locale === "EN" ? "en" : "zh-Hans");
  const colonSep = $derived(i18n.lang === "zh-Hans" ? "：" : ": ");
  const otherLocale = $derived<Locale>(queryState.locale === "CHS" ? "EN" : "CHS");
  const isKeyMode = $derived(queryState.mode === "key");
  const hasDialogue = $derived(channelHasDialogue(bundle, queryState.channel));
  const laggingBySource = $derived(
    new Map(laggingTextSources(bundle, queryState.channel).map((item) => [item.source, item])),
  );
  const activeFilterCount = $derived(countActiveAdvancedFilters(queryState));
  const dialogueActive = $derived(hasDialogueFilters(queryState));
  const excelActive = $derived(queryState.excel_filename !== null);
  const dialogueControlsDisabled = $derived(!hasDialogue || excelActive);
  const dialogueDisabledReason = $derived(
    !hasDialogue
      ? i18n.fmt(f.disabledInChannel, { channel: i18n.t.channels[queryState.channel] })
      : excelActive
        ? f.disabledByExcel
        : null,
  );
  const hasSpeaker = $derived(queryState.speaker_name !== null || queryState.talk_role_id !== null);
  const hasContainer = $derived(
    queryState.collection_id !== null ||
      queryState.chapter_id !== null ||
      queryState.activity_id !== null,
  );
  const sortOptions = $derived(
    (hasQuery ? QUERY_SORTS : BASE_SORTS).map((value) => ({ value, label: s.sorts[value] })),
  );
  const effectiveSort = $derived<SearchSort>(
    hasQuery
      ? (queryState.sort ?? "relevance")
      : queryState.sort && queryState.sort !== "relevance"
        ? queryState.sort
        : "newest",
  );
  const changelogOptions = $derived(
    CHANGELOG_OPTIONS.map((value) => ({ value, label: s.changelogFilter[value] })),
  );
  const versionOptions = $derived([
    { value: "", label: f.anyVersion },
    ...(queryState.channel === "REL" ? versions.filter((v) => v.channel === "REL") : versions).map(
      (v) => ({ value: v.label, label: v.label }),
    ),
  ]);
  const modeJumpUrl = $derived(
    buildTextSearchUrl(
      {
        ...queryState,
        include_history: changelogMode ? queryState.include_history : false,
        changelog: changelogMode ? null : "all",
        page: 1,
      },
      { changelogMode: !changelogMode, hasChannelDialogue: hasDialogue },
    ),
  );
  const speakerDisplayValue = $derived(
    queryState.speaker_name ??
      (queryState.talk_role_id !== null ? `#${queryState.talk_role_id}` : ""),
  );
  const isActivePool = $derived(
    queryState.collection_id !== null && isPoolCollectionId(queryState.collection_id),
  );
  const containerDisplayValue = $derived(
    isActivePool && queryState.collection_id !== null
      ? getPoolLabel(queryState.collection_id, i18n.t)
      : (activeContainerLabel ??
          queryState.collection_id ??
          (queryState.chapter_id !== null
            ? `${f.matchKinds.chapter} #${queryState.chapter_id}`
            : queryState.activity_id !== null
              ? `${f.matchKinds.activity} #${queryState.activity_id}`
              : "")),
  );

  const patch = (overrides: Partial<TextSearchQueryState>, resetPage = true): void =>
    onNavigate({ ...queryState, ...overrides, ...(resetPage ? { page: 1 } : {}) });

  const isRefKindDisabled = (kind: RefKind): boolean =>
    kind === "dialogue"
      ? !hasDialogue || excelActive
      : kind === "excel"
        ? dialogueActive
        : dialogueActive || excelActive;

  function toggleOrdered<T extends string>(
    current: readonly T[],
    order: readonly T[],
    item: T,
    single = false,
  ): T[] {
    const active = current.includes(item);
    if (single) return active ? [] : [item];
    if (active) return current.filter((x) => x !== item);
    const set = new Set([...current, item]);
    return order.filter((x) => set.has(x));
  }

  const activeChips = $derived.by<readonly FilterChip[]>(() => {
    const srcList = isKeyMode ? queryState.text_sources.slice(0, 1) : queryState.text_sources;
    const chips: FilterChip[] = srcList.map((src) => ({
      id: `source-${src}`,
      prefix: f.textSources,
      value: src,
      valueLang: "en",
      clear: { text_sources: queryState.text_sources.filter((x) => x !== src) },
    }));
    if (isKeyMode) return chips;
    for (const rk of queryState.ref_kinds) {
      chips.push({
        id: `ref-${rk}`,
        prefix: f.refKinds,
        value: f.refKindLabels[rk],
        clear: { ref_kinds: queryState.ref_kinds.filter((x) => x !== rk) },
      });
    }
    if (queryState.first_seen_min !== null || queryState.first_seen_max !== null) {
      chips.push({
        id: "version-range",
        prefix: queryState.first_seen_kind === "pair" ? f.firstSeenPair : f.firstSeenValue,
        value: `${queryState.first_seen_min ?? f.anyVersion} → ${queryState.first_seen_max ?? f.anyVersion}`,
        clear: { first_seen_kind: "value", first_seen_min: null, first_seen_max: null },
      });
    }
    if (hasSpeaker) {
      chips.push({
        id: "speaker",
        prefix: f.speaker,
        value: speakerDisplayValue,
        valueLang: queryState.speaker_name !== null ? dataLang : "en",
        clear: { speaker_name: null, talk_role_id: null },
      });
    }
    if (hasContainer) {
      chips.push({
        id: "container",
        prefix: f.container,
        value: containerDisplayValue,
        valueLang: isActivePool ? undefined : activeContainerLabel !== null ? dataLang : undefined,
        clear: { collection_id: null, chapter_id: null, activity_id: null },
      });
    }
    if (queryState.excel_filename !== null) {
      chips.push({
        id: "excel",
        prefix: f.excelFile,
        value: queryState.excel_filename,
        valueLang: "en",
        clear: { excel_filename: null },
      });
    }
    return chips;
  });

  async function fetchAutocomplete<T>(
    path: string,
    params: Readonly<Record<string, string | number | undefined>>,
    signal: AbortSignal,
  ): Promise<readonly T[]> {
    const res = await fetch(buildHelperUrl(path, params, bundle.short_sha), { signal });
    if (!res.ok) return [];
    return ((await res.json()) as { readonly items: readonly T[] }).items;
  }

  const getCollectionMapped = (item: CollectionSearchHit) =>
    mapCollectionHit(item, i18n.t, { channel: queryState.channel, locale: queryState.locale });

  const getCollectionMeta = (item: CollectionSearchHit): string => {
    const m = getCollectionMapped(item);
    return (
      [m?.metaPrefix, m?.metaDataTitle, m?.metaCode].filter(Boolean).join(" · ") ||
      f.matchKinds.collection
    );
  };

  function handleSelectCollection(item: CollectionSearchHit): void {
    const base = {
      collection_id: null,
      chapter_id: null,
      activity_id: null,
      ref_kinds: queryState.ref_kinds.filter((rk) => rk === "dialogue"),
    };
    if (item.match_kind === "collection" && item.collection_id) {
      patch({ ...base, collection_id: item.collection_id });
    } else if (item.match_kind === "chapter" && item.chapter_id != null) {
      patch({ ...base, chapter_id: item.chapter_id });
    } else if (item.match_kind === "activity" && item.activity_id != null) {
      patch({ ...base, activity_id: item.activity_id });
    }
  }
</script>

<div class="flex flex-col gap-2.5">
  <div class="flex flex-wrap items-center gap-2">
    <LocaleSwitcher
      value={queryState.locale}
      onSelect={(locale) => {
        if (locale === queryState.locale) return;
        patch({
          locale,
          secondary_locale:
            queryState.secondary_locale !== null ? (locale === "CHS" ? "EN" : "CHS") : null,
          case_sensitive: locale === "CHS" ? false : queryState.case_sensitive,
        });
      }}
    />

    <SecondaryLocaleToggle
      counterpartLocale={otherLocale}
      active={queryState.secondary_locale !== null}
      onclick={() =>
        patch(
          { secondary_locale: queryState.secondary_locale === null ? otherLocale : null },
          false,
        )}
    />

    {#if changelogMode}
      <SegmentedToggle
        options={changelogOptions}
        value={queryState.changelog ?? "all"}
        onSelect={(changelog) => patch({ changelog })}
        ariaLabel={s.changelogFilterAriaLabel}
        size="md"
      />
    {:else}
      <label
        for="filter-include-history"
        class="inline-flex h-8 cursor-pointer items-center gap-2 rounded-lg border border-border bg-card px-2.5 text-xs font-medium text-foreground transition-colors hover:bg-surface-subtle"
      >
        <input
          id="filter-include-history"
          type="checkbox"
          checked={queryState.include_history}
          onchange={() => patch({ include_history: !queryState.include_history })}
          class="size-3.5 rounded-xs border-input accent-primary focus-visible:outline-offset-2"
        />
        <span>{s.includeHistory}</span>
      </label>
    {/if}

    {#if changelogMode || !isKeyMode}
      <AppLink
        href={modeJumpUrl}
        prefetch
        class="inline-flex h-8 items-center gap-1.5 rounded-lg border border-border bg-surface-subtle px-2.5 text-xs font-medium text-foreground transition-colors hover:border-primary/50 hover:bg-accent hover:text-accent-foreground focus-visible:outline-offset-2"
      >
        {#if changelogMode}
          <Search class="size-3.5" aria-hidden="true" /><span>{s.searchInAllText}</span>
        {:else}
          <FileDiff class="size-3.5" aria-hidden="true" /><span>{s.searchInChangelog}</span>
        {/if}
      </AppLink>
    {/if}

    <div class="ml-auto flex flex-wrap items-center gap-2">
      {#if !isKeyMode}
        <div class="inline-flex items-center gap-1.5">
          <label for="filter-sort" class="text-xs font-medium text-muted-foreground">
            {s.sortLabel}
          </label>
          <SelectField
            id="filter-sort"
            value={effectiveSort}
            options={sortOptions}
            onchange={(v) => patch({ sort: v as SearchSort })}
          />
        </div>
      {/if}

      <button
        type="button"
        aria-expanded={trayOpen}
        aria-controls={trayOpen ? "search-filter-tray" : undefined}
        onclick={() => (trayOpen = !trayOpen)}
        class={cn(
          "inline-flex h-8 items-center gap-1.5 rounded-lg border px-2.5 text-xs font-medium transition-colors focus-visible:outline-offset-2",
          trayOpen || activeFilterCount > 0
            ? "border-primary/40 bg-accent text-accent-foreground"
            : "border-border bg-card text-foreground hover:bg-muted",
        )}
      >
        <SlidersHorizontal class="size-3.5" aria-hidden="true" />
        <span>
          {activeFilterCount > 0
            ? i18n.fmt(s.filtersButtonCount, { count: activeFilterCount })
            : s.filtersButton}
        </span>
      </button>
    </div>
  </div>

  {#if trayOpen}
    <div
      id="search-filter-tray"
      class="flex flex-col gap-4 rounded-xl border border-border bg-surface-subtle p-4"
    >
      <div class="flex flex-col gap-2">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <span class="text-xs font-semibold text-foreground">{f.textSources}</span>
          {#if isKeyMode}
            <span class="text-xs text-muted-foreground">{f.textSourcesSingleHint}</span>
          {/if}
        </div>
        <div class="flex flex-wrap items-center gap-1.5">
          {#each TEXT_SOURCES as source (source)}
            {const active = $derived(queryState.text_sources.includes(source))}
            {const lagItem = $derived(laggingBySource.get(source) ?? null)}
            <button
              type="button"
              aria-pressed={active}
              title={lagItem !== null
                ? formatLaggingTextSource(lagItem, f.textSourceLabels, f.sourceLagItem)
                : undefined}
              onclick={() =>
                patch({
                  text_sources: toggleOrdered(
                    queryState.text_sources,
                    TEXT_SOURCES,
                    source,
                    isKeyMode,
                  ),
                })}
              class={cn(
                "inline-flex h-7 items-center gap-1.5 rounded-md border px-2.5 font-mono text-xs transition-colors",
                active
                  ? "border-primary bg-primary font-semibold text-primary-foreground"
                  : cn(
                      "bg-card text-foreground hover:bg-muted",
                      lagItem !== null ? "border-warning-border/80" : "border-border",
                    ),
              )}
            >
              <span lang="en">{source}</span>
              {#if lagItem !== null}
                <StatusBadge tone="warn" size="xs" lang="en" class="leading-tight">
                  <TriangleAlert class="size-2.5 shrink-0" aria-hidden="true" />
                  <span>{lagItem.version}</span>
                </StatusBadge>
              {/if}
            </button>
          {/each}
        </div>
      </div>

      {#if !isKeyMode}
        <div class="grid gap-4 md:grid-cols-2">
          <div class="flex flex-col gap-2">
            <span class="text-xs font-semibold text-foreground">{f.refKinds}</span>
            <div class="flex flex-wrap items-center gap-1.5">
              {#each REF_KINDS as kind (kind)}
                {const disabled = $derived(isRefKindDisabled(kind))}
                {const active = $derived(queryState.ref_kinds.includes(kind))}
                <button
                  type="button"
                  aria-pressed={active}
                  {disabled}
                  onclick={() => {
                    if (!disabled) {
                      patch({ ref_kinds: toggleOrdered(queryState.ref_kinds, REF_KINDS, kind) });
                    }
                  }}
                  class={cn(
                    "inline-flex h-7 items-center rounded-md border px-2.5 text-xs transition-colors",
                    disabled
                      ? "cursor-not-allowed border-disabled-pill-border bg-disabled-pill text-disabled-pill-foreground"
                      : active
                        ? "border-primary bg-primary font-semibold text-primary-foreground"
                        : "border-border bg-card text-foreground hover:bg-muted",
                  )}
                >
                  {f.refKindLabels[kind]}
                </button>
              {/each}
            </div>
          </div>

          <div class="flex flex-col gap-2">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <span class="text-xs font-semibold text-foreground">{f.firstSeen}</span>
              <div class="flex flex-wrap items-center gap-3 text-xs text-foreground">
                {#each [["value", f.firstSeenValue], ["pair", f.firstSeenPair]] as const as [kind, label] (kind)}
                  <label class="inline-flex cursor-pointer items-center gap-1.5">
                    <input
                      type="radio"
                      name="filter-first-seen-kind"
                      value={kind}
                      checked={queryState.first_seen_kind === kind}
                      onchange={() => {
                        if (queryState.first_seen_kind !== kind) patch({ first_seen_kind: kind });
                      }}
                      class="size-3.5 accent-primary"
                    />
                    <span>{label}</span>
                  </label>
                {/each}
              </div>
            </div>

            <div class="grid grid-cols-2 gap-2">
              {#each [["min", f.versionMin, queryState.first_seen_min], ["max", f.versionMax, queryState.first_seen_max]] as const as [bound, label, val] (bound)}
                <div class="flex flex-col gap-1 text-xs">
                  <label for={`filter-version-${bound}`} class="text-muted-foreground">
                    {label}
                  </label>
                  <SelectField
                    id={`filter-version-${bound}`}
                    value={val ?? ""}
                    options={versionOptions}
                    mono
                    class="w-full"
                    onchange={(v) =>
                      patch(
                        bound === "min"
                          ? { first_seen_min: v || null }
                          : { first_seen_max: v || null },
                      )}
                  />
                </div>
              {/each}
            </div>
          </div>
        </div>

        <div class="grid gap-4 md:grid-cols-3">
          <div class="flex flex-col gap-1">
            <AutocompleteInput
              id="filter-speaker-input"
              label={f.speaker}
              placeholder={f.speakerPlaceholder}
              value={speakerDisplayValue}
              optionLang={dataLang}
              disabled={dialogueControlsDisabled}
              fetchItems={(q, signal) =>
                fetchAutocomplete<SpeakerSummary>(
                  "/_internal/autocomplete/speakers",
                  { q, channel: queryState.channel, locale: queryState.locale, limit: 10 },
                  signal,
                )}
              getItemKey={(it) => it.name}
              getItemLabel={(it) => it.name}
              getItemMeta={(it) => formatSpeakerCountMeta(it, i18n.t, i18n.num)}
              onSelect={(it) =>
                patch({
                  speaker_name: it.name,
                  talk_role_id: null,
                  ref_kinds: queryState.ref_kinds.filter((rk) => rk === "dialogue"),
                })}
              onClear={() => {
                if (hasSpeaker) patch({ speaker_name: null, talk_role_id: null });
              }}
            />
            {#if dialogueDisabledReason !== null}
              <p class="text-xs text-muted-foreground">{dialogueDisabledReason}</p>
            {/if}
          </div>

          <div class="flex flex-col gap-1">
            <AutocompleteInput
              id="filter-container-input"
              label={f.container}
              placeholder={f.containerPlaceholder}
              value={containerDisplayValue}
              optionLang={dataLang}
              disabled={dialogueControlsDisabled}
              fetchItems={(q, signal) =>
                fetchAutocomplete<CollectionSearchHit>(
                  "/_internal/autocomplete/collections",
                  {
                    q,
                    channel: queryState.channel,
                    locale: queryState.locale,
                    limit: 10,
                    include_series: "0",
                  },
                  signal,
                )}
              getItemKey={(it) =>
                `${it.match_kind}:${it.collection_id ?? it.chapter_id ?? it.activity_id ?? it.title ?? ""}`}
              getItemLabel={(it) => getCollectionMapped(it)?.label ?? ""}
              getItemMeta={getCollectionMeta}
              onSelect={handleSelectCollection}
              onClear={() => {
                if (hasContainer) {
                  patch({ collection_id: null, chapter_id: null, activity_id: null });
                }
              }}
            />
            {#if dialogueDisabledReason !== null}
              <p class="text-xs text-muted-foreground">{dialogueDisabledReason}</p>
            {/if}
          </div>

          <div class="flex flex-col gap-1">
            <AutocompleteInput
              id="filter-excel-input"
              label={f.excelFile}
              placeholder={f.excelPlaceholder}
              value={queryState.excel_filename ?? ""}
              optionLang="en"
              disabled={dialogueActive}
              fetchItems={(q, signal) =>
                fetchAutocomplete<string>(
                  "/_internal/autocomplete/excel-files",
                  { q, channel: queryState.channel, limit: 10 },
                  signal,
                )}
              getItemKey={(it) => it}
              getItemLabel={(it) => it}
              onSelect={(it) =>
                patch({
                  excel_filename: it,
                  ref_kinds: queryState.ref_kinds.filter((rk) => rk === "excel"),
                })}
              onClear={() => {
                if (excelActive) patch({ excel_filename: null });
              }}
            />
            {#if dialogueActive}
              <p class="text-xs text-muted-foreground">{f.disabledByDialogue}</p>
            {/if}
          </div>
        </div>
      {/if}
    </div>
  {/if}

  {#if activeFilterCount > 0}
    <div class="flex flex-wrap items-center gap-1.5">
      {#each activeChips as chip (chip.id)}
        <button
          type="button"
          aria-label={i18n.fmt(f.chipRemove, { label: `${chip.prefix}${colonSep}${chip.value}` })}
          onclick={() => patch(chip.clear)}
          class="inline-flex items-center gap-1 rounded-full border border-border bg-surface-subtle px-2.5 py-0.5 text-xs font-medium text-foreground transition-colors hover:border-primary/50 hover:bg-accent hover:text-accent-foreground focus-visible:outline-offset-2"
        >
          <span>{chip.prefix}{colonSep}<span lang={chip.valueLang}>{chip.value}</span></span>
          <X class="size-3" aria-hidden="true" />
        </button>
      {/each}

      <Button variant="ghost" size="xs" onclick={() => patch(CLEAR_TEXT_FILTERS)}>
        {s.clearAllFilters}
      </Button>
    </div>
  {/if}
</div>
