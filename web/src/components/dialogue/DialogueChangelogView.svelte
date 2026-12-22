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
  import RotateCw from "@lucide/svelte/icons/rotate-cw";
  import Search from "@lucide/svelte/icons/search";
  import Sparkles from "@lucide/svelte/icons/sparkles";
  import Tag from "@lucide/svelte/icons/tag";
  import Users from "@lucide/svelte/icons/users";
  import Volume2 from "@lucide/svelte/icons/volume-2";
  import { onDestroy } from "svelte";
  import type { Attachment } from "svelte/attachments";

  import { AppLink, LocaleSwitcher, SearchInput } from "@/components/shared";
  import { Badge } from "@/components/ui/badge";
  import { Button } from "@/components/ui/button";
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
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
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
  const DEFAULT_VISIBLE_ENTRY_SPEAKERS = 8;

  type ChangelogSectionFilter = "all" | "updated" | "new" | "pools";

  interface RankedChangelogSpeaker {
    readonly speaker: ChangelogSpeakerBreakdown;
    readonly rank: number | null;
    readonly isMetadataOnly: boolean;
  }

  interface RankedRedactedVoiceCue {
    readonly cue: ChangelogRedactedVoiceCue;
    readonly key: string;
    readonly label: string;
    readonly rank: number;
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

  let speakerSearch = $derived.by(() => {
    void clState.locale;
    void clState.channel;
    return "";
  });
  let voiceCueSearch = $derived.by(() => {
    void clState.locale;
    void clState.channel;
    return "";
  });
  let sectionFilter = $derived.by<ChangelogSectionFilter>(() => {
    void clState.channel;
    void clState.locale;
    void clState.kind;
    void clState.quest_family;
    void clState.quest_tag;
    void clState.view;
    return "all";
  });
  let expandedEntrySpeakers = $state<Record<string, boolean>>({});
  let expandedSpeaker = $derived.by<string | null>(() => {
    void clState.channel;
    void clState.locale;
    void clState.kind;
    void clState.quest_family;
    void clState.quest_tag;
    return null;
  });
  let expandedVoiceCue = $derived.by<string | null>(() => {
    void clState.channel;
    void clState.locale;
    void clState.kind;
    void clState.quest_family;
    void clState.quest_tag;
    return null;
  });
  let breakdownCache = $state<Record<string, readonly ChangelogSpeakerCollection[]>>({});
  let breakdownLoadingKey = $state<string | null>(null);
  let breakdownErrorKey = $state<string | null>(null);
  let voiceBreakdownCache = $state<Record<string, readonly ChangelogRedactedVoiceCollection[]>>({});
  let voiceBreakdownLoadingKey = $state<string | null>(null);
  let voiceBreakdownErrorKey = $state<string | null>(null);

  let speakerAbortController: AbortController | null = null;
  let speakerRequestSeq = 0;
  let voiceAbortController: AbortController | null = null;
  let voiceRequestSeq = 0;

  function abortBreakdownRequests(): void {
    speakerRequestSeq += 1;
    if (speakerAbortController !== null) {
      speakerAbortController.abort();
      speakerAbortController = null;
    }
    voiceRequestSeq += 1;
    if (voiceAbortController !== null) {
      voiceAbortController.abort();
      voiceAbortController = null;
    }
    breakdownLoadingKey = null;
    voiceBreakdownLoadingKey = null;
  }

  onDestroy(() => {
    abortBreakdownRequests();
  });

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const dataLang = $derived(clState.locale === "CHS" ? "zh-Hans" : "en");
  const numberFormatter = $derived(new Intl.NumberFormat(uiLang));

  function formatCount(n: number): string {
    return numberFormatter.format(n);
  }

  function formatOptionWithDetail(label: string, detail: string): string {
    return uiLang === "zh-Hans" ? `${label}（${detail}）` : `${label} (${detail})`;
  }

  const grouped = $derived(groupChangelogEntries(changelog.entries ?? []));
  const totalCollectionCount = $derived(changelog.entries?.length ?? 0);
  const updatedBoundedCount = $derived(grouped.updatedBounded.length);
  const newBoundedCount = $derived(
    grouped.newChapterGroups.reduce((acc, g) => acc + g.entries.length, 0) +
      grouped.newTagGroups.reduce((acc, g) => acc + g.entries.length, 0) +
      grouped.newStandalone.length,
  );
  const unboundedPoolsCount = $derived(grouped.unboundedPools.length);
  const nonEmptySectionCount = $derived(
    (updatedBoundedCount > 0 ? 1 : 0) +
      (newBoundedCount > 0 ? 1 : 0) +
      (unboundedPoolsCount > 0 ? 1 : 0),
  );
  const effectiveSectionFilter = $derived.by<ChangelogSectionFilter>(() => {
    if (sectionFilter === "updated" && updatedBoundedCount === 0) return "all";
    if (sectionFilter === "new" && newBoundedCount === 0) return "all";
    if (sectionFilter === "pools" && unboundedPoolsCount === 0) return "all";
    return sectionFilter;
  });
  const showUpdatedSection = $derived(
    updatedBoundedCount > 0 &&
      (effectiveSectionFilter === "all" || effectiveSectionFilter === "updated"),
  );
  const showNewSection = $derived(
    newBoundedCount > 0 && (effectiveSectionFilter === "all" || effectiveSectionFilter === "new"),
  );
  const showPoolsSection = $derived(
    unboundedPoolsCount > 0 &&
      (effectiveSectionFilter === "all" || effectiveSectionFilter === "pools"),
  );
  const rankedSpeakers = $derived.by<readonly RankedChangelogSpeaker[]>(() => {
    let rank = 0;
    return addedSpeakers.map((speaker) => {
      const isMetadataOnly = Boolean(speaker.is_metadata_fallback) || speaker.new_line_count === 0;
      if (isMetadataOnly) {
        return { speaker, rank: null, isMetadataOnly: true };
      }
      rank += 1;
      return { speaker, rank, isMetadataOnly: false };
    });
  });
  const filteredSpeakers = $derived(
    rankedSpeakers.filter((entry) => matchesSpeakerQuery(entry.speaker, speakerSearch)),
  );
  const maxSpeakerNewLines = $derived(
    Math.max(
      1,
      ...rankedSpeakers.map((entry) => (entry.isMetadataOnly ? 0 : entry.speaker.new_line_count)),
    ),
  );

  const availableViews = $derived<readonly DialogueChangelogSubView[]>(
    hasRedactedVoiceCues
      ? ["collections", "speakers", "redacted_voice"]
      : ["collections", "speakers"],
  );

  const rankedVoiceCues = $derived<readonly RankedRedactedVoiceCue[]>(
    redactedVoiceCues.map((cue, idx) => ({
      cue,
      key: voiceCueKey(cue),
      label: formatVoiceCueLabel(cue),
      rank: idx + 1,
    })),
  );
  const filteredVoiceCues = $derived.by(() => {
    const q = voiceCueSearch.trim().toLowerCase();
    if (q.length === 0) {
      return rankedVoiceCues;
    }
    return rankedVoiceCues.filter(
      (entry) =>
        entry.label.toLowerCase().includes(q) ||
        entry.cue.voice_dir.toLowerCase().includes(q) ||
        entry.cue.voice_token.toLowerCase().includes(q) ||
        (entry.cue.sample_file ?? "").toLowerCase().includes(q),
    );
  });
  const maxVoiceCueLines = $derived(
    Math.max(1, ...redactedVoiceCues.map((cue) => cue.voiced_line_count)),
  );

  const hasActiveCollectionFilters = $derived(
    clState.kind !== null || clState.quest_family !== null || clState.quest_tag !== null,
  );

  const filterScopeKey = $derived(
    `${clState.channel}:${clState.locale}:${clState.kind ?? ""}:${clState.quest_family ?? ""}:${clState.quest_tag ?? ""}`,
  );

  function breakdownCacheKey(speakerName: string): string {
    return `${filterScopeKey}:${speakerName}`;
  }

  function voiceBreakdownCacheKey(cueKey: string): string {
    return `${filterScopeKey}:${cueKey}`;
  }

  const breakdownScopeCleanup: Attachment = () => {
    void filterScopeKey;
    return () => {
      abortBreakdownRequests();
    };
  };

  function navigateChangelog(
    overrides: Partial<DialogueChangelogQueryState>,
    options?: { readonly focusTabId?: string },
  ): void {
    const focusTabId = options?.focusTabId;
    router.get(
      buildDialogueChangelogUrl({
        ...clState,
        ...overrides,
      }),
      {},
      focusTabId
        ? {
            onFinish: () => {
              if (typeof document !== "undefined") {
                document.getElementById(focusTabId)?.focus();
              }
            },
          }
        : {},
    );
  }

  function handleViewTabKeydown(event: KeyboardEvent, currentView: DialogueChangelogSubView): void {
    const idx = availableViews.indexOf(currentView);
    if (idx < 0 || availableViews.length <= 1) {
      return;
    }
    let targetView: DialogueChangelogSubView | null = null;
    if (event.key === "ArrowLeft") {
      targetView = availableViews[(idx - 1 + availableViews.length) % availableViews.length]!;
    } else if (event.key === "ArrowRight") {
      targetView = availableViews[(idx + 1) % availableViews.length]!;
    } else if (event.key === "Home") {
      targetView = availableViews[0]!;
    } else if (event.key === "End") {
      targetView = availableViews[availableViews.length - 1]!;
    }
    if (targetView === null) {
      return;
    }
    event.preventDefault();
    if (targetView === clState.view) {
      if (typeof document !== "undefined") {
        document.getElementById(`dialogue-cl-tab-${targetView}`)?.focus();
      }
      return;
    }
    navigateChangelog({ view: targetView }, { focusTabId: `dialogue-cl-tab-${targetView}` });
  }

  async function loadSpeakerBreakdown(speakerName: string): Promise<void> {
    const key = breakdownCacheKey(speakerName);
    if (breakdownLoadingKey === key) {
      return;
    }
    const reqSeq = ++speakerRequestSeq;
    if (speakerAbortController !== null) {
      speakerAbortController.abort();
    }
    const controller = new AbortController();
    speakerAbortController = controller;
    breakdownLoadingKey = key;
    if (breakdownErrorKey === key) {
      breakdownErrorKey = null;
    }
    try {
      const url = buildHelperUrl(
        "/_internal/dialogue/changelog-speaker-collections",
        {
          speaker: speakerName,
          channel: clState.channel,
          locale: clState.locale,
          kind: clState.kind,
          family: clState.quest_family,
          tag: clState.quest_tag,
        },
        shortSha,
      );
      const res = await fetch(url, {
        signal: controller.signal,
        headers: { Accept: "application/json" },
      });
      if (!res.ok) {
        throw new Error(`HTTP ${res.status}`);
      }
      const data = (await res.json()) as ChangelogSpeakerCollectionsResponse;
      if (reqSeq !== speakerRequestSeq || controller.signal.aborted) {
        return;
      }
      breakdownCache = { ...breakdownCache, [key]: data.items };
      if (breakdownErrorKey === key) {
        breakdownErrorKey = null;
      }
    } catch {
      if (reqSeq !== speakerRequestSeq || controller.signal.aborted) {
        return;
      }
      breakdownErrorKey = key;
    } finally {
      if (reqSeq === speakerRequestSeq) {
        speakerAbortController = null;
        if (breakdownLoadingKey === key) {
          breakdownLoadingKey = null;
        }
      }
    }
  }

  async function toggleSpeakerBreakdown(speakerName: string): Promise<void> {
    if (expandedSpeaker === speakerName) {
      expandedSpeaker = null;
      return;
    }
    expandedSpeaker = speakerName;
    const key = breakdownCacheKey(speakerName);
    if (Object.hasOwn(breakdownCache, key)) {
      if (breakdownErrorKey === key) {
        breakdownErrorKey = null;
      }
      return;
    }
    await loadSpeakerBreakdown(speakerName);
  }

  async function loadVoiceCueBreakdown(cue: ChangelogRedactedVoiceCue): Promise<void> {
    const key = voiceBreakdownCacheKey(voiceCueKey(cue));
    if (voiceBreakdownLoadingKey === key) {
      return;
    }
    const reqSeq = ++voiceRequestSeq;
    if (voiceAbortController !== null) {
      voiceAbortController.abort();
    }
    const controller = new AbortController();
    voiceAbortController = controller;
    voiceBreakdownLoadingKey = key;
    if (voiceBreakdownErrorKey === key) {
      voiceBreakdownErrorKey = null;
    }
    try {
      const url = buildHelperUrl(
        "/_internal/dialogue/changelog-redacted-voice-collections",
        {
          voice_dir: cue.voice_dir,
          voice_token: cue.voice_token,
          channel: clState.channel,
          locale: clState.locale,
          kind: clState.kind,
          family: clState.quest_family,
          tag: clState.quest_tag,
        },
        shortSha,
      );
      const res = await fetch(url, {
        signal: controller.signal,
        headers: { Accept: "application/json" },
      });
      if (!res.ok) {
        throw new Error(`HTTP ${res.status}`);
      }
      const data = (await res.json()) as ChangelogRedactedVoiceCollectionsResponse;
      if (reqSeq !== voiceRequestSeq || controller.signal.aborted) {
        return;
      }
      voiceBreakdownCache = { ...voiceBreakdownCache, [key]: data.items };
      if (voiceBreakdownErrorKey === key) {
        voiceBreakdownErrorKey = null;
      }
    } catch {
      if (reqSeq !== voiceRequestSeq || controller.signal.aborted) {
        return;
      }
      voiceBreakdownErrorKey = key;
    } finally {
      if (reqSeq === voiceRequestSeq) {
        voiceAbortController = null;
        if (voiceBreakdownLoadingKey === key) {
          voiceBreakdownLoadingKey = null;
        }
      }
    }
  }

  async function toggleVoiceCueBreakdown(cue: ChangelogRedactedVoiceCue): Promise<void> {
    const cueKey = voiceCueKey(cue);
    if (expandedVoiceCue === cueKey) {
      expandedVoiceCue = null;
      return;
    }
    expandedVoiceCue = cueKey;
    const cacheKey = voiceBreakdownCacheKey(cueKey);
    if (Object.hasOwn(voiceBreakdownCache, cacheKey)) {
      if (voiceBreakdownErrorKey === cacheKey) {
        voiceBreakdownErrorKey = null;
      }
      return;
    }
    await loadVoiceCueBreakdown(cue);
  }

  function formatTitleVariant(name: string): string {
    return clState.locale === "CHS" ? `「${name}」` : `(${name})`;
  }

  function buildChangelogSpeakerTargetUrl(options: {
    readonly collectionId: string;
    readonly isBounded: boolean;
    readonly isNewCollection: boolean;
    readonly speakerName: string;
    readonly addedCount: number;
    readonly modifiedCount: number;
  }): string {
    const hasReadableLines = options.addedCount > 0 || options.modifiedCount > 0;
    if (options.isBounded) {
      return buildDialogueCollectionUrl(options.collectionId, {
        channel: clState.channel,
        locale: clState.locale,
        changes: !options.isNewCollection && hasReadableLines,
        speaker: hasReadableLines ? options.speakerName : null,
      });
    }
    if (!hasReadableLines) {
      return buildDialogueCollectionUrl(options.collectionId, {
        channel: clState.channel,
        locale: clState.locale,
      });
    }
    return buildTextSearchUrl(
      createDefaultSearchState({
        channel: clState.channel,
        locale: clState.locale,
        collection_id: options.collectionId,
        speaker_name: options.speakerName,
        changelog: resolvePoolSpeakerChangelogFilter(options.addedCount, options.modifiedCount),
      }),
      { changelogMode: true },
    );
  }

  function toggleEntrySpeakers(collectionId: string): void {
    const key = `${filterScopeKey}:${collectionId}`;
    expandedEntrySpeakers = {
      ...expandedEntrySpeakers,
      [key]: !expandedEntrySpeakers[key],
    };
  }

  function formatGroupSummary(
    questCount: number,
    newLines: number,
    redactedLines: number,
    defaultTemplate: string,
  ): string {
    if (newLines > 0 && redactedLines > 0) {
      return formatMessage(t.changelog.dialogue.chapterQuestsWithRedacted, {
        quests: formatCount(questCount),
        added: formatCount(newLines),
        redacted: formatCount(redactedLines),
      });
    }
    if (newLines === 0 && redactedLines > 0) {
      return formatMessage(t.changelog.dialogue.chapterQuestsRedactedOnly, {
        quests: formatCount(questCount),
        redacted: formatCount(redactedLines),
      });
    }
    return formatMessage(defaultTemplate, {
      quests: formatCount(questCount),
      added: formatCount(newLines),
    });
  }

  function collectionTitleForBreakdown(
    item: Pick<ChangelogSpeakerCollection, "collection_id" | "is_bounded" | "title">,
  ): string {
    if (!item.is_bounded) {
      return getPoolLabel(item.collection_id, t);
    }
    return (
      item.title || formatMessage(t.dialogue.browse.untitledCollection, { id: item.collection_id })
    );
  }

  function keepActiveTabVisible(isActive: boolean): Attachment<HTMLButtonElement> {
    return (node) => {
      if (isActive && typeof node.scrollIntoView === "function") {
        node.scrollIntoView({ block: "nearest", inline: "nearest" });
      }
    };
  }
</script>

{#snippet renderSeriesPill(
  seriesId: number | null | undefined,
  seriesQuestCount: number | null | undefined,
)}
  {#if seriesId !== null && seriesId !== undefined && (seriesQuestCount ?? 0) >= 2}
    <AppLink
      href={buildDialogueSeriesUrl(seriesId, clState.locale, clState.channel)}
      class="inline-flex items-center gap-1 rounded-full border border-border-subtle bg-surface-subtle px-2 py-px font-mono text-[11px] text-muted-foreground transition-colors hover:border-primary/40 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
    >
      <Layers class="size-3 shrink-0" aria-hidden="true" />
      <span lang="en">series:{seriesId}</span>
    </AppLink>
  {/if}
{/snippet}

{#snippet renderCollectionBadge(questFamily: QuestFamily | null | undefined, kind: CollectionKind)}
  {#if questFamily}
    <Badge variant="secondary" class="font-mono" lang="en">
      {questFamily}
    </Badge>
  {:else}
    <Badge variant="secondary">
      {getCollectionKindLabel(kind, t)}
    </Badge>
  {/if}
{/snippet}

{#snippet renderCountPills(
  newCount: number,
  modCount: number,
  redactedCount = 0,
  redactedVoicedCount = 0,
)}
  <div class="flex flex-wrap items-center gap-1.5 text-[11px]">
    {#if newCount > 0}
      <span
        class="inline-flex items-center rounded-full border border-diff-add-border bg-diff-add px-2 py-px font-medium text-diff-add-foreground"
      >
        {formatMessage(t.changelog.dialogue.addedLinesShort, { count: formatCount(newCount) })}
      </span>
    {/if}
    {#if modCount > 0}
      <span
        class="inline-flex items-center rounded-full border border-diff-mod-border bg-diff-mod px-2 py-px font-medium text-diff-mod-foreground"
      >
        {formatMessage(t.changelog.dialogue.modifiedLinesShort, { count: formatCount(modCount) })}
      </span>
    {/if}
    {#if redactedCount > 0}
      <span
        class="inline-flex items-center gap-1 rounded-full border border-warning-border bg-warning px-2 py-px font-medium text-warning-foreground tabular-nums"
      >
        <EyeOff class="size-3 shrink-0" aria-hidden="true" />
        <span>
          {formatMessage(t.changelog.dialogue.redactedLinesShort, {
            count: formatCount(redactedCount),
          })}
        </span>
      </span>
    {/if}
    {#if redactedVoicedCount > 0}
      <span
        class="inline-flex items-center gap-1 rounded-full border border-primary/30 bg-primary/10 px-2 py-px font-medium text-primary tabular-nums"
      >
        <Volume2 class="size-3 shrink-0" aria-hidden="true" />
        <span>
          {formatMessage(t.changelog.dialogue.redactedVoicedShort, {
            count: formatCount(redactedVoicedCount),
          })}
        </span>
      </span>
    {/if}
  </div>
{/snippet}

{#snippet renderDiffAction(href: string)}
  <AppLink
    {href}
    title={t.changelog.dialogue.openInContextDiff}
    class="inline-flex h-7 shrink-0 items-center gap-1 rounded-md bg-primary px-2.5 text-xs font-medium whitespace-nowrap text-primary-foreground transition-colors hover:bg-primary/90 focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
  >
    <FileDiff class="size-3.5 shrink-0" aria-hidden="true" />
    <span>{t.changelog.dialogue.openInContextDiffShort}</span>
  </AppLink>
{/snippet}

{#snippet renderReaderAction(href: string, label: string = t.changelog.dialogue.openReader)}
  <AppLink
    {href}
    class="inline-flex h-7 shrink-0 items-center gap-1 rounded-md border border-border bg-card px-2.5 text-xs font-medium whitespace-nowrap text-foreground transition-colors hover:border-primary/50 hover:bg-muted hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
  >
    <BookOpen class="size-3.5 shrink-0" aria-hidden="true" />
    <span>{label}</span>
  </AppLink>
{/snippet}

{#snippet renderPoolAction(href: string)}
  <AppLink
    {href}
    class="inline-flex h-7 shrink-0 items-center gap-1 rounded-md border border-border bg-card px-2.5 text-xs font-medium whitespace-nowrap text-foreground transition-colors hover:border-primary/50 hover:bg-muted hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
  >
    <Globe class="size-3.5 shrink-0" aria-hidden="true" />
    <span>{t.changelog.dialogue.openPool}</span>
  </AppLink>
{/snippet}

{#snippet renderTextChangelogAction(href: string, label: string)}
  <AppLink
    {href}
    class="inline-flex h-7 shrink-0 items-center gap-1 rounded-md border border-border bg-card px-2.5 text-xs font-medium whitespace-nowrap text-foreground transition-colors hover:border-primary/50 hover:bg-muted hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
  >
    <Search class="size-3.5 shrink-0" aria-hidden="true" />
    <span>{label}</span>
  </AppLink>
{/snippet}

{#snippet renderTopSpeakers(entry: DialogueChangelogEntry)}
  {const voiceCues = $derived(entry.redacted_voice_cues ?? [])}
  {const showVoiceCues = $derived(
    entry.new_line_count === 0 && entry.modified_line_count === 0 && voiceCues.length > 0,
  )}
  {const expandKey = $derived(`${filterScopeKey}:${entry.collection.collection_id}`)}
  {const isExpanded = $derived(Boolean(expandedEntrySpeakers[expandKey]))}
  {#if showVoiceCues}
    {const visibleCues = $derived(
      isExpanded ? voiceCues : voiceCues.slice(0, DEFAULT_VISIBLE_ENTRY_SPEAKERS),
    )}
    {const hiddenCueCount = $derived(
      Math.max(0, voiceCues.length - DEFAULT_VISIBLE_ENTRY_SPEAKERS),
    )}
    <div class="flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground">
      {#each visibleCues as cue (voiceCueKey(cue))}
        {const label = $derived(formatVoiceCueLabel(cue))}
        <AppLink
          href={buildDialogueCollectionUrl(entry.collection.collection_id, {
            channel: clState.channel,
            locale: clState.locale,
            cue: entry.is_bounded ? label : null,
            view: entry.is_bounded ? undefined : "redacted",
          })}
          title={cue.sample_file}
          class="inline-flex items-center gap-1 rounded border border-primary/25 bg-primary/8 px-1.5 py-px font-mono text-[11px] text-foreground transition-colors hover:border-primary/60 hover:bg-primary/15 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
        >
          <Volume2 class="size-2.5 shrink-0 text-primary" aria-hidden="true" />
          <span lang="en">{label}</span>
          <span class="text-[10px] text-muted-foreground tabular-nums">
            {formatCount(cue.voiced_line_count)}
          </span>
        </AppLink>
      {/each}
      {#if hiddenCueCount > 0}
        <button
          type="button"
          aria-expanded={isExpanded}
          onclick={() => toggleEntrySpeakers(entry.collection.collection_id)}
          class="inline-flex items-center rounded-full border border-border-subtle bg-card px-2 py-px text-[11px] font-medium text-primary transition-colors hover:bg-accent hover:text-accent-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
        >
          {#if isExpanded}
            {t.changelog.dialogue.lessSpeakers}
          {:else}
            {formatMessage(t.changelog.dialogue.moreVoiceCues, {
              count: formatCount(hiddenCueCount),
            })}
          {/if}
        </button>
      {/if}
    </div>
  {:else}
    {const allChips = $derived(mergeEntrySpeakerChips(entry))}
    {#if allChips.length > 0}
      {const visibleChips = $derived(
        isExpanded ? allChips : allChips.slice(0, DEFAULT_VISIBLE_ENTRY_SPEAKERS),
      )}
      {const hiddenCount = $derived(Math.max(0, allChips.length - DEFAULT_VISIBLE_ENTRY_SPEAKERS))}
      <div
        lang={dataLang}
        class="flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground"
      >
        {#each visibleChips as chip (chip.name)}
          {#if chip.isMetadataFallback || (chip.addedCount === 0 && chip.modifiedCount === 0)}
            <span
              title={t.changelog.dialogue.metadataOnlyTooltip}
              class="rounded border border-warning-border/60 bg-warning/35 px-1.5 py-px text-foreground/90"
            >
              {chip.name}
            </span>
          {:else}
            {const chipHref = $derived(
              buildChangelogSpeakerTargetUrl({
                collectionId: entry.collection.collection_id,
                isBounded: entry.is_bounded,
                isNewCollection: entry.is_new_collection,
                speakerName: chip.name,
                addedCount: chip.addedCount,
                modifiedCount: chip.modifiedCount,
              }),
            )}
            {const chipTitle = $derived(
              entry.is_bounded
                ? entry.is_new_collection
                  ? t.changelog.dialogue.openSpeakerInCollection
                  : t.changelog.dialogue.openSpeakerChangesInCollection
                : t.changelog.dialogue.openSpeakerInTextChangelog,
            )}
            <AppLink
              href={chipHref}
              title={chipTitle}
              class="group inline-flex items-center gap-1 rounded border border-border-subtle bg-surface-subtle px-1.5 py-px text-foreground/90 transition-colors hover:border-primary/50 hover:bg-primary/10 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
            >
              <span>{chip.name}</span>
              {#if chip.addedCount > 0}
                <span class="font-mono text-diff-add-foreground tabular-nums">
                  +{formatCount(chip.addedCount)}
                </span>
              {/if}
              {#if chip.modifiedCount > 0}
                <span class="font-mono text-diff-mod-foreground tabular-nums">
                  ~{formatCount(chip.modifiedCount)}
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
        {#if hiddenCount > 0}
          <button
            type="button"
            aria-expanded={isExpanded}
            onclick={() => toggleEntrySpeakers(entry.collection.collection_id)}
            class="inline-flex items-center rounded-full border border-border-subtle bg-card px-2 py-px text-[11px] font-medium text-primary transition-colors hover:bg-accent hover:text-accent-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
          >
            {#if isExpanded}
              {t.changelog.dialogue.lessSpeakers}
            {:else}
              {formatMessage(t.changelog.dialogue.moreSpeakers, {
                count: formatCount(hiddenCount),
              })}
            {/if}
          </button>
        {/if}
      </div>
    {/if}
  {/if}
{/snippet}

<div {@attach breakdownScopeCleanup} class="flex flex-col gap-5">
  <div class="flex flex-col gap-3 rounded-xl border border-border bg-card p-3.5">
    <div class="flex flex-wrap items-center justify-between gap-2.5">
      <div
        role="tablist"
        aria-label={t.changelog.dialogue.viewsAriaLabel}
        class="inline-flex h-8 max-w-full items-center gap-0.5 overflow-x-auto rounded-lg border border-border bg-surface-subtle p-0.5"
      >
        {#each availableViews as viewId (viewId)}
          {const active = $derived(clState.view === viewId)}
          <button
            id={`dialogue-cl-tab-${viewId}`}
            type="button"
            role="tab"
            tabindex={active ? 0 : -1}
            aria-selected={active}
            aria-controls={`dialogue-cl-panel-${viewId}`}
            {@attach keepActiveTabVisible(active)}
            onkeydown={(event) => handleViewTabKeydown(event, viewId)}
            onclick={() => navigateChangelog({ view: viewId })}
            class={cn(
              "inline-flex h-full shrink-0 items-center gap-1 rounded-md px-2 text-xs whitespace-nowrap transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring sm:gap-1.5 sm:px-3",
              active
                ? "bg-primary font-semibold text-primary-foreground"
                : "text-muted-foreground hover:bg-muted hover:text-foreground",
            )}
          >
            {#if viewId === "collections"}
              <MessagesSquare class="size-3.5" aria-hidden="true" />
              <span>{t.changelog.dialogue.viewCollections}</span>
              <span class="font-mono text-[11px] opacity-80">
                {formatCount(totalCollectionCount)}
              </span>
            {:else if viewId === "speakers"}
              <Users class="size-3.5" aria-hidden="true" />
              <span>{t.changelog.dialogue.viewSpeakers}</span>
              <span class="font-mono text-[11px] opacity-80">
                {formatCount(addedSpeakers.length)}
              </span>
            {:else}
              <Volume2 class="size-3.5" aria-hidden="true" />
              <span>{t.changelog.dialogue.viewRedactedVoice}</span>
              <span class="font-mono text-[11px] opacity-80">
                {formatCount(redactedVoiceCues.length)}
              </span>
            {/if}
          </button>
        {/each}
      </div>

      <LocaleSwitcher
        locales={supportedLocales}
        value={clState.locale}
        onSelect={(loc) => navigateChangelog({ locale: loc })}
      />
    </div>

    <div class="flex flex-wrap items-center gap-2 border-t border-border-subtle pt-2.5">
      <div class="relative inline-flex items-center">
        <select
          aria-label={t.changelog.dialogue.allKinds}
          value={clState.kind ?? ""}
          onchange={(event) => {
            const val = (event.currentTarget.value || null) as CollectionKind | null;
            navigateChangelog({
              kind: val,
              quest_family: val !== null && val !== "quest" ? null : clState.quest_family,
              quest_tag: val !== null && val !== "quest" ? null : clState.quest_tag,
            });
          }}
          class="archival-select h-8 rounded-lg border border-input bg-card pr-7 pl-2.5 text-xs font-medium text-foreground transition-colors outline-none focus-visible:border-ring focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
        >
          <option value="">{t.changelog.dialogue.allKinds}</option>
          {#each COLLECTION_KINDS as kind (kind)}
            <option value={kind}>
              {formatOptionWithDetail(getCollectionKindLabel(kind, t), kind)}
            </option>
          {/each}
        </select>
        <ChevronDown
          class="pointer-events-none absolute right-2 size-3.5 text-muted-foreground"
          aria-hidden="true"
        />
      </div>

      {#if clState.kind === null || clState.kind === "quest"}
        <div class="relative inline-flex items-center">
          <select
            aria-label={t.changelog.dialogue.allFamilies}
            value={clState.quest_family ?? ""}
            onchange={(event) => {
              const val = (event.currentTarget.value || null) as QuestFamily | null;
              navigateChangelog({ quest_family: val });
            }}
            class="archival-select h-8 rounded-lg border border-input bg-card pr-7 pl-2.5 text-xs font-medium text-foreground transition-colors outline-none focus-visible:border-ring focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
          >
            <option value="">{t.changelog.dialogue.allFamilies}</option>
            {#each QUEST_FAMILIES as fam (fam)}
              <option value={fam}>
                {formatOptionWithDetail(getQuestFamilyLabel(fam, t), fam)}
              </option>
            {/each}
          </select>
          <ChevronDown
            class="pointer-events-none absolute right-2 size-3.5 text-muted-foreground"
            aria-hidden="true"
          />
        </div>

        {#if questTags.length > 0 || Boolean(clState.quest_tag)}
          {const activeTag = $derived(clState.quest_tag ?? null)}
          {const activeTagMissing = $derived(
            activeTag !== null && !questTags.some((item) => item.tag === activeTag),
          )}
          <div class="relative inline-flex max-w-full items-center">
            <select
              aria-label={t.changelog.dialogue.allTags}
              value={activeTag ?? ""}
              onchange={(event) => {
                const val = event.currentTarget.value || null;
                navigateChangelog({ quest_tag: val });
              }}
              class="archival-select h-8 max-w-full rounded-lg border border-input bg-card pr-7 pl-2.5 text-xs font-medium text-foreground transition-colors outline-none focus-visible:border-ring focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
            >
              <option value="">{t.changelog.dialogue.allTags}</option>
              {#if activeTagMissing && activeTag !== null}
                <option value={activeTag}>
                  {formatOptionWithDetail(getQuestTagLabel(activeTag, t), formatCount(0))}
                </option>
              {/if}
              {#each questTags as tagItem (tagItem.tag)}
                <option value={tagItem.tag}>
                  {formatOptionWithDetail(
                    getQuestTagLabel(tagItem.tag, t),
                    formatCount(tagItem.quest_count),
                  )}
                </option>
              {/each}
            </select>
            <ChevronDown
              class="pointer-events-none absolute right-2 size-3.5 text-muted-foreground"
              aria-hidden="true"
            />
          </div>
        {/if}
      {/if}

      {#if clState.view === "collections" && nonEmptySectionCount > 1}
        <div
          role="group"
          aria-label={t.changelog.dialogue.sectionFilterAriaLabel}
          class="flex flex-wrap items-center gap-1.5"
        >
          <button
            type="button"
            aria-pressed={effectiveSectionFilter === "all"}
            onclick={() => {
              sectionFilter = "all";
            }}
            class={cn(
              "inline-flex h-7 items-center rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
              effectiveSectionFilter === "all"
                ? "border-primary bg-primary text-primary-foreground"
                : "border-border bg-surface-subtle text-foreground hover:bg-muted",
            )}
          >
            {formatMessage(t.changelog.dialogue.sectionFilterAll, {
              count: formatCount(totalCollectionCount),
            })}
          </button>

          {#if updatedBoundedCount > 0}
            <button
              type="button"
              aria-pressed={effectiveSectionFilter === "updated"}
              onclick={() => {
                sectionFilter = "updated";
              }}
              class={cn(
                "inline-flex h-7 items-center rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                effectiveSectionFilter === "updated"
                  ? "border-diff-mod-border bg-diff-mod font-semibold text-diff-mod-foreground"
                  : "border-border bg-surface-subtle text-foreground hover:bg-muted",
              )}
            >
              {formatMessage(t.changelog.dialogue.sectionFilterUpdated, {
                count: formatCount(updatedBoundedCount),
              })}
            </button>
          {/if}

          {#if newBoundedCount > 0}
            <button
              type="button"
              aria-pressed={effectiveSectionFilter === "new"}
              onclick={() => {
                sectionFilter = "new";
              }}
              class={cn(
                "inline-flex h-7 items-center rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                effectiveSectionFilter === "new"
                  ? "border-diff-add-border bg-diff-add font-semibold text-diff-add-foreground"
                  : "border-border bg-surface-subtle text-foreground hover:bg-muted",
              )}
            >
              {formatMessage(t.changelog.dialogue.sectionFilterNew, {
                count: formatCount(newBoundedCount),
              })}
            </button>
          {/if}

          {#if unboundedPoolsCount > 0}
            <button
              type="button"
              aria-pressed={effectiveSectionFilter === "pools"}
              onclick={() => {
                sectionFilter = "pools";
              }}
              class={cn(
                "inline-flex h-7 items-center rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                effectiveSectionFilter === "pools"
                  ? "border-primary/50 bg-accent font-semibold text-accent-foreground"
                  : "border-border bg-surface-subtle text-foreground hover:bg-muted",
              )}
            >
              {formatMessage(t.changelog.dialogue.sectionFilterPools, {
                count: formatCount(unboundedPoolsCount),
              })}
            </button>
          {/if}
        </div>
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
      {#if totalCollectionCount === 0}
        <div
          class="flex flex-col items-center gap-2.5 rounded-xl border border-dashed border-border bg-card/50 px-6 py-10 text-center text-sm text-muted-foreground"
        >
          <p>{t.changelog.dialogue.emptyCollections}</p>
          {#if hasActiveCollectionFilters}
            <Button
              variant="outline"
              size="sm"
              onclick={() =>
                navigateChangelog({
                  kind: null,
                  quest_family: null,
                  quest_tag: null,
                })}
            >
              {t.dialogue.browse.clearFilters}
            </Button>
          {/if}
        </div>
      {:else}
        {#if showUpdatedSection}
          <section class="flex flex-col gap-3">
            <div class="flex items-center gap-2">
              <FileDiff class="size-4 text-diff-mod-foreground" aria-hidden="true" />
              <h2 class="text-base font-semibold tracking-tight">
                {t.changelog.dialogue.sectionUpdatedBounded}
              </h2>
              <Badge variant="secondary" class="font-mono">
                {formatCount(updatedBoundedCount)}
              </Badge>
            </div>

            <div
              class="flex flex-col divide-y divide-border-subtle overflow-hidden rounded-xl border border-border bg-card"
            >
              {#each grouped.updatedBounded as entry (entry.collection.collection_id)}
                {const coll = $derived(entry.collection)}
                {const hasReadableDiff = $derived(
                  entry.new_line_count > 0 || entry.modified_line_count > 0,
                )}
                <div
                  class="flex flex-col gap-2.5 px-4 py-3.5 sm:flex-row sm:items-center sm:justify-between"
                >
                  <div class="flex min-w-0 flex-col gap-1">
                    <div class="flex flex-wrap items-center gap-1.5">
                      {@render renderCollectionBadge(coll.quest_family, coll.kind)}
                      <AppLink
                        href={buildDialogueCollectionUrl(coll.collection_id, {
                          channel: clState.channel,
                          locale: clState.locale,
                          changes: hasReadableDiff,
                        })}
                        class="text-sm font-semibold text-foreground hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                      >
                        <span
                          lang={coll.title && coll.title.trim().length > 0 ? dataLang : undefined}
                        >
                          {getCollectionDisplayTitle(coll, t)}
                        </span>
                      </AppLink>
                      <code lang="en" class="font-mono text-[11px] text-muted-foreground">
                        {coll.collection_id}
                      </code>
                    </div>
                    {#if (coll.chapter_id !== null && coll.chapter_id !== undefined) || coll.quest_tag || (coll.series !== null && coll.series !== undefined && (coll.series_quest_count ?? 0) >= 2)}
                      <div class="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                        {#if coll.chapter_id !== null && coll.chapter_id !== undefined}
                          <AppLink
                            href={buildDialogueChapterUrl(
                              coll.chapter_id,
                              clState.locale,
                              clState.channel,
                            )}
                            class="w-fit hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                          >
                            <span lang={dataLang}>
                              {[coll.chapter_num, coll.chapter_title].filter(Boolean).join(" ")}
                            </span>
                          </AppLink>
                        {/if}
                        {@render renderSeriesPill(coll.series, coll.series_quest_count)}
                        {#if coll.quest_tag}
                          <AppLink
                            href={buildDialogueTagUrl(
                              coll.quest_tag,
                              clState.locale,
                              clState.channel,
                            )}
                            class="inline-flex items-center gap-1 rounded-full border border-border-subtle bg-surface-subtle px-2 py-px text-[11px] text-muted-foreground hover:border-primary/40 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                          >
                            <Tag class="size-3" aria-hidden="true" />
                            <span>{getQuestTagLabel(coll.quest_tag, t)}</span>
                          </AppLink>
                        {/if}
                      </div>
                    {/if}
                    {@render renderTopSpeakers(entry)}
                  </div>

                  <div class="flex shrink-0 flex-wrap items-center gap-2">
                    {@render renderCountPills(
                      entry.new_line_count,
                      entry.modified_line_count,
                      entry.redacted_line_count ?? 0,
                      entry.redacted_voiced_line_count ?? 0,
                    )}
                    {#if hasReadableDiff}
                      {@render renderDiffAction(
                        buildDialogueCollectionUrl(coll.collection_id, {
                          channel: clState.channel,
                          locale: clState.locale,
                          changes: true,
                        }),
                      )}
                    {:else}
                      {@render renderReaderAction(
                        buildDialogueCollectionUrl(coll.collection_id, {
                          channel: clState.channel,
                          locale: clState.locale,
                        }),
                      )}
                    {/if}
                  </div>
                </div>
              {/each}
            </div>
          </section>
        {/if}

        {#if showNewSection}
          <section class="flex flex-col gap-3">
            <div class="flex items-center gap-2">
              <Sparkles class="size-4 text-diff-add-foreground" aria-hidden="true" />
              <h2 class="text-base font-semibold tracking-tight">
                {t.changelog.dialogue.sectionNewBounded}
              </h2>
              <Badge variant="secondary" class="font-mono">
                {formatCount(newBoundedCount)}
              </Badge>
            </div>

            <div class="flex flex-col gap-3">
              {#each grouped.newChapterGroups as group (group.chapterId)}
                <div class="overflow-hidden rounded-xl border border-border bg-card">
                  <div
                    class="flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle bg-surface-subtle/70 px-4 py-2.5"
                  >
                    <div class="flex flex-wrap items-center gap-2">
                      <BookOpen class="size-4 text-primary" aria-hidden="true" />
                      {#if group.questFamily}
                        <Badge variant="secondary" class="font-mono" lang="en">
                          {group.questFamily}
                        </Badge>
                      {/if}
                      <AppLink
                        href={buildDialogueChapterUrl(
                          group.chapterId,
                          clState.locale,
                          clState.channel,
                        )}
                        class="text-sm font-semibold text-foreground hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                      >
                        <span lang={group.chapterNum || group.chapterTitle ? dataLang : undefined}>
                          {[group.chapterNum, group.chapterTitle].filter(Boolean).join(" ") ||
                            formatMessage(t.dialogue.browse.untitledChapter, {
                              id: group.chapterId,
                            })}
                        </span>
                      </AppLink>
                    </div>
                    <span class="text-xs text-muted-foreground">
                      {formatGroupSummary(
                        group.entries.length,
                        group.totalNewLines,
                        group.totalRedactedLines,
                        t.changelog.dialogue.chapterQuestsSummary,
                      )}
                    </span>
                  </div>

                  <div class="flex flex-col divide-y divide-border-subtle">
                    {#each group.entries as entry (entry.collection.collection_id)}
                      {const coll = $derived(entry.collection)}
                      <div
                        class="flex flex-col gap-2 px-4 py-3 sm:flex-row sm:items-center sm:justify-between"
                      >
                        <div class="flex min-w-0 flex-col gap-1">
                          <div class="flex flex-wrap items-center gap-2">
                            <AppLink
                              href={buildDialogueCollectionUrl(coll.collection_id, {
                                channel: clState.channel,
                                locale: clState.locale,
                              })}
                              class="text-sm font-medium text-foreground hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                            >
                              <span
                                lang={coll.title && coll.title.trim().length > 0
                                  ? dataLang
                                  : undefined}
                              >
                                {getCollectionDisplayTitle(coll, t)}
                              </span>
                            </AppLink>
                            <code lang="en" class="font-mono text-[11px] text-muted-foreground">
                              {coll.collection_id}
                            </code>
                            {@render renderSeriesPill(coll.series, coll.series_quest_count)}
                            {#if coll.quest_tag}
                              <AppLink
                                href={buildDialogueTagUrl(
                                  coll.quest_tag,
                                  clState.locale,
                                  clState.channel,
                                )}
                                class="inline-flex items-center gap-1 rounded-full border border-border-subtle bg-surface-subtle px-2 py-px text-[11px] text-muted-foreground hover:border-primary/40 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                              >
                                <Tag class="size-3" aria-hidden="true" />
                                <span>{getQuestTagLabel(coll.quest_tag, t)}</span>
                              </AppLink>
                            {/if}
                          </div>
                          {@render renderTopSpeakers(entry)}
                        </div>
                        <div class="flex shrink-0 items-center gap-2">
                          {@render renderCountPills(
                            entry.new_line_count,
                            entry.modified_line_count,
                            entry.redacted_line_count ?? 0,
                            entry.redacted_voiced_line_count ?? 0,
                          )}
                          {@render renderReaderAction(
                            buildDialogueCollectionUrl(coll.collection_id, {
                              channel: clState.channel,
                              locale: clState.locale,
                            }),
                          )}
                        </div>
                      </div>
                    {/each}
                  </div>
                </div>
              {/each}

              {#each grouped.newTagGroups as tagGroup (tagGroup.tag)}
                <div class="overflow-hidden rounded-xl border border-border bg-card">
                  <div
                    class="flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle bg-surface-subtle/70 px-4 py-2.5"
                  >
                    <div class="flex flex-wrap items-center gap-2">
                      <Tag class="size-4 text-primary" aria-hidden="true" />
                      <AppLink
                        href={buildDialogueTagUrl(tagGroup.tag, clState.locale, clState.channel)}
                        class="text-sm font-semibold text-foreground hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                      >
                        <span>{getQuestTagLabel(tagGroup.tag, t)}</span>
                      </AppLink>
                      <code lang="en" class="font-mono text-[11px] text-muted-foreground">
                        {tagGroup.tag}
                      </code>
                    </div>
                    <span class="text-xs text-muted-foreground">
                      {formatGroupSummary(
                        tagGroup.entries.length,
                        tagGroup.totalNewLines,
                        tagGroup.totalRedactedLines,
                        t.changelog.dialogue.tagQuestsSummary,
                      )}
                    </span>
                  </div>

                  <div class="flex flex-col divide-y divide-border-subtle">
                    {#each tagGroup.entries as entry (entry.collection.collection_id)}
                      {const coll = $derived(entry.collection)}
                      <div
                        class="flex flex-col gap-2 px-4 py-3 sm:flex-row sm:items-center sm:justify-between"
                      >
                        <div class="flex min-w-0 flex-col gap-1">
                          <div class="flex flex-wrap items-center gap-1.5">
                            {@render renderCollectionBadge(coll.quest_family, coll.kind)}
                            <AppLink
                              href={buildDialogueCollectionUrl(coll.collection_id, {
                                channel: clState.channel,
                                locale: clState.locale,
                              })}
                              class="text-sm font-medium text-foreground hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                            >
                              <span
                                lang={coll.title && coll.title.trim().length > 0
                                  ? dataLang
                                  : undefined}
                              >
                                {getCollectionDisplayTitle(coll, t)}
                              </span>
                            </AppLink>
                            <code lang="en" class="font-mono text-[11px] text-muted-foreground">
                              {coll.collection_id}
                            </code>
                            {@render renderSeriesPill(coll.series, coll.series_quest_count)}
                          </div>
                          {@render renderTopSpeakers(entry)}
                        </div>
                        <div class="flex shrink-0 items-center gap-2">
                          {@render renderCountPills(
                            entry.new_line_count,
                            entry.modified_line_count,
                            entry.redacted_line_count ?? 0,
                            entry.redacted_voiced_line_count ?? 0,
                          )}
                          {@render renderReaderAction(
                            buildDialogueCollectionUrl(coll.collection_id, {
                              channel: clState.channel,
                              locale: clState.locale,
                            }),
                          )}
                        </div>
                      </div>
                    {/each}
                  </div>
                </div>
              {/each}

              {#if grouped.newStandalone.length > 0}
                <div class="overflow-hidden rounded-xl border border-border bg-card">
                  <div
                    class="border-b border-border-subtle bg-surface-subtle/70 px-4 py-2 text-xs font-semibold text-muted-foreground"
                  >
                    {t.changelog.dialogue.standaloneNew}
                  </div>
                  <div class="flex flex-col divide-y divide-border-subtle">
                    {#each grouped.newStandalone as entry (entry.collection.collection_id)}
                      {const coll = $derived(entry.collection)}
                      <div
                        class="flex flex-col gap-2 px-4 py-3 sm:flex-row sm:items-center sm:justify-between"
                      >
                        <div class="flex min-w-0 flex-col gap-1">
                          <div class="flex flex-wrap items-center gap-1.5">
                            {@render renderCollectionBadge(coll.quest_family, coll.kind)}
                            <AppLink
                              href={buildDialogueCollectionUrl(coll.collection_id, {
                                channel: clState.channel,
                                locale: clState.locale,
                              })}
                              class="text-sm font-medium text-foreground hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                            >
                              <span
                                lang={coll.title && coll.title.trim().length > 0
                                  ? dataLang
                                  : undefined}
                              >
                                {getCollectionDisplayTitle(coll, t)}
                              </span>
                            </AppLink>
                            <code lang="en" class="font-mono text-[11px] text-muted-foreground">
                              {coll.collection_id}
                            </code>
                            {@render renderSeriesPill(coll.series, coll.series_quest_count)}
                          </div>
                          {@render renderTopSpeakers(entry)}
                        </div>
                        <div class="flex shrink-0 items-center gap-2">
                          {@render renderCountPills(
                            entry.new_line_count,
                            entry.modified_line_count,
                            entry.redacted_line_count ?? 0,
                            entry.redacted_voiced_line_count ?? 0,
                          )}
                          {@render renderReaderAction(
                            buildDialogueCollectionUrl(coll.collection_id, {
                              channel: clState.channel,
                              locale: clState.locale,
                            }),
                          )}
                        </div>
                      </div>
                    {/each}
                  </div>
                </div>
              {/if}
            </div>
          </section>
        {/if}

        {#if showPoolsSection}
          <section class="flex flex-col gap-3">
            <div class="flex items-center gap-2">
              <Globe class="size-4 text-primary" aria-hidden="true" />
              <h2 class="text-base font-semibold tracking-tight">
                {t.changelog.dialogue.sectionUnboundedPools}
              </h2>
              <Badge variant="secondary" class="font-mono">
                {formatCount(unboundedPoolsCount)}
              </Badge>
            </div>

            <div
              class="flex flex-col divide-y divide-border-subtle overflow-hidden rounded-xl border border-border bg-card"
            >
              {#each grouped.unboundedPools as entry (entry.collection.collection_id)}
                {const coll = $derived(entry.collection)}
                {const hasReadableDiff = $derived(
                  entry.new_line_count > 0 || entry.modified_line_count > 0,
                )}
                <div
                  class="flex flex-col gap-2.5 px-4 py-3.5 sm:flex-row sm:items-center sm:justify-between"
                >
                  <div class="flex min-w-0 flex-col gap-1">
                    <div class="flex flex-wrap items-center gap-2">
                      <AppLink
                        href={buildDialogueCollectionUrl(coll.collection_id, {
                          channel: clState.channel,
                          locale: clState.locale,
                          changes: hasReadableDiff,
                        })}
                        class="text-sm font-semibold text-foreground hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                      >
                        {getPoolLabel(coll.collection_id, t)}
                      </AppLink>
                      <code
                        lang="en"
                        class="rounded border border-border-subtle bg-surface-subtle px-1.5 py-px font-mono text-[11px] text-muted-foreground"
                      >
                        {coll.collection_id}
                      </code>
                    </div>
                    {@render renderTopSpeakers(entry)}
                  </div>

                  <div class="flex shrink-0 flex-wrap items-center gap-2">
                    {@render renderCountPills(
                      entry.new_line_count,
                      entry.modified_line_count,
                      entry.redacted_line_count ?? 0,
                      entry.redacted_voiced_line_count ?? 0,
                    )}
                    {#if hasReadableDiff}
                      {@render renderDiffAction(
                        buildDialogueCollectionUrl(coll.collection_id, {
                          channel: clState.channel,
                          locale: clState.locale,
                          changes: true,
                        }),
                      )}
                    {/if}
                    {@render renderPoolAction(
                      buildDialogueCollectionUrl(coll.collection_id, {
                        channel: clState.channel,
                        locale: clState.locale,
                      }),
                    )}
                  </div>
                </div>
              {/each}
            </div>
          </section>
        {/if}
      {/if}
    </div>
  {:else if clState.view === "redacted_voice"}
    <div
      id="dialogue-cl-panel-redacted_voice"
      role="tabpanel"
      aria-labelledby="dialogue-cl-tab-redacted_voice"
      class="flex flex-col gap-3"
    >
      <div
        class="flex items-start gap-2 rounded-lg border border-border-subtle bg-surface-subtle/60 px-3 py-2 text-xs text-muted-foreground"
      >
        <Volume2 class="mt-0.5 size-3.5 shrink-0 text-primary" aria-hidden="true" />
        <p>{t.changelog.dialogue.redactedVoiceNote}</p>
      </div>

      <div class="flex flex-wrap items-center justify-between gap-2">
        <span class="text-xs text-muted-foreground">
          {formatMessage(t.changelog.dialogue.redactedVoiceRankSummary, {
            shown: formatCount(filteredVoiceCues.length),
            total: formatCount(rankedVoiceCues.length),
          })}
        </span>
        <SearchInput
          bind:value={voiceCueSearch}
          placeholder={t.changelog.dialogue.redactedVoiceFilterPlaceholder}
          ariaLabel={t.changelog.dialogue.redactedVoiceFilterPlaceholder}
          surface="card"
          class="w-full sm:w-80"
        />
      </div>

      {#if filteredVoiceCues.length === 0}
        <div
          class="flex flex-col items-center gap-2.5 rounded-xl border border-dashed border-border bg-card/50 px-6 py-10 text-center text-sm text-muted-foreground"
        >
          <p>{t.changelog.dialogue.emptyRedactedVoice}</p>
          {#if voiceCueSearch.trim().length > 0}
            <Button
              variant="outline"
              size="sm"
              onclick={() => {
                voiceCueSearch = "";
              }}
            >
              {t.dialogue.browse.clearFilters}
            </Button>
          {:else if hasActiveCollectionFilters}
            <Button
              variant="outline"
              size="sm"
              onclick={() =>
                navigateChangelog({
                  kind: null,
                  quest_family: null,
                  quest_tag: null,
                })}
            >
              {t.dialogue.browse.clearFilters}
            </Button>
          {/if}
        </div>
      {:else}
        <div
          class="flex flex-col divide-y divide-border-subtle overflow-hidden rounded-xl border border-border bg-card"
        >
          {#each filteredVoiceCues as ranked, rowIdx (ranked.key)}
            {const cue = $derived(ranked.cue)}
            {const isExpanded = $derived(expandedVoiceCue === ranked.key)}
            {const cacheKey = $derived(voiceBreakdownCacheKey(ranked.key))}
            {const items = $derived(voiceBreakdownCache[cacheKey] ?? null)}
            {const isLoading = $derived(voiceBreakdownLoadingKey === cacheKey)}
            {const isError = $derived(voiceBreakdownErrorKey === cacheKey)}
            {const barPct = $derived(
              Math.max(
                2,
                Math.min(100, Math.round((cue.voiced_line_count / maxVoiceCueLines) * 100)),
              ),
            )}

            <div class={cn("flex flex-col", rowIdx >= 20 ? "leaderboard-row-deferred" : "")}>
              <div
                class="flex flex-col gap-2 px-4 py-3 transition-colors hover:bg-surface-subtle/50"
              >
                <div class="flex items-center justify-between gap-3">
                  <button
                    type="button"
                    aria-expanded={isExpanded}
                    title={isExpanded
                      ? t.changelog.dialogue.collapseRedactedVoiceCollections
                      : t.changelog.dialogue.expandRedactedVoiceCollections}
                    onclick={() => void toggleVoiceCueBreakdown(cue)}
                    class="flex min-w-0 flex-1 items-center gap-2.5 text-left focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
                  >
                    <span class="w-8 shrink-0 font-mono text-xs text-muted-foreground">
                      #{ranked.rank}
                    </span>
                    <code
                      lang="en"
                      title={cue.sample_file}
                      class="truncate font-mono text-sm font-semibold text-foreground"
                    >
                      {ranked.label}
                    </code>
                    {#if isExpanded}
                      <ChevronUp class="size-3.5 shrink-0 text-primary" aria-hidden="true" />
                    {:else}
                      <ChevronDown
                        class="size-3.5 shrink-0 text-muted-foreground"
                        aria-hidden="true"
                      />
                    {/if}
                  </button>

                  <div class="flex shrink-0 items-center gap-2">
                    <span class="text-xs text-muted-foreground tabular-nums">
                      {formatMessage(t.changelog.dialogue.redactedVoiceCollectionsCount, {
                        count: formatCount(cue.collection_count),
                      })}
                    </span>
                    <span
                      class="inline-flex shrink-0 items-center gap-1 rounded-full border border-primary/30 bg-primary/10 px-2.5 py-0.5 font-mono text-xs font-semibold text-primary tabular-nums"
                    >
                      <Volume2 class="size-3 shrink-0" aria-hidden="true" />
                      <span>{formatCount(cue.voiced_line_count)}</span>
                    </span>
                  </div>
                </div>

                <div class="h-1.5 w-full overflow-hidden rounded-full bg-surface-subtle">
                  <div
                    class="h-full w-[var(--bar-w)] rounded-full bg-primary/80"
                    style:--bar-w={`${barPct}%`}
                  ></div>
                </div>
              </div>

              {#if isExpanded}
                <div class="border-t border-border-subtle bg-surface-subtle/60 px-4 py-3">
                  <div class="mb-2.5 flex flex-wrap items-center justify-between gap-2">
                    <span class="text-xs font-semibold text-foreground">
                      {t.changelog.dialogue.redactedVoiceCollectionsHeading}
                    </span>
                  </div>

                  {#if isLoading}
                    <div class="flex items-center gap-2 py-3 text-xs text-muted-foreground">
                      <LoaderCircle class="size-3.5 animate-spin" aria-hidden="true" />
                      <span>{t.changelog.dialogue.loadingSpeakerCollections}</span>
                    </div>
                  {:else if isError}
                    <div class="flex items-center gap-2 py-2 text-xs text-diff-del-foreground">
                      <span>{t.changelog.dialogue.errorSpeakerCollections}</span>
                      <Button
                        variant="outline"
                        size="xs"
                        onclick={() => void loadVoiceCueBreakdown(cue)}
                      >
                        <RotateCw class="size-3" aria-hidden="true" />
                        <span>{t.controls.retry}</span>
                      </Button>
                    </div>
                  {:else if items !== null}
                    <ul class="flex flex-col gap-1.5">
                      {#each items as item (item.collection_id)}
                        {const targetHref = $derived(
                          buildDialogueCollectionUrl(item.collection_id, {
                            channel: clState.channel,
                            locale: clState.locale,
                            cue: item.is_bounded ? ranked.label : null,
                            view: item.is_bounded ? undefined : "redacted",
                          }),
                        )}
                        <li
                          class="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border-subtle bg-card px-3 py-2 text-xs"
                        >
                          <div class="flex min-w-0 flex-wrap items-center gap-1.5">
                            {@render renderCollectionBadge(item.quest_family, item.kind)}
                            <AppLink
                              href={targetHref}
                              class="font-medium text-foreground hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                            >
                              <span
                                lang={item.is_bounded && item.title && item.title.trim().length > 0
                                  ? dataLang
                                  : undefined}
                              >
                                {collectionTitleForBreakdown(item)}
                              </span>
                            </AppLink>
                            {#if item.chapter_title}
                              <span lang={dataLang} class="text-muted-foreground">
                                · {[item.chapter_num, item.chapter_title].filter(Boolean).join(" ")}
                              </span>
                            {/if}
                          </div>

                          <div class="flex shrink-0 flex-wrap items-center gap-2">
                            {@render renderCountPills(
                              0,
                              0,
                              item.redacted_line_count ?? 0,
                              item.voiced_line_count ?? 0,
                            )}
                            {#if item.is_bounded}
                              {@render renderReaderAction(
                                targetHref,
                                t.changelog.dialogue.openCueInCollection,
                              )}
                            {:else}
                              {@render renderPoolAction(targetHref)}
                            {/if}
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
  {:else}
    <div
      id="dialogue-cl-panel-speakers"
      role="tabpanel"
      aria-labelledby="dialogue-cl-tab-speakers"
      class="flex flex-col gap-3"
    >
      <div class="flex flex-wrap items-center justify-between gap-2">
        <span class="text-xs text-muted-foreground">
          {formatMessage(t.changelog.dialogue.speakerRankSummary, {
            shown: formatCount(filteredSpeakers.length),
            total: formatCount(rankedSpeakers.length),
          })}
        </span>
        <SearchInput
          bind:value={speakerSearch}
          placeholder={t.changelog.dialogue.speakerFilterPlaceholder}
          ariaLabel={t.changelog.dialogue.speakerFilterPlaceholder}
          surface="card"
          class="w-full sm:w-80"
        />
      </div>

      {#if filteredSpeakers.length === 0}
        <div
          class="flex flex-col items-center gap-2.5 rounded-xl border border-dashed border-border bg-card/50 px-6 py-10 text-center text-sm text-muted-foreground"
        >
          <p>{t.changelog.dialogue.emptySpeakers}</p>
          {#if speakerSearch.trim().length > 0}
            <Button
              variant="outline"
              size="sm"
              onclick={() => {
                speakerSearch = "";
              }}
            >
              {t.dialogue.browse.clearFilters}
            </Button>
          {/if}
        </div>
      {:else}
        <div
          class="flex flex-col divide-y divide-border-subtle overflow-hidden rounded-xl border border-border bg-card"
        >
          {#each filteredSpeakers as ranked, rowIdx (ranked.speaker.name)}
            {const sp = $derived(ranked.speaker)}
            {const isExpanded = $derived(expandedSpeaker === sp.name)}
            {const key = $derived(breakdownCacheKey(sp.name))}
            {const items = $derived(breakdownCache[key] ?? null)}
            {const isLoading = $derived(breakdownLoadingKey === key)}
            {const isError = $derived(breakdownErrorKey === key)}
            {const overrides = $derived(sp.override_variants ?? [])}
            {const titles = $derived(sp.title_variants ?? [])}
            {const voicedNewLines = $derived(sp.new_voiced_line_count ?? 0)}
            {const barPercents = $derived(
              computeSpeakerVoicedBarPercents(
                sp.new_line_count,
                voicedNewLines,
                maxSpeakerNewLines,
              ),
            )}

            <div class={cn("flex flex-col", rowIdx >= 20 ? "leaderboard-row-deferred" : "")}>
              <div
                class="flex flex-col gap-2 px-4 py-3 transition-colors hover:bg-surface-subtle/50"
              >
                <div class="flex items-center justify-between gap-3">
                  <button
                    type="button"
                    aria-expanded={isExpanded}
                    title={isExpanded
                      ? t.changelog.dialogue.collapseSpeakerCollections
                      : t.changelog.dialogue.expandSpeakerCollections}
                    onclick={() => void toggleSpeakerBreakdown(sp.name)}
                    class="flex min-w-0 flex-1 items-center gap-2.5 text-left focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
                  >
                    {#if ranked.rank !== null}
                      <span class="w-8 shrink-0 font-mono text-xs text-muted-foreground">
                        #{ranked.rank}
                      </span>
                    {/if}
                    <span lang={dataLang} class="truncate text-sm font-semibold text-foreground">
                      {sp.name}
                    </span>
                    {#if isExpanded}
                      <ChevronUp class="size-3.5 shrink-0 text-primary" aria-hidden="true" />
                    {:else}
                      <ChevronDown
                        class="size-3.5 shrink-0 text-muted-foreground"
                        aria-hidden="true"
                      />
                    {/if}
                  </button>

                  {#if ranked.isMetadataOnly}
                    <span
                      title={t.changelog.dialogue.metadataOnlyTooltip}
                      class="shrink-0 rounded-full border border-warning-border/80 bg-warning/70 px-2 py-0.5 text-[11px] font-medium text-warning-foreground"
                    >
                      {t.changelog.dialogue.metadataOnlyBadge}
                    </span>
                  {:else}
                    <div class="flex shrink-0 items-center gap-2">
                      {#if voicedNewLines > 0}
                        <span
                          title={t.dialogue.voice.scriptedTooltip}
                          class="inline-flex items-center gap-1 font-mono text-xs text-muted-foreground tabular-nums"
                        >
                          <Volume2 class="size-3 shrink-0 opacity-80" aria-hidden="true" />
                          <span>{formatCount(voicedNewLines)}</span>
                          <span class="sr-only">{t.dialogue.voice.voicedLinesSr}</span>
                        </span>
                      {/if}
                      <span
                        class="shrink-0 rounded-full border border-diff-add-border bg-diff-add px-2.5 py-0.5 font-mono text-xs font-semibold text-diff-add-foreground tabular-nums"
                      >
                        +{formatCount(sp.new_line_count)}
                      </span>
                    </div>
                  {/if}
                </div>

                {#if !ranked.isMetadataOnly}
                  <div class="h-1.5 w-full overflow-hidden rounded-full bg-surface-subtle">
                    <div
                      class="flex h-full w-[var(--bar-w)] overflow-hidden rounded-full bg-primary/25"
                      style:--bar-w={`${barPercents.totalPct}%`}
                    >
                      {#if barPercents.voicedOfBarPct > 0}
                        <div
                          class="h-full w-[var(--voiced-w)] bg-primary/80"
                          style:--voiced-w={`${barPercents.voicedOfBarPct}%`}
                        ></div>
                      {/if}
                    </div>
                  </div>
                {/if}

                {#if overrides.length > 0 || titles.length > 0}
                  <div
                    lang={dataLang}
                    class="flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground"
                  >
                    {#each overrides as ov (ov.name)}
                      <span
                        class="rounded border border-border-subtle bg-surface-subtle px-1.5 py-px"
                      >
                        → {ov.name} <span class="font-mono opacity-75">({ov.line_count})</span>
                      </span>
                    {/each}
                    {#each titles as tl (tl.name)}
                      <span class="rounded border border-border-subtle bg-card px-1.5 py-px">
                        {formatTitleVariant(tl.name)}
                        <span class="font-mono opacity-75">({tl.line_count})</span>
                      </span>
                    {/each}
                  </div>
                {/if}
              </div>

              {#if isExpanded}
                <div class="border-t border-border-subtle bg-surface-subtle/60 px-4 py-3">
                  <div class="mb-2.5 flex flex-wrap items-center justify-between gap-2">
                    <span class="text-xs font-semibold text-foreground">
                      {t.changelog.dialogue.speakerCollectionsHeading}
                    </span>
                  </div>

                  {#if isLoading}
                    <div class="flex items-center gap-2 py-3 text-xs text-muted-foreground">
                      <LoaderCircle class="size-3.5 animate-spin" aria-hidden="true" />
                      <span>{t.changelog.dialogue.loadingSpeakerCollections}</span>
                    </div>
                  {:else if isError}
                    <div class="flex items-center gap-2 py-2 text-xs text-diff-del-foreground">
                      <span>{t.changelog.dialogue.errorSpeakerCollections}</span>
                      <Button
                        variant="outline"
                        size="xs"
                        onclick={() => void loadSpeakerBreakdown(sp.name)}
                      >
                        <RotateCw class="size-3" aria-hidden="true" />
                        <span>{t.controls.retry}</span>
                      </Button>
                    </div>
                  {:else if items !== null}
                    <ul class="flex flex-col gap-1.5">
                      {#each items as item (item.collection_id)}
                        {const itemNewCount = $derived(item.new_line_count ?? 0)}
                        {const itemModCount = $derived(item.modified_line_count ?? 0)}
                        {const itemHasReadableLines = $derived(
                          itemNewCount > 0 || itemModCount > 0,
                        )}
                        {const itemVoicedNewLines = $derived(item.new_voiced_line_count ?? 0)}
                        {const itemTargetHref = $derived(
                          buildChangelogSpeakerTargetUrl({
                            collectionId: item.collection_id,
                            isBounded: item.is_bounded,
                            isNewCollection: Boolean(item.is_new_collection),
                            speakerName: sp.name,
                            addedCount: itemNewCount,
                            modifiedCount: itemModCount,
                          }),
                        )}
                        <li
                          class="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border-subtle bg-card px-3 py-2 text-xs"
                        >
                          <div class="flex min-w-0 flex-wrap items-center gap-1.5">
                            {@render renderCollectionBadge(item.quest_family, item.kind)}
                            <AppLink
                              href={itemTargetHref}
                              class="font-medium text-foreground hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                            >
                              <span
                                lang={item.is_bounded && item.title && item.title.trim().length > 0
                                  ? dataLang
                                  : undefined}
                              >
                                {collectionTitleForBreakdown(item)}
                              </span>
                            </AppLink>
                            {#if item.chapter_title}
                              <span lang={dataLang} class="text-muted-foreground">
                                · {[item.chapter_num, item.chapter_title].filter(Boolean).join(" ")}
                              </span>
                            {/if}
                          </div>

                          <div class="flex shrink-0 flex-wrap items-center gap-2">
                            {#if itemVoicedNewLines > 0}
                              <span
                                title={t.dialogue.voice.scriptedTooltip}
                                class="inline-flex items-center gap-0.5 font-mono text-[11px] text-muted-foreground tabular-nums"
                              >
                                <Volume2 class="size-3 shrink-0 opacity-80" aria-hidden="true" />
                                <span>{formatCount(itemVoicedNewLines)}</span>
                                <span class="sr-only">{t.dialogue.voice.voicedLinesSr}</span>
                              </span>
                            {/if}
                            {@render renderCountPills(
                              itemNewCount,
                              itemModCount,
                              item.redacted_line_count ?? 0,
                            )}
                            {#if item.is_bounded}
                              {@render renderReaderAction(
                                itemTargetHref,
                                itemHasReadableLines
                                  ? item.is_new_collection
                                    ? t.changelog.dialogue.openSpeakerInCollection
                                    : t.changelog.dialogue.openSpeakerChangesInCollection
                                  : t.changelog.dialogue.openReader,
                              )}
                            {:else if itemHasReadableLines}
                              {@render renderTextChangelogAction(
                                itemTargetHref,
                                t.changelog.dialogue.openSpeakerInTextChangelog,
                              )}
                            {:else}
                              {@render renderPoolAction(itemTargetHref)}
                            {/if}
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
