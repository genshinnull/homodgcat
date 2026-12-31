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
    readonly changelog_status?: "changed" | "new" | null;
  }
</script>

<script lang="ts">
  import { onDestroy } from "svelte";

  import * as dui from "@/components/dialogue/dialogue-ui.svelte";
  import { AppLink, statusBadge } from "@/components/shared";
  import * as Ic from "@/components/shared/icons.ts";
  import { voiceCueKey } from "@/lib/dialogue-script.ts";
  import * as du from "@/lib/dialogue-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";
  import { ChunkedListController } from "@/lib/ui.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  type Q = DialogueQuestListItem;
  const CH_L = "ui-link ui-hit-expand relative z-10 w-fit text-xs text-muted-foreground";
  const NEST_PILL = "ui-hit-expand relative z-10 min-h-6";
  const ROW_C =
    "ui-list-row group relative py-3.5 has-[[data-row-link]:focus-visible]:outline-2 has-[[data-row-link]:focus-visible]:-outline-offset-2 has-[[data-row-link]:focus-visible]:outline-ring";
  const TITLE_A =
    "ui-link text-sm font-semibold outline-none after:absolute after:inset-0 focus-visible:outline-none";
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
  const listChunk = new ChunkedListController(80, 80);
  onDestroy(listChunk.dispose);
  const visibleQuests = $derived(listChunk.slice(p.quests));
  const syncChunk = listChunk.attach(
    () => p.quests.length,
    () => `${p.channel}:${p.locale}:${p.quests[0]?.collection_id ?? ""}:${p.quests.length}`,
  );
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
      <AppLink href={chUrl(q.chapter_id!)} class={cn("archival-pill", NEST_PILL)}>
        <Ic.BookOpen class="size-3 shrink-0" />
        <span lang={chLbl ? lang : undefined}>{ct}</span>
      </AppLink>
    {/if}
    {#if hasSer(q)}{@render dui.seriesPill(q.series!, p.locale, p.channel, {
        class: NEST_PILL,
      })}{/if}
    {#if hasTag(q)}{@render dui.tagPill(
        q.quest_tag!,
        p.locale,
        p.channel,
        !!p.showTagCode,
        NEST_PILL,
      )}{/if}
    {#if hasAct(q)}
      {const at = $derived(q.activity_title || unt(bt.untitledActivity, q.activity_id!))}
      <AppLink href={actUrl(q.activity_id!)} class={cn("archival-pill", NEST_PILL)}>
        <Ic.Calendar class="size-3 shrink-0" />
        <span lang={q.activity_title ? lang : undefined}>{at}</span>
      </AppLink>
    {/if}
  </div>
{/snippet}
<div {@attach syncChunk} class="archival-list">
  {#each visibleQuests as q, idx (q.collection_id)}
    {const cid = $derived(q.collection_id)}
    {const title = $derived(q.title || unt(bt.untitledCollection, cid))}
    {const href = $derived(du.buildDialogueCollectionUrl(cid, scope))}
    {const chLbl = $derived(dui.buildChapterLabel(q.chapter_num, q.chapter_title))}
    {const cues = $derived(q.redacted_voice_cues ?? [])}
    {const extra = $derived(cues.length - 6)}
    {const subT = $derived(q.subtitle_count ? i18n.count(bt.subtitlesCount, q.subtitle_count) : "")}
    <div
      class={cn(ROW_C, idx >= 16 && "deferred-row")}
      style:--deferred-h={idx >= 16 ? "96px" : undefined}
    >
      <div class="ui-stack-xs min-w-0">
        <div class="ui-row">
          {#if p.showIndex}<span class="ui-meta">{idx + 1}.</span>{/if}
          {#if p.showFamily && q.quest_family}<span {...FAM_A}>{q.quest_family}</span>{/if}
          <AppLink {href} data-row-link="" class={TITLE_A}>
            <span lang={q.title ? lang : undefined}>{title}</span>
          </AppLink>
          <code lang="en" class="ui-meta-xs">{cid}</code>
          {@render statusBadge(q.changelog_status)}
        </div>
        {#if q.desc}<p {lang} class="line-clamp-2 text-xs text-muted-foreground">{q.desc}</p>{/if}
        {#if p.showChapterLink && q.chapter_id != null}
          <AppLink href={chUrl(q.chapter_id)} class={CH_L}><span {lang}>{chLbl}</span></AppLink>
        {/if}
        {#if hasPills(q)}{@render pillRow(q, chLbl)}{/if}
        {#if p.showVoiceCues && !(q.line_count ?? 0) && cues.length > 0}
          <div class="ui-row-sm pt-0.5 text-[11px]">
            {#each cues.slice(0, 6) as cue (voiceCueKey(cue))}
              {@render dui.cueChip(cue, cid, p.locale, p.channel, { class: NEST_PILL })}
            {/each}
            {#if extra > 0}<span class="ui-meta-xs text-[10px]">+{i18n.num(extra)}</span>{/if}
          </div>
        {/if}
      </div>
      <div
        class="ui-row w-full shrink-0 justify-between gap-2.5 text-xs text-muted-foreground sm:w-auto sm:justify-end"
      >
        <div class="ui-row-sm">
          <span>{i18n.count(i18n.t.search.filters.speakerLines, q.line_count ?? 0)}</span>
          {@render dui.redactedBadges(q.redacted_line_count, q.redacted_voiced_line_count)}
          {#if subT}<span class="ui-badge font-normal">{subT}</span>{/if}
        </div>
        <Ic.ArrowRight
          aria-hidden="true"
          class="size-3.5 shrink-0 text-muted-foreground transition-transform group-hover:translate-x-0.5 group-hover:text-primary sm:hidden"
        />
        <AppLink
          {href}
          {...openA(title)}
          class="archival-action relative z-10 hidden sm:inline-flex"
        >
          <Ic.BookOpen class="size-3.5 shrink-0" />
          <span>{openLbl}</span>
        </AppLink>
      </div>
    </div>
  {/each}
</div>
