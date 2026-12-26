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
  import { buildChapterLabel, localeToHtmlLang } from "@/components/dialogue/dialogue-ui.ts";
  import DialogueQuickJump from "@/components/dialogue/DialogueQuickJump.svelte";
  import PaginationBar from "@/components/search/PaginationBar.svelte";
  import {
    AppLink,
    EmptyState,
    FilterPillBar,
    LocaleSwitcher,
    SearchInput,
    SegmentedToggle,
    StatusBadge,
    type FilterPillOption,
  } from "@/components/shared";
  import { Badge } from "@/components/ui/badge";
  import { Button } from "@/components/ui/button";
  import type { DialogueIndexPageProps, DialogueIndexQueryState } from "@/generated/types";
  import * as dlgFilter from "@/lib/dialogue-filter.ts";
  import * as dlgUrl from "@/lib/dialogue-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import { replaceInertiaUrlState } from "@/lib/inertia-history.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  interface CardBadge {
    label: string;
    outline?: boolean;
    mono?: boolean;
    lang?: string;
  }
  interface BrowseCard {
    key: string | number;
    href: string;
    title: string;
    titleLang?: string;
    badges?: CardBadge[];
    tagIcon?: boolean;
    code?: string;
    codePos?: "inline" | "below" | "pill";
    status?: "changed" | "new" | null;
    eyebrow?: string | null;
    desc?: string | null;
    descMono?: boolean;
    seriesIds?: readonly number[];
    metrics: string[];
    redacted?: number | null;
    voiced?: number | null;
    tight?: boolean;
  }

  const CHAPTER_FAMILIES: readonly dlgUrl.QuestFamily[] = ["AQ", "LQ", "EQ", "WQ"];
  const QUEST_FAMILIES: readonly dlgUrl.QuestFamily[] = ["AQ", "LQ", "EQ", "WQ", "IQ"];
  const MODE_SUBS: readonly dlgUrl.DialogueModeSub[] = ["homeworld", "gcg", "role_combat"];
  const LQ_STYLES = [
    "CHAPTER_STYLE_TYPE_PERSONALLINE",
    "CHAPTER_STYLE_TYPE_COOP_QUEST",
    "CHAPTER_STYLE_TYPE_TRIBAL",
  ] as const;
  const STRETCHED_CARD_CLS =
    "archival-card relative flex flex-col justify-between gap-3 p-4 transition-colors has-[[data-card-link]:focus-visible]:outline-2 has-[[data-card-link]:focus-visible]:outline-offset-2 has-[[data-card-link]:focus-visible]:outline-ring has-[[data-card-link]:hover]:border-primary/50 has-[[data-card-link]:hover]:bg-surface-subtle [&:has([data-card-link]:hover)_[data-card-arrow]]:translate-x-0.5 [&:has([data-card-link]:hover)_[data-card-arrow]]:text-primary [&:has([data-card-link]:hover)_[data-card-title]]:text-primary";
  const LINK_CARD_CLS =
    "archival-card group flex flex-col justify-between p-4 transition-colors hover:border-primary/50 hover:bg-surface-subtle focus-visible:outline-offset-2";

  let p: DialogueIndexPageProps = $props();
  const s = $derived(p.state);
  const dt = $derived(i18n.t.dialogue);
  const bt = $derived(dt.browse);
  const tab = $derived(s.tab);
  const dataLang = $derived(localeToHtmlLang(s.locale));
  const toVersion = $derived(s.channel === "BETA" ? p.bundle.latest_beta : p.bundle.latest_rel);
  const isSeriesMode = $derived(tab === "quests" && s.quests_view === "series");
  const isServerTab = $derived((tab === "quests" && !isSeriesMode) || tab === "npc");
  const isClientFilterTab = $derived(
    tab === "chapters" ||
      isSeriesMode ||
      tab === "events" ||
      tab === "anecdotes" ||
      tab === "modes",
  );
  const scopeKey = $derived(
    `${s.channel}:${tab}:${s.sub ?? ""}:${s.quests_view ?? ""}:${s.locale}`,
  );

  let selectedModeSub = $derived.by<dlgUrl.DialogueModeSub | null>(
    () => (
      void scopeKey,
      tab === "modes" && (s.sub === "homeworld" || s.sub === "gcg" || s.sub === "role_combat")
        ? s.sub
        : null
    ),
  );
  let localFilter = $derived.by(() => (void scopeKey, s.q));
  let serverSearchInput = $derived.by(() => (void scopeKey, s.q));
  let selectedChange = $derived.by<dlgUrl.DialogueChangeFilter>(
    () => (void scopeKey, s.change ?? "all"),
  );
  let selectedFamily = $derived.by<dlgUrl.QuestFamily | null>(
    () => (void scopeKey, s.quest_family),
  );
  let selectedArc = $derived<string | null>(s.arc);
  let selectedStyle = $derived<string | null>(s.chapter_style);

  let urlSyncTimer: ReturnType<typeof setTimeout> | null = null;
  const clearTimer = () => {
    if (urlSyncTimer !== null) clearTimeout(urlSyncTimer);
    urlSyncTimer = null;
  };
  const cleanupUrlSync: Attachment = () => (void scopeKey, clearTimer);

  const aqArcs = $derived([
    ...new Set(
      p.chapters
        .filter((ch) => ch.quest_family === "AQ" && ch.image_title)
        .map((ch) => ch.image_title!),
    ),
  ]);
  const preparedFilter = $derived(dlgFilter.prepareFilterQuery(localFilter));

  const baseItems = $derived.by(() => {
    if (tab === "chapters") {
      return p.chapters.filter(
        (ch) =>
          (!selectedFamily || ch.quest_family === selectedFamily) &&
          (selectedFamily !== "AQ" || !selectedArc || ch.image_title === selectedArc) &&
          (selectedFamily !== "LQ" || !selectedStyle || ch.chapter_style === selectedStyle) &&
          dlgFilter.matchesChapterQuery(ch, preparedFilter),
      );
    }
    if (isSeriesMode) {
      return (p.quest_series ?? []).filter(
        (it) =>
          (!selectedFamily || (it.quest_families ?? []).includes(selectedFamily)) &&
          dlgFilter.matchesQuestSeriesQuery(it, preparedFilter),
      );
    }
    if (tab === "events")
      return p.activities.filter((a) => dlgFilter.matchesActivityQuery(a, preparedFilter));
    if (tab === "anecdotes")
      return p.anecdotes.filter((a) => dlgFilter.matchesAnecdoteQuery(a, preparedFilter));
    if (tab === "modes")
      return dlgFilter.filterModeCollections(p.collections ?? [], selectedModeSub, preparedFilter);
    return tab === "tags" ? p.quest_tags : p.pools;
  });

  const activeChangeCounts = $derived(
    isServerTab
      ? { changed: p.filter_counts?.changed ?? 0, new: p.filter_counts?.new ?? 0 }
      : dlgFilter.countDialogueChanges(baseItems),
  );
  const effectiveChange = $derived<dlgUrl.DialogueChangeFilter>(
    toVersion === null ? "all" : isServerTab ? (s.change ?? "all") : selectedChange,
  );
  const showChangeGroup = $derived(
    toVersion !== null &&
      (activeChangeCounts.changed > 0 || activeChangeCounts.new > 0 || effectiveChange !== "all"),
  );

  const byChange = <T extends { readonly changelog_status?: "changed" | "new" | null }>(
    items: readonly T[],
  ) => items.filter((x) => dlgUrl.matchesDialogueChangeFilter(x.changelog_status, effectiveChange));
  const famBadges = (fams?: readonly string[] | null): CardBadge[] =>
    (fams ?? []).map((label) => ({ label, mono: true, lang: "en" }));
  const previewTitles = (titles?: readonly string[], skip?: string | null) => {
    const list = (titles ?? []).map((x) => x.trim()).filter(Boolean);
    return !list.length ||
      (skip !== undefined && list.length === 1 && list[0] === (skip ?? "").trim())
      ? null
      : list.join(" · ");
  };
  const colHref = (id: string) =>
    dlgUrl.buildDialogueCollectionUrl(id, { channel: s.channel, locale: s.locale });

  const activeCards = $derived.by<readonly BrowseCard[]>(() => {
    const cnt = (tpl: string, n?: number | null) => i18n.count(tpl, n ?? 0);
    const titleOf = (raw: string | null | undefined, tpl: string, id: string | number) =>
      raw?.trim()
        ? { title: raw, titleLang: dataLang }
        : { title: i18n.fmt(tpl, { id }), titleLang: undefined };
    if (tab === "chapters") {
      return byChange(baseItems as typeof p.chapters).map((ch) => {
        const style = dlgUrl.getKnownChapterStyleBadge(ch.chapter_style, i18n.t);
        return {
          key: ch.chapter_id,
          href: dlgUrl.buildDialogueChapterUrl(ch.chapter_id, s.locale, s.channel),
          ...titleOf(ch.title, bt.untitledChapter, ch.chapter_id),
          badges: [
            { label: ch.quest_family, mono: true, lang: "en" },
            ...(ch.image_title ? [{ label: ch.image_title, outline: true, lang: dataLang }] : []),
            ...(style ? [{ label: style, outline: true }] : []),
          ],
          status: ch.changelog_status,
          eyebrow: ch.num,
          desc: previewTitles(ch.quest_titles, ch.title),
          seriesIds: ch.series_ids ?? [],
          metrics: [cnt(bt.questsCount, ch.quest_count), cnt(bt.linesCount, ch.line_count)],
          redacted: ch.redacted_line_count,
          voiced: ch.redacted_voiced_line_count,
        };
      });
    }
    if (isSeriesMode) {
      return byChange(baseItems as NonNullable<typeof p.quest_series>).map((item) => ({
        key: item.series_id,
        href: dlgUrl.buildDialogueSeriesUrl(item.series_id, s.locale, s.channel),
        ...titleOf(item.title, bt.untitledSeries, item.series_id),
        badges: famBadges(item.quest_families),
        code: `series:${item.series_id}`,
        codePos: "inline",
        status: item.changelog_status,
        desc: previewTitles(item.quest_titles),
        metrics: [
          cnt(bt.questsCount, item.quest_count),
          ...((item.chapter_count ?? 0) > 0 ? [cnt(bt.chaptersCount, item.chapter_count)] : []),
          cnt(bt.linesCount, item.line_count),
        ],
        redacted: item.redacted_line_count,
        voiced: item.redacted_voiced_line_count,
      }));
    }
    if (tab === "tags") {
      return byChange(p.quest_tags).map((x) => ({
        key: x.tag,
        href: dlgUrl.buildDialogueTagUrl(x.tag, s.locale, s.channel),
        title: dlgUrl.getQuestTagLabel(x.tag, i18n.t),
        tagIcon: true,
        badges: famBadges(x.quest_families),
        code: x.tag,
        codePos: "below",
        status: x.changelog_status,
        metrics: [cnt(bt.questsCount, x.quest_count), cnt(bt.linesCount, x.line_count)],
      }));
    }
    if (tab === "events") {
      return byChange(baseItems as typeof p.activities).map((a) => ({
        key: a.activity_id,
        href: dlgUrl.buildDialogueActivityUrl(a.activity_id, s.locale, s.channel),
        ...titleOf(a.title, bt.untitledActivity, a.activity_id),
        code: `activity:${a.activity_id}`,
        codePos: "inline",
        status: a.changelog_status,
        metrics: [cnt(bt.linksCount, a.link_count)],
        tight: true,
      }));
    }
    if (tab === "anecdotes" || tab === "modes") {
      const isModes = tab === "modes";
      return byChange(baseItems as NonNullable<typeof p.collections>).map((x) => ({
        key: x.collection_id,
        href: colHref(x.collection_id),
        ...titleOf(x.title, bt.untitledCollection, x.collection_id),
        badges: [{ label: dlgUrl.getCollectionKindLabel(isModes ? x.kind : "anecdote", i18n.t) }],
        code: x.collection_id,
        codePos: "inline",
        status: x.changelog_status,
        metrics: [
          ...(isModes ? [cnt(bt.conversationsCount, x.conversation_count)] : []),
          cnt(bt.linesCount, x.line_count),
        ],
        redacted: x.redacted_line_count,
        tight: true,
      }));
    }
    return tab === "pools"
      ? byChange(p.pools).map((pool) => ({
          key: pool.collection_id,
          href: colHref(pool.collection_id),
          title: dlgUrl.getPoolLabel(pool.collection_id, i18n.t),
          code: pool.collection_id,
          codePos: "pill",
          status: pool.changelog_status,
          desc: dlgUrl.getPoolDescription(pool.collection_id, i18n.t),
          descMono: true,
          metrics: [
            cnt(bt.conversationsCount, pool.conversation_count),
            cnt(bt.linesCount, pool.line_count),
          ],
          redacted: pool.redacted_line_count,
        }))
      : [];
  });

  const hasActiveFilters = $derived(
    effectiveChange !== "all" ||
      (isServerTab
        ? s.q.trim().length > 0 ||
          serverSearchInput.trim().length > 0 ||
          (tab === "quests" && s.quest_family !== null)
        : (isClientFilterTab && localFilter.trim().length > 0) ||
          (tab === "chapters" &&
            (selectedFamily !== null || selectedArc !== null || selectedStyle !== null)) ||
          (isSeriesMode && selectedFamily !== null) ||
          (tab === "modes" && selectedModeSub !== null)),
  );

  const tabItems = $derived([
    ["chapters", BookOpen, dt.tabs.chapters, p.counts.chapters],
    ["quests", ListChecks, dt.tabs.quests, p.counts.quests],
    ["tags", Tag, dt.tabs.tags, p.counts.quest_tags ?? p.quest_tags.length],
    ["events", Calendar, dt.tabs.events, p.counts.activities],
    ["anecdotes", Compass, dt.tabs.anecdotes, p.counts.anecdotes],
    [
      "modes",
      Gamepad2,
      dt.tabs.modes,
      (p.counts.homeworld ?? 0) + (p.counts.gcg ?? 0) + (p.counts.role_combat ?? 0),
    ],
    ["npc", Users, dt.tabs.npc, p.counts.npc ?? 0],
    ["pools", Archive, dt.tabs.pools, p.counts.pools],
  ] as const);

  const changeOptions = $derived.by<readonly FilterPillOption<dlgUrl.DialogueChangeFilter>[]>(
    () => {
      const isBeta = s.channel === "BETA";
      const mk = (
        value: "changed" | "new",
        n: number,
        betaLbl: string,
        relLbl: string,
        tone: "mod" | "add",
      ): FilterPillOption<dlgUrl.DialogueChangeFilter>[] =>
        toVersion && (n > 0 || effectiveChange === value)
          ? [
              {
                value,
                label: isBeta ? betaLbl : i18n.fmt(relLbl, { to: toVersion }),
                count: i18n.num(n),
                tone,
              },
            ]
          : [];
      return [
        { value: "all", label: bt.filterAll },
        ...mk("changed", activeChangeCounts.changed, bt.filterBetaChanged, bt.filterChanged, "mod"),
        ...mk("new", activeChangeCounts.new, bt.filterBetaNew, bt.filterNew, "add"),
      ];
    },
  );

  const questsViewOpts = $derived([
    {
      value: "quests" as dlgUrl.DialogueQuestsView,
      label: bt.questsViewAll,
      icon: ListChecks,
      badge: i18n.num(p.counts.quests),
    },
    {
      value: "series" as dlgUrl.DialogueQuestsView,
      label: bt.questsViewSeries,
      icon: Layers,
      badge: i18n.num(p.counts.quest_series ?? (p.quest_series ?? []).length),
    },
  ]);

  const familyOpts = $derived<readonly FilterPillOption<dlgUrl.QuestFamily | null>[]>([
    { value: null, label: dt.families.all },
    ...(tab === "chapters" ? CHAPTER_FAMILIES : QUEST_FAMILIES).map((fam) => ({
      value: fam,
      label: dlgUrl.getQuestFamilyLabel(fam, i18n.t),
      code: fam,
    })),
  ]);

  const modeSubOpts = $derived<readonly FilterPillOption<dlgUrl.DialogueModeSub | null>[]>([
    { value: null, label: bt.filterAll },
    ...MODE_SUBS.map((id) => ({
      value: id,
      label: dt.subTabs[id],
      count: i18n.num(p.counts[id] ?? 0),
    })),
  ]);

  const chapterSubFilter = $derived(
    tab !== "chapters"
      ? null
      : selectedFamily === "AQ" && aqArcs.length > 0
        ? {
            items: [
              { value: null as string | null, label: bt.allArcs },
              ...aqArcs.map((v) => ({ value: v, label: v })),
            ],
            selected: selectedArc,
            lang: dataLang as string | undefined,
            onSelect: (v: string | null) => ((selectedArc = v), syncClientUrl()),
          }
        : selectedFamily === "LQ"
          ? {
              items: [
                { value: null as string | null, label: dt.chapterStyles.all },
                ...LQ_STYLES.map((k) => ({
                  value: k,
                  label: dlgUrl.getChapterStyleLabel(k, i18n.t),
                })),
              ],
              selected: selectedStyle,
              lang: undefined,
              onSelect: (v: string | null) => ((selectedStyle = v), syncClientUrl()),
            }
          : null,
  );

  const clientPlaceholder = $derived(
    isSeriesMode
      ? bt.filterSeriesPlaceholder
      : tab === "modes" && selectedModeSub
        ? {
            homeworld: bt.filterHomeworldPlaceholder,
            gcg: bt.filterGcgPlaceholder,
            role_combat: bt.filterRoleCombatPlaceholder,
          }[selectedModeSub]
        : ({
            chapters: bt.filterChaptersPlaceholder,
            events: bt.filterEventsPlaceholder,
            anecdotes: bt.filterAnecdotesPlaceholder,
          }[tab as "chapters" | "events" | "anecdotes"] ?? bt.filterModesPlaceholder),
  );

  const serverRows = $derived(
    tab === "quests" ? (p.quests_page?.quests ?? []) : (p.collections_page?.items ?? []),
  );
  const serverTotal = $derived(
    tab === "quests" ? (p.quests_page?.total ?? 0) : (p.collections_page?.total ?? 0),
  );
  const summaryText = $derived.by(() => {
    if (!isServerTab) return i18n.count(bt.summaryCount, activeCards.length);
    if (!serverTotal) return i18n.count(bt.summaryCount, 0);
    const offset =
      tab === "quests"
        ? (p.quests_page?.offset ?? 0)
        : p.collections_page
          ? (p.collections_page.page - 1) * p.collections_page.limit
          : 0;
    return i18n.fmt(bt.summaryRange, {
      start: i18n.num(offset + 1),
      end: i18n.num(offset + serverRows.length),
      total: i18n.num(serverTotal),
    });
  });

  const buildSnapshot = (
    overrides: Partial<DialogueIndexQueryState> = {},
  ): DialogueIndexQueryState => {
    const fam = tab === "chapters" || isSeriesMode ? selectedFamily : s.quest_family;
    return {
      ...s,
      sub: tab === "modes" ? selectedModeSub : null,
      quests_view: tab === "quests" ? (isSeriesMode ? "series" : "quests") : "quests",
      quest_family: fam,
      chapter_style: tab === "chapters" && fam === "LQ" ? selectedStyle : null,
      arc: tab === "chapters" && fam === "AQ" ? selectedArc : null,
      q: isServerTab ? serverSearchInput.trim() : isClientFilterTab ? localFilter.trim() : "",
      change: effectiveChange,
      ...overrides,
    };
  };
  const visitIndex = (next: DialogueIndexQueryState) => {
    clearTimer();
    router.get(dlgUrl.buildDialogueIndexUrl(next));
  };
  const visitServer = (over: Partial<DialogueIndexQueryState>) =>
    visitIndex({ ...s, tab, ...(tab === "npc" ? { sub: null } : {}), ...over });

  function syncClientUrl(debounce = false, nextChange = selectedChange): void {
    clearTimer();
    const run = () => {
      if (typeof window === "undefined" || isServerTab) return;
      const next = buildSnapshot({
        quest_family: tab === "chapters" || isSeriesMode ? selectedFamily : null,
        change: nextChange,
      });
      replaceInertiaUrlState(dlgUrl.buildDialogueIndexUrl(next), next);
    };
    if (debounce) urlSyncTimer = setTimeout(() => ((urlSyncTimer = null), run()), 250);
    else run();
  }

  function selectChangeFilter(next: dlgUrl.DialogueChangeFilter): void {
    if (isServerTab) {
      if (next !== (s.change ?? "all")) visitServer({ change: next, page: 1 });
    } else {
      selectedChange = next;
      syncClientUrl(false, next);
    }
  }

  function clearAllFilters(): void {
    if (isServerTab) {
      serverSearchInput = "";
      visitServer({
        q: "",
        ...(tab === "quests" ? { quest_family: null } : {}),
        change: "all",
        page: 1,
      });
    } else {
      localFilter = "";
      selectedFamily = selectedArc = selectedStyle = selectedModeSub = null;
      selectedChange = "all";
      syncClientUrl(false, "all");
    }
  }
</script>

{#snippet statusBadge(status?: "changed" | "new" | null)}
  {#if status === "new" || status === "changed"}
    <StatusBadge tone={status === "new" ? "add" : "mod"} size="xs">
      {status === "new" ? bt.statusNewBadge : bt.statusChangedBadge}
    </StatusBadge>
  {/if}
{/snippet}

{#snippet redactedBadges(redacted?: number | null, voiced?: number | null, compact = true)}
  {#if (redacted ?? 0) > 0}
    <StatusBadge tone="warn">
      <EyeOff class={cn("shrink-0", compact ? "size-2.5" : "size-3")} aria-hidden="true" />
      <span>{i18n.count(bt.redactedLinesCount, redacted ?? 0)}</span>
    </StatusBadge>
  {/if}
  {#if (voiced ?? 0) > 0}
    <StatusBadge tone="primary">
      <Volume2 class="size-2.5 shrink-0" aria-hidden="true" />
      <span>{i18n.count(dt.redacted.voicedSummaryBadge, voiced ?? 0)}</span>
    </StatusBadge>
  {/if}
{/snippet}

{#snippet changePills()}
  {#if showChangeGroup}
    <FilterPillBar
      options={changeOptions}
      value={effectiveChange}
      onSelect={selectChangeFilter}
      ariaLabel={bt.changeFilterGroupLabel}
      class="shrink-0 gap-1"
    />
  {/if}
{/snippet}

{#snippet cardInner(card: BrowseCard, stretched: boolean)}
  <div class={cn("flex flex-col", card.tight ? "gap-1" : "gap-1.5")}>
    {#if card.codePos === "pill"}
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="flex flex-wrap items-center gap-1.5">
          <h2 class="text-base font-semibold text-foreground group-hover:text-primary">
            {card.title}
          </h2>
          {@render statusBadge(card.status)}
        </div>
        <code lang="en" class="archival-code rounded-md px-2 py-0.5">{card.code}</code>
      </div>
    {:else}
      <div class="flex flex-wrap items-center gap-1.5">
        {#if card.tagIcon}<Tag class="size-3.5 text-primary" aria-hidden="true" />{/if}
        {#each card.badges ?? [] as b, idx (`${idx}:${b.label}`)}
          <Badge
            variant={b.outline ? "outline" : "secondary"}
            class={b.mono ? "font-mono" : undefined}
            lang={b.lang}
          >
            {b.label}
          </Badge>
        {/each}
        {#if card.code && card.codePos === "inline"}
          <code lang="en" class="font-mono text-[11px] text-muted-foreground">{card.code}</code>
        {/if}
        {@render statusBadge(card.status)}
      </div>
      {#if card.eyebrow}
        <span lang={dataLang} class="text-xs text-muted-foreground">{card.eyebrow}</span>
      {/if}
      <h2
        data-card-title={stretched ? "" : undefined}
        lang={stretched ? undefined : card.titleLang}
        class={cn(
          "text-sm font-semibold text-foreground transition-colors",
          !stretched && "group-hover:text-primary",
        )}
      >
        {#if stretched}
          <AppLink
            href={card.href}
            prefetch
            data-card-link=""
            title={card.desc ?? undefined}
            class="outline-none after:absolute after:inset-0 focus-visible:outline-none"
          >
            <span lang={card.titleLang}>{card.title}</span>
          </AppLink>
        {:else}{card.title}{/if}
      </h2>
      {#if card.code && card.codePos === "below"}
        <code lang="en" class="truncate font-mono text-[11px] text-muted-foreground">
          {card.code}
        </code>
      {/if}
    {/if}

    {#if card.desc}
      <p
        lang={card.descMono ? "en" : dataLang}
        title={card.descMono || stretched ? undefined : card.desc}
        class={cn(
          "text-xs text-muted-foreground",
          card.descMono ? "font-mono" : "line-clamp-2 leading-relaxed",
        )}
      >
        {card.desc}
      </p>
    {/if}

    {#if (card.seriesIds?.length ?? 0) > 0}
      <div class="flex flex-wrap items-center gap-1.5 pt-0.5">
        {#each card.seriesIds ?? [] as sid (sid)}
          <AppLink
            href={dlgUrl.buildDialogueSeriesUrl(sid, s.locale, s.channel)}
            class="archival-pill relative z-10 font-mono text-[10px]"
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
      <span>{card.metrics.join(" · ")}</span>
      {@render redactedBadges(card.redacted, card.voiced)}
    </div>
    <ArrowRight
      data-card-arrow={stretched ? "" : undefined}
      class={cn(
        "size-3.5 shrink-0 text-muted-foreground transition-transform",
        !stretched && "group-hover:translate-x-0.5 group-hover:text-primary",
      )}
      aria-hidden="true"
    />
  </div>
{/snippet}

<svelte:head><title>{dt.pageTitle} — {i18n.t.siteName}</title></svelte:head>

<AppShell
  bundle={p.bundle}
  channel={s.channel}
  locale={s.locale}
  activeNav="dialogue"
  requiresDialogue
  onChannelSwitch={(next: Channel) => {
    if (next !== s.channel) visitIndex(buildSnapshot({ channel: next, page: 1 }));
  }}
>
  <div {@attach cleanupUrlSync} class="flex flex-col gap-4">
    <div class="flex flex-col gap-3">
      <div
        class="flex min-h-8.5 flex-wrap items-center justify-between gap-2.5 sm:flex-nowrap sm:gap-3"
      >
        <h1 class="shrink-0 text-xl font-semibold tracking-tight">{dt.heading}</h1>
        <div class="flex w-full items-center gap-2 sm:w-auto sm:justify-end">
          <DialogueQuickJump
            channel={s.channel}
            locale={s.locale}
            shortSha={p.bundle.short_sha}
            compact
            enableSlashShortcut
            questTags={p.quest_tags.map((item) => item.tag)}
            class="min-w-0 flex-1 sm:w-72 sm:flex-none md:w-80 lg:w-96"
          />
          <LocaleSwitcher
            locales={p.supported_locales}
            value={s.locale}
            onSelect={(next: Locale) => {
              if (next !== s.locale)
                visitIndex(buildSnapshot({ locale: next, arc: null, page: 1 }));
            }}
          />
        </div>
      </div>

      <nav
        aria-label={dt.tabsAriaLabel}
        class="-mb-px flex items-center gap-1 overflow-x-auto border-b border-border"
      >
        {#each tabItems as [id, Icon, label, count] (id)}
          <AppLink
            href={dlgUrl.buildDialogueIndexUrl({ channel: s.channel, tab: id, locale: s.locale })}
            prefetch
            aria-current={tab === id ? "page" : undefined}
            class={cn(
              "inline-flex shrink-0 items-center gap-2 border-b-2 px-3 py-2 text-sm transition-colors focus-visible:rounded-sm focus-visible:outline-offset-2",
              tab === id
                ? "border-primary font-semibold text-foreground"
                : "border-transparent font-medium text-muted-foreground hover:text-foreground",
            )}
          >
            <Icon class="size-4" aria-hidden="true" />
            <span>{label}</span>
            <span
              class="rounded-full bg-surface-subtle px-2 py-0.5 font-mono text-xs text-muted-foreground"
            >
              {i18n.num(count)}
            </span>
          </AppLink>
        {/each}
      </nav>
    </div>

    <section class="flex flex-col gap-4">
      {#if isClientFilterTab || isServerTab}
        <search class="archival-card flex flex-col gap-3 p-3.5">
          {#if tab === "quests"}
            <div class="flex flex-wrap items-center justify-between gap-2.5">
              <SegmentedToggle
                options={questsViewOpts}
                value={isSeriesMode ? "series" : "quests"}
                ariaLabel={bt.questsViewAriaLabel}
                size="md"
                onSelect={(next) =>
                  visitServer({
                    quests_view: next,
                    quest_family: next === "quests" ? selectedFamily : s.quest_family,
                    q: "",
                    change: effectiveChange,
                    page: 1,
                  })}
              />
            </div>
          {/if}

          <div
            class={cn(
              "flex flex-col gap-2.5 lg:flex-row lg:items-center",
              tab === "quests" && "border-t border-border-subtle pt-2.5",
            )}
          >
            {#if isServerTab}
              {const ph = $derived(
                tab === "quests" ? bt.filterQuestsPlaceholder : bt.filterNpcPlaceholder,
              )}
              <form
                onsubmit={(e) => (
                  e.preventDefault(),
                  visitServer({ q: serverSearchInput.trim(), page: 1 })
                )}
                class="flex min-w-0 flex-1 items-center gap-2"
              >
                <SearchInput
                  bind:value={serverSearchInput}
                  onclear={() => {
                    serverSearchInput = "";
                    if (s.q.length > 0) visitServer({ q: "", page: 1 });
                  }}
                  clearLabel={tab === "quests" ? bt.clearQuestSearch : bt.clearNpcSearch}
                  placeholder={ph}
                  ariaLabel={ph}
                  surface="background"
                  class="flex-1"
                />
                <Button type="submit" variant="default" size="default">
                  <Search class="size-3.5" aria-hidden="true" />
                  <span>{i18n.t.search.submit}</span>
                </Button>
              </form>
            {:else}
              <SearchInput
                bind:value={localFilter}
                oninput={() => syncClientUrl(true)}
                onclear={() => syncClientUrl()}
                placeholder={clientPlaceholder}
                ariaLabel={clientPlaceholder}
                surface="background"
                class="flex-1"
              />
            {/if}
            {@render changePills()}
          </div>

          {#if tab === "chapters" || tab === "quests"}
            <FilterPillBar
              options={familyOpts}
              value={isServerTab ? s.quest_family : selectedFamily}
              onSelect={(fam) => {
                if (isServerTab) visitServer({ quest_family: fam, page: 1 });
                else {
                  selectedFamily = fam;
                  selectedArc = selectedStyle = null;
                  syncClientUrl();
                }
              }}
              class="border-t border-border-subtle pt-2.5"
            />
          {/if}

          {#if chapterSubFilter}
            <div class="flex flex-wrap items-center gap-1.5 border-t border-border-subtle pt-2.5">
              {#each chapterSubFilter.items as opt (opt.value ?? "__all__")}
                {const active = $derived(chapterSubFilter.selected === opt.value)}
                <button
                  type="button"
                  aria-pressed={active}
                  onclick={() =>
                    chapterSubFilter.onSelect(opt.value !== null && active ? null : opt.value)}
                  class={cn(
                    "inline-flex h-6 items-center rounded-md border px-2 text-xs transition-colors",
                    active
                      ? "border-primary/50 bg-accent font-semibold text-accent-foreground"
                      : "border-border-subtle bg-surface-subtle text-muted-foreground hover:text-foreground",
                  )}
                >
                  <span lang={opt.value !== null ? chapterSubFilter.lang : undefined}>
                    {opt.label}
                  </span>
                </button>
              {/each}
            </div>
          {:else if tab === "modes"}
            <FilterPillBar
              options={modeSubOpts}
              value={selectedModeSub}
              onSelect={(sub) => ((selectedModeSub = sub), syncClientUrl())}
              ariaLabel={dt.subTabs.modesAriaLabel}
              class="border-t border-border-subtle pt-2.5"
            />
          {/if}
        </search>
      {:else if showChangeGroup}
        <div class="archival-card flex flex-wrap items-center justify-between gap-3 p-3.5">
          {@render changePills()}
        </div>
      {/if}

      <div class="text-xs text-muted-foreground">{summaryText}</div>

      {#if (isServerTab ? serverRows.length : activeCards.length) === 0}
        <EmptyState
          message={bt.emptyResults}
          actionLabel={hasActiveFilters ? bt.clearFilters : undefined}
          onAction={hasActiveFilters ? clearAllFilters : undefined}
        />
      {:else if isServerTab}
        {const isQuestList = $derived(tab === "quests")}
        <div class="archival-list">
          {#each serverRows as row (row.collection_id)}
            {const title = $derived(
              row.title || i18n.fmt(bt.untitledCollection, { id: row.collection_id }),
            )}
            {const href = $derived(colHref(row.collection_id))}
            <div
              class="flex flex-col gap-2 px-4 py-3 transition-colors hover:bg-surface-subtle/60 sm:flex-row sm:items-center sm:justify-between"
            >
              <div class="flex min-w-0 flex-col gap-1">
                <div class="flex flex-wrap items-center gap-1.5">
                  {#if "quest_family" in row && row.quest_family}
                    <Badge variant="secondary" class="font-mono" lang="en">
                      {row.quest_family}
                    </Badge>
                  {/if}
                  <AppLink
                    {href}
                    class="text-sm font-semibold text-foreground hover:text-primary hover:underline focus-visible:rounded-sm"
                  >
                    <span lang={row.title ? dataLang : undefined}>{title}</span>
                  </AppLink>
                  <code lang="en" class="font-mono text-[11px] text-muted-foreground">
                    {row.collection_id}
                  </code>
                  {@render statusBadge(row.changelog_status)}
                </div>
                {#if isQuestList && "chapter_id" in row}
                  <div class="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                    {#if row.chapter_id != null}
                      <AppLink
                        href={dlgUrl.buildDialogueChapterUrl(row.chapter_id, s.locale, s.channel)}
                        class="hover:text-primary hover:underline focus-visible:rounded-sm"
                      >
                        <span lang={dataLang}>
                          {buildChapterLabel(row.chapter_num, row.chapter_title)}
                        </span>
                      </AppLink>
                    {/if}
                    {#if row.series != null && (row.series_quest_count ?? 0) >= 2}
                      <AppLink
                        href={dlgUrl.buildDialogueSeriesUrl(row.series, s.locale, s.channel)}
                        class="archival-pill font-mono"
                      >
                        <Layers class="size-3 shrink-0" aria-hidden="true" />
                        <span lang="en">series:{row.series}</span>
                      </AppLink>
                    {/if}
                    {#if row.quest_tag}
                      <AppLink
                        href={dlgUrl.buildDialogueTagUrl(row.quest_tag, s.locale, s.channel)}
                        class="archival-pill"
                      >
                        <Tag class="size-3" aria-hidden="true" />
                        <span>{dlgUrl.getQuestTagLabel(row.quest_tag, i18n.t)}</span>
                        <span lang="en" class="font-mono text-[10px] opacity-75">
                          {row.quest_tag}
                        </span>
                      </AppLink>
                    {/if}
                  </div>
                {/if}
              </div>

              <div
                class="flex shrink-0 flex-wrap items-center gap-2.5 text-xs text-muted-foreground"
              >
                <span>
                  {!isQuestList && "conversation_count" in row
                    ? `${i18n.count(bt.conversationsCount, row.conversation_count ?? 0)} · `
                    : ""}{i18n.count(bt.linesCount, row.line_count ?? 0)}
                </span>
                {@render redactedBadges(row.redacted_line_count, null, false)}
                {#if isQuestList && "subtitle_count" in row && (row.subtitle_count ?? 0) > 0}
                  <StatusBadge tone="neutral" class="font-normal">
                    {i18n.count(bt.subtitlesCount, row.subtitle_count ?? 0)}
                  </StatusBadge>
                {/if}
                <AppLink
                  {href}
                  title={`${i18n.t.changelog.dialogue.openReader} — ${title}`}
                  aria-label={`${i18n.t.changelog.dialogue.openReader}: ${title}`}
                  class="archival-action px-2 sm:px-2.5"
                >
                  <BookOpen class="size-3.5 shrink-0" aria-hidden="true" />
                  <span class="hidden sm:inline">{i18n.t.changelog.dialogue.openReader}</span>
                </AppLink>
              </div>
            </div>
          {/each}
        </div>
        <PaginationBar
          page={s.page}
          total={serverTotal}
          limit={s.limit}
          buildPageUrl={(page) =>
            dlgUrl.buildDialogueIndexUrl({
              ...s,
              tab,
              ...(tab === "npc" ? { sub: null } : {}),
              page,
            })}
        />
      {:else}
        <div class={cn("grid gap-3 sm:grid-cols-2", tab !== "pools" && "lg:grid-cols-3")}>
          {#each activeCards as card (card.key)}
            {#if tab === "chapters"}
              <div class={STRETCHED_CARD_CLS}>{@render cardInner(card, true)}</div>
            {:else}
              <AppLink
                href={card.href}
                prefetch
                class={cn(LINK_CARD_CLS, card.tight ? "gap-2.5" : "gap-3")}
              >
                {@render cardInner(card, false)}
              </AppLink>
            {/if}
          {/each}
        </div>
      {/if}
    </section>
  </div>
</AppShell>
