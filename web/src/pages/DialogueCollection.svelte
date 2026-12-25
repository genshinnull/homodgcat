<script lang="ts" module>
  import type { FlatScriptLine } from "@/lib/dialogue-script.ts";

  export type SpeakerToggleOrigin = "cast-sidebar" | "cast-drawer" | "inline-popover" | "chip";

  export interface SpeakerMatchAnchor {
    readonly convKey: string;
    readonly nodeId: number;
  }

  export interface SpeakerToggleTransition {
    readonly nextSpeakers: readonly string[];
    readonly isFirstHighlight: boolean;
    readonly shouldAutoScroll: boolean;
    readonly shouldCloseMobileDrawer: boolean;
    readonly shouldSyncMatchToAnchor: boolean;
    readonly removedSpeaker: string | null;
  }

  export function resolveSpeakerToggleTransition(
    currentSpeakers: readonly string[],
    speakerName: string,
    origin: SpeakerToggleOrigin,
  ): SpeakerToggleTransition {
    if (currentSpeakers.includes(speakerName)) {
      return {
        nextSpeakers: currentSpeakers.filter((sp) => sp !== speakerName),
        isFirstHighlight: false,
        shouldAutoScroll: false,
        shouldCloseMobileDrawer: false,
        shouldSyncMatchToAnchor: false,
        removedSpeaker: speakerName,
      };
    }
    const nextSpeakers = [...currentSpeakers, speakerName];
    const isFirstHighlight = currentSpeakers.length === 0 && nextSpeakers.length === 1;
    const isCastPanel = origin === "cast-sidebar" || origin === "cast-drawer";
    return {
      nextSpeakers,
      isFirstHighlight,
      shouldAutoScroll: isFirstHighlight && isCastPanel,
      shouldCloseMobileDrawer: isFirstHighlight && origin === "cast-drawer",
      shouldSyncMatchToAnchor: isFirstHighlight && origin === "inline-popover",
      removedSpeaker: null,
    };
  }

  export type ChangeJumpTarget =
    | { readonly kind: "line"; readonly convKey: string; readonly nodeId: number }
    | { readonly kind: "subtitle"; readonly domId: string };

  export interface SpeakerChangeLandingTarget {
    readonly matchIdx: number;
    readonly changeIdx: number | null;
    readonly match: FlatScriptLine;
  }

  export function resolveSpeakerChangeLandingTarget(
    speakerMatches: readonly FlatScriptLine[],
    changeTargets: readonly ChangeJumpTarget[],
  ): SpeakerChangeLandingTarget | null {
    if (speakerMatches.length === 0) {
      return null;
    }
    const changedIdx = speakerMatches.findIndex((item) => item.changeKind !== null);
    const matchIdx = changedIdx >= 0 ? changedIdx : 0;
    const match = speakerMatches[matchIdx]!;
    let changeIdx: number | null = null;
    if (changedIdx >= 0) {
      const found = changeTargets.findIndex(
        (target) =>
          target.kind === "line" &&
          target.convKey === match.convKey &&
          target.nodeId === match.nodeId,
      );
      if (found >= 0) {
        changeIdx = found;
      }
    }
    return { matchIdx, changeIdx, match };
  }

  export function resolveSpeakerMatchIndex(
    matches: readonly Pick<FlatScriptLine, "convKey" | "nodeId">[],
    anchor: SpeakerMatchAnchor | null | undefined,
  ): number {
    if (anchor === null || anchor === undefined || matches.length === 0) {
      return 0;
    }
    const idx = matches.findIndex(
      (item) => item.convKey === anchor.convKey && item.nodeId === anchor.nodeId,
    );
    return idx >= 0 ? idx : 0;
  }
</script>

<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import ArrowDown from "@lucide/svelte/icons/arrow-down";
  import ArrowLeft from "@lucide/svelte/icons/arrow-left";
  import ArrowRight from "@lucide/svelte/icons/arrow-right";
  import Calendar from "@lucide/svelte/icons/calendar";
  import Check from "@lucide/svelte/icons/check";
  import ChevronLeft from "@lucide/svelte/icons/chevron-left";
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import CircleX from "@lucide/svelte/icons/circle-x";
  import Clock from "@lucide/svelte/icons/clock";
  import Copy from "@lucide/svelte/icons/copy";
  import EyeOff from "@lucide/svelte/icons/eye-off";
  import FileDiff from "@lucide/svelte/icons/file-diff";
  import Film from "@lucide/svelte/icons/film";
  import Hash from "@lucide/svelte/icons/hash";
  import Layers from "@lucide/svelte/icons/layers";
  import Link2 from "@lucide/svelte/icons/link-2";
  import PanelRightOpen from "@lucide/svelte/icons/panel-right-open";
  import Search from "@lucide/svelte/icons/search";
  import Tag from "@lucide/svelte/icons/tag";
  import Volume2 from "@lucide/svelte/icons/volume-2";
  import X from "@lucide/svelte/icons/x";
  import { onDestroy, tick, untrack } from "svelte";
  import type { Attachment } from "svelte/attachments";

  import AppShell from "@/components/AppShell.svelte";
  import BoundedNavPanel from "@/components/dialogue/BoundedNavPanel.svelte";
  import PlayscriptConversation from "@/components/dialogue/PlayscriptConversation.svelte";
  import PoolSpeakersPanel from "@/components/dialogue/PoolSpeakersPanel.svelte";
  import RedactedTalksSection from "@/components/dialogue/RedactedTalksSection.svelte";
  import SpeakerActionPopover, {
    type SpeakerMenuTarget,
  } from "@/components/dialogue/SpeakerActionPopover.svelte";
  import VerticalMinimap from "@/components/dialogue/VerticalMinimap.svelte";
  import VoiceRefsPopover, {
    type VoiceMenuController,
  } from "@/components/dialogue/VoiceRefsPopover.svelte";
  import DiffView from "@/components/search/DiffView.svelte";
  import KeyHistoryDrawer, {
    type HistoryTarget,
  } from "@/components/search/KeyHistoryDrawer.svelte";
  import PaginationBar from "@/components/search/PaginationBar.svelte";
  import {
    AppLink,
    DiffViewToggle,
    LocaleSwitcher,
    SecondaryLocaleToggle,
    type DiffViewMode,
  } from "@/components/shared";
  import { Badge } from "@/components/ui/badge";
  import { Button } from "@/components/ui/button";
  import type {
    ConversationView,
    DialogueCollectionPageProps,
    RedactedTalkView,
    SubtitleView,
  } from "@/generated/types";
  import {
    assignSpeakerColors,
    assignVoiceCueColors,
    buildMinimapModel,
    buildRedactedMinimapModel,
    buildSpeakerSparklines,
    DEFAULT_REDACTED_AUTO_EXPAND_LIMIT,
    findDuplicateConversationNodeIds,
    flattenBoundedScript,
    flattenRedactedScript,
    formatVoiceCueLabel,
    interleaveSubquestContent,
    redactedTalkMatchesAnyVoiceCue,
    redactedTalkMatchesVoiceCue,
    resolveLineChangeKind,
    resolveSubtitleChangeKind,
    resolveVoiceCueParam,
    scrollElementIntoViewAsync,
    shouldInitiallyExpandRedactedTalk,
    voiceCueKey,
    type CoalescedSubquestStep,
    type FlatRedactedLine,
    type MinimapLineEntry,
  } from "@/lib/dialogue-script.ts";
  import {
    buildDialogueActivityUrl,
    buildDialogueChapterUrl,
    buildDialogueCollectionUrl,
    buildDialogueConversationUrl,
    buildDialogueIndexUrl,
    buildDialogueSeriesUrl,
    buildDialogueTagUrl,
    getCollectionDisplayTitle,
    getCollectionKindLabel,
    getParentTabForCollection,
    getPoolDescription,
    getQuestTagLabel,
    hasCollectionChangelogUpdates,
    resolveFullConvKey,
    resolvePoolEmptyState,
    shouldResetPoolPageOnViewSwitch,
    type DialogueCollectionView,
  } from "@/lib/dialogue-url.ts";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import {
    buildTextSearchUrl,
    createDefaultSearchState,
    type Channel,
    type Locale,
  } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";
  import { VoiceAudioController } from "@/lib/voice-audio.svelte.ts";

  let {
    bundle,
    supported_locales,
    versions,
    state: queryState,
    detail,
    bounded_content,
    pool_page,
    pool_window,
    redacted_page = null,
    error,
    voice_config = null,
    voice_audio = {},
  }: DialogueCollectionPageProps = $props();

  const collection = $derived(detail.collection);
  const collectionId = $derived(collection.collection_id);
  const channel = $derived<Channel>(queryState.channel);
  const locale = $derived<Locale>(queryState.locale);
  const secondaryLocale = $derived<Locale | null>(queryState.secondary_locale);
  const counterpartLocale = $derived<Locale>(locale === "CHS" ? "EN" : "CHS");
  const primaryLang = $derived(locale === "CHS" ? "zh-Hans" : "en");
  const secondaryLang = $derived(secondaryLocale === "CHS" ? "zh-Hans" : "en");
  const channelVersion = $derived(channel === "BETA" ? bundle.latest_beta : bundle.latest_rel);
  const redactedLineCount = $derived(collection.redacted_line_count ?? 0);
  const activeView = $derived<DialogueCollectionView>(
    !detail.is_bounded && queryState.view === "redacted" && redactedLineCount > 0
      ? "redacted"
      : "conversations",
  );
  const redactedTalkCount = $derived(detail.redacted_talk_count ?? redacted_page?.total_talks ?? 0);
  const lineCount = $derived(collection.line_count ?? 0);
  const voicedLineCount = $derived(detail.voiced_line_count ?? 0);
  const redactedVoicedLineCount = $derived(detail.redacted_voiced_line_count ?? 0);
  const redactedUnvoicedLineCount = $derived(
    Math.max(0, redactedLineCount - redactedVoicedLineCount),
  );
  const redactedVoiceCues = $derived(detail.redacted_voice_cues ?? []);
  const isFullyRedacted = $derived(redactedLineCount > 0 && lineCount === 0);
  const hasRedactedVoiceCues = $derived(detail.is_bounded && redactedVoiceCues.length > 0);
  const isRedactedVoiceMode = $derived(
    detail.is_bounded && isFullyRedacted && redactedVoiceCues.length > 0,
  );
  const hasSearchableContent = $derived(lineCount > 0 || (detail.subtitle_count ?? 0) > 0);

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const numberFormatter = $derived(new Intl.NumberFormat(uiLang));

  const urlSpeaker = $derived(queryState.speaker);
  const urlCue = $derived(queryState.cue ?? null);
  const urlChanges = $derived(queryState.changes);
  const urlConv = $derived(queryState.conv);
  const urlNode = $derived(queryState.node);

  let showTechIds = $state(false);
  let diffDisplayMode = $state<DiffViewMode>("diff");
  let desktopPanelOpen = $derived(secondaryLocale === null);
  let mobilePanelOpen = $state(false);
  let selectedSpeakers = $derived.by<string[]>(() => {
    void channel;
    void collectionId;
    void locale;
    return urlSpeaker ? [urlSpeaker] : [];
  });
  let selectedVoiceCues = $derived.by<string[]>(() => {
    void channel;
    void collectionId;
    const targetCue = urlCue;
    const cues = untrack(() => redactedVoiceCues);
    const resolved = resolveVoiceCueParam(cues, targetCue);
    return resolved !== null ? [resolved] : [];
  });
  let hoveredSpeaker = $state<string | null>(null);
  let hoveredVoiceCue = $state<string | null>(null);
  let filterMatchingConvs = $derived.by(() => {
    void channel;
    void collectionId;
    void locale;
    return false;
  });
  let filterChangedConvs = $derived.by(() => {
    void channel;
    void collectionId;
    void urlChanges;
    return false;
  });
  let activeSpeakerMatchIdx = $derived.by(() => {
    void selectedSpeakers;
    return 0;
  });
  let activeVoiceCueMatchIdx = $derived.by(() => {
    void selectedVoiceCues;
    return 0;
  });
  let activeChangeIdx = $derived.by(() => {
    void channel;
    void collectionId;
    void urlChanges;
    return 0;
  });
  type HighlightSource = "hash" | "speaker" | "change" | "jump" | null;
  let highlightedLineKey = $derived.by<string | null>(() => {
    void channel;
    void collectionId;
    void locale;
    return null;
  });
  let highlightedLineSpeaker = $derived.by<string | null>(() => {
    void channel;
    void collectionId;
    void locale;
    return null;
  });
  let highlightedRedactedKey = $derived.by<string | null>(() => {
    void channel;
    void collectionId;
    void locale;
    return null;
  });
  let highlightedRedactedCueKey = $derived.by<string | null>(() => {
    void channel;
    void collectionId;
    void locale;
    return null;
  });
  let highlightedSubtitleId = $derived.by<string | null>(() => {
    void channel;
    void collectionId;
    void locale;
    return null;
  });
  let highlightSource = $derived.by<HighlightSource>(() => {
    void channel;
    void collectionId;
    void locale;
    return null;
  });
  let historyTarget = $state<HistoryTarget | null>(null);
  let copiedId = $state<string | null>(null);
  let liveAnnouncement = $state("");
  let poolJumpInput = $derived(urlNode !== null ? String(urlNode) : "");
  let poolJumpError = $derived.by<string | null>(() => {
    void channel;
    void collectionId;
    void urlNode;
    return null;
  });
  let scriptContainer = $state<HTMLElement | null>(null);
  let speakerPopover = $state<SpeakerActionPopover | null>(null);
  let voicePopover = $state<VoiceRefsPopover | null>(null);

  let copyTimer: ReturnType<typeof setTimeout> | null = null;
  let scrollOpId = 0;
  let speakerToggleOpId = 0;
  let lastLandedKey: string | null = null;
  let lastVoiceScopeKey: string | null = null;
  let destroyed = false;

  const voicePlayer = new VoiceAudioController({
    getVoiceConfig: () => voice_config,
    getVoiceAudio: () => voice_audio,
    getLocale: () => locale,
  });

  $effect(() => {
    const scopeKey = `${channel}:${collectionId}:${activeView}:${queryState.page}:${queryState.node ?? ""}`;
    if (lastVoiceScopeKey !== null && lastVoiceScopeKey !== scopeKey) {
      voicePlayer.stop();
    }
    lastVoiceScopeKey = scopeKey;
  });

  onDestroy(() => {
    destroyed = true;
    voicePlayer.dispose();
    if (copyTimer !== null) {
      clearTimeout(copyTimer);
      copyTimer = null;
    }
  });

  const displayTitle = $derived(getCollectionDisplayTitle(collection, t));
  const poolDescription = $derived(detail.is_bounded ? null : getPoolDescription(collectionId, t));
  const canToggleChanges = $derived(
    hasCollectionChangelogUpdates(detail, secondaryLocale !== null),
  );
  const changesSummaryText = $derived.by(() => {
    const parts: string[] = [];
    const primaryNew = detail.changelog_new_line_count ?? 0;
    const secondaryNew =
      secondaryLocale !== null ? (detail.secondary_changelog_new_line_count ?? 0) : 0;
    if (primaryNew > 0) {
      parts.push(
        formatMessage(t.changelog.dialogue.addedLinesShort, {
          count: numberFormatter.format(primaryNew),
        }),
      );
    } else if (secondaryNew > 0 && secondaryLocale !== null) {
      const secNewText = formatMessage(t.changelog.dialogue.addedLinesShort, {
        count: numberFormatter.format(secondaryNew),
      });
      parts.push(`${secondaryLocale} ${secNewText}`);
    }
    const primaryMod = detail.changelog_modified_line_count ?? 0;
    const secondaryMod =
      secondaryLocale !== null ? (detail.secondary_changelog_modified_line_count ?? 0) : 0;
    if (primaryMod > 0) {
      parts.push(
        formatMessage(t.changelog.dialogue.modifiedLinesShort, {
          count: numberFormatter.format(primaryMod),
        }),
      );
    }
    if (secondaryMod > 0 && secondaryLocale !== null) {
      const secText = formatMessage(t.changelog.dialogue.modifiedLinesShort, {
        count: numberFormatter.format(secondaryMod),
      });
      parts.push(`${secondaryLocale} ${secText}`);
    }
    return parts.join(" · ");
  });
  const counterpartNewCount = $derived(detail.counterpart_changelog_new_line_count ?? 0);
  const counterpartModCount = $derived(detail.counterpart_changelog_modified_line_count ?? 0);
  const counterpartHasChanges = $derived(
    detail.counterpart_locale !== null &&
      detail.counterpart_locale !== undefined &&
      counterpartNewCount + counterpartModCount > 0,
  );
  const counterpartSummaryText = $derived.by(() => {
    const parts: string[] = [];
    if (counterpartNewCount > 0) {
      parts.push(
        formatMessage(t.changelog.dialogue.addedLinesShort, {
          count: numberFormatter.format(counterpartNewCount),
        }),
      );
    }
    if (counterpartModCount > 0) {
      parts.push(
        formatMessage(t.changelog.dialogue.modifiedLinesShort, {
          count: numberFormatter.format(counterpartModCount),
        }),
      );
    }
    return parts.join(" · ");
  });

  const flattened = $derived(
    bounded_content !== null ? flattenBoundedScript(bounded_content) : null,
  );
  const flattenedRedacted = $derived(
    bounded_content !== null && redactedLineCount > 0
      ? flattenRedactedScript(bounded_content, flattened?.steps ?? [])
      : null,
  );
  const allBoundedRedactedTalks = $derived.by<readonly RedactedTalkView[]>(() => {
    if (bounded_content === null) {
      return [];
    }
    if (bounded_content.content_kind === "quest") {
      const out: RedactedTalkView[] = [];
      for (const step of flattened?.steps ?? []) {
        out.push(...step.redactedTalks);
      }
      out.push(...(bounded_content.unattached_redacted_talks ?? []));
      return out;
    }
    return bounded_content.redacted_talks ?? [];
  });
  const boundedRedactedSignature = $derived(
    allBoundedRedactedTalks.map((talk) => talk.redacted_talk_id).join(","),
  );
  let openRedactedTalkIds = $derived.by<readonly number[]>(() => {
    void boundedRedactedSignature;
    return untrack(() =>
      allBoundedRedactedTalks
        .filter((talk) =>
          shouldInitiallyExpandRedactedTalk(
            talk,
            allBoundedRedactedTalks.length,
            DEFAULT_REDACTED_AUTO_EXPAND_LIMIT,
          ),
        )
        .map((talk) => talk.redacted_talk_id),
    );
  });
  const openRedactedTalkIdSet = $derived(new Set(openRedactedTalkIds));
  const selectedVoiceCueSet = $derived(new Set(selectedVoiceCues));
  const voiceCueLabelByKey = $derived<ReadonlyMap<string, string>>(
    new Map(redactedVoiceCues.map((cue) => [voiceCueKey(cue), formatVoiceCueLabel(cue)] as const)),
  );
  const voiceCueColors = $derived(
    assignVoiceCueColors(redactedVoiceCues, selectedVoiceCues, hoveredVoiceCue),
  );
  const voiceCueSparklines = $derived(
    flattenedRedacted !== null
      ? buildSpeakerSparklines(flattenedRedacted.lines.length, flattenedRedacted.cueLineIndices)
      : new Map<string, readonly number[]>(),
  );
  const visibleRedactedTalkIds = $derived.by<ReadonlySet<number>>(() => {
    if (!isRedactedVoiceMode && (filterMatchingConvs || filterChangedConvs)) {
      return new Set<number>();
    }
    const ids: number[] = [];
    for (const talk of allBoundedRedactedTalks) {
      if (
        !isRedactedVoiceMode ||
        !filterMatchingConvs ||
        selectedVoiceCueSet.size === 0 ||
        redactedTalkMatchesAnyVoiceCue(talk, selectedVoiceCueSet)
      ) {
        ids.push(talk.redacted_talk_id);
      }
    }
    return new Set(ids);
  });
  const visibleBoundedRedactedTalks = $derived(
    allBoundedRedactedTalks.filter((talk) => visibleRedactedTalkIds.has(talk.redacted_talk_id)),
  );
  const openVisibleRedactedCount = $derived(
    visibleBoundedRedactedTalks.filter((talk) => openRedactedTalkIdSet.has(talk.redacted_talk_id))
      .length,
  );
  const allVisibleRedactedExpanded = $derived(
    visibleBoundedRedactedTalks.length > 0 &&
      openVisibleRedactedCount === visibleBoundedRedactedTalks.length,
  );
  const visibleRedactedLines = $derived<readonly FlatRedactedLine[]>(
    flattenedRedacted !== null
      ? flattenedRedacted.lines.filter((line) => visibleRedactedTalkIds.has(line.redactedTalkId))
      : [],
  );
  const redactedMinimapModel = $derived(
    buildRedactedMinimapModel(
      visibleRedactedLines,
      voiceCueColors,
      selectedVoiceCueSet,
      hoveredVoiceCue,
    ),
  );
  const visibleVoiceCueMatches = $derived<readonly FlatRedactedLine[]>(
    selectedVoiceCueSet.size > 0
      ? visibleRedactedLines.filter((line) =>
          line.cueKeys.some((key) => selectedVoiceCueSet.has(key)),
        )
      : [],
  );
  const safeVoiceCueMatchIdx = $derived(
    visibleVoiceCueMatches.length > 0
      ? Math.min(activeVoiceCueMatchIdx, visibleVoiceCueMatches.length - 1)
      : 0,
  );
  const effectiveHighlightedRedactedKey = $derived(
    highlightSource === "speaker" &&
      (selectedVoiceCues.length === 0 ||
        (highlightedRedactedCueKey !== null && !selectedVoiceCueSet.has(highlightedRedactedCueKey)))
      ? null
      : highlightedRedactedKey,
  );
  const duplicateNodeIds = $derived<ReadonlySet<number>>(
    flattened?.duplicateNodeIds ?? new Set<number>(),
  );
  const selectedSpeakerSet = $derived(new Set(selectedSpeakers));
  const speakers = $derived(detail.speakers ?? []);
  const speakerColors = $derived(assignSpeakerColors(speakers, selectedSpeakers, hoveredSpeaker));
  const effectiveHighlightedLineKey = $derived(
    highlightSource === "speaker" &&
      (selectedSpeakers.length === 0 ||
        (highlightedLineSpeaker !== null && !selectedSpeakerSet.has(highlightedLineSpeaker)))
      ? null
      : highlightSource === "change" && !urlChanges
        ? null
        : highlightedLineKey,
  );
  const effectiveHighlightedSubtitleId = $derived(
    highlightSource === "change" && !urlChanges ? null : highlightedSubtitleId,
  );
  const sparklines = $derived(
    flattened !== null
      ? buildSpeakerSparklines(flattened.lines.length, flattened.speakerLineIndices)
      : new Map<string, readonly number[]>(),
  );

  function conversationMatchesFilters(conv: ConversationView): boolean {
    const lines = conv.lines ?? [];
    if (filterMatchingConvs && selectedSpeakerSet.size > 0) {
      const hasSpeaker = lines.some(
        (line) =>
          line.speaker_name !== null &&
          line.speaker_name !== undefined &&
          selectedSpeakerSet.has(line.speaker_name),
      );
      if (!hasSpeaker) {
        return false;
      }
    }
    if (filterChangedConvs && queryState.changes) {
      const hasChange = lines.some((line) => resolveLineChangeKind(line) !== null);
      if (!hasChange) {
        return false;
      }
    }
    return true;
  }

  const visibleConvKeys = $derived.by<ReadonlySet<string>>(() => {
    const keys: string[] = [];
    if (bounded_content === null) {
      return new Set<string>();
    }
    if (bounded_content.content_kind === "quest") {
      for (const step of flattened?.steps ?? []) {
        for (const conv of step.conversations) {
          if (conversationMatchesFilters(conv)) {
            keys.push(conv.conversation_key);
          }
        }
      }
      for (const conv of bounded_content.unattached_conversations ?? []) {
        if (conversationMatchesFilters(conv)) {
          keys.push(conv.conversation_key);
        }
      }
    } else {
      for (const conv of bounded_content.conversations ?? []) {
        if (conversationMatchesFilters(conv)) {
          keys.push(conv.conversation_key);
        }
      }
    }
    return new Set(keys);
  });

  const visibleLines = $derived<readonly FlatScriptLine[]>(
    flattened !== null ? flattened.lines.filter((item) => visibleConvKeys.has(item.convKey)) : [],
  );

  const minimapModel = $derived(
    buildMinimapModel(
      visibleLines,
      speakerColors,
      selectedSpeakerSet,
      hoveredSpeaker,
      queryState.changes,
    ),
  );

  const visibleSpeakerMatches = $derived<readonly FlatScriptLine[]>(
    selectedSpeakerSet.size > 0
      ? visibleLines.filter(
          (item) =>
            item.line.speaker_name !== null &&
            item.line.speaker_name !== undefined &&
            selectedSpeakerSet.has(item.line.speaker_name),
        )
      : [],
  );

  const visibleChangedLines = $derived<readonly FlatScriptLine[]>(
    queryState.changes ? visibleLines.filter((item) => item.changeKind !== null) : [],
  );

  const visibleChangeTargets = $derived.by<readonly ChangeJumpTarget[]>(() => {
    if (!queryState.changes) {
      return [];
    }
    const targets: ChangeJumpTarget[] = visibleChangedLines.map((item) => ({
      kind: "line",
      convKey: item.convKey,
      nodeId: item.nodeId,
    }));
    if (!(filterMatchingConvs && selectedSpeakerSet.size > 0)) {
      for (const sub of flattened?.changedSubtitles ?? []) {
        targets.push({ kind: "subtitle", domId: sub.domId });
      }
    }
    return targets;
  });

  const safeSpeakerMatchIdx = $derived(
    visibleSpeakerMatches.length > 0
      ? Math.min(activeSpeakerMatchIdx, visibleSpeakerMatches.length - 1)
      : 0,
  );
  const safeChangeIdx = $derived(
    visibleChangeTargets.length > 0
      ? Math.min(activeChangeIdx, visibleChangeTargets.length - 1)
      : 0,
  );

  const unattachedSummary = $derived(flattened?.unattachedSummary ?? null);
  const hasBoundedNav = $derived(
    speakers.length > 0 ||
      isRedactedVoiceMode ||
      (flattened?.outline.length ?? 0) > 0 ||
      unattachedSummary !== null,
  );
  const hasAnyNavPanel = $derived(
    detail.is_bounded ? hasBoundedNav : (detail.speaker_count ?? 0) > 0,
  );
  const navPanelCount = $derived(
    isRedactedVoiceMode ? redactedVoiceCues.length : (detail.speaker_count ?? speakers.length),
  );
  const activeMinimapModel = $derived(isRedactedVoiceMode ? redactedMinimapModel : minimapModel);
  const activeMinimapLines = $derived<readonly MinimapLineEntry[]>(
    isRedactedVoiceMode ? visibleRedactedLines : visibleLines,
  );

  const targetVisibleIndex = $derived.by<number | null>(() => {
    if (isRedactedVoiceMode) {
      if (effectiveHighlightedRedactedKey === null || visibleRedactedLines.length === 0) {
        return null;
      }
      const idx = visibleRedactedLines.findIndex(
        (item) => item.domKey === effectiveHighlightedRedactedKey,
      );
      return idx >= 0 ? idx : null;
    }
    if (effectiveHighlightedLineKey === null || visibleLines.length === 0) {
      return null;
    }
    const idx = visibleLines.findIndex(
      (item) => `${item.convKey}#${item.nodeId}` === effectiveHighlightedLineKey,
    );
    return idx >= 0 ? idx : null;
  });

  const poolConversations = $derived<readonly ConversationView[]>(
    pool_window !== null ? (pool_window.conversations ?? []) : (pool_page?.conversations ?? []),
  );
  const poolRedactedTalks = $derived<readonly RedactedTalkView[]>(redacted_page?.talks ?? []);
  let activeVoiceCueKey = $derived.by<string | null>(() => {
    void channel;
    void collectionId;
    void activeView;
    void queryState.page;
    return null;
  });
  const activeVoiceCue = $derived(
    activeVoiceCueKey === null
      ? null
      : (redactedVoiceCues.find(
          (cue) => `${cue.voice_dir}:${cue.voice_token}` === activeVoiceCueKey,
        ) ?? null),
  );
  const visiblePoolRedactedTalks = $derived<readonly RedactedTalkView[]>(
    activeVoiceCue === null
      ? poolRedactedTalks
      : poolRedactedTalks.filter((talk) => redactedTalkMatchesVoiceCue(talk, activeVoiceCue)),
  );
  const resetPoolPageOnViewSwitch = $derived(
    shouldResetPoolPageOnViewSwitch(
      detail.is_bounded,
      activeView === "conversations" && queryState.changes,
      queryState.node,
    ),
  );
  const poolEmptyState = $derived(
    resolvePoolEmptyState({
      visibleConversations: poolConversations.length,
      poolPage: pool_page,
      hasPoolWindow: pool_window !== null,
      changes: queryState.changes,
      page: queryState.page,
    }),
  );

  const poolDuplicateNodeIds = $derived<ReadonlySet<number>>(
    findDuplicateConversationNodeIds(poolConversations),
  );

  const poolEarlierHref = $derived.by<string | null>(() => {
    if (pool_window === null || pool_window.start_seq_idx <= 0) {
      return null;
    }
    if (collection.kind !== "talk_type" && queryState.radius > 0) {
      const first = pool_window.conversations?.[0]?.lines?.[0];
      if (first) {
        return buildDialogueCollectionUrl(collectionId, {
          channel,
          locale,
          secondaryLocale,
          changes: queryState.changes,
          node: first.dialog_node_id,
          radius: queryState.radius,
          hash: `node-${first.dialog_node_id}`,
        });
      }
    }
    const targetPage = Math.floor((pool_window.start_seq_idx - 1) / queryState.limit) + 1;
    return buildDialogueCollectionUrl(collectionId, {
      channel,
      locale,
      secondaryLocale,
      changes: queryState.changes,
      page: targetPage,
      limit: queryState.limit,
    });
  });

  const poolLaterHref = $derived.by<string | null>(() => {
    if (pool_window === null || pool_window.end_seq_idx + 1 >= pool_window.total_conversations) {
      return null;
    }
    if (collection.kind !== "talk_type" && queryState.radius > 0) {
      const last = pool_window.conversations?.at(-1)?.lines?.[0];
      if (last) {
        return buildDialogueCollectionUrl(collectionId, {
          channel,
          locale,
          secondaryLocale,
          changes: queryState.changes,
          node: last.dialog_node_id,
          radius: queryState.radius,
          hash: `node-${last.dialog_node_id}`,
        });
      }
    }
    const targetPage = Math.floor((pool_window.end_seq_idx + 1) / queryState.limit) + 1;
    return buildDialogueCollectionUrl(collectionId, {
      channel,
      locale,
      secondaryLocale,
      changes: queryState.changes,
      page: targetPage,
      limit: queryState.limit,
    });
  });

  const localizedPoolError = $derived.by<string | null>(() => {
    if (poolJumpError !== null) {
      return poolJumpError;
    }
    if (error === null) {
      return null;
    }
    if (!detail.is_bounded && queryState.node !== null && pool_window === null) {
      return formatMessage(t.dialogue.reader.poolNodeNotFound, { node: queryState.node });
    }
    return error;
  });

  function subtitleMatchesFilters(sub: SubtitleView): boolean {
    if (filterMatchingConvs && selectedSpeakerSet.size > 0) {
      return false;
    }
    if (filterChangedConvs && queryState.changes) {
      return resolveSubtitleChangeKind(sub) !== null;
    }
    return true;
  }

  const collectionSearchUrl = $derived(
    buildTextSearchUrl(
      createDefaultSearchState({
        channel,
        locale,
        collection_id: collectionId,
      }),
    ),
  );

  const rootDialogueHref = $derived(buildDialogueIndexUrl({ channel, locale }));

  const parentTab = $derived(getParentTabForCollection(collectionId, collection.kind));

  const parentTabHref = $derived(
    buildDialogueIndexUrl({
      channel,
      tab: parentTab.tab,
      sub: parentTab.sub,
      locale,
    }),
  );

  function findLineElement(convKey: string | null, nodeId: number): HTMLElement | null {
    if (typeof document === "undefined") {
      return null;
    }
    const root: HTMLElement | Document = scriptContainer ?? document;
    if (convKey !== null) {
      const exact = root.querySelector<HTMLElement>(
        `[data-conv-key="${CSS.escape(convKey)}"][data-node-id="${nodeId}"]`,
      );
      if (exact !== null) {
        return exact;
      }
    }
    return root.querySelector<HTMLElement>(`[data-node-id="${nodeId}"]`);
  }

  function clearHighlight(expectedSource?: HighlightSource): void {
    if (expectedSource !== undefined && highlightSource !== expectedSource) {
      return;
    }
    highlightedLineKey = null;
    highlightedLineSpeaker = null;
    highlightedRedactedKey = null;
    highlightedRedactedCueKey = null;
    highlightedSubtitleId = null;
    highlightSource = null;
  }

  function handleRedactedTalkToggle(talkId: number, isOpen: boolean): void {
    if (openRedactedTalkIdSet.has(talkId) === isOpen) {
      return;
    }
    openRedactedTalkIds = isOpen
      ? [...openRedactedTalkIds, talkId]
      : openRedactedTalkIds.filter((id) => id !== talkId);
  }

  function toggleAllBoundedRedactedTalks(): void {
    if (allVisibleRedactedExpanded) {
      const visibleIds = new Set(visibleBoundedRedactedTalks.map((talk) => talk.redacted_talk_id));
      openRedactedTalkIds = openRedactedTalkIds.filter((id) => !visibleIds.has(id));
      return;
    }
    openRedactedTalkIds = [
      ...new Set([
        ...openRedactedTalkIds,
        ...visibleBoundedRedactedTalks.map((talk) => talk.redacted_talk_id),
      ]),
    ];
  }

  async function scrollToRedactedLine(
    line: FlatRedactedLine,
    options: {
      readonly highlight?: boolean;
      readonly focus?: boolean;
      readonly source?: HighlightSource;
      readonly cueKey?: string | null;
      readonly autoOpen?: boolean;
    } = {},
  ): Promise<void> {
    const highlight = options.highlight ?? true;
    const shouldFocus = options.focus ?? false;
    const autoOpen = options.autoOpen ?? true;
    const opId = ++scrollOpId;

    let needsTick = false;
    if (filterMatchingConvs && !visibleRedactedTalkIds.has(line.redactedTalkId)) {
      filterMatchingConvs = false;
      needsTick = true;
    }
    if (filterChangedConvs && !visibleRedactedTalkIds.has(line.redactedTalkId)) {
      filterChangedConvs = false;
      needsTick = true;
    }
    const talkIsOpen = openRedactedTalkIdSet.has(line.redactedTalkId);
    if (autoOpen && !talkIsOpen) {
      openRedactedTalkIds = [...openRedactedTalkIds, line.redactedTalkId];
      needsTick = true;
    }
    if (needsTick) {
      await tick();
    }
    if (typeof document === "undefined" || opId !== scrollOpId) {
      return;
    }
    const root: HTMLElement | Document = scriptContainer ?? document;
    const selector =
      autoOpen || talkIsOpen
        ? `[data-redacted-dom-key="${CSS.escape(line.domKey)}"]`
        : `[data-redacted-talk-details="${line.redactedTalkId}"]`;
    const el = root.querySelector<HTMLElement>(selector);
    if (el === null || opId !== scrollOpId) {
      return;
    }
    if (highlight) {
      highlightedLineKey = null;
      highlightedLineSpeaker = null;
      highlightedSubtitleId = null;
      highlightedRedactedKey = line.domKey;
      highlightedRedactedCueKey = options.cueKey ?? line.primaryCueKey;
      highlightSource = options.source ?? null;
      liveAnnouncement = formatMessage(t.dialogue.reader.targetNodeHighlighted, {
        node: line.nodeId,
      });
    }
    await scrollElementIntoViewAsync(el, { behavior: "smooth", block: "center" });
    if (opId !== scrollOpId) {
      return;
    }
    if (shouldFocus) {
      el.focus({ preventScroll: true });
    }
  }

  async function toggleVoiceCueSelection(
    cueKey: string,
    origin: SpeakerToggleOrigin,
    anchorDomKey?: string | null,
  ): Promise<void> {
    const toggleOpId = ++speakerToggleOpId;
    const transition = resolveSpeakerToggleTransition(selectedVoiceCues, cueKey, origin);
    selectedVoiceCues = [...transition.nextSpeakers];

    if (transition.removedSpeaker !== null) {
      if (selectedVoiceCues.length === 0) {
        filterMatchingConvs = false;
      }
      if (
        highlightSource === "speaker" &&
        (selectedVoiceCues.length === 0 || highlightedRedactedCueKey === transition.removedSpeaker)
      ) {
        clearHighlight("speaker");
      }
      activeVoiceCueMatchIdx = 0;
      return;
    }

    if (transition.shouldSyncMatchToAnchor) {
      const matchIdx =
        anchorDomKey !== null && anchorDomKey !== undefined
          ? visibleVoiceCueMatches.findIndex((item) => item.domKey === anchorDomKey)
          : -1;
      activeVoiceCueMatchIdx = matchIdx >= 0 ? matchIdx : 0;
      return;
    }

    activeVoiceCueMatchIdx = 0;

    if (transition.shouldCloseMobileDrawer) {
      hoveredVoiceCue = null;
      mobilePanelOpen = false;
    }

    if (!transition.shouldAutoScroll) {
      return;
    }

    await tick();
    if (destroyed || toggleOpId !== speakerToggleOpId || !selectedVoiceCueSet.has(cueKey)) {
      return;
    }
    const firstHit = visibleVoiceCueMatches[0];
    if (firstHit === undefined) {
      return;
    }
    await scrollToRedactedLine(firstHit, {
      highlight: true,
      focus: false,
      source: "speaker",
      cueKey,
    });
  }

  function stepVoiceCueMatch(delta: -1 | 1): void {
    if (visibleVoiceCueMatches.length === 0) {
      return;
    }
    const nextIdx =
      (safeVoiceCueMatchIdx + delta + visibleVoiceCueMatches.length) %
      visibleVoiceCueMatches.length;
    activeVoiceCueMatchIdx = nextIdx;
    const item = visibleVoiceCueMatches[nextIdx]!;
    void scrollToRedactedLine(item, {
      highlight: true,
      focus: false,
      source: "speaker",
      cueKey: item.cueKeys.find((key) => selectedVoiceCueSet.has(key)) ?? item.primaryCueKey,
    });
  }

  async function scrollToLine(
    convKey: string | null,
    nodeId: number,
    options: {
      readonly highlight?: boolean;
      readonly focus?: boolean;
      readonly source?: HighlightSource;
      readonly speakerName?: string | null;
    } = {},
  ): Promise<void> {
    const highlight = options.highlight ?? true;
    const shouldFocus = options.focus ?? false;
    const opId = ++scrollOpId;

    if (detail.is_bounded && (filterMatchingConvs || filterChangedConvs)) {
      const visibleHit = visibleLines.some(
        (item) => item.nodeId === nodeId && (convKey === null || item.convKey === convKey),
      );
      if (!visibleHit) {
        filterMatchingConvs = false;
        filterChangedConvs = false;
        await tick();
      }
    }

    const el = findLineElement(convKey, nodeId);
    if (el === null || opId !== scrollOpId) {
      return;
    }
    const resolvedConvKey = el.dataset.convKey ?? convKey;
    if (highlight && resolvedConvKey) {
      highlightedSubtitleId = null;
      highlightedLineKey = `${resolvedConvKey}#${nodeId}`;
      highlightedLineSpeaker = options.speakerName ?? null;
      highlightSource = options.source ?? null;
      liveAnnouncement = formatMessage(t.dialogue.reader.targetNodeHighlighted, { node: nodeId });
    }
    await scrollElementIntoViewAsync(el, { behavior: "smooth", block: "center" });
    if (opId !== scrollOpId) {
      return;
    }
    if (shouldFocus) {
      el.focus({ preventScroll: true });
    }
  }

  async function scrollToSubtitle(
    subtitleDomId: string,
    source: HighlightSource = "hash",
  ): Promise<void> {
    const opId = ++scrollOpId;
    if (typeof document === "undefined") {
      return;
    }
    const el = document.getElementById(subtitleDomId);
    if (el === null) {
      return;
    }
    highlightedLineKey = null;
    highlightedLineSpeaker = null;
    highlightedSubtitleId = subtitleDomId;
    highlightSource = source;
    await scrollElementIntoViewAsync(el, { behavior: "smooth", block: "center" });
    if (opId !== scrollOpId) {
      return;
    }
    el.focus({ preventScroll: true });
  }

  async function scrollToSubquest(subquestId: number): Promise<boolean> {
    const opId = ++scrollOpId;
    await tick();
    if (typeof document === "undefined" || opId !== scrollOpId) {
      return false;
    }
    const targetId = flattened?.subquestIdToAnchorId.get(subquestId);
    if (targetId === undefined) {
      return false;
    }
    let el = document.getElementById(`subquest-${targetId}`);
    if (el === null && (filterMatchingConvs || filterChangedConvs)) {
      filterMatchingConvs = false;
      filterChangedConvs = false;
      await tick();
      if (opId !== scrollOpId) {
        return false;
      }
      el = document.getElementById(`subquest-${targetId}`);
    }
    if (el === null) {
      return false;
    }
    await scrollElementIntoViewAsync(el, { behavior: "smooth", block: "start" });
    if (opId !== scrollOpId) {
      return false;
    }
    el.focus({ preventScroll: true });
    return true;
  }

  async function scrollToUnattached(): Promise<boolean> {
    const opId = ++scrollOpId;
    await tick();
    if (typeof document === "undefined" || opId !== scrollOpId) {
      return false;
    }
    let el = document.getElementById("unattached-conversations");
    if (el === null && (filterMatchingConvs || filterChangedConvs)) {
      filterMatchingConvs = false;
      filterChangedConvs = false;
      await tick();
      if (opId !== scrollOpId) {
        return false;
      }
      el = document.getElementById("unattached-conversations");
    }
    if (el === null) {
      return false;
    }
    await scrollElementIntoViewAsync(el, { behavior: "smooth", block: "start" });
    if (opId !== scrollOpId) {
      return false;
    }
    el.focus({ preventScroll: true });
    return true;
  }

  async function applyHashTarget(): Promise<boolean> {
    if (destroyed || typeof window === "undefined") {
      return false;
    }
    const rawHash = window.location.hash.replace(/^#/, "");
    if (rawHash === "unattached-conversations") {
      return scrollToUnattached();
    }
    if (rawHash.startsWith("subquest-")) {
      const parsed = Number.parseInt(rawHash.slice(9), 10);
      if (!Number.isNaN(parsed)) {
        return scrollToSubquest(parsed);
      }
    }
    if (rawHash.startsWith("subtitle-")) {
      await scrollToSubtitle(rawHash, "hash");
      return true;
    }
    if (rawHash.startsWith("node-")) {
      const parsed = Number.parseInt(rawHash.slice(5), 10);
      if (!Number.isNaN(parsed)) {
        const targetConv =
          pool_window !== null && parsed === pool_window.target_dialog_node_id
            ? pool_window.target_conversation_key
            : resolveFullConvKey(collectionId, queryState.conv);
        await scrollToLine(targetConv, parsed, { highlight: true, focus: true, source: "hash" });
        return true;
      }
    }
    return false;
  }

  const runInitialLanding: Attachment<HTMLElement> = (node) => {
    scriptContainer = node;
    const landingKey = `${channel}:${collectionId}:${activeView}:${urlChanges}:${urlSpeaker ?? ""}:${urlConv ?? ""}:${urlNode ?? ""}:${urlCue ?? ""}`;
    if (landingKey === lastLandedKey) {
      return () => {
        if (scriptContainer === node) {
          scriptContainer = null;
        }
      };
    }
    lastLandedKey = landingKey;

    void tick().then(async () => {
      if (destroyed || typeof window === "undefined") {
        return;
      }
      if (await applyHashTarget()) {
        return;
      }
      if (pool_window !== null) {
        await scrollToLine(pool_window.target_conversation_key, pool_window.target_dialog_node_id, {
          highlight: true,
          focus: true,
          source: "hash",
        });
        return;
      }
      if (urlChanges && urlSpeaker && visibleSpeakerMatches.length > 0) {
        const landing = resolveSpeakerChangeLandingTarget(
          visibleSpeakerMatches,
          visibleChangeTargets,
        );
        if (landing !== null) {
          activeSpeakerMatchIdx = landing.matchIdx;
          if (landing.changeIdx !== null) {
            activeChangeIdx = landing.changeIdx;
          }
          await scrollToLine(landing.match.convKey, landing.match.nodeId, {
            highlight: true,
            focus: false,
            source: "speaker",
            speakerName: landing.match.line.speaker_name ?? urlSpeaker,
          });
          return;
        }
      }
      if (urlChanges && visibleChangeTargets.length > 0) {
        const firstChange = visibleChangeTargets[0]!;
        activeChangeIdx = 0;
        if (firstChange.kind === "line") {
          await scrollToLine(firstChange.convKey, firstChange.nodeId, {
            highlight: true,
            focus: false,
            source: "change",
          });
        } else {
          await scrollToSubtitle(firstChange.domId, "change");
        }
        return;
      }
      if (urlSpeaker && visibleSpeakerMatches.length > 0) {
        const firstHit = visibleSpeakerMatches[0]!;
        activeSpeakerMatchIdx = 0;
        await scrollToLine(firstHit.convKey, firstHit.nodeId, {
          highlight: true,
          focus: false,
          source: "speaker",
          speakerName: firstHit.line.speaker_name ?? urlSpeaker,
        });
        return;
      }
      if (hasRedactedVoiceCues && urlCue && visibleVoiceCueMatches.length > 0) {
        const firstHit = visibleVoiceCueMatches[0]!;
        activeVoiceCueMatchIdx = 0;
        await scrollToRedactedLine(firstHit, {
          highlight: true,
          focus: false,
          source: "speaker",
          cueKey:
            firstHit.cueKeys.find((key) => selectedVoiceCueSet.has(key)) ?? firstHit.primaryCueKey,
        });
      }
    });

    return () => {
      if (scriptContainer === node) {
        scriptContainer = null;
      }
    };
  };

  async function toggleSpeakerSelection(
    name: string,
    origin: SpeakerToggleOrigin,
    anchor?: SpeakerMatchAnchor | null,
  ): Promise<void> {
    const toggleOpId = ++speakerToggleOpId;
    const transition = resolveSpeakerToggleTransition(selectedSpeakers, name, origin);
    selectedSpeakers = [...transition.nextSpeakers];

    if (transition.removedSpeaker !== null) {
      if (selectedSpeakers.length === 0) {
        filterMatchingConvs = false;
      }
      if (
        highlightSource === "speaker" &&
        (selectedSpeakers.length === 0 || highlightedLineSpeaker === transition.removedSpeaker)
      ) {
        clearHighlight("speaker");
      }
      activeSpeakerMatchIdx = 0;
      return;
    }

    if (transition.shouldSyncMatchToAnchor) {
      activeSpeakerMatchIdx = resolveSpeakerMatchIndex(visibleSpeakerMatches, anchor);
      return;
    }

    activeSpeakerMatchIdx = 0;

    if (transition.shouldCloseMobileDrawer) {
      hoveredSpeaker = null;
      mobilePanelOpen = false;
    }

    if (!transition.shouldAutoScroll) {
      return;
    }

    await tick();
    if (destroyed || toggleOpId !== speakerToggleOpId || !selectedSpeakerSet.has(name)) {
      return;
    }
    const firstHit = visibleSpeakerMatches[0];
    if (firstHit === undefined) {
      return;
    }
    await scrollToLine(firstHit.convKey, firstHit.nodeId, {
      highlight: true,
      focus: false,
      source: "speaker",
      speakerName: firstHit.line.speaker_name ?? name,
    });
  }

  function stepSpeakerMatch(delta: -1 | 1): void {
    if (visibleSpeakerMatches.length === 0) {
      return;
    }
    const nextIdx =
      (safeSpeakerMatchIdx + delta + visibleSpeakerMatches.length) % visibleSpeakerMatches.length;
    activeSpeakerMatchIdx = nextIdx;
    const item = visibleSpeakerMatches[nextIdx]!;
    void scrollToLine(item.convKey, item.nodeId, {
      highlight: true,
      focus: false,
      source: "speaker",
      speakerName: item.line.speaker_name ?? null,
    });
  }

  function stepChangeMatch(delta: -1 | 1): void {
    if (visibleChangeTargets.length === 0) {
      return;
    }
    const nextIdx =
      (safeChangeIdx + delta + visibleChangeTargets.length) % visibleChangeTargets.length;
    activeChangeIdx = nextIdx;
    const target = visibleChangeTargets[nextIdx]!;
    if (target.kind === "line") {
      void scrollToLine(target.convKey, target.nodeId, {
        highlight: true,
        focus: false,
        source: "change",
      });
    } else {
      void scrollToSubtitle(target.domId, "change");
    }
  }

  async function copyText(id: string, value: string): Promise<void> {
    if (typeof navigator === "undefined" || !navigator.clipboard?.writeText) {
      return;
    }
    try {
      await navigator.clipboard.writeText(value);
      if (destroyed) {
        return;
      }
      copiedId = id;
      if (copyTimer !== null) {
        clearTimeout(copyTimer);
      }
      copyTimer = setTimeout(() => {
        copiedId = null;
        copyTimer = null;
      }, 1800);
    } catch {
      return;
    }
  }

  function handleCopyPermalink(convKey: string, nodeId: number): void {
    const relative =
      !detail.is_bounded && (collection.kind === "talk_type" || poolDuplicateNodeIds.has(nodeId))
        ? buildDialogueConversationUrl(convKey, {
            channel,
            locale,
            secondaryLocale,
            hash: `node-${nodeId}`,
          })
        : buildDialogueCollectionUrl(collectionId, {
            channel,
            locale,
            secondaryLocale,
            changes: queryState.changes,
            conv: detail.is_bounded && duplicateNodeIds.has(nodeId) ? convKey : null,
            node: !detail.is_bounded ? nodeId : null,
            hash: `node-${nodeId}`,
          });
    const absolute =
      typeof window !== "undefined"
        ? new URL(relative, window.location.origin).toString()
        : relative;
    void copyText(`link:${convKey}:${nodeId}`, absolute);
  }

  function handleCopySubtitlePermalink(subtitle: SubtitleView): void {
    const hash = `subtitle-${subtitle.cutscene_id}-${subtitle.text_key}`;
    const relative = buildDialogueCollectionUrl(collectionId, {
      channel,
      locale,
      secondaryLocale,
      changes: queryState.changes,
      hash,
    });
    const absolute =
      typeof window !== "undefined"
        ? new URL(relative, window.location.origin).toString()
        : relative;
    void copyText(`sublink:${hash}`, absolute);
  }

  function openSpeakerMenu(trigger: HTMLElement, target: SpeakerMenuTarget): void {
    speakerPopover?.open(trigger, target);
  }

  const voiceMenu: VoiceMenuController = {
    open: (trigger, target, isKeyboard) => voicePopover?.open(trigger, target, isKeyboard),
    preview: (trigger, target) => voicePopover?.preview(trigger, target),
    scheduleClose: (trigger, relatedTarget) => voicePopover?.scheduleClose(trigger, relatedTarget),
  };

  function navigateCollection(
    overrides: Partial<{
      locale: Locale;
      secondaryLocale: Locale | null;
      view: DialogueCollectionView;
      changes: boolean;
      node: number | null;
      page: number;
    }>,
  ): void {
    if (overrides.changes === false) {
      clearHighlight("change");
    }
    const nextLocale = overrides.locale ?? locale;
    const nextSecondary =
      overrides.secondaryLocale !== undefined
        ? overrides.secondaryLocale
        : secondaryLocale !== null && secondaryLocale === nextLocale
          ? nextLocale === "CHS"
            ? "EN"
            : "CHS"
          : secondaryLocale;
    const nextView = overrides.view ?? activeView;
    const viewChanged = nextView !== activeView;
    const nextChanges = nextView === "redacted" ? false : (overrides.changes ?? queryState.changes);
    const nextNode =
      nextView === "redacted"
        ? null
        : overrides.node !== undefined
          ? overrides.node
          : queryState.node;
    const nextPage = viewChanged ? (overrides.page ?? 1) : (overrides.page ?? queryState.page);
    const localeChanged = nextLocale !== locale;
    const keepPosition =
      !viewChanged && overrides.node === undefined && overrides.page === undefined;
    const currentHash =
      keepPosition && typeof window !== "undefined" && window.location.hash.length > 1
        ? window.location.hash
        : null;
    const nextSpeaker = localeChanged
      ? null
      : selectedSpeakers.length === 0
        ? null
        : selectedSpeakers.length === 1
          ? selectedSpeakers[0]!
          : urlSpeaker !== null && selectedSpeakerSet.has(urlSpeaker)
            ? urlSpeaker
            : null;
    const urlCueKey = resolveVoiceCueParam(redactedVoiceCues, urlCue);
    const nextCue =
      selectedVoiceCues.length === 0
        ? null
        : selectedVoiceCues.length === 1
          ? (voiceCueLabelByKey.get(selectedVoiceCues[0]!) ?? urlCue)
          : urlCueKey !== null && selectedVoiceCueSet.has(urlCueKey)
            ? (voiceCueLabelByKey.get(urlCueKey) ?? urlCue)
            : null;
    const serializedCue = hasRedactedVoiceCues ? nextCue : null;
    const nextConv = keepPosition ? queryState.conv : null;
    const shouldPreserveScroll = keepPosition && overrides.changes === undefined;
    if (shouldPreserveScroll) {
      lastLandedKey = `${channel}:${collectionId}:${nextView}:${nextChanges}:${nextSpeaker ?? ""}:${nextConv ?? ""}:${nextNode ?? ""}:${serializedCue ?? ""}`;
    }
    router.get(
      buildDialogueCollectionUrl(collectionId, {
        channel,
        locale: nextLocale,
        secondaryLocale: nextSecondary,
        view: nextView,
        changes: nextChanges,
        speaker: nextSpeaker,
        cue: serializedCue,
        conv: nextConv,
        node: nextNode,
        radius: queryState.radius,
        page: nextPage,
        limit: queryState.limit,
        hash: currentHash,
      }),
      {},
      {
        preserveState: keepPosition,
        preserveScroll: shouldPreserveScroll,
      },
    );
  }

  function switchChannel(next: Channel): void {
    if (next === channel) {
      return;
    }
    const nextView: DialogueCollectionView = next === "BETA" ? activeView : "conversations";
    const keepChanges =
      nextView === "conversations" &&
      queryState.changes &&
      Boolean(detail.other_channel_has_changelog);
    router.get(
      buildDialogueCollectionUrl(collectionId, {
        channel: next,
        locale,
        secondaryLocale,
        view: nextView,
        changes: keepChanges,
        speaker: urlSpeaker,
        conv: queryState.conv,
        node: nextView === "redacted" ? null : queryState.node,
        radius: queryState.radius,
        page:
          (!detail.is_bounded && queryState.changes) || nextView !== activeView
            ? 1
            : queryState.page,
        limit: queryState.limit,
      }),
    );
  }

  function handlePoolJumpSubmit(event: SubmitEvent): void {
    event.preventDefault();
    const cleaned = poolJumpInput.trim();
    if (cleaned.length === 0) {
      poolJumpError = null;
      navigateCollection({ node: null, page: 1 });
      return;
    }
    if (!/^\d+$/.test(cleaned)) {
      poolJumpError = t.dialogue.reader.poolJumpInvalid;
      return;
    }
    const parsed = Number.parseInt(cleaned, 10);
    if (!Number.isSafeInteger(parsed) || parsed < 0) {
      poolJumpError = t.dialogue.reader.poolJumpInvalid;
      return;
    }
    poolJumpError = null;
    router.get(
      buildDialogueCollectionUrl(collectionId, {
        channel,
        locale,
        secondaryLocale,
        changes: queryState.changes,
        node: parsed,
        radius: queryState.radius,
        hash: `node-${parsed}`,
      }),
    );
  }
</script>

{#snippet renderNoChangesBanner()}
  <div
    class="flex flex-col gap-2.5 rounded-xl border border-border-subtle bg-surface-subtle px-4 py-3 text-xs text-muted-foreground"
  >
    <div class="flex flex-col gap-1">
      <p class="font-medium text-foreground">
        {formatMessage(t.dialogue.reader.noChangesInLocale, { locale })}
      </p>
      {#if counterpartHasChanges && detail.counterpart_locale}
        <p>
          {formatMessage(t.dialogue.reader.noChangesCounterpartNotice, {
            locale: detail.counterpart_locale,
            summary: counterpartSummaryText,
          })}
        </p>
      {/if}
    </div>
    {#if counterpartHasChanges && detail.counterpart_locale}
      {const targetCounterpart = $derived(detail.counterpart_locale)}
      <div class="flex flex-wrap items-center gap-2">
        <Button
          size="xs"
          variant="default"
          onclick={() =>
            navigateCollection({
              locale: targetCounterpart,
              ...(detail.is_bounded ? {} : { page: 1 }),
            })}
        >
          {formatMessage(t.dialogue.reader.switchToCounterpartLocale, {
            locale: targetCounterpart,
          })}
        </Button>
        {#if secondaryLocale === null}
          <Button
            size="xs"
            variant="outline"
            onclick={() =>
              navigateCollection({
                secondaryLocale: targetCounterpart,
                ...(detail.is_bounded ? {} : { page: 1 }),
              })}
          >
            {t.dialogue.reader.enableBilingualView}
          </Button>
        {/if}
      </div>
    {/if}
  </div>
{/snippet}

{#snippet renderRedactedVoiceCuesCard(interactive: boolean)}
  {#if redactedVoiceCues.length > 0}
    <section
      aria-label={t.dialogue.redacted.voiceCuesTitle}
      class="flex flex-col gap-2 rounded-xl border border-border bg-card px-4 py-3 text-xs"
    >
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="flex flex-wrap items-center gap-1.5">
          <Volume2 class="size-3.5 shrink-0 text-primary" aria-hidden="true" />
          <h2 class="text-xs font-semibold text-foreground">
            {t.dialogue.redacted.voiceCuesTitle}
          </h2>
          {#if redactedLineCount > 0}
            <span
              class="rounded-full border border-border-subtle bg-surface-subtle px-2 py-px font-mono text-[11px] text-muted-foreground tabular-nums"
            >
              {formatMessage(t.dialogue.redacted.voicedRatio, {
                voiced: numberFormatter.format(redactedVoicedLineCount),
                total: numberFormatter.format(redactedLineCount),
              })}
            </span>
          {/if}
        </div>
      </div>

      <p class="text-[11px] leading-relaxed text-muted-foreground">
        {t.dialogue.redacted.voiceCuesNote}
      </p>

      <div class="flex flex-wrap items-center gap-1.5">
        {#each redactedVoiceCues as cue (`${cue.voice_dir}:${cue.voice_token}`)}
          {const cueKey = $derived(`${cue.voice_dir}:${cue.voice_token}`)}
          {const cueCountLabel = $derived(
            uiLang === "zh-Hans"
              ? `（${numberFormatter.format(cue.voiced_line_count)}）`
              : `(${numberFormatter.format(cue.voiced_line_count)})`,
          )}
          {#if interactive}
            {const isSelected = $derived(activeVoiceCueKey === cueKey)}
            <button
              type="button"
              aria-pressed={isSelected}
              title={cue.sample_file}
              onclick={() => {
                activeVoiceCueKey = isSelected ? null : cueKey;
              }}
              class={cn(
                "inline-flex items-center rounded-full border px-2.5 py-0.5 font-mono text-[11px] tabular-nums transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                uiLang === "zh-Hans" ? "gap-0" : "gap-1",
                isSelected
                  ? "border-primary bg-primary text-primary-foreground"
                  : "border-border bg-surface-subtle text-foreground hover:border-primary/50 hover:bg-muted",
              )}
            >
              <code lang="en">{formatVoiceCueLabel(cue)}</code>
              <span class={isSelected ? "opacity-85" : "text-muted-foreground"}>
                {cueCountLabel}
              </span>
            </button>
          {:else}
            <span
              title={cue.sample_file}
              class={cn(
                "inline-flex items-center rounded-full border border-border bg-surface-subtle px-2.5 py-0.5 font-mono text-[11px] text-foreground tabular-nums",
                uiLang === "zh-Hans" ? "gap-0" : "gap-1",
              )}
            >
              <code lang="en">{formatVoiceCueLabel(cue)}</code>
              <span class="text-muted-foreground">{cueCountLabel}</span>
            </span>
          {/if}
        {/each}
        {#if redactedUnvoicedLineCount > 0}
          <span
            class="inline-flex items-center rounded-full border border-border-subtle bg-card px-2.5 py-0.5 text-[11px] text-muted-foreground tabular-nums"
          >
            {formatMessage(t.dialogue.redacted.unvoicedCuePill, {
              count: numberFormatter.format(redactedUnvoicedLineCount),
            })}
          </span>
        {/if}
      </div>

      {#if interactive && activeVoiceCue !== null}
        <div
          class="flex flex-wrap items-center justify-between gap-2 border-t border-border-subtle pt-2 text-xs"
        >
          <span class="font-medium text-foreground">
            {formatMessage(t.dialogue.redacted.cueFilterActive, {
              cue: formatVoiceCueLabel(activeVoiceCue),
            })}
          </span>
          <Button
            variant="outline"
            size="xs"
            onclick={() => {
              activeVoiceCueKey = null;
            }}
          >
            <X class="size-3" aria-hidden="true" />
            <span>{t.dialogue.redacted.clearCueFilter}</span>
          </Button>
        </div>
      {/if}
    </section>
  {/if}
{/snippet}

{#snippet renderSubquestTechIds(step: CoalescedSubquestStep, muted: boolean)}
  <code
    lang="en"
    class={cn(
      "max-w-full min-w-0 font-mono text-[11px] break-words",
      muted
        ? "text-muted-foreground/75"
        : step.subquestIds.length === 1
          ? "text-muted-foreground"
          : "text-muted-foreground/80",
    )}
  >
    {#each step.subquestIds as id, idIdx (id)}{idIdx === 0 ? "subquest:" : ", "}<span
        class={step.subquestIds.length > 1 && step.hasContent && id === step.subquestId
          ? "font-semibold text-foreground"
          : undefined}
      >
        {id}
      </span>{/each}
  </code>
{/snippet}

{#snippet renderSubtitleBlock(sub: SubtitleView)}
  {const domId = $derived(`subtitle-${sub.cutscene_id}-${sub.text_key}`)}
  {const subChangeKind = $derived(resolveSubtitleChangeKind(sub))}
  {const isTarget = $derived(effectiveHighlightedSubtitleId === domId)}
  <article
    id={domId}
    tabindex="-1"
    class={cn(
      "flex scroll-mt-[calc(var(--sticky-header-offset)+4.5rem)] flex-col gap-2 rounded-xl border bg-surface-subtle/80 p-3.5 transition-colors outline-none",
      queryState.changes && subChangeKind === "modified"
        ? "border-diff-mod-border bg-diff-mod/25"
        : queryState.changes && subChangeKind === "added"
          ? "border-diff-add-border bg-diff-add/25"
          : isTarget
            ? "border-primary bg-accent/45"
            : "border-border-subtle",
      isTarget ? "border-primary ring-2 ring-primary/60" : "",
    )}
  >
    <header class="flex flex-wrap items-center justify-between gap-2">
      <div class="flex flex-wrap items-center gap-1.5">
        <Film class="size-3.5 text-primary" aria-hidden="true" />
        <span class="text-xs font-semibold text-foreground">
          {t.dialogue.reader.cutsceneSubtitleBadge}
        </span>
        {#if showTechIds}
          <code lang="en" class="font-mono text-[11px] text-muted-foreground">
            cutscene:{sub.cutscene_id} · {sub.text_key}
          </code>
        {/if}
        {#if queryState.changes && subChangeKind === "added"}
          <span
            class="inline-flex items-center rounded-full border border-diff-add-border bg-diff-add px-1.5 py-px text-[10px] font-medium text-diff-add-foreground"
          >
            {t.search.results.changeAdded}
          </span>
        {:else if queryState.changes && subChangeKind === "modified"}
          <span
            class="inline-flex items-center rounded-full border border-diff-mod-border bg-diff-mod px-1.5 py-px text-[10px] font-medium text-diff-mod-foreground"
          >
            {t.search.results.changeModified}
          </span>
        {/if}
      </div>

      <div class="flex items-center gap-1">
        <button
          type="button"
          onclick={() => void copyText(`sub:${domId}`, sub.text ?? "")}
          aria-label={t.dialogue.reader.copyLine}
          title={copiedId === `sub:${domId}`
            ? t.search.results.copiedText
            : t.dialogue.reader.copyLine}
          class="inline-flex size-6 items-center justify-center rounded-md border border-border-subtle bg-card text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
        >
          {#if copiedId === `sub:${domId}`}
            <Check class="size-3 text-diff-add-foreground" aria-hidden="true" />
          {:else}
            <Copy class="size-3" aria-hidden="true" />
          {/if}
        </button>
        <button
          type="button"
          onclick={() => handleCopySubtitlePermalink(sub)}
          aria-label={t.dialogue.reader.copyPermalink}
          title={copiedId === `sublink:${domId}`
            ? t.dialogue.reader.copiedPermalink
            : t.dialogue.reader.copyPermalink}
          class="inline-flex size-6 items-center justify-center rounded-md border border-border-subtle bg-card text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
        >
          {#if copiedId === `sublink:${domId}`}
            <Check class="size-3 text-diff-add-foreground" aria-hidden="true" />
          {:else}
            <Link2 class="size-3" aria-hidden="true" />
          {/if}
        </button>
        <button
          type="button"
          onclick={() => {
            historyTarget = {
              textKey: sub.text_key,
              textSource: "Subtitle",
              locale,
              secondaryLocale,
              channel,
            };
          }}
          aria-label={t.search.results.historyButton}
          title={t.search.results.historyButton}
          class="inline-flex size-6 items-center justify-center rounded-md border border-border-subtle bg-card text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
        >
          <Clock class="size-3" aria-hidden="true" />
        </button>
      </div>
    </header>

    {#if secondaryLocale !== null}
      <div class="grid gap-3 md:grid-cols-2 md:gap-0">
        <div
          lang={primaryLang}
          class="text-sm leading-relaxed whitespace-pre-wrap text-foreground md:pr-4"
        >
          {#if queryState.changes && diffDisplayMode === "diff" && sub.change?.kind === "modified" && (sub.change.diff?.length ?? 0) > 0}
            <DiffView blocks={sub.change.diff ?? []} text={sub.text} lang={primaryLang} />
          {:else}
            {sub.text}
          {/if}
        </div>
        <div
          lang={secondaryLang}
          class="border-t border-border-subtle pt-2 text-sm leading-relaxed whitespace-pre-wrap text-foreground md:border-t-0 md:border-l md:pt-0 md:pl-4"
        >
          {#if sub.secondary && (sub.secondary.text ?? "").length > 0}
            {#if queryState.changes && diffDisplayMode === "diff" && sub.secondary.change?.kind === "modified" && (sub.secondary.change.diff?.length ?? 0) > 0}
              <DiffView
                blocks={sub.secondary.change.diff ?? []}
                text={sub.secondary.text ?? ""}
                lang={secondaryLang}
              />
            {:else}
              {sub.secondary.text ?? ""}
            {/if}
          {:else}
            <span class="text-xs text-muted-foreground italic">
              {formatMessage(t.search.results.noSecondary, { locale: secondaryLocale })}
            </span>
          {/if}
        </div>
      </div>
    {:else}
      <div lang={primaryLang} class="text-sm leading-relaxed whitespace-pre-wrap text-foreground">
        {#if queryState.changes && diffDisplayMode === "diff" && sub.change?.kind === "modified" && (sub.change.diff?.length ?? 0) > 0}
          <DiffView blocks={sub.change.diff ?? []} text={sub.text} lang={primaryLang} />
        {:else}
          {sub.text}
        {/if}
      </div>
    {/if}
  </article>
{/snippet}

<svelte:window onhashchange={() => void applyHashTarget()} />

<svelte:head>
  <title>{displayTitle} — {t.dialogue.pageTitle} — {t.siteName}</title>
</svelte:head>

<AppShell
  {bundle}
  {channel}
  {locale}
  activeNav="dialogue"
  requiresDialogue={true}
  onChannelSwitch={switchChannel}
>
  <span class="sr-only" role="status" aria-live="polite">{liveAnnouncement}</span>

  <div
    class={cn(
      "flex flex-col gap-5",
      detail.is_bounded && activeMinimapLines.length > 0 ? "lg:pr-8 2xl:pr-0" : "",
    )}
  >
    <header class="flex flex-col gap-3 border-b border-border pb-4">
      <nav
        aria-label={t.dialogue.breadcrumbAriaLabel}
        class="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground"
      >
        <AppLink
          href={rootDialogueHref}
          class="hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        >
          {t.dialogue.chapterPage.breadcrumbRoot}
        </AppLink>
        {#if detail.chapter !== null && detail.chapter !== undefined}
          <ChevronRight class="size-3.5" aria-hidden="true" />
          <AppLink
            href={buildDialogueChapterUrl(detail.chapter.chapter_id, locale, channel)}
            class="hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
          >
            <span lang={detail.chapter.title || detail.chapter.num ? primaryLang : undefined}>
              {[detail.chapter.num, detail.chapter.title].filter(Boolean).join(" ") ||
                formatMessage(t.dialogue.browse.untitledChapter, { id: detail.chapter.chapter_id })}
            </span>
            {#if secondaryLocale !== null && (detail.secondary_chapter_num || detail.secondary_chapter_title)}
              <span class="mx-1 opacity-60" aria-hidden="true">/</span>
              <span lang={secondaryLang} class="opacity-85">
                {[detail.secondary_chapter_num, detail.secondary_chapter_title]
                  .filter(Boolean)
                  .join(" ")}
              </span>
            {/if}
          </AppLink>
        {:else if !detail.is_bounded}
          <ChevronRight class="size-3.5" aria-hidden="true" />
          <AppLink
            href={parentTabHref}
            class="hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
          >
            {t.dialogue.tabs.pools}
          </AppLink>
        {:else}
          <ChevronRight class="size-3.5" aria-hidden="true" />
          <AppLink
            href={parentTabHref}
            class="hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
          >
            {getCollectionKindLabel(collection.kind, t)}
          </AppLink>
        {/if}
      </nav>

      <div class="flex flex-wrap items-start justify-between gap-3">
        <div class="flex min-w-0 flex-col gap-1.5">
          <div class="flex flex-wrap items-center gap-1.5">
            {#if collection.quest_family}
              <Badge variant="secondary" class="font-mono" lang="en">
                {collection.quest_family}
              </Badge>
            {:else}
              <Badge variant="secondary">
                {getCollectionKindLabel(collection.kind, t)}
              </Badge>
            {/if}
            <code lang="en" class="font-mono text-xs text-muted-foreground">{collectionId}</code>
            {#if collection.quest_tag}
              <AppLink
                href={buildDialogueTagUrl(collection.quest_tag, locale, channel)}
                class="inline-flex items-center gap-1 rounded-full border border-border-subtle bg-surface-subtle px-2 py-px text-[11px] text-muted-foreground transition-colors hover:border-primary/40 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
              >
                <Tag class="size-3" aria-hidden="true" />
                <span>{getQuestTagLabel(collection.quest_tag, t)}</span>
                <span lang="en" class="font-mono text-[10px] opacity-75">
                  {collection.quest_tag}
                </span>
              </AppLink>
            {/if}
            {#if detail.series_ref !== null && detail.series_ref !== undefined}
              <AppLink
                href={buildDialogueSeriesUrl(detail.series_ref.series_id, locale, channel)}
                class="inline-flex items-center gap-1 rounded-full border border-border-subtle bg-surface-subtle px-2 py-px text-[11px] text-muted-foreground transition-colors hover:border-primary/40 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
              >
                <Layers class="size-3 shrink-0" aria-hidden="true" />
                <span lang="en" class="font-mono text-[10px]">
                  series:{detail.series_ref.series_id}
                </span>
                {#if detail.series_ref.title}
                  <span lang={primaryLang} class="max-w-44 truncate">
                    {detail.series_ref.title}
                  </span>
                {/if}
              </AppLink>
            {/if}
            {#if detail.is_new_in_changelog && channelVersion}
              <span
                class="inline-flex items-center rounded-full border border-diff-add-border bg-diff-add px-2 py-0.5 text-[11px] font-medium text-diff-add-foreground"
              >
                {formatMessage(t.dialogue.reader.newInPatchBadge, { version: channelVersion })}
              </span>
            {/if}
          </div>

          <h1
            lang={detail.is_bounded ? primaryLang : undefined}
            class="text-xl font-semibold tracking-tight"
          >
            {displayTitle}
          </h1>

          {#if secondaryLocale !== null && detail.is_bounded && detail.secondary_title}
            <p lang={secondaryLang} class="text-sm font-medium text-muted-foreground">
              {detail.secondary_title}
            </p>
          {/if}

          {#if collection.desc && detail.is_bounded}
            <p lang={primaryLang} class="max-w-3xl text-xs leading-relaxed text-muted-foreground">
              {collection.desc}
            </p>
            {#if secondaryLocale !== null && detail.secondary_desc}
              <p
                lang={secondaryLang}
                class="max-w-3xl text-xs leading-relaxed text-muted-foreground/85"
              >
                {detail.secondary_desc}
              </p>
            {/if}
          {:else if secondaryLocale !== null && detail.is_bounded && detail.secondary_desc}
            <p
              lang={secondaryLang}
              class="max-w-3xl text-xs leading-relaxed text-muted-foreground/85"
            >
              {detail.secondary_desc}
            </p>
          {:else if poolDescription}
            <p lang="en" class="max-w-3xl font-mono text-xs text-muted-foreground">
              {poolDescription}
            </p>
          {/if}

          <div class="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
            <span>
              {formatMessage(t.dialogue.browse.conversationsCount, {
                count: numberFormatter.format(collection.conversation_count ?? 0),
              })}
            </span>
            <span aria-hidden="true">·</span>
            <span>
              {formatMessage(t.dialogue.browse.linesCount, {
                count: numberFormatter.format(collection.line_count ?? 0),
              })}
            </span>
            {#if detail.is_bounded && voicedLineCount > 0}
              <span aria-hidden="true">·</span>
              <span
                title={t.dialogue.voice.voicedBadgeTooltip}
                class="inline-flex items-center gap-1 font-mono tabular-nums"
              >
                <Volume2 class="size-3 shrink-0 opacity-80" aria-hidden="true" />
                <span>{numberFormatter.format(voicedLineCount)}</span>
                <span class="sr-only">{t.dialogue.voice.voicedLinesSr}</span>
              </span>
            {/if}
            {#if (detail.subtitle_count ?? 0) > 0}
              <span aria-hidden="true">·</span>
              <span>
                {formatMessage(t.dialogue.browse.subtitlesCount, {
                  count: numberFormatter.format(detail.subtitle_count ?? 0),
                })}
              </span>
            {/if}
            {#if redactedLineCount > 0}
              <span
                class="inline-flex items-center gap-1 rounded-full border border-warning-border bg-warning px-2 py-px text-[11px] font-medium text-warning-foreground tabular-nums"
              >
                <EyeOff class="size-3 shrink-0" aria-hidden="true" />
                <span>
                  {formatMessage(t.dialogue.reader.redactedBadge, {
                    count: numberFormatter.format(redactedLineCount),
                  })}
                </span>
              </span>
              {#if redactedVoicedLineCount > 0}
                <span
                  title={t.dialogue.voice.voicedBadgeTooltip}
                  class="inline-flex items-center gap-1 rounded-full border border-border-subtle bg-surface-subtle px-2 py-px font-mono text-[11px] text-foreground tabular-nums"
                >
                  <Volume2 class="size-3 shrink-0 text-primary" aria-hidden="true" />
                  <span>
                    {formatMessage(t.dialogue.redacted.voicedSummaryBadge, {
                      count: numberFormatter.format(redactedVoicedLineCount),
                    })}
                  </span>
                </span>
              {/if}
            {/if}
            {#if bounded_content?.content_kind === "quest" && unattachedSummary !== null}
              <span aria-hidden="true">·</span>
              <button
                type="button"
                onclick={() => {
                  void scrollToUnattached();
                }}
                class="inline-flex items-center gap-1 rounded-full border border-primary/35 bg-accent/45 px-2 py-px text-[11px] font-medium text-accent-foreground transition-colors hover:border-primary/60 hover:bg-accent focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
              >
                <span>
                  {unattachedSummary.convCount > 0
                    ? formatMessage(t.dialogue.reader.unattachedJumpLink, {
                        count: numberFormatter.format(unattachedSummary.convCount),
                      })
                    : t.dialogue.reader.unattachedConversations}
                </span>
                <ArrowDown class="size-3 shrink-0" aria-hidden="true" />
              </button>
            {/if}
          </div>
        </div>

        <div class="flex flex-wrap items-center gap-2">
          <LocaleSwitcher
            locales={supported_locales}
            value={locale}
            onSelect={(loc) =>
              navigateCollection({
                locale: loc,
                ...(resetPoolPageOnViewSwitch ? { page: 1 } : {}),
              })}
          />

          <SecondaryLocaleToggle
            {counterpartLocale}
            active={secondaryLocale !== null}
            onclick={() =>
              navigateCollection({
                secondaryLocale: secondaryLocale === null ? counterpartLocale : null,
                ...(resetPoolPageOnViewSwitch ? { page: 1 } : {}),
              })}
          />

          <button
            type="button"
            aria-pressed={showTechIds}
            onclick={() => {
              showTechIds = !showTechIds;
            }}
            class={cn(
              "inline-flex h-8 items-center gap-1 rounded-lg border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
              showTechIds
                ? "border-primary/50 bg-accent text-accent-foreground"
                : "border-border bg-card text-muted-foreground hover:bg-muted hover:text-foreground",
            )}
          >
            <Hash class="size-3.5" aria-hidden="true" />
            <span>{t.dialogue.reader.showTechIds}</span>
          </button>

          {#if canToggleChanges && (!queryState.changes || activeView === "redacted")}
            <button
              type="button"
              onclick={() =>
                navigateCollection(
                  detail.is_bounded
                    ? { changes: true }
                    : { view: "conversations", changes: true, node: null, page: 1 },
                )}
              class="inline-flex h-8 items-center gap-1.5 rounded-lg border border-diff-mod-border bg-diff-mod px-2.5 text-xs font-medium text-diff-mod-foreground transition-colors hover:opacity-90 focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
            >
              <FileDiff class="size-3.5" aria-hidden="true" />
              <span>
                {formatMessage(t.dialogue.reader.viewChangesPill, {
                  summary: changesSummaryText,
                })}
              </span>
            </button>
          {/if}

          {#if hasSearchableContent}
            <AppLink
              href={collectionSearchUrl}
              class="inline-flex h-8 items-center gap-1.5 rounded-lg border border-border bg-card px-2.5 text-xs font-medium text-foreground transition-colors hover:border-primary/50 hover:bg-surface-subtle focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
            >
              <Search class="size-3.5" aria-hidden="true" />
              <span>{t.dialogue.reader.searchInCollection}</span>
            </AppLink>
          {/if}

          {#if hasAnyNavPanel}
            <button
              type="button"
              aria-expanded={desktopPanelOpen}
              onclick={() => {
                desktopPanelOpen = !desktopPanelOpen;
              }}
              class="hidden h-8 items-center gap-1.5 rounded-lg border border-border bg-card px-2.5 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring xl:inline-flex"
            >
              <PanelRightOpen class="size-3.5" aria-hidden="true" />
              <span>
                {formatMessage(
                  isRedactedVoiceMode
                    ? t.dialogue.reader.navPanelOpenVoiceCues
                    : t.dialogue.reader.navPanelOpen,
                  {
                    count: numberFormatter.format(navPanelCount),
                  },
                )}
              </span>
            </button>

            <button
              type="button"
              aria-expanded={mobilePanelOpen}
              onclick={() => {
                mobilePanelOpen = true;
              }}
              class="inline-flex h-8 items-center gap-1.5 rounded-lg border border-border bg-card px-2.5 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring xl:hidden"
            >
              <PanelRightOpen class="size-3.5" aria-hidden="true" />
              <span>
                {formatMessage(
                  isRedactedVoiceMode
                    ? t.dialogue.reader.navPanelOpenVoiceCues
                    : t.dialogue.reader.navPanelOpen,
                  {
                    count: numberFormatter.format(navPanelCount),
                  },
                )}
              </span>
            </button>
          {/if}
        </div>
      </div>

      {#if (detail.activities?.length ?? 0) > 0 || detail.chapter?.prev_quest_id || detail.chapter?.next_quest_id || (detail.series_ref !== null && detail.series_ref !== undefined && (detail.series_ref.prev_quest_id || detail.series_ref.next_quest_id))}
        <div class="flex flex-wrap items-center justify-between gap-2 pt-1 text-xs">
          <div class="flex flex-wrap items-center gap-2">
            {#each detail.activities ?? [] as act (act.activity_id)}
              <AppLink
                href={buildDialogueActivityUrl(act.activity_id, locale, channel)}
                class="inline-flex items-center gap-1 rounded-full border border-border bg-surface-subtle px-2.5 py-0.5 text-foreground transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
              >
                <Calendar class="size-3" aria-hidden="true" />
                <span lang={act.title ? primaryLang : undefined}>
                  {act.title ||
                    formatMessage(t.dialogue.browse.untitledActivity, { id: act.activity_id })}
                </span>
              </AppLink>
            {/each}
          </div>

          {#if detail.chapter?.prev_quest_id || detail.chapter?.next_quest_id}
            <div class="flex items-center gap-2">
              {#if detail.chapter.prev_quest_id}
                <AppLink
                  href={buildDialogueCollectionUrl(`quest:${detail.chapter.prev_quest_id}`, {
                    channel,
                    locale,
                    secondaryLocale,
                  })}
                  class="inline-flex items-center gap-1 rounded-md border border-border bg-card px-2 py-1 font-medium text-foreground transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                >
                  <ArrowLeft class="size-3" aria-hidden="true" />
                  <span>{t.dialogue.reader.prevQuest}</span>
                </AppLink>
              {/if}
              {#if detail.chapter.next_quest_id}
                <AppLink
                  href={buildDialogueCollectionUrl(`quest:${detail.chapter.next_quest_id}`, {
                    channel,
                    locale,
                    secondaryLocale,
                  })}
                  class="inline-flex items-center gap-1 rounded-md border border-border bg-card px-2 py-1 font-medium text-foreground transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                >
                  <span>{t.dialogue.reader.nextQuest}</span>
                  <ArrowRight class="size-3" aria-hidden="true" />
                </AppLink>
              {/if}
            </div>
          {:else if detail.series_ref !== null && detail.series_ref !== undefined && (detail.series_ref.prev_quest_id || detail.series_ref.next_quest_id)}
            <div class="flex items-center gap-2">
              {#if detail.series_ref.prev_quest_id}
                <AppLink
                  href={buildDialogueCollectionUrl(`quest:${detail.series_ref.prev_quest_id}`, {
                    channel,
                    locale,
                    secondaryLocale,
                  })}
                  class="inline-flex items-center gap-1 rounded-md border border-border bg-card px-2 py-1 font-medium text-foreground transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                >
                  <ArrowLeft class="size-3" aria-hidden="true" />
                  <span>{t.dialogue.reader.prevSeriesQuest}</span>
                </AppLink>
              {/if}
              <AppLink
                href={buildDialogueSeriesUrl(detail.series_ref.series_id, locale, channel)}
                class="font-mono text-[11px] text-muted-foreground tabular-nums hover:text-primary hover:underline"
              >
                {formatMessage(t.dialogue.reader.stepCounter, {
                  current: (detail.series_ref.seq_idx ?? 0) + 1,
                  total: detail.series_ref.quest_count ?? 0,
                })}
              </AppLink>
              {#if detail.series_ref.next_quest_id}
                <AppLink
                  href={buildDialogueCollectionUrl(`quest:${detail.series_ref.next_quest_id}`, {
                    channel,
                    locale,
                    secondaryLocale,
                  })}
                  class="inline-flex items-center gap-1 rounded-md border border-border bg-card px-2 py-1 font-medium text-foreground transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                >
                  <span>{t.dialogue.reader.nextSeriesQuest}</span>
                  <ArrowRight class="size-3" aria-hidden="true" />
                </AppLink>
              {/if}
            </div>
          {/if}
        </div>
      {/if}
    </header>

    {#if detail.is_bounded}
      <div class="flex items-start gap-5">
        <div class="flex min-w-0 flex-1 flex-col gap-4">
          {#if queryState.changes || selectedSpeakers.length > 0 || (hasRedactedVoiceCues && selectedVoiceCues.length > 0) || activeMinimapLines.length > 0}
            <div
              class={cn(
                "sticky top-0 z-20 flex flex-col gap-1.5 pt-1 lg:top-[var(--sticky-header-offset)]",
                !queryState.changes &&
                  selectedSpeakers.length === 0 &&
                  !(hasRedactedVoiceCues && selectedVoiceCues.length > 0)
                  ? "lg:contents"
                  : "",
              )}
            >
              {#if hasRedactedVoiceCues && selectedVoiceCues.length > 0}
                <div
                  class="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-primary/30 bg-card/95 px-3.5 py-2 text-xs shadow-sm backdrop-blur-md"
                >
                  <div class="flex flex-wrap items-center gap-1.5">
                    {#each selectedVoiceCues as cueKey (cueKey)}
                      {const color = $derived(voiceCueColors.get(cueKey))}
                      {const cueLabel = $derived(voiceCueLabelByKey.get(cueKey) ?? cueKey)}
                      <button
                        type="button"
                        aria-label={formatMessage(t.search.filters.chipRemove, { label: cueLabel })}
                        onclick={() => {
                          void toggleVoiceCueSelection(cueKey, "chip");
                        }}
                        class="inline-flex items-center gap-1.5 rounded-full border border-border bg-surface-subtle px-2.5 py-0.5 font-mono font-medium text-foreground transition-colors hover:border-primary/50 focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                      >
                        <span
                          class="size-2 rounded-full bg-[var(--dot-color)]"
                          style:--dot-color={color ?? "var(--primary)"}
                          aria-hidden="true"
                        ></span>
                        <code lang="en">{cueLabel}</code>
                        <X class="size-3 text-muted-foreground" aria-hidden="true" />
                      </button>
                    {/each}
                  </div>

                  <div class="flex flex-wrap items-center gap-2">
                    <div class="inline-flex items-center gap-1">
                      <Button
                        variant="outline"
                        size="xs"
                        disabled={visibleVoiceCueMatches.length === 0}
                        onclick={() => stepVoiceCueMatch(-1)}
                        aria-label={t.dialogue.reader.prevMatch}
                      >
                        <ChevronLeft class="size-3.5" aria-hidden="true" />
                        <span>{t.dialogue.reader.prevMatch}</span>
                      </Button>
                      <span
                        class="min-w-12 text-center font-mono text-[11px] text-muted-foreground"
                      >
                        {visibleVoiceCueMatches.length > 0
                          ? formatMessage(t.dialogue.reader.stepCounter, {
                              current: safeVoiceCueMatchIdx + 1,
                              total: visibleVoiceCueMatches.length,
                            })
                          : "0 / 0"}
                      </span>
                      <Button
                        variant="outline"
                        size="xs"
                        disabled={visibleVoiceCueMatches.length === 0}
                        onclick={() => stepVoiceCueMatch(1)}
                        aria-label={t.dialogue.reader.nextMatch}
                      >
                        <span>{t.dialogue.reader.nextMatch}</span>
                        <ChevronRight class="size-3.5" aria-hidden="true" />
                      </Button>
                    </div>

                    {#if isRedactedVoiceMode}
                      <label class="inline-flex cursor-pointer items-center gap-1.5 select-none">
                        <input
                          type="checkbox"
                          bind:checked={filterMatchingConvs}
                          class="size-3.5 rounded border-input accent-primary"
                        />
                        <span>{t.dialogue.reader.filterMatchingConvs}</span>
                      </label>
                    {/if}
                  </div>
                </div>
              {/if}

              {#if selectedSpeakers.length > 0}
                <div
                  class="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-primary/30 bg-card/95 px-3.5 py-2 text-xs shadow-sm backdrop-blur-md"
                >
                  <div class="flex flex-wrap items-center gap-1.5">
                    {#each selectedSpeakers as spName (spName)}
                      {const color = $derived(speakerColors.get(spName))}
                      <button
                        type="button"
                        aria-label={formatMessage(t.search.filters.chipRemove, { label: spName })}
                        onclick={() => {
                          void toggleSpeakerSelection(spName, "chip");
                        }}
                        class="inline-flex items-center gap-1.5 rounded-full border border-border bg-surface-subtle px-2.5 py-0.5 font-medium text-foreground transition-colors hover:border-primary/50 focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                      >
                        <span
                          class="size-2 rounded-full bg-[var(--dot-color)]"
                          style:--dot-color={color ?? "var(--primary)"}
                          aria-hidden="true"
                        ></span>
                        <span lang={primaryLang}>{spName}</span>
                        <X class="size-3 text-muted-foreground" aria-hidden="true" />
                      </button>
                    {/each}
                    {#if selectedSpeakers.length === 1}
                      {const onlySpeaker = $derived(selectedSpeakers[0]!)}
                      <AppLink
                        href={buildTextSearchUrl(
                          createDefaultSearchState({
                            channel,
                            locale,
                            secondary_locale: secondaryLocale,
                            speaker_name: onlySpeaker,
                          }),
                        )}
                        title={t.dialogue.reader.speakerMenu.searchAllText}
                        aria-label={t.dialogue.reader.speakerMenu.searchAllText}
                        class="inline-flex h-6 items-center gap-1 rounded-md border border-border-subtle bg-surface-subtle px-2 text-[11px] font-medium text-muted-foreground transition-colors hover:border-primary/40 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                      >
                        <Search class="size-3" aria-hidden="true" />
                        <span class="hidden sm:inline">
                          {t.dialogue.reader.speakerMenu.searchAllText}
                        </span>
                      </AppLink>
                    {/if}
                  </div>

                  <div class="flex flex-wrap items-center gap-2">
                    <div class="inline-flex items-center gap-1">
                      <Button
                        variant="outline"
                        size="xs"
                        disabled={visibleSpeakerMatches.length === 0}
                        onclick={() => stepSpeakerMatch(-1)}
                        aria-label={t.dialogue.reader.prevMatch}
                      >
                        <ChevronLeft class="size-3.5" aria-hidden="true" />
                        <span>{t.dialogue.reader.prevMatch}</span>
                      </Button>
                      <span
                        class="min-w-12 text-center font-mono text-[11px] text-muted-foreground"
                      >
                        {visibleSpeakerMatches.length > 0
                          ? formatMessage(t.dialogue.reader.stepCounter, {
                              current: safeSpeakerMatchIdx + 1,
                              total: visibleSpeakerMatches.length,
                            })
                          : "0 / 0"}
                      </span>
                      <Button
                        variant="outline"
                        size="xs"
                        disabled={visibleSpeakerMatches.length === 0}
                        onclick={() => stepSpeakerMatch(1)}
                        aria-label={t.dialogue.reader.nextMatch}
                      >
                        <span>{t.dialogue.reader.nextMatch}</span>
                        <ChevronRight class="size-3.5" aria-hidden="true" />
                      </Button>
                    </div>

                    <label class="inline-flex cursor-pointer items-center gap-1.5 select-none">
                      <input
                        type="checkbox"
                        bind:checked={filterMatchingConvs}
                        class="size-3.5 rounded border-input accent-primary"
                      />
                      <span>{t.dialogue.reader.filterMatchingConvs}</span>
                    </label>
                  </div>
                </div>
              {/if}
              {#if queryState.changes}
                <div
                  class="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-diff-mod-border bg-card/95 px-3.5 py-2.5 text-xs shadow-sm backdrop-blur-md"
                >
                  <div class="flex flex-wrap items-center gap-2">
                    <span class="inline-flex items-center gap-1.5 font-semibold text-foreground">
                      <FileDiff class="size-4 text-diff-mod-foreground" aria-hidden="true" />
                      <span>{t.dialogue.reader.changesBarTitle}</span>
                    </span>
                    {#if flattened !== null}
                      <span
                        class="rounded-full border border-diff-add-border bg-diff-add px-2 py-0.5 text-[11px] font-medium text-diff-add-foreground"
                      >
                        {formatMessage(t.changelog.dialogue.addedLinesShort, {
                          count: numberFormatter.format(flattened.addedCount),
                        })}
                      </span>
                      <span
                        class="rounded-full border border-diff-mod-border bg-diff-mod px-2 py-0.5 text-[11px] font-medium text-diff-mod-foreground"
                      >
                        {formatMessage(t.changelog.dialogue.modifiedLinesShort, {
                          count: numberFormatter.format(flattened.modifiedCount),
                        })}
                      </span>
                    {/if}
                  </div>

                  <div class="flex flex-wrap items-center gap-2">
                    <div class="inline-flex items-center gap-1">
                      <Button
                        variant="outline"
                        size="xs"
                        disabled={visibleChangeTargets.length === 0}
                        onclick={() => stepChangeMatch(-1)}
                        aria-label={t.dialogue.reader.changesPrev}
                        title={t.dialogue.reader.changesPrev}
                      >
                        <ChevronLeft class="size-3.5" aria-hidden="true" />
                        <span class="hidden sm:inline">{t.dialogue.reader.changesPrev}</span>
                      </Button>
                      <span
                        class="min-w-12 text-center font-mono text-[11px] text-muted-foreground"
                      >
                        {visibleChangeTargets.length > 0
                          ? formatMessage(t.dialogue.reader.stepCounter, {
                              current: safeChangeIdx + 1,
                              total: visibleChangeTargets.length,
                            })
                          : "0 / 0"}
                      </span>
                      <Button
                        variant="outline"
                        size="xs"
                        disabled={visibleChangeTargets.length === 0}
                        onclick={() => stepChangeMatch(1)}
                        aria-label={t.dialogue.reader.changesNext}
                        title={t.dialogue.reader.changesNext}
                      >
                        <span class="hidden sm:inline">{t.dialogue.reader.changesNext}</span>
                        <ChevronRight class="size-3.5" aria-hidden="true" />
                      </Button>
                    </div>

                    <label class="inline-flex cursor-pointer items-center gap-1.5 select-none">
                      <input
                        type="checkbox"
                        bind:checked={filterChangedConvs}
                        class="size-3.5 rounded border-input accent-primary"
                      />
                      <span>{t.dialogue.reader.changesFilterConvs}</span>
                    </label>

                    <DiffViewToggle
                      value={diffDisplayMode}
                      onchange={(next) => {
                        diffDisplayMode = next;
                      }}
                    />

                    <Button
                      variant="outline"
                      size="xs"
                      onclick={() => navigateCollection({ changes: false })}
                    >
                      <X class="size-3" aria-hidden="true" />
                      <span>{t.dialogue.reader.exitChangesMode}</span>
                    </Button>
                  </div>
                </div>
              {/if}

              <VerticalMinimap
                model={activeMinimapModel}
                visibleLines={activeMinimapLines}
                {scriptContainer}
                changesMode={isRedactedVoiceMode ? false : queryState.changes}
                targetLineIndex={targetVisibleIndex}
                stickyMobile={false}
                onScrubToLine={(item, opts) => {
                  if ("line" in item) {
                    void scrollToLine(item.convKey, item.nodeId, {
                      highlight: false,
                      focus: false,
                    });
                  } else {
                    void scrollToRedactedLine(item, {
                      highlight: false,
                      focus: false,
                      autoOpen: !(opts?.dragging ?? false),
                    });
                  }
                }}
              />
            </div>

            {#if queryState.changes && flattened !== null && flattened.changedLineIndices.length === 0 && flattened.changedSubtitles.length === 0}
              {@render renderNoChangesBanner()}
            {/if}
          {/if}

          {#if redactedLineCount > 0}
            <div
              class="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-warning-border bg-warning/70 px-4 py-3 text-xs leading-relaxed text-warning-foreground"
            >
              <div class="flex min-w-0 flex-1 items-start gap-2.5">
                <EyeOff class="mt-0.5 size-4 shrink-0" aria-hidden="true" />
                <p class="min-w-0 flex-1">
                  {formatMessage(
                    isFullyRedacted
                      ? speakers.length > 0
                        ? t.dialogue.reader.redactedBannerFull
                        : t.dialogue.reader.redactedBannerFullNoCast
                      : t.dialogue.reader.redactedBannerPartial,
                    { count: numberFormatter.format(redactedLineCount) },
                  )}
                </p>
              </div>
              {#if visibleBoundedRedactedTalks.length > 0}
                <div class="flex shrink-0 items-center gap-2">
                  <span class="font-mono text-[11px] tabular-nums opacity-85">
                    {formatMessage(t.dialogue.redacted.openTalksCount, {
                      open: numberFormatter.format(openVisibleRedactedCount),
                      total: numberFormatter.format(visibleBoundedRedactedTalks.length),
                    })}
                  </span>
                  <Button
                    variant="outline"
                    size="xs"
                    aria-expanded={allVisibleRedactedExpanded}
                    onclick={toggleAllBoundedRedactedTalks}
                  >
                    {allVisibleRedactedExpanded
                      ? t.dialogue.redacted.collapseAll
                      : t.dialogue.redacted.expandAll}
                  </Button>
                </div>
              {/if}
            </div>
          {/if}

          <div {@attach runInitialLanding} class="flex flex-col gap-4">
            {#if bounded_content === null}
              {#if !isFullyRedacted}
                <div
                  class="rounded-xl border border-dashed border-border bg-card/50 px-6 py-10 text-center text-sm text-muted-foreground"
                >
                  {t.dialogue.reader.noDialogueContent}
                </div>
              {/if}
            {:else if bounded_content.content_kind === "quest"}
              {const steps = $derived(flattened?.steps ?? [])}
              {const unattachedConvs = $derived(
                (bounded_content.unattached_conversations ?? []).filter((c) =>
                  visibleConvKeys.has(c.conversation_key),
                ),
              )}
              {const unattachedSubs = $derived(
                (bounded_content.unattached_subtitles ?? []).filter(subtitleMatchesFilters),
              )}
              {const unattachedRedacted = $derived(
                isRedactedVoiceMode
                  ? (bounded_content.unattached_redacted_talks ?? []).filter((talk) =>
                      visibleRedactedTalkIds.has(talk.redacted_talk_id),
                    )
                  : !filterMatchingConvs && !filterChangedConvs
                    ? (bounded_content.unattached_redacted_talks ?? [])
                    : [],
              )}
              {const hasVisibleSubquest = $derived(
                steps.some((step) => {
                  if (!step.hasContent) {
                    return !filterMatchingConvs && !filterChangedConvs;
                  }
                  return (
                    step.conversations.some((c) => visibleConvKeys.has(c.conversation_key)) ||
                    step.subtitles.some(subtitleMatchesFilters) ||
                    (isRedactedVoiceMode
                      ? step.redactedTalks.some((talk) =>
                          visibleRedactedTalkIds.has(talk.redacted_talk_id),
                        )
                      : !filterMatchingConvs &&
                        !filterChangedConvs &&
                        step.redactedTalks.length > 0)
                  );
                }),
              )}

              {#if !hasVisibleSubquest && unattachedConvs.length === 0 && unattachedSubs.length === 0 && unattachedRedacted.length === 0 && !isFullyRedacted}
                <div
                  class="rounded-xl border border-dashed border-border bg-card/50 px-6 py-10 text-center text-sm text-muted-foreground"
                >
                  {t.dialogue.reader.noDialogueContent}
                </div>
              {/if}

              {#each steps as step, stepIdx (step.subquestId)}
                {const sqConvs = $derived(
                  step.conversations.filter((c) => visibleConvKeys.has(c.conversation_key)),
                )}
                {const sqSubs = $derived(step.subtitles.filter(subtitleMatchesFilters))}
                {const sqRedacted = $derived(
                  isRedactedVoiceMode
                    ? step.redactedTalks.filter((talk) =>
                        visibleRedactedTalkIds.has(talk.redacted_talk_id),
                      )
                    : !filterMatchingConvs && !filterChangedConvs
                      ? step.redactedTalks
                      : [],
                )}

                {#if !step.hasContent}
                  {#if !filterMatchingConvs && !filterChangedConvs}
                    <div
                      id={`subquest-${step.subquestId}`}
                      tabindex="-1"
                      class="flex scroll-mt-[calc(var(--sticky-header-offset)+5rem)] flex-wrap items-baseline justify-between gap-2 pb-0.5 text-muted-foreground outline-none"
                    >
                      <div class="flex min-w-0 flex-wrap items-baseline gap-2">
                        <span class="font-mono text-xs font-medium text-muted-foreground/70">
                          {stepIdx + 1}.
                        </span>
                        <h2 lang={primaryLang} class="text-sm font-medium text-muted-foreground">
                          {step.label}
                        </h2>
                        {#if secondaryLocale !== null && step.secondaryLabel !== null}
                          <span lang={secondaryLang} class="text-xs text-muted-foreground/75">
                            {step.secondaryLabel}
                          </span>
                        {/if}
                      </div>
                      {#if showTechIds}
                        {@render renderSubquestTechIds(step, true)}
                      {/if}
                    </div>
                  {/if}
                {:else if sqConvs.length > 0 || sqSubs.length > 0 || sqRedacted.length > 0}
                  {const sqTimeline = $derived(interleaveSubquestContent(sqConvs, sqSubs))}
                  <section
                    id={`subquest-${step.subquestId}`}
                    tabindex="-1"
                    class="flex scroll-mt-[calc(var(--sticky-header-offset)+5rem)] flex-col gap-2.5 outline-none"
                  >
                    <div
                      class="flex flex-wrap items-baseline justify-between gap-2 border-b border-border-subtle pb-1.5"
                    >
                      <div class="flex flex-wrap items-baseline gap-2">
                        <span class="font-mono text-xs font-semibold text-primary">
                          {stepIdx + 1}.
                        </span>
                        <h2 lang={primaryLang} class="text-sm font-semibold text-foreground">
                          {step.label}
                        </h2>
                        {#if secondaryLocale !== null && step.secondaryLabel !== null}
                          <span lang={secondaryLang} class="text-xs text-muted-foreground">
                            {step.secondaryLabel}
                          </span>
                        {/if}
                      </div>
                      {#if showTechIds}
                        {@render renderSubquestTechIds(step, false)}
                      {/if}
                    </div>

                    {#each sqTimeline as item (item.key)}
                      {#if item.kind === "conversation"}
                        <PlayscriptConversation
                          {channel}
                          conversation={item.conversation}
                          {locale}
                          {secondaryLocale}
                          {showTechIds}
                          changesMode={queryState.changes}
                          {diffDisplayMode}
                          selectedSpeakers={selectedSpeakerSet}
                          {speakerColors}
                          highlightedLineKey={effectiveHighlightedLineKey}
                          {duplicateNodeIds}
                          onOpenHistory={(target) => {
                            historyTarget = target;
                          }}
                          onOpenSpeakerMenu={openSpeakerMenu}
                          {voiceMenu}
                          voiceConfig={voice_config}
                          voiceAudio={voice_audio}
                          {voicePlayer}
                          onJumpToNode={(convKey, nodeId) => {
                            void scrollToLine(convKey, nodeId, {
                              highlight: true,
                              focus: true,
                              source: "jump",
                            });
                          }}
                          onCopyPermalink={handleCopyPermalink}
                          onCopyLine={(id, text) => void copyText(id, text)}
                          {copiedId}
                        />
                      {:else}
                        {@render renderSubtitleBlock(item.subtitle)}
                      {/if}
                    {/each}

                    {#if sqRedacted.length > 0}
                      <RedactedTalksSection
                        talks={sqRedacted}
                        {locale}
                        {secondaryLocale}
                        {showTechIds}
                        {copiedId}
                        framed={true}
                        openTalkIds={openRedactedTalkIdSet}
                        onToggleTalk={handleRedactedTalkToggle}
                        hideHeaderExpandButton={true}
                        selectedVoiceCues={hasRedactedVoiceCues ? selectedVoiceCueSet : undefined}
                        voiceCueColors={hasRedactedVoiceCues ? voiceCueColors : undefined}
                        highlightedRedactedKey={effectiveHighlightedRedactedKey}
                        onToggleVoiceCue={hasRedactedVoiceCues
                          ? (cueKey, domKey) => {
                              void toggleVoiceCueSelection(cueKey, "inline-popover", domKey);
                            }
                          : undefined}
                        voiceConfig={voice_config}
                        voiceAudio={voice_audio}
                        {voicePlayer}
                        onCopyText={(id, value) => void copyText(id, value)}
                      />
                    {/if}
                  </section>
                {/if}
              {/each}

              {#if unattachedConvs.length > 0 || unattachedSubs.length > 0 || unattachedRedacted.length > 0}
                <div
                  id="unattached-conversations"
                  tabindex="-1"
                  class="flex scroll-mt-[calc(var(--sticky-header-offset)+5rem)] flex-col gap-4 outline-none"
                >
                  {#if unattachedConvs.length > 0}
                    {const unattachedConvLineCount = $derived(
                      unattachedConvs.reduce(
                        (acc, conv) => acc + (conv.lines?.length ?? conv.line_count ?? 0),
                        0,
                      ),
                    )}
                    <section class="flex flex-col gap-2.5">
                      <div
                        class="flex flex-wrap items-baseline justify-between gap-2 border-b border-border-subtle pb-1.5"
                      >
                        <h2 class="text-sm font-semibold text-foreground">
                          {t.dialogue.reader.unattachedConversations}
                        </h2>
                        <span class="font-mono text-xs text-muted-foreground tabular-nums">
                          {formatMessage(t.dialogue.reader.unattachedSectionSummary, {
                            convs: numberFormatter.format(unattachedConvs.length),
                            lines: numberFormatter.format(unattachedConvLineCount),
                          })}
                        </span>
                      </div>
                      {#each unattachedConvs as conv (conv.conversation_key)}
                        <PlayscriptConversation
                          {channel}
                          conversation={conv}
                          {locale}
                          {secondaryLocale}
                          {showTechIds}
                          changesMode={queryState.changes}
                          {diffDisplayMode}
                          selectedSpeakers={selectedSpeakerSet}
                          {speakerColors}
                          highlightedLineKey={effectiveHighlightedLineKey}
                          {duplicateNodeIds}
                          onOpenHistory={(target) => {
                            historyTarget = target;
                          }}
                          onOpenSpeakerMenu={openSpeakerMenu}
                          {voiceMenu}
                          voiceConfig={voice_config}
                          voiceAudio={voice_audio}
                          {voicePlayer}
                          onJumpToNode={(convKey, nodeId) => {
                            void scrollToLine(convKey, nodeId, {
                              highlight: true,
                              focus: true,
                              source: "jump",
                            });
                          }}
                          onCopyPermalink={handleCopyPermalink}
                          onCopyLine={(id, text) => void copyText(id, text)}
                          {copiedId}
                        />
                      {/each}
                    </section>
                  {/if}

                  {#if unattachedSubs.length > 0}
                    <section class="flex flex-col gap-2.5">
                      <h2
                        class="border-b border-border-subtle pb-1.5 text-sm font-semibold text-foreground"
                      >
                        {t.dialogue.reader.unattachedSubtitles}
                      </h2>
                      {#each unattachedSubs as sub (`${sub.cutscene_id}:${sub.text_key}`)}
                        {@render renderSubtitleBlock(sub)}
                      {/each}
                    </section>
                  {/if}

                  {#if unattachedRedacted.length > 0}
                    <RedactedTalksSection
                      talks={unattachedRedacted}
                      {locale}
                      {secondaryLocale}
                      {showTechIds}
                      {copiedId}
                      heading={t.dialogue.redacted.unattachedRedactedHeading}
                      framed={true}
                      openTalkIds={openRedactedTalkIdSet}
                      onToggleTalk={handleRedactedTalkToggle}
                      hideHeaderExpandButton={true}
                      selectedVoiceCues={hasRedactedVoiceCues ? selectedVoiceCueSet : undefined}
                      voiceCueColors={hasRedactedVoiceCues ? voiceCueColors : undefined}
                      highlightedRedactedKey={effectiveHighlightedRedactedKey}
                      onToggleVoiceCue={hasRedactedVoiceCues
                        ? (cueKey, domKey) => {
                            void toggleVoiceCueSelection(cueKey, "inline-popover", domKey);
                          }
                        : undefined}
                      voiceConfig={voice_config}
                      voiceAudio={voice_audio}
                      {voicePlayer}
                      onCopyText={(id, value) => void copyText(id, value)}
                    />
                  {/if}
                </div>
              {/if}
            {:else}
              {const flatConvs = $derived(
                (bounded_content.conversations ?? []).filter((c) =>
                  visibleConvKeys.has(c.conversation_key),
                ),
              )}
              {const flatRedacted = $derived(
                isRedactedVoiceMode
                  ? (bounded_content.redacted_talks ?? []).filter((talk) =>
                      visibleRedactedTalkIds.has(talk.redacted_talk_id),
                    )
                  : !filterMatchingConvs && !filterChangedConvs
                    ? (bounded_content.redacted_talks ?? [])
                    : [],
              )}
              {#if flatConvs.length === 0 && flatRedacted.length === 0}
                {#if !isFullyRedacted}
                  <div
                    class="rounded-xl border border-dashed border-border bg-card/50 px-6 py-10 text-center text-sm text-muted-foreground"
                  >
                    {t.dialogue.reader.noDialogueContent}
                  </div>
                {/if}
              {:else}
                {#each flatConvs as conv (conv.conversation_key)}
                  <PlayscriptConversation
                    {channel}
                    conversation={conv}
                    {locale}
                    {secondaryLocale}
                    {showTechIds}
                    changesMode={queryState.changes}
                    {diffDisplayMode}
                    selectedSpeakers={selectedSpeakerSet}
                    {speakerColors}
                    highlightedLineKey={effectiveHighlightedLineKey}
                    {duplicateNodeIds}
                    onOpenHistory={(target) => {
                      historyTarget = target;
                    }}
                    onOpenSpeakerMenu={openSpeakerMenu}
                    {voiceMenu}
                    voiceConfig={voice_config}
                    voiceAudio={voice_audio}
                    {voicePlayer}
                    onJumpToNode={(convKey, nodeId) => {
                      void scrollToLine(convKey, nodeId, {
                        highlight: true,
                        focus: true,
                        source: "jump",
                      });
                    }}
                    onCopyPermalink={handleCopyPermalink}
                    onCopyLine={(id, text) => void copyText(id, text)}
                    {copiedId}
                  />
                {/each}
                {#if flatRedacted.length > 0}
                  <RedactedTalksSection
                    talks={flatRedacted}
                    {locale}
                    {secondaryLocale}
                    {showTechIds}
                    {copiedId}
                    framed={true}
                    openTalkIds={openRedactedTalkIdSet}
                    onToggleTalk={handleRedactedTalkToggle}
                    hideHeaderExpandButton={true}
                    selectedVoiceCues={hasRedactedVoiceCues ? selectedVoiceCueSet : undefined}
                    voiceCueColors={hasRedactedVoiceCues ? voiceCueColors : undefined}
                    highlightedRedactedKey={effectiveHighlightedRedactedKey}
                    onToggleVoiceCue={hasRedactedVoiceCues
                      ? (cueKey, domKey) => {
                          void toggleVoiceCueSelection(cueKey, "inline-popover", domKey);
                        }
                      : undefined}
                    voiceConfig={voice_config}
                    voiceAudio={voice_audio}
                    {voicePlayer}
                    onCopyText={(id, value) => void copyText(id, value)}
                  />
                {/if}
              {/if}
            {/if}
          </div>
        </div>

        {#if hasBoundedNav}
          <BoundedNavPanel
            {locale}
            {speakers}
            voiceCues={isRedactedVoiceMode ? redactedVoiceCues : []}
            outline={flattened?.outline ?? []}
            {unattachedSummary}
            {sparklines}
            {speakerColors}
            {selectedSpeakers}
            {voiceCueSparklines}
            {voiceCueColors}
            {selectedVoiceCues}
            desktopOpen={desktopPanelOpen}
            mobileOpen={mobilePanelOpen}
            onCloseDesktop={() => {
              desktopPanelOpen = false;
            }}
            onCloseMobile={() => {
              mobilePanelOpen = false;
            }}
            onToggleSpeaker={(name, fromDrawer) => {
              void toggleSpeakerSelection(name, fromDrawer ? "cast-drawer" : "cast-sidebar");
            }}
            onClearSpeakers={() => {
              speakerToggleOpId += 1;
              selectedSpeakers = [];
              filterMatchingConvs = false;
              clearHighlight("speaker");
            }}
            onHoverSpeaker={(name) => {
              hoveredSpeaker = name;
            }}
            onToggleVoiceCue={isRedactedVoiceMode
              ? (cueKey, fromDrawer) => {
                  void toggleVoiceCueSelection(cueKey, fromDrawer ? "cast-drawer" : "cast-sidebar");
                }
              : undefined}
            onClearVoiceCues={() => {
              speakerToggleOpId += 1;
              selectedVoiceCues = [];
              filterMatchingConvs = false;
              clearHighlight("speaker");
            }}
            onHoverVoiceCue={(cueKey) => {
              hoveredVoiceCue = cueKey;
            }}
            onJumpToSubquest={(subquestId) => {
              void scrollToSubquest(subquestId);
            }}
            onJumpToUnattached={() => {
              void scrollToUnattached();
            }}
          />
        {/if}
      </div>
    {:else}
      <div class="flex flex-col gap-4">
        {#if redactedLineCount > 0}
          <nav
            aria-label={t.dialogue.redacted.tabsAriaLabel}
            class="inline-flex w-fit max-w-full flex-wrap items-center gap-0.5 rounded-lg border border-border bg-surface-subtle p-0.5"
          >
            <AppLink
              href={buildDialogueCollectionUrl(collectionId, {
                channel,
                locale,
                secondaryLocale,
                limit: queryState.limit,
              })}
              aria-current={activeView === "conversations" ? "page" : undefined}
              class={cn(
                "inline-flex h-7 items-center gap-1.5 rounded-md px-3 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                activeView === "conversations"
                  ? "bg-primary font-semibold text-primary-foreground"
                  : "text-muted-foreground hover:bg-muted hover:text-foreground",
              )}
            >
              <span>{t.dialogue.redacted.tabConversations}</span>
              <span class="font-mono text-[11px] tabular-nums opacity-85">
                {numberFormatter.format(collection.conversation_count ?? 0)}
              </span>
            </AppLink>
            <AppLink
              href={buildDialogueCollectionUrl(collectionId, {
                channel,
                locale,
                secondaryLocale,
                view: "redacted",
                limit: queryState.limit,
              })}
              aria-current={activeView === "redacted" ? "page" : undefined}
              class={cn(
                "inline-flex h-7 items-center gap-1.5 rounded-md border px-3 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                activeView === "redacted"
                  ? "border-warning-border bg-warning font-semibold text-warning-foreground"
                  : "border-transparent text-muted-foreground hover:bg-muted hover:text-foreground",
              )}
            >
              <EyeOff class="size-3.5 shrink-0" aria-hidden="true" />
              <span>{t.dialogue.redacted.tabRedacted}</span>
              <span class="font-mono text-[11px] tabular-nums opacity-85">
                {redactedTalkCount > 0
                  ? formatMessage(t.dialogue.redacted.talksSummary, {
                      talks: numberFormatter.format(redactedTalkCount),
                      lines: numberFormatter.format(redactedLineCount),
                    })
                  : formatMessage(t.dialogue.reader.redactedBadge, {
                      count: numberFormatter.format(redactedLineCount),
                    })}
              </span>
            </AppLink>
          </nav>
        {/if}

        {#if activeView === "redacted"}
          {@render renderRedactedVoiceCuesCard(true)}

          <div class="flex items-start gap-5">
            <div {@attach runInitialLanding} class="flex min-w-0 flex-1 flex-col gap-3">
              {#if redacted_page !== null && poolRedactedTalks.length === 0 && redacted_page.total_talks > 0 && queryState.page > 1}
                <div
                  class="flex flex-col items-center gap-2 rounded-xl border border-dashed border-border bg-card/50 px-6 py-10 text-center"
                >
                  <p class="text-sm font-semibold text-foreground">
                    {formatMessage(t.dialogue.reader.poolPageOutOfRangeTitle, {
                      page: numberFormatter.format(queryState.page),
                    })}
                  </p>
                  <p class="max-w-md text-xs text-muted-foreground">
                    {formatMessage(t.dialogue.redacted.poolRedactedHeading, {
                      count: numberFormatter.format(redacted_page.total_talks),
                    })}
                  </p>
                  <AppLink
                    href={buildDialogueCollectionUrl(collectionId, {
                      channel,
                      locale,
                      secondaryLocale,
                      view: "redacted",
                      page: 1,
                      limit: queryState.limit,
                    })}
                    prefetch
                    class="inline-flex h-8 items-center rounded-md border border-border bg-surface-subtle px-3 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
                  >
                    {t.dialogue.reader.poolBackToFirstPage}
                  </AppLink>
                </div>
              {:else if poolRedactedTalks.length === 0}
                <div
                  class="flex flex-col items-center gap-2.5 rounded-xl border border-dashed border-border bg-card/50 px-6 py-10 text-center"
                >
                  <p class="text-sm text-muted-foreground">
                    {t.dialogue.redacted.poolRedactedEmpty}
                  </p>
                  <AppLink
                    href={buildDialogueCollectionUrl(collectionId, {
                      channel,
                      locale,
                      secondaryLocale,
                      limit: queryState.limit,
                    })}
                    class="inline-flex h-8 items-center rounded-md border border-border bg-surface-subtle px-3 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
                  >
                    {t.dialogue.redacted.backToConversations}
                  </AppLink>
                </div>
              {:else if activeVoiceCue !== null && visiblePoolRedactedTalks.length === 0}
                <div
                  class="flex flex-col items-center gap-2.5 rounded-xl border border-dashed border-border bg-card/50 px-6 py-10 text-center"
                >
                  <p class="text-sm text-muted-foreground">
                    {t.dialogue.browse.emptyResults}
                  </p>
                  <Button
                    variant="outline"
                    size="sm"
                    onclick={() => {
                      activeVoiceCueKey = null;
                    }}
                  >
                    <X class="size-3.5" aria-hidden="true" />
                    <span>{t.dialogue.redacted.clearCueFilter}</span>
                  </Button>
                </div>
              {:else}
                <section
                  id="redacted-talks"
                  class="flex scroll-mt-[calc(var(--sticky-header-offset)+2rem)] flex-col gap-2.5"
                >
                  <RedactedTalksSection
                    talks={visiblePoolRedactedTalks}
                    {locale}
                    {secondaryLocale}
                    {showTechIds}
                    {copiedId}
                    heading={formatMessage(t.dialogue.redacted.poolRedactedHeading, {
                      count: numberFormatter.format(
                        activeVoiceCue !== null
                          ? visiblePoolRedactedTalks.length
                          : (redacted_page?.total_talks ?? visiblePoolRedactedTalks.length),
                      ),
                    })}
                    voiceConfig={voice_config}
                    voiceAudio={voice_audio}
                    {voicePlayer}
                    onCopyText={(id, value) => void copyText(id, value)}
                  />
                </section>
              {/if}

              {#if redacted_page !== null}
                <PaginationBar
                  page={queryState.page}
                  total={redacted_page.total_talks}
                  limit={queryState.limit}
                  buildPageUrl={(targetPage) =>
                    buildDialogueCollectionUrl(collectionId, {
                      channel,
                      locale,
                      secondaryLocale,
                      view: "redacted",
                      page: targetPage,
                      limit: queryState.limit,
                    })}
                />
              {/if}
            </div>

            {#if (detail.speaker_count ?? 0) > 0}
              <PoolSpeakersPanel
                {channel}
                {collectionId}
                {locale}
                shortSha={bundle.short_sha}
                totalSpeakerCount={detail.speaker_count ?? 0}
                desktopOpen={desktopPanelOpen}
                mobileOpen={mobilePanelOpen}
                onCloseDesktop={() => {
                  desktopPanelOpen = false;
                }}
                onCloseMobile={() => {
                  mobilePanelOpen = false;
                }}
              />
            {/if}
          </div>
        {:else}
          {#if queryState.changes}
            <div
              class="sticky top-0 z-20 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-diff-mod-border bg-card/95 px-3.5 py-2.5 text-xs shadow-sm backdrop-blur-md lg:top-[var(--sticky-header-offset)]"
            >
              <div class="flex flex-wrap items-center gap-2">
                <span class="inline-flex items-center gap-1.5 font-semibold text-foreground">
                  <FileDiff class="size-4 text-diff-mod-foreground" aria-hidden="true" />
                  <span>{t.dialogue.reader.changesBarTitle}</span>
                </span>
                {#if (detail.changelog_new_line_count ?? 0) > 0}
                  <span
                    class="rounded-full border border-diff-add-border bg-diff-add px-2 py-0.5 text-[11px] font-medium text-diff-add-foreground"
                  >
                    {formatMessage(t.changelog.dialogue.addedLinesShort, {
                      count: numberFormatter.format(detail.changelog_new_line_count ?? 0),
                    })}
                  </span>
                {:else if secondaryLocale !== null && (detail.secondary_changelog_new_line_count ?? 0) > 0}
                  <span
                    class="rounded-full border border-diff-add-border bg-diff-add px-2 py-0.5 text-[11px] font-medium text-diff-add-foreground"
                  >
                    {secondaryLocale}
                    {formatMessage(t.changelog.dialogue.addedLinesShort, {
                      count: numberFormatter.format(detail.secondary_changelog_new_line_count ?? 0),
                    })}
                  </span>
                {/if}
                {#if (detail.changelog_modified_line_count ?? 0) > 0}
                  <span
                    class="rounded-full border border-diff-mod-border bg-diff-mod px-2 py-0.5 text-[11px] font-medium text-diff-mod-foreground"
                  >
                    {formatMessage(t.changelog.dialogue.modifiedLinesShort, {
                      count: numberFormatter.format(detail.changelog_modified_line_count ?? 0),
                    })}
                  </span>
                {/if}
                {#if secondaryLocale !== null && (detail.secondary_changelog_modified_line_count ?? 0) > 0}
                  <span
                    class="rounded-full border border-diff-mod-border bg-diff-mod px-2 py-0.5 text-[11px] font-medium text-diff-mod-foreground"
                  >
                    {secondaryLocale}
                    {formatMessage(t.changelog.dialogue.modifiedLinesShort, {
                      count: numberFormatter.format(
                        detail.secondary_changelog_modified_line_count ?? 0,
                      ),
                    })}
                  </span>
                {/if}
                {#if pool_page !== null && pool_page.changes_only}
                  <span class="font-mono text-[11px] text-muted-foreground tabular-nums">
                    {formatMessage(t.dialogue.reader.poolChangedConvsCount, {
                      count: numberFormatter.format(pool_page.total_conversations),
                    })}
                  </span>
                {/if}
              </div>

              <div class="flex flex-wrap items-center gap-2">
                <DiffViewToggle
                  value={diffDisplayMode}
                  onchange={(next) => {
                    diffDisplayMode = next;
                  }}
                />

                <Button
                  variant="outline"
                  size="xs"
                  onclick={() => navigateCollection({ changes: false, page: 1 })}
                >
                  <X class="size-3" aria-hidden="true" />
                  <span>{t.dialogue.reader.exitChangesMode}</span>
                </Button>
              </div>
            </div>
          {/if}

          {#if redactedLineCount > 0}
            <div
              role="status"
              class="flex flex-wrap items-center justify-between gap-2.5 rounded-xl border border-warning-border bg-warning/65 px-3.5 py-2.5 text-xs text-warning-foreground"
            >
              <div class="flex min-w-0 flex-1 items-center gap-2">
                <EyeOff class="size-4 shrink-0" aria-hidden="true" />
                <p class="min-w-0 leading-relaxed">
                  {formatMessage(t.dialogue.reader.redactedBannerPool, {
                    count: numberFormatter.format(redactedLineCount),
                  })}
                </p>
              </div>
              <AppLink
                href={buildDialogueCollectionUrl(collectionId, {
                  channel,
                  locale,
                  secondaryLocale,
                  view: "redacted",
                  limit: queryState.limit,
                })}
                class="inline-flex h-7 shrink-0 items-center gap-1 rounded-md border border-warning-border bg-card/85 px-2.5 text-xs font-medium text-warning-foreground transition-colors hover:bg-card focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
              >
                <span>{t.dialogue.redacted.viewRedactedCta}</span>
                <ArrowRight class="size-3.5" aria-hidden="true" />
              </AppLink>
            </div>
          {/if}

          <div
            class="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border bg-card p-3.5"
          >
            <form onsubmit={handlePoolJumpSubmit} class="flex flex-wrap items-center gap-2">
              <label for="pool-node-jump" class="text-xs font-medium text-muted-foreground">
                {t.dialogue.reader.poolJumpLabel}
              </label>
              <input
                id="pool-node-jump"
                type="text"
                inputmode="numeric"
                bind:value={poolJumpInput}
                placeholder={t.dialogue.reader.poolJumpPlaceholder}
                class="h-8 w-44 rounded-md border border-input bg-background px-2.5 font-mono text-base text-foreground outline-none placeholder:font-sans placeholder:text-xs placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/40 md:text-xs"
              />
              <Button type="submit" variant="default">
                {t.dialogue.reader.poolJumpSubmit}
              </Button>
            </form>

            {#if pool_window !== null}
              <div class="flex flex-wrap items-center gap-1.5">
                <Button
                  variant="outline"
                  size="xs"
                  disabled={poolEarlierHref === null}
                  onclick={() => {
                    if (poolEarlierHref !== null) {
                      router.get(poolEarlierHref);
                    }
                  }}
                >
                  <ChevronLeft class="size-3.5" aria-hidden="true" />
                  <span>{t.dialogue.reader.poolWindowEarlier}</span>
                </Button>
                <Button
                  variant="outline"
                  size="xs"
                  disabled={poolLaterHref === null}
                  onclick={() => {
                    if (poolLaterHref !== null) {
                      router.get(poolLaterHref);
                    }
                  }}
                >
                  <span>{t.dialogue.reader.poolWindowLater}</span>
                  <ChevronRight class="size-3.5" aria-hidden="true" />
                </Button>
                <AppLink
                  href={buildDialogueCollectionUrl(collectionId, {
                    channel,
                    locale,
                    secondaryLocale,
                    changes: queryState.changes,
                  })}
                  class="inline-flex h-7 items-center rounded-md border border-border bg-surface-subtle px-2.5 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                >
                  {t.dialogue.reader.poolBackToPages}
                </AppLink>
              </div>
            {/if}
          </div>

          {#if localizedPoolError !== null}
            <div
              role="alert"
              class="flex items-start gap-2 rounded-lg border border-diff-del-border bg-diff-del px-3.5 py-2.5 text-xs text-diff-del-foreground"
            >
              <CircleX class="size-4 shrink-0" aria-hidden="true" />
              <p class="min-w-0 flex-1">{localizedPoolError}</p>
            </div>
          {/if}

          {#if pool_window !== null}
            <div
              class="rounded-lg border border-primary/30 bg-accent/35 px-3.5 py-2 text-xs text-foreground"
            >
              {formatMessage(t.dialogue.reader.poolWindowBanner, {
                node: pool_window.target_dialog_node_id,
                start: numberFormatter.format(pool_window.start_seq_idx + 1),
                end: numberFormatter.format(pool_window.end_seq_idx + 1),
                total: numberFormatter.format(pool_window.total_conversations),
              })}
            </div>
          {/if}

          <div class="flex items-start gap-5">
            <div {@attach runInitialLanding} class="flex min-w-0 flex-1 flex-col gap-3">
              {#if poolEmptyState !== "non_empty"}
                {#if poolEmptyState === "out_of_range" && pool_page !== null}
                  <div
                    class="flex flex-col items-center gap-2 rounded-xl border border-dashed border-border bg-card/50 px-6 py-10 text-center"
                  >
                    <p class="text-sm font-semibold text-foreground">
                      {formatMessage(t.dialogue.reader.poolPageOutOfRangeTitle, {
                        page: numberFormatter.format(queryState.page),
                      })}
                    </p>
                    <p class="max-w-md text-xs text-muted-foreground">
                      {formatMessage(t.dialogue.reader.poolPageOutOfRangeBody, {
                        total: numberFormatter.format(pool_page.total_conversations),
                      })}
                    </p>
                    <AppLink
                      href={buildDialogueCollectionUrl(collectionId, {
                        channel,
                        locale,
                        secondaryLocale,
                        changes: queryState.changes,
                        page: 1,
                        limit: queryState.limit,
                      })}
                      prefetch
                      class="inline-flex h-8 items-center rounded-md border border-border bg-surface-subtle px-3 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
                    >
                      {t.dialogue.reader.poolBackToFirstPage}
                    </AppLink>
                  </div>
                {:else if poolEmptyState === "no_changes"}
                  {@render renderNoChangesBanner()}
                {:else if !isFullyRedacted}
                  <div
                    class="rounded-xl border border-dashed border-border bg-card/50 px-6 py-10 text-center text-sm text-muted-foreground"
                  >
                    {t.dialogue.reader.noDialogueContent}
                  </div>
                {/if}
              {:else}
                {#each poolConversations as conv (conv.conversation_key)}
                  <PlayscriptConversation
                    {channel}
                    conversation={conv}
                    {locale}
                    {secondaryLocale}
                    {showTechIds}
                    changesMode={queryState.changes}
                    {diffDisplayMode}
                    showConversationHeader={true}
                    highlightedLineKey={effectiveHighlightedLineKey}
                    duplicateNodeIds={poolDuplicateNodeIds}
                    onOpenHistory={(target) => {
                      historyTarget = target;
                    }}
                    onOpenSpeakerMenu={openSpeakerMenu}
                    {voiceMenu}
                    voiceConfig={voice_config}
                    voiceAudio={voice_audio}
                    {voicePlayer}
                    onJumpToNode={(convKey, nodeId) => {
                      void scrollToLine(convKey, nodeId, {
                        highlight: true,
                        focus: true,
                        source: "jump",
                      });
                    }}
                    onCopyPermalink={handleCopyPermalink}
                    onCopyLine={(id, text) => void copyText(id, text)}
                    {copiedId}
                  />
                {/each}
              {/if}

              {#if pool_page !== null}
                <PaginationBar
                  page={queryState.page}
                  total={pool_page.total_conversations}
                  limit={queryState.limit}
                  buildPageUrl={(targetPage) =>
                    buildDialogueCollectionUrl(collectionId, {
                      channel,
                      locale,
                      secondaryLocale,
                      changes: queryState.changes,
                      page: targetPage,
                      limit: queryState.limit,
                    })}
                />
              {/if}
            </div>

            {#if (detail.speaker_count ?? 0) > 0}
              <PoolSpeakersPanel
                {channel}
                {collectionId}
                {locale}
                shortSha={bundle.short_sha}
                totalSpeakerCount={detail.speaker_count ?? 0}
                desktopOpen={desktopPanelOpen}
                mobileOpen={mobilePanelOpen}
                onCloseDesktop={() => {
                  desktopPanelOpen = false;
                }}
                onCloseMobile={() => {
                  mobilePanelOpen = false;
                }}
              />
            {/if}
          </div>
        {/if}
      </div>
    {/if}
  </div>

  <KeyHistoryDrawer
    target={historyTarget}
    {versions}
    shortSha={bundle.short_sha}
    onClose={() => {
      historyTarget = null;
    }}
  />

  <SpeakerActionPopover
    bind:this={speakerPopover}
    isBounded={detail.is_bounded}
    selectedSpeakers={selectedSpeakerSet}
    onToggleSpotlight={(speakerName, target) => {
      const anchor =
        target.convKey !== undefined && target.nodeId !== undefined
          ? { convKey: target.convKey, nodeId: target.nodeId }
          : null;
      void toggleSpeakerSelection(speakerName, "inline-popover", anchor);
    }}
  />

  <VoiceRefsPopover
    bind:this={voicePopover}
    {copiedId}
    onCopyPath={(id, value) => void copyText(id, value)}
    voiceConfig={voice_config}
    voiceAudio={voice_audio}
    {voicePlayer}
  />
</AppShell>
