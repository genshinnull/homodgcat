<script lang="ts" module>
  export interface PopoverControls {
    readonly close: (restoreFocus?: boolean) => void;
    readonly pin: () => void;
  }
</script>

<script lang="ts" generics="T">
  import { onDestroy, tick, type Snippet } from "svelte";

  import { cn } from "@/lib/utils.ts";

  interface AnchorablePopoverElement extends HTMLElement {
    showPopover(options?: { source?: HTMLElement }): void;
    hidePopover(): void;
  }

  interface Props {
    align?: "start" | "end";
    hoverBridge?: boolean;
    fallbackWidth?: number;
    fallbackHeight?: number;
    ariaLabel?: string | ((target: T) => string);
    preventHoverClose?: (target: T | null) => boolean;
    class?: string;
    children: Snippet<[target: T, controls: PopoverControls]>;
  }

  let p: Props = $props();
  let popoverEl = $state<AnchorablePopoverElement | null>(null);
  let target = $state<T | null>(null);
  let activeTrigger = $state<HTMLElement | null>(null);
  let isPinned = $state(false);
  let isAnchored = $state(false);
  let popTop = $state(0);
  let popLeft = $state(0);

  const timers: Record<"open" | "close" | "dismiss", ReturnType<typeof setTimeout> | null> = {
    open: null,
    close: null,
    dismiss: null,
  };
  let pendingTrigger: HTMLElement | null = null;
  let dismissedTrigger: HTMLElement | null = null;
  let dismissedWasPinned = false;
  let suppressPreviewTrigger: HTMLElement | null = null;
  let switching = false;

  const stopTimer = (k: keyof typeof timers): void => {
    if (timers[k] !== null) clearTimeout(timers[k]);
    timers[k] = null;
    if (k === "open") pendingTrigger = null;
    if (k === "dismiss") [dismissedTrigger, dismissedWasPinned] = [null, false];
  };
  const stopAllTimers = (): void => (stopTimer("open"), stopTimer("close"), stopTimer("dismiss"));
  const holdHover = (): boolean => isPinned || (p.preventHoverClose?.(target) ?? false);
  const setExpanded = (el: HTMLElement | null, val: boolean): void => {
    if (el?.isConnected) el.setAttribute("aria-expanded", String(val));
  };
  const focusFirst = (el: HTMLElement): void =>
    el
      .querySelector<HTMLElement>("[data-popover-action], a[href], button:not([disabled])")
      ?.focus({ preventScroll: true });

  onDestroy(() => (stopAllTimers(), setExpanded(activeTrigger, false)));

  function positionFallback(triggerEl: HTMLElement, el: HTMLElement): void {
    if (typeof window === "undefined") return;
    const r = triggerEl.getBoundingClientRect();
    const w = el.offsetWidth || (p.fallbackWidth ?? 256);
    const h = el.offsetHeight || (p.fallbackHeight ?? 168);
    const m = 8;
    const clamp = (v: number, hi: number) => Math.max(m, Math.min(v, Math.max(m, hi)));
    popLeft = clamp(p.align === "end" ? r.right - w : r.left, window.innerWidth - w - m);
    const below = r.bottom + 6;
    popTop =
      below + h + m > window.innerHeight && r.top - h - 6 >= m
        ? Math.max(m, r.top - h - 6)
        : clamp(below, window.innerHeight - h - m);
  }

  export function pin(): void {
    if (!activeTrigger) return;
    stopTimer("close");
    isPinned = true;
  }

  export function close(restoreFocus = false): void {
    stopAllTimers();
    const prev = activeTrigger;
    activeTrigger = null;
    isPinned = false;
    setExpanded(prev, false);
    if (popoverEl?.matches(":popover-open")) popoverEl.hidePopover();
    if (restoreFocus && prev?.isConnected) {
      suppressPreviewTrigger = prev;
      prev.focus({ preventScroll: true });
      suppressPreviewTrigger = null;
    }
  }

  function showForTrigger(
    triggerEl: HTMLElement,
    nextTarget: T,
    shouldFocus: boolean,
    pinned: boolean,
  ): void {
    if (!popoverEl || !triggerEl.isConnected) return;
    stopTimer("dismiss");
    if (popoverEl.matches(":popover-open")) {
      switching = true;
      setExpanded(activeTrigger, false);
      popoverEl.hidePopover();
      switching = false;
    }
    target = nextTarget;
    activeTrigger = triggerEl;
    isPinned = pinned;
    const useAnchor =
      typeof CSS !== "undefined" &&
      Boolean(CSS.supports?.("position-area: block-end")) &&
      typeof ToggleEvent !== "undefined" &&
      "source" in ToggleEvent.prototype;
    isAnchored = useAnchor;
    void tick().then(() => {
      if (activeTrigger !== triggerEl) return;
      if (!popoverEl || !triggerEl.isConnected) {
        setExpanded(triggerEl, false);
        activeTrigger = null;
        isPinned = false;
        return;
      }
      let anchoredOk = false;
      if (useAnchor) {
        try {
          popoverEl.showPopover({ source: triggerEl });
          anchoredOk = true;
        } catch {
          isAnchored = false;
        }
      }
      if (!anchoredOk) {
        positionFallback(triggerEl, popoverEl);
        popoverEl.showPopover();
        positionFallback(triggerEl, popoverEl);
      }
      setExpanded(triggerEl, true);
      if (shouldFocus) focusFirst(popoverEl);
    });
  }

  export function preview(triggerEl: HTMLElement, nextTarget: T): void {
    if (!popoverEl || suppressPreviewTrigger === triggerEl) return;
    const active = popoverEl.matches(":popover-open") || activeTrigger !== null;
    if (active && activeTrigger !== triggerEl && holdHover()) return;
    stopTimer("close");
    if (active && activeTrigger === triggerEl) return;
    stopTimer("open");
    if (active) return showForTrigger(triggerEl, nextTarget, false, false);
    pendingTrigger = triggerEl;
    timers.open = setTimeout(() => {
      timers.open = null;
      if (pendingTrigger === triggerEl) {
        pendingTrigger = null;
        showForTrigger(triggerEl, nextTarget, false, false);
      }
    }, 110);
  }

  export function scheduleClose(
    triggerEl: HTMLElement,
    relatedTarget: EventTarget | null = null,
  ): void {
    if (pendingTrigger === triggerEl) stopTimer("open");
    if (relatedTarget instanceof Node && popoverEl?.contains(relatedTarget)) return;
    if (activeTrigger !== triggerEl || holdHover()) return;
    stopTimer("close");
    timers.close = setTimeout(() => {
      timers.close = null;
      if (activeTrigger === triggerEl && !holdHover()) close(false);
    }, 180);
  }

  export function open(triggerEl: HTMLElement, nextTarget: T, isKeyboard = false): void {
    if (!popoverEl) return;
    stopTimer("open");
    stopTimer("close");
    const wasOpen = popoverEl.matches(":popover-open");
    if (wasOpen && activeTrigger === triggerEl) {
      if (!isPinned) {
        isPinned = true;
        if (isKeyboard) focusFirst(popoverEl);
      } else if (isKeyboard && !popoverEl.contains(document.activeElement)) {
        focusFirst(popoverEl);
      } else {
        close(true);
      }
      return;
    }
    if (!wasOpen && dismissedTrigger === triggerEl) {
      const wasPinnedBefore = dismissedWasPinned;
      stopTimer("dismiss");
      if (!wasPinnedBefore) showForTrigger(triggerEl, nextTarget, isKeyboard, true);
      return;
    }
    stopTimer("dismiss");
    showForTrigger(triggerEl, nextTarget, true, true);
  }

  function handleBeforeToggle(event: ToggleEvent): void {
    if (event.newState !== "closed" || switching) return;
    stopTimer("close");
    const wasPinned = isPinned;
    isPinned = false;
    if (!activeTrigger) return;
    const closed = activeTrigger;
    setExpanded(closed, false);
    activeTrigger = null;
    stopTimer("dismiss");
    dismissedTrigger = closed;
    dismissedWasPinned = wasPinned;
    timers.dismiss = setTimeout(() => stopTimer("dismiss"), 0);
  }

  function handleFocusOut(event: FocusEvent): void {
    if (!popoverEl?.matches(":popover-open") || (p.hoverBridge && holdHover())) return;
    const rel = event.relatedTarget;
    if (rel instanceof Node && (popoverEl.contains(rel) || rel === activeTrigger)) return;
    if (rel === null) {
      if (!p.hoverBridge) {
        queueMicrotask(() => {
          if (
            popoverEl?.matches(":popover-open") &&
            !popoverEl.contains(document.activeElement) &&
            document.activeElement !== activeTrigger
          ) {
            close(false);
          }
        });
      }
      return;
    }
    close(false);
  }

  function handleViewportChange(): void {
    if (isAnchored || !activeTrigger || !popoverEl?.matches(":popover-open")) return;
    const r = activeTrigger.isConnected ? activeTrigger.getBoundingClientRect() : null;
    if (
      !r ||
      r.bottom < 0 ||
      r.top > window.innerHeight ||
      r.right < 0 ||
      r.left > window.innerWidth
    ) {
      close(false);
    } else {
      positionFallback(activeTrigger, popoverEl);
    }
  }

  const controls: PopoverControls = { close, pin };
</script>

<svelte:window onscroll={handleViewportChange} onresize={handleViewportChange} />

<div
  bind:this={popoverEl}
  popover="auto"
  role="dialog"
  aria-label={typeof p.ariaLabel === "function"
    ? target !== null
      ? p.ariaLabel(target)
      : undefined
    : p.ariaLabel}
  tabindex="-1"
  data-anchored={isAnchored ? "true" : "false"}
  data-align={p.align === "end" ? "end" : undefined}
  data-hover-bridge={p.hoverBridge ? "true" : undefined}
  onbeforetoggle={handleBeforeToggle}
  onfocusout={handleFocusOut}
  onkeydown={(e) => e.key === "Escape" && (e.preventDefault(), close(true))}
  onpointerdown={p.hoverBridge ? pin : undefined}
  onpointerenter={p.hoverBridge
    ? (e) => e.pointerType === "mouse" && stopTimer("close")
    : undefined}
  onpointerleave={p.hoverBridge
    ? (e) => e.pointerType === "mouse" && activeTrigger && scheduleClose(activeTrigger)
    : undefined}
  style:--pop-top={`${popTop}px`}
  style:--pop-left={`${popLeft}px`}
  class={cn(
    "anchored-popover rounded-xl border border-border bg-popover text-popover-foreground shadow-lg outline-none",
    p.class,
  )}
>
  {#if target !== null}{@render p.children(target, controls)}{/if}
</div>
