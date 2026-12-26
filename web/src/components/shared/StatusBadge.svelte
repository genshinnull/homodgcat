<script lang="ts" module>
  export type StatusTone = "add" | "mod" | "del" | "warn" | "beta" | "primary" | "neutral";
</script>

<script lang="ts">
  import type { Snippet } from "svelte";

  import { cn } from "@/lib/utils.ts";

  interface Props {
    tone: StatusTone;
    size?: "xs" | "sm";
    mono?: boolean;
    title?: string;
    lang?: string;
    class?: string;
    children: Snippet;
  }

  const TONE_CLASSES: Readonly<Record<StatusTone, string>> = {
    add: "border-diff-add-border bg-diff-add text-diff-add-foreground",
    mod: "border-diff-mod-border bg-diff-mod text-diff-mod-foreground",
    del: "border-diff-del-border bg-diff-del text-diff-del-foreground",
    warn: "border-warning-border bg-warning text-warning-foreground",
    beta: "border-beta-channel-border bg-beta-channel text-beta-channel-foreground",
    primary: "border-primary/30 bg-primary/10 text-primary",
    neutral: "border-border-subtle bg-surface-subtle text-muted-foreground",
  };

  let {
    tone,
    size = "sm",
    mono = false,
    title,
    lang,
    class: className,
    children,
  }: Props = $props();
</script>

<span
  {title}
  {lang}
  class={cn(
    "inline-flex shrink-0 items-center gap-1 rounded-full border font-medium tabular-nums",
    size === "xs" ? "px-1.5 py-px text-[10px]" : "px-2 py-px text-[11px]",
    mono && "font-mono",
    TONE_CLASSES[tone],
    className,
  )}
>
  {@render children()}
</span>
