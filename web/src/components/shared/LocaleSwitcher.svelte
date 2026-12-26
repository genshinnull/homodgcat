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

  let p: Props = $props();
  const options = $derived(
    (p.locales ?? DEFAULT_LOCALES).map((loc) => ({ value: loc, label: loc, lang: "en" })),
  );
</script>

<SegmentedToggle
  {options}
  value={p.value}
  onSelect={p.onSelect}
  ariaLabel={p.ariaLabel ?? i18n.t.search.dataLocaleLabel}
  size={p.size ?? "md"}
  mono
  class={p.class}
/>
