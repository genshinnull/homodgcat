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

  let {
    align = "start",
    hoverBridge = false,
    fallbackWidth = 256,
    fallbackHeight = 168,
    ariaLabel,
    preventHoverClose,
    class: className,
    children,
  }: Props = $props();

  let popoverEl = $state<HTMLElement | null>(null);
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
    if (k === "dismiss") {
      dismissedTrigger = null;
      dismissedWasPinned = false;
    }
  };
  const holdHover = (): boolean => isPinned || (preventHoverClose?.(target) ?? false);
  const setExpanded = (el: HTMLElement | null, val: boolean): void => {
    if (el?.isConnected) el.setAttribute("aria-expanded", String(val));
  };
  const focusFirst = (el: HTMLElement): void =>
    (
      el.querySelector<HTMLElement>("[data-popover-action]") ??
      el.querySelector<HTMLElement>("a[href], button:not([disabled])")
    )?.focus({ preventScroll: true });

  onDestroy(() => {
    stopTimer("open");
    stopTimer("close");
    stopTimer("dismiss");
    setExpanded(activeTrigger, false);
  });

  function positionFallback(triggerEl: HTMLElement, el: HTMLElement): void {
    if (typeof window === "undefined") return;
    const r = triggerEl.getBoundingClientRect();
    const w = el.offsetWidth || fallbackWidth;
    const h = el.offsetHeight || fallbackHeight;
    const m = 8;
    popLeft = Math.max(
      m,
      Math.min(align === "end" ? r.right - w : r.left, Math.max(m, window.innerWidth - w - m)),
    );
    const below = r.bottom + 6;
    popTop =
      below + h + m > window.innerHeight && r.top - h - 6 >= m
        ? Math.max(m, r.top - h - 6)
        : Math.max(m, Math.min(below, Math.max(m, window.innerHeight - h - m)));
  }

  export function pin(): void {
    if (activeTrigger === null) return;
    stopTimer("close");
    isPinned = true;
  }

  export function close(restoreFocus = false): void {
    stopTimer("open");
    stopTimer("close");
    stopTimer("dismiss");
    const prev = activeTrigger;
    activeTrigger = null;
    isPinned = false;
    setExpanded(prev, false);
    const el = popoverEl as AnchorablePopoverElement | null;
    if (el?.matches(":popover-open")) el.hidePopover();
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
    const el = popoverEl as AnchorablePopoverElement | null;
    if (el === null || !triggerEl.isConnected) return;
    stopTimer("dismiss");
    if (el.matches(":popover-open")) {
      switching = true;
      setExpanded(activeTrigger, false);
      el.hidePopover();
      switching = false;
    }
    target = nextTarget;
    activeTrigger = triggerEl;
    isPinned = pinned;
    const useAnchor =
      typeof CSS !== "undefined" &&
      typeof CSS.supports === "function" &&
      CSS.supports("position-area: block-end") &&
      typeof ToggleEvent !== "undefined" &&
      "source" in ToggleEvent.prototype;
    isAnchored = useAnchor;
    void tick().then(() => {
      if (activeTrigger !== triggerEl) return;
      if (popoverEl === null || !triggerEl.isConnected) {
        setExpanded(triggerEl, false);
        activeTrigger = null;
        isPinned = false;
        return;
      }
      const cur = popoverEl as AnchorablePopoverElement;
      let anchoredOk = false;
      if (useAnchor) {
        try {
          cur.showPopover({ source: triggerEl });
          anchoredOk = true;
        } catch {
          isAnchored = false;
        }
      }
      if (!anchoredOk) {
        positionFallback(triggerEl, cur);
        cur.showPopover();
        positionFallback(triggerEl, cur);
      }
      setExpanded(triggerEl, true);
      if (shouldFocus) focusFirst(cur);
    });
  }

  export function preview(triggerEl: HTMLElement, nextTarget: T): void {
    const el = popoverEl as AnchorablePopoverElement | null;
    if (el === null || suppressPreviewTrigger === triggerEl) return;
    const active = el.matches(":popover-open") || activeTrigger !== null;
    if (active && activeTrigger !== triggerEl && holdHover()) return;
    stopTimer("close");
    if (active && activeTrigger === triggerEl) return;
    stopTimer("open");
    if (active) {
      showForTrigger(triggerEl, nextTarget, false, false);
      return;
    }
    pendingTrigger = triggerEl;
    timers.open = setTimeout(() => {
      timers.open = null;
      if (pendingTrigger !== triggerEl) return;
      pendingTrigger = null;
      showForTrigger(triggerEl, nextTarget, false, false);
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
    const el = popoverEl as AnchorablePopoverElement | null;
    if (el === null) return;
    stopTimer("open");
    stopTimer("close");
    const wasOpen = el.matches(":popover-open");
    if (wasOpen && activeTrigger === triggerEl) {
      if (!isPinned) {
        isPinned = true;
        if (isKeyboard) focusFirst(el);
      } else if (isKeyboard && !el.contains(document.activeElement)) {
        focusFirst(el);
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
    if (activeTrigger === null) return;
    const closed = activeTrigger;
    setExpanded(closed, false);
    activeTrigger = null;
    stopTimer("dismiss");
    dismissedTrigger = closed;
    dismissedWasPinned = wasPinned;
    timers.dismiss = setTimeout(() => stopTimer("dismiss"), 0);
  }

  function handleFocusOut(event: FocusEvent): void {
    if (!popoverEl?.matches(":popover-open") || (hoverBridge && holdHover())) return;
    const rel = event.relatedTarget;
    if (rel instanceof Node && (popoverEl.contains(rel) || rel === activeTrigger)) return;
    if (rel === null) {
      if (!hoverBridge) {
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
      return;
    }
    positionFallback(activeTrigger, popoverEl);
  }

  const controls: PopoverControls = { close, pin };
</script>

<svelte:window onscroll={handleViewportChange} onresize={handleViewportChange} />

<div
  bind:this={popoverEl}
  popover="auto"
  role="dialog"
  aria-label={typeof ariaLabel === "function"
    ? target !== null
      ? ariaLabel(target)
      : undefined
    : ariaLabel}
  tabindex="-1"
  data-anchored={isAnchored ? "true" : "false"}
  data-align={align === "end" ? "end" : undefined}
  data-hover-bridge={hoverBridge ? "true" : undefined}
  onbeforetoggle={handleBeforeToggle}
  onfocusout={handleFocusOut}
  onkeydown={(e) => {
    if (e.key === "Escape") {
      e.preventDefault();
      close(true);
    }
  }}
  onpointerdown={hoverBridge ? pin : undefined}
  onpointerenter={hoverBridge ? (e) => e.pointerType === "mouse" && stopTimer("close") : undefined}
  onpointerleave={hoverBridge
    ? (e) => {
        if (e.pointerType === "mouse" && activeTrigger) scheduleClose(activeTrigger);
      }
    : undefined}
  style:--pop-top={`${popTop}px`}
  style:--pop-left={`${popLeft}px`}
  class={cn(
    "anchored-popover rounded-xl border border-border bg-popover text-popover-foreground shadow-lg outline-none",
    className,
  )}
>
  {#if target !== null}
    {@render children(target, controls)}
  {/if}
</div>
