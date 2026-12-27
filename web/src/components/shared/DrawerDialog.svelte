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
  let downOutside = false;
  const isBackdrop = (e: PointerEvent & { currentTarget: HTMLDialogElement }) => {
    if ("closedBy" in HTMLDialogElement.prototype || e.target !== e.currentTarget) return false;
    const r = e.currentTarget.getBoundingClientRect();
    return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
  };
  const focusInitial = (dialog: HTMLDialogElement) => {
    if (dialog.querySelector("[autofocus]")) return;
    const byLabel = p.ariaLabelledBy ? document.getElementById(p.ariaLabelledBy) : null;
    const explicit = dialog.querySelector<HTMLElement>("[data-drawer-focus]");
    const candidate = byLabel && dialog.contains(byLabel) ? byLabel : (explicit ?? dialog);
    if (!candidate.hasAttribute("tabindex")) candidate.setAttribute("tabindex", "-1");
    candidate.focus({ preventScroll: true });
  };
  const syncModal: Attachment<HTMLDialogElement> = (dialog) => {
    const mq =
      p.closeAboveMedia && typeof window !== "undefined"
        ? window.matchMedia?.(p.closeAboveMedia)
        : null;
    if (p.open && !mq?.matches) {
      if (!dialog.open) {
        dialog.showModal();
        focusInitial(dialog);
      }
    } else if (dialog.open) dialog.close();
    if (!mq) return;
    const onChange = (e: MediaQueryListEvent) => e.matches && dialog.open && dialog.close();
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  };
</script>

<dialog
  bind:this={dialogEl}
  {@attach syncModal}
  tabindex="-1"
  closedby="any"
  aria-label={p.ariaLabel}
  aria-labelledby={p.ariaLabelledBy}
  onkeydown={p.onkeydown}
  onclose={() => p.open && p.onClose()}
  onpointerdown={(e) => (downOutside = isBackdrop(e))}
  onpointerup={(e) => {
    const hit = downOutside && isBackdrop(e);
    downOutside = false;
    if (hit && e.currentTarget.open) e.currentTarget.close();
  }}
  class={cn(
    "flex-col overflow-hidden bg-card p-0 text-foreground outline-none open:flex",
    p.variant === "modal"
      ? "mx-auto mt-12 mb-auto h-auto max-h-[min(36rem,calc(100dvh-4rem))] w-[min(40rem,calc(100dvw-1.5rem))] max-w-none rounded-xl border border-border shadow-2xl sm:mt-20"
      : "m-0 ml-auto h-dvh max-h-dvh w-full max-w-full sm:max-w-3xl sm:border-l sm:border-border",
    p.stacked && "drawer-stacked",
    p.class,
  )}
>
  {@render p.children()}
</dialog>
