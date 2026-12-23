<script lang="ts">
  import type { Attachment } from "svelte/attachments";

  import type { MinimapLineEntry, MinimapModel } from "@/lib/dialogue-script.ts";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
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

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));

  const targetFrac = $derived(
    targetLineIndex !== null && visibleLines.length > 0
      ? (targetLineIndex + 0.5) / visibleLines.length
      : null,
  );

  const hoverLine = $derived.by(() => {
    if (hoverFrac === null || visibleLines.length === 0) {
      return null;
    }
    const idx = Math.max(
      0,
      Math.min(visibleLines.length - 1, Math.floor(hoverFrac * visibleLines.length)),
    );
    return { index: idx, item: visibleLines[idx]! };
  });

  const hoverTooltipText = $derived.by(() => {
    if (hoverLine === null) {
      return "";
    }
    const speaker =
      "line" in hoverLine.item
        ? (formatDialogueSpeaker(hoverLine.item.line)?.displayName ??
          t.dialogue.reader.narratorLabel)
        : (hoverLine.item.primaryCueLabel ?? t.dialogue.reader.unvoicedLineLabel);
    const stepLabel = hoverLine.item.subquestLabel
      ? hoverLine.item.subquestLabel
      : hoverLine.item.isUnattached
        ? t.dialogue.reader.unattachedConversations
        : null;
    if (stepLabel !== null) {
      return formatMessage(t.dialogue.reader.minimapTooltipWithStep, {
        index: hoverLine.index + 1,
        speaker,
        step: stepLabel,
      });
    }
    return formatMessage(t.dialogue.reader.minimapTooltip, {
      index: hoverLine.index + 1,
      speaker,
    });
  });

  const currentLineNow = $derived(
    Math.max(
      1,
      Math.min(model.totalVisibleLines, Math.round(lensTopFrac * model.totalVisibleLines) + 1),
    ),
  );

  function resolveStickyHeaderOffset(): number {
    if (typeof window === "undefined" || window.innerWidth < 1024) {
      return 0;
    }
    if (typeof document !== "undefined") {
      const rootStyle = window.getComputedStyle(document.documentElement);
      const raw = rootStyle.getPropertyValue("--sticky-header-offset").trim();
      if (raw.endsWith("rem")) {
        const rem = Number.parseFloat(raw);
        const rootPx = Number.parseFloat(rootStyle.fontSize) || 16;
        if (!Number.isNaN(rem)) {
          return rem * rootPx;
        }
      } else if (raw.endsWith("px")) {
        const px = Number.parseFloat(raw);
        if (!Number.isNaN(px)) {
          return px;
        }
      }
    }
    return 53;
  }

  function syncViewportLens(): void {
    rafId = null;
    if (typeof window === "undefined" || scriptContainer === null) {
      return;
    }
    const rect = scriptContainer.getBoundingClientRect();
    const totalHeight = Math.max(1, rect.height);
    const headerOffset = resolveStickyHeaderOffset();
    const viewportHeight = Math.max(80, window.innerHeight - headerOffset);
    const heightFrac = Math.max(0.04, Math.min(1, viewportHeight / totalHeight));
    const scrolledInto = Math.max(0, headerOffset - rect.top);
    const maxTopFrac = Math.max(0, 1 - heightFrac);
    const topFrac = Math.max(0, Math.min(maxTopFrac, scrolledInto / totalHeight));
    lensTopFrac = topFrac;
    lensHeightFrac = heightFrac;
  }

  function scheduleLensSync(): void {
    if (typeof window === "undefined" || rafId !== null) {
      return;
    }
    rafId = window.requestAnimationFrame(syncViewportLens);
  }

  const bindLensSync: Attachment = () => {
    void visibleLines.length;
    const targetEl = scriptContainer;
    scheduleLensSync();
    let observer: ResizeObserver | null = null;
    if (targetEl !== null && typeof ResizeObserver !== "undefined") {
      observer = new ResizeObserver(() => {
        scheduleLensSync();
      });
      observer.observe(targetEl);
    }
    return () => {
      if (observer !== null) {
        observer.disconnect();
        observer = null;
      }
      if (rafId !== null && typeof window !== "undefined") {
        window.cancelAnimationFrame(rafId);
        rafId = null;
      }
    };
  };

  function scrubAtFraction(frac: number, isDragging: boolean): void {
    if (visibleLines.length === 0) {
      return;
    }
    const clamped = Math.max(0, Math.min(0.9999, frac));
    const idx = Math.floor(clamped * visibleLines.length);
    const target = visibleLines[idx];
    if (target !== undefined) {
      lastScrubbedLine = target;
      onScrubToLine(target, { dragging: isDragging });
    }
  }

  function fractionFromVerticalEvent(event: PointerEvent, el: HTMLElement): number {
    const rect = el.getBoundingClientRect();
    return Math.max(0, Math.min(1, (event.clientY - rect.top) / Math.max(1, rect.height)));
  }

  function fractionFromHorizontalEvent(event: PointerEvent, el: HTMLElement): number {
    const rect = el.getBoundingClientRect();
    return Math.max(0, Math.min(1, (event.clientX - rect.left) / Math.max(1, rect.width)));
  }

  function handleVerticalPointerDown(event: PointerEvent & { currentTarget: HTMLElement }): void {
    dragging = true;
    lastScrubbedLine = null;
    event.currentTarget.setPointerCapture(event.pointerId);
    const frac = fractionFromVerticalEvent(event, event.currentTarget);
    hoverFrac = frac;
    scrubAtFraction(frac, true);
  }

  function handleVerticalPointerMove(event: PointerEvent & { currentTarget: HTMLElement }): void {
    const frac = fractionFromVerticalEvent(event, event.currentTarget);
    hoverFrac = frac;
    if (dragging) {
      scrubAtFraction(frac, true);
    }
  }

  function handleVerticalPointerUp(event: PointerEvent & { currentTarget: HTMLElement }): void {
    if (dragging) {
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
  }

  function handleHorizontalPointerDown(event: PointerEvent & { currentTarget: HTMLElement }): void {
    dragging = true;
    lastScrubbedLine = null;
    event.currentTarget.setPointerCapture(event.pointerId);
    scrubAtFraction(fractionFromHorizontalEvent(event, event.currentTarget), true);
  }

  function handleHorizontalPointerMove(event: PointerEvent & { currentTarget: HTMLElement }): void {
    if (dragging) {
      scrubAtFraction(fractionFromHorizontalEvent(event, event.currentTarget), true);
    }
  }
</script>

<svelte:window onscroll={scheduleLensSync} onresize={scheduleLensSync} />

{#if model.totalVisibleLines > 0}
  <aside
    {@attach bindLensSync}
    aria-label={t.dialogue.reader.minimapAriaLabel}
    class="fixed top-[calc(var(--sticky-header-offset)+1rem)] right-2.5 bottom-20 z-20 hidden select-none lg:flex lg:items-stretch"
  >
    {#if hoverFrac !== null && hoverTooltipText.length > 0}
      <div
        role="tooltip"
        style:--pos={`${Math.max(4, Math.min(92, hoverFrac * 100))}%`}
        class="pointer-events-none absolute top-[var(--pos)] right-full mr-2.5 max-w-60 -translate-y-1/2 truncate rounded-md border border-border bg-popover px-2.5 py-1 text-xs font-medium text-popover-foreground shadow-md"
      >
        {hoverTooltipText}
      </div>
    {/if}

    <div
      role="slider"
      tabindex="0"
      aria-label={t.dialogue.reader.minimapAriaLabel}
      aria-orientation="vertical"
      aria-valuemin={1}
      aria-valuemax={model.totalVisibleLines}
      aria-valuenow={currentLineNow}
      onpointerdown={handleVerticalPointerDown}
      onpointermove={handleVerticalPointerMove}
      onpointerup={handleVerticalPointerUp}
      onpointercancel={handleVerticalPointerUp}
      onpointerleave={() => {
        if (!dragging) {
          hoverFrac = null;
        }
      }}
      onkeydown={(event) => {
        const currentIdx = Math.round(lensTopFrac * Math.max(0, model.totalVisibleLines - 1));
        const step = Math.max(1, Math.round(model.totalVisibleLines * 0.05));
        if (event.key === "ArrowDown" || event.key === "PageDown") {
          event.preventDefault();
          const next = visibleLines[Math.min(model.totalVisibleLines - 1, currentIdx + step)];
          if (next) onScrubToLine(next, { dragging: false });
        } else if (event.key === "ArrowUp" || event.key === "PageUp") {
          event.preventDefault();
          const prev = visibleLines[Math.max(0, currentIdx - step)];
          if (prev) onScrubToLine(prev, { dragging: false });
        }
      }}
      class={cn(
        "relative flex h-full cursor-pointer overflow-hidden rounded-full border border-border bg-card/90 p-0.5 shadow-sm backdrop-blur-xs focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring",
        changesMode ? "w-8" : "w-7",
      )}
    >
      {#if changesMode}
        <div class="relative h-full w-2 shrink-0 border-r border-border-subtle/70">
          {#each model.changeTicks as tick (`ct-${tick.convKey}-${tick.nodeId}-${tick.visibleIndex}`)}
            <span
              style:--pos={`${tick.posFrac * 100}%`}
              class={cn(
                "absolute top-[var(--pos)] right-px left-px min-h-[5px] -translate-y-1/2 rounded-xs",
                tick.kind === "modified" ? "bg-diff-mod-foreground" : "bg-diff-add-foreground",
              )}
              aria-hidden="true"
            ></span>
          {/each}
        </div>
      {/if}

      <div class="relative h-full flex-1 overflow-hidden rounded-full">
        {#each model.bands as band, bandIdx (`b-${bandIdx}`)}
          <span
            style:--band-top={`${band.startFrac * 100}%`}
            style:--band-h={`${Math.max(0.5, (band.endFrac - band.startFrac) * 100)}%`}
            style:--band-bg={band.color}
            style:--band-op={band.isMuted ? "0.18" : "0.78"}
            class="absolute top-[var(--band-top)] right-0 left-0 h-[var(--band-h)] bg-[var(--band-bg)] opacity-[var(--band-op)]"
            aria-hidden="true"
          ></span>
        {/each}

        {#each model.dividers as divider (`d-${divider.subquestId}`)}
          <span
            style:--pos={`${divider.posFrac * 100}%`}
            class="pointer-events-none absolute top-[var(--pos)] right-0 left-0 h-px bg-background/80"
            aria-hidden="true"
          ></span>
        {/each}

        {#if model.unattachedStartFrac !== null}
          <span
            style:--appendix-top={`${model.unattachedStartFrac * 100}%`}
            class="minimap-appendix-overlay pointer-events-none absolute top-[var(--appendix-top)] right-0 bottom-0 left-0"
            aria-hidden="true"
          ></span>
        {/if}

        {#if model.unattachedStartFrac !== null && model.unattachedStartFrac > 0}
          <span
            style:--pos={`${model.unattachedStartFrac * 100}%`}
            class="pointer-events-none absolute top-[var(--pos)] right-0 left-0 border-t-2 border-dashed border-foreground/75"
            aria-hidden="true"
          ></span>
        {/if}

        {#if targetFrac !== null}
          <span
            style:--pos={`${targetFrac * 100}%`}
            class="pointer-events-none absolute top-[var(--pos)] right-0 left-0 h-1 -translate-y-1/2 bg-primary shadow-xs"
            aria-hidden="true"
          ></span>
        {/if}

        <div
          style:--lens-top={`${lensTopFrac * 100}%`}
          style:--lens-h={`${lensHeightFrac * 100}%`}
          class="pointer-events-none absolute top-[var(--lens-top)] right-0 left-0 h-[var(--lens-h)] rounded-sm border border-foreground/70 bg-background/35 shadow-xs"
          aria-hidden="true"
        ></div>
      </div>
    </div>
  </aside>

  <div
    aria-label={t.dialogue.reader.minimapAriaLabel}
    class={cn(
      "select-none lg:hidden",
      stickyMobile
        ? "sticky top-0 z-20 -mx-4 border-b border-border bg-background/95 px-4 py-1.5 backdrop-blur-xs sm:-mx-6 sm:px-6 lg:top-[var(--sticky-header-offset)]"
        : "rounded-xl border border-border bg-background/95 px-2.5 py-1.5 shadow-xs backdrop-blur-xs",
    )}
  >
    <div
      role="slider"
      tabindex="0"
      aria-label={t.dialogue.reader.minimapAriaLabel}
      aria-orientation="horizontal"
      aria-valuemin={1}
      aria-valuemax={model.totalVisibleLines}
      aria-valuenow={currentLineNow}
      onpointerdown={handleHorizontalPointerDown}
      onpointermove={handleHorizontalPointerMove}
      onpointerup={handleVerticalPointerUp}
      onpointercancel={handleVerticalPointerUp}
      onkeydown={(event) => {
        const currentIdx = Math.round(lensTopFrac * Math.max(0, model.totalVisibleLines - 1));
        const step = Math.max(1, Math.round(model.totalVisibleLines * 0.05));
        if (event.key === "ArrowRight" || event.key === "ArrowDown" || event.key === "PageDown") {
          event.preventDefault();
          const next = visibleLines[Math.min(model.totalVisibleLines - 1, currentIdx + step)];
          if (next) onScrubToLine(next, { dragging: false });
        } else if (event.key === "ArrowLeft" || event.key === "ArrowUp" || event.key === "PageUp") {
          event.preventDefault();
          const prev = visibleLines[Math.max(0, currentIdx - step)];
          if (prev) onScrubToLine(prev, { dragging: false });
        }
      }}
      class="relative flex cursor-pointer flex-col gap-0.5 overflow-hidden rounded-full border border-border bg-card p-0.5 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
    >
      {#if changesMode && model.changeTicks.length > 0}
        <div class="relative h-1.5 w-full">
          {#each model.changeTicks as tick (`mct-${tick.convKey}-${tick.nodeId}-${tick.visibleIndex}`)}
            <span
              style:--pos={`${tick.posFrac * 100}%`}
              class={cn(
                "absolute top-0 bottom-0 left-[var(--pos)] min-w-[4px] -translate-x-1/2 rounded-xs",
                tick.kind === "modified" ? "bg-diff-mod-foreground" : "bg-diff-add-foreground",
              )}
              aria-hidden="true"
            ></span>
          {/each}
        </div>
      {/if}
      <div class="relative h-2.5 w-full overflow-hidden rounded-full">
        {#each model.bands as band, bandIdx (`mb-${bandIdx}`)}
          <span
            style:--band-left={`${band.startFrac * 100}%`}
            style:--band-w={`${Math.max(0.5, (band.endFrac - band.startFrac) * 100)}%`}
            style:--band-bg={band.color}
            style:--band-op={band.isMuted ? "0.18" : "0.78"}
            class="absolute top-0 bottom-0 left-[var(--band-left)] w-[var(--band-w)] bg-[var(--band-bg)] opacity-[var(--band-op)]"
            aria-hidden="true"
          ></span>
        {/each}
        {#each model.dividers as divider (`md-${divider.subquestId}`)}
          <span
            style:--pos={`${divider.posFrac * 100}%`}
            class="pointer-events-none absolute top-0 bottom-0 left-[var(--pos)] w-px bg-background/80"
            aria-hidden="true"
          ></span>
        {/each}
        {#if model.unattachedStartFrac !== null}
          <span
            style:--appendix-left={`${model.unattachedStartFrac * 100}%`}
            class="minimap-appendix-overlay pointer-events-none absolute top-0 right-0 bottom-0 left-[var(--appendix-left)]"
            aria-hidden="true"
          ></span>
        {/if}
        {#if model.unattachedStartFrac !== null && model.unattachedStartFrac > 0}
          <span
            style:--pos={`${model.unattachedStartFrac * 100}%`}
            class="pointer-events-none absolute top-0 bottom-0 left-[var(--pos)] border-l-2 border-dashed border-foreground/75"
            aria-hidden="true"
          ></span>
        {/if}
        {#if targetFrac !== null}
          <span
            style:--pos={`${targetFrac * 100}%`}
            class="pointer-events-none absolute top-0 bottom-0 left-[var(--pos)] w-1 -translate-x-1/2 bg-primary shadow-xs"
            aria-hidden="true"
          ></span>
        {/if}
        <div
          style:--lens-left={`${lensTopFrac * 100}%`}
          style:--lens-w={`${lensHeightFrac * 100}%`}
          class="pointer-events-none absolute top-0 bottom-0 left-[var(--lens-left)] w-[var(--lens-w)] rounded-xs border border-foreground/70 bg-background/35"
          aria-hidden="true"
        ></div>
      </div>
    </div>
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
