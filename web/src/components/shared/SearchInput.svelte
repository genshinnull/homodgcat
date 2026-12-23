<script lang="ts">
  import Search from "@lucide/svelte/icons/search";
  import X from "@lucide/svelte/icons/x";
  import type { HTMLInputAttributes } from "svelte/elements";

  import { getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  interface BaseProps {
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
  }

  type AccessibleNameProps =
    | { ariaLabel: string; id?: string }
    | { id: string; ariaLabel?: string };

  type Props = BaseProps & AccessibleNameProps;

  let {
    value = $bindable(""),
    placeholder,
    ariaLabel,
    id,
    name,
    maxlength,
    enterkeyhint = "search",
    autocomplete = "off",
    disabled = false,
    surface = "background",
    clearLabel,
    ref = $bindable(null),
    oninput,
    onclear,
    onkeydown,
    class: className,
  }: Props = $props();

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const resolvedClearLabel = $derived(clearLabel ?? t.controls.clearInput);
  const showClear = $derived(value.length > 0 && !disabled);

  function handleClear(): void {
    value = "";
    onclear?.();
    ref?.focus();
  }
</script>

<div class={cn("relative flex min-w-0 items-center", className)}>
  <Search
    class="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground"
    aria-hidden="true"
  />
  <input
    bind:this={ref}
    type="search"
    {id}
    {name}
    bind:value
    {maxlength}
    {enterkeyhint}
    {autocomplete}
    {disabled}
    aria-label={ariaLabel}
    {placeholder}
    {oninput}
    {onkeydown}
    class={cn(
      "h-8 w-full min-w-0 rounded-lg border border-input py-1 pl-8 text-base text-foreground transition-colors outline-none placeholder:text-xs placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:pointer-events-none disabled:cursor-not-allowed disabled:opacity-50 md:text-sm md:placeholder:text-sm",
      surface === "card" ? "bg-card" : "bg-background",
      showClear ? "pr-8" : "pr-2.5",
    )}
  />
  {#if showClear}
    <button
      type="button"
      onclick={handleClear}
      aria-label={resolvedClearLabel}
      title={resolvedClearLabel}
      class="absolute top-1/2 right-1.5 inline-flex size-5 -translate-y-1/2 items-center justify-center rounded-sm text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
    >
      <X class="size-3.5" aria-hidden="true" />
    </button>
  {/if}
</div>
