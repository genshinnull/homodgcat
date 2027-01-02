<script lang="ts">
  import type { Snippet } from "svelte";

  import * as Ic from "@/components/shared/icons.ts";
  import type { BadgeTone } from "@/components/shared/ui.svelte";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  interface AnchorablePopover extends HTMLElement {
    showPopover(options?: { source?: HTMLElement }): void;
    hidePopover(): void;
  }
  interface Props {
    text: string;
    title?: string;
    label?: string;
    ariaLabel?: string;
    tone?: BadgeTone;
    variant?: "badge" | "chip" | "icon";
    size?: "xs" | "sm" | "md";
    showIcon?: boolean;
    class?: string;
    popoverClass?: string;
    children?: Snippet;
  }

  let p: Props = $props();
  let btn = $state<HTMLButtonElement | null>(null);
  let pop = $state<AnchorablePopover | null>(null);
  let open = $state(false);
  const closeLbl = $derived(i18n.t.common.close);
  const triggerCls = $derived(
    p.variant === "chip"
      ? "ui-chip ui-hit-expand relative z-10 cursor-pointer"
      : p.variant === "icon"
        ? "ui-icon-btn relative z-10"
        : "ui-badge ui-hit-expand relative z-10 cursor-pointer",
  );
  const toneAttr = $derived(p.tone && p.tone !== "neutral" ? p.tone : undefined);
  const sizeAttr = $derived(p.size === "xs" || p.size === "md" ? p.size : undefined);

  function toggle(): void {
    if (!pop || !btn) return;
    if (pop.matches(":popover-open")) {
      pop.hidePopover();
      return;
    }
    try {
      pop.showPopover({ source: btn });
    } catch {
      pop.showPopover();
    }
  }
</script>

<button
  bind:this={btn}
  type="button"
  data-tone={toneAttr}
  data-size={sizeAttr}
  aria-expanded={open}
  aria-label={p.ariaLabel ?? p.label ?? p.title ?? i18n.t.common.info}
  title={p.text}
  onclick={(e) => (e.stopPropagation(), toggle())}
  class={cn(triggerCls, p.class)}
>
  {#if p.children}
    {@render p.children()}
  {:else if p.variant === "icon"}
    <Ic.Info class="size-3.5 shrink-0" />
  {:else}
    <span>{p.label}</span>
    {#if p.showIcon !== false}<Ic.Info class="size-3 shrink-0 opacity-75" />{/if}
  {/if}
</button>
<div
  bind:this={pop}
  popover="auto"
  role="dialog"
  aria-label={p.title ?? p.label ?? i18n.t.common.info}
  onbeforetoggle={(e: ToggleEvent) => (open = e.newState === "open")}
  class={cn(
    "search-help-popover w-72 max-w-[calc(100dvw-1.5rem)] rounded-xl border border-border bg-popover p-3 text-xs leading-relaxed text-popover-foreground shadow-lg outline-none",
    p.popoverClass,
  )}
>
  <div class="mb-1.5 flex items-center justify-between gap-2">
    <span class="font-semibold text-foreground">{p.title ?? p.label ?? i18n.t.common.info}</span>
    <button
      type="button"
      data-variant="ghost"
      onclick={() => (pop?.hidePopover(), btn?.focus({ preventScroll: true }))}
      aria-label={closeLbl}
      title={closeLbl}
      class="ui-icon-btn rounded-sm"
    >
      <Ic.X class="size-3.5" />
    </button>
  </div>
  <p class="whitespace-normal text-muted-foreground">{p.text}</p>
</div>
