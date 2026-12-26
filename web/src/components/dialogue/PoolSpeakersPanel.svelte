<script lang="ts">
  import ArrowUpRight from "@lucide/svelte/icons/arrow-up-right";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import PanelRightClose from "@lucide/svelte/icons/panel-right-close";
  import Users from "@lucide/svelte/icons/users";
  import X from "@lucide/svelte/icons/x";
  import { onDestroy } from "svelte";

  import { localeToHtmlLang } from "@/components/dialogue/dialogue-ui.ts";
  import SpeakerVariants from "@/components/dialogue/SpeakerVariants.svelte";
  import { AppLink, ErrorAlert, ResponsiveSidePanel, SearchInput } from "@/components/shared";
  import { Button } from "@/components/ui/button";
  import type { CollectionSpeakerBreakdown, CollectionSpeakersResponse } from "@/generated/types";
  import { matchesSpeakerQuery } from "@/lib/dialogue-script.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import {
    buildHelperUrl,
    buildTextSearchUrl,
    createDefaultSearchState,
    type Channel,
    type Locale,
  } from "@/lib/search-url.ts";
  import { AsyncResource } from "@/lib/ui.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    channel: Channel;
    collectionId: string;
    locale: Locale;
    shortSha: string;
    totalSpeakerCount: number;
    desktopOpen: boolean;
    mobileOpen: boolean;
    onCloseDesktop: () => void;
    onCloseMobile: () => void;
  }

  const INITIAL_VISIBLE_LIMIT = 120;

  let {
    channel,
    collectionId,
    locale,
    shortSha,
    totalSpeakerCount,
    desktopOpen,
    mobileOpen,
    onCloseDesktop,
    onCloseMobile,
  }: Props = $props();

  const rt = $derived(i18n.t.dialogue.reader);
  const cacheKey = $derived(`${channel}:${collectionId}:${locale}`);
  let filterQuery = $derived.by(() => (void cacheKey, ""));
  let showAllSpeakers = $derived.by(() => (void cacheKey, void filterQuery, false));
  let isWideDesktop = $state(false);

  const resource = new AsyncResource<readonly CollectionSpeakerBreakdown[]>();
  onDestroy(() => resource.dispose());

  const primaryLang = $derived(localeToHtmlLang(locale));
  const shouldLoad = $derived(mobileOpen || (desktopOpen && isWideDesktop));
  const isLoaded = $derived(resource.isLoaded(cacheKey));
  const isError = $derived(resource.isError(cacheKey));
  const isLoading = $derived(shouldLoad && !isLoaded && !isError);
  const loadedItems = $derived(isLoaded ? (resource.data ?? []) : []);

  const filteredSpeakers = $derived(
    isLoaded ? loadedItems.filter((sp) => matchesSpeakerQuery(sp, filterQuery)) : [],
  );
  const visibleSpeakers = $derived(
    showAllSpeakers || filterQuery.trim().length > 0
      ? filteredSpeakers
      : filteredSpeakers.slice(0, INITIAL_VISIBLE_LIMIT),
  );
  const remainingCount = $derived(Math.max(0, filteredSpeakers.length - visibleSpeakers.length));

  const syncFetch = resource.attach(() => {
    if (!shouldLoad) return null;
    const url = buildHelperUrl(
      "/_internal/dialogue/collection-speakers",
      { collection: collectionId, channel, locale },
      shortSha,
    );
    return {
      key: cacheKey,
      fetch: async (signal) => {
        const res = await fetch(url, { headers: { Accept: "application/json" }, signal });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return ((await res.json()) as CollectionSpeakersResponse).items;
      },
    };
  });

  const buildSpeakerSearchHref = (speakerName: string): string =>
    buildTextSearchUrl(
      createDefaultSearchState({
        channel,
        locale,
        collection_id: collectionId,
        speaker_name: speakerName,
      }),
    );
</script>

<div {@attach syncFetch} class="contents">
  <ResponsiveSidePanel
    {desktopOpen}
    {mobileOpen}
    bind:isWide={isWideDesktop}
    ariaLabel={rt.navPanelAriaLabel}
    {onCloseMobile}
  >
    {#snippet children(isDrawer)}
      <div class="flex items-center justify-between gap-2 border-b border-border px-3 py-2.5">
        <div class="flex items-center gap-1.5 text-xs font-semibold text-foreground">
          <Users class="size-3.5 text-primary" aria-hidden="true" />
          <span>
            {i18n.count(rt.navTabCast, isLoaded ? loadedItems.length : totalSpeakerCount)}
          </span>
        </div>
        <button
          type="button"
          onclick={isDrawer ? onCloseMobile : onCloseDesktop}
          aria-label={rt.navPanelClose}
          title={rt.navPanelClose}
          class={cn(
            "inline-flex items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground",
            isDrawer ? "size-11" : "size-7",
          )}
        >
          {#if isDrawer}
            <X class="size-4" aria-hidden="true" />
          {:else}
            <PanelRightClose class="size-4" aria-hidden="true" />
          {/if}
        </button>
      </div>

      <div class="border-b border-border-subtle px-3 py-2.5">
        <SearchInput
          bind:value={filterQuery}
          ariaLabel={rt.filterSpeakersPlaceholder}
          placeholder={rt.filterSpeakersPlaceholder}
        />
      </div>

      <div class="min-h-0 flex-1 overflow-y-auto px-2 py-2">
        {#if isLoading}
          <div class="flex items-center justify-center gap-2 py-8 text-xs text-muted-foreground">
            <LoaderCircle class="size-4 animate-spin" aria-hidden="true" />
            <span>{rt.poolSpeakersLoading}</span>
          </div>
        {:else if isError}
          <div class="px-1 py-4">
            <ErrorAlert compact message={rt.poolSpeakersError} onRetry={resource.retry} />
          </div>
        {:else if visibleSpeakers.length === 0}
          <p class="px-2 py-6 text-center text-xs text-muted-foreground">
            {i18n.t.dialogue.browse.emptyResults}
          </p>
        {:else}
          <ul class="flex flex-col gap-1">
            {#each visibleSpeakers as sp, idx (sp.name)}
              <li
                class={cn(idx >= 24 && "deferred-row")}
                style:--deferred-h={idx >= 24 ? "52px" : undefined}
              >
                <AppLink
                  href={buildSpeakerSearchHref(sp.name)}
                  title={rt.poolSpeakersOpenSearch}
                  class="group flex flex-col gap-0.5 rounded-lg border border-transparent px-2.5 py-2 text-left transition-colors hover:border-border-subtle hover:bg-surface-subtle focus-visible:-outline-offset-2"
                >
                  <div class="flex items-center justify-between gap-2">
                    <span
                      lang={primaryLang}
                      class="min-w-0 truncate text-xs font-medium text-foreground group-hover:text-primary"
                    >
                      {sp.name}
                    </span>
                    <span
                      class="inline-flex shrink-0 items-center gap-1 font-mono text-[11px] text-muted-foreground"
                    >
                      <span>{i18n.num(sp.line_count)}</span>
                      <ArrowUpRight
                        class="size-3 opacity-60 transition-colors group-hover:text-primary group-hover:opacity-100"
                        aria-hidden="true"
                      />
                    </span>
                  </div>
                  <SpeakerVariants
                    {locale}
                    overrides={sp.override_variants}
                    titles={sp.title_variants}
                  />
                </AppLink>
              </li>
            {/each}
          </ul>

          {#if remainingCount > 0}
            <div class="pt-2">
              <Button
                variant="outline"
                size="sm"
                class="min-h-11 w-full sm:min-h-9"
                onclick={() => {
                  showAllSpeakers = true;
                }}
              >
                {i18n.count(rt.poolSpeakersShowMore, remainingCount)}
              </Button>
            </div>
          {/if}
        {/if}
      </div>
    {/snippet}
  </ResponsiveSidePanel>
</div>
