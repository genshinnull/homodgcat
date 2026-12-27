<script lang="ts" module>
  import Copy from "@lucide/svelte/icons/copy";
  import Link2 from "@lucide/svelte/icons/link-2";
  import type { Snippet } from "svelte";

  import AppLink from "@/components/shared/AppLink.svelte";
  import * as Ic from "@/components/shared/icons.ts";
  import SegmentedToggle from "@/components/shared/SegmentedToggle.svelte";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Locale } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  export type BadgeTone =
    | "add"
    | "mod"
    | "del"
    | "warn"
    | "beta"
    | "primary"
    | "solid"
    | "sec"
    | "outline"
    | "neutral";
  export type DiffViewMode = "diff" | "latest";
  export interface BreadcrumbItem {
    readonly label: string;
    readonly href?: string;
    readonly lang?: string;
    readonly mono?: boolean;
  }
  export interface SelectOption {
    readonly value: string;
    readonly label: string;
    readonly disabled?: boolean;
    readonly lang?: string;
  }
  export interface FilterPillOption<T extends string | number | null = string | null> {
    readonly value: T;
    readonly label: string;
    readonly code?: string;
    readonly count?: string | number;
    readonly href?: string;
    readonly disabled?: boolean;
    readonly tone?: "default" | "add" | "mod" | "del" | "warn";
  }

  type CopyOpts = {
    copied: boolean;
    onclick: () => void;
    label: string;
    copiedLabel?: string;
    displayText?: string;
    copiedDisplayText?: string;
    icon?: "copy" | "link";
    size?: "xs" | "sm" | "md";
    variant?: "subtle" | "outline" | "ghost";
    dataPopoverAction?: boolean;
    class?: string;
  };
  type EmptyOpts = {
    title?: string;
    message?: string;
    actionLabel?: string;
    actionHref?: string;
    onAction?: () => void;
    compact?: boolean;
    role?: "status" | "alert";
    class?: string;
    children?: Snippet;
  };
  type AlertOpts = {
    onRetry?: () => void;
    retryLabel?: string;
    compact?: boolean;
    class?: string;
    children?: Snippet;
  };
  type DiffOpts = {
    diffLabel?: string;
    latestLabel?: string;
    ariaLabel?: string;
    size?: "sm" | "md";
    class?: string;
  };
  type SelectOpts = {
    value: string;
    onchange: (value: string) => void;
    options?: readonly SelectOption[];
    ariaLabel?: string;
    id?: string;
    name?: string;
    disabled?: boolean;
    mono?: boolean;
    size?: "sm" | "md";
    class?: string;
    selectClass?: string;
    children?: Snippet;
  };

  const DEFAULT_LOCALES: readonly Locale[] = ["CHS", "EN"];
  export const paren = (label: string, value: string | number): string =>
    i18n.fmt(i18n.t.common.withParen, { label, value });
  export const parenCount = (label: string, count: number): string => paren(label, i18n.num(count));
  export {
    breadcrumbs,
    copyBtn,
    diffToggle,
    emptyState,
    errorAlert,
    localeSwitcher,
    secondaryToggle,
    selectField,
  };
</script>

{#snippet breadcrumbs(items: readonly BreadcrumbItem[], ariaLabel?: string, cls?: string)}
  <nav
    aria-label={ariaLabel ?? i18n.t.common.breadcrumb}
    class={cn("ui-row-sm text-xs text-muted-foreground", cls)}
  >
    {#each items as item, idx (`${idx}:${item.label}`)}
      {#if idx > 0}<Ic.ChevronRight class="size-3.5 shrink-0" />{/if}
      {#if item.href !== undefined}
        <AppLink
          href={item.href}
          lang={item.lang}
          class={cn("ui-link text-muted-foreground", item.mono && "font-mono")}
        >
          {item.label}
        </AppLink>
      {:else}
        <span
          lang={item.lang}
          class={cn("text-foreground", item.mono && "font-mono")}
          aria-current={idx === items.length - 1 ? "page" : undefined}
        >
          {item.label}
        </span>
      {/if}
    {/each}
  </nav>
{/snippet}

{#snippet copyBtn(o: CopyOpts)}
  {const ic = o.size === "md" ? "size-3.5 shrink-0" : "size-3 shrink-0"}
  <button
    type="button"
    data-popover-action={o.dataPopoverAction ? "" : undefined}
    data-size={o.size ?? "sm"}
    data-variant={o.variant ?? "subtle"}
    onclick={o.onclick}
    aria-label={o.label}
    title={o.copied ? (o.copiedLabel ?? o.label) : o.label}
    class={cn(o.displayText !== undefined ? "ui-btn" : "ui-icon-btn", o.class)}
  >
    {#if o.copied}<Ic.Check class={cn(ic, "text-diff-add-foreground")} />
    {:else if o.icon === "link"}<Link2 class={ic} />
    {:else}<Copy class={ic} />{/if}
    {#if o.displayText !== undefined}
      <span>
        {o.copied ? (o.copiedDisplayText ?? o.copiedLabel ?? o.displayText) : o.displayText}
      </span>
    {/if}
  </button>
{/snippet}

{#snippet emptyState(o: EmptyOpts)}
  <div role={o.role} data-compact={o.compact ? "" : undefined} class={cn("ui-empty", o.class)}>
    {#if o.title}<p class="font-medium text-foreground">{o.title}</p>{/if}
    {#if o.message}<p>{o.message}</p>{/if}
    {@render o.children?.()}
    {#if o.actionLabel && o.actionHref}
      <AppLink href={o.actionHref} data-size={o.compact ? "xs" : "sm"} class="ui-btn">
        {o.actionLabel}
      </AppLink>
    {:else if o.actionLabel && o.onAction}
      <button type="button" data-size={o.compact ? "xs" : "sm"} onclick={o.onAction} class="ui-btn">
        {o.actionLabel}
      </button>
    {/if}
  </div>
{/snippet}

{#snippet errorAlert(message: string, o?: AlertOpts)}
  <div role="alert" data-compact={o?.compact ? "" : undefined} class={cn("ui-alert", o?.class)}>
    <div class="flex min-w-0 items-center gap-2">
      <Ic.CircleX class="size-4 shrink-0" /><span>{message}</span>
    </div>
    {@render o?.children?.()}
    {#if o?.onRetry}
      <button type="button" data-size="xs" onclick={o.onRetry} class="ui-btn">
        <Ic.RotateCw class="size-3" />{o.retryLabel ?? i18n.t.controls.retry}
      </button>
    {/if}
  </div>
{/snippet}

{#snippet localeSwitcher(
  value: Locale,
  onSelect: (locale: Locale) => void,
  locales?: readonly Locale[],
  o?: { size?: "sm" | "md"; ariaLabel?: string; class?: string },
)}
  <SegmentedToggle
    options={(locales ?? DEFAULT_LOCALES).map((loc) => ({ value: loc, label: loc, lang: "en" }))}
    {value}
    {onSelect}
    ariaLabel={o?.ariaLabel ?? i18n.t.search.dataLocaleLabel}
    size={o?.size ?? "md"}
    mono
    class={o?.class}
  />
{/snippet}

{#snippet secondaryToggle(
  counterpartLocale: Locale,
  active: boolean,
  onclick: () => void,
  o?: { size?: "sm" | "md"; loading?: boolean; disabled?: boolean; class?: string },
)}
  <button
    type="button"
    aria-pressed={active}
    disabled={o?.disabled}
    {onclick}
    data-size={o?.size ?? "md"}
    data-active={active ? "" : undefined}
    class={cn("ui-btn", o?.class)}
  >
    {#if o?.loading}<Ic.LoaderCircle class="size-3 shrink-0 animate-spin" />{/if}{i18n.fmt(
      i18n.t.search.secondaryToggle,
      { locale: counterpartLocale },
    )}
  </button>
{/snippet}

{#snippet diffToggle(value: DiffViewMode, onchange: (next: DiffViewMode) => void, o?: DiffOpts)}
  <SegmentedToggle
    options={[
      { value: "diff" as const, label: o?.diffLabel ?? i18n.t.search.results.diffViewInline },
      { value: "latest" as const, label: o?.latestLabel ?? i18n.t.search.results.diffViewLatest },
    ]}
    {value}
    onSelect={onchange}
    ariaLabel={o?.ariaLabel ?? i18n.t.search.results.diffViewLabel}
    size={o?.size ?? "sm"}
    class={o?.class}
  />
{/snippet}

{#snippet selectField(o: SelectOpts)}
  <div class={cn("relative inline-flex items-center", o.class)}>
    <select
      id={o.id}
      name={o.name}
      value={o.value}
      disabled={o.disabled}
      aria-label={o.ariaLabel}
      onchange={(e) => o.onchange(e.currentTarget.value)}
      class={cn(
        "archival-select w-full rounded-lg border border-input bg-card pr-7 pl-2.5 text-xs font-medium text-foreground transition-colors outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50",
        o.size === "md" ? "h-9" : "h-8",
        o.mono && "font-mono",
        o.selectClass,
      )}
    >
      {#if o.options !== undefined}
        {#each o.options as opt (opt.value)}
          <option value={opt.value} disabled={opt.disabled} lang={opt.lang}>{opt.label}</option>
        {/each}
      {:else}{@render o.children?.()}{/if}
    </select>
    <Ic.ChevronDown class="ui-input-icon right-2" />
  </div>
{/snippet}
