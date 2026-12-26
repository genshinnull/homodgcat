<script lang="ts" module>
  export interface FilterPillOption<T extends string | number | null = string | null> {
    readonly value: T;
    readonly label: string;
    readonly code?: string;
    readonly count?: string | number;
    readonly href?: string;
    readonly disabled?: boolean;
    readonly tone?: "default" | "add" | "mod" | "del" | "warn";
  }
</script>

<script lang="ts" generics="T extends string | number | null">
  import AppLink from "@/components/shared/AppLink.svelte";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    options: readonly FilterPillOption<T>[];
    value: T;
    onSelect?: (next: T) => void;
    ariaLabel?: string;
    size?: "sm" | "md";
    class?: string;
  }

  let { options, value, onSelect, ariaLabel, size = "sm", class: className }: Props = $props();

  const ACTIVE_TONES: Readonly<Record<NonNullable<FilterPillOption["tone"]>, string>> = {
    default: "border-primary bg-primary text-primary-foreground",
    add: "border-diff-add-border bg-diff-add text-diff-add-foreground",
    mod: "border-diff-mod-border bg-diff-mod text-diff-mod-foreground",
    del: "border-diff-del-border bg-diff-del text-diff-del-foreground",
    warn: "border-warning-border bg-warning text-warning-foreground",
  };

  const pillClass = (opt: FilterPillOption<T>, active: boolean): string =>
    cn(
      "inline-flex items-center gap-1.5 rounded-full border px-2.5 text-xs font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-45",
      size === "md" ? "h-8" : "h-7",
      active
        ? ACTIVE_TONES[opt.tone ?? "default"]
        : "border-border bg-surface-subtle text-foreground hover:border-primary/40 hover:bg-muted",
    );
</script>

{#snippet pillContent(opt: FilterPillOption<string | number | null>)}
  <span>{opt.label}</span>
  {#if opt.code !== undefined}
    <span lang="en" class="font-mono text-[10px] opacity-75">{opt.code}</span>
  {/if}
  {#if opt.count !== undefined}
    <span class="font-mono text-[10px] tabular-nums opacity-80">{opt.count}</span>
  {/if}
{/snippet}

<div
  role="group"
  aria-label={ariaLabel}
  class={cn("flex flex-wrap items-center gap-1.5", className)}
>
  {#each options as opt (opt.value ?? "__all__")}
    {const active = $derived(value === opt.value)}
    {#if opt.href !== undefined}
      <AppLink
        href={opt.href}
        aria-current={active ? "page" : undefined}
        class={pillClass(opt, active)}
      >
        {@render pillContent(opt)}
      </AppLink>
    {:else}
      <button
        type="button"
        disabled={opt.disabled}
        aria-pressed={active}
        onclick={() => {
          if (!opt.disabled && opt.value !== value) onSelect?.(opt.value);
        }}
        class={pillClass(opt, active)}
      >
        {@render pillContent(opt)}
      </button>
    {/if}
  {/each}
</div>
