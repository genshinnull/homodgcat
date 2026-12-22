<script lang="ts" module>
  import { AppLink } from "@/components/shared";
  import type { Channel, Locale } from "@/lib/search-url.ts";

  export interface SpeakerMenuTarget {
    readonly channel: Channel;
    readonly speakerName: string | null;
    readonly spotlightSpeakerName?: string | null;
    readonly overrideSpeakerName: string | null;
    readonly titleSpeakerName: string | null;
    readonly displayName: string;
    readonly locale: Locale;
    readonly secondaryLocale: Locale | null;
    readonly convKey?: string;
    readonly nodeId?: number;
  }
</script>

<script lang="ts">
  import Funnel from "@lucide/svelte/icons/funnel";
  import Search from "@lucide/svelte/icons/search";
  import X from "@lucide/svelte/icons/x";
  import { onDestroy, tick } from "svelte";

  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import { buildTextSearchUrl, createDefaultSearchState } from "@/lib/search-url.ts";

  interface AnchorablePopoverElement extends HTMLElement {
    showPopover(options?: { source?: HTMLElement }): void;
    hidePopover(): void;
  }

  interface Props {
    isBounded?: boolean;
    selectedSpeakers?: ReadonlySet<string>;
    onToggleSpotlight?: (speakerName: string, target: SpeakerMenuTarget) => void;
  }

  let {
    isBounded = false,
    selectedSpeakers = new Set<string>(),
    onToggleSpotlight,
  }: Props = $props();

  let popoverEl = $state<HTMLElement | null>(null);
  let target = $state<SpeakerMenuTarget | null>(null);
  let activeTrigger = $state<HTMLElement | null>(null);
  let isAnchored = $state(false);
  let popTop = $state(0);
  let popLeft = $state(0);
  let switching = false;
  let dismissedTrigger: HTMLElement | null = null;
  let dismissedTimer: ReturnType<typeof setTimeout> | null = null;

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));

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
    clearDismissedTrigger();
    setTriggerExpanded(activeTrigger, false);
  });

  const targetLang = $derived(target?.locale === "CHS" ? "zh-Hans" : "en");
  const primarySearchName = $derived(
    target === null
      ? null
      : (target.speakerName ??
          target.overrideSpeakerName ??
          target.titleSpeakerName ??
          target.displayName),
  );
  const spotlightName = $derived(
    target === null
      ? null
      : target.spotlightSpeakerName !== undefined
        ? target.spotlightSpeakerName
        : target.speakerName,
  );
  const canSpotlight = $derived(
    isBounded && onToggleSpotlight !== undefined && spotlightName !== null,
  );
  const isSpotlighted = $derived(spotlightName !== null && selectedSpeakers.has(spotlightName));

  function buildSpeakerUrl(speakerName: string): string {
    if (target === null) {
      return "/text";
    }
    return buildTextSearchUrl(
      createDefaultSearchState({
        channel: target.channel,
        locale: target.locale,
        secondary_locale: target.secondaryLocale,
        speaker_name: speakerName,
      }),
    );
  }

  const allTextHref = $derived(
    primarySearchName !== null ? buildSpeakerUrl(primarySearchName) : "/text",
  );
  const extraOverrideName = $derived(
    target?.overrideSpeakerName && target.overrideSpeakerName !== primarySearchName
      ? target.overrideSpeakerName
      : null,
  );
  const extraTitleName = $derived(
    target?.titleSpeakerName &&
      target.titleSpeakerName !== primarySearchName &&
      target.titleSpeakerName !== target.overrideSpeakerName
      ? target.titleSpeakerName
      : null,
  );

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
    const width = el.offsetWidth || 256;
    const height = el.offsetHeight || 168;
    const margin = 8;
    const maxLeft = Math.max(margin, window.innerWidth - width - margin);
    popLeft = Math.max(margin, Math.min(rect.left, maxLeft));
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
      el.querySelector<HTMLElement>("a[href], button:not([disabled])");
    first?.focus({ preventScroll: true });
  }

  function close(restoreFocus = false): void {
    clearDismissedTrigger();
    const prevTrigger = activeTrigger;
    const el = popoverEl as AnchorablePopoverElement | null;
    activeTrigger = null;
    setTriggerExpanded(prevTrigger, false);
    if (el !== null && el.matches(":popover-open")) {
      el.hidePopover();
    }
    if (restoreFocus && prevTrigger !== null && prevTrigger.isConnected) {
      prevTrigger.focus({ preventScroll: true });
    }
  }

  export function open(triggerEl: HTMLElement, nextTarget: SpeakerMenuTarget): void {
    const el = popoverEl as AnchorablePopoverElement | null;
    if (el === null) {
      return;
    }
    const wasOpen = el.matches(":popover-open");
    if (wasOpen && activeTrigger === triggerEl) {
      close(true);
      return;
    }
    if (!wasOpen && dismissedTrigger === triggerEl) {
      clearDismissedTrigger();
      return;
    }
    clearDismissedTrigger();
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

  function handleBeforeToggle(event: ToggleEvent): void {
    if (event.newState === "closed" && !switching) {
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
  aria-label={target !== null
    ? formatMessage(t.dialogue.reader.speakerMenu.ariaLabel, { name: target.displayName })
    : undefined}
  tabindex="-1"
  data-anchored={isAnchored ? "true" : "false"}
  onbeforetoggle={handleBeforeToggle}
  onfocusout={handlePopoverFocusOut}
  onkeydown={handlePopoverKeydown}
  style:--pop-top={`${popTop}px`}
  style:--pop-left={`${popLeft}px`}
  class="speaker-action-popover w-64 max-w-[calc(100vw-1rem)] rounded-xl border border-border bg-popover p-1.5 text-popover-foreground shadow-lg"
>
  {#if target !== null}
    <div class="flex items-start justify-between gap-2 border-b border-border-subtle px-2 py-1.5">
      <div class="flex min-w-0 flex-col">
        <span lang={targetLang} class="truncate text-xs font-semibold text-foreground">
          {target.displayName}
        </span>
        {#if target.speakerName && target.speakerName !== target.displayName}
          <span lang={targetLang} class="truncate text-[11px] text-muted-foreground">
            {target.speakerName}
          </span>
        {/if}
        {#if target.titleSpeakerName && target.titleSpeakerName !== target.displayName}
          <span lang={targetLang} class="truncate text-[11px] text-muted-foreground">
            {target.titleSpeakerName}
          </span>
        {/if}
      </div>
      <button
        type="button"
        onclick={() => close(true)}
        aria-label={t.dialogue.reader.speakerMenu.close}
        title={t.dialogue.reader.speakerMenu.close}
        class="inline-flex size-5 shrink-0 items-center justify-center rounded-sm text-muted-foreground hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
      >
        <X class="size-3.5" aria-hidden="true" />
      </button>
    </div>

    <div class="mt-1 flex flex-col gap-0.5 text-xs">
      {#if canSpotlight && spotlightName !== null}
        {const spName = $derived(spotlightName)}
        <button
          type="button"
          data-popover-action=""
          onclick={() => {
            const currentTarget = target;
            close(true);
            if (currentTarget !== null) {
              onToggleSpotlight?.(spName, currentTarget);
            }
          }}
          class="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left font-medium text-foreground transition-colors hover:bg-accent hover:text-accent-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
        >
          <Funnel class="size-3.5 shrink-0 text-primary" aria-hidden="true" />
          <span>
            {isSpotlighted
              ? t.dialogue.reader.speakerMenu.unspotlightInCollection
              : t.dialogue.reader.speakerMenu.spotlightInCollection}
          </span>
        </button>
      {/if}

      <AppLink
        href={allTextHref}
        data-popover-action=""
        onclick={() => close(false)}
        class="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left font-medium text-foreground transition-colors hover:bg-accent hover:text-accent-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
      >
        <Search class="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
        <span>{t.dialogue.reader.speakerMenu.searchAllText}</span>
      </AppLink>

      {#if extraOverrideName !== null}
        <div class="mt-1 border-t border-border-subtle pt-1">
          <AppLink
            href={buildSpeakerUrl(extraOverrideName)}
            onclick={() => close(false)}
            class="flex w-full min-w-0 items-center gap-1.5 rounded-lg px-2 py-1 text-[11px] text-muted-foreground transition-colors hover:bg-accent hover:text-accent-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
          >
            <Search class="size-3 shrink-0" aria-hidden="true" />
            <span lang={targetLang} class="truncate">
              {formatMessage(t.dialogue.reader.speakerMenu.searchOverride, {
                name: extraOverrideName,
              })}
            </span>
          </AppLink>
        </div>
      {/if}

      {#if extraTitleName !== null}
        <div class="mt-1 border-t border-border-subtle pt-1">
          <AppLink
            href={buildSpeakerUrl(extraTitleName)}
            onclick={() => close(false)}
            class="flex w-full min-w-0 items-center gap-1.5 rounded-lg px-2 py-1 text-[11px] text-muted-foreground transition-colors hover:bg-accent hover:text-accent-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
          >
            <Search class="size-3 shrink-0" aria-hidden="true" />
            <span lang={targetLang} class="truncate">
              {formatMessage(t.dialogue.reader.speakerMenu.searchTitle, {
                name: extraTitleName,
              })}
            </span>
          </AppLink>
        </div>
      {/if}
    </div>
  {/if}
</div>
