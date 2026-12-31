<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import type { Component } from "svelte";

  import AppShell from "@/components/AppShell.svelte";
  import { localeToHtmlLang, redactedBadges } from "@/components/dialogue/dialogue-ui.svelte";
  import DialogueQuestList from "@/components/dialogue/DialogueQuestList.svelte";
  import {
    AppLink,
    breadcrumbs,
    emptyState,
    localeSwitcher,
    statusBadge,
  } from "@/components/shared";
  import * as Ic from "@/components/shared/icons.ts";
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
  const toVer = $derived(p.channel === "BETA" ? p.bundle.latest_beta : p.bundle.latest_rel);
  const bt = $derived(i18n.t.dialogue.browse);
  const chapters = $derived(a.chapters ?? []);
  const quests = $derived(a.quests ?? []);
  const directTalks = $derived(a.direct_talks ?? null);
  const heading = $derived(a.title || i18n.fmt(bt.untitledActivity, { id: a.activity_id }));
  const idxHref = (tab: "chapters" | "events") =>
    dlgUrl.buildDialogueIndexUrl({ channel: p.channel, locale: p.locale, tab });
  const nav = (locale: Locale, channel: Channel) =>
    (locale !== p.locale || channel !== p.channel) &&
    router.get(dlgUrl.buildDialogueActivityUrl(a.activity_id, locale, channel));
</script>

{#snippet sectionHead(Icon: IconComp, title: string)}
  <h2 class="ui-h2 flex items-center gap-2">
    <Icon class="size-4 text-primary" /><span>{title}</span>
  </h2>
{/snippet}

<svelte:head>
  <title>{heading} — {i18n.t.common.dialogueBrowser} — {i18n.t.siteName}</title>
</svelte:head>

<AppShell
  bundle={p.bundle}
  channel={p.channel}
  locale={p.locale}
  activeNav="dialogue"
  requiresDialogue
  onChannelSwitch={(next) => nav(p.locale, next)}
>
  <div class="flex flex-col gap-6">
    <div class="ui-page-hdr">
      {@render breadcrumbs([
        { label: i18n.t.nav.dialogue, href: idxHref("chapters") },
        { label: i18n.t.dialogue.tabs.events, href: idxHref("events") },
      ])}
      <div class="flex flex-wrap items-start justify-between gap-3">
        <div class="ui-stack-xs">
          <div class="ui-row-sm">
            <code lang="en" class="ui-meta">activity:{a.activity_id}</code>
            {@render statusBadge(a.changelog_status, { size: "md", version: toVer })}
          </div>
          <h1 lang={a.title ? dataLang : undefined} class="ui-h1">{heading}</h1>
        </div>
        <div class="ui-row">
          {@render localeSwitcher(p.locale, (next) => nav(next, p.channel), p.supported_locales)}
          <AppLink
            href={buildTextSearchUrl(
              createDefaultSearchState({
                channel: p.channel,
                locale: p.locale,
                activity_id: a.activity_id,
              }),
            )}
            class="ui-btn px-3 hover:border-primary/50 hover:bg-surface-subtle"
          >
            <Ic.Search class="size-3.5" />{i18n.t.dialogue.reader.searchInCollection}
          </AppLink>
        </div>
      </div>
    </div>
    {#if !chapters.length && !quests.length && directTalks === null}
      {@render emptyState({ message: bt.emptyActivity })}
    {/if}
    {#if chapters.length > 0}
      <section class="flex flex-col gap-3">
        {@render sectionHead(Ic.BookOpen, bt.activityChaptersSection)}
        <div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {#each chapters as ch (ch.chapter_id)}
            <AppLink
              href={dlgUrl.buildDialogueChapterUrl(ch.chapter_id, p.locale, p.channel)}
              class="ui-link-card group gap-2.5"
            >
              <div class="ui-stack-xs">
                <div class="ui-row-sm">
                  <span class="ui-badge font-mono" data-tone="sec" data-size="md" lang="en">
                    {ch.quest_family}
                  </span>
                  {@render statusBadge(ch.changelog_status)}
                </div>
                {#if ch.num}<span lang={dataLang} class="text-xs text-muted-foreground">
                    {ch.num}
                  </span>{/if}
                <h3
                  lang={ch.title ? dataLang : undefined}
                  class="text-sm font-semibold text-foreground group-hover:text-primary"
                >
                  {ch.title || i18n.fmt(bt.untitledChapter, { id: ch.chapter_id })}
                </h3>
              </div>
              <div class="ui-between text-xs text-muted-foreground">
                <div class="ui-row">
                  <span>
                    {i18n.count(bt.questsCount, ch.quest_count ?? 0)} · {i18n.count(
                      i18n.t.search.filters.speakerLines,
                      ch.line_count ?? 0,
                    )}
                  </span>
                  {@render redactedBadges(ch.redacted_line_count)}
                </div>
                <Ic.ArrowRight class="size-3.5 shrink-0 group-hover:text-primary" />
              </div>
            </AppLink>
          {/each}
        </div>
      </section>
    {/if}
    {#if quests.length > 0}
      <section class="flex flex-col gap-3">
        {@render sectionHead(Ic.ListChecks, i18n.t.dialogue.families.EQ)}
        <DialogueQuestList {quests} channel={p.channel} locale={p.locale} showFamily />
      </section>
    {/if}
    {#if directTalks !== null}
      <section class="flex flex-col gap-3">
        {@render sectionHead(Ic.MessagesSquare, i18n.t.dialogue.collectionKinds.activity_talk)}
        <AppLink
          href={dlgUrl.buildDialogueCollectionUrl(directTalks.collection_id, {
            channel: p.channel,
            locale: p.locale,
          })}
          class="ui-link-card group flex-row flex-wrap items-center gap-3"
        >
          <div class="ui-stack-xs">
            <div class="ui-row">
              <span class="ui-badge" data-tone="sec" data-size="md">
                {dlgUrl.getCollectionKindLabel("activity_talk", i18n.t)}
              </span>
              <code lang="en" class="ui-meta">{directTalks.collection_id}</code>
              {@render statusBadge(directTalks.changelog_status)}
            </div>
            <span
              lang={directTalks.title || a.title ? dataLang : undefined}
              class="text-sm font-semibold text-foreground group-hover:text-primary"
            >
              {directTalks.title || heading}
            </span>
          </div>
          <div class="ui-row gap-2.5 text-xs text-muted-foreground">
            <span>
              {i18n.count(bt.conversationsCount, directTalks.conversation_count ?? 0)} · {i18n.count(
                i18n.t.search.filters.speakerLines,
                directTalks.line_count ?? 0,
              )}
            </span>
            {@render redactedBadges(directTalks.redacted_line_count)}
            <Ic.ArrowRight class="size-3.5 shrink-0 group-hover:text-primary" />
          </div>
        </AppLink>
      </section>
    {/if}
  </div>
</AppShell>
