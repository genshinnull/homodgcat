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
  import { DebouncedAbort, handleComboboxKeydown } from "@/components/shared/combobox.svelte.ts";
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

  let p: Props = $props();
  const scopeKey = $derived(`${p.channel}:${p.locale}`);
  let query = $derived.by(() => (void scopeKey, ""));
  let open = $derived.by(() => (void scopeKey, false));
  let loading = $derived.by(() => (void scopeKey, false));
  let options = $derived.by<readonly JumpOption[]>(() => (void scopeKey, []));
  let activeIndex = $derived.by(() => (void scopeKey, -1));
  let focused = $state(false);
  let inputEl = $state<HTMLInputElement | null>(null);
  let composing = false;
  const pending = new DebouncedAbort();

  const dataLang = $derived(localeToHtmlLang(p.locale));
  const activeOptionId = $derived(
    open && activeIndex >= 0 && activeIndex < options.length
      ? `dialogue-quick-jump-opt-${activeIndex}`
      : undefined,
  );
  const showSlashHint = $derived(Boolean(p.enableSlashShortcut) && query.length === 0 && !focused);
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

  const closeMenu = (): void => {
    pending.cancel();
    open = false;
    loading = false;
    activeIndex = -1;
  };
  const cleanup: Attachment = () => (void scopeKey, () => (pending.cancel(), (composing = false)));
  const isEditable = (target: EventTarget | null): boolean =>
    target instanceof HTMLElement &&
    (target.isContentEditable ||
      target.closest("[contenteditable=''], [contenteditable='true']") !== null ||
      /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName));

  function handleWindowKeydown(e: KeyboardEvent): void {
    if (
      !p.enableSlashShortcut ||
      e.key !== "/" ||
      e.ctrlKey ||
      e.metaKey ||
      e.altKey ||
      e.isComposing ||
      !inputEl ||
      isEditable(e.target) ||
      isEditable(typeof document !== "undefined" ? document.activeElement : null) ||
      (typeof document !== "undefined" && document.querySelector("dialog[open]") !== null)
    ) {
      return;
    }
    e.preventDefault();
    inputEl.focus();
    inputEl.select();
  }

  const makePool = (id: string, label: string, href: string): JumpOption => ({
    id: `pool-${id}`,
    group: "pool",
    icon: Globe,
    label,
    metaCode: id,
    href,
  });

  const localOpts = (cleaned: string, excluded: ReadonlySet<string>) => ({
    tags: matchQuickJumpTags(cleaned, i18n.t, p.questTags ?? []).map((m): JumpOption => ({
      id: `tag-${m.tag}`,
      group: "tag",
      icon: Tag,
      label: m.label,
      metaCode: m.tag,
      href: buildDialogueTagUrl(m.tag, p.locale, p.channel),
    })),
    pools: matchQuickJumpPools(cleaned, i18n.t, excluded).map((m) =>
      makePool(
        m.collectionId,
        m.label,
        buildDialogueCollectionUrl(m.collectionId, { channel: p.channel, locale: p.locale }),
      ),
    ),
  });

  const applyOptions = (next: readonly JumpOption[]): void => {
    options = next;
    activeIndex = next.length > 0 ? 0 : -1;
    loading = false;
  };

  function scheduleFetch(raw: string, delayMs = 180): void {
    pending.cancel();
    const cleaned = raw.trim().slice(0, MAX_AUTOCOMPLETE_QUERY_CHARS);
    if (!cleaned) {
      closeMenu();
      options = [];
      return;
    }
    open = true;
    loading = true;
    activeIndex = -1;
    pending.schedule((signal) => {
      const get = <T>(path: string, limit: number): Promise<T> =>
        fetch(
          buildHelperUrl(
            path,
            { q: cleaned, channel: p.channel, locale: p.locale, limit },
            p.shortSha,
          ),
          { signal },
        ).then((r) => (r.ok ? (r.json() as Promise<T>) : ({ items: [] } as T)));

      void Promise.all([
        get<CollectionAutocompleteResponse>("/_internal/autocomplete/collections", 8),
        get<SpeakerAutocompleteResponse>("/_internal/autocomplete/speakers", 5),
      ])
        .then(([collData, spData]) => {
          if (signal.aborted) return;
          const colls: JumpOption[] = [];
          const pools: JumpOption[] = [];
          const seenPools: string[] = [];
          collData.items.forEach((hit, i) => {
            const m = mapCollectionHit(hit, i18n.t, { channel: p.channel, locale: p.locale });
            if (!m) return;
            if (m.kind === "pool") {
              if (!seenPools.includes(m.targetId)) {
                seenPools.push(m.targetId);
                pools.push(makePool(m.targetId, m.label, m.href));
              }
            } else {
              colls.push({
                ...m,
                id: `${m.kind}-${m.targetId}-${i}`,
                group: "collection",
                icon: COLLECTION_ICONS[m.kind] ?? MessagesSquare,
              });
            }
          });
          const local = localOpts(cleaned, new Set(seenPools));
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
              createDefaultSearchState({
                channel: p.channel,
                locale: p.locale,
                speaker_name: sp.name,
              }),
            ),
          }));
          applyOptions([...colls, ...local.tags, ...pools, ...local.pools, ...speakers]);
        })
        .catch(() => {
          if (signal.aborted) return;
          const local = localOpts(cleaned, new Set());
          applyOptions([...local.tags, ...local.pools]);
        });
    }, delayMs);
  }

  const navigateOption = (opt: JumpOption): void => (closeMenu(), router.get(opt.href));
  const onInput = (e: Event & { currentTarget: HTMLInputElement }): void => {
    query = e.currentTarget.value;
    if (!composing && !(e instanceof InputEvent && e.isComposing)) scheduleFetch(query);
  };
  const onKeydown = (event: KeyboardEvent): void =>
    handleComboboxKeydown(event, {
      composing,
      open,
      loading,
      count: options.length,
      activeIndex,
      canOpen: query.trim().length > 0,
      onOpen: () => scheduleFetch(query, 0),
      onIndex: (idx) => (activeIndex = idx),
      onPick: (idx) => options[idx] && navigateOption(options[idx]),
      onClose: closeMenu,
    });
  const clearQuery = (): void => {
    closeMenu();
    query = "";
    options = [];
    inputEl?.focus();
  };
</script>

<svelte:window onkeydown={handleWindowKeydown} />

<div {@attach cleanup} class={cn("relative w-full", p.class)}>
  <div class="relative flex items-center">
    <Search
      class={cn("ui-input-icon", p.compact ? "left-2.5" : "left-3 size-4")}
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
      placeholder={p.compact
        ? i18n.t.dialogue.omniboxShortPlaceholder
        : i18n.t.dialogue.omniboxPlaceholder}
      value={query}
      oninput={onInput}
      oncompositionstart={() => (composing = true)}
      oncompositionend={(e) => {
        composing = false;
        query = e.currentTarget.value;
        scheduleFetch(query);
      }}
      onfocus={() => ((focused = true), query.trim() && scheduleFetch(query, 0))}
      onblur={() => ((focused = false), (composing = false), closeMenu())}
      onkeydown={onKeydown}
      class={cn(
        "ui-input",
        p.compact ? "pl-8" : "h-10 pl-9",
        query.length > 0 ? (p.compact ? "pr-8" : "pr-9") : showSlashHint && "sm:pr-8",
      )}
    />
    {#if query.length > 0}
      <button
        type="button"
        aria-label={i18n.t.dialogue.omniboxClear}
        title={i18n.t.dialogue.omniboxClear}
        onpointerdown={(e) => e.preventDefault()}
        onclick={clearQuery}
        class={cn("ui-clear-btn", !p.compact && "right-2 size-6")}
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
    <div class="ui-popover-list mt-1.5 max-h-80 rounded-xl p-1.5 shadow-lg">
      {#if loading}
        <div
          role="status"
          class="flex items-center gap-2 px-3 py-2.5 text-xs text-muted-foreground"
        >
          <LoaderCircle class="size-3.5 animate-spin" aria-hidden="true" /><span>
            {i18n.t.search.filters.loadingSuggestions}
          </span>
        </div>
      {:else if options.length === 0}
        <div role="status" class="px-3 py-2.5 text-xs text-muted-foreground">
          {i18n.t.search.filters.noSuggestions}
        </div>
      {:else}
        <div id={LISTBOX_ID} role="listbox" aria-label={i18n.t.dialogue.omniboxLabel}>
          {#each visibleGroups as group, gIdx (group.key)}
            <div
              class={cn(
                "px-2.5 py-1 text-[11px] font-semibold tracking-wide text-muted-foreground",
                gIdx > 0 && "mt-1 border-t border-border-subtle pt-2",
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
                data-active={idx === activeIndex ? "" : undefined}
                tabindex={-1}
                onpointerdown={(e) => e.preventDefault()}
                onclick={() => navigateOption(opt)}
                onpointerenter={() => (activeIndex = idx)}
                class="ui-option rounded-lg py-2"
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
                  {#if opt.metaDataTitle}<span lang={dataLang} class="min-w-0 truncate">
                      {opt.metaDataTitle}
                    </span>{/if}
                  {#if opt.metaCode}<span
                      lang={opt.showArrow ? undefined : "en"}
                      class="truncate font-mono"
                    >
                      {opt.metaCode}
                    </span>{/if}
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
