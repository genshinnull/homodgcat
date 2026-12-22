<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import ArrowUpRight from "@lucide/svelte/icons/arrow-up-right";
  import BookOpen from "@lucide/svelte/icons/book-open";
  import Calendar from "@lucide/svelte/icons/calendar";
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import EyeOff from "@lucide/svelte/icons/eye-off";
  import Layers from "@lucide/svelte/icons/layers";
  import Tag from "@lucide/svelte/icons/tag";
  import Users from "@lucide/svelte/icons/users";
  import Volume2 from "@lucide/svelte/icons/volume-2";

  import AppShell from "@/components/AppShell.svelte";
  import { AppLink, LocaleSwitcher, SearchInput } from "@/components/shared";
  import { Badge } from "@/components/ui/badge";
  import { Button } from "@/components/ui/button";
  import type { DialogueSeriesPageProps, RedactedVoiceCueView } from "@/generated/types";
  import { formatVoiceCueLabel, matchesSpeakerQuery, voiceCueKey } from "@/lib/dialogue-script.ts";
  import {
    buildDialogueActivityUrl,
    buildDialogueChapterUrl,
    buildDialogueCollectionUrl,
    buildDialogueIndexUrl,
    buildDialogueSeriesUrl,
    buildDialogueTagUrl,
    getQuestTagLabel,
  } from "@/lib/dialogue-url.ts";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import {
    buildTextSearchUrl,
    createDefaultSearchState,
    type Channel,
    type Locale,
  } from "@/lib/search-url.ts";

  let {
    bundle,
    supported_locales,
    channel,
    locale,
    series: data,
  }: DialogueSeriesPageProps = $props();

  const summary = $derived(data.series);
  let speakerQuery = $derived.by(() => {
    void locale;
    void channel;
    void summary.series_id;
    return "";
  });
  let voiceCueQuery = $derived.by(() => {
    void locale;
    void channel;
    void summary.series_id;
    return "";
  });

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const dataLang = $derived(locale === "CHS" ? "zh-Hans" : "en");
  const numberFormatter = $derived(new Intl.NumberFormat(uiLang));

  const quests = $derived(data.quests ?? []);
  const speakers = $derived(data.speakers ?? []);
  const activities = $derived(data.activities ?? []);
  const seriesVoiceCues = $derived(data.redacted_voice_cues ?? []);
  const families = $derived(summary.quest_families ?? []);
  const isVoiceCuePrimary = $derived((summary.line_count ?? 0) === 0 && seriesVoiceCues.length > 0);
  const metadataSpeakers = $derived(speakers.filter((sp) => Boolean(sp.is_metadata_fallback)));
  const filteredSpeakers = $derived(speakers.filter((sp) => matchesSpeakerQuery(sp, speakerQuery)));
  const filteredVoiceCues = $derived.by(() => {
    const q = voiceCueQuery.trim().toLowerCase();
    if (q.length === 0) {
      return seriesVoiceCues;
    }
    return seriesVoiceCues.filter(
      (cue) =>
        formatVoiceCueLabel(cue).toLowerCase().includes(q) ||
        cue.voice_dir.toLowerCase().includes(q) ||
        cue.voice_token.toLowerCase().includes(q),
    );
  });

  const heading = $derived(
    summary.title && summary.title.trim().length > 0
      ? summary.title.trim()
      : formatMessage(t.dialogue.browse.untitledSeries, { id: summary.series_id }),
  );

  function formatTitleVariant(name: string): string {
    return locale === "CHS" ? `「${name}」` : `(${name})`;
  }

  function resolveCueTargetCollectionId(cue: RedactedVoiceCueView): string | null {
    const targetKey = voiceCueKey(cue);
    let fallbackMatch: string | null = null;
    for (const q of quests) {
      for (const qCue of q.redacted_voice_cues ?? []) {
        if (voiceCueKey(qCue) === targetKey) {
          if ((q.line_count ?? 0) === 0) {
            return q.collection_id;
          }
          if (fallbackMatch === null) {
            fallbackMatch = q.collection_id;
          }
        }
      }
    }
    return fallbackMatch ?? quests[0]?.collection_id ?? null;
  }

  function switchLocale(next: Locale): void {
    if (next !== locale) {
      router.get(buildDialogueSeriesUrl(summary.series_id, next, channel));
    }
  }

  function switchChannel(next: Channel): void {
    if (next !== channel) {
      router.get(buildDialogueSeriesUrl(summary.series_id, locale, next));
    }
  }
</script>

<svelte:head>
  <title>{heading} — {t.dialogue.pageTitle} — {t.siteName}</title>
</svelte:head>

<AppShell
  {bundle}
  {channel}
  {locale}
  activeNav="dialogue"
  requiresDialogue={true}
  onChannelSwitch={switchChannel}
>
  <div class="flex flex-col gap-6">
    <div class="flex flex-col gap-3 border-b border-border pb-4">
      <nav
        aria-label={t.dialogue.breadcrumbAriaLabel}
        class="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground"
      >
        <AppLink
          href={buildDialogueIndexUrl({ channel, tab: "chapters", locale })}
          class="hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
        >
          {t.dialogue.chapterPage.breadcrumbRoot}
        </AppLink>
        <ChevronRight class="size-3.5" aria-hidden="true" />
        <AppLink
          href={buildDialogueIndexUrl({
            channel,
            tab: "quests",
            quests_view: "series",
            locale,
          })}
          class="hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
        >
          {t.dialogue.seriesPage.breadcrumbSeries}
        </AppLink>
      </nav>

      <div class="flex flex-wrap items-start justify-between gap-3">
        <div class="flex min-w-0 flex-col gap-1.5">
          <div class="flex flex-wrap items-center gap-1.5">
            <Layers class="size-4 text-primary" aria-hidden="true" />
            {#each families as fam (fam)}
              <Badge variant="secondary" class="font-mono" lang="en">{fam}</Badge>
            {/each}
            <code lang="en" class="font-mono text-xs text-muted-foreground">
              series:{summary.series_id}
            </code>
          </div>

          <h1
            lang={summary.title && summary.title.trim().length > 0 ? dataLang : undefined}
            class="text-xl font-semibold tracking-tight"
          >
            {heading}
          </h1>

          <div class="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
            <span>
              {formatMessage(t.dialogue.browse.questsCount, {
                count: numberFormatter.format(summary.quest_count ?? quests.length),
              })}
            </span>
            {#if (summary.chapter_count ?? 0) > 0}
              <span aria-hidden="true">·</span>
              <span>
                {formatMessage(t.dialogue.browse.chaptersCount, {
                  count: numberFormatter.format(summary.chapter_count ?? 0),
                })}
              </span>
            {/if}
            <span aria-hidden="true">·</span>
            <span>
              {formatMessage(t.dialogue.browse.conversationsCount, {
                count: numberFormatter.format(summary.conversation_count ?? 0),
              })}
            </span>
            <span aria-hidden="true">·</span>
            <span>
              {formatMessage(t.dialogue.browse.linesCount, {
                count: numberFormatter.format(summary.line_count ?? 0),
              })}
            </span>
            {#if (summary.redacted_line_count ?? 0) > 0}
              <span
                class="inline-flex items-center gap-1 rounded-full border border-warning-border bg-warning px-2 py-px text-[11px] font-medium text-warning-foreground tabular-nums"
              >
                <EyeOff class="size-3 shrink-0" aria-hidden="true" />
                <span>
                  {formatMessage(t.dialogue.browse.redactedLinesCount, {
                    count: numberFormatter.format(summary.redacted_line_count ?? 0),
                  })}
                </span>
              </span>
            {/if}
            {#if (summary.redacted_voiced_line_count ?? 0) > 0}
              <span
                class="inline-flex items-center gap-1 rounded-full border border-primary/30 bg-primary/10 px-2 py-px text-[11px] font-medium text-primary tabular-nums"
              >
                <Volume2 class="size-3 shrink-0" aria-hidden="true" />
                <span>
                  {formatMessage(t.dialogue.redacted.voicedSummaryBadge, {
                    count: numberFormatter.format(summary.redacted_voiced_line_count ?? 0),
                  })}
                </span>
              </span>
            {/if}
          </div>
        </div>

        <div class="flex flex-wrap items-center gap-2">
          <LocaleSwitcher locales={supported_locales} value={locale} onSelect={switchLocale} />
        </div>
      </div>

      {#if activities.length > 0}
        <div class="flex flex-wrap items-center gap-2 pt-1 text-xs">
          <span class="font-medium text-muted-foreground">
            {t.dialogue.chapterPage.linkedActivities}{uiLang === "zh-Hans" ? "：" : ":"}
          </span>
          {#each activities as act (act.activity_id)}
            <AppLink
              href={buildDialogueActivityUrl(act.activity_id, locale, channel)}
              class="inline-flex items-center gap-1.5 rounded-full border border-border bg-surface-subtle px-2.5 py-0.5 font-medium text-foreground transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
            >
              <Calendar class="size-3" aria-hidden="true" />
              <span lang={act.title ? dataLang : undefined}>
                {act.title ||
                  formatMessage(t.dialogue.browse.untitledActivity, { id: act.activity_id })}
              </span>
            </AppLink>
          {/each}
        </div>
      {/if}
    </div>

    <div class="grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_20rem]">
      <section class="flex flex-col gap-3">
        <h2 class="text-base font-semibold tracking-tight">
          {formatMessage(t.dialogue.seriesPage.questsSection, {
            count: numberFormatter.format(quests.length),
          })}
        </h2>

        <div
          class="flex flex-col divide-y divide-border-subtle overflow-hidden rounded-xl border border-border bg-card"
        >
          {#each quests as q, idx (q.collection_id)}
            {const questTitle = $derived(
              q.title ||
                formatMessage(t.dialogue.browse.untitledCollection, {
                  id: q.collection_id,
                }),
            )}
            <div
              class="flex flex-col gap-2 px-4 py-3.5 transition-colors hover:bg-surface-subtle/60 sm:flex-row sm:items-center sm:justify-between"
            >
              <div class="flex min-w-0 flex-col gap-1">
                <div class="flex flex-wrap items-center gap-2">
                  <span class="font-mono text-xs text-muted-foreground">{idx + 1}.</span>
                  <Badge variant="secondary" class="font-mono" lang="en">{q.quest_family}</Badge>
                  <AppLink
                    href={buildDialogueCollectionUrl(q.collection_id, { channel, locale })}
                    class="text-sm font-semibold text-foreground hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                  >
                    <span lang={q.title ? dataLang : undefined}>{questTitle}</span>
                  </AppLink>
                  <code lang="en" class="font-mono text-[11px] text-muted-foreground">
                    {q.collection_id}
                  </code>
                </div>
                {#if q.desc}
                  <p lang={dataLang} class="line-clamp-2 text-xs text-muted-foreground">
                    {q.desc}
                  </p>
                {/if}
                <div class="flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground">
                  {#if q.chapter_id !== null && q.chapter_id !== undefined}
                    <AppLink
                      href={buildDialogueChapterUrl(q.chapter_id, locale, channel)}
                      class="inline-flex items-center gap-1 rounded-full border border-border-subtle bg-surface-subtle px-2 py-px text-muted-foreground transition-colors hover:border-primary/40 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                    >
                      <BookOpen class="size-3 shrink-0" aria-hidden="true" />
                      <span lang={q.chapter_num || q.chapter_title ? dataLang : undefined}>
                        {[q.chapter_num, q.chapter_title].filter(Boolean).join(" ") ||
                          formatMessage(t.dialogue.browse.untitledChapter, { id: q.chapter_id })}
                      </span>
                    </AppLink>
                  {:else}
                    <span
                      class="inline-flex items-center rounded-full border border-border-subtle bg-surface-subtle/60 px-2 py-px text-muted-foreground/85"
                    >
                      {t.dialogue.seriesPage.unchapteredBadge}
                    </span>
                  {/if}
                  {#if q.quest_tag}
                    <AppLink
                      href={buildDialogueTagUrl(q.quest_tag, locale, channel)}
                      class="inline-flex items-center gap-1 rounded-full border border-border-subtle bg-surface-subtle px-2 py-px text-muted-foreground hover:border-primary/40 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                    >
                      <Tag class="size-3" aria-hidden="true" />
                      <span>{getQuestTagLabel(q.quest_tag, t)}</span>
                    </AppLink>
                  {/if}
                  {#if q.activity_id !== null && q.activity_id !== undefined}
                    <AppLink
                      href={buildDialogueActivityUrl(q.activity_id, locale, channel)}
                      class="inline-flex items-center gap-1 rounded-full border border-border-subtle bg-surface-subtle px-2 py-px text-muted-foreground hover:border-primary/40 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                    >
                      <Calendar class="size-3" aria-hidden="true" />
                      <span lang={q.activity_title ? dataLang : undefined}>
                        {q.activity_title ||
                          formatMessage(t.dialogue.browse.untitledActivity, { id: q.activity_id })}
                      </span>
                    </AppLink>
                  {/if}
                </div>
                {#if (q.line_count ?? 0) === 0 && (q.redacted_voice_cues?.length ?? 0) > 0}
                  {const qCues = $derived(q.redacted_voice_cues ?? [])}
                  <div class="flex flex-wrap items-center gap-1.5 pt-0.5 text-[11px]">
                    {#each qCues.slice(0, 6) as cue (voiceCueKey(cue))}
                      {const cueLabel = $derived(formatVoiceCueLabel(cue))}
                      <AppLink
                        href={buildDialogueCollectionUrl(q.collection_id, {
                          channel,
                          locale,
                          cue: cueLabel,
                        })}
                        title={cue.sample_file}
                        class="inline-flex items-center gap-1 rounded border border-primary/25 bg-primary/8 px-1.5 py-px font-mono text-[11px] text-foreground transition-colors hover:border-primary/60 hover:bg-primary/15 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                      >
                        <Volume2 class="size-2.5 shrink-0 text-primary" aria-hidden="true" />
                        <span lang="en">{cueLabel}</span>
                        <span class="text-[10px] text-muted-foreground tabular-nums">
                          {numberFormatter.format(cue.voiced_line_count)}
                        </span>
                      </AppLink>
                    {/each}
                    {#if qCues.length > 6}
                      <span class="font-mono text-[10px] text-muted-foreground">
                        +{numberFormatter.format(qCues.length - 6)}
                      </span>
                    {/if}
                  </div>
                {/if}
              </div>

              <div
                class="flex shrink-0 flex-wrap items-center gap-2.5 text-xs text-muted-foreground"
              >
                <span>
                  {formatMessage(t.dialogue.browse.linesCount, {
                    count: numberFormatter.format(q.line_count ?? 0),
                  })}
                </span>
                {#if (q.redacted_line_count ?? 0) > 0}
                  <span
                    class="inline-flex items-center gap-1 rounded-full border border-warning-border bg-warning px-2 py-px text-[11px] font-medium text-warning-foreground tabular-nums"
                  >
                    <EyeOff class="size-3 shrink-0" aria-hidden="true" />
                    <span>
                      {formatMessage(t.dialogue.browse.redactedLinesCount, {
                        count: numberFormatter.format(q.redacted_line_count ?? 0),
                      })}
                    </span>
                  </span>
                {/if}
                {#if (q.redacted_voiced_line_count ?? 0) > 0}
                  <span
                    class="inline-flex items-center gap-1 rounded-full border border-primary/30 bg-primary/10 px-2 py-px text-[11px] font-medium text-primary tabular-nums"
                  >
                    <Volume2 class="size-3 shrink-0" aria-hidden="true" />
                    <span>
                      {formatMessage(t.dialogue.redacted.voicedSummaryBadge, {
                        count: numberFormatter.format(q.redacted_voiced_line_count ?? 0),
                      })}
                    </span>
                  </span>
                {/if}
                {#if (q.subtitle_count ?? 0) > 0}
                  <span
                    class="rounded-full border border-border-subtle bg-surface-subtle px-2 py-px text-[11px]"
                  >
                    {formatMessage(t.dialogue.browse.subtitlesCount, {
                      count: numberFormatter.format(q.subtitle_count ?? 0),
                    })}
                  </span>
                {/if}
                <AppLink
                  href={buildDialogueCollectionUrl(q.collection_id, { channel, locale })}
                  title={`${t.changelog.dialogue.openReader} — ${questTitle}`}
                  aria-label={`${t.changelog.dialogue.openReader}: ${questTitle}`}
                  class="inline-flex h-7 shrink-0 items-center gap-1 rounded-md border border-border bg-card px-2 text-xs font-medium whitespace-nowrap text-foreground transition-colors hover:border-primary/50 hover:bg-muted hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring sm:px-2.5"
                >
                  <BookOpen class="size-3.5 shrink-0" aria-hidden="true" />
                  <span class="hidden sm:inline">{t.changelog.dialogue.openReader}</span>
                </AppLink>
              </div>
            </div>
          {/each}
        </div>
      </section>

      <aside
        class="flex flex-col gap-3 rounded-xl border border-border bg-card p-4 lg:sticky lg:top-[calc(var(--sticky-header-offset)+0.75rem)] lg:max-h-[calc(100dvh-var(--sticky-header-offset)-1.5rem)] lg:overflow-hidden"
      >
        {#if isVoiceCuePrimary}
          <div class="flex shrink-0 items-center gap-2">
            <Volume2 class="size-4 text-primary" aria-hidden="true" />
            <h2 class="text-sm font-semibold">
              {formatMessage(t.dialogue.chapterPage.voiceCuesSection, {
                count: numberFormatter.format(seriesVoiceCues.length),
              })}
            </h2>
          </div>

          <SearchInput
            bind:value={voiceCueQuery}
            placeholder={t.dialogue.reader.filterVoiceCuesPlaceholder}
            ariaLabel={t.dialogue.reader.filterVoiceCuesPlaceholder}
            surface="background"
            class="w-full shrink-0"
          />

          <div class="flex flex-col gap-3 lg:min-h-0 lg:flex-1 lg:overflow-y-auto">
            {#if filteredVoiceCues.length === 0}
              <div
                class="flex flex-col items-center gap-2 rounded-lg border border-dashed border-border bg-surface-subtle/40 px-4 py-6 text-center text-xs text-muted-foreground"
              >
                <p>{t.dialogue.browse.emptyResults}</p>
                {#if voiceCueQuery.trim().length > 0}
                  <Button
                    variant="outline"
                    size="xs"
                    onclick={() => {
                      voiceCueQuery = "";
                    }}
                  >
                    {t.dialogue.browse.clearFilters}
                  </Button>
                {/if}
              </div>
            {:else}
              <ul class="flex flex-col gap-1">
                {#each filteredVoiceCues as cue (voiceCueKey(cue))}
                  {const cueLabel = $derived(formatVoiceCueLabel(cue))}
                  {const targetCollId = $derived(resolveCueTargetCollectionId(cue))}
                  <li>
                    {#if targetCollId !== null}
                      <AppLink
                        href={buildDialogueCollectionUrl(targetCollId, {
                          channel,
                          locale,
                          cue: cueLabel,
                        })}
                        title={cue.sample_file}
                        class="group flex items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-xs transition-colors hover:bg-surface-subtle focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                      >
                        <code
                          lang="en"
                          class="truncate font-mono font-medium text-foreground group-hover:text-primary"
                        >
                          {cueLabel}
                        </code>
                        <span
                          class="inline-flex shrink-0 items-center gap-1 font-mono text-[11px] text-muted-foreground tabular-nums"
                        >
                          <span>{numberFormatter.format(cue.voiced_line_count)}</span>
                          <ArrowUpRight
                            class="size-3 opacity-60 group-hover:text-primary group-hover:opacity-100"
                            aria-hidden="true"
                          />
                        </span>
                      </AppLink>
                    {:else}
                      <div
                        title={cue.sample_file}
                        class="flex items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-xs"
                      >
                        <code lang="en" class="truncate font-mono font-medium text-foreground">
                          {cueLabel}
                        </code>
                        <span
                          class="shrink-0 font-mono text-[11px] text-muted-foreground tabular-nums"
                        >
                          {numberFormatter.format(cue.voiced_line_count)}
                        </span>
                      </div>
                    {/if}
                  </li>
                {/each}
              </ul>
            {/if}

            {#if metadataSpeakers.length > 0}
              <div class="flex flex-col gap-2 border-t border-border-subtle pt-3">
                <span class="text-[11px] font-medium text-muted-foreground">
                  {formatMessage(t.dialogue.chapterPage.metadataCastSection, {
                    count: numberFormatter.format(metadataSpeakers.length),
                  })}
                </span>
                <div lang={dataLang} class="flex flex-wrap gap-1">
                  {#each metadataSpeakers as sp (sp.name)}
                    <span
                      title={t.dialogue.reader.metadataFallbackTooltip}
                      class="rounded border border-warning-border/60 bg-warning/35 px-1.5 py-px text-[11px] text-foreground/90"
                    >
                      {sp.name}
                    </span>
                  {/each}
                </div>
              </div>
            {/if}
          </div>
        {:else}
          <div class="flex shrink-0 items-center gap-2">
            <Users class="size-4 text-primary" aria-hidden="true" />
            <h2 class="text-sm font-semibold">
              {formatMessage(t.dialogue.chapterPage.speakersSection, {
                count: numberFormatter.format(speakers.length),
              })}
            </h2>
          </div>

          <SearchInput
            bind:value={speakerQuery}
            placeholder={t.dialogue.reader.filterSpeakersPlaceholder}
            ariaLabel={t.dialogue.reader.filterSpeakersPlaceholder}
            surface="background"
            class="w-full shrink-0"
          />

          <div class="flex flex-col gap-3 lg:min-h-0 lg:flex-1 lg:overflow-y-auto">
            {#if filteredSpeakers.length === 0}
              <div
                class="flex flex-col items-center gap-2 rounded-lg border border-dashed border-border bg-surface-subtle/40 px-4 py-6 text-center text-xs text-muted-foreground"
              >
                <p>{t.dialogue.browse.emptyResults}</p>
                {#if speakerQuery.trim().length > 0}
                  <Button
                    variant="outline"
                    size="xs"
                    onclick={() => {
                      speakerQuery = "";
                    }}
                  >
                    {t.dialogue.browse.clearFilters}
                  </Button>
                {/if}
              </div>
            {:else}
              <ul class="flex flex-col gap-1">
                {#each filteredSpeakers as sp (sp.name)}
                  {const isFallback = $derived(Boolean(sp.is_metadata_fallback))}
                  {#if isFallback}
                    <li
                      title={t.dialogue.reader.metadataFallbackTooltip}
                      class="flex items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-xs"
                    >
                      <span lang={dataLang} class="truncate font-medium text-foreground">
                        {sp.name}
                      </span>
                      <span
                        class="shrink-0 rounded-full border border-warning-border/80 bg-warning/70 px-1.5 py-px text-[10px] font-medium text-warning-foreground"
                      >
                        {t.dialogue.reader.metadataFallbackBadge}
                      </span>
                    </li>
                  {:else}
                    {const overrides = $derived(sp.override_variants ?? [])}
                    {const titles = $derived(sp.title_variants ?? [])}
                    <li>
                      <AppLink
                        href={buildTextSearchUrl(
                          createDefaultSearchState({
                            channel,
                            locale,
                            speaker_name: sp.name,
                          }),
                        )}
                        class="group flex flex-col gap-0.5 rounded-lg px-2.5 py-1.5 transition-colors hover:bg-surface-subtle focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                      >
                        <div class="flex items-center justify-between gap-2 text-xs">
                          <span
                            lang={dataLang}
                            class="truncate font-medium text-foreground group-hover:text-primary"
                          >
                            {sp.name}
                          </span>
                          <span
                            class="inline-flex shrink-0 items-center gap-1 font-mono text-[11px] text-muted-foreground"
                          >
                            <span>{numberFormatter.format(sp.line_count)}</span>
                            <ArrowUpRight
                              class="size-3 opacity-60 group-hover:text-primary group-hover:opacity-100"
                              aria-hidden="true"
                            />
                          </span>
                        </div>
                        {#if overrides.length > 0 || titles.length > 0}
                          <div
                            lang={dataLang}
                            class="flex flex-wrap gap-x-1.5 text-[10px] text-muted-foreground"
                          >
                            {#each overrides as ov (ov.name)}
                              <span>→ {ov.name}</span>
                            {/each}
                            {#each titles as tl (tl.name)}
                              <span class="opacity-80">{formatTitleVariant(tl.name)}</span>
                            {/each}
                          </div>
                        {/if}
                      </AppLink>
                    </li>
                  {/if}
                {/each}
              </ul>
            {/if}

            {#if seriesVoiceCues.length > 0}
              <div class="flex flex-col gap-2 border-t border-border-subtle pt-3">
                <span
                  class="inline-flex items-center gap-1.5 text-[11px] font-medium text-muted-foreground"
                >
                  <Volume2 class="size-3 text-primary" aria-hidden="true" />
                  <span>
                    {formatMessage(t.dialogue.chapterPage.voiceCuesSection, {
                      count: numberFormatter.format(seriesVoiceCues.length),
                    })}
                  </span>
                </span>
                <div class="flex flex-wrap gap-1">
                  {#each seriesVoiceCues as cue (voiceCueKey(cue))}
                    {const cueLabel = $derived(formatVoiceCueLabel(cue))}
                    {const targetCollId = $derived(resolveCueTargetCollectionId(cue))}
                    {#if targetCollId !== null}
                      <AppLink
                        href={buildDialogueCollectionUrl(targetCollId, {
                          channel,
                          locale,
                          cue: cueLabel,
                        })}
                        title={cue.sample_file}
                        class="inline-flex items-center gap-1 rounded border border-primary/25 bg-primary/8 px-1.5 py-px font-mono text-[10px] text-foreground hover:border-primary/60 hover:text-primary"
                      >
                        <span lang="en">{cueLabel}</span>
                        <span class="text-muted-foreground tabular-nums">
                          {numberFormatter.format(cue.voiced_line_count)}
                        </span>
                      </AppLink>
                    {/if}
                  {/each}
                </div>
              </div>
            {/if}
          </div>
        {/if}
      </aside>
    </div>
  </div>
</AppShell>
