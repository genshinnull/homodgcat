<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import Layers from "@lucide/svelte/icons/layers";

  import AppShell from "@/components/AppShell.svelte";
  import { localeToHtmlLang, redactedBadges } from "@/components/dialogue/dialogue-ui.svelte";
  import DialogueCastSidebar from "@/components/dialogue/DialogueCastSidebar.svelte";
  import DialogueQuestList from "@/components/dialogue/DialogueQuestList.svelte";
  import { AppLink, breadcrumbs, localeSwitcher, statusBadge } from "@/components/shared";
  import * as Ic from "@/components/shared/icons.ts";
  import type { DialogueSeriesPageProps } from "@/generated/types";
  import * as dlgUrl from "@/lib/dialogue-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import {
    buildTextSearchUrl,
    createDefaultSearchState,
    type Channel,
    type Locale,
  } from "@/lib/search-url.ts";

  let p: DialogueSeriesPageProps = $props();
  const s = $derived(p.series.series);
  const quests = $derived(p.series.quests ?? []);
  const cues = $derived(p.series.redacted_voice_cues ?? []);
  const dataLang = $derived(localeToHtmlLang(p.locale));
  const toVer = $derived(p.channel === "BETA" ? p.bundle.latest_beta : p.bundle.latest_rel);
  const bt = $derived(i18n.t.dialogue.browse);
  const heading = $derived(s.title?.trim() || i18n.fmt(bt.untitledSeries, { id: s.series_id }));
  const stats = $derived(
    [
      i18n.count(bt.questsCount, s.quest_count ?? quests.length),
      (s.chapter_count ?? 0) > 0 && i18n.count(bt.chaptersCount, s.chapter_count ?? 0),
      i18n.count(bt.conversationsCount, s.conversation_count ?? 0),
      i18n.count(i18n.t.search.filters.speakerLines, s.line_count ?? 0),
    ]
      .filter(Boolean)
      .join(" · "),
  );
  const idxHref = (extra: Parameters<typeof dlgUrl.buildDialogueIndexUrl>[0]) =>
    dlgUrl.buildDialogueIndexUrl({ channel: p.channel, locale: p.locale, ...extra });
  const nav = (locale: Locale, channel: Channel) =>
    (locale !== p.locale || channel !== p.channel) &&
    router.get(dlgUrl.buildDialogueSeriesUrl(s.series_id, locale, channel));
</script>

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
        { label: i18n.t.nav.dialogue, href: idxHref({ tab: "chapters" }) },
        {
          label: i18n.t.search.filters.matchKinds.series,
          href: idxHref({ tab: "quests", quests_view: "series" }),
        },
      ])}
      <div class="flex flex-wrap items-start justify-between gap-3">
        <div class="flex min-w-0 flex-col gap-1.5">
          <div class="ui-row-sm">
            <Layers class="size-4 text-primary" />
            {#each s.quest_families ?? [] as fam (fam)}
              <span class="ui-badge font-mono" data-tone="sec" data-size="md" lang="en">{fam}</span>
            {/each}
            <code lang="en" class="ui-meta">series:{s.series_id}</code>
            {@render statusBadge(s.changelog_status, { size: "md", version: toVer })}
          </div>
          <h1 lang={s.title?.trim() ? dataLang : undefined} class="ui-h1">{heading}</h1>
          <div class="ui-row text-xs text-muted-foreground">
            <span>{stats}</span>
            {@render redactedBadges(s.redacted_line_count, s.redacted_voiced_line_count)}
          </div>
        </div>
        {@render localeSwitcher(p.locale, (next) => nav(next, p.channel), p.supported_locales)}
      </div>
      {#if (p.series.activities?.length ?? 0) > 0}
        <div class="ui-row pt-1 text-xs">
          <span class="font-medium text-muted-foreground">
            {i18n.t.dialogue.chapterPage.linkedActivities}{i18n.lang === "zh-Hans" ? "：" : ":"}
          </span>
          {#each p.series.activities ?? [] as act (act.activity_id)}
            <AppLink
              href={dlgUrl.buildDialogueActivityUrl(act.activity_id, p.locale, p.channel)}
              class="archival-pill gap-1.5 border-border px-2.5 py-0.5 text-xs font-medium text-foreground"
            >
              <Ic.Calendar class="size-3" />
              <span lang={act.title ? dataLang : undefined}>
                {act.title || i18n.fmt(bt.untitledActivity, { id: act.activity_id })}
              </span>
              {@render statusBadge(act.changelog_status)}
            </AppLink>
          {/each}
        </div>
      {/if}
    </div>
    <div class="grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_20rem]">
      <section class="flex flex-col gap-3">
        <h2 class="ui-h2">{i18n.count(bt.seriesQuestsSection, quests.length)}</h2>
        <DialogueQuestList
          {quests}
          channel={p.channel}
          locale={p.locale}
          showIndex
          showFamily
          showChapterPill
          showUnchapteredBadge
          showTagPill
          showActivityPill
          showVoiceCues
        />
      </section>
      <DialogueCastSidebar
        channel={p.channel}
        locale={p.locale}
        scopeKey={s.series_id}
        speakers={p.series.speakers ?? []}
        voiceCues={cues}
        isVoiceCuePrimary={(s.line_count ?? 0) === 0 && cues.length > 0}
        speakerSearchHref={(speaker_name) =>
          buildTextSearchUrl(
            createDefaultSearchState({ channel: p.channel, locale: p.locale, speaker_name }),
          )}
        {quests}
        preferZeroLines
        showSecondaryVoiceCues
      />
    </div>
  </div>
</AppShell>
