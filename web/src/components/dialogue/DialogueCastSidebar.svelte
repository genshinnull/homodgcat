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

  let {
    channel,
    locale,
    scopeKey,
    speakers,
    voiceCues = [],
    isVoiceCuePrimary,
    speakerSearchHref,
    resolveCueCollectionId,
    showSecondaryVoiceCues = false,
  }: Props = $props();

  const resetKey = $derived(`${channel}:${locale}:${scopeKey}`);
  let query = $derived.by(() => (void resetKey, void isVoiceCuePrimary, ""));

  const dataLang = $derived(localeToHtmlLang(locale));
  const rt = $derived(i18n.t.dialogue.reader);
  const ct = $derived(i18n.t.dialogue.chapterPage);
  const metadataSpeakers = $derived(speakers.filter((sp) => Boolean(sp.is_metadata_fallback)));

  const rows = $derived.by(() =>
    isVoiceCuePrimary
      ? voiceCues
          .filter((c) => matchesVoiceCueQuery(c, query))
          .map((cue) => {
            const label = formatVoiceCueLabel(cue);
            const cid = resolveCueCollectionId(cue);
            return {
              key: voiceCueKey(cue),
              label,
              mono: true,
              title: cue.sample_file as string | undefined,
              count: cue.voiced_line_count,
              href: cid ? buildDialogueCollectionUrl(cid, { channel, locale, cue: label }) : null,
              isFallback: false,
              overrides: [] as readonly SpeakerLineCount[],
              titles: [] as readonly SpeakerLineCount[],
            };
          })
      : speakers
          .filter((sp) => matchesSpeakerQuery(sp, query))
          .map((sp) => ({
            key: sp.name,
            label: sp.name,
            mono: false,
            title: undefined as string | undefined,
            count: sp.line_count,
            href: sp.is_metadata_fallback ? null : speakerSearchHref(sp.name),
            isFallback: Boolean(sp.is_metadata_fallback),
            overrides: sp.override_variants ?? [],
            titles: sp.title_variants ?? [],
          })),
  );

  const placeholder = $derived(
    isVoiceCuePrimary ? rt.filterVoiceCuesPlaceholder : rt.filterSpeakersPlaceholder,
  );
</script>

<aside
  class="flex flex-col gap-3 rounded-xl border border-border bg-card p-4 lg:sticky lg:top-[calc(var(--sticky-header-offset)+0.75rem)] lg:max-h-[calc(100dvh-var(--sticky-header-offset)-1.5rem)] lg:overflow-hidden"
>
  <div class="flex shrink-0 items-center gap-2">
    {#if isVoiceCuePrimary}
      <Volume2 class="size-4 text-primary" aria-hidden="true" />
      <h2 class="text-sm font-semibold">{i18n.count(ct.voiceCuesSection, voiceCues.length)}</h2>
    {:else}
      <Users class="size-4 text-primary" aria-hidden="true" />
      <h2 class="text-sm font-semibold">{i18n.count(ct.speakersSection, speakers.length)}</h2>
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
        actionLabel={query.trim().length > 0 ? i18n.t.dialogue.browse.clearFilters : undefined}
        onAction={query.trim().length > 0
          ? () => {
              query = "";
            }
          : undefined}
      />
    {:else}
      <ul class="flex flex-col gap-1">
        {#each rows as row (row.key)}
          <li>
            {#if row.href !== null}
              <AppLink
                href={row.href}
                title={row.title}
                class="group flex flex-col gap-0.5 rounded-lg px-2.5 py-1.5 transition-colors hover:bg-surface-subtle"
              >
                <div class="flex items-center justify-between gap-2 text-xs">
                  <svelte:element
                    this={row.mono ? "code" : "span"}
                    lang={row.mono ? "en" : dataLang}
                    class={cn(
                      "truncate font-medium text-foreground group-hover:text-primary",
                      row.mono && "font-mono",
                    )}
                  >
                    {row.label}
                  </svelte:element>
                  <span
                    class="inline-flex shrink-0 items-center gap-1 font-mono text-[11px] text-muted-foreground tabular-nums"
                  >
                    <span>{i18n.num(row.count)}</span>
                    <ArrowUpRight
                      class="size-3 opacity-60 group-hover:text-primary group-hover:opacity-100"
                      aria-hidden="true"
                    />
                  </span>
                </div>
                <SpeakerVariants {locale} overrides={row.overrides} titles={row.titles} />
              </AppLink>
            {:else}
              <div
                title={row.isFallback ? rt.metadataFallbackTooltip : row.title}
                class="flex items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-xs"
              >
                <svelte:element
                  this={row.mono ? "code" : "span"}
                  lang={row.mono ? "en" : dataLang}
                  class={cn("truncate font-medium text-foreground", row.mono && "font-mono")}
                >
                  {row.label}
                </svelte:element>
                {#if row.isFallback}
                  <StatusBadge tone="warn" size="xs" class="border-warning-border/80 bg-warning/70">
                    {rt.metadataFallbackBadge}
                  </StatusBadge>
                {:else}
                  <span class="shrink-0 font-mono text-[11px] text-muted-foreground tabular-nums">
                    {i18n.num(row.count)}
                  </span>
                {/if}
              </div>
            {/if}
          </li>
        {/each}
      </ul>
    {/if}

    {#if isVoiceCuePrimary && metadataSpeakers.length > 0}
      <div class="flex flex-col gap-2 border-t border-border-subtle pt-3">
        <span class="text-[11px] font-medium text-muted-foreground">
          {i18n.count(ct.metadataCastSection, metadataSpeakers.length)}
        </span>
        <div lang={dataLang} class="flex flex-wrap gap-1">
          {#each metadataSpeakers as sp (sp.name)}
            <span
              title={rt.metadataFallbackTooltip}
              class="rounded border border-warning-border/60 bg-warning/35 px-1.5 py-px text-[11px] text-foreground/90"
            >
              {sp.name}
            </span>
          {/each}
        </div>
      </div>
    {:else if !isVoiceCuePrimary && showSecondaryVoiceCues && voiceCues.length > 0}
      <div class="flex flex-col gap-2 border-t border-border-subtle pt-3">
        <span
          class="inline-flex items-center gap-1.5 text-[11px] font-medium text-muted-foreground"
        >
          <Volume2 class="size-3 text-primary" aria-hidden="true" />
          <span>{i18n.count(ct.voiceCuesSection, voiceCues.length)}</span>
        </span>
        <div class="flex flex-wrap gap-1">
          {#each voiceCues as cue (voiceCueKey(cue))}
            {const cueLabel = $derived(formatVoiceCueLabel(cue))}
            {const targetCollId = $derived(resolveCueCollectionId(cue))}
            {#if targetCollId !== null}
              <VoiceCueChip
                href={buildDialogueCollectionUrl(targetCollId, { channel, locale, cue: cueLabel })}
                label={cueLabel}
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
