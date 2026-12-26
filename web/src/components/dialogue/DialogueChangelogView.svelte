<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import ArrowUpRight from "@lucide/svelte/icons/arrow-up-right";
  import BookOpen from "@lucide/svelte/icons/book-open";
  import ChevronDown from "@lucide/svelte/icons/chevron-down";
  import ChevronUp from "@lucide/svelte/icons/chevron-up";
  import EyeOff from "@lucide/svelte/icons/eye-off";
  import FileDiff from "@lucide/svelte/icons/file-diff";
  import Globe from "@lucide/svelte/icons/globe";
  import Layers from "@lucide/svelte/icons/layers";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import MessagesSquare from "@lucide/svelte/icons/messages-square";
  import Search from "@lucide/svelte/icons/search";
  import Sparkles from "@lucide/svelte/icons/sparkles";
  import Tag from "@lucide/svelte/icons/tag";
  import Users from "@lucide/svelte/icons/users";
  import Volume2 from "@lucide/svelte/icons/volume-2";
  import { onDestroy, type Component } from "svelte";
  import type { Attachment } from "svelte/attachments";

  import {
    buildChapterLabel,
    localeToHtmlLang,
    matchesVoiceCueQuery,
  } from "@/components/dialogue/dialogue-ui.ts";
  import SpeakerVariants from "@/components/dialogue/SpeakerVariants.svelte";
  import VoiceCueChip from "@/components/dialogue/VoiceCueChip.svelte";
  import VoicedCount from "@/components/dialogue/VoicedCount.svelte";
  import {
    AppLink,
    EmptyState,
    ErrorAlert,
    FilterPillBar,
    LocaleSwitcher,
    SearchInput,
    SegmentedToggle,
    SelectField,
    StatusBadge,
    type FilterPillOption,
    type SegmentedOption,
    type SelectOption,
  } from "@/components/shared";
  import { Badge } from "@/components/ui/badge";
  import type {
    ChangelogRedactedVoiceCollection,
    ChangelogRedactedVoiceCollectionsResponse,
    ChangelogRedactedVoiceCue,
    ChangelogSpeakerBreakdown,
    ChangelogSpeakerCollection,
    ChangelogSpeakerCollectionsResponse,
    DialogueChangelogEntry,
    DialogueChangelogQueryState,
    DialogueChangelogResponse,
    QuestTagSummary,
    SpeakerLineCount,
  } from "@/generated/types";
  import {
    computeSpeakerVoicedBarPercents,
    formatVoiceCueLabel,
    groupChangelogEntries,
    matchesSpeakerQuery,
    mergeEntrySpeakerChips,
    resolvePoolSpeakerChangelogFilter,
    voiceCueKey,
  } from "@/lib/dialogue-script.ts";
  import {
    buildDialogueChangelogUrl,
    buildDialogueChapterUrl,
    buildDialogueCollectionUrl,
    buildDialogueSeriesUrl,
    buildDialogueTagUrl,
    getCollectionDisplayTitle,
    getCollectionKindLabel,
    getPoolLabel,
    getQuestFamilyLabel,
    getQuestTagLabel,
    type CollectionKind,
    type DialogueChangelogSubView,
    type QuestFamily,
  } from "@/lib/dialogue-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import {
    buildHelperUrl,
    buildTextSearchUrl,
    createDefaultSearchState,
    type Locale,
  } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    shortSha: string;
    supportedLocales: readonly Locale[];
    state: DialogueChangelogQueryState;
    changelog: DialogueChangelogResponse;
    addedSpeakers: readonly ChangelogSpeakerBreakdown[];
    redactedVoiceCues?: readonly ChangelogRedactedVoiceCue[];
    hasRedactedVoiceCues?: boolean;
    questTags?: readonly QuestTagSummary[];
  }

  type IconComp = Component<{ class?: string; "aria-hidden"?: "true" | boolean }>;
  type SectionFilter = "all" | "updated" | "new" | "pools";

  interface NewGroup {
    readonly key: string;
    readonly title: string;
    readonly entries: readonly DialogueChangelogEntry[];
    readonly rowVariant: "chapter_new" | "group_new";
    readonly icon?: IconComp;
    readonly family?: QuestFamily | null;
    readonly href?: string;
    readonly titleIsData?: boolean;
    readonly code?: string;
    readonly summary?: string;
  }

  const COLLECTION_KINDS: readonly CollectionKind[] = [
    "quest",
    "anecdote",
    "activity_talk",
    "homeworld",
    "gcg",
    "role_combat",
    "npc",
    "talk_type",
    "global_dialog",
    "reminder",
  ];
  const QUEST_FAMILIES: readonly QuestFamily[] = ["AQ", "LQ", "EQ", "WQ", "IQ"];
  const MAX_ENTRY_CHIPS = 8;

  class BreakdownCache<T> {
    cache = $state<Record<string, readonly T[]>>({});
    loadingKey = $state<string | null>(null);
    errorKey = $state<string | null>(null);
    private ac: AbortController | null = null;
    private seq = 0;

    abort = (): void => {
      this.seq += 1;
      this.ac?.abort();
      this.ac = null;
      this.loadingKey = null;
    };

    async load(
      key: string,
      fetcher: (signal: AbortSignal) => Promise<readonly T[]>,
    ): Promise<void> {
      if (this.loadingKey === key) return;
      const reqSeq = ++this.seq;
      this.ac?.abort();
      const ac = new AbortController();
      this.ac = ac;
      this.loadingKey = key;
      if (this.errorKey === key) this.errorKey = null;
      try {
        const items = await fetcher(ac.signal);
        if (reqSeq !== this.seq || ac.signal.aborted) return;
        this.cache = { ...this.cache, [key]: items };
        if (this.errorKey === key) this.errorKey = null;
      } catch {
        if (reqSeq === this.seq && !ac.signal.aborted) this.errorKey = key;
      } finally {
        if (reqSeq === this.seq) {
          this.ac = null;
          if (this.loadingKey === key) this.loadingKey = null;
        }
      }
    }
  }

  let {
    shortSha,
    supportedLocales,
    state: clState,
    changelog,
    addedSpeakers,
    redactedVoiceCues = [],
    hasRedactedVoiceCues = false,
    questTags = [],
  }: Props = $props();

  const clT = $derived(i18n.t.changelog.dialogue);
  const chLocKey = $derived(`${clState.channel}:${clState.locale}`);
  const filterScopeKey = $derived(
    `${chLocKey}:${clState.kind ?? ""}:${clState.quest_family ?? ""}:${clState.quest_tag ?? ""}`,
  );

  let speakerSearch = $derived.by(() => (void chLocKey, ""));
  let voiceCueSearch = $derived.by(() => (void chLocKey, ""));
  let sectionFilter = $derived.by<SectionFilter>(
    () => (void filterScopeKey, void clState.view, "all"),
  );
  let expandedEntrySpeakers = $state<Record<string, boolean>>({});
  let expandedKey = $derived.by<string | null>(
    () => (void filterScopeKey, void clState.view, null),
  );

  const speakerCache = new BreakdownCache<ChangelogSpeakerCollection>();
  const voiceCache = new BreakdownCache<ChangelogRedactedVoiceCollection>();
  const abortAll = (): void => {
    speakerCache.abort();
    voiceCache.abort();
  };
  onDestroy(abortAll);
  const breakdownScopeCleanup: Attachment = () => (void filterScopeKey, abortAll);

  const dataLang = $derived(localeToHtmlLang(clState.locale));
  const isVoiceView = $derived(clState.view === "redacted_voice");
  const activeSearch = $derived(isVoiceView ? voiceCueSearch : speakerSearch);
  const optWithDetail = (label: string, detail: string): string =>
    i18n.lang === "zh-Hans" ? `${label}（${detail}）` : `${label} (${detail})`;

  const grouped = $derived(groupChangelogEntries(changelog.entries ?? []));
  const totalCount = $derived(changelog.entries?.length ?? 0);
  const updatedCount = $derived(grouped.updatedBounded.length);
  const newCount = $derived(
    grouped.newChapterGroups.reduce((a, g) => a + g.entries.length, 0) +
      grouped.newTagGroups.reduce((a, g) => a + g.entries.length, 0) +
      grouped.newStandalone.length,
  );
  const poolsCount = $derived(grouped.unboundedPools.length);
  const effectiveSectionFilter = $derived<SectionFilter>(
    (sectionFilter === "updated" && updatedCount === 0) ||
      (sectionFilter === "new" && newCount === 0) ||
      (sectionFilter === "pools" && poolsCount === 0)
      ? "all"
      : sectionFilter,
  );
  const hasActiveFilters = $derived(
    clState.kind !== null || clState.quest_family !== null || clState.quest_tag !== null,
  );

  const navigateChangelog = (overrides: Partial<DialogueChangelogQueryState>): void =>
    router.get(buildDialogueChangelogUrl({ ...clState, ...overrides }));
  const clearFilters = (): void =>
    navigateChangelog({ kind: null, quest_family: null, quest_tag: null });

  async function fetchBreakdownItems<T>(
    path: string,
    extra: Record<string, string | null | undefined>,
    signal: AbortSignal,
  ): Promise<readonly T[]> {
    const url = buildHelperUrl(
      path,
      {
        ...extra,
        channel: clState.channel,
        locale: clState.locale,
        kind: clState.kind,
        family: clState.quest_family,
        tag: clState.quest_tag,
      },
      shortSha,
    );
    const res = await fetch(url, { signal, headers: { Accept: "application/json" } });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return ((await res.json()) as { items: readonly T[] }).items;
  }

  const loadSpeaker = (name: string) =>
    speakerCache.load(`${filterScopeKey}:${name}`, (signal) =>
      fetchBreakdownItems<ChangelogSpeakerCollectionsResponse["items"][number]>(
        "/_internal/dialogue/changelog-speaker-collections",
        { speaker: name },
        signal,
      ),
    );

  const loadVoiceCue = (cue: ChangelogRedactedVoiceCue) =>
    voiceCache.load(`${filterScopeKey}:${voiceCueKey(cue)}`, (signal) =>
      fetchBreakdownItems<ChangelogRedactedVoiceCollectionsResponse["items"][number]>(
        "/_internal/dialogue/changelog-redacted-voice-collections",
        { voice_dir: cue.voice_dir, voice_token: cue.voice_token },
        signal,
      ),
    );

  async function toggleRow<T>(
    id: string,
    store: BreakdownCache<T>,
    loadFn: () => Promise<void>,
  ): Promise<void> {
    if (expandedKey === id) {
      expandedKey = null;
      return;
    }
    expandedKey = id;
    const ck = `${filterScopeKey}:${id}`;
    if (Object.hasOwn(store.cache, ck)) {
      if (store.errorKey === ck) store.errorKey = null;
    } else {
      await loadFn();
    }
  }

  function speakerTargetUrl(
    collectionId: string,
    isBounded: boolean,
    isNewCollection: boolean,
    speakerName: string,
    addedCount: number,
    modifiedCount: number,
  ): string {
    const hasReadable = addedCount > 0 || modifiedCount > 0;
    if (isBounded) {
      return buildDialogueCollectionUrl(collectionId, {
        channel: clState.channel,
        locale: clState.locale,
        changes: !isNewCollection && hasReadable,
        speaker: hasReadable ? speakerName : null,
      });
    }
    return hasReadable
      ? buildTextSearchUrl(
          createDefaultSearchState({
            channel: clState.channel,
            locale: clState.locale,
            collection_id: collectionId,
            speaker_name: speakerName,
            changelog: resolvePoolSpeakerChangelogFilter(addedCount, modifiedCount),
          }),
          { changelogMode: true },
        )
      : buildDialogueCollectionUrl(collectionId, {
          channel: clState.channel,
          locale: clState.locale,
        });
  }

  const mapBreakdownBase = (
    item: Pick<
      ChangelogSpeakerCollection,
      | "collection_id"
      | "quest_family"
      | "kind"
      | "is_bounded"
      | "title"
      | "chapter_num"
      | "chapter_title"
    >,
  ) => ({
    id: item.collection_id,
    questFamily: item.quest_family,
    kind: item.kind,
    title: !item.is_bounded
      ? getPoolLabel(item.collection_id, i18n.t)
      : item.title ||
        i18n.fmt(i18n.t.dialogue.browse.untitledCollection, { id: item.collection_id }),
    titleIsData: Boolean(item.is_bounded && item.title?.trim()),
    chapterText: item.chapter_title
      ? buildChapterLabel(item.chapter_num, item.chapter_title)
      : null,
  });

  function formatGroupSummary(
    quests: number,
    added: number,
    redacted: number,
    defaultTpl: string,
  ): string {
    const q = i18n.num(quests);
    if (added > 0 && redacted > 0) {
      return i18n.fmt(clT.chapterQuestsWithRedacted, {
        quests: q,
        added: i18n.num(added),
        redacted: i18n.num(redacted),
      });
    }
    if (added === 0 && redacted > 0) {
      return i18n.fmt(clT.chapterQuestsRedactedOnly, { quests: q, redacted: i18n.num(redacted) });
    }
    return i18n.fmt(defaultTpl, { quests: q, added: i18n.num(added) });
  }

  const leaderboardRows = $derived.by(() => {
    if (isVoiceView) {
      const maxLines = Math.max(1, ...redactedVoiceCues.map((c) => c.voiced_line_count));
      return redactedVoiceCues
        .map((cue, idx) => ({
          cue,
          key: voiceCueKey(cue),
          label: formatVoiceCueLabel(cue),
          rank: idx + 1,
        }))
        .filter((e) => matchesVoiceCueQuery(e.cue, voiceCueSearch))
        .map(({ cue, key, label, rank }) => {
          const ck = `${filterScopeKey}:${key}`;
          const rawItems = voiceCache.cache[ck] ?? null;
          return {
            key,
            rank: rank as number | null,
            label,
            mono: true,
            labelTitle: cue.sample_file as string | undefined,
            isMetadataOnly: false,
            countNote: i18n.count(clT.redactedVoiceCollectionsCount, cue.collection_count) as
              | string
              | undefined,
            voicedCount: 0,
            badgeTone: "primary" as "primary" | "add",
            badgeText: i18n.num(cue.voiced_line_count),
            badgeWithVolume: true,
            barTotalPct: Math.max(
              2,
              Math.min(100, Math.round((cue.voiced_line_count / maxLines) * 100)),
            ),
            barVoicedPct: 100,
            overrides: [] as readonly SpeakerLineCount[],
            titles: [] as readonly SpeakerLineCount[],
            retry: () => void loadVoiceCue(cue),
            toggle: () => void toggleRow(key, voiceCache, () => loadVoiceCue(cue)),
            loading: voiceCache.loadingKey === ck,
            error: voiceCache.errorKey === ck,
            items:
              rawItems?.map((item) => ({
                ...mapBreakdownBase(item),
                href: buildDialogueCollectionUrl(item.collection_id, {
                  channel: clState.channel,
                  locale: clState.locale,
                  cue: item.is_bounded ? label : null,
                  view: item.is_bounded ? undefined : "redacted",
                }),
                voicedBadge: 0,
                added: 0,
                mod: 0,
                redacted: item.redacted_line_count ?? 0,
                redactedVoiced: item.voiced_line_count ?? 0,
                actionIcon: (item.is_bounded ? BookOpen : Globe) as IconComp,
                actionLabel: item.is_bounded ? clT.openCueInCollection : clT.openPool,
              })) ?? null,
          };
        });
    }

    let rankCounter = 0;
    const ranked = addedSpeakers.map((sp) => {
      const isMetadataOnly = Boolean(sp.is_metadata_fallback) || sp.new_line_count === 0;
      return { sp, rank: isMetadataOnly ? null : ++rankCounter, isMetadataOnly };
    });
    const maxLines = Math.max(
      1,
      ...ranked.map((e) => (e.isMetadataOnly ? 0 : e.sp.new_line_count)),
    );
    return ranked
      .filter((e) => matchesSpeakerQuery(e.sp, speakerSearch))
      .map(({ sp, rank, isMetadataOnly }) => {
        const ck = `${filterScopeKey}:${sp.name}`;
        const rawItems = speakerCache.cache[ck] ?? null;
        const voicedNew = sp.new_voiced_line_count ?? 0;
        const bar = computeSpeakerVoicedBarPercents(sp.new_line_count, voicedNew, maxLines);
        return {
          key: sp.name,
          rank,
          label: sp.name,
          mono: false,
          labelTitle: undefined as string | undefined,
          isMetadataOnly,
          countNote: undefined as string | undefined,
          voicedCount: voicedNew,
          badgeTone: "add" as "primary" | "add",
          badgeText: `+${i18n.num(sp.new_line_count)}`,
          badgeWithVolume: false,
          barTotalPct: bar.totalPct,
          barVoicedPct: bar.voicedOfBarPct,
          overrides: sp.override_variants ?? [],
          titles: sp.title_variants ?? [],
          retry: () => void loadSpeaker(sp.name),
          toggle: () => void toggleRow(sp.name, speakerCache, () => loadSpeaker(sp.name)),
          loading: speakerCache.loadingKey === ck,
          error: speakerCache.errorKey === ck,
          items:
            rawItems?.map((item) => {
              const added = item.new_line_count ?? 0;
              const mod = item.modified_line_count ?? 0;
              const readable = added > 0 || mod > 0;
              return {
                ...mapBreakdownBase(item),
                href: speakerTargetUrl(
                  item.collection_id,
                  item.is_bounded,
                  Boolean(item.is_new_collection),
                  sp.name,
                  added,
                  mod,
                ),
                voicedBadge: item.new_voiced_line_count ?? 0,
                added,
                mod,
                redacted: item.redacted_line_count ?? 0,
                redactedVoiced: 0,
                actionIcon: (item.is_bounded ? BookOpen : readable ? Search : Globe) as IconComp,
                actionLabel: item.is_bounded
                  ? readable
                    ? item.is_new_collection
                      ? clT.openSpeakerInCollection
                      : clT.openSpeakerChangesInCollection
                    : clT.openReader
                  : readable
                    ? clT.openSpeakerInTextChangelog
                    : clT.openPool,
              };
            }) ?? null,
        };
      });
  });

  const viewOptions = $derived.by<readonly SegmentedOption<DialogueChangelogSubView>[]>(() => {
    const opts: SegmentedOption<DialogueChangelogSubView>[] = [
      {
        value: "collections",
        label: clT.viewCollections,
        icon: MessagesSquare,
        badge: i18n.num(totalCount),
      },
      {
        value: "speakers",
        label: clT.viewSpeakers,
        icon: Users,
        badge: i18n.num(addedSpeakers.length),
      },
    ];
    if (hasRedactedVoiceCues) {
      opts.push({
        value: "redacted_voice",
        label: clT.viewRedactedVoice,
        icon: Volume2,
        badge: i18n.num(redactedVoiceCues.length),
      });
    }
    return opts;
  });

  const kindOptions = $derived<readonly SelectOption[]>([
    { value: "", label: clT.allKinds },
    ...COLLECTION_KINDS.map((k) => ({
      value: k,
      label: optWithDetail(getCollectionKindLabel(k, i18n.t), k),
    })),
  ]);
  const familyOptions = $derived<readonly SelectOption[]>([
    { value: "", label: clT.allFamilies },
    ...QUEST_FAMILIES.map((f) => ({
      value: f,
      label: optWithDetail(getQuestFamilyLabel(f, i18n.t), f),
    })),
  ]);
  const tagOptions = $derived.by<readonly SelectOption[]>(() => {
    const opts: SelectOption[] = [{ value: "", label: clT.allTags }];
    if (clState.quest_tag && !questTags.some((item) => item.tag === clState.quest_tag)) {
      opts.push({
        value: clState.quest_tag,
        label: optWithDetail(getQuestTagLabel(clState.quest_tag, i18n.t), i18n.num(0)),
      });
    }
    for (const item of questTags) {
      opts.push({
        value: item.tag,
        label: optWithDetail(getQuestTagLabel(item.tag, i18n.t), i18n.num(item.quest_count)),
      });
    }
    return opts;
  });
  const sectionFilterOptions = $derived.by<readonly FilterPillOption<SectionFilter>[]>(() => {
    const opts: FilterPillOption<SectionFilter>[] = [
      { value: "all", label: i18n.count(clT.sectionFilterAll, totalCount) },
    ];
    if (updatedCount > 0) {
      opts.push({
        value: "updated",
        label: i18n.count(clT.sectionFilterUpdated, updatedCount),
        tone: "mod",
      });
    }
    if (newCount > 0) {
      opts.push({ value: "new", label: i18n.count(clT.sectionFilterNew, newCount), tone: "add" });
    }
    if (poolsCount > 0) {
      opts.push({ value: "pools", label: i18n.count(clT.sectionFilterPools, poolsCount) });
    }
    return opts;
  });

  const newGroups = $derived.by<readonly NewGroup[]>(() => {
    const out: NewGroup[] = [
      ...grouped.newChapterGroups.map((g): NewGroup => ({
        key: `ch:${g.chapterId}`,
        icon: BookOpen,
        family: g.questFamily,
        href: buildDialogueChapterUrl(g.chapterId, clState.locale, clState.channel),
        title:
          buildChapterLabel(g.chapterNum, g.chapterTitle) ||
          i18n.fmt(i18n.t.dialogue.browse.untitledChapter, { id: g.chapterId }),
        titleIsData: Boolean(g.chapterNum || g.chapterTitle),
        summary: formatGroupSummary(
          g.entries.length,
          g.totalNewLines,
          g.totalRedactedLines,
          clT.chapterQuestsSummary,
        ),
        entries: g.entries,
        rowVariant: "chapter_new",
      })),
      ...grouped.newTagGroups.map((g): NewGroup => ({
        key: `tag:${g.tag}`,
        icon: Tag,
        href: buildDialogueTagUrl(g.tag, clState.locale, clState.channel),
        title: getQuestTagLabel(g.tag, i18n.t),
        code: g.tag,
        summary: formatGroupSummary(
          g.entries.length,
          g.totalNewLines,
          g.totalRedactedLines,
          clT.tagQuestsSummary,
        ),
        entries: g.entries,
        rowVariant: "group_new",
      })),
    ];
    if (grouped.newStandalone.length > 0) {
      out.push({
        key: "standalone",
        title: clT.standaloneNew,
        entries: grouped.newStandalone,
        rowVariant: "group_new",
      });
    }
    return out;
  });
</script>

{#snippet seriesPill(seriesId: number | null | undefined, count: number | null | undefined)}
  {#if seriesId != null && (count ?? 0) >= 2}
    <AppLink
      href={buildDialogueSeriesUrl(seriesId, clState.locale, clState.channel)}
      class="archival-pill font-mono"
    >
      <Layers class="size-3 shrink-0" aria-hidden="true" />
      <span lang="en">series:{seriesId}</span>
    </AppLink>
  {/if}
{/snippet}

{#snippet tagPill(tag: string | null | undefined)}
  {#if tag}
    <AppLink href={buildDialogueTagUrl(tag, clState.locale, clState.channel)} class="archival-pill">
      <Tag class="size-3" aria-hidden="true" />
      <span>{getQuestTagLabel(tag, i18n.t)}</span>
    </AppLink>
  {/if}
{/snippet}

{#snippet collBadge(questFamily: QuestFamily | null | undefined, kind: CollectionKind)}
  {#if questFamily}
    <Badge variant="secondary" class="font-mono" lang="en">{questFamily}</Badge>
  {:else}
    <Badge variant="secondary">{getCollectionKindLabel(kind, i18n.t)}</Badge>
  {/if}
{/snippet}

{#snippet countPills(added: number, mod: number, redacted = 0, voiced = 0)}
  <div class="flex flex-wrap items-center gap-1.5 text-[11px]">
    {#if added > 0}
      <StatusBadge tone="add">{i18n.count(clT.addedLinesShort, added)}</StatusBadge>
    {/if}
    {#if mod > 0}
      <StatusBadge tone="mod">{i18n.count(clT.modifiedLinesShort, mod)}</StatusBadge>
    {/if}
    {#if redacted > 0}
      <StatusBadge tone="warn">
        <EyeOff class="size-3 shrink-0" aria-hidden="true" />
        <span>{i18n.count(clT.redactedLinesShort, redacted)}</span>
      </StatusBadge>
    {/if}
    {#if voiced > 0}
      <StatusBadge tone="primary">
        <Volume2 class="size-3 shrink-0" aria-hidden="true" />
        <span>{i18n.count(clT.redactedVoicedShort, voiced)}</span>
      </StatusBadge>
    {/if}
  </div>
{/snippet}

{#snippet actionLink(href: string, Icon: IconComp, label: string, primary = false, title?: string)}
  <AppLink
    {href}
    {title}
    class={primary
      ? "inline-flex h-7 shrink-0 items-center gap-1 rounded-md bg-primary px-2.5 text-xs font-medium whitespace-nowrap text-primary-foreground transition-colors hover:bg-primary/90"
      : "archival-action"}
  >
    <Icon class="size-3.5 shrink-0" aria-hidden="true" />
    <span>{label}</span>
  </AppLink>
{/snippet}

{#snippet sectionHeading(Icon: IconComp, iconClass: string, title: string, count: number)}
  <div class="flex items-center gap-2">
    <Icon class={cn("size-4", iconClass)} aria-hidden="true" />
    <h2 class="text-base font-semibold tracking-tight">{title}</h2>
    <Badge variant="secondary" class="font-mono">{i18n.num(count)}</Badge>
  </div>
{/snippet}

{#snippet topSpeakers(entry: DialogueChangelogEntry)}
  {const voiceCues = $derived(entry.redacted_voice_cues ?? [])}
  {const showCues = $derived(
    entry.new_line_count === 0 && entry.modified_line_count === 0 && voiceCues.length > 0,
  )}
  {const expandKey = $derived(`${filterScopeKey}:${entry.collection.collection_id}`)}
  {const isExpanded = $derived(Boolean(expandedEntrySpeakers[expandKey]))}
  {const allChips = $derived(showCues ? [] : mergeEntrySpeakerChips(entry))}
  {const total = $derived(showCues ? voiceCues.length : allChips.length)}
  {#if total > 0}
    {const hidden = $derived(Math.max(0, total - MAX_ENTRY_CHIPS))}
    <div
      lang={showCues ? undefined : dataLang}
      class="flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground"
    >
      {#if showCues}
        {#each isExpanded ? voiceCues : voiceCues.slice(0, MAX_ENTRY_CHIPS) as cue (voiceCueKey(cue))}
          {const label = $derived(formatVoiceCueLabel(cue))}
          <VoiceCueChip
            href={buildDialogueCollectionUrl(entry.collection.collection_id, {
              channel: clState.channel,
              locale: clState.locale,
              cue: entry.is_bounded ? label : null,
              view: entry.is_bounded ? undefined : "redacted",
            })}
            {label}
            count={cue.voiced_line_count}
            title={cue.sample_file}
          />
        {/each}
      {:else}
        {#each isExpanded ? allChips : allChips.slice(0, MAX_ENTRY_CHIPS) as chip (chip.name)}
          {#if chip.isMetadataFallback || (chip.addedCount === 0 && chip.modifiedCount === 0)}
            <span
              title={clT.metadataOnlyTooltip}
              class="rounded border border-warning-border/60 bg-warning/35 px-1.5 py-px text-foreground/90"
            >
              {chip.name}
            </span>
          {:else}
            <AppLink
              href={speakerTargetUrl(
                entry.collection.collection_id,
                entry.is_bounded,
                entry.is_new_collection,
                chip.name,
                chip.addedCount,
                chip.modifiedCount,
              )}
              title={entry.is_bounded
                ? entry.is_new_collection
                  ? clT.openSpeakerInCollection
                  : clT.openSpeakerChangesInCollection
                : clT.openSpeakerInTextChangelog}
              class="group inline-flex items-center gap-1 rounded border border-border-subtle bg-surface-subtle px-1.5 py-px text-foreground/90 transition-colors hover:border-primary/50 hover:bg-primary/10 hover:text-primary"
            >
              <span>{chip.name}</span>
              {#if chip.addedCount > 0}
                <span class="font-mono text-diff-add-foreground tabular-nums">
                  +{i18n.num(chip.addedCount)}
                </span>
              {/if}
              {#if chip.modifiedCount > 0}
                <span class="font-mono text-diff-mod-foreground tabular-nums">
                  ~{i18n.num(chip.modifiedCount)}
                </span>
              {/if}
              {#if !entry.is_bounded}
                <ArrowUpRight
                  class="size-2.5 shrink-0 text-muted-foreground opacity-70 transition-colors group-hover:text-primary group-hover:opacity-100"
                  aria-hidden="true"
                />
              {/if}
            </AppLink>
          {/if}
        {/each}
      {/if}
      {#if hidden > 0}
        <button
          type="button"
          aria-expanded={isExpanded}
          onclick={() => {
            expandedEntrySpeakers = { ...expandedEntrySpeakers, [expandKey]: !isExpanded };
          }}
          class="inline-flex items-center rounded-full border border-border-subtle bg-card px-2 py-px text-[11px] font-medium text-primary transition-colors hover:bg-accent hover:text-accent-foreground"
        >
          {isExpanded
            ? clT.lessSpeakers
            : i18n.count(showCues ? clT.moreVoiceCues : clT.moreSpeakers, hidden)}
        </button>
      {/if}
    </div>
  {/if}
{/snippet}

{#snippet collectionRow(
  entry: DialogueChangelogEntry,
  variant: "updated" | "chapter_new" | "group_new" | "pool",
)}
  {const coll = $derived(entry.collection)}
  {const hasDiff = $derived(entry.new_line_count > 0 || entry.modified_line_count > 0)}
  {const baseHref = $derived(
    buildDialogueCollectionUrl(coll.collection_id, {
      channel: clState.channel,
      locale: clState.locale,
    }),
  )}
  {const diffHref = $derived(
    buildDialogueCollectionUrl(coll.collection_id, {
      channel: clState.channel,
      locale: clState.locale,
      changes: true,
    }),
  )}
  {const bold = $derived(variant === "updated" || variant === "pool")}
  <div
    class={cn(
      "flex flex-col px-4 sm:flex-row sm:items-center sm:justify-between",
      bold ? "gap-2.5 py-3.5" : "gap-2 py-3",
    )}
  >
    <div class="flex min-w-0 flex-col gap-1">
      <div class="flex flex-wrap items-center gap-1.5">
        {#if variant === "updated" || variant === "group_new"}
          {@render collBadge(coll.quest_family, coll.kind)}
        {/if}
        <AppLink
          href={bold && hasDiff ? diffHref : baseHref}
          class={cn(
            "text-sm text-foreground hover:text-primary hover:underline focus-visible:rounded-sm",
            bold ? "font-semibold" : "font-medium",
          )}
        >
          {#if variant === "pool"}
            {getPoolLabel(coll.collection_id, i18n.t)}
          {:else}
            <span lang={coll.title?.trim() ? dataLang : undefined}>
              {getCollectionDisplayTitle(coll, i18n.t)}
            </span>
          {/if}
        </AppLink>
        <code
          lang="en"
          class={variant === "pool"
            ? "archival-code"
            : "font-mono text-[11px] text-muted-foreground"}
        >
          {coll.collection_id}
        </code>
        {#if variant === "chapter_new" || variant === "group_new"}
          {@render seriesPill(coll.series, coll.series_quest_count)}
        {/if}
        {#if variant === "chapter_new"}
          {@render tagPill(coll.quest_tag)}
        {/if}
      </div>

      {#if variant === "updated" && (coll.chapter_id != null || coll.quest_tag || (coll.series != null && (coll.series_quest_count ?? 0) >= 2))}
        <div class="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
          {#if coll.chapter_id != null}
            <AppLink
              href={buildDialogueChapterUrl(coll.chapter_id, clState.locale, clState.channel)}
              class="w-fit hover:text-primary hover:underline focus-visible:rounded-sm"
            >
              <span lang={dataLang}>{buildChapterLabel(coll.chapter_num, coll.chapter_title)}</span>
            </AppLink>
          {/if}
          {@render seriesPill(coll.series, coll.series_quest_count)}
          {@render tagPill(coll.quest_tag)}
        </div>
      {/if}
      {@render topSpeakers(entry)}
    </div>

    <div class="flex shrink-0 flex-wrap items-center gap-2">
      {@render countPills(
        entry.new_line_count,
        entry.modified_line_count,
        entry.redacted_line_count ?? 0,
        entry.redacted_voiced_line_count ?? 0,
      )}
      {#if (variant === "pool" || variant === "updated") && hasDiff}
        {@render actionLink(
          diffHref,
          FileDiff,
          clT.openInContextDiffShort,
          true,
          clT.openInContextDiff,
        )}
      {/if}
      {#if variant === "pool"}
        {@render actionLink(baseHref, Globe, clT.openPool)}
      {:else if !(variant === "updated" && hasDiff)}
        {@render actionLink(baseHref, BookOpen, clT.openReader)}
      {/if}
    </div>
  </div>
{/snippet}

<div {@attach breakdownScopeCleanup} class="flex flex-col gap-5">
  <div class="flex flex-col gap-3 rounded-xl border border-border bg-card p-3.5">
    <div class="flex flex-wrap items-center justify-between gap-2.5">
      <SegmentedToggle
        role="tablist"
        idPrefix="dialogue-cl"
        options={viewOptions}
        value={clState.view}
        onSelect={(view) => navigateChangelog({ view })}
        ariaLabel={clT.viewsAriaLabel}
        size="md"
        class="max-w-full overflow-x-auto"
        buttonClass="shrink-0 whitespace-nowrap sm:px-3"
      />
      <LocaleSwitcher
        locales={supportedLocales}
        value={clState.locale}
        onSelect={(loc) => navigateChangelog({ locale: loc })}
      />
    </div>

    <div class="flex flex-wrap items-center gap-2 border-t border-border-subtle pt-2.5">
      <SelectField
        ariaLabel={clT.allKinds}
        value={clState.kind ?? ""}
        options={kindOptions}
        onchange={(raw) => {
          const val = (raw || null) as CollectionKind | null;
          navigateChangelog({
            kind: val,
            quest_family: val !== null && val !== "quest" ? null : clState.quest_family,
            quest_tag: val !== null && val !== "quest" ? null : clState.quest_tag,
          });
        }}
      />
      {#if clState.kind === null || clState.kind === "quest"}
        <SelectField
          ariaLabel={clT.allFamilies}
          value={clState.quest_family ?? ""}
          options={familyOptions}
          onchange={(raw) =>
            navigateChangelog({ quest_family: (raw || null) as QuestFamily | null })}
        />
        {#if questTags.length > 0 || Boolean(clState.quest_tag)}
          <SelectField
            ariaLabel={clT.allTags}
            value={clState.quest_tag ?? ""}
            options={tagOptions}
            class="max-w-full"
            onchange={(raw) => navigateChangelog({ quest_tag: raw || null })}
          />
        {/if}
      {/if}
      {#if clState.view === "collections" && sectionFilterOptions.length > 2}
        <FilterPillBar
          options={sectionFilterOptions}
          value={effectiveSectionFilter}
          ariaLabel={clT.sectionFilterAriaLabel}
          onSelect={(next) => {
            sectionFilter = next;
          }}
        />
      {/if}
    </div>
  </div>

  {#if clState.view === "collections"}
    <div
      id="dialogue-cl-panel-collections"
      role="tabpanel"
      aria-labelledby="dialogue-cl-tab-collections"
      class="flex flex-col gap-5"
    >
      {#if totalCount === 0}
        <EmptyState
          message={clT.emptyCollections}
          actionLabel={hasActiveFilters ? i18n.t.dialogue.browse.clearFilters : undefined}
          onAction={hasActiveFilters ? clearFilters : undefined}
        />
      {:else}
        {#if updatedCount > 0 && (effectiveSectionFilter === "all" || effectiveSectionFilter === "updated")}
          <section class="flex flex-col gap-3">
            {@render sectionHeading(
              FileDiff,
              "text-diff-mod-foreground",
              clT.sectionUpdatedBounded,
              updatedCount,
            )}
            <div class="archival-list">
              {#each grouped.updatedBounded as entry (entry.collection.collection_id)}
                {@render collectionRow(entry, "updated")}
              {/each}
            </div>
          </section>
        {/if}

        {#if newCount > 0 && (effectiveSectionFilter === "all" || effectiveSectionFilter === "new")}
          <section class="flex flex-col gap-3">
            {@render sectionHeading(
              Sparkles,
              "text-diff-add-foreground",
              clT.sectionNewBounded,
              newCount,
            )}
            <div class="flex flex-col gap-3">
              {#each newGroups as g (g.key)}
                {const Icon = $derived(g.icon)}
                <div class="archival-card">
                  <div
                    class={cn(
                      "border-b border-border-subtle bg-surface-subtle/70 px-4",
                      g.href
                        ? "flex flex-wrap items-center justify-between gap-2 py-2.5"
                        : "py-2 text-xs font-semibold text-muted-foreground",
                    )}
                  >
                    {#if g.href}
                      <div class="flex flex-wrap items-center gap-2">
                        {#if Icon}<Icon class="size-4 text-primary" aria-hidden="true" />{/if}
                        {#if g.family}
                          <Badge variant="secondary" class="font-mono" lang="en">{g.family}</Badge>
                        {/if}
                        <AppLink
                          href={g.href}
                          class="text-sm font-semibold text-foreground hover:text-primary hover:underline focus-visible:rounded-sm"
                        >
                          <span lang={g.titleIsData ? dataLang : undefined}>{g.title}</span>
                        </AppLink>
                        {#if g.code}
                          <code lang="en" class="font-mono text-[11px] text-muted-foreground">
                            {g.code}
                          </code>
                        {/if}
                      </div>
                      {#if g.summary}
                        <span class="text-xs text-muted-foreground">{g.summary}</span>
                      {/if}
                    {:else}
                      {g.title}
                    {/if}
                  </div>
                  <div class="flex flex-col divide-y divide-border-subtle">
                    {#each g.entries as entry (entry.collection.collection_id)}
                      {@render collectionRow(entry, g.rowVariant)}
                    {/each}
                  </div>
                </div>
              {/each}
            </div>
          </section>
        {/if}

        {#if poolsCount > 0 && (effectiveSectionFilter === "all" || effectiveSectionFilter === "pools")}
          <section class="flex flex-col gap-3">
            {@render sectionHeading(Globe, "text-primary", clT.sectionUnboundedPools, poolsCount)}
            <div class="archival-list">
              {#each grouped.unboundedPools as entry (entry.collection.collection_id)}
                {@render collectionRow(entry, "pool")}
              {/each}
            </div>
          </section>
        {/if}
      {/if}
    </div>
  {:else}
    {const searchPlaceholder = $derived(
      isVoiceView ? clT.redactedVoiceFilterPlaceholder : clT.speakerFilterPlaceholder,
    )}
    <div
      id={`dialogue-cl-panel-${clState.view}`}
      role="tabpanel"
      aria-labelledby={`dialogue-cl-tab-${clState.view}`}
      class="flex flex-col gap-3"
    >
      {#if isVoiceView}
        <div
          class="flex items-start gap-2 rounded-lg border border-border-subtle bg-surface-subtle/60 px-3 py-2 text-xs text-muted-foreground"
        >
          <Volume2 class="mt-0.5 size-3.5 shrink-0 text-primary" aria-hidden="true" />
          <p>{clT.redactedVoiceNote}</p>
        </div>
      {/if}

      <div class="flex flex-wrap items-center justify-between gap-2">
        <span class="text-xs text-muted-foreground">
          {i18n.fmt(isVoiceView ? clT.redactedVoiceRankSummary : clT.speakerRankSummary, {
            shown: i18n.num(leaderboardRows.length),
            total: i18n.num(isVoiceView ? redactedVoiceCues.length : addedSpeakers.length),
          })}
        </span>
        <SearchInput
          bind:value={
            () => activeSearch,
            (v) => {
              if (isVoiceView) voiceCueSearch = v;
              else speakerSearch = v;
            }
          }
          placeholder={searchPlaceholder}
          ariaLabel={searchPlaceholder}
          surface="card"
          class="w-full sm:w-80"
        />
      </div>

      {#if leaderboardRows.length === 0}
        {const hasSearch = $derived(activeSearch.trim().length > 0)}
        <EmptyState
          message={isVoiceView ? clT.emptyRedactedVoice : clT.emptySpeakers}
          actionLabel={hasSearch || (isVoiceView && hasActiveFilters)
            ? i18n.t.dialogue.browse.clearFilters
            : undefined}
          onAction={hasSearch
            ? () => {
                if (isVoiceView) voiceCueSearch = "";
                else speakerSearch = "";
              }
            : isVoiceView && hasActiveFilters
              ? clearFilters
              : undefined}
        />
      {:else}
        <div class="archival-list">
          {#each leaderboardRows as row, rowIdx (row.key)}
            {const isExp = $derived(expandedKey === row.key)}
            <div class={cn("flex flex-col", rowIdx >= 20 && "deferred-row")}>
              <div
                class="flex flex-col gap-2 px-4 py-3 transition-colors hover:bg-surface-subtle/50"
              >
                <div class="flex items-center justify-between gap-3">
                  <button
                    type="button"
                    aria-expanded={isExp}
                    title={isVoiceView
                      ? isExp
                        ? clT.collapseRedactedVoiceCollections
                        : clT.expandRedactedVoiceCollections
                      : isExp
                        ? clT.collapseSpeakerCollections
                        : clT.expandSpeakerCollections}
                    onclick={row.toggle}
                    class="flex min-w-0 flex-1 items-center gap-2.5 text-left focus-visible:rounded-sm focus-visible:outline-offset-2"
                  >
                    {#if row.rank !== null}
                      <span class="w-8 shrink-0 font-mono text-xs text-muted-foreground">
                        #{row.rank}
                      </span>
                    {/if}
                    <svelte:element
                      this={row.mono ? "code" : "span"}
                      lang={row.mono ? "en" : dataLang}
                      title={row.labelTitle}
                      class={cn(
                        "truncate text-sm font-semibold text-foreground",
                        row.mono && "font-mono",
                      )}
                    >
                      {row.label}
                    </svelte:element>
                    {#if isExp}
                      <ChevronUp class="size-3.5 shrink-0 text-primary" aria-hidden="true" />
                    {:else}
                      <ChevronDown
                        class="size-3.5 shrink-0 text-muted-foreground"
                        aria-hidden="true"
                      />
                    {/if}
                  </button>

                  {#if row.isMetadataOnly}
                    <StatusBadge
                      tone="warn"
                      title={clT.metadataOnlyTooltip}
                      class="border-warning-border/80 bg-warning/70 py-0.5"
                    >
                      {clT.metadataOnlyBadge}
                    </StatusBadge>
                  {:else}
                    <div class="flex shrink-0 items-center gap-2">
                      {#if row.countNote}
                        <span class="text-xs text-muted-foreground tabular-nums">
                          {row.countNote}
                        </span>
                      {/if}
                      {#if row.voicedCount > 0}
                        <VoicedCount count={row.voicedCount} />
                      {/if}
                      <StatusBadge
                        tone={row.badgeTone}
                        mono
                        class="px-2.5 py-0.5 text-xs font-semibold"
                      >
                        {#if row.badgeWithVolume}
                          <Volume2 class="size-3 shrink-0" aria-hidden="true" />
                        {/if}
                        <span>{row.badgeText}</span>
                      </StatusBadge>
                    </div>
                  {/if}
                </div>

                {#if !row.isMetadataOnly}
                  <div class="h-1.5 w-full overflow-hidden rounded-full bg-surface-subtle">
                    <div
                      class="flex h-full w-[var(--bar-w)] overflow-hidden rounded-full bg-primary/25"
                      style:--bar-w={`${row.barTotalPct}%`}
                    >
                      {#if row.barVoicedPct > 0}
                        <div
                          class="h-full w-[var(--voiced-w)] bg-primary/80"
                          style:--voiced-w={`${row.barVoicedPct}%`}
                        ></div>
                      {/if}
                    </div>
                  </div>
                {/if}

                <SpeakerVariants
                  locale={clState.locale}
                  overrides={row.overrides}
                  titles={row.titles}
                  boxed
                />
              </div>

              {#if isExp}
                <div class="border-t border-border-subtle bg-surface-subtle/60 px-4 py-3">
                  <div class="mb-2.5 text-xs font-semibold text-foreground">
                    {isVoiceView
                      ? clT.redactedVoiceCollectionsHeading
                      : clT.speakerCollectionsHeading}
                  </div>
                  {#if row.loading}
                    <div class="flex items-center gap-2 py-3 text-xs text-muted-foreground">
                      <LoaderCircle class="size-3.5 animate-spin" aria-hidden="true" />
                      <span>{clT.loadingSpeakerCollections}</span>
                    </div>
                  {:else if row.error}
                    <ErrorAlert compact message={clT.errorSpeakerCollections} onRetry={row.retry} />
                  {:else if row.items !== null}
                    <ul class="flex flex-col gap-1.5">
                      {#each row.items as bi (bi.id)}
                        <li
                          class="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border-subtle bg-card px-3 py-2 text-xs"
                        >
                          <div class="flex min-w-0 flex-wrap items-center gap-1.5">
                            {@render collBadge(bi.questFamily, bi.kind)}
                            <AppLink
                              href={bi.href}
                              class="font-medium text-foreground hover:text-primary hover:underline focus-visible:rounded-sm"
                            >
                              <span lang={bi.titleIsData ? dataLang : undefined}>{bi.title}</span>
                            </AppLink>
                            {#if bi.chapterText}
                              <span lang={dataLang} class="text-muted-foreground">
                                · {bi.chapterText}
                              </span>
                            {/if}
                          </div>
                          <div class="flex shrink-0 flex-wrap items-center gap-2">
                            {#if bi.voicedBadge > 0}
                              <VoicedCount count={bi.voicedBadge} class="gap-0.5 text-[11px]" />
                            {/if}
                            {@render countPills(bi.added, bi.mod, bi.redacted, bi.redactedVoiced)}
                            {@render actionLink(bi.href, bi.actionIcon, bi.actionLabel)}
                          </div>
                        </li>
                      {/each}
                    </ul>
                  {/if}
                </div>
              {/if}
            </div>
          {/each}
        </div>
      {/if}
    </div>
  {/if}
</div>
