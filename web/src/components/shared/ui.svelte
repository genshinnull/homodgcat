<script lang="ts" module>
  import Columns2 from "@lucide/svelte/icons/columns-2";
  import Link2 from "@lucide/svelte/icons/link-2";
  import type { Component, Snippet } from "svelte";
  import type { Attachment } from "svelte/attachments";

  import AppLink from "@/components/shared/AppLink.svelte";
  import * as Ic from "@/components/shared/icons.ts";
  import SegmentedToggle from "@/components/shared/SegmentedToggle.svelte";
  import TouchHint from "@/components/shared/TouchHint.svelte";
  import { splitCamelCaseSegments, splitPathSegments } from "@/lib/excel-format.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Channel, Locale, TextSource } from "@/lib/search-url.ts";
  import type { ClipboardCopy } from "@/lib/ui.svelte.ts";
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
  export type IconComp = Component<{ class?: string; "aria-hidden"?: "true" | boolean }>;
  export interface HistoryTarget {
    readonly textKey: string;
    readonly textSource: TextSource;
    readonly locale: Locale;
    readonly secondaryLocale: Locale | null;
    readonly channel: Channel;
  }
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
  export interface SelectOptionGroup {
    readonly label: string;
    readonly options: readonly SelectOption[];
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

  type Fn = () => void;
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
    groups?: readonly SelectOptionGroup[];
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
  type StatusBadgeOpts = {
    size?: "xs" | "md";
    version?: string | null;
    class?: string;
  };
  type TouchHintOpts = {
    text: string;
    title?: string;
    label?: string;
    ariaLabel?: string;
    tone?: BadgeTone;
    variant?: "badge" | "chip" | "icon";
    size?: "xs" | "sm" | "md";
    showIcon?: boolean;
    class?: string;
    popoverClass?: string;
  };

  const DEFAULT_LOCALES: readonly Locale[] = ["CHS", "EN"];
  const CHANGE_TONES = { added: "add", modified: "mod", removed: "del" } as const;
  const B_MD = { class: "ui-badge", "data-size": "md" } as const;
  const B_MONO = { class: "ui-badge font-mono", "data-size": "md" } as const;
  const GHOST_B = { type: "button", "data-variant": "ghost" } as const;
  const GHOST_S = { type: "submit", "data-variant": "ghost" } as const;
  const ibA = (l: string, cls: string, size?: "md") => ({
    ...GHOST_B,
    "aria-label": l,
    title: l,
    "data-size": size,
    class: cn("ui-icon-btn", cls),
  });

  export async function fetchJson<R>(url: string, signal: AbortSignal): Promise<R> {
    const r = await fetch(url, { headers: { Accept: "application/json" }, signal });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    return (await r.json()) as R;
  }
  export const paren = (label: string, value: string | number): string =>
    i18n.fmt(i18n.t.common.withParen, { label, value });
  export const parenCount = (label: string, count: number): string => paren(label, i18n.num(count));

  export const tabBarScroll: Attachment<HTMLElement> = (el) => {
    if (typeof window === "undefined") return;
    const syncFades = () => {
      const overflow = el.scrollWidth - el.clientWidth;
      el.dataset.fadeLeft = overflow > 2 && el.scrollLeft > 2 ? "true" : "false";
      el.dataset.fadeRight = overflow > 2 && el.scrollLeft < overflow - 2 ? "true" : "false";
    };
    const scrollActive = () => {
      const active = el.querySelector<HTMLElement>(
        '[data-active], [aria-current="page"], [aria-selected="true"]',
      );
      if (!active || el.scrollWidth <= el.clientWidth + 2) return;
      const er = el.getBoundingClientRect();
      const ar = active.getBoundingClientRect();
      if (ar.left < er.left + 16 || ar.right > er.right - 16) {
        el.scrollLeft = Math.max(0, active.offsetLeft - (el.clientWidth - active.offsetWidth) / 2);
      }
    };
    scrollActive();
    syncFades();
    el.addEventListener("scroll", syncFades, { passive: true });
    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(syncFades) : null;
    ro?.observe(el);
    const mo =
      typeof MutationObserver !== "undefined"
        ? new MutationObserver(() => (scrollActive(), syncFades()))
        : null;
    mo?.observe(el, {
      subtree: true,
      attributes: true,
      attributeFilter: ["data-active", "aria-current", "aria-selected"],
    });
    return () => {
      el.removeEventListener("scroll", syncFades);
      ro?.disconnect();
      mo?.disconnect();
    };
  };

  export {
    breadcrumbs,
    camelWbr,
    changeBadge,
    channelBadge,
    copyBtn,
    copyLive,
    diffToggle,
    drawerCloseBtn,
    emptyState,
    errorAlert,
    firstSeenBadge,
    historyBtn,
    iconBtn,
    infoPopover,
    localeSwitcher,
    pathWbr,
    selectField,
    sourceBadges,
    statusBadge,
  };
</script>

{#snippet camelWbr(text: string)}
  {#each splitCamelCaseSegments(text) as seg, i (`${i}:${seg}`)}
    {#if i > 0}<wbr />{/if}{seg}
  {/each}
{/snippet}

{#snippet pathWbr(text: string)}
  {#each splitPathSegments(text) as seg, i (`${i}:${seg}`)}
    {#if i > 0}<wbr />{/if}{seg}
  {/each}
{/snippet}

{#snippet infoPopover(o: TouchHintOpts)}
  <TouchHint {...o} />
{/snippet}

{#snippet channelBadge(ch: Channel)}
  <span
    {...B_MD}
    class={cn("ui-badge", i18n.lang === "en" && "font-mono")}
    data-tone={ch === "BETA" ? "beta" : "solid"}
    lang={i18n.lang === "en" ? "en" : undefined}
  >
    {i18n.t.channels[ch]}
  </span>
{/snippet}

{#snippet changeBadge(k: string | null | undefined, cls?: string)}
  {#if k === "added" || k === "modified" || k === "removed"}
    <span
      class={cn("ui-badge", cls)}
      data-tone={CHANGE_TONES[k]}
      data-size={cls ? undefined : "md"}
    >
      {i18n.t.common[k]}
    </span>
  {/if}
{/snippet}

{#snippet statusBadge(status: "new" | "changed" | null | undefined, o?: StatusBadgeOpts)}
  {#if status === "new" || status === "changed"}
    <span
      class={cn("ui-badge", o?.class)}
      data-tone={status === "new" ? "add" : "mod"}
      data-size={o?.size ?? "xs"}
    >
      {o?.version
        ? i18n.fmt(status === "new" ? i18n.t.common.badgeAddedIn : i18n.t.common.badgeModifiedIn, {
            to: o.version,
          })
        : status === "new"
          ? i18n.t.common.added
          : i18n.t.common.modified}
    </span>
  {/if}
{/snippet}

{#snippet sourceBadges(src: TextSource, loc: Locale, ch: Channel)}
  <span {...B_MONO} data-tone="sec" lang="en">{src}</span>
  <span {...B_MONO} data-tone="outline" lang="en">{loc}</span>
  {@render channelBadge(ch)}
{/snippet}

{#snippet firstSeenBadge(version: string)}
  <span {...B_MONO} data-tone="outline" title={i18n.t.search.results.firstSeenTooltip}>
    {i18n.fmt(i18n.t.common.textDebut, { version })}
  </span>
{/snippet}

{#snippet copyLive(c: ClipboardCopy)}
  <span class="sr-only" role="status" aria-live="polite">
    {c.copiedId !== null ? i18n.t.common.copied : ""}
  </span>
{/snippet}

{#snippet historyBtn(onclick: Fn)}
  <button type="button" data-size="xs" {onclick} class="ui-btn">
    <Ic.Clock class="size-3" />{i18n.t.search.results.historyButton}
  </button>
{/snippet}

{#snippet iconBtn(I: IconComp, lbl: string, onclick: Fn, cls = "", disabled = false, size?: "md")}
  <button {...ibA(lbl, cls, size)} {disabled} {onclick}><I class="size-3.5" /></button>
{/snippet}

{#snippet drawerCloseBtn(lbl: string, cls = "size-11 sm:size-8")}
  <form method="dialog" class="shrink-0">
    <button {...GHOST_S} aria-label={lbl} title={lbl} class={cn("ui-icon-btn", cls)}>
      <Ic.X class="size-4" />
    </button>
  </form>
{/snippet}

{#snippet breadcrumbs(items: readonly BreadcrumbItem[], ariaLabel?: string, cls?: string)}
  <nav
    aria-label={ariaLabel ?? i18n.t.common.breadcrumb}
    class={cn("ui-row-sm max-w-full min-w-0 text-xs text-muted-foreground", cls)}
  >
    {#each items as item, idx (`${idx}:${item.label}`)}
      {#if idx > 0}<Ic.ChevronRight class="size-3.5 shrink-0" />{/if}
      {#if item.href !== undefined}
        <AppLink
          href={item.href}
          lang={item.lang}
          class={cn(
            "ui-link ui-hit-expand inline-flex max-w-full min-w-0 items-center break-words text-muted-foreground",
            item.mono && "font-mono",
          )}
        >
          {#if item.mono}{@render camelWbr(item.label)}{:else}{item.label}{/if}
        </AppLink>
      {:else}
        <span
          lang={item.lang}
          class={cn("max-w-full min-w-0 break-words text-foreground", item.mono && "font-mono")}
          aria-current={idx === items.length - 1 ? "page" : undefined}
        >
          {#if item.mono}{@render camelWbr(item.label)}{:else}{item.label}{/if}
        </span>
      {/if}
    {/each}
  </nav>
{/snippet}

{#snippet copyBtn(o: CopyOpts)}
  {const ic = $derived(o.size === "md" ? "size-3.5 shrink-0" : "size-3 shrink-0")}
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
    {#if o.copied}
      <Ic.Check class={cn(ic, "text-diff-add-foreground")} />
    {:else if o.icon === "link"}
      <Link2 class={ic} />
    {:else}
      <Ic.Copy class={ic} />
    {/if}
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
  o?: {
    size?: "sm" | "md";
    ariaLabel?: string;
    class?: string;
    secondary?: {
      active: boolean;
      onToggle: () => void;
      loading?: boolean;
      disabled?: boolean;
    };
  },
)}
  {const locs = $derived(locales ?? DEFAULT_LOCALES)}
  {#if o?.secondary && locs.length === 2}
    {const sz = $derived(o.size ?? "md")}
    {const sec = $derived(o.secondary)}
    {const first = $derived(locs[0]!)}
    {const second = $derived(locs[1]!)}
    {const other = $derived<Locale>(value === first ? second : first)}
    {const splitLbl = $derived(i18n.fmt(i18n.t.search.secondaryToggle, { locale: other }))}
    {const isSm = $derived(sz === "sm")}
    <div
      role="group"
      aria-label={o.ariaLabel ?? i18n.t.search.dataLocaleLabel}
      data-seg-size={sz}
      class={cn("ui-seg items-stretch", isSm ? "h-auto min-h-7" : "h-auto min-h-8", o.class)}
    >
      {#each [first, second] as loc, idx (loc)}
        {const isPri = $derived(value === loc)}
        {const isSec = $derived(sec.active && !isPri)}
        {#if idx === 1}
          <button
            type="button"
            aria-pressed={sec.active}
            aria-label={splitLbl}
            title={splitLbl}
            disabled={sec.disabled}
            onclick={sec.onToggle}
            class={cn(
              "inline-flex items-center justify-center rounded-md transition-colors disabled:cursor-not-allowed disabled:opacity-40",
              isSm ? "h-auto min-h-6 min-w-6 px-1.5 py-0.5" : "h-auto min-h-7 min-w-7 px-1.5 py-1",
              sec.active
                ? "bg-accent text-accent-foreground ring-1 ring-primary/30 ring-inset hover:bg-accent/80"
                : "text-muted-foreground hover:bg-muted hover:text-foreground",
            )}
          >
            {#if sec.loading}
              <Ic.LoaderCircle class="size-3.5 shrink-0 animate-spin" aria-hidden="true" />
            {:else}
              <Columns2 class="size-3.5 shrink-0" aria-hidden="true" />
            {/if}
          </button>
        {/if}
        <button
          type="button"
          aria-pressed={isPri}
          onclick={() => !isPri && onSelect(loc)}
          class={cn(
            "inline-flex items-center justify-center rounded-md text-center font-mono text-[0.8125rem] leading-tight transition-colors md:text-xs",
            isSm ? "h-auto min-h-6 px-2 py-0.5" : "h-auto min-h-7 px-2.5 py-1",
            isPri
              ? "bg-primary font-semibold text-primary-foreground"
              : isSec
                ? "bg-accent font-semibold text-accent-foreground ring-1 ring-primary/30 ring-inset hover:bg-accent/80"
                : "text-muted-foreground hover:bg-muted hover:text-foreground",
          )}
        >
          <span lang="en">
            {#if isSec}<span class="opacity-70">+</span>{/if}{loc}
          </span>
        </button>
      {/each}
    </div>
  {:else}
    <SegmentedToggle
      options={locs.map((loc) => ({ value: loc, label: loc, lang: "en" }))}
      {value}
      {onSelect}
      ariaLabel={o?.ariaLabel ?? i18n.t.search.dataLocaleLabel}
      size={o?.size ?? "md"}
      mono
      class={o?.class}
    />
  {/if}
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
  {const allOpts = $derived([...(o.options ?? []), ...(o.groups?.flatMap((g) => g.options) ?? [])])}
  {const sel = $derived(allOpts.find((opt) => opt.value === o.value) ?? allOpts[0])}
  {const hasVisual = $derived(o.options !== undefined || o.groups !== undefined)}
  <div
    class={cn(
      "relative inline-flex max-w-full min-w-0 items-center",
      hasVisual &&
        "ui-select-wrap rounded-lg border border-input bg-card transition-colors has-[select:disabled]:cursor-not-allowed has-[select:disabled]:opacity-50 has-[select:focus-visible]:border-ring has-[select:focus-visible]:ring-3 has-[select:focus-visible]:ring-ring/50 md:min-h-0 md:rounded-none md:border-0 md:bg-transparent md:has-[select:disabled]:opacity-100 md:has-[select:focus-visible]:ring-0",
      hasVisual && (o.size === "md" ? "h-9 md:h-auto" : "h-8 md:h-auto"),
      o.class,
    )}
  >
    {#if hasVisual}
      <span
        aria-hidden="true"
        lang={sel?.lang}
        class={cn(
          "pointer-events-none block w-full truncate py-1 pr-7 pl-2.5 text-[0.8125rem] leading-tight font-medium text-foreground md:hidden",
          o.mono && "font-mono",
        )}
      >
        {sel?.label ?? ""}
      </span>
    {/if}
    <select
      id={o.id}
      name={o.name}
      value={o.value}
      disabled={o.disabled}
      aria-label={o.ariaLabel}
      onchange={(e) => o.onchange(e.currentTarget.value)}
      class={cn(
        "archival-select w-full cursor-pointer text-base font-medium text-foreground transition-colors outline-none md:w-full md:rounded-lg md:border md:border-input md:bg-card md:pr-7 md:pl-2.5 md:text-xs md:focus-visible:border-ring md:focus-visible:ring-3 md:focus-visible:ring-ring/50",
        hasVisual
          ? "absolute inset-0 size-full opacity-0 md:static md:opacity-100"
          : "rounded-lg border border-input bg-card pr-7 pl-2.5 focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50",
        o.size === "md" ? "md:h-9" : "md:h-8",
        !hasVisual && (o.size === "md" ? "h-9" : "h-8"),
        o.mono && "font-mono",
        o.selectClass,
      )}
    >
      {#if hasVisual}
        {#each o.options ?? [] as opt (opt.value)}
          <option value={opt.value} disabled={opt.disabled} lang={opt.lang}>{opt.label}</option>
        {/each}
        {#each o.groups ?? [] as group (group.label)}
          <optgroup label={group.label}>
            {#each group.options as opt (opt.value)}
              <option value={opt.value} disabled={opt.disabled} lang={opt.lang}>{opt.label}</option>
            {/each}
          </optgroup>
        {/each}
      {:else}
        {@render o.children?.()}
      {/if}
    </select>
    <Ic.ChevronDown class="ui-input-icon right-2" />
  </div>
{/snippet}
