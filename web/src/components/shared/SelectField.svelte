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

  let {
    value,
    onchange,
    options,
    ariaLabel,
    id,
    name,
    disabled = false,
    mono = false,
    size = "sm",
    class: className,
    selectClass,
    children,
  }: Props = $props();
</script>

<div class={cn("relative inline-flex items-center", className)}>
  <select
    {id}
    {name}
    {value}
    {disabled}
    aria-label={ariaLabel}
    onchange={(e) => onchange(e.currentTarget.value)}
    class={cn(
      "archival-select w-full rounded-lg border border-input bg-card pr-7 pl-2.5 text-xs font-medium text-foreground transition-colors outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50",
      size === "md" ? "h-9" : "h-8",
      mono && "font-mono",
      selectClass,
    )}
  >
    {#if options !== undefined}
      {#each options as opt (opt.value)}
        <option value={opt.value} disabled={opt.disabled} lang={opt.lang}>{opt.label}</option>
      {/each}
    {:else}
      {@render children?.()}
    {/if}
  </select>
  <ChevronDown
    class="pointer-events-none absolute top-1/2 right-2 size-3.5 -translate-y-1/2 text-muted-foreground"
    aria-hidden="true"
  />
</div>
