<script lang="ts" module>
  import type { Component } from "svelte";

  export interface SegmentedOption<T extends string | number = string> {
    readonly value: T;
    readonly label: string;
    readonly title?: string;
    readonly disabled?: boolean;
    readonly lang?: string;
    readonly badge?: string | number;
    readonly icon?: Component<{ class?: string; "aria-hidden"?: "true" | boolean }>;
  }
</script>

<script lang="ts" generics="T extends string | number">
  import { tick, type Snippet } from "svelte";

  import { cn } from "@/lib/utils.ts";

  interface Props {
    options: readonly SegmentedOption<T>[];
    value: T;
    onSelect: (next: T) => void;
    ariaLabel: string;
    size?: "xs" | "sm" | "md" | "responsive";
    mono?: boolean;
    role?: "group" | "tablist";
    idPrefix?: string;
    allowReselect?: boolean;
    class?: string;
    buttonClass?: string;
    renderLabel?: Snippet<[SegmentedOption<T>, boolean]>;
  }

  const WRAP_SIZES = {
    xs: "rounded-md",
    sm: "h-7 rounded-lg",
    md: "h-8 rounded-lg",
    responsive: "rounded-lg",
  } as const;
  const ITEM_SIZES = {
    xs: "h-5 rounded px-1.5 text-[11px]",
    sm: "h-full rounded-md px-2 text-xs",
    md: "h-full rounded-md px-2.5 text-xs",
    responsive: "min-h-10 rounded-md px-2.5 text-xs sm:min-h-7 sm:px-2",
  } as const;

  let {
    options,
    value,
    onSelect,
    ariaLabel,
    size = "sm",
    mono = false,
    role = "group",
    idPrefix,
    allowReselect = false,
    class: className,
    buttonClass,
    renderLabel,
  }: Props = $props();

  const isTablist = $derived(role === "tablist");
  const selectOpt = (opt: SegmentedOption<T>): void => {
    if (!opt.disabled && (allowReselect || opt.value !== value)) onSelect(opt.value);
  };

  function handleKeydown(event: KeyboardEvent, idx: number): void {
    const enabled = options.filter((o) => !o.disabled);
    const cur = enabled.findIndex((o) => o.value === options[idx]?.value);
    if (enabled.length < 2 || cur < 0) return;
    const nextIdx =
      event.key === "ArrowRight"
        ? (cur + 1) % enabled.length
        : event.key === "ArrowLeft"
          ? (cur - 1 + enabled.length) % enabled.length
          : event.key === "Home"
            ? 0
            : event.key === "End"
              ? enabled.length - 1
              : -1;
    if (nextIdx < 0) return;
    event.preventDefault();
    const next = enabled[nextIdx]!;
    selectOpt(next);
    if (idPrefix && typeof document !== "undefined") {
      void tick().then(() => document.getElementById(`${idPrefix}-tab-${next.value}`)?.focus());
    }
  }
</script>

<div
  {role}
  aria-label={ariaLabel}
  class={cn(
    "inline-flex shrink-0 items-center gap-0.5 border border-border bg-surface-subtle p-0.5",
    WRAP_SIZES[size],
    className,
  )}
>
  {#each options as opt, idx (opt.value)}
    {const active = $derived(value === opt.value)}
    {const Icon = $derived(opt.icon)}
    <button
      id={isTablist && idPrefix ? `${idPrefix}-tab-${opt.value}` : undefined}
      type="button"
      role={isTablist ? "tab" : undefined}
      tabindex={isTablist ? (active ? 0 : -1) : undefined}
      aria-pressed={isTablist ? undefined : active}
      aria-selected={isTablist ? active : undefined}
      aria-controls={isTablist && idPrefix ? `${idPrefix}-panel-${opt.value}` : undefined}
      disabled={opt.disabled}
      title={opt.title}
      onclick={() => selectOpt(opt)}
      onkeydown={isTablist ? (e) => handleKeydown(e, idx) : undefined}
      class={cn(
        "inline-flex items-center gap-1.5 transition-colors disabled:cursor-not-allowed disabled:opacity-40",
        ITEM_SIZES[size],
        mono && "font-mono",
        active
          ? "bg-primary font-semibold text-primary-foreground"
          : "text-muted-foreground hover:bg-muted hover:text-foreground",
        buttonClass,
      )}
    >
      {#if renderLabel}
        {@render renderLabel(opt, active)}
      {:else}
        {#if Icon}<Icon class="size-3.5 shrink-0" aria-hidden="true" />{/if}
        <span lang={opt.lang}>{opt.label}</span>
        {#if opt.badge !== undefined}
          <span class="font-mono text-[10px] tabular-nums opacity-80">{opt.badge}</span>
        {/if}
      {/if}
    </button>
  {/each}
</div>
