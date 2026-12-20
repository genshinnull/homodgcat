<script lang="ts">
  import { getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import type { Locale } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  const DEFAULT_LOCALES: readonly Locale[] = ["CHS", "EN"];

  interface Props {
    locales?: readonly Locale[];
    value: Locale;
    onSelect: (locale: Locale) => void;
    size?: "sm" | "md";
    ariaLabel?: string;
    class?: string;
  }

  let {
    locales = DEFAULT_LOCALES,
    value,
    onSelect,
    size = "md",
    ariaLabel,
    class: className,
  }: Props = $props();

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const resolvedAriaLabel = $derived(ariaLabel ?? t.search.dataLocaleLabel);

  function handleSelect(loc: Locale): void {
    if (loc !== value) {
      onSelect(loc);
    }
  }
</script>

<div
  role="group"
  aria-label={resolvedAriaLabel}
  class={cn(
    "inline-flex shrink-0 items-center gap-0.5 rounded-lg border border-border bg-surface-subtle p-0.5",
    size === "sm" ? "h-7" : "h-8",
    className,
  )}
>
  {#each locales as loc (loc)}
    <button
      type="button"
      aria-pressed={value === loc}
      onclick={() => handleSelect(loc)}
      class={cn(
        "inline-flex h-full items-center rounded-md font-mono text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
        size === "sm" ? "px-2" : "px-2.5",
        value === loc
          ? "bg-primary font-semibold text-primary-foreground"
          : "text-muted-foreground hover:bg-muted hover:text-foreground",
      )}
    >
      <span lang="en">{loc}</span>
    </button>
  {/each}
</div>
