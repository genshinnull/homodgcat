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
  import Check from "@lucide/svelte/icons/check";
  import Copy from "@lucide/svelte/icons/copy";
  import Volume2 from "@lucide/svelte/icons/volume-2";
  import { onDestroy, tick } from "svelte";

  import { orderVoiceRefs, splitVoicePath } from "@/lib/dialogue-script.ts";
  import { getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  interface AnchorablePopoverElement extends HTMLElement {
    showPopover(options?: { source?: HTMLElement }): void;
    hidePopover(): void;
  }

  interface Props {
    copiedId: string | null;
    onCopyPath: (id: string, path: string) => void;
  }

  const PREVIEW_OPEN_DELAY_MS = 110;
  const PREVIEW_CLOSE_DELAY_MS = 180;

  let { copiedId, onCopyPath }: Props = $props();

  let popoverEl = $state<HTMLElement | null>(null);
  let target = $state<VoiceMenuTarget | null>(null);
  let activeTrigger = $state<HTMLElement | null>(null);
  let isAnchored = $state(false);
  let popTop = $state(0);
  let popLeft = $state(0);
  let openTimer: ReturnType<typeof setTimeout> | null = null;
  let closeTimer: ReturnType<typeof setTimeout> | null = null;
  let dismissedTimer: ReturnType<typeof setTimeout> | null = null;
  let pendingTrigger: HTMLElement | null = null;
  let switching = false;
  let dismissedTrigger: HTMLElement | null = null;
  let suppressPreviewTrigger: HTMLElement | null = null;

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const orderedVoices = $derived(orderVoiceRefs(target?.voices));
  const hasTravelerLabels = $derived(
    orderedVoices.some((voice) => voice.gender === 1 || voice.gender === 2),
  );
  const travelerBadgeMinWidth = $derived(uiLang === "zh-Hans" ? "min-w-9" : "min-w-13");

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

  function travelerLabel(gender: number | undefined): string | null {
    if (gender === 2) {
      return t.dialogue.voice.travelerAether;
    }
    if (gender === 1) {
      return t.dialogue.voice.travelerLumine;
    }
    return null;
  }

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
    const useAnchor = supportsCssAnchorSource();
    isAnchored = useAnchor;
    void tick().then(() => {
      if (activeTrigger !== triggerEl) {
        return;
      }
      if (popoverEl === null || !triggerEl.isConnected) {
        setTriggerExpanded(triggerEl, false);
        activeTrigger = null;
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
    clearCloseTimer();
    if (isOpenOrOpening && activeTrigger === triggerEl) {
      return;
    }
    clearOpenTimer();
    if (isOpenOrOpening) {
      showForTrigger(triggerEl, nextTarget, false);
      return;
    }
    pendingTrigger = triggerEl;
    openTimer = setTimeout(() => {
      openTimer = null;
      if (pendingTrigger !== triggerEl) {
        return;
      }
      pendingTrigger = null;
      showForTrigger(triggerEl, nextTarget, false);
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
    if (activeTrigger !== triggerEl) {
      return;
    }
    clearCloseTimer();
    closeTimer = setTimeout(() => {
      closeTimer = null;
      if (activeTrigger === triggerEl) {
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
      if (isKeyboard && !el.contains(document.activeElement)) {
        focusFirstAction(el);
        return;
      }
      close(true);
      return;
    }
    if (!wasOpen && dismissedTrigger === triggerEl) {
      clearDismissedTrigger();
      return;
    }
    clearDismissedTrigger();
    showForTrigger(triggerEl, nextTarget, true);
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
    if (currentTrigger === null) {
      return;
    }
    clearCloseTimer();
    closeTimer = setTimeout(() => {
      closeTimer = null;
      if (activeTrigger === currentTrigger) {
        close(false);
      }
    }, PREVIEW_CLOSE_DELAY_MS);
  }

  function handleBeforeToggle(event: ToggleEvent): void {
    if (event.newState === "closed" && !switching) {
      clearCloseTimer();
      if (activeTrigger !== null) {
        const closedTrigger = activeTrigger;
        setTriggerExpanded(closedTrigger, false);
        activeTrigger = null;
        clearDismissedTrigger();
        dismissedTrigger = closedTrigger;
        dismissedTimer = setTimeout(() => {
          dismissedTimer = null;
          dismissedTrigger = null;
        }, 0);
      }
    }
  }

  function handlePopoverFocusOut(event: FocusEvent): void {
    if (popoverEl === null || !popoverEl.matches(":popover-open")) {
      return;
    }
    const related = event.relatedTarget;
    if (related instanceof Node && (popoverEl.contains(related) || related === activeTrigger)) {
      return;
    }
    if (related === null) {
      queueMicrotask(() => {
        if (
          popoverEl !== null &&
          popoverEl.matches(":popover-open") &&
          !popoverEl.contains(document.activeElement) &&
          document.activeElement !== activeTrigger
        ) {
          close(false);
        }
      });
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
  onpointerenter={handlePopoverPointerEnter}
  onpointerleave={handlePopoverPointerLeave}
  style:--pop-top={`${popTop}px`}
  style:--pop-left={`${popLeft}px`}
  class="voice-refs-popover w-max max-w-[min(34rem,calc(100vw-1rem))] rounded-xl border border-border bg-popover p-2 text-popover-foreground shadow-lg"
>
  {#if target !== null}
    <ul class="flex flex-col gap-1">
      {#each orderedVoices as voice, idx (`${target.lineKey}:${idx}:${voice.source_file}`)}
        {const copyId = $derived(`voice-pop:${target.lineKey}:${idx}`)}
        {const label = $derived(travelerLabel(voice.gender))}
        {const pathParts = $derived(splitVoicePath(voice.source_file))}
        <li
          class="flex items-center justify-between gap-2 rounded-lg border border-border-subtle bg-surface-subtle/75 px-2 py-1"
        >
          <div class="flex min-w-0 flex-1 items-center gap-1.5">
            {#if !hasTravelerLabels}
              <Volume2 class="size-3 shrink-0 text-muted-foreground/80" aria-hidden="true" />
            {/if}
            {#if hasTravelerLabels}
              {#if label !== null}
                <span
                  class={cn(
                    "inline-flex shrink-0 items-center justify-center rounded border border-border bg-card px-1.5 py-px text-[10px] font-medium text-foreground",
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
          <button
            type="button"
            data-popover-action=""
            onclick={() => onCopyPath(copyId, voice.source_file)}
            aria-label={t.dialogue.voice.copyVoicePath}
            title={copiedId === copyId
              ? t.dialogue.voice.copiedVoicePath
              : t.dialogue.voice.copyVoicePath}
            class="inline-flex size-6 shrink-0 items-center justify-center rounded-md border border-border-subtle bg-card text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
          >
            {#if copiedId === copyId}
              <Check class="size-3 text-diff-add-foreground" aria-hidden="true" />
            {:else}
              <Copy class="size-3" aria-hidden="true" />
            {/if}
          </button>
        </li>
      {/each}
    </ul>
  {/if}
</div>
