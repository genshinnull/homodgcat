<script lang="ts">
  import { Link, router } from "@inertiajs/svelte";
  import ArrowRight from "@lucide/svelte/icons/arrow-right";
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import EyeOff from "@lucide/svelte/icons/eye-off";
  import Tag from "@lucide/svelte/icons/tag";

  import AppShell from "@/components/AppShell.svelte";
  import { Badge } from "@/components/ui/badge";
  import type { DialogueTagPageProps } from "@/generated/types";
  import {
    buildDialogueChapterUrl,
    buildDialogueCollectionUrl,
    buildDialogueIndexUrl,
    buildDialogueTagUrl,
    getQuestTagLabel,
  } from "@/lib/dialogue-url.ts";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  let { bundle, supported_locales, channel, locale, tag_data, all_tags }: DialogueTagPageProps =
    $props();

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const dataLang = $derived(locale === "CHS" ? "zh-Hans" : "en");
  const numberFormatter = $derived(new Intl.NumberFormat(uiLang));

  const tagLabel = $derived(getQuestTagLabel(tag_data.tag, t));
  const visibleQuests = $derived(tag_data.quests ?? []);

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
        <Link
          href={buildDialogueIndexUrl({ channel, tab: "chapters", locale })}
          class="hover:text-primary hover:underline"
        >
          {t.dialogue.chapterPage.breadcrumbRoot}
        </Link>
        <ChevronRight class="size-3.5" aria-hidden="true" />
        <Link
          href={buildDialogueIndexUrl({ channel, tab: "tags", locale })}
          class="hover:text-primary hover:underline"
        >
          {t.dialogue.tabs.tags}
        </Link>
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
          <div
            role="group"
            aria-label={t.search.dataLocaleLabel}
            class="inline-flex items-center gap-0.5 rounded-lg border border-border bg-surface-subtle p-0.5"
          >
            {#each supported_locales as loc (loc)}
              <button
                type="button"
                aria-pressed={locale === loc}
                onclick={() => switchLocale(loc)}
                class={cn(
                  "inline-flex h-7 items-center rounded-md px-2.5 font-mono text-xs transition-colors",
                  locale === loc
                    ? "bg-primary font-semibold text-primary-foreground"
                    : "text-muted-foreground hover:bg-muted hover:text-foreground",
                )}
              >
                <span lang="en">{loc}</span>
              </button>
            {/each}
          </div>
        </div>
      </div>

      <div class="flex flex-wrap items-center gap-1.5 pt-1">
        {#each all_tags as item (item.tag)}
          <Link
            href={buildDialogueTagUrl(item.tag, locale, channel)}
            class={cn(
              "inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-xs transition-colors",
              item.tag === tag_data.tag
                ? "border-primary bg-primary font-semibold text-primary-foreground"
                : "border-border bg-surface-subtle text-foreground hover:border-primary/40 hover:bg-muted",
            )}
          >
            <span>{getQuestTagLabel(item.tag, t)}</span>
            <span class="font-mono text-[10px] opacity-75">{item.quest_count}</span>
          </Link>
        {/each}
      </div>
    </div>

    {#if visibleQuests.length === 0}
      <div
        class="rounded-xl border border-dashed border-border bg-card/50 px-6 py-10 text-center text-sm text-muted-foreground"
      >
        {t.dialogue.browse.emptyResults}
      </div>
    {:else}
      <div
        class="flex flex-col divide-y divide-border-subtle overflow-hidden rounded-xl border border-border bg-card"
      >
        {#each visibleQuests as q (q.collection_id)}
          <div
            class="flex flex-col gap-2 px-4 py-3 transition-colors hover:bg-surface-subtle/60 sm:flex-row sm:items-center sm:justify-between"
          >
            <div class="flex min-w-0 flex-col gap-1">
              <div class="flex flex-wrap items-center gap-2">
                <Badge variant="secondary" class="font-mono" lang="en">
                  {q.quest_family}
                </Badge>
                <Link
                  href={buildDialogueCollectionUrl(q.collection_id, { channel, locale })}
                  class="text-sm font-semibold text-foreground hover:text-primary hover:underline"
                >
                  <span lang={dataLang}>
                    {q.title ||
                      formatMessage(t.dialogue.browse.untitledCollection, {
                        id: q.collection_id,
                      })}
                  </span>
                </Link>
                <code lang="en" class="font-mono text-[11px] text-muted-foreground">
                  {q.collection_id}
                </code>
              </div>
              {#if q.chapter_id !== null && q.chapter_id !== undefined}
                <Link
                  href={buildDialogueChapterUrl(q.chapter_id, locale, channel)}
                  class="w-fit text-xs text-muted-foreground hover:text-primary hover:underline"
                >
                  <span lang={dataLang}>
                    {[q.chapter_num, q.chapter_title].filter(Boolean).join(" ")}
                  </span>
                </Link>
              {/if}
            </div>

            <div class="flex shrink-0 flex-wrap items-center gap-2.5 text-xs text-muted-foreground">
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
              <Link
                href={buildDialogueCollectionUrl(q.collection_id, { channel, locale })}
                aria-label={q.title || q.collection_id}
                class="inline-flex size-7 items-center justify-center rounded-md border border-border-subtle bg-card text-muted-foreground hover:border-primary/50 hover:text-primary"
              >
                <ArrowRight class="size-3.5" aria-hidden="true" />
              </Link>
            </div>
          </div>
        {/each}
      </div>
    {/if}
  </div>
</AppShell>
