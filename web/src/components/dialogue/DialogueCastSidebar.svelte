<script lang="ts">
  import * as dui from "@/components/dialogue/dialogue-ui.svelte";
  import * as sh from "@/components/shared";
  import * as Ic from "@/components/shared/icons.ts";
  import type * as T from "@/generated/types";
  import { formatVoiceCueLabel, matchesSpeakerQuery, voiceCueKey } from "@/lib/dialogue-script.ts";
  import { buildDialogueCollectionUrl } from "@/lib/dialogue-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  const ASIDE_CLS =
    "ui-panel p-4 lg:sticky lg:top-[calc(var(--sticky-header-offset)+0.75rem)] lg:max-h-[calc(100dvh-var(--sticky-header-offset)-1.5rem)] lg:overflow-hidden";
  const ARR_CLS = "size-3 opacity-60 group-hover:text-primary group-hover:opacity-100";
  const FTR_CLS = "inline-flex items-center gap-1.5 text-[11px] font-medium text-muted-foreground";
  const ROW_A = "ui-row-btn group flex-col items-stretch gap-0.5";
  const ROW_D = "flex items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-xs";
  const N_C = "truncate font-medium text-foreground";
  const S_IN = { surface: "background", class: "w-full shrink-0" } as const;
  const CHIP_O = { showIcon: false, compact: true } as const;
  let p: {
    channel: Channel;
    locale: Locale;
    scopeKey: string | number;
    speakers: readonly T.CollectionSpeakerBreakdown[];
    voiceCues?: readonly T.RedactedVoiceCueView[];
    isVoiceCuePrimary: boolean;
    speakerSearchHref: (speakerName: string) => string;
    quests: readonly {
      readonly collection_id: string;
      readonly line_count?: number;
      readonly redacted_voice_cues?: readonly T.RedactedVoiceCueView[];
    }[];
    preferZeroLines?: boolean;
    showSecondaryVoiceCues?: boolean;
  } = $props();
  const pri = $derived(p.isVoiceCuePrimary);
  const cues = $derived(p.voiceCues ?? []);
  const resetKey = $derived(`${p.channel}:${p.locale}:${p.scopeKey}:${pri}`);
  let query = $derived.by(() => (void resetKey, ""));
  const lang = $derived(dui.localeToHtmlLang(p.locale));
  const rt = $derived(i18n.t.dialogue.reader);
  const cm = $derived(i18n.t.common);
  const HeadIcon = $derived(pri ? Ic.Volume2 : Ic.Users);
  const metaSp = $derived(p.speakers.filter((sp) => Boolean(sp.is_metadata_fallback)));
  const ph = $derived(pri ? rt.filterVoiceCuesPlaceholder : rt.filterSpeakersPlaceholder);
  const heading = $derived(
    sh.parenCount(pri ? cm.voiceCues : cm.allSpeakers, (pri ? cues : p.speakers).length),
  );
  const showMeta = $derived(pri && metaSp.length > 0);
  const showSec = $derived(!pri && Boolean(p.showSecondaryVoiceCues) && cues.length > 0);
  const cueHref = (cid: string, cue: string) =>
    buildDialogueCollectionUrl(cid, { channel: p.channel, locale: p.locale, cue });
  const resolveCueCid = (cue: T.RedactedVoiceCueView): string | null => {
    const k = voiceCueKey(cue);
    const hits = p.quests.filter((q) => q.redacted_voice_cues?.some((c) => voiceCueKey(c) === k));
    return (
      (p.preferZeroLines ? hits.find((q) => (q.line_count ?? 0) === 0)?.collection_id : null) ??
      hits[0]?.collection_id ??
      p.quests[0]?.collection_id ??
      null
    );
  };
  const nameCls = (link: boolean) =>
    cn(N_C, link && "group-hover:text-primary", pri && "font-mono");
  const rows = $derived.by(() => {
    if (pri)
      return cues
        .filter((c) => dui.matchesVoiceCueQuery(c, query))
        .map((c) => {
          const lbl = formatVoiceCueLabel(c);
          const cid = resolveCueCid(c);
          const u = cid ? cueHref(cid, lbl) : null;
          return [voiceCueKey(c), lbl, c.voiced_line_count, u, c.sample_file, false] as const;
        });
    return p.speakers
      .filter((sp) => matchesSpeakerQuery(sp, query))
      .map((sp) => {
        const fb = Boolean(sp.is_metadata_fallback);
        const u = fb ? null : p.speakerSearchHref(sp.name);
        const tip = fb ? rt.metadataFallbackTooltip : undefined;
        const { name, line_count, override_variants: ov, title_variants: ti } = sp;
        return [name, name, line_count, u, tip, fb, ov, ti] as const;
      });
  });
  const emptyO = $derived({
    compact: true,
    message: cm.emptyFiltered,
    ...(query.trim() ? { actionLabel: cm.clearFilters, onAction: () => (query = "") } : {}),
  });
</script>

<aside class={ASIDE_CLS}>
  <div class="flex shrink-0 items-center gap-2">
    <HeadIcon class="size-4 text-primary" />
    <h2 class="text-sm font-semibold">{heading}</h2>
  </div>
  <sh.SearchInput bind:value={query} placeholder={ph} ariaLabel={ph} {...S_IN} />
  <div class="flex flex-col gap-3 lg:min-h-0 lg:flex-1 lg:overflow-y-auto">
    {#if !rows.length}
      {@render sh.emptyState(emptyO)}
    {:else}
      <ul class="ui-stack-xs">
        {#each rows as [key, label, count, href, title, fb, ov, ti] (key)}
          {const nc = $derived(nameCls(href !== null))}
          {#snippet head()}
            <svelte:element this={pri ? "code" : "span"} lang={pri ? "en" : lang} class={nc}>
              {label}
            </svelte:element>
            {#if fb}
              <span data-tone="warn" data-size="xs" class="ui-badge">{cm.metadata}</span>
            {:else}
              <span class="ui-meta-xs inline-flex shrink-0 items-center gap-1">
                {i18n.num(count)}
                {#if href}<Ic.ArrowUpRight class={ARR_CLS} />{/if}
              </span>
            {/if}
          {/snippet}
          <li>
            {#if href !== null}
              <sh.AppLink {href} {title} class={ROW_A}>
                <div class="flex items-center justify-between gap-2 text-xs">{@render head()}</div>
                {@render dui.speakerVariants(p.locale, ov, ti)}
              </sh.AppLink>
            {:else}
              <div {title} class={ROW_D}>{@render head()}</div>
            {/if}
          </li>
        {/each}
      </ul>
    {/if}
    {#if showMeta || showSec}
      {const fLbl = $derived(showMeta ? rt.metadataFallbackSection : cm.voiceCues)}
      <div class="ui-stack-sm border-t border-border-subtle pt-3">
        <span class={FTR_CLS}>
          {#if !showMeta}<Ic.Volume2 class="size-3 text-primary" />{/if}
          {sh.parenCount(fLbl, (showMeta ? metaSp : cues).length)}
        </span>
        <div lang={showMeta ? lang : undefined} class="flex flex-wrap gap-1">
          {#if showMeta}
            {const tip = $derived(rt.metadataFallbackTooltip)}
            {#each metaSp as sp (sp.name)}
              <span title={tip} data-tone="warn" class="ui-chip">{sp.name}</span>
            {/each}
          {:else}
            {#each cues as c (voiceCueKey(c))}
              {const cid = $derived(resolveCueCid(c))}
              {#if cid !== null}
                {@render dui.cueChip(c, cid, p.locale, p.channel, CHIP_O)}
              {/if}
            {/each}
          {/if}
        </div>
      </div>
    {/if}
  </div>
</aside>
