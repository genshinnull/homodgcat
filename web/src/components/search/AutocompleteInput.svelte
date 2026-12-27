<script lang="ts" generics="T">
  import type { Attachment } from "svelte/attachments";

  import { DebouncedAbort, handleComboboxKeydown } from "@/components/shared/combobox.svelte.ts";
  import * as Ic from "@/components/shared/icons.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  const str = (v: T) => String(v);
  let p: {
    id: string;
    label: string;
    placeholder: string;
    value: string;
    optionLang?: string;
    disabled?: boolean;
    hint?: string | null;
    fetchItems: (query: string, signal: AbortSignal) => Promise<readonly T[]>;
    getItemKey?: (item: T) => string;
    getItemLabel?: (item: T) => string;
    getItemMeta?: (item: T) => string;
    onSelect: (item: T) => void;
    onClear?: () => void;
  } = $props();
  const fetcher = new DebouncedAbort();
  const f = $derived(i18n.t.search.filters);
  const keyOf = $derived(p.getItemKey ?? str);
  const labelOf = $derived(p.getItemLabel ?? str);
  let inputText = $derived(p.value);
  const ui = $derived.by(() => {
    void p.disabled;
    const s = $state({ open: false, loading: false, idx: -1 });
    return s;
  });
  let items = $state.raw<readonly T[]>([]);
  let composing = false;
  const isOpen = $derived(ui.open && !p.disabled);
  const showClear = $derived(!p.disabled && (p.value.length > 0 || inputText.length > 0));
  const reset = (clear = false) => {
    composing = ui.open = ui.loading = false;
    fetcher.cancel();
    ui.idx = -1;
    if (clear) items = [];
  };
  const managePending: Attachment = () => {
    if (p.disabled) {
      composing = false;
      fetcher.cancel();
    }
    return fetcher.cancel;
  };
  function scheduleFetch(raw: string, delayMs = 180): void {
    fetcher.cancel();
    const q = raw.trim();
    if (p.disabled) return;
    if (!q) return reset(true);
    ui.open = ui.loading = true;
    items = [];
    ui.idx = -1;
    fetcher.schedule(async (signal) => {
      const res = await p.fetchItems(q, signal).catch(() => null);
      if (signal.aborted) return;
      items = res ?? [];
      ui.idx = items.length ? 0 : -1;
      ui.loading = false;
    }, delayMs);
  }
  const pick = (item: T) => {
    reset();
    inputText = labelOf(item);
    p.onSelect(item);
  };
  const onKeydown = (e: KeyboardEvent) =>
    !p.disabled &&
    handleComboboxKeydown(e, {
      composing,
      open: isOpen,
      loading: ui.loading,
      count: items.length,
      activeIndex: ui.idx,
      canOpen: inputText.trim().length > 0,
      onOpen: () => scheduleFetch(inputText, 0),
      onIndex: (i) => (ui.idx = i),
      onPick: (i) => items[i] !== undefined && pick(items[i]),
      onClose: () => ((ui.open = false), (ui.idx = -1)),
    });
</script>

<div {@attach managePending} class="ui-stack-xs relative">
  <label for={p.id} class="ui-kicker">{p.label}</label>
  <div class="relative flex items-center">
    <input
      id={p.id}
      type="text"
      role="combobox"
      aria-expanded={isOpen}
      aria-controls={isOpen && !ui.loading && items.length ? `${p.id}-listbox` : undefined}
      aria-activedescendant={isOpen && ui.idx >= 0 && ui.idx < items.length
        ? `${p.id}-option-${ui.idx}`
        : undefined}
      aria-autocomplete="list"
      autocomplete="off"
      autocorrect="off"
      autocapitalize="none"
      spellcheck={false}
      placeholder={p.placeholder}
      disabled={p.disabled}
      value={inputText}
      oninput={(e) => {
        inputText = e.currentTarget.value;
        if (!composing && !(e instanceof InputEvent && e.isComposing)) scheduleFetch(inputText);
      }}
      oncompositionstart={() => (composing = true)}
      oncompositionend={(e) => (
        (composing = false),
        scheduleFetch((inputText = e.currentTarget.value))
      )}
      onfocus={() => !p.disabled && inputText.trim() && scheduleFetch(inputText, 0)}
      onblur={() => (reset(), inputText !== p.value && (inputText = p.value))}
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
        onclick={() => (reset(true), (inputText = ""), p.onClear?.())}
        class="ui-clear-btn right-1 size-6"
      >
        <Ic.X class="size-3.5" />
      </button>
    {/if}
  </div>
  {#if p.hint}<p class="text-xs text-muted-foreground">{p.hint}</p>{/if}
  {#if isOpen}
    <div class="ui-popover-list">
      {#if ui.loading || !items.length}
        <div
          role="status"
          class="flex items-center gap-2 px-2.5 py-2 text-xs text-muted-foreground"
        >
          {#if ui.loading}<Ic.LoaderCircle class="size-3.5 animate-spin" />{/if}<span>
            {ui.loading ? f.loadingSuggestions : i18n.t.common.noMatches}
          </span>
        </div>
      {:else}
        <ul id={`${p.id}-listbox`} role="listbox" aria-label={p.label}>
          {#each items as item, idx (keyOf(item))}
            {const meta = $derived(p.getItemMeta?.(item))}
            <li role="none">
              <button
                type="button"
                id={`${p.id}-option-${idx}`}
                role="option"
                aria-selected={idx === ui.idx}
                data-active={idx === ui.idx ? "" : undefined}
                tabindex={-1}
                onpointerdown={(e) => e.preventDefault()}
                onclick={() => pick(item)}
                onpointerenter={() => (ui.idx = idx)}
                class="ui-option"
              >
                <span lang={p.optionLang} class="min-w-0 truncate font-medium">
                  {labelOf(item)}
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
