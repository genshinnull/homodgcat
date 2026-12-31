<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import Tag from "@lucide/svelte/icons/tag";
  import { onDestroy } from "svelte";

  import AppShell from "@/components/AppShell.svelte";
  import DialogueQuestList from "@/components/dialogue/DialogueQuestList.svelte";
  import {
    breadcrumbs,
    emptyState,
    FilterPillBar,
    localeSwitcher,
    SearchInput,
    statusBadge,
    type FilterPillOption,
  } from "@/components/shared";
  import type { DialogueTagPageProps } from "@/generated/types";
  import {
    countDialogueChanges,
    matchesTagQuestQuery,
    prepareFilterQuery,
  } from "@/lib/dialogue-filter.ts";
  import * as dlgUrl from "@/lib/dialogue-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";
  import { DebouncedValue } from "@/lib/ui.svelte.ts";

  const FAMILIES: readonly dlgUrl.QuestFamily[] = ["AQ", "LQ", "EQ", "WQ", "IQ"];

  let p: DialogueTagPageProps = $props();
  const tag = $derived(p.tag_data.tag);
  const resetKey = $derived(`${tag}:${p.locale}:${p.channel}`);
  let query = $derived.by(() => (void resetKey, ""));
  let family = $derived.by<dlgUrl.QuestFamily | null>(() => (void resetKey, null));
  let selChg = $derived.by<dlgUrl.DialogueChangeFilter>(() => (void resetKey, "all"));
  const debouncedQ = new DebouncedValue("", 135);
  $effect(() => {
    void resetKey;
    debouncedQ.flush("");
  });
  onDestroy(debouncedQ.dispose);
  const bt = $derived(i18n.t.dialogue.browse);
  const cm = $derived(i18n.t.common);
  const toVer = $derived(p.channel === "BETA" ? p.bundle.latest_beta : p.bundle.latest_rel);
  const tagLabel = $derived(dlgUrl.getQuestTagLabel(tag, i18n.t));
  const quests = $derived(p.tag_data.quests ?? []);
  const families = $derived(FAMILIES.filter((f) => quests.some((q) => q.quest_family === f)));
  const prepared = $derived(prepareFilterQuery(debouncedQ.value));
  const baseFiltered = $derived(
    quests.filter(
      (q) => (!family || q.quest_family === family) && matchesTagQuestQuery(q, prepared),
    ),
  );
  const chgCounts = $derived(countDialogueChanges(baseFiltered));
  const effChg = $derived<dlgUrl.DialogueChangeFilter>(toVer === null ? "all" : selChg);
  const showChg = $derived(
    toVer !== null && (chgCounts.changed > 0 || chgCounts.new > 0 || effChg !== "all"),
  );
  const chgOpts = $derived<readonly FilterPillOption<dlgUrl.DialogueChangeFilter>[]>([
    { value: "all", label: i18n.t.dialogue.families.all },
    ...(
      [
        ["changed", chgCounts.changed, cm.filterBetaChanged, cm.filterChanged, "mod"],
        ["new", chgCounts.new, cm.filterBetaNew, cm.filterNew, "add"],
      ] as const
    )
      .filter(([v, n]) => Boolean(toVer && (n > 0 || effChg === v)))
      .map(([value, n, beta, rel, tone]) => ({
        value,
        label: p.channel === "BETA" ? beta : i18n.fmt(rel, { to: toVer! }),
        count: i18n.num(n),
        tone,
      })),
  ]);
  const filtered = $derived(
    baseFiltered.filter((q) => dlgUrl.matchesDialogueChangeFilter(q.changelog_status, effChg)),
  );
  const filteredActive = $derived(query.trim().length > 0 || family !== null || effChg !== "all");
  const idxHref = (tab: "chapters" | "tags") =>
    dlgUrl.buildDialogueIndexUrl({ channel: p.channel, locale: p.locale, tab });
  const nav = (locale: Locale, channel: Channel) =>
    (locale !== p.locale || channel !== p.channel) &&
    router.get(dlgUrl.buildDialogueTagUrl(tag, locale, channel));
</script>

<svelte:head>
  <title>{tagLabel} ({tag}) — {i18n.t.common.dialogueBrowser} — {i18n.t.siteName}</title>
</svelte:head>

<AppShell
  bundle={p.bundle}
  channel={p.channel}
  locale={p.locale}
  activeNav="dialogue"
  requiresDialogue
  onChannelSwitch={(next) => nav(p.locale, next)}
>
  <div class="flex flex-col gap-5">
    <div class="ui-page-hdr">
      {@render breadcrumbs([
        { label: i18n.t.nav.dialogue, href: idxHref("chapters") },
        { label: i18n.t.dialogue.tabs.tags, href: idxHref("tags") },
      ])}
      <div class="flex flex-wrap items-start justify-between gap-3">
        <div class="flex flex-col gap-1.5">
          <div class="ui-row">
            <Tag class="size-4 text-primary" />
            <h1 class="ui-h1">{tagLabel}</h1>
            <span class="ui-badge font-mono" data-tone="outline" data-size="md" lang="en">
              {tag}
            </span>
            {@render statusBadge(p.tag_data.changelog_status, { size: "md", version: toVer })}
          </div>
          <p class="text-xs text-muted-foreground">{i18n.count(bt.questsCount, quests.length)}</p>
        </div>
        {@render localeSwitcher(p.locale, (next) => nav(next, p.channel), p.supported_locales)}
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
      <div class="ui-stack">
        <search class="ui-panel">
          <div class="flex flex-col gap-2.5 lg:flex-row lg:items-center">
            <SearchInput
              bind:value={query}
              oninput={() => debouncedQ.set(query)}
              onclear={() => debouncedQ.flush("")}
              placeholder={bt.filterQuestsPlaceholder}
              ariaLabel={bt.filterQuestsPlaceholder}
              surface="background"
              class="flex-1"
            />
            {#if showChg}
              <FilterPillBar
                options={chgOpts}
                value={effChg}
                onSelect={(next) => (selChg = next)}
                ariaLabel={cm.filters}
                class="shrink-0 gap-1"
              />
            {/if}
          </div>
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
      {@render emptyState({
        message: i18n.t.common.emptyFiltered,
        actionLabel: quests.length && filteredActive ? i18n.t.common.clearFilters : undefined,
        onAction:
          quests.length && filteredActive
            ? () => ((query = ""), debouncedQ.flush(""), (family = null), (selChg = "all"))
            : undefined,
      })}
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
