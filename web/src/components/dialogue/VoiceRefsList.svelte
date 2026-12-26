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

  let p: Props = $props();
  const vt = $derived(i18n.t.dialogue.voice);
  const voiceAudio = $derived(p.voiceAudio ?? {});
  const orderedVoices = $derived(orderVoiceRefs(p.voices));
  const hasTraveler = $derived(orderedVoices.some((v) => v.gender === 1 || v.gender === 2));
  const travelerMinW = $derived(i18n.lang === "zh-Hans" ? "min-w-9" : "min-w-13");
  const audioOn = $derived(p.voiceConfig != null);
  const langOptions = $derived(buildVoiceLangOptions(p.voiceConfig, voiceAudio, orderedVoices));
  const hasAudio = $derived(audioOn && p.voicePlayer !== undefined && langOptions.length > 0);
  const effectiveLang = $derived(
    hasAudio && p.voicePlayer ? p.voicePlayer.resolveLineLang(p.lineKey, orderedVoices) : null,
  );
  const isPop = $derived((p.variant ?? "popover") === "popover");

  function voiceRow(voice: DialogueVoiceRefView, idx: number) {
    const copyId = `${p.copyIdPrefix}:${idx}`;
    const takeKey = voiceTakeKey(p.lineKey, voice.source_file);
    const label =
      voice.gender === 2 ? vt.travelerAether : voice.gender === 1 ? vt.travelerLumine : null;
    const parts = splitVoicePath(voice.source_file);
    const takeOk =
      hasAudio &&
      effectiveLang !== null &&
      getVoiceAudioRev(voiceAudio, voice.source_file, effectiveLang) !== null;
    const status = takeOk && p.voicePlayer ? p.voicePlayer.getTakeStatus(takeKey) : "idle";
    const active = takeOk && Boolean(p.voicePlayer?.isTakeActive(takeKey));
    const dlStatus =
      takeOk && effectiveLang !== null && p.voicePlayer
        ? p.voicePlayer.getDownloadStatus(takeKey, effectiveLang)
        : "idle";
    const playLabel = !takeOk
      ? vt.audioUnavailable
      : status === "playing"
        ? vt.pauseAudio
        : status === "loading"
          ? vt.loadingAudio
          : status === "error"
            ? vt.playError
            : vt.playAudio;
    const dlLabel =
      dlStatus === "loading"
        ? vt.downloadingAudio
        : dlStatus === "error"
          ? vt.downloadError
          : vt.downloadAudio;
    const playCls = takeOk
      ? status === "playing" || status === "loading"
        ? "border-primary bg-primary text-primary-foreground hover:bg-primary"
        : status === "error"
          ? "border-destructive/50 text-destructive"
          : "border-primary/35 bg-primary/10 text-primary hover:border-primary hover:bg-primary hover:text-primary-foreground"
      : undefined;
    return {
      copyId,
      takeKey,
      label,
      parts,
      takeOk,
      status,
      active,
      dlStatus,
      playLabel,
      dlLabel,
      playCls,
    };
  }
</script>

<div class="flex flex-col gap-1.5">
  {#if hasAudio && !p.hideLanguageSwitcher && p.voicePlayer !== undefined}
    <div class="flex flex-wrap items-center justify-between gap-2">
      <SegmentedToggle
        options={langOptions}
        value={effectiveLang ?? ""}
        onSelect={(lang) => {
          p.onInteract?.();
          p.voicePlayer?.selectLanguage(lang, p.lineKey);
        }}
        ariaLabel={vt.languageGroupLabel}
        size="xs"
        allowReselect
      />
    </div>
  {:else if isPop && audioOn && !hasAudio}
    <p class="px-0.5 text-[11px] text-muted-foreground">{vt.lineAudioUnavailable}</p>
  {/if}

  <ul class="flex flex-col gap-1">
    {#each orderedVoices as voice, idx (`${p.lineKey}:${idx}:${voice.source_file}`)}
      {const r = $derived(voiceRow(voice, idx))}
      <li
        class={cn(
          "flex flex-col gap-1.5",
          (isPop || hasAudio) && [
            "border",
            isPop ? "rounded-lg px-2 py-1.5" : "rounded-md px-2 py-1",
            r.active
              ? "border-primary/45 bg-accent/25"
              : isPop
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
                data-popover-action={isPop && r.takeOk ? "" : undefined}
                data-size={isPop ? "sm" : "xs"}
                disabled={!r.takeOk}
                onclick={() => {
                  p.onInteract?.();
                  if (r.takeOk && effectiveLang !== null) {
                    p.voicePlayer?.togglePlay(
                      { lineKey: p.lineKey, takeKey: r.takeKey, sourceFile: voice.source_file },
                      effectiveLang,
                    );
                  }
                }}
                aria-label={r.playLabel}
                title={r.playLabel}
                class={cn("ui-icon-btn disabled:cursor-not-allowed", r.playCls)}
              >
                {#if r.status === "loading"}<LoaderCircle
                    class="size-3 animate-spin"
                    aria-hidden="true"
                  />{:else if r.status === "playing"}<Pause
                    class="size-3"
                    aria-hidden="true"
                  />{:else if r.status === "error"}<CircleAlert
                    class="size-3"
                    aria-hidden="true"
                  />{:else}<Play class="size-3" aria-hidden="true" />{/if}
              </button>
            {:else if !isPop}
              {#if audioOn}<VolumeOff
                  class="size-3 shrink-0 text-muted-foreground/45"
                  aria-hidden="true"
                />{:else}<Volume2
                  class="size-3 shrink-0 text-muted-foreground/80"
                  aria-hidden="true"
                />{/if}
            {/if}

            {#if hasTraveler}
              {#if r.label !== null}
                <span
                  class={cn(
                    "ui-chip shrink-0 justify-center font-sans text-[10px] font-medium text-foreground",
                    isPop && "border-border bg-card",
                    travelerMinW,
                  )}
                >
                  {r.label}
                </span>
              {:else}
                <span class={cn("inline-block shrink-0", travelerMinW)} aria-hidden="true"></span>
              {/if}
            {/if}

            <code lang="en" class="min-w-0 flex-1 font-mono text-[11px] break-all select-all">
              {#if r.parts.dir}<span class="text-muted-foreground">{r.parts.dir}</span>{/if}<span
                class="font-medium text-foreground"
              >
                {r.parts.filename}
              </span>
            </code>
          </div>

          <div class="flex shrink-0 items-center gap-1">
            {#if r.takeOk}
              <button
                type="button"
                data-size={isPop ? "sm" : "xs"}
                disabled={r.dlStatus === "loading"}
                onclick={() => {
                  p.onInteract?.();
                  if (effectiveLang !== null)
                    void p.voicePlayer?.download(r.takeKey, voice.source_file, effectiveLang);
                }}
                aria-label={r.dlLabel}
                title={r.dlLabel}
                class={cn(
                  "ui-icon-btn disabled:cursor-wait disabled:opacity-60",
                  r.dlStatus === "error" && "border-destructive/50 text-destructive",
                )}
              >
                {#if r.dlStatus === "loading"}<LoaderCircle
                    class="size-3 animate-spin"
                    aria-hidden="true"
                  />{:else if r.dlStatus === "error"}<CircleAlert
                    class="size-3"
                    aria-hidden="true"
                  />{:else}<Download class="size-3" aria-hidden="true" />{/if}
              </button>
            {/if}
            <CopyButton
              copied={p.copiedId === r.copyId}
              onclick={() => {
                p.onInteract?.();
                p.onCopyPath(r.copyId, voice.source_file);
              }}
              label={vt.copyVoicePath}
              copiedLabel={vt.copiedVoicePath}
              size={isPop ? "sm" : "xs"}
              variant={isPop || hasAudio ? "subtle" : "ghost"}
              dataPopoverAction={isPop && !hasAudio}
            />
          </div>
        </div>

        {#if r.active && p.voicePlayer !== undefined}
          {const vp = $derived(p.voicePlayer)}
          {#if r.status === "error"}
            <p role="status" class="text-[11px] text-destructive">{vt.playError}</p>
          {:else}
            <div class="flex items-center gap-2 pt-0.5">
              <input
                type="range"
                min="0"
                max={vp.duration > 0 ? vp.duration : 1}
                step="0.05"
                value={vp.currentTime}
                disabled={vp.duration <= 0}
                aria-label={vt.seekLabel}
                aria-valuetext={`${formatVoiceTime(vp.currentTime)} / ${formatVoiceDuration(vp.duration)}`}
                oninput={(e) => {
                  p.onInteract?.();
                  const next = Number.parseFloat(e.currentTarget.value);
                  if (Number.isFinite(next)) vp.seek(next);
                }}
                class="h-1.5 min-w-24 flex-1 cursor-pointer accent-primary disabled:cursor-not-allowed disabled:opacity-50"
              />
              <span class="ui-meta-xs shrink-0 text-[10px]">
                {formatVoiceTime(vp.currentTime)} / {formatVoiceDuration(vp.duration)}
              </span>
            </div>
          {/if}
        {/if}
        {#if r.dlStatus === "error"}<p role="status" class="text-[11px] text-destructive">
            {vt.downloadError}
          </p>{/if}
      </li>
    {/each}
  </ul>
</div>
