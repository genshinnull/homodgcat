<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import ArrowRight from "@lucide/svelte/icons/arrow-right";
  import BookOpen from "@lucide/svelte/icons/book-open";
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import EyeOff from "@lucide/svelte/icons/eye-off";
  import ListChecks from "@lucide/svelte/icons/list-checks";
  import MessagesSquare from "@lucide/svelte/icons/messages-square";
  import Search from "@lucide/svelte/icons/search";

  import AppShell from "@/components/AppShell.svelte";
  import { AppLink, LocaleSwitcher } from "@/components/shared";
  import { Badge } from "@/components/ui/badge";
  import type { DialogueActivityPageProps } from "@/generated/types";
  import {
    buildDialogueActivityUrl,
    buildDialogueChapterUrl,
    buildDialogueCollectionUrl,
    buildDialogueIndexUrl,
    getCollectionKindLabel,
  } from "@/lib/dialogue-url.ts";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import {
    buildTextSearchUrl,
    createDefaultSearchState,
    type Channel,
    type Locale,
  } from "@/lib/search-url.ts";

  let { bundle, supported_locales, channel, locale, activity }: DialogueActivityPageProps =
    $props();

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const dataLang = $derived(locale === "CHS" ? "zh-Hans" : "en");
  const numberFormatter = $derived(new Intl.NumberFormat(uiLang));

  const chapters = $derived(activity.chapters ?? []);
  const quests = $derived(activity.quests ?? []);
  const directTalks = $derived(activity.direct_talks ?? null);
  const heading = $derived(
    activity.title ||
      formatMessage(t.dialogue.browse.untitledActivity, { id: activity.activity_id }),
  );

  const activitySearchUrl = $derived(
    buildTextSearchUrl(
      createDefaultSearchState({
        channel,
        locale,
        activity_id: activity.activity_id,
      }),
    ),
  );

  function switchLocale(next: Locale): void {
    if (next !== locale) {
      router.get(buildDialogueActivityUrl(activity.activity_id, next, channel));
    }
  }

  function switchChannel(next: Channel): void {
    if (next !== channel) {
      router.get(buildDialogueActivityUrl(activity.activity_id, locale, next));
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
        class="flex items-center gap-1.5 text-xs text-muted-foreground"
      >
        <AppLink
          href={buildDialogueIndexUrl({ channel, tab: "chapters", locale })}
          class="hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
        >
          {t.dialogue.chapterPage.breadcrumbRoot}
        </AppLink>
        <ChevronRight class="size-3.5" aria-hidden="true" />
        <AppLink
          href={buildDialogueIndexUrl({ channel, tab: "events", locale })}
          class="hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
        >
          {t.dialogue.tabs.events}
        </AppLink>
      </nav>

      <div class="flex flex-wrap items-start justify-between gap-3">
        <div class="flex flex-col gap-1">
          <code lang="en" class="font-mono text-xs text-muted-foreground">
            activity:{activity.activity_id}
          </code>
          <h1
            lang={activity.title ? dataLang : undefined}
            class="text-xl font-semibold tracking-tight"
          >
            {heading}
          </h1>
        </div>

        <div class="flex flex-wrap items-center gap-2">
          <LocaleSwitcher locales={supported_locales} value={locale} onSelect={switchLocale} />

          <AppLink
            href={activitySearchUrl}
            class="inline-flex h-8 items-center gap-1.5 rounded-lg border border-border bg-card px-3 text-xs font-medium text-foreground transition-colors hover:border-primary/50 hover:bg-surface-subtle focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
          >
            <Search class="size-3.5" aria-hidden="true" />
            <span>{t.dialogue.activityPage.searchInActivity}</span>
          </AppLink>
        </div>
      </div>
    </div>

    {#if chapters.length === 0 && quests.length === 0 && directTalks === null}
      <div
        class="rounded-xl border border-dashed border-border bg-card/50 px-6 py-10 text-center text-sm text-muted-foreground"
      >
        {t.dialogue.activityPage.emptyActivity}
      </div>
    {/if}

    {#if chapters.length > 0}
      <section class="flex flex-col gap-3">
        <h2 class="flex items-center gap-2 text-base font-semibold tracking-tight">
          <BookOpen class="size-4 text-primary" aria-hidden="true" />
          <span>{t.dialogue.activityPage.chaptersSection}</span>
        </h2>
        <div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {#each chapters as ch (ch.chapter_id)}
            <AppLink
              href={buildDialogueChapterUrl(ch.chapter_id, locale, channel)}
              class="group flex flex-col justify-between gap-2.5 rounded-xl border border-border bg-card p-4 transition-colors hover:border-primary/50 hover:bg-surface-subtle focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
            >
              <div class="flex flex-col gap-1">
                <Badge variant="secondary" class="w-fit font-mono" lang="en">
                  {ch.quest_family}
                </Badge>
                {#if ch.num}
                  <span lang={dataLang} class="text-xs text-muted-foreground">{ch.num}</span>
                {/if}
                <h3
                  lang={ch.title ? dataLang : undefined}
                  class="text-sm font-semibold text-foreground group-hover:text-primary"
                >
                  {ch.title ||
                    formatMessage(t.dialogue.browse.untitledChapter, { id: ch.chapter_id })}
                </h3>
              </div>
              <div class="flex items-center justify-between gap-2 text-xs text-muted-foreground">
                <div class="flex flex-wrap items-center gap-2">
                  <span>
                    {formatMessage(t.dialogue.browse.questsCount, {
                      count: numberFormatter.format(ch.quest_count ?? 0),
                    })}
                    ·
                    {formatMessage(t.dialogue.browse.linesCount, {
                      count: numberFormatter.format(ch.line_count ?? 0),
                    })}
                  </span>
                  {#if (ch.redacted_line_count ?? 0) > 0}
                    <span
                      class="inline-flex items-center gap-1 rounded-full border border-warning-border bg-warning px-1.5 py-px text-[11px] font-medium text-warning-foreground tabular-nums"
                    >
                      <EyeOff class="size-2.5 shrink-0" aria-hidden="true" />
                      <span>
                        {formatMessage(t.dialogue.browse.redactedLinesCount, {
                          count: numberFormatter.format(ch.redacted_line_count ?? 0),
                        })}
                      </span>
                    </span>
                  {/if}
                </div>
                <ArrowRight class="size-3.5 shrink-0 group-hover:text-primary" aria-hidden="true" />
              </div>
            </AppLink>
          {/each}
        </div>
      </section>
    {/if}

    {#if quests.length > 0}
      <section class="flex flex-col gap-3">
        <h2 class="flex items-center gap-2 text-base font-semibold tracking-tight">
          <ListChecks class="size-4 text-primary" aria-hidden="true" />
          <span>{t.dialogue.activityPage.questsSection}</span>
        </h2>
        <div
          class="flex flex-col divide-y divide-border-subtle overflow-hidden rounded-xl border border-border bg-card"
        >
          {#each quests as q (q.collection_id)}
            <AppLink
              href={buildDialogueCollectionUrl(q.collection_id, { channel, locale })}
              class="group flex flex-wrap items-center justify-between gap-2 px-4 py-3 transition-colors hover:bg-surface-subtle focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring"
            >
              <div class="flex min-w-0 flex-wrap items-center gap-2">
                {#if q.quest_family}
                  <Badge variant="secondary" class="font-mono" lang="en">
                    {q.quest_family}
                  </Badge>
                {/if}
                <span
                  lang={q.title ? dataLang : undefined}
                  class="text-sm font-semibold text-foreground group-hover:text-primary"
                >
                  {q.title ||
                    formatMessage(t.dialogue.browse.untitledCollection, {
                      id: q.collection_id,
                    })}
                </span>
                <code lang="en" class="font-mono text-[11px] text-muted-foreground">
                  {q.collection_id}
                </code>
              </div>
              <span class="inline-flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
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
                <ArrowRight class="size-3.5 shrink-0 group-hover:text-primary" aria-hidden="true" />
              </span>
            </AppLink>
          {/each}
        </div>
      </section>
    {/if}

    {#if directTalks !== null}
      <section class="flex flex-col gap-3">
        <h2 class="flex items-center gap-2 text-base font-semibold tracking-tight">
          <MessagesSquare class="size-4 text-primary" aria-hidden="true" />
          <span>{t.dialogue.activityPage.directTalksSection}</span>
        </h2>
        <AppLink
          href={buildDialogueCollectionUrl(directTalks.collection_id, { channel, locale })}
          class="group flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border bg-card p-4 transition-colors hover:border-primary/50 hover:bg-surface-subtle focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        >
          <div class="flex flex-col gap-1">
            <div class="flex items-center gap-2">
              <Badge variant="secondary">{getCollectionKindLabel("activity_talk", t)}</Badge>
              <code lang="en" class="font-mono text-xs text-muted-foreground">
                {directTalks.collection_id}
              </code>
            </div>
            <span
              lang={directTalks.title || activity.title ? dataLang : undefined}
              class="text-sm font-semibold text-foreground group-hover:text-primary"
            >
              {directTalks.title || heading}
            </span>
          </div>
          <div class="flex flex-wrap items-center gap-2.5 text-xs text-muted-foreground">
            <span>
              {formatMessage(t.dialogue.browse.conversationsCount, {
                count: numberFormatter.format(directTalks.conversation_count ?? 0),
              })}
              ·
              {formatMessage(t.dialogue.browse.linesCount, {
                count: numberFormatter.format(directTalks.line_count ?? 0),
              })}
            </span>
            {#if (directTalks.redacted_line_count ?? 0) > 0}
              <span
                class="inline-flex items-center gap-1 rounded-full border border-warning-border bg-warning px-2 py-px text-[11px] font-medium text-warning-foreground tabular-nums"
              >
                <EyeOff class="size-3 shrink-0" aria-hidden="true" />
                <span>
                  {formatMessage(t.dialogue.browse.redactedLinesCount, {
                    count: numberFormatter.format(directTalks.redacted_line_count ?? 0),
                  })}
                </span>
              </span>
            {/if}
            <ArrowRight class="size-3.5 shrink-0 group-hover:text-primary" aria-hidden="true" />
          </div>
        </AppLink>
      </section>
    {/if}
  </div>
</AppShell>
