<script lang="ts">
  import { onDestroy } from "svelte";
  import { SvelteSet } from "svelte/reactivity";

  import * as dui from "@/components/dialogue/dialogue-ui.svelte";
  import * as sh from "@/components/shared";
  import * as Ic from "@/components/shared/icons.ts";
  import type * as T from "@/generated/types";
  import { formatVoiceCueLabel, matchesSpeakerQuery, voiceCueKey } from "@/lib/dialogue-script.ts";
  import { buildDialogueCollectionUrl } from "@/lib/dialogue-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";
  import { DebouncedValue } from "@/lib/ui.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  const ASIDE_CLS =
    "ui-panel p-4 lg:sticky lg:top-[calc(var(--sticky-header-offset)+0.75rem)] lg:max-h-[calc(100dvh-var(--sticky-header-offset)-1.5rem)] lg:overflow-hidden";
  const ARR_CLS = "size-3 opacity-60 group-hover:text-primary group-hover:opacity-100";
  const FTR_CLS = "inline-flex items-center gap-1.5 text-[11px] font-medium text-muted-foreground";
  const ROW_A = "ui-row-btn group flex-col items-stretch gap-0.5";
  const ROW_D = "flex items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-xs";
  const N_C = "truncate font-medium text-foreground";
  const S_IN = { surface: "background", class: "w-full shrink-0" } as const;
  const MAX_VARIANTS = 5;
  const VAR_MORE_BTN =
    "ui-hit-expand ms-2.5 w-fit py-0.5 text-[10px] font-medium text-primary hover:underline";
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
  const expVars = new SvelteSet<string>();
  const debouncedQ = new DebouncedValue("", 135);
  $effect(() => {
    void resetKey;
    debouncedQ.flush("");
    expVars.clear();
  });
  onDestroy(debouncedQ.dispose);
  const togVar = (k: string) => (expVars.has(k) ? expVars.delete(k) : expVars.add(k));
  const effQ = $derived(debouncedQ.value);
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
        .filter((c) => dui.matchesVoiceCueQuery(c, effQ))
        .map((c) => {
          const lbl = formatVoiceCueLabel(c);
          const cid = resolveCueCid(c);
          const u = cid ? cueHref(cid, lbl) : null;
          return [voiceCueKey(c), lbl, c.voiced_line_count, u, c.sample_file, false] as const;
        });
    return p.speakers
      .filter((sp) => matchesSpeakerQuery(sp, effQ))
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
    ...(query.trim()
      ? { actionLabel: cm.clearFilters, onAction: () => ((query = ""), debouncedQ.flush("")) }
      : {}),
  });
</script>

<aside class={ASIDE_CLS}>
  <div class="flex shrink-0 items-center gap-2">
    <HeadIcon class="size-4 text-primary" />
    <h2 class="text-sm font-semibold">{heading}</h2>
  </div>
  <sh.SearchInput
    bind:value={query}
    oninput={() => debouncedQ.set(query)}
    onclear={() => debouncedQ.flush("")}
    placeholder={ph}
    ariaLabel={ph}
    {...S_IN}
  />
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
              <sh.TouchHint
                label={cm.metadata}
                title={cm.metadata}
                text={rt.metadataFallbackTooltip}
                tone="warn"
                size="xs"
              />
            {:else}
              <span class="ui-meta-xs inline-flex shrink-0 items-center gap-1">
                {i18n.num(count)}
                {#if href}<Ic.ArrowUpRight class={ARR_CLS} />{/if}
              </span>
            {/if}
          {/snippet}
          {const totalVars = $derived(dui.countSpeakerVariants(ov, ti))}
          {const varExp = $derived(expVars.has(key))}
          <li class="flex flex-col">
            {#if href !== null}
              <sh.AppLink {href} {title} class={ROW_A}>
                <div class="flex items-center justify-between gap-2 text-xs">{@render head()}</div>
                {@render dui.speakerVariants(p.locale, ov, ti, {
                  maxItems: MAX_VARIANTS,
                  query: effQ,
                  expanded: varExp,
                  hideOverflowLabel: true,
                })}
              </sh.AppLink>
              {#if totalVars > MAX_VARIANTS}
                <button
                  type="button"
                  aria-expanded={varExp}
                  onclick={() => togVar(key)}
                  class={VAR_MORE_BTN}
                >
                  {varExp ? cm.showFewer : i18n.count(cm.moreItems, totalVars - MAX_VARIANTS)}
                </button>
              {/if}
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
          <span>{sh.parenCount(fLbl, (showMeta ? metaSp : cues).length)}</span>
          {#if showMeta}
            <sh.TouchHint variant="icon" title={cm.metadata} text={rt.metadataFallbackTooltip} />
          {/if}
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
