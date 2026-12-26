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
  import type { Component } from "svelte";
  import type { Attachment } from "svelte/attachments";

  import { localeToHtmlLang } from "@/components/dialogue/dialogue-ui.ts";
  import type {
    CollectionAutocompleteResponse,
    SpeakerAutocompleteResponse,
  } from "@/generated/types";
  import {
    formatSpeakerCountMeta,
    mapCollectionHit,
    matchQuickJumpPools,
    matchQuickJumpTags,
    MAX_AUTOCOMPLETE_QUERY_CHARS,
  } from "@/lib/dialogue-filter.ts";
  import { buildDialogueCollectionUrl, buildDialogueTagUrl } from "@/lib/dialogue-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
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

  type GroupKey = "collection" | "tag" | "pool" | "speaker";
  type IconComp = Component<{ class?: string; "aria-hidden"?: "true" | boolean }>;

  interface JumpOption {
    readonly id: string;
    readonly group: GroupKey;
    readonly icon: IconComp;
    readonly mutedIcon?: boolean;
    readonly label: string;
    readonly labelIsData?: boolean;
    readonly metaPrefix?: string | null;
    readonly metaDataTitle?: string | null;
    readonly metaCode?: string | null;
    readonly showArrow?: boolean;
    readonly href: string;
  }

  const COLLECTION_ICONS: Readonly<Record<string, IconComp>> = {
    chapter: BookOpen,
    series: Layers,
    activity: Calendar,
  };
  const GROUP_KEYS: readonly GroupKey[] = ["collection", "tag", "pool", "speaker"];
  const LISTBOX_ID = "dialogue-quick-jump-listbox";

  let {
    channel,
    locale,
    shortSha,
    compact = false,
    enableSlashShortcut = false,
    questTags = [],
    class: className,
  }: Props = $props();

  const scopeKey = $derived(`${channel}:${locale}`);
  let query = $derived.by(() => (void scopeKey, ""));
  let open = $derived.by(() => (void scopeKey, false));
  let loading = $derived.by(() => (void scopeKey, false));
  let options = $derived.by<readonly JumpOption[]>(() => (void scopeKey, []));
  let activeIndex = $derived.by(() => (void scopeKey, -1));
  let focused = $state(false);
  let inputEl = $state<HTMLInputElement | null>(null);

  let pendingTimer: ReturnType<typeof setTimeout> | null = null;
  let activeController: AbortController | null = null;
  let composing = false;

  const dataLang = $derived(localeToHtmlLang(locale));
  const activeOptionId = $derived(
    open && activeIndex >= 0 && activeIndex < options.length
      ? `dialogue-quick-jump-opt-${activeIndex}`
      : undefined,
  );
  const showSlashHint = $derived(enableSlashShortcut && query.length === 0 && !focused);
  const visibleGroups = $derived.by(() => {
    const dt = i18n.t.dialogue;
    const headings: Readonly<Record<GroupKey, string>> = {
      collection: dt.omniboxCollectionsGroup,
      tag: dt.omniboxTagsGroup,
      pool: dt.omniboxPoolsGroup,
      speaker: dt.omniboxSpeakersGroup,
    };
    return GROUP_KEYS.map((key) => ({
      key,
      heading: headings[key],
      items: options.map((opt, idx) => ({ opt, idx })).filter((e) => e.opt.group === key),
    })).filter((g) => g.items.length > 0);
  });

  function cancelPending(): void {
    if (pendingTimer !== null) {
      clearTimeout(pendingTimer);
      pendingTimer = null;
    }
    activeController?.abort();
    activeController = null;
  }

  function closeMenu(): void {
    cancelPending();
    open = false;
    loading = false;
    activeIndex = -1;
  }

  const cleanupAttachment: Attachment = () => (
    void scopeKey,
    () => {
      cancelPending();
      composing = false;
    }
  );

  const isEditableTarget = (target: EventTarget | null): boolean =>
    target instanceof HTMLElement &&
    (target.isContentEditable ||
      target.closest("[contenteditable=''], [contenteditable='true']") !== null ||
      /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName));

  function handleWindowKeydown(event: KeyboardEvent): void {
    if (
      !enableSlashShortcut ||
      event.key !== "/" ||
      event.ctrlKey ||
      event.metaKey ||
      event.altKey ||
      event.isComposing ||
      inputEl === null ||
      isEditableTarget(event.target) ||
      isEditableTarget(typeof document !== "undefined" ? document.activeElement : null) ||
      (typeof document !== "undefined" && document.querySelector("dialog[open]") !== null)
    ) {
      return;
    }
    event.preventDefault();
    inputEl.focus();
    inputEl.select();
  }

  const makePoolOption = (id: string, label: string, href: string): JumpOption => ({
    id: `pool-${id}`,
    group: "pool",
    icon: Globe,
    label,
    metaCode: id,
    href,
  });

  const buildLocalOptions = (cleaned: string, excludedPools: ReadonlySet<string>) => ({
    tags: matchQuickJumpTags(cleaned, i18n.t, questTags).map((m): JumpOption => ({
      id: `tag-${m.tag}`,
      group: "tag",
      icon: Tag,
      label: m.label,
      metaCode: m.tag,
      href: buildDialogueTagUrl(m.tag, locale, channel),
    })),
    pools: matchQuickJumpPools(cleaned, i18n.t, excludedPools).map((m) =>
      makePoolOption(
        m.collectionId,
        m.label,
        buildDialogueCollectionUrl(m.collectionId, { channel, locale }),
      ),
    ),
  });

  const applyOptions = (next: readonly JumpOption[]): void => {
    options = next;
    activeIndex = next.length > 0 ? 0 : -1;
    loading = false;
  };

  function scheduleFetch(raw: string, delayMs = 180): void {
    cancelPending();
    const cleaned = raw.trim().slice(0, MAX_AUTOCOMPLETE_QUERY_CHARS);
    if (cleaned.length === 0) {
      closeMenu();
      options = [];
      return;
    }
    open = true;
    loading = true;
    activeIndex = -1;
    pendingTimer = setTimeout(() => {
      pendingTimer = null;
      const controller = new AbortController();
      activeController = controller;
      const fetchJson = <T>(path: string, limit: number): Promise<T> =>
        fetch(buildHelperUrl(path, { q: cleaned, channel, locale, limit }, shortSha), {
          signal: controller.signal,
        }).then((r) => (r.ok ? (r.json() as Promise<T>) : ({ items: [] } as T)));

      void Promise.all([
        fetchJson<CollectionAutocompleteResponse>("/_internal/autocomplete/collections", 8),
        fetchJson<SpeakerAutocompleteResponse>("/_internal/autocomplete/speakers", 5),
      ])
        .then(([collData, spData]) => {
          if (controller.signal.aborted) return;
          const collections: JumpOption[] = [];
          const pools: JumpOption[] = [];
          const seenPoolIds: string[] = [];
          collData.items.forEach((hit, i) => {
            const mapped = mapCollectionHit(hit, i18n.t, { channel, locale });
            if (mapped === null) return;
            if (mapped.kind === "pool") {
              if (!seenPoolIds.includes(mapped.targetId)) {
                seenPoolIds.push(mapped.targetId);
                pools.push(makePoolOption(mapped.targetId, mapped.label, mapped.href));
              }
            } else {
              collections.push({
                id: `${mapped.kind}-${mapped.targetId}-${i}`,
                group: "collection",
                icon: COLLECTION_ICONS[mapped.kind] ?? MessagesSquare,
                label: mapped.label,
                labelIsData: mapped.labelIsData,
                metaPrefix: mapped.metaPrefix,
                metaDataTitle: mapped.metaDataTitle,
                metaCode: mapped.metaCode,
                href: mapped.href,
              });
            }
          });
          const local = buildLocalOptions(cleaned, new Set(seenPoolIds));
          const speakers: JumpOption[] = spData.items.map((sp, i) => ({
            id: `sp-${sp.name}-${i}`,
            group: "speaker",
            icon: User,
            mutedIcon: true,
            label: sp.name,
            labelIsData: true,
            metaCode: formatSpeakerCountMeta(sp, i18n.t, i18n.num, true),
            showArrow: true,
            href: buildTextSearchUrl(
              createDefaultSearchState({ channel, locale, speaker_name: sp.name }),
            ),
          }));
          applyOptions([...collections, ...local.tags, ...pools, ...local.pools, ...speakers]);
        })
        .catch(() => {
          if (controller.signal.aborted) return;
          const local = buildLocalOptions(cleaned, new Set());
          applyOptions([...local.tags, ...local.pools]);
        });
    }, delayMs);
  }

  function navigateToOption(opt: JumpOption): void {
    closeMenu();
    router.get(opt.href);
  }

  function handleKeydown(event: KeyboardEvent): void {
    if (composing || event.isComposing || event.keyCode === 229 || event.key === "Process") return;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      if (!open && query.trim().length > 0) scheduleFetch(query, 0);
      else if (options.length > 0) activeIndex = (activeIndex + 1) % options.length;
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      if (open && options.length > 0) {
        activeIndex = activeIndex > 0 ? activeIndex - 1 : options.length - 1;
      }
    } else if (event.key === "Enter" && open && !loading && activeIndex >= 0) {
      const picked = options[activeIndex];
      if (picked !== undefined) {
        event.preventDefault();
        navigateToOption(picked);
      }
    } else if (event.key === "Escape" && open) {
      event.preventDefault();
      closeMenu();
    }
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
      aria-label={i18n.t.dialogue.omniboxLabel}
      aria-expanded={open}
      aria-controls={open && !loading && options.length > 0 ? LISTBOX_ID : undefined}
      aria-activedescendant={activeOptionId}
      aria-autocomplete="list"
      autocomplete="off"
      autocorrect="off"
      autocapitalize="none"
      spellcheck={false}
      placeholder={compact
        ? i18n.t.dialogue.omniboxShortPlaceholder
        : i18n.t.dialogue.omniboxPlaceholder}
      value={query}
      oninput={(event) => {
        query = event.currentTarget.value;
        if (!composing && !(event instanceof InputEvent && event.isComposing)) {
          scheduleFetch(query);
        }
      }}
      oncompositionstart={() => {
        composing = true;
      }}
      oncompositionend={(event) => {
        composing = false;
        query = event.currentTarget.value;
        scheduleFetch(query);
      }}
      onfocus={() => {
        focused = true;
        if (query.trim().length > 0) scheduleFetch(query, 0);
      }}
      onblur={() => {
        focused = false;
        composing = false;
        closeMenu();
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
        aria-label={i18n.t.dialogue.omniboxClear}
        title={i18n.t.dialogue.omniboxClear}
        onpointerdown={(e) => e.preventDefault()}
        onclick={() => {
          closeMenu();
          query = "";
          options = [];
          inputEl?.focus();
        }}
        class={cn(
          "absolute inline-flex items-center justify-center rounded-sm text-muted-foreground transition-colors hover:bg-muted hover:text-foreground",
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
          <span>{i18n.t.search.filters.loadingSuggestions}</span>
        </div>
      {:else if options.length === 0}
        <div role="status" class="px-3 py-2.5 text-xs text-muted-foreground">
          {i18n.t.search.filters.noSuggestions}
        </div>
      {:else}
        <div id={LISTBOX_ID} role="listbox" aria-label={i18n.t.dialogue.omniboxLabel}>
          {#each visibleGroups as group, groupIdx (group.key)}
            <div
              class={cn(
                "px-2.5 py-1 text-[11px] font-semibold tracking-wide text-muted-foreground",
                groupIdx > 0 && "mt-1 border-t border-border-subtle pt-2",
              )}
            >
              {group.heading}
            </div>
            {#each group.items as { opt, idx } (opt.id)}
              {const Icon = $derived(opt.icon)}
              <button
                type="button"
                id={`dialogue-quick-jump-opt-${idx}`}
                role="option"
                aria-selected={idx === activeIndex}
                tabindex={-1}
                onpointerdown={(e) => e.preventDefault()}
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
                  <Icon
                    class={cn(
                      "size-3.5 shrink-0",
                      opt.mutedIcon ? "text-muted-foreground" : "text-primary",
                    )}
                    aria-hidden="true"
                  />
                  <span
                    lang={opt.labelIsData ? dataLang : undefined}
                    class="min-w-0 truncate font-medium"
                  >
                    {opt.label}
                  </span>
                </span>
                <span
                  class="inline-flex max-w-[45%] shrink-0 items-center gap-1 truncate text-[11px] text-muted-foreground"
                >
                  {#if opt.metaPrefix}<span class="shrink-0">{opt.metaPrefix}</span>{/if}
                  {#if opt.metaPrefix && opt.metaDataTitle}<span aria-hidden="true">·</span>{/if}
                  {#if opt.metaDataTitle}
                    <span lang={dataLang} class="min-w-0 truncate">{opt.metaDataTitle}</span>
                  {/if}
                  {#if opt.metaCode}
                    <span lang={opt.showArrow ? undefined : "en"} class="truncate font-mono">
                      {opt.metaCode}
                    </span>
                  {/if}
                  {#if opt.showArrow}<ArrowUpRight
                      class="size-3 shrink-0"
                      aria-hidden="true"
                    />{/if}
                </span>
              </button>
            {/each}
          {/each}
        </div>
      {/if}
    </div>
  {/if}
</div>
