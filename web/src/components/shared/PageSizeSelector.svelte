<script lang="ts">
  import { cn } from "@/lib/utils.ts";

  interface Props {
    value: number;
    options: readonly number[];
    ariaLabel: string;
    formatOption: (count: number) => string;
    onSelect: (nextLimit: number) => void;
  }

  let { value, options, ariaLabel, formatOption, onSelect }: Props = $props();
</script>

<div
  role="group"
  aria-label={ariaLabel}
  class="inline-flex items-center gap-0.5 rounded-lg border border-border bg-surface-subtle p-0.5"
>
  {#each options as sizeOpt (sizeOpt)}
    <button
      type="button"
      aria-pressed={value === sizeOpt}
      onclick={() => {
        if (value !== sizeOpt) {
          onSelect(sizeOpt);
        }
      }}
      class={cn(
        "inline-flex min-h-10 items-center rounded-md px-2.5 font-mono text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring sm:min-h-7 sm:px-2",
        value === sizeOpt
          ? "bg-primary font-semibold text-primary-foreground"
          : "text-muted-foreground hover:bg-muted hover:text-foreground",
      )}
    >
      {formatOption(sizeOpt)}
    </button>
  {/each}
</div>
