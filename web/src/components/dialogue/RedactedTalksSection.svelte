<script lang="ts">
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import CornerDownRight from "@lucide/svelte/icons/corner-down-right";
  import EyeOff from "@lucide/svelte/icons/eye-off";
  import Undo2 from "@lucide/svelte/icons/undo-2";
  import { untrack } from "svelte";

  import { DEPTH_MARGIN, localeToHtmlLang } from "@/components/dialogue/dialogue-ui.ts";
  import VoicedCount from "@/components/dialogue/VoicedCount.svelte";
  import VoiceRefsList from "@/components/dialogue/VoiceRefsList.svelte";
  import { StatusBadge } from "@/components/shared";
  import { Button } from "@/components/ui/button";
  import type { RedactedLineView, RedactedTalkView, VoiceConfigView } from "@/generated/types";
  import {
    DEFAULT_REDACTED_AUTO_EXPAND_LIMIT,
    extractNodeVoiceCues,
    getRedactedMetadataCast,
    getRedactedTalkVoiceCues,
    orderVoiceRefs,
    scrollElementIntoViewAsync,
    shouldAutoExpandRedactedTalk,
    shouldInitiallyExpandRedactedTalk,
  } from "@/lib/dialogue-script.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Locale } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";
  import type { VoiceAudioController } from "@/lib/voice-audio.svelte.ts";
  import type { VoiceAudioMap } from "@/lib/voice-audio.ts";

  const MAX_SUMMARY_VOICE_CUES = 4;

  interface Props {
    talks: readonly RedactedTalkView[];
    locale: Locale;
    secondaryLocale?: Locale | null;
    showTechIds: boolean;
    copiedId: string | null;
    onCopyText: (id: string, value: string) => void;
    heading?: string;
    framed?: boolean;
    autoExpandLimit?: number;
    openTalkIds?: ReadonlySet<number>;
    onToggleTalk?: (talkId: number, isOpen: boolean) => void;
    hideHeaderExpandButton?: boolean;
    selectedVoiceCues?: ReadonlySet<string>;
    voiceCueColors?: ReadonlyMap<string, string>;
    highlightedRedactedKey?: string | null;
    onToggleVoiceCue?: (cueKey: string, domKey?: string) => void;
    voiceConfig?: VoiceConfigView | null;
    voiceAudio?: VoiceAudioMap;
    voicePlayer?: VoiceAudioController;
  }

  let {
    talks,
    locale,
    secondaryLocale = null,
    showTechIds,
    copiedId,
    onCopyText,
    heading,
    framed = false,
    autoExpandLimit = DEFAULT_REDACTED_AUTO_EXPAND_LIMIT,
    openTalkIds: controlledOpenTalkIds,
    onToggleTalk,
    hideHeaderExpandButton = false,
    selectedVoiceCues = new Set<string>(),
    voiceCueColors = new Map<string, string>(),
    highlightedRedactedKey = null,
    onToggleVoiceCue,
    voiceConfig = null,
    voiceAudio = {},
    voicePlayer,
  }: Props = $props();

  let containerEl = $state<HTMLElement | null>(null);
  let highlightedKey = $state<string | null>(null);

  const rt = $derived(i18n.t.dialogue.redacted);
  const primaryLang = $derived(localeToHtmlLang(locale));
  const secondaryLang = $derived(secondaryLocale ? localeToHtmlLang(secondaryLocale) : "en");
  const totalRedactedLines = $derived(
    talks.reduce((acc, talk) => acc + (talk.line_count ?? talk.lines?.length ?? 0), 0),
  );
  const talksSignature = $derived(talks.map((talk) => talk.redacted_talk_id).join(","));

  let localOpenTalkIds = $derived.by<readonly number[]>(() => {
    void talksSignature;
    void autoExpandLimit;
    return untrack(() =>
      talks
        .filter((talk) => shouldInitiallyExpandRedactedTalk(talk, talks.length, autoExpandLimit))
        .map((talk) => talk.redacted_talk_id),
    );
  });

  const openIds = $derived(controlledOpenTalkIds ?? new Set(localOpenTalkIds));
  const allExpanded = $derived(
    talks.length > 0 && talks.every((talk) => openIds.has(talk.redacted_talk_id)),
  );
  const talksSummaryText = $derived(
    i18n.fmt(rt.talksSummary, {
      talks: i18n.num(talks.length),
      lines: i18n.num(totalRedactedLines),
    }),
  );

  function handleTalkToggle(talkId: number, isOpen: boolean): void {
    if (onToggleTalk !== undefined) {
      onToggleTalk(talkId, isOpen);
      return;
    }
    if (openIds.has(talkId) === isOpen) return;
    localOpenTalkIds = isOpen
      ? [...localOpenTalkIds, talkId]
      : localOpenTalkIds.filter((id) => id !== talkId);
  }

  function toggleExpandAll(): void {
    if (onToggleTalk !== undefined) {
      const nextOpen = !allExpanded;
      for (const talk of talks) onToggleTalk(talk.redacted_talk_id, nextOpen);
      return;
    }
    localOpenTalkIds = allExpanded ? [] : talks.map((talk) => talk.redacted_talk_id);
  }

  function formatTalkLabel(talk: RedactedTalkView): string {
    if (talk.talk_id != null) return `talk:${talk.talk_id}`;
    const lines = talk.lines ?? [];
    if (lines.length === 1) return `${talk.source_kind} #${lines[0]!.dialog_node_id}`;
    if (lines.length > 1) {
      return `${talk.source_kind} #${lines[0]!.dialog_node_id}–#${lines.at(-1)!.dialog_node_id}`;
    }
    return `${talk.source_kind} #${talk.redacted_talk_id}`;
  }

  function resolveBranchTargets(
    lines: readonly RedactedLineView[],
    index: number,
  ): readonly number[] {
    const line = lines[index]!;
    const backSet = new Set(line.back_edge_ids ?? []);
    const forward = (line.next_dialog_ids ?? []).filter((id) => !backSet.has(id));
    if (forward.length > 1) return forward;
    if (forward.length === 1 && forward[0] !== lines[index + 1]?.dialog_node_id) return forward;
    return [];
  }

  async function jumpToRedactedNode(talkId: number, nodeId: number): Promise<void> {
    if (typeof document === "undefined") return;
    const target = (containerEl ?? document).querySelector<HTMLElement>(
      `[data-redacted-talk-id="${talkId}"][data-redacted-node-id="${nodeId}"]`,
    );
    if (target === null) return;
    highlightedKey = `${talkId}:${nodeId}`;
    await scrollElementIntoViewAsync(target, { behavior: "smooth", block: "center" });
    target.focus({ preventScroll: true });
  }
</script>

{#snippet cueLabelChip(label: string, color: string | null)}
  {#if color !== null}
    <span
      class="size-1.5 shrink-0 rounded-full bg-[var(--dot-color)]"
      style:--dot-color={color}
      aria-hidden="true"
    ></span>
  {/if}
  <code lang="en">{label}</code>
{/snippet}

{#if talks.length > 0}
  <div
    bind:this={containerEl}
    class={cn(
      "flex flex-col gap-2.5",
      framed && "rounded-xl border border-dashed border-warning-border/75 bg-warning/15 p-3",
    )}
  >
    <div
      class={cn(
        "flex flex-wrap items-center justify-between gap-2",
        !framed && "border-b border-border-subtle pb-1.5",
      )}
    >
      {#if framed}
        <div class="flex min-w-0 flex-wrap items-center gap-1.5">
          <EyeOff class="size-3.5 shrink-0 text-warning-foreground" aria-hidden="true" />
          <h3 class="text-xs font-semibold text-warning-foreground">
            {heading ?? rt.sectionHeading}
          </h3>
          <StatusBadge tone="warn" mono class="border-warning-border/80 bg-warning/60">
            {talksSummaryText}
          </StatusBadge>
        </div>
      {:else if heading !== undefined}
        <h2 class="text-sm font-semibold text-foreground">{heading}</h2>
      {:else}
        <span class="text-xs font-medium text-muted-foreground tabular-nums">
          {talksSummaryText}
        </span>
      {/if}
      {#if !hideHeaderExpandButton}
        <Button variant="outline" size="xs" aria-expanded={allExpanded} onclick={toggleExpandAll}>
          {allExpanded ? rt.collapseAll : rt.expandAll}
        </Button>
      {/if}
    </div>

    <div class="flex flex-col gap-2.5">
      {#each talks as talk (talk.redacted_talk_id)}
        {const hasHelpfulMeta = $derived(shouldAutoExpandRedactedTalk(talk))}
        {const talkLines = $derived(talk.lines ?? [])}
        {const talkLineCount = $derived(talk.line_count ?? talkLines.length)}
        {const talkVoicedCount = $derived(talk.voiced_line_count ?? 0)}
        {const talkVoiceCues = $derived(getRedactedTalkVoiceCues(talk))}
        {const visibleSummaryCues = $derived(talkVoiceCues.slice(0, MAX_SUMMARY_VOICE_CUES))}
        {const overflowSummaryCues = $derived(
          Math.max(0, talkVoiceCues.length - MAX_SUMMARY_VOICE_CUES),
        )}
        <details
          open={openIds.has(talk.redacted_talk_id)}
          data-redacted-talk-details={String(talk.redacted_talk_id)}
          ontoggle={(e) => handleTalkToggle(talk.redacted_talk_id, e.currentTarget.open)}
          class="details-disclosure overflow-hidden rounded-xl border border-warning-border/70 bg-card/75"
        >
          <summary
            class="flex cursor-pointer flex-wrap items-center justify-between gap-2 bg-warning/25 px-3.5 py-2.5 text-xs transition-colors select-none hover:bg-warning/40 focus-visible:-outline-offset-2"
          >
            <span class="flex min-w-0 flex-wrap items-center gap-1.5">
              <ChevronRight
                class="details-disclosure-chevron size-3.5 shrink-0 text-warning-foreground"
                aria-hidden="true"
              />
              <EyeOff class="size-3.5 shrink-0 text-warning-foreground" aria-hidden="true" />
              <code lang="en" class="font-mono text-xs font-semibold text-foreground">
                {formatTalkLabel(talk)}
              </code>
              <StatusBadge tone="warn" class="bg-warning/70">
                {i18n.count(i18n.t.dialogue.reader.redactedBadge, talkLineCount)}
              </StatusBadge>
              {#if talkVoicedCount > 0}
                <VoicedCount
                  count={talkVoicedCount}
                  title={i18n.t.dialogue.voice.voicedBadgeTooltip}
                  iconClass="size-3 shrink-0"
                  class="rounded-full border border-border-subtle bg-card px-2 py-px text-[11px]"
                />
              {/if}
              {#if visibleSummaryCues.length > 0}
                {#each visibleSummaryCues as cue (`sum-${talk.redacted_talk_id}-${cue.key}`)}
                  <span
                    class={cn(
                      "inline-flex items-center gap-1 rounded-full border px-2 py-px font-mono text-[10px] tabular-nums",
                      selectedVoiceCues.has(cue.key)
                        ? "border-primary/60 bg-accent font-semibold text-accent-foreground"
                        : "border-border-subtle bg-card/90 text-foreground",
                    )}
                  >
                    {@render cueLabelChip(cue.label, voiceCueColors.get(cue.key) ?? null)}
                    <span class="text-muted-foreground">×{i18n.num(cue.count)}</span>
                  </span>
                {/each}
                {#if overflowSummaryCues > 0}
                  <StatusBadge tone="neutral" size="xs" mono class="bg-card/80">
                    +{i18n.num(overflowSummaryCues)}
                  </StatusBadge>
                {/if}
              {:else if talk.has_unredacted_speakers}
                <StatusBadge tone="neutral" size="xs" class="border-border text-foreground">
                  {rt.speakersRecoveredBadge}
                </StatusBadge>
              {:else}
                {const metadataCast = $derived(getRedactedMetadataCast(talk))}
                {#if metadataCast !== null}
                  <span
                    title={rt.metadataParticipantsTooltip}
                    class="inline-flex flex-wrap items-center gap-1 rounded-full border border-warning-border/80 bg-warning/40 px-2 py-px text-[10px] text-warning-foreground"
                  >
                    <span class="font-medium">{rt.metadataParticipantsLabel}</span>
                    {#each metadataCast.visible as speakerName (`meta-${talk.redacted_talk_id}-${speakerName}`)}
                      <span
                        lang={primaryLang}
                        class="rounded border border-warning-border/60 bg-card/85 px-1.5 py-px font-medium text-foreground"
                      >
                        {speakerName}
                      </span>
                    {/each}
                    {#if metadataCast.overflowCount > 0}
                      <span class="font-mono font-semibold text-warning-foreground">
                        {i18n.count(rt.metadataParticipantsOverflow, metadataCast.overflowCount)}
                      </span>
                    {/if}
                  </span>
                {/if}
              {/if}
            </span>
          </summary>

          {#if talkLines.length > 0}
            <ol class="flex flex-col gap-1 border-t border-warning-border/40 px-3 py-2.5">
              {#each talkLines as line, idx (`${talk.redacted_talk_id}:${line.dialog_node_id}:${line.seq_idx}`)}
                {const clampedDepth = $derived(Math.min(line.branch_depth ?? 0, 4))}
                {const voices = $derived(orderVoiceRefs(line.voices))}
                {const lineCues = $derived(extractNodeVoiceCues(line.voices))}
                {const branchTargets = $derived(resolveBranchTargets(talkLines, idx))}
                {const backEdges = $derived(line.back_edge_ids ?? [])}
                {const domKey = $derived(
                  `redacted-${talk.redacted_talk_id}-${line.dialog_node_id}-${line.seq_idx}`,
                )}
                {const matchesSelectedCue = $derived(
                  selectedVoiceCues.size > 0 &&
                    lineCues.some((cue) => selectedVoiceCues.has(cue.key)),
                )}
                {const primaryCueColor = $derived(
                  lineCues.length > 0 ? (voiceCueColors.get(lineCues[0]!.key) ?? null) : null,
                )}
                {const isHighlighted = $derived(
                  highlightedKey === `${talk.redacted_talk_id}:${line.dialog_node_id}` ||
                    highlightedRedactedKey === domKey,
                )}
                <li
                  tabindex="-1"
                  data-redacted-talk-id={String(talk.redacted_talk_id)}
                  data-redacted-node-id={String(line.dialog_node_id)}
                  data-redacted-dom-key={domKey}
                  style:--cue-accent={matchesSelectedCue
                    ? (primaryCueColor ?? "var(--primary)")
                    : undefined}
                  class={cn(
                    "flex scroll-mt-[calc(var(--sticky-header-offset)+4.5rem)] flex-col gap-1 rounded-lg px-2.5 py-1.5 text-xs transition-colors outline-none",
                    clampedDepth > 0 && "border-l-2 border-warning-border/65 pl-3",
                    matchesSelectedCue &&
                      clampedDepth === 0 &&
                      "border-l-2 border-[var(--cue-accent)] bg-accent/25 pl-2.5",
                    DEPTH_MARGIN[clampedDepth],
                    selectedVoiceCues.size > 0 && !matchesSelectedCue && "opacity-45",
                    isHighlighted
                      ? "bg-accent/45 ring-2 ring-primary/60"
                      : "hover:bg-surface-subtle/65",
                  )}
                >
                  <div class="flex flex-wrap items-center gap-1.5">
                    <code lang="en" class="archival-code tabular-nums">
                      #{line.dialog_node_id}
                    </code>
                    {#each lineCues as cue (`line-${domKey}-${cue.key}`)}
                      {const cueColor = $derived(voiceCueColors.get(cue.key) ?? null)}
                      {const isSelected = $derived(selectedVoiceCues.has(cue.key))}
                      {#if onToggleVoiceCue !== undefined}
                        <button
                          type="button"
                          aria-pressed={isSelected}
                          onclick={() => onToggleVoiceCue(cue.key, domKey)}
                          class={cn(
                            "inline-flex items-center gap-1 rounded-md border px-1.5 py-px font-mono text-[11px] font-medium transition-colors",
                            isSelected
                              ? "border-primary bg-accent text-accent-foreground"
                              : "border-border bg-surface-subtle text-foreground hover:border-primary/50 hover:bg-muted",
                          )}
                        >
                          {@render cueLabelChip(cue.label, cueColor)}
                        </button>
                      {:else}
                        <span
                          class="inline-flex items-center gap-1 rounded-md border border-border bg-surface-subtle px-1.5 py-px font-mono text-[11px] font-medium text-foreground"
                        >
                          {@render cueLabelChip(cue.label, cueColor)}
                        </span>
                      {/if}
                    {/each}
                    {#if talk.has_unredacted_speakers && (line.speaker_name || (secondaryLocale !== null && line.secondary_speaker_name))}
                      <span
                        class="inline-flex flex-wrap items-center gap-1 rounded-md border border-border bg-surface-subtle px-1.5 py-px text-[11px] font-semibold text-foreground"
                      >
                        {#if line.speaker_name}
                          <span lang={primaryLang}>{line.speaker_name}</span>
                        {/if}
                        {#if secondaryLocale !== null && line.secondary_speaker_name && line.secondary_speaker_name !== line.speaker_name}
                          {#if line.speaker_name}
                            <span class="font-normal text-muted-foreground" aria-hidden="true">
                              /
                            </span>
                          {/if}
                          <span lang={secondaryLang} class="font-medium text-muted-foreground">
                            {line.secondary_speaker_name}
                          </span>
                        {/if}
                      </span>
                    {/if}
                    <span class="text-xs text-muted-foreground italic">{rt.linePlaceholder}</span>
                    {#if showTechIds || !hasHelpfulMeta}
                      <code
                        lang="en"
                        class="rounded border border-border-subtle bg-card px-1.5 py-px font-mono text-[10px] text-muted-foreground"
                      >
                        {line.text_key}
                      </code>
                    {/if}
                  </div>

                  {#if voices.length > 0}
                    <div class="pl-1">
                      <VoiceRefsList
                        lineKey={domKey}
                        {voices}
                        {voiceConfig}
                        {voiceAudio}
                        {voicePlayer}
                        {copiedId}
                        copyIdPrefix={`redacted-voice:${domKey}`}
                        onCopyPath={onCopyText}
                        variant="inline"
                      />
                    </div>
                  {/if}

                  {#if branchTargets.length > 0 || backEdges.length > 0}
                    <div class="flex flex-wrap items-center gap-1.5 pl-1">
                      {#if branchTargets.length > 0}
                        <span
                          class="inline-flex items-center gap-1 rounded border border-border-subtle bg-surface-subtle px-1.5 py-px font-mono text-[10px] text-muted-foreground"
                        >
                          <CornerDownRight class="size-2.5 shrink-0" aria-hidden="true" />
                          <span>
                            {i18n.fmt(rt.branchTargetsLabel, {
                              targets: branchTargets.map((id) => `#${id}`).join(", "),
                            })}
                          </span>
                        </span>
                      {/if}
                      {#each backEdges as targetId (`back:${talk.redacted_talk_id}:${line.dialog_node_id}:${targetId}`)}
                        <button
                          type="button"
                          onclick={() => void jumpToRedactedNode(talk.redacted_talk_id, targetId)}
                          class="inline-flex items-center gap-1 rounded border border-border bg-surface-subtle px-1.5 py-px font-mono text-[10px] font-medium text-primary transition-colors hover:border-primary/50 hover:bg-accent"
                        >
                          <Undo2 class="size-2.5 shrink-0" aria-hidden="true" />
                          <span>
                            {i18n.fmt(i18n.t.dialogue.reader.backEdgeJump, { node: targetId })}
                          </span>
                        </button>
                      {/each}
                    </div>
                  {/if}
                </li>
              {/each}
            </ol>
          {/if}
        </details>
      {/each}
    </div>
  </div>
{/if}
