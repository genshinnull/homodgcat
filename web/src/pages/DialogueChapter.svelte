<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import ArrowUpRight from "@lucide/svelte/icons/arrow-up-right";
  import BookOpen from "@lucide/svelte/icons/book-open";
  import Calendar from "@lucide/svelte/icons/calendar";
  import ChevronLeft from "@lucide/svelte/icons/chevron-left";
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import EyeOff from "@lucide/svelte/icons/eye-off";
  import Layers from "@lucide/svelte/icons/layers";
  import Search from "@lucide/svelte/icons/search";
  import Tag from "@lucide/svelte/icons/tag";
  import Users from "@lucide/svelte/icons/users";
  import Volume2 from "@lucide/svelte/icons/volume-2";

  import AppShell from "@/components/AppShell.svelte";
  import { AppLink, LocaleSwitcher, SearchInput } from "@/components/shared";
  import { Badge } from "@/components/ui/badge";
  import { Button } from "@/components/ui/button";
  import type { DialogueChapterPageProps, RedactedVoiceCueView } from "@/generated/types";
  import { formatVoiceCueLabel, matchesSpeakerQuery, voiceCueKey } from "@/lib/dialogue-script.ts";
  import {
    buildDialogueActivityUrl,
    buildDialogueChapterUrl,
    buildDialogueCollectionUrl,
    buildDialogueIndexUrl,
    buildDialogueSeriesUrl,
    buildDialogueTagUrl,
    getKnownChapterStyleBadge,
    getQuestFamilyLabel,
    getQuestTagLabel,
  } from "@/lib/dialogue-url.ts";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import {
    buildTextSearchUrl,
    createDefaultSearchState,
    type Channel,
    type Locale,
  } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  let {
    bundle,
    supported_locales,
    channel,
    locale,
    chapter: data,
  }: DialogueChapterPageProps = $props();

  const ch = $derived(data.chapter);
  let speakerQuery = $derived.by(() => {
    void locale;
    void channel;
    void ch.chapter_id;
    return "";
  });
  let voiceCueQuery = $derived.by(() => {
    void locale;
    void channel;
    void ch.chapter_id;
    return "";
  });

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const dataLang = $derived(locale === "CHS" ? "zh-Hans" : "en");
  const numberFormatter = $derived(new Intl.NumberFormat(uiLang));

  const quests = $derived(data.quests ?? []);
  const speakers = $derived(data.speakers ?? []);
  const activities = $derived(data.activities ?? []);
  const seriesIds = $derived(data.series_ids ?? []);
  const siblingChapters = $derived(data.sibling_chapters ?? []);
  const siblingRelation = $derived(data.sibling_relation ?? null);
  const chapterVoiceCues = $derived(data.redacted_voice_cues ?? []);
  const chapterVoicedRedactedCount = $derived(
    data.redacted_voiced_line_count ?? ch.redacted_voiced_line_count ?? 0,
  );
  const isVoiceCuePrimary = $derived((ch.line_count ?? 0) === 0 && chapterVoiceCues.length > 0);
  const metadataSpeakers = $derived(speakers.filter((sp) => Boolean(sp.is_metadata_fallback)));
  const filteredSpeakers = $derived(speakers.filter((sp) => matchesSpeakerQuery(sp, speakerQuery)));
  const filteredVoiceCues = $derived.by(() => {
    const q = voiceCueQuery.trim().toLowerCase();
    if (q.length === 0) {
      return chapterVoiceCues;
    }
    return chapterVoiceCues.filter(
      (cue) =>
        formatVoiceCueLabel(cue).toLowerCase().includes(q) ||
        cue.voice_dir.toLowerCase().includes(q) ||
        cue.voice_token.toLowerCase().includes(q),
    );
  });

  const currentSiblingIdx = $derived(
    siblingChapters.findIndex((sib) => sib.chapter_id === ch.chapter_id),
  );
  const prevSibling = $derived(
    currentSiblingIdx > 0 ? (siblingChapters[currentSiblingIdx - 1] ?? null) : null,
  );
  const nextSibling = $derived(
    currentSiblingIdx >= 0 && currentSiblingIdx < siblingChapters.length - 1
      ? (siblingChapters[currentSiblingIdx + 1] ?? null)
      : null,
  );
  const siblingDisplayLabels = $derived.by(() => {
    const baseCounts: Record<string, number> = {};
    for (const sib of siblingChapters) {
      const base = [sib.num, sib.title].filter((part) => part && part.trim().length > 0).join(" ");
      if (base.length > 0) {
        baseCounts[base] = (baseCounts[base] ?? 0) + 1;
      }
    }
    const labels: Record<number, string> = {};
    for (const sib of siblingChapters) {
      const base = [sib.num, sib.title].filter((part) => part && part.trim().length > 0).join(" ");
      const isDuplicate = base.length > 0 && (baseCounts[base] ?? 0) > 1;
      const primaryQuest = sib.primary_quest_title?.trim() ?? "";
      if (isDuplicate && primaryQuest.length > 0) {
        labels[sib.chapter_id] = primaryQuest;
      } else if (base.length > 0) {
        labels[sib.chapter_id] = base;
      } else if (primaryQuest.length > 0) {
        labels[sib.chapter_id] = primaryQuest;
      } else {
        labels[sib.chapter_id] = formatMessage(t.dialogue.browse.untitledChapter, {
          id: sib.chapter_id,
        });
      }
    }
    return labels;
  });

  function resolveCueTargetCollectionId(cue: RedactedVoiceCueView): string | null {
    const targetKey = voiceCueKey(cue);
    for (const q of quests) {
      for (const qCue of q.redacted_voice_cues ?? []) {
        if (voiceCueKey(qCue) === targetKey) {
          return q.collection_id;
        }
      }
    }
    return quests[0]?.collection_id ?? null;
  }

  const chapterSearchUrl = $derived(
    buildTextSearchUrl(
      createDefaultSearchState({
        channel,
        locale,
        chapter_id: ch.chapter_id,
      }),
    ),
  );

  const styleBadge = $derived(getKnownChapterStyleBadge(ch.chapter_style, t));
  const heading = $derived(
    [ch.num, ch.title].filter((part) => part && part.trim().length > 0).join(" ") ||
      formatMessage(t.dialogue.browse.untitledChapter, { id: ch.chapter_id }),
  );

  function formatTitleVariant(name: string): string {
    return locale === "CHS" ? `「${name}」` : `(${name})`;
  }

  function switchLocale(next: Locale): void {
    if (next !== locale) {
      router.get(buildDialogueChapterUrl(ch.chapter_id, next, channel));
    }
  }

  function switchChannel(next: Channel): void {
    if (next !== channel) {
      router.get(buildDialogueChapterUrl(ch.chapter_id, locale, next));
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
            tab: "chapters",
            locale,
            quest_family: ch.quest_family,
          })}
          class="hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
        >
          {getQuestFamilyLabel(ch.quest_family, t)}
        </AppLink>
      </nav>

      <div class="flex flex-wrap items-start justify-between gap-3">
        <div class="flex min-w-0 flex-col gap-1.5">
          <div class="flex flex-wrap items-center gap-1.5">
            <Badge variant="secondary" class="font-mono" lang="en">{ch.quest_family}</Badge>
            {#if ch.image_title}
              <Badge variant="outline" lang={dataLang}>{ch.image_title}</Badge>
            {/if}
            {#if styleBadge !== null}
              <Badge variant="outline">{styleBadge}</Badge>
            {/if}
            <code lang="en" class="font-mono text-xs text-muted-foreground">
              chapter:{ch.chapter_id}
            </code>
            {#each seriesIds as sid (sid)}
              <AppLink
                href={buildDialogueSeriesUrl(sid, locale, channel)}
                class="inline-flex items-center gap-1 rounded-full border border-border-subtle bg-surface-subtle px-2 py-px font-mono text-[11px] text-muted-foreground transition-colors hover:border-primary/40 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
              >
                <Layers class="size-3 shrink-0" aria-hidden="true" />
                <span lang="en">series:{sid}</span>
              </AppLink>
            {/each}
          </div>

          {#if ch.num}
            <span lang={dataLang} class="text-sm text-muted-foreground">{ch.num}</span>
          {/if}
          <h1 lang={ch.title ? dataLang : undefined} class="text-xl font-semibold tracking-tight">
            {ch.title || formatMessage(t.dialogue.browse.untitledChapter, { id: ch.chapter_id })}
          </h1>

          <div class="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
            <span>
              {formatMessage(t.dialogue.browse.questsCount, {
                count: numberFormatter.format(ch.quest_count ?? 0),
              })}
            </span>
            <span aria-hidden="true">·</span>
            <span>
              {formatMessage(t.dialogue.browse.conversationsCount, {
                count: numberFormatter.format(ch.conversation_count ?? 0),
              })}
            </span>
            <span aria-hidden="true">·</span>
            <span>
              {formatMessage(t.dialogue.browse.linesCount, {
                count: numberFormatter.format(ch.line_count ?? 0),
              })}
            </span>
            {#if (ch.redacted_line_count ?? 0) > 0}
              <span
                class="inline-flex items-center gap-1 rounded-full border border-warning-border bg-warning px-2 py-px text-[11px] font-medium text-warning-foreground tabular-nums"
              >
                <EyeOff class="size-3 shrink-0" aria-hidden="true" />
                <span>
                  {formatMessage(t.dialogue.browse.redactedLinesCount, {
                    count: numberFormatter.format(ch.redacted_line_count ?? 0),
                  })}
                </span>
              </span>
            {/if}
            {#if chapterVoicedRedactedCount > 0}
              <span
                class="inline-flex items-center gap-1 rounded-full border border-primary/30 bg-primary/10 px-2 py-px text-[11px] font-medium text-primary tabular-nums"
              >
                <Volume2 class="size-3 shrink-0" aria-hidden="true" />
                <span>
                  {formatMessage(t.dialogue.redacted.voicedSummaryBadge, {
                    count: numberFormatter.format(chapterVoicedRedactedCount),
                  })}
                </span>
              </span>
            {/if}
          </div>
        </div>

        <div class="flex flex-wrap items-center gap-2">
          <LocaleSwitcher locales={supported_locales} value={locale} onSelect={switchLocale} />

          <AppLink
            href={chapterSearchUrl}
            class="inline-flex h-8 items-center gap-1.5 rounded-lg border border-border bg-card px-3 text-xs font-medium text-foreground transition-colors hover:border-primary/50 hover:bg-surface-subtle focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
          >
            <Search class="size-3.5" aria-hidden="true" />
            <span>{t.dialogue.chapterPage.searchInChapter}</span>
          </AppLink>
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

      {#if siblingChapters.length >= 2}
        <div
          class="flex flex-col gap-2 rounded-lg border border-border-subtle bg-surface-subtle/50 p-3"
        >
          <div class="flex flex-wrap items-center justify-between gap-2 text-xs">
            <span class="inline-flex items-center gap-1.5 font-medium text-muted-foreground">
              <Layers class="size-3.5 text-primary" aria-hidden="true" />
              <span>
                {siblingRelation === "group"
                  ? t.dialogue.chapterPage.siblingChaptersGroup
                  : t.dialogue.chapterPage.siblingChaptersSeries}
              </span>
              <span class="font-mono text-[11px] opacity-80">({siblingChapters.length})</span>
            </span>
            <div class="flex items-center gap-1.5">
              {#if prevSibling !== null}
                <AppLink
                  href={buildDialogueChapterUrl(prevSibling.chapter_id, locale, channel)}
                  class="inline-flex h-6 items-center gap-1 rounded-md border border-border bg-card px-2 text-[11px] font-medium text-foreground transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                >
                  <ChevronLeft class="size-3 shrink-0" aria-hidden="true" />
                  <span>{t.dialogue.chapterPage.prevChapter}</span>
                </AppLink>
              {/if}
              {#if nextSibling !== null}
                <AppLink
                  href={buildDialogueChapterUrl(nextSibling.chapter_id, locale, channel)}
                  class="inline-flex h-6 items-center gap-1 rounded-md border border-border bg-card px-2 text-[11px] font-medium text-foreground transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                >
                  <span>{t.dialogue.chapterPage.nextChapter}</span>
                  <ChevronRight class="size-3 shrink-0" aria-hidden="true" />
                </AppLink>
              {/if}
            </div>
          </div>
          <div class="flex flex-wrap items-center gap-1.5">
            {#each siblingChapters as sib (sib.chapter_id)}
              {const isCurrent = $derived(sib.chapter_id === ch.chapter_id)}
              {const sibLabel = $derived(
                siblingDisplayLabels[sib.chapter_id] ??
                  formatMessage(t.dialogue.browse.untitledChapter, { id: sib.chapter_id }),
              )}
              <AppLink
                href={buildDialogueChapterUrl(sib.chapter_id, locale, channel)}
                aria-current={isCurrent ? "page" : undefined}
                class={cn(
                  "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                  isCurrent
                    ? "border-primary bg-primary font-semibold text-primary-foreground"
                    : "border-border bg-card text-foreground hover:border-primary/50 hover:text-primary",
                )}
              >
                <span lang={dataLang} class="max-w-64 truncate">{sibLabel}</span>
              </AppLink>
            {/each}
          </div>
        </div>
      {/if}
    </div>

    <div class="grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_20rem]">
      <section class="flex flex-col gap-3">
        <h2 class="text-base font-semibold tracking-tight">
          {t.dialogue.chapterPage.questsSection}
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
                {#if q.quest_tag || (q.series !== null && q.series !== undefined && (q.series_quest_count ?? 0) >= 2)}
                  <div class="flex flex-wrap items-center gap-1.5">
                    {#if q.series !== null && q.series !== undefined && (q.series_quest_count ?? 0) >= 2}
                      <AppLink
                        href={buildDialogueSeriesUrl(q.series, locale, channel)}
                        class="inline-flex items-center gap-1 rounded-full border border-border-subtle bg-surface-subtle px-2 py-px font-mono text-[11px] text-muted-foreground transition-colors hover:border-primary/40 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                      >
                        <Layers class="size-3 shrink-0" aria-hidden="true" />
                        <span lang="en">series:{q.series}</span>
                      </AppLink>
                    {/if}
                    {#if q.quest_tag}
                      <AppLink
                        href={buildDialogueTagUrl(q.quest_tag, locale, channel)}
                        class="inline-flex items-center gap-1 rounded-full border border-border-subtle bg-surface-subtle px-2 py-px text-[11px] text-muted-foreground hover:border-primary/40 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                      >
                        <Tag class="size-3" aria-hidden="true" />
                        <span>{getQuestTagLabel(q.quest_tag, t)}</span>
                        <span lang="en" class="font-mono text-[10px] opacity-75">
                          {q.quest_tag}
                        </span>
                      </AppLink>
                    {/if}
                  </div>
                {/if}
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
                count: numberFormatter.format(chapterVoiceCues.length),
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

          {#if filteredSpeakers.length === 0}
            <div
              class="flex flex-col items-center gap-2 rounded-lg border border-dashed border-border bg-surface-subtle/40 px-4 py-6 text-center text-xs text-muted-foreground lg:min-h-0 lg:flex-1 lg:overflow-y-auto"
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
            <ul class="flex flex-col gap-1 lg:min-h-0 lg:flex-1 lg:overflow-y-auto">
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
                          chapter_id: ch.chapter_id,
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
        {/if}
      </aside>
    </div>
  </div>
</AppShell>
