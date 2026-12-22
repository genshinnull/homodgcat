<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import Copy from "@lucide/svelte/icons/copy";
  import CornerDownRight from "@lucide/svelte/icons/corner-down-right";
  import EyeOff from "@lucide/svelte/icons/eye-off";
  import Undo2 from "@lucide/svelte/icons/undo-2";
  import Volume2 from "@lucide/svelte/icons/volume-2";
  import { untrack } from "svelte";

  import { Button } from "@/components/ui/button";
  import type { RedactedLineView, RedactedTalkView } from "@/generated/types";
  import {
    DEFAULT_REDACTED_AUTO_EXPAND_LIMIT,
    extractNodeVoiceCues,
    getRedactedMetadataCast,
    getRedactedTalkVoiceCues,
    orderVoiceRefs,
    scrollElementIntoViewAsync,
    shouldAutoExpandRedactedTalk,
    shouldInitiallyExpandRedactedTalk,
    splitVoicePath,
  } from "@/lib/dialogue-script.ts";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import type { Locale } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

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
  }: Props = $props();

  let containerEl = $state<HTMLElement | null>(null);
  let highlightedKey = $state<string | null>(null);

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const travelerBadgeMinWidth = $derived(uiLang === "zh-Hans" ? "min-w-9" : "min-w-13");
  const primaryLang = $derived(locale === "CHS" ? "zh-Hans" : "en");
  const secondaryLang = $derived(secondaryLocale === "CHS" ? "zh-Hans" : "en");
  const numberFormatter = $derived(new Intl.NumberFormat(uiLang));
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

  function handleTalkToggle(talkId: number, isOpen: boolean): void {
    if (onToggleTalk !== undefined) {
      onToggleTalk(talkId, isOpen);
      return;
    }
    if (openIds.has(talkId) === isOpen) {
      return;
    }
    localOpenTalkIds = isOpen
      ? [...localOpenTalkIds, talkId]
      : localOpenTalkIds.filter((id) => id !== talkId);
  }

  function toggleExpandAll(): void {
    if (onToggleTalk !== undefined) {
      const nextOpen = !allExpanded;
      for (const talk of talks) {
        onToggleTalk(talk.redacted_talk_id, nextOpen);
      }
      return;
    }
    localOpenTalkIds = allExpanded ? [] : talks.map((talk) => talk.redacted_talk_id);
  }

  function formatTalkLabel(talk: RedactedTalkView): string {
    if (talk.talk_id !== null && talk.talk_id !== undefined) {
      return `talk:${talk.talk_id}`;
    }
    const lines = talk.lines ?? [];
    if (lines.length === 1) {
      return `${talk.source_kind} #${lines[0]!.dialog_node_id}`;
    }
    if (lines.length > 1) {
      return `${talk.source_kind} #${lines[0]!.dialog_node_id}–#${lines.at(-1)!.dialog_node_id}`;
    }
    return `${talk.source_kind} #${talk.redacted_talk_id}`;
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

  function resolveBranchTargets(
    lines: readonly RedactedLineView[],
    index: number,
  ): readonly number[] {
    const line = lines[index]!;
    const nextIds = line.next_dialog_ids ?? [];
    if (nextIds.length === 0) {
      return [];
    }
    const backSet = new Set(line.back_edge_ids ?? []);
    const forwardTargets = nextIds.filter((id) => !backSet.has(id));
    if (forwardTargets.length === 0) {
      return [];
    }
    if (forwardTargets.length > 1) {
      return forwardTargets;
    }
    const nextSequentialId = lines[index + 1]?.dialog_node_id;
    if (forwardTargets[0] !== nextSequentialId) {
      return forwardTargets;
    }
    return [];
  }

  async function jumpToRedactedNode(talkId: number, nodeId: number): Promise<void> {
    if (typeof document === "undefined") {
      return;
    }
    const root: HTMLElement | Document = containerEl ?? document;
    const target = root.querySelector<HTMLElement>(
      `[data-redacted-talk-id="${talkId}"][data-redacted-node-id="${nodeId}"]`,
    );
    if (target === null) {
      return;
    }
    highlightedKey = `${talkId}:${nodeId}`;
    await scrollElementIntoViewAsync(target, { behavior: "smooth", block: "center" });
    target.focus({ preventScroll: true });
  }
</script>

{#snippet renderTalkList()}
  <div class="flex flex-col gap-2.5">
    {#each talks as talk (talk.redacted_talk_id)}
      {const hasHelpfulMeta = $derived(shouldAutoExpandRedactedTalk(talk))}
      {const isOpen = $derived(openIds.has(talk.redacted_talk_id))}
      {const talkLines = $derived(talk.lines ?? [])}
      {const talkLineCount = $derived(talk.line_count ?? talkLines.length)}
      {const talkVoicedCount = $derived(talk.voiced_line_count ?? 0)}
      {const talkVoiceCues = $derived(getRedactedTalkVoiceCues(talk))}
      {const visibleSummaryCues = $derived(talkVoiceCues.slice(0, MAX_SUMMARY_VOICE_CUES))}
      {const overflowSummaryCues = $derived(
        Math.max(0, talkVoiceCues.length - MAX_SUMMARY_VOICE_CUES),
      )}
      {const showLineTextKey = $derived(showTechIds || !hasHelpfulMeta)}
      <details
        open={isOpen}
        data-redacted-talk-details={String(talk.redacted_talk_id)}
        ontoggle={(event) => handleTalkToggle(talk.redacted_talk_id, event.currentTarget.open)}
        class="details-disclosure overflow-hidden rounded-xl border border-warning-border/70 bg-card/75"
      >
        <summary
          class="flex cursor-pointer flex-wrap items-center justify-between gap-2 bg-warning/25 px-3.5 py-2.5 text-xs transition-colors select-none hover:bg-warning/40 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring"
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
            <span
              class="inline-flex items-center rounded-full border border-warning-border bg-warning/70 px-2 py-px text-[11px] font-medium text-warning-foreground tabular-nums"
            >
              {formatMessage(t.dialogue.reader.redactedBadge, {
                count: numberFormatter.format(talkLineCount),
              })}
            </span>
            {#if talkVoicedCount > 0}
              <span
                title={t.dialogue.voice.voicedBadgeTooltip}
                class="inline-flex items-center gap-1 rounded-full border border-border-subtle bg-card px-2 py-px font-mono text-[11px] text-muted-foreground tabular-nums"
              >
                <Volume2 class="size-3 shrink-0" aria-hidden="true" />
                <span>{numberFormatter.format(talkVoicedCount)}</span>
                <span class="sr-only">{t.dialogue.voice.voicedLinesSr}</span>
              </span>
            {/if}
            {#if visibleSummaryCues.length > 0}
              {#each visibleSummaryCues as cue (`sum-${talk.redacted_talk_id}-${cue.key}`)}
                {const cueColor = $derived(voiceCueColors.get(cue.key) ?? null)}
                {const isSelectedCue = $derived(selectedVoiceCues.has(cue.key))}
                <span
                  class={cn(
                    "inline-flex items-center gap-1 rounded-full border px-2 py-px font-mono text-[10px] tabular-nums",
                    isSelectedCue
                      ? "border-primary/60 bg-accent font-semibold text-accent-foreground"
                      : "border-border-subtle bg-card/90 text-foreground",
                  )}
                >
                  {#if cueColor !== null}
                    <span
                      class="size-1.5 shrink-0 rounded-full bg-[var(--dot-color)]"
                      style:--dot-color={cueColor}
                      aria-hidden="true"
                    ></span>
                  {/if}
                  <code lang="en">{cue.label}</code>
                  <span class="text-muted-foreground">×{numberFormatter.format(cue.count)}</span>
                </span>
              {/each}
              {#if overflowSummaryCues > 0}
                <span
                  class="inline-flex items-center rounded-full border border-border-subtle bg-card/80 px-1.5 py-px font-mono text-[10px] text-muted-foreground tabular-nums"
                >
                  +{numberFormatter.format(overflowSummaryCues)}
                </span>
              {/if}
            {:else if talk.has_unredacted_speakers}
              <span
                class="inline-flex items-center rounded-full border border-border bg-surface-subtle px-2 py-px text-[10px] font-medium text-foreground"
              >
                {t.dialogue.redacted.speakersRecoveredBadge}
              </span>
            {:else}
              {const metadataCast = $derived(getRedactedMetadataCast(talk))}
              {#if metadataCast !== null}
                <span
                  title={t.dialogue.redacted.metadataParticipantsTooltip}
                  class="inline-flex flex-wrap items-center gap-1 rounded-full border border-warning-border/80 bg-warning/40 px-2 py-px text-[10px] text-warning-foreground"
                >
                  <span class="font-medium">{t.dialogue.redacted.metadataParticipantsLabel}</span>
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
                      {formatMessage(t.dialogue.redacted.metadataParticipantsOverflow, {
                        count: numberFormatter.format(metadataCast.overflowCount),
                      })}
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
              {const hasTravelerLabels = $derived(
                voices.some((voice) => voice.gender === 1 || voice.gender === 2),
              )}
              {const branchTargets = $derived(resolveBranchTargets(talkLines, idx))}
              {const backEdges = $derived(line.back_edge_ids ?? [])}
              {const hasPrimarySpeaker = $derived(Boolean(line.speaker_name))}
              {const hasSecondarySpeaker = $derived(
                secondaryLocale !== null && Boolean(line.secondary_speaker_name),
              )}
              {const domKey = $derived(
                `redacted-${talk.redacted_talk_id}-${line.dialog_node_id}-${line.seq_idx}`,
              )}
              {const matchesSelectedCue = $derived(
                selectedVoiceCues.size > 0 &&
                  lineCues.some((cue) => selectedVoiceCues.has(cue.key)),
              )}
              {const isDimmed = $derived(selectedVoiceCues.size > 0 && !matchesSelectedCue)}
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
                  clampedDepth > 0 ? "border-l-2 border-warning-border/65 pl-3" : "",
                  matchesSelectedCue && clampedDepth === 0
                    ? "border-l-2 border-[var(--cue-accent)] bg-accent/25 pl-2.5"
                    : "",
                  clampedDepth === 2
                    ? "ml-3"
                    : clampedDepth === 3
                      ? "ml-6"
                      : clampedDepth >= 4
                        ? "ml-9"
                        : "",
                  isDimmed ? "opacity-45" : "",
                  isHighlighted
                    ? "bg-accent/45 ring-2 ring-primary/60"
                    : "hover:bg-surface-subtle/65",
                )}
              >
                <div class="flex flex-wrap items-center gap-1.5">
                  <code
                    lang="en"
                    class="rounded border border-border-subtle bg-surface-subtle px-1.5 py-px font-mono text-[11px] text-muted-foreground tabular-nums"
                  >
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
                          "inline-flex items-center gap-1 rounded-md border px-1.5 py-px font-mono text-[11px] font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                          isSelected
                            ? "border-primary bg-accent text-accent-foreground"
                            : "border-border bg-surface-subtle text-foreground hover:border-primary/50 hover:bg-muted",
                        )}
                      >
                        {#if cueColor !== null}
                          <span
                            class="size-1.5 shrink-0 rounded-full bg-[var(--dot-color)]"
                            style:--dot-color={cueColor}
                            aria-hidden="true"
                          ></span>
                        {/if}
                        <code lang="en">{cue.label}</code>
                      </button>
                    {:else}
                      <span
                        class="inline-flex items-center gap-1 rounded-md border border-border bg-surface-subtle px-1.5 py-px font-mono text-[11px] font-medium text-foreground"
                      >
                        {#if cueColor !== null}
                          <span
                            class="size-1.5 shrink-0 rounded-full bg-[var(--dot-color)]"
                            style:--dot-color={cueColor}
                            aria-hidden="true"
                          ></span>
                        {/if}
                        <code lang="en">{cue.label}</code>
                      </span>
                    {/if}
                  {/each}
                  {#if talk.has_unredacted_speakers && (hasPrimarySpeaker || hasSecondarySpeaker)}
                    <span
                      class="inline-flex flex-wrap items-center gap-1 rounded-md border border-border bg-surface-subtle px-1.5 py-px text-[11px] font-semibold text-foreground"
                    >
                      {#if line.speaker_name}
                        <span lang={primaryLang}>{line.speaker_name}</span>
                      {/if}
                      {#if hasSecondarySpeaker && line.secondary_speaker_name && line.secondary_speaker_name !== line.speaker_name}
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
                  <span class="text-xs text-muted-foreground italic">
                    {t.dialogue.redacted.linePlaceholder}
                  </span>
                  {#if showLineTextKey}
                    <code
                      lang="en"
                      class="rounded border border-border-subtle bg-card px-1.5 py-px font-mono text-[10px] text-muted-foreground"
                    >
                      {line.text_key}
                    </code>
                  {/if}
                </div>

                {#if voices.length > 0}
                  <div class="flex flex-col gap-1 pl-1">
                    {#each voices as voice, vIdx (`${talk.redacted_talk_id}:${line.dialog_node_id}:${vIdx}:${voice.source_file}`)}
                      {const copyId = $derived(
                        `redacted-voice:${talk.redacted_talk_id}:${line.dialog_node_id}:${vIdx}`,
                      )}
                      {const label = $derived(travelerLabel(voice.gender))}
                      {const pathParts = $derived(splitVoicePath(voice.source_file))}
                      <div class="flex min-w-0 items-center gap-1.5">
                        <Volume2
                          class="size-3 shrink-0 text-muted-foreground/80"
                          aria-hidden="true"
                        />
                        {#if hasTravelerLabels}
                          {#if label !== null}
                            <span
                              class={cn(
                                "inline-flex shrink-0 items-center justify-center rounded border border-border bg-surface-subtle px-1.5 py-px text-[10px] font-medium text-foreground",
                                travelerBadgeMinWidth,
                              )}
                            >
                              {label}
                            </span>
                          {:else}
                            <span
                              class={cn("inline-block shrink-0", travelerBadgeMinWidth)}
                              aria-hidden="true"
                            ></span>
                          {/if}
                        {/if}
                        <code lang="en" class="min-w-0 font-mono text-[11px] break-all select-all">
                          {#if pathParts.dir}<span class="text-muted-foreground">
                              {pathParts.dir}
                            </span>{/if}<span class="font-medium text-foreground">
                            {pathParts.filename}
                          </span>
                        </code>
                        <button
                          type="button"
                          onclick={() => onCopyText(copyId, voice.source_file)}
                          aria-label={t.dialogue.voice.copyVoicePath}
                          title={copiedId === copyId
                            ? t.dialogue.voice.copiedVoicePath
                            : t.dialogue.voice.copyVoicePath}
                          class="inline-flex size-5 shrink-0 items-center justify-center rounded border border-border-subtle bg-card text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                        >
                          {#if copiedId === copyId}
                            <Check class="size-2.5 text-diff-add-foreground" aria-hidden="true" />
                          {:else}
                            <Copy class="size-2.5" aria-hidden="true" />
                          {/if}
                        </button>
                      </div>
                    {/each}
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
                          {formatMessage(t.dialogue.redacted.branchTargetsLabel, {
                            targets: branchTargets.map((id) => `#${id}`).join(", "),
                          })}
                        </span>
                      </span>
                    {/if}
                    {#each backEdges as targetId (`back:${talk.redacted_talk_id}:${line.dialog_node_id}:${targetId}`)}
                      <button
                        type="button"
                        onclick={() => void jumpToRedactedNode(talk.redacted_talk_id, targetId)}
                        class="inline-flex items-center gap-1 rounded border border-border bg-surface-subtle px-1.5 py-px font-mono text-[10px] font-medium text-primary transition-colors hover:border-primary/50 hover:bg-accent focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                      >
                        <Undo2 class="size-2.5 shrink-0" aria-hidden="true" />
                        <span>
                          {formatMessage(t.dialogue.reader.backEdgeJump, { node: targetId })}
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
{/snippet}

{#if talks.length > 0}
  {#if framed}
    <div
      bind:this={containerEl}
      class="flex flex-col gap-2.5 rounded-xl border border-dashed border-warning-border/75 bg-warning/15 p-3"
    >
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="flex min-w-0 flex-wrap items-center gap-1.5">
          <EyeOff class="size-3.5 shrink-0 text-warning-foreground" aria-hidden="true" />
          <h3 class="text-xs font-semibold text-warning-foreground">
            {heading ?? t.dialogue.redacted.sectionHeading}
          </h3>
          <span
            class="inline-flex items-center rounded-full border border-warning-border/80 bg-warning/60 px-2 py-px font-mono text-[11px] font-medium text-warning-foreground tabular-nums"
          >
            {formatMessage(t.dialogue.redacted.talksSummary, {
              talks: numberFormatter.format(talks.length),
              lines: numberFormatter.format(totalRedactedLines),
            })}
          </span>
        </div>
        {#if !hideHeaderExpandButton}
          <Button variant="outline" size="xs" aria-expanded={allExpanded} onclick={toggleExpandAll}>
            {allExpanded ? t.dialogue.redacted.collapseAll : t.dialogue.redacted.expandAll}
          </Button>
        {/if}
      </div>
      {@render renderTalkList()}
    </div>
  {:else}
    <div bind:this={containerEl} class="flex flex-col gap-2.5">
      <div
        class="flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle pb-1.5"
      >
        {#if heading !== undefined}
          <h2 class="text-sm font-semibold text-foreground">{heading}</h2>
        {:else}
          <span class="text-xs font-medium text-muted-foreground tabular-nums">
            {formatMessage(t.dialogue.redacted.talksSummary, {
              talks: numberFormatter.format(talks.length),
              lines: numberFormatter.format(totalRedactedLines),
            })}
          </span>
        {/if}
        {#if !hideHeaderExpandButton}
          <Button variant="outline" size="xs" aria-expanded={allExpanded} onclick={toggleExpandAll}>
            {allExpanded ? t.dialogue.redacted.collapseAll : t.dialogue.redacted.expandAll}
          </Button>
        {/if}
      </div>
      {@render renderTalkList()}
    </div>
  {/if}
{/if}
