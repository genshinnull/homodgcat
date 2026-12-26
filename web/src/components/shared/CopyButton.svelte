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

  const VARIANT_CLS = {
    outline: "border border-border bg-card text-foreground hover:border-primary/50 hover:bg-muted",
    ghost: "border border-transparent text-muted-foreground hover:bg-muted hover:text-foreground",
    subtle:
      "border border-border-subtle bg-card text-muted-foreground hover:bg-muted hover:text-foreground",
  } as const;
  const TEXT_SIZES = {
    xs: "h-6 gap-1 px-1.5 text-[11px]",
    sm: "h-7 gap-1 px-2 text-xs font-medium",
    md: "h-8 gap-1.5 px-2.5 text-xs font-medium",
  } as const;
  const ICON_SIZES = { xs: "size-5", sm: "size-6", md: "size-7" } as const;

  let {
    copied,
    onclick,
    label,
    copiedLabel,
    displayText,
    copiedDisplayText,
    icon = "copy",
    size = "sm",
    variant = "subtle",
    dataPopoverAction = false,
    class: className,
  }: Props = $props();

  const iconCls = $derived(size === "md" ? "size-3.5 shrink-0" : "size-3 shrink-0");
</script>

<button
  type="button"
  data-popover-action={dataPopoverAction ? "" : undefined}
  {onclick}
  aria-label={label}
  title={copied ? (copiedLabel ?? label) : label}
  class={cn(
    "inline-flex shrink-0 items-center justify-center rounded-md transition-colors",
    VARIANT_CLS[variant],
    displayText !== undefined ? TEXT_SIZES[size] : ICON_SIZES[size],
    className,
  )}
>
  {#if copied}
    <Check class={cn(iconCls, "text-diff-add-foreground")} aria-hidden="true" />
  {:else if icon === "link"}
    <Link2 class={iconCls} aria-hidden="true" />
  {:else}
    <Copy class={iconCls} aria-hidden="true" />
  {/if}
  {#if displayText !== undefined}
    <span>{copied ? (copiedDisplayText ?? copiedLabel ?? displayText) : displayText}</span>
  {/if}
</button>
