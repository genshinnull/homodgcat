<script lang="ts">
  import { Link, router } from "@inertiajs/svelte";
  import ArrowRight from "@lucide/svelte/icons/arrow-right";
  import Blocks from "@lucide/svelte/icons/blocks";
  import FileClock from "@lucide/svelte/icons/file-clock";
  import Hash from "@lucide/svelte/icons/hash";
  import MessagesSquare from "@lucide/svelte/icons/messages-square";
  import Search from "@lucide/svelte/icons/search";
  import Table2 from "@lucide/svelte/icons/table-2";
  import TriangleAlert from "@lucide/svelte/icons/triangle-alert";

  import AppShell from "@/components/AppShell.svelte";
  import { Badge } from "@/components/ui/badge";
  import { Button } from "@/components/ui/button";
  import { Input } from "@/components/ui/input";
  import type { HomePageProps } from "@/generated/types";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import {
    buildChannelNavUrl,
    buildTextSearchUrl,
    channelHasDialogue,
    createDefaultSearchState,
    type Channel,
    type Locale,
  } from "@/lib/search-url.ts";
  import { formatLaggingTextSource, laggingTextSources } from "@/lib/sources.ts";
  import { cn } from "@/lib/utils.ts";

  let { bundle, channel, supported_locales, archive_stats, patch_summary }: HomePageProps =
    $props();

  let manualLocale = $state<Locale | null>(null);
  let queryText = $state("");

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const selectedLocale = $derived<Locale>(manualLocale ?? (uiLang === "zh-Hans" ? "CHS" : "EN"));

  const numberFormatter = $derived(new Intl.NumberFormat(uiLang));

  function formatCount(value: number): string {
    return numberFormatter.format(value);
  }

  const versionBadgeText = $derived.by(() => {
    if (archive_stats.earliest_version !== null && bundle.latest_rel !== null) {
      return formatMessage(t.portal.versionRangeBadge, {
        earliest: archive_stats.earliest_version,
        latest: bundle.latest_rel,
        count: formatCount(archive_stats.version_count),
      });
    }
    return formatMessage(t.portal.versionCountBadge, {
      count: formatCount(archive_stats.version_count),
    });
  });

  const exactJumpUrl = $derived(
    buildTextSearchUrl(
      createDefaultSearchState({ mode: "exact", channel, locale: selectedLocale }),
    ),
  );

  const keyJumpUrl = $derived(
    buildTextSearchUrl(createDefaultSearchState({ mode: "key", channel, locale: selectedLocale })),
  );

  const browseJumpUrl = $derived(
    buildTextSearchUrl(createDefaultSearchState({ channel, locale: selectedLocale })),
  );

  const excelChangelogUrl = $derived(
    buildChannelNavUrl("/changelog/excel", channel, selectedLocale),
  );
  const textChangelogUrl = $derived(
    buildTextSearchUrl(createDefaultSearchState({ channel, locale: selectedLocale }), {
      changelogMode: true,
    }),
  );

  const excelAdded = $derived(
    selectedLocale === "EN" ? patch_summary.excel_added_en : patch_summary.excel_added_chs,
  );
  const excelModified = $derived(
    selectedLocale === "EN" ? patch_summary.excel_modified_en : patch_summary.excel_modified_chs,
  );
  const excelTotal = $derived(excelAdded + excelModified);

  const textAdded = $derived(
    selectedLocale === "EN" ? patch_summary.text_added_en : patch_summary.text_added_chs,
  );
  const textModified = $derived(
    selectedLocale === "EN" ? patch_summary.text_modified_en : patch_summary.text_modified_chs,
  );
  const textTotal = $derived(textAdded + textModified);
  const laggingTextItems = $derived(laggingTextSources(bundle, channel));

  const dialogueCollections = $derived<number | null>(
    selectedLocale === "EN"
      ? (patch_summary.dialogue_collections_en ?? patch_summary.dialogue_collections)
      : (patch_summary.dialogue_collections_chs ?? patch_summary.dialogue_collections),
  );
  const dialogueSpeakers = $derived<number>(
    selectedLocale === "EN"
      ? (patch_summary.dialogue_speakers_en ?? patch_summary.dialogue_speakers ?? 0)
      : (patch_summary.dialogue_speakers_chs ?? patch_summary.dialogue_speakers ?? 0),
  );

  const excelFromVersion = $derived(patch_summary.excel_from_version ?? patch_summary.from_version);
  const textFromVersion = $derived(patch_summary.text_from_version ?? patch_summary.from_version);
  const dialogueFromVersion = $derived(
    patch_summary.dialogue_from_version ?? patch_summary.from_version,
  );

  function formatWindow(fromVersion: string | null, toVersion: string | null): string | null {
    if (fromVersion === null || toVersion === null) {
      return null;
    }
    return `${fromVersion} → ${toVersion}`;
  }

  const excelWindow = $derived(formatWindow(excelFromVersion, patch_summary.to_version));
  const textWindow = $derived(formatWindow(textFromVersion, patch_summary.to_version));
  const dialogueWindow = $derived(
    dialogueCollections !== null
      ? formatWindow(dialogueFromVersion, patch_summary.to_version)
      : null,
  );

  const otherChannel = $derived<Channel>(channel === "REL" ? "BETA" : "REL");
  const otherChannelHasDialogue = $derived(
    (otherChannel === "BETA" ? bundle.has_beta : true) && channelHasDialogue(bundle, otherChannel),
  );
  const otherChannelFromVersion = $derived(
    otherChannel === "BETA"
      ? (bundle.latest_rel ?? bundle.previous_beta_base)
      : bundle.previous_rel,
  );
  const otherChannelToVersion = $derived(
    otherChannel === "BETA" ? bundle.latest_beta : bundle.latest_rel,
  );
  const dialogueChangelogUrl = $derived(
    buildChannelNavUrl(
      "/changelog/dialogue",
      dialogueCollections !== null ? channel : otherChannelHasDialogue ? otherChannel : channel,
      selectedLocale,
      { allowBetaDialogue: bundle.has_beta_dialogue },
    ),
  );
  const dialogueBrowseUrl = $derived(
    buildChannelNavUrl(
      "/dialogue",
      channelHasDialogue(bundle, channel)
        ? channel
        : otherChannelHasDialogue
          ? otherChannel
          : channel,
      selectedLocale,
      { allowBetaDialogue: bundle.has_beta_dialogue },
    ),
  );

  const pageTitle = $derived.by(() => {
    const parts: string[] = [];
    if (bundle.latest_rel !== null) {
      parts.push(`${t.channels.REL} ${bundle.latest_rel}`);
    }
    if (bundle.latest_beta !== null) {
      parts.push(`${t.channels.BETA} ${bundle.latest_beta}`);
    }
    return parts.length > 0 ? `${t.siteName} — ${parts.join(" / ")}` : t.siteName;
  });

  function handleChannelSwitch(next: Channel): void {
    router.get(buildChannelNavUrl("/", next));
  }

  function handleSearchSubmit(event: SubmitEvent): void {
    event.preventDefault();
    const url = buildTextSearchUrl(
      createDefaultSearchState({
        channel,
        locale: selectedLocale,
        q: queryText,
      }),
    );
    router.get(url);
  }
</script>

{#snippet moduleWindowBadge(windowText: string)}
  <span
    class={cn(
      "inline-flex shrink-0 items-center rounded-full border px-2 py-0.5 font-mono text-[11px] font-medium tabular-nums",
      channel === "BETA"
        ? "border-beta-channel-border bg-beta-channel text-beta-channel-foreground"
        : "border-border bg-secondary text-secondary-foreground",
    )}
  >
    {windowText}
  </span>
{/snippet}

<svelte:head>
  <title>{pageTitle}</title>
</svelte:head>

<AppShell
  {bundle}
  {channel}
  locale={selectedLocale}
  activeNav="home"
  onChannelSwitch={handleChannelSwitch}
>
  <div class="my-auto flex flex-col gap-5">
    <section
      aria-labelledby="home-heading"
      class="flex flex-col gap-3.5 rounded-xl border border-border bg-card p-4"
    >
      <div class="flex flex-wrap items-center justify-between gap-2">
        <h1 id="home-heading" class="text-xl font-semibold tracking-tight sm:text-2xl">
          {t.siteSubtitle}
        </h1>
        <Badge variant="secondary" class="font-mono">{versionBadgeText}</Badge>
      </div>

      <search>
        <form
          action="/text"
          method="GET"
          onsubmit={handleSearchSubmit}
          class="flex flex-col gap-2 sm:flex-row sm:items-center"
        >
          <input type="hidden" name="locale" value={selectedLocale} />
          {#if channel === "BETA"}
            <input type="hidden" name="channel" value="BETA" />
          {/if}

          <div
            role="group"
            aria-label={t.search.dataLocaleLabel}
            class="inline-flex shrink-0 items-center gap-0.5 self-start rounded-lg border border-border bg-surface-subtle p-0.5 sm:self-auto"
          >
            {#each supported_locales as loc (loc)}
              <button
                type="button"
                aria-pressed={selectedLocale === loc}
                onclick={() => {
                  manualLocale = loc;
                }}
                class={cn(
                  "inline-flex h-7 items-center rounded-md px-2.5 font-mono text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                  selectedLocale === loc
                    ? "bg-primary font-semibold text-primary-foreground"
                    : "text-muted-foreground hover:bg-muted hover:text-foreground",
                )}
              >
                <span lang="en">{loc}</span>
              </button>
            {/each}
          </div>

          <Input
            type="search"
            name="q"
            bind:value={queryText}
            enterkeyhint="search"
            aria-label={t.portal.searchLabel}
            placeholder={t.portal.searchPlaceholder}
            class="min-w-0 flex-1"
          />

          <Button type="submit" class="shrink-0">
            <Search class="size-4" aria-hidden="true" />
            <span>{t.portal.searchSubmit}</span>
          </Button>
        </form>
      </search>

      <div class="flex flex-wrap items-center gap-2 text-xs">
        <span class="font-medium text-muted-foreground">{t.portal.quickJumpsLabel}</span>

        <Link
          href={exactJumpUrl}
          prefetch
          class="inline-flex items-center gap-1.5 rounded-full border border-border bg-surface-subtle px-2.5 py-1 font-medium text-foreground transition-colors hover:border-primary/50 hover:bg-accent hover:text-accent-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        >
          <Blocks class="size-3.5" aria-hidden="true" />
          <span>{t.portal.quickExact}</span>
        </Link>

        <Link
          href={keyJumpUrl}
          prefetch
          class="inline-flex items-center gap-1.5 rounded-full border border-border bg-surface-subtle px-2.5 py-1 font-medium text-foreground transition-colors hover:border-primary/50 hover:bg-accent hover:text-accent-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        >
          <Hash class="size-3.5" aria-hidden="true" />
          <span>{t.portal.quickKey}</span>
        </Link>

        <Link
          href={browseJumpUrl}
          prefetch
          class="inline-flex items-center gap-1.5 rounded-full border border-border bg-surface-subtle px-2.5 py-1 font-medium text-foreground transition-colors hover:border-primary/50 hover:bg-accent hover:text-accent-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        >
          <FileClock class="size-3.5" aria-hidden="true" />
          <span>{t.portal.quickBrowse}</span>
        </Link>
      </div>
    </section>

    <section aria-labelledby="patch-changes-heading" class="flex flex-col gap-3">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <h2 id="patch-changes-heading" class="text-lg font-semibold tracking-tight">
          {t.portal.patchSectionTitle}
        </h2>

        <Link
          href={buildChannelNavUrl("/changelog", channel, selectedLocale)}
          prefetch
          class="inline-flex items-center gap-1 text-sm font-medium text-primary underline-offset-4 hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        >
          <span>{t.portal.openFullChangelog}</span>
          <ArrowRight class="size-4" aria-hidden="true" />
        </Link>
      </div>

      <div class="grid gap-4 md:grid-cols-3">
        <Link
          href={excelChangelogUrl}
          prefetch
          class="group flex flex-col justify-between gap-3 rounded-xl border border-border bg-card p-4 transition-colors hover:border-primary/50 hover:bg-surface-subtle focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        >
          <div class="flex items-start justify-between gap-2">
            <div class="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
              <span class="text-xs font-medium text-muted-foreground"
                >{t.portal.patchExcelTitle}</span
              >
              {#if excelWindow !== null}
                {@render moduleWindowBadge(excelWindow)}
              {/if}
            </div>
            <Table2
              class="mt-0.5 size-4 shrink-0 text-muted-foreground transition-colors group-hover:text-primary"
              aria-hidden="true"
            />
          </div>
          <div class="font-mono text-xl font-semibold text-foreground">
            {formatMessage(t.portal.patchExcelCount, { count: formatCount(excelTotal) })}
          </div>
          <p class="text-xs text-muted-foreground">
            {formatMessage(t.portal.patchExcelDetail, {
              added: formatCount(excelAdded),
              modified: formatCount(excelModified),
            })}
          </p>
        </Link>

        <Link
          href={textChangelogUrl}
          prefetch
          class="group flex flex-col justify-between gap-3 rounded-xl border border-border bg-card p-4 transition-colors hover:border-primary/50 hover:bg-surface-subtle focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        >
          <div class="flex items-start justify-between gap-2">
            <div class="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
              <span class="text-xs font-medium text-muted-foreground">
                {formatMessage(t.portal.patchTextTitle, { locale: selectedLocale })}
              </span>
              {#if textWindow !== null}
                {@render moduleWindowBadge(textWindow)}
              {/if}
            </div>
            <Search
              class="mt-0.5 size-4 shrink-0 text-muted-foreground transition-colors group-hover:text-primary"
              aria-hidden="true"
            />
          </div>
          <div class="font-mono text-xl font-semibold text-foreground">
            {formatMessage(t.portal.patchTextCount, { count: formatCount(textTotal) })}
          </div>
          <div class="flex flex-col gap-2">
            <p class="text-xs text-muted-foreground">
              {formatMessage(t.portal.patchTextDetail, {
                added: formatCount(textAdded),
                modified: formatCount(textModified),
              })}
            </p>
            {#if laggingTextItems.length > 0}
              <div class="flex flex-wrap items-center gap-1.5">
                {#each laggingTextItems as item (item.source)}
                  <span
                    class="inline-flex items-center gap-1 rounded-full border border-warning-border bg-warning px-2 py-0.5 text-[11px] leading-tight font-medium text-warning-foreground tabular-nums"
                  >
                    <TriangleAlert class="size-3 shrink-0" aria-hidden="true" />
                    <span>
                      {formatLaggingTextSource(
                        item,
                        t.search.filters.textSourceLabels,
                        t.search.filters.sourceLagItem,
                      )}
                    </span>
                  </span>
                {/each}
              </div>
            {/if}
          </div>
        </Link>

        <Link
          href={dialogueChangelogUrl}
          prefetch
          class="group flex flex-col justify-between gap-3 rounded-xl border border-border bg-card p-4 transition-colors hover:border-primary/50 hover:bg-surface-subtle focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        >
          <div class="flex items-start justify-between gap-2">
            <div class="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
              <span class="text-xs font-medium text-muted-foreground">
                {t.portal.patchDialogueTitle}
              </span>
              {#if dialogueWindow !== null}
                {@render moduleWindowBadge(dialogueWindow)}
              {/if}
            </div>
            <MessagesSquare
              class="mt-0.5 size-4 shrink-0 text-muted-foreground transition-colors group-hover:text-primary"
              aria-hidden="true"
            />
          </div>
          {#if dialogueCollections !== null}
            <div class="font-mono text-xl font-semibold text-foreground">
              {formatMessage(t.portal.patchDialogueCount, {
                count: formatCount(dialogueCollections),
              })}
            </div>
            <p class="text-xs text-muted-foreground">
              {formatMessage(t.portal.patchDialogueDetail, {
                speakers: formatCount(dialogueSpeakers),
              })}
            </p>
          {:else}
            <div class="font-mono text-xl font-semibold text-muted-foreground">
              {t.portal.patchDialogueUnavailable}
            </div>
            <p class="text-xs text-muted-foreground">
              {#if otherChannelHasDialogue}
                {formatMessage(t.portal.patchDialogueUnavailableDetail, {
                  channel: t.channels[otherChannel],
                  from: otherChannelFromVersion ?? "—",
                  to: otherChannelToVersion ?? "—",
                })}
              {:else}
                {t.portal.patchDialogueUnavailableNone}
              {/if}
            </p>
          {/if}
        </Link>
      </div>
    </section>

    <section aria-labelledby="explore-archive-heading" class="flex flex-col gap-3">
      <h2 id="explore-archive-heading" class="text-lg font-semibold tracking-tight">
        {t.portal.slicesSectionTitle}
      </h2>

      <div class="grid gap-4 md:grid-cols-3">
        <Link
          href={buildChannelNavUrl("/excel", channel, selectedLocale)}
          prefetch
          class="group flex flex-col justify-between gap-4 rounded-xl border border-border bg-card p-4 transition-colors hover:border-primary/50 hover:bg-surface-subtle focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        >
          <div class="flex flex-col gap-1.5">
            <div class="flex items-center gap-2 text-base leading-snug font-medium text-foreground">
              <Table2 class="size-4 text-primary" aria-hidden="true" />
              <h3>{t.portal.slices.excel.title}</h3>
            </div>
            <p class="text-sm leading-relaxed text-muted-foreground">
              {t.portal.slices.excel.description}
            </p>
          </div>
          <div class="flex items-center justify-between gap-2">
            <span class="font-mono text-sm font-semibold text-foreground">
              {formatMessage(t.portal.slices.excel.metric, {
                count: formatCount(archive_stats.excel_files),
              })}
            </span>
            <ArrowRight
              class="size-4 text-muted-foreground transition-transform group-hover:translate-x-0.5 group-hover:text-primary"
              aria-hidden="true"
            />
          </div>
        </Link>

        <Link
          href={buildChannelNavUrl("/text", channel, selectedLocale)}
          prefetch
          class="group flex flex-col justify-between gap-4 rounded-xl border border-border bg-card p-4 transition-colors hover:border-primary/50 hover:bg-surface-subtle focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        >
          <div class="flex flex-col gap-1.5">
            <div class="flex items-center gap-2 text-base leading-snug font-medium text-foreground">
              <Search class="size-4 text-primary" aria-hidden="true" />
              <h3>{t.portal.slices.text.title}</h3>
            </div>
            <p class="text-sm leading-relaxed text-muted-foreground">
              {t.portal.slices.text.description}
            </p>
          </div>
          <div class="flex items-center justify-between gap-2">
            <span class="font-mono text-sm font-semibold text-foreground">
              {formatMessage(t.portal.slices.text.metric, {
                count: formatCount(archive_stats.distinct_texts),
              })}
            </span>
            <ArrowRight
              class="size-4 text-muted-foreground transition-transform group-hover:translate-x-0.5 group-hover:text-primary"
              aria-hidden="true"
            />
          </div>
        </Link>

        <Link
          href={dialogueBrowseUrl}
          prefetch
          class="group flex flex-col justify-between gap-4 rounded-xl border border-border bg-card p-4 transition-colors hover:border-primary/50 hover:bg-surface-subtle focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        >
          <div class="flex flex-col gap-1.5">
            <div class="flex items-center gap-2 text-base leading-snug font-medium text-foreground">
              <MessagesSquare class="size-4 text-primary" aria-hidden="true" />
              <h3>{t.portal.slices.dialogue.title}</h3>
            </div>
            <p class="text-sm leading-relaxed text-muted-foreground">
              {t.portal.slices.dialogue.description}
            </p>
          </div>
          <div class="flex items-center justify-between gap-2">
            <span class="font-mono text-sm font-semibold text-foreground">
              {formatMessage(t.portal.slices.dialogue.metric, {
                count: formatCount(archive_stats.dialogue_collections),
              })}
            </span>
            <ArrowRight
              class="size-4 text-muted-foreground transition-transform group-hover:translate-x-0.5 group-hover:text-primary"
              aria-hidden="true"
            />
          </div>
        </Link>
      </div>
    </section>
  </div>
</AppShell>
