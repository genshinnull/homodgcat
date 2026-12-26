<script lang="ts">
  import type { Snippet } from "svelte";
  import type { Attachment } from "svelte/attachments";

  import DrawerDialog from "@/components/shared/DrawerDialog.svelte";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    desktopOpen: boolean;
    mobileOpen: boolean;
    ariaLabel: string;
    onCloseMobile: () => void;
    isWide?: boolean;
    asideClass?: string;
    drawerClass?: string;
    children: Snippet<[isDrawer: boolean]>;
  }

  let { isWide = $bindable(false), ...p }: Props = $props();

  const syncWide: Attachment = () => {
    const mq = typeof window !== "undefined" ? window.matchMedia?.("(min-width: 1280px)") : null;
    if (!mq) return;
    isWide = mq.matches;
    const onChange = (e: MediaQueryListEvent): void => {
      isWide = e.matches;
    };
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  };
</script>

<div {@attach syncWide} class="contents">
  {#if p.desktopOpen}
    <aside
      aria-label={p.ariaLabel}
      class={cn(
        "sticky top-[calc(var(--sticky-header-offset)+0.75rem)] hidden max-h-[calc(100dvh-var(--sticky-header-offset)-1.5rem)] w-72 shrink-0 flex-col overflow-hidden rounded-xl border border-border bg-card shadow-xs xl:flex",
        p.asideClass,
      )}
    >
      {@render p.children(false)}
    </aside>
  {/if}
  <DrawerDialog
    open={p.mobileOpen}
    onClose={p.onCloseMobile}
    ariaLabel={p.ariaLabel}
    closeAboveMedia="(min-width: 1280px)"
    class={cn("max-w-sm xl:hidden", p.drawerClass)}
  >
    {@render p.children(true)}
  </DrawerDialog>
</div>
