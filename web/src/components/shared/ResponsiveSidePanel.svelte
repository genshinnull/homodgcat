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

  let {
    desktopOpen,
    mobileOpen,
    ariaLabel,
    onCloseMobile,
    isWide = $bindable(false),
    asideClass,
    drawerClass,
    children,
  }: Props = $props();

  const syncWide: Attachment = () => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const mq = window.matchMedia("(min-width: 1280px)");
    isWide = mq.matches;
    const onChange = (event: MediaQueryListEvent): void => {
      isWide = event.matches;
    };
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  };
</script>

<div {@attach syncWide} class="contents">
  {#if desktopOpen}
    <aside
      aria-label={ariaLabel}
      class={cn(
        "sticky top-[calc(var(--sticky-header-offset)+0.75rem)] hidden max-h-[calc(100dvh-var(--sticky-header-offset)-1.5rem)] w-72 shrink-0 flex-col overflow-hidden rounded-xl border border-border bg-card shadow-xs xl:flex",
        asideClass,
      )}
    >
      {@render children(false)}
    </aside>
  {/if}

  <DrawerDialog
    open={mobileOpen}
    onClose={onCloseMobile}
    {ariaLabel}
    closeAboveMedia="(min-width: 1280px)"
    class={cn("max-w-sm xl:hidden", drawerClass)}
  >
    {@render children(true)}
  </DrawerDialog>
</div>
