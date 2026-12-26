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

  const clamp = (v: number, lo: number, hi: number): number => Math.max(lo, Math.min(hi, v));

  let {
    model,
    visibleLines,
    scriptContainer,
    changesMode,
    targetLineIndex,
    stickyMobile = true,
    onScrubToLine,
  }: Props = $props();

  let lensTopFrac = $state(0);
  let lensHeightFrac = $state(0.2);
  let hoverFrac = $state<number | null>(null);
  let dragging = $state(false);
  let rafId: number | null = null;
  let lastScrubbedLine: MinimapLineEntry | null = null;

  const rt = $derived(i18n.t.dialogue.reader);
  const targetFrac = $derived(
    targetLineIndex !== null && visibleLines.length > 0
      ? (targetLineIndex + 0.5) / visibleLines.length
      : null,
  );
  const currentLineNow = $derived(
    clamp(Math.round(lensTopFrac * model.totalVisibleLines) + 1, 1, model.totalVisibleLines),
  );
  const hoverTooltipText = $derived.by(() => {
    if (hoverFrac === null || visibleLines.length === 0) return "";
    const idx = clamp(Math.floor(hoverFrac * visibleLines.length), 0, visibleLines.length - 1);
    const item = visibleLines[idx]!;
    const speaker =
      "line" in item
        ? (formatDialogueSpeaker(item.line)?.displayName ?? rt.narratorLabel)
        : (item.primaryCueLabel ?? rt.unvoicedLineLabel);
    const step = item.subquestLabel || (item.isUnattached ? rt.unattachedConversations : null);
    return step !== null
      ? i18n.fmt(rt.minimapTooltipWithStep, { index: idx + 1, speaker, step })
      : i18n.fmt(rt.minimapTooltip, { index: idx + 1, speaker });
  });

  function resolveStickyHeaderOffset(): number {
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

  function syncViewportLens(): void {
    rafId = null;
    if (typeof window === "undefined" || scriptContainer === null) return;
    const rect = scriptContainer.getBoundingClientRect();
    const totalHeight = Math.max(1, rect.height);
    const headerOffset = resolveStickyHeaderOffset();
    const heightFrac = clamp(
      Math.max(80, window.innerHeight - headerOffset) / totalHeight,
      0.04,
      1,
    );
    lensHeightFrac = heightFrac;
    lensTopFrac = clamp(
      Math.max(0, headerOffset - rect.top) / totalHeight,
      0,
      Math.max(0, 1 - heightFrac),
    );
  }

  const scheduleLensSync = (): void => {
    if (typeof window !== "undefined" && rafId === null) {
      rafId = window.requestAnimationFrame(syncViewportLens);
    }
  };

  const bindLensSync: Attachment = () => {
    void visibleLines.length;
    const targetEl = scriptContainer;
    scheduleLensSync();
    const observer =
      targetEl !== null && typeof ResizeObserver !== "undefined"
        ? new ResizeObserver(scheduleLensSync)
        : null;
    if (observer && targetEl) observer.observe(targetEl);
    return () => {
      observer?.disconnect();
      if (rafId !== null && typeof window !== "undefined") {
        window.cancelAnimationFrame(rafId);
        rafId = null;
      }
    };
  };

  function scrubAtFraction(frac: number, isDragging: boolean): void {
    const target = visibleLines[Math.floor(clamp(frac, 0, 0.9999) * visibleLines.length)];
    if (target !== undefined) {
      lastScrubbedLine = target;
      onScrubToLine(target, { dragging: isDragging });
    }
  }

  function fractionFromEvent(event: PointerEvent, el: HTMLElement, isVert: boolean): number {
    const rect = el.getBoundingClientRect();
    const pos = isVert ? event.clientY - rect.top : event.clientX - rect.left;
    return clamp(pos / Math.max(1, isVert ? rect.height : rect.width), 0, 1);
  }

  function handlePointerDown(
    event: PointerEvent & { currentTarget: HTMLElement },
    isVert: boolean,
  ): void {
    dragging = true;
    lastScrubbedLine = null;
    event.currentTarget.setPointerCapture(event.pointerId);
    const frac = fractionFromEvent(event, event.currentTarget, isVert);
    if (isVert) hoverFrac = frac;
    scrubAtFraction(frac, true);
  }

  function handlePointerMove(
    event: PointerEvent & { currentTarget: HTMLElement },
    isVert: boolean,
  ): void {
    if (!isVert && !dragging) return;
    const frac = fractionFromEvent(event, event.currentTarget, isVert);
    if (isVert) hoverFrac = frac;
    if (dragging) scrubAtFraction(frac, true);
  }

  function handlePointerUp(event: PointerEvent & { currentTarget: HTMLElement }): void {
    if (!dragging) return;
    dragging = false;
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId);
    }
    if (lastScrubbedLine !== null) {
      const finalTarget = lastScrubbedLine;
      lastScrubbedLine = null;
      onScrubToLine(finalTarget, { dragging: false });
    }
  }

  function handleKeydown(event: KeyboardEvent, isVert: boolean): void {
    const forward =
      event.key === "ArrowDown" ||
      event.key === "PageDown" ||
      (!isVert && event.key === "ArrowRight");
    const backward =
      event.key === "ArrowUp" || event.key === "PageUp" || (!isVert && event.key === "ArrowLeft");
    if (!forward && !backward) return;
    event.preventDefault();
    const currentIdx = Math.round(lensTopFrac * Math.max(0, model.totalVisibleLines - 1));
    const step = Math.max(1, Math.round(model.totalVisibleLines * 0.05));
    const idx = clamp(currentIdx + (forward ? step : -step), 0, model.totalVisibleLines - 1);
    const next = visibleLines[idx];
    if (next) onScrubToLine(next, { dragging: false });
  }
</script>

{#snippet minimapTrack(isVert: boolean)}
  <div
    role="slider"
    tabindex="0"
    aria-label={rt.minimapAriaLabel}
    aria-orientation={isVert ? "vertical" : "horizontal"}
    aria-valuemin={1}
    aria-valuemax={model.totalVisibleLines}
    aria-valuenow={currentLineNow}
    onpointerdown={(e) => handlePointerDown(e, isVert)}
    onpointermove={(e) => handlePointerMove(e, isVert)}
    onpointerup={handlePointerUp}
    onpointercancel={handlePointerUp}
    onpointerleave={isVert
      ? () => {
          if (!dragging) hoverFrac = null;
        }
      : undefined}
    onkeydown={(e) => handleKeydown(e, isVert)}
    class={cn(
      "relative flex cursor-pointer overflow-hidden rounded-full border border-border p-0.5 focus-visible:outline-offset-2",
      isVert
        ? cn("h-full bg-card/90 shadow-sm backdrop-blur-xs", changesMode ? "w-8" : "w-7")
        : "flex-col gap-0.5 bg-card",
    )}
  >
    {#if changesMode && (isVert || model.changeTicks.length > 0)}
      <div
        class={cn(
          "relative",
          isVert ? "h-full w-2 shrink-0 border-r border-border-subtle/70" : "h-1.5 w-full",
        )}
      >
        {#each model.changeTicks as tick (`${isVert ? "v" : "h"}-${tick.convKey}-${tick.nodeId}-${tick.visibleIndex}`)}
          <span
            style:--pos={`${tick.posFrac * 100}%`}
            class={cn(
              "absolute rounded-xs",
              isVert
                ? "top-[var(--pos)] right-px left-px min-h-[5px] -translate-y-1/2"
                : "top-0 bottom-0 left-[var(--pos)] min-w-[4px] -translate-x-1/2",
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
      {#each model.bands as band, bandIdx (`${isVert ? "v" : "h"}b-${bandIdx}`)}
        <span
          style:--b-start={`${band.startFrac * 100}%`}
          style:--b-size={`${Math.max(0.5, (band.endFrac - band.startFrac) * 100)}%`}
          style:--b-bg={band.color}
          style:--b-op={band.isMuted ? "0.18" : "0.78"}
          class={cn(
            "absolute bg-[var(--b-bg)] opacity-[var(--b-op)]",
            isVert
              ? "top-[var(--b-start)] right-0 left-0 h-[var(--b-size)]"
              : "top-0 bottom-0 left-[var(--b-start)] w-[var(--b-size)]",
          )}
          aria-hidden="true"
        ></span>
      {/each}

      {#each model.dividers as divider (`${isVert ? "v" : "h"}d-${divider.subquestId}`)}
        <span
          style:--pos={`${divider.posFrac * 100}%`}
          class={cn(
            "pointer-events-none absolute bg-background/80",
            isVert
              ? "top-[var(--pos)] right-0 left-0 h-px"
              : "top-0 bottom-0 left-[var(--pos)] w-px",
          )}
          aria-hidden="true"
        ></span>
      {/each}

      {#if model.unattachedStartFrac !== null}
        <span
          style:--a-start={`${model.unattachedStartFrac * 100}%`}
          class={cn(
            "minimap-appendix-overlay pointer-events-none absolute right-0 bottom-0",
            isVert ? "top-[var(--a-start)] left-0" : "top-0 left-[var(--a-start)]",
          )}
          aria-hidden="true"
        ></span>
        {#if model.unattachedStartFrac > 0}
          <span
            style:--pos={`${model.unattachedStartFrac * 100}%`}
            class={cn(
              "pointer-events-none absolute border-dashed border-foreground/75",
              isVert
                ? "top-[var(--pos)] right-0 left-0 border-t-2"
                : "top-0 bottom-0 left-[var(--pos)] border-l-2",
            )}
            aria-hidden="true"
          ></span>
        {/if}
      {/if}

      {#if targetFrac !== null}
        <span
          style:--pos={`${targetFrac * 100}%`}
          class={cn(
            "pointer-events-none absolute bg-primary shadow-xs",
            isVert
              ? "top-[var(--pos)] right-0 left-0 h-1 -translate-y-1/2"
              : "top-0 bottom-0 left-[var(--pos)] w-1 -translate-x-1/2",
          )}
          aria-hidden="true"
        ></span>
      {/if}

      <div
        style:--l-start={`${lensTopFrac * 100}%`}
        style:--l-size={`${lensHeightFrac * 100}%`}
        class={cn(
          "pointer-events-none absolute border border-foreground/70 bg-background/35",
          isVert
            ? "top-[var(--l-start)] right-0 left-0 h-[var(--l-size)] rounded-sm shadow-xs"
            : "top-0 bottom-0 left-[var(--l-start)] w-[var(--l-size)] rounded-xs",
        )}
        aria-hidden="true"
      ></div>
    </div>
  </div>
{/snippet}

<svelte:window onscroll={scheduleLensSync} onresize={scheduleLensSync} />

{#if model.totalVisibleLines > 0}
  <aside
    {@attach bindLensSync}
    aria-label={rt.minimapAriaLabel}
    class="fixed top-[calc(var(--sticky-header-offset)+1rem)] right-2.5 bottom-20 z-20 hidden select-none lg:flex lg:items-stretch"
  >
    {#if hoverFrac !== null && hoverTooltipText.length > 0}
      <div
        role="tooltip"
        style:--pos={`${clamp(hoverFrac * 100, 4, 92)}%`}
        class="pointer-events-none absolute top-[var(--pos)] right-full mr-2.5 max-w-60 -translate-y-1/2 truncate rounded-md border border-border bg-popover px-2.5 py-1 text-xs font-medium text-popover-foreground shadow-md"
      >
        {hoverTooltipText}
      </div>
    {/if}
    {@render minimapTrack(true)}
  </aside>

  <div
    aria-label={rt.minimapAriaLabel}
    class={cn(
      "select-none lg:hidden",
      stickyMobile
        ? "sticky top-0 z-20 -mx-4 border-b border-border bg-background/95 px-4 py-1.5 backdrop-blur-xs sm:-mx-6 sm:px-6 lg:top-[var(--sticky-header-offset)]"
        : "rounded-xl border border-border bg-background/95 px-2.5 py-1.5 shadow-xs backdrop-blur-xs",
    )}
  >
    {@render minimapTrack(false)}
  </div>
{/if}

<style>
  .minimap-appendix-overlay {
    background-color: color-mix(in oklch, var(--muted) 32%, transparent);
    background-image: repeating-linear-gradient(
      -45deg,
      color-mix(in oklch, var(--foreground) 16%, transparent) 0 2px,
      transparent 2px 5px
    );
  }
</style>
