<script lang="ts" module>
  export type { FilterPillOption } from "@/components/shared/ui.svelte";
</script>

<script lang="ts" generics="T extends string | number | null">
  import AppLink from "@/components/shared/AppLink.svelte";
  import type { FilterPillOption } from "@/components/shared/ui.svelte";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    options: readonly FilterPillOption<T>[];
    value: T;
    onSelect?: (next: T) => void;
    ariaLabel?: string;
    size?: "sm" | "md";
    class?: string;
  }

  let p: Props = $props();
</script>

{#snippet inner(opt: FilterPillOption<string | number | null>)}
  <span>{opt.label}</span>
  {#if opt.code !== undefined}
    <span lang="en" class="font-mono text-[10px] opacity-75">
      {opt.code}
    </span>
  {/if}
  {#if opt.count !== undefined}
    <span class="font-mono text-[10px] tabular-nums opacity-80">
      {opt.count}
    </span>
  {/if}
{/snippet}

<div role="group" aria-label={p.ariaLabel} class={cn("ui-row-sm", p.class)}>
  {#each p.options as opt (opt.value ?? "__all__")}
    {const active = $derived(p.value === opt.value)}
    {const activeAttr = $derived(
      active ? (!opt.tone || opt.tone === "default" ? "" : opt.tone) : undefined,
    )}
    {const cls = $derived(cn("ui-pill", p.size === "md" && "h-8"))}
    {#if opt.href !== undefined}
      <AppLink
        href={opt.href}
        aria-current={active ? "page" : undefined}
        data-active={activeAttr}
        class={cls}
      >
        {@render inner(opt)}
      </AppLink>
    {:else}
      <button
        type="button"
        disabled={opt.disabled}
        aria-pressed={active}
        data-active={activeAttr}
        onclick={() => !opt.disabled && opt.value !== p.value && p.onSelect?.(opt.value)}
        class={cls}
      >
        {@render inner(opt)}
      </button>
    {/if}
  {/each}
</div>
