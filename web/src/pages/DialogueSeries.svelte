<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import Calendar from "@lucide/svelte/icons/calendar";
  import EyeOff from "@lucide/svelte/icons/eye-off";
  import Layers from "@lucide/svelte/icons/layers";
  import Volume2 from "@lucide/svelte/icons/volume-2";

  import AppShell from "@/components/AppShell.svelte";
  import { localeToHtmlLang } from "@/components/dialogue/dialogue-ui.ts";
  import DialogueCastSidebar from "@/components/dialogue/DialogueCastSidebar.svelte";
  import DialogueQuestList from "@/components/dialogue/DialogueQuestList.svelte";
  import { AppLink, BreadcrumbNav, LocaleSwitcher, StatusBadge } from "@/components/shared";
  import { Badge } from "@/components/ui/badge";
  import type { DialogueSeriesPageProps, RedactedVoiceCueView } from "@/generated/types";
  import { voiceCueKey } from "@/lib/dialogue-script.ts";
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
  const bt = $derived(i18n.t.dialogue.browse);
  const heading = $derived(s.title?.trim() || i18n.fmt(bt.untitledSeries, { id: s.series_id }));
  const stats = $derived(
    [
      i18n.count(bt.questsCount, s.quest_count ?? quests.length),
      (s.chapter_count ?? 0) > 0 && i18n.count(bt.chaptersCount, s.chapter_count ?? 0),
      i18n.count(bt.conversationsCount, s.conversation_count ?? 0),
      i18n.count(bt.linesCount, s.line_count ?? 0),
    ]
      .filter(Boolean)
      .join(" · "),
  );

  const resolveCueCollectionId = (cue: RedactedVoiceCueView): string | null => {
    const k = voiceCueKey(cue);
    const hits = quests.filter((q) => q.redacted_voice_cues?.some((c) => voiceCueKey(c) === k));
    return (
      hits.find((q) => (q.line_count ?? 0) === 0)?.collection_id ??
      hits[0]?.collection_id ??
      quests[0]?.collection_id ??
      null
    );
  };

  const idxHref = (extra: Parameters<typeof dlgUrl.buildDialogueIndexUrl>[0]) =>
    dlgUrl.buildDialogueIndexUrl({ channel: p.channel, locale: p.locale, ...extra });
  const navigate = (locale: Locale, channel: Channel) => {
    if (locale !== p.locale || channel !== p.channel) {
      router.get(dlgUrl.buildDialogueSeriesUrl(s.series_id, locale, channel));
    }
  };
</script>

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
          { label: i18n.t.dialogue.chapterPage.breadcrumbRoot, href: idxHref({ tab: "chapters" }) },
          {
            label: i18n.t.dialogue.seriesPage.breadcrumbSeries,
            href: idxHref({ tab: "quests", quests_view: "series" }),
          },
        ]}
      />
      <div class="flex flex-wrap items-start justify-between gap-3">
        <div class="flex min-w-0 flex-col gap-1.5">
          <div class="flex flex-wrap items-center gap-1.5">
            <Layers class="size-4 text-primary" aria-hidden="true" />
            {#each s.quest_families ?? [] as fam (fam)}
              <Badge variant="secondary" class="font-mono" lang="en">{fam}</Badge>
            {/each}
            <code lang="en" class="font-mono text-xs text-muted-foreground">
              series:{s.series_id}
            </code>
          </div>
          <h1
            lang={s.title?.trim() ? dataLang : undefined}
            class="text-xl font-semibold tracking-tight"
          >
            {heading}
          </h1>
          <div class="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
            <span>{stats}</span>
            {#if (s.redacted_line_count ?? 0) > 0}
              <StatusBadge tone="warn">
                <EyeOff class="size-3 shrink-0" aria-hidden="true" />
                <span>{i18n.count(bt.redactedLinesCount, s.redacted_line_count ?? 0)}</span>
              </StatusBadge>
            {/if}
            {#if (s.redacted_voiced_line_count ?? 0) > 0}
              <StatusBadge tone="primary">
                <Volume2 class="size-3 shrink-0" aria-hidden="true" />
                <span>
                  {i18n.count(
                    i18n.t.dialogue.redacted.voicedSummaryBadge,
                    s.redacted_voiced_line_count ?? 0,
                  )}
                </span>
              </StatusBadge>
            {/if}
          </div>
        </div>
        <LocaleSwitcher
          locales={p.supported_locales}
          value={p.locale}
          onSelect={(next) => navigate(next, p.channel)}
        />
      </div>

      {#if (p.series.activities?.length ?? 0) > 0}
        <div class="flex flex-wrap items-center gap-2 pt-1 text-xs">
          <span class="font-medium text-muted-foreground">
            {i18n.t.dialogue.chapterPage.linkedActivities}{i18n.lang === "zh-Hans" ? "：" : ":"}
          </span>
          {#each p.series.activities ?? [] as act (act.activity_id)}
            <AppLink
              href={dlgUrl.buildDialogueActivityUrl(act.activity_id, p.locale, p.channel)}
              class="archival-pill gap-1.5 border-border px-2.5 py-0.5 text-xs font-medium text-foreground"
            >
              <Calendar class="size-3" aria-hidden="true" />
              <span lang={act.title ? dataLang : undefined}>
                {act.title || i18n.fmt(bt.untitledActivity, { id: act.activity_id })}
              </span>
            </AppLink>
          {/each}
        </div>
      {/if}
    </div>

    <div class="grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_20rem]">
      <section class="flex flex-col gap-3">
        <h2 class="text-base font-semibold tracking-tight">
          {i18n.count(i18n.t.dialogue.seriesPage.questsSection, quests.length)}
        </h2>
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
        {resolveCueCollectionId}
        showSecondaryVoiceCues
      />
    </div>
  </div>
</AppShell>
