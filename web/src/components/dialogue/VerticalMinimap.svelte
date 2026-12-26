<script lang="ts">
  import type { Attachment } from "svelte/attachments";

  import type { MinimapLineEntry, MinimapModel } from "@/lib/dialogue-script.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import { formatDialogueSpeaker } from "@/lib/text-render.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    model: MinimapModel;
    visibleLines: readonly MinimapLineEntry[];
    scriptContainer: HTMLElement | null;
    changesMode: boolean;
    targetLineIndex: number | null;
    stickyMobile?: boolean;
    onScrubToLine: (line: MinimapLineEntry, options?: { readonly dragging: boolean }) => void;
  }

  const AX = {
    v: {
      tick: "top-[var(--pos)] right-px left-px min-h-[5px] -translate-y-1/2",
      span: "inset-x-0 top-[var(--s)] h-[var(--sz)]",
      div: "inset-x-0 top-[var(--pos)] h-px",
      app: "top-[var(--s)] left-0",
      sep: "inset-x-0 top-[var(--pos)] border-t-2",
      target: "inset-x-0 top-[var(--pos)] h-1 -translate-y-1/2",
    },
    h: {
      tick: "inset-y-0 left-[var(--pos)] min-w-[4px] -translate-x-1/2",
      span: "inset-y-0 left-[var(--s)] w-[var(--sz)]",
      div: "inset-y-0 left-[var(--pos)] w-px",
      app: "top-0 left-[var(--s)]",
      sep: "inset-y-0 left-[var(--pos)] border-l-2",
      target: "inset-y-0 left-[var(--pos)] w-1 -translate-x-1/2",
    },
  } as const;

  const clamp = (v: number, lo: number, hi: number): number => Math.max(lo, Math.min(hi, v));

  let p: Props = $props();
  let lensTopFrac = $state(0);
  let lensHeightFrac = $state(0.2);
  let hoverFrac = $state<number | null>(null);
  let dragging = $state(false);
  let rafId: number | null = null;
  let lastScrubbed: MinimapLineEntry | null = null;

  const rt = $derived(i18n.t.dialogue.reader);
  const targetFrac = $derived(
    p.targetLineIndex !== null && p.visibleLines.length > 0
      ? (p.targetLineIndex + 0.5) / p.visibleLines.length
      : null,
  );
  const currentLineNow = $derived(
    clamp(Math.round(lensTopFrac * p.model.totalVisibleLines) + 1, 1, p.model.totalVisibleLines),
  );
  const hoverTooltip = $derived.by(() => {
    if (hoverFrac === null || p.visibleLines.length === 0) return "";
    const idx = clamp(Math.floor(hoverFrac * p.visibleLines.length), 0, p.visibleLines.length - 1);
    const item = p.visibleLines[idx]!;
    const speaker =
      "line" in item
        ? (formatDialogueSpeaker(item.line)?.displayName ?? rt.narratorLabel)
        : (item.primaryCueLabel ?? rt.unvoicedLineLabel);
    const step = item.subquestLabel || (item.isUnattached ? rt.unattachedConversations : null);
    return step !== null
      ? i18n.fmt(rt.minimapTooltipWithStep, { index: idx + 1, speaker, step })
      : i18n.fmt(rt.minimapTooltip, { index: idx + 1, speaker });
  });

  function stickyOffset(): number {
    if (typeof window === "undefined" || window.innerWidth < 1024) return 0;
    if (typeof document !== "undefined") {
      const style = window.getComputedStyle(document.documentElement);
      const raw = style.getPropertyValue("--sticky-header-offset").trim();
      const val = Number.parseFloat(raw);
      if (!Number.isNaN(val)) {
        if (raw.endsWith("rem")) return val * (Number.parseFloat(style.fontSize) || 16);
        if (raw.endsWith("px")) return val;
      }
    }
    return 53;
  }

  function syncLens(): void {
    rafId = null;
    if (typeof window === "undefined" || !p.scriptContainer) return;
    const rect = p.scriptContainer.getBoundingClientRect();
    const totalH = Math.max(1, rect.height);
    const off = stickyOffset();
    lensHeightFrac = clamp(Math.max(80, window.innerHeight - off) / totalH, 0.04, 1);
    lensTopFrac = clamp(Math.max(0, off - rect.top) / totalH, 0, Math.max(0, 1 - lensHeightFrac));
  }

  const scheduleLens = (): void => {
    if (typeof window !== "undefined" && rafId === null)
      rafId = window.requestAnimationFrame(syncLens);
  };

  const bindLens: Attachment = () => {
    void p.visibleLines.length;
    const el = p.scriptContainer;
    scheduleLens();
    const obs =
      el && typeof ResizeObserver !== "undefined" ? new ResizeObserver(scheduleLens) : null;
    if (obs && el) obs.observe(el);
    return () => {
      obs?.disconnect();
      if (rafId !== null && typeof window !== "undefined") {
        window.cancelAnimationFrame(rafId);
        rafId = null;
      }
    };
  };

  function scrub(frac: number, isDrag: boolean): void {
    const target = p.visibleLines[Math.floor(clamp(frac, 0, 0.9999) * p.visibleLines.length)];
    if (!target) return;
    lastScrubbed = target;
    p.onScrubToLine(target, { dragging: isDrag });
  }

  const eventFrac = (e: PointerEvent, el: HTMLElement, isVert: boolean): number => {
    const r = el.getBoundingClientRect();
    return clamp(
      (isVert ? e.clientY - r.top : e.clientX - r.left) / Math.max(1, isVert ? r.height : r.width),
      0,
      1,
    );
  };

  function onPtrDown(e: PointerEvent & { currentTarget: HTMLElement }, isVert: boolean): void {
    dragging = true;
    lastScrubbed = null;
    e.currentTarget.setPointerCapture(e.pointerId);
    const f = eventFrac(e, e.currentTarget, isVert);
    if (isVert) hoverFrac = f;
    scrub(f, true);
  }

  function onPtrMove(e: PointerEvent & { currentTarget: HTMLElement }, isVert: boolean): void {
    if (!isVert && !dragging) return;
    const f = eventFrac(e, e.currentTarget, isVert);
    if (isVert) hoverFrac = f;
    if (dragging) scrub(f, true);
  }

  function onPtrUp(e: PointerEvent & { currentTarget: HTMLElement }): void {
    if (!dragging) return;
    dragging = false;
    if (e.currentTarget.hasPointerCapture(e.pointerId))
      e.currentTarget.releasePointerCapture(e.pointerId);
    if (lastScrubbed !== null) {
      const fin = lastScrubbed;
      lastScrubbed = null;
      p.onScrubToLine(fin, { dragging: false });
    }
  }

  function onKey(e: KeyboardEvent, isVert: boolean): void {
    const fwd =
      e.key === "ArrowDown" || e.key === "PageDown" || (!isVert && e.key === "ArrowRight");
    const bwd = e.key === "ArrowUp" || e.key === "PageUp" || (!isVert && e.key === "ArrowLeft");
    if (!fwd && !bwd) return;
    e.preventDefault();
    const cur = Math.round(lensTopFrac * Math.max(0, p.model.totalVisibleLines - 1));
    const step = Math.max(1, Math.round(p.model.totalVisibleLines * 0.05));
    const next =
      p.visibleLines[clamp(cur + (fwd ? step : -step), 0, p.model.totalVisibleLines - 1)];
    if (next) p.onScrubToLine(next, { dragging: false });
  }
</script>

{#snippet minimapTrack(isVert: boolean)}
  {const ax = $derived(isVert ? "v" : "h")}
  {const c = $derived(AX[ax])}
  <div
    role="slider"
    tabindex="0"
    aria-label={rt.minimapAriaLabel}
    aria-orientation={isVert ? "vertical" : "horizontal"}
    aria-valuemin={1}
    aria-valuemax={p.model.totalVisibleLines}
    aria-valuenow={currentLineNow}
    onpointerdown={(e) => onPtrDown(e, isVert)}
    onpointermove={(e) => onPtrMove(e, isVert)}
    onpointerup={onPtrUp}
    onpointercancel={onPtrUp}
    onpointerleave={isVert ? () => !dragging && (hoverFrac = null) : undefined}
    onkeydown={(e) => onKey(e, isVert)}
    class={cn(
      "relative flex cursor-pointer overflow-hidden rounded-full border border-border p-0.5 focus-visible:outline-offset-2",
      isVert
        ? cn("h-full bg-card/90 shadow-sm backdrop-blur-xs", p.changesMode ? "w-8" : "w-7")
        : "flex-col gap-0.5 bg-card",
    )}
  >
    {#if p.changesMode && (isVert || p.model.changeTicks.length > 0)}
      <div
        class={cn(
          "relative",
          isVert ? "h-full w-2 shrink-0 border-r border-border-subtle/70" : "h-1.5 w-full",
        )}
      >
        {#each p.model.changeTicks as tick (`${ax}-${tick.convKey}-${tick.nodeId}-${tick.visibleIndex}`)}
          <span
            style:--pos={`${tick.posFrac * 100}%`}
            class={cn(
              "absolute rounded-xs",
              c.tick,
              tick.kind === "modified" ? "bg-diff-mod-foreground" : "bg-diff-add-foreground",
            )}
            aria-hidden="true"
          ></span>
        {/each}
      </div>
    {/if}

    <div
      class={cn("relative overflow-hidden rounded-full", isVert ? "h-full flex-1" : "h-2.5 w-full")}
    >
      {#each p.model.bands as band, i (`${ax}b-${i}`)}
        <span
          style:--s={`${band.startFrac * 100}%`}
          style:--sz={`${Math.max(0.5, (band.endFrac - band.startFrac) * 100)}%`}
          style:--bg={band.color}
          style:--op={band.isMuted ? "0.18" : "0.78"}
          class={cn("absolute bg-[var(--bg)] opacity-[var(--op)]", c.span)}
          aria-hidden="true"
        ></span>
      {/each}
      {#each p.model.dividers as div (`${ax}d-${div.subquestId}`)}
        <span
          style:--pos={`${div.posFrac * 100}%`}
          class={cn("pointer-events-none absolute bg-background/80", c.div)}
          aria-hidden="true"
        ></span>
      {/each}
      {#if p.model.unattachedStartFrac !== null}
        <span
          style:--s={`${p.model.unattachedStartFrac * 100}%`}
          class={cn("mm-appendix pointer-events-none absolute right-0 bottom-0", c.app)}
          aria-hidden="true"
        ></span>
        {#if p.model.unattachedStartFrac > 0}
          <span
            style:--pos={`${p.model.unattachedStartFrac * 100}%`}
            class={cn("pointer-events-none absolute border-dashed border-foreground/75", c.sep)}
            aria-hidden="true"
          ></span>
        {/if}
      {/if}
      {#if targetFrac !== null}
        <span
          style:--pos={`${targetFrac * 100}%`}
          class={cn("pointer-events-none absolute bg-primary shadow-xs", c.target)}
          aria-hidden="true"
        ></span>
      {/if}
      <div
        style:--s={`${lensTopFrac * 100}%`}
        style:--sz={`${lensHeightFrac * 100}%`}
        class={cn(
          "pointer-events-none absolute border border-foreground/70 bg-background/35",
          c.span,
          isVert ? "rounded-sm shadow-xs" : "rounded-xs",
        )}
        aria-hidden="true"
      ></div>
    </div>
  </div>
{/snippet}

<svelte:window onscroll={scheduleLens} onresize={scheduleLens} />

{#if p.model.totalVisibleLines > 0}
  <aside
    {@attach bindLens}
    aria-label={rt.minimapAriaLabel}
    class="fixed top-[calc(var(--sticky-header-offset)+1rem)] right-2.5 bottom-20 z-20 hidden select-none lg:flex lg:items-stretch"
  >
    {#if hoverFrac !== null && hoverTooltip}
      <div
        role="tooltip"
        style:--pos={`${clamp(hoverFrac * 100, 4, 92)}%`}
        class="pointer-events-none absolute top-[var(--pos)] right-full mr-2.5 max-w-60 -translate-y-1/2 truncate rounded-md border border-border bg-popover px-2.5 py-1 text-xs font-medium text-popover-foreground shadow-md"
      >
        {hoverTooltip}
      </div>
    {/if}
    {@render minimapTrack(true)}
  </aside>

  <div
    aria-label={rt.minimapAriaLabel}
    class={cn(
      "select-none lg:hidden",
      (p.stickyMobile ?? true)
        ? "sticky top-0 z-20 -mx-4 border-b border-border bg-background/95 px-4 py-1.5 backdrop-blur-xs sm:-mx-6 sm:px-6 lg:top-[var(--sticky-header-offset)]"
        : "rounded-xl border border-border bg-background/95 px-2.5 py-1.5 shadow-xs backdrop-blur-xs",
    )}
  >
    {@render minimapTrack(false)}
  </div>
{/if}

<style>
  .mm-appendix {
    background-color: color-mix(in oklch, var(--muted) 32%, transparent);
    background-image: repeating-linear-gradient(
      -45deg,
      color-mix(in oklch, var(--foreground) 16%, transparent) 0 2px,
      transparent 2px 5px
    );
  }
</style>
