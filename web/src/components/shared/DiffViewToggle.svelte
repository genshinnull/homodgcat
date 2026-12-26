<script lang="ts" module>
  export type DiffViewMode = "diff" | "latest";
</script>

<script lang="ts">
  import SegmentedToggle from "@/components/shared/SegmentedToggle.svelte";
  import { i18n } from "@/lib/i18n.svelte.ts";

  interface Props {
    value: DiffViewMode;
    onchange: (next: DiffViewMode) => void;
    diffLabel?: string;
    latestLabel?: string;
    ariaLabel?: string;
    size?: "sm" | "md";
    class?: string;
  }

  let p: Props = $props();
  const options = $derived([
    { value: "diff" as const, label: p.diffLabel ?? i18n.t.search.results.diffViewInline },
    { value: "latest" as const, label: p.latestLabel ?? i18n.t.search.results.diffViewLatest },
  ]);
</script>

<SegmentedToggle
  {options}
  value={p.value}
  onSelect={p.onchange}
  ariaLabel={p.ariaLabel ?? i18n.t.search.results.diffViewLabel}
  size={p.size ?? "sm"}
  class={p.class}
/>
