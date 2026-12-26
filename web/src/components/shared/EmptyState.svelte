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

  let {
    message,
    title,
    actionLabel,
    actionHref,
    onAction,
    compact = false,
    role,
    class: className,
    children,
  }: Props = $props();
</script>

<div
  {role}
  class={cn(
    "flex flex-col items-center justify-center border border-dashed border-border text-center text-muted-foreground",
    compact
      ? "gap-2 rounded-lg bg-surface-subtle/40 px-4 py-6 text-xs"
      : "gap-2.5 rounded-xl bg-card/50 px-6 py-10 text-sm",
    className,
  )}
>
  {#if title}
    <p class="font-medium text-foreground">{title}</p>
  {/if}
  {#if message}
    <p>{message}</p>
  {/if}
  {@render children?.()}
  {#if actionLabel && actionHref}
    <AppLink
      href={actionHref}
      class={buttonVariants({ variant: "outline", size: compact ? "xs" : "sm" })}
    >
      {actionLabel}
    </AppLink>
  {:else if actionLabel && onAction}
    <Button variant="outline" size={compact ? "xs" : "sm"} onclick={onAction}>
      {actionLabel}
    </Button>
  {/if}
</div>
