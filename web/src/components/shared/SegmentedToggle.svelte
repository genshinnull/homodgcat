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

  const WRAP = {
    xs: "rounded-md",
    sm: "h-auto min-h-7",
    md: "h-auto min-h-8",
    responsive: "h-auto",
  } as const;
  const ITEM = {
    xs: "h-auto min-h-5 rounded px-1.5 py-0.5 text-[11px]",
    sm: "h-auto min-h-6 px-2 py-0.5",
    md: "h-auto min-h-7 px-2.5 py-1",
    responsive: "h-auto min-h-7 px-2.5 py-1 sm:px-2",
  } as const;

  let p: Props = $props();
  const tab = $derived(p.role === "tablist");
  const sz = $derived(p.size ?? "sm");
  const pick = (opt: SegmentedOption<T>) =>
    !opt.disabled && (p.allowReselect || opt.value !== p.value) && p.onSelect(opt.value);

  function onKey(e: KeyboardEvent, idx: number): void {
    const en = p.options.filter((o) => !o.disabled);
    const cur = en.findIndex((o) => o.value === p.options[idx]?.value);
    if (en.length < 2 || cur < 0) return;
    const next =
      en[
        {
          ArrowRight: (cur + 1) % en.length,
          ArrowLeft: (cur - 1 + en.length) % en.length,
          Home: 0,
          End: en.length - 1,
        }[e.key] ?? -1
      ];
    if (!next) return;
    e.preventDefault();
    pick(next);
    if (p.idPrefix && typeof document !== "undefined")
      void tick().then(() => document.getElementById(`${p.idPrefix}-tab-${next.value}`)?.focus());
  }
</script>

<div
  role={p.role ?? "group"}
  aria-label={p.ariaLabel}
  data-seg-size={sz}
  class={cn("ui-seg items-stretch", WRAP[sz], p.class)}
>
  {#each p.options as opt, idx (opt.value)}
    {const active = $derived(p.value === opt.value)}
    {const Icon = $derived(opt.icon)}
    <button
      id={tab && p.idPrefix ? `${p.idPrefix}-tab-${opt.value}` : undefined}
      type="button"
      role={tab ? "tab" : undefined}
      tabindex={tab ? (active ? 0 : -1) : undefined}
      aria-pressed={tab ? undefined : active}
      aria-selected={tab ? active : undefined}
      aria-controls={tab && p.idPrefix ? `${p.idPrefix}-panel-${opt.value}` : undefined}
      disabled={opt.disabled}
      title={opt.title}
      onclick={() => pick(opt)}
      onkeydown={tab ? (e) => onKey(e, idx) : undefined}
      class={cn(
        "inline-flex items-center justify-center gap-1.5 rounded-md text-center text-[0.8125rem] leading-tight transition-colors disabled:cursor-not-allowed disabled:opacity-40 md:text-xs",
        ITEM[sz],
        p.mono && "font-mono",
        active
          ? "bg-primary font-semibold text-primary-foreground"
          : "text-muted-foreground hover:bg-muted hover:text-foreground",
        p.buttonClass,
      )}
    >
      {#if p.renderLabel}{@render p.renderLabel(opt, active)}{:else}
        {#if Icon}<Icon class="size-3.5 shrink-0" />{/if}
        <span lang={opt.lang}>{opt.label}</span>
        {#if opt.badge !== undefined}<span class="font-mono text-[10px] tabular-nums opacity-80">
            {opt.badge}
          </span>{/if}
      {/if}
    </button>
  {/each}
</div>
