<script lang="ts">
  import CircleX from "@lucide/svelte/icons/circle-x";
  import RotateCw from "@lucide/svelte/icons/rotate-cw";
  import type { Snippet } from "svelte";

  import { Button } from "@/components/ui/button";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    message: string;
    onRetry?: () => void;
    retryLabel?: string;
    compact?: boolean;
    class?: string;
    children?: Snippet;
  }

  let p: Props = $props();
</script>

<div
  role="alert"
  class={cn(
    "flex flex-wrap items-center justify-between gap-2 rounded-lg border border-destructive/40 bg-destructive/10 text-destructive",
    p.compact ? "px-3 py-2 text-xs" : "px-3.5 py-2.5 text-sm",
    p.class,
  )}
>
  <div class="flex min-w-0 items-center gap-2">
    <CircleX class="size-4 shrink-0" aria-hidden="true" />
    <span>{p.message}</span>
  </div>
  {@render p.children?.()}
  {#if p.onRetry}
    <Button variant="outline" size="xs" onclick={p.onRetry}>
      <RotateCw class="size-3" aria-hidden="true" />
      <span>{p.retryLabel ?? i18n.t.controls.retry}</span>
    </Button>
  {/if}
</div>
