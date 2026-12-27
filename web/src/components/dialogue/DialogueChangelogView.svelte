<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import { onDestroy } from "svelte";
  import type { Attachment } from "svelte/attachments";
  import { SvelteMap, SvelteSet } from "svelte/reactivity";

  import * as dui from "@/components/dialogue/dialogue-ui.svelte";
  import * as sh from "@/components/shared";
  import * as Ic from "@/components/shared/icons.ts";
  import type * as T from "@/generated/types";
  import * as ds from "@/lib/dialogue-script.ts";
  import * as du from "@/lib/dialogue-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import * as su from "@/lib/search-url.ts";
  import { AsyncResource, ChunkedListController, DebouncedValue } from "@/lib/ui.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  type IC = dui.IconComp;
  type SecF = "all" | "updated" | "new" | "pools";
  type RowV = "updated" | "chapter_new" | "group_new" | "pool";
  type CardV = "chapter_new" | "group_new";
  type NStr = string | null | undefined;
  type Fn = (x: string) => void;
  type Entry = T.DialogueChangelogEntry;
  type Coll = Entry["collection"];
  type SList = readonly T.SpeakerLineCount[];
  type SO = sh.SelectOption[];
  type BdEntry = T.ChangelogSpeakerCollection | T.ChangelogRedactedVoiceCollection;
  type CardHdr = readonly [IC, string, boolean, string, du.QuestFamily?, string?];
  type Grp = { entries: readonly unknown[]; totalNewLines: number; totalRedactedLines: number };
  type Chip = { name: string; addedCount: number; modifiedCount: number };
  type LbRow = Record<"key" | "label" | "badge", string> &
    Record<"bt" | "bv", number> &
    Partial<Record<"title" | "note", string> & Record<"ov" | "ti", SList>> & {
      extra: Record<string, string>;
      rank: number | null;
      isMeta?: boolean;
      voiced?: number;
    };
  const KINDS =
    "quest anecdote activity_talk homeworld gcg role_combat npc talk_type global_dialog reminder".split(
      " ",
    ) as du.CollectionKind[];
  const FAMILIES: readonly du.QuestFamily[] = ["AQ", "LQ", "EQ", "WQ", "IQ"];
  const MAX_CHIPS = 8;
  const MAX_VARIANTS = 6;
  const VIEW_PROP: Record<du.DialogueChangelogSubView, string> = {
    collections: "dialogue_changelog",
    speakers: "dialogue_added_speakers",
    redacted_voice: "dialogue_redacted_voice_cues",
  };
  const CHIP_ARR =
    "size-2.5 shrink-0 text-muted-foreground opacity-70 group-hover:text-primary group-hover:opacity-100";
  const MORE_C =
    "archival-pill bg-card font-medium text-primary hover:bg-accent hover:text-accent-foreground";
  const HDR_PLAIN =
    "border-b border-border-subtle bg-surface-subtle/70 px-4 py-2 text-xs font-semibold text-muted-foreground";
  const LB =
    "flex min-w-0 flex-1 items-center gap-2.5 text-left focus-visible:rounded-sm focus-visible:outline-offset-2";
  const LB_N = "truncate text-sm font-semibold text-foreground";
  const LB_B = "ui-badge px-2.5 py-0.5 font-mono text-xs font-semibold";
  const NOTE_C = "text-xs text-muted-foreground tabular-nums";
  const BAR_T = "flex h-full w-[var(--bar-w)] overflow-hidden rounded-full bg-primary/25";
  const BAR_V = "h-full w-[var(--voiced-w)] bg-primary/80";
  const ADD_N = "font-mono text-diff-add-foreground tabular-nums";
  const MOD_N = "font-mono text-diff-mod-foreground tabular-nums";
  const NOTE_BOX =
    "ui-panel-subtle flex items-start gap-2 bg-surface-subtle/60 px-3 py-2 text-xs text-muted-foreground";
  const S_IN = { surface: "card", class: "w-full sm:w-80" } as const;
  let p: {
    shortSha: string;
    supportedLocales: readonly su.Locale[];
    state: T.DialogueChangelogQueryState;
    tabCounts?: T.DialogueChangelogTabCounts | null;
    changelog?: T.DialogueChangelogResponse | null;
    addedSpeakers?: readonly T.ChangelogSpeakerBreakdown[] | null;
    redactedVoiceCues?: readonly T.ChangelogRedactedVoiceCue[] | null;
    hasRedactedVoiceCues?: boolean;
    questTags?: readonly T.QuestTagSummary[];
  } = $props();
  const s = $derived(p.state);
  const cm = $derived(i18n.t.common);
  const dl = $derived(i18n.t.dialogue);
  const clT = $derived(i18n.t.changelog.dialogue);
  const tags = $derived(p.questTags ?? []);
  const chLoc = $derived({ channel: s.channel, locale: s.locale });
  const chLocKey = $derived(`${s.channel}:${s.locale}`);
  const scopeKey = $derived([chLocKey, s.kind, s.quest_family, s.quest_tag].join(":"));
  const lang = $derived(dui.localeToHtmlLang(s.locale));
  const n = (v: number) => i18n.num(v);
  const clCache = new SvelteMap<string, T.DialogueChangelogResponse>();
  const spCache = new SvelteMap<string, readonly T.ChangelogSpeakerBreakdown[]>();
  const vcCache = new SvelteMap<string, readonly T.ChangelogRedactedVoiceCue[]>();
  let pendingView = $derived.by<du.DialogueChangelogSubView | null>(
    () => (void scopeKey, void s.view, null),
  );
  let loadingView = $derived.by<du.DialogueChangelogSubView | null>(
    () => (void scopeKey, void s.view, null),
  );
  let loadErrorView = $derived.by<du.DialogueChangelogSubView | null>(
    () => (void scopeKey, void s.view, null),
  );
  const activeView = $derived<du.DialogueChangelogSubView>(pendingView ?? s.view);
  const isVoice = $derived(activeView === "redacted_voice");
  const propClValid = $derived(
    p.changelog != null && (s.view === "collections" || (p.changelog.entries?.length ?? 0) > 0),
  );
  const propSpValid = $derived(
    p.addedSpeakers != null && (s.view === "speakers" || p.addedSpeakers.length > 0),
  );
  const propVcValid = $derived(
    p.redactedVoiceCues != null && (s.view === "redacted_voice" || p.redactedVoiceCues.length > 0),
  );
  $effect(() => {
    if (propClValid && p.changelog) clCache.set(scopeKey, p.changelog);
    if (propSpValid && p.addedSpeakers) spCache.set(scopeKey, p.addedSpeakers);
    if (propVcValid && p.redactedVoiceCues) vcCache.set(scopeKey, p.redactedVoiceCues);
  });
  const activeChangelog = $derived(clCache.get(scopeKey) ?? (propClValid ? p.changelog! : null));
  const activeSpeakers = $derived(spCache.get(scopeKey) ?? (propSpValid ? p.addedSpeakers! : null));
  const activeCues = $derived(vcCache.get(scopeKey) ?? (propVcValid ? p.redactedVoiceCues! : null));
  const speakersList = $derived(activeSpeakers ?? []);
  const cues = $derived(activeCues ?? []);
  let spSearch = $derived.by(() => (void chLocKey, ""));
  let vcSearch = $derived.by(() => (void chLocKey, ""));
  const spDebounced = new DebouncedValue("", 135);
  const vcDebounced = new DebouncedValue("", 135);
  $effect(() => {
    void chLocKey;
    spDebounced.flush("");
    vcDebounced.flush("");
  });
  let secFilter = $derived.by<SecF>(() => (void scopeKey, void activeView, "all"));
  let expandedKey = $derived.by<string | null>(() => (void scopeKey, void activeView, null));
  const expEntries = new SvelteSet<string>();
  const expVars = new SvelteSet<string>();
  const bdCache = new SvelteMap<string, readonly BdEntry[]>();
  const bdRes = new AsyncResource<readonly BdEntry[]>();
  const updChunk = new ChunkedListController(80, 80);
  const poolChunk = new ChunkedListController(80, 80);
  const chGrpChunk = new ChunkedListController(40, 40);
  const tagGrpChunk = new ChunkedListController(40, 40);
  const standaloneChunk = new ChunkedListController(80, 80);
  const lbChunk = new ChunkedListController(80, 80);
  onDestroy(() => {
    bdRes.dispose();
    spDebounced.dispose();
    vcDebounced.dispose();
    updChunk.dispose();
    poolChunk.dispose();
    chGrpChunk.dispose();
    tagGrpChunk.dispose();
    standaloneChunk.dispose();
    lbChunk.dispose();
  });
  const scopeCleanup: Attachment = () => (void scopeKey, bdRes.abort);
  const search = $derived(isVoice ? vcSearch : spSearch);
  const effSearch = $derived(isVoice ? vcDebounced.value : spDebounced.value);
  const setS = (v: string, flush = false) => {
    if (isVoice) {
      vcSearch = v;
      if (flush) vcDebounced.flush(v);
      else vcDebounced.set(v);
    } else {
      spSearch = v;
      if (flush) spDebounced.flush(v);
      else spDebounced.set(v);
    }
  };
  const togVar = (k: string) => (expVars.has(k) ? expVars.delete(k) : expVars.add(k));
  const mkOpts = (all: string, xs: readonly (readonly [string, string, string])[]) => [
    { value: "", label: all },
    ...xs.map(([value, l, d]) => ({
      value,
      label: i18n.lang === "zh-Hans" ? `${l}（${d}）` : `${l} (${d})`,
    })),
  ];
  const sf = (ariaLabel: string, v: NStr, options: SO, onchange: Fn, cls?: string) => {
    return { ariaLabel, value: v ?? "", options, onchange, class: cls };
  };
  const grouped = $derived(ds.groupChangelogEntries(activeChangelog?.entries ?? []));
  const gSum = ({ entries, totalNewLines: a, totalRedactedLines: r }: Grp) =>
    [
      i18n.count(dl.browse.questsCount, entries.length),
      a > 0 && i18n.count(clT.addedLinesShort, a),
      r > 0 && i18n.count(cm.redactedLines, r),
    ]
      .filter(Boolean)
      .join(" · ");
  const sumL = (xs: readonly { entries: readonly unknown[] }[]) =>
    xs.reduce((a, g) => a + g.entries.length, 0);
  const totalCount = $derived(activeChangelog?.entries?.length ?? 0);
  const collectionsBadgeCount = $derived(p.tabCounts?.collections ?? totalCount);
  const speakersBadgeCount = $derived(p.tabCounts?.speakers ?? speakersList.length);
  const voiceBadgeCount = $derived(p.tabCounts?.redacted_voice ?? cues.length);
  const updCount = $derived(grouped.updatedBounded.length);
  const newCount = $derived(
    sumL(grouped.newChapterGroups) + sumL(grouped.newTagGroups) + grouped.newStandalone.length,
  );
  const poolsCount = $derived(grouped.unboundedPools.length);
  const secCnt = $derived({ all: 1, updated: updCount, new: newCount, pools: poolsCount });
  const effSec = $derived<SecF>(secCnt[secFilter] ? secFilter : "all");
  const hasFilters = $derived(s.kind !== null || s.quest_family !== null || s.quest_tag !== null);
  const nav = (patch: Partial<T.DialogueChangelogQueryState>) =>
    router.get(du.buildDialogueChangelogUrl({ ...s, view: activeView, ...patch }));
  function hasCachedView(v: du.DialogueChangelogSubView): boolean {
    if (v === "collections")
      return activeChangelog !== null && (clCache.has(scopeKey) || propClValid);
    if (v === "speakers") return activeSpeakers !== null && (spCache.has(scopeKey) || propSpValid);
    return activeCues !== null && (vcCache.has(scopeKey) || propVcValid);
  }
  let autoFetchedKey = "";
  function switchView(nextView: du.DialogueChangelogSubView, force = false): void {
    if (!force && nextView === activeView) return;
    const url = du.buildDialogueChangelogUrl({ ...s, view: nextView });
    const cached = !force && hasCachedView(nextView);
    pendingView = nextView;
    loadErrorView = null;
    loadingView = cached ? null : nextView;
    router.get(
      url,
      {},
      {
        only: cached ? ["dialogue_state"] : ["dialogue_state", VIEW_PROP[nextView]],
        preserveState: true,
        preserveScroll: true,
        onCancel: () => {
          if (loadingView === nextView) loadingView = null;
          if (pendingView === nextView) pendingView = null;
        },
        onFinish: () => {
          if (loadingView === nextView) loadingView = null;
        },
        onError: () => {
          loadErrorView = nextView;
        },
      },
    );
  }
  const activeTabDataLoaded = $derived(
    activeView === "collections"
      ? activeChangelog !== null
      : activeView === "speakers"
        ? activeSpeakers !== null
        : activeCues !== null,
  );
  $effect(() => {
    const k = `${scopeKey}:${s.view}`;
    if (
      activeView === s.view &&
      !activeTabDataLoaded &&
      loadingView === null &&
      loadErrorView === null &&
      autoFetchedKey !== k
    ) {
      autoFetchedKey = k;
      switchView(s.view, true);
    }
  });
  const clearFilters = () => nav({ kind: null, quest_family: null, quest_tag: null });
  const collUrl = (id: string, o?: Parameters<typeof du.buildDialogueCollectionUrl>[1]) =>
    du.buildDialogueCollectionUrl(id, { ...chLoc, ...o });
  const cueHref = (id: string, b: boolean, lbl: string) =>
    collUrl(id, { cue: b ? lbl : null, view: b ? undefined : "redacted" });
  const bdKey = (k: string) => `${isVoice ? "vc" : "sp"}:${scopeKey}:${k}`;
  const chCard = (g: (typeof grouped.newChapterGroups)[number]): readonly [string, CardHdr] => {
    const lbl = dui.buildChapterLabel(g.chapterNum, g.chapterTitle);
    const u = du.buildDialogueChapterUrl(g.chapterId, s.locale, s.channel);
    return [
      lbl || i18n.fmt(dl.browse.untitledChapter, { id: g.chapterId }),
      [Ic.BookOpen, u, Boolean(lbl), gSum(g), g.questFamily ?? undefined],
    ];
  };
  const rows = $derived.by((): LbRow[] => {
    if (isVoice) {
      const max = Math.max(1, ...cues.map((c) => c.voiced_line_count));
      return cues.flatMap((c, i) => {
        if (!dui.matchesVoiceCueQuery(c, vcDebounced.value)) return [];
        const bt = Math.max(2, Math.min(100, Math.round((c.voiced_line_count / max) * 100)));
        const [key, label] = [ds.voiceCueKey(c), ds.formatVoiceCueLabel(c)];
        const extra = { voice_dir: c.voice_dir, voice_token: c.voice_token };
        const note = i18n.count(cm.collectionsCount, c.collection_count);
        const [rank, badge, title, bv] = [i + 1, n(c.voiced_line_count), c.sample_file, 100];
        return [{ key, extra, rank, label, title, note, badge, bt, bv }];
      });
    }
    let rankN = 0;
    const max = Math.max(
      1,
      ...speakersList.map((sp) => (sp.is_metadata_fallback ? 0 : sp.new_line_count)),
    );
    return speakersList.flatMap((sp) => {
      const isMeta = Boolean(sp.is_metadata_fallback) || !sp.new_line_count;
      const rank = isMeta ? null : ++rankN;
      if (!ds.matchesSpeakerQuery(sp, spDebounced.value)) return [];
      const voiced = sp.new_voiced_line_count ?? 0;
      const { totalPct: bt, voicedOfBarPct: bv } = ds.computeSpeakerVoicedBarPercents(
        sp.new_line_count,
        voiced,
        max,
      );
      const [key, label, extra, badge] = [
        sp.name,
        sp.name,
        { speaker: sp.name },
        `+${n(sp.new_line_count)}`,
      ];
      const [ov, ti] = [sp.override_variants, sp.title_variants];
      return [{ key, extra, rank, label, badge, bt, bv, isMeta, voiced, ov, ti }];
    });
  });
  function loadBreakdown(row: LbRow) {
    const ck = bdKey(row.key);
    if (bdRes.isLoading(ck)) return;
    const path = `/_internal/dialogue/changelog-${isVoice ? "redacted-voice" : "speaker"}-collections`;
    const { channel, locale, kind, quest_family: family, quest_tag: tag } = s;
    const params = { ...row.extra, channel, locale, kind, family, tag };
    void bdRes
      .load(ck, (sig) => dui.fetchJsonItems<BdEntry>(path, params, p.shortSha, sig))
      .then((it) => it && bdCache.set(ck, it));
  }
  const togBd = (row: LbRow) => {
    expandedKey = expandedKey === row.key ? null : row.key;
    if (expandedKey === row.key && !bdCache.has(bdKey(row.key))) loadBreakdown(row);
  };
  function spkUrl(id: string, b: boolean, isNew: boolean, spk: string, add: number, mod: number) {
    const ok = add > 0 || mod > 0;
    if (b) return collUrl(id, { changes: !isNew && ok, speaker: ok ? spk : null });
    if (!ok) return collUrl(id);
    const changelog = ds.resolvePoolSpeakerChangelogFilter(add, mod);
    const [collection_id, speaker_name] = [id, spk];
    const st = su.createDefaultSearchState({ ...chLoc, collection_id, speaker_name, changelog });
    return su.buildTextSearchUrl(st, { changelogMode: true });
  }
  const chipUrl = (cid: string, e: Entry, c: Chip) =>
    spkUrl(cid, e.is_bounded, e.is_new_collection, c.name, c.addedCount, c.modifiedCount);
  const eCounts = (e: Entry) =>
    [
      e.new_line_count,
      e.modified_line_count,
      e.redacted_line_count ?? 0,
      e.redacted_voiced_line_count ?? 0,
    ] as const;
  const hasUpdMeta = (c: Coll) =>
    !!(
      c.chapter_id != null ||
      c.quest_tag ||
      (c.series != null && (c.series_quest_count ?? 0) >= 2)
    );
  function mapBreakdown(raw: BdEntry, rk: string, rlbl: string) {
    const title = !raw.is_bounded
      ? du.getPoolLabel(raw.collection_id, i18n.t)
      : raw.title || i18n.fmt(dl.browse.untitledCollection, { id: raw.collection_id });
    const tLang = raw.is_bounded && raw.title?.trim() ? lang : undefined;
    const ch = raw.chapter_title ? dui.buildChapterLabel(raw.chapter_num, raw.chapter_title) : "";
    if (isVoice) {
      const it = raw as T.ChangelogRedactedVoiceCollection;
      const b = it.is_bounded;
      const [href, icon] = [cueHref(it.collection_id, b, rlbl), (b ? Ic.BookOpen : Ic.Globe) as IC];
      const counts = [0, 0, it.redacted_line_count ?? 0, it.voiced_line_count ?? 0] as const;
      const label = b ? clT.openSpeakerInCollection : clT.openPool;
      return { title, tLang, ch, href, voiced: 0, counts, icon, label };
    }
    const it = raw as T.ChangelogSpeakerCollection;
    const [add, mod, b] = [it.new_line_count ?? 0, it.modified_line_count ?? 0, it.is_bounded];
    const ok = add > 0 || mod > 0;
    const label = !ok
      ? b
        ? clT.openReader
        : clT.openPool
      : !b
        ? clT.openSpeakerInTextChangelog
        : it.is_new_collection
          ? clT.openSpeakerInCollection
          : clT.openSpeakerChangesInCollection;
    const href = spkUrl(it.collection_id, b, Boolean(it.is_new_collection), rk, add, mod);
    const voiced = it.new_voiced_line_count ?? 0;
    const icon = (b ? Ic.BookOpen : ok ? Ic.Search : Ic.Globe) as IC;
    const counts = [add, mod, it.redacted_line_count ?? 0, 0] as const;
    return { title, tLang, ch, href, voiced, counts, icon, label };
  }
  const visibleUpd = $derived(updChunk.slice(grouped.updatedBounded));
  const visiblePools = $derived(poolChunk.slice(grouped.unboundedPools));
  const visibleChGroups = $derived(chGrpChunk.slice(grouped.newChapterGroups));
  const visibleTagGroups = $derived(tagGrpChunk.slice(grouped.newTagGroups));
  const visibleStandalone = $derived(standaloneChunk.slice(grouped.newStandalone));
  const visibleRows = $derived(lbChunk.slice(rows));
  const syncUpdChunk = updChunk.attach(
    () => grouped.updatedBounded.length,
    () => `${scopeKey}:${effSec}:upd`,
  );
  const syncPoolChunk = poolChunk.attach(
    () => grouped.unboundedPools.length,
    () => `${scopeKey}:${effSec}:pool`,
  );
  const syncChGrpChunk = chGrpChunk.attach(
    () => grouped.newChapterGroups.length,
    () => `${scopeKey}:${effSec}:ch`,
  );
  const syncTagGrpChunk = tagGrpChunk.attach(
    () => grouped.newTagGroups.length,
    () => `${scopeKey}:${effSec}:tag`,
  );
  const syncStandaloneChunk = standaloneChunk.attach(
    () => grouped.newStandalone.length,
    () => `${scopeKey}:${effSec}:sa`,
  );
  const syncLbChunk = lbChunk.attach(
    () => rows.length,
    () => `${scopeKey}:${activeView}:${effSearch}`,
  );
  const viewOptions = $derived<readonly sh.SegmentedOption<du.DialogueChangelogSubView>[]>(
    (
      [
        ["collections", clT.viewCollections, Ic.MessagesSquare, collectionsBadgeCount, true],
        ["speakers", clT.viewSpeakers, Ic.Users, speakersBadgeCount, true],
        [
          "redacted_voice",
          clT.viewRedactedVoice,
          Ic.Volume2,
          voiceBadgeCount,
          !!p.hasRedactedVoiceCues,
        ],
      ] as const
    )
      .filter((x) => x[4])
      .map(([value, label, icon, c]) => ({ value, label, icon, badge: n(c) })),
  );
  const kLbl = (k: du.CollectionKind) => du.getCollectionKindLabel(k, i18n.t);
  const fLbl = (f: du.QuestFamily) => du.getQuestFamilyLabel(f, i18n.t);
  const kindOpts = $derived(
    mkOpts(
      clT.allKinds,
      KINDS.map((k) => [k, kLbl(k), k]),
    ),
  );
  const famOpts = $derived(
    mkOpts(
      clT.allFamilies,
      FAMILIES.map((f) => [f, fLbl(f), f]),
    ),
  );
  const tagOpts = $derived.by(() => {
    const tl = (t: string) => du.getQuestTagLabel(t, i18n.t);
    const qt = s.quest_tag;
    const ex = qt && !tags.some((t) => t.tag === qt) ? [[qt, tl(qt), n(0)] as const] : [];
    const xs = tags.map((t) => [t.tag, tl(t.tag), n(t.quest_count)] as const);
    return mkOpts(clT.allTags, [...ex, ...xs]);
  });
  const secOpts = $derived<readonly sh.FilterPillOption<SecF>[]>(
    (
      [
        ["all", sh.parenCount(dl.families.all, totalCount), totalCount, undefined],
        ["updated", i18n.count(clT.sectionFilterUpdated, updCount), updCount, "mod"],
        ["new", sh.parenCount(clT.sectionNewBounded, newCount), newCount, "add"],
        ["pools", i18n.count(clT.sectionFilterPools, poolsCount), poolsCount, undefined],
      ] as const
    )
      .filter(([v, , c]) => v === "all" || c > 0)
      .map(([value, label, , tone]) => ({ value, label, tone })),
  );
  const onSec = (x: SecF) => (secFilter = x);
  const onKindChange = (raw: string) => {
    const kind = (raw || null) as du.CollectionKind | null;
    const drop = kind !== null && kind !== "quest";
    nav({ kind, quest_family: drop ? null : s.quest_family, quest_tag: drop ? null : s.quest_tag });
  };
  const onFamChange = (v: string) => nav({ quest_family: (v || null) as du.QuestFamily | null });
  const onTagChange = (v: string) => nav({ quest_tag: v || null });
  const chipTitle = (e: Entry) =>
    !e.is_bounded
      ? clT.openSpeakerInTextChangelog
      : e.is_new_collection
        ? clT.openSpeakerInCollection
        : clT.openSpeakerChangesInCollection;
  const togExp = (k: string) => (expEntries.has(k) ? expEntries.delete(k) : expEntries.add(k));
  const emptyO = (onAction?: () => void) => ({
    message: cm.emptyFiltered,
    actionLabel: onAction ? cm.clearFilters : undefined,
    onAction,
  });
  const dShort = $derived(clT.openInContextDiffShort);
  const dFull = $derived(clT.openInContextDiff);
</script>

{#snippet metaPills(c: Coll, showTag = true)}
  {#if c.series != null && (c.series_quest_count ?? 0) >= 2}
    {@render dui.seriesPill(c.series, s.locale, s.channel)}
  {/if}
  {#if showTag && c.quest_tag}{@render dui.tagPill(c.quest_tag, s.locale, s.channel, false)}{/if}
{/snippet}
{#snippet collBadge(fam: du.QuestFamily | null | undefined, kind: du.CollectionKind)}
  <span data-tone="sec" lang={fam ? "en" : undefined} class={cn("ui-badge", fam && "font-mono")}>
    {fam ?? kLbl(kind)}
  </span>
{/snippet}
{#snippet countPills(c: readonly [number, number, number, number])}
  <div class="ui-row-sm text-[11px]">
    {#each [["add", c[0], clT.addedLinesShort, null], ["mod", c[1], clT.modifiedLinesShort, null], ["warn", c[2], cm.redactedLines, Ic.EyeOff], ["primary", c[3], cm.voicedLines, Ic.Volume2]] as const as [tone, cnt, tpl, Icon] (tone)}
      {#if cnt > 0}
        <span data-tone={tone} class="ui-badge">
          {#if Icon}<Icon class="size-3 shrink-0" />{/if}{i18n.count(tpl, cnt)}
        </span>
      {/if}
    {/each}
  </div>
{/snippet}
{#snippet actionLink(href: string, Icon: IC, label: string, primary = false, title?: string)}
  {const v = $derived(primary ? "primary" : undefined)}
  {const cls = $derived(cn(primary ? "ui-btn" : "archival-action", "max-w-full"))}
  <sh.AppLink {href} {title} data-variant={v} data-size="sm" class={cls}>
    <Icon class="size-3.5 shrink-0" />{label}
  </sh.AppLink>
{/snippet}
{#snippet secHead(Icon: IC, iconCls: string, title: string, count: number)}
  <div class="flex items-center gap-2">
    <Icon class={cn("size-4", iconCls)} />
    <h2 class="ui-h2">{title}</h2>
    <span data-tone="sec" class="ui-badge font-mono">{n(count)}</span>
  </div>
{/snippet}
{#snippet topSpeakers(entry: Entry)}
  {const cid = $derived(entry.collection.collection_id)}
  {const vc = $derived(entry.redacted_voice_cues ?? [])}
  {const showCues = $derived(!entry.new_line_count && !entry.modified_line_count && vc.length > 0)}
  {const expKey = $derived(`${scopeKey}:${cid}`)}
  {const isExp = $derived(expEntries.has(expKey))}
  {const chips = $derived(showCues ? [] : ds.mergeEntrySpeakerChips(entry))}
  {const total = $derived(showCues ? vc.length : chips.length)}
  {#if total > 0}
    <div lang={showCues ? undefined : lang} class="ui-row-sm text-[11px] text-muted-foreground">
      {#if showCues}
        {const co = $derived(entry.is_bounded ? undefined : { pool: true })}
        {#each isExp ? vc : vc.slice(0, MAX_CHIPS) as cue (ds.voiceCueKey(cue))}
          {@render dui.cueChip(cue, cid, s.locale, s.channel, co)}
        {/each}
      {:else}
        {#each isExp ? chips : chips.slice(0, MAX_CHIPS) as ch (ch.name)}
          {#if ch.isMetadataFallback || (!ch.addedCount && !ch.modifiedCount)}
            <sh.TouchHint
              variant="chip"
              label={ch.name}
              title={cm.metadata}
              text={dl.reader.metadataFallbackTooltip}
              tone="warn"
            />
          {:else}
            <sh.AppLink
              href={chipUrl(cid, entry, ch)}
              title={chipTitle(entry)}
              data-interactive=""
              class="ui-chip group"
            >
              {ch.name}
              {#if ch.addedCount > 0}<span class={ADD_N}>+{n(ch.addedCount)}</span>{/if}
              {#if ch.modifiedCount > 0}<span class={MOD_N}>~{n(ch.modifiedCount)}</span>{/if}
              {#if !entry.is_bounded}<Ic.ArrowUpRight class={CHIP_ARR} />{/if}
            </sh.AppLink>
          {/if}
        {/each}
      {/if}
      {#if total > MAX_CHIPS}
        {const more = $derived(
          isExp
            ? cm.showFewer
            : i18n.count(showCues ? cm.moreItems : clT.moreSpeakers, total - MAX_CHIPS),
        )}
        <button type="button" aria-expanded={isExp} onclick={() => togExp(expKey)} class={MORE_C}>
          {more}
        </button>
      {/if}
    </div>
  {/if}
{/snippet}
{#snippet collectionRow(entry: Entry, v: RowV, idx = 0)}
  {const c = $derived(entry.collection)}
  {const cid = $derived(c.collection_id)}
  {const hasDiff = $derived(entry.new_line_count > 0 || entry.modified_line_count > 0)}
  {const bHref = $derived(collUrl(cid))}
  {const dHref = $derived(collUrl(cid, { changes: true }))}
  {const bold = $derived(v === "updated" || v === "pool")}
  {const lCls = $derived(cn("ui-link text-sm", bold ? "font-semibold" : "font-medium"))}
  {const title = $derived(
    v === "pool" ? du.getPoolLabel(cid, i18n.t) : du.getCollectionDisplayTitle(c, i18n.t),
  )}
  <div
    class={cn(
      "ui-list-row hover:bg-transparent",
      bold && "gap-2.5 py-3.5",
      idx >= 16 && "deferred-row",
    )}
    style:--deferred-h={idx >= 16 ? "96px" : undefined}
  >
    <div class="ui-stack-xs min-w-0">
      <div class="ui-row-sm">
        {#if v === "updated" || v === "group_new"}{@render collBadge(c.quest_family, c.kind)}{/if}
        <sh.AppLink href={bold && hasDiff ? dHref : bHref} class={lCls}>
          <span lang={v !== "pool" && c.title?.trim() ? lang : undefined}>{title}</span>
        </sh.AppLink>
        <code lang="en" class={v === "pool" ? "archival-code" : "ui-meta-xs"}>{cid}</code>
        {#if v === "chapter_new" || v === "group_new"}
          {@render metaPills(c, v === "chapter_new")}
        {/if}
      </div>
      {#if v === "updated" && hasUpdMeta(c)}
        <div class="ui-row text-xs text-muted-foreground">
          {#if c.chapter_id != null}
            {const cu = $derived(du.buildDialogueChapterUrl(c.chapter_id, s.locale, s.channel))}
            <sh.AppLink href={cu} class="ui-link w-fit text-muted-foreground">
              <span {lang}>{dui.buildChapterLabel(c.chapter_num, c.chapter_title)}</span>
            </sh.AppLink>
          {/if}
          {@render metaPills(c)}
        </div>
      {/if}
      {@render topSpeakers(entry)}
    </div>
    <div class="ui-row max-w-full min-w-0 sm:shrink-0">
      {@render countPills(eCounts(entry))}
      {#if bold && hasDiff}{@render actionLink(dHref, Ic.FileDiff, dShort, true, dFull)}{/if}
      {#if v === "pool"}
        {@render actionLink(bHref, Ic.Globe, clT.openPool)}
      {:else if !(v === "updated" && hasDiff)}
        {@render actionLink(bHref, Ic.BookOpen, clT.openReader)}
      {/if}
    </div>
  </div>
{/snippet}
{#snippet listSection(
  totalEntries: number,
  entries: readonly Entry[],
  v: "updated" | "pool",
  syncAtt: Attachment,
)}
  {const isU = $derived(v === "updated")}
  <section class="flex flex-col gap-3">
    {@render secHead(
      isU ? Ic.FileDiff : Ic.Globe,
      isU ? "text-diff-mod-foreground" : "text-primary",
      isU ? clT.sectionUpdatedBounded : clT.sectionUnboundedPools,
      totalEntries,
    )}
    <div {@attach syncAtt} class="archival-list">
      {#each entries as e, idx (e.collection.collection_id)}{@render collectionRow(
          e,
          v,
          idx,
        )}{/each}
    </div>
  </section>
{/snippet}
{#snippet cardBox(
  entries: readonly Entry[],
  v: CardV,
  title: string,
  h?: CardHdr,
  deferred = false,
  syncAtt?: Attachment,
)}
  <div class={cn("archival-card", deferred && "deferred-card")}>
    <div class={h ? "ui-card-hdr bg-surface-subtle/70" : HDR_PLAIN}>
      {#if h}
        {const [Icon, href, isData, summary, fam, code] = $derived(h)}
        <div class="ui-row min-w-0">
          <Icon class="size-4 shrink-0 text-primary" />
          {#if fam}<span data-tone="sec" lang="en" class="ui-badge font-mono">{fam}</span>{/if}
          <sh.AppLink
            {href}
            class="ui-link min-w-0 text-sm font-semibold [overflow-wrap:anywhere] break-words"
          >
            <span lang={isData ? lang : undefined}>{title}</span>
          </sh.AppLink>
          {#if code}<code lang="en" class="ui-meta-xs min-w-0 [overflow-wrap:anywhere] break-words">
              {code}
            </code>{/if}
        </div>
        {#if summary}<span class="text-xs text-muted-foreground">{summary}</span>{/if}
      {:else}{title}{/if}
    </div>
    <div {@attach syncAtt} class="flex flex-col divide-y divide-border-subtle">
      {#each entries as e, idx (e.collection.collection_id)}{@render collectionRow(
          e,
          v,
          idx,
        )}{/each}
    </div>
  </div>
{/snippet}
{#snippet breakdownList(row: LbRow, ck: string, rawItems: readonly BdEntry[] | null)}
  <div class="border-t border-border-subtle bg-surface-subtle/60 px-4 py-3">
    <div class="mb-2.5 text-xs font-semibold text-foreground">
      {isVoice ? clT.redactedVoiceCollectionsHeading : clT.speakerCollectionsHeading}
    </div>
    {#if bdRes.isLoading(ck)}
      <div class="flex items-center gap-2 py-3 text-xs text-muted-foreground">
        <Ic.LoaderCircle class="size-3.5 animate-spin" />{cm.loading}
      </div>
    {:else if bdRes.isError(ck)}
      {const err = $derived(i18n.fmt(cm.loadError, { target: clT.speakerCollectionsHeading }))}
      {@render sh.errorAlert(err, { compact: true, onRetry: () => loadBreakdown(row) })}
    {:else if rawItems !== null}
      <ul class="flex flex-col gap-1.5">
        {#each rawItems as raw (raw.collection_id)}
          {const bi = $derived(mapBreakdown(raw, row.key, row.label))}
          <li class="ui-between rounded-lg border border-border-subtle bg-card px-3 py-2 text-xs">
            <div class="ui-row-sm min-w-0">
              {@render collBadge(raw.quest_family, raw.kind)}
              <sh.AppLink href={bi.href} class="ui-link min-w-0 font-medium break-words">
                <span lang={bi.tLang}>{bi.title}</span>
              </sh.AppLink>
              {#if bi.ch}<span {lang} class="min-w-0 break-words text-muted-foreground">
                  · {bi.ch}
                </span>{/if}
            </div>
            <div class="ui-row max-w-full min-w-0 sm:shrink-0">
              {#if bi.voiced > 0}
                {@render dui.voicedCount(bi.voiced, undefined, "gap-0.5 text-[11px]")}
              {/if}
              {@render countPills(bi.counts)}
              {@render actionLink(bi.href, bi.icon, bi.label)}
            </div>
          </li>
        {/each}
      </ul>
    {/if}
  </div>
{/snippet}
{#snippet leaderboardRow(r: LbRow, rowIdx: number)}
  {const exp = $derived(expandedKey === r.key)}
  {const Caret = $derived(exp ? Ic.ChevronUp : Ic.ChevronDown)}
  {const ck = $derived(bdKey(r.key))}
  {const rawItems = $derived(exp ? (bdCache.get(ck) ?? null) : null)}
  {const tip = $derived(exp ? clT.collapseSpeakerCollections : clT.expandSpeakerCollections)}
  {const el = $derived(isVoice ? "code" : "span")}
  {const elL = $derived(isVoice ? "en" : lang)}
  {const nc = $derived(cn(LB_N, isVoice && "font-mono"))}
  {const cc = $derived(cn("size-3.5 shrink-0", exp ? "text-primary" : "text-muted-foreground"))}
  <div class={cn("flex flex-col", rowIdx >= 16 && "deferred-row")}>
    <div class="ui-stack-sm px-4 py-3 transition-colors hover:bg-surface-subtle/50">
      {#if isVoice}
        <button
          type="button"
          aria-expanded={exp}
          title={tip}
          onclick={() => togBd(r)}
          class="flex w-full min-w-0 flex-col gap-1 text-left focus-visible:rounded-sm focus-visible:outline-offset-2"
        >
          <span class="flex w-full min-w-0 items-center justify-between gap-2">
            <span class="flex min-w-0 flex-1 items-center gap-2">
              {#if r.rank !== null}<span class="ui-meta w-8 shrink-0">#{r.rank}</span>{/if}
              <code lang="en" title={r.title} class={nc}>{r.label}</code>
            </span>
            <span class="flex shrink-0 items-center gap-1.5">
              <span data-tone="primary" class={LB_B}>
                <Ic.Volume2 class="size-3 shrink-0" />{r.badge}
              </span>
              <Caret class={cc} />
            </span>
          </span>
          {#if r.note}<span class={cn(NOTE_C, "pl-10")}>{r.note}</span>{/if}
        </button>
      {:else}
        <div class="flex items-center justify-between gap-3">
          <button type="button" aria-expanded={exp} title={tip} onclick={() => togBd(r)} class={LB}>
            {#if r.rank !== null}<span class="ui-meta w-8 shrink-0">#{r.rank}</span>{/if}
            <svelte:element this={el} lang={elL} title={r.title} class={nc}>
              {r.label}
            </svelte:element>
            <Caret class={cc} />
          </button>
          {#if r.isMeta}
            <sh.TouchHint
              label={cm.metadata}
              title={cm.metadata}
              text={dl.reader.metadataFallbackTooltip}
              tone="warn"
            />
          {:else}
            <div class="flex shrink-0 items-center gap-2">
              {#if r.note}<span class={NOTE_C}>{r.note}</span>{/if}
              {#if (r.voiced ?? 0) > 0}{@render dui.voicedCount(r.voiced!)}{/if}
              <span data-tone="add" class={LB_B}>{r.badge}</span>
            </div>
          {/if}
        </div>
      {/if}
      {#if !r.isMeta}
        <div class="h-1.5 w-full overflow-hidden rounded-full bg-surface-subtle">
          <div class={BAR_T} style:--bar-w={`${r.bt}%`}>
            {#if r.bv > 0}<div class={BAR_V} style:--voiced-w={`${r.bv}%`}></div>{/if}
          </div>
        </div>
      {/if}
      {@render dui.speakerVariants(s.locale, r.ov, r.ti, {
        boxed: true,
        maxItems: MAX_VARIANTS,
        query: effSearch,
        expanded: expVars.has(r.key),
        onToggleExpand: () => togVar(r.key),
      })}
    </div>
    {#if exp}{@render breakdownList(r, ck, rawItems)}{/if}
  </div>
{/snippet}
<div {@attach scopeCleanup} class="flex flex-col gap-5">
  <div class="ui-panel">
    <div class="ui-between gap-2.5">
      <div {@attach sh.tabBarScroll} class="ui-tab-bar relative mb-0 max-w-full border-b-0">
        <sh.SegmentedToggle
          role="tablist"
          idPrefix="dialogue-cl"
          options={viewOptions}
          value={activeView}
          onSelect={(view) => switchView(view)}
          ariaLabel={cm.viewsAria}
          size="md"
          class="w-max"
          buttonClass="shrink-0 gap-1 px-2 text-xs whitespace-nowrap sm:gap-1.5 sm:px-3"
        >
          {#snippet renderLabel(opt)}
            {const Icon = $derived(opt.icon)}
            {#if Icon}<Icon class="hidden size-3.5 shrink-0 sm:inline" />{/if}
            <span>{opt.label}</span>
            {#if opt.badge !== undefined}<span
                class="font-mono text-[10px] tabular-nums opacity-80"
              >
                {opt.badge}
              </span>{/if}
          {/snippet}
        </sh.SegmentedToggle>
      </div>
      {@render sh.localeSwitcher(s.locale, (locale) => nav({ locale }), p.supportedLocales)}
    </div>
    <div
      class="flex flex-col gap-2 border-t border-border-subtle pt-2.5 sm:flex-row sm:flex-wrap sm:items-center"
    >
      <div class="grid grid-cols-1 gap-2 sm:contents">
        {@render sh.selectField(
          sf(clT.allKinds, s.kind, kindOpts, onKindChange, "w-full sm:w-auto"),
        )}
        {#if s.kind === null || s.kind === "quest"}
          {@render sh.selectField(
            sf(clT.allFamilies, s.quest_family, famOpts, onFamChange, "w-full sm:w-auto"),
          )}
          {#if tags.length > 0 || s.quest_tag}
            {@render sh.selectField(
              sf(clT.allTags, s.quest_tag, tagOpts, onTagChange, "w-full max-w-full sm:w-auto"),
            )}
          {/if}
        {/if}
      </div>
      {#if activeView === "collections" && activeTabDataLoaded && secOpts.length > 2}
        <sh.FilterPillBar
          options={secOpts}
          value={effSec}
          ariaLabel={cm.filters}
          onSelect={onSec}
        />
      {/if}
    </div>
  </div>
  <div
    id={`dialogue-cl-panel-${activeView}`}
    role="tabpanel"
    aria-labelledby={`dialogue-cl-tab-${activeView}`}
    class={activeView === "collections" ? "flex flex-col gap-5" : "flex flex-col gap-3"}
  >
    {#if loadErrorView === activeView}
      {@render sh.errorAlert(i18n.fmt(cm.loadError, { target: cm.dialogueChangelog }), {
        onRetry: () => switchView(activeView, true),
      })}
    {:else if loadingView === activeView || !activeTabDataLoaded}
      <div class="flex items-center justify-center gap-2 py-12 text-xs text-muted-foreground">
        <Ic.LoaderCircle class="size-4 animate-spin" />{cm.loading}
      </div>
    {:else if activeView === "collections"}
      {#if totalCount === 0}
        {@render sh.emptyState(emptyO(hasFilters ? clearFilters : undefined))}
      {:else}
        {#if updCount > 0 && (effSec === "all" || effSec === "updated")}
          {@render listSection(updCount, visibleUpd, "updated", syncUpdChunk)}
        {/if}
        {#if newCount > 0 && (effSec === "all" || effSec === "new")}
          <section class="flex flex-col gap-3">
            {@render secHead(
              Ic.Sparkles,
              "text-diff-add-foreground",
              clT.sectionNewBounded,
              newCount,
            )}
            <div {@attach syncChGrpChunk} {@attach syncTagGrpChunk} class="flex flex-col gap-3">
              {#each visibleChGroups as g, idx (g.chapterId)}
                {const [chT, hdr] = $derived(chCard(g))}
                {@render cardBox(g.entries, "chapter_new", chT, hdr, idx >= 16)}
              {/each}
              {#each visibleTagGroups as g, idx (g.tag)}
                {const href = $derived(du.buildDialogueTagUrl(g.tag, s.locale, s.channel))}
                {const hdr = $derived<CardHdr>([Ic.Tag, href, false, gSum(g), undefined, g.tag])}
                {@render cardBox(
                  g.entries,
                  "group_new",
                  du.getQuestTagLabel(g.tag, i18n.t),
                  hdr,
                  idx >= 16,
                )}
              {/each}
              {#if grouped.newStandalone.length > 0}
                {@render cardBox(
                  visibleStandalone,
                  "group_new",
                  clT.standaloneNew,
                  undefined,
                  false,
                  syncStandaloneChunk,
                )}
              {/if}
            </div>
          </section>
        {/if}
        {#if poolsCount > 0 && (effSec === "all" || effSec === "pools")}
          {@render listSection(poolsCount, visiblePools, "pool", syncPoolChunk)}
        {/if}
      {/if}
    {:else}
      {const ph = $derived(
        isVoice ? dl.reader.filterVoiceCuesPlaceholder : dl.reader.filterSpeakersPlaceholder,
      )}
      {const rankSum = $derived(
        i18n.fmt(isVoice ? clT.redactedVoiceRankSummary : clT.speakerRankSummary, {
          shown: n(rows.length),
          total: n(isVoice ? cues.length : speakersList.length),
        }),
      )}
      {const clrLb = $derived(
        search.trim() ? () => setS("", true) : isVoice && hasFilters ? clearFilters : undefined,
      )}
      {#if isVoice}
        <div class={NOTE_BOX}>
          <Ic.Volume2 class="mt-0.5 size-3.5 shrink-0 text-primary" />
          <p>{clT.redactedVoiceNote}</p>
        </div>
      {/if}
      <div class="ui-between">
        <span class="text-xs text-muted-foreground">{rankSum}</span>
        <sh.SearchInput
          bind:value={() => search, (v) => setS(v)}
          onclear={() => setS("", true)}
          placeholder={ph}
          ariaLabel={ph}
          {...S_IN}
        />
      </div>
      {#if rows.length === 0}
        {@render sh.emptyState(emptyO(clrLb))}
      {:else}
        <div {@attach syncLbChunk} class="archival-list">
          {#each visibleRows as row, i (row.key)}{@render leaderboardRow(row, i)}{/each}
        </div>
      {/if}
    {/if}
  </div>
</div>
