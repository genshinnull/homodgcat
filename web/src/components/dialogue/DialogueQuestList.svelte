<script lang="ts" module>
  import type { RedactedVoiceCueView } from "@/generated/types";

  export interface DialogueQuestListItem {
    readonly collection_id: string;
    readonly quest_family?: "AQ" | "EQ" | "IQ" | "LQ" | "WQ" | null;
    readonly title?: string | null;
    readonly desc?: string | null;
    readonly chapter_id?: number | null;
    readonly chapter_num?: string | null;
    readonly chapter_title?: string | null;
    readonly quest_tag?: string | null;
    readonly series?: number | null;
    readonly series_quest_count?: number | null;
    readonly activity_id?: number | null;
    readonly activity_title?: string | null;
    readonly line_count?: number;
    readonly subtitle_count?: number;
    readonly redacted_line_count?: number;
    readonly redacted_voiced_line_count?: number;
    readonly redacted_voice_cues?: readonly RedactedVoiceCueView[];
  }
</script>

<script lang="ts">
  import BookOpen from "@lucide/svelte/icons/book-open";
  import Calendar from "@lucide/svelte/icons/calendar";
  import EyeOff from "@lucide/svelte/icons/eye-off";
  import Layers from "@lucide/svelte/icons/layers";
  import Tag from "@lucide/svelte/icons/tag";
  import Volume2 from "@lucide/svelte/icons/volume-2";
  import type { Component } from "svelte";

  import { buildChapterLabel, localeToHtmlLang } from "@/components/dialogue/dialogue-ui.ts";
  import VoiceCueChip from "@/components/dialogue/VoiceCueChip.svelte";
  import { AppLink, StatusBadge } from "@/components/shared";
  import { Badge } from "@/components/ui/badge";
  import { formatVoiceCueLabel, voiceCueKey } from "@/lib/dialogue-script.ts";
  import {
    buildDialogueActivityUrl,
    buildDialogueChapterUrl,
    buildDialogueCollectionUrl,
    buildDialogueSeriesUrl,
    buildDialogueTagUrl,
    getQuestTagLabel,
  } from "@/lib/dialogue-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  type IconComp = Component<{ class?: string; "aria-hidden"?: "true" | boolean }>;

  interface Props {
    quests: readonly DialogueQuestListItem[];
    channel: Channel;
    locale: Locale;
    showIndex?: boolean;
    showFamily?: boolean;
    showSeriesPill?: boolean;
    showTagPill?: boolean;
    showTagCode?: boolean;
    showChapterPill?: boolean;
    showUnchapteredBadge?: boolean;
    showChapterLink?: boolean;
    showActivityPill?: boolean;
    showVoiceCues?: boolean;
  }

  let {
    quests,
    channel,
    locale,
    showIndex = false,
    showFamily = false,
    showSeriesPill = false,
    showTagPill = false,
    showTagCode = false,
    showChapterPill = false,
    showUnchapteredBadge = false,
    showChapterLink = false,
    showActivityPill = false,
    showVoiceCues = false,
  }: Props = $props();

  const dataLang = $derived(localeToHtmlLang(locale));
  const bt = $derived(i18n.t.dialogue.browse);
</script>

{#snippet metaPill(
  href: string,
  Icon: IconComp,
  label: string,
  opts: { lang?: string; mono?: boolean; code?: string } = {},
)}
  <AppLink {href} class={cn("archival-pill", opts.mono && "font-mono")}>
    <Icon class="size-3 shrink-0" aria-hidden="true" />
    <span lang={opts.lang}>{label}</span>
    {#if opts.code}
      <span lang="en" class="font-mono text-[10px] opacity-75">{opts.code}</span>
    {/if}
  </AppLink>
{/snippet}

<div class="archival-list">
  {#each quests as q, idx (q.collection_id)}
    {const questTitle = $derived(
      q.title || i18n.fmt(bt.untitledCollection, { id: q.collection_id }),
    )}
    {const hasSeries = $derived(
      showSeriesPill && q.series != null && (q.series_quest_count ?? 0) >= 2,
    )}
    {const hasPills = $derived(
      hasSeries ||
        (showTagPill && Boolean(q.quest_tag)) ||
        (showChapterPill && (q.chapter_id != null || showUnchapteredBadge)) ||
        (showActivityPill && q.activity_id != null),
    )}
    {const qCues = $derived(q.redacted_voice_cues ?? [])}
    <div
      class="flex flex-col gap-2 px-4 py-3.5 transition-colors hover:bg-surface-subtle/60 sm:flex-row sm:items-center sm:justify-between"
    >
      <div class="flex min-w-0 flex-col gap-1">
        <div class="flex flex-wrap items-center gap-2">
          {#if showIndex}
            <span class="font-mono text-xs text-muted-foreground">{idx + 1}.</span>
          {/if}
          {#if showFamily && q.quest_family}
            <Badge variant="secondary" class="font-mono" lang="en">{q.quest_family}</Badge>
          {/if}
          <AppLink
            href={buildDialogueCollectionUrl(q.collection_id, { channel, locale })}
            class="text-sm font-semibold text-foreground hover:text-primary hover:underline focus-visible:rounded-sm"
          >
            <span lang={q.title ? dataLang : undefined}>{questTitle}</span>
          </AppLink>
          <code lang="en" class="font-mono text-[11px] text-muted-foreground">
            {q.collection_id}
          </code>
        </div>

        {#if q.desc}
          <p lang={dataLang} class="line-clamp-2 text-xs text-muted-foreground">{q.desc}</p>
        {/if}

        {#if showChapterLink && q.chapter_id != null}
          <AppLink
            href={buildDialogueChapterUrl(q.chapter_id, locale, channel)}
            class="w-fit text-xs text-muted-foreground hover:text-primary hover:underline focus-visible:rounded-sm"
          >
            <span lang={dataLang}>{buildChapterLabel(q.chapter_num, q.chapter_title)}</span>
          </AppLink>
        {/if}

        {#if hasPills}
          <div class="flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground">
            {#if showChapterPill}
              {#if q.chapter_id != null}
                {@render metaPill(
                  buildDialogueChapterUrl(q.chapter_id, locale, channel),
                  BookOpen,
                  buildChapterLabel(q.chapter_num, q.chapter_title) ||
                    i18n.fmt(bt.untitledChapter, { id: q.chapter_id }),
                  { lang: q.chapter_num || q.chapter_title ? dataLang : undefined },
                )}
              {:else if showUnchapteredBadge}
                <StatusBadge
                  tone="neutral"
                  class="bg-surface-subtle/60 font-normal text-muted-foreground/85"
                >
                  {i18n.t.dialogue.seriesPage.unchapteredBadge}
                </StatusBadge>
              {/if}
            {/if}
            {#if hasSeries && q.series != null}
              {@render metaPill(
                buildDialogueSeriesUrl(q.series, locale, channel),
                Layers,
                `series:${q.series}`,
                { lang: "en", mono: true },
              )}
            {/if}
            {#if showTagPill && q.quest_tag}
              {@render metaPill(
                buildDialogueTagUrl(q.quest_tag, locale, channel),
                Tag,
                getQuestTagLabel(q.quest_tag, i18n.t),
                { code: showTagCode ? q.quest_tag : undefined },
              )}
            {/if}
            {#if showActivityPill && q.activity_id != null}
              {@render metaPill(
                buildDialogueActivityUrl(q.activity_id, locale, channel),
                Calendar,
                q.activity_title || i18n.fmt(bt.untitledActivity, { id: q.activity_id }),
                { lang: q.activity_title ? dataLang : undefined },
              )}
            {/if}
          </div>
        {/if}

        {#if showVoiceCues && (q.line_count ?? 0) === 0 && qCues.length > 0}
          <div class="flex flex-wrap items-center gap-1.5 pt-0.5 text-[11px]">
            {#each qCues.slice(0, 6) as cue (voiceCueKey(cue))}
              {const cueLabel = $derived(formatVoiceCueLabel(cue))}
              <VoiceCueChip
                href={buildDialogueCollectionUrl(q.collection_id, {
                  channel,
                  locale,
                  cue: cueLabel,
                })}
                label={cueLabel}
                count={cue.voiced_line_count}
                title={cue.sample_file}
              />
            {/each}
            {#if qCues.length > 6}
              <span class="font-mono text-[10px] text-muted-foreground">
                +{i18n.num(qCues.length - 6)}
              </span>
            {/if}
          </div>
        {/if}
      </div>

      <div class="flex shrink-0 flex-wrap items-center gap-2.5 text-xs text-muted-foreground">
        <span>{i18n.count(bt.linesCount, q.line_count ?? 0)}</span>
        {#if (q.redacted_line_count ?? 0) > 0}
          <StatusBadge tone="warn">
            <EyeOff class="size-3 shrink-0" aria-hidden="true" />
            <span>{i18n.count(bt.redactedLinesCount, q.redacted_line_count ?? 0)}</span>
          </StatusBadge>
        {/if}
        {#if (q.redacted_voiced_line_count ?? 0) > 0}
          <StatusBadge tone="primary">
            <Volume2 class="size-3 shrink-0" aria-hidden="true" />
            <span>
              {i18n.count(
                i18n.t.dialogue.redacted.voicedSummaryBadge,
                q.redacted_voiced_line_count ?? 0,
              )}
            </span>
          </StatusBadge>
        {/if}
        {#if (q.subtitle_count ?? 0) > 0}
          <StatusBadge tone="neutral" class="font-normal">
            {i18n.count(bt.subtitlesCount, q.subtitle_count ?? 0)}
          </StatusBadge>
        {/if}
        <AppLink
          href={buildDialogueCollectionUrl(q.collection_id, { channel, locale })}
          title={`${i18n.t.changelog.dialogue.openReader} — ${questTitle}`}
          aria-label={`${i18n.t.changelog.dialogue.openReader}: ${questTitle}`}
          class="archival-action px-2 sm:px-2.5"
        >
          <BookOpen class="size-3.5 shrink-0" aria-hidden="true" />
          <span class="hidden sm:inline">{i18n.t.changelog.dialogue.openReader}</span>
        </AppLink>
      </div>
    </div>
  {/each}
</div>
