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
  import * as dui from "@/components/dialogue/dialogue-ui.svelte";
  import { AppLink } from "@/components/shared";
  import * as Ic from "@/components/shared/icons.ts";
  import { voiceCueKey } from "@/lib/dialogue-script.ts";
  import * as du from "@/lib/dialogue-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";

  type Q = DialogueQuestListItem;
  const CH_L = "ui-link w-fit text-xs text-muted-foreground";
  const FAM_A = { "data-tone": "sec", lang: "en", class: "ui-badge font-mono" } as const;
  let p: {
    quests: readonly Q[];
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
  } = $props();
  const lang = $derived(dui.localeToHtmlLang(p.locale));
  const bt = $derived(i18n.t.dialogue.browse);
  const openLbl = $derived(i18n.t.changelog.dialogue.openReader);
  const unchLbl = $derived(bt.unchapteredBadge);
  const scope = $derived({ channel: p.channel, locale: p.locale });
  const chUrl = (id: number) => du.buildDialogueChapterUrl(id, p.locale, p.channel);
  const actUrl = (id: number) => du.buildDialogueActivityUrl(id, p.locale, p.channel);
  const unt = (tpl: string, id: number | string) => i18n.fmt(tpl, { id });
  const openA = (t: string) => ({ title: `${openLbl} — ${t}`, "aria-label": `${openLbl}: ${t}` });
  const hasCh = (q: Q) => p.showChapterPill && q.chapter_id != null;
  const hasTag = (q: Q) => Boolean(p.showTagPill && q.quest_tag);
  const hasAct = (q: Q) => p.showActivityPill && q.activity_id != null;
  const hasSer = (q: Q) =>
    !!(p.showSeriesPill && q.series != null && (q.series_quest_count ?? 0) > 1);
  const isUnch = (q: Q) => !!(p.showChapterPill && p.showUnchapteredBadge && q.chapter_id == null);
  const hasPills = (q: Q) => Boolean(isUnch(q) || hasSer(q) || hasCh(q) || hasTag(q) || hasAct(q));
</script>

{#snippet pillRow(q: Q, chLbl: string)}
  <div class="ui-row-sm text-[11px] text-muted-foreground">
    {#if isUnch(q)}<span class="ui-badge font-normal">{unchLbl}</span>{/if}
    {#if hasCh(q)}
      {const ct = $derived(chLbl || unt(bt.untitledChapter, q.chapter_id!))}
      <AppLink href={chUrl(q.chapter_id!)} class="archival-pill">
        <Ic.BookOpen class="size-3 shrink-0" />
        <span lang={chLbl ? lang : undefined}>{ct}</span>
      </AppLink>
    {/if}
    {#if hasSer(q)}{@render dui.seriesPill(q.series!, p.locale, p.channel)}{/if}
    {#if hasTag(q)}{@render dui.tagPill(q.quest_tag!, p.locale, p.channel, !!p.showTagCode)}{/if}
    {#if hasAct(q)}
      {const at = $derived(q.activity_title || unt(bt.untitledActivity, q.activity_id!))}
      <AppLink href={actUrl(q.activity_id!)} class="archival-pill">
        <Ic.Calendar class="size-3 shrink-0" />
        <span lang={q.activity_title ? lang : undefined}>{at}</span>
      </AppLink>
    {/if}
  </div>
{/snippet}
<div class="archival-list">
  {#each p.quests as q, idx (q.collection_id)}
    {const cid = $derived(q.collection_id)}
    {const title = $derived(q.title || unt(bt.untitledCollection, cid))}
    {const href = $derived(du.buildDialogueCollectionUrl(cid, scope))}
    {const chLbl = $derived(dui.buildChapterLabel(q.chapter_num, q.chapter_title))}
    {const cues = $derived(q.redacted_voice_cues ?? [])}
    {const extra = $derived(cues.length - 6)}
    {const subT = $derived(q.subtitle_count ? i18n.count(bt.subtitlesCount, q.subtitle_count) : "")}
    <div class="ui-list-row py-3.5">
      <div class="ui-stack-xs min-w-0">
        <div class="ui-row">
          {#if p.showIndex}<span class="ui-meta">{idx + 1}.</span>{/if}
          {#if p.showFamily && q.quest_family}<span {...FAM_A}>{q.quest_family}</span>{/if}
          <AppLink {href} class="ui-link text-sm font-semibold">
            <span lang={q.title ? lang : undefined}>{title}</span>
          </AppLink>
          <code lang="en" class="ui-meta-xs">{cid}</code>
        </div>
        {#if q.desc}<p {lang} class="line-clamp-2 text-xs text-muted-foreground">{q.desc}</p>{/if}
        {#if p.showChapterLink && q.chapter_id != null}
          <AppLink href={chUrl(q.chapter_id)} class={CH_L}><span {lang}>{chLbl}</span></AppLink>
        {/if}
        {#if hasPills(q)}{@render pillRow(q, chLbl)}{/if}
        {#if p.showVoiceCues && !(q.line_count ?? 0) && cues.length > 0}
          <div class="ui-row-sm pt-0.5 text-[11px]">
            {#each cues.slice(0, 6) as cue (voiceCueKey(cue))}
              {@render dui.cueChip(cue, cid, p.locale, p.channel)}
            {/each}
            {#if extra > 0}<span class="ui-meta-xs text-[10px]">+{i18n.num(extra)}</span>{/if}
          </div>
        {/if}
      </div>
      <div class="ui-row shrink-0 gap-2.5 text-xs text-muted-foreground">
        <span>{i18n.count(i18n.t.search.filters.speakerLines, q.line_count ?? 0)}</span>
        {@render dui.redactedBadges(q.redacted_line_count, q.redacted_voiced_line_count)}
        {#if subT}<span class="ui-badge font-normal">{subT}</span>{/if}
        <AppLink {href} {...openA(title)} class="archival-action px-2 sm:px-2.5">
          <Ic.BookOpen class="size-3.5 shrink-0" />
          <span class="hidden sm:inline">{openLbl}</span>
        </AppLink>
      </div>
    </div>
  {/each}
</div>
