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

  let {
    open,
    onClose,
    ariaLabel,
    ariaLabelledBy,
    variant = "drawer",
    stacked = false,
    closeAboveMedia,
    dialogEl = $bindable(null),
    onkeydown,
    class: className,
    children,
  }: Props = $props();

  let pointerDownOutside = false;

  const isBackdropHit = (e: PointerEvent & { currentTarget: HTMLDialogElement }): boolean => {
    if ("closedBy" in HTMLDialogElement.prototype || e.target !== e.currentTarget) return false;
    const r = e.currentTarget.getBoundingClientRect();
    return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
  };

  const syncModal: Attachment<HTMLDialogElement> = (dialog) => {
    const mq =
      closeAboveMedia && typeof window !== "undefined" && typeof window.matchMedia === "function"
        ? window.matchMedia(closeAboveMedia)
        : null;
    if (open && !(mq?.matches ?? false)) {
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
  aria-label={ariaLabel}
  aria-labelledby={ariaLabelledBy}
  {onkeydown}
  onclose={() => {
    if (open) onClose();
  }}
  onpointerdown={(e) => {
    pointerDownOutside = isBackdropHit(e);
  }}
  onpointerup={(e) => {
    const closeNow = pointerDownOutside && isBackdropHit(e);
    pointerDownOutside = false;
    if (closeNow && e.currentTarget.open) e.currentTarget.close();
  }}
  class={cn(
    variant === "modal"
      ? "mx-auto mt-12 mb-auto max-h-[min(36rem,calc(100dvh-4rem))] w-[min(40rem,calc(100vw-1.5rem))] flex-col overflow-hidden rounded-xl border border-border bg-card p-0 text-foreground shadow-2xl open:flex sm:mt-20"
      : "m-0 ml-auto h-dvh max-h-dvh w-full max-w-3xl flex-col overflow-hidden border-l border-border bg-card p-0 text-foreground open:flex",
    stacked && "drawer-stacked",
    className,
  )}
>
  {@render children()}
</dialog>
