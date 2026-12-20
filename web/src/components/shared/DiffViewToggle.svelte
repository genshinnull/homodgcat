<script lang="ts" module>
  export type DiffViewMode = "diff" | "latest";
</script>

<script lang="ts">
  import { getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    value: DiffViewMode;
    onchange: (next: DiffViewMode) => void;
    diffLabel?: string;
    latestLabel?: string;
    ariaLabel?: string;
    size?: "sm" | "md";
    class?: string;
  }

  let {
    value,
    onchange,
    diffLabel,
    latestLabel,
    ariaLabel,
    size = "sm",
    class: className,
  }: Props = $props();

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const resolvedDiffLabel = $derived(diffLabel ?? t.search.results.diffViewInline);
  const resolvedLatestLabel = $derived(latestLabel ?? t.search.results.diffViewLatest);
  const resolvedAriaLabel = $derived(ariaLabel ?? t.search.results.diffViewLabel);

  function handleSelect(next: DiffViewMode): void {
    if (next !== value) {
      onchange(next);
    }
  }
</script>

<div
  role="group"
  aria-label={resolvedAriaLabel}
  class={cn(
    "inline-flex shrink-0 items-center gap-0.5 rounded-lg border border-border bg-surface-subtle p-0.5",
    size === "md" ? "h-8" : "h-7",
    className,
  )}
>
  <button
    type="button"
    aria-pressed={value === "diff"}
    onclick={() => handleSelect("diff")}
    class={cn(
      "inline-flex h-full items-center rounded-md text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
      size === "md" ? "px-2.5" : "px-2",
      value === "diff"
        ? "bg-primary font-semibold text-primary-foreground"
        : "text-muted-foreground hover:bg-muted hover:text-foreground",
    )}
  >
    {resolvedDiffLabel}
  </button>
  <button
    type="button"
    aria-pressed={value === "latest"}
    onclick={() => handleSelect("latest")}
    class={cn(
      "inline-flex h-full items-center rounded-md text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
      size === "md" ? "px-2.5" : "px-2",
      value === "latest"
        ? "bg-primary font-semibold text-primary-foreground"
        : "text-muted-foreground hover:bg-muted hover:text-foreground",
    )}
  >
    {resolvedLatestLabel}
  </button>
</div>
