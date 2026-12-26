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

  type Chip = readonly [string, string, string, Partial<TextSearchQueryState>, string?];

  const CHANGELOG_OPTS: readonly ChangelogFilter[] = ["all", "added", "modified"];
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

  let p: Props = $props();
  let trayOpen = $state(false);

  const qs = $derived(p.state);
  const s = $derived(i18n.t.search);
  const f = $derived(s.filters);
  const dataLang = $derived(qs.locale === "EN" ? "en" : "zh-Hans");
  const colonSep = $derived(i18n.lang === "zh-Hans" ? "：" : ": ");
  const otherLocale = $derived<Locale>(qs.locale === "CHS" ? "EN" : "CHS");
  const isKeyMode = $derived(qs.mode === "key");
  const hasDialogue = $derived(channelHasDialogue(p.bundle, qs.channel));
  const laggingBySource = $derived(
    new Map(laggingTextSources(p.bundle, qs.channel).map((it) => [it.source, it])),
  );
  const activeCount = $derived(countActiveAdvancedFilters(qs));
  const dlgActive = $derived(hasDialogueFilters(qs));
  const excelActive = $derived(qs.excel_filename !== null);
  const dlgDisabled = $derived(!hasDialogue || excelActive);
  const dlgReason = $derived(
    !hasDialogue
      ? i18n.fmt(f.disabledInChannel, { channel: i18n.t.channels[qs.channel] })
      : excelActive
        ? f.disabledByExcel
        : null,
  );
  const hasSpeaker = $derived(qs.speaker_name !== null || qs.talk_role_id !== null);
  const hasContainer = $derived(
    qs.collection_id !== null || qs.chapter_id !== null || qs.activity_id !== null,
  );
  const sortOptions = $derived(
    (p.hasQuery ? (["relevance", ...BASE_SORTS] as const) : BASE_SORTS).map((value) => ({
      value,
      label: s.sorts[value],
    })),
  );
  const effectiveSort = $derived<SearchSort>(
    p.hasQuery ? (qs.sort ?? "relevance") : qs.sort && qs.sort !== "relevance" ? qs.sort : "newest",
  );
  const changelogOptions = $derived(
    CHANGELOG_OPTS.map((value) => ({ value, label: s.changelogFilter[value] })),
  );
  const versionOptions = $derived([
    { value: "", label: f.anyVersion },
    ...(qs.channel === "REL" ? p.versions.filter((v) => v.channel === "REL") : p.versions).map(
      (v) => ({ value: v.label, label: v.label }),
    ),
  ]);
  const modeJumpUrl = $derived(
    buildTextSearchUrl(
      {
        ...qs,
        include_history: p.changelogMode ? qs.include_history : false,
        changelog: p.changelogMode ? null : "all",
        page: 1,
      },
      { changelogMode: !p.changelogMode, hasChannelDialogue: hasDialogue },
    ),
  );
  const speakerValue = $derived(
    qs.speaker_name ?? (qs.talk_role_id !== null ? `#${qs.talk_role_id}` : ""),
  );
  const isActivePool = $derived(qs.collection_id !== null && isPoolCollectionId(qs.collection_id));
  const containerValue = $derived(
    isActivePool && qs.collection_id !== null
      ? getPoolLabel(qs.collection_id, i18n.t)
      : (p.activeContainerLabel ??
          qs.collection_id ??
          (qs.chapter_id !== null
            ? `${f.matchKinds.chapter} #${qs.chapter_id}`
            : qs.activity_id !== null
              ? `${f.matchKinds.activity} #${qs.activity_id}`
              : "")),
  );

  const patch = (overrides: Partial<TextSearchQueryState>, resetPage = true) =>
    p.onNavigate({ ...qs, ...overrides, ...(resetPage ? { page: 1 } : {}) });
  const isRefDisabled = (kind: RefKind) =>
    kind === "dialogue"
      ? !hasDialogue || excelActive
      : kind === "excel"
        ? dlgActive
        : dlgActive || excelActive;

  function toggleOrdered<T extends string>(
    cur: readonly T[],
    order: readonly T[],
    item: T,
    single = false,
  ): T[] {
    const on = cur.includes(item);
    if (single) return on ? [] : [item];
    if (on) return cur.filter((x) => x !== item);
    const set = new Set([...cur, item]);
    return order.filter((x) => set.has(x));
  }

  const activeChips = $derived.by<readonly Chip[]>(() => {
    const list: Chip[] = (isKeyMode ? qs.text_sources.slice(0, 1) : qs.text_sources).map((src) => [
      `source-${src}`,
      f.textSources,
      src,
      { text_sources: qs.text_sources.filter((x) => x !== src) },
      "en",
    ]);
    if (isKeyMode) return list;
    for (const rk of qs.ref_kinds)
      list.push([
        `ref-${rk}`,
        f.refKinds,
        f.refKindLabels[rk],
        { ref_kinds: qs.ref_kinds.filter((x) => x !== rk) },
      ]);
    if (qs.first_seen_min !== null || qs.first_seen_max !== null)
      list.push([
        "version-range",
        qs.first_seen_kind === "pair" ? f.firstSeenPair : f.firstSeenValue,
        `${qs.first_seen_min ?? f.anyVersion} → ${qs.first_seen_max ?? f.anyVersion}`,
        { first_seen_kind: "value", first_seen_min: null, first_seen_max: null },
      ]);
    if (hasSpeaker)
      list.push([
        "speaker",
        f.speaker,
        speakerValue,
        { speaker_name: null, talk_role_id: null },
        qs.speaker_name !== null ? dataLang : "en",
      ]);
    if (hasContainer)
      list.push([
        "container",
        f.container,
        containerValue,
        { collection_id: null, chapter_id: null, activity_id: null },
        !isActivePool && p.activeContainerLabel !== null ? dataLang : undefined,
      ]);
    if (qs.excel_filename !== null)
      list.push(["excel", f.excelFile, qs.excel_filename, { excel_filename: null }, "en"]);
    return list;
  });

  async function fetchAc<T>(
    ep: string,
    q: string,
    signal: AbortSignal,
    extra?: Record<string, string>,
  ): Promise<readonly T[]> {
    const res = await fetch(
      buildHelperUrl(
        `/_internal/autocomplete/${ep}`,
        { q, channel: qs.channel, limit: 10, ...extra },
        p.bundle.short_sha,
      ),
      { signal },
    );
    return res.ok ? ((await res.json()) as { readonly items: readonly T[] }).items : [];
  }

  const mapCol = (item: CollectionSearchHit) =>
    mapCollectionHit(item, i18n.t, { channel: qs.channel, locale: qs.locale });
  const getColMeta = (item: CollectionSearchHit) => {
    const m = mapCol(item);
    return (
      [m?.metaPrefix, m?.metaDataTitle, m?.metaCode].filter(Boolean).join(" · ") ||
      f.matchKinds.collection
    );
  };
  const selectCol = (it: CollectionSearchHit) => {
    const base = {
      collection_id: null,
      chapter_id: null,
      activity_id: null,
      ref_kinds: qs.ref_kinds.filter((rk) => rk === "dialogue"),
    };
    if (it.match_kind === "collection" && it.collection_id)
      patch({ ...base, collection_id: it.collection_id });
    else if (it.match_kind === "chapter" && it.chapter_id != null)
      patch({ ...base, chapter_id: it.chapter_id });
    else if (it.match_kind === "activity" && it.activity_id != null)
      patch({ ...base, activity_id: it.activity_id });
  };
</script>

{#snippet filterTray()}
  <div
    id="search-filter-tray"
    class="ui-panel-subtle flex flex-col gap-4 rounded-xl border-border p-4"
  >
    <div class="flex flex-col gap-2">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <span class="text-xs font-semibold text-foreground">{f.textSources}</span>
        {#if isKeyMode}<span class="text-xs text-muted-foreground">
            {f.textSourcesSingleHint}
          </span>{/if}
      </div>
      <div class="flex flex-wrap items-center gap-1.5">
        {#each TEXT_SOURCES as source (source)}
          {const active = $derived(qs.text_sources.includes(source))}
          {const lag = $derived(laggingBySource.get(source) ?? null)}
          <button
            type="button"
            aria-pressed={active}
            data-active={active ? "" : undefined}
            title={lag
              ? formatLaggingTextSource(lag, f.textSourceLabels, f.sourceLagItem)
              : undefined}
            onclick={() =>
              patch({
                text_sources: toggleOrdered(qs.text_sources, TEXT_SOURCES, source, isKeyMode),
              })}
            class={cn("ui-toggle-chip font-mono", !active && lag && "border-warning-border/80")}
          >
            <span lang="en">{source}</span>
            {#if lag}
              <StatusBadge tone="warn" size="xs" lang="en" class="leading-tight">
                <TriangleAlert class="size-2.5 shrink-0" aria-hidden="true" /><span>
                  {lag.version}
                </span>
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
              {const disabled = $derived(isRefDisabled(kind))}
              {const active = $derived(qs.ref_kinds.includes(kind))}
              <button
                type="button"
                aria-pressed={active}
                data-active={active && !disabled ? "" : undefined}
                {disabled}
                onclick={() =>
                  !disabled && patch({ ref_kinds: toggleOrdered(qs.ref_kinds, REF_KINDS, kind) })}
                class="ui-toggle-chip"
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
                    checked={qs.first_seen_kind === kind}
                    onchange={() => qs.first_seen_kind !== kind && patch({ first_seen_kind: kind })}
                    class="size-3.5 accent-primary"
                  />
                  <span>{label}</span>
                </label>
              {/each}
            </div>
          </div>
          <div class="grid grid-cols-2 gap-2">
            {#each [["min", f.versionMin, qs.first_seen_min], ["max", f.versionMax, qs.first_seen_max]] as const as [bound, label, val] (bound)}
              <div class="flex flex-col gap-1 text-xs">
                <label for={`filter-version-${bound}`} class="text-muted-foreground">{label}</label>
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
            value={speakerValue}
            optionLang={dataLang}
            disabled={dlgDisabled}
            fetchItems={(q, sig) =>
              fetchAc<SpeakerSummary>("speakers", q, sig, { locale: qs.locale })}
            getItemKey={(it) => it.name}
            getItemLabel={(it) => it.name}
            getItemMeta={(it) => formatSpeakerCountMeta(it, i18n.t, i18n.num)}
            onSelect={(it) =>
              patch({
                speaker_name: it.name,
                talk_role_id: null,
                ref_kinds: qs.ref_kinds.filter((rk) => rk === "dialogue"),
              })}
            onClear={() => hasSpeaker && patch({ speaker_name: null, talk_role_id: null })}
          />
          {#if dlgReason}<p class="text-xs text-muted-foreground">{dlgReason}</p>{/if}
        </div>

        <div class="flex flex-col gap-1">
          <AutocompleteInput
            id="filter-container-input"
            label={f.container}
            placeholder={f.containerPlaceholder}
            value={containerValue}
            optionLang={dataLang}
            disabled={dlgDisabled}
            fetchItems={(q, sig) =>
              fetchAc<CollectionSearchHit>("collections", q, sig, {
                locale: qs.locale,
                include_series: "0",
              })}
            getItemKey={(it) =>
              `${it.match_kind}:${it.collection_id ?? it.chapter_id ?? it.activity_id ?? it.title ?? ""}`}
            getItemLabel={(it) => mapCol(it)?.label ?? ""}
            getItemMeta={getColMeta}
            onSelect={selectCol}
            onClear={() =>
              hasContainer && patch({ collection_id: null, chapter_id: null, activity_id: null })}
          />
          {#if dlgReason}<p class="text-xs text-muted-foreground">{dlgReason}</p>{/if}
        </div>

        <div class="flex flex-col gap-1">
          <AutocompleteInput
            id="filter-excel-input"
            label={f.excelFile}
            placeholder={f.excelPlaceholder}
            value={qs.excel_filename ?? ""}
            optionLang="en"
            disabled={dlgActive}
            fetchItems={(q, sig) => fetchAc<string>("excel-files", q, sig)}
            getItemKey={(it) => it}
            getItemLabel={(it) => it}
            onSelect={(it) =>
              patch({ excel_filename: it, ref_kinds: qs.ref_kinds.filter((rk) => rk === "excel") })}
            onClear={() => excelActive && patch({ excel_filename: null })}
          />
          {#if dlgActive}<p class="text-xs text-muted-foreground">{f.disabledByDialogue}</p>{/if}
        </div>
      </div>
    {/if}
  </div>
{/snippet}

<div class="flex flex-col gap-2.5">
  <div class="flex flex-wrap items-center gap-2">
    <LocaleSwitcher
      value={qs.locale}
      onSelect={(locale) => {
        if (locale === qs.locale) return;
        patch({
          locale,
          secondary_locale: qs.secondary_locale !== null ? (locale === "CHS" ? "EN" : "CHS") : null,
          case_sensitive: locale === "CHS" ? false : qs.case_sensitive,
        });
      }}
    />
    <SecondaryLocaleToggle
      counterpartLocale={otherLocale}
      active={qs.secondary_locale !== null}
      onclick={() =>
        patch({ secondary_locale: qs.secondary_locale === null ? otherLocale : null }, false)}
    />

    {#if p.changelogMode}
      <SegmentedToggle
        options={changelogOptions}
        value={qs.changelog ?? "all"}
        onSelect={(changelog) => patch({ changelog })}
        ariaLabel={s.changelogFilterAriaLabel}
        size="md"
      />
    {:else}
      <label
        for="filter-include-history"
        class="ui-btn cursor-pointer gap-2 hover:bg-surface-subtle"
      >
        <input
          id="filter-include-history"
          type="checkbox"
          checked={qs.include_history}
          onchange={() => patch({ include_history: !qs.include_history })}
          class="size-3.5 rounded-xs border-input accent-primary focus-visible:outline-offset-2"
        />
        <span>{s.includeHistory}</span>
      </label>
    {/if}

    {#if p.changelogMode || !isKeyMode}
      <AppLink
        href={modeJumpUrl}
        prefetch
        data-variant="subtle"
        class="ui-btn border-border hover:border-primary/50 hover:bg-accent hover:text-accent-foreground"
      >
        {#if p.changelogMode}
          <Search class="size-3.5" aria-hidden="true" /><span>{s.searchInAllText}</span>
        {:else}
          <FileDiff class="size-3.5" aria-hidden="true" /><span>{s.searchInChangelog}</span>
        {/if}
      </AppLink>
    {/if}

    <div class="ml-auto flex flex-wrap items-center gap-2">
      {#if !isKeyMode}
        <div class="inline-flex items-center gap-1.5">
          <label for="filter-sort" class="ui-kicker">{s.sortLabel}</label>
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
        data-variant={trayOpen || activeCount > 0 ? "accent" : undefined}
        onclick={() => (trayOpen = !trayOpen)}
        class="ui-btn"
      >
        <SlidersHorizontal class="size-3.5" aria-hidden="true" />
        <span>
          {activeCount > 0
            ? i18n.fmt(s.filtersButtonCount, { count: activeCount })
            : s.filtersButton}
        </span>
      </button>
    </div>
  </div>

  {#if trayOpen}{@render filterTray()}{/if}

  {#if activeCount > 0}
    <div class="flex flex-wrap items-center gap-1.5">
      {#each activeChips as [id, prefix, value, clear, lang] (id)}
        <button
          type="button"
          aria-label={i18n.fmt(f.chipRemove, { label: `${prefix}${colonSep}${value}` })}
          onclick={() => patch(clear)}
          class="ui-pill h-auto gap-1 py-0.5 hover:border-primary/50 hover:bg-accent hover:text-accent-foreground"
        >
          <span>{prefix}{colonSep}<span {lang}>{value}</span></span>
          <X class="size-3" aria-hidden="true" />
        </button>
      {/each}
      <button
        type="button"
        data-size="xs"
        data-variant="ghost"
        onclick={() => patch(CLEAR_TEXT_FILTERS)}
        class="ui-btn"
      >
        {s.clearAllFilters}
      </button>
    </div>
  {/if}
</div>
