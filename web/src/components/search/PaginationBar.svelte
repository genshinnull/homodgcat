<script lang="ts" module>
  import * as UI from "@/components/shared";
  import { i18n } from "@/lib/i18n.svelte.ts";
  export { pageSizeToggle };
</script>

<script lang="ts">
  import { config, router } from "@inertiajs/svelte";
  import type { Attachment } from "svelte/attachments";

  import * as Ic from "@/components/shared/icons.ts";
  import { cn } from "@/lib/utils.ts";

  const NAV =
    "ui-btn h-auto min-h-9 min-w-9 gap-1 min-[420px]:px-3 sm:h-9 sm:min-h-0 sm:min-w-0 sm:rounded-md sm:px-2.5";
  const DIS =
    "border-disabled-pill-border bg-disabled-pill text-disabled-pill-foreground select-none hover:bg-disabled-pill";
  const JBTN =
    "ui-btn h-auto min-h-9 border-primary bg-primary font-semibold text-primary-foreground hover:bg-primary/90 sm:h-9 sm:min-h-0 sm:rounded-md sm:border-border sm:bg-surface-subtle sm:font-medium sm:text-foreground sm:hover:bg-muted";
  let p: {
    page: number;
    total: number;
    limit: number;
    maxOffset?: number | null;
    buildPageUrl: (page: number) => string;
  } = $props();
  const uid = $props.id();
  const { fmt, num } = i18n;
  const msg = $derived(i18n.t.search.pagination);
  let jumpDraft = $derived.by(() => (void p.buildPageUrl(p.page), String(p.page)));
  const totalPages = $derived.by(() => {
    if (p.limit <= 0) return 0;
    const raw = Math.ceil(p.total / p.limit);
    return p.maxOffset != null ? Math.min(raw, Math.max(1, Math.ceil(p.maxOffset / p.limit))) : raw;
  });
  const fmtTotal = $derived(num(totalPages));
  const jumpDirty = $derived(/^\d+$/.test(jumpDraft.trim()) && jumpDraft.trim() !== String(p.page));
  const pageTokens = $derived.by(() => {
    if (totalPages <= 1) return [];
    const ns = [...new Set([1, p.page - 1, p.page, p.page + 1, totalPages])]
      .filter((n) => n >= 1 && n <= totalPages)
      .toSorted((a, b) => a - b);
    return ns.flatMap((n, i) => (i && n - ns[i - 1]! > 1 ? [-ns[i - 1]!, n] : [n]));
  });
  const prefetchNext: Attachment<HTMLElement> = (nav) => {
    const href = p.page < totalPages ? p.buildPageUrl(p.page + 1) : null;
    const save =
      typeof navigator !== "undefined" &&
      (navigator as { connection?: { saveData?: boolean } }).connection?.saveData;
    if (!href || typeof IntersectionObserver === "undefined" || save) return;
    const obs = new IntersectionObserver(
      (es) => {
        if (!es.some((e) => e.isIntersecting)) return;
        obs.disconnect();
        router.prefetch(href, { method: "get" }, { cacheFor: config.get("prefetch.cacheFor") });
      },
      { rootMargin: "200px 0px" },
    );
    obs.observe(nav);
    return () => obs.disconnect();
  };
  const submitJump = (e: SubmitEvent) => {
    e.preventDefault();
    const raw = jumpDraft.trim();
    const n = /^\d+$/.test(raw) ? Number.parseInt(raw, 10) : NaN;
    const target = Number.isSafeInteger(n) ? Math.max(1, Math.min(totalPages, n)) : p.page;
    if (target === p.page) jumpDraft = String(p.page);
    else router.visit(p.buildPageUrl(target), { method: "get" });
  };
</script>

{#snippet pageSizeToggle(sizes: readonly number[], value: number, onSelect: (n: number) => void)}
  <UI.SegmentedToggle
    options={sizes.map((v) => ({ value: v, label: i18n.fmt(i18n.t.common.perPage, { count: v }) }))}
    {value}
    {onSelect}
    ariaLabel={i18n.t.common.pageSizeLabel}
    size="responsive"
    mono
    class="w-fit max-w-full self-start"
    buttonClass="whitespace-nowrap px-1.5 text-xs sm:px-2"
  />
{/snippet}
{#snippet navBtn(prev: boolean)}
  {const ok = $derived(prev ? p.page > 1 : p.page < totalPages)}
  {const label = $derived(prev ? msg.previous : msg.next)}
  {const Icon = $derived(prev ? Ic.ChevronLeft : Ic.ChevronRight)}
  {const cls = $derived(
    cn(NAV, prev ? "order-1 sm:order-none" : "order-3 flex-row-reverse sm:order-none", !ok && DIS),
  )}
  {#snippet inner()}
    <Icon class="size-4" /><span class="hidden min-[420px]:inline">
      {label}
    </span>
  {/snippet}
  {#if ok}
    <UI.AppLink
      href={p.buildPageUrl(p.page + (prev ? -1 : 1))}
      prefetch
      aria-label={label}
      class={cls}
    >
      {@render inner()}
    </UI.AppLink>
  {:else}
    <a role="link" aria-disabled="true" aria-label={label} class={cls}>
      {@render inner()}
    </a>
  {/if}
{/snippet}

{#if totalPages > 1}
  <nav {@attach prefetchNext} aria-label={msg.ariaLabel} class="border-t border-border-subtle pt-4">
    <div class="ui-between gap-1.5 sm:gap-3">
      <div class="contents sm:flex sm:flex-wrap sm:items-center sm:gap-1">
        {@render navBtn(true)}
        {#each pageTokens as tok (tok)}
          {#if tok < 0}
            <span
              aria-hidden="true"
              class="ui-meta hidden h-9 items-center px-1.5 select-none sm:inline-flex"
            >
              …
            </span>
          {:else}
            <UI.AppLink
              href={p.buildPageUrl(tok)}
              prefetch
              aria-current={tok === p.page ? "page" : undefined}
              data-active={tok === p.page ? "" : undefined}
              class="ui-btn hidden h-9 min-w-9 rounded-md font-mono tabular-nums sm:inline-flex"
            >
              {num(tok)}
            </UI.AppLink>
          {/if}
        {/each}
        {@render navBtn(false)}
      </div>
      <div class="contents sm:flex sm:items-center sm:gap-2.5">
        <span class="ui-meta hidden sm:inline">
          {fmt(msg.pageOf, { page: num(p.page), total: fmtTotal })}
        </span>
        <form
          onsubmit={submitJump}
          class={cn(
            "order-2 flex min-w-0 items-center gap-1.5 sm:order-none",
            totalPages <= 5 && "sm:hidden",
          )}
        >
          <label class="sr-only" for={`${uid}-jump`}>{msg.jumpLabel}</label>
          <input
            id={`${uid}-jump`}
            type="text"
            inputmode="numeric"
            pattern="[0-9]*"
            autocomplete="off"
            bind:value={jumpDraft}
            class="ui-input h-9 w-14 px-1.5 text-center font-mono text-base font-medium tabular-nums sm:w-16 sm:rounded-md sm:px-2 sm:text-xs sm:font-normal"
          />
          <span class="ui-meta shrink-0 sm:hidden">/ {fmtTotal}</span>
          <button type="submit" class={cn(JBTN, !jumpDirty && "hidden sm:inline-flex")}>
            {i18n.t.common.jump}
          </button>
        </form>
      </div>
    </div>
  </nav>
{/if}
