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

  const WRAP_SZ = { xs: "rounded-md", sm: "h-7", md: "h-8", responsive: "" } as const;
  const ITEM_SZ = {
    xs: "h-5 rounded px-1.5 text-[11px]",
    sm: "h-full px-2",
    md: "h-full px-2.5",
    responsive: "h-auto min-h-10 px-2.5 sm:min-h-7 sm:px-2",
  } as const;

  let p: Props = $props();
  const isTablist = $derived(p.role === "tablist");
  const size = $derived(p.size ?? "sm");
  const selectOpt = (opt: SegmentedOption<T>): void => {
    if (!opt.disabled && (p.allowReselect || opt.value !== p.value)) p.onSelect(opt.value);
  };

  function handleKeydown(event: KeyboardEvent, idx: number): void {
    const enabled = p.options.filter((o) => !o.disabled);
    const cur = enabled.findIndex((o) => o.value === p.options[idx]?.value);
    if (enabled.length < 2 || cur < 0) return;
    const nextIdx: Record<string, number> = {
      ArrowRight: (cur + 1) % enabled.length,
      ArrowLeft: (cur - 1 + enabled.length) % enabled.length,
      Home: 0,
      End: enabled.length - 1,
    };
    const next = enabled[nextIdx[event.key] ?? -1];
    if (!next) return;
    event.preventDefault();
    selectOpt(next);
    if (p.idPrefix && typeof document !== "undefined") {
      void tick().then(() => document.getElementById(`${p.idPrefix}-tab-${next.value}`)?.focus());
    }
  }
</script>

<div role={p.role ?? "group"} aria-label={p.ariaLabel} class={cn("ui-seg", WRAP_SZ[size], p.class)}>
  {#each p.options as opt, idx (opt.value)}
    {const active = $derived(p.value === opt.value)}
    {const Icon = $derived(opt.icon)}
    <button
      id={isTablist && p.idPrefix ? `${p.idPrefix}-tab-${opt.value}` : undefined}
      type="button"
      role={isTablist ? "tab" : undefined}
      tabindex={isTablist ? (active ? 0 : -1) : undefined}
      aria-pressed={isTablist ? undefined : active}
      aria-selected={isTablist ? active : undefined}
      aria-controls={isTablist && p.idPrefix ? `${p.idPrefix}-panel-${opt.value}` : undefined}
      disabled={opt.disabled}
      title={opt.title}
      onclick={() => selectOpt(opt)}
      onkeydown={isTablist ? (e) => handleKeydown(e, idx) : undefined}
      class={cn(
        "inline-flex items-center gap-1.5 rounded-md text-xs transition-colors disabled:cursor-not-allowed disabled:opacity-40",
        ITEM_SZ[size],
        p.mono && "font-mono",
        active
          ? "bg-primary font-semibold text-primary-foreground"
          : "text-muted-foreground hover:bg-muted hover:text-foreground",
        p.buttonClass,
      )}
    >
      {#if p.renderLabel}
        {@render p.renderLabel(opt, active)}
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
