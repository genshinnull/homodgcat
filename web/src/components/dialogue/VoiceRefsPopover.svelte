<script lang="ts" module>
  import type { DialogueVoiceRefView } from "@/generated/types";

  export interface VoiceMenuTarget {
    readonly lineKey: string;
    readonly voices: readonly DialogueVoiceRefView[];
  }

  export interface VoiceMenuController {
    readonly open: (trigger: HTMLElement, target: VoiceMenuTarget, isKeyboard?: boolean) => void;
    readonly preview: (trigger: HTMLElement, target: VoiceMenuTarget) => void;
    readonly scheduleClose: (trigger: HTMLElement, relatedTarget?: EventTarget | null) => void;
  }
</script>

<script lang="ts">
  import VoiceRefsList from "@/components/dialogue/VoiceRefsList.svelte";
  import { AnchoredPopover } from "@/components/shared";
  import type { VoiceConfigView } from "@/generated/types";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { VoiceAudioController } from "@/lib/voice-audio.svelte.ts";
  import type { VoiceAudioMap } from "@/lib/voice-audio.ts";

  interface Props {
    copiedId: string | null;
    onCopyPath: (id: string, path: string) => void;
    voiceConfig?: VoiceConfigView | null;
    voiceAudio?: VoiceAudioMap;
    voicePlayer?: VoiceAudioController;
  }

  let p: Props = $props();
  let popoverRef: AnchoredPopover<VoiceMenuTarget> | undefined;

  export const preview = (el: HTMLElement, t: VoiceMenuTarget): void => popoverRef?.preview(el, t);
  export const scheduleClose = (el: HTMLElement, rel: EventTarget | null = null): void =>
    popoverRef?.scheduleClose(el, rel);
  export const open = (el: HTMLElement, t: VoiceMenuTarget, kb = false): void =>
    popoverRef?.open(el, t, kb);
</script>

<AnchoredPopover
  bind:this={popoverRef}
  align="end"
  hoverBridge
  fallbackWidth={340}
  fallbackHeight={96}
  ariaLabel={i18n.t.dialogue.voice.popoverTitle}
  preventHoverClose={(t: VoiceMenuTarget | null) =>
    t !== null && (p.voicePlayer?.isLinePlayingOrLoading(t.lineKey) ?? false)}
  class="w-max max-w-[min(36rem,calc(100vw-1rem))] p-2"
>
  {#snippet children(target: VoiceMenuTarget, { pin })}
    <VoiceRefsList
      lineKey={target.lineKey}
      voices={target.voices}
      voiceConfig={p.voiceConfig ?? null}
      voiceAudio={p.voiceAudio ?? {}}
      voicePlayer={p.voicePlayer}
      copiedId={p.copiedId}
      copyIdPrefix={`voice-pop:${target.lineKey}`}
      onCopyPath={p.onCopyPath}
      onInteract={pin}
      variant="popover"
    />
  {/snippet}
</AnchoredPopover>
