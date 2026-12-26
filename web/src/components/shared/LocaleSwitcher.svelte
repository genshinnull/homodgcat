<script lang="ts">
  import SegmentedToggle from "@/components/shared/SegmentedToggle.svelte";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Locale } from "@/lib/search-url.ts";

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

  const options = $derived(locales.map((loc) => ({ value: loc, label: loc, lang: "en" })));
</script>

<SegmentedToggle
  {options}
  {value}
  {onSelect}
  ariaLabel={ariaLabel ?? i18n.t.search.dataLocaleLabel}
  {size}
  mono
  class={className}
/>
