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

  import { localeToHtmlLang } from "@/components/dialogue/dialogue-ui.svelte";
  import { AnchoredPopover, AppLink } from "@/components/shared";
  import * as Ic from "@/components/shared/icons.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import { buildTextSearchUrl, createDefaultSearchState } from "@/lib/search-url.ts";

  const BASE =
    "ui-row-btn justify-start border-0 px-2 hover:bg-accent hover:text-accent-foreground";
  const ROW = `${BASE} font-medium text-foreground`;
  const EXTRA = `${BASE} min-w-0 gap-1.5 py-1 text-[11px] text-muted-foreground`;
  const CLOSE_A = { type: "button", "data-variant": "ghost" } as const;

  let p: {
    selectedSpeakers?: ReadonlySet<string>;
    onToggleSpotlight?: (speakerName: string, target: SpeakerMenuTarget) => void;
    spotlightHref?: (speakerName: string, target: SpeakerMenuTarget) => string;
  } = $props();
  let pop: AnchoredPopover<SpeakerMenuTarget> | undefined;
  const sm = $derived(i18n.t.dialogue.reader.speakerMenu);
  export const open = (el: HTMLElement, next: SpeakerMenuTarget) => pop?.open(el, next);
  const aria = (t: SpeakerMenuTarget) => i18n.fmt(sm.ariaLabel, { name: t.displayName });

  function menuInfo(t: SpeakerMenuTarget) {
    const { speakerName: sp, overrideSpeakerName: ov, titleSpeakerName: ti } = t;
    const base = { channel: t.channel, locale: t.locale, secondary_locale: t.secondaryLocale };
    const url = (speaker_name: string) =>
      buildTextSearchUrl(createDefaultSearchState({ ...base, speaker_name }));
    const pri = sp ?? ov ?? ti ?? t.displayName;
    const spot = t.spotlightSpeakerName === undefined ? sp : t.spotlightSpeakerName;
    const links: [string, string, string, boolean][] = [];
    const add = (n: string, tpl: string) =>
      links.push([n, i18n.fmt(tpl, { name: n }), url(n), true]);
    links.push([pri, i18n.t.search.searchInAllText, url(pri), false]);
    if (ov && ov !== pri) add(ov, sm.searchOverride);
    if (ti && ti !== pri && ti !== ov) add(ti, sm.searchTitle);
    const subs = [sp, ti].filter((s): s is string => Boolean(s) && s !== t.displayName);
    return { lang: localeToHtmlLang(t.locale), spot, links, subs };
  }
</script>

<AnchoredPopover bind:this={pop} ariaLabel={aria} class="w-64 max-w-[calc(100dvw-1rem)] p-1.5">
  {#snippet children(t: SpeakerMenuTarget, { close })}
    {const m = $derived(menuInfo(t))}
    {const cl = $derived(i18n.t.common.close)}
    {const n = $derived(t.displayName)}
    {const onX = () => close(true)}
    {const onNav = () => close(false)}
    <div class="flex items-start justify-between gap-2 border-b border-border-subtle px-2 py-1.5">
      <div class="flex min-w-0 flex-col">
        <span lang={m.lang} class="truncate text-xs font-semibold text-foreground">{n}</span>
        {#each m.subs as sub, i (i)}
          <span lang={m.lang} class="truncate text-[11px] text-muted-foreground">{sub}</span>
        {/each}
      </div>
      <button {...CLOSE_A} onclick={onX} aria-label={cl} title={cl} class="ui-icon-btn rounded-sm">
        <Ic.X class="size-3.5" />
      </button>
    </div>
    <div class="mt-1 flex flex-col gap-0.5 text-xs">
      {#if m.spot !== null && p.onToggleSpotlight}
        {const onSpot = () => (close(true), p.onToggleSpotlight?.(m.spot!, t))}
        <button type="button" data-popover-action="" onclick={onSpot} class={ROW}>
          <Funnel class="size-3.5 shrink-0 text-primary" aria-hidden="true" />
          {p.selectedSpeakers?.has(m.spot) ? sm.unspotlightInCollection : sm.spotlightInCollection}
        </button>
      {:else if m.spot !== null && p.spotlightHref}
        <AppLink
          href={p.spotlightHref(m.spot, t)}
          data-popover-action=""
          onclick={onNav}
          class={ROW}
        >
          <Funnel class="size-3.5 shrink-0 text-primary" aria-hidden="true" />
          {sm.spotlightInCollection}
        </AppLink>
      {/if}
      {#each m.links as [name, label, href, extra] (name)}
        {const pa = $derived(extra ? undefined : "")}
        {const ic = $derived(extra ? "size-3 shrink-0" : "size-3.5 shrink-0 text-muted-foreground")}
        {const lg = $derived(extra ? m.lang : undefined)}
        <div class={extra ? "mt-1 border-t border-border-subtle pt-1" : "contents"}>
          <AppLink {href} data-popover-action={pa} onclick={onNav} class={extra ? EXTRA : ROW}>
            <Ic.Search class={ic} />
            <span lang={lg} class={extra ? "truncate" : undefined}>{label}</span>
          </AppLink>
        </div>
      {/each}
    </div>
  {/snippet}
</AnchoredPopover>
