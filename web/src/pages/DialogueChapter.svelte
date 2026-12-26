<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import Calendar from "@lucide/svelte/icons/calendar";
  import ChevronLeft from "@lucide/svelte/icons/chevron-left";
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import EyeOff from "@lucide/svelte/icons/eye-off";
  import Layers from "@lucide/svelte/icons/layers";
  import Search from "@lucide/svelte/icons/search";
  import Volume2 from "@lucide/svelte/icons/volume-2";

  import AppShell from "@/components/AppShell.svelte";
  import { buildChapterLabel, localeToHtmlLang } from "@/components/dialogue/dialogue-ui.ts";
  import DialogueCastSidebar from "@/components/dialogue/DialogueCastSidebar.svelte";
  import DialogueQuestList from "@/components/dialogue/DialogueQuestList.svelte";
  import { AppLink, BreadcrumbNav, LocaleSwitcher, StatusBadge } from "@/components/shared";
  import { Badge } from "@/components/ui/badge";
  import type { DialogueChapterPageProps, RedactedVoiceCueView } from "@/generated/types";
  import { voiceCueKey } from "@/lib/dialogue-script.ts";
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
      };
    });
  });

  const resolveCueCollectionId = (cue: RedactedVoiceCueView): string | null => {
    const k = voiceCueKey(cue);
    return (
      quests.find((q) => q.redacted_voice_cues?.some((c) => voiceCueKey(c) === k))?.collection_id ??
      quests[0]?.collection_id ??
      null
    );
  };

  const chapUrl = (id: number) => dlgUrl.buildDialogueChapterUrl(id, p.locale, p.channel);
  const idxHref = (extra: Parameters<typeof dlgUrl.buildDialogueIndexUrl>[0]) =>
    dlgUrl.buildDialogueIndexUrl({ channel: p.channel, locale: p.locale, ...extra });
  const navigate = (locale: Locale, channel: Channel) => {
    if (locale !== p.locale || channel !== p.channel) {
      router.get(dlgUrl.buildDialogueChapterUrl(ch.chapter_id, locale, channel));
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
          { label: cp.breadcrumbRoot, href: idxHref({ tab: "chapters" }) },
          {
            label: dlgUrl.getQuestFamilyLabel(ch.quest_family, i18n.t),
            href: idxHref({ tab: "chapters", quest_family: ch.quest_family }),
          },
        ]}
      />
      <div class="flex flex-wrap items-start justify-between gap-3">
        <div class="flex min-w-0 flex-col gap-1.5">
          <div class="flex flex-wrap items-center gap-1.5">
            <Badge variant="secondary" class="font-mono" lang="en">{ch.quest_family}</Badge>
            {#if ch.image_title}<Badge variant="outline" lang={dataLang}>
                {ch.image_title}
              </Badge>{/if}
            {#if styleBadge}<Badge variant="outline">{styleBadge}</Badge>{/if}
            <code lang="en" class="font-mono text-xs text-muted-foreground">
              chapter:{ch.chapter_id}
            </code>
            {#each d.series_ids ?? [] as sid (sid)}
              <AppLink
                href={dlgUrl.buildDialogueSeriesUrl(sid, p.locale, p.channel)}
                class="archival-pill font-mono"
              >
                <Layers class="size-3 shrink-0" aria-hidden="true" />
                <span lang="en">series:{sid}</span>
              </AppLink>
            {/each}
          </div>
          {#if ch.num}<span lang={dataLang} class="text-sm text-muted-foreground">
              {ch.num}
            </span>{/if}
          <h1 lang={ch.title ? dataLang : undefined} class="text-xl font-semibold tracking-tight">
            {ch.title || i18n.fmt(bt.untitledChapter, { id: ch.chapter_id })}
          </h1>
          <div class="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
            <span>
              {i18n.count(bt.questsCount, ch.quest_count ?? 0)} · {i18n.count(
                bt.conversationsCount,
                ch.conversation_count ?? 0,
              )} · {i18n.count(bt.linesCount, ch.line_count ?? 0)}
            </span>
            {#if (ch.redacted_line_count ?? 0) > 0}
              <StatusBadge tone="warn">
                <EyeOff class="size-3 shrink-0" aria-hidden="true" />
                <span>{i18n.count(bt.redactedLinesCount, ch.redacted_line_count ?? 0)}</span>
              </StatusBadge>
            {/if}
            {#if voicedCount > 0}
              <StatusBadge tone="primary">
                <Volume2 class="size-3 shrink-0" aria-hidden="true" />
                <span>{i18n.count(i18n.t.dialogue.redacted.voicedSummaryBadge, voicedCount)}</span>
              </StatusBadge>
            {/if}
          </div>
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
                chapter_id: ch.chapter_id,
              }),
            )}
            class="archival-action h-8 gap-1.5 rounded-lg px-3 hover:bg-surface-subtle hover:text-foreground"
          >
            <Search class="size-3.5" aria-hidden="true" />
            <span>{cp.searchInChapter}</span>
          </AppLink>
        </div>
      </div>

      {#if (d.activities?.length ?? 0) > 0}
        <div class="flex flex-wrap items-center gap-2 pt-1 text-xs">
          <span class="font-medium text-muted-foreground">
            {cp.linkedActivities}{i18n.lang === "zh-Hans" ? "：" : ":"}
          </span>
          {#each d.activities ?? [] as act (act.activity_id)}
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

      {#if siblingItems.length >= 2}
        <div
          class="flex flex-col gap-2 rounded-lg border border-border-subtle bg-surface-subtle/50 p-3"
        >
          <div class="flex flex-wrap items-center justify-between gap-2 text-xs">
            <span class="inline-flex items-center gap-1.5 font-medium text-muted-foreground">
              <Layers class="size-3.5 text-primary" aria-hidden="true" />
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
                  class="archival-action h-6 px-2 text-[11px]"
                >
                  <ChevronLeft class="size-3 shrink-0" aria-hidden="true" />
                  <span>{cp.prevChapter}</span>
                </AppLink>
              {/if}
              {#if sibIdx >= 0 && sibIdx < siblings.length - 1}
                <AppLink
                  href={chapUrl(siblings[sibIdx + 1]!.chapter_id)}
                  class="archival-action h-6 px-2 text-[11px]"
                >
                  <span>{cp.nextChapter}</span>
                  <ChevronRight class="size-3 shrink-0" aria-hidden="true" />
                </AppLink>
              {/if}
            </div>
          </div>
          <div class="flex flex-wrap items-center gap-1.5">
            {#each siblingItems as sib (sib.id)}
              <AppLink
                href={chapUrl(sib.id)}
                aria-current={sib.isCurrent ? "page" : undefined}
                class={cn(
                  "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs transition-colors",
                  sib.isCurrent
                    ? "border-primary bg-primary font-semibold text-primary-foreground"
                    : "border-border bg-card text-foreground hover:border-primary/50 hover:text-primary",
                )}
              >
                <span lang={dataLang} class="max-w-64 truncate">{sib.label}</span>
              </AppLink>
            {/each}
          </div>
        </div>
      {/if}
    </div>

    <div class="grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_20rem]">
      <section class="flex flex-col gap-3">
        <h2 class="text-base font-semibold tracking-tight">{cp.questsSection}</h2>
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
        speakerSearchHref={(speaker_name) =>
          buildTextSearchUrl(
            createDefaultSearchState({
              channel: p.channel,
              locale: p.locale,
              chapter_id: ch.chapter_id,
              speaker_name,
            }),
          )}
        {resolveCueCollectionId}
      />
    </div>
  </div>
</AppShell>
