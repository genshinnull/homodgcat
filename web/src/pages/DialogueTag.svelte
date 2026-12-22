<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import BookOpen from "@lucide/svelte/icons/book-open";
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import EyeOff from "@lucide/svelte/icons/eye-off";
  import Tag from "@lucide/svelte/icons/tag";

  import AppShell from "@/components/AppShell.svelte";
  import { AppLink, LocaleSwitcher, SearchInput } from "@/components/shared";
  import { Badge } from "@/components/ui/badge";
  import { Button } from "@/components/ui/button";
  import type { DialogueTagPageProps } from "@/generated/types";
  import { matchesTagQuestQuery, prepareFilterQuery } from "@/lib/dialogue-filter.ts";
  import {
    buildDialogueChapterUrl,
    buildDialogueCollectionUrl,
    buildDialogueIndexUrl,
    buildDialogueTagUrl,
    getQuestFamilyLabel,
    getQuestTagLabel,
    type QuestFamily,
  } from "@/lib/dialogue-url.ts";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  const QUEST_FAMILIES: readonly QuestFamily[] = ["AQ", "LQ", "EQ", "WQ", "IQ"];

  let { bundle, supported_locales, channel, locale, tag_data, all_tags }: DialogueTagPageProps =
    $props();

  let filterQuery = $derived.by(() => {
    void tag_data.tag;
    void locale;
    void channel;
    return "";
  });
  let selectedFamily = $derived.by<QuestFamily | null>(() => {
    void tag_data.tag;
    void locale;
    void channel;
    return null;
  });

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const dataLang = $derived(locale === "CHS" ? "zh-Hans" : "en");
  const numberFormatter = $derived(new Intl.NumberFormat(uiLang));

  const tagLabel = $derived(getQuestTagLabel(tag_data.tag, t));
  const visibleQuests = $derived(tag_data.quests ?? []);
  const availableFamilies = $derived<readonly QuestFamily[]>(
    QUEST_FAMILIES.filter((fam) => visibleQuests.some((q) => q.quest_family === fam)),
  );
  const preparedFilter = $derived(prepareFilterQuery(filterQuery));
  const filteredQuests = $derived.by(() => {
    return visibleQuests.filter((q) => {
      if (selectedFamily !== null && q.quest_family !== selectedFamily) {
        return false;
      }
      return matchesTagQuestQuery(q, preparedFilter);
    });
  });
  const hasActiveFilters = $derived(filterQuery.trim().length > 0 || selectedFamily !== null);

  function clearFilters(): void {
    filterQuery = "";
    selectedFamily = null;
  }

  function switchLocale(next: Locale): void {
    if (next !== locale) {
      router.get(buildDialogueTagUrl(tag_data.tag, next, channel));
    }
  }

  function switchChannel(next: Channel): void {
    if (next !== channel) {
      router.get(buildDialogueTagUrl(tag_data.tag, locale, next));
    }
  }
</script>

<svelte:head>
  <title>{tagLabel} ({tag_data.tag}) — {t.dialogue.pageTitle} — {t.siteName}</title>
</svelte:head>

<AppShell
  {bundle}
  {channel}
  {locale}
  activeNav="dialogue"
  requiresDialogue={true}
  onChannelSwitch={switchChannel}
>
  <div class="flex flex-col gap-5">
    <div class="flex flex-col gap-3 border-b border-border pb-4">
      <nav
        aria-label={t.dialogue.breadcrumbAriaLabel}
        class="flex items-center gap-1.5 text-xs text-muted-foreground"
      >
        <AppLink
          href={buildDialogueIndexUrl({ channel, tab: "chapters", locale })}
          class="hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
        >
          {t.dialogue.chapterPage.breadcrumbRoot}
        </AppLink>
        <ChevronRight class="size-3.5" aria-hidden="true" />
        <AppLink
          href={buildDialogueIndexUrl({ channel, tab: "tags", locale })}
          class="hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
        >
          {t.dialogue.tabs.tags}
        </AppLink>
      </nav>

      <div class="flex flex-wrap items-start justify-between gap-3">
        <div class="flex flex-col gap-1.5">
          <div class="flex flex-wrap items-center gap-2">
            <Tag class="size-4 text-primary" aria-hidden="true" />
            <h1 class="text-xl font-semibold tracking-tight">{tagLabel}</h1>
            <Badge variant="outline" class="font-mono" lang="en">{tag_data.tag}</Badge>
          </div>
          <p class="text-xs text-muted-foreground">
            {formatMessage(t.dialogue.tagPage.questsCount, {
              count: numberFormatter.format(visibleQuests.length),
            })}
          </p>
        </div>

        <div class="flex flex-wrap items-center gap-2">
          <LocaleSwitcher locales={supported_locales} value={locale} onSelect={switchLocale} />
        </div>
      </div>

      <div class="flex flex-wrap items-center gap-1.5 pt-1">
        {#each all_tags as item (item.tag)}
          <AppLink
            href={buildDialogueTagUrl(item.tag, locale, channel)}
            class={cn(
              "inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
              item.tag === tag_data.tag
                ? "border-primary bg-primary font-semibold text-primary-foreground"
                : "border-border bg-surface-subtle text-foreground hover:border-primary/40 hover:bg-muted",
            )}
          >
            <span>{getQuestTagLabel(item.tag, t)}</span>
            <span class="font-mono text-[10px] tabular-nums opacity-75">
              {numberFormatter.format(item.quest_count)}
            </span>
          </AppLink>
        {/each}
      </div>
    </div>

    {#if visibleQuests.length > 0}
      <div class="flex flex-col gap-4">
        <search class="flex flex-col gap-3 rounded-xl border border-border bg-card p-3.5">
          <SearchInput
            bind:value={filterQuery}
            placeholder={t.dialogue.browse.filterTagQuestsPlaceholder}
            ariaLabel={t.dialogue.browse.filterTagQuestsPlaceholder}
            surface="background"
            class="w-full"
          />

          {#if availableFamilies.length > 1}
            <div class="flex flex-wrap items-center gap-1.5 border-t border-border-subtle pt-2.5">
              <button
                type="button"
                aria-pressed={selectedFamily === null}
                onclick={() => {
                  selectedFamily = null;
                }}
                class={cn(
                  "inline-flex h-7 items-center rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                  selectedFamily === null
                    ? "border-primary bg-primary text-primary-foreground"
                    : "border-border bg-surface-subtle text-foreground hover:bg-muted",
                )}
              >
                {t.dialogue.families.all}
              </button>
              {#each availableFamilies as fam (fam)}
                <button
                  type="button"
                  aria-pressed={selectedFamily === fam}
                  onclick={() => {
                    selectedFamily = fam;
                  }}
                  class={cn(
                    "inline-flex h-7 items-center gap-1.5 rounded-full border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                    selectedFamily === fam
                      ? "border-primary bg-primary text-primary-foreground"
                      : "border-border bg-surface-subtle text-foreground hover:bg-muted",
                  )}
                >
                  <span>{getQuestFamilyLabel(fam, t)}</span>
                  <span lang="en" class="font-mono text-[10px] opacity-75">{fam}</span>
                </button>
              {/each}
            </div>
          {/if}
        </search>

        <div class="text-xs text-muted-foreground">
          {formatMessage(t.dialogue.browse.summaryCount, {
            count: numberFormatter.format(filteredQuests.length),
          })}
        </div>

        {#if filteredQuests.length === 0}
          <div
            class="flex flex-col items-center gap-2.5 rounded-xl border border-dashed border-border bg-card/50 px-6 py-10 text-center text-sm text-muted-foreground"
          >
            <p>{t.dialogue.browse.emptyResults}</p>
            {#if hasActiveFilters}
              <Button variant="outline" size="sm" onclick={clearFilters}>
                {t.dialogue.browse.clearFilters}
              </Button>
            {/if}
          </div>
        {:else}
          <div
            class="flex flex-col divide-y divide-border-subtle overflow-hidden rounded-xl border border-border bg-card"
          >
            {#each filteredQuests as q (q.collection_id)}
              {const questTitle = $derived(
                q.title ||
                  formatMessage(t.dialogue.browse.untitledCollection, {
                    id: q.collection_id,
                  }),
              )}
              <div
                class="flex flex-col gap-2 px-4 py-3 transition-colors hover:bg-surface-subtle/60 sm:flex-row sm:items-center sm:justify-between"
              >
                <div class="flex min-w-0 flex-col gap-1">
                  <div class="flex flex-wrap items-center gap-2">
                    <Badge variant="secondary" class="font-mono" lang="en">
                      {q.quest_family}
                    </Badge>
                    <AppLink
                      href={buildDialogueCollectionUrl(q.collection_id, { channel, locale })}
                      class="text-sm font-semibold text-foreground hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                    >
                      <span lang={q.title ? dataLang : undefined}>{questTitle}</span>
                    </AppLink>
                    <code lang="en" class="font-mono text-[11px] text-muted-foreground">
                      {q.collection_id}
                    </code>
                  </div>
                  {#if q.chapter_id !== null && q.chapter_id !== undefined}
                    <AppLink
                      href={buildDialogueChapterUrl(q.chapter_id, locale, channel)}
                      class="w-fit text-xs text-muted-foreground hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                    >
                      <span lang={dataLang}>
                        {[q.chapter_num, q.chapter_title].filter(Boolean).join(" ")}
                      </span>
                    </AppLink>
                  {/if}
                </div>

                <div
                  class="flex shrink-0 flex-wrap items-center gap-2.5 text-xs text-muted-foreground"
                >
                  <span>
                    {formatMessage(t.dialogue.browse.linesCount, {
                      count: numberFormatter.format(q.line_count ?? 0),
                    })}
                  </span>
                  {#if (q.redacted_line_count ?? 0) > 0}
                    <span
                      class="inline-flex items-center gap-1 rounded-full border border-warning-border bg-warning px-2 py-px text-[11px] font-medium text-warning-foreground tabular-nums"
                    >
                      <EyeOff class="size-3 shrink-0" aria-hidden="true" />
                      <span>
                        {formatMessage(t.dialogue.browse.redactedLinesCount, {
                          count: numberFormatter.format(q.redacted_line_count ?? 0),
                        })}
                      </span>
                    </span>
                  {/if}
                  {#if (q.subtitle_count ?? 0) > 0}
                    <span
                      class="rounded-full border border-border-subtle bg-surface-subtle px-2 py-px text-[11px]"
                    >
                      {formatMessage(t.dialogue.browse.subtitlesCount, {
                        count: numberFormatter.format(q.subtitle_count ?? 0),
                      })}
                    </span>
                  {/if}
                  <AppLink
                    href={buildDialogueCollectionUrl(q.collection_id, { channel, locale })}
                    title={`${t.changelog.dialogue.openReader} — ${questTitle}`}
                    aria-label={`${t.changelog.dialogue.openReader}: ${questTitle}`}
                    class="inline-flex h-7 shrink-0 items-center gap-1 rounded-md border border-border bg-card px-2 text-xs font-medium whitespace-nowrap text-foreground transition-colors hover:border-primary/50 hover:bg-muted hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring sm:px-2.5"
                  >
                    <BookOpen class="size-3.5 shrink-0" aria-hidden="true" />
                    <span class="hidden sm:inline">{t.changelog.dialogue.openReader}</span>
                  </AppLink>
                </div>
              </div>
            {/each}
          </div>
        {/if}
      </div>
    {:else}
      <div
        class="rounded-xl border border-dashed border-border bg-card/50 px-6 py-10 text-center text-sm text-muted-foreground"
      >
        {t.dialogue.browse.emptyResults}
      </div>
    {/if}
  </div>
</AppShell>
