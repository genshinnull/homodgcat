<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import Copy from "@lucide/svelte/icons/copy";
  import Link2 from "@lucide/svelte/icons/link-2";

  import { cn } from "@/lib/utils.ts";

  interface Props {
    copied: boolean;
    onclick: () => void;
    label: string;
    copiedLabel?: string;
    displayText?: string;
    copiedDisplayText?: string;
    icon?: "copy" | "link";
    size?: "xs" | "sm" | "md";
    variant?: "subtle" | "outline" | "ghost";
    dataPopoverAction?: boolean;
    class?: string;
  }

  let p: Props = $props();
  const iconCls = $derived(p.size === "md" ? "size-3.5 shrink-0" : "size-3 shrink-0");
</script>

<button
  type="button"
  data-popover-action={p.dataPopoverAction ? "" : undefined}
  data-size={p.size ?? "sm"}
  data-variant={p.variant ?? "subtle"}
  onclick={p.onclick}
  aria-label={p.label}
  title={p.copied ? (p.copiedLabel ?? p.label) : p.label}
  class={cn(p.displayText !== undefined ? "ui-btn" : "ui-icon-btn", p.class)}
>
  {#if p.copied}
    <Check class={cn(iconCls, "text-diff-add-foreground")} aria-hidden="true" />
  {:else if p.icon === "link"}
    <Link2 class={iconCls} aria-hidden="true" />
  {:else}
    <Copy class={iconCls} aria-hidden="true" />
  {/if}
  {#if p.displayText !== undefined}
    <span>
      {p.copied ? (p.copiedDisplayText ?? p.copiedLabel ?? p.displayText) : p.displayText}
    </span>
  {/if}
</button>
