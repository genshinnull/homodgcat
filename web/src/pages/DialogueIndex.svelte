<script lang="ts">
  import { Link, router } from "@inertiajs/svelte";
  import ArrowRight from "@lucide/svelte/icons/arrow-right";
  import BookOpen from "@lucide/svelte/icons/book-open";
  import Calendar from "@lucide/svelte/icons/calendar";
  import Compass from "@lucide/svelte/icons/compass";
  import EyeOff from "@lucide/svelte/icons/eye-off";
  import Globe from "@lucide/svelte/icons/globe";
  import ListChecks from "@lucide/svelte/icons/list-checks";
  import Search from "@lucide/svelte/icons/search";
  import Tag from "@lucide/svelte/icons/tag";
  import X from "@lucide/svelte/icons/x";

  import AppShell from "@/components/AppShell.svelte";
  import DialogueQuickJump from "@/components/dialogue/DialogueQuickJump.svelte";
  import PaginationBar from "@/components/search/PaginationBar.svelte";
  import { Badge } from "@/components/ui/badge";
  import { Button } from "@/components/ui/button";
  import type { DialogueIndexPageProps, DialogueIndexQueryState } from "@/generated/types";
  import {
    buildDialogueActivityUrl,
    buildDialogueChapterUrl,
    buildDialogueCollectionUrl,
    buildDialogueIndexUrl,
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
    type DialogueTab,
    type QuestFamily,
  } from "@/lib/dialogue-url.ts";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import { replaceInertiaUrlState } from "@/lib/inertia-history.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  const CHAPTER_FAMILIES: readonly QuestFamily[] = ["AQ", "LQ", "EQ", "WQ"];
  const QUEST_FAMILIES: readonly QuestFamily[] = ["AQ", "LQ", "EQ", "WQ", "IQ"];
  const LQ_STYLES: readonly string[] = [
    "CHAPTER_STYLE_TYPE_PERSONALLINE",
    "CHAPTER_STYLE_TYPE_COOP_QUEST",
    "CHAPTER_STYLE_TYPE_TRIBAL",
  ];

  let {
    bundle,
    supported_locales,
    state: queryState,
    counts,
    filter_counts,
    quest_tags,
    chapters,
    quests_page,
    activities,
    anecdotes,
    pools,
  }: DialogueIndexPageProps = $props();

  let localFilter = $derived.by(() => {
    void queryState.channel;
    void queryState.tab;
    void queryState.locale;
    return queryState.q;
  });
  let selectedChange = $derived.by<DialogueChangeFilter>(() => {
    void queryState.channel;
    void queryState.tab;
    void queryState.locale;
    return queryState.change ?? "all";
  });
  let selectedChapterFamily = $derived<QuestFamily | null>(queryState.quest_family);
  let selectedArc = $derived<string | null>(queryState.arc);
  let selectedStyle = $derived<string | null>(queryState.chapter_style);
  let questSearchInput = $derived(queryState.q);

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const dataLang = $derived(queryState.locale === "CHS" ? "zh-Hans" : "en");
  const numberFormatter = $derived(new Intl.NumberFormat(uiLang));
  const toVersion = $derived(
    queryState.channel === "BETA" ? bundle.latest_beta : bundle.latest_rel,
  );
  const tabChangedCount = $derived(filter_counts?.changed ?? 0);
  const tabNewCount = $derived(filter_counts?.new ?? 0);
  const effectiveChange = $derived.by<DialogueChangeFilter>(() => {
    if (queryState.tab === "quests") {
      return queryState.change ?? "all";
    }
    if (selectedChange === "changed" && (toVersion === null || tabChangedCount === 0)) {
      return "all";
    }
    if (selectedChange === "new" && (toVersion === null || tabNewCount === 0)) {
      return "all";
    }
    return selectedChange;
  });
  const showChangeFilterGroup = $derived(
    toVersion !== null && (tabChangedCount > 0 || tabNewCount > 0 || effectiveChange !== "all"),
  );

  function formatCount(n: number): string {
    return numberFormatter.format(n);
  }

  const aqArcs = $derived.by<readonly string[]>(() => {
    const out: string[] = [];
    for (const ch of chapters) {
      if (ch.quest_family === "AQ" && ch.image_title && !out.includes(ch.image_title)) {
        out.push(ch.image_title);
      }
    }
    return out;
  });

  const filteredChapters = $derived.by(() => {
    const q = localFilter.trim().toLowerCase();
    return chapters.filter((ch) => {
      if (!matchesDialogueChangeFilter(ch.changelog_status, effectiveChange)) {
        return false;
      }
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
      if (q.length > 0) {
        const hay = `${ch.num} ${ch.title} ${ch.image_title} ${ch.chapter_id}`.toLowerCase();
        if (!hay.includes(q)) {
          return false;
        }
      }
      return true;
    });
  });

  const filteredQuestTags = $derived(
    quest_tags.filter((tagItem) =>
      matchesDialogueChangeFilter(tagItem.changelog_status, effectiveChange),
    ),
  );

  const filteredActivities = $derived.by(() => {
    const q = localFilter.trim().toLowerCase();
    return activities.filter((act) => {
      if (!matchesDialogueChangeFilter(act.changelog_status, effectiveChange)) {
        return false;
      }
      if (q.length === 0) {
        return true;
      }
      return (act.title ?? "").toLowerCase().includes(q) || String(act.activity_id).includes(q);
    });
  });

  const filteredAnecdotes = $derived.by(() => {
    const q = localFilter.trim().toLowerCase();
    return anecdotes.filter((item) => {
      if (!matchesDialogueChangeFilter(item.changelog_status, effectiveChange)) {
        return false;
      }
      if (q.length === 0) {
        return true;
      }
      return (
        (item.title ?? "").toLowerCase().includes(q) ||
        item.collection_id.toLowerCase().includes(q) ||
        String(item.source_id ?? "").includes(q)
      );
    });
  });

  const filteredPools = $derived(
    pools.filter((pool) => matchesDialogueChangeFilter(pool.changelog_status, effectiveChange)),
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
    { id: "pools", label: t.dialogue.tabs.pools, count: counts.pools },
  ]);

  const questRangeText = $derived.by(() => {
    const items = quests_page?.quests ?? [];
    if (quests_page === null || quests_page.total === 0) {
      return formatMessage(t.dialogue.browse.summaryCount, { count: 0 });
    }
    const start = quests_page.offset + 1;
    const end = quests_page.offset + items.length;
    return formatMessage(t.dialogue.browse.summaryRange, {
      start: formatCount(start),
      end: formatCount(end),
      total: formatCount(quests_page.total),
    });
  });

  function syncClientTabUrl(nextChange: DialogueChangeFilter = selectedChange): void {
    if (typeof window === "undefined" || queryState.tab === "quests") {
      return;
    }
    const nextState: DialogueIndexQueryState = {
      ...queryState,
      channel: queryState.channel,
      quest_family: queryState.tab === "chapters" ? selectedChapterFamily : null,
      chapter_style:
        queryState.tab === "chapters" && selectedChapterFamily === "LQ" ? selectedStyle : null,
      arc: queryState.tab === "chapters" && selectedChapterFamily === "AQ" ? selectedArc : null,
      q:
        queryState.tab === "chapters" ||
        queryState.tab === "events" ||
        queryState.tab === "anecdotes"
          ? localFilter.trim()
          : "",
      change: nextChange,
    };
    const nextUrl = buildDialogueIndexUrl(nextState);
    replaceInertiaUrlState(nextUrl, nextState);
  }

  function selectChangeFilter(nextChange: DialogueChangeFilter): void {
    if (queryState.tab === "quests") {
      if (nextChange === (queryState.change ?? "all")) {
        return;
      }
      navigateQuests({ change: nextChange, page: 1 });
      return;
    }
    selectedChange = nextChange;
    syncClientTabUrl(nextChange);
  }

  function switchChannel(next: Channel): void {
    if (next === queryState.channel) {
      return;
    }
    router.get(
      buildDialogueIndexUrl({
        ...queryState,
        channel: next,
        quest_family:
          queryState.tab === "chapters" ? selectedChapterFamily : queryState.quest_family,
        chapter_style:
          queryState.tab === "chapters" && selectedChapterFamily === "LQ" ? selectedStyle : null,
        arc: queryState.tab === "chapters" && selectedChapterFamily === "AQ" ? selectedArc : null,
        q:
          queryState.tab === "quests"
            ? queryState.q
            : queryState.tab === "chapters" ||
                queryState.tab === "events" ||
                queryState.tab === "anecdotes"
              ? localFilter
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
    router.get(
      buildDialogueIndexUrl({
        ...queryState,
        locale: next,
        quest_family:
          queryState.tab === "chapters" ? selectedChapterFamily : queryState.quest_family,
        chapter_style:
          queryState.tab === "chapters" && selectedChapterFamily === "LQ" ? selectedStyle : null,
        arc: null,
        q:
          queryState.tab === "quests"
            ? queryState.q
            : queryState.tab === "chapters" ||
                queryState.tab === "events" ||
                queryState.tab === "anecdotes"
              ? localFilter
              : "",
        change: effectiveChange,
        page: 1,
      }),
    );
  }

  function navigateQuests(overrides: Partial<DialogueIndexPageProps["state"]>): void {
    router.get(
      buildDialogueIndexUrl({
        ...queryState,
        tab: "quests",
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

      {#if toVersion !== null && tabChangedCount > 0}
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

      {#if toVersion !== null && tabNewCount > 0}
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
  <div class="flex flex-col gap-4">
    <div class="flex flex-col gap-3">
      <div class="flex min-h-8.5 flex-wrap items-center justify-between gap-3">
        <h1 class="text-xl font-semibold tracking-tight">{t.dialogue.heading}</h1>

        <div
          role="group"
          aria-label={t.search.dataLocaleLabel}
          class="inline-flex items-center gap-0.5 rounded-lg border border-border bg-surface-subtle p-0.5"
        >
          {#each supported_locales as loc (loc)}
            <button
              type="button"
              aria-pressed={queryState.locale === loc}
              onclick={() => switchLocale(loc)}
              class={cn(
                "inline-flex h-7 items-center rounded-md px-2.5 font-mono text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                queryState.locale === loc
                  ? "bg-primary font-semibold text-primary-foreground"
                  : "text-muted-foreground hover:bg-muted hover:text-foreground",
              )}
            >
              <span lang="en">{loc}</span>
            </button>
          {/each}
        </div>
      </div>

      <DialogueQuickJump
        channel={queryState.channel}
        locale={queryState.locale}
        shortSha={bundle.short_sha}
      />

      <nav
        aria-label={t.dialogue.tabsAriaLabel}
        class="-mb-px flex items-center gap-1 overflow-x-auto border-b border-border"
      >
        {#each tabItems as tab (tab.id)}
          {@const active = queryState.tab === tab.id}
          <Link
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
            {:else}
              <Globe class="size-4" aria-hidden="true" />
            {/if}
            <span>{tab.label}</span>
            <span
              class="rounded-full bg-surface-subtle px-2 py-0.5 font-mono text-xs text-muted-foreground"
            >
              {formatCount(tab.count)}
            </span>
          </Link>
        {/each}
      </nav>
    </div>

    {#if queryState.tab === "chapters"}
      <section class="flex flex-col gap-4">
        <div class="flex flex-col gap-3 rounded-xl border border-border bg-card p-3.5">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex flex-wrap items-center gap-1.5">
              <button
                type="button"
                aria-pressed={selectedChapterFamily === null}
                onclick={() => {
                  selectedChapterFamily = null;
                  selectedArc = null;
                  selectedStyle = null;
                  syncClientTabUrl();
                }}
                class={cn(
                  "inline-flex h-7 items-center rounded-full border px-2.5 text-xs font-medium transition-colors",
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
                    syncClientTabUrl();
                  }}
                  class={cn(
                    "inline-flex h-7 items-center gap-1.5 rounded-full border px-2.5 text-xs font-medium transition-colors",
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

            <div class="relative w-full sm:w-64">
              <Search
                class="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground"
                aria-hidden="true"
              />
              <input
                type="search"
                bind:value={localFilter}
                oninput={() => syncClientTabUrl()}
                aria-label={t.dialogue.browse.filterChaptersPlaceholder}
                placeholder={t.dialogue.browse.filterChaptersPlaceholder}
                class="h-8 w-full rounded-md border border-input bg-background pr-7 pl-8 text-xs text-foreground outline-none placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/40"
              />
              {#if localFilter.length > 0}
                <button
                  type="button"
                  onclick={() => {
                    localFilter = "";
                    syncClientTabUrl();
                  }}
                  aria-label={t.controls.clearInput}
                  class="absolute top-1/2 right-1.5 inline-flex size-5 -translate-y-1/2 items-center justify-center rounded-sm text-muted-foreground hover:bg-muted hover:text-foreground"
                >
                  <X class="size-3" aria-hidden="true" />
                </button>
              {/if}
            </div>
          </div>

          {#if showChangeFilterGroup}
            <div class="flex flex-wrap items-center gap-2 border-t border-border-subtle pt-2.5">
              {@render renderChangeFilterPills()}
            </div>
          {/if}

          {#if selectedChapterFamily === "AQ" && aqArcs.length > 0}
            <div class="flex flex-wrap items-center gap-1.5 border-t border-border-subtle pt-2.5">
              <button
                type="button"
                aria-pressed={selectedArc === null}
                onclick={() => {
                  selectedArc = null;
                  syncClientTabUrl();
                }}
                class={cn(
                  "inline-flex h-6 items-center rounded-md border px-2 text-xs transition-colors",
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
                    syncClientTabUrl();
                  }}
                  class={cn(
                    "inline-flex h-6 items-center rounded-md border px-2 text-xs transition-colors",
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
                  syncClientTabUrl();
                }}
                class={cn(
                  "inline-flex h-6 items-center rounded-md border px-2 text-xs transition-colors",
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
                    syncClientTabUrl();
                  }}
                  class={cn(
                    "inline-flex h-6 items-center rounded-md border px-2 text-xs transition-colors",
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
        </div>

        <div class="text-xs text-muted-foreground">
          {formatMessage(t.dialogue.browse.summaryCount, {
            count: formatCount(filteredChapters.length),
          })}
        </div>

        {#if filteredChapters.length === 0}
          <div
            class="rounded-xl border border-dashed border-border bg-card/50 px-6 py-10 text-center text-sm text-muted-foreground"
          >
            {t.dialogue.browse.emptyResults}
          </div>
        {:else}
          <div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {#each filteredChapters as ch (ch.chapter_id)}
              {@const styleBadge = getKnownChapterStyleBadge(ch.chapter_style, t)}
              <Link
                href={buildDialogueChapterUrl(ch.chapter_id, queryState.locale, queryState.channel)}
                prefetch
                class="group flex flex-col justify-between gap-3 rounded-xl border border-border bg-card p-4 transition-colors hover:border-primary/50 hover:bg-surface-subtle focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
              >
                <div class="flex flex-col gap-1.5">
                  <div class="flex flex-wrap items-center gap-1.5">
                    <Badge variant="secondary" class="font-mono" lang="en">
                      {ch.quest_family}
                    </Badge>
                    {#if ch.image_title}
                      <span
                        lang={dataLang}
                        class="rounded-md border border-border-subtle bg-surface-subtle px-1.5 py-0.5 text-[11px] text-muted-foreground"
                      >
                        {ch.image_title}
                      </span>
                    {/if}
                    {#if styleBadge !== null}
                      <span class="text-[11px] text-muted-foreground">
                        {styleBadge}
                      </span>
                    {/if}
                    {@render renderStatusBadge(ch.changelog_status)}
                  </div>
                  {#if ch.num}
                    <span lang={dataLang} class="text-xs text-muted-foreground">{ch.num}</span>
                  {/if}
                  <h2
                    lang={ch.title ? dataLang : undefined}
                    class="text-sm font-semibold text-foreground transition-colors group-hover:text-primary"
                  >
                    {ch.title ||
                      formatMessage(t.dialogue.browse.untitledChapter, { id: ch.chapter_id })}
                  </h2>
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
                  </div>
                  <ArrowRight
                    class="size-3.5 shrink-0 text-muted-foreground transition-transform group-hover:translate-x-0.5 group-hover:text-primary"
                    aria-hidden="true"
                  />
                </div>
              </Link>
            {/each}
          </div>
        {/if}
      </section>
    {:else if queryState.tab === "quests"}
      <section class="flex flex-col gap-4">
        <div class="flex flex-col gap-3 rounded-xl border border-border bg-card p-3.5">
          <div class="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              aria-pressed={queryState.quest_family === null}
              onclick={() => navigateQuests({ quest_family: null, page: 1 })}
              class={cn(
                "inline-flex h-7 items-center rounded-full border px-2.5 text-xs font-medium transition-colors",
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
                  "inline-flex h-7 items-center gap-1.5 rounded-full border px-2.5 text-xs font-medium transition-colors",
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

          <div
            class="flex flex-col gap-2.5 border-t border-border-subtle pt-2.5 lg:flex-row lg:items-center"
          >
            <form
              onsubmit={handleQuestSearchSubmit}
              class="flex min-w-0 flex-1 items-center gap-1.5"
            >
              <div class="relative min-w-0 flex-1">
                <Search
                  class="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground"
                  aria-hidden="true"
                />
                <input
                  type="search"
                  bind:value={questSearchInput}
                  aria-label={t.dialogue.browse.filterQuestsPlaceholder}
                  placeholder={t.dialogue.browse.filterQuestsPlaceholder}
                  class="h-8 w-full rounded-md border border-input bg-background pr-7 pl-8 text-xs text-foreground outline-none placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/40"
                />
                {#if questSearchInput.length > 0 || queryState.q.length > 0}
                  <button
                    type="button"
                    onclick={clearQuestSearch}
                    aria-label={t.dialogue.browse.clearQuestSearch}
                    title={t.dialogue.browse.clearQuestSearch}
                    class="absolute top-1/2 right-1.5 inline-flex size-5 -translate-y-1/2 items-center justify-center rounded-sm text-muted-foreground hover:bg-muted hover:text-foreground"
                  >
                    <X class="size-3" aria-hidden="true" />
                  </button>
                {/if}
              </div>
              <Button type="submit" size="sm" variant="secondary">
                {t.search.submit}
              </Button>
            </form>

            {@render renderChangeFilterPills()}
          </div>
        </div>

        <div class="text-xs text-muted-foreground">{questRangeText}</div>

        {#if quests_page === null || (quests_page.quests?.length ?? 0) === 0}
          <div
            class="rounded-xl border border-dashed border-border bg-card/50 px-6 py-10 text-center text-sm text-muted-foreground"
          >
            {t.dialogue.browse.emptyResults}
          </div>
        {:else}
          <div
            class="flex flex-col divide-y divide-border-subtle overflow-hidden rounded-xl border border-border bg-card"
          >
            {#each quests_page.quests ?? [] as quest (quest.collection_id)}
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
                    <Link
                      href={buildDialogueCollectionUrl(quest.collection_id, {
                        channel: queryState.channel,
                        locale: queryState.locale,
                      })}
                      class="text-sm font-semibold text-foreground hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                    >
                      <span lang={dataLang}>
                        {quest.title ||
                          formatMessage(t.dialogue.browse.untitledCollection, {
                            id: quest.collection_id,
                          })}
                      </span>
                    </Link>
                    <code lang="en" class="font-mono text-[11px] text-muted-foreground">
                      {quest.collection_id}
                    </code>
                    {@render renderStatusBadge(quest.changelog_status)}
                  </div>

                  <div class="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                    {#if quest.chapter_id !== null && quest.chapter_id !== undefined}
                      <Link
                        href={buildDialogueChapterUrl(
                          quest.chapter_id,
                          queryState.locale,
                          queryState.channel,
                        )}
                        class="hover:text-primary hover:underline"
                      >
                        <span lang={dataLang}>
                          {[quest.chapter_num, quest.chapter_title].filter(Boolean).join(" ")}
                        </span>
                      </Link>
                    {/if}
                    {#if quest.quest_tag}
                      <Link
                        href={buildDialogueTagUrl(
                          quest.quest_tag,
                          queryState.locale,
                          queryState.channel,
                        )}
                        class="inline-flex items-center gap-1 rounded-full border border-border-subtle bg-surface-subtle px-2 py-px text-[11px] text-muted-foreground hover:border-primary/40 hover:text-primary"
                      >
                        <Tag class="size-3" aria-hidden="true" />
                        <span>{getQuestTagLabel(quest.quest_tag, t)}</span>
                        <span lang="en" class="font-mono text-[10px] opacity-75">
                          {quest.quest_tag}
                        </span>
                      </Link>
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
                  <Link
                    href={buildDialogueCollectionUrl(quest.collection_id, {
                      channel: queryState.channel,
                      locale: queryState.locale,
                    })}
                    aria-label={quest.title || quest.collection_id}
                    class="inline-flex size-7 items-center justify-center rounded-md border border-border-subtle bg-card text-muted-foreground transition-colors hover:border-primary/50 hover:text-primary"
                  >
                    <ArrowRight class="size-3.5" aria-hidden="true" />
                  </Link>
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
      </section>
    {:else if queryState.tab === "tags"}
      <section class="flex flex-col gap-4">
        <div class="flex flex-wrap items-center justify-between gap-3">
          <p class="max-w-3xl text-xs leading-relaxed text-muted-foreground">
            {t.dialogue.browse.tagsIntro}
          </p>
          {@render renderChangeFilterPills()}
        </div>

        {#if filteredQuestTags.length === 0}
          <div
            class="rounded-xl border border-dashed border-border bg-card/50 px-6 py-10 text-center text-sm text-muted-foreground"
          >
            {t.dialogue.browse.emptyResults}
          </div>
        {:else}
          <div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {#each filteredQuestTags as tagItem (tagItem.tag)}
              <Link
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
              </Link>
            {/each}
          </div>
        {/if}
      </section>
    {:else if queryState.tab === "events"}
      <section class="flex flex-col gap-4">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="flex flex-wrap items-center gap-2.5">
            <span class="text-xs text-muted-foreground">
              {formatMessage(t.dialogue.browse.summaryCount, {
                count: formatCount(filteredActivities.length),
              })}
            </span>
            {@render renderChangeFilterPills()}
          </div>
          <div class="relative w-full sm:w-72">
            <Search
              class="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground"
              aria-hidden="true"
            />
            <input
              type="search"
              bind:value={localFilter}
              oninput={() => syncClientTabUrl()}
              aria-label={t.dialogue.browse.filterEventsPlaceholder}
              placeholder={t.dialogue.browse.filterEventsPlaceholder}
              class="h-8 w-full rounded-md border border-input bg-card pr-7 pl-8 text-xs text-foreground outline-none placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/40"
            />
            {#if localFilter.length > 0}
              <button
                type="button"
                onclick={() => {
                  localFilter = "";
                  syncClientTabUrl();
                }}
                aria-label={t.controls.clearInput}
                class="absolute top-1/2 right-1.5 inline-flex size-5 -translate-y-1/2 items-center justify-center rounded-sm text-muted-foreground hover:bg-muted hover:text-foreground"
              >
                <X class="size-3" aria-hidden="true" />
              </button>
            {/if}
          </div>
        </div>

        {#if filteredActivities.length === 0}
          <div
            class="rounded-xl border border-dashed border-border bg-card/50 px-6 py-10 text-center text-sm text-muted-foreground"
          >
            {t.dialogue.browse.emptyResults}
          </div>
        {:else}
          <div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {#each filteredActivities as act (act.activity_id)}
              <Link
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
              </Link>
            {/each}
          </div>
        {/if}
      </section>
    {:else if queryState.tab === "anecdotes"}
      <section class="flex flex-col gap-4">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
            <span>
              {formatMessage(t.dialogue.browse.summaryCount, {
                count: formatCount(filteredAnecdotes.length),
              })}
            </span>
            <Badge variant="outline">{getCollectionKindLabel("anecdote", t)}</Badge>
            {@render renderChangeFilterPills()}
          </div>
          <div class="relative w-full sm:w-72">
            <Search
              class="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground"
              aria-hidden="true"
            />
            <input
              type="search"
              bind:value={localFilter}
              oninput={() => syncClientTabUrl()}
              aria-label={t.dialogue.browse.filterAnecdotesPlaceholder}
              placeholder={t.dialogue.browse.filterAnecdotesPlaceholder}
              class="h-8 w-full rounded-md border border-input bg-card pr-7 pl-8 text-xs text-foreground outline-none placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/40"
            />
            {#if localFilter.length > 0}
              <button
                type="button"
                onclick={() => {
                  localFilter = "";
                  syncClientTabUrl();
                }}
                aria-label={t.controls.clearInput}
                class="absolute top-1/2 right-1.5 inline-flex size-5 -translate-y-1/2 items-center justify-center rounded-sm text-muted-foreground hover:bg-muted hover:text-foreground"
              >
                <X class="size-3" aria-hidden="true" />
              </button>
            {/if}
          </div>
        </div>

        {#if filteredAnecdotes.length === 0}
          <div
            class="rounded-xl border border-dashed border-border bg-card/50 px-6 py-10 text-center text-sm text-muted-foreground"
          >
            {t.dialogue.browse.emptyResults}
          </div>
        {:else}
          <div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {#each filteredAnecdotes as item (item.collection_id)}
              <Link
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
                    lang={dataLang}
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
              </Link>
            {/each}
          </div>
        {/if}
      </section>
    {:else}
      <section class="flex flex-col gap-4">
        <div
          class="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border-subtle bg-surface-subtle px-4 py-3"
        >
          <p class="max-w-3xl text-xs leading-relaxed text-muted-foreground">
            {t.dialogue.browse.poolsIntro}
          </p>
          {@render renderChangeFilterPills()}
        </div>

        {#if filteredPools.length === 0}
          <div
            class="rounded-xl border border-dashed border-border bg-card/50 px-6 py-10 text-center text-sm text-muted-foreground"
          >
            {t.dialogue.browse.emptyResults}
          </div>
        {:else}
          <div class="grid gap-3 sm:grid-cols-2">
            {#each filteredPools as pool (pool.collection_id)}
              {@const desc = getPoolDescription(pool.collection_id, t)}
              <Link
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
                    <p class="text-xs leading-relaxed text-muted-foreground">{desc}</p>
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
              </Link>
            {/each}
          </div>
        {/if}
      </section>
    {/if}
  </div>
</AppShell>
