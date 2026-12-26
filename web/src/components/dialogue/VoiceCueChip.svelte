<script lang="ts">
  import Volume2 from "@lucide/svelte/icons/volume-2";

  import { AppLink } from "@/components/shared";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    href: string;
    label: string;
    count: number;
    title?: string;
    showIcon?: boolean;
    compact?: boolean;
  }

  let { href, label, count, title, showIcon = true, compact = false }: Props = $props();
</script>

<AppLink
  {href}
  {title}
  class={cn(
    "inline-flex items-center gap-1 rounded border border-primary/25 bg-primary/8 px-1.5 py-px font-mono text-foreground transition-colors hover:border-primary/60 hover:bg-primary/15 hover:text-primary",
    compact ? "text-[10px]" : "text-[11px]",
  )}
>
  {#if showIcon}
    <Volume2 class="size-2.5 shrink-0 text-primary" aria-hidden="true" />
  {/if}
  <span lang="en">{label}</span>
  <span class={cn("text-muted-foreground tabular-nums", !compact && "text-[10px]")}>
    {i18n.num(count)}
  </span>
</AppLink>
