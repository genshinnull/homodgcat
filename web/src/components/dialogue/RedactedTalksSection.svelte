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

  const MAX_SUMMARY_CUES = 4;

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

  let p: Props = $props();
  let containerEl = $state<HTMLElement | null>(null);
  let highlightedKey = $state<string | null>(null);

  const rt = $derived(i18n.t.dialogue.redacted);
  const selectedCues = $derived(p.selectedVoiceCues ?? new Set<string>());
  const cueColors = $derived(p.voiceCueColors ?? new Map<string, string>());
  const primaryLang = $derived(localeToHtmlLang(p.locale));
  const secondaryLang = $derived(p.secondaryLocale ? localeToHtmlLang(p.secondaryLocale) : "en");
  const totalLines = $derived(
    p.talks.reduce((a, t) => a + (t.line_count ?? t.lines?.length ?? 0), 0),
  );
  const talksSig = $derived(p.talks.map((t) => t.redacted_talk_id).join(","));
  const autoLimit = $derived(p.autoExpandLimit ?? DEFAULT_REDACTED_AUTO_EXPAND_LIMIT);

  let localOpenIds = $derived.by<readonly number[]>(() => {
    void talksSig;
    void autoLimit;
    return untrack(() =>
      p.talks
        .filter((t) => shouldInitiallyExpandRedactedTalk(t, p.talks.length, autoLimit))
        .map((t) => t.redacted_talk_id),
    );
  });

  const openIds = $derived(p.openTalkIds ?? new Set(localOpenIds));
  const allExpanded = $derived(
    p.talks.length > 0 && p.talks.every((t) => openIds.has(t.redacted_talk_id)),
  );
  const summaryText = $derived(
    i18n.fmt(rt.talksSummary, { talks: i18n.num(p.talks.length), lines: i18n.num(totalLines) }),
  );

  function handleTalkToggle(talkId: number, isOpen: boolean): void {
    if (p.onToggleTalk) return p.onToggleTalk(talkId, isOpen);
    if (openIds.has(talkId) !== isOpen) {
      localOpenIds = isOpen
        ? [...localOpenIds, talkId]
        : localOpenIds.filter((id) => id !== talkId);
    }
  }

  function toggleExpandAll(): void {
    if (p.onToggleTalk) {
      const next = !allExpanded;
      for (const talk of p.talks) p.onToggleTalk(talk.redacted_talk_id, next);
      return;
    }
    localOpenIds = allExpanded ? [] : p.talks.map((t) => t.redacted_talk_id);
  }

  function talkLabel(talk: RedactedTalkView): string {
    if (talk.talk_id != null) return `talk:${talk.talk_id}`;
    const ls = talk.lines ?? [];
    if (ls.length === 1) return `${talk.source_kind} #${ls[0]!.dialog_node_id}`;
    if (ls.length > 1)
      return `${talk.source_kind} #${ls[0]!.dialog_node_id}–#${ls.at(-1)!.dialog_node_id}`;
    return `${talk.source_kind} #${talk.redacted_talk_id}`;
  }

  function lineInfo(
    talk: RedactedTalkView,
    lines: readonly RedactedLineView[],
    line: RedactedLineView,
    idx: number,
  ) {
    const depth = Math.min(line.branch_depth ?? 0, 4);
    const voices = orderVoiceRefs(line.voices);
    const lineCues = extractNodeVoiceCues(line.voices);
    const backEdges = line.back_edge_ids ?? [];
    const backSet = new Set(backEdges);
    const fwd = (line.next_dialog_ids ?? []).filter((id) => !backSet.has(id));
    const branches =
      fwd.length > 1 || (fwd.length === 1 && fwd[0] !== lines[idx + 1]?.dialog_node_id) ? fwd : [];
    const domKey = `redacted-${talk.redacted_talk_id}-${line.dialog_node_id}-${line.seq_idx}`;
    const matchesCue = selectedCues.size > 0 && lineCues.some((c) => selectedCues.has(c.key));
    const cueColor0 = lineCues[0] ? (cueColors.get(lineCues[0].key) ?? null) : null;
    const isHl =
      highlightedKey === `${talk.redacted_talk_id}:${line.dialog_node_id}` ||
      p.highlightedRedactedKey === domKey;
    return { depth, voices, lineCues, backEdges, branches, domKey, matchesCue, cueColor0, isHl };
  }

  async function jumpToNode(talkId: number, nodeId: number): Promise<void> {
    if (typeof document === "undefined") return;
    const el = (containerEl ?? document).querySelector<HTMLElement>(
      `[data-redacted-talk-id="${talkId}"][data-redacted-node-id="${nodeId}"]`,
    );
    if (!el) return;
    highlightedKey = `${talkId}:${nodeId}`;
    await scrollElementIntoViewAsync(el, { behavior: "smooth", block: "center" });
    el.focus({ preventScroll: true });
  }
</script>

{#snippet cueLabelChip(label: string, color: string | null)}
  {#if color !== null}<span
      class="size-1.5 shrink-0 rounded-full bg-[var(--dot-color)]"
      style:--dot-color={color}
      aria-hidden="true"
    ></span>{/if}
  <code lang="en">{label}</code>
{/snippet}

{#if p.talks.length > 0}
  <div
    bind:this={containerEl}
    class={cn(
      "flex flex-col gap-2.5",
      p.framed && "rounded-xl border border-dashed border-warning-border/75 bg-warning/15 p-3",
    )}
  >
    <div
      class={cn(
        "flex flex-wrap items-center justify-between gap-2",
        !p.framed && "border-b border-border-subtle pb-1.5",
      )}
    >
      {#if p.framed}
        <div class="flex min-w-0 flex-wrap items-center gap-1.5">
          <EyeOff class="size-3.5 shrink-0 text-warning-foreground" aria-hidden="true" />
          <h3 class="text-xs font-semibold text-warning-foreground">
            {p.heading ?? rt.sectionHeading}
          </h3>
          <StatusBadge tone="warn" mono class="border-warning-border/80 bg-warning/60">
            {summaryText}
          </StatusBadge>
        </div>
      {:else if p.heading !== undefined}
        <h2 class="text-sm font-semibold text-foreground">{p.heading}</h2>
      {:else}
        <span class="ui-kicker tabular-nums">{summaryText}</span>
      {/if}
      {#if !p.hideHeaderExpandButton}
        <Button variant="outline" size="xs" aria-expanded={allExpanded} onclick={toggleExpandAll}>
          {allExpanded ? rt.collapseAll : rt.expandAll}
        </Button>
      {/if}
    </div>

    <div class="flex flex-col gap-2.5">
      {#each p.talks as talk (talk.redacted_talk_id)}
        {const helpful = $derived(shouldAutoExpandRedactedTalk(talk))}
        {const lines = $derived(talk.lines ?? [])}
        {const cues = $derived(getRedactedTalkVoiceCues(talk))}
        {const overflow = $derived(Math.max(0, cues.length - MAX_SUMMARY_CUES))}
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
                {talkLabel(talk)}
              </code>
              <StatusBadge tone="warn" class="bg-warning/70">
                {i18n.count(i18n.t.dialogue.reader.redactedBadge, talk.line_count ?? lines.length)}
              </StatusBadge>
              {#if (talk.voiced_line_count ?? 0) > 0}
                <VoicedCount
                  count={talk.voiced_line_count!}
                  title={i18n.t.dialogue.voice.voicedBadgeTooltip}
                  iconClass="size-3 shrink-0"
                  class="rounded-full border border-border-subtle bg-card px-2 py-px text-[11px]"
                />
              {/if}
              {#if cues.length > 0}
                {#each cues.slice(0, MAX_SUMMARY_CUES) as cue (`s-${talk.redacted_talk_id}-${cue.key}`)}
                  <span
                    class={cn(
                      "archival-pill font-mono text-[10px] tabular-nums",
                      selectedCues.has(cue.key)
                        ? "border-primary/60 bg-accent font-semibold text-accent-foreground"
                        : "bg-card/90 text-foreground",
                    )}
                  >
                    {@render cueLabelChip(cue.label, cueColors.get(cue.key) ?? null)}
                    <span class="text-muted-foreground">×{i18n.num(cue.count)}</span>
                  </span>
                {/each}
                {#if overflow > 0}<StatusBadge tone="neutral" size="xs" mono class="bg-card/80">
                    +{i18n.num(overflow)}
                  </StatusBadge>{/if}
              {:else if talk.has_unredacted_speakers}
                <StatusBadge tone="neutral" size="xs" class="border-border text-foreground">
                  {rt.speakersRecoveredBadge}
                </StatusBadge>
              {:else}
                {const metaCast = $derived(getRedactedMetadataCast(talk))}
                {#if metaCast !== null}
                  <span
                    title={rt.metadataParticipantsTooltip}
                    class="inline-flex flex-wrap items-center gap-1 rounded-full border border-warning-border/80 bg-warning/40 px-2 py-px text-[10px] text-warning-foreground"
                  >
                    <span class="font-medium">{rt.metadataParticipantsLabel}</span>
                    {#each metaCast.visible as spName (`m-${talk.redacted_talk_id}-${spName}`)}
                      <span
                        lang={primaryLang}
                        class="rounded border border-warning-border/60 bg-card/85 px-1.5 py-px font-medium text-foreground"
                      >
                        {spName}
                      </span>
                    {/each}
                    {#if metaCast.overflowCount > 0}<span
                        class="font-mono font-semibold text-warning-foreground"
                      >
                        {i18n.count(rt.metadataParticipantsOverflow, metaCast.overflowCount)}
                      </span>{/if}
                  </span>
                {/if}
              {/if}
            </span>
          </summary>

          {#if lines.length > 0}
            <ol class="flex flex-col gap-1 border-t border-warning-border/40 px-3 py-2.5">
              {#each lines as line, idx (`${talk.redacted_talk_id}:${line.dialog_node_id}:${line.seq_idx}`)}
                {const info = $derived(lineInfo(talk, lines, line, idx))}
                <li
                  tabindex="-1"
                  data-redacted-talk-id={String(talk.redacted_talk_id)}
                  data-redacted-node-id={String(line.dialog_node_id)}
                  data-redacted-dom-key={info.domKey}
                  style:--cue-accent={info.matchesCue
                    ? (info.cueColor0 ?? "var(--primary)")
                    : undefined}
                  class={cn(
                    "ui-scroll-target flex flex-col gap-1 rounded-lg px-2.5 py-1.5 text-xs transition-colors",
                    info.depth > 0 && "border-l-2 border-warning-border/65 pl-3",
                    info.matchesCue &&
                      info.depth === 0 &&
                      "border-l-2 border-[var(--cue-accent)] bg-accent/25 pl-2.5",
                    DEPTH_MARGIN[info.depth],
                    selectedCues.size > 0 && !info.matchesCue && "opacity-45",
                    info.isHl
                      ? "bg-accent/45 ring-2 ring-primary/60"
                      : "hover:bg-surface-subtle/65",
                  )}
                >
                  <div class="flex flex-wrap items-center gap-1.5">
                    <code lang="en" class="archival-code tabular-nums">#{line.dialog_node_id}</code>
                    {#each info.lineCues as cue (`l-${info.domKey}-${cue.key}`)}
                      {const color = $derived(cueColors.get(cue.key) ?? null)}
                      {const sel = $derived(selectedCues.has(cue.key))}
                      {#if p.onToggleVoiceCue !== undefined}
                        <button
                          type="button"
                          aria-pressed={sel}
                          data-active={sel ? "accent" : undefined}
                          onclick={() => p.onToggleVoiceCue?.(cue.key, info.domKey)}
                          class="ui-toggle-chip h-auto bg-surface-subtle px-1.5 py-px font-mono text-[11px] font-medium"
                        >
                          {@render cueLabelChip(cue.label, color)}
                        </button>
                      {:else}
                        <span
                          class="ui-chip rounded-md border-border font-mono font-medium text-foreground"
                        >
                          {@render cueLabelChip(cue.label, color)}
                        </span>
                      {/if}
                    {/each}
                    {#if talk.has_unredacted_speakers && (line.speaker_name || (p.secondaryLocale != null && line.secondary_speaker_name))}
                      <span
                        class="ui-chip flex-wrap rounded-md border-border font-semibold text-foreground"
                      >
                        {#if line.speaker_name}<span lang={primaryLang}>
                            {line.speaker_name}
                          </span>{/if}
                        {#if p.secondaryLocale != null && line.secondary_speaker_name && line.secondary_speaker_name !== line.speaker_name}
                          {#if line.speaker_name}<span
                              class="font-normal text-muted-foreground"
                              aria-hidden="true"
                            >
                              /
                            </span>{/if}
                          <span lang={secondaryLang} class="font-medium text-muted-foreground">
                            {line.secondary_speaker_name}
                          </span>
                        {/if}
                      </span>
                    {/if}
                    <span class="text-xs text-muted-foreground italic">{rt.linePlaceholder}</span>
                    {#if p.showTechIds || !helpful}<code
                        lang="en"
                        class="archival-code bg-card text-[10px]"
                      >
                        {line.text_key}
                      </code>{/if}
                  </div>

                  {#if info.voices.length > 0}
                    <div class="pl-1">
                      <VoiceRefsList
                        lineKey={info.domKey}
                        voices={info.voices}
                        voiceConfig={p.voiceConfig}
                        voiceAudio={p.voiceAudio}
                        voicePlayer={p.voicePlayer}
                        copiedId={p.copiedId}
                        copyIdPrefix={`redacted-voice:${info.domKey}`}
                        onCopyPath={p.onCopyText}
                        variant="inline"
                      />
                    </div>
                  {/if}

                  {#if info.branches.length > 0 || info.backEdges.length > 0}
                    <div class="flex flex-wrap items-center gap-1.5 pl-1">
                      {#if info.branches.length > 0}
                        <span class="ui-chip font-mono text-[10px] text-muted-foreground">
                          <CornerDownRight class="size-2.5 shrink-0" aria-hidden="true" />
                          <span>
                            {i18n.fmt(rt.branchTargetsLabel, {
                              targets: info.branches.map((id) => `#${id}`).join(", "),
                            })}
                          </span>
                        </span>
                      {/if}
                      {#each info.backEdges as targetId (`b:${talk.redacted_talk_id}:${line.dialog_node_id}:${targetId}`)}
                        <button
                          type="button"
                          onclick={() => void jumpToNode(talk.redacted_talk_id, targetId)}
                          class="ui-chip border-border font-mono text-[10px] font-medium text-primary hover:border-primary/50 hover:bg-accent"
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
