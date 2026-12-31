<script lang="ts">
  import { router } from "@inertiajs/svelte";

  import AppShell from "@/components/AppShell.svelte";
  import {
    buildChapterLabel,
    localeToHtmlLang,
    redactedBadges,
    seriesPill,
  } from "@/components/dialogue/dialogue-ui.svelte";
  import DialogueCastSidebar from "@/components/dialogue/DialogueCastSidebar.svelte";
  import DialogueQuestList from "@/components/dialogue/DialogueQuestList.svelte";
  import { AppLink, breadcrumbs, localeSwitcher, statusBadge } from "@/components/shared";
  import * as Ic from "@/components/shared/icons.ts";
  import type { DialogueChapterPageProps } from "@/generated/types";
  import * as dlgUrl from "@/lib/dialogue-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import {
    buildTextSearchUrl,
    createDefaultSearchState,
    type Channel,
    type Locale,
  } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  let p: DialogueChapterPageProps = $props();
  const d = $derived(p.chapter);
  const ch = $derived(d.chapter);
  const quests = $derived(d.quests ?? []);
  const cues = $derived(d.redacted_voice_cues ?? []);
  const siblings = $derived(d.sibling_chapters ?? []);
  const dataLang = $derived(localeToHtmlLang(p.locale));
  const toVer = $derived(p.channel === "BETA" ? p.bundle.latest_beta : p.bundle.latest_rel);
  const bt = $derived(i18n.t.dialogue.browse);
  const cp = $derived(i18n.t.dialogue.chapterPage);
  const voicedCount = $derived(d.redacted_voiced_line_count ?? ch.redacted_voiced_line_count ?? 0);
  const styleBadge = $derived(dlgUrl.getKnownChapterStyleBadge(ch.chapter_style, i18n.t));
  const heading = $derived(
    buildChapterLabel(ch.num?.trim(), ch.title?.trim()) ||
      i18n.fmt(bt.untitledChapter, { id: ch.chapter_id }),
  );
  const sibIdx = $derived(siblings.findIndex((s) => s.chapter_id === ch.chapter_id));
  const siblingItems = $derived.by(() => {
    const counts: Record<string, number> = {};
    const bases = siblings.map((s) => buildChapterLabel(s.num?.trim(), s.title?.trim()));
    for (const b of bases) if (b) counts[b] = (counts[b] ?? 0) + 1;
    return siblings.map((s, idx) => {
      const base = bases[idx]!;
      const pq = s.primary_quest_title?.trim() ?? "";
      return {
        id: s.chapter_id,
        label:
          (base && (counts[base] ?? 0) > 1 && pq) ||
          base ||
          pq ||
          i18n.fmt(bt.untitledChapter, { id: s.chapter_id }),
        isCurrent: s.chapter_id === ch.chapter_id,
        changelogStatus: s.changelog_status,
      };
    });
  });
  const chapUrl = (id: number) => dlgUrl.buildDialogueChapterUrl(id, p.locale, p.channel);
  const idxHref = (extra: Parameters<typeof dlgUrl.buildDialogueIndexUrl>[0]) =>
    dlgUrl.buildDialogueIndexUrl({ channel: p.channel, locale: p.locale, ...extra });
  const searchHref = (extra = {}) =>
    buildTextSearchUrl(
      createDefaultSearchState({
        channel: p.channel,
        locale: p.locale,
        chapter_id: ch.chapter_id,
        ...extra,
      }),
    );
  const nav = (locale: Locale, channel: Channel) =>
    (locale !== p.locale || channel !== p.channel) &&
    router.get(dlgUrl.buildDialogueChapterUrl(ch.chapter_id, locale, channel));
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
          label: dlgUrl.getQuestFamilyLabel(ch.quest_family, i18n.t),
          href: idxHref({ tab: "chapters", quest_family: ch.quest_family }),
        },
      ])}
      <div class="flex flex-wrap items-start justify-between gap-3">
        <div class="flex min-w-0 flex-col gap-1.5">
          <div class="ui-row-sm">
            <span class="ui-badge font-mono" data-tone="sec" data-size="md" lang="en">
              {ch.quest_family}
            </span>
            {#if ch.image_title}<span
                class="ui-badge"
                data-tone="outline"
                data-size="md"
                lang={dataLang}
              >
                {ch.image_title}
              </span>{/if}
            {#if styleBadge}<span class="ui-badge" data-tone="outline" data-size="md">
                {styleBadge}
              </span>{/if}
            <code lang="en" class="ui-meta">chapter:{ch.chapter_id}</code>
            {#each d.series_ids ?? [] as sid (sid)}{@render seriesPill(
                sid,
                p.locale,
                p.channel,
              )}{/each}
            {@render statusBadge(ch.changelog_status, { size: "md", version: toVer })}
          </div>
          {#if ch.num}<span lang={dataLang} class="text-sm text-muted-foreground">
              {ch.num}
            </span>{/if}
          <h1 lang={ch.title ? dataLang : undefined} class="ui-h1">
            {ch.title || i18n.fmt(bt.untitledChapter, { id: ch.chapter_id })}
          </h1>
          <div class="ui-row text-xs text-muted-foreground">
            <span>
              {i18n.count(bt.questsCount, ch.quest_count ?? 0)} · {i18n.count(
                bt.conversationsCount,
                ch.conversation_count ?? 0,
              )} · {i18n.count(i18n.t.search.filters.speakerLines, ch.line_count ?? 0)}
            </span>
            {@render redactedBadges(ch.redacted_line_count, voicedCount)}
          </div>
        </div>
        <div class="ui-row">
          {@render localeSwitcher(p.locale, (next) => nav(next, p.channel), p.supported_locales)}
          <AppLink
            href={searchHref()}
            class="ui-btn px-3 hover:border-primary/50 hover:bg-surface-subtle"
          >
            <Ic.Search class="size-3.5" />{i18n.t.dialogue.reader.searchInCollection}
          </AppLink>
        </div>
      </div>
      {#if (d.activities?.length ?? 0) > 0}
        <div class="ui-row pt-1 text-xs">
          <span class="font-medium text-muted-foreground">
            {cp.linkedActivities}{i18n.lang === "zh-Hans" ? "：" : ":"}
          </span>
          {#each d.activities ?? [] as act (act.activity_id)}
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
      {#if siblingItems.length >= 2}
        <div class="ui-panel-subtle ui-stack-sm bg-surface-subtle/50 p-3">
          <div class="ui-between text-xs">
            <span class="inline-flex items-center gap-1.5 font-medium text-muted-foreground">
              <Ic.Layers class="size-3.5 text-primary" />
              <span>
                {d.sibling_relation === "group"
                  ? cp.siblingChaptersGroup
                  : cp.siblingChaptersSeries}
              </span>
              <span class="font-mono text-[11px] opacity-80">({siblingItems.length})</span>
            </span>
            <div class="flex items-center gap-1.5">
              {#if sibIdx > 0}
                <AppLink
                  href={chapUrl(siblings[sibIdx - 1]!.chapter_id)}
                  data-size="xs"
                  class="ui-btn px-2 hover:border-primary/50 hover:text-primary"
                >
                  <Ic.ChevronLeft class="size-3 shrink-0" />{cp.prevChapter}
                </AppLink>
              {/if}
              {#if sibIdx >= 0 && sibIdx < siblings.length - 1}
                <AppLink
                  href={chapUrl(siblings[sibIdx + 1]!.chapter_id)}
                  data-size="xs"
                  class="ui-btn px-2 hover:border-primary/50 hover:text-primary"
                >
                  {cp.nextChapter}<Ic.ChevronRight class="size-3 shrink-0" />
                </AppLink>
              {/if}
            </div>
          </div>
          <div class="ui-row-sm">
            {#each siblingItems as sib (sib.id)}
              <AppLink
                href={chapUrl(sib.id)}
                aria-current={sib.isCurrent ? "page" : undefined}
                data-active={sib.isCurrent ? "" : undefined}
                class={cn("ui-pill h-auto py-0.5", !sib.isCurrent && "bg-card hover:text-primary")}
              >
                <span lang={dataLang} class="max-w-64 truncate">{sib.label}</span>
                {@render statusBadge(sib.changelogStatus)}
              </AppLink>
            {/each}
          </div>
        </div>
      {/if}
    </div>
    <div class="grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_20rem]">
      <section class="flex flex-col gap-3">
        <h2 class="ui-h2">{cp.questsSection}</h2>
        <DialogueQuestList
          {quests}
          channel={p.channel}
          locale={p.locale}
          showIndex
          showSeriesPill
          showTagPill
          showTagCode
          showVoiceCues
        />
      </section>
      <DialogueCastSidebar
        channel={p.channel}
        locale={p.locale}
        scopeKey={ch.chapter_id}
        speakers={d.speakers ?? []}
        voiceCues={cues}
        isVoiceCuePrimary={(ch.line_count ?? 0) === 0 && cues.length > 0}
        speakerSearchHref={(speaker_name) => searchHref({ speaker_name })}
        {quests}
      />
    </div>
  </div>
</AppShell>
