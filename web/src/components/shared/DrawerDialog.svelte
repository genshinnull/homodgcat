<script lang="ts">
  import type { Snippet } from "svelte";
  import type { Attachment } from "svelte/attachments";

  import { cn } from "@/lib/utils.ts";

  interface Props {
    open: boolean;
    onClose: () => void;
    ariaLabel?: string;
    ariaLabelledBy?: string;
    variant?: "drawer" | "modal";
    stacked?: boolean;
    closeAboveMedia?: string;
    dialogEl?: HTMLDialogElement | null;
    onkeydown?: (event: KeyboardEvent) => void;
    class?: string;
    children: Snippet;
  }

  let { dialogEl = $bindable(null), ...p }: Props = $props();
  let pointerDownOutside = false;

  const isBackdropHit = (e: PointerEvent & { currentTarget: HTMLDialogElement }): boolean => {
    if ("closedBy" in HTMLDialogElement.prototype || e.target !== e.currentTarget) return false;
    const r = e.currentTarget.getBoundingClientRect();
    return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
  };

  const syncModal: Attachment<HTMLDialogElement> = (dialog) => {
    const mq =
      p.closeAboveMedia && typeof window !== "undefined"
        ? window.matchMedia?.(p.closeAboveMedia)
        : null;
    if (p.open && !mq?.matches) {
      if (!dialog.open) dialog.showModal();
    } else if (dialog.open) {
      dialog.close();
    }
    if (!mq) return;
    const onChange = (e: MediaQueryListEvent): void => {
      if (e.matches && dialog.open) dialog.close();
    };
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  };
</script>

<dialog
  bind:this={dialogEl}
  {@attach syncModal}
  closedby="any"
  aria-label={p.ariaLabel}
  aria-labelledby={p.ariaLabelledBy}
  onkeydown={p.onkeydown}
  onclose={() => p.open && p.onClose()}
  onpointerdown={(e) => (pointerDownOutside = isBackdropHit(e))}
  onpointerup={(e) => {
    const closeNow = pointerDownOutside && isBackdropHit(e);
    pointerDownOutside = false;
    if (closeNow && e.currentTarget.open) e.currentTarget.close();
  }}
  class={cn(
    "flex-col overflow-hidden bg-card p-0 text-foreground open:flex",
    p.variant === "modal"
      ? "mx-auto mt-12 mb-auto h-auto max-h-[min(36rem,calc(100dvh-4rem))] w-[min(40rem,calc(100vw-1.5rem))] max-w-none rounded-xl border border-border shadow-2xl sm:mt-20"
      : "m-0 ml-auto h-dvh max-h-dvh w-full max-w-3xl border-l border-border",
    p.stacked && "drawer-stacked",
    p.class,
  )}
>
  {@render p.children()}
</dialog>
