<script lang="ts">
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";

  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import type { Locale } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    counterpartLocale: Locale;
    active: boolean;
    onclick: () => void;
    size?: "sm" | "md";
    loading?: boolean;
    disabled?: boolean;
    class?: string;
  }

  let {
    counterpartLocale,
    active,
    onclick,
    size = "md",
    loading = false,
    disabled = false,
    class: className,
  }: Props = $props();

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const label = $derived(formatMessage(t.search.secondaryToggle, { locale: counterpartLocale }));
</script>

<button
  type="button"
  aria-pressed={active}
  {disabled}
  {onclick}
  class={cn(
    "inline-flex shrink-0 items-center gap-1.5 rounded-lg border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring disabled:pointer-events-none disabled:opacity-50",
    size === "sm" ? "h-7" : "h-8",
    active
      ? "border-primary bg-primary text-primary-foreground hover:bg-primary/90"
      : "border-border bg-card text-foreground hover:bg-muted",
    className,
  )}
>
  {#if loading}
    <LoaderCircle class="size-3 shrink-0 animate-spin" aria-hidden="true" />
  {/if}
  <span>{label}</span>
</button>
