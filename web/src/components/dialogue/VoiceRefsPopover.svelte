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

  let { copiedId, onCopyPath, voiceConfig = null, voiceAudio = {}, voicePlayer }: Props = $props();

  let popoverRef: AnchoredPopover<VoiceMenuTarget> | undefined;

  export function preview(triggerEl: HTMLElement, nextTarget: VoiceMenuTarget): void {
    popoverRef?.preview(triggerEl, nextTarget);
  }

  export function scheduleClose(
    triggerEl: HTMLElement,
    relatedTarget: EventTarget | null = null,
  ): void {
    popoverRef?.scheduleClose(triggerEl, relatedTarget);
  }

  export function open(
    triggerEl: HTMLElement,
    nextTarget: VoiceMenuTarget,
    isKeyboard = false,
  ): void {
    popoverRef?.open(triggerEl, nextTarget, isKeyboard);
  }
</script>

<AnchoredPopover
  bind:this={popoverRef}
  align="end"
  hoverBridge
  fallbackWidth={340}
  fallbackHeight={96}
  ariaLabel={i18n.t.dialogue.voice.popoverTitle}
  preventHoverClose={(target: VoiceMenuTarget | null) =>
    target !== null && (voicePlayer?.isLinePlayingOrLoading(target.lineKey) ?? false)}
  class="w-max max-w-[min(36rem,calc(100vw-1rem))] p-2"
>
  {#snippet children(target: VoiceMenuTarget, { pin })}
    <VoiceRefsList
      lineKey={target.lineKey}
      voices={target.voices}
      {voiceConfig}
      {voiceAudio}
      {voicePlayer}
      {copiedId}
      copyIdPrefix={`voice-pop:${target.lineKey}`}
      {onCopyPath}
      onInteract={pin}
      variant="popover"
    />
  {/snippet}
</AnchoredPopover>
