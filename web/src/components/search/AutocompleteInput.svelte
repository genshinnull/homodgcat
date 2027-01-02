<script lang="ts" module>
  export function computeDropdownPlacement(
    rectTop: number,
    rectBottom: number,
    vpTop: number,
    vpBottom: number,
    pad = 12,
    cap = 240,
    flipThreshold = 260,
  ): Readonly<{ dropUp: boolean; maxHeight: number }> {
    const spaceBelow = Math.max(0, vpBottom - rectBottom - pad);
    const spaceAbove = Math.max(0, rectTop - vpTop - pad);
    const dropUp = spaceBelow < flipThreshold && spaceAbove > spaceBelow;
    const avail = dropUp ? spaceAbove : spaceBelow;
    return { dropUp, maxHeight: Math.min(cap, Math.floor(avail)) };
  }
</script>

<script lang="ts" generics="T">
  import type { Attachment } from "svelte/attachments";

  import { camelWbr } from "@/components/shared";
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
  let anchorEl: HTMLDivElement | null = null;
  let dropUp = $state(false);
  let dropMaxH = $state<number | null>(null);
  let composing = false;
  const isOpen = $derived(ui.open && !p.disabled);
  const showClear = $derived(!p.disabled && (p.value.length > 0 || inputText.length > 0));
  const reset = (clear = false) => {
    composing = ui.open = ui.loading = false;
    fetcher.cancel();
    ui.idx = -1;
    if (clear) items = [];
  };
  function updatePlacement(): void {
    if (typeof window === "undefined" || !anchorEl) return;
    const rect = anchorEl.getBoundingClientRect();
    const vv = window.visualViewport;
    const vpTop = vv ? vv.offsetTop : 0;
    const vpBottom = vv ? vv.offsetTop + vv.height : window.innerHeight;
    const placed = computeDropdownPlacement(rect.top, rect.bottom, vpTop, vpBottom);
    dropUp = placed.dropUp;
    dropMaxH = placed.maxHeight;
  }
  const placeDropdown: Attachment<HTMLDivElement> = () => {
    void items;
    void ui.loading;
    updatePlacement();
    if (typeof window === "undefined") return;
    const vv = window.visualViewport;
    window.addEventListener("resize", updatePlacement, { passive: true });
    window.addEventListener("scroll", updatePlacement, { passive: true, capture: true });
    vv?.addEventListener("resize", updatePlacement);
    vv?.addEventListener("scroll", updatePlacement);
    return () => {
      window.removeEventListener("resize", updatePlacement);
      window.removeEventListener("scroll", updatePlacement, true);
      vv?.removeEventListener("resize", updatePlacement);
      vv?.removeEventListener("scroll", updatePlacement);
    };
  };
  function onFocus(e: FocusEvent & { currentTarget: HTMLInputElement }): void {
    if (p.disabled) return;
    if (typeof window !== "undefined") {
      const mobile = window.matchMedia?.("(max-width: 40rem), (pointer: coarse)")?.matches ?? false;
      if (mobile) {
        const vv = window.visualViewport;
        const vpTop = vv ? vv.offsetTop : 0;
        const vpBottom = vv ? vv.offsetTop + vv.height : window.innerHeight;
        const rect = e.currentTarget.getBoundingClientRect();
        if (rect.bottom > vpBottom - 180 || rect.top < vpTop + 60) {
          const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches ?? false;
          e.currentTarget.scrollIntoView({
            block: "center",
            behavior: reduced ? "auto" : "smooth",
          });
        }
      }
    }
    if (inputText.trim()) scheduleFetch(inputText, 0);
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
    const q = raw.trim();
    if (p.disabled) return;
    if (!q) return reset(true);
    updatePlacement();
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
  <div bind:this={anchorEl} class="relative flex items-center">
    <input
      id={p.id}
      type="text"
      role="combobox"
      aria-expanded={isOpen}
      aria-controls={isOpen && !ui.loading && items.length ? `${p.id}-listbox` : undefined}
      aria-activedescendant={
        isOpen && ui.idx >= 0 && ui.idx < items.length ? `${p.id}-option-${ui.idx}` : undefined
      }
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
      onfocus={onFocus}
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
    {#if isOpen}
      <div
        {@attach placeDropdown}
        style:--ac-max-h={dropMaxH !== null ? `${dropMaxH}px` : undefined}
        class={cn(
          "ui-popover-list max-h-(--ac-max-h,15rem)",
          dropUp && "top-auto bottom-full mt-0 mb-1",
        )}
      >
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
                  class={cn(
                    "ui-option min-h-11 py-2 sm:min-h-0 sm:py-1.5",
                    meta &&
                      "flex-col items-start justify-center gap-0.5 sm:flex-row sm:items-center sm:justify-between sm:gap-2",
                  )}
                >
                  <span
                    lang={p.optionLang}
                    class="min-w-0 flex-1 leading-snug font-medium break-words"
                  >
                    {@render camelWbr(labelOf(item))}
                  </span>
                  {#if meta}<span class="ui-meta max-w-full shrink-0 truncate">{meta}</span>{/if}
                </button>
              </li>
            {/each}
          </ul>
        {/if}
      </div>
    {/if}
  </div>
  {#if p.hint}<p class="text-xs text-muted-foreground">{p.hint}</p>{/if}
</div>
