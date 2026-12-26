<script lang="ts">
  import ArrowUpRight from "@lucide/svelte/icons/arrow-up-right";
  import Users from "@lucide/svelte/icons/users";
  import Volume2 from "@lucide/svelte/icons/volume-2";

  import { localeToHtmlLang, matchesVoiceCueQuery } from "@/components/dialogue/dialogue-ui.ts";
  import SpeakerVariants from "@/components/dialogue/SpeakerVariants.svelte";
  import VoiceCueChip from "@/components/dialogue/VoiceCueChip.svelte";
  import { AppLink, EmptyState, SearchInput, StatusBadge } from "@/components/shared";
  import type {
    CollectionSpeakerBreakdown,
    RedactedVoiceCueView,
    SpeakerLineCount,
  } from "@/generated/types";
  import { formatVoiceCueLabel, matchesSpeakerQuery, voiceCueKey } from "@/lib/dialogue-script.ts";
  import { buildDialogueCollectionUrl } from "@/lib/dialogue-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    channel: Channel;
    locale: Locale;
    scopeKey: string | number;
    speakers: readonly CollectionSpeakerBreakdown[];
    voiceCues?: readonly RedactedVoiceCueView[];
    isVoiceCuePrimary: boolean;
    speakerSearchHref: (speakerName: string) => string;
    resolveCueCollectionId: (cue: RedactedVoiceCueView) => string | null;
    showSecondaryVoiceCues?: boolean;
  }

  interface Row {
    readonly key: string;
    readonly label: string;
    readonly mono?: boolean;
    readonly title?: string;
    readonly count: number;
    readonly href: string | null;
    readonly isFallback?: boolean;
    readonly overrides?: readonly SpeakerLineCount[];
    readonly titles?: readonly SpeakerLineCount[];
  }

  let p: Props = $props();
  const cues = $derived(p.voiceCues ?? []);
  const resetKey = $derived(`${p.channel}:${p.locale}:${p.scopeKey}`);
  let query = $derived.by(() => (void resetKey, void p.isVoiceCuePrimary, ""));

  const dataLang = $derived(localeToHtmlLang(p.locale));
  const rt = $derived(i18n.t.dialogue.reader);
  const ct = $derived(i18n.t.dialogue.chapterPage);
  const metaSpeakers = $derived(p.speakers.filter((sp) => Boolean(sp.is_metadata_fallback)));

  const rows = $derived.by<readonly Row[]>(() =>
    p.isVoiceCuePrimary
      ? cues.flatMap((cue) => {
          if (!matchesVoiceCueQuery(cue, query)) return [];
          const label = formatVoiceCueLabel(cue);
          const cid = p.resolveCueCollectionId(cue);
          return [
            {
              key: voiceCueKey(cue),
              label,
              mono: true,
              title: cue.sample_file,
              count: cue.voiced_line_count,
              href: cid
                ? buildDialogueCollectionUrl(cid, {
                    channel: p.channel,
                    locale: p.locale,
                    cue: label,
                  })
                : null,
            },
          ];
        })
      : p.speakers.flatMap((sp) =>
          matchesSpeakerQuery(sp, query)
            ? [
                {
                  key: sp.name,
                  label: sp.name,
                  count: sp.line_count,
                  href: sp.is_metadata_fallback ? null : p.speakerSearchHref(sp.name),
                  isFallback: Boolean(sp.is_metadata_fallback),
                  overrides: sp.override_variants,
                  titles: sp.title_variants,
                },
              ]
            : [],
        ),
  );

  const placeholder = $derived(
    p.isVoiceCuePrimary ? rt.filterVoiceCuesPlaceholder : rt.filterSpeakersPlaceholder,
  );
</script>

{#snippet rowName(row: Row, linked: boolean)}
  <svelte:element
    this={row.mono ? "code" : "span"}
    lang={row.mono ? "en" : dataLang}
    class={cn(
      "truncate font-medium text-foreground",
      linked && "group-hover:text-primary",
      row.mono && "font-mono",
    )}
  >
    {row.label}
  </svelte:element>
{/snippet}

<aside
  class="ui-panel p-4 lg:sticky lg:top-[calc(var(--sticky-header-offset)+0.75rem)] lg:max-h-[calc(100dvh-var(--sticky-header-offset)-1.5rem)] lg:overflow-hidden"
>
  <div class="flex shrink-0 items-center gap-2">
    {#if p.isVoiceCuePrimary}
      <Volume2 class="size-4 text-primary" aria-hidden="true" />
      <h2 class="text-sm font-semibold">{i18n.count(ct.voiceCuesSection, cues.length)}</h2>
    {:else}
      <Users class="size-4 text-primary" aria-hidden="true" />
      <h2 class="text-sm font-semibold">{i18n.count(ct.speakersSection, p.speakers.length)}</h2>
    {/if}
  </div>

  <SearchInput
    bind:value={query}
    {placeholder}
    ariaLabel={placeholder}
    surface="background"
    class="w-full shrink-0"
  />

  <div class="flex flex-col gap-3 lg:min-h-0 lg:flex-1 lg:overflow-y-auto">
    {#if rows.length === 0}
      <EmptyState
        compact
        message={i18n.t.dialogue.browse.emptyResults}
        actionLabel={query.trim() ? i18n.t.dialogue.browse.clearFilters : undefined}
        onAction={query.trim() ? () => (query = "") : undefined}
      />
    {:else}
      <ul class="flex flex-col gap-1">
        {#each rows as row (row.key)}
          <li>
            {#if row.href !== null}
              <AppLink
                href={row.href}
                title={row.title}
                class="ui-row-btn group flex-col items-stretch gap-0.5"
              >
                <div class="flex items-center justify-between gap-2 text-xs">
                  {@render rowName(row, true)}
                  <span class="ui-meta-xs inline-flex shrink-0 items-center gap-1">
                    <span>{i18n.num(row.count)}</span>
                    <ArrowUpRight
                      class="size-3 opacity-60 group-hover:text-primary group-hover:opacity-100"
                      aria-hidden="true"
                    />
                  </span>
                </div>
                <SpeakerVariants locale={p.locale} overrides={row.overrides} titles={row.titles} />
              </AppLink>
            {:else}
              <div
                title={row.isFallback ? rt.metadataFallbackTooltip : row.title}
                class="flex items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-xs"
              >
                {@render rowName(row, false)}
                {#if row.isFallback}
                  <StatusBadge tone="warn" size="xs" class="border-warning-border/80 bg-warning/70">
                    {rt.metadataFallbackBadge}
                  </StatusBadge>
                {:else}
                  <span class="ui-meta-xs shrink-0">{i18n.num(row.count)}</span>
                {/if}
              </div>
            {/if}
          </li>
        {/each}
      </ul>
    {/if}

    {#if p.isVoiceCuePrimary && metaSpeakers.length > 0}
      <div class="flex flex-col gap-2 border-t border-border-subtle pt-3">
        <span class="text-[11px] font-medium text-muted-foreground">
          {i18n.count(ct.metadataCastSection, metaSpeakers.length)}
        </span>
        <div lang={dataLang} class="flex flex-wrap gap-1">
          {#each metaSpeakers as sp (sp.name)}
            <span title={rt.metadataFallbackTooltip} data-tone="warn" class="ui-chip">
              {sp.name}
            </span>
          {/each}
        </div>
      </div>
    {:else if !p.isVoiceCuePrimary && p.showSecondaryVoiceCues && cues.length > 0}
      <div class="flex flex-col gap-2 border-t border-border-subtle pt-3">
        <span
          class="inline-flex items-center gap-1.5 text-[11px] font-medium text-muted-foreground"
        >
          <Volume2 class="size-3 text-primary" aria-hidden="true" />
          <span>{i18n.count(ct.voiceCuesSection, cues.length)}</span>
        </span>
        <div class="flex flex-wrap gap-1">
          {#each cues as cue (voiceCueKey(cue))}
            {const label = $derived(formatVoiceCueLabel(cue))}
            {const cid = $derived(p.resolveCueCollectionId(cue))}
            {#if cid !== null}
              <VoiceCueChip
                href={buildDialogueCollectionUrl(cid, {
                  channel: p.channel,
                  locale: p.locale,
                  cue: label,
                })}
                {label}
                count={cue.voiced_line_count}
                title={cue.sample_file}
                showIcon={false}
                compact
              />
            {/if}
          {/each}
        </div>
      </div>
    {/if}
  </div>
</aside>
