<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import Tag from "@lucide/svelte/icons/tag";

  import AppShell from "@/components/AppShell.svelte";
  import DialogueQuestList from "@/components/dialogue/DialogueQuestList.svelte";
  import {
    BreadcrumbNav,
    EmptyState,
    FilterPillBar,
    LocaleSwitcher,
    SearchInput,
  } from "@/components/shared";
  import { Badge } from "@/components/ui/badge";
  import type { DialogueTagPageProps } from "@/generated/types";
  import { matchesTagQuestQuery, prepareFilterQuery } from "@/lib/dialogue-filter.ts";
  import * as dlgUrl from "@/lib/dialogue-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";

  const FAMILIES: readonly dlgUrl.QuestFamily[] = ["AQ", "LQ", "EQ", "WQ", "IQ"];

  let p: DialogueTagPageProps = $props();
  const tag = $derived(p.tag_data.tag);
  const resetKey = $derived(`${tag}:${p.locale}:${p.channel}`);
  let query = $derived.by(() => (void resetKey, ""));
  let family = $derived.by<dlgUrl.QuestFamily | null>(() => (void resetKey, null));

  const bt = $derived(i18n.t.dialogue.browse);
  const tagLabel = $derived(dlgUrl.getQuestTagLabel(tag, i18n.t));
  const quests = $derived(p.tag_data.quests ?? []);
  const families = $derived(FAMILIES.filter((f) => quests.some((q) => q.quest_family === f)));
  const prepared = $derived(prepareFilterQuery(query));
  const filtered = $derived(
    quests.filter(
      (q) => (!family || q.quest_family === family) && matchesTagQuestQuery(q, prepared),
    ),
  );
  const filteredActive = $derived(query.trim().length > 0 || family !== null);

  const idxHref = (tab: "chapters" | "tags") =>
    dlgUrl.buildDialogueIndexUrl({ channel: p.channel, locale: p.locale, tab });
  const navigate = (locale: Locale, channel: Channel) => {
    if (locale !== p.locale || channel !== p.channel) {
      router.get(dlgUrl.buildDialogueTagUrl(tag, locale, channel));
    }
  };
</script>

<svelte:head>
  <title>{tagLabel} ({tag}) — {i18n.t.dialogue.pageTitle} — {i18n.t.siteName}</title>
</svelte:head>

<AppShell
  bundle={p.bundle}
  channel={p.channel}
  locale={p.locale}
  activeNav="dialogue"
  requiresDialogue
  onChannelSwitch={(next) => navigate(p.locale, next)}
>
  <div class="flex flex-col gap-5">
    <div class="flex flex-col gap-3 border-b border-border pb-4">
      <BreadcrumbNav
        items={[
          { label: i18n.t.dialogue.chapterPage.breadcrumbRoot, href: idxHref("chapters") },
          { label: i18n.t.dialogue.tabs.tags, href: idxHref("tags") },
        ]}
      />
      <div class="flex flex-wrap items-start justify-between gap-3">
        <div class="flex flex-col gap-1.5">
          <div class="flex flex-wrap items-center gap-2">
            <Tag class="size-4 text-primary" aria-hidden="true" />
            <h1 class="text-xl font-semibold tracking-tight">{tagLabel}</h1>
            <Badge variant="outline" class="font-mono" lang="en">{tag}</Badge>
          </div>
          <p class="text-xs text-muted-foreground">
            {i18n.count(i18n.t.dialogue.tagPage.questsCount, quests.length)}
          </p>
        </div>
        <LocaleSwitcher
          locales={p.supported_locales}
          value={p.locale}
          onSelect={(next) => navigate(next, p.channel)}
        />
      </div>
      <FilterPillBar
        value={tag}
        options={p.all_tags.map((it) => ({
          value: it.tag,
          label: dlgUrl.getQuestTagLabel(it.tag, i18n.t),
          count: i18n.num(it.quest_count),
          href: dlgUrl.buildDialogueTagUrl(it.tag, p.locale, p.channel),
        }))}
        class="pt-1"
      />
    </div>

    {#if quests.length > 0}
      <div class="flex flex-col gap-4">
        <search class="archival-card flex flex-col gap-3 p-3.5">
          <SearchInput
            bind:value={query}
            placeholder={bt.filterTagQuestsPlaceholder}
            ariaLabel={bt.filterTagQuestsPlaceholder}
            surface="background"
            class="w-full"
          />
          {#if families.length > 1}
            <FilterPillBar
              value={family}
              options={[
                { value: null as dlgUrl.QuestFamily | null, label: i18n.t.dialogue.families.all },
                ...families.map((f) => ({
                  value: f as dlgUrl.QuestFamily | null,
                  label: dlgUrl.getQuestFamilyLabel(f, i18n.t),
                  code: f,
                })),
              ]}
              onSelect={(next) => (family = next)}
              class="border-t border-border-subtle pt-2.5"
            />
          {/if}
        </search>
        <div class="text-xs text-muted-foreground">
          {i18n.count(bt.summaryCount, filtered.length)}
        </div>
      </div>
    {/if}

    {#if !filtered.length}
      <EmptyState
        message={bt.emptyResults}
        actionLabel={quests.length && filteredActive ? bt.clearFilters : undefined}
        onAction={quests.length && filteredActive
          ? () => ((query = ""), (family = null))
          : undefined}
      />
    {:else}
      <DialogueQuestList
        quests={filtered}
        channel={p.channel}
        locale={p.locale}
        showFamily
        showChapterLink
      />
    {/if}
  </div>
</AppShell>
