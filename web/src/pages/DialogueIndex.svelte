<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import Archive from "@lucide/svelte/icons/archive";
  import Compass from "@lucide/svelte/icons/compass";
  import Gamepad2 from "@lucide/svelte/icons/gamepad-2";
  import { onDestroy, untrack } from "svelte";
  import type { Attachment } from "svelte/attachments";

  import AppShell from "@/components/AppShell.svelte";
  import * as dui from "@/components/dialogue/dialogue-ui.svelte";
  import DialogueQuickJump from "@/components/dialogue/DialogueQuickJump.svelte";
  import PaginationBar from "@/components/search/PaginationBar.svelte";
  import * as sh from "@/components/shared";
  import * as Ic from "@/components/shared/icons.ts";
  import type { DialogueIndexPageProps, DialogueIndexQueryState } from "@/generated/types";
  import * as df from "@/lib/dialogue-filter.ts";
  import * as du from "@/lib/dialogue-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import { replaceInertiaUrlState } from "@/lib/inertia-history.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";
  import { ChunkedListController, DebouncedValue } from "@/lib/ui.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  type CardBadge = { label: string; outline?: boolean; mono?: boolean; lang?: string };
  type BrowseCard = {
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
  };

  const FAMS: readonly du.QuestFamily[] = ["AQ", "LQ", "EQ", "WQ", "IQ"];
  const MODES: readonly du.DialogueModeSub[] = ["homeworld", "gcg", "role_combat"];
  const LQ_STYLES = [
    "CHAPTER_STYLE_TYPE_PERSONALLINE",
    "CHAPTER_STYLE_TYPE_COOP_QUEST",
    "CHAPTER_STYLE_TYPE_TRIBAL",
  ] as const;
  const TAB_CNT =
    "rounded-full bg-surface-subtle px-2 py-0.5 font-mono text-xs text-muted-foreground";
  const HDR_ROW =
    "flex min-h-8.5 flex-wrap items-center justify-between gap-2.5 sm:flex-nowrap sm:gap-3";
  const CARD_A = "outline-none after:absolute after:inset-0 focus-visible:outline-none";
  const SRV_ROW =
    "ui-list-row group relative has-[[data-row-link]:focus-visible]:outline-2 has-[[data-row-link]:focus-visible]:-outline-offset-2 has-[[data-row-link]:focus-visible]:outline-ring";
  const SRV_TITLE =
    "ui-link text-sm font-semibold outline-none after:absolute after:inset-0 focus-visible:outline-none";
  const NEST_PILL = "ui-hit-expand relative z-10 min-h-6";
  const FAM_A = {
    "data-tone": "sec",
    "data-size": "md",
    lang: "en",
    class: "ui-badge font-mono",
  } as const;
  const { count: cnt, fmt, num } = i18n;

  let p: DialogueIndexPageProps = $props();
  const s = $derived(p.state);
  const dt = $derived(i18n.t.dialogue);
  const bt = $derived(dt.browse);
  const cm = $derived(i18n.t.common);
  const tab = $derived(s.tab);
  const dataLang = $derived(dui.localeToHtmlLang(s.locale));
  const toVer = $derived(s.channel === "BETA" ? p.bundle.latest_beta : p.bundle.latest_rel);
  const isSeries = $derived(tab === "quests" && s.quests_view === "series");
  const isServer = $derived((tab === "quests" && !isSeries) || tab === "npc");
  const isClient = $derived(
    tab === "chapters" || isSeries || tab === "events" || tab === "anecdotes" || tab === "modes",
  );
  const scopeKey = $derived(
    `${s.channel}:${tab}:${s.sub ?? ""}:${s.quests_view ?? ""}:${s.locale}`,
  );

  let selSub = $derived.by<du.DialogueModeSub | null>(
    () => (
      void scopeKey,
      tab === "modes" && (s.sub === "homeworld" || s.sub === "gcg" || s.sub === "role_combat")
        ? s.sub
        : null
    ),
  );
  let localQ = $derived.by(() => (void scopeKey, s.q));
  let serverQ = $derived.by(() => (void scopeKey, s.q));
  let selChg = $derived.by<du.DialogueChangeFilter>(() => (void scopeKey, s.change ?? "all"));
  let selFam = $derived.by<du.QuestFamily | null>(() => (void scopeKey, s.quest_family));
  let selArc = $derived<string | null>(s.arc);
  let selStyle = $derived<string | null>(s.chapter_style);
  const debouncedQ = new DebouncedValue(
    untrack(() => s.q),
    135,
  );
  const cardsChunk = new ChunkedListController(80, 80);
  $effect(() => {
    void scopeKey;
    debouncedQ.flush(s.q);
  });
  onDestroy(() => (clearTimer(), debouncedQ.dispose(), cardsChunk.dispose()));
  let timer: ReturnType<typeof setTimeout> | null = null;
  const clearTimer = () => {
    if (timer !== null) clearTimeout(timer);
    timer = null;
  };
  const cleanupUrl: Attachment = () => (void scopeKey, clearTimer);

  const aqArcs = $derived([
    ...new Set(
      p.chapters.filter((c) => c.quest_family === "AQ" && c.image_title).map((c) => c.image_title!),
    ),
  ]);
  const prepQ = $derived(df.prepareFilterQuery(debouncedQ.value));
  const baseItems = $derived.by(() => {
    if (tab === "chapters")
      return p.chapters.filter(
        (c) =>
          (!selFam || c.quest_family === selFam) &&
          (selFam !== "AQ" || !selArc || c.image_title === selArc) &&
          (selFam !== "LQ" || !selStyle || c.chapter_style === selStyle) &&
          df.matchesChapterQuery(c, prepQ),
      );
    if (isSeries)
      return (p.quest_series ?? []).filter(
        (it) =>
          (!selFam || (it.quest_families ?? []).includes(selFam)) &&
          df.matchesQuestSeriesQuery(it, prepQ),
      );
    if (tab === "events") return p.activities.filter((a) => df.matchesActivityQuery(a, prepQ));
    if (tab === "anecdotes") return p.anecdotes.filter((a) => df.matchesAnecdoteQuery(a, prepQ));
    if (tab === "modes") return df.filterModeCollections(p.collections ?? [], selSub, prepQ);
    return tab === "tags" ? p.quest_tags : p.pools;
  });
  const chgCounts = $derived(
    isServer
      ? { changed: p.filter_counts?.changed ?? 0, new: p.filter_counts?.new ?? 0 }
      : df.countDialogueChanges(baseItems),
  );
  const effChg = $derived<du.DialogueChangeFilter>(
    toVer === null ? "all" : isServer ? (s.change ?? "all") : selChg,
  );
  const showChg = $derived(
    toVer !== null && (chgCounts.changed > 0 || chgCounts.new > 0 || effChg !== "all"),
  );
  const byChg = <T extends { readonly changelog_status?: "changed" | "new" | null }>(
    xs: readonly T[],
  ) => xs.filter((x) => du.matchesDialogueChangeFilter(x.changelog_status, effChg));
  const famBadges = (fams?: readonly string[] | null): CardBadge[] =>
    (fams ?? []).map((label) => ({ label, mono: true, lang: "en" }));
  const preview = (titles?: readonly string[], skip?: string | null) => {
    const ls = (titles ?? []).map((x) => x.trim()).filter(Boolean);
    return !ls.length || (skip !== undefined && ls.length === 1 && ls[0] === (skip ?? "").trim())
      ? null
      : ls.join(" · ");
  };
  const colHref = (id: string) =>
    du.buildDialogueCollectionUrl(id, { channel: s.channel, locale: s.locale });

  const activeCards = $derived.by<readonly BrowseCard[]>(() => {
    const ln = i18n.t.search.filters.speakerLines;
    const ttl = (raw: string | null | undefined, tpl: string, id: string | number) =>
      raw?.trim() ? { title: raw, titleLang: dataLang } : { title: fmt(tpl, { id }) };
    if (tab === "chapters")
      return byChg(baseItems as typeof p.chapters).map((c) => {
        const st = du.getKnownChapterStyleBadge(c.chapter_style, i18n.t);
        const badges: CardBadge[] = [
          { label: c.quest_family, mono: true, lang: "en" },
          ...(c.image_title ? [{ label: c.image_title, outline: true, lang: dataLang }] : []),
          ...(st ? [{ label: st, outline: true }] : []),
        ];
        return {
          key: c.chapter_id,
          href: du.buildDialogueChapterUrl(c.chapter_id, s.locale, s.channel),
          ...ttl(c.title, bt.untitledChapter, c.chapter_id),
          badges,
          status: c.changelog_status,
          eyebrow: c.num,
          desc: preview(c.quest_titles, c.title),
          seriesIds: c.series_ids ?? [],
          metrics: [cnt(bt.questsCount, c.quest_count ?? 0), cnt(ln, c.line_count ?? 0)],
          redacted: c.redacted_line_count,
          voiced: c.redacted_voiced_line_count,
        };
      });
    if (isSeries)
      return byChg(baseItems as NonNullable<typeof p.quest_series>).map((x) => ({
        key: x.series_id,
        href: du.buildDialogueSeriesUrl(x.series_id, s.locale, s.channel),
        ...ttl(x.title, bt.untitledSeries, x.series_id),
        badges: famBadges(x.quest_families),
        code: `series:${x.series_id}`,
        codePos: "inline",
        status: x.changelog_status,
        desc: preview(x.quest_titles),
        metrics: [
          cnt(bt.questsCount, x.quest_count ?? 0),
          ...((x.chapter_count ?? 0) > 0 ? [cnt(bt.chaptersCount, x.chapter_count ?? 0)] : []),
          cnt(ln, x.line_count ?? 0),
        ],
        redacted: x.redacted_line_count,
        voiced: x.redacted_voiced_line_count,
      }));
    if (tab === "tags")
      return byChg(p.quest_tags).map((x) => ({
        key: x.tag,
        href: du.buildDialogueTagUrl(x.tag, s.locale, s.channel),
        title: du.getQuestTagLabel(x.tag, i18n.t),
        tagIcon: true,
        badges: famBadges(x.quest_families),
        code: x.tag,
        codePos: "below",
        status: x.changelog_status,
        metrics: [cnt(bt.questsCount, x.quest_count ?? 0), cnt(ln, x.line_count ?? 0)],
      }));
    if (tab === "events")
      return byChg(baseItems as typeof p.activities).map((a) => ({
        key: a.activity_id,
        href: du.buildDialogueActivityUrl(a.activity_id, s.locale, s.channel),
        ...ttl(a.title, bt.untitledActivity, a.activity_id),
        code: `activity:${a.activity_id}`,
        codePos: "inline",
        status: a.changelog_status,
        metrics: [cnt(bt.linksCount, a.link_count ?? 0)],
        tight: true,
      }));
    if (tab === "anecdotes" || tab === "modes") {
      const m = tab === "modes";
      return byChg(baseItems as NonNullable<typeof p.collections>).map((x) => ({
        key: x.collection_id,
        href: colHref(x.collection_id),
        ...ttl(x.title, bt.untitledCollection, x.collection_id),
        badges: [{ label: du.getCollectionKindLabel(m ? x.kind : "anecdote", i18n.t) }],
        code: x.collection_id,
        codePos: "inline",
        status: x.changelog_status,
        metrics: [
          ...(m ? [cnt(bt.conversationsCount, x.conversation_count ?? 0)] : []),
          cnt(ln, x.line_count ?? 0),
        ],
        redacted: x.redacted_line_count,
        tight: true,
      }));
    }
    return tab === "pools"
      ? byChg(p.pools).map((pool) => ({
          key: pool.collection_id,
          href: colHref(pool.collection_id),
          title: du.getPoolLabel(pool.collection_id, i18n.t),
          code: pool.collection_id,
          codePos: "pill",
          status: pool.changelog_status,
          desc: du.getPoolDescription(pool.collection_id, i18n.t),
          descMono: true,
          metrics: [
            cnt(bt.conversationsCount, pool.conversation_count ?? 0),
            cnt(ln, pool.line_count ?? 0),
          ],
          redacted: pool.redacted_line_count,
        }))
      : [];
  });

  const visibleCards = $derived(cardsChunk.slice(activeCards));
  const syncCardsChunk = cardsChunk.attach(
    () => activeCards.length,
    () =>
      `${scopeKey}:${debouncedQ.value}:${selFam ?? ""}:${selArc ?? ""}:${selStyle ?? ""}:${selSub ?? ""}:${effChg}`,
  );
  const hasFilters = $derived(
    effChg !== "all" ||
      (isServer
        ? Boolean(s.q.trim() || serverQ.trim() || (tab === "quests" && s.quest_family))
        : (isClient && localQ.trim().length > 0) ||
          (tab === "chapters" && Boolean(selFam || selArc || selStyle)) ||
          (isSeries && selFam !== null) ||
          (tab === "modes" && selSub !== null)),
  );
  const tabItems = $derived([
    ["chapters", Ic.BookOpen, dt.tabs.chapters, p.counts.chapters],
    ["quests", Ic.ListChecks, dt.tabs.quests, p.counts.quests],
    ["tags", Ic.Tag, dt.tabs.tags, p.counts.quest_tags ?? p.quest_tags.length],
    ["events", Ic.Calendar, dt.tabs.events, p.counts.activities],
    ["anecdotes", Compass, dt.tabs.anecdotes, p.counts.anecdotes],
    [
      "modes",
      Gamepad2,
      dt.tabs.modes,
      (p.counts.homeworld ?? 0) + (p.counts.gcg ?? 0) + (p.counts.role_combat ?? 0),
    ],
    ["npc", Ic.Users, dt.tabs.npc, p.counts.npc ?? 0],
    ["pools", Archive, dt.tabs.pools, p.counts.pools],
  ] as const);
  const chgOpts = $derived<readonly sh.FilterPillOption<du.DialogueChangeFilter>[]>([
    { value: "all", label: dt.families.all },
    ...(
      [
        ["changed", chgCounts.changed, cm.filterBetaChanged, cm.filterChanged, "mod"],
        ["new", chgCounts.new, cm.filterBetaNew, cm.filterNew, "add"],
      ] as const
    )
      .filter(([v, n]) => Boolean(toVer && (n > 0 || effChg === v)))
      .map(([value, n, beta, rel, tone]) => ({
        value,
        label: s.channel === "BETA" ? beta : fmt(rel, { to: toVer! }),
        count: num(n),
        tone,
      })),
  ]);
  const famOpts = $derived<readonly sh.FilterPillOption<du.QuestFamily | null>[]>([
    { value: null, label: dt.families.all },
    ...(tab === "chapters" ? FAMS.slice(0, 4) : FAMS).map((f) => ({
      value: f,
      label: du.getQuestFamilyLabel(f, i18n.t),
      code: f,
    })),
  ]);
  const questViewOpts = $derived([
    {
      value: "quests" as du.DialogueQuestsView,
      label: bt.questsViewAll,
      icon: Ic.ListChecks,
      badge: num(p.counts.quests),
    },
    {
      value: "series" as du.DialogueQuestsView,
      label: bt.questsViewSeries,
      icon: Ic.Layers,
      badge: num(p.counts.quest_series ?? (p.quest_series ?? []).length),
    },
  ]);
  const modeOpts = $derived([
    { value: null as du.DialogueModeSub | null, label: dt.families.all },
    ...MODES.map((id) => ({
      value: id as du.DialogueModeSub | null,
      label: du.getCollectionKindLabel(id, i18n.t),
      count: num(p.counts[id] ?? 0),
    })),
  ]);
  const chapSub = $derived(
    tab !== "chapters"
      ? null
      : selFam === "AQ" && aqArcs.length > 0
        ? {
            items: [
              { value: null as string | null, label: bt.allArcs },
              ...aqArcs.map((v) => ({ value: v, label: v })),
            ],
            selected: selArc,
            lang: dataLang as string | undefined,
            onSelect: (v: string | null) => ((selArc = v), syncUrl()),
          }
        : selFam === "LQ"
          ? {
              items: [
                { value: null as string | null, label: dt.chapterStyles.all },
                ...LQ_STYLES.map((k) => ({ value: k, label: du.getChapterStyleLabel(k, i18n.t) })),
              ],
              selected: selStyle,
              lang: undefined,
              onSelect: (v: string | null) => ((selStyle = v), syncUrl()),
            }
          : null,
  );
  const filterBy = (target: string) => fmt(bt.filterByNameOrId, { target });
  const clientPh = $derived(
    isSeries
      ? bt.filterSeriesPlaceholder
      : tab === "chapters"
        ? bt.filterChaptersPlaceholder
        : tab === "modes" && selSub
          ? filterBy(du.getCollectionKindLabel(selSub, i18n.t))
          : filterBy(dt.tabs[tab === "events" || tab === "anecdotes" ? tab : "modes"]),
  );
  const serverRows = $derived(
    tab === "quests" ? (p.quests_page?.quests ?? []) : (p.collections_page?.items ?? []),
  );
  const serverTotal = $derived(
    tab === "quests" ? (p.quests_page?.total ?? 0) : (p.collections_page?.total ?? 0),
  );
  const summaryText = $derived.by(() => {
    if (!isServer || !serverTotal) return cnt(bt.summaryCount, isServer ? 0 : activeCards.length);
    const off =
      tab === "quests"
        ? (p.quests_page?.offset ?? 0)
        : p.collections_page
          ? (p.collections_page.page - 1) * p.collections_page.limit
          : 0;
    return fmt(bt.summaryRange, {
      start: num(off + 1),
      end: num(off + serverRows.length),
      total: num(serverTotal),
    });
  });
  const snap = (over: Partial<DialogueIndexQueryState> = {}): DialogueIndexQueryState => {
    const fam = tab === "chapters" || isSeries ? selFam : s.quest_family;
    return {
      ...s,
      sub: tab === "modes" ? selSub : null,
      quests_view: tab === "quests" ? (isSeries ? "series" : "quests") : "quests",
      quest_family: fam,
      chapter_style: tab === "chapters" && fam === "LQ" ? selStyle : null,
      arc: tab === "chapters" && fam === "AQ" ? selArc : null,
      q: isServer ? serverQ.trim() : isClient ? localQ.trim() : "",
      change: effChg,
      ...over,
    };
  };
  const visit = (next: DialogueIndexQueryState) => (
    clearTimer(),
    router.get(du.buildDialogueIndexUrl(next))
  );
  const visitSrv = (over: Partial<DialogueIndexQueryState>) =>
    visit({ ...s, tab, ...(tab === "npc" ? { sub: null } : {}), ...over });
  function syncUrl(debounce = false, nextChg = selChg): void {
    clearTimer();
    const run = () => {
      if (typeof window === "undefined" || isServer) return;
      const next = snap({
        quest_family: tab === "chapters" || isSeries ? selFam : null,
        change: nextChg,
      });
      replaceInertiaUrlState(du.buildDialogueIndexUrl(next), next);
    };
    if (debounce) timer = setTimeout(() => ((timer = null), run()), 250);
    else run();
  }
  const selectChg = (next: du.DialogueChangeFilter) =>
    isServer
      ? next !== (s.change ?? "all") && visitSrv({ change: next, page: 1 })
      : ((selChg = next), syncUrl(false, next));
  const clearAll = () => {
    if (isServer) {
      serverQ = "";
      return visitSrv({
        q: "",
        ...(tab === "quests" ? { quest_family: null } : {}),
        change: "all",
        page: 1,
      });
    }
    localQ = "";
    debouncedQ.flush("");
    selFam = selArc = selStyle = selSub = null;
    selChg = "all";
    syncUrl(false, "all");
  };
  const subBtnA = (val: string | null, act: boolean, onSel: (v: string | null) => void) => ({
    type: "button" as const,
    "aria-pressed": act,
    "data-variant": act ? "accent" : "subtle",
    "data-size": "xs" as const,
    onclick: () => onSel(val !== null && act ? null : val),
    class: cn(
      "ui-btn px-2 text-xs",
      act ? "font-semibold" : "font-normal text-muted-foreground hover:text-foreground",
    ),
  });
</script>

{#snippet statusBadge(status?: "changed" | "new" | null)}
  {#if status === "new" || status === "changed"}
    <span class="ui-badge" data-tone={status === "new" ? "add" : "mod"} data-size="xs">
      {status === "new" ? cm.newBadge : bt.statusChangedBadge}
    </span>
  {/if}
{/snippet}
{#snippet chgPills()}
  {#if showChg}<sh.FilterPillBar
      options={chgOpts}
      value={effChg}
      onSelect={selectChg}
      ariaLabel={cm.filters}
      class="shrink-0 gap-1"
    />{/if}
{/snippet}

{#snippet cardInner(card: BrowseCard, stretched: boolean)}
  <div class={cn("flex flex-col", card.tight ? "gap-1" : "gap-1.5")}>
    {#if card.codePos === "pill"}
      <div class="ui-between">
        <div class="ui-row-sm">
          <h2 class="text-base font-semibold text-foreground group-hover:text-primary">
            {card.title}
          </h2>
          {@render statusBadge(card.status)}
        </div>
        <code lang="en" class="archival-code rounded-md px-2 py-0.5">{card.code}</code>
      </div>
    {:else}
      <div class="ui-row-sm">
        {#if card.tagIcon}<Ic.Tag class="size-3.5 text-primary" />{/if}
        {#each card.badges ?? [] as b, idx (`${idx}:${b.label}`)}
          <span
            class={cn("ui-badge", b.mono && "font-mono")}
            data-tone={b.outline ? "outline" : "sec"}
            data-size="md"
            lang={b.lang}
          >
            {b.label}
          </span>
        {/each}
        {#if card.code && card.codePos === "inline"}<code lang="en" class="ui-meta-xs">
            {card.code}
          </code>{/if}
        {@render statusBadge(card.status)}
      </div>
      {#if card.eyebrow}<span lang={dataLang} class="text-xs text-muted-foreground">
          {card.eyebrow}
        </span>{/if}
      <h2
        data-card-title={stretched ? "" : undefined}
        lang={stretched ? undefined : card.titleLang}
        class={cn(
          "text-sm font-semibold text-foreground transition-colors",
          !stretched && "group-hover:text-primary",
        )}
      >
        {#if stretched}
          <sh.AppLink
            href={card.href}
            prefetch
            data-card-link=""
            title={card.desc ?? undefined}
            class={CARD_A}
          >
            <span lang={card.titleLang}>{card.title}</span>
          </sh.AppLink>
        {:else}{card.title}{/if}
      </h2>
      {#if card.code && card.codePos === "below"}<code lang="en" class="ui-meta-xs truncate">
          {card.code}
        </code>{/if}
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
      <div class="ui-row-sm pt-0.5">
        {#each card.seriesIds ?? [] as sid (sid)}{@render dui.seriesPill(sid, s.locale, s.channel, {
            compact: true,
            class: NEST_PILL,
          })}{/each}
      </div>
    {/if}
  </div>
  <div class="ui-between text-xs text-muted-foreground">
    <div class="ui-row">
      <span>{card.metrics.join(" · ")}</span>{@render dui.redactedBadges(
        card.redacted,
        card.voiced,
        { compact: true },
      )}
    </div>
    <Ic.ArrowRight
      data-card-arrow={stretched ? "" : undefined}
      class={cn(
        "size-3.5 shrink-0 text-muted-foreground transition-transform",
        !stretched && "group-hover:translate-x-0.5 group-hover:text-primary",
      )}
    />
  </div>
{/snippet}

{#snippet filterBar()}
  {#if isClient || isServer}
    <search class="ui-panel">
      {#if tab === "quests"}
        <div class="ui-between gap-2.5">
          <sh.SegmentedToggle
            options={questViewOpts}
            value={isSeries ? "series" : "quests"}
            ariaLabel={cm.viewsAria}
            size="md"
            onSelect={(next) =>
              visitSrv({
                quests_view: next,
                quest_family: next === "quests" ? selFam : s.quest_family,
                q: "",
                change: effChg,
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
        {#if isServer}
          {const ph = $derived(
            tab === "quests" ? bt.filterQuestsPlaceholder : filterBy(dt.tabs.npc),
          )}
          <form
            onsubmit={(e) => (e.preventDefault(), visitSrv({ q: serverQ.trim(), page: 1 }))}
            class="flex min-w-0 flex-1 items-center gap-2"
          >
            <sh.SearchInput
              bind:value={serverQ}
              onclear={() => ((serverQ = ""), s.q.length > 0 && visitSrv({ q: "", page: 1 }))}
              placeholder={ph}
              ariaLabel={ph}
              surface="background"
              class="flex-1"
            />
            <button type="submit" data-variant="primary" class="ui-btn text-sm">
              <Ic.Search class="size-3.5" />{i18n.t.portal.searchSubmit}
            </button>
          </form>
        {:else}
          <sh.SearchInput
            bind:value={localQ}
            oninput={() => (debouncedQ.set(localQ), syncUrl(true))}
            onclear={() => (debouncedQ.flush(""), syncUrl())}
            placeholder={clientPh}
            ariaLabel={clientPh}
            surface="background"
            class="flex-1"
          />
        {/if}
        {@render chgPills()}
      </div>
      {#if tab === "chapters" || tab === "quests"}
        <sh.FilterPillBar
          options={famOpts}
          value={isServer ? s.quest_family : selFam}
          onSelect={(f) =>
            isServer
              ? visitSrv({ quest_family: f, page: 1 })
              : ((selFam = f), (selArc = selStyle = null), syncUrl())}
          class="border-t border-border-subtle pt-2.5"
        />
      {/if}
      {#if chapSub}
        <div class="ui-row-sm border-t border-border-subtle pt-2.5">
          {#each chapSub.items as opt (opt.value ?? "__all__")}
            <button {...subBtnA(opt.value, chapSub.selected === opt.value, chapSub.onSelect)}>
              <span lang={opt.value !== null ? chapSub.lang : undefined}>{opt.label}</span>
            </button>
          {/each}
        </div>
      {:else if tab === "modes"}
        <sh.FilterPillBar
          options={modeOpts}
          value={selSub}
          onSelect={(sub) => ((selSub = sub), syncUrl())}
          ariaLabel={cm.viewsAria}
          class="border-t border-border-subtle pt-2.5"
        />
      {/if}
    </search>
  {:else if showChg}
    <div class="archival-card ui-between gap-3 p-3.5">{@render chgPills()}</div>
  {/if}
{/snippet}

{#snippet serverList()}
  {const isQuest = $derived(tab === "quests")}
  {const openLbl = $derived(i18n.t.changelog.dialogue.openReader)}
  <div class="archival-list">
    {#each serverRows as row (row.collection_id)}
      {const title = $derived(row.title || fmt(bt.untitledCollection, { id: row.collection_id }))}
      {const href = $derived(colHref(row.collection_id))}
      <div class={SRV_ROW}>
        <div class="ui-stack-xs min-w-0">
          <div class="ui-row-sm">
            {#if "quest_family" in row && row.quest_family}<span {...FAM_A}>
                {row.quest_family}
              </span>{/if}
            <sh.AppLink {href} data-row-link="" class={SRV_TITLE}>
              <span lang={row.title ? dataLang : undefined}>{title}</span>
            </sh.AppLink>
            <code lang="en" class="ui-meta-xs">{row.collection_id}</code>
            {@render statusBadge(row.changelog_status)}
          </div>
          {#if isQuest && "chapter_id" in row}
            <div class="ui-row text-xs text-muted-foreground">
              {#if row.chapter_id != null}
                <sh.AppLink
                  href={du.buildDialogueChapterUrl(row.chapter_id, s.locale, s.channel)}
                  class="ui-link ui-hit-expand relative z-10 text-muted-foreground"
                >
                  <span lang={dataLang}>
                    {dui.buildChapterLabel(row.chapter_num, row.chapter_title)}
                  </span>
                </sh.AppLink>
              {/if}
              {#if row.series != null && (row.series_quest_count ?? 0) >= 2}{@render dui.seriesPill(
                  row.series,
                  s.locale,
                  s.channel,
                  { class: NEST_PILL },
                )}{/if}
              {#if row.quest_tag}{@render dui.tagPill(
                  row.quest_tag,
                  s.locale,
                  s.channel,
                  true,
                  NEST_PILL,
                )}{/if}
            </div>
          {/if}
        </div>
        <div
          class="ui-row w-full shrink-0 justify-between gap-2.5 text-xs text-muted-foreground sm:w-auto sm:justify-end"
        >
          <div class="ui-row-sm">
            <span>
              {!isQuest && "conversation_count" in row
                ? `${cnt(bt.conversationsCount, row.conversation_count ?? 0)} · `
                : ""}{cnt(i18n.t.search.filters.speakerLines, row.line_count ?? 0)}
            </span>
            {@render dui.redactedBadges(row.redacted_line_count)}
            {#if isQuest && "subtitle_count" in row && (row.subtitle_count ?? 0) > 0}
              <span class="ui-badge font-normal">
                {cnt(bt.subtitlesCount, row.subtitle_count ?? 0)}
              </span>
            {/if}
          </div>
          <Ic.ArrowRight
            aria-hidden="true"
            class="size-3.5 shrink-0 text-muted-foreground transition-transform group-hover:translate-x-0.5 group-hover:text-primary sm:hidden"
          />
          <sh.AppLink
            {href}
            title={`${openLbl} — ${title}`}
            aria-label={`${openLbl}: ${title}`}
            class="archival-action relative z-10 hidden sm:inline-flex"
          >
            <Ic.BookOpen class="size-3.5 shrink-0" /><span>{openLbl}</span>
          </sh.AppLink>
        </div>
      </div>
    {/each}
  </div>
  <PaginationBar
    page={s.page}
    total={serverTotal}
    limit={s.limit}
    buildPageUrl={(page) =>
      du.buildDialogueIndexUrl({ ...s, tab, ...(tab === "npc" ? { sub: null } : {}), page })}
  />
{/snippet}

<svelte:head><title>{cm.dialogueBrowser} — {i18n.t.siteName}</title></svelte:head>

<AppShell
  bundle={p.bundle}
  channel={s.channel}
  locale={s.locale}
  activeNav="dialogue"
  requiresDialogue
  onChannelSwitch={(next: Channel) => next !== s.channel && visit(snap({ channel: next, page: 1 }))}
>
  <div {@attach cleanupUrl} class="ui-stack">
    <div class="flex flex-col gap-3">
      <div class={HDR_ROW}>
        <h1 class="ui-h1 shrink-0">{cm.dialogueBrowser}</h1>
        <div class="shrink-0 sm:order-3">
          {@render sh.localeSwitcher(
            s.locale,
            (next: Locale) =>
              next !== s.locale && visit(snap({ locale: next, arc: null, page: 1 })),
            p.supported_locales,
          )}
        </div>
        <DialogueQuickJump
          channel={s.channel}
          locale={s.locale}
          shortSha={p.bundle.short_sha}
          compact
          enableSlashShortcut
          questTags={p.quest_tags.map((it) => it.tag)}
          class="w-full sm:order-2 sm:ms-auto sm:w-72 md:w-80 lg:w-96"
        />
      </div>
      <nav {@attach sh.tabBarScroll} aria-label={cm.viewsAria} class="ui-tab-bar relative">
        {#each tabItems as [id, Icon, label, count] (id)}
          <sh.AppLink
            href={du.buildDialogueIndexUrl({ channel: s.channel, tab: id, locale: s.locale })}
            prefetch
            aria-current={tab === id ? "page" : undefined}
            data-active={tab === id ? "" : undefined}
            class="ui-tab gap-2 px-3 py-2"
          >
            <Icon class="size-4" />{label}<span class={TAB_CNT}>{num(count)}</span>
          </sh.AppLink>
        {/each}
      </nav>
    </div>
    <section class="ui-stack">
      {@render filterBar()}
      <div class="text-xs text-muted-foreground">{summaryText}</div>
      {#if (isServer ? serverRows.length : activeCards.length) === 0}
        {@render sh.emptyState({
          message: cm.emptyFiltered,
          actionLabel: hasFilters ? cm.clearFilters : undefined,
          onAction: hasFilters ? clearAll : undefined,
        })}
      {:else if isServer}
        {@render serverList()}
      {:else}
        <div
          {@attach syncCardsChunk}
          class={cn("grid gap-3 sm:grid-cols-2", tab !== "pools" && "lg:grid-cols-3")}
        >
          {#each visibleCards as card, idx (card.key)}
            {#if tab === "chapters"}
              <div class={cn("ui-stretched-card", idx >= 16 && "deferred-card")}>
                {@render cardInner(card, true)}
              </div>
            {:else}
              <sh.AppLink
                href={card.href}
                prefetch
                class={cn(
                  "ui-link-card group focus-visible:outline-offset-2",
                  card.tight ? "gap-2.5" : "gap-3",
                  idx >= 16 && "deferred-card",
                )}
              >
                {@render cardInner(card, false)}
              </sh.AppLink>
            {/if}
          {/each}
        </div>
      {/if}
    </section>
  </div>
</AppShell>
