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
  import { onDestroy, tick } from "svelte";

  import VoiceRefsList from "@/components/dialogue/VoiceRefsList.svelte";
  import type { VoiceConfigView } from "@/generated/types";
  import { getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import type { VoiceAudioController } from "@/lib/voice-audio.svelte.ts";
  import type { VoiceAudioMap } from "@/lib/voice-audio.ts";

  interface AnchorablePopoverElement extends HTMLElement {
    showPopover(options?: { source?: HTMLElement }): void;
    hidePopover(): void;
  }

  interface Props {
    copiedId: string | null;
    onCopyPath: (id: string, path: string) => void;
    voiceConfig?: VoiceConfigView | null;
    voiceAudio?: VoiceAudioMap;
    voicePlayer?: VoiceAudioController;
  }

  const PREVIEW_OPEN_DELAY_MS = 110;
  const PREVIEW_CLOSE_DELAY_MS = 180;

  let { copiedId, onCopyPath, voiceConfig = null, voiceAudio = {}, voicePlayer }: Props = $props();

  let popoverEl = $state<HTMLElement | null>(null);
  let target = $state<VoiceMenuTarget | null>(null);
  let activeTrigger = $state<HTMLElement | null>(null);
  let isPinned = $state(false);
  let isAnchored = $state(false);
  let popTop = $state(0);
  let popLeft = $state(0);
  let openTimer: ReturnType<typeof setTimeout> | null = null;
  let closeTimer: ReturnType<typeof setTimeout> | null = null;
  let dismissedTimer: ReturnType<typeof setTimeout> | null = null;
  let pendingTrigger: HTMLElement | null = null;
  let switching = false;
  let dismissedTrigger: HTMLElement | null = null;
  let dismissedWasPinned = false;
  let suppressPreviewTrigger: HTMLElement | null = null;

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));

  function shouldPreventHoverClose(): boolean {
    if (isPinned) {
      return true;
    }
    if (target === null || voicePlayer === undefined) {
      return false;
    }
    return voicePlayer.isLinePlayingOrLoading(target.lineKey);
  }

  function clearOpenTimer(): void {
    if (openTimer !== null) {
      clearTimeout(openTimer);
      openTimer = null;
    }
    pendingTrigger = null;
  }

  function clearCloseTimer(): void {
    if (closeTimer !== null) {
      clearTimeout(closeTimer);
      closeTimer = null;
    }
  }

  function clearDismissedTrigger(): void {
    if (dismissedTimer !== null) {
      clearTimeout(dismissedTimer);
      dismissedTimer = null;
    }
    dismissedTrigger = null;
    dismissedWasPinned = false;
  }

  function setTriggerExpanded(trigger: HTMLElement | null, expanded: boolean): void {
    if (trigger !== null && trigger.isConnected) {
      trigger.setAttribute("aria-expanded", expanded ? "true" : "false");
    }
  }

  onDestroy(() => {
    clearOpenTimer();
    clearCloseTimer();
    clearDismissedTrigger();
    setTriggerExpanded(activeTrigger, false);
  });

  function supportsCssAnchorSource(): boolean {
    return (
      typeof CSS !== "undefined" &&
      typeof CSS.supports === "function" &&
      CSS.supports("position-area: block-end") &&
      typeof ToggleEvent !== "undefined" &&
      "source" in ToggleEvent.prototype
    );
  }

  function positionFallback(triggerEl: HTMLElement, el: HTMLElement): void {
    if (typeof window === "undefined") {
      return;
    }
    const rect = triggerEl.getBoundingClientRect();
    const width = el.offsetWidth || 340;
    const height = el.offsetHeight || 96;
    const margin = 8;
    const maxLeft = Math.max(margin, window.innerWidth - width - margin);
    popLeft = Math.max(margin, Math.min(rect.right - width, maxLeft));
    const belowTop = rect.bottom + 6;
    if (belowTop + height + margin > window.innerHeight && rect.top - height - 6 >= margin) {
      popTop = Math.max(margin, rect.top - height - 6);
    } else {
      popTop = Math.max(
        margin,
        Math.min(belowTop, Math.max(margin, window.innerHeight - height - margin)),
      );
    }
  }

  function focusFirstAction(el: HTMLElement): void {
    const first =
      el.querySelector<HTMLElement>("[data-popover-action]") ??
      el.querySelector<HTMLElement>("button:not([disabled])");
    first?.focus({ preventScroll: true });
  }

  function close(restoreFocus = false): void {
    clearOpenTimer();
    clearCloseTimer();
    clearDismissedTrigger();
    const prevTrigger = activeTrigger;
    const el = popoverEl as AnchorablePopoverElement | null;
    activeTrigger = null;
    isPinned = false;
    setTriggerExpanded(prevTrigger, false);
    if (el !== null && el.matches(":popover-open")) {
      el.hidePopover();
    }
    if (restoreFocus && prevTrigger !== null && prevTrigger.isConnected) {
      suppressPreviewTrigger = prevTrigger;
      prevTrigger.focus({ preventScroll: true });
      suppressPreviewTrigger = null;
    }
  }

  function showForTrigger(
    triggerEl: HTMLElement,
    nextTarget: VoiceMenuTarget,
    shouldFocus: boolean,
    pinned: boolean,
  ): void {
    const el = popoverEl as AnchorablePopoverElement | null;
    if (el === null || !triggerEl.isConnected) {
      return;
    }
    clearDismissedTrigger();
    const wasOpen = el.matches(":popover-open");
    if (wasOpen) {
      switching = true;
      setTriggerExpanded(activeTrigger, false);
      el.hidePopover();
      switching = false;
    }
    target = nextTarget;
    activeTrigger = triggerEl;
    isPinned = pinned;
    const useAnchor = supportsCssAnchorSource();
    isAnchored = useAnchor;
    void tick().then(() => {
      if (activeTrigger !== triggerEl) {
        return;
      }
      if (popoverEl === null || !triggerEl.isConnected) {
        setTriggerExpanded(triggerEl, false);
        activeTrigger = null;
        isPinned = false;
        return;
      }
      const current = popoverEl as AnchorablePopoverElement;
      if (useAnchor) {
        try {
          current.showPopover({ source: triggerEl });
          setTriggerExpanded(triggerEl, true);
          if (shouldFocus) {
            focusFirstAction(current);
          }
          return;
        } catch {
          isAnchored = false;
        }
      }
      positionFallback(triggerEl, current);
      current.showPopover();
      positionFallback(triggerEl, current);
      setTriggerExpanded(triggerEl, true);
      if (shouldFocus) {
        focusFirstAction(current);
      }
    });
  }

  export function preview(triggerEl: HTMLElement, nextTarget: VoiceMenuTarget): void {
    const el = popoverEl as AnchorablePopoverElement | null;
    if (el === null || suppressPreviewTrigger === triggerEl) {
      return;
    }
    const isOpenOrOpening = el.matches(":popover-open") || activeTrigger !== null;
    if (isOpenOrOpening && activeTrigger !== triggerEl && shouldPreventHoverClose()) {
      return;
    }
    clearCloseTimer();
    if (isOpenOrOpening && activeTrigger === triggerEl) {
      return;
    }
    clearOpenTimer();
    if (isOpenOrOpening) {
      showForTrigger(triggerEl, nextTarget, false, false);
      return;
    }
    pendingTrigger = triggerEl;
    openTimer = setTimeout(() => {
      openTimer = null;
      if (pendingTrigger !== triggerEl) {
        return;
      }
      pendingTrigger = null;
      showForTrigger(triggerEl, nextTarget, false, false);
    }, PREVIEW_OPEN_DELAY_MS);
  }

  export function scheduleClose(
    triggerEl: HTMLElement,
    relatedTarget: EventTarget | null = null,
  ): void {
    if (pendingTrigger === triggerEl) {
      clearOpenTimer();
    }
    if (relatedTarget instanceof Node && popoverEl !== null && popoverEl.contains(relatedTarget)) {
      return;
    }
    if (activeTrigger !== triggerEl || shouldPreventHoverClose()) {
      return;
    }
    clearCloseTimer();
    closeTimer = setTimeout(() => {
      closeTimer = null;
      if (activeTrigger === triggerEl && !shouldPreventHoverClose()) {
        close(false);
      }
    }, PREVIEW_CLOSE_DELAY_MS);
  }

  export function open(
    triggerEl: HTMLElement,
    nextTarget: VoiceMenuTarget,
    isKeyboard = false,
  ): void {
    const el = popoverEl as AnchorablePopoverElement | null;
    if (el === null) {
      return;
    }
    clearOpenTimer();
    clearCloseTimer();
    const wasOpen = el.matches(":popover-open");
    if (wasOpen && activeTrigger === triggerEl) {
      if (!isPinned) {
        isPinned = true;
        if (isKeyboard) {
          focusFirstAction(el);
        }
        return;
      }
      if (isKeyboard && !el.contains(document.activeElement)) {
        focusFirstAction(el);
        return;
      }
      close(true);
      return;
    }
    if (!wasOpen && dismissedTrigger === triggerEl) {
      const wasPinnedBeforeDismiss = dismissedWasPinned;
      clearDismissedTrigger();
      if (wasPinnedBeforeDismiss) {
        return;
      }
      showForTrigger(triggerEl, nextTarget, isKeyboard, true);
      return;
    }
    clearDismissedTrigger();
    showForTrigger(triggerEl, nextTarget, true, true);
  }

  function pinPopover(): void {
    if (activeTrigger !== null) {
      clearCloseTimer();
      isPinned = true;
    }
  }

  function handlePopoverPointerEnter(event: PointerEvent): void {
    if (event.pointerType === "mouse") {
      clearCloseTimer();
    }
  }

  function handlePopoverPointerLeave(event: PointerEvent): void {
    if (event.pointerType !== "mouse") {
      return;
    }
    const currentTrigger = activeTrigger;
    if (currentTrigger === null || shouldPreventHoverClose()) {
      return;
    }
    clearCloseTimer();
    closeTimer = setTimeout(() => {
      closeTimer = null;
      if (activeTrigger === currentTrigger && !shouldPreventHoverClose()) {
        close(false);
      }
    }, PREVIEW_CLOSE_DELAY_MS);
  }

  function handleBeforeToggle(event: ToggleEvent): void {
    if (event.newState === "closed" && !switching) {
      clearCloseTimer();
      const wasPinned = isPinned;
      isPinned = false;
      if (activeTrigger !== null) {
        const closedTrigger = activeTrigger;
        setTriggerExpanded(closedTrigger, false);
        activeTrigger = null;
        clearDismissedTrigger();
        dismissedTrigger = closedTrigger;
        dismissedWasPinned = wasPinned;
        dismissedTimer = setTimeout(() => {
          dismissedTimer = null;
          dismissedTrigger = null;
          dismissedWasPinned = false;
        }, 0);
      }
    }
  }

  function handlePopoverFocusOut(event: FocusEvent): void {
    if (popoverEl === null || !popoverEl.matches(":popover-open") || shouldPreventHoverClose()) {
      return;
    }
    const related = event.relatedTarget;
    if (related === null) {
      return;
    }
    if (related instanceof Node && (popoverEl.contains(related) || related === activeTrigger)) {
      return;
    }
    close(false);
  }

  function handleFallbackViewportChange(): void {
    if (
      isAnchored ||
      activeTrigger === null ||
      popoverEl === null ||
      !popoverEl.matches(":popover-open")
    ) {
      return;
    }
    if (!activeTrigger.isConnected) {
      close(false);
      return;
    }
    const rect = activeTrigger.getBoundingClientRect();
    if (
      rect.bottom < 0 ||
      rect.top > window.innerHeight ||
      rect.right < 0 ||
      rect.left > window.innerWidth
    ) {
      close(false);
      return;
    }
    positionFallback(activeTrigger, popoverEl);
  }

  function handlePopoverKeydown(event: KeyboardEvent): void {
    if (event.key === "Escape") {
      event.preventDefault();
      close(true);
    }
  }
</script>

<svelte:window onscroll={handleFallbackViewportChange} onresize={handleFallbackViewportChange} />

<div
  bind:this={popoverEl}
  popover="auto"
  role="dialog"
  aria-label={t.dialogue.voice.popoverTitle}
  tabindex="-1"
  data-anchored={isAnchored ? "true" : "false"}
  onbeforetoggle={handleBeforeToggle}
  onfocusout={handlePopoverFocusOut}
  onkeydown={handlePopoverKeydown}
  onpointerdown={pinPopover}
  onpointerenter={handlePopoverPointerEnter}
  onpointerleave={handlePopoverPointerLeave}
  style:--pop-top={`${popTop}px`}
  style:--pop-left={`${popLeft}px`}
  class="voice-refs-popover w-max max-w-[min(36rem,calc(100vw-1rem))] rounded-xl border border-border bg-popover p-2 text-popover-foreground shadow-lg"
>
  {#if target !== null}
    <VoiceRefsList
      lineKey={target.lineKey}
      voices={target.voices}
      {voiceConfig}
      {voiceAudio}
      {voicePlayer}
      {copiedId}
      copyIdPrefix={`voice-pop:${target.lineKey}`}
      {onCopyPath}
      onInteract={pinPopover}
      variant="popover"
    />
  {/if}
</div>
