<script lang="ts">
  import { Link } from "@inertiajs/svelte";
  import ChevronDown from "@lucide/svelte/icons/chevron-down";
  import FileDiff from "@lucide/svelte/icons/file-diff";
  import Search from "@lucide/svelte/icons/search";
  import SlidersHorizontal from "@lucide/svelte/icons/sliders-horizontal";
  import TriangleAlert from "@lucide/svelte/icons/triangle-alert";
  import X from "@lucide/svelte/icons/x";

  import AutocompleteInput from "@/components/search/AutocompleteInput.svelte";
  import { LocaleSwitcher, SecondaryLocaleToggle } from "@/components/shared";
  import { Button } from "@/components/ui/button";
  import type {
    BundleInfo,
    CollectionAutocompleteResponse,
    CollectionSearchHit,
    ExcelFileAutocompleteResponse,
    SpeakerAutocompleteResponse,
    SpeakerSummary,
    TextSearchQueryState,
    VersionOption,
  } from "@/generated/types";
  import { getPoolLabel } from "@/lib/dialogue-url.ts";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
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
    readonly label: string;
    readonly onRemove: () => void;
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

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const numberFormatter = $derived(new Intl.NumberFormat(uiLang));
  const dataLang = $derived(queryState.locale === "EN" ? "en" : "zh-Hans");
  const colonSep = $derived(uiLang === "zh-Hans" ? "：" : ": ");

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
      ? formatMessage(t.search.filters.disabledInChannel, {
          channel: t.channels[queryState.channel],
        })
      : excelActive
        ? t.search.filters.disabledByExcel
        : null,
  );
  const excelControlDisabled = $derived(dialogueActive);

  const sortOptions = $derived<readonly SearchSort[]>(hasQuery ? QUERY_SORTS : BASE_SORTS);
  const effectiveSort = $derived<SearchSort>(
    hasQuery
      ? (queryState.sort ?? "relevance")
      : queryState.sort && queryState.sort !== "relevance"
        ? queryState.sort
        : "newest",
  );

  const availableVersions = $derived(
    queryState.channel === "REL" ? versions.filter((v) => v.channel === "REL") : versions,
  );

  const changelogJumpUrl = $derived(
    buildTextSearchUrl(
      {
        ...queryState,
        include_history: false,
        changelog: "all",
        page: 1,
      },
      { changelogMode: true, hasChannelDialogue: hasDialogue },
    ),
  );

  const allTextJumpUrl = $derived(
    buildTextSearchUrl(
      {
        ...queryState,
        changelog: null,
        page: 1,
      },
      { changelogMode: false, hasChannelDialogue: hasDialogue },
    ),
  );

  const speakerDisplayValue = $derived(
    queryState.speaker_name ??
      (queryState.talk_role_id !== null ? `#${queryState.talk_role_id}` : ""),
  );

  function isPoolCollectionId(id: string): boolean {
    return id.startsWith("talk_type:") || id === "global_dialog" || id === "reminder";
  }

  function isPoolHit(item: CollectionSearchHit): boolean {
    return (
      item.collection_kind === "talk_type" ||
      item.collection_kind === "global_dialog" ||
      item.collection_kind === "reminder" ||
      (item.collection_id !== null &&
        item.collection_id !== undefined &&
        isPoolCollectionId(item.collection_id))
    );
  }

  const isActivePool = $derived(
    queryState.collection_id !== null && isPoolCollectionId(queryState.collection_id),
  );

  const containerFallbackLabel = $derived.by(() => {
    if (queryState.collection_id !== null) {
      return isPoolCollectionId(queryState.collection_id)
        ? getPoolLabel(queryState.collection_id, t)
        : queryState.collection_id;
    }
    if (queryState.chapter_id !== null) {
      return `${t.search.filters.matchKinds.chapter} #${queryState.chapter_id}`;
    }
    if (queryState.activity_id !== null) {
      return `${t.search.filters.matchKinds.activity} #${queryState.activity_id}`;
    }
    return "";
  });

  const containerDisplayValue = $derived(
    isActivePool && queryState.collection_id !== null
      ? getPoolLabel(queryState.collection_id, t)
      : (activeContainerLabel ?? containerFallbackLabel),
  );

  const activeChips = $derived.by<readonly FilterChip[]>(() => {
    const chips: FilterChip[] = [];
    const shownSources = isKeyMode ? queryState.text_sources.slice(0, 1) : queryState.text_sources;
    for (const src of shownSources) {
      chips.push({
        id: `source-${src}`,
        prefix: t.search.filters.textSources,
        value: src,
        valueLang: "en",
        label: `${t.search.filters.textSources}${colonSep}${src}`,
        onRemove: () => {
          onNavigate({
            ...queryState,
            text_sources: queryState.text_sources.filter((item) => item !== src),
            page: 1,
          });
        },
      });
    }

    if (isKeyMode) {
      return chips;
    }

    for (const rk of queryState.ref_kinds) {
      const refValue = t.search.filters.refKindLabels[rk];
      chips.push({
        id: `ref-${rk}`,
        prefix: t.search.filters.refKinds,
        value: refValue,
        label: `${t.search.filters.refKinds}${colonSep}${refValue}`,
        onRemove: () => {
          onNavigate({
            ...queryState,
            ref_kinds: queryState.ref_kinds.filter((item) => item !== rk),
            page: 1,
          });
        },
      });
    }

    if (queryState.first_seen_min !== null || queryState.first_seen_max !== null) {
      const kindLabel =
        queryState.first_seen_kind === "pair"
          ? t.search.filters.firstSeenPair
          : t.search.filters.firstSeenValue;
      const minLabel = queryState.first_seen_min ?? t.search.filters.anyVersion;
      const maxLabel = queryState.first_seen_max ?? t.search.filters.anyVersion;
      const rangeValue = `${minLabel} → ${maxLabel}`;
      chips.push({
        id: "version-range",
        prefix: kindLabel,
        value: rangeValue,
        label: `${kindLabel}${colonSep}${rangeValue}`,
        onRemove: () => {
          onNavigate({
            ...queryState,
            first_seen_kind: "value",
            first_seen_min: null,
            first_seen_max: null,
            page: 1,
          });
        },
      });
    }

    if (queryState.speaker_name !== null || queryState.talk_role_id !== null) {
      chips.push({
        id: "speaker",
        prefix: t.search.filters.speaker,
        value: speakerDisplayValue,
        valueLang: queryState.speaker_name !== null ? dataLang : "en",
        label: `${t.search.filters.speaker}${colonSep}${speakerDisplayValue}`,
        onRemove: () => {
          onNavigate({
            ...queryState,
            speaker_name: null,
            talk_role_id: null,
            page: 1,
          });
        },
      });
    }

    if (
      queryState.collection_id !== null ||
      queryState.chapter_id !== null ||
      queryState.activity_id !== null
    ) {
      chips.push({
        id: "container",
        prefix: t.search.filters.container,
        value: containerDisplayValue,
        valueLang: isActivePool ? undefined : activeContainerLabel !== null ? dataLang : undefined,
        label: `${t.search.filters.container}${colonSep}${containerDisplayValue}`,
        onRemove: () => {
          onNavigate({
            ...queryState,
            collection_id: null,
            chapter_id: null,
            activity_id: null,
            page: 1,
          });
        },
      });
    }

    if (queryState.excel_filename !== null) {
      chips.push({
        id: "excel",
        prefix: t.search.filters.excelFile,
        value: queryState.excel_filename,
        valueLang: "en",
        label: `${t.search.filters.excelFile}${colonSep}${queryState.excel_filename}`,
        onRemove: () => {
          onNavigate({
            ...queryState,
            excel_filename: null,
            page: 1,
          });
        },
      });
    }

    return chips;
  });

  function handleLocaleChange(nextLocale: Locale): void {
    if (nextLocale === queryState.locale) {
      return;
    }
    const nextSecondary: Locale | null =
      queryState.secondary_locale !== null ? (nextLocale === "CHS" ? "EN" : "CHS") : null;
    onNavigate({
      ...queryState,
      locale: nextLocale,
      secondary_locale: nextSecondary,
      case_sensitive: nextLocale === "CHS" ? false : queryState.case_sensitive,
      page: 1,
    });
  }

  function handleToggleSecondary(): void {
    onNavigate({
      ...queryState,
      secondary_locale: queryState.secondary_locale === null ? otherLocale : null,
    });
  }

  function handleToggleHistory(): void {
    onNavigate({
      ...queryState,
      include_history: !queryState.include_history,
      page: 1,
    });
  }

  function handleChangelogChange(next: ChangelogFilter): void {
    if ((queryState.changelog ?? "all") === next) {
      return;
    }
    onNavigate({
      ...queryState,
      changelog: next,
      page: 1,
    });
  }

  function handleSortChange(event: Event): void {
    const target = event.currentTarget as HTMLSelectElement;
    const nextSort = target.value as SearchSort;
    onNavigate({
      ...queryState,
      sort: nextSort,
      page: 1,
    });
  }

  function handleToggleTextSource(source: TextSource): void {
    const active = queryState.text_sources.includes(source);
    let nextSources: TextSource[];
    if (isKeyMode) {
      nextSources = active ? [] : [source];
    } else if (active) {
      nextSources = queryState.text_sources.filter((item) => item !== source);
    } else {
      const combined = new Set([...queryState.text_sources, source]);
      nextSources = TEXT_SOURCES.filter((item) => combined.has(item));
    }
    onNavigate({
      ...queryState,
      text_sources: nextSources,
      page: 1,
    });
  }

  function isRefKindDisabled(kind: RefKind): boolean {
    if (kind === "dialogue") {
      return !hasDialogue || excelActive;
    }
    if (kind === "excel") {
      return dialogueActive;
    }
    return dialogueActive || excelActive;
  }

  function handleToggleRefKind(kind: RefKind): void {
    if (isRefKindDisabled(kind)) {
      return;
    }
    const active = queryState.ref_kinds.includes(kind);
    let nextKinds: RefKind[];
    if (active) {
      nextKinds = queryState.ref_kinds.filter((item) => item !== kind);
    } else {
      const combined = new Set([...queryState.ref_kinds, kind]);
      nextKinds = REF_KINDS.filter((item) => combined.has(item));
    }
    onNavigate({
      ...queryState,
      ref_kinds: nextKinds,
      page: 1,
    });
  }

  function handleFirstSeenKindChange(nextKind: "pair" | "value"): void {
    if (queryState.first_seen_kind === nextKind) {
      return;
    }
    onNavigate({
      ...queryState,
      first_seen_kind: nextKind,
      page: 1,
    });
  }

  function handleVersionMinChange(event: Event): void {
    const target = event.currentTarget as HTMLSelectElement;
    const nextMin = target.value.length > 0 ? target.value : null;
    onNavigate({
      ...queryState,
      first_seen_min: nextMin,
      page: 1,
    });
  }

  function handleVersionMaxChange(event: Event): void {
    const target = event.currentTarget as HTMLSelectElement;
    const nextMax = target.value.length > 0 ? target.value : null;
    onNavigate({
      ...queryState,
      first_seen_max: nextMax,
      page: 1,
    });
  }

  function handleClearAllFilters(): void {
    onNavigate({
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

  async function fetchSpeakers(
    query: string,
    signal: AbortSignal,
  ): Promise<readonly SpeakerSummary[]> {
    const url = buildHelperUrl(
      "/_internal/autocomplete/speakers",
      { q: query, channel: queryState.channel, locale: queryState.locale, limit: 10 },
      bundle.short_sha,
    );
    const res = await fetch(url, { signal });
    if (!res.ok) {
      return [];
    }
    const data = (await res.json()) as SpeakerAutocompleteResponse;
    return data.items;
  }

  function getSpeakerKey(item: SpeakerSummary): string {
    return item.name;
  }

  function getSpeakerLabel(item: SpeakerSummary): string {
    return item.name;
  }

  function getSpeakerMeta(item: SpeakerSummary): string {
    const primary = item.line_count ?? 0;
    const override = item.override_line_count ?? 0;
    const title = item.title_line_count ?? 0;
    if (override === 0 && title === 0) {
      return primary > 0
        ? formatMessage(t.search.filters.speakerLines, {
            count: numberFormatter.format(primary),
          })
        : "";
    }
    const parts: string[] = [];
    if (primary > 0) {
      parts.push(
        formatMessage(t.search.filters.speakerSignalPrimary, {
          count: numberFormatter.format(primary),
        }),
      );
    }
    if (override > 0) {
      parts.push(
        formatMessage(t.search.filters.speakerSignalOverride, {
          count: numberFormatter.format(override),
        }),
      );
    }
    if (title > 0) {
      parts.push(
        formatMessage(t.search.filters.speakerSignalTitle, {
          count: numberFormatter.format(title),
        }),
      );
    }
    return parts.join(" · ");
  }

  function handleSelectSpeaker(item: SpeakerSummary): void {
    onNavigate({
      ...queryState,
      speaker_name: item.name,
      talk_role_id: null,
      ref_kinds: queryState.ref_kinds.filter((rk) => rk === "dialogue"),
      page: 1,
    });
  }

  function handleClearSpeaker(): void {
    if (queryState.speaker_name !== null || queryState.talk_role_id !== null) {
      onNavigate({
        ...queryState,
        speaker_name: null,
        talk_role_id: null,
        page: 1,
      });
    }
  }

  async function fetchCollections(
    query: string,
    signal: AbortSignal,
  ): Promise<readonly CollectionSearchHit[]> {
    const url = buildHelperUrl(
      "/_internal/autocomplete/collections",
      { q: query, channel: queryState.channel, locale: queryState.locale, limit: 10 },
      bundle.short_sha,
    );
    const res = await fetch(url, { signal });
    if (!res.ok) {
      return [];
    }
    const data = (await res.json()) as CollectionAutocompleteResponse;
    return data.items;
  }

  function getCollectionKey(item: CollectionSearchHit): string {
    if (item.match_kind === "collection") {
      return `collection:${item.collection_id ?? item.title ?? ""}`;
    }
    if (item.match_kind === "chapter") {
      return `chapter:${item.chapter_id ?? item.title ?? ""}`;
    }
    return `activity:${item.activity_id ?? item.title ?? ""}`;
  }

  function getCollectionLabel(item: CollectionSearchHit): string {
    if (item.match_kind === "chapter") {
      const label = [item.num, item.title]
        .filter((part): part is string => Boolean(part && part.trim().length > 0))
        .join(" ");
      if (label.length > 0) {
        return label;
      }
      if (item.chapter_id !== undefined && item.chapter_id !== null) {
        return formatMessage(t.dialogue.browse.untitledChapter, { id: item.chapter_id });
      }
      return "";
    }
    if (item.match_kind === "activity") {
      if (item.title && item.title.trim().length > 0) {
        return item.title.trim();
      }
      if (item.activity_id !== undefined && item.activity_id !== null) {
        return formatMessage(t.dialogue.browse.untitledActivity, { id: item.activity_id });
      }
      return "";
    }
    const targetId = item.collection_id ?? item.direct_collection_id ?? null;
    if (targetId !== null && isPoolHit(item)) {
      return getPoolLabel(targetId, t);
    }
    if (item.title && item.title.trim().length > 0) {
      return item.title.trim();
    }
    if (targetId !== null) {
      return formatMessage(t.dialogue.browse.untitledCollection, { id: targetId });
    }
    return "";
  }

  function getCollectionMeta(item: CollectionSearchHit): string {
    if (item.match_kind === "chapter") {
      return item.quest_family
        ? `${t.search.filters.matchKinds.chapter} · ${item.quest_family}`
        : t.search.filters.matchKinds.chapter;
    }
    if (item.match_kind === "activity") {
      return t.search.filters.matchKinds.activity;
    }
    const parts: string[] = [];
    if (item.collection_kind === "anecdote") {
      parts.push(t.dialogue.collectionKinds.anecdote);
    } else if (item.collection_kind === "activity_talk") {
      parts.push(t.dialogue.collectionKinds.activity_talk);
    } else if (item.quest_family) {
      parts.push(item.quest_family);
    } else if (!isPoolHit(item)) {
      parts.push(t.search.filters.matchKinds.collection);
    }
    if (item.parent_title) {
      parts.push(item.parent_title);
    }
    return parts.join(" · ") || item.collection_id || t.search.filters.matchKinds.collection;
  }

  function handleSelectCollection(item: CollectionSearchHit): void {
    const cleanedRefKinds = queryState.ref_kinds.filter((rk) => rk === "dialogue");
    if (item.match_kind === "collection" && item.collection_id) {
      onNavigate({
        ...queryState,
        collection_id: item.collection_id,
        chapter_id: null,
        activity_id: null,
        ref_kinds: cleanedRefKinds,
        page: 1,
      });
    } else if (
      item.match_kind === "chapter" &&
      item.chapter_id !== undefined &&
      item.chapter_id !== null
    ) {
      onNavigate({
        ...queryState,
        collection_id: null,
        chapter_id: item.chapter_id,
        activity_id: null,
        ref_kinds: cleanedRefKinds,
        page: 1,
      });
    } else if (
      item.match_kind === "activity" &&
      item.activity_id !== undefined &&
      item.activity_id !== null
    ) {
      onNavigate({
        ...queryState,
        collection_id: null,
        chapter_id: null,
        activity_id: item.activity_id,
        ref_kinds: cleanedRefKinds,
        page: 1,
      });
    }
  }

  function handleClearCollection(): void {
    if (
      queryState.collection_id !== null ||
      queryState.chapter_id !== null ||
      queryState.activity_id !== null
    ) {
      onNavigate({
        ...queryState,
        collection_id: null,
        chapter_id: null,
        activity_id: null,
        page: 1,
      });
    }
  }

  async function fetchExcelFiles(query: string, signal: AbortSignal): Promise<readonly string[]> {
    const url = buildHelperUrl(
      "/_internal/autocomplete/excel-files",
      { q: query, channel: queryState.channel, limit: 10 },
      bundle.short_sha,
    );
    const res = await fetch(url, { signal });
    if (!res.ok) {
      return [];
    }
    const data = (await res.json()) as ExcelFileAutocompleteResponse;
    return data.items;
  }

  function getExcelKey(item: string): string {
    return item;
  }

  function getExcelLabel(item: string): string {
    return item;
  }

  function handleSelectExcel(item: string): void {
    onNavigate({
      ...queryState,
      excel_filename: item,
      ref_kinds: queryState.ref_kinds.filter((rk) => rk === "excel"),
      page: 1,
    });
  }

  function handleClearExcel(): void {
    if (queryState.excel_filename !== null) {
      onNavigate({
        ...queryState,
        excel_filename: null,
        page: 1,
      });
    }
  }
</script>

<div class="flex flex-col gap-2.5">
  <div class="flex flex-wrap items-center gap-2">
    <LocaleSwitcher value={queryState.locale} onSelect={handleLocaleChange} />

    <SecondaryLocaleToggle
      counterpartLocale={otherLocale}
      active={queryState.secondary_locale !== null}
      onclick={handleToggleSecondary}
    />

    {#if changelogMode}
      <div
        role="group"
        aria-label={t.changelog.dialogue.changeFilterAriaLabel}
        class="inline-flex h-8 shrink-0 items-center gap-0.5 rounded-lg border border-border bg-surface-subtle p-0.5"
      >
        {#each CHANGELOG_OPTIONS as option (option)}
          <button
            type="button"
            aria-pressed={(queryState.changelog ?? "all") === option}
            onclick={() => handleChangelogChange(option)}
            class={cn(
              "inline-flex h-full items-center rounded-md px-2.5 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
              (queryState.changelog ?? "all") === option
                ? "bg-primary font-semibold text-primary-foreground"
                : "text-muted-foreground hover:bg-muted hover:text-foreground",
            )}
          >
            {t.search.changelogFilter[option]}
          </button>
        {/each}
      </div>

      <Link
        href={allTextJumpUrl}
        prefetch
        class="inline-flex h-8 items-center gap-1.5 rounded-lg border border-border bg-surface-subtle px-2.5 text-xs font-medium text-foreground transition-colors hover:border-primary/50 hover:bg-accent hover:text-accent-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
      >
        <Search class="size-3.5" aria-hidden="true" />
        <span>{t.search.searchInAllText}</span>
      </Link>
    {:else}
      <label
        for="filter-include-history"
        class="inline-flex h-8 cursor-pointer items-center gap-2 rounded-lg border border-border bg-card px-2.5 text-xs font-medium text-foreground transition-colors hover:bg-surface-subtle"
      >
        <input
          id="filter-include-history"
          type="checkbox"
          checked={queryState.include_history}
          onchange={handleToggleHistory}
          class="size-3.5 rounded-xs border-input accent-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        />
        <span>{t.search.includeHistory}</span>
      </label>

      {#if !isKeyMode}
        <Link
          href={changelogJumpUrl}
          prefetch
          class="inline-flex h-8 items-center gap-1.5 rounded-lg border border-border bg-surface-subtle px-2.5 text-xs font-medium text-foreground transition-colors hover:border-primary/50 hover:bg-accent hover:text-accent-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        >
          <FileDiff class="size-3.5" aria-hidden="true" />
          <span>{t.search.searchInChangelog}</span>
        </Link>
      {/if}
    {/if}

    <div class="ml-auto flex flex-wrap items-center gap-2">
      {#if !isKeyMode}
        <div class="inline-flex items-center gap-1.5">
          <label for="filter-sort" class="text-xs font-medium text-muted-foreground">
            {t.search.sortLabel}
          </label>
          <div class="relative inline-flex items-center">
            <select
              id="filter-sort"
              value={effectiveSort}
              onchange={handleSortChange}
              class="archival-select h-8 rounded-lg border border-input bg-card pr-7 pl-2.5 text-xs font-medium text-foreground transition-colors outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50"
            >
              {#each sortOptions as sortOption (sortOption)}
                <option value={sortOption}>{t.search.sorts[sortOption]}</option>
              {/each}
            </select>
            <ChevronDown
              class="pointer-events-none absolute right-2 size-3.5 text-muted-foreground"
              aria-hidden="true"
            />
          </div>
        </div>
      {/if}

      <button
        type="button"
        aria-expanded={trayOpen}
        aria-controls={trayOpen ? "search-filter-tray" : undefined}
        onclick={() => {
          trayOpen = !trayOpen;
        }}
        class={cn(
          "inline-flex h-8 items-center gap-1.5 rounded-lg border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring",
          trayOpen || activeFilterCount > 0
            ? "border-primary/40 bg-accent text-accent-foreground"
            : "border-border bg-card text-foreground hover:bg-muted",
        )}
      >
        <SlidersHorizontal class="size-3.5" aria-hidden="true" />
        <span>
          {activeFilterCount > 0
            ? formatMessage(t.search.filtersButtonCount, { count: activeFilterCount })
            : t.search.filtersButton}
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
          <span class="text-xs font-semibold text-foreground">{t.search.filters.textSources}</span>
          {#if isKeyMode}
            <span class="text-xs text-muted-foreground">
              {t.search.filters.textSourcesSingleHint}
            </span>
          {/if}
        </div>
        <div class="flex flex-wrap items-center gap-1.5">
          {#each TEXT_SOURCES as source (source)}
            {@const active = queryState.text_sources.includes(source)}
            {@const lagItem = laggingBySource.get(source) ?? null}
            <button
              type="button"
              aria-pressed={active}
              title={lagItem !== null
                ? formatLaggingTextSource(
                    lagItem,
                    t.search.filters.textSourceLabels,
                    t.search.filters.sourceLagItem,
                  )
                : undefined}
              onclick={() => handleToggleTextSource(source)}
              class={cn(
                "inline-flex h-7 items-center gap-1.5 rounded-md border px-2.5 font-mono text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                active
                  ? "border-primary bg-primary font-semibold text-primary-foreground"
                  : lagItem !== null
                    ? "border-warning-border/80 bg-card text-foreground hover:bg-muted"
                    : "border-border bg-card text-foreground hover:bg-muted",
              )}
            >
              <span lang="en">{source}</span>
              {#if lagItem !== null}
                <span
                  lang="en"
                  class="inline-flex items-center gap-1 rounded-full border border-warning-border bg-warning px-1.5 py-px text-[10px] leading-tight font-medium text-warning-foreground tabular-nums"
                >
                  <TriangleAlert class="size-2.5 shrink-0" aria-hidden="true" />
                  <span>{lagItem.version}</span>
                </span>
              {/if}
            </button>
          {/each}
        </div>
      </div>

      {#if !isKeyMode}
        <div class="grid gap-4 md:grid-cols-2">
          <div class="flex flex-col gap-2">
            <span class="text-xs font-semibold text-foreground">{t.search.filters.refKinds}</span>
            <div class="flex flex-wrap items-center gap-1.5">
              {#each REF_KINDS as kind (kind)}
                {@const disabled = isRefKindDisabled(kind)}
                {@const active = queryState.ref_kinds.includes(kind)}
                <button
                  type="button"
                  aria-pressed={active}
                  {disabled}
                  onclick={() => handleToggleRefKind(kind)}
                  class={cn(
                    "inline-flex h-7 items-center rounded-md border px-2.5 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                    disabled
                      ? "cursor-not-allowed border-disabled-pill-border bg-disabled-pill text-disabled-pill-foreground"
                      : active
                        ? "border-primary bg-primary font-semibold text-primary-foreground"
                        : "border-border bg-card text-foreground hover:bg-muted",
                  )}
                >
                  {t.search.filters.refKindLabels[kind]}
                </button>
              {/each}
            </div>
          </div>

          <div class="flex flex-col gap-2">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <span class="text-xs font-semibold text-foreground">
                {t.search.filters.firstSeen}
              </span>
              <div class="flex flex-wrap items-center gap-3 text-xs text-foreground">
                <label class="inline-flex cursor-pointer items-center gap-1.5">
                  <input
                    type="radio"
                    name="filter-first-seen-kind"
                    value="value"
                    checked={queryState.first_seen_kind === "value"}
                    onchange={() => handleFirstSeenKindChange("value")}
                    class="size-3.5 accent-primary"
                  />
                  <span>{t.search.filters.firstSeenValue}</span>
                </label>
                <label class="inline-flex cursor-pointer items-center gap-1.5">
                  <input
                    type="radio"
                    name="filter-first-seen-kind"
                    value="pair"
                    checked={queryState.first_seen_kind === "pair"}
                    onchange={() => handleFirstSeenKindChange("pair")}
                    class="size-3.5 accent-primary"
                  />
                  <span>{t.search.filters.firstSeenPair}</span>
                </label>
              </div>
            </div>

            <div class="grid grid-cols-2 gap-2">
              <div class="flex flex-col gap-1 text-xs">
                <label for="filter-version-min" class="text-muted-foreground">
                  {t.search.filters.versionMin}
                </label>
                <div class="relative flex items-center">
                  <select
                    id="filter-version-min"
                    value={queryState.first_seen_min ?? ""}
                    onchange={handleVersionMinChange}
                    class="archival-select h-8 w-full rounded-lg border border-input bg-card pr-7 pl-2.5 font-mono text-xs font-medium text-foreground transition-colors outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50"
                  >
                    <option value="">{t.search.filters.anyVersion}</option>
                    {#each availableVersions as ver (`${ver.channel}-${ver.label}`)}
                      <option value={ver.label}>{ver.label}</option>
                    {/each}
                  </select>
                  <ChevronDown
                    class="pointer-events-none absolute right-2 size-3.5 text-muted-foreground"
                    aria-hidden="true"
                  />
                </div>
              </div>

              <div class="flex flex-col gap-1 text-xs">
                <label for="filter-version-max" class="text-muted-foreground">
                  {t.search.filters.versionMax}
                </label>
                <div class="relative flex items-center">
                  <select
                    id="filter-version-max"
                    value={queryState.first_seen_max ?? ""}
                    onchange={handleVersionMaxChange}
                    class="archival-select h-8 w-full rounded-lg border border-input bg-card pr-7 pl-2.5 font-mono text-xs font-medium text-foreground transition-colors outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50"
                  >
                    <option value="">{t.search.filters.anyVersion}</option>
                    {#each availableVersions as ver (`${ver.channel}-${ver.label}`)}
                      <option value={ver.label}>{ver.label}</option>
                    {/each}
                  </select>
                  <ChevronDown
                    class="pointer-events-none absolute right-2 size-3.5 text-muted-foreground"
                    aria-hidden="true"
                  />
                </div>
              </div>
            </div>
          </div>
        </div>

        <div class="grid gap-4 md:grid-cols-3">
          <div class="flex flex-col gap-1">
            <AutocompleteInput
              id="filter-speaker-input"
              label={t.search.filters.speaker}
              placeholder={t.search.filters.speakerPlaceholder}
              value={speakerDisplayValue}
              optionLang={dataLang}
              disabled={dialogueControlsDisabled}
              fetchItems={fetchSpeakers}
              getItemKey={getSpeakerKey}
              getItemLabel={getSpeakerLabel}
              getItemMeta={getSpeakerMeta}
              onSelect={handleSelectSpeaker}
              onClear={handleClearSpeaker}
            />
            {#if dialogueDisabledReason !== null}
              <p class="text-xs text-muted-foreground">{dialogueDisabledReason}</p>
            {/if}
          </div>

          <div class="flex flex-col gap-1">
            <AutocompleteInput
              id="filter-container-input"
              label={t.search.filters.container}
              placeholder={t.search.filters.containerPlaceholder}
              value={containerDisplayValue}
              optionLang={dataLang}
              disabled={dialogueControlsDisabled}
              fetchItems={fetchCollections}
              getItemKey={getCollectionKey}
              getItemLabel={getCollectionLabel}
              getItemMeta={getCollectionMeta}
              onSelect={handleSelectCollection}
              onClear={handleClearCollection}
            />
            {#if dialogueDisabledReason !== null}
              <p class="text-xs text-muted-foreground">{dialogueDisabledReason}</p>
            {/if}
          </div>

          <div class="flex flex-col gap-1">
            <AutocompleteInput
              id="filter-excel-input"
              label={t.search.filters.excelFile}
              placeholder={t.search.filters.excelPlaceholder}
              value={queryState.excel_filename ?? ""}
              optionLang="en"
              disabled={excelControlDisabled}
              fetchItems={fetchExcelFiles}
              getItemKey={getExcelKey}
              getItemLabel={getExcelLabel}
              onSelect={handleSelectExcel}
              onClear={handleClearExcel}
            />
            {#if excelControlDisabled}
              <p class="text-xs text-muted-foreground">{t.search.filters.disabledByDialogue}</p>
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
          aria-label={formatMessage(t.search.filters.chipRemove, { label: chip.label })}
          onclick={chip.onRemove}
          class="inline-flex items-center gap-1 rounded-full border border-border bg-surface-subtle px-2.5 py-0.5 text-xs font-medium text-foreground transition-colors hover:border-primary/50 hover:bg-accent hover:text-accent-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        >
          <span>{chip.prefix}{colonSep}<span lang={chip.valueLang}>{chip.value}</span></span>
          <X class="size-3" aria-hidden="true" />
        </button>
      {/each}

      <Button variant="ghost" size="xs" onclick={handleClearAllFilters}>
        {t.search.clearAllFilters}
      </Button>
    </div>
  {/if}
</div>
