<script lang="ts">
  import type { DialogueVoiceRefView, VoiceConfigView } from "@/generated/types";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import { cn } from "@/lib/utils.ts";
  import type { VoiceAudioController } from "@/lib/voice-audio.svelte.ts";
  import {
    getAvailableLanguagesForRefs,
    getVoiceLanguageLabel,
    getVoiceLanguageName,
    type VoiceAudioMap,
  } from "@/lib/voice-audio.ts";

  interface Props {
    lineKey: string;
    voices: readonly DialogueVoiceRefView[];
    voiceConfig: VoiceConfigView;
    voiceAudio: VoiceAudioMap;
    voicePlayer: VoiceAudioController;
    onInteract?: () => void;
  }

  let { lineKey, voices, voiceConfig, voiceAudio, voicePlayer, onInteract }: Props = $props();

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const availableLangSet = $derived(
    new Set(getAvailableLanguagesForRefs(voiceConfig, voiceAudio, voices)),
  );
  const effectiveLang = $derived(voicePlayer.resolveLineLang(lineKey, voices));
</script>

{#if voiceConfig.languages.length > 0 && availableLangSet.size > 0}
  <div
    role="group"
    aria-label={t.dialogue.voice.languageGroupLabel}
    class="inline-flex shrink-0 items-center gap-0.5 rounded-md border border-border bg-surface-subtle p-0.5"
  >
    {#each voiceConfig.languages as lang (lang)}
      {const isAvailable = $derived(availableLangSet.has(lang))}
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
        onclick={() => {
          onInteract?.();
          voicePlayer.selectLanguage(lang, lineKey);
        }}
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
{/if}
