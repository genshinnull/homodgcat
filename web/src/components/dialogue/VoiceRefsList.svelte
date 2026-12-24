<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import CircleAlert from "@lucide/svelte/icons/circle-alert";
  import Copy from "@lucide/svelte/icons/copy";
  import Download from "@lucide/svelte/icons/download";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import Pause from "@lucide/svelte/icons/pause";
  import Play from "@lucide/svelte/icons/play";
  import Volume2 from "@lucide/svelte/icons/volume-2";

  import type { DialogueVoiceRefView, VoiceConfigView } from "@/generated/types";
  import { orderVoiceRefs, splitVoicePath } from "@/lib/dialogue-script.ts";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import { cn } from "@/lib/utils.ts";
  import type { VoiceAudioController } from "@/lib/voice-audio.svelte.ts";
  import {
    formatVoiceDuration,
    formatVoiceTime,
    getAvailableLanguagesForRefs,
    getVoiceAudioRev,
    getVoiceLanguageLabel,
    getVoiceLanguageName,
    voiceTakeKey,
    type VoiceAudioMap,
  } from "@/lib/voice-audio.ts";

  interface Props {
    lineKey: string;
    voices: readonly DialogueVoiceRefView[];
    voiceConfig?: VoiceConfigView | null;
    voiceAudio?: VoiceAudioMap;
    voicePlayer?: VoiceAudioController;
    copiedId: string | null;
    copyIdPrefix: string;
    onCopyPath: (id: string, path: string) => void;
    variant?: "popover" | "inline";
  }

  let {
    lineKey,
    voices,
    voiceConfig = null,
    voiceAudio = {},
    voicePlayer,
    copiedId,
    copyIdPrefix,
    onCopyPath,
    variant = "popover",
  }: Props = $props();

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const orderedVoices = $derived(orderVoiceRefs(voices));
  const hasTravelerLabels = $derived(
    orderedVoices.some((voice) => voice.gender === 1 || voice.gender === 2),
  );
  const travelerBadgeMinWidth = $derived(uiLang === "zh-Hans" ? "min-w-9" : "min-w-13");
  const configLanguages = $derived(voiceConfig?.languages ?? []);
  const availableLineLangs = $derived(
    getAvailableLanguagesForRefs(voiceConfig, voiceAudio, orderedVoices),
  );
  const availableLineLangSet = $derived(new Set(availableLineLangs));
  const hasAudio = $derived(
    voiceConfig !== null &&
      voiceConfig !== undefined &&
      voicePlayer !== undefined &&
      availableLineLangs.length > 0,
  );
  const effectiveLang = $derived(
    hasAudio && voicePlayer !== undefined
      ? voicePlayer.resolveLineLang(lineKey, orderedVoices)
      : null,
  );
  const isPopover = $derived(variant === "popover");

  function travelerLabel(gender: number | undefined): string | null {
    if (gender === 2) {
      return t.dialogue.voice.travelerAether;
    }
    if (gender === 1) {
      return t.dialogue.voice.travelerLumine;
    }
    return null;
  }

  function handleSeekInput(event: Event): void {
    const input = event.currentTarget as HTMLInputElement;
    const nextTime = Number.parseFloat(input.value);
    if (Number.isFinite(nextTime)) {
      voicePlayer?.seek(nextTime);
    }
  }
</script>

<div class="flex flex-col gap-1.5">
  {#if hasAudio && configLanguages.length > 0}
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div
        role="group"
        aria-label={t.dialogue.voice.languageGroupLabel}
        class="inline-flex shrink-0 items-center gap-0.5 rounded-md border border-border bg-surface-subtle p-0.5"
      >
        {#each configLanguages as lang (lang)}
          {const isAvailable = $derived(availableLineLangSet.has(lang))}
          {const isSelected = $derived(effectiveLang === lang)}
          {const shortLabel = $derived(getVoiceLanguageLabel(lang, t.dialogue.voice))}
          {const fullName = $derived(getVoiceLanguageName(lang, t.dialogue.voice))}
          <button
            type="button"
            disabled={!isAvailable}
            aria-pressed={isSelected}
            title={isAvailable
              ? fullName
              : formatMessage(t.dialogue.voice.languageUnavailable, { language: fullName })}
            onclick={() => voicePlayer?.selectLanguage(lang, lineKey)}
            class={cn(
              "inline-flex h-5 items-center rounded px-1.5 text-[11px] transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring disabled:cursor-not-allowed disabled:opacity-40",
              isSelected
                ? "bg-primary font-semibold text-primary-foreground"
                : "text-muted-foreground hover:bg-muted hover:text-foreground",
            )}
          >
            {shortLabel}
          </button>
        {/each}
      </div>
    </div>
  {/if}

  <ul class="flex flex-col gap-1">
    {#each orderedVoices as voice, idx (`${lineKey}:${idx}:${voice.source_file}`)}
      {const copyId = $derived(`${copyIdPrefix}:${idx}`)}
      {const takeKey = $derived(voiceTakeKey(lineKey, voice.source_file))}
      {const label = $derived(travelerLabel(voice.gender))}
      {const pathParts = $derived(splitVoicePath(voice.source_file))}
      {const takeRev = $derived(
        hasAudio && effectiveLang !== null
          ? getVoiceAudioRev(voiceAudio, voice.source_file, effectiveLang)
          : null,
      )}
      {const takeHasAudio = $derived(hasAudio && effectiveLang !== null && takeRev !== null)}
      {const takeStatus = $derived(
        takeHasAudio && voicePlayer !== undefined ? voicePlayer.getTakeStatus(takeKey) : "idle",
      )}
      {const isTakeActive = $derived(
        takeHasAudio && voicePlayer !== undefined && voicePlayer.isTakeActive(takeKey),
      )}
      {const isTakePlaying = $derived(takeStatus === "playing")}
      {const isTakeLoading = $derived(takeStatus === "loading")}
      {const isTakeError = $derived(takeStatus === "error")}
      {const downloadStatus = $derived(
        takeHasAudio && effectiveLang !== null && voicePlayer !== undefined
          ? voicePlayer.getDownloadStatus(takeKey, effectiveLang)
          : "idle",
      )}
      {const playButtonLabel = $derived(
        !takeHasAudio
          ? t.dialogue.voice.audioUnavailable
          : isTakePlaying
            ? t.dialogue.voice.pauseAudio
            : isTakeLoading
              ? t.dialogue.voice.loadingAudio
              : isTakeError
                ? t.dialogue.voice.playError
                : t.dialogue.voice.playAudio,
      )}
      {const downloadButtonLabel = $derived(
        downloadStatus === "loading"
          ? t.dialogue.voice.downloadingAudio
          : downloadStatus === "error"
            ? t.dialogue.voice.downloadError
            : t.dialogue.voice.downloadAudio,
      )}
      <li
        class={cn(
          "flex flex-col gap-1.5",
          isPopover
            ? cn(
                "rounded-lg border px-2 py-1.5",
                isTakeActive
                  ? "border-primary/45 bg-accent/25"
                  : "border-border-subtle bg-surface-subtle/75",
              )
            : hasAudio
              ? cn(
                  "rounded-md border px-2 py-1",
                  isTakeActive
                    ? "border-primary/45 bg-accent/25"
                    : "border-border-subtle/80 bg-surface-subtle/50",
                )
              : "",
        )}
      >
        <div class="flex min-w-0 items-center justify-between gap-2">
          <div class="flex min-w-0 flex-1 items-center gap-1.5">
            {#if hasAudio}
              <button
                type="button"
                data-popover-action={isPopover && takeHasAudio ? "" : undefined}
                disabled={!takeHasAudio}
                onclick={() => {
                  if (takeHasAudio && effectiveLang !== null) {
                    voicePlayer?.togglePlay(
                      { lineKey, takeKey, sourceFile: voice.source_file },
                      effectiveLang,
                    );
                  }
                }}
                aria-label={playButtonLabel}
                title={playButtonLabel}
                class={cn(
                  "inline-flex shrink-0 items-center justify-center rounded-md border transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring disabled:cursor-not-allowed disabled:opacity-40",
                  isPopover ? "size-6" : "size-5",
                  isTakePlaying || isTakeLoading
                    ? "border-primary bg-primary text-primary-foreground"
                    : isTakeError
                      ? "border-destructive/50 bg-card text-destructive hover:bg-muted"
                      : "border-border-subtle bg-card text-foreground hover:border-primary/50 hover:bg-accent hover:text-primary",
                )}
              >
                {#if isTakeLoading}
                  <LoaderCircle class="size-3 animate-spin" aria-hidden="true" />
                {:else if isTakePlaying}
                  <Pause class="size-3" aria-hidden="true" />
                {:else if isTakeError}
                  <CircleAlert class="size-3" aria-hidden="true" />
                {:else}
                  <Play class="size-3" aria-hidden="true" />
                {/if}
              </button>
            {:else if !isPopover || !hasTravelerLabels}
              <Volume2 class="size-3 shrink-0 text-muted-foreground/80" aria-hidden="true" />
            {/if}

            {#if hasTravelerLabels}
              {#if label !== null}
                <span
                  class={cn(
                    "inline-flex shrink-0 items-center justify-center rounded border px-1.5 py-px font-sans text-[10px] font-medium text-foreground",
                    isPopover ? "border-border bg-card" : "border-border-subtle bg-surface-subtle",
                    travelerBadgeMinWidth,
                  )}
                >
                  {label}
                </span>
              {:else}
                <span class={cn("inline-block shrink-0", travelerBadgeMinWidth)} aria-hidden="true"
                ></span>
              {/if}
            {/if}

            <code lang="en" class="min-w-0 flex-1 font-mono text-[11px] break-all select-all">
              {#if pathParts.dir}<span class="text-muted-foreground">
                  {pathParts.dir}
                </span>{/if}<span class="font-medium text-foreground">{pathParts.filename}</span>
            </code>
          </div>

          <div class="flex shrink-0 items-center gap-1">
            {#if takeHasAudio}
              <button
                type="button"
                disabled={downloadStatus === "loading"}
                onclick={() => {
                  if (effectiveLang !== null) {
                    void voicePlayer?.download(takeKey, voice.source_file, effectiveLang);
                  }
                }}
                aria-label={downloadButtonLabel}
                title={downloadButtonLabel}
                class={cn(
                  "inline-flex shrink-0 items-center justify-center rounded-md border border-border-subtle bg-card transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring disabled:cursor-wait disabled:opacity-60",
                  isPopover ? "size-6" : "size-5",
                  downloadStatus === "error"
                    ? "border-destructive/50 text-destructive hover:bg-muted"
                    : "text-muted-foreground hover:bg-muted hover:text-foreground",
                )}
              >
                {#if downloadStatus === "loading"}
                  <LoaderCircle class="size-3 animate-spin" aria-hidden="true" />
                {:else if downloadStatus === "error"}
                  <CircleAlert class="size-3" aria-hidden="true" />
                {:else}
                  <Download class="size-3" aria-hidden="true" />
                {/if}
              </button>
            {/if}

            <button
              type="button"
              data-popover-action={isPopover && !hasAudio ? "" : undefined}
              onclick={() => onCopyPath(copyId, voice.source_file)}
              aria-label={t.dialogue.voice.copyVoicePath}
              title={copiedId === copyId
                ? t.dialogue.voice.copiedVoicePath
                : t.dialogue.voice.copyVoicePath}
              class={cn(
                "inline-flex shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                isPopover || hasAudio
                  ? "border border-border-subtle bg-card"
                  : "border border-transparent",
                isPopover ? "size-6" : "size-5",
              )}
            >
              {#if copiedId === copyId}
                <Check class="size-3 text-diff-add-foreground" aria-hidden="true" />
              {:else}
                <Copy class="size-3" aria-hidden="true" />
              {/if}
            </button>
          </div>
        </div>

        {#if isTakeActive && voicePlayer !== undefined}
          {#if isTakeError}
            <p role="status" class="text-[11px] text-destructive">
              {t.dialogue.voice.playError}
            </p>
          {:else}
            <div class="flex items-center gap-2 pt-0.5">
              <input
                type="range"
                min="0"
                max={voicePlayer.duration > 0 ? voicePlayer.duration : 1}
                step="0.05"
                value={voicePlayer.currentTime}
                disabled={voicePlayer.duration <= 0}
                aria-label={t.dialogue.voice.seekLabel}
                aria-valuetext={`${formatVoiceTime(voicePlayer.currentTime)} / ${formatVoiceDuration(voicePlayer.duration)}`}
                oninput={handleSeekInput}
                class="h-1.5 min-w-24 flex-1 cursor-pointer accent-primary disabled:cursor-not-allowed disabled:opacity-50"
              />
              <span class="shrink-0 font-mono text-[10px] text-muted-foreground tabular-nums">
                {formatVoiceTime(voicePlayer.currentTime)} / {formatVoiceDuration(
                  voicePlayer.duration,
                )}
              </span>
            </div>
          {/if}
        {/if}

        {#if downloadStatus === "error"}
          <p role="status" class="text-[11px] text-destructive">
            {t.dialogue.voice.downloadError}
          </p>
        {/if}
      </li>
    {/each}
  </ul>
</div>
