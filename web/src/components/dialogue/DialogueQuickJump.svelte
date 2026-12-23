<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import ArrowUpRight from "@lucide/svelte/icons/arrow-up-right";
  import BookOpen from "@lucide/svelte/icons/book-open";
  import Calendar from "@lucide/svelte/icons/calendar";
  import Globe from "@lucide/svelte/icons/globe";
  import Layers from "@lucide/svelte/icons/layers";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import MessagesSquare from "@lucide/svelte/icons/messages-square";
  import Search from "@lucide/svelte/icons/search";
  import Tag from "@lucide/svelte/icons/tag";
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
    isPoolCollectionKind,
    matchQuickJumpPools,
    matchQuickJumpTags,
    MAX_AUTOCOMPLETE_QUERY_CHARS,
  } from "@/lib/dialogue-filter.ts";
  import {
    buildDialogueActivityUrl,
    buildDialogueChapterUrl,
    buildDialogueCollectionUrl,
    buildDialogueSeriesUrl,
    buildDialogueTagUrl,
    getCollectionKindLabel,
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
    compact?: boolean;
    enableSlashShortcut?: boolean;
    questTags?: readonly string[];
    class?: string;
  }

  type JumpOption =
    | {
        readonly id: string;
        readonly group: "collection";
        readonly label: string;
        readonly labelIsData: boolean;
        readonly metaPrefix: string | null;
        readonly metaDataTitle: string | null;
        readonly metaCode: string | null;
        readonly href: string;
        readonly matchKind: CollectionSearchHit["match_kind"];
      }
    | {
        readonly id: string;
        readonly group: "tag";
        readonly label: string;
        readonly tagCode: string;
        readonly href: string;
      }
    | {
        readonly id: string;
        readonly group: "pool";
        readonly label: string;
        readonly poolId: string;
        readonly href: string;
      }
    | {
        readonly id: string;
        readonly group: "speaker";
        readonly label: string;
        readonly meta: string;
        readonly href: string;
      };

  let {
    channel,
    locale,
    shortSha,
    compact = false,
    enableSlashShortcut = false,
    questTags = [],
    class: className,
  }: Props = $props();

  let query = $derived.by(() => {
    void channel;
    void locale;
    return "";
  });
  let open = $derived.by(() => {
    void channel;
    void locale;
    return false;
  });
  let loading = $derived.by(() => {
    void channel;
    void locale;
    return false;
  });
  let options = $derived.by<readonly JumpOption[]>(() => {
    void channel;
    void locale;
    return [];
  });
  let activeIndex = $derived.by(() => {
    void channel;
    void locale;
    return -1;
  });
  let focused = $state(false);
  let inputEl = $state<HTMLInputElement | null>(null);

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
  const collectionOptions = $derived(
    options.filter(
      (opt): opt is Extract<JumpOption, { readonly group: "collection" }> =>
        opt.group === "collection",
    ),
  );
  const tagOptions = $derived(
    options.filter(
      (opt): opt is Extract<JumpOption, { readonly group: "tag" }> => opt.group === "tag",
    ),
  );
  const poolOptions = $derived(
    options.filter(
      (opt): opt is Extract<JumpOption, { readonly group: "pool" }> => opt.group === "pool",
    ),
  );
  const speakerOptions = $derived(
    options.filter(
      (opt): opt is Extract<JumpOption, { readonly group: "speaker" }> => opt.group === "speaker",
    ),
  );
  const showSlashHint = $derived(enableSlashShortcut && query.length === 0 && !focused);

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
    void channel;
    void locale;
    return () => {
      cancelPending();
      composing = false;
    };
  };

  function isEditableTarget(target: EventTarget | null): boolean {
    if (!(target instanceof HTMLElement)) {
      return false;
    }
    if (
      target.isContentEditable ||
      target.closest("[contenteditable=''], [contenteditable='true']") !== null
    ) {
      return true;
    }
    const tag = target.tagName;
    return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
  }

  function handleWindowKeydown(event: KeyboardEvent): void {
    if (
      !enableSlashShortcut ||
      event.key !== "/" ||
      event.ctrlKey ||
      event.metaKey ||
      event.altKey ||
      event.isComposing
    ) {
      return;
    }
    if (
      isEditableTarget(event.target) ||
      isEditableTarget(typeof document !== "undefined" ? document.activeElement : null)
    ) {
      return;
    }
    if (typeof document !== "undefined" && document.querySelector("dialog[open]") !== null) {
      return;
    }
    if (inputEl === null) {
      return;
    }
    event.preventDefault();
    inputEl.focus();
    inputEl.select();
  }

  function mapCollectionHit(hit: CollectionSearchHit, idx: number): JumpOption | null {
    if (hit.match_kind === "chapter" && hit.chapter_id !== null && hit.chapter_id !== undefined) {
      const label = [hit.num, hit.title].filter((part) => part && part.trim().length > 0).join(" ");
      const hasDataLabel = label.length > 0;
      return {
        id: `ch-${hit.chapter_id}-${idx}`,
        group: "collection",
        label: hasDataLabel
          ? label
          : formatMessage(t.dialogue.browse.untitledChapter, { id: hit.chapter_id }),
        labelIsData: hasDataLabel,
        metaPrefix: hit.quest_family
          ? `${t.search.filters.matchKinds.chapter} · ${hit.quest_family}`
          : t.search.filters.matchKinds.chapter,
        metaDataTitle: null,
        metaCode: null,
        href: buildDialogueChapterUrl(hit.chapter_id, locale, channel),
        matchKind: "chapter",
      };
    }
    if (hit.match_kind === "series" && hit.series_id !== null && hit.series_id !== undefined) {
      const rawTitle = hit.title?.trim() ?? "";
      const hasDataLabel = rawTitle.length > 0;
      return {
        id: `series-${hit.series_id}-${idx}`,
        group: "collection",
        label: hasDataLabel
          ? rawTitle
          : formatMessage(t.dialogue.browse.untitledSeries, { id: hit.series_id }),
        labelIsData: hasDataLabel,
        metaPrefix: hit.quest_family
          ? `${t.search.filters.matchKinds.series} · ${hit.quest_family}`
          : t.search.filters.matchKinds.series,
        metaDataTitle: null,
        metaCode: `series:${hit.series_id}`,
        href: buildDialogueSeriesUrl(hit.series_id, locale, channel),
        matchKind: "series",
      };
    }
    if (
      hit.match_kind === "activity" &&
      hit.activity_id !== null &&
      hit.activity_id !== undefined
    ) {
      const rawTitle = hit.title?.trim() ?? "";
      const hasDataLabel = rawTitle.length > 0;
      return {
        id: `act-${hit.activity_id}-${idx}`,
        group: "collection",
        label: hasDataLabel
          ? rawTitle
          : formatMessage(t.dialogue.browse.untitledActivity, { id: hit.activity_id }),
        labelIsData: hasDataLabel,
        metaPrefix: t.search.filters.matchKinds.activity,
        metaDataTitle: null,
        metaCode: null,
        href: buildDialogueActivityUrl(hit.activity_id, locale, channel),
        matchKind: "activity",
      };
    }
    const targetId = hit.collection_id ?? hit.direct_collection_id ?? null;
    if (targetId === null) {
      return null;
    }
    if (isPoolCollectionKind(hit.collection_kind)) {
      return {
        id: `pool-${targetId}`,
        group: "pool",
        label: getPoolLabel(targetId, t),
        poolId: targetId,
        href: buildDialogueCollectionUrl(targetId, { channel, locale }),
      };
    }
    const rawTitle = hit.title?.trim() ?? "";
    const hasDataLabel = rawTitle.length > 0;
    const label = hasDataLabel
      ? rawTitle
      : formatMessage(t.dialogue.browse.untitledCollection, { id: targetId });
    let metaPrefix: string | null = null;
    if (hit.quest_family) {
      metaPrefix = hit.quest_family;
    } else if (hit.collection_kind && !isPoolCollectionKind(hit.collection_kind)) {
      metaPrefix = getCollectionKindLabel(hit.collection_kind, t);
    }
    const metaDataTitle =
      hit.parent_title && hit.parent_title.trim().length > 0 ? hit.parent_title.trim() : null;
    return {
      id: `coll-${targetId}-${idx}`,
      group: "collection",
      label,
      labelIsData: hasDataLabel,
      metaPrefix,
      metaDataTitle,
      metaCode: metaPrefix === null && metaDataTitle === null ? targetId : null,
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

  function buildLocalTagOptions(cleaned: string): JumpOption[] {
    return matchQuickJumpTags(cleaned, t, questTags).map((match) => ({
      id: `tag-${match.tag}`,
      group: "tag",
      label: match.label,
      tagCode: match.tag,
      href: buildDialogueTagUrl(match.tag, locale, channel),
    }));
  }

  function buildLocalPoolOptions(cleaned: string, excludedIds: ReadonlySet<string>): JumpOption[] {
    return matchQuickJumpPools(cleaned, t, excludedIds).map((match) => ({
      id: `pool-${match.collectionId}`,
      group: "pool",
      label: match.label,
      poolId: match.collectionId,
      href: buildDialogueCollectionUrl(match.collectionId, { channel, locale }),
    }));
  }

  function scheduleFetch(raw: string, delayMs = 180): void {
    cancelPending();
    const cleaned = raw.trim().slice(0, MAX_AUTOCOMPLETE_QUERY_CHARS);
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
          const collections: JumpOption[] = [];
          const pools: JumpOption[] = [];
          const seenPoolIds: string[] = [];
          for (let i = 0; i < collData.items.length; i += 1) {
            const opt = mapCollectionHit(collData.items[i]!, i);
            if (opt === null) {
              continue;
            }
            if (opt.group === "pool") {
              if (!seenPoolIds.includes(opt.poolId)) {
                seenPoolIds.push(opt.poolId);
                pools.push(opt);
              }
            } else {
              collections.push(opt);
            }
          }
          const tags = buildLocalTagOptions(cleaned);
          const localPools = buildLocalPoolOptions(cleaned, new Set(seenPoolIds));
          const speakers: JumpOption[] = [];
          for (let i = 0; i < spData.items.length; i += 1) {
            speakers.push(mapSpeakerHit(spData.items[i]!, i));
          }
          const mapped: JumpOption[] = [
            ...collections,
            ...tags,
            ...pools,
            ...localPools,
            ...speakers,
          ];
          options = mapped;
          activeIndex = mapped.length > 0 ? 0 : -1;
          loading = false;
        })
        .catch(() => {
          if (controller.signal.aborted) {
            return;
          }
          const fallback = [
            ...buildLocalTagOptions(cleaned),
            ...buildLocalPoolOptions(cleaned, new Set()),
          ];
          options = fallback;
          activeIndex = fallback.length > 0 ? 0 : -1;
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
      cancelPending();
      open = false;
      loading = false;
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
    inputEl?.focus();
  }

  function globalIndexOf(optId: string): number {
    return options.findIndex((o) => o.id === optId);
  }
</script>

<svelte:window onkeydown={handleWindowKeydown} />

<div {@attach cleanupAttachment} class={cn("relative w-full", className)}>
  <div class="relative flex items-center">
    <Search
      class={cn(
        "pointer-events-none absolute text-muted-foreground",
        compact ? "left-2.5 size-3.5" : "left-3 size-4",
      )}
      aria-hidden="true"
    />
    <input
      bind:this={inputEl}
      type="text"
      role="combobox"
      maxlength={MAX_AUTOCOMPLETE_QUERY_CHARS}
      aria-label={t.dialogue.omniboxLabel}
      aria-expanded={open}
      aria-controls={open && !loading && options.length > 0 ? listboxId : undefined}
      aria-activedescendant={activeOptionId}
      aria-autocomplete="list"
      autocomplete="off"
      autocorrect="off"
      autocapitalize="none"
      spellcheck={false}
      placeholder={compact ? t.dialogue.omniboxShortPlaceholder : t.dialogue.omniboxPlaceholder}
      value={query}
      oninput={handleInput}
      oncompositionstart={() => {
        composing = true;
      }}
      oncompositionend={handleCompositionEnd}
      onfocus={() => {
        focused = true;
        if (query.trim().length > 0) {
          scheduleFetch(query, 0);
        }
      }}
      onblur={() => {
        focused = false;
        composing = false;
        cancelPending();
        open = false;
        loading = false;
        activeIndex = -1;
      }}
      onkeydown={handleKeydown}
      class={cn(
        "w-full min-w-0 rounded-lg border border-input bg-card text-base text-foreground transition-colors outline-none placeholder:text-xs placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 md:text-sm md:placeholder:text-sm",
        compact ? "h-8 pl-8" : "h-10 pl-9",
        query.length > 0
          ? compact
            ? "pr-8"
            : "pr-9"
          : showSlashHint
            ? "pr-2.5 sm:pr-8"
            : "pr-2.5",
      )}
    />
    {#if query.length > 0}
      <button
        type="button"
        aria-label={t.dialogue.omniboxClear}
        title={t.dialogue.omniboxClear}
        onpointerdown={(event) => event.preventDefault()}
        onclick={handleClear}
        class={cn(
          "absolute inline-flex items-center justify-center rounded-sm text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
          compact ? "right-1.5 size-5" : "right-2 size-6",
        )}
      >
        <X class="size-3.5" aria-hidden="true" />
      </button>
    {:else if showSlashHint}
      <kbd
        aria-hidden="true"
        class="pointer-events-none absolute top-1/2 right-2 hidden -translate-y-1/2 items-center rounded border border-border bg-surface-subtle px-1.5 py-px font-mono text-[10px] font-medium text-muted-foreground sm:inline-flex"
      >
        /
      </kbd>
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
              {const idx = $derived(globalIndexOf(opt.id))}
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
                  {#if opt.matchKind === "chapter"}
                    <BookOpen class="size-3.5 shrink-0 text-primary" aria-hidden="true" />
                  {:else if opt.matchKind === "series"}
                    <Layers class="size-3.5 shrink-0 text-primary" aria-hidden="true" />
                  {:else if opt.matchKind === "activity"}
                    <Calendar class="size-3.5 shrink-0 text-primary" aria-hidden="true" />
                  {:else}
                    <MessagesSquare class="size-3.5 shrink-0 text-primary" aria-hidden="true" />
                  {/if}
                  <span
                    lang={opt.labelIsData ? dataLang : undefined}
                    class="min-w-0 truncate font-medium"
                  >
                    {opt.label}
                  </span>
                </span>
                <span
                  class="flex max-w-[45%] shrink-0 items-center gap-1 truncate text-[11px] text-muted-foreground"
                >
                  {#if opt.metaPrefix !== null}
                    <span class="shrink-0">{opt.metaPrefix}</span>
                  {/if}
                  {#if opt.metaPrefix !== null && opt.metaDataTitle !== null}
                    <span aria-hidden="true">·</span>
                  {/if}
                  {#if opt.metaDataTitle !== null}
                    <span lang={dataLang} class="min-w-0 truncate">{opt.metaDataTitle}</span>
                  {/if}
                  {#if opt.metaCode !== null}
                    <span lang="en" class="truncate font-mono">{opt.metaCode}</span>
                  {/if}
                </span>
              </button>
            {/each}
          {/if}

          {#if tagOptions.length > 0}
            <div
              class={cn(
                "px-2.5 py-1 text-[11px] font-semibold tracking-wide text-muted-foreground",
                collectionOptions.length > 0 ? "mt-1 border-t border-border-subtle pt-2" : "",
              )}
            >
              {t.dialogue.omniboxTagsGroup}
            </div>
            {#each tagOptions as opt (opt.id)}
              {const idx = $derived(globalIndexOf(opt.id))}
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
                  <Tag class="size-3.5 shrink-0 text-primary" aria-hidden="true" />
                  <span class="min-w-0 truncate font-medium">{opt.label}</span>
                </span>
                <span
                  lang="en"
                  class="max-w-[45%] shrink-0 truncate font-mono text-[11px] text-muted-foreground"
                >
                  {opt.tagCode}
                </span>
              </button>
            {/each}
          {/if}

          {#if poolOptions.length > 0}
            <div
              class={cn(
                "px-2.5 py-1 text-[11px] font-semibold tracking-wide text-muted-foreground",
                collectionOptions.length > 0 || tagOptions.length > 0
                  ? "mt-1 border-t border-border-subtle pt-2"
                  : "",
              )}
            >
              {t.dialogue.omniboxPoolsGroup}
            </div>
            {#each poolOptions as opt (opt.id)}
              {const idx = $derived(globalIndexOf(opt.id))}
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
                  <Globe class="size-3.5 shrink-0 text-primary" aria-hidden="true" />
                  <span class="min-w-0 truncate font-medium">{opt.label}</span>
                </span>
                <span
                  lang="en"
                  class="shrink-0 truncate font-mono text-[11px] text-muted-foreground"
                >
                  {opt.poolId}
                </span>
              </button>
            {/each}
          {/if}

          {#if speakerOptions.length > 0}
            <div
              class={cn(
                "px-2.5 py-1 text-[11px] font-semibold tracking-wide text-muted-foreground",
                collectionOptions.length > 0 || tagOptions.length > 0 || poolOptions.length > 0
                  ? "mt-1 border-t border-border-subtle pt-2"
                  : "",
              )}
            >
              {t.dialogue.omniboxSpeakersGroup}
            </div>
            {#each speakerOptions as opt (opt.id)}
              {const idx = $derived(globalIndexOf(opt.id))}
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
