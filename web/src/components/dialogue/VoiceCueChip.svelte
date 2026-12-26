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

  let p: Props = $props();
</script>

<AppLink
  href={p.href}
  title={p.title}
  data-tone="primary"
  class={cn("ui-chip", p.compact && "text-[10px]")}
>
  {#if p.showIcon ?? true}<Volume2 class="size-2.5 shrink-0 text-primary" aria-hidden="true" />{/if}
  <span lang="en">{p.label}</span>
  <span class={cn("text-muted-foreground tabular-nums", !p.compact && "text-[10px]")}>
    {i18n.num(p.count)}
  </span>
</AppLink>
