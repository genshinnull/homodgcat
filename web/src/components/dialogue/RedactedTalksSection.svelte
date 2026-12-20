<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import Copy from "@lucide/svelte/icons/copy";
  import CornerDownRight from "@lucide/svelte/icons/corner-down-right";
  import EyeOff from "@lucide/svelte/icons/eye-off";
  import Undo2 from "@lucide/svelte/icons/undo-2";
  import Volume2 from "@lucide/svelte/icons/volume-2";

  import type { RedactedLineView, RedactedTalkView } from "@/generated/types";
  import {
    scrollElementIntoViewAsync,
    shouldAutoExpandRedactedTalk,
  } from "@/lib/dialogue-script.ts";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import type { Locale } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    talks: readonly RedactedTalkView[];
    locale: Locale;
    showTechIds: boolean;
    copiedId: string | null;
    onCopyText: (id: string, value: string) => void;
  }

  let { talks, locale, showTechIds, copiedId, onCopyText }: Props = $props();

  let containerEl = $state<HTMLElement | null>(null);
  let highlightedKey = $state<string | null>(null);

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const primaryLang = $derived(locale === "CHS" ? "zh-Hans" : "en");
  const numberFormatter = $derived(new Intl.NumberFormat(uiLang));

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

{#if talks.length > 0}
  <div bind:this={containerEl} class="flex flex-col gap-2.5">
    {#each talks as talk (talk.redacted_talk_id)}
      {@const autoExpand = shouldAutoExpandRedactedTalk(talk)}
      {@const talkLines = talk.lines ?? []}
      {@const talkLineCount = talk.line_count ?? talkLines.length}
      {@const talkVoicedCount = talk.voiced_line_count ?? 0}
      {@const showLineTextKey = showTechIds || !autoExpand}
      <details
        open={autoExpand}
        class="redacted-disclosure overflow-hidden rounded-xl border border-warning-border/70 bg-card/75"
      >
        <summary
          class="flex cursor-pointer flex-wrap items-center justify-between gap-2 bg-warning/25 px-3.5 py-2.5 text-xs transition-colors select-none hover:bg-warning/40 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring"
        >
          <span class="flex min-w-0 flex-wrap items-center gap-1.5">
            <ChevronRight
              class="redacted-disclosure-chevron size-3.5 shrink-0 text-warning-foreground"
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
                title={t.dialogue.voice.scriptedTooltip}
                class="inline-flex items-center gap-1 rounded-full border border-border-subtle bg-card px-2 py-px font-mono text-[11px] text-muted-foreground tabular-nums"
              >
                <Volume2 class="size-3 shrink-0" aria-hidden="true" />
                <span>{numberFormatter.format(talkVoicedCount)}</span>
                <span class="sr-only">{t.dialogue.voice.voicedLinesSr}</span>
              </span>
            {/if}
            {#if talk.has_unredacted_speakers}
              <span
                class="inline-flex items-center rounded-full border border-border bg-surface-subtle px-2 py-px text-[10px] font-medium text-foreground"
              >
                {t.dialogue.redacted.speakersRecoveredBadge}
              </span>
            {/if}
          </span>
        </summary>

        {#if talkLines.length > 0}
          <ol class="flex flex-col gap-1 border-t border-warning-border/40 px-3 py-2.5">
            {#each talkLines as line, idx (`${talk.redacted_talk_id}:${line.dialog_node_id}:${line.seq_idx}`)}
              {@const clampedDepth = Math.min(line.branch_depth ?? 0, 4)}
              {@const voices = line.voices ?? []}
              {@const branchTargets = resolveBranchTargets(talkLines, idx)}
              {@const backEdges = line.back_edge_ids ?? []}
              {@const isHighlighted =
                highlightedKey === `${talk.redacted_talk_id}:${line.dialog_node_id}`}
              <li
                tabindex="-1"
                data-redacted-talk-id={String(talk.redacted_talk_id)}
                data-redacted-node-id={String(line.dialog_node_id)}
                class={cn(
                  "flex scroll-mt-32 flex-col gap-1 rounded-lg px-2.5 py-1.5 text-xs transition-colors outline-none",
                  clampedDepth > 0 ? "border-l-2 border-warning-border/65 pl-3" : "",
                  clampedDepth === 2
                    ? "ml-3"
                    : clampedDepth === 3
                      ? "ml-6"
                      : clampedDepth >= 4
                        ? "ml-9"
                        : "",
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
                  {#if talk.has_unredacted_speakers && line.speaker_name}
                    <span
                      lang={primaryLang}
                      class="inline-flex items-center rounded-md border border-border bg-surface-subtle px-1.5 py-px text-[11px] font-semibold text-foreground"
                    >
                      {line.speaker_name}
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
                      {@const copyId = `redacted-voice:${talk.redacted_talk_id}:${line.dialog_node_id}:${vIdx}`}
                      {@const label = travelerLabel(voice.gender)}
                      <div class="flex flex-wrap items-center gap-1.5">
                        <Volume2
                          class="size-3 shrink-0 text-muted-foreground/80"
                          aria-hidden="true"
                        />
                        {#if label !== null}
                          <span
                            title={t.dialogue.voice.travelerChoiceTooltip}
                            class="inline-flex shrink-0 items-center rounded border border-border bg-surface-subtle px-1.5 py-px text-[10px] font-medium text-foreground"
                          >
                            {label}
                          </span>
                        {/if}
                        <code
                          lang="en"
                          class="min-w-0 font-mono text-[11px] break-all text-foreground/90 select-all"
                        >
                          {voice.source_file}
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
{/if}
