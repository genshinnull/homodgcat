<script lang="ts" module>
  export interface SelectOption {
    readonly value: string;
    readonly label: string;
    readonly disabled?: boolean;
    readonly lang?: string;
  }
</script>

<script lang="ts">
  import ChevronDown from "@lucide/svelte/icons/chevron-down";
  import type { Snippet } from "svelte";

  import { cn } from "@/lib/utils.ts";

  interface Props {
    value: string;
    onchange: (value: string) => void;
    options?: readonly SelectOption[];
    ariaLabel?: string;
    id?: string;
    name?: string;
    disabled?: boolean;
    mono?: boolean;
    size?: "sm" | "md";
    class?: string;
    selectClass?: string;
    children?: Snippet;
  }

  let p: Props = $props();
</script>

<div class={cn("relative inline-flex items-center", p.class)}>
  <select
    id={p.id}
    name={p.name}
    value={p.value}
    disabled={p.disabled}
    aria-label={p.ariaLabel}
    onchange={(e) => p.onchange(e.currentTarget.value)}
    class={cn(
      "archival-select w-full rounded-lg border border-input bg-card pr-7 pl-2.5 text-xs font-medium text-foreground transition-colors outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50",
      p.size === "md" ? "h-9" : "h-8",
      p.mono && "font-mono",
      p.selectClass,
    )}
  >
    {#if p.options !== undefined}
      {#each p.options as opt (opt.value)}
        <option value={opt.value} disabled={opt.disabled} lang={opt.lang}>{opt.label}</option>
      {/each}
    {:else}
      {@render p.children?.()}
    {/if}
  </select>
  <ChevronDown class="ui-input-icon right-2" aria-hidden="true" />
</div>
