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
  let el = $state<AnchorablePopoverElement | null>(null);
  let target = $state<T | null>(null);
  let trigger = $state<HTMLElement | null>(null);
  let pinned = $state(false);
  let anchored = $state(false);
  let top = $state(0);
  let left = $state(0);

  const timers: Record<"open" | "close" | "dismiss", ReturnType<typeof setTimeout> | null> = {
    open: null,
    close: null,
    dismiss: null,
  };
  let pending: HTMLElement | null = null;
  let dismissed: HTMLElement | null = null;
  let dismissedPinned = false;
  let suppressPreview: HTMLElement | null = null;
  let switching = false;

  const stop = (k: keyof typeof timers) => {
    if (timers[k] !== null) clearTimeout(timers[k]);
    timers[k] = null;
    if (k === "open") pending = null;
    if (k === "dismiss") [dismissed, dismissedPinned] = [null, false];
  };
  const stopAll = () => (stop("open"), stop("close"), stop("dismiss"));
  const holdHover = () => pinned || (p.preventHoverClose?.(target) ?? false);
  const setExp = (node: HTMLElement | null, v: boolean) =>
    node?.isConnected && node.setAttribute("aria-expanded", String(v));
  const focusFirst = (node: HTMLElement) =>
    node
      .querySelector<HTMLElement>("[data-popover-action], a[href], button:not([disabled])")
      ?.focus({ preventScroll: true });

  onDestroy(() => (stopAll(), setExp(trigger, false)));

  function placeFallback(tr: HTMLElement, node: HTMLElement): void {
    if (typeof window === "undefined") return;
    const r = tr.getBoundingClientRect();
    const w = node.offsetWidth || (p.fallbackWidth ?? 256);
    const h = node.offsetHeight || (p.fallbackHeight ?? 168);
    const m = 8;
    const clamp = (v: number, hi: number) => Math.max(m, Math.min(v, Math.max(m, hi)));
    left = clamp(p.align === "end" ? r.right - w : r.left, window.innerWidth - w - m);
    const below = r.bottom + 6;
    top =
      below + h + m > window.innerHeight && r.top - h - 6 >= m
        ? Math.max(m, r.top - h - 6)
        : clamp(below, window.innerHeight - h - m);
  }

  export function pin(): void {
    if (!trigger) return;
    stop("close");
    pinned = true;
  }
  export function close(restoreFocus = false): void {
    stopAll();
    const prev = trigger;
    trigger = null;
    pinned = false;
    setExp(prev, false);
    if (el?.matches(":popover-open")) el.hidePopover();
    if (restoreFocus && prev?.isConnected) {
      suppressPreview = prev;
      prev.focus({ preventScroll: true });
      suppressPreview = null;
    }
  }

  function show(tr: HTMLElement, next: T, focus: boolean, isPin: boolean): void {
    if (!el || !tr.isConnected) return;
    stop("dismiss");
    if (el.matches(":popover-open")) {
      switching = true;
      setExp(trigger, false);
      el.hidePopover();
      switching = false;
    }
    [target, trigger, pinned] = [next, tr, isPin];
    const useAnchor =
      typeof CSS !== "undefined" &&
      Boolean(CSS.supports?.("position-area: block-end")) &&
      typeof ToggleEvent !== "undefined" &&
      "source" in ToggleEvent.prototype;
    anchored = useAnchor;
    void tick().then(() => {
      if (trigger !== tr) return;
      if (!el || !tr.isConnected) {
        setExp(tr, false);
        trigger = null;
        pinned = false;
        return;
      }
      let ok = false;
      if (useAnchor) {
        try {
          el.showPopover({ source: tr });
          ok = true;
        } catch {
          anchored = false;
        }
      }
      if (!ok) {
        placeFallback(tr, el);
        el.showPopover();
        placeFallback(tr, el);
      }
      setExp(tr, true);
      if (focus) focusFirst(el);
    });
  }

  export function preview(tr: HTMLElement, next: T): void {
    if (!el || suppressPreview === tr) return;
    const active = el.matches(":popover-open") || trigger !== null;
    if (active && trigger !== tr && holdHover()) return;
    stop("close");
    if (active && trigger === tr) return;
    stop("open");
    if (active) return show(tr, next, false, false);
    pending = tr;
    timers.open = setTimeout(() => {
      timers.open = null;
      if (pending === tr) {
        pending = null;
        show(tr, next, false, false);
      }
    }, 110);
  }

  export function scheduleClose(tr: HTMLElement, rel: EventTarget | null = null): void {
    if (pending === tr) stop("open");
    if ((rel instanceof Node && el?.contains(rel)) || trigger !== tr || holdHover()) return;
    stop("close");
    timers.close = setTimeout(() => {
      timers.close = null;
      if (trigger === tr && !holdHover()) close(false);
    }, 180);
  }

  export function open(tr: HTMLElement, next: T, kb = false): void {
    if (!el) return;
    stop("open");
    stop("close");
    const wasOpen = el.matches(":popover-open");
    if (wasOpen && trigger === tr) {
      if (!pinned) {
        pinned = true;
        if (kb) focusFirst(el);
      } else if (kb && !el.contains(document.activeElement)) focusFirst(el);
      else close(true);
      return;
    }
    if (!wasOpen && dismissed === tr) {
      const wasPin = dismissedPinned;
      stop("dismiss");
      if (!wasPin) show(tr, next, kb, true);
      return;
    }
    stop("dismiss");
    show(tr, next, true, true);
  }

  function onBeforeToggle(e: ToggleEvent): void {
    if (e.newState !== "closed" || switching) return;
    stop("close");
    const wasPin = pinned;
    pinned = false;
    if (!trigger) return;
    const closed = trigger;
    setExp(closed, false);
    trigger = null;
    stop("dismiss");
    [dismissed, dismissedPinned] = [closed, wasPin];
    timers.dismiss = setTimeout(() => stop("dismiss"), 0);
  }

  function onFocusOut(e: FocusEvent): void {
    if (!el?.matches(":popover-open") || (p.hoverBridge && holdHover())) return;
    const rel = e.relatedTarget;
    if (rel instanceof Node && (el.contains(rel) || rel === trigger)) return;
    if (rel !== null) return close(false);
    if (!p.hoverBridge)
      queueMicrotask(() => {
        if (
          el?.matches(":popover-open") &&
          !el.contains(document.activeElement) &&
          document.activeElement !== trigger
        )
          close(false);
      });
  }

  function onViewport(): void {
    if (anchored || !trigger || !el?.matches(":popover-open")) return;
    const r = trigger.isConnected ? trigger.getBoundingClientRect() : null;
    if (
      !r ||
      r.bottom < 0 ||
      r.top > window.innerHeight ||
      r.right < 0 ||
      r.left > window.innerWidth
    )
      close(false);
    else placeFallback(trigger, el);
  }

  const controls: PopoverControls = { close, pin };
</script>

<svelte:window onscroll={onViewport} onresize={onViewport} />
<div
  bind:this={el}
  popover="auto"
  role="dialog"
  aria-label={typeof p.ariaLabel === "function"
    ? target !== null
      ? p.ariaLabel(target)
      : undefined
    : p.ariaLabel}
  tabindex="-1"
  data-anchored={anchored ? "true" : "false"}
  data-align={p.align === "end" ? "end" : undefined}
  data-hover-bridge={p.hoverBridge ? "true" : undefined}
  onbeforetoggle={onBeforeToggle}
  onfocusout={onFocusOut}
  onkeydown={(e) => e.key === "Escape" && (e.preventDefault(), close(true))}
  onpointerdown={p.hoverBridge ? pin : undefined}
  onpointerenter={p.hoverBridge ? (e) => e.pointerType === "mouse" && stop("close") : undefined}
  onpointerleave={p.hoverBridge
    ? (e) => e.pointerType === "mouse" && trigger && scheduleClose(trigger)
    : undefined}
  style:--pop-top={`${top}px`}
  style:--pop-left={`${left}px`}
  class={cn(
    "anchored-popover rounded-xl border border-border bg-popover text-popover-foreground shadow-lg outline-none",
    p.class,
  )}
>
  {#if target !== null}{@render p.children(target, controls)}{/if}
</div>
