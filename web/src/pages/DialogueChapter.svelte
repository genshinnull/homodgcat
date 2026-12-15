<script lang="ts">
  import { Link, router } from "@inertiajs/svelte";
  import ArrowRight from "@lucide/svelte/icons/arrow-right";
  import ArrowUpRight from "@lucide/svelte/icons/arrow-up-right";
  import Calendar from "@lucide/svelte/icons/calendar";
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import EyeOff from "@lucide/svelte/icons/eye-off";
  import Search from "@lucide/svelte/icons/search";
  import Tag from "@lucide/svelte/icons/tag";
  import Users from "@lucide/svelte/icons/users";
  import X from "@lucide/svelte/icons/x";

  import AppShell from "@/components/AppShell.svelte";
  import { Badge } from "@/components/ui/badge";
  import type { DialogueChapterPageProps } from "@/generated/types";
  import { matchesSpeakerQuery } from "@/lib/dialogue-script.ts";
  import {
    buildDialogueActivityUrl,
    buildDialogueChapterUrl,
    buildDialogueCollectionUrl,
    buildDialogueIndexUrl,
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

  let speakerQuery = $state("");

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const dataLang = $derived(locale === "CHS" ? "zh-Hans" : "en");
  const numberFormatter = $derived(new Intl.NumberFormat(uiLang));

  const ch = $derived(data.chapter);
  const quests = $derived(data.quests ?? []);
  const speakers = $derived(data.speakers ?? []);
  const activities = $derived(data.activities ?? []);
  const filteredSpeakers = $derived(speakers.filter((sp) => matchesSpeakerQuery(sp, speakerQuery)));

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
        <Link
          href={buildDialogueIndexUrl({ channel, tab: "chapters", locale })}
          class="hover:text-primary hover:underline"
        >
          {t.dialogue.chapterPage.breadcrumbRoot}
        </Link>
        <ChevronRight class="size-3.5" aria-hidden="true" />
        <Link
          href={buildDialogueIndexUrl({
            channel,
            tab: "chapters",
            locale,
            quest_family: ch.quest_family,
          })}
          class="hover:text-primary hover:underline"
        >
          {getQuestFamilyLabel(ch.quest_family, t)}
        </Link>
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
          </div>
        </div>

        <div class="flex flex-wrap items-center gap-2">
          <div
            role="group"
            aria-label={t.search.dataLocaleLabel}
            class="inline-flex items-center gap-0.5 rounded-lg border border-border bg-surface-subtle p-0.5"
          >
            {#each supported_locales as loc (loc)}
              <button
                type="button"
                aria-pressed={locale === loc}
                onclick={() => switchLocale(loc)}
                class={cn(
                  "inline-flex h-7 items-center rounded-md px-2.5 font-mono text-xs transition-colors",
                  locale === loc
                    ? "bg-primary font-semibold text-primary-foreground"
                    : "text-muted-foreground hover:bg-muted hover:text-foreground",
                )}
              >
                <span lang="en">{loc}</span>
              </button>
            {/each}
          </div>

          <Link
            href={chapterSearchUrl}
            class="inline-flex h-8 items-center gap-1.5 rounded-lg border border-border bg-card px-3 text-xs font-medium text-foreground transition-colors hover:border-primary/50 hover:bg-surface-subtle"
          >
            <Search class="size-3.5" aria-hidden="true" />
            <span>{t.dialogue.chapterPage.searchInChapter}</span>
          </Link>
        </div>
      </div>

      {#if activities.length > 0}
        <div class="flex flex-wrap items-center gap-2 pt-1 text-xs">
          <span class="font-medium text-muted-foreground">
            {t.dialogue.chapterPage.linkedActivities}{uiLang === "zh-Hans" ? "：" : ":"}
          </span>
          {#each activities as act (act.activity_id)}
            <Link
              href={buildDialogueActivityUrl(act.activity_id, locale, channel)}
              class="inline-flex items-center gap-1.5 rounded-full border border-border bg-surface-subtle px-2.5 py-0.5 font-medium text-foreground hover:border-primary/50 hover:text-primary"
            >
              <Calendar class="size-3" aria-hidden="true" />
              <span lang={act.title ? dataLang : undefined}>
                {act.title ||
                  formatMessage(t.dialogue.browse.untitledActivity, { id: act.activity_id })}
              </span>
            </Link>
          {/each}
        </div>
      {/if}
    </div>

    <div class="grid gap-6 lg:grid-cols-[minmax(0,1fr)_20rem]">
      <section class="flex flex-col gap-3">
        <h2 class="text-base font-semibold tracking-tight">
          {t.dialogue.chapterPage.questsSection}
        </h2>

        <div
          class="flex flex-col divide-y divide-border-subtle overflow-hidden rounded-xl border border-border bg-card"
        >
          {#each quests as q, idx (q.collection_id)}
            <div
              class="flex flex-col gap-2 px-4 py-3.5 transition-colors hover:bg-surface-subtle/60 sm:flex-row sm:items-center sm:justify-between"
            >
              <div class="flex min-w-0 flex-col gap-1">
                <div class="flex flex-wrap items-center gap-2">
                  <span class="font-mono text-xs text-muted-foreground">{idx + 1}.</span>
                  <Link
                    href={buildDialogueCollectionUrl(q.collection_id, { channel, locale })}
                    class="text-sm font-semibold text-foreground hover:text-primary hover:underline"
                  >
                    <span lang={dataLang}>
                      {q.title ||
                        formatMessage(t.dialogue.browse.untitledCollection, {
                          id: q.collection_id,
                        })}
                    </span>
                  </Link>
                  <code lang="en" class="font-mono text-[11px] text-muted-foreground">
                    {q.collection_id}
                  </code>
                </div>
                {#if q.desc}
                  <p lang={dataLang} class="line-clamp-2 text-xs text-muted-foreground">
                    {q.desc}
                  </p>
                {/if}
                {#if q.quest_tag}
                  <div>
                    <Link
                      href={buildDialogueTagUrl(q.quest_tag, locale, channel)}
                      class="inline-flex items-center gap-1 rounded-full border border-border-subtle bg-surface-subtle px-2 py-px text-[11px] text-muted-foreground hover:border-primary/40 hover:text-primary"
                    >
                      <Tag class="size-3" aria-hidden="true" />
                      <span>{getQuestTagLabel(q.quest_tag, t)}</span>
                      <span lang="en" class="font-mono text-[10px] opacity-75">{q.quest_tag}</span>
                    </Link>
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
                {#if (q.subtitle_count ?? 0) > 0}
                  <span
                    class="rounded-full border border-border-subtle bg-surface-subtle px-2 py-px text-[11px]"
                  >
                    {formatMessage(t.dialogue.browse.subtitlesCount, {
                      count: numberFormatter.format(q.subtitle_count ?? 0),
                    })}
                  </span>
                {/if}
                <Link
                  href={buildDialogueCollectionUrl(q.collection_id, { channel, locale })}
                  aria-label={q.title || q.collection_id}
                  class="inline-flex size-7 items-center justify-center rounded-md border border-border-subtle bg-card text-muted-foreground hover:border-primary/50 hover:text-primary"
                >
                  <ArrowRight class="size-3.5" aria-hidden="true" />
                </Link>
              </div>
            </div>
          {/each}
        </div>
      </section>

      <aside class="flex flex-col gap-3 rounded-xl border border-border bg-card p-4">
        <div class="flex items-center gap-2">
          <Users class="size-4 text-primary" aria-hidden="true" />
          <h2 class="text-sm font-semibold">
            {formatMessage(t.dialogue.chapterPage.speakersSection, {
              count: numberFormatter.format(speakers.length),
            })}
          </h2>
        </div>

        <div class="relative flex items-center">
          <Search
            class="pointer-events-none absolute left-2.5 size-3.5 text-muted-foreground"
            aria-hidden="true"
          />
          <input
            type="search"
            bind:value={speakerQuery}
            aria-label={t.dialogue.reader.filterSpeakersPlaceholder}
            placeholder={t.dialogue.reader.filterSpeakersPlaceholder}
            class="h-8 w-full rounded-md border border-input bg-background pr-7 pl-8 text-xs text-foreground outline-none placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/40"
          />
          {#if speakerQuery.length > 0}
            <button
              type="button"
              onclick={() => {
                speakerQuery = "";
              }}
              aria-label={t.controls.clearInput}
              class="absolute right-1.5 inline-flex size-5 items-center justify-center rounded-sm text-muted-foreground hover:bg-muted hover:text-foreground"
            >
              <X class="size-3" aria-hidden="true" />
            </button>
          {/if}
        </div>

        <ul class="flex max-h-[32rem] flex-col gap-1 overflow-y-auto">
          {#each filteredSpeakers as sp (sp.name)}
            {@const isFallback = Boolean(sp.is_metadata_fallback)}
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
              {@const overrides = sp.override_variants ?? []}
              {@const titles = sp.title_variants ?? []}
              <li>
                <Link
                  href={buildTextSearchUrl(
                    createDefaultSearchState({
                      channel,
                      locale,
                      chapter_id: ch.chapter_id,
                      speaker_name: sp.name,
                    }),
                  )}
                  class="group flex flex-col gap-0.5 rounded-lg px-2.5 py-1.5 transition-colors hover:bg-surface-subtle"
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
                </Link>
              </li>
            {/if}
          {/each}
        </ul>
      </aside>
    </div>
  </div>
</AppShell>
