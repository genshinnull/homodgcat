<script lang="ts">
  import ArrowRight from "@lucide/svelte/icons/arrow-right";
  import ArrowUpRight from "@lucide/svelte/icons/arrow-up-right";
  import Check from "@lucide/svelte/icons/check";
  import CircleCheck from "@lucide/svelte/icons/circle-check";
  import Clock from "@lucide/svelte/icons/clock";
  import Copy from "@lucide/svelte/icons/copy";
  import CornerDownRight from "@lucide/svelte/icons/corner-down-right";
  import Heart from "@lucide/svelte/icons/heart";
  import Link2 from "@lucide/svelte/icons/link-2";
  import Moon from "@lucide/svelte/icons/moon";
  import ScrollText from "@lucide/svelte/icons/scroll-text";
  import Sun from "@lucide/svelte/icons/sun";
  import Undo2 from "@lucide/svelte/icons/undo-2";
  import User from "@lucide/svelte/icons/user";
  import Volume2 from "@lucide/svelte/icons/volume-2";

  import type { SpeakerMenuTarget } from "@/components/dialogue/SpeakerActionPopover.svelte";
  import SpeakerHeader from "@/components/dialogue/SpeakerHeader.svelte";
  import type { VoiceMenuController } from "@/components/dialogue/VoiceRefsPopover.svelte";
  import AnnotatedText from "@/components/search/AnnotatedText.svelte";
  import DiffView from "@/components/search/DiffView.svelte";
  import type { HistoryTarget } from "@/components/search/KeyHistoryDrawer.svelte";
  import { AppLink } from "@/components/shared";
  import type { ConditionBadgeView, ConversationView, DialogueLineView } from "@/generated/types";
  import { createBilingualGridAttachment } from "@/lib/bilingual-grid.ts";
  import {
    findNarratorDividerNodeIds,
    getConversationNextTalks,
    groupConversationLines,
    hasConversationMetaStrip,
    orderVoiceRefs,
    resolveLineChangeKind,
    splitVoicePath,
    type ExitSinkHint,
    type PlayscriptGroup,
  } from "@/lib/dialogue-script.ts";
  import { buildDialogueCollectionUrl, buildDialogueConversationUrl } from "@/lib/dialogue-url.ts";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";
  import { formatDialogueSpeaker } from "@/lib/text-render.ts";
  import { cn } from "@/lib/utils.ts";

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
    highlightedConvKey?: string | null;
    duplicateNodeIds?: ReadonlySet<number>;
    showConversationHeader?: boolean;
    onOpenHistory: (target: HistoryTarget) => void;
    onOpenSpeakerMenu?: (trigger: HTMLElement, target: SpeakerMenuTarget) => void;
    voiceMenu?: VoiceMenuController;
    onJumpToNode: (convKey: string, nodeId: number) => void;
    onJumpToConversation?: (convKey: string) => void;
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
    highlightedConvKey = null,
    duplicateNodeIds = new Set<number>(),
    showConversationHeader = false,
    onOpenHistory,
    onOpenSpeakerMenu,
    voiceMenu,
    onJumpToNode,
    onJumpToConversation,
    onCopyPermalink,
    onCopyLine,
    copiedId,
  }: Props = $props();

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const travelerBadgeMinWidth = $derived(uiLang === "zh-Hans" ? "min-w-9" : "min-w-13");
  const primaryLang = $derived(locale === "CHS" ? "zh-Hans" : "en");
  const secondaryLang = $derived(secondaryLocale === "CHS" ? "zh-Hans" : "en");
  const hasSecondary = $derived(secondaryLocale !== null);
  const bilingualGridClass = $derived(
    showTechIds ? "md:grid-cols-2" : "md:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_1.75rem]",
  );

  let hoveredRowIdx = $derived.by<number | null>(() => {
    void hasSecondary;
    return null;
  });
  let pinnedRowIdx = $derived.by<number | null>(() => {
    void hasSecondary;
    return null;
  });

  function isBilingualDesktop(): boolean {
    return hasSecondary && typeof window !== "undefined" && window.innerWidth >= 768;
  }

  function handleWindowResize(): void {
    if (typeof window !== "undefined" && window.innerWidth < 768) {
      hoveredRowIdx = null;
      pinnedRowIdx = null;
    }
  }

  const attachBilingualRows = createBilingualGridAttachment({
    onHover: (row) => {
      hoveredRowIdx = isBilingualDesktop() ? row : null;
    },
    onTogglePin: (row) => {
      if (isBilingualDesktop()) {
        pinnedRowIdx = pinnedRowIdx === row ? null : row;
      }
    },
  });

  const groups = $derived<readonly PlayscriptGroup[]>(
    groupConversationLines(conversation.lines ?? [], hasSecondary),
  );
  const narratorDividerNodeIds = $derived(findNarratorDividerNodeIds(conversation));
  const nextTalks = $derived(getConversationNextTalks(conversation));
  const showMetaStrip = $derived(hasConversationMetaStrip(conversation));
  const isConvHighlighted = $derived(highlightedConvKey === conversation.conversation_key);
  const originBadgeText = $derived.by<string | null>(() => {
    const kind = conversation.origin_kind ?? null;
    const rawLabel = (conversation.origin_label ?? "").trim();
    if (kind === "gift_set") {
      return rawLabel.length > 0
        ? formatMessage(t.dialogue.origins.gift_set, { label: rawLabel })
        : formatMessage(t.dialogue.origins.gift_set, { label: "—" });
    }
    if (kind !== null) {
      return t.dialogue.origins[kind];
    }
    return rawLabel.length > 0 ? rawLabel : null;
  });
  const originBadgeIsData = $derived(
    (conversation.origin_kind === null || conversation.origin_kind === undefined) &&
      originBadgeText !== null,
  );
  const conditions = $derived<readonly ConditionBadgeView[]>(conversation.conditions ?? []);

  const conversationHref = $derived(
    buildDialogueConversationUrl(conversation.conversation_key, {
      channel,
      locale,
      secondaryLocale,
    }),
  );

  function lineKey(nodeId: number): string {
    return `${conversation.conversation_key}#${nodeId}`;
  }

  function isLineSpotlighted(line: DialogueLineView): boolean {
    return (
      selectedSpeakers.size > 0 &&
      line.speaker_name !== null &&
      line.speaker_name !== undefined &&
      selectedSpeakers.has(line.speaker_name)
    );
  }

  function getSpotlightColor(speakerName: string | null): string | null {
    if (speakerName === null) {
      return null;
    }
    if (selectedSpeakers.size > 0) {
      return selectedSpeakers.has(speakerName) ? (speakerColors.get(speakerName) ?? null) : null;
    }
    return speakerColors.get(speakerName) ?? null;
  }

  function formatCopyText(line: DialogueLineView): string {
    const primary = line.text ?? "";
    if (hasSecondary && line.secondary?.text) {
      return `${primary}\n${line.secondary.text}`;
    }
    return primary;
  }

  function travelerLabel(gender: number | undefined): string | null {
    if (gender === 2) {
      return t.dialogue.voice.travelerAether;
    }
    if (gender === 1) {
      return t.dialogue.voice.travelerLumine;
    }
    return null;
  }
  function groupHasSecondarySpeaker(group: PlayscriptGroup): boolean {
    return (
      formatDialogueSpeaker({
        speaker_name: group.secondarySpeakerName,
        override_speaker_name: group.secondaryOverrideSpeakerName,
        title_speaker_name: group.secondaryTitleSpeakerName,
      }) !== null
    );
  }

  function makeGroupSpeakerMenuHandler(
    group: PlayscriptGroup,
  ): ((trigger: HTMLElement, target: SpeakerMenuTarget) => void) | undefined {
    if (onOpenSpeakerMenu === undefined) {
      return undefined;
    }
    const firstNodeId = group.lines[0]?.dialog_node_id;
    return (trigger, target) => {
      onOpenSpeakerMenu(trigger, {
        ...target,
        convKey: conversation.conversation_key,
        ...(firstNodeId !== undefined ? { nodeId: firstNodeId } : {}),
      });
    };
  }
</script>

<svelte:window onresize={handleWindowResize} />

{#snippet renderVoiceButton(line: DialogueLineView, key: string)}
  {@const voices = orderVoiceRefs(line.voices)}
  {#if !showTechIds && voices.length > 0 && voiceMenu !== undefined}
    <button
      type="button"
      aria-haspopup="dialog"
      aria-expanded="false"
      onpointerenter={(event) => {
        if (event.pointerType === "mouse") {
          voiceMenu.preview(event.currentTarget, {
            lineKey: key,
            voices,
          });
        }
      }}
      onpointerleave={(event) => {
        if (event.pointerType === "mouse") {
          voiceMenu.scheduleClose(event.currentTarget);
        }
      }}
      onfocusin={(event) => {
        if (event.currentTarget.matches(":focus-visible")) {
          voiceMenu.preview(event.currentTarget, {
            lineKey: key,
            voices,
          });
        }
      }}
      onfocusout={(event) => {
        voiceMenu.scheduleClose(event.currentTarget, event.relatedTarget);
      }}
      onclick={(event) =>
        voiceMenu.open(
          event.currentTarget,
          {
            lineKey: key,
            voices,
          },
          event.detail === 0,
        )}
      aria-label={t.dialogue.voice.openVoicePopover}
      class="inline-flex size-6 shrink-0 items-center justify-center rounded-md text-muted-foreground/65 transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
    >
      <Volume2 class="size-3.5" aria-hidden="true" />
    </button>
  {/if}
{/snippet}

{#snippet renderActionButtons(line: DialogueLineView, copyLineId: string, copyLinkId: string)}
  <button
    type="button"
    onclick={() => onCopyLine(copyLineId, formatCopyText(line))}
    aria-label={t.dialogue.reader.copyLine}
    title={copiedId === copyLineId ? t.search.results.copiedText : t.dialogue.reader.copyLine}
    class="inline-flex size-6 items-center justify-center rounded-md border border-border-subtle bg-card text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
  >
    {#if copiedId === copyLineId}
      <Check class="size-3 text-diff-add-foreground" aria-hidden="true" />
    {:else}
      <Copy class="size-3" aria-hidden="true" />
    {/if}
  </button>
  <button
    type="button"
    onclick={() => onCopyPermalink(conversation.conversation_key, line.dialog_node_id)}
    aria-label={t.dialogue.reader.copyPermalink}
    title={copiedId === copyLinkId
      ? t.dialogue.reader.copiedPermalink
      : t.dialogue.reader.copyPermalink}
    class="inline-flex size-6 items-center justify-center rounded-md border border-border-subtle bg-card text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
  >
    {#if copiedId === copyLinkId}
      <Check class="size-3 text-diff-add-foreground" aria-hidden="true" />
    {:else}
      <Link2 class="size-3" aria-hidden="true" />
    {/if}
  </button>
  <button
    type="button"
    onclick={() =>
      onOpenHistory({
        textKey: line.text_key,
        textSource: "TextMap",
        locale,
        secondaryLocale,
        channel,
      })}
    aria-label={t.search.results.historyButton}
    title={t.search.results.historyButton}
    class="inline-flex size-6 items-center justify-center rounded-md border border-border-subtle bg-card text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
  >
    <Clock class="size-3" aria-hidden="true" />
  </button>
{/snippet}

{#snippet renderTechFooterStrip(line: DialogueLineView)}
  {@const voices = orderVoiceRefs(line.voices)}
  {@const hasTravelerLabels = voices.some((voice) => voice.gender === 1 || voice.gender === 2)}
  {@const copyLineId = `line:${conversation.conversation_key}:${line.dialog_node_id}`}
  {@const copyLinkId = `link:${conversation.conversation_key}:${line.dialog_node_id}`}
  <div class="mt-1.5 flex flex-col gap-1.5 border-t border-border-subtle/70 pt-1.5">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div class="flex min-w-0 flex-wrap items-center gap-1">
        <code
          lang="en"
          class="rounded border border-border-subtle bg-surface-subtle px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground"
        >
          #{line.dialog_node_id}
        </code>
        <code
          lang="en"
          class="rounded border border-border-subtle bg-surface-subtle px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground"
        >
          {line.text_key}
        </code>
      </div>
      <div class="flex shrink-0 items-center gap-1">
        {@render renderActionButtons(line, copyLineId, copyLinkId)}
      </div>
    </div>

    {#if voices.length > 0}
      <ul class="flex flex-col gap-1">
        {#each voices as voice, idx (`tech-voice:${conversation.conversation_key}:${line.dialog_node_id}:${idx}:${voice.source_file}`)}
          {@const voiceCopyId = `voice:${conversation.conversation_key}:${line.dialog_node_id}:${idx}`}
          {@const genderLabel = travelerLabel(voice.gender)}
          {@const pathParts = splitVoicePath(voice.source_file)}
          <li class="flex min-w-0 items-center gap-1.5 font-mono text-[11px]">
            <Volume2 class="size-3 shrink-0 text-muted-foreground/75" aria-hidden="true" />
            {#if hasTravelerLabels}
              {#if genderLabel !== null}
                <span
                  class={cn(
                    "inline-flex shrink-0 items-center justify-center rounded border border-border-subtle bg-surface-subtle px-1.5 py-px font-sans text-[10px] font-medium text-foreground",
                    travelerBadgeMinWidth,
                  )}
                >
                  {genderLabel}
                </span>
              {:else}
                <span class={cn("inline-block shrink-0", travelerBadgeMinWidth)} aria-hidden="true"
                ></span>
              {/if}
            {/if}
            <code lang="en" class="min-w-0 break-all select-all">
              {#if pathParts.dir}<span class="text-muted-foreground">
                  {pathParts.dir}
                </span>{/if}<span class="font-medium text-foreground">{pathParts.filename}</span>
            </code>
            <button
              type="button"
              onclick={() => onCopyLine(voiceCopyId, voice.source_file)}
              aria-label={t.dialogue.voice.copyVoicePath}
              title={copiedId === voiceCopyId
                ? t.dialogue.voice.copiedVoicePath
                : t.dialogue.voice.copyVoicePath}
              class="inline-flex size-5 shrink-0 items-center justify-center rounded text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
            >
              {#if copiedId === voiceCopyId}
                <Check class="size-3 text-diff-add-foreground" aria-hidden="true" />
              {:else}
                <Copy class="size-3" aria-hidden="true" />
              {/if}
            </button>
          </li>
        {/each}
      </ul>
    {/if}
  </div>
{/snippet}

{#snippet renderLineBody(line: DialogueLineView, side: "primary" | "secondary")}
  {#if side === "primary"}
    {@const change = changesMode ? (line.change ?? null) : null}
    {@const primaryText = line.text ?? ""}
    {#if change?.kind === "modified" && diffDisplayMode === "diff" && (change.diff?.length ?? 0) > 0}
      <DiffView
        blocks={change.diff ?? []}
        text={primaryText}
        rubies={line.rubies ?? []}
        oldRubies={change.old_rubies}
        lang={primaryLang}
      />
    {:else}
      <div lang={primaryLang} class="text-sm leading-relaxed text-foreground">
        <AnnotatedText text={primaryText} rubies={line.rubies ?? []} />
      </div>
    {/if}
  {:else if line.secondary}
    {@const secChange = changesMode ? (line.secondary.change ?? null) : null}
    {@const secText = line.secondary.text ?? ""}
    {#if secChange?.kind === "modified" && diffDisplayMode === "diff" && (secChange.diff?.length ?? 0) > 0}
      <DiffView
        blocks={secChange.diff ?? []}
        text={secText}
        rubies={line.secondary.rubies ?? []}
        oldRubies={secChange.old_rubies}
        lang={secondaryLang}
      />
    {:else if secText.length > 0}
      <div lang={secondaryLang} class="text-sm leading-relaxed text-foreground">
        <AnnotatedText text={secText} rubies={line.secondary.rubies ?? []} />
      </div>
    {:else if secondaryLocale !== null}
      <p class="text-xs text-muted-foreground italic">
        {formatMessage(t.search.results.noSecondary, { locale: secondaryLocale })}
      </p>
    {/if}
  {:else if secondaryLocale !== null}
    <p class="text-xs text-muted-foreground italic">
      {formatMessage(t.search.results.noSecondary, { locale: secondaryLocale })}
    </p>
  {/if}
{/snippet}

{#snippet renderHoverActions(
  line: DialogueLineView,
  mode: "choice" | "floating",
  hasVoiceButton = false,
)}
  {@const copyLineId = `line:${conversation.conversation_key}:${line.dialog_node_id}`}
  {@const copyLinkId = `link:${conversation.conversation_key}:${line.dialog_node_id}`}
  <div
    class={cn(
      mode === "floating"
        ? cn(
            "mt-1.5 hidden min-w-0 flex-wrap items-center justify-end gap-1 group-focus-within/line:flex sm:pointer-events-none sm:absolute sm:top-1 sm:z-10 sm:mt-0 sm:flex sm:flex-nowrap sm:rounded-lg sm:border sm:border-border-subtle sm:bg-card/95 sm:p-0.5 sm:opacity-0 sm:shadow-sm sm:backdrop-blur-xs sm:transition-opacity sm:group-hover/line:pointer-events-auto sm:group-hover/line:opacity-100 sm:has-focus-visible:pointer-events-auto sm:has-focus-visible:opacity-100 sm:[@media(hover:none)]:group-focus-within/line:pointer-events-auto sm:[@media(hover:none)]:group-focus-within/line:opacity-100",
            hasVoiceButton ? "sm:right-10" : "sm:right-2",
          )
        : "pointer-events-none flex min-w-0 flex-wrap items-center gap-1 opacity-0 transition-opacity group-hover/line:pointer-events-auto group-hover/line:opacity-100 has-focus-visible:pointer-events-auto has-focus-visible:opacity-100 [@media(hover:none)]:group-focus-within/line:pointer-events-auto [@media(hover:none)]:group-focus-within/line:opacity-100",
    )}
  >
    {@render renderActionButtons(line, copyLineId, copyLinkId)}
  </div>
{/snippet}

{#snippet renderBackEdges(line: DialogueLineView)}
  {#if (line.back_edge_ids?.length ?? 0) > 0}
    <div class="mt-1 flex flex-wrap items-center gap-1.5">
      {#each line.back_edge_ids ?? [] as targetNodeId (`back-${line.dialog_node_id}-${targetNodeId}`)}
        <button
          type="button"
          onclick={() => onJumpToNode(conversation.conversation_key, targetNodeId)}
          class="inline-flex items-center gap-1 rounded-md border border-border bg-surface-subtle px-2 py-0.5 font-mono text-[11px] font-medium text-primary transition-colors hover:border-primary/50 hover:bg-accent focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
        >
          <Undo2 class="size-3" aria-hidden="true" />
          <span>{formatMessage(t.dialogue.reader.backEdgeJump, { node: targetNodeId })}</span>
        </button>
      {/each}
    </div>
  {/if}
{/snippet}

{#snippet renderExitHints(hints: readonly ExitSinkHint[], side: "primary" | "secondary")}
  {#if hints.length > 0}
    <div class="mt-1 flex flex-wrap items-center gap-1.5">
      {#each hints as hint (`exit-${side}-${hint.targetNodeId}`)}
        {@const hintLabel =
          side === "secondary"
            ? hint.secondaryText || hint.text || `#${hint.targetNodeId}`
            : hint.text || `#${hint.targetNodeId}`}
        <button
          type="button"
          onclick={() => onJumpToNode(conversation.conversation_key, hint.targetNodeId)}
          class="inline-flex items-center gap-1 rounded-md border border-border-subtle bg-surface-subtle px-2 py-0.5 text-[11px] text-muted-foreground transition-colors hover:border-primary/40 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
        >
          <CornerDownRight class="size-3 shrink-0" aria-hidden="true" />
          <span lang={side === "secondary" ? secondaryLang : primaryLang}>
            {formatMessage(t.dialogue.reader.orExitHint, { text: hintLabel })}
          </span>
        </button>
      {/each}
    </div>
  {/if}
{/snippet}

{#snippet renderChangeBadge(changeKind: "added" | "modified" | null)}
  {#if changesMode && changeKind === "added"}
    <span
      class="inline-flex shrink-0 items-center rounded-full border border-diff-add-border bg-diff-add px-1.5 py-px text-[10px] font-medium text-diff-add-foreground"
    >
      {t.search.results.changeAdded}
    </span>
  {:else if changesMode && changeKind === "modified"}
    <span
      class="inline-flex shrink-0 items-center rounded-full border border-diff-mod-border bg-diff-mod px-1.5 py-px text-[10px] font-medium text-diff-mod-foreground"
    >
      {t.search.results.changeModified}
    </span>
  {/if}
{/snippet}

<article
  id={`conv-${conversation.conversation_key}`}
  tabindex="-1"
  data-conversation-key={conversation.conversation_key}
  class={cn(
    "flex scroll-mt-[calc(var(--sticky-header-offset)+4.5rem)] flex-col gap-2 rounded-xl border bg-card/70 px-3.5 py-3 transition-colors outline-none sm:px-4",
    isConvHighlighted ? "border-primary ring-2 ring-primary/60" : "border-border-subtle",
  )}
>
  {#if showConversationHeader || showTechIds}
    <header
      class="flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle pb-2 text-xs text-muted-foreground"
    >
      <div class="flex flex-wrap items-center gap-2 font-mono">
        {#if conversation.talk_id !== null && conversation.talk_id !== undefined}
          <span lang="en">talk:{conversation.talk_id}</span>
        {/if}
        {#if conversation.talk_type}
          <span
            lang="en"
            class="rounded border border-border-subtle bg-surface-subtle px-1.5 py-px text-[11px]"
          >
            {conversation.talk_type}
          </span>
        {/if}
        <span lang="en" class="text-[11px] opacity-80">{conversation.conversation_key}</span>
      </div>
      <AppLink
        href={conversationHref}
        aria-label={t.dialogue.reader.openConversation}
        title={t.dialogue.reader.openConversation}
        class="inline-flex size-6 shrink-0 items-center justify-center rounded-md border border-border-subtle bg-card text-muted-foreground transition-colors hover:border-primary/40 hover:bg-muted hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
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
        {#if (cond.kind === "quest_complete" || cond.kind === "quest_active") && cond.quest_id !== null && cond.quest_id !== undefined}
          {@const questTitle = cond.quest_title?.trim() || `quest:${cond.quest_id}`}
          <AppLink
            href={buildDialogueCollectionUrl(`quest:${cond.quest_id}`, {
              channel,
              locale,
              secondaryLocale,
            })}
            class="inline-flex items-center gap-1 rounded-full border border-border-subtle bg-card px-2 py-0.5 text-[11px] text-muted-foreground transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
          >
            {#if cond.kind === "quest_complete"}
              <CircleCheck class="size-3 shrink-0" aria-hidden="true" />
              <span>
                {formatMessage(t.dialogue.conditions.quest_complete, { title: questTitle })}
              </span>
            {:else}
              <ScrollText class="size-3 shrink-0" aria-hidden="true" />
              <span>
                {formatMessage(t.dialogue.conditions.quest_active, { title: questTitle })}
              </span>
            {/if}
          </AppLink>
        {:else if cond.kind === "time_day"}
          <span
            class="inline-flex items-center gap-1 rounded-full border border-border-subtle bg-surface-subtle px-2 py-0.5 text-[11px] text-muted-foreground"
          >
            <Sun class="size-3 shrink-0" aria-hidden="true" />
            <span>{t.dialogue.conditions.time_day}</span>
          </span>
        {:else if cond.kind === "time_night"}
          <span
            class="inline-flex items-center gap-1 rounded-full border border-border-subtle bg-surface-subtle px-2 py-0.5 text-[11px] text-muted-foreground"
          >
            <Moon class="size-3 shrink-0" aria-hidden="true" />
            <span>{t.dialogue.conditions.time_night}</span>
          </span>
        {:else if cond.kind === "fetter_level" && cond.level !== null && cond.level !== undefined}
          <span
            class="inline-flex items-center gap-1 rounded-full border border-border-subtle bg-surface-subtle px-2 py-0.5 text-[11px] text-muted-foreground tabular-nums"
          >
            <Heart class="size-3 shrink-0" aria-hidden="true" />
            <span>{formatMessage(t.dialogue.conditions.fetter_level, { level: cond.level })}</span>
          </span>
        {:else if cond.kind === "active_avatar"}
          <span
            class="inline-flex items-center gap-1 rounded-full border border-border-subtle bg-surface-subtle px-2 py-0.5 text-[11px] text-muted-foreground"
          >
            <User class="size-3 shrink-0" aria-hidden="true" />
            <span>
              {cond.label && cond.label.trim().length > 0
                ? formatMessage(t.dialogue.conditions.active_avatar_named, {
                    name: cond.label.trim(),
                  })
                : t.dialogue.conditions.active_avatar}
            </span>
          </span>
        {/if}
      {/each}
    </div>
  {/if}

  <div {@attach attachBilingualRows} class="flex flex-col gap-3">
    {#each groups as group, groupIdx (group.id)}
      {@const clampedDepth = Math.min(group.branchDepth, 4)}
      {@const accentColor = getSpotlightColor(group.speakerName)}
      {@const showMutedDot = speakerColors.size > 0 && group.speakerName !== null}
      {@const firstGroupLine = group.lines[0]}
      {#if groupIdx > 0 && firstGroupLine !== undefined && narratorDividerNodeIds.has(firstGroupLine.dialog_node_id)}
        <hr class="my-1.5 border-0 border-t border-dashed border-border-subtle" />
      {/if}
      <div
        class={cn(
          "flex flex-col gap-1.5",
          clampedDepth > 0 ? "border-l-2 border-border pl-3" : "",
          clampedDepth === 2
            ? "ml-3"
            : clampedDepth === 3
              ? "ml-6"
              : clampedDepth >= 4
                ? "ml-9"
                : "",
        )}
      >
        {#if !group.isChoice}
          {#if hasSecondary && secondaryLocale !== null}
            {@const hasSecSpeaker = groupHasSecondarySpeaker(group)}
            <div
              class={cn("hidden border-l-2 border-transparent px-2.5 md:grid", bilingualGridClass)}
            >
              <div class="min-w-0 pr-4">
                <SpeakerHeader
                  {channel}
                  speakerName={group.speakerName}
                  overrideSpeakerName={group.overrideSpeakerName}
                  titleSpeakerName={group.titleSpeakerName}
                  {locale}
                  {secondaryLocale}
                  {accentColor}
                  {showMutedDot}
                  hideNarratorFallback={hasSecSpeaker}
                  onOpenSpeakerMenu={makeGroupSpeakerMenuHandler(group)}
                />
              </div>
              <div class={cn("min-w-0 pl-4", hasSecSpeaker ? "border-l border-border-subtle" : "")}>
                {#if hasSecSpeaker}
                  <SpeakerHeader
                    {channel}
                    speakerName={group.secondarySpeakerName}
                    spotlightSpeakerName={group.speakerName}
                    overrideSpeakerName={group.secondaryOverrideSpeakerName}
                    titleSpeakerName={group.secondaryTitleSpeakerName}
                    locale={secondaryLocale}
                    secondaryLocale={locale}
                    hideNarratorFallback={true}
                    onOpenSpeakerMenu={makeGroupSpeakerMenuHandler(group)}
                  />
                {/if}
              </div>
              {#if !showTechIds}
                <div aria-hidden="true"></div>
              {/if}
            </div>
            <div class="flex flex-col gap-1 border-l-2 border-transparent px-2.5 md:hidden">
              <SpeakerHeader
                {channel}
                speakerName={group.speakerName}
                overrideSpeakerName={group.overrideSpeakerName}
                titleSpeakerName={group.titleSpeakerName}
                {locale}
                {secondaryLocale}
                {accentColor}
                {showMutedDot}
                hideNarratorFallback={hasSecSpeaker}
                onOpenSpeakerMenu={makeGroupSpeakerMenuHandler(group)}
              />
              {#if hasSecSpeaker}
                <div class="opacity-80">
                  <SpeakerHeader
                    {channel}
                    speakerName={group.secondarySpeakerName}
                    spotlightSpeakerName={group.speakerName}
                    overrideSpeakerName={group.secondaryOverrideSpeakerName}
                    titleSpeakerName={group.secondaryTitleSpeakerName}
                    locale={secondaryLocale}
                    secondaryLocale={locale}
                    hideNarratorFallback={true}
                    onOpenSpeakerMenu={makeGroupSpeakerMenuHandler(group)}
                  />
                </div>
              {/if}
            </div>
          {:else}
            <div class="border-l-2 border-transparent px-2.5">
              <SpeakerHeader
                {channel}
                speakerName={group.speakerName}
                overrideSpeakerName={group.overrideSpeakerName}
                titleSpeakerName={group.titleSpeakerName}
                {locale}
                {secondaryLocale}
                {accentColor}
                {showMutedDot}
                onOpenSpeakerMenu={makeGroupSpeakerMenuHandler(group)}
              />
            </div>
          {/if}
        {/if}

        <div class="flex flex-col gap-1">
          {#each group.lines as line, lineIdx (`${conversation.conversation_key}:${line.dialog_node_id}:${line.seq_idx}`)}
            {#if lineIdx > 0 && narratorDividerNodeIds.has(line.dialog_node_id)}
              <hr class="my-1.5 border-0 border-t border-dashed border-border-subtle" />
            {/if}
            {@const key = lineKey(line.dialog_node_id)}
            {@const changeKind = resolveLineChangeKind(line)}
            {@const primaryChangeKind = line.change?.kind ?? null}
            {@const secondaryChangeKind = line.secondary?.change?.kind ?? null}
            {@const isTarget = highlightedLineKey === key}
            {@const isSpotlight = isLineSpotlighted(line)}
            {@const spotColor =
              isSpotlight && line.speaker_name ? speakerColors.get(line.speaker_name) : undefined}
            {@const isPinned = hasSecondary && pinnedRowIdx === line.seq_idx}
            {@const isHovered = hasSecondary && !isPinned && hoveredRowIdx === line.seq_idx}
            {@const hasVoiceButton =
              !group.isChoice &&
              !showTechIds &&
              (line.voices?.length ?? 0) > 0 &&
              voiceMenu !== undefined}
            {@const domId = duplicateNodeIds.has(line.dialog_node_id)
              ? undefined
              : `node-${line.dialog_node_id}`}
            <div
              id={domId}
              tabindex="-1"
              data-conv-key={conversation.conversation_key}
              data-node-id={String(line.dialog_node_id)}
              data-bilingual-row={hasSecondary ? line.seq_idx : undefined}
              data-pinned={isPinned ? "true" : undefined}
              class={cn(
                "group/line relative scroll-mt-[calc(var(--sticky-header-offset)+4.5rem)] rounded-lg border-l-2 px-2.5 py-1.5 transition-colors outline-none",
                changesMode && changeKind === "modified"
                  ? "border-l-diff-mod-border bg-diff-mod/25"
                  : changesMode && changeKind === "added"
                    ? "border-l-diff-add-border bg-diff-add/25"
                    : isTarget
                      ? "border-l-primary bg-accent/55"
                      : isPinned
                        ? "border-l-primary bg-accent/50"
                        : isSpotlight
                          ? "border-l-[var(--spot-color)] bg-surface-subtle"
                          : group.isPairedExit
                            ? isHovered
                              ? "border-l-border bg-accent/25"
                              : "border-l-border bg-surface-subtle/80"
                            : group.isChoice
                              ? isHovered
                                ? "border-l-primary/50 bg-accent/35"
                                : "border-l-primary/40 bg-accent/25"
                              : isHovered
                                ? "border-l-transparent bg-accent/25"
                                : "border-l-transparent hover:bg-surface-subtle/60",
                isTarget ? "border-l-primary ring-2 ring-primary/60" : "",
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
                      {t.dialogue.reader.choiceBadge}
                    </span>
                    {@render renderChangeBadge(changeKind)}
                    {@render renderVoiceButton(line, key)}
                  </div>
                  {#if !showTechIds}
                    {@render renderHoverActions(line, "choice")}
                  {/if}
                </div>
              {/if}

              {#if hasSecondary && secondaryLocale !== null}
                <div class={cn("hidden md:grid", bilingualGridClass)}>
                  <div class="flex min-w-0 flex-col gap-1 pr-4">
                    {#if !group.isChoice && changesMode && primaryChangeKind !== null}
                      <div>{@render renderChangeBadge(primaryChangeKind)}</div>
                    {/if}
                    {@render renderLineBody(line, "primary")}
                    {@render renderBackEdges(line)}
                    {@render renderExitHints(group.exitHints, "primary")}
                  </div>
                  <div class="flex min-w-0 flex-col gap-1 border-l border-border-subtle pl-4">
                    {#if !group.isChoice && changesMode && secondaryChangeKind !== null}
                      <div>{@render renderChangeBadge(secondaryChangeKind)}</div>
                    {/if}
                    {@render renderLineBody(line, "secondary")}
                    {@render renderExitHints(group.exitHints, "secondary")}
                  </div>
                  {#if !showTechIds}
                    <div class="flex items-start justify-end">
                      {#if !group.isChoice}
                        {@render renderVoiceButton(line, key)}
                      {/if}
                    </div>
                  {/if}
                </div>

                <div class="flex items-start gap-2 md:hidden">
                  <div class="flex min-w-0 flex-1 flex-col gap-1.5">
                    <div class="min-w-0">
                      {#if !group.isChoice && changesMode && primaryChangeKind !== null}
                        <div class="mb-1">{@render renderChangeBadge(primaryChangeKind)}</div>
                      {/if}
                      {@render renderLineBody(line, "primary")}
                    </div>
                    <div
                      class="rounded-md border border-border-subtle bg-surface-subtle/70 px-2.5 py-1.5"
                    >
                      <div class="mb-0.5 flex items-center gap-1.5">
                        <span
                          lang="en"
                          class="font-mono text-[10px] font-medium text-muted-foreground"
                        >
                          {secondaryLocale}
                        </span>
                        {#if !group.isChoice && changesMode && secondaryChangeKind !== null}
                          {@render renderChangeBadge(secondaryChangeKind)}
                        {/if}
                      </div>
                      {@render renderLineBody(line, "secondary")}
                    </div>
                    {@render renderBackEdges(line)}
                    {@render renderExitHints(group.exitHints, "primary")}
                  </div>
                  {#if hasVoiceButton}
                    <div class="shrink-0">
                      {@render renderVoiceButton(line, key)}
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
                    <div class="shrink-0">
                      {@render renderVoiceButton(line, key)}
                    </div>
                  {/if}
                </div>
              {/if}

              {#if showTechIds}
                {@render renderTechFooterStrip(line)}
              {:else if !group.isChoice}
                {@render renderHoverActions(line, "floating", hasVoiceButton)}
              {/if}
            </div>
          {/each}
        </div>
      </div>
    {/each}
  </div>
  {#if nextTalks.length > 0}
    <footer
      class="mt-1 flex flex-wrap items-center gap-1.5 border-t border-border-subtle/70 pt-2 text-xs"
    >
      <span class="text-[11px] font-medium text-muted-foreground">
        {t.dialogue.reader.nextTalksLabel}
      </span>
      {#each nextTalks as target (`next:${conversation.conversation_key}:${target.conv_key}:${target.talk_id}`)}
        {#if onJumpToConversation !== undefined}
          <button
            type="button"
            onclick={() => onJumpToConversation(target.conv_key)}
            class="inline-flex max-w-full items-center gap-1 rounded-md border border-border bg-surface-subtle px-2 py-0.5 text-[11px] font-medium text-primary transition-colors hover:border-primary/50 hover:bg-accent focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
          >
            <ArrowRight class="size-3 shrink-0" aria-hidden="true" />
            <span lang={primaryLang} class="truncate">{target.label}</span>
          </button>
        {:else}
          <AppLink
            href={buildDialogueConversationUrl(target.conv_key, {
              channel,
              locale,
              secondaryLocale,
            })}
            class="inline-flex max-w-full items-center gap-1 rounded-md border border-border bg-surface-subtle px-2 py-0.5 text-[11px] font-medium text-primary transition-colors hover:border-primary/50 hover:bg-accent focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
          >
            <ArrowRight class="size-3 shrink-0" aria-hidden="true" />
            <span lang={primaryLang} class="truncate">{target.label}</span>
          </AppLink>
        {/if}
      {/each}
    </footer>
  {/if}
</article>
