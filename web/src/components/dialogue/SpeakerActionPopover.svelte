<script lang="ts" module>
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
  }
</script>

<script lang="ts">
  import { Link } from "@inertiajs/svelte";
  import FileDiff from "@lucide/svelte/icons/file-diff";
  import Funnel from "@lucide/svelte/icons/funnel";
  import Search from "@lucide/svelte/icons/search";
  import X from "@lucide/svelte/icons/x";
  import { tick } from "svelte";

  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import { buildTextSearchUrl, createDefaultSearchState } from "@/lib/search-url.ts";

  interface AnchorablePopoverElement extends HTMLElement {
    showPopover(options?: { source?: HTMLElement }): void;
    hidePopover(): void;
  }

  interface Props {
    isBounded?: boolean;
    selectedSpeakers?: ReadonlySet<string>;
    onToggleSpotlight?: (speakerName: string) => void;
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
  let lastClosedTrigger: HTMLElement | null = null;
  let lastClosedAt = 0;

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));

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

  function buildSpeakerUrl(speakerName: string, changelogMode: boolean): string {
    if (target === null) {
      return changelogMode ? "/changelog/text" : "/text";
    }
    return buildTextSearchUrl(
      createDefaultSearchState({
        channel: target.channel,
        locale: target.locale,
        secondary_locale: target.secondaryLocale,
        changelog: changelogMode ? "all" : null,
        speaker_name: speakerName,
      }),
      { changelogMode },
    );
  }

  const allTextHref = $derived(
    primarySearchName !== null ? buildSpeakerUrl(primarySearchName, false) : "/text",
  );
  const changelogTextHref = $derived(
    primarySearchName !== null ? buildSpeakerUrl(primarySearchName, true) : "/changelog/text",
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
    const first = el.querySelector<HTMLElement>(
      "[data-popover-action], a[href], button:not([disabled])",
    );
    first?.focus({ preventScroll: true });
  }

  function close(restoreFocus = false): void {
    const prevTrigger = activeTrigger;
    const el = popoverEl as AnchorablePopoverElement | null;
    activeTrigger = null;
    lastClosedTrigger = null;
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
          focusFirstAction(current);
          return;
        } catch {
          isAnchored = false;
        }
      }
      positionFallback(triggerEl, current);
      current.showPopover();
      positionFallback(triggerEl, current);
      focusFirstAction(current);
    });
  }

  function handleToggle(event: ToggleEvent): void {
    if (event.newState === "closed") {
      if (activeTrigger !== null) {
        lastClosedTrigger = activeTrigger;
        lastClosedAt = typeof performance !== "undefined" ? performance.now() : 0;
        activeTrigger = null;
      }
    }
  }

  function handlePopoverKeydown(event: KeyboardEvent): void {
    if (event.key === "Escape") {
      event.preventDefault();
      close(true);
    }
  }
</script>

<div
  bind:this={popoverEl}
  popover="auto"
  role="dialog"
  aria-label={target !== null
    ? formatMessage(t.dialogue.reader.speakerMenu.ariaLabel, { name: target.displayName })
    : undefined}
  tabindex="-1"
  data-anchored={isAnchored ? "true" : "false"}
  ontoggle={handleToggle}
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
        class="inline-flex size-5 shrink-0 items-center justify-center rounded-sm text-muted-foreground hover:bg-muted hover:text-foreground"
      >
        <X class="size-3.5" aria-hidden="true" />
      </button>
    </div>

    <div class="mt-1 flex flex-col gap-0.5 text-xs">
      {#if canSpotlight && spotlightName !== null}
        {@const spName = spotlightName}
        <button
          type="button"
          data-popover-action=""
          onclick={() => {
            onToggleSpotlight?.(spName);
            close(true);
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

      <Link
        href={allTextHref}
        data-popover-action=""
        onclick={() => close(false)}
        class="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left font-medium text-foreground transition-colors hover:bg-accent hover:text-accent-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
      >
        <Search class="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
        <span>{t.dialogue.reader.speakerMenu.searchAllText}</span>
      </Link>

      <Link
        href={changelogTextHref}
        onclick={() => close(false)}
        class="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left font-medium text-foreground transition-colors hover:bg-accent hover:text-accent-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
      >
        <FileDiff class="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
        <span>{t.dialogue.reader.speakerMenu.searchChangelogText}</span>
      </Link>

      {#if extraOverrideName !== null}
        {@const overrideChangelogLabel = formatMessage(
          t.dialogue.reader.speakerMenu.searchOverrideChangelog,
          { name: extraOverrideName },
        )}
        <div class="mt-1 border-t border-border-subtle pt-1">
          <div class="flex items-center gap-1">
            <Link
              href={buildSpeakerUrl(extraOverrideName, false)}
              onclick={() => close(false)}
              class="flex min-w-0 flex-1 items-center gap-1.5 rounded-lg px-2 py-1 text-[11px] text-muted-foreground transition-colors hover:bg-accent hover:text-accent-foreground"
            >
              <Search class="size-3 shrink-0" aria-hidden="true" />
              <span lang={targetLang} class="truncate">
                {formatMessage(t.dialogue.reader.speakerMenu.searchOverride, {
                  name: extraOverrideName,
                })}
              </span>
            </Link>
            <Link
              href={buildSpeakerUrl(extraOverrideName, true)}
              onclick={() => close(false)}
              title={overrideChangelogLabel}
              aria-label={overrideChangelogLabel}
              class="inline-flex size-6 shrink-0 items-center justify-center rounded-md text-muted-foreground hover:bg-accent hover:text-accent-foreground"
            >
              <FileDiff class="size-3" aria-hidden="true" />
            </Link>
          </div>
        </div>
      {/if}

      {#if extraTitleName !== null}
        {@const titleChangelogLabel = formatMessage(
          t.dialogue.reader.speakerMenu.searchTitleChangelog,
          { name: extraTitleName },
        )}
        <div class="mt-1 border-t border-border-subtle pt-1">
          <div class="flex items-center gap-1">
            <Link
              href={buildSpeakerUrl(extraTitleName, false)}
              onclick={() => close(false)}
              class="flex min-w-0 flex-1 items-center gap-1.5 rounded-lg px-2 py-1 text-[11px] text-muted-foreground transition-colors hover:bg-accent hover:text-accent-foreground"
            >
              <Search class="size-3 shrink-0" aria-hidden="true" />
              <span lang={targetLang} class="truncate">
                {formatMessage(t.dialogue.reader.speakerMenu.searchTitle, {
                  name: extraTitleName,
                })}
              </span>
            </Link>
            <Link
              href={buildSpeakerUrl(extraTitleName, true)}
              onclick={() => close(false)}
              title={titleChangelogLabel}
              aria-label={titleChangelogLabel}
              class="inline-flex size-6 shrink-0 items-center justify-center rounded-md text-muted-foreground hover:bg-accent hover:text-accent-foreground"
            >
              <FileDiff class="size-3" aria-hidden="true" />
            </Link>
          </div>
        </div>
      {/if}
    </div>
  {/if}
</div>
