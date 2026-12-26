<script lang="ts" generics="T">
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import X from "@lucide/svelte/icons/x";
  import type { Attachment } from "svelte/attachments";

  import { DebouncedAbort, handleComboboxKeydown } from "@/components/shared/combobox.svelte.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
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

  let p: Props = $props();
  const fetcher = new DebouncedAbort();

  let inputText = $derived(p.value);
  let open = $derived.by(() => (void p.disabled, false));
  let loading = $derived.by(() => (void p.disabled, false));
  let activeIndex = $derived.by(() => (void p.disabled, -1));
  let items = $state.raw<readonly T[]>([]);
  let composing = false;

  const f = $derived(i18n.t.search.filters);
  const listboxId = $derived(`${p.id}-listbox`);
  const isOpen = $derived(open && !p.disabled);
  const activeOptionId = $derived(
    isOpen && activeIndex >= 0 && activeIndex < items.length
      ? `${p.id}-option-${activeIndex}`
      : undefined,
  );
  const showClear = $derived(!p.disabled && (p.value.length > 0 || inputText.length > 0));

  function reset(clearItems = false): void {
    composing = false;
    fetcher.cancel();
    open = false;
    loading = false;
    activeIndex = -1;
    if (clearItems) items = [];
  }

  const managePending: Attachment = () => {
    if (p.disabled) {
      composing = false;
      fetcher.cancel();
    }
    return fetcher.cancel;
  };

  function scheduleFetch(raw: string, delayMs = 180): void {
    fetcher.cancel();
    if (p.disabled) return;
    const query = raw.trim();
    if (!query) return reset(true);
    open = true;
    loading = true;
    items = [];
    activeIndex = -1;
    fetcher.schedule(async (signal) => {
      const res = await p.fetchItems(query, signal).catch(() => null);
      if (signal.aborted) return;
      items = res ?? [];
      activeIndex = items.length > 0 ? 0 : -1;
      loading = false;
    }, delayMs);
  }

  function selectItem(item: T): void {
    fetcher.cancel();
    inputText = p.getItemLabel(item);
    open = false;
    activeIndex = -1;
    p.onSelect(item);
  }

  const onInput = (e: Event & { currentTarget: HTMLInputElement }) => {
    inputText = e.currentTarget.value;
    if (!composing && !(e instanceof InputEvent && e.isComposing)) scheduleFetch(inputText);
  };
  const onCompEnd = (e: CompositionEvent & { currentTarget: HTMLInputElement }) => {
    composing = false;
    inputText = e.currentTarget.value;
    scheduleFetch(inputText);
  };
  const onBlur = () => {
    reset();
    if (inputText !== p.value) inputText = p.value;
  };
  const onClearClick = () => {
    reset(true);
    inputText = "";
    p.onClear();
  };
  const onKeydown = (e: KeyboardEvent) => {
    if (p.disabled) return;
    handleComboboxKeydown(e, {
      composing,
      open: isOpen,
      loading,
      count: items.length,
      activeIndex,
      canOpen: inputText.trim().length > 0,
      onOpen: () => scheduleFetch(inputText, 0),
      onIndex: (idx) => (activeIndex = idx),
      onPick: (idx) => items[idx] !== undefined && selectItem(items[idx]),
      onClose: () => {
        open = false;
        activeIndex = -1;
      },
    });
  };
</script>

<div {@attach managePending} class="relative flex flex-col gap-1">
  <label for={p.id} class="ui-kicker">{p.label}</label>
  <div class="relative flex items-center">
    <input
      id={p.id}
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
      placeholder={p.placeholder}
      disabled={p.disabled}
      value={inputText}
      oninput={onInput}
      oncompositionstart={() => (composing = true)}
      oncompositionend={onCompEnd}
      onfocus={() => !p.disabled && inputText.trim() && scheduleFetch(inputText, 0)}
      onblur={onBlur}
      onkeydown={onKeydown}
      class={cn(
        "ui-input rounded-md disabled:bg-muted disabled:text-muted-foreground",
        showClear && "pr-8",
      )}
    />
    {#if showClear}
      <button
        type="button"
        aria-label={i18n.fmt(f.chipRemove, { label: p.label })}
        onpointerdown={(e) => e.preventDefault()}
        onclick={onClearClick}
        class="ui-clear-btn right-1 size-6"
      >
        <X class="size-3.5" aria-hidden="true" />
      </button>
    {/if}
  </div>

  {#if isOpen}
    <div class="ui-popover-list">
      {#if loading || items.length === 0}
        <div
          role="status"
          class="flex items-center gap-2 px-2.5 py-2 text-xs text-muted-foreground"
        >
          {#if loading}<LoaderCircle class="size-3.5 animate-spin" aria-hidden="true" />{/if}
          <span>{loading ? f.loadingSuggestions : f.noSuggestions}</span>
        </div>
      {:else}
        <ul id={listboxId} role="listbox" aria-label={p.label}>
          {#each items as item, idx (p.getItemKey(item))}
            {const meta = $derived(p.getItemMeta?.(item))}
            <li role="none">
              <button
                type="button"
                id={`${p.id}-option-${idx}`}
                role="option"
                aria-selected={idx === activeIndex}
                data-active={idx === activeIndex ? "" : undefined}
                tabindex={-1}
                onpointerdown={(e) => e.preventDefault()}
                onclick={() => selectItem(item)}
                onpointerenter={() => (activeIndex = idx)}
                class="ui-option"
              >
                <span lang={p.optionLang} class="min-w-0 truncate font-medium">
                  {p.getItemLabel(item)}
                </span>
                {#if meta}<span class="ui-meta shrink-0">{meta}</span>{/if}
              </button>
            </li>
          {/each}
        </ul>
      {/if}
    </div>
  {/if}
</div>
