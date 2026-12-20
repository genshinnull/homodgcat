<script lang="ts" module>
  import type { DialogueVoiceRefView } from "@/generated/types";

  export interface VoiceMenuTarget {
    readonly lineKey: string;
    readonly dialogNodeId: number;
    readonly voices: readonly DialogueVoiceRefView[];
  }
</script>

<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import Copy from "@lucide/svelte/icons/copy";
  import Volume2 from "@lucide/svelte/icons/volume-2";
  import X from "@lucide/svelte/icons/x";
  import { onDestroy, tick } from "svelte";

  import { getMessages, getUiLang } from "@/lib/i18n.svelte.ts";

  interface AnchorablePopoverElement extends HTMLElement {
    showPopover(options?: { source?: HTMLElement }): void;
    hidePopover(): void;
  }

  interface Props {
    copiedId: string | null;
    onCopyPath: (id: string, path: string) => void;
  }

  let { copiedId, onCopyPath }: Props = $props();

  let popoverEl = $state<HTMLElement | null>(null);
  let target = $state<VoiceMenuTarget | null>(null);
  let activeTrigger = $state<HTMLElement | null>(null);
  let isAnchored = $state(false);
  let popTop = $state(0);
  let popLeft = $state(0);
  let lastClosedTrigger: HTMLElement | null = null;
  let lastClosedAt = 0;

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));

  function setTriggerExpanded(trigger: HTMLElement | null, expanded: boolean): void {
    if (trigger !== null && trigger.isConnected) {
      trigger.setAttribute("aria-expanded", expanded ? "true" : "false");
    }
  }

  onDestroy(() => {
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
    const height = el.offsetHeight || 156;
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
    const prevTrigger = activeTrigger;
    const el = popoverEl as AnchorablePopoverElement | null;
    activeTrigger = null;
    lastClosedTrigger = null;
    setTriggerExpanded(prevTrigger, false);
    if (el !== null && el.matches(":popover-open")) {
      el.hidePopover();
    }
    if (restoreFocus && prevTrigger !== null && prevTrigger.isConnected) {
      prevTrigger.focus({ preventScroll: true });
    }
  }

  export function open(triggerEl: HTMLElement, nextTarget: VoiceMenuTarget): void {
    const el = popoverEl as AnchorablePopoverElement | null;
    if (el === null) {
      return;
    }
    const wasOpen = el.matches(":popover-open");
    if (wasOpen && activeTrigger === triggerEl) {
      close(true);
      return;
    }
    if (
      !wasOpen &&
      lastClosedTrigger === triggerEl &&
      typeof performance !== "undefined" &&
      performance.now() - lastClosedAt < 250
    ) {
      lastClosedTrigger = null;
      return;
    }
    lastClosedTrigger = null;
    if (wasOpen) {
      setTriggerExpanded(activeTrigger, false);
      el.hidePopover();
    }
    target = nextTarget;
    activeTrigger = triggerEl;
    const useAnchor = supportsCssAnchorSource();
    isAnchored = useAnchor;
    void tick().then(() => {
      if (activeTrigger !== triggerEl || popoverEl === null) {
        return;
      }
      const current = popoverEl as AnchorablePopoverElement;
      if (useAnchor) {
        try {
          current.showPopover({ source: triggerEl });
          setTriggerExpanded(triggerEl, true);
          focusFirstAction(current);
          return;
        } catch {
          isAnchored = false;
        }
      }
      positionFallback(triggerEl, current);
      current.showPopover();
      positionFallback(triggerEl, current);
      setTriggerExpanded(triggerEl, true);
      focusFirstAction(current);
    });
  }

  function handleToggle(event: ToggleEvent): void {
    if (event.newState === "closed") {
      if (activeTrigger !== null) {
        setTriggerExpanded(activeTrigger, false);
        lastClosedTrigger = activeTrigger;
        lastClosedAt = typeof performance !== "undefined" ? performance.now() : 0;
        activeTrigger = null;
      }
    }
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
  ontoggle={handleToggle}
  onkeydown={handlePopoverKeydown}
  style:--pop-top={`${popTop}px`}
  style:--pop-left={`${popLeft}px`}
  class="voice-refs-popover w-96 max-w-[calc(100vw-1rem)] rounded-xl border border-border bg-popover p-2.5 text-popover-foreground shadow-lg"
>
  {#if target !== null}
    <div class="flex items-center justify-between gap-2 border-b border-border-subtle pb-2">
      <div class="flex min-w-0 items-center gap-1.5 text-xs font-semibold text-foreground">
        <Volume2 class="size-3.5 shrink-0 text-primary" aria-hidden="true" />
        <span class="truncate">{t.dialogue.voice.popoverTitle}</span>
        <code lang="en" class="shrink-0 font-mono text-[11px] font-normal text-muted-foreground">
          #{target.dialogNodeId}
        </code>
      </div>
      <button
        type="button"
        onclick={() => close(true)}
        aria-label={t.dialogue.voice.closeVoicePopover}
        title={t.dialogue.voice.closeVoicePopover}
        class="inline-flex size-6 shrink-0 items-center justify-center rounded-md text-muted-foreground hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
      >
        <X class="size-3.5" aria-hidden="true" />
      </button>
    </div>

    <ul class="mt-2 flex flex-col gap-1.5">
      {#each target.voices as voice, idx (`${target.lineKey}:${idx}:${voice.source_file}`)}
        {@const copyId = `voice-pop:${target.lineKey}:${idx}`}
        {@const label = travelerLabel(voice.gender)}
        <li
          class="flex items-start justify-between gap-2 rounded-lg border border-border-subtle bg-surface-subtle/75 px-2 py-1.5"
        >
          <div class="flex min-w-0 flex-1 flex-wrap items-center gap-1.5">
            {#if label !== null}
              <span
                title={t.dialogue.voice.travelerChoiceTooltip}
                class="inline-flex shrink-0 items-center rounded border border-border bg-card px-1.5 py-px text-[10px] font-medium text-foreground"
              >
                {label}
              </span>
            {/if}
            <code
              lang="en"
              class="min-w-0 flex-1 font-mono text-[11px] break-all text-foreground select-all"
            >
              {voice.source_file}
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
