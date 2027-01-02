<script lang="ts" module>
  export interface PopoverControls {
    readonly close: (restoreFocus?: boolean) => void;
    readonly pin: () => void;
  }
</script>

<script lang="ts" generics="T">
  import { onDestroy, tick, type Snippet } from "svelte";

  import * as Ic from "@/components/shared/icons.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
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
    title?: string | ((target: T) => string);
    showClose?: boolean;
    closeLabel?: string;
    headerClass?: string;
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
  let returnEl: HTMLElement | null = null;
  let switching = false;
  let showSeq = 0;

  const stop = (k: keyof typeof timers) => {
    if (timers[k] !== null) clearTimeout(timers[k]);
    timers[k] = null;
    if (k === "open") pending = null;
    if (k === "dismiss") [dismissed, dismissedPinned] = [null, false];
  };
  const stopAll = () => (stop("open"), stop("close"), stop("dismiss"));
  const setExp = (node: HTMLElement | null, v: boolean) =>
    node?.isConnected &&
    node.hasAttribute("aria-expanded") &&
    node.setAttribute("aria-expanded", String(v));
  const focusFirst = (node: HTMLElement) =>
    (
      node.querySelector<HTMLElement>("[data-popover-action]:not([disabled])") ??
      node.querySelector<HTMLElement>("a[href], button:not([disabled])")
    )?.focus({ preventScroll: true });

  onDestroy(() => (stopAll(), setExp(trigger, false)));

  function placeFallback(tr: HTMLElement, node: HTMLElement): void {
    if (typeof window === "undefined") return;
    const r = tr.getBoundingClientRect();
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const m = vw < 640 ? 12 : 8;
    const w = Math.min(node.offsetWidth || (p.fallbackWidth ?? 256), vw - m * 2);
    const h = node.offsetHeight || (p.fallbackHeight ?? 168);
    const clampVal = (v: number, hi: number) => Math.max(m, Math.min(v, Math.max(m, hi)));
    left =
      vw < 640 && w >= vw - 48
        ? Math.max(m, Math.round((vw - w) / 2))
        : clampVal(p.align === "end" ? r.right - w : r.left, vw - w - m);
    const below = r.bottom + 6;
    top =
      below + h + m > vh && r.top - h - 6 >= m
        ? Math.max(m, r.top - h - 6)
        : clampVal(below, vh - h - m);
  }

  export function pin(): void {
    if (!trigger) return;
    stop("close");
    pinned = true;
  }
  export function close(restoreFocus = false): void {
    stopAll();
    showSeq += 1;
    const prev = trigger;
    const prevReturn = returnEl;
    trigger = null;
    returnEl = null;
    pinned = false;
    setExp(prev, false);
    if (el?.matches(":popover-open")) el.hidePopover();
    if (restoreFocus && prev?.isConnected) {
      const focusTarget =
        prevReturn?.isConnected && prev.contains(prevReturn)
          ? prevReturn
          : prev.matches("button, a[href], input, select, textarea, [tabindex]")
            ? prev
            : (prev.querySelector<HTMLElement>("button:not([disabled]), a[href]") ?? prev);
      suppressPreview = prev;
      focusTarget.focus({ preventScroll: true });
      suppressPreview = null;
    }
  }

  function show(tr: HTMLElement, next: T, focusKb: boolean, isPin: boolean): void {
    if (!el || !tr.isConnected) return;
    stop("dismiss");
    const seq = ++showSeq;
    if (el.matches(":popover-open")) {
      switching = true;
      setExp(trigger, false);
      el.hidePopover();
      switching = false;
    }
    const activeEl = typeof document !== "undefined" ? document.activeElement : null;
    returnEl = activeEl instanceof HTMLElement && tr.contains(activeEl) ? activeEl : null;
    [target, trigger, pinned] = [next, tr, isPin];
    const useAnchor =
      typeof CSS !== "undefined" &&
      Boolean(CSS.supports?.("position-area: block-end")) &&
      typeof ToggleEvent !== "undefined" &&
      "source" in ToggleEvent.prototype;
    anchored = useAnchor;
    void tick().then(() => {
      if (seq !== showSeq || trigger !== tr) return;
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
      if (focusKb) focusFirst(el);
      else if (isPin) el.focus({ preventScroll: true });
    });
  }

  export function preview(tr: HTMLElement, next: T): void {
    if (!el || suppressPreview === tr) return;
    const active = el.matches(":popover-open") || trigger !== null;
    if (active && trigger !== tr && pinned) return;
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
    if ((rel instanceof Node && el?.contains(rel)) || trigger !== tr || pinned) return;
    stop("close");
    timers.close = setTimeout(() => {
      timers.close = null;
      if (trigger === tr && !pinned) close(false);
    }, 180);
  }

  export function pinOpen(tr: HTMLElement, next: T, kb = false): void {
    if (!el) return;
    stop("open");
    stop("close");
    stop("dismiss");
    if (el.matches(":popover-open") && trigger === tr) {
      const activeEl = typeof document !== "undefined" ? document.activeElement : null;
      if (activeEl instanceof HTMLElement && tr.contains(activeEl)) returnEl = activeEl;
      target = next;
      pinned = true;
      if (kb) focusFirst(el);
      return;
    }
    show(tr, next, kb, true);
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
    show(tr, next, kb, true);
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
    returnEl = null;
    stop("dismiss");
    [dismissed, dismissedPinned] = [closed, wasPin];
    timers.dismiss = setTimeout(() => stop("dismiss"), 0);
  }

  function onFocusOut(e: FocusEvent): void {
    if (!el?.matches(":popover-open")) return;
    const isInTrigger = (node: EventTarget | null) =>
      node instanceof Node && Boolean(trigger?.contains(node));
    const rel = e.relatedTarget;
    if (rel instanceof Node && (el.contains(rel) || isInTrigger(rel))) return;
    if (rel !== null) return close(false);
    if (!p.hoverBridge)
      queueMicrotask(() => {
        if (
          el?.matches(":popover-open") &&
          !el.contains(document.activeElement) &&
          !isInTrigger(document.activeElement)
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
  const headerTitle = $derived(
    typeof p.title === "function" ? (target !== null ? p.title(target) : undefined) : p.title,
  );
  const closeLbl = $derived(p.closeLabel ?? i18n.t.common.close);
</script>

<svelte:window onscroll={onViewport} onresize={onViewport} />
<div
  bind:this={el}
  popover="auto"
  role="dialog"
  aria-label={
    typeof p.ariaLabel === "function"
      ? target !== null
        ? p.ariaLabel(target)
        : undefined
      : p.ariaLabel
  }
  tabindex="-1"
  data-anchored={anchored ? "true" : "false"}
  data-align={p.align === "end" ? "end" : undefined}
  data-hover-bridge={p.hoverBridge ? "true" : undefined}
  data-pinned={pinned ? "true" : undefined}
  onbeforetoggle={onBeforeToggle}
  onfocusout={onFocusOut}
  onkeydown={(e) => e.key === "Escape" && (e.preventDefault(), close(true))}
  onpointerdown={p.hoverBridge ? pin : undefined}
  onpointerenter={p.hoverBridge ? (e) => e.pointerType === "mouse" && stop("close") : undefined}
  onpointerleave={
    p.hoverBridge
      ? (e) => e.pointerType === "mouse" && trigger && scheduleClose(trigger)
      : undefined
  }
  style:--pop-top={`${top}px`}
  style:--pop-left={`${left}px`}
  class={cn(
    "anchored-popover max-w-[calc(100dvw-1rem)] rounded-xl border border-border bg-popover text-popover-foreground shadow-lg outline-none",
    p.class,
  )}
>
  {#if target !== null}
    {#if p.showClose || headerTitle}
      <div
        class={cn(
          "mb-1.5 flex items-center justify-between gap-2 border-b border-border-subtle pb-1.5",
          p.headerClass,
        )}
      >
        {#if headerTitle}
          <span class="text-xs font-semibold text-foreground">
            {headerTitle}
          </span>
        {/if}
        {#if p.showClose}
          <button
            type="button"
            data-variant="ghost"
            onclick={() => close(true)}
            aria-label={closeLbl}
            title={closeLbl}
            class="ui-icon-btn ms-auto rounded-sm"
          >
            <Ic.X class="size-3.5" />
          </button>
        {/if}
      </div>
    {/if}
    {@render p.children(target, controls)}
  {/if}
</div>
