<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import ArrowRight from "@lucide/svelte/icons/arrow-right";
  import BookOpen from "@lucide/svelte/icons/book-open";
  import EyeOff from "@lucide/svelte/icons/eye-off";
  import ListChecks from "@lucide/svelte/icons/list-checks";
  import MessagesSquare from "@lucide/svelte/icons/messages-square";
  import Search from "@lucide/svelte/icons/search";
  import type { Component } from "svelte";

  import AppShell from "@/components/AppShell.svelte";
  import { localeToHtmlLang } from "@/components/dialogue/dialogue-ui.ts";
  import DialogueQuestList from "@/components/dialogue/DialogueQuestList.svelte";
  import {
    AppLink,
    BreadcrumbNav,
    EmptyState,
    LocaleSwitcher,
    StatusBadge,
  } from "@/components/shared";
  import { Badge } from "@/components/ui/badge";
  import type { DialogueActivityPageProps } from "@/generated/types";
  import * as dlgUrl from "@/lib/dialogue-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import {
    buildTextSearchUrl,
    createDefaultSearchState,
    type Channel,
    type Locale,
  } from "@/lib/search-url.ts";

  type IconComp = Component<{ class?: string; "aria-hidden"?: "true" | boolean }>;

  let p: DialogueActivityPageProps = $props();
  const a = $derived(p.activity);
  const dataLang = $derived(localeToHtmlLang(p.locale));
  const bt = $derived(i18n.t.dialogue.browse);
  const ap = $derived(i18n.t.dialogue.activityPage);
  const chapters = $derived(a.chapters ?? []);
  const quests = $derived(a.quests ?? []);
  const directTalks = $derived(a.direct_talks ?? null);
  const heading = $derived(a.title || i18n.fmt(bt.untitledActivity, { id: a.activity_id }));

  const idxHref = (tab: "chapters" | "events") =>
    dlgUrl.buildDialogueIndexUrl({ channel: p.channel, locale: p.locale, tab });
  const navigate = (locale: Locale, channel: Channel) => {
    if (locale !== p.locale || channel !== p.channel) {
      router.get(dlgUrl.buildDialogueActivityUrl(a.activity_id, locale, channel));
    }
  };
</script>

{#snippet sectionHead(Icon: IconComp, title: string)}
  <h2 class="flex items-center gap-2 text-base font-semibold tracking-tight">
    <Icon class="size-4 text-primary" aria-hidden="true" />
    <span>{title}</span>
  </h2>
{/snippet}

{#snippet redactedBadge(count?: number)}
  {#if (count ?? 0) > 0}
    <StatusBadge tone="warn">
      <EyeOff class="size-3 shrink-0" aria-hidden="true" />
      <span>{i18n.count(bt.redactedLinesCount, count ?? 0)}</span>
    </StatusBadge>
  {/if}
{/snippet}

<svelte:head>
  <title>{heading} — {i18n.t.dialogue.pageTitle} — {i18n.t.siteName}</title>
</svelte:head>

<AppShell
  bundle={p.bundle}
  channel={p.channel}
  locale={p.locale}
  activeNav="dialogue"
  requiresDialogue
  onChannelSwitch={(next) => navigate(p.locale, next)}
>
  <div class="flex flex-col gap-6">
    <div class="flex flex-col gap-3 border-b border-border pb-4">
      <BreadcrumbNav
        items={[
          { label: i18n.t.dialogue.chapterPage.breadcrumbRoot, href: idxHref("chapters") },
          { label: i18n.t.dialogue.tabs.events, href: idxHref("events") },
        ]}
      />
      <div class="flex flex-wrap items-start justify-between gap-3">
        <div class="flex flex-col gap-1">
          <code lang="en" class="font-mono text-xs text-muted-foreground">
            activity:{a.activity_id}
          </code>
          <h1 lang={a.title ? dataLang : undefined} class="text-xl font-semibold tracking-tight">
            {heading}
          </h1>
        </div>
        <div class="flex flex-wrap items-center gap-2">
          <LocaleSwitcher
            locales={p.supported_locales}
            value={p.locale}
            onSelect={(next) => navigate(next, p.channel)}
          />
          <AppLink
            href={buildTextSearchUrl(
              createDefaultSearchState({
                channel: p.channel,
                locale: p.locale,
                activity_id: a.activity_id,
              }),
            )}
            class="archival-action h-8 gap-1.5 rounded-lg px-3 hover:bg-surface-subtle hover:text-foreground"
          >
            <Search class="size-3.5" aria-hidden="true" />
            <span>{ap.searchInActivity}</span>
          </AppLink>
        </div>
      </div>
    </div>

    {#if !chapters.length && !quests.length && directTalks === null}
      <EmptyState message={ap.emptyActivity} />
    {/if}

    {#if chapters.length > 0}
      <section class="flex flex-col gap-3">
        {@render sectionHead(BookOpen, ap.chaptersSection)}
        <div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {#each chapters as ch (ch.chapter_id)}
            <AppLink
              href={dlgUrl.buildDialogueChapterUrl(ch.chapter_id, p.locale, p.channel)}
              class="archival-card group flex flex-col justify-between gap-2.5 p-4 transition-colors hover:border-primary/50 hover:bg-surface-subtle"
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
                  {ch.title || i18n.fmt(bt.untitledChapter, { id: ch.chapter_id })}
                </h3>
              </div>
              <div class="flex items-center justify-between gap-2 text-xs text-muted-foreground">
                <div class="flex flex-wrap items-center gap-2">
                  <span>
                    {i18n.count(bt.questsCount, ch.quest_count ?? 0)} · {i18n.count(
                      bt.linesCount,
                      ch.line_count ?? 0,
                    )}
                  </span>
                  {@render redactedBadge(ch.redacted_line_count)}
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
        {@render sectionHead(ListChecks, ap.questsSection)}
        <DialogueQuestList {quests} channel={p.channel} locale={p.locale} showFamily />
      </section>
    {/if}

    {#if directTalks !== null}
      <section class="flex flex-col gap-3">
        {@render sectionHead(MessagesSquare, ap.directTalksSection)}
        <AppLink
          href={dlgUrl.buildDialogueCollectionUrl(directTalks.collection_id, {
            channel: p.channel,
            locale: p.locale,
          })}
          class="archival-card group flex flex-wrap items-center justify-between gap-3 p-4 transition-colors hover:border-primary/50 hover:bg-surface-subtle"
        >
          <div class="flex flex-col gap-1">
            <div class="flex items-center gap-2">
              <Badge variant="secondary">
                {dlgUrl.getCollectionKindLabel("activity_talk", i18n.t)}
              </Badge>
              <code lang="en" class="font-mono text-xs text-muted-foreground">
                {directTalks.collection_id}
              </code>
            </div>
            <span
              lang={directTalks.title || a.title ? dataLang : undefined}
              class="text-sm font-semibold text-foreground group-hover:text-primary"
            >
              {directTalks.title || heading}
            </span>
          </div>
          <div class="flex flex-wrap items-center gap-2.5 text-xs text-muted-foreground">
            <span>
              {i18n.count(bt.conversationsCount, directTalks.conversation_count ?? 0)} · {i18n.count(
                bt.linesCount,
                directTalks.line_count ?? 0,
              )}
            </span>
            {@render redactedBadge(directTalks.redacted_line_count)}
            <ArrowRight class="size-3.5 shrink-0 group-hover:text-primary" aria-hidden="true" />
          </div>
        </AppLink>
      </section>
    {/if}
  </div>
</AppShell>
