<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import ArrowUpRight from "@lucide/svelte/icons/arrow-up-right";
  import BookOpen from "@lucide/svelte/icons/book-open";
  import Calendar from "@lucide/svelte/icons/calendar";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import MessagesSquare from "@lucide/svelte/icons/messages-square";
  import Search from "@lucide/svelte/icons/search";
  import User from "@lucide/svelte/icons/user";
  import X from "@lucide/svelte/icons/x";
  import type { Attachment } from "svelte/attachments";

  import type {
    CollectionAutocompleteResponse,
    CollectionSearchHit,
    SpeakerAutocompleteResponse,
    SpeakerSummary,
  } from "@/generated/types";
  import {
    buildDialogueActivityUrl,
    buildDialogueChapterUrl,
    buildDialogueCollectionUrl,
    getPoolLabel,
  } from "@/lib/dialogue-url.ts";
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
    locale: Locale;
    shortSha: string;
  }

  type JumpOption =
    | {
        readonly id: string;
        readonly group: "collection";
        readonly label: string;
        readonly meta: string;
        readonly href: string;
        readonly matchKind: CollectionSearchHit["match_kind"];
      }
    | {
        readonly id: string;
        readonly group: "speaker";
        readonly label: string;
        readonly meta: string;
        readonly href: string;
      };

  let { channel, locale, shortSha }: Props = $props();

  let query = $state("");
  let open = $state(false);
  let loading = $state(false);
  let options = $state.raw<readonly JumpOption[]>([]);
  let activeIndex = $state(-1);

  let pendingTimer: ReturnType<typeof setTimeout> | null = null;
  let activeController: AbortController | null = null;
  let composing = false;

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const dataLang = $derived(locale === "CHS" ? "zh-Hans" : "en");
  const numberFormatter = $derived(new Intl.NumberFormat(uiLang));
  const listboxId = "dialogue-quick-jump-listbox";
  const activeOptionId = $derived(
    open && activeIndex >= 0 && activeIndex < options.length
      ? `dialogue-quick-jump-opt-${activeIndex}`
      : undefined,
  );
  const collectionOptions = $derived(options.filter((opt) => opt.group === "collection"));
  const speakerOptions = $derived(options.filter((opt) => opt.group === "speaker"));

  function cancelPending(): void {
    if (pendingTimer !== null) {
      clearTimeout(pendingTimer);
      pendingTimer = null;
    }
    if (activeController !== null) {
      activeController.abort();
      activeController = null;
    }
  }

  const cleanupAttachment: Attachment = () => {
    return () => {
      cancelPending();
    };
  };

  function mapCollectionHit(hit: CollectionSearchHit, idx: number): JumpOption | null {
    if (hit.match_kind === "chapter" && hit.chapter_id !== null && hit.chapter_id !== undefined) {
      const label = [hit.num, hit.title].filter((part) => part && part.trim().length > 0).join(" ");
      return {
        id: `ch-${hit.chapter_id}-${idx}`,
        group: "collection",
        label: label || formatMessage(t.dialogue.browse.untitledChapter, { id: hit.chapter_id }),
        meta: hit.quest_family
          ? `${t.search.filters.matchKinds.chapter} · ${hit.quest_family}`
          : t.search.filters.matchKinds.chapter,
        href: buildDialogueChapterUrl(hit.chapter_id, locale, channel),
        matchKind: "chapter",
      };
    }
    if (
      hit.match_kind === "activity" &&
      hit.activity_id !== null &&
      hit.activity_id !== undefined
    ) {
      return {
        id: `act-${hit.activity_id}-${idx}`,
        group: "collection",
        label:
          hit.title || formatMessage(t.dialogue.browse.untitledActivity, { id: hit.activity_id }),
        meta: t.search.filters.matchKinds.activity,
        href: buildDialogueActivityUrl(hit.activity_id, locale, channel),
        matchKind: "activity",
      };
    }
    const targetId = hit.collection_id ?? hit.direct_collection_id ?? null;
    if (targetId === null) {
      return null;
    }
    const isPool =
      hit.collection_kind === "talk_type" ||
      hit.collection_kind === "global_dialog" ||
      hit.collection_kind === "reminder";
    const label = isPool
      ? getPoolLabel(targetId, t)
      : hit.title || formatMessage(t.dialogue.browse.untitledCollection, { id: targetId });
    const metaParts: string[] = [];
    if (hit.collection_kind === "anecdote") {
      metaParts.push(t.dialogue.collectionKinds.anecdote);
    } else if (hit.collection_kind === "activity_talk") {
      metaParts.push(t.dialogue.collectionKinds.activity_talk);
    } else if (hit.quest_family) {
      metaParts.push(hit.quest_family);
    }
    if (hit.parent_title) {
      metaParts.push(hit.parent_title);
    }
    return {
      id: `coll-${targetId}-${idx}`,
      group: "collection",
      label,
      meta: metaParts.join(" · ") || targetId,
      href: buildDialogueCollectionUrl(targetId, { channel, locale }),
      matchKind: "collection",
    };
  }

  function formatSpeakerCountMeta(speaker: SpeakerSummary): string {
    const primary = speaker.line_count ?? 0;
    const override = speaker.override_line_count ?? 0;
    const title = speaker.title_line_count ?? 0;
    if (override === 0 && title === 0) {
      return formatMessage(t.search.filters.speakerLines, {
        count: numberFormatter.format(primary),
      });
    }
    const parts: string[] = [];
    if (primary > 0) {
      parts.push(
        formatMessage(t.search.filters.speakerSignalPrimary, {
          count: numberFormatter.format(primary),
        }),
      );
    }
    if (override > 0) {
      parts.push(
        formatMessage(t.search.filters.speakerSignalOverride, {
          count: numberFormatter.format(override),
        }),
      );
    }
    if (title > 0) {
      parts.push(
        formatMessage(t.search.filters.speakerSignalTitle, {
          count: numberFormatter.format(title),
        }),
      );
    }
    return parts.length > 0
      ? parts.join(" · ")
      : formatMessage(t.search.filters.speakerLines, { count: "0" });
  }

  function mapSpeakerHit(speaker: SpeakerSummary, idx: number): JumpOption {
    return {
      id: `sp-${speaker.name}-${idx}`,
      group: "speaker",
      label: speaker.name,
      meta: formatSpeakerCountMeta(speaker),
      href: buildTextSearchUrl(
        createDefaultSearchState({
          channel,
          locale,
          speaker_name: speaker.name,
        }),
      ),
    };
  }

  function scheduleFetch(raw: string, delayMs = 180): void {
    cancelPending();
    const cleaned = raw.trim();
    if (cleaned.length === 0) {
      open = false;
      loading = false;
      options = [];
      activeIndex = -1;
      return;
    }
    open = true;
    loading = true;
    activeIndex = -1;
    pendingTimer = setTimeout(() => {
      pendingTimer = null;
      const controller = new AbortController();
      activeController = controller;
      const collUrl = buildHelperUrl(
        "/_internal/autocomplete/collections",
        { q: cleaned, channel, locale, limit: 8 },
        shortSha,
      );
      const spUrl = buildHelperUrl(
        "/_internal/autocomplete/speakers",
        { q: cleaned, channel, locale, limit: 5 },
        shortSha,
      );
      void Promise.all([
        fetch(collUrl, { signal: controller.signal }).then((r) =>
          r.ok ? (r.json() as Promise<CollectionAutocompleteResponse>) : { items: [] },
        ),
        fetch(spUrl, { signal: controller.signal }).then((r) =>
          r.ok ? (r.json() as Promise<SpeakerAutocompleteResponse>) : { items: [] },
        ),
      ])
        .then(([collData, spData]) => {
          if (controller.signal.aborted) {
            return;
          }
          const mapped: JumpOption[] = [];
          for (let i = 0; i < collData.items.length; i += 1) {
            const opt = mapCollectionHit(collData.items[i]!, i);
            if (opt !== null) {
              mapped.push(opt);
            }
          }
          for (let i = 0; i < spData.items.length; i += 1) {
            mapped.push(mapSpeakerHit(spData.items[i]!, i));
          }
          options = mapped;
          activeIndex = mapped.length > 0 ? 0 : -1;
          loading = false;
        })
        .catch(() => {
          if (controller.signal.aborted) {
            return;
          }
          options = [];
          activeIndex = -1;
          loading = false;
        });
    }, delayMs);
  }

  function navigateToOption(opt: JumpOption): void {
    cancelPending();
    open = false;
    activeIndex = -1;
    router.get(opt.href);
  }

  function handleInput(event: Event): void {
    const target = event.currentTarget;
    if (!(target instanceof HTMLInputElement)) {
      return;
    }
    query = target.value;
    if (composing || (event instanceof InputEvent && event.isComposing)) {
      return;
    }
    scheduleFetch(query);
  }

  function handleCompositionEnd(event: CompositionEvent): void {
    composing = false;
    const target = event.currentTarget;
    if (target instanceof HTMLInputElement) {
      query = target.value;
      scheduleFetch(query);
    }
  }

  function handleKeydown(event: KeyboardEvent): void {
    if (composing || event.isComposing || event.keyCode === 229 || event.key === "Process") {
      return;
    }
    if (event.key === "ArrowDown") {
      event.preventDefault();
      if (!open && query.trim().length > 0) {
        scheduleFetch(query, 0);
        return;
      }
      if (options.length > 0) {
        activeIndex = activeIndex < options.length - 1 ? activeIndex + 1 : 0;
      }
      return;
    }
    if (event.key === "ArrowUp") {
      event.preventDefault();
      if (open && options.length > 0) {
        activeIndex = activeIndex > 0 ? activeIndex - 1 : options.length - 1;
      }
      return;
    }
    if (event.key === "Enter" && open && !loading && activeIndex >= 0) {
      const picked = options[activeIndex];
      if (picked !== undefined) {
        event.preventDefault();
        navigateToOption(picked);
      }
      return;
    }
    if (event.key === "Escape" && open) {
      event.preventDefault();
      open = false;
      activeIndex = -1;
    }
  }

  function handleClear(): void {
    cancelPending();
    query = "";
    options = [];
    open = false;
    loading = false;
    activeIndex = -1;
  }

  function globalIndexOf(optId: string): number {
    return options.findIndex((o) => o.id === optId);
  }
</script>

<div {@attach cleanupAttachment} class="relative w-full">
  <div class="relative flex items-center">
    <Search
      class="pointer-events-none absolute left-3 size-4 text-muted-foreground"
      aria-hidden="true"
    />
    <input
      type="text"
      role="combobox"
      aria-label={t.dialogue.omniboxLabel}
      aria-expanded={open}
      aria-controls={open && !loading && options.length > 0 ? listboxId : undefined}
      aria-activedescendant={activeOptionId}
      aria-autocomplete="list"
      autocomplete="off"
      autocorrect="off"
      autocapitalize="none"
      spellcheck={false}
      placeholder={t.dialogue.omniboxPlaceholder}
      value={query}
      oninput={handleInput}
      oncompositionstart={() => {
        composing = true;
      }}
      oncompositionend={handleCompositionEnd}
      onfocus={() => {
        if (query.trim().length > 0) {
          scheduleFetch(query, 0);
        }
      }}
      onblur={() => {
        composing = false;
        cancelPending();
        open = false;
        loading = false;
        activeIndex = -1;
      }}
      onkeydown={handleKeydown}
      class="h-10 w-full rounded-lg border border-input bg-card pr-9 pl-9 text-sm text-foreground outline-none placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/40"
    />
    {#if query.length > 0}
      <button
        type="button"
        aria-label={t.dialogue.omniboxClear}
        onpointerdown={(event) => event.preventDefault()}
        onclick={handleClear}
        class="absolute right-2 inline-flex size-6 items-center justify-center rounded-sm text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
      >
        <X class="size-3.5" aria-hidden="true" />
      </button>
    {/if}
  </div>

  {#if open}
    <div
      class="absolute top-full right-0 left-0 z-40 mt-1.5 max-h-80 overflow-y-auto rounded-xl border border-border bg-popover p-1.5 text-popover-foreground shadow-lg"
    >
      {#if loading}
        <div
          role="status"
          class="flex items-center gap-2 px-3 py-2.5 text-xs text-muted-foreground"
        >
          <LoaderCircle class="size-3.5 animate-spin" aria-hidden="true" />
          <span>{t.search.filters.loadingSuggestions}</span>
        </div>
      {:else if options.length === 0}
        <div role="status" class="px-3 py-2.5 text-xs text-muted-foreground">
          {t.search.filters.noSuggestions}
        </div>
      {:else}
        <div id={listboxId} role="listbox" aria-label={t.dialogue.omniboxLabel}>
          {#if collectionOptions.length > 0}
            <div class="px-2.5 py-1 text-[11px] font-semibold tracking-wide text-muted-foreground">
              {t.dialogue.omniboxCollectionsGroup}
            </div>
            {#each collectionOptions as opt (opt.id)}
              {@const idx = globalIndexOf(opt.id)}
              <button
                type="button"
                id={`dialogue-quick-jump-opt-${idx}`}
                role="option"
                aria-selected={idx === activeIndex}
                tabindex={-1}
                onpointerdown={(event) => event.preventDefault()}
                onclick={() => navigateToOption(opt)}
                onpointerenter={() => {
                  activeIndex = idx;
                }}
                class={cn(
                  "flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-left text-xs transition-colors",
                  idx === activeIndex
                    ? "bg-accent text-accent-foreground"
                    : "text-popover-foreground hover:bg-muted",
                )}
              >
                <span class="flex min-w-0 items-center gap-2">
                  {#if opt.group === "collection" && opt.matchKind === "chapter"}
                    <BookOpen class="size-3.5 shrink-0 text-primary" aria-hidden="true" />
                  {:else if opt.group === "collection" && opt.matchKind === "activity"}
                    <Calendar class="size-3.5 shrink-0 text-primary" aria-hidden="true" />
                  {:else}
                    <MessagesSquare class="size-3.5 shrink-0 text-primary" aria-hidden="true" />
                  {/if}
                  <span lang={dataLang} class="min-w-0 truncate font-medium">{opt.label}</span>
                </span>
                <span lang={dataLang} class="shrink-0 truncate text-[11px] text-muted-foreground">
                  {opt.meta}
                </span>
              </button>
            {/each}
          {/if}

          {#if speakerOptions.length > 0}
            <div
              class={cn(
                "px-2.5 py-1 text-[11px] font-semibold tracking-wide text-muted-foreground",
                collectionOptions.length > 0 ? "mt-1 border-t border-border-subtle pt-2" : "",
              )}
            >
              {t.dialogue.omniboxSpeakersGroup}
            </div>
            {#each speakerOptions as opt (opt.id)}
              {@const idx = globalIndexOf(opt.id)}
              <button
                type="button"
                id={`dialogue-quick-jump-opt-${idx}`}
                role="option"
                aria-selected={idx === activeIndex}
                tabindex={-1}
                onpointerdown={(event) => event.preventDefault()}
                onclick={() => navigateToOption(opt)}
                onpointerenter={() => {
                  activeIndex = idx;
                }}
                class={cn(
                  "flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-left text-xs transition-colors",
                  idx === activeIndex
                    ? "bg-accent text-accent-foreground"
                    : "text-popover-foreground hover:bg-muted",
                )}
              >
                <span class="flex min-w-0 items-center gap-2">
                  <User class="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
                  <span lang={dataLang} class="min-w-0 truncate font-medium">{opt.label}</span>
                </span>
                <span
                  class="inline-flex shrink-0 items-center gap-1 font-mono text-[11px] text-muted-foreground"
                >
                  <span>{opt.meta}</span>
                  <ArrowUpRight class="size-3" aria-hidden="true" />
                </span>
              </button>
            {/each}
          {/if}
        </div>
      {/if}
    </div>
  {/if}
</div>
