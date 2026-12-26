<script lang="ts">
  import type { Snippet } from "svelte";

  import AppLink from "@/components/shared/AppLink.svelte";
  import { Button } from "@/components/ui/button";
  import { buttonVariants } from "@/components/ui/button/button.svelte";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    message?: string;
    title?: string;
    actionLabel?: string;
    actionHref?: string;
    onAction?: () => void;
    compact?: boolean;
    role?: "status" | "alert";
    class?: string;
    children?: Snippet;
  }

  let p: Props = $props();
</script>

<div
  role={p.role}
  class={cn(
    "flex flex-col items-center justify-center border border-dashed border-border text-center text-muted-foreground",
    p.compact
      ? "gap-2 rounded-lg bg-surface-subtle/40 px-4 py-6 text-xs"
      : "gap-2.5 rounded-xl bg-card/50 px-6 py-10 text-sm",
    p.class,
  )}
>
  {#if p.title}<p class="font-medium text-foreground">{p.title}</p>{/if}
  {#if p.message}<p>{p.message}</p>{/if}
  {@render p.children?.()}
  {#if p.actionLabel && p.actionHref}
    <AppLink
      href={p.actionHref}
      class={buttonVariants({ variant: "outline", size: p.compact ? "xs" : "sm" })}
    >
      {p.actionLabel}
    </AppLink>
  {:else if p.actionLabel && p.onAction}
    <Button variant="outline" size={p.compact ? "xs" : "sm"} onclick={p.onAction}>
      {p.actionLabel}
    </Button>
  {/if}
</div>
