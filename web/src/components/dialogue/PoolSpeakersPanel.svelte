<script lang="ts">
  import ArrowUpRight from "@lucide/svelte/icons/arrow-up-right";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import PanelRightClose from "@lucide/svelte/icons/panel-right-close";
  import RotateCw from "@lucide/svelte/icons/rotate-cw";
  import Users from "@lucide/svelte/icons/users";
  import X from "@lucide/svelte/icons/x";
  import type { Attachment } from "svelte/attachments";

  import { AppLink, SearchInput } from "@/components/shared";
  import { Button } from "@/components/ui/button";
  import type { CollectionSpeakerBreakdown, CollectionSpeakersResponse } from "@/generated/types";
  import { matchesSpeakerQuery } from "@/lib/dialogue-script.ts";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import {
    buildHelperUrl,
    buildTextSearchUrl,
    createDefaultSearchState,
    type Channel,
    type Locale,
  } from "@/lib/search-url.ts";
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

  let filterQuery = $derived.by(() => {
    void channel;
    void collectionId;
    void locale;
    return "";
  });
  let retryCounter = $state(0);
  let loadedKey = $state<string | null>(null);
  let loadedItems = $state.raw<readonly CollectionSpeakerBreakdown[]>([]);
  let fetchErrorKey = $state<string | null>(null);
  let showAllSpeakers = $derived.by(() => {
    void filterQuery;
    void channel;
    void collectionId;
    void locale;
    return false;
  });

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const primaryLang = $derived(locale === "CHS" ? "zh-Hans" : "en");
  const numberFormatter = $derived(new Intl.NumberFormat(uiLang));

  const cacheKey = $derived(`${channel}:${collectionId}:${locale}`);
  let isWideDesktop = $state(false);
  const shouldLoad = $derived(mobileOpen || (desktopOpen && isWideDesktop));
  const isLoaded = $derived(loadedKey === cacheKey);
  const isError = $derived(fetchErrorKey === cacheKey && !isLoaded);
  const isLoading = $derived(shouldLoad && !isLoaded && !isError);

  const filteredSpeakers = $derived(
    isLoaded ? loadedItems.filter((sp) => matchesSpeakerQuery(sp, filterQuery)) : [],
  );
  const visibleSpeakers = $derived(
    showAllSpeakers || filterQuery.trim().length > 0
      ? filteredSpeakers
      : filteredSpeakers.slice(0, INITIAL_VISIBLE_LIMIT),
  );
  const remainingCount = $derived(Math.max(0, filteredSpeakers.length - visibleSpeakers.length));

  let pointerDownOutside = false;

  const syncFetch: Attachment = () => {
    void retryCounter;
    if (!shouldLoad || isLoaded) {
      return;
    }
    const key = cacheKey;
    if (fetchErrorKey === key) {
      fetchErrorKey = null;
    }
    const url = buildHelperUrl(
      "/_internal/dialogue/collection-speakers",
      { collection: collectionId, channel, locale },
      shortSha,
    );
    const controller = new AbortController();
    void fetch(url, {
      headers: { Accept: "application/json" },
      signal: controller.signal,
    })
      .then(async (res) => {
        if (!res.ok) {
          throw new Error(`HTTP ${res.status}`);
        }
        return (await res.json()) as CollectionSpeakersResponse;
      })
      .then((data) => {
        if (!controller.signal.aborted) {
          fetchErrorKey = null;
          loadedItems = data.items;
          loadedKey = key;
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          fetchErrorKey = key;
        }
      });
    return () => {
      controller.abort();
    };
  };

  const syncViewportMatch: Attachment = () => {
    if (typeof window === "undefined" || !window.matchMedia) {
      return;
    }
    const mq = window.matchMedia("(min-width: 1280px)");
    isWideDesktop = mq.matches;
    const onChange = (event: MediaQueryListEvent): void => {
      isWideDesktop = event.matches;
    };
    mq.addEventListener("change", onChange);
    return () => {
      mq.removeEventListener("change", onChange);
    };
  };

  const syncDrawerModal: Attachment<HTMLDialogElement> = (dialog) => {
    if (mobileOpen && !isWideDesktop) {
      if (!dialog.open) {
        dialog.showModal();
      }
    } else if (dialog.open) {
      dialog.close();
    }
  };

  function formatTitleVariant(name: string): string {
    return locale === "CHS" ? `「${name}」` : `(${name})`;
  }

  function isOutsideRect(clientX: number, clientY: number, rect: DOMRect): boolean {
    return (
      clientX < rect.left || clientX > rect.right || clientY < rect.top || clientY > rect.bottom
    );
  }

  function buildSpeakerSearchHref(speakerName: string): string {
    return buildTextSearchUrl(
      createDefaultSearchState({
        channel,
        locale,
        collection_id: collectionId,
        speaker_name: speakerName,
      }),
    );
  }
</script>

{#snippet panelBody(isDrawer: boolean)}
  <div class="flex items-center justify-between gap-2 border-b border-border px-3 py-2.5">
    <div class="flex items-center gap-1.5 text-xs font-semibold text-foreground">
      <Users class="size-3.5 text-primary" aria-hidden="true" />
      <span>
        {formatMessage(t.dialogue.reader.navTabCast, {
          count: numberFormatter.format(isLoaded ? loadedItems.length : totalSpeakerCount),
        })}
      </span>
    </div>
    <button
      type="button"
      onclick={isDrawer ? onCloseMobile : onCloseDesktop}
      aria-label={t.dialogue.reader.navPanelClose}
      title={t.dialogue.reader.navPanelClose}
      class={cn(
        "inline-flex items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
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
      ariaLabel={t.dialogue.reader.filterSpeakersPlaceholder}
      placeholder={t.dialogue.reader.filterSpeakersPlaceholder}
    />
  </div>

  <div class="min-h-0 flex-1 overflow-y-auto px-2 py-2">
    {#if isLoading}
      <div class="flex items-center justify-center gap-2 py-8 text-xs text-muted-foreground">
        <LoaderCircle class="size-4 animate-spin" aria-hidden="true" />
        <span>{t.dialogue.reader.poolSpeakersLoading}</span>
      </div>
    {:else if isError}
      <div class="flex flex-col items-center gap-2 py-6 text-center text-xs text-muted-foreground">
        <span>{t.dialogue.reader.poolSpeakersError}</span>
        <Button
          variant="outline"
          size="xs"
          onclick={() => {
            fetchErrorKey = null;
            retryCounter += 1;
          }}
        >
          <RotateCw class="size-3" aria-hidden="true" />
          <span>{t.controls.retry}</span>
        </Button>
      </div>
    {:else if visibleSpeakers.length === 0}
      <p class="px-2 py-6 text-center text-xs text-muted-foreground">
        {t.dialogue.browse.emptyResults}
      </p>
    {:else}
      <ul class="flex flex-col gap-1">
        {#each visibleSpeakers as sp, idx (sp.name)}
          {const overrides = $derived(sp.override_variants ?? [])}
          {const titles = $derived(sp.title_variants ?? [])}
          <li class={cn(idx >= 24 && "deferred-speaker-row")}>
            <AppLink
              href={buildSpeakerSearchHref(sp.name)}
              title={t.dialogue.reader.poolSpeakersOpenSearch}
              class="group flex flex-col gap-0.5 rounded-lg border border-transparent px-2.5 py-2 text-left transition-colors hover:border-border-subtle hover:bg-surface-subtle focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring"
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
                  <span>{numberFormatter.format(sp.line_count)}</span>
                  <ArrowUpRight
                    class="size-3 opacity-60 transition-colors group-hover:text-primary group-hover:opacity-100"
                    aria-hidden="true"
                  />
                </span>
              </div>
              {#if overrides.length > 0 || titles.length > 0}
                <div
                  lang={primaryLang}
                  class="flex flex-wrap gap-x-1.5 gap-y-0.5 text-[10px] text-muted-foreground"
                >
                  {#each overrides as ov (ov.name)}
                    <span class="break-words">→ {ov.name}</span>
                  {/each}
                  {#each titles as tl (tl.name)}
                    <span class="break-words opacity-80">{formatTitleVariant(tl.name)}</span>
                  {/each}
                </div>
              {/if}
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
            {formatMessage(t.dialogue.reader.poolSpeakersShowMore, {
              count: numberFormatter.format(remainingCount),
            })}
          </Button>
        </div>
      {/if}
    {/if}
  </div>
{/snippet}

<div {@attach syncViewportMatch} {@attach syncFetch} class="contents">
  {#if desktopOpen}
    <aside
      aria-label={t.dialogue.reader.navPanelAriaLabel}
      class="sticky top-[calc(var(--sticky-header-offset)+0.75rem)] hidden max-h-[calc(100dvh-var(--sticky-header-offset)-1.5rem)] w-72 shrink-0 flex-col overflow-hidden rounded-xl border border-border bg-card shadow-xs xl:flex"
    >
      {@render panelBody(false)}
    </aside>
  {/if}

  <dialog
    {@attach syncDrawerModal}
    closedby="any"
    aria-label={t.dialogue.reader.navPanelAriaLabel}
    onclose={() => {
      if (mobileOpen) {
        onCloseMobile();
      }
    }}
    onpointerdown={(event) => {
      if ("closedBy" in HTMLDialogElement.prototype) {
        pointerDownOutside = false;
        return;
      }
      const dialog = event.currentTarget;
      pointerDownOutside =
        event.target === dialog &&
        isOutsideRect(event.clientX, event.clientY, dialog.getBoundingClientRect());
    }}
    onpointerup={(event) => {
      if (!pointerDownOutside || "closedBy" in HTMLDialogElement.prototype) {
        pointerDownOutside = false;
        return;
      }
      const dialog = event.currentTarget;
      const outside =
        event.target === dialog &&
        isOutsideRect(event.clientX, event.clientY, dialog.getBoundingClientRect());
      pointerDownOutside = false;
      if (outside && dialog.open) {
        dialog.close();
      }
    }}
    class="m-0 ml-auto h-dvh max-h-dvh w-full max-w-sm flex-col overflow-hidden border-l border-border bg-card p-0 text-foreground open:flex xl:hidden"
  >
    {@render panelBody(true)}
  </dialog>
</div>
