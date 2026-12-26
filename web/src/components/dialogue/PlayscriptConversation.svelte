<script lang="ts">
  import ArrowUpRight from "@lucide/svelte/icons/arrow-up-right";
  import CircleCheck from "@lucide/svelte/icons/circle-check";
  import CornerDownRight from "@lucide/svelte/icons/corner-down-right";
  import Heart from "@lucide/svelte/icons/heart";
  import Moon from "@lucide/svelte/icons/moon";
  import ScrollText from "@lucide/svelte/icons/scroll-text";
  import Sun from "@lucide/svelte/icons/sun";
  import Undo2 from "@lucide/svelte/icons/undo-2";
  import User from "@lucide/svelte/icons/user";
  import Volume2 from "@lucide/svelte/icons/volume-2";
  import VolumeOff from "@lucide/svelte/icons/volume-off";

  import { DEPTH_MARGIN, localeToHtmlLang } from "@/components/dialogue/dialogue-ui.ts";
  import DialogueLineActions from "@/components/dialogue/DialogueLineActions.svelte";
  import type { SpeakerMenuTarget } from "@/components/dialogue/SpeakerActionPopover.svelte";
  import SpeakerHeader from "@/components/dialogue/SpeakerHeader.svelte";
  import VoiceRefsList, { buildVoiceLangOptions } from "@/components/dialogue/VoiceRefsList.svelte";
  import type { VoiceMenuController } from "@/components/dialogue/VoiceRefsPopover.svelte";
  import AnnotatedText from "@/components/search/AnnotatedText.svelte";
  import DiffView from "@/components/search/DiffView.svelte";
  import type { HistoryTarget } from "@/components/search/KeyHistoryDrawer.svelte";
  import { AppLink, SegmentedToggle, StatusBadge } from "@/components/shared";
  import type {
    ConditionBadgeView,
    ConversationView,
    DialogueLineView,
    VoiceConfigView,
  } from "@/generated/types";
  import { createBilingualGridAttachment } from "@/lib/bilingual-grid.ts";
  import {
    findNarratorDividerNodeIds,
    groupConversationLines,
    hasConversationMetaStrip,
    orderVoiceRefs,
    resolveLineChangeKind,
    type ExitSinkHint,
    type PlayscriptGroup,
  } from "@/lib/dialogue-script.ts";
  import { buildDialogueCollectionUrl, buildDialogueConversationUrl } from "@/lib/dialogue-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";
  import { formatDialogueSpeaker } from "@/lib/text-render.ts";
  import { cn } from "@/lib/utils.ts";
  import type { VoiceAudioController } from "@/lib/voice-audio.svelte.ts";
  import { getAvailableLanguagesForRefs, type VoiceAudioMap } from "@/lib/voice-audio.ts";

  interface Props {
    channel: Channel;
    conversation: ConversationView;
    locale: Locale;
    secondaryLocale: Locale | null;
    showTechIds: boolean;
    changesMode?: boolean;
    diffDisplayMode?: "diff" | "latest";
    selectedSpeakers?: ReadonlySet<string>;
    speakerColors?: ReadonlyMap<string, string>;
    highlightedLineKey?: string | null;
    duplicateNodeIds?: ReadonlySet<number>;
    showConversationHeader?: boolean;
    onOpenHistory: (target: HistoryTarget) => void;
    onOpenSpeakerMenu?: (trigger: HTMLElement, target: SpeakerMenuTarget) => void;
    voiceMenu?: VoiceMenuController;
    voiceConfig?: VoiceConfigView | null;
    voiceAudio?: VoiceAudioMap;
    voicePlayer?: VoiceAudioController;
    onJumpToNode: (convKey: string, nodeId: number) => void;
    onCopyPermalink: (convKey: string, nodeId: number) => void;
    onCopyLine: (id: string, text: string) => void;
    copiedId: string | null;
  }

  let {
    channel,
    conversation,
    locale,
    secondaryLocale,
    showTechIds,
    changesMode = false,
    diffDisplayMode = "diff",
    selectedSpeakers = new Set<string>(),
    speakerColors = new Map<string, string>(),
    highlightedLineKey = null,
    duplicateNodeIds = new Set<number>(),
    showConversationHeader = false,
    onOpenHistory,
    onOpenSpeakerMenu,
    voiceMenu,
    voiceConfig = null,
    voiceAudio = {},
    voicePlayer,
    onJumpToNode,
    onCopyPermalink,
    onCopyLine,
    copiedId,
  }: Props = $props();

  const dt = $derived(i18n.t.dialogue);
  const primaryLang = $derived(localeToHtmlLang(locale));
  const secondaryLang = $derived(secondaryLocale ? localeToHtmlLang(secondaryLocale) : "en");
  const hasSecondary = $derived(secondaryLocale !== null);
  const bilingualGridClass = $derived(
    showTechIds ? "md:grid-cols-2" : "md:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_1.75rem]",
  );

  let hoveredRowIdx = $derived.by<number | null>(() => (void hasSecondary, null));
  let pinnedRowIdx = $derived.by<number | null>(() => (void hasSecondary, null));

  const isBilingualDesktop = (): boolean =>
    hasSecondary && typeof window !== "undefined" && window.innerWidth >= 768;

  const attachBilingualRows = createBilingualGridAttachment({
    onHover: (row) => {
      hoveredRowIdx = isBilingualDesktop() ? row : null;
    },
    onTogglePin: (row) => {
      if (isBilingualDesktop()) pinnedRowIdx = pinnedRowIdx === row ? null : row;
    },
  });

  const groups = $derived<readonly PlayscriptGroup[]>(
    groupConversationLines(conversation.lines ?? [], hasSecondary),
  );
  const narratorDividerNodeIds = $derived(findNarratorDividerNodeIds(conversation));
  const showMetaStrip = $derived(hasConversationMetaStrip(conversation));
  const originBadgeText = $derived.by<string | null>(() => {
    const kind = conversation.origin_kind ?? null;
    const rawLabel = (conversation.origin_label ?? "").trim();
    if (kind === "gift_set") return i18n.fmt(dt.origins.gift_set, { label: rawLabel || "—" });
    return kind !== null ? dt.origins[kind] : rawLabel || null;
  });
  const originBadgeIsData = $derived(conversation.origin_kind == null && originBadgeText !== null);
  const conditions = $derived<readonly ConditionBadgeView[]>(conversation.conditions ?? []);
  const conversationHref = $derived(
    buildDialogueConversationUrl(conversation.conversation_key, {
      channel,
      locale,
      secondaryLocale,
    }),
  );

  const lineKey = (nodeId: number): string => `${conversation.conversation_key}#${nodeId}`;

  const isLineSpotlighted = (line: DialogueLineView): boolean =>
    selectedSpeakers.size > 0 &&
    line.speaker_name != null &&
    selectedSpeakers.has(line.speaker_name);

  const getSpotlightColor = (speakerName: string | null): string | null =>
    speakerName === null || (selectedSpeakers.size > 0 && !selectedSpeakers.has(speakerName))
      ? null
      : (speakerColors.get(speakerName) ?? null);

  const formatCopyText = (line: DialogueLineView): string =>
    hasSecondary && line.secondary?.text
      ? `${line.text ?? ""}\n${line.secondary.text}`
      : (line.text ?? "");

  const groupHasSecondarySpeaker = (group: PlayscriptGroup): boolean =>
    formatDialogueSpeaker({
      speaker_name: group.secondarySpeakerName,
      override_speaker_name: group.secondaryOverrideSpeakerName,
      title_speaker_name: group.secondaryTitleSpeakerName,
    }) !== null;

  function makeGroupSpeakerMenuHandler(
    group: PlayscriptGroup,
  ): ((trigger: HTMLElement, target: SpeakerMenuTarget) => void) | undefined {
    if (onOpenSpeakerMenu === undefined) return undefined;
    const firstNodeId = group.lines[0]?.dialog_node_id;
    return (trigger, target) =>
      onOpenSpeakerMenu(trigger, {
        ...target,
        convKey: conversation.conversation_key,
        ...(firstNodeId !== undefined ? { nodeId: firstNodeId } : {}),
      });
  }

  function resolveStaticCondition(cond: ConditionBadgeView) {
    if (cond.kind === "time_day") return { icon: Sun, text: dt.conditions.time_day };
    if (cond.kind === "time_night") return { icon: Moon, text: dt.conditions.time_night };
    if (cond.kind === "fetter_level" && cond.level != null) {
      return { icon: Heart, text: i18n.fmt(dt.conditions.fetter_level, { level: cond.level }) };
    }
    if (cond.kind === "active_avatar") {
      const name = cond.label?.trim();
      return {
        icon: User,
        text: name
          ? i18n.fmt(dt.conditions.active_avatar_named, { name })
          : dt.conditions.active_avatar,
      };
    }
    return null;
  }

  function lineRowTone(
    group: PlayscriptGroup,
    changeKind: "added" | "modified" | null,
    isTarget: boolean,
    isPinned: boolean,
    isHovered: boolean,
    isSpotlight: boolean,
    isVoicePlaying: boolean,
  ): string {
    if (changesMode && changeKind === "modified") return "border-l-diff-mod-border bg-diff-mod/25";
    if (changesMode && changeKind === "added") return "border-l-diff-add-border bg-diff-add/25";
    if (isTarget) return "border-l-primary bg-accent/55";
    if (isPinned) return "border-l-primary bg-accent/50";
    if (isVoicePlaying) return "border-l-primary/70 bg-accent/30";
    if (isSpotlight) return "border-l-[var(--spot-color)] bg-surface-subtle";
    if (group.isPairedExit) {
      return isHovered ? "border-l-border bg-accent/25" : "border-l-border bg-surface-subtle/80";
    }
    if (group.isChoice) {
      return isHovered ? "border-l-primary/50 bg-accent/35" : "border-l-primary/40 bg-accent/25";
    }
    return isHovered
      ? "border-l-transparent bg-accent/25"
      : "border-l-transparent hover:bg-surface-subtle/60";
  }

  function makeLineActionProps(line: DialogueLineView) {
    const convKey = conversation.conversation_key;
    const nodeId = line.dialog_node_id;
    const copyLineId = `line:${convKey}:${nodeId}`;
    return {
      copiedId,
      copyLineId,
      copyLinkId: `link:${convKey}:${nodeId}`,
      onCopyLine: () => onCopyLine(copyLineId, formatCopyText(line)),
      onCopyPermalink: () => onCopyPermalink(convKey, nodeId),
      onOpenHistory: () =>
        onOpenHistory({
          textKey: line.text_key,
          textSource: "TextMap",
          locale,
          secondaryLocale,
          channel,
        }),
    };
  }
</script>

<svelte:window
  onresize={() => {
    if (typeof window !== "undefined" && window.innerWidth < 768) {
      hoveredRowIdx = null;
      pinnedRowIdx = null;
    }
  }}
/>

{#snippet renderSpeaker(
  group: PlayscriptGroup,
  side: "primary" | "secondary",
  hasSecSpeaker: boolean,
)}
  {const isPri = $derived(side === "primary")}
  {#if isPri || secondaryLocale !== null}
    <SpeakerHeader
      {channel}
      speakerName={isPri ? group.speakerName : group.secondarySpeakerName}
      spotlightSpeakerName={isPri ? undefined : group.speakerName}
      overrideSpeakerName={isPri ? group.overrideSpeakerName : group.secondaryOverrideSpeakerName}
      titleSpeakerName={isPri ? group.titleSpeakerName : group.secondaryTitleSpeakerName}
      locale={isPri ? locale : secondaryLocale!}
      secondaryLocale={isPri ? secondaryLocale : locale}
      accentColor={isPri ? getSpotlightColor(group.speakerName) : undefined}
      showMutedDot={isPri && speakerColors.size > 0 && group.speakerName !== null}
      hideNarratorFallback={isPri ? hasSecSpeaker : true}
      onOpenSpeakerMenu={makeGroupSpeakerMenuHandler(group)}
    />
  {/if}
{/snippet}

{#snippet renderVoiceButton(line: DialogueLineView, key: string)}
  {const voices = $derived(orderVoiceRefs(line.voices))}
  {#if !showTechIds && voices.length > 0 && voiceMenu !== undefined}
    {const audioEnabled = $derived(voiceConfig != null)}
    {const lineHasAudio = $derived(
      audioEnabled && getAvailableLanguagesForRefs(voiceConfig, voiceAudio, voices).length > 0,
    )}
    {const isLinePlaying = $derived(voicePlayer?.isLinePlayingOrLoading(key) ?? false)}
    {const isLinePaused = $derived(voicePlayer?.isLinePaused(key) ?? false)}
    {const buttonLabel = $derived(
      isLinePlaying
        ? dt.voice.playingVoicePopover
        : isLinePaused
          ? dt.voice.pausedVoicePopover
          : audioEnabled && !lineHasAudio
            ? dt.voice.audioUnavailablePopover
            : dt.voice.openVoicePopover,
    )}
    <button
      type="button"
      aria-haspopup="dialog"
      aria-expanded="false"
      data-voice-playing={isLinePlaying ? "true" : undefined}
      data-voice-active={isLinePlaying || isLinePaused ? "true" : undefined}
      data-voice-playable={audioEnabled ? (lineHasAudio ? "true" : "false") : undefined}
      onpointerenter={(e) => {
        if (e.pointerType === "mouse") voiceMenu.preview(e.currentTarget, { lineKey: key, voices });
      }}
      onpointerleave={(e) => {
        if (e.pointerType === "mouse") voiceMenu.scheduleClose(e.currentTarget);
      }}
      onfocusin={(e) => {
        if (e.currentTarget.matches(":focus-visible")) {
          voiceMenu.preview(e.currentTarget, { lineKey: key, voices });
        }
      }}
      onfocusout={(e) => voiceMenu.scheduleClose(e.currentTarget, e.relatedTarget)}
      onclick={(e) => voiceMenu.open(e.currentTarget, { lineKey: key, voices }, e.detail === 0)}
      aria-label={buttonLabel}
      title={isLinePlaying || isLinePaused || (audioEnabled && !lineHasAudio)
        ? buttonLabel
        : undefined}
      class={cn(
        "inline-flex size-6 shrink-0 items-center justify-center rounded-md transition-colors",
        isLinePlaying
          ? "border border-primary/50 bg-accent text-primary shadow-xs"
          : isLinePaused
            ? "border border-border bg-accent/60 text-accent-foreground"
            : audioEnabled
              ? lineHasAudio
                ? "border border-border-subtle bg-card text-foreground/80 hover:border-primary/50 hover:bg-accent hover:text-primary"
                : "text-muted-foreground/35 hover:bg-muted hover:text-muted-foreground"
              : "text-muted-foreground/65 hover:bg-muted hover:text-foreground",
      )}
    >
      {#if audioEnabled && !lineHasAudio}
        <VolumeOff class="size-3.5" aria-hidden="true" />
      {:else}
        <Volume2
          class={cn("size-3.5", isLinePlaying && "motion-safe:animate-pulse")}
          aria-hidden="true"
        />
      {/if}
    </button>
  {/if}
{/snippet}

{#snippet renderTechFooterStrip(line: DialogueLineView)}
  {const voices = $derived(orderVoiceRefs(line.voices))}
  {const key = $derived(lineKey(line.dialog_node_id))}
  {const langOptions = $derived(buildVoiceLangOptions(voiceConfig, voiceAudio, voices))}
  <div class="mt-1.5 flex flex-col gap-1.5 border-t border-border-subtle/70 pt-1.5">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div class="flex min-w-0 flex-wrap items-center gap-1">
        {#each [`#${line.dialog_node_id}`, line.text_key] as tag (tag)}
          <code lang="en" class="archival-code py-0.5">{tag}</code>
        {/each}
      </div>
      <div class="flex shrink-0 items-center gap-1.5">
        {#if langOptions.length > 0 && voicePlayer !== undefined}
          <SegmentedToggle
            options={langOptions}
            value={voicePlayer.resolveLineLang(key, voices) ?? ""}
            onSelect={(lang) => voicePlayer.selectLanguage(lang, key)}
            ariaLabel={dt.voice.languageGroupLabel}
            size="xs"
            allowReselect
          />
        {/if}
        <DialogueLineActions {...makeLineActionProps(line)} />
      </div>
    </div>

    {#if voices.length > 0}
      <VoiceRefsList
        lineKey={key}
        {voices}
        {voiceConfig}
        {voiceAudio}
        {voicePlayer}
        {copiedId}
        copyIdPrefix={`voice:${conversation.conversation_key}:${line.dialog_node_id}`}
        onCopyPath={onCopyLine}
        hideLanguageSwitcher
        variant="inline"
      />
    {/if}
  </div>
{/snippet}

{#snippet renderLineBody(line: DialogueLineView, side: "primary" | "secondary")}
  {const isPrimary = $derived(side === "primary")}
  {const src = $derived(isPrimary ? line : (line.secondary ?? null))}
  {const lang = $derived(isPrimary ? primaryLang : secondaryLang)}
  {#if src !== null && (isPrimary || (src.text ?? "").length > 0)}
    {const change = $derived(changesMode ? (src.change ?? null) : null)}
    {const text = $derived(src.text ?? "")}
    {#if change?.kind === "modified" && diffDisplayMode === "diff" && (change.diff?.length ?? 0) > 0}
      <DiffView
        blocks={change.diff ?? []}
        {text}
        rubies={src.rubies ?? []}
        oldRubies={change.old_rubies}
        {lang}
      />
    {:else}
      <div {lang} class="text-sm leading-relaxed text-foreground">
        <AnnotatedText {text} rubies={src.rubies ?? []} />
      </div>
    {/if}
  {:else if secondaryLocale !== null}
    <p class="text-xs text-muted-foreground italic">
      {i18n.fmt(i18n.t.search.results.noSecondary, { locale: secondaryLocale })}
    </p>
  {/if}
{/snippet}

{#snippet renderBackEdges(line: DialogueLineView)}
  {#if (line.back_edge_ids?.length ?? 0) > 0}
    <div class="mt-1 flex flex-wrap items-center gap-1.5">
      {#each line.back_edge_ids ?? [] as targetNodeId (`back-${line.dialog_node_id}-${targetNodeId}`)}
        <button
          type="button"
          onclick={() => onJumpToNode(conversation.conversation_key, targetNodeId)}
          class="inline-flex items-center gap-1 rounded-md border border-border bg-surface-subtle px-2 py-0.5 font-mono text-[11px] font-medium text-primary transition-colors hover:border-primary/50 hover:bg-accent"
        >
          <Undo2 class="size-3" aria-hidden="true" />
          <span>{i18n.fmt(dt.reader.backEdgeJump, { node: targetNodeId })}</span>
        </button>
      {/each}
    </div>
  {/if}
{/snippet}

{#snippet renderExitHints(hints: readonly ExitSinkHint[], side: "primary" | "secondary")}
  {#if hints.length > 0}
    <div class="mt-1 flex flex-wrap items-center gap-1.5">
      {#each hints as hint (`exit-${side}-${hint.targetNodeId}`)}
        {const hintLabel = $derived(
          (side === "secondary" ? hint.secondaryText || hint.text : hint.text) ||
            `#${hint.targetNodeId}`,
        )}
        <button
          type="button"
          onclick={() => onJumpToNode(conversation.conversation_key, hint.targetNodeId)}
          class="inline-flex items-center gap-1 rounded-md border border-border-subtle bg-surface-subtle px-2 py-0.5 text-[11px] text-muted-foreground transition-colors hover:border-primary/40 hover:text-primary"
        >
          <CornerDownRight class="size-3 shrink-0" aria-hidden="true" />
          <span lang={side === "secondary" ? secondaryLang : primaryLang}>
            {i18n.fmt(dt.reader.orExitHint, { text: hintLabel })}
          </span>
        </button>
      {/each}
    </div>
  {/if}
{/snippet}

{#snippet renderChangeBadge(changeKind: "added" | "modified" | null)}
  {#if changesMode && changeKind !== null}
    <StatusBadge tone={changeKind === "added" ? "add" : "mod"} size="xs">
      {changeKind === "added"
        ? i18n.t.search.results.changeAdded
        : i18n.t.search.results.changeModified}
    </StatusBadge>
  {/if}
{/snippet}

<article
  id={`conv-${conversation.conversation_key}`}
  tabindex="-1"
  data-conversation-key={conversation.conversation_key}
  class="flex scroll-mt-[calc(var(--sticky-header-offset)+4.5rem)] flex-col gap-2 rounded-xl border border-border-subtle bg-card/70 px-3.5 py-3 transition-colors outline-none sm:px-4"
>
  {#if showConversationHeader || showTechIds}
    <header
      class="flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle pb-2 text-xs text-muted-foreground"
    >
      <div class="flex flex-wrap items-center gap-2 font-mono">
        {#if conversation.talk_id != null}
          <span lang="en">talk:{conversation.talk_id}</span>
        {/if}
        {#if conversation.talk_type}
          <span lang="en" class="archival-code">{conversation.talk_type}</span>
        {/if}
        <span lang="en" class="text-[11px] opacity-80">{conversation.conversation_key}</span>
      </div>
      <AppLink
        href={conversationHref}
        aria-label={dt.reader.openConversation}
        title={dt.reader.openConversation}
        class="archival-icon-btn hover:border-primary/40 hover:text-primary"
      >
        <ArrowUpRight class="size-3.5" aria-hidden="true" />
      </AppLink>
    </header>
  {/if}

  {#if showMetaStrip}
    <div class="flex flex-wrap items-center gap-1.5 border-b border-border-subtle/70 pb-2 text-xs">
      {#if originBadgeText !== null}
        <span
          lang={originBadgeIsData ? primaryLang : undefined}
          class={cn(
            "inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium",
            conversation.origin_kind === "gift_set"
              ? "border-primary/35 bg-accent/45 text-accent-foreground"
              : conversation.origin_kind === "narrator"
                ? "border-border-subtle bg-surface-subtle text-muted-foreground"
                : "border-border bg-surface-subtle text-foreground",
          )}
        >
          {originBadgeText}
        </span>
      {/if}

      {#each conditions as cond, cIdx (`cond:${conversation.conversation_key}:${cond.kind}:${cond.quest_id ?? ""}:${cond.level ?? ""}:${cond.label ?? ""}:${cIdx}`)}
        {#if (cond.kind === "quest_complete" || cond.kind === "quest_active") && cond.quest_id != null}
          {const questTitle = $derived(cond.quest_title?.trim() || `quest:${cond.quest_id}`)}
          {const isComplete = $derived(cond.kind === "quest_complete")}
          <AppLink
            href={buildDialogueCollectionUrl(`quest:${cond.quest_id}`, {
              channel,
              locale,
              secondaryLocale,
            })}
            class="inline-flex items-center gap-1 rounded-full border border-border-subtle bg-card px-2 py-0.5 text-[11px] text-muted-foreground transition-colors hover:border-primary/50 hover:text-primary"
          >
            {#if isComplete}
              <CircleCheck class="size-3 shrink-0" aria-hidden="true" />
            {:else}
              <ScrollText class="size-3 shrink-0" aria-hidden="true" />
            {/if}
            <span>
              {i18n.fmt(isComplete ? dt.conditions.quest_complete : dt.conditions.quest_active, {
                title: questTitle,
              })}
            </span>
          </AppLink>
        {:else}
          {const staticCond = $derived(resolveStaticCondition(cond))}
          {#if staticCond !== null}
            {const Icon = $derived(staticCond.icon)}
            <span
              class="inline-flex items-center gap-1 rounded-full border border-border-subtle bg-surface-subtle px-2 py-0.5 text-[11px] text-muted-foreground tabular-nums"
            >
              <Icon class="size-3 shrink-0" aria-hidden="true" />
              <span>{staticCond.text}</span>
            </span>
          {/if}
        {/if}
      {/each}
    </div>
  {/if}

  <div {@attach attachBilingualRows} class="flex flex-col gap-3">
    {#each groups as group, groupIdx (group.id)}
      {const clampedDepth = $derived(Math.min(group.branchDepth, 4))}
      {const firstGroupLine = $derived(group.lines[0])}
      {#if groupIdx > 0 && firstGroupLine !== undefined && narratorDividerNodeIds.has(firstGroupLine.dialog_node_id)}
        <hr class="my-1.5 border-0 border-t border-dashed border-border-subtle" />
      {/if}
      <div
        class={cn(
          "flex flex-col gap-1.5",
          clampedDepth > 0 && "border-l-2 border-border pl-3",
          DEPTH_MARGIN[clampedDepth],
        )}
      >
        {#if !group.isChoice}
          {#if hasSecondary && secondaryLocale !== null}
            {const hasSecSpeaker = $derived(groupHasSecondarySpeaker(group))}
            <div
              class={cn(
                "flex flex-col gap-1 border-l-2 border-transparent px-2.5 md:grid md:gap-0",
                bilingualGridClass,
              )}
            >
              <div class="min-w-0 md:pr-4">
                {@render renderSpeaker(group, "primary", hasSecSpeaker)}
              </div>
              {#if hasSecSpeaker}
                <div
                  class="min-w-0 opacity-80 md:border-l md:border-border-subtle md:pl-4 md:opacity-100"
                >
                  {@render renderSpeaker(group, "secondary", true)}
                </div>
              {:else}
                <div class="hidden md:block"></div>
              {/if}
              {#if !showTechIds}
                <div class="hidden md:block" aria-hidden="true"></div>
              {/if}
            </div>
          {:else}
            <div class="border-l-2 border-transparent px-2.5">
              {@render renderSpeaker(group, "primary", false)}
            </div>
          {/if}
        {/if}

        <div class="flex flex-col gap-1">
          {#each group.lines as line, lineIdx (`${conversation.conversation_key}:${line.dialog_node_id}:${line.seq_idx}`)}
            {#if lineIdx > 0 && narratorDividerNodeIds.has(line.dialog_node_id)}
              <hr class="my-1.5 border-0 border-t border-dashed border-border-subtle" />
            {/if}
            {const key = $derived(lineKey(line.dialog_node_id))}
            {const changeKind = $derived(resolveLineChangeKind(line))}
            {const primaryChangeKind = $derived(line.change?.kind ?? null)}
            {const secondaryChangeKind = $derived(line.secondary?.change?.kind ?? null)}
            {const showSecBadge = $derived(
              !group.isChoice && changesMode && secondaryChangeKind !== null,
            )}
            {const isTarget = $derived(highlightedLineKey === key)}
            {const isSpotlight = $derived(isLineSpotlighted(line))}
            {const spotColor = $derived(
              isSpotlight && line.speaker_name ? speakerColors.get(line.speaker_name) : undefined,
            )}
            {const isPinned = $derived(hasSecondary && pinnedRowIdx === line.seq_idx)}
            {const isHovered = $derived(
              hasSecondary && !isPinned && hoveredRowIdx === line.seq_idx,
            )}
            {const isVoicePlaying = $derived(voicePlayer?.isLinePlayingOrLoading(key) ?? false)}
            {const hasVoiceButton = $derived(
              !group.isChoice &&
                !showTechIds &&
                (line.voices?.length ?? 0) > 0 &&
                voiceMenu !== undefined,
            )}
            <div
              id={duplicateNodeIds.has(line.dialog_node_id)
                ? undefined
                : `node-${line.dialog_node_id}`}
              tabindex="-1"
              data-conv-key={conversation.conversation_key}
              data-node-id={String(line.dialog_node_id)}
              data-bilingual-row={hasSecondary ? line.seq_idx : undefined}
              data-pinned={isPinned ? "true" : undefined}
              data-voice-playing={isVoicePlaying ? "true" : undefined}
              class={cn(
                "group/line relative scroll-mt-[calc(var(--sticky-header-offset)+4.5rem)] rounded-lg border-l-2 px-2.5 py-1.5 transition-colors outline-none",
                lineRowTone(
                  group,
                  changeKind,
                  isTarget,
                  isPinned,
                  isHovered,
                  isSpotlight,
                  isVoicePlaying,
                ),
                isTarget && "border-l-primary ring-2 ring-primary/60",
              )}
              style:--spot-color={!changesMode && isSpotlight && spotColor && !isTarget
                ? spotColor
                : "var(--primary)"}
            >
              {#if group.isChoice}
                <div class="mb-1 flex flex-wrap items-center justify-between gap-2">
                  <div class="flex items-center gap-1.5">
                    <CornerDownRight
                      class={cn(
                        "size-3.5",
                        group.isPairedExit ? "text-muted-foreground" : "text-primary",
                      )}
                      aria-hidden="true"
                    />
                    <span
                      class={cn(
                        "inline-flex items-center rounded-full border bg-card px-2 py-px text-[11px] font-medium",
                        group.isPairedExit
                          ? "border-border text-muted-foreground"
                          : "border-primary/30 text-primary",
                      )}
                    >
                      {dt.reader.choiceBadge}
                    </span>
                    {@render renderChangeBadge(changeKind)}
                    {@render renderVoiceButton(line, key)}
                  </div>
                  {#if !showTechIds}
                    <DialogueLineActions {...makeLineActionProps(line)} mode="choice" />
                  {/if}
                </div>
              {/if}

              {#if hasSecondary && secondaryLocale !== null}
                <div class={cn("flex items-start gap-2 md:grid md:gap-0", bilingualGridClass)}>
                  <div class="flex min-w-0 flex-1 flex-col gap-1.5 md:contents">
                    <div class="flex min-w-0 flex-col gap-1 md:pr-4">
                      {#if !group.isChoice && changesMode && primaryChangeKind !== null}
                        <div>{@render renderChangeBadge(primaryChangeKind)}</div>
                      {/if}
                      {@render renderLineBody(line, "primary")}
                      <div class="hidden md:block">
                        {@render renderBackEdges(line)}
                        {@render renderExitHints(group.exitHints, "primary")}
                      </div>
                    </div>
                    <div
                      class="flex min-w-0 flex-col gap-1 rounded-md border border-border-subtle bg-surface-subtle/70 px-2.5 py-1.5 md:rounded-none md:border-0 md:border-l md:border-border-subtle md:bg-transparent md:px-0 md:py-0 md:pl-4"
                    >
                      <div
                        class={cn("items-center gap-1.5", showSecBadge ? "flex" : "flex md:hidden")}
                      >
                        <span
                          lang="en"
                          class="font-mono text-[10px] font-medium text-muted-foreground md:hidden"
                        >
                          {secondaryLocale}
                        </span>
                        {#if showSecBadge}
                          {@render renderChangeBadge(secondaryChangeKind)}
                        {/if}
                      </div>
                      {@render renderLineBody(line, "secondary")}
                      <div class="hidden md:block">
                        {@render renderExitHints(group.exitHints, "secondary")}
                      </div>
                    </div>
                    <div class="md:hidden">
                      {@render renderBackEdges(line)}
                      {@render renderExitHints(group.exitHints, "primary")}
                    </div>
                  </div>
                  {#if !showTechIds}
                    <div
                      class={cn(
                        "shrink-0 items-start justify-end",
                        hasVoiceButton ? "flex" : "hidden md:flex",
                      )}
                    >
                      {#if !group.isChoice}
                        {@render renderVoiceButton(line, key)}
                      {/if}
                    </div>
                  {/if}
                </div>
              {:else}
                <div class="flex items-start gap-2">
                  <div class="min-w-0 flex-1">
                    {#if !group.isChoice && changesMode && changeKind !== null}
                      <div class="mb-1">{@render renderChangeBadge(changeKind)}</div>
                    {/if}
                    {@render renderLineBody(line, "primary")}
                    {@render renderBackEdges(line)}
                    {@render renderExitHints(group.exitHints, "primary")}
                  </div>
                  {#if hasVoiceButton}
                    <div class="shrink-0">{@render renderVoiceButton(line, key)}</div>
                  {/if}
                </div>
              {/if}

              {#if showTechIds}
                {@render renderTechFooterStrip(line)}
              {:else if !group.isChoice}
                <DialogueLineActions
                  {...makeLineActionProps(line)}
                  mode="floating"
                  {hasVoiceButton}
                />
              {/if}
            </div>
          {/each}
        </div>
      </div>
    {/each}
  </div>
</article>
