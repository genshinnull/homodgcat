<script lang="ts" module>
  export interface BreadcrumbItem {
    readonly label: string;
    readonly href?: string;
    readonly lang?: string;
    readonly mono?: boolean;
  }
</script>

<script lang="ts">
  import ChevronRight from "@lucide/svelte/icons/chevron-right";

  import AppLink from "@/components/shared/AppLink.svelte";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    items: readonly BreadcrumbItem[];
    ariaLabel?: string;
    class?: string;
  }

  let { items, ariaLabel, class: className }: Props = $props();
</script>

<nav
  aria-label={ariaLabel ?? i18n.t.dialogue.breadcrumbAriaLabel}
  class={cn("flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground", className)}
>
  {#each items as item, idx (`${idx}:${item.label}`)}
    {#if idx > 0}
      <ChevronRight class="size-3.5 shrink-0" aria-hidden="true" />
    {/if}
    {#if item.href !== undefined}
      <AppLink
        href={item.href}
        lang={item.lang}
        class={cn(
          "hover:text-primary hover:underline focus-visible:rounded-sm",
          item.mono && "font-mono",
        )}
      >
        {item.label}
      </AppLink>
    {:else}
      <span
        lang={item.lang}
        class={cn("text-foreground", item.mono && "font-mono")}
        aria-current={idx === items.length - 1 ? "page" : undefined}
      >
        {item.label}
      </span>
    {/if}
  {/each}
</nav>
