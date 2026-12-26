<script lang="ts" module>
  import type { SegmentedOption } from "@/components/shared";
  import type { DialogueVoiceRefView, VoiceConfigView } from "@/generated/types";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import {
    getAvailableLanguagesForRefs,
    getVoiceLanguageLabel,
    getVoiceLanguageName,
    type VoiceAudioMap,
  } from "@/lib/voice-audio.ts";

  export function buildVoiceLangOptions(
    voiceConfig: VoiceConfigView | null | undefined,
    voiceAudio: VoiceAudioMap,
    voices: readonly DialogueVoiceRefView[],
  ): readonly SegmentedOption<string>[] {
    const avail = new Set(getAvailableLanguagesForRefs(voiceConfig, voiceAudio, voices));
    if (avail.size === 0 || !voiceConfig) return [];
    const vt = i18n.t.dialogue.voice;
    return voiceConfig.languages.map((lang) => {
      const ok = avail.has(lang);
      const fullName = getVoiceLanguageName(lang, vt);
      return {
        value: lang,
        label: getVoiceLanguageLabel(lang, vt),
        disabled: !ok,
        title: ok ? fullName : i18n.fmt(vt.languageUnavailable, { language: fullName }),
      };
    });
  }
</script>

<script lang="ts">
  import CircleAlert from "@lucide/svelte/icons/circle-alert";
  import Download from "@lucide/svelte/icons/download";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import Pause from "@lucide/svelte/icons/pause";
  import Play from "@lucide/svelte/icons/play";
  import Volume2 from "@lucide/svelte/icons/volume-2";
  import VolumeOff from "@lucide/svelte/icons/volume-off";

  import { CopyButton, SegmentedToggle } from "@/components/shared";
  import { orderVoiceRefs, splitVoicePath } from "@/lib/dialogue-script.ts";
  import { cn } from "@/lib/utils.ts";
  import type { VoiceAudioController } from "@/lib/voice-audio.svelte.ts";
  import {
    formatVoiceDuration,
    formatVoiceTime,
    getVoiceAudioRev,
    voiceTakeKey,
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
    onInteract?: () => void;
    hideLanguageSwitcher?: boolean;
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
    onInteract,
    hideLanguageSwitcher = false,
    variant = "popover",
  }: Props = $props();

  const vt = $derived(i18n.t.dialogue.voice);
  const orderedVoices = $derived(orderVoiceRefs(voices));
  const hasTravelerLabels = $derived(orderedVoices.some((v) => v.gender === 1 || v.gender === 2));
  const travelerMinW = $derived(i18n.lang === "zh-Hans" ? "min-w-9" : "min-w-13");
  const audioEnabled = $derived(voiceConfig != null);
  const langOptions = $derived(buildVoiceLangOptions(voiceConfig, voiceAudio, orderedVoices));
  const hasAudio = $derived(audioEnabled && voicePlayer !== undefined && langOptions.length > 0);
  const effectiveLang = $derived(
    hasAudio && voicePlayer !== undefined
      ? voicePlayer.resolveLineLang(lineKey, orderedVoices)
      : null,
  );
  const isPopover = $derived(variant === "popover");

  const playLabelFor = (status: string, playable: boolean): string =>
    !playable
      ? vt.audioUnavailable
      : status === "playing"
        ? vt.pauseAudio
        : status === "loading"
          ? vt.loadingAudio
          : status === "error"
            ? vt.playError
            : vt.playAudio;

  const dlLabelFor = (status: string): string =>
    status === "loading"
      ? vt.downloadingAudio
      : status === "error"
        ? vt.downloadError
        : vt.downloadAudio;
</script>

<div class="flex flex-col gap-1.5">
  {#if hasAudio && !hideLanguageSwitcher && voicePlayer !== undefined}
    <div class="flex flex-wrap items-center justify-between gap-2">
      <SegmentedToggle
        options={langOptions}
        value={effectiveLang ?? ""}
        onSelect={(lang) => {
          onInteract?.();
          voicePlayer.selectLanguage(lang, lineKey);
        }}
        ariaLabel={vt.languageGroupLabel}
        size="xs"
        allowReselect
      />
    </div>
  {:else if isPopover && audioEnabled && !hasAudio}
    <p class="px-0.5 text-[11px] text-muted-foreground">{vt.lineAudioUnavailable}</p>
  {/if}

  <ul class="flex flex-col gap-1">
    {#each orderedVoices as voice, idx (`${lineKey}:${idx}:${voice.source_file}`)}
      {const copyId = $derived(`${copyIdPrefix}:${idx}`)}
      {const takeKey = $derived(voiceTakeKey(lineKey, voice.source_file))}
      {const label = $derived(
        voice.gender === 2 ? vt.travelerAether : voice.gender === 1 ? vt.travelerLumine : null,
      )}
      {const pathParts = $derived(splitVoicePath(voice.source_file))}
      {const takeHasAudio = $derived(
        hasAudio &&
          effectiveLang !== null &&
          getVoiceAudioRev(voiceAudio, voice.source_file, effectiveLang) !== null,
      )}
      {const takeStatus = $derived(
        takeHasAudio && voicePlayer !== undefined ? voicePlayer.getTakeStatus(takeKey) : "idle",
      )}
      {const isTakeActive = $derived(
        takeHasAudio && voicePlayer !== undefined && voicePlayer.isTakeActive(takeKey),
      )}
      {const dlStatus = $derived(
        takeHasAudio && effectiveLang !== null && voicePlayer !== undefined
          ? voicePlayer.getDownloadStatus(takeKey, effectiveLang)
          : "idle",
      )}
      {const playLabel = $derived(playLabelFor(takeStatus, takeHasAudio))}
      {const dlLabel = $derived(dlLabelFor(dlStatus))}
      <li
        class={cn(
          "flex flex-col gap-1.5",
          (isPopover || hasAudio) && [
            "border",
            isPopover ? "rounded-lg px-2 py-1.5" : "rounded-md px-2 py-1",
            isTakeActive
              ? "border-primary/45 bg-accent/25"
              : isPopover
                ? "border-border-subtle bg-surface-subtle/75"
                : "border-border-subtle/80 bg-surface-subtle/50",
          ],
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
                  onInteract?.();
                  if (takeHasAudio && effectiveLang !== null) {
                    voicePlayer?.togglePlay(
                      { lineKey, takeKey, sourceFile: voice.source_file },
                      effectiveLang,
                    );
                  }
                }}
                aria-label={playLabel}
                title={playLabel}
                class={cn(
                  "inline-flex shrink-0 items-center justify-center rounded-md border transition-colors disabled:cursor-not-allowed disabled:opacity-40",
                  isPopover ? "size-6" : "size-5",
                  !takeHasAudio
                    ? "border-border-subtle bg-card text-muted-foreground"
                    : takeStatus === "playing" || takeStatus === "loading"
                      ? "border-primary bg-primary text-primary-foreground"
                      : takeStatus === "error"
                        ? "border-destructive/50 bg-card text-destructive hover:bg-muted"
                        : "border-primary/35 bg-primary/10 text-primary hover:border-primary hover:bg-primary hover:text-primary-foreground",
                )}
              >
                {#if takeStatus === "loading"}
                  <LoaderCircle class="size-3 animate-spin" aria-hidden="true" />
                {:else if takeStatus === "playing"}
                  <Pause class="size-3" aria-hidden="true" />
                {:else if takeStatus === "error"}
                  <CircleAlert class="size-3" aria-hidden="true" />
                {:else}
                  <Play class="size-3" aria-hidden="true" />
                {/if}
              </button>
            {:else if !isPopover}
              {#if audioEnabled}
                <VolumeOff class="size-3 shrink-0 text-muted-foreground/45" aria-hidden="true" />
              {:else}
                <Volume2 class="size-3 shrink-0 text-muted-foreground/80" aria-hidden="true" />
              {/if}
            {/if}

            {#if hasTravelerLabels}
              {#if label !== null}
                <span
                  class={cn(
                    "inline-flex shrink-0 items-center justify-center rounded border px-1.5 py-px font-sans text-[10px] font-medium text-foreground",
                    isPopover ? "border-border bg-card" : "border-border-subtle bg-surface-subtle",
                    travelerMinW,
                  )}
                >
                  {label}
                </span>
              {:else}
                <span class={cn("inline-block shrink-0", travelerMinW)} aria-hidden="true"></span>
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
                disabled={dlStatus === "loading"}
                onclick={() => {
                  onInteract?.();
                  if (effectiveLang !== null) {
                    void voicePlayer?.download(takeKey, voice.source_file, effectiveLang);
                  }
                }}
                aria-label={dlLabel}
                title={dlLabel}
                class={cn(
                  "inline-flex shrink-0 items-center justify-center rounded-md border border-border-subtle bg-card transition-colors disabled:cursor-wait disabled:opacity-60",
                  isPopover ? "size-6" : "size-5",
                  dlStatus === "error"
                    ? "border-destructive/50 text-destructive hover:bg-muted"
                    : "text-muted-foreground hover:bg-muted hover:text-foreground",
                )}
              >
                {#if dlStatus === "loading"}
                  <LoaderCircle class="size-3 animate-spin" aria-hidden="true" />
                {:else if dlStatus === "error"}
                  <CircleAlert class="size-3" aria-hidden="true" />
                {:else}
                  <Download class="size-3" aria-hidden="true" />
                {/if}
              </button>
            {/if}

            <CopyButton
              copied={copiedId === copyId}
              onclick={() => {
                onInteract?.();
                onCopyPath(copyId, voice.source_file);
              }}
              label={vt.copyVoicePath}
              copiedLabel={vt.copiedVoicePath}
              size={isPopover ? "sm" : "xs"}
              variant={isPopover || hasAudio ? "subtle" : "ghost"}
              dataPopoverAction={isPopover && !hasAudio}
            />
          </div>
        </div>

        {#if isTakeActive && voicePlayer !== undefined}
          {#if takeStatus === "error"}
            <p role="status" class="text-[11px] text-destructive">{vt.playError}</p>
          {:else}
            <div class="flex items-center gap-2 pt-0.5">
              <input
                type="range"
                min="0"
                max={voicePlayer.duration > 0 ? voicePlayer.duration : 1}
                step="0.05"
                value={voicePlayer.currentTime}
                disabled={voicePlayer.duration <= 0}
                aria-label={vt.seekLabel}
                aria-valuetext={`${formatVoiceTime(voicePlayer.currentTime)} / ${formatVoiceDuration(voicePlayer.duration)}`}
                oninput={(e) => {
                  onInteract?.();
                  const nextTime = Number.parseFloat(e.currentTarget.value);
                  if (Number.isFinite(nextTime)) voicePlayer.seek(nextTime);
                }}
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

        {#if dlStatus === "error"}
          <p role="status" class="text-[11px] text-destructive">{vt.downloadError}</p>
        {/if}
      </li>
    {/each}
  </ul>
</div>
