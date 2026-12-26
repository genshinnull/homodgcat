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

  let p: Props = $props();
</script>

<nav
  aria-label={p.ariaLabel ?? i18n.t.dialogue.breadcrumbAriaLabel}
  class={cn("flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground", p.class)}
>
  {#each p.items as item, idx (`${idx}:${item.label}`)}
    {#if idx > 0}<ChevronRight class="size-3.5 shrink-0" aria-hidden="true" />{/if}
    {#if item.href !== undefined}
      <AppLink
        href={item.href}
        lang={item.lang}
        class={cn("ui-link text-muted-foreground", item.mono && "font-mono")}
      >
        {item.label}
      </AppLink>
    {:else}
      <span
        lang={item.lang}
        class={cn("text-foreground", item.mono && "font-mono")}
        aria-current={idx === p.items.length - 1 ? "page" : undefined}
      >
        {item.label}
      </span>
    {/if}
  {/each}
</nav>
