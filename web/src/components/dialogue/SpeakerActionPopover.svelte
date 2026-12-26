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

  import { localeToHtmlLang } from "@/components/dialogue/dialogue-ui.ts";
  import { AnchoredPopover, AppLink } from "@/components/shared";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import { buildTextSearchUrl, createDefaultSearchState } from "@/lib/search-url.ts";

  interface Props {
    isBounded?: boolean;
    selectedSpeakers?: ReadonlySet<string>;
    onToggleSpotlight?: (speakerName: string, target: SpeakerMenuTarget) => void;
  }

  let p: Props = $props();
  let popoverRef: AnchoredPopover<SpeakerMenuTarget> | undefined;
  const sm = $derived(i18n.t.dialogue.reader.speakerMenu);

  export function open(triggerEl: HTMLElement, nextTarget: SpeakerMenuTarget): void {
    popoverRef?.open(triggerEl, nextTarget);
  }

  const speakerUrl = (t: SpeakerMenuTarget, speakerName: string): string =>
    buildTextSearchUrl(
      createDefaultSearchState({
        channel: t.channel,
        locale: t.locale,
        secondary_locale: t.secondaryLocale,
        speaker_name: speakerName,
      }),
    );

  function extraSearches(t: SpeakerMenuTarget, primary: string) {
    const out: { name: string; label: string }[] = [];
    if (t.overrideSpeakerName && t.overrideSpeakerName !== primary) {
      out.push({
        name: t.overrideSpeakerName,
        label: i18n.fmt(sm.searchOverride, { name: t.overrideSpeakerName }),
      });
    }
    if (
      t.titleSpeakerName &&
      t.titleSpeakerName !== primary &&
      t.titleSpeakerName !== t.overrideSpeakerName
    ) {
      out.push({
        name: t.titleSpeakerName,
        label: i18n.fmt(sm.searchTitle, { name: t.titleSpeakerName }),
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
  ariaLabel={(t: SpeakerMenuTarget) => i18n.fmt(sm.ariaLabel, { name: t.displayName })}
  class="w-64 max-w-[calc(100vw-1rem)] p-1.5"
>
  {#snippet children(target: SpeakerMenuTarget, { close })}
    {const lang = $derived(localeToHtmlLang(target.locale))}
    {const primary = $derived(
      target.speakerName ??
        target.overrideSpeakerName ??
        target.titleSpeakerName ??
        target.displayName,
    )}
    {const spotName = $derived(
      target.spotlightSpeakerName !== undefined ? target.spotlightSpeakerName : target.speakerName,
    )}
    {const canSpot = $derived(
      Boolean(p.isBounded) && p.onToggleSpotlight !== undefined && spotName !== null,
    )}
    {const isSpot = $derived(spotName !== null && Boolean(p.selectedSpeakers?.has(spotName)))}

    <div class="flex items-start justify-between gap-2 border-b border-border-subtle px-2 py-1.5">
      <div class="flex min-w-0 flex-col">
        <span {lang} class="truncate text-xs font-semibold text-foreground">
          {target.displayName}
        </span>
        {#each [target.speakerName, target.titleSpeakerName] as sub, i (i)}
          {#if sub && sub !== target.displayName}
            <span {lang} class="truncate text-[11px] text-muted-foreground">{sub}</span>
          {/if}
        {/each}
      </div>
      <button
        type="button"
        onclick={() => close(true)}
        aria-label={sm.close}
        title={sm.close}
        data-size="xs"
        data-variant="ghost"
        class="ui-icon-btn rounded-sm"
      >
        <X class="size-3.5" aria-hidden="true" />
      </button>
    </div>

    <div class="mt-1 flex flex-col gap-0.5 text-xs">
      {#if canSpot && spotName !== null}
        <button
          type="button"
          data-popover-action=""
          onclick={() => {
            close(true);
            p.onToggleSpotlight?.(spotName, target);
          }}
          class="ui-row-btn justify-start px-2 font-medium text-foreground hover:bg-accent hover:text-accent-foreground"
        >
          <Funnel class="size-3.5 shrink-0 text-primary" aria-hidden="true" />
          <span>{isSpot ? sm.unspotlightInCollection : sm.spotlightInCollection}</span>
        </button>
      {/if}

      <AppLink
        href={speakerUrl(target, primary)}
        data-popover-action=""
        onclick={() => close(false)}
        class="ui-row-btn justify-start px-2 font-medium text-foreground hover:bg-accent hover:text-accent-foreground"
      >
        <Search class="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
        <span>{sm.searchAllText}</span>
      </AppLink>

      {#each extraSearches(target, primary) as extra (extra.name)}
        <div class="mt-1 border-t border-border-subtle pt-1">
          <AppLink
            href={speakerUrl(target, extra.name)}
            onclick={() => close(false)}
            class="ui-row-btn min-w-0 justify-start gap-1.5 px-2 py-1 text-[11px] text-muted-foreground hover:bg-accent hover:text-accent-foreground"
          >
            <Search class="size-3 shrink-0" aria-hidden="true" />
            <span {lang} class="truncate">{extra.label}</span>
          </AppLink>
        </div>
      {/each}
    </div>
  {/snippet}
</AnchoredPopover>
