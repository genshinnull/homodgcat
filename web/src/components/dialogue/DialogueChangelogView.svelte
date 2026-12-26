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
    ChangelogRedactedVoiceCue,
    ChangelogSpeakerBreakdown,
    ChangelogSpeakerCollection,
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
  type BreakdownEntry = ChangelogSpeakerCollection | ChangelogRedactedVoiceCollection;
  interface LeaderboardRow {
    readonly key: string;
    readonly cacheKey: string;
    readonly path: string;
    readonly extra: Record<string, string>;
    readonly rank: number | null;
    readonly label: string;
    readonly mono?: boolean;
    readonly labelTitle?: string;
    readonly isMeta?: boolean;
    readonly countNote?: string;
    readonly voicedCount?: number;
    readonly badgeTone: "primary" | "add";
    readonly badgeText: string;
    readonly barTotalPct: number;
    readonly barVoicedPct: number;
    readonly overrides?: readonly SpeakerLineCount[];
    readonly titles?: readonly SpeakerLineCount[];
  }
  interface GroupHeader {
    readonly icon?: IconComp;
    readonly family?: QuestFamily | null;
    readonly href?: string;
    readonly title: string;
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

  let p: Props = $props();
  const s = $derived(p.state);
  const clT = $derived(i18n.t.changelog.dialogue);
  const cues = $derived(p.redactedVoiceCues ?? []);
  const tags = $derived(p.questTags ?? []);
  const chLocKey = $derived(`${s.channel}:${s.locale}`);
  const scopeKey = $derived(
    `${chLocKey}:${s.kind ?? ""}:${s.quest_family ?? ""}:${s.quest_tag ?? ""}`,
  );
  const dataLang = $derived(localeToHtmlLang(s.locale));
  const isVoiceView = $derived(s.view === "redacted_voice");

  let speakerSearch = $derived.by(() => (void chLocKey, ""));
  let voiceCueSearch = $derived.by(() => (void chLocKey, ""));
  let sectionFilter = $derived.by<SectionFilter>(() => (void scopeKey, void s.view, "all"));
  let expandedEntrySpeakers = $state<Record<string, boolean>>({});
  let expandedKey = $derived.by<string | null>(() => (void scopeKey, void s.view, null));
  let bdCache = $state<Record<string, readonly BreakdownEntry[]>>({});
  let bdLoadingKey = $state<string | null>(null);
  let bdErrorKey = $state<string | null>(null);
  let bdAc: AbortController | null = null;

  const abortBd = (): void => {
    bdAc?.abort();
    bdAc = null;
    bdLoadingKey = null;
  };
  onDestroy(abortBd);
  const scopeCleanup: Attachment = () => (void scopeKey, abortBd);

  const activeSearch = $derived(isVoiceView ? voiceCueSearch : speakerSearch);
  const setActiveSearch = (v: string): void => {
    if (isVoiceView) voiceCueSearch = v;
    else speakerSearch = v;
  };
  const opt = (value: string, label: string, detail: string): SelectOption => ({
    value,
    label: i18n.lang === "zh-Hans" ? `${label}（${detail}）` : `${label} (${detail})`,
  });

  const grouped = $derived(groupChangelogEntries(p.changelog.entries ?? []));
  const totalCount = $derived(p.changelog.entries?.length ?? 0);
  const updatedCount = $derived(grouped.updatedBounded.length);
  const newCount = $derived(
    grouped.newChapterGroups.reduce((a, g) => a + g.entries.length, 0) +
      grouped.newTagGroups.reduce((a, g) => a + g.entries.length, 0) +
      grouped.newStandalone.length,
  );
  const poolsCount = $derived(grouped.unboundedPools.length);
  const effectiveSection = $derived<SectionFilter>(
    (sectionFilter === "updated" && updatedCount === 0) ||
      (sectionFilter === "new" && newCount === 0) ||
      (sectionFilter === "pools" && poolsCount === 0)
      ? "all"
      : sectionFilter,
  );
  const hasFilters = $derived(s.kind !== null || s.quest_family !== null || s.quest_tag !== null);
  const nav = (patch: Partial<DialogueChangelogQueryState>): void =>
    router.get(buildDialogueChangelogUrl({ ...s, ...patch }));
  const clearFilters = (): void => nav({ kind: null, quest_family: null, quest_tag: null });
  const collUrl = (id: string, opts?: Parameters<typeof buildDialogueCollectionUrl>[1]): string =>
    buildDialogueCollectionUrl(id, { channel: s.channel, locale: s.locale, ...opts });

  async function loadBreakdown(
    cacheKey: string,
    path: string,
    extra: Record<string, string>,
  ): Promise<void> {
    if (bdLoadingKey === cacheKey) return;
    bdAc?.abort();
    const ac = new AbortController();
    bdAc = ac;
    bdLoadingKey = cacheKey;
    if (bdErrorKey === cacheKey) bdErrorKey = null;
    try {
      const url = buildHelperUrl(
        path,
        {
          ...extra,
          channel: s.channel,
          locale: s.locale,
          kind: s.kind,
          family: s.quest_family,
          tag: s.quest_tag,
        },
        p.shortSha,
      );
      const res = await fetch(url, { signal: ac.signal, headers: { Accept: "application/json" } });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const { items } = (await res.json()) as { items: readonly BreakdownEntry[] };
      if (bdAc !== ac || ac.signal.aborted) return;
      bdCache = { ...bdCache, [cacheKey]: items };
      if (bdErrorKey === cacheKey) bdErrorKey = null;
    } catch {
      if (bdAc === ac && !ac.signal.aborted) bdErrorKey = cacheKey;
    } finally {
      if (bdAc === ac) {
        bdAc = null;
        if (bdLoadingKey === cacheKey) bdLoadingKey = null;
      }
    }
  }

  function toggleBreakdown(row: LeaderboardRow): void {
    if (expandedKey === row.key) {
      expandedKey = null;
      return;
    }
    expandedKey = row.key;
    if (Object.hasOwn(bdCache, row.cacheKey)) {
      if (bdErrorKey === row.cacheKey) bdErrorKey = null;
    } else {
      void loadBreakdown(row.cacheKey, row.path, row.extra);
    }
  }

  function speakerUrl(
    id: string,
    bounded: boolean,
    isNew: boolean,
    speaker: string,
    added: number,
    mod: number,
  ): string {
    const readable = added > 0 || mod > 0;
    if (bounded)
      return collUrl(id, { changes: !isNew && readable, speaker: readable ? speaker : null });
    return readable
      ? buildTextSearchUrl(
          createDefaultSearchState({
            channel: s.channel,
            locale: s.locale,
            collection_id: id,
            speaker_name: speaker,
            changelog: resolvePoolSpeakerChangelogFilter(added, mod),
          }),
          { changelogMode: true },
        )
      : collUrl(id);
  }

  function mapBreakdownRow(raw: BreakdownEntry, rowKey: string, rowLabel: string) {
    const title = !raw.is_bounded
      ? getPoolLabel(raw.collection_id, i18n.t)
      : raw.title || i18n.fmt(i18n.t.dialogue.browse.untitledCollection, { id: raw.collection_id });
    const chapterText = raw.chapter_title
      ? buildChapterLabel(raw.chapter_num, raw.chapter_title)
      : null;
    const base = {
      questFamily: raw.quest_family,
      kind: raw.kind,
      title,
      titleIsData: Boolean(raw.is_bounded && raw.title?.trim()),
      chapterText,
    };
    if (isVoiceView) {
      const it = raw as ChangelogRedactedVoiceCollection;
      return {
        ...base,
        href: collUrl(it.collection_id, {
          cue: it.is_bounded ? rowLabel : null,
          view: it.is_bounded ? undefined : "redacted",
        }),
        voicedBadge: 0,
        added: 0,
        mod: 0,
        redacted: it.redacted_line_count ?? 0,
        redactedVoiced: it.voiced_line_count ?? 0,
        actionIcon: (it.is_bounded ? BookOpen : Globe) as IconComp,
        actionLabel: it.is_bounded ? clT.openCueInCollection : clT.openPool,
      };
    }
    const it = raw as ChangelogSpeakerCollection;
    const added = it.new_line_count ?? 0;
    const mod = it.modified_line_count ?? 0;
    const readable = added > 0 || mod > 0;
    const actionLabel = it.is_bounded
      ? readable
        ? it.is_new_collection
          ? clT.openSpeakerInCollection
          : clT.openSpeakerChangesInCollection
        : clT.openReader
      : readable
        ? clT.openSpeakerInTextChangelog
        : clT.openPool;
    return {
      ...base,
      href: speakerUrl(
        it.collection_id,
        it.is_bounded,
        Boolean(it.is_new_collection),
        rowKey,
        added,
        mod,
      ),
      voicedBadge: it.new_voiced_line_count ?? 0,
      added,
      mod,
      redacted: it.redacted_line_count ?? 0,
      redactedVoiced: 0,
      actionIcon: (it.is_bounded ? BookOpen : readable ? Search : Globe) as IconComp,
      actionLabel,
    };
  }

  function groupSummary(quests: number, added: number, redacted: number, tpl: string): string {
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
    return i18n.fmt(tpl, { quests: q, added: i18n.num(added) });
  }

  const leaderboardRows = $derived.by<readonly LeaderboardRow[]>(() => {
    if (isVoiceView) {
      const max = Math.max(1, ...cues.map((c) => c.voiced_line_count));
      return cues.flatMap((cue, i) => {
        if (!matchesVoiceCueQuery(cue, voiceCueSearch)) return [];
        const key = voiceCueKey(cue);
        return [
          {
            key,
            cacheKey: `vc:${scopeKey}:${key}`,
            path: "/_internal/dialogue/changelog-redacted-voice-collections",
            extra: { voice_dir: cue.voice_dir, voice_token: cue.voice_token },
            rank: i + 1,
            label: formatVoiceCueLabel(cue),
            mono: true,
            labelTitle: cue.sample_file,
            countNote: i18n.count(clT.redactedVoiceCollectionsCount, cue.collection_count),
            badgeTone: "primary" as const,
            badgeText: i18n.num(cue.voiced_line_count),
            barTotalPct: Math.max(
              2,
              Math.min(100, Math.round((cue.voiced_line_count / max) * 100)),
            ),
            barVoicedPct: 100,
          },
        ];
      });
    }
    let rankCounter = 0;
    const ranked = p.addedSpeakers.map((sp) => {
      const isMeta = Boolean(sp.is_metadata_fallback) || sp.new_line_count === 0;
      return { sp, rank: isMeta ? null : ++rankCounter, isMeta };
    });
    const max = Math.max(1, ...ranked.map((e) => (e.isMeta ? 0 : e.sp.new_line_count)));
    return ranked.flatMap(({ sp, rank, isMeta }) => {
      if (!matchesSpeakerQuery(sp, speakerSearch)) return [];
      const voicedCount = sp.new_voiced_line_count ?? 0;
      const bar = computeSpeakerVoicedBarPercents(sp.new_line_count, voicedCount, max);
      return [
        {
          key: sp.name,
          cacheKey: `sp:${scopeKey}:${sp.name}`,
          path: "/_internal/dialogue/changelog-speaker-collections",
          extra: { speaker: sp.name },
          rank,
          label: sp.name,
          isMeta,
          voicedCount,
          badgeTone: "add" as const,
          badgeText: `+${i18n.num(sp.new_line_count)}`,
          barTotalPct: bar.totalPct,
          barVoicedPct: bar.voicedOfBarPct,
          overrides: sp.override_variants,
          titles: sp.title_variants,
        },
      ];
    });
  });

  const viewOptions = $derived.by<readonly SegmentedOption<DialogueChangelogSubView>[]>(() => {
    const out: SegmentedOption<DialogueChangelogSubView>[] = [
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
        badge: i18n.num(p.addedSpeakers.length),
      },
    ];
    if (p.hasRedactedVoiceCues) {
      out.push({
        value: "redacted_voice",
        label: clT.viewRedactedVoice,
        icon: Volume2,
        badge: i18n.num(cues.length),
      });
    }
    return out;
  });
  const kindOptions = $derived<readonly SelectOption[]>([
    { value: "", label: clT.allKinds },
    ...COLLECTION_KINDS.map((k) => opt(k, getCollectionKindLabel(k, i18n.t), k)),
  ]);
  const familyOptions = $derived<readonly SelectOption[]>([
    { value: "", label: clT.allFamilies },
    ...QUEST_FAMILIES.map((f) => opt(f, getQuestFamilyLabel(f, i18n.t), f)),
  ]);
  const tagOptions = $derived<readonly SelectOption[]>([
    { value: "", label: clT.allTags },
    ...(s.quest_tag && !tags.some((t) => t.tag === s.quest_tag)
      ? [opt(s.quest_tag, getQuestTagLabel(s.quest_tag, i18n.t), i18n.num(0))]
      : []),
    ...tags.map((t) => opt(t.tag, getQuestTagLabel(t.tag, i18n.t), i18n.num(t.quest_count))),
  ]);
  const sectionOptions = $derived.by<readonly FilterPillOption<SectionFilter>[]>(() => {
    const out: FilterPillOption<SectionFilter>[] = [
      { value: "all", label: i18n.count(clT.sectionFilterAll, totalCount) },
    ];
    if (updatedCount > 0)
      out.push({
        value: "updated",
        label: i18n.count(clT.sectionFilterUpdated, updatedCount),
        tone: "mod",
      });
    if (newCount > 0)
      out.push({ value: "new", label: i18n.count(clT.sectionFilterNew, newCount), tone: "add" });
    if (poolsCount > 0)
      out.push({ value: "pools", label: i18n.count(clT.sectionFilterPools, poolsCount) });
    return out;
  });

  const onKindChange = (raw: string): void => {
    const kind = (raw || null) as CollectionKind | null;
    const dropQuest = kind !== null && kind !== "quest";
    nav({
      kind,
      quest_family: dropQuest ? null : s.quest_family,
      quest_tag: dropQuest ? null : s.quest_tag,
    });
  };
  const chipTitle = (e: DialogueChangelogEntry): string =>
    e.is_bounded
      ? e.is_new_collection
        ? clT.openSpeakerInCollection
        : clT.openSpeakerChangesInCollection
      : clT.openSpeakerInTextChangelog;
  const expandBtnTitle = (isExp: boolean): string =>
    isVoiceView
      ? isExp
        ? clT.collapseRedactedVoiceCollections
        : clT.expandRedactedVoiceCollections
      : isExp
        ? clT.collapseSpeakerCollections
        : clT.expandSpeakerCollections;
</script>

{#snippet metaPills(
  seriesId: number | null | undefined,
  seriesCount: number | null | undefined,
  tag?: string | null,
)}
  {#if seriesId != null && (seriesCount ?? 0) >= 2}
    <AppLink
      href={buildDialogueSeriesUrl(seriesId, s.locale, s.channel)}
      class="archival-pill font-mono"
    >
      <Layers class="size-3 shrink-0" aria-hidden="true" /><span lang="en">series:{seriesId}</span>
    </AppLink>
  {/if}
  {#if tag}
    <AppLink href={buildDialogueTagUrl(tag, s.locale, s.channel)} class="archival-pill">
      <Tag class="size-3" aria-hidden="true" /><span>{getQuestTagLabel(tag, i18n.t)}</span>
    </AppLink>
  {/if}
{/snippet}

{#snippet collBadge(questFamily: QuestFamily | null | undefined, kind: CollectionKind)}
  <Badge
    variant="secondary"
    class={questFamily ? "font-mono" : undefined}
    lang={questFamily ? "en" : undefined}
  >
    {questFamily ?? getCollectionKindLabel(kind, i18n.t)}
  </Badge>
{/snippet}

{#snippet countPills(added: number, mod: number, redacted = 0, voiced = 0)}
  <div class="flex flex-wrap items-center gap-1.5 text-[11px]">
    {#if added > 0}<StatusBadge tone="add">
        {i18n.count(clT.addedLinesShort, added)}
      </StatusBadge>{/if}
    {#if mod > 0}<StatusBadge tone="mod">
        {i18n.count(clT.modifiedLinesShort, mod)}
      </StatusBadge>{/if}
    {#if redacted > 0}
      <StatusBadge tone="warn">
        <EyeOff class="size-3 shrink-0" aria-hidden="true" /><span>
          {i18n.count(clT.redactedLinesShort, redacted)}
        </span>
      </StatusBadge>
    {/if}
    {#if voiced > 0}
      <StatusBadge tone="primary">
        <Volume2 class="size-3 shrink-0" aria-hidden="true" /><span>
          {i18n.count(clT.redactedVoicedShort, voiced)}
        </span>
      </StatusBadge>
    {/if}
  </div>
{/snippet}

{#snippet actionLink(href: string, Icon: IconComp, label: string, primary = false, title?: string)}
  <AppLink
    {href}
    {title}
    data-variant={primary ? "primary" : undefined}
    data-size="sm"
    class={primary ? "ui-btn" : "archival-action"}
  >
    <Icon class="size-3.5 shrink-0" aria-hidden="true" /><span>{label}</span>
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
  {const expandKey = $derived(`${scopeKey}:${entry.collection.collection_id}`)}
  {const isExp = $derived(Boolean(expandedEntrySpeakers[expandKey]))}
  {const allChips = $derived(showCues ? [] : mergeEntrySpeakerChips(entry))}
  {const total = $derived(showCues ? voiceCues.length : allChips.length)}
  {#if total > 0}
    {const hidden = $derived(Math.max(0, total - MAX_ENTRY_CHIPS))}
    <div
      lang={showCues ? undefined : dataLang}
      class="flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground"
    >
      {#if showCues}
        {#each isExp ? voiceCues : voiceCues.slice(0, MAX_ENTRY_CHIPS) as cue (voiceCueKey(cue))}
          {const label = $derived(formatVoiceCueLabel(cue))}
          <VoiceCueChip
            href={collUrl(entry.collection.collection_id, {
              cue: entry.is_bounded ? label : null,
              view: entry.is_bounded ? undefined : "redacted",
            })}
            {label}
            count={cue.voiced_line_count}
            title={cue.sample_file}
          />
        {/each}
      {:else}
        {#each isExp ? allChips : allChips.slice(0, MAX_ENTRY_CHIPS) as chip (chip.name)}
          {#if chip.isMetadataFallback || (chip.addedCount === 0 && chip.modifiedCount === 0)}
            <span title={clT.metadataOnlyTooltip} data-tone="warn" class="ui-chip">
              {chip.name}
            </span>
          {:else}
            <AppLink
              href={speakerUrl(
                entry.collection.collection_id,
                entry.is_bounded,
                entry.is_new_collection,
                chip.name,
                chip.addedCount,
                chip.modifiedCount,
              )}
              title={chipTitle(entry)}
              data-interactive=""
              class="ui-chip group"
            >
              <span>{chip.name}</span>
              {#if chip.addedCount > 0}<span
                  class="font-mono text-diff-add-foreground tabular-nums"
                >
                  +{i18n.num(chip.addedCount)}
                </span>{/if}
              {#if chip.modifiedCount > 0}<span
                  class="font-mono text-diff-mod-foreground tabular-nums"
                >
                  ~{i18n.num(chip.modifiedCount)}
                </span>{/if}
              {#if !entry.is_bounded}<ArrowUpRight
                  class="size-2.5 shrink-0 text-muted-foreground opacity-70 group-hover:text-primary group-hover:opacity-100"
                  aria-hidden="true"
                />{/if}
            </AppLink>
          {/if}
        {/each}
      {/if}
      {#if hidden > 0}
        <button
          type="button"
          aria-expanded={isExp}
          onclick={() =>
            (expandedEntrySpeakers = { ...expandedEntrySpeakers, [expandKey]: !isExp })}
          class="archival-pill bg-card font-medium text-primary hover:bg-accent hover:text-accent-foreground"
        >
          {isExp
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
  {const baseHref = $derived(collUrl(coll.collection_id))}
  {const diffHref = $derived(collUrl(coll.collection_id, { changes: true }))}
  {const bold = $derived(variant === "updated" || variant === "pool")}
  <div
    class={cn(
      "flex flex-col px-4 sm:flex-row sm:items-center sm:justify-between",
      bold ? "gap-2.5 py-3.5" : "gap-2 py-3",
    )}
  >
    <div class="flex min-w-0 flex-col gap-1">
      <div class="flex flex-wrap items-center gap-1.5">
        {#if variant === "updated" || variant === "group_new"}{@render collBadge(
            coll.quest_family,
            coll.kind,
          )}{/if}
        <AppLink
          href={bold && hasDiff ? diffHref : baseHref}
          class={cn("ui-link text-sm", bold ? "font-semibold" : "font-medium")}
        >
          {#if variant === "pool"}{getPoolLabel(coll.collection_id, i18n.t)}{:else}<span
              lang={coll.title?.trim() ? dataLang : undefined}
            >
              {getCollectionDisplayTitle(coll, i18n.t)}
            </span>{/if}
        </AppLink>
        <code lang="en" class={variant === "pool" ? "archival-code" : "ui-meta-xs"}>
          {coll.collection_id}
        </code>
        {#if variant === "chapter_new" || variant === "group_new"}
          {@render metaPills(
            coll.series,
            coll.series_quest_count,
            variant === "chapter_new" ? coll.quest_tag : null,
          )}
        {/if}
      </div>
      {#if variant === "updated" && (coll.chapter_id != null || coll.quest_tag || (coll.series != null && (coll.series_quest_count ?? 0) >= 2))}
        <div class="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
          {#if coll.chapter_id != null}
            <AppLink
              href={buildDialogueChapterUrl(coll.chapter_id, s.locale, s.channel)}
              class="ui-link w-fit text-muted-foreground"
            >
              <span lang={dataLang}>{buildChapterLabel(coll.chapter_num, coll.chapter_title)}</span>
            </AppLink>
          {/if}
          {@render metaPills(coll.series, coll.series_quest_count, coll.quest_tag)}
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
      {#if bold && hasDiff}{@render actionLink(
          diffHref,
          FileDiff,
          clT.openInContextDiffShort,
          true,
          clT.openInContextDiff,
        )}{/if}
      {#if variant === "pool"}{@render actionLink(
          baseHref,
          Globe,
          clT.openPool,
        )}{:else if !(variant === "updated" && hasDiff)}{@render actionLink(
          baseHref,
          BookOpen,
          clT.openReader,
        )}{/if}
    </div>
  </div>
{/snippet}

{#snippet newGroupCard(
  entries: readonly DialogueChangelogEntry[],
  rowVariant: "chapter_new" | "group_new",
  head: GroupHeader,
)}
  {const Icon = $derived(head.icon)}
  <div class="archival-card">
    <div
      class={cn(
        "border-b border-border-subtle bg-surface-subtle/70 px-4",
        head.href
          ? "flex flex-wrap items-center justify-between gap-2 py-2.5"
          : "py-2 text-xs font-semibold text-muted-foreground",
      )}
    >
      {#if head.href}
        <div class="flex flex-wrap items-center gap-2">
          {#if Icon}<Icon class="size-4 text-primary" aria-hidden="true" />{/if}
          {#if head.family}<Badge variant="secondary" class="font-mono" lang="en">
              {head.family}
            </Badge>{/if}
          <AppLink href={head.href} class="ui-link text-sm font-semibold">
            <span lang={head.titleIsData ? dataLang : undefined}>{head.title}</span>
          </AppLink>
          {#if head.code}<code lang="en" class="ui-meta-xs">{head.code}</code>{/if}
        </div>
        {#if head.summary}<span class="text-xs text-muted-foreground">{head.summary}</span>{/if}
      {:else}
        {head.title}
      {/if}
    </div>
    <div class="flex flex-col divide-y divide-border-subtle">
      {#each entries as entry (entry.collection.collection_id)}
        {@render collectionRow(entry, rowVariant)}
      {/each}
    </div>
  </div>
{/snippet}

<div {@attach scopeCleanup} class="flex flex-col gap-5">
  <div class="ui-panel">
    <div class="flex flex-wrap items-center justify-between gap-2.5">
      <SegmentedToggle
        role="tablist"
        idPrefix="dialogue-cl"
        options={viewOptions}
        value={s.view}
        onSelect={(view) => nav({ view })}
        ariaLabel={clT.viewsAriaLabel}
        size="md"
        class="max-w-full overflow-x-auto"
        buttonClass="shrink-0 whitespace-nowrap sm:px-3"
      />
      <LocaleSwitcher
        locales={p.supportedLocales}
        value={s.locale}
        onSelect={(locale) => nav({ locale })}
      />
    </div>
    <div class="flex flex-wrap items-center gap-2 border-t border-border-subtle pt-2.5">
      <SelectField
        ariaLabel={clT.allKinds}
        value={s.kind ?? ""}
        options={kindOptions}
        onchange={onKindChange}
      />
      {#if s.kind === null || s.kind === "quest"}
        <SelectField
          ariaLabel={clT.allFamilies}
          value={s.quest_family ?? ""}
          options={familyOptions}
          onchange={(raw) => nav({ quest_family: (raw || null) as QuestFamily | null })}
        />
        {#if tags.length > 0 || Boolean(s.quest_tag)}
          <SelectField
            ariaLabel={clT.allTags}
            value={s.quest_tag ?? ""}
            options={tagOptions}
            class="max-w-full"
            onchange={(raw) => nav({ quest_tag: raw || null })}
          />
        {/if}
      {/if}
      {#if s.view === "collections" && sectionOptions.length > 2}
        <FilterPillBar
          options={sectionOptions}
          value={effectiveSection}
          ariaLabel={clT.sectionFilterAriaLabel}
          onSelect={(next) => (sectionFilter = next)}
        />
      {/if}
    </div>
  </div>

  {#if s.view === "collections"}
    <div
      id="dialogue-cl-panel-collections"
      role="tabpanel"
      aria-labelledby="dialogue-cl-tab-collections"
      class="flex flex-col gap-5"
    >
      {#if totalCount === 0}
        <EmptyState
          message={clT.emptyCollections}
          actionLabel={hasFilters ? i18n.t.dialogue.browse.clearFilters : undefined}
          onAction={hasFilters ? clearFilters : undefined}
        />
      {:else}
        {#if updatedCount > 0 && (effectiveSection === "all" || effectiveSection === "updated")}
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

        {#if newCount > 0 && (effectiveSection === "all" || effectiveSection === "new")}
          <section class="flex flex-col gap-3">
            {@render sectionHeading(
              Sparkles,
              "text-diff-add-foreground",
              clT.sectionNewBounded,
              newCount,
            )}
            <div class="flex flex-col gap-3">
              {#each grouped.newChapterGroups as g (g.chapterId)}
                {@render newGroupCard(g.entries, "chapter_new", {
                  icon: BookOpen,
                  family: g.questFamily,
                  href: buildDialogueChapterUrl(g.chapterId, s.locale, s.channel),
                  title:
                    buildChapterLabel(g.chapterNum, g.chapterTitle) ||
                    i18n.fmt(i18n.t.dialogue.browse.untitledChapter, { id: g.chapterId }),
                  titleIsData: Boolean(g.chapterNum || g.chapterTitle),
                  summary: groupSummary(
                    g.entries.length,
                    g.totalNewLines,
                    g.totalRedactedLines,
                    clT.chapterQuestsSummary,
                  ),
                })}
              {/each}
              {#each grouped.newTagGroups as g (g.tag)}
                {@render newGroupCard(g.entries, "group_new", {
                  icon: Tag,
                  href: buildDialogueTagUrl(g.tag, s.locale, s.channel),
                  title: getQuestTagLabel(g.tag, i18n.t),
                  code: g.tag,
                  summary: groupSummary(
                    g.entries.length,
                    g.totalNewLines,
                    g.totalRedactedLines,
                    clT.tagQuestsSummary,
                  ),
                })}
              {/each}
              {#if grouped.newStandalone.length > 0}
                {@render newGroupCard(grouped.newStandalone, "group_new", {
                  title: clT.standaloneNew,
                })}
              {/if}
            </div>
          </section>
        {/if}

        {#if poolsCount > 0 && (effectiveSection === "all" || effectiveSection === "pools")}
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
      id={`dialogue-cl-panel-${s.view}`}
      role="tabpanel"
      aria-labelledby={`dialogue-cl-tab-${s.view}`}
      class="flex flex-col gap-3"
    >
      {#if isVoiceView}
        <div
          class="ui-panel-subtle flex items-start gap-2 bg-surface-subtle/60 px-3 py-2 text-xs text-muted-foreground"
        >
          <Volume2 class="mt-0.5 size-3.5 shrink-0 text-primary" aria-hidden="true" />
          <p>{clT.redactedVoiceNote}</p>
        </div>
      {/if}
      <div class="flex flex-wrap items-center justify-between gap-2">
        <span class="text-xs text-muted-foreground">
          {i18n.fmt(isVoiceView ? clT.redactedVoiceRankSummary : clT.speakerRankSummary, {
            shown: i18n.num(leaderboardRows.length),
            total: i18n.num(isVoiceView ? cues.length : p.addedSpeakers.length),
          })}
        </span>
        <SearchInput
          bind:value={() => activeSearch, setActiveSearch}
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
          actionLabel={hasSearch || (isVoiceView && hasFilters)
            ? i18n.t.dialogue.browse.clearFilters
            : undefined}
          onAction={hasSearch
            ? () => setActiveSearch("")
            : isVoiceView && hasFilters
              ? clearFilters
              : undefined}
        />
      {:else}
        <div class="archival-list">
          {#each leaderboardRows as row, rowIdx (row.key)}
            {const isExp = $derived(expandedKey === row.key)}
            {const rawItems = $derived(isExp ? (bdCache[row.cacheKey] ?? null) : null)}
            <div class={cn("flex flex-col", rowIdx >= 20 && "deferred-row")}>
              <div
                class="flex flex-col gap-2 px-4 py-3 transition-colors hover:bg-surface-subtle/50"
              >
                <div class="flex items-center justify-between gap-3">
                  <button
                    type="button"
                    aria-expanded={isExp}
                    title={expandBtnTitle(isExp)}
                    onclick={() => toggleBreakdown(row)}
                    class="flex min-w-0 flex-1 items-center gap-2.5 text-left focus-visible:rounded-sm focus-visible:outline-offset-2"
                  >
                    {#if row.rank !== null}<span class="ui-meta w-8 shrink-0">
                        #{row.rank}
                      </span>{/if}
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
                    {#if isExp}<ChevronUp
                        class="size-3.5 shrink-0 text-primary"
                        aria-hidden="true"
                      />{:else}<ChevronDown
                        class="size-3.5 shrink-0 text-muted-foreground"
                        aria-hidden="true"
                      />{/if}
                  </button>
                  {#if row.isMeta}
                    <StatusBadge
                      tone="warn"
                      title={clT.metadataOnlyTooltip}
                      class="border-warning-border/80 bg-warning/70 py-0.5"
                    >
                      {clT.metadataOnlyBadge}
                    </StatusBadge>
                  {:else}
                    <div class="flex shrink-0 items-center gap-2">
                      {#if row.countNote}<span class="text-xs text-muted-foreground tabular-nums">
                          {row.countNote}
                        </span>{/if}
                      {#if (row.voicedCount ?? 0) > 0}<VoicedCount count={row.voicedCount!} />{/if}
                      <StatusBadge
                        tone={row.badgeTone}
                        mono
                        class="px-2.5 py-0.5 text-xs font-semibold"
                      >
                        {#if isVoiceView}<Volume2
                            class="size-3 shrink-0"
                            aria-hidden="true"
                          />{/if}<span>{row.badgeText}</span>
                      </StatusBadge>
                    </div>
                  {/if}
                </div>
                {#if !row.isMeta}
                  <div class="h-1.5 w-full overflow-hidden rounded-full bg-surface-subtle">
                    <div
                      class="flex h-full w-[var(--bar-w)] overflow-hidden rounded-full bg-primary/25"
                      style:--bar-w={`${row.barTotalPct}%`}
                    >
                      {#if row.barVoicedPct > 0}<div
                          class="h-full w-[var(--voiced-w)] bg-primary/80"
                          style:--voiced-w={`${row.barVoicedPct}%`}
                        ></div>{/if}
                    </div>
                  </div>
                {/if}
                <SpeakerVariants
                  locale={s.locale}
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
                  {#if bdLoadingKey === row.cacheKey}
                    <div class="flex items-center gap-2 py-3 text-xs text-muted-foreground">
                      <LoaderCircle class="size-3.5 animate-spin" aria-hidden="true" /><span>
                        {clT.loadingSpeakerCollections}
                      </span>
                    </div>
                  {:else if bdErrorKey === row.cacheKey}
                    <ErrorAlert
                      compact
                      message={clT.errorSpeakerCollections}
                      onRetry={() => void loadBreakdown(row.cacheKey, row.path, row.extra)}
                    />
                  {:else if rawItems !== null}
                    <ul class="flex flex-col gap-1.5">
                      {#each rawItems as raw (raw.collection_id)}
                        {const bi = $derived(mapBreakdownRow(raw, row.key, row.label))}
                        <li
                          class="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border-subtle bg-card px-3 py-2 text-xs"
                        >
                          <div class="flex min-w-0 flex-wrap items-center gap-1.5">
                            {@render collBadge(bi.questFamily, bi.kind)}
                            <AppLink href={bi.href} class="ui-link font-medium">
                              <span lang={bi.titleIsData ? dataLang : undefined}>{bi.title}</span>
                            </AppLink>
                            {#if bi.chapterText}<span lang={dataLang} class="text-muted-foreground">
                                · {bi.chapterText}
                              </span>{/if}
                          </div>
                          <div class="flex shrink-0 flex-wrap items-center gap-2">
                            {#if bi.voicedBadge > 0}<VoicedCount
                                count={bi.voicedBadge}
                                class="gap-0.5 text-[11px]"
                              />{/if}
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
