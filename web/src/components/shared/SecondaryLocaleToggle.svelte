<script lang="ts">
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";

  import { i18n } from "@/lib/i18n.svelte.ts";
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

  let p: Props = $props();
</script>

<button
  type="button"
  aria-pressed={p.active}
  disabled={p.disabled}
  onclick={p.onclick}
  data-size={p.size ?? "md"}
  data-active={p.active ? "" : undefined}
  class={cn("ui-btn", p.class)}
>
  {#if p.loading}<LoaderCircle class="size-3 shrink-0 animate-spin" aria-hidden="true" />{/if}
  <span>{i18n.fmt(i18n.t.search.secondaryToggle, { locale: p.counterpartLocale })}</span>
</button>
