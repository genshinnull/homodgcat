<script lang="ts" generics="T">
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import X from "@lucide/svelte/icons/x";
  import type { Attachment } from "svelte/attachments";

  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    id: string;
    label: string;
    placeholder: string;
    value: string;
    optionLang?: string;
    disabled?: boolean;
    fetchItems: (query: string, signal: AbortSignal) => Promise<readonly T[]>;
    getItemKey: (item: T) => string;
    getItemLabel: (item: T) => string;
    getItemMeta?: (item: T) => string;
    onSelect: (item: T) => void;
    onClear: () => void;
  }

  let {
    id,
    label,
    placeholder,
    value,
    optionLang,
    disabled = false,
    fetchItems,
    getItemKey,
    getItemLabel,
    getItemMeta,
    onSelect,
    onClear,
  }: Props = $props();

  let inputText = $derived(value);
  let open = $derived.by(() => {
    void disabled;
    return false;
  });
  let loading = $derived.by(() => {
    void disabled;
    return false;
  });
  let items = $state.raw<readonly T[]>([]);
  let activeIndex = $derived.by(() => {
    void disabled;
    return -1;
  });

  let pendingTimer: ReturnType<typeof setTimeout> | null = null;
  let activeController: AbortController | null = null;
  let composing = false;

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const listboxId = $derived(`${id}-listbox`);
  const isOpen = $derived(open && !disabled);
  const activeOptionId = $derived(
    isOpen && activeIndex >= 0 && activeIndex < items.length
      ? `${id}-option-${activeIndex}`
      : undefined,
  );
  const showClearButton = $derived(!disabled && (value.length > 0 || inputText.length > 0));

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

  const managePendingFetch: Attachment = () => {
    if (disabled) {
      composing = false;
      cancelPending();
    }
    return () => {
      cancelPending();
    };
  };

  function closeDropdown(): void {
    open = false;
    activeIndex = -1;
  }

  function scheduleFetch(rawQuery: string, delayMs = 180): void {
    cancelPending();
    if (disabled) {
      return;
    }
    const query = rawQuery.trim();
    if (query.length === 0) {
      items = [];
      loading = false;
      activeIndex = -1;
      open = false;
      return;
    }
    open = true;
    loading = true;
    items = [];
    activeIndex = -1;
    pendingTimer = setTimeout(() => {
      pendingTimer = null;
      const controller = new AbortController();
      activeController = controller;
      void fetchItems(query, controller.signal)
        .then((results) => {
          if (controller.signal.aborted) {
            return;
          }
          items = results;
          activeIndex = results.length > 0 ? 0 : -1;
          loading = false;
        })
        .catch(() => {
          if (controller.signal.aborted) {
            return;
          }
          items = [];
          activeIndex = -1;
          loading = false;
        });
    }, delayMs);
  }

  function selectItem(item: T): void {
    cancelPending();
    inputText = getItemLabel(item);
    closeDropdown();
    onSelect(item);
  }

  function handleInput(event: Event): void {
    const target = event.currentTarget;
    if (!(target instanceof HTMLInputElement)) {
      return;
    }
    inputText = target.value;
    if (composing || (event instanceof InputEvent && event.isComposing)) {
      return;
    }
    scheduleFetch(inputText);
  }

  function handleCompositionEnd(event: CompositionEvent): void {
    composing = false;
    const target = event.currentTarget;
    if (target instanceof HTMLInputElement) {
      inputText = target.value;
      scheduleFetch(inputText);
    }
  }

  function handleFocus(): void {
    if (disabled) {
      return;
    }
    if (inputText.trim().length > 0) {
      scheduleFetch(inputText, 0);
    }
  }

  function handleBlur(): void {
    composing = false;
    cancelPending();
    loading = false;
    closeDropdown();
    if (inputText !== value) {
      inputText = value;
    }
  }

  function handleClear(): void {
    composing = false;
    cancelPending();
    inputText = "";
    items = [];
    loading = false;
    closeDropdown();
    onClear();
  }

  function handleKeydown(event: KeyboardEvent): void {
    if (
      disabled ||
      composing ||
      event.isComposing ||
      event.keyCode === 229 ||
      event.key === "Process"
    ) {
      return;
    }
    if (event.key === "ArrowDown") {
      event.preventDefault();
      if (!isOpen && inputText.trim().length > 0) {
        scheduleFetch(inputText, 0);
        return;
      }
      if (items.length > 0) {
        activeIndex = activeIndex < items.length - 1 ? activeIndex + 1 : 0;
      }
      return;
    }
    if (event.key === "ArrowUp") {
      event.preventDefault();
      if (isOpen && items.length > 0) {
        activeIndex = activeIndex > 0 ? activeIndex - 1 : items.length - 1;
      }
      return;
    }
    if (event.key === "Enter") {
      if (isOpen && !loading && activeIndex >= 0) {
        const picked = items[activeIndex];
        if (picked !== undefined) {
          event.preventDefault();
          selectItem(picked);
        }
      }
      return;
    }
    if (event.key === "Escape" && isOpen) {
      event.preventDefault();
      closeDropdown();
    }
  }
</script>

<div {@attach managePendingFetch} class="relative flex flex-col gap-1">
  <label for={id} class="text-xs font-medium text-muted-foreground">{label}</label>
  <div class="relative flex items-center">
    <input
      {id}
      type="text"
      role="combobox"
      aria-expanded={isOpen}
      aria-controls={isOpen && !loading && items.length > 0 ? listboxId : undefined}
      aria-activedescendant={activeOptionId}
      aria-autocomplete="list"
      autocomplete="off"
      autocorrect="off"
      autocapitalize="none"
      spellcheck={false}
      {placeholder}
      {disabled}
      value={inputText}
      oninput={handleInput}
      oncompositionstart={() => {
        composing = true;
      }}
      oncompositionend={handleCompositionEnd}
      onfocus={handleFocus}
      onblur={handleBlur}
      onkeydown={handleKeydown}
      class={cn(
        "h-8 w-full min-w-0 rounded-md border border-input bg-card px-2.5 text-base text-foreground outline-none placeholder:text-xs placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/40 disabled:cursor-not-allowed disabled:bg-muted disabled:text-muted-foreground md:text-sm md:placeholder:text-sm",
        showClearButton ? "pr-8" : "",
      )}
    />
    {#if showClearButton}
      <button
        type="button"
        aria-label={formatMessage(t.search.filters.chipRemove, { label })}
        onpointerdown={(event) => event.preventDefault()}
        onclick={handleClear}
        class="absolute right-1 inline-flex size-6 items-center justify-center rounded-sm text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
      >
        <X class="size-3.5" aria-hidden="true" />
      </button>
    {/if}
  </div>

  {#if isOpen}
    <div
      class="absolute top-full right-0 left-0 z-40 mt-1 max-h-60 overflow-y-auto rounded-lg border border-border bg-popover p-1 text-popover-foreground shadow-md"
    >
      {#if loading}
        <div
          role="status"
          class="flex items-center gap-2 px-2.5 py-2 text-xs text-muted-foreground"
        >
          <LoaderCircle class="size-3.5 animate-spin" aria-hidden="true" />
          <span>{t.search.filters.loadingSuggestions}</span>
        </div>
      {:else if items.length === 0}
        <div role="status" class="px-2.5 py-2 text-xs text-muted-foreground">
          {t.search.filters.noSuggestions}
        </div>
      {:else}
        <ul id={listboxId} role="listbox" aria-label={label}>
          {#each items as item, index (getItemKey(item))}
            {const meta = $derived(getItemMeta?.(item))}
            <li role="none">
              <button
                type="button"
                id={`${id}-option-${index}`}
                role="option"
                aria-selected={index === activeIndex}
                tabindex={-1}
                onpointerdown={(event) => event.preventDefault()}
                onclick={() => selectItem(item)}
                onpointerenter={() => {
                  activeIndex = index;
                }}
                class={cn(
                  "flex w-full cursor-pointer items-center justify-between gap-2 rounded-md px-2.5 py-1.5 text-left text-xs transition-colors",
                  index === activeIndex
                    ? "bg-accent text-accent-foreground"
                    : "text-popover-foreground hover:bg-muted",
                )}
              >
                <span lang={optionLang} class="min-w-0 truncate font-medium">
                  {getItemLabel(item)}
                </span>
                {#if meta}
                  <span class="shrink-0 font-mono text-xs text-muted-foreground">{meta}</span>
                {/if}
              </button>
            </li>
          {/each}
        </ul>
      {/if}
    </div>
  {/if}
</div>
