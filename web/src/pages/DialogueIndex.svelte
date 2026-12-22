<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import Archive from "@lucide/svelte/icons/archive";
  import ArrowRight from "@lucide/svelte/icons/arrow-right";
  import BookOpen from "@lucide/svelte/icons/book-open";
  import Calendar from "@lucide/svelte/icons/calendar";
  import Compass from "@lucide/svelte/icons/compass";
  import EyeOff from "@lucide/svelte/icons/eye-off";
  import Gamepad2 from "@lucide/svelte/icons/gamepad-2";
  import Layers from "@lucide/svelte/icons/layers";
  import ListChecks from "@lucide/svelte/icons/list-checks";
  import Search from "@lucide/svelte/icons/search";
  import Tag from "@lucide/svelte/icons/tag";
  import Users from "@lucide/svelte/icons/users";
  import Volume2 from "@lucide/svelte/icons/volume-2";
  import type { Attachment } from "svelte/attachments";

  import AppShell from "@/components/AppShell.svelte";
  import DialogueQuickJump from "@/components/dialogue/DialogueQuickJump.svelte";
  import PaginationBar from "@/components/search/PaginationBar.svelte";
  import { AppLink, LocaleSwitcher, SearchInput } from "@/components/shared";
  import { Badge } from "@/components/ui/badge";
  import { Button } from "@/components/ui/button";
  import type { DialogueIndexPageProps, DialogueIndexQueryState } from "@/generated/types";
  import {
    countDialogueChanges,
    filterModeCollections,
    matchesActivityQuery,
    matchesAnecdoteQuery,
    matchesChapterQuery,
    matchesQuestSeriesQuery,
    prepareFilterQuery,
  } from "@/lib/dialogue-filter.ts";
  import {
    buildDialogueActivityUrl,
    buildDialogueChapterUrl,
    buildDialogueCollectionUrl,
    buildDialogueIndexUrl,
    buildDialogueSeriesUrl,
    buildDialogueTagUrl,
    getChapterStyleLabel,
    getCollectionKindLabel,
    getKnownChapterStyleBadge,
    getPoolDescription,
    getPoolLabel,
    getQuestFamilyLabel,
    getQuestTagLabel,
    matchesDialogueChangeFilter,
    type DialogueChangeFilter,
    type DialogueModeSub,
    type DialogueQuestsView,
    type DialogueTab,
    type QuestFamily,
  } from "@/lib/dialogue-url.ts";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import { replaceInertiaUrlState } from "@/lib/inertia-history.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  const CHAPTER_FAMILIES: readonly QuestFamily[] = ["AQ", "LQ", "EQ", "WQ"];
  const QUEST_FAMILIES: readonly QuestFamily[] = ["AQ", "LQ", "EQ", "WQ", "IQ"];
  const MODE_SUBS: readonly DialogueModeSub[] = ["homeworld", "gcg", "role_combat"];
  const LQ_STYLES: readonly string[] = [
    "CHAPTER_STYLE_TYPE_PERSONALLINE",
    "CHAPTER_STYLE_TYPE_COOP_QUEST",
    "CHAPTER_STYLE_TYPE_TRIBAL",
  ];
  const URL_SYNC_DEBOUNCE_MS = 250;

  let {
    bundle,
    supported_locales,
    state: queryState,
    counts,
    filter_counts,
    quest_tags,
    chapters,
    quests_page,
    quest_series = [],
    activities,
    anecdotes,
    collections = [],
    collections_page = null,
    pools,
  }: DialogueIndexPageProps = $props();

  const activeQuestsView = $derived<DialogueQuestsView>(
    queryState.tab === "quests" && queryState.quests_view === "series" ? "series" : "quests",
  );
  const isSeriesBrowseMode = $derived(queryState.tab === "quests" && activeQuestsView === "series");
  const isServerPaginatedTab = $derived(
    (queryState.tab === "quests" && !isSeriesBrowseMode) || queryState.tab === "npc",
  );
  const isClientFilterTab = $derived(
    queryState.tab === "chapters" ||
      isSeriesBrowseMode ||
      queryState.tab === "events" ||
      queryState.tab === "anecdotes" ||
      queryState.tab === "modes",
  );

  let selectedModeSub = $derived.by<DialogueModeSub | null>(() => {
    void queryState.channel;
    void queryState.tab;
    void queryState.locale;
    return queryState.tab === "modes" &&
      (queryState.sub === "homeworld" ||
        queryState.sub === "gcg" ||
        queryState.sub === "role_combat")
      ? queryState.sub
      : null;
  });

  let localFilter = $derived.by(() => {
    void queryState.channel;
    void queryState.tab;
    void queryState.sub;
    void queryState.quests_view;
    void queryState.locale;
    return queryState.q;
  });
  let selectedChange = $derived.by<DialogueChangeFilter>(() => {
    void queryState.channel;
    void queryState.tab;
    void queryState.sub;
    void queryState.quests_view;
    void queryState.locale;
    return queryState.change ?? "all";
  });
  let selectedChapterFamily = $derived<QuestFamily | null>(queryState.quest_family);
  let selectedSeriesFamily = $derived.by<QuestFamily | null>(() => {
    void queryState.channel;
    void queryState.tab;
    void queryState.quests_view;
    void queryState.locale;
    return queryState.quest_family;
  });
  let selectedArc = $derived<string | null>(queryState.arc);
  let selectedStyle = $derived<string | null>(queryState.chapter_style);
  let questSearchInput = $derived(queryState.q);
  let npcSearchInput = $derived.by(() => {
    void queryState.channel;
    void queryState.tab;
    void queryState.sub;
    void queryState.locale;
    return queryState.q;
  });

  let urlSyncTimer: ReturnType<typeof setTimeout> | null = null;

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const dataLang = $derived(queryState.locale === "CHS" ? "zh-Hans" : "en");
  const numberFormatter = $derived(new Intl.NumberFormat(uiLang));
  const toVersion = $derived(
    queryState.channel === "BETA" ? bundle.latest_beta : bundle.latest_rel,
  );
  const quickJumpQuestTags = $derived(quest_tags.map((item) => item.tag));

  function formatCount(n: number): string {
    return numberFormatter.format(n);
  }

  function clearPendingUrlSync(): void {
    if (urlSyncTimer !== null) {
      clearTimeout(urlSyncTimer);
      urlSyncTimer = null;
    }
  }

  const urlSyncCleanupAttachment: Attachment = () => {
    void queryState.channel;
    void queryState.tab;
    void queryState.sub;
    void queryState.locale;
    return () => {
      clearPendingUrlSync();
    };
  };

  const aqArcs = $derived.by<readonly string[]>(() => {
    const out: string[] = [];
    for (const ch of chapters) {
      if (ch.quest_family === "AQ" && ch.image_title && !out.includes(ch.image_title)) {
        out.push(ch.image_title);
      }
    }
    return out;
  });

  const preparedLocalFilter = $derived(prepareFilterQuery(localFilter));

  const baseFilteredChapters = $derived.by(() => {
    return chapters.filter((ch) => {
      if (selectedChapterFamily !== null && ch.quest_family !== selectedChapterFamily) {
        return false;
      }
      if (
        selectedChapterFamily === "AQ" &&
        selectedArc !== null &&
        ch.image_title !== selectedArc
      ) {
        return false;
      }
      if (
        selectedChapterFamily === "LQ" &&
        selectedStyle !== null &&
        ch.chapter_style !== selectedStyle
      ) {
        return false;
      }
      return matchesChapterQuery(ch, preparedLocalFilter);
    });
  });

  const baseFilteredActivities = $derived(
    activities.filter((act) => matchesActivityQuery(act, preparedLocalFilter)),
  );

  const baseFilteredAnecdotes = $derived(
    anecdotes.filter((item) => matchesAnecdoteQuery(item, preparedLocalFilter)),
  );

  const baseFilteredCollections = $derived(
    filterModeCollections(collections, selectedModeSub, preparedLocalFilter),
  );

  const baseFilteredQuestSeries = $derived.by(() => {
    return quest_series.filter((item) => {
      if (
        selectedSeriesFamily !== null &&
        !(item.quest_families ?? []).includes(selectedSeriesFamily)
      ) {
        return false;
      }
      return matchesQuestSeriesQuery(item, preparedLocalFilter);
    });
  });

  const activeChangeCounts = $derived.by(() => {
    if (isServerPaginatedTab) {
      return {
        changed: filter_counts?.changed ?? 0,
        new: filter_counts?.new ?? 0,
      };
    }
    if (queryState.tab === "chapters") {
      return countDialogueChanges(baseFilteredChapters);
    }
    if (isSeriesBrowseMode) {
      return countDialogueChanges(baseFilteredQuestSeries);
    }
    if (queryState.tab === "events") {
      return countDialogueChanges(baseFilteredActivities);
    }
    if (queryState.tab === "anecdotes") {
      return countDialogueChanges(baseFilteredAnecdotes);
    }
    if (queryState.tab === "modes") {
      return countDialogueChanges(baseFilteredCollections);
    }
    if (queryState.tab === "tags") {
      return countDialogueChanges(quest_tags);
    }
    return countDialogueChanges(pools);
  });
  const tabChangedCount = $derived(activeChangeCounts.changed);
  const tabNewCount = $derived(activeChangeCounts.new);
  const effectiveChange = $derived.by<DialogueChangeFilter>(() => {
    if (toVersion === null) {
      return "all";
    }
    if (isServerPaginatedTab) {
      return queryState.change ?? "all";
    }
    return selectedChange;
  });
  const showChangeFilterGroup = $derived(
    toVersion !== null && (tabChangedCount > 0 || tabNewCount > 0 || effectiveChange !== "all"),
  );

  const filteredChapters = $derived(
    baseFilteredChapters.filter((ch) =>
      matchesDialogueChangeFilter(ch.changelog_status, effectiveChange),
    ),
  );

  const filteredQuestTags = $derived(
    quest_tags.filter((tagItem) =>
      matchesDialogueChangeFilter(tagItem.changelog_status, effectiveChange),
    ),
  );

  const filteredActivities = $derived(
    baseFilteredActivities.filter((act) =>
      matchesDialogueChangeFilter(act.changelog_status, effectiveChange),
    ),
  );

  const filteredAnecdotes = $derived(
    baseFilteredAnecdotes.filter((item) =>
      matchesDialogueChangeFilter(item.changelog_status, effectiveChange),
    ),
  );

  const filteredCollections = $derived(
    baseFilteredCollections.filter((item) =>
      matchesDialogueChangeFilter(item.changelog_status, effectiveChange),
    ),
  );

  const filteredPools = $derived(
    pools.filter((pool) => matchesDialogueChangeFilter(pool.changelog_status, effectiveChange)),
  );

  const filteredQuestSeries = $derived(
    baseFilteredQuestSeries.filter((item) =>
      matchesDialogueChangeFilter(item.changelog_status, effectiveChange),
    ),
  );

  const hasActiveChapterFilters = $derived(
    localFilter.trim().length > 0 ||
      selectedChapterFamily !== null ||
      selectedArc !== null ||
      selectedStyle !== null ||
      effectiveChange !== "all",
  );
  const hasActiveSeriesFilters = $derived(
    localFilter.trim().length > 0 || selectedSeriesFamily !== null || effectiveChange !== "all",
  );
  const hasActiveQuestFilters = $derived(
    queryState.q.trim().length > 0 ||
      questSearchInput.trim().length > 0 ||
      queryState.quest_family !== null ||
      effectiveChange !== "all",
  );
  const hasActiveNpcFilters = $derived(
    queryState.q.trim().length > 0 || npcSearchInput.trim().length > 0 || effectiveChange !== "all",
  );
  const hasActiveTagFilters = $derived(effectiveChange !== "all");
  const hasActiveEventFilters = $derived(
    localFilter.trim().length > 0 || effectiveChange !== "all",
  );
  const hasActiveAnecdoteFilters = $derived(
    localFilter.trim().length > 0 || effectiveChange !== "all",
  );
  const hasActiveModeFilters = $derived(
    localFilter.trim().length > 0 || selectedModeSub !== null || effectiveChange !== "all",
  );
  const hasActivePoolFilters = $derived(effectiveChange !== "all");

  const modesTotalCount = $derived(
    (counts.homeworld ?? 0) + (counts.gcg ?? 0) + (counts.role_combat ?? 0),
  );

  const tabItems = $derived<
    readonly { readonly id: DialogueTab; readonly label: string; readonly count: number }[]
  >([
    { id: "chapters", label: t.dialogue.tabs.chapters, count: counts.chapters },
    { id: "quests", label: t.dialogue.tabs.quests, count: counts.quests },
    {
      id: "tags",
      label: t.dialogue.tabs.tags,
      count: counts.quest_tags ?? quest_tags.length,
    },
    { id: "events", label: t.dialogue.tabs.events, count: counts.activities },
    { id: "anecdotes", label: t.dialogue.tabs.anecdotes, count: counts.anecdotes },
    { id: "modes", label: t.dialogue.tabs.modes, count: modesTotalCount },
    { id: "npc", label: t.dialogue.tabs.npc, count: counts.npc ?? 0 },
    { id: "pools", label: t.dialogue.tabs.pools, count: counts.pools },
  ]);

  const modeSubItems = $derived<
    readonly { readonly id: DialogueModeSub; readonly label: string; readonly count: number }[]
  >(
    MODE_SUBS.map((id) => ({
      id,
      label: t.dialogue.subTabs[id],
      count:
        id === "homeworld"
          ? (counts.homeworld ?? 0)
          : id === "gcg"
            ? (counts.gcg ?? 0)
            : (counts.role_combat ?? 0),
    })),
  );

  const modeFilterPlaceholder = $derived(
    selectedModeSub === "homeworld"
      ? t.dialogue.browse.filterHomeworldPlaceholder
      : selectedModeSub === "gcg"
        ? t.dialogue.browse.filterGcgPlaceholder
        : selectedModeSub === "role_combat"
          ? t.dialogue.browse.filterRoleCombatPlaceholder
          : t.dialogue.browse.filterModesPlaceholder,
  );

  const questRangeText = $derived.by(() => {
    const items = quests_page?.quests ?? [];
    if (quests_page === null || quests_page.total === 0) {
      return formatMessage(t.dialogue.browse.summaryCount, { count: formatCount(0) });
    }
    const start = quests_page.offset + 1;
    const end = quests_page.offset + items.length;
    return formatMessage(t.dialogue.browse.summaryRange, {
      start: formatCount(start),
      end: formatCount(end),
      total: formatCount(quests_page.total),
    });
  });

  const npcRangeText = $derived.by(() => {
    const items = collections_page?.items ?? [];
    if (collections_page === null || collections_page.total === 0) {
      return formatMessage(t.dialogue.browse.summaryCount, { count: formatCount(0) });
    }
    const offset = (collections_page.page - 1) * collections_page.limit;
    const start = offset + 1;
    const end = offset + items.length;
    return formatMessage(t.dialogue.browse.summaryRange, {
      start: formatCount(start),
      end: formatCount(end),
      total: formatCount(collections_page.total),
    });
  });

  function syncClientTabUrl(nextChange: DialogueChangeFilter = selectedChange): void {
    if (typeof window === "undefined" || isServerPaginatedTab) {
      return;
    }
    const nextState: DialogueIndexQueryState = {
      ...queryState,
      channel: queryState.channel,
      sub: queryState.tab === "modes" ? selectedModeSub : null,
      quests_view: queryState.tab === "quests" ? activeQuestsView : "quests",
      quest_family:
        queryState.tab === "chapters"
          ? selectedChapterFamily
          : isSeriesBrowseMode
            ? selectedSeriesFamily
            : null,
      chapter_style:
        queryState.tab === "chapters" && selectedChapterFamily === "LQ" ? selectedStyle : null,
      arc: queryState.tab === "chapters" && selectedChapterFamily === "AQ" ? selectedArc : null,
      q: isClientFilterTab ? localFilter.trim() : "",
      change: nextChange,
    };
    const nextUrl = buildDialogueIndexUrl(nextState);
    replaceInertiaUrlState(nextUrl, nextState);
  }

  function syncClientTabUrlImmediate(nextChange: DialogueChangeFilter = selectedChange): void {
    clearPendingUrlSync();
    syncClientTabUrl(nextChange);
  }

  function scheduleSyncClientTabUrl(): void {
    clearPendingUrlSync();
    urlSyncTimer = setTimeout(() => {
      urlSyncTimer = null;
      syncClientTabUrl();
    }, URL_SYNC_DEBOUNCE_MS);
  }

  function selectChangeFilter(nextChange: DialogueChangeFilter): void {
    if (queryState.tab === "quests" && !isSeriesBrowseMode) {
      if (nextChange === (queryState.change ?? "all")) {
        return;
      }
      navigateQuests({ change: nextChange, page: 1 });
      return;
    }
    if (queryState.tab === "npc") {
      if (nextChange === (queryState.change ?? "all")) {
        return;
      }
      navigateNpc({ change: nextChange, page: 1 });
      return;
    }
    selectedChange = nextChange;
    syncClientTabUrlImmediate(nextChange);
  }

  function switchChannel(next: Channel): void {
    if (next === queryState.channel) {
      return;
    }
    clearPendingUrlSync();
    router.get(
      buildDialogueIndexUrl({
        ...queryState,
        channel: next,
        sub: queryState.tab === "modes" ? selectedModeSub : null,
        quests_view: queryState.tab === "quests" ? activeQuestsView : "quests",
        quest_family:
          queryState.tab === "chapters"
            ? selectedChapterFamily
            : isSeriesBrowseMode
              ? selectedSeriesFamily
              : queryState.quest_family,
        chapter_style:
          queryState.tab === "chapters" && selectedChapterFamily === "LQ" ? selectedStyle : null,
        arc: queryState.tab === "chapters" && selectedChapterFamily === "AQ" ? selectedArc : null,
        q:
          queryState.tab === "quests" && !isSeriesBrowseMode
            ? questSearchInput.trim()
            : queryState.tab === "npc"
              ? npcSearchInput.trim()
              : isClientFilterTab
                ? localFilter.trim()
                : "",
        change: effectiveChange,
        page: 1,
      }),
    );
  }

  function switchLocale(next: Locale): void {
    if (next === queryState.locale) {
      return;
    }
    clearPendingUrlSync();
    router.get(
      buildDialogueIndexUrl({
        ...queryState,
        locale: next,
        sub: queryState.tab === "modes" ? selectedModeSub : null,
        quests_view: queryState.tab === "quests" ? activeQuestsView : "quests",
        quest_family:
          queryState.tab === "chapters"
            ? selectedChapterFamily
            : isSeriesBrowseMode
              ? selectedSeriesFamily
              : queryState.quest_family,
        chapter_style:
          queryState.tab === "chapters" && selectedChapterFamily === "LQ" ? selectedStyle : null,
        arc: null,
        q:
          queryState.tab === "quests" && !isSeriesBrowseMode
            ? questSearchInput.trim()
            : queryState.tab === "npc"
              ? npcSearchInput.trim()
              : isClientFilterTab
                ? localFilter.trim()
                : "",
        change: effectiveChange,
        page: 1,
      }),
    );
  }

  function navigateQuests(overrides: Partial<DialogueIndexPageProps["state"]>): void {
    clearPendingUrlSync();
    router.get(
      buildDialogueIndexUrl({
        ...queryState,
        tab: "quests",
        ...overrides,
      }),
    );
  }

  function navigateNpc(overrides: Partial<DialogueIndexPageProps["state"]>): void {
    clearPendingUrlSync();
    router.get(
      buildDialogueIndexUrl({
        ...queryState,
        tab: "npc",
        sub: null,
        ...overrides,
      }),
    );
  }

  function handleQuestSearchSubmit(event: SubmitEvent): void {
    event.preventDefault();
    navigateQuests({ q: questSearchInput.trim(), page: 1 });
  }

  function clearQuestSearch(): void {
    questSearchInput = "";
    if (queryState.q.length > 0) {
      navigateQuests({ q: "", page: 1 });
    }
  }

  function handleNpcSearchSubmit(event: SubmitEvent): void {
    event.preventDefault();
    navigateNpc({ q: npcSearchInput.trim(), page: 1 });
  }

  function clearNpcSearch(): void {
    npcSearchInput = "";
    if (queryState.q.length > 0) {
      navigateNpc({ q: "", page: 1 });
    }
  }

  function clearNpcFilters(): void {
    npcSearchInput = "";
    navigateNpc({ q: "", change: "all", page: 1 });
  }

  function clearChapterFilters(): void {
    localFilter = "";
    selectedChapterFamily = null;
    selectedArc = null;
    selectedStyle = null;
    selectedChange = "all";
    syncClientTabUrlImmediate("all");
  }

  function clearModeFilters(): void {
    localFilter = "";
    selectedModeSub = null;
    selectedChange = "all";
    syncClientTabUrlImmediate("all");
  }

  function clearQuestFilters(): void {
    questSearchInput = "";
    navigateQuests({ q: "", quest_family: null, change: "all", page: 1 });
  }

  function clearSeriesFilters(): void {
    localFilter = "";
    selectedSeriesFamily = null;
    selectedChange = "all";
    syncClientTabUrlImmediate("all");
  }

  function formatChapterQuestSubtitle(
    chapterTitle: string | null | undefined,
    questTitles: readonly string[] | undefined,
  ): string | null {
    const cleaned = (questTitles ?? [])
      .map((item) => item.trim())
      .filter((item) => item.length > 0);
    if (cleaned.length === 0) {
      return null;
    }
    if (cleaned.length === 1 && cleaned[0] === (chapterTitle ?? "").trim()) {
      return null;
    }
    return cleaned.join(" · ");
  }

  function clearClientSearchAndChange(): void {
    localFilter = "";
    selectedChange = "all";
    syncClientTabUrlImmediate("all");
  }

  function clearChangeOnly(): void {
    selectChangeFilter("all");
  }
</script>

{#snippet renderChangeFilterPills()}
  {#if showChangeFilterGroup}
    <div
      role="group"
      aria-label={t.dialogue.browse.changeFilterGroupLabel}
      class="flex shrink-0 flex-wrap items-center gap-1"
    >
      <button
        type="button"
        aria-pressed={effectiveChange === "all"}
        onclick={() => selectChangeFilter("all")}
        class={cn(
          "inline-flex h-7 items-center rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
          effectiveChange === "all"
            ? "border-primary bg-primary text-primary-foreground"
            : "border-border bg-surface-subtle text-foreground hover:bg-muted",
        )}
      >
        {t.dialogue.browse.filterAll}
      </button>

      {#if toVersion !== null && (tabChangedCount > 0 || effectiveChange === "changed")}
        <button
          type="button"
          aria-pressed={effectiveChange === "changed"}
          onclick={() => selectChangeFilter("changed")}
          class={cn(
            "inline-flex h-7 items-center gap-1.5 rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
            effectiveChange === "changed"
              ? "border-diff-mod-border bg-diff-mod font-semibold text-diff-mod-foreground"
              : "border-border bg-surface-subtle text-foreground hover:bg-muted",
          )}
        >
          <span>
            {queryState.channel === "BETA"
              ? t.dialogue.browse.filterBetaChanged
              : formatMessage(t.dialogue.browse.filterChanged, { to: toVersion })}
          </span>
          <span class="font-mono text-[10px] tabular-nums opacity-80">
            {formatCount(tabChangedCount)}
          </span>
        </button>
      {/if}

      {#if toVersion !== null && (tabNewCount > 0 || effectiveChange === "new")}
        <button
          type="button"
          aria-pressed={effectiveChange === "new"}
          onclick={() => selectChangeFilter("new")}
          class={cn(
            "inline-flex h-7 items-center gap-1.5 rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
            effectiveChange === "new"
              ? "border-diff-add-border bg-diff-add font-semibold text-diff-add-foreground"
              : "border-border bg-surface-subtle text-foreground hover:bg-muted",
          )}
        >
          <span>
            {queryState.channel === "BETA"
              ? t.dialogue.browse.filterBetaNew
              : formatMessage(t.dialogue.browse.filterNew, { to: toVersion })}
          </span>
          <span class="font-mono text-[10px] tabular-nums opacity-80">
            {formatCount(tabNewCount)}
          </span>
        </button>
      {/if}
    </div>
  {/if}
{/snippet}

{#snippet renderStatusBadge(status: "changed" | "new" | null | undefined)}
  {#if status === "new"}
    <span
      class="inline-flex shrink-0 items-center rounded-full border border-diff-add-border bg-diff-add px-1.5 py-px text-[10px] font-medium text-diff-add-foreground"
    >
      {t.dialogue.browse.statusNewBadge}
    </span>
  {:else if status === "changed"}
    <span
      class="inline-flex shrink-0 items-center rounded-full border border-diff-mod-border bg-diff-mod px-1.5 py-px text-[10px] font-medium text-diff-mod-foreground"
    >
      {t.dialogue.browse.statusChangedBadge}
    </span>
  {/if}
{/snippet}

{#snippet renderEmptyState(hasActiveFilters: boolean, onClear: () => void)}
  <div
    class="flex flex-col items-center gap-2.5 rounded-xl border border-dashed border-border bg-card/50 px-6 py-10 text-center text-sm text-muted-foreground"
  >
    <p>{t.dialogue.browse.emptyResults}</p>
    {#if hasActiveFilters}
      <Button variant="outline" size="sm" onclick={onClear}>
        {t.dialogue.browse.clearFilters}
      </Button>
    {/if}
  </div>
{/snippet}

<svelte:head>
  <title>{t.dialogue.pageTitle} — {t.siteName}</title>
</svelte:head>

<AppShell
  {bundle}
  channel={queryState.channel}
  locale={queryState.locale}
  activeNav="dialogue"
  requiresDialogue={true}
  onChannelSwitch={switchChannel}
>
  <div {@attach urlSyncCleanupAttachment} class="flex flex-col gap-4">
    <div class="flex flex-col gap-3">
      <div
        class="flex min-h-8.5 flex-wrap items-center justify-between gap-2.5 sm:flex-nowrap sm:gap-3"
      >
        <h1 class="shrink-0 text-xl font-semibold tracking-tight">{t.dialogue.heading}</h1>

        <div class="flex w-full items-center gap-2 sm:w-auto sm:justify-end">
          <DialogueQuickJump
            channel={queryState.channel}
            locale={queryState.locale}
            shortSha={bundle.short_sha}
            compact={true}
            enableSlashShortcut={true}
            questTags={quickJumpQuestTags}
            class="min-w-0 flex-1 sm:w-72 sm:flex-none md:w-80 lg:w-96"
          />
          <LocaleSwitcher
            locales={supported_locales}
            value={queryState.locale}
            onSelect={switchLocale}
          />
        </div>
      </div>

      <nav
        aria-label={t.dialogue.tabsAriaLabel}
        class="-mb-px flex items-center gap-1 overflow-x-auto border-b border-border"
      >
        {#each tabItems as tab (tab.id)}
          {const active = $derived(queryState.tab === tab.id)}
          <AppLink
            href={buildDialogueIndexUrl({
              channel: queryState.channel,
              tab: tab.id,
              locale: queryState.locale,
            })}
            prefetch
            aria-current={active ? "page" : undefined}
            class={cn(
              "inline-flex shrink-0 items-center gap-2 border-b-2 px-3 py-2 text-sm transition-colors focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring",
              active
                ? "border-primary font-semibold text-foreground"
                : "border-transparent font-medium text-muted-foreground hover:text-foreground",
            )}
          >
            {#if tab.id === "chapters"}
              <BookOpen class="size-4" aria-hidden="true" />
            {:else if tab.id === "quests"}
              <ListChecks class="size-4" aria-hidden="true" />
            {:else if tab.id === "tags"}
              <Tag class="size-4" aria-hidden="true" />
            {:else if tab.id === "events"}
              <Calendar class="size-4" aria-hidden="true" />
            {:else if tab.id === "anecdotes"}
              <Compass class="size-4" aria-hidden="true" />
            {:else if tab.id === "modes"}
              <Gamepad2 class="size-4" aria-hidden="true" />
            {:else if tab.id === "npc"}
              <Users class="size-4" aria-hidden="true" />
            {:else}
              <Archive class="size-4" aria-hidden="true" />
            {/if}
            <span>{tab.label}</span>
            <span
              class="rounded-full bg-surface-subtle px-2 py-0.5 font-mono text-xs text-muted-foreground"
            >
              {formatCount(tab.count)}
            </span>
          </AppLink>
        {/each}
      </nav>
    </div>

    {#if queryState.tab === "chapters"}
      <section class="flex flex-col gap-4">
        <search class="flex flex-col gap-3 rounded-xl border border-border bg-card p-3.5">
          <div class="flex flex-col gap-2.5 lg:flex-row lg:items-center">
            <SearchInput
              bind:value={localFilter}
              oninput={() => scheduleSyncClientTabUrl()}
              onclear={() => syncClientTabUrlImmediate()}
              placeholder={t.dialogue.browse.filterChaptersPlaceholder}
              ariaLabel={t.dialogue.browse.filterChaptersPlaceholder}
              surface="background"
              class="flex-1"
            />
            {@render renderChangeFilterPills()}
          </div>

          <div class="flex flex-wrap items-center gap-1.5 border-t border-border-subtle pt-2.5">
            <button
              type="button"
              aria-pressed={selectedChapterFamily === null}
              onclick={() => {
                selectedChapterFamily = null;
                selectedArc = null;
                selectedStyle = null;
                syncClientTabUrlImmediate();
              }}
              class={cn(
                "inline-flex h-7 items-center rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                selectedChapterFamily === null
                  ? "border-primary bg-primary text-primary-foreground"
                  : "border-border bg-surface-subtle text-foreground hover:bg-muted",
              )}
            >
              {t.dialogue.families.all}
            </button>
            {#each CHAPTER_FAMILIES as fam (fam)}
              <button
                type="button"
                aria-pressed={selectedChapterFamily === fam}
                onclick={() => {
                  selectedChapterFamily = fam;
                  selectedArc = null;
                  selectedStyle = null;
                  syncClientTabUrlImmediate();
                }}
                class={cn(
                  "inline-flex h-7 items-center gap-1.5 rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                  selectedChapterFamily === fam
                    ? "border-primary bg-primary text-primary-foreground"
                    : "border-border bg-surface-subtle text-foreground hover:bg-muted",
                )}
              >
                <span>{getQuestFamilyLabel(fam, t)}</span>
                <span lang="en" class="font-mono text-[10px] opacity-75">{fam}</span>
              </button>
            {/each}
          </div>

          {#if selectedChapterFamily === "AQ" && aqArcs.length > 0}
            <div class="flex flex-wrap items-center gap-1.5 border-t border-border-subtle pt-2.5">
              <button
                type="button"
                aria-pressed={selectedArc === null}
                onclick={() => {
                  selectedArc = null;
                  syncClientTabUrlImmediate();
                }}
                class={cn(
                  "inline-flex h-6 items-center rounded-md border px-2 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                  selectedArc === null
                    ? "border-primary/50 bg-accent font-semibold text-accent-foreground"
                    : "border-border-subtle bg-surface-subtle text-muted-foreground hover:text-foreground",
                )}
              >
                {t.dialogue.browse.allArcs}
              </button>
              {#each aqArcs as arcName (arcName)}
                <button
                  type="button"
                  aria-pressed={selectedArc === arcName}
                  onclick={() => {
                    selectedArc = selectedArc === arcName ? null : arcName;
                    syncClientTabUrlImmediate();
                  }}
                  class={cn(
                    "inline-flex h-6 items-center rounded-md border px-2 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                    selectedArc === arcName
                      ? "border-primary/50 bg-accent font-semibold text-accent-foreground"
                      : "border-border-subtle bg-surface-subtle text-muted-foreground hover:text-foreground",
                  )}
                >
                  <span lang={dataLang}>{arcName}</span>
                </button>
              {/each}
            </div>
          {:else if selectedChapterFamily === "LQ"}
            <div class="flex flex-wrap items-center gap-1.5 border-t border-border-subtle pt-2.5">
              <button
                type="button"
                aria-pressed={selectedStyle === null}
                onclick={() => {
                  selectedStyle = null;
                  syncClientTabUrlImmediate();
                }}
                class={cn(
                  "inline-flex h-6 items-center rounded-md border px-2 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                  selectedStyle === null
                    ? "border-primary/50 bg-accent font-semibold text-accent-foreground"
                    : "border-border-subtle bg-surface-subtle text-muted-foreground hover:text-foreground",
                )}
              >
                {t.dialogue.chapterStyles.all}
              </button>
              {#each LQ_STYLES as styleKey (styleKey)}
                <button
                  type="button"
                  aria-pressed={selectedStyle === styleKey}
                  onclick={() => {
                    selectedStyle = selectedStyle === styleKey ? null : styleKey;
                    syncClientTabUrlImmediate();
                  }}
                  class={cn(
                    "inline-flex h-6 items-center rounded-md border px-2 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                    selectedStyle === styleKey
                      ? "border-primary/50 bg-accent font-semibold text-accent-foreground"
                      : "border-border-subtle bg-surface-subtle text-muted-foreground hover:text-foreground",
                  )}
                >
                  {getChapterStyleLabel(styleKey, t)}
                </button>
              {/each}
            </div>
          {/if}
        </search>

        <div class="text-xs text-muted-foreground">
          {formatMessage(t.dialogue.browse.summaryCount, {
            count: formatCount(filteredChapters.length),
          })}
        </div>

        {#if filteredChapters.length === 0}
          {@render renderEmptyState(hasActiveChapterFilters, clearChapterFilters)}
        {:else}
          <div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {#each filteredChapters as ch (ch.chapter_id)}
              {const styleBadge = $derived(getKnownChapterStyleBadge(ch.chapter_style, t))}
              {const questSubtitle = $derived(
                formatChapterQuestSubtitle(ch.title, ch.quest_titles),
              )}
              {const chapterSeriesIds = $derived(ch.series_ids ?? [])}
              <div
                class="relative flex flex-col justify-between gap-3 rounded-xl border border-border bg-card p-4 transition-colors has-[[data-card-link]:focus-visible]:outline-2 has-[[data-card-link]:focus-visible]:outline-offset-2 has-[[data-card-link]:focus-visible]:outline-ring has-[[data-card-link]:hover]:border-primary/50 has-[[data-card-link]:hover]:bg-surface-subtle [&:has([data-card-link]:hover)_[data-card-arrow]]:translate-x-0.5 [&:has([data-card-link]:hover)_[data-card-arrow]]:text-primary [&:has([data-card-link]:hover)_[data-card-title]]:text-primary"
              >
                <div class="flex flex-col gap-1.5">
                  <div class="flex flex-wrap items-center gap-1.5">
                    <Badge variant="secondary" class="font-mono" lang="en">
                      {ch.quest_family}
                    </Badge>
                    {#if ch.image_title}
                      <Badge variant="outline" lang={dataLang}>{ch.image_title}</Badge>
                    {/if}
                    {#if styleBadge !== null}
                      <Badge variant="outline">{styleBadge}</Badge>
                    {/if}
                    {@render renderStatusBadge(ch.changelog_status)}
                  </div>
                  {#if ch.num}
                    <span lang={dataLang} class="text-xs text-muted-foreground">{ch.num}</span>
                  {/if}
                  <h2
                    data-card-title=""
                    class="text-sm font-semibold text-foreground transition-colors"
                  >
                    <AppLink
                      href={buildDialogueChapterUrl(
                        ch.chapter_id,
                        queryState.locale,
                        queryState.channel,
                      )}
                      prefetch
                      data-card-link=""
                      title={questSubtitle ?? undefined}
                      class="outline-none after:absolute after:inset-0"
                    >
                      <span lang={ch.title ? dataLang : undefined}>
                        {ch.title ||
                          formatMessage(t.dialogue.browse.untitledChapter, { id: ch.chapter_id })}
                      </span>
                    </AppLink>
                  </h2>
                  {#if questSubtitle !== null}
                    <p
                      lang={dataLang}
                      class="line-clamp-2 text-xs leading-relaxed text-muted-foreground"
                    >
                      {questSubtitle}
                    </p>
                  {/if}
                  {#if chapterSeriesIds.length > 0}
                    <div class="flex flex-wrap items-center gap-1.5 pt-0.5">
                      {#each chapterSeriesIds as sid (sid)}
                        <AppLink
                          href={buildDialogueSeriesUrl(sid, queryState.locale, queryState.channel)}
                          class="relative z-10 inline-flex items-center gap-1 rounded-full border border-border-subtle bg-surface-subtle px-2 py-px font-mono text-[10px] text-muted-foreground transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                        >
                          <Layers class="size-2.5 shrink-0" aria-hidden="true" />
                          <span lang="en">series:{sid}</span>
                        </AppLink>
                      {/each}
                    </div>
                  {/if}
                </div>

                <div class="flex items-center justify-between gap-2 text-xs text-muted-foreground">
                  <div class="flex flex-wrap items-center gap-2">
                    <span>
                      {formatMessage(t.dialogue.browse.questsCount, {
                        count: formatCount(ch.quest_count ?? 0),
                      })}
                    </span>
                    <span aria-hidden="true">·</span>
                    <span>
                      {formatMessage(t.dialogue.browse.linesCount, {
                        count: formatCount(ch.line_count ?? 0),
                      })}
                    </span>
                    {#if (ch.redacted_line_count ?? 0) > 0}
                      <span
                        class="inline-flex items-center gap-1 rounded-full border border-warning-border bg-warning px-1.5 py-px text-[11px] font-medium text-warning-foreground tabular-nums"
                      >
                        <EyeOff class="size-2.5 shrink-0" aria-hidden="true" />
                        <span>
                          {formatMessage(t.dialogue.browse.redactedLinesCount, {
                            count: formatCount(ch.redacted_line_count ?? 0),
                          })}
                        </span>
                      </span>
                    {/if}
                    {#if (ch.redacted_voiced_line_count ?? 0) > 0}
                      <span
                        class="inline-flex items-center gap-1 rounded-full border border-primary/30 bg-primary/10 px-1.5 py-px text-[11px] font-medium text-primary tabular-nums"
                      >
                        <Volume2 class="size-2.5 shrink-0" aria-hidden="true" />
                        <span>
                          {formatMessage(t.dialogue.redacted.voicedSummaryBadge, {
                            count: formatCount(ch.redacted_voiced_line_count ?? 0),
                          })}
                        </span>
                      </span>
                    {/if}
                  </div>
                  <ArrowRight
                    data-card-arrow=""
                    class="size-3.5 shrink-0 text-muted-foreground transition-transform"
                    aria-hidden="true"
                  />
                </div>
              </div>
            {/each}
          </div>
        {/if}
      </section>
    {:else if queryState.tab === "quests"}
      <section class="flex flex-col gap-4">
        <search class="flex flex-col gap-3 rounded-xl border border-border bg-card p-3.5">
          <div class="flex flex-wrap items-center justify-between gap-2.5">
            <div
              role="group"
              aria-label={t.dialogue.browse.questsViewAriaLabel}
              class="inline-flex h-8 items-center gap-0.5 rounded-lg border border-border bg-surface-subtle p-0.5"
            >
              <button
                type="button"
                aria-pressed={!isSeriesBrowseMode}
                onclick={() => {
                  if (isSeriesBrowseMode) {
                    navigateQuests({
                      quests_view: "quests",
                      quest_family: selectedSeriesFamily,
                      q: "",
                      change: effectiveChange,
                      page: 1,
                    });
                  }
                }}
                class={cn(
                  "inline-flex h-full items-center gap-1.5 rounded-md px-3 text-xs whitespace-nowrap transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                  !isSeriesBrowseMode
                    ? "bg-primary font-semibold text-primary-foreground"
                    : "text-muted-foreground hover:bg-muted hover:text-foreground",
                )}
              >
                <ListChecks class="size-3.5" aria-hidden="true" />
                <span>{t.dialogue.browse.questsViewAll}</span>
                <span class="font-mono text-[11px] opacity-80">{formatCount(counts.quests)}</span>
              </button>
              <button
                type="button"
                aria-pressed={isSeriesBrowseMode}
                onclick={() => {
                  if (!isSeriesBrowseMode) {
                    navigateQuests({
                      quests_view: "series",
                      quest_family: queryState.quest_family,
                      q: "",
                      change: effectiveChange,
                      page: 1,
                    });
                  }
                }}
                class={cn(
                  "inline-flex h-full items-center gap-1.5 rounded-md px-3 text-xs whitespace-nowrap transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                  isSeriesBrowseMode
                    ? "bg-primary font-semibold text-primary-foreground"
                    : "text-muted-foreground hover:bg-muted hover:text-foreground",
                )}
              >
                <Layers class="size-3.5" aria-hidden="true" />
                <span>{t.dialogue.browse.questsViewSeries}</span>
                <span class="font-mono text-[11px] opacity-80">
                  {formatCount(counts.quest_series ?? quest_series.length)}
                </span>
              </button>
            </div>
          </div>

          {#if isSeriesBrowseMode}
            <div
              class="flex flex-col gap-2.5 border-t border-border-subtle pt-2.5 lg:flex-row lg:items-center"
            >
              <SearchInput
                bind:value={localFilter}
                oninput={() => scheduleSyncClientTabUrl()}
                onclear={() => syncClientTabUrlImmediate()}
                placeholder={t.dialogue.browse.filterSeriesPlaceholder}
                ariaLabel={t.dialogue.browse.filterSeriesPlaceholder}
                surface="background"
                class="flex-1"
              />
              {@render renderChangeFilterPills()}
            </div>

            <div class="flex flex-wrap items-center gap-1.5 border-t border-border-subtle pt-2.5">
              <button
                type="button"
                aria-pressed={selectedSeriesFamily === null}
                onclick={() => {
                  selectedSeriesFamily = null;
                  syncClientTabUrlImmediate();
                }}
                class={cn(
                  "inline-flex h-7 items-center rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                  selectedSeriesFamily === null
                    ? "border-primary bg-primary text-primary-foreground"
                    : "border-border bg-surface-subtle text-foreground hover:bg-muted",
                )}
              >
                {t.dialogue.families.all}
              </button>
              {#each QUEST_FAMILIES as fam (fam)}
                <button
                  type="button"
                  aria-pressed={selectedSeriesFamily === fam}
                  onclick={() => {
                    selectedSeriesFamily = fam;
                    syncClientTabUrlImmediate();
                  }}
                  class={cn(
                    "inline-flex h-7 items-center gap-1.5 rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                    selectedSeriesFamily === fam
                      ? "border-primary bg-primary text-primary-foreground"
                      : "border-border bg-surface-subtle text-foreground hover:bg-muted",
                  )}
                >
                  <span>{getQuestFamilyLabel(fam, t)}</span>
                  <span lang="en" class="font-mono text-[10px] opacity-75">{fam}</span>
                </button>
              {/each}
            </div>
          {:else}
            <div
              class="flex flex-col gap-2.5 border-t border-border-subtle pt-2.5 lg:flex-row lg:items-center"
            >
              <form
                onsubmit={handleQuestSearchSubmit}
                class="flex min-w-0 flex-1 items-center gap-2"
              >
                <SearchInput
                  bind:value={questSearchInput}
                  onclear={clearQuestSearch}
                  clearLabel={t.dialogue.browse.clearQuestSearch}
                  placeholder={t.dialogue.browse.filterQuestsPlaceholder}
                  ariaLabel={t.dialogue.browse.filterQuestsPlaceholder}
                  surface="background"
                  class="flex-1"
                />
                <Button type="submit" variant="default" size="default">
                  <Search class="size-3.5" aria-hidden="true" />
                  <span>{t.search.submit}</span>
                </Button>
              </form>

              {@render renderChangeFilterPills()}
            </div>

            <div class="flex flex-wrap items-center gap-1.5 border-t border-border-subtle pt-2.5">
              <button
                type="button"
                aria-pressed={queryState.quest_family === null}
                onclick={() => navigateQuests({ quest_family: null, page: 1 })}
                class={cn(
                  "inline-flex h-7 items-center rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                  queryState.quest_family === null
                    ? "border-primary bg-primary text-primary-foreground"
                    : "border-border bg-surface-subtle text-foreground hover:bg-muted",
                )}
              >
                {t.dialogue.families.all}
              </button>
              {#each QUEST_FAMILIES as fam (fam)}
                <button
                  type="button"
                  aria-pressed={queryState.quest_family === fam}
                  onclick={() => navigateQuests({ quest_family: fam, page: 1 })}
                  class={cn(
                    "inline-flex h-7 items-center gap-1.5 rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                    queryState.quest_family === fam
                      ? "border-primary bg-primary text-primary-foreground"
                      : "border-border bg-surface-subtle text-foreground hover:bg-muted",
                  )}
                >
                  <span>{getQuestFamilyLabel(fam, t)}</span>
                  <span lang="en" class="font-mono text-[10px] opacity-75">{fam}</span>
                </button>
              {/each}
            </div>
          {/if}
        </search>

        {#if isSeriesBrowseMode}
          <div class="text-xs text-muted-foreground">
            {formatMessage(t.dialogue.browse.summaryCount, {
              count: formatCount(filteredQuestSeries.length),
            })}
          </div>

          {#if filteredQuestSeries.length === 0}
            {@render renderEmptyState(hasActiveSeriesFilters, clearSeriesFilters)}
          {:else}
            <div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
              {#each filteredQuestSeries as seriesItem (seriesItem.series_id)}
                {const questPreview = $derived(
                  (seriesItem.quest_titles ?? [])
                    .map((item) => item.trim())
                    .filter((item) => item.length > 0)
                    .join(" · "),
                )}
                <AppLink
                  href={buildDialogueSeriesUrl(
                    seriesItem.series_id,
                    queryState.locale,
                    queryState.channel,
                  )}
                  prefetch
                  class="group flex flex-col justify-between gap-3 rounded-xl border border-border bg-card p-4 transition-colors hover:border-primary/50 hover:bg-surface-subtle focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
                >
                  <div class="flex flex-col gap-1.5">
                    <div class="flex flex-wrap items-center gap-1.5">
                      {#each seriesItem.quest_families ?? [] as fam (fam)}
                        <Badge variant="secondary" class="font-mono" lang="en">{fam}</Badge>
                      {/each}
                      <code lang="en" class="font-mono text-[11px] text-muted-foreground">
                        series:{seriesItem.series_id}
                      </code>
                      {@render renderStatusBadge(seriesItem.changelog_status)}
                    </div>
                    <h2
                      lang={seriesItem.title && seriesItem.title.trim().length > 0
                        ? dataLang
                        : undefined}
                      class="text-sm font-semibold text-foreground transition-colors group-hover:text-primary"
                    >
                      {seriesItem.title && seriesItem.title.trim().length > 0
                        ? seriesItem.title
                        : formatMessage(t.dialogue.browse.untitledSeries, {
                            id: seriesItem.series_id,
                          })}
                    </h2>
                    {#if questPreview.length > 0}
                      <p
                        lang={dataLang}
                        title={questPreview}
                        class="line-clamp-2 text-xs leading-relaxed text-muted-foreground"
                      >
                        {questPreview}
                      </p>
                    {/if}
                  </div>

                  <div
                    class="flex items-center justify-between gap-2 text-xs text-muted-foreground"
                  >
                    <div class="flex flex-wrap items-center gap-2">
                      <span>
                        {formatMessage(t.dialogue.browse.questsCount, {
                          count: formatCount(seriesItem.quest_count ?? 0),
                        })}
                      </span>
                      {#if (seriesItem.chapter_count ?? 0) > 0}
                        <span aria-hidden="true">·</span>
                        <span>
                          {formatMessage(t.dialogue.browse.chaptersCount, {
                            count: formatCount(seriesItem.chapter_count ?? 0),
                          })}
                        </span>
                      {/if}
                      <span aria-hidden="true">·</span>
                      <span>
                        {formatMessage(t.dialogue.browse.linesCount, {
                          count: formatCount(seriesItem.line_count ?? 0),
                        })}
                      </span>
                      {#if (seriesItem.redacted_line_count ?? 0) > 0}
                        <span
                          class="inline-flex items-center gap-1 rounded-full border border-warning-border bg-warning px-1.5 py-px text-[11px] font-medium text-warning-foreground tabular-nums"
                        >
                          <EyeOff class="size-2.5 shrink-0" aria-hidden="true" />
                          <span>
                            {formatMessage(t.dialogue.browse.redactedLinesCount, {
                              count: formatCount(seriesItem.redacted_line_count ?? 0),
                            })}
                          </span>
                        </span>
                      {/if}
                      {#if (seriesItem.redacted_voiced_line_count ?? 0) > 0}
                        <span
                          class="inline-flex items-center gap-1 rounded-full border border-primary/30 bg-primary/10 px-1.5 py-px text-[11px] font-medium text-primary tabular-nums"
                        >
                          <Volume2 class="size-2.5 shrink-0" aria-hidden="true" />
                          <span>
                            {formatMessage(t.dialogue.redacted.voicedSummaryBadge, {
                              count: formatCount(seriesItem.redacted_voiced_line_count ?? 0),
                            })}
                          </span>
                        </span>
                      {/if}
                    </div>
                    <ArrowRight
                      class="size-3.5 shrink-0 text-muted-foreground transition-transform group-hover:translate-x-0.5 group-hover:text-primary"
                      aria-hidden="true"
                    />
                  </div>
                </AppLink>
              {/each}
            </div>
          {/if}
        {:else}
          <div class="text-xs text-muted-foreground">{questRangeText}</div>

          {#if quests_page === null || (quests_page.quests?.length ?? 0) === 0}
            {@render renderEmptyState(hasActiveQuestFilters, clearQuestFilters)}
          {:else}
            <div
              class="flex flex-col divide-y divide-border-subtle overflow-hidden rounded-xl border border-border bg-card"
            >
              {#each quests_page.quests ?? [] as quest (quest.collection_id)}
                {const questTitle = $derived(
                  quest.title ||
                    formatMessage(t.dialogue.browse.untitledCollection, {
                      id: quest.collection_id,
                    }),
                )}
                <div
                  class="flex flex-col gap-2 px-4 py-3 transition-colors hover:bg-surface-subtle/60 sm:flex-row sm:items-center sm:justify-between"
                >
                  <div class="flex min-w-0 flex-col gap-1">
                    <div class="flex flex-wrap items-center gap-1.5">
                      {#if quest.quest_family}
                        <Badge variant="secondary" class="font-mono" lang="en">
                          {quest.quest_family}
                        </Badge>
                      {/if}
                      <AppLink
                        href={buildDialogueCollectionUrl(quest.collection_id, {
                          channel: queryState.channel,
                          locale: queryState.locale,
                        })}
                        class="text-sm font-semibold text-foreground hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                      >
                        <span lang={quest.title ? dataLang : undefined}>{questTitle}</span>
                      </AppLink>
                      <code lang="en" class="font-mono text-[11px] text-muted-foreground">
                        {quest.collection_id}
                      </code>
                      {@render renderStatusBadge(quest.changelog_status)}
                    </div>

                    <div class="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                      {#if quest.chapter_id !== null && quest.chapter_id !== undefined}
                        <AppLink
                          href={buildDialogueChapterUrl(
                            quest.chapter_id,
                            queryState.locale,
                            queryState.channel,
                          )}
                          class="hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                        >
                          <span lang={dataLang}>
                            {[quest.chapter_num, quest.chapter_title].filter(Boolean).join(" ")}
                          </span>
                        </AppLink>
                      {/if}
                      {#if quest.series !== null && quest.series !== undefined && (quest.series_quest_count ?? 0) >= 2}
                        <AppLink
                          href={buildDialogueSeriesUrl(
                            quest.series,
                            queryState.locale,
                            queryState.channel,
                          )}
                          class="inline-flex items-center gap-1 rounded-full border border-border-subtle bg-surface-subtle px-2 py-px font-mono text-[11px] text-muted-foreground transition-colors hover:border-primary/40 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                        >
                          <Layers class="size-3 shrink-0" aria-hidden="true" />
                          <span lang="en">series:{quest.series}</span>
                        </AppLink>
                      {/if}
                      {#if quest.quest_tag}
                        <AppLink
                          href={buildDialogueTagUrl(
                            quest.quest_tag,
                            queryState.locale,
                            queryState.channel,
                          )}
                          class="inline-flex items-center gap-1 rounded-full border border-border-subtle bg-surface-subtle px-2 py-px text-[11px] text-muted-foreground hover:border-primary/40 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                        >
                          <Tag class="size-3" aria-hidden="true" />
                          <span>{getQuestTagLabel(quest.quest_tag, t)}</span>
                          <span lang="en" class="font-mono text-[10px] opacity-75">
                            {quest.quest_tag}
                          </span>
                        </AppLink>
                      {/if}
                    </div>
                  </div>

                  <div
                    class="flex shrink-0 flex-wrap items-center gap-2.5 text-xs text-muted-foreground"
                  >
                    <span>
                      {formatMessage(t.dialogue.browse.linesCount, {
                        count: formatCount(quest.line_count ?? 0),
                      })}
                    </span>
                    {#if (quest.redacted_line_count ?? 0) > 0}
                      <span
                        class="inline-flex items-center gap-1 rounded-full border border-warning-border bg-warning px-2 py-px text-[11px] font-medium text-warning-foreground tabular-nums"
                      >
                        <EyeOff class="size-3 shrink-0" aria-hidden="true" />
                        <span>
                          {formatMessage(t.dialogue.browse.redactedLinesCount, {
                            count: formatCount(quest.redacted_line_count ?? 0),
                          })}
                        </span>
                      </span>
                    {/if}
                    {#if (quest.subtitle_count ?? 0) > 0}
                      <span
                        class="rounded-full border border-border-subtle bg-surface-subtle px-2 py-px text-[11px]"
                      >
                        {formatMessage(t.dialogue.browse.subtitlesCount, {
                          count: formatCount(quest.subtitle_count ?? 0),
                        })}
                      </span>
                    {/if}
                    <AppLink
                      href={buildDialogueCollectionUrl(quest.collection_id, {
                        channel: queryState.channel,
                        locale: queryState.locale,
                      })}
                      title={`${t.changelog.dialogue.openReader} — ${questTitle}`}
                      aria-label={`${t.changelog.dialogue.openReader}: ${questTitle}`}
                      class="inline-flex h-7 shrink-0 items-center gap-1 rounded-md border border-border bg-card px-2 text-xs font-medium whitespace-nowrap text-foreground transition-colors hover:border-primary/50 hover:bg-muted hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring sm:px-2.5"
                    >
                      <BookOpen class="size-3.5 shrink-0" aria-hidden="true" />
                      <span class="hidden sm:inline">{t.changelog.dialogue.openReader}</span>
                    </AppLink>
                  </div>
                </div>
              {/each}
            </div>

            <PaginationBar
              page={queryState.page}
              total={quests_page.total}
              limit={queryState.limit}
              buildPageUrl={(targetPage) =>
                buildDialogueIndexUrl({ ...queryState, tab: "quests", page: targetPage })}
            />
          {/if}
        {/if}
      </section>
    {:else if queryState.tab === "tags"}
      <section class="flex flex-col gap-4">
        {#if showChangeFilterGroup}
          <div
            class="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border bg-card p-3.5"
          >
            {@render renderChangeFilterPills()}
          </div>
        {/if}

        <div class="text-xs text-muted-foreground">
          {formatMessage(t.dialogue.browse.summaryCount, {
            count: formatCount(filteredQuestTags.length),
          })}
        </div>

        {#if filteredQuestTags.length === 0}
          {@render renderEmptyState(hasActiveTagFilters, clearChangeOnly)}
        {:else}
          <div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {#each filteredQuestTags as tagItem (tagItem.tag)}
              <AppLink
                href={buildDialogueTagUrl(tagItem.tag, queryState.locale, queryState.channel)}
                prefetch
                class="group flex flex-col justify-between gap-3 rounded-xl border border-border bg-card p-4 transition-colors hover:border-primary/50 hover:bg-surface-subtle focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
              >
                <div class="flex flex-col gap-1.5">
                  <div class="flex flex-wrap items-center gap-1.5">
                    <Tag class="size-3.5 text-primary" aria-hidden="true" />
                    {#each tagItem.quest_families ?? [] as fam (fam)}
                      <Badge variant="secondary" class="font-mono" lang="en">{fam}</Badge>
                    {/each}
                    {@render renderStatusBadge(tagItem.changelog_status)}
                  </div>
                  <h2
                    class="text-sm font-semibold text-foreground transition-colors group-hover:text-primary"
                  >
                    {getQuestTagLabel(tagItem.tag, t)}
                  </h2>
                  <code lang="en" class="truncate font-mono text-[11px] text-muted-foreground">
                    {tagItem.tag}
                  </code>
                </div>

                <div class="flex items-center justify-between gap-2 text-xs text-muted-foreground">
                  <div class="flex flex-wrap items-center gap-2">
                    <span>
                      {formatMessage(t.dialogue.browse.questsCount, {
                        count: formatCount(tagItem.quest_count),
                      })}
                    </span>
                    <span aria-hidden="true">·</span>
                    <span>
                      {formatMessage(t.dialogue.browse.linesCount, {
                        count: formatCount(tagItem.line_count ?? 0),
                      })}
                    </span>
                  </div>
                  <ArrowRight
                    class="size-3.5 shrink-0 text-muted-foreground transition-transform group-hover:translate-x-0.5 group-hover:text-primary"
                    aria-hidden="true"
                  />
                </div>
              </AppLink>
            {/each}
          </div>
        {/if}
      </section>
    {:else if queryState.tab === "events"}
      <section class="flex flex-col gap-4">
        <search class="flex flex-col gap-3 rounded-xl border border-border bg-card p-3.5">
          <div class="flex flex-col gap-2.5 lg:flex-row lg:items-center">
            <SearchInput
              bind:value={localFilter}
              oninput={() => scheduleSyncClientTabUrl()}
              onclear={() => syncClientTabUrlImmediate()}
              placeholder={t.dialogue.browse.filterEventsPlaceholder}
              ariaLabel={t.dialogue.browse.filterEventsPlaceholder}
              surface="background"
              class="flex-1"
            />
            {@render renderChangeFilterPills()}
          </div>
        </search>

        <div class="text-xs text-muted-foreground">
          {formatMessage(t.dialogue.browse.summaryCount, {
            count: formatCount(filteredActivities.length),
          })}
        </div>

        {#if filteredActivities.length === 0}
          {@render renderEmptyState(hasActiveEventFilters, clearClientSearchAndChange)}
        {:else}
          <div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {#each filteredActivities as act (act.activity_id)}
              <AppLink
                href={buildDialogueActivityUrl(
                  act.activity_id,
                  queryState.locale,
                  queryState.channel,
                )}
                prefetch
                class="group flex flex-col justify-between gap-2.5 rounded-xl border border-border bg-card p-4 transition-colors hover:border-primary/50 hover:bg-surface-subtle focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
              >
                <div class="flex flex-col gap-1">
                  <div class="flex flex-wrap items-center gap-1.5">
                    <code lang="en" class="font-mono text-[11px] text-muted-foreground">
                      activity:{act.activity_id}
                    </code>
                    {@render renderStatusBadge(act.changelog_status)}
                  </div>
                  <h2
                    lang={act.title ? dataLang : undefined}
                    class="text-sm font-semibold text-foreground group-hover:text-primary"
                  >
                    {act.title ||
                      formatMessage(t.dialogue.browse.untitledActivity, { id: act.activity_id })}
                  </h2>
                </div>
                <div class="flex items-center justify-between text-xs text-muted-foreground">
                  <span>
                    {formatMessage(t.dialogue.browse.linksCount, {
                      count: formatCount(act.link_count ?? 0),
                    })}
                  </span>
                  <ArrowRight
                    class="size-3.5 shrink-0 transition-transform group-hover:translate-x-0.5 group-hover:text-primary"
                    aria-hidden="true"
                  />
                </div>
              </AppLink>
            {/each}
          </div>
        {/if}
      </section>
    {:else if queryState.tab === "anecdotes"}
      <section class="flex flex-col gap-4">
        <search class="flex flex-col gap-3 rounded-xl border border-border bg-card p-3.5">
          <div class="flex flex-col gap-2.5 lg:flex-row lg:items-center">
            <SearchInput
              bind:value={localFilter}
              oninput={() => scheduleSyncClientTabUrl()}
              onclear={() => syncClientTabUrlImmediate()}
              placeholder={t.dialogue.browse.filterAnecdotesPlaceholder}
              ariaLabel={t.dialogue.browse.filterAnecdotesPlaceholder}
              surface="background"
              class="flex-1"
            />
            {@render renderChangeFilterPills()}
          </div>
        </search>

        <div class="text-xs text-muted-foreground">
          {formatMessage(t.dialogue.browse.summaryCount, {
            count: formatCount(filteredAnecdotes.length),
          })}
        </div>

        {#if filteredAnecdotes.length === 0}
          {@render renderEmptyState(hasActiveAnecdoteFilters, clearClientSearchAndChange)}
        {:else}
          <div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {#each filteredAnecdotes as item (item.collection_id)}
              <AppLink
                href={buildDialogueCollectionUrl(item.collection_id, {
                  channel: queryState.channel,
                  locale: queryState.locale,
                })}
                prefetch
                class="group flex flex-col justify-between gap-2.5 rounded-xl border border-border bg-card p-4 transition-colors hover:border-primary/50 hover:bg-surface-subtle focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
              >
                <div class="flex flex-col gap-1">
                  <div class="flex flex-wrap items-center gap-1.5">
                    <Badge variant="secondary">{getCollectionKindLabel("anecdote", t)}</Badge>
                    <code lang="en" class="font-mono text-[11px] text-muted-foreground">
                      {item.collection_id}
                    </code>
                    {@render renderStatusBadge(item.changelog_status)}
                  </div>
                  <h2
                    lang={item.title ? dataLang : undefined}
                    class="text-sm font-semibold text-foreground group-hover:text-primary"
                  >
                    {item.title ||
                      formatMessage(t.dialogue.browse.untitledCollection, {
                        id: item.collection_id,
                      })}
                  </h2>
                </div>
                <div class="flex items-center justify-between gap-2 text-xs text-muted-foreground">
                  <div class="flex flex-wrap items-center gap-2">
                    <span>
                      {formatMessage(t.dialogue.browse.linesCount, {
                        count: formatCount(item.line_count ?? 0),
                      })}
                    </span>
                    {#if (item.redacted_line_count ?? 0) > 0}
                      <span
                        class="inline-flex items-center gap-1 rounded-full border border-warning-border bg-warning px-1.5 py-px text-[11px] font-medium text-warning-foreground tabular-nums"
                      >
                        <EyeOff class="size-2.5 shrink-0" aria-hidden="true" />
                        <span>
                          {formatMessage(t.dialogue.browse.redactedLinesCount, {
                            count: formatCount(item.redacted_line_count ?? 0),
                          })}
                        </span>
                      </span>
                    {/if}
                  </div>
                  <ArrowRight
                    class="size-3.5 shrink-0 transition-transform group-hover:translate-x-0.5 group-hover:text-primary"
                    aria-hidden="true"
                  />
                </div>
              </AppLink>
            {/each}
          </div>
        {/if}
      </section>
    {:else if queryState.tab === "modes"}
      <section class="flex flex-col gap-4">
        <search class="flex flex-col gap-3 rounded-xl border border-border bg-card p-3.5">
          <div class="flex flex-col gap-2.5 lg:flex-row lg:items-center">
            <SearchInput
              bind:value={localFilter}
              oninput={() => scheduleSyncClientTabUrl()}
              onclear={() => syncClientTabUrlImmediate()}
              placeholder={modeFilterPlaceholder}
              ariaLabel={modeFilterPlaceholder}
              surface="background"
              class="flex-1"
            />
            {@render renderChangeFilterPills()}
          </div>

          <div
            role="group"
            aria-label={t.dialogue.subTabs.modesAriaLabel}
            class="flex flex-wrap items-center gap-1.5 border-t border-border-subtle pt-2.5"
          >
            <button
              type="button"
              aria-pressed={selectedModeSub === null}
              onclick={() => {
                selectedModeSub = null;
                syncClientTabUrlImmediate();
              }}
              class={cn(
                "inline-flex h-7 items-center rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                selectedModeSub === null
                  ? "border-primary bg-primary text-primary-foreground"
                  : "border-border bg-surface-subtle text-foreground hover:bg-muted",
              )}
            >
              {t.dialogue.browse.filterAll}
            </button>
            {#each modeSubItems as subItem (subItem.id)}
              <button
                type="button"
                aria-pressed={selectedModeSub === subItem.id}
                onclick={() => {
                  selectedModeSub = subItem.id;
                  syncClientTabUrlImmediate();
                }}
                class={cn(
                  "inline-flex h-7 items-center gap-1.5 rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                  selectedModeSub === subItem.id
                    ? "border-primary bg-primary text-primary-foreground"
                    : "border-border bg-surface-subtle text-foreground hover:bg-muted",
                )}
              >
                <span>{subItem.label}</span>
                <span class="font-mono text-[10px] tabular-nums opacity-80">
                  {formatCount(subItem.count)}
                </span>
              </button>
            {/each}
          </div>
        </search>

        <div class="text-xs text-muted-foreground">
          {formatMessage(t.dialogue.browse.summaryCount, {
            count: formatCount(filteredCollections.length),
          })}
        </div>

        {#if filteredCollections.length === 0}
          {@render renderEmptyState(hasActiveModeFilters, clearModeFilters)}
        {:else}
          <div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {#each filteredCollections as item (item.collection_id)}
              <AppLink
                href={buildDialogueCollectionUrl(item.collection_id, {
                  channel: queryState.channel,
                  locale: queryState.locale,
                })}
                prefetch
                class="group flex flex-col justify-between gap-2.5 rounded-xl border border-border bg-card p-4 transition-colors hover:border-primary/50 hover:bg-surface-subtle focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
              >
                <div class="flex flex-col gap-1">
                  <div class="flex flex-wrap items-center gap-1.5">
                    <Badge variant="secondary">{getCollectionKindLabel(item.kind, t)}</Badge>
                    <code lang="en" class="font-mono text-[11px] text-muted-foreground">
                      {item.collection_id}
                    </code>
                    {@render renderStatusBadge(item.changelog_status)}
                  </div>
                  <h2
                    lang={item.title ? dataLang : undefined}
                    class="text-sm font-semibold text-foreground group-hover:text-primary"
                  >
                    {item.title ||
                      formatMessage(t.dialogue.browse.untitledCollection, {
                        id: item.collection_id,
                      })}
                  </h2>
                </div>
                <div class="flex items-center justify-between gap-2 text-xs text-muted-foreground">
                  <div class="flex flex-wrap items-center gap-2">
                    <span>
                      {formatMessage(t.dialogue.browse.conversationsCount, {
                        count: formatCount(item.conversation_count ?? 0),
                      })}
                    </span>
                    <span aria-hidden="true">·</span>
                    <span>
                      {formatMessage(t.dialogue.browse.linesCount, {
                        count: formatCount(item.line_count ?? 0),
                      })}
                    </span>
                    {#if (item.redacted_line_count ?? 0) > 0}
                      <span
                        class="inline-flex items-center gap-1 rounded-full border border-warning-border bg-warning px-1.5 py-px text-[11px] font-medium text-warning-foreground tabular-nums"
                      >
                        <EyeOff class="size-2.5 shrink-0" aria-hidden="true" />
                        <span>
                          {formatMessage(t.dialogue.browse.redactedLinesCount, {
                            count: formatCount(item.redacted_line_count ?? 0),
                          })}
                        </span>
                      </span>
                    {/if}
                  </div>
                  <ArrowRight
                    class="size-3.5 shrink-0 transition-transform group-hover:translate-x-0.5 group-hover:text-primary"
                    aria-hidden="true"
                  />
                </div>
              </AppLink>
            {/each}
          </div>
        {/if}
      </section>
    {:else if queryState.tab === "npc"}
      <section class="flex flex-col gap-4">
        <search class="flex flex-col gap-3 rounded-xl border border-border bg-card p-3.5">
          <div class="flex flex-col gap-2.5 lg:flex-row lg:items-center">
            <form onsubmit={handleNpcSearchSubmit} class="flex min-w-0 flex-1 items-center gap-2">
              <SearchInput
                bind:value={npcSearchInput}
                onclear={clearNpcSearch}
                clearLabel={t.dialogue.browse.clearNpcSearch}
                placeholder={t.dialogue.browse.filterNpcPlaceholder}
                ariaLabel={t.dialogue.browse.filterNpcPlaceholder}
                surface="background"
                class="flex-1"
              />
              <Button type="submit" variant="default" size="default">
                <Search class="size-3.5" aria-hidden="true" />
                <span>{t.search.submit}</span>
              </Button>
            </form>

            {@render renderChangeFilterPills()}
          </div>
        </search>

        <div class="text-xs text-muted-foreground">{npcRangeText}</div>

        {#if collections_page === null || (collections_page.items?.length ?? 0) === 0}
          {@render renderEmptyState(hasActiveNpcFilters, clearNpcFilters)}
        {:else}
          <div
            class="flex flex-col divide-y divide-border-subtle overflow-hidden rounded-xl border border-border bg-card"
          >
            {#each collections_page.items ?? [] as npc (npc.collection_id)}
              {const npcTitle = $derived(
                npc.title ||
                  formatMessage(t.dialogue.browse.untitledCollection, {
                    id: npc.collection_id,
                  }),
              )}
              <div
                class="flex flex-col gap-2 px-4 py-3 transition-colors hover:bg-surface-subtle/60 sm:flex-row sm:items-center sm:justify-between"
              >
                <div class="flex min-w-0 flex-wrap items-center gap-1.5">
                  <AppLink
                    href={buildDialogueCollectionUrl(npc.collection_id, {
                      channel: queryState.channel,
                      locale: queryState.locale,
                    })}
                    class="text-sm font-semibold text-foreground hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                  >
                    <span lang={npc.title ? dataLang : undefined}>{npcTitle}</span>
                  </AppLink>
                  <code lang="en" class="font-mono text-[11px] text-muted-foreground">
                    {npc.collection_id}
                  </code>
                  {@render renderStatusBadge(npc.changelog_status)}
                </div>

                <div
                  class="flex shrink-0 flex-wrap items-center gap-2.5 text-xs text-muted-foreground"
                >
                  <span>
                    {formatMessage(t.dialogue.browse.conversationsCount, {
                      count: formatCount(npc.conversation_count ?? 0),
                    })}
                  </span>
                  <span aria-hidden="true">·</span>
                  <span>
                    {formatMessage(t.dialogue.browse.linesCount, {
                      count: formatCount(npc.line_count ?? 0),
                    })}
                  </span>
                  {#if (npc.redacted_line_count ?? 0) > 0}
                    <span
                      class="inline-flex items-center gap-1 rounded-full border border-warning-border bg-warning px-2 py-px text-[11px] font-medium text-warning-foreground tabular-nums"
                    >
                      <EyeOff class="size-3 shrink-0" aria-hidden="true" />
                      <span>
                        {formatMessage(t.dialogue.browse.redactedLinesCount, {
                          count: formatCount(npc.redacted_line_count ?? 0),
                        })}
                      </span>
                    </span>
                  {/if}
                  <AppLink
                    href={buildDialogueCollectionUrl(npc.collection_id, {
                      channel: queryState.channel,
                      locale: queryState.locale,
                    })}
                    title={`${t.changelog.dialogue.openReader} — ${npcTitle}`}
                    aria-label={`${t.changelog.dialogue.openReader}: ${npcTitle}`}
                    class="inline-flex h-7 shrink-0 items-center gap-1 rounded-md border border-border bg-card px-2 text-xs font-medium whitespace-nowrap text-foreground transition-colors hover:border-primary/50 hover:bg-muted hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring sm:px-2.5"
                  >
                    <BookOpen class="size-3.5 shrink-0" aria-hidden="true" />
                    <span class="hidden sm:inline">{t.changelog.dialogue.openReader}</span>
                  </AppLink>
                </div>
              </div>
            {/each}
          </div>

          <PaginationBar
            page={queryState.page}
            total={collections_page.total}
            limit={queryState.limit}
            buildPageUrl={(targetPage) =>
              buildDialogueIndexUrl({
                ...queryState,
                tab: "npc",
                sub: null,
                page: targetPage,
              })}
          />
        {/if}
      </section>
    {:else}
      <section class="flex flex-col gap-4">
        {#if showChangeFilterGroup}
          <div
            class="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border bg-card p-3.5"
          >
            {@render renderChangeFilterPills()}
          </div>
        {/if}

        <div class="text-xs text-muted-foreground">
          {formatMessage(t.dialogue.browse.summaryCount, {
            count: formatCount(filteredPools.length),
          })}
        </div>

        {#if filteredPools.length === 0}
          {@render renderEmptyState(hasActivePoolFilters, clearChangeOnly)}
        {:else}
          <div class="grid gap-3 sm:grid-cols-2">
            {#each filteredPools as pool (pool.collection_id)}
              {const desc = $derived(getPoolDescription(pool.collection_id, t))}
              <AppLink
                href={buildDialogueCollectionUrl(pool.collection_id, {
                  channel: queryState.channel,
                  locale: queryState.locale,
                })}
                prefetch
                class="group flex flex-col justify-between gap-3 rounded-xl border border-border bg-card p-4 transition-colors hover:border-primary/50 hover:bg-surface-subtle focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
              >
                <div class="flex flex-col gap-1.5">
                  <div class="flex flex-wrap items-center justify-between gap-2">
                    <div class="flex flex-wrap items-center gap-1.5">
                      <h2 class="text-base font-semibold text-foreground group-hover:text-primary">
                        {getPoolLabel(pool.collection_id, t)}
                      </h2>
                      {@render renderStatusBadge(pool.changelog_status)}
                    </div>
                    <code
                      lang="en"
                      class="rounded-md border border-border-subtle bg-surface-subtle px-2 py-0.5 font-mono text-[11px] text-muted-foreground"
                    >
                      {pool.collection_id}
                    </code>
                  </div>
                  {#if desc}
                    <p lang="en" class="font-mono text-xs text-muted-foreground">{desc}</p>
                  {/if}
                </div>

                <div class="flex items-center justify-between gap-2 text-xs text-muted-foreground">
                  <div class="flex flex-wrap items-center gap-2">
                    <span>
                      {formatMessage(t.dialogue.browse.conversationsCount, {
                        count: formatCount(pool.conversation_count ?? 0),
                      })}
                    </span>
                    <span aria-hidden="true">·</span>
                    <span>
                      {formatMessage(t.dialogue.browse.linesCount, {
                        count: formatCount(pool.line_count ?? 0),
                      })}
                    </span>
                    {#if (pool.redacted_line_count ?? 0) > 0}
                      <span
                        class="inline-flex items-center gap-1 rounded-full border border-warning-border bg-warning px-1.5 py-px text-[11px] font-medium text-warning-foreground tabular-nums"
                      >
                        <EyeOff class="size-2.5 shrink-0" aria-hidden="true" />
                        <span>
                          {formatMessage(t.dialogue.browse.redactedLinesCount, {
                            count: formatCount(pool.redacted_line_count ?? 0),
                          })}
                        </span>
                      </span>
                    {/if}
                  </div>
                  <ArrowRight
                    class="size-3.5 shrink-0 transition-transform group-hover:translate-x-0.5 group-hover:text-primary"
                    aria-hidden="true"
                  />
                </div>
              </AppLink>
            {/each}
          </div>
        {/if}
      </section>
    {/if}
  </div>
</AppShell>
