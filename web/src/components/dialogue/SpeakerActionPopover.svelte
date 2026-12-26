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
    readonly convKey?: string;
    readonly nodeId?: number;
  }
</script>

<script lang="ts">
  import Funnel from "@lucide/svelte/icons/funnel";
  import Search from "@lucide/svelte/icons/search";
  import X from "@lucide/svelte/icons/x";

  import { AnchoredPopover, AppLink } from "@/components/shared";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import { buildTextSearchUrl, createDefaultSearchState } from "@/lib/search-url.ts";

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

  let popoverRef: AnchoredPopover<SpeakerMenuTarget> | undefined;

  export function open(triggerEl: HTMLElement, nextTarget: SpeakerMenuTarget): void {
    popoverRef?.open(triggerEl, nextTarget);
  }

  const buildSpeakerUrl = (target: SpeakerMenuTarget, speakerName: string): string =>
    buildTextSearchUrl(
      createDefaultSearchState({
        channel: target.channel,
        locale: target.locale,
        secondary_locale: target.secondaryLocale,
        speaker_name: speakerName,
      }),
    );

  function extraSearches(
    target: SpeakerMenuTarget,
    primary: string,
  ): readonly { readonly name: string; readonly label: string }[] {
    const out: { name: string; label: string }[] = [];
    if (target.overrideSpeakerName && target.overrideSpeakerName !== primary) {
      out.push({
        name: target.overrideSpeakerName,
        label: i18n.fmt(i18n.t.dialogue.reader.speakerMenu.searchOverride, {
          name: target.overrideSpeakerName,
        }),
      });
    }
    if (
      target.titleSpeakerName &&
      target.titleSpeakerName !== primary &&
      target.titleSpeakerName !== target.overrideSpeakerName
    ) {
      out.push({
        name: target.titleSpeakerName,
        label: i18n.fmt(i18n.t.dialogue.reader.speakerMenu.searchTitle, {
          name: target.titleSpeakerName,
        }),
      });
    }
    return out;
  }
</script>

<AnchoredPopover
  bind:this={popoverRef}
  align="start"
  fallbackWidth={256}
  fallbackHeight={168}
  ariaLabel={(target: SpeakerMenuTarget) =>
    i18n.fmt(i18n.t.dialogue.reader.speakerMenu.ariaLabel, { name: target.displayName })}
  class="w-64 max-w-[calc(100vw-1rem)] p-1.5"
>
  {#snippet children(target: SpeakerMenuTarget, { close })}
    {const targetLang = $derived(target.locale === "CHS" ? "zh-Hans" : "en")}
    {const primarySearchName = $derived(
      target.speakerName ??
        target.overrideSpeakerName ??
        target.titleSpeakerName ??
        target.displayName,
    )}
    {const spotlightName = $derived(
      target.spotlightSpeakerName !== undefined ? target.spotlightSpeakerName : target.speakerName,
    )}
    {const canSpotlight = $derived(
      isBounded && onToggleSpotlight !== undefined && spotlightName !== null,
    )}
    {const isSpotlighted = $derived(spotlightName !== null && selectedSpeakers.has(spotlightName))}

    <div class="flex items-start justify-between gap-2 border-b border-border-subtle px-2 py-1.5">
      <div class="flex min-w-0 flex-col">
        <span lang={targetLang} class="truncate text-xs font-semibold text-foreground">
          {target.displayName}
        </span>
        {#each [target.speakerName, target.titleSpeakerName] as sub, i (i)}
          {#if sub && sub !== target.displayName}
            <span lang={targetLang} class="truncate text-[11px] text-muted-foreground">{sub}</span>
          {/if}
        {/each}
      </div>
      <button
        type="button"
        onclick={() => close(true)}
        aria-label={i18n.t.dialogue.reader.speakerMenu.close}
        title={i18n.t.dialogue.reader.speakerMenu.close}
        class="inline-flex size-5 shrink-0 items-center justify-center rounded-sm text-muted-foreground hover:bg-muted hover:text-foreground"
      >
        <X class="size-3.5" aria-hidden="true" />
      </button>
    </div>

    <div class="mt-1 flex flex-col gap-0.5 text-xs">
      {#if canSpotlight && spotlightName !== null}
        <button
          type="button"
          data-popover-action=""
          onclick={() => {
            close(true);
            onToggleSpotlight?.(spotlightName, target);
          }}
          class="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left font-medium text-foreground transition-colors hover:bg-accent hover:text-accent-foreground"
        >
          <Funnel class="size-3.5 shrink-0 text-primary" aria-hidden="true" />
          <span>
            {isSpotlighted
              ? i18n.t.dialogue.reader.speakerMenu.unspotlightInCollection
              : i18n.t.dialogue.reader.speakerMenu.spotlightInCollection}
          </span>
        </button>
      {/if}

      <AppLink
        href={buildSpeakerUrl(target, primarySearchName)}
        data-popover-action=""
        onclick={() => close(false)}
        class="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left font-medium text-foreground transition-colors hover:bg-accent hover:text-accent-foreground"
      >
        <Search class="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
        <span>{i18n.t.dialogue.reader.speakerMenu.searchAllText}</span>
      </AppLink>

      {#each extraSearches(target, primarySearchName) as extra (extra.name)}
        <div class="mt-1 border-t border-border-subtle pt-1">
          <AppLink
            href={buildSpeakerUrl(target, extra.name)}
            onclick={() => close(false)}
            class="flex w-full min-w-0 items-center gap-1.5 rounded-lg px-2 py-1 text-[11px] text-muted-foreground transition-colors hover:bg-accent hover:text-accent-foreground"
          >
            <Search class="size-3 shrink-0" aria-hidden="true" />
            <span lang={targetLang} class="truncate">{extra.label}</span>
          </AppLink>
        </div>
      {/each}
    </div>
  {/snippet}
</AnchoredPopover>
