<script lang="ts">
  import Search from "@lucide/svelte/icons/search";
  import X from "@lucide/svelte/icons/x";
  import type { HTMLInputAttributes } from "svelte/elements";

  import { i18n } from "@/lib/i18n.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  type Props = {
    value?: string;
    placeholder: string;
    name?: string;
    maxlength?: number;
    enterkeyhint?: HTMLInputAttributes["enterkeyhint"];
    autocomplete?: HTMLInputAttributes["autocomplete"];
    disabled?: boolean;
    surface?: "background" | "card";
    clearLabel?: string;
    ref?: HTMLInputElement | null;
    oninput?: (event: Event & { currentTarget: HTMLInputElement }) => void;
    onclear?: () => void;
    onkeydown?: (event: KeyboardEvent & { currentTarget: HTMLInputElement }) => void;
    class?: string;
  } & ({ ariaLabel: string; id?: string } | { id: string; ariaLabel?: string });

  let { value = $bindable(""), ref = $bindable(null), ...p }: Props = $props();
  const clearLabel = $derived(p.clearLabel ?? i18n.t.controls.clearInput);
  const showClear = $derived(value.length > 0 && !p.disabled);
</script>

<div class={cn("relative flex min-w-0 items-center", p.class)}>
  <Search class="ui-input-icon left-2.5" aria-hidden="true" />
  <input
    bind:this={ref}
    type="search"
    id={p.id}
    name={p.name}
    bind:value
    maxlength={p.maxlength}
    enterkeyhint={p.enterkeyhint ?? "search"}
    autocomplete={p.autocomplete ?? "off"}
    disabled={p.disabled}
    aria-label={p.ariaLabel}
    placeholder={p.placeholder}
    oninput={p.oninput}
    onkeydown={p.onkeydown}
    class={cn(
      "ui-input pl-8",
      p.surface === "card" ? "bg-card" : "bg-background",
      showClear && "pr-8",
    )}
  />
  {#if showClear}
    <button
      type="button"
      onclick={() => {
        value = "";
        p.onclear?.();
        ref?.focus();
      }}
      aria-label={clearLabel}
      title={clearLabel}
      class="ui-clear-btn"
    >
      <X class="size-3.5" aria-hidden="true" />
    </button>
  {/if}
</div>
